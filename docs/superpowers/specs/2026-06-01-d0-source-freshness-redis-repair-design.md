# D0 Source Freshness Redis Repair Design

## Summary

D0 XGB should stay live, but live BUYs must use a fresh real observation source. The current failure mode is that Redis can keep a stale higher-priority source such as `iem_asos` even when the database has a fresh `metar` row for the same city. This causes valid D0 XGB signals to be rejected by `d0_xgb_observed_age_stale_gt_15m`.

This update repairs Redis source selection, disables live NO fixed TP, and adds recurring analytics visibility for Redis-vs-database freshness mismatches.

## Goals

- Keep D0 XGB live for exact `lead_hours = 0`.
- Keep Open-Meteo and NWS blocked for live D0 XGB routing.
- Prefer fresh real observation sources before stale source priority.
- Preserve source-specific running max state so switching from stale IEM to fresh METAR does not reuse the wrong source's max.
- Disable live NO fixed TP execution while leaving YES lotto fixed TP live.
- Make source freshness failures obvious in recurring analytics.

## Non-Goals

- Do not make METAR the only source.
- Do not allow Open-Meteo or NWS as live D0 XGB sources.
- Do not loosen the live source-age gate above `15m` in this change.
- Do not change D0 XGB model probabilities, edge gates, sizing router labels, or city roster.
- Do not change Polymarket order placement logic except NO TP disablement.

## Current Behavior

The station collector writes Redis keys such as `pm:obs:Dallas` with:

- `observed_max_source`
- `latest_source`
- `latest_time`
- `latest_temp`
- `max_so_far`
- `observed_market_local_date`

The live order gate reads this Redis metadata and rejects D0 XGB orders when the selected source age is over `V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN`, currently `15.0`.

The observed issue is:

- Redis shows stale `iem_asos` for a city.
- `station_obs_hourly` has a fresh `metar` row for the same city/station.
- Live D0 XGB order rejects because Redis still reports stale IEM.

## Source Policy

Live D0 XGB may use only:

1. `wu_intraday`
2. `iem_asos`
3. `metar`

Live D0 XGB must reject:

- `nws_latest`
- `open_meteo_proxy`
- unknown source
- missing source
- source age over `15m`

Source selection must be:

1. Find fresh allowed sources first.
2. Among fresh allowed sources, select the best priority source.
3. If no source is fresh, select the best priority source for analytics continuity only. Live order gates still reject stale metadata.

Examples:

| Scenario | Selected Source | Reason |
|---|---|---|
| Fresh IEM, fresh METAR | `iem_asos` | Both fresh; IEM has higher priority |
| Stale IEM, fresh METAR | `metar` | Fresh allowed source beats stale source priority |
| Stale IEM, stale METAR | `iem_asos` | No fresh source; priority wins but live gate rejects |
| Fresh METAR, fresh Open-Meteo | `metar` | Open-Meteo remains blocked for live routing |

## Source-Specific Running Max

Redis must track source-specific same-day state, not only one global max:

- `source_max_so_far_<source>`
- `source_latest_time_<source>`
- `source_latest_temp_<source>`
- `source_market_local_date_<source>`

When the selected source changes from IEM to METAR, `max_so_far` must come from METAR's same-day max, not from stale IEM's same-day max. This avoids mixing source roles while still preserving each source's own running max across collector cycles.

## NO TP Disablement

Live NO fixed TP should be disabled because the current `1.05x` harvest caps possible NO winners and the recent TP-vs-hold report showed hold baseline outperforming fixed TP in the small clean sample.

Required behavior:

- New D0 XGB NO positions must not receive `d0_xgb_no_fixed_tp`.
- Existing open NO positions with `d0_xgb_no_fixed_tp` must not submit live fixed-harvest SELL orders while NO TP is disabled.
- YES lotto fixed TP remains live.
- Analytics may continue to report historical NO TP labels.

## Analytics

`d0_source_freshness_daily` and `d0_source_freshness_2h` must expose:

- `redis_stale_but_db_fresh_count`
- `redis_stale_but_db_fresh_rows`
- Redis selected source and age
- Best fresh DB source and age
- Fresh DB latest time

This makes the core failure mode visible without manual Redis and SQLite inspection.

## Testing

Required tests:

- Stale `iem_asos` plus fresh `metar` selects `metar`.
- Fresh `iem_asos` plus fresh `metar` selects `iem_asos`.
- Existing Redis stale IEM does not suppress fresh METAR.
- Source-specific METAR max is preserved across cycles.
- NO fixed TP is disabled for new live D0 XGB NO orders.
- Existing open NO fixed TP positions do not submit live fixed-harvest exits when disabled.
- YES lotto fixed TP remains enabled.
- Source freshness report detects DB fresh but Redis stale.

## Verification

After implementation:

```bash
uv run python -m pytest tests/test_async_station_collector.py tests/test_d0_source_freshness_report.py tests/test_tp_policy.py tests/test_exit_monitor_fallback.py tests/test_position_manager.py -q
uv run python -m pytest tests/test_e2e_d0_xgb_running_max.py -q
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

Green state:

- No accepted live D0 XGB orders from NWS/Open-Meteo/unknown sources.
- No accepted live D0 XGB orders over the live freshness gate.
- Redis stale but DB fresh count is zero or explicitly explained by source publication cadence.
- NO fixed TP live SELL attempts are zero after deployment.
- YES lotto TP still submits when triggered.
