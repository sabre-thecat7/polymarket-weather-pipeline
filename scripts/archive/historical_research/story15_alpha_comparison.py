"""Story 15 chunk 3: all-city heuristic vs walk-forward alpha comparison.

Builds an offline artifact comparing legacy heuristic Ridge alpha selection
against Story 15 walk-forward selection for every city.

Outputs:
- reports/story15_alpha_comparison_<timestamp>.csv
- reports/story15_alpha_comparison_<timestamp>.md
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config  # noqa: E402
from models.bayesian_temp import BayesianTempModel  # noqa: E402

CANONICAL_LEADS = [0, 24, 48, 72]


def _region(city: str) -> str:
    return "INTL" if config.CITIES[city].get("temperature_unit") == "celsius" else "US"


def _fmt(v, ndigits: int = 3) -> str:
    if v is None:
        return "NA"
    if isinstance(v, float):
        return f"{v:.{ndigits}f}"
    return str(v)


def _sample_eval_rows(model: BayesianTempModel, max_eval_rows: int) -> list[dict]:
    rows = model._load_training_data()
    rows = sorted(rows, key=lambda r: (r["date"], r["lead_hours"]))
    if max_eval_rows > 0 and len(rows) > max_eval_rows:
        rows = rows[-max_eval_rows:]
    return rows


def _weight_stats(model: BayesianTempModel) -> dict:
    worst = None
    worst_model = ""
    worst_lead = None
    neg_count = 0
    total = 0

    for lead_hours in CANONICAL_LEADS:
        try:
            weights = model.effective_weights(lead_hours)
        except Exception:
            continue
        for model_name, weight in weights.items():
            total += 1
            if weight < 0:
                neg_count += 1
            if worst is None or weight < worst:
                worst = float(weight)
                worst_model = model_name
                worst_lead = int(lead_hours)

    return {
        "worst_weight": float(worst) if worst is not None else None,
        "worst_weight_model": worst_model,
        "worst_weight_lead": worst_lead,
        "negative_weights": neg_count,
        "weights_total": total,
    }


def _panel_divergence_stats(
    model: BayesianTempModel,
    rows: list[dict],
    panel_models: list[str],
    is_celsius: bool,
) -> dict:
    divs = []
    preds = 0
    threshold = 3.0 if is_celsius else 5.0

    for obs in rows:
        values = [float(obs[m]) for m in panel_models if m in obs]
        if len(values) < 3:
            continue

        panel_mean = float(sum(values) / len(values))
        forecasts = {m: float(obs[m]) for m in model.candidate_models if m in obs}
        if not forecasts:
            continue

        try:
            pred = model.predict(forecasts, obs["date"], int(obs["lead_hours"]))
        except Exception:
            continue

        posterior = float(pred["posterior_mean"])
        div = panel_mean - posterior
        divs.append(div)
        preds += 1

    if not divs:
        return {
            "pred_rows": 0,
            "div_mean": None,
            "div_p95": None,
            "div_max": None,
            "div_over_threshold_pct": None,
        }

    div_sorted = sorted(divs)
    p95_idx = min(len(div_sorted) - 1, max(0, int(0.95 * len(div_sorted)) - 1))
    over = sum(1 for d in divs if d >= threshold)

    return {
        "pred_rows": preds,
        "div_mean": float(statistics.mean(divs)),
        "div_p95": float(div_sorted[p95_idx]),
        "div_max": float(max(divs)),
        "div_over_threshold_pct": float(over / len(divs) * 100.0),
    }


def _fit_city(city: str, mode: str) -> BayesianTempModel:
    model = BayesianTempModel(city=city, use_wu=config.WU_TRAIN_ENABLED)
    model.fit(ridge_alpha_mode=mode)
    return model


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def _write_markdown(path: Path, rows: list[dict], failures: list[dict], elapsed_s: float) -> None:
    ts = datetime.now(timezone.utc).isoformat()

    improved_worst = [
        r
        for r in rows
        if (
            r["worst_weight_new"] is not None
            and r["worst_weight_old"] is not None
            and r["worst_weight_new"] > r["worst_weight_old"]
        )
    ]
    improved_div = [
        r
        for r in rows
        if (
            r["div_p95_new"] is not None
            and r["div_p95_old"] is not None
            and r["div_p95_new"] < r["div_p95_old"]
        )
    ]

    by_div_delta_desc = sorted(
        [r for r in rows if r["div_p95_delta"] is not None],
        key=lambda r: r["div_p95_delta"],
        reverse=True,
    )
    by_div_delta_asc = sorted(
        [r for r in rows if r["div_p95_delta"] is not None],
        key=lambda r: r["div_p95_delta"],
    )
    intl_rows = [r for r in rows if r["region"] == "INTL"]
    intl_hot = sorted(
        [r for r in intl_rows if r["div_p95_new"] is not None],
        key=lambda r: r["div_p95_new"],
        reverse=True,
    )

    lines = []
    lines.append("# Story 15 Alpha Comparison Artifact")
    lines.append("")
    lines.append(f"Generated: {ts}")
    lines.append(f"Cities attempted: {len(rows) + len(failures)}")
    lines.append(f"Cities succeeded: {len(rows)}")
    lines.append(f"Cities failed: {len(failures)}")
    lines.append(f"Elapsed seconds: {elapsed_s:.2f}")
    lines.append("")
    lines.append("## Headline")
    lines.append("")
    lines.append(
        f"- Cities with improved worst negative weight: {len(improved_worst)}/{len(rows) if rows else 0}"
    )
    lines.append(
        f"- Cities with lower p95(panel - posterior) divergence: {len(improved_div)}/{len(rows) if rows else 0}"
    )
    lines.append("")

    lines.append("## Biggest Divergence Worsening (Top 10)")
    lines.append("")
    lines.append("| City | Region | p95 old | p95 new | delta | alpha old | alpha new |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for r in by_div_delta_desc[:10]:
        lines.append(
            "| {} | {} | {} | {} | {} | {} | {} |".format(
                r["city"],
                r["region"],
                _fmt(r["div_p95_old"]),
                _fmt(r["div_p95_new"]),
                _fmt(r["div_p95_delta"]),
                _fmt(r["alpha_global_old"]),
                _fmt(r["alpha_global_new"]),
            )
        )
    lines.append("")

    lines.append("## Biggest Divergence Improvement (Top 10)")
    lines.append("")
    lines.append("| City | Region | p95 old | p95 new | delta | alpha old | alpha new |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for r in by_div_delta_asc[:10]:
        lines.append(
            "| {} | {} | {} | {} | {} | {} | {} |".format(
                r["city"],
                r["region"],
                _fmt(r["div_p95_old"]),
                _fmt(r["div_p95_new"]),
                _fmt(r["div_p95_delta"]),
                _fmt(r["alpha_global_old"]),
                _fmt(r["alpha_global_new"]),
            )
        )
    lines.append("")

    lines.append("## INTL-First Validation Watchlist (Highest New p95 Divergence)")
    lines.append("")
    lines.append("| City | p95 old | p95 new | delta | worst w old | worst w new |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for r in intl_hot[:15]:
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                r["city"],
                _fmt(r["div_p95_old"]),
                _fmt(r["div_p95_new"]),
                _fmt(r["div_p95_delta"]),
                _fmt(r["worst_weight_old"]),
                _fmt(r["worst_weight_new"]),
            )
        )
    lines.append("")

    if failures:
        lines.append("## Failures")
        lines.append("")
        for f in failures:
            lines.append("- {}: {}".format(f["city"], f["error"]))
        lines.append("")

    path.write_text("\n".join(lines))


def build_artifact(max_eval_rows: int, output_prefix: str | None = None) -> tuple[Path, Path]:
    out_dir = Path("reports")
    out_dir.mkdir(parents=True, exist_ok=True)

    stamp = output_prefix or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    csv_path = out_dir / f"story15_alpha_comparison_{stamp}.csv"
    md_path = out_dir / f"story15_alpha_comparison_{stamp}.md"

    rows = []
    failures = []

    t0 = time.monotonic()
    for city in sorted(config.CITIES.keys()):
        is_celsius = config.CITIES[city].get("temperature_unit") == "celsius"
        panel_models = config.CITIES[city].get("nwp_models", [])

        try:
            old_model = _fit_city(city, mode="heuristic")
            new_model = _fit_city(city, mode="walkforward")

            eval_rows = _sample_eval_rows(new_model, max_eval_rows=max_eval_rows)

            old_w = _weight_stats(old_model)
            new_w = _weight_stats(new_model)

            old_div = _panel_divergence_stats(old_model, eval_rows, panel_models, is_celsius)
            new_div = _panel_divergence_stats(new_model, eval_rows, panel_models, is_celsius)

            row = {
                "city": city,
                "region": _region(city),
                "unit": "C" if is_celsius else "F",
                "eval_rows": len(eval_rows),
                "n_samples_old": old_model.n_samples,
                "n_samples_new": new_model.n_samples,
                "alpha_mode_old": old_model.ridge_alpha_mode,
                "alpha_mode_new": new_model.ridge_alpha_mode,
                "alpha_global_old": old_model.ridge_alpha_global,
                "alpha_global_new": new_model.ridge_alpha_global,
                "alpha_global_delta": old_model.ridge_alpha_global - new_model.ridge_alpha_global,
                "worst_weight_old": old_w["worst_weight"],
                "worst_weight_new": new_w["worst_weight"],
                "worst_weight_delta": (
                    None
                    if old_w["worst_weight"] is None or new_w["worst_weight"] is None
                    else new_w["worst_weight"] - old_w["worst_weight"]
                ),
                "worst_weight_model_old": old_w["worst_weight_model"],
                "worst_weight_model_new": new_w["worst_weight_model"],
                "worst_weight_lead_old": old_w["worst_weight_lead"],
                "worst_weight_lead_new": new_w["worst_weight_lead"],
                "negative_weights_old": old_w["negative_weights"],
                "negative_weights_new": new_w["negative_weights"],
                "div_rows_old": old_div["pred_rows"],
                "div_rows_new": new_div["pred_rows"],
                "div_mean_old": old_div["div_mean"],
                "div_mean_new": new_div["div_mean"],
                "div_mean_delta": (
                    None
                    if old_div["div_mean"] is None or new_div["div_mean"] is None
                    else new_div["div_mean"] - old_div["div_mean"]
                ),
                "div_p95_old": old_div["div_p95"],
                "div_p95_new": new_div["div_p95"],
                "div_p95_delta": (
                    None
                    if old_div["div_p95"] is None or new_div["div_p95"] is None
                    else new_div["div_p95"] - old_div["div_p95"]
                ),
                "div_max_old": old_div["div_max"],
                "div_max_new": new_div["div_max"],
                "div_over_threshold_pct_old": old_div["div_over_threshold_pct"],
                "div_over_threshold_pct_new": new_div["div_over_threshold_pct"],
            }
            rows.append(row)

        except Exception as exc:
            failures.append({"city": city, "error": str(exc)})

    elapsed_s = time.monotonic() - t0
    _write_csv(csv_path, rows)
    _write_markdown(md_path, rows, failures, elapsed_s)

    return csv_path, md_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Story 15 all-city alpha comparison artifact")
    parser.add_argument(
        "--max-eval-rows",
        type=int,
        default=180,
        help="Max recent training rows per city for panel-divergence evaluation (default: 180)",
    )
    parser.add_argument(
        "--output-prefix",
        type=str,
        default=None,
        help="Optional output filename stamp override",
    )
    args = parser.parse_args()

    csv_path, md_path = build_artifact(
        max_eval_rows=max(1, args.max_eval_rows),
        output_prefix=args.output_prefix,
    )

    print(f"csv={csv_path}")
    print(f"markdown={md_path}")


if __name__ == "__main__":
    main()
