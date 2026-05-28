# D0 Source Freshness Rate Limit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep D0 XGB live while reducing stale observed-source rejects through a fast METAR path, batched IEM/ASOS polling, and clear freshness analytics.

**Architecture:** Add a small METAR fast collector that updates the same `pm:obs:{city}` Redis keys as the station collector, then wire it as its own supervised V2 task. Keep the existing full station collector for durable rows, rollups, NWS diagnostics, and Open-Meteo proxy diagnostics, but stop relying on that 15-minute loop as the only D0 freshness path. Add IEM/ASOS network batching and cooldowns so IEM 429s do not starve the D0 source gate.

**Tech Stack:** Python, asyncio, httpx, Redis, SQLite, existing V2 collector base classes, pytest, recurring analytics scripts.

---

## File Structure

| File | Responsibility |
|---|---|
| `v2/config.py` | Add runtime flags and intervals for METAR fast polling, IEM batching, and source freshness alerts |
| `v2/collectors/metar_fast.py` | New METAR-only collector using AviationWeather batch API first and cache fallback second |
| `v2/collectors/iem_batch.py` | New IEM/ASOS grouped fetch helper with per-network 429 cooldown |
| `v2/collectors/station.py` | Use the IEM batch helper when enabled and keep METAR cache compatibility |
| `v2/collector_runner.py` | Add `run_metar_fast_collector()` with a 3-minute loop |
| `v2/main.py` | Supervise the new `collector_metar_fast` task with the existing V2 task registry |
| `scripts/report_d0_source_freshness.py` | New read-only freshness report for D0 observed source age, source mix, and reject linkage |
| `scripts/recurring_analytics.py` | Register event and daily source freshness reports |
| `docs/RECURRING_ANALYTICS.md` | Document the source freshness report, cadence, and green criteria |
| `docs/OPS_COMMANDS.md` | Add the source freshness report to the `/edge-analysis` runbook |
| `tests/test_metar_fast_collector.py` | Unit tests for METAR API parsing, cache fallback parsing, Redis writes, and event publish |
| `tests/test_iem_batch.py` | Unit tests for IEM grouping, parsing, and 429 cooldown |
| `tests/test_async_station_collector.py` | Regression tests that station collector uses batch IEM when enabled |
| `tests/test_v2_collector_wiring.py` | Regression tests that V2 starts the METAR fast task |
| `tests/test_recurring_analytics.py` | Regression tests for new recurring analytics catalog entries |

## Guardrails

- Keep D0 XGB live.
- Keep live D0 routing strict: `observed_max_source in {"wu_intraday", "iem_asos", "metar"}` and `observed_max_age_min <= 15.0`.
- Do not re-enable `nws_latest` or `open_meteo_proxy` for live D0 routing.
- Do not change D0 budgets, city allowlist, edge gates, TP behavior, or wallet mode.
- Do not remove Open-Meteo collectors in this plan.
- Do not force-close existing positions.

---

### Task 1: Add Config Flags For Fast Source Collection

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_v2_config.py`

- [ ] **Step 1: Write config tests**

Append these tests to `tests/test_v2_config.py`.

```python
def test_source_freshness_runtime_defaults():
    import v2.config as v2cfg

    assert v2cfg.V2_METAR_FAST_ENABLED is True
    assert v2cfg.V2_METAR_FAST_INTERVAL_S == 180
    assert v2cfg.V2_METAR_FAST_MIN_REQUEST_GAP_S == 60
    assert v2cfg.V2_METAR_FAST_BACKOFF_MAX_S == 900
    assert v2cfg.V2_IEM_BATCH_ENABLED is True
    assert v2cfg.V2_IEM_429_COOLDOWN_S == 1800
    assert v2cfg.V2_D0_SOURCE_STALE_ALERT_PCT == 0.40
    assert v2cfg.V2_D0_SOURCE_STALE_ALERT_CYCLES == 2
```

- [ ] **Step 2: Run the failing config test**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_source_freshness_runtime_defaults -q
```

Expected: FAIL with missing `V2_METAR_FAST_ENABLED`.

- [ ] **Step 3: Add config constants**

In `v2/config.py`, directly after the D0 XGB source-age settings, add:

```python
V2_METAR_FAST_ENABLED = _env_bool("V2_METAR_FAST_ENABLED", True)
V2_METAR_FAST_INTERVAL_S = _env_int_strict(
    "V2_METAR_FAST_INTERVAL_S",
    180,
    min_value=60,
)
V2_METAR_FAST_MIN_REQUEST_GAP_S = _env_int_strict(
    "V2_METAR_FAST_MIN_REQUEST_GAP_S",
    60,
    min_value=30,
)
V2_METAR_FAST_BACKOFF_BASE_S = _env_int_strict(
    "V2_METAR_FAST_BACKOFF_BASE_S",
    60,
    min_value=30,
)
V2_METAR_FAST_BACKOFF_MAX_S = _env_int_strict(
    "V2_METAR_FAST_BACKOFF_MAX_S",
    900,
    min_value=60,
)
V2_IEM_BATCH_ENABLED = _env_bool("V2_IEM_BATCH_ENABLED", True)
V2_IEM_429_COOLDOWN_S = _env_int_strict(
    "V2_IEM_429_COOLDOWN_S",
    1800,
    min_value=60,
)
V2_D0_SOURCE_STALE_ALERT_PCT = _env_float_strict(
    "V2_D0_SOURCE_STALE_ALERT_PCT",
    0.40,
    min_value=0.0,
)
V2_D0_SOURCE_STALE_ALERT_CYCLES = _env_int_strict(
    "V2_D0_SOURCE_STALE_ALERT_CYCLES",
    2,
    min_value=1,
)
```

