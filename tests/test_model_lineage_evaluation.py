import json
import sqlite3

import pytest

from v2.model_lineage import (
    MARKET_KEY_HIGHEST_TEMPERATURE,
    ensure_model_lineage_schema,
    upsert_evaluation_run,
    upsert_evaluation_slice,
    upsert_model_version,
)
from v2.model_lineage_evaluation import record_ols_baseline_signal_evaluation


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _create_signal_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            edge REAL,
            mkt_prob REAL,
            our_prob REAL,
            lead_hours INTEGER,
            signal_source TEXT,
            ts TEXT
        )"""
    )


def _create_actuals_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE wu_daily (
            city TEXT,
            date TEXT,
            max_temp REAL
        )"""
    )


def _register_city_model(conn: sqlite3.Connection, city: str = "Singapore") -> None:
    upsert_model_version(
        conn,
        model_version_id="ordinary_least_squares_ridge.singapore.baseline_v1",
        model_family="ordinary_least_squares_ridge",
        market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
        entity_key=city,
        artifact_hash="a" * 64,
        publish_status="published",
        metadata_json=json.dumps({"baseline_version": "baseline_v1"}),
    )


def test_upsert_evaluation_run_is_idempotent_and_canonicalizes_policy():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first = upsert_evaluation_run(
            conn,
            evaluation_run_id="eval-1",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            score_start_date="2026-04-07",
            score_end_date="2026-04-21",
            resolution_source="Weather Underground",
            same_key_policy_json=json.dumps({"b": 2, "a": 1}),
            notes="baseline",
        )
        second = upsert_evaluation_run(
            conn,
            evaluation_run_id="eval-1",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            score_start_date="2026-04-07",
            score_end_date="2026-04-21",
            resolution_source="Weather Underground",
            same_key_policy_json=json.dumps({"a": 1, "b": 2}),
            notes="baseline",
        )
        row = conn.execute("SELECT same_key_policy_json FROM model_evaluation_runs").fetchone()
    finally:
        conn.close()

    assert first == "eval-1"
    assert second == first
    assert row["same_key_policy_json"] == '{"a":1,"b":2}'


def test_upsert_evaluation_run_rejects_conflicting_id():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        upsert_evaluation_run(
            conn,
            evaluation_run_id="eval-1",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            resolution_source="Weather Underground",
            same_key_policy_json=json.dumps({"a": 1}),
        )
        with pytest.raises(ValueError, match="Conflicting existing model_evaluation_runs row"):
            upsert_evaluation_run(
                conn,
                evaluation_run_id="eval-1",
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                resolution_source="Other Resolver",
                same_key_policy_json=json.dumps({"a": 1}),
            )
    finally:
        conn.close()


def test_upsert_evaluation_slice_is_idempotent_and_rejects_metric_drift():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first = upsert_evaluation_slice(
            conn,
            evaluation_run_id="eval-1",
            model_version_id="model-1",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            model_family="ordinary_least_squares_ridge",
            entity_key="Singapore",
            lead_hours=24,
            side="YES",
            tier="lotto",
            signal_source="ols",
            segment_json=json.dumps({"lead_hours": 24, "city": "Singapore"}),
            metrics_json=json.dumps({"pnl": 0.9, "n": 1}),
            n_keys=1,
            n_predictions=1,
            pnl=0.9,
            brier=0.01,
            win_rate=1.0,
        )
        second = upsert_evaluation_slice(
            conn,
            evaluation_run_id="eval-1",
            model_version_id="model-1",
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            model_family="ordinary_least_squares_ridge",
            entity_key="Singapore",
            lead_hours=24,
            side="YES",
            tier="lotto",
            signal_source="ols",
            segment_json=json.dumps({"city": "Singapore", "lead_hours": 24}),
            metrics_json=json.dumps({"n": 1, "pnl": 0.9}),
            n_keys=1,
            n_predictions=1,
            pnl=0.9,
            brier=0.01,
            win_rate=1.0,
        )
        with pytest.raises(ValueError, match="Conflicting existing model_evaluation_slices row"):
            upsert_evaluation_slice(
                conn,
                evaluation_run_id="eval-1",
                model_version_id="model-1",
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                model_family="ordinary_least_squares_ridge",
                entity_key="Singapore",
                lead_hours=24,
                side="YES",
                tier="lotto",
                signal_source="ols",
                segment_json=json.dumps({"lead_hours": 24, "city": "Singapore"}),
                metrics_json=json.dumps({"pnl": -1.0, "n": 1}),
            )
    finally:
        conn.close()

    assert first == second


