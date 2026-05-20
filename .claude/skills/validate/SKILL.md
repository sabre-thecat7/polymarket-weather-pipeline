---
name: validate
description: V1 + V2 schema validation, data flow checks, execution layer testing, and collector parity
user-invocable: true
---

Run validation for the polymarket trading pipeline (V1 + V2).

Canonical operator reference: `docs/OPS_COMMANDS.md`. Prefer the commands there when
this skill conflicts with older inline notes.

## DB Split Validation

0. **Verify split DBs exist and are populated**:
   ```
   python -c "
   from db_router import get_conn, is_split, DB_PATHS, TIER_TABLES
   print(f'Split active: {is_split()}')
   for tier, path in DB_PATHS.items():
       conn = get_conn(tier)
       tables = [r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()]
       expected = TIER_TABLES[tier]
       present = [t for t in expected if t in tables]
       missing = [t for t in expected if t not in tables]
       total_rows = sum(conn.execute(f'SELECT COUNT(*) FROM [{t]}').fetchone()[0] for t in present)
       print(f'  {tier} ({path}): {len(present)}/{len(expected)} tables, {total_rows:,} rows')
       if missing: print(f'    MISSING: {missing}')
   "
   ```
   - All 3 tiers should have their expected tables (see `db_router.TIER_TABLES`).
   - Row counts should be non-zero for active tables.

0b. **Cross-tier ATTACH verification** (JOINs across split DBs):
    ```
    python -c "
    from db_router import get_conn
    conn = get_conn('trading')
    # This query joins trading (v2_signals) with market (market_snapshots) via ATTACH
    r = conn.execute('SELECT COUNT(*) FROM v2_signals s LIMIT 1').fetchone()
    print(f'v2_signals accessible from trading conn: {r[0]} rows')
    r = conn.execute('SELECT COUNT(*) FROM market_snapshots LIMIT 1').fetchone()
    print(f'market_snapshots accessible via ATTACH: {r[0]} rows')
    r = conn.execute('SELECT COUNT(*) FROM nwp_forecasts LIMIT 1').fetchone()
    print(f'nwp_forecasts accessible via ATTACH: {r[0]} rows')
    print('Cross-tier ATTACH: OK')
    "
    ```

0c. **No writes to monolithic DB**: `lsof data/weather_trading.db` — should show no write-mode handles.

## V1 Pipeline Validation

1. Run `python -m scripts.agents.integration_test --verbose` for the full test suite
2. Investigate any failures:
   - Schema failures: check if migration script needs to run
   - Model failures: check calibration_state table and verify model can load state
   - Signal failures: run `python -m trading.executor <tomorrow_date>` to test signal generation
3. Verify data pipeline end-to-end:
   - Pick one US city (NYC) and one international city (London)
   - Trace data flow: forecast collection → model prediction → signal generation
   - Verify units are correct at each stage (°F for NYC, °C for London)

## V2 Collector Validation

4. Run `python -m scripts.validate_v2_collectors --hours 48` to verify:
   - All 4 async collectors producing (forecast, station, ensemble, market)
   - Redis state matches SQLite latest values
   - Fingerprint dedup working (skip rate > 0)

## V2 Execution Layer Validation

