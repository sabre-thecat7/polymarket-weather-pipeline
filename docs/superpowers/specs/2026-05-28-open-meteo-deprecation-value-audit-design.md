# Open-Meteo Deprecation And Value Audit Design

**Date:** 2026-05-28
**Status:** Draft spec pending final user review
**Scope:** Open-Meteo dependency mapping, cost reduction, kill switches, no-Open-Meteo shadow comparison, and staged deprecation. This spec does not remove live forecast inputs immediately.

## Problem

Open-Meteo is expensive relative to current trading performance. It is also not trusted for live D0 running-max execution, where resolver-aligned station observations should be preferred.

However, Open-Meteo is still deeply wired into the broader model pipeline:

- NWP forecast collection.
- Ensemble spread collection.
- Historical forecast/backfill scripts.
- ERA5/archive backfills.
- Atmospheric XGB features.
- International current/hourly proxy observations.

Removing it all at once could break OLS/XGB predictions, backtests, and model training. We need a controlled deprecation path that cuts non-critical usage first while collecting evidence on whether Open-Meteo features add profit.

## Goals

- Treat Open-Meteo as a cost center that must prove value.
- Keep Open-Meteo blocked from live D0 running-max order routing.
- Add kill switches for Open-Meteo collectors/features.
- Add recurring usage and value analytics.
- Create a no-Open-Meteo shadow comparison for D0/XGB and model performance.
- Reduce or pause non-critical paid Open-Meteo calls after METAR/IEM freshness is working.
- Preserve enough model functionality to avoid blind live trading.

## Non-Goals

- Do not immediately delete all Open-Meteo forecast collectors.
- Do not cancel the subscription solely through code changes.
- Do not switch live D0 to Open-Meteo proxy.
- Do not retrain the production XGB model in this spec.
- Do not remove historical data already stored in SQLite.

## Current Dependency Map

| Area | Dependency | Current Role | Removal Risk |
|---|---|---|---|
| D0 running max | Open-Meteo current/hourly obs | Proxy/shadow source | Low after METAR/IEM fast path |
| Forecast collector | Open-Meteo `/forecast` | Live NWP forecast rows in `nwp_forecasts` | High |
| XGB atmospheric features | Open-Meteo forecast fields | `shortwave`, `sunshine`, `precip_hours`, `wind_gust`, `ET0`, wind direction | Medium/high |
| Ensemble collector | Open-Meteo `/ensemble` | `ensemble_spread` for model confidence/sigma/sizing | Medium |
| Backfill NWP | Historical/previous-runs APIs | Training and backtest history | Medium |
| ERA5/archive | Archive API | Historical climatology/backfill | Medium |
| New-market research | Open-Meteo previous-runs/archive checks | Market onboarding support | Low/medium |

## Proposed Approach

Use staged deprecation rather than immediate removal.

### Phase 1: No Live D0 Dependency

Open-Meteo remains blocked from live D0 source routing. The D0 freshness spec supplies METAR fast path and batched IEM so Open-Meteo current obs is no longer needed for D0 trading.

### Phase 2: Usage Audit

Add a recurring Open-Meteo usage report.

Required fields:

| Field | Purpose |
|---|---|
| `endpoint_group` | forecast, ensemble, archive, previous-runs, current/hourly |
| `collector_or_script` | Identify caller |
| `calls_estimated` | Count API calls or raw responses |
| `rows_written` | Data produced |
| `cities` | Coverage |
| `models` | Forecast/ensemble models touched |
| `latest_fetch_ts` | Freshness |
| `live_dependency` | Whether live system currently needs it |
| `deprecation_status` | keep, shadow, pause, remove |

The report can estimate usage from raw response logs and collector rows. Exact provider billing is not required for the first version, but the report must separate runtime calls from offline backfill calls.

### Phase 3: Value Audit

Add recurring analytics to compare model behavior with and without Open-Meteo-only features.

Comparison sets:

| Set | Description |
|---|---|
| `current_model` | Existing OLS/XGB behavior |
| `no_ensemble` | Same forecasts, but `ensemble_spread=None` |
| `no_atmospheric` | XGB prediction with atmospheric auxiliary fields omitted/null |
| `no_open_meteo_proxy_obs` | D0 source report excluding Open-Meteo proxy obs |
| `station_only_d0` | D0 source candidates requiring WU/IEM/METAR |

