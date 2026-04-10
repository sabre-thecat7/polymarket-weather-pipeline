"""Simulate exit strategies on resolved V2 dry-run positions.

Replays market_snapshot price paths for each position and simulates:
  B: Convergence TP (exit at +N cents profit)
  C: Running max guard (exit when obs approaches bucket)
  D: Alpha decay partial exit (sell down by time bucket)
  LOTTO: YES lotto with/without spread size reduction

Segments results by: region (US/INTL), tier (lotto/core/expensive),
edge bucket, lead (D-0/D-1/D-2), side (YES/NO).

Usage:
    python -m scripts.sim_exit_strategies
    python -m scripts.sim_exit_strategies --strategy B --verbose
    python -m scripts.sim_exit_strategies --city Istanbul
"""

import argparse
import logging
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn

log = logging.getLogger(__name__)

# ── Constants ───────────────────────────────────────────────

EXIT_SLIPPAGE = 0.02  # 2% slippage on simulated exits


def _parse_ts(ts: str) -> datetime:
    """Parse ISO timestamp to UTC datetime. Handles Z suffix and microseconds."""
    if not ts:
        return datetime.min.replace(tzinfo=timezone.utc)
    ts = ts.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return datetime.min.replace(tzinfo=timezone.utc)


US_CITIES = {
    "NYC",
    "Chicago",
    "Dallas",
    "Miami",
    "Atlanta",
    "Seattle",
    "Toronto",
    "Austin",
    "Denver",
    "Houston",
    "Los Angeles",
    "San Francisco",
}

CONVERGENCE_TP_THRESHOLDS = [0.03, 0.05, 0.07, 0.10, 0.15]  # cents profit

ALPHA_DECAY_SCHEDULE = [
    # (hours_before_peak, sell_fraction)
    (12, 0.25),  # D-0 morning: sell 25%
    (6, 0.25),  # D-0 afternoon: sell 25%
    (0, 0.0),  # Hold remaining 50% to resolution
]


# ── Data Loading ────────────────────────────────────────────


def load_positions(city_filter=None, lead_filter=None):
    """Load all resolved dry positions with order metadata."""
    conn = get_conn("trading")
    try:
        query = """
            SELECT p.id, p.city, p.market_date, p.bucket, p.side,
                   p.entry_price, p.cost_basis, p.shares, p.pnl,
                   p.created_at, p.exit_price, p.exit_ts,
                   p.exit_strategy, p.clob_token_id,
                   o.lead_hours, o.edge, o.signal_source, o.local_hour
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'closed' AND p.mode = 'dry'
        """
        params = []
        if city_filter:
            query += " AND p.city = ?"
            params.append(city_filter)
        if lead_filter is not None:
            if lead_filter == "d0":
                query += " AND o.lead_hours < 12"
            elif lead_filter == "d1":
                query += " AND o.lead_hours >= 12 AND o.lead_hours < 36"
            elif lead_filter == "d2":
                query += " AND o.lead_hours >= 36"

        query += " ORDER BY p.created_at"
        rows = conn.execute(query, params).fetchall()

        positions = []
        for r in rows:
            positions.append(
                {
                    "id": r[0],
                    "city": r[1],
                    "market_date": r[2],
                    "bucket": r[3],
                    "side": r[4],
                    "entry_price": r[5],
                    "cost_basis": r[6],
                    "shares": r[7],
                    "pnl": r[8],
                    "created_at": r[9],
                    "exit_price": r[10],
                    "exit_ts": r[11],
                    "exit_strategy": r[12],
                    "clob_token_id": r[13],
                    "lead_hours": r[14],
                    "edge": r[15],
                    "signal_source": r[16],
                    "local_hour": r[17],
                }
            )
        return positions
    finally:
        conn.close()


