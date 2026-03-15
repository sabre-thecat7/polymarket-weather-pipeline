"""
Simulate intraday position management exits against resolved dry-run orders.

For each resolved D-0 order:
1. Replay hourly station observations through the day
2. At each hour, compute narrowed posterior → check exit conditions
3. If exit triggered: compute P&L at market price at that hour
4. Compare to actual hold-to-resolution P&L

Exit conditions (from scheduler.py #45):
    YES + truncated (running max above bucket) → EXIT
    NO + floor (running max in bucket, narrowed prob > 40%) → EXIT

Usage:
    python -m scripts.sim_intraday_exits              # All US cities
    python -m scripts.sim_intraday_exits --city NYC   # Single city
    python -m scripts.sim_intraday_exits --verbose     # Show per-order detail
"""

import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from zoneinfo import ZoneInfo

import config
from models.bayesian_temp import BayesianTempModel, narrow_posterior
from models.signals import _short_label, load_market_buckets

# Exit threshold for NO+floor
NO_FLOOR_PROB_THRESHOLD = 0.40


def _load_hourly_obs(conn, station, date_str, tz):
    """Load hourly observations for a station on a local date."""
    rows = conn.execute(
        """SELECT obs_time, temp_f, temp_c FROM station_obs_hourly
           WHERE station = ? AND temp_f IS NOT NULL
           ORDER BY obs_time""",
        (station,),
    ).fetchall()

    obs = []
    for r in rows:
        obs_time_str, temp_f, temp_c = r
        try:
            if "T" in obs_time_str:
                obs_dt = datetime.fromisoformat(obs_time_str.replace("Z", "+00:00"))
            else:
                obs_dt = datetime.strptime(obs_time_str, "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
        except (ValueError, AttributeError):
            continue

        local_dt = obs_dt.astimezone(tz)
        if local_dt.strftime("%Y-%m-%d") != date_str:
            continue

        obs.append(
            {
                "local_hour": local_dt.hour,
                "local_minute": local_dt.minute,
                "local_dt": local_dt,
                "obs_dt_utc": obs_dt,
                "temp_f": temp_f,
                "temp_c": temp_c,
            }
        )

    obs.sort(key=lambda x: x["local_dt"])
    return obs


def _get_market_price_at_time(conn, city, market_date, bucket_label, target_utc):
    """Get market yes_price for a bucket closest to target_utc."""
    target_ts = target_utc.strftime("%Y-%m-%dT%H:%M")

    # Try with Z suffix first, then without
    for suffix in ["Z", ""]:
        row = conn.execute(
            """SELECT yes_price FROM market_snapshots
               WHERE city = ? AND market_date = ? AND bucket_label = ?
               AND fetch_ts <= ?
               ORDER BY fetch_ts DESC LIMIT 1""",
            (city, market_date, bucket_label, target_ts + suffix),
        ).fetchone()
        if row:
            return row[0]
    return None


def simulate_city(city, verbose=False):
    """Simulate intraday exits for all resolved D-0 orders in a city."""
    cfg = config.CITIES.get(city)
    if not cfg:
        return []

    station = cfg["primary_station"]
    is_celsius = cfg.get("temperature_unit") == "celsius"
    tz = ZoneInfo(cfg["tz"])

    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")

    # Get resolved D-0 dry-run orders for this city
    orders = conn.execute(
        """SELECT id, market_date, bucket, side, price, size_usd, pnl, won,
                  actual_temp
           FROM order_log
           WHERE status = 'dry_run' AND resolved = 1 AND city = ?
           AND side IN ('YES', 'NO') AND lead_hours = 0""",
        (city,),
    ).fetchall()

    if not orders:
        conn.close()
        return []

    # Fit model once (for morning priors)
    try:
        model = BayesianTempModel(config.DB_PATH, city=city, use_wu=config.WU_TRAIN_ENABLED)
        model.fit()
    except (ValueError, RuntimeError) as e:
        print(f"  {city}: Cannot fit model: {e}")
        conn.close()
        return []

    results = []

    for order in orders:
        oid, market_date, bucket, side, entry_price, size_usd, hold_pnl, won, actual_temp = order

        # Load hourly obs for this date
        hourly_obs = _load_hourly_obs(conn, station, market_date, tz)
        if len(hourly_obs) < 4:
            continue

        # Load market buckets
        market_buckets = load_market_buckets(market_date, city, config.DB_PATH)
        if not market_buckets:
            continue

        model_buckets = [(b["label"], b["lo"], b["hi"]) for b in market_buckets]

        # Find which full label corresponds to our short bucket
        full_label = None
        bucket_lo = bucket_hi = None
        for b in market_buckets:
            if _short_label(b["label"]) == bucket:
                full_label = b["label"]
                bucket_lo = b["lo"]
                bucket_hi = b["hi"]
                break

        if full_label is None:
            continue

        # Compute morning prior
        try:
            prediction = model.predict_from_db(market_date, lead_hours=0, buckets=model_buckets)
            morning_probs = prediction["bucket_probs"]
        except (ValueError, RuntimeError):
            continue

        # Replay observations hour by hour
        running_max = -999.0
        exit_triggered = False
        exit_hour = None
        exit_reason = None
        exit_market_price = None

        for obs in hourly_obs:
            temp = obs["temp_c"] if (is_celsius and obs["temp_c"] is not None) else obs["temp_f"]
            if is_celsius and obs["temp_c"] is None:
                temp = round((obs["temp_f"] - 32) * 5.0 / 9.0, 1)

            running_max = max(running_max, temp)
            h = obs["local_hour"]
            minute = obs["local_minute"]

            # Narrow posterior
            narrowed = narrow_posterior(
                prior_probs=morning_probs,
                bucket_bounds=model_buckets,
                max_so_far=running_max,
                hour_local=h,
                city=city,
                minute=minute,
            )

            # Check exit conditions
            our_prob = narrowed.get(full_label, 0.0)
            morning_prob = morning_probs.get(full_label, 0.0)
            is_truncated = our_prob == 0.0 and morning_prob > 0.0
            is_floor = our_prob > morning_prob and bucket_lo <= running_max < bucket_hi

            reason = None
            if side == "YES" and is_truncated:
                reason = "YES_truncated"
            elif side == "NO" and is_floor and our_prob > NO_FLOOR_PROB_THRESHOLD:
                reason = "NO_floor"

            if reason:
                # Get market price at this time for exit
                mkt_price = _get_market_price_at_time(
                    conn, city, market_date, full_label, obs["obs_dt_utc"]
                )
                if mkt_price is not None:
                    exit_triggered = True
                    exit_hour = h
                    exit_reason = reason
                    exit_market_price = mkt_price
                    break

        # Compute P&L comparison
        shares = size_usd / entry_price if entry_price > 0 else 0

        if exit_triggered and exit_market_price is not None:
            if side == "YES":
                exit_pnl = (exit_market_price - entry_price) * shares
            else:
                # NO token: entry_price is NO cost, market shows YES price
                no_exit_price = 1.0 - exit_market_price
                exit_pnl = (no_exit_price - entry_price) * shares
        else:
            exit_pnl = hold_pnl  # No exit triggered, same as hold

        pnl_diff = exit_pnl - hold_pnl if exit_triggered else 0.0

        result = {
            "order_id": oid,
            "city": city,
            "date": market_date,
            "bucket": bucket,
            "side": side,
            "entry_price": entry_price,
            "size_usd": size_usd,
            "hold_pnl": hold_pnl,
            "hold_won": won,
            "exit_triggered": exit_triggered,
            "exit_hour": exit_hour,
            "exit_reason": exit_reason,
            "exit_market_price": exit_market_price,
            "exit_pnl": round(exit_pnl, 2) if exit_triggered else None,
            "pnl_diff": round(pnl_diff, 2),
            "saved_money": pnl_diff > 0,
        }
        results.append(result)

        if verbose and exit_triggered:
            print(
                f"  #{oid} {city} {market_date} {side} {bucket} "
                f"entry=${entry_price:.2f} → EXIT@h{exit_hour} ({exit_reason}) "
                f"mkt=${exit_market_price:.2f} | "
                f"Exit P&L=${exit_pnl:+.2f} vs Hold P&L=${hold_pnl:+.2f} "
                f"({'SAVED' if pnl_diff > 0 else 'COST'} ${abs(pnl_diff):.2f})"
            )

    conn.close()
    return results


def print_summary(all_results):
    """Print aggregate simulation results."""
    if not all_results:
        print("No results.")
        return

    total = len(all_results)
    triggered = [r for r in all_results if r["exit_triggered"]]
    not_triggered = [r for r in all_results if not r["exit_triggered"]]

    print(f"\n{'=' * 75}")
    print("INTRADAY POSITION MANAGEMENT — EXIT SIMULATION")
    print(f"{'=' * 75}")
    print(f"  Total D-0 orders analyzed:  {total}")
    print(f"  Exit triggered:             {len(triggered)} ({len(triggered) / total:.0%})")
    print(f"  No exit (hold):             {len(not_triggered)} ({len(not_triggered) / total:.0%})")

    if not triggered:
        print("\n  No exits triggered — nothing to compare.")
        return

    # P&L comparison for triggered exits
    total_exit_pnl = sum(r["exit_pnl"] for r in triggered)
    total_hold_pnl = sum(r["hold_pnl"] for r in triggered)
    total_diff = sum(r["pnl_diff"] for r in triggered)
    saved = [r for r in triggered if r["pnl_diff"] > 0]
    cost = [r for r in triggered if r["pnl_diff"] < 0]

    print(f"\n  --- Triggered Exits ({len(triggered)} orders) ---")
    print(f"  Exit P&L total:    ${total_exit_pnl:+,.2f}")
    print(f"  Hold P&L total:    ${total_hold_pnl:+,.2f}")
    print(
        f"  Difference:        ${total_diff:+,.2f} ({'EXIT WINS' if total_diff > 0 else 'HOLD WINS'})"
    )
    print(f"  Saved money:       {len(saved)}/{len(triggered)} orders")
    if saved:
        print(f"    Total saved:     ${sum(r['pnl_diff'] for r in saved):+,.2f}")
    if cost:
        print(f"    Total cost:      ${sum(r['pnl_diff'] for r in cost):+,.2f}")

    # By exit reason
    by_reason = defaultdict(list)
    for r in triggered:
        by_reason[r["exit_reason"]].append(r)

    print("\n  --- By Exit Reason ---")
    for reason, orders in sorted(by_reason.items()):
        n = len(orders)
        exit_pnl = sum(r["exit_pnl"] for r in orders)
        hold_pnl = sum(r["hold_pnl"] for r in orders)
        diff = sum(r["pnl_diff"] for r in orders)
        n_saved = sum(1 for r in orders if r["pnl_diff"] > 0)
        print(f"  {reason}:")
        print(f"    Orders: {n}, Saved: {n_saved}/{n}")
        print(f"    Exit P&L: ${exit_pnl:+,.2f}  Hold P&L: ${hold_pnl:+,.2f}  Diff: ${diff:+,.2f}")

    # By city
    by_city = defaultdict(list)
    for r in triggered:
        by_city[r["city"]].append(r)

    print("\n  --- By City ---")
    print(f"  {'City':<12} {'N':>3} {'Exit P&L':>10} {'Hold P&L':>10} {'Diff':>10} {'Saved':>6}")
    print(f"  {'-' * 55}")
    for city_name in sorted(by_city.keys()):
        orders = by_city[city_name]
        n = len(orders)
        ep = sum(r["exit_pnl"] for r in orders)
        hp = sum(r["hold_pnl"] for r in orders)
        d = sum(r["pnl_diff"] for r in orders)
        s = sum(1 for r in orders if r["pnl_diff"] > 0)
        print(f"  {city_name:<12} {n:>3} ${ep:>+9,.2f} ${hp:>+9,.2f} ${d:>+9,.2f} {s:>3}/{n}")

    # Exit timing histogram
    print("\n  --- Exit Hour Distribution ---")
    by_hour = defaultdict(int)
    for r in triggered:
        by_hour[r["exit_hour"]] += 1
    for h in sorted(by_hour.keys()):
        bar = "█" * by_hour[h]
        print(f"  {h:>2}:00  {by_hour[h]:>3}  {bar}")

    # Overall portfolio impact
    hold_total = sum(r["hold_pnl"] for r in all_results)
    exit_total = sum(r["exit_pnl"] if r["exit_triggered"] else r["hold_pnl"] for r in all_results)
    print("\n  --- Full Portfolio Impact ---")
    print(f"  Hold everything P&L:      ${hold_total:+,.2f}")
    print(f"  With intraday exits P&L:  ${exit_total:+,.2f}")
    print(f"  Net impact:               ${exit_total - hold_total:+,.2f}")
    print(f"  Verdict: {'INTRADAY EXITS ARE +EV' if exit_total > hold_total else 'HOLD IS BETTER'}")


def main():
    cities = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]
    verbose = "--verbose" in sys.argv or "-v" in sys.argv

    if "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            cities = [sys.argv[idx + 1]]

    if "--all" in sys.argv:
        cities = list(config.CITIES.keys())

    print("Simulating intraday position exits...")
    all_results = []
    for city in cities:
        if city not in config.CITIES:
            continue
        results = simulate_city(city, verbose=verbose)
        all_results.extend(results)
        n_exits = sum(1 for r in results if r["exit_triggered"])
        if results:
            print(f"  {city}: {len(results)} orders, {n_exits} exits triggered")

    print_summary(all_results)


if __name__ == "__main__":
    main()
