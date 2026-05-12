# D1 YES Lotto Balanced Fill Strategy — Design Spec

**Date**: 2026-05-12
**Author**: Brainstorming session
**Status**: Design — pending implementation plan
**Related**:
- `docs/superpowers/plans/2026-05-11-d1-yes-lotto-sleeve.md`
- `scripts/report_d1_yes_lotto_metrics.py`
- Current live evidence: D1 YES lotto is enabled, but only one small live YES position filled while most attempts cancelled unfilled.

---

## Problem

The D1 YES lotto sleeve is live-enabled but not filling enough.

Observed behavior on 2026-05-12:

- Live D1 YES lotto attempts are being created.
- Most attempts are cancelled unfilled.
- Only one live YES lotto position is open: Toronto `2026-05-13 18°C YES`, filled for about `$1.65`.
- The named `d1_yes_lotto_limit_escalation` path still routes to `PassiveLimit`, so it is not true escalation.
- `V2_D1_YES_LOTTO_PASSIVE_TTL_S=120`, but the global revalidation loop runs every `900s`, so real cancel ages averaged about `555s`, with a max around `936s`.

This means the sleeve is price-disciplined, but it is not fill-oriented. Other wallets can fill because they likely reprice faster, post closer to the ask, or take liquidity when the price still fits their edge.

## Goal

Convert D1 YES lotto from mostly passive maker posting into a balanced fill strategy:

1. Start with a passive maker attempt.
2. Reprice quickly while the edge remains valid.
3. Cross the ask only as the final step, and only when the ask is still a lotto price and the all-in edge remains strong.

The strategy should increase live fill rate without turning the sleeve into blind ask-lifting.

## Non-Goals

- Do not change D1/D2 NO execution.
- Do not broaden YES live eligibility beyond the existing D1 YES lotto sleeve.
- Do not buy YES at `>= 0.10`.
- Do not cross when edge is unavailable, stale, zero, or negative.
- Do not remove Kelly sizing or existing city/budget caps.
- Do not treat dry-run fills as proof of live fillability.
- Do not change model training, OLS/XGB probabilities, or city forecasts.

## Approved Strategy

Use a balanced escalation policy.

| Decision | Rule |
|---|---|
| Initial approach | Post passively first. |
| Reprice cadence | Re-evaluate every `30s`; do not rely on the global `900s` revalidation cadence. |
| Total attempt window | Hard cancel after `5 minutes` from the first attempt. |
| Final cross | Cross the ask only if `ask < 0.10` and all-in edge after fees is `>= 0.015`. |
| Hard price ceiling | Never buy at `>= 0.10`. |
| Edge floor | Never buy or repost if all-in edge is below the configured floor. |
| If edge unavailable | Cancel, do not guess. |

All-in edge means:

```text
model_yes_probability - executable_price - estimated_taker_fee
```

The existing conservative taker fee estimate can be reused:

```text
fee = 0.05 * price * (1 - price)
```

## Eligibility Boundary

Keep the existing D1 YES lotto sleeve filters:

| Field | Requirement |
|---|---|
| Mode | `live` placement only when global live placement is enabled |
| Side | `YES` |
| Lead | D1 rolling bucket, currently `12 <= lead_hours <= 24` |
| Price | `0 < price < 0.10` |
| Edge | `edge > 0` and `abs(edge) < 0.15` |
| Source | `ols` and `xgb`, tracked separately |
| City | Existing 19-city D1 YES lotto roster |
| Budget | Existing `$1500` sleeve budget |
| Order cap | Existing `$100` max order size |

## Execution Flow

### 1. Build Candidate

Signal engine and OMS keep the existing D1 YES lotto eligibility check. A qualifying signal gets tagged as the D1 YES lotto balanced fill path.

The order carries:

- `city`
- `market_date`
- `bucket`
- `side`
- `price`
- `edge`
- `model_prob` if available, else implied as `price + edge`
- `size_usd`
- `condition_id`
- `clob_token_id`
- `signal_source`
- `lead_hours`

### 2. Passive First Attempt

The first order should be passive:

- If a best bid exists, post at `min(bid + 1 tick, max_allowed_price)`.
- If the book is empty, post at the signal price, capped by `max_allowed_price`.
- Do not cross on the first step unless the implementation chooses to skip passive when the market is about to expire; that is outside this spec.

`max_allowed_price` is the highest sub-10c price that preserves all-in edge after fees.

### 3. Fast Reprice Loop

For this sleeve only, add a faster order lifecycle loop or per-order timer.

Required behavior:

- Check the order every `30s`.
- Refresh book bid/ask.
- Refresh current edge/model probability from the same source used by the signal path.
- Cancel the current resting order before posting a replacement.
- Never mark a DB order cancelled unless CLOB cancel succeeds.
- Preserve partial fills as open positions and continue only with residual notional if residual is above the live minimum ticket.

Replacement price path:

1. Improve by one tick when edge still pays.
2. Keep replacement price below ask while in passive stages.
3. Stop repricing if next price would exceed the max allowed price.
4. Stop repricing if total attempt age exceeds `5 minutes`.

### 4. Final Cross

At the end of the attempt window, the strategy may cross the ask only when all of these are true:

- `ask` exists.
- `ask < 0.10`.
- all-in edge after fees at `ask` is `>= 0.015`.
- remaining order size is above the live minimum ticket.
- city budget, sleeve budget, and same-key exposure caps still allow the trade.

