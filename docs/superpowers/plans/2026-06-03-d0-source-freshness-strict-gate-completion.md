# D0 Source Freshness Strict Gate Completion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep D0 XGB live with the hard `<=15m` source-age gate while adding proof that METAR/IEM freshness collection is running and measuring shadow `<=30m` opportunity without routing it live.

**Architecture:** Reuse the existing METAR fast collector, IEM batch helper, Redis observation keys, and recurring analytics. Add a small source-status telemetry module, wire METAR/IEM status into Redis, extend D0 source freshness reports and D0 XGB live metrics with source-age opportunity buckets, and update docs. Live routing remains unchanged.

**Tech Stack:** Python, asyncio, Redis, SQLite, existing V2 collectors, pytest, recurring analytics.

---

## File Structure

| File | Responsibility |
|---|---|
| `v2/source_freshness_status.py` | New shared Redis status writer/reader for METAR fast and IEM batch source collectors |
| `v2/collectors/metar_fast.py` | Write METAR fast cycle status after success, cache fallback, empty result, or failure |
| `v2/collectors/station.py` | Write IEM batch network/cooldown status during station collector cycles |
| `scripts/report_d0_source_freshness.py` | Add collector status, age opportunity buckets, and shadow 30m source counts |
| `scripts/report_d0_xgb_running_max_metrics.py` | Add shadow 30m candidate counts for rejected D0 XGB candidates |
| `docs/RECURRING_ANALYTICS.md` | Document strict live gate and shadow 30m analysis |
| `docs/OPS_COMMANDS.md` | Add interpretation guidance for source freshness status |
| `tests/test_source_freshness_status.py` | Unit tests for status writer/reader |
| `tests/test_metar_fast_collector.py` | Regression tests for METAR status writes |
| `tests/test_async_station_collector.py` | Regression tests for IEM batch status writes |
| `tests/test_d0_source_freshness_report.py` | Tests for collector status and age buckets |
| `tests/test_d0_xgb_running_max_metrics.py` | Tests for shadow 30m candidate counts |

## Guardrails

- Do not loosen live D0 XGB age above `V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN == 15.0`.
- Do not allow `nws_latest` or `open_meteo_proxy` live.
- Do not change D0 sizing, TP behavior, city lists, bankroll, wallet mode, or edge gates.
- Treat `<=30m` only as shadow analytics.
- Do not commit unrelated untracked files.

---

### Task 1: Add Source Freshness Status Helper

**Files:**
- Create: `v2/source_freshness_status.py`
- Create: `tests/test_source_freshness_status.py`

- [ ] **Step 1: Write failing tests**

Create `tests/test_source_freshness_status.py`:

```python
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from v2.source_freshness_status import (
    KEY_PREFIX,
    read_source_status,
    source_status_key,
    write_source_status,
)


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.expirations = {}

    async def hset(self, key, mapping):
        self.data.setdefault(key, {}).update(mapping)

    async def expire(self, key, ttl):
        self.expirations[key] = ttl

    async def hgetall(self, key):
        return dict(self.data.get(key, {}))


class FailingRedis:
    async def hset(self, key, mapping):
        raise RuntimeError("redis unavailable")

    async def expire(self, key, ttl):
        raise RuntimeError("redis unavailable")


@pytest.mark.asyncio
async def test_write_source_status_normalizes_values():
    redis = FakeRedis()
    now = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)

    await write_source_status(
        redis,
        "metar_fast",
        now=now,
        status="ok",
        fields={
            "cities_attempted": 50,
            "rows_inserted": 12,
            "payload_source": "api",
            "bad_none": None,
        },
    )

    key = source_status_key("metar_fast")
    assert key == f"{KEY_PREFIX}:metar_fast"
    assert redis.data[key]["collector"] == "metar_fast"
    assert redis.data[key]["last_cycle_ts_utc"] == "2026-06-03T12:00:00+00:00"
    assert redis.data[key]["status"] == "ok"
    assert redis.data[key]["cities_attempted"] == "50"
    assert redis.data[key]["rows_inserted"] == "12"
    assert redis.data[key]["payload_source"] == "api"
    assert "bad_none" not in redis.data[key]
    assert redis.expirations[key] == 172800


@pytest.mark.asyncio
async def test_read_source_status_decodes_bytes():
    redis = FakeRedis()
    key = source_status_key("iem_batch")
    redis.data[key] = {b"collector": b"iem_batch", b"status": b"ok"}

    assert await read_source_status(redis, "iem_batch") == {
        "collector": "iem_batch",
        "status": "ok",
    }


@pytest.mark.asyncio
async def test_write_source_status_does_not_raise_on_redis_error():
    await write_source_status(
        FailingRedis(),
        "metar_fast",
        status="error",
        fields={"last_message": "api failed"},
    )
```

