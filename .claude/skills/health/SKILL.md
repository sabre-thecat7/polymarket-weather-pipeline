---
name: health
description: Check pipeline health, collector freshness, Redis/V2 liveness, OMS status, and resolve dry-run P&L
user-invocable: true
---

Run a health check on the polymarket weather trading pipeline.

## V1 Health (scheduler + dry-run)

1. Run `python -m scripts.agents.health_ops --resolve` to check pipeline health and resolve pending V1 dry orders
2. Run `python -m scripts.health_check --verbose` for the full detailed health report
3. Investigate any CRIT or WARN issues:
   - **Collectors stale**: check `python -c "import sqlite3; conn = sqlite3.connect('data/weather_trading.db'); print([dict(r) for r in conn.execute('SELECT * FROM collector_log ORDER BY ts DESC LIMIT 10').fetchall()])"` for errors
   - **Scheduler down**: check `launchctl list | grep polymarket`
   - **Redis unreachable**: check `redis-cli ping`
   - **Budget violations**: Check dates — pre-Mar-15 violations are V1 historical (pre-fix). V2 budget violations indicate real bugs.
4. Report V1 dry-run P&L: total trades, win rate, P&L, ROI, by side, by city
5. Run `python -m trading.dry_pnl --check --all` to spot-check resolution source disagreements

## V2 Health (OMS + execution layer)

6. Run `python -m scripts.validate_v2_execution --hours 24` to check:
   - V2 vs V1 order comparison per city-date
   - Signal → order latency (should be <1s in dry mode)
   - Orphan check: orders without positions, positions without orders
   - Position lifecycle status (open/closed/legacy counts)
7. Check V2 dashboard: `curl -s http://localhost:8070/api/summary | python3 -m json.tool`
   - Verify: bankroll, deployed capital within 80% cap, P&L, open positions
   - If dashboard not running: `uvicorn dashboard_v2_api:app --port 8070`
8. Check V2 process + Redis:
   - **V2 heartbeat stale/missing**: Run V2 diagnostic ladder (see below)
   - **V2 process**: `launchctl list com.polymarket.v2` — should show PID + exit=0
   - **Obs data stale**: Sync bridge should keep Redis fresh. If not: `python -c "from v2.redis_client import hydrate_from_sqlite; hydrate_from_sqlite()"`
   - **Consumer group lag**: Check signal_engine and model_reload tasks
   - **Signal engine silent**: Check `grep "Signal cycle" logs/v2_error.log | tail -5` — should show per-cycle metrics
9. Check V2 OMS health:
   - **Dedup working**: `grep "OMS dedup" logs/v2_error.log | wc -l`
   - **Risk gate active**: `grep "RISK GATE" logs/v2_error.log | tail -5`
   - **Trailing TP**: Check `SELECT COUNT(*) FROM v2_positions WHERE tp_activated = 1`
   - **Position resolver**: Check `grep "Position resolver" logs/v2_error.log | tail -5`
10. V2 diagnostic ladder (when heartbeat stale but process alive):
    - Step 1: Check async Redis — `python -c "import asyncio; from v2.redis_client import get_async_redis; r=asyncio.run(get_async_redis().ping()); print('OK' if r else 'FAIL')"`
    - Step 2: Check if V2 is in training (can take 60-90s, heartbeat pauses) — `tail -5 logs/v2_error.log`
    - Step 3: Restart V2 via launchd — `launchctl stop com.polymarket.v2` (KeepAlive auto-restarts it)
    - Step 4: Wait 15s, verify heartbeat. After unclean shutdown: flush+rehydrate Redis then restart.

## Daily Summary

11. Run `python -m scripts.daily_summary` for V1 D-0 trading summary
12. Check V2 dashboard at http://localhost:8070 for live position P&L

## Key V2 Files
- `v2/oms.py` — order state machine, dedup, trade_enabled, risk gate
- `v2/risk_gate.py` — 5 pre-trade checks (daily loss 20%, max positions 150, spread, stale, ensemble sizing)
- `v2/position_manager.py` — hybrid exit strategy, trailing TP monitor, position resolver
- `v2/bankroll.py` — effective_bankroll (compounding toggle, 10% floor)
- `v2/signal_engine.py` — Strategy G routing, signal generation, OMS dispatch
- `dashboard_v2_api.py` — FastAPI dashboard (port 8070)
- `scripts/validate_v2_execution.py` — V2 execution validation
