"""Metadata-only model lineage registry schema.

This module deliberately does not participate in runtime model routing. It only
creates and validates the registry tables used to track market specs, feature
specs, model versions, calibration versions, and evaluation runs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Mapping
from typing import Any

from db_router import get_conn

log = logging.getLogger(__name__)

MARKET_KEY_HIGHEST_TEMPERATURE = "polymarket.weather.highest_temperature"

MODEL_LINEAGE_TABLES = [
    "model_market_specs",
    "model_entity_profiles",
    "model_feature_specs",
    "model_training_runs",
    "model_versions",
    "model_calibration_versions",
    "model_evaluation_runs",
    "model_evaluation_slices",
]

MODEL_LINEAGE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS model_market_specs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_key TEXT NOT NULL,
    platform TEXT NOT NULL,
    domain TEXT NOT NULL,
    market_type TEXT NOT NULL,
    resolver TEXT NOT NULL,
    target_variable TEXT NOT NULL,
    contract_schema TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(market_key, spec_hash)
);

CREATE INDEX IF NOT EXISTS idx_model_market_specs_key
    ON model_market_specs(market_key, status);

CREATE TABLE IF NOT EXISTS model_entity_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_key TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    station_id TEXT,
    timezone TEXT,
    unit TEXT,
    bucket_schema TEXT,
    active_from TEXT,
    active_to TEXT,
    profile_json TEXT NOT NULL,
    profile_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(market_key, entity_key, profile_hash)
);

CREATE INDEX IF NOT EXISTS idx_model_entity_profiles_key
    ON model_entity_profiles(market_key, entity_key, status);

CREATE TABLE IF NOT EXISTS model_feature_specs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feature_spec_key TEXT NOT NULL,
    market_key TEXT NOT NULL,
    model_family TEXT NOT NULL,
    feature_json TEXT NOT NULL,
    feature_hash TEXT NOT NULL,
    cutoff_policy_hash TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(market_key, model_family, feature_spec_key, feature_hash)
);

CREATE INDEX IF NOT EXISTS idx_model_feature_specs_lookup
    ON model_feature_specs(market_key, model_family, feature_spec_key, status);

CREATE TABLE IF NOT EXISTS model_training_runs (
    run_id TEXT PRIMARY KEY,
    model_family TEXT NOT NULL,
    market_key TEXT NOT NULL,
    entity_key TEXT,
    feature_spec_id INTEGER,
    training_start_date TEXT,
    training_end_date TEXT,
    code_version TEXT,
    data_snapshot_hash TEXT,
    status TEXT NOT NULL,
    diagnostics_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(feature_spec_id) REFERENCES model_feature_specs(id)
);

CREATE INDEX IF NOT EXISTS idx_model_training_runs_market
    ON model_training_runs(market_key, model_family, entity_key, status);

CREATE TABLE IF NOT EXISTS model_versions (
    model_version_id TEXT PRIMARY KEY,
    training_run_id TEXT,
    model_family TEXT NOT NULL,
    market_key TEXT NOT NULL,
    entity_key TEXT,
    feature_spec_id INTEGER,
    entity_profile_id INTEGER,
    artifact_uri TEXT,
    artifact_hash TEXT,
    serving_table TEXT,
    serving_key TEXT,
    publish_status TEXT NOT NULL DEFAULT 'candidate',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    metadata_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(training_run_id) REFERENCES model_training_runs(run_id),
    FOREIGN KEY(feature_spec_id) REFERENCES model_feature_specs(id),
    FOREIGN KEY(entity_profile_id) REFERENCES model_entity_profiles(id)
);

CREATE INDEX IF NOT EXISTS idx_model_versions_lookup
    ON model_versions(market_key, model_family, entity_key, publish_status);

CREATE TABLE IF NOT EXISTS model_calibration_versions (
    calibration_version_id TEXT PRIMARY KEY,
    model_version_id TEXT NOT NULL,
    market_key TEXT NOT NULL,
    calibration_kind TEXT NOT NULL,
    scope_key TEXT NOT NULL DEFAULT '*',
    params_json TEXT NOT NULL,
    params_hash TEXT NOT NULL,
    training_start_date TEXT,
    training_end_date TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(model_version_id) REFERENCES model_versions(model_version_id),
    UNIQUE(model_version_id, calibration_kind, scope_key, params_hash)
);

CREATE INDEX IF NOT EXISTS idx_model_calibration_versions_lookup
    ON model_calibration_versions(market_key, model_version_id, calibration_kind, status);

CREATE TABLE IF NOT EXISTS model_evaluation_runs (
    evaluation_run_id TEXT PRIMARY KEY,
    market_key TEXT NOT NULL,
    score_start_date TEXT,
    score_end_date TEXT,
    resolution_source TEXT NOT NULL,
    same_key_policy_json TEXT NOT NULL,
    same_key_policy_hash TEXT NOT NULL,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_model_evaluation_runs_market
    ON model_evaluation_runs(market_key, score_start_date, score_end_date);

CREATE TABLE IF NOT EXISTS model_evaluation_slices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluation_run_id TEXT NOT NULL,
    model_version_id TEXT NOT NULL,
    market_key TEXT NOT NULL,
    model_family TEXT NOT NULL,
    entity_key TEXT,
    lead_hours INTEGER,
    side TEXT,
    tier TEXT,
    signal_source TEXT,
    segment_json TEXT NOT NULL DEFAULT '{}',
    n_keys INTEGER NOT NULL DEFAULT 0,
    n_predictions INTEGER NOT NULL DEFAULT 0,
    coverage REAL,
    mae REAL,
    bias REAL,
    rmse REAL,
    brier REAL,
    log_loss REAL,
    pnl REAL,
    profit_factor REAL,
    win_rate REAL,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    metrics_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(evaluation_run_id) REFERENCES model_evaluation_runs(evaluation_run_id),
    FOREIGN KEY(model_version_id) REFERENCES model_versions(model_version_id),
    UNIQUE(evaluation_run_id, model_version_id, segment_json, metrics_hash)
);

CREATE INDEX IF NOT EXISTS idx_model_evaluation_slices_lookup
    ON model_evaluation_slices(market_key, model_family, entity_key, lead_hours, side);
"""