- [ ] **Step 2: Run tests and confirm failure**

Run:

```bash
uv run python -m pytest tests/test_source_freshness_status.py -q
```

Expected: FAIL with `ModuleNotFoundError: No module named 'v2.source_freshness_status'`.

- [ ] **Step 3: Implement helper**

Create `v2/source_freshness_status.py`:

```python
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

KEY_PREFIX = "pm:d0_source_collector_status"
DEFAULT_TTL_S = 172800


def source_status_key(collector: str) -> str:
    safe = str(collector or "").strip().lower().replace(" ", "_")
    return f"{KEY_PREFIX}:{safe}"


def _to_redis_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


async def write_source_status(
    redis: Any,
    collector: str,
    *,
    now: datetime | None = None,
    status: str,
    fields: dict[str, Any] | None = None,
    ttl_s: int = DEFAULT_TTL_S,
) -> None:
    now = now or datetime.now(timezone.utc)
    mapping: dict[str, str] = {
        "collector": str(collector),
        "last_cycle_ts_utc": now.astimezone(timezone.utc).isoformat(),
        "status": str(status),
    }
    for key, value in (fields or {}).items():
        redis_value = _to_redis_value(value)
        if redis_value is not None:
            mapping[str(key)] = redis_value
    redis_key = source_status_key(collector)
    try:
        await redis.hset(redis_key, mapping=mapping)
        await redis.expire(redis_key, ttl_s)
    except Exception as exc:
        log.warning("Could not write D0 source collector status for %s: %s", collector, exc)


async def read_source_status(redis: Any, collector: str) -> dict[str, str]:
    raw = await redis.hgetall(source_status_key(collector))
    out: dict[str, str] = {}
    for key, value in raw.items():
        decoded_key = key.decode() if isinstance(key, bytes) else str(key)
        decoded_value = value.decode() if isinstance(value, bytes) else str(value)
        out[decoded_key] = decoded_value
    return out
```

- [ ] **Step 4: Run tests and confirm pass**

Run:

```bash
uv run python -m pytest tests/test_source_freshness_status.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/source_freshness_status.py tests/test_source_freshness_status.py
git commit -m "feat: add d0 source freshness status helper"
```

---

### Task 2: Write METAR Fast Collector Status

**Files:**
- Modify: `v2/collectors/metar_fast.py`
- Modify: `tests/test_metar_fast_collector.py`

- [ ] **Step 1: Add failing METAR status test**

Append to `tests/test_metar_fast_collector.py`:

