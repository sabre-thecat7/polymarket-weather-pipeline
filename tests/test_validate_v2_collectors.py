"""Unit tests for V2 collector validation script.

Tests: row count queries, collector log parsing, freshness checks,
report generation.
"""

import sqlite3
from datetime import datetime, timezone
from unittest.mock import patch

from scripts.validate_v2_collectors import (
    check_collector_log,
    check_data_freshness,
    check_row_counts,
)


def _make_db():
    """Create an in-memory SQLite DB with the required tables."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """CREATE TABLE nwp_forecasts (
            id INTEGER PRIMARY KEY, fetch_ts TEXT, model TEXT,
            valid_date TEXT, city TEXT, high_f REAL, high_c REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE station_obs_hourly (
            id INTEGER PRIMARY KEY, station TEXT, obs_time TEXT,
            temp_f REAL, source TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE ensemble_forecasts (
            id INTEGER PRIMARY KEY, fetch_ts TEXT, model TEXT,
            valid_date TEXT, city TEXT, high_spread_f REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE market_snapshots (
            id INTEGER PRIMARY KEY, fetch_ts TEXT, city TEXT,
            market_date TEXT, bucket_label TEXT, yes_price REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE collector_log (
            id INTEGER PRIMARY KEY, ts TEXT, collector TEXT,
            status TEXT, message TEXT, rows_inserted INTEGER
        )"""
    )
    return conn


class TestRowCounts:
    def test_empty_db(self):
        conn = _make_db()
        results = check_row_counts(conn, hours=24)

        assert results["forecast"]["total"] == 0
        assert results["station"]["total"] == 0
        assert results["ensemble"]["total"] == 0
        assert results["market"]["total"] == 0

    def test_with_data(self):
        conn = _make_db()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        conn.execute(
            "INSERT INTO nwp_forecasts (fetch_ts, model, valid_date, city, high_f) "
            "VALUES (?, 'gfs', '2026-03-20', 'NYC', 72.0)",
            [now],
        )
        conn.execute(
            "INSERT INTO nwp_forecasts (fetch_ts, model, valid_date, city, high_f) "
            "VALUES (?, 'ecmwf', '2026-03-20', 'NYC', 73.0)",
            [now],
        )
        conn.commit()

        results = check_row_counts(conn, hours=24)
        assert results["forecast"]["total"] == 2


class TestDataFreshness:
    def test_empty_db(self):
        conn = _make_db()
        results = check_data_freshness(conn)

        assert results["forecast"]["latest"] is None
        assert results["station"]["latest"] is None

    def test_with_data(self):
        conn = _make_db()
        conn.execute(
            "INSERT INTO nwp_forecasts (fetch_ts, model, valid_date, city, high_f) "
            "VALUES ('2026-03-20T08:00:00Z', 'gfs', '2026-03-20', 'NYC', 72.0)"
        )
        conn.commit()

        results = check_data_freshness(conn)
        assert results["forecast"]["latest"] == "2026-03-20T08:00:00Z"


class TestCollectorLog:
    def test_with_entries(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        mock_conn = _make_db()
        mock_conn.execute(
            "INSERT INTO collector_log (ts, collector, status, message, rows_inserted) "
            "VALUES (?, 'forecast', 'ok', '25/25 cities, 75 rows, 3 skipped', 75)",
            [now],
        )
        mock_conn.execute(
            "INSERT INTO collector_log (ts, collector, status, message, rows_inserted) "
            "VALUES (?, 'station', 'ok', '25/25 cities, 50 rows, 0 skipped', 50)",
            [now],
        )
        mock_conn.commit()

        with patch("scripts.validate_v2_collectors.get_db", return_value=mock_conn):
            results = check_collector_log(hours=24)

        assert results["forecast"]["total_entries"] == 1
        assert results["forecast"]["ok"] == 1
        assert results["forecast"]["has_dedup"] is True  # "skipped" in message
        assert results["station"]["has_dedup"] is True  # "0 skipped" still contains "skipped"

    def test_empty_log(self):
        mock_conn = _make_db()

        with patch("scripts.validate_v2_collectors.get_db", return_value=mock_conn):
            results = check_collector_log(hours=24)

        assert results["forecast"]["total_entries"] == 0
        assert results["market"]["total_entries"] == 0
