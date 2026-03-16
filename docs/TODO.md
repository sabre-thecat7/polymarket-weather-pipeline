# Polymarket Weather Trading — Complete Pre-Live TODO

> Updated: 2026-03-16
> Status: Stage 6 (Online Validation / Dry-Run) → V2 build → Stage 7 (Go-Live)
> Goal: Fix V1 bugs, validate edge honestly, build V2 infrastructure, go live.
> Constraint: V1 scheduler.py keeps running throughout. Data collection never stops.
>
> **Progress**: Waves 1-4d COMPLETE (28/47 tasks). Wave 5: #20-24 COMPLETE, #25 IN PROGRESS. #28 (native °C) COMPLETE early. 32/47 tasks done, 15 remaining.
> **Live pilot running**: $3K compounding, 20 cities, D-0/D-1. Dry-run ($10K) continues in parallel.
> **International lotto NO filter (2026-03-16)**: Blocked lotto NO bets on °C cities (0/7 win rate, structurally -EV). Daily loss cap adjusted to 8%.
> **Edge hardening (2026-03-16b)**: International D-0 min edge raised to 12% (was 5%, 26% win rate). Buenos Aires demoted to T4 (NWP D-1→D-0 revisions ±5-9°C). Dallas promoted to T1. Live tracker moved behind risk gate. Race condition dedup, edge clamping overflow, timezone fix.
> **Executor bug fixes (2026-03-15)**: CRITICAL — autoexec was placing 0 orders (4 bugs: tick_size exception, OrderBookSummary dict access, loop budget too restrictive, per-signal budget exhaustion). All fixed. 117 orders across 20/21 active cities. Tier-aware per-signal caps (T1=25%, T2=30%, T3=35%, T4=50%). Loop budget unified at 80%. 16 new tests (100 total). Dashboard rebuilt with sortable city table, city toggle chart, live reload.
> **Model improvements (2026-03-15)**: NWP backfill 3→10-11 models (ICON, GEM, UKMO, JMA, KMA, CMA, Arpege), pre-regression debiasing, HRRR 50% coverage threshold, WU outlier cleanup. US MAE: Chicago 3.16→1.28°F (-59%), Dallas 2.97→1.15°F (-61%), NYC 2.48→1.87°F (-25%). Portfolio sim: +$36,439 (+364% ROI), Sharpe 12.38, 7.4% max drawdown.
> **Strategy tuning (2026-03-15)**: MAX_EDGE 0.40→0.10 (model overconfident above 10%), T4 YES disabled (0% win rate for NYC/Atlanta/Seattle). WU daily collector added to scheduler (08:00 UTC).
> **#45 and #46 COMPLETE**: Intraday position management wired (#45). WU daily cross-check added (#46). 14 new tests.
> **Health check (2026-03-15)**: Code audit CLEAN. Integration test 53/54 pass (Buenos Aires °F unit bug). Ensemble collector stale. Both dashboards needed (v2=trading, backtest=model analytics).
>
> **V1 vs V2 validation (2026-03-15)**: Compared regression coefficients for all 21 cities — models match (20/21 same model set, coefficients within expected drift from 7% more V2 training data). Mar 15 D-0 predictions: 13/14 cities within 2°, mean 1.11° diff. V2 validated as running same algorithm.
> **V2 intraday narrowing (2026-03-15)**: Wired `narrow_posterior()` + `decay_curve` into V2 signal engine. On station_sync events, reads `max_so_far` from `pm:obs:{city}`, narrows morning posterior, emits signals. Closes biggest V2 gap (Priority 1 signal type was missing).
> **Strategy adjustments (2026-03-15)**: D-1 edge threshold raised 3%→8% (D-1 lotto 0% win rate, -$3,206). Atlanta allocation halved 2%→1% (34% hit rate, -$3,308 P&L). NYC raised 2%→3%. Dashboard: added Sharpe ratio, max drawdown, compounding scenarios (6 simulations).
> **Spot-check tool (2026-03-15)**: Built resolution source comparison in dry_pnl.py — checks Polymarket vs WU vs station for any city-date. Wired into health agent. Found 21 disagreements (all station vs PM+WU except Toronto Mar 15).

