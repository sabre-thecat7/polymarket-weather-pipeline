# Disable V2 Daily Loss Cap Design

**Date:** 2026-05-22
**Status:** Approved for implementation

## Goal

Disable the current V2 strategy-engine daily loss cap as a live order blocker while we collect clean D0/D1/D2 performance data.

## Problem

The current daily loss cap combines same-day realized PnL and same-day open MTM into a hard pre-trade block. During the current rollout, that behavior is not useful because the system is still gathering clean live data, and the cap can stop new trades based on noisy intraday marks before there is enough settled evidence.

The dashboard also shows daily loss cap pressure, which is misleading if we intentionally do not want this cap to constrain trading right now.

## Scope

In scope:

- Disable V2 pre-trade daily loss-cap blocking.
- Keep PnL and PF telemetry intact.
- Set dashboard loss-cap utilization to `0.0` while the cap is disabled.
- Remove the dashboard daily-loss-cap alert while disabled.
- Update ops docs so operators know the cap is disabled and performance analytics still matter.
- Restart scheduler/v2 after merge so live code picks up the change.

Out of scope:

- No removal of max-position, spread, stale-data, duplicate, or source-quality gates.
- No change to D0 XGB, D1 lotto, OLS, or XGB signal criteria.
- No change to sizing or bankroll compounding.
- No change to the separate market-making quote loop daily loss cap in `v2/mm_loop.py`.

## Design

### Risk Gate

`v2.risk_gate.check_daily_loss()` remains callable but becomes a disabled gate. It returns `(True, "daily_loss_cap_disabled")` and does not query PnL, market snapshots, or bankroll for blocking.

The `RiskGate.check_order()` pipeline continues calling the function. This keeps the interface stable and makes the disabled state explicit in tests.

The disabled daily-loss path is a no-op and does not reset fail-open state, because it does not prove a dependency is healthy. Successful max-position DB reads reset fail-open state so non-consecutive DB failures do not accumulate into false critical alerts.

### Dashboard / Ops Monitor

`v2.ops_monitor.collect_metrics()` reports `loss_cap_pct = 0.0` while this gate is disabled. The `_THRESHOLDS` registry no longer includes `daily_loss_cap`, so the dashboard should not show a daily-loss-cap alert.

`dashboard_v2_api.py` also reports the disabled state. `/api/risk` returns `daily_loss_cap = 0.0`, `daily_loss_cap_enabled = False`, and `pnl_pct_of_cap = 0.0`. Live health skips the `loss_cap_proximity` check while the cap is disabled.

The dashboard HTML must treat disabled loss-cap state as zero utilization and show a disabled label instead of presenting `daily_loss_cap` as an active denominator. It must not divide by `daily_loss_cap` when the API intentionally returns `0.0`.

Live-health daily PnL checks may still report large PnL drawdowns, but the detail text must not say “approaching cap” while the cap is disabled.

Daily PnL fields remain unchanged. Operators still use recurring analytics and live PnL reports for performance review.

### Configuration

Add an explicit constant:

```python
DAILY_LOSS_CAP_ENABLED = False
```

This makes the disabled posture visible in code and gives us a clean future path if we re-enable a redesigned cap.

### Tests

Update risk-gate tests to assert that:

- `check_daily_loss()` allows even when historical fixture PnL breaches the old cap.
- The returned reason is `daily_loss_cap_disabled`.
- `RiskGate.check_order()` does not reject for daily loss.
- Disabled daily-loss no-op does not mask repeated max-position fail-open events.
- Successful max-position DB reads reset fail-open state.

Update ops-monitor tests to assert that:

- `loss_cap_pct` is `0.0`.
- `daily_loss_cap` is not emitted as an alert even if a metrics dict contains high loss-cap utilization.

Update dashboard API tests to assert that:

- `/api/risk` returns zero loss-cap values even with negative same-day PnL.
- The shared dashboard loss-cap helper reports disabled state and zero cap utilization.
- The Daily P&L progress bar uses disabled-state logic, shows a disabled label, and does not divide by `daily_loss_cap = 0.0`.
- Live-health daily PnL detail does not mention cap while the cap is disabled.

### Operational Verification

After implementation and merge:

1. Restart scheduler/v2.
2. Confirm only one v2 process is running.
3. Run `/health` and `/validate`.
4. Confirm dashboard/risk metrics show daily loss cap at `0.0`.

## Risks

| What | Why | How |
|---|---|---|
| Losses can continue intraday | The hard stop is disabled | Keep position limits, source gates, duplicate gates, recurring analytics, and manual intervention available |
| Dashboard could hide real losses if misunderstood | Loss-cap utilization becomes zero by design | Keep daily PnL and PF visible; document that loss cap is disabled |
| Future operator confusion | A disabled function still exists | Return `daily_loss_cap_disabled` and document the posture |

## Success Criteria

| What | Why | How |
|---|---|---|
| No daily-loss-cap trade rejects | The cap is intentionally disabled for data collection | `check_daily_loss()` always allows and tests prove it |
| Dashboard loss cap is zero | User requested dashboard should be at 0 | `loss_cap_pct == 0.0` in ops metrics |
| No daily-loss-cap alert | Disabled cap should not alert | `_THRESHOLDS` no longer includes `daily_loss_cap` |
| Other risk gates remain active | We are not turning off all safety | Only daily-loss-cap code/docs/tests change |
