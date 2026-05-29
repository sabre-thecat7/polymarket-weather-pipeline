# D0 XGB Strategy Router Design

**Date:** 2026-05-29
**Status:** Draft for implementation planning
**Scope:** D0 XGB live strategy labels, sizing, concentration shaping, and recurring analytics. This does not disable D0 XGB.

## Problem

D0 XGB should remain online because the latest closed-only live data is positive, but the open book can still create painful MTM drawdown. The source/freshness issue is mostly controlled by the current gate: live D0 XGB requires exact `lead_hours == 0`, XGB base variant, allowed running-max source, and `observed_max_age_min <= 15.0`.

The current remaining issue is strategy selection and exposure shape:

| What | Why | How |
|---|---|---|
| Closed performance is positive | Last 48h `strategy_performance` shows XGB D0 fixed TP PF `2.57`, PnL `+$94.15` on 44 closed orders | Keep D0 XGB live and do not make a broad disable change |
| Open MTM is weak | Last 48h `d0_xgb_concentration` shows closed PF `3.627` but MTM PF `0.772`, MTM PnL `-$85.35` after open positions | Add size/concentration routing that preserves candidate volume but reduces bad exposure weight |
| YES is still fragile | Last 48h fixed-TP strategy report shows XGB D0 YES closed PF `0.0` in `strategy_performance`, while broader D0 rows show YES PF `2.564` with small sample and many open rows | Keep YES online but route YES through explicit defensive labels and smaller size until clean evidence improves |
| TP is working but noisy | Last 48h TP-vs-hold shows 46 CLOB sell fills and fixed TP actual PF `3.904`, but also many blocked/rejected TP events | Do not change TP thresholds in this spec; keep TP analytics visible |
| Wallet pattern store is not ready | Wallet strategy report says `wallet_pattern_results` is `missing_table` and current rows are mostly `wallet_pattern_unknown` | Do not depend on wallet gating yet; add router labels now and keep wallet intelligence as research input |

## Goals

- Preserve D0 XGB candidate/order volume where practical.
- Keep the strict source gate: live source must be `wu_intraday`, `iem_asos`, or `metar`, and source age must be `<= 15.0` minutes.
- Add a deterministic D0 XGB strategy router that labels each accepted D0 XGB candidate.
- Apply reduced sizing to weak or high-drawdown slices instead of turning them off.
- Persist strategy-router metadata to orders so live and recurring analytics can compare router labels.
- Add recurring analytics for strategy label, side, edge bucket, price tier, local hour, hours-to-peak, source, city, TP state, realized PF, and MTM PF.
- Keep D1/D2 OLS disabled or shadow-only unless a separate plan re-enables them.

## Non-Goals

- Do not disable all D0 XGB.
- Do not change current D0 XGB source/freshness gate.
- Do not change TP thresholds in this change.
- Do not enable OLS D1/D2 live exposure.
- Do not copy wallet orders.
- Do not remove Open-Meteo in this change.
- Do not force-close existing positions.

## Current Evidence Snapshot

Analytics refreshed at 2026-05-29 19:00 UTC.

| Report | Key Result | Interpretation |
|---|---:|---|
| `strategy_performance --mode live --hours 48` | XGB D0 fixed TP PF `2.57`, PnL `+$94.15`, 44 closed, 17 open | Closed-only strategy is positive |
| Same report, NO side | PF `2.995`, PnL `+$102.65`, 34 closed, 15 open | NO is carrying most realized profit |
| Same report, YES side | PF `0.0`, PnL `-$8.50`, 10 closed, 2 open | YES fixed-TP lotto slice is not yet proven in that report |
| `d0_xgb_concentration --mode live --hours 48` | Realized PF `3.627`, closed PnL `+$205.44`; MTM PF `0.772`, total PnL `-$85.35` | Open positions dominate the pain |
| Same concentration report | Open cost `$395.31`, open MTM `-$290.79`, open count `32` | Need size/exposure shaping |
| Same concentration report | Worst MTM: Ankara `-$72.76`, Karachi `-$43.68`, Tokyo `-$33.83`, Miami `-$27.26`, Moscow `-$24.24`, Buenos Aires `-$23.69` | City/date concentration and near-zero buckets need explicit labels |
| `d0_xgb_tp_vs_hold --mode live --hours 48` | Fixed TP actual PF `3.904`, actual PnL `+$227.10`, 40 fixed-TP filled exits | TP exits are happening |
| Same TP report | `live_fixed_tp_triggered_no_clob_sell_count=22`, blocked count `598`, rejected count `265` | TP still needs monitoring, but this spec is not a TP rewrite |
| `d0_xgb_wallet_strategy_layer --mode live --hours 48` | Store status `missing_table`; current wallet pattern mostly unknown | Strategy router cannot depend on wallet tags yet |

