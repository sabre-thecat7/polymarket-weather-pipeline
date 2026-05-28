# D0 Source Freshness And Rate Limit Design

**Date:** 2026-05-28
**Status:** Draft spec pending final user review
**Scope:** D0 running-max observation freshness, METAR/IEM polling, source-age visibility, and rate-limit control. D0 XGB remains live.

## Problem

D0 XGB now correctly blocks stale live observations with `d0_xgb_observed_age_stale_gt_15m`, but too many candidates are being rejected because fresh station observations are not consistently available within the 15-minute live gate.

The current station collector does too much in one 15-minute loop:

- Fetches METAR batch.
- Fetches IEM/ASOS per station for US cities.
- Fetches NWS latest per station for US cities.
- Fetches Open-Meteo hourly/current proxy observations for international cities.

Recent logs show IEM/ASOS `429 Too Many Requests`, while METAR is available from AviationWeather as a batch source and is not Open-Meteo. The design should keep D0 XGB strict and live, but improve freshness without hammering IEM.

## Goals

- Keep D0 XGB live.
- Keep the live D0 source gate strict:
  - allowed sources: `wu_intraday`, `iem_asos`, `metar`
  - freshness: `observed_max_age_min <= 15.0`
- Add a fast METAR path that keeps Redis D0 observations fresh without waiting for the full station collector.
- Batch IEM/ASOS by network/station set instead of requesting one station at a time.
- Add cooldowns and backoff for IEM/ASOS `429` responses.
- Keep NWS and Open-Meteo visible in reports but blocked for live D0 order routing.
- Add recurring freshness diagnostics so stale-source problems are visible before they hurt trading.

## Non-Goals

- Do not loosen the live D0 freshness gate.
- Do not re-enable Open-Meteo or NWS for live D0 orders.
- Do not change D0 XGB budgets, edge gates, TP behavior, or city allowlist.
- Do not remove Open-Meteo forecast/model dependencies in this spec; that is covered by the Open-Meteo deprecation spec.
- Do not force-close existing positions.

## Source Policy

| Source | Live D0 Use | Role |
|---|---:|---|
| `wu_intraday` | Yes, if fresh | Highest-priority resolver-aligned intraday source when present |
| `iem_asos` | Yes, if fresh | Preferred US/ASOS source, but must be batched and rate-limited |
| `metar` | Yes, if fresh | Primary freshness fallback and global fast path |
| `nws_latest` | No | Diagnostic/shadow only |
| `open_meteo_proxy` | No | Proxy/shadow only |
| missing/unknown | No | Reject with explicit reason |

## Proposed Architecture

### 1. METAR Fast Collector

Add a dedicated METAR freshness loop separate from the full station collector.

| What | Why | How |
|---|---|---|
| Poll METAR every 3 minutes | D0 needs faster freshness than the 15-minute full station cycle | Single batch request for all configured primary ICAO stations |
| Use AviationWeather API first | Small targeted request | `https://aviationweather.gov/api/data/metar?ids=<comma ICAO list>&format=json` |
| Use AviationWeather cache fallback | More resilient and lower load if API fails | Read `https://aviationweather.gov/data/cache/metars.cache.csv.gz` and filter configured stations locally |
| Single-thread request guard | Avoid being rate-limited | One active METAR request at a time, minimum 60 seconds between HTTP calls |
| Jitter and backoff | Avoid synchronized retry spikes | Add small jitter; exponential backoff on `429`, `5xx`, timeout |

The METAR fast collector should update the same Redis observation keys used by D0 signal generation: `pm:obs:{city}`. It should publish `station_sync` only for cities whose effective D0 observation changed.

### 2. Batched IEM/ASOS Collector

Replace per-station IEM calls with grouped calls.

