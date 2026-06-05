# Polymarket Ops Commands

This is the source of truth for operator commands used by Claude and Codex skills.
Skills should point here instead of duplicating long, stale command lists.

Use concise summaries in this format:

| What | Why | How |
|---|---|---|

## Current Live Posture

| What | Why | How |
|---|---|---|
| D0 XGB running-max | Live for exact `lead_hours = 0` signals | Review with D0 XGB recurring analytics and `v2_orders` |
| D0 NO fixed TP | Live NO fixed TP is disabled | YES lotto fixed TP remains live; NO fixed TP labels are analytics/history only unless `V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED=true` |
| D1 YES lotto | Shadow-only; live BUYs paused by `V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED=False` | Review dry/shadow signals with `d1_yes_lotto_shadow_24h`; use live audit only on demand |
| Recurring analytics clean window | May 20 contains rollout and min-share fix residue | Prefer May 21 or May 22 for cleaner D0 XGB PF review |
| Minimum CLOB size | Live D0 XGB BUYs must submit at least 5 shares | Check `shares` and `posted_shares`, not only `size_usd / signal_price` |
| Observation quality | Source alignment to WU settlement must be measured separately from trading PF | Use `d0_observation_source_quality_daily`; keep Open-Meteo as proxy-sized unless source evidence improves |
| D0 source naming | NWS latest is not WU; WU daily is settlement | Keep `nws_latest`, `metar`, `iem_asos`, `wu_intraday`, and `open_meteo_proxy` separate in reports |
| D0 source freshness gate | Live D0 should stay strict while allowing the approved METAR pilot | BUYs require WU/IEM/METAR source; WU/IEM remain `observed_max_age_min <= 15`, METAR is allowed through `<=20`, and NWS/Open-Meteo remain blocked |
| Source collector status | Distinguish stale upstream data from broken polling | `metar_fast` reports METAR health; `iem_batch` reports IEM/ASOS health and cooldown/rate-limit state |
| D0 XGB full-size METAR 20m pilot | Confirms current live posture after June 5 update | Use `d0_xgb_live_24h`; D0 XGB ignores only the global drawdown throttle, keeps router haircuts and budgets, permits METAR source age `<=20m`, keeps IEM/WU `<=15m`, and keeps NWS/Open-Meteo blocked |
| V2 daily loss cap | Disabled while collecting clean live data | Dashboard `loss_cap_pct` should be `0.0`; review actual losses through PnL, PF, source, side, city, and concentration analytics |

## /health

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
pgrep -fl 'v2\.main|scheduler\.py'
launchctl list | rg 'com\.polymarket\.weather|com\.polymarket\.v2'
```

Expected:

| What | Why | How |
|---|---|---|
| Health status | System is safe to observe or trade | `Overall: GO` or only known non-trading warnings |
| Process count | Avoid duplicate live placers | Exactly one `v2.main` and one scheduler process |
| Collector freshness | D0 decisions need current weather and market state | Forecast, station, and market snapshots fresh |
| Live bankroll basis | Order sizing should use the clean `$1,600` deployment base | `bankroll_live >= 1600` and `drawdown_multiplier_live == 1.0` after reset |
| Daily loss cap | Disabled by design during the current data-collection window | `loss_cap_pct == 0.0` and no `daily_loss_cap` alert |
| D0 XGB posture | Live D0 XGB should be routable | No current CLOB, ghost, stale-source, or min-share blocker |

## /validate

Run:

```bash
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
uv run python -m scripts.run_recurring_analytics --name execution_validate_24h
```

Expected:

| What | Why | How |
|---|---|---|
| Execution verdict | Order lifecycle must be coherent | `VERDICT: PASS` or explicit investigated warnings |
| Orphans | Filled orders must have positions | 0 filled entry orders without positions |
| CLOB reconcile | DB position shares must match exchange order fills | `Discrepancies: 0` |
| API reconcile | DB holdings must match wallet Data API | `Discrepancies: 0` |
| Live bankroll order state | Sizing and D0 XGB order state must be safe before unattended trading | `green: true` in `scripts.report_live_bankroll_state` output |
| Reject attribution | Live misses need clear reasons | No unexplained D0 XGB or D1 YES lotto reject cluster |

## /edge-analysis

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily
uv run python -m scripts.run_recurring_analytics --name d0_xgb_wallet_strategy_layer_daily
uv run python -m scripts.run_recurring_analytics --name strategy_performance_daily
uv run python -m scripts.run_recurring_analytics --name d0_xgb_concentration_24h
uv run python -m scripts.run_recurring_analytics --name d0_xgb_strategy_router_daily
uv run python -m scripts.run_recurring_analytics --name d0_xgb_timestamp_alignment_daily
uv run python -m scripts.run_recurring_analytics --name d0_observation_source_quality_daily
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_daily
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h
uv run python -m scripts.run_recurring_analytics --name fee_spend_daily
uv run python -m scripts.run_recurring_analytics --name xgb_ols_weekly
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
uv run python -m scripts.report_d0_xgb_tp_vs_hold --mode live --hours 48 --format json
uv run python -m scripts.report_d0_xgb_timestamp_alignment --days 60 --format md
uv run python -m scripts.report_d0_observation_source_quality --days 60 --format md
uv run python -m scripts.agents.edge_analysis --json
```

