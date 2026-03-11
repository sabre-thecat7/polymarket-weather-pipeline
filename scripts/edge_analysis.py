"""
Edge Analysis: Model vs Market vs Climatology.

Answers the critical question: does our model have edge over the MARKET,
or just over climatology?

Usage:
    python -m scripts.edge_analysis
    python -m scripts.edge_analysis --city NYC
    python -m scripts.edge_analysis --lead 0
"""

import json
import os
import re
import sqlite3
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config


def normalize_market_label(bucket_label: str) -> str | None:
    """
    Extract normalized bucket label from Polymarket's full question text.

    Examples:
        "...be between 56-57°F on March 10?" -> "56-57"
        "...be 39°F or below on February 25?" -> "≤39"
        "...be 54°F or higher on February 25?" -> "≥54"
        "...be 35°C on March 5?" -> "35°C"
        "...be 34°C or below on March 5?" -> "≤34°C"
        "...be 42°C or higher on March 5?" -> "≥42°C"
    """
    # °F range: "between 56-57°F"
    m = re.search(r"between (\d+)-(\d+)°F", bucket_label)
    if m:
        return f"{m.group(1)}-{m.group(2)}"

    # °F or below: "39°F or below"
    m = re.search(r"(\d+)°F or below", bucket_label)
    if m:
        return f"≤{m.group(1)}"

    # °F or higher: "54°F or higher"
    m = re.search(r"(\d+)°F or higher", bucket_label)
    if m:
        return f"≥{m.group(1)}"

    # °C single: "35°C on" (not below/higher)
    m = re.search(r"be (\d+)°C on", bucket_label)
    if m:
        return f"{m.group(1)}°C"

    # °C or below: "34°C or below"
    m = re.search(r"(\d+)°C or below", bucket_label)
    if m:
        return f"≤{m.group(1)}°C"

    # °C or higher: "42°C or higher"
    m = re.search(r"(\d+)°C or higher", bucket_label)
    if m:
        return f"≥{m.group(1)}°C"

    return None


def normalize_model_label(label: str) -> str:
    """
    Normalize model bucket labels to match market format.

    Inner buckets match directly: "36-37" = "36-37", "5°C" = "5°C".
    Tail labels differ per event, so we skip tail matching — tails are
    near-zero probability and don't affect edge analysis.
    """
    # Skip US tails — format mismatch (<30 vs ≤35, 80+ vs ≥50)
    if label.startswith("<") or label.endswith("+"):
        return f"__TAIL_{label}"  # won't match market, intentionally

    # °C tails vary per event too, skip them
    m = re.match(r"[≤<=]+\d+°C$", label)
    if m:
        return f"__TAIL_{label}"
    m = re.match(r"[≥>=]+\d+°C$", label)
    if m:
        return f"__TAIL_{label}"

    # Everything else passes through (inner buckets match directly)
    return label


def load_comparison_data():
    """
    Load and join market prices with model predictions.

    Returns list of dicts with:
        city, date, lead_hours, bucket, market_price, model_prob, clim_prob,
        is_actual (whether this bucket was the actual outcome)
    """
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row

    # Load market snapshots — use EARLIEST snapshot per (city, market_date,
    # bucket) to get pre-event prices when uncertainty still exists.
    # CRITICAL: using latest snapshot gives post-resolution prices (0 or 1),
    # which makes the market look omniscient.
    market_raw = conn.execute("""
        SELECT city, market_date, bucket_label, yes_price, fetch_ts,
               ROW_NUMBER() OVER (
                   PARTITION BY city, market_date, bucket_label
                   ORDER BY fetch_ts ASC
               ) AS rn
        FROM market_snapshots
        WHERE yes_price IS NOT NULL
          AND fetch_ts < market_date  -- only pre-event snapshots
    """).fetchall()

    # Build market map: (city, date, normalized_label) -> market_price
    market = {}
    for r in market_raw:
        if r["rn"] != 1:
            continue
        norm = normalize_market_label(r["bucket_label"])
        if norm is None:
            continue
        key = (r["city"], r["market_date"], norm)
        market[key] = r["yes_price"]

    print(f"Pre-event market prices loaded: {len(market)}")

    # Load backtest results
    bt_rows = conn.execute("""
        SELECT city, date, lead_hours, actual_bucket,
               bucket_probs, clim_probs
        FROM backtest_results
        ORDER BY city, date, lead_hours
    """).fetchall()

    conn.close()

    # Join
    results = []
    matched = 0
    unmatched = 0

    for r in bt_rows:
        bp = json.loads(r["bucket_probs"])
        cp = json.loads(r["clim_probs"])
        actual = r["actual_bucket"]

        for model_label, model_prob in bp.items():
            norm_label = normalize_model_label(model_label)
            clim_prob = cp.get(model_label, 0)

            key = (r["city"], r["date"], norm_label)
            market_price = market.get(key)

            if market_price is None:
                unmatched += 1
                continue

            matched += 1
            results.append(
                {
                    "city": r["city"],
                    "date": r["date"],
                    "lead_hours": r["lead_hours"],
                    "bucket": norm_label,
                    "market_price": market_price,
                    "model_prob": model_prob,
                    "clim_prob": clim_prob,
                    "is_actual": (model_label == actual),
                }
            )

    print(f"Matched {matched} bucket prices, {unmatched} unmatched")
    return results


