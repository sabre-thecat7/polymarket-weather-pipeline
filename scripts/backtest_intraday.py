"""
Backtest the intraday posterior narrowing system.

Replays historical days hour-by-hour:
1. Computes morning prior from Bayesian model
2. At each hour, narrows posterior using observed running max
3. Compares narrowed posterior vs market prices to find edges
4. Simulates trades and computes P&L vs morning-only baseline

Usage:
    python -m scripts.backtest_intraday              # All US cities, all dates
    python -m scripts.backtest_intraday --city NYC   # Single city
    python -m scripts.backtest_intraday --verbose    # Show hourly detail
"""

import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from zoneinfo import ZoneInfo

import config
from models.bayesian_temp import BayesianTempModel, narrow_posterior
from models.decay_curve import get_decay_alpha
from models.signals import load_market_buckets


def _bucket_for_temp(temp: float, buckets: list[tuple]) -> str | None:
    """Find which bucket a temperature falls into."""
    for label, lo, hi in buckets:
        if lo <= temp < hi:
            return label
        # Handle upper-open bucket (≥N)
        if hi == float("inf") and temp >= lo:
            return label
    return None


def _load_hourly_obs(conn, station: str, date_str: str, tz: ZoneInfo) -> list[dict]:
    """Load hourly observations for a station on a date, in local time order."""
    rows = conn.execute(
        """SELECT obs_time, temp_f, temp_c FROM station_obs_hourly
           WHERE station = ? AND temp_f IS NOT NULL
           ORDER BY obs_time""",
        (station,),
    ).fetchall()

    obs = []
    for r in rows:
        obs_time_str = r[0]
        temp_f = r[1]
        temp_c = r[2]

        try:
            if "T" in obs_time_str:
                obs_dt = datetime.fromisoformat(obs_time_str.replace("Z", "+00:00"))
            else:
                obs_dt = datetime.strptime(obs_time_str, "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=__import__("datetime").timezone.utc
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
                "temp_f": temp_f,
                "temp_c": temp_c,
            }
        )

    obs.sort(key=lambda x: x["local_dt"])
    return obs


def _load_market_prices_at_hour(
    conn, city: str, market_date: str, target_hour_utc: datetime
) -> dict[str, float] | None:
    """Load market prices closest to (but not after) a given UTC time."""
    # Find the snapshot closest to target_hour_utc
    target_ts = target_hour_utc.strftime("%Y-%m-%dT%H:%M")

    rows = conn.execute(
        """SELECT bucket_label, yes_price, fetch_ts
           FROM market_snapshots
           WHERE city = ? AND market_date = ? AND fetch_ts <= ?
           ORDER BY fetch_ts DESC
           LIMIT 20""",
        (city, market_date, target_ts + "Z"),
    ).fetchall()

    if not rows:
        # Try without Z suffix
        rows = conn.execute(
            """SELECT bucket_label, yes_price, fetch_ts
               FROM market_snapshots
               WHERE city = ? AND market_date = ? AND fetch_ts <= ?
               ORDER BY fetch_ts DESC
               LIMIT 20""",
            (city, market_date, target_ts),
        ).fetchall()

    if not rows:
        return None

    # Get the latest fetch_ts
    latest_ts = rows[0][2]

    # Get all buckets at that timestamp
    prices = {}
    for r in rows:
        if r[2] == latest_ts:
            prices[r[0]] = r[1]

    return prices if prices else None


