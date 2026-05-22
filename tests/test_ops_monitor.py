"""Tests for v2/ops_monitor.py — metrics collection, thresholds, alerting."""

import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from v2.ops_monitor import (
    _collect_model_audit_warning_metrics,
    _persist_metrics,
    _upsert_alerts,
    check_thresholds,
    collect_metrics,
    ensure_ops_tables,
)


@pytest.fixture
def ops_db(tmp_path):
    """Create a temporary trading DB with ops + v2 tables.

    Returns (db_path, patcher) — patcher is a context manager that patches get_conn
    to return connections to the temp DB.
    """
    db_path = str(tmp_path / "trading.db")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    # Minimal v2 tables for metric queries
    conn.execute("""
        CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY, ts TEXT, city TEXT, signal_source TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY, created_at TEXT, status TEXT, mode TEXT,
            city TEXT, market_date TEXT, bucket TEXT, side TEXT, price REAL,
            size_usd REAL, lead_hours INTEGER, signal_source TEXT,
            clob_order_id TEXT, simulated_fill_price REAL, latency_ms REAL
        )
    """)
    conn.execute("""
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY, order_id INTEGER, city TEXT, market_date TEXT,
            bucket TEXT, side TEXT, entry_price REAL, shares REAL, cost_basis REAL,
            status TEXT, mode TEXT, pnl REAL, exit_ts TEXT, created_at TEXT, updated_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY, order_id INTEGER, fill_ts TEXT,
            shares_filled REAL, fill_price REAL, cumulative_filled REAL
        )
    """)
    conn.commit()
    conn.close()

    def _make_conn(*args, **kwargs):
        c = sqlite3.connect(db_path)
        c.execute("PRAGMA busy_timeout=5000")
        return c

    # Patch get_conn globally for the module and create tables
    with patch("v2.ops_monitor.get_conn", side_effect=_make_conn):
        ensure_ops_tables()

    return db_path, _make_conn


class TestSchema:
    def test_ensure_ops_tables_creates_all(self, ops_db):
        db_path, make_conn = ops_db
        conn = make_conn()
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "ops_metrics" in tables
        assert "ops_alerts" in tables
        assert "pnl_daily" in tables
        cols = {r[1] for r in conn.execute("PRAGMA table_info(ops_metrics)").fetchall()}
        assert "wallet_usdc" in cols
        assert "deployed_live" in cols
        assert "committed_live" in cols
        assert "committed_live_db" in cols
        assert "committed_live_gap_usdc" in cols
        assert "wallet_expected_usdc" in cols
        assert "wallet_drift_usdc" in cols
        assert "wallet_basis_gap_usdc" in cols
        assert "model_audit_shadow_warning_cities" in cols
        assert "model_audit_shadow_warning_live_cities" in cols
        assert "d0_shadow_candidates_24h" in cols
        assert "d0_shadow_paper_fills_24h" in cols
        assert "d0_shadow_source_age_p95_min" in cols
        assert "d0_shadow_stale_source_count" in cols
        assert "d0_shadow_settled_pf" in cols
        assert "d0_shadow_settled_net_pnl" in cols
        conn.close()

    def test_ensure_ops_tables_idempotent(self, ops_db):
        """Calling ensure_ops_tables twice doesn't crash."""
        _, make_conn = ops_db
        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            ensure_ops_tables()
        conn = make_conn()
        count = conn.execute("SELECT COUNT(*) FROM ops_metrics").fetchone()[0]
        assert count == 0
        conn.close()


