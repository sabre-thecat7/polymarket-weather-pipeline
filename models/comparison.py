"""
Multi-city model comparison report using BayesianTempModel.

Point forecast metrics: MAE, RMSE, bias — overall, per-city, per-lead.
Probability metrics: Log-score, Brier score — over 2-deg-F buckets.
Calibration: reliability analysis by probability bin.
LOO cross-validation per city.

Usage:
    python -m models.comparison
"""

import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from io import StringIO
from zoneinfo import ZoneInfo

import numpy as np
from scipy.stats import norm

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config
from models.bayesian_temp import BayesianTempModel

# Standard 2-deg-F evaluation buckets.
EVAL_BUCKETS = [
    ("<30", -np.inf, 30),
    ("30-31", 30, 32),
    ("32-33", 32, 34),
    ("34-35", 34, 36),
    ("36-37", 36, 38),
    ("38-39", 38, 40),
    ("40-41", 40, 42),
    ("42-43", 42, 44),
    ("44-45", 44, 46),
    ("46-47", 46, 48),
    ("48-49", 48, 50),
    ("50-51", 50, 52),
    ("52-53", 52, 54),
    ("54-55", 54, 56),
    ("56-57", 56, 58),
    ("58-59", 58, 60),
    ("60-61", 60, 62),
    ("62-63", 62, 64),
    ("64-65", 64, 66),
    ("66-67", 66, 68),
    ("68-69", 68, 70),
    ("70-71", 70, 72),
    ("72-73", 72, 74),
    ("74-75", 74, 76),
    ("76-77", 76, 78),
    ("78-79", 78, 80),
    ("80+", 80, np.inf),
]

MIN_OBS_FOR_CITY = 8  # need at least this many observations to include a city


