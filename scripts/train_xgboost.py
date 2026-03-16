"""
XGBoost model training, walk-forward evaluation, and A/B comparison.

Usage:
    python -m scripts.train_xgboost                  # Train, show metrics
    python -m scripts.train_xgboost --walk-forward    # Walk-forward backtest
    python -m scripts.train_xgboost --compare         # A/B: OLS vs XGBoost
    python -m scripts.train_xgboost --save            # Save model to DB
    python -m scripts.train_xgboost --city NYC        # Single city metrics
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from models.bayesian_temp import LEAD_HOURS, BayesianTempModel
from models.xgboost_temp import XGBoostTempModel

ALL_CITIES = sorted(config.CITIES.keys())
US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]


def train_and_report(city_filter=None):
    """Train XGBoost model and print metrics."""
    print("Training XGBoost global model...")
    model = XGBoostTempModel(use_wu=config.WU_TRAIN_ENABLED)
    model.fit()

    print(f"\n{model.diagnostics()}")
    return model


def walk_forward(city_filter=None, min_train_days=30):
    """
    Walk-forward evaluation: for each date, train on all prior data,
    predict on that date for all cities.
    """
    print("Walk-forward XGBoost evaluation...")
    model = XGBoostTempModel(use_wu=config.WU_TRAIN_ENABLED)

    # Load all data to get date list
    all_data = model._load_all_training_data()
    if not all_data:
        print("No training data found.")
        return

    dates = sorted(set(row["date"] for row in all_data))
    print(f"  {len(all_data)} total samples, {len(dates)} unique dates")

    # Skip first min_train_days for training
    eval_dates = dates[min_train_days:]
    print(f"  Evaluating {len(eval_dates)} dates (after {min_train_days}-day warmup)")

    results = []  # (city, date, lead, predicted, actual)
    for i, eval_date in enumerate(eval_dates):
        if i % 10 == 0:
            print(f"  [{i + 1}/{len(eval_dates)}] Training up to {eval_date}...")

        try:
            wf_model = XGBoostTempModel(use_wu=config.WU_TRAIN_ENABLED)
            wf_model.fit(as_of_date=eval_date)
        except RuntimeError:
            continue

        # Load auxiliary data WITH date cutoff to prevent leakage
        wind_precip = wf_model._load_wind_precip(as_of_date=eval_date)
        yesterday_actuals = wf_model._compute_yesterday_actuals(
            [r for r in all_data if r["date"] < eval_date]
        )
        forecast_revisions = wf_model._load_forecast_revisions(as_of_date=eval_date)
        ensemble_spreads = wf_model._load_ensemble_spreads(as_of_date=eval_date)

        # Predict on all rows for this date
        eval_rows = [r for r in all_data if r["date"] == eval_date]
        for row in eval_rows:
            if city_filter and row.get("city") != city_filter:
                continue
            if "actual" not in row or row["actual"] is None:
                continue

            features = wf_model._build_feature_vector(
                row,
                wind_precip,
                yesterday_actuals,
                forecast_revisions,
                ensemble_spreads,
            )
            X = np.array([features], dtype=np.float32)

            pred_q50 = float(wf_model.model_q50.predict(X)[0])
            pred_q10 = float(wf_model.model_q10.predict(X)[0])
            pred_q90 = float(wf_model.model_q90.predict(X)[0])

            results.append(
                {
                    "city": row.get("city", ""),
                    "date": eval_date,
                    "lead_hours": row.get("lead_hours", 0),
                    "actual": row["actual"],
                    "predicted": pred_q50,
                    "q10": pred_q10,
                    "q90": pred_q90,
                    "error": pred_q50 - row["actual"],
                }
            )

    if not results:
        print("No predictions generated.")
        return results

    # Summary stats
    errors = np.array([r["error"] for r in results])
    abs_errors = np.abs(errors)
    print(f"\n{'=' * 65}")
    print(f"Walk-Forward Results ({len(results)} predictions)")
    print(f"{'=' * 65}")
    print(f"  Overall MAE:  {np.mean(abs_errors):.2f}")
    print(f"  Overall RMSE: {np.sqrt(np.mean(errors**2)):.2f}")
    print(f"  Overall Bias: {np.mean(errors):+.2f}")

    # Per-city
    cities = sorted(set(r["city"] for r in results))
    print(f"\n  {'City':15s}  {'MAE':>6s}  {'RMSE':>6s}  {'Bias':>7s}  {'N':>5s}")
    print(f"  {'-' * 45}")
    for city in cities:
        city_results = [r for r in results if r["city"] == city]
        ce = np.array([r["error"] for r in city_results])
        unit = "°C" if config.CITIES.get(city, {}).get("temperature_unit") == "celsius" else "°F"
        print(
            f"  {city:15s}  {np.mean(np.abs(ce)):5.2f}{unit} "
            f" {np.sqrt(np.mean(ce**2)):5.2f}{unit} "
            f" {np.mean(ce):+6.2f}{unit}  {len(ce):5d}"
        )

    # Per-lead
    print(f"\n  {'Lead':>6s}  {'MAE':>6s}  {'RMSE':>6s}  {'N':>5s}")
    print(f"  {'-' * 30}")
    for lh in LEAD_HOURS:
        lead_results = [r for r in results if r["lead_hours"] == lh]
        if lead_results:
            le = np.array([r["error"] for r in lead_results])
            print(
                f"  D-{lh // 24:d}     {np.mean(np.abs(le)):5.2f}  "
                f"{np.sqrt(np.mean(le**2)):5.2f}  {len(le):5d}"
            )

    # Calibration: fraction of actuals within q10-q90
    in_range = sum(1 for r in results if r["q10"] <= r["actual"] <= r["q90"])
    print(
        f"\n  80% PI coverage: {in_range / len(results):.1%} "
        f"(target: 80%, {in_range}/{len(results)})"
    )

    return results


def compare_models(city_filter=None):
    """
    A/B comparison: OLS (BayesianTempModel) vs XGBoost.
    Runs walk-forward for both, computes error correlation.
    """
    print("A/B Comparison: OLS vs XGBoost")
    print("Running walk-forward for both models...\n")

    # Collect paired predictions
    model = XGBoostTempModel(use_wu=config.WU_TRAIN_ENABLED)
    all_data = model._load_all_training_data()
    dates = sorted(set(row["date"] for row in all_data))
    eval_dates = dates[30:]  # 30-day warmup

    paired = []  # (ols_error, xgb_error, city, date, lead)

    for i, eval_date in enumerate(eval_dates):
        if i % 10 == 0:
            print(f"  [{i + 1}/{len(eval_dates)}] {eval_date}...")

        # XGBoost
        try:
            xgb_model = XGBoostTempModel(use_wu=config.WU_TRAIN_ENABLED)
            xgb_model.fit(as_of_date=eval_date)
        except RuntimeError:
            continue

        # Load auxiliary data WITH date cutoff to prevent leakage
        wind_precip = xgb_model._load_wind_precip(as_of_date=eval_date)
        yesterday_actuals = xgb_model._compute_yesterday_actuals(
            [r for r in all_data if r["date"] < eval_date]
        )
        forecast_revisions = xgb_model._load_forecast_revisions(as_of_date=eval_date)
        ensemble_spreads = xgb_model._load_ensemble_spreads(as_of_date=eval_date)

        eval_rows = [r for r in all_data if r["date"] == eval_date]
        for row in eval_rows:
            city = row.get("city", "NYC")
            if city_filter and city != city_filter:
                continue
            if "actual" not in row or row["actual"] is None:
                continue

            # XGBoost prediction
            features = xgb_model._build_feature_vector(
                row,
                wind_precip,
                yesterday_actuals,
                forecast_revisions,
                ensemble_spreads,
            )
            X = np.array([features], dtype=np.float32)
            xgb_pred = float(xgb_model.model_q50.predict(X)[0])

            # OLS prediction
            try:
                ols_model = BayesianTempModel(city=city, use_wu=config.WU_TRAIN_ENABLED)
                ols_model.fit(as_of_date=eval_date)
                # Build forecast dict
                forecasts = {m: row[m] for m in ols_model.models_used if m in row}
                if not all(m in forecasts for m in ols_model.models_used):
                    continue
                ols_pred = ols_model._regression_predict(forecasts, row.get("lead_hours", 0))
            except (RuntimeError, ValueError):
                continue

            actual = row["actual"]
            paired.append(
                {
                    "ols_error": ols_pred - actual,
                    "xgb_error": xgb_pred - actual,
                    "city": city,
                    "date": eval_date,
                    "lead_hours": row.get("lead_hours", 0),
                }
            )

    if len(paired) < 10:
        print(f"Only {len(paired)} paired predictions — too few for comparison.")
        return

    ols_errs = np.array([p["ols_error"] for p in paired])
    xgb_errs = np.array([p["xgb_error"] for p in paired])

    # Error correlation
    corr = float(np.corrcoef(ols_errs, xgb_errs)[0, 1])

    print(f"\n{'=' * 65}")
    print(f"A/B Results ({len(paired)} paired predictions)")
    print(f"{'=' * 65}")
    print(f"  {'Metric':20s}  {'OLS':>8s}  {'XGBoost':>8s}")
    print(f"  {'-' * 40}")
    print(f"  {'MAE':20s}  {np.mean(np.abs(ols_errs)):7.2f}  {np.mean(np.abs(xgb_errs)):7.2f}")
    print(
        f"  {'RMSE':20s}  {np.sqrt(np.mean(ols_errs**2)):7.2f}  {np.sqrt(np.mean(xgb_errs**2)):7.2f}"
    )
    print(f"  {'Bias':20s}  {np.mean(ols_errs):+7.2f}  {np.mean(xgb_errs):+7.2f}")
    print(f"\n  Error correlation: r = {corr:.3f}")

    if corr < 0.7:
        print("  → Errors are decorrelated (r < 0.7) — ensemble is valuable!")
    elif corr < 0.85:
        print("  → Moderate correlation — ensemble may help marginally.")
    else:
        print("  → High correlation — models make similar errors, pick the better one.")

    # Per-city comparison
    cities = sorted(set(p["city"] for p in paired))
    print(f"\n  {'City':15s}  {'OLS MAE':>8s}  {'XGB MAE':>8s}  {'Winner':>8s}  {'Corr':>6s}")
    print(f"  {'-' * 55}")
    for city in cities:
        cp = [p for p in paired if p["city"] == city]
        if len(cp) < 5:
            continue
        ols_ae = np.mean(np.abs([p["ols_error"] for p in cp]))
        xgb_ae = np.mean(np.abs([p["xgb_error"] for p in cp]))
        city_corr = (
            float(
                np.corrcoef(
                    [p["ols_error"] for p in cp],
                    [p["xgb_error"] for p in cp],
                )[0, 1]
            )
            if len(cp) >= 3
            else 0.0
        )
        winner = "XGB" if xgb_ae < ols_ae else "OLS"
        print(f"  {city:15s}  {ols_ae:7.2f}   {xgb_ae:7.2f}   {winner:>6s}   {city_corr:5.2f}")

    return paired


if __name__ == "__main__":
    city_filter = None
    if "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            city_filter = sys.argv[idx + 1]

    if "--walk-forward" in sys.argv:
        walk_forward(city_filter)
    elif "--compare" in sys.argv:
        compare_models(city_filter)
    else:
        model = train_and_report(city_filter)
        if "--save" in sys.argv:
            model.save_state()
            print("\nModel saved to DB.")
