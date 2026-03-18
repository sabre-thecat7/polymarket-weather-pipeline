---
name: health
description: Check pipeline health, collector freshness, Redis/V2 liveness, and resolve dry-run P&L
user-invocable: true
---

Run a health check on the polymarket weather trading pipeline and resolve dry-run orders.

1. Run `python -m scripts.agents.health_ops --resolve` to check pipeline health and resolve pending dry orders
2. Run `python -m scripts.health_check --verbose` for the full detailed health report
3. Investigate any CRIT or WARN issues:
   - **Collectors stale**: check `python -c "import sqlite3; conn = sqlite3.connect('data/weather_trading.db'); print([dict(r) for r in conn.execute('SELECT * FROM collector_log ORDER BY ts DESC LIMIT 10').fetchall()])"` for errors
   - **Scheduler down**: check `launchctl list | grep polymarket`
   - **Redis unreachable**: check `redis-cli ping`
   - **V2 heartbeat stale/missing**: Run the V2 diagnostic ladder (see below)
   - **V2 process state SN**: Should not happen — V2 is managed by launchd (`com.polymarket.v2.plist`) which prevents App Nap. If SN, check if launchd plist is loaded: `launchctl list com.polymarket.v2`
   - **Obs data stale**: Sync bridge (SQLite → Redis) not running. Check V2 process, or re-hydrate: `python -c "from v2.redis_client import hydrate_from_sqlite; hydrate_from_sqlite()"`
   - **Consumer group lag**: Redis Streams consumers falling behind. Check signal_engine and model_reload tasks in V2.
   - **Budget violations**: Check dates — pre-Mar-15 violations are historical (pre-fix). Post-Mar-15 violations are real bugs.
4. Report the dry-run P&L with analysis:
   - Overall: total trades, win rate, P&L, ROI
   - By side: YES vs NO performance
   - By city: which cities are profitable
   - Flag any anomalies (e.g., °F temps in °C city orders, unreasonably large P&L)
5. Check for newly pending orders that could resolve and explain why they haven't yet
6. Run `python -m trading.dry_pnl --check --all` to spot-check resolution source disagreements:
   - If any Polymarket vs WU disagreements found, investigate — these affect P&L accuracy
   - Station-only disagreements are expected (station data is less reliable than WU/Polymarket)
   - For specific city-dates: `python -m trading.dry_pnl --check <City> <YYYY-MM-DD>`
7. Take corrective actions based on the findings, such as restarting processes, rehydrating data, or addressing budget violations
8. **V2 diagnostic ladder** (when heartbeat stale but process alive):
   - Step 1: Check async Redis — `python -c "import asyncio; from v2.redis_client import get_async_redis; r=asyncio.run(get_async_redis().ping()); print('OK' if r else 'FAIL')"`
   - Step 2: Check if V2 is in training (can take 60-90s, heartbeat pauses) — `tail -5 logs/v2_error.log`
   - Step 3: Restart V2 via launchd — `launchctl stop com.polymarket.v2` (KeepAlive auto-restarts it). If launchd plist not loaded: `launchctl load ~/Library/LaunchAgents/com.polymarket.v2.plist`
   - Step 4: Wait 15s after restart, then verify heartbeat — first training cycle takes ~60s, heartbeat should appear within 15s
   - After unclean shutdown (power outage, force kill), Redis state is likely corrupt. Flush+rehydrate: `python -c "from v2.redis_client import hydrate_from_sqlite; hydrate_from_sqlite()"` then `launchctl stop com.polymarket.v2`
9. Run `python -m scripts.daily_summary` for today's D-0 trading summary (resolved trades, new orders, P&L by city with YES/NO split)