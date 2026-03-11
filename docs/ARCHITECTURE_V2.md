# Polymarket Temperature Prediction System — Architecture V2

> **Status**: Design phase. No code changes yet.
> **Branch**: `architecture_upgrade_v2`
> **Last updated**: 2026-03-10

---

## Table of Contents

1. [Architecture Patterns](#1-architecture-patterns)
2. [Design Principles](#2-design-principles)
3. [Current Architecture (V1)](#3-current-architecture-v1)
4. [Migration Strategy](#4-migration-strategy)
5. [System Architecture Overview (V2)](#5-system-architecture-overview-v2)
6. [Layer 1: Data Ingestion](#6-layer-1-data-ingestion)
7. [Layer 2: Data Storage](#7-layer-2-data-storage)
8. [Layer 3: Model Serving](#8-layer-3-model-serving)
9. [Layer 4: Signal Engine](#9-layer-4-signal-engine)
10. [Layer 5: Execution Layer](#10-layer-5-execution-layer)
11. [Layer 6: Risk & Position Management](#11-layer-6-risk--position-management)
12. [Layer 7: Observability](#12-layer-7-observability)
13. [NWP Model Inventory](#13-nwp-model-inventory)
14. [Data Lifecycle & Cleanup](#14-data-lifecycle--cleanup)
15. [Open Questions](#15-open-questions)

---

## 1. Architecture Patterns

Three named patterns combine to form this system:

### Event-Driven Architecture (EDA)

The overall system pattern. Components don't call each other directly. Instead:
- **Producers** emit events: "new forecast for NYC", "price changed on token 0xabc"
- **Consumers** subscribe and react: signal engine wakes up, recomputes edge
- **Event bus** (Redis Streams) decouples producers from consumers

This replaces V1's batch loop (`sleep 30 min → run everything → sleep`) with immediate reactions.

### CQRS (Command Query Responsibility Segregation)

The storage pattern. Writes and reads use different stores optimized for different jobs:

```
WRITE PATH (Command):
  Collector gets data → writes to SQLite (durable, on disk)
                      → sets in Redis (cache, in memory)
                      → publishes event to Redis Stream

READ PATH (Query) — hot:
  Signal engine needs latest price → reads from Redis (<1ms)
  Risk gate needs position count   → reads from Redis (<1ms)

READ PATH (Query) — cold:
  Backtester needs 3 months of forecasts → reads from SQLite (5-10ms, fine)
  Dashboard needs historical chart        → reads from SQLite
```

The write path always goes to SQLite first. Redis is populated as a side-effect.
If Redis dies, nothing is lost. It's rebuilt from SQLite on restart.

### Write-Through Cache

The specific Redis pattern. Every data write follows this exact order:

```
1. INSERT INTO sqlite_table (...)    ← durable, source of truth
2. HSET redis:key field value        ← cache, overwritten on each update
3. XADD stream:channel * data ...    ← event notification
```

Redis only holds the **latest value** per key. Not history. One price per token.
One observation per city. One set of coefficients per model.

```
REDIS (thin snapshot of "right now"):      SQLITE (complete history):

  obs:NYC → {max: 67.2, ts: 14:30}          67°F at 14:30
                                              65°F at 13:30
                                              64°F at 12:30
                                              62°F at 11:30
                                              ... every reading ever

  prices:0xabc → {yes: 0.72, ts: 14:31}     0.72 at 14:31
                                              0.70 at 14:28
                                              0.68 at 14:25
                                              ... every 3-min snapshot

  model:NYC:coefs → {beta_gfs: 0.39, ...}   Full calibration_state row
                                              with fit history
```

If Redis crashes: restart, load latest values from SQLite (1-2 seconds). No data loss.
If SQLite crashes: real problem, but same problem we have today. WAL mode is durable.

---

## 2. Design Principles

- **Event-driven, not batch**: React to data as it arrives. No fixed 30-minute sleep cycles.
- **Separate hot path from cold path**: Model fitting is background work. Trading is real-time.
- **Zero data loss during migration**: V1 collectors and dry-run continue firing throughout migration. No downtime.
- **Incremental migration**: Each layer can be upgraded independently. No big bang cutover.
- **Same Bayesian model**: The mathematical model (OLS regression + Bayesian conjugate update + ensemble spread scaling + rolling bias correction) does not change. Only how/when it runs changes.

---

## 3. Current Architecture (V1)

### Pattern: Batch Polling Loop

V1 is a single-process batch system. `scheduler.py` runs APScheduler with fixed intervals:

```
┌──────────────────────────────────────────────────────────────────────┐
│  scheduler.py (single process, APScheduler, blocking)               │
│                                                                      │
│  Every 60 min ──→ forecast_collector ──→ SQLite (nwp_forecasts)     │
│  Every 6 hr   ──→ ensemble_collector ──→ SQLite (ensemble_forecasts)│
│  Every 15 min ──→ station_collector  ──→ SQLite (station_obs_hourly)│
│  Every 3 min  ──→ market_collector   ──→ SQLite (market_snapshots)  │
│  Every 30 min ──→ autoexec           ──→ SQLite (order_log)         │
│  Every 5 min  ──→ d0_fast (live tracker) ──→ SQLite (order_log)    │
│  Cron 8-12 ET ──→ hrrr_morning       ──→ SQLite (order_log)        │
│                                                                      │
│  All collectors are synchronous (httpx sync client).                │
│  All writes go to a single SQLite DB (WAL mode).                    │
│  All reads come from the same SQLite DB.                            │
│                                                                      │
│  Model fitting happens inside the autoexec loop (blocking).          │
│  Signal generation reads market_snapshots from SQLite.               │
│  Order execution creates a new ClobClient per cycle.                 │
└──────────────────────────────────────────────────────────────────────┘
```

### V1 Data Flow: Signal → Order

```
autoexec loop fires (every 30 min)
  │
  ├─→ FillTracker: poll CLOB REST for fills ──→ update positions table
  ├─→ RiskMonitor: read positions from SQLite ──→ check TP/SL
  ├─→ For each city:
  │     ├─→ BayesianTempModel.fit()          ← 5-10 sec, queries SQLite
  │     ├─→ model.predict_from_db()          ← queries nwp_forecasts
  │     ├─→ load_market_buckets()            ← queries market_snapshots
  │     ├─→ generate_signals()               ← compute edge, Kelly sizing
  │     └─→ execute_signal()                 ← create ClobClient, place order
  │
  └─→ Total cycle time: 50-90 seconds for 6 cities
      Then sleeps until next 30-min trigger.
```

### V1 Latency Budget

| Step | Time | Bottleneck |
|------|------|-----------|
| Data arrival → DB | 3-60 min | Fixed poll interval |
| DB → signal generation | 0-30 min | Waiting for next autoexec cycle |
| Model fit (per city) | 5-10 sec | OLS regression + SQLite queries |
| Signal → order placed | 3-4 sec | CLOB REST API |
| **Total: data event → order** | **3-60+ min** | **Dominated by poll intervals + cycle wait** |

### V1 Database: Current Size (as of 2026-03-10)

| Table | Rows | Notes |
|-------|------|-------|
| `nwp_forecasts` | 61,063 | Since Dec 2025. ~600/day growing. |
| `station_daily` | 440,382 | **427k are ERA5** (65 years of climatology). Only ~13k are real obs. |
| `market_snapshots` | 127,935 | Since Mar 6. **~25k/day** and accelerating. Biggest grower. |
| `station_obs_hourly` | 15,168 | ~700/day. Manageable. |
| `raw_responses` | 4,187 | **22 MB of JSON**. Debug-only. |
| `ensemble_forecasts` | 1,696 | Slow growth (4x/day × cities). |
| `backtest_results` | 6,200 | Written on manual backtest runs. |
| `order_log` | 503 | Dry-run orders. Slow growth. |
| `collector_log` | 817 | Audit trail. |
| `calibration_state` | 6 | 1 row per fitted city. Overwritten. |
| `model_calibration` | 48 | Small. |
| **Total DB size** | | **191 MB** (mostly ERA5 + raw_responses) |

### V1 Strengths (Keep These)

- Bayesian model math is sound (OLS + conjugate update + ensemble spread + bias correction)
- 226 tests with snapshot regression tests
- Multi-city support (18 cities, per-city model lists)
- Risk management (TP/SL, trailing, position limits, daily loss cap)
- Dry-run validation framework

### V1 Weaknesses (Fix These)

- **Batch loop**: 30-min cycle means we can miss time-sensitive D-0 opportunities
- **Sync HTTP**: Collectors run sequentially (18 cities × 11 models = 198 serial API calls)
- **Model fitting in hot path**: 5-10 sec per city blocks everything
- **No order book awareness**: Place limit orders blind, hope they fill
- **No websocket**: 3-min price polling means we're always behind the market
- **Monolithic process**: Everything in one `scheduler.py` — can't scale or isolate failures

---

## 4. Migration Strategy

### The Core Constraint

The V1 system is live. It runs `scheduler.py` 24/7:
- Collectors feed SQLite every 3-60 minutes
- Dry-run orders accumulate in `order_log` for validation
- Model state persists in `calibration_state` table
- ~8-30 training samples per city, growing daily — **every day of data matters**

**We cannot stop collecting. We cannot lose training data. We cannot break dry-run tracking.**

### Migration Phases

```
Phase 0: CURRENT STATE (V1 running, collecting data)
  │
  │  V1 scheduler.py continues running unchanged.
  │  All collectors, dry-run, autoexec keep firing.
  │
  ▼
Phase 1: PARALLEL INFRASTRUCTURE
  │
  │  Stand up V2 components alongside V1.
  │  V2 reads from the SAME SQLite DB that V1 writes to.
  │  V2 does NOT write orders or positions yet.
  │
  │  What gets built:
  │  ├── Redis instance (hot state cache)
  │  ├── Async event loop (new process, separate from scheduler.py)
  │  ├── Websocket price feed → writes to Redis only
  │  ├── Model server (loads fitted state from calibration_state, serves predictions)
  │  └── Signal engine (computes signals, logs to separate table, does NOT execute)
  │
  │  Validation:
  │  ├── Compare V2 signals vs V1 dry-run orders (should match)
  │  ├── Measure V2 signal latency (target: <5s from data event to signal)
  │  └── Verify Redis state matches SQLite state
  │
  ▼
Phase 2: DATA LAYER MIGRATION
  │
  │  V1 collectors KEEP RUNNING. They still write to SQLite.
  │  V2 adds a sync bridge: SQLite → Redis (hot) + DuckDB (cold).
  │  New async collectors run IN ADDITION to V1 collectors (dual-write).
  │
  │  What gets built:
  │  ├── Async forecast collector (parallel fetches, writes SQLite + Redis)
  │  ├── Async station collector (same)
  │  ├── Async market collector (same)
  │  ├── SQLite → DuckDB historical migration script
  │  └── Collector health comparison (V1 vs V2 row counts must match)
  │
  │  Validation:
  │  ├── V2 async collectors produce identical rows to V1 sync collectors
  │  ├── DuckDB contains complete historical data from SQLite
  │  └── 48 hours of dual-write with zero discrepancies
  │
  │  Cutover: Disable V1 collectors. V2 async collectors become primary.
  │  SQLite continues as write target (backward compat).
  │
  ▼
Phase 3: EXECUTION LAYER
  │
  │  V2 signal engine starts placing dry-run orders alongside V1.
  │  Compare V2 order decisions vs V1 order decisions.
  │
  │  What gets built:
  │  ├── Pre-trade risk gate (in-memory, from Redis state)
  │  ├── Order management system (order lifecycle tracking)
  │  ├── Execution algorithms (aggressive taker, passive limit, iceberg)
  │  ├── Local order book mirror (from websocket)
  │  └── CLOB gateway (persistent connection, REST for orders, WS for data)
  │
  │  Validation:
  │  ├── V2 dry-run orders match V1 dry-run orders within 1 signal
  │  ├── V2 reacts faster (measure: signal timestamp vs V1 signal timestamp)
  │  └── 1 week of parallel dry-run with V2 execution layer
  │
  │  Cutover: V1 autoexec disabled. V2 becomes the execution path.
  │  V1 scheduler.py reduced to collectors-only (if still needed).
  │
  ▼
Phase 4: FULL V2
  │
  │  V1 scheduler.py shut down entirely.
  │  V2 async event loop is the single process.
  │  SQLite remains the canonical durable store (no migration needed).
  │  Redis is the hot-state cache for the trading path.
  │
  │  What gets built:
  │  ├── Grafana + Prometheus monitoring
  │  ├── Docker Compose for deployment
  │  └── Alerting (Slack/email on signal, error, position event)
  │
  ▼
Phase 5: LIVE TRADING
  │
  │  Flip AUTOEXEC_MODE=live on V2.
  │  V2 places real orders via CLOB.
```

### What Happens to Each V1 Component

| V1 Component | During Migration | Final State |
|---|---|---|
| `scheduler.py` | Runs unchanged through Phase 1-2. Collectors-only in Phase 3. | Shut down in Phase 4. |
| `collectors/forecast_collector.py` | Runs in V1 through Phase 2. V2 async version runs in parallel. | Replaced by V2 async collector. |
| `collectors/station_collector.py` | Same as above. | Replaced. |
| `collectors/market_collector.py` | Same as above. Websocket supplements (not replaces) REST polling in Phase 1. | REST polling kept as fallback. Websocket is primary. |
| `collectors/ensemble_collector.py` | Same as above. | Replaced by V2 async collector. |
| `collectors/db.py` | SQLite remains the durable store throughout. Redis added as hot-state cache. | SQLite stays as canonical store. Redis is cache layer. |
| `models/bayesian_temp.py` | Model math unchanged. `fit()` moves to background trainer. `predict()` served from memory. | Same model, split into trainer + server. |
| `models/signals.py` | V1 signal generation runs through Phase 2. V2 signal engine runs in parallel. | Replaced by V2 signal engine. |
| `models/live_tracker.py` | Runs in V1 through Phase 2. V2 event-driven tracker replaces it. | Replaced. Core logic preserved. |
| `trading/executor.py` | V1 executes through Phase 2. V2 execution layer in Phase 3 (dry-run only). | Replaced by V2 OMS + execution algos. |
| `trading/autoexec.py` | Runs unchanged through Phase 2. Disabled in Phase 3. | Replaced by V2 event loop. |
| `trading/positions.py` | V1 PositionManager reads/writes SQLite. V2 reads same tables. | Replaced by V2 real-time position manager (Redis-backed). |
| `trading/risk.py` | V1 RiskLimits/RiskMonitor run through Phase 2. | Replaced by V2 pre-trade gate + real-time risk. |
| `trading/fills.py` | V1 fill tracking runs through Phase 2. | Replaced by V2 OMS (websocket fill notifications). |
| `trading/hrrr_morning.py` | Runs in V1 through Phase 2. Logic absorbed into V2 signal engine. | Absorbed. Separate strategy becomes a signal source. |
| `scripts/backtester.py` | Untouched. Reads from SQLite. | Same. SQLite is fast enough for analytics at our scale. |
| `scripts/calibrate.py` | Untouched. | Same. |
| `dashboard.py` | Untouched. Reads from SQLite. | Live widgets read from Redis. Historical charts read SQLite. |
| `tests/` | All 226 tests continue passing throughout migration. | Extended with V2 integration tests. |
| SQLite DB | Primary durable store throughout. | **Stays as canonical store.** Never demoted. |
| `order_log` table | V1 writes dry-run orders. V2 writes to separate `order_log_v2` during parallel phase. | Merged after validation. |
| `calibration_state` table | V1 writes fitted model state. V2 model server reads it. | Coefficients cached in Redis for fast reads. SQLite is source of truth. |
| `backtest_results` table | Read-only by dashboard. | Stays in SQLite. |

### Data Continuity Guarantee

```
                    V1 collectors                    V2 async collectors
                    ─────────────                    ──────────────────
Phase 0-1:          ████████████████                 (not running)
Phase 2 (dual):     ████████████████                 ████████████████
Phase 2 (cutover):  (disabled)                       ████████████████
Phase 3+:           (disabled)                       ████████████████

                    ──────────────────────────────────────────────────
SQLite writes:      ████████████████████████████████████████████████████
                    (never interrupted)

Training data:      Continuous. No gaps. No lost samples.
Dry-run orders:     V1 orders preserved. V2 orders in parallel table.
Model state:        calibration_state table read by both V1 and V2.
```

### Rollback Plan

At any phase, we can kill the V2 process and V1 continues as-is.
- Phase 1: V2 is read-only. Nothing to roll back.
- Phase 2: Disable V2 collectors, re-enable V1 collectors. Data in SQLite is canonical.
- Phase 3: Disable V2 execution, re-enable V1 autoexec. Positions/orders in SQLite are canonical.
- Phase 4+: Full rollback = restart `scheduler.py`. SQLite has all data.

---

## 5. System Architecture Overview (V2)

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────────┐ │
│  │                    LAYER 1: DATA INGESTION                              │ │
│  │                                                                         │ │
│  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────────┐ │ │
│  │  │ NWP      │ │ Station  │ │ Ensemble │ │ Market   │ │ CLOB         │ │ │
│  │  │ Ingestor │ │ Ingestor │ │ Ingestor │ │ Poller   │ │ Websocket    │ │ │
│  │  │ (async)  │ │ (async)  │ │ (async)  │ │ (async)  │ │ (persistent) │ │ │
│  │  │          │ │          │ │          │ │          │ │              │ │ │
│  │  │ 14-17    │ │ IEM+NWS  │ │ GFS 31   │ │ Gamma    │ │ Price feed   │ │ │
│  │  │ models   │ │ +OpenMet │ │ ECMWF 51 │ │ REST API │ │ Book updates │ │ │
│  │  │ /city    │ │ /15 min  │ │ ICON 40  │ │ /3 min   │ │ Fill events  │ │ │
│  │  │ /60 min  │ │          │ │ /6 hr    │ │          │ │ (real-time)  │ │ │
│  │  └────┬─────┘ └────┬─────┘ └────┬─────┘ └────┬─────┘ └──────┬───────┘ │ │
│  │       │            │            │            │               │         │ │
│  └───────┼────────────┼────────────┼────────────┼───────────────┼─────────┘ │
│          │            │            │            │               │           │
│          ▼            ▼            ▼            ▼               ▼           │
│  ┌─────────────────────────────────────────────────────────────────────────┐ │
│  │                    EVENT BUS (Redis Streams)                            │ │
│  │                                                                         │ │
│  │  Channels:                                                              │ │
│  │    forecast:{city}        → new NWP forecast arrived                    │ │
│  │    station:{city}         → new temperature observation                 │ │
│  │    ensemble:{city}        → new spread data                             │ │
│  │    market:{city}:{date}   → bucket price updated (REST poll)            │ │
│  │    book:{token_id}        → order book delta (websocket)                │ │
│  │    fill:{order_id}        → our order filled (websocket)                │ │
│  │    model:{city}           → model refitted (background)                 │ │
│  │                                                                         │ │
│  └───────┬────────────┬────────────┬──────────────────────────────┬────────┘ │
│          │            │            │                              │          │
│          ▼            ▼            ▼                              ▼          │
│  ┌─────────────────────────────────────────────────────────────────────────┐ │
│  │                    LAYER 2: DATA STORAGE                                │ │
│  │                                                                         │ │
│  │  ┌───────────────────────────┐    ┌─────────────────────────────────┐   │ │
│  │  │  Redis (hot-state cache)  │    │  SQLite (canonical durable      │   │ │
│  │  │                           │    │          store — unchanged)      │   │ │
│  │  │  prices:{token_id}        │    │                                 │   │ │
│  │  │  obs:{city}               │    │  nwp_forecasts                  │   │ │
│  │  │  model:{city}:coefs       │    │  ensemble_forecasts             │   │ │
│  │  │  book:{token_id}          │    │  station_obs_hourly             │   │ │
│  │  │  positions:open           │    │  station_daily                  │   │ │
│  │  │  risk:state               │    │  market_snapshots               │   │ │
│  │  │  signals:active           │    │  order_log                      │   │ │
│  │  │                           │    │  positions / exits              │   │ │
│  │  │  TTL: prices 60s          │    │  calibration_state              │   │ │
│  │  │  TTL: obs 15min           │    │  backtest_results               │   │ │
│  │  │  TTL: model none          │    │                                 │   │ │
│  │  │                           │    │  All collectors write here.     │   │ │
│  │  │  Fed by: write-through    │    │  Backtester, dashboard,         │   │ │
│  │  │  from collectors.         │    │  calibration read from here.    │   │ │
│  │  │  Read by: signal engine,  │    │                                 │   │ │
│  │  │  risk gate, position mgr. │    │  WAL mode. ~50k rows total.    │   │ │
│  │  └───────────────────────────┘    │  Handles our load easily.      │   │ │
│  │                                   └─────────────────────────────────┘   │ │
│  │                                                                         │ │
│  │  Why NOT DuckDB/Postgres:                                               │ │
│  │  - SQLite WAL handles our concurrency (1 writer at a time, short ops)  │ │
│  │  - ~50k rows total — SQLite does analytical queries in milliseconds    │ │
│  │  - No concurrent writer contention (collectors don't overlap)          │ │
│  │  - DuckDB adds migration complexity for zero practical gain            │ │
│  │                                                                         │ │
│  │  Why Redis:                                                             │ │
│  │  - Hot-path reads need <1ms (SQLite disk I/O is 1-10ms)               │ │
│  │  - Websocket price updates arrive 10-100x/sec — Redis handles this    │ │
│  │  - In-memory state for the signal engine and risk gate                 │ │
│  │  - NOT a replacement for SQLite. A cache in front of it.              │ │
│  │                                                                         │ │
│  └───────┬────────────────────────────────────────────────────────┬────────┘ │
│          │                                                        │          │
│          ▼                                                        │          │
│  ┌─────────────────────────────────┐                              │          │
│  │    LAYER 3: MODEL SERVING       │                              │          │
│  │                                 │                              │          │
│  │  ┌───────────────────────────┐  │                              │          │
│  │  │   Background Trainer      │  │   Reads historical data ─────┘          │
│  │  │                           │  │   from SQLite/DuckDB.                   │
│  │  │   Runs every 6-12 hours   │  │                                        │
│  │  │   or on "model:{city}"    │  │                                        │
│  │  │   event (new actuals).    │  │                                        │
│  │  │                           │  │                                        │
│  │  │   For each city:          │  │                                        │
│  │  │     fit() → save_state()  │  │                                        │
│  │  │     → publish coefficients│  │                                        │
│  │  │       to Redis            │  │                                        │
│  │  └───────────────────────────┘  │                                        │
│  │                                 │                                        │
│  │  ┌───────────────────────────┐  │                                        │
│  │  │   Model Server (in-mem)   │  │                                        │
│  │  │                           │  │                                        │
│  │  │   Holds fitted state for  │  │                                        │
│  │  │   all 18 cities in RAM.   │  │                                        │
│  │  │                           │  │                                        │
│  │  │   predict() = pure math:  │  │                                        │
│  │  │   matrix multiply + CDF.  │  │                                        │
│  │  │   <10ms per call.         │  │                                        │
│  │  │                           │  │                                        │
│  │  │   No DB queries.          │  │                                        │
│  │  │   No I/O.                 │  │                                        │
│  │  └───────────────────────────┘  │                                        │
│  │                                 │                                        │
│  │  Model math is UNCHANGED:       │                                        │
│  │  - OLS: y = α + Σ(β_m·f_m + γ_m·f_m·L)                                 │
│  │  - σ = σ_base(lead) × (1 + δ × spread/mean_spread)                      │
│  │  - Bayesian: posterior = prior × likelihood                              │
│  │  - Per-lead models when extra regional models available                  │
│  │  - Stage 3 rolling bias correction (30-day window)                       │
│  │                                 │                                        │
│  └────────────┬────────────────────┘                                        │
│               │                                                              │
│               ▼                                                              │
│  ┌─────────────────────────────────────────────────────────────────────────┐ │
│  │                    LAYER 4: SIGNAL ENGINE                               │ │
│  │                                                                         │ │
│  │  Subscribes to events:                                                  │ │
│  │    station:{city}  → check confirmed buckets (live tracker logic)       │ │
│  │    forecast:{city} → recompute model prediction with new forecast       │ │
│  │    market:{city}   → recompute edge (our_prob vs new market price)      │ │
│  │    book:{token_id} → update fill probability estimate                   │ │
│  │    model:{city}    → reload coefficients, recompute all signals         │ │
│  │                                                                         │ │
│  │  Signal sources (same 3 strategies as V1):                              │ │
│  │    1. Bayesian model signals (D-0, D-1, D-2) — all 18 cities           │ │
│  │    2. HRRR morning play (D-0, 8am-1pm ET) — US cities                  │ │
│  │    3. Live tracker (D-0 confirmed outcomes) — cities with station obs   │ │
│  │                                                                         │ │
│  │  Sizing (unchanged):                                                    │ │
│  │    Half-Kelly, capped ±0.50                                             │ │
│  │    Lotto (<10¢): 3% bankroll                                            │ │
│  │    Core (10-50¢): 8% bankroll                                           │ │
│  │    Expensive (>50¢): 6% bankroll                                        │ │
│  │    MAX_SIGNALS_PER_CITY_DATE: 5                                         │ │
│  │    MAX_PORTFOLIO_EXPOSURE: 40%                                          │ │
│  │                                                                         │ │
│  │  Output: Signal objects pushed to execution layer                       │ │
│  │                                                                         │ │
│  └────────────┬────────────────────────────────────────────────────────────┘ │
│               │                                                              │
│               ▼                                                              │
│  ┌═════════════════════════════════════════════════════════════════════════┐  │
│  ║                    LAYER 5: EXECUTION LAYER                            ║  │
│  ║                                                                        ║  │
│  ║  ┌────────────────┐                                                    ║  │
│  ║  │ Pre-Trade       │  In-memory checks (<1ms):                         ║  │
│  ║  │ Risk Gate       │  - Position limit (≤8)                            ║  │
│  ║  │                 │  - Duplicate check                                ║  │
│  ║  │                 │  - Daily loss cap (-$10)                          ║  │
│  ║  │                 │  - SL cooldown (3 consecutive → 1hr)             ║  │
│  ║  │                 │  - Exposure limit (40%)                           ║  │
│  ║  │                 │  - Stale data check (price age <30s)             ║  │
│  ║  └───────┬─────────┘                                                   ║  │
│  ║          │ (pass)                                                      ║  │
│  ║          ▼                                                             ║  │
│  ║  ┌────────────────┐     ┌────────────────┐                             ║  │
│  ║  │ Order          │     │ Execution      │                             ║  │
│  ║  │ Management     │────▶│ Algorithms     │                             ║  │
│  ║  │ System (OMS)   │     │                │                             ║  │
│  ║  │                │     │ Routes by signal type:                       ║  │
│  ║  │ Tracks:        │     │ - Live tracker → AggressiveTaker            ║  │
│  ║  │ NEW → SENT     │     │ - Large edge   → LimitWithEscalation        ║  │
│  ║  │ → PARTIAL      │     │ - Small edge   → PassiveLimit               ║  │
│  ║  │ → FILLED       │     │ - Large size   → IcebergOrder               ║  │
│  ║  │ → CANCELLED    │     └───────┬────────┘                             ║  │
│  ║  └────────────────┘             │                                      ║  │
│  ║                                 ▼                                      ║  │
│  ║  ┌────────────────┐     ┌────────────────┐                             ║  │
│  ║  │ Local Order    │     │ CLOB Gateway   │                             ║  │
│  ║  │ Book Mirror    │     │                │                             ║  │
│  ║  │                │     │ REST: orders   │                             ║  │
│  ║  │ L2 book per    │     │ WS: prices,    │                             ║  │
│  ║  │ active token.  │     │     fills,     │                             ║  │
│  ║  │ Fed by WS.     │     │     book       │                             ║  │
│  ║  │                │     │                │                             ║  │
│  ║  │ Provides:      │     │ Persistent     │                             ║  │
│  ║  │ - best bid/ask │     │ connection.    │                             ║  │
│  ║  │ - spread       │     │ Auto-reconnect.│                             ║  │
│  ║  │ - depth        │     │                │                             ║  │
│  ║  │ - impact price │     │                │                             ║  │
│  ║  └────────────────┘     └────────────────┘                             ║  │
│  ║                                                                        ║  │
│  ╚════════════════════════════════════════════════════════════════════════╝  │
│               │                                                              │
│               ▼                                                              │
│  ┌─────────────────────────────────────────────────────────────────────────┐ │
│  │                    LAYER 6: RISK & POSITION MANAGEMENT                  │ │
│  │                                                                         │ │
│  │  Real-time position tracking (in-memory, backed by Redis + SQLite):     │ │
│  │                                                                         │ │
│  │  On fill event:                                                         │ │
│  │    → Create/update position with TP/SL levels                           │ │
│  │    → Sync to Redis (fast) + SQLite (durable)                            │ │
│  │                                                                         │ │
│  │  On price update (from websocket):                                      │ │
│  │    → Mark-to-market all positions on that token                         │ │
│  │    → Check TP: price ≥ tp_price → partial exit (sell 75%)              │ │
│  │    → Check trailing: new high → ratchet TP up, trail SL                │ │
│  │    → Check SL: price ≤ sl_price → full exit                            │ │
│  │    → Update unrealized P&L                                              │ │
│  │                                                                         │ │
│  │  TP/SL parameters (unchanged from V1):                                  │ │
│  │    TP trigger: 60% of edge captured                                     │ │
│  │    TP action: sell 75%, keep 25% runners                                │ │
│  │    SL trigger: 50% of entry cost                                        │ │
│  │    Trailing: 5¢ lotto, 10¢ core, 8¢ expensive                          │ │
│  │    Breakeven SL: activated at +5¢ profit                                │ │
│  │                                                                         │ │
│  │  Post-trade risk (portfolio level):                                     │ │
│  │    Daily loss cap: -$10 realized → stop trading                         │ │
│  │    Max positions: 8 concurrent                                          │ │
│  │    SL cooldown: 3 consecutive → 1 hour pause                           │ │
│  │    Portfolio exposure: 40% max deployed                                 │ │
│  │                                                                         │ │
│  └─────────────────────────────────────────────────────────────────────────┘ │
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────────┐ │
│  │                    LAYER 7: OBSERVABILITY                               │ │
│  │                                                                         │ │
│  │  Structured logging (structlog) with trace IDs:                         │ │
│  │    signal_id → order_id → fill_id → position_id                        │ │
│  │                                                                         │ │
│  │  Metrics (Prometheus):                                                  │ │
│  │    - signal_latency_seconds (histogram)                                 │ │
│  │    - order_fill_latency_seconds (histogram)                             │ │
│  │    - active_positions (gauge)                                           │ │
│  │    - daily_pnl (gauge)                                                  │ │
│  │    - collector_rows_inserted (counter)                                  │ │
│  │    - websocket_reconnects (counter)                                     │ │
│  │    - model_refit_duration_seconds (histogram)                           │ │
│  │                                                                         │ │
│  │  Dashboards:                                                            │ │
│  │    - Streamlit (existing, migrated to read from Redis + DuckDB)         │ │
│  │    - Grafana (new, for latency/health/alerting)                         │ │
│  │                                                                         │ │
│  │  Alerts:                                                                │ │
│  │    - Collector failed (no new rows in 2× expected interval)             │ │
│  │    - Websocket disconnected > 30 seconds                                │ │
│  │    - Signal generated but not executed within 5 seconds                 │ │
│  │    - Daily loss cap approaching (-$8)                                   │ │
│  │    - Model refit failed for any city                                    │ │
│  │                                                                         │ │
│  └─────────────────────────────────────────────────────────────────────────┘ │
│                                                                              │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 6. Layer 1: Data Ingestion

> TODO: Flesh out in next iteration. Key topics:
> - Async collector design (aiohttp vs httpx async)
> - Per-model fetch scheduling (rapid-refresh models more frequent)
> - Websocket connection lifecycle (connect, subscribe, heartbeat, reconnect)
> - Event publishing protocol (Redis Streams vs Pub/Sub)
> - Error handling and retry policy
> - Dual-write to SQLite + Redis during migration

---

## 7. Layer 2: Data Storage

> TODO: Flesh out in next iteration. Key topics:
> - Redis schema design (key naming, hash structures, TTLs, persistence config)
> - Write-through pattern: collector writes to SQLite first, then publishes to Redis
> - Which reads hit Redis (hot path: signal engine, risk gate, position mgr)
> - Which reads hit SQLite (cold path: backtester, dashboard historical, calibration)
> - Redis persistence (RDB snapshots + AOF) for crash recovery
> - SQLite backup strategy (daily copy, or rely on WAL durability)

---

## 8. Layer 3: Model Serving

> TODO: Flesh out in next iteration. Key topics:
> - Background trainer scheduling (when to refit)
> - Model coefficient serialization (Redis hash vs JSON)
> - Hot-reload: model server picks up new coefficients without restart
> - Predict API contract (input: forecasts dict + date + lead → output: bucket_probs)
> - Online learning consideration (Kalman filter / RLS for future)

---

## 9. Layer 4: Signal Engine

> TODO: Flesh out in next iteration. Key topics:
> - Event subscription and handler dispatch
> - Signal deduplication (don't re-signal if already active)
> - Signal expiry (when does a signal become stale?)
> - Priority ordering (live tracker > HRRR morning > model signals)
> - Edge recalculation on price move

---

## 10. Layer 5: Execution Layer

> TODO: Flesh out in next iteration. Key topics:
> - Pre-trade risk gate (all checks, all in-memory)
> - OMS state machine (NEW → SENT → ACKED → PARTIAL → FILLED/CANCELLED)
> - Execution algorithm selection logic
> - Local order book mirror (L2 book maintenance from websocket deltas)
> - CLOB gateway (REST for orders, WS for data, connection management)
> - Dry-run mode (log decisions without CLOB interaction)

---

## 11. Layer 6: Risk & Position Management

> TODO: Flesh out in next iteration. Key topics:
> - Real-time P&L calculation
> - TP/SL engine (event-driven vs polling)
> - Position state machine
> - Dual-write: Redis (fast) + SQLite (durable)
> - Market resolution detection and auto-settle

---

## 12. Layer 7: Observability

> TODO: Flesh out in next iteration. Key topics:
> - Structured logging format
> - Prometheus metric definitions
> - Grafana dashboard layouts
> - Alert thresholds and channels
> - Trace ID propagation

---

## 13. NWP Model Inventory

### Currently Collecting (V1)

**Global Models (all 18 cities):**

| Model ID | Provider | Resolution | Range | Update Freq |
|----------|----------|-----------|-------|-------------|
| `gfs_seamless` | NOAA | 25 km | 16 days | 6h |
| `ecmwf_ifs025` | ECMWF | 25 km | 10 days | 6h |
| `icon_seamless` | DWD | 11 km | 7 days | 6h |
| `gem_seamless` | CMC | 25 km | 10 days | 12h |
| `ukmo_seamless` | UK Met | 10 km | 7 days | 6h |
| `jma_seamless` | JMA | 20 km | 11 days | 6h |
| `kma_seamless` | KMA | 12 km | 12 days | 6h |
| `cma_grapes_global` | CMA | 15 km | 10 days | 6h |
| `arpege_seamless` | Meteo-France | 11 km | 4 days | 6h |

**US-Only (6 US cities):**

| Model ID | Provider | Resolution | Range | Update Freq |
|----------|----------|-----------|-------|-------------|
| `ncep_nbm_conus` | NOAA NBM | 2.5 km | 10 days | 1h |
| `ncep_hrrr_conus` | NOAA HRRR | 3 km | 48h | **1h** |

**Regional (select international cities):**

| Model ID | Cities | Resolution | Range |
|----------|--------|-----------|-------|
| `gem_hrdps_continental` | Toronto | 2.5 km | 48h |
| `ukmo_ukv` | London | 2 km | 5 days |
| `icon_eu` | London, Paris, Munich | 7 km | 5 days |
| `icon_d2` | Munich | 2 km | 48h |
| `arome_seamless` | Paris | 1.3 km | 48h |
| `knmi_harmonie_arome_europe` | London, Paris, Munich | 2 km | 60h |
| `kma_ldps` | Seoul | 1.5 km | 36h |
| `jma_msm` | Seoul, Tokyo | 5 km | 39h |

**Ensemble (spread/uncertainty):**

| Model ID | Members | Resolution |
|----------|---------|-----------|
| `gfs_seamless` | 31 | 25 km |
| `ecmwf_ifs025` | 51 | 25 km |
| `icon_seamless` | 40 | 26 km |

### Proposed Additions (V2)

#### Tier 1: Rapid Refresh (hourly to 3h updates) — D-0 edge

| Model ID | Provider | Resolution | Range | Update | Coverage | Target Cities |
|----------|----------|-----------|-------|--------|----------|---------------|
| `metno_nordic` | MET Norway | 2.5 km | 69h | **1h** | N. Europe | London |
| `dmi_harmonie_arome_europe` | DMI | 2 km | 60h | **3h** | Europe | London, Paris, Munich, Tel Aviv, Ankara |
| `meteoswiss_icon_ch1` | MeteoSwiss | **1 km** | 33h | **3h** | Central Europe | Munich, Paris |

These are the **HRRR equivalents for Europe**. They update frequently enough to catch intraday model revisions that 6-hourly models miss entirely.

#### Tier 2: High-Resolution Regional — D-0/D-1 accuracy

| Model ID | Provider | Resolution | Range | Update | Coverage | Target Cities |
|----------|----------|-----------|-------|--------|----------|---------------|
| `ncep_nam_us_conus` | NOAA NAM | 3 km | 60h | 6h | US/Canada | All 6 US + Toronto |
| `meteofrance_arome_france_hd` | Meteo-France | **1.3 km** | 48h | 6h | France | Paris |
| `ukmo_uk_2km` | UK Met | 2 km | 5 days | 6h | UK | London |
| `gem_hrdps_west` | CMC | 2.5 km | 48h | 12h | W. Canada | Seattle |
| `italia_meteo_arpae_icon_2i` | Italy | 2 km | 48h | 12h | Italy/Med | Tel Aviv, Ankara |

#### Tier 3: Global Upgrades — better baseline for all leads

| Model ID | Provider | Resolution | Range | Update | Why |
|----------|----------|-----------|-------|--------|-----|
| `ecmwf_ifs_hres_9km` | ECMWF | **9 km** | 10 days | 6h | Free since Oct 2025. Native res vs our 25 km. |
| `bom_access_global` | Australia BOM | 12 km | 10 days | 12h | Southern hemisphere. Buenos Aires, Sao Paulo, Wellington. |

#### Tier 4: AI Models — uncorrelated error profiles

| Model ID | Provider | Resolution | Why |
|----------|----------|-----------|-----|
| `ecmwf_aifs_025` | ECMWF AI | 25 km | ML model. Different error structure than physics NWP. |
| `ncep_gfs_graphcast` | NOAA GraphCast | 25 km | Google DeepMind architecture. |

AI models make **different kinds of errors** than physics-based NWP. In a regression ensemble, adding 1 AI model with uncorrelated errors can reduce combined error more than adding 3 more physics models with correlated biases.

### Per-City Model Count: Current vs Proposed

| City | Current | Proposed | Key Additions |
|------|---------|----------|---------------|
| NYC | 11 | 15 | NAM, ECMWF 9km, AIFS, GraphCast |
| Chicago | 11 | 15 | same |
| Dallas | 11 | 15 | same |
| Miami | 11 | 15 | same |
| Atlanta | 11 | 15 | same |
| Seattle | 11 | 16 | same + GEM HRDPS West |
| Toronto | 12 | 16 | NAM, ECMWF 9km, AIFS, GraphCast |
| London | 12 | 19 | UKMO 2km, MET Norway, DMI AROME, ECMWF 9km, AIFS, GraphCast, MeteoSwiss |
| Paris | 12 | 19 | AROME HD, DMI AROME, MeteoSwiss, ECMWF 9km, AIFS, GraphCast, MeteoSwiss |
| Munich | 12 | 19 | MeteoSwiss 1km, DMI AROME, ICON 2i, ECMWF 9km, AIFS, GraphCast, MeteoSwiss |
| Seoul | 11 | 15 | ECMWF 9km, AIFS, GraphCast, BOM |
| Tokyo | 10 | 14 | ECMWF 9km, AIFS, GraphCast, BOM |
| Tel Aviv | 9 | 16 | ICON EU, DMI AROME, ICON 2i, ECMWF 9km, AIFS, GraphCast, BOM |
| Ankara | 9 | 16 | same as Tel Aviv |
| Lucknow | 9 | 13 | ECMWF 9km, AIFS, GraphCast, BOM |
| Buenos Aires | 9 | 14 | BOM, ECMWF 9km, AIFS, GraphCast, NAM |
| Sao Paulo | 9 | 14 | same |
| Wellington | 9 | 14 | same |

### Data Volume Impact

| Metric | Current | Proposed | Change |
|--------|---------|----------|--------|
| API calls per hour | ~198 | ~280 | +41% |
| Models per city (avg) | 10.6 | 15.8 | +49% |
| Rapid-refresh models (Europe) | 0 | 3 | New capability |
| AI models | 0 | 2 | New capability |
| Southern hemisphere regional | 0 | 1 | New capability |

The Bayesian model's 75% coverage filter automatically drops models that don't have enough training data yet. Adding new models has **zero risk** — they sit unused until data accumulates, then automatically enter the regression.

---

## 14. Data Lifecycle & Cleanup

### The Growth Problem

At current rates (V1):

| Table | Daily Growth | Monthly | Yearly | What Drives It |
|-------|-------------|---------|--------|----------------|
| `market_snapshots` | **~25,000 rows** | 750k | 9M | 18 cities × ~20 buckets × every 3 min |
| `nwp_forecasts` | ~600 rows | 18k | 216k | 18 cities × 11 models × 3 days × hourly |
| `station_obs_hourly` | ~700 rows | 21k | 252k | ~30 stations × 24 hours |
| `raw_responses` | ~140 rows (**~750 KB**) | 4.2k (22 MB) | 50k (264 MB) | Full JSON API responses |
| `collector_log` | ~50 rows | 1.5k | 18k | Audit trail per collection run |
| `station_daily` | ~30 rows | 900 | 11k | 1 per station per day (real obs only) |
| `ensemble_forecasts` | ~30 rows | 900 | 11k | 3 models × 18 cities × 4/day |

With V2 (more models, more frequent polling):

| Table | V2 Daily Growth | Reason |
|-------|----------------|--------|
| `market_snapshots` | ~25,000 (same) | Still 3-min REST poll as fallback |
| `nwp_forecasts` | **~900 rows** (+50%) | 15-17 models per city vs 11 |
| `station_obs_hourly` | ~1,000 (+43%) | More frequent polling (60s vs 15min for hot cities) |

**Projected DB size at 1 year: ~2-3 GB** (dominated by `market_snapshots` and `raw_responses`).

Not catastrophic, but worth managing.

### What We Need to Keep (and For How Long)

| Data | Needed For | Retention |
|------|-----------|-----------|
| `nwp_forecasts` (latest per date/model) | Model fitting, backtesting | **Forever** (deduplicated) |
| `nwp_forecasts` (duplicate fetch_ts rows) | Nothing after model picks best | **7 days**, then keep only latest per (valid_date, model, city) |
| `station_daily` (era5 source) | Climatological prior | **Forever** (static, 427k rows, doesn't grow) |
| `station_daily` (iem/obs_rollup/open_meteo) | Model fitting, backtesting | **Forever** (slow growth, ~11k/year) |
| `station_obs_hourly` | Live tracker (D-0 only) | **7 days** live, then delete. Daily rollup preserves the max. |
| `market_snapshots` (latest per market_date) | Signal generation, edge analysis | **Forever** (deduplicated) |
| `market_snapshots` (intraday history) | Market speed analysis, intraday patterns | **30 days**, then keep only latest per (market_date, city, bucket) |
| `ensemble_forecasts` (latest per date) | Model fitting (delta calibration) | **Forever** (deduplicated) |
| `ensemble_forecasts` (older fetch_ts) | Nothing | **7 days** |
| `raw_responses` | Debugging only | **3 days**, then delete |
| `collector_log` | Audit/debugging | **30 days** |
| `order_log` | Performance tracking, dry-run validation | **Forever** (small, ~500 rows/month) |
| `positions` / `exits` | P&L tracking | **Forever** (small) |
| `backtest_results` | Dashboard | **Keep last 3 runs** per city |
| `calibration_state` | Model serving | **Current only** (overwritten per city) |

### Cleanup Strategy

A scheduled job runs daily (or weekly) and does:

```sql
-- 1. raw_responses: delete after 3 days (biggest space saver)
DELETE FROM raw_responses
WHERE fetch_ts < datetime('now', '-3 days');

-- 2. market_snapshots: keep only latest snapshot per market for dates > 30 days ago
DELETE FROM market_snapshots
WHERE fetch_ts NOT IN (
    SELECT MAX(fetch_ts)
    FROM market_snapshots
    WHERE market_date < date('now', '-30 days')
    GROUP BY market_date, city, bucket_label
)
AND market_date < date('now', '-30 days');

-- 3. nwp_forecasts: keep only latest fetch per (valid_date, model, city) for dates > 7 days ago
DELETE FROM nwp_forecasts
WHERE id NOT IN (
    SELECT MAX(id)
    FROM nwp_forecasts
    WHERE valid_date < date('now', '-7 days')
    GROUP BY valid_date, model, city
)
AND valid_date < date('now', '-7 days');

-- 4. ensemble_forecasts: same pattern
DELETE FROM ensemble_forecasts
WHERE id NOT IN (
    SELECT MAX(id)
    FROM ensemble_forecasts
    WHERE valid_date < date('now', '-7 days')
    GROUP BY valid_date, model, city
)
AND valid_date < date('now', '-7 days');

-- 5. station_obs_hourly: delete after 7 days (daily rollup preserves max)
DELETE FROM station_obs_hourly
WHERE obs_time < datetime('now', '-7 days');

-- 6. collector_log: delete after 30 days
DELETE FROM collector_log
WHERE ts < datetime('now', '-30 days');

-- 7. backtest_results: keep only last 3 runs
DELETE FROM backtest_results
WHERE run_ts NOT IN (
    SELECT DISTINCT run_ts FROM backtest_results
    ORDER BY run_ts DESC LIMIT 3
);

-- 8. VACUUM to reclaim space
VACUUM;
```

### Projected Size With Cleanup

| Table | Without Cleanup (1yr) | With Cleanup (1yr) |
|-------|----------------------|-------------------|
| `market_snapshots` | 9M rows (~500 MB) | ~50k rows (~3 MB) |
| `nwp_forecasts` | 216k rows (~15 MB) | ~40k rows (~3 MB) |
| `raw_responses` | 264 MB | **~2 MB** (3 days only) |
| `station_obs_hourly` | 252k rows (~15 MB) | ~5k rows (~300 KB) |
| `station_daily` | 440k rows (mostly ERA5, static) | Same (no cleanup needed) |
| **Total DB** | **~2-3 GB** | **~200 MB** (stable) |

The DB stays roughly the same size it is today (~191 MB). Growth is bounded.

### Test Data Preservation

Snapshot tests (`test_snapshot_nyc.py`) use specific dates (2026-03-05, 2026-03-08). The cleanup strategy preserves the latest forecast per (valid_date, model, city), so these test dates retain their data. The tests call `generate_signals()` which calls `model.predict_from_db()` which reads the latest forecast — the deduplicated row.

If we ever need to preserve specific raw rows for test fixtures, we can extract them into a `tests/fixtures/` SQLite file that the tests read from instead of the production DB.

---

## 15. Open Questions

- [ ] **Redis deployment**: Local Redis on Mac Mini, or cloud (Upstash/Redis Cloud)?
- [x] ~~**DuckDB vs keeping SQLite**~~: **Decision: Keep SQLite.** Our data volume (~50k rows) and concurrency (1 writer, short ops) are well within SQLite WAL limits. DuckDB adds migration complexity for zero practical gain. Redis handles the hot-path latency problem.
- [ ] **Websocket API specifics**: Need to confirm exact Polymarket CLOB websocket URL, subscription format, and message schema.
- [ ] **Open-Meteo rate limits**: Adding ~80 more API calls/hour. Are we within free tier? Need to check.
- [ ] **Model refit trigger**: Timer-based (every 6-12h) or event-based (new actuals arrive)?
- [ ] **Backtesting on V2**: Should backtester use the same model server, or remain standalone? (Likely standalone — backtesting needs to refit per historical date.)
- [ ] **Docker vs bare metal**: Is Docker Compose worth it for a single-machine deployment?
- [ ] **Bankroll scaling**: Current $100. At what bankroll does infrastructure investment pay for itself?
