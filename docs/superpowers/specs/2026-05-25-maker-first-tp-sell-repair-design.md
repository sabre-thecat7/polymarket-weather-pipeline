# Maker-First TP Sell Repair Design

**Date:** 2026-05-25
**Status:** Approved design
**Scope:** Live TP execution repair for already-enabled TP segments. No new OLS D1/D2 TP live enablement.

## Problem

TP tracking is recording activations and peaks without reliably posting live Polymarket SELL orders. The dashboard can mark positions as fixed TP or tracked TP even when Polymarket has no limit sell in order history.

Recent evidence:

- Ankara `21°C YES` position `8622` moved from `0.10` to `0.97`, but only `snapshot_fallback` peak events were recorded. No `v2_orders` SELL row existed, so no Polymarket UI order could appear.
- Moscow `20°C YES` D0 XGB fixed TP position `8821` hit the fixed TP trigger but had no SELL order.
- Ankara `19°C NO` D0 XGB fixed TP positions triggered but attempted to sell `3.75` and `4.49` shares, below the 5-share CLOB minimum, so OMS skipped the exit.
- Last 48h D0 XGB TP report showed `live_fixed_tp_trigger_count = 8`, `live_fixed_tp_clob_sell_count = 2`, and `live_fixed_tp_triggered_no_clob_sell_count = 6`.

## Goals

1. When an already-enabled TP segment triggers, a live TP SELL should be posted as a maker limit order unless a hard safety block applies.
2. TP completion must mean a live `SELL` row exists with CLOB proof: non-empty `clob_order_id`, plus exchange visibility for controlled verification.
3. Dashboard and recurring analytics must clearly distinguish tracked TP from posted or filled SELL orders.
4. Small TP exits must not silently fail because `take_pct * shares < 5` when the position has enough shares to place a valid CLOB order.
5. The fix must include regression tests, e2e coverage, and a controlled live verification path.

## Non-Goals

- Do not enable TP for OLS D1/D2 positions.
- Do not add new live sleeves or new entry logic.
- Do not change D0 XGB entry criteria.
- Do not convert TP exits into market orders.
- Do not treat snapshot-only peak tracking as a successful TP sell.

## Current Execution Failure Modes

| Failure | Current Behavior | Required Behavior |
|---|---|---|
| Missing executable bid | Fallback records `blocked:missing_bid` and does not post | Keep the block; do not post a TP sell unless a current executable bid confirms the market is live |
| Small partial exit | OMS skips if `shares * take_pct < 5` | If position shares are `>= 5`, sell at least 5 shares; otherwise block and report |
| Dashboard ambiguity | `FIXED_TP` can look like a completed sell | Use explicit states for tracked, posted, filled, cancelled, rejected, and blocked |
| No CLOB proof | DB-only TP event can look successful | `SELL_POSTED` requires live SELL order plus CLOB proof |
| Silent blocks | OMS returns `None`; event may not explain why | Record a TP block event with the concrete reason |

## Live Segment Scope

Apply the repair only to segments that are already executable under current config:

- `d0_xgb_yes_lotto_fixed_tp`
- `d0_xgb_no_fixed_tp`
- Legacy YES TP segments can still be tracked, but live fixed-harvest SELL execution is limited to the D0 XGB fixed-TP segments above.

Do not add OLS D1/D2 live TP expansion. OLS D1/D2 TP can be studied later through replay analytics only.

## Proposed Behavior

### Maker-First Fixed TP

When fixed TP triggers:

1. Compute the token trigger price from `entry_price * tp_activation`.
2. Round to a valid tick.
3. Submit a live maker limit SELL at the trigger price or current TP price, whichever is appropriate for the segment.
4. Do not require a currently executable bid before posting.
5. Persist the SELL row in `v2_orders`.
6. Require CLOB proof before reporting `SELL_POSTED`.

For a Polymarket example: if a YES lotto bought at `0.08` has a 3x fixed TP, the trigger is `0.24`. If the latest snapshot says `0.30` but the book has no executable bid, the system records `blocked:missing_bid` instead of posting a blind sell.

