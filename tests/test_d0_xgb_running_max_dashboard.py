import asyncio
import re
import shutil
import sqlite3
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import dashboard_v2_api
from dashboard_v2_api import _entry_strategy


def _run(coro):
    return asyncio.run(coro)


class _NoCloseConn:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def close(self):
        pass


def test_entry_strategy_labels_d0_xgb_running_max():
    assert _entry_strategy("xgb", "d0_xgb_running_max_limit_escalation") == "d0_xgb_running_max"
    assert _entry_strategy("xgb", None) == "xgb"


def test_tp_dashboard_status_uses_explicit_priority_order():
    base = {
        "mode": "live",
        "tp_activation": 3.0,
        "tp_activated": 1,
        "tp_sell_order_count": 0,
        "tp_live_clob_sell_count": 0,
        "tp_live_trigger_count": 1,
    }

    assert (
        dashboard_v2_api._tp_dashboard_status(
            **base,
            tp_live_filled_sell_count=1,
            tp_live_posted_sell_count=1,
            tp_live_cancelled_sell_count=1,
            tp_live_rejected_sell_count=1,
        )
        == "SELL_FILLED"
    )
    assert (
        dashboard_v2_api._tp_dashboard_status(**base, tp_live_posted_sell_count=1) == "SELL_POSTED"
    )
    assert (
        dashboard_v2_api._tp_dashboard_status(**base, tp_live_cancelled_sell_count=1)
        == "SELL_CANCELLED"
    )
    assert (
        dashboard_v2_api._tp_dashboard_status(**base, tp_live_rejected_sell_count=1)
        == "SELL_REJECTED"
    )
    assert dashboard_v2_api._tp_dashboard_status(**base) == "TP_TRACKED"
    assert (
        dashboard_v2_api._tp_dashboard_status(
            **{
                **base,
                "mode": "dry",
                "tp_activated": 0,
                "tp_sell_order_count": 1,
                "tp_live_trigger_count": 0,
            }
        )
        == "DRY_TP_FILLED"
    )
    assert (
        dashboard_v2_api._tp_dashboard_status(
            **{**base, "tp_activation": None, "tp_activated": 0, "tp_live_trigger_count": 0}
        )
        == "NOT_CONFIGURED"
    )
    assert (
        dashboard_v2_api._tp_dashboard_status(**{**base, "mode": "dry", "tp_live_trigger_count": 0})
        == "TP_TRIGGERED"
    )
    assert (
        dashboard_v2_api._tp_dashboard_status(
            **{**base, "mode": "dry", "tp_activated": 0, "tp_live_trigger_count": 0}
        )
        == "ARMED"
    )


def test_d0_xgb_metrics_endpoint_uses_default_live_24h():
    conn = MagicMock()
    payload = {"summary": {"mode": "live", "hours": 24}, "orders": []}

    with (
        patch("dashboard_v2_api._get_db", return_value=conn) as get_db,
        patch("dashboard_v2_api.build_d0_xgb_report", return_value=payload) as build_report,
    ):
        result = _run(dashboard_v2_api.d0_xgb_running_max_metrics())

    assert result == payload
    get_db.assert_called_once()
    build_report.assert_called_once_with(conn, mode="live", hours=24)
    conn.close.assert_called_once()


def test_d0_xgb_metrics_endpoint_clamps_mode_and_hours():
    conn = MagicMock()
    payload = {"summary": {"mode": "live", "hours": 168}, "orders": []}

    with (
        patch("dashboard_v2_api._get_db", return_value=conn),
        patch("dashboard_v2_api.build_d0_xgb_report", return_value=payload) as build_report,
    ):
        result = _run(dashboard_v2_api.d0_xgb_running_max_metrics(mode="paper", hours=999))

    assert result == payload
    build_report.assert_called_once_with(conn, mode="live", hours=168)
    conn.close.assert_called_once()


