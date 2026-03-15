"""
Compare old signals (station_daily-trained) vs new WU-trained signals.

For each resolved dry-run order:
1. Load the old order (side, bucket, price, edge, size, P&L)
2. Get the WU-trained model's bucket probabilities from backtest_results
3. Get the market prices at order entry time from market_snapshots
4. Recompute edge, Kelly, sizing with new model probs vs actual market prices
5. Compare: same trade? different edge? different sizing? hypothetical P&L?

Usage:
    python -m scripts.compare_signals           # Full comparison
    python -m scripts.compare_signals --city NYC  # Single city
    python -m scripts.compare_signals --summary   # Summary only
"""

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config
from models.signals import (
    TIER_SIDE_POLICY,
    _get_city_tier,
    _short_label,
    kelly_fraction,
    tier_cap,
)

EDGE_BY_LEAD = {48: 0.02, 24: 0.03, 0: 0.05}
MAX_EDGE = 0.10
BANKROLL = config.BANKROLL


def _resolve_pnl(side: str, price: float, size: float, won: bool) -> float:
    """Compute P&L for a resolved order."""
    if price <= 0.001:
        return 0.0
    shares = size / price
    if won:
        return shares - size
    else:
        return -size


def _bucket_contains_temp(bucket: str, temp: float) -> bool:
    """Check if a temperature falls in a bucket label."""
    # "≤N" or "<=N"
    m = re.match(r"[≤<]=?(\d+)", bucket)
    if m:
        return temp < float(m.group(1)) + 1
    # "≥N" or ">=N"
    m = re.match(r"[≥>]=?(\d+)", bucket)
    if m:
        return temp >= float(m.group(1))
    # "N-M" range
    m = re.match(r"(\d+)-(\d+)", bucket)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        return lo <= temp < hi + 1
    # °C versions
    m = re.match(r"[≤<]=?(-?\d+)°C", bucket)
    if m:
        return temp < float(m.group(1)) + 1
    m = re.match(r"[≥>]=?(-?\d+)°C", bucket)
    if m:
        return temp >= float(m.group(1))
    m = re.match(r"(-?\d+)°C", bucket)
    if m:
        return float(m.group(1)) - 0.5 <= temp < float(m.group(1)) + 0.5
    return False


def load_orders(conn, city_filter=None):
    """Load resolved dry-run orders."""
    query = """
        SELECT id, ts, market_date, bucket, side, price, size_usd,
               resolved, won, pnl, actual_temp, actual_bucket,
               city, edge, lead_hours, resolution_source
        FROM order_log
        WHERE resolved = 1
    """
    params = []
    if city_filter:
        query += " AND city = ?"
        params.append(city_filter)
    query += " ORDER BY market_date, city, bucket"
    rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def load_backtest_probs():
    """Load WU-trained model bucket_probs keyed by (city, date, lead)."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT city, date, lead_hours, bucket_probs,
               actual, actual_bucket, posterior_mean, posterior_std
        FROM backtest_results
        WHERE bucket_probs IS NOT NULL
    """).fetchall()
    conn.close()

    data = {}
    for r in rows:
        key = (r["city"], r["date"], r["lead_hours"])
        bp = json.loads(r["bucket_probs"]) if r["bucket_probs"] else {}
        data[key] = {
            "bucket_probs": bp,
            "actual": r["actual"],
            "actual_bucket": r["actual_bucket"],
            "posterior_mean": r["posterior_mean"],
            "posterior_std": r["posterior_std"],
        }
    return data


