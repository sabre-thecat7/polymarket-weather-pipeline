# D0 Running Max Source Priority Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make D0 XGB running-max source selection prefer fresh WU intraday when it is actually wired, otherwise IEM/ASOS, then METAR, then downgraded NWS, then Open-Meteo proxy.

**Architecture:** Centralize observation source normalization and priority in one small module, then reuse it from the async station collector, Redis hydration, and D0 source-quality gate. This removes duplicated rank maps where NWS is currently equal-ranked with METAR/IEM and makes NWS reduced-confidence when it is the only fallback source.

**Tech Stack:** Python 3.14, Redis, SQLite, pytest, existing V2 station collector and D0 XGB OMS gates.

**Implementation Status:** Implemented and verified on 2026-05-23. Follow-up review fixes canonicalized Open-Meteo aliases and made stale higher-priority sources yield to fresh lower-priority sources.

---

## File Structure

| File | Responsibility |
|---|---|
| `v2/observation_sources.py` | New single source of truth for D0 observation source aliases, ranks, and confidence groups |
| `v2/collectors/station.py` | Use centralized source normalization/rank when writing `pm:obs:{city}` |
| `v2/redis_client.py` | Use the same centralized source normalization/rank during SQLite-to-Redis hydration |
| `v2/config.py` | Use centralized confidence groups in `d0_xgb_source_quality`; make NWS reduced-confidence, not full-confidence |
| `tests/test_observation_sources.py` | Unit tests for source aliases, rank order, and confidence groups |
| `tests/test_async_station_collector.py` | Regression tests proving IEM beats METAR and METAR beats NWS even when lower temp |
| `tests/test_d0_xgb_running_max_policy.py` | Regression test proving NWS is reduced-confidence and still routable if no better source exists |
| `docs/OPS_COMMANDS.md` | Update ops source recommendation to exact implemented order |
| `docs/RECURRING_ANALYTICS.md` | Update recurring analytics source posture to exact implemented order |

## Task 1: Add Central Source Priority Module

**Files:**
- Create: `v2/observation_sources.py`
- Test: `tests/test_observation_sources.py`

- [ ] **Step 1: Write source-priority unit tests**

Create `tests/test_observation_sources.py`:

```python
from v2.observation_sources import (
    D0_FULL_CONFIDENCE_SOURCES,
    D0_REDUCED_CONFIDENCE_SOURCES,
    OBSERVATION_SOURCE_PRIORITY,
    normalize_observation_source,
    observation_source_rank,
)


def test_normalize_observation_source_aliases() -> None:
    assert normalize_observation_source("WU_INTRADAY") == "wu_intraday"
    assert normalize_observation_source("iem") == "iem_asos"
    assert normalize_observation_source("asos") == "iem_asos"
    assert normalize_observation_source("METAR") == "metar"
    assert normalize_observation_source("nws") == "nws_latest"
    assert normalize_observation_source("current") == "open_meteo_proxy"
    assert normalize_observation_source("open_meteo") == "open_meteo_proxy"
    assert normalize_observation_source("unknown") is None


def test_d0_running_max_priority_order() -> None:
    assert observation_source_rank("wu_intraday") == 0
    assert observation_source_rank("iem_asos") == 1
    assert observation_source_rank("metar") == 2
    assert observation_source_rank("nws_latest") == 3
    assert observation_source_rank("open_meteo_proxy") == 4
    assert observation_source_rank("unknown") == 999
    assert OBSERVATION_SOURCE_PRIORITY["iem_asos"] < OBSERVATION_SOURCE_PRIORITY["metar"]
    assert OBSERVATION_SOURCE_PRIORITY["metar"] < OBSERVATION_SOURCE_PRIORITY["nws_latest"]


def test_d0_source_confidence_groups() -> None:
    assert D0_FULL_CONFIDENCE_SOURCES == {"wu_intraday", "iem_asos", "metar"}
    assert D0_REDUCED_CONFIDENCE_SOURCES == {"nws_latest", "open_meteo_proxy"}
```

- [ ] **Step 2: Run the new test to verify it fails**

Run:

```bash
uv run pytest tests/test_observation_sources.py -q --no-cov
```

Expected: FAIL with `ModuleNotFoundError: No module named 'v2.observation_sources'`.

- [ ] **Step 3: Implement `v2/observation_sources.py`**

Create `v2/observation_sources.py`:

