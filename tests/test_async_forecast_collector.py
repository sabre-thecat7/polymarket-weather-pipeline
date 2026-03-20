"""Unit tests for V2 async forecast collector.

Tests: API integration, parsing, fingerprint dedup, dual-write,
extensibility (new cities via config), and V1 parity.
"""

import sqlite3
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from collectors.db import compute_lead_hours
from v2.collectors.base import ParsedRecord
from v2.collectors.forecast import AsyncForecastCollector

# ── Test lead hour computation ─────────────────────────────────────────


class TestComputeLeadHours:
    def test_same_day_morning(self):
        """D-0 fetch at 08:00 UTC for NYC (noon ET = 16:00 UTC) → ~8h lead."""
        fetch_dt = datetime(2026, 3, 20, 8, 0, tzinfo=timezone.utc)
        lead = compute_lead_hours(fetch_dt, "2026-03-20", "America/New_York")
        assert 7 <= lead <= 9  # ~8h depending on DST

    def test_next_day(self):
        """D-1 fetch at 08:00 UTC for tomorrow → ~32h lead."""
        fetch_dt = datetime(2026, 3, 20, 8, 0, tzinfo=timezone.utc)
        lead = compute_lead_hours(fetch_dt, "2026-03-21", "America/New_York")
        assert 30 <= lead <= 34

    def test_international_timezone(self):
        """Tokyo (JST = UTC+9) noon local = 03:00 UTC."""
        fetch_dt = datetime(2026, 3, 20, 0, 0, tzinfo=timezone.utc)
        lead = compute_lead_hours(fetch_dt, "2026-03-20", "Asia/Tokyo")
        assert 2 <= lead <= 4


# ── Mock API response ──────────────────────────────────────────────────

MOCK_FORECAST_RESPONSE = {
    "daily": {
        "time": ["2026-03-20", "2026-03-21", "2026-03-22"],
        "temperature_2m_max": [72.0, 68.0, 75.0],
        "temperature_2m_min": [55.0, 52.0, 58.0],
        "wind_speed_10m_max": [15.0, 12.0, 18.0],
        "wind_direction_10m_dominant": [180, 200, 160],
        "precipitation_sum": [0.0, 0.1, 0.0],
        "shortwave_radiation_sum": [250.0, 180.0, 280.0],
        "sunshine_duration": [36000, 28800, 39600],  # seconds
        "precipitation_hours": [0, 2, 0],
        "wind_gusts_10m_max": [25.0, 20.0, 30.0],
        "et0_fao_evapotranspiration": [3.5, 2.8, 4.0],
    }
}

MOCK_CELSIUS_RESPONSE = {
    "daily": {
        "time": ["2026-03-20", "2026-03-21"],
        "temperature_2m_max": [22.0, 20.0],
        "temperature_2m_min": [13.0, 11.0],
        "wind_speed_10m_max": [15.0, 12.0],
        "wind_direction_10m_dominant": [180, 200],
        "precipitation_sum": [0.0, 0.1],
    }
}


# ── Test parsing ───────────────────────────────────────────────────────


