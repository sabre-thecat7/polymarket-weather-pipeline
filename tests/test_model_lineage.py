import json
import sqlite3

import pytest

from v2.model_lineage import (
    MARKET_KEY_HIGHEST_TEMPERATURE,
    MODEL_LINEAGE_TABLES,
    canonical_json,
    ensure_model_lineage_schema,
    stable_json_hash,
    upsert_calibration_version,
    upsert_entity_profile,
    upsert_feature_spec,
    upsert_market_spec,
    upsert_model_version,
    upsert_training_run,
    validate_json_text,
)


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def test_ensure_model_lineage_schema_creates_expected_tables():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'model_%'"
            ).fetchall()
        }
    finally:
        conn.close()

    assert set(MODEL_LINEAGE_TABLES).issubset(tables)
    assert "model_prediction_lineage" not in tables


def test_ensure_model_lineage_schema_is_idempotent():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        ensure_model_lineage_schema(conn)
        count = conn.execute("SELECT COUNT(*) FROM model_market_specs").fetchone()[0]
    finally:
        conn.close()

    assert count == 0


def test_canonical_json_and_hash_are_stable():
    left = {"b": [2, 1], "a": {"unit": "celsius", "resolver": "WU"}}
    right = {"a": {"resolver": "WU", "unit": "celsius"}, "b": [2, 1]}

    assert canonical_json(left) == canonical_json(right)
    assert stable_json_hash(left) == stable_json_hash(right)


def test_canonical_json_rejects_non_json_payload():
    with pytest.raises(ValueError, match="not JSON serializable"):
        canonical_json({"bad": {"not", "json"}})


def test_validate_json_text_requires_valid_object_or_array():
    assert validate_json_text('{"b": 2, "a": 1}', field_name="spec_json") == '{"a":1,"b":2}'
    with pytest.raises(ValueError, match="valid JSON"):
        validate_json_text("{bad", field_name="spec_json")
    with pytest.raises(ValueError, match="object or array"):
        validate_json_text('"string"', field_name="spec_json")


def test_upsert_market_spec_is_idempotent_and_canonicalizes_json():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = upsert_market_spec(
            conn,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            platform="polymarket",
            domain="weather",
            market_type="highest_temperature",
            resolver="Weather Underground",
            target_variable="daily_max_temperature",
            contract_schema="temperature_buckets",
            spec_json=json.dumps({"resolver": "Weather Underground", "unit": "celsius"}),
        )
        second_id = upsert_market_spec(
            conn,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            platform="polymarket",
            domain="weather",
            market_type="highest_temperature",
            resolver="Weather Underground",
            target_variable="daily_max_temperature",
            contract_schema="temperature_buckets",
            spec_json=json.dumps({"unit": "celsius", "resolver": "Weather Underground"}),
        )
        rows = conn.execute("SELECT id, spec_json FROM model_market_specs").fetchall()
    finally:
        conn.close()

    assert first_id == second_id
    assert len(rows) == 1
    assert rows[0]["spec_json"] == '{"resolver":"Weather Underground","unit":"celsius"}'


def test_upsert_feature_spec_reuses_duplicate_natural_key_and_hash():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = upsert_feature_spec(
            conn,
            feature_spec_key="ordinary_least_squares_ridge.baseline_v1.features",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            model_family="ordinary_least_squares_ridge",
            feature_json=json.dumps({"features": ["lead_hours", "gfs", "ecmwf"]}),
        )
        second_id = upsert_feature_spec(
            conn,
            feature_spec_key="ordinary_least_squares_ridge.baseline_v1.features",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            model_family="ordinary_least_squares_ridge",
            feature_json=json.dumps({"features": ["lead_hours", "gfs", "ecmwf"]}),
        )
        rows = conn.execute("SELECT COUNT(*) FROM model_feature_specs").fetchone()[0]
    finally:
        conn.close()

    assert first_id == second_id
    assert rows == 1