| What | Why | How |
|---|---|---|
| Group by IEM network | IEM supports network/station grouping and rate-limits by IP | Request multiple stations per network where possible |
| Prefer one request per network | Reduces request count materially | Example: `TX_ASOS` request includes Dallas/Austin/Houston stations together |
| Add network cooldown | Prevent retry storms | On `429`, pause that network for 15-30 minutes |
| Remove aggressive retry behavior | Current retry loop amplifies rate-limit pressure | For IEM `429`, fail fast for that network and let METAR carry D0 |
| Keep IEM interval slower than METAR | IEM is confirmation/backfill, not the fast path | Run every 10-15 minutes |

IEM should continue to write durable rows to SQLite and Redis, but it should not be required for D0 freshness when fresh METAR exists.

### 3. Full Station Collector Scope

The existing station collector can remain responsible for durable station rows, NWS diagnostics, Open-Meteo proxy diagnostics, rollups, and general station history.

The full station collector should not be the only path that refreshes D0 Redis observation state.

### 4. Freshness Diagnostics

Add or extend recurring analytics with a D0 source freshness report.

Required fields:

| Field | Purpose |
|---|---|
| `city` | Identify blocked markets |
| `primary_station` | Map city to station |
| `latest_source` | Which source supplied latest obs |
| `observed_max_source` | Which source set running max |
| `latest_time_utc` | Timestamp of latest observation |
| `observed_max_age_min` | Source-age gate value |
| `fresh_le_15m` | Whether live D0 can route |
| `last_iem_status` | Show recent `429` or success |
| `last_metar_status` | Show recent success/error/fallback |
| `d0_reject_count_2h` | Link source freshness to skipped orders |

Alert rule:

- Warn if more than 40% of live D0 cities are stale `>15m` for 2 consecutive cycles.

## Data Flow

1. METAR fast collector fetches a batch response.
2. Collector parses only configured primary stations.
3. Collector updates Redis `pm:obs:{city}` with:
   - `latest_source=metar`
   - `observed_max_source=metar` when METAR sets or confirms the running max
   - `latest_time`
   - `latest_temp`
   - `max_so_far`
   - `observed_market_local_date`
4. Signal engine reads Redis obs metadata.
5. OMS applies strict D0 live source gate.
6. Dashboard and recurring analytics report accepted/rejected candidates by source and age.

## Error Handling

| Failure | Behavior |
|---|---|
| METAR API timeout | Try cache fallback |
| METAR API `429` | Back off and use cache fallback if available |
| METAR cache unavailable | Keep last Redis obs but let source-age gate reject stale entries |
| IEM `429` | Mark network cooldown, skip immediate retries |
| IEM network cooldown active | Do not call IEM for that network; rely on METAR |
| Bad timestamp | Do not route live D0; report as invalid age/source diagnostic |

## Testing

Add or update tests for:

- METAR batch parsing updates `pm:obs:{city}` with source `metar`.
- METAR fast path updates only configured stations.
- METAR fallback cache parser handles gzip cache rows.
- D0 source age is computed from latest observation timestamp.
- IEM batch request groups multiple stations by network.
- IEM `429` creates cooldown and suppresses immediate retry.
- D0 live gate still rejects stale METAR/IEM age `>15m`.
- Recurring freshness report shows stale city counts and recent reject reasons.

## Rollout

1. Add METAR fast collector behind an enabled-by-default config flag.
2. Add batched IEM path behind a config flag, keeping old path available for fallback during rollout.
3. Add freshness report and alert thresholds.
4. Run regression tests and D0 source tests.
5. Restart V2.
6. Run `/health`, `/validate`, and D0 XGB recurring analytics.
7. Watch the first 2-3 METAR cycles for:
   - lower `d0_xgb_observed_age_stale_gt_15m`
   - no METAR 429s
   - fewer IEM 429s
   - fresh accepted D0 candidates when market/edge criteria pass

## Success Criteria

- D0 XGB remains live.
- METAR Redis observations refresh every 3 minutes when upstream data changes.
- IEM `429` warnings materially decline.
- D0 stale-age rejection count declines relative to signal volume.
- No live D0 order routes with source outside `wu_intraday`, `iem_asos`, or `metar`.
- No live D0 order routes with `observed_max_age_min > 15.0`.

