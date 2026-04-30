# V3 Phase 0 Contract Freeze

> Status: Phase 0 contract freeze
> Snapshot: `reports/v3_contract_snapshot_20260430_055713.json`
> Snapshot generated: 2026-04-30T05:57:13Z
> runtime impact none: this document changes no V2 behavior, routing, sizing, Redis state, SQLite DB, CLOB interaction, launchd service, script, or test.

## Operating Posture

V2 remains the live production path. V2 remains live production. V3 is a parallel planning, replay, and shadow architecture until it passes explicit replay, parity, recovery, governance, and canary gates.

This section is the live product contract. Current V2 production contract from the snapshot:

| Field | Frozen value |
|---|---|
| Market key | `polymarket.weather.highest_temperature` |
| Resolver role | `wu_daily` labels resolved maximum temperature outcomes |
| V2 trade mode | `dry` |
| Dry epoch date | `2026-04-07` |
| Live order placement gate | `V2_LIVE_ORDER_PLACEMENT_ENABLED=false` |
| Live max lead hours | `36` |
| Live city count | `16` |
| XGB live pilot gate | `V2_XGB_LIVE_PILOT_ENABLED=true` |

Live roster and allocations are frozen as: Beijing `0.08`, Chengdu `0.05`, Chicago `0.04`, Chongqing `0.11`, Dallas `0.04`, Guangzhou `0.02`, Istanbul `0.12`, Kuala Lumpur `0.02`, Lagos `0.02`, Moscow `0.07`, Shanghai `0.06`, Shenzhen `0.07`, Singapore `0.10`, Taipei `0.08`, Tokyo `0.06`, Toronto `0.06`.

Probation cities are Guangzhou, Kuala Lumpur, and Lagos. The snapshot shows no probation-ready cities.

## Source Roles And Prohibited Uses

This section freezes source roles/prohibited uses.

| Source | Contract role | Prohibited use |
|---|---|---|
| WU daily labels | Resolver and final label source for maximum temperature outcomes | Live feature input, cutoff-time predictor, or substitute forecast source |
| METAR/stations | D0 observation and nowcast context | Final resolver without an explicit label policy |
| Open-Meteo/NWP | Forecast inputs and baseline model inputs | Post-cutoff leakage or resolved-label shortcut |
| Polymarket Gamma/CLOB | Market identity, books, executable prices, order/fill/wallet truth | Treating terminal prices as entry prices |

WU daily labels are resolver/label truth only. They must not become live model features.

## Durable Storage Contract

V2 currently uses SQLite split DBs plus Redis hot state. V3 targets Postgres later, but Postgres is an approval phase, not a Phase 0 dependency or runtime change.

This section is the SQLite split DB tier contract. Current SQLite tier paths from the snapshot:

| Tier | Path | Required tables | Optional tables |
|---|---|---|---|
| `market` | `/Users/sabre/polymarket/data/market_ts.db` | `bbo_history`, `collector_log`, `market_snapshots`, `raw_responses` | none |
| `trading` | `/Users/sabre/polymarket/data/trading.db` | `backtest_results`, `bucket_calibration_state`, `calibration_state`, `data_quality_log`, `exits`, `live_equity_log`, `order_log`, `positions`, `redemption_log`, `spread_log`, `v2_fills`, `v2_orders`, `v2_positions`, `v2_signals`, `xgb_calibration_state`, `xgb_signal_log` | `xgb_backtest_results` |
| `weather` | `/Users/sabre/polymarket/data/weather.db` | `ensemble_forecasts`, `model_calibration`, `nwp_forecasts`, `nws_daily`, `station_daily`, `station_obs_hourly`, `wu_daily` | none |

Contract rules:

- SQLite is the current durable V2 store and the early V3 replay/fallback source.
- Postgres cutover requires schema proof, migrations, idempotent backfill, transaction policy, backup/restore drills, rollback plan, and read/replay/report parity.
- No V3 Phase 0 work writes existing SQLite databases.
- CLOB remains external truth for live orders, fills, positions, and wallet; the local DB is the reconciled ledger.

## Redis Hot-Cache Contract

This section is the Redis hot-cache contract.

Current V2 Redis URL is `redis://localhost:6379/0`. Redis is hot/cache/event state, not canonical durable truth.

Current key families:

- Keys: `pm:depth:{token_id}`, `pm:ensemble:{city}:{date}`, `pm:forecasts:{city}:{date}`, `pm:v2:heartbeat`, `pm:market:{city}:{date}`, `pm:model:{city}`, `pm:model_audit:{city}`, `pm:morning_reval:{city}:{date}`, `pm:obs:{city}`, `pm:positions:open`, `pm:prices:{token_id}`, `pm:resolved:{condition_id}`, `pm:risk:state`, `pm:signals:v2`, `pm:tokens:{city}:{date}`, `pm:tokens:active`.
- Streams: `pm:stream:book:{token_id}`, `pm:stream:ensemble:{city}`, `pm:stream:forecast:{city}`, `pm:stream:hrrr:{city}`, `pm:stream:market:{city}:{date}`, `pm:stream:model:{city}`, `pm:stream:station:{city}`.
- TTLs: `TTL_DEPTH=120`, `TTL_ENSEMBLE=7200`, `TTL_FORECASTS=28800`, `TTL_MARKET=300`, `TTL_OBS=3600`, `TTL_PRICES=900`.
- Stream max length: `10000`.

