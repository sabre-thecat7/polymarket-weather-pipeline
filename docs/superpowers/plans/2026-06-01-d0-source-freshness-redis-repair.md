# D0 Source Freshness Redis Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair D0 XGB source freshness by making Redis select fresh allowed observations over stale source priority, and disable live NO fixed TP while keeping YES lotto TP live.

**Architecture:** The station collector will maintain source-specific Redis running-max state and choose the selected live source from fresh allowed candidates before source priority. TP policy will add a small config gate so NO fixed TP is not selected for new live NO positions and existing NO fixed TP positions do not submit live fixed-harvest exits. Recurring analytics will expose Redis-stale-but-database-fresh cases so this failure mode is visible without manual inspection.

**Tech Stack:** Python 3.14, Redis hash metadata, SQLite `station_obs_hourly`, pytest, existing V2 collector/OMS/position-manager modules.

---

## File Structure

| File | Responsibility |
|---|---|
| `v2/collectors/station.py` | Redis observation source selection and source-specific running-max persistence |
| `tests/test_async_station_collector.py` | Regression tests for fresh METAR replacing stale IEM and source-specific max preservation |
| `v2/config.py` | Runtime flag for NO fixed TP live execution |
| `v2/tp_policy.py` | New-order TP segment selection and fixed TP execution eligibility helpers |
| `v2/position_manager.py` | Primary fixed-harvest TP execution gate |
| `v2/exit_monitor.py` | Fallback fixed-harvest TP execution gate |
| `tests/test_tp_policy.py` | Unit tests for NO TP disabled and YES TP still enabled |
| `tests/test_position_manager.py` | Primary TP execution test for existing NO fixed TP positions |
| `tests/test_exit_monitor_fallback.py` | Fallback TP execution test for existing NO fixed TP positions |
| `scripts/report_d0_source_freshness.py` | Redis-vs-DB source freshness mismatch analytics |
| `tests/test_d0_source_freshness_report.py` | Analytics tests for `redis_stale_but_db_fresh_count` |
| `docs/RECURRING_ANALYTICS.md` | Document new source freshness fields and NO TP monitoring |
| `docs/OPS_COMMANDS.md` | Add operator note for source freshness repair checks |

---

### Task 1: Add Redis Source Selection Regression Tests

**Files:**
- Modify: `tests/test_async_station_collector.py`
- Modify later: `v2/collectors/station.py`

- [ ] **Step 1: Add test for existing stale IEM replaced by fresh METAR**

Append this test near the existing `test_store_redis_uses_fresh_metar_over_stale_existing_iem` tests in `tests/test_async_station_collector.py`:

```python
@pytest.mark.asyncio
async def test_store_redis_replaces_stale_existing_iem_with_fresh_metar_source_state(
    monkeypatch,
):
    fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
    _pin_station_collector_now(monkeypatch, fixed_now)
    collector = AsyncStationCollector()
    collector.get_cities = lambda: {
        "NYC": {
            "temperature_unit": "fahrenheit",
            "primary_station": "KLGA",
            "tz": "America/New_York",
        }
    }
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)

    redis = AsyncMock()
    redis.hset = AsyncMock()
    redis.expire = AsyncMock()
    redis.hdel = AsyncMock()
    redis.hgetall = AsyncMock(
        return_value={
            "max_so_far": "94.0",
            "observed_max_source": "iem_asos",
            "observed_market_local_date": "2026-05-14",
            "latest_source": "iem_asos",
            "latest_time": "2026-05-14T19:10:00+00:00",
            "latest_temp": "94.0",
            "source_max_so_far_iem_asos": "94.0",
            "source_latest_time_iem_asos": "2026-05-14T19:10:00+00:00",
            "source_latest_temp_iem_asos": "94.0",
            "source_market_local_date_iem_asos": "2026-05-14",
            "source_max_so_far_metar": "88.0",
            "source_latest_time_metar": "2026-05-14T18:30:00+00:00",
            "source_latest_temp_metar": "88.0",
            "source_market_local_date_metar": "2026-05-14",
        }
    )

    records = [
        ParsedRecord(
            fields={
                "station": "KLGA",
                "obs_time": "2026-05-14T19:50:00+00:00",
                "source": "metar",
                "temp_f": 90.0,
            },
            meta={"temp_c": None},
        )
    ]

    await collector.store_redis(redis, "NYC", records)

    mapping = redis.hset.call_args[1]["mapping"]
    assert mapping["observed_max_source"] == "metar"
    assert mapping["latest_source"] == "metar"
    assert mapping["latest_time"] == "2026-05-14T19:50:00+00:00"
    assert mapping["latest_temp"] == "90.0"
    assert mapping["max_so_far"] == "90.0"
    assert mapping["source_max_so_far_iem_asos"] == "94.0"
    assert mapping["source_max_so_far_metar"] == "90.0"
```

