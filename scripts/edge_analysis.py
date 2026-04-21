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
from db_router import get_conn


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


def parse_bucket_range(label: str) -> tuple[float, float] | None:
    """
    Parse any bucket label (model or market) into a [lo, hi) numeric range.

    °F inner:  "48-49"  → (48, 50)
    °F tails:  "<30"    → (-inf, 30)    "80+"    → (80, inf)
               "≤53"    → (-inf, 54)    "≥68"    → (68, inf)
    °C inner:  "5°C"    → (5, 6)
    °C tails:  "≤4°C"   → (-inf, 5)     "≥12°C"  → (12, inf)
    """
    # °F range: "48-49"
    m = re.match(r"^(\d+)-(\d+)$", label)
    if m:
        return (int(m.group(1)), int(m.group(2)) + 1)

    # °F lower tail: "<30"
    m = re.match(r"^<(\d+)$", label)
    if m:
        return (float("-inf"), int(m.group(1)))

    # °F upper tail: "80+"
    m = re.match(r"^(\d+)\+$", label)
    if m:
        return (int(m.group(1)), float("inf"))

    # °F tail: "≤53"
    m = re.match(r"^[≤<=]+(\d+)$", label)
    if m:
        return (float("-inf"), int(m.group(1)) + 1)

    # °F tail: "≥68"
    m = re.match(r"^[≥>=]+(\d+)$", label)
    if m:
        return (int(m.group(1)), float("inf"))

    # °C single: "5°C"
    m = re.match(r"^(-?\d+)°C$", label)
    if m:
        v = int(m.group(1))
        return (v, v + 1)

    # °C tail: "≤4°C"
    m = re.match(r"^[≤<=]+(-?\d+)°C$", label)
    if m:
        return (float("-inf"), int(m.group(1)) + 1)

    # °C tail: "≥12°C"
    m = re.match(r"^[≥>=]+(-?\d+)°C$", label)
    if m:
        return (int(m.group(1)), float("inf"))

    return None


def _bucket_contained(inner: tuple[float, float], outer: tuple[float, float]) -> bool:
    """True if [inner_lo, inner_hi) is fully contained in [outer_lo, outer_hi)."""
    return inner[0] >= outer[0] and inner[1] <= outer[1]


