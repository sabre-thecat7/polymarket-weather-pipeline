---
name: health
description: Check V2 pipeline health — process, signals, models, positions, ExitMonitor, collectors, API status
user-invocable: true
---

Run a health check on the V2 weather trading pipeline.

Canonical operator reference: `docs/OPS_COMMANDS.md`. Prefer the commands there when
this skill conflicts with older inline notes.

## DB Split Health

0. **Verify split DBs exist and are being written to**:
   ```
   ls -lh data/trading.db data/weather.db data/market_ts.db
   python -c "from db_router import get_conn, is_split; print(f'Split: {is_split()}')"
   ```
   - All 3 files should exist with non-zero size. `is_split()` should return `True`.
   - **No writes to monolithic DB**: `lsof data/weather_trading.db` — should show NO open file handles (read-only archive). If processes hold it open, they still use the old `config.DB_PATH` directly instead of `db_router.get_conn()`.
   - **Tier sizes**: trading ~200MB, weather ~8GB, market_ts ~2-5GB.

## V2 Process Health

1. **Process + CPU**: `ps aux | grep v2.main | grep -v grep` — should be <5% idle. 14 tasks expected.
2. **Heartbeat**: `python -c "import asyncio; from v2.redis_client import get_async_redis; from v2 import config as v2cfg; r=asyncio.run(get_async_redis()); hb=asyncio.run(r.get(v2cfg.KEY_HEARTBEAT)); print(f'Heartbeat: {hb}')"` — key is `pm:v2:heartbeat`. Should be <2 min old.
3. **All services**: `launchctl list | grep polymarket` — V2, dashboard, V1 scheduler should all have PIDs.

## Signals + Orders

4. **Signal freshness**: Latest signal should be <5 min old. Check:
   `python -c "from db_router import get_conn; conn=get_conn('trading'); print('Latest signal:', conn.execute('SELECT MAX(ts) FROM v2_signals').fetchone()[0][:19]); print('Latest order:', conn.execute('SELECT MAX(created_at) FROM v2_orders WHERE mode=\"dry\" AND status=\"filled\"').fetchone()[0][:19])"`
5. **Orders today**: `curl -s http://localhost:8070/api/summary | python3 -m json.tool` — check orders_today, rejected_today, P&L, WR, PF.
6. **Rejections**: If rejected_today > 0, check why: `python -c "from db_router import get_conn; conn=get_conn('trading'); [print(r) for r in conn.execute('SELECT city, bucket, side, edge FROM v2_orders WHERE status=\"rejected\" AND DATE(created_at)=date(\"now\") LIMIT 10').fetchall()]"`

## Signal Generation Rate

6b. **Signal volume vs yesterday** — catches silent model failures (e.g., KMA null temps blocked 38 cities for 5 days in Apr 2026):
    ```python
    python -c "
    from db_router import get_conn
    conn = get_conn('trading')
    today = conn.execute('SELECT COUNT(*), COUNT(DISTINCT city) FROM v2_signals WHERE DATE(ts) = date(\"now\")').fetchone()
    yesterday = conn.execute('SELECT COUNT(*), COUNT(DISTINCT city) FROM v2_signals WHERE DATE(ts) = date(\"now\", \"-1 day\")').fetchone()
    ratio = today[0] / max(yesterday[0], 1)
    print(f'Today: {today[0]} signals, {today[1]} cities')
    print(f'Yesterday: {yesterday[0]} signals, {yesterday[1]} cities')
    print(f'Ratio: {ratio:.0%}')
    if today[1] < 30:
        print(f'WARNING: only {today[1]} cities generating signals (expect 40+)')
    if ratio < 0.7 and yesterday[0] > 100:
        print(f'WARNING: signal volume dropped to {ratio:.0%} of yesterday')
    "
    ```
    - Expect 40+ cities and 1,500+ signals per cycle (every 15 min).
    - If <30 cities or <70% of yesterday: a model input went stale/null (check NWP freshness).
    - Root cause Apr 8-13: `kma_seamless` returned NULL high_f → added to `_OPTIONAL_MODELS`.