def test_d0_xgb_metrics_endpoint_clamps_min_hours():
    conn = MagicMock()
    payload = {"summary": {"mode": "dry", "hours": 1}, "orders": []}

    with (
        patch("dashboard_v2_api._get_db", return_value=conn),
        patch("dashboard_v2_api.build_d0_xgb_report", return_value=payload) as build_report,
    ):
        result = _run(dashboard_v2_api.d0_xgb_running_max_metrics(mode="dry", hours=0))

    assert result == payload
    build_report.assert_called_once_with(conn, mode="dry", hours=1)
    conn.close.assert_called_once()


def test_d0_xgb_metrics_endpoint_returns_unavailable_fallback_on_error():
    conn = MagicMock()

    with (
        patch("dashboard_v2_api._get_db", return_value=conn),
        patch("dashboard_v2_api.build_d0_xgb_report", side_effect=sqlite3.Error("boom")),
    ):
        result = _run(dashboard_v2_api.d0_xgb_running_max_metrics(mode="bad", hours=0))

    assert result["summary"]["mode"] == "live"
    assert result["summary"]["hours"] == 1
    assert result["summary"]["unavailable"] is True
    assert result["summary"]["error"] == "metrics_unavailable"
    assert result["summary"]["order_count"] == 0
    assert result["summary"]["side_counts"] == {}
    assert result["summary"]["replacement_count"] == 0
    assert result["summary"]["lineage_missing_count"] == 0
    assert result["summary"]["non_exact_d0_count"] == 0
    assert result["summary"]["model_variant_counts"] == {}
    assert result["summary"]["hash_only_working_count"] == 0
    assert result["summary"]["sent_without_clob_id_count"] == 0
    assert result["summary"]["confirmed_working_count"] == 0
    assert result["summary"]["confirmed_working_source"] == "unavailable"
    assert result["summary"]["ghost_blocked_duplicate_count"] == 0
    assert result["summary"]["ghost_blocked_opposing_count"] == 0
    assert result["summary"]["ghost_rate"] == 0
    assert result["summary"]["confirmed_working_rate"] == 0
    assert result["orders"] == []
    conn.close.assert_called_once()


