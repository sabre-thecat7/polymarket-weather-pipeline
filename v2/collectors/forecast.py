"""Async NWP forecast collector for V2 (#26).

Fetches point forecasts from Open-Meteo for all configured cities and models.
Dual-writes to SQLite (nwp_forecasts) + Redis (pm:forecasts:{city}:{date}).
Cities and models are driven by config — adding a new city requires only a
config entry, no code changes.
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import redis.asyncio as aioredis

import config as app_cfg
from collectors.db import store_raw_response
from v2 import config as v2cfg
from v2.collectors.base import AsyncCollector, ParsedRecord

log = logging.getLogger(__name__)

FORECAST_URL = f"{app_cfg.OPEN_METEO_BASE}/forecast"

_FULL_DAILY = (
    "temperature_2m_max,temperature_2m_min,wind_speed_10m_max,"
    "wind_direction_10m_dominant,precipitation_sum,"
    "shortwave_radiation_sum,sunshine_duration,precipitation_hours,"
    "wind_gusts_10m_max,et0_fao_evapotranspiration"
)
_TEMP_ONLY_DAILY = "temperature_2m_max,temperature_2m_min"

_TEMP_ONLY_MODELS = {
    "ukmo_uk_deterministic_2km",
    "icon_d2",
    "arome_seamless",
    "arome_france",
    "knmi_harmonie_arome_europe",
}


def _compute_lead_hours(fetch_dt: datetime, valid_date_str: str, tz_name: str) -> int:
    """Compute lead hours from fetch time to noon local of the valid date."""
    tz = ZoneInfo(tz_name)
    valid_noon = datetime.strptime(valid_date_str, "%Y-%m-%d").replace(hour=12, tzinfo=tz)
    delta_hours = (valid_noon - fetch_dt.astimezone(tz)).total_seconds() / 3600
    return max(0, round(delta_hours))


class AsyncForecastCollector(AsyncCollector):
    """Async NWP forecast collector.

    Fetches each city's configured models from Open-Meteo, parses daily
    high/low + atmospheric features, and dual-writes to SQLite + Redis.
    """

    @property
    def name(self) -> str:
        return "forecast"

    async def fetch(self, client: httpx.AsyncClient, city: str, **kwargs) -> Any:
        """Fetch all NWP models for a single city.

        Returns list of (model_name, api_response_dict, parsed_rows).
        """
        city_cfg = self.get_cities()[city]
        models = city_cfg.get("nwp_models", app_cfg.NWP_MODELS)

        results = []
        for model in models:
            daily_params = _TEMP_ONLY_DAILY if model in _TEMP_ONLY_MODELS else _FULL_DAILY
            native_unit = city_cfg.get("temperature_unit", "fahrenheit")
            params = {
                "latitude": city_cfg["lat"],
                "longitude": city_cfg["lon"],
                "daily": daily_params,
                "temperature_unit": native_unit,
                "wind_speed_unit": "mph",
                "timezone": city_cfg["tz"],
                "forecast_days": 3,
                "models": model,
            }

            try:
                resp = await self.fetch_with_retry(client, FORECAST_URL, params=params, timeout=30)
                data = resp.json()
                results.append((model, data))
            except Exception as e:
                log.warning("%s/%s: %s", city, model, e)
                # Continue with other models — partial failure is OK
                continue

        return results

    def parse(self, city: str, raw_data: Any, fetch_ts: str) -> list[ParsedRecord]:
        """Parse Open-Meteo responses into ParsedRecords."""
        city_cfg = self.get_cities()[city]
        fetch_dt = datetime.strptime(fetch_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        native_unit = city_cfg.get("temperature_unit", "fahrenheit")
        is_celsius = native_unit == "celsius"
        records = []

        for model, data in raw_data:
            daily = data.get("daily", {})
            dates = daily.get("time", [])
            highs = daily.get("temperature_2m_max", [])
            lows = daily.get("temperature_2m_min", [])
            winds = daily.get("wind_speed_10m_max", [])
            wind_dirs = daily.get("wind_direction_10m_dominant", [])
            precips = daily.get("precipitation_sum", [])
            shortwave = daily.get("shortwave_radiation_sum", [])
            sunshine = daily.get("sunshine_duration", [])
            precip_hrs = daily.get("precipitation_hours", [])
            gusts = daily.get("wind_gusts_10m_max", [])
            et0 = daily.get("et0_fao_evapotranspiration", [])

            def _get(lst, idx):
                return lst[idx] if idx < len(lst) else None

            for i, valid_date in enumerate(dates):
                raw_high = _get(highs, i)
                raw_low = _get(lows, i)
                lead = _compute_lead_hours(fetch_dt, valid_date, city_cfg["tz"])

                high_f = (
                    app_cfg._c_to_f(raw_high) if is_celsius and raw_high is not None else raw_high
                )
                low_f = app_cfg._c_to_f(raw_low) if is_celsius and raw_low is not None else raw_low
                high_c = raw_high if is_celsius else None
                low_c = raw_low if is_celsius else None

                sunshine_hrs = None
                raw_sun = _get(sunshine, i)
                if raw_sun is not None:
                    sunshine_hrs = raw_sun / 3600.0

                fields = {
                    "city": city,
                    "model": model,
                    "valid_date": valid_date,
                    "lead_hours": lead,
                    "high_f": high_f,
                    "high_c": high_c,
                }

                meta = {
                    "fetch_ts": fetch_ts,
                    "low_f": low_f,
                    "low_c": low_c,
                    "wind_max_mph": _get(winds, i),
                    "wind_dir_dominant": _get(wind_dirs, i),
                    "precip_sum_in": _get(precips, i),
                    "shortwave_radiation_sum": _get(shortwave, i),
                    "sunshine_hours": sunshine_hrs,
                    "precip_hours": _get(precip_hrs, i),
                    "wind_gust_mph": _get(gusts, i),
                    "et0_mm": _get(et0, i),
                    "raw_json": json.dumps(data),
                }

                records.append(ParsedRecord(fields=fields, meta=meta))

        return records

    def store_sqlite(self, conn: sqlite3.Connection, records: list[ParsedRecord]) -> int:
        """Write forecast records to nwp_forecasts table."""
        rows_inserted = 0
        for rec in records:
            f = rec.fields
            m = rec.meta

            # Store raw response for audit trail
            raw_id = store_raw_response(
                conn,
                m["fetch_ts"],
                "open_meteo_forecast",
                f"{f['model']}_{f['city']}",
                m["raw_json"],
            )

            conn.execute(
                "INSERT OR IGNORE INTO nwp_forecasts "
                "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
                "wind_max_mph, wind_dir_dominant, precip_sum_in, "
                "raw_response_id, city, high_c, low_c, "
                "shortwave_radiation_sum, sunshine_hours, precip_hours, "
                "wind_gust_mph, et0_mm) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    m["fetch_ts"],
                    f["model"],
                    f["valid_date"],
                    f["lead_hours"],
                    f["high_f"],
                    m["low_f"],
                    m["wind_max_mph"],
                    m["wind_dir_dominant"],
                    m["precip_sum_in"],
                    raw_id,
                    f["city"],
                    f["high_c"],
                    m["low_c"],
                    m["shortwave_radiation_sum"],
                    m["sunshine_hours"],
                    m["precip_hours"],
                    m["wind_gust_mph"],
                    m["et0_mm"],
                ),
            )
            rows_inserted += 1

        return rows_inserted

    async def store_redis(
        self,
        redis: aioredis.Redis,
        city: str,
        records: list[ParsedRecord],
    ) -> None:
        """Update Redis forecast cache with latest values per city/date/model."""
        by_date: dict[str, dict[str, str]] = {}
        for rec in records:
            valid_date = rec.fields["valid_date"]
            model = rec.fields["model"]
            # Use native temp for Redis (same as hydration logic)
            if app_cfg.is_celsius_city(city):
                temp = rec.fields["high_c"]
                if temp is None and rec.fields["high_f"] is not None:
                    temp = round((rec.fields["high_f"] - 32) * 5.0 / 9.0, 2)
            else:
                temp = rec.fields["high_f"]

            if temp is not None:
                if valid_date not in by_date:
                    by_date[valid_date] = {}
                by_date[valid_date][model] = str(temp)

        for valid_date, models in by_date.items():
            key = v2cfg.KEY_FORECASTS.format(city=city, date=valid_date)
            await redis.hset(key, mapping=models)
            await redis.expire(key, v2cfg.TTL_FORECASTS)

    def stream_key(self, city: str) -> str:
        return v2cfg.STREAM_FORECAST.format(city=city)