- [ ] **Step 4: Run the passing config test**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_source_freshness_runtime_defaults -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/config.py tests/test_v2_config.py
git commit -m "config: add d0 source freshness polling flags"
```

---

### Task 2: Build METAR Fast Collector

**Files:**
- Create: `v2/collectors/metar_fast.py`
- Create: `tests/test_metar_fast_collector.py`
- Test: `tests/test_metar_fast_collector.py`

- [ ] **Step 1: Write METAR fast collector tests**

Create `tests/test_metar_fast_collector.py` with:

```python
from __future__ import annotations

import gzip
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from v2.collectors.metar_fast import (
    AVIATIONWEATHER_CACHE_URL,
    AsyncMetarFastCollector,
    parse_metar_api_rows,
    parse_metar_cache_bytes,
)


def test_parse_metar_api_rows_maps_to_station_rows():
    rows = parse_metar_api_rows(
        [
            {
                "icaoId": "KLGA",
                "obsTime": 1774828800,
                "temp": 20.0,
                "dewp": 10.0,
                "wdir": "VRB",
                "wspd": 9,
                "wgst": 14,
                "altim": 1015.2,
                "visib": "6+",
                "clouds": [{"cover": "CLR"}],
            }
        ],
        {"KLGA"},
    )

    assert list(rows) == ["KLGA"]
    row = rows["KLGA"][0]
    assert row["station"] == "KLGA"
    assert row["source"] == "metar"
    assert row["temp_c"] == 20.0
    assert row["temp_f"] == pytest.approx(68.0)
    assert row["wind_dir"] is None
    assert row["obs_time"].endswith("+00:00")


def test_parse_metar_cache_bytes_filters_configured_stations():
    payload = (
        "raw_text,station_id,observation_time,temp_c,dewpoint_c,wind_dir_degrees,"
        "wind_speed_kt,wind_gust_kt,sea_level_pressure_mb,visibility_statute_mi,sky_cover\n"
        "KLGA METAR,KLGA,2026-05-28T13:51:00Z,21.0,11.0,180,8,12,1014.0,10,FEW\n"
        "KZZZ METAR,KZZZ,2026-05-28T13:51:00Z,18.0,8.0,190,7,,1013.0,9,CLR\n"
    )
    rows = parse_metar_cache_bytes(gzip.compress(payload.encode("utf-8")), {"KLGA"})

    assert list(rows) == ["KLGA"]
    assert rows["KLGA"][0]["source"] == "metar"
    assert rows["KLGA"][0]["temp_f"] == pytest.approx(69.8)


@pytest.mark.asyncio
async def test_metar_fast_collector_uses_cache_fallback_on_api_429(monkeypatch):
    collector = AsyncMetarFastCollector()
    collector.get_cities = lambda: {
        "NYC": {
            "primary_station": "KLGA",
            "temperature_unit": "fahrenheit",
            "tz": "America/New_York",
        }
    }
    collector.station_collector.store_sqlite = MagicMock(return_value=1)
    collector.station_collector.store_redis = AsyncMock()

    api_resp = MagicMock(spec=httpx.Response)
    api_resp.status_code = 429
    api_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "rate limited",
        request=httpx.Request("GET", "https://example.test"),
        response=api_resp,
    )

    cache_payload = (
        "station_id,observation_time,temp_c\n"
        "KLGA,2026-05-28T13:51:00Z,21.0\n"
    )
    cache_resp = MagicMock(spec=httpx.Response)
    cache_resp.status_code = 200
    cache_resp.content = gzip.compress(cache_payload.encode("utf-8"))
    cache_resp.raise_for_status = MagicMock()

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get = AsyncMock(side_effect=[api_resp, cache_resp])
    monkeypatch.setattr("v2.collectors.metar_fast.httpx.AsyncClient", MagicMock(return_value=client))
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None

    redis = AsyncMock()
    bus = AsyncMock()
    result = await collector.run_cycle(redis, bus)

    assert result.cities_succeeded == 1
    assert result.rows_inserted == 1
    assert collector.station_collector.store_redis.await_count == 1
    assert client.get.call_args_list[-1].args[0] == AVIATIONWEATHER_CACHE_URL
```

- [ ] **Step 2: Run the failing tests**

Run:

```bash
uv run pytest tests/test_metar_fast_collector.py -q
```

Expected: FAIL with `ModuleNotFoundError: No module named 'v2.collectors.metar_fast'`.

- [ ] **Step 3: Create METAR fast collector implementation**

Create `v2/collectors/metar_fast.py` with:

```python
from __future__ import annotations

import asyncio
import csv
import gzip
import io
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

from collectors.db import get_db, log_collection
from utils import c_to_f, parse_float, parse_int
from v2 import config as v2cfg
from v2.collectors.base import CollectionResult
from v2.collectors.station import AsyncStationCollector, METAR_URL

log = logging.getLogger(__name__)

AVIATIONWEATHER_CACHE_URL = "https://aviationweather.gov/data/cache/metars.cache.csv.gz"


@dataclass
class MetarBatchPayload:
    rows_by_station: dict[str, list[dict[str, Any]]]
    source: str
    status: str