def canonical_json(payload: Mapping[str, Any] | list[Any]) -> str:
    """Return deterministic JSON for registry specs and metric payloads."""
    try:
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Registry payload is not JSON serializable: {exc}") from exc


def stable_json_hash(payload: Mapping[str, Any] | list[Any]) -> str:
    """Return a SHA256 hash of the canonical JSON representation."""
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def validate_json_text(value: str, *, field_name: str) -> str:
    """Validate and canonicalize a JSON text field before it is inserted."""
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field_name} must contain valid JSON: {exc.msg}") from exc
    if not isinstance(parsed, (dict, list)):
        raise ValueError(f"{field_name} must be a JSON object or array")
    return canonical_json(parsed)


def _conflicting_fields(
    row: sqlite3.Row | tuple[Any, ...],
    fields: tuple[str, ...],
    expected: tuple[Any, ...],
) -> list[str]:
    return [
        field for field, actual, wanted in zip(fields, tuple(row), expected) if actual != wanted
    ]


def _raise_conflicting_row(table: str, row_key: str, fields: list[str]) -> None:
    raise ValueError(f"Conflicting existing {table} row for {row_key}: {', '.join(fields)}")


def ensure_model_lineage_schema(conn: sqlite3.Connection | None = None) -> None:
    """Create model lineage registry tables on the provided or trading DB connection."""
    owns_connection = conn is None
    active_conn = conn or get_conn("trading")
    try:
        active_conn.executescript(MODEL_LINEAGE_SCHEMA_SQL)
        active_conn.commit()
    except sqlite3.DatabaseError:
        log.exception("Failed to create model lineage registry schema")
        raise
    finally:
        if owns_connection:
            active_conn.close()