def load_comparison_data():
    """
    Load and join market prices with model predictions.

    For each market bucket, aggregates model probabilities from all model
    buckets whose range falls within the market bucket's range. This correctly
    handles tail buckets (e.g., market "≥48" sums model "48-49" + "50-51" + ... + "80+").

    Returns list of dicts with:
        city, date, lead_hours, bucket, market_price, model_prob, clim_prob,
        is_actual (whether the actual outcome falls within this market bucket)
    """
    conn = get_conn("trading")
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

    # Build market map: (city, date) -> list of {label, range, price}
    market_by_event = defaultdict(list)
    seen = set()
    for r in market_raw:
        if r["rn"] != 1:
            continue
        norm = normalize_market_label(r["bucket_label"])
        if norm is None:
            continue
        key = (r["city"], r["market_date"], norm)
        if key in seen:
            continue
        seen.add(key)
        rng = parse_bucket_range(norm)
        if rng is None:
            continue
        market_by_event[(r["city"], r["market_date"])].append(
            {"label": norm, "lo": rng[0], "hi": rng[1], "price": r["yes_price"]}
        )

    n_market = sum(len(v) for v in market_by_event.values())
    print(
        f"Pre-event market prices loaded: {n_market} buckets across {len(market_by_event)} city-dates"
    )

    # Load backtest results
    bt_rows = conn.execute("""
        SELECT city, date, lead_hours, actual_bucket,
               bucket_probs, clim_probs
        FROM backtest_results
        ORDER BY city, date, lead_hours
    """).fetchall()

    conn.close()

    # Join: iterate market buckets, aggregate model probs via range containment
    results = []
    matched_events = 0
    skipped_events = 0

    for r in bt_rows:
        bp = json.loads(r["bucket_probs"])
        cp = json.loads(r["clim_probs"])
        actual = r["actual_bucket"]
        actual_range = parse_bucket_range(actual)

        event_key = (r["city"], r["date"])
        market_buckets = market_by_event.get(event_key, [])

        if not market_buckets:
            skipped_events += 1
            continue

        matched_events += 1

        # Pre-parse all model bucket ranges
        model_parsed = []
        for label in bp:
            rng = parse_bucket_range(label)
            if rng:
                model_parsed.append((label, rng))

        # For each market bucket, aggregate model probs for contained model buckets
        for mkt in market_buckets:
            mkt_range = (mkt["lo"], mkt["hi"])

            agg_model = 0.0
            agg_clim = 0.0
            for m_label, m_range in model_parsed:
                if _bucket_contained(m_range, mkt_range):
                    agg_model += bp[m_label]
                    agg_clim += cp.get(m_label, 0)

            # Check if actual outcome falls within this market bucket
            is_actual = False
            if actual_range:
                is_actual = _bucket_contained(actual_range, mkt_range)

            results.append(
                {
                    "city": r["city"],
                    "date": r["date"],
                    "lead_hours": r["lead_hours"],
                    "bucket": mkt["label"],
                    "market_price": mkt["price"],
                    "model_prob": agg_model,
                    "clim_prob": agg_clim,
                    "is_actual": is_actual,
                }
            )

    print(
        f"Matched {matched_events} backtest rows to market data, {skipped_events} had no market prices"
    )
    print(f"Total comparison rows: {len(results)}")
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

    # ── 2. Brier score: model vs market ──
    print()
    print("=" * 70)
    print("BRIER SCORE: MODEL vs MARKET (lower = better)")
    print("=" * 70)

    # Brier score: mean of (prob - outcome)^2 across all buckets
    model_brier_sum = 0.0
    market_brier_sum = 0.0
    clim_brier_sum = 0.0
    brier_n = 0
    for d in data:
        outcome = 1.0 if d["is_actual"] else 0.0
        model_brier_sum += (d["model_prob"] - outcome) ** 2
        market_brier_sum += (d["market_price"] - outcome) ** 2
        clim_brier_sum += (d["clim_prob"] - outcome) ** 2
        brier_n += 1

    if brier_n > 0:
        m_brier = model_brier_sum / brier_n
        mkt_brier = market_brier_sum / brier_n
        clim_brier = clim_brier_sum / brier_n
        print(f"  N buckets:    {brier_n}")
        print(f"  Model:        {m_brier:.4f}")
        print(f"  Market:       {mkt_brier:.4f}")
        print(f"  Climatology:  {clim_brier:.4f}")
        print()
        if m_brier < mkt_brier:
            pct = (mkt_brier - m_brier) / mkt_brier * 100
            print(f"  Model beats market by {pct:.1f}% (Brier Skill Score)")
        else:
            pct = (m_brier - mkt_brier) / mkt_brier * 100
            print(f"  Market beats model by {pct:.1f}% (Brier Skill Score)")

    # ── 3. YES vs NO trade decomposition ──
    print()
    print("=" * 70)
    print("YES vs NO TRADE ANALYSIS (separate edge sources)")
    print("=" * 70)

    # Collect all trade opportunities above min edge
    min_edge = 0.05
    yes_trades = []
    no_trades = []

    for d in data:
        yes_edge = d["model_prob"] - d["market_price"]
        no_edge = d["market_price"] - d["model_prob"]

        if yes_edge >= min_edge and d["market_price"] > 0.02:
            entry = d["market_price"]
            won = d["is_actual"]
            if 0.02 < entry < 0.98:
                bet = 100
                pnl = ((bet / entry - bet) * 0.98) if won else -bet
                yes_trades.append(
                    {
                        **d,
                        "side": "YES",
                        "entry": entry,
                        "won": won,
                        "pnl": pnl,
                        "edge": yes_edge,
                    }
                )

        if no_edge >= min_edge and d["market_price"] < 0.98:
            entry = 1 - d["market_price"]
            won = not d["is_actual"]
            if 0.02 < entry < 0.98:
                bet = 100
                pnl = ((bet / entry - bet) * 0.98) if won else -bet
                no_trades.append(
                    {
                        **d,
                        "side": "NO",
                        "entry": entry,
                        "won": won,
                        "pnl": pnl,
                        "edge": no_edge,
                    }
                )

    for label, trades_list in [("YES", yes_trades), ("NO", no_trades)]:
        if not trades_list:
            print(f"\n  {label} trades: none above {min_edge:.0%} edge")
            continue

        tw = sum(1 for t in trades_list if t["won"])
        tl = len(trades_list) - tw
        tp = sum(t["pnl"] for t in trades_list)
        twag = len(trades_list) * 100
        avg_edge = sum(t["edge"] for t in trades_list) / len(trades_list)
        avg_entry = sum(t["entry"] for t in trades_list) / len(trades_list)

        print(f"\n  {label} TRADES (model_prob {'>' if label == 'YES' else '<'} market_price)")
        print(f"  {'-' * 50}")
        print(f"  Trades:     {len(trades_list)} ({tw}W / {tl}L)")
        print(f"  Win Rate:   {tw / len(trades_list):.1%}")
        print(f"  Avg Edge:   {avg_edge:.1%}")
        print(f"  Avg Entry:  {avg_entry:.2f}")
        print(f"  P&L:        ${tp:+,.2f}")
        print(f"  ROI:        {tp / twag * 100:+.1f}%")

        # Breakdown by entry price tier
        tiers = [
            ("Lotto (<10¢)", 0.0, 0.10),
            ("Core (10-50¢)", 0.10, 0.50),
            ("Expensive (>50¢)", 0.50, 1.00),
        ]
        print(f"\n  {'Tier':<22} {'N':>5} {'Win%':>6} {'P&L':>10} {'ROI':>7}")
        print(f"  {'-' * 55}")
        for tier_name, tier_lo, tier_hi in tiers:
            tier_t = [t for t in trades_list if tier_lo <= t["entry"] < tier_hi]
            if not tier_t:
                continue
            tw2 = sum(1 for t in tier_t if t["won"])
            tp2 = sum(t["pnl"] for t in tier_t)
            wr2 = tw2 / len(tier_t) if tier_t else 0
            roi2 = tp2 / (len(tier_t) * 100) * 100
            print(f"  {tier_name:<22} {len(tier_t):>5} {wr2:>5.0%} ${tp2:>+9.2f} {roi2:>+6.1f}%")

    # Combined
    all_trades = yes_trades + no_trades
    if all_trades:
        tw = sum(1 for t in all_trades if t["won"])
        tp = sum(t["pnl"] for t in all_trades)
        print(f"\n  COMBINED: {len(all_trades)} trades ({tw}W / {len(all_trades) - tw}L)")
        print(f"  Win Rate:   {tw / len(all_trades):.1%}")
        print(f"  P&L:        ${tp:+,.2f}")
        print(f"  ROI:        {tp / (len(all_trades) * 100) * 100:+.1f}%")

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

    # ── 6. Brier score by city ──
    print()
    print("=" * 70)
    print("BRIER SCORE BY CITY (model vs market, lower = better)")
    print("=" * 70)

    by_city_all = defaultdict(list)
    for d in data:
        by_city_all[d["city"]].append(d)

    print(f"  {'City':<15} {'N':>5} {'Model':>7} {'Market':>7} {'Winner':>8}")
    print(f"  {'-' * 48}")
    for city in sorted(by_city_all):
        cd = by_city_all[city]
        mb = sum((d["model_prob"] - (1.0 if d["is_actual"] else 0.0)) ** 2 for d in cd) / len(cd)
        mkb = sum((d["market_price"] - (1.0 if d["is_actual"] else 0.0)) ** 2 for d in cd) / len(cd)
        winner = "Model" if mb < mkb else "Market"
        print(f"  {city:<15} {len(cd):>5} {mb:>7.4f} {mkb:>7.4f} {winner:>8}")

    # ── 7. Brier score by lead ──
    print()
    print("=" * 70)
    print("BRIER SCORE BY LEAD TIME")
    print("=" * 70)

    by_lead_all = defaultdict(list)
    for d in data:
        by_lead_all[d["lead_hours"]].append(d)

    print(f"  {'Lead':>6} {'N':>5} {'Model':>7} {'Market':>7} {'Winner':>8}")
    print(f"  {'-' * 40}")
    for lead in sorted(by_lead_all):
        ld = by_lead_all[lead]
        mb = sum((d["model_prob"] - (1.0 if d["is_actual"] else 0.0)) ** 2 for d in ld) / len(ld)
        mkb = sum((d["market_price"] - (1.0 if d["is_actual"] else 0.0)) ** 2 for d in ld) / len(ld)
        winner = "Model" if mb < mkb else "Market"
        print(f"  D-{lead // 24:<3} {len(ld):>5} {mb:>7.4f} {mkb:>7.4f} {winner:>8}")

    # ── 8. Verdict ──
    print()
    print("=" * 70)
    if actuals and brier_n > 0:
        overall_edge = avg_model - avg_market
        brier_winner = "MODEL" if m_brier < mkt_brier else "MARKET"
        print("VERDICT")
        print("-" * 70)
        print(
            f"  Winner bucket edge:  {overall_edge:+.1%} ({'model' if overall_edge > 0 else 'market'})"
        )
        print(f"  Brier score winner:  {brier_winner} ({m_brier:.4f} vs {mkt_brier:.4f})")
        if yes_trades or no_trades:
            yes_pnl = sum(t["pnl"] for t in yes_trades) if yes_trades else 0
            no_pnl = sum(t["pnl"] for t in no_trades) if no_trades else 0
            print(f"  YES trade P&L:       ${yes_pnl:+,.2f} ({len(yes_trades)} trades)")
            print(f"  NO trade P&L:        ${no_pnl:+,.2f} ({len(no_trades)} trades)")
        print()
        if m_brier < mkt_brier and overall_edge > 0:
            print("  Both metrics positive — model has genuine edge over market.")
        elif m_brier < mkt_brier:
            print("  Brier positive but winner-bucket negative — edge is in")
            print("  probability calibration (NO trades), not winner identification (YES trades).")
        elif overall_edge > 0:
            print("  Winner-bucket positive but Brier negative — model overconfident")
            print("  on losing buckets. Edge may not survive in practice.")
        else:
            print("  Both metrics negative — no demonstrated edge over market.")
        print()
        print(
            f"  Sample: {n_dates} city-dates, {len(actuals)} actuals, {brier_n} bucket comparisons"
        )
        print(f"  CAUTION: {n_dates} city-dates is small. Need 100+ for reliable conclusions.")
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

        # D-1 only
        print("\n\n" + "#" * 70)
        print("# D-1 ONLY")
        print("#" * 70)
        analyze_edge(data, lead_filter=24)
