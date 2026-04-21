"""
A/B comparison: backtest WITH vs WITHOUT new NWP models (GraphCast, MetNo).

Restricts to the ~90-day overlap window where all models have data,
then runs walk-forward backtest twice:
  A) Standard 75% threshold (new models excluded)
  B) Lowered 20% threshold (new models included)

Compares hit rate, MAE, and model prob on actual bucket.

Usage:
    python -m scripts.compare_new_models
    python -m scripts.compare_new_models --city London
    python -m scripts.compare_new_models --all
"""

import os
import sqlite3
import sys
from datetime import datetime

import numpy as np
from scipy.stats import norm

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_conn, get_path
from models.bayesian_temp import BayesianTempModel
from scripts.backtester import (
    _bucket_for_temp,
    _get_buckets_for_city,
    _load_real_buckets_map,
)

NEW_MODELS = {"gfs_graphcast025", "metno_seamless"}
DEFAULT_CITIES = ["NYC", "London", "Paris", "Tokyo", "Munich", "Tel Aviv"]


def find_overlap_window(city: str) -> tuple:
    """Find the date range where new models overlap with station obs."""
    station = config.CITIES[city]["primary_station"]
    conn = get_conn("weather")
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        """
        SELECT MIN(f.valid_date) as min_d, MAX(f.valid_date) as max_d
        FROM nwp_forecasts f
        JOIN station_daily s ON f.valid_date = s.date AND s.station = ?
            AND s.source IN ('iem', 'obs_rollup', 'open_meteo')
        WHERE f.model IN ('gfs_graphcast025', 'metno_seamless')
            AND f.city = ? AND f.high_f IS NOT NULL AND s.max_temp_f IS NOT NULL
        """,
        (station, city),
    ).fetchone()
    conn.close()
    if not row or not row["min_d"]:
        return None, None
    return row["min_d"], row["max_d"]


def run_variant(city, start_date, end_date, coverage_threshold):
    """Run walk-forward backtest for a city with given coverage threshold."""
    station = config.CITIES[city]["primary_station"]
    conn = get_conn("weather")
    conn.row_factory = sqlite3.Row

    actuals = {}
    for r in conn.execute(
        "SELECT date, max_temp_f FROM station_daily "
        "WHERE station = ? AND source IN ('iem', 'obs_rollup', 'open_meteo') "
        "AND max_temp_f IS NOT NULL AND date BETWEEN ? AND ?",
        [station, start_date, end_date],
    ).fetchall():
        actuals[r["date"]] = r["max_temp_f"]

    forecasts_raw = conn.execute(
        """
        SELECT valid_date, lead_hours, model, high_f,
               ROW_NUMBER() OVER (
                   PARTITION BY valid_date, lead_hours, model
                   ORDER BY fetch_ts DESC
               ) AS rn
        FROM nwp_forecasts
        WHERE city = ? AND high_f IS NOT NULL
          AND lead_hours IN (0, 24, 48, 72)
          AND valid_date BETWEEN ? AND ?
        """,
        [city, start_date, end_date],
    ).fetchall()

    forecast_map = {}
    for r in forecasts_raw:
        if r["rn"] != 1:
            continue
        key = (r["valid_date"], r["lead_hours"])
        if key not in forecast_map:
            forecast_map[key] = {}
        forecast_map[key][r["model"]] = r["high_f"]

    spreads = {}
    for r in conn.execute(
        "SELECT valid_date, AVG(high_spread_f) as spread "
        "FROM ensemble_forecasts WHERE city = ? AND high_spread_f IS NOT NULL "
        "AND valid_date BETWEEN ? AND ? GROUP BY valid_date",
        [city, start_date, end_date],
    ).fetchall():
        spreads[r["valid_date"]] = r["spread"]
    conn.close()

    real_buckets_map, _ = _load_real_buckets_map(city)

    model = BayesianTempModel(db_path=get_path("weather"), city=city)
    results = []
    last_fit_date = None
    models_snapshot = []

    for (date, lead_hours), fc in sorted(forecast_map.items()):
        if date not in actuals:
            continue

        if date != last_fit_date:
            last_fit_date = date
            try:
                model.fit(as_of_date=date, coverage_threshold=coverage_threshold)
                models_snapshot = list(model.models_used)
            except RuntimeError:
                continue

        missing = [m for m in model.models_used if m not in fc]
        if missing:
            continue

        actual = actuals[date]
        spread = spreads.get(date)

        dt = datetime.strptime(date, "%Y-%m-%d")
        try:
            clim_mean, clim_std = model.climatological_prior(dt.month, dt.day)
        except RuntimeError:
            continue

        if date in real_buckets_map and len(real_buckets_map[date]) >= 3:
            buckets = real_buckets_map[date]
        else:
            buckets = _get_buckets_for_city(city, clim_mean)

        try:
            pred = model.predict(fc, date, lead_hours, spread, buckets=buckets)
        except Exception:
            continue

        actual_bucket = _bucket_for_temp(actual, buckets)
        model_prob_actual = pred["bucket_probs"].get(actual_bucket, 0)
        top_bucket = max(pred["bucket_probs"], key=pred["bucket_probs"].get)

        clim_probs = {}
        for label, lo, hi in buckets:
            p = norm.cdf(hi, clim_mean, clim_std) - norm.cdf(lo, clim_mean, clim_std)
            clim_probs[label] = float(p)

        results.append(
            {
                "date": date,
                "lead_hours": lead_hours,
                "actual": actual,
                "actual_bucket": actual_bucket,
                "posterior_mean": pred["posterior_mean"],
                "error": pred["posterior_mean"] - actual,
                "hit": top_bucket == actual_bucket,
                "model_prob_actual": model_prob_actual,
                "clim_prob_actual": clim_probs.get(actual_bucket, 0),
            }
        )

    return results, models_snapshot