def test_orders_endpoint_labels_d0_xgb_and_includes_new_status():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            simulated_fill_price REAL,
            reject_reason TEXT,
            execution_algo TEXT
        )"""
    )
    conn.executemany(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, shares, edge,
            signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                "2026-05-13T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.25,
                25.0,
                100.0,
                -0.08,
                "xgb",
                "new",
                "live",
                3,
                None,
                None,
                "d0_xgb_running_max_limit_escalation",
            ),
            (
                "2026-05-13T12:01:00+00:00",
                "NYC",
                "2026-05-13",
                "72-73",
                "NO",
                0.25,
                25.0,
                100.0,
                -0.08,
                "xgb",
                "rejected",
                "live",
                3,
                None,
                "d0_xgb_budget_cap",
                "d0_xgb_running_max_limit_escalation",
            ),
            (
                "2026-05-13T12:02:00+00:00",
                "NYC",
                "2026-05-13",
                "74-75",
                "NO",
                0.25,
                25.0,
                100.0,
                -0.08,
                "xgb",
                "cancelled",
                "live",
                3,
                None,
                None,
                "d0_xgb_running_max_limit_escalation",
            ),
        ],
    )
    conn.commit()

    with patch("dashboard_v2_api._get_db", return_value=conn):
        result = _run(dashboard_v2_api.orders(mode="live"))

    assert len(result["orders"]) == 3
    statuses = {row["status"] for row in result["orders"]}
    assert {"new", "rejected", "cancelled"} <= statuses
    assert {row["entry_strategy"] for row in result["orders"]} == {"d0_xgb_running_max"}


def test_trades_endpoint_labels_d0_xgb_tradebook_rows():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            price REAL,
            simulated_fill_price REAL,
            lead_hours INTEGER,
            signal_source TEXT,
            edge REAL,
            execution_algo TEXT,
            d0_xgb_strategy_label TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            status TEXT,
            exit_price REAL,
            pnl REAL,
            resolution_source TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, price, simulated_fill_price, lead_hours, signal_source, edge,
            execution_algo, d0_xgb_strategy_label
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            1,
            "2026-05-13T12:00:00+00:00",
            0.25,
            0.25,
            3,
            "xgb",
            -0.08,
            "d0_xgb_running_max_limit_escalation",
            "d0_xgb_no_short_peak_defensive",
        ),
    )
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_activated, trail_peak,
            status, exit_price, pnl, resolution_source, mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            1,
            1,
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            0.25,
            100.0,
            25.0,
            "hold",
            None,
            0,
            None,
            "open",
            None,
            0.0,
            None,
            "live",
        ),
    )
    conn.commit()
    redis = MagicMock()
    redis.hgetall.return_value = {}

    with (
        patch("dashboard_v2_api._get_db", return_value=conn),
        patch("dashboard_v2_api._get_redis", return_value=redis),
    ):
        result = _run(dashboard_v2_api.trades(mode="live"))

    assert len(result["trades"]) == 1
    assert result["trades"][0]["entry_strategy"] == "d0_xgb_running_max"
    assert result["trades"][0]["source"] == "d0_xgb_running_max"
    assert result["trades"][0]["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"
    assert result["trades"][0]["d0_xgb_strategy_display"] == "D0 XGB NO SHORT PEAK DEFENSIVE"


def test_trades_endpoint_handles_legacy_orders_without_execution_algo():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            price REAL,
            simulated_fill_price REAL,
            lead_hours INTEGER,
            signal_source TEXT,
            edge REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            status TEXT,
            exit_price REAL,
            pnl REAL,
            resolution_source TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        "INSERT INTO v2_orders (id, ts, price, lead_hours, signal_source, edge) VALUES (?, ?, ?, ?, ?, ?)",
        (1, "2026-05-13T12:00:00+00:00", 0.25, 3, "xgb", -0.08),
    )
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_activated, trail_peak,
            status, exit_price, pnl, resolution_source, mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            1,
            1,
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            0.25,
            100,
            25,
            "hold",
            None,
            0,
            None,
            "open",
            None,
            0,
            None,
            "live",
        ),
    )
    conn.commit()
    redis = MagicMock()
    redis.hgetall.return_value = {}

    with (
        patch("dashboard_v2_api._get_db", return_value=conn),
        patch("dashboard_v2_api._get_redis", return_value=redis),
    ):
        result = _run(dashboard_v2_api.trades(mode="live"))

    assert result["trades"][0]["source"] == "xgb"


def test_trades_endpoint_separates_tp_strategy_from_sell_execution():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            price REAL,
            simulated_fill_price REAL,
            lead_hours INTEGER,
            signal_source TEXT,
            edge REAL,
            execution_algo TEXT,
            order_action TEXT,
            exit_reason TEXT,
            source_position_id INTEGER,
            status TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            status TEXT,
            exit_price REAL,
            pnl REAL,
            resolution_source TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES "
        "(1, '2099-01-01T10:00:00+00:00', 0.08, NULL, 0, 'xgb', 0.10, "
        "'d0_xgb_running_max_limit_escalation', 'BUY', NULL, NULL, 'filled', 'live')"
    )
    conn.execute(
        "INSERT INTO v2_positions VALUES "
        "(10, 1, 'Toronto', '2099-01-01', '15°C', 'YES', 0.08, 65, 5.20, "
        "'d0_xgb_yes_lotto_fixed_tp', 3.0, 1, 0.45, 'open', NULL, 0.0, NULL, 'live')"
    )
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.trades(mode="live"))

    trade = result["trades"][0]
    assert trade["exit_strategy"] == "d0_xgb_yes_lotto_fixed_tp"
    assert trade["tp_status"] == "TP_TRACKED"
    assert trade["tp_trigger_price"] == 0.24
    assert trade["tp_peak_price"] == 0.45
    assert trade["tp_sell_order_count"] == 0
    assert trade["tp_filled_sell_count"] == 0
    assert trade["tp_live_clob_sell_count"] == 0


def test_trades_endpoint_separates_rejected_posted_and_cancelled_sell_states():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            simulated_fill_price REAL,
            reject_reason TEXT,
            execution_algo TEXT,
            order_action TEXT,
            exit_reason TEXT,
            source_position_id INTEGER,
            clob_order_id TEXT,
            order_hash TEXT,
            d0_xgb_strategy_label TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            status TEXT,
            exit_price REAL,
            pnl REAL,
            resolution_source TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_tp_events (
            position_id INTEGER,
            event_type TEXT,
            mode TEXT,
            exit_reason TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash
        ) VALUES (
            1, '2099-01-01T10:00:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.08, 5.20, 65, 0.10, 'xgb', 'filled', 'live',
            0, NULL, NULL, 'd0_xgb_running_max_limit_escalation', 'BUY',
            NULL, NULL, NULL, NULL
        )"""
    )
    conn.execute(
        """INSERT INTO v2_positions VALUES (
            10, 1, 'Toronto', '2099-01-01', '15°C', 'YES', 0.08, 65, 5.20,
            'd0_xgb_yes_lotto_fixed_tp', 3.0, 1, 0.45, 'open',
            NULL, 0.0, NULL, 'live'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_tp_events VALUES (
            10, 'activation', 'live', 'tp_fixed_harvest'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash
        ) VALUES (
            2, '2099-01-01T10:02:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.21, 3.15, 15, 0.0, 'xgb', 'filled', 'dry',
            0, 0.21, NULL, 'd0_xgb_running_max_limit_escalation', 'SELL',
            'tp_fixed_harvest', 10, 'dry-clob', 'dry-hash'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash
        ) VALUES (
            3, '2099-01-01T10:03:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.21, 3.15, 15, 0.0, 'xgb', 'rejected', 'live',
            0, NULL, NULL, 'd0_xgb_running_max_limit_escalation', 'SELL',
            'tp_fixed_harvest', 10, NULL, '0xrejected'
        )"""
    )
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.trades(mode="live"))

    trade = result["trades"][0]
    assert trade["tp_status"] == "SELL_REJECTED"
    assert trade["tp_sell_order_count"] == 2
    assert trade["tp_live_sell_attempt_count"] == 1
    assert trade["tp_live_clob_sell_count"] == 0
    assert trade["tp_live_rejected_sell_count"] == 1
    assert trade["tp_live_trigger_count"] == 1

    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash
        ) VALUES (
            4, '2099-01-01T10:04:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.22, 3.30, 15, 0.0, 'xgb', 'acked', 'live',
            0, NULL, NULL, 'd0_xgb_running_max_limit_escalation', 'SELL',
            'tp_fixed_harvest', 10, '0xorder', '0xhash'
        )"""
    )
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.trades(mode="live"))

    trade = result["trades"][0]
    assert trade["tp_status"] == "SELL_POSTED"
    assert trade["tp_live_sell_attempt_count"] == 2
    assert trade["tp_live_clob_sell_count"] == 1
    assert trade["tp_live_posted_sell_count"] == 1

    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash
        ) VALUES (
            5, '2099-01-01T10:05:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.22, 3.30, 15, 0.0, 'xgb', 'cancelled', 'live',
            0, NULL, NULL, 'd0_xgb_running_max_limit_escalation', 'SELL',
            'tp_fixed_harvest', 10, '0xcancelled', NULL
        )"""
    )
    conn.execute("UPDATE v2_orders SET status = 'rejected' WHERE id = 4")
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.trades(mode="live"))

    trade = result["trades"][0]
    assert trade["tp_status"] == "SELL_CANCELLED"
    assert trade["tp_live_sell_attempt_count"] == 3
    assert trade["tp_live_clob_sell_count"] == 0
    assert trade["tp_live_cancelled_sell_count"] == 1
    assert trade["tp_live_rejected_sell_count"] == 2