The final cross should be a marketable limit at the ask, not an unbounded market order.

### 5. Hard Cancel

Cancel without replacement when:

- total attempt age is over `5 minutes` and final cross is not allowed;
- edge is unavailable;
- all-in edge falls below the floor;
- ask is `>= 0.10`;
- the refreshed order would violate city or sleeve budget;
- CLOB cancel fails, in which case leave local state unchanged and retry reconciliation.

## Sizing

Keep Kelly sizing and existing sleeve caps, but avoid meaningless dust orders.

Proposed live sizing boundaries:

| Rule | Value |
|---|---|
| Sleeve budget | `$1500` |
| Max order size | `$100` |
| Minimum intended live ticket | `$5` |
| Residual repost minimum | Same as the live minimum ticket unless remaining budget is smaller |

Reason: orders below a few dollars make fill analysis noisy and do not express the sleeve. The Toronto fill shows the system can fill tiny orders, but tiny fills do not prove the strategy.

## Observability

The dashboard and metrics report should distinguish signal quality from execution quality.

Add or verify these fields in D1 YES lotto metrics:

| Metric | Purpose |
|---|---|
| attempted orders | How often the sleeve tries |
| CLOB ACK count | Whether placement reaches CLOB |
| fill count | Whether live conversion is working |
| partial fill count | Whether orders are getting clipped |
| cancelled unfilled count | Main failure mode today |
| average order age before cancel | Confirms fast lifecycle is working |
| average entry price | Measures adverse selection |
| passive fill vs crossed fill | Separates maker and taker performance |
| all-in edge at fill | Confirms fills still had expected edge |
| reason for terminal state | `filled`, `partial_then_cancel`, `cancel_edge_gone`, `cancel_stale`, `cancel_price_not_lotto`, `cancel_budget`, `cancel_clob_error` |
| PF/PnL by city/source | Determines whether OLS/XGB or city slices should stay live |

The existing `scripts/report_d1_yes_lotto_metrics.py` should report live and dry separately. Dry fills are useful as a signal benchmark, not as execution proof.

## Safety

| Risk | Guard |
|---|---|
| Paying up into bad prices | Hard cap `ask < 0.10`; all-in edge after fees must be `>= 0.015` for the final cross |
| Stale orders | D1 YES lotto-specific `30s` revalidation, hard stop at `5 minutes` |
| Overbuying one city/bucket | Existing same-key exposure and city allocation caps stay active |
| Ghost orders | Cancel on CLOB first; mark DB cancelled only after cancel success |
| Thin-book adverse selection | Track crossed fills separately from passive fills and review daily |
| Model overconfidence | Keep edge ceiling `abs(edge) < 0.15`; track OLS and XGB separately |
| Dust fills | Add minimum live ticket during implementation |

## Testing

Regression tests should cover:

- D1 YES lotto eligibility still rejects non-D1, non-YES, price `>= 0.10`, nonpositive edge, and unsupported cities.
- The first attempt is passive.
- The fast lifecycle cancels/reposts after the configured interval.
- Replacement price never crosses ask before the final stage.
- Final cross only happens when `ask < 0.10` and all-in edge after fees is `>= 0.015`.
- Final cross is blocked when ask is `>= 0.10`.
- Final cross is blocked when edge is unavailable.
- Partial fills create or update positions and only residual size is considered for repost.
- DB order is not marked cancelled if CLOB cancel fails.
- Metrics separate passive fills, crossed fills, cancelled unfilled, and partial-then-cancel outcomes.

Smoke tests should cover:

- `scripts.report_d1_yes_lotto_metrics --mode live --hours 24`
- dashboard D1 YES lotto panel or API summary
- post-restart gate does not report unreconciled live orders after the new lifecycle loop runs

E2E tests should cover:

- a qualifying D1 YES lotto signal;
- passive placement;
- no fill;
- cancel and improve;
- no fill;
- final ask still valid;
- marketable limit fill;
- open live YES position visible in metrics/dashboard.

## Acceptance Criteria

The implementation is successful when:

| Criterion | Target |
|---|---|
| D1 YES lotto stale order age | Median cancel/repost age under `90s` |
| Total attempt window | No D1 YES lotto attempt exceeds `5 minutes` unless CLOB cancel failed |
| Fill rate | Better than current one-position baseline |
| Safety | No D1 YES lotto fill at `>= 0.10` |
| Edge discipline | No crossed fill with all-in edge below `0.015` |
| Reconciliation | CLOB open orders and local DB active orders match after post-restart gate |
| Observability | Metrics show passive vs crossed fills and terminal reasons |

## Implementation Defaults

Use these defaults in the implementation plan unless a later review changes them explicitly:

| Decision | Value |
|---|---|
| Fast loop interval | `30s` |
| Minimum live ticket | `$5` |
| Number of passive improvements before final cross | `4` within the `5 minute` window |
| Config names | Add explicit D1 YES lotto balanced fill constants rather than overloading generic order TTL |
| Final-cross order tag | Tag as `d1_yes_lotto_cross` or add an execution stage field |

## Spec Self-Review Notes

- No incomplete markers remain.
- The spec intentionally supersedes the older maker-only wording in `2026-05-11-d1-yes-lotto-sleeve.md` for the fill strategy.
- Scope is limited to D1 YES lotto execution and observability.
- The final cross rule is explicit and bounded: ask must be below 10c and all-in edge must be at least 1.5c after fees.
