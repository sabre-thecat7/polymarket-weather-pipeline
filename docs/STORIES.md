# Phase: #35a DB Maintenance
Mode: story
Started: 2026-03-24
Last updated: 2026-03-24

---

## Story 1: Archival Script
Status: in-progress

As the system operator, I want old data archived to compressed files and deleted
from the main DB so that the DB stays small and queries stay fast.

Acceptance criteria:
- [ ] Archives market_snapshots older than 28 days to gzipped CSV
- [ ] Archives raw_responses older than 28 days to gzipped CSV
- [ ] Trims collector_log older than 90 days
- [ ] Verifies row count in archive matches before DELETE
- [ ] VACUUM after deletion to reclaim space
- [ ] Logs: table, rows archived, DB size before/after, duration
- [ ] CLI: `python -m scripts.db_maintenance --archive`

### Chunks:
- [ ] Chunk 1: Core archive function (export to gzip, verify, delete, vacuum)
- [ ] Chunk 2: Wire up tables + CLI interface
- [ ] Chunk 3: Smoke test on real DB

### Test evaluation:
| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---|---|---|---|---|
| Row count verify | Days | Data loss | Rarely | UNIT TEST | Silent wrong count = deleted data |
| Gzip write | Immediate | Low | Rarely | No test (log) | Crashes visibly |
| VACUUM | Immediate | Low | Rarely | No test | Manual verify |

---

## Story 2: Backup Script
Status: pending

As the system operator, I want daily verified backups so data loss is recoverable.

Acceptance criteria:
- [ ] Copies DB to data/backups/weather_trading_YYYY-MM-DD.db
- [ ] Verifies backup via PRAGMA integrity_check
- [ ] Keeps 7 daily + 4 weekly, deletes older
- [ ] CLI: `python -m scripts.db_maintenance --backup`

### Chunks:
- [ ] Chunk 1: Backup + verify + retention cleanup

---

## Story 3: Integrity Check
Status: pending

As the system operator, I want automated integrity and sanity checks.

Acceptance criteria:
- [ ] PRAGMA integrity_check
- [ ] Orphan orders/positions check
- [ ] WAL mode verification
- [ ] Exit code 1 on CRITICAL
- [ ] CLI: `python -m scripts.db_maintenance --check`

### Chunks:
- [ ] Chunk 1: Integrity + orphan + WAL checks

---

## Story 4: Launchd Schedule
Status: pending

As the system operator, I want maintenance to run daily automatically.

Acceptance criteria:
- [ ] com.polymarket.maintenance.plist (06:00 UTC daily)
- [ ] Runs: check → backup → archive (stop if check fails)
- [ ] Logs to logs/maintenance.log
- [ ] com.polymarket.dashboard.plist (bonus — auto-restart dashboard)

### Chunks:
- [ ] Chunk 1: Maintenance plist
- [ ] Chunk 2: Dashboard plist