def test_upsert_entity_profile_reuses_duplicate_natural_key_and_hash():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = upsert_entity_profile(
            conn,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key="Singapore",
            station_id="WSSS",
            timezone="Asia/Singapore",
            unit="celsius",
            bucket_schema="temperature_buckets",
            profile_json=json.dumps(
                {
                    "entity_key": "Singapore",
                    "station_id": "WSSS",
                    "timezone": "Asia/Singapore",
                }
            ),
        )
        second_id = upsert_entity_profile(
            conn,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key="Singapore",
            station_id="WSSS",
            timezone="Asia/Singapore",
            unit="celsius",
            bucket_schema="temperature_buckets",
            profile_json=json.dumps(
                {
                    "timezone": "Asia/Singapore",
                    "station_id": "WSSS",
                    "entity_key": "Singapore",
                }
            ),
        )
        rows = conn.execute(
            "SELECT id, profile_json FROM model_entity_profiles WHERE entity_key = 'Singapore'"
        ).fetchall()
    finally:
        conn.close()

    assert first_id == second_id
    assert len(rows) == 1
    assert rows[0]["profile_json"] == (
        '{"entity_key":"Singapore","station_id":"WSSS","timezone":"Asia/Singapore"}'
    )


def test_upsert_entity_profile_rejects_invalid_json_before_insert():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        with pytest.raises(ValueError, match="profile_json must contain valid JSON"):
            upsert_entity_profile(
                conn,
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                entity_key="bad",
                profile_json="{bad",
            )
        count = conn.execute("SELECT COUNT(*) FROM model_entity_profiles").fetchone()[0]
    finally:
        conn.close()

    assert count == 0


def test_upsert_feature_spec_rejects_invalid_json_before_insert():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        with pytest.raises(ValueError, match="feature_json must contain valid JSON"):
            upsert_feature_spec(
                conn,
                feature_spec_key="bad",
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                model_family="ordinary_least_squares_ridge",
                feature_json="{bad",
            )
        count = conn.execute("SELECT COUNT(*) FROM model_feature_specs").fetchone()[0]
    finally:
        conn.close()

    assert count == 0


def test_upsert_training_run_is_idempotent_and_canonicalizes_diagnostics():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = upsert_training_run(
            conn,
            run_id="ols-singapore-20260427",
            model_family="ordinary_least_squares_ridge",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key="Singapore",
            status="published",
            diagnostics_json=json.dumps({"b": 2, "a": 1}),
        )
        second_id = upsert_training_run(
            conn,
            run_id="ols-singapore-20260427",
            model_family="ordinary_least_squares_ridge",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key="Singapore",
            status="published",
            diagnostics_json=json.dumps({"a": 1, "b": 2}),
        )
        row = conn.execute("SELECT run_id, diagnostics_json FROM model_training_runs").fetchone()
    finally:
        conn.close()

    assert first_id == "ols-singapore-20260427"
    assert second_id == first_id
    assert row["run_id"] == first_id
    assert row["diagnostics_json"] == '{"a":1,"b":2}'


def test_upsert_training_run_rejects_invalid_diagnostics_before_insert():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        with pytest.raises(ValueError, match="diagnostics_json must contain valid JSON"):
            upsert_training_run(
                conn,
                run_id="bad-run",
                model_family="ordinary_least_squares_ridge",
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                status="failed",
                diagnostics_json="{bad",
            )
        count = conn.execute("SELECT COUNT(*) FROM model_training_runs").fetchone()[0]
    finally:
        conn.close()

    assert count == 0


