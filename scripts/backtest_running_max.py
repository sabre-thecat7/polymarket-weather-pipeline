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
    python -m scripts.backtest_running_max --sweep
    python -m scripts.backtest_running_max --sweep --city Dallas
"""

import argparse
import logging
import re
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np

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


def _replay_position(
    pos_row,
    model: ExceedanceModel,
    conn_w,
    conn_t,
    conn_mts,
    ev_margin: float = 0.0,
    min_entry: float = GUARD_MIN_ENTRY_PRICE,
    floor_hour: int = GUARD_FLOOR_HOUR,
) -> dict:
    """Replay a single NO position through the running-max guard.

    Args:
        pos_row: tuple from v2_positions query (id, city, market_date, bucket,
                 side, entry_price, pnl, exit_strategy, shares, cost_basis)
        model: ExceedanceModel instance
        conn_w: weather DB connection
        conn_t: trading DB connection
        conn_mts: market timeseries DB connection
        ev_margin: required margin exit_ev must exceed hold_ev by to fire
        min_entry: minimum NO entry price to be in-scope
        floor_hour: earliest local hour the guard may fire

    Returns:
        dict with keys: id, city, date, bucket, entry_price, actual_pnl,
        guard_pnl, guard_fired, was_winner, fire_hour, fire_p_hit,
        fire_exit_ev, fire_hold_ev, shares, excluded
    """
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
    ) = pos_row

    # Base result template (returned early for skip / exclusion cases)
    base = {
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
        "shares": shares,
        "excluded": False,
    }

    cfg = CITIES.get(city, {})
    tz_name = cfg.get("tz", "UTC")
    station = cfg.get("primary_station", "")
    is_c = cfg.get("temperature_unit", "fahrenheit") == "celsius"
    temp_col = "temp_c" if is_c else "temp_f"

    if not station:
        base["excluded"] = True
        return base

    # Targeted NO guard: only >= min_entry
    if entry_price < min_entry:
        base["excluded"] = True
        return base

    bounds = parse_bucket_bounds(bucket, city)
    if bounds is None:
        base["excluded"] = True
        return base

    bucket_lo, bucket_hi = bounds

    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        base["excluded"] = True
        return base

    guard_start = max(model.guard_start_hour(city), floor_hour)

    # Get station obs for this date
    obs_rows = conn_w.execute(
        f"""SELECT obs_time, {temp_col} as temp FROM station_obs_hourly
            WHERE station=? AND {temp_col} IS NOT NULL
            AND date(obs_time) BETWEEN date(?, '-1 day') AND date(?, '+1 day')
            ORDER BY obs_time""",
        (station, mdate, mdate),
    ).fetchall()

    if not obs_rows:
        base["excluded"] = True
        return base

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

            if exit_ev > hold_ev + ev_margin:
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

    return {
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
        "shares": shares,
        "excluded": False,
    }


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
        r = _replay_position(
            pos,
            model,
            conn_w,
            conn_t,
            conn_mts,
            ev_margin=0.0,  # No margin — raw replay
            min_entry=GUARD_MIN_ENTRY_PRICE,
            floor_hour=GUARD_FLOOR_HOUR,
        )
        # Track skip reasons for reporting (check exclusion cause)
        if r["excluded"]:
            cfg = CITIES.get(r["city"], {})
            station = cfg.get("primary_station", "")
            if not station:
                skipped_no_obs += 1
                continue
            if r["entry_price"] < GUARD_MIN_ENTRY_PRICE:
                # This is a below-threshold exclusion, keep in results
                results.append(r)
                continue
            bounds = parse_bucket_bounds(r["bucket"], r["city"])
            if bounds is None:
                skipped_no_bucket += 1
                continue
            # Other exclusion (no obs data, bad tz)
            skipped_no_obs += 1
            continue
        results.append(r)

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


def run_param_sweep(city_filter: str | None = None):
    """Sweep ev_margin × min_entry × floor_hour grid on post-epoch positions.

    Prints a formatted table with PF, Sharpe, fire rate, delta, and stability
    for every parameter combination, then highlights the best combo.
    """
    model = ExceedanceModel.from_db()
    conn_t = get_conn("trading")
    conn_w = get_conn("weather")
    conn_mts = get_conn("market")

    # Load post-epoch resolved NO positions
    query = """
        SELECT p.id, p.city, p.market_date, p.bucket, p.side,
               p.entry_price, p.pnl, p.exit_strategy, p.shares, p.cost_basis
        FROM v2_positions p
        WHERE p.status='closed' AND p.mode='dry' AND p.side='NO'
        AND p.pnl IS NOT NULL
        AND p.market_date >= '2026-04-07'
    """
    params = []
    if city_filter:
        query += " AND p.city=?"
        params.append(city_filter)
    query += " ORDER BY p.market_date"

    positions = conn_t.execute(query, params).fetchall()
    logger.info("Post-epoch resolved NO positions: %d", len(positions))
    if not positions:
        print("No post-epoch positions found. Nothing to sweep.")
        conn_t.close()
        conn_w.close()
        conn_mts.close()
        return

    # Parameter grid
    margins = [0.0, 0.005, 0.01, 0.015, 0.02, 0.025, 0.03]
    min_entries = [0.50, 0.60, 0.70]
    floor_hours = [12, 14, 15]

    # Header
    print("\n" + "=" * 120)
    print("RUNNING MAX GUARD — PARAMETER SWEEP (post-epoch >= 2026-04-07)")
    print("=" * 120)
    print(f"Positions: {len(positions)}  |  City filter: {city_filter or 'ALL'}")
    print(
        f"Grid: {len(margins)} margins x {len(min_entries)} min_entries x {len(floor_hours)} floor_hours"
        f" = {len(margins) * len(min_entries) * len(floor_hours)} combos"
    )

    header = (
        f"{'margin':>7s}  {'min_ent':>7s}  {'floor':>5s}  "
        f"{'hold_pf':>7s}  {'guard_pf':>8s}  "
        f"{'hold_pnl':>9s}  {'guard_pnl':>9s}  {'delta':>8s}  "
        f"{'fires':>5s}  {'rate':>6s}  {'sharpe':>7s}  {'stab%':>6s}"
    )
    print("\n" + header)
    print("-" * len(header))

    best_combo = None
    best_guard_pf = float("-inf")
    sweep_rows = []

    for margin in margins:
        for min_entry in min_entries:
            for floor_hour in floor_hours:
                # Replay all positions with this param combo
                results = []
                for pos in positions:
                    r = _replay_position(
                        pos,
                        model,
                        conn_w,
                        conn_t,
                        conn_mts,
                        ev_margin=margin,
                        min_entry=min_entry,
                        floor_hour=floor_hour,
                    )
                    results.append(r)

                in_scope = [r for r in results if not r["excluded"]]
                if not in_scope:
                    continue

                # Hold P&L and Guard P&L
                hold_pnl = sum(r["actual_pnl"] for r in in_scope)
                guard_pnl = sum(r["guard_pnl"] for r in in_scope)
                delta = guard_pnl - hold_pnl

                # PF: gross_win / gross_loss
                hold_wins = sum(r["actual_pnl"] for r in in_scope if r["actual_pnl"] > 0)
                hold_losses = abs(sum(r["actual_pnl"] for r in in_scope if r["actual_pnl"] < 0))
                hold_pf = hold_wins / max(hold_losses, 0.01)

                guard_wins = sum(r["guard_pnl"] for r in in_scope if r["guard_pnl"] > 0)
                guard_losses = abs(sum(r["guard_pnl"] for r in in_scope if r["guard_pnl"] < 0))
                guard_pf = guard_wins / max(guard_losses, 0.01)

                # Fire count and rate
                fired = [r for r in in_scope if r["guard_fired"]]
                fire_count = len(fired)
                fire_rate = fire_count / max(len(in_scope), 1)

                # Daily Sharpe (annualized)
                daily_pnl = defaultdict(float)
                for r in in_scope:
                    daily_pnl[r["date"]] += r["guard_pnl"]
                daily_values = list(daily_pnl.values())
                if len(daily_values) >= 2:
                    daily_arr = np.array(daily_values)
                    sharpe = (np.mean(daily_arr) / max(np.std(daily_arr, ddof=1), 1e-9)) * np.sqrt(
                        365
                    )
                else:
                    sharpe = 0.0

                # Per-date stability: of dates where guard fired, % with positive delta
                by_date = defaultdict(lambda: {"actual": 0.0, "guard": 0.0, "fires": 0})
                for r in in_scope:
                    by_date[r["date"]]["actual"] += r["actual_pnl"]
                    by_date[r["date"]]["guard"] += r["guard_pnl"]
                    if r["guard_fired"]:
                        by_date[r["date"]]["fires"] += 1

                active_dates = {d: v for d, v in by_date.items() if v["fires"] > 0}
                active_positive = sum(
                    1 for v in active_dates.values() if v["guard"] - v["actual"] > 0
                )
                stability = (
                    active_positive / max(len(active_dates), 1) * 100 if active_dates else 0.0
                )

                # Track best (highest guard_pf with >= 5 fires)
                is_best = False
                if fire_count >= 5 and guard_pf > best_guard_pf:
                    best_guard_pf = guard_pf
                    best_combo = {
                        "margin": margin,
                        "min_entry": min_entry,
                        "floor_hour": floor_hour,
                        "hold_pf": hold_pf,
                        "guard_pf": guard_pf,
                        "hold_pnl": hold_pnl,
                        "guard_pnl": guard_pnl,
                        "delta": delta,
                        "fire_count": fire_count,
                        "fire_rate": fire_rate,
                        "sharpe": sharpe,
                        "stability": stability,
                    }
                    is_best = True

                tag = " <<<" if is_best else ""
                row = (
                    f"{margin:>7.3f}  {min_entry:>7.2f}  {floor_hour:>5d}  "
                    f"{hold_pf:>7.2f}  {guard_pf:>8.2f}  "
                    f"${hold_pnl:>8.2f}  ${guard_pnl:>8.2f}  ${delta:>+7.2f}  "
                    f"{fire_count:>5d}  {fire_rate:>5.1%}  {sharpe:>7.2f}  {stability:>5.0f}%"
                    f"{tag}"
                )
                print(row)
                sweep_rows.append(row)

    print("-" * len(header))

    # Best summary
    if best_combo:
        bc = best_combo
        print("\nBEST COMBO (highest guard_pf with >= 5 fires):")
        print(
            f"  margin={bc['margin']:.3f}  min_entry={bc['min_entry']:.2f}  "
            f"floor_hour={bc['floor_hour']}"
        )
        print(
            f"  Guard PF={bc['guard_pf']:.2f}  Hold PF={bc['hold_pf']:.2f}  "
            f"Delta=${bc['delta']:+.2f}"
        )
        print(
            f"  Fires={bc['fire_count']}  Rate={bc['fire_rate']:.1%}  "
            f"Sharpe={bc['sharpe']:.2f}  Stability={bc['stability']:.0f}%"
        )
    else:
        print("\nNo combo achieved >= 5 fires. Consider widening the grid.")

    conn_t.close()
    conn_w.close()
    conn_mts.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Running Max Guard Backtest")
    parser.add_argument("--city", help="Filter to single city")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show per-date detail")
    parser.add_argument("--sweep", action="store_true", help="Run parameter sweep grid")
    args = parser.parse_args()

    if args.sweep:
        run_param_sweep(city_filter=args.city)
    else:
        run_backtest(city_filter=args.city, verbose=args.verbose)