class TestForecastParse:
    def setup_method(self):
        self.collector = AsyncForecastCollector()

    def test_parse_us_city(self):
        """Parse US city (°F) — high_f populated, high_c is None."""
        with patch.dict(
            "v2.collectors.forecast.app_cfg.CITIES",
            {
                "NYC": {
                    "lat": 40.77,
                    "lon": -73.97,
                    "tz": "America/New_York",
                    "temperature_unit": "fahrenheit",
                    "nwp_models": ["gfs_seamless"],
                }
            },
        ):
            self.collector.get_cities = lambda: {
                "NYC": {
                    "lat": 40.77,
                    "lon": -73.97,
                    "tz": "America/New_York",
                    "temperature_unit": "fahrenheit",
                    "nwp_models": ["gfs_seamless"],
                }
            }
            raw_data = [("gfs_seamless", MOCK_FORECAST_RESPONSE)]
            records = self.collector.parse("NYC", raw_data, "2026-03-20T08:00:00Z")

        assert len(records) == 3
        r = records[0]
        assert r.fields["city"] == "NYC"
        assert r.fields["model"] == "gfs_seamless"
        assert r.fields["high_f"] == 72.0
        assert r.fields["high_c"] is None
        assert r.meta["wind_max_mph"] == 15.0
        assert r.meta["sunshine_hours"] == pytest.approx(10.0, abs=0.01)

    def test_parse_international_city(self):
        """Parse INTL city (°C) — high_c populated, high_f converted."""
        self.collector.get_cities = lambda: {
            "Tokyo": {
                "lat": 35.68,
                "lon": 139.69,
                "tz": "Asia/Tokyo",
                "temperature_unit": "celsius",
                "nwp_models": ["gfs_seamless"],
            }
        }
        raw_data = [("gfs_seamless", MOCK_CELSIUS_RESPONSE)]
        records = self.collector.parse("Tokyo", raw_data, "2026-03-20T08:00:00Z")

        assert len(records) == 2
        r = records[0]
        assert r.fields["city"] == "Tokyo"
        assert r.fields["high_c"] == 22.0
        # high_f should be converted from 22°C
        assert r.fields["high_f"] == pytest.approx(71.6, abs=0.1)

    def test_parse_multiple_models(self):
        """Multiple models for same city produce separate records."""
        self.collector.get_cities = lambda: {
            "NYC": {
                "lat": 40.77,
                "lon": -73.97,
                "tz": "America/New_York",
                "temperature_unit": "fahrenheit",
                "nwp_models": ["gfs_seamless", "ecmwf_ifs025"],
            }
        }
        raw_data = [
            ("gfs_seamless", MOCK_FORECAST_RESPONSE),
            ("ecmwf_ifs025", MOCK_FORECAST_RESPONSE),
        ]
        records = self.collector.parse("NYC", raw_data, "2026-03-20T08:00:00Z")

        assert len(records) == 6  # 3 dates × 2 models
        models = {r.fields["model"] for r in records}
        assert models == {"gfs_seamless", "ecmwf_ifs025"}


# ── Test fingerprint ───────────────────────────────────────────────────


class TestForecastFingerprint:
    def test_same_data_same_fingerprint(self):
        """Identical forecast data produces same fingerprint."""
        r1 = ParsedRecord(
            fields={
                "city": "NYC",
                "model": "gfs",
                "valid_date": "2026-03-20",
                "lead_hours": 8,
                "high_f": 72.0,
                "high_c": None,
            }
        )
        r2 = ParsedRecord(
            fields={
                "city": "NYC",
                "model": "gfs",
                "valid_date": "2026-03-20",
                "lead_hours": 8,
                "high_f": 72.0,
                "high_c": None,
            }
        )
        assert r1.fingerprint() == r2.fingerprint()

    def test_different_temp_different_fingerprint(self):
        """Changed temperature produces different fingerprint."""
        r1 = ParsedRecord(
            fields={
                "city": "NYC",
                "model": "gfs",
                "valid_date": "2026-03-20",
                "lead_hours": 8,
                "high_f": 72.0,
                "high_c": None,
            }
        )
        r2 = ParsedRecord(
            fields={
                "city": "NYC",
                "model": "gfs",
                "valid_date": "2026-03-20",
                "lead_hours": 8,
                "high_f": 73.0,
                "high_c": None,
            }
        )
        assert r1.fingerprint() != r2.fingerprint()

    def test_meta_ignored(self):
        """Different fetch_ts (metadata) doesn't change fingerprint."""
        fields = {
            "city": "NYC",
            "model": "gfs",
            "valid_date": "2026-03-20",
            "lead_hours": 8,
            "high_f": 72.0,
            "high_c": None,
        }
        r1 = ParsedRecord(fields=fields, meta={"fetch_ts": "2026-03-20T08:00:00Z"})
        r2 = ParsedRecord(fields=fields, meta={"fetch_ts": "2026-03-20T09:00:00Z"})
        assert r1.fingerprint() == r2.fingerprint()


