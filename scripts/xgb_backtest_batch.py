"""
Overnight XGB walk-forward backtest batch job.

Run via: nohup python -m scripts.xgb_backtest_batch > logs/xgb_backtest.log 2>&1 &

Markers written to logs/xgb_backtest_progress.json after each city.
On completion: logs/xgb_backtest_COMPLETE marker file created.
"""

import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

PROGRESS_FILE = os.path.join("logs", "xgb_backtest_progress.json")
COMPLETE_MARKER = os.path.join("logs", "xgb_backtest_COMPLETE")

ALL_CITIES = list(config.CITIES.keys())


def _update_progress(city, status, elapsed_s, results_count, hit_rate, progress):
    """Write progress marker after each city."""
    progress["cities"][city] = {
        "status": status,
        "elapsed_s": round(elapsed_s, 1),
        "results": results_count,
        "hit_rate": round(hit_rate, 3) if hit_rate else None,
        "completed_at": datetime.now().isoformat(),
    }
    progress["completed"] = sum(
        1 for c in progress["cities"].values() if c["status"] in ("done", "error")
    )
    progress["total"] = len(ALL_CITIES)
    progress["last_updated"] = datetime.now().isoformat()

    with open(PROGRESS_FILE, "w") as f:
        json.dump(progress, f, indent=2)


