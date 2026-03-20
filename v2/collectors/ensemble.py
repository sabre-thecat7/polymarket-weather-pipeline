"""Async ensemble spread collector for V2 (#26).

Fetches ensemble forecast spreads from Open-Meteo for all configured cities.
Models: GEFS (31 members), ECMWF ENS (51 members), ICON (40 members).
Dual-writes to SQLite (ensemble_forecasts) + Redis (pm:ensemble:{city}:{date}).
"""

import json
import logging
import math
import sqlite3
from typing import Any

import httpx
import redis.asyncio as aioredis

import config as app_cfg
from collectors.db import store_raw_response
from utils import c_to_f, is_celsius_city
from v2 import config as v2cfg
from v2.collectors.base import AsyncCollector, ParsedRecord

log = logging.getLogger(__name__)

ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"


class AsyncEnsembleCollector(AsyncCollector):
    """Async ensemble spread collector.

    Fetches ensemble members per model per city, computes spread/std,
    and dual-writes to SQLite + Redis.
    """

    @property
    def name(self) -> str:
        return "ensemble"

    async def fetch(self, client: httpx.AsyncClient, city: str, **kwargs) -> Any:
        """Fetch ensemble data for all models for a single city."""
        city_cfg = self.get_cities()[city]
        models = app_cfg.ENSEMBLE_MODELS
        results = []

        for model in models:
            native_unit = city_cfg.get("temperature_unit", "fahrenheit")
            params = {
                "latitude": city_cfg["lat"],
                "longitude": city_cfg["lon"],
                "daily": "temperature_2m_max",
                "temperature_unit": native_unit,
                "timezone": city_cfg["tz"],
                "forecast_days": 3,
                "models": model,
            }

            try:
                resp = await self.fetch_with_retry(client, ENSEMBLE_URL, params=params, timeout=30)
                data = resp.json()
                results.append((model, data))
            except Exception as e:
                log.warning("%s/%s: %s", city, model, e)
                continue

        return results

    def parse(self, city: str, raw_data: Any, fetch_ts: str) -> list[ParsedRecord]:
        """Parse ensemble member data into spread/std records."""
        city_cfg = self.get_cities()[city]
        native_unit = city_cfg.get("temperature_unit", "fahrenheit")
        is_celsius = native_unit == "celsius"
        records = []

        for model, data in raw_data:
            daily = data.get("daily", {})
            dates = daily.get("time", [])

            # Collect all member columns
            member_values_by_day = {i: [] for i in range(len(dates))}
            for key, values in daily.items():
                if key.startswith("temperature_2m_max_member"):
                    for i, val in enumerate(values):
                        if val is not None:
                            member_values_by_day[i].append(val)

            for i, valid_date in enumerate(dates):
                members = member_values_by_day[i]
                if not members:
                    continue

                mean_val = sum(members) / len(members)
                variance = sum((x - mean_val) ** 2 for x in members) / len(members)
                std_val = math.sqrt(variance)
                min_val = min(members)
                max_val = max(members)
                spread_val = max_val - min_val

                if is_celsius:
                    fields = {
                        "city": city,
                        "model": model,
                        "valid_date": valid_date,
                        "high_spread_c": round(spread_val, 2),
                        "high_mean_c": round(mean_val, 2),
                    }
                    meta = {
                        "fetch_ts": fetch_ts,
                        "member_count": len(members),
                        "high_min_c": round(min_val, 2),
                        "high_max_c": round(max_val, 2),
                        "high_std_c": round(std_val, 2),
                        "high_mean_f": round(c_to_f(mean_val), 2),
                        "high_min_f": round(c_to_f(min_val), 2),
                        "high_max_f": round(c_to_f(max_val), 2),
                        "high_spread_f": round(spread_val * 9 / 5, 2),
                        "high_std_f": round(std_val * 9 / 5, 2),
                        "raw_json": json.dumps(data),
                    }
                else:
                    fields = {
                        "city": city,
                        "model": model,
                        "valid_date": valid_date,
                        "high_spread_f": round(spread_val, 2),
                        "high_mean_f": round(mean_val, 2),
                    }
                    meta = {
                        "fetch_ts": fetch_ts,
                        "member_count": len(members),
                        "high_min_f": round(min_val, 2),
                        "high_max_f": round(max_val, 2),
                        "high_std_f": round(std_val, 2),
                        "high_mean_c": None,
                        "high_min_c": None,
                        "high_max_c": None,
                        "high_spread_c": None,
                        "high_std_c": None,
                        "raw_json": json.dumps(data),
                    }

                records.append(ParsedRecord(fields=fields, meta=meta))

        return records

    def store_sqlite(self, conn: sqlite3.Connection, records: list[ParsedRecord]) -> int:
        """Write ensemble records to ensemble_forecasts table."""
        rows_inserted = 0
        for rec in records:
            f = rec.fields
            m = rec.meta

            raw_id = store_raw_response(
                conn,
                m["fetch_ts"],
                "open_meteo_ensemble",
                f"{f['model']}_{f['city']}",
                m["raw_json"],
            )

            conn.execute(
                "INSERT OR IGNORE INTO ensemble_forecasts "
                "(fetch_ts, model, valid_date, member_count, high_mean_f, "
                "high_min_f, high_max_f, high_spread_f, high_std_f, "
                "raw_response_id, city, high_mean_c, high_min_c, "
                "high_max_c, high_spread_c, high_std_c) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    m["fetch_ts"],
                    f["model"],
                    f["valid_date"],
                    m["member_count"],
                    m.get("high_mean_f") or f.get("high_mean_f"),
                    m.get("high_min_f"),
                    m.get("high_max_f"),
                    m.get("high_spread_f") or f.get("high_spread_f"),
                    m.get("high_std_f"),
                    raw_id,
                    f["city"],
                    m.get("high_mean_c") or f.get("high_mean_c"),
                    m.get("high_min_c"),
                    m.get("high_max_c"),
                    m.get("high_spread_c") or f.get("high_spread_c"),
                    m.get("high_std_c"),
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
        """Update Redis ensemble cache with latest spread per city/date."""
        for rec in records:
            valid_date = rec.fields["valid_date"]
            f = rec.fields
            m = rec.meta

            # Use native units for Redis
            if is_celsius_city(city):
                spread = f.get("high_spread_c")
                mean = f.get("high_mean_c")
            else:
                spread = f.get("high_spread_f")
                mean = f.get("high_mean_f")

            if spread is not None:
                key = v2cfg.KEY_ENSEMBLE.format(city=city, date=valid_date)
                await redis.hset(
                    key,
                    mapping={
                        "spread": str(spread),
                        "mean": str(mean or 0),
                        "ts": m["fetch_ts"],
                    },
                )
                await redis.expire(key, v2cfg.TTL_ENSEMBLE)

    def stream_key(self, city: str) -> str:
        return v2cfg.STREAM_ENSEMBLE.format(city=city)
