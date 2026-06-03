from __future__ import annotations

import gzip
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from v2 import config as v2cfg
from v2.collectors.metar_fast import (
    AVIATIONWEATHER_CACHE_URL,
    AsyncMetarFastCollector,
    MetarBatchPayload,
    _observation_age_summary,
    parse_metar_api_rows,
    parse_metar_cache_bytes,
)


class FakeRedis:
    def __init__(self):
        self.data: dict[str, dict[str, str]] = {}

    async def hgetall(self, key: str):
        return dict(self.data.get(key, {}))

    async def hdel(self, key: str, *fields: str):
        bucket = self.data.setdefault(key, {})
        for field in fields:
            bucket.pop(field, None)

    async def hset(self, key: str, mapping: dict[str, str]):
        self.data.setdefault(key, {}).update(mapping)

    async def expire(self, key: str, ttl: int):
        return True


def _pin_station_collector_now(monkeypatch, fixed_now: datetime) -> None:
    import v2.collectors.station as station_mod

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    monkeypatch.setattr(station_mod, "datetime", FixedDateTime)


def _pin_metar_fast_now(monkeypatch, fixed_now: datetime) -> None:
    import v2.collectors.metar_fast as metar_mod

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromtimestamp(cls, value, tz=None):
            return datetime.fromtimestamp(value, tz=tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    monkeypatch.setattr(metar_mod, "datetime", FixedDateTime)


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
    assert row["dewpoint_f"] == pytest.approx(50.0)
    assert row["wind_dir"] is None
    assert row["obs_time"] == "2026-03-30 00:00:00"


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
    assert rows["KLGA"][0]["obs_time"] == "2026-05-28 13:51:00"


def test_metar_age_summary_counts_invalid_and_future_rows(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
    now = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)

    fresh_count, stale_count, max_age_min, invalid_count, future_count = _observation_age_summary(
        {
            "KLGA": [
                {"obs_time": "2026-06-03 11:50:00"},
                {"obs_time": "2026-06-03 11:30:00"},
                {"obs_time": "bad"},
                {"obs_time": "2026-06-03 12:05:00"},
            ]
        },
        now,
    )

    assert fresh_count == 1
    assert stale_count == 3
    assert max_age_min == pytest.approx(30.0)
    assert invalid_count == 1
    assert future_count == 1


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
    collector.station_collector.store_redis = AsyncMock(return_value=True)

    api_resp = MagicMock(spec=httpx.Response)
    api_resp.status_code = 429
    api_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "rate limited",
        request=httpx.Request("GET", "https://example.test"),
        response=api_resp,
    )

    cache_payload = "station_id,observation_time,temp_c\nKLGA,2026-05-28T13:51:00Z,21.0\n"
    cache_resp = MagicMock(spec=httpx.Response)
    cache_resp.status_code = 200
    cache_resp.content = gzip.compress(cache_payload.encode("utf-8"))
    cache_resp.raise_for_status = MagicMock()

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get = AsyncMock(side_effect=[api_resp, cache_resp])
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    monkeypatch.setattr(
        "v2.collectors.metar_fast.httpx.AsyncClient", MagicMock(return_value=client)
    )
    sleep = AsyncMock()
    monkeypatch.setattr("v2.collectors.metar_fast.asyncio.sleep", sleep)

    conn = MagicMock()
    monkeypatch.setattr("v2.collectors.metar_fast.get_db", MagicMock(return_value=conn))
    log_collection = MagicMock()
    monkeypatch.setattr("v2.collectors.metar_fast.log_collection", log_collection)

    redis = FakeRedis()
    bus = AsyncMock()
    result = await collector.run_cycle(redis, bus)

    assert result.cities_succeeded == 1
    assert result.rows_inserted == 1
    assert collector.station_collector.store_sqlite.call_count == 1
    conn.commit.assert_called_once()
    assert collector.station_collector.store_redis.await_count == 1
    assert bus.publish.await_count == 1
    stream, event = bus.publish.await_args.args
    assert stream == collector.station_collector.stream_key("NYC")
    assert event["type"] == "station_sync"
    assert event["city"] == "NYC"
    assert event["rows"] == "1"
    assert client.get.call_args_list[-1].args[0] == AVIATIONWEATHER_CACHE_URL
    sleep.assert_awaited_once()
    conn.close.assert_called_once()
    log_collection.assert_called_once()
    status = redis.data["pm:d0_source_collector_status:metar_fast"]
    assert status["payload_source"] == "cache"
    assert status["payload_status"] == "cache_fallback"


