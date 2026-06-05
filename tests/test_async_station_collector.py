"""Unit tests for V2 async station collector.

Tests: IEM/NWS/Open-Meteo parsing, fingerprint dedup, dual-write,
°F/°C handling, Redis max tracking, and rollup delegation.
"""

import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import httpx
import pytest

from v2 import config as v2cfg
from v2.collectors.base import CollectionResult, ParsedRecord
from v2.collectors.station import AsyncStationCollector, _iem_asos_freshness_counts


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


class FakeRedisHash:
    def __init__(self):
        self.data: dict[str, dict[str, str]] = {}
        self.hset_count = 0
        self.expire_count = 0

    async def hgetall(self, key: str):
        return dict(self.data.get(key, {}))

    async def hdel(self, key: str, *fields: str):
        bucket = self.data.setdefault(key, {})
        for field in fields:
            bucket.pop(field, None)

    async def hset(self, key: str, mapping: dict[str, str]):
        self.hset_count += 1
        self.data.setdefault(key, {}).update(mapping)

    async def expire(self, key: str, ttl: int):
        self.expire_count += 1
        return True


def _patch_station_super_run_cycle(
    monkeypatch,
    *,
    rows_inserted: int = 1,
    errors: list[str] | None = None,
):
    async def fake_super_run_cycle(self, redis, bus, **kwargs):
        return CollectionResult(
            collector="station",
            cities_attempted=1,
            cities_succeeded=1,
            rows_inserted=rows_inserted,
            errors=list(errors or []),
            duration_s=0.1,
        )

    monkeypatch.setattr(
        "v2.collectors.base.AsyncCollector.run_cycle",
        fake_super_run_cycle,
    )


# ── Mock API responses ─────────────────────────────────────────────────

MOCK_IEM_CSV = """station,valid,tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp
KLGA,2026-03-20 14:51,72.0,55.0,180,10,15,0.00,10.0,CLR,1015.2
KLGA,2026-03-20 13:51,70.0,54.0,190,8,,0.00,10.0,FEW,1015.5
"""

MOCK_NWS_RESPONSE = {
    "properties": {
        "timestamp": "2026-03-20T14:45:00+00:00",
        "temperature": {"value": 22.0, "unitCode": "wmoUnit:degC"},
        "dewpoint": {"value": 12.0, "unitCode": "wmoUnit:degC"},
        "windDirection": {"value": 180, "unitCode": "wmoUnit:degree_(angle)"},
        "windSpeed": {"value": 18.0, "unitCode": "wmoUnit:km_h-1"},
        "windGust": {"value": 30.0, "unitCode": "wmoUnit:km_h-1"},
        "barometricPressure": {"value": 101520, "unitCode": "wmoUnit:Pa"},
        "visibility": {"value": 16000, "unitCode": "wmoUnit:m"},
        "cloudLayers": [{"amount": "CLR"}],
        "precipitationLastHour": None,
    }
}

MOCK_OPEN_METEO_HOURLY = {
    "hourly": {
        "time": [
            "2026-03-20T10:00",
            "2026-03-20T11:00",
            "2026-03-20T12:00",
        ],
        "temperature_2m": [18.0, 20.0, 22.0],
    }
}

MOCK_OPEN_METEO_CURRENT = {
    "current": {
        "time": "2026-03-20T14:45",
        "temperature_2m": 22.0,
    }
}


# ── Test IEM parsing ───────────────────────────────────────────────────


class TestIEMFetch:
    @pytest.mark.asyncio
    async def test_fetch_iem_hourly(self):
        """Parse IEM CSV response into obs dicts."""
        collector = AsyncStationCollector()
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.text = MOCK_IEM_CSV
        mock_resp.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        rows = await collector._fetch_iem_hourly(client, "KLGA", "KLGA")

        assert len(rows) == 2
        assert rows[0]["station"] == "KLGA"
        assert rows[0]["temp_f"] == 72.0
        assert rows[0]["source"] == "iem"
        assert rows[0]["temp_c"] is None


# ── Test NWS parsing ───────────────────────────────────────────────────


class TestNWSFetch:
    @pytest.mark.asyncio
    async def test_fetch_nws_latest(self):
        """Parse NWS JSON response into obs dict."""
        collector = AsyncStationCollector()
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = MOCK_NWS_RESPONSE
        mock_resp.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        rows = await collector._fetch_nws_latest(client, "KLGA")

        assert len(rows) == 1
        obs = rows[0]
        assert obs["station"] == "KLGA"
        assert obs["temp_c"] == 22.0
        assert obs["temp_f"] == pytest.approx(71.6, abs=0.1)
        assert obs["source"] == "nws"
        assert obs["wind_speed_kt"] == pytest.approx(9.7, abs=0.1)


