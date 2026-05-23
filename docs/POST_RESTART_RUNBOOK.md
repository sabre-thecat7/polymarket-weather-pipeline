# Post-Reset Runbook

Purpose: standardize what gets checked after any machine reboot, macOS update, manual launchd restart, crash-loop recovery, or unexpected service reset.

V2 remains governed by this manual/semiautomated runbook. V3 upgrades this into a formal recovery gate that blocks new live orders until machine, service, DB, Valkey, CLOB, weather/model, and risk checks pass. See `docs/V3_RESILIENCE_RUNBOOK.md`.

This runbook complements the existing skills and scripts:
- `/health`
- `/validate`
- `/edge-analysis`

The new restart-specific wrapper is:
- `uv run python -m scripts.post_restart_gate`

The one-command recovery wrapper is:
- `uv run python -m scripts.post_restart_recover`

Apr 28 CLOB V2 note: live placement is fail-closed by default through `V2_LIVE_ORDER_PLACEMENT_ENABLED=false`. Keep it false after any restart unless the CLOB V2 SDK smoke, pUSD collateral sanity, market metadata/tick check, CLOB reconcile, and tiny-live scope review have all passed.

The goal is simple: make every reset follow the same gate, so we do not rely on memory or ad hoc shell history.

## When To Use This

Run this after:
- macOS reboot or system update
- manual restart of `com.polymarket.v2` or dashboard services
- Redis restart or DB maintenance restart
- crash-loop recovery
- any event where the running process may differ from the intended on-disk code/config

## Immediate Gate

Run these in order once services are supposed to be back up:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.validate_v2_collectors --hours 48 --check
uv run python -m scripts.post_restart_gate
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2
uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20
```

For CLOB V2 cutover restarts, also run the focused adapter smoke before considering live orders:

```bash
uv run python -m pytest --no-cov tests/test_exchange_safety.py tests/test_exchange_v2_adapter.py tests/test_clob_client_v2.py -q
```

Interpretation:
- `health_check --post-restart` is the liveness gate.
- `validate_v2_execution` and `validate_v2_collectors` confirm basic execution and collector parity.
- In `validate_v2_execution`, read the `LIVE-SCOPE FUNNEL` section before changing live routing:
	- `Pre-OMS blocked live events` dominating means model/filter governance is the constraint.
	- `Silent no-order skips` dominating means OMS still has unattributed drop paths and needs telemetry before policy changes.
	- `OMS rejected orders` dominating means inspect the printed `Top OMS reject reasons` and fix the highest-count reject path first.
	- `Cancelled orders` dominating means routing/posting strategy is the likely leak, not signal quality.
- `post_restart_gate` runs the restart-specific checks that are easy to miss.

Optional one-command helper:

```bash
uv run python -m scripts.post_restart_recover
```

This runs the standard post-reset sequence in order and returns the worst status across the sub-checks. Story 23 validation is signed off and is not part of the default green gate. Run `scripts.story23_daily_validation` only as an ad hoc model-bias diagnostic.

## What `post_restart_gate` Checks

1. Duplicate or missing `v2.main` processes.
2. `scripts.reconcile_live --fills` share-count consistency against CLOB fills.
3. Live bankroll/order-state health via `scripts.report_live_bankroll_state --hours 24 --json`.
4. Dashboard smoke for `/api/summary`, `/api/risk`, and `/api/ops-metrics`.
5. Signal volume versus yesterday so silent model-input failures are detected.
6. Prediction failure rate in the last hour from `logs/v2_error.log`.
7. Live TP SELL chain state: TP-eligible live INTL YES activations (`yes_lotto`, `yes_edge_5_plus`) versus recent SELL orders/fills, plus the ledger-backed YES TP audit status from `v2_tp_events`.
8. Split-DB hygiene by checking whether the legacy monolith DB is still open.
9. Live-city Redis obs freshness via `pm:obs:{city}` keys.

## First-Cycle Follow-Up

Repeat the high-value checks after the next collector/autoexec cycle, roughly 30-60 minutes later:

```bash
uv run python -m scripts.post_restart_gate
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
```

Look for:
- signal volume normalizing toward yesterday
- collectors writing fresh data again
- panel-gap warnings not increasing if Story 23 is run as an ad hoc diagnostic
- live TP SELL orders, when present, mapping cleanly to fills or explicit terminal state
- suspicious YES TP audit rows staying empty if `scripts.story23_daily_validation` is run ad hoc

## Daily Recovery Checks

For the first 1-3 days after a disruptive reset, keep these recurring:

```bash
uv run python -m scripts.edge_analysis
python -m scripts.reconcile_live --fills
```

What matters during the recovery window:
- model accuracy versus `wu_daily`
- live and dry PF trend after the reset
- panel-gap hard blocks and shadow warnings
- any wallet drift or reconcile mismatch
- first real live TP SELL lifecycle once an eligible INTL YES TP sleeve actually activates
- compact TP audit markdown artifacts under `reports/story23_tp_audit_YYYYMMDD.md`

## Weekly / Governance Checks

Resets should also feed into the normal governance cadence, not only the immediate gate:
- rerun `/edge-analysis`
- update the region x lead x side scorecard once P6a exists
- review running-max shadow data using unique shadow events, not raw `guard_checks`
- re-evaluate live-city quality for the Apr 22 governance package

## Known Caveats

1. `guard_shadow_counters.guard_checks` counts repeated evaluations, not unique opportunities. Do not compare it directly to replay fire counts.
2. `scripts.reconcile_live --fills` is a check. Use `--fix-fills` only after reviewing discrepancies.
3. `scripts.reconcile_live --fix` remains the fallback for already-filled downtime gaps outside startup open-order recovery scope.
4. If `/api/bucket_probs` returns 500 while other dashboard endpoints look healthy, restart `com.polymarket.dashboard` and re-smoke the API.
5. A dashboard warning is not automatically a trading-engine failure, but it should still be investigated after reset.
6. TP SELL warnings should be interpreted only against TP-eligible live INTL YES segments (`yes_lotto`, `yes_edge_5_plus`). Open positions outside those sleeves, including US positions and non-eligible NO sleeves, can show `tp_activated=1` without implying a missing SELL.

## Escalation Guide

Treat these as immediate blockers:
- zero or multiple `v2.main` processes
- Story 23 validator returns `CRITICAL`
- reconcile finds unexpected live position / fill mismatches that are not understood
- no fresh signals or no fresh collectors after the first full cycle

Treat these as warnings requiring follow-up:
- dashboard smoke failures with healthy core services
- live TP SELL chain has a TP-eligible activation but no SELL order/fill follows
- ledger-backed YES TP audit reports suspicious or missing-config live sells
- moderate wallet drift
- stale Redis obs keys for some live cities right after startup

## Practical Reset Sequence

If you only want one sequence to remember, use this:

```bash
uv run python -m scripts.post_restart_recover
```

Equivalent expanded sequence:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.validate_v2_collectors --hours 48 --check
uv run python -m scripts.post_restart_gate
uv run python -m scripts.story23_daily_validation
```