def load_d2_signals():
    """Load D-2 shadow signals (no positions — simulate as if traded)."""
    conn = get_conn("trading")
    try:
        rows = conn.execute("""
            SELECT id, city, market_date, bucket, side, mkt_prob, edge,
                   signal_source, lead_hours, local_hour, ts
            FROM v2_signals
            WHERE lead_hours >= 36
            ORDER BY ts
        """).fetchall()

        signals = []
        for r in rows:
            # Simulate position from signal
            mkt_prob = r[5] or 0
            if mkt_prob <= 0:
                continue
            entry = mkt_prob if r[4] == "YES" else (1.0 - mkt_prob)
            shares = 10.0 / entry if entry > 0 else 0  # Simulate $10 per signal
            signals.append(
                {
                    "id": f"sig_{r[0]}",
                    "city": r[1],
                    "market_date": r[2],
                    "bucket": r[3],
                    "side": r[4],
                    "entry_price": entry,
                    "cost_basis": entry * shares,
                    "shares": shares,
                    "pnl": None,
                    "created_at": r[10],
                    "exit_price": None,
                    "exit_ts": None,
                    "exit_strategy": "hold",
                    "clob_token_id": None,
                    "lead_hours": r[8],
                    "edge": r[6],
                    "signal_source": r[7],
                    "local_hour": r[9],
                }
            )
        return signals
    finally:
        conn.close()


def load_price_path(city, market_date, bucket):
    """Load 10-min price path from market_snapshots for a specific bucket.

    Returns list of (timestamp_str, yes_price) sorted by time.
    """
    conn = get_conn("market")
    try:
        # Match full question text containing " be {bucket} " or "between {bucket}"
        # Avoids LIKE '%10°C%' matching '≤10°C' or '≥10°C'
        rows = conn.execute(
            """SELECT fetch_ts, yes_price FROM market_snapshots
            WHERE city = ? AND market_date = ?
            AND (bucket_label LIKE ? OR bucket_label LIKE ?)
            ORDER BY fetch_ts""",
            [city, market_date, f"%be {bucket} on%", f"%between {bucket}%"],
        ).fetchall()

        if not rows:
            # Fallback: try "or higher" / "or below" patterns for edge buckets
            rows = conn.execute(
                """SELECT fetch_ts, yes_price FROM market_snapshots
                WHERE city = ? AND market_date = ?
                AND (bucket_label LIKE ? OR bucket_label LIKE ?)
                ORDER BY fetch_ts""",
                [city, market_date, f"%{bucket} or %", f"%{bucket}?%"],
            ).fetchall()

        if not rows:
            # Last resort: exact match on short label
            rows = conn.execute(
                """SELECT fetch_ts, yes_price FROM market_snapshots
                WHERE city = ? AND market_date = ? AND bucket_label = ?
                ORDER BY fetch_ts""",
                [city, market_date, bucket],
            ).fetchall()

        return [(r[0], r[1]) for r in rows]
    finally:
        conn.close()


def load_station_obs(city, date_str):
    """Load hourly station observations for running max simulation.

    Returns list of (hour, temperature) in local time.
    """
    city_cfg = config.CITIES.get(city, {})
    station = city_cfg.get("primary_station", "")

    if not station:
        return []

    conn = get_conn("weather")
    try:
        rows = conn.execute(
            """SELECT obs_time, temp_f, temp_c
            FROM station_obs_hourly
            WHERE station = ? AND DATE(obs_time) = ?
            ORDER BY obs_time""",
            [station, date_str],
        ).fetchall()

        result = []
        is_celsius = city_cfg.get("temperature_unit", "fahrenheit") == "celsius"
        for r in rows:
            temp = r[2] if is_celsius and r[2] is not None else r[1]
            if temp is not None:
                result.append((r[0], float(temp)))
        return result
    finally:
        conn.close()


# ── Segmentation ────────────────────────────────────────────


def classify_position(pos):
    """Classify a position into segments."""
    entry = pos["entry_price"] or 0
    edge = abs(pos["edge"] or 0)
    lead = pos["lead_hours"] or 0

    return {
        "region": "US" if pos["city"] in US_CITIES else "INTL",
        "tier": ("lotto" if entry < 0.10 else "core" if entry < 0.50 else "expensive"),
        "edge_bucket": (
            "3-5%"
            if edge < 0.05
            else "5-10%"
            if edge < 0.10
            else "10-15%"
            if edge < 0.15
            else "15%+"
        ),
        "lead": ("D-0" if lead < 12 else "D-1" if lead < 36 else "D-2"),
        "side": pos["side"],
    }


