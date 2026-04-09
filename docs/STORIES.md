# Phase: OPS Observability System (Option B)
Mode: batch
Started: 2026-04-09
Last updated: 2026-04-09

---

## Story 1: Metrics Persistence Layer
Status: in-progress

As a live trading operator, I want operational metrics automatically collected and persisted
every 15 minutes so that I can trend system health over time and detect degradation before
it becomes an outage.

Acceptance criteria:
- [ ] `ops_metrics` table in trading.db with ~20 KPI columns + timestamp
- [ ] `ops_alerts` table for active/resolved alerts
- [ ] V2 async task `_ops_metrics_loop()` writes a row every 15min
- [ ] First row written immediately on startup (bootstrap)
- [ ] Task auto-restarts on failure (wired into task_factories)
- [ ] 30-day retention with auto-cleanup
- [ ] Error handling: DB write failure logged as WARNING, never crashes the loop

### Chunks:
- [ ] Chunk 1: Schema + migration (ops_metrics, ops_alerts tables)
- [ ] Chunk 2: Metrics collector function (reads Redis, DB, logs — returns dict)
- [ ] Chunk 3: V2 async task + wiring into main.py task_factories

E2e tests: pending
Docs updated: no

---

## Story 2: Execution Quality + P&L Tracking
Status: pending

As a quant, I want daily execution quality snapshots and P&L attribution persisted
so that I can detect slippage drift, fill rate degradation, and drawdowns.

Acceptance criteria:
- [ ] `pnl_daily` table with daily P&L by city, side, lead, mode
- [ ] Execution quality: fill rate, cancel rate, slippage avg, latency P50/P95
- [ ] Daily snapshot runs in trainer cycle (once per day after WU)
- [ ] Cumulative equity curve computable from pnl_daily
- [ ] Error handling: missing data logs WARNING, doesn't skip entire snapshot

### Chunks:
- [ ] Chunk 4: Schema (pnl_daily table)
- [ ] Chunk 5: Daily snapshot function
- [ ] Chunk 6: Wire into model_trainer daily cycle

E2e tests: pending
Docs updated: no

---

## Story 3: Threshold Alerting
Status: pending

As a live trading operator, I want automatic alerts when operational thresholds are
breached so that I don't need to manually check the dashboard to catch failures.

Acceptance criteria:
- [ ] 10+ threshold checks (heartbeat, loss cap, PF, fill rate, wallet, drawdown, etc.)
- [ ] macOS notification for CRITICAL alerts
- [ ] Telegram notification when TELEGRAM_BOT_TOKEN configured
- [ ] Alerts auto-resolve when condition clears
- [ ] ops_alerts table tracks active/resolved alerts
- [ ] Error handling: alert check failure logs ERROR, never blocks trading

### Chunks:
- [ ] Chunk 7: Alert engine (thresholds, create/resolve, notify via macOS + Telegram)
- [ ] Chunk 8: Wire into ops_metrics_loop (runs after each collection)

E2e tests: pending
Docs updated: no

---

## Story 4: Dashboard Integration
Status: pending

As a live trading operator, I want a "System Health" section on the dashboard with
metric sparklines and alert banners so that I can see trends at a glance.

Acceptance criteria:
- [ ] `/api/ops-metrics` — time series for sparklines (last 24h)
- [ ] `/api/ops-alerts` — active alerts with severity + age
- [ ] `/api/pnl-daily` — daily P&L snapshots for equity curve
- [ ] Dashboard HTML: System Health section with sparklines + alert banner
- [ ] Error handling: empty data returns empty array, not 500

### Chunks:
- [ ] Chunk 9: Three API endpoints in dashboard_v2_api.py
- [ ] Chunk 10: Dashboard HTML — System Health tab with sparklines + alerts

E2e tests: pending
Docs updated: no
