# Fee Spend Analytics Design

**Date:** 2026-05-24
**Status:** Approved for implementation by operator request
**Scope:** Analysis-only fee spend reporting for V2 live/dry fills. No OMS, risk, sizing, routing, or CLOB placement behavior changes.

## Goal

Add a recurring analytics report that answers whether live fills are paying taker fees, how large the fee drag is, and which model/side/lead/execution slices create fee risk.

## Problem

V2 orders are GTC limit-only, but a limit order can still be taker-classified if it crosses resting liquidity. Local tables currently record `v2_fills.shares_filled` and `fill_price`, but they do not store maker/taker role or fee amount. Existing resolved-position PnL subtracts a conservative taker-fee estimate, which is useful for safety but does not answer actual fee spend.

## Approach

Create `scripts.report_fee_spend` as a read-only report:

- load local `v2_orders` + `v2_fills` for a requested mode/window;
- optionally load recent CLOB trades through `v2.clob_client.create_clob_client().get_trades()`;
- classify local fills by order id:
  - `taker` if order id equals a trade `taker_order_id`;
  - `maker` if order id appears in `maker_orders[].order_id`;
  - `unknown` if not found in CLOB trade history;
- estimate weather taker fee with `shares * 0.05 * price * (1 - price)`;
- report actual-classified taker fee separately from unknown conservative fee.

## Outputs

The report must support:

- markdown output for operator review;
- JSON output for recurring analytics and future dashboard use;
- group summaries by `order_action`, `signal_source`, `execution_algo`, `side`, `lead_label`, `fee_role`, and `exit_reason`.

Summary fields:

- `fill_count`
- `order_count`
- `filled_shares`
- `notional`
- `classified_taker_fee`
- `unknown_conservative_fee`
- `total_conservative_fee`
- `maker_notional`
- `taker_notional`
- `unknown_notional`
- `clob_trade_count`
- `matched_order_count`
- `unmatched_order_count`

## Recurring Analytics

Register `fee_spend_daily` with:

```bash
uv run python -m scripts.report_fee_spend --mode live --hours 24 --format md
```

and a JSON companion:

```bash
uv run python -m scripts.report_fee_spend --mode live --hours 24 --format json
```

Store outputs under:

- `reports/recurring/daily/fee_spend_daily/`
- `reports/recurring/daily/fee_spend_daily_json/`

## Safety Boundary

- Do not change order placement, TP, OMS, risk, bankroll, or scheduler behavior.
- Do not mutate DB rows.
- Do not require CLOB API availability for the report to run; if CLOB trades cannot be fetched, classify all fills as `unknown` and show conservative fee estimates.
- Do not claim actual fee spend for `unknown` fills.

## Acceptance Criteria

- Unit tests cover maker, taker, unknown, and CLOB-unavailable cases.
- Recurring analytics catalog includes `fee_spend_daily` plus JSON companion.
- `docs/RECURRING_ANALYTICS.md` and `docs/OPS_COMMANDS.md` mention the report.
- Running the report on current data succeeds in markdown and JSON formats.
- Existing recurring analytics tests pass.
