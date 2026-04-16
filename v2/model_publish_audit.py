"""Story 16: publish-time pathology audit for OLS model updates.

The audit runs after fit() and before publish. If any check fails, publish is
blocked and the previous model state remains live.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import config
from v2 import config as v2cfg

_CANONICAL_LEADS = [0, 24, 48, 72]


@dataclass
class ModelPublishAuditResult:
    city: str
    passed: bool
    checks: dict[str, bool]
    reasons: list[str]
    metrics: dict[str, Any]
    thresholds: dict[str, Any]
    audited_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "city": self.city,
            "passed": self.passed,
            "checks": dict(self.checks),
            "reasons": list(self.reasons),
            "metrics": dict(self.metrics),
            "thresholds": dict(self.thresholds),
            "audited_at": self.audited_at,
        }


def _safe_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _sample_eval_rows(model, max_eval_rows: int) -> list[dict]:
    rows = model._load_training_data()  # pylint: disable=protected-access
    rows = sorted(rows, key=lambda r: (r.get("date", ""), int(r.get("lead_hours", 0))))
    if max_eval_rows > 0 and len(rows) > max_eval_rows:
        rows = rows[-max_eval_rows:]
    return rows


def _panel_values(city: str, row: dict, candidate_models: list[str]) -> list[float]:
    city_models = config.CITIES.get(city, {}).get("nwp_models", [])

    values = []
    for model_name in city_models:
        fv = _safe_float(row.get(model_name))
        if fv is not None:
            values.append(fv)

    if values:
        return values

    # Fallback: use any candidate model values found in row.
    for model_name in candidate_models:
        fv = _safe_float(row.get(model_name))
        if fv is not None:
            values.append(fv)
    return values


def run_model_publish_audit(
    city: str,
    model,
    *,
    eval_rows: list[dict] | None = None,
) -> ModelPublishAuditResult:
    """Run coefficient + behavioral publish checks for one fitted model."""
    unit_celsius = config.CITIES.get(city, {}).get("temperature_unit") == "celsius"

    thresholds = {
        "min_worst_weight": v2cfg.MODEL_AUDIT_MIN_WORST_WEIGHT,
        "max_negative_weights": v2cfg.MODEL_AUDIT_MAX_NEGATIVE_WEIGHTS,
        "panel_p95_max": (
            v2cfg.MODEL_AUDIT_PANEL_P95_MAX_C if unit_celsius else v2cfg.MODEL_AUDIT_PANEL_P95_MAX_F
        ),
        "panel_over_block_max_pct": v2cfg.MODEL_AUDIT_PANEL_OVER_BLOCK_MAX_PCT,
        "min_panel_models": v2cfg.MODEL_AUDIT_MIN_PANEL_MODELS,
        "max_eval_rows": v2cfg.MODEL_AUDIT_MAX_EVAL_ROWS,
    }

    if not v2cfg.MODEL_AUDIT_ENABLED:
        return ModelPublishAuditResult(
            city=city,
            passed=True,
            checks={
                "coef_worst_weight": True,
                "coef_negative_weight_count": True,
                "behavior_panel_gap_p95": True,
                "behavior_panel_gap_over_block_rate": True,
            },
            reasons=[],
            metrics={"audit_disabled": True},
            thresholds=thresholds,
            audited_at=datetime.now(timezone.utc).isoformat(),
        )

    # Coefficient pathology checks.
    worst_weight = None
    worst_weight_model = None
    worst_weight_lead = None
    negative_weights = 0
    total_weights = 0

    for lead_hours in _CANONICAL_LEADS:
        try:
            weights = model.effective_weights(lead_hours)
        except Exception:
            continue

        for model_name, weight in weights.items():
            total_weights += 1
            if weight < 0:
                negative_weights += 1
            if worst_weight is None or weight < worst_weight:
                worst_weight = float(weight)
                worst_weight_model = model_name
                worst_weight_lead = int(lead_hours)

    checks = {
        "coef_worst_weight": (
            worst_weight is not None and worst_weight >= thresholds["min_worst_weight"]
        ),
        "coef_negative_weight_count": negative_weights <= thresholds["max_negative_weights"],
        "behavior_panel_gap_p95": False,
        "behavior_panel_gap_over_block_rate": False,
    }

    # Behavioral checks: panel_mean - posterior_mean on recent rows.
    if eval_rows is None:
        try:
            eval_rows = _sample_eval_rows(model, thresholds["max_eval_rows"])
        except Exception:
            eval_rows = []

    candidate_models = list(getattr(model, "candidate_models", []))
    gap_block = (
        v2cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C
        if unit_celsius
        else v2cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C * 9.0 / 5.0
    )

    gaps = []
    pred_rows = 0
    gap_over_block = 0
    for row in eval_rows:
        panel_vals = _panel_values(city, row, candidate_models)
        if len(panel_vals) < thresholds["min_panel_models"]:
            continue

        forecasts = {}
        for model_name in candidate_models:
            fv = _safe_float(row.get(model_name))
            if fv is not None:
                forecasts[model_name] = fv
        if not forecasts:
            continue

        date = row.get("date")
        lead_hours = int(row.get("lead_hours", 0))
        if not date:
            continue

        try:
            pred = model.predict(forecasts, date, lead_hours)
            posterior = _safe_float(pred.get("posterior_mean"))
            if posterior is None:
                continue
        except Exception:
            continue

        panel_mean = float(sum(panel_vals) / len(panel_vals))
        gap = panel_mean - posterior
        gaps.append(gap)
        pred_rows += 1
        if gap >= gap_block:
            gap_over_block += 1

    panel_gap_mean = None
    panel_gap_p95 = None
    panel_gap_max = None
    panel_gap_over_block_pct = None
    if gaps:
        sorted_gaps = sorted(gaps)
        p95_idx = max(0, min(len(sorted_gaps) - 1, math.ceil(0.95 * len(sorted_gaps)) - 1))
        panel_gap_mean = float(statistics.mean(gaps))
        panel_gap_p95 = float(sorted_gaps[p95_idx])
        panel_gap_max = float(max(sorted_gaps))
        panel_gap_over_block_pct = float(gap_over_block / len(gaps) * 100.0)

        checks["behavior_panel_gap_p95"] = panel_gap_p95 <= thresholds["panel_p95_max"]
        checks["behavior_panel_gap_over_block_rate"] = (
            panel_gap_over_block_pct <= thresholds["panel_over_block_max_pct"]
        )

    reasons = []
    if not checks["coef_worst_weight"]:
        reasons.append("coef_worst_weight")
    if not checks["coef_negative_weight_count"]:
        reasons.append("coef_negative_weight_count")
    if pred_rows == 0:
        reasons.append("behavior_eval_rows_missing")
    else:
        if not checks["behavior_panel_gap_p95"]:
            reasons.append("behavior_panel_gap_p95")
        if not checks["behavior_panel_gap_over_block_rate"]:
            reasons.append("behavior_panel_gap_over_block_rate")

    passed = all(checks.values()) and pred_rows > 0

    metrics = {
        "unit": "C" if unit_celsius else "F",
        "worst_weight": worst_weight,
        "worst_weight_model": worst_weight_model,
        "worst_weight_lead": worst_weight_lead,
        "negative_weights": negative_weights,
        "total_weights": total_weights,
        "eval_rows": len(eval_rows),
        "pred_rows": pred_rows,
        "panel_gap_mean": panel_gap_mean,
        "panel_gap_p95": panel_gap_p95,
        "panel_gap_max": panel_gap_max,
        "panel_gap_over_block_pct": panel_gap_over_block_pct,
        "panel_gap_block_threshold": gap_block,
    }

    return ModelPublishAuditResult(
        city=city,
        passed=passed,
        checks=checks,
        reasons=reasons,
        metrics=metrics,
        thresholds=thresholds,
        audited_at=datetime.now(timezone.utc).isoformat(),
    )
