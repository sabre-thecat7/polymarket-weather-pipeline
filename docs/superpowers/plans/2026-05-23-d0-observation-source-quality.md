# D0 Observation Source Quality Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a reusable recurring report that measures how NWS, WU intraday, METAR, IEM/ASOS, and Open-Meteo proxy observations align to WU settlement by city-local market date.

**Architecture:** Add a standalone read-only analytics script that reads `weather.station_obs_hourly` and `weather.wu_daily`, converts observation timestamps into each city timezone, computes source-vs-WU daily max error metrics, and registers the report in the recurring analytics catalog with Markdown and JSON outputs.

**Tech Stack:** Python, SQLite, `db_router`, `config.CITIES`, pytest, Markdown/JSON recurring reports.

**Implementation Status:** Implemented and verified on 2026-05-23. The report is registered as daily recurring analytics with Markdown and JSON outputs.

---

## Files

| File | Responsibility |
|---|---|
| `scripts/report_d0_observation_source_quality.py` | New source-quality report script and CLI |
| `tests/test_d0_observation_source_quality_report.py` | Unit tests for source quality, local-date alignment, source normalization, and formatting |
| `scripts/recurring_analytics.py` | Register `d0_observation_source_quality_daily` with JSON companion output |
| `tests/test_recurring_analytics.py` | Assert recurring catalog includes the new report |
| `docs/RECURRING_ANALYTICS.md` | Document frequency, command, outputs, and action use |
| `docs/OPS_COMMANDS.md` | Add operator command and interpretation notes |

## Task 1: Add Source-Quality Report Tests

**Files:**
- Create: `tests/test_d0_observation_source_quality_report.py`

- [ ] Add in-memory SQLite fixtures for `wu_daily` and `station_obs_hourly`.
- [ ] Insert WU rows for NYC and London with native units.
- [ ] Insert observations around UTC midnight to prove city-local date matching.
- [ ] Assert source groups include `metar`, `nws_latest`, `open_meteo_proxy`, and `unknown`.
- [ ] Assert signed error, absolute error, p50/p95, and coverage metrics.
- [ ] Assert Markdown output includes source quality and local-date caveat.

Run:

```bash
uv run pytest tests/test_d0_observation_source_quality_report.py -q --no-cov
```

Expected before implementation: fail because the script does not exist.

## Task 2: Implement Source-Quality Report Script

**Files:**
- Create: `scripts/report_d0_observation_source_quality.py`

- [ ] Add `build_observation_source_quality_report(conn, as_of, windows=(7, 15, 30, 60))`.
- [ ] Add robust timestamp parsing for ISO and SQLite timestamp strings.
- [ ] Convert naive Open-Meteo timestamps as city-local time; convert other naive timestamps as UTC.
- [ ] Normalize sources:
  - `iem`, `asos` -> `iem_asos`
  - `nws` -> `nws_latest`
  - `current`, `open_meteo` -> `open_meteo_proxy`
  - empty -> `unknown`
- [ ] Convert observations into the WU row's native unit:
  - WU units `m` or Celsius city -> Celsius
  - WU units `e` or Fahrenheit city -> Fahrenheit
- [ ] Aggregate metrics by overall, source, city, and age bucket.
- [ ] Add CLI options:
  - `--days`
  - `--format json|md`
  - `--output`
  - `--as-of`

Run:

```bash
uv run pytest tests/test_d0_observation_source_quality_report.py -q --no-cov
uv run python -m scripts.report_d0_observation_source_quality --days 7 --format md
uv run python -m scripts.report_d0_observation_source_quality --days 7 --format json
```

Expected after implementation: all pass/run.

## Task 3: Register Recurring Report

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `tests/test_recurring_analytics.py`

- [ ] Add `d0_observation_source_quality_daily`.
- [ ] Set cadence to `daily`.
- [ ] Use Markdown as primary output.
- [ ] Add JSON companion output named `d0_observation_source_quality_daily_json`.
- [ ] Extend recurring analytics tests to assert command and companion output.

Run:

```bash
uv run pytest tests/test_recurring_analytics.py -q --no-cov
uv run python -m scripts.run_recurring_analytics --name d0_observation_source_quality_daily --output-root /tmp/polymarket-recurring-test
```

Expected: test passes and both Markdown/JSON outputs are written.

## Task 4: Update Docs

**Files:**
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] Add the daily report row to recurring analytics.
- [ ] Explain the difference between timestamp leakage analytics and source-quality analytics.
- [ ] Add the exact operator command.
- [ ] Document that the report is read-only and must not be used as direct live-routing approval.

Verification:

```bash
rg -n "d0_observation_source_quality_daily|source quality|timestamp_alignment" docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md
```

Expected: both docs mention the new report and the timestamp/source distinction.

## Task 5: Regression And E2E Verification

**Files:**
- No file changes unless tests expose a real defect.

- [ ] Run focused regression:

```bash
uv run pytest tests/test_d0_observation_source_quality_report.py tests/test_d0_xgb_timestamp_alignment_report.py tests/test_recurring_analytics.py -q --no-cov
```

- [ ] Run D0 XGB E2E coverage:

```bash
uv run pytest tests/test_e2e_d0_xgb_running_max.py tests/test_signal_engine_d0_xgb_dispatch.py tests/test_signal_engine_d0_xgb_source_metadata.py -q --no-cov
```

- [ ] Run recurring report smoke:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_observation_source_quality_daily --output-root /tmp/polymarket-recurring-test
```

- [ ] Inspect `git diff --stat`.

Expected: all commands pass, report outputs exist, and changes stay scoped to the report, recurring catalog, tests, and docs.