- [ ] **Step 2: Add test that fresh IEM still beats fresh METAR**

Append this test in the same file:

```python
@pytest.mark.asyncio
async def test_store_redis_keeps_fresh_iem_over_fresh_metar(monkeypatch):
    fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
    _pin_station_collector_now(monkeypatch, fixed_now)
    collector = AsyncStationCollector()
    collector.get_cities = lambda: {
        "NYC": {
            "temperature_unit": "fahrenheit",
            "primary_station": "KLGA",
            "tz": "America/New_York",
        }
    }
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)

    redis = AsyncMock()
    redis.hset = AsyncMock()
    redis.expire = AsyncMock()
    redis.hgetall = AsyncMock(return_value={})
    redis.hdel = AsyncMock()

    records = [
        ParsedRecord(
            fields={
                "station": "KLGA",
                "obs_time": "2026-05-14T19:50:00+00:00",
                "source": "iem",
                "temp_f": 80.0,
            },
            meta={"temp_c": None},
        ),
        ParsedRecord(
            fields={
                "station": "KLGA",
                "obs_time": "2026-05-14T19:55:00+00:00",
                "source": "metar",
                "temp_f": 81.0,
            },
            meta={"temp_c": None},
        ),
    ]

    await collector.store_redis(redis, "NYC", records)

    mapping = redis.hset.call_args[1]["mapping"]
    assert mapping["observed_max_source"] == "iem_asos"
    assert mapping["latest_source"] == "iem_asos"
    assert mapping["max_so_far"] == "80.0"
    assert mapping["source_max_so_far_iem_asos"] == "80.0"
    assert mapping["source_max_so_far_metar"] == "81.0"
```

- [ ] **Step 3: Run the two tests to verify they fail**

Run:

```bash
uv run python -m pytest \
  tests/test_async_station_collector.py::test_store_redis_replaces_stale_existing_iem_with_fresh_metar_source_state \
  tests/test_async_station_collector.py::test_store_redis_keeps_fresh_iem_over_fresh_metar \
  -q
```

Expected: both tests fail because `source_max_so_far_*` fields are not written and stale existing IEM can still control selected metadata.

---

### Task 2: Implement Source-Specific Redis State and Fresh-First Selection

**Files:**
- Modify: `v2/collectors/station.py`
- Test: `tests/test_async_station_collector.py`

- [ ] **Step 1: Import dataclass**

Change the imports at the top of `v2/collectors/station.py` from:

```python
import asyncio
import csv
import io
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo
```

to:

```python
import asyncio
import csv
import io
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo
```

- [ ] **Step 2: Add private source-state helpers**

Insert this code above `class AsyncStationCollector(AsyncCollector):`:

```python
@dataclass
class _ObsSourceState:
    source: str
    max_temp: float
    latest_temp: float
    latest_time: str
    latest_dt: datetime | None
    local_date: str


def _source_state_field(source: str, suffix: str) -> str:
    return f"source_{suffix}_{source}"
```

- [ ] **Step 3: Replace the ranked source selection block in `store_redis`**

In `v2/collectors/station.py`, inside `store_redis`, replace the block beginning at:

```python
        ranked_items = [
            item
            for item in obs_items
            if item["source"] is not None and item["source"] in source_rank
        ]
```

and ending just before:

```python
        async with _obs_redis_lock(key):
```

with this code:

