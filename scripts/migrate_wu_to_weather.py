"""Migrate misplaced wu_daily rows from trading.db to weather.db.

The 3-tier DB split caused wu_collector to write wu_daily into trading.db
(via open_db -> get_conn("trading")), while model training reads from
weather.db. This script migrates the misplaced rows and drops the shadow table.

Uses direct sqlite3.connect() — no ATTACH, no db_router — to avoid
ambiguous table resolution.

Usage:
    python -m scripts.migrate_wu_to_weather              # dry run
    python -m scripts.migrate_wu_to_weather --execute     # migrate + drop
"""

import argparse
import logging
import os
import sqlite3
import sys

log = logging.getLogger(__name__)

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
TRADING_DB = os.path.join(DATA_DIR, "trading.db")
WEATHER_DB = os.path.join(DATA_DIR, "weather.db")


def migrate(*, execute: bool = False) -> dict:
    """Migrate wu_daily rows from trading.db to weather.db.

    Returns:
        {"trading_before": int, "weather_before": int,
         "migrated": int, "skipped": int,
         "trading_after": int, "weather_after": int,
         "shadow_dropped": bool}
    """
    trading = sqlite3.connect(TRADING_DB)
    weather = sqlite3.connect(WEATHER_DB)

    try:
        # Check if shadow table exists in trading.db
        has_shadow = trading.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='wu_daily'"
        ).fetchone()[0]

        if not has_shadow:
            log.info("No wu_daily table in trading.db — nothing to migrate")
            return {
                "trading_before": 0,
                "weather_before": 0,
                "migrated": 0,
                "skipped": 0,
                "trading_after": 0,
                "weather_after": 0,
                "shadow_dropped": False,
            }

        trading_count = trading.execute("SELECT COUNT(*) FROM wu_daily").fetchone()[0]
        weather_count = weather.execute("SELECT COUNT(*) FROM wu_daily").fetchone()[0]
        trading_latest = trading.execute("SELECT MAX(date) FROM wu_daily").fetchone()[0]
        weather_latest = weather.execute("SELECT MAX(date) FROM wu_daily").fetchone()[0]

        log.info(
            "Pre-migration: trading.db %d rows (latest %s), weather.db %d rows (latest %s)",
            trading_count,
            trading_latest,
            weather_count,
            weather_latest,
        )

        if not execute:
            log.info("DRY RUN — would migrate %d rows. Pass --execute to run.", trading_count)
            return {
                "trading_before": trading_count,
                "weather_before": weather_count,
                "migrated": 0,
                "skipped": 0,
                "trading_after": trading_count,
                "weather_after": weather_count,
                "shadow_dropped": False,
            }

        # Read all rows from trading.db shadow table
        rows = trading.execute(
            "SELECT station, city, date, max_temp, units, n_obs, fetched_at FROM wu_daily"
        ).fetchall()

        # Insert into weather.db — INSERT OR IGNORE to skip duplicates
        migrated = 0
        skipped = 0
        for row in rows:
            cursor = weather.execute(
                """INSERT OR IGNORE INTO wu_daily
                   (station, city, date, max_temp, units, n_obs, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                row,
            )
            if cursor.rowcount > 0:
                migrated += 1
            else:
                skipped += 1

        weather.commit()

        weather_after = weather.execute("SELECT COUNT(*) FROM wu_daily").fetchone()[0]
        weather_new_latest = weather.execute("SELECT MAX(date) FROM wu_daily").fetchone()[0]

        log.info(
            "Migrated %d rows, skipped %d duplicates. weather.db now %d rows (latest %s)",
            migrated,
            skipped,
            weather_after,
            weather_new_latest,
        )

        # Drop shadow table from trading.db
        trading.execute("DROP TABLE wu_daily")
        trading.commit()
        log.info("Dropped wu_daily shadow table from trading.db")

        # Verify it's gone
        still_exists = trading.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='wu_daily'"
        ).fetchone()[0]
        if still_exists:
            log.warning("wu_daily still exists in trading.db after DROP — unexpected")

        return {
            "trading_before": trading_count,
            "weather_before": weather_count,
            "migrated": migrated,
            "skipped": skipped,
            "trading_after": 0,
            "weather_after": weather_after,
            "shadow_dropped": True,
        }

    finally:
        trading.close()
        weather.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Migrate wu_daily from trading.db to weather.db")
    parser.add_argument(
        "--execute", action="store_true", help="Actually migrate (default: dry run)"
    )
    args = parser.parse_args()

    result = migrate(execute=args.execute)
    print(f"\nResult: {result}")

    if not args.execute:
        print("\nDry run complete. Pass --execute to migrate.")
        sys.exit(0)