def test_upsert_model_version_is_idempotent_and_rejects_conflicting_id():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = upsert_model_version(
            conn,
            model_version_id="ordinary_least_squares_ridge.Singapore.baseline_v1",
            model_family="ordinary_least_squares_ridge",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key="Singapore",
            artifact_uri="sqlite://calibration_state/Singapore",
            artifact_hash="artifact-hash-1",
            serving_table="calibration_state",
            serving_key="Singapore",
            publish_status="published",
            metadata_json=json.dumps({"alpha": 0.1, "target": "daily_max_temperature"}),
        )
        second_id = upsert_model_version(
            conn,
            model_version_id="ordinary_least_squares_ridge.Singapore.baseline_v1",
            model_family="ordinary_least_squares_ridge",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            entity_key="Singapore",
            artifact_uri="sqlite://calibration_state/Singapore",
            artifact_hash="artifact-hash-1",
            serving_table="calibration_state",
            serving_key="Singapore",
            publish_status="published",
            metadata_json=json.dumps({"target": "daily_max_temperature", "alpha": 0.1}),
        )
        row = conn.execute("SELECT metadata_json, metadata_hash FROM model_versions").fetchone()
        with pytest.raises(ValueError, match="Conflicting existing model_versions row"):
            upsert_model_version(
                conn,
                model_version_id="ordinary_least_squares_ridge.Singapore.baseline_v1",
                model_family="ordinary_least_squares_ridge",
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                entity_key="Singapore",
                artifact_uri="sqlite://calibration_state/Singapore",
                artifact_hash="different-artifact-hash",
                serving_table="calibration_state",
                serving_key="Singapore",
                publish_status="published",
                metadata_json=json.dumps({"alpha": 0.1, "target": "daily_max_temperature"}),
            )
    finally:
        conn.close()

    assert first_id == "ordinary_least_squares_ridge.Singapore.baseline_v1"
    assert second_id == first_id
    assert row["metadata_json"] == '{"alpha":0.1,"target":"daily_max_temperature"}'
    assert len(row["metadata_hash"]) == 64


def test_upsert_model_version_rejects_invalid_metadata_before_insert():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        with pytest.raises(ValueError, match="metadata_json must contain valid JSON"):
            upsert_model_version(
                conn,
                model_version_id="bad-version",
                model_family="ordinary_least_squares_ridge",
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                metadata_json="{bad",
            )
        count = conn.execute("SELECT COUNT(*) FROM model_versions").fetchone()[0]
    finally:
        conn.close()

    assert count == 0


def test_upsert_calibration_version_reuses_duplicate_content_and_canonicalizes_params():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = upsert_calibration_version(
            conn,
            calibration_version_id="calibration.Singapore.isotonic.v1",
            model_version_id="ordinary_least_squares_ridge.Singapore.baseline_v1",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            calibration_kind="isotonic",
            scope_key="Singapore",
            params_json=json.dumps({"b": [0.2, 0.8], "a": "iso"}),
        )
        second_id = upsert_calibration_version(
            conn,
            calibration_version_id="calibration.Singapore.isotonic.duplicate",
            model_version_id="ordinary_least_squares_ridge.Singapore.baseline_v1",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            calibration_kind="isotonic",
            scope_key="Singapore",
            params_json=json.dumps({"a": "iso", "b": [0.2, 0.8]}),
        )
        row = conn.execute(
            "SELECT calibration_version_id, params_json FROM model_calibration_versions"
        ).fetchone()
        count = conn.execute("SELECT COUNT(*) FROM model_calibration_versions").fetchone()[0]
    finally:
        conn.close()

    assert first_id == "calibration.Singapore.isotonic.v1"
    assert second_id == first_id
    assert count == 1
    assert row["calibration_version_id"] == first_id
    assert row["params_json"] == '{"a":"iso","b":[0.2,0.8]}'


def test_upsert_calibration_version_rejects_invalid_params_before_insert():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        with pytest.raises(ValueError, match="params_json must contain valid JSON"):
            upsert_calibration_version(
                conn,
                calibration_version_id="bad-calibration",
                model_version_id="model-version",
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                calibration_kind="isotonic",
                params_json="{bad",
            )
        count = conn.execute("SELECT COUNT(*) FROM model_calibration_versions").fetchone()[0]
    finally:
        conn.close()

    assert count == 0