def load_comparison_data(city, db_path=None):
    """Load all (date, lead, model_forecasts, actual) rows for a city."""
    db_path = db_path or config.DB_PATH
    city_cfg = config.CITIES[city]
    station = city_cfg["primary_station"]

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT f.valid_date, f.lead_hours, f.model, f.high_f, s.max_temp_f
            FROM nwp_forecasts f
            JOIN station_daily s
              ON f.valid_date = s.date
             AND s.station = ?
             AND s.source IN ('iem', 'obs_rollup', 'open_meteo')
            WHERE f.high_f IS NOT NULL AND s.max_temp_f IS NOT NULL
              AND f.lead_hours IS NOT NULL
              AND f.city = ?
            ORDER BY f.valid_date, f.lead_hours, f.model
        """,
            [station, city],
        ).fetchall()
    finally:
        conn.close()

    grouped = defaultdict(dict)
    actuals = {}
    for date, lead, model, high_f, actual in rows:
        # Bucket into canonical lead hours.
        if lead <= 12:
            canon_lead = 0
        elif lead <= 36:
            canon_lead = 24
        elif lead <= 60:
            canon_lead = 48
        else:
            canon_lead = 72
        grouped[(date, canon_lead)][model] = high_f
        actuals[(date, canon_lead)] = actual
    return grouped, actuals


def bucket_probs_from_normal(mean, std, buckets=None):
    """Compute bucket probabilities from a normal distribution."""
    buckets = buckets or EVAL_BUCKETS
    probs = {}
    for label, lo, hi in buckets:
        p = norm.cdf(hi, mean, std) - norm.cdf(lo, mean, std)
        probs[label] = max(p, 1e-10)
    return probs


def score_bucket_probs(probs, actual, buckets=None):
    """
    Compute Brier score and log-score for a single observation.

    Returns (brier, log_score, correct_bucket_label, correct_bucket_prob).
    """
    buckets = buckets or EVAL_BUCKETS
    brier = 0.0
    correct_label = None
    correct_prob = None

    for label, lo, hi in buckets:
        p = probs.get(label, 1e-10)
        hit = 1.0 if lo <= actual < hi else 0.0
        brier += (p - hit) ** 2
        if hit == 1.0:
            correct_label = label
            correct_prob = p

    if correct_label is None:
        correct_label = buckets[-1][0]
        correct_prob = probs.get(correct_label, 1e-10)

    log_score = -np.log(max(correct_prob, 1e-10))
    return brier, log_score, correct_label, correct_prob


def _run_city(city, out):
    """Run comparison for a single city. Returns collected stats or None."""
    grouped, actuals = load_comparison_data(city)
    if not grouped:
        return None

    # Build observation list — require at least 2 NWP models per obs
    obs_list = []
    for (date, lead), forecasts in grouped.items():
        if len(forecasts) < 2:
            continue
        obs_list.append(
            {
                "date": date,
                "lead": lead,
                "forecasts": forecasts,
                "actual": actuals[(date, lead)],
            }
        )
    obs_list.sort(key=lambda o: (o["date"], o["lead"]))

    if len(obs_list) < MIN_OBS_FOR_CITY:
        return None

    # Fit the actual Bayesian model for this city
    try:
        model = BayesianTempModel(city=city)
        model.fit()
    except Exception as e:
        out.write(f"  [SKIP] {city}: model fit failed — {e}\n")
        return None

    models_used = model.models_used

    # Containers for this city
    point_errors = defaultdict(lambda: defaultdict(list))
    prob_scores = defaultdict(lambda: defaultdict(list))
    cal_data = defaultdict(list)

    for obs in obs_list:
        actual = obs["actual"]
        lead = obs["lead"]
        dt = datetime.strptime(obs["date"], "%Y-%m-%d")

        # --- Climatology baseline ---
        try:
            clim_mean, clim_std = model.climatological_prior(dt.month, dt.day)
        except RuntimeError:
            continue
        point_errors["Climatology"][lead].append(clim_mean - actual)
        clim_probs = bucket_probs_from_normal(clim_mean, clim_std)
        brier, ls, _, _ = score_bucket_probs(clim_probs, actual)
        prob_scores["Climatology"][lead].append((brier, ls))

        # --- Equal-weight NWP average ---
        avail_models = [m for m in models_used if m in obs["forecasts"]]
        if avail_models:
            avg = np.mean([obs["forecasts"][m] for m in avail_models])
            point_errors["Equal-wt NWP"][lead].append(avg - actual)

        # --- Stage 2 Bayesian (our actual trading model) ---
        try:
            pred = model.predict(obs["forecasts"], obs["date"], lead_hours=lead)
            post_mean = pred["posterior_mean"]
            post_std = pred["posterior_std"]
            point_errors["Stage2 Bayesian"][lead].append(post_mean - actual)
            s2_probs = bucket_probs_from_normal(post_mean, post_std)
            brier, ls, _, _ = score_bucket_probs(s2_probs, actual)
            prob_scores["Stage2 Bayesian"][lead].append((brier, ls))

            # Calibration data
            for label, lo, hi in EVAL_BUCKETS:
                p = s2_probs.get(label, 1e-10)
                hit = 1.0 if lo <= actual < hi else 0.0
                cal_data["Stage2 Bayesian"].append((p, hit))
            for label, lo, hi in EVAL_BUCKETS:
                p = clim_probs.get(label, 1e-10)
                hit = 1.0 if lo <= actual < hi else 0.0
                cal_data["Climatology"].append((p, hit))
        except (ValueError, RuntimeError):
            # Missing required forecasts for this obs — skip Stage2
            pass

    leads = sorted(set(o["lead"] for o in obs_list))
    date_range = (obs_list[0]["date"], obs_list[-1]["date"])

    # LOO cross-validation
    cv = None
    try:
        cv = model.evaluate()
    except Exception:
        pass

    return {
        "city": city,
        "n_obs": len(obs_list),
        "date_range": date_range,
        "leads": leads,
        "point_errors": point_errors,
        "prob_scores": prob_scores,
        "cal_data": cal_data,
        "cv": cv,
        "models_used": models_used,
    }


def run_comparison():
    out = StringIO()

    out.write("=" * 90 + "\n")
    out.write("MULTI-CITY MODEL COMPARISON REPORT\n")
    out.write(
        f"Generated: {datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H:%M')}\n"
    )
    out.write("=" * 90 + "\n\n")

    # Run comparison for each city
    city_results = {}
    for city_name in config.CITIES:
        result = _run_city(city_name, out)
        if result is not None:
            city_results[city_name] = result

    if not city_results:
        msg = "No cities have enough data for comparison.\n"
        out.write(msg)
        print(msg)
        return

    out.write(f"Cities with data: {', '.join(city_results.keys())} ({len(city_results)} total)\n\n")

    method_order = ["Climatology", "Equal-wt NWP", "Stage2 Bayesian"]

    # ==================================================================
    # SECTION 1: POINT FORECAST ACCURACY
    # ==================================================================
    out.write("=" * 90 + "\n")
    out.write("SECTION 1: POINT FORECAST ACCURACY\n")
    out.write("-" * 90 + "\n\n")

    # Per-city summary
    out.write(
        f"{'City':>16s}  {'Method':>18s}  {'MAE':>6s}  {'RMSE':>6s}  {'Bias':>6s}  {'N':>5s}\n"
    )
    out.write("-" * 62 + "\n")

    # Aggregate across all cities
    agg_point = defaultdict(lambda: defaultdict(list))

    for city_name, res in city_results.items():
        for method in method_order:
            all_errors = []
            for lead in res["leads"]:
                all_errors.extend(res["point_errors"][method][lead])
                agg_point[method][lead].extend(res["point_errors"][method][lead])
            if not all_errors:
                continue
            e = np.array(all_errors)
            out.write(
                f"{city_name:>16s}  {method:>18s}  {np.mean(np.abs(e)):>5.2f}"
                f"  {np.sqrt(np.mean(e**2)):>5.2f}"
                f"  {np.mean(e):>+5.2f}  {len(e):>5d}\n"
            )
        out.write("\n")

    # Aggregate totals
    out.write(f"{'--- ALL ---':>16s}\n")
    for method in method_order:
        all_errors = []
        for lead_errors in agg_point[method].values():
            all_errors.extend(lead_errors)
        if not all_errors:
            continue
        e = np.array(all_errors)
        out.write(
            f"{'':>16s}  {method:>18s}  {np.mean(np.abs(e)):>5.2f}"
            f"  {np.sqrt(np.mean(e**2)):>5.2f}"
            f"  {np.mean(e):>+5.2f}  {len(e):>5d}\n"
        )

    # Per-lead breakdown (aggregate)
    all_leads = sorted(set(lead for res in city_results.values() for lead in res["leads"]))
    for lead in all_leads:
        out.write(f"\n  D-{lead // 24} (lead={lead}h):\n")
        out.write(
            f"  {'City':>16s}  {'Method':>18s}  {'MAE':>6s}  {'RMSE':>6s}  "
            f"{'Bias':>6s}  {'N':>5s}\n"
        )
        out.write(f"  {'-' * 60}\n")
        for city_name, res in city_results.items():
            for method in method_order:
                errors = res["point_errors"][method][lead]
                if not errors:
                    continue
                e = np.array(errors)
                out.write(
                    f"  {city_name:>16s}  {method:>18s}  "
                    f"{np.mean(np.abs(e)):>5.2f}"
                    f"  {np.sqrt(np.mean(e**2)):>5.2f}"
                    f"  {np.mean(e):>+5.2f}  {len(e):>5d}\n"
                )

        # Aggregate for this lead
        out.write(f"  {'--- ALL ---':>16s}\n")
        for method in method_order:
            errors = agg_point[method].get(lead, [])
            if not errors:
                continue
            e = np.array(errors)
            out.write(
                f"  {'':>16s}  {method:>18s}  {np.mean(np.abs(e)):>5.2f}"
                f"  {np.sqrt(np.mean(e**2)):>5.2f}"
                f"  {np.mean(e):>+5.2f}  {len(e):>5d}\n"
            )

    # ==================================================================
    # SECTION 2: PROBABILITY CALIBRATION SCORES
    # ==================================================================
    out.write("\n" + "=" * 90 + "\n")
    out.write("SECTION 2: PROBABILITY CALIBRATION (over 2-deg-F buckets)\n")
    out.write("-" * 90 + "\n\n")

    prob_methods = ["Climatology", "Stage2 Bayesian"]
    out.write(f"{'City':>16s}  {'Method':>18s}  {'Brier':>7s}  {'LogScr':>7s}  {'N':>5s}\n")
    out.write("-" * 60 + "\n")

    agg_prob = defaultdict(lambda: defaultdict(list))

    for city_name, res in city_results.items():
        for method in prob_methods:
            all_scores = []
            for lead in res["leads"]:
                all_scores.extend(res["prob_scores"][method][lead])
                agg_prob[method][lead].extend(res["prob_scores"][method][lead])
            if not all_scores:
                continue
            briers = [s[0] for s in all_scores]
            logs = [s[1] for s in all_scores]
            out.write(
                f"{city_name:>16s}  {method:>18s}  {np.mean(briers):>6.4f}  "
                f"{np.mean(logs):>6.3f}  {len(all_scores):>5d}\n"
            )
        out.write("\n")

    # Aggregate
    out.write(f"{'--- ALL ---':>16s}\n")
    for method in prob_methods:
        all_scores = []
        for lead_scores in agg_prob[method].values():
            all_scores.extend(lead_scores)
        if not all_scores:
            continue
        briers = [s[0] for s in all_scores]
        logs = [s[1] for s in all_scores]
        out.write(
            f"{'':>16s}  {method:>18s}  {np.mean(briers):>6.4f}  "
            f"{np.mean(logs):>6.3f}  {len(all_scores):>5d}\n"
        )

    # Per-lead aggregate
    for lead in all_leads:
        out.write(f"\n  D-{lead // 24} (lead={lead}h):\n")
        out.write(f"  {'Method':>18s}  {'Brier':>7s}  {'LogScr':>7s}  {'N':>5s}\n")
        out.write(f"  {'-' * 40}\n")
        for method in prob_methods:
            scores = agg_prob[method].get(lead, [])
            if not scores:
                continue
            briers = [s[0] for s in scores]
            logs = [s[1] for s in scores]
            out.write(
                f"  {method:>18s}  {np.mean(briers):>6.4f}  "
                f"{np.mean(logs):>6.3f}  {len(scores):>5d}\n"
            )

    # ==================================================================
    # SECTION 3: CALIBRATION RELIABILITY
    # ==================================================================
    out.write("\n" + "=" * 90 + "\n")
    out.write("SECTION 3: CALIBRATION RELIABILITY (predicted prob vs actual freq)\n")
    out.write("-" * 90 + "\n")

    cal_bins = [(0.0, 0.05), (0.05, 0.15), (0.15, 0.30), (0.30, 0.50), (0.50, 1.01)]
    cal_labels = ["0-5%", "5-15%", "15-30%", "30-50%", "50-100%"]

    # Aggregate calibration data across cities
    agg_cal = defaultdict(list)
    for res in city_results.values():
        for method, data in res["cal_data"].items():
            agg_cal[method].extend(data)

    for method in ["Climatology", "Stage2 Bayesian"]:
        if method not in agg_cal:
            continue
        data = agg_cal[method]
        out.write(f"\n  {method} (all cities combined):\n")
        out.write(f"  {'Bin':>10s}  {'Pred':>7s}  {'Actual':>7s}  {'Diff':>7s}  {'N':>6s}\n")
        out.write(f"  {'-' * 44}\n")

        for (lo, hi), label in zip(cal_bins, cal_labels):
            in_bin = [(p, h) for p, h in data if lo <= p < hi]
            if not in_bin:
                continue
            pred_avg = np.mean([p for p, h in in_bin])
            actual_freq = np.mean([h for p, h in in_bin])
            diff = pred_avg - actual_freq
            n = len(in_bin)
            overunder = "OVER" if diff > 0.03 else "UNDER" if diff < -0.03 else "ok"
            out.write(
                f"  {label:>10s}  {pred_avg:>6.1%}  {actual_freq:>6.1%}  "
                f"{diff:>+6.1%}  {n:>6d}  {overunder}\n"
            )

    # ==================================================================
    # SECTION 4: LOO CROSS-VALIDATION
    # ==================================================================
    out.write("\n" + "=" * 90 + "\n")
    out.write("SECTION 4: LOO CROSS-VALIDATION (Stage 2 Bayesian)\n")
    out.write("-" * 90 + "\n")

    for city_name, res in city_results.items():
        cv = res.get("cv")
        if cv is None:
            out.write(f"\n  {city_name}: insufficient data for LOO-CV\n")
            continue
        ov = cv["overall"]
        out.write(f"\n  {city_name} (models: {', '.join(res['models_used'])}):\n")
        out.write(
            f"    Overall: MAE={ov['mae']:.2f}  RMSE={ov['rmse']:.2f}  "
            f"Bias={ov['bias']:+.2f}  N={ov['n']}\n"
        )
        for lh in sorted(cv["by_lead"]):
            bl = cv["by_lead"][lh]
            out.write(
                f"    D-{lh // 24}:     MAE={bl['mae']:.2f}  "
                f"RMSE={bl['rmse']:.2f}  Bias={bl['bias']:+.2f}  "
                f"N={bl['n']}\n"
            )

    # ==================================================================
    # SECTION 5: SUMMARY
    # ==================================================================
    out.write("\n" + "=" * 90 + "\n")
    out.write("SECTION 5: OVERALL SUMMARY\n")
    out.write("-" * 90 + "\n\n")

    out.write(
        f"  {'Method':>18s}  {'MAE':>6s}  {'RMSE':>6s}  {'Bias':>6s}  "
        f"{'Brier':>7s}  {'LogScr':>7s}\n"
    )
    out.write(f"  {'-' * 60}\n")

    for method in method_order:
        all_errors = []
        for lead_errors in agg_point[method].values():
            all_errors.extend(lead_errors)

        all_prob = []
        for lead_scores in agg_prob.get(method, {}).values():
            all_prob.extend(lead_scores)

        if not all_errors:
            continue
        e = np.array(all_errors)
        mae = np.mean(np.abs(e))
        rmse = np.sqrt(np.mean(e**2))
        bias = np.mean(e)

        if all_prob:
            brier = np.mean([s[0] for s in all_prob])
            logscore = np.mean([s[1] for s in all_prob])
            out.write(
                f"  {method:>18s}  {mae:>5.2f}  {rmse:>5.2f}  "
                f"{bias:>+5.2f}  {brier:>6.4f}  {logscore:>6.3f}\n"
            )
        else:
            out.write(
                f"  {method:>18s}  {mae:>5.2f}  {rmse:>5.2f}  "
                f"{bias:>+5.2f}  {'n/a':>7s}  {'n/a':>7s}\n"
            )

    # Improvement of Stage2 over Climatology
    clim_errors = []
    for errs in agg_point["Climatology"].values():
        clim_errors.extend(errs)
    s2_errors = []
    for errs in agg_point["Stage2 Bayesian"].values():
        s2_errors.extend(errs)

    if clim_errors and s2_errors:
        clim_mae = np.mean(np.abs(clim_errors))
        s2_mae = np.mean(np.abs(s2_errors))
        improvement = (clim_mae - s2_mae) / clim_mae * 100
        out.write(f"\n  Stage2 Bayesian vs Climatology: {improvement:+.1f}% MAE improvement\n")

    out.write(
        f"\n  Total observations across {len(city_results)} cities: "
        f"{sum(r['n_obs'] for r in city_results.values())}\n"
    )
    out.write("\n")

    # Print to stdout
    report = out.getvalue()
    print(report)

    # Save to file
    report_path = os.path.expanduser("~/polymarket/reports/comparison_report.md")
    os.makedirs(os.path.dirname(report_path), exist_ok=True)
    with open(report_path, "w") as f:
        f.write(report)
    print(f"Report saved to {report_path}")


if __name__ == "__main__":
    run_comparison()
