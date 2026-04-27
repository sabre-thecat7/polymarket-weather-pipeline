"""Trainer metadata hooks for the model lineage registry."""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

import config
from db_router import get_conn
from models.bayesian_temp import BayesianTempModel
from v2.model_lineage import (
    MARKET_KEY_HIGHEST_TEMPERATURE,
    canonical_json,
    ensure_model_lineage_schema,
    stable_json_hash,
    upsert_calibration_version,
    upsert_feature_spec,
    upsert_model_version,
    upsert_training_run,
)
from v2.model_lineage_baseline import (
    MODEL_FAMILY_OLS_RIDGE,
    OLS_RIDGE_BASELINE_FEATURE_SPEC_KEY,
    OLS_RIDGE_CALIBRATION_KIND,
    ols_ridge_baseline_feature_spec,
)
from v2.model_lineage_markets import (
    register_highest_temperature_entity_profile,
    register_highest_temperature_market_spec,
)

log = logging.getLogger(__name__)

TRAINER_LINEAGE_ENV = "MODEL_LINEAGE_TRAINER_HOOK"


@dataclass(frozen=True)
class TrainerLineageResult:
    """Summary of trainer lineage hook work."""

    status: str
    run_id: str | None = None
    model_version_id: str | None = None
    calibration_version_id: str | None = None
    reason: str | None = None


def trainer_lineage_enabled() -> bool:
    """Return whether trainer lineage writes are enabled."""
    raw = os.getenv(TRAINER_LINEAGE_ENV, "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def record_ols_trainer_lineage(
    *,
    city: str,
    fit_result: dict[str, Any],
    model: BayesianTempModel | None = None,
    conn: sqlite3.Connection | None = None,
    run_at: datetime | None = None,
) -> TrainerLineageResult:
    """Record OLS trainer candidate/publish metadata without affecting routing."""
    if not trainer_lineage_enabled():
        return TrainerLineageResult(status="skipped", reason=f"{TRAINER_LINEAGE_ENV}=disabled")
    if model is not None and not isinstance(model, BayesianTempModel):
        return TrainerLineageResult(status="skipped", reason="unsupported model object")

    city_config = config.CITIES.get(city)
    if city_config is None:
        raise ValueError(f"missing city config for trainer lineage: {city}")

    owns_connection = conn is None
    active_conn = conn or get_conn("trading")
    try:
        ensure_model_lineage_schema(active_conn)
        register_highest_temperature_market_spec(active_conn)
        entity_profile_id = register_highest_temperature_entity_profile(
            active_conn, city=city, city_config=city_config
        )
        feature_spec = ols_ridge_baseline_feature_spec()
        feature_spec_id = upsert_feature_spec(
            active_conn,
            feature_spec_key=OLS_RIDGE_BASELINE_FEATURE_SPEC_KEY,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            model_family=MODEL_FAMILY_OLS_RIDGE,
            feature_json=canonical_json(feature_spec),
            cutoff_policy_hash=stable_json_hash(feature_spec["feature_cutoff_policy"]),
        )

        timestamp = run_at or datetime.now(timezone.utc)
        diagnostics = _diagnostics_payload(fit_result, model, timestamp)
        data_hash = stable_json_hash(diagnostics)
        run_id = _training_run_id(city, timestamp, data_hash)
        status = str(fit_result.get("status") or "unknown")

        upsert_training_run(
            active_conn,
            run_id=run_id,
            model_family=MODEL_FAMILY_OLS_RIDGE,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key=city,
            feature_spec_id=feature_spec_id,
            code_version=_code_version(),
            data_snapshot_hash=data_hash,
            status=status,
            diagnostics_json=canonical_json(diagnostics),
        )

        if not fit_result.get("publish_ok"):
            return TrainerLineageResult(status="registered", run_id=run_id)

        if model is None or not model.is_fitted:
            raise ValueError(f"published trainer lineage for {city} requires a fitted model")

        artifact_payload = model.to_redis_dict(updated_at=timestamp.isoformat())
        artifact_hash = stable_json_hash(artifact_payload)
        model_version_id = _model_version_id(city, timestamp, artifact_hash)
        metadata = {
            "lineage_source": "v2.model_trainer",
            "trainer_status": status,
            "publish_ok": bool(fit_result.get("publish_ok")),
            "audit": fit_result.get("audit"),
            "candidate_model": fit_result.get("candidate_model"),
            "previous_model": fit_result.get("previous_model"),
            "artifact_payload": artifact_payload,
        }
        upsert_model_version(
            active_conn,
            model_version_id=model_version_id,
            training_run_id=run_id,
            model_family=MODEL_FAMILY_OLS_RIDGE,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key=city,
            feature_spec_id=feature_spec_id,
            entity_profile_id=entity_profile_id,
            artifact_uri=f"sqlite://trading/calibration_state/{city}",
            artifact_hash=artifact_hash,
            serving_table="calibration_state",
            serving_key=city,
            publish_status="published",
            metadata_json=canonical_json(metadata),
        )

        calibration_params = _calibration_payload(artifact_payload)
        calibration_version_id = (
            f"{model_version_id}.calibration.{stable_json_hash(calibration_params)[:10]}"
        )
        upsert_calibration_version(
            active_conn,
            calibration_version_id=calibration_version_id,
            model_version_id=model_version_id,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            calibration_kind=OLS_RIDGE_CALIBRATION_KIND,
            scope_key=city,
            params_json=canonical_json(calibration_params),
            status="active",
        )
        return TrainerLineageResult(
            status="registered",
            run_id=run_id,
            model_version_id=model_version_id,
            calibration_version_id=calibration_version_id,
        )
    finally:
        if owns_connection:
            active_conn.close()


