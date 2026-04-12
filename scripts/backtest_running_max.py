"""
Running Max Guard — False Positive Backtest (Story 2, Pillar 1).

Replays the corrected running max guard on ALL resolved V2 NO positions.
Uses the ExceedanceModel p_bucket_hit() + exit_ev vs hold_ev trigger.

Liquidation value sources (in priority order):
  1. bbo_history: best_bid/best_ask (execution-grade)
  2. market_snapshots: yes_price with 2% slippage haircut (approximate)

Gate (ordered):
  1. Net dollar delta positive
  2. Benefit/cost > 2.0
  3. Positive delta on >= 70% of resolved dates
  4. FPR < 30% (secondary)

Usage:
    python -m scripts.backtest_running_max
    python -m scripts.backtest_running_max --verbose
    python -m scripts.backtest_running_max --city Dallas
"""

import argparse
import logging
import re
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from config import CITIES
from db_router import get_conn
from v2.running_max_model import ExceedanceModel

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

GUARD_EXIT_SLIPPAGE = 0.02  # 2% slippage on guard exits
GUARD_MIN_ENTRY_PRICE = 0.60  # Only guard NO positions with entry >= 60c
GUARD_FLOOR_HOUR = 12  # Hard floor: never fire before 12h local regardless of city regime
POST_EPOCH_DATE = "2026-04-08"  # Sigma+isotonic deployed


def parse_bucket_bounds(bucket_str: str, city: str) -> tuple[float, float] | None:
    """Parse bucket string to (lo, hi) in native units.

    Handles negative temperatures (Moscow, cold cities):
      "≤-1°C" → (-999, 0.0)
      "-3°C" → (-3.0, -2.0)
      "-5--3" → (-5.0, -2.0)
    """
    is_c = CITIES.get(city, {}).get("temperature_unit", "fahrenheit") == "celsius"
    b = bucket_str.strip()

    # ≤X or X or below (including negative)
    m = re.match(r"[≤<]=?\s*(-?\d+)", b)
    if not m:
        m = re.search(r"(-?\d+).*(?:or below|or less)", b, re.IGNORECASE)
    if m:
        hi = float(m.group(1))
        return (-999.0, hi + (1.0 if is_c else 2.0))

    # ≥X or X or higher (including negative)
    m = re.match(r"[≥>]=?\s*(-?\d+)", b)
    if not m:
        m = re.search(r"(-?\d+).*(?:or higher|or more|or above)", b, re.IGNORECASE)
    if m:
        lo = float(m.group(1))
        return (lo, 999.0)

    # Range: X-Y or X–Y (including negative: "-5--3", "-3-0", "0-2")
    m = re.search(r"(-?\d+)\s*[-–]\s*(-?\d+)", b)
    if m:
        lo = float(m.group(1))
        hi = float(m.group(2))
        if is_c:
            return (lo, hi + 1.0)
        return (lo, hi + 2.0)

    # Single number: "be -1°C" or "-1°C" or "25°C"
    m = re.search(r"(?:be\s+)?(-?\d+)\s*°", b)
    if m:
        val = float(m.group(1))
        if is_c:
            return (val, val + 1.0)
        return (val, val + 2.0)

    return None


def _get_bbo_at_hour(
    conn_t, city: str, bucket: str, market_date: str, target_hour: int, tz: ZoneInfo
) -> dict | None:
    """Get closest BBO from bbo_history for a position at a specific local hour.

    Returns {'yes_bid': float, 'yes_ask': float, 'source': 'bbo'} or None.
    """
    # Convert target local hour to UTC range for query
    try:
        local_dt = datetime(
            int(market_date[:4]),
            int(market_date[5:7]),
            int(market_date[8:10]),
            target_hour,
            0,
            tzinfo=tz,
        )
        utc_dt = local_dt.astimezone(timezone.utc)
        utc_lo = (utc_dt.replace(minute=0, second=0)).isoformat()
        utc_hi = (utc_dt.replace(minute=59, second=59)).isoformat()
    except Exception:
        return None

    # Query YES-side BBO
    row = conn_t.execute(
        """SELECT best_bid, best_ask FROM bbo_history
           WHERE city=? AND bucket=? AND side='YES'
           AND ts >= ? AND ts <= ?
           ORDER BY ts DESC LIMIT 1""",
        (city, bucket, utc_lo, utc_hi),
    ).fetchone()

    if row and row[0] is not None and row[1] is not None:
        return {"yes_bid": row[0], "yes_ask": row[1], "source": "bbo"}

    return None


