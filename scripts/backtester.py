"""
Backtest engine for the Bayesian temperature model.

Runs the model on every historical date where we have NWP forecasts + actuals.
Produces per-date predictions, bucket hit rates, calibration data, and
simulated edge estimates.

Supports both US cities (°F 2-degree buckets) and international cities
(°C single-degree buckets).

Usage:
    python -m scripts.backtester                # All 18 cities
    python -m scripts.backtester --city NYC      # Single city
    python -m scripts.backtester --us            # US cities only
"""

import json
import os
import sqlite3
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from models.bayesian_temp import DEFAULT_BUCKETS, BayesianTempModel

ALL_CITIES = list(config.CITIES.keys())
US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]
INTL_CITIES = [c for c in ALL_CITIES if c not in US_CITIES]
LEAD_HOURS = [0, 24, 48, 72]


def _f_to_c(f: float) -> float:
    return (f - 32) * 5 / 9


def _c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def _make_celsius_buckets(center_c: int, n_inner: int = 7) -> list[tuple]:
    """
    Generate Polymarket-style °C single-degree buckets centered on center_c.

    Returns list of (label, lo_f, hi_f) tuples — boundaries in °F for
    model compatibility.

    Example for center_c=13:
        ≤9°C, 10°C, 11°C, 12°C, 13°C, 14°C, 15°C, 16°C, ≥17°C
    """
    half = n_inner // 2
    lo_c = center_c - half
    hi_c = center_c + half

    buckets = []
    # Lower tail: "≤X°C"
    buckets.append((f"≤{lo_c - 1}°C", -np.inf, _c_to_f(lo_c - 0.5)))

    # Inner single-degree buckets
    for c in range(lo_c, hi_c + 1):
        buckets.append((f"{c}°C", _c_to_f(c - 0.5), _c_to_f(c + 0.5)))

    # Upper tail: "≥X°C"
    buckets.append((f"≥{hi_c + 1}°C", _c_to_f(hi_c + 0.5), np.inf))

    return buckets


def _get_buckets_for_city(city: str, clim_mean_f: float) -> list[tuple]:
    """
    Get appropriate buckets for a city.

    US cities use DEFAULT_BUCKETS (°F, 2-degree wide).
    International cities use synthetic °C single-degree buckets
    centered on the climatological mean.
    """
    if city in US_CITIES:
        return DEFAULT_BUCKETS

    center_c = round(_f_to_c(clim_mean_f))
    return _make_celsius_buckets(center_c)


def _bucket_for_temp(temp, buckets=None):
    """Return the bucket label that contains the given temperature."""
    if buckets is None:
        buckets = DEFAULT_BUCKETS
    for label, lo, hi in buckets:
        if lo <= temp < hi:
            return label
    return buckets[-1][0]