```python
"""Observation source normalization and D0 running-max priority."""

from __future__ import annotations

OBSERVATION_SOURCE_ALIASES: dict[str, str] = {
    "wu_intraday": "wu_intraday",
    "metar": "metar",
    "iem": "iem_asos",
    "asos": "iem_asos",
    "iem_asos": "iem_asos",
    "nws": "nws_latest",
    "nws_latest": "nws_latest",
    "current": "open_meteo_proxy",
    "open_meteo": "open_meteo_proxy",
    "open_meteo_proxy": "open_meteo_proxy",
}

OBSERVATION_SOURCE_PRIORITY: dict[str, int] = {
    "wu_intraday": 0,
    "iem_asos": 1,
    "metar": 2,
    "nws_latest": 3,
    "open_meteo_proxy": 4,
}

D0_FULL_CONFIDENCE_SOURCES: set[str] = {"wu_intraday", "iem_asos", "metar"}
D0_REDUCED_CONFIDENCE_SOURCES: set[str] = {"nws_latest", "open_meteo_proxy"}


def normalize_observation_source(source: str | None) -> str | None:
    """Return canonical D0 observation source label."""
    return OBSERVATION_SOURCE_ALIASES.get(str(source or "").strip().lower())


def observation_source_rank(source: str | None, default: int = 999) -> int:
    """Return lower-is-better D0 running-max source rank."""
    normalized = normalize_observation_source(source)
    if normalized is None:
        return default
    return OBSERVATION_SOURCE_PRIORITY.get(normalized, default)
```

- [ ] **Step 4: Run source-priority tests**

Run:

```bash
uv run pytest tests/test_observation_sources.py -q --no-cov
```

Expected: PASS.

## Task 2: Apply Priority to Redis Observation Writes

**Files:**
- Modify: `v2/collectors/station.py`
- Modify: `v2/redis_client.py`
- Test: `tests/test_async_station_collector.py`

- [ ] **Step 1: Add station collector ranking regression tests**

Append to `class TestStationStoreRedis` in `tests/test_async_station_collector.py`:

```python
    @pytest.mark.asyncio
    async def test_store_redis_prefers_iem_over_higher_metar(self):
        """IEM/ASOS is preferred over METAR for D0 running max when both are present."""
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {"temperature_unit": "fahrenheit", "primary_station": "KLGA"}
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "15:00", "source": "iem", "temp_f": 70.0},
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "15:05", "source": "metar", "temp_f": 72.0},
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_max_source"] == "iem_asos"
        assert mapping["latest_source"] == "iem_asos"

    @pytest.mark.asyncio
    async def test_store_redis_prefers_metar_over_higher_nws(self):
        """METAR is preferred over NWS latest for D0 running max when both are present."""
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {"temperature_unit": "fahrenheit", "primary_station": "KLGA"}
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "15:00", "source": "metar", "temp_f": 70.0},
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "15:05", "source": "nws", "temp_f": 75.0},
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"
```

- [ ] **Step 2: Run ranking tests to verify at least one fails**

Run:

```bash
uv run pytest \
  tests/test_async_station_collector.py::TestStationStoreRedis::test_store_redis_prefers_iem_over_higher_metar \
  tests/test_async_station_collector.py::TestStationStoreRedis::test_store_redis_prefers_metar_over_higher_nws \
  -q --no-cov
```

Expected: FAIL before implementation because the current code treats IEM/METAR/NWS as equal rank.

- [ ] **Step 3: Update `v2/collectors/station.py` to use centralized rank**

In `v2/collectors/station.py`, add:

```python
from v2.observation_sources import OBSERVATION_SOURCE_PRIORITY, normalize_observation_source
```

Replace the local `source_map`, local `source_rank`, and `_mapped_source()` block with:

```python
        source_rank = OBSERVATION_SOURCE_PRIORITY

        def _mapped_source(source: str | None) -> str | None:
            return normalize_observation_source(source)
```

- [ ] **Step 4: Update `v2/redis_client.py` to use the same rank**

In `v2/redis_client.py`, add:

```python
from v2.observation_sources import OBSERVATION_SOURCE_PRIORITY, normalize_observation_source
```

Replace the local `source_map`, local `source_rank`, and `_mapped_source()` logic in `hydrate_observations()` with:

```python
        source_rank = OBSERVATION_SOURCE_PRIORITY
```

and:

```python
        def _mapped_source(row) -> str | None:
            raw_source = row["source"] if "source" in row.keys() else None
            return normalize_observation_source(raw_source)
```

- [ ] **Step 5: Run source and station tests**

