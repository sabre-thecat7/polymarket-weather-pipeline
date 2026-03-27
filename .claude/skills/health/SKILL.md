---
name: health
description: Check V2 pipeline health — process, signals, models, positions, ExitMonitor, collectors, API status
user-invocable: true
---

Run a health check on the V2 weather trading pipeline.

## V2 Process Health

1. **Process + CPU**: `ps aux | grep v2.main | grep -v grep` — should be <5% idle. 13 tasks expected.
2. **Heartbeat**: `python -c "import asyncio; from v2.redis_client import get_async_redis; from v2 import config as v2cfg; r=asyncio.run(get_async_redis()); hb=asyncio.run(r.get(v2cfg.KEY_HEARTBEAT)); print(f'Heartbeat: {hb}')"` — key is `pm:v2:heartbeat`. Should be <2 min old.
3. **All services**: `launchctl list | grep polymarket` — V2, dashboard, V1 scheduler should all have PIDs.

## Signals + Orders

4. **Signal freshness**: Latest signal should be <5 min old. Check:
   `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); print('Latest signal:', conn.execute('SELECT MAX(ts) FROM v2_signals').fetchone()[0][:19]); print('Latest order:', conn.execute('SELECT MAX(created_at) FROM v2_orders WHERE mode=\"dry\" AND status=\"filled\"').fetchone()[0][:19])"`
5. **Orders today**: `curl -s http://localhost:8070/api/summary | python3 -m json.tool` — check orders_today, rejected_today, P&L, WR, PF.
6. **Rejections**: If rejected_today > 0, check why: `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); [print(r) for r in conn.execute('SELECT city, bucket, side, edge FROM v2_orders WHERE status=\"rejected\" AND DATE(created_at)=date(\"now\") LIMIT 10').fetchall()]"`

## Models + Training

7. **XGB daily warm-start**: Check if today's warm-start ran (should trigger ~08:15 UTC Mon-Sat):
   `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); [print(f'{r[0]}: version={r[1]}, N={r[2]}, updated={r[3]}') for r in conn.execute('SELECT id, model_version, n_samples, last_updated FROM xgb_calibration_state')]"`
   - US + INTL models should show today's date if warm-start ran
   - If stale (yesterday or older on a weekday): check `grep "warm-start" logs/v2_error.log | tail -5`
   - Manual trigger: `python -c "from v2.model_trainer import _fit_xgb_warm_start; print(_fit_xgb_warm_start())"`
8. **Feature mismatch**: `grep -c "Feature shape mismatch" logs/v2_error.log` — should be 0.
9. **OLS training**: `grep "Training cycle complete" logs/v2_error.log | tail -3` — should show 35/35 cities every 6h.
10. **Conformal calibration**: `grep "Conformal" logs/v2_error.log | tail -5` — should show calibration after each OLS/XGB cycle.

## Position Management + ExitMonitor

11. **Trailing TP status**:
    `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); print('Trailing:', conn.execute('SELECT COUNT(*) FROM v2_positions WHERE tp_activated=1 AND status=\"open\"').fetchone()[0]); print('Armed:', conn.execute('SELECT COUNT(*) FROM v2_positions WHERE tp_activation IS NOT NULL AND tp_activated=0 AND status=\"open\"').fetchone()[0]); print('Hold:', conn.execute('SELECT COUNT(*) FROM v2_positions WHERE exit_strategy=\"hold\" AND status=\"open\"').fetchone()[0])"`
12. **ExitMonitor**: `grep "ExitMonitor" logs/v2_error.log | tail -5` — should show stats every 5 min (checks, activations, exits, queue depth).
13. **Position resolver**: `grep "Position resolver\|price resolved\|TRAILING TP" logs/v2_error.log | tail -10`

## Collectors + API

14. **Forecast cycle time**: `grep "forecast.*cycle complete" logs/v2_error.log | tail -3` — should be 50-80s with API key. If >200s, API key may not be loading.
15. **API key active**: `python -c "from config import OPEN_METEO_API_KEY, OPEN_METEO_BASE; print(f'Key loaded: {bool(OPEN_METEO_API_KEY)}'); print(f'URL: {OPEN_METEO_BASE}')"` — should show `customer-api.open-meteo.com`.
16. **429 errors**: `grep -c "429" logs/v2_error.log` — should be 0 with Professional API key. If non-zero, check if key is loading correctly.
17. **All collectors**: `grep "cycle complete" logs/v2_error.log | tail -5` — forecast, station, ensemble, market should all show recent completions.

## V1 Scheduler (minimal — collectors disabled)

18. **V1 status**: `launchctl list com.polymarket.weather` — should be running. V1 only runs WU daily, METAR intraday, autoexec dry-run. Collectors are DISABLED (V2 handles collection).
19. **WU daily**: `grep "collect_wu_daily" logs/scheduler_error.log | tail -3` — runs at 08:00 UTC.

## Quick Dashboard Check

20. `curl -s http://localhost:8070/api/summary | python3 -m json.tool` — full KPI snapshot.

## Diagnostic Ladder (when something is wrong)

1. V2 down → `launchctl stop com.polymarket.v2` (KeepAlive restarts)
2. Heartbeat stale → check if training (takes 60-90s), wait, or restart
3. No signals → check forecast freshness, Redis hydration
4. API key not working → verify Keychain: `security find-generic-password -s openmeteo -a apikey -w`
5. ExitMonitor dead → check task list in `grep "V2 running" logs/v2_error.log | tail -1` — should show 13 tasks including exit_monitor
6. XGB warm-start not firing → check `_has_new_wu_data()`, check it's past 08:00 UTC, check it's not Sunday