# ── Strategy Simulators ────────────────────────────────────


def resolve_binary_pnl(pos, price_path):
    """Compute binary resolution P&L from price path endpoint.

    Uses the actual pnl from DB if available, otherwise infers from
    final price (>0.95 = YES won, <0.05 = NO won).
    """
    if pos["pnl"] is not None:
        return pos["pnl"]

    if not price_path:
        return None

    final_yes = price_path[-1][1]
    side = pos["side"]
    entry = pos["entry_price"]
    shares = pos["shares"]

    if final_yes >= 0.95:
        # YES won
        pnl = (1.0 - entry) * shares if side == "YES" else -entry * shares
    elif final_yes <= 0.05:
        # NO won
        pnl = -entry * shares if side == "YES" else (1.0 - entry) * shares
    else:
        return None  # Not resolved

    return pnl


def sim_hold(pos, price_path):
    """Baseline: hold to binary resolution."""
    pnl = resolve_binary_pnl(pos, price_path)
    return {"strategy": "hold", "pnl": pnl, "exit_time": None, "exit_price": None}


def sim_convergence_tp(pos, price_path, tp_threshold):
    """Strategy B: exit when profit reaches tp_threshold.

    For NO: profit when (1 - yes_price) > entry_price + tp_threshold
    For YES: profit when yes_price > entry_price + tp_threshold
    """
    if not price_path:
        return sim_hold(pos, price_path)

    entry = pos["entry_price"]
    shares = pos["shares"]
    side = pos["side"]
    entry_dt = _parse_ts(pos["created_at"] or "")

    for ts, yes_price in price_path:
        # Only consider prices after entry
        if _parse_ts(ts) < entry_dt:
            continue
        if yes_price is None:
            continue

        if side == "YES":
            current_value = yes_price
        else:
            current_value = 1.0 - yes_price

        profit_per_share = current_value - entry

        if profit_per_share >= tp_threshold:
            # Apply exit slippage
            exit_value = current_value * (1.0 - EXIT_SLIPPAGE)
            pnl = (exit_value - entry) * shares
            return {
                "strategy": f"conv_tp_{int(tp_threshold * 100)}c",
                "pnl": pnl,
                "exit_time": ts,
                "exit_price": exit_value,
            }

    # TP never triggered — fall through to binary resolution
    return sim_hold(pos, price_path)


def sim_alpha_decay(pos, price_path):
    """Strategy D: partial exits as alpha decays toward peak.

    Sells 25% at D-0 morning (12h before peak), 25% at D-0 afternoon
    (6h before peak). Holds remaining 50% to resolution.
    """
    if not price_path:
        return sim_hold(pos, price_path)

    city_cfg = config.CITIES.get(pos["city"], {})
    tz_str = city_cfg.get("tz", "UTC")
    peak_hour = 15  # 3pm local

    try:
        mdate = datetime.strptime(pos["market_date"], "%Y-%m-%d")
        tz = ZoneInfo(tz_str)
        peak_dt = mdate.replace(hour=peak_hour, tzinfo=tz)
    except Exception:
        return sim_hold(pos, price_path)

    entry = pos["entry_price"]
    total_shares = pos["shares"]
    side = pos["side"]
    entry_dt = _parse_ts(pos["created_at"] or "")

    partial_pnl = 0.0
    shares_remaining = total_shares
    sold_any = False

    for hours_before, sell_frac in ALPHA_DECAY_SCHEDULE:
        if sell_frac <= 0:
            continue

        cutoff = peak_dt - timedelta(hours=hours_before)

        # Find first price at or after cutoff
        for ts, yes_price in price_path:
            ts_dt = _parse_ts(ts)
            if ts_dt < entry_dt or yes_price is None:
                continue
            if ts_dt >= cutoff:
                if side == "YES":
                    current_value = yes_price
                else:
                    current_value = 1.0 - yes_price

                exit_value = current_value * (1.0 - EXIT_SLIPPAGE)
                shares_to_sell = total_shares * sell_frac
                partial_pnl += (exit_value - entry) * shares_to_sell
                shares_remaining -= shares_to_sell
                sold_any = True
                break

    # Remaining shares: hold to binary resolution
    hold_pnl = resolve_binary_pnl(pos, price_path)
    if hold_pnl is not None and total_shares > 0:
        hold_per_share = hold_pnl / total_shares
        remaining_pnl = hold_per_share * shares_remaining
    else:
        remaining_pnl = 0

    total_pnl = partial_pnl + remaining_pnl

    if not sold_any:
        return sim_hold(pos, price_path)

    return {
        "strategy": "alpha_decay",
        "pnl": total_pnl,
        "exit_time": "partial",
        "exit_price": None,
    }


