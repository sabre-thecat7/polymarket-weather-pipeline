"""
Model calibration report and backtest.

Computes per-model per-lead bias, RMSE, and cold-bias percentage
from historical forecast-vs-actual data. Also runs the Polymarket
favorite-vs-actual backtest from historical CSV data if available.

Usage:
    python scripts/calibrate.py              # Full calibration report
    python scripts/calibrate.py --store      # Store calibration to DB
    python scripts/calibrate.py --backtest   # Include Polymarket backtest
"""

import csv
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np

import config
from db_router import get_path
from models.bayesian_temp import LEAD_HOURS, BayesianTempModel


def raw_model_bias_report(db_path=None):
    """Compute per-model per-lead bias from raw forecasts vs actuals."""
    db_path = db_path or get_path("weather")
    conn = sqlite3.connect(db_path)

    print("=" * 70)
    print("RAW MODEL BIAS: forecast - actual (negative = model too cold)")
    print("=" * 70)

    models = config.NWP_MODELS
    for model in models:
        print(f"\n  {model}")
        print(f"  {'Lead':>6}  {'N':>4}  {'Bias':>7}  {'MAE':>6}  {'RMSE':>6}  {'Cold%':>6}")
        print(f"  {'-' * 42}")

        for lh in LEAD_HOURS:
            rows = conn.execute(
                """
                WITH best AS (
                    SELECT n.valid_date, n.high_f, s.max_temp_f,
                           ROW_NUMBER() OVER (
                               PARTITION BY n.valid_date
                               ORDER BY ABS(COALESCE(n.lead_hours, 0) - ?) ASC,
                                        n.fetch_ts DESC
                           ) AS rn
                    FROM nwp_forecasts n
                    JOIN station_daily s
                      ON n.valid_date = s.date
                     AND s.station = 'KLGA'
                     AND s.source IN ('iem', 'obs_rollup', 'open_meteo')
                    WHERE n.model = ?
                      AND n.high_f IS NOT NULL
                      AND s.max_temp_f IS NOT NULL
                )
                SELECT high_f, max_temp_f FROM best WHERE rn = 1
            """,
                [lh, model],
            ).fetchall()

            if not rows:
                print(f"  D-{lh // 24:>2}:    0     --      --      --      --")
                continue

            errors = np.array([r[0] - r[1] for r in rows])
            n = len(errors)
            bias = float(np.mean(errors))
            mae = float(np.mean(np.abs(errors)))
            rmse = float(np.sqrt(np.mean(errors**2)))
            cold_pct = float(np.sum(errors < 0)) / n

            print(
                f"  D-{lh // 24:>2}:  {n:>4}  {bias:>+6.2f}  {mae:>5.2f}  {rmse:>5.2f}  {cold_pct:>5.1%}"
            )

    conn.close()


def rolling_model_report(db_path=None, window_days=30):
    """Compare all-time vs recent bias for drift detection."""
    db_path = db_path or get_path("weather")
    conn = sqlite3.connect(db_path)

    cutoff = (datetime.now() - __import__("datetime").timedelta(days=window_days)).strftime(
        "%Y-%m-%d"
    )

    print(f"\n{'=' * 70}")
    print(f"ROLLING BIAS DRIFT: last {window_days} days vs all-time")
    print(f"{'=' * 70}")

    models = config.NWP_MODELS
    for model in models:
        rows = conn.execute(
            """
            WITH best AS (
                SELECT n.valid_date, n.high_f, s.max_temp_f,
                       n.lead_hours,
                       ROW_NUMBER() OVER (
                           PARTITION BY n.valid_date, n.lead_hours
                           ORDER BY n.fetch_ts DESC
                       ) AS rn
                FROM nwp_forecasts n
                JOIN station_daily s
                  ON n.valid_date = s.date
                 AND s.station = 'KLGA'
                 AND s.source IN ('iem', 'obs_rollup', 'open_meteo')
                WHERE n.model = ?
                  AND n.high_f IS NOT NULL
                  AND s.max_temp_f IS NOT NULL
                  AND n.lead_hours IN (0, 24, 48, 72)
            )
            SELECT valid_date, lead_hours, high_f, max_temp_f
            FROM best WHERE rn = 1
        """,
            [model],
        ).fetchall()

        if not rows:
            continue

        print(f"\n  {model}")
        print(
            f"  {'Lead':>6}  {'All Bias':>8}  {'All N':>5}  {'Recent Bias':>11}  {'Recent N':>8}  {'Drift':>7}"
        )
        print(f"  {'-' * 55}")

        for lh in LEAD_HOURS:
            all_errs = [r[2] - r[3] for r in rows if r[1] == lh]
            recent_errs = [r[2] - r[3] for r in rows if r[1] == lh and r[0] >= cutoff]

            all_bias = np.mean(all_errs) if all_errs else 0
            recent_bias = np.mean(recent_errs) if recent_errs else 0
            drift = recent_bias - all_bias if recent_errs else 0
            drift_flag = " !" if abs(drift) > 1.0 else ""

            print(
                f"  D-{lh // 24:>2}:  {all_bias:>+7.2f}  {len(all_errs):>5}  "
                f"{recent_bias:>+10.2f}  {len(recent_errs):>8}  "
                f"{drift:>+6.2f}{drift_flag}"
            )

    conn.close()


