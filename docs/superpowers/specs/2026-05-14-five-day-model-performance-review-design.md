# Five-Day Model Performance Review Design

**Date:** 2026-05-14
**Status:** Drafted after D0 XGB live unblock
**Scope:** Analytics and review only. No live routing, OMS policy, sizing, execution, or risk changes.

## Goal

After the live system runs unattended for roughly five days, produce a review that answers whether any current model/sleeve is earning its capital: OLS D0/D1, XGB D0/D1/D2, YES and NO sides, sliced by lead, price tier, edge bucket, city, source quality, and execution outcome.

## Green-Light Baseline

The system is operationally green at handoff if all of these remain true:

- Exactly one `python -m v2.main` process is running.
- `scripts.health_check --post-restart` returns `Overall: GO`.
- D0 XGB orders are visible in dashboard/live metrics.
- D0 XGB has accepted CLOB IDs or fills after restart.
- No active D0 XGB ghost blockers: `hash_only_working_count = 0` and `sent_without_clob_id_count = 0`.

Current caveat: local `main` is ahead of `origin/main`; if the machine is rebuilt from remote only, the latest local fixes will not be present unless pushed.

## Review Questions

1. Which model/lead/side slices have positive PF and P&L after real execution?
2. Is live D0 XGB behaving like the historical XGB D0 slice, or did execution/reprice/cancel drag erase it?
3. Are OLS D0/D1 slices still negative after source freshness and side/tier filters?
4. Does XGB D1 or D2 have a viable slice, or is the current edge concentrated in exact D0?
5. Which edge buckets are profitable: `0-5%`, `5-10%`, `10-15%`, `15%+`?
6. Which price tiers are profitable: `lotto`, `core`, `expensive`, `very_expensive`?
7. Are YES and NO asymmetric enough that one side should keep running while the other gets disabled?
8. Are rejections/cancels mostly healthy (`reprice`, `edge_gone`, policy blocks) or bad (`region_restricted`, deterministic CLOB rejects, ghost blockers)?

## Data Sources

| Source | Use |
|---|---|
| `data/trading.db:v2_orders` | Orders, model source, lead, side, price, edge, status, reject/terminal reason, execution algo |
| `data/trading.db:v2_positions` | Open/closed positions, cost basis, P&L, status |
| `data/trading.db:v2_fills` | Fill prices, filled shares, partial fill evidence |
| `data/trading.db:v2_signals` | Candidate signal stream when available |
| `data/trading.db:xgb_signal_log` | XGB historical/shadow signal evidence when available |
| `scripts/report_d0_xgb_running_max_metrics.py` | Existing D0 XGB live health and dashboard-compatible metrics |
| `scripts/report_d1_yes_lotto_metrics.py` | Existing D1 YES lotto fill-quality metrics |
| `scripts/joint_replay.py` | Existing sleeve PF reference logic |

## Slice Dimensions

Every report row should include:

- `window`: `live_5d`, `7d`, `15d`, `30d`, `60d`
- `mode`: `live`, `dry`, `shadow` where available
- `model`: `ols`, `xgb`
- `lead_bucket`: `D0`, `D1`, `D2`
- `lead_hours_bucket`: exact or bucketed lead hours
- `side`: `YES`, `NO`
- `price_tier`: `lotto`, `core`, `expensive`, `very_expensive`
- `edge_bucket`: `0-5%`, `5-10%`, `10-15%`, `15%+`
- `city`
- `source_quality`: `full`, `reduced`, `blocked`, `unknown`
- `status_bucket`: `filled`, `working`, `cancelled`, `rejected`, `resolved`

## Metrics

Each slice should compute:

- `orders`
- `filled_orders`
- `working_orders`
- `cancelled_orders`
- `rejected_orders`
- `notional_submitted`
- `notional_filled`
- `realized_pnl`
- `unrealized_pnl`
- `total_pnl`
- `roi`
- `profit_factor`
- `win_rate`
- `avg_entry_price`
- `avg_fill_price`
- `cancel_rate`
- `reject_rate`
- top reject and terminal reasons

Profit factor must be computed as:

```text
gross_profit / abs(gross_loss)
```

If there are no losses and positive profit, PF is `inf`. If there is no settled P&L, PF is `null` and the slice is labeled `insufficient_settled_pnl`.

## Report Outputs

The review should produce:

- Machine-readable JSON under `reports/model_performance_review_YYYYMMDD_HHMMSS.json`.
- Human-readable markdown under `reports/model_performance_review_YYYYMMDD_HHMMSS.md`.
- A compact top/bottom slice table for the dashboard or manual review.
- A recurring daily version that can be run during the five-day period without changing live behavior.

## Decision Labels

Each slice gets one label:

- `scale_candidate`: positive P&L, PF >= 1.5, enough fills, no severe execution blocker.
- `watch`: positive or mixed result, but sample too small.
- `disable_candidate`: negative P&L with enough fills or repeated bad execution.
- `execution_blocked`: model may be good, but fills/rejections/cancels make it untradeable.
- `insufficient_data`: too few fills or too little resolved P&L.

## Safety Boundary

This work does not:

- Enable or disable strategies.
- Change budgets.
- Change OMS routing.
- Force orders.
- Modify live risk gates.
- Reinterpret settlement labels.

Any live change must get a separate plan and approval after the review.

## Self-Review

- No placeholders remain.
- Scope is analytics-only and fits one implementation plan.
- The design explicitly covers OLS D0/D1, XGB D0/D1/D2, YES/NO, lead, edge bucket, tier, PF, and recurring analytics.
- The design separates operational health from model profitability.
