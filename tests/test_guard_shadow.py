"""Guard shadow persistence tests for P1c-a."""

import sqlite3
from unittest.mock import patch

import pytest

from v2.guard_shadow import (
    checkpoint_guard_shadow_counters,
    ensure_guard_shadow_tables,
    fetch_guard_shadow_events,
    load_guard_shadow_counters,
    load_guard_shadow_position_ids,
    record_guard_shadow_fire,
)


@pytest.fixture
def guard_db(tmp_path):
    db_path = str(tmp_path / "guard_shadow.db")

    def _make_conn(*args, **kwargs):
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    with patch("v2.guard_shadow.get_conn", side_effect=_make_conn):
        ensure_guard_shadow_tables()

    return db_path, _make_conn


class TestGuardShadowPersistence:
    def test_record_guard_shadow_fire_freezes_first_decision(self, guard_db):
        _, make_conn = guard_db
        guard = {
            "position_id": 123,
            "city": "Istanbul",
            "market_date": "2026-04-14",
            "bucket": "25°C",
            "entry_price": 0.74,
            "running_max": 24.7,
            "local_hour": 14,
            "p_hit": 0.63,
            "exit_ev": 0.11,
            "hold_ev": 0.07,
            "margin": 0.03,
        }

        with patch("v2.guard_shadow.get_conn", side_effect=make_conn):
            inserted = record_guard_shadow_fire(
                guard,
                yes_best_bid=0.19,
                yes_best_ask=0.21,
                mode="shadow",
            )
            duplicate = record_guard_shadow_fire(
                guard,
                yes_best_bid=0.19,
                yes_best_ask=0.21,
                mode="shadow",
            )

        assert inserted is True
        assert duplicate is False

        conn = make_conn()
        count = conn.execute("SELECT COUNT(*) FROM guard_shadow_events").fetchone()[0]
        row = conn.execute(
            "SELECT city, bucket, status, mode FROM guard_shadow_events WHERE position_id = ?",
            [123],
        ).fetchone()
        conn.close()

        assert count == 1
        assert row == ("Istanbul", "25°C", "shadow_fire", "shadow")

    def test_counters_roundtrip_and_position_ids(self, guard_db):
        _, make_conn = guard_db
        guard = {
            "position_id": 456,
            "city": "Dallas",
            "market_date": "2026-04-15",
            "bucket": "86-87",
            "entry_price": 0.71,
            "running_max": 85.4,
            "local_hour": 13,
            "p_hit": 0.58,
            "exit_ev": 0.09,
            "hold_ev": 0.04,
            "margin": 0.03,
        }

        with patch("v2.guard_shadow.get_conn", side_effect=make_conn):
            assert checkpoint_guard_shadow_counters(
                {"guard_checks": 17, "guard_fires": 3, "guard_exits": 0},
                counter_date="2026-04-14",
            )
            assert record_guard_shadow_fire(
                guard,
                yes_best_bid=0.13,
                yes_best_ask=0.15,
            )
            counters = load_guard_shadow_counters("2026-04-14")
            frozen = load_guard_shadow_position_ids()
            rows = fetch_guard_shadow_events(city="Dallas")

        assert counters == {"guard_checks": 17, "guard_fires": 3, "guard_exits": 0}
        assert frozen == {456}
        assert len(rows) == 1
        assert rows[0]["bucket"] == "86-87"