```python
@pytest.mark.asyncio
async def test_metar_fast_collector_writes_source_status(monkeypatch):
    fixed_now = datetime(2026, 6, 3, 12, 10, tzinfo=timezone.utc)
    _pin_station_collector_now(monkeypatch, fixed_now)
    city_cfg = {
        "NYC": {
            "primary_station": "KLGA",
            "temperature_unit": "fahrenheit",
            "tz": "UTC",
        }
    }
    rows_by_station = parse_metar_api_rows(
        [{"icaoId": "KLGA", "obsTime": fixed_now.timestamp(), "temp": 20.0}],
        {"KLGA"},
    )

    collector = AsyncMetarFastCollector()
    collector.get_cities = lambda: city_cfg
    collector.station_collector.get_cities = lambda: city_cfg
    collector.station_collector.store_sqlite = MagicMock(return_value=1)
    collector._fetch_payload = AsyncMock(
        return_value=MetarBatchPayload(rows_by_station, "api", "ok")
    )
    monkeypatch.setattr("v2.collectors.metar_fast.get_db", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr("v2.collectors.metar_fast.log_collection", MagicMock())

    redis = FakeRedis()
    bus = AsyncMock()

    result = await collector.run_cycle(redis, bus)

    assert result.cities_succeeded == 1
    status = redis.data["pm:d0_source_collector_status:metar_fast"]
    assert status["collector"] == "metar_fast"
    assert status["status"] == "ok"
    assert status["payload_source"] == "api"
    assert status["payload_status"] == "ok"
    assert status["cities_attempted"] == "1"
    assert status["cities_succeeded"] == "1"
    assert status["rows_inserted"] == "1"
```

- [ ] **Step 2: Run test and confirm failure**

Run:

```bash
uv run python -m pytest tests/test_metar_fast_collector.py::test_metar_fast_collector_writes_source_status -q
```

Expected: FAIL because the status key is not written.

- [ ] **Step 3: Import status helper**

In `v2/collectors/metar_fast.py`, add:

```python
from v2.source_freshness_status import write_source_status
```

- [ ] **Step 4: Write status at end of successful cycle**

In `AsyncMetarFastCollector.run_cycle`, after the `message = ...` block and before `log_collection(...)`, add:

```python
        await write_source_status(
            redis,
            self.name,
            status=status,
            fields={
                "payload_source": payload.source,
                "payload_status": payload.status,
                "cities_attempted": result.cities_attempted,
                "cities_succeeded": result.cities_succeeded,
                "rows_inserted": result.rows_inserted,
                "duration_s": round(result.duration_s, 3),
                "last_message": message,
                "last_success_ts_utc": datetime.now(timezone.utc).isoformat()
                if result.cities_succeeded
                else None,
            },
        )
```

- [ ] **Step 5: Run METAR tests**

Run:

```bash
uv run python -m pytest tests/test_metar_fast_collector.py tests/test_source_freshness_status.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/collectors/metar_fast.py tests/test_metar_fast_collector.py
git commit -m "feat: record metar fast freshness status"
```

---

### Task 3: Write IEM Batch Status During Station Cycle

**Files:**
- Modify: `v2/collectors/station.py`
- Modify: `tests/test_async_station_collector.py`

- [ ] **Step 1: Add failing station status test**

Append to `tests/test_async_station_collector.py`:

```python
@pytest.mark.asyncio
async def test_station_collector_writes_iem_batch_status(monkeypatch):
    from v2.collectors.station import AsyncStationCollector

    collector = AsyncStationCollector()
    collector._fetch_metar_batch = AsyncMock(return_value={})
    collector._iem_batch_fetcher.fetch_all = AsyncMock(return_value={"KDAL": [{"temp_f": 80.0}]})
    collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "ok"}
    collector.run_rollup = MagicMock(return_value=0)

    async def fake_super_run_cycle(redis, bus, **kwargs):
        from v2.collectors.base import CollectionResult

        return CollectionResult(
            collector="station",
            cities_attempted=1,
            cities_succeeded=1,
            rows_inserted=1,
            duration_s=0.1,
        )

    monkeypatch.setattr(
        "v2.collectors.base.AsyncCollector.run_cycle",
        fake_super_run_cycle,
    )
    monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)

    redis = FakeRedisHash()
    bus = AsyncMock()
    result = await collector.run_cycle(redis, bus)

    assert result.rows_inserted == 1
    status = redis.data["pm:d0_source_collector_status:iem_batch"]
    assert status["collector"] == "iem_batch"
    assert status["status"] == "ok"
    assert '"TX_ASOS": "ok"' in status["network_status_json"]
    assert status["stations_returned"] == "1"
    assert status["rows_returned"] == "1"
```

