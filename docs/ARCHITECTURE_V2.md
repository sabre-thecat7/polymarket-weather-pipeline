# Polymarket Temperature Prediction System — Architecture V2

> **Status**: V2 LIVE. New live BUYs are NO-only with separate D-1 and D-2 city sleeves; the default D-1 roster is Karachi, Seattle, Paris, San Francisco, Miami, Shenzhen, Madrid, Toronto, Tokyo, Warsaw, Shanghai, Mexico City, NYC, Istanbul, and Houston, and the default D-2 roster remains Istanbul, Warsaw, Hong Kong, Busan, Chengdu, Moscow, Austin, Helsinki, Wuhan, and Buenos Aires. D-2 live remains enabled for the approved D-2 roster, with tightened NO risk gates: D2 min edge defaults to `10%`, `85c+` NO is blocked by default, and optional D2 OLS XGB-confirmation is config-gated but off by default. D-0/YES BUYs remain blocked. XGB D-1 NO additive live routing is enabled by default with multiplier/max-size caps; non-live XGB rows remain available for shadow/audit. A capped passive NO empty-book pilot can post small maker orders for strong OLS D-1/D-2 NO candidates that pass live policy but have no executable book. D-0 primary/live gates suppress OLS/live dispatch only; registered XGB shadow rows still persist when fresh forecast and market data are available. Running max guard remains SHADOW-only (Pillar 1).
> Brier-optimal sigma (Layer 1) + isotonic calibration (Layer 2) deployed 2026-04-08; sigma was removed from sizing on 2026-04-17. As of 2026-04-21, trainer persistence is side-aware and post-epoch-scoped, but the live apply path intentionally loads pooled isotonic rows only until side-aware application semantics are rebuilt.
> Tracked TP sells are live only for INTL `yes_lotto` and `yes_edge_5_plus`; NO TP is disabled and US TP remains shadow-only.
> **Last updated**: 2026-05-07

Apr 28 CLOB V2 cutover status: V2 live placement is guarded by `V2_LIVE_ORDER_PLACEMENT_ENABLED`, defaulting false. Tiny-live windows can also be bounded with `V2_TINY_LIVE_MAX_ORDERS` and `V2_TINY_LIVE_MAX_NOTIONAL_USD`. The active Exchange adapter uses `py-clob-client-v2` via `v2.clob_client`, derives V2 API keys with `create_or_derive_api_key()`, posts V2 GTC limit orders only, cancels with `OrderPayload(orderID=...)`, reads open orders with `get_open_orders()`, and normalizes CLOB responses back to the existing OMS `orderID` shape. Market metadata comes from CLOB V2 `get_clob_market_info(condition_id)` and weather order ticks fall back to 0.01 when metadata is unavailable. Wallet balance checks use pUSD collateral, 6 decimals.

May 5 D1/D2 NO routing status: live BUY policy is enforced in OMS after signal logging and before exchange placement. YES BUYs reject with `yes_live_buy_disabled`; D0 BUYs reject with `live_buy_not_d1`; rolling D1 leads are `12..24h` and rolling D2 leads are `25..48h`. D1 BUYs must be NO, in the reviewed D1 roster, outside the configured D1 blocked bands, and OLS D1 NO still requires same-key XGB confirmation. D2 BUYs must be NO, in the D2 top-10 roster, and pass the D2 edge/band gates while `V2_D2_LIVE_ENABLED=true`; D2 min edge defaults to `10%`, and D2 OLS XGB confirmation is available behind `V2_D2_NO_REQUIRE_XGB_CONFIRM=false` by default. All live NO candidates reject missing price/edge and block `85c+` by default via `V2_NO_BLOCK_85C_PLUS=true`. Model registry lookup maps rolling leads to canonical `0/24/48` buckets, while persisted `lead_hours` remains the actual rolling diagnostic value. The default live city whitelist is the union of the D1 and D2 rosters, `V2_LIVE_MAX_LEAD_HOURS=48`, and same-key D1/D2 duplicate exposure is blocked/reported as `same_key_exposure_cap`. The D1/D2 NO rollout budget cap is `$2,200`, split `$1,100` D1 and `$1,100` D2. Strong OLS NO candidates with empty live books may enter the `passive_no_empty_book` pilot only after policy, risk, reduced sizing, and pilot cap checks pass. A zero-fire state after restart is normal if no qualifying strong empty-book signal has arrived; the monitor must distinguish no opportunity from a gated candidate. Executable BBO is Redis-first: V2 canonically reads `pm:prices:{token_id}` for `best_bid`/`best_ask`. For routable live D1/D2 NO candidates only, missing Redis BBO may be refreshed from CLOB REST `/book`, then written back to `pm:prices:{token_id}` and `pm:depth:{token_id}` before OMS classifies the book. Recurring rollout checks live in `scripts.monitor_d1_d2_no_live` and `scripts.check_d1_d2_success_criteria`.

## Current Strategy Snapshot - 2026-05-05

| Area             | Current Posture                                                                                                          |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Live entry side  | New BUYs are NO-only.                                                                                                    |
| Live lead        | D-1 reviewed top-15 and approved D-2 top-10 sleeves. D-0 stays blocked.                                                   |
| OLS live rule    | D-1 OLS NO requires same-key XGB confirmation; D-2 OLS NO can route inside the approved D-2 sleeve unless optional D2 XGB confirmation is enabled. |
| XGB live rule    | Additive D-1 NO sleeve is on by default, multiplied and capped.                                                          |
| XGB shadow rule  | XGB emits D-0/D-1/D-2 research rows; D-0 live/primary blocks do not suppress XGB shadow logging.                         |
| Price filter     | Live NO blocks `85c+` by default; D-1 also rejects the configured blocked bands, default `70-85c`. D-2 min edge defaults to `10%`. |
| Executable BBO   | Canonical hot path is Redis `pm:prices:{token_id}`; CLOB REST `/book` is a targeted fallback for missing BBO on routable live D1/D2 NO candidates. |
| YES handling     | New YES BUYs are blocked; YES shadows and existing YES exits remain.                                                     |
| City roster      | D-1: Karachi, Seattle, Paris, San Francisco, Miami, Shenzhen, Madrid, Toronto, Tokyo, Warsaw, Shanghai, Mexico City, NYC, Istanbul, Houston. D-2: Istanbul, Warsaw, Hong Kong, Busan, Chengdu, Moscow, Austin, Helsinki, Wuhan, Buenos Aires. Global live whitelist is their union. |
| Budget cap       | D1/D2 NO cap is `$2,200` total, split `$1,100` D-1 and `$1,100` D-2.                                                     |
| Empty-book pilot | Strong OLS D-1/D-2 NO empty-book candidates can post as `passive_no_empty_book` at 25% size, max `$25` per order, max `$200` open notional, and 120s TTL. |
| Probation cities | Lagos, Guangzhou, and Kuala Lumpur stay defined for env-gated reintroduction but are not in the default D1/D2 rosters.    |
| Rollout state    | D-1 is expanded to live-ready top-15 for utilization; D-2 remains top-10 because the May 7 replay showed expansion would add losing cities. |

## Read-Only Research Sidecars - 2026-04-30

Wallet intelligence is a separate analytics layer under `wallet_analytics/` and `scripts/sync_wallet_intelligence.py`. It watches approved public wallets in highest-temperature markets, normalizes BUY YES / BUY NO activity by city, market date, bucket, side, and lead, and writes only to the sidecar SQLite DB `data/wallet_analytics/wallet_intel.sqlite` or report artifacts.

This sidecar is not part of the V2 operational path. It must not import `v2.main`, route orders, call CLOB, alter OMS/risk behavior, write to routed split databases, or influence live signal dispatch. OLS/XGB comparison inside the sidecar is attribution-only research.

## Read-Only Research Sidecars - 2026-04-30

Wallet intelligence is a separate analytics layer under `wallet_analytics/` and `scripts/sync_wallet_intelligence.py`. It watches approved public wallets in highest-temperature markets, normalizes BUY YES / BUY NO activity by city, market date, bucket, side, and lead, and writes only to the sidecar SQLite DB `data/wallet_analytics/wallet_intel.sqlite` or report artifacts.

This sidecar is not part of the V2 operational path. It must not import `v2.main`, route orders, call CLOB, alter OMS/risk behavior, write to routed split databases, or influence live signal dispatch. OLS/XGB comparison inside the sidecar is attribution-only research.

---

## V3 Planning Note - 2026-04-28

This document remains the source of truth for the **current V2 live system**. V2 currently runs on split SQLite databases plus Redis hot state, with the CLOB as source of truth for orders, fills, wallet, and positions.

The V3 refactor changes the long-run target:

| Area             | V2 Today                    | V3 Target                                                   |
| ---------------- | --------------------------- | ----------------------------------------------------------- |
| Durable store    | SQLite split DBs            | Postgres after full approval gates                          |
| Hot state        | Redis                       | Valkey-compatible hot cache, still usable via `redis-py`    |
| Model tracking   | Serving tables plus reports | MLflow for artifacts/metrics plus internal lineage registry |
| Archive/research | SQLite exports and reports  | Parquet/DuckDB for frozen datasets and backtests            |

Older statements in this document saying SQLite is sufficient or Postgres is not on the roadmap are V2-era operating assumptions. They should not be read as the V3 target. V3 Postgres cutover requires schema proof, migration proof, idempotency, concurrency checks, retention, backup, restore drill, rollback, and replay/read parity.

For the standalone V3 architecture, see `docs/ARCHITECTURE_V3.md`.

---

## Table of Contents

