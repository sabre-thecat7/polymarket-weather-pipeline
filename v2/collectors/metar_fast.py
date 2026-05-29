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
from v2.collectors.station import METAR_URL, AsyncStationCollector

log = logging.getLogger(__name__)

AVIATIONWEATHER_CACHE_URL = "https://aviationweather.gov/data/cache/metars.cache.csv.gz"


@dataclass
class MetarBatchPayload:
    rows_by_station: dict[str, list[dict[str, Any]]]
    source: str
    status: str


def _first_present(row: dict[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return value
    return None


def _utc_storage_time(parsed: datetime) -> str:
    return parsed.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


def _utc_storage_time_from_epoch(value: Any) -> str | None:
    try:
        return _utc_storage_time(datetime.fromtimestamp(float(value), tz=timezone.utc))
    except (OSError, TypeError, ValueError):
        return None


def _normalize_utc_storage_time(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return _utc_storage_time(parsed)


def _append_station_row(
    result: dict[str, list[dict[str, Any]]],
    station: str,
    obs_time: str,
    temp_c: float,
    row: dict[str, Any],
) -> None:
    wind_dir = _first_present(row, ("wdir", "wind_dir_degrees", "wind_dir"))
    if isinstance(wind_dir, str) and wind_dir.upper() == "VRB":
        wind_dir = None

    dewpoint_c = parse_float(_first_present(row, ("dewp", "dewpoint_c")))
    clouds = row.get("clouds")
    sky_condition = _first_present(row, ("sky_cover", "skyc1"))
    if isinstance(clouds, list) and clouds:
        first_cloud = clouds[0]
        if isinstance(first_cloud, dict):
            sky_condition = first_cloud.get("cover") or sky_condition

    result.setdefault(station, []).append(
        {
            "station": station,
            "obs_time": obs_time,
            "temp_f": c_to_f(temp_c),
            "temp_c": temp_c,
            "dewpoint_f": c_to_f(dewpoint_c) if dewpoint_c is not None else None,
            "wind_dir": parse_int(wind_dir),
            "wind_speed_kt": parse_float(_first_present(row, ("wspd", "wind_speed_kt"))),
            "wind_gust_kt": parse_float(_first_present(row, ("wgst", "wind_gust_kt"))),
            "pressure_mb": parse_float(
                _first_present(row, ("altim", "sea_level_pressure_mb", "mslp"))
            ),
            "visibility_mi": parse_float(
                _first_present(row, ("visib", "visibility_statute_mi", "vsby"))
            ),
            "sky_condition": sky_condition,
            "precip_1hr_in": None,
            "source": "metar",
        }
    )


def parse_metar_api_rows(
    raw_rows: list[dict[str, Any]],
    allowed_stations: set[str],
) -> dict[str, list[dict[str, Any]]]:
    allowed = {station.upper() for station in allowed_stations}
    result: dict[str, list[dict[str, Any]]] = {}
    for row in raw_rows:
        station = str(row.get("icaoId") or "").strip().upper()
        if station not in allowed:
            continue

        obs_time = _utc_storage_time_from_epoch(row.get("obsTime"))
        temp_c = parse_float(row.get("temp"))
        if obs_time is None or temp_c is None:
            continue

        _append_station_row(result, station, obs_time, temp_c, row)
    return result


def parse_metar_cache_bytes(
    content: bytes,
    allowed_stations: set[str],
) -> dict[str, list[dict[str, Any]]]:
    allowed = {station.upper() for station in allowed_stations}
    text = gzip.decompress(content).decode("utf-8", errors="replace")
    reader = csv.DictReader(line for line in io.StringIO(text) if not line.startswith("#"))
    result: dict[str, list[dict[str, Any]]] = {}
    for row in reader:
        station = (
            str(_first_present(row, ("station_id", "icaoId", "station")) or "").strip().upper()
        )
        if station not in allowed:
            continue

        obs_time = _normalize_utc_storage_time(
            _first_present(row, ("observation_time", "obsTime", "valid", "obs_time"))
        )
        temp_c = parse_float(_first_present(row, ("temp_c", "temp")))
        if obs_time is None or temp_c is None:
            continue

        _append_station_row(result, station, obs_time, temp_c, row)
    return result


class AsyncMetarFastCollector:
    name = "metar_fast"

    def __init__(self, station_collector: AsyncStationCollector | None = None):
        self.station_collector = station_collector or AsyncStationCollector()
        self._last_request_monotonic = 0.0
        self._backoff_until_monotonic = 0.0
        self._backoff_delay_s = float(v2cfg.V2_METAR_FAST_BACKOFF_BASE_S)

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

    async def _get_with_gap(
        self,
        client: httpx.AsyncClient,
        url: str,
        **kwargs,
    ) -> httpx.Response:
        await self._respect_request_gap()
        self._last_request_monotonic = time.monotonic()
        return await client.get(url, **kwargs)

    async def _fetch_payload(
        self,
        client: httpx.AsyncClient,
        stations: set[str],
    ) -> MetarBatchPayload:
        if time.monotonic() < self._backoff_until_monotonic:
            return await self._fetch_cache(client, stations, "backoff_cache")

        try:
            resp = await self._get_with_gap(
                client,
                METAR_URL,
                params={"ids": ",".join(sorted(stations)), "format": "json", "hours": 2},
                timeout=20,
            )
            resp.raise_for_status()
            raw_rows = resp.json()
            if not isinstance(raw_rows, list):
                raise ValueError(f"METAR API returned {type(raw_rows).__name__}")
            self._backoff_delay_s = float(v2cfg.V2_METAR_FAST_BACKOFF_BASE_S)
            return MetarBatchPayload(parse_metar_api_rows(raw_rows, stations), "api", "ok")
        except Exception as exc:
            log.warning("METAR fast API failed, using cache fallback: %s", exc)
            now = time.monotonic()
            self._backoff_until_monotonic = now + min(
                self._backoff_delay_s,
                float(v2cfg.V2_METAR_FAST_BACKOFF_MAX_S),
            )
            self._backoff_delay_s = min(
                self._backoff_delay_s * 2,
                float(v2cfg.V2_METAR_FAST_BACKOFF_MAX_S),
            )
            return await self._fetch_cache(client, stations, "cache_fallback")

    async def _fetch_cache(
        self,
        client: httpx.AsyncClient,
        stations: set[str],
        status: str,
    ) -> MetarBatchPayload:
        resp = await self._get_with_gap(client, AVIATIONWEATHER_CACHE_URL, timeout=30)
        resp.raise_for_status()
        return MetarBatchPayload(parse_metar_cache_bytes(resp.content, stations), "cache", status)

    async def _store_redis_if_changed(self, redis, city: str, records) -> bool:
        changed = await self.station_collector.store_redis(redis, city, records)
        return True if changed is None else bool(changed)

    async def run_cycle(self, redis, bus, **kwargs) -> CollectionResult:
        start = time.monotonic()
        city_map = self._station_city_map()
        cities = self.get_cities()
        result = CollectionResult(collector=self.name, cities_attempted=len(cities))
        fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        async with httpx.AsyncClient(
            headers={"User-Agent": "polymarket-weather-v2/1.0"},
            follow_redirects=True,
        ) as client:
            payload = await self._fetch_payload(client, set(city_map))

        conn = get_db()
        try:
            for station, station_cities in city_map.items():
                raw_rows = payload.rows_by_station.get(station, [])
                if not raw_rows:
                    continue
                for city in station_cities:
                    records = self.station_collector.parse(city, raw_rows, fetch_ts)
                    if not records:
                        continue
                    rows_inserted = self.station_collector.store_sqlite(conn, records)
                    conn.commit()
                    changed = await self._store_redis_if_changed(redis, city, records)
                    if changed:
                        await bus.publish(
                            self.station_collector.stream_key(city),
                            {
                                "type": "station_sync",
                                "city": city,
                                "rows": str(rows_inserted),
                                "ts": fetch_ts,
                            },
                        )
                    result.rows_inserted += rows_inserted
                    result.cities_succeeded += 1
        finally:
            conn.close()

        result.duration_s = time.monotonic() - start
        status = "ok" if result.cities_succeeded else "error"
        message = (
            f"{payload.source}:{payload.status}; "
            f"{result.cities_succeeded}/{result.cities_attempted} cities, "
            f"{result.rows_inserted} rows"
        )
        log_collection(self.name, status, message, result.rows_inserted)
        log.info("%s: cycle complete in %.1fs - %s", self.name, result.duration_s, message)
        return result