- [ ] **Step 2: Run test and confirm failure**

Run:

```bash
uv run python -m pytest tests/test_async_station_collector.py::test_station_collector_writes_iem_batch_status -q
```

Expected: FAIL because IEM batch status is not written.

- [ ] **Step 3: Import JSON and status helper**

In `v2/collectors/station.py`, add:

```python
import json
```

and:

```python
from v2.source_freshness_status import write_source_status
```

- [ ] **Step 4: Write IEM batch status after fetch**

In `AsyncStationCollector.run_cycle`, immediately after `self._iem_batch_cache = await self._iem_batch_fetcher.fetch_all(client)`, add:

```python
                iem_count = sum(len(v) for v in self._iem_batch_cache.values())
                network_status = dict(self._iem_batch_fetcher.last_status_by_network)
                cooldowns = {
                    network: until.astimezone(timezone.utc).isoformat()
                    for network, until in self._iem_batch_fetcher.cooldown_until_by_network.items()
                }
                if any(str(value).endswith("_cooldown") for value in network_status.values()):
                    iem_status = "cooldown"
                elif iem_count > 0:
                    iem_status = "ok"
                else:
                    iem_status = "empty"
                await write_source_status(
                    redis,
                    "iem_batch",
                    status=iem_status,
                    fields={
                        "network_status_json": json.dumps(network_status, sort_keys=True),
                        "network_cooldown_until_json": json.dumps(cooldowns, sort_keys=True),
                        "stations_returned": len(self._iem_batch_cache),
                        "rows_returned": iem_count,
                    },
                )
```

Then remove the duplicate `iem_count = ...` line below if the file has two adjacent `iem_count` assignments after this insertion.

- [ ] **Step 5: Run station tests**

Run:

```bash
uv run python -m pytest tests/test_async_station_collector.py::test_station_collector_writes_iem_batch_status tests/test_async_station_collector.py::TestAsyncStationCollectorIemBatch -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/collectors/station.py tests/test_async_station_collector.py
git commit -m "feat: record iem batch freshness status"
```

---

### Task 4: Extend D0 Source Freshness Report

**Files:**
- Modify: `scripts/report_d0_source_freshness.py`
- Modify: `tests/test_d0_source_freshness_report.py`

- [ ] **Step 1: Add failing report tests**

Append to `tests/test_d0_source_freshness_report.py`:

```python
def test_bucket_age_separates_near_fresh_window(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)

    assert bucket_age(15.0) == "fresh_le_15m"
    assert bucket_age(15.1) == "near_fresh_15_30m"
    assert bucket_age(30.0) == "near_fresh_15_30m"
    assert bucket_age(30.1) == "stale_gt_30m"


def test_summarize_redis_obs_counts_shadow_30m_candidates():
    rows = [
        {"city": "A", "observed_max_source": "metar", "latest_source": "metar", "observed_max_age_min": 12.0},
        {"city": "B", "observed_max_source": "metar", "latest_source": "metar", "observed_max_age_min": 22.0},
        {"city": "C", "observed_max_source": "iem_asos", "latest_source": "iem_asos", "observed_max_age_min": 25.0},
        {"city": "D", "observed_max_source": "nws_latest", "latest_source": "nws_latest", "observed_max_age_min": 20.0},
        {"city": "E", "observed_max_source": "metar", "latest_source": "metar", "observed_max_age_min": 45.0},
    ]

    summary = summarize_redis_obs(rows)

    assert summary["age_bucket_counts"]["fresh_le_15m"] == 1
    assert summary["age_bucket_counts"]["near_fresh_15_30m"] == 3
    assert summary["age_bucket_counts"]["stale_gt_30m"] == 1
    assert summary["shadow_30m_candidate_count"] == 2
    assert summary["metar_15_30m_count"] == 1
    assert summary["iem_asos_15_30m_count"] == 1


def test_summarize_redis_obs_includes_collector_status():
    summary = summarize_redis_obs(
        [],
        collector_status={
            "metar_fast": {
                "status": "ok",
                "last_cycle_ts_utc": "2026-06-03T12:00:00+00:00",
            },
            "iem_batch": {
                "status": "cooldown",
                "network_status_json": '{"TX_ASOS": "429_cooldown"}',
            },
        },
    )

    assert summary["collector_status"]["metar_fast"]["status"] == "ok"
    assert summary["collector_status"]["iem_batch"]["status"] == "cooldown"
```