Then re-run `scripts.post_restart_gate` after the next cycle if anything comes back `WARN`.

For daily profit-leak triage after a restart or code rollout, keep the same ordering:

```bash
uv run python -m scripts.validate_v2_execution --hours 24
```

Use the funnel output to choose the next investigation lane before touching live policy:
- Reject-heavy: inspect `reject_reason` counts in `v2_orders` and repair the top OMS gate.
- Silent-skip-heavy: instrument the remaining silent branch before changing routing.
- Cancel-heavy: analyze maker timeout/escalation behavior and book quality.

## Tiny-Live CLOB V2 Checklist

Use this only after the normal post-reset checks are green. Tiny-live caps are a proof tool, not the production posture.

1. Confirm `V2_LIVE_ORDER_PLACEMENT_ENABLED=false` in the current process and verify fresh `clob_v2_readiness_gate` rejects create no active live rows.
2. Run the CLOB V2 SDK smoke tests listed above.
3. Verify CLOB wallet balance reads pUSD collateral with 6 decimals and the SDK contract config reports pUSD `0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB`, Exchange V2 `0xE111180000d2663C0091e4f400237545B87B996B`, and Neg Risk Exchange V2 `0xe2222d279d744050d28e00520010520000310F59`.
4. Verify the target weather market returns CLOB V2 metadata and `mts=0.01` or explicitly document any different tick from `get_clob_market_info(condition_id)`.
5. Limit scope with `V2_TINY_LIVE_MAX_ORDERS=1` and a small `V2_TINY_LIVE_MAX_NOTIONAL_USD` cap. The cap uses `v2_orders.size_usd` for accounting. Avoid narrowing to a single `V2_LIVE_CITIES` value unless you also review allocation effects, because an env override gives equal weight across the override set.
6. Set `V2_LIVE_ORDER_PLACEMENT_ENABLED=true` only for the tiny run window, then restart `com.polymarket.v2` through launchd.
7. Watch the first order from signal to `created -> sent -> acked` and confirm `orderID`, `posted_price`, `posted_shares`, CLOB open orders, and DB rows agree.
8. Prove cancel or fill reconciliation from CLOB back into the DB before expanding scope.
9. Remove `V2_TINY_LIVE_MAX_ORDERS` and `V2_TINY_LIVE_MAX_NOTIONAL_USD` before normal live operation or any TP validation. The tiny caps also cover live SELL exits, so leaving them set can block TP.
10. Re-freeze with `V2_LIVE_ORDER_PLACEMENT_ENABLED=false` and restart if any SDK, pUSD, metadata, order hash, cancel, or reconcile behavior is unclear.

## Post-Cutover Live Monitoring

After BUY and SELL proof are complete, keep live operations running unless a critical gate fails. Avoid restarting while unfilled GTC orders are open unless the intended action is to let startup reconciliation inspect and possibly cancel stale open orders.

- D1 YES lotto paused-live audit: live BUYs are paused. After restart, confirm `order_reval_d1_yes_lotto` is running, use `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h` only on demand, and verify no unexpected live D1 YES BUYs or reposted working D1 YES orders.
- D0 XGB running max: after restart, confirm `python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2` exposes `db_clob_id_working_count`, `sent_without_clob_id_count`, `hash_only_working_count`, and ghost-blocked counts. Dry-run `python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20`; apply only as `--apply --limit 20` after review.

Daily for the first three days after CLOB V2 cutover:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.post_restart_gate --json
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.validate_v2_collectors --hours 48 --check
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_wallet_drift --json
uv run python -m scripts.story23_daily_validation --json
uv run python -m scripts.audit_yes_tp_sells --mode live
```

Treat these as critical escalation triggers:

- Process count is not exactly one `v2.main`.
- `reconcile_live --fills` reports any position/share mismatch.
- `committed_live_gap_usdc` reopens materially or off-book DB BUY orders appear.
- Prediction failures appear in the last hour.
- Signal volume collapses versus the matched prior window.
- Live SELL/TP rows stop mapping to CLOB fills and position updates.