---

## Wave 1 — V1 Bug Fixes & Cleanup ✅ COMPLETE

### #1. Fix timezone lead-time bug in `autoexec.py` ✅
- **Priority**: CRITICAL
- **File**: `trading/autoexec.py` — `get_tradeable_dates()`
- **Problem**: Uses NYC `datetime.now()` to compute lead delta for all cities. Seoul/Tokyo D-0 is mislabeled as D-1, Wellington worse. Wrong edge thresholds (5% instead of 8%) and wrong model lead weights applied.
- **Fix**: Compute delta using each city's local date via `config.CITIES[city]["tz"]`.
- **Impact**: Every international dry-run order for East Asian/Oceanian cities has been using wrong parameters.

### #2. Disable D-3 trading ✅
- **Priority**: HIGH
- **File**: `trading/autoexec.py`
- **Problem**: D-3 shows -0.2% edge — confirmed zero value. Polymarket only has D-0/D-1/D-2 markets.
- **Fix**: Remove `lead_hours=72` from signal generation in autoexec. Keep D-3 in backtester for analysis.

### #5. Fix backtester DELETE wiping all cities ✅
- **Priority**: HIGH
- **File**: `scripts/backtester.py` — `save_results()`
- **Problem**: `DELETE FROM backtest_results` wipes ALL cities even when running `--city NYC`.
- **Fix**: Scope to `DELETE FROM backtest_results WHERE city IN (...)`.

### #9. Separate docs: architecture / strategy / analysis ✅
- **Priority**: MEDIUM
- **Files**: `ANALYSIS.md`, `STRATEGY.md` (root) → `docs/`; `docs/ARCHITECTURE_V2.md`
- **Action**: Move ANALYSIS.md and STRATEGY.md into `docs/`. Remove strategy sections from ARCHITECTURE that belong in STRATEGY.md. Remove analysis sections that belong in ANALYSIS.md. Update cross-references.

### #10. Rename `scripts/dashboard.py` → `scripts/cli_dashboard.py` ✅
- **Priority**: LOW
- **Problem**: Name collision with root `dashboard.py` (Streamlit).

### #11. Move CSV data files from `scripts/` to `data/` ✅
- **Priority**: LOW
- **Files**: `scripts/temperature_events.csv`, `scripts/temperature_markets.csv` → `data/`

### #12. Add dry-run spread check logging ✅
- **Priority**: HIGH
- **File**: `trading/executor.py` (line 355)
- **Problem**: `check_spread()` is skipped when `dry_run=True`. We've never validated spread behavior.
- **Fix**: In dry-run mode, still run `check_spread()` but log results instead of blocking.

### #13. Add per-position size cap (MAX_POSITION_PCT = 3%) ✅
- **Priority**: HIGH
- **Files**: `trading/risk.py`, `trading/executor.py`
- **Problem**: No per-position hard cap exists. A single bad bet could blow up the portfolio.
- **Fix**: Add `MAX_POSITION_PCT = 0.03` (3% of bankroll). Documented in ARCHITECTURE_V2.md Section 19.5 but not implemented.

---

## Wave 2 — Backtest Overhaul ✅ COMPLETE

### #3. Add walk-forward validation to backtester ✅
- **Priority**: CRITICAL — blocks everything downstream
- **File**: `scripts/backtester.py`
- **Problem**: `model.fit()` trains on ALL data including test dates. Regression coefficients, rolling bias, and delta calibration all see future data. Current MAE (1.40°F) and hit rate (45%) may be inflated 10-30%.
- **Fix**: For each test date, fit model only on data strictly before that date. Walk forward day by day.

