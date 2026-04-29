# Wave 9 Design: DB Retention, Cleanup & Multi-DB Split

> **Status**: Design — iterating with user
> **Created**: 2026-04-06
> **Scope**: Reduce 240GB disk usage, establish retention, prepare for 3-DB split

---

## Problem Statement

The system runs on a single 41GB SQLite file (`data/weather_trading.db`) serving all
concerns: real-time trading, weather reference data, and high-volume market time series.
Daily full backups (7 retained) consume 202GB. Total disk: **240GB and growing 2-5GB/week**.

```
data/
├── weather_trading.db       41 GB   (single DB, everything)
├── weather_trading.db-wal    0.1 GB
└── backups/
    ├── ..._2026-03-29.db    12 GB
    ├── ..._2026-03-30.db    14 GB
    ├── ..._2026-03-31.db    16 GB
    ├── ..._2026-04-01.db    18 GB
    ├── ..._2026-04-02.db    21 GB
    ├── ..._2026-04-03.db    23 GB
    ├── ..._2026-04-04.db    26 GB
    ├── ..._2026-04-05.db    32 GB
    └── ..._2026-04-06.db    40 GB  ← each backup is a FULL copy
```

### Table Growth

| Table | Rows | Daily Growth | % of DB |
|-------|------|-------------|---------|
| market_snapshots | 25.4M | 1-4M/day | ~60% |
| nwp_forecasts | 15.2M | 1-3M/day | ~25% |
| raw_responses | 13.1M | 1-4M/day | ~10% |
| bbo_history | 2.8M | 345K/day | ~3% |
| All other tables | ~1.6M | ~20K/day | ~2% |

---

## Phase 1: Retention & Cleanup (no code architecture changes)

### Goal
Reduce DB from 41GB to ~10-15GB and backups from 202GB to ~40GB.
Zero code changes to runtime files. Uses existing `scripts/db_maintenance.py`.

### Task 1a: Update archive config

Add missing tables to `ARCHIVE_TABLES` in `scripts/db_maintenance.py`:

```python
ARCHIVE_TABLES = {
    "market_snapshots": ("fetch_ts", 14),    # was 28 → reduce to 14d
    "raw_responses": ("fetch_ts", 7),        # 7 days (debugging buffer, fully dispensable)
    "bbo_history": ("ts", 30),               # NEW — 30d retention
    "collector_log": ("ts", 90),             # unchanged
}
```

**NOT archived** (keep all):
- `nwp_forecasts` — training data, needed for model refit
- `station_daily`, `wu_daily` — reference data, small
- `v2_signals`, `v2_orders`, `v2_positions` — trading data, small
- `backtest_results`, `xgb_backtest_results` — analysis data, small

### Task 1b: Run archive (dry-run first, then execute)

1. `python -m scripts.db_maintenance --dry-run --archive` — verify row counts
2. `python -m scripts.db_maintenance --archive` — export to gzipped CSV, then delete
3. Archives go to `data/archive/` as compressed CSV (e.g., `market_snapshots_before_2026-03-23.csv.gz`)

### Task 1c: VACUUM

After archive, VACUUM to reclaim freed space. Requires:
- Stop V2 (`launchctl stop com.polymarket.v2`)
- Stop V1 scheduler (`launchctl stop com.polymarket.weather`)
- Run: `sqlite3 data/weather_trading.db "VACUUM;"`
- Restart both

**Timing**: After XGB batch job completes (overnight). ~60s for 41GB DB.

### Task 1d: Backup cleanup

Update retention in `scripts/db_maintenance.py`:

```python
DAILY_BACKUPS_KEEP = 3      # was 7 — 3 days of rollback is sufficient
WEEKLY_BACKUPS_KEEP = 2     # was 4 — 2 weekly snapshots
```

Fix sidecar cleanup (current code only deletes `.db`, misses `.db-shm`/`.db-wal`):

```python
# In _cleanup_backups(), after deleting .db:
for sidecar in [".db-shm", ".db-wal"]:
    sc_path = path.with_suffix(sidecar)
    if sc_path.exists():
        sc_path.unlink()
```

Run `python -m scripts.db_maintenance --backup` to create clean post-archive backup.

### Expected savings

| Before | After |
|--------|-------|
| DB: 41GB | DB: ~10-12GB |
| Backups: 202GB (8 × 12-40GB) | Backups: ~40GB (3 × ~12GB + 2 weekly) |
| **Total: 243GB** | **Total: ~55GB** |

---

## Phase 2: Connection Router (prep for split, no DB split yet)

### Goal
Introduce a routing layer so every DB access goes through `get_conn(tier)` instead of
`sqlite3.connect(config.DB_PATH)`. All tiers still point to the SAME file — zero behavior
change, just wiring prep.

### Task 2a: Create `db_router.py`