V3 hot-cache keys must use the `pm:v3:*` namespace. V2 keys remain `pm:*` until an approved V3 adapter proves parity and V2 retirement is approved.

## V2 OMS And Exchange Boundary

This section freezes the V2 OMS/exchange boundary.

V2 order states are `new`, `sent`, `acked`, `partial`, `filled`, `resolved`, `rejected`, and `cancelled`.

Frozen OMS boundaries are:

- `on_signal`
- `revalidate_open_orders`
- `submit_position_exit`

Frozen exchange boundaries are:

- `_live_order_placement_enabled`
- `round_to_tick`

Live gate envs in the snapshot are `V2_LIVE_ORDER_PLACEMENT_ENABLED=false`, `V2_TINY_LIVE_MAX_ORDERS=0`, `V2_TINY_LIVE_MAX_NOTIONAL_USD=0.0`, and `V2_XGB_LIVE_PILOT_ENABLED=true`.

V3 must begin by emitting typed order intents in the V2 OMS vocabulary. It does not rewrite the OMS or directly bypass V2 exchange gates in Phase 0.

## Model Registry Stance

This section records the current model registry stance.

OLS is the primary production model family for current Polymarket entries. XGB is shadow unless a same-key economics and governance process explicitly promotes a slice.

Snapshot registry entries:

| Exchange | Region | Model | Variant | Role | Leads | Predict function |
|---|---|---|---|---|---|---|
| `kalshi` | `US` | `ols` | `ols_nws` | `disabled` | `0`, `24`, `48` | `predict` |
| `kalshi` | `US` | `xgb` | `xgb_nws` | `disabled` | `0`, `24`, `48` | `predict_xgb` |
| `polymarket` | `INTL` | `ols` | `ols_base` | `primary` | `0`, `24`, `48` | `predict` |
| `polymarket` | `INTL` | `xgb` | `xgb_base` | `shadow` | `0`, `24`, `48` | `predict_xgb` |
| `polymarket` | `US` | `ols` | `ols_base` | `primary` | `0`, `24`, `48` | `predict` |
| `polymarket` | `US` | `xgb` | `xgb_base` | `shadow` | `0`, `24`, `48` | `predict_xgb` |

Model promotion must compare identical market key, city/entity, market date, bucket, side, lead, resolver, cutoff policy, calibration version, and decision policy. Thin samples report insufficient data rather than success.

## Lineage Tables

The current lineage contract is scoped to market key `polymarket.weather.highest_temperature`.

Frozen model lineage tables:

- `model_market_specs`
- `model_entity_profiles`
- `model_feature_specs`
- `model_training_runs`
- `model_versions`
- `model_calibration_versions`
- `model_evaluation_runs`
- `model_evaluation_slices`

MLflow may be added later for experiment params, metrics, artifacts, and plots, but the internal registry remains the trading audit ledger for market, model, calibration, evaluation, and promotion truth.

## Evidence And Source Docs

This section lists evidence/source docs.

The machine-readable snapshot path is `reports/v3_contract_snapshot_20260430_055713.json`.

The snapshot lists these source documents as evidence:

- `docs/ARCHITECTURE_V2.md`
- `docs/ARCHITECTURE_V3.md`
- `docs/REFACTOR_GUIDE.md`
- `docs/V3_PHASE0_IMPLEMENTATION_PLAN.md`
- `docs/V3_HOT_CACHE_CONTRACT.md`
- `docs/V3_POSTGRES_APPROVAL.md`
- `docs/V3_RESILIENCE_RUNBOOK.md`
- `docs/V3_MODEL_GOVERNANCE.md`
- `docs/V3_TRAINING_BACKTEST_PLAN.md`
- `docs/STORIES.md`
- `docs/TODO.md`

Phase 0 evidence lives under `reports/`. This freeze document is the human-readable counterpart to the machine-readable snapshot above.

## Open Questions For Phase 1

These are open questions for Phase 1.

- What is the first minimal V3 adapter boundary: read-only replay over SQLite, Redis mirror inspection, or both together?
- Which concrete same-key replay slice proves V3 can explain V2 decisions before claiming improvement?
- What is the first typed `MarketDecision` fixture set and how is it compared with existing `v2_signals` and `v2_orders`?
- Which Redis key families need typed codecs first for shadow parity?
- What backup and restore evidence is required before any Postgres read cutover work starts?
- What model registry rows are authoritative today versus reports-only evidence?

## Explicit Non-Goals

These are explicit non-goals.

- Do not change live V2 trading behavior.
- Do not change OMS behavior.
- Do not connect to CLOB.
- Do not place, cancel, or reconcile live orders from V3.
- Do not require Redis or Valkey to be running.
- Do not write to existing SQLite databases.
- Do not create Postgres schemas.
- Do not add MLflow.
- Do not train models.
- Do not create `weather_quant/`.
- Do not migrate data or modify files under `data/`.
