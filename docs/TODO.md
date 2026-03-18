# Polymarket Weather Trading — Complete Pre-Live TODO

> Updated: 2026-03-18d
> Status: Phase 0 (Validate Fixes) → Phase 1 (Harden Execution) → Phase 2 (Small Test) → Phase 3 (Expand) → Phase 4 (Full Scale) → Phase 5 (V2 Cutover)
> Goal: Bug-free execution pipeline, then small-scale live test, then scale up.
> Constraint: V1 scheduler.py keeps running throughout. Data collection never stops.
>
> **Signal pipeline**: PROVEN. +$29K dry P&L, 44% ROI, 472 orders across 21 cities.
> **Execution pipeline**: FRAGILE. Live pilot lost 28%, bugs in fills/P&L/exits/redemption.
> **Current phase**: Phase 0 — validating tz lead fix, INTL gate, D-2+ kill (48h, ends Mar 20).
> **δ calibration**: NYC only (δ=0.500). 20 cities on default δ=0.15. INTL ~5-6 days to calibrate, US ~14 days.

---

## Roadmap — Phases to Live

### Phase 0 — Validate Current Fixes (Mar 18–20) ⬅ CURRENT
48h dry-run with new code. No regressions. Started 2026-03-18 05:41 UTC.

- [x] Zero D-2+ orders placed — **PASS** (0 found in post-fix data)
- [x] INTL APAC cities blocked during afternoon/evening — **PASS** (0 orders with h2peak < 6h)
- [x] Bug: `run_d0_fast` + `hrrr_morning` + CLI trackers missing metrics — **FIXED** (2026-03-18b)
- [ ] All new orders have `local_hour`, `hours_to_peak`, `local_lead` populated — verify after 2026-03-18b restart
- [ ] Same or better P&L trajectory — Mar 17 -$2.7K, Mar 18 -$472 (14/33 resolved). Need full 48h.
- [ ] V2 #25 validation: 48h continuous comparison — ~12h in / 48h

**Exit criteria**: 2 full days of clean dry-run data. Target: Mar 20 ~06:00 UTC.

### Phase 1 — Execution Pipeline Hardening (Mar 20–28)
Fix every known bug in the live trading path. See detailed tasks below (E1–E6).

- **1A Orders & Dedup** (2 days): No duplicates, no orphans, spread logging works
- **1B Fill Tracking** (2 days): Accurate fills, atomic cancel-replace, reconciliation
- **1C Positions & P&L** (2 days): Fix $0 cost_basis, budget isolation, equity tracking
- **1D Exits & Redemption** (2 days): TP/SL both sides, redemption with guards
- **1E Full Audit** (2 days): Code audit all trading/, backtester °C fix, 100-order sim

**Exit criteria**: Zero known bugs. Reconciliation shows DB matches Data API.

### Phase 2 — Small-Scale Live Test (Mar 28 – Apr 7)
$500 bankroll, 5 cities (NYC, Chicago, Miami, London, Seoul), D-0 only, 10 days.

- [ ] Fill rate > 80%
- [ ] Slippage < 3%
- [ ] P&L tracking error < $1 vs Data API
- [ ] Zero orphan orders or positions
- [ ] Zero duplicate orders
- [ ] Daily reconciliation clean

**Exit criteria**: 10 days clean, all KPIs green.

### Phase 3 — Expand Live (Apr 7–21)
$2,000 bankroll, all 21 cities, D-0 + D-1. δ calibration complete for INTL by ~Mar 23.

- [ ] 2 weeks positive P&L with clean execution
- [ ] Live P&L trajectory tracks dry-run trajectory
- [ ] All cities calibrated (δ_N ≥ 30)

**Exit criteria**: 2 weeks at $2K, positive P&L, clean execution.

### Phase 4 — Full Scale (Apr 21+)
$4K+ bankroll, compounding with 6x profit-taking, full TP/SL, intraday management.

- [ ] Enable compounding + 6x profit-taking ($60K trigger, take 50%)
- [ ] Enable TP/SL exit strategy
- [ ] Consider XGBoost ensemble if shadow data supports it
- [ ] Consider new cities (Madrid, Milan, Taipei, Warsaw)

