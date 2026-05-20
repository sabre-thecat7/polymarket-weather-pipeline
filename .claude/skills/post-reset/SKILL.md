---
name: post-reset
description: Restart-recovery checks for the Polymarket system after machine reboot, launchd restart, crash-loop, or other service reset
user-invocable: true
---

Run the post-reset recovery gate after any machine reboot, launchd restart, Redis restart,
DB maintenance restart, or unexpected process reset.

This skill complements:
- `/health`
- `/validate`
- `/edge-analysis`

Canonical operator reference: `docs/OPS_COMMANDS.md`. Prefer the commands there when
this skill conflicts with older inline notes.

Primary purpose: make post-reset checks repeatable and consistent so the system is not
trusted just because the main process came back up.

One-command helper:

```bash
uv run python -m scripts.post_restart_recover
```

## Immediate Commands

Run these in order:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.validate_v2_collectors --hours 48 --check
uv run python -m scripts.post_restart_gate
uv run python -m scripts.reconcile_live --api-check
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2 --json
```

Optional machine-readable mode:

```bash
uv run python -m scripts.post_restart_gate --json
```

## What This Adds Beyond `/health` And `/validate`

`scripts.post_restart_gate` checks:
1. duplicate or missing `v2.main` processes
2. live fill reconciliation via `scripts.reconcile_live --fills`
3. `scripts.story23_daily_validation` status
4. dashboard smoke for `/api/summary`, `/api/risk`, and `/api/ops-metrics`
5. wallet drift and latest `ops_metrics` freshness
6. signal volume versus yesterday
7. prediction failure rate in the last hour
8. TP-eligible live TP SELL chain state plus ledger-backed YES TP audit status
9. split-DB hygiene (`weather_trading.db` should not still be in active use)
10. live-city Redis obs freshness

## First-Cycle Follow-Up

If the immediate gate returns `WARN`, re-run after the next collector/autoexec cycle:

```bash
uv run python -m scripts.post_restart_gate
uv run python -m scripts.story23_daily_validation
```

Focus on:
- signal volume normalization
- panel-gap warnings and hard blocks
- TP SELL chain state and `v2_tp_events` / YES TP audit status
- Redis obs freshness

## Daily Recovery Window

For the first 1-3 days after a disruptive reset, keep these recurring:

```bash
uv run python -m scripts.story23_daily_validation
uv run python -m scripts.run_recurring_analytics --name execution_validate_24h
uv run python -m scripts.reconcile_live --fills
```

## Important Caveats

1. Do not use raw `guard_shadow_counters.guard_checks` as the running-max denominator. Use unique shadow events.
2. `scripts.reconcile_live --fix` is the fallback for already-filled downtime gaps; do not run it blindly.
3. A dashboard smoke failure is important, but it does not automatically prove the trading engine is down.
4. If `/api/bucket_probs` returns 500 while other APIs are healthy, restart the dashboard and re-smoke endpoints.
5. TP SELL warnings only apply to TP-eligible live INTL YES segments (`yes_lotto`, `yes_edge_5_plus`). Open positions outside those sleeves can show `tp_activated=1` without implying a missing SELL.
6. `scripts.story23_daily_validation` writes a compact markdown TP audit artifact on normal runs; use it for the suspicious YES rows rather than grepping `v2_error.log`.

## Escalate Immediately When

- there are zero or multiple `v2.main` processes
- Story 23 validator returns `CRITICAL`
- live fill reconcile finds unexplained discrepancies
- there are no fresh signals after the first post-reset cycle
- there is sustained prediction-failure or panel-gap regression after reset

## Artifacts

- Runbook: `docs/POST_RESTART_RUNBOOK.md`
- Wrapper: `scripts/post_restart_gate.py`

Use this skill whenever the machine or the V2 service has been reset for any reason.