### TP Exit Share Floor

For TP exits:

```text
desired_shares = position_shares * take_pct
if position_shares >= min_order_shares:
    shares_to_sell = min(position_shares, max(desired_shares, min_order_shares))
else:
    block with TP_BLOCKED_MIN_SHARES
```

This keeps valid positions from missing exits while preventing invalid sub-minimum CLOB posts.

### Dashboard States

Use explicit TP state language:

| State | Meaning |
|---|---|
| `TP_TRACKED` | Activation or peak recorded, no live sell posted |
| `TP_BLOCKED_MISSING_PRICE` | No valid price to post |
| `TP_BLOCKED_MIN_SHARES` | Position cannot place a 5-share SELL |
| `TP_BLOCKED_SUBMIT_FAILED` | Submit returned no order |
| `SELL_POSTED` | Live SELL row exists with CLOB proof |
| `SELL_FILLED` | SELL fill observed |
| `SELL_CANCELLED` | SELL was posted but later cancelled |
| `SELL_REJECTED` | CLOB/OMS rejected the SELL |

Dashboard rows must not call a position sold unless the corresponding live SELL order exists.

### Recurring Analytics

Update D0 XGB TP vs hold reporting and recurring analytics docs:

- Count `tp_trigger_count`.
- Count `sell_posted_count`.
- Count `sell_filled_count`.
- Count `tp_triggered_no_sell_count`.
- Count block reasons by `blocked:missing_price`, `blocked:min_shares`, `blocked:submit_returned_none`, and CLOB rejection reason.
- List top missed TP opportunities by peak return and notional.

Green condition:

- `tp_triggered_no_sell_count == 0` for positions with `shares >= 5`.
- Any remaining no-sell rows must have a concrete block reason.

## Testing

### Unit Tests

- Fixed TP fallback posts a maker SELL when snapshot price reaches trigger and no executable bid exists.
- TP exit sizing floors to 5 shares when position has at least 5 shares.
- TP exit blocks with explicit reason when position has fewer than 5 shares.
- Dashboard formatter maps TP states correctly.
- Recurring analytics counts triggered-without-sell and block reasons.

### Regression Tests

Run targeted TP and OMS tests plus the existing validation slices that cover:

- `v2/exit_monitor.py`
- `v2/oms.py`
- `v2/position_manager.py`
- dashboard TP presentation
- recurring analytics registry and report output

### E2E Test

Add or update an e2e test that creates a TP-eligible position, triggers TP through the normal monitor path, and asserts:

- a `v2_tp_events` trigger row exists;
- a live-mode SELL row is created;
- the SELL row has `order_action='SELL'`;
- the SELL row has CLOB proof in live verification mode, or test double proof in offline e2e mode;
- dashboard status says `SELL_POSTED`, not merely `TP_TRACKED`.

### Live Verification

Use a controlled tiny position to verify the complete live path:

1. Select one open TP-eligible live position.
2. Trigger the fixed TP sell path.
3. Confirm a live `SELL` row with non-empty `clob_order_id`.
4. Confirm the order appears in Polymarket order history/open orders.
5. Cancel the verification order if it is only for proof and should not remain open.

## Operational Safety

- Keep `V2_TP_EXECUTE_SELLS` as the master kill switch.
- Keep TP exits as limit orders.
- Do not allow duplicate active SELL orders per position.
- If a SELL was posted and cancelled, dashboard should show `SELL_CANCELLED`, not `TP_TRACKED`.
- If CLOB rejects a SELL, preserve the rejection reason and surface it in analytics.

## Acceptance Criteria

- TP trigger on a position with at least 5 shares creates a live maker SELL row.
- Posted live SELL has CLOB proof.
- Dashboard and reports no longer imply DB-only TP tracking is an executed sell.
- Recent missed TP cases like Ankara-style snapshot peaks become either `SELL_POSTED` or a concrete block reason.
- Regression and e2e tests pass.
- `/health`, `/validate`, and TP recurring analytics expose no unexplained TP-triggered-without-sell rows after restart.