def _iso_from_epoch(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _first_present(row: dict[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return value
    return None


def _append_station_row(
    result: dict[str, list[dict[str, Any]]],
    station: str,
    obs_time: str,
    temp_c: float,
    row: dict[str, Any],
) -> None:
    wdir = _first_present(row, ("wdir", "wind_dir_degrees", "wind_dir"))
    if isinstance(wdir, str) and wdir.upper() == "VRB":
        wdir = None
    out = {
        "station": station,
        "obs_time": obs_time,
        "temp_f": c_to_f(temp_c),
        "temp_c": temp_c,
        "dewpoint_f": (
            c_to_f(parse_float(_first_present(row, ("dewp", "dewpoint_c"))))
            if parse_float(_first_present(row, ("dewp", "dewpoint_c"))) is not None
            else None
        ),
        "wind_dir": parse_int(wdir),
        "wind_speed_kt": parse_float(_first_present(row, ("wspd", "wind_speed_kt"))),
        "wind_gust_kt": parse_float(_first_present(row, ("wgst", "wind_gust_kt"))),
        "pressure_mb": parse_float(
            _first_present(row, ("altim", "sea_level_pressure_mb", "mslp"))
        ),
        "visibility_mi": parse_float(
            _first_present(row, ("visib", "visibility_statute_mi", "vsby"))
        ),
        "sky_condition": _first_present(row, ("sky_cover", "skyc1")),
        "precip_1hr_in": None,
        "source": "metar",
    }
    clouds = row.get("clouds")
    if isinstance(clouds, list) and clouds:
        out["sky_condition"] = clouds[0].get("cover")
    result.setdefault(station, []).append(out)


def parse_metar_api_rows(
    raw_rows: list[dict[str, Any]],
    allowed_stations: set[str],
) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for row in raw_rows:
        station = str(row.get("icaoId") or "").strip().upper()
        if station not in allowed_stations:
            continue
        obs_time = _iso_from_epoch(row.get("obsTime"))
        temp_c = parse_float(row.get("temp"))
        if obs_time is None or temp_c is None:
            continue
        _append_station_row(result, station, obs_time, temp_c, row)
    return result


def parse_metar_cache_bytes(
    content: bytes,
    allowed_stations: set[str],
) -> dict[str, list[dict[str, Any]]]:
    text = gzip.decompress(content).decode("utf-8", errors="replace")
    reader = csv.DictReader(line for line in io.StringIO(text) if not line.startswith("#"))
    result: dict[str, list[dict[str, Any]]] = {}
    for row in reader:
        station = str(_first_present(row, ("station_id", "icaoId", "station")) or "").strip().upper()
        if station not in allowed_stations:
            continue
        obs_time = str(
            _first_present(row, ("observation_time", "obsTime", "valid", "obs_time")) or ""
        ).strip()
        temp_c = parse_float(_first_present(row, ("temp_c", "temp")))
        if not obs_time or temp_c is None:
            continue
        if obs_time.endswith("Z"):
            obs_time = obs_time.replace("Z", "+00:00")
        _append_station_row(result, station, obs_time, temp_c, row)
    return result


class AsyncMetarFastCollector:
    name = "metar_fast"

    def __init__(self, station_collector: AsyncStationCollector | None = None):
        self.station_collector = station_collector or AsyncStationCollector()
        self._last_request_monotonic = 0.0
        self._backoff_until_monotonic = 0.0

    def get_cities(self) -> dict[str, dict]:
        return self.station_collector.get_cities()

    def _station_city_map(self) -> dict[str, list[str]]:
        mapping: dict[str, list[str]] = {}
        for city, cfg in self.get_cities().items():
            station = str(cfg.get("primary_station") or "").strip().upper()
            if station:
                mapping.setdefault(station, []).append(city)
        return mapping

    async def _respect_request_gap(self) -> None:
        elapsed = time.monotonic() - self._last_request_monotonic
        wait_s = v2cfg.V2_METAR_FAST_MIN_REQUEST_GAP_S - elapsed
        if wait_s > 0:
            await asyncio.sleep(wait_s)

    async def _fetch_payload(self, client: httpx.AsyncClient, stations: set[str]) -> MetarBatchPayload:
        now = time.monotonic()
        if now < self._backoff_until_monotonic:
            return await self._fetch_cache(client, stations, "backoff_cache")
        await self._respect_request_gap()
        self._last_request_monotonic = time.monotonic()
        ids = ",".join(sorted(stations))
        try:
            resp = await client.get(METAR_URL, params={"ids": ids, "format": "json", "hours": 2}, timeout=20)
            resp.raise_for_status()
            raw = resp.json()
            if not isinstance(raw, list):
                raise ValueError(f"METAR API returned {type(raw).__name__}")
            return MetarBatchPayload(parse_metar_api_rows(raw, stations), "api", "ok")
        except Exception as exc:
            log.warning("METAR fast API failed: %s", exc)
            self._backoff_until_monotonic = time.monotonic() + v2cfg.V2_METAR_FAST_BACKOFF_BASE_S
            return await self._fetch_cache(client, stations, "cache_fallback")

    async def _fetch_cache(
        self,
        client: httpx.AsyncClient,
        stations: set[str],
        status: str,
    ) -> MetarBatchPayload:
        resp = await client.get(AVIATIONWEATHER_CACHE_URL, timeout=30)
        resp.raise_for_status()
        return MetarBatchPayload(parse_metar_cache_bytes(resp.content, stations), "cache", status)

    async def run_cycle(self, redis, bus, **kwargs) -> CollectionResult:
        started = time.monotonic()
        city_map = self._station_city_map()
        result = CollectionResult(collector=self.name, cities_attempted=len(self.get_cities()))
        fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with httpx.AsyncClient(
            headers={"User-Agent": "polymarket-weather-v2/1.0"},
            follow_redirects=True,
        ) as client:
            payload = await self._fetch_payload(client, set(city_map))

        conn = get_db()
        try:
            for station, cities in city_map.items():
                raw_rows = payload.rows_by_station.get(station, [])
                if not raw_rows:
                    continue
                for city in cities:
                    records = self.station_collector.parse(city, raw_rows, fetch_ts)
                    if not records:
                        continue
                    rows = self.station_collector.store_sqlite(conn, records)
                    await self.station_collector.store_redis(redis, city, records)
                    await bus.publish(
                        self.station_collector.stream_key(city),
                        {"type": "station_sync", "city": city, "rows": str(rows), "ts": fetch_ts},
                    )
                    result.rows_inserted += rows
                    result.cities_succeeded += 1
            conn.commit()
        finally:
            conn.close()

        result.duration_s = time.monotonic() - started
        status = "ok" if result.cities_succeeded > 0 else "error"
        message = (
            f"{payload.source}:{payload.status}; "
            f"{result.cities_succeeded}/{result.cities_attempted} cities, "
            f"{result.rows_inserted} rows"
        )
        log_collection(self.name, status, message, result.rows_inserted)
        log.info("%s: cycle complete in %.1fs - %s", self.name, result.duration_s, message)
        return result
```

- [ ] **Step 4: Run METAR fast tests**

Run:

```bash
uv run pytest tests/test_metar_fast_collector.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/collectors/metar_fast.py tests/test_metar_fast_collector.py
git commit -m "feat: add metar fast freshness collector"
```

---

### Task 3: Wire METAR Fast Collector Into V2 Supervision

**Files:**
- Modify: `v2/collector_runner.py`
- Modify: `v2/main.py`
- Modify: `tests/test_v2_collector_wiring.py`

- [ ] **Step 1: Add wiring test**

Append this test to `tests/test_v2_collector_wiring.py`.

```python
def test_collector_runner_exports_metar_fast_runner():
    import v2.collector_runner as runner

    assert hasattr(runner, "run_metar_fast_collector")
    assert runner.METAR_FAST_INTERVAL == 180
```

- [ ] **Step 2: Run the failing wiring test**

Run:

```bash
uv run pytest tests/test_v2_collector_wiring.py::test_collector_runner_exports_metar_fast_runner -q
```

Expected: FAIL with missing `run_metar_fast_collector`.

- [ ] **Step 3: Add runner import and function**

In `v2/collector_runner.py`, add:

```python
from v2.collectors.metar_fast import AsyncMetarFastCollector
```

After the interval constants, add:

```python
METAR_FAST_INTERVAL = v2cfg.V2_METAR_FAST_INTERVAL_S
```

Import config at the top:

```python
from v2 import config as v2cfg
```

Add this function after `run_station_collector()`:

```python
async def run_metar_fast_collector(
    redis: aioredis.Redis,
    bus: EventBus,
) -> None:
    """Run the METAR fast freshness collector."""
    collector = AsyncMetarFastCollector()
    log.info("METAR fast collector started (every %ds)", METAR_FAST_INTERVAL)

    while True:
        try:
            result = await collector.run_cycle(redis, bus)
            if result.rows_inserted > 0:
                log.info(
                    "METAR fast: %d rows, %d skipped, %.1fs",
                    result.rows_inserted,
                    result.rows_skipped,
                    result.duration_s,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("METAR fast collector cycle failed")

        await asyncio.sleep(METAR_FAST_INTERVAL)
```

- [ ] **Step 4: Wire task into `v2/main.py`**

In `v2/main.py`, extend the collector imports:

```python
from v2.collector_runner import (
    run_ensemble_collector,
    run_forecast_collector,
    run_market_collector,
    run_metar_fast_collector,
    run_station_collector,
)
```

Where collector tasks are created, add the METAR fast task only if enabled:

```python
if v2cfg.V2_METAR_FAST_ENABLED:
    tasks.append(
        asyncio.create_task(
            run_metar_fast_collector(redis, bus),
            name="collector_metar_fast",
        )
    )
```

Where `task_factories` are registered, add:

```python
if v2cfg.V2_METAR_FAST_ENABLED:
    task_factories["collector_metar_fast"] = lambda: run_metar_fast_collector(redis, bus)
```

- [ ] **Step 5: Run wiring tests**

Run:

```bash
uv run pytest tests/test_v2_collector_wiring.py tests/test_metar_fast_collector.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/collector_runner.py v2/main.py tests/test_v2_collector_wiring.py
git commit -m "feat: supervise metar fast collector"
```

---

### Task 4: Add Batched IEM/ASOS Fetch Helper

**Files:**
- Create: `v2/collectors/iem_batch.py`
- Create: `tests/test_iem_batch.py`
- Modify: `v2/collectors/station.py`
- Modify: `tests/test_async_station_collector.py`

- [ ] **Step 1: Write IEM batch tests**

Create `tests/test_iem_batch.py` with:

```python
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from v2.collectors.iem_batch import IemBatchFetcher, group_iem_stations_by_network


def test_group_iem_stations_by_network_uses_city_default_network():
    cities = {
        "NYC": {
            "iem_network": "NY_ASOS",
            "stations": {
                "KLGA": {"iem_id": "LGA", "role": "primary"},
                "KEWR": {"iem_id": "EWR", "role": "crosscheck", "iem_network": "NJ_ASOS"},
            },
        }
    }

    groups = group_iem_stations_by_network(cities)

    assert groups["NY_ASOS"][0].station_icao == "KLGA"
    assert groups["NY_ASOS"][0].iem_id == "LGA"
    assert groups["NJ_ASOS"][0].station_icao == "KEWR"
    assert groups["NJ_ASOS"][0].iem_id == "EWR"


@pytest.mark.asyncio
async def test_iem_batch_fetcher_parses_multiple_station_rows(monkeypatch):
    fetcher = IemBatchFetcher()
    fetcher.get_cities = lambda: {
        "Dallas": {
            "iem_network": "TX_ASOS",
            "stations": {
                "KDAL": {"iem_id": "DAL", "role": "primary"},
                "KDFW": {"iem_id": "DFW", "role": "crosscheck"},
            },
        }
    }
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.text = (
        "station,valid,tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp\n"
        "DAL,2026-05-28 13:51,86.0,65.0,180,8,12,0.00,10,CLR,1012.0\n"
        "DFW,2026-05-28 13:51,87.0,66.0,190,9,14,0.00,10,FEW,1011.0\n"
    )
    resp.raise_for_status = MagicMock()
    client = AsyncMock()
    client.get = AsyncMock(return_value=resp)

    rows = await fetcher.fetch_all(client, now=datetime(2026, 5, 28, 14, 0, tzinfo=timezone.utc))

    assert set(rows) == {"KDAL", "KDFW"}
    assert rows["KDAL"][0]["source"] == "iem"
    assert rows["KDAL"][0]["temp_f"] == 86.0
    assert rows["KDFW"][0]["temp_f"] == 87.0
    call_params = client.get.call_args.kwargs["params"]
    assert call_params["network"] == "TX_ASOS"
    assert call_params["station"] == "DAL,DFW"


@pytest.mark.asyncio
async def test_iem_batch_fetcher_cools_down_network_on_429():
    fetcher = IemBatchFetcher(cooldown_s=1800)
    fetcher.get_cities = lambda: {
        "Dallas": {
            "iem_network": "TX_ASOS",
            "stations": {"KDAL": {"iem_id": "DAL", "role": "primary"}},
        }
    }
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 429
    resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "rate limited",
        request=httpx.Request("GET", "https://example.test"),
        response=resp,
    )
    client = AsyncMock()
    client.get = AsyncMock(return_value=resp)

    rows = await fetcher.fetch_all(client, now=datetime(2026, 5, 28, 14, 0, tzinfo=timezone.utc))
    second = await fetcher.fetch_all(client, now=datetime(2026, 5, 28, 14, 5, tzinfo=timezone.utc))

    assert rows == {}
    assert second == {}
    assert client.get.await_count == 1
    assert fetcher.last_status_by_network["TX_ASOS"] == "429_cooldown"
```

- [ ] **Step 2: Run failing IEM tests**

Run:

```bash
uv run pytest tests/test_iem_batch.py -q
```

Expected: FAIL with missing `v2.collectors.iem_batch`.

- [ ] **Step 3: Create IEM batch helper**

Create `v2/collectors/iem_batch.py` with:

```python
from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

import config as app_cfg
from utils import parse_float, parse_int
from v2 import config as v2cfg

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IemStation:
    station_icao: str
    iem_id: str
    network: str


def group_iem_stations_by_network(cities: dict[str, dict]) -> dict[str, list[IemStation]]:
    groups: dict[str, list[IemStation]] = {}
    for city_cfg in cities.values():
        default_network = city_cfg.get("iem_network")
        for station_icao, info in (city_cfg.get("stations") or {}).items():
            iem_id = info.get("iem_id")
            network = info.get("iem_network") or info.get("network") or default_network
            if not iem_id or not network:
                continue
            groups.setdefault(str(network), []).append(
                IemStation(str(station_icao), str(iem_id), str(network))
            )
    return groups


class IemBatchFetcher:
    def __init__(self, cooldown_s: int | None = None):
        self.cooldown_s = cooldown_s if cooldown_s is not None else v2cfg.V2_IEM_429_COOLDOWN_S
        self.cooldown_until_by_network: dict[str, datetime] = {}
        self.last_status_by_network: dict[str, str] = {}

    def get_cities(self) -> dict[str, dict]:
        return app_cfg.CITIES

    def _is_cooling_down(self, network: str, now: datetime) -> bool:
        until = self.cooldown_until_by_network.get(network)
        return until is not None and now < until

    def _parse_csv(self, text: str, stations: list[IemStation]) -> dict[str, list[dict]]:
        iem_to_icao = {station.iem_id: station.station_icao for station in stations}
        cleaned = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        reader = csv.DictReader(io.StringIO(cleaned))
        rows: dict[str, list[dict]] = {}
        for rec in reader:
            station_id = rec.get("station")
            station_icao = iem_to_icao.get(str(station_id or ""))
            obs_time = rec.get("valid")
            if not station_icao or not obs_time:
                continue
            rows.setdefault(station_icao, []).append(
                {
                    "station": station_icao,
                    "obs_time": obs_time,
                    "temp_f": parse_float(rec.get("tmpf")),
                    "temp_c": None,
                    "dewpoint_f": parse_float(rec.get("dwpf")),
                    "wind_dir": parse_int(rec.get("drct")),
                    "wind_speed_kt": parse_float(rec.get("sknt")),
                    "wind_gust_kt": parse_float(rec.get("gust")),
                    "pressure_mb": parse_float(rec.get("mslp")),
                    "visibility_mi": parse_float(rec.get("vsby")),
                    "sky_condition": rec.get("skyc1"),
                    "precip_1hr_in": parse_float(rec.get("p01i")),
                    "source": "iem",
                }
            )
        return rows

    async def fetch_all(
        self,
        client: httpx.AsyncClient,
        *,
        now: datetime | None = None,
    ) -> dict[str, list[dict]]:
        now = now or datetime.now(timezone.utc)
        start = now - timedelta(hours=2)
        out: dict[str, list[dict]] = {}
        for network, stations in group_iem_stations_by_network(self.get_cities()).items():
            if self._is_cooling_down(network, now):
                self.last_status_by_network[network] = "cooldown_active"
                continue
            params = {
                "station": ",".join(station.iem_id for station in stations),
                "network": network,
                "data": "tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp",
                "tz": "UTC",
                "format": "comma",
                "latlon": "no",
                "elev": "no",
                "year1": start.strftime("%Y"),
                "month1": start.strftime("%m"),
                "day1": start.strftime("%d"),
                "year2": now.strftime("%Y"),
                "month2": now.strftime("%m"),
                "day2": now.strftime("%d"),
            }
            try:
                resp = await client.get(app_cfg.IEM_BASE, params=params, timeout=30)
                if resp.status_code == 429:
                    self.cooldown_until_by_network[network] = now + timedelta(seconds=self.cooldown_s)
                    self.last_status_by_network[network] = "429_cooldown"
                    continue
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                self.last_status_by_network[network] = type(exc).__name__
                log.warning("IEM batch %s failed: %s", network, exc)
                continue
            parsed = self._parse_csv(resp.text, stations)
            for station, rows in parsed.items():
                out.setdefault(station, []).extend(rows)
            self.last_status_by_network[network] = "ok"
        return out
```

- [ ] **Step 4: Run IEM helper tests**

Run:

```bash
uv run pytest tests/test_iem_batch.py -q
```

Expected: PASS.

- [ ] **Step 5: Wire station collector to batch IEM**

In `v2/collectors/station.py`, import:

```python
from v2.collectors.iem_batch import IemBatchFetcher
```

In `AsyncStationCollector.__init__`, add:

```python
self._iem_batch_cache: dict[str, list[dict]] = {}
self._iem_batch_fetcher = IemBatchFetcher()
```

In `run_cycle()`, after the METAR batch fetch and before `result = await super().run_cycle(redis, bus, **kwargs)`, add:

```python
if v2cfg.V2_IEM_BATCH_ENABLED:
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            self._iem_batch_cache = await self._iem_batch_fetcher.fetch_all(client)
        iem_count = sum(len(v) for v in self._iem_batch_cache.values())
        if iem_count > 0:
            log.info("IEM batch: %d obs across %d stations", iem_count, len(self._iem_batch_cache))
    except Exception:
        log.exception("IEM batch fetch failed - continuing with non-IEM sources")
        self._iem_batch_cache = {}
```

In `fetch()`, replace the `_fetch_iem_hourly()` call block with:

```python
if v2cfg.V2_IEM_BATCH_ENABLED:
    results.extend(self._iem_batch_cache.get(icao, []))
else:
    try:
        iem_rows = await self._fetch_iem_hourly(client, icao, info["iem_id"])
        results.extend(iem_rows)
    except Exception as e:
        log.warning("%s/%s IEM: %s", city, icao, e)
```

At the end of `run_cycle()`, clear both caches:

```python
self._metar_cache = {}
self._iem_batch_cache = {}
```

- [ ] **Step 6: Add station collector regression**

Append to `tests/test_async_station_collector.py`:

```python
@pytest.mark.asyncio
async def test_station_collector_uses_iem_batch_cache_when_enabled(monkeypatch):
    collector = AsyncStationCollector()
    collector.get_cities = lambda: {
        "Dallas": {
            "temperature_unit": "fahrenheit",
            "primary_station": "KDAL",
            "stations": {"KDAL": {"iem_id": "DAL", "role": "primary"}},
        }
    }
    monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
    collector._iem_batch_cache = {
        "KDAL": [
            {
                "station": "KDAL",
                "obs_time": "2026-05-28 13:51",
                "temp_f": 86.0,
                "temp_c": None,
                "source": "iem",
            }
        ]
    }
    client = AsyncMock()
    monkeypatch.setattr(collector, "_fetch_iem_hourly", AsyncMock(side_effect=AssertionError("old path used")))
    monkeypatch.setattr(collector, "_fetch_nws_latest", AsyncMock(return_value=[]))

    rows = await collector.fetch(client, "Dallas")

    assert rows[0]["station"] == "KDAL"
    assert rows[0]["source"] == "iem"
```

- [ ] **Step 7: Run IEM and station tests**

Run:

```bash
uv run pytest tests/test_iem_batch.py tests/test_async_station_collector.py::test_station_collector_uses_iem_batch_cache_when_enabled -q
```

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add v2/collectors/iem_batch.py v2/collectors/station.py tests/test_iem_batch.py tests/test_async_station_collector.py
git commit -m "feat: batch iem asos polling with cooldown"
```

---

### Task 5: Add D0 Source Freshness Report

**Files:**
- Create: `scripts/report_d0_source_freshness.py`
- Create: `tests/test_d0_source_freshness_report.py`

- [ ] **Step 1: Write report tests**

Create `tests/test_d0_source_freshness_report.py` with:

```python
from __future__ import annotations

from scripts.report_d0_source_freshness import bucket_age, summarize_redis_obs


def test_bucket_age():
    assert bucket_age(None) == "unknown"
    assert bucket_age(10.0) == "fresh_le_15m"
    assert bucket_age(15.0) == "fresh_le_15m"
    assert bucket_age(15.1) == "stale_gt_15m"


def test_summarize_redis_obs_counts_sources_and_alert():
    rows = [
        {"city": "A", "observed_max_source": "metar", "observed_max_age_min": 10.0},
        {"city": "B", "observed_max_source": "iem_asos", "observed_max_age_min": 16.0},
        {"city": "C", "observed_max_source": "metar", "observed_max_age_min": 45.0},
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["total_cities"] == 3
    assert summary["source_counts"]["metar"] == 2
    assert summary["age_bucket_counts"]["fresh_le_15m"] == 1
    assert summary["age_bucket_counts"]["stale_gt_15m"] == 2
    assert summary["stale_pct"] == 2 / 3
    assert summary["alert"] is True
```

- [ ] **Step 2: Run failing report tests**

Run:

```bash
uv run pytest tests/test_d0_source_freshness_report.py -q
```

Expected: FAIL with missing `scripts.report_d0_source_freshness`.

- [ ] **Step 3: Create freshness report**

Create `scripts/report_d0_source_freshness.py` with:

```python
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from datetime import datetime, timezone

import redis

from v2 import config as v2cfg


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def bucket_age(age_min: float | None) -> str:
    if age_min is None:
        return "unknown"
    if age_min <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"
    return "stale_gt_15m"


def summarize_redis_obs(rows: list[dict], *, alert_pct: float | None = None) -> dict:
    alert_pct = v2cfg.V2_D0_SOURCE_STALE_ALERT_PCT if alert_pct is None else alert_pct
    source_counts = Counter(str(row.get("observed_max_source") or "unknown") for row in rows)
    age_bucket_counts = Counter(bucket_age(row.get("observed_max_age_min")) for row in rows)
    total = len(rows)
    stale = age_bucket_counts["stale_gt_15m"]
    stale_pct = (stale / total) if total else 0.0
    return {
        "total_cities": total,
        "source_counts": dict(source_counts),
        "age_bucket_counts": dict(age_bucket_counts),
        "stale_pct": stale_pct,
        "alert": stale_pct > alert_pct,
        "rows": rows,
    }


def load_redis_obs(redis_url: str) -> list[dict]:
    client = redis.Redis.from_url(redis_url, decode_responses=True)
    now = datetime.now(timezone.utc)
    rows: list[dict] = []
    for city in sorted(v2cfg.ROOT_CITIES):
        key = v2cfg.KEY_OBS.format(city=city)
        data = client.hgetall(key)
        latest_time = _parse_time(data.get("latest_time"))
        age_min = None
        if latest_time is not None:
            age_min = (now - latest_time).total_seconds() / 60.0
            if not math.isfinite(age_min):
                age_min = None
        rows.append(
            {
                "city": city,
                "latest_source": data.get("latest_source"),
                "observed_max_source": data.get("observed_max_source"),
                "latest_time_utc": latest_time.isoformat() if latest_time else None,
                "observed_max_age_min": None if age_min is None else round(age_min, 2),
                "fresh_le_15m": age_min is not None and age_min <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN,
            }
        )
    return rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report D0 observed-source freshness from Redis.")
    parser.add_argument("--redis-url", default=v2cfg.REDIS_URL)
    parser.add_argument("--format", choices=["json", "md"], default="json")
    return parser.parse_args(argv)


def render_md(summary: dict) -> str:
    lines = [
        "# D0 Source Freshness",
        "",
        f"- Total cities: {summary['total_cities']}",
        f"- Stale >15m pct: {summary['stale_pct']:.1%}",
        f"- Alert: {summary['alert']}",
        "",
        "| City | Source | Age min | Fresh <=15m |",
        "|---|---|---:|---:|",
    ]
    for row in summary["rows"]:
        lines.append(
            "| {city} | {source} | {age} | {fresh} |".format(
                city=row["city"],
                source=row.get("observed_max_source") or "unknown",
                age="" if row.get("observed_max_age_min") is None else row["observed_max_age_min"],
                fresh=row.get("fresh_le_15m"),
            )
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = summarize_redis_obs(load_redis_obs(args.redis_url))
    if args.format == "json":
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(render_md(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run report tests**

Run:

```bash
uv run pytest tests/test_d0_source_freshness_report.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/report_d0_source_freshness.py tests/test_d0_source_freshness_report.py
git commit -m "feat: add d0 source freshness report"
```

---

### Task 6: Register Recurring Analytics And Docs

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `tests/test_recurring_analytics.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] **Step 1: Add recurring analytics tests**

Append to `tests/test_recurring_analytics.py`:

```python
def test_d0_source_freshness_reports_registered():
    reports = {report.name: report for report in REPORTS}

    assert "d0_source_freshness_2h" in reports
    assert reports["d0_source_freshness_2h"].cadence == "event"
    assert "scripts.report_d0_source_freshness" in " ".join(
        reports["d0_source_freshness_2h"].command
    )
    assert "d0_source_freshness_daily" in reports
    assert reports["d0_source_freshness_daily"].cadence == "daily"
    assert reports["d0_source_freshness_daily"].output_format == "md"
```

- [ ] **Step 2: Run failing recurring tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py::test_d0_source_freshness_reports_registered -q --no-cov
```

Expected: FAIL because reports are not registered.

- [ ] **Step 3: Register reports**

In `scripts/recurring_analytics.py`, add these entries after `d0_xgb_live_2h`:

```python
RecurringReport(
    name="d0_source_freshness_2h",
    cadence="event",
    command=[
        "uv",
        "run",
        "python",
        "-m",
        "scripts.report_d0_source_freshness",
        "--format",
        "json",
    ],
    output_format="json",
    purpose="Event-driven D0 observed-source freshness check after source or collector incidents.",
),
```

Add this daily entry near `d0_observation_source_quality_daily`:

```python
RecurringReport(
    name="d0_source_freshness_daily",
    cadence="daily",
    command=[
        "uv",
        "run",
        "python",
        "-m",
        "scripts.report_d0_source_freshness",
        "--format",
        "md",
    ],
    output_format="md",
    purpose="Daily D0 observed-source freshness, source mix, and stale city alert report.",
    companion_outputs=(
        CompanionOutput(
            name="d0_source_freshness_daily_json",
            command=[
                "uv",
                "run",
                "python",
                "-m",
                "scripts.report_d0_source_freshness",
                "--format",
                "json",
            ],
            output_format="json",
        ),
    ),
),
```

- [ ] **Step 4: Update docs**

In `docs/RECURRING_ANALYTICS.md`, add this row after D0 XGB live PF-max review:

```markdown
| Event-driven and Daily | D0 source freshness snapshot | `uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h` and `uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_daily` | `reports/recurring/event/d0_source_freshness_2h/` and `reports/recurring/daily/d0_source_freshness_daily/` | Report green requires unhealthy source pct at or under 40% and stale `>15m` cities at or under 40%; full source gate review also cross-checks no accepted D0 XGB live orders outside WU/IEM/METAR and no repeated IEM 429 cluster blocking fresh US obs |
```

In `docs/OPS_COMMANDS.md`, add this command to `/edge-analysis`:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_daily
```

- [ ] **Step 5: Run recurring docs tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py::test_d0_source_freshness_reports_registered -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add scripts/recurring_analytics.py tests/test_recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md
git commit -m "docs: register d0 source freshness analytics"
```

---

### Task 7: Regression, E2E, And Live Restart Check

**Files:**
- No code files

- [ ] **Step 1: Run focused regression**

Run:

```bash
uv run pytest \
  tests/test_metar_fast_collector.py \
  tests/test_iem_batch.py \
  tests/test_async_station_collector.py \
  tests/test_v2_collector_wiring.py \
  tests/test_recurring_analytics.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_signal_engine_d0_xgb_source_metadata.py \
  tests/test_d0_xgb_running_max_metrics.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 2: Run operational validation**

Run:

```bash
uv run python -m scripts.validate_v2_collectors --hours 48 --check
uv run python -m scripts.validate_v2_execution --hours 6
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h
```

Expected: collector validation passes or only known historical warnings remain; freshness report writes under `reports/recurring/event/d0_source_freshness_2h/`.

- [ ] **Step 3: Restart V2 and confirm one process**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
sleep 30
pgrep -fl "python.*v2.main"
```

Expected: exactly one `v2.main` process.

- [ ] **Step 4: Run post-restart checks**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 2
uv run python -m scripts.post_restart_gate
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h
```

Expected: `/health` GO, `/validate` PASS or investigated known external-region restrictions only, post-restart gate PASS, and D0 freshness report shows source-age distribution.

- [ ] **Step 5: Commit final docs or test fixture adjustments**

If only docs or test fixture adjustments were needed after validation, commit them:

```bash
git add docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests
git commit -m "test: verify d0 source freshness rollout"
```

If there are no changes, do not create an empty commit.

---

## Self-Review Checklist

| Spec Requirement | Plan Coverage |
|---|---|
| Keep D0 XGB live | Guardrails and Task 7 post-restart checks |
| METAR every 3 minutes | Task 1 config and Task 3 runner wiring |
| AviationWeather API first | Task 2 `_fetch_payload()` |
| AviationWeather cache fallback | Task 2 `_fetch_cache()` |
| Batch IEM by network | Task 4 `IemBatchFetcher` |
| IEM cooldown on 429 | Task 4 cooldown test and implementation |
| NWS/Open-Meteo blocked for live D0 | Guardrails defer to existing strict gate and Task 7 policy tests |
| Freshness diagnostics | Task 5 report and Task 6 recurring analytics |
| Alert if unhealthy source share is too high | Task 5 `alert` output and Task 6 green criteria |

## Execution Notes

- This plan is safe to execute while D0 XGB remains live because it adds fresh observation paths and reporting. It does not loosen live gates.
- If METAR API or cache response shape differs in production, fix `parse_metar_cache_bytes()` with a test that uses the real saved header row before restarting V2.
- If IEM batching produces fewer rows than the old path, leave `V2_IEM_BATCH_ENABLED=false` and keep METAR fast collector live while the IEM parser is corrected.