def upsert_market_spec(
    conn: sqlite3.Connection,
    *,
    market_key: str,
    platform: str,
    domain: str,
    market_type: str,
    resolver: str,
    target_variable: str,
    contract_schema: str,
    spec_json: str,
) -> int:
    """Insert or reuse a market spec row and return its id."""
    canonical_spec = validate_json_text(spec_json, field_name="spec_json")
    spec_hash = hashlib.sha256(canonical_spec.encode()).hexdigest()
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO model_market_specs (
                market_key, platform, domain, market_type, resolver, target_variable,
                contract_schema, spec_json, spec_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                market_key,
                platform,
                domain,
                market_type,
                resolver,
                target_variable,
                contract_schema,
                canonical_spec,
                spec_hash,
            ],
        )
        row = conn.execute(
            "SELECT id FROM model_market_specs WHERE market_key = ? AND spec_hash = ?",
            [market_key, spec_hash],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to read model_market_specs row for {market_key}")
        conn.commit()
        return int(row[0])
    except sqlite3.DatabaseError:
        log.exception("Failed to upsert market spec for %s", market_key)
        raise


def upsert_entity_profile(
    conn: sqlite3.Connection,
    *,
    market_key: str,
    entity_key: str,
    profile_json: str,
    station_id: str | None = None,
    timezone: str | None = None,
    unit: str | None = None,
    bucket_schema: str | None = None,
    active_from: str | None = None,
    active_to: str | None = None,
) -> int:
    """Insert or reuse an entity profile row and return its id."""
    canonical_profile = validate_json_text(profile_json, field_name="profile_json")
    profile_hash = hashlib.sha256(canonical_profile.encode()).hexdigest()
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO model_entity_profiles (
                market_key, entity_key, station_id, timezone, unit, bucket_schema,
                active_from, active_to, profile_json, profile_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                market_key,
                entity_key,
                station_id,
                timezone,
                unit,
                bucket_schema,
                active_from,
                active_to,
                canonical_profile,
                profile_hash,
            ],
        )
        row = conn.execute(
            """
            SELECT id FROM model_entity_profiles
            WHERE market_key = ? AND entity_key = ? AND profile_hash = ?
            """,
            [market_key, entity_key, profile_hash],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to read model_entity_profiles row for {entity_key}")
        conn.commit()
        return int(row[0])
    except sqlite3.DatabaseError:
        log.exception("Failed to upsert entity profile %s for %s", entity_key, market_key)
        raise


def upsert_feature_spec(
    conn: sqlite3.Connection,
    *,
    feature_spec_key: str,
    market_key: str,
    model_family: str,
    feature_json: str,
    cutoff_policy_hash: str | None = None,
) -> int:
    """Insert or reuse a feature spec row and return its id."""
    canonical_features = validate_json_text(feature_json, field_name="feature_json")
    feature_hash = hashlib.sha256(canonical_features.encode()).hexdigest()
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO model_feature_specs (
                feature_spec_key, market_key, model_family, feature_json,
                feature_hash, cutoff_policy_hash
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                feature_spec_key,
                market_key,
                model_family,
                canonical_features,
                feature_hash,
                cutoff_policy_hash,
            ],
        )
        row = conn.execute(
            """
            SELECT id FROM model_feature_specs
            WHERE market_key = ? AND model_family = ?
              AND feature_spec_key = ? AND feature_hash = ?
            """,
            [market_key, model_family, feature_spec_key, feature_hash],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to read model_feature_specs row for {feature_spec_key}")
        conn.commit()
        return int(row[0])
    except sqlite3.DatabaseError:
        log.exception("Failed to upsert feature spec %s for %s", feature_spec_key, market_key)
        raise


def upsert_training_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    model_family: str,
    market_key: str,
    status: str,
    entity_key: str | None = None,
    feature_spec_id: int | None = None,
    training_start_date: str | None = None,
    training_end_date: str | None = None,
    code_version: str | None = None,
    data_snapshot_hash: str | None = None,
    diagnostics_json: str = "{}",
) -> str:
    """Insert or reuse a training run row and return its run id."""
    canonical_diagnostics = validate_json_text(diagnostics_json, field_name="diagnostics_json")
    fields = (
        "model_family",
        "market_key",
        "entity_key",
        "feature_spec_id",
        "training_start_date",
        "training_end_date",
        "code_version",
        "data_snapshot_hash",
        "status",
        "diagnostics_json",
    )
    expected = (
        model_family,
        market_key,
        entity_key,
        feature_spec_id,
        training_start_date,
        training_end_date,
        code_version,
        data_snapshot_hash,
        status,
        canonical_diagnostics,
    )
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO model_training_runs (
                run_id, model_family, market_key, entity_key, feature_spec_id,
                training_start_date, training_end_date, code_version,
                data_snapshot_hash, status, diagnostics_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [run_id, *expected],
        )
        row = conn.execute(
            f"SELECT {', '.join(fields)} FROM model_training_runs WHERE run_id = ?",
            [run_id],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to read model_training_runs row for {run_id}")
        mismatches = _conflicting_fields(row, fields, expected)
        if mismatches:
            _raise_conflicting_row("model_training_runs", run_id, mismatches)
        conn.commit()
        return run_id
    except sqlite3.DatabaseError:
        log.exception("Failed to upsert training run %s for %s", run_id, market_key)
        raise


def upsert_model_version(
    conn: sqlite3.Connection,
    *,
    model_version_id: str,
    model_family: str,
    market_key: str,
    metadata_json: str = "{}",
    training_run_id: str | None = None,
    entity_key: str | None = None,
    feature_spec_id: int | None = None,
    entity_profile_id: int | None = None,
    artifact_uri: str | None = None,
    artifact_hash: str | None = None,
    serving_table: str | None = None,
    serving_key: str | None = None,
    publish_status: str = "candidate",
) -> str:
    """Insert or reuse an immutable model version row and return its id."""
    canonical_metadata = validate_json_text(metadata_json, field_name="metadata_json")
    metadata_hash = hashlib.sha256(canonical_metadata.encode()).hexdigest()
    fields = (
        "training_run_id",
        "model_family",
        "market_key",
        "entity_key",
        "feature_spec_id",
        "entity_profile_id",
        "artifact_uri",
        "artifact_hash",
        "serving_table",
        "serving_key",
        "publish_status",
        "metadata_json",
        "metadata_hash",
    )
    expected = (
        training_run_id,
        model_family,
        market_key,
        entity_key,
        feature_spec_id,
        entity_profile_id,
        artifact_uri,
        artifact_hash,
        serving_table,
        serving_key,
        publish_status,
        canonical_metadata,
        metadata_hash,
    )
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO model_versions (
                model_version_id, training_run_id, model_family, market_key, entity_key,
                feature_spec_id, entity_profile_id, artifact_uri, artifact_hash,
                serving_table, serving_key, publish_status, metadata_json, metadata_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [model_version_id, *expected],
        )
        row = conn.execute(
            f"SELECT {', '.join(fields)} FROM model_versions WHERE model_version_id = ?",
            [model_version_id],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to read model_versions row for {model_version_id}")
        mismatches = _conflicting_fields(row, fields, expected)
        if mismatches:
            _raise_conflicting_row("model_versions", model_version_id, mismatches)
        conn.commit()
        return model_version_id
    except sqlite3.DatabaseError:
        log.exception("Failed to upsert model version %s for %s", model_version_id, market_key)
        raise


def upsert_calibration_version(
    conn: sqlite3.Connection,
    *,
    calibration_version_id: str,
    model_version_id: str,
    market_key: str,
    calibration_kind: str,
    params_json: str,
    scope_key: str = "*",
    training_start_date: str | None = None,
    training_end_date: str | None = None,
    status: str = "active",
) -> str:
    """Insert or reuse a calibration version row and return its id."""
    canonical_params = validate_json_text(params_json, field_name="params_json")
    params_hash = hashlib.sha256(canonical_params.encode()).hexdigest()
    fields = (
        "model_version_id",
        "market_key",
        "calibration_kind",
        "scope_key",
        "params_json",
        "params_hash",
        "training_start_date",
        "training_end_date",
        "status",
    )
    expected = (
        model_version_id,
        market_key,
        calibration_kind,
        scope_key,
        canonical_params,
        params_hash,
        training_start_date,
        training_end_date,
        status,
    )
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO model_calibration_versions (
                calibration_version_id, model_version_id, market_key, calibration_kind,
                scope_key, params_json, params_hash, training_start_date,
                training_end_date, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [calibration_version_id, *expected],
        )
        row = conn.execute(
            f"""
            SELECT {", ".join(fields)}
            FROM model_calibration_versions
            WHERE calibration_version_id = ?
            """,
            [calibration_version_id],
        ).fetchone()
        if row is None:
            existing = conn.execute(
                """
                SELECT calibration_version_id FROM model_calibration_versions
                WHERE model_version_id = ? AND calibration_kind = ?
                  AND scope_key = ? AND params_hash = ?
                """,
                [model_version_id, calibration_kind, scope_key, params_hash],
            ).fetchone()
            if existing is None:
                raise RuntimeError(
                    f"Failed to read model_calibration_versions row for {calibration_version_id}"
                )
            conn.commit()
            return str(existing[0])
        mismatches = _conflicting_fields(row, fields, expected)
        if mismatches:
            _raise_conflicting_row("model_calibration_versions", calibration_version_id, mismatches)
        conn.commit()
        return calibration_version_id
    except sqlite3.DatabaseError:
        log.exception(
            "Failed to upsert calibration version %s for %s",
            calibration_version_id,
            model_version_id,
        )
        raise


def upsert_evaluation_run(
    conn: sqlite3.Connection,
    *,
    evaluation_run_id: str,
    market_key: str,
    resolution_source: str,
    same_key_policy_json: str,
    score_start_date: str | None = None,
    score_end_date: str | None = None,
    notes: str | None = None,
) -> str:
    """Insert or reuse an evaluation run row and return its id."""
    canonical_policy = validate_json_text(same_key_policy_json, field_name="same_key_policy_json")
    same_key_policy_hash = hashlib.sha256(canonical_policy.encode()).hexdigest()
    fields = (
        "market_key",
        "score_start_date",
        "score_end_date",
        "resolution_source",
        "same_key_policy_json",
        "same_key_policy_hash",
        "notes",
    )
    expected = (
        market_key,
        score_start_date,
        score_end_date,
        resolution_source,
        canonical_policy,
        same_key_policy_hash,
        notes,
    )
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO model_evaluation_runs (
                evaluation_run_id, market_key, score_start_date, score_end_date,
                resolution_source, same_key_policy_json, same_key_policy_hash, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [evaluation_run_id, *expected],
        )
        row = conn.execute(
            f"SELECT {', '.join(fields)} FROM model_evaluation_runs WHERE evaluation_run_id = ?",
            [evaluation_run_id],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to read model_evaluation_runs row for {evaluation_run_id}")
        mismatches = _conflicting_fields(row, fields, expected)
        if mismatches:
            _raise_conflicting_row("model_evaluation_runs", evaluation_run_id, mismatches)
        conn.commit()
        return evaluation_run_id
    except sqlite3.DatabaseError:
        log.exception("Failed to upsert evaluation run %s", evaluation_run_id)
        raise


def upsert_evaluation_slice(
    conn: sqlite3.Connection,
    *,
    evaluation_run_id: str,
    model_version_id: str,
    market_key: str,
    model_family: str,
    segment_json: str,
    metrics_json: str,
    entity_key: str | None = None,
    lead_hours: int | None = None,
    side: str | None = None,
    tier: str | None = None,
    signal_source: str | None = None,
    n_keys: int = 0,
    n_predictions: int = 0,
    coverage: float | None = None,
    mae: float | None = None,
    bias: float | None = None,
    rmse: float | None = None,
    brier: float | None = None,
    log_loss: float | None = None,
    pnl: float | None = None,
    profit_factor: float | None = None,
    win_rate: float | None = None,
) -> int:
    """Insert or reuse an evaluation slice row and return its row id."""
    canonical_segment = validate_json_text(segment_json, field_name="segment_json")
    canonical_metrics = validate_json_text(metrics_json, field_name="metrics_json")
    metrics_hash = hashlib.sha256(canonical_metrics.encode()).hexdigest()
    fields = (
        "evaluation_run_id",
        "model_version_id",
        "market_key",
        "model_family",
        "entity_key",
        "lead_hours",
        "side",
        "tier",
        "signal_source",
        "segment_json",
        "n_keys",
        "n_predictions",
        "coverage",
        "mae",
        "bias",
        "rmse",
        "brier",
        "log_loss",
        "pnl",
        "profit_factor",
        "win_rate",
        "metrics_json",
        "metrics_hash",
    )
    expected = (
        evaluation_run_id,
        model_version_id,
        market_key,
        model_family,
        entity_key,
        lead_hours,
        side,
        tier,
        signal_source,
        canonical_segment,
        n_keys,
        n_predictions,
        coverage,
        mae,
        bias,
        rmse,
        brier,
        log_loss,
        pnl,
        profit_factor,
        win_rate,
        canonical_metrics,
        metrics_hash,
    )
    try:
        existing = conn.execute(
            """
            SELECT id, metrics_hash FROM model_evaluation_slices
            WHERE evaluation_run_id = ? AND model_version_id = ? AND segment_json = ?
            ORDER BY id
            """,
            [evaluation_run_id, model_version_id, canonical_segment],
        ).fetchone()
        if existing is not None:
            if existing[1] != metrics_hash:
                _raise_conflicting_row(
                    "model_evaluation_slices",
                    f"{evaluation_run_id}/{model_version_id}",
                    ["metrics_json"],
                )
            return int(existing[0])

        conn.execute(
            """
            INSERT INTO model_evaluation_slices (
                evaluation_run_id, model_version_id, market_key, model_family,
                entity_key, lead_hours, side, tier, signal_source, segment_json,
                n_keys, n_predictions, coverage, mae, bias, rmse, brier,
                log_loss, pnl, profit_factor, win_rate, metrics_json, metrics_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            list(expected),
        )
        row = conn.execute(
            f"""
            SELECT id, {", ".join(fields)}
            FROM model_evaluation_slices
            WHERE evaluation_run_id = ? AND model_version_id = ? AND segment_json = ?
            """,
            [evaluation_run_id, model_version_id, canonical_segment],
        ).fetchone()
        if row is None:
            raise RuntimeError(
                f"Failed to read model_evaluation_slices row for {evaluation_run_id}"
            )
        mismatches = _conflicting_fields(row[1:], fields, expected)
        if mismatches:
            _raise_conflicting_row("model_evaluation_slices", evaluation_run_id, mismatches)
        conn.commit()
        return int(row[0])
    except sqlite3.DatabaseError:
        log.exception(
            "Failed to upsert evaluation slice %s for %s",
            evaluation_run_id,
            model_version_id,
        )
        raise