### #4. Fix rolling bias forward-looking leak in `bayesian_temp.py` ✅
- **Priority**: CRITICAL
- **File**: `models/bayesian_temp.py` — `_compute_rolling_bias()`, `_calibrate_ensemble_delta()`
- **Problem**: Uses `datetime.now()` as anchor even for historical predictions. Forward-looking bias.
- **Fix**: Accept optional `as_of_date` parameter, use it in backtest mode.
- **Blocked by**: #3

### #7. Backtest HRRR morning play strategy ✅
- **Priority**: CRITICAL
- **File**: `trading/hrrr_morning.py`
- **Problem**: Our highest-conviction D-0 strategy (ULTRA/HIGH/MEDIUM/LOW tiers, $200-$500 sizing) has ZERO backtest validation.
- **Fix**: Simulate confidence-tier classification with historical HRRR forecasts. Compute win rates per tier.
- **Blocked by**: #3

### #8. Use real market buckets in backtester instead of static ✅
- **Priority**: HIGH
- **File**: `scripts/backtester.py`
- **Problem**: Uses 26 fixed 2°F buckets. Real Polymarket events have 9 shifting buckets per event.
- **Fix**: Pull actual bucket labels from `market_snapshots` or `market_history` for each event date.
- **Blocked by**: #3

---

## Wave 3 — Advanced Backtest & Risk ✅ COMPLETE

### #6. Build market-price backtest using real snapshots ✅
- **Status**: COMPLETE (Phase A + Phase B)
- **Phase A**: Uses `market_snapshots` for real entry prices, computes `model_prob - market_price` edge, applies slippage.
- **Phase B**: Price-path exit backtest (`backtest_price_path_exits()`) — simulates TP/SL triggers across intraday snapshots. 455 trades on backtest data, 51 on dry-run orders. Dashboard sections added to both `dashboard.py` and `dashboard_backtest.py`.

### #14. Add NWP staleness detection and auto-deweighting ✅
- **Priority**: HIGH
- **Files**: `models/bayesian_temp.py`, `collectors/forecast_collector.py`
- **Problem**: If ECMWF hasn't updated in 12+ hours, model still uses stale data at full weight.
- **Fix**: Per-model freshness check. Auto-deweight or exclude stale models. Log warnings.

### #15. Add correlated position risk discount ✅
- **Priority**: MEDIUM
- **Files**: `trading/risk.py`
- **Problem**: Multiple positions on same city-date are correlated — if model is wrong, all lose.
- **Fix**: Discount factor `1/(1 + 0.15 * n_correlated)` for same-date positions.

### #16. Add slippage model to backtester and executor ✅
- **Priority**: MEDIUM
- **Problem**: No slippage modeled anywhere. Real fills will be worse than simulated.
- **Fix**: Add spread-based slippage (half the bid-ask spread) to backtest P&L.

---

## Wave 4 — Edge Validation Gate (blocked by Waves 1-3) ✅ COMPLETE

### #18. Re-run walk-forward backtest and validate edge numbers ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: **PROCEED TO V2 BUILD**
- **Walk-forward (7,113 predictions, 21 cities)**:
  - D-0: 1,967 predictions, MAE 0.80°F, Hit rate 70.1%
  - Edge vs climatology: **+44%** (threshold was 4%)
- **Per-lead**: D-0 (70.1% hit), D-1 (55.8%), D-2 (51.8%), D-3 (46.9%)
- **Market edge**: Model hit rate 70.1% vs market vol-fav 14% — 5x more accurate at D-0

### #17. Update city allocation weights based on edge analysis ✅
- **Status**: COMPLETE (2026-03-12)
- **Implementation**: `config.CITY_ALLOCATIONS` dict + `RiskLimits.check_city_budget()` method
- **Tiers** (thresholds: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3%):
  - T1 (8-10%): Shanghai, London, Paris, Dallas
  - T2 (5-7%): Hong Kong, Toronto, Chicago, Munich, Tel Aviv, Miami
  - T3 (3%): NYC, Lucknow, Ankara, Tokyo, Seoul, Sao Paulo, Wellington
  - T4 (1-2%): Atlanta, Seattle, Singapore, Buenos Aires
