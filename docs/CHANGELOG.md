# Changelog

All notable changes to the Polymarket Weather Trading system.

---

## [2026-03-15] — Model Improvements, Strategy Tuning & Bug Fixes

### Added
- **Pre-regression bias debiasing** in `bayesian_temp.py` — subtracts per-model per-lead mean bias from NWP forecasts before OLS regression (complements existing post-prediction rolling bias)
- **WU daily collector** (`collectors/wu_collector.py`) — scheduled daily at 08:00 UTC, fetches yesterday's max temp for all 21 cities from Weather Underground API
- **Portfolio simulator** (`scripts/portfolio_sim.py`) — full portfolio sim with constraints (bankroll, exposure, per-city budgets), TP/SL exits, binary resolution, and comprehensive reporting
- **NWP backfill script** (`scripts/backfill_nwp.py`) — Historical Forecast API + Previous Runs API (92-day lookback, per-lead D-0/D-1/D-2/D-3)
- **WU outlier cleaner** (`scripts/clean_wu_outliers.py`) — detects WU vs station_daily disagreements >10°F, cross-references NWP consensus, removes bad entries
- **MODEL_COVERAGE_OVERRIDES** in `bayesian_temp.py` — per-model coverage threshold (HRRR at 50% vs default 75%)

### Changed
- **NWP model count**: US cities expanded from 3-5 models to 10-11 models (added ICON, GEM, UKMO, JMA, KMA, CMA, Arpege via backfill)
- **MAX_EDGE**: reduced from 0.40 to 0.10 in `signals.py`, `compare_signals.py`, `portfolio_sim.py` — model overconfident above 10%, 5-10% edge is the sweet spot
- **T4 YES disabled**: `yes_factor=0.0` for T4 cities (NYC, Atlanta, Seattle) — 0% YES win rate in backtest
- **Backtester MAE display**: removed stale `mae * 5/9` conversion for international cities (errors already in native °C)
- **WU collector added to scheduler** (`scheduler.py`) — cron job at 08:00 UTC

### Fixed
- **WU data outliers**: removed 3 bad WU entries (2026-03-08: KORD, KDAL, KLGA — partial-day API errors giving wrong max temps)
- **Ensemble collector crash**: `sqlite3.OperationalError: database is locked` killed the APScheduler job. Added `sqlite3.OperationalError` to exception handlers in ensemble, market, and station collectors. Increased `busy_timeout` from 5s to 30s.
- **Buenos Aires °F unit bug**: order 5329 resolved with `actual_temp=81.9°F` instead of `29.0°C`. Root cause: autoexec resolved before WU data was available, fell back to station_daily °F. Re-resolved 15 orders from 2026-03-14 against WU data. Atlanta NO 76-77 outcome flipped (78→77°F).
- **14 orders missing `resolution_source`**: All 2026-03-14 orders now properly attributed to `wu_daily`.

### Changed (late)
- **Dashboard rebuilt** (`dashboard_v2.py`) — gutted ~700 lines of internal TP/SL simulation, now reads from portfolio sim DB tables (`sim_runs`, `sim_trades`, `sim_equity_curve`). Single source of truth for all P&L analysis. Added equity curve, tier/lead breakdowns, pending orders view, and re-run button.
- **Portfolio sim `save_to_db()`** — persists sim results to 3 DB tables for dashboard consumption

### Results (post-changes)
- **Portfolio sim**: +$36,439 P&L (+364% ROI), 7.4% max drawdown, Sharpe 12.38
- **US MAE improvements**: Chicago 3.16→1.28°F (-59%), Dallas 2.97→1.15°F (-61%), NYC 2.48→1.87°F (-25%)
- **TP/SL beats Hold by $3,955** (was losing to Hold before)
- **Dry-run P&L**: $24,382 → $25,686 after re-resolution (+$1,303)

---

## [2026-03-14] — Intraday Posterior, Agents, Station Fixes

### Added
- **Intraday posterior narrowing** — METAR-based live temperature tracking for D-0 position management (not signal generation)
- **Operational agents** (`scripts/agents/`) — health_ops, code_audit, edge_analysis, integration_test with Claude Code slash commands
- **Agent runner** (`scripts/agents/runner.py`) — run all/specific agents with `--json` and `--resolve` flags
- **Order health check** in `scripts/health_check.py` — validates order_log integrity
- **Resolution station reference doc** (`docs/STATIONS.md`)