class TestPersistMetrics:
    def test_persist_and_read(self, ops_db):
        _, make_conn = ops_db
        metrics = {
            "ts": "2026-04-09T12:00:00+00:00",
            "heartbeat_age_s": 15.0,
            "redis_ok": 1,
            "signals_15m": 500,
            "orders_15m": 20,
            "fills_15m": 3,
            "cancels_15m": 10,
            "rejects_15m": 7,
            "open_positions_dry": 120,
            "open_positions_live": 7,
            "daily_pnl_dry": 50.0,
            "daily_pnl_live": -10.0,
            "cumulative_pnl_live": 25.0,
            "fill_rate_7d": 18.0,
            "avg_slippage_7d": 2.5,
            "clob_errors_today": 3,
            "wallet_usdc": 420.0,
            "deployed_live": 50.0,
            "committed_live": 20.0,
            "committed_live_db": 25.0,
            "committed_live_gap_usdc": 5.0,
            "wallet_expected_usdc": 430.0,
            "wallet_drift_usdc": -10.0,
            "wallet_basis_gap_usdc": -10.0,
            "bankroll_live": 500.0,
            "loss_cap_pct": 10.0,
            "model_audit_shadow_warning_cities": 2,
            "model_audit_shadow_warning_live_cities": 1,
        }
        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            _persist_metrics(metrics)

        conn = make_conn()
        row = conn.execute(
            "SELECT ts, signals_15m, open_positions_live, wallet_drift_usdc, model_audit_shadow_warning_live_cities FROM ops_metrics"
        ).fetchone()
        assert row[0] == "2026-04-09T12:00:00+00:00"
        assert row[1] == 500
        assert row[2] == 7
        assert row[3] == -10.0
        assert row[4] == 1
        conn.close()

    def test_persist_d0_shadow_metrics(self, ops_db):
        _, make_conn = ops_db
        metrics = {
            "ts": "2026-05-10T18:00:00+00:00",
            "d0_shadow_candidates_24h": 3,
            "d0_shadow_paper_fills_24h": 2,
            "d0_shadow_source_age_p95_min": 28.0,
            "d0_shadow_stale_source_count": 0,
            "d0_shadow_settled_pf": 1.4,
            "d0_shadow_settled_net_pnl": 12.5,
        }
        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            _persist_metrics(metrics)

        conn = make_conn()
        row = conn.execute(
            """SELECT d0_shadow_candidates_24h, d0_shadow_paper_fills_24h,
                      d0_shadow_source_age_p95_min, d0_shadow_settled_pf,
                      d0_shadow_settled_net_pnl
               FROM ops_metrics"""
        ).fetchone()
        assert row[0] == 3
        assert row[1] == 2
        assert row[2] == 28.0
        assert row[3] == 1.4
        assert row[4] == 12.5
        conn.close()


class TestThresholds:
    def test_heartbeat_stale_triggers(self):
        metrics = {"heartbeat_age_s": 600.0, "redis_ok": 1}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "heartbeat_stale" in keys
        assert breaches[0]["severity"] == "CRITICAL"

    def test_heartbeat_fresh_no_trigger(self):
        metrics = {"heartbeat_age_s": 15.0, "redis_ok": 1}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "heartbeat_stale" not in keys

    def test_redis_down_triggers(self):
        metrics = {"redis_ok": 0}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "redis_down" in keys

    def test_loss_cap_alert_disabled_even_at_high_pct(self):
        metrics = {"loss_cap_pct": 85.0}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "daily_loss_cap" not in keys

    def test_loss_cap_ok_at_50pct(self):
        metrics = {"loss_cap_pct": 50.0}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "daily_loss_cap" not in keys

    def test_none_values_skip_gracefully(self):
        metrics = {"heartbeat_age_s": None, "redis_ok": None, "fill_rate_7d": None}
        breaches = check_thresholds(metrics)
        assert len(breaches) == 0

    def test_wallet_drift_triggers_on_deficit(self):
        metrics = {"wallet_drift_usdc": -75.0}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "wallet_drift_high" in keys

    def test_wallet_drift_small_gap_ok(self):
        metrics = {"wallet_drift_usdc": 12.5}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "wallet_drift_high" not in keys

    def test_committed_live_gap_triggers(self):
        metrics = {"committed_live_gap_usdc": 75.0}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "committed_live_gap_high" in keys

    def test_multiple_breaches(self):
        metrics = {
            "heartbeat_age_s": 999.0,
            "redis_ok": 0,
            "loss_cap_pct": 90.0,
            "forecast_age_max_s": 20000.0,
        }
        breaches = check_thresholds(metrics)
        assert len(breaches) == 3
        keys = [b["alert_key"] for b in breaches]
        assert "daily_loss_cap" not in keys

    def test_shadow_audit_warning_live_triggers(self):
        metrics = {"model_audit_shadow_warning_live_cities": 2}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "model_audit_shadow_warning_live" in keys

    def test_d0_shadow_stale_source_triggers(self):
        metrics = {"d0_shadow_stale_source_count": 1}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "d0_shadow_stale_sources" in keys

    def test_d0_shadow_source_age_p95_triggers(self):
        metrics = {"d0_shadow_source_age_p95_min": 91.0}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "d0_shadow_source_age_p95" in keys

    def test_d0_shadow_settled_pf_low_triggers(self):
        metrics = {"d0_shadow_settled_pf": 0.8}
        breaches = check_thresholds(metrics)
        keys = [b["alert_key"] for b in breaches]
        assert "d0_shadow_settled_pf_low" in keys


