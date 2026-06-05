"""Async station observation collector for V2 (#26).

Fetches hourly observations from multiple sources:
- US cities: IEM ASOS + NWS latest (per-station)
- International cities: Open-Meteo hourly (past_days=2)
- All cities: METAR (single batch call)

Also runs daily rollup (hourly → daily synthesis) and IEM daily retry.
Dual-writes to SQLite (station_obs_hourly/station_daily) + Redis (pm:obs:{city}).
"""

import asyncio
import csv
import io
import json
import logging
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import redis.asyncio as aioredis

import config as app_cfg
from utils import c_to_f, kmh_to_kt, nws_extract, parse_float, parse_int
from v2 import config as v2cfg
from v2.collectors.base import AsyncCollector, ParsedRecord
from v2.collectors.iem_batch import IemBatchFetcher
from v2.observation_sources import OBSERVATION_SOURCE_PRIORITY, normalize_observation_source
from v2.source_freshness_status import write_source_status

log = logging.getLogger(__name__)

METAR_URL = "https://aviationweather.gov/api/data/metar"
OPEN_METEO_URL = f"{app_cfg.OPEN_METEO_BASE}/forecast"
IEM_BATCH_COLLECTOR_STATUS = "iem_batch"
IEM_ASOS_SOURCE = "iem_asos"
_OBS_REDIS_LOCKS: dict[str, asyncio.Lock] = {}


def _obs_redis_lock(key: str) -> asyncio.Lock:
    lock = _OBS_REDIS_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _OBS_REDIS_LOCKS[key] = lock
    return lock


