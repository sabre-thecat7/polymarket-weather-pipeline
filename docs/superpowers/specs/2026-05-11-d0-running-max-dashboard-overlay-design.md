# D0 Running Max Dashboard Overlay Design

## Goal

Show D0 running-max paper fills in the same dashboard surfaces used for dry-run activity:

- Open Positions
- Recent Orders
- Trade Book

This is a dashboard overlay only. It does not write D0 running-max paper fills into `v2_orders`, `v2_positions`, OMS, risk gates, execution, bankroll, or live routing.

## Current State

D0 running-max evidence is stored in `d0_shadow_candidates`.

Rows with `paper_status = 'paper_filled'` represent D0 running-max paper fills. As of 2026-05-11, there are 3 such paper fills, all Hong Kong `2026-05-10` NO buckets. There are 0 dry OMS orders and 0 open dry positions with a running-max `signal_source`.

The current dashboard can label a real OMS position as `RUNNING MAX` if it exists, but it does not project D0 shadow paper fills into Open Positions, Recent Orders, or Trade Book.

## Recommended Approach

Use a synthetic dashboard overlay.

The dashboard API will read `d0_shadow_candidates.paper_filled` rows and append them to existing endpoint responses as synthetic dry rows:

- `/api/positions?mode=dry`: append unresolved `paper_filled` candidates as open synthetic positions.
- `/api/orders?mode=dry`: append `paper_filled` candidates as filled synthetic BUY orders.
- `/api/trades?mode=dry`: append all `paper_filled` candidates as synthetic trades, open when unresolved and closed when settled.

Synthetic rows must be visibly marked:

- `entry_strategy = "running_max"`
- `signal_source = "running_max"`
- `synthetic = true`
- `source_table = "d0_shadow_candidates"`
- `id` or `order_id` prefixed with `d0-shadow-` so it cannot collide with integer OMS IDs

## Data Mapping

For a D0 paper fill:

| Dashboard Field | Source |
|---|---|
| city | `d0_shadow_candidates.city` |
| market_date | `d0_shadow_candidates.market_date` |
| bucket | `d0_shadow_candidates.bucket` |
| side | `d0_shadow_candidates.side` |
| entry_price | `paper_fill_price`, fallback `entry_price` |
| shares | `paper_fill_shares` |
| cost_basis | `paper_notional` |
| created/order timestamp | `quote_fetch_ts`, fallback `replay_ts` |
| lead | `D-0` |
| entry_strategy | `running_max` |
| signal_source | `running_max` |
| exit_strategy | `running_max` |
| current_price | `entry_price` until a market mark is added later |
| unrealized_pnl | `0` while unresolved |
| status | `open` if `settled_status = 'unresolved'`; otherwise `closed` |
| pnl | `net_pnl` when settled |

## Open Positions Behavior

Open Positions should include unresolved `paper_filled` rows.

They should appear with:

- Lead: `D-0`
- Entry: `RUNNING MAX`
- Exit: `RUNNING MAX` or neutral text that does not imply TP behavior
- Current price: paper fill price unless market mark-to-market is added in a later task
- P&L: `0` until settlement

These rows are for performance visibility, not risk accounting. They should not affect `/api/risk` deployed capital unless a separate explicit metric is added later.

## Recent Orders Behavior

Recent Orders should include `paper_filled` rows as synthetic filled BUY orders.

They should be sorted with OMS orders by timestamp. Each row should carry enough metadata for the dashboard to render:

- `status = "filled"`
- `mode = "dry"`
- `signal_source = "running_max"`
- `lead_hours = 0`
- `lead_label = "D-0"`
- `simulated_fill_price = paper_fill_price`
- `synthetic = true`

## Trade Book Behavior

Trade Book should include `paper_filled` rows.

Unresolved rows should be `open`; settled rows should be `closed`. P&L fields should use settlement fields when available:

- `realized_pnl = net_pnl` when settled
- `unrealized_pnl = 0` when unresolved
- `total_pnl = realized_pnl + unrealized_pnl`

The summary counts and cost totals should include the synthetic D0 running-max rows so the dashboard can show performance alongside OMS dry activity. These rows remain clearly marked as synthetic/running-max.

## Error Handling

If D0 shadow tables do not exist, the overlay returns no synthetic rows and existing dashboard endpoints continue to work.

If optional fields are null, the overlay should use safe defaults:

- `paper_fill_price` fallback to `entry_price`
- `paper_fill_shares` fallback to `0`
- `paper_notional` fallback to `entry_price * paper_fill_shares`
- `quote_fetch_ts` fallback to `replay_ts`

## Non-Goals

- Do not insert D0 paper fills into `v2_orders` or `v2_positions`.
- Do not modify OMS, risk gates, execution, bankroll, or live routing.
- Do not make this paper overlay eligible for live orders. The later approved exact-D0 XGB running-max live sleeve is separate and governed by its own implementation/runbook docs.
- Do not settle unresolved rows using WU daily data in this dashboard-overlay task.
- Do not change the D0 shadow candidate generation rules.

## Testing

Add focused dashboard API tests that create `d0_shadow_candidates` with `paper_status = 'paper_filled'` and verify:

- `/api/positions` includes unresolved D0 running-max synthetic rows as open positions.
- `/api/orders` includes synthetic running-max rows as filled D0 orders.
- `/api/trades` includes synthetic running-max rows in Trade Book and summary totals.
- Missing D0 shadow tables do not break existing endpoints.
- Existing OMS dry rows still render unchanged.

Add static smoke coverage if the frontend needs a small rendering adjustment for synthetic or running-max rows.

## Self-Review

No placeholders remain. The design intentionally chooses dashboard overlay only and explicitly excludes writes to OMS/risk/execution tables. The field names are consistent with the current dashboard API additions: `entry_strategy`, `signal_source`, `lead`, and `lead_label`.