- **Per-tier side policy**: T3 YES at half size (12% min edge), T4 NO-only
- **International D-0 min edge**: 12% (separate `INTL_EDGE_BY_LEAD` table in autoexec.py)

---

## Wave 4b — Audit Bug Fixes ✅ COMPLETE (2026-03-12)

Critical bugs found during comprehensive trading code audit. All fixed.

### #38. Fix NO P&L double-inversion in `dry_pnl.py` ✅
- **Priority**: CRITICAL — hid $11K in real P&L
- **File**: `trading/dry_pnl.py`
- **Problem**: `no_price = 1.0 - price` but `price` already stores the NO token cost (from executor.py). Double-inversion made winning NO P&L calculations wrong. Reported +$359 / +1.5% ROI when real was +$11,398 / +104.1% ROI.
- **Fix**: Reverted to original simple formula: `shares = size / price` for both sides. Re-resolved all 81 orders.

### #39. Fix model_fair_value for NO positions in `executor.py` ✅
- **Priority**: HIGH — TP never triggered on NO positions
- **File**: `trading/executor.py` (line 465-468)
- **Problem**: Passed `our_prob` (YES probability) as model fair value for NO positions. For NO entry=$0.95, model_fv=$0.05 → TP defaulted to entry*1.5=$0.95 (same as entry).
- **Fix**: `model_fv = (1.0 - our_prob) if side == "NO" else our_prob`

### #40. Fix Kelly NO oversizing in `signals.py` ✅
- **Priority**: CRITICAL — sized cheap NO positions 3-9x too large
- **File**: `models/signals.py` — `kelly_fraction()`
- **Problem**: Used `|f_yes|` for NO bet sizing, but YES Kelly = `edge/(1-mkt)` while NO Kelly = `edge/mkt`. At mkt=0.90 (cheap NO at $0.10), oversized by 9x.
- **Fix**: Separate YES/NO Kelly computation with correct denominators. Added regression tests.

### #41. Remove premature resolution in `fills.py` ✅
- **Priority**: MODERATE — could wrongly settle live positions
- **File**: `trading/fills.py` — `_detect_resolution()` Method 3
- **Problem**: Snapped prices at 0.85/0.15 to 0/1 for past-date markets. A position with market price 0.86 (still trading) would be settled at 1.0.
- **Fix**: Removed Method 3. Method 1 (≥0.95/≤0.05) catches true extremes; Method 4 (≥2 days) handles stale markets.

### #42. Fix bucket boundary ≤N mismatch ✅
- **Priority**: MINOR — could flip win/loss for fractional temps
- **File**: `trading/dry_pnl.py` — `_bucket_contains_temp()`
- **Problem**: "≤35" used `temp <= 35` but signals.py used `temp < 36`. For 35.5°F: dry_pnl says NOT in bucket, signals says IN bucket.
- **Fix**: Changed to `temp < val + 1` (consistent with range bucket convention `[lo, hi+1)`).

### #43. Add per-tier SL policy in `risk.py` ✅
- **Priority**: HIGH — SL kills asymmetric lotto winners
- **File**: `trading/risk.py` — `compute_initial_tp_sl()`
- **Problem**: Stop-loss at 50% was applied to all tiers. For lotto entries (<10¢), any SL triggers immediately on normal volatility, killing the 10-30x asymmetric payoff.
- **Fix**: Entries <10¢ get `sl=0.0` (no stop loss). All existing `if sl and ...` guards automatically skip SL check.

---

## Wave 4c — WU Training Alignment & Intraday Position Management ✅ COMPLETE

