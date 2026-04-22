# Post-Reset Runbook

Purpose: standardize what gets checked after any machine reboot, macOS update, manual launchd restart, crash-loop recovery, or unexpected service reset.

This runbook complements the existing skills and scripts:
- `/health`
- `/validate`
- `/edge-analysis`

The new restart-specific wrapper is:
- `uv run python -m scripts.post_restart_gate`

The one-command recovery wrapper is:
- `uv run python -m scripts.post_restart_recover`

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

This runs the standard post-reset sequence in order and returns the worst status across the sub-checks. While Story 23 temporary validation still exists, the wrapper includes it automatically.

## What `post_restart_gate` Checks

1. Duplicate or missing `v2.main` processes.
2. `scripts.reconcile_live --fills` share-count consistency against CLOB fills.
3. `scripts.story23_daily_validation` so model-bias and panel-gap regressions are re-checked after reset.
4. Dashboard smoke for `/api/summary`, `/api/risk`, and `/api/ops-metrics`.
5. Latest `ops_metrics` snapshot for wallet drift, deployed/committed capital, and stale telemetry.
6. Signal volume versus yesterday so silent model-input failures are detected.
7. Prediction failure rate in the last hour from `logs/v2_error.log`.
8. Live TP SELL chain state: TP-eligible live INTL YES activations (`yes_lotto`, `yes_edge_5_plus`) versus recent SELL orders/fills, plus the ledger-backed YES TP audit status from `v2_tp_events`.
9. Split-DB hygiene by checking whether the legacy monolith DB is still open.
10. Live-city Redis obs freshness via `pm:obs:{city}` keys.

## First-Cycle Follow-Up

Repeat the high-value checks after the next collector/autoexec cycle, roughly 30-60 minutes later:

```bash
uv run python -m scripts.post_restart_gate
uv run python -m scripts.story23_daily_validation
```

Look for:
- signal volume normalizing toward yesterday
- collectors writing fresh data again
- panel-gap warnings not increasing
- live TP state not stuck in TP-eligible `tp_activated=1` with no SELL path activity
- suspicious YES TP audit rows staying empty in the Story 23 markdown artifact

## Daily Recovery Checks

For the first 1-3 days after a disruptive reset, keep these recurring:

```bash
uv run python -m scripts.story23_daily_validation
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