class TestAlertUpsert:
    def test_create_and_resolve(self, ops_db):
        _, make_conn = ops_db

        # Create alert
        breaches = [
            {"alert_key": "test_alert", "severity": "WARNING", "message": "test", "detail": ""}
        ]
        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            _upsert_alerts(breaches)

        conn = make_conn()
        active = conn.execute("SELECT COUNT(*) FROM ops_alerts WHERE status='active'").fetchone()[0]
        assert active == 1
        conn.close()

        # Resolve (no breaches)
        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            _upsert_alerts([])

        conn2 = make_conn()
        resolved = conn2.execute(
            "SELECT COUNT(*) FROM ops_alerts WHERE status='resolved'"
        ).fetchone()[0]
        assert resolved == 1
        conn2.close()

    def test_no_duplicate_alerts(self, ops_db):
        _, make_conn = ops_db
        breaches = [{"alert_key": "dup_test", "severity": "CRITICAL", "message": "x", "detail": ""}]

        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            _upsert_alerts(breaches)
            _upsert_alerts(breaches)  # Same breach again

        conn = make_conn()
        total = conn.execute(
            "SELECT COUNT(*) FROM ops_alerts WHERE alert_key='dup_test' AND status='active'"
        ).fetchone()[0]
        assert total == 1  # Not duplicated
        conn.close()


