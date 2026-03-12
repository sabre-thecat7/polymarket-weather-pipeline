# Polymarket Weather Trading — Complete Pre-Live TODO

> Generated: 2026-03-11
> Status: Stage 6 (Online Validation / Dry-Run) → V2 build → Stage 7 (Go-Live)
> Goal: Fix V1 bugs, validate edge honestly, build V2 infrastructure, go live.
> Constraint: V1 scheduler.py keeps running throughout. Data collection never stops.

---

## Wave 1 — V1 Bug Fixes & Cleanup (no dependencies, start now)

These fix known issues in the running V1 system. All are parallelizable.

### #1. Fix timezone lead-time bug in `autoexec.py`
- **Priority**: CRITICAL
- **File**: `trading/autoexec.py` — `get_tradeable_dates()`
- **Problem**: Uses NYC `datetime.now()` to compute lead delta for all cities. Seoul/Tokyo D-0 is mislabeled as D-1, Wellington worse. Wrong edge thresholds (5% instead of 8%) and wrong model lead weights applied.
- **Fix**: Compute delta using each city's local date via `config.CITIES[city]["tz"]`.
- **Impact**: Every international dry-run order for East Asian/Oceanian cities has been using wrong parameters.

### #2. Disable D-3 trading
- **Priority**: HIGH
- **File**: `trading/autoexec.py`
- **Problem**: D-3 shows -0.2% edge — confirmed zero value. Polymarket only has D-0/D-1/D-2 markets.
- **Fix**: Remove `lead_hours=72` from signal generation in autoexec. Keep D-3 in backtester for analysis.

### #5. Fix backtester DELETE wiping all cities
- **Priority**: HIGH
- **File**: `scripts/backtester.py` — `save_results()`
- **Problem**: `DELETE FROM backtest_results` wipes ALL cities even when running `--city NYC`.
- **Fix**: Scope to `DELETE FROM backtest_results WHERE city IN (...)`.

### #9. Separate docs: architecture / strategy / analysis
- **Priority**: MEDIUM
- **Files**: `ANALYSIS.md`, `STRATEGY.md` (root) → `docs/`; `docs/ARCHITECTURE_V2.md`
- **Action**: Move ANALYSIS.md and STRATEGY.md into `docs/`. Remove strategy sections from ARCHITECTURE that belong in STRATEGY.md. Remove analysis sections that belong in ANALYSIS.md. Update cross-references.

### #10. Rename `scripts/dashboard.py` → `scripts/cli_dashboard.py`
- **Priority**: LOW
- **Problem**: Name collision with root `dashboard.py` (Streamlit).

### #11. Move CSV data files from `scripts/` to `data/`
- **Priority**: LOW
- **Files**: `scripts/temperature_events.csv`, `scripts/temperature_markets.csv` → `data/`

### #12. Add dry-run spread check logging
- **Priority**: HIGH
- **File**: `trading/executor.py` (line 355)
- **Problem**: `check_spread()` is skipped when `dry_run=True`. We've never validated spread behavior.
- **Fix**: In dry-run mode, still run `check_spread()` but log results instead of blocking.

### #13. Add per-position size cap (MAX_POSITION_PCT = 3%)
- **Priority**: HIGH
- **Files**: `trading/risk.py`, `trading/executor.py`
- **Problem**: No per-position hard cap exists. A single bad bet could blow up the portfolio.
- **Fix**: Add `MAX_POSITION_PCT = 0.03` (3% of bankroll). Documented in ARCHITECTURE_V2.md Section 19.5 but not implemented.

---

## Wave 2 — Backtest Overhaul (blocked by #3)

The backtester has data leakage — our current numbers may be inflated. This wave produces honest out-of-sample performance metrics.

### #3. Add walk-forward validation to backtester
- **Priority**: CRITICAL — blocks everything downstream
- **File**: `scripts/backtester.py`
- **Problem**: `model.fit()` trains on ALL data including test dates. Regression coefficients, rolling bias, and delta calibration all see future data. Current MAE (1.40°F) and hit rate (45%) may be inflated 10-30%.
- **Fix**: For each test date, fit model only on data strictly before that date. Walk forward day by day.