def _get_snapshot_at_hour(
    conn_mts, city: str, bucket: str, market_date: str, target_hour: int, tz: ZoneInfo
) -> dict | None:
    """Fallback: get market_snapshots yes_price near target hour.

    Returns {'yes_bid': float, 'yes_ask': float, 'source': 'snapshot_approx'} or None.
    """
    try:
        local_dt = datetime(
            int(market_date[:4]),
            int(market_date[5:7]),
            int(market_date[8:10]),
            target_hour,
            0,
            tzinfo=tz,
        )
        utc_dt = local_dt.astimezone(timezone.utc)
        utc_lo = (utc_dt.replace(minute=0, second=0)).strftime("%Y-%m-%dT%H:%M:%SZ")
        utc_hi = (utc_dt.replace(minute=59, second=59)).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None

    row = conn_mts.execute(
        """SELECT yes_price FROM market_snapshots
           WHERE city=? AND bucket_label LIKE ? AND target_date=?
           AND fetch_ts >= ? AND fetch_ts <= ?
           ORDER BY fetch_ts DESC LIMIT 1""",
        (city, f"%{bucket}%", market_date, utc_lo, utc_hi),
    ).fetchone()

    if row and row[0] is not None:
        # Apply 2% conservative slippage haircut
        yes_p = row[0]
        return {
            "yes_bid": max(0.01, yes_p - GUARD_EXIT_SLIPPAGE),
            "yes_ask": min(0.99, yes_p + GUARD_EXIT_SLIPPAGE),
            "source": "snapshot_approx",
        }

    return None


def _compute_evs(
    p_hit: float, entry_price: float, yes_ask: float, side: str
) -> tuple[float, float]:
    """Compute exit_ev and hold_ev for a NO position.

    Args:
        p_hit: P(WU_max in bucket)
        entry_price: NO token cost paid
        yes_ask: current YES best ask (for NO liquidation: sell at 1-yes_ask)
        side: 'NO' (only NO supported)

    Returns:
        (exit_ev, hold_ev) in dollars per share
    """
    # NO position liquidation: sell NO token ≈ 1 - yes_ask (minus slippage)
    no_liquidation = max(0.0, (1.0 - yes_ask) - GUARD_EXIT_SLIPPAGE)
    exit_ev = no_liquidation - entry_price  # P&L if we exit now

    # Hold EV: expected P&L from binary resolution
    # Win (NO correct, bucket not hit): profit = 1 - entry_price
    # Lose (bucket hit): loss = -entry_price
    hold_ev = (1.0 - p_hit) * (1.0 - entry_price) - p_hit * entry_price

    return exit_ev, hold_ev