## Strategy Router

The router is a pure deterministic layer that runs after the current D0 XGB eligibility/source gate and before final sizing. It produces labels and size controls, not new model predictions.

### Router Input

The router reads the existing signal/order context:

- `signal_source`
- `lead_hours`
- `side`
- `price`
- `edge`
- `city`
- `market_date`
- `bucket`
- `price_tier`
- `edge_bucket`
- `local_hour`
- `hours_to_peak`
- `observed_max_source`
- `observed_max_age_min`
- current live exposure for `city + market_date + side`
- current live exposure for `city + market_date`
- current open MTM by city/date when available
- current near-zero open count when available

### Router Output

Each accepted D0 XGB candidate gets:

- `d0_xgb_strategy_label`
- `d0_xgb_strategy_reasons`
- `d0_xgb_size_multiplier`
- `d0_xgb_max_position_usd`
- `d0_xgb_router_version`

These fields must be persisted to `v2_orders` and surfaced in recurring analytics.

## Initial Routing Rules

The first version should be conservative and size-based. It should not introduce broad new hard blocks.

| Label | When | Size Behavior | Why |
|---|---|---|---|
| `d0_xgb_no_standard` | NO side, trusted source, normal local/peak/exposure context | `1.00x` | NO closed PF is positive and should remain the main volume |
| `d0_xgb_no_short_peak_defensive` | NO side with `hours_to_peak <= 4.0` | `0.50x` | Recent slices show short peak timing can go bad quickly |
| `d0_xgb_no_local_noon_defensive` | NO side with local hour in `10..13` | `0.50x` | Recent May 29 MTM slice showed local 10-13 underperforming |
| `d0_xgb_yes_lotto_convex_small` | YES side, lotto price tier, approved D0 source | `0.50x` | Keep convex YES exposure online but smaller |
| `d0_xgb_yes_defensive_min` | YES side, non-lotto or weak context | `0.25x` | YES is not yet proven enough for full sizing |
| `d0_xgb_city_drawdown_defensive` | City/date open MTM `<= -40.0` or near-zero open count `>= 2` | `0.25x` | Do not keep adding full exposure into a city already bleeding |
| `d0_xgb_iem_defensive` | Source is `iem_asos` | `0.50x` | Current IEM live slice is small and negative; keep online but reduce weight |
| `d0_xgb_default_standard` | Clean D0 XGB signal with no defensive condition | `1.00x` | Preserve volume |

If multiple rules apply, the final size multiplier is the minimum applicable multiplier. Example: a YES lotto in a drawdown city gets `min(0.50, 0.25) = 0.25`.

## Sizing Requirements

- Apply the router multiplier after base D0 XGB size calculation and before budget/exposure caps.
- Preserve the existing hard 5-share minimum only when the resulting order remains within budget and per-position caps.
- Do not bypass existing duplicate/opposing-order checks.
- Do not bypass source/freshness gates.
- Do not bypass TP eligibility rules.
- Persist pre-router and post-router size values if feasible:
  - `d0_xgb_pre_router_size_usd`
  - `d0_xgb_post_router_size_usd`

## Analytics Requirements

Add one recurring daily report:

`d0_xgb_strategy_router_daily`

The report must show:

- closed PF/PnL by `d0_xgb_strategy_label`;
- closed + open MTM PF/PnL by `d0_xgb_strategy_label`;
- order count, closed count, open count;
- side, edge bucket, price tier, source, local hour, hours-to-peak, and city splits;
- top gainers and losers by city/date/side;
- strategy label coverage count;
- candidates that would have had reduced size versus actual historical size;
- simulated MTM impact of the router multipliers versus actual size;
- TP state by strategy label: trigger, sell submitted, sell filled, sell rejected, blocked reason.

This report should not replace existing reports. It should sit next to:

- `strategy_performance_daily`
- `d0_xgb_tp_vs_hold_daily`
- `d0_xgb_concentration_24h`
- `d0_xgb_wallet_strategy_layer_daily`
- `d0_source_freshness_daily`

## Dashboard Requirements

Dashboard/order views should show the router label in plain language:

- `D0 XGB NO STANDARD`
- `D0 XGB NO SHORT PEAK DEFENSIVE`
- `D0 XGB YES LOTTO CONVEX SMALL`
- `D0 XGB YES DEFENSIVE MIN`
- `D0 XGB CITY DRAWDOWN DEFENSIVE`
- `D0 XGB IEM DEFENSIVE`

The dashboard should distinguish these from TP labels. Example:

| Field | Example |
|---|---|
| Entry strategy | `D0 XGB NO SHORT PEAK DEFENSIVE` |
| Exit strategy | `D0_XGB_NO_FIXED_TP` |
| TP state | `SELL_FILLED` |

## Config

Add explicit config so the router can be controlled without code edits:

| Config | Default | Meaning |
|---|---:|---|
| `V2_D0_XGB_STRATEGY_ROUTER_ENABLED` | `true` | Apply router labels and size multipliers |
| `V2_D0_XGB_STRATEGY_ROUTER_VERSION` | `v1_2026_05_29` | Persisted router version |
| `V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER` | `0.25` | YES weak-context size multiplier |
| `V2_D0_XGB_YES_LOTTO_MULTIPLIER` | `0.50` | YES lotto size multiplier |
| `V2_D0_XGB_SHORT_PEAK_MULTIPLIER` | `0.50` | Short-peak size multiplier |
| `V2_D0_XGB_LOCAL_NOON_MULTIPLIER` | `0.50` | Local 10-13 size multiplier |
| `V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER` | `0.25` | City/date drawdown multiplier |
| `V2_D0_XGB_IEM_MULTIPLIER` | `0.50` | IEM source multiplier |
| `V2_D0_XGB_CITY_DRAWDOWN_USD` | `-40.0` | Drawdown threshold |
| `V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT` | `2` | Near-zero threshold |

## Success Criteria

- D0 XGB remains live.
- Accepted D0 XGB candidate count does not drop materially because of the router alone.
- Every new D0 XGB live order has a router label and router version.
- Daily report can compare actual versus router-adjusted size and MTM.
- Open MTM PF improves without destroying closed PF.
- No live D0 XGB orders route through stale/disallowed source evidence.
- No OLS D1/D2 orders are re-enabled by this work.

## Verification

Before enabling in live runtime:

1. Unit tests for router labels and multipliers.
2. OMS tests proving labels persist and sizing changes as expected.
3. Report tests proving old DBs without router columns still run.
4. Regression tests for D0 source/freshness gates.
5. E2E dry-run proving a D0 XGB signal receives router metadata, places a size-adjusted order, and keeps TP metadata intact.
6. Post-restart `/health`, `/validate`, and recurring analytics.

## Follow-Up Decisions

After one clean day:

- Compare `d0_xgb_strategy_router_daily` against `strategy_performance_daily`.
- If MTM PF improves and closed PF stays above 1.5, keep router live.
- If router preserves volume but does not improve MTM, tune multipliers only after another analytics pass.
- If YES remains negative, move YES to minimum-size only or shadow-only in a separate plan.
- If IEM remains negative with enough sample, consider source-specific size reduction or shadowing in a separate plan.