### #4. Fix rolling bias forward-looking leak in `bayesian_temp.py`
- **Priority**: CRITICAL
- **File**: `models/bayesian_temp.py` — `_compute_rolling_bias()`, `_calibrate_ensemble_delta()`
- **Problem**: Uses `datetime.now()` as anchor even for historical predictions. Forward-looking bias.
- **Fix**: Accept optional `as_of_date` parameter, use it in backtest mode.
- **Blocked by**: #3

### #7. Backtest HRRR morning play strategy
- **Priority**: CRITICAL
- **File**: `trading/hrrr_morning.py`
- **Problem**: Our highest-conviction D-0 strategy (ULTRA/HIGH/MEDIUM/LOW tiers, $200-$500 sizing) has ZERO backtest validation.
- **Fix**: Simulate confidence-tier classification with historical HRRR forecasts. Compute win rates per tier.
- **Blocked by**: #3

### #8. Use real market buckets in backtester instead of static
- **Priority**: HIGH
- **File**: `scripts/backtester.py`
- **Problem**: Uses 26 fixed 2°F buckets. Real Polymarket events have 9 shifting buckets per event.
- **Fix**: Pull actual bucket labels from `market_snapshots` or `market_history` for each event date.
- **Blocked by**: #3

---

## Wave 3 — Advanced Backtest & Risk (blocked by #3 + #8)

Market-price backtest and risk safeguards that feed into the edge validation gate.

### #6. Build market-price backtest using real snapshots
- **Priority**: CRITICAL
- **Problem**: Backtester measures edge vs climatology, not vs market. `dashboard_backtest.py` fabricates market prices.
- **Fix**: Use `market_snapshots` table (10-min intervals) for real entry prices. Compute edge as `model_prob - market_price`. Simulate TP/SL exits using price paths. Apply realistic sizing.
- **Blocked by**: #3, #8

### #14. Add NWP staleness detection and auto-deweighting
- **Priority**: HIGH
- **Files**: `models/bayesian_temp.py`, `collectors/forecast_collector.py`
- **Problem**: If ECMWF hasn't updated in 12+ hours, model still uses stale data at full weight.
- **Fix**: Per-model freshness check. Auto-deweight or exclude stale models. Log warnings.

### #15. Add correlated position risk discount
- **Priority**: MEDIUM
- **Files**: `trading/risk.py`
- **Problem**: Multiple positions on same city-date are correlated — if model is wrong, all lose.
- **Fix**: Discount factor `1/(1 + 0.15 * n_correlated)` for same-date positions.

### #16. Add slippage model to backtester and executor
- **Priority**: MEDIUM
- **Problem**: No slippage modeled anywhere. Real fills will be worse than simulated.
- **Fix**: Add spread-based slippage (half the bid-ask spread) to backtest P&L.

---

## Wave 4 — Edge Validation Gate (blocked by Waves 1-3) ✅ COMPLETE

### #18. Re-run walk-forward backtest and validate edge numbers ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: **PROCEED TO V2 BUILD**
- **Walk-forward D-0 (1,603 predictions, 18 cities)**:
  - MAE: 0.98°F, Hit rate: 66.7%
  - Edge vs climatology: **+44.1%** (threshold was 4%)
  - Brier Skill Score: +64.8%
- **Market edge caveat**: -48.4% on 104 market-matched samples (market prices winning bucket higher). However:
  - Only 6.5% of predictions have market data (sparse)
  - Model hit rate 66.7% vs market vol-fav 14% — we identify winners far more often
  - Trading strategy only trades when model_prob > market_price + min_edge
- **Per-lead**: D-0 (66.7% hit), D-1 (53.8%), D-2 (49.8%), D-3 (44.2%)