### #44. Align model training with WU resolution source ✅
- **Priority**: CRITICAL — training/resolution mismatch affected real P&L
- **Status**: COMPLETE (2026-03-14)
- **Problem**: Model trained on `station_daily` (IEM/NWS) but Polymarket resolves against Weather Underground. On 17% of US city-dates, these disagree by >2°F — model optimized for the wrong target.
- **Fix**:
  - `config.WU_TRAIN_ENABLED = True` — global flag
  - `bayesian_temp.py._load_training_data()` joins `wu_daily` when `use_wu=True`
  - `signals.py` passes `use_wu=config.WU_TRAIN_ENABLED` at both signal generation points
  - `trading/dry_pnl.py` resolves against WU API as primary source
  - `scripts/backfill_wu.py` — backfilled 90 days for 21 cities
  - ERA5 station fallback: Dallas (KDAL→KDFW), London (EGLC→EGLL), Seoul (RKSI→RKSS)
- **Impact**: US hit rates dropped (NYC 56%→40%, Chicago 67%→42%) — old numbers were inflated by train/eval same-source bias. These are the honest numbers.

### #45. Wire intraday position management ✅
- **Priority**: CRITICAL — required before go-live for position defense
- **Status**: COMPLETE (2026-03-15)
- **Implementation** (`scheduler.py`):
  - `_check_exit_condition()`: YES+truncated→exit, NO+floor(prob>40%)→exit (NO_floor disabled via config)
  - `_manage_intraday_positions()`: Routes to dry-run or live exit handler
  - `_manage_dryrun_exits()`: Looks up `order_log` for active orders, logs exits with `status='intraday_exit'`
  - `_manage_live_exits()`: Looks up `positions` table, records exits via `PositionManager.record_exit(exit_type='intraday')`
  - Cooldown: in-memory set `_intraday_exit_cooldown` (per-session) + DB-level dedup (survives restarts)
  - Wired into `run_metar_intraday()` after signal generation, for every city with changed running max
  - 15 tests (9 exit condition + 4 dry-run management + 2 integration)
- **Simulation** (`scripts/sim_intraday_exits.py`): Replayed 34 D-0 orders. YES_truncated: 14/14 saved (+$423, always +EV). NO_floor: 4/11 saved (-$4,058, net -EV). Hold beats exit by $3,634. Tested thresholds 0.40/0.60/0.70 — Dallas NO 80-81 dominates losses at every threshold.
- **Decision**: `config.INTRADAY_NO_FLOOR_EXIT = False` — disabled NO_floor exits. Only YES_truncated active. Re-enable when more data available.

### #46. Add WU daily cross-check ✅
- **Priority**: MEDIUM
- **Status**: COMPLETE (2026-03-15)
- **Implementation** (`scheduler.py:run_wu_cross_check()`):
  - Compares METAR running max vs WU daily max for yesterday, all 21 cities
  - Thresholds: >1°F (US) / >0.5°C (international)
  - Severity: "critical" if diff > 3× threshold, else "warning"
  - Logs to `data_quality_log` table (new) with `check_type='wu_metar_crosscheck'`
  - Scheduled at 09:00 UTC (1h after WU collection at 08:00)
  - 2 tests (within threshold, flagged discrepancy)

---

## Wave 4d — Live Trading Pilot ✅ COMPLETE (2026-03-15)