def sim_running_max_guard(pos, price_path, obs_data):
    """Strategy C: exit when running max approaches bucket boundary.

    For NO: exit 50% when running_max > bucket_bottom - 2,
            exit remaining when running_max > bucket_bottom.
    For YES: exit when running_max moves far from bucket.
    """
    if not price_path or not obs_data:
        return sim_hold(pos, price_path)

    from models.signals import parse_bucket_boundaries

    lo, hi = parse_bucket_boundaries(pos["bucket"], None)
    if lo == 0 and hi == 0:
        # Try parsing the short label
        from utils import parse_short_bucket

        lo, hi = parse_short_bucket(pos["bucket"])

    if lo == 0 and hi == 0:
        return sim_hold(pos, price_path)

    entry = pos["entry_price"]
    total_shares = pos["shares"]
    side = pos["side"]
    entry_dt = _parse_ts(pos["created_at"] or "")

    running_max = -999
    partial_pnl = 0.0
    shares_remaining = total_shares
    half_exited = False

    # Build time→price lookup from price path (keyed by minute)
    price_at_time = {}
    for ts, yes_price in price_path:
        if yes_price is not None:
            price_at_time[ts[:16]] = yes_price  # Truncate to minute

    for obs_ts, temp in obs_data:
        if _parse_ts(obs_ts) < entry_dt:
            continue

        running_max = max(running_max, temp)
        obs_minute = obs_ts[:16]

        # Find nearest price
        yes_now = None
        for ts_key, yp in price_at_time.items():
            if ts_key <= obs_minute:
                yes_now = yp

        if yes_now is None:
            continue

        if side == "NO":
            current_value = 1.0 - yes_now

            # Running max approaching bucket bottom
            if not half_exited and running_max > lo - 2:
                exit_value = current_value * (1.0 - EXIT_SLIPPAGE)
                shares_to_sell = total_shares * 0.50
                partial_pnl += (exit_value - entry) * shares_to_sell
                shares_remaining -= shares_to_sell
                half_exited = True

            # Running max entered bucket
            if half_exited and running_max >= lo:
                exit_value = current_value * (1.0 - EXIT_SLIPPAGE)
                partial_pnl += (exit_value - entry) * shares_remaining
                return {
                    "strategy": "running_max",
                    "pnl": partial_pnl,
                    "exit_time": obs_ts,
                    "exit_price": exit_value,
                }

    # Guard never fully triggered — compute remaining from binary
    hold_pnl = resolve_binary_pnl(pos, price_path)
    if hold_pnl is not None and total_shares > 0:
        hold_per_share = hold_pnl / total_shares
        remaining_pnl = hold_per_share * shares_remaining
    else:
        remaining_pnl = 0

    total_pnl = partial_pnl + remaining_pnl

    if not half_exited:
        return sim_hold(pos, price_path)

    return {
        "strategy": "running_max",
        "pnl": total_pnl,
        "exit_time": "partial",
        "exit_price": None,
    }


# ── Main Simulation Engine ─────────────────────────────────


