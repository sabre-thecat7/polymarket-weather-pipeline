"""OLS/Ridge baseline snapshot helpers for the model lineage registry."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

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
from v2.model_lineage_markets import (
    highest_temperature_entity_profile,
    highest_temperature_market_spec,
    register_highest_temperature_entity_profile,
    register_highest_temperature_market_spec,
)

log = logging.getLogger(__name__)

MODEL_FAMILY_OLS_RIDGE = "ordinary_least_squares_ridge"
OLS_RIDGE_BASELINE_VERSION = "baseline_v1"
OLS_RIDGE_BASELINE_FEATURE_SPEC_KEY = f"{MODEL_FAMILY_OLS_RIDGE}.baseline_v1.features"
OLS_RIDGE_CALIBRATION_KIND = "ols_ridge_serving_calibration"

_CORE_CALIBRATION_STATE_COLUMNS = (
    "city",
    "tier",
    "n_samples",
    "models_used",
    "intercept",
    "regression_coefs",
    "residual_std",
    "residual_std_by_lead",
    "delta",
    "delta_n",
    "delta_calibrated",
    "mean_spread",
    "rolling_bias",
    "rolling_n",
    "bias_direction",
    "last_updated",
)


@dataclass(frozen=True)
class BaselineSnapshotCityResult:
    """Per-city outcome for an OLS/Ridge baseline snapshot attempt."""

    city: str
    status: Literal["planned", "registered", "skipped", "error"]
    reason: str | None = None
    model_version_id: str | None = None
    training_run_id: str | None = None
    calibration_version_id: str | None = None
    artifact_hash: str | None = None


@dataclass(frozen=True)
class BaselineSnapshotResult:
    """Aggregate outcome for an OLS/Ridge baseline snapshot run."""

    dry_run: bool
    total_serving_rows: int
    market_spec_id: int | None
    feature_spec_id: int | None
    city_results: list[BaselineSnapshotCityResult]

    @property
    def planned_count(self) -> int:
        return sum(1 for result in self.city_results if result.status == "planned")

    @property
    def registered_count(self) -> int:
        return sum(1 for result in self.city_results if result.status == "registered")

    @property
    def skipped_count(self) -> int:
        return sum(1 for result in self.city_results if result.status == "skipped")

    @property
    def error_count(self) -> int:
        return sum(1 for result in self.city_results if result.status == "error")


def ols_ridge_baseline_feature_spec() -> dict[str, Any]:
    """Return the feature specification for the current OLS/Ridge baseline."""
    market_spec = highest_temperature_market_spec()
    return {
        "schema_version": 1,
        "feature_spec_key": OLS_RIDGE_BASELINE_FEATURE_SPEC_KEY,
        "model_family": MODEL_FAMILY_OLS_RIDGE,
        "baseline_version": OLS_RIDGE_BASELINE_VERSION,
        "market_key": MARKET_KEY_HIGHEST_TEMPERATURE,
        "estimator": {
            "class": "sklearn.linear_model.Ridge",
            "fit_intercept": False,
            "alpha_selection": "walkforward_constrained",
        },
        "target": market_spec["target"],
        "feature_cutoff_policy": market_spec["feature_cutoff_policy"],
        "feature_families": [
            "configured_nwp_forecasts",
            "lead_hours_interactions",
            "day_of_year_sin_cos",
            "forecast_model_bias_debiasing",
            "optional_per_lead_overrides",
        ],
        "serving_state": {
            "table": "calibration_state",
            "model_fields": [
                "models_used",
                "intercept",
                "regression_coefs",
                "per_lead_state",
            ],
            "calibration_fields": [
                "residual_std",
                "residual_std_by_lead",
                "delta",
                "delta_n",
                "delta_calibrated",
                "mean_spread",
                "rolling_bias",
                "rolling_n",
                "model_biases",
            ],
        },
    }


def snapshot_ols_ridge_baseline(
    conn: sqlite3.Connection,
    *,
    city_configs: Mapping[str, Mapping[str, Any]],
    dry_run: bool = True,
    active_from: str | None = None,
) -> BaselineSnapshotResult:
    """Register or dry-run current ``calibration_state`` rows as baseline_v1 metadata."""
    serving_rows = _fetch_calibration_state_rows(conn)
    market_spec_id: int | None = None
    feature_spec_id: int | None = None
    if not dry_run:
        ensure_model_lineage_schema(conn)
        market_spec_id = register_highest_temperature_market_spec(conn)
        feature_spec = ols_ridge_baseline_feature_spec()
        feature_spec_id = upsert_feature_spec(
            conn,
            feature_spec_key=OLS_RIDGE_BASELINE_FEATURE_SPEC_KEY,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            model_family=MODEL_FAMILY_OLS_RIDGE,
            feature_json=canonical_json(feature_spec),
            cutoff_policy_hash=stable_json_hash(feature_spec["feature_cutoff_policy"]),
        )

    city_results = [
        _snapshot_city_baseline(
            conn,
            row,
            city_configs=city_configs,
            dry_run=dry_run,
            active_from=active_from,
            feature_spec_id=feature_spec_id,
        )
        for row in serving_rows
    ]
    return BaselineSnapshotResult(
        dry_run=dry_run,
        total_serving_rows=len(serving_rows),
        market_spec_id=market_spec_id,
        feature_spec_id=feature_spec_id,
        city_results=city_results,
    )


def _fetch_calibration_state_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    table_exists = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'calibration_state'"
    ).fetchone()[0]
    if not table_exists:
        raise RuntimeError("calibration_state table is missing; cannot snapshot baseline_v1")

    columns = [row[1] for row in conn.execute("PRAGMA table_info(calibration_state)").fetchall()]
    missing_columns = [
        column for column in _CORE_CALIBRATION_STATE_COLUMNS if column not in columns
    ]
    if missing_columns:
        raise RuntimeError(
            "calibration_state is missing required columns: " + ", ".join(missing_columns)
        )

    cursor = conn.execute("SELECT * FROM calibration_state ORDER BY city")
    selected_columns = [description[0] for description in cursor.description]
    return [dict(zip(selected_columns, row)) for row in cursor.fetchall()]


def _snapshot_city_baseline(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    *,
    city_configs: Mapping[str, Mapping[str, Any]],
    dry_run: bool,
    active_from: str | None,
    feature_spec_id: int | None,
) -> BaselineSnapshotCityResult:
    city = str(row.get("city") or "<unknown>")
    model_version_id = _model_version_id(city)
    training_run_id = f"{model_version_id}.snapshot"
    calibration_version_id = f"{model_version_id}.calibration.{OLS_RIDGE_BASELINE_VERSION}"
    try:
        _validate_calibration_state_row(row)
        city_config = city_configs.get(city)
        if city_config is None:
            raise ValueError(f"{city} missing city config")

        artifact_payload = _artifact_payload(row)
        artifact_hash = stable_json_hash(artifact_payload)

        if dry_run:
            highest_temperature_entity_profile(city, city_config)
            return BaselineSnapshotCityResult(
                city=city,
                status="planned",
                model_version_id=model_version_id,
                training_run_id=training_run_id,
                calibration_version_id=calibration_version_id,
                artifact_hash=artifact_hash,
            )

        if feature_spec_id is None:
            raise RuntimeError("feature_spec_id is required when dry_run is false")

        entity_profile_id = register_highest_temperature_entity_profile(
            conn,
            city=city,
            city_config=city_config,
            active_from=active_from,
        )
        upsert_training_run(
            conn,
            run_id=training_run_id,
            model_family=MODEL_FAMILY_OLS_RIDGE,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key=city,
            feature_spec_id=feature_spec_id,
            training_end_date=str(row.get("last_updated") or ""),
            data_snapshot_hash=artifact_hash,
            status="published",
            diagnostics_json=canonical_json(_training_diagnostics_payload(row)),
        )
        upsert_model_version(
            conn,
            model_version_id=model_version_id,
            training_run_id=training_run_id,
            model_family=MODEL_FAMILY_OLS_RIDGE,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key=city,
            feature_spec_id=feature_spec_id,
            entity_profile_id=entity_profile_id,
            artifact_uri=f"sqlite://trading/calibration_state/{quote(city, safe='')}",
            artifact_hash=artifact_hash,
            serving_table="calibration_state",
            serving_key=city,
            publish_status="published",
            metadata_json=canonical_json(_model_metadata_payload(row, artifact_payload)),
        )
        registered_calibration_id = upsert_calibration_version(
            conn,
            calibration_version_id=calibration_version_id,
            model_version_id=model_version_id,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            calibration_kind=OLS_RIDGE_CALIBRATION_KIND,
            scope_key=city,
            params_json=canonical_json(_calibration_params_payload(row)),
            training_end_date=str(row.get("last_updated") or ""),
            status="active",
        )
        return BaselineSnapshotCityResult(
            city=city,
            status="registered",
            model_version_id=model_version_id,
            training_run_id=training_run_id,
            calibration_version_id=registered_calibration_id,
            artifact_hash=artifact_hash,
        )
    except ValueError as exc:
        log.warning("Skipping OLS/Ridge baseline snapshot for %s: %s", city, exc)
        return BaselineSnapshotCityResult(city=city, status="skipped", reason=str(exc))
    except (RuntimeError, sqlite3.DatabaseError) as exc:
        log.exception("Failed to snapshot OLS/Ridge baseline for %s", city)
        return BaselineSnapshotCityResult(city=city, status="error", reason=str(exc))


def _validate_calibration_state_row(row: Mapping[str, Any]) -> None:
    city = str(row.get("city") or "")
    if not city:
        raise ValueError("calibration_state row missing city")
    n_samples = int(row.get("n_samples") or 0)
    if n_samples <= 0:
        raise ValueError(f"{city} has no training samples")
    models_used = _json_field(row, "models_used", expected_type=list)
    if not models_used:
        raise ValueError(f"{city} has empty models_used")
    regression_coefs = _json_field(row, "regression_coefs", expected_type=dict)
    if not isinstance(regression_coefs.get("beta"), dict):
        raise ValueError(f"{city} regression_coefs missing beta")
    if not isinstance(regression_coefs.get("gamma"), dict):
        raise ValueError(f"{city} regression_coefs missing gamma")
    _json_field(row, "residual_std_by_lead", expected_type=dict)
    _json_field(row, "rolling_bias", expected_type=dict)
    _json_field(row, "rolling_n", expected_type=dict)
    if row.get("per_lead_state"):
        _json_field(row, "per_lead_state", expected_type=dict)
    if row.get("model_biases"):
        _json_field(row, "model_biases", expected_type=dict)


def _json_field(
    row: Mapping[str, Any],
    field_name: str,
    *,
    expected_type: type,
) -> Any:
    raw_value = row.get(field_name)
    if raw_value in (None, ""):
        raw_value = "[]" if expected_type is list else "{}"
    try:
        parsed = json.loads(str(raw_value))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field_name} must contain valid JSON: {exc.msg}") from exc
    if not isinstance(parsed, expected_type):
        raise ValueError(f"{field_name} must be a JSON {expected_type.__name__}")
    return parsed


def _artifact_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "city": row.get("city"),
        "tier": row.get("tier"),
        "n_samples": row.get("n_samples"),
        "models_used": _json_field(row, "models_used", expected_type=list),
        "intercept": row.get("intercept"),
        "regression_coefs": _json_field(row, "regression_coefs", expected_type=dict),
        "residual_std": row.get("residual_std"),
        "residual_std_by_lead": _json_field(row, "residual_std_by_lead", expected_type=dict),
        "delta": row.get("delta"),
        "delta_n": row.get("delta_n"),
        "delta_calibrated": row.get("delta_calibrated"),
        "mean_spread": row.get("mean_spread"),
        "rolling_bias": _json_field(row, "rolling_bias", expected_type=dict),
        "rolling_n": _json_field(row, "rolling_n", expected_type=dict),
        "bias_direction": row.get("bias_direction"),
        "last_updated": row.get("last_updated"),
        "per_lead_state": _json_field(row, "per_lead_state", expected_type=dict)
        if row.get("per_lead_state")
        else None,
        "model_biases": _json_field(row, "model_biases", expected_type=dict)
        if row.get("model_biases")
        else {},
    }


def _model_metadata_payload(
    row: Mapping[str, Any], artifact_payload: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "baseline_version": OLS_RIDGE_BASELINE_VERSION,
        "source_table": "calibration_state",
        "source_last_updated": row.get("last_updated"),
        "artifact_payload": artifact_payload,
        "trade_enabled_at_snapshot": bool(row.get("trade_enabled", 0)),
    }


def _calibration_params_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "residual_std": row.get("residual_std"),
        "residual_std_by_lead": _json_field(row, "residual_std_by_lead", expected_type=dict),
        "delta": row.get("delta"),
        "delta_n": row.get("delta_n"),
        "delta_calibrated": row.get("delta_calibrated"),
        "mean_spread": row.get("mean_spread"),
        "rolling_bias": _json_field(row, "rolling_bias", expected_type=dict),
        "rolling_n": _json_field(row, "rolling_n", expected_type=dict),
        "model_biases": _json_field(row, "model_biases", expected_type=dict)
        if row.get("model_biases")
        else {},
    }


def _training_diagnostics_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "baseline_version": OLS_RIDGE_BASELINE_VERSION,
        "source": "snapshot_existing_calibration_state",
        "n_samples": row.get("n_samples"),
        "tier": row.get("tier"),
        "models_used": _json_field(row, "models_used", expected_type=list),
        "last_updated": row.get("last_updated"),
    }


def _model_version_id(city: str) -> str:
    return f"{MODEL_FAMILY_OLS_RIDGE}.{_identifier_part(city)}.{OLS_RIDGE_BASELINE_VERSION}"


def _identifier_part(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    if not normalized:
        raise ValueError(f"Cannot build lineage identifier from {value!r}")
    return normalized