Optional D1 YES live audit only:

```bash
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h
```

Interpretation rules:

| What | Why | How |
|---|---|---|
| D0 XGB live PF | This is the live D0 strategy being evaluated | Use `scripts.report_d0_xgb_running_max_metrics`, not legacy `order_log` alone |
| D0 XGB TP vs hold | Fixed-harvest exits need evidence versus the no-TP baseline | Use `d0_xgb_tp_vs_hold_daily`; compare actual TP PnL, filled TP exits, fixed TP simulation, and closed-row hold baseline by side, source, tier, edge bucket, and city |
| D0 XGB wallet strategy layer | Shows whether wallet-learned strategy patterns improve D0 XGB selection without copying wallets | Use `d0_xgb_wallet_strategy_layer_daily`; treat only signal-time labels as no-lookahead evidence and keep live `strict` disabled unless `wallet_pattern_strong` beats model-only with `wallet_pattern_store_status=ready` |
| Strategy PnL/PF | Operators need one compact scoreboard for active XGB D0 fixed TP and legacy OLS D1/D2 cohorts | Use `strategy_performance_daily`; review PnL and PF by strategy, side, price tier, edge bucket, and city before allocation changes |
| D0 XGB concentration | Shows whether open losses are repeated city/side/date exposure or broad model failure | Use `scripts.report_d0_xgb_concentration`; it is analysis-only and must not be treated as a live guard until separately approved |
| D0 XGB strategy router | Shows whether the live D0 XGB sizing/router labels improve realized and MTM PF/PnL | Use `d0_xgb_strategy_router_daily` with `strategy_performance_daily`, `d0_xgb_concentration_24h`, and `d0_xgb_tp_vs_hold_daily` before changing D0 XGB sizing again; router report uses price tier, not city/allocation tier |
| D0 XGB timestamp/source alignment | Shows whether live fills match the exact signal-time evidence or only the latest-key shadow looks good | Use `scripts.report_d0_xgb_timestamp_alignment`; compare `latest_key_shadow`, `linked_signal_time`, and `live_fill` |
| D0 observation source quality | Shows whether NWS, METAR, IEM/ASOS, WU intraday, and Open-Meteo are aligned to WU settlement | Use `scripts.report_d0_observation_source_quality`; this is source reliability, not trading PF |
| D0 source freshness | Shows the current Redis observed-source mix, source age, and stale alert state | Use `d0_source_freshness_daily`; cross-check D0 live reports and collector logs before source-gate changes |
| D0 collector health | Shows whether fresh-source misses are polling/runtime or upstream cadence | In `d0_source_freshness_*`, inspect `collector_status.metar_fast.status` and `collector_status.iem_batch.status`; `ok` means the collector ran, `empty` means no usable rows, `cooldown` means IEM rate-limit/cooldown, and `error` means fetch/store failure |
| Shadow 30m opportunity | Shows allowed-source rejects that were close to fresh but outside source policy | Use `shadow_30m_candidate_count`, `source_age_policy_bucket_counts`, `accepted_metar_15_20_live_policy_count`, `metar_15_20m_live_count`, `metar_20_30m_shadow_count`, and `iem_asos_15_30m_count`. `metar_15_30m_count` is total METAR 15-30m population, not shadow-only. METAR `15-20m` is live policy; METAR `>20m` and IEM/WU `>15m` are shadow only |
| Redis-vs-DB freshness | Detects stale Redis source selection when DB has fresh METAR/IEM | Run `uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h`; green requires `redis_stale_but_db_fresh_count == 0` before interpreting stale-source rejects as true station cadence |
| D1 YES shadow PF/PnL | Live D1 YES BUYs are paused, but dry/shadow signals still need measurement | Use `d1_yes_lotto_shadow_24h` for PF/PnL, source split, fill simulation, and city concentration |
| D1 YES live audit | Live command is not the daily active sleeve | Run `d1_yes_lotto_live_24h` only on demand to confirm legacy fills/cancels and no unexpected live BUY activity |
| Fee spend | Shows estimated CLOB fee drag from local v2 fills | Use `fee_spend_daily`; treat classified maker/taker fee as role-confirmed and keep unknown roles in `unknown_conservative_fee`, not actual fee |
| Clean window | May 20 includes rollout residue | Prefer May 21 or May 22 before drawing PF conclusions |
| Segment conclusions | Avoid overreacting to small samples | Require resolved-date and closed-position counts before kill/enable decisions |
| Legacy edge script | Useful background, not current D0 XGB truth | Treat `scripts.agents.edge_analysis` as broad context unless updated to current live tables |
| Side/source slices | PF can differ sharply by side and source | Split by YES/NO, edge bucket, city, tier, source, and observation freshness |
| Source recommendation | Live D0 XGB should use only fresh observed running-max evidence | `WU intraday` if fresh and wired, otherwise `IEM/ASOS` or `METAR`. Live D0 XGB should reject `NWS latest`, `Open-Meteo proxy`, unknown source, missing source, IEM/WU age `>15m`, and METAR age `>20m`; keep blocked sources in analytics/shadow. |