def run_simulation(positions, strategies=None, verbose=False):
    """Run all strategies on all positions. Returns results dict."""

    if strategies is None:
        strategies = ["hold", "B", "C", "D"]

    results = defaultdict(list)  # strategy_name → [result_dicts]
    price_path_cache = {}
    obs_cache = {}

    total = len(positions)
    skipped = 0

    for i, pos in enumerate(positions):
        if verbose and i % 100 == 0:
            print(f"  Processing {i}/{total}...", flush=True)

        city = pos["city"]
        mdate = pos["market_date"]
        bucket = pos["bucket"]
        cache_key = (city, mdate, bucket)

        # Load price path (cached)
        if cache_key not in price_path_cache:
            price_path_cache[cache_key] = load_price_path(city, mdate, bucket)
        price_path = price_path_cache[cache_key]

        if not price_path:
            skipped += 1
            continue

        seg = classify_position(pos)

        # Hold baseline
        hold_result = sim_hold(pos, price_path)
        if hold_result["pnl"] is None:
            skipped += 1
            continue

        hold_result.update(seg)
        hold_result["pos_id"] = pos["id"]
        hold_result["city"] = city
        hold_result["bucket"] = bucket
        hold_result["entry_price"] = pos["entry_price"]
        hold_result["cost_basis"] = pos["cost_basis"]
        results["hold"].append(hold_result)

        # Strategy B: Convergence TP (multiple thresholds)
        if "B" in strategies:
            for tp in CONVERGENCE_TP_THRESHOLDS:
                r = sim_convergence_tp(pos, price_path, tp)
                r.update(seg)
                r["pos_id"] = pos["id"]
                r["city"] = city
                results[f"conv_tp_{int(tp * 100)}c"].append(r)

        # Strategy C: Running max guard
        if "C" in strategies:
            obs_key = (city, mdate)
            if obs_key not in obs_cache:
                obs_cache[obs_key] = load_station_obs(city, mdate)
            obs = obs_cache[obs_key]

            r = sim_running_max_guard(pos, price_path, obs)
            r.update(seg)
            r["pos_id"] = pos["id"]
            r["city"] = city
            results["running_max"].append(r)

        # Strategy D: Alpha decay
        if "D" in strategies:
            r = sim_alpha_decay(pos, price_path)
            r.update(seg)
            r["pos_id"] = pos["id"]
            r["city"] = city
            results["alpha_decay"].append(r)

    if skipped > 0:
        log.warning("Skipped %d/%d positions (no price path or unresolved)", skipped, total)

    return dict(results)


# ── Reporting ───────────────────────────────────────────────


def compute_stats(result_list):
    """Compute aggregate stats from a list of result dicts."""
    pnls = [r["pnl"] for r in result_list if r["pnl"] is not None]
    if not pnls:
        return None

    n = len(pnls)
    wins = sum(1 for p in pnls if p > 0)
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = sum(p for p in pnls if p < 0)
    total_pnl = sum(pnls)
    avg_pnl = total_pnl / n if n > 0 else 0
    wr = wins / n * 100 if n > 0 else 0
    pf = abs(gross_profit / gross_loss) if gross_loss != 0 else float("inf")

    # Triggered count (non-hold exits)
    triggered = sum(1 for r in result_list if r.get("exit_time") is not None)

    return {
        "n": n,
        "wins": wins,
        "wr": wr,
        "pnl": total_pnl,
        "avg": avg_pnl,
        "pf": pf,
        "triggered": triggered,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
    }


def print_comparison_table(results, segment_key=None):
    """Print strategy comparison table, optionally segmented."""

    strategies = sorted(results.keys())
    print(f"\n{'=' * 100}")

    if segment_key:
        print(f"SEGMENTED BY: {segment_key}")
        # Group by segment value
        segments = set()
        for strat in strategies:
            for r in results[strat]:
                segments.add(r.get(segment_key, "?"))
        segments = sorted(segments)

        for seg_val in segments:
            print(f"\n--- {segment_key} = {seg_val} ---")
            header = f"{'Strategy':>20s} {'N':>6s} {'WR':>7s} {'PnL':>10s} {'Avg':>8s} {'PF':>6s} {'Trig':>6s}"
            print(header)
            print("-" * len(header))
            for strat in strategies:
                filtered = [r for r in results[strat] if r.get(segment_key) == seg_val]
                stats = compute_stats(filtered)
                if stats and stats["n"] > 0:
                    print(
                        f"{strat:>20s} {stats['n']:>6d} {stats['wr']:>6.1f}% "
                        f"${stats['pnl']:>9.2f} ${stats['avg']:>7.2f} "
                        f"{stats['pf']:>5.2f} {stats['triggered']:>6d}"
                    )
    else:
        print("AGGREGATE")
        header = f"{'Strategy':>20s} {'N':>6s} {'WR':>7s} {'PnL':>10s} {'Avg':>8s} {'PF':>6s} {'Trig':>6s}"
        print(header)
        print("-" * len(header))
        for strat in strategies:
            stats = compute_stats(results[strat])
            if stats and stats["n"] > 0:
                print(
                    f"{strat:>20s} {stats['n']:>6d} {stats['wr']:>6.1f}% "
                    f"${stats['pnl']:>9.2f} ${stats['avg']:>7.2f} "
                    f"{stats['pf']:>5.2f} {stats['triggered']:>6d}"
                )

    print(f"{'=' * 100}")


