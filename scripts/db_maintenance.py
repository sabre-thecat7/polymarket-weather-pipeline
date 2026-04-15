"""DB Maintenance — tier-aware archive, backup, integrity checks.

Targets the split-tier databases via db_router (H10 refactor).
Archive/check focus on the market tier; verified backups cover all active tiers.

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

from db_router import get_path

log = logging.getLogger(__name__)

# ── Tier-aware paths ─────────────────────────────────────────
# H10: Route to active split-tier DBs, not legacy monolith.
MARKET_DB_PATH = get_path("market")
TRADING_DB_PATH = get_path("trading")
WEATHER_DB_PATH = get_path("weather")
DATA_DIR = os.path.dirname(MARKET_DB_PATH)
ARCHIVE_DIR = os.path.join(DATA_DIR, "archive")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")

BACKUP_TARGETS: dict[str, dict[str, str]] = {
    "trading": {"db_path": TRADING_DB_PATH, "prefix": "trading"},
    "weather": {"db_path": WEATHER_DB_PATH, "prefix": "weather"},
    "market": {"db_path": MARKET_DB_PATH, "prefix": "market_ts"},
}

# Legacy weather_trading_* files were monolithic copies of what is now the market
# tier. Keep cleaning them up alongside market_ts_* until they age out.
BACKUP_RETENTION_FAMILIES: dict[str, tuple[str, ...]] = {
    "trading": ("trading",),
    "weather": ("weather",),
    "market": ("market_ts", "weather_trading"),
}

# ── Market-tier archival config ──────────────────────────────
# table → (date_column, retention_days, mode)
#   mode = "full"    → archive + delete all rows older than retention
#   mode = "compact" → archive old intraday rows, keep newest per key forever
MARKET_ARCHIVE_TABLES = {
    "raw_responses": ("fetch_ts", 3, "full"),  # 3d — write-only, never read
    "market_snapshots": ("fetch_ts", 30, "compact"),  # 30d intraday, keep latest per key
    "bbo_history": ("ts", 30, "full"),  # 30d — BBO spread analysis
    "collector_log": ("ts", 30, "full"),  # 30d — health monitoring
}

# Hybrid compaction key for market_snapshots:
# Keep newest row per (market_date, city, bucket_label) forever.
SNAPSHOT_COMPACT_KEYS = ("market_date", "city", "bucket_label")

# Backup retention — 3 daily + 2 weekly Sundays
DAILY_BACKUPS_KEEP = 3
WEEKLY_BACKUPS_KEEP = 2

# Retry config for busy DB (archive/delete contention with V2 writers)
MAX_RETRIES = 3
RETRY_BACKOFF_S = 5  # 5s, 10s, 15s


# ── Archival ───────────────────────────────────────────────────


def _connect_with_retry(db_path: str) -> sqlite3.Connection:
    """Connect to DB with busy_timeout. Used by archive/delete operations."""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=30000")  # 30s timeout
    conn.row_factory = sqlite3.Row
    return conn


def archive_table(
    db_path: str,
    table: str,
    date_col: str,
    retention_days: int,
    mode: str = "full",
    dry_run: bool = False,
) -> dict:
    """Archive rows older than retention_days to gzipped CSV, then delete.

    Modes:
        full:    Delete all rows older than cutoff.
        compact: Delete old intraday rows, but keep newest row per
                 (market_date, city, bucket_label) forever.

    Returns dict with: table, rows_archived, file, archive_size_mb, duration_s.
    """
    cutoff = (datetime.now(ZoneInfo("UTC")) - timedelta(days=retention_days)).strftime("%Y-%m-%d")

    conn = _connect_with_retry(db_path)
    try:
        if mode == "compact":
            return _archive_compact(conn, db_path, table, date_col, cutoff, dry_run)
        else:
            return _archive_full(conn, db_path, table, date_col, cutoff, dry_run)
    except Exception:
        log.exception("Failed to archive %s", table)
        return {"table": table, "rows_archived": 0, "error": "exception"}
    finally:
        conn.close()


def _archive_full(
    conn: sqlite3.Connection,
    _db_path: str,
    table: str,
    date_col: str,
    cutoff: str,
    dry_run: bool,
) -> dict:
    """Archive + delete ALL rows older than cutoff."""
    count = conn.execute(
        f'SELECT COUNT(*) FROM "{table}" WHERE date("{date_col}") < ?',
        [cutoff],
    ).fetchone()[0]

    if count == 0:
        log.info("Archive %s: 0 rows older than %s — nothing to do", table, cutoff)
        return {"table": table, "rows_archived": 0}

    if dry_run:
        log.info("DRY RUN: would archive %d rows from %s (before %s)", count, table, cutoff)
        return {"table": table, "rows_archived": count, "dry_run": True}

    rows_written = _export_to_csv(conn, table, date_col, cutoff, count)
    if rows_written is None:
        return {"table": table, "rows_archived": 0, "error": "export_failed"}

    # Delete with retry
    if not _delete_with_retry(conn, table, date_col, cutoff):
        return {"table": table, "rows_archived": 0, "error": "delete_failed"}

    return {"table": table, "rows_archived": rows_written}


def _archive_compact(
    conn: sqlite3.Connection,
    _db_path: str,
    table: str,
    date_col: str,
    cutoff: str,
    dry_run: bool,
) -> dict:
    """Hybrid compaction: archive old intraday rows, keep newest per key forever.

    For market_snapshots: keeps the most recent row per (market_date, city, bucket_label)
    even for dates older than cutoff. Only deletes the intraday duplicates.
    """
    keys = ", ".join(SNAPSHOT_COMPACT_KEYS)

    # Count rows that WOULD be deleted: old rows that are NOT the newest per key
    count = conn.execute(
        f"""SELECT COUNT(*) FROM "{table}" t
        WHERE date(t."{date_col}") < ?
        AND t.rowid NOT IN (
            SELECT rowid FROM (
                SELECT rowid, ROW_NUMBER() OVER (
                    PARTITION BY {keys} ORDER BY "{date_col}" DESC
                ) as rn
                FROM "{table}"
            ) WHERE rn = 1
        )""",
        [cutoff],
    ).fetchone()[0]

    # Count rows that will be preserved (newest per key, older than cutoff)
    preserved = conn.execute(
        f"""SELECT COUNT(*) FROM (
            SELECT rowid, ROW_NUMBER() OVER (
                PARTITION BY {keys} ORDER BY "{date_col}" DESC
            ) as rn, date("{date_col}") as d
            FROM "{table}"
        ) WHERE rn = 1 AND d < ?""",
        [cutoff],
    ).fetchone()[0]

    if count == 0:
        log.info(
            "Compact %s: 0 intraday rows older than %s — nothing to do (%d latest-per-key preserved)",
            table,
            cutoff,
            preserved,
        )
        return {"table": table, "rows_archived": 0, "preserved": preserved}

    if dry_run:
        log.info(
            "DRY RUN: would compact %d intraday rows from %s (before %s), preserving %d latest-per-key rows",
            count,
            table,
            cutoff,
            preserved,
        )
        return {
            "table": table,
            "rows_archived": count,
            "preserved": preserved,
            "dry_run": True,
        }

    # Export the rows we're about to delete
    rows_written = _export_compact_rows(conn, table, date_col, cutoff, keys, count)
    if rows_written is None:
        return {"table": table, "rows_archived": 0, "error": "export_failed"}

    # Delete only non-newest rows older than cutoff
    delete_sql = f"""DELETE FROM "{table}"
        WHERE date("{date_col}") < ?
        AND rowid NOT IN (
            SELECT rowid FROM (
                SELECT rowid, ROW_NUMBER() OVER (
                    PARTITION BY {keys} ORDER BY "{date_col}" DESC
                ) as rn
                FROM "{table}"
            ) WHERE rn = 1
        )"""

    if not _delete_with_retry(conn, table, date_col, cutoff, custom_sql=delete_sql):
        return {"table": table, "rows_archived": 0, "error": "delete_failed"}

    log.info(
        "Compacted %s: %d intraday rows archived, %d latest-per-key preserved",
        table,
        rows_written,
        preserved,
    )
    return {"table": table, "rows_archived": rows_written, "preserved": preserved}


def _export_to_csv(
    conn: sqlite3.Connection,
    table: str,
    date_col: str,
    cutoff: str,
    expected_count: int,
) -> int | None:
    """Export rows to gzipped CSV. Returns rows written, or None on failure."""
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    archive_file = os.path.join(ARCHIVE_DIR, f"{table}_{today}_before_{cutoff}.csv.gz")

    log.info("Archiving %d rows from %s to %s...", expected_count, table, archive_file)
    t0 = time.time()

    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]

    rows_written = 0
    with gzip.open(archive_file, "wt", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(cols)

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

    if rows_written != expected_count:
        log.error(
            "ARCHIVE ABORT: wrote %d rows but expected %d for %s — NOT deleting",
            rows_written,
            expected_count,
            table,
        )
        os.remove(archive_file)
        return None

    duration = time.time() - t0
    archive_size = os.path.getsize(archive_file) / (1024 * 1024)
    log.info(
        "Exported %s: %d rows → %s (%.1f MB, %.1fs)",
        table,
        rows_written,
        archive_file,
        archive_size,
        duration,
    )
    return rows_written


def _export_compact_rows(
    conn: sqlite3.Connection,
    table: str,
    date_col: str,
    cutoff: str,
    keys: str,
    expected_count: int,
) -> int | None:
    """Export only the non-newest rows (to be deleted) to gzipped CSV."""
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    archive_file = os.path.join(ARCHIVE_DIR, f"{table}_compact_{today}_before_{cutoff}.csv.gz")

    log.info("Archiving %d compact rows from %s to %s...", expected_count, table, archive_file)
    t0 = time.time()

    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]

    # Select rows that will be deleted (old AND not the newest per key)
    select_sql = f"""SELECT t.* FROM "{table}" t
        WHERE date(t."{date_col}") < ?
        AND t.rowid NOT IN (
            SELECT rowid FROM (
                SELECT rowid, ROW_NUMBER() OVER (
                    PARTITION BY {keys} ORDER BY "{date_col}" DESC
                ) as rn
                FROM "{table}"
            ) WHERE rn = 1
        )
        ORDER BY t.rowid"""

    rows_written = 0
    with gzip.open(archive_file, "wt", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(cols)
        for row in conn.execute(select_sql, [cutoff]):
            writer.writerow(list(row))
            rows_written += 1

    if rows_written != expected_count:
        log.error(
            "COMPACT ARCHIVE ABORT: wrote %d rows but expected %d for %s — NOT deleting",
            rows_written,
            expected_count,
            table,
        )
        os.remove(archive_file)
        return None

    duration = time.time() - t0
    archive_size = os.path.getsize(archive_file) / (1024 * 1024)
    log.info(
        "Exported compact %s: %d rows → %s (%.1f MB, %.1fs)",
        table,
        rows_written,
        archive_file,
        archive_size,
        duration,
    )
    return rows_written


def _delete_with_retry(
    conn: sqlite3.Connection,
    table: str,
    date_col: str,
    cutoff: str,
    custom_sql: str | None = None,
) -> bool:
    """Delete archived rows with retry on busy DB."""
    sql = custom_sql or f'DELETE FROM "{table}" WHERE date("{date_col}") < ?'

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            conn.execute(sql, [cutoff])
            conn.commit()
            return True
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() and attempt < MAX_RETRIES:
                wait = RETRY_BACKOFF_S * attempt
                log.warning(
                    "DB locked during %s delete (attempt %d/%d) — retrying in %ds",
                    table,
                    attempt,
                    MAX_RETRIES,
                    wait,
                )
                time.sleep(wait)
            else:
                log.error("Failed to delete from %s after %d attempts: %s", table, attempt, e)
                return False
    return False


def run_archive(dry_run: bool = False) -> list[dict]:
    """Archive all market-tier tables, then VACUUM."""
    size_before = os.path.getsize(MARKET_DB_PATH) / (1024 * 1024)
    results = []

    for table, (date_col, retention, mode) in MARKET_ARCHIVE_TABLES.items():
        result = archive_table(
            MARKET_DB_PATH, table, date_col, retention, mode=mode, dry_run=dry_run
        )
        results.append(result)

    total_archived = sum(r["rows_archived"] for r in results)

    if total_archived > 0 and not dry_run:
        log.info("Running VACUUM on market_ts.db to reclaim space...")
        try:
            t0 = time.time()
            conn = sqlite3.connect(MARKET_DB_PATH)
            conn.execute("VACUUM")
            conn.close()
            log.info("VACUUM complete in %.1fs", time.time() - t0)
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower():
                log.warning("VACUUM skipped — DB locked (non-fatal, will retry next run)")
            else:
                log.warning("VACUUM failed: %s (non-fatal)", e)

    size_after = os.path.getsize(MARKET_DB_PATH) / (1024 * 1024)
    log.info(
        "Market archive complete: %d rows archived, DB %.0f MB → %.0f MB (freed %.0f MB)",
        total_archived,
        size_before,
        size_after,
        size_before - size_after,
    )

    return results


# ── Backup ────────────────────────────────────────────────────


def _backup_target(db_path: str, prefix: str, compress: bool = True) -> dict:
    """Create verified backup of one DB tier with optional gzip compression.

    Args:
        compress: If True, gzip the backup after creation + verification.
    """
    import shutil

    os.makedirs(BACKUP_DIR, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    backup_path = os.path.join(BACKUP_DIR, f"{prefix}_{today}.db")
    gz_path = backup_path + ".gz"

    # Check if backup already exists
    if os.path.exists(gz_path):
        log.info("Compressed backup already exists for today: %s", gz_path)
        return {"status": "exists", "path": gz_path}
    if os.path.exists(backup_path):
        log.info("Backup already exists for today: %s", backup_path)
        return {"status": "exists", "path": backup_path}

    log.info("Creating backup: %s (source: %s)", backup_path, db_path)
    t0 = time.time()

    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    duration_backup = time.time() - t0
    size_mb = os.path.getsize(backup_path) / (1024 * 1024)

    # Verify integrity
    log.info("Verifying backup integrity...")
    verify_conn = sqlite3.connect(backup_path)
    try:
        result = verify_conn.execute("PRAGMA integrity_check").fetchone()[0]
        integrity_ok = result == "ok"
    except sqlite3.DatabaseError:
        integrity_ok = False
    finally:
        verify_conn.close()

    if not integrity_ok:
        log.error("BACKUP FAILED INTEGRITY CHECK: %s", backup_path)
        os.remove(backup_path)
        return {"status": "integrity_fail", "path": backup_path}

    log.info("Backup verified: %s (%.0f MB, %.1fs)", backup_path, size_mb, duration_backup)

    # Gzip compression
    final_path = backup_path
    if compress:
        log.info("Compressing backup to %s ...", gz_path)
        t1 = time.time()
        try:
            with open(backup_path, "rb") as f_in:
                with gzip.open(gz_path, "wb", compresslevel=6) as f_out:
                    shutil.copyfileobj(f_in, f_out, length=16 * 1024 * 1024)
            gz_size_mb = os.path.getsize(gz_path) / (1024 * 1024)
            ratio = gz_size_mb / size_mb * 100 if size_mb > 0 else 0
            log.info(
                "Compressed: %.0f MB → %.0f MB (%.0f%%, %.1fs)",
                size_mb,
                gz_size_mb,
                ratio,
                time.time() - t1,
            )
            os.remove(backup_path)
            for ext in [".db-shm", ".db-wal"]:
                sc = backup_path.replace(".db", ext)
                if os.path.exists(sc):
                    os.remove(sc)
            final_path = gz_path
            size_mb = gz_size_mb
        except OSError:
            log.exception("Gzip compression failed — keeping uncompressed backup")
            if os.path.exists(gz_path):
                os.remove(gz_path)
            final_path = backup_path

    return {
        "status": "ok",
        "path": final_path,
        "size_mb": round(size_mb, 0),
        "duration_s": round(time.time() - t0, 1),
        "compressed": compress and final_path.endswith(".gz"),
    }


def run_backup(compress: bool = True) -> dict:
    """Create verified backups of all active DB tiers with optional gzip compression."""
    results = {}
    overall_status = "ok"

    for tier, target in BACKUP_TARGETS.items():
        result = _backup_target(target["db_path"], target["prefix"], compress=compress)
        results[tier] = result
        if result["status"] not in {"ok", "exists"}:
            overall_status = "error"

    # Retention cleanup runs once after all tier copies are handled.
    _cleanup_backups()
    return {"status": overall_status, "targets": results}


def _cleanup_backups():
    """Keep DAILY_BACKUPS_KEEP most recent + WEEKLY_BACKUPS_KEEP weekly per tier family."""
    total_deleted = 0
    total_kept = 0

    for family, prefixes in BACKUP_RETENTION_FAMILIES.items():
        deleted, kept = _cleanup_backup_family(family, prefixes)
        total_deleted += deleted
        total_kept += kept

    if total_deleted:
        log.info("Backup retention: deleted %d old backups, kept %d", total_deleted, total_kept)


def _cleanup_backup_family(family: str, prefixes: tuple[str, ...]) -> tuple[int, int]:
    all_backups = []

    for prefix_rank, prefix in enumerate(reversed(prefixes), start=1):
        for pattern in (f"{prefix}_*.db", f"{prefix}_*.db.gz"):
            for path in sorted(Path(BACKUP_DIR).glob(pattern), reverse=True):
                try:
                    name = path.name
                    if not name.startswith(f"{prefix}_"):
                        continue
                    date_str = (
                        name.replace(f"{prefix}_", "").replace(".db.gz", "").replace(".db", "")
                    )
                    dt = datetime.strptime(date_str, "%Y-%m-%d")
                    is_gz = name.endswith(".gz")
                    all_backups.append((path, dt, prefix_rank, is_gz))
                except ValueError:
                    continue

    all_backups.sort(key=lambda item: (item[1], item[2], item[3]), reverse=True)

    seen_dates = set()
    unique_backups = []
    for path, dt, prefix_rank, is_gz in all_backups:
        date_key = dt.date()
        if date_key in seen_dates:
            _delete_backup_files(path)
            continue
        seen_dates.add(date_key)
        unique_backups.append((path, dt, prefix_rank, is_gz))

    keep = set()
    daily_kept = 0
    weekly_kept = 0

    for path, dt, _, _ in unique_backups:
        is_sunday = dt.weekday() == 6
        if daily_kept < DAILY_BACKUPS_KEEP:
            keep.add(path)
            daily_kept += 1
        elif is_sunday and weekly_kept < WEEKLY_BACKUPS_KEEP:
            keep.add(path)
            weekly_kept += 1

    deleted = 0
    for path, _, _, _ in unique_backups:
        if path not in keep:
            _delete_backup_files(path)
            deleted += 1

    if deleted:
        log.info(
            "Backup retention (%s): deleted %d old backups, kept %d", family, deleted, len(keep)
        )
    return deleted, len(keep)


def _delete_backup_files(path: Path):
    """Delete a backup file and its sidecars (.db-shm, .db-wal)."""
    path.unlink(missing_ok=True)
    for ext in [".db-shm", ".db-wal"]:
        sidecar = path.with_name(path.name.replace(".db.gz", ext).replace(".db", ext))
        if sidecar.exists():
            sidecar.unlink()


# ── Integrity Check ──────────────────────────────────────────


def run_check() -> dict:
    """Run integrity and sanity checks on market_ts.db."""
    results = {"status": "ok", "checks": []}

    conn = sqlite3.connect(MARKET_DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")

    try:
        # 1. PRAGMA integrity_check
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        ok = integrity == "ok"
        results["checks"].append(
            {"name": "integrity_check", "status": "PASS" if ok else "CRITICAL", "detail": integrity}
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

        # 3. DB size
        size_mb = os.path.getsize(MARKET_DB_PATH) / (1024 * 1024)
        results["checks"].append(
            {
                "name": "db_size",
                "status": "WARN" if size_mb > 20000 else "PASS",
                "detail": f"{size_mb:.0f} MB",
            }
        )
        log.info("market_ts.db size: %.0f MB", size_mb)

        # 4. Table row counts + date ranges
        for table, (date_col, _, _) in MARKET_ARCHIVE_TABLES.items():
            count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            oldest = conn.execute(f'SELECT MIN("{date_col}") FROM "{table}"').fetchone()[0]
            newest = conn.execute(f'SELECT MAX("{date_col}") FROM "{table}"').fetchone()[0]
            results["checks"].append(
                {
                    "name": f"rows_{table}",
                    "status": "INFO",
                    "detail": f"{count:,} rows ({oldest[:10] if oldest else '?'} → {newest[:10] if newest else '?'})",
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

    log.info("DB maintenance targeting market archive/check: %s", MARKET_DB_PATH)
    log.info(
        "DB maintenance backup targets: trading=%s weather=%s market=%s",
        TRADING_DB_PATH,
        WEATHER_DB_PATH,
        MARKET_DB_PATH,
    )

    dry_run = "--dry-run" in args

    if "--all" in args or not args:
        print("=== DB Maintenance — Tiered Run ===\n")

        # 1. Check (read-only — safe in dry-run)
        print("── Integrity Check ──")
        check = run_check()
        if check["status"] == "critical":
            print("\nCRITICAL: Integrity check failed. Aborting backup/archive.")
            sys.exit(1)

        # 2. Backup (skip in dry-run — creates files + runs retention cleanup)
        if dry_run:
            print("\n── Backup ── (skipped in dry-run)")
        else:
            print("\n── Backup ──")
            backup_results = run_backup()
            for tier, result in backup_results["targets"].items():
                print(f"  {tier}: {result['status']} → {result.get('path', '-')}")

        # 3. Archive
        print("\n── Archive ──")
        results = run_archive(dry_run=dry_run)

        print("\n── Summary ──")
        for r in results:
            preserved = r.get("preserved", "")
            extra = f" (preserved {preserved} latest-per-key)" if preserved else ""
            print(f"  {r['table']}: {r['rows_archived']:,} rows archived{extra}")
        print(f"  market_ts.db: {os.path.getsize(MARKET_DB_PATH) / (1024 * 1024):.0f} MB")

    elif "--check" in args:
        check = run_check()
        for c in check["checks"]:
            print(f"  [{c['status']:8s}] {c['name']}: {c['detail']}")
        sys.exit(0 if check["status"] == "ok" else 1)

    elif "--backup" in args:
        result = run_backup()
        print(f"  Status: {result['status']}")
        for tier, target_result in result["targets"].items():
            print(f"  {tier}: {target_result['status']}")
            if target_result.get("path"):
                print(f"    Path: {target_result['path']}")

    elif "--archive" in args:
        results = run_archive(dry_run=dry_run)
        for r in results:
            preserved = r.get("preserved", "")
            extra = f" (preserved {preserved})" if preserved else ""
            print(f"  {r['table']}: {r['rows_archived']:,} rows{extra}")

    else:
        print(__doc__)


if __name__ == "__main__":
    main()