### #47. Build live trading pilot with compounding equity ✅
- **Priority**: CRITICAL
- **Status**: COMPLETE (2026-03-15)
- **Implementation**:
  - `config.py`: `LIVE_BANKROLL_START=3000`, `LIVE_COMPOUNDING=True`, `LIVE_MAX_LEAD_HOURS=24`, `LIVE_EXCLUDED_CITIES={"Hong Kong"}`, `LIVE_DAILY_LOSS_PCT=0.08`
  - `trading/equity.py`: Compounding bankroll from wallet USDC + realized P&L, logged to `live_equity_log` table
  - `trading/redeem.py`: Detects resolved winning positions, batches CTF redemptions via Polymarket Relayer (gasless). Builder API creds via 3-layer resolution (env/dotenv/Keychain). Tracked in `redemption_log` table.
  - `trading/autoexec.py`: `TradeConfig` dataclass isolates dry/live (separate bankroll, lead filter, budget, loss cap). `run_auto_execute_live()` gated by `LIVE_MODE=true` env var.
  - `trading/executor.py`: `spread_log` table records bid/ask at order time, fill slippage tracked by `fills.py`
  - `scheduler.py`: Live loop runs every 30 min alongside dry-run. Redemption wired as Step 2b in live cycle.
  - `dashboard_v2.py`: Top-level tabs for Dry Run / Live Trading with equity curve + spread analysis
  - Launchd plist updated: `LIVE_MODE=true` in `EnvironmentVariables`
  - Daily loss cap: 8% of effective equity (dynamic)
  - International lotto NO filter: blocked in `signals.py` (0/7 win rate, -$2,060)
  - 6 live trading bugs fixed (dashboard, CLI, deployed capital, zero loss cap, position cap, redemption)
  - 10 new tests (56 total in test_signals.py), all passing

---

## Wave 5 — V2 Phase 1: Parallel Infrastructure (blocked by #18 edge confirmation)

V1 keeps running unchanged. V2 components stand up alongside, read-only.

### #20. Stand up Redis instance and hydration script ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: Redis running, `hydrate_from_sqlite()` loads 531 keys in 0.15s (1.17MB). Covers models, forecasts, ensemble, obs, market prices, tokens, positions, risk state. Verification function confirms key counts. CLI: `python -m v2.redis_client --flush`.

### #21. Build async event loop and Redis Streams event bus ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `EventBus` class with `publish()` (XADD + auto-timestamp + stream trimming), `subscribe()` (consumer groups, XREADGROUP), `subscribe_pattern()` (dynamic stream discovery). 6 stream channels defined. Handles ConnectionError with retry. Sync bridge runs SQLite→Redis every 60s with exponential backoff. Main entry point (`v2/main.py`) orchestrates all tasks with graceful shutdown.

### #22. Build Polymarket CLOB websocket price feed ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `ClobWebsocket` class with persistent connection, auto-reconnect (exponential backoff), batch token subscriptions (50/msg). Handles initial book snapshots and price_change updates. Writes `{best_bid, best_ask, mid, spread, ts}` to Redis with TTL. Publishes `price_update` events to stream. `ws_refresh_loop()` adds new tokens every 5min. 11 test cases passing. Tested live: 65 price keys written.

### #23. Split model into background trainer + in-memory server ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `ModelServer` holds fitted state for all 21 cities in RAM. `predict()` is pure math (<10ms, no DB queries). Loads from Redis with SQLite fallback. Type coercion validated (Redis strings → numeric). `ModelTrainer` runs `fit()` in thread pool every 6h, publishes coefficients to Redis + event bus. Hot-reload via `on_model_refit()`. 26 test cases passing.

### #24. Build V2 signal engine (event-driven) ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `SignalEngine` subscribes to forecast + station Redis Streams. On event: loads forecasts/ensemble/market from Redis, runs `ModelServer.predict()`, computes edge + Kelly sizing + tier side policy. Edge thresholds: D-0=8%, D-1=5%, D-2=3%. 30s debounce per city+date. Logs to `v2_signals` SQLite table for Phase 1 validation. `generate_all_now()` for manual testing. 14 test cases passing. Tested live: 21 models loaded, 42 city-dates processed.

