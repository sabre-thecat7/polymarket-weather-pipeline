"""Test hybrid market_snapshots compaction rule.

The irreversible-delete path: old intraday rows are archived + deleted,
but the newest row per (market_date, city, bucket_label) is preserved forever.
"""

import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def market_db(tmp_path):
    """Create a minimal market_ts.db with market_snapshots schema."""
    db_path = str(tmp_path / "market_ts.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""CREATE TABLE market_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fetch_ts TEXT NOT NULL,
        city TEXT NOT NULL,
        market_date TEXT NOT NULL,
        bucket_label TEXT NOT NULL,
        yes_price REAL,
        no_price REAL
    )""")

    # Insert test data: 3 cities, 2 dates, multiple intraday snapshots
    rows = [
        # Istanbul 2026-03-01 — old date, 4 intraday snapshots
        ("2026-03-01 08:00:00", "Istanbul", "2026-03-01", "14°C", 0.30, 0.70),
        ("2026-03-01 12:00:00", "Istanbul", "2026-03-01", "14°C", 0.35, 0.65),
        ("2026-03-01 16:00:00", "Istanbul", "2026-03-01", "14°C", 0.40, 0.60),
        ("2026-03-01 20:00:00", "Istanbul", "2026-03-01", "14°C", 0.45, 0.55),  # newest → KEEP
        # Istanbul 2026-03-01 — different bucket
        ("2026-03-01 10:00:00", "Istanbul", "2026-03-01", "15°C", 0.20, 0.80),
        ("2026-03-01 18:00:00", "Istanbul", "2026-03-01", "15°C", 0.25, 0.75),  # newest → KEEP
        # Warsaw 2026-03-01 — old date, 2 snapshots
        ("2026-03-01 09:00:00", "Warsaw", "2026-03-01", "5°C", 0.60, 0.40),
        ("2026-03-01 15:00:00", "Warsaw", "2026-03-01", "5°C", 0.55, 0.45),  # newest → KEEP
        # Istanbul 2026-04-10 — recent date (within retention), should be untouched
        ("2026-04-10 08:00:00", "Istanbul", "2026-04-10", "14°C", 0.50, 0.50),
        ("2026-04-10 12:00:00", "Istanbul", "2026-04-10", "14°C", 0.55, 0.45),
        ("2026-04-10 16:00:00", "Istanbul", "2026-04-10", "14°C", 0.60, 0.40),
    ]
    conn.executemany(
        "INSERT INTO market_snapshots (fetch_ts, city, market_date, bucket_label, yes_price, no_price) VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()
    return db_path


class TestHybridSnapshotCompaction:
    """Verify the hybrid retention rule: keep newest per key, archive old intraday."""

    def test_compact_preserves_newest_per_key(self, market_db, tmp_path):
        """Newest row per (market_date, city, bucket_label) survives compaction."""
        from unittest.mock import patch

        import scripts.db_maintenance as maint

        with patch.object(maint, "ARCHIVE_DIR", str(tmp_path / "archive")):
            conn = maint._connect_with_retry(market_db)
            result = maint._archive_compact(
                conn, market_db, "market_snapshots", "fetch_ts", "2026-04-01", dry_run=False
            )
            conn.close()

        assert (
            result["rows_archived"] == 5
        )  # 3 old Istanbul 14C + 1 old Istanbul 15C + 1 old Warsaw
        assert result["preserved"] == 3  # 1 Istanbul 14C + 1 Istanbul 15C + 1 Warsaw 5C

        # Verify preserved rows are the newest per key
        conn = sqlite3.connect(market_db)
        remaining = conn.execute(
            "SELECT fetch_ts, city, bucket_label, yes_price FROM market_snapshots ORDER BY fetch_ts"
        ).fetchall()
        conn.close()

        # 3 preserved old + 3 recent (within retention) = 6 total
        assert len(remaining) == 6

        # Check the preserved old rows are the newest per key
        old_rows = [r for r in remaining if r[0] < "2026-04-01"]
        assert len(old_rows) == 3

        old_by_key = {(r[1], r[2]): (r[0], r[3]) for r in old_rows}
        assert old_by_key[("Istanbul", "14°C")] == ("2026-03-01 20:00:00", 0.45)
        assert old_by_key[("Istanbul", "15°C")] == ("2026-03-01 18:00:00", 0.25)
        assert old_by_key[("Warsaw", "5°C")] == ("2026-03-01 15:00:00", 0.55)

    def test_compact_does_not_touch_recent_rows(self, market_db, tmp_path):
        """Rows within retention period are completely untouched."""
        from unittest.mock import patch

        import scripts.db_maintenance as maint

        conn_before = sqlite3.connect(market_db)
        recent_before = conn_before.execute(
            "SELECT * FROM market_snapshots WHERE fetch_ts >= '2026-04-01'"
        ).fetchall()
        conn_before.close()

        with patch.object(maint, "ARCHIVE_DIR", str(tmp_path / "archive")):
            conn = maint._connect_with_retry(market_db)
            maint._archive_compact(
                conn, market_db, "market_snapshots", "fetch_ts", "2026-04-01", dry_run=False
            )
            conn.close()

        conn_after = sqlite3.connect(market_db)
        recent_after = conn_after.execute(
            "SELECT * FROM market_snapshots WHERE fetch_ts >= '2026-04-01'"
        ).fetchall()
        conn_after.close()

        assert recent_before == recent_after

    def test_compact_dry_run_deletes_nothing(self, market_db, tmp_path):
        """Dry run reports counts but does not delete."""
        from unittest.mock import patch

        import scripts.db_maintenance as maint

        conn_before = sqlite3.connect(market_db)
        count_before = conn_before.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0]
        conn_before.close()

        with patch.object(maint, "ARCHIVE_DIR", str(tmp_path / "archive")):
            conn = maint._connect_with_retry(market_db)
            result = maint._archive_compact(
                conn, market_db, "market_snapshots", "fetch_ts", "2026-04-01", dry_run=True
            )
            conn.close()

        assert result["dry_run"] is True
        assert result["rows_archived"] == 5
        assert result["preserved"] == 3

        conn_after = sqlite3.connect(market_db)
        count_after = conn_after.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0]
        conn_after.close()

        assert count_after == count_before  # nothing deleted

    def test_compact_creates_archive_file(self, market_db, tmp_path):
        """Compacted rows are exported to gzip CSV before deletion."""
        from unittest.mock import patch

        import scripts.db_maintenance as maint

        archive_dir = str(tmp_path / "archive")
        with patch.object(maint, "ARCHIVE_DIR", archive_dir):
            conn = maint._connect_with_retry(market_db)
            maint._archive_compact(
                conn, market_db, "market_snapshots", "fetch_ts", "2026-04-01", dry_run=False
            )
            conn.close()

        # Archive file should exist
        archive_files = list(Path(archive_dir).glob("market_snapshots_compact_*.csv.gz"))
        assert len(archive_files) == 1

        # Verify archive contains the deleted rows
        import csv
        import gzip

        with gzip.open(archive_files[0], "rt") as f:
            reader = csv.reader(f)
            header = next(reader)
            archived_rows = list(reader)

        assert len(archived_rows) == 5
        assert "fetch_ts" in header


class TestTieredBackups:
    def _make_db(self, path: Path, table: str):
        conn = sqlite3.connect(path)
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute(f"INSERT INTO {table} (value) VALUES ('ok')")
        conn.commit()
        conn.close()

    def test_run_backup_covers_all_active_tiers(self, tmp_path):
        from unittest.mock import patch

        import scripts.db_maintenance as maint

        trading_db = tmp_path / "trading.db"
        weather_db = tmp_path / "weather.db"
        market_db = tmp_path / "market_ts.db"
        self._make_db(trading_db, "v2_orders")
        self._make_db(weather_db, "nwp_forecasts")
        self._make_db(market_db, "market_snapshots")

        backup_dir = tmp_path / "backups"
        with (
            patch.object(maint, "BACKUP_DIR", str(backup_dir)),
            patch.object(
                maint,
                "BACKUP_TARGETS",
                {
                    "trading": {"db_path": str(trading_db), "prefix": "trading"},
                    "weather": {"db_path": str(weather_db), "prefix": "weather"},
                    "market": {"db_path": str(market_db), "prefix": "market_ts"},
                },
            ),
            patch.object(
                maint,
                "BACKUP_RETENTION_FAMILIES",
                {
                    "trading": ("trading",),
                    "weather": ("weather",),
                    "market": ("market_ts",),
                },
            ),
        ):
            result = maint.run_backup(compress=False)

        assert result["status"] == "ok"
        assert set(result["targets"]) == {"trading", "weather", "market"}

        for tier, table in {
            "trading": "v2_orders",
            "weather": "nwp_forecasts",
            "market": "market_snapshots",
        }.items():
            path = Path(result["targets"][tier]["path"])
            assert path.exists()
            conn = sqlite3.connect(path)
            row = conn.execute(f"SELECT value FROM {table}").fetchone()
            conn.close()
            assert row[0] == "ok"

    def test_cleanup_backups_keeps_each_tier_family_independently(self, tmp_path):
        from unittest.mock import patch

        import scripts.db_maintenance as maint

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        for name in [
            "trading_2026-04-01.db.gz",
            "trading_2026-04-02.db.gz",
            "trading_2026-04-03.db.gz",
            "weather_2026-04-01.db.gz",
            "weather_2026-04-02.db.gz",
            "weather_2026-04-03.db.gz",
            "market_ts_2026-04-02.db.gz",
            "market_ts_2026-04-03.db.gz",
            "weather_trading_2026-04-03.db.gz",
        ]:
            (backup_dir / name).write_bytes(b"x")

        with (
            patch.object(maint, "BACKUP_DIR", str(backup_dir)),
            patch.object(maint, "DAILY_BACKUPS_KEEP", 2),
            patch.object(maint, "WEEKLY_BACKUPS_KEEP", 0),
        ):
            maint._cleanup_backups()

        remaining = sorted(path.name for path in backup_dir.iterdir())
        assert remaining == [
            "market_ts_2026-04-02.db.gz",
            "market_ts_2026-04-03.db.gz",
            "trading_2026-04-02.db.gz",
            "trading_2026-04-03.db.gz",
            "weather_2026-04-02.db.gz",
            "weather_2026-04-03.db.gz",
        ]