def _get_completed_cities():
    """Check which cities already have XGB backtest results in DB (for resume)."""
    import sqlite3

    try:
        conn = sqlite3.connect(config.DB_PATH)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS xgb_backtest_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_ts TEXT, city TEXT, date TEXT, lead_hours INTEGER,
                actual REAL, actual_bucket TEXT,
                posterior_mean REAL, posterior_std REAL,
                error REAL, abs_error REAL,
                top_bucket TEXT, top_prob REAL, hit INTEGER,
                model_prob_actual REAL, clim_prob_actual REAL, prob_lift REAL,
                bucket_probs TEXT, clim_probs TEXT, edges TEXT,
                market_edges TEXT, market_prices TEXT, mkt_price_actual REAL,
                ensemble_spread REAL, sigma_scaling REAL, bias_correction REAL,
                used_real_buckets INTEGER
            )
        """)
        rows = conn.execute("SELECT DISTINCT city FROM xgb_backtest_results").fetchall()
        conn.close()
        return {r[0] for r in rows}
    except Exception:
        return set()


def _save_xgb_results(results):
    """Save XGB backtest results to xgb_backtest_results (separate from OLS).

    Called per-city for crash safety. Only clears results for cities in this batch.
    """
    import sqlite3

    run_ts = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS xgb_backtest_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_ts TEXT, city TEXT, date TEXT, lead_hours INTEGER,
                actual REAL, actual_bucket TEXT,
                posterior_mean REAL, posterior_std REAL,
                error REAL, abs_error REAL,
                top_bucket TEXT, top_prob REAL, hit INTEGER,
                model_prob_actual REAL, clim_prob_actual REAL, prob_lift REAL,
                bucket_probs TEXT, clim_probs TEXT, edges TEXT,
                market_edges TEXT, market_prices TEXT, mkt_price_actual REAL,
                ensemble_spread REAL, sigma_scaling REAL, bias_correction REAL,
                used_real_buckets INTEGER
            )
        """)

        # Clear previous XGB results for these cities only
        cities = list({r["city"] for r in results})
        ph = ",".join("?" for _ in cities)
        conn.execute(f"DELETE FROM xgb_backtest_results WHERE city IN ({ph})", cities)

        conn.executemany(
            "INSERT INTO xgb_backtest_results "
            "(run_ts, city, date, lead_hours, actual, actual_bucket, "
            "posterior_mean, posterior_std, error, abs_error, "
            "top_bucket, top_prob, hit, model_prob_actual, "
            "clim_prob_actual, prob_lift, bucket_probs, clim_probs, "
            "edges, market_edges, market_prices, mkt_price_actual, "
            "ensemble_spread, sigma_scaling, bias_correction, used_real_buckets) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    run_ts,
                    r["city"],
                    r["date"],
                    r["lead_hours"],
                    r["actual"],
                    r["actual_bucket"],
                    r["posterior_mean"],
                    r["posterior_std"],
                    r["error"],
                    r["abs_error"],
                    r["top_bucket"],
                    r["top_prob"],
                    1 if r["hit"] else 0,
                    r["model_prob_actual"],
                    r["clim_prob_actual"],
                    r["prob_lift"],
                    json.dumps(r["bucket_probs"]),
                    json.dumps(r["clim_probs"]),
                    json.dumps(r["edges"]),
                    json.dumps(r.get("market_edges")) if r.get("market_edges") else None,
                    json.dumps(r.get("market_prices")) if r.get("market_prices") else None,
                    r.get("mkt_price_actual"),
                    r["ensemble_spread"],
                    r["sigma_scaling"],
                    r["bias_correction"],
                    1 if r.get("used_real_buckets") else 0,
                )
                for r in results
            ],
        )
        conn.commit()
        print(f"\nSaved {len(results)} XGB results to xgb_backtest_results (run_ts={run_ts})")
    finally:
        conn.close()


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--cities", nargs="+", help="Run only these cities (default: all)")
    args = parser.parse_args()

    city_list = args.cities if args.cities else ALL_CITIES

    from scripts.backtester import run_backtest

    os.makedirs("logs", exist_ok=True)

    # Remove completion marker (but keep progress for resume tracking)
    for f in [COMPLETE_MARKER]:
        if os.path.exists(f):
            os.remove(f)

    progress = {
        "started": datetime.now().isoformat(),
        "total": len(city_list),
        "completed": 0,
        "cities": {},
    }

    print("=== XGB Walk-Forward Backtest ===")
    print(f"Started: {datetime.now().isoformat()}")
    print(f"Cities: {len(city_list)}")
    print(f"Progress: {PROGRESS_FILE}")
    print()

    # Check which cities already have results (resume support)
    completed_cities = _get_completed_cities()
    if completed_cities:
        print(f"Resuming: {len(completed_cities)} cities already in DB, skipping")

    all_results = []
    total_start = time.time()

    for i, city in enumerate(city_list, 1):
        # Skip cities already saved to DB (crash recovery)
        if city in completed_cities:
            print(f"[{i}/{len(city_list)}] {city}... SKIP (already in DB)")
            _update_progress(city, "done", 0, 0, None, progress)
            continue

        print(f"[{i}/{len(city_list)}] {city}...", flush=True)
        city_start = time.time()

        try:
            results = run_backtest(city, walk_forward=True, use_wu=True, model_type="xgboost")
            elapsed = time.time() - city_start
            hits = sum(1 for r in results if r["hit"])
            n = len(results)
            hr = hits / n if n > 0 else 0

            print(
                f"  {n} pred, {hits}/{n} hits ({hr:.0%}), {elapsed:.0f}s",
                flush=True,
            )

            # Save per-city immediately (crash-safe)
            if results:
                _save_xgb_results(results)

            all_results.extend(results)
            _update_progress(city, "done", elapsed, n, hr, progress)

        except Exception as e:
            elapsed = time.time() - city_start
            print(f"  ERROR: {e} ({elapsed:.0f}s)", flush=True)
            _update_progress(city, "error", elapsed, 0, None, progress)

    total_elapsed = time.time() - total_start
    print("\n=== Complete ===")
    print(
        f"Total: {len(all_results)} new + {len(completed_cities)} resumed in {total_elapsed:.0f}s"
    )

    if all_results:
        hits = sum(1 for r in all_results if r["hit"])
        print(f"Hit rate (new): {hits}/{len(all_results)} ({hits / len(all_results):.1%})")

    # Write completion marker
    with open(COMPLETE_MARKER, "w") as f:
        json.dump(
            {
                "completed_at": datetime.now().isoformat(),
                "total_results": len(all_results),
                "total_elapsed_s": round(total_elapsed, 1),
                "cities_completed": sum(
                    1 for c in progress["cities"].values() if c["status"] == "done"
                ),
                "cities_errored": sum(
                    1 for c in progress["cities"].values() if c["status"] == "error"
                ),
            },
            f,
            indent=2,
        )
    print(f"Marker: {COMPLETE_MARKER}")


if __name__ == "__main__":
    main()
