"""Story 16: publish-time pathology audit for OLS model updates.

The audit runs after fit() and before publish. If any check fails, publish is
blocked and the previous model state remains live.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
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
    warnings: list[str] = field(default_factory=list)
    warning_checks: dict[str, bool] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "city": self.city,
            "passed": self.passed,
            "checks": dict(self.checks),
            "reasons": list(self.reasons),
            "metrics": dict(self.metrics),
            "thresholds": dict(self.thresholds),
            "audited_at": self.audited_at,
            "warnings": list(self.warnings),
            "warning_checks": dict(self.warning_checks),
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


def _lead_weight_stats(model, lead_hours: int) -> dict[str, Any] | None:
    try:
        weights = model.effective_weights(lead_hours)
    except Exception:
        return None

    if not isinstance(weights, dict) or not weights:
        return None

    negative_weights = 0
    negative_sum_abs = 0.0
    total_weights = 0
    worst_weight = None
    worst_weight_model = None

    for model_name, raw_weight in weights.items():
        weight = _safe_float(raw_weight)
        if weight is None:
            continue

        total_weights += 1
        if weight < 0:
            negative_weights += 1
            negative_sum_abs += abs(weight)
        if worst_weight is None or weight < worst_weight:
            worst_weight = float(weight)
            worst_weight_model = model_name

    if total_weights == 0:
        return None

    negative_ratio_pct = float(negative_weights / total_weights * 100.0)
    return {
        "lead_hours": int(lead_hours),
        "worst_weight": worst_weight,
        "worst_weight_model": worst_weight_model,
        "negative_weights": negative_weights,
        "total_weights": total_weights,
        "negative_ratio_pct": negative_ratio_pct,
        "negative_sum_abs": float(negative_sum_abs),
    }


def _aggregate_lead_stats(lead_stats: list[dict[str, Any]]) -> dict[str, Any]:
    if not lead_stats:
        return {
            "evaluated_leads": [],
            "worst_weight": None,
            "worst_weight_model": None,
            "worst_weight_lead": None,
            "negative_weights": 0,
            "total_weights": 0,
            "negative_ratio_pct": None,
            "negative_ratio_pct_max": None,
            "negative_ratio_pct_max_lead": None,
            "negative_sum_abs_total": 0.0,
            "negative_sum_abs_max": None,
            "negative_sum_abs_max_lead": None,
        }

    worst_entry = min(
        lead_stats,
        key=lambda item: float("inf") if item["worst_weight"] is None else item["worst_weight"],
    )
    ratio_entry = max(lead_stats, key=lambda item: item["negative_ratio_pct"])
    sum_abs_entry = max(lead_stats, key=lambda item: item["negative_sum_abs"])

    negative_weights = sum(int(item["negative_weights"]) for item in lead_stats)
    total_weights = sum(int(item["total_weights"]) for item in lead_stats)
    negative_ratio_pct = float(negative_weights / total_weights * 100.0) if total_weights else None
    negative_sum_abs_total = float(sum(float(item["negative_sum_abs"]) for item in lead_stats))

    return {
        "evaluated_leads": [int(item["lead_hours"]) for item in lead_stats],
        "worst_weight": worst_entry["worst_weight"],
        "worst_weight_model": worst_entry["worst_weight_model"],
        "worst_weight_lead": int(worst_entry["lead_hours"]),
        "negative_weights": negative_weights,
        "total_weights": total_weights,
        "negative_ratio_pct": negative_ratio_pct,
        "negative_ratio_pct_max": float(ratio_entry["negative_ratio_pct"]),
        "negative_ratio_pct_max_lead": int(ratio_entry["lead_hours"]),
        "negative_sum_abs_total": negative_sum_abs_total,
        "negative_sum_abs_max": float(sum_abs_entry["negative_sum_abs"]),
        "negative_sum_abs_max_lead": int(sum_abs_entry["lead_hours"]),
    }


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
        "max_negative_weights_legacy": v2cfg.MODEL_AUDIT_MAX_NEGATIVE_WEIGHTS,
        "max_negative_ratio_pct": v2cfg.MODEL_AUDIT_MAX_NEGATIVE_RATIO_PCT,
        "max_negative_sum_abs": v2cfg.MODEL_AUDIT_MAX_NEGATIVE_SUM_ABS,
        "block_max_lead_hours": v2cfg.MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS,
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
                "coef_negative_ratio": True,
                "coef_negative_sum_abs": True,
                "behavior_panel_gap_p95": True,
                "behavior_panel_gap_over_block_rate": True,
            },
            reasons=[],
            metrics={"audit_disabled": True},
            thresholds=thresholds,
            audited_at=datetime.now(timezone.utc).isoformat(),
            warnings=[],
            warning_checks={
                "shadow_coef_worst_weight": True,
                "shadow_coef_negative_ratio": True,
                "shadow_coef_negative_sum_abs": True,
            },
        )

    # Coefficient pathology checks.
    lead_stats = []
    for lead_hours in _CANONICAL_LEADS:
        lead_stat = _lead_weight_stats(model, lead_hours)
        if lead_stat is not None:
            lead_stats.append(lead_stat)

    block_lead_stats = [
        stat for stat in lead_stats if stat["lead_hours"] <= thresholds["block_max_lead_hours"]
    ]
    shadow_lead_stats = [
        stat for stat in lead_stats if stat["lead_hours"] > thresholds["block_max_lead_hours"]
    ]

    overall_stats = _aggregate_lead_stats(lead_stats)
    block_stats = _aggregate_lead_stats(block_lead_stats)
    shadow_stats = _aggregate_lead_stats(shadow_lead_stats)
    has_block_leads = bool(block_stats["evaluated_leads"])

    checks = {
        "coef_worst_weight": has_block_leads
        and block_stats["worst_weight"] is not None
        and block_stats["worst_weight"] >= thresholds["min_worst_weight"],
        "coef_negative_ratio": has_block_leads
        and block_stats["negative_ratio_pct"] is not None
        and block_stats["negative_ratio_pct"] <= thresholds["max_negative_ratio_pct"],
        "coef_negative_sum_abs": has_block_leads
        and block_stats["negative_sum_abs_total"] is not None
        and block_stats["negative_sum_abs_total"] <= thresholds["max_negative_sum_abs"],
        "behavior_panel_gap_p95": False,
        "behavior_panel_gap_over_block_rate": False,
    }
    warning_checks = {
        "shadow_coef_worst_weight": shadow_stats["worst_weight"] is None
        or shadow_stats["worst_weight"] >= thresholds["min_worst_weight"],
        "shadow_coef_negative_ratio": shadow_stats["negative_ratio_pct"] is None
        or shadow_stats["negative_ratio_pct"] <= thresholds["max_negative_ratio_pct"],
        "shadow_coef_negative_sum_abs": shadow_stats["negative_sum_abs_total"] is None
        or shadow_stats["negative_sum_abs_total"] <= thresholds["max_negative_sum_abs"],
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
    warnings = []
    if not has_block_leads:
        reasons.append("coef_dispatched_leads_missing")
    else:
        if not checks["coef_worst_weight"]:
            reasons.append("coef_worst_weight")
        if not checks["coef_negative_ratio"]:
            reasons.append("coef_negative_ratio")
        if not checks["coef_negative_sum_abs"]:
            reasons.append("coef_negative_sum_abs")

    if not warning_checks["shadow_coef_worst_weight"]:
        warnings.append("shadow_coef_worst_weight")
    if not warning_checks["shadow_coef_negative_ratio"]:
        warnings.append("shadow_coef_negative_ratio")
    if not warning_checks["shadow_coef_negative_sum_abs"]:
        warnings.append("shadow_coef_negative_sum_abs")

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
        "lead_metrics": {
            str(item["lead_hours"]): {
                "lead_hours": item["lead_hours"],
                "worst_weight": item["worst_weight"],
                "worst_weight_model": item["worst_weight_model"],
                "negative_weights": item["negative_weights"],
                "total_weights": item["total_weights"],
                "negative_ratio_pct": item["negative_ratio_pct"],
                "negative_sum_abs": item["negative_sum_abs"],
            }
            for item in lead_stats
        },
        "block_leads": block_stats["evaluated_leads"],
        "shadow_leads": shadow_stats["evaluated_leads"],
        "worst_weight": overall_stats["worst_weight"],
        "worst_weight_model": overall_stats["worst_weight_model"],
        "worst_weight_lead": overall_stats["worst_weight_lead"],
        "negative_weights": overall_stats["negative_weights"],
        "total_weights": overall_stats["total_weights"],
        "negative_ratio_pct": overall_stats["negative_ratio_pct"],
        "negative_sum_abs": overall_stats["negative_sum_abs_total"],
        "worst_weight_dispatched": block_stats["worst_weight"],
        "worst_weight_dispatched_model": block_stats["worst_weight_model"],
        "worst_weight_dispatched_lead": block_stats["worst_weight_lead"],
        "negative_weights_dispatched": block_stats["negative_weights"],
        "total_weights_dispatched": block_stats["total_weights"],
        "negative_ratio_dispatched_pct": block_stats["negative_ratio_pct"],
        "negative_ratio_dispatched_max_pct": block_stats["negative_ratio_pct_max"],
        "negative_ratio_dispatched_max_lead": block_stats["negative_ratio_pct_max_lead"],
        "negative_sum_abs_dispatched": block_stats["negative_sum_abs_total"],
        "negative_sum_abs_dispatched_max": block_stats["negative_sum_abs_max"],
        "negative_sum_abs_dispatched_max_lead": block_stats["negative_sum_abs_max_lead"],
        "worst_weight_shadow": shadow_stats["worst_weight"],
        "worst_weight_shadow_model": shadow_stats["worst_weight_model"],
        "worst_weight_shadow_lead": shadow_stats["worst_weight_lead"],
        "negative_weights_shadow": shadow_stats["negative_weights"],
        "total_weights_shadow": shadow_stats["total_weights"],
        "negative_ratio_shadow_pct": shadow_stats["negative_ratio_pct"],
        "negative_ratio_shadow_max_pct": shadow_stats["negative_ratio_pct_max"],
        "negative_ratio_shadow_max_lead": shadow_stats["negative_ratio_pct_max_lead"],
        "negative_sum_abs_shadow": shadow_stats["negative_sum_abs_total"],
        "negative_sum_abs_shadow_max": shadow_stats["negative_sum_abs_max"],
        "negative_sum_abs_shadow_max_lead": shadow_stats["negative_sum_abs_max_lead"],
        "legacy_negative_weight_count_exceeded": overall_stats["negative_weights"]
        > thresholds["max_negative_weights_legacy"],
        "shadow_warning_count": len(warnings),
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
        warnings=warnings,
        warning_checks=warning_checks,
    )