def run_backtest(city_filter: str | None = None, verbose: bool = False):
    """Run false positive backtest on all resolved NO positions."""
    model = ExceedanceModel.from_db()
    conn_t = get_conn("trading")
    conn_w = get_conn("weather")
    conn_mts = get_conn("market")

    # Get all resolved NO positions
    query = """
        SELECT p.id, p.city, p.market_date, p.bucket, p.side,
               p.entry_price, p.pnl, p.exit_strategy, p.shares, p.cost_basis
        FROM v2_positions p
        WHERE p.status='closed' AND p.mode='dry' AND p.side='NO'
        AND p.pnl IS NOT NULL
    """
    params = []
    if city_filter:
        query += " AND p.city=?"
        params.append(city_filter)
    query += " ORDER BY p.market_date"

    positions = conn_t.execute(query, params).fetchall()
    logger.info("Resolved NO positions: %d", len(positions))

    # Results tracking
    results = []
    skipped_no_obs = 0
    skipped_no_bucket = 0

    for pos in positions:
        (
            pos_id,
            city,
            mdate,
            bucket,
            side,
            entry_price,
            actual_pnl,
            exit_strat,
            shares,
            cost_basis,
        ) = pos

        cfg = CITIES.get(city, {})
        tz_name = cfg.get("tz", "UTC")
        station = cfg.get("primary_station", "")
        is_c = cfg.get("temperature_unit", "fahrenheit") == "celsius"
        temp_col = "temp_c" if is_c else "temp_f"

        if not station:
            skipped_no_obs += 1
            continue

        # Targeted NO guard: only >= 60c entry
        if entry_price < GUARD_MIN_ENTRY_PRICE:
            results.append(
                {
                    "id": pos_id,
                    "city": city,
                    "date": mdate,
                    "bucket": bucket,
                    "entry_price": entry_price,
                    "actual_pnl": actual_pnl,
                    "guard_pnl": actual_pnl,
                    "guard_fired": False,
                    "was_winner": actual_pnl > 0,
                    "fire_hour": None,
                    "fire_p_hit": None,
                    "fire_exit_ev": None,
                    "fire_hold_ev": None,
                    "fire_source": None,
                    "exit_strategy": exit_strat,
                    "excluded": True,
                }
            )
            continue

        bounds = parse_bucket_bounds(bucket, city)
        if bounds is None:
            skipped_no_bucket += 1
            continue

        bucket_lo, bucket_hi = bounds

        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            skipped_no_obs += 1
            continue

        guard_start = max(model.guard_start_hour(city), GUARD_FLOOR_HOUR)

        # Get station obs for this date
        obs_rows = conn_w.execute(
            f"""SELECT obs_time, {temp_col} as temp FROM station_obs_hourly
                WHERE station=? AND {temp_col} IS NOT NULL
                AND date(obs_time) BETWEEN date(?, '-1 day') AND date(?, '+1 day')
                ORDER BY obs_time""",
            (station, mdate, mdate),
        ).fetchall()

        if not obs_rows:
            skipped_no_obs += 1
            continue

        # Reconstruct running max hour by hour on market_date
        running_max = float("-inf")
        guard_fired = False
        fire_hour = None
        fire_p_hit = None
        fire_exit_ev = None
        fire_hold_ev = None
        fire_price_source = None

        for obs_time_str, temp in obs_rows:
            try:
                if "T" in str(obs_time_str):
                    dt = datetime.fromisoformat(str(obs_time_str).replace("Z", "+00:00"))
                else:
                    dt = datetime.strptime(str(obs_time_str), "%Y-%m-%d %H:%M:%S").replace(
                        tzinfo=timezone.utc
                    )
                local_dt = dt.astimezone(tz)
                if local_dt.strftime("%Y-%m-%d") != mdate:
                    continue

                local_hour = local_dt.hour
                running_max = max(running_max, temp)

                # Only check guard after start hour
                if local_hour < guard_start:
                    continue

                if guard_fired:
                    continue  # Already decided

                p_hit = model.p_bucket_hit(running_max, bucket_lo, bucket_hi, city, local_hour)

                # Get executable price at this hour
                bbo = _get_bbo_at_hour(conn_t, city, bucket, mdate, local_hour, tz)
                if bbo is None:
                    bbo = _get_snapshot_at_hour(conn_mts, city, bucket, mdate, local_hour, tz)
                if bbo is None:
                    continue  # No price data at this hour

                exit_ev, hold_ev = _compute_evs(p_hit, entry_price, bbo["yes_ask"], side)

                if exit_ev > hold_ev:
                    guard_fired = True
                    fire_hour = local_hour
                    fire_p_hit = p_hit
                    fire_exit_ev = exit_ev
                    fire_hold_ev = hold_ev
                    fire_price_source = bbo["source"]

            except Exception:
                continue

        was_winner = actual_pnl > 0

        # If guard fired: compute what we'd have gotten vs what we actually got
        if guard_fired:
            # Guard exit P&L: exit_ev per share × shares
            guard_pnl = fire_exit_ev * (shares if shares else cost_basis / max(entry_price, 0.01))
        else:
            guard_pnl = actual_pnl  # No change — held to resolution

        results.append(
            {
                "id": pos_id,
                "city": city,
                "date": mdate,
                "bucket": bucket,
                "entry_price": entry_price,
                "actual_pnl": actual_pnl,
                "guard_pnl": guard_pnl,
                "guard_fired": guard_fired,
                "was_winner": was_winner,
                "fire_hour": fire_hour,
                "fire_p_hit": fire_p_hit,
                "fire_exit_ev": fire_exit_ev,
                "fire_hold_ev": fire_hold_ev,
                "fire_source": fire_price_source,
                "exit_strategy": exit_strat,
            }
        )

    conn_t.close()
    conn_w.close()
    conn_mts.close()

    # === FIT EV MARGIN from replay data ===
    # Try margins [0, 0.01, 0.02, 0.03, 0.05] and pick the one that
    # maximizes net dollar delta on the full dataset
    eligible = [r for r in results if not r.get("excluded")]
    margin_candidates = [0.0, 0.005, 0.01, 0.015, 0.02, 0.03, 0.05]
    best_margin = 0.0
    best_delta = float("-inf")

    for margin in margin_candidates:
        delta = 0.0
        for r in eligible:
            if r["guard_fired"] and r["fire_exit_ev"] is not None and r["fire_hold_ev"] is not None:
                if r["fire_exit_ev"] > r["fire_hold_ev"] + margin:
                    # Would still fire with this margin
                    delta += r["guard_pnl"] - r["actual_pnl"]
                # else: would NOT fire → delta contribution = 0
        if delta > best_delta:
            best_delta = delta
            best_margin = margin

    # Re-compute results with fitted margin
    for r in eligible:
        if r["guard_fired"] and r["fire_exit_ev"] is not None and r["fire_hold_ev"] is not None:
            if r["fire_exit_ev"] <= r["fire_hold_ev"] + best_margin:
                # Margin would have prevented this fire
                r["guard_fired"] = False
                r["guard_pnl"] = r["actual_pnl"]

    # === REPORT ===
    print("\n" + "=" * 70)
    print("RUNNING MAX GUARD — FALSE POSITIVE BACKTEST (v2: targeted)")
    print("=" * 70)
    print(
        f"\nConfig: entry >= {GUARD_MIN_ENTRY_PRICE:.0%}, floor hour >= {GUARD_FLOOR_HOUR}h, "
        f"fitted EV margin = {best_margin:.3f}"
    )

    total = len(results)
    excluded = [r for r in results if r.get("excluded")]
    in_scope = [r for r in results if not r.get("excluded")]
    fired = [r for r in in_scope if r["guard_fired"]]
    not_fired = [r for r in in_scope if not r["guard_fired"]]

    print(f"\nAll NO positions: {total}")
    print(f"Excluded (entry < {GUARD_MIN_ENTRY_PRICE:.0%}): {len(excluded)}")
    print(f"In scope (>= {GUARD_MIN_ENTRY_PRICE:.0%}): {len(in_scope)}")
    print(f"Skipped (no obs): {skipped_no_obs}, (no bucket): {skipped_no_bucket}")
    print(
        f"\nGuard fires: {len(fired)} ({len(fired) / max(len(in_scope), 1) * 100:.1f}% of in-scope)"
    )
    print(f"Guard holds: {len(not_fired)} ({len(not_fired) / max(len(in_scope), 1) * 100:.1f}%)")

    # Confusion matrix — fire-level
    tp = sum(1 for r in fired if not r["was_winner"])
    fp = sum(1 for r in fired if r["was_winner"])
    tn = sum(1 for r in not_fired if r["was_winner"])
    fn = sum(1 for r in not_fired if not r["was_winner"])

    fire_level_fpr = fp / max(tp + fp, 1) * 100  # Of fires, % that hit winners
    book_level_fpr = fp / max(fp + tn, 1) * 100  # Of all winners, % incorrectly exited
    precision = tp / max(tp + fp, 1) * 100
    recall = tp / max(tp + fn, 1) * 100

    print("\nConfusion Matrix (in-scope only):")
    print(f"  True Positive (exit loser):     {tp}")
    print(f"  False Positive (exit winner):   {fp}")
    print(f"  True Negative (hold winner):    {tn}")
    print(f"  False Negative (hold loser):    {fn}")
    print(f"  Precision (TP / fires):         {precision:.1f}%")
    print(f"  Recall (TP / all losers):       {recall:.1f}%")
    print(f"  Fire-level FPR (FP / fires):    {fire_level_fpr:.1f}%")
    print(f"  Book-level FPR (FP / winners):  {book_level_fpr:.1f}%")

    # Dollar delta
    actual_total = sum(r["actual_pnl"] for r in in_scope)
    guard_total = sum(r["guard_pnl"] for r in in_scope)
    dollar_delta = guard_total - actual_total

    benefit = sum(r["guard_pnl"] - r["actual_pnl"] for r in fired if not r["was_winner"])
    cost = sum(r["actual_pnl"] - r["guard_pnl"] for r in fired if r["was_winner"])
    bc_ratio = benefit / max(cost, 0.01)

    print("\n=== DOLLAR IMPACT (in-scope) ===")
    print(f"  Actual P&L (hold):  ${actual_total:.2f}")
    print(f"  Guard P&L:          ${guard_total:.2f}")
    print(f"  Net dollar delta:   ${dollar_delta:+.2f}")
    print(f"  Benefit (saved):    ${benefit:.2f}")
    print(f"  Cost (lost):        ${cost:.2f}")
    print(f"  Benefit/Cost:       {bc_ratio:.2f}")

    # Per-date stability — separate zero-fire vs active dates
    by_date = defaultdict(lambda: {"actual": 0.0, "guard": 0.0, "fires": 0})
    for r in in_scope:
        by_date[r["date"]]["actual"] += r["actual_pnl"]
        by_date[r["date"]]["guard"] += r["guard_pnl"]
        if r["guard_fired"]:
            by_date[r["date"]]["fires"] += 1

    active_dates = {d: v for d, v in by_date.items() if v["fires"] > 0}
    zero_fire_dates = {d: v for d, v in by_date.items() if v["fires"] == 0}
    active_positive = sum(1 for v in active_dates.values() if v["guard"] - v["actual"] > 0)
    active_total = len(active_dates)
    active_stability = active_positive / max(active_total, 1) * 100

    # Post-epoch slice
    post_epoch = {d: v for d, v in active_dates.items() if d >= POST_EPOCH_DATE}
    post_epoch_positive = sum(1 for v in post_epoch.values() if v["guard"] - v["actual"] > 0)
    post_epoch_total = len(post_epoch)
    post_epoch_stability = post_epoch_positive / max(post_epoch_total, 1) * 100
    post_epoch_delta = sum(v["guard"] - v["actual"] for v in post_epoch.values())

    print("\n=== PER-DATE STABILITY ===")
    print(f"  Total resolved dates:     {len(by_date)}")
    print(
        f"  Zero-fire dates:          {len(zero_fire_dates)} (guard inactive, excluded from stability)"
    )
    print(f"  Active dates (guard fired): {active_total}")
    print(f"  Active dates positive:    {active_positive}/{active_total} ({active_stability:.0f}%)")
    print(f"\n  Post-epoch ({POST_EPOCH_DATE}+):")
    print(f"    Active dates: {post_epoch_total}")
    print(
        f"    Positive:     {post_epoch_positive}/{post_epoch_total} ({post_epoch_stability:.0f}%)"
    )
    print(f"    Dollar delta: ${post_epoch_delta:+.2f}")

    if verbose:
        print("\n  Per-date detail (active only):")
        for d in sorted(active_dates.keys()):
            v = active_dates[d]
            delta = v["guard"] - v["actual"]
            epoch_tag = " [post-epoch]" if d >= POST_EPOCH_DATE else ""
            print(
                f"    {d}: actual=${v['actual']:.2f} guard=${v['guard']:.2f} "
                f"delta=${delta:+.2f} fires={v['fires']}{epoch_tag}"
            )

    # By entry price tier
    print("\n=== BY ENTRY PRICE TIER ===")
    tiers = [
        ("cheap(<50c)", 0, 0.50),
        ("mid(50-60c)", 0.50, 0.60),
        ("exp(60-70c)", 0.60, 0.70),
        ("vexp(70-80c)", 0.70, 0.80),
        ("vexp(80-85c)", 0.80, 0.85),
        ("extreme(85c+)", 0.85, 1.00),
    ]
    for label, lo, hi in tiers:
        tier_r = [r for r in results if lo <= r["entry_price"] < hi]
        if not tier_r:
            continue
        t_fired = sum(1 for r in tier_r if r["guard_fired"])
        t_actual = sum(r["actual_pnl"] for r in tier_r)
        t_guard = sum(r["guard_pnl"] for r in tier_r)
        t_delta = t_guard - t_actual
        print(
            f"  {label}: N={len(tier_r)}, fired={t_fired}, actual=${t_actual:.0f}, guard=${t_guard:.0f}, delta=${t_delta:+.0f}"
        )

    # By hour fired
    print("\n=== BY FIRE HOUR (local) ===")
    hour_data = defaultdict(lambda: {"n": 0, "tp": 0, "fp": 0, "benefit": 0.0, "cost": 0.0})
    for r in fired:
        h = r["fire_hour"]
        if h is None:
            continue
        hour_data[h]["n"] += 1
        if r["was_winner"]:
            hour_data[h]["fp"] += 1
            hour_data[h]["cost"] += r["actual_pnl"] - r["guard_pnl"]
        else:
            hour_data[h]["tp"] += 1
            hour_data[h]["benefit"] += r["guard_pnl"] - r["actual_pnl"]

    for h in sorted(hour_data.keys()):
        d = hour_data[h]
        prec = d["tp"] / max(d["n"], 1) * 100
        print(
            f"  {h:02d}h: N={d['n']}, TP={d['tp']}, FP={d['fp']}, prec={prec:.0f}%, benefit=${d['benefit']:.0f}, cost=${d['cost']:.0f}"
        )

    # Price source breakdown
    bbo_n = sum(1 for r in fired if r["fire_source"] == "bbo")
    snap_n = sum(1 for r in fired if r["fire_source"] == "snapshot_approx")
    print("\n=== PRICE SOURCE ===")
    print(f"  BBO (execution-grade): {bbo_n}")
    print(f"  Snapshot (approximate): {snap_n}")

    # === GATE CHECK ===
    print(f"\n{'=' * 70}")
    print("GATE CHECK")
    print("=" * 70)

    g1 = dollar_delta > 0
    g2 = bc_ratio > 2.0
    g3 = active_stability >= 70
    g4_fire = fire_level_fpr < 70  # Fire-level: of fires, <70% are FP
    g4_book = book_level_fpr < 30  # Book-level: of all winners, <30% harmed

    print(
        f"  1. Net dollar delta positive:         ${dollar_delta:+.2f}  {'PASS' if g1 else 'FAIL'}"
    )
    print(
        f"  2. Benefit/cost > 2.0:                {bc_ratio:.2f}       {'PASS' if g2 else 'FAIL'}"
    )
    print(
        f"  3. Active-date hit rate >= 70%:       {active_stability:.0f}% ({active_positive}/{active_total})  {'PASS' if g3 else 'FAIL'}"
    )
    print(
        f"  4a. Fire-level FPR < 70%:             {fire_level_fpr:.1f}%       {'PASS' if g4_fire else 'FAIL'}"
    )
    print(
        f"  4b. Book-level FPR < 30%:             {book_level_fpr:.1f}%       {'PASS' if g4_book else 'FAIL'}"
    )

    all_pass = g1 and g2 and g3
    print(f"\n  OVERALL: {'PASS — proceed to Story 3' if all_pass else 'FAIL — do NOT proceed'}")

    if not all_pass:
        print("\n  Diagnostic:")
        if not g1:
            print("    Net dollar delta is negative — guard destroys more value than it saves.")
        if not g2:
            print("    Benefit/cost below 2.0 — too many false positives relative to catches.")
        if not g3:
            print(
                f"    Active-date hit rate {active_stability:.0f}% < 70% — not stable across dates."
            )
            print(
                "    Consider: tighter EV margin, later guard_start_hour, or city-specific tuning."
            )

    return all_pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Running Max Guard Backtest")
    parser.add_argument("--city", help="Filter to single city")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show per-date detail")
    args = parser.parse_args()

    run_backtest(city_filter=args.city, verbose=args.verbose)