### Phase 5 — V2 Cutover (May+)
Only after V1 execution is bulletproof.

- [ ] V2 Waves 6-8 (async collectors, OMS, execution algos, observability)
- [ ] V2 shadow-trades alongside V1 for 2 weeks
- [ ] V2 takes over, V1 decommissioned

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
  - `config.py`: `LIVE_BANKROLL_START=4000`, `LIVE_COMPOUNDING=True`, `LIVE_MAX_LEAD_HOURS=24`, `LIVE_EXCLUDED_CITIES={"Hong Kong"}`
  - `trading/equity.py`: Compounding bankroll from wallet USDC + realized P&L, logged to `live_equity_log` table
  - `trading/redeem.py`: Detects resolved winning positions, batches CTF redemptions via Polymarket Relayer (gasless). Builder API creds via 3-layer resolution (env/dotenv/Keychain). Tracked in `redemption_log` table.
  - `trading/autoexec.py`: `TradeConfig` dataclass isolates dry/live (separate bankroll, lead filter, budget, loss cap). `auto_execute_unified()` runs both modes in single pass with shared model cache.
  - `trading/executor.py`: `spread_log` table records bid/ask at order time, fill slippage tracked by `fills.py`
  - `scheduler.py`: Single `autoexec_unified` job (30 min) replaces separate dry+live jobs. Models fitted once, signals generated for both modes. Live gated by `LIVE_MODE=true`.
  - `trading/positions.py`: `record_exit()` guards against re-exiting closed positions (prevents duplicate exit accumulation)
  - `dashboard_v2.py`: Top-level tabs for Dry Run / Live Trading with equity curve + spread analysis
  - Launchd plist updated: `LIVE_MODE=true` in `EnvironmentVariables`
  - Daily loss cap: flat -$500 (stress test mode)
  - International lotto NO filter: blocked in `signals.py` (0/7 win rate, -$2,060)
  - 6 live trading bugs fixed (dashboard, CLI, deployed capital, zero loss cap, position cap, redemption)
  - 10 new tests (56 total in test_signals.py), all passing

---

## Wave 4e — XGBoost Model B (A/B Testing & Ensemble) — 4/6 COMPLETE

### #48. Build XGBoost Model B ✅
- **Priority**: HIGH
- **Status**: COMPLETE (2026-03-16c)
- **Implementation**:
  - `models/xgboost_temp.py`: Global model, quantile regression (q10/q50/q90), 18 features, same interface as BayesianTempModel
  - `scripts/train_xgboost.py`: Training script with walk-forward validation
  - `tests/test_xgboost.py`: 18 tests passing
  - DB schema: `xgb_calibration_state` table for model state persistence

### #49. XGBoost shadow logging & resolution ✅
- **Priority**: HIGH
- **Status**: COMPLETE (2026-03-16d)
- **Implementation**:
  - `trading/autoexec.py`: `_run_xgb_shadow()` runs every autoexec cycle in parallel with OLS. Fire-and-forget (errors never block trading).
  - `trading/dry_pnl.py`: `resolve_xgb_shadow()` resolves shadow signals against WU/station (same source hierarchy as OLS).
  - `dashboard_v2.py`: "OLS vs XGBoost" third tab — KPI cards, cumulative P&L chart, per-city breakdown, edge scatter, disagreement table.
  - Operational agents: health_ops reports shadow signal count/freshness, edge_analysis reports win rate/P&L/agreement, integration_test validates model load+predict, code_audit covers xgboost_temp.py.
  - DB: `xgb_signal_log` table (24 columns) tracking XGB predictions alongside OLS comparisons with resolution columns.
  - Scheduler restarted with shadow logging active.

### #50. XGBoost audit & bug fixes ✅
- **Priority**: CRITICAL
- **Status**: COMPLETE (2026-03-16d)
- **Bugs found and fixed** (8 total):
  - **C1/C2 (CRITICAL)**: Walk-forward data leakage — `wind_precip` loaded without `as_of_date`. Future data leaked into evaluation.
  - **C3 (CRITICAL)**: Residual std computed on training data (1.72° → 2.33° honest). Overconfident bucket probabilities.
  - **H3 (HIGH)**: `predict_from_db` used wrong lead_hours — D-0 could silently use D-3 forecasts.
  - **H5 (HIGH)**: Unknown city encoding silently mapped to valid city (index 0). Fixed to -1.
  - **M1-M3 (MEDIUM)**: Misleading "Z" timezone suffix, minor code quality issues.