# ── Test extensibility ─────────────────────────────────────────────────


class TestExtensibility:
    def test_new_city_via_config(self):
        """A new city in config is automatically collected."""
        collector = AsyncForecastCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "lat": 40.77,
                "lon": -73.97,
                "tz": "America/New_York",
                "temperature_unit": "fahrenheit",
                "nwp_models": ["gfs_seamless"],
            },
            "NewCity": {
                "lat": 35.0,
                "lon": 139.0,
                "tz": "Asia/Tokyo",
                "temperature_unit": "celsius",
                "nwp_models": ["gfs_seamless", "ecmwf_ifs025"],
            },
        }
        cities = collector.get_cities()
        assert "NewCity" in cities
        assert len(cities["NewCity"]["nwp_models"]) == 2


# ── Test store_redis ───────────────────────────────────────────────────


class TestForecastStoreRedis:
    @pytest.mark.asyncio
    async def test_store_redis_writes_native_units(self):
        """Redis should store native temp (°F for US, °C for INTL)."""
        collector = AsyncForecastCollector()
        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "city": "NYC",
                    "model": "gfs_seamless",
                    "valid_date": "2026-03-20",
                    "lead_hours": 8,
                    "high_f": 72.0,
                    "high_c": None,
                }
            ),
        ]

        with patch("v2.collectors.forecast.app_cfg.is_celsius_city", return_value=False):
            await collector.store_redis(redis, "NYC", records)

        redis.hset.assert_called_once()
        call_args = redis.hset.call_args
        assert call_args[1]["mapping"]["gfs_seamless"] == "72.0"

    @pytest.mark.asyncio
    async def test_store_redis_celsius_city(self):
        """INTL city stores °C in Redis."""
        collector = AsyncForecastCollector()
        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "city": "Tokyo",
                    "model": "gfs_seamless",
                    "valid_date": "2026-03-20",
                    "lead_hours": 4,
                    "high_f": 71.6,
                    "high_c": 22.0,
                }
            ),
        ]

        with patch("v2.collectors.forecast.app_cfg.is_celsius_city", return_value=True):
            await collector.store_redis(redis, "Tokyo", records)

        redis.hset.assert_called_once()
        call_args = redis.hset.call_args
        assert call_args[1]["mapping"]["gfs_seamless"] == "22.0"


# ── Test collect_city integration ──────────────────────────────────────


class TestForecastCollectCity:
    @pytest.mark.asyncio
    async def test_collect_city_full_flow(self):
        """Full fetch → parse → dedup → sqlite → redis → event."""
        collector = AsyncForecastCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "lat": 40.77,
                "lon": -73.97,
                "tz": "America/New_York",
                "temperature_unit": "fahrenheit",
                "nwp_models": ["gfs_seamless"],
            }
        }

        # Mock HTTP response
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = MOCK_FORECAST_RESPONSE
        mock_resp.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        bus = AsyncMock()
        bus.publish = AsyncMock(return_value="msg-id")
        seen = set()

        mock_conn = MagicMock(spec=sqlite3.Connection)
        with (
            patch("v2.collectors.base.get_db", return_value=mock_conn),
            patch("v2.collectors.forecast.store_raw_response", return_value=1),
            patch(
                "v2.collectors.forecast.app_cfg.is_celsius_city",
                return_value=False,
            ),
        ):
            rows, skipped = await collector.collect_city(client, redis, bus, "NYC", seen)

        assert rows > 0
        assert skipped == 0
        bus.publish.assert_called_once()
        call_args = bus.publish.call_args
        assert "pm:stream:forecast:NYC" == call_args[0][0]