# ── Test Open-Meteo parsing ───────────────────────────────────────────


class TestOpenMeteoFetch:
    @pytest.mark.asyncio
    async def test_fetch_open_meteo_hourly(self):
        """Parse Open-Meteo hourly response for INTL city."""
        collector = AsyncStationCollector()
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = MOCK_OPEN_METEO_HOURLY
        mock_resp.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        city_cfg = {
            "lat": 35.68,
            "lon": 139.69,
            "tz": "Asia/Tokyo",
            "temperature_unit": "celsius",
            "primary_station": "RJTT",
        }
        rows = await collector._fetch_open_meteo_hourly(client, "Tokyo", city_cfg)

        assert len(rows) == 3
        assert rows[0]["temp_c"] == 18.0
        assert rows[0]["temp_f"] == pytest.approx(64.4, abs=0.1)
        assert rows[0]["obs_time"] == "2026-03-20T01:00:00Z"
        assert rows[0]["source"] == "open_meteo"
        assert rows[2]["temp_c"] == 22.0  # max

    @pytest.mark.asyncio
    async def test_fetch_open_meteo_current_normalizes_to_utc(self):
        """Open-Meteo current timestamps are converted from local city time to UTC."""
        collector = AsyncStationCollector()
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = MOCK_OPEN_METEO_CURRENT
        mock_resp.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        city_cfg = {
            "lat": 35.68,
            "lon": 139.69,
            "tz": "Asia/Tokyo",
            "temperature_unit": "celsius",
            "primary_station": "RJTT",
        }
        rows = await collector._fetch_open_meteo_current(client, "Tokyo", city_cfg)

        assert len(rows) == 1
        assert rows[0]["obs_time"] == "2026-03-20T05:45:00Z"
        assert rows[0]["temp_c"] == 22.0
        assert rows[0]["source"] == "current"


# ── Test parse ─────────────────────────────────────────────────────────


class TestStationParse:
    def test_parse_filters_null_temps(self):
        """Records with no temp_f and no temp_c are filtered out."""
        collector = AsyncStationCollector()
        raw = [
            {
                "station": "KLGA",
                "obs_time": "2026-03-20 14:00",
                "temp_f": 72.0,
                "temp_c": None,
                "source": "iem",
            },
            {
                "station": "KLGA",
                "obs_time": "2026-03-20 15:00",
                "temp_f": None,
                "temp_c": None,
                "source": "iem",
            },
        ]
        records = collector.parse("NYC", raw, "2026-03-20T14:00:00Z")
        assert len(records) == 1

    def test_parse_fingerprint_uses_station_time_source(self):
        """Fingerprint based on station+obs_time+source+temp_f."""
        collector = AsyncStationCollector()
        raw = [
            {
                "station": "KLGA",
                "obs_time": "2026-03-20 14:00",
                "temp_f": 72.0,
                "temp_c": None,
                "source": "iem",
            },
        ]
        records = collector.parse("NYC", raw, "2026-03-20T14:00:00Z")
        r = records[0]
        assert r.fields["station"] == "KLGA"
        assert r.fields["obs_time"] == "2026-03-20 14:00"
        assert r.fields["source"] == "iem"
        # Meta should not affect fingerprint
        fp1 = r.fingerprint()
        r2 = ParsedRecord(fields=dict(r.fields), meta={"fetch_ts": "different"})
        assert r2.fingerprint() == fp1


# ── Test store_redis ───────────────────────────────────────────────────


