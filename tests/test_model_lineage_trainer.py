import json
import sqlite3
from datetime import datetime, timezone

from models.bayesian_temp import BayesianTempModel
from v2.model_lineage_trainer import record_ols_trainer_lineage


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _fitted_model(city: str = "Singapore") -> BayesianTempModel:
    model = BayesianTempModel(city=city)
    model.is_fitted = True
    model.beta = {"gfs": 0.45, "ecmwf": 0.55}
    model.gamma = {"gfs": 0.01, "ecmwf": -0.01}
    model.seasonal_sin = 0.1
    model.seasonal_cos = -0.1
    model.ridge_alpha_mode = "walkforward"
    model.ridge_alpha_global = 1.0
    model.ridge_alpha_cv_mse_global = 0.9
    model.ridge_alpha_best_global = 0.1
    model.ridge_alpha_best_cv_mse_global = 0.88
    model.ridge_alpha_fold_count_global = 5
    model.ridge_alpha_by_lead = {24: 1.0}
    model.ridge_alpha_cv_mse_by_lead = {24: 0.9}
    model.ridge_alpha_best_by_lead = {24: 0.1}
    model.ridge_alpha_best_cv_mse_by_lead = {24: 0.88}
    model.ridge_alpha_fold_count_by_lead = {24: 5}
    model.ridge_alpha_selection_reason_global = "coef_constrained"
    model.ridge_alpha_selection_reason_by_lead = {24: "coef_constrained"}
    model.ridge_alpha_admissible_mse_global = 0.95
    model.ridge_alpha_admissible_mse_by_lead = {24: 0.95}
    model.intercept = 1.25
    model.residual_std = 1.8
    model.residual_std_by_lead = {24: 1.8}
    model.delta = 0.2
    model.ensemble_cal_samples = 10
    model.delta_calibrated = True
    model.mean_spread = 2.3
    model.rolling_bias = {24: -0.2}
    model.rolling_n = {24: 8}
    model.models_used = ["gfs", "ecmwf"]
    model.n_samples = 128
    model.model_biases = {"gfs": {24: -0.3}}
    model.use_per_lead = True
    model.per_lead_models = {24: ["gfs", "ecmwf"]}
    model.per_lead_intercept = {24: 1.1}
    model.per_lead_beta = {24: {"gfs": 0.5, "ecmwf": 0.5}}
    model.per_lead_n = {24: 64}
    model.per_lead_r2 = {24: 0.7}
    return model


def _published_fit_result() -> dict:
    return {
        "city": "Singapore",
        "status": "published",
        "publish_ok": True,
        "audit": {"passed": True, "reasons": [], "warnings": []},
        "error": None,
        "previous_model": {"available": True, "selected_alpha_global": 0.1},
        "candidate_model": {
            "selected_alpha_global": 1.0,
            "selection_reason_global": "coef_constrained",
        },
    }


def test_record_ols_trainer_lineage_writes_published_version_and_calibration():
    conn = _make_conn()
    try:
        result = record_ols_trainer_lineage(
            city="Singapore",
            fit_result=_published_fit_result(),
            model=_fitted_model(),
            conn=conn,
            run_at=datetime(2026, 4, 27, 12, 0, tzinfo=timezone.utc),
        )
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "model_training_runs",
                "model_versions",
                "model_calibration_versions",
            )
        }
        training_row = conn.execute(
            "SELECT status, diagnostics_json FROM model_training_runs"
        ).fetchone()
        version_row = conn.execute(
            "SELECT publish_status, serving_table, serving_key, metadata_json FROM model_versions"
        ).fetchone()
        calibration_row = conn.execute(
            "SELECT calibration_kind, scope_key, params_json FROM model_calibration_versions"
        ).fetchone()
    finally:
        conn.close()

    assert result.status == "registered"
    assert result.run_id is not None
    assert result.model_version_id is not None
    assert result.calibration_version_id is not None
    assert counts == {
        "model_training_runs": 1,
        "model_versions": 1,
        "model_calibration_versions": 1,
    }
    assert training_row["status"] == "published"
    diagnostics = json.loads(training_row["diagnostics_json"])
    assert diagnostics["candidate_model"]["selection_reason_global"] == "coef_constrained"
    assert version_row["publish_status"] == "published"
    assert version_row["serving_table"] == "calibration_state"
    assert version_row["serving_key"] == "Singapore"
    metadata = json.loads(version_row["metadata_json"])
    assert metadata["artifact_payload"]["city"] == "Singapore"
    assert calibration_row["calibration_kind"] == "ols_ridge_serving_calibration"
    assert calibration_row["scope_key"] == "Singapore"
    params = json.loads(calibration_row["params_json"])
    assert json.loads(params["model_biases"]) == {"gfs": {"24": -0.3}}


def test_record_ols_trainer_lineage_retained_candidate_writes_training_run_only():
    conn = _make_conn()
    try:
        fit_result = {
            "city": "Singapore",
            "status": "audit_failed",
            "publish_ok": False,
            "audit": {"passed": False, "reasons": ["behavior_panel_gap_p95"], "warnings": []},
            "error": None,
            "previous_model": {"available": True},
            "candidate_model": {"selected_alpha_global": 1.0},
        }
        result = record_ols_trainer_lineage(
            city="Singapore",
            fit_result=fit_result,
            model=_fitted_model(),
            conn=conn,
            run_at=datetime(2026, 4, 27, 12, 5, tzinfo=timezone.utc),
        )
        training_count = conn.execute("SELECT COUNT(*) FROM model_training_runs").fetchone()[0]
        version_count = conn.execute("SELECT COUNT(*) FROM model_versions").fetchone()[0]
        row = conn.execute("SELECT status, diagnostics_json FROM model_training_runs").fetchone()
    finally:
        conn.close()

    assert result.status == "registered"
    assert result.run_id is not None
    assert result.model_version_id is None
    assert training_count == 1
    assert version_count == 0
    assert row["status"] == "audit_failed"
    diagnostics = json.loads(row["diagnostics_json"])
    assert diagnostics["retain_reason"] == "behavior_panel_gap_p95"


def test_record_ols_trainer_lineage_can_be_disabled(monkeypatch):
    conn = _make_conn()
    monkeypatch.setenv("MODEL_LINEAGE_TRAINER_HOOK", "0")
    try:
        result = record_ols_trainer_lineage(
            city="Singapore",
            fit_result=_published_fit_result(),
            model=_fitted_model(),
            conn=conn,
            run_at=datetime(2026, 4, 27, 12, 0, tzinfo=timezone.utc),
        )
        model_tables = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name LIKE 'model_%'"
        ).fetchone()[0]
    finally:
        conn.close()

    assert result.status == "skipped"
    assert "disabled" in result.reason
    assert model_tables == 0
