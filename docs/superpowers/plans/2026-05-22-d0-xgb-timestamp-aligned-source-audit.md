# D0 XGB Timestamp-Aligned Source Audit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a reusable D0 XGB audit that compares shadow, signal-time, and live-fill performance using the same timestamped signal metadata. Add source tags to D0 XGB shadow/live signals so we can tell whether METAR, IEM, NWS, WU, or Open-Meteo drove each running-max decision.

**Architecture:** Add a standalone timestamp-alignment analytics script, persist running-max source metadata on `v2_signals`, surface source slices in recurring analytics, and document the NWS/WU/METAR source rules. No live routing changes in this plan.

**Tech Stack:** Python, SQLite, pytest, `db_router`, existing `v2` signal/order tables, recurring analytics scripts, markdown reports.

**Implementation Status:** Implemented and verified on 2026-05-23. Follow-up review fixes canonical source aliases in timestamp-alignment analytics.

---

## Current Findings To Preserve

| What | Why | How |
|---|---|---|
| Latest-key shadow looked strong | It chose the latest signal for each market key, not necessarily the signal that created the live order | Prior latest-key D0 XGB shadow on live-city keys showed PF around 3-4, but exact linked order-time signals were near breakeven |
| Live orders are already `lead_hours == 0` | The current failure is not mostly a D0-vs-D1 lead mismatch | Prior checks showed all live D0 XGB orders were lead 0 |
| Linked signal-time edge is the main gap | Live fills matched the order-time signal poorly compared with latest-key shadow | Through 2026-05-20, linked order-time signals were roughly PF 1.01 while latest-key shadow on the same keys was PF 6.16 |
| NWS is not WU | WU daily is the settlement label; NWS latest is an intraday fallback observation source | Source naming must be explicit so we stop treating `nws_latest` as a WU update |
| METAR/IEM looks better than NWS live so far | Since 2026-05-21, `nws_latest` had materially worse live closed PF than `metar` and `iem_asos` | Source-sliced report showed `nws_latest` PF around 0.15, `metar` PF around 1.21, `iem_asos` PF around 0.79 in the small live sample |

## Source Recommendation

| What | Why | How |
|---|---|---|
| Prefer WU intraday only when fresh and mapped | It is closest to settlement truth when available | Use `wu_intraday` as top source only if local-date station mapping and age pass the freshness gate |
| Prefer METAR/IEM over NWS for D0 running max today | METAR/IEM are airport-observed and currently look less harmful in live data | Keep `metar` and `iem_asos` as normal-size D0 running-max sources |
| Treat NWS latest as downgraded fallback | NWS is not the same as WU, and current live source PF is poor | Keep `nws_latest` visible in reports; do not increase risk on NWS-driven D0 XGB until timestamp-aligned PF improves |
| Keep Open-Meteo as proxy-sized | It is useful for coverage, but not resolver station truth | Continue reduced sizing when `observed_max_source` is `open_meteo_proxy` |

## Scope

In scope:

- Add a timestamp-aligned D0 XGB report.
- Compare latest-key shadow, linked signal-time shadow, and actual live fills.
- Segment by side, edge bucket, tier, city, local hour, hours-to-peak, and observed running-max source.
- Add `observed_max_source` and related source metadata to `v2_signals`.
- Add source-aware recurring analytics output.
- Document that NWS latest is not WU.

Out of scope:

- No live sizing change.
- No live source block.
- No model retraining.
- No changes to OMS placement logic.
- No D1/D2 strategy change.

---

## File Map

| File | Change |
|---|---|
| `scripts/report_d0_xgb_timestamp_alignment.py` | New reusable report script for timestamp-aligned D0 XGB analysis |
| `tests/test_d0_xgb_timestamp_alignment_report.py` | New tests for report scoring, source slicing, lead filtering, and linked signal matching |
| `v2/signal_engine.py` | Add nullable `v2_signals` source metadata columns and persist source fields when present |
| `tests/test_signal_engine_d0_xgb_source_metadata.py` | New tests that D0 XGB signal metadata is stored |
| `scripts/recurring_analytics.py` | Add recurring D0 XGB timestamp/source report entry |
| `tests/test_recurring_analytics.py` | Add coverage for the recurring report entry |
| `docs/RECURRING_ANALYTICS.md` | Document daily timestamp/source report and output location |
| `docs/OPS_COMMANDS.md` | Add operator command and interpretation notes |
| `docs/TODO.md` | Add follow-up review item for NWS downgrade decision after more clean data |

---

## Data Contract

### `v2_signals` Additive Columns

Add nullable columns through the existing migration pattern:

```sql
ALTER TABLE v2_signals ADD COLUMN observed_running_max REAL;
ALTER TABLE v2_signals ADD COLUMN observed_max_source TEXT;
ALTER TABLE v2_signals ADD COLUMN observed_max_age_min REAL;
ALTER TABLE v2_signals ADD COLUMN observed_market_local_date TEXT;
```

Rules:

- Old rows remain valid with `NULL` source metadata.
- New D0 XGB signals store these fields when the signal builder has them.
- Report scripts must label missing source as `unknown`, not guess.
- `nws_latest` must stay named `nws_latest`; it must not be relabeled as WU.

### Report Output Columns

Every report table must include:

```text
window_days
comparison_set
side
edge_bucket
tier
city
observed_max_source
observed_max_age_bucket
local_hour_bucket
hours_to_peak_bucket
n
closed_n
open_n
realized_pnl
mtm_pnl
pf
roi
avg_signal_price
avg_live_entry_price
avg_slippage
```

`comparison_set` values:

- `latest_key_shadow`
- `linked_signal_time`
- `live_fill`

---

## Implementation Steps

### Task 1: Add Timestamp-Alignment Report Tests

- [ ] Create `tests/test_d0_xgb_timestamp_alignment_report.py`.
- [ ] Use temporary SQLite connections or temp DB files.
- [ ] Build small fixtures for:
  - `v2_signals`
  - `v2_orders`
  - `v2_positions`
  - `wu_daily`
- [ ] Insert two signals for the same city/date/bucket:
  - earlier signal: order-time price, weaker result
  - later signal: latest-key price, stronger result
- [ ] Insert a live order linked to the earlier signal through `root_signal_id`.
- [ ] Assert the report returns different performance for `latest_key_shadow` and `linked_signal_time`.
- [ ] Assert only `lead_hours == 0` rows are included.
- [ ] Assert `observed_max_source` slices include `metar`, `nws_latest`, and `unknown`.
- [ ] Assert missing source is never guessed.

Expected first run:

```bash
uv run pytest tests/test_d0_xgb_timestamp_alignment_report.py -q --no-cov
```

Expected result: fail because the report script does not exist yet.

### Task 2: Implement `scripts/report_d0_xgb_timestamp_alignment.py`

- [ ] Add a pure function API for tests:

```python
def build_timestamp_alignment_report(
    trading_conn: sqlite3.Connection,
    weather_conn: sqlite3.Connection,
    *,
    as_of: datetime,
    windows: Sequence[int] = (7, 15, 30, 60),
) -> dict[str, list[dict[str, object]]]:
    ...
```

- [ ] Add a CLI:

```bash
uv run python -m scripts.report_d0_xgb_timestamp_alignment \
  --days 60 \
  --format md \
  --output reports/recurring/d0_xgb_timestamp_alignment_$(date +%Y%m%d_%H%M%S).md
```

- [ ] Reuse existing bucket parsing from the safest local helper if available.
- [ ] Score YES/NO with settled WU daily max:
  - YES wins if final max is inside the bucket.
  - NO wins if final max is outside the bucket.
- [ ] Build `latest_key_shadow`:
  - Filter `v2_signals` to D0 XGB signals.
  - Use exact `lead_hours == 0`.
  - Deduplicate by market key to the latest signal before settlement.
  - Join resolved `wu_daily`.
- [ ] Build `linked_signal_time`:
  - Join live orders to the signal that created them using `COALESCE(root_signal_id, signal_id)`.
  - Use the signal price and signal source metadata.
  - Join resolved `wu_daily`.
- [ ] Build `live_fill`:
  - Use actual filled order entry price and realized/marked outcome where available.
  - Carry `observed_max_source` from order first, then linked signal, then `unknown`.
- [ ] Add edge buckets:
  - `<0`
  - `0-5%`
  - `5-10%`
  - `10-15%`
  - `15%+`
- [ ] Add age buckets:
  - `fresh_0_15m`
  - `ok_15_45m`
  - `stale_45_90m`
  - `very_stale_90m_plus`
  - `unknown`
- [ ] Add local hour buckets:
  - `morning`
  - `midday`
  - `afternoon`
  - `evening`
  - `overnight`
- [ ] Add hours-to-peak buckets:
  - `past_peak`
  - `0_1h`
  - `1_3h`
  - `3_6h`
  - `6h_plus`
  - `unknown`
- [ ] Print a short top-level diagnosis:
  - latest-key shadow PF
  - linked signal-time PF
  - live fill PF
  - slippage between linked signal and live fill
  - source PF table

Expected test command:

```bash
uv run pytest tests/test_d0_xgb_timestamp_alignment_report.py -q --no-cov
```

Expected result: pass.

### Task 3: Persist Shadow Source Tags On `v2_signals`

- [ ] Create `tests/test_signal_engine_d0_xgb_source_metadata.py`.
- [ ] Test the signal schema migrates cleanly from an older DB.
- [ ] Test a D0 XGB signal with source metadata stores:
  - `observed_running_max`
  - `observed_max_source`
  - `observed_max_age_min`
  - `observed_market_local_date`
- [ ] Test a signal without source metadata stores `NULL`, not fake values.
- [ ] Add migrations in `v2/signal_engine.py`.
- [ ] Add insert columns and values in the `v2_signals` insert path.
- [ ] Ensure the signal dict keys are passed through without renaming:
  - `observed_running_max`
  - `observed_max_source`
  - `observed_max_age_min`
  - `observed_market_local_date`