class TestStoreRedis:
    @pytest.mark.asyncio
    async def test_store_redis_returns_false_when_effective_obs_is_unchanged(self, monkeypatch):
        """Unchanged D0 obs refreshes TTL but reports no effective update."""
        fixed_now = datetime(2026, 5, 28, 12, 10, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {"temperature_unit": "fahrenheit", "primary_station": "KLGA", "tz": "UTC"}
        }
        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-28 12:00:00",
                    "source": "metar",
                    "temp_f": 70.0,
                },
                meta={"temp_c": 21.1},
            )
        ]

        redis = FakeRedisHash()

        first_changed = await collector.store_redis(redis, "NYC", records)
        second_changed = await collector.store_redis(redis, "NYC", records)

        assert first_changed is True
        assert second_changed is False
        assert redis.hset_count == 1
        assert redis.expire_count == 2

    @pytest.mark.asyncio
    async def test_store_redis_tracks_max(self):
        """Redis stores the max temp across all obs in the batch."""
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {"temperature_unit": "fahrenheit", "primary_station": "KLGA"}
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "14:00", "source": "iem", "temp_f": 70.0},
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "15:00", "source": "iem", "temp_f": 72.0},
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        redis.hset.assert_called_once()
        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "72.0"
        assert mapping["latest_temp"] == "72.0"
        assert mapping["latest_time"] == "15:00"
        assert mapping["observed_max_source"] == "iem_asos"
        assert mapping["latest_source"] == "iem_asos"

    @pytest.mark.asyncio
    async def test_store_redis_uses_best_source_for_latest_fields(self):
        """Redis latest_* fields track the same source tier as the running max."""
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "Toronto": {"temperature_unit": "celsius", "primary_station": "CYYZ"}
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "CYYZ",
                    "obs_time": "10:30",
                    "source": "current",
                    "temp_f": 64.4,
                },
                meta={"temp_c": 18.0},
            ),
            ParsedRecord(
                fields={
                    "station": "CYYZ",
                    "obs_time": "14:00",
                    "source": "metar",
                    "temp_f": 60.8,
                },
                meta={"temp_c": 16.0},
            ),
        ]

        await collector.store_redis(redis, "Toronto", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "16.0"
        assert mapping["latest_temp"] == "16.0"
        assert mapping["latest_time"] == "14:00"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"

    @pytest.mark.asyncio
    async def test_store_redis_prefers_iem_over_higher_metar(self, monkeypatch):
        """IEM/ASOS is preferred over METAR for D0 running max when both are present."""
        fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:00:00+00:00",
                    "source": "iem",
                    "temp_f": 70.0,
                },
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:05:00+00:00",
                    "source": "metar",
                    "temp_f": 72.0,
                },
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_max_source"] == "iem_asos"
        assert mapping["latest_source"] == "iem_asos"

    @pytest.mark.asyncio
    async def test_store_redis_prefers_metar_over_higher_nws(self, monkeypatch):
        """METAR is preferred over NWS latest for D0 running max when both are present."""
        fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:00:00+00:00",
                    "source": "metar",
                    "temp_f": 70.0,
                },
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:05:00+00:00",
                    "source": "nws",
                    "temp_f": 75.0,
                },
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"

    @pytest.mark.asyncio
    async def test_store_redis_uses_fresh_metar_over_stale_batch_iem(self, monkeypatch):
        """A stale higher-priority batch source should not suppress fresh METAR."""
        fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN", 75)
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15)

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:10:00+00:00",
                    "source": "iem",
                    "temp_f": 75.0,
                },
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:45:00+00:00",
                    "source": "metar",
                    "temp_f": 70.0,
                },
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"

    @pytest.mark.asyncio
    async def test_store_redis_uses_metar_20m_policy_over_stale_iem(self, monkeypatch):
        fixed_now = datetime(2026, 6, 3, 16, 20, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "UTC",
            }
        }
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", 20.0)

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-06-03T16:04:00+00:00",
                    "source": "iem",
                    "temp_f": 78.0,
                },
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-06-03T16:02:00+00:00",
                    "source": "metar",
                    "temp_f": 77.0,
                },
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["observed_max_source"] == "metar"
        assert float(mapping["max_so_far"]) == 77.0

    @pytest.mark.asyncio
    async def test_store_redis_uses_fresh_metar_over_stale_existing_iem(self, monkeypatch):
        """A stale higher-priority source should not suppress a fresh lower-priority source."""
        fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN", 75)
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15)

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "iem_asos",
                "observed_market_local_date": "2026-05-14",
                "latest_source": "iem_asos",
                "latest_time": "2026-05-14T19:10:00+00:00",
                "latest_temp": "75.0",
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:45:00+00:00",
                    "source": "metar",
                    "temp_f": 70.0,
                },
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"

    @pytest.mark.asyncio
    async def test_store_redis_replaces_stale_existing_iem_with_fresh_metar_source_state(
        self,
        monkeypatch,
    ):
        fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hdel = AsyncMock()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "94.0",
                "observed_max_source": "iem_asos",
                "observed_market_local_date": "2026-05-14",
                "latest_source": "iem_asos",
                "latest_time": "2026-05-14T19:10:00+00:00",
                "latest_temp": "94.0",
                "source_max_so_far_iem_asos": "94.0",
                "source_latest_time_iem_asos": "2026-05-14T19:10:00+00:00",
                "source_latest_temp_iem_asos": "94.0",
                "source_market_local_date_iem_asos": "2026-05-14",
                "source_max_so_far_metar": "88.0",
                "source_latest_time_metar": "2026-05-14T18:30:00+00:00",
                "source_latest_temp_metar": "88.0",
                "source_market_local_date_metar": "2026-05-14",
            }
        )

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:50:00+00:00",
                    "source": "metar",
                    "temp_f": 90.0,
                },
                meta={"temp_c": None},
            )
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"
        assert mapping["latest_time"] == "2026-05-14T19:50:00+00:00"
        assert mapping["latest_temp"] == "90.0"
        assert mapping["max_so_far"] == "90.0"
        assert mapping["source_max_so_far_iem_asos"] == "94.0"
        assert mapping["source_max_so_far_metar"] == "90.0"

    @pytest.mark.asyncio
    async def test_store_redis_keeps_fresh_iem_over_fresh_metar(self, monkeypatch):
        fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:50:00+00:00",
                    "source": "iem",
                    "temp_f": 80.0,
                },
                meta={"temp_c": None},
            ),
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:55:00+00:00",
                    "source": "metar",
                    "temp_f": 81.0,
                },
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["observed_max_source"] == "iem_asos"
        assert mapping["latest_source"] == "iem_asos"
        assert mapping["max_so_far"] == "80.0"
        assert mapping["source_max_so_far_iem_asos"] == "80.0"
        assert mapping["source_max_so_far_metar"] == "81.0"

    @pytest.mark.asyncio
    async def test_store_redis_uses_fresh_metar_when_existing_iem_has_no_latest_time(
        self, monkeypatch
    ):
        """A no-timestamp existing higher-priority source cannot suppress fresh METAR."""
        fixed_now = datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN", 75)

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "iem_asos",
                "observed_market_local_date": "2026-05-14",
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T19:45:00+00:00",
                    "source": "metar",
                    "temp_f": 70.0,
                },
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"

    @pytest.mark.asyncio
    async def test_store_redis_preserves_existing_higher_max(self, monkeypatch):
        """If Redis already has a higher max, don't overwrite it."""
        fixed_now = datetime(2026, 5, 14, 3, 30, tzinfo=timezone.utc)  # May 13 in NYC
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        local_today = fixed_now.astimezone(ZoneInfo("America/New_York")).date()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "iem_asos",
                "observed_market_local_date": local_today.isoformat(),
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "14:00", "source": "iem", "temp_f": 70.0},
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "75.0"  # preserved existing
        assert mapping["observed_market_local_date"] == "2026-05-13"

    @pytest.mark.asyncio
    async def test_store_redis_does_not_preserve_previous_local_day_max(self, monkeypatch):
        """Existing Redis max only carries forward when it is for today's local market date."""
        fixed_now = datetime(2026, 5, 14, 3, 30, tzinfo=timezone.utc)  # May 13 in NYC
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        local_today = fixed_now.astimezone(ZoneInfo("America/New_York")).date()
        yesterday = (local_today - timedelta(days=1)).isoformat()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "iem_asos",
                "observed_market_local_date": yesterday,
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "14:00", "source": "iem", "temp_f": 70.0},
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "70.0"
        assert mapping["observed_market_local_date"] == "2026-05-13"

    @pytest.mark.asyncio
    async def test_store_redis_preserves_same_day_better_source_max(self, monkeypatch):
        """A lower-tier incremental tick cannot replace today's station-grade running max."""
        fixed_now = datetime(2026, 5, 14, 3, 30, tzinfo=timezone.utc)  # May 13 in NYC
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        local_today = fixed_now.astimezone(ZoneInfo("America/New_York")).date()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "metar",
                "observed_market_local_date": local_today.isoformat(),
                "latest_source": "metar",
                "latest_time": "2026-05-14T03:00:00+00:00",
                "latest_temp": "75.0",
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "16:00",
                    "source": "open_meteo",
                    "temp_f": 80.0,
                },
                meta={"temp_c": None},
            ),
        ]

        changed = await collector.store_redis(redis, "NYC", records)

        assert changed is True
        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "75.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"
        assert mapping["source_max_so_far_metar"] == "75.0"
        assert mapping["source_max_so_far_open_meteo_proxy"] == "80.0"
        redis.expire.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_store_redis_preserves_existing_source_over_unknown_tick(self, monkeypatch):
        """An unknown source tick cannot remove an existing allowed observed source."""
        fixed_now = datetime(2026, 5, 14, 20, 30, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "metar",
                "observed_market_local_date": "2026-05-14",
                "latest_source": "metar",
                "latest_time": "2026-05-14T19:45:00+00:00",
                "latest_temp": "75.0",
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T20:20:00+00:00",
                    "source": "mystery_source",
                    "temp_f": 90.0,
                },
                meta={"temp_c": None},
            ),
        ]

        changed = await collector.store_redis(redis, "NYC", records)

        assert changed is True
        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "75.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"
        assert mapping["source_max_so_far_metar"] == "75.0"
        assert "source_max_so_far_mystery_source" not in mapping
        redis.expire.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_store_redis_same_source_lower_tick_advances_freshness(self, monkeypatch):
        """A fresh same-source lower tick keeps the high but advances source freshness."""
        fixed_now = datetime(2026, 5, 14, 3, 30, tzinfo=timezone.utc)  # May 13 in NYC
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "metar",
                "observed_market_local_date": "2026-05-13",
                "latest_source": "metar",
                "latest_time": "12:00",
                "latest_temp": "75.0",
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={"station": "KLGA", "obs_time": "16:00", "source": "metar", "temp_f": 70.0},
                meta={"temp_c": None},
            ),
        ]

        await collector.store_redis(redis, "NYC", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "75.0"
        assert mapping["observed_max_source"] == "metar"
        assert mapping["latest_source"] == "metar"
        assert mapping["latest_time"] == "16:00"
        assert mapping["latest_temp"] == "70.0"

    @pytest.mark.asyncio
    async def test_store_redis_same_source_older_tick_does_not_regress_freshness(self, monkeypatch):
        """An older same-source tick cannot move latest_time backward."""
        fixed_now = datetime(2026, 5, 14, 20, 30, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "tz": "America/New_York",
            }
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(
            return_value={
                "max_so_far": "75.0",
                "observed_max_source": "metar",
                "observed_market_local_date": "2026-05-14",
                "latest_source": "metar",
                "latest_time": "2026-05-14T19:45:00+00:00",
                "latest_temp": "75.0",
            }
        )
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "KLGA",
                    "obs_time": "2026-05-14T16:00:00+00:00",
                    "source": "metar",
                    "temp_f": 70.0,
                },
                meta={"temp_c": None},
            ),
        ]

        changed = await collector.store_redis(redis, "NYC", records)

        assert changed is True
        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "75.0"
        assert mapping["latest_time"] == "2026-05-14T19:45:00+00:00"
        assert mapping["source_max_so_far_metar"] == "75.0"
        assert mapping["source_latest_time_metar"] == "2026-05-14T19:45:00+00:00"
        redis.expire.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_store_redis_celsius_city(self):
        """INTL city stores °C max in Redis."""
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "Tokyo": {"temperature_unit": "celsius", "primary_station": "RJTT"}
        }

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        records = [
            ParsedRecord(
                fields={
                    "station": "RJTT",
                    "obs_time": "10:00",
                    "source": "open_meteo",
                    "temp_f": 64.4,
                },
                meta={"temp_c": 18.0},
            ),
            ParsedRecord(
                fields={
                    "station": "RJTT",
                    "obs_time": "12:00",
                    "source": "open_meteo",
                    "temp_f": 71.6,
                },
                meta={"temp_c": 22.0},
            ),
        ]

        await collector.store_redis(redis, "Tokyo", records)

        mapping = redis.hset.call_args[1]["mapping"]
        assert mapping["max_so_far"] == "22.0"  # °C, not °F


