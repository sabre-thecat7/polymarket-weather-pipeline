"""
Model comparison report: Stage 1 → 1.5 → 2 Bayesian vs baselines.

Point forecast metrics: MAE, RMSE, bias — overall and per-lead.
Probability metrics: Log-score, Brier score — over 2°F buckets.
Calibration: reliability analysis by probability bin.

Usage:
    python -m models.comparison
"""

import sqlite3
import sys
from collections import defaultdict
from datetime import datetime

import numpy as np
from scipy.stats import norm

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config
from models.bayesian_temp import BayesianTempModel, LEAD_HOURS


# Standard 2°F evaluation buckets covering the plausible NYC range.
EVAL_BUCKETS = [
    ("<30", -np.inf, 30),
    ("30-31", 30, 32), ("32-33", 32, 34), ("34-35", 34, 36),
    ("36-37", 36, 38), ("38-39", 38, 40), ("40-41", 40, 42),
    ("42-43", 42, 44), ("44-45", 44, 46), ("46-47", 46, 48),
    ("48-49", 48, 50), ("50-51", 50, 52), ("52-53", 52, 54),
    ("54-55", 54, 56), ("56-57", 56, 58), ("58-59", 58, 60),
    ("60-61", 60, 62), ("62-63", 62, 64), ("64-65", 64, 66),
    ("66-67", 66, 68), ("68-69", 68, 70), ("70-71", 70, 72),
    ("72-73", 72, 74), ("74-75", 74, 76), ("76-77", 76, 78),
    ("78-79", 78, 80), ("80+", 80, np.inf),
]


def load_comparison_data(db_path=None):
    """Load all (date, lead, model_forecasts, actual) rows."""
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("""
            SELECT f.valid_date, f.lead_hours, f.model, f.high_f, s.max_temp_f
            FROM nwp_forecasts f
            JOIN station_daily s
              ON f.valid_date = s.date
             AND s.station = 'KLGA'
             AND s.source IN ('iem', 'obs_rollup')
            WHERE f.high_f IS NOT NULL AND s.max_temp_f IS NOT NULL
              AND f.lead_hours IS NOT NULL
            ORDER BY f.valid_date, f.lead_hours, f.model
        """).fetchall()
    finally:
        conn.close()

    grouped = defaultdict(dict)
    actuals = {}
    for date, lead, model, high_f, actual in rows:
        # Bucket non-canonical lead hours into nearest canonical lead.
        # 0-12h → D-0(0), 13-36h → D-1(24), 37-60h → D-2(48), 61+ → D-3(72)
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


def load_persistence(db_path=None):
    """Load map of date -> previous day's actual high."""
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("""
            SELECT date, max_temp_f FROM station_daily
            WHERE station = 'KLGA' AND source IN ('iem', 'obs_rollup')
            ORDER BY date
        """).fetchall()
    finally:
        conn.close()
    persistence = {}
    for i in range(1, len(rows)):
        persistence[rows[i][0]] = rows[i - 1][1]
    return persistence


def bucket_probs_from_normal(mean, std, buckets=None):
    """Compute bucket probabilities from a normal distribution."""
    buckets = buckets or EVAL_BUCKETS
    probs = {}
    for label, lo, hi in buckets:
        p = norm.cdf(hi, mean, std) - norm.cdf(lo, mean, std)
        probs[label] = max(p, 1e-10)  # floor to avoid log(0)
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

    # Handle edge case: actual exactly at upper boundary of last bucket
    if correct_label is None:
        correct_label = buckets[-1][0]
        correct_prob = probs.get(correct_label, 1e-10)

    log_score = -np.log(max(correct_prob, 1e-10))
    return brier, log_score, correct_label, correct_prob