def test_positions_endpoint_surfaces_triggered_tp_without_sell_order():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            price REAL,
            simulated_fill_price REAL,
            lead_hours INTEGER,
            signal_source TEXT,
            edge REAL,
            execution_algo TEXT,
            order_action TEXT,
            exit_reason TEXT,
            source_position_id INTEGER,
            status TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            pnl REAL,
            status TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES "
        "(1, '2099-01-01T10:00:00+00:00', 0.08, NULL, 0, 'xgb', 0.10, "
        "'d0_xgb_running_max_limit_escalation', 'BUY', NULL, NULL, 'filled', 'live')"
    )
    conn.execute(
        "INSERT INTO v2_positions VALUES "
        "(10, 1, 'Toronto', '2099-01-01', '15°C', 'YES', 0.08, 65, 5.20, "
        "'d0_xgb_yes_lotto_fixed_tp', 3.0, 0.15, 0.75, 1, 0.45, 0.0, 'open', 'live')"
    )
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.positions(mode="live"))

    position = result["positions"][0]
    assert position["exit_strategy"] == "d0_xgb_yes_lotto_fixed_tp"
    assert position["tp_status"] == "TP_TRACKED"
    assert position["tp_sell_order_count"] == 0
    assert position["tp_filled_sell_count"] == 0
    assert position["tp_live_clob_sell_count"] == 0