Expected command:

```bash
uv run pytest tests/test_signal_engine_d0_xgb_source_metadata.py -q --no-cov
```

Expected result: pass.

### Task 4: Add Recurring Analytics Entry

- [ ] Add a recurring report entry in `scripts/recurring_analytics.py` named:

```text
d0_xgb_timestamp_alignment_daily
```

- [ ] Command should write markdown and JSON under:

```text
reports/recurring/
```

- [ ] Update `tests/test_recurring_analytics.py` so the entry is discoverable.
- [ ] The daily report must be source-aware and timestamp-aware.
- [ ] The report must not overwrite older reports.

Expected command:

```bash
uv run pytest tests/test_recurring_analytics.py -q --no-cov
```

Expected result: pass.

### Task 5: Update Ops Docs

- [ ] Update `docs/RECURRING_ANALYTICS.md` with:
  - report name
  - frequency: daily after settlements update
  - output path
  - core interpretation
  - source interpretation
- [ ] Update `docs/OPS_COMMANDS.md` with:

```bash
uv run python -m scripts.report_d0_xgb_timestamp_alignment --days 60 --format md
uv run python -m scripts.run_recurring_analytics --name d0_xgb_timestamp_alignment_daily
```

- [ ] Add this plain-language note:

```text
NWS latest is not WU. WU daily is the settlement label. NWS latest is an intraday observation fallback and must be reviewed as its own source.
```

- [ ] Add the source recommendation:
  - WU intraday if fresh and mapped.
  - METAR/IEM as preferred normal D0 running-max fallback.
  - NWS latest as downgraded fallback until timestamp-aligned evidence improves.
  - Open-Meteo proxy as reduced-size coverage fallback.

### Task 6: Add Follow-Up Decision Item

- [ ] Update `docs/TODO.md` with a dated item:
  - Run timestamp-aligned D0 XGB source report daily for the next clean data window.
  - Decide whether `nws_latest` should be hard-blocked, reduced further, or kept as fallback.
  - Decide whether METAR/IEM should become the default D0 running-max source where available.

---

## Verification

Run focused tests:

```bash
uv run pytest tests/test_d0_xgb_timestamp_alignment_report.py -q --no-cov
uv run pytest tests/test_signal_engine_d0_xgb_source_metadata.py -q --no-cov
uv run pytest tests/test_recurring_analytics.py -q --no-cov
```

Run regression tests around D0 XGB and analytics:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_concentration_report.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_signal_engine_d0_xgb_dispatch.py \
  -q --no-cov
```

Run E2E tests if present:

```bash
uv run pytest \
  tests/test_e2e_d0_xgb_running_max.py \
  tests/test_d0_e2e.py \
  -q --no-cov
```

If an E2E file does not exist, record the missing file in the final summary and run the closest available end-to-end D0 or signal/order flow tests.

Run smoke reports:

```bash
uv run python -m scripts.report_d0_xgb_timestamp_alignment --days 60 --format md --output /tmp/d0_xgb_timestamp_alignment.md
uv run python -m scripts.run_recurring_analytics --name d0_xgb_timestamp_alignment_daily --stamp smoke_d0_xgb_timestamp_alignment
```

Expected smoke outcome:

- Report completes without DB errors.
- Report includes all three comparison sets.
- Report includes source slices.
- Report labels missing old source metadata as `unknown`.
- Report keeps NWS as `nws_latest`, not WU.

---

## Commit Plan

- [ ] Commit 1: report tests and timestamp-alignment script.
- [ ] Commit 2: `v2_signals` source metadata persistence and tests.
- [ ] Commit 3: recurring analytics and ops docs.

Commit messages:

```text
Add D0 XGB timestamp alignment report
Persist D0 XGB observed source metadata
Document D0 XGB source recurring analytics
```

---

## Self-Review Checklist

- [ ] No live trading behavior changed.
- [ ] No source is silently blended.
- [ ] `nws_latest` is never described as WU.
- [ ] Old rows with missing source metadata still report as `unknown`.
- [ ] Report separates latest-key shadow from linked signal-time performance.
- [ ] Report proves whether live orders match the actual shadow criteria.
- [ ] Report can be rerun without writing throwaway scripts.
- [ ] Recurring analytics docs list frequency and output path.

---

## Execution Options

| What | Why | How |
|---|---|---|
| Option A: implement this audit now | Best next step because it targets the root cause without changing live risk | Execute this plan with subagent-driven development, then review the report before changing source gates |
| Option B: immediately downgrade NWS live sizing | Faster risk reduction but less evidence-backed | Add a separate live policy plan after this audit if the report confirms NWS remains bad |
| Option C: pause all D0 XGB | Lowest risk but stops data collection and may miss profitable METAR/IEM trades | Only use if live loss or source mismatch breaches the operator stop rule |

Recommended: Option A first.