### Changed
- **V2 architecture** (`docs/ARCHITECTURE_V2.md`) — async collectors, smart polling, OMS design
- **Dashboard** (`dashboard_v2.py`) — removed buggy intraday data display, added portfolio + exit strategy views

### Fixed
- **3 station mismatches** — corrected ICAO station codes for cities where resolution source didn't match Polymarket
- **Exposure tracking** — per-date + per-city-date tracking with per-city fairness budgets

---

## [2026-03-12] — Exit Strategy, Bankroll Centralization, Native Celsius

### Added
- **Exit strategy dashboard** in `dashboard_v2.py` — TP/SL simulation with tier-based rules (lotto/core/expensive)
- **Native °C pipeline** — international cities collect, store, model, and predict in native °C (no more °F→°C→°F roundtrip)
- **Parallel `_c` columns** in DB (`high_c`, `low_c`, `max_temp_c`) — collectors dual-write °C native + °F backward compat

### Changed
- **BANKROLL centralized** in `config.py` ($10K) — imported by dashboard, backtester, executor, risk
- **Tier thresholds**: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3% (canonical in `signals.py:_get_city_tier()`)
- **MAX_PORTFOLIO_EXPOSURE**: set to 80% (was 40%)
- **`parse_bucket_boundaries()`** returns native units (°F for US, °C for intl) — no conversion needed

---

## [2026-03-10] — Multi-City Expansion, CI/CD, Architecture

### Added
- **21-city expansion** — added 15 international cities (London, Paris, Tokyo, Seoul, etc.)
- **Regional NWP models** — ICON, GEM, UKMO, JMA, KMA, CMA, Arpege for all cities
- **Per-lead model fitting** — dedicated OLS regression for D-0 (with HRRR+GraphCast) and D-1 (with HRRR)
- **GraphCast** (`gfs_graphcast025`) — AI weather model for 6 US cities, D-0 only
- **Multi-city live tracker** (`models/live_tracker.py`) — real-time tracking across all cities
- **Backtester** (`scripts/backtester.py`) — walk-forward backtest with DB storage
- **Market history backfill** (`scripts/backfill_market_history.py`) — fetch resolved events from Gamma API
- **Dry-run P&L tracker** (`trading/dry_pnl.py`) — track paper trading performance
- **Auto-resolve** dry-run orders in autoexec loop
- **CI/CD** — pre-commit hooks, lint fixes, codebase formatting
- **V1 & V2 architecture docs**

### Changed
- **Market snapshot interval**: bumped to every 10 minutes
- **Sizing**: Half-Kelly with tier-based caps (lotto 3%, core 8%, expensive 6%)
- **D-0 fast loop** — aggressive sizing for same-day signals

---

## [2026-03-09] — Trading Infrastructure

### Added
- **Executor** (`trading/executor.py`) — signal generation → order placement pipeline
- **Autoexec** (`trading/autoexec.py`) — automated execution loop
- **Risk manager** (`trading/risk.py`) — exposure limits, daily loss cap, position limits
- **Position tracker** (`trading/positions.py`) — track open positions
- **Fills tracker** (`trading/fills.py`) — track order fills
- **HRRR morning strategy** (`trading/hrrr_morning.py`) — early D-0 signals from HRRR model

---

## [2026-03-06] — Foundation

### Added
- **Data pipeline** — forecast collector, ensemble collector, station collector, market collector
- **Scheduler** (`scheduler.py`) — APScheduler with cron jobs for all collectors
- **Bayesian temperature model** (`models/bayesian_temp.py`) — OLS regression on NWP ensemble
- **Signal generator** (`models/signals.py`) — edge calculation, bucket probability, sizing
- **Config** (`config.py`) — city definitions, allocations, API keys, model parameters
- **Health check** (`scripts/health_check.py`) — pipeline freshness monitoring
- **Backfill scripts** — historical data population
- **SQLite database** — `weather_trading.db` as canonical store
- **Launchd service** — `com.polymarket.weather.plist` with KeepAlive=true
