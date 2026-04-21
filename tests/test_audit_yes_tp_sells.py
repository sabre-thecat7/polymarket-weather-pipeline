"""YES TP sell audit tests."""

import sqlite3
from unittest.mock import patch

from scripts.audit_yes_tp_sells import audit_yes_tp_sells
from v2.tp_event_log import ensure_tp_event_tables, record_tp_event


def _create_orders_table(conn: sqlite3.Connection):
    conn.execute(
        """CREATE TABLE v2_orders (
        id INTEGER PRIMARY KEY,
        ts TEXT NOT NULL,
        city TEXT NOT NULL,
        market_date TEXT NOT NULL,
        bucket TEXT NOT NULL,
        side TEXT NOT NULL,
        price REAL NOT NULL,
        status TEXT NOT NULL,
        mode TEXT NOT NULL,
        order_action TEXT NOT NULL,
        source_position_id INTEGER,
        exit_reason TEXT
    )"""
    )


def test_audit_yes_tp_sells_flags_only_unsupported_subthreshold_exits(tmp_path):
    db_path = str(tmp_path / "audit_yes_tp_sells.db")

    def _make_conn(*_args, **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    with patch("v2.tp_event_log.get_conn", side_effect=_make_conn):
        conn = _make_conn()
        _create_orders_table(conn)
        ensure_tp_event_tables(conn)
        conn.executemany(
            """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, status, mode,
            order_action, source_position_id, exit_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    1,
                    "2026-04-21T12:05:00+00:00",
                    "Singapore",
                    "2026-04-21",
                    "30°C",
                    "YES",
                    0.29,
                    "filled",
                    "live",
                    "SELL",
                    10,
                    "tp_trailing",
                ),
                (
                    2,
                    "2026-04-21T12:06:00+00:00",
                    "Singapore",
                    "2026-04-21",
                    "31°C",
                    "YES",
                    0.29,
                    "filled",
                    "live",
                    "SELL",
                    20,
                    "tp_trailing",
                ),
            ],
        )
        supported_position = {
            "id": 10,
            "city": "Singapore",
            "market_date": "2026-04-21",
            "bucket": "30°C",
            "side": "YES",
            "mode": "live",
            "exit_strategy": "yes_edge_5_plus",
            "entry_price": 0.15,
        }
        unsupported_position = {
            "id": 20,
            "city": "Singapore",
            "market_date": "2026-04-21",
            "bucket": "31°C",
            "side": "YES",
            "mode": "live",
            "exit_strategy": "yes_edge_5_plus",
            "entry_price": 0.15,
        }
        record_tp_event(
            supported_position,
            event_type="activation",
            trigger_source="realtime",
            current_price=0.30,
            current_yes_price=0.30,
            peak_price=0.30,
            activation_multiple=2.0,
            pullback_pct=0.15,
            take_pct=0.75,
            conn=conn,
        )
        record_tp_event(
            supported_position,
            event_type="peak",
            trigger_source="realtime",
            current_price=0.35,
            current_yes_price=0.35,
            peak_price=0.35,
            activation_multiple=2.0,
            pullback_pct=0.15,
            take_pct=0.75,
            conn=conn,
        )
        record_tp_event(
            supported_position,
            event_type="exit_order",
            trigger_source="realtime",
            current_price=0.29,
            current_yes_price=0.29,
            peak_price=0.35,
            activation_multiple=2.0,
            pullback_pct=0.15,
            take_pct=0.75,
            order_id=1,
            exit_reason="tp_trailing",
            conn=conn,
        )
        record_tp_event(
            unsupported_position,
            event_type="activation",
            trigger_source="realtime",
            current_price=0.30,
            current_yes_price=0.30,
            peak_price=0.30,
            activation_multiple=2.0,
            pullback_pct=0.15,
            take_pct=0.75,
            conn=conn,
        )
        record_tp_event(
            unsupported_position,
            event_type="exit_order",
            trigger_source="realtime",
            current_price=0.29,
            current_yes_price=0.29,
            peak_price=0.30,
            activation_multiple=2.0,
            pullback_pct=0.15,
            take_pct=0.75,
            order_id=2,
            exit_reason="tp_trailing",
            conn=conn,
        )
        conn.commit()
        conn.close()

    with patch("scripts.audit_yes_tp_sells.get_conn", side_effect=_make_conn):
        with patch("v2.tp_event_log.get_conn", side_effect=_make_conn):
            suspicious = audit_yes_tp_sells(mode="live")
            all_rows = audit_yes_tp_sells(mode="live", include_ok=True)

    assert len(suspicious) == 1
    assert suspicious[0]["order_id"] == 2
    assert suspicious[0]["audit_status"] == "sell_below_activation_without_pullback_support"
    assert [row["order_id"] for row in all_rows] == [2, 1]
    assert all_rows[1]["audit_status"] == "sell_below_activation_with_pullback_support"


def test_audit_yes_tp_sells_marks_pre_ledger_missing_exit_event_as_non_suspicious(tmp_path):
    db_path = str(tmp_path / "audit_yes_tp_sells_pre_ledger.db")

    def _make_conn(*_args, **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    with patch("v2.tp_event_log.get_conn", side_effect=_make_conn):
        conn = _make_conn()
        _create_orders_table(conn)
        ensure_tp_event_tables(conn)
        conn.executemany(
            """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, status, mode,
            order_action, source_position_id, exit_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    1,
                    "2026-04-20T11:16:14+00:00",
                    "Singapore",
                    "2026-04-20",
                    "30°C",
                    "YES",
                    0.29,
                    "filled",
                    "live",
                    "SELL",
                    10,
                    "tp_trailing",
                ),
                (
                    2,
                    "2026-04-21T06:00:00+00:00",
                    "Singapore",
                    "2026-04-21",
                    "31°C",
                    "YES",
                    0.29,
                    "filled",
                    "live",
                    "SELL",
                    20,
                    "tp_trailing",
                ),
            ],
        )
        position = {
            "id": 999,
            "city": "Toronto",
            "market_date": "2026-04-21",
            "bucket": "30°C",
            "side": "YES",
            "mode": "live",
            "exit_strategy": "yes_edge_5_plus",
            "entry_price": 0.15,
        }
        record_tp_event(
            position,
            event_type="exit_order",
            trigger_source="realtime",
            current_price=0.30,
            current_yes_price=0.30,
            peak_price=0.35,
            activation_multiple=2.0,
            pullback_pct=0.15,
            take_pct=0.75,
            order_id=999,
            exit_reason="tp_trailing",
            ts="2026-04-21T04:11:05+00:00",
            conn=conn,
        )
        conn.commit()
        conn.close()

    with patch("scripts.audit_yes_tp_sells.get_conn", side_effect=_make_conn):
        with patch("v2.tp_event_log.get_conn", side_effect=_make_conn):
            suspicious = audit_yes_tp_sells(mode="live")
            all_rows = audit_yes_tp_sells(mode="live", include_ok=True)

    assert [row["order_id"] for row in suspicious] == [2]
    assert [row["order_id"] for row in all_rows] == [2, 1]
    by_order_id = {row["order_id"]: row for row in all_rows}
    assert by_order_id[1]["audit_status"] == "missing_exit_event_pre_ledger"
    assert by_order_id[1]["suspicious"] is False
    assert by_order_id[2]["audit_status"] == "missing_exit_event"
    assert by_order_id[2]["suspicious"] is True
