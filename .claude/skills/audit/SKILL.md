---
name: audit
description: Run code audit and static analysis for bugs, unit mismatches, formula errors, and V2 execution layer integrity
user-invocable: true
---

Perform a comprehensive code audit of the polymarket weather trading system (V1 + V2).

## Automated Checks

1. Run `python -m scripts.agents.code_audit --verbose` for automated static analysis
2. Run `python -m scripts.agents.integration_test --verbose` for data flow integrity
3. Run `python -m pytest tests/ -q --no-cov --ignore=tests/test_pipeline.py --ignore=tests/test_snapshot_nyc.py --ignore=tests/test_trading.py --ignore=tests/test_v2.py --ignore=tests/test_xgboost.py` for V2-specific tests (67 tests: OMS, risk gate, execution, position manager, bankroll)

## V2 Execution Layer Audit

4. Read and audit each V2 file for bugs, logic errors, race conditions, missing error handling:
   - `v2/signal_engine.py` — Strategy G routing, OMS dispatch, budget tracking, avoid-hours, h2p gate, bid/ask passthrough
   - `v2/oms.py` — state machine, dedup, opposing positions, trade_enabled, size cap, risk gate, dry/live mode
   - `v2/risk_gate.py` — 5 checks (daily loss 20%, max positions 150, bid/ask spread, stale data, ensemble sizing)
   - `v2/position_manager.py` — exit strategy assignment, TP shadow mode (`TP_EXECUTE_SELLS`), position resolver (`_check_bucket_match`)
   - `v2/bankroll.py` — effective_bankroll, compounding toggle, 10% floor
   - `v2/execution.py` — 4 algos (AggressiveTaker, LimitWithEscalation, PassiveLimit, IcebergOrder), select_algo
   - `v2/exchange.py` — CLOB adapter, round_to_tick
   - `v2/model_server.py` — XGB loading, predict_xgb (shallow copy for thread safety), primary_model routing
   - `v2/main.py` — task wiring, lifecycle loop, sync bridge, task_factories
   - `dashboard_v2_api.py` — all endpoints, legacy filtering, latency KPI

5. Cross-file interface checks:
   - Signal engine dispatch dict matches OMS `on_signal()` expected keys
   - OMS passes correct fields to risk gate, execution algo, position manager
   - Budget tracking: `_load_deployed_capital` uses correct trade mode
   - Token IDs: Redis lookup (`pm:tokens:{city}:{date}`) matches signal engine expectations
   - Bid/ask: reads `best_bid`/`best_ask` (not `bid`/`ask`) from `pm:prices:{token_id}`

## V1 Code Audit

6. Audit V1 code: scheduler, collectors, models, trading
   - Focus on interactions between V1 and V2 (shared DB, shared config)
   - Check for V1 code that assumes $10K bankroll (now $5K)
   - Check for V1 budget violations that leak into V2 metrics

## Report

7. Produce findings table with: severity (CRITICAL/WARN/NOTE), file, line, issue, fix
8. Fix CRITICAL issues immediately
9. For WARN/NOTE: document and defer if not blocking
10. Check if V2 process needs restart: `launchctl stop com.polymarket.v2`
11. Check if V1 scheduler needs restart: `launchctl stop com.polymarket.weather`
12. Update CHANGELOG.md and documentation for bugs found and fixed

## Key Audit Patterns (from past bugs)

- **Silent returns**: signal engine had 18 bare `return` statements with no logging → now has per-cycle metrics
- **Timestamp mismatches**: order_log.ts is ET, market_snapshots.fetch_ts is UTC → normalize before comparing
- **Budget reset on restart**: in-memory counters reset to 0 → now DB-backed via `_load_deployed_capital`
- **Bucket parsing**: short labels ("60-61") don't work with `parse_bucket_boundaries` → use `_check_bucket_match`
- **Redis field names**: CLOB websocket writes `best_bid`/`best_ask`, not `bid`/`ask`
- **XGB city race**: shared `_xgb.city` mutated across concurrent predictions → shallow copy per call
