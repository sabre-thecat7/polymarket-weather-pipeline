# D0 Source Freshness Strict Gate Completion Design

**Date:** 2026-06-03
**Status:** Approved design
**Scope:** D0 XGB observation freshness, collector status visibility, source-age opportunity analysis, and strict live source gate verification.

## Summary

D0 XGB should remain live with the hard live freshness rule:

- source must be one of `wu_intraday`, `iem_asos`, or `metar`;
- `observed_max_age_min <= 15.0`;
- `nws_latest`, `open_meteo_proxy`, missing source, unknown source, invalid age, and stale age remain blocked.

The Redis source-selection bug is fixed. The current issue is that many D0 candidates are rejected because real selected observations are older than 15 minutes. That can happen for two reasons:

1. the collector did not catch the newest upstream observation quickly enough;
2. the upstream source itself did not publish a new observation inside the 15-minute live gate.

This update completes the freshness pipeline by proving which reason is happening, not by loosening the live gate.

## Goals

- Keep D0 XGB live.
- Keep the live `<=15m` source-age gate unchanged.
- Prove whether METAR fast polling and IEM batching are running as expected.
- Make collector status visible in recurring analytics.
- Add source-age opportunity buckets that show what would have happened under a shadow `<=30m` source-age window.
- Keep all `<=30m` analysis shadow-only until it has PF/PnL evidence.
- Keep NWS and Open-Meteo blocked for live D0 routing.

## Non-Goals

- Do not loosen live D0 XGB source age above 15 minutes.
- Do not make `metar <=30m` live.
- Do not re-enable NWS or Open-Meteo for live D0.
- Do not change D0 XGB sizing, city roster, edge gates, TP policy, wallet mode, or bankroll settings.
- Do not remove Open-Meteo dependencies in this change.
- Do not force-close existing positions.

## Current State

Already implemented:

- `v2/collectors/metar_fast.py` exists and is wired through `collector_metar_fast`.
- `v2/collectors/iem_batch.py` exists and batches IEM/ASOS by network with cooldown handling.
- `v2/collectors/station.py` preserves source-specific Redis running-max state.
- `scripts/report_d0_source_freshness.py` reports Redis-vs-DB freshness mismatches.
- Live routing already blocks stale `>15m`, NWS, Open-Meteo, missing, and unknown sources.

Missing or incomplete:

- The source freshness report does not clearly show whether the METAR fast collector itself is recently healthy.
- The report does not show IEM batch network status or cooldown status.
- The report does not separate `15-30m` source-age opportunities from truly stale `>30m` rows.
- D0 live order analytics do not clearly show how many rejected candidates would have passed a shadow source-specific `<=30m` gate.

## Source Policy

Live D0 XGB source policy stays:

| Source | Live D0 Use | Reason |
|---|---:|---|
| `wu_intraday` | Yes if `<=15m` | Highest priority if explicitly available |
| `iem_asos` | Yes if `<=15m` | Preferred station source when fresh |
| `metar` | Yes if `<=15m` | Global station fallback when fresh |
| `nws_latest` | No | Diagnostic/shadow only |
| `open_meteo_proxy` | No | Proxy/shadow only |
| missing/unknown | No | Reject with explicit reason |

Shadow analysis may evaluate:

| Shadow Bucket | Meaning | Live Impact |
|---|---|---|
| `fresh_le_15m` | Current live-eligible source age | Can route live |
| `near_fresh_15_30m` | Source is slightly outside current live gate | Report only |
| `stale_gt_30m` | Source is too old for D0 running-max trading | Report only |

## Design

### Collector Status Telemetry

Add a small shared status writer for D0 source collectors.

Each METAR fast cycle should write a Redis hash such as:

`pm:d0_source_collector_status:metar_fast`

Required fields:

| Field | Meaning |
|---|---|
| `collector` | `metar_fast` |
| `last_cycle_ts_utc` | When the cycle finished |
| `last_success_ts_utc` | Last cycle with at least one city updated |
| `status` | `ok`, `empty`, or error category |
| `payload_source` | `api`, `cache`, `backoff_cache`, or `cache_fallback` |
| `payload_status` | Upstream status from the fetch path |
| `cities_attempted` | Number of configured cities |
| `cities_succeeded` | Number of cities with parsed records |
| `rows_inserted` | Durable rows inserted |
| `duration_s` | Cycle duration |
| `last_message` | Short human-readable summary |