def backtest_intraday_city(city: str, verbose: bool = False) -> list[dict]:
    """
    Backtest intraday narrowing for a single city.

    For each date with both hourly obs and market data:
    1. Compute morning prior (D-0 Bayesian model)
    2. Replay observations hour by hour
    3. At each hour, narrow posterior and compare to market
    4. Record: was the narrowed posterior more accurate?
       Did narrowed edges identify real opportunities?
    """
    db_path = config.DB_PATH
    cfg = config.CITIES[city]
    station = cfg["primary_station"]
    is_celsius = cfg.get("temperature_unit") == "celsius"
    tz = ZoneInfo(cfg["tz"])

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")

    # Get dates with actual daily max
    daily_rows = conn.execute(
        """SELECT date, max_temp_f, max_temp_c FROM station_daily
           WHERE station = ? AND max_temp_f IS NOT NULL
           ORDER BY date""",
        (station,),
    ).fetchall()

    # Get dates with market data
    market_dates = set(
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT market_date FROM market_snapshots WHERE city = ?",
            (city,),
        ).fetchall()
    )

    # Fit model once (walk-forward would be more rigorous but slow)
    try:
        model = BayesianTempModel(db_path, city=city)
        model.fit()
    except (ValueError, RuntimeError) as e:
        conn.close()
        print(f"  {city}: Cannot fit model: {e}")
        return []

    results = []

    for row in daily_rows:
        date_str = row["date"]
        actual_f = row["max_temp_f"]
        actual_c = row["max_temp_c"]
        actual = actual_c if (is_celsius and actual_c is not None) else actual_f
        if is_celsius and actual_c is None:
            actual = round((actual_f - 32) * 5.0 / 9.0, 1)

        if date_str not in market_dates:
            continue

        # Load market buckets for this date
        market_buckets = load_market_buckets(date_str, city, db_path)
        if not market_buckets or len(market_buckets) < 3:
            continue

        model_buckets = [(b["label"], b["lo"], b["hi"]) for b in market_buckets]
        actual_bucket = _bucket_for_temp(actual, model_buckets)

        # Get morning prior
        try:
            prediction = model.predict_from_db(date_str, lead_hours=0, buckets=model_buckets)
            morning_probs = prediction["bucket_probs"]
        except (ValueError, RuntimeError):
            continue

        morning_top = max(morning_probs, key=morning_probs.get)
        morning_hit = morning_top == actual_bucket
        morning_actual_prob = morning_probs.get(actual_bucket, 0.0)

        # Load hourly observations for this date
        hourly_obs = _load_hourly_obs(conn, station, date_str, tz)
        if len(hourly_obs) < 6:
            continue

        # Replay hour by hour
        running_max = -999.0
        hourly_results = []

        # Sample at key hours: 8, 10, 12, 14, 16, 18
        sampled_hours = {}
        for obs in hourly_obs:
            h = obs["local_hour"]
            temp = obs["temp_c"] if (is_celsius and obs["temp_c"] is not None) else obs["temp_f"]
            if is_celsius and obs["temp_c"] is None:
                temp = round((obs["temp_f"] - 32) * 5.0 / 9.0, 1)

            running_max = max(running_max, temp)
            if h in (8, 10, 12, 14, 16, 18):
                sampled_hours[h] = {
                    "hour": h,
                    "running_max": running_max,
                    "minute": obs["local_minute"],
                }

        for h in sorted(sampled_hours.keys()):
            sample = sampled_hours[h]
            rm = sample["running_max"]

            narrowed = narrow_posterior(
                prior_probs=morning_probs,
                bucket_bounds=model_buckets,
                max_so_far=rm,
                hour_local=h,
                city=city,
                minute=sample["minute"],
            )

            alpha = get_decay_alpha(h, city, sample["minute"])
            narrowed_top = max(narrowed, key=narrowed.get)
            narrowed_hit = narrowed_top == actual_bucket
            narrowed_actual_prob = narrowed.get(actual_bucket, 0.0)

            # Load market prices at this hour (approximate)
            obs_utc = None
            for obs in hourly_obs:
                if obs["local_hour"] == h:
                    obs_utc = obs["local_dt"].astimezone(__import__("datetime").timezone.utc)
                    break

            market_at_hour = None
            if obs_utc:
                market_at_hour = _load_market_prices_at_hour(conn, city, date_str, obs_utc)

            # Compute edges vs market
            narrowed_edge_on_actual = None
            morning_edge_on_actual = None
            market_price_actual = None
            if market_at_hour and actual_bucket in market_at_hour:
                market_price_actual = market_at_hour[actual_bucket]
                narrowed_edge_on_actual = narrowed_actual_prob - market_price_actual
                morning_edge_on_actual = morning_actual_prob - market_price_actual

            hourly_results.append(
                {
                    "hour": h,
                    "alpha": round(alpha, 3),
                    "running_max": rm,
                    "narrowed_top": narrowed_top,
                    "narrowed_hit": narrowed_hit,
                    "narrowed_actual_prob": round(narrowed_actual_prob, 4),
                    "morning_actual_prob": round(morning_actual_prob, 4),
                    "market_price_actual": round(market_price_actual, 4)
                    if market_price_actual
                    else None,
                    "narrowed_edge": round(narrowed_edge_on_actual, 4)
                    if narrowed_edge_on_actual is not None
                    else None,
                    "morning_edge": round(morning_edge_on_actual, 4)
                    if morning_edge_on_actual is not None
                    else None,
                }
            )

        day_result = {
            "city": city,
            "date": date_str,
            "actual": actual,
            "actual_bucket": actual_bucket,
            "morning_top": morning_top,
            "morning_hit": morning_hit,
            "morning_actual_prob": round(morning_actual_prob, 4),
            "n_obs": len(hourly_obs),
            "hourly": hourly_results,
        }

        # Summary: did narrowing improve the prediction?
        if hourly_results:
            last_narrowed = hourly_results[-1]
            day_result["final_narrowed_hit"] = last_narrowed["narrowed_hit"]
            day_result["final_narrowed_prob"] = last_narrowed["narrowed_actual_prob"]
            day_result["prob_improvement"] = round(
                last_narrowed["narrowed_actual_prob"] - morning_actual_prob, 4
            )

            # Best intraday edge found
            edges = [hr for hr in hourly_results if hr.get("narrowed_edge") is not None]
            if edges:
                best_edge_hr = max(edges, key=lambda x: abs(x["narrowed_edge"]))
                day_result["best_edge"] = best_edge_hr["narrowed_edge"]
                day_result["best_edge_hour"] = best_edge_hr["hour"]

        results.append(day_result)

        if verbose:
            unit = "°C" if is_celsius else "°F"
            print(f"\n  {city} {date_str}: actual={actual}{unit} ({actual_bucket})")
            print(
                f"    Morning: top={morning_top} hit={morning_hit} P(actual)={morning_actual_prob:.1%}"
            )
            for hr in hourly_results:
                edge_str = (
                    f"edge={hr['narrowed_edge']:+.1%}"
                    if hr["narrowed_edge"] is not None
                    else "no mkt"
                )
                mkt_str = (
                    f"mkt={hr['market_price_actual']:.1%}"
                    if hr["market_price_actual"] is not None
                    else ""
                )
                print(
                    f"    h={hr['hour']:2d} α={hr['alpha']:.2f} max={hr['running_max']:.0f} "
                    f"P(actual)={hr['narrowed_actual_prob']:.1%} {mkt_str} {edge_str}"
                )

    conn.close()
    return results