```python
        ranked_items = [
            item
            for item in obs_items
            if item["source"] is not None and item["source"] in source_rank
        ]
        if not ranked_items:
            max_item = max(obs_items, key=lambda item: item["temp"])
            observed_source = max_item["source"]
            source_states: dict[str, _ObsSourceState] = {}
        else:
            source_groups: dict[str, list[dict]] = {}
            for item in ranked_items:
                source_groups.setdefault(item["source"], []).append(item)

            def _latest_source_item(items: list[dict]) -> dict:
                return max(
                    items,
                    key=lambda item: (
                        item["obs_dt"] or datetime.min.replace(tzinfo=timezone.utc),
                        item["seq"],
                    ),
                )

            source_states = {}
            for source, items in source_groups.items():
                max_item = max(items, key=lambda item: item["temp"])
                latest_item_for_source = _latest_source_item(items)
                latest_time_for_source = (
                    latest_item_for_source["obs_dt"].isoformat()
                    if latest_item_for_source["obs_dt"]
                    else latest_item_for_source["obs_time"]
                )
                source_states[source] = _ObsSourceState(
                    source=source,
                    max_temp=float(max_item["temp"]),
                    latest_temp=float(latest_item_for_source["temp"]),
                    latest_time=latest_time_for_source,
                    latest_dt=latest_item_for_source["obs_dt"],
                    local_date=local_today,
                )

            fresh_sources = [
                source
                for source, state in source_states.items()
                if source in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES
                and _is_fresh(state.latest_dt)
            ]
            candidate_sources = fresh_sources or list(source_states)
            best_rank = min(source_rank[source] for source in candidate_sources)
            best_sources = [
                source for source in candidate_sources if source_rank[source] == best_rank
            ]
            observed_source = min(best_sources, key=lambda source: source_rank[source])
```

- [ ] **Step 4: Merge source-specific existing Redis state inside the Redis lock**

Inside the `async with _obs_redis_lock(key):` block, after `_get_existing` is defined and before `existing_date = _get_existing("observed_market_local_date")`, insert:

```python
            def _existing_source_state(source: str) -> _ObsSourceState | None:
                existing_source_date = _get_existing(_source_state_field(source, "market_local_date"))
                if existing_source_date != local_today:
                    return None
                existing_source_max = _get_existing(_source_state_field(source, "max_so_far"))
                existing_source_latest_time = _get_existing(_source_state_field(source, "latest_time"))
                existing_source_latest_temp = _get_existing(_source_state_field(source, "latest_temp"))
                if (
                    existing_source_max is None
                    or existing_source_latest_time is None
                    or existing_source_latest_temp is None
                ):
                    return None
                try:
                    return _ObsSourceState(
                        source=source,
                        max_temp=float(existing_source_max),
                        latest_temp=float(existing_source_latest_temp),
                        latest_time=str(existing_source_latest_time),
                        latest_dt=_obs_dt(str(existing_source_latest_time), source),
                        local_date=local_today,
                    )
                except (TypeError, ValueError):
                    return None

            for source in tuple(v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES) + (
                "nws_latest",
                "open_meteo_proxy",
            ):
                existing_state = _existing_source_state(source)
                if existing_state is None:
                    continue
                current_state = source_states.get(source)
                if current_state is None:
                    source_states[source] = existing_state
                    continue
                if existing_state.max_temp > current_state.max_temp:
                    current_state.max_temp = existing_state.max_temp
                if (
                    current_state.latest_dt is None
                    or (
                        existing_state.latest_dt is not None
                        and existing_state.latest_dt > current_state.latest_dt
                    )
                ):
                    current_state.latest_temp = existing_state.latest_temp
                    current_state.latest_time = existing_state.latest_time
                    current_state.latest_dt = existing_state.latest_dt

            if source_states:
                fresh_sources = [
                    source
                    for source, state in source_states.items()
                    if source in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES
                    and _is_fresh(state.latest_dt)
                ]
                candidate_sources = fresh_sources or list(source_states)
                best_rank = min(source_rank.get(source, 999) for source in candidate_sources)
                best_sources = [
                    source
                    for source in candidate_sources
                    if source_rank.get(source, 999) == best_rank
                ]
                observed_source = min(best_sources, key=lambda source: source_rank.get(source, 999))
```

- [ ] **Step 5: Replace existing stale-source preservation logic**

Still inside the Redis lock, replace the old block from:

```python
            existing_date = _get_existing("observed_market_local_date")
```

through the end of the `if use_existing_latest:` block with:

```python
            selected_state = source_states.get(observed_source) if observed_source else None
            if selected_state is not None:
                max_temp = selected_state.max_temp
                latest_time = selected_state.latest_time
                latest_temp = str(selected_state.latest_temp)
                latest_source = selected_state.source
            else:
                max_item = max(obs_items, key=lambda item: item["temp"])
                latest_item = max(
                    obs_items,
                    key=lambda item: (
                        item["obs_dt"] or datetime.min.replace(tzinfo=timezone.utc),
                        item["seq"],
                    ),
                )
                max_temp = max_item["temp"]
                latest_time = (
                    latest_item["obs_dt"].isoformat()
                    if latest_item["obs_dt"]
                    else latest_item["obs_time"]
                )
                latest_temp = str(latest_item["temp"])
                latest_source = observed_source
```

- [ ] **Step 6: Add source-specific fields to the Redis mapping**

Immediately after:

```python
            if latest_source and latest_time:
                mapping["latest_source"] = latest_source
```

insert:

```python
            for source, state in source_states.items():
                mapping[_source_state_field(source, "max_so_far")] = str(state.max_temp)
                mapping[_source_state_field(source, "latest_time")] = state.latest_time
                mapping[_source_state_field(source, "latest_temp")] = str(state.latest_temp)
                mapping[_source_state_field(source, "market_local_date")] = state.local_date
```

- [ ] **Step 7: Extend tracked fields so stale source fields are written**

Replace:

```python
            tracked_fields = (
                "observed_max_source",
                "latest_source",
                "latest_time",
                "latest_temp",
                "observed_market_local_date",
                "max_so_far",
            )
```

with:

```python
            tracked_fields = (
                "observed_max_source",
                "latest_source",
                "latest_time",
                "latest_temp",
                "observed_market_local_date",
                "max_so_far",
            ) + tuple(
                field
                for source in source_states
                for field in (
                    _source_state_field(source, "max_so_far"),
                    _source_state_field(source, "latest_time"),
                    _source_state_field(source, "latest_temp"),
                    _source_state_field(source, "market_local_date"),
                )
            )
```

- [ ] **Step 8: Run station collector tests**

Run:

```bash
uv run python -m pytest tests/test_async_station_collector.py -q
```

Expected: all tests in `tests/test_async_station_collector.py` pass.

- [ ] **Step 9: Commit source-selection repair**

Run:

```bash
git add v2/collectors/station.py tests/test_async_station_collector.py
git commit -m "fix: repair d0 source freshness redis selection"
```

Expected: commit succeeds and does not include unrelated files.

---

### Task 3: Disable Live NO Fixed TP While Keeping YES TP

**Files:**
- Modify: `v2/config.py`
- Modify: `v2/tp_policy.py`
- Modify: `v2/position_manager.py`
- Modify: `v2/exit_monitor.py`
- Test: `tests/test_tp_policy.py`
- Test: `tests/test_position_manager.py`
- Test: `tests/test_exit_monitor_fallback.py`

- [ ] **Step 1: Add TP policy tests**

Append these tests to `tests/test_tp_policy.py`:

```python
def test_d0_xgb_no_fixed_tp_disabled_by_default(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED", False, raising=False)
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.60,
        "edge": -0.12,
        "observed_max_source": "metar",
        "observed_max_age_min": 5.0,
    }

    assert select_tp_segment_for_order(order) is None


def test_d0_xgb_no_fixed_tp_can_be_enabled_by_config(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED", True, raising=False)
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.60,
        "edge": -0.12,
        "observed_max_source": "metar",
        "observed_max_age_min": 5.0,
    }

    assert select_tp_segment_for_order(order) == D0_XGB_NO_FIXED_TP


def test_d0_xgb_yes_lotto_fixed_tp_stays_enabled(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED", False, raising=False)
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "YES",
        "price": 0.08,
        "edge": 0.16,
        "observed_max_source": "metar",
        "observed_max_age_min": 5.0,
    }

    assert select_tp_segment_for_order(order) == D0_XGB_YES_LOTTO_FIXED_TP
```

Add this import if it is missing:

```python
from v2 import config as v2cfg
from v2.tp_policy import D0_XGB_NO_FIXED_TP, D0_XGB_YES_LOTTO_FIXED_TP
```

- [ ] **Step 2: Run TP policy tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_tp_policy.py -q
```

Expected: the first test fails because NO fixed TP is still selected by default.

- [ ] **Step 3: Add config flag**

In `v2/config.py`, near the D0 XGB source and router config, add:

```python
V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED = _env_bool_strict(
    "V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED",
    False,
)
```

- [ ] **Step 4: Add TP execution helper and disable NO segment selection**

In `v2/tp_policy.py`, add this helper below `is_activation_harvest_segment`:

```python
def fixed_tp_live_execution_enabled(segment: str | None, mode: str | None) -> bool:
    if str(mode or "").strip().lower() != "live":
        return True
    if segment == D0_XGB_NO_FIXED_TP:
        return bool(v2cfg.V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED)
    return True