# ── Test IEM/ASOS source status ───────────────────────────────────────


class TestStationIemAsosStatus:
    def test_iem_asos_freshness_counts_invalid_and_future_rows(self, monkeypatch):
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
        now = datetime(2026, 6, 3, 13, 0, tzinfo=timezone.utc)

        fresh_count, stale_count, max_age_min, invalid_count, future_count = (
            _iem_asos_freshness_counts(
                {
                    "KDAL": [
                        {"obs_time": "2026-06-03T12:50:00+00:00"},
                        {"obs_time": "2026-06-03T12:30:00+00:00"},
                        {"obs_time": "bad"},
                        {"obs_time": "2026-06-03T13:05:00+00:00"},
                    ]
                },
                now=now,
                max_source_age_min=v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN,
            )
        )

        assert fresh_count == 1
        assert stale_count == 3
        assert max_age_min == pytest.approx(30.0)
        assert invalid_count == 1
        assert future_count == 1

    @pytest.mark.asyncio
    async def test_run_cycle_writes_iem_asos_success_status(self, monkeypatch):
        fixed_now = datetime(2026, 6, 3, 13, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
        _patch_station_super_run_cycle(monkeypatch, rows_inserted=2)

        collector = AsyncStationCollector()
        collector._fetch_metar_batch = AsyncMock(return_value={})
        collector._iem_batch_fetcher.fetch_all = AsyncMock(
            return_value={
                "KDAL": [
                    {
                        "station": "KDAL",
                        "obs_time": "2026-06-03T12:50:00+00:00",
                        "temp_f": 80.0,
                        "source": "iem",
                    },
                    {
                        "station": "KDAL",
                        "obs_time": "2026-06-03T12:30:00+00:00",
                        "temp_f": 78.0,
                        "source": "iem",
                    },
                ]
            }
        )
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "ok"}

        redis = FakeRedisHash()
        result = await collector.run_cycle(redis, AsyncMock())

        assert result.rows_inserted == 2
        status = redis.data["pm:d0_source_collector_status:iem_batch"]
        assert status["collector"] == "iem_batch"
        assert status["source"] == "iem_asos"
        assert status["status"] == "ok"
        assert status["fresh_count"] == "1"
        assert status["stale_count"] == "1"
        assert status["invalid_count"] == "0"
        assert status["future_count"] == "0"
        assert status["max_age_min"] == "30.0"
        assert status["last_success_ts_utc"] == "2026-06-03T13:00:00+00:00"
        assert status["last_success_at"] == ""
        assert status["last_error"] == ""

    @pytest.mark.asyncio
    async def test_run_cycle_writes_iem_asos_empty_status(self, monkeypatch):
        fixed_now = datetime(2026, 6, 3, 13, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        _patch_station_super_run_cycle(monkeypatch, rows_inserted=0)

        collector = AsyncStationCollector()
        collector._fetch_metar_batch = AsyncMock(return_value={})
        collector._iem_batch_fetcher.fetch_all = AsyncMock(return_value={})
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "ok"}

        redis = FakeRedisHash()
        result = await collector.run_cycle(redis, AsyncMock())

        assert result.rows_inserted == 0
        status = redis.data["pm:d0_source_collector_status:iem_batch"]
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
    async def test_run_cycle_writes_iem_asos_error_status_on_fetch_failure(self, monkeypatch):
        fixed_now = datetime(2026, 6, 3, 13, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        _patch_station_super_run_cycle(monkeypatch, rows_inserted=0)

        collector = AsyncStationCollector()
        collector._fetch_metar_batch = AsyncMock(return_value={})
        collector._iem_batch_fetcher.fetch_all = AsyncMock(
            side_effect=RuntimeError("IEM unavailable")
        )

        redis = FakeRedisHash()
        result = await collector.run_cycle(redis, AsyncMock())

        assert result.rows_inserted == 0
        status = redis.data["pm:d0_source_collector_status:iem_batch"]
        assert status["status"] == "error"
        assert status["fresh_count"] == "0"
        assert status["stale_count"] == "0"
        assert status["last_success_ts_utc"] == ""
        assert status["last_success_at"] == ""
        assert status["last_error"] == "RuntimeError: IEM unavailable"

    @pytest.mark.asyncio
    async def test_run_cycle_writes_iem_asos_cooldown_status(self, monkeypatch):
        fixed_now = datetime(2026, 6, 3, 13, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        _patch_station_super_run_cycle(monkeypatch, rows_inserted=0)

        collector = AsyncStationCollector()
        collector._fetch_metar_batch = AsyncMock(return_value={})
        collector._iem_batch_fetcher.fetch_all = AsyncMock(return_value={})
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "429_cooldown"}
        collector._iem_batch_fetcher.cooldown_until_by_network = {
            "TX_ASOS": fixed_now + timedelta(minutes=30)
        }

        redis = FakeRedisHash()
        result = await collector.run_cycle(redis, AsyncMock())

        assert result.rows_inserted == 0
        status = redis.data["pm:d0_source_collector_status:iem_batch"]
        assert status["status"] == "cooldown"
        assert status["last_error"] == ""
        assert status["last_message"] == "TX_ASOS=429_cooldown"
        assert status["network_status_json"] == '{"TX_ASOS": "429_cooldown"}'
        assert status["network_cooldown_until_json"] == ('{"TX_ASOS": "2026-06-03T13:30:00+00:00"}')

    @pytest.mark.asyncio
    async def test_run_cycle_writes_iem_asos_error_status_on_store_failure(self, monkeypatch):
        fixed_now = datetime(2026, 6, 3, 13, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
        _patch_station_super_run_cycle(
            monkeypatch,
            rows_inserted=0,
            errors=["Dallas: RuntimeError: store failed"],
        )

        collector = AsyncStationCollector()
        collector._fetch_metar_batch = AsyncMock(return_value={})
        collector._iem_batch_fetcher.fetch_all = AsyncMock(
            return_value={
                "KDAL": [
                    {
                        "station": "KDAL",
                        "obs_time": "2026-06-03T12:50:00+00:00",
                        "temp_f": 80.0,
                        "source": "iem",
                    }
                ]
            }
        )
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "ok"}

        redis = FakeRedisHash()
        result = await collector.run_cycle(redis, AsyncMock())

        assert result.errors == ["Dallas: RuntimeError: store failed"]
        status = redis.data["pm:d0_source_collector_status:iem_batch"]
        assert status["status"] == "error"
        assert status["fresh_count"] == "1"
        assert status["stale_count"] == "0"
        assert status["last_error"] == "Dallas: RuntimeError: store failed"

    @pytest.mark.asyncio
    async def test_run_cycle_does_not_fail_when_iem_asos_status_write_fails(
        self,
        monkeypatch,
    ):
        import v2.collectors.station as station_mod

        fixed_now = datetime(2026, 6, 3, 13, 0, tzinfo=timezone.utc)
        _pin_station_collector_now(monkeypatch, fixed_now)
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        _patch_station_super_run_cycle(monkeypatch, rows_inserted=0)

        async def fail_status_write(*args, **kwargs):
            raise RuntimeError("redis write failed")

        monkeypatch.setattr(station_mod, "write_source_status", fail_status_write)
        collector = AsyncStationCollector()
        collector._fetch_metar_batch = AsyncMock(return_value={})
        collector._iem_batch_fetcher.fetch_all = AsyncMock(return_value={})
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "ok"}

        result = await collector.run_cycle(FakeRedisHash(), AsyncMock())

        assert result.rows_inserted == 0


