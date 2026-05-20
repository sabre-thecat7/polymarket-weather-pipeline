# D0 XGB Hard Minimum Share Floor Design

**Date:** 2026-05-20
**Status:** Approved for implementation
**Scope:** Live D0 XGB running-max order sizing, recurring analytics, and regression/e2e coverage.

## Problem

D0 XGB running-max signals can pass live strategy filters, then be reduced by sizing controls or the risk gate below the CLOB minimum share requirement. Those rows are rejected as `below_min_shares`, so valid D0 XGB opportunities never reach the exchange.

Recent live evidence showed 16 `below_min_shares` D0 XGB rows after the restart. Moving those rows to a hard 5-share floor would have changed total notional from about `$36.64` to `$55.25`, an added `$18.61`. The misses were concentrated in D0 XGB NO with strong absolute edge and fresh observation sources.

## Design

Apply a hard 5-share floor only to live D0 XGB running-max BUY orders after all strategy eligibility and risk-gate pass/fail decisions are complete.

The hard floor must:

- apply only when `mode == live`, `order_action == BUY`, and `execution_algo` is the D0 XGB running-max sleeve;
- keep existing blocks for stale source, Open-Meteo, weak edge, YES lotto `15%+`, duplicate/opposing orders, non-D0 local date, and non-XGB signals;
- top up eligible orders to at least `max(exchange_min_order_shares, V2_D0_XGB_MIN_ORDER_SHARES) * rounded_price`;
- not let the risk-gate size multiplier cap prevent the top-up once the risk gate passed;
- still run D0 total, side, city, and city-side budget checks after the top-up;
- still reject if the hard-floor size would breach budget caps.

## Non-Goals

- Do not change D1 YES lotto sizing.
- Do not change non-D0 XGB live order sizing.
- Do not weaken D0 XGB source, edge, lead, city/date, duplicate, opposing, or budget gates.
- Do not add a global CLOB minimum override outside this sleeve.

## Analytics

The recurring D0 XGB report should make the execution floor auditable:

- configured minimum share floor;
- whether accepted live D0 XGB rows are still below the configured floor;
- `below_min_shares` reject count;
- existing side, edge bucket, tier, source, status, PF, and reject reason tables.

The recurring analytics catalog should call out `below_min_shares_count == 0` and `accepted_below_min_share_count == 0` as green conditions after this rollout.

## Tests

Required coverage:

- unit/async OMS regression proving a risk-shrunk D0 XGB order is topped up to 5 shares and can be placed;
- budget regression proving the top-up is still rejected when D0 XGB budget caps would be breached;
- negative regression proving non-D0 XGB orders do not inherit the hard floor;
- recurring analytics regression proving the report exposes the hard floor and accepted-below-floor counters;
- focused D0 XGB e2e/regression tests plus the project regression suite used for this area.
