# Recurring Analytics

Purpose: one source of truth for repeatable analytics, frequency, commands, output paths, and action thresholds. Do not create a new analytics script until this page proves no canonical script already covers the question.

## Report Store

New recurring outputs go under `reports/recurring/`.

| Path | Meaning |
|---|---|
| `reports/recurring/<cadence>/<report_name>/<YYYYMMDD_HHMMSS>.<ext>` | Timestamped immutable report output |
| `reports/recurring/latest/<report_name>.<ext>` | Stable latest successful report for operator/dashboard links; failed runs keep timestamped output but do not replace latest |
| `reports/recurring/index.jsonl` | Manifest of every run with command, status, output path, latest path, duration, and git SHA |

Existing flat files under `reports/` are legacy/ad hoc artifacts unless a current doc points to them.

## Canonical Commands

Operator command bundles for `/health`, `/validate`, `/edge-analysis`, `/post-reset`, and `/new-market`
live in `docs/OPS_COMMANDS.md`. Use that file for the exact command sequence before
inventing a one-off terminal checklist.

May 20 has D0 XGB rollout and min-share fix residue. Prefer May 21 or May 22 for the
first cleaner post-change D0 XGB PF review.

| Frequency | Report | Command | Output | Green / Action |
|---|---|---|---|---|
| Event-driven after restart or D0 XGB issue | D0 XGB order health | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_2h` | `reports/recurring/event/d0_xgb_live_2h/` | No hash-only blockers, no sent-without-CLOB rows, no ghost-blocked duplicate/opposing rows, `below_min_shares_count == 0`, and `accepted_below_min_share_count == 0` |
| Event-driven after source or collector issue | D0 source freshness snapshot | `uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h` | `reports/recurring/event/d0_source_freshness_2h/` | Report green requires unhealthy source pct at or under 40%, stale `>15m` cities at or under 40%, and `redis_stale_but_db_fresh_count == 0`; unhealthy includes stale, unknown, and invalid/future ages. Full source gate review also cross-checks `d0_xgb_live_2h` for no accepted D0 XGB live orders outside WU/IEM/METAR and collector logs for no repeated IEM 429 cluster blocking fresh US obs |
| Daily | D0 XGB live PF-max review | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h` | `reports/recurring/daily/d0_xgb_live_24h/` | PF >= 1.5, zero accepted NWS/Open-Meteo/unknown-source live D0 XGB, zero accepted source age `>15m`, zero accepted `5-10%` edge D0 XGB, `below_min_shares_count == 0`, `accepted_below_min_share_count == 0`, source freshness healthy |
| Daily | D0 XGB TP vs hold | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily` | `reports/recurring/daily/d0_xgb_tp_vs_hold_daily/` and paired JSON under `reports/recurring/daily/d0_xgb_tp_vs_hold_daily_json/` | Compare fixed-harvest TP against no-TP hold baseline by side, source, city, edge bucket, and tier; green requires `live_fixed_tp_triggered_no_clob_sell_count == 0` for positions with at least 5 shares, `live_fixed_tp_blocked_count == 0` except explicit sub-5-share rows, `live_fixed_tp_blocked_missing_token_count == 0`, `live_fixed_tp_blocked_price_above_max_count == 0`, `live_fixed_tp_blocked_execution_gate_count == 0`, `live_fixed_tp_blocked_missing_bid_count == 0`, `live_fixed_tp_blocked_clob_not_visible_count == 0`, `live_fixed_tp_blocked_clob_status_count == 0`, `live_fixed_tp_blocked_unknown_count == 0`, and no `TP_TRACKED` rows older than one monitor cycle after trigger; action if fixed TP PF < hold PF for 2 clean days with enough closed hold rows, or if NWS/Open-Meteo live TP events appear. NO fixed TP is disabled for live execution; investigate if new live NO positions receive `d0_xgb_no_fixed_tp` or if live NO fixed-harvest SELL orders appear after this change |
| Daily | D0 XGB wallet strategy layer | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_wallet_strategy_layer_daily` | `reports/recurring/daily/d0_xgb_wallet_strategy_layer_daily/` and paired JSON under `reports/recurring/daily/d0_xgb_wallet_strategy_layer_daily_json/` | pattern learning, not copy trading; use the primary signal-time wallet labels for PF/PnL decisions; use the current-aggregate section only as research context; action if `wallet_pattern_store_status` is not `ready` |
| Daily | Strategy performance PnL/PF | `uv run python -m scripts.run_recurring_analytics --name strategy_performance_daily` | `reports/recurring/daily/strategy_performance_daily/` and paired JSON under `reports/recurring/daily/strategy_performance_daily_json/` | One-page live strategy scoreboard for `XGB D0 fixed TP`, `OLS D1`, and `OLS D2`; review PnL and PF by strategy, side, price tier, edge bucket, and city before changing allocation or TP policy |
| Daily | D0 XGB city/side concentration benchmark | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_concentration_24h` | `reports/recurring/daily/d0_xgb_concentration_24h/` | Review city/side/date open cost, open MTM, near-zero count, MTM PF, and analysis-only guard benchmarks before any live concentration cap change |
| Daily | D0 XGB strategy-router review | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_strategy_router_daily` | `reports/recurring/daily/d0_xgb_strategy_router_daily/` and paired JSON under `reports/recurring/daily/d0_xgb_strategy_router_daily_json/` | Review realized and MTM PF/PnL by router label, side, source, price tier, edge bucket, local hour, hours-to-peak, city, and TP state; green requires new D0 XGB live orders to have non-missing router labels and MTM PF improvement without materially reducing order count |
| Daily after WU settlements update | D0 XGB timestamp/source alignment | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_timestamp_alignment_daily` | `reports/recurring/daily/d0_xgb_timestamp_alignment_daily/` and paired JSON under `reports/recurring/daily/d0_xgb_timestamp_alignment_daily_json/` | Compare latest-key shadow, linked signal-time, and live fill PF by side, edge bucket, tier, city, local hour, hours-to-peak, observed source, source age, and slippage before changing D0 XGB gates |
| Daily after WU settlements update | D0 observation source quality | `uv run python -m scripts.run_recurring_analytics --name d0_observation_source_quality_daily` | `reports/recurring/daily/d0_observation_source_quality_daily/` and paired JSON under `reports/recurring/daily/d0_observation_source_quality_daily_json/` | Compare WU intraday, METAR, IEM/ASOS, NWS latest, and Open-Meteo proxy running max against WU daily settlement by city-local market date; use this for source policy evidence, not trading PF |
| Daily | D0 source freshness snapshot | `uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_daily` | `reports/recurring/daily/d0_source_freshness_daily/` and paired JSON under `reports/recurring/daily/d0_source_freshness_daily_json/` | Report green requires unhealthy source pct at or under 40%, stale `>15m` cities at or under 40%, and `redis_stale_but_db_fresh_count == 0`; unhealthy includes stale, unknown, and invalid/future ages. Full source gate review also cross-checks `d0_xgb_live_24h` for no accepted D0 XGB live orders outside WU/IEM/METAR and collector logs for no repeated IEM 429 cluster blocking fresh US obs |
| Daily | D1 YES lotto shadow review | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h` | `reports/recurring/daily/d1_yes_lotto_shadow_24h/` | Dry/shadow PF/PnL, source split, fill simulation, and city concentration reviewed while live BUYs are paused |
| On demand | D1 YES lotto live audit | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h` | `reports/recurring/event/d1_yes_lotto_live_24h/` | Live audit only; confirm any legacy fills/cancels and verify live D1 YES BUYs remain paused |
| Daily and after bankroll/order incidents | Live bankroll and order-state health | `uv run python -m scripts.run_recurring_analytics --name live_bankroll_order_state` | `reports/recurring/daily/live_bankroll_order_state/` | `bankroll_live >= 1600`, `drawdown_multiplier_live == 1.0`, no D0 XGB hash-only blockers, no sent-without-CLOB rows, and no `below_min_shares` rejects |
| Daily | Fee spend review | `uv run python -m scripts.run_recurring_analytics --name fee_spend_daily` | `reports/recurring/daily/fee_spend_daily/` and paired JSON under `reports/recurring/daily/fee_spend_daily_json/` | Read-only v2 fill fee estimate; classify CLOB maker/taker roles when trades are available and keep unknown-role fills in `unknown_conservative_fee`, not classified actual fee |
| Daily | Execution validation | `uv run python -m scripts.run_recurring_analytics --name execution_validate_24h` | `reports/recurring/daily/execution_validate_24h/` | No policy violations, no unexplained dry/live gaps, reject reasons understood |
| Daily | Wallet intelligence | `uv run python -m scripts.run_recurring_analytics --name wallet_intelligence_daily` | `reports/recurring/daily/wallet_intelligence_daily/` | Research-only wallet behavior reviewed; no direct routing changes |
| Weekly | NO gate analytics | `uv run python -m scripts.run_recurring_analytics --name no_gate_analytics` | `reports/recurring/weekly/no_gate_analytics/` | D1/D2 NO PF, rejected-policy replay, and XGB shadow coverage reviewed |
| Weekly | OLS vs XGB all-lead review | `uv run python -m scripts.run_recurring_analytics --name xgb_ols_weekly` | `reports/recurring/weekly/xgb_ols_weekly/` | Matched-key, additive-only, Brier, lead, side, tier, and edge bucket reviewed |
| Monthly | Report/catalog cleanup | `uv run python -m scripts.run_recurring_analytics --list` plus script/report inventory | `reports/recurring/monthly/` after cleanup runner exists | Retire stale ad hoc scripts only after refs/tests/runtime checks |

## Rules

- Prefer extending a canonical report over creating a new script.
- Every recurring report must have a stable command, output path, frequency, and decision use.
- Live-routing changes require D0/D1/D2 segment evidence and a separate implementation plan.
- Research-only reports must not route orders, change OMS/risk, mutate live DB rows, or restart services.
- During the live data-collection window, V2 daily loss-cap blocking is disabled. Use recurring PnL, PF, concentration, source, side, city, and edge-bucket reports for review instead of the old daily-loss hard stop.
- `strategy_performance_daily` is the daily executive scoreboard for strategy PnL/PF. Use `d0_xgb_tp_vs_hold_daily`, `d0_xgb_concentration_24h`, and `no_gate_analytics` for deeper root-cause slices.
- `d0_xgb_strategy_router_daily` is the live sizing/router scoreboard. Use it with `strategy_performance_daily`, `d0_xgb_concentration_24h`, and `d0_xgb_tp_vs_hold_daily` before changing D0 XGB sizing again.
- NWS latest is not WU. WU daily is the settlement label. NWS latest is an intraday observation fallback and must be reviewed as its own source.
- D0 running-max live routing posture: D0 XGB remains live, but live BUYs require `observed_max_source` in `wu_intraday`, `iem_asos`, or `metar`, and `observed_max_age_min <= 15.0`. NWS latest and Open-Meteo proxy remain shadow/analytics only.
- `d0_xgb_timestamp_alignment_daily` is for leakage/order-time matching. `d0_observation_source_quality_daily` is for observation source alignment to settlement. Do not use either one alone as approval for live-routing changes.
- `d0_xgb_tp_vs_hold_daily` must not drive a TP policy change from PF alone unless the compared slice has at least 20 closed hold-baseline rows or a separate plan approves a smaller sample.
- `fee_spend_daily` is analysis-only. Unknown CLOB role rows must stay in `unknown_conservative_fee`; do not treat them as classified actual fee spend until CLOB role data is available.