def test_positions_api_reports_tracked_rejected_and_posted_tp_sell_states():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            simulated_fill_price REAL,
            reject_reason TEXT,
            execution_algo TEXT,
            order_action TEXT,
            exit_reason TEXT,
            source_position_id INTEGER,
            clob_order_id TEXT,
            order_hash TEXT,
            d0_xgb_strategy_label TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            pnl REAL,
            status TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_tp_events (
            position_id INTEGER,
            event_type TEXT,
            mode TEXT,
            exit_reason TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash, d0_xgb_strategy_label
        ) VALUES (
            201, '2099-01-01T10:00:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.08, 5.20, 65, 0.10, 'xgb', 'filled', 'live',
            0, NULL, NULL, 'd0_xgb_running_max_limit_escalation', 'BUY',
            NULL, NULL, NULL, NULL, 'd0_xgb_yes_lotto_convex_small'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_positions VALUES (
            101, 201, 'Toronto', '2099-01-01', '15°C', 'YES', 0.08, 65,
            5.20, 'd0_xgb_yes_lotto_fixed_tp', 3.0, 0.15, 0.75, 1, 0.45,
            0.0, 'open', 'live'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_tp_events VALUES (
            101, 'exit_attempt', 'live', 'tp_fixed_harvest'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash, d0_xgb_strategy_label
        ) VALUES (
            301, '2099-01-01T10:02:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.21, 3.15, 15, 0.0, 'xgb', 'filled', 'dry',
            0, 0.21, NULL, 'd0_xgb_running_max_limit_escalation', 'SELL',
            'tp_fixed_harvest', 101, 'dry-clob', 'dry-hash', NULL
        )"""
    )
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.positions(mode="live"))

    row = result["positions"][0]
    assert row["tp_status"] == "TP_TRACKED"
    assert row["tp_sell_order_count"] == 1
    assert row["tp_live_sell_attempt_count"] == 0
    assert row["tp_live_clob_sell_count"] == 0
    assert row["tp_live_trigger_count"] == 1
    assert row["d0_xgb_strategy_label"] == "d0_xgb_yes_lotto_convex_small"
    assert row["d0_xgb_strategy_display"] == "D0 XGB YES LOTTO CONVEX SMALL"

    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash, d0_xgb_strategy_label
        ) VALUES (
            302, '2099-01-01T10:03:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.21, 3.15, 15, 0.0, 'xgb', 'rejected', 'live',
            0, NULL, NULL, 'd0_xgb_running_max_limit_escalation', 'SELL',
            'tp_fixed_harvest', 101, '0xrejected', NULL, NULL
        )"""
    )
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.positions(mode="live"))

    row = result["positions"][0]
    assert row["tp_status"] == "SELL_REJECTED"
    assert row["tp_live_sell_attempt_count"] == 1
    assert row["tp_live_clob_sell_count"] == 0
    assert row["tp_live_rejected_sell_count"] == 1

    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason,
            source_position_id, clob_order_id, order_hash, d0_xgb_strategy_label
        ) VALUES (
            303, '2099-01-01T10:04:00+00:00', 'Toronto', '2099-01-01',
            '15°C', 'YES', 0.22, 3.30, 15, 0.0, 'xgb', 'acked', 'live',
            0, NULL, NULL, 'd0_xgb_running_max_limit_escalation', 'SELL',
            'tp_fixed_harvest', 101, '0xorder', NULL, NULL
        )"""
    )
    conn.commit()

    with (
        patch("dashboard_v2_api._get_db", return_value=_NoCloseConn(conn)),
        patch("dashboard_v2_api._get_redis") as redis_factory,
    ):
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.positions(mode="live"))

    row = result["positions"][0]
    assert row["tp_status"] == "SELL_POSTED"
    assert row["tp_live_sell_attempt_count"] == 2
    assert row["tp_live_clob_sell_count"] == 1
    assert row["tp_live_posted_sell_count"] == 1


def test_orders_endpoint_exposes_exit_order_metadata():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            simulated_fill_price REAL,
            reject_reason TEXT,
            execution_algo TEXT,
            order_action TEXT,
            exit_reason TEXT,
            source_position_id INTEGER,
            d0_xgb_strategy_label TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, shares, edge,
            signal_source, status, mode, lead_hours, simulated_fill_price,
            reject_reason, execution_algo, order_action, exit_reason, source_position_id,
            d0_xgb_strategy_label
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "2099-01-01T10:00:00+00:00",
            "Toronto",
            "2099-01-01",
            "15°C",
            "YES",
            0.25,
            12.5,
            50.0,
            0.10,
            "xgb",
            "new",
            "live",
            0,
            None,
            None,
            "d0_xgb_running_max_limit_escalation",
            "SELL",
            "tp_fixed_harvest",
            10,
            "d0_xgb_yes_lotto_convex_small",
        ),
    )
    conn.commit()

    with patch("dashboard_v2_api._get_db", return_value=conn):
        result = _run(dashboard_v2_api.orders(mode="live"))

    order = result["orders"][0]
    assert order["order_action"] == "SELL"
    assert order["exit_reason"] == "tp_fixed_harvest"
    assert order["source_position_id"] == 10
    assert order["is_exit_order"] is True
    assert order["d0_xgb_strategy_label"] == "d0_xgb_yes_lotto_convex_small"
    assert order["d0_xgb_strategy_display"] == "D0 XGB YES LOTTO CONVEX SMALL"


def test_static_dashboard_knows_d0_xgb_strategy():
    html = open("static/dashboard.html").read()

    assert "d0_xgb_running_max" in html
    assert "d0_xgb_strategy_display" in html
    assert "/api/d0-xgb-running-max-metrics?hours=24" in html
    assert "d0-xgb-orders" in html
    assert "d0-xgb-filled" in html
    assert "d0-xgb-rejected" in html
    assert "d0-xgb-hash-only" in html
    assert "d0-xgb-confirmed" in html
    assert "d0-xgb-sent-no-clob" in html
    assert "d0-xgb-dup-blocks" in html
    assert "d0-xgb-opp-blocks" in html
    assert "d0-xgb-ghost-rate" in html
    assert "Hash-only" in html
    assert "Filled" in html
    assert "Rejected" in html
    assert "DB CLOB ID" in html
    assert "Sent no CLOB" in html
    assert "Dup Blocks" in html
    assert "Opp Blocks" in html
    assert "Ghost Rate" in html


def test_dashboard_distinguishes_live_tp_clob_proof_from_triggered_no_sell():
    text = Path("static/dashboard.html").read_text()

    assert "SELL POSTED" in text
    assert "TP TRACKED" in text
    assert "SELL CANCELLED" in text
    assert "SELL REJECTED" in text
    assert "DRY TP" in text


def test_static_dashboard_d0_xgb_updater_is_null_safe():
    html = open("static/dashboard.html").read()
    function_match = re.search(
        r"function updateD0XgbRunningMaxMetrics\(payload\) \{.*?\n    \}",
        html,
        re.DOTALL,
    )
    assert function_match is not None

    node = shutil.which("node")
    if node is None:
        assert "const summary = payload?.summary || {};" in html
        assert "summary.mode || currentMode" in html
        assert "summary.hours || 24" in html
        return

    script = textwrap.dedent(
        f"""
        const elements = {{}};
        global.currentMode = 'live';
        global.fmt = (value) => value.toFixed(2);
        global.pnlClass = () => 'flat';
        global.document = {{
          getElementById(id) {{
            if (!elements[id]) elements[id] = {{ textContent: '', className: '', title: '' }};
            return elements[id];
          }}
        }};

        {function_match.group(0)}

        updateD0XgbRunningMaxMetrics(null);

        if (elements['d0-xgb-meta'].textContent !== 'D0 XGB metrics unavailable') {{
          throw new Error(`d0-xgb-meta null got ${{elements['d0-xgb-meta'].textContent}}`);
        }}
        if (elements['d0-xgb-hash-only'].textContent !== 'ERR') {{
          throw new Error(`d0-xgb-hash-only null expected ERR got ${{elements['d0-xgb-hash-only'].textContent}}`);
        }}

        updateD0XgbRunningMaxMetrics({{summary: {{}}}});

        const expected = {{
          'd0-xgb-orders': 0,
          'd0-xgb-working': 0,
          'd0-xgb-filled': 0,
          'd0-xgb-rejected': 0,
          'd0-xgb-hash-only': 0,
          'd0-xgb-confirmed': 0,
          'd0-xgb-sent-no-clob': 0,
          'd0-xgb-dup-blocks': 0,
          'd0-xgb-opp-blocks': 0,
          'd0-xgb-ghost-rate': '0%',
          'd0-xgb-pf': 'n/a',
          'd0-xgb-source-age': 'n/a',
          'd0-xgb-stale': 0,
          'd0-xgb-pnl': '0.00',
          'd0-xgb-meta': 'live | 24h | ghost 0% | db-id 0%'
        }};

        for (const [id, value] of Object.entries(expected)) {{
          if (elements[id].textContent !== value) {{
            throw new Error(`${{id}} expected ${{value}} got ${{elements[id].textContent}}`);
          }}
        }}

        updateD0XgbRunningMaxMetrics({{
          summary: {{
            sent_without_clob_id_count: 7
          }}
        }});

        if (elements['d0-xgb-sent-no-clob'].textContent !== 7) {{
          throw new Error(`d0-xgb-sent-no-clob expected 7 got ${{elements['d0-xgb-sent-no-clob'].textContent}}`);
        }}

        updateD0XgbRunningMaxMetrics({{
          summary: {{
            unavailable: true
          }}
        }});

        if (elements['d0-xgb-meta'].textContent !== 'D0 XGB metrics unavailable') {{
          throw new Error(`d0-xgb-meta unavailable got ${{elements['d0-xgb-meta'].textContent}}`);
        }}
        if (elements['d0-xgb-hash-only'].textContent !== 'ERR') {{
          throw new Error(`d0-xgb-hash-only expected ERR got ${{elements['d0-xgb-hash-only'].textContent}}`);
        }}
        """
    )
    subprocess.run([node, "-e", script], check=True, text=True)
