"""Trailing-TP event persistence tests."""

import sqlite3
from unittest.mock import patch

import pytest

from v2.tp_event_log import ensure_tp_event_tables, fetch_tp_events, record_tp_event


@pytest.fixture
def tp_event_db(tmp_path):
    db_path = str(tmp_path / "tp_events.db")

    def _make_conn(*_args, **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    with patch("v2.tp_event_log.get_conn", side_effect=_make_conn):
        ensure_tp_event_tables()

    return db_path, _make_conn


class TestTPEventPersistence:
    def test_record_and_fetch_tp_events_roundtrip(self, tp_event_db):
        _, make_conn = tp_event_db
        position = {
            "id": 17,
            "city": "Singapore",
            "market_date": "2026-04-21",
            "bucket": "30°C",
            "side": "YES",
            "mode": "live",
            "exit_strategy": "yes_edge_5_plus",
            "entry_price": 0.15,
        }

        with patch("v2.tp_event_log.get_conn", side_effect=make_conn):
            assert record_tp_event(
                position,
                event_type="activation",
                trigger_source="realtime",
                current_price=0.30,
                current_yes_price=0.30,
                peak_price=0.30,
                activation_multiple=2.0,
                pullback_pct=0.15,
                take_pct=0.75,
            )
            assert record_tp_event(
                position,
                event_type="peak",
                trigger_source="realtime",
                current_price=0.34,
                current_yes_price=0.34,
                peak_price=0.34,
                activation_multiple=2.0,
                pullback_pct=0.15,
                take_pct=0.75,
            )
            rows = fetch_tp_events(position_id=17)

        assert [row["event_type"] for row in rows] == ["activation", "peak"]
        assert rows[0]["activation_price"] == pytest.approx(0.30)
        assert rows[1]["peak_price"] == pytest.approx(0.34)
        assert rows[1]["trigger_source"] == "realtime"