def load_snapshot_prices(conn, city, market_date, order_ts):
    """
    Get market prices from the snapshot closest to (but before) the order timestamp.

    order_ts format: "YYYY-MM-DD HH:MM:SS" (local)
    snapshot fetch_ts format: "YYYY-MM-DDTHH:MM:SSZ" (UTC)

    Returns {short_bucket_label: yes_price} dict.
    """
    # Convert order_ts to roughly comparable format
    # Order timestamps are in local time, snapshots in UTC.
    # For comparison purposes, search snapshots near the order time.
    # Since we're looking for relative comparison (not absolute timing),
    # a ±2 hour window is fine.

    # Normalize order_ts to ISO-ish format for string comparison
    order_ts_iso = order_ts.replace(" ", "T") + "Z"

    # Find closest snapshot at or before order time
    rows = conn.execute(
        """
        SELECT bucket_label, yes_price
        FROM market_snapshots
        WHERE city = ? AND market_date = ?
          AND fetch_ts <= ?
          AND yes_price IS NOT NULL
        ORDER BY fetch_ts DESC
        LIMIT 20
    """,
        [city, market_date, order_ts_iso],
    ).fetchall()

    if not rows:
        # Try a wider window — order_ts might be before first snapshot
        rows = conn.execute(
            """
            SELECT bucket_label, yes_price
            FROM market_snapshots
            WHERE city = ? AND market_date = ?
              AND yes_price IS NOT NULL
            ORDER BY fetch_ts ASC
            LIMIT 20
        """,
            [city, market_date],
        ).fetchall()

    prices = {}
    for r in rows:
        short = _short_label(r["bucket_label"])
        if short not in prices:  # Keep most recent per bucket
            prices[short] = r["yes_price"]
    return prices


def regenerate_signal(model_probs, mkt_prices, order_bucket, city):
    """
    Given WU-trained model probs + real market prices at entry time,
    compute what signal the new model would produce for a specific bucket.
    """
    # Match order bucket to model bucket (full question label)
    matched_label = None
    for full_label in model_probs:
        short = _short_label(full_label)
        if short == order_bucket:
            matched_label = full_label
            break

    if not matched_label:
        return None

    our_prob = model_probs.get(matched_label, 0.0)
    mkt_prob = mkt_prices.get(order_bucket, 0.0)

    if mkt_prob is None or mkt_prob <= 0.001:
        return None

    edge = our_prob - mkt_prob

    # Cap edge for Kelly
    clamped_prob = our_prob
    if edge > MAX_EDGE:
        clamped_prob = mkt_prob + MAX_EDGE
    elif edge < -MAX_EDGE:
        clamped_prob = mkt_prob - MAX_EDGE

    kelly = kelly_fraction(clamped_prob, mkt_prob)
    raw_size = round(abs(kelly) * BANKROLL, 2)
    side = "YES" if kelly > 0.001 else "NO" if kelly < -0.001 else "PASS"

    # Tier cap
    if side != "PASS":
        entry_cost = mkt_prob if side == "YES" else (1.0 - mkt_prob)
        capped_size = tier_cap(side, entry_cost, raw_size, BANKROLL)
        tier = "lotto" if entry_cost < 0.10 else "core" if entry_cost <= 0.50 else "expensive"
    else:
        capped_size = 0.0
        tier = "-"

    # City tier side policy
    city_tier = _get_city_tier(city)
    policy = TIER_SIDE_POLICY.get(city_tier, TIER_SIDE_POLICY["T2"])

    if side == "YES":
        factor = policy["yes_factor"]
        min_edge_req = policy.get("yes_min_edge")
        if factor == 0.0:
            side, capped_size = "PASS", 0.0
        elif min_edge_req and abs(edge) < min_edge_req:
            side, capped_size = "PASS", 0.0
        elif factor < 1.0:
            capped_size = round(capped_size * factor, 2)
    elif side == "NO":
        factor = policy["no_factor"]
        if factor != 1.0:
            capped_size = round(capped_size * factor, 2)

    return {
        "our_prob": round(our_prob, 4),
        "mkt_prob": round(mkt_prob, 4),
        "edge": round(edge, 4),
        "kelly": round(kelly, 4),
        "side": side,
        "tier": tier,
        "size_usd": round(capped_size, 2),
        "city_tier": city_tier,
    }


def compute_hypothetical_pnl(new_sig, actual_temp, order_bucket):
    """Compute what P&L would have been with the new signal."""
    if new_sig["side"] == "PASS" or new_sig["size_usd"] <= 0:
        return 0.0, False, "PASS"

    price = new_sig["mkt_prob"] if new_sig["side"] == "YES" else (1.0 - new_sig["mkt_prob"])
    if price <= 0.001:
        return 0.0, False, "PASS"

    temp_in_bucket = _bucket_contains_temp(order_bucket, actual_temp)
    won = temp_in_bucket if new_sig["side"] == "YES" else not temp_in_bucket
    pnl = _resolve_pnl(new_sig["side"], price, new_sig["size_usd"], won)
    return round(pnl, 2), won, new_sig["side"]