5. Run `python -m scripts.validate_v2_execution --hours 24` to check:
   - V2 vs V1 order comparison per city-date (V2 has XGB signals V1 doesn't — expected)
   - Signal → order latency (should be <1s in dry mode)
   - Orphan check: orders without positions, positions without orders
   - Position lifecycle status (open/closed counts by exit strategy)

### D0 XGB Live Validation

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
```

Check:
- `non_exact_d0_count` is 0 for live D0 XGB.
- `accepted_policy_violation_count` is 0.
- Fresh `below_min_shares` is 0 after the 5-share-floor fix.
- Cancelled D0 XGB rows have `terminal_reason` or `reject_reason`.
- Source confidence is downgraded when `observed_max_source` is `open_meteo_proxy` or stale.

6. V2 schema validation (all V2 tables live in trading.db):
   - Verify tables exist: `v2_orders` (23 cols), `v2_fills` (6 cols), `v2_positions` (21 cols), `v2_signals` (19 cols), `v2_tp_events`
   - Check for orphan orders: `SELECT id FROM v2_orders WHERE status='filled' AND id NOT IN (SELECT order_id FROM v2_positions WHERE order_id IS NOT NULL)`
   - Check for legacy contamination: `SELECT COUNT(*) FROM v2_positions WHERE status='legacy'` — should not appear in dashboard
7. V2 data flow tracing:
   - Pick a recent signal from v2_signals
   - Verify matching order in v2_orders (signal_id FK)
   - Verify matching fill in v2_fills (order_id FK)
   - Verify matching position in v2_positions (order_id FK)
   - Check: position has correct exit_strategy assigned based on segment rules
8. V2 risk gate verification:
   - Check deployed capital: `SELECT SUM(size_usd) FROM v2_orders WHERE status='filled' AND mode='dry'`
   - Should be ≤ 80% of bankroll ($4,000 at $5K)
   - Check risk gate logs: `grep "RISK GATE" logs/v2_error.log | tail -10`
9. V2 position lifecycle:
   - Check trailing TP activations: `SELECT COUNT(*) FROM v2_positions WHERE tp_activated=1`
   - Run ledger-backed live YES TP audit: `python -m scripts.audit_yes_tp_sells --mode live`
   - If Story 23 validation is still active, run `python -m scripts.story23_daily_validation --json` and inspect `summary.tp_yes_audit_status_counts`
   - Check resolver: `grep "Position resolver" logs/v2_error.log | tail -5`
   - Check compounding: `python -c "from v2.bankroll import effective_bankroll; print(effective_bankroll())"`

## V2 Dashboard Validation

10. Verify dashboard data matches DB:
    - `curl -s http://localhost:8070/api/summary` — check bankroll, P&L, position count
    - `curl -s http://localhost:8070/api/trades` — verify no legacy positions shown
    - `curl -s http://localhost:8070/api/risk` — verify daily loss cap and position count

## Isotonic Calibration Validation

10b. **Calibration table integrity** (lives in trading.db):
    - PK must be `(city, lead_hours, signal_source)`:
      `python -c "from db_router import get_conn; conn=get_conn('trading'); schema=conn.execute(\"SELECT sql FROM sqlite_master WHERE type='table' AND name='bucket_calibration_state'\").fetchone()[0]; print(schema); assert 'signal_source' in schema.split('PRIMARY KEY')[1], 'BUG: PK missing signal_source — XGB overwrites OLS'"`
    - OLS and XGB counts: should be OLS >=70, XGB >=50:
      `python -c "from db_router import get_conn; conn=get_conn('trading'); [print(f'{r[0]}: {r[1]}') for r in conn.execute('SELECT signal_source, COUNT(*) FROM bucket_calibration_state GROUP BY signal_source').fetchall()]"`
    - All US cities should have OLS calibration (bug fixed 2026-04-06):
      `python -c "from db_router import get_conn; conn=get_conn('trading'); us=['NYC','Chicago','Dallas','Miami','Atlanta','Seattle']; missing=[c for c in us if not conn.execute('SELECT 1 FROM bucket_calibration_state WHERE city=? AND signal_source=\"ols\"',[c]).fetchone()]; print(f'Missing US OLS: {missing}' if missing else 'All US cities calibrated')"`
    - V2 loaded calibrations match DB: `grep 'Loaded bucket calibrations' logs/v2_error.log | tail -1`

10c. **Backtest results integrity** (lives in trading.db):
    - OLS results in `backtest_results`: `python -c "from db_router import get_conn; conn=get_conn('trading'); r=conn.execute('SELECT COUNT(*), COUNT(DISTINCT city) FROM backtest_results').fetchone(); print(f'OLS: {r[0]} results, {r[1]} cities')"`
    - XGB results in `xgb_backtest_results` (separate table to protect OLS data):
      `python -c "from db_router import get_conn; conn=get_conn('trading'); r=conn.execute('SELECT COUNT(*), COUNT(DISTINCT city) FROM xgb_backtest_results').fetchone(); print(f'XGB: {r[0]} results, {r[1]} cities')" 2>/dev/null || echo 'XGB backtest not yet run'`
    - NEVER use `save_results()` for XGB — it deletes by city and would wipe OLS data

## Summary

11. Report: what passed, what failed, what was fixed, and any remaining items
    - V1 integration tests: X/Y passed
    - V2 collectors: PASS/FAIL
    - V2 execution: orders, positions, orphans, budget
    - V2 dashboard: data accuracy
    - Any cross-system issues (V1 vs V2 discrepancies)

## Key V2 Tables (tier assignments per db_router.TIER_TABLES)
- **trading.db**: `v2_signals`, `v2_orders`, `v2_fills`, `v2_positions`, `v2_tp_events`, `order_log`, `positions`, `calibration_state`, `bucket_calibration_state`, `backtest_results`, `xgb_backtest_results`, `spread_log`, `live_equity_log`, `redemption_log`
- **weather.db**: `nwp_forecasts`, `station_daily`, `station_obs_hourly`, `wu_daily`, `nws_daily`, `ensemble_forecasts`, `model_calibration`
- **market_ts.db**: `market_snapshots`, `bbo_history`, `raw_responses`, `collector_log`
- Cross-tier JOINs work via `get_conn()` automatic ATTACH (no schema prefix needed).