# ── Test collect_city integration ──────────────────────────────────────


class TestStationCollectCity:
    @pytest.mark.asyncio
    async def test_fetch_uses_iem_batch_cache_when_enabled(self, monkeypatch):
        """Batch-enabled US city fetch uses cached IEM rows and skips per-station IEM."""
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "lat": 40.77,
                "lon": -73.97,
                "tz": "America/New_York",
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "stations": {"KLGA": {"iem_id": "LGA", "iem_network": "NY_ASOS"}},
            }
        }
        cached_iem = {
            "station": "KLGA",
            "obs_time": "2026-05-28 13:51",
            "temp_f": 72.0,
            "temp_c": None,
            "dewpoint_f": 55.0,
            "wind_dir": 180,
            "wind_speed_kt": 8.0,
            "wind_gust_kt": None,
            "pressure_mb": 1012.0,
            "visibility_mi": 10.0,
            "sky_condition": "CLR",
            "precip_1hr_in": 0.0,
            "source": "iem",
        }
        collector._iem_batch_cache = {"KLGA": [cached_iem]}
        collector._fetch_iem_hourly = AsyncMock()
        collector._fetch_nws_latest = AsyncMock(return_value=[])

        rows = await collector.fetch(AsyncMock(spec=httpx.AsyncClient), "NYC")

        assert rows == [cached_iem]
        collector._fetch_iem_hourly.assert_not_awaited()
        assert collector._fetch_nws_latest.await_args.args[1] == "KLGA"

    @pytest.mark.asyncio
    async def test_fetch_falls_back_to_station_iem_after_non_rate_batch_failure(self, monkeypatch):
        """Non-rate-limit batch failures can fall back to the old per-station path."""
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "Dallas": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KDAL",
                "iem_network": "TX_ASOS",
                "stations": {"KDAL": {"iem_id": "DAL", "role": "primary"}},
            }
        }
        fallback_iem = {
            "station": "KDAL",
            "obs_time": "2026-05-28 13:51",
            "temp_f": 86.0,
            "temp_c": None,
            "source": "iem",
        }
        collector._iem_batch_cache = {}
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "ConnectError"}
        collector._fetch_iem_hourly = AsyncMock(return_value=[fallback_iem])
        collector._fetch_nws_latest = AsyncMock(return_value=[])

        rows = await collector.fetch(AsyncMock(spec=httpx.AsyncClient), "Dallas")

        assert rows == [fallback_iem]
        collector._fetch_iem_hourly.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fetch_does_not_fallback_to_station_iem_after_successful_empty_batch(
        self, monkeypatch
    ):
        """An OK batch with no station rows should not trigger extra IEM requests."""
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "Dallas": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KDAL",
                "iem_network": "TX_ASOS",
                "stations": {"KDAL": {"iem_id": "DAL", "role": "primary"}},
            }
        }
        collector._iem_batch_cache = {}
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "ok"}
        collector._fetch_iem_hourly = AsyncMock(side_effect=AssertionError("old path used"))
        collector._fetch_nws_latest = AsyncMock(return_value=[])

        rows = await collector.fetch(AsyncMock(spec=httpx.AsyncClient), "Dallas")

        assert rows == []
        collector._fetch_iem_hourly.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fetch_does_not_fallback_to_station_iem_during_batch_cooldown(self, monkeypatch):
        """Rate-limited networks stay quiet for the cycle instead of hammering IEM."""
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", True)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "Dallas": {
                "temperature_unit": "fahrenheit",
                "primary_station": "KDAL",
                "iem_network": "TX_ASOS",
                "stations": {"KDAL": {"iem_id": "DAL", "role": "primary"}},
            }
        }
        collector._iem_batch_cache = {}
        collector._iem_batch_fetcher.last_status_by_network = {"TX_ASOS": "429_cooldown"}
        collector._fetch_iem_hourly = AsyncMock(side_effect=AssertionError("old path used"))
        collector._fetch_nws_latest = AsyncMock(return_value=[])

        rows = await collector.fetch(AsyncMock(spec=httpx.AsyncClient), "Dallas")

        assert rows == []
        collector._fetch_iem_hourly.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_collect_us_city(self, monkeypatch):
        """US city fetches from IEM+NWS, writes to SQLite+Redis."""
        monkeypatch.setattr(v2cfg, "V2_IEM_BATCH_ENABLED", False)
        collector = AsyncStationCollector()
        collector.get_cities = lambda: {
            "NYC": {
                "lat": 40.77,
                "lon": -73.97,
                "tz": "America/New_York",
                "temperature_unit": "fahrenheit",
                "primary_station": "KLGA",
                "stations": {"KLGA": {"iem_id": "KLGA", "iem_network": "NY_ASOS"}},
            }
        }

        # Mock both IEM and NWS responses
        iem_resp = MagicMock(spec=httpx.Response)
        iem_resp.status_code = 200
        iem_resp.text = MOCK_IEM_CSV
        iem_resp.raise_for_status = MagicMock()

        nws_resp = MagicMock(spec=httpx.Response)
        nws_resp.status_code = 200
        nws_resp.json.return_value = MOCK_NWS_RESPONSE
        nws_resp.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        # First call = IEM, second = NWS
        client.get = AsyncMock(side_effect=[iem_resp, nws_resp])

        redis = AsyncMock()
        redis.hset = AsyncMock()
        redis.expire = AsyncMock()
        redis.hgetall = AsyncMock(return_value={})
        redis.hdel = AsyncMock()

        bus = AsyncMock()
        bus.publish = AsyncMock(return_value="msg-id")
        seen = set()

        mock_conn = MagicMock(spec=sqlite3.Connection)
        mock_conn.executemany = MagicMock(return_value=MagicMock(rowcount=3))

        with patch("v2.collectors.base.get_db", return_value=mock_conn):
            rows, skipped = await collector.collect_city(client, redis, bus, "NYC", seen)

        assert rows == 3  # 2 IEM + 1 NWS
        bus.publish.assert_called_once()
        assert "pm:stream:station:NYC" in bus.publish.call_args[0][0]
        iem_params = client.get.await_args_list[0].kwargs["params"]
        assert iem_params["sts"]
        assert iem_params["ets"]
        assert "year1" not in iem_params