def compare(city, results_a, results_b, models_a, models_b):
    """Print comparison."""
    is_celsius = config.CITIES[city].get("temperature_unit") == "celsius"
    unit = "°C" if is_celsius else "°F"

    print(f"\n{'=' * 70}")
    print(f"  {city}: A/B COMPARISON")
    print(f"{'=' * 70}")

    new_in_b = sorted(set(models_b) - set(models_a))
    print(f"\n  Models A ({len(models_a)}): {models_a}")
    print(f"  Models B ({len(models_b)}): {models_b}")
    if new_in_b:
        print(f"  NEW in B: {new_in_b}")
    else:
        print("  No new models added — both use same set. Skipping.")
        return None

    for label, results in [("A (standard 75%)", results_a), ("B (lowered 20%)", results_b)]:
        if not results:
            print(f"\n  {label}: No results")
            continue

        hits = sum(1 for r in results if r["hit"])
        n = len(results)
        mae = np.mean([abs(r["error"]) for r in results])
        if is_celsius:
            mae *= 5 / 9
        avg_prob = np.mean([r["model_prob_actual"] for r in results])
        avg_clim = np.mean([r["clim_prob_actual"] for r in results])

        print(
            f"\n  {label}: {n} preds, {hits}/{n} ({hits / n:.1%}) hit, "
            f"MAE={mae:.2f}{unit}, P(actual)={avg_prob:.3f} (clim={avg_clim:.3f})"
        )

        for lh in [0, 24, 48, 72]:
            lr = [r for r in results if r["lead_hours"] == lh]
            if not lr:
                continue
            lhits = sum(1 for r in lr if r["hit"])
            lmae = np.mean([abs(r["error"]) for r in lr])
            if is_celsius:
                lmae *= 5 / 9
            print(
                f"    D-{lh // 24}: {lhits}/{len(lr)} ({lhits / len(lr):.0%}), MAE={lmae:.2f}{unit}"
            )

    # Delta
    if results_a and results_b:
        hit_a = sum(1 for r in results_a if r["hit"]) / len(results_a)
        hit_b = sum(1 for r in results_b if r["hit"]) / len(results_b)
        mae_a = np.mean([abs(r["error"]) for r in results_a])
        mae_b = np.mean([abs(r["error"]) for r in results_b])
        if is_celsius:
            mae_a *= 5 / 9
            mae_b *= 5 / 9
        prob_a = np.mean([r["model_prob_actual"] for r in results_a])
        prob_b = np.mean([r["model_prob_actual"] for r in results_b])

        print("\n  DELTA (B - A):")
        print(f"    Hit rate:  {hit_b - hit_a:+.1%}")
        print(f"    MAE:       {mae_b - mae_a:+.2f}{unit}")
        print(f"    P(actual): {prob_b - prob_a:+.3f}")

        if hit_b > hit_a + 0.005:
            verdict = "BETTER — new models improve predictions"
        elif hit_b < hit_a - 0.005:
            verdict = "WORSE — new models hurt predictions"
        else:
            verdict = "NEUTRAL — no significant difference"
        print(f"    Verdict:   {verdict}")
        return {
            "city": city,
            "hit_a": hit_a,
            "hit_b": hit_b,
            "mae_a": mae_a,
            "mae_b": mae_b,
            "prob_a": prob_a,
            "prob_b": prob_b,
            "new_models": new_in_b,
        }
    return None


def main():
    import argparse

    parser = argparse.ArgumentParser(description="A/B backtest: new models comparison")
    parser.add_argument("--city", help="Single city to test")
    parser.add_argument("--all", action="store_true", help="Test all 21 cities")
    args = parser.parse_args()

    if args.city:
        cities = [args.city]
    elif args.all:
        cities = list(config.CITIES.keys())
    else:
        cities = DEFAULT_CITIES

    print("=" * 70)
    print("  NEW MODEL A/B COMPARISON (walk-forward backtest)")
    print(f"  Testing {len(cities)} cities")
    print("  A = standard 75% threshold | B = lowered 20% threshold")
    print("=" * 70)

    summaries = []
    for city in cities:
        start, end = find_overlap_window(city)
        if not start:
            print(f"\n  {city}: No new model data, skipping")
            continue

        print(f"\n  {city}: testing on {start} to {end}...")
        try:
            results_a, models_a = run_variant(city, start, end, 0.75)
            results_b, models_b = run_variant(city, start, end, 0.20)
            summary = compare(city, results_a, results_b, models_a, models_b)
            if summary:
                summaries.append(summary)
        except Exception as e:
            print(f"  {city}: ERROR - {e}")
            import traceback

            traceback.print_exc()

    if summaries:
        print(f"\n{'=' * 70}")
        print("  OVERALL SUMMARY")
        print(f"{'=' * 70}")
        print(f"\n  {'City':<12} {'Hit A':>7} {'Hit B':>7} {'Delta':>7} {'New Models'}")
        print(f"  {'-' * 60}")
        for s in summaries:
            delta = s["hit_b"] - s["hit_a"]
            marker = "+" if delta > 0.005 else ("-" if delta < -0.005 else "=")
            print(
                f"  {s['city']:<12} {s['hit_a']:>6.1%} {s['hit_b']:>6.1%} "
                f"{delta:>+6.1%} {marker}  {s['new_models']}"
            )

        avg_a = np.mean([s["hit_a"] for s in summaries])
        avg_b = np.mean([s["hit_b"] for s in summaries])
        print(f"  {'AVERAGE':<12} {avg_a:>6.1%} {avg_b:>6.1%} {avg_b - avg_a:>+6.1%}")


if __name__ == "__main__":
    main()