def polymarket_backtest():
    """Backtest favorite-vs-actual from historical Polymarket CSV data."""
    markets_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data",
        "temperature_markets.csv",
    )
    if not os.path.exists(markets_path):
        print("\n  (No temperature_markets.csv found — skipping Polymarket backtest)")
        return

    markets = []
    with open(markets_path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            markets.append(row)

    # Filter NYC resolved
    nyc_resolved = [
        m
        for m in markets
        if (
            "new-york" in m.get("event_slug", "").lower()
            or "nyc" in m.get("event_slug", "").lower()
        )
        and m.get("closed") == "True"
    ]

    by_event = defaultdict(list)
    for m in nyc_resolved:
        by_event[m["event_slug"]].append(m)

    def bucket_is_tail(label):
        return bool(re.search(r"or (?:higher|above|below|lower)", label))

    def bucket_mid(label):
        m = re.search(r"between (\d+)-(\d+)", label)
        if m:
            return (float(m.group(1)) + float(m.group(2))) / 2
        m2 = re.search(r"(\d+)°F", label)
        return float(m2.group(1)) if m2 else None

    # Analysis
    fav_wins = 0
    fav_narrow_wins = 0
    fav_narrow_total = 0
    fav_tail_wins = 0
    fav_tail_total = 0
    warm_misses = 0
    cold_misses = 0
    total = 0
    miss_gaps = []

    for slug, buckets in by_event.items():
        winner = None
        all_info = []
        for b in buckets:
            ltp = float(b.get("lastTradePrice", 0) or 0)
            label = b.get("groupItemTitle", b.get("question", ""))
            volume = float(b.get("volume", 0) or 0)
            info = {
                "label": label,
                "volume": volume,
                "ltp": ltp,
                "is_tail": bucket_is_tail(label),
                "mid": bucket_mid(label),
            }
            all_info.append(info)
            if ltp >= 0.99:
                winner = info

        if not winner or not all_info:
            continue

        all_info.sort(key=lambda x: x["volume"], reverse=True)
        favorite = all_info[0]
        total += 1
        fav_won = favorite["label"] == winner["label"]
        if fav_won:
            fav_wins += 1

        if favorite["is_tail"]:
            fav_tail_total += 1
            if fav_won:
                fav_tail_wins += 1
        else:
            fav_narrow_total += 1
            if fav_won:
                fav_narrow_wins += 1

        if favorite["mid"] and winner["mid"] and not fav_won:
            gap = winner["mid"] - favorite["mid"]
            if gap > 1:
                warm_misses += 1
                miss_gaps.append(gap)
            elif gap < -1:
                cold_misses += 1
                miss_gaps.append(gap)

    print(f"\n{'=' * 70}")
    print(f"POLYMARKET BACKTEST: {total} resolved NYC temperature events")
    print(f"{'=' * 70}")
    print(
        f"\n  Favorite (by volume) won:      {fav_wins}/{total} = {fav_wins / total:.1%}"
        if total
        else ""
    )
    print(
        f"  Narrow-bucket favorite won:    {fav_narrow_wins}/{fav_narrow_total} = {fav_narrow_wins / fav_narrow_total:.1%}"
        if fav_narrow_total
        else ""
    )
    print(
        f"  Tail-bucket favorite won:      {fav_tail_wins}/{fav_tail_total} = {fav_tail_wins / fav_tail_total:.1%}"
        if fav_tail_total
        else ""
    )
    print("\n  Directional misses:")
    print(f"    Actual WARMER than favorite:  {warm_misses}")
    print(f"    Actual COLDER than favorite:  {cold_misses}")
    if miss_gaps:
        warm_gaps = [g for g in miss_gaps if g > 0]
        if warm_gaps:
            print(f"    Mean warm miss gap:           +{np.mean(warm_gaps):.1f}°F")
            print(f"    Median warm miss gap:         +{np.median(warm_gaps):.1f}°F")


def regression_calibration_report():
    """Fit the model and show calibration diagnostics."""
    print(f"\n{'=' * 70}")
    print("REGRESSION MODEL CALIBRATION")
    print(f"{'=' * 70}")

    model = BayesianTempModel()
    model.fit()
    print(model.diagnostics())
    return model


def main():
    store = "--store" in sys.argv
    backtest = "--backtest" in sys.argv

    # Raw model biases
    raw_model_bias_report()

    # Rolling drift detection
    rolling_model_report()

    # Polymarket backtest
    if backtest:
        polymarket_backtest()

    # Regression model calibration
    model = regression_calibration_report()

    # Store calibration if requested
    if store:
        from collectors.db import init_db

        init_db()
        model.store_calibration()
        print("\nCalibration stored to database.")

    print()


if __name__ == "__main__":
    main()