def test_record_ols_baseline_signal_evaluation_dry_run_skips_missing_actuals():
    trading_conn = _make_conn()
    weather_conn = _make_conn()
    try:
        ensure_model_lineage_schema(trading_conn)
        _create_signal_tables(trading_conn)
        _create_actuals_table(weather_conn)
        _register_city_model(trading_conn)
        trading_conn.executemany(
            """INSERT INTO v2_signals (
                id, city, market_date, bucket, side, edge, mkt_prob, our_prob,
                lead_hours, signal_source, ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    1,
                    "Singapore",
                    "2026-04-22",
                    "32°C",
                    "YES",
                    0.10,
                    0.08,
                    0.80,
                    24,
                    "ols",
                    "2026-04-21T01:00:00Z",
                ),
                (
                    2,
                    "Singapore",
                    "2026-04-23",
                    "33°C",
                    "NO",
                    0.06,
                    0.20,
                    0.10,
                    24,
                    "ols",
                    "2026-04-22T01:00:00Z",
                ),
            ],
        )
        weather_conn.execute(
            "INSERT INTO wu_daily (city, date, max_temp) VALUES ('Singapore', '2026-04-22', 32.0)"
        )
        result = record_ols_baseline_signal_evaluation(
            trading_conn,
            weather_conn,
            min_market_date="2026-04-22",
            dry_run=True,
        )
        run_rows = trading_conn.execute("SELECT COUNT(*) FROM model_evaluation_runs").fetchone()[0]
        slice_rows = trading_conn.execute(
            "SELECT COUNT(*) FROM model_evaluation_slices"
        ).fetchone()[0]
    finally:
        trading_conn.close()
        weather_conn.close()

    assert result.total_signal_rows == 2
    assert result.deduped_signal_keys == 2
    assert result.scored_signal_keys == 1
    assert result.missing_actual_keys == 1
    assert result.planned_slice_count == 1
    assert run_rows == 0
    assert slice_rows == 0


def test_record_ols_baseline_signal_evaluation_apply_is_idempotent():
    trading_conn = _make_conn()
    weather_conn = _make_conn()
    try:
        ensure_model_lineage_schema(trading_conn)
        _create_signal_tables(trading_conn)
        _create_actuals_table(weather_conn)
        _register_city_model(trading_conn)
        trading_conn.executemany(
            """INSERT INTO v2_signals (
                id, city, market_date, bucket, side, edge, mkt_prob, our_prob,
                lead_hours, signal_source, ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    1,
                    "Singapore",
                    "2026-04-22",
                    "32°C",
                    "YES",
                    0.10,
                    0.08,
                    0.80,
                    24,
                    "ols",
                    "2026-04-21T01:00:00Z",
                ),
                (
                    2,
                    "Singapore",
                    "2026-04-22",
                    "32°C",
                    "YES",
                    0.09,
                    0.08,
                    0.70,
                    24,
                    "ols",
                    "2026-04-21T00:00:00Z",
                ),
                (
                    3,
                    "Singapore",
                    "2026-04-23",
                    "33°C",
                    "NO",
                    0.06,
                    0.20,
                    0.10,
                    0,
                    "ols",
                    "2026-04-22T01:00:00Z",
                ),
            ],
        )
        weather_conn.executemany(
            "INSERT INTO wu_daily (city, date, max_temp) VALUES (?, ?, ?)",
            [("Singapore", "2026-04-22", 32.0), ("Singapore", "2026-04-23", 31.0)],
        )
        first = record_ols_baseline_signal_evaluation(
            trading_conn,
            weather_conn,
            min_market_date="2026-04-22",
            dry_run=False,
        )
        second = record_ols_baseline_signal_evaluation(
            trading_conn,
            weather_conn,
            min_market_date="2026-04-22",
            dry_run=False,
        )
        run_count = trading_conn.execute("SELECT COUNT(*) FROM model_evaluation_runs").fetchone()[0]
        slice_rows = trading_conn.execute(
            "SELECT entity_key, lead_hours, side, tier, n_keys, pnl, brier FROM model_evaluation_slices ORDER BY lead_hours, side"
        ).fetchall()
    finally:
        trading_conn.close()
        weather_conn.close()

    assert first.evaluation_run_id == second.evaluation_run_id
    assert first.registered_slice_count == 2
    assert second.registered_slice_count == 2
    assert run_count == 1
    assert len(slice_rows) == 2
    assert slice_rows[0]["entity_key"] == "Singapore"
    assert slice_rows[0]["lead_hours"] == 0
    assert slice_rows[0]["side"] == "NO"
    assert slice_rows[0]["n_keys"] == 1
    assert slice_rows[1]["lead_hours"] == 24
    assert slice_rows[1]["side"] == "YES"


def test_record_ols_baseline_signal_evaluation_reports_missing_model_version():
    trading_conn = _make_conn()
    weather_conn = _make_conn()
    try:
        ensure_model_lineage_schema(trading_conn)
        _create_signal_tables(trading_conn)
        _create_actuals_table(weather_conn)
        trading_conn.execute(
            """INSERT INTO v2_signals (
                id, city, market_date, bucket, side, edge, mkt_prob, our_prob,
                lead_hours, signal_source, ts
            ) VALUES (1, 'Singapore', '2026-04-22', '32°C', 'YES', 0.10, 0.08, 0.80, 24, 'ols', '2026-04-21T01:00:00Z')"""
        )
        weather_conn.execute(
            "INSERT INTO wu_daily (city, date, max_temp) VALUES ('Singapore', '2026-04-22', 32.0)"
        )
        result = record_ols_baseline_signal_evaluation(
            trading_conn,
            weather_conn,
            min_market_date="2026-04-22",
            dry_run=False,
        )
        slice_count = trading_conn.execute(
            "SELECT COUNT(*) FROM model_evaluation_slices"
        ).fetchone()[0]
    finally:
        trading_conn.close()
        weather_conn.close()

    assert result.scored_signal_keys == 0
    assert result.missing_model_version_keys == 1
    assert slice_count == 0