- [ ] **Step 2: Run tests and confirm failure**

Run:

```bash
uv run python -m pytest tests/test_d0_source_freshness_report.py::test_bucket_age_separates_near_fresh_window tests/test_d0_source_freshness_report.py::test_summarize_redis_obs_counts_shadow_30m_candidates tests/test_d0_source_freshness_report.py::test_summarize_redis_obs_includes_collector_status -q
```

Expected: FAIL because the report only has `stale_gt_15m`.

- [ ] **Step 3: Update age bucket logic**

In `scripts/report_d0_source_freshness.py`, replace `bucket_age` with:

```python
def bucket_age(age_min: float | None) -> str:
    parsed_age = _safe_float(age_min)
    if parsed_age is None:
        return "unknown"
    if parsed_age < 0:
        return "invalid_future"
    if parsed_age <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"
    if parsed_age <= 30.0:
        return "near_fresh_15_30m"
    return "stale_gt_30m"
```

- [ ] **Step 4: Add shadow opportunity counters**

Inside `summarize_redis_obs`, initialize these before the loop:

```python
    shadow_30m_candidate_rows = []
    collector_status = collector_status or {}
```

Inside the loop, after `age_bucket = ...`, add:

```python
        shadow_30m_candidate = (
            source in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES
            and age_bucket == "near_fresh_15_30m"
        )
        if shadow_30m_candidate:
            shadow_30m_candidate_rows.append(
                {
                    "city": enriched.get("city"),
                    "observed_max_source": source,
                    "observed_max_age_min": enriched.get("observed_max_age_min"),
                }
            )
```

In the returned dict, add:

```python
        "shadow_30m_candidate_count": len(shadow_30m_candidate_rows),
        "shadow_30m_candidate_rows": shadow_30m_candidate_rows,
        "metar_15_30m_count": sum(
            1
            for row in shadow_30m_candidate_rows
            if row["observed_max_source"] == "metar"
        ),
        "iem_asos_15_30m_count": sum(
            1
            for row in shadow_30m_candidate_rows
            if row["observed_max_source"] == "iem_asos"
        ),
        "collector_status": collector_status,
```

Change stale calculation from `age_bucket_counts["stale_gt_15m"]` to:

```python
    stale = age_bucket_counts["near_fresh_15_30m"] + age_bucket_counts["stale_gt_30m"]
```

- [ ] **Step 5: Add collector status to report loader**

Change the `summarize_redis_obs` signature from:

```python
def summarize_redis_obs(rows: list[dict[str, Any]], *, alert_pct: float | None = None) -> dict:
```

to:

```python
def summarize_redis_obs(
    rows: list[dict[str, Any]],
    *,
    alert_pct: float | None = None,
    collector_status: dict[str, dict[str, str]] | None = None,
) -> dict:
```

Add this helper after `load_db_fresh_sources`:

```python
def _decode_redis_hash(raw: dict[Any, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in raw.items():
        decoded_key = key.decode() if isinstance(key, bytes) else str(key)
        decoded_value = value.decode() if isinstance(value, bytes) else str(value)
        out[decoded_key] = decoded_value
    return out


def load_collector_status(redis_url: str) -> dict[str, dict[str, str]]:
    client = redis.Redis.from_url(redis_url, decode_responses=True)
    return {
        "metar_fast": _decode_redis_hash(
            client.hgetall("pm:d0_source_collector_status:metar_fast")
        ),
        "iem_batch": _decode_redis_hash(
            client.hgetall("pm:d0_source_collector_status:iem_batch")
        ),
    }
```