def run_comparison(city_filter=None, summary_only=False):
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row

    orders = load_orders(conn, city_filter)
    bt_data = load_backtest_probs()

    if not orders:
        print("No resolved orders found.")
        conn.close()
        return

    # Cache snapshot prices per (city, date, ts)
    snapshot_cache = {}
    results = []
    no_match = 0

    for order in orders:
        city = order["city"]
        date = order["market_date"]
        lead = order["lead_hours"]
        bucket = order["bucket"]
        order_ts = order["ts"]

        # Find matching backtest entry (WU-trained model probs)
        leads_to_try = [lead] if lead is not None else [0, 24, 48]
        bt_entry = None
        matched_lead = None
        for lh in leads_to_try:
            key = (city, date, lh)
            if key in bt_data:
                bt_entry = bt_data[key]
                matched_lead = lh
                break

        if not bt_entry:
            no_match += 1
            continue

        # Get market prices at order entry time
        cache_key = (city, date, order_ts)
        if cache_key not in snapshot_cache:
            snapshot_cache[cache_key] = load_snapshot_prices(conn, city, date, order_ts)
        mkt_prices = snapshot_cache[cache_key]

        if not mkt_prices or bucket not in mkt_prices:
            no_match += 1
            continue

        # Regenerate signal with WU-trained model vs actual market prices
        new_sig = regenerate_signal(bt_entry["bucket_probs"], mkt_prices, bucket, city)
        if not new_sig:
            no_match += 1
            continue

        # Compute hypothetical P&L
        actual_temp = order["actual_temp"] or bt_entry["actual"]
        hyp_pnl, hyp_won, hyp_side = compute_hypothetical_pnl(new_sig, actual_temp, bucket)

        # Edge threshold check
        min_edge = EDGE_BY_LEAD.get(matched_lead, 0.08)
        old_passes = order["edge"] is not None and abs(order["edge"]) >= min_edge
        new_passes = abs(new_sig["edge"]) >= min_edge and new_sig["side"] != "PASS"

        results.append(
            {
                "id": order["id"],
                "city": city,
                "date": date,
                "lead": matched_lead,
                "bucket": bucket,
                # Old (station_daily-trained)
                "old_side": order["side"],
                "old_edge": order["edge"],
                "old_size": order["size_usd"],
                "old_price": order["price"],
                "old_won": order["won"],
                "old_pnl": order["pnl"],
                # New (WU-trained)
                "new_side": new_sig["side"],
                "new_edge": new_sig["edge"],
                "new_size": new_sig["size_usd"],
                "new_our_prob": new_sig["our_prob"],
                "new_mkt_prob": new_sig["mkt_prob"],
                "new_kelly": new_sig["kelly"],
                "new_tier": new_sig["tier"],
                "new_city_tier": new_sig["city_tier"],
                "hyp_pnl": hyp_pnl,
                "hyp_won": hyp_won,
                "hyp_side": hyp_side,
                # Threshold
                "min_edge": min_edge,
                "old_passes": old_passes,
                "new_passes": new_passes,
                # Actual
                "actual_temp": actual_temp,
            }
        )

    conn.close()

    # ── Analysis ──────────────────────────────────────────────────────

    if not results:
        print("No matching orders found.")
        return

    print(f"\n{'=' * 80}")
    print("SIGNAL COMPARISON: Old (station_daily) vs New (WU-trained)")
    print(f"{'=' * 80}")
    print(
        f"Matched orders: {len(results)} / {len(orders)} ({no_match} had no backtest/snapshot data)"
    )

    # ── Summary Stats ─────────────────────────────────────────────────

    old_total_pnl = sum(r["old_pnl"] or 0 for r in results)
    old_total_size = sum(r["old_size"] or 0 for r in results)
    old_wins = sum(1 for r in results if r["old_won"])

    new_would_trade = [r for r in results if r["new_passes"]]
    hyp_total_pnl = sum(r["hyp_pnl"] for r in new_would_trade)
    hyp_total_size = sum(r["new_size"] for r in new_would_trade)
    hyp_wins = sum(1 for r in new_would_trade if r["hyp_won"])
    hyp_n = len(new_would_trade)

    print(f"\n{'─' * 80}")
    print("OVERALL P&L COMPARISON")
    print(f"{'─' * 80}")
    hdr = f"{'Metric':<30} {'Old Model':>15} {'New (WU) Model':>15} {'Delta':>10}"
    print(hdr)
    print(f"{'─' * 30} {'─' * 15} {'─' * 15} {'─' * 10}")
    print(f"{'Trades taken':<30} {len(results):>15} {hyp_n:>15} {hyp_n - len(results):>+10}")
    print(
        f"{'Capital deployed':<30} ${old_total_size:>14,.0f}"
        f" ${hyp_total_size:>14,.0f} ${hyp_total_size - old_total_size:>+9,.0f}"
    )
    print(
        f"{'Total P&L':<30} ${old_total_pnl:>14,.0f}"
        f" ${hyp_total_pnl:>14,.0f} ${hyp_total_pnl - old_total_pnl:>+9,.0f}"
    )
    old_wr = old_wins / len(results) * 100 if results else 0
    new_wr = hyp_wins / hyp_n * 100 if hyp_n else 0
    print(f"{'Win rate':<30} {old_wr:>14.0f}% {new_wr:>14.0f}% {new_wr - old_wr:>+9.0f}%")
    old_roi = old_total_pnl / old_total_size * 100 if old_total_size else 0
    new_roi = hyp_total_pnl / hyp_total_size * 100 if hyp_total_size else 0
    print(f"{'ROI':<30} {old_roi:>14.1f}% {new_roi:>14.1f}% {new_roi - old_roi:>+9.1f}%")

    # ── Trade Agreement ───────────────────────────────────────────────

    same_side = sum(1 for r in results if r["old_side"] == r["new_side"])
    side_flip = sum(
        1 for r in results if r["old_side"] != r["new_side"] and r["new_side"] != "PASS"
    )
    new_pass = sum(1 for r in results if r["new_side"] == "PASS")

    print(f"\n{'─' * 80}")
    print("TRADE AGREEMENT")
    print(f"{'─' * 80}")
    print(f"Same side:     {same_side:>5} ({same_side / len(results) * 100:.0f}%)")
    print(f"Side flipped:  {side_flip:>5} ({side_flip / len(results) * 100:.0f}%)")
    print(f"New → PASS:    {new_pass:>5} ({new_pass / len(results) * 100:.0f}%)")

    # ── Edge Distribution ─────────────────────────────────────────────

    old_edges = [r["old_edge"] for r in results if r["old_edge"] is not None]
    new_edges = [r["new_edge"] for r in results]

    print(f"\n{'─' * 80}")
    print("EDGE DISTRIBUTION")
    print(f"{'─' * 80}")
    if old_edges:
        print(f"{'Stat':<20} {'Old Edge':>12} {'New Edge':>12}")
        print(f"{'─' * 20} {'─' * 12} {'─' * 12}")
        print(f"{'Mean':<20} {np.mean(old_edges):>12.3f} {np.mean(new_edges):>12.3f}")
        print(f"{'Median':<20} {np.median(old_edges):>12.3f} {np.median(new_edges):>12.3f}")
        print(f"{'Std':<20} {np.std(old_edges):>12.3f} {np.std(new_edges):>12.3f}")
        print(f"{'Min':<20} {min(old_edges):>12.3f} {min(new_edges):>12.3f}")
        print(f"{'Max':<20} {max(old_edges):>12.3f} {max(new_edges):>12.3f}")

    # ── Per-City Breakdown ────────────────────────────────────────────

    cities = sorted(set(r["city"] for r in results))
    print(f"\n{'─' * 80}")
    print("PER-CITY COMPARISON")
    print(f"{'─' * 80}")
    print(
        f"{'City':<14} {'Old#':>4} {'Old P&L':>10}"
        f" {'New#':>4} {'New P&L':>10} {'Delta':>10} {'Agree':>6}"
    )
    print(f"{'─' * 14} {'─' * 4} {'─' * 10} {'─' * 4} {'─' * 10} {'─' * 10} {'─' * 6}")

    for city in cities:
        city_r = [r for r in results if r["city"] == city]
        o_pnl = sum(r["old_pnl"] or 0 for r in city_r)
        n_trades = [r for r in city_r if r["new_passes"]]
        n_pnl = sum(r["hyp_pnl"] for r in n_trades)
        agree = sum(1 for r in city_r if r["old_side"] == r["new_side"])
        print(
            f"{city:<14} {len(city_r):>4} ${o_pnl:>9,.0f}"
            f" {len(n_trades):>4} ${n_pnl:>9,.0f}"
            f" ${n_pnl - o_pnl:>+9,.0f} {agree}/{len(city_r):>3}"
        )

    # ── Trades the new model would SKIP ───────────────────────────────

    skipped = [r for r in results if not r["new_passes"]]
    if skipped:
        skip_pnl = sum(r["old_pnl"] or 0 for r in skipped)
        skip_wins = sum(1 for r in skipped if r["old_won"])
        print(f"\n{'─' * 80}")
        print(f"TRADES NEW MODEL WOULD SKIP ({len(skipped)} orders, old P&L: ${skip_pnl:,.0f})")
        print(f"{'─' * 80}")
        print(
            f"  Win rate of skipped:"
            f" {skip_wins}/{len(skipped)}"
            f" ({skip_wins / len(skipped) * 100:.0f}%)"
        )
        old_e = [r["old_edge"] for r in skipped if r["old_edge"] is not None]
        new_e = [r["new_edge"] for r in skipped]
        if old_e:
            print(f"  Average old edge:    {np.mean(old_e):.3f}")
        print(f"  Average new edge:    {np.mean(new_e):.3f}")

        if not summary_only:
            print(
                f"\n  {'ID':>4} {'City':<12} {'Date':<12}"
                f" {'Bucket':<8} {'Side':<4}"
                f" {'Old Edge':>9} {'New Edge':>9} {'Old P&L':>9}"
            )
            for r in sorted(skipped, key=lambda x: abs(x["old_pnl"] or 0), reverse=True)[:15]:
                oe = r["old_edge"] or 0
                print(
                    f"  {r['id']:>4} {r['city']:<12}"
                    f" {r['date']:<12} {r['bucket']:<8}"
                    f" {r['old_side']:<4} {oe:>+9.3f}"
                    f" {r['new_edge']:>+9.3f}"
                    f" ${r['old_pnl'] or 0:>+8,.0f}"
                )

    # ── Side Flips ────────────────────────────────────────────────────

    flipped = [r for r in results if r["old_side"] != r["new_side"] and r["new_side"] != "PASS"]
    if flipped and not summary_only:
        print(f"\n{'─' * 80}")
        print(f"SIDE FLIPS ({len(flipped)} orders)")
        print(f"{'─' * 80}")
        print(
            f"  {'ID':>4} {'City':<12} {'Date':<12}"
            f" {'Bucket':<8} {'Old':>4} {'New':>4}"
            f" {'Old Edge':>9} {'New Edge':>9} {'Old P&L':>9}"
        )
        for r in sorted(flipped, key=lambda x: abs(x["old_pnl"] or 0), reverse=True):
            oe = r["old_edge"] or 0
            print(
                f"  {r['id']:>4} {r['city']:<12}"
                f" {r['date']:<12} {r['bucket']:<8}"
                f" {r['old_side']:>4} {r['new_side']:>4}"
                f" {oe:>+9.3f} {r['new_edge']:>+9.3f}"
                f" ${r['old_pnl'] or 0:>+8,.0f}"
            )

    # ── Biggest P&L Differences ───────────────────────────────────────

    if not summary_only:
        traded_both = [r for r in results if r["new_passes"]]
        if traded_both:
            traded_both.sort(
                key=lambda r: r["hyp_pnl"] - (r["old_pnl"] or 0),
                reverse=True,
            )
            print(f"\n{'─' * 80}")
            print("BIGGEST P&L CHANGES (new model trades that differ most)")
            print(f"{'─' * 80}")
            print(
                f"  {'City':<12} {'Date':<12} {'Bucket':<8}"
                f" {'Side':>7} {'Old P&L':>9} {'New P&L':>9}"
                f" {'Delta':>9} {'Old Edge':>9} {'New Edge':>9}"
            )
            show = traded_both[:10] + traded_both[-5:]
            for i, r in enumerate(show):
                if i == 10:
                    print(f"  {'...':^80}")
                delta = r["hyp_pnl"] - (r["old_pnl"] or 0)
                side_str = f"{r['old_side']}/{r['new_side']}"
                oe = r["old_edge"] or 0
                print(
                    f"  {r['city']:<12} {r['date']:<12}"
                    f" {r['bucket']:<8} {side_str:>7}"
                    f" ${r['old_pnl'] or 0:>+8,.0f}"
                    f" ${r['hyp_pnl']:>+8,.0f}"
                    f" ${delta:>+8,.0f}"
                    f" {oe:>+9.3f} {r['new_edge']:>+9.3f}"
                )

    # ── Edge Threshold Analysis ───────────────────────────────────────

    print(f"\n{'─' * 80}")
    print("EDGE THRESHOLD FILTER IMPACT")
    print(f"{'─' * 80}")
    for lead, threshold in sorted(EDGE_BY_LEAD.items()):
        lead_r = [r for r in results if r["lead"] == lead]
        if not lead_r:
            continue
        old_pass = sum(1 for r in lead_r if r["old_passes"])
        new_pass = sum(1 for r in lead_r if r["new_passes"])
        label = f"D-{lead // 24}"
        print(
            f"  {label} (≥{threshold * 100:.0f}% edge):"
            f" old passes {old_pass}/{len(lead_r)},"
            f" new passes {new_pass}/{len(lead_r)}"
        )

    # ── New Model All Signals (what it WOULD trade on same dates) ─────

    # For each (city, date), show ALL buckets where the new model has edge
    if not summary_only:
        print(f"\n{'─' * 80}")
        print("NEW MODEL OPPORTUNITIES (all buckets with edge above threshold)")
        print(f"{'─' * 80}")
        seen = set()
        for r in results:
            cd_key = (r["city"], r["date"], r["lead"])
            if cd_key in seen:
                continue
            seen.add(cd_key)

            bt_key = (r["city"], r["date"], r["lead"])
            if bt_key not in bt_data:
                continue
            bt = bt_data[bt_key]

            # Get snapshot prices for this city-date
            # Use first order's timestamp for this city-date
            first_order = next(
                o for o in orders if o["city"] == r["city"] and o["market_date"] == r["date"]
            )
            cache_key = (r["city"], r["date"], first_order["ts"])
            if cache_key not in snapshot_cache:
                continue
            mkt = snapshot_cache[cache_key]

            min_edge = EDGE_BY_LEAD.get(r["lead"], 0.08)
            opps = []
            for full_label, prob in bt["bucket_probs"].items():
                short = _short_label(full_label)
                mp = mkt.get(short, 0.0)
                if mp is None or mp <= 0.001:
                    continue
                edge = prob - mp
                if abs(edge) >= min_edge:
                    side = "YES" if edge > 0 else "NO"
                    opps.append((short, prob, mp, edge, side))

            if opps:
                opps.sort(key=lambda x: abs(x[3]), reverse=True)
                print(
                    f"\n  {r['city']} {r['date']}"
                    f" D-{r['lead'] // 24} (threshold={min_edge * 100:.0f}%):"
                )
                for b, p, mp, e, s in opps[:5]:
                    print(f"    {b:>8}: model={p:.3f} mkt={mp:.3f} edge={e:+.3f} → {s}")

    print(f"\n{'=' * 80}")

    # Store snapshot_cache for use outside
    return results, snapshot_cache


def main():
    parser = argparse.ArgumentParser(description="Compare old vs WU-trained signals")
    parser.add_argument("--city", help="Filter to one city")
    parser.add_argument(
        "--summary", action="store_true", help="Summary only (hide individual trades)"
    )
    args = parser.parse_args()
    # Need to reload snapshot_cache in load_snapshot_prices,
    # so pass cache through closure
    global snapshot_cache
    snapshot_cache = {}
    run_comparison(city_filter=args.city, summary_only=args.summary)


# Module-level cache for snapshot prices
snapshot_cache = {}

if __name__ == "__main__":
    main()