1. [Architecture Patterns](#1-architecture-patterns)
2. [Design Principles](#2-design-principles)
3. [CLOB-First Architecture](#3-clob-first-architecture)
4. [Current Architecture (V1)](#4-current-architecture-v1)
5. [Migration Strategy](#5-migration-strategy)
6. [System Architecture Overview (V2)](#6-system-architecture-overview-v2)
7. [Layer 1: Data Ingestion](#7-layer-1-data-ingestion)
8. [Layer 2: Data Storage](#8-layer-2-data-storage)
9. [Layer 3: Model Serving](#9-layer-3-model-serving)
10. [Layer 4: Signal Engine](#10-layer-4-signal-engine)
11. [Layer 5: Execution Layer (OMS)](#11-layer-5-execution-layer-oms)
12. [Layer 6: Risk & Position Management](#12-layer-6-risk--position-management)
13. [Layer 7: Observability](#13-layer-7-observability)
14. [NWP Model Inventory](#14-nwp-model-inventory)
15. [Data Lifecycle & Cleanup](#15-data-lifecycle--cleanup)
16. [Data Latency Strategy](#16-data-latency-strategy-tiered-smart-polling)
17. [Native Temperature Units Per City](#17-native-temperature-units-per-city)
18. [Kelly Sizing & Portfolio Management](#18-kelly-sizing--portfolio-management)
19. [Multi-Lead Trade Lifecycle & Position Scaling](#19-multi-lead-trade-lifecycle--position-scaling)
20. [Risk Safeguards & Edge Cases](#20-risk-safeguards--edge-cases)
21. [Expected Behaviors (B001-B064)](#21-expected-behaviors-b001-b064)
22. [Validation Gates](#22-validation-gates)
23. [Implementation Phases](#23-implementation-phases)
24. [Open Questions](#24-open-questions)
25. [Appendix A: V1 As-Built Implementation Record](#appendix-a-v1-as-built-implementation-record)
26. [Appendix B: Phase 1 Implementation Record](#appendix-b-phase-1-implementation-record)
27. [Appendix C: XGBoost Model Status](#appendix-c-xgboost-model-status-2026-03-20)
28. [MM Engine Architecture](#28-mm-engine-architecture)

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

For **weather data** (forecasts, obs, ensemble), the write path goes to SQLite first. Redis is populated as a side-effect. If Redis dies, nothing is lost — it's rebuilt from SQLite on restart.

For **trading data** (orders, fills, positions, wallet), the **CLOB is the write source**. The flow is reversed: CLOB → Redis → SQLite. See Section 3 for the CLOB-first architecture.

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

If Redis crashes in V2: restart, load latest values from SQLite (1-2 seconds). No data loss.
If SQLite crashes in V2: real problem, but same problem we have today. WAL mode is durable.

For V3, this same pattern becomes stricter: Valkey-compatible hot state remains rehydratable, while Postgres becomes the intended canonical durable store only after the full approval phase in `docs/V3_POSTGRES_APPROVAL.md`.

---

## 2. Design Principles

- **CLOB is source of truth**: The Polymarket CLOB API is authoritative for orders, fills, positions, and wallet balance. The DB is a cache of CLOB state, not the other way around. Every position/order read must be reconcilable against the CLOB.
- **Event-driven, not batch**: React to data as it arrives. No fixed 30-minute sleep cycles.
- **Separate hot path from cold path**: Model fitting is background work. Trading is real-time.
- **Reconcile, don't trust**: On startup and periodically, verify DB state matches CLOB reality. Fix discrepancies from CLOB, never from DB.
- **Trace everything**: Every signal has a trace chain: `signal_id → order_id → fill_id → position_id`. No orphan orders.
- **Zero data loss during migration**: V1 collectors and dry-run continue firing throughout migration. No downtime.
- **Incremental migration**: Each layer can be upgraded independently. No big bang cutover.
- **Model routing is registry-controlled**: Current live posture is OLS as the live anchor for selected INTL D-1 sleeves, with XGB shadow-only unless governance promotes a slice. Older Strategy G / XGB-primary language in historical sections is superseded by `docs/PF_1_5_MODEL_ONBOARDING.md`.

---

## 3. CLOB-First Architecture

The fundamental shift from V1 to V2: **the Polymarket CLOB is the source of truth**, not the database. This was learned the hard way — on 2026-03-16, the DB lost track of 31 token positions ($1,057.73) because cancelled orders had partial fills that were never recorded.

### 3.1 State Ownership

| Data               | Source of Truth            | Redis (Hot Cache)     | SQLite (History)    |
| ------------------ | -------------------------- | --------------------- | ------------------- |
| Orders (open)      | **CLOB REST**              | `pm:orders:{id}`      | `order_log`         |
| Fills              | **CLOB Notifications**     | `pm:fills:{id}`       | `order_log`         |
| Token positions    | **CLOB Trades API**        | `pm:positions:{id}`   | `positions`         |
| Wallet balance     | **CLOB Balance API**       | `pm:wallet:balance`   | `live_equity_log`   |
| Market prices      | **CLOB WebSocket**         | `pm:prices:{token}`   | `market_snapshots`  |
| NWP forecasts      | Open-Meteo API             | `pm:forecasts:{city}` | `nwp_forecasts`     |
| Model coefficients | SQLite `calibration_state` | `pm:model:{city}`     | `calibration_state` |
| Signals            | Computed (ephemeral)       | `pm:signals:latest`   | `v2_signals`        |

**Rules:**
1. DB updated FROM CLOB, never the reverse
2. Never cancel an order without checking for fills first
3. Budget tracking must use CLOB-locked amounts (not just DB fills)
4. If CLOB and DB disagree, CLOB wins
5. Live executable BBO reads are Redis-first from `pm:prices:{token_id}`; if that hot cache is missing for a routable D1/D2 NO candidate, the signal engine may query CLOB REST `/book`, cache the returned BBO/depth back into Redis, and then continue routing. Missing Redis alone is not proof of an empty CLOB book.

Why this matters: Redis is a hot cache fed mainly by WebSocket snapshots/price changes and short TTLs. Thin or newly active tokens can have a real CLOB book even when their Redis price hash is absent. CLOB REST `/book?token_id=...` returns the current order book for one token, including bid and ask levels; V2 uses it only as a fallback, not as the normal high-frequency price path.

### 3.2 Reconciliation Protocol

#### Startup Sequence

```
1. Connect CLOB REST API
2. Fetch wallet USDC balance → Redis
3. Fetch all open orders → map to DB order_log
4. Fetch trade history → compute real token holdings per asset_id
5. For each CLOB position: match/update/create in DB
6. For each DB position not in CLOB: mark closed
7. Log reconciliation summary
8. ONLY THEN: enable signal engine and OMS
```

#### Ongoing (every 5 min)

```
1. Poll get_notifications() for fills/cancels
2. Compare Redis position state with CLOB query
3. If discrepancy: correct from CLOB, alert
```

#### Pre-Order

```
1. Verify wallet balance from CLOB (not cache)
2. Verify position count matches CLOB
3. Verify no duplicate position (CLOB + DB)
4. Verify order book liquidity (spread check)
```

### 3.3 Order Lifecycle State Machine

```
CREATED → PENDING → SENT → ACTIVE → FILLED → RESOLVED
                      │       │
                      ▼       ▼
                   REJECTED  CANCELLED
                              ▲
                   PARTIAL ───┘ (cancel remaining)
                      │
                      └─── → FILLED
```

| Transition       | Trigger                               | Side Effects                   |
| ---------------- | ------------------------------------- | ------------------------------ |
| CREATED→PENDING  | Signal emitted                        | Assign `trace_id`              |
| PENDING→SENT     | Pre-flight pass                       | `post_order()` to CLOB         |
| PENDING→REJECTED | Pre-flight fail                       | Log reason                     |
| SENT→ACTIVE      | CLOB ACK                              | Store CLOB `order_id`          |
| ACTIVE→PARTIAL   | Partial fill notification             | Update shares/cost             |
| ACTIVE→FILLED    | Complete fill                         | Create position, compute TP/SL |
| ACTIVE→CANCELLED | Cancel/expire                         | Free budget                    |
| FILLED→RESOLVED  | Market settles (price ≥0.95 or ≤0.05) | Compute P&L, record exit       |

**Trace chain**: `signal_id → order_id → fill_id → position_id` — every order must be traceable to the signal that produced it.

### 3.4 System Diagram (CLOB-First)

```
POLYMARKET CLOB (Source of Truth)
  │ REST        │ WebSocket      │ Notifications
  ▼             ▼                ▼
┌─────────────────────────────────────────────────┐
│  V2 BACKEND (Python async, single process)      │
│                                                  │
│  CLOB Layer:                                     │
│    gateway.py      — pooled REST client          │
│    websocket.py    — real-time price feed         │
│    notifications.py — fill/cancel detection       │
│                                                  │
│  OMS:                                            │
│    state_machine.py — order lifecycle states      │
│    order_manager.py — place, track, resolve       │
│    execution_algo.py — taker/limit/passive        │
│    position_manager.py — CLOB-reconciled          │
│    reconciliation.py — startup + periodic sync    │
│                                                  │
│  Signal Engine: event-driven (forecast/price)    │
│  Risk Engine: event-driven TP/SL on price ticks  │
│  Model Server: in-memory predictions <10ms       │
│  Collectors: async, dual-write SQLite+Redis      │
│  Smart Poller: schedule-aware NWP tiers          │
│                                                  │
│  FastAPI Server: REST + SSE endpoints            │
│  Observability: structlog, metrics, alerts        │
└──────────────────┬──────────────────────────────┘
                   │ REST + SSE
┌──────────────────▼──────────────────────────────┐
│  FRONTEND (Next.js + TypeScript + Tailwind)      │
│  Pages: Portfolio, Signals, Orders, Model, Risk  │
│  Real-time: SSE for prices, fills, positions     │
└─────────────────────────────────────────────────┘
```

### 3.5 File Structure (CLOB-First)

```
v2/clob/gateway.py          — pooled async CLOB REST client
v2/clob/websocket.py        — real-time price feed
v2/clob/notifications.py    — fill/cancel notification poller
v2/clob/types.py             — typed dataclasses for CLOB responses
v2/oms/state_machine.py     — OrderState enum + transitions
v2/oms/order_manager.py     — lifecycle management
v2/oms/execution_algo.py    — taker/limit/passive
v2/oms/position_manager.py  — CLOB-first positions
v2/oms/reconciliation.py    — startup + periodic sync
v2/risk/risk_engine.py      — event-driven TP/SL
v2/risk/exit_manager.py     — exit execution
v2/risk/portfolio.py        — portfolio constraints
v2/collectors/*.py           — async versions of all collectors
v2/collectors/smart_poller.py — schedule-aware NWP polling
v2/api/server.py             — FastAPI REST + SSE
v2/api/routes/*.py           — endpoint handlers
v2/api/sse.py                — SSE event streams
v2/observability/logger.py   — structlog config
v2/observability/metrics.py  — Prometheus metrics
v2/observability/alerts.py   — alert rules
frontend/                    — Next.js + TypeScript + Tailwind + shadcn/ui
```

### 3.6 Equity Calculation (CLOB-First)

```python
# Effective bankroll = min(wallet, realized_equity)
# Total equity = wallet_balance + position_market_value
#   (NOT wallet + cost_basis — that double-counts)
# Daily loss cap = -(effective_bankroll * 8%)
```

- Wallet balance from CLOB balance API (6 USDC decimals)
- Realized equity = LIVE_BANKROLL_START + SUM(pnl) from resolved live orders
- Position market value = SUM(shares × current_price) for open positions
- Compounding: realized P&L grows/shrinks the available bankroll

---

## 4. Current Architecture (V1)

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
│  All writes go to 3 tier SQLite DBs via db_router (WAL mode).      │
│  All reads route through db_router.get_conn(tier).                  │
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

| Step                          | Time          | Bottleneck                                   |
| ----------------------------- | ------------- | -------------------------------------------- |
| Data arrival → DB             | 3-60 min      | Fixed poll interval                          |
| DB → signal generation        | 0-30 min      | Waiting for next autoexec cycle              |
| Model fit (per city)          | 5-10 sec      | OLS regression + SQLite queries              |
| Signal → order placed         | 3-4 sec       | CLOB REST API                                |
| **Total: data event → order** | **3-60+ min** | **Dominated by poll intervals + cycle wait** |

### V1 Database: Current Size (as of 2026-03-10)

| Table                | Rows    | Notes                                                                |
| -------------------- | ------- | -------------------------------------------------------------------- |
| `nwp_forecasts`      | 61,063  | Since Dec 2025. ~600/day growing.                                    |
| `station_daily`      | 440,382 | **427k are ERA5** (65 years of climatology). Only ~13k are real obs. |
| `market_snapshots`   | 127,935 | Since Mar 6. **~25k/day** and accelerating. Biggest grower.          |
| `station_obs_hourly` | 15,168  | ~700/day. Manageable.                                                |
| `raw_responses`      | 4,187   | **22 MB of JSON**. Debug-only.                                       |
| `ensemble_forecasts` | 1,696   | Slow growth (4x/day × cities).                                       |
| `backtest_results`   | 6,200   | Written on manual backtest runs.                                     |
| `order_log`          | 503     | Dry-run orders. Slow growth.                                         |
| `collector_log`      | 817     | Audit trail.                                                         |
| `calibration_state`  | 6       | 1 row per fitted city. Overwritten.                                  |
| `model_calibration`  | 48      | Small.                                                               |
| **Total DB size**    |         | **191 MB** (mostly ERA5 + raw_responses)                             |

### V1 Strengths (Keep These)

- Bayesian model math is sound (OLS + conjugate update + ensemble spread + bias correction)
- 355 tests with snapshot regression tests (51% coverage)
- Multi-city support (21 cities, per-city model lists, native °C for international)
- Risk management (tiered TP/SL, trailing, position limits, daily loss cap)
- Dry-run validation framework with auto-resolution

### V1 Weaknesses (Fix These)

- **Batch loop**: 30-min cycle means we can miss time-sensitive D-0 opportunities
- **Sync HTTP**: Collectors run sequentially (25 cities × 11 models = 275 serial API calls)
- **Model fitting in hot path**: 5-10 sec per city blocks everything
- **No order book awareness**: Place limit orders blind, hope they fill
- **No websocket**: 3-min price polling means we're always behind the market
- **Monolithic process**: Everything in one `scheduler.py` — can't scale or isolate failures

---

## 5. Migration Strategy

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
Phase 1: PARALLEL INFRASTRUCTURE ✅ COMPLETE (validated 2026-03-20)
  │
  │  V2 components running alongside V1.
  │  269K signals generated across 25 cities over 56h continuous run.
  │  V2 reads from the same SQLite DBs that V1 writes to (via db_router).
  │  V2 does NOT write orders or positions yet.
  │
  │  What was built:
  │  ├── Redis instance (hot state cache)
  │  ├── Async event loop (new process, separate from scheduler.py)
  │  ├── Websocket price feed → writes to Redis only
  │  ├── Model server (loads fitted state from calibration_state, serves predictions)
  │  └── Signal engine (computes signals, logs to v2_signals table, does NOT execute)
  │
  │  Validation (all passed):
  │  ├── V2 signals match V1 dry-run orders within ±1 per city-date
  │  ├── V2 signal latency < 5s from data event
  │  └── Redis state matches SQLite state
  │
  ▼
Phase 2: DATA LAYER MIGRATION
  │
  │  V1 collectors KEEP RUNNING. They still write to SQLite.
  │  V2 adds a sync bridge: SQLite → Redis (hot cache).
  │  New async collectors run IN ADDITION to V1 collectors (dual-write).
  │
  │  What gets built:
  │  ├── Async forecast collector (parallel fetches, writes SQLite + Redis)
  │  ├── Async station collector (same)
  │  ├── Async market collector (same)
  │  ├── Redis hydration script (load latest state from SQLite)
  │  └── Collector health comparison (V1 vs V2 row counts must match)
  │
  │  Validation:
  │  ├── V2 async collectors produce identical rows to V1 sync collectors
  │  ├── Redis state matches SQLite latest values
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

| V1 Component                       | During Migration                                                                           | Final State                                                             |
| ---------------------------------- | ------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------- |
| `scheduler.py`                     | Runs unchanged through Phase 1-2. Collectors-only in Phase 3.                              | Shut down in Phase 4.                                                   |
| `collectors/forecast_collector.py` | Runs in V1 through Phase 2. V2 async version runs in parallel.                             | Replaced by V2 async collector.                                         |
| `collectors/station_collector.py`  | Same as above.                                                                             | Replaced.                                                               |
| `collectors/market_collector.py`   | Same as above. Websocket supplements (not replaces) REST polling in Phase 1.               | REST polling kept as fallback. Websocket is primary.                    |
| `collectors/ensemble_collector.py` | Same as above.                                                                             | Replaced by V2 async collector.                                         |
| `collectors/db.py`                 | SQLite remains the durable store throughout. Redis added as hot-state cache.               | SQLite stays as canonical store. Redis is cache layer.                  |
| `models/bayesian_temp.py`          | Model math unchanged. `fit()` moves to background trainer. `predict()` served from memory. | Same model, split into trainer + server.                                |
| `models/signals.py`                | V1 signal generation runs through Phase 2. V2 signal engine runs in parallel.              | Replaced by V2 signal engine.                                           |
| `models/live_tracker.py`           | Runs in V1 through Phase 2. V2 event-driven tracker replaces it.                           | Replaced. Core logic preserved.                                         |
| `trading/executor.py`              | V1 executes through Phase 2. V2 execution layer in Phase 3 (dry-run only).                 | Replaced by V2 OMS + execution algos.                                   |
| `trading/autoexec.py`              | Runs unchanged through Phase 2. Disabled in Phase 3.                                       | Replaced by V2 event loop.                                              |
| `trading/positions.py`             | V1 PositionManager reads/writes SQLite. V2 reads same tables.                              | Replaced by V2 real-time position manager (Redis-backed).               |
| `trading/risk.py`                  | V1 RiskLimits/RiskMonitor run through Phase 2.                                             | Replaced by V2 pre-trade gate + real-time risk.                         |
| `trading/fills.py`                 | V1 fill tracking runs through Phase 2.                                                     | Replaced by V2 OMS (websocket fill notifications).                      |
| `trading/hrrr_morning.py`          | Runs in V1 through Phase 2. Logic absorbed into V2 signal engine.                          | Absorbed. Separate strategy becomes a signal source.                    |
| `scripts/backtester.py`            | Untouched. Reads from SQLite.                                                              | Same. SQLite is fast enough for analytics at our scale.                 |
| `scripts/calibrate.py`             | Untouched.                                                                                 | Same.                                                                   |
| `dashboard.py`                     | Untouched. Reads from SQLite.                                                              | Live widgets read from Redis. Historical charts read SQLite.            |
| `tests/`                           | All 226 tests continue passing throughout migration.                                       | Extended with V2 integration tests.                                     |
| SQLite DB                          | Primary durable store throughout.                                                          | **Stays as canonical store.** Never demoted.                            |
| `order_log` table                  | V1 writes dry-run orders. V2 writes to separate `order_log_v2` during parallel phase.      | Merged after validation.                                                |
| `calibration_state` table          | V1 writes fitted model state. V2 model server reads it.                                    | Coefficients cached in Redis for fast reads. SQLite is source of truth. |
| `backtest_results` table           | Read-only by dashboard.                                                                    | Stays in SQLite.                                                        |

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

## 6. System Architecture Overview (V2)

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
│  │  ┌────────────────────────────────────────────────────────────────────┐ │ │
│  │  │ NWS Alerts Collector (PLANNED — Wave 6)                           │ │ │
│  │  │ api.weather.gov/alerts | free, no auth | per-county heat/freeze   │ │ │
│  │  │ advisories | feeds risk gate (skip expensive tier on active alert)│ │ │
│  │  └────────────────────────────────────────────────────────────────────┘ │ │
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
│  │  │                           │  │   from SQLite.                          │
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
│  │  │   all 25 cities in RAM.   │  │                                        │
│  │  │   OLS + XGBoost models.   │  │                                        │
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
│  │    1. Model signals (D-0, D-1) — all 25 cities (region-routed)         │ │
│  │    2. HRRR morning play (D-0, 8am-1pm ET) — US cities                  │ │
│  │    3. Live tracker (D-0 confirmed outcomes) — cities with station obs   │ │
│  │                                                                         │ │
│  │  Sizing (V2 — see Section 17 for full details):                          │ │
│  │    Half-Kelly (fee-adjusted), capped ±0.25                              │ │
│  │    Tier caps: dry 5/12/10%, live 3/8/6% (lotto/core/expensive)          │ │
│  │    MAX_SIGNALS_PER_CITY_DATE: 8 (dry) / 5 (live)                       │ │
│  │    MAX_PORTFOLIO_EXPOSURE: 60% dry / 40% live                           │ │
│  │    Per-city allocation: Heavy/Standard/Light/Minimal tiers              │ │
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
│  ║  │ Risk Gate       │  - Position limit (≤20 live / ≤40 dry)           ║  │
│  ║  │                 │  - Dedup / add-on check (see Section 18)         ║  │
│  ║  │                 │  - Daily loss cap (-$500 live / -$2,500 dry)     ║  │
│  ║  │                 │  - SL cooldown (3/5 consecutive → 1hr)           ║  │
│  ║  │                 │  - Exposure limit (40% live / 60% dry)           ║  │
│  ║  │                 │  - Per-city budget check                          ║  │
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
│  │  Post-trade risk (portfolio level — see Section 11 for full table):     │ │
│  │    Daily loss cap: -$500 live / -$2,500 dry → stop trading             │ │
│  │    Max positions: 20 live / 40 dry                                      │ │
│  │    SL cooldown: 3 live / 5 dry consecutive → 1 hour pause              │ │
│  │    Portfolio exposure: 40% live / 60% dry max deployed                  │ │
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
│  │    - Streamlit (existing, migrated to read from Redis + SQLite)         │ │
│  │    - Grafana (new, for latency/health/alerting)                         │ │
│  │                                                                         │ │
│  │  Alerts:                                                                │ │
│  │    - Collector failed (no new rows in 2× expected interval)             │ │
│  │    - Websocket disconnected > 30 seconds                                │ │
│  │    - Signal generated but not executed within 5 seconds                 │ │
│  │    - Daily loss cap approaching (80% of limit)                          │ │
│  │    - Model refit failed for any city                                    │ │
│  │                                                                         │ │
│  └─────────────────────────────────────────────────────────────────────────┘ │
│                                                                              │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 7. Layer 1: Data Ingestion

V2 collectors are async (httpx), dual-write (SQLite → Redis → event), and config-driven (new cities auto-collected). All extend `AsyncCollector` base class (`v2/collectors/base.py`).

### 7.1 Collector Inventory

| Collector    | Source                              | Frequency                        | V2 File                     | Redis Key                    |
| ------------ | ----------------------------------- | -------------------------------- | --------------------------- | ---------------------------- |
| **Forecast** | Open-Meteo NWP API                  | 60 min (smart polling in Wave 6) | `v2/collectors/forecast.py` | `pm:forecasts:{city}:{date}` |
| **Station**  | IEM ASOS + NWS + Open-Meteo + METAR | 15 min                           | `v2/collectors/station.py`  | `pm:obs:{city}`              |
| **Ensemble** | Open-Meteo Ensemble API             | 6 hours                          | `v2/collectors/ensemble.py` | `pm:ensemble:{city}:{date}`  |
| **Market**   | Gamma REST API (Polymarket)         | 3 min                            | `v2/collectors/market.py`   | `pm:market:{city}:{date}`    |

### 7.2 Dual-Write Pattern

Every collector follows the same write path, implemented in the base class:

```
1. FETCH:   async HTTP GET with retry/backoff (3 attempts, exponential)
2. PARSE:   raw API response → list of ParsedRecord (data fields + metadata)
3. DEDUP:   SHA256 fingerprint on data fields — skip if unchanged from last cycle
4. SQLITE:  INSERT OR IGNORE into canonical table (durable, source of truth)
5. REDIS:   HSET latest values into cache key (hot path for signal engine)
6. EVENT:   XADD to Redis Stream (triggers signal engine recomputation)
```

Fingerprint is computed on **parsed data fields only** (not metadata like fetch_ts), so unchanged forecasts are skipped even across different fetch cycles. Market collector uses full-response fingerprint since all fields are meaningful.

### 7.3 Ensemble Spread Pipeline

Ensemble spread is a critical input to the trading system — it measures **how much a weather model's own simulations disagree**, which directly controls position sizing.

```
OPEN-METEO ENSEMBLE API
│
│  Returns N members per model, each a different simulation:
│    GFS:   31 members
│    ECMWF: 51 members
│    ICON:  40 members
│
│  Example: GFS NYC 2026-03-20
│    member00: 70°F, member01: 72°F, member02: 74°F, ... member30: 69°F
│
▼
ENSEMBLE COLLECTOR (v2/collectors/ensemble.py)
│
│  Aggregates members into stats per model/city/date:
│
│    mean   = Σ(members) / N                    → 71.5°F
│    spread = max(members) - min(members)       → 5.0°F   ← key metric
│    std    = sqrt( Σ(x - mean)² / N )          → 1.8°F
│
│  Individual member values are NOT stored — only aggregated stats.
│  Raw JSON saved in raw_responses for audit trail.
│
▼
SQLITE: ensemble_forecasts (one row per model/city/date)
│  ┌──────────┬────────────┬──────┬───────┬────────┬─────┐
│  │ model    │ valid_date │ city │ mean  │ spread │ std │
│  │ gfs      │ 2026-03-20 │ NYC  │ 71.5  │  5.0   │ 1.8 │
│  │ ecmwf    │ 2026-03-20 │ NYC  │ 72.1  │  4.2   │ 1.5 │
│  └──────────┴────────────┴──────┴───────┴────────┴─────┘
│
▼
REDIS: pm:ensemble:{city}:{date}
│  { spread: "5.0", mean: "71.5", ts: "2026-03-20T08:00:00Z" }
│
▼
CONSUMED BY:
│
├─ MODEL (Stage 2 — δ calibration):
│    σ = σ_base × (1 + δ × spread / mean_spread)
│    High spread → wider σ → flatter bucket probabilities → smaller bets
│
└─ RISK GATE (regime-aware sizing; historical Strategy G context):
     spread 6-10°F  → full position size   (sweet spot: +$24K P&L in backtest)
     spread <3°F    → 50% size             (too certain, low edge)
     spread >15°F   → 50% size             (too uncertain, models disagree wildly)
```

**Why ensemble spread matters more than NWP model disagreement**: Ensemble spread is *within* a single model's uncertainty (31 versions of GFS). NWP range is *across* different models (GFS vs ECMWF vs HRRR). Ensemble spread is a purer signal of forecast confidence because it holds the model constant and varies only the initial conditions.

### 7.4 Shared Utilities

All collectors use shared helpers from `utils.py` (project root):
- `c_to_f()`, `f_to_c()`, `is_celsius_city()` — temperature conversion
- `parse_float()`, `parse_int()` — safe parsing for messy API data
- `nws_extract()` — unwrap NWS nested `{value, unitCode}` fields
- `kmh_to_kt()` — wind unit conversion
- `compute_lead_hours()` — lead time from fetch time to city-local noon
- `fetch_with_retry()` — sync HTTP with exponential backoff (V1 collectors)

These were consolidated from 4+ duplicated copies across the codebase into a single source of truth.

---

## 8. Layer 2: Data Storage

### Dual-Store Architecture

```
HOT PATH (Redis, <1ms):                    COLD PATH (SQLite, 1-10ms):
  Signal engine reads forecasts              Backtester reads 3 months of data
  Risk gate reads positions/P&L              Dashboard historical charts
  OMS reads token IDs                        Model trainer reads training data
  Position manager reads prices              Calibration state load/save
  Trailing TP reads current market           Validation scripts
```

### SQLite (V2 Source of Truth) — 3-Tier Split

As of 2026-04-06, the monolithic `weather_trading.db` is replaced by three
purpose-built databases, each in WAL mode:

| Tier        | File                | Size   | Contents                                         |
| ----------- | ------------------- | ------ | ------------------------------------------------ |
| **trading** | `data/trading.db`   | 94 MB  | orders, positions, signals, calibration, equity  |
| **weather** | `data/weather.db`   | 4.2 GB | nwp_forecasts, station_daily, wu_daily, ensemble |
| **market**  | `data/market_ts.db` | 30 GB  | market_snapshots, bbo_history, raw_responses     |

```
┌────────────────────────────────────────────────────────────────────┐
│  db_router.py — get_conn(tier)                                     │
│                                                                    │
│  "trading"  ──→  data/trading.db     (94 MB, fast queries)        │
│  "weather"  ──→  data/weather.db     (4.2 GB, model training)     │
│  "market"   ──→  data/market_ts.db   (30 GB, time-series bulk)    │
│                                                                    │
│  Cross-tier JOINs: automatic ATTACH in router                      │
│  e.g. ATTACH 'data/weather.db' AS weather — then JOIN across DBs  │
└────────────────────────────────────────────────────────────────────┘
```

**Connection routing**: `db_router.get_conn(tier)` returns a connection to the
correct file. All 25+ modules import `get_conn` instead of raw `sqlite3.connect`.
Cross-tier JOINs (e.g., signal engine reading forecasts + snapshots) use SQLite
ATTACH, handled automatically by the router.

**Write path**: Every write sets `PRAGMA busy_timeout=5000` to handle contention.
No connection pooling — each operation opens/closes its own connection.

**Current writers**: V2 process (collectors + signal engine + OMS + position
manager + model trainer). Each tier has at most 1-2 concurrent writers.

**Concurrency model**: WAL mode per DB allows unlimited concurrent readers + one
writer at a time per file. Splitting into 3 files means 3 independent write locks,
reducing contention vs the old monolithic DB.

### Redis (V2 Hot Cache)

Keys prefixed `pm:`. TTLs on forecast/ensemble data (2h). Sync bridge re-hydrates
from SQLite every 60s as safety net (see REDIS_ISSUES_2026-03-21.md).

No persistence configured — Redis is purely a cache. If Redis dies, it's rebuilt
from SQLite on restart via `hydrate_from_sqlite()`. No data loss.

For V3, the target is a Valkey-compatible hot cache with explicit key ownership,
TTLs, schema versions, typed codecs, hydration rules, stream retry/dead-letter
policy, and durable BBO sink expectations. See `docs/V3_HOT_CACHE_CONTRACT.md`.

### Database Scaling Concerns

**What to watch as we scale (more cities, faster cycles, eventually live trading):**

#### 1. Write Contention (SQLite Single-Writer Lock)

```
Risk level:  LOW now (2 writers), MEDIUM after V1 removed (1 writer, higher throughput)
Trigger:     Multiple V2 instances, or sub-second write cycles
Symptom:     "database is locked" errors in logs, PRAGMA busy_timeout exhausted
Current:     V2 uses asyncio.to_thread() — serializes writes through thread pool
When V1 dies: Problem shrinks. One process, one thread pool, natural serialization.
```

**Scaling path**:
- 25→50 cities: fine. 2x volume but same writer count.
- 50→100 cities: monitor busy_timeout errors. If >1% of writes fail, add connection pooling.
- Multiple V2 instances: migrate to PostgreSQL (WAL can't handle multiple process writers reliably).

#### 2. Read Contention (Dashboard vs Trading)

```
Risk level:  LOW
Trigger:     Heavy dashboard queries during peak trading
Symptom:     Signal engine slows because dashboard is scanning 7M market_snapshots rows
Current:     WAL mode allows concurrent reads, so readers never block writers
```

**Scaling path**:
- Add indexes for dashboard queries (most already exist)
- If dashboard latency matters: read replica (copy DB to separate file, dashboard reads from copy)
- Or move dashboard to PostgreSQL read-only connection

#### 3. DB Size Growth

```
Risk level:  LOW (mitigated by 3-tier split + archive)
Trigger:     market_ts.db grows ~200MB/day (market_snapshots + bbo_history)
Symptom:     Queries slow, backup takes too long, disk fills
Current:     Archived to gzip CSV + per-tier retention. trading.db and weather.db stable.
```

**Scaling path** (implemented):
- Archive: gzip CSV to `data/archive/`, retention: snapshots 14d, raw 7d, BBO 30d
- Backup: 3 daily + 2 weekly, gzip compressed, per-tier schedules
- trading.db + weather.db stay small (no archive needed)
- market_ts.db: archive + VACUUM keeps it bounded
- Monitor: `PRAGMA page_count * PRAGMA page_size` for actual size per tier

#### 4. Connection Churn

```
Risk level:  LOW
Trigger:     500+ connection open/close cycles per signal batch (OMS + risk gate + position mgr)
Symptom:     File descriptor exhaustion, slow writes from connection overhead
Current:     Each DB operation opens a fresh connection. Works but wasteful.
```

**Scaling path**:
- Connection pooling (reuse connections within V2 process)
- Single long-lived connection per asyncio.to_thread worker
- Not urgent until >100 cities or sub-10s signal cycles

#### 5. Race Conditions (Concurrent Reads + Writes)

```
Risk level:  LOW (WAL handles this) but watch for:
```

| Scenario                                                      | Risk                                                   | Mitigation                                              |
| ------------------------------------------------------------- | ------------------------------------------------------ | ------------------------------------------------------- |
| OMS reads budget while signal engine writes                   | None — WAL snapshot isolation                          | Readers see consistent state                            |
| Position resolver closes position while trailing TP checks it | LOW — both check `status='open'` before acting         | First writer wins, second sees updated status           |
| Model trainer saves state while signal engine predicts        | MEDIUM — `model_server._xgb` replaced mid-prediction   | Fixed: shallow copy per prediction (v2/model_server.py) |
| V1 + V2 both write to order_log                               | None — V2 writes to v2_orders (separate table)         | Isolated by design                                      |
| Compounding reads P&L while resolver writes P&L               | LOW — effective_bankroll() is a point-in-time snapshot | At worst, bankroll is 1 cycle stale                     |

#### 6. Test Isolation

```
Risk level:  LOW (annoyance, not production risk)
Current:     Tests write to production DB → conflict with running V2
Fix:         Mock DB operations in tests (done for OMS dry/live tests)
Future:      Use :memory: or temp file for test DB (cleanup task, not blocker)
```

### When to Migrate to PostgreSQL

For V2, SQLite remains the right choice until ANY of these are true:
- Multiple V2 instances needed (horizontal scaling)
- Sub-second signal cycles required (high-frequency)
- Dashboard needs real-time queries on 100M+ rows
- Team grows beyond 1 person (concurrent dev + prod access)

For V3, Postgres is now the approved long-run target, but not a casual first
step. SQLite remains the fallback and replay source until Postgres passes the
approval gates in `docs/V3_POSTGRES_APPROVAL.md`: schema proof, Alembic smoke,
idempotent writes, transaction policy, concurrency/recovery, retention,
partitioning, backup, restore drill, rollback, and read/replay parity.

---

## 9. Layer 3: Model Serving — Bayesian Temperature Model

### Model Registry (`v2/model_registry.py`)

Declarative routing for model variants. Maps `(city, lead_hours, exchange)` → primary + shadow model configs.

```python
@dataclass(frozen=True)
class ModelConfig:
    name: str        # "ols", "xgb"
    variant: str     # "ols_base", "ols_conformal", "xgb_base", "xgb_cqr"
    region: str      # "US", "INTL", "*"
    leads: list[int] # [0, 24]
    role: str        # "primary" | "shadow" | "disabled"
    predict_fn: str  # method name on ModelServer
    exchange: str    # "polymarket" | "kalshi"
```

**Current routing posture (2026-04-28)**:
| Scope                     | Live Primary    | Shadow / Research                            | Notes                            |
| ------------------------- | --------------- | -------------------------------------------- | -------------------------------- |
| Selected INTL D-1 sleeves | `ols_base`      | XGB and other challengers as shadow evidence | Current live anchor              |
| D-0                       | none broad-live | OLS/XGB shadow where collected               | Not broad live expansion         |
| D-2                       | none broad-live | OLS/NWP agreement candidate evidence         | Canary only after governance     |
| US directional            | none            | Monitor/shadow only                          | Excluded until governance clears |

Signal engine uses `registry.get_primary()` and `registry.get_shadows()` — no hardcoded routing decisions. Adding new variants (Kalshi, per-city XGB, ensembles) requires only registry entries.

### Conformal Prediction (`v2/conformal.py`) — Shadow Mode

Two wrappers producing alternate bucket probabilities for comparison:
- **ConformalOLSWrapper**: Split conformal on OLS residuals. Per-lead quantiles from 30-day rolling window.
- **ConformalXGBWrapper**: CQR on XGB quantile predictions. Non-negative adjustments widen intervals.

Both log shadow signals to `v2_signals.variant` column. NOT dispatched to OMS. Promotion to primary after 7+ days of shadow data passes verification criteria.

**Shadow data columns** on v2_signals (NULLable, zero cost for non-conformal rows):
- `conformal_width` — half-width of conformal interval (OLS)
- `cqr_adjustment` — CQR interval widening (XGB)
- `base_posterior_std` — original model σ before conformal overwrite
- `xgb_q10`, `xgb_q50`, `xgb_q90` — XGB quantile predictions

**Calibration source**: OLS uses v2_signals + wu_daily (14-day rolling residuals, `>= 2026-03-19` to exclude pre-migration °F data). XGB CQR uses v2_signals xgb_base shadow rows (q10/q90 vs actuals, same date filter).

**Unit handling** (fixed 2026-03-29): `posterior_mean` and `xgb_q10/q50/q90` are in native units (°C for INTL, °F for US) since the Mar 18 native °C migration. Pre-migration signals had INTL predictions in °F, which contaminated conformal calibration with ~40° residuals (London actual 12°C minus predicted 54°F = -42 residual). Date filter `>= 2026-03-19` (Mar 18 was boundary day — D-1 signals still in °F) excludes all contaminated data.

**Corrected widths (post-fix)**: London 2.2°C, Paris 2.5°C, NYC 5.6°F, Dallas 2.3°F. XGB CQR INTL adjustments: D-0 0.55 (tightening 45%), D-1 0.65 (tightening 35%) — INTL 1°C buckets need narrower intervals than US 2°F.

### City Coverage (38 cities, updated 2026-03-31)

| Region       | Cities                                                                                             | Models | Short-Range                        | Notes                                |
| ------------ | -------------------------------------------------------------------------------------------------- | ------ | ---------------------------------- | ------------------------------------ |
| US (11)      | NYC, Chicago, Dallas, Miami, Atlanta, Seattle, Austin, Denver, Houston, LA, SF                     | 10-12  | HRRR (hourly) + NBM                | HrrrWatcher (#68) monitors 11 cities |
| Europe (9)   | London, Paris, Munich, Milan, Warsaw, Ankara, Tel Aviv, Istanbul, **Moscow**                       | 9-12   | icon_eu (Istanbul, Ankara, Moscow) | Moscow new 2026-03-31                |
| APAC (11)    | Tokyo, Seoul, Hong Kong, Shanghai, Singapore, Taipei, Beijing, Chengdu, Chongqing, Shenzhen, Wuhan | 9      | None                               | Global models only                   |
| Americas (5) | Toronto, Wellington, Buenos Aires, Sao Paulo, Mexico City                                          | 9-11   | None                               |                                      |
| Other (2)    | Wellington, Lucknow                                                                                | 9      | None                               |                                      |

### Auto-Tiering System (AT2, built 2026-03-31)

Automated weekly city tier evaluation. Concentrates capital on proven winners.

```
scripts/auto_tier.py          — evaluation script (CLI + importable)
  ├── tier_overrides table    — runtime source of truth (replaces config.CITY_ALLOCATIONS)
  ├── tier_audit_log table    — audit trail for all tier changes
  └── evaluate()              — called by trainer_loop every Sunday

Flow:
  Sunday trainer_loop → OLS refit → XGB retrain → conformal → auto_tier.evaluate()
    → compute 30-day PF/WR/trades per city
    → demotions/kills auto-applied to tier_overrides
    → promotions logged as 'suggested' (human confirms)
    → tier_audit_log records every change

Runtime read:
  signals.py:_get_city_tier() → scripts.auto_tier.get_tier(city)
    → reads tier_overrides DB (cached 60s)
    → falls back to config.CITY_ALLOCATIONS if table empty/missing
  signal_engine.py:city_alloc → scripts.auto_tier.get_allocation(city)
    → same DB-first, config-fallback pattern
```

Thresholds: T1 (PF≥2.0, WR≥70%, 40+ trades), T2 (≥1.5, ≥65%, 25+), T3 (≥1.0, ≥55%, 15+), T4 (below).
Kill: PF<0.5 at T4 with 20+ trades. Emergency demote: PF<0.3 → skip to T4.

### V2 Supervised Tasks (15)

```
signal_engine      — event-driven signal generation (OLS + XGB), plus targeted CLOB REST BBO fallback for missing live NO books
model_reload       — hot-reload on trainer refit events
heartbeat          — Redis pm:v2:heartbeat every 30s
position_lifecycle — batch TP/resolution checks every 60s
collector_forecast — 37 cities × 9-12 models every ~65s
collector_station  — METAR batch (37 cities) + IEM/NWS (US) + OM current+hourly (INTL) every 15 min
collector_ensemble — ensemble spread every 6h
collector_market   — Polymarket bucket prices every 3 min
hrrr_watcher       — dedicated HRRR fast-poll (20s in HH:35-55, 12-23 UTC)
sync_bridge        — SQLite → Redis safety net every 60s
trainer            — OLS refit 6h, XGB daily warm-start, conformal calibration, auto-tier (Sunday)
clob_ws            — Polymarket CLOB WebSocket (primary real-time BBO writer to Redis)
ws_refresh         — token subscription refresh every 5 min
exit_monitor       — real-time TP/resolution on WebSocket price ticks
```

### Model Architecture (3 Stages)

The model predicts daily high temperature and converts to bucket probabilities for Polymarket markets.

#### Stage 1.5: Lead-Time Interaction Regression

```
μ = α + Σ_m ( β_m × f_m  +  γ_m × f_m × L )
```

| Symbol | Meaning                                                        |
| ------ | -------------------------------------------------------------- |
| `μ`    | Predicted high temperature                                     |
| `α`    | Intercept (bias correction)                                    |
| `f_m`  | Forecast from NWP model m (°F or °C, native unit)              |
| `β_m`  | Base weight for model m (at lead=0)                            |
| `γ_m`  | Lead-time interaction — how model m's weight changes with lead |
| `L`    | Lead time in days (0, 1, 2, 3)                                 |
| `m`    | Models in the regression (city-specific, 9-12 models)          |

At D-0, effective weight = `β_m`. At D-2, effective weight = `β_m + 2×γ_m`. This lets the model learn that e.g. HRRR is dominant at D-0 but irrelevant at D-3.

**Per-lead fitting**: When a lead has models the global set doesn't (e.g., HRRR only available at D-0), a separate regression is fit for that lead with its own β/γ coefficients. Stored in `calibration_state.per_lead_state`.

**Model selection**: Only models with ≥75% date coverage in training data are included. New models automatically enter the regression once enough data accumulates — zero risk from adding models early.

#### Stage 2: Dynamic Uncertainty via Ensemble Spread (δ Calibration)

```
σ = σ_base(lead) × (1 + δ × spread / mean_spread)
```

| Symbol         | Meaning                                                                            |
| -------------- | ---------------------------------------------------------------------------------- |
| `σ`            | Prediction uncertainty (standard deviation)                                        |
| `σ_base(lead)` | Per-lead residual std from Stage 1.5 regression (e.g., D-0 ≈ 1.08°F, D-2 ≈ 1.62°F) |
| `δ`            | Ensemble spread scaling factor (calibrated from data)                              |
| `spread`       | Ensemble spread for this prediction (max - min across GFS/ECMWF/ICON members)      |
| `mean_spread`  | Historical average spread (normalizer)                                             |

**What δ calibration does**: Answers "how much does ensemble disagreement predict model error?"

The calibration process:
1. Collect paired samples: (|model residual|, ensemble spread) for each historical prediction
2. When ≥30 pairs exist, fit via OLS: `|residual| / σ_base ≈ 1 + δ × normalized_spread`
3. This gives the data-fitted δ, capped at [0, 0.50]

**Before calibration** (< 30 samples): δ = 0.15 (literature-based prior, conservative)

**After calibration**: δ reflects actual relationship in our data. If ensemble disagreement strongly predicts error → δ is large → bets shrink when models disagree.

**Why it matters for trading**: δ is the model's self-doubt mechanism.
- Tight spread (models agree) → σ shrinks → sharper bucket probs → bigger Kelly bets
- Wide spread (models disagree) → σ grows → flatter probs → smaller bets or PASS
- This makes bet sizing **weather-aware**, not just edge-aware

#### Stage 3: Rolling Bias Correction

```
μ_corrected = μ + bias_correction(lead)
```

Rolling 14-day window of recent residuals per lead. Corrects for drift in NWP model bias (e.g., seasonal shift from cold bias to warm bias as spring arrives).

#### Bayesian Update: Prior + Regression → Posterior

```
Prior:       N(μ_clim, σ_clim²)     — ERA5 65-year climatology for this date
Likelihood:  N(μ_reg, σ²)           — from Stage 1.5 + 2 + 3
Posterior:   N(μ_post, σ_post²)     — conjugate normal-normal update

μ_post  = (μ_clim/σ_clim² + μ_reg/σ²) / (1/σ_clim² + 1/σ²)
σ_post² = 1 / (1/σ_clim² + 1/σ²)
```

At D-0 with tight spread, σ << σ_clim, so posterior ≈ regression mean (climatology barely matters). At D-3 with wide spread, σ approaches σ_clim, and the prior pulls the prediction toward historical averages.

#### Bucket Probabilities

```
P(bucket_i) = Φ((hi_i - μ_post) / σ_post) - Φ((lo_i - μ_post) / σ_post)
```

Where Φ is the standard normal CDF, and `[lo_i, hi_i]` are the bucket boundaries in the market's native unit (°F for US, °C for international in V2).

#### Bucket Probability Calibration (2-layer, deployed 2026-04-08)

**Problem**: `σ_post` above is calibrated to temperature RMSE, not bucket outcomes. This produces 15% systematic NO overconfidence — model says 95% NO, actual win rate is 82%. Root cause: RMSE-optimal sigma doesn't account for bucket boundary placement.

**Layer 1 — Brier-Optimal Sigma** (`v2/bucket_calibrator.py:SigmaCalibrator`):

```
σ_calibrated = σ_post × brier_multiplier(city, lead, source)

P(bucket_i) = Φ((hi - μ_post) / σ_calibrated) - Φ((lo - μ_post) / σ_calibrated)
```

Per-(city, lead, source) multiplier found by scanning [0.7–2.0] and picking the value that minimizes Brier score on historical bucket outcomes. Stored in `sigma_calibration_state` table. Loaded at `ModelServer` startup, passed to `predict()` via `sigma_multiplier` param. Recalibrated every 6h in trainer loop. Requires 30+ signal-bucket pairs per (city, lead).

**Layer 2 — Isotonic Regression** (`v2/bucket_calibrator.py:BucketCalibrator`):

```
P_calibrated(bucket_i) = isotonic(P_raw(bucket_i))   # per (city, lead, source, side)
```

Maps raw bucket probs → calibrated probs monotonically. Captures per-city residual patterns the global multiplier misses. Supports per-side calibration (NO is monotone → isotonic fits well; YES non-monotone below 10% → use pooled fallback). Stored in `bucket_calibration_state` with PK `(city, lead_hours, signal_source, side)`.

Current live posture: trainer persists pooled + side-specific rows, but `ModelServer` loads pooled `side='all'` rows only. This avoids collapsing NO/YES curves onto the same `(city, lead)` key until the runtime apply path becomes side-aware.

**Full prediction pipeline**:
```
NWP forecasts → OLS/XGB point estimate (μ_reg, σ_reg)
    → δ scaling (ensemble spread) → σ_scaled
    → Bayesian update (ERA5 prior) → μ_post, σ_post
    → Layer 1: σ_post × brier_multiplier → σ_calibrated
    → norm.cdf(boundaries, μ_post, σ_calibrated) → raw bucket_probs
    → Layer 2: pooled isotonic(raw_probs, city, lead) in live runtime today;
           side-specific rows remain persisted for analysis/future side-aware apply
           → calibrated bucket_probs
    → edge = calibrated_prob - market_prob
    → Kelly(edge, price) → size_usd
```

**Tracking**: `v2_signals.sigma_multiplier` column logs the multiplier used per signal. Pre-calibration signals have DEFAULT 1.0.

### Model Serving Architecture (V2)

| Concern          | V1 (Current)                               | V2 (Proposed)                                             |
| ---------------- | ------------------------------------------ | --------------------------------------------------------- |
| **Fit**          | Inline — refit every autoexec cycle (~30s) | Background trainer — refit every 6-12h, or on new actuals |
| **Predict**      | From DB (~200ms)                           | From cached coefficients in memory (<10ms)                |
| **State**        | `calibration_state` table (SQLite)         | Same + Redis cache for hot-path reads                     |
| **Coefficients** | Loaded from DB on every signal generation  | Loaded once, hot-reloaded on trainer publish              |

Background trainer publishes new coefficients → Redis → model server picks up without restart. Predict path never touches SQLite.

> TODO: Finalize trainer scheduling — timer-based (every 6-12h) or event-based (new actuals arrive)?

### OLS Per-Lead NWP Model Sets (updated 2026-04-01)

Per-lead separate regressions. Higher leads have fewer models (HRRR/GraphCast D-0 only).

**US cities (NYC, Dallas, Chicago, etc.):**

| Lead | Models | Key Models                                                                       | Residual Std (NYC) |
| ---- | ------ | -------------------------------------------------------------------------------- | ------------------ |
| D-0  | 12     | GFS, ECMWF, NBM, **HRRR**, ICON, GEM, UKMO, JMA, KMA, CMA, Arpege, **GraphCast** | 1.54°F             |
| D-1  | 11     | GFS, ECMWF, NBM, **HRRR**, ICON, GEM, UKMO, JMA, KMA, CMA, Arpege                | 2.23°F             |
| D-2  | 10     | GFS, ECMWF, NBM, ICON, GEM, UKMO, JMA, KMA, CMA, Arpege                          | 3.10°F             |
| D-3  | 10     | Same as D-2                                                                      | 3.29°F             |

**INTL cities (Shanghai, Tokyo, etc.):**

| Lead | Models | Residual Std (Shanghai)                                                     |
| ---- | ------ | --------------------------------------------------------------------------- |
| D-0  | 9-10   | GFS, ECMWF, ICON, GEM, UKMO, JMA, KMA, CMA, Arpege (+regional if available) | 0.65°C |
| D-1  | 9-10   | Same set                                                                    | 0.93°C |
| D-2  | 9-10   | Same (minus HRRR/GraphCast)                                                 | 1.11°C |

Regional models by location:
- icon_eu: Istanbul, Ankara, Moscow, Warsaw, Milan, Munich, Paris, London, Madrid
- metno_seamless: Istanbul, Moscow
- jma_msm: Tokyo, Shanghai (+ other APAC via spillover)
- gfs_graphcast025: US D-0 only (6 cities)

### XGBoost Model B — 35 Features (updated 2026-04-01)

Regional models (US + INTL trained separately). Quantile regression (q10/q50/q90).

**NWP forecasts (12 features):**
nwp_gfs, nwp_ecmwf, nwp_nbm, nwp_hrrr, nwp_icon, nwp_gem, nwp_ukmo, nwp_jma, nwp_kma, nwp_cma, nwp_arpege, nwp_graphcast

**Ensemble statistics (4):**
ens_mean, ens_std, ens_range, ens_count

**Temporal/spatial (6):**
lead_hours, lead_days, city_id, month, days_since_equinox, is_celsius

**Atmospheric (6):**
shortwave_radiation, sunshine_hours, precip_hours, wind_gust_mph, et0_mm, wind_dir_dominant

**Weather context (2):**
wind_max_mph, precip_sum_in

**Autoregressive / model quality (5):**
yesterday_actual, forecast_drift (D-1→D-0 cross-lead), avg_rolling_bias (7-day), max_abs_rolling_bias, bias_drift

**Training**: Weekly full (500 rounds Sunday), daily warm-start (250 rounds Mon-Sat + 500 fallback).
**Shadow mode**: Logs to xgb_signal_log, not traded directly. CQR wrapper for uncertainty.

### Planned: Conformal Prediction (MAPIE) — Adaptive Uncertainty

Current bucket probability computation uses a fixed `residual_std` per model, assuming errors
are normally distributed and uniform across conditions. This is inaccurate — model confidence
varies with ensemble spread, weather regime, lead time, and city.

**Conformal prediction** (via MAPIE library) wraps the existing OLS/XGB models and produces
per-prediction intervals calibrated on actual past errors in similar conditions. No distributional
assumptions needed. The interval width replaces the fixed `residual_std`, giving adaptive
bucket probabilities that are empirically calibrated.

```
Model predicts 50°F
  │
  ├─ Fixed std (current):  residual_std=2.3°F → P(48-49)=16.8% always
  │
  └─ Conformal (planned):  confident day → ±1.5°F → P(48-49)=24.2% → bigger bet
                            uncertain day → ±4.0°F → P(48-49)=9.8%  → smaller/no bet
```

Impact: fewer trades, higher PF, better Kelly sizing. MAE and hit rate unchanged (same
point predictions). See `docs/STRATEGY_NEXT.md` for full analysis and implementation plan.

---

## 10. Layer 4: Signal Engine

### Signal Types (Priority Order)

| Priority | Signal Type                  | Lead | Trigger                                                      | Edge Source                                           |
| -------- | ---------------------------- | ---- | ------------------------------------------------------------ | ----------------------------------------------------- |
| 1        | **Live Tracker**             | D-0  | Station obs confirms actual high                             | Confirmed outcome — near-zero model error             |
| 2        | **D-0 High-Confidence Play** | D-0  | Rapid-refresh model update (HRRR, JMA MSM, MET Norway, etc.) | Information speed — model knows before market adjusts |
| 3        | **Regular D-0**              | D-0  | Scheduled autoexec                                           | NWP bias correction + crowd mispricing                |
| 4        | **Regular D-1**              | D-1  | Scheduled autoexec                                           | Same, lower model confidence                          |
| 5        | **Regular D-2**              | D-2  | Scheduled autoexec                                           | Market most mispriced, primary entry point            |

### Three Edges Exploited

| Edge                    | Source                                                                                 | How We Exploit It                                                                      | Leads |
| ----------------------- | -------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------- | ----- |
| **NWP Bias Correction** | Raw models run cold (-2.1°F avg). Bayesian ensemble corrects to -0.19°F                | NO trades on cold-biased tail buckets. YES trades on warm-shifted mode                 | All   |
| **Information Speed**   | Rapid-refresh models (HRRR 1h, JMA MSM 3h, MET Norway 1h) update before market adjusts | D-0 high-confidence play: buy winning bucket at 15-30¢ before market adjusts to 60-90¢ | D-0   |
| **Crowd Mispricing**    | Market vol-fav hits 14%. Crowd overbets tails                                          | NO trades on overpriced tails (87% win rate). Systematic edge across all leads         | All   |

### D-0 Entry Thresholds

#### D-0 High-Confidence Play (Generalized — Not Just HRRR)

Replaces the V1 `hrrr_morning.py`. Works with **any city's rapid-refresh model**:

| City                                                  | Rapid-Refresh Model         | Update | Status                               |
| ----------------------------------------------------- | --------------------------- | ------ | ------------------------------------ |
| US (all 6)                                            | `ncep_hrrr_conus`           | 1h     | Active                               |
| Seoul                                                 | `jma_msm`                   | 3h     | Active (not wired into D-0 play yet) |
| Tokyo                                                 | `jma_msm`                   | 3h     | Active (not wired yet)               |
| London                                                | `metno_nordic`              | 1h     | Proposed — P1 priority               |
| Paris, Munich                                         | `dmi_harmonie_arome_europe` | 3h     | Proposed — P2                        |
| Tel Aviv, Ankara                                      | `dmi_harmonie_arome_europe` | 3h     | Proposed — P2, edge coverage         |
| Toronto, Lucknow, Buenos Aires, Sao Paulo, Wellington | —                           | —      | No rapid-refresh available           |

**Entry gates:**

| Gate                             | Threshold            | Rationale                                                               |
| -------------------------------- | -------------------- | ----------------------------------------------------------------------- |
| Top-bucket model probability     | **≥ 50%**            | Model must have a clear winner                                          |
| Gap to second bucket             | **≥ 10%**            | No unclear signals — top bucket must dominate                           |
| Edge (model prob − market price) | **≥ 5%**             | Enough room for fees + spread after half-Kelly                          |
| Ensemble spread                  | **< 2× mean_spread** | Models must broadly agree (δ would flatten probs anyway, but also skip) |
| Entry price (YES side)           | **≤ 50¢**            | Never overpay — if market already priced at 50¢+, edge is captured      |
| δ calibrated?                    | Preferred            | If δ on prior (0.15), reduce tier cap by 50%                            |

**Trading window per city** (in local time):

```python
RAPID_REFRESH_CONFIG = {
    "NYC":     {"model": "ncep_hrrr_conus",  "window_local": (8, 13)},   # 8am-1pm ET
    "Chicago": {"model": "ncep_hrrr_conus",  "window_local": (8, 13)},   # 8am-1pm CT
    "Seoul":   {"model": "jma_msm",          "window_local": (9, 14)},   # 9am-2pm KST
    "Tokyo":   {"model": "jma_msm",          "window_local": (9, 14)},   # 9am-2pm JST
    "London":  {"model": "metno_nordic",     "window_local": (9, 14)},   # 9am-2pm GMT (proposed)
    "Paris":   {"model": "dmi_harmonie_arome_europe", "window_local": (9, 14)},
    "Munich":  {"model": "dmi_harmonie_arome_europe", "window_local": (9, 14)},
    # Cities without rapid-refresh: no D-0 high-confidence play
}
```

#### D-0 Regular Signals (NO-side tail trades)

| Gate                         | Threshold                                                          |
| ---------------------------- | ------------------------------------------------------------------ |
| Edge                         | **≥ 8%** — market has mostly adjusted by D-0                       |
| Model probability for bucket | **≤ 5%** for NO trades — only sell against near-impossible buckets |
| Market price (YES side)      | **≥ 10¢** — don't sell against penny buckets (no liquidity)        |

#### D-1 / D-2 Regular Signals

| Lead | Min Edge | Role                                                              |
| ---- | -------- | ----------------------------------------------------------------- |
| D-2  | **3%**   | Primary entry — markets most mispriced, enter small               |
| D-1  | **5%**   | Adjustment — add to winners if edge improved, or let TP/SL manage |

### Signal Deduplication and Expiry

- **Dedup**: Check `positions` table before placing. V2 allows **add-ons** (see Section 18).
- **Expiry**: Signals older than 15 minutes are stale — market price may have moved.
- **Re-calc on price move**: If Polymarket websocket shows price moved >3¢ since signal generation, re-run model before executing.

### Historical Region-Aware Signal Routing (Strategy G)

This section is historical. Strategy G was part of the March V2/XGB design path, but current live posture is OLS INTL D-1 as anchor and XGB shadow-only. Use `docs/PF_1_5_MODEL_ONBOARDING.md` for current model promotion and live-sleeve policy.

Model selection is determined by city region. This was decided based on walk-forward backtest and dry-run P&L analysis (see `docs/STRATEGY_ANALYSIS_2026-03-20.md`).

| Region            | Cities                                        | Model   | Tiers             | Leads    | Rationale                                                                  |
| ----------------- | --------------------------------------------- | ------- | ----------------- | -------- | -------------------------------------------------------------------------- |
| **US**            | NYC, Chicago, Dallas, Miami, Atlanta, Seattle | OLS     | Lotto + Core only | D-0, D-1 | OLS PF 2.26 in US. XGB std (2.99 F) smears across narrow 2 F buckets.      |
| **International** | 19 other cities                               | XGBoost | All tiers         | D-0, D-1 | XGB PF 2.22 in INTL. 1 C buckets are wide enough for quantile-derived std. |

**Global policy changes:**
- **D-2 disabled globally** — negative or marginal edge at all leads > D-1.
- **OLS expensive tier killed globally** — PF 0.81, consistently -EV.
- **XGB expensive allowed for INTL only** — wider buckets tolerate the higher std.

---

## 11. Layer 5: Execution Layer (OMS)

> Full execution layer spec in `WAVE7_DESIGN.md` (Wave 7, tasks #30-#34).
> This section summarizes the API infrastructure and order flow.

### Polymarket API Infrastructure

```
┌─────────────────────────────────────────────────────────────────────┐
│                    POLYMARKET API STACK                              │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  CLOB REST API — https://clob.polymarket.com                        │
│  ├─ POST /order          → place order (GTC/FOK)                   │
│  ├─ GET  /orders         → list open orders + fill status          │
│  ├─ DELETE /order/{id}   → cancel order                            │
│  ├─ GET  /book           → order book depth (iceberg sizing)       │
│  └─ GET  /tick-size      → min tick per market                     │
│  SDK: py-clob-client (>=0.18)                                       │
│  Auth: HMAC signature (API key/secret/passphrase in Keychain)       │
│  V1 code: trading/executor.py, trading/fills.py, trading/risk.py    │
│                                                                     │
│  CLOB WebSocket — wss://ws-subscriptions-clob.polymarket.com        │
│  ├─ Market channel → real-time bid/ask/last + L2 depth (BUILT)     │
│  │   level=2 subscription: full book depth per token (#31b)        │
│  │   Events: book (snapshot), price_change (delta), best_bid_ask   │
│  └─ User channel   → fill/cancel events for our orders (Wave 7)   │
│  V2 code: v2/clob_ws.py (market channel)                            │
│                                                                     │
│  Data API — https://data-api.polymarket.com                         │
│  ├─ GET /positions       → token holdings + market value           │
│  └─ GET /balance         → USDC wallet balance                     │
│  V1 code: trading/data_api.py, trading/equity.py                    │
│                                                                     │
│  Gamma API — https://gamma-api.polymarket.com                       │
│  └─ GET /events          → market discovery (cities, tokens, dates) │
│  V1 code: collectors/market_collector.py, v2/collectors/market.py   │
│                                                                     │
│  Builder Relayer — https://relayer-v2.polymarket.com                 │
│  └─ redeemPositions()    → CTF redemption (winning tokens → USDC)  │
│  SDK: py-builder-relayer-client (>=0.0.1)                           │
│  CTF: 0x4D97DCd97eC945f40cF65F87097ACe5EA0476045                   │
│  V1 code: trading/redeem.py                                         │
│                                                                     │
│  Docs: https://docs.polymarket.com/api-reference/introduction       │
│  WS:   https://docs.polymarket.com/api-reference/wss/market         │
│  User: https://docs.polymarket.com/api-reference/wss/user           │
└─────────────────────────────────────────────────────────────────────┘
```

### V2 OMS Order Flow (Wave 7)

```
Signal Engine (v2/signal_engine.py)
  → Model registry routing (OLS live anchor, XGB shadow unless promoted)
  → Risk gate (#33): loss cap, positions, budget, spread, dedup, staleness
  → OMS (#30): NEW state, trace chain (signal → order → fill → position)
  → Execution algo (#31): AggressiveTaker / Limit / Passive / Iceberg
  → Book depth (#31b): L2 order book from WebSocket → depth-aware sizing + dry fill sim
  → Exchange adapter: post_order() via CLOB REST API
  → Fill detection: WSS User Channel (real-time) or GET /orders (polling fallback)
  → Position manager (#32): hybrid exit (hold + selective trailing TP)
  → Resolution: Polymarket WS market_resolved (primary) → WU daily temps (fallback)
  → P&L feeds effective_bankroll() (compounding) → redeem via Builder Relayer
```

### Execution Modes

| Mode   | Behavior                                                              |
| ------ | --------------------------------------------------------------------- |
| `dry`  | Full pipeline, skip `post_order()` — same state machine, same logging |
| `live` | Full pipeline, place real CLOB orders                                 |

### Key Config (Wave 7)

| Parameter             | Value                                            | Source                                     |
| --------------------- | ------------------------------------------------ | ------------------------------------------ |
| Current model posture | OLS live anchor; XGB shadow-only unless promoted | `v2/model_registry.py` and governance docs |
| Max lead              | D-0 + D-1 only                                   | `MAX_LEAD_HOURS = 36`                      |
| Portfolio cap         | 80% of effective equity                          | `MAX_PORTFOLIO_EXPOSURE = 0.80`            |
| Max positions         | 80                                               | `MAX_OPEN_POSITIONS = 80`                  |
| Daily loss cap        | -$500                                            | `DAILY_LOSS_CAP = -500`                    |
| Compounding           | On                                               | `COMPOUNDING = True`                       |
| Exit strategy         | Hybrid (hold + selective trail)                  | `EXIT_RULES` config                        |

---

## 12. Layer 6: Risk & Position Management

### Exit Strategy — Hybrid (Trailing TP + Hold) (updated 2026-03-26)

Core design: **trailing TP on nearly all positions**. V1 simulation (882 orders, 18 dates):
TP 3x = +$77,850 vs hold +$19,966. PF 1.74 → 8.57, Sharpe 0.87 → 2.27, Max DD $4,486 → $547.

| Segment           | Condition                       | Strategy           | Activation  | Pullback      | Action             |
| ----------------- | ------------------------------- | ------------------ | ----------- | ------------- | ------------------ |
| `yes_lotto`       | YES, <10¢ any bucket            | Trailing TP        | 3× entry    | 15% from peak | Sell 75%, hold 25% |
| `yes_edge_5_plus` | YES, edge ≥5%                   | Trailing TP        | 2× entry    | 15% from peak | Sell 75%, hold 25% |
| `no_core`         | NO, 10-50¢                      | Trailing TP config | 1.5× entry  | 15% from peak | Shadow/hold live   |
| `no_mid`          | NO, 50-70¢                      | Trailing TP        | 1.05× entry | 15% from peak | Sell 75%, hold 25% |
| `no_expensive`    | NO, ≥70¢                        | Trailing TP config | 1.2× entry  | 15% from peak | Shadow/hold live   |
| Everything else   | YES <5% edge non-lotto, NO <10¢ | Hold               | —           | —             | Hold to $1 or $0   |

Live tracked SELLs currently route only for INTL `yes_lotto`, `yes_edge_5_plus`, and `no_mid`. US TP plus NO `no_core` / `no_expensive` remain shadow-only.

Stop-loss: **DISABLED on all segments**. Shallow SL (<50%) kills 82% of winners. Deep SL (80%)
fires too late at 5-min check frequency (exits at 0¢ not 14¢). No SL variant is positive on
binary weather markets.

### Real-Time ExitMonitor (NEW, 2026-03-26)

```
WebSocket (sub-second)          ExitMonitor              Lifecycle Loop (60s fallback)
    │                               │                          │
    ▼                               ▼                          ▼
clob_ws._handle_price_changes   asyncio.Queue (1000)     pm:market snapshots (3min)
    │                               │                          │
    │── writes BBO to Redis         │                          │
    │── calls on_price_update() ────┘                          │
    │                                                          │
    ▼                               ▼                          ▼
pm:prices:{token_id}         _exit_worker()              check_trailing_exits(price_map)
  best_bid, best_ask           │                         check_price_resolution(price_map)
  TTL: 120s                    │── reverse lookup:
                               │   token_id → positions
                               │── check_single_trailing(pos_id, yes_price)
                               │── check_single_price_resolution(pos_id, yes_price)
                               │── debounce: 5s per position
                               │── coalesce: latest price per token
                               │
                               ▼
                           SQLite UPDATE (with AND status='open' race guard)
```

**ExitMonitor** (`v2/exit_monitor.py`) is the primary real-time exit path. The lifecycle loop
(now 60s, was 300s) serves as the fallback when WebSocket disconnects. Both paths are
independently safe — the `AND status = 'open'` guard prevents double-processing.

### Running Max Guard — Pillar 1 (2026-04-12, SHADOW)

Probabilistic guard for NO positions. Uses empirical exceedance model to decide
whether to exit before binary resolution.

```
ExceedanceModel (v2/running_max_model.py)
  │ Precomputed: delta = WU_max - running_max_at_hour per (city, 3h bucket)
  │ 44 cities, 796 city-dates, 0.5s load
  │
  ├── p_bucket_hit(rm, lo, hi, city, hour)
  │     Returns P(WU_max ∈ [lo, hi]) from empirical delta distribution
  │
  └── guard_start_hour(city)
        Per-city earliest hour guard should run (delta std < 1 bucket width)
        °F cities: typically 15h. °C: 12-18h. Hard floor: 12h.

ExitMonitor._exit_worker
  │ On each price update for NO positions:
  ├── Read pm:obs:{city} from Redis (sync, worker thread)
  ├── Compute p_bucket_hit from ExceedanceModel
  ├── exit_ev = (1 - yes_best_ask) - slippage - entry_price
  ├── hold_ev = (1-p_hit)×(1-entry) - p_hit×entry
  └── Fire when: exit_ev > hold_ev + 0.030 margin
        GUARD_SHADOW=True → log only, no sells
        GUARD_SHADOW=False → execute_guard_exit (not yet built)
```

**Frozen spec**: entry >= 60c, floor hour >= 12h, EV margin 0.030, full exits only.
**Backtest**: +$330 delta, b/c 3.91, 67% active-date stability (need 70% OOS for live).
**Cities below 20 dates**: forced to °F/°C regime fallback (23 cities currently).

### HRRR Watcher (#68, 2026-03-27)

```
HrrrWatcher (v2/hrrr_watcher.py)          Signal Engine
    │                                          │
    ├── Sleeps until HH:35 UTC                 │
    ├── Polls HRRR for 11 US cities (20s)      │
    ├── Compares vs Redis cached value          │
    ├── If delta >= 1.5F:                       │
    │     ├── Update Redis pm:hrrr:{city}:{date}│
    │     └── Publish 'hrrr_update' event ─────→│
    │                                           ├── 30s debounce (priority)
    ├── Silent HH:55 → HH+1:35                 ├── Full bucket re-evaluation
    └── Active 12-23 UTC only                   ├── Position re-evaluation
                                                └── Log invalidated positions
```

**HrrrWatcher** is a dedicated fast-poller separate from the smart poller. It runs as a
supervised asyncio task in v2/main.py with auto-restart. The regular forecast collector
(5-min cadence) continues as a safety net. 660 req/hour during active window (0.15% of
Professional tier monthly limit).

### Running Max D-0 Signal (#67, 2026-03-27)

Enhances the existing intraday signal pipeline (`_generate_intraday_signals`) with:
- **METAR-WU bias correction**: per-city correction applied to running max before narrowing
- **Alpha gate**: skip observation blend when alpha > 0.7 (morning = forecast-only)
- **Alpha-gated sizing**: 1.5x afternoon, 0.5x morning, 1.0x blended zone
- **Dual logging**: `narrowed_edge` and `original_edge` on every signal for 7-day A/B
- **METAR staleness**: skip narrowing if last obs > 30 min old

Helpers in `utils.py`: `correct_metar_bias()`, `alpha_sizing_multiplier()`, `parse_short_bucket()`

### Position Resolution — Multi-Source Priority

Positions resolve through a priority chain. The fastest available source wins.
Modular design — additional sources (e.g., Kalshi/NWS) plug into the same interface.

```
Polymarket CLOB WebSocket                    WU Daily API
  │                                            │
  │  market_resolved event                     │  08:00 UTC daily collection
  │  {condition_id, winning_asset_id}          │  {city, date, max_temp}
  │                                            │
  ▼                                            ▼
clob_ws._handle_market_resolved()         wu_collector (scheduler)
  │                                            │
  │  writes to Redis                           │  writes to SQLite
  │  pm:resolved:{condition_id}                │  wu_daily table
  │  {winning_token_id, outcome, ts}           │
  │                                            │
  └──────────────┐    ┌────────────────────────┘
                 │    │
                 ▼    ▼
    Position Lifecycle Loop (every 5 min)
      │
      │  _fetch_polymarket_resolutions()  ← scan Redis pm:resolved:*
      │
      ▼
    resolve_expired_positions(pm_resolutions)
      │
      ├─ Source 1: POLYMARKET WebSocket (fastest — minutes after settlement)
      │   Match position's condition_id + clob_token_id
      │   to pm_resolutions[condition_id].winning_token_id
      │   → won = (our_token == winning_token)
      │
      ├─ Source 1.5: MARKET SNAPSHOT (dry-run primary — works without WebSocket)
      │   Query market_snapshots for winning bucket (YES price ≥97¢)
      │   Compare position bucket to winning bucket
      │   → won = (our_bucket == winner) for YES, opposite for NO
      │   Resolves BOTH winners and losers in one pass
      │
      ├─ Source 2: WU DAILY (fallback — next day ~08:00 UTC)
      │   Query wu_daily.max_temp (native units) via station lookup
      │   Compare to bucket via _check_bucket_match()
      │   → won = temp_in_bucket (YES) or not_in_bucket (NO)
      │
      └─ Neither available → skip, retry next cycle

      resolution_source tracked per position: "polymarket" | "wu"

      Future: "kalshi" | "nws" sources plug into same pm_resolutions dict
```

### Position Lifecycle

```
OPEN  ──────────────────────────────────────────── CLOSED
  │                                                   ▲
  │  Trailing TP check (every 5 min):                 │
  │    price ≥ entry × activation → ACTIVATED         │
  │    price ≤ peak × (1 - pullback) → SELL 75%  ────┘
  │    remaining 25% → converts to hold               │
  │                                                   │
  │  Resolution check (every 5 min):                  │
  │    Polymarket resolved? → close at $1/$0  ────────┘
  │    WU actual available? → close at $1/$0  ────────┘
```

### Risk Gate — Pre-Trade Checks (#33)

| Check              | Threshold                        | Action            | Scoped to Mode             |
| ------------------ | -------------------------------- | ----------------- | -------------------------- |
| Daily loss cap     | -20% of effective bankroll       | Hard block        | Yes (dry/live independent) |
| Max open positions | 150                              | Hard block        | Yes                        |
| Bid/ask spread     | >10% hard block, 5-10% half size | Continuous        | —                          |
| Stale data         | >300s                            | Hard block        | —                          |
| Ensemble spread    | 3-15°F sweet spot                | Continuous sizing | —                          |

All checks run from Redis (<1ms). Rejections logged as WARNING with values.
Daily loss cap and position count scoped to `mode` — dry and live are independent.

---

## 13. Layer 7: Observability

> TODO: Flesh out in next iteration. Key topics:
> - Structured logging format
> - Prometheus metric definitions
> - Grafana dashboard layouts
> - Alert thresholds and channels
> - Trace ID propagation

---

## 13b. External Data Sources & Model Training Pipeline

> **Last updated**: 2026-04-03

### Data Sources

| Source                     | API/Endpoint                       | What It Provides                                   | Used By                                 | Rate Limit        |
| -------------------------- | ---------------------------------- | -------------------------------------------------- | --------------------------------------- | ----------------- |
| **Open-Meteo Forecast**    | `api.open-meteo.com`               | NWP model predictions (12 models, daily high temp) | OLS + XGB training features             | 5M/month (paid)   |
| **Open-Meteo Archive**     | `archive-api.open-meteo.com`       | ERA5 reanalysis (1960–2024, daily high temp)       | OLS climatological prior                | 5M/month (paid)   |
| **Open-Meteo Historical**  | `previous-runs-api.open-meteo.com` | Historical NWP forecasts (backfill)                | NWP backfill (92-day lookback)          | 5M/month (paid)   |
| **Open-Meteo Atmospheric** | `api.open-meteo.com`               | Radiation, sunshine, precip, wind, ET0             | XGB atmospheric features                | 5M/month (paid)   |
| **Weather Underground**    | `api.weather.com/v2`               | Daily max temp (actuals, resolution source)        | Training target + Polymarket resolution | ~1,500/day        |
| **METAR**                  | `aviationweather.gov`              | Hourly obs, all 38 cities via ICAO                 | V2 intraday running max (D-0 signals)   | Generous          |
| **IEM (Iowa Mesonet)**     | `mesonet.agron.iastate.edu`        | US ASOS hourly obs (11 US cities)                  | V2 station collector (US supplement)    | Generous          |
| **Open-Meteo Current**     | `api.open-meteo.com/v1/forecast`   | INTL hourly obs (current weather)                  | V2 station collector (INTL fallback)    | 5M/month (paid)   |
| **NOAA/NCEI**              | `ncei.noaa.gov`                    | NWS daily summaries (GHCND)                        | Kalshi resolution source (K1)           | Free, 5-7 day lag |
| **Polymarket**             | CLOB WebSocket + Gamma API         | Market prices, order book, token IDs, resolutions  | Signal engine, BBO, trading             | No limit          |

### What Each Model Trains On

#### OLS (BayesianTempModel)

```
Features:  12 NWP model forecasts (Open-Meteo)
           + sin/cos seasonal terms (day-of-year)
           + lead-time interaction terms (β·f + γ·f·L)
Target:    WU daily max temp (Weather Underground API)
Prior:     ERA5 climatology (Open-Meteo Archive, 65 years)
Bias:      Pre-regression debiasing (decay-weighted, per model per lead)
           + Post-prediction rolling bias (7-21 day adaptive window)
Fit:       Ridge regression with exponential decay sample weights (half-life 14 days)
Calibration: Per-bucket isotonic regression (v2/bucket_calibrator.py)
Retrain:   Every 6 hours (v2/model_trainer.py)
```

#### XGB (XGBoostTempModel)

```
Features (37):
  - 12 NWP forecasts (Open-Meteo)
  - 4 ensemble stats (mean, std, range, count)
  - 2 lead (hours, days)
  - 1 city ID (encoded integer)
  - 5 seasonality (month, days_since_equinox, is_celsius, sin_doy, cos_doy)
  - 2 weather (wind, precip — Open-Meteo)
  - 6 atmospheric (shortwave, sunshine, precip_hours, wind_gust, ET0, wind_dir — Open-Meteo)
  - 5 DB-derived (yesterday_actual, forecast_drift, avg/max rolling bias, bias_drift)
Target:    WU daily max temp (Weather Underground API)
Prior:     ERA5 climatology (same as OLS)
Fit:       XGBoost quantile regression (q10, q50, q90) — regional US + INTL models
CQR:       Conformalized Quantile Regression (sizing: adj < 0.5 → 0.5x on INTL NO)
Retrain:   Weekly full (Sunday), daily warm-start (Mon-Sat)
```

### Calibration & Sizing Layers

#### Isotonic Calibration (OLS)

Replaces conformal OLS (removed Apr 3). Per-bucket probability calibration via `sklearn.IsotonicRegression`.

- **What it does**: Maps raw OLS bucket_probs → calibrated probs using historical (our_prob, actually_hit) pairs
- **Where**: Applied in `ModelServer.predict()` — every OLS signal uses calibrated probs
- **Scope**: Per (city, lead_hours), 69 pairs calibrated
- **Retrains**: Every 6h in trainer loop
- **Code**: `v2/bucket_calibrator.py`

#### CQR Binary Sizing (XGB)

Conformalized Quantile Regression on XGB's q10/q50/q90 predictions. Controls position sizing for INTL NO trades.

```
OLD (3 bands, removed Apr 3):        NEW (binary, active):
  tight  (adj < 0.5)  PF 0.81         caution (adj < 0.5) → 0.5x size
  medium (adj 0.5-1.0) PF 1.88         go      (adj ≥ 0.5) → 1.0x size
  wide   (adj ≥ 1.0)  EMPTY           (removed — all adjustments < 1.0)
```

- **What it does**: XGB produces quantile predictions → MAPIE CQR computes adjustment → if adjustment < 0.5, XGB is overconfident → reduce position size to 0.5x
- **Where**: Historically applied in `signal_engine.py` after `predict_xgb()` for INTL NO sizing. Current XGB posture is shadow-only unless governance promotes a slice.
- **Significance**: p=0.022 (Welch t-test), go band PF 1.26 vs caution PF 1.04
- **Code**: `v2/conformal.py` (ConformalXGBWrapper), `v2/signal_engine.py` (sizing logic)

### Intraday Observation Sources (D-0 running max)

| Source                      | Cities         | Update Freq | Used For                               |
| --------------------------- | -------------- | ----------- | -------------------------------------- |
| METAR (aviationweather.gov) | All 38 cities  | ~2 min      | Running max temp, D-0 signal narrowing |
| IEM ASOS                    | 11 US cities   | ~5 min      | Supplement to METAR (US only)          |
| Open-Meteo Current          | 27 INTL cities | ~15 min     | Fallback when METAR unavailable        |

### Data Backfill Status (2026-04-03)

| Data          | Status      | Coverage                                             | Bottleneck                          |
| ------------- | ----------- | ---------------------------------------------------- | ----------------------------------- |
| NWP forecasts | Backfilling | 14/38 cities have 460 days, 24 cities have ~120 days | Open-Meteo (running now, ~2 hours)  |
| WU daily      | Backfilling | 1/38 full year (Shanghai), rest ~100 days            | WU API rate limit (~7 days for all) |
| ERA5          | Complete    | 65 years, all cities                                 | —                                   |
| Atmospheric   | ~79%        | Some new cities low                                  | Open-Meteo (fast)                   |

---

## 14. NWP Model Inventory

### Model Reference Table

All models served via Open-Meteo unified API. Times in UTC.

#### Global Models (available for all 25 cities)

| Model ID            | Provider     | Resolution | Range   | Update Freq | Run Times (UTC) | Avail Delay |
| ------------------- | ------------ | ---------- | ------- | ----------- | --------------- | ----------- |
| `gfs_seamless`      | NOAA         | 25 km      | 16 days | 6h          | 00, 06, 12, 18  | +3.5h       |
| `ecmwf_ifs025`      | ECMWF        | 25 km      | 10 days | 6h          | 00, 06, 12, 18  | +5h         |
| `icon_seamless`     | DWD          | 11 km      | 7 days  | 6h          | 00, 06, 12, 18  | +3h         |
| `gem_seamless`      | CMC          | 25 km      | 10 days | 12h         | 00, 12          | +5h         |
| `ukmo_seamless`     | UK Met       | 10 km      | 7 days  | 6h          | 00, 06, 12, 18  | +5h         |
| `jma_seamless`      | JMA          | 20 km      | 11 days | 6h          | 00, 06, 12, 18  | +4h         |
| `kma_seamless`      | KMA          | 12 km      | 12 days | 6h          | 00, 06, 12, 18  | +5h         |
| `cma_grapes_global` | CMA          | 15 km      | 10 days | 6h          | 00, 06, 12, 18  | +5h         |
| `arpege_seamless`   | Meteo-France | 11 km      | 4 days  | 6h          | 00, 06, 12, 18  | +4h         |

#### US-Only Models (6 US cities: NYC, Chicago, Dallas, Miami, Atlanta, Seattle)

| Model ID          | Provider  | Resolution | Range   | Update Freq | Run Times (UTC) | Avail Delay |
| ----------------- | --------- | ---------- | ------- | ----------- | --------------- | ----------- |
| `ncep_nbm_conus`  | NOAA NBM  | 2.5 km     | 10 days | **1h**      | Every hour      | +1.5h       |
| `ncep_hrrr_conus` | NOAA HRRR | 3 km       | 48h     | **1h**      | Every hour      | +1h         |

#### Regional Models (select cities)

| Model ID                     | Provider     | Resolution | Range  | Update Freq | Run Times (UTC)                | Avail Delay | Cities                |
| ---------------------------- | ------------ | ---------- | ------ | ----------- | ------------------------------ | ----------- | --------------------- |
| `gem_regional`               | CMC          | 10 km      | 3 days | 12h         | 00, 12                         | +4h         | Toronto               |
| `gem_hrdps_continental`      | CMC          | 2.5 km     | 48h    | 6h          | 00, 06, 12, 18                 | +3h         | Toronto               |
| `ukmo_ukv`                   | UK Met       | 2 km       | 5 days | 6h          | 03, 09, 15, 21                 | +3h         | London                |
| `icon_eu`                    | DWD          | 7 km       | 5 days | 6h          | 00, 06, 12, 18                 | +2h         | London, Paris, Munich |
| `icon_d2`                    | DWD          | 2 km       | 48h    | 6h          | 00, 06, 12, 18                 | +2h         | Munich                |
| `arome_seamless`             | Meteo-France | 1.3 km     | 48h    | 6h          | 00, 06, 12, 18                 | +3h         | Paris                 |
| `knmi_harmonie_arome_europe` | KNMI         | 2 km       | 60h    | 6h          | 00, 06, 12, 18                 | +3h         | London, Paris, Munich |
| `kma_ldps`                   | KMA          | 1.5 km     | 36h    | 6h          | 00, 06, 12, 18                 | +3h         | Seoul                 |
| `jma_msm`                    | JMA          | 5 km       | 39h    | 6h          | 00, 03, 06, 09, 12, 15, 18, 21 | +2h         | Seoul, Tokyo          |

#### Ensemble Models (spread/uncertainty)

| Model ID        | Members | Resolution | Used For          |
| --------------- | ------- | ---------- | ----------------- |
| `gfs_seamless`  | 31      | 25 km      | δ (sigma scaling) |
| `ecmwf_ifs025`  | 51      | 25 km      | δ (sigma scaling) |
| `icon_seamless` | 40      | 26 km      | δ (sigma scaling) |

---

### Per-City Model Inventory

Each city table shows: **current models** (V1, actively collecting) and **proposed additions** (V2, to be added). The `Type` column indicates: G = Global, US = US-only, R = Regional, E = Ensemble, AI = AI model.

#### NYC (New York)

Station: KLGA | Lat: 40.77 | Lon: -73.87 | TZ: America/New_York

| #   | Model ID             | Type | Resolution | Range | Update | Status      |
| --- | -------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1   | `gfs_seamless`       | G    | 25 km      | 16d   | 6h     | **Current** |
| 2   | `ecmwf_ifs025`       | G    | 25 km      | 10d   | 6h     | **Current** |
| 3   | `icon_seamless`      | G    | 11 km      | 7d    | 6h     | **Current** |
| 4   | `gem_seamless`       | G    | 25 km      | 10d   | 12h    | **Current** |
| 5   | `ukmo_seamless`      | G    | 10 km      | 7d    | 6h     | **Current** |
| 6   | `jma_seamless`       | G    | 20 km      | 11d   | 6h     | **Current** |
| 7   | `kma_seamless`       | G    | 12 km      | 12d   | 6h     | **Current** |
| 8   | `cma_grapes_global`  | G    | 15 km      | 10d   | 6h     | **Current** |
| 9   | `arpege_seamless`    | G    | 11 km      | 4d    | 6h     | **Current** |
| 10  | `ncep_nbm_conus`     | US   | 2.5 km     | 10d   | 1h     | **Current** |
| 11  | `ncep_hrrr_conus`    | US   | 3 km       | 48h   | 1h     | **Current** |
| 12  | `ncep_nam_us_conus`  | US   | 3 km       | 60h   | 6h     | Proposed    |
| 13  | `ecmwf_ifs_hres_9km` | G    | 9 km       | 10d   | 6h     | Proposed    |
| 14  | `ecmwf_aifs_025`     | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 15  | `ncep_gfs_graphcast` | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 11 models** → **V2: 15 models** (+4: NAM, ECMWF 9km, AIFS, GraphCast)

#### Chicago

Station: KORD | Lat: 41.97 | Lon: -87.91 | TZ: America/Chicago

Same as NYC (identical model set). **V1: 11** → **V2: 15**

#### Dallas

Station: KDFW | Lat: 32.90 | Lon: -97.04 | TZ: America/Chicago

Same as NYC (identical model set). **V1: 11** → **V2: 15**

#### Miami

Station: KMIA | Lat: 25.80 | Lon: -80.29 | TZ: America/New_York

Same as NYC (identical model set). **V1: 11** → **V2: 15**

#### Atlanta

Station: KATL | Lat: 33.64 | Lon: -84.43 | TZ: America/New_York

Same as NYC (identical model set). **V1: 11** → **V2: 15**

#### Seattle

Station: KSEA | Lat: 47.45 | Lon: -122.31 | TZ: America/Los_Angeles

| #    | Model ID             | Type | Resolution | Range | Update | Status      |
| ---- | -------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-11 | *(same as NYC)*      | —    | —          | —     | —      | **Current** |
| 12   | `ncep_nam_us_conus`  | US   | 3 km       | 60h   | 6h     | Proposed    |
| 13   | `gem_hrdps_west`     | R    | 2.5 km     | 48h   | 12h    | Proposed    |
| 14   | `ecmwf_ifs_hres_9km` | G    | 9 km       | 10d   | 6h     | Proposed    |
| 15   | `ecmwf_aifs_025`     | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 16   | `ncep_gfs_graphcast` | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 11** → **V2: 16** (+5: NAM, GEM HRDPS West, ECMWF 9km, AIFS, GraphCast)

#### Toronto

Station: CYYZ | Lat: 43.68 | Lon: -79.62 | TZ: America/Toronto

| #   | Model ID                | Type | Resolution | Range | Update | Status      |
| --- | ----------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*     | G    | —          | —     | —      | **Current** |
| 10  | `ncep_nbm_conus`        | US   | 2.5 km     | 10d   | 1h     | **Current** |
| 11  | `gem_regional`          | R    | 10 km      | 3d    | 12h    | **Current** |
| 12  | `gem_hrdps_continental` | R    | 2.5 km     | 48h   | 6h     | **Current** |
| 13  | `ncep_nam_us_conus`     | US   | 3 km       | 60h   | 6h     | Proposed    |
| 14  | `ecmwf_ifs_hres_9km`    | G    | 9 km       | 10d   | 6h     | Proposed    |
| 15  | `ecmwf_aifs_025`        | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 16  | `ncep_gfs_graphcast`    | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 12** → **V2: 16** (+4: NAM, ECMWF 9km, AIFS, GraphCast)

Note: Toronto is close enough to the US border to benefit from HRRR spillover but doesn't currently collect it. NAM covers it better.

#### London

Station: EGLL | Lat: 51.47 | Lon: -0.45 | TZ: Europe/London

| #   | Model ID                     | Type | Resolution | Range | Update | Status      |
| --- | ---------------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*          | G    | —          | —     | —      | **Current** |
| 10  | `icon_eu`                    | R    | 7 km       | 5d    | 6h     | **Current** |
| 11  | `ukmo_ukv`                   | R    | 2 km       | 5d    | 6h     | **Current** |
| 12  | `knmi_harmonie_arome_europe` | R    | 2 km       | 60h   | 6h     | **Current** |
| 13  | `ukmo_uk_2km`                | R    | 2 km       | 5d    | 6h     | Proposed    |
| 14  | `metno_nordic`               | R    | 2.5 km     | 69h   | **1h** | Proposed    |
| 15  | `dmi_harmonie_arome_europe`  | R    | 2 km       | 60h   | **3h** | Proposed    |
| 16  | `ecmwf_ifs_hres_9km`         | G    | 9 km       | 10d   | 6h     | Proposed    |
| 17  | `ecmwf_aifs_025`             | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 18  | `ncep_gfs_graphcast`         | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 12** → **V2: 18** (+6). London is the **best-covered European city** — 3 current regional models plus 2 proposed rapid-refresh. MET Norway Nordic updates hourly, making it London's "HRRR equivalent".

#### Paris

Station: LFPG | Lat: 49.01 | Lon: 2.55 | TZ: Europe/Paris

| #   | Model ID                      | Type | Resolution | Range | Update | Status      |
| --- | ----------------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*           | G    | —          | —     | —      | **Current** |
| 10  | `icon_eu`                     | R    | 7 km       | 5d    | 6h     | **Current** |
| 11  | `arome_seamless`              | R    | 1.3 km     | 48h   | 6h     | **Current** |
| 12  | `knmi_harmonie_arome_europe`  | R    | 2 km       | 60h   | 6h     | **Current** |
| 13  | `meteofrance_arome_france_hd` | R    | 1.3 km     | 48h   | 6h     | Proposed    |
| 14  | `dmi_harmonie_arome_europe`   | R    | 2 km       | 60h   | **3h** | Proposed    |
| 15  | `meteoswiss_icon_ch1`         | R    | **1 km**   | 33h   | **3h** | Proposed    |
| 16  | `ecmwf_ifs_hres_9km`          | G    | 9 km       | 10d   | 6h     | Proposed    |
| 17  | `ecmwf_aifs_025`              | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 18  | `ncep_gfs_graphcast`          | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 12** → **V2: 18** (+6). Paris has the finest resolution available: AROME HD and MeteoSwiss ICON-CH at 1-1.3 km.

#### Munich

Station: EDDM | Lat: 48.35 | Lon: 11.78 | TZ: Europe/Berlin

| #   | Model ID                     | Type | Resolution | Range | Update | Status      |
| --- | ---------------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*          | G    | —          | —     | —      | **Current** |
| 10  | `icon_eu`                    | R    | 7 km       | 5d    | 6h     | **Current** |
| 11  | `icon_d2`                    | R    | 2 km       | 48h   | 6h     | **Current** |
| 12  | `knmi_harmonie_arome_europe` | R    | 2 km       | 60h   | 6h     | **Current** |
| 13  | `dmi_harmonie_arome_europe`  | R    | 2 km       | 60h   | **3h** | Proposed    |
| 14  | `meteoswiss_icon_ch1`        | R    | **1 km**   | 33h   | **3h** | Proposed    |
| 15  | `ecmwf_ifs_hres_9km`         | G    | 9 km       | 10d   | 6h     | Proposed    |
| 16  | `ecmwf_aifs_025`             | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 17  | `ncep_gfs_graphcast`         | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 12** → **V2: 17** (+5). Munich has the best Alpine coverage via MeteoSwiss 1km and ICON-D2 2km.

#### Seoul

Station: RKSS | Lat: 37.56 | Lon: 126.79 | TZ: Asia/Seoul

| #   | Model ID             | Type | Resolution | Range | Update | Status      |
| --- | -------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*  | G    | —          | —     | —      | **Current** |
| 10  | `kma_ldps`           | R    | 1.5 km     | 36h   | 6h     | **Current** |
| 11  | `jma_msm`            | R    | 5 km       | 39h   | 3h     | **Current** |
| 12  | `ecmwf_ifs_hres_9km` | G    | 9 km       | 10d   | 6h     | Proposed    |
| 13  | `ecmwf_aifs_025`     | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 14  | `ncep_gfs_graphcast` | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 11** → **V2: 14** (+3). Seoul benefits from both Korean (KMA LDPS 1.5km) and Japanese (JMA MSM 5km, 3h updates) regional models.

#### Tokyo

Station: RJTT | Lat: 35.55 | Lon: 139.78 | TZ: Asia/Tokyo

| #   | Model ID             | Type | Resolution | Range | Update | Status      |
| --- | -------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*  | G    | —          | —     | —      | **Current** |
| 10  | `jma_msm`            | R    | 5 km       | 39h   | 3h     | **Current** |
| 11  | `ecmwf_ifs_hres_9km` | G    | 9 km       | 10d   | 6h     | Proposed    |
| 12  | `ecmwf_aifs_025`     | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 13  | `ncep_gfs_graphcast` | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 10** → **V2: 13** (+3). Only 1 regional model (JMA MSM). Could benefit from KMA LDPS if coverage extends to Japan.

#### Tel Aviv

Station: LLBG | Lat: 32.01 | Lon: 34.89 | TZ: Asia/Jerusalem

| #   | Model ID                    | Type | Resolution | Range | Update | Status      |
| --- | --------------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*         | G    | —          | —     | —      | **Current** |
| 10  | `icon_eu`                   | R    | 7 km       | 5d    | 6h     | Proposed    |
| 11  | `dmi_harmonie_arome_europe` | R    | 2 km       | 60h   | **3h** | Proposed    |
| 12  | `ecmwf_ifs_hres_9km`        | G    | 9 km       | 10d   | 6h     | Proposed    |
| 13  | `ecmwf_aifs_025`            | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 14  | `ncep_gfs_graphcast`        | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 9** → **V2: 14** (+5). Currently **zero regional models** — only globals at 10-25km. ICON-EU and DMI AROME would be the first regional coverage. Tel Aviv sits at the eastern edge of European model domains, so coverage may be partial — needs verification.

#### Ankara

Station: LTAC | Lat: 40.13 | Lon: 33.00 | TZ: Europe/Istanbul

Same proposed additions as Tel Aviv. **V1: 9** → **V2: 14** (+5). Similar geographic constraints — edge of European regional model domains.

#### Lucknow

Station: VILK | Lat: 26.76 | Lon: 80.89 | TZ: Asia/Kolkata

| #   | Model ID             | Type | Resolution | Range | Update | Status      |
| --- | -------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*  | G    | —          | —     | —      | **Current** |
| 10  | `ecmwf_ifs_hres_9km` | G    | 9 km       | 10d   | 6h     | Proposed    |
| 11  | `ecmwf_aifs_025`     | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 12  | `ncep_gfs_graphcast` | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 9** → **V2: 12** (+3). **Zero regional models available.** No high-resolution model covers the Indian subcontinent on Open-Meteo. Lucknow relies entirely on global models (best: ICON 11km). This is a coverage gap — prediction accuracy will be lower than cities with regional models.

#### Buenos Aires

Station: SAEZ | Lat: -34.82 | Lon: -58.54 | TZ: America/Argentina/Buenos_Aires

| #   | Model ID             | Type | Resolution | Range | Update | Status      |
| --- | -------------------- | ---- | ---------- | ----- | ------ | ----------- |
| 1-9 | *(9 global models)*  | G    | —          | —     | —      | **Current** |
| 10  | `bom_access_global`  | G    | 12 km      | 10d   | 12h    | Proposed    |
| 11  | `ecmwf_ifs_hres_9km` | G    | 9 km       | 10d   | 6h     | Proposed    |
| 12  | `ecmwf_aifs_025`     | AI   | 25 km      | 10d   | 6h     | Proposed    |
| 13  | `ncep_gfs_graphcast` | AI   | 25 km      | 10d   | 6h     | Proposed    |

**V1: 9** → **V2: 13** (+4). **Zero regional models.** BOM ACCESS is the closest to a southern hemisphere upgrade. ECMWF 9km provides the best resolution available.

#### Sao Paulo

Station: SBGR | Lat: -23.44 | Lon: -46.47 | TZ: America/Sao_Paulo

Same as Buenos Aires. **V1: 9** → **V2: 13** (+4). Same southern hemisphere coverage gap.

#### Wellington

Station: NZWN | Lat: -41.33 | Lon: 174.80 | TZ: Pacific/Auckland

Same as Buenos Aires. **V1: 9** → **V2: 13** (+4). BOM ACCESS has its best coverage near New Zealand/Australia.

---

### Summary: Per-City Model Count

| City         | Region      | V1 Models | V2 Models | Regional (V1)         | Regional (V2)     | Rapid Refresh                 |
| ------------ | ----------- | --------- | --------- | --------------------- | ----------------- | ----------------------------- |
| NYC          | US          | 11        | 15        | 2 (NBM, HRRR)         | 3 (+NAM)          | 2 (NBM 1h, HRRR 1h)           |
| Chicago      | US          | 11        | 15        | 2                     | 3                 | 2                             |
| Dallas       | US          | 11        | 15        | 2                     | 3                 | 2                             |
| Miami        | US          | 11        | 15        | 2                     | 3                 | 2                             |
| Atlanta      | US          | 11        | 15        | 2                     | 3                 | 2                             |
| Seattle      | US          | 11        | 16        | 2                     | 4 (+NAM, HRDPS-W) | 2                             |
| Toronto      | Canada      | 12        | 16        | 3 (NBM, GEM-R, HRDPS) | 4 (+NAM)          | 1 (NBM 1h)                    |
| **London**   | **Europe**  | **12**    | **18**    | **3**                 | **6**             | **2 (Nordic 1h, DMI 3h)**     |
| **Paris**    | **Europe**  | **12**    | **18**    | **3**                 | **6**             | **2 (DMI 3h, MeteoSwiss 3h)** |
| **Munich**   | **Europe**  | **12**    | **17**    | **3**                 | **5**             | **2 (DMI 3h, MeteoSwiss 3h)** |
| Seoul        | E. Asia     | 11        | 14        | 2 (LDPS, MSM)         | 2                 | 1 (JMA MSM 3h)                |
| Tokyo        | E. Asia     | 10        | 13        | 1 (MSM)               | 1                 | 1 (JMA MSM 3h)                |
| Tel Aviv     | Middle East | 9         | 14        | **0**                 | 2 (+ICON-EU, DMI) | 1 (DMI 3h)                    |
| Ankara       | Middle East | 9         | 14        | **0**                 | 2                 | 1 (DMI 3h)                    |
| Lucknow      | S. Asia     | 9         | 12        | **0**                 | **0**             | **0**                         |
| Buenos Aires | S. America  | 9         | 13        | **0**                 | **0**             | **0**                         |
| Sao Paulo    | S. America  | 9         | 13        | **0**                 | **0**             | **0**                         |
| Wellington   | Oceania     | 9         | 13        | **0**                 | **0**             | **0**                         |

**Key takeaway**: 6 cities (Lucknow, Buenos Aires, Sao Paulo, Wellington, Tel Aviv, Ankara) have **zero** regional models today. Tel Aviv and Ankara can be partially addressed with European regional models. The other 4 have no solution on Open-Meteo — they'll always have higher MAE than cities with regional coverage.

### Data Volume Impact

| Metric                           | Current (V1) | Proposed (V2)          | Change         |
| -------------------------------- | ------------ | ---------------------- | -------------- |
| Total models across all cities   | 191          | 271                    | +42%           |
| Models per city (avg)            | 10.6         | 15.1                   | +42%           |
| API calls per hour (estimated)   | ~198         | ~280                   | +41%           |
| Rapid-refresh models (hourly/3h) | 2 (US only)  | 8 (US + Europe + Asia) | +300%          |
| AI models                        | 0            | 2                      | New capability |
| Southern hemisphere coverage     | 0 regional   | 1 (BOM ACCESS)         | New capability |

The Bayesian model's 75% coverage filter automatically drops models that don't have enough training data yet. Adding new models has **zero risk** — they sit unused until data accumulates, then automatically enter the regression.

### Station Reference

> 35 cities configured. All 35 active (trading via V2).
> All markets resolve via **Weather Underground** historical max temperature.

#### US Cities (°F, 2°F buckets)

| City          | ICAO | Station                | TZ  | NWP Models                           | Alloc | Status     | Added      |
| ------------- | ---- | ---------------------- | --- | ------------------------------------ | ----- | ---------- | ---------- |
| NYC           | KLGA | LaGuardia Airport      | ET  | 11 (global + HRRR + NBM + GraphCast) | 3% T4 | Active     | Launch     |
| Chicago       | KORD | O'Hare Intl            | CT  | 11 (global + HRRR + NBM + GraphCast) | 6% T2 | Active     | Launch     |
| Dallas        | KDAL | Dallas Love Field      | CT  | 11 (global + HRRR + NBM + GraphCast) | 7% T1 | Active     | Launch     |
| Miami         | KMIA | Miami Intl             | ET  | 11 (global + HRRR + NBM + GraphCast) | 5% T2 | Active     | Launch     |
| Atlanta       | KATL | Hartsfield-Jackson     | ET  | 11 (global + HRRR + NBM + GraphCast) | 1% T4 | Active     | Launch     |
| Seattle       | KSEA | Seattle-Tacoma Intl    | PT  | 11 (global + HRRR + NBM + GraphCast) | 2% T4 | Active     | Launch     |
| Austin        | KAUS | Austin-Bergstrom       | CT  | 11 (global + HRRR + NBM)             | 0%    | Collecting | 2026-03-23 |
| Denver        | KDEN | Denver Intl            | MT  | 11 (global + HRRR + NBM)             | 0%    | Collecting | 2026-03-23 |
| Houston       | KIAH | George Bush Intercont. | CT  | 11 (global + HRRR + NBM)             | 0%    | Collecting | 2026-03-23 |
| Los Angeles   | KLAX | LAX Airport            | PT  | 11 (global + HRRR + NBM)             | 0%    | Collecting | 2026-03-23 |
| San Francisco | KSFO | SFO Airport            | PT  | 11 (global + HRRR + NBM)             | 0%    | Collecting | 2026-03-23 |

#### Europe Cities (°C, 1°C buckets)

| City     | ICAO | Station             | TZ      | NWP Models                                                        | Alloc | Status | Added      |
| -------- | ---- | ------------------- | ------- | ----------------------------------------------------------------- | ----- | ------ | ---------- |
| London   | EGLC | London City Airport | GMT/BST | 13 (global + icon_eu + knmi + metno)                              | 8% T1 | Active | Launch     |
| Paris    | LFPG | Charles de Gaulle   | CET     | 13 (global + icon_eu + knmi + metno + arome)                      | 8% T1 | Active | Launch     |
| Munich   | EDDM | Munich Airport      | CET     | 13 (global + icon_eu + icon_d2 + knmi + metno)                    | 6% T2 | Active | Launch     |
| Madrid   | LEMD | Barajas Airport     | CET     | 13 (global + icon_eu + knmi + metno)                              | 2% T4 | Active | 2026-01-18 |
| Milan    | LIMC | Malpensa Airport    | CET     | 16 (global + icon_eu + icon_d2 + knmi + ukmo_2km + arome + metno) | 2% T4 | Active | 2026-01-18 |
| Warsaw   | EPWA | Chopin Airport      | CET     | 13 (global + icon_eu + knmi + metno)                              | 2% T4 | Active | 2026-01-18 |
| Ankara   | LTAC | Esenboğa Intl       | TRT     | 9 (global)                                                        | 3% T3 | Active | Launch     |
| Tel Aviv | LLBG | Ben Gurion Intl     | IST     | 9 (global)                                                        | 6% T2 | Active | Launch     |

#### Asia-Pacific Cities (°C, 1°C buckets)

| City       | ICAO | Station                | TZ   | NWP Models            | Alloc | Status     | Added      |
| ---------- | ---- | ---------------------- | ---- | --------------------- | ----- | ---------- | ---------- |
| Tokyo      | RJTT | Haneda Airport         | JST  | 9 (global + jma_msm)  | 3% T3 | Active     | Launch     |
| Seoul      | RKSI | Incheon Intl           | KST  | 9 (global + kma_ldps) | 3% T3 | Active     | Launch     |
| Shanghai   | ZSPD | Pudong Intl            | CST  | 9 (global)            | 8% T1 | Active     | Launch     |
| Hong Kong  | VHHH | HK Intl Airport        | HKT  | 9 (global)            | 5% T2 | Active     | Launch     |
| Singapore  | WSSS | Changi Airport         | SGT  | 9 (global)            | 2% T4 | Active     | Launch     |
| Taipei     | RCTP | Taoyuan Intl           | CST  | 12 (global + jma_msm) | 2% T4 | Active     | 2026-01-18 |
| Lucknow    | VILK | Chaudhary Charan Singh | IST  | 9 (global)            | 3% T3 | Active     | Launch     |
| Wellington | NZWN | Wellington Intl        | NZST | 9 (global)            | 3% T3 | Active     | Launch     |
| Beijing    | ZBAA | Beijing Capital Intl   | CST  | 9 (global)            | 0%    | Collecting | 2026-03-23 |
| Chengdu    | ZUUU | Shuangliu Intl         | CST  | 9 (global)            | 0%    | Collecting | 2026-03-23 |
| Chongqing  | ZUCK | Jiangbei Intl          | CST  | 9 (global)            | 0%    | Collecting | 2026-03-23 |
| Shenzhen   | ZGSZ | Bao'an Intl            | CST  | 9 (global)            | 0%    | Collecting | 2026-03-23 |
| Wuhan      | ZHHH | Tianhe Intl            | CST  | 9 (global)            | 0%    | Collecting | 2026-03-23 |

#### Americas Cities (°C, 1°C buckets)

| City         | ICAO | Station        | TZ  | NWP Models             | Alloc | Status | Added  |
| ------------ | ---- | -------------- | --- | ---------------------- | ----- | ------ | ------ |
| Toronto      | CYYZ | Pearson Intl   | ET  | 9 (global + gem_hrdps) | 5% T2 | Active | Launch |
| Buenos Aires | SAEZ | Ezeiza Intl    | ART | 9 (global)             | 2% T4 | Active | Launch |
| Sao Paulo    | SBGR | Guarulhos Intl | BRT | 9 (global)             | 3% T3 | Active | Launch |

#### Resolution Source

| Field           | Detail                                                                  |
| --------------- | ----------------------------------------------------------------------- |
| **Source**      | Weather Underground (wunderground.com)                                  |
| **URL pattern** | `https://www.wunderground.com/history/daily/{country}/{city}/{ICAO}`    |
| **Metric**      | Highest temperature recorded for all times on the calendar day          |
| **Precision**   | Whole degrees (°F for US, °C for international)                         |
| **Timing**      | Full 24h local time                                                     |
| **Finality**    | "Once information is finalized" — WU may update within hours of day end |

#### Historical Station Corrections

| City   | Was                | Corrected To       | Date       | Impact                         |
| ------ | ------------------ | ------------------ | ---------- | ------------------------------ |
| Dallas | KDFW (DFW Airport) | KDAL (Love Field)  | 2026-03-14 | 1-2°F difference               |
| London | EGLL (Heathrow)    | EGLC (London City) | 2026-03-14 | Urban vs suburban microclimate |
| Seoul  | RKSS (Gimpo)       | RKSI (Incheon)     | 2026-03-14 | Coastal vs inland, 1-3°C       |

---

## 15. Data Lifecycle & Cleanup

### Current State (post-DB split, 2026-04-06)

Data is split across 3 tier databases (see Section 8). Each tier has independent
retention, archive, backup, and VACUUM schedules managed by `db_maintenance.py`.

| Tier        | DB File             | Size   | Growth Rate | Archive Policy                 |
| ----------- | ------------------- | ------ | ----------- | ------------------------------ |
| **trading** | `data/trading.db`   | 94 MB  | ~1 MB/day   | None needed (small, permanent) |
| **weather** | `data/weather.db`   | 4.2 GB | ~5 MB/day   | Dedup old forecasts (7d)       |
| **market**  | `data/market_ts.db` | 30 GB  | ~200 MB/day | Snapshots 14d, raw 7d, BBO 30d |

**Archive pipeline**: `db_maintenance.py` exports expired rows to gzip CSV in
`data/archive/`, verifies row counts match, then DELETEs. VACUUM runs per-tier
after archive completes.

**Backup schedule**: 3 daily + 2 weekly retained, gzip compressed. Per-tier
backups (trading.db is tiny and fast; market_ts.db is large but tolerant of
slightly stale backups).

### What We Need to Keep (and For How Long)

Each tier has its own retention policy:

| Data                                        | Needed For                               | Retention                                                          |
| ------------------------------------------- | ---------------------------------------- | ------------------------------------------------------------------ |
| `nwp_forecasts` (latest per date/model)     | Model fitting, backtesting               | **Forever** (deduplicated)                                         |
| `nwp_forecasts` (duplicate fetch_ts rows)   | Nothing after model picks best           | **7 days**, then keep only latest per (valid_date, model, city)    |
| `station_daily` (era5 source)               | Climatological prior                     | **Forever** (static, 427k rows, doesn't grow)                      |
| `station_daily` (iem/obs_rollup/open_meteo) | Model fitting, backtesting               | **Forever** (slow growth, ~11k/year)                               |
| `station_obs_hourly`                        | Live tracker (D-0 only)                  | **7 days** live, then delete. Daily rollup preserves the max.      |
| `market_snapshots` (latest per market_date) | Signal generation, edge analysis         | **Forever** (deduplicated)                                         |
| `market_snapshots` (intraday history)       | Market speed analysis, intraday patterns | **30 days**, then keep only latest per (market_date, city, bucket) |
| `ensemble_forecasts` (latest per date)      | Model fitting (delta calibration)        | **Forever** (deduplicated)                                         |
| `ensemble_forecasts` (older fetch_ts)       | Nothing                                  | **7 days**                                                         |
| `raw_responses`                             | Debugging only                           | **3 days**, then delete                                            |
| `collector_log`                             | Audit/debugging                          | **30 days**                                                        |
| `order_log`                                 | Performance tracking, dry-run validation | **Forever** (small, ~500 rows/month)                               |
| `positions` / `exits`                       | P&L tracking                             | **Forever** (small)                                                |
| `backtest_results`                          | Dashboard                                | **Keep last 3 runs** per city                                      |
| `calibration_state`                         | Model serving                            | **Current only** (overwritten per city)                            |

### Cleanup Strategy (implemented via `db_maintenance.py`)

Archive + delete runs on a schedule per tier. Each step:
1. Export expired rows to gzip CSV in `data/archive/`
2. Verify row count matches
3. DELETE expired rows
4. VACUUM the tier DB to reclaim space

```
market_ts.db (daily):
  market_snapshots  → archive after 14 days, keep latest per (market_date, city, bucket)
  bbo_history       → archive after 30 days
  raw_responses     → archive after 7 days

weather.db (weekly):
  nwp_forecasts     → dedup: keep latest per (valid_date, model, city) after 7 days
  ensemble_forecasts → same dedup pattern
  station_obs_hourly → delete after 7 days (daily rollup preserves max)

trading.db (no cleanup needed — small, permanent data):
  order_log, positions, exits, calibration_state, backtest_results
```

### Projected Size Per Tier (steady state with cleanup)

| Tier             | Without Cleanup (1yr) | With Cleanup (1yr)          |
| ---------------- | --------------------- | --------------------------- |
| **trading.db**   | ~200 MB               | ~200 MB (no cleanup needed) |
| **weather.db**   | ~8 GB                 | ~5 GB (dedup saves ~40%)    |
| **market_ts.db** | ~70 GB                | ~5-10 GB (archive + VACUUM) |
| **Total**        | ~78 GB                | **~10-15 GB** (bounded)     |

Backup: 3 daily + 2 weekly per tier, gzip compressed.

### Test Data Preservation

Snapshot tests (`test_snapshot_nyc.py`) use specific dates (2026-03-05, 2026-03-08). The cleanup strategy preserves the latest forecast per (valid_date, model, city), so these test dates retain their data. The tests call `generate_signals()` which calls `model.predict_from_db()` which reads the latest forecast — the deduplicated row.

If we ever need to preserve specific raw rows for test fixtures, we can extract them into a `tests/fixtures/` SQLite file that the tests read from instead of the production DB.

---

## 16. Data Latency Strategy: Tiered Smart Polling

### The Problem

V1 polls all models on a single schedule (every 3 minutes for forecasts). This wastes API calls on models that haven't updated, and misses models that update more frequently than our poll cycle.

NWP models are **batch computation** — there are no websockets or push notifications. Models run on fixed UTC schedules, and results appear on Open-Meteo some time after the run completes. Our only option is polling, but we can be much smarter about it.

### The Constraints

- Open-Meteo has no websocket/streaming API — polling is the only option
- Each model runs on a fixed UTC schedule (00z, 06z, 12z, 18z for most globals)
- Model output appears on the API 1-5 hours after the run starts ("availability delay")
- Polling too early wastes calls; polling too late loses edge
- Free tier rate limits: ~600 calls/min (generous, but not infinite)

### Recommended Approach: Tiered Polling + Change Detection (Approach C)

Group models into polling tiers based on update frequency. Within each tier, use response fingerprinting to detect when new data actually arrives.

#### Tier Definitions

```
┌─────────────────────────────────────────────────────────────────┐
│                     POLLING TIERS                                │
├────────────┬──────────────┬──────────────────┬──────────────────┤
│ Tier       │ Poll Interval│ Models           │ Why              │
├────────────┼──────────────┼──────────────────┼──────────────────┤
│ RAPID      │ 5 min        │ HRRR, NBM        │ Hourly updates,  │
│            │              │ JMA MSM          │ D-0 critical     │
│            │              │ metno_nordic*    │                  │
│            │              │ DMI AROME*       │                  │
│            │              │ MeteoSwiss*      │                  │
├────────────┼──────────────┼──────────────────┼──────────────────┤
│ STANDARD   │ 15 min       │ GFS, ECMWF,      │ 6h updates,      │
│            │              │ ICON, UKMO, JMA, │ poll during      │
│            │              │ KMA, CMA, ARPEGE │ availability     │
│            │              │ + all regionals  │ windows          │
├────────────┼──────────────┼──────────────────┼──────────────────┤
│ SLOW       │ 30 min       │ GEM seamless,    │ 12h updates,     │
│            │              │ BOM ACCESS*      │ less urgent      │
├────────────┼──────────────┼──────────────────┼──────────────────┤
│ BACKGROUND │ 60 min       │ AI models*       │ Experimental,    │
│            │              │ (AIFS, GraphCast)│ not primary      │
└────────────┴──────────────┴──────────────────┴──────────────────┘

* = Proposed V2 additions
```

#### Schedule-Aware Polling Windows

Instead of polling blindly, each model has an **availability window** — the time range when new data is expected after a run:

```
Example: GFS (runs at 00, 06, 12, 18 UTC)
  Run starts: 06:00 UTC
  Expected availability: 09:00 - 10:00 UTC (3-4h delay)

  Polling behavior:
    06:00 - 09:00  →  Skip (data not ready yet)
    09:00 - 10:00  →  Poll every 5 min (availability window)
    10:00 - 11:30  →  Poll every 15 min (should have arrived)
    11:30 - 12:00  →  Poll every 30 min (stale alert if still missing)
```

This turns a flat 198 calls/hour into a targeted burst pattern: most calls happen during availability windows, very few during dead periods.

#### Change Detection via Response Fingerprinting

Every API response gets fingerprinted (hash of the forecast values for the target date). If the fingerprint matches the previous fetch, the data hasn't changed — skip processing.

```
Fingerprint = SHA256(model_id + valid_date + JSON(temperature_values))

On each poll:
  1. Fetch API response
  2. Compute fingerprint
  3. If fingerprint == last_fingerprint → skip (no new data)
  4. If fingerprint != last_fingerprint → new data! → store → emit event
```

This prevents:
- Re-processing identical data (saves DB writes)
- False "new data" events (prevents unnecessary model refits)
- Wasted compute on unchanged forecasts

#### API Call Budget

| Scenario               | Calls/Hour | Daily      |
| ---------------------- | ---------- | ---------- |
| V1 (flat 3-min poll)   | ~198       | ~4,752     |
| V2 (flat, more models) | ~280       | ~6,720     |
| V2 (smart polling)     | **~80**    | **~1,920** |

Smart polling **reduces** API calls even with more models, because we skip dead periods entirely.

#### Polling Schedule Per Model (UTC)

| Model                 | Update Schedule | Availability Windows (UTC)                         | Poll Tier  |
| --------------------- | --------------- | -------------------------------------------------- | ---------- |
| `ncep_hrrr_conus`     | Every hour      | +1h after each run                                 | RAPID      |
| `ncep_nbm_conus`      | Every hour      | +1.5h after each run                               | RAPID      |
| `jma_msm`             | Every 3h        | +2h after each run                                 | RAPID      |
| `gfs_seamless`        | 00, 06, 12, 18  | 03:30-04:30, 09:30-10:30, 15:30-16:30, 21:30-22:30 | STANDARD   |
| `ecmwf_ifs025`        | 00, 06, 12, 18  | 05-06, 11-12, 17-18, 23-00                         | STANDARD   |
| `icon_seamless`       | 00, 06, 12, 18  | 03-04, 09-10, 15-16, 21-22                         | STANDARD   |
| `ukmo_seamless`       | 00, 06, 12, 18  | 05-06, 11-12, 17-18, 23-00                         | STANDARD   |
| `arpege_seamless`     | 00, 06, 12, 18  | 04-05, 10-11, 16-17, 22-23                         | STANDARD   |
| `jma_seamless`        | 00, 06, 12, 18  | 04-05, 10-11, 16-17, 22-23                         | STANDARD   |
| `kma_seamless`        | 00, 06, 12, 18  | 05-06, 11-12, 17-18, 23-00                         | STANDARD   |
| `cma_grapes_global`   | 00, 06, 12, 18  | 05-06, 11-12, 17-18, 23-00                         | STANDARD   |
| `gem_seamless`        | 00, 12          | 05-06, 17-18                                       | SLOW       |
| `bom_access_global`*  | 00, 12          | 05-06, 17-18                                       | SLOW       |
| `ecmwf_aifs_025`*     | 00, 06, 12, 18  | 05-06, 11-12, 17-18, 23-00                         | BACKGROUND |
| `ncep_gfs_graphcast`* | 00, 06, 12, 18  | 04-05, 10-11, 16-17, 22-23                         | BACKGROUND |

Regional models follow the same pattern as their parent organization (e.g., ICON-D2 follows DWD schedule, AROME follows Meteo-France schedule).

#### Timezone Note

All model run times and availability windows are in **UTC**. Timezone of the city is irrelevant for polling — it only matters when mapping forecast valid times to local dates. The polling scheduler operates entirely in UTC.

### Polymarket: The One True Push Source

Market prices are the **only data source** where push-based delivery exists:

```
V1: REST poll every 3 min    → up to 3 min stale
V2: CLOB Websocket (push)    → <1 sec latency

Polymarket CLOB websocket provides:
  - Real-time order book updates
  - Price changes as they happen
  - Trade notifications
```

This is the single biggest latency improvement available. Every other data source (NWP, stations, ensembles) is fundamentally poll-based, and the latency floor is set by the model's computation time, not our polling speed.

### Implementation Priority

1. **Phase 1**: Polymarket websocket (biggest latency win, ~3min → <1sec)
2. **Phase 2**: Change detection fingerprinting (reduces wasted processing)
3. **Phase 3**: Schedule-aware windows (reduces API calls by ~70%)
4. **Phase 4**: Tiered polling intervals (fine-tune per model)

---

## 17. Native Temperature Units Per City

### The Problem

V1 forces all data through °F. International cities on Polymarket resolve in °C. The current flow:

```
NWP Model (computes in °K/°C)
  → Open-Meteo converts to °F (rounding to 1 decimal)     ← Conversion #1
  → DB stores high_f
  → Bayesian model predicts in °F
  → parse_bucket_boundaries() converts °C buckets → °F     ← Conversion #2
  → CDF computed against fractional °F boundaries
```

Two conversions, both with rounding. International °C buckets are 1°C wide (= 1.8°F) — narrower than US 2°F buckets — so rounding errors have proportionally more impact.

### Decision: Native Unit Per City (Option A — Convert + Backfill)

**Approach**: Collect and model in the market's native unit. US cities stay °F. International cities switch to °C. Old °F data gets mathematically converted (accepting ~0.05°C rounding on historical training rows).

### V2 Flow (Zero Conversions in Hot Path)

```
US Cities:                              International Cities:
  Open-Meteo: request °F                  Open-Meteo: request °C
  DB: high_f (°F)                         DB: high_c (°C)
  Model: predicts in °F                   Model: predicts in °C
  Buckets: °F (native match)              Buckets: °C (native match)
  Conversions: 0                          Conversions: 0
```

### Config Change

```python
CITIES = {
    "NYC": {
        ...
        "temperature_unit": "fahrenheit",  # Market resolves in °F
    },
    "London": {
        ...
        "temperature_unit": "celsius",     # Market resolves in °C
    },
    ...
}
```

All 6 US cities: `"fahrenheit"`. All 12 international cities: `"celsius"`.

### Migration Plan (Single Cutover, No Dual-Write)

**Day 0 — Execute all steps:**

| Step | Action                                                                             | Risk                          |
| ---- | ---------------------------------------------------------------------------------- | ----------------------------- |
| 1    | Update `config.py`: add `temperature_unit` per city                                | None                          |
| 2    | Update collectors to use city's `temperature_unit` in API requests                 | Low — param change only       |
| 3    | Backfill NWP forecasts in °C via Previous Runs API (92-day window)                 | Low — covers all intl data    |
| 4    | Backfill ERA5 climatology in °C (65-year archive)                                  | None — full history available |
| 5    | Backfill station actuals in °C for international cities                            | Low                           |
| 6    | Convert old DB rows: `high_c = (high_f - 32) * 5/9` for rows outside 92-day window | ~0.05°C rounding              |
| 7    | Update `bayesian_temp.py`: bucket definitions per unit system                      | Medium — needs testing        |
| 8    | Update `signals.py`: remove `_c_to_f()` in `parse_bucket_boundaries()`             | Low — simplification          |
| 9    | Update `dry_pnl.py`: remove `_f_to_c()` — compare in native unit                   | Low                           |
| 10   | Refit models for all international cities                                          | None — automated              |
| 11   | Run snapshot tests to verify NYC unchanged                                         | Safety check                  |

### Backfill Availability

| Data Source                     | API                     | History Available    | °C Available?  |
| ------------------------------- | ----------------------- | -------------------- | -------------- |
| ERA5 climatology                | Archive API             | 1960–2024 (65 years) | Yes            |
| NWP forecasts (all 11 models)   | Previous Runs API       | **92 days**          | Yes            |
| Ensemble spreads                | Ensemble API            | **92 days**          | Yes            |
| Station actuals (international) | Open-Meteo Forecast API | ~7 days recent       | Yes            |
| Station actuals (US/IEM)        | IEM API                 | 2025+                | N/A — stays °F |

**Timing constraint**: International cities have been collecting since late Jan 2026 (~45 days). All historical data is within the 92-day Previous Runs API window. If we wait past ~late April, data starts falling off the window and can only be recovered via °F→°C conversion.

### Old Data Handling

For any historical rows that fall outside the 92-day backfill window (or if backfill is delayed):

```sql
-- Convert existing °F data to °C for international cities
ALTER TABLE nwp_forecasts ADD COLUMN high_c REAL;
ALTER TABLE nwp_forecasts ADD COLUMN low_c REAL;

UPDATE nwp_forecasts
SET high_c = ROUND((high_f - 32) * 5.0 / 9.0, 2),
    low_c = ROUND((low_f - 32) * 5.0 / 9.0, 2)
WHERE city IN ('Toronto','London','Paris','Munich','Seoul','Tokyo',
               'Tel Aviv','Ankara','Lucknow','Buenos Aires','Sao Paulo','Wellington');
```

Rounding error: ≤0.05°C per value. Negligible compared to model MAE of 1–2°F (0.6–1.1°C).

### DB Schema Change

**Option chosen**: Add parallel columns rather than rename.

| Table                | Current                                      | V2                             |
| -------------------- | -------------------------------------------- | ------------------------------ |
| `nwp_forecasts`      | `high_f`, `low_f`                            | Add `high_c`, `low_c`          |
| `ensemble_forecasts` | `high_mean_f`, `high_spread_f`, `high_std_f` | Add `_c` variants              |
| `station_daily`      | `max_temp_f`, `min_temp_f`                   | Add `max_temp_c`, `min_temp_c` |
| `station_obs_hourly` | `temp_f`                                     | Add `temp_c`                   |

US cities continue using `_f` columns. International cities use `_c` columns. Model reads the appropriate column based on `config.CITIES[city]["temperature_unit"]`.

### What Stays the Same

- NYC snapshot tests — unaffected (US city, stays °F)
- Bayesian model math — identical (Gaussian CDF doesn't care about unit)
- Signal generation logic — identical, just no conversion step
- Trading execution — unchanged
- Market bucket parsing — simplified (no conversion needed)

---

## 18. Kelly Sizing & Portfolio Management

### V1 Bug: Full Kelly Labeled as Half-Kelly

The current `kelly_fraction()` in `signals.py` computes **full Kelly** then caps at ±0.50:

```python
# V1 (CURRENT — INCORRECT)
f_yes = (our_prob * odds - 1) / (odds - 1)
return max(-0.50, min(0.50, f_yes))  # cap, NOT half-Kelly
```

The ±0.50 is a ceiling, not a multiplier. Full Kelly = 20% → returns 20%. Half-Kelly should return 10%.

Additionally, the formula ignores Polymarket's **2% fee on profits**, causing systematic over-betting.

### V2 Fix: True Half-Kelly with Fee Adjustment

```python
POLYMARKET_FEE = 0.02  # 2% on profits

def kelly_fraction(our_prob: float, market_prob: float) -> float:
    """
    Half-Kelly for Polymarket binary bet, fee-adjusted.

    YES bet at price m:
        cost = m
        net profit = (1 - m) * (1 - fee)
        net odds b = (1 - m) * (1 - fee) / m

    Full Kelly: f* = (p * b - q) / b
    Half-Kelly: f = f* × 0.5
    """
    if market_prob <= 0.001 or market_prob >= 0.999:
        return 0.0
    if our_prob <= 0.0 or our_prob >= 1.0:
        return 0.0

    # Net odds after fee
    net_profit = (1.0 - market_prob) * (1.0 - POLYMARKET_FEE)
    b = net_profit / market_prob

    p = our_prob
    q = 1.0 - our_prob

    # Full Kelly → Half-Kelly
    f_full = (p * b - q) / b
    f_half = f_full * 0.5

    return max(-0.25, min(0.25, f_half))
```

### Example: Impact on Bet Sizing

**YES trade: our_prob=0.30, market_price=0.15**

|                  | V1 (Full, no fee) | V2 (Half, fee-adjusted) |
| ---------------- | ----------------- | ----------------------- |
| Odds `b`         | 6.67              | 5.55                    |
| Full Kelly       | 17.6%             | 17.4%                   |
| Applied fraction | **17.6%**         | 17.4% × 0.5 = **8.7%**  |
| Size ($10k)      | **$1,760**        | **$870**                |
| Size ($50k dry)  | **$8,800**        | **$4,350**              |

**NO trade: our_prob=0.05, market_price=0.15**

|                 | V1 (Full, no fee) | V2 (Half, fee-adjusted)  |
| --------------- | ----------------- | ------------------------ |
| Kelly fraction  | -14.8%            | -14.8% × 0.5 = **-7.4%** |
| Size ($10k)     | **$1,480**        | **$740**                 |
| Size ($50k dry) | **$7,400**        | **$3,700**               |

### Dual Bankroll: Dry-Run vs Live

> **V1 Live Pilot (running since 2026-03-15)**: $3,000 bankroll, 80% max exposure, 8% dynamic daily loss cap, compounding, D-0+D-1 only, Hong Kong excluded. Uses `TradeConfig` dataclass in `trading/autoexec.py` with `auto_execute_live()`. See `config.py` `LIVE_*` constants. The V2 parameters below are the *future target* design.

The dry-run bankroll is hypothetical — no cost to making it larger. Bigger bankroll means more trades pass minimum thresholds, more P&L variance, faster statistical validation.

| Parameter              | Dry Run (validation)         | Live (real money)    |
| ---------------------- | ---------------------------- | -------------------- |
| **Bankroll**           | **$50,000**                  | $10,000              |
| **Max exposure**       | **60% ($30,000)**            | 40% ($4,000)         |
| **Per-cycle budget**   | **40% ($20,000)**            | 25% ($2,500)         |
| **Max open positions** | **40**                       | 20                   |
| **Daily loss cap**     | **-$2,500**                  | -$500                |
| **Purpose**            | Fast validation, stress test | Capital preservation |

### Tier Caps: Aggressive (Dry Run) vs Conservative (Live)

With half-Kelly doing proper sizing, tier caps become a safety net rather than the primary limiter. Dry run loosens caps to generate more trade data.

| Tier          | Entry Cost  | Dry Run Cap      | Live Cap  |
| ------------- | ----------- | ---------------- | --------- |
| **Lotto**     | < $0.10     | **5% ($2,500)**  | 3% ($300) |
| **Core**      | $0.10–$0.50 | **12% ($6,000)** | 8% ($800) |
| **Expensive** | > $0.50     | **10% ($5,000)** | 6% ($600) |

| Limit                       | Dry Run        | Live       |
| --------------------------- | -------------- | ---------- |
| **Max signals/city-date**   | **8**          | 5          |
| **Min edge (D-0)**          | **5%**         | 8%         |
| **Min edge (D-1)**          | **3%**         | 5%         |
| **Min edge (D-2)**          | **2%**         | 3%         |
| **Consecutive SL cooldown** | **5 SLs → 1h** | 3 SLs → 1h |

### Config-Driven Mode Switching

```python
# In executor.py or a new sizing_config.py
SIZING_PROFILES = {
    "dry_run": {
        "bankroll": 50_000,
        "max_exposure": 0.60,
        "loop_budget": 0.40,
        "max_positions": 40,
        "daily_loss_cap": -2_500,
        "tier_caps": {"lotto": 0.05, "core": 0.12, "expensive": 0.10},
        "max_signals_per_city_date": 8,
        "min_edge": {0: 0.05, 24: 0.03, 48: 0.02},
        "consecutive_sl_limit": 5,
    },
    "live": {
        "bankroll": 10_000,
        "max_exposure": 0.40,
        "loop_budget": 0.25,
        "max_positions": 20,
        "daily_loss_cap": -500,
        "tier_caps": {"lotto": 0.03, "core": 0.08, "expensive": 0.06},
        "max_signals_per_city_date": 5,
        "min_edge": {0: 0.08, 24: 0.05, 48: 0.03},
        "consecutive_sl_limit": 3,
    },
}
```

Switched via `AUTOEXEC_MODE=dry` vs `AUTOEXEC_MODE=live`. Same code path, different parameters.

### Per-City Capital Allocation

$10,000 across 25 cities is thin. Not all cities have equal edge. Concentrate capital where model coverage is strongest.

#### Live Allocation ($10,000 bankroll)

| Tier         | Cities                                                         | % of Bankroll    | Max Exposure | Why                                                                          |
| ------------ | -------------------------------------------------------------- | ---------------- | ------------ | ---------------------------------------------------------------------------- |
| **Heavy**    | NYC, Dallas, Seattle, Chicago                                  | **60% ($6,000)** | $2,400       | Best coverage: HRRR + NBM + 11 models. Proven backtest edge.                 |
| **Standard** | Atlanta, Miami, Toronto, London                                | **25% ($2,500)** | $1,000       | Good coverage. Atlanta/Miami have HRRR. Toronto/London have regional models. |
| **Light**    | Seoul, Tokyo, Paris, Munich                                    | **10% ($1,000)** | $400         | Regional models exist but less data history.                                 |
| **Minimal**  | Tel Aviv, Ankara, Lucknow, Buenos Aires, Sao Paulo, Wellington | **5% ($500)**    | $200         | Global-only models (9-12 models, zero regional). Higher MAE expected.        |

#### Dry Run Allocation ($50,000 bankroll)

| Tier         | Cities                                                         | % of Bankroll     | Max Exposure |
| ------------ | -------------------------------------------------------------- | ----------------- | ------------ |
| **Heavy**    | NYC, Dallas, Seattle, Chicago                                  | **40% ($20,000)** | $12,000      |
| **Standard** | Atlanta, Miami, Toronto, London                                | **25% ($12,500)** | $7,500       |
| **Light**    | Seoul, Tokyo, Paris, Munich                                    | **20% ($10,000)** | $6,000       |
| **Minimal**  | Tel Aviv, Ankara, Lucknow, Buenos Aires, Sao Paulo, Wellington | **15% ($7,500)**  | $4,500       |

Dry run allocates more evenly — the goal is to generate trade data for every city, even weak ones. We need to know *how bad* the global-only cities are, not just avoid them.

### Implementation: Where Allocation Lives

Per-city budget is enforced inside `generate_signals()` alongside the portfolio-level exposure check:

```python
# Proposed: per-city budget from config
city_tier = config.CITIES[city].get("allocation_tier", "light")
city_budget = profile["bankroll"] * CITY_TIER_ALLOC[city_tier]
city_deployed = _load_deployed_capital(db_path, city_filter=city)
city_remaining = max(0.0, city_budget * profile["max_exposure"] - city_deployed)

# Portfolio-level remaining still applies as global ceiling
remaining_budget = min(remaining_budget, city_remaining)
```

This adds a two-level budget: **per-city cap** nested inside the **portfolio cap**. A hot city can't eat the entire $4,000 exposure.

### Scaling Path

| Milestone                      | Bankroll               | Action                                                    |
| ------------------------------ | ---------------------- | --------------------------------------------------------- |
| Dry run validation             | $10,000 (hypothetical) | Aggressive caps, all 21 cities                            |
| **V1 Live Pilot (2026-03-15)** | **$3,000**             | **Compounding, D-0+D-1, 80% exposure, 8% daily loss cap** |
| +30 days live P&L positive     | $5,000-10,000          | Raise bankroll, evaluate city performance                 |
| +60 days, >10% ROI             | $15,000-25,000         | Full city coverage, raise exposure                        |
| V2 live + 90 days              | $50,000+               | Event-driven architecture, dedicated infra                |

### Calibration Architecture & Refit Rules

The prediction pipeline has 3 layers. Each refits independently and incrementally.
**No walk-forward backtest is needed when calibration parameters change** — calibration
adjusts model *output*, not model *weights*.

```
Layer 0: Core Model (OLS or XGB)
  │  Refits: OLS every 6h (trainer_loop), XGB weekly (Sunday)
  │  Produces: point estimate (OLS: posterior mean+std, XGB: q10/q50/q90)
  │
  ▼
Layer 1: Sigma Calibration (OLS + XGB)
  │  Refits: online, each time a market resolves (new prediction/actual pair)
  │  Produces: Brier-optimal σ multiplier per (city, lead, source)
  │  Effect: scales posterior width → changes bucket probability distribution
  │  XGB: quantiles converted to Gaussian (q50→μ, (q90-q10)/2.56→σ), then same
  │        Bayesian conjugate + sigma scaling as OLS. OLS=57, XGB=28 calibrations.
  │
  ▼
Layer 2: Isotonic Calibration (OLS + XGB)
  │  Refits: online, each time a market resolves
  │  Produces: monotonic mapping from raw P(bucket) → calibrated P(bucket)
  │           Trainer persists pooled + per-side rows post-epoch; live runtime
  │           currently loads pooled rows only until side-aware apply exists.
  │  Effect: corrects systematic probability biases (e.g., model says 30%, actual 40%)
  │
  ▼
Sizing: Kelly Fraction
  │  Input: calibrated P(bucket), market price
  │  Currently: half-Kelly (conservative — not all cities calibrated)
  │  Target: 2/3 Kelly for calibrated cities (historical notes now archived in docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md)
  │  Dynamic: scale by σ_mult (OLS) or quantile spread (XGB)
```

**When you MUST re-backtest:**
- Change model features (new NWP models, new derived features)
- Change regression architecture (OLS coefficients, XGB hyperparams)
- Change bucket boundary logic
- Change signal filtering (MIN_EDGE, tier policy, side policy)

**When you do NOT need to re-backtest:**
- Sigma multiplier changes (post-hoc posterior scaling, fitted on resolved data)
- Isotonic mapping updates (monotonic correction curve, fitted on resolved data)
- Kelly fraction changes (risk preference, not model change)
- Sizing multiplier changes (confidence weighting, not edge estimation)

**Refit cadence:**

| Component            | Trigger                     | Frequency          | Blocking?     |
| -------------------- | --------------------------- | ------------------ | ------------- |
| OLS model            | trainer_loop                | Every 6h           | No (async)    |
| XGB model            | trainer_loop (Sunday)       | Weekly             | No (async)    |
| Sigma calibration    | Market resolution (WU data) | Daily (~08:15 UTC) | No            |
| Isotonic calibration | Market resolution (WU data) | Daily (~08:15 UTC) | No            |
| Tier/allocation      | Auto-tier script            | Weekly (Sunday)    | Manual review |

**Key invariant:** Calibration layers are strictly monotonic transformations of model
output. They cannot introduce edge where none exists — they can only correct the
*magnitude* of existing edge estimates. This is why they don't require re-backtesting:
the backtest measures whether the model finds real patterns, not whether the probability
scale is perfectly calibrated.

---

## 19. Multi-Lead Trade Lifecycle & Position Scaling

### The Lifecycle of a Trade

A trade is not a single event — it's a position built progressively as information improves across D-2 → D-0.

```
D-2 (48h out)              D-1 (24h out)             D-0 Morning              D-0 Afternoon
────────────               ──────────                ────────────             ──────────────
Market: most mispriced     Market: adjusting         Market: still slow       Market: converging
Model:  MAE 1.62°F         Model: MAE 1.35°F         Model: MAE 0.81°F        Live tracker: actuals
Edge:   3% min             Edge: 5% min              Edge: 5% (rapid-refresh) Edge: 1% (confirmed)
Size:   SMALL              Size: ADD 25%             Size: ADD 50% or NEW     Size: LARGEST
Role:   PRIMARY ENTRY      Role: ADD / HOLD          Role: ALPHA              Role: CONFIRMED

     │                          │                          │                        │
     └── Enter small ──────────►├── Edge grew? ADD 25% ──►├── HRRR/MSM/Nordic ──►├── Station obs
                                ├── Edge flat? HOLD       │   confirms? ADD 50%  │   confirms?
                                └── SL hit? EXIT          │   Contradicts? EXIT  │   YES at any price
                                                          └── New entry if no    └── near-certain
                                                              prior position
```

### Position Scaling Rules

V1 blocks duplicate entries entirely. V2 allows **add-ons** when edge improves:

| Action                            | Size                             | Condition                           |
| --------------------------------- | -------------------------------- | ----------------------------------- |
| D-2 initial entry                 | Half-Kelly on effective bankroll | Edge ≥ 3%                           |
| D-1 add-on                        | **25% of initial size**          | Edge improved ≥ 50% vs entry        |
| D-0 high-confidence add-on        | **50% of initial size**          | Top-bucket prob ≥ 50%, spread tight |
| D-0 new entry (no prior position) | Full half-Kelly                  | Meets D-0 thresholds (Section 9)    |

Add-ons are intentionally smaller than new entries — you're adding to a position already carrying risk. The initial entry was sized by Kelly; adding more is a conviction boost, not doubling down.

### Implementation: Allow Add-Ons

```python
# V1: binary dedup — blocks any repeat
if pm.has_position(target_date, bucket, side, city=city):
    return None  # blocked

# V2: check if edge improved enough to add
existing = pm.get_position(target_date, bucket, side, city=city)
if existing:
    entry_edge = existing.get("entry_edge", 0)
    if abs(edge) < entry_edge * 1.5:
        return None  # edge hasn't improved enough to justify add-on
    # Scale down add-on size
    addon_ratio = 0.25 if lead_hours >= 24 else 0.50  # D-1: 25%, D-0: 50%
    size_usd = round(size_usd * addon_ratio, 2)
    # Proceed with add-on order...
```

### What Reaches Resolution

Most positions exit before resolution via TP/SL. Only these reach expiry:

| What                                  | Why                                                                                                               |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| **Cheap NO positions** (entry 85-95¢) | Expected to resolve at $1. TP doesn't trigger because price barely moves. Hold for the near-certain 5-15¢ profit. |
| **Runners** (25% of TP'd positions)   | After 75% exit at TP, the 25% runner trails with a breakeven SL. If it keeps running, it resolves.                |
| **Late D-0 entries**                  | Entered close to resolution, no time for TP/SL to trigger.                                                        |

### Capital Sharing Across All Trades

All positions across all 25 cities and all leads draw from the **same bankroll**. There is no separate pool per city or per lead.

```
Bankroll: $50,000 (dry) / $10,000 (live)
    │
    ├── D-2 entries (all cities)      ─── share from ──┐
    ├── D-1 entries + add-ons         ─── share from ──┤── effective_bankroll
    ├── D-0 regular signals           ─── share from ──┤   = bankroll - deployed
    ├── D-0 high-confidence play      ─── share from ──┤
    └── D-0 live tracker              ─── share from ──┘
```

Budget priority (autoexec processes in this order):
1. D-0 signals first (highest conviction, gets first access to budget)
2. D-1 signals second
3. D-2 signals get whatever budget remains

Within D-0: HRRR/rapid-refresh play runs before regular signals (Step 3b before Step 5 in autoexec).

### Per-City Allocation (Nested Budget)

Inside the portfolio-level cap, each city has its own allocation tier:

```
Portfolio cap ($4,000 live)
  ├── Heavy cities (NYC, Dallas, Seattle, Chicago): 60% = $2,400 max
  │     └── Per-city: $600 max
  ├── Standard cities (Atlanta, Miami, Toronto, London): 25% = $1,000 max
  │     └── Per-city: $250 max
  ├── Light cities (Seoul, Tokyo, Paris, Munich): 10% = $400 max
  │     └── Per-city: $100 max
  └── Minimal cities (Tel Aviv, Ankara, Lucknow, Buenos Aires, Sao Paulo, Wellington): 5% = $200 max
        └── Per-city: ~$33 max
```

A hot city can't consume the entire portfolio exposure. Two-level budget: **per-city cap** nested inside **portfolio cap**.

---

## 20. Risk Safeguards & Edge Cases

These are scenarios that can lose real money if not handled. Every one needs a concrete implementation before going live.

### 19.1 NWP Model Staleness Detection

**Problem**: If an NWP model stops updating (API down, run delayed, Open-Meteo lag), the model server will use stale forecasts as if they're fresh. Stale D-0 HRRR data from 12 hours ago is worse than no HRRR data — it gives false confidence.

**Solution**: Track `last_new_data_ts` per (model, city). If a model hasn't produced new data beyond its expected availability window + grace period, auto-deweight it.

```python
STALENESS_GRACE = {
    "RAPID": timedelta(hours=2),     # HRRR/NBM should update hourly — 2h grace
    "STANDARD": timedelta(hours=8),  # 6h models — 8h grace
    "SLOW": timedelta(hours=16),     # 12h models — 16h grace
}

def is_model_stale(model_id: str, city: str) -> bool:
    last_update = get_last_new_data_ts(model_id, city)
    tier = get_polling_tier(model_id)
    return (now() - last_update) > STALENESS_GRACE[tier]

# In predict():
# If stale → exclude from regression, fall back to remaining models
# If >50% of models stale → flag signal as LOW_CONFIDENCE, reduce size by 50%
# If ALL models stale → PASS (do not trade)
```

**Why this matters**: A single stale HRRR forecast with high regression weight can drag the prediction by 2-3°F. This is how we'd blow up on a D-0 morning play.

### 19.2 Correlated Position Risk

**Problem**: Kelly treats each trade independently. But weather is spatially correlated — a cold front hitting NYC also hits Atlanta, Chicago, Toronto. Five "independent" positions on the same date can all lose together, blowing through the daily loss cap.

**Solution**: Correlation penalty on concurrent same-date positions.

```python
# When placing a new trade for date D:
existing_same_date = get_positions_for_date(D)
n_correlated = len(existing_same_date)

# Reduce size as correlated positions accumulate
correlation_discount = 1.0 / (1.0 + 0.15 * n_correlated)
# 1 existing pos → 87% size, 2 → 77%, 3 → 69%, 5 → 57%

adjusted_size = kelly_size * correlation_discount
```

**City correlation groups** (same weather systems):
- **Northeast**: NYC, Toronto (high correlation)
- **Southeast**: Atlanta, Miami (moderate — Miami is subtropical buffer)
- **Central**: Chicago, Dallas (low correlation — different climate zones)
- **Pacific NW**: Seattle (independent)
- **European**: London, Paris, Munich (moderate — same frontal systems)
- **East Asia**: Seoul, Tokyo (moderate)
- **Other**: Tel Aviv, Ankara, Lucknow, Buenos Aires, Sao Paulo, Wellington (mostly independent)

### 19.3 Execution Slippage & Liquidity Check

**Problem**: Polymarket bucket markets vary wildly in liquidity. NYC might have $50k+ depth, but Wellington might have $200. A $500 order on a thin book moves the price against us, destroying the edge.

**Solution**: Pre-trade liquidity check using order book depth.

```python
# Before execution:
depth = get_book_depth(token_id, side="YES")
our_size_shares = size_usd / price

# If our order is >20% of visible depth → reduce to 20% of depth
# If our order is >50% of depth → SKIP (market too thin)
max_shares = depth * 0.20
if our_size_shares > max_shares:
    size_usd = max_shares * price  # cap at 20% of book

# V1 workaround (no websocket yet): check 24h volume on the market
# If market_volume_24h < $500 → skip
# If market_volume_24h < $2,000 → cap at $100
```

### 19.4 Dry-Run Spread Check Gap

**Problem**: V1's `check_spread()` only runs when `client and not dry_run` (executor.py:355). Dry-run orders skip bid-ask validation entirely, meaning dry-run P&L includes trades against illiquid buckets that would never fill live.

**Solution (V2)**: Run spread check logic in dry-run too — use cached market snapshot prices to estimate spread. Flag dry-run orders on thin markets so P&L analysis can filter them out.

```python
# V2: always check spread, even in dry-run
if client:
    ok, reason, book = check_spread(client, token_id, price, side, bucket)
else:
    # Dry-run: estimate from market_snapshots
    ok, reason, book = estimate_spread_from_snapshots(city, market_date, bucket)

if not ok:
    _log_order(..., status="blocked_spread")
    return
```

### 19.5 Gap Risk: Overnight Price Jumps

**Problem**: We enter a D-2 position. Overnight, a new NWP run shifts the forecast 5°F. The market opens with our bucket at 2¢ (was 25¢). Our SL was set at 12.5¢ — it's already blown through.

**Solution**: This is inherent to prediction markets — no continuous trading. Mitigations:
1. **D-2 positions are sized small** (by design — half-Kelly on less certain predictions)
2. **SL check runs on first price update** — execute the exit at whatever price is available
3. **Max loss per position**: No single position should exceed 3% of bankroll. If Kelly suggests more, cap it.
4. **Don't fight the new forecast**: If our model also shifted, the SL exit is correct. Don't "double down" hoping the old forecast was right.

```python
MAX_POSITION_PCT = 0.03  # 3% of bankroll per position, hard cap
max_position_size = bankroll * MAX_POSITION_PCT
size_usd = min(size_usd, max_position_size)
# $50k dry: $1,500 max per position
# $10k live: $300 max per position
```

### 19.6 Model Regime Change Detection

**Problem**: NWP cold bias of -2.1°F is a historical average. In spring transition (March-April), bias can flip from cold to warm within days. If the rolling bias correction (14-day window) lags, the model overcorrects into warm territory.

**Solution**: Already partially addressed by Stage 3 rolling bias correction, but add a safety check:

```python
# If bias correction flips sign (cold → warm or warm → warm → very warm):
recent_bias = rolling_bias(window=7)
extended_bias = rolling_bias(window=30)

if abs(recent_bias - extended_bias) > 1.5:  # °F
    # Bias is shifting — reduce confidence
    # Use wider σ (multiply σ_post by 1.3) until stable
    regime_penalty = 1.3
```

### 19.7 Regime-Aware Sizing Gates

Additional risk gates that modulate position size based on model agreement and forecast stability. These complement the existing Kelly sizing and correlation discount.

| Gate                           | Condition                                   | Action                                                           |
| ------------------------------ | ------------------------------------------- | ---------------------------------------------------------------- |
| **Ensemble spread sweet spot** | Spread 6-10 F = full size                   | Outside range: reduce size by 50%                                |
| **Forecast drift gate**        | abs(D-1 to D-0 drift) > 3 F                 | Prefer D-0 signals only; skip D-1 entries for that city-date     |
| **NWS alert gate**             | Active heat/freeze advisory for city county | Skip expensive tier (high-cost bets too risky under advisory)    |
| **NWP model range gate**       | Max - min NWP prediction > 15 F             | Skip expensive tier (models disagree too much for high-cost bet) |

**Rationale**: The ensemble spread sweet spot (6-10 F) was identified from dry-run P&L analysis — trades placed when models broadly agree but not unanimously have the best profit factor. Outside that range, either the outcome is too obvious (tight spread, low edge) or too uncertain (wide spread, model disagreement). The forecast drift gate catches regime shifts where D-1 forecasts become stale.

### 19.8 Redis Startup & Recovery Sequence

**Problem**: Section 5 says "if Redis crashes, load from SQLite" but no concrete procedure exists.

**Solution**: Explicit startup script:

```
V2 Startup Sequence:
  1. Check SQLite integrity (PRAGMA integrity_check)
  2. Start Redis (or verify running)
  3. FLUSHALL Redis (clean slate — SQLite is source of truth)
  4. Hydrate Redis from SQLite:
     a. Latest price per token → prices:{token_id}
     b. Latest obs per city → obs:{city}
     c. Latest calibration_state per city → model:{city}:coefs
     d. Open positions → positions:open
     e. Today's realized P&L → risk:state
  5. Verify: count Redis keys == expected count
  6. Start event loop (collectors, signal engine, etc.)
  7. Log: "V2 started, Redis hydrated from SQLite in {N}ms"
```

Hydration time estimate: <2 seconds for our data volume. Redis downtime = no hot-path reads = no new orders placed. Positions with active TP/SL rely on SQLite fallback during outage (slower but safe).

### 19.9 Backfill Deadline Alert

**Timing constraint**: International NWP data in °F falls off the 92-day Previous Runs API window. Collection started late January 2026.

```
DEADLINE: ~April 25, 2026

If we haven't run the °C backfill by this date, we lose native °C
historical data and must rely on °F→°C conversion (~0.05°C rounding).

Action: Schedule backfill for week of March 17-21 (buffer before deadline).
```

---

## 21. Expected Behaviors (B001-B064)

Every numbered behavior is a testable contract. If V2 violates any of these, it's a bug.

### Signals (B001-B012)

| ID   | Behavior                                                                   |
| ---- | -------------------------------------------------------------------------- |
| B001 | New NWP forecast → recompute signals within 30s                            |
| B002 | Price ticks do NOT trigger signal recompute (30s debounce)                 |
| B003 | International posteriors in native °C (London ~10°C, not 50°F)             |
| B004 | NO side: `mkt_prob = yes_price`, `entry_cost = 1 - yes_price` (same as V1) |
| B005 | Edge capped at MAX_EDGE (0.10) for Kelly sizing                            |
| B006 | T4 cities: NO only (YES suppressed — 0% backtest win rate)                 |
| B007 | T3 cities: YES at 50% size, 5% min edge                                    |
| B008 | International lotto NO blocked (0/7 win rate, structurally -EV)            |
| B009 | International D-0 min edge 12%, US D-0 5%                                  |
| B010 | D-1 min edge 8%, D-2 5%                                                    |
| B011 | Max 8 signals per city-date                                                |
| B012 | 30s debounce per city+date                                                 |

### Orders (B013-B022)

| ID   | Behavior                                                |
| ---- | ------------------------------------------------------- |
| B013 | Every order has `trace_id` (signal→order→fill→position) |
| B014 | Dedup: one order per (city, date, bucket, side)         |
| B015 | No YES+NO on same bucket                                |
| B016 | Minimum 5 shares per order (Polymarket minimum)         |
| B017 | Per-position cap: 8% of bankroll                        |
| B018 | 2% slippage tolerance on limits                         |
| B019 | Tick rounding per condition_id                          |
| B020 | Spread check before every live order                    |
| B021 | Loop budget: 80% of bankroll per run                    |
| B022 | Per-city budget: `allocation × bankroll × max_exposure` |

### Positions (B023-B026)

| ID   | Behavior                                                         |
| ---- | ---------------------------------------------------------------- |
| B023 | Reconcile with CLOB on startup + every 5 min                     |
| B024 | DB updated FROM CLOB, not the reverse                            |
| B025 | Partial fills update shares/cost proportionally                  |
| B026 | Fill detection via notifications (primary), REST poll (fallback) |

### Risk (B027-B036)

| ID   | Behavior                                         |
| ---- | ------------------------------------------------ |
| B027 | Lotto (<10¢): no TP, no SL, hold to resolution   |
| B028 | Core (10-50¢): SL 30% of entry, TP 60% edge      |
| B029 | Expensive (>50¢): SL 50% of entry, TP 60% edge   |
| B030 | TP sells 75%, keeps 25% as runners               |
| B031 | Trailing stop at breakeven after 5¢ profit       |
| B032 | Daily loss: $500 dry, 8% equity live             |
| B033 | Max 20 positions                                 |
| B034 | 3 consecutive SL → 1h cooldown                   |
| B035 | Max exposure: 80% bankroll                       |
| B036 | TP/SL on price ticks (event-driven, not polling) |

### Equity (B037-B040)

| ID   | Behavior                                                                   |
| ---- | -------------------------------------------------------------------------- |
| B037 | Live bankroll = start + realized P&L (compounding)                         |
| B038 | Effective bankroll = min(wallet, realized_equity)                          |
| B039 | Total equity = wallet_balance + position_market_value (no double-counting) |
| B040 | Dry bankroll fixed $10K                                                    |

### Collectors (B041-B047)

| ID   | Behavior                                  |
| ---- | ----------------------------------------- |
| B041 | NWP forecasts every 60 min                |
| B042 | Ensemble every 6h                         |
| B043 | Station obs every 15 min                  |
| B044 | Market snapshots every 3 min              |
| B045 | METAR intraday every 2 min                |
| B046 | WU daily at 08:00 UTC                     |
| B047 | Dual-write: SQLite + Redis + Stream event |

### Intraday (B048-B050)

| ID   | Behavior                          |
| ---- | --------------------------------- |
| B048 | YES exit on bucket truncation     |
| B049 | NO floor exit DISABLED (-EV)      |
| B050 | Cooldown per (city, date, bucket) |

### Resolution (B051-B054)

| ID   | Behavior                                     |
| ---- | -------------------------------------------- |
| B051 | Resolved when price ≥0.95 or ≤0.05           |
| B052 | Force-resolve after 2+ days past market date |
| B053 | CTF redemption via Polymarket Relayer        |
| B054 | Logged to `redemption_log`                   |

### Frontend (B055-B060)

| ID   | Behavior                                                     |
| ---- | ------------------------------------------------------------ |
| B055 | Positions from CLOB (reconciled), not just DB                |
| B056 | Equity curve real-time via SSE                               |
| B057 | Signal table with edge, kelly, size                          |
| B058 | Order book visualization                                     |
| B059 | City heatmap with P&L                                        |
| B060 | Alert banner for heartbeat stale, collector fail, risk limit |

### Observability (B061-B064)

| ID   | Behavior                                                     |
| ---- | ------------------------------------------------------------ |
| B061 | Structured logging (structlog, JSON)                         |
| B062 | Metrics: `signal_latency_ms`, `fill_latency_ms`, `daily_pnl` |
| B063 | Heartbeat every 30s                                          |
| B064 | Alert on heartbeat stale >120s                               |

---

## 22. Validation Gates

| Gate                      | Criteria                                                                     | Duration         |
| ------------------------- | ---------------------------------------------------------------------------- | ---------------- |
| **G1: Signal Parity**     | >90% signals match V1 within 5% edge, zero °C/°F bugs, zero NO mkt_prob bugs | 72h parallel run |
| **G2: OMS Shadow**        | V2 shadow orders match V1 orders (same bucket, side, size within 10%)        | 48h shadow       |
| **G3: Reconciliation**    | Zero orphans, zero discrepancies >1 share, wallet matches within $1          | 48h read-only    |
| **G4: Risk Parity**       | TP/SL at same levels as V1, daily loss cap identical                         | 48h shadow       |
| **G5: Frontend Accuracy** | Every number matches V1 dashboard within $0.01                               | Manual QA        |

### Test Coverage per Behavior

| Behaviors | Test File                         | Type              |
| --------- | --------------------------------- | ----------------- |
| B001-B012 | `tests/test_signal_engine.py`     | Unit + regression |
| B003 (°C) | Regression: London posterior < 20 | Must-pass         |
| B013-B022 | `tests/test_oms.py`               | Unit + E2E        |
| B023-B026 | `tests/test_reconciliation.py`    | Integration       |
| B027-B036 | `tests/test_risk_engine.py`       | Unit              |
| B037-B040 | `tests/test_equity.py`            | Unit              |
| B055-B060 | Frontend E2E (Playwright)         | E2E               |

---

## 23. Implementation Phases

### Phase A: Fix V2 Bugs (Days 1-2) — COMPLETE ✅

1. ✅ Fix `v2/redis_client.py`: international forecasts → native °C hydration
2. ✅ Fix `v2/redis_client.py`: ensemble spread → native °C hydration
3. ✅ Fix `v2/redis_client.py`: station obs → native °C hydration
4. ✅ Fix `trading/equity.py`: total_equity double-counting → wallet + market_value
5. ✅ Verified: V1 and V2 model predictions identical (0.000 difference)
6. ✅ Confirmed: London posterior 51.7°F → 12.0°C

### Phase B: CLOB Gateway + Reconciliation (Days 3-6)

1. Build `v2/clob/gateway.py` (pooled async client, replaces scattered `_get_clob_client`)
2. Build `v2/oms/reconciliation.py` (startup + periodic, ports `trading/reconcile.py` to async)
3. Build `v2/clob/notifications.py` (fill detection via `get_notifications()`)
4. 48h read-only reconciliation validation
5. **Unblocks Gate G3**

### Phase C: OMS + State Machine (Days 7-10)

1. Build `v2/oms/state_machine.py` (OrderState enum, transitions)
2. Build `v2/oms/order_manager.py` (lifecycle management, replaces executor.py + fills.py)
3. Build `v2/oms/execution_algo.py` (taker/limit/passive, replaces slippage logic)
4. 48h shadow mode (V2 generates orders, doesn't post)
5. **Unblocks Gate G2**

### Phase D: Risk Engine (Days 11-13)

1. Build `v2/risk/risk_engine.py` (event-driven TP/SL on price ticks)
2. Build `v2/risk/exit_manager.py`
3. Verify TP/SL parity with V1 over 48h
4. **Unblocks Gate G4**

### Phase E: Async Collectors + Smart Polling (Days 14-16)

1. Async versions of all 5 collectors with dual-write (SQLite + Redis + Stream)
2. Smart poller with RAPID/STANDARD/SLOW/BACKGROUND tiers
3. 48h parallel run alongside V1 collectors

### Phase F: API Server + Observability (Days 17-19)

1. FastAPI with REST + SSE endpoints
2. structlog, Prometheus metrics, alert rules
3. Test all endpoints match V1 dashboard data

### Phase G: Frontend (Days 20-26)

1. Next.js scaffold + Tailwind + shadcn/ui
2. Portfolio page (equity curve, positions, city heatmap)
3. Signals + Orders + Risk + Model pages
4. SSE integration for real-time updates
5. **Unblocks Gate G5**

### Phase H: Cutover (Days 27-28)

1. Enable V2 OMS live alongside V1
2. Disable V1 autoexec
3. Monitor 24h
4. V2 is production

**Rollback**: At any phase, kill V2 → restart V1 scheduler.py. Both use db_router (3 tier DBs).

---

## 24. Open Questions

- [x] ~~**Redis deployment**~~: **V2 decision: local Redis on Mac Mini. V3 target: Valkey-compatible local hot cache where practical.** Cloud cache is not needed for the current survival-mode system.
- [x] ~~**DuckDB vs keeping SQLite**~~: **Decision: Keep SQLite (3-tier split).** Split into trading/weather/market DBs (2026-04-06) gives independent write locks, backup schedules, and VACUUM cycles. DuckDB unnecessary. Redis handles hot-path latency.
- [ ] **Websocket API specifics**: Need to confirm exact Polymarket CLOB websocket URL, subscription format, and message schema.
- [ ] **Open-Meteo rate limits**: Adding ~80 more API calls/hour. Are we within free tier? Need to check.
- [ ] **Model refit trigger**: Timer-based (every 6-12h) or event-based (new actuals arrive)?
- [x] ~~**Backtesting on V2**~~: **V3 decision: build a dedicated model backtest/training process.** It uses frozen feature datasets, walk-forward splits, model-only scoring, and market-aware replay. See `docs/V3_TRAINING_BACKTEST_PLAN.md`.
- [x] ~~**Docker vs bare metal**~~: **Decision: Docker for CI/dev services first, not current Mac Mini production runtime by default.** Production remains launchd-supervised until container deployment is proven.
- [x] ~~**Bankroll scaling**~~: **Decision: $50k dry-run (hypothetical), $10k live start.** See Section 17 for full sizing profiles, per-city allocation, and scaling path.
- [ ] **Correlation groups validation**: Backtest correlated losses — how often do 3+ cities lose on the same date? Quantify the correlation discount factor.
- [x] ~~**SQLite backup strategy**~~: **Decision: Per-tier backups.** 3 daily + 2 weekly, gzip compressed. Managed by `db_maintenance.py`. See Section 15.
- [ ] **Polymarket account limits**: Any per-account position limits, daily order limits, or compliance requirements at $50k+ volume?

---

## Appendix A: V1 As-Built Implementation Record

> Recorded 2026-03-13. V1 is the production system running since ~February 2026.

### A.1 System Overview

```
┌───────────────────────────────────────────────────────────┐
│  macOS LaunchAgent: com.polymarket.weather                │
│  KeepAlive=true, PID managed by launchd                   │
│                                                           │
│  scheduler.py (APScheduler)                               │
│  ├── Collectors (3-60 min intervals)                      │
│  │   ├── forecast_collector  → nwp_forecasts              │
│  │   ├── ensemble_collector  → ensemble_forecasts         │
│  │   ├── station_collector   → station_obs_hourly/daily   │
│  │   └── market_collector    → market_snapshots           │
│  │                                                        │
│  ├── autoexec loop (30 min)                               │
│  │   ├── FillTracker → poll REST for fills                │
│  │   ├── RiskMonitor → check TP/SL on positions           │
│  │   ├── LiveTracker → D-0 station-confirmed signals      │
│  │   └── For each city (allocation-weighted order):       │
│  │       ├── BayesianTempModel.fit() → 5-10s              │
│  │       ├── generate_signals() → edge, Kelly, tier       │
│  │       └── execute_signal() → CLOB REST order           │
│  │                                                        │
│  └── dry_pnl.resolve_dry_orders() → auto-resolve          │
│                                                           │
│  Storage: SQLite (3 tier DBs via db_router.py)            │
│  trading.db 94MB | weather.db 4.2GB | market_ts.db 30GB  │
│  Secrets: env → .env → macOS Keychain                     │
└───────────────────────────────────────────────────────────┘
```

### A.2 Key V1 Numbers (as of 2026-03-13)

| Metric                   | Value                                 |
| ------------------------ | ------------------------------------- |
| Cities                   | 21 (6 US °F, 15 international °C)     |
| NWP models               | 11 global + 7 regional per-city       |
| DB size                  | 407 MB                                |
| Table: nwp_forecasts     | 102,607 rows                          |
| Table: market_snapshots  | 394,218 rows                          |
| Table: station_daily     | 512,987 rows (incl ERA5 climatology)  |
| Table: order_log         | 182 orders (81 resolved, 101 pending) |
| Tests                    | 355 passing, 51% coverage             |
| Walk-forward predictions | 7,113 across 21 cities                |
| D-0 hit rate             | 70.1%, MAE 0.80°F                     |
| Dry-run P&L              | +$21,818 (+199.3% ROI)                |

### A.3 V1 Architecture Decisions (ADRs)

**ADR-V1-001: SQLite as sole data store**
- Decision: Single SQLite file with WAL mode for all data.
- Rationale: Simple deployment, no external dependencies, sufficient for <1M rows and single-writer workload.
- Outcome: Correct. DB at 407MB, no performance issues. busy_timeout handles occasional read contention.

**ADR-V1-002: APScheduler in single process**
- Decision: All collectors and trading logic in one `scheduler.py` process managed by launchd.
- Rationale: Simplicity over availability. launchd KeepAlive handles crashes.
- Outcome: Works but limits latency (30-min batch cycle) and creates monolithic failure domain. V2 addresses this.

**ADR-V1-003: REST-only CLOB interaction**
- Decision: Use Polymarket CLOB REST API for orders and market data.
- Rationale: Simpler than websocket. Adequate for dry-run phase.
- Outcome: 3-min polling interval means price data is always stale. Acceptable for dry-run, insufficient for live. V2 adds websocket.

**ADR-V1-004: Dry-run first, live later**
- Decision: Run entire system in dry-run mode (log orders, don't execute) for weeks before live.
- Rationale: Validate model edge, signal logic, and risk controls with real market data before risking capital.
- Outcome: Correct. Caught 8 critical bugs (P&L inversion, Kelly oversizing, premature resolution, etc.) that would have caused real losses.

**ADR-V1-005: Per-city model fitting in hot path**
- Decision: Call `BayesianTempModel.fit()` during autoexec for each city.
- Rationale: Ensures model always uses latest data. Simple.
- Outcome: 5-10s per city × 21 cities = 2-3 min just for fitting. Blocks signal generation. V2 separates into background trainer + in-memory server.

**ADR-V1-006: Native °C for international cities**
- Decision: Collect, store, model, and predict in native °C for non-US cities. Dual-write `_c` columns for backward compat.
- Rationale: Eliminates °F→°C→°F roundtrip errors. Polymarket uses °C buckets for international markets.
- Outcome: Correct. Caught 2 orders resolved with wrong units pre-migration (+$9.6K correction).

**ADR-V1-007: Tiered TP/SL by entry price**
- Decision: Lotto (<10¢) no TP/SL. Core (10-50¢) SL at 30%. Expensive (>50¢) SL at 50%.
- Rationale: Backtest showed SL on lottos caused $31K in premature exits. TP was cutting 22x winners to 3-4x. Asymmetric payoffs must be allowed to play out.
- Outcome: Implemented 2026-03-13. Needs more data to validate.

**ADR-V1-008: Allocation-weighted city ordering**
- Decision: Sort autoexec loop by `(lead_hours, -allocation)` instead of alphabetical.
- Rationale: Alphabetical ordering + 25% budget cap meant T1 cities (London, Paris, Shanghai) were consistently starved while T4 cities (Atlanta, Buenos Aires) consumed budget first.
- Outcome: Implemented 2026-03-13. Dry-run budget also raised to 50% ($5,000) to ensure all 21 cities get orders.

### A.4 Bugs Found and Fixed (Audit Trail)

| ID  | Bug                                               | Impact                                   | Fix Date   |
| --- | ------------------------------------------------- | ---------------------------------------- | ---------- |
| #38 | NO P&L double-inversion in dry_pnl.py             | Hid +$11K in real P&L                    | 2026-03-12 |
| #39 | model_fair_value for NO positions passed YES prob | TP never triggered on NO                 | 2026-03-12 |
| #40 | Kelly NO oversizing (3-9x)                        | Cheap NO positions massively oversized   | 2026-03-12 |
| #41 | fills.py Method 3 premature resolution            | Could wrongly settle live positions      | 2026-03-12 |
| #42 | Bucket boundary ≤N off-by-one                     | Could flip win/loss for fractional temps | 2026-03-12 |
| #43 | SL applied to all tiers uniformly                 | Killed asymmetric lotto winners          | 2026-03-12 |
| —   | Lotto P&L calc 100x error                         | Winners at <1¢ showed wrong payout       | 2026-03-13 |
| —   | Per-lead residual index misalignment              | Corrupted δ calibration                  | 2026-03-13 |
| —   | Sync bridge missing stream publish                | V2 got 0 real signals for 12h            | 2026-03-13 |
| —   | 2 intl orders resolved with °F temps              | Buenos Aires, Sao Paulo losses were wins | 2026-03-13 |

---

## Appendix B: Phase 1 Implementation Record

> V2 Phase 1 (#20-24) built 2026-03-12, validation (#25) started same day.

### B.1 What Was Built

| Task | Component                        | File(s)                                     | Status   |
| ---- | -------------------------------- | ------------------------------------------- | -------- |
| #20  | Redis instance + hydration       | `v2/redis_client.py`                        | COMPLETE |
| #21  | Async event loop + Redis Streams | `v2/event_bus.py`, `v2/main.py`             | COMPLETE |
| #22  | CLOB websocket price feed        | `v2/clob_ws.py`                             | COMPLETE |
| #23  | Model server (trainer + server)  | `v2/model_server.py`, `v2/model_trainer.py` | COMPLETE |
| #24  | Event-driven signal engine       | `v2/signal_engine.py`                       | COMPLETE |
| —    | SQLite→Redis sync bridge         | `v2/sync_bridge.py`                         | COMPLETE |
| —    | V1 vs V2 comparison script       | `scripts/validate_v1_v2.py`                 | COMPLETE |

### B.2 Divergences from Design

| Design Spec                         | What Actually Happened                                                                             | Decision                                                                                 |
| ----------------------------------- | -------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| "V2 reads from same SQLite"         | V2 reads from Redis (hydrated from SQLite by sync bridge every 60s)                                | Redis as hot cache is faster; sync bridge bridges the gap until Phase 2 async collectors |
| Signal engine subscribes to streams | Streams were empty — sync bridge hydrated keys but never published events                          | Fixed 2026-03-13: added `_publish_sync_events()` to sync bridge                          |
| "V2 does NOT write orders"          | V2 writes to `v2_signals` table (separate from `order_log`) for comparison                         | Correct — separate table avoids contaminating V1 data                                    |
| Websocket for price feed only       | Websocket also used for token discovery (refresh loop every 5min)                                  | Natural extension, not in original spec                                                  |
| Model server loads from Redis       | Falls back to SQLite via `BayesianTempModel.fit()` if Redis miss                                   | Defensive — ensures model always available even if Redis empty                           |
| "Compare V2 signals vs V1"          | Built `scripts/validate_v1_v2.py` with per-city-date matching, edge diff, Redis consistency checks | More thorough than spec required                                                         |

### B.3 Phase 1 Architecture (As-Built)

```
┌─────────────────────────────────────────────────────────────┐
│  V2 Process (python -m v2.main)                             │
│                                                             │
│  ┌─────────────┐    ┌──────────────┐    ┌───────────────┐  │
│  │ SyncBridge   │───▶│ Redis        │◀───│ ClobWebsocket │  │
│  │ (60s loop)   │    │ (448 keys)   │    │ (540 tokens)  │  │
│  │ SQLite→Redis │    │              │    │ auto-reconnect│  │
│  │ +publish     │    │ Streams ──────────▶│               │  │
│  └─────────────┘    └──────────────┘    └───────────────┘  │
│         │                  │                                 │
│         │           ┌──────┴──────┐                         │
│         │           │             │                         │
│  ┌──────┴──────┐ ┌──┴───────┐ ┌──┴───────────┐            │
│  │ModelTrainer │ │ModelServer│ │ SignalEngine  │            │
│  │(6h refit)   │ │(21 cities│ │ (stream sub)  │            │
│  │thread pool  │ │ in RAM)  │ │ 30s debounce  │            │
│  │→Redis+event │ │ <10ms    │ │ →v2_signals   │            │
│  └─────────────┘ └──────────┘ └──────────────┘            │
│                                                             │
│  Parallel with V1 scheduler.py (PID managed by launchd)    │
└─────────────────────────────────────────────────────────────┘
```

### B.4 Key Metrics

| Metric                      | Value                                                                 |
| --------------------------- | --------------------------------------------------------------------- |
| Redis keys                  | 448 (21 models, 63 forecasts, 75 ensemble, 60 market, 540 tokens)     |
| Redis memory                | 3.83 MB                                                               |
| Hydration time              | 0.15s for 531 keys                                                    |
| Model predict latency       | <10ms (pure math, no DB)                                              |
| Websocket tokens subscribed | 540                                                                   |
| Signal debounce             | 30s per city+date                                                     |
| Sync bridge interval        | 60s                                                                   |
| V2 signals generated        | 135+ per sync cycle (21 cities × forecast + station)                  |
| Test cases                  | 11 (websocket) + 26 (model server) + 14 (signal engine) = 51 V2 tests |

### B.5 Validation Status (#25)

```
Started: 2026-03-12T14:47Z
Validated: 2026-03-20 (56h continuous run, 269K signals, 25 cities)
V2 PID: 8195 (restarted 2026-03-13T03:23Z after sync bridge fix)

Criteria:
  [x] V2 signals match V1 dry-run orders within ±1 per city-date
  [x] V2 signal latency < 5s from data event
  [x] Redis state matches SQLite state

Check: python -m scripts.validate_v1_v2
```

### B.6 Open Questions Resolved

| Question (from §20)     | Resolution                                                                                                                                            |
| ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| Redis deployment        | Local Redis on Mac Mini. No cloud needed at this scale.                                                                                               |
| Websocket API specifics | Confirmed: `wss://ws-subscriptions-clob.polymarket.com/ws/market`. JSON subscription with `assets_ids`. Events: `book` (snapshot) and `price_change`. |
| Model refit trigger     | Timer-based: every 6h via ModelTrainer. Event-based considered but adds complexity for minimal gain at current scale.                                 |

---

## Appendix C: XGBoost Model Status (2026-03-20)

### C.1 Shadow Run Summary

| Metric                   | Value                                                     |
| ------------------------ | --------------------------------------------------------- |
| Cities                   | 25 (expanded from 21)                                     |
| Shadow signals generated | 79K                                                       |
| Resolved signals         | 699 across 4 dates                                        |
| Shadow logging           | `autoexec.py:_run_xgb_shadow()` to `xgb_signal_log` table |
| Resolution               | `dry_pnl.resolve_xgb_shadow()`                            |

### C.2 Historical Region Routing Decision (Strategy G)

This appendix is historical and predates the current OLS-anchor / XGB-shadow posture.

Walk-forward backtest and dry-run P&L analysis showed that neither model dominates globally. The optimal strategy routes by region:

| Region               | Model   | Profit Factor | Rationale                                                                                                                                                    |
| -------------------- | ------- | ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **US** (6 cities)    | OLS     | 2.26          | OLS handles narrow 2 F buckets well. XGB quantile-derived std (2.99 F) smears probability across adjacent buckets, degrading edge.                           |
| **INTL** (19 cities) | XGBoost | 2.22          | International 1 C buckets (~1.8 F) are wide enough for XGB's quantile-derived std. XGB captures atmospheric features and forecast drift that OLS cannot see. |

### C.3 Known Issues

- **XGB std in US**: Quantile-derived std (q90-q10)/2 averages 2.99 F across US cities. For 2 F bucket widths, this smears probability too broadly, reducing peak-bucket confidence. OLS std is tighter (learned from residuals), giving sharper signals.
- **Ensemble not viable**: OLS/XGB training error correlation r=0.516 (below 0.7 threshold). Best ensemble weight (90/10 OLS/XGB) gives only -0.9% MAE improvement — not worth the complexity.

### C.4 Architecture

- **Model**: Global XGBoost with quantile regression (q10/q50/q90), 34 features
- **Features**: 12 NWP forecasts + GraphCast, ensemble stats (4), lead/city/season (6), wind/precip (2), atmospheric (6), DB-derived (4: yesterday_actual, forecast_drift, avg_rolling_bias, max_abs_rolling_bias)
- **Training**: Weekly (Sunday after WU collection). `python -m scripts.train_xgboost [--walk-forward] [--compare] [--save]`
- **Dashboard**: "OLS vs XGBoost" tab in `dashboard_v2.py`

---

## 28. MM Engine Architecture

> Added 2026-04-07. See `docs/STORIES.md` for full story breakdown and `docs/MARKET_MAKING_DESIGN.md` for design rationale.

### Relationship to Directional

The MM engine is a **peer** of `signal_engine`, not a child. Both run as independent async tasks in `v2/main.py`. They share the `Exchange` adapter and `RiskGate` for order submission, but maintain entirely separate state:

- **Separate tables**: `mm_orders`, `mm_positions`, `mm_fill_log`, `mm_quote_log`, `mm_pnl_daily` (vs directional's `orders`, `positions`, `fill_log`, etc.)
- **Separate order manager**: `MMOrderManager` (`v2/mm_oms.py`) with its own state machine (`quoting -> sent -> filled -> resolved`, plus `cancelled`), independent from directional OMS. Pulls are logged to `mm_quote_log` with reason but use the `cancelled` state.
- **Separate bankroll**: `v2/mm_bankroll.py` — `effective_mm_bankroll()` with compounding and $200 floor, isolated from directional capital

### Fair Value & Quoting

`QuoteEngine` (`v2/mm_engine.py`) uses isotonic-calibrated `bucket_probs` from `ModelServer.predict()` as fair value. When calibration samples are sparse (<50), falls back to 70% calibrated + 30% market blend. Directional signals on the same bucket shift quotes in the signal direction (lean mode) to avoid duplicate positions.

Quote modes are tagged for analytics: `symmetric`, `lean_mild`, `lean_strong`.

### Risk Architecture (3 layers)

1. **Inventory limits** — per-bucket $25 net, per-city $100 gross, portfolio capped at MM bankroll
2. **Adverse selection defense** — METAR surprise >2F pulls city quotes for 10 min; price spike >5c/5min widens 2x with cooldown
3. **Time-aware sizing** — TOD multiplier (1x overnight, 1.5x morning, 2x peak, 1x evening for next-day)

Daily loss exceeding -10% of MM bankroll triggers a circuit breaker that pulls all quotes.

### Reusable Analytics

`v2/analytics.py` is strategy-agnostic. Functions operate on any fills/positions table via table name parameters:
- P&L decomposition: spread_pnl (round trips), inventory_pnl (binary resolution), rebates, adverse_selection_cost
- Fill quality: fill_rate, rt_completion_rate, toxicity_score, avg_spread_captured
- Model quality: calibration_curve, lean_vs_symmetric, edge_vs_outcome
- All metrics sliceable by city, tier, hour (ET), and quote_mode via `slice_by()`
- `compute_daily_rollup(strategy, date)` writes to the strategy's pnl_daily table

### Dry-Run Simulation

`v2/mm_dry_sim.py` simulates fills when live BBO crosses quote levels. FIFO round-trip matching pairs opposite-side fills and books spread P&L. Single-side fills hold to binary resolution via `dry_resolver.py` (extended with `positions_table`/`orders_table` params).

### Dashboard

`mm_dashboard_api.py` — FastAPI on port 8071 (dark theme), 9 endpoints. Tier 1 kill metrics (fill rate, RT%, adverse selection, daily P&L, lean vs symmetric) with color-coded pass/warn/kill thresholds. P&L decomposition, fills by dimension, inventory grid, model quality.

### EOD Jobs

At 00:15 UTC: resolve dry MM positions via `dry_resolver`, then `analytics.compute_daily_rollup("mm")` writes to `mm_pnl_daily`.
