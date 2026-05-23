# D0 Observation Source Quality Design

## Problem

D0 XGB now has timestamp-alignment analytics, but that report answers a trading question: did live fills match the exact signal-time evidence, or did the latest-key shadow leak later information?

We also need a separate observation question: which intraday source is best aligned to WU settlement by city and source? NWS latest, METAR, IEM/ASOS, Open-Meteo proxy, and WU intraday must stay separate. WU daily is the settlement label, not an intraday source.

## Goal

Add a reusable recurring report that compares each observation source's station-local daily running max against `wu_daily.max_temp`, using the city-local market date rather than the UTC date.

## Scope

In scope:

- Add a new report script: `scripts/report_d0_observation_source_quality.py`.
- Add a recurring report: `d0_observation_source_quality_daily`.
- Output Markdown and JSON through the recurring analytics runner.
- Segment source quality by window, source, city, and source age bucket.
- Document the report in `docs/RECURRING_ANALYTICS.md` and `docs/OPS_COMMANDS.md`.
- Add unit tests for local-date matching, source normalization, error metrics, and recurring registration.

Out of scope:

- No live routing changes.
- No source blocking changes.
- No OMS/risk/sizing changes.
- No model retraining.
- No WU intraday API probing.

## Design

The report reads only the weather database. It loads resolved `wu_daily` rows for the requested windows, then loads `station_obs_hourly` rows for the same stations around those dates. Each observation timestamp is converted into the WU city timezone from `config.CITIES[city]["tz"]`; the report only compares observations whose city-local date equals the WU market date.

For each `(city, station, market_date, source)` group, the report computes:

- observed running max in the city's native market unit
- latest observation timestamp
- latest observation age relative to the run timestamp
- signed error: `source_running_max - wu_daily.max_temp`
- absolute error

The report then aggregates by:

- overall
- source
- city
- source age bucket

The output includes:

- `n_city_dates`
- `mean_error`
- `mean_abs_error`
- `p50_abs_error`
- `p95_abs_error`
- `within_1`
- `within_2`
- `coverage_vs_wu`
- `latest_age_p50_min`
- `latest_age_p95_min`

## Source Rules

| Source | Meaning | Policy Use |
|---|---|---|
| `wu_intraday` | Same-day WU observations when present | Best intraday candidate if mapped and fresh |
| `iem_asos` | IEM/ASOS airport observations | Preferred fallback candidate |
| `metar` | Global METAR airport observations | Preferred fallback candidate |
| `nws_latest` | NWS latest observation fallback | Downgraded until evidence improves |
| `open_meteo_proxy` | Open-Meteo proxy observation | Reduced-size/proxy only |
| `unknown` | Missing or unmapped source | Audit only |

## Leakage Boundary

This report is not a trading backtest. It may use settled WU daily rows because its target is source alignment after settlement. It must not be used to claim signal-time PF. That remains the job of `d0_xgb_timestamp_alignment_daily`.

Simple example: if METAR says the local-day max was 70 and WU settled at 71, METAR has `-1` signed error and `1` absolute error for that city-date. That says METAR was close to settlement. It does not say an order placed at noon was profitable.

## Testing

Unit tests use in-memory SQLite:

- WU row for NYC local date.
- METAR rows around UTC midnight that prove city-local date handling.
- NWS and Open-Meteo rows with different max errors.
- Missing source rows normalized to `unknown`.
- Recurring analytics catalog includes the new report and companion JSON output.

## Success Criteria

- `uv run pytest tests/test_d0_observation_source_quality_report.py tests/test_recurring_analytics.py -q --no-cov` passes.
- `uv run python -m scripts.report_d0_observation_source_quality --days 7 --format md` runs.
- `uv run python -m scripts.run_recurring_analytics --name d0_observation_source_quality_daily` writes Markdown and JSON outputs.
- Docs list the new report frequency, command, output path, and interpretation.