```

Then in `select_tp_segment_for_order`, immediately before:

```python
    return D0_XGB_NO_FIXED_TP
```

insert:

```python
    if not v2cfg.V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED:
        return None
```

- [ ] **Step 5: Gate primary TP execution**

In `v2/position_manager.py`, update the import from `v2.tp_policy` to include `fixed_tp_live_execution_enabled`.

In `_submit_activation_harvest_exit_if_needed`, immediately after the existing `is_activation_harvest_segment` check, insert:

```python
        if not fixed_tp_live_execution_enabled(pos.get("exit_strategy"), pos.get("mode")):
            record_block("blocked:execution_gate")
            return None, None
```

Expected behavior: open live positions labeled `d0_xgb_no_fixed_tp` produce a blocked TP event instead of a live SELL.

- [ ] **Step 6: Gate fallback TP execution**

In `v2/exit_monitor.py`, update the import from `v2.tp_policy` inside `_maybe_submit_fallback_fixed_tp_exit` to include `fixed_tp_live_execution_enabled`.

Immediately after:

```python
    if not is_activation_harvest_segment(pos.get("exit_strategy")):
        return "skip", None
```

insert:

```python
    if not fixed_tp_live_execution_enabled(pos.get("exit_strategy"), pos.get("mode")):
        record_event(
            event_type="exit_blocked",
            current_price=0.0,
            order_id=None,
            order_status="blocked:execution_gate",
        )
        return "blocked", None
```

- [ ] **Step 7: Add position-manager regression test**

Append this test method inside `class TestD0XgbFixedHarvestExecution` in `tests/test_position_manager.py`:

```python
    def test_live_no_fixed_tp_execution_disabled_records_execution_gate(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED", False, raising=False)
        db_path = self._create_db(
            tmp_path,
            entry_price=0.60,
            cost_basis=60.0,
            exit_strategy="d0_xgb_no_fixed_tp",
            tp_activation=1.05,
            tp_pullback=0.0,
        )
        submitted = []

        def submitter(pos, *, exit_price, take_pct, exit_reason, wait_for_post=False):
            submitted.append((pos["id"], exit_price, take_pct, exit_reason, wait_for_post))
            return {"id": 101, "status": "acked", "clob_order_id": "clob-101"}

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, current_yes_price=0.35)

        conn = sqlite3.connect(db_path)
        events = conn.execute(
            "SELECT event_type, order_status FROM v2_tp_events ORDER BY id"
        ).fetchall()
        conn.close()

        assert result["activated"] is True
        assert result["exit_order_submitted"] is False
        assert submitted == []
        assert events[-1] == ("exit_blocked", "blocked:execution_gate")
```

- [ ] **Step 8: Add fallback monitor regression test**

Append this test to `tests/test_exit_monitor_fallback.py` near `test_sweep_submits_no_fixed_tp_exit_from_yes_snapshot`:

```python
@pytest.mark.asyncio
async def test_fallback_blocks_live_no_fixed_tp_when_disabled(monkeypatch, fallback_db):
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED", False, raising=False)
    pos_id = _seed_position(
        fallback_db,
        side="NO",
        tp_activation=1.05,
        tp_activated=0,
        trail_peak=0.58,
        entry_price=0.58,
        exit_strategy="d0_xgb_no_fixed_tp",
    )
    submitted = []

    async def fake_get_snapshot(city, market_date, bucket):
        return 0.38

    async def fake_get_executable_exit_price(position):
        assert position["id"] == pos_id
        return {"price": 0.61, "source": "mock_book", "reason": None}

    async def fake_submit_exit_order(
        position, *, exit_price, take_pct, exit_reason, wait_for_post=False
    ):
        submitted.append((position["id"], exit_price, take_pct, exit_reason, wait_for_post))
        return {"id": 9003, "status": "acked", "clob_order_id": "clob-9003"}

    with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
        result = await _snapshot_fallback_sweep_impl(
            last_rt_ts={"TOK_TORONTO_19C": 0.0},
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
            get_executable_exit_price=fake_get_executable_exit_price,
            submit_exit_order=fake_submit_exit_order,
        )

    assert result["activated"] == 1
    assert result["exit_orders"] == 0
    assert result["exit_blocked"] == 1
    assert submitted == []

    ev = fallback_db._conn.execute(
        "SELECT event_type, order_status FROM v2_tp_events WHERE position_id=? ORDER BY id",
        (pos_id,),
    ).fetchall()
    assert ev[-1] == ("exit_blocked", "blocked:execution_gate")