6c. **Prediction failure rate** — catches model input issues before they go silent:
    ```python
    python -c "
    import subprocess, re
    out = subprocess.run(['grep', '-c', 'Prediction failed', 'logs/v2_error.log'], capture_output=True, text=True)
    total_fails = int(out.stdout.strip()) if out.returncode == 0 else 0
    # Last hour only
    from datetime import datetime, timezone, timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime('%Y-%m-%d %H:')
    out2 = subprocess.run(['grep', f'{cutoff}', 'logs/v2_error.log'], capture_output=True, text=True)
    recent_fails = out2.stdout.count('Prediction failed')
    print(f'Prediction failures: {total_fails} total, {recent_fails} in last hour')
    if recent_fails > 20:
        # Which cities?
        cities = re.findall(r'Prediction failed \(ols\): (\S+)', out2.stdout)
        from collections import Counter
        top = Counter(cities).most_common(5)
        print(f'WARNING: {recent_fails} prediction failures in last hour')
        for city, ct in top:
            print(f'  {city}: {ct} failures')
    else:
        print('OK')
    "
    ```
    - 0 failures = healthy. <5/hour = acceptable (stale forecast edge cases).
    - \>20/hour = model input issue. Check `Missing forecasts for:` in logs to find the bad model.
    - Fix: add failing model to `_OPTIONAL_MODELS` in `models/bayesian_temp.py:1433`.

