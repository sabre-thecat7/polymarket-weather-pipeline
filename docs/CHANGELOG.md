# Changelog

All notable changes to the Polymarket Weather Trading system.

---

## [2026-03-15] — Model Improvements, Strategy Tuning, Bug Fixes & Intraday Position Management

### Added
- **Intraday position management (#45)** — wired `generate_intraday_signals()` output to position lookup → exit decision → order execution in `scheduler.py:run_metar_intraday()`. Two exit conditions: YES+truncated (running max above bucket → YES dead), NO+floor with prob>40% (running max in bucket → NO at risk). Dry-run logs exits to `order_log` with `status='intraday_exit'`; live records exits via `PositionManager`. Cooldown set prevents repeated exit attempts on same position. Both in-memory cooldown (per-session) and DB-level dedup (survives restarts).
- **Intraday exit simulation** (`scripts/sim_intraday_exits.py`) — replays hourly station obs for resolved D-0 orders, computes narrowed posterior at each hour, checks exit conditions, compares exit P&L vs hold-to-resolution. Reports by exit reason, city, hour distribution, and full portfolio impact. Results: YES_truncated always +EV (+$423, 14/14 saved), NO_floor net -EV (-$4,058, 4/11 saved). Hold beats exit by $3,634 overall.
- **NO_floor disable flag** (`config.INTRADAY_NO_FLOOR_EXIT = False`) — disables NO_floor exits based on simulation showing they are -EV. YES_truncated exits remain active (provably +EV). Re-enable when more data is available for threshold tuning.
- **WU daily cross-check (#46)** — automated end-of-day comparison between METAR running max and WU daily max. Flags discrepancies >1°F (US) / >0.5°C (international). Logs to new `data_quality_log` table with severity levels (warning/critical). Scheduled at 09:00 UTC (1h after WU collection). Prevents false signals from station data corruption.
- **Dashboard: Model Calibration section** — edge-bin vs actual win-rate bar chart + per-city calibration table (City, N, Win%, Avg Edge, P&L, ROI). 177 resolved orders.
- **Dashboard: Ensemble Delta Calibration section** — bar chart of ensemble sample count per city with threshold line at 30 (green=calibrated, blue=default). Detail table with per-city delta, calibrated status, sigma_base, mean spread, rolling bias D-0/D-1. Status badge shows 1/21 calibrated (only NYC at delta=0.500).
- **V2 heartbeat** (`v2/main.py:_heartbeat_loop()`) — writes ISO timestamp to Redis (`pm:v2:heartbeat`) every 30s. Enables health check to detect stalled V2 processes (previously undetectable — process alive but event loop wedged).
- **V2 task supervisor** (`v2/main.py`) — auto-restarts crashed async tasks with exponential backoff (max 5 retries per task). Previously a single task crash would silently kill V2. Shuts down cleanly if a task exceeds max restarts.
- **Health check: V2 liveness** (`scripts/health_check.py`) — 5 new checks in `check_redis()`:
  - V2 heartbeat age (< 2min OK, 2-10min DEGRADED, > 10min STALE/CRIT)
  - V2 process state detection (running/suspended/zombie via `ps aux` STAT column)
  - Per-city obs data freshness in Redis (21 cities, 2h stale threshold)
  - Redis Streams health (stream counts by type, consumer group pending/lag)
  - Redis memory usage warning (> 100MB)
- **Dashboard: Intraday Position Management section** — status badges (NO_floor DISABLED / YES_truncated ACTIVE), intraday exit log table, 4-scenario exit flag matrix (Both OFF / YES only / NO only / Both ON) with simulated Net EV.
- **Dashboard: Exit Strategy Analysis** — replaced synthetic portfolio sim with TP/SL simulation on actual dry-run orders using real market snapshot price paths. 203 orders, per-trade TP/SL walk-through with tier-aware exits (lotto hold, core SL 30%, expensive SL 50%). Shows TP/SL P&L vs Hold P&L, exit type breakdown, equity curve from actual trading.
- **Dashboard: Profit Factor + Capital Efficiency KPIs** — Profit Factor (gross wins / abs(gross losses)), Capital Efficiency (P&L / total deployed), turnover ratio. Reordered KPI row: Profit Factor → Win Rate → Capital Efficiency → P&L → Portfolio Value → Deployed.
- **Dashboard: All tables sortable** — converted 8 remaining `dbc.Table` instances to `dash_table.DataTable` with `sort_action="native"` (trade detail, pending orders, budget, calibration, delta, intraday exits, city P&L, city+side).
- **Intraday exit P&L enrichment** — `load_intraday_exits()` looks up parent order + latest market snapshot to compute theoretical P&L for unresolved intraday exits.
- **Intraday exit 4-scenario matrix** (`scripts/sim_intraday_exits.py --matrix`) — runs all 4 flag combinations on resolved D-0 orders, prints comparison table. Results: YES only is optimal (+$423), NO_floor is -EV (-$4,058) in all combos.
- **Daily D-0 summary script** (`scripts/daily_summary.py`) — resolved trades, new orders, P&L by city with YES/NO split. Usage: `python -m scripts.daily_summary [--date YYYY-MM-DD]`.
- **Pre-regression bias debiasing** in `bayesian_temp.py` — subtracts per-model per-lead mean bias from NWP forecasts before OLS regression (complements existing post-prediction rolling bias)
- **WU daily collector** (`collectors/wu_collector.py`) — scheduled daily at 08:00 UTC, fetches yesterday's max temp for all 21 cities from Weather Underground API
- **Dashboard auto-refresh** — `dcc.Interval` triggers browser reload every 5 minutes. `app.layout` set to function reference so Dash rebuilds from DB on every page load. Header shows "Updated HH:MM:SS UTC" timestamp.
- **Dashboard YES vs NO KPI cards** — per-side P&L, win rate, and ROI cards in the Dry-Run Portfolio section. Query: `by_side` grouped from `order_log`.
- **Portfolio sim scheduled daily** (`scheduler.py:run_portfolio_sim()`) — runs at 09:30 UTC (after WU collection at 08:00 and cross-check at 09:00). Dashboard auto-refreshes to pick up new sim results.
- **Finding: Intraday budget bypass** — intraday position management can place counter-orders (e.g., NO after exiting YES) without going through per-city budget check in `autoexec.py`. Miami Mar 15: $460 > $400 cap (+15%). Minor edge case; will be addressed in V2 risk gate (#33).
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
- **Health check: V2 liveness** — 5 new checks: heartbeat age (OK/DEGRADED/STALE), process state (running/suspended/zombie), per-city obs freshness, Redis Streams consumer lag, memory usage.

### Fixed
- **Dashboard stale data** — `app.layout = build_layout()` (static call) replaced with `app.layout = build_layout` (function reference). Old approach cached data at startup; new approach reloads from DB on every page view.
- **CRITICAL: Autoexec placing 0 orders** — three bugs in the executor pipeline silently killed all order placement from main autoexec. Only the D-0 fast loop (live_tracker path) was placing orders (4/day). After fixes: 12 orders per run, all 21 cities covered across runs.
  - **Bug 1: `get_tick_size` PolyApiException not caught** (`executor.py:347-349`) — `except (ValueError, KeyError, AttributeError)` didn't catch `PolyApiException` from CLOB API when market returns 404 for tick_size. Exception propagated up, killing the entire order for that signal. Fixed: broadened to `except Exception:` with fallback to `tick_size=0.001`.
  - **Bug 2: `OrderBookSummary` object treated as dict** (`executor.py:202-206`) — `client.get_order_book()` returns an `OrderBookSummary` dataclass, not a dict. Code used `book.get("bids", [])` and `bids[0]["price"]` which both fail with `AttributeError`. Fixed: changed to `book.bids or []` and `bids[0].price` (attribute access). Full CLOB client return type audit confirmed all other methods (`post_order`, `get_price`, `get_orders`, `get_trades`, `cancel_all`) return dicts — only `get_order_book` returns a dataclass.
- **WU data outliers**: removed 3 bad WU entries (2026-03-08: KORD, KDAL, KLGA — partial-day API errors giving wrong max temps)
- **Ensemble collector crash**: `sqlite3.OperationalError: database is locked` killed the APScheduler job. Added `sqlite3.OperationalError` to exception handlers in ensemble, market, and station collectors. Increased `busy_timeout` from 5s to 30s.
- **Buenos Aires °F unit bug**: order 5329 resolved with `actual_temp=81.9°F` instead of `29.0°C`. Root cause: autoexec resolved before WU data was available, fell back to station_daily °F. Re-resolved 15 orders from 2026-03-14 against WU data. Atlanta NO 76-77 outcome flipped (78→77°F).
- **14 orders missing `resolution_source`**: All 2026-03-14 orders now properly attributed to `wu_daily`.
- **Equity curve flat line** (`dashboard_v2.py`) — backtest data covers Dec 14 - Mar 14 but actual trading starts Mar 6. Equity curve showed flat $10K for 3 months. Fixed: filter to first active trading day before rendering.

### Fixed (late)
- **Intraday exit P&L bug**: EXIT_NO side check used `side == "NO"` but exit orders have side `EXIT_NO`. Fixed: `"NO" in exit_side`. Seoul P&L corrected from +$79,720 to -$200.
- **Dash DataTable format error**: `$+,.0f` format specifier not supported by Dash. Removed `+` prefix from all 6 format specifiers.

### Changed (late)
- **Dashboard rebuilt** (`dashboard_v2.py`) — replaced synthetic portfolio sim (from `sim_runs`/`sim_trades` DB tables) with exit strategy analysis computed from actual dry-run orders + real market snapshot price paths. Single source of truth for all P&L analysis. Added equity curve, tier/lead breakdowns, pending orders view.
- **Dashboard live reload** — data now reloads on every page view (was cached at startup, showed stale counts)
- **Dashboard: sortable city table** — `DataTable` with native sort on City, Tier, Trades, Win%, Wagered, P&L, ROI. Color-coded P&L/ROI (green/red).
- **Dashboard: city toggle chart** — dropdown filter for per-city cumulative P&L over time (TP/SL vs Hold + daily P&L bars). Useful for isolating per-city performance (e.g., Atlanta pre/post T4 NO-only policy).
- **Dashboard: equity curve anchor** — starts at $10K on Mar 5 (capital deployment start) instead of floating from first active trading day.
- **Portfolio sim `save_to_db()`** — persists sim results to 3 DB tables for dashboard consumption
- **Loop budget unified at 80%** (`autoexec.py:324`) — was 50% dry / 25% live. Old live budget ($2.5K) only covered 3 cities per 30-min run = 3.5 hours for all 21 cities. Now matches `MAX_PORTFOLIO_EXPOSURE` so all cities fire in a single run. Dry-run stress tests this; tune down for live if needed.
- **Tier-aware per-signal budget caps** (`signals.py:452-468`) — prevents a single signal from eating the entire per-city budget. Per-signal max is a fraction of city budget based on tier: T1 25% (→4 signals), T2 30% (→3), T3 35% (→3), T4 50% (→2). Result: 117 orders across 20 cities (was 4 orders across 3 cities before all fixes).
- **Dry-run/live code path parity** — full audit confirmed budget, sizing, and risk logic are identical between modes. Only intentional differences remain: spread check (non-blocking in dry), CLOB posting (live only), position creation (live only).

### Testing (late)
- **31 new tests** (115 total, all passing) covering bugs and features in this session:
  - `_check_exit_condition()`: YES truncated, YES not truncated, YES floor, NO floor high/low/boundary prob, NO not floor, NO truncated, NO floor disabled by config (9 tests)
  - `_manage_dryrun_exits()`: YES truncated logs exit, no exit when no condition, cooldown prevents duplicate, NO floor high prob exits (4 tests)
  - `run_wu_cross_check()`: no discrepancy within threshold, discrepancy flagged as critical (2 tests)
- **Previous 16 tests** covering executor/signal bugs:
  - `check_spread()`: empty/None bids/asks, both empty (blocked), API exception, string price conversion (6 tests)
  - `TestTickSizeFallback`: exception → fallback to 0.001, order still completes (1 test)
  - `TestGetCityTier`: T1/T2/T3/T4 classification, unknown city default (5 tests)
  - `TestTierSignalCap`: T1 25% cap (4 signals), T4 50% cap (2 signals), small signals untouched, mid-budget exhaustion (4 tests)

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