def analyze_edge(data, lead_filter=None, city_filter=None):
    """Analyze model vs market edge."""
    if lead_filter is not None:
        data = [d for d in data if d["lead_hours"] == lead_filter]
    if city_filter:
        data = [d for d in data if d["city"] == city_filter]

    if not data:
        print("No data after filters.")
        return

    n_dates = len(set((d["city"], d["date"]) for d in data))

    # ── 1. Model vs Market on the ACTUAL winning bucket ──
    actuals = [d for d in data if d["is_actual"]]
    if actuals:
        avg_model = sum(d["model_prob"] for d in actuals) / len(actuals)
        avg_market = sum(d["market_price"] for d in actuals) / len(actuals)
        avg_clim = sum(d["clim_prob"] for d in actuals) / len(actuals)

        print("=" * 70)
        print("PROBABILITY ASSIGNED TO THE ACTUAL WINNING BUCKET")
        print("=" * 70)
        print(f"  Predictions:  {len(actuals)} (across {n_dates} city-dates)")
        print(f"  Model:        {avg_model:.3f}  (our Bayesian model)")
        print(f"  Market:       {avg_market:.3f}  (Polymarket YES price)")
        print(f"  Climatology:  {avg_clim:.3f}  (historical base rate)")
        print()
        print(f"  Model - Market:  {avg_model - avg_market:+.3f}  ← THIS IS THE REAL EDGE")
        print(f"  Model - Clim:    {avg_model - avg_clim:+.3f}  (irrelevant for trading)")
        print(f"  Market - Clim:   {avg_market - avg_clim:+.3f}  (market's info edge over clim)")

    # ── 2. Simulated trading: model vs market prices ──
    print()
    print("=" * 70)
    print("SIMULATED TRADING (model edge vs MARKET prices)")
    print("=" * 70)

    wins = 0
    losses = 0
    total_pnl = 0
    total_wagered = 0
    trades = 0

    # For each prediction, find best edge bucket vs market
    by_pred = defaultdict(list)
    for d in data:
        by_pred[(d["city"], d["date"], d["lead_hours"])].append(d)

    for pred_key, buckets in sorted(by_pred.items()):
        # Find best edge: model_prob - market_price
        best = None
        best_edge = 0

        for b in buckets:
            # YES edge: model thinks higher than market
            yes_edge = b["model_prob"] - b["market_price"]
            # NO edge: model thinks lower than market
            no_edge = b["market_price"] - b["model_prob"]

            if yes_edge > best_edge and b["market_price"] > 0.02:
                best = b
                best_edge = yes_edge
                best_side = "YES"
            if no_edge > best_edge and b["market_price"] < 0.98:
                best = b
                best_edge = no_edge
                best_side = "NO"

        if best is None or best_edge < 0.05:
            continue

        # Simulate trade
        if best_side == "YES":
            entry = best["market_price"]
            won = best["is_actual"]
        else:
            entry = 1 - best["market_price"]
            won = not best["is_actual"]

        if entry <= 0.02 or entry >= 0.98:
            continue

        bet = 100  # flat $100
        if won:
            payout = bet / entry
            pnl = (payout - bet) * 0.98  # 2% fee on profits
        else:
            pnl = -bet

        total_pnl += pnl
        total_wagered += bet
        trades += 1
        if won:
            wins += 1
        else:
            losses += 1

    if trades > 0:
        print(f"  Trades:     {trades} ({wins}W / {losses}L)")
        print(f"  Win Rate:   {wins / trades:.1%}")
        print(f"  Wagered:    ${total_wagered:,.0f}")
        print(f"  P&L:        ${total_pnl:+,.2f}")
        print(f"  ROI:        {total_pnl / total_wagered * 100:+.1f}%")
        print(f"  Avg P&L:    ${total_pnl / trades:+.2f} per trade")
    else:
        print("  No trades above 5% edge threshold.")

    # ── 3. Edge distribution ──
    print()
    print("=" * 70)
    print("EDGE DISTRIBUTION (model_prob - market_price)")
    print("=" * 70)

    edges = [d["model_prob"] - d["market_price"] for d in data]
    abs_edges = [abs(e) for e in edges]

    print(f"  Mean edge:     {sum(edges) / len(edges):+.4f}")
    print(f"  Mean |edge|:   {sum(abs_edges) / len(abs_edges):.4f}")
    print(f"  Median edge:   {sorted(edges)[len(edges) // 2]:+.4f}")

    # Breakdown by edge size
    brackets = [(0.00, 0.02), (0.02, 0.05), (0.05, 0.10), (0.10, 0.20), (0.20, 1.00)]
    print(f"\n  {'Edge Range':<15} {'Count':>7} {'% of Total':>10}")
    print(f"  {'-' * 35}")
    for lo, hi in brackets:
        count = sum(1 for e in abs_edges if lo <= e < hi)
        pct = count / len(abs_edges) * 100
        print(f"  {lo:.0%}-{hi:.0%}          {count:>7} {pct:>9.1f}%")

    # ── 4. By city breakdown ──
    print()
    print("=" * 70)
    print("EDGE BY CITY (on actual winning bucket)")
    print("=" * 70)

    by_city = defaultdict(list)
    for d in actuals:
        by_city[d["city"]].append(d)

    print(f"  {'City':<15} {'N':>5} {'Model':>7} {'Market':>7} {'Edge':>7} {'Mkt>Clim':>8}")
    print(f"  {'-' * 52}")
    city_edges = []
    for city in sorted(by_city):
        cd = by_city[city]
        m_model = sum(d["model_prob"] for d in cd) / len(cd)
        m_market = sum(d["market_price"] for d in cd) / len(cd)
        m_clim = sum(d["clim_prob"] for d in cd) / len(cd)
        edge = m_model - m_market
        mkt_edge = m_market - m_clim
        city_edges.append((city, edge))
        print(
            f"  {city:<15} {len(cd):>5} {m_model:>7.3f} {m_market:>7.3f} "
            f"{edge:>+7.3f} {mkt_edge:>+7.3f}"
        )

    # ── 5. By lead breakdown ──
    print()
    print("=" * 70)
    print("EDGE BY LEAD TIME (on actual winning bucket)")
    print("=" * 70)

    by_lead = defaultdict(list)
    for d in actuals:
        by_lead[d["lead_hours"]].append(d)

    print(f"  {'Lead':>6} {'N':>5} {'Model':>7} {'Market':>7} {'Edge':>7}")
    print(f"  {'-' * 38}")
    for lead in sorted(by_lead):
        ld = by_lead[lead]
        m_model = sum(d["model_prob"] for d in ld) / len(ld)
        m_market = sum(d["market_price"] for d in ld) / len(ld)
        edge = m_model - m_market
        print(f"  D-{lead // 24:<3} {len(ld):>5} {m_model:>7.3f} {m_market:>7.3f} {edge:>+7.3f}")

    # ── 6. Verdict ──
    print()
    print("=" * 70)
    if actuals:
        overall_edge = avg_model - avg_market
        if overall_edge > 0.05:
            print(f"VERDICT: Model has {overall_edge:.1%} edge over market. Worth trading.")
        elif overall_edge > 0.02:
            print(
                f"VERDICT: Model has {overall_edge:.1%} edge over market. Marginal — "
                f"may not survive fees/spread."
            )
        elif overall_edge > 0:
            print(
                f"VERDICT: Model has {overall_edge:.1%} edge over market. Too thin — "
                f"fees will eat profits."
            )
        else:
            print(
                f"VERDICT: Model has {overall_edge:.1%} edge (NEGATIVE). "
                f"Market is better than our model."
            )
    print("=" * 70)


if __name__ == "__main__":
    data = load_comparison_data()

    lead_filter = None
    city_filter = None

    if "--lead" in sys.argv:
        idx = sys.argv.index("--lead")
        if idx + 1 < len(sys.argv):
            lead_filter = int(sys.argv[idx + 1])

    if "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            city_filter = sys.argv[idx + 1]

    print()
    analyze_edge(data, lead_filter, city_filter)

    if lead_filter is None and city_filter is None:
        # Also show D-0 only
        print("\n\n" + "#" * 70)
        print("# D-0 ONLY (most relevant for trading)")
        print("#" * 70)
        analyze_edge(data, lead_filter=0)
