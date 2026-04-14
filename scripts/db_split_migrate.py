"""Migrate monolithic weather_trading.db into 3 tier-specific databases.

Usage:
    python -m scripts.db_split_migrate --dry-run    # Show what would be migrated
    python -m scripts.db_split_migrate              # Execute migration
    python -m scripts.db_split_migrate --verify     # Verify row counts post-split

Creates:
    data/trading.db    — orders, positions, signals, calibration (~200MB)
    data/weather.db    — nwp_forecasts, station_daily, wu_daily, ensemble (~8GB)
    data/market_ts.db  — market_snapshots, bbo_history, raw_responses (~2-5GB)

The monolithic DB is retained as data/weather_trading.db for 7 days as backup.
"""

import argparse
import logging
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_tier_tables

log = logging.getLogger(__name__)

MONO_DB = config.DB_PATH
TIER_PATHS = {
    "trading": os.path.join(os.path.dirname(MONO_DB), "trading.db"),
    "weather": os.path.join(os.path.dirname(MONO_DB), "weather.db"),
    "market": os.path.join(os.path.dirname(MONO_DB), "market_ts.db"),
}


def _get_table_schema(conn: sqlite3.Connection, table: str) -> str | None:
    """Get CREATE TABLE statement for a table."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", [table]
    ).fetchone()
    return row[0] if row else None


def _get_indexes(conn: sqlite3.Connection, table: str) -> list[str]:
    """Get CREATE INDEX statements for a table."""
    rows = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
        [table],
    ).fetchall()
    return [r[0] for r in rows]


def _count_rows(conn: sqlite3.Connection, table: str) -> int:
    """Count rows in a table."""
    try:
        return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return -1  # Table doesn't exist


def migrate(dry_run: bool = False) -> dict:
    """Copy tables from monolithic DB to tier-specific DBs.

    Returns dict with per-tier results.
    """
    src = sqlite3.connect(MONO_DB)
    src.execute("PRAGMA busy_timeout=30000")

    results = {}

    for tier, tables in get_tier_tables(include_optional=True).items():
        tier_path = TIER_PATHS[tier]
        tier_results = {"tables": {}, "total_rows": 0, "path": tier_path}

        if dry_run:
            log.info("=== %s tier → %s (DRY RUN) ===", tier.upper(), tier_path)
        else:
            log.info("=== %s tier → %s ===", tier.upper(), tier_path)

        for table in tables:
            schema = _get_table_schema(src, table)
            if schema is None:
                log.debug("  %s: not in source DB — skipping", table)
                tier_results["tables"][table] = {"status": "missing", "rows": 0}
                continue

            row_count = _count_rows(src, table)
            indexes = _get_indexes(src, table)

            if dry_run:
                log.info("  %s: %s rows, %d indexes", table, f"{row_count:,}", len(indexes))
                tier_results["tables"][table] = {"status": "would_copy", "rows": row_count}
                tier_results["total_rows"] += row_count
                continue

            # Create tier DB and copy table
            dst = sqlite3.connect(tier_path)
            dst.execute("PRAGMA busy_timeout=10000")
            dst.execute("PRAGMA journal_mode=WAL")

            try:
                # Create table
                dst.execute(schema)

                # Copy data using ATTACH
                dst.execute(f'ATTACH DATABASE "{MONO_DB}" AS mono')
                t0 = time.time()
                dst.execute(f'INSERT INTO "{table}" SELECT * FROM mono."{table}"')
                dst.commit()
                elapsed = time.time() - t0

                # Verify row count
                dst_count = _count_rows(dst, table)
                if dst_count != row_count:
                    log.error(
                        "  %s: ROW COUNT MISMATCH! src=%d dst=%d — ABORTING",
                        table,
                        row_count,
                        dst_count,
                    )
                    dst.execute(f'DROP TABLE IF EXISTS "{table}"')
                    dst.commit()
                    tier_results["tables"][table] = {
                        "status": "error",
                        "rows": 0,
                        "error": f"count mismatch: {row_count} vs {dst_count}",
                    }
                    dst.execute("DETACH DATABASE mono")
                    dst.close()
                    continue

                # Create indexes
                for idx_sql in indexes:
                    try:
                        dst.execute(idx_sql)
                    except sqlite3.OperationalError:
                        pass  # Index already exists

                dst.execute("DETACH DATABASE mono")
                dst.commit()

                log.info(
                    "  %s: %s rows copied (%.1fs), %d indexes",
                    table,
                    f"{dst_count:,}",
                    elapsed,
                    len(indexes),
                )
                tier_results["tables"][table] = {
                    "status": "ok",
                    "rows": dst_count,
                    "elapsed_s": round(elapsed, 1),
                }
                tier_results["total_rows"] += dst_count

            except Exception as e:
                log.exception("  %s: FAILED — %s", table, e)
                tier_results["tables"][table] = {
                    "status": "error",
                    "rows": 0,
                    "error": str(e),
                }
                try:
                    dst.execute("DETACH DATABASE mono")
                except Exception:
                    pass
            finally:
                dst.close()

        results[tier] = tier_results

    src.close()
    return results


def verify() -> bool:
    """Verify row counts match between monolithic and tier DBs."""
    src = sqlite3.connect(MONO_DB)
    all_ok = True

    for tier, tables in get_tier_tables(include_optional=True).items():
        tier_path = TIER_PATHS[tier]
        if not os.path.exists(tier_path):
            log.warning("  %s: tier DB not found at %s", tier, tier_path)
            all_ok = False
            continue

        dst = sqlite3.connect(tier_path)

        for table in tables:
            src_count = _count_rows(src, table)
            if src_count == -1:
                continue  # Table doesn't exist in source
            dst_count = _count_rows(dst, table)

            if src_count == dst_count:
                log.info("  %s.%s: %s rows ✓", tier, table, f"{src_count:,}")
            else:
                log.error(
                    "  %s.%s: MISMATCH src=%d dst=%d",
                    tier,
                    table,
                    src_count,
                    dst_count,
                )
                all_ok = False

        dst.close()

    src.close()
    return all_ok


def main():
    parser = argparse.ArgumentParser(description="Split monolithic DB into tier DBs")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be migrated")
    parser.add_argument("--verify", action="store_true", help="Verify row counts post-split")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    if args.verify:
        ok = verify()
        sys.exit(0 if ok else 1)

    results = migrate(dry_run=args.dry_run)

    # Summary
    print("\n=== Migration Summary ===")
    total_rows = 0
    total_errors = 0
    for tier, data in results.items():
        ok = sum(1 for t in data["tables"].values() if t["status"] == "ok")
        errs = sum(1 for t in data["tables"].values() if t["status"] == "error")
        total_rows += data["total_rows"]
        total_errors += errs
        status = "✓" if errs == 0 else "✗"
        print(f"  {status} {tier}: {data['total_rows']:,} rows, {ok} tables OK, {errs} errors")
        print(f"    → {data['path']}")

    if total_errors > 0:
        print(f"\n{total_errors} ERRORS — do not switch to split DBs")
        sys.exit(1)
    elif not args.dry_run:
        print(f"\nAll {total_rows:,} rows migrated successfully.")
        print("Next: update DB_PATHS in db_router.py, restart V2")


if __name__ == "__main__":
    main()