def run_backtest(city="NYC"):
    """
    Run backtest for one city.

    For each historical date with NWP forecasts + actual:
    - Load forecasts at each lead time
    - Run model prediction (bucket probabilities)
    - Record which bucket the actual landed in
    - Compute simulated edge vs climatological prior

    Returns list of result dicts, one per (date, lead).
    """
    model = BayesianTempModel(city=city)
    model.fit()

    station = config.CITIES[city]["primary_station"]
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        # Get all dates with actuals
        actuals = {}
        for r in conn.execute(
            "SELECT date, max_temp_f FROM station_daily "
            "WHERE station = ? AND source IN ('iem', 'obs_rollup', 'open_meteo') "
            "AND max_temp_f IS NOT NULL",
            [station],
        ).fetchall():
            actuals[r["date"]] = r["max_temp_f"]

        # Get all forecast data grouped by (date, lead, model)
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
        """,
            [city],
        ).fetchall()

        # Group: {(date, lead): {model: high_f}}
        forecast_map = {}
        for r in forecasts_raw:
            if r["rn"] != 1:
                continue
            key = (r["valid_date"], r["lead_hours"])
            if key not in forecast_map:
                forecast_map[key] = {}
            forecast_map[key][r["model"]] = r["high_f"]

        # Get ensemble spreads
        spreads = {}
        for r in conn.execute(
            "SELECT valid_date, AVG(high_spread_f) as spread "
            "FROM ensemble_forecasts "
            "WHERE city = ? AND high_spread_f IS NOT NULL "
            "GROUP BY valid_date",
            [city],
        ).fetchall():
            spreads[r["valid_date"]] = r["spread"]

    finally:
        conn.close()

    results = []
    for (date, lead_hours), fc in sorted(forecast_map.items()):
        if date not in actuals:
            continue

        # Check that at least the global models are present
        missing = [m for m in model.models_used if m not in fc]
        if missing:
            continue

        actual = actuals[date]
        spread = spreads.get(date)

        # Get climatological prior for bucket generation
        dt = datetime.strptime(date, "%Y-%m-%d")
        try:
            clim_mean, clim_std = model.climatological_prior(
                dt.month,
                dt.day,
            )
        except RuntimeError:
            continue

        # Get appropriate buckets for this city
        buckets = _get_buckets_for_city(city, clim_mean)

        try:
            pred = model.predict(
                fc,
                date,
                lead_hours,
                spread,
                buckets=buckets,
            )
        except Exception:
            continue

        actual_bucket = _bucket_for_temp(actual, buckets)
        model_prob_actual = pred["bucket_probs"].get(actual_bucket, 0)

        # Climatological baseline probability for each bucket
        from scipy.stats import norm

        clim_probs = {}
        for label, lo, hi in buckets:
            p = norm.cdf(hi, clim_mean, clim_std) - norm.cdf(lo, clim_mean, clim_std)
            clim_probs[label] = float(p)
        clim_prob_actual = clim_probs.get(actual_bucket, 0)

        # Top predicted bucket
        top_bucket = max(
            pred["bucket_probs"],
            key=pred["bucket_probs"].get,
        )
        top_prob = pred["bucket_probs"][top_bucket]

        # Prediction error
        error = pred["posterior_mean"] - actual

        # Simulated edge: model prob vs climatological prob for each bucket
        edges = {}
        for label in pred["bucket_probs"]:
            model_p = pred["bucket_probs"][label]
            clim_p = clim_probs.get(label, 0)
            if clim_p > 0.01:
                edges[label] = model_p - clim_p

        results.append(
            {
                "city": city,
                "date": date,
                "lead_hours": lead_hours,
                "actual": actual,
                "actual_bucket": actual_bucket,
                "posterior_mean": pred["posterior_mean"],
                "posterior_std": pred["posterior_std"],
                "error": round(error, 2),
                "abs_error": round(abs(error), 2),
                "top_bucket": top_bucket,
                "top_prob": round(top_prob, 4),
                "hit": top_bucket == actual_bucket,
                "model_prob_actual": round(model_prob_actual, 4),
                "clim_prob_actual": round(clim_prob_actual, 4),
                "prob_lift": round(model_prob_actual - clim_prob_actual, 4),
                "bucket_probs": pred["bucket_probs"],
                "clim_probs": clim_probs,
                "edges": edges,
                "ensemble_spread": spread,
                "sigma_scaling": pred.get("sigma_scaling", 1.0),
                "bias_correction": pred.get("bias_correction", 0.0),
            }
        )

    return results


def run_all_cities(cities=None):
    """Run backtest across multiple cities."""
    if cities is None:
        cities = ALL_CITIES
    all_results = []
    for city in cities:
        print(f"Backtesting {city}...")
        try:
            results = run_backtest(city)
            all_results.extend(results)
            hits = sum(1 for r in results if r["hit"])
            n = len(results)
            mae = np.mean([r["abs_error"] for r in results]) if results else 0
            unit = "°C" if city in INTL_CITIES else "°F"
            if city in INTL_CITIES:
                mae_display = mae * 5 / 9  # Convert °F error to °C for display
            else:
                mae_display = mae
            print(
                f"  {n} predictions, {hits}/{n} top-bucket hits "
                f"({hits / n:.0%}), MAE={mae_display:.2f}{unit}"
            )
        except Exception as e:
            print(f"  ERROR: {e}")
    return all_results


def save_results(results):
    """Save backtest results to DB, replacing any previous run."""
    if not results:
        return

    run_ts = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(config.DB_PATH)
    try:
        # Clear previous results
        conn.execute("DELETE FROM backtest_results")

        conn.executemany(
            "INSERT INTO backtest_results "
            "(run_ts, city, date, lead_hours, actual, actual_bucket, "
            "posterior_mean, posterior_std, error, abs_error, "
            "top_bucket, top_prob, hit, model_prob_actual, "
            "clim_prob_actual, prob_lift, bucket_probs, clim_probs, "
            "edges, ensemble_spread, sigma_scaling, bias_correction) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                    r["ensemble_spread"],
                    r["sigma_scaling"],
                    r["bias_correction"],
                )
                for r in results
            ],
        )
        conn.commit()
        print(f"\nSaved {len(results)} results to backtest_results (run_ts={run_ts})")
    finally:
        conn.close()


def load_results():
    """Load backtest results from DB. Returns list of dicts."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM backtest_results ORDER BY city, date, lead_hours"
        ).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            d["hit"] = bool(d["hit"])
            d["bucket_probs"] = json.loads(d["bucket_probs"])
            d["clim_probs"] = json.loads(d["clim_probs"])
            d["edges"] = json.loads(d["edges"])
            results.append(d)
        return results
    finally:
        conn.close()


def get_last_run_ts():
    """Get timestamp of last backtest run, or None."""
    conn = sqlite3.connect(config.DB_PATH)
    try:
        row = conn.execute("SELECT MAX(run_ts) FROM backtest_results").fetchone()
        return row[0] if row and row[0] else None
    finally:
        conn.close()


if __name__ == "__main__":
    cities = ALL_CITIES
    if "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            cities = [sys.argv[idx + 1]]
    elif "--us" in sys.argv:
        cities = US_CITIES
    elif "--intl" in sys.argv:
        cities = INTL_CITIES

    results = run_all_cities(cities)
    save_results(results)
    print(f"Total: {len(results)} predictions across {len(cities)} cities")