- **Post-fix A/B**: OLS MAE 1.02 vs XGBoost MAE 1.17, error correlation r=0.734

### #51. Atmospheric features for XGBoost ✅
- **Priority**: HIGH — key to pushing r below 0.7 for decorrelation
- **Status**: COMPLETE (2026-03-16f)
- **Goal**: Add weather features that OLS cannot exploit (nonlinear interactions) to give XGBoost a differentiated edge.
- **New NWP features** (collector + DB schema + model):
  - Shortwave radiation (W/m²) — cloud cover proxy, drives afternoon heating
  - Sunshine duration (hours) — cumulative solar exposure
  - Precipitation hours — sustained rain suppresses highs
  - Wind gusts (km/h) — advection effects on temperature
  - ET0 evapotranspiration (mm) — energy balance indicator
- **DB-derived features** (no new collection needed):
  - Yesterday's actual temperature (WU daily) — persistence signal
  - Forecast revision (D-1 forecast vs D-0 forecast for same date) — model confidence
  - Ensemble spread (std across NWP models) — forecast uncertainty
- **Atmospheric backfill**: `--atmospheric` flag in `scripts/backfill_nwp.py` — 137K/179K rows updated (76.5% coverage, 21 cities). Remaining 23.5% are temp-only regional models.
- **Audit items fixed**: C4 (fragile deserialization → public API), H1 (GraphCast in feature set)
- **Result**: Error correlation r=0.726 → 0.607 (below 0.7 threshold). Residual std 2.34 → 2.26. Decorrelation achieved.
- **Bug fix**: `models_used` attribute added to `XGBoostTempModel` for backtester compatibility.