### #25. Validate V2 Phase 1 — IN PROGRESS
- **Priority**: CRITICAL — gates Phase 2
- **Blocked by**: #22, #24
- **Status**: V2 running, actively producing signals. 116K+ signals in v2_signals table. Process healthy (heartbeat 20s age, SN state = normal macOS I/O sleep).
- **V1 vs V2 coefficient comparison (2026-03-15)**: All 21 cities compared. Model set matches 20/21 (Seattle: V1 has HRRR in global, V2 doesn't — marginal 49.5% vs 50% threshold, both have HRRR in per-lead D-0). Intercept Δ mean=1.35, residual_std Δ mean=0.30, delta identical. Differences from V2 having ~7% more training data.
- **V1 vs V2 prediction comparison (Mar 15 D-0)**: 13/14 cities within 2°, mean μ diff=1.11°. Same top bucket for all international cities. US cities: occasional 1-bucket shift (normal coefficient drift). Singapore only outlier (2.33°C) — same top bucket regardless.
- **Intraday narrowing**: Added to V2 signal engine (2026-03-15). Station events now trigger `narrow_posterior()` with obs data from Redis.
- **Remaining validation**:
  - [ ] V2 intraday signals match V1 for same obs data
  - [ ] V2 signal latency < 5s from data event to signal
  - [ ] Run V2 with intraday for 48h, compare signal output quality
- **Target validation complete**: ~2026-03-18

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

### #28. Migrate international cities to native °C ✅
- **Priority**: HIGH
- **Status**: COMPLETE (2026-03-12)
- **Result**: All 15 international cities collect, store, model, and predict in native °C. DB has parallel `_c` columns (`max_temp_c`, `high_c`). Collectors dual-write (°C native + °F backward compat). Model reads via COALESCE. `parse_bucket_boundaries()` returns native units. Migration script: `scripts/migrate_celsius_columns.py`.

### #29. Validate V2 Phase 2
- **Priority**: CRITICAL — gates Phase 3
- **Blocked by**: #26 (✅ #28 done)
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
- **Known gap (2026-03-15)**: Intraday position management bypasses per-city budget check. Counter-orders placed after exits can exceed city budget (Miami Mar 15: $460 > $400). Wire intraday orders through risk gate when built.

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

### #35. Add observability: structlog, Prometheus metrics, alerts — PARTIALLY DONE
- **Priority**: HIGH
- **Blocked by**: #25
- **Done (2026-03-15)**:
  - V2 heartbeat (`_heartbeat_loop()` in `v2/main.py`) — writes to Redis every 30s
  - V2 task supervisor — auto-restarts crashed tasks with exponential backoff (max 5 retries)
  - Health check V2 liveness — heartbeat age, process state (running/suspended/zombie), per-city obs freshness, Redis Streams consumer lag, memory usage
- **Remaining**:
  - structlog (structured JSON logging)
  - Prometheus metrics: signal_latency_seconds, order_fill_latency_seconds, active_positions, daily_pnl, collector_rows_inserted, websocket_reconnects, model_refit_duration_seconds
  - Alerting pipeline: push notifications on CRIT health check findings
  - External watchdog: cron/launchd job that runs health_check and kills + restarts V2 on stale heartbeat

### #36. Deployment packaging and V1 shutdown
- **Priority**: HIGH
- **Blocked by**: #34, #35
- **Action**: Package V2 for reliable deployment (Docker Compose or launchd update). Replace V1 scheduler.py plist. Verify auto-restart. Shut down V1 entirely. SQLite remains canonical, Redis is cache.

---

## Wave 9 — Go Live (blocked by all above)

### #37. V2 go-live: full V2 execution cutover
- **Priority**: CRITICAL
- **Blocked by**: #34, #36
- **Note**: V1 live pilot already running ($3K, 20 cities, D-0/D-1). This task is for V2 to fully replace V1 execution.
- **Checklist**:
  - [x] Walk-forward D-0 edge > 4% (from #18) ✅
  - [x] HRRR morning play backtest validates (from #7) ✅
  - [x] V1 live pilot running with real capital ✅
  - [ ] All V2 phases validated (Phases 1-4)
  - [ ] All risk safeguards active (position cap, staleness, correlation, spread checks)
  - [ ] Delta calibrated for top cities (30+ samples each) — tracked on dashboard, 1/21 calibrated (NYC only)
  - [ ] Observability and alerts operational
  - [ ] Rollback plan tested (kill V2 → restart V1 scheduler.py)
- **Scale-up plan** (post V2 cutover):
  1. Continue $3K compounding pilot through V2 transition
  2. After 2 weeks profitable on V2: increase bankroll to $5K
  3. After 4 weeks: evaluate scaling to $10K based on Sharpe and max drawdown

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
| **1** | #1,2,5,9,10,11,12,13 | ✅ Mar 10-11 | V1 bugs fixed, code cleanup |
| **2** | #3,4,7,8 | ✅ Mar 10-11 | Walk-forward backtest built |
| **3** | #6,14,15,16 | ✅ Mar 10-11 | Risk safeguards + market-price backtest |
| **4** | #17,18 | ✅ Mar 12 | **Edge validated: +44% BSS, PROCEED** |
| **4c** | #44-46 | ✅ All complete | WU alignment + intraday pos mgmt + cross-check |
| **4d** | #47 | ✅ Mar 15 | Live trading pilot: $3K compounding, Builder API, D-0/D-1 |
| **5** | #20-25 | In progress (Mar 12→17) | V2 Phase 1: #20-24 done. #25 validation restarting (V2 stalled) |
| **6** | #26,27,29 | Week of Mar 17 | V2 Phase 2: async collectors + smart polling (#28 °C done early) |
| **7** | #30-34 | Week of Apr 7 | V2 Phase 3: execution + OMS + risk gate |
| **8** | #35,36 | Week of Apr 14 | V2 Phase 4: observability + deployment |
| **9** | #37 | Week of Apr 21 | **GO LIVE** |

### Critical Path

```
#3 (walk-forward) → #18 (validate edge) → #37 (go live)
#20 (Redis) → #21 (event bus) → #24 (signal engine) → #25 (validate) → #26 (collectors) → #29 (validate) → #34 (validate) → #36 (deploy) → #37
#28 (°C migration) ✅ COMPLETE — removed from critical path
```

### Parallel Tracks

Waves 2-4 (backtest overhaul) and Waves 5-6 (V2 infrastructure) can run **in parallel** after Wave 1 completes. The backtest track validates the edge while the infrastructure track builds the system. They converge at Wave 7 (execution layer) and Wave 9 (go-live).

---

## Hard Constraints

1. **V1 scheduler.py keeps running** until V2 Phase 3 cutover. Data collection never stops.
2. **°C migration: ✅ COMPLETE** (2026-03-12) — all 15 international cities native °C.
3. **Rollback at any phase**: Kill V2 process, restart V1 scheduler.py. SQLite has all data.
4. **If walk-forward edge < 2%**: Stop. Rethink strategy before building V2. No point building infrastructure for a losing strategy.

---

## Task Count Summary

| Category | Count | Status |
|----------|-------|--------|
| V1 Bug Fixes | 8 | Wave 1 ✅ |
| Backtest Overhaul | 4 | Wave 2 ✅ |
| Risk & Advanced Backtest | 4 | Wave 3 ✅ |
| Edge Validation | 2 | Wave 4 ✅ |
| Audit Bug Fixes | 6 | Wave 4b ✅ |
| WU Alignment & Intraday | 3 | Wave 4c ✅ |
| Live Trading Pilot | 1 | Wave 4d ✅ |
| V2 Phase 1 (Infrastructure) | 6 | Wave 5 (5/6 done, #25 validation overdue) |
| V2 Phase 2 (Data Layer) | 4 | Wave 6 (#28 ✅ done early, 3 remaining) |
| V2 Phase 3 (Execution) | 5 | Wave 7 |
| V2 Phase 4 (Observability) | 2 | Wave 8 (#35 partially done: heartbeat, supervisor, health checks) |
| Go-Live | 1 | Wave 9 |
| **Total** | **46** | **31 done, 15 remaining** |