class TestCollectMetrics:
    @pytest.mark.asyncio
    async def test_collect_model_audit_warning_metrics_counts_live_and_total(self):
        class RedisStub:
            async def hget(self, key, field):
                payloads = {
                    "pm:model_audit:Taipei": '{"warnings": ["coef_negative_ratio"]}',
                    "pm:model_audit:Seoul": '{"warnings": ["coef_worst_weight"]}',
                    "pm:model_audit:NYC": '{"warnings": []}',
                }
                return payloads.get(key)

        with patch(
            "config.CITIES",
            {"Taipei": {}, "Seoul": {}, "NYC": {}},
        ):
            with patch("v2.config.V2_LIVE_CITIES", {"Taipei", "Seoul"}):
                metrics = await _collect_model_audit_warning_metrics(RedisStub())

        assert metrics["model_audit_shadow_warning_cities"] == 2
        assert metrics["model_audit_shadow_warning_live_cities"] == 2

    @pytest.mark.asyncio
    async def test_collect_with_no_redis(self, ops_db):
        """collect_metrics handles redis=None gracefully."""
        _, make_conn = ops_db
        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            with patch("v2.bankroll.effective_bankroll", return_value=500.0):
                with patch("v2.ops_monitor._get_wallet_usdc_cached", return_value=None):
                    with patch("v2.ops_monitor._get_open_order_metrics_cached", return_value=None):
                        metrics = await collect_metrics(redis=None)

        assert "ts" in metrics
        assert metrics["redis_ok"] == 0
        assert metrics.get("signals_15m", 0) == 0
        assert metrics["loss_cap_pct"] == 0.0

    @pytest.mark.asyncio
    async def test_collect_includes_d0_shadow_metrics(self, ops_db):
        from wallet_analytics.d0_shadow_store import (
            ensure_d0_shadow_schema,
            record_d0_shadow_run,
            upsert_d0_shadow_candidates,
        )

        _, make_conn = ops_db
        conn = make_conn()
        conn.row_factory = sqlite3.Row
        ensure_d0_shadow_schema(conn)
        now = datetime.now(timezone.utc).isoformat()
        record_d0_shadow_run(
            conn,
            run_id="run-1",
            run_ts=now,
            mode="paper_dry",
            strategy_version="d0_shadow_v1",
            city_count=1,
            candidate_count=1,
        )
        upsert_d0_shadow_candidates(
            conn,
            run_id="run-1",
            candidates=[
                {
                    "candidate_key": "Austin|2026-05-10|>=90|YES|" + now,
                    "replay_ts": now,
                    "city": "Austin",
                    "market_date": "2026-05-10",
                    "bucket": ">=90",
                    "side": "YES",
                    "candidate_class": "d0_tail_threshold_lock",
                    "strategy_variant": "running_max_only",
                    "observed_running_max": 91.0,
                    "observed_max_source": "metar",
                    "observed_max_age_min": 20.0,
                    "remaining_cross_prob": 0.0,
                    "entry_price": 0.93,
                    "market_yield": 0.07,
                    "price_band": "85-95c",
                    "source_confidence": "ready",
                    "wallet_participation": "absent",
                    "tail_loss_flag": 0,
                    "decision_label": "pre-lock candidate",
                    "quote_fetch_ts": now,
                    "paper_status": "paper_filled",
                    "paper_fill_price": 0.93,
                    "paper_fill_shares": 100.0,
                    "paper_notional": 93.0,
                    "paper_fill_reason": "crossed_snapshot_ask",
                }
            ],
        )
        conn.close()

        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            with patch("v2.bankroll.effective_bankroll", return_value=500.0):
                with patch("v2.ops_monitor._get_wallet_usdc_cached", return_value=None):
                    with patch("v2.ops_monitor._get_open_order_metrics_cached", return_value=None):
                        metrics = await collect_metrics(redis=None)

        assert metrics["d0_shadow_candidates_24h"] == 1
        assert metrics["d0_shadow_paper_fills_24h"] == 1
        assert metrics["d0_shadow_source_age_p95_min"] == 20.0
        assert metrics["d0_shadow_settled_pf"] is None

    @pytest.mark.asyncio
    async def test_collect_d0_shadow_settled_pf_uses_settled_window(self, ops_db):
        from wallet_analytics.d0_shadow_store import (
            ensure_d0_shadow_schema,
            record_d0_shadow_run,
            settle_d0_shadow_candidate,
            upsert_d0_shadow_candidates,
        )

        _, make_conn = ops_db
        conn = make_conn()
        conn.row_factory = sqlite3.Row
        ensure_d0_shadow_schema(conn)
        old_replay = datetime.now(timezone.utc) - timedelta(days=30)
        record_d0_shadow_run(
            conn,
            run_id="run-settled",
            run_ts=old_replay.isoformat(),
            mode="paper_dry",
            strategy_version="d0_shadow_v1",
            city_count=1,
            candidate_count=20,
        )
        candidates = []
        for index in range(20):
            market_date = (old_replay.date() + timedelta(days=index)).isoformat()
            candidates.append(
                {
                    "candidate_key": f"Austin|{market_date}|>=90|YES|{index}",
                    "replay_ts": old_replay.isoformat(),
                    "city": "Austin",
                    "market_date": market_date,
                    "bucket": ">=90",
                    "side": "YES",
                    "candidate_class": "d0_tail_threshold_lock",
                    "strategy_variant": "running_max_only",
                    "observed_running_max": 91.0,
                    "observed_max_source": "metar",
                    "observed_max_age_min": 20.0,
                    "remaining_cross_prob": 0.0,
                    "entry_price": 0.93,
                    "market_yield": 0.07,
                    "price_band": "85-95c",
                    "source_confidence": "ready",
                    "wallet_participation": "absent",
                    "tail_loss_flag": 0,
                    "decision_label": "pre-lock candidate",
                    "quote_fetch_ts": old_replay.isoformat(),
                    "paper_status": "paper_filled",
                    "paper_fill_price": 0.93,
                    "paper_fill_shares": 100.0,
                    "paper_notional": 93.0,
                    "paper_fill_reason": "crossed_snapshot_ask",
                }
            )
        upsert_d0_shadow_candidates(conn, run_id="run-settled", candidates=candidates)
        for index in range(20):
            settle_d0_shadow_candidate(
                conn,
                candidate_key=f"Austin|{(old_replay.date() + timedelta(days=index)).isoformat()}|>=90|YES|{index}",
                final_wu_max=92.0,
                settled_win=index < 10,
                gross_profit=10.0 if index < 10 else 0.0,
                gross_loss=0.0 if index < 10 else 5.0,
                net_pnl=10.0 if index < 10 else -5.0,
                settled_at=datetime.now(timezone.utc).isoformat(),
            )
        conn.close()

        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            with patch("v2.bankroll.effective_bankroll", return_value=500.0):
                with patch("v2.ops_monitor._get_wallet_usdc_cached", return_value=None):
                    with patch("v2.ops_monitor._get_open_order_metrics_cached", return_value=None):
                        metrics = await collect_metrics(redis=None)

        assert metrics["d0_shadow_candidates_24h"] == 0
        assert metrics["d0_shadow_settled_pf"] == 2.0
        assert metrics["d0_shadow_settled_net_pnl"] == 50.0

    @pytest.mark.asyncio
    async def test_collect_computes_wallet_drift(self, ops_db):
        """collect_metrics computes expected cash and drift from wallet + inventory."""
        _, make_conn = ops_db
        conn = make_conn()
        conn.execute(
            """INSERT INTO v2_orders
               (id, created_at, status, mode, city, market_date, bucket, side, price, size_usd, lead_hours, signal_source)
               VALUES (1, '2026-04-09T12:00:00+00:00', 'acked', 'live', 'Taipei', '2026-04-10', '31°C', 'NO', 0.75, 20.0, 24, 'ols')"""
        )
        conn.execute(
            """INSERT INTO v2_positions
               (id, order_id, city, market_date, bucket, side, entry_price, shares, cost_basis, status, mode, pnl, exit_ts, created_at, updated_at)
               VALUES (1, 1, 'Taipei', '2026-04-10', '31°C', 'NO', 0.75, 66.67, 50.0, 'open', 'live', 0.0, NULL, '2026-04-09T12:00:00+00:00', '2026-04-09T12:00:00+00:00')"""
        )
        conn.commit()
        conn.close()

        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            with patch("v2.bankroll.effective_bankroll", return_value=500.0):
                with patch("v2.ops_monitor._get_wallet_usdc_cached", return_value=430.0):
                    with patch("v2.ops_monitor._get_open_order_metrics_cached", return_value=None):
                        metrics = await collect_metrics(redis=None)

        assert metrics["wallet_usdc"] == 430.0
        assert metrics["deployed_live"] == 50.0
        assert metrics["committed_live"] == 20.0
        assert metrics["committed_live_db"] == 20.0
        assert metrics["wallet_expected_usdc"] == 430.0
        assert metrics["wallet_drift_usdc"] == 0.0

    @pytest.mark.asyncio
    async def test_collect_prefers_clob_reconciled_commitment(self, ops_db):
        """collect_metrics uses remaining DB BUY notional so CLOB/DB committed cash aligns."""
        _, make_conn = ops_db
        conn = make_conn()
        conn.execute(
            """INSERT INTO v2_orders
               (id, created_at, status, mode, city, market_date, bucket, side, price, size_usd, lead_hours, signal_source)
               VALUES (1, '2026-04-09T12:00:00+00:00', 'partial', 'live', 'Taipei', '2026-04-10', '31°C', 'NO', 0.75, 20.0, 24, 'ols')"""
        )
        conn.execute(
            """INSERT INTO v2_fills
               (order_id, fill_ts, shares_filled, fill_price, cumulative_filled)
               VALUES (1, '2026-04-09T12:05:00+00:00', 20.6666667, 0.75, 20.6666667)"""
        )
        conn.execute(
            """INSERT INTO v2_positions
               (id, order_id, city, market_date, bucket, side, entry_price, shares, cost_basis, status, mode, pnl, exit_ts, created_at, updated_at)
               VALUES (1, 1, 'Taipei', '2026-04-10', '31°C', 'NO', 0.75, 66.67, 50.0, 'open', 'live', 0.0, NULL, '2026-04-09T12:00:00+00:00', '2026-04-09T12:00:00+00:00')"""
        )
        conn.commit()
        conn.close()

        reconciled = {
            "orders": [],
            "open_order_count": 1,
            "open_buy_order_count": 1,
            "committed_buy_usdc": 4.5,
        }

        with patch("v2.ops_monitor.get_conn", side_effect=make_conn):
            with patch("v2.bankroll.effective_bankroll", return_value=500.0):
                with patch("v2.ops_monitor._get_wallet_usdc_cached", return_value=445.5):
                    with patch(
                        "v2.ops_monitor._get_open_order_metrics_cached", return_value=reconciled
                    ):
                        metrics = await collect_metrics(redis=None)

        assert metrics["committed_live_db"] == pytest.approx(4.5)
        assert metrics["committed_live"] == 4.5
        assert metrics["committed_live_gap_usdc"] == pytest.approx(0.0)
        assert metrics["wallet_expected_usdc"] == 445.5
        assert metrics["wallet_drift_usdc"] == 0.0
        assert metrics["wallet_basis_gap_usdc"] == 0.0
