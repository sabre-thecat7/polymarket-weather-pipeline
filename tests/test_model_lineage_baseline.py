import json
import sqlite3

from v2.model_lineage_baseline import (
    MODEL_FAMILY_OLS_RIDGE,
    OLS_RIDGE_BASELINE_FEATURE_SPEC_KEY,
    ols_ridge_baseline_feature_spec,
    snapshot_ols_ridge_baseline,
)


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _create_calibration_state(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE calibration_state (
            city TEXT PRIMARY KEY,
            tier INTEGER NOT NULL DEFAULT 1,
            n_samples INTEGER NOT NULL DEFAULT 0,
            models_used TEXT,
            intercept REAL,
            regression_coefs TEXT,
            residual_std REAL,
            residual_std_by_lead TEXT,
            delta REAL DEFAULT 0.15,
            delta_n INTEGER DEFAULT 0,
            delta_calibrated INTEGER DEFAULT 0,
            mean_spread REAL DEFAULT 5.0,
            rolling_bias TEXT,
            rolling_n TEXT,
            bias_direction TEXT DEFAULT 'unknown',
            last_updated TEXT,
            trade_enabled INTEGER DEFAULT 1,
            per_lead_state TEXT,
            model_biases TEXT
        )"""
    )


def _insert_city(conn: sqlite3.Connection, city: str = "Singapore", **overrides) -> None:
    row = {
        "city": city,
        "tier": 2,
        "n_samples": 128,
        "models_used": json.dumps(["gfs", "ecmwf"]),
        "intercept": 1.25,
        "regression_coefs": json.dumps(
            {
                "beta": {"gfs": 0.45, "ecmwf": 0.55},
                "gamma": {"gfs": 0.01, "ecmwf": -0.01},
                "seasonal_sin": 0.1,
                "seasonal_cos": -0.1,
                "ridge_alpha_mode": "walkforward",
                "ridge_alpha_global": 0.1,
            }
        ),
        "residual_std": 1.8,
        "residual_std_by_lead": json.dumps({"0": 1.2, "24": 1.8}),
        "delta": 0.2,
        "delta_n": 12,
        "delta_calibrated": 1,
        "mean_spread": 2.3,
        "rolling_bias": json.dumps({"0": 0.1, "24": -0.2}),
        "rolling_n": json.dumps({"0": 5, "24": 6}),
        "bias_direction": "unknown",
        "last_updated": "2026-04-26T19:58:47-0400",
        "trade_enabled": 1,
        "per_lead_state": json.dumps(
            {
                "models": {"24": ["gfs", "ecmwf"]},
                "intercept": {"24": 1.1},
                "beta": {"24": {"gfs": 0.5, "ecmwf": 0.5}},
                "n": {"24": 64},
                "r2": {"24": 0.7},
            }
        ),
        "model_biases": json.dumps({"gfs": {"24": -0.3}}),
    }
    row.update(overrides)
    conn.execute(
        """INSERT INTO calibration_state (
            city, tier, n_samples, models_used, intercept, regression_coefs,
            residual_std, residual_std_by_lead, delta, delta_n, delta_calibrated,
            mean_spread, rolling_bias, rolling_n, bias_direction, last_updated,
            trade_enabled, per_lead_state, model_biases
        ) VALUES (
            :city, :tier, :n_samples, :models_used, :intercept, :regression_coefs,
            :residual_std, :residual_std_by_lead, :delta, :delta_n, :delta_calibrated,
            :mean_spread, :rolling_bias, :rolling_n, :bias_direction, :last_updated,
            :trade_enabled, :per_lead_state, :model_biases
        )""",
        row,
    )
    conn.commit()


def _city_config() -> dict[str, object]:
    return {
        "lat": 1.36,
        "lon": 103.99,
        "tz": "Asia/Singapore",
        "temperature_unit": "celsius",
        "primary_station": "WSSS",
        "nwp_models": ["gfs", "ecmwf"],
        "stations": {"WSSS": {"role": "primary"}},
    }


def test_ols_ridge_baseline_feature_spec_declares_serving_contract():
    spec = ols_ridge_baseline_feature_spec()

    assert spec["feature_spec_key"] == OLS_RIDGE_BASELINE_FEATURE_SPEC_KEY
    assert spec["model_family"] == MODEL_FAMILY_OLS_RIDGE
    assert spec["baseline_version"] == "baseline_v1"
    assert spec["estimator"]["class"] == "sklearn.linear_model.Ridge"
    assert "regression_coefs" in spec["serving_state"]["model_fields"]
    assert "delta" in spec["serving_state"]["calibration_fields"]


def test_snapshot_ols_ridge_baseline_dry_run_does_not_write_registry_tables():
    conn = _make_conn()
    try:
        _create_calibration_state(conn)
        _insert_city(conn)

        result = snapshot_ols_ridge_baseline(
            conn,
            city_configs={"Singapore": _city_config()},
            dry_run=True,
        )
        model_tables = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name LIKE 'model_%'"
        ).fetchone()[0]
    finally:
        conn.close()

    assert result.dry_run is True
    assert result.total_serving_rows == 1
    assert result.planned_count == 1
    assert result.city_results[0].status == "planned"
    assert result.city_results[0].model_version_id == (
        "ordinary_least_squares_ridge.singapore.baseline_v1"
    )
    assert model_tables == 0


def test_snapshot_ols_ridge_baseline_apply_is_idempotent():
    conn = _make_conn()
    try:
        _create_calibration_state(conn)
        _insert_city(conn)

        first = snapshot_ols_ridge_baseline(
            conn,
            city_configs={"Singapore": _city_config()},
            dry_run=False,
            active_from="2026-04-27",
        )
        second = snapshot_ols_ridge_baseline(
            conn,
            city_configs={"Singapore": _city_config()},
            dry_run=False,
            active_from="2026-04-27",
        )
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "model_market_specs",
                "model_entity_profiles",
                "model_feature_specs",
                "model_training_runs",
                "model_versions",
                "model_calibration_versions",
            )
        }
        model_row = conn.execute(
            "SELECT artifact_hash, metadata_json FROM model_versions"
        ).fetchone()
        calibration_row = conn.execute(
            "SELECT params_json FROM model_calibration_versions"
        ).fetchone()
    finally:
        conn.close()

    assert first.registered_count == 1
    assert second.registered_count == 1
    assert counts == {
        "model_market_specs": 1,
        "model_entity_profiles": 1,
        "model_feature_specs": 1,
        "model_training_runs": 1,
        "model_versions": 1,
        "model_calibration_versions": 1,
    }
    assert len(model_row["artifact_hash"]) == 64

    metadata = json.loads(model_row["metadata_json"])
    assert metadata["baseline_version"] == "baseline_v1"
    assert metadata["artifact_payload"]["models_used"] == ["gfs", "ecmwf"]

    params = json.loads(calibration_row["params_json"])
    assert params["residual_std"] == 1.8
    assert params["model_biases"] == {"gfs": {"24": -0.3}}


def test_snapshot_ols_ridge_baseline_reports_missing_city_config_without_model_version():
    conn = _make_conn()
    try:
        _create_calibration_state(conn)
        _insert_city(conn, city="Unknown City")

        result = snapshot_ols_ridge_baseline(conn, city_configs={}, dry_run=False)
        model_version_count = conn.execute("SELECT COUNT(*) FROM model_versions").fetchone()[0]
    finally:
        conn.close()

    assert result.skipped_count == 1
    assert "missing city config" in result.city_results[0].reason
    assert model_version_count == 0


def test_snapshot_ols_ridge_baseline_reports_malformed_serving_json():
    conn = _make_conn()
    try:
        _create_calibration_state(conn)
        _insert_city(conn, regression_coefs="{bad")

        result = snapshot_ols_ridge_baseline(
            conn,
            city_configs={"Singapore": _city_config()},
            dry_run=False,
        )
        model_version_count = conn.execute("SELECT COUNT(*) FROM model_versions").fetchone()[0]
    finally:
        conn.close()

    assert result.skipped_count == 1
    assert "regression_coefs must contain valid JSON" in result.city_results[0].reason
    assert model_version_count == 0