# ── Entry Point ─────────────────────────────────────────────


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    parser = argparse.ArgumentParser(description="Simulate exit strategies on V2 positions")
    parser.add_argument("--city", type=str, help="Filter by city")
    parser.add_argument("--lead", type=str, choices=["d0", "d1", "d2"], help="Filter by lead")
    parser.add_argument("--strategy", type=str, help="Run specific strategy (B, C, D, all)")
    parser.add_argument("--include-d2", action="store_true", help="Include D-2 shadow signals")
    parser.add_argument("--verbose", action="store_true", help="Show progress")
    args = parser.parse_args()

    strategies = ["hold", "B", "C", "D"]
    if args.strategy and args.strategy != "all":
        strategies = ["hold", args.strategy]

    # Load positions
    print("Loading positions...")
    positions = load_positions(city_filter=args.city, lead_filter=args.lead)
    print(f"  {len(positions)} resolved dry positions")

    if args.include_d2:
        d2_signals = load_d2_signals()
        print(f"  {len(d2_signals)} D-2 shadow signals (simulated)")
        positions.extend(d2_signals)

    if not positions:
        print("No positions to simulate.")
        return

    # Run simulation
    print(f"Running {len(strategies)} strategies on {len(positions)} positions...")
    results = run_simulation(positions, strategies=strategies, verbose=args.verbose)

    # Print aggregate
    print_comparison_table(results)

    # Print segmented views
    for seg in ["side", "tier", "region", "lead", "edge_bucket"]:
        print_comparison_table(results, segment_key=seg)

    # Print top 10 biggest differences (hold vs best strategy)
    print(f"\n{'=' * 100}")
    print("TOP 10: Positions where exit strategy saved the most vs hold")
    print("-" * 100)

    hold_by_id = {r["pos_id"]: r["pnl"] for r in results.get("hold", [])}
    best_saves = []
    for strat, strat_results in results.items():
        if strat == "hold":
            continue
        for r in strat_results:
            pid = r["pos_id"]
            hold_pnl = hold_by_id.get(pid)
            if hold_pnl is not None and r["pnl"] is not None:
                saved = r["pnl"] - hold_pnl
                if saved > 0:
                    best_saves.append((saved, strat, r["city"], pid, hold_pnl, r["pnl"]))

    best_saves.sort(reverse=True)
    for saved, strat, city, pid, hold_pnl, strat_pnl in best_saves[:10]:
        print(
            f"  +${saved:>7.2f}  {strat:>15s}  {city:>15s}  hold=${hold_pnl:>7.2f} → ${strat_pnl:>7.2f}"
        )

    print(f"\n{'=' * 100}")
    print("TOP 10: Positions where exit strategy cost the most vs hold")
    print("-" * 100)
    worst_costs = []
    for strat, strat_results in results.items():
        if strat == "hold":
            continue
        for r in strat_results:
            pid = r["pos_id"]
            hold_pnl = hold_by_id.get(pid)
            if hold_pnl is not None and r["pnl"] is not None:
                cost = r["pnl"] - hold_pnl
                if cost < 0:
                    worst_costs.append((cost, strat, r["city"], pid, hold_pnl, r["pnl"]))

    worst_costs.sort()
    for cost, strat, city, pid, hold_pnl, strat_pnl in worst_costs[:10]:
        print(
            f"  ${cost:>7.2f}  {strat:>15s}  {city:>15s}  hold=${hold_pnl:>7.2f} → ${strat_pnl:>7.2f}"
        )


if __name__ == "__main__":
    main()