Output metrics:

- PF.
- PnL.
- Count.
- Side.
- Lead.
- Edge bucket.
- Tier.
- City.
- Source.
- Difference versus current model.

### Phase 4: Kill Switches

Add explicit config flags for controlled deprecation.

| Flag | Default Initially | Purpose |
|---|---:|---|
| `V2_OPEN_METEO_CURRENT_OBS_ENABLED` | true until METAR/IEM fast path is green | Disable current/hourly proxy observations |
| `V2_OPEN_METEO_ENSEMBLE_ENABLED` | true | Pause ensemble collector |
| `V2_OPEN_METEO_FORECAST_ENABLED` | true | Emergency stop for live forecast collector |
| `V2_OPEN_METEO_ATMOSPHERIC_ENABLED` | true | Stop requesting/storing atmospheric extras |
| `V2_OPEN_METEO_BACKFILL_ENABLED` | true for manual scripts | Prevent accidental paid backfills |

The forecast collector flag should be treated as high-risk. Turning it off without replacement can stop forecast-driven signals.

### Phase 5: Decremental Removal

Removal order:

1. Disable Open-Meteo current/hourly proxy observations after METAR/IEM fast path is green.
2. Pause ensemble collector for a shadow window and compare PF/model deltas.
3. Stop atmospheric extras if no value is shown.
4. Keep core forecast collection until alternate forecast provider or no-Open-Meteo model path is ready.
5. Disable paid backfills by default; require explicit operator flag to run.

## Decision Rules

| Decision | Rule |
|---|---|
| Disable current/hourly proxy obs | METAR/IEM freshness is green for one day and D0 reports no live dependency on Open-Meteo |
| Pause ensemble collector | No-ensemble shadow shows no degradation over 7 clean days |
| Stop atmospheric extras | No-atmospheric shadow shows no degradation over 7-14 clean days |
| Downgrade subscription | Runtime usage fits lower tier and live PF does not depend on paid-only endpoints |
| Cancel subscription | No-Open-Meteo strategy can run live without forecast degradation or alternate forecast source is ready |

## Data Flow

1. Runtime collectors log Open-Meteo endpoint group, city, model, rows, and success/failure.
2. Signal generation logs current prediction and no-Open-Meteo comparison outputs where practical.
3. Recurring analytics groups PF/PnL by comparison set.
4. Operator reviews daily report before disabling any high-risk collector.

## Error Handling

| Failure | Behavior |
|---|---|
| Open-Meteo forecast disabled accidentally | Health/validate should warn that live forecast source is missing |
| Ensemble missing | Model predicts with `ensemble_spread=None` |
| Atmospheric fields missing | XGB receives null/NaN auxiliary fields; shadow report tracks deltas |
| Current obs disabled | D0 uses METAR/IEM/WU only |
| Backfill script run while disabled | Script exits with clear message unless explicit override is set |

## Testing

Add or update tests for:

- Kill switches correctly skip current obs, ensemble, atmospheric, and backfill calls.
- Forecast collector disabled state emits an operational warning.
- Signal engine can predict with `ensemble_spread=None`.
- XGB no-atmospheric comparison produces a prediction without crashing.
- Open-Meteo current obs remains rejected for live D0.
- Usage report groups calls by endpoint group and collector/script.
- Value report includes PF/PnL deltas for current versus no-Open-Meteo comparison sets.

## Rollout

1. Implement usage report and recurring analytics docs.
2. Add kill switches with safe defaults.
3. Add no-ensemble and no-atmospheric shadow comparison.
4. Keep production forecast collector enabled.
5. After D0 source freshness changes are green, disable Open-Meteo current/hourly proxy obs first.
6. Collect 7-14 clean days of value data.
7. Decide downgrade, pause additional collectors, or cancel.

## Success Criteria

- Open-Meteo is not needed for live D0 running-max routing.
- Operators can see all runtime and offline Open-Meteo dependencies.
- Operators can estimate Open-Meteo value by PF/PnL impact.
- Non-critical Open-Meteo usage can be disabled without breaking live D0.
- High-risk forecast dependencies are not removed without an explicit replacement or proven no-Open-Meteo path.