6d. **Zombie process check** — catches duplicate V2 processes (launchctl stop doesn't always kill old PID):
    ```
    ps aux | grep "v2.main" | grep -v grep | awk '{print $2, $9, $10}'
    ```
    - Should show exactly ONE Python process + ONE caffeinate. If >1 Python process: kill the older PID.
    - Symptom: old process runs stale code, new process has fixes but old generates bad signals alongside.

## Models + Training

7. **XGB daily warm-start**: Check if today's warm-start ran (should trigger ~08:15 UTC Mon-Sat):
   `python -c "from db_router import get_conn; conn=get_conn('trading'); [print(f'{r[0]}: version={r[1]}, N={r[2]}, updated={r[3]}') for r in conn.execute('SELECT id, model_version, n_samples, last_updated FROM xgb_calibration_state')]"`
   - US + INTL models should show today's date if warm-start ran
   - If stale (yesterday or older on a weekday): check `grep "warm-start" logs/v2_error.log | tail -5`
   - Manual trigger: `python -c "from v2.model_trainer import _fit_xgb_warm_start; print(_fit_xgb_warm_start())"`
8. **Feature mismatch**: `grep -c "Feature shape mismatch" logs/v2_error.log` — should be 0.
9. **OLS training**: `grep "Training cycle complete" logs/v2_error.log | tail -3` — should show 35/35 cities every 6h.
10. **Isotonic bucket calibration** (replaced conformal OLS):
    ```
    python -c "
    from db_router import get_conn
    conn = get_conn('trading')
    for r in conn.execute('SELECT signal_source, COUNT(*) as n FROM bucket_calibration_state GROUP BY signal_source').fetchall():
        print(f'  {r[0]}: {r[1]} calibrations')
    print()
    # Verify PK includes signal_source (bug fix 2026-04-06)
    schema = conn.execute(\"SELECT sql FROM sqlite_master WHERE type='table' AND name='bucket_calibration_state'\").fetchone()[0]
    has_3col_pk = 'signal_source' in schema.split('PRIMARY KEY')[1] if 'PRIMARY KEY' in schema else False
    print(f'  PK includes signal_source: {has_3col_pk}')
    "
    ```
    - Expected: OLS ≥70 calibrations, XGB ≥50 calibrations
    - PK must be `(city, lead_hours, signal_source)` — if only `(city, lead_hours)`, XGB saves overwrite OLS
    - If OLS < 70: trainer may not be running `calibrate_from_db(None, "ols")` for all cities
    - Verify loaded on startup: `grep "Loaded bucket calibrations" logs/v2_error.log | tail -1` — should show OLS=73, XGB=53
    - CQR conformal (legacy, XGB only): `grep "CQR calibration" logs/v2_error.log | tail -3`

## Position Management + ExitMonitor

11. **Trailing TP status**:
    `python -c "from db_router import get_conn; conn=get_conn('trading'); print('Trailing:', conn.execute('SELECT COUNT(*) FROM v2_positions WHERE tp_activated=1 AND status=\"open\"').fetchone()[0]); print('Armed:', conn.execute('SELECT COUNT(*) FROM v2_positions WHERE tp_activation IS NOT NULL AND tp_activated=0 AND status=\"open\"').fetchone()[0]); print('Hold:', conn.execute('SELECT COUNT(*) FROM v2_positions WHERE exit_strategy=\"hold\" AND status=\"open\"').fetchone()[0])"`
11b. **Ledger-backed YES TP audit**:
    `python -m scripts.audit_yes_tp_sells --mode live`
    - Suspicious output should usually be empty.
    - This reads `v2_tp_events` and flags live YES `tp_trailing` sells below activation unless there is recorded prior-peak / pullback support.
    - `scripts.story23_daily_validation` now includes this audit in its PASS/WARN result, so use the script directly for drill-down.
11c. **Recent TP event chain**:
    `python -c "from db_router import get_conn; conn=get_conn('trading'); [print(r) for r in conn.execute('SELECT ts, event_type, trigger_source, city, bucket, current_price, activation_price, peak_price, order_id FROM v2_tp_events ORDER BY id DESC LIMIT 10').fetchall()]"`
    - Healthy live chain for an executed YES TP should look like `activation -> peak` (zero or more) `-> exit_order`.
12. **ExitMonitor**: `grep "ExitMonitor" logs/v2_error.log | tail -5` — should show stats every 5 min (checks, activations, exits, queue depth).
13. **Position resolver**: `grep "Position resolver\|price resolved\|TRAILING TP" logs/v2_error.log | tail -10`

## Collectors + API

14. **Forecast cycle time**: `grep "forecast.*cycle complete" logs/v2_error.log | tail -3` — should be 50-80s with API key and the configured city count. If >200s, API key may not be loading.

## Credentials Health (added 2026-04-26)

Run:
```
python -c "from config.credentials import print_credentials_report; print_credentials_report('always')"
```
Expected: every required credential shows `PRESENT=YES`. If any shows `NO`, a silent failure is waiting.

To check all scopes:
```
python -c "from config.credentials import print_credentials_report; print_credentials_report('scheduler')"
python -c "from config.credentials import print_credentials_report; print_credentials_report('v2_runtime')"
python -c "from config.credentials import print_credentials_report; print_credentials_report('live')"
```

To get a structured dict for scripting:
```
python -c "from config.credentials import validate_required_credentials; import json; print(json.dumps(validate_required_credentials('v2_runtime'), indent=2))"
```

Credentials registered:
- `OPEN_METEO_API_KEY` — scope=always — forecast/ensemble/archive collectors
- `WU_API_KEY` — scope=scheduler — WU daily resolution (08:00 UTC cron)
- `POLY_BUILDER_API_KEY` — scope=live — Relayer redemptions
- `POLY_BUILDER_SECRET` — scope=live — Relayer redemptions
- `POLY_BUILDER_PASSPHRASE` — scope=live — Relayer redemptions
- `POLY_PRIVATE_KEY` — scope=live — CLOB order signing

How to fix WU_API_KEY incident (root cause of 2026-04-26 outage):
```
security add-generic-password -s weatherunderground -a apikey -w '<your_wu_key>'
```
Then restart scheduler: `launchctl stop com.polymarket.weather` (KeepAlive restarts it).

15b. **API key active (legacy check)**: `python -c "from config import OPEN_METEO_API_KEY, OPEN_METEO_BASE; print(f'Key loaded: {bool(OPEN_METEO_API_KEY)}'); print(f'URL: {OPEN_METEO_BASE}')"` — should show `customer-api.open-meteo.com`.
16. **429 errors**: `grep -c "HTTP 429" logs/v2_error.log` — should be 0 with Professional API key.
17. **All collectors**: `grep "cycle complete" logs/v2_error.log | tail -5` — forecast, station, ensemble, and market should all show recent completions against the configured city count.

## Station Obs + METAR

18. **METAR batch health**: `grep "METAR batch" logs/v2_error.log | tail -3` — should NOT show errors. If "METAR batch fetch failed", check traceback.
19. **METAR data freshness**: Check configured cities with METAR coverage have recent observations:
    ```python
    python -c "
    from db_router import get_conn
    conn = get_conn('weather')
    from config import CITIES
    stale = []
    for city, cfg in CITIES.items():
        station = cfg.get('primary_station','')
        r = conn.execute('SELECT MAX(obs_time) FROM station_obs_hourly WHERE station=? AND source=\"metar\"', (station,)).fetchone()
        if not r[0]:
            stale.append(f'{city} ({station}): NO METAR')
        else:
            from datetime import datetime, timezone
            latest = datetime.fromisoformat(r[0].replace(' ','+00:00').replace('Z','+00:00') if 'T' not in r[0] else r[0])
            age_h = (datetime.now(timezone.utc) - latest.replace(tzinfo=timezone.utc)).total_seconds() / 3600
            if age_h > 2:
                stale.append(f'{city} ({station}): {age_h:.1f}h old')
    if stale:
        print(f'Stale METAR ({len(stale)} cities):')
        for s in stale: print(f'  {s}')
    else:
        print('METAR: all configured METAR cities fresh (<2h)')
    "
    ```
20. **Obs data sources per city**: Verify all sources flowing:
    ```python
    python -c "
    from db_router import get_conn
    conn = get_conn('weather')
    sources = conn.execute('SELECT source, COUNT(*) FROM station_obs_hourly WHERE obs_time > datetime(\"now\", \"-2 hours\") GROUP BY source').fetchall()
    for s, c in sources: print(f'  {s}: {c} obs')
    "
    ```
    Expected: `metar` for configured airport-backed cities, `iem` (US), `nws` (US), `current` (INTL), `open_meteo` (INTL).
21. **Running max freshness**: `redis-cli HGETALL pm:obs:Istanbul` and `redis-cli HGETALL "pm:obs:Mexico City"` — `latest_time` should be within 60 min. `max_so_far` should be reasonable temp for the city.

## V1 Scheduler (minimal — collectors disabled)

22. **V1 status**: `launchctl list com.polymarket.weather` — should be running. R1 slim mode: 4 data jobs only (WU 08:00, cross-check 09:00, portfolio_sim 09:30, NWS 10:00 UTC). All trading disabled.
23. **WU daily**: `grep "collect_wu_daily" logs/scheduler_error.log | tail -3` — runs at 08:00 UTC.
23b. **NWS daily**: `grep "NWS daily\|nws" logs/scheduler_error.log | tail -3` — runs at 10:00 UTC. 20 Kalshi US stations.

## Kalshi / NWS Data Collection

24. **NWS collector status**: `python -c "from db_router import get_conn; conn=get_conn('weather'); r=conn.execute('SELECT COUNT(DISTINCT icao), COUNT(*), MAX(date) FROM nws_daily').fetchone(); print(f'Stations: {r[0]}/20, Rows: {r[1]}, Latest: {r[2]}')"`
   - Should show 20/20 stations with data within 7 days of today (NCEI has 5-7 day lag)
   - If 0 stations: run `python -m collectors.nws_collector --days 90`
25. **NWS scheduler job**: `grep "nws_daily\|NWS daily" logs/scheduler_error.log | tail -3` — runs at 10:00 UTC daily
26. **Moscow (UUWW)**: KILLED — not in NCEI. Needs aviationweather.gov scraper (deferred).
   - Shadow signals still collecting for potential reinstatement
27. **Divergence alert**: If building Kalshi models, verify WU vs NWS divergence hasn't changed:
   ```
   python -c "
   from db_router import get_conn
   conn = get_conn('weather')
   for r in conn.execute('''
       SELECT n.icao, ROUND(AVG(ABS(w.max_temp - n.max_temp)),2) as mae
       FROM nws_daily n JOIN wu_daily w ON n.date=w.date
       AND ((n.icao='KNYC' AND w.city='NYC') OR (n.icao='KMIA' AND w.city='Miami')
       OR (n.icao='KMDW' AND w.city='Chicago') OR (n.icao='KDFW' AND w.city='Dallas'))
       GROUP BY n.icao
   ''').fetchall(): print(f'  {r[0]}: MAE={r[1]}F')
   "
   ```
   - NYC/Chicago should be ~1.3°F, Miami ~0.8°F, Dallas ~0.8°F

## Quick Dashboard Check

20. `curl -s http://localhost:8070/api/summary | python3 -m json.tool` — full KPI snapshot.

## Diagnostic Ladder (when something is wrong)

1. V2 down → `launchctl stop com.polymarket.v2` (KeepAlive restarts)
2. Heartbeat stale → check if training (takes 60-90s), wait, or restart
3. No signals → check forecast freshness, Redis hydration
4. API key not working → verify Keychain: `security find-generic-password -s openmeteo -a apikey -w`
5. ExitMonitor dead → check task list in `grep "V2 running" logs/v2_error.log | tail -1` — should show 14 tasks including exit_monitor + hrrr_watcher
6. XGB warm-start not firing → check `_has_new_wu_data()`, check it's past 08:00 UTC, check it's not Sunday
