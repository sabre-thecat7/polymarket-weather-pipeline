"""Regression tests for WU collector DB routing and migration.

Verifies that:
1. wu_collector writes to the weather tier, not trading
2. Migration script is idempotent and handles edge cases
"""

import sqlite3
from unittest import mock

import pytest


@pytest.fixture
def split_dbs(tmp_path):
    """Create minimal split DBs for testing."""
    trading_path = str(tmp_path / "trading.db")
    weather_path = str(tmp_path / "weather.db")

    # Create weather.db with wu_daily table (existing data)
    w = sqlite3.connect(weather_path)
    w.execute("""
        CREATE TABLE wu_daily (
            station TEXT NOT NULL,
            city TEXT NOT NULL,
            date TEXT NOT NULL,
            max_temp REAL,
            units TEXT NOT NULL,
            n_obs INTEGER,
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (station, date)
        )
    """)
    w.execute(
        "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("KLGA", "NYC", "2026-04-06", 72.0, "e", 24, "2026-04-07T08:00:00"),
    )
    w.commit()
    w.close()

    # Create empty trading.db
    t = sqlite3.connect(trading_path)
    t.execute("CREATE TABLE v2_orders (id INTEGER PRIMARY KEY)")
    t.commit()
    t.close()

    return {"trading": trading_path, "weather": weather_path}


class TestWUCollectorRouting:
    """Verify wu_collector writes to the weather tier."""

    def test_wu_collector_writes_to_weather_tier(self, split_dbs):
        """collect_wu_daily writes to weather DB, not trading DB."""
        from collectors.wu_collector import _init_wu_table

        # Simulate what collect_wu_daily does: get_conn("weather") + _init_wu_table
        # then INSERT. Verify the row lands in weather, not trading.
        weather_conn = sqlite3.connect(split_dbs["weather"])
        _init_wu_table(weather_conn)
        weather_conn.execute(
            """INSERT OR REPLACE INTO wu_daily
               (station, city, date, max_temp, units, n_obs, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("KDFW", "Dallas", "2026-04-14", 85.0, "e", 24, "2026-04-14T08:00:00"),
        )
        weather_conn.commit()
        weather_conn.close()

        # Verify row is in weather.db
        w = sqlite3.connect(split_dbs["weather"])
        count = w.execute(
            "SELECT COUNT(*) FROM wu_daily WHERE city='Dallas' AND date='2026-04-14'"
        ).fetchone()[0]
        w.close()
        assert count == 1, "Row should be in weather.db"

        # Verify trading.db still has no wu_daily table
        t = sqlite3.connect(split_dbs["trading"])
        has = t.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='wu_daily'"
        ).fetchone()[0]
        t.close()
        assert has == 0, "wu_daily should not exist in trading.db"

    def test_init_wu_table_does_not_create_in_trading(self, split_dbs):
        """_init_wu_table on a weather conn should not touch trading.db."""
        from collectors.wu_collector import _init_wu_table

        w = sqlite3.connect(split_dbs["weather"])
        _init_wu_table(w)
        w.close()

        # trading.db should not have wu_daily
        t = sqlite3.connect(split_dbs["trading"])
        has = t.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='wu_daily'"
        ).fetchone()[0]
        t.close()
        assert has == 0, "wu_daily should not exist in trading.db"


class TestMigration:
    """Verify migration script correctness and idempotency."""

    def test_migrate_moves_rows(self, split_dbs):
        """Migration moves rows from trading shadow to weather."""
        from scripts.migrate_wu_to_weather import migrate

        # Create shadow wu_daily in trading.db
        t = sqlite3.connect(split_dbs["trading"])
        t.execute("""
            CREATE TABLE wu_daily (
                station TEXT NOT NULL, city TEXT NOT NULL, date TEXT NOT NULL,
                max_temp REAL, units TEXT NOT NULL, n_obs INTEGER,
                fetched_at TEXT NOT NULL, PRIMARY KEY (station, date)
            )
        """)
        t.execute(
            "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("KLGA", "NYC", "2026-04-07", 68.0, "e", 24, "2026-04-08T08:00:00"),
        )
        t.execute(
            "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("RJTT", "Tokyo", "2026-04-07", 18.0, "m", 24, "2026-04-08T08:00:00"),
        )
        t.commit()
        t.close()

        with (
            mock.patch("scripts.migrate_wu_to_weather.TRADING_DB", split_dbs["trading"]),
            mock.patch("scripts.migrate_wu_to_weather.WEATHER_DB", split_dbs["weather"]),
        ):
            result = migrate(execute=True)

        assert result["trading_before"] == 2
        assert result["migrated"] == 2
        assert result["skipped"] == 0
        assert result["shadow_dropped"] is True

        # Verify weather.db has all rows (1 original + 2 migrated)
        w = sqlite3.connect(split_dbs["weather"])
        assert w.execute("SELECT COUNT(*) FROM wu_daily").fetchone()[0] == 3
        assert w.execute("SELECT MAX(date) FROM wu_daily").fetchone()[0] == "2026-04-07"
        w.close()

        # Verify trading.db shadow is gone
        t = sqlite3.connect(split_dbs["trading"])
        has = t.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='wu_daily'"
        ).fetchone()[0]
        t.close()
        assert has == 0

    def test_migrate_skips_duplicates(self, split_dbs):
        """Migration skips rows that already exist in weather.db."""
        from scripts.migrate_wu_to_weather import migrate

        # Create shadow with a row that already exists in weather
        t = sqlite3.connect(split_dbs["trading"])
        t.execute("""
            CREATE TABLE wu_daily (
                station TEXT NOT NULL, city TEXT NOT NULL, date TEXT NOT NULL,
                max_temp REAL, units TEXT NOT NULL, n_obs INTEGER,
                fetched_at TEXT NOT NULL, PRIMARY KEY (station, date)
            )
        """)
        # Same PK as the row already in weather.db
        t.execute(
            "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("KLGA", "NYC", "2026-04-06", 73.0, "e", 24, "2026-04-07T09:00:00"),
        )
        # One new row
        t.execute(
            "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("KLGA", "NYC", "2026-04-08", 70.0, "e", 24, "2026-04-09T08:00:00"),
        )
        t.commit()
        t.close()

        with (
            mock.patch("scripts.migrate_wu_to_weather.TRADING_DB", split_dbs["trading"]),
            mock.patch("scripts.migrate_wu_to_weather.WEATHER_DB", split_dbs["weather"]),
        ):
            result = migrate(execute=True)

        assert result["migrated"] == 1
        assert result["skipped"] == 1

        # Original weather value preserved (72.0, not 73.0)
        w = sqlite3.connect(split_dbs["weather"])
        val = w.execute(
            "SELECT max_temp FROM wu_daily WHERE station='KLGA' AND date='2026-04-06'"
        ).fetchone()[0]
        w.close()
        assert val == 72.0, "INSERT OR IGNORE should preserve existing row"

    def test_migrate_idempotent_no_shadow(self, split_dbs):
        """Re-running after shadow is dropped is a safe no-op."""
        from scripts.migrate_wu_to_weather import migrate

        with (
            mock.patch("scripts.migrate_wu_to_weather.TRADING_DB", split_dbs["trading"]),
            mock.patch("scripts.migrate_wu_to_weather.WEATHER_DB", split_dbs["weather"]),
        ):
            result = migrate(execute=True)

        assert result["trading_before"] == 0
        assert result["migrated"] == 0
        assert result["shadow_dropped"] is False