In `main`, replace:

```python
summary = summarize_redis_obs(load_redis_obs(args.redis_url))
```

with:

```python
rows = load_redis_obs(args.redis_url)
summary = summarize_redis_obs(
    rows,
    collector_status=load_collector_status(args.redis_url),
)
```

- [ ] **Step 6: Run report tests**

Run:

```bash
uv run python -m pytest tests/test_d0_source_freshness_report.py -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add scripts/report_d0_source_freshness.py tests/test_d0_source_freshness_report.py
git commit -m "feat: add d0 source freshness opportunity buckets"
```

---

### Task 5: Add Shadow 30m Counts To D0 XGB Live Metrics

**Files:**
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
- Modify: `tests/test_d0_xgb_running_max_metrics.py`

- [ ] **Step 1: Add failing metrics test**

Append to `tests/test_d0_xgb_running_max_metrics.py`:

```python
def test_report_counts_shadow_30m_source_age_candidates(tmp_path):
    from v2 import config as v2cfg

    conn = setup_conn()
    rows = [
        (
            "2026-06-03T12:00:00+00:00",
            "NYC",
            "2026-06-03",
            "20C",
            "YES",
            0.20,
            5.0,
            25.0,
            0.12,
            "rejected",
            "live",
            0,
            v2cfg.V2_D0_XGB_ALGO_NAME,
            "passive",
            "rejected",
            v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
            "metar",
            20.0,
        ),
        (
            "2026-06-03T12:01:00+00:00",
            "Dallas",
            "2026-06-03",
            "90F",
            "NO",
            0.62,
            6.0,
            10.0,
            -0.13,
            "rejected",
            "live",
            0,
            v2cfg.V2_D0_XGB_ALGO_NAME,
            "passive",
            "rejected",
            v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
            "iem_asos",
            25.0,
        ),
        (
            "2026-06-03T12:02:00+00:00",
            "London",
            "2026-06-03",
            "25C",
            "YES",
            0.30,
            4.0,
            14.0,
            0.11,
            "rejected",
            "live",
            0,
            v2cfg.V2_D0_XGB_ALGO_NAME,
            "passive",
            "rejected",
            v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
            "metar",
            45.0,
        ),
    ]
    conn.executemany(
        """
        INSERT INTO v2_orders (
            created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24)

    assert report["summary"]["shadow_30m_candidate_count"] == 2
    assert report["summary"]["shadow_30m_candidate_by_source"] == {
        "iem_asos": 1,
        "metar": 1,
    }
```

- [ ] **Step 2: Run test and confirm failure**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py::test_report_counts_shadow_30m_source_age_candidates -q
```

Expected: FAIL because `shadow_30m_candidate_count` does not exist.

- [ ] **Step 3: Add source age helper**

In `scripts/report_d0_xgb_running_max_metrics.py`, add:

```python
def _shadow_30m_candidate(row: dict[str, Any]) -> bool:
    source = normalize_observation_source(row.get("observed_max_source"))
    age = _safe_float(row.get("observed_max_age_min"))
    if source not in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES:
        return False
    if age is None:
        return False
    return v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN < age <= 30.0
```

- [ ] **Step 4: Add summary counters**

In the summary-building function, after rows are loaded, add:

```python
    shadow_30m_rows = [row for row in rows if _shadow_30m_candidate(row)]
    shadow_30m_candidate_by_source = Counter(
        normalize_observation_source(row.get("observed_max_source")) or "unknown"
        for row in shadow_30m_rows
    )
```

Then add these keys to the summary dict:

```python
        "shadow_30m_candidate_count": len(shadow_30m_rows),
        "shadow_30m_candidate_by_source": dict(shadow_30m_candidate_by_source),
```

- [ ] **Step 5: Run metrics tests**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add scripts/report_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_metrics.py
git commit -m "feat: report d0 xgb shadow freshness opportunities"
```

---

### Task 6: Update Recurring Analytics And Ops Docs