@pytest.mark.asyncio
async def test_metar_fast_collector_publishes_only_when_effective_obs_changes(monkeypatch):
    fixed_now = datetime(2026, 5, 28, 12, 10, tzinfo=timezone.utc)
    _pin_station_collector_now(monkeypatch, fixed_now)
    city_cfg = {
        "NYC": {
            "primary_station": "KLGA",
            "temperature_unit": "fahrenheit",
            "tz": "UTC",
        }
    }
    rows_by_station = parse_metar_api_rows(
        [
            {
                "icaoId": "KLGA",
                "obsTime": fixed_now.timestamp(),
                "temp": 20.0,
            }
        ],
        {"KLGA"},
    )

    collector = AsyncMetarFastCollector()
    collector.get_cities = lambda: city_cfg
    collector.station_collector.get_cities = lambda: city_cfg
    collector.station_collector.store_sqlite = MagicMock(side_effect=[1, 0])
    collector._fetch_payload = AsyncMock(
        return_value=MetarBatchPayload(rows_by_station, "api", "ok")
    )
    monkeypatch.setattr("v2.collectors.metar_fast.get_db", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr("v2.collectors.metar_fast.log_collection", MagicMock())

    redis = FakeRedis()
    bus = AsyncMock()

    first = await collector.run_cycle(redis, bus)
    assert first.cities_succeeded == 1
    assert bus.publish.await_count == 1
    obs_key = v2cfg.KEY_OBS.format(city="NYC")
    assert redis.data[obs_key]["observed_max_source"] == "metar"
    assert redis.data[obs_key]["max_so_far"] == "68.0"

    bus.publish.reset_mock()
    second = await collector.run_cycle(redis, bus)

    assert second.cities_succeeded == 1
    assert second.rows_inserted == 0
    bus.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_metar_fast_collector_writes_ok_source_status_with_freshness_counts(
    monkeypatch,
):
    fixed_now = datetime(2026, 6, 3, 12, 10, tzinfo=timezone.utc)
    _pin_station_collector_now(monkeypatch, fixed_now)
    _pin_metar_fast_now(monkeypatch, fixed_now)
    city_cfg = {
        "NYC": {
            "primary_station": "KLGA",
            "temperature_unit": "fahrenheit",
            "tz": "UTC",
        }
    }
    rows_by_station = parse_metar_api_rows(
        [
            {
                "icaoId": "KLGA",
                "obsTime": (fixed_now - timedelta(minutes=10)).timestamp(),
                "temp": 20.0,
            },
            {
                "icaoId": "KLGA",
                "obsTime": (fixed_now - timedelta(minutes=20)).timestamp(),
                "temp": 21.0,
            },
        ],
        {"KLGA"},
    )

    collector = AsyncMetarFastCollector()
    collector.get_cities = lambda: city_cfg
    collector.station_collector.get_cities = lambda: city_cfg
    collector.station_collector.store_sqlite = MagicMock(return_value=2)
    collector.station_collector.store_redis = AsyncMock(return_value=True)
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
    assert status["source"] == "metar"
    assert status["status"] == "ok"
    assert status["fresh_count"] == "1"
    assert status["stale_count"] == "1"
    assert status["invalid_count"] == "0"
    assert status["future_count"] == "0"
    assert float(status["max_age_min"]) == pytest.approx(20.0)
    assert status["last_success_ts_utc"] == "2026-06-03T12:10:00+00:00"
    assert status["last_success_at"] == ""
    assert status["last_error"] == ""
    assert status["payload_source"] == "api"
    assert status["payload_status"] == "ok"
    assert status["cities_attempted"] == "1"
    assert status["cities_succeeded"] == "1"
    assert status["rows_inserted"] == "2"


@pytest.mark.asyncio
async def test_metar_fast_collector_writes_empty_source_status(monkeypatch):
    fixed_now = datetime(2026, 6, 3, 12, 10, tzinfo=timezone.utc)
    _pin_metar_fast_now(monkeypatch, fixed_now)
    city_cfg = {
        "NYC": {
            "primary_station": "KLGA",
            "temperature_unit": "fahrenheit",
            "tz": "UTC",
        }
    }

    collector = AsyncMetarFastCollector()
    collector.get_cities = lambda: city_cfg
    collector.station_collector.store_sqlite = MagicMock()
    collector._fetch_payload = AsyncMock(return_value=MetarBatchPayload({}, "api", "ok"))
    monkeypatch.setattr("v2.collectors.metar_fast.get_db", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr("v2.collectors.metar_fast.log_collection", MagicMock())

    redis = FakeRedis()
    bus = AsyncMock()

    result = await collector.run_cycle(redis, bus)

    assert result.cities_succeeded == 0
    collector.station_collector.store_sqlite.assert_not_called()
    status = redis.data["pm:d0_source_collector_status:metar_fast"]
    assert status["source"] == "metar"
    assert status["status"] == "empty"
    assert status["fresh_count"] == "0"
    assert status["stale_count"] == "0"
    assert status["invalid_count"] == "0"
    assert status["future_count"] == "0"
    assert status["max_age_min"] == ""
    assert status["last_success_ts_utc"] == ""
    assert status["last_success_at"] == ""
    assert status["last_error"] == ""


@pytest.mark.asyncio
async def test_metar_fast_collector_writes_error_source_status_on_fetch_failure(
    monkeypatch,
):
    fixed_now = datetime(2026, 6, 3, 12, 10, tzinfo=timezone.utc)
    _pin_metar_fast_now(monkeypatch, fixed_now)
    city_cfg = {
        "NYC": {
            "primary_station": "KLGA",
            "temperature_unit": "fahrenheit",
            "tz": "UTC",
        }
    }

    collector = AsyncMetarFastCollector()
    collector.get_cities = lambda: city_cfg
    collector._fetch_payload = AsyncMock(side_effect=RuntimeError("cache failed"))

    redis = FakeRedis()
    bus = AsyncMock()

    with pytest.raises(RuntimeError, match="cache failed"):
        await collector.run_cycle(redis, bus)

    status = redis.data["pm:d0_source_collector_status:metar_fast"]
    assert status["source"] == "metar"
    assert status["status"] == "error"
    assert status["fresh_count"] == "0"
    assert status["stale_count"] == "0"
    assert status["invalid_count"] == "0"
    assert status["future_count"] == "0"
    assert status["max_age_min"] == ""
    assert status["last_success_ts_utc"] == ""
    assert status["last_success_at"] == ""
    assert "cache failed" in status["last_error"]