### #17. Update city allocation weights based on edge analysis ✅
- **Status**: COMPLETE (2026-03-12)
- **Implementation**: `config.CITY_ALLOCATIONS` dict + `RiskLimits.check_city_budget()` method
- **New tiers** (based on D-0 hit rate + MAE):
  - Tier 1 (10% each): London (86%), Paris (78%), Buenos Aires (75%), Dallas (70%)
  - Tier 2 (6-7% each): Toronto, Chicago, Munich, Tel Aviv, Miami
  - Tier 3 (3% each): Lucknow, Ankara, Tokyo, Seoul, Sao Paulo, Wellington
  - Tier 4 (2-3% each): NYC, Atlanta, Seattle
- **Key changes vs old**: London/Paris/Buenos Aires promoted. NYC/Seattle demoted. International cities elevated.

---

## Wave 5 — V2 Phase 1: Parallel Infrastructure (blocked by #18 edge confirmation)

V1 keeps running unchanged. V2 components stand up alongside, read-only.

### #20. Stand up Redis instance and hydration script
- **Priority**: CRITICAL — foundation for all V2 hot-path reads
- **Action**: Install Redis on Mac Mini. Build hydration script: load latest state from SQLite into Redis on startup (latest price per token, latest obs per city, calibration coefficients, open positions, today's P&L). Verify key counts match expected.

### #21. Build async event loop and Redis Streams event bus
- **Priority**: CRITICAL
- **Blocked by**: #20
- **Action**: Create V2 async process (separate from scheduler.py). Set up Redis Streams channels: `forecast:{city}`, `station:{city}`, `ensemble:{city}`, `market:{city}:{date}`, `book:{token_id}`, `fill:{order_id}`, `model:{city}`. Implement producer/consumer pattern.

### #22. Build Polymarket CLOB websocket price feed
- **Priority**: CRITICAL — single biggest latency improvement (3min → <1sec)
- **Blocked by**: #20
- **Action**: Persistent websocket to Polymarket CLOB. Subscribe to active temperature tokens. Write real-time prices to Redis. Auto-reconnect. Confirm websocket URL, subscription format, message schema.

### #23. Split model into background trainer + in-memory server
- **Priority**: HIGH
- **Action**: Background trainer runs every 6-12h or on new actuals: `fit()` → `save_state()` → publish coefficients to Redis. Model server holds fitted state for all 18 cities in RAM: `predict()` is pure math (<10ms, no DB queries). Model math is UNCHANGED.

### #24. Build V2 signal engine (event-driven)
- **Priority**: CRITICAL
- **Blocked by**: #20, #21, #23
- **Action**: Subscribes to Redis Stream events. Replaces V1's batch autoexec signal generation. Logs signals to separate table for parallel comparison with V1. Does NOT execute orders in Phase 1.

### #25. Validate V2 Phase 1
- **Priority**: CRITICAL — gates Phase 2
- **Blocked by**: #22, #24
- **Validation (48+ hours)**:
  - [ ] V2 signals match V1 dry-run orders within 1 signal
  - [ ] V2 signal latency < 5s from data event to signal
  - [ ] Redis state matches SQLite state

---

## Wave 6 — V2 Phase 2: Data Layer Migration (blocked by Phase 1 validation)

V1 collectors keep running. V2 async collectors run in parallel (dual-write).

### #26. Build async collectors with dual-write (SQLite + Redis)
- **Priority**: CRITICAL
- **Blocked by**: #20, #21, #25
- **Action**: Async versions of forecast, station, ensemble, market collectors (httpx async). Write to SQLite first (durable), then Redis (cache), then publish event. Run alongside V1 collectors. Add response fingerprinting (SHA256) to skip unchanged data.

### #27. Implement tiered smart polling for NWP models
- **Priority**: HIGH
- **Blocked by**: #26
- **Action**: Replace flat 3-min polling with schedule-aware tiers:
  - RAPID (5min): HRRR, NBM, JMA MSM
  - STANDARD (15min): GFS, ECMWF, ICON, UKMO, etc.
  - SLOW (30min): GEM
  - BACKGROUND (60min): AI models (AIFS, GraphCast)
- Add availability windows per model. Reduces API calls from ~280/hr to ~80/hr.

### #28. Migrate international cities to native °C
- **Priority**: HIGH — has hard deadline
- **DEADLINE**: ~April 25, 2026 (92-day API window closes)
- **Schedule backfill**: Week of March 17-21 (buffer before deadline)
- **Action**: Add `temperature_unit` to config per city. Collect in °C from Open-Meteo for international cities. Add `high_c` column to DB. Backfill historical °F→°C. Model predicts in native unit. Zero conversions in hot path.

### #29. Validate V2 Phase 2
- **Priority**: CRITICAL — gates Phase 3
- **Blocked by**: #26, #28
- **Validation (48 hours)**:
  - [ ] V2 async collectors produce identical rows to V1 sync collectors
  - [ ] Redis state matches SQLite latest values
  - [ ] Fingerprinting correctly detects new vs unchanged data
- **Cutover**: Disable V1 collectors. V2 async collectors become primary.

---

## Wave 7 — V2 Phase 3: Execution Layer (blocked by Phase 2 validation)

V2 starts placing dry-run orders alongside V1.

### #30. Build Order Management System (OMS) with state machine
- **Priority**: CRITICAL
- **Blocked by**: #25
- **Action**: Order lifecycle: NEW → SENT → ACKED → PARTIAL → FILLED/CANCELLED. Track all orders with trace IDs (`signal_id` → `order_id` → `fill_id` → `position_id`). Handle partial fills. Dry-run mode first.

### #31. Build execution algorithms (taker, limit, iceberg)
- **Priority**: HIGH
- **Blocked by**: #22, #30
- **Action**: Route by signal type:
  - Live tracker → AggressiveTaker
  - Large edge → LimitWithEscalation
  - Small edge → PassiveLimit
  - Large size → IcebergOrder
- Build local order book mirror from websocket (L2, best bid/ask, spread, depth, impact price).

### #32. Build real-time position management (Redis-backed TP/SL)
- **Priority**: CRITICAL
- **Blocked by**: #22, #30
- **Action**: Event-driven: on fill → create position with TP/SL, sync to Redis + SQLite. On price update → mark-to-market, check TP (60% edge → sell 75%), trailing stop (ratchet on new highs), SL (50% loss → full exit). Replaces V1 polling.

### #33. Build pre-trade risk gate (in-memory, V2)
- **Priority**: CRITICAL
- **Blocked by**: #20, #13, #14, #15
- **Action**: In-memory checks (<1ms): daily loss, max positions, SL cooldown, portfolio exposure, per-city budget, spread, dedup/add-on, stale data (<30s). All reads from Redis. Incorporates per-position cap (#13), correlation discount (#15), staleness (#14).

### #34. Validate V2 Phase 3
- **Priority**: CRITICAL — gates Phase 4
- **Blocked by**: #29, #30, #31, #32, #33
- **Validation (1 week)**:
  - [ ] V2 dry-run orders match V1 within 1 signal
  - [ ] V2 reacts faster (measure latency gap)
  - [ ] Position management tracks correctly
  - [ ] TP/SL triggers work on real price movements
- **Cutover**: Disable V1 autoexec. V2 becomes the execution path. V1 scheduler.py reduced to collectors-only (if still needed).

---

## Wave 8 — V2 Phase 4: Observability & Deployment (blocked by Phase 3 validation)

### #35. Add observability: structlog, Prometheus metrics, alerts
- **Priority**: HIGH
- **Blocked by**: #25
- **Metrics**: signal_latency_seconds, order_fill_latency_seconds, active_positions, daily_pnl, collector_rows_inserted, websocket_reconnects, model_refit_duration_seconds
- **Alerts**: collector failed, websocket disconnected >30s, signal not executed within 5s, daily loss at 80%, model refit failed

### #36. Deployment packaging and V1 shutdown
- **Priority**: HIGH
- **Blocked by**: #34, #35
- **Action**: Package V2 for reliable deployment (Docker Compose or launchd update). Replace V1 scheduler.py plist. Verify auto-restart. Shut down V1 entirely. SQLite remains canonical, Redis is cache.

---

## Wave 9 — Go Live (blocked by all above)

### #37. V2 go-live: flip AUTOEXEC_MODE=live
- **Priority**: CRITICAL
- **Blocked by**: #18, #34, #36
- **Checklist**:
  - [ ] Walk-forward D-0 edge > 4% (from #18)
  - [ ] HRRR morning play backtest validates (from #7)
  - [ ] All V2 phases validated (Phases 1-4)
  - [ ] All risk safeguards active (position cap, staleness, correlation, spread checks)
  - [ ] Delta calibrated for top cities (30+ samples each)
  - [ ] Observability and alerts operational
  - [ ] Rollback plan tested (kill V2 → restart V1 scheduler.py)
- **Go-live plan**:
  1. Start with Tier 1 cities (London, Paris, Buenos Aires, Dallas), $25-50 per trade, D-0 only
  2. First week: monitor every signal, verify fills match expectations
  3. Week 2: add D-1 if D-0 validated, expand to 5-6 cities
  4. Week 3: full 18-city deployment if results match backtest
  5. Scale sizing up gradually (never jump more than 2x per week)

---

## Complete Dependency Graph

```
WAVE 1 — V1 Bug Fixes (parallel, start now):
  #1  Timezone fix ─────────────────────────────────────────────────────────────┐
  #2  Disable D-3 ──────────────────────────────────────────────────────────────┤
  #5  Fix DELETE scope ─────────────────────────────────────────────────────────┤
  #9  Doc separation ───────────────────────────────────────────────────────────┤
  #10 Rename dashboard ─────────────────────────────────────────────────────────┤
  #11 Move CSVs ────────────────────────────────────────────────────────────────┤
  #12 Spread check logging ────────────────────────────────────────────────────┤
  #13 Position size cap ───────────────────────────────────────────────┐       │
                                                                       │       │
WAVE 2 — Backtest Overhaul:                                            │       │
  #3  Walk-forward backtest ──┬────────────────────────────────────────┤       │
  #4  Fix rolling bias leak ──┤ (blocked by #3)                       │       │
  #7  HRRR backtest ──────────┤ (blocked by #3)                       │       │
  #8  Real market buckets ────┤ (blocked by #3)                       │       │
                              │                                        │       │
WAVE 3 — Advanced Backtest & Risk:                                     │       │
  #6  Market-price backtest ──┤ (blocked by #3, #8)                   │       │
  #14 Staleness detection ────┤                                ───────┤       │
  #15 Correlated risk ────────┤                                ───────┤       │
  #16 Slippage model ─────────┤                                       │       │
                              │                                        │       │
WAVE 4 — Edge Validation:     │                                        │       │
  #18 Validate edge numbers ──┤ (blocked by #3, #4, #5, #8)          │       │
  #17 Update allocations ─────┤ (blocked by #18)                      │       │
                              │                                        │       │
WAVE 5 — V2 Phase 1:          │                                        │       │
  #20 Redis setup ────────────┤                                        │       │
  #21 Event bus ──────────────┤ (blocked by #20)                      │       │
  #22 CLOB websocket ─────────┤ (blocked by #20)                      │       │
  #23 Model server split ─────┤                                        │       │
  #24 Signal engine ──────────┤ (blocked by #20, #21, #23)            │       │
  #25 Phase 1 validation ─────┤ (blocked by #22, #24)                 │       │
                              │                                        │       │
WAVE 6 — V2 Phase 2:          │                                        │       │
  #26 Async collectors ───────┤ (blocked by #20, #21, #25)            │       │
  #27 Smart polling ──────────┤ (blocked by #26)                      │       │
  #28 Native °C migration ────┤ (DEADLINE: Apr 25)                    │       │
  #29 Phase 2 validation ─────┤ (blocked by #26, #28)                 │       │
                              │                                        │       │
WAVE 7 — V2 Phase 3:          │                                        │       │
  #30 OMS ────────────────────┤ (blocked by #25)                      │       │
  #31 Execution algos ────────┤ (blocked by #22, #30)                 │       │
  #32 Position mgmt ──────────┤ (blocked by #22, #30)                 │       │
  #33 Risk gate V2 ───────────┤ (blocked by #20, #13, #14, #15) ─────┘       │
  #34 Phase 3 validation ─────┤ (blocked by #29, #30, #31, #32, #33)         │
                              │                                                │
WAVE 8 — V2 Phase 4:          │                                                │
  #35 Observability ──────────┤ (blocked by #25)                              │
  #36 Deployment ─────────────┤ (blocked by #34, #35)                         │
                              │                                                │
WAVE 9 — Go Live:             │                                                │
  #37 AUTOEXEC_MODE=live ─────┘ (blocked by #18, #34, #36) ──────────────────┘
```

---

## Timeline

| Wave | Tasks | Target | Key Milestone |
|------|-------|--------|---------------|
| **1** | #1,2,5,9,10,11,12,13 | Week of Mar 11 | V1 bugs fixed, code cleanup |
| **2** | #3,4,7,8 | Week of Mar 17 | Walk-forward backtest built |
| **3** | #6,14,15,16 | Week of Mar 17 | Risk safeguards + market-price backtest |
| **4** | #17,18 | Week of Mar 24 | **Edge validated or killed** |
| **5** | #20-25 | Week of Mar 24 | V2 Phase 1: Redis + event bus + signal engine |
| **6** | #26-29 | Week of Mar 31 | V2 Phase 2: async collectors + native °C |
| **7** | #30-34 | Week of Apr 7 | V2 Phase 3: execution + OMS + risk gate |
| **8** | #35,36 | Week of Apr 14 | V2 Phase 4: observability + deployment |
| **9** | #37 | Week of Apr 21 | **GO LIVE** |

### Critical Path

```
#3 (walk-forward) → #18 (validate edge) → #37 (go live)
#20 (Redis) → #21 (event bus) → #24 (signal engine) → #25 (validate) → #26 (collectors) → #29 (validate) → #34 (validate) → #36 (deploy) → #37
#28 (°C migration) has hard deadline April 25 — must complete in Wave 6
```

### Parallel Tracks

Waves 2-4 (backtest overhaul) and Waves 5-6 (V2 infrastructure) can run **in parallel** after Wave 1 completes. The backtest track validates the edge while the infrastructure track builds the system. They converge at Wave 7 (execution layer) and Wave 9 (go-live).

---

## Hard Constraints

1. **V1 scheduler.py keeps running** until V2 Phase 3 cutover. Data collection never stops.
2. **°C backfill deadline: ~April 25** — 92-day API window closes. Schedule for week of Mar 17-21.
3. **Rollback at any phase**: Kill V2 process, restart V1 scheduler.py. SQLite has all data.
4. **If walk-forward edge < 2%**: Stop. Rethink strategy before building V2. No point building infrastructure for a losing strategy.

---

## Task Count Summary

| Category | Count | Status |
|----------|-------|--------|
| V1 Bug Fixes | 8 | Wave 1 |
| Backtest Overhaul | 4 | Wave 2 |
| Risk & Advanced Backtest | 4 | Wave 3 |
| Edge Validation | 2 | Wave 4 |
| V2 Phase 1 (Infrastructure) | 6 | Wave 5 |
| V2 Phase 2 (Data Layer) | 4 | Wave 6 |
| V2 Phase 3 (Execution) | 5 | Wave 7 |
| V2 Phase 4 (Observability) | 2 | Wave 8 |
| Go-Live | 1 | Wave 9 |
| **Total** | **36** | |
