# D0 XGB Hard Minimum Share Floor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` for execution. Do not use CodeRabbit.

**Date:** 2026-05-20
**Spec:** `docs/superpowers/specs/2026-05-20-d0-xgb-hard-min-share-floor-design.md`
**Branch:** `feat/d0-xgb-hard-min-share-floor-20260520`
**Goal:** Eligible live D0 XGB running-max BUY orders must post at least 5 shares, while all policy and budget gates remain intact.

## Current Behavior

`v2/oms.py` computes `d0_xgb_hard_size_cap`, then shrinks that cap when `risk_gate.check()` returns a size multiplier below 1. `_apply_d0_xgb_live_min_shares()` refuses to top up if the 5-share notional is above that shrunk cap. This creates `below_min_shares` rejects for signals that otherwise passed policy and risk.

## Files

| File | Purpose |
|---|---|
| `v2/oms.py` | Change D0 XGB min-share top-up so risk-size shrink does not block the hard 5-share floor; keep budget checks after top-up. |
| `tests/test_d0_xgb_running_max_policy.py` | Flip the existing risk-size-cap regression and add/keep budget and non-sleeve coverage. |
| `scripts/report_d0_xgb_running_max_metrics.py` | Add recurring analytics fields for configured min-share floor and accepted rows still below the floor. |
| `tests/test_d0_xgb_running_max_metrics.py` | Assert the new recurring analytics fields. |
| `docs/RECURRING_ANALYTICS.md` | Add the hard-floor green/action conditions. |
| `docs/TODO.md` | Add the D0 XGB hard-floor watch item to the operating watch list. |

## Task 1: Add Failing Regression Coverage

- Update `tests/test_d0_xgb_running_max_policy.py`.
- Replace `test_d0_xgb_min_share_top_up_does_not_bypass_risk_size_cap` with a test that:
  - enables live placement;
  - sets `V2_D0_XGB_MIN_ORDER_SHARES = 5.0`;
  - uses a passing risk gate with size multiplier `0.4`;
  - sends a D0 XGB NO signal at `price=0.60`, `size_usd=5.0`;
  - patches `_d0_xgb_budget_reject_reason` to return `None` so the test isolates the risk-shrunk floor behavior;
  - expects an accepted order with `size_usd == 3.0` and `shares == 5.0`, not `below_min_shares`.
- Keep `test_d0_xgb_min_share_top_up_still_respects_budget_caps`; it should prove the budget check sees the topped-up notional.
- Add a negative test if no equivalent exists: a non-D0-XGB or non-live order below 5 shares must still be rejected or left unchanged by the D0 helper.
- Add a D0 XGB `SELL` negative test: the helper must not top up non-BUY actions.
- Run:
  - `uv run python -m pytest tests/test_d0_xgb_running_max_policy.py -q -o addopts=''`
- The updated risk-size-cap test should fail before implementation.

## Task 2: Implement Hard 5-Share Floor

- Update `v2/oms.py`.
- Preserve existing policy order:
  - policy rejects;
  - duplicate/opposing rejects;
  - side/tier/source sizing controls;
  - bankroll cap;
  - risk gate pass/fail;
  - min notional and min-share top-up;
  - below-min check;
  - D0 XGB budget check.
- Change the D0 XGB min-share top-up path so the passed risk gate multiplier does not reduce the cap used for the 5-share floor.
- Keep the configured per-order cap and bankroll cap as normal sizing controls before the risk gate, but do not use the risk-shrunk cap to block the 5-share minimum.
- Leave `_d0_xgb_budget_reject_reason(signal, size)` after the top-up so the hard floor cannot breach total, side, city, or city-side budgets.
- Keep all non-D0-XGB behavior unchanged.
- Run:
  - `uv run python -m pytest tests/test_d0_xgb_running_max_policy.py -q -o addopts=''`

## Task 3: Update Recurring Analytics

- Update `scripts/report_d0_xgb_running_max_metrics.py`.
- Add summary fields:
  - `min_order_shares_floor`;
  - `accepted_below_min_share_count`;
  - `accepted_below_min_share_orders` if the existing report shape can include details without breaking tests; otherwise keep this as a summary counter only.
- Count accepted rows as statuses other than `rejected` whose `shares` is greater than zero and below `V2_D0_XGB_MIN_ORDER_SHARES`.
- Document this as an audit of the configured D0 XGB floor. It does not prove compliance with any market-specific exchange override above 5 shares unless that floor is later persisted to `v2_orders`.
- Keep `below_min_shares_count`.
- Update `tests/test_d0_xgb_running_max_metrics.py` to assert:
  - the configured floor is present;
  - accepted rows below the floor are counted;
  - normal reports with valid 5-share+ rows have zero accepted-below-floor count.
- Run:
  - `uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py -q -o addopts=''`

## Task 4: Update Recurring Analytics Docs

- Update `docs/RECURRING_ANALYTICS.md`.
- In D0 XGB event-driven and daily rows, add green/action requirements:
  - `below_min_shares_count == 0` after hard-floor rollout;
  - `accepted_below_min_share_count == 0`;
  - continue existing ghost/order-health and source-policy checks.
- Update `docs/TODO.md` D0 XGB watch list with the same hard-floor counters.

## Task 5: Review, Regression, And E2E

- Run focused tests:
  - `uv run python -m pytest tests/test_d0_xgb_running_max_policy.py tests/test_d0_xgb_running_max_metrics.py -q -o addopts=''`
- Run D0 XGB e2e coverage if present:
  - `uv run python -m pytest tests -q -o addopts='' -k "d0_xgb or running_max"`
- Run broader regression:
  - `uv run python -m pytest -q`
- Run smoke analytics:
  - `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2 --json`
  - `uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_2h`
- Fix all failures caused by this change.

## Task 6: Final Review

- Spawn two review agents.
- Reviewer 1: spec compliance review against this plan and the design doc.
- Reviewer 2: code-quality review focused on live trading safety, policy gates, and analytics correctness.
- Iterate until no blocking findings remain.

## Completion Criteria

- Eligible live D0 XGB orders are topped up to at least 5 shares after risk-gate pass.
- Budget caps still reject oversized top-ups.
- Non-D0-XGB order paths are unchanged.
- Recurring analytics exposes both `below_min_shares_count` and `accepted_below_min_share_count`.
- Focused, e2e, smoke, and regression tests pass or any unrelated failures are clearly documented.
