---
name: validate
description: V1 + V2 schema validation, data flow checks, execution layer testing, and collector parity
user-invocable: true
---

Run validation for the polymarket trading pipeline (V1 + V2).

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
6. V2 schema validation:
   - Verify tables exist: `v2_orders` (23 cols), `v2_fills` (6 cols), `v2_positions` (21 cols), `v2_signals` (19 cols)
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
   - Check resolver: `grep "Position resolver" logs/v2_error.log | tail -5`
   - Check compounding: `python -c "from v2.bankroll import effective_bankroll; print(effective_bankroll())"`

## V2 Dashboard Validation

10. Verify dashboard data matches DB:
    - `curl -s http://localhost:8070/api/summary` — check bankroll, P&L, position count
    - `curl -s http://localhost:8070/api/trades` — verify no legacy positions shown
    - `curl -s http://localhost:8070/api/risk` — verify daily loss cap and position count

## Isotonic Calibration Validation

10b. **Calibration table integrity**:
    - PK must be `(city, lead_hours, signal_source)`:
      `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); schema=conn.execute(\"SELECT sql FROM sqlite_master WHERE type='table' AND name='bucket_calibration_state'\").fetchone()[0]; print(schema); assert 'signal_source' in schema.split('PRIMARY KEY')[1], 'BUG: PK missing signal_source — XGB overwrites OLS'"`
    - OLS and XGB counts: should be OLS ≥70, XGB ≥50:
      `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); [print(f'{r[0]}: {r[1]}') for r in conn.execute('SELECT signal_source, COUNT(*) FROM bucket_calibration_state GROUP BY signal_source').fetchall()]"`
    - All US cities should have OLS calibration (bug fixed 2026-04-06):
      `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); us=['NYC','Chicago','Dallas','Miami','Atlanta','Seattle']; missing=[c for c in us if not conn.execute('SELECT 1 FROM bucket_calibration_state WHERE city=? AND signal_source=\"ols\"',[c]).fetchone()]; print(f'Missing US OLS: {missing}' if missing else 'All US cities calibrated')"`
    - V2 loaded calibrations match DB: `grep 'Loaded bucket calibrations' logs/v2_error.log | tail -1`

10c. **Backtest results integrity**:
    - OLS results in `backtest_results`: `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); r=conn.execute('SELECT COUNT(*), COUNT(DISTINCT city) FROM backtest_results').fetchone(); print(f'OLS: {r[0]} results, {r[1]} cities')"`
    - XGB results in `xgb_backtest_results` (separate table to protect OLS data):
      `python -c "import sqlite3; conn=sqlite3.connect('data/weather_trading.db'); r=conn.execute('SELECT COUNT(*), COUNT(DISTINCT city) FROM xgb_backtest_results').fetchone(); print(f'XGB: {r[0]} results, {r[1]} cities')" 2>/dev/null || echo 'XGB backtest not yet run'`
    - NEVER use `save_results()` for XGB — it deletes by city and would wipe OLS data

## Summary

11. Report: what passed, what failed, what was fixed, and any remaining items
    - V1 integration tests: X/Y passed
    - V2 collectors: PASS/FAIL
    - V2 execution: orders, positions, orphans, budget
    - V2 dashboard: data accuracy
    - Any cross-system issues (V1 vs V2 discrepancies)

## Key V2 Tables
- `v2_signals` — signal log (19 cols: local_hour, hours_to_peak, local_lead, signal_source)
- `v2_orders` — order lifecycle (23 cols: latency_ms, clob_token_id, condition_id)
- `v2_fills` — fill events (6 cols)
- `v2_positions` — positions with exit strategy (21 cols: tp_activation, trail_peak, tp_activated)