```

- [ ] **Step 9: Run TP-related tests**

Run:

```bash
uv run python -m pytest \
  tests/test_tp_policy.py \
  tests/test_position_manager.py \
  tests/test_exit_monitor_fallback.py \
  -q
```

Expected: tests pass.

- [ ] **Step 10: Commit NO TP disable**

Run:

```bash
git add v2/config.py v2/tp_policy.py v2/position_manager.py v2/exit_monitor.py \
  tests/test_tp_policy.py tests/test_position_manager.py tests/test_exit_monitor_fallback.py
git commit -m "fix: disable live d0 xgb no fixed tp"
```

Expected: commit succeeds and YES lotto TP tests still pass.

---

### Task 4: Add Redis-vs-DB Freshness Analytics

**Files:**
- Modify: `scripts/report_d0_source_freshness.py`
- Test: `tests/test_d0_source_freshness_report.py`

- [ ] **Step 1: Add analytics test**

Append this test to `tests/test_d0_source_freshness_report.py`:

```python
def test_summarize_redis_obs_counts_db_fresh_replacement() -> None:
    rows = [
        {
            "city": "Dallas",
            "observed_max_source": "iem_asos",
            "latest_source": "iem_asos",
            "observed_max_age_min": 65.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 5.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T20:00:00+00:00",
        },
        {
            "city": "London",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 5.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 5.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T20:00:00+00:00",
        },
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["redis_stale_but_db_fresh_count"] == 1
    assert summary["redis_stale_but_db_fresh_rows"] == [
        {
            "city": "Dallas",
            "redis_source": "iem_asos",
            "redis_age_min": 65.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 5.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T20:00:00+00:00",
        }
    ]
```

- [ ] **Step 2: Run analytics test and verify failure**

Run:

```bash
uv run python -m pytest tests/test_d0_source_freshness_report.py::test_summarize_redis_obs_counts_db_fresh_replacement -q
```

Expected: test fails because `redis_stale_but_db_fresh_count` is not in the summary.

- [ ] **Step 3: Extend summary calculation**

In `scripts/report_d0_source_freshness.py`, inside `summarize_redis_obs`, initialize:

```python
    redis_stale_but_db_fresh_rows = []
```

Inside the row loop, after `issue = source_issue(enriched)`, add:

```python
        db_best_source = normalize_observation_source(enriched.get("db_best_fresh_source"))
        db_best_age = enriched.get("db_best_fresh_age_min")
        redis_age = enriched.get("observed_max_age_min")
        redis_is_stale = (
            redis_age is None
            or redis_age > v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN
            or redis_age < 0
        )
        db_is_fresh = (
            db_best_source in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES
            and db_best_age is not None
            and 0 <= float(db_best_age) <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN
        )
        if redis_is_stale and db_is_fresh:
            redis_stale_but_db_fresh_rows.append(
                {
                    "city": enriched.get("city"),
                    "redis_source": source,
                    "redis_age_min": redis_age,
                    "db_best_fresh_source": db_best_source,
                    "db_best_fresh_age_min": db_best_age,
                    "db_best_fresh_latest_time_utc": enriched.get(
                        "db_best_fresh_latest_time_utc"
                    ),
                }
            )
```

In the returned dictionary, add:

```python
        "redis_stale_but_db_fresh_count": len(redis_stale_but_db_fresh_rows),
        "redis_stale_but_db_fresh_rows": redis_stale_but_db_fresh_rows,
```

- [ ] **Step 4: Add DB lookup helper**

In `scripts/report_d0_source_freshness.py`, add imports:

```python
import sqlite3
from datetime import timedelta

import config as app_cfg
from collectors.db import get_db
from v2.observation_sources import observation_source_rank
```

Add this helper above `load_redis_obs`:

```python
def load_db_fresh_sources(now: datetime | None = None) -> dict[str, dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=2)
    conn = get_db()
    conn.row_factory = sqlite3.Row
    out: dict[str, dict[str, Any]] = {}
    try:
        for city in sorted(v2cfg.ROOT_CITIES):
            city_cfg = app_cfg.CITIES.get(city, {})
            stations = set()
            primary_station = city_cfg.get("primary_station")
            if primary_station:
                stations.add(str(primary_station))
            for station in (city_cfg.get("stations") or {}):
                stations.add(str(station))
            if not stations:
                continue
            placeholders = ",".join("?" for _ in stations)
            rows = conn.execute(
                f"""
                SELECT station, obs_time, source
                FROM station_obs_hourly
                WHERE station IN ({placeholders})
                  AND obs_time >= ?
                  AND source IN ('iem', 'metar')
                ORDER BY obs_time DESC
                """,
                [*sorted(stations), cutoff.strftime("%Y-%m-%d %H:%M:%S")],
            ).fetchall()
            best = None
            for row in rows:
                source = normalize_observation_source(row["source"])
                if source not in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES:
                    continue
                age = age_from_latest_time(row["obs_time"], now=now)
                if age is None or age > v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
                    continue
                candidate = {
                    "db_best_fresh_source": source,
                    "db_best_fresh_age_min": round(age, 2),
                    "db_best_fresh_latest_time_utc": _parse_time(row["obs_time"]).isoformat(),
                }
                if best is None:
                    best = candidate
                    continue
                best_source = normalize_observation_source(best["db_best_fresh_source"])
                if (
                    observation_source_rank(source)
                    < observation_source_rank(best_source)
                ):
                    best = candidate
            if best:
                out[city] = best
    finally:
        conn.close()
    return out
```

- [ ] **Step 5: Enrich Redis rows with DB freshness**

In `load_redis_obs`, after `now = datetime.now(timezone.utc)`, add:

```python
    db_fresh_sources = load_db_fresh_sources(now)
```

Before appending each row, create:

```python
        db_fresh = db_fresh_sources.get(city, {})
```

Then include these fields in the appended row:

```python
                "db_best_fresh_source": db_fresh.get("db_best_fresh_source"),
                "db_best_fresh_age_min": db_fresh.get("db_best_fresh_age_min"),
                "db_best_fresh_latest_time_utc": db_fresh.get("db_best_fresh_latest_time_utc"),
```

- [ ] **Step 6: Render the new analytics in Markdown**

In `render_md`, after the summary bullet for `Alert`, add:

```python
        f"- Redis stale but DB fresh count: {summary['redis_stale_but_db_fresh_count']}",
```

After the main city table, append:

```python
    stale_rows = summary.get("redis_stale_but_db_fresh_rows", [])
    lines.extend(
        [
            "",
            "## Redis Stale But DB Fresh",
            "",
            "| City | Redis source | Redis age min | DB fresh source | DB fresh age min | DB fresh latest time |",
            "|---|---|---:|---|---:|---|",
        ]
    )
    if stale_rows:
        for row in stale_rows:
            lines.append(
                "| {city} | {redis_source} | {redis_age} | {db_source} | {db_age} | {db_time} |".format(
                    city=row["city"],
                    redis_source=row["redis_source"],
                    redis_age=row["redis_age_min"],
                    db_source=row["db_best_fresh_source"],
                    db_age=row["db_best_fresh_age_min"],
                    db_time=row["db_best_fresh_latest_time_utc"],
                )
            )
    else:
        lines.append("| None |  |  |  |  |  |")
```

- [ ] **Step 7: Run analytics tests**

Run:

```bash
uv run python -m pytest tests/test_d0_source_freshness_report.py -q
```

Expected: all tests pass.

- [ ] **Step 8: Run source freshness report locally**

Run:

```bash
uv run python -m scripts.report_d0_source_freshness --format md
```

Expected: report includes `Redis stale but DB fresh count` and the `Redis Stale But DB Fresh` table.

- [ ] **Step 9: Commit analytics**

Run:

```bash
git add scripts/report_d0_source_freshness.py tests/test_d0_source_freshness_report.py
git commit -m "feat: report redis db source freshness mismatches"
```

Expected: commit succeeds.

---

### Task 5: Update Recurring Analytics and Ops Docs

**Files:**
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] **Step 1: Update recurring analytics source freshness row**

In `docs/RECURRING_ANALYTICS.md`, update the `D0 source freshness snapshot` green/action text to include:

```markdown
Report green requires unhealthy source pct at or under 40%, stale `>15m` cities at or under 40%, and `redis_stale_but_db_fresh_count == 0`; unhealthy includes stale, unknown, and invalid/future ages. Full source gate review also cross-checks `d0_xgb_live_24h` for no accepted D0 XGB live orders outside WU/IEM/METAR and collector logs for no repeated IEM 429 cluster blocking fresh US obs.
```

Also update the event-driven `D0 source freshness snapshot` row with the same `redis_stale_but_db_fresh_count == 0` language.

- [ ] **Step 2: Update TP analytics row**

In `docs/RECURRING_ANALYTICS.md`, update the `D0 XGB TP vs hold` action text with:

```markdown
NO fixed TP is disabled for live execution; investigate if new live NO positions receive `d0_xgb_no_fixed_tp` or if live NO fixed-harvest SELL orders appear after this change.
```

- [ ] **Step 3: Update ops commands**

In `docs/OPS_COMMANDS.md`, add this source freshness note near the D0 source recommendation:

```markdown
| Redis-vs-DB freshness | Detects stale Redis source selection when DB has fresh METAR/IEM | Run `uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h`; green requires `redis_stale_but_db_fresh_count == 0` before interpreting stale-source rejects as true station cadence |
```

Add this TP note near D0 XGB live status:

```markdown
| D0 NO fixed TP | Live NO fixed TP is disabled | YES lotto fixed TP remains live; NO fixed TP labels are analytics/history only unless `V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED=true` |
```

- [ ] **Step 4: Run docs checks**

Run:

```bash
uv run python -m pytest tests/test_recurring_analytics.py tests/test_ops_skills_docs.py -q
```

Expected: docs-related tests pass.

- [ ] **Step 5: Commit docs**

Run:

```bash
git add docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md
git commit -m "docs: update d0 source freshness and no tp ops"
```

Expected: commit succeeds.

---

### Task 6: Full Verification and Live Restart

**Files:**
- No source files changed in this task.
- Runtime commands only.

- [ ] **Step 1: Run focused regression tests**

Run:

```bash
uv run python -m pytest \
  tests/test_async_station_collector.py \
  tests/test_d0_source_freshness_report.py \
  tests/test_tp_policy.py \
  tests/test_position_manager.py \
  tests/test_exit_monitor_fallback.py \
  tests/test_recurring_analytics.py \
  tests/test_ops_skills_docs.py \
  -q
```

Expected: all selected tests pass.

- [ ] **Step 2: Run D0 E2E tests**

Run:

```bash
uv run python -m pytest tests/test_e2e_d0_xgb_running_max.py -q
```

Expected: E2E D0 XGB tests pass.

- [ ] **Step 3: Run source freshness analytics before restart**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h
```

Expected: command exits `0` and writes a report under `reports/recurring/event/d0_source_freshness_2h/`.

- [ ] **Step 4: Restart V2**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
sleep 20
```

Expected: `launchctl` returns success and V2 restarts.

- [ ] **Step 5: Confirm only one V2 process**

Run:

```bash
pgrep -fl 'v2\.main|scheduler\.py'
launchctl list | rg 'com\.polymarket\.weather|com\.polymarket\.v2'
```

Expected: exactly one `v2.main` process and one scheduler process are present.

- [ ] **Step 6: Run health checks**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h
uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily
```

Expected:

- health check exits `0`
- validation exits `0` or reports only known non-blocking live artifacts
- source freshness report includes `redis_stale_but_db_fresh_count`
- TP report shows no new live NO fixed-harvest SELL path after deployment

- [ ] **Step 7: Commit final verification note if docs changed during verification**

If verification changes docs or generated tracked files, run:

```bash
git status --short
git add <tracked-doc-or-test-file-that-changed>
git commit -m "docs: record d0 source freshness verification"
```

Expected: no generated `reports/` files are committed unless they are already tracked and intentionally updated.

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Source freshness repair, NO TP disablement, analytics, docs, tests, and restart verification are covered |
| Placeholder scan | No task uses incomplete placeholder language |
| Type consistency | Source names use canonical `iem_asos`, `metar`, `nws_latest`, and `open_meteo_proxy`; TP segment names match `v2/tp_policy.py` |
| Scope | Single implementation plan is appropriate because all tasks serve the D0 source freshness repair and NO TP safety change |
