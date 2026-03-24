"""DB Maintenance — archive, backup, integrity checks.

Usage:
    python -m scripts.db_maintenance --archive        # Archive old data + VACUUM
    python -m scripts.db_maintenance --backup         # Verified backup + retention
    python -m scripts.db_maintenance --check          # Integrity + sanity checks
    python -m scripts.db_maintenance --all            # check → backup → archive
    python -m scripts.db_maintenance --dry-run        # Show what would be archived (no changes)
"""

import csv
import gzip
import logging
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

log = logging.getLogger(__name__)

DB_PATH = config.DB_PATH
ARCHIVE_DIR = os.path.join(os.path.dirname(DB_PATH), "archive")
BACKUP_DIR = os.path.join(os.path.dirname(DB_PATH), "backups")

# Archival config: table → (date_column, retention_days)
ARCHIVE_TABLES = {
    "market_snapshots": ("fetch_ts", 28),
    "raw_responses": ("fetch_ts", 28),
    "collector_log": ("ts", 90),
}

# Backup retention
DAILY_BACKUPS_KEEP = 7
WEEKLY_BACKUPS_KEEP = 4


# ── Archival ───────────────────────────────────────────────────


def archive_table(
    table: str,
    date_col: str,
    retention_days: int,
    dry_run: bool = False,
) -> dict:
    """Archive rows older than retention_days to gzipped CSV, then delete.

    Returns dict with: table, rows_archived, file, size_before, size_after.
    """
    cutoff = (datetime.now(ZoneInfo("UTC")) - timedelta(days=retention_days)).strftime("%Y-%m-%d")

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.row_factory = sqlite3.Row

    try:
        # Count rows to archive
        count = conn.execute(
            f'SELECT COUNT(*) FROM "{table}" WHERE date("{date_col}") < ?',
            [cutoff],
        ).fetchone()[0]

        if count == 0:
            log.info("Archive %s: 0 rows older than %s — nothing to do", table, cutoff)
            return {"table": table, "rows_archived": 0}

        if dry_run:
            log.info(
                "DRY RUN: would archive %d rows from %s (before %s)",
                count,
                table,
                cutoff,
            )
            return {"table": table, "rows_archived": count, "dry_run": True}

        # Export to gzipped CSV
        os.makedirs(ARCHIVE_DIR, exist_ok=True)
        today = datetime.now().strftime("%Y-%m-%d")
        archive_file = os.path.join(ARCHIVE_DIR, f"{table}_{today}_before_{cutoff}.csv.gz")

        log.info("Archiving %d rows from %s to %s...", count, table, archive_file)
        t0 = time.time()

        # Get column names
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]

        rows_written = 0
        with gzip.open(archive_file, "wt", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(cols)  # header

            # Stream in batches to avoid memory issues
            batch_size = 50_000
            offset = 0
            while True:
                batch = conn.execute(
                    f'SELECT * FROM "{table}" WHERE date("{date_col}") < ? '
                    f"ORDER BY rowid LIMIT ? OFFSET ?",
                    [cutoff, batch_size, offset],
                ).fetchall()
                if not batch:
                    break
                for row in batch:
                    writer.writerow(list(row))
                    rows_written += 1
                offset += batch_size

        # Verify count matches
        if rows_written != count:
            log.error(
                "ARCHIVE ABORT: wrote %d rows but expected %d for %s — NOT deleting",
                rows_written,
                count,
                table,
            )
            os.remove(archive_file)
            return {"table": table, "rows_archived": 0, "error": "count_mismatch"}

        # Delete archived rows
        conn.execute(f'DELETE FROM "{table}" WHERE date("{date_col}") < ?', [cutoff])
        conn.commit()

        duration = time.time() - t0
        archive_size = os.path.getsize(archive_file) / (1024 * 1024)

        log.info(
            "Archived %s: %d rows → %s (%.1f MB, %.1fs)",
            table,
            rows_written,
            archive_file,
            archive_size,
            duration,
        )

        return {
            "table": table,
            "rows_archived": rows_written,
            "file": archive_file,
            "archive_size_mb": round(archive_size, 1),
            "duration_s": round(duration, 1),
        }

    except Exception:
        log.exception("Failed to archive %s", table)
        return {"table": table, "rows_archived": 0, "error": "exception"}
    finally:
        conn.close()


def run_archive(dry_run: bool = False) -> list[dict]:
    """Archive all configured tables, then VACUUM."""
    size_before = os.path.getsize(DB_PATH) / (1024 * 1024)
    results = []

    for table, (date_col, retention) in ARCHIVE_TABLES.items():
        result = archive_table(table, date_col, retention, dry_run=dry_run)
        results.append(result)

    total_archived = sum(r["rows_archived"] for r in results)

    if total_archived > 0 and not dry_run:
        log.info("Running VACUUM to reclaim space...")
        t0 = time.time()
        conn = sqlite3.connect(DB_PATH)
        conn.execute("VACUUM")
        conn.close()
        duration = time.time() - t0
        log.info("VACUUM complete in %.1fs", duration)

    size_after = os.path.getsize(DB_PATH) / (1024 * 1024)
    log.info(
        "Archive complete: %d rows archived, DB %.0f MB → %.0f MB (freed %.0f MB)",
        total_archived,
        size_before,
        size_after,
        size_before - size_after,
    )

    return results


# ── Backup ────────────────────────────────────────────────────


def run_backup() -> dict:
    """Create verified backup with retention management."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    backup_path = os.path.join(BACKUP_DIR, f"weather_trading_{today}.db")

    if os.path.exists(backup_path):
        log.info("Backup already exists for today: %s", backup_path)
        return {"status": "exists", "path": backup_path}

    log.info("Creating backup: %s", backup_path)
    t0 = time.time()

    # Use SQLite backup API (safe for concurrent access)
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    duration = time.time() - t0
    size_mb = os.path.getsize(backup_path) / (1024 * 1024)

    # Verify integrity
    log.info("Verifying backup integrity...")
    verify_conn = sqlite3.connect(backup_path)
    try:
        result = verify_conn.execute("PRAGMA integrity_check").fetchone()[0]
        integrity_ok = result == "ok"
    except Exception:
        integrity_ok = False
    finally:
        verify_conn.close()

    if not integrity_ok:
        log.error("BACKUP FAILED INTEGRITY CHECK: %s", backup_path)
        os.remove(backup_path)
        return {"status": "integrity_fail", "path": backup_path}

    log.info(
        "Backup verified: %s (%.0f MB, %.1fs)",
        backup_path,
        size_mb,
        duration,
    )

    # Retention cleanup
    _cleanup_backups()

    return {
        "status": "ok",
        "path": backup_path,
        "size_mb": round(size_mb, 0),
        "duration_s": round(duration, 1),
    }


def _cleanup_backups():
    """Keep DAILY_BACKUPS_KEEP most recent + WEEKLY_BACKUPS_KEEP weekly (Sundays)."""
    backups = sorted(Path(BACKUP_DIR).glob("weather_trading_*.db"), reverse=True)

    keep = set()
    daily_kept = 0
    weekly_kept = 0

    for path in backups:
        # Extract date from filename
        try:
            date_str = path.stem.replace("weather_trading_", "")
            dt = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            continue

        is_sunday = dt.weekday() == 6

        if daily_kept < DAILY_BACKUPS_KEEP:
            keep.add(path)
            daily_kept += 1
        elif is_sunday and weekly_kept < WEEKLY_BACKUPS_KEEP:
            keep.add(path)
            weekly_kept += 1

    # Delete backups not in keep set
    deleted = 0
    for path in backups:
        if path not in keep and path.suffix == ".db":
            path.unlink()
            deleted += 1

    if deleted:
        log.info("Backup retention: deleted %d old backups, kept %d", deleted, len(keep))


# ── Integrity Check ──────────────────────────────────────────


def run_check() -> dict:
    """Run integrity and sanity checks. Returns dict with results."""
    results = {"status": "ok", "checks": []}

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")

    try:
        # 1. PRAGMA integrity_check
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        ok = integrity == "ok"
        results["checks"].append(
            {
                "name": "integrity_check",
                "status": "PASS" if ok else "CRITICAL",
                "detail": integrity,
            }
        )
        if not ok:
            results["status"] = "critical"
            log.error("INTEGRITY CHECK FAILED: %s", integrity)
        else:
            log.info("Integrity check: PASS")

        # 2. WAL mode
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        is_wal = journal == "wal"
        results["checks"].append(
            {
                "name": "wal_mode",
                "status": "PASS" if is_wal else "WARN",
                "detail": f"journal_mode={journal}",
            }
        )
        if not is_wal:
            log.warning("DB not in WAL mode (current: %s). Setting WAL...", journal)
            conn.execute("PRAGMA journal_mode=WAL")
        else:
            log.info("WAL mode: PASS")

        # 3. Orphan orders (filled but no position)
        orphan_orders = conn.execute(
            """SELECT COUNT(*) FROM v2_orders o
            WHERE o.status = 'filled' AND o.mode = 'dry'
            AND o.id NOT IN (SELECT order_id FROM v2_positions WHERE order_id IS NOT NULL)"""
        ).fetchone()[0]
        results["checks"].append(
            {
                "name": "orphan_orders",
                "status": "PASS" if orphan_orders == 0 else "WARN",
                "detail": f"{orphan_orders} orphan orders",
            }
        )
        if orphan_orders > 0:
            log.warning("Found %d orphan orders (filled but no position)", orphan_orders)
        else:
            log.info("Orphan check: PASS (0 orphans)")

        # 4. DB size
        size_mb = os.path.getsize(DB_PATH) / (1024 * 1024)
        results["checks"].append(
            {
                "name": "db_size",
                "status": "WARN" if size_mb > 5000 else "PASS",
                "detail": f"{size_mb:.0f} MB",
            }
        )
        log.info("DB size: %.0f MB", size_mb)

        # 5. Table row counts
        for table in ["market_snapshots", "nwp_forecasts", "v2_orders", "v2_positions"]:
            count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            results["checks"].append(
                {
                    "name": f"rows_{table}",
                    "status": "INFO",
                    "detail": f"{count:,}",
                }
            )

    except Exception:
        log.exception("Integrity check failed")
        results["status"] = "error"
    finally:
        conn.close()

    return results


# ── CLI ──────────────────────────────────────────────────────


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    args = sys.argv[1:]

    if "--all" in args or not args:
        print("=== DB Maintenance — Full Run ===\n")

        # 1. Check
        print("── Integrity Check ──")
        check = run_check()
        if check["status"] == "critical":
            print("\nCRITICAL: Integrity check failed. Aborting backup/archive.")
            sys.exit(1)

        # 2. Backup
        print("\n── Backup ──")
        run_backup()

        # 3. Archive
        print("\n── Archive ──")
        dry_run = "--dry-run" in args
        results = run_archive(dry_run=dry_run)

        print("\n── Summary ──")
        for r in results:
            print(f"  {r['table']}: {r['rows_archived']:,} rows archived")
        print(f"  DB: {os.path.getsize(DB_PATH) / (1024 * 1024):.0f} MB")

    elif "--check" in args:
        check = run_check()
        for c in check["checks"]:
            print(f"  [{c['status']:8s}] {c['name']}: {c['detail']}")
        sys.exit(0 if check["status"] == "ok" else 1)

    elif "--backup" in args:
        result = run_backup()
        print(f"  Status: {result['status']}")
        if result.get("path"):
            print(f"  Path: {result['path']}")

    elif "--archive" in args:
        dry_run = "--dry-run" in args
        results = run_archive(dry_run=dry_run)
        for r in results:
            print(f"  {r['table']}: {r['rows_archived']:,} rows")

    else:
        print(__doc__)


if __name__ == "__main__":
    main()
