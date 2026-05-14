import asyncio
import sqlite3
from unittest.mock import MagicMock, patch

import dashboard_v2_api
from dashboard_v2_api import _entry_strategy


def _run(coro):
    return asyncio.run(coro)


def test_entry_strategy_labels_d0_xgb_running_max():
    assert _entry_strategy("xgb", "d0_xgb_running_max_limit_escalation") == "d0_xgb_running_max"
    assert _entry_strategy("xgb", None) == "xgb"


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


def test_d0_xgb_metrics_endpoint_returns_empty_fallback_on_error():
    conn = MagicMock()

    with (
        patch("dashboard_v2_api._get_db", return_value=conn),
        patch("dashboard_v2_api.build_d0_xgb_report", side_effect=sqlite3.Error("boom")),
    ):
        result = _run(dashboard_v2_api.d0_xgb_running_max_metrics(mode="bad", hours=0))

    assert result["summary"]["mode"] == "live"
    assert result["summary"]["hours"] == 1
    assert result["summary"]["order_count"] == 0
    assert result["summary"]["side_counts"] == {}
    assert result["orders"] == []
    conn.close.assert_called_once()