### #52. XGBoost shadow validation & feature improvements — IN PROGRESS
- **Priority**: HIGH — gates ensemble decision
- **Blocked by**: #49 (shadow logging must be running), #51 ✅
- **Status**: IN PROGRESS (shadow logging active since 2026-03-16d. Feature improvements in progress.)
- **Shadow status (2026-03-18)**: 36,905 signals across 5 dates, 1,803 resolved (Mar 16+17). Core (≥10¢): 63.4% WR, +$27.8K, 41% ROI. Lotto (<10¢): 5.4% WR, -$4.1K (expected on 2 dates). XGB standalone (OLS null): 65.1% WR, +$10.5K. 52% side agreement confirms decorrelation. Need 5+ resolved dates (have 2) — wait until ~Mar 20.
- **Bug**: `predict_from_db()` has type error (`lead_hours` str vs int comparison at line 702). Shadow logging works via different code path but standalone predict is broken.
- **Feature improvements (2026-03-17)**:
  - **Dead features found**: `forecast_revision` (6% coverage — needs multi-fetch GFS, only live data has it) and `ensemble_spread` (12% coverage — ensemble collection only started Mar 4, can't backfill) both have 0.0 feature importance. 90%+ NaN in training.
  - **Fix 1**: Replace `forecast_revision` with `forecast_drift` — cross-lead D-1 vs D-0 revision per model, averaged. 100% coverage from existing `nwp_forecasts` data. Captures genuine forecast revision as event approaches.
  - **Fix 2**: Replace `ensemble_spread` with `avg_rolling_bias` (mean 7-day model error per city) + `max_abs_rolling_bias` (worst single model). 100% coverage from `nwp_forecasts` + `wu_daily`. Captures dynamic model bias that OLS static debiasing misses.
  - **Fix 3**: Add weekly auto-retrain (Sunday after WU collection). Model currently static since Mar 16.
- **XGB vs OLS agreement analysis (2026-03-17)**: Only 8% of OLS dry-run trades have a matching XGB signal. Agreement filter would destroy P&L ($30K → $184). Models see fundamentally different opportunities — confirms weighted averaging (#53), not confirmation gating.
- **Decorrelation**: Training r=0.607 (reliable, 7611 samples). Live r=0.113 (unreliable — 1 resolved date, all D-0). Need 5+ resolved dates to confirm.
- **Validation criteria**:
  - [x] XGBoost shadow signals accumulating correctly (15K+ signals, all cities/leads) ✅
  - [ ] Resolution pipeline matching OLS for same market-dates (need more resolved dates)
  - [x] Error correlation with OLS < 0.7 (with atmospheric features) — **r=0.607, PASSED**
  - [ ] XGBoost win rate within 5% of OLS on overlapping signals (insufficient data)
  - [ ] Fix `predict_from_db()` lead_hours type bug
  - [ ] Replace dead features (forecast_revision, ensemble_spread) with high-coverage alternatives
  - [ ] Retrain model with new features, verify nonzero importance
  - [ ] Weekly auto-retrain mechanism
- **Decision gate**: Decorrelation confirmed (r=0.607 < 0.7). Feature fixes in progress. After retrain with new features + 5 resolved dates, proceed to #53 ensemble.

### #53. Implement weighted OLS+XGBoost ensemble
- **Priority**: HIGH — potential 10-15% accuracy boost from decorrelated models
- **Blocked by**: #52 (must validate shadow quality + feature improvements first)
- **Status**: PENDING
- **Approach**: Weighted prediction averaging (NOT confirmation gate — 8% signal overlap too low for gating). OLS is the workhorse, XGBoost adds decorrelated signal on top.
- **Design**:
  - Weighted average: `ensemble_pred = w_ols * ols_pred + w_xgb * xgb_pred`
  - Initial weights: 90/10 OLS/XGBoost (simulation shows optimal at current MAE gap). Shift toward 80/20 as XGB improves.
  - Adaptive: reweight monthly based on rolling 30-day MAE per city
  - Ensemble bucket probabilities from combined residual distribution
  - A/B: run ensemble shadow alongside OLS+XGBoost for 1 week before switching
- **Disagreement-as-confidence signal** (analyze before committing to pure averaging):
  - Model disagreement (`abs(ols_pred - xgb_pred)`) as position sizing modulator
  - Models agree (< 1°F gap): full size. Models disagree (> 3°F gap): reduce size or widen residual std
  - Avoids the "overfitting the average" problem — when one model is right and the other wrong, averaging dilutes the correct signal. Disagreement sizing preserves each model's prediction while using divergence to modulate confidence.
  - **Pre-decision analysis**: compare 4 strategies on resolved shadow data before choosing:
    1. OLS alone (baseline)
    2. Weighted average (60/40)
    3. OLS + disagreement sizing (OLS prediction, size modulated by XGB agreement)
    4. Weighted average + disagreement sizing (both combined)
  - Pick whichever performs best on P&L, ROI, and risk-adjusted metrics
- **Weight simulation (2026-03-17, 4,401 paired walk-forward)**: Best ensemble 90/10 = MAE 1.223 (-0.9% vs OLS 1.234). XGB adds more at longer leads: D-2 -1.8% at 85/15, D-3 -1.6% at 80/20. 60/40 was too aggressive (+6.7% vs OLS) — XGB MAE gap too large.
- **Success criteria**: Chosen ensemble approach beats OLS-alone MAE on walk-forward, with improved calibration on edge buckets (5-10% range)
- **Timeline**:
  - Now: Shadow only. r=0.516, best ensemble 90/10 = -0.9% vs OLS.
  - +2-4 weeks: ~10K samples. XGB MAE toward 1.4-1.5. Run 4-strategy comparison on 10+ resolved dates.
  - +4-8 weeks: ~12K+ samples. Spring transition data. Decide approach, deploy to shadow.
  - +8-12 weeks: Validated on live shadow. Switch live if it beats OLS.

---

## Execution Pipeline Hardening — PRIORITY (must complete before V2 cutover)

> The signal pipeline is proven (+$29K dry P&L). The execution pipeline is fragile.
> Live pilot lost 28% and exposed multiple bugs. Every layer from order placement
> through fill tracking, position management, exit strategy, and redemption needs
> audit and hardening. **No V2 execution work until V1 execution is bug-free.**

### Phase E1 — Order Placement & Dedup (CRITICAL)
Goal: Orders placed correctly, no duplicates, no phantom orders.

| # | Priority | Task | File(s) | Notes |
|---|----------|------|---------|-------|
| E1a | CRIT | ✅ Audit order dedup logic end-to-end | `executor.py`, `autoexec.py` | DONE (2026-03-18c). 4-layer dedup solid: Data API → positions → order_log → opposing. Atomic INSERT OR IGNORE for dry. No gaps. Fixed live tracker missing metrics (6th call site). |
| E1b | CRIT | Audit order_log integrity | `executor.py` | Every CLOB order must have matching order_log entry. No orphan CLOB orders without DB record |
| E1c | HIGH | Fix spread logging (`book={}` always falsy) | `executor.py` | Live spread data needed for slippage analysis |
| E1d | HIGH | Audit CLOB order builder | `executor.py` | Tick size, price rounding, neg-risk token selection, signature. Validate against CLOB API spec |
| E1e | MED | Add order placement integration test | `tests/` | Place → verify on CLOB → cancel. Roundtrip test on testnet or with tiny amounts |

### Phase E2 — Fill Tracking & Partial Fills (CRITICAL)
Goal: Accurate fill state. Know exactly what we own.

| # | Priority | Task | File(s) | Notes |
|---|----------|------|---------|-------|
| E2a | CRIT | Audit fill tracking end-to-end | `fills.py` | `size_matched` polling, status transitions (placed→partial→filled→cancelled). Verify against Data API positions |
| E2b | CRIT | Fix cancel-and-replace orphan risk | `fills.py` | Cancel can succeed, replace can fail = lost position. Need atomic or rollback logic |
| E2c | HIGH | Reconcile DB positions vs Data API | `fills.py`, `data_api.py` | Periodic check: do our DB positions match what Polymarket sees? Alert on mismatch |
| E2d | HIGH | Audit repricing logic | `fills.py` | `reprice_stale_orders()` — verify edge re-check, price bounds, no infinite reprice loops |
| E2e | MED | Add fill tracking integration test | `tests/` | Place order → poll fills → verify DB state matches CLOB state |

### Phase E3 — Position Management & P&L (HIGH)
Goal: Accurate real-time P&L. Know our equity at all times.

| # | Priority | Task | File(s) | Notes |
|---|----------|------|---------|-------|
| E3a | CRIT | Fix live P&L — $0 cost_basis on closed positions | `positions.py` | Live P&L tracking completely broken. Can't compute equity, daily loss cap flies blind |
| E3b | HIGH | Fix dry/live budget isolation | `risk.py:698,719` | `check_city_budget()` and `correlation_discount()` read live positions for dry-run |
| E3c | HIGH | ✅ Clean 176 stale order_log entries | SQL + `autoexec.py` | DONE (2026-03-18c). 176 noise → resolved. 19 past-date live → resolved (P&L -$63.72). 25 stale placed → cancelled. Note: noise entries never affected dry budget (`_load_deployed_capital` only counts dry_run status). |
| E3d | HIGH | Audit equity tracking | `equity.py` | Compounding bankroll from wallet USDC + realized P&L. Verify math, edge cases (negative equity, redemption proceeds) |
| E3e | MED | Data API as P&L source of truth | `data_api.py` | Use Data API activity/profit endpoints for live P&L instead of broken DB tracking |

### Phase E4 — Exit Strategy & TP/SL (HIGH)
Goal: Exits fire correctly for both sides, no phantom exits.

| # | Priority | Task | File(s) | Notes |
|---|----------|------|---------|-------|
| E4a | CRIT | Fix TP/SL hardcoded "YES" side | `fills.py` | NO exits may use wrong token/side. Audit all exit paths |
| E4b | HIGH | Audit exit dedup | `fills.py`, `positions.py` | Duplicate exits bug was fixed (2026-03-16n) but needs re-verification after fills.py changes |
| E4c | HIGH | Audit intraday exit logic | `autoexec.py`, `fills.py` | YES_truncated active, NO_floor disabled. Verify exit signals actually fire and execute correctly |
| E4d | MED | Exit integration test | `tests/` | Open position → trigger TP/SL → verify exit order placed → verify position closed |

### Phase E5 — Redemption & Settlement (MED)
Goal: Winning positions automatically redeemed for USDC.

| # | Priority | Task | File(s) | Notes |
|---|----------|------|---------|-------|
| E5a | HIGH | Fix redemption spam ($0 entries) | `redeem.py`, `autoexec.py` | Was generating 500+ $0 REDEEM entries. Currently disabled |
| E5b | HIGH | Handle neg-risk redemption | `redeem.py` | 36 conditions stuck with `no_payout`. Neg-risk may return wrapped tokens |
| E5c | MED | Re-enable redemption with guards | `autoexec.py` | Only redeem when position.winner=True AND balance > 0. Rate limit to 1x/hour |
| E5d | MED | Redemption integration test | `tests/` | Resolve market → detect winner → redeem → verify USDC received |

### Phase E6 — Full Pipeline Audit & Stress Test (before live restart)
Goal: End-to-end confidence.

| # | Priority | Task | Notes |
|---|----------|------|-------|
| E6a | CRIT | Full code audit of trading/ directory | Every file in trading/ audited for bugs, edge cases, race conditions |
| E6b | HIGH | Simulate 100-order batch | Dry-run with logging: verify dedup, budget caps, fill tracking, exit logic |
| E6c | HIGH | Reconciliation script | Compare DB state vs Data API state. Run daily. Alert on drift |
| E6d | MED | ✅ Backtester °C unit fix | `scripts/backtester.py` | DONE (2026-03-18c). station_daily path now reads native °C for INTL via COALESCE. In practice all INTL use WU (no station_daily data). NYC 45%/2.19°F, Tokyo 95%/1.14°C verified. |
| E6e | MED | Document execution flow | End-to-end diagram: signal → order → fill → position → exit → redeem |

### Execution Pipeline Dependencies

```
E1 (Orders) → E2 (Fills) → E3 (Positions/P&L) → E4 (Exits) → E5 (Redemption)
                                                                      ↓
                                                              E6 (Full Audit)
                                                                      ↓
                                                              Live Restart
```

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
- **Status**: V2 stalling bug FIXED (2026-03-17c). Validation can now proceed.
- **V2 stalling bug — RESOLVED (2026-03-17c)**:
  - **Root cause**: macOS App Nap. Watchdog launched V2 via `subprocess.Popen` — child processes don't inherit launchd App Nap protection. Process state went `SN` (suspended), freezing the entire asyncio event loop.
  - **Fix**: Created `com.polymarket.v2.plist` with `KeepAlive=true` + `ProcessType=Interactive`. V2 now managed directly by launchd (same as V1 scheduler). Process state is `S` (healthy), heartbeat writing, 21/21 models in Redis.
  - **WS noise**: CLOB websocket disconnects every ~10 min (Polymarket server-side timeout). Downgraded to DEBUG level. Not a bug.
  - London/Seoul model fitting — FIXED (2026-03-17c). Root cause: `model_trainer.py` created `BayesianTempModel(city=city)` without `use_wu=True`. London/Seoul only have 6 station samples (need 22). V1 uses `config.WU_TRAIN_ENABLED=True`. Fixed to pass `use_wu=config.WU_TRAIN_ENABLED`.
- **V1 vs V2 coefficient comparison (2026-03-15)**: All 21 cities compared. Model set matches 20/21 (Seattle: V1 has HRRR in global, V2 doesn't — marginal 49.5% vs 50% threshold, both have HRRR in per-lead D-0). Intercept Δ mean=1.35, residual_std Δ mean=0.30, delta identical. Differences from V2 having ~7% more training data.
- **V1 vs V2 prediction comparison (Mar 15 D-0)**: 13/14 cities within 2°, mean μ diff=1.11°. Same top bucket for all international cities. US cities: occasional 1-bucket shift (normal coefficient drift). Singapore only outlier (2.33°C) — same top bucket regardless.
- **Intraday narrowing**: Added to V2 signal engine (2026-03-15). Station events now trigger `narrow_posterior()` with obs data from Redis.
- **Remaining validation**:
  - [x] **Fix V2 event loop stalling** — App Nap root cause, launchd plist fix (2026-03-17c)
  - [x] Fix London/Seoul model fitting failures — missing `use_wu=True` in model_trainer.py
  - [x] V2 intraday signals match V1 for same obs data — **CONFIRMED (2026-03-18)**. V1 fires EXIT_YES (position exit), V2 fires trading signals (edge computation). Different output types, same underlying obs. Seoul: V1 EXIT_YES 7°C at 06:12:20, V2 YES 7°C edge=+17% at 05:37:28 (both saw max=7.0°C). V2 generates 33 signals per city-date vs V1's 1-3 exits — V2 is more granular (every obs update), V1 only on exit triggers. Both read same `station_obs_hourly` data. Timestamp format differs (V1 naive UTC, V2 ISO+TZ offset) but events align within minutes.
  - [ ] V2 signal latency < 5s from data event to signal
  - [ ] Run V2 with intraday for 48h, compare signal output quality — **8h in / 48h (started 2026-03-18 06:00 UTC)**
- **V2 data storage confirmed (2026-03-18)**: `v2_signals` table in SQLite (267K rows). 15 columns: id, ts, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, edge, kelly, size_usd, posterior_mean, posterior_std, trigger_event. Trigger types: `forecast_sync` (scheduled), `station_sync` (sync bridge), `intraday(max=X)` (obs update). ~1,600 signals/day.
- **V1 vs V2 signal comparison (2026-03-18)**:
  - **Volume**: V2 generates 8,933 signals (7,964 forecast_sync + 960 intraday + 9 station_sync) vs V1's 69 orders for Mar 18. V2 logs all passing signals; V1 applies execution-layer filters (spread, CLOB re-pricing, budget across runs).
  - **Coverage**: Both cover all 21 cities. V2 forecast_sync fires 00:29–06:02 UTC then P2 dedup blocks re-emission (requires >5% market move). V2 intraday fires all day. V1 autoexec fires every 30 min all day.
  - **Edge comparison (8 matched city-date-bucket-side)**:
    - Very close (Δ<3%): Munich YES 11°C (0.6%), NYC YES 38-39°F (1.2%), Tel Aviv NO 23°C (2.2%)
    - Moderate (Δ 3-4%): Atlanta NO 58-59°F (3.8%), Buenos Aires NO 30°C (3.4%)
    - Diverged (Δ 8-25%): Munich NO 13°C (7.9%), Singapore NO 32°C (11.9%), Miami NO 70-71°F (25.3%)
    - Divergences explained by hours of market price drift between V2 signal (~06:00 UTC) and V1 order (~08:30+ UTC)
  - **Gap: forecast_sync dedup too aggressive for continuous trading**. After morning cycle, V2 only generates intraday narrowed signals. V1 re-evaluates fresh forecast signals all day with current market prices. This is a known limitation — Wave 6 #27 (smart polling) and Wave 7 (CLOB websocket) will enable V2 to react to market price changes.
  - **Conclusion**: Signal quality matches where timestamps align. Too early to judge performance parity — need V2 execution layer for fair comparison.
- **Target validation complete**: ~Mar 20 (48h from restart)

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
- **Note**: Must add INTL hours-to-peak gate + validation metrics (`local_hour`, `hours_to_peak`, `local_lead`) to V2 execution path. V2 signal_engine currently logs to `v2_signals` without these columns. V1 has them on all 5 `execute_signal` call sites as of 2026-03-18b.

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
  - [x] XGBoost Model B built and shadow logging active (#48-50) ✅
  - [ ] XGBoost decorrelated ensemble validated and deployed (#51-53) — optional but high-leverage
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
WAVE 4e — XGBoost Model B:    │                                        │       │
  #48 Build XGBoost ──────────┤ ✅                                     │       │
  #49 Shadow logging ─────────┤ ✅ (blocked by #48)                   │       │
  #50 XGBoost audit ──────────┤ ✅ (blocked by #48)                   │       │
  #51 Atmospheric features ───┤ ✅ (r=0.607 < 0.7 decorrelation)      │       │
  #52 48h shadow validation ──┤ IN PROGRESS (blocked by #49, #51 ✅)  │       │
  #53 OLS+XGBoost ensemble ───┤ (blocked by #52)                      │       │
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
  #28 Native °C migration ────┤ ✅ COMPLETE                           │       │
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

XGBoost track (#48-53) runs in PARALLEL with V2 Waves 5-6.
#53 ensemble feeds into V2 Wave 7 model server (#23 hot-reload).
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
| **4e** | #48-53 | In progress (Mar 16→) | XGBoost: #48-51 done, #52 in progress (r=0.607 < 0.7), #53 pending |
| **5** | #20-25 | In progress (Mar 12→17) | V2 Phase 1: #20-24 done. #25 validation in progress |
| **6** | #26,27,29 | Week of Mar 24 | V2 Phase 2: async collectors + smart polling (#28 °C done early) |
| **7** | #30-34 | Week of Apr 7 | V2 Phase 3: execution + OMS + risk gate |
| **8** | #35,36 | Week of Apr 14 | V2 Phase 4: observability + deployment |
| **9** | #37 | Week of Apr 21 | **GO LIVE** |

### Recommended Priority Order (as of 2026-03-17)

```
P0 — Unblock Trading (V1):
  A. ✅ Raise MAX_OPEN_POSITIONS to 80
  B. ✅ Dry-run: skip position count check
  C. ✅ Avoid-hours gate (11,15,17,23 ET)
  D. Commit P0 changes and restart scheduler — DONE (2026-03-17 evening)

P0.5 — BLOCKING live restart:
  N. Fix lead calc to use city local tz (INTL D-0 = -55% ROI)
  O. Block INTL D-0 when local hour > 6-8 AM
  P. Re-evaluate INTL D-0 edge threshold

P1 — Fix Live P&L:
  E. Fix position close zeroing cost_basis
  F. Fix order_log resolution (pnl=0 bug)
  G. Mark 176 stale order_log entries as resolved

NOW (parallel):
  1. #25 Fix V2 event loop stalling (blocks all V2 validation)
  2. #52 XGBoost shadow validation (14K+ signals, analyze OLS vs XGB agreement)
  3. #52 Fix predict_from_db() lead_hours type bug

NEXT:
  4. #53 Weighted OLS+XGBoost ensemble (decorrelation confirmed r=0.607)
  5. #26 V2 Phase 2: async collectors
  6. #27 Smart polling

LATER:
  7. #30-34 V2 Phase 3: OMS + execution layer
  8. #35-36 V2 Phase 4: observability + deployment
  9. #37 Go-live (V2 fully replaces V1)
```

**Rationale**: V2 stalling blocks all Phase 1 validation — must fix first. XGBoost shadow data is mature (14K signals, 354 resolved, +$18.7K hypothetical). Ensemble (#53) is highest-leverage once shadow quality is confirmed. P0.5 timezone fix blocks live trading restart. P1 live P&L tracking is flying blind.

### Critical Path

```
#3 (walk-forward) → #18 (validate edge) → #37 (go live)
#20 (Redis) → #21 (event bus) → #24 (signal engine) → #25 (validate) → #26 (collectors) → #29 (validate) → #34 (validate) → #36 (deploy) → #37
#48 (XGBoost) → #51 (atmo features) ✅ → #52 (validate, IN PROGRESS) → #53 (ensemble) → feeds into #23 (model server)
#28 (°C migration) ✅ COMPLETE — removed from critical path
```

### Parallel Tracks

Three tracks run in parallel:
1. **XGBoost track** (#48-53): Build decorrelated ensemble model. Feeds into V2 model server.
2. **V2 infrastructure track** (Waves 5-8): Build event-driven execution system.
3. **V1 live pilot**: Continues generating real P&L data and validating strategy.

They converge at Wave 7 (execution layer) and Wave 9 (go-live).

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
| XGBoost Model B | 6 | Wave 4e (4/6 done: #48-51 ✅, #52 in progress, #53 pending) |
| V2 Phase 1 (Infrastructure) | 6 | Wave 5 (5/6 done, #25 validation in progress) |
| V2 Phase 2 (Data Layer) | 4 | Wave 6 (#28 ✅ done early, 3 remaining) |
| V2 Phase 3 (Execution) | 5 | Wave 7 |
| V2 Phase 4 (Observability) | 2 | Wave 8 (#35 partially done: heartbeat, supervisor, health checks) |
| Go-Live | 1 | Wave 9 |
| **Total** | **52** | **36 done, 16 remaining** |
