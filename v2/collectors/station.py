"""Async station observation collector for V2 (#26).

Fetches hourly observations from multiple sources:
- US cities: IEM ASOS + NWS latest (per-station)
- International cities: Open-Meteo hourly (past_days=2)
- All cities: METAR (single batch call)

Also runs daily rollup (hourly → daily synthesis) and IEM daily retry.
Dual-writes to SQLite (station_obs_hourly/station_daily) + Redis (pm:obs:{city}).
"""

import csv
import io
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import redis.asyncio as aioredis

import config as app_cfg
from v2 import config as v2cfg
from v2.collectors.base import AsyncCollector, ParsedRecord

log = logging.getLogger(__name__)

METAR_URL = "https://aviationweather.gov/api/data/metar"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


def _float(val):
    if val is None or val == "" or val == "M":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _int(val):
    if val is None or val == "" or val == "M":
        return None
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


def _nested_val(props, key):
    """Extract value from NWS {'value': X, 'unitCode': ...} fields."""
    obj = props.get(key)
    if isinstance(obj, dict):
        return obj.get("value")
    return obj


def _kmh_to_kt(kmh):
    return round(kmh / 1.852, 1) if kmh is not None else None


class AsyncStationCollector(AsyncCollector):
    """Async station observation collector.

    Collects from IEM, NWS, Open-Meteo, and METAR sources.
    US cities use IEM/NWS stations, international cities use Open-Meteo.
    METAR covers all cities in a single batch call.
    """

    @property
    def name(self) -> str:
        return "station"

    async def fetch(self, client: httpx.AsyncClient, city: str, **kwargs) -> Any:
        """Fetch observations for a single city from all available sources.

        Returns dict with keys: 'hourly_obs' (list of tuples), 'source' (str).
        """
        city_cfg = self.get_cities()[city]
        has_stations = bool(city_cfg.get("stations"))
        results = []

        if has_stations:
            # US city — fetch from IEM + NWS
            for icao, info in city_cfg.get("stations", {}).items():
                # IEM hourly
                try:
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
            # International city — fetch from Open-Meteo hourly
            try:
                om_rows = await self._fetch_open_meteo_hourly(client, city, city_cfg)
                results.extend(om_rows)
            except Exception as e:
                log.warning("%s Open-Meteo hourly: %s", city, e)

        return results

    async def _fetch_iem_hourly(self, client, station_icao, iem_id):
        """Fetch last 2 hours of obs from IEM ASOS."""
        now = datetime.now(timezone.utc)
        start = now - timedelta(hours=2)
        params = {
            "station": iem_id,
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
                    "temp_f": _float(rec.get("tmpf")),
                    "temp_c": None,
                    "dewpoint_f": _float(rec.get("dwpf")),
                    "wind_dir": _int(rec.get("drct")),
                    "wind_speed_kt": _float(rec.get("sknt")),
                    "wind_gust_kt": _float(rec.get("gust")),
                    "pressure_mb": _float(rec.get("mslp")),
                    "visibility_mi": _float(rec.get("vsby")),
                    "sky_condition": rec.get("skyc1"),
                    "precip_1hr_in": _float(rec.get("p01i")),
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

        temp_c = _nested_val(props, "temperature")
        temp_f = app_cfg._c_to_f(temp_c) if temp_c is not None else None
        dewp_c = _nested_val(props, "dewpoint")
        dewp_f = app_cfg._c_to_f(dewp_c) if dewp_c is not None else None
        wind_dir = _nested_val(props, "windDirection")
        wind_kmh = _nested_val(props, "windSpeed")
        gust_kmh = _nested_val(props, "windGust")
        press_pa = _nested_val(props, "barometricPressure")
        vis_m = _nested_val(props, "visibility")

        cloud_layers = props.get("cloudLayers") or []
        sky = cloud_layers[0].get("amount") if cloud_layers else None
        precip_mm = _nested_val(props, "precipitationLastHour")

        return [
            {
                "station": station_icao,
                "obs_time": obs_time,
                "temp_f": temp_f,
                "temp_c": temp_c,
                "dewpoint_f": dewp_f,
                "wind_dir": _int(wind_dir),
                "wind_speed_kt": _kmh_to_kt(wind_kmh) if wind_kmh else None,
                "wind_gust_kt": _kmh_to_kt(gust_kmh) if gust_kmh else None,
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
                    "obs_time": obs_time,
                    "temp_f": app_cfg._c_to_f(raw_temp) if is_celsius else raw_temp,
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
        for rec in records:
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
    ) -> None:
        """Update Redis obs cache with latest max temp for this city."""
        city_cfg = self.get_cities()[city]
        is_celsius = city_cfg.get("temperature_unit") == "celsius"

        max_temp = None
        latest_time = None
        for rec in records:
            temp_f = rec.fields["temp_f"]
            temp_c = rec.meta.get("temp_c")
            native = temp_c if (is_celsius and temp_c is not None) else temp_f
            if native is not None:
                if max_temp is None or native > max_temp:
                    max_temp = native
                    latest_time = rec.fields["obs_time"]

        if max_temp is not None:
            key = v2cfg.KEY_OBS.format(city=city)
            # Merge with existing max (don't overwrite if existing is higher)
            existing = await redis.hget(key, "max_so_far")
            if existing is not None:
                try:
                    existing_max = float(existing)
                    if existing_max > max_temp:
                        max_temp = existing_max
                except (ValueError, TypeError):
                    pass

            await redis.hset(
                key,
                mapping={
                    "max_so_far": str(max_temp),
                    "latest_temp": str(max_temp),
                    "latest_time": latest_time or "",
                },
            )
            await redis.expire(key, v2cfg.TTL_OBS)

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