Run:

```bash
uv run pytest tests/test_observation_sources.py tests/test_async_station_collector.py -q --no-cov
```

Expected: PASS.

## Task 3: Downgrade NWS Source Confidence

**Files:**
- Modify: `v2/config.py`
- Modify: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Add NWS confidence test**

In `tests/test_d0_xgb_running_max_policy.py`, extend `test_d0_xgb_can_keep_open_meteo_shadow_quality_when_live_block_disabled`:

```python
    assert v2cfg.d0_xgb_source_quality("nws_latest", 10) == "reduced"
    assert reject_reason(observed_max_source="nws_latest", observed_max_age_min=10) is None
```

Add a new test:

```python
def test_d0_xgb_keeps_iem_and_metar_full_confidence() -> None:
    assert v2cfg.d0_xgb_source_quality("iem_asos", 10) == "full"
    assert v2cfg.d0_xgb_source_quality("metar", 10) == "full"
    assert v2cfg.d0_xgb_source_quality("wu_intraday", 10) == "full"
```

- [ ] **Step 2: Run policy test to verify NWS currently fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py::test_d0_xgb_can_keep_open_meteo_shadow_quality_when_live_block_disabled -q --no-cov
```

Expected: FAIL because NWS is currently classified as `full`.

- [ ] **Step 3: Update `v2/config.py` source confidence**

In `v2/config.py`, add:

```python
from v2.observation_sources import (
    D0_FULL_CONFIDENCE_SOURCES,
    D0_REDUCED_CONFIDENCE_SOURCES,
    normalize_observation_source,
)
```

Replace the source normalization and source groups in `d0_xgb_source_quality()` with:

```python
    source = normalize_observation_source(observed_max_source)
```

and:

```python
    if source in D0_FULL_CONFIDENCE_SOURCES:
        return "full"
    if source in D0_REDUCED_CONFIDENCE_SOURCES:
        return "reduced"
```

- [ ] **Step 4: Run D0 policy tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q --no-cov
```

Expected: PASS.

## Task 4: Update Ops Documentation

**Files:**
- Modify: `docs/OPS_COMMANDS.md`
- Modify: `docs/RECURRING_ANALYTICS.md`

- [ ] **Step 1: Update source recommendation text**

In `docs/OPS_COMMANDS.md` and `docs/RECURRING_ANALYTICS.md`, make the implemented source posture explicit:

```text
D0 running-max source posture: WU intraday is rank 0 only when fresh and actually wired; otherwise prefer IEM/ASOS, then METAR, then reduced-confidence NWS latest, then Open-Meteo proxy. Open-Meteo remains blocked for live D0 XGB by default.
```

- [ ] **Step 2: Verify docs mention the exact source order**

Run:

```bash
rg -n "IEM/ASOS.*METAR.*NWS|Open-Meteo remains blocked" docs/OPS_COMMANDS.md docs/RECURRING_ANALYTICS.md
```

Expected: both docs contain the implemented order.

## Task 5: Full Verification

**Files:**
- No code changes.

- [ ] **Step 1: Run focused regression**

Run:

```bash
uv run pytest \
  tests/test_observation_sources.py \
  tests/test_async_station_collector.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 2: Run E2E/ops-facing regression**

Run:

```bash
uv run pytest \
  tests/test_signal_engine_d0_xgb_dispatch.py \
  tests/test_signal_engine_d0_xgb_source_metadata.py \
  tests/test_recurring_analytics.py \
  tests/test_ops_skills_docs.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 3: Run live health checks**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

Expected: `/health` reports `Overall: GO`; `/validate` reports `VERDICT: PASS`.

- [ ] **Step 4: Summarize status**

Summarize:

```text
- WU intraday remains supported as rank 0 but is not currently wired into v2 Redis/signals.
- IEM/ASOS now outranks METAR.
- METAR now outranks NWS.
- NWS is reduced-confidence, so it is size-downgraded if it is the only fallback source.
- Open-Meteo remains proxy and blocked for live D0 by default.
```

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Covers approved Option A: prefer IEM/METAR, downgrade NWS, keep WU future rank 0, keep Open-Meteo proxy blocked |
| Placeholder scan | No TBD/TODO/fill-in placeholders |
| Type consistency | Uses `normalize_observation_source()`, `observation_source_rank()`, `OBSERVATION_SOURCE_PRIORITY`, and confidence set names consistently |
| Dirty worktree safety | Plan avoids unrelated dirty files except docs that already contain source posture text |