def _normalize_obs_time_to_utc(obs_time: str, tz_name: str | None) -> str:
    """Normalize local or offset-aware observation timestamps to UTC ISO strings."""
    try:
        parsed = datetime.fromisoformat(obs_time.replace("Z", "+00:00"))
    except ValueError:
        return obs_time

    if parsed.tzinfo is None:
        if tz_name:
            try:
                parsed = parsed.replace(tzinfo=ZoneInfo(tz_name))
            except Exception:
                parsed = parsed.replace(tzinfo=timezone.utc)
        else:
            parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iem_asos_obs_dt(obs_time: Any) -> datetime | None:
    text = str(obs_time or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iem_asos_freshness_counts(
    rows_by_station: dict[str, list[dict]],
    *,
    now: datetime,
    max_source_age_min: float | None,
) -> tuple[int, int, float | None, int, int]:
    fresh_count = 0
    stale_count = 0
    max_age_min: float | None = None
    invalid_count = 0
    future_count = 0
    for rows in rows_by_station.values():
        for row in rows:
            obs_dt = _parse_iem_asos_obs_dt(row.get("obs_time"))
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
            max_age_min = age_min if max_age_min is None else max(max_age_min, age_min)
            if max_source_age_min is None:
                stale_count += 1
                continue
            if age_min <= max_source_age_min:
                fresh_count += 1
            else:
                stale_count += 1
    stale_count += invalid_count + future_count
    return (
        fresh_count,
        stale_count,
        None if max_age_min is None else round(max_age_min, 2),
        invalid_count,
        future_count,
    )


def _is_iem_asos_cooldown_status(status: str) -> bool:
    normalized = str(status or "").strip().lower()
    return normalized == "cooldown_active" or normalized.endswith("_cooldown")


def _iem_asos_network_findings(
    network_status: dict[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    cooldowns = {
        network: status
        for network, status in network_status.items()
        if _is_iem_asos_cooldown_status(status)
    }
    errors = {
        network: status
        for network, status in network_status.items()
        if str(status or "").strip().lower() not in {"", "ok"}
        and not _is_iem_asos_cooldown_status(status)
    }
    return cooldowns, errors


def _format_iem_asos_network_findings(findings: dict[str, str]) -> str | None:
    if not findings:
        return None
    return "; ".join(f"{network}={status}" for network, status in sorted(findings.items()))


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


class AsyncStationCollector(AsyncCollector):
    """Async station observation collector.

    Collects from IEM, NWS, Open-Meteo, METAR, and current weather sources.
    US cities use IEM/NWS stations, international cities use Open-Meteo + current.
    METAR covers all 37 cities in a single batch call (aviationweather.gov).
    """

    def __init__(self):
        super().__init__()
        self._metar_cache: dict[str, list[dict]] = {}
        self._iem_batch_cache: dict[str, list[dict]] = {}
        self._iem_batch_fetcher = IemBatchFetcher()

    @property
    def name(self) -> str:
        return "station"

    async def _write_iem_asos_source_status(
        self,
        redis,
        *,
        now: datetime,
        fetch_error: str | None,
        result_errors: list[str],
    ) -> None:
        try:
            max_source_age_min = float(getattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", None))
        except (TypeError, ValueError):
            max_source_age_min = None

        fresh_count, stale_count, max_age_min, invalid_count, future_count = (
            _iem_asos_freshness_counts(
                self._iem_batch_cache,
                now=now,
                max_source_age_min=max_source_age_min,
            )
        )
        rows_returned = fresh_count + stale_count
        network_status = dict(self._iem_batch_fetcher.last_status_by_network)
        network_cooldowns, network_errors = _iem_asos_network_findings(network_status)
        network_error = _format_iem_asos_network_findings(network_errors)
        cooldown_message = _format_iem_asos_network_findings(network_cooldowns)
        store_error = "; ".join(str(error) for error in result_errors if error)
        last_error = (
            "; ".join(part for part in (fetch_error, network_error, store_error) if part) or None
        )
        status = "error" if last_error else "ok"
        if status == "ok" and network_cooldowns:
            status = "cooldown"
        if status == "ok" and rows_returned == 0:
            status = "empty"
        last_success_ts_utc = now.isoformat() if status == "ok" else ""
        cooldowns = {
            network: until.astimezone(timezone.utc).isoformat()
            for network, until in self._iem_batch_fetcher.cooldown_until_by_network.items()
        }

        try:
            await write_source_status(
                redis,
                IEM_BATCH_COLLECTOR_STATUS,
                now=now,
                status=status,
                fields={
                    "source": IEM_ASOS_SOURCE,
                    "fresh_count": fresh_count,
                    "stale_count": stale_count,
                    "invalid_count": invalid_count,
                    "future_count": future_count,
                    "max_age_min": "" if max_age_min is None else max_age_min,
                    "last_success_ts_utc": last_success_ts_utc,
                    "last_success_at": "",
                    "last_error": last_error or "",
                    "last_message": cooldown_message or last_error or "",
                    "max_source_age_min": max_source_age_min,
                    "network_status_json": json.dumps(network_status, sort_keys=True),
                    "network_cooldown_until_json": json.dumps(cooldowns, sort_keys=True),
                    "stations_returned": len(self._iem_batch_cache),
                    "rows_returned": rows_returned,
                },
            )
        except Exception as exc:
            log.warning("Could not write %s source status: %s", IEM_BATCH_COLLECTOR_STATUS, exc)

    async def run_cycle(self, redis, bus, **kwargs):
        """Override to pre-fetch METAR batch before per-city collection."""
        # Fetch METAR for all 37 cities in one HTTP call BEFORE per-city fetch
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                self._metar_cache = await self._fetch_metar_batch(client)
            metar_count = sum(len(v) for v in self._metar_cache.values())
            if metar_count > 0:
                log.debug(
                    "METAR batch: %d obs across %d stations",
                    metar_count,
                    len(self._metar_cache),
                )
        except Exception:
            log.exception("METAR batch fetch failed — continuing with other sources")
            self._metar_cache = {}

        # Fetch IEM/ASOS for US stations in network batches before per-city fetch.
        iem_fetch_error: str | None = None
        if v2cfg.V2_IEM_BATCH_ENABLED:
            try:
                async with httpx.AsyncClient(timeout=30) as client:
                    self._iem_batch_cache = await self._iem_batch_fetcher.fetch_all(client)
                iem_count = sum(len(v) for v in self._iem_batch_cache.values())
                if iem_count > 0:
                    log.info(
                        "IEM batch: %d obs across %d stations",
                        iem_count,
                        len(self._iem_batch_cache),
                    )
            except Exception as exc:
                log.exception("IEM batch fetch failed — continuing with other sources")
                iem_fetch_error = f"{type(exc).__name__}: {exc}"
                self._iem_batch_cache = {}

        try:
            # Run the normal per-city collection cycle (IEM/NWS/OM/current + cached batches)
            result = await super().run_cycle(redis, bus, **kwargs)
            if v2cfg.V2_IEM_BATCH_ENABLED:
                await self._write_iem_asos_source_status(
                    redis,
                    now=datetime.now(timezone.utc),
                    fetch_error=iem_fetch_error,
                    result_errors=result.errors,
                )
            return result
        finally:
            # Clear caches after cycle
            self._metar_cache = {}
            self._iem_batch_cache = {}

    async def fetch(self, client: httpx.AsyncClient, city: str, **kwargs) -> Any:
        """Fetch observations for a single city from all available sources.

        Returns dict with keys: 'hourly_obs' (list of tuples), 'source' (str).
        """
        city_cfg = self.get_cities()[city]
        is_us = city_cfg.get("temperature_unit", "fahrenheit") == "fahrenheit"
        results = []

        if is_us:
            # US city — fetch from IEM + NWS
            for icao, info in city_cfg.get("stations", {}).items():
                # IEM hourly
                try:
                    if v2cfg.V2_IEM_BATCH_ENABLED:
                        iem_rows = self._iem_batch_cache.get(icao)
                        if iem_rows is None:
                            network = (
                                info.get("iem_network")
                                or info.get("network")
                                or city_cfg.get("iem_network")
                            )
                            status = self._iem_batch_fetcher.last_status_by_network.get(
                                str(network)
                            )
                            rate_limited = status == "cooldown_active" or str(
                                status or ""
                            ).endswith("_cooldown")
                            failed = status and status not in {"ok", "cooldown_active"}
                            if failed and not rate_limited and info.get("iem_id"):
                                iem_rows = await self._fetch_iem_hourly(
                                    client,
                                    icao,
                                    info["iem_id"],
                                )
                            else:
                                iem_rows = []
                    else:
                        iem_rows = await self._fetch_iem_hourly(client, icao, info["iem_id"])
                    results.extend(iem_rows)
                except Exception as e:
                    log.warning("%s/%s IEM: %s", city, icao, e)

                # NWS latest
                try:
                    nws_rows = await self._fetch_nws_latest(client, icao)
                    results.extend(nws_rows)
                except Exception as e:
                    log.warning("%s/%s NWS: %s", city, icao, e)
        else:
            # International city — fetch from Open-Meteo hourly (historical backfill)
            try:
                om_rows = await self._fetch_open_meteo_hourly(client, city, city_cfg)
                results.extend(om_rows)
            except Exception as e:
                log.warning("%s Open-Meteo hourly: %s", city, e)

            # Also fetch current weather (real-time, 15-min resolution)
            # This fixes stale obs for cities where hourly historical lags (e.g., Mexico City 24h stale)
            try:
                current_rows = await self._fetch_open_meteo_current(client, city, city_cfg)
                results.extend(current_rows)
            except Exception as e:
                log.warning("%s Open-Meteo current: %s", city, e)

        # ALL cities: METAR batch (aviationweather.gov, raw station measurements)
        # METAR matches WU perfectly (0.00°C MAE) — this is the best obs source.
        # Fetched per-city here but the actual HTTP call is batched (see _metar_cache).
        station = city_cfg.get("primary_station")
        if station and hasattr(self, "_metar_cache") and self._metar_cache:
            metar_rows = self._metar_cache.get(station, [])
            results.extend(metar_rows)

        return results

    async def _fetch_iem_hourly(self, client, station_icao, iem_id):
        """Fetch last 2 hours of obs from IEM ASOS."""
        now = datetime.now(timezone.utc)
        start = now - timedelta(hours=2)
        params = {
            "station": iem_id,
            "data": "tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp",
            "tz": "UTC",
            "format": "onlycomma",
            "latlon": "no",
            "elev": "no",
            "sts": start.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ets": now.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        resp = await self.fetch_with_retry(client, app_cfg.IEM_BASE, params=params, timeout=30)
        cleaned = "\n".join(line for line in resp.text.splitlines() if not line.startswith("#"))
        reader = csv.DictReader(io.StringIO(cleaned))
        rows = []
        for rec in reader:
            obs_time = rec.get("valid")
            if not obs_time:
                continue
            rows.append(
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

    async def _fetch_nws_latest(self, client, station_icao):
        """Fetch latest observation from NWS API."""
        url = f"{app_cfg.NWS_BASE}/stations/{station_icao}/observations/latest"
        resp = await self.fetch_with_retry(client, url, timeout=30)
        data = resp.json()
        props = data.get("properties", {})
        obs_time = props.get("timestamp")
        if not obs_time:
            return []

        temp_c = nws_extract(props, "temperature")
        temp_f = c_to_f(temp_c) if temp_c is not None else None
        dewp_c = nws_extract(props, "dewpoint")
        dewp_f = c_to_f(dewp_c) if dewp_c is not None else None
        wind_dir = nws_extract(props, "windDirection")
        wind_kmh = nws_extract(props, "windSpeed")
        gust_kmh = nws_extract(props, "windGust")
        press_pa = nws_extract(props, "barometricPressure")
        vis_m = nws_extract(props, "visibility")

        cloud_layers = props.get("cloudLayers") or []
        sky = cloud_layers[0].get("amount") if cloud_layers else None
        precip_mm = nws_extract(props, "precipitationLastHour")

        return [
            {
                "station": station_icao,
                "obs_time": obs_time,
                "temp_f": temp_f,
                "temp_c": temp_c,
                "dewpoint_f": dewp_f,
                "wind_dir": parse_int(wind_dir),
                "wind_speed_kt": kmh_to_kt(wind_kmh) if wind_kmh else None,
                "wind_gust_kt": kmh_to_kt(gust_kmh) if gust_kmh else None,
                "pressure_mb": round(press_pa / 100, 1) if press_pa else None,
                "visibility_mi": round(vis_m / 1609.344, 1) if vis_m else None,
                "sky_condition": sky,
                "precip_1hr_in": round(precip_mm / 25.4, 2) if precip_mm else None,
                "source": "nws",
            }
        ]

    async def _fetch_open_meteo_hourly(self, client, city, city_cfg):
        """Fetch recent hourly obs for international city from Open-Meteo."""
        native_unit = city_cfg.get("temperature_unit", "fahrenheit")
        is_celsius = native_unit == "celsius"
        station = city_cfg["primary_station"]
        tz_name = city_cfg.get("tz")
        resp = await self.fetch_with_retry(
            client,
            OPEN_METEO_URL,
            params={
                "latitude": city_cfg["lat"],
                "longitude": city_cfg["lon"],
                "hourly": "temperature_2m",
                "temperature_unit": native_unit,
                "timezone": city_cfg["tz"],
                "past_days": 2,
                "forecast_days": 0,
            },
            timeout=30,
        )
        data = resp.json()
        hourly = data.get("hourly", {})
        times = hourly.get("time", [])
        temps = hourly.get("temperature_2m", [])

        rows = []
        for i, obs_time in enumerate(times):
            raw_temp = temps[i] if i < len(temps) else None
            if raw_temp is None:
                continue
            rows.append(
                {
                    "station": station,
                    "obs_time": _normalize_obs_time_to_utc(obs_time, tz_name),
                    "temp_f": c_to_f(raw_temp) if is_celsius else raw_temp,
                    "temp_c": raw_temp if is_celsius else None,
                    "dewpoint_f": None,
                    "wind_dir": None,
                    "wind_speed_kt": None,
                    "wind_gust_kt": None,
                    "pressure_mb": None,
                    "visibility_mi": None,
                    "sky_condition": None,
                    "precip_1hr_in": None,
                    "source": "open_meteo",
                }
            )
        return rows

    async def _fetch_metar_batch(self, client: httpx.AsyncClient) -> dict[str, list[dict]]:
        """Fetch recent METARs for ALL 37 stations in a single API call.

        Returns dict mapping station ICAO → list of obs dicts.
        METAR matches WU perfectly (0.00°C MAE for INTL, 0.72°F for US)
        because both read from the same airport instrument.

        aviationweather.gov is a public FAA API with no documented rate limit.
        At 96 requests/day (every 15 min), load is negligible.
        """
        all_icaos = [
            cfg["primary_station"] for cfg in app_cfg.CITIES.values() if cfg.get("primary_station")
        ]
        # Kalshi-only stations: not in config.CITIES but needed for resolution data.
        # These stations only feed METAR obs — no signal generation, no model training.
        kalshi_extra = [
            "KNYC",
            "KMDW",
            "KHOU",  # Kalshi uses different stations than Polymarket
            "KPHX",
            "KPHL",
            "KDCA",
            "KMSP",
            "KBOS",  # Kalshi-only cities
            "KLAS",
            "KOKC",
            "KMSY",
            "KSAT",  # Kalshi-only cities
        ]
        for icao in kalshi_extra:
            if icao not in all_icaos:
                all_icaos.append(icao)
        ids = ",".join(all_icaos)

        resp = await client.get(
            METAR_URL,
            params={"ids": ids, "format": "json", "hours": 2},
            timeout=30,
        )
        resp.raise_for_status()
        raw = resp.json()

        if not isinstance(raw, list):
            log.warning("METAR API returned unexpected format: %s", type(raw))
            return {}

        result: dict[str, list[dict]] = {}
        for obs in raw:
            icao = obs.get("icaoId")
            if not icao or icao not in all_icaos:
                continue

            obs_ts = obs.get("obsTime")
            if obs_ts is None:
                continue

            obs_dt = datetime.fromtimestamp(obs_ts, tz=timezone.utc)
            obs_time_str = obs_dt.strftime("%Y-%m-%d %H:%M:%S")

            temp_c = obs.get("temp")
            if temp_c is None:
                continue

            temp_f = c_to_f(temp_c)
            dewp_c = obs.get("dewp")
            wdir = obs.get("wdir")
            if isinstance(wdir, str) and wdir == "VRB":
                wdir = None
            wspd = obs.get("wspd")
            wgst = obs.get("wgst")
            altim = obs.get("altim")
            visib = obs.get("visib")
            clouds = obs.get("clouds", [])
            sky = clouds[0].get("cover", "") if clouds else None

            row = {
                "station": icao,
                "obs_time": obs_time_str,
                "temp_f": temp_f,
                "temp_c": temp_c,
                "dewpoint_f": c_to_f(dewp_c) if dewp_c is not None else None,
                "wind_dir": parse_int(wdir),
                "wind_speed_kt": parse_float(wspd),
                "wind_gust_kt": parse_float(wgst),
                "pressure_mb": parse_float(altim),
                "visibility_mi": parse_float(visib),  # Can be "6+" → parse_float handles gracefully
                "sky_condition": sky,
                "precip_1hr_in": None,
                "source": "metar",
            }

            if icao not in result:
                result[icao] = []
            result[icao].append(row)

        return result

    async def _fetch_open_meteo_current(self, client, city, city_cfg):
        """Fetch current weather (real-time, 15-min resolution) for INTL cities.

        The 'current' parameter on the Open-Meteo forecast endpoint returns a
        model-interpolated temperature snapshot updated every 15 minutes. This is
        much fresher than the historical hourly endpoint which can lag 1-24 hours
        for some stations (e.g., Mexico City MMMX).

        Provides the primary obs data for running max (#67) on INTL cities.
        """
        native_unit = city_cfg.get("temperature_unit", "fahrenheit")
        is_celsius = native_unit == "celsius"
        station = city_cfg["primary_station"]
        tz_name = city_cfg.get("tz")

        resp = await self.fetch_with_retry(
            client,
            OPEN_METEO_URL,
            params={
                "latitude": city_cfg["lat"],
                "longitude": city_cfg["lon"],
                "current": "temperature_2m",
                "temperature_unit": native_unit,
                "timezone": city_cfg["tz"],
                "forecast_days": 0,
            },
            timeout=15,
        )
        data = resp.json()
        current = data.get("current", {})
        temp = current.get("temperature_2m")
        obs_time = current.get("time")

        if temp is None or obs_time is None:
            return []

        return [
            {
                "station": station,
                "obs_time": _normalize_obs_time_to_utc(obs_time, tz_name),
                "temp_f": c_to_f(temp) if is_celsius else temp,
                "temp_c": temp if is_celsius else None,
                "dewpoint_f": None,
                "wind_dir": None,
                "wind_speed_kt": None,
                "wind_gust_kt": None,
                "pressure_mb": None,
                "visibility_mi": None,
                "sky_condition": None,
                "precip_1hr_in": None,
                "source": "current",
            }
        ]

    def parse(self, city: str, raw_data: Any, fetch_ts: str) -> list[ParsedRecord]:
        """Convert raw obs dicts to ParsedRecords."""
        records = []
        for obs in raw_data:
            if obs.get("temp_f") is None and obs.get("temp_c") is None:
                continue
            fields = {
                "station": obs["station"],
                "obs_time": obs["obs_time"],
                "source": obs["source"],
                "temp_f": obs["temp_f"],
            }
            meta = {
                "fetch_ts": fetch_ts,
                "temp_c": obs.get("temp_c"),
                "dewpoint_f": obs.get("dewpoint_f"),
                "wind_dir": obs.get("wind_dir"),
                "wind_speed_kt": obs.get("wind_speed_kt"),
                "wind_gust_kt": obs.get("wind_gust_kt"),
                "pressure_mb": obs.get("pressure_mb"),
                "visibility_mi": obs.get("visibility_mi"),
                "sky_condition": obs.get("sky_condition"),
                "precip_1hr_in": obs.get("precip_1hr_in"),
            }
            records.append(ParsedRecord(fields=fields, meta=meta))
        return records

    def store_sqlite(self, conn: sqlite3.Connection, records: list[ParsedRecord]) -> int:
        """Write observation records to station_obs_hourly."""
        rows = []
        for seq, rec in enumerate(records):
            f = rec.fields
            m = rec.meta
            rows.append(
                (
                    f["station"],
                    f["obs_time"],
                    f["temp_f"],
                    m.get("dewpoint_f"),
                    m.get("wind_dir"),
                    m.get("wind_speed_kt"),
                    m.get("wind_gust_kt"),
                    m.get("pressure_mb"),
                    m.get("visibility_mi"),
                    m.get("sky_condition"),
                    m.get("precip_1hr_in"),
                    f["source"],
                    m.get("temp_c"),
                )
            )
        if not rows:
            return 0
        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_obs_hourly "
            "(station, obs_time, temp_f, dewpoint_f, wind_dir, wind_speed_kt, "
            "wind_gust_kt, pressure_mb, visibility_mi, sky_condition, "
            "precip_1hr_in, source, temp_c) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        return cur.rowcount

    async def store_redis(
        self,
        redis: aioredis.Redis,
        city: str,
        records: list[ParsedRecord],
    ) -> bool:
        """Update Redis obs cache with latest max temp for this city."""
        city_cfg = self.get_cities()[city]
        is_celsius = city_cfg.get("temperature_unit") == "celsius"
        city_tz = ZoneInfo(city_cfg.get("tz", "UTC"))
        now_utc = datetime.now(timezone.utc)
        local_today = now_utc.astimezone(city_tz).date().isoformat()

        source_rank = OBSERVATION_SOURCE_PRIORITY

        def _mapped_source(source: str | None) -> str | None:
            return normalize_observation_source(source)

        def _obs_dt(obs_time: str | None, source: str | None) -> datetime | None:
            text = str(obs_time or "").strip()
            if not text:
                return None
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
            if parsed.tzinfo is None:
                if str(source or "").strip().lower() in {
                    "current",
                    "open_meteo",
                    "open_meteo_proxy",
                }:
                    parsed = parsed.replace(tzinfo=city_tz)
                else:
                    parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)

        def _is_fresh(obs_dt: datetime | None, source: str | None) -> bool:
            if obs_dt is None:
                return False
            age_min = (now_utc - obs_dt).total_seconds() / 60.0
            source_age_limit = v2cfg.d0_xgb_live_source_age_limit_min(source)
            return -5.0 <= age_min <= source_age_limit

        obs_items = []
        for seq, rec in enumerate(records):
            temp_f = rec.fields["temp_f"]
            temp_c = rec.meta.get("temp_c")
            native = temp_c if (is_celsius and temp_c is not None) else temp_f
            if native is None:
                continue

            obs_time = rec.fields["obs_time"]
            raw_source = rec.fields.get("source")
            obs_dt = _obs_dt(obs_time, raw_source)
            if obs_dt is not None and obs_dt.astimezone(city_tz).date().isoformat() != local_today:
                continue
            obs_items.append(
                {
                    "temp": native,
                    "obs_time": obs_time,
                    "obs_dt": obs_dt,
                    "source": _mapped_source(raw_source),
                    "seq": seq,
                }
            )

        if not obs_items:
            return False

        key = v2cfg.KEY_OBS.format(city=city)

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
                and _is_fresh(state.latest_dt, source)
            ]
            candidate_sources = fresh_sources or list(source_states)
            best_rank = min(source_rank[source] for source in candidate_sources)
            best_sources = [
                source for source in candidate_sources if source_rank[source] == best_rank
            ]
            observed_source = min(best_sources, key=lambda source: source_rank[source])

        async with _obs_redis_lock(key):
            existing_data = await redis.hgetall(key)

            def _decode(value):
                return value.decode() if isinstance(value, bytes) else value

            def _get_existing(field: str):
                if not existing_data:
                    return None
                if field in existing_data:
                    return _decode(existing_data[field])
                bfield = field.encode()
                if bfield in existing_data:
                    return _decode(existing_data[bfield])
                return None

            def _existing_source_state(source: str) -> _ObsSourceState | None:
                existing_source_date = _get_existing(
                    _source_state_field(source, "market_local_date")
                )
                if existing_source_date != local_today:
                    return None
                existing_source_max = _get_existing(_source_state_field(source, "max_so_far"))
                existing_source_latest_time = _get_existing(
                    _source_state_field(source, "latest_time")
                )
                existing_source_latest_temp = _get_existing(
                    _source_state_field(source, "latest_temp")
                )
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

            def _existing_global_source_state() -> _ObsSourceState | None:
                existing_date = _get_existing("observed_market_local_date")
                existing_source = _mapped_source(_get_existing("observed_max_source"))
                if (
                    existing_date != local_today
                    or existing_source is None
                    or existing_source not in source_rank
                ):
                    return None
                existing_max = _get_existing("max_so_far")
                existing_latest_time = _get_existing("latest_time")
                existing_latest_temp = _get_existing("latest_temp")
                current_state = source_states.get(existing_source)
                if existing_max is None:
                    return None
                if existing_latest_time is None and current_state is not None:
                    existing_latest_time = current_state.latest_time
                if existing_latest_temp is None and current_state is not None:
                    existing_latest_temp = str(current_state.latest_temp)
                if existing_latest_time is None or existing_latest_temp is None:
                    return None
                try:
                    return _ObsSourceState(
                        source=existing_source,
                        max_temp=float(existing_max),
                        latest_temp=float(existing_latest_temp),
                        latest_time=str(existing_latest_time),
                        latest_dt=_obs_dt(str(existing_latest_time), existing_source),
                        local_date=local_today,
                    )
                except (TypeError, ValueError):
                    return None

            sources_to_merge = tuple(v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES) + (
                "nws_latest",
                "open_meteo_proxy",
            )
            for source in sources_to_merge:
                existing_state = _existing_source_state(source)
                if existing_state is None:
                    continue
                current_state = source_states.get(source)
                if current_state is None:
                    source_states[source] = existing_state
                    continue
                if existing_state.max_temp > current_state.max_temp:
                    current_state.max_temp = existing_state.max_temp
                if existing_state.latest_dt is not None and (
                    current_state.latest_dt is None
                    or existing_state.latest_dt > current_state.latest_dt
                ):
                    current_state.latest_temp = existing_state.latest_temp
                    current_state.latest_time = existing_state.latest_time
                    current_state.latest_dt = existing_state.latest_dt

            legacy_state = _existing_global_source_state()
            if legacy_state is not None and source_states.get(legacy_state.source) is None:
                source_states[legacy_state.source] = legacy_state
            elif legacy_state is not None:
                current_state = source_states[legacy_state.source]
                if legacy_state.max_temp > current_state.max_temp:
                    current_state.max_temp = legacy_state.max_temp
                if legacy_state.latest_dt is not None and (
                    current_state.latest_dt is None
                    or legacy_state.latest_dt > current_state.latest_dt
                ):
                    current_state.latest_temp = legacy_state.latest_temp
                    current_state.latest_time = legacy_state.latest_time
                    current_state.latest_dt = legacy_state.latest_dt

            if source_states:
                fresh_sources = [
                    source
                    for source, state in source_states.items()
                    if source in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES
                    and _is_fresh(state.latest_dt, source)
                ]
                candidate_sources = fresh_sources or list(source_states)
                best_rank = min(source_rank.get(source, 999) for source in candidate_sources)
                best_sources = [
                    source
                    for source in candidate_sources
                    if source_rank.get(source, 999) == best_rank
                ]
                observed_source = min(best_sources, key=lambda source: source_rank.get(source, 999))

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

            mapping = {
                "city": city,
                "observed_market_local_date": local_today,
                "max_so_far": str(max_temp),
                "latest_temp": latest_temp,
                "latest_time": latest_time,
            }
            if observed_source:
                mapping["observed_max_source"] = observed_source
            if latest_source and latest_time:
                mapping["latest_source"] = latest_source
            for source, state in source_states.items():
                mapping[_source_state_field(source, "max_so_far")] = str(state.max_temp)
                mapping[_source_state_field(source, "latest_time")] = state.latest_time
                mapping[_source_state_field(source, "latest_temp")] = str(state.latest_temp)
                mapping[_source_state_field(source, "market_local_date")] = state.local_date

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
            changed = any(_get_existing(field) != mapping.get(field) for field in tracked_fields)
            if not changed:
                await redis.expire(key, v2cfg.TTL_OBS)
                return False

            await redis.hset(
                key,
                mapping=mapping,
            )
            fields_to_delete = tuple(field for field in tracked_fields if field not in mapping)
            if fields_to_delete:
                await redis.hdel(key, *fields_to_delete)
            await redis.expire(key, v2cfg.TTL_OBS)
            return True

    def stream_key(self, city: str) -> str:
        return v2cfg.STREAM_STATION.format(city=city)

    def run_rollup(self) -> int:
        """Run daily rollup — synthesize station_daily from hourly obs.

        This is a DB-only operation (no API calls). Reuses V1 rollup logic.
        Called after all cities are collected.
        """
        from collectors.station_collector import rollup_daily

        try:
            return rollup_daily()
        except Exception as e:
            log.warning("Rollup failed: %s", e)
            return 0