def fit_stage1(complete, models, bayesian):
    """
    Fit Stage 1: simple OLS without lead-time interaction terms.
    y = α + Σ(β_m × f_m)
    Returns (intercept, betas, residual_std, residual_std_by_lead).
    """
    X_rows, y_rows, lead_arr = [], [], []
    for obs in complete:
        X_rows.append([obs["forecasts"][m] for m in models])
        y_rows.append(obs["actual"])
        lead_arr.append(obs["lead"])

    X = np.array(X_rows)
    y = np.array(y_rows)
    leads = np.array(lead_arr)

    X_aug = np.column_stack([np.ones(len(y)), X])
    beta_vec, *_ = np.linalg.lstsq(X_aug, y, rcond=None)

    residuals = y - X_aug @ beta_vec
    n_params = len(beta_vec)
    residual_std = max(float(np.std(residuals, ddof=n_params)), 1.0)

    std_by_lead = {}
    for lh in LEAD_HOURS:
        mask = leads == lh
        if mask.sum() >= 5:
            std_by_lead[lh] = max(float(np.std(residuals[mask], ddof=1)), 1.0)
        else:
            std_by_lead[lh] = residual_std

    return {
        "intercept": float(beta_vec[0]),
        "betas": {m: float(beta_vec[1 + i]) for i, m in enumerate(models)},
        "residual_std": residual_std,
        "std_by_lead": std_by_lead,
    }


def predict_stage1(stage1, forecasts, lead):
    """Point prediction from Stage 1 model."""
    pred = stage1["intercept"]
    for m, b in stage1["betas"].items():
        pred += b * forecasts[m]
    return pred


