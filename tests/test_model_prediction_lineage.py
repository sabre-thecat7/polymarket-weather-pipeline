import sqlite3
from unittest.mock import AsyncMock, MagicMock, patch

from v2.model_lineage import (
    MARKET_KEY_HIGHEST_TEMPERATURE,
    ensure_model_lineage_schema,
    upsert_calibration_version,
    upsert_model_version,
    upsert_training_run,
)
from v2.model_prediction_lineage import (
    ensure_signal_lineage_columns,
    lookup_prediction_lineage,
)
from v2.signal_engine import SignalEngine


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _register_published_model(conn: sqlite3.Connection, city: str = "Singapore") -> None:
    ensure_model_lineage_schema(conn)
    upsert_training_run(
        conn,
        run_id="trainer-run-1",
        model_family="ordinary_least_squares_ridge",
        market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
        entity_key=city,
        status="published",
    )
    upsert_model_version(
        conn,
        model_version_id="ordinary_least_squares_ridge.singapore.trainer.20260427T120000Z.abcdef1234",
        training_run_id="trainer-run-1",
        model_family="ordinary_least_squares_ridge",
        market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
        entity_key=city,
        artifact_hash="b" * 64,
        serving_table="calibration_state",
        serving_key=city,
        publish_status="published",
    )
    upsert_calibration_version(
        conn,
        calibration_version_id="ordinary_least_squares_ridge.singapore.trainer.20260427T120000Z.abcdef1234.calibration.1",
        model_version_id="ordinary_least_squares_ridge.singapore.trainer.20260427T120000Z.abcdef1234",
        market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
        calibration_kind="ols_ridge_serving_calibration",
        scope_key=city,
        params_json="{}",
    )


def test_lookup_prediction_lineage_resolves_published_ols_model():
    conn = _make_conn()
    try:
        _register_published_model(conn)
        lineage = lookup_prediction_lineage(
            conn,
            city="Singapore",
            signal_source="ols",
            variant="ols_base",
        )
    finally:
        conn.close()

    assert lineage.status == "resolved"
    assert lineage.model_version_id.startswith("ordinary_least_squares_ridge.singapore.trainer")
    assert lineage.calibration_version_id.endswith("calibration.1")


def test_lookup_prediction_lineage_missing_tables_is_nonfatal_status():
    conn = _make_conn()
    try:
        lineage = lookup_prediction_lineage(
            conn,
            city="Singapore",
            signal_source="ols",
        )
    finally:
        conn.close()

    assert lineage.status == "missing_lineage_tables"
    assert lineage.model_version_id is None
    assert lineage.calibration_version_id is None


def test_signal_lineage_columns_are_nullable_on_existing_signal_table():
    conn = _make_conn()
    try:
        conn.execute("CREATE TABLE v2_signals (id INTEGER PRIMARY KEY, city TEXT)")
        ensure_signal_lineage_columns(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(v2_signals)")}
    finally:
        conn.close()

    assert "model_version_id" in columns
    assert "calibration_version_id" in columns
    assert "lineage_lookup_status" in columns


def test_signal_engine_log_signals_persists_prediction_lineage(tmp_path):
    db_path = tmp_path / "signals.db"

    def _connect(_tier="trading", **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    with patch("v2.signal_engine.get_conn", side_effect=_connect):
        engine = SignalEngine(MagicMock(), AsyncMock())

        conn = _connect()
        try:
            _register_published_model(conn)
        finally:
            conn.close()

        signals = [
            {
                "bucket": "32°C",
                "side": "YES",
                "our_prob": 0.80,
                "mkt_prob": 0.08,
                "edge": 0.72,
                "kelly": 0.10,
                "size_usd": 5.0,
            }
        ]
        prediction = {"posterior_mean": 32.0, "posterior_std": 1.2}

        async def go():
            log_signals = getattr(engine, "_log_signals")
            return await log_signals(
                "Singapore",
                "2026-04-27",
                24,
                signals,
                prediction,
                "test",
                signal_source="ols",
                variant="ols_base",
            )

        import asyncio

        ids = asyncio.run(go())

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT model_version_id, calibration_version_id, lineage_lookup_status FROM v2_signals WHERE id = ?",
            [ids[0]],
        ).fetchone()
    finally:
        conn.close()

    assert row["lineage_lookup_status"] == "resolved"
    assert row["model_version_id"].startswith("ordinary_least_squares_ridge.singapore.trainer")
    assert row["calibration_version_id"].endswith("calibration.1")