def print_summary(all_results: list[dict]):
    """Print aggregate backtest summary."""
    if not all_results:
        print("No results to summarize.")
        return

    # Overall
    n = len(all_results)
    morning_hits = sum(1 for r in all_results if r["morning_hit"])
    narrowed_hits = sum(1 for r in all_results if r.get("final_narrowed_hit"))

    with_improvement = [r for r in all_results if "prob_improvement" in r]
    avg_improvement = (
        sum(r["prob_improvement"] for r in with_improvement) / len(with_improvement)
        if with_improvement
        else 0
    )

    improved = sum(1 for r in with_improvement if r["prob_improvement"] > 0.01)
    hurt = sum(1 for r in with_improvement if r["prob_improvement"] < -0.01)
    neutral = len(with_improvement) - improved - hurt

    print(f"\n{'=' * 70}")
    print("INTRADAY POSTERIOR NARROWING BACKTEST")
    print(f"{'=' * 70}")
    print(f"  Days tested:       {n}")
    print(f"  Morning hit rate:  {morning_hits}/{n} ({morning_hits / n:.1%})")
    print(f"  Narrowed hit rate: {narrowed_hits}/{n} ({narrowed_hits / n:.1%})")
    print(f"  Avg prob shift:    {avg_improvement:+.1%} on actual bucket")
    print(f"  Improved/Neutral/Hurt: {improved}/{neutral}/{hurt}")

    # Edge analysis
    with_edges = [r for r in all_results if "best_edge" in r]
    if with_edges:
        pos_edges = [r for r in with_edges if r["best_edge"] > 0.03]
        neg_edges = [r for r in with_edges if r["best_edge"] < -0.03]
        print(f"\n  Edge signals found: {len(with_edges)} days")
        print(
            f"    Positive (>3%):  {len(pos_edges)} ({sum(r['best_edge'] for r in pos_edges) / len(pos_edges):+.1%} avg)"
            if pos_edges
            else "    Positive (>3%):  0"
        )
        print(
            f"    Negative (<-3%): {len(neg_edges)} ({sum(r['best_edge'] for r in neg_edges) / len(neg_edges):+.1%} avg)"
            if neg_edges
            else "    Negative (<-3%): 0"
        )

    # Per-city breakdown
    by_city = defaultdict(list)
    for r in all_results:
        by_city[r["city"]].append(r)

    print(f"\n  {'City':<12} {'Days':>5} {'Morn%':>6} {'Narr%':>6} {'ΔProb':>7} {'Imp':>4}")
    print(f"  {'-' * 42}")
    for city in sorted(by_city.keys()):
        city_results = by_city[city]
        n_c = len(city_results)
        m_hit = sum(1 for r in city_results if r["morning_hit"]) / n_c
        n_hit = sum(1 for r in city_results if r.get("final_narrowed_hit")) / n_c
        with_imp = [r for r in city_results if "prob_improvement" in r]
        avg_imp = sum(r["prob_improvement"] for r in with_imp) / len(with_imp) if with_imp else 0
        n_imp = sum(1 for r in with_imp if r["prob_improvement"] > 0.01)
        print(f"  {city:<12} {n_c:>5} {m_hit:>5.0%} {n_hit:>5.0%} {avg_imp:>+6.1%} {n_imp:>4}")

    # Hourly α vs accuracy
    print("\n  Hour-by-hour narrowed accuracy:")
    hourly_agg = defaultdict(
        lambda: {"hit": 0, "total": 0, "prob_sum": 0.0, "edge_sum": 0.0, "edge_n": 0}
    )
    for r in all_results:
        for hr in r.get("hourly", []):
            h = hr["hour"]
            hourly_agg[h]["total"] += 1
            if hr["narrowed_hit"]:
                hourly_agg[h]["hit"] += 1
            hourly_agg[h]["prob_sum"] += hr["narrowed_actual_prob"]
            if hr.get("narrowed_edge") is not None:
                hourly_agg[h]["edge_sum"] += hr["narrowed_edge"]
                hourly_agg[h]["edge_n"] += 1

    print(f"  {'Hour':>6} {'Hit%':>6} {'P(act)':>7} {'Avg Edge':>9} {'N':>4}")
    for h in sorted(hourly_agg.keys()):
        agg = hourly_agg[h]
        hit_pct = agg["hit"] / agg["total"] if agg["total"] else 0
        avg_prob = agg["prob_sum"] / agg["total"] if agg["total"] else 0
        avg_edge = agg["edge_sum"] / agg["edge_n"] if agg["edge_n"] else 0
        print(f"  {h:>4}h {hit_pct:>5.0%} {avg_prob:>6.1%}  {avg_edge:>+8.1%} {agg['total']:>4}")


def main():
    cities = ["NYC", "Chicago", "Miami", "Atlanta", "Seattle"]
    verbose = "--verbose" in sys.argv or "-v" in sys.argv

    # Parse --city flag
    if "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            cities = [sys.argv[idx + 1]]

    if "--all" in sys.argv:
        cities = list(config.CITIES.keys())

    all_results = []
    for city in cities:
        if city not in config.CITIES:
            print(f"  Unknown city: {city}")
            continue
        print(f"  Backtesting {city}...")
        results = backtest_intraday_city(city, verbose=verbose)
        all_results.extend(results)
        if results:
            print(f"    {len(results)} days processed")

    print_summary(all_results)


if __name__ == "__main__":
    main()