Optional fixed-TP live SELL verification:

```bash
uv run python -m scripts.verify_fixed_tp_live_sell --position-id <v2_position_id>
uv run python -m scripts.verify_fixed_tp_live_sell --position-id <v2_position_id> --max-shares 5 --execute --confirm LIVE_FIXED_TP_SELL
```

| What | Why | How |
|---|---|---|
| Dry-run quote | Verify the executable exit quote without routing a SELL | Run without flags; this is the default |
| Live verification SELL | Prove a tracked Polymarket SELL appears for one open live fixed-TP position | Run only with `--execute --confirm LIVE_FIXED_TP_SELL`; script caps the SELL at 5 shares |

## /post-reset

Run:

```bash
uv run python -m scripts.post_restart_recover
uv run python -m scripts.post_restart_gate --json
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.validate_v2_collectors --hours 48 --check
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2 --json
```

Escalate when:

| What | Why | How |
|---|---|---|
| Duplicate v2 | Could place duplicate or stale live orders | More than one `v2.main` PID |
| Fill mismatch | DB risk is wrong | Any unresolved `reconcile_live` discrepancy |
| Live bankroll epoch | Live sizing must use the intended reset point | `live_bankroll_epoch_configured: true`, expected reset timestamp, and `green: true` |
| No signals | Model or collector loop may be stuck | No fresh `v2_signals` after first cycle |
| D0 XGB min-share rejects | Live sizing floor is broken | Fresh `below_min_shares` after restart |
| CLOB/API block | Model can fire but placement cannot clear | Fresh 403, auth, region, or unavailable-market rejects |

## /new-market

Use this checklist before enabling a city:

| What | Why | How |
|---|---|---|
| Polymarket resolver match | Buckets resolve against a specific city/station/date | Confirm market city, local timezone, unit, and resolver source |
| WU daily and intraday | WU is the settlement anchor where available | Probe WU station/country code and daily row availability |
| Running-max source | D0 live needs fresh observed state | Validate WU intraday, then METAR/IEM, then Open-Meteo proxy with label |
| NWP coverage | D1/D2 and remaining-day D0 need forecast context | Confirm Open-Meteo/NWP model availability and backfill |
| Analytics handoff | New city should not trade blind | Add recurring slices for city, tier, lead, side, edge bucket, source, PF, and reject reasons |
