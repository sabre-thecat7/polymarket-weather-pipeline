from __future__ import annotations

import asyncio
import csv
import gzip
import io
import logging
import math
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
from v2.source_freshness_status import write_source_status

log = logging.getLogger(__name__)

AVIATIONWEATHER_CACHE_URL = "https://aviationweather.gov/data/cache/metars.cache.csv.gz"
METAR_SOURCE_STATUS_SOURCE = "metar"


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


def _parse_utc_obs_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _freshness_threshold_min() -> float | None:
    try:
        threshold = float(v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN)
    except (AttributeError, TypeError, ValueError):
        return None
    if not math.isfinite(threshold) or threshold < 0:
        return None
    return threshold


def _observation_age_summary(
    rows_by_station: dict[str, list[dict[str, Any]]],
    now: datetime,
) -> tuple[int, int, float | None, int, int]:
    threshold_min = _freshness_threshold_min()
    ages_min: list[float] = []
    invalid_count = 0
    future_count = 0
    for rows in rows_by_station.values():
        for row in rows:
            obs_dt = _parse_utc_obs_time(row.get("obs_time"))
            if obs_dt is None:
                invalid_count += 1
                continue
            age_min = (now - obs_dt).total_seconds() / 60.0
            if not math.isfinite(age_min):
                invalid_count += 1
                continue
            if age_min < 0:
                future_count += 1
                continue
            ages_min.append(age_min)

    if threshold_min is None:
        return (
            0,
            len(ages_min) + invalid_count + future_count,
            max(ages_min) if ages_min else None,
            invalid_count,
            future_count,
        )

    fresh_count = sum(1 for age_min in ages_min if 0 <= age_min <= threshold_min)
    stale_count = len(ages_min) - fresh_count + invalid_count + future_count
    return (
        fresh_count,
        stale_count,
        max(ages_min) if ages_min else None,
        invalid_count,
        future_count,
    )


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

    async def _write_metar_source_status(
        self,
        redis,
        *,
        status: str,
        result: CollectionResult,
        rows_by_station: dict[str, list[dict[str, Any]]] | None,
        now: datetime,
        payload_source: str = "",
        payload_status: str = "",
        last_error: str | None = None,
        message: str = "",
    ) -> None:
        try:
            fresh_count, stale_count, max_age_min, invalid_count, future_count = (
                _observation_age_summary(
                    rows_by_station or {},
                    now,
                )
            )
            last_success_ts_utc = now.isoformat() if status == "ok" else ""
            await write_source_status(
                redis,
                self.name,
                now=now,
                status=status,
                fields={
                    "source": METAR_SOURCE_STATUS_SOURCE,
                    "fresh_count": fresh_count,
                    "stale_count": stale_count,
                    "invalid_count": invalid_count,
                    "future_count": future_count,
                    "max_age_min": "" if max_age_min is None else round(max_age_min, 3),
                    "last_success_ts_utc": last_success_ts_utc,
                    "last_success_at": "",
                    "last_error": last_error or "",
                    "payload_source": payload_source,
                    "payload_status": payload_status,
                    "cities_attempted": result.cities_attempted,
                    "cities_succeeded": result.cities_succeeded,
                    "rows_inserted": result.rows_inserted,
                    "duration_s": round(result.duration_s, 3),
                    "last_message": message,
                },
            )
        except Exception as exc:
            log.warning("METAR fast source status write failed: %s", exc)

    async def run_cycle(self, redis, bus, **kwargs) -> CollectionResult:
        start = time.monotonic()
        city_map = self._station_city_map()
        cities = self.get_cities()
        result = CollectionResult(collector=self.name, cities_attempted=len(cities))
        payload: MetarBatchPayload | None = None
        fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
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
        except Exception as exc:
            result.duration_s = time.monotonic() - start
            last_error = f"{type(exc).__name__}: {exc}"
            await self._write_metar_source_status(
                redis,
                status="error",
                result=result,
                rows_by_station=payload.rows_by_station if payload is not None else {},
                now=datetime.now(timezone.utc),
                payload_source=payload.source if payload is not None else "",
                payload_status=payload.status if payload is not None else "",
                last_error=last_error,
                message=last_error,
            )
            raise

        result.duration_s = time.monotonic() - start
        collection_status = "ok" if result.cities_succeeded else "error"
        observation_count = sum(len(rows) for rows in payload.rows_by_station.values())
        if observation_count == 0:
            source_status = "empty"
            last_error = None
        elif result.cities_succeeded:
            source_status = "ok"
            last_error = None
        else:
            source_status = "error"
            last_error = "METAR observations fetched but no city records stored"
        message = (
            f"{payload.source}:{payload.status}; "
            f"{result.cities_succeeded}/{result.cities_attempted} cities, "
            f"{result.rows_inserted} rows"
        )
        await self._write_metar_source_status(
            redis,
            status=source_status,
            result=result,
            rows_by_station=payload.rows_by_station,
            now=datetime.now(timezone.utc),
            payload_source=payload.source,
            payload_status=payload.status,
            last_error=last_error,
            message=message,
        )
        log_collection(self.name, collection_status, message, result.rows_inserted)
        log.info("%s: cycle complete in %.1fs - %s", self.name, result.duration_s, message)
        return result