def _diagnostics_payload(
    fit_result: dict[str, Any], model: BayesianTempModel | None, run_at: datetime
) -> dict[str, Any]:
    audit = fit_result.get("audit") or {}
    reasons = audit.get("reasons", []) if isinstance(audit, dict) else []
    warnings = audit.get("warnings", []) if isinstance(audit, dict) else []
    payload = {
        "lineage_source": "v2.model_trainer",
        "recorded_at": run_at.isoformat(),
        "city": fit_result.get("city"),
        "status": fit_result.get("status"),
        "publish_ok": bool(fit_result.get("publish_ok")),
        "error": fit_result.get("error"),
        "retain_reason": ";".join(str(reason) for reason in reasons),
        "warnings": warnings,
        "audit": audit,
        "candidate_model": fit_result.get("candidate_model"),
        "previous_model": fit_result.get("previous_model"),
    }
    if model is not None:
        payload["model_snapshot"] = {
            "is_fitted": bool(model.is_fitted),
            "n_samples": getattr(model, "n_samples", None),
            "models_used": list(getattr(model, "models_used", []) or []),
            "ridge_alpha_global": getattr(model, "ridge_alpha_global", None),
            "ridge_alpha_mode": getattr(model, "ridge_alpha_mode", None),
            "ridge_alpha_selection_reason_global": getattr(
                model, "ridge_alpha_selection_reason_global", None
            ),
        }
    return payload


def _calibration_payload(artifact_payload: dict[str, str]) -> dict[str, Any]:
    return {
        "residual_std": artifact_payload.get("residual_std"),
        "residual_std_by_lead": artifact_payload.get("residual_std_by_lead"),
        "delta": artifact_payload.get("delta"),
        "delta_n": artifact_payload.get("delta_n"),
        "delta_calibrated": artifact_payload.get("delta_calibrated"),
        "mean_spread": artifact_payload.get("mean_spread"),
        "rolling_bias": artifact_payload.get("rolling_bias"),
        "rolling_n": artifact_payload.get("rolling_n"),
        "model_biases": artifact_payload.get("model_biases"),
        "per_lead_state": artifact_payload.get("per_lead_state"),
    }


def _training_run_id(city: str, run_at: datetime, data_hash: str) -> str:
    return f"ordinary_least_squares_ridge.{_slug(city)}.trainer.{_stamp(run_at)}.{data_hash[:10]}"


def _model_version_id(city: str, run_at: datetime, artifact_hash: str) -> str:
    return (
        f"ordinary_least_squares_ridge.{_slug(city)}.trainer.{_stamp(run_at)}.{artifact_hash[:10]}"
    )


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _slug(value: str) -> str:
    return value.lower().replace(" ", "_")


@lru_cache(maxsize=1)
def _code_version() -> str:
    env_version = os.getenv("GIT_COMMIT") or os.getenv("SOURCE_VERSION")
    if env_version:
        return env_version
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
        return result.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Unable to resolve git code version for trainer lineage: %s", exc)
        return "unknown"