def run_comparison():
    grouped, actuals = load_comparison_data()
    persistence = load_persistence()
    models = config.NWP_MODELS

    # Filter to observations with all 3 models present
    complete = []
    for (date, lead), forecasts in grouped.items():
        if all(m in forecasts for m in models):
            complete.append({
                "date": date,
                "lead": lead,
                "forecasts": forecasts,
                "actual": actuals[(date, lead)],
            })
    complete.sort(key=lambda o: (o["date"], o["lead"]))

    if not complete:
        print("No complete observations found.")
        return

    # Fit models
    bayesian = BayesianTempModel()
    bayesian.fit()
    stage1 = fit_stage1(complete, models, bayesian)

    # =====================================================================
    # PART 1: Point Forecast Errors
    # =====================================================================
    point_errors = defaultdict(lambda: defaultdict(list))

    # =====================================================================
    # PART 2: Probability Scores (log-score, Brier)
    # =====================================================================
    prob_scores = defaultdict(lambda: defaultdict(list))
    # prob_scores[method][lead] = list of (brier, log_score)

    # Calibration bins: collect (predicted_prob, hit) for reliability
    cal_data = defaultdict(list)
    # cal_data[method] = list of (predicted_prob_for_correct_bucket, 1)
    # plus all other buckets as (predicted_prob, 0)

    for obs in complete:
        actual = obs["actual"]
        lead = obs["lead"]
        dt = datetime.strptime(obs["date"], "%Y-%m-%d")

        # --- Climatology ---
        clim_mean, clim_std = bayesian.climatological_prior(dt.month, dt.day)
        point_errors["Climatology"][lead].append(clim_mean - actual)
        clim_probs = bucket_probs_from_normal(clim_mean, clim_std)
        brier, ls, _, _ = score_bucket_probs(clim_probs, actual)
        prob_scores["Climatology"][lead].append((brier, ls))

        # --- Persistence ---
        if obs["date"] in persistence:
            prev = persistence[obs["date"]]
            point_errors["Persistence"][lead].append(prev - actual)
            # Persistence as distribution: yesterday's temp ± historical 1-day change std
            pers_probs = bucket_probs_from_normal(prev, 7.0)  # ~7°F day-to-day std
            brier, ls, _, _ = score_bucket_probs(pers_probs, actual)
            prob_scores["Persistence"][lead].append((brier, ls))

        # --- Raw NWP models ---
        for m in models:
            point_errors[f"Raw {m}"][lead].append(
                obs["forecasts"][m] - actual
            )
            # Raw NWP as distribution: forecast ± per-lead residual std
            raw_std = stage1["std_by_lead"].get(lead, stage1["residual_std"])
            raw_probs = bucket_probs_from_normal(obs["forecasts"][m], raw_std)
            brier, ls, _, _ = score_bucket_probs(raw_probs, actual)
            prob_scores[f"Raw {m}"][lead].append((brier, ls))

        # --- Equal-weight avg ---
        avg = np.mean([obs["forecasts"][m] for m in models])
        point_errors["Equal-wt avg"][lead].append(avg - actual)
        avg_std = stage1["std_by_lead"].get(lead, stage1["residual_std"])
        avg_probs = bucket_probs_from_normal(avg, avg_std)
        brier, ls, _, _ = score_bucket_probs(avg_probs, actual)
        prob_scores["Equal-wt avg"][lead].append((brier, ls))

        # --- Stage 1: OLS, no interactions ---
        s1_pred = predict_stage1(stage1, obs["forecasts"], lead)
        s1_std = stage1["std_by_lead"].get(lead, stage1["residual_std"])
        point_errors["Stage1 OLS"][lead].append(s1_pred - actual)
        s1_probs = bucket_probs_from_normal(s1_pred, s1_std)
        brier, ls, _, _ = score_bucket_probs(s1_probs, actual)
        prob_scores["Stage1 OLS"][lead].append((brier, ls))

        # Stage 1 + Bayesian prior
        s1_like_prec = 1.0 / (s1_std ** 2)
        s1_prior_prec = 1.0 / (clim_std ** 2)
        s1_post_prec = s1_prior_prec + s1_like_prec
        s1_post_mean = (s1_prior_prec * clim_mean + s1_like_prec * s1_pred) / s1_post_prec
        s1_post_std = float(np.sqrt(1.0 / s1_post_prec))
        point_errors["Stage1 Bayesian"][lead].append(s1_post_mean - actual)
        s1b_probs = bucket_probs_from_normal(s1_post_mean, s1_post_std)
        brier, ls, _, _ = score_bucket_probs(s1b_probs, actual)
        prob_scores["Stage1 Bayesian"][lead].append((brier, ls))

        # --- Stage 1.5: Interaction terms, fixed σ ---
        s15_pred = bayesian._regression_predict(obs["forecasts"], lead)
        s15_std = bayesian.residual_std_by_lead.get(lead, bayesian.residual_std)
        point_errors["Stage1.5 reg"][lead].append(s15_pred - actual)
        s15_probs = bucket_probs_from_normal(s15_pred, s15_std)
        brier, ls, _, _ = score_bucket_probs(s15_probs, actual)
        prob_scores["Stage1.5 reg"][lead].append((brier, ls))

        # Stage 1.5 + Bayesian prior
        s15_like_prec = 1.0 / (s15_std ** 2)
        s15_post_prec = s1_prior_prec + s15_like_prec
        s15_post_mean = (s1_prior_prec * clim_mean + s15_like_prec * s15_pred) / s15_post_prec
        s15_post_std = float(np.sqrt(1.0 / s15_post_prec))
        point_errors["Stage1.5 Bayesian"][lead].append(s15_post_mean - actual)
        s15b_probs = bucket_probs_from_normal(s15_post_mean, s15_post_std)
        brier, ls, _, _ = score_bucket_probs(s15b_probs, actual)
        prob_scores["Stage1.5 Bayesian"][lead].append((brier, ls))

        # --- Stage 2: Dynamic σ from ensemble spread ---
        pred2 = bayesian.predict(
            obs["forecasts"], obs["date"], lead_hours=lead
        )
        point_errors["Stage2 Bayesian"][lead].append(
            pred2["posterior_mean"] - actual
        )
        s2_probs = bucket_probs_from_normal(
            pred2["posterior_mean"], pred2["posterior_std"]
        )
        brier, ls, _, _ = score_bucket_probs(s2_probs, actual)
        prob_scores["Stage2 Bayesian"][lead].append((brier, ls))

        # Collect calibration data for Stage 2
        for label, lo, hi in EVAL_BUCKETS:
            p = s2_probs.get(label, 1e-10)
            hit = 1.0 if lo <= actual < hi else 0.0
            cal_data["Stage2 Bayesian"].append((p, hit))
        for label, lo, hi in EVAL_BUCKETS:
            p = s15b_probs.get(label, 1e-10)
            hit = 1.0 if lo <= actual < hi else 0.0
            cal_data["Stage1.5 Bayesian"].append((p, hit))
        for label, lo, hi in EVAL_BUCKETS:
            p = clim_probs.get(label, 1e-10)
            hit = 1.0 if lo <= actual < hi else 0.0
            cal_data["Climatology"].append((p, hit))

    # =====================================================================
    # Print Report
    # =====================================================================
    leads = sorted(set(obs["lead"] for obs in complete))

    method_order = [
        "Climatology", "Persistence",
    ] + [f"Raw {m}" for m in models] + [
        "Equal-wt avg",
        "Stage1 OLS", "Stage1 Bayesian",
        "Stage1.5 reg", "Stage1.5 Bayesian",
        "Stage2 Bayesian",
    ]

    print("=" * 90)
    print("MODEL COMPARISON REPORT")
    print("=" * 90)
    print(f"Observations: {len(complete)}  |  "
          f"Dates: {complete[0]['date']} to {complete[-1]['date']}  |  "
          f"Buckets: {len(EVAL_BUCKETS)} × 2°F")
    print()

    # --- Section 1: Point Forecast Accuracy ---
    print("SECTION 1: POINT FORECAST ACCURACY")
    print("-" * 90)
    print(f"{'Method':>22s}  {'MAE':>6s}  {'RMSE':>6s}  {'Bias':>6s}  {'N':>5s}")
    print("-" * 52)
    for method in method_order:
        all_errors = []
        for lead in leads:
            all_errors.extend(point_errors[method][lead])
        if not all_errors:
            continue
        e = np.array(all_errors)
        print(f"{method:>22s}  {np.mean(np.abs(e)):>5.2f}°  "
              f"{np.sqrt(np.mean(e**2)):>5.2f}°  {np.mean(e):>+5.2f}°  {len(e):>5d}")

    for lead in leads:
        print(f"\n  D-{lead // 24} (lead={lead}h):")
        print(f"  {'Method':>22s}  {'MAE':>6s}  {'RMSE':>6s}  {'Bias':>6s}  {'N':>5s}")
        print(f"  {'-'*50}")
        for method in method_order:
            errors = point_errors[method][lead]
            if not errors:
                continue
            e = np.array(errors)
            print(f"  {method:>22s}  {np.mean(np.abs(e)):>5.2f}°  "
                  f"{np.sqrt(np.mean(e**2)):>5.2f}°  {np.mean(e):>+5.2f}°  {len(e):>5d}")

    # --- Section 2: Probability Calibration Scores ---
    print()
    print("=" * 90)
    print("SECTION 2: PROBABILITY CALIBRATION (over 2°F buckets)")
    print("-" * 90)
    print(f"{'Method':>22s}  {'Brier':>7s}  {'LogScr':>7s}  {'N':>5s}")
    print("-" * 48)

    prob_method_order = [
        "Climatology", "Persistence",
    ] + [f"Raw {m}" for m in models] + [
        "Equal-wt avg",
        "Stage1 OLS", "Stage1 Bayesian",
        "Stage1.5 reg", "Stage1.5 Bayesian",
        "Stage2 Bayesian",
    ]

    for method in prob_method_order:
        all_scores = []
        for lead in leads:
            all_scores.extend(prob_scores[method][lead])
        if not all_scores:
            continue
        briers = [s[0] for s in all_scores]
        logs = [s[1] for s in all_scores]
        print(f"{method:>22s}  {np.mean(briers):>6.4f}  {np.mean(logs):>6.3f}  "
              f"{len(all_scores):>5d}")

    for lead in leads:
        print(f"\n  D-{lead // 24} (lead={lead}h):")
        print(f"  {'Method':>22s}  {'Brier':>7s}  {'LogScr':>7s}  {'N':>5s}")
        print(f"  {'-'*46}")
        for method in prob_method_order:
            scores = prob_scores[method][lead]
            if not scores:
                continue
            briers = [s[0] for s in scores]
            logs = [s[1] for s in scores]
            print(f"  {method:>22s}  {np.mean(briers):>6.4f}  {np.mean(logs):>6.3f}  "
                  f"{len(scores):>5d}")

    # --- Section 3: Calibration Reliability ---
    print()
    print("=" * 90)
    print("SECTION 3: CALIBRATION RELIABILITY (predicted prob vs actual freq)")
    print("-" * 90)

    cal_bins = [(0.0, 0.05), (0.05, 0.15), (0.15, 0.30), (0.30, 0.50), (0.50, 1.01)]
    cal_labels = ["0-5%", "5-15%", "15-30%", "30-50%", "50-100%"]

    for method in ["Climatology", "Stage1.5 Bayesian", "Stage2 Bayesian"]:
        if method not in cal_data:
            continue
        data = cal_data[method]
        print(f"\n  {method}:")
        print(f"  {'Bin':>10s}  {'Pred':>7s}  {'Actual':>7s}  {'Diff':>7s}  {'N':>6s}")
        print(f"  {'-'*44}")

        for (lo, hi), label in zip(cal_bins, cal_labels):
            in_bin = [(p, h) for p, h in data if lo <= p < hi]
            if not in_bin:
                continue
            pred_avg = np.mean([p for p, h in in_bin])
            actual_freq = np.mean([h for p, h in in_bin])
            diff = pred_avg - actual_freq
            n = len(in_bin)
            overunder = "OVER" if diff > 0.03 else "UNDER" if diff < -0.03 else "ok"
            print(f"  {label:>10s}  {pred_avg:>6.1%}  {actual_freq:>6.1%}  "
                  f"{diff:>+6.1%}  {n:>6d}  {overunder}")

    # --- Section 4: LOO Cross-Validation ---
    print()
    print("=" * 90)
    print("SECTION 4: LOO CROSS-VALIDATION (Stage 2 Bayesian)")
    print("-" * 90)
    cv = bayesian.evaluate()
    ov = cv["overall"]
    print(f"  Overall: MAE={ov['mae']:.2f}°  RMSE={ov['rmse']:.2f}°  "
          f"Bias={ov['bias']:+.2f}°  N={ov['n']}")
    for lh in sorted(cv["by_lead"]):
        bl = cv["by_lead"][lh]
        print(f"  D-{lh // 24}:     MAE={bl['mae']:.2f}°  RMSE={bl['rmse']:.2f}°  "
              f"Bias={bl['bias']:+.2f}°  N={bl['n']}")

    # --- Section 5: Stage progression summary ---
    print()
    print("=" * 90)
    print("SECTION 5: STAGE PROGRESSION SUMMARY")
    print("-" * 90)

    stage_methods = [
        ("Stage1 OLS", "Stage1 Bayesian"),
        ("Stage1.5 reg", "Stage1.5 Bayesian"),
        (None, "Stage2 Bayesian"),
    ]

    print(f"  {'Stage':>20s}  {'MAE':>6s}  {'Brier':>7s}  {'LogScr':>7s}  {'Improvement':>12s}")
    print(f"  {'-'*58}")

    prev_mae = None
    for reg_name, bayes_name in stage_methods:
        all_errors = []
        for lead in leads:
            all_errors.extend(point_errors[bayes_name][lead])
        all_prob = []
        for lead in leads:
            all_prob.extend(prob_scores[bayes_name][lead])

        mae = np.mean(np.abs(all_errors))
        brier = np.mean([s[0] for s in all_prob])
        logscore = np.mean([s[1] for s in all_prob])

        if prev_mae is not None:
            improvement = f"{(prev_mae - mae) / prev_mae:+.1%} MAE"
        else:
            improvement = "baseline"
        prev_mae = mae

        print(f"  {bayes_name:>20s}  {mae:>5.2f}°  {brier:>6.4f}  {logscore:>6.3f}  "
              f"{improvement:>12s}")

    print()


if __name__ == "__main__":
    run_comparison()
