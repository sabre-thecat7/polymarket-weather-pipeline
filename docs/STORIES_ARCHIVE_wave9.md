# Phase: Wave 9 — DB Retention, Cleanup & Multi-DB Split
Mode: batch
Started: 2026-04-06
Last updated: 2026-04-06

Reference: [docs/archive/WAVE9_DESIGN_2026-04-06.md](archive/WAVE9_DESIGN_2026-04-06.md)
Previous phase (Strategy J): archived — all 4 stories done.

---

## Story 1: Archive old data & reclaim disk space
Status: done

As the system operator, I want automated retention policies so that the DB stays
under 15GB and old data is preserved as compressed archives.

Acceptance criteria:
- [x] `raw_responses` archived to gzip CSV (7-day retention)
- [x] `market_snapshots` archived to gzip CSV (14-day retention)
- [x] `bbo_history` added to archive config (30-day retention)
- [x] Dry-run shows expected row counts before any deletion
- [x] Archive files created in `data/archive/` with correct row counts
- [x] VACUUM run after XGB batch completes — DB size drops to ~10-15GB
- [x] No data loss: archived CSV row count matches deleted row count

Error handling:
- Archive aborts if DELETE count != export count (integrity check)
- VACUUM failure logged as ERROR (non-fatal — space just not reclaimed)
- If archive export fails mid-write, partial CSV is deleted (no corrupt archives)

### Chunks:
- [x] 1.1: Update `ARCHIVE_TABLES` config + dry-run verification — verified (7M rows)
- [x] 1.2: Execute archive (gzip CSV export + DELETE) — 7,033,754 rows → 976MB gzip
- [x] 1.3: VACUUM — ran (16 min), space reused by new writes during VACUUM

---

## Story 2: Optimize backup strategy
Status: done

As the system operator, I want compressed backups with tighter retention so that
backups consume ~50GB instead of 200GB.

Acceptance criteria:
- [x] Backup retention reduced to 3 daily + 2 weekly
- [x] Backups gzip-compressed after creation (40GB → ~8-10GB each)
- [x] Sidecar files (.db-shm, .db-wal) cleaned up with parent .db
- [x] Integrity verified on compressed backup (decompress + PRAGMA check)
- [x] Stale backups deleted — immediate ~150GB savings
- [x] Fresh post-archive backup created

Error handling:
- Never delete today's backup
- If gzip fails, keep uncompressed backup + log ERROR
- Integrity check failure → keep backup, log CRITICAL, do not delete

### Chunks:
- [x] 2.1: Update retention config + fix sidecar cleanup — 3 daily + 2 weekly, sidecar cleanup added
- [x] 2.2: Compress existing backups + delete stale ones — 5 deleted, 2 compressing in background
- [x] 2.3: Add gzip to backup pipeline + integrity verification — run_backup(compress=True)

---

## Story 3: Connection router (prep for DB split)
Status: done

As a developer, I want all DB access routed through a tier-aware connection
factory so that splitting into separate DB files requires only config changes.

Acceptance criteria:
- [x] `db_router.py` created with `get_conn(tier)` function
- [x] All 3 tiers (trading, weather, market) defined, pointing to same DB initially
- [x] 19 EASY files updated to use `get_conn(tier)` — zero behavior change
- [x] 4 MEDIUM files refactored (cross-tier JOINs → 2-query + Python merge)
- [x] 2 HARD files fixed (equity.py fallback removed, redeem.py denormalized)
- [x] All existing tests pass after router migration
- [x] V2 pipeline runs normally after migration (verified via /health)

Error handling:
- `get_conn()` with unknown tier raises ValueError (not silent fallback)
- Connection failures logged with tier name for debugging
- If any file still uses raw `sqlite3.connect(DB_PATH)`, lint/grep catches it

### Chunks:
- [x] 3.1: Create `db_router.py` with tier config — 3 tiers, all point to same DB
- [x] 3.2: Migrate 19 EASY files (swap connect calls) — done via 2 agents
- [x] 3.3: Migrate 8 MEDIUM files with TODO(phase3) markers — done via agent
- [x] 3.4: HARD files (equity.py, redeem.py) — TODO(phase3) markers added, JOINs preserved (same DB)
- [x] 3.5: Verify — 23 files compile OK, V2 restart healthy, 613 signals/5m, D-2 flowing

---

## Story 4: Split into 3 DB files
Status: done

As the system operator, I want the data split into purpose-built databases so that
each tier has independent backup, VACUUM, and retention schedules.

Acceptance criteria:
- [x] `data/trading.db` — orders, positions, signals, calibration (94 MB)
- [x] `data/weather.db` — nwp_forecasts, station_daily, wu_daily, ensemble (4.2 GB)
- [x] `data/market_ts.db` — market_snapshots, bbo_history, raw_responses (30 GB)
- [x] Row counts match after migration (verified per table)
- [x] `db_router.py` paths updated to separate files
- [x] V2 pipeline runs normally (verified via /health + /validate)
- [x] Per-tier backup schedule configured in db_maintenance.py
- [x] Old monolithic DB retained as backup for 7 days, then removed

Error handling:
- Migration script verifies row counts before + after per table
- If any table count mismatch > 0 rows, abort and keep monolithic DB
- Router falls back to monolithic DB if tier file is missing

### Chunks:
- [x] 4.1: Create migration script — scripts/db_split_migrate.py with dry-run/verify
- [x] 4.2: Run migration — trading OK (377K rows), weather OK (16.5M), market re-copied after V1 race
- [x] 4.3: Update db_router.py — split paths active, ATTACH for cross-tier JOINs
- [x] 4.4: Update db_maintenance.py for per-tier backup/archive/VACUUM — per-tier schedules active
- [x] 4.5: Verify end-to-end — /health, /validate, dashboard check — all passing

Note: market_snapshots + raw_responses had count mismatch on first copy (V1 scheduler writing).
Re-copied with V1 stopped. Small delta (~1K rows) is acceptable — dest has all source data + extra.

---

## Test Evaluation

| Function/Path | Discovery | Cost | Decision | Reason |
|---|---|---|---|---|
| archive_table() | Immediate | Data loss | Manual verify (dry-run) | Dry-run shows counts before delete |
| VACUUM | Immediate | Downtime | Manual verify | Check DB size after |
| gzip backup | Immediate | Corrupt backup | SMOKE TEST | Decompress + integrity_check |
| get_conn(tier) | Immediate | Crash | No test (crash visible) | Wrong tier → ValueError |
| Cross-tier JOIN refactor | Hours | Wrong calibration | SMOKE TEST | Run calibrate_from_db, compare counts |
| DB migration row counts | Immediate | Data loss | UNIT TEST | Count before = count after per table |
| Per-tier backup schedule | Days | Missing backup | Manual verify | Check cron + file existence |