```python
# db_router.py
import sqlite3
import config

# All point to same file initially — split in Phase 3
DB_PATHS = {
    "trading":  config.DB_PATH,
    "weather":  config.DB_PATH,
    "market":   config.DB_PATH,
}

def get_conn(tier: str = "trading", **kwargs) -> sqlite3.Connection:
    """Get a connection to the appropriate DB tier."""
    path = DB_PATHS.get(tier, config.DB_PATH)
    conn = sqlite3.connect(path, **kwargs)
    conn.execute("PRAGMA busy_timeout=10000")
    return conn
```

### Task 2b: Update 25 runtime files

Replace `sqlite3.connect(config.DB_PATH)` with `get_conn(tier)` in all runtime files.

**Audit summary (from agent analysis):**

| Difficulty | Files | What's needed |
|------------|-------|---------------|
| EASY (19) | oms, bankroll, bbo_logger, signal_engine, dry_resolver, sync_bridge, dashboard, fills, dry_pnl, autoexec, bayesian_temp, xgboost_temp, signals, db.py, scheduler, backtester, redis_client, risk_gate, exit_monitor | Swap connect call, assign correct tier |
| MEDIUM (4) | bucket_calibrator, model_trainer, exit_monitor, risk_gate | Refactor SQL JOINs to 2-query + Python merge |
| HARD (2) | equity.py, redeem.py | Denormalize condition_id or remove DB fallback |

### Task 2c: Fix the 4 cross-tier SQL JOINs

These are the only JOINs that cross tier boundaries:

| File | JOIN | Fix |
|------|------|-----|
| `bucket_calibrator.py` | `v2_signals JOIN wu_daily` (×2) | Load wu_daily as dict, merge in Python |
| `model_trainer.py` | `v2_signals JOIN wu_daily` (×2) | Same fix — shared pattern |
| `equity.py` | `positions LEFT JOIN market_snapshots` | Remove DB fallback (Data API is primary) |
| `redeem.py` | `order_log JOIN market_snapshots` | Store condition_id on order_log at creation |

---

## Phase 3: DB Split (future — after Phase 2 is stable)

### Goal
Split single 41GB file into 3 purpose-built databases.

```
data/
├── trading.db      ~200MB   (orders, positions, signals, calibration)
├── weather.db      ~8GB     (nwp_forecasts, station_daily, wu_daily)
├── market_ts.db    ~2-5GB   (market_snapshots, bbo_history — post-archive)
└── backups/
    ├── trading/     ~600MB   (3 × 200MB)
    └── weather/     ~24GB    (3 × 8GB)
    # market_ts: archive-only backup, no daily full copy needed
```

### Task 3a: Create tier-specific DB files + migrate data

For each tier:
1. Create new DB file with schema
2. Copy rows from monolithic DB
3. Verify row counts match
4. Update `DB_PATHS` in `db_router.py`

### Task 3b: Per-tier backup strategy

| Tier | Size | Backup frequency | Retention |
|------|------|-----------------|-----------|
| trading | 200MB | Every 4 hours | 7 daily + 4 weekly |
| weather | 8GB | Daily | 3 daily + 2 weekly |
| market_ts | 2-5GB | Archive only | No full backup — gzip CSV archive |

### Task 3c: Per-tier VACUUM schedule

| Tier | VACUUM | Downtime |
|------|--------|----------|
| trading | Weekly (small, fast) | <1s |
| weather | Monthly | ~5s |
| market_ts | After archive runs | ~10s |

---

## Phase 4: Columnar Market Tier (future — optional)

Migrate `market_snapshots` + `bbo_history` to DuckDB or Parquet.
25GB → 2-3GB compressed. Analytics 10-50x faster.
Only worth doing if Phase 3 market_ts.db grows past 10GB again.

---

## Decisions (answered 2026-04-06)

1. **Phase 1 timing**: Archive NOW (safe with XGB running via WAL). VACUUM after XGB completes.
2. **raw_responses**: 7-day retention with gzip CSV archive. Data preserved, just compressed.
3. **nwp_forecasts**: Keep all forever. No archival.
4. **Phase 2**: Yes, include in this sprint.
5. **Backup compression**: Yes, gzip. ~40GB raw → ~8-10GB compressed per backup. Restore
   needs decompress step (~2-3 min) but saves 75% disk. Verify integrity after compress.
6. **Phase 3 timing**: Before go-live. All 3 phases in this sprint (starting Apr 6).

---

## Build Order

```
Phase 1 (retention)     → immediate, no code changes to runtime
  1a. Update archive config
  1b. Dry-run + execute archive
  1c. VACUUM (after XGB batch)
  1d. Backup retention + cleanup

Phase 2 (router)        → 1 day, zero behavior change
  2a. Create db_router.py
  2b. Update 19 EASY files
  2c. Fix 4 MEDIUM cross-tier JOINs
  2d. Fix 2 HARD files (equity, redeem)

Phase 3 (split)         → 1 day, after router is stable
  3a. Create tier DB files + migrate
  3b. Per-tier backup strategy
  3c. Per-tier VACUUM schedule

Phase 4 (columnar)      → future, if needed
```