The station collector should write an IEM batch Redis hash:

`pm:d0_source_collector_status:iem_batch`

Required fields:

| Field | Meaning |
|---|---|
| `collector` | `iem_batch` |
| `last_cycle_ts_utc` | When the station cycle attempted IEM batch |
| `status` | `ok`, `empty`, `cooldown`, or error category |
| `network_status_json` | JSON map of network to status |
| `network_cooldown_until_json` | JSON map of network to cooldown timestamp |
| `stations_returned` | Number of station keys with IEM rows |
| `rows_returned` | Number of IEM rows |

### Freshness Report Upgrade

Extend `scripts/report_d0_source_freshness.py` so current reports include:

- METAR fast collector age and last status;
- IEM batch network status and cooldown status;
- `near_fresh_15_30m` count and rows;
- `metar_15_30m_count`;
- `iem_asos_15_30m_count`;
- `collector_status_alert` when METAR fast has not succeeded recently;
- `shadow_30m_candidate_count`, meaning stale live rows that would become live-eligible under a shadow `<=30m` source-age window.

The report must keep the current green rule strict:

- no Redis stale but DB fresh rows;
- no accepted live D0 order over 15 minutes;
- no accepted live D0 order from disallowed sources.

The new `<=30m` counts are only opportunity analysis.

### D0 XGB Live Metrics Upgrade

Extend D0 XGB live metrics so rejected rows can show whether they were:

- blocked by current strict age;
- still allowed source and between 15 and 30 minutes;
- disallowed source;
- missing or unknown source.

This answers: “Are we losing volume only because of strict freshness, or because sources are actually bad?”

### Documentation

Update recurring analytics and ops docs to make the policy explicit:

- live D0 remains `<=15m`;
- `<=30m` is shadow-only;
- if stale rejects remain high but `shadow_30m_candidate_count` is also high, review PF before any policy change;
- if stale rejects remain high and collector status is stale, fix polling/runtime first.

## Error Handling

| Failure | Behavior |
|---|---|
| METAR fast collector not running | Freshness report alerts; live gate remains strict |
| METAR API fails but cache works | Status shows cache fallback; live gate uses observed source age |
| METAR API and cache both fail | Status records failure; live gate rejects stale observations |
| IEM 429 | IEM network cooldown is recorded; METAR carries D0 freshness if fresh |
| Redis status write fails | Collector cycle logs warning but does not crash |
| Source age is 15-30m | Live rejects; report counts as shadow opportunity |
| Source age is over 30m | Live rejects; report counts as stale |

## Testing

Required tests:

- METAR fast collector writes status after success.
- METAR fast collector writes status after cache fallback.
- METAR fast collector status helper tolerates Redis write failure.
- IEM batch status includes network status and cooldown timestamps.
- Source freshness report includes collector status fields.
- Source freshness report classifies `fresh_le_15m`, `near_fresh_15_30m`, and `stale_gt_30m`.
- D0 XGB live metrics count `shadow_30m_candidate_count`.
- No live D0 XGB order can route with source age `>15m`.
- Recurring analytics catalog still includes source freshness reports.

## Rollout

1. Add collector status helper and tests.
2. Wire METAR fast status and IEM batch status.
3. Extend source freshness report.
4. Extend D0 XGB live metrics with shadow 30m opportunity counts.
5. Update docs.
6. Run focused tests and full regression.
7. Restart V2.
8. Run `/health`, `/validate`, `d0_source_freshness_2h`, and `d0_xgb_live_2h`.

## Success Criteria

- V2 still has exactly one `v2.main` process after restart.
- `/health` is GO or only has known bankroll/risk warning.
- `/validate` is PASS.
- D0 XGB live accepts zero rows with age `>15m`.
- D0 XGB live accepts zero NWS/Open-Meteo/missing/unknown-source rows.
- `redis_stale_but_db_fresh_count == 0`.
- METAR fast collector status is visible and recent.
- IEM batch status is visible.
- Operators can see whether stale rejects are polling failure, upstream cadence, or strict-gate opportunity.