**Files:**
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] **Step 1: Update recurring analytics source freshness rows**

In `docs/RECURRING_ANALYTICS.md`, update the `d0_source_freshness_2h` and `d0_source_freshness_daily` green/action text to include:

```markdown
Report green requires unhealthy source pct at or under 40%, stale `>15m` cities at or under 40%, `redis_stale_but_db_fresh_count == 0`, recent `metar_fast` collector status, and visible `iem_batch` status. `near_fresh_15_30m` and `shadow_30m_candidate_count` are shadow-only opportunity metrics; they must not route live orders without a separate approved gate change.
```

- [ ] **Step 2: Update OPS interpretation**

In `docs/OPS_COMMANDS.md`, under `/edge-analysis` interpretation rules, update `D0 source freshness` to:

```markdown
| D0 source freshness | Shows Redis observed-source mix, source age, METAR fast status, IEM batch status, and stale alert state | Use `d0_source_freshness_daily`; live D0 remains `<=15m`; `near_fresh_15_30m` is shadow-only |
```

Add this row after `Redis-vs-DB freshness`:

```markdown
| Shadow 30m freshness opportunity | Measures whether strict `<=15m` is blocking otherwise trusted METAR/IEM rows | Use `shadow_30m_candidate_count` only for research; do not loosen live routing without PF/PnL review |
```

- [ ] **Step 3: Run docs checks**

Run:

```bash
uv run python -m pytest tests/test_ops_skills_docs.py tests/test_recurring_analytics.py -q
```

Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md
git commit -m "docs: document strict d0 source freshness posture"
```

---

### Task 7: Verification, Restart, And Status

**Files:**
- No new source files unless a test failure exposes a real issue.

- [ ] **Step 1: Run focused regression**

Run:

```bash
uv run python -m pytest \
  tests/test_source_freshness_status.py \
  tests/test_metar_fast_collector.py \
  tests/test_iem_batch.py \
  tests/test_async_station_collector.py \
  tests/test_d0_source_freshness_report.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_recurring_analytics.py \
  tests/test_ops_skills_docs.py \
  -q
```

Expected: PASS.

- [ ] **Step 2: Run lint and full regression**

Run:

```bash
uv run ruff check .
uv run python -m pytest -q
```

Expected: Ruff PASS and pytest PASS.

- [ ] **Step 3: Run source analytics before restart**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_2h
```

Expected:

- `redis_stale_but_db_fresh_count == 0`;
- `collector_status.metar_fast` exists or the report clearly alerts that it is missing;
- `shadow_30m_candidate_count` appears in JSON.

- [ ] **Step 4: Restart V2**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
sleep 20
pgrep -fl 'v2\.main'
```

Expected: exactly one `v2.main` process.

- [ ] **Step 5: Run post-restart checks**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.post_restart_gate --json
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_2h
```

Expected:

- `/health` is GO or only reports known bankroll/risk warning;
- `/validate` is PASS;
- post-restart gate has exactly one V2 process;
- no accepted live D0 XGB order has source age `>15m`;
- no accepted live D0 XGB order has NWS/Open-Meteo/missing/unknown source.

- [ ] **Step 6: Final commit if verification changes docs or tests**

If verification requires a small fix, commit it:

```bash
git add scripts/report_d0_source_freshness.py tests/test_d0_source_freshness_report.py
git commit -m "fix: stabilize d0 source freshness verification"
```

If no files changed, do not create an empty commit.

---

## Self-Review

| Spec Requirement | Covered By |
|---|---|
| Keep D0 live `<=15m` gate unchanged | Guardrails, Task 5 verification, Task 7 checks |
| METAR fast status visibility | Task 1, Task 2, Task 4 |
| IEM batch status visibility | Task 1, Task 3, Task 4 |
| Shadow 30m opportunity analysis | Task 4, Task 5 |
| Docs updated | Task 6 |
| Health/validate/restart checks | Task 7 |

No implementation task changes live D0 source policy, budgets, sizing, TP behavior, or wallet mode.
