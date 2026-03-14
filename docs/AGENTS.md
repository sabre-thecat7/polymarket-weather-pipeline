# Operational Agents

Four automated agents monitor the trading pipeline. Each has two modes:

1. **Python scripts** (`scripts/agents/`) — deterministic checks, structured output, schedulable
2. **Claude slash commands** (`~/.claude/commands/`) — AI-driven investigation, cross-referencing, auto-fixing

## Agent Registry

| Agent | Category | Script | Slash Command | Schedule |
|-------|----------|--------|---------------|----------|
| Health & Ops | Operations/Monitoring | `python -m scripts.agents.health_ops` | `/health` | Every 30 min |
| Code Audit | Quality/Safety | `python -m scripts.agents.code_audit` | `/audit` | Daily 06:00 UTC |
| Edge Analysis | Strategy/Analytics | `python -m scripts.agents.edge_analysis` | `/edge-analysis` | Weekly (Sunday) |
| Integration Test | Integration Testing | `python -m scripts.agents.integration_test` | `/validate` | After deploys |

## Running

```bash
# Individual agents
python -m scripts.agents.health_ops --resolve    # resolve dry orders + health check
python -m scripts.agents.code_audit --verbose    # full audit with details
python -m scripts.agents.edge_analysis           # backtest vs P&L comparison
python -m scripts.agents.integration_test -v     # schema + data flow validation

# All agents at once
python -m scripts.agents.runner                  # run all 4
python -m scripts.agents.runner --agents health_ops edge_analysis  # subset
python -m scripts.agents.runner --json           # structured JSON output
python -m scripts.agents.runner --list           # show available agents

# Claude slash commands (in Claude Code)
/audit            # AI-driven code audit — finds bugs, investigates, fixes
/health           # Pipeline health + dry-run P&L with anomaly investigation
/edge-analysis    # Edge calibration + strategy recommendations
/validate         # Post-migration validation with auto-fix
```

## Agent Details

### 1. Health & Ops (`health_ops`)

**Purpose**: Daily operational monitoring of the entire pipeline.

**Checks**:
- Collector freshness (forecast 90min, ensemble 420min, station 90min, market 45min)
- Table sizes (minimum row counts for 6 core tables)
- Data freshness (latest timestamps for NWP, ensemble, obs, market)
- Celsius data flow (all international cities writing native °C)
- Scheduler process status
- Redis connectivity and key counts
- Dry-run P&L summary (overall, by side, by city)

**Exit codes**: 0=healthy, 1=warnings, 2=critical

**Schedule interval**: Every 30 minutes. This is the most frequent agent because collector
staleness and scheduler crashes need fast detection. The `--resolve` flag should be used in
the daily morning run to resolve overnight dry orders.

### 2. Code Audit (`code_audit`)

**Purpose**: Static analysis to catch bugs before they reach production.

**Checks**:
- Unit consistency: °C/°F used correctly across pipeline
- Kelly formula: separate YES/NO formulas with correct denominators
- fills.py: Method 3 (premature resolution) properly removed
- Edge cap: max edge limit exists to prevent overconfident sizing
- Opposing positions: dedup prevents YES+NO on same bucket
- busy_timeout: all sqlite3.connect() calls have PRAGMA busy_timeout
- Config: all cities have temperature_unit set
- Collector dual-write: _f and _c columns written correctly
- Position size alignment: MAX_POSITION_PCT matches tier_cap
- DB schema: all expected °C columns exist

**Exit codes**: 0=clean, 1=warnings, 2=bugs found

**Schedule interval**: Daily at 06:00 UTC (before US market open). Also run before any
deployment or after any code change to models/, trading/, or collectors/.

### 3. Edge Analysis (`edge_analysis`)

**Purpose**: Validate that the model has real edge over the market.

**Reports**:
- Backtest by city: MAE, hit rate, avg top probability
- Backtest by lead time: D-0 through D-3 performance
- US vs International comparison
- Edge calibration: does higher model edge → higher win rate?
- P&L concentration: what % of P&L comes from top 5 trades?
- YES vs NO performance breakdown
- Dry-run P&L vs backtest edge per city

**Exit codes**: 0=edge confirmed (hit>45%), 1=edge marginal (30-45%), 2=no edge (<30%)

**Schedule interval**: Weekly on Sunday 00:00 UTC. This gives a full week of data to analyze.
Also run after any model parameter changes (regression coefficients, delta calibration,
bias correction thresholds) to verify edge hasn't degraded.

### 4. Integration Test (`integration_test`)

**Purpose**: End-to-end validation after schema changes or migrations.

**Tests**:
- DB schema: all expected tables and columns exist
- Celsius data flow: °C columns populated for international cities
- Config consistency: all cities have required keys
- Model predictions: BayesianTempModel produces sane predictions for NYC/London/Tokyo
- Signal generation: generate_signals returns valid output
- US city data: °F values in expected range
- Dry-run resolution: resolved orders have correct unit temps

**Exit codes**: 0=pass, 1=warnings, 2=failures

**Schedule interval**: On-demand after schema migrations, collector changes, or model updates.
Not scheduled for continuous running since schema changes are infrequent.

## Pipeline Data Flow

```
Open-Meteo API ──→ forecast_collector ──→ nwp_forecasts (high_f, high_c)
                   ensemble_collector ──→ ensemble_forecasts (high_mean_f/c, high_std_f/c)
IEM/NWS/OM API ──→ station_collector  ──→ station_obs_hourly (temp_f, temp_c)
                                      ──→ station_daily (max_temp_f/c)
Polymarket API ──→ market_collector   ──→ market_snapshots (yes_price, fetch_ts)

nwp_forecasts + station_daily ──→ BayesianTempModel.fit() ──→ calibration_state
calibration_state ──→ BayesianTempModel.predict_from_db() ──→ posterior (mean, std)
posterior + market_snapshots ──→ generate_signals() ──→ signals (side, size, edge)
signals ──→ autoexec ──→ order_log (dry_run or live)
order_log + station_daily ──→ dry_pnl --resolve ──→ order_log (resolved, won, pnl)
```

### Unit Flow (International Cities)

```
Open-Meteo API (°C native) ──→ collectors ──→ DB (_c cols: native °C, _f cols: converted)
DB ──→ model (COALESCE: prefer _c, fallback _f→°C) ──→ prediction in °C
prediction °C + market buckets (°C labels) ──→ signals (native °C throughout)
resolution: station_daily.max_temp_c ──→ dry_pnl (°C actual vs °C bucket)
```

### Unit Flow (US Cities)

```
IEM/NWS API (°F native) ──→ collectors ──→ DB (_f cols: native °F, _c cols: NULL)
DB ──→ model (reads high_f directly) ──→ prediction in °F
prediction °F + market buckets (°F labels) ──→ signals (native °F throughout)
resolution: station_daily.max_temp_f ──→ dry_pnl (°F actual vs °F bucket)
```

## Scheduler Integration

The 4 agents can be added to `scheduler.py` alongside existing jobs:

| Job | Current Interval | Agent |
|-----|-----------------|-------|
| collect_forecasts | 60 min | — |
| collect_ensembles | 6 hours | — |
| collect_stations | 15 min | — |
| collect_markets | 3 min | — |
| run_auto_execute | 30 min | — |
| run_d0_fast | 5 min | — |
| run_hrrr_morning | cron 8:15-12:15 ET | — |
| **health_ops** | **30 min** | health_ops |
| **code_audit** | **daily 06:00 UTC** | code_audit |
| **edge_analysis** | **weekly Sun 00:00** | edge_analysis |

The `integration_test` agent is on-demand only — not added to the scheduler.
