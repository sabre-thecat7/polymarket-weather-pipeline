import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from v2.signal_engine import SignalEngine


def _run(coro):
    return asyncio.run(coro)


def test_d0_xgb_live_cycle_uses_all_city_roster(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"Tokyo"})
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            0,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is True
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            1,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            0,
            "xgb",
            "xgb_base",
            target_date="2026-05-14",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "NYC",
            0,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            12,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            0,
            "ols",
            "ols_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )


def test_d0_observation_metadata_maps_source_and_age(monkeypatch):
    engine = object.__new__(SignalEngine)
    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    engine.redis = MagicMock()
    engine.redis.hgetall = AsyncMock(
        return_value={
            "latest_time": "2026-05-13T15:45:00+00:00",
            "observed_max_source": "iem",
            "latest_source": "iem",
        }
    )

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr("v2.signal_engine.datetime", FixedDateTime)

    metadata = _run(engine._d0_observation_metadata("NYC"))

    assert metadata["observed_max_source"] == "iem_asos"
    assert metadata["observed_max_age_min"] == pytest.approx(15.0)
    assert metadata["observed_running_max"] is None
    assert metadata["observed_market_local_date"] is None


def test_unknown_observation_source_stays_blocked(monkeypatch):
    engine = object.__new__(SignalEngine)
    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    engine.redis = MagicMock()
    engine.redis.hgetall = AsyncMock(
        return_value={
            "latest_time": "2026-05-13T15:45:00+00:00",
            "source": "mystery_vendor",
        }
    )

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr("v2.signal_engine.datetime", FixedDateTime)

    metadata = _run(engine._d0_observation_metadata("NYC"))

    assert metadata["observed_max_source"] is None
    assert metadata["observed_max_age_min"] is None


def test_d0_observation_metadata_blocks_source_freshness_mismatch(monkeypatch):
    engine = object.__new__(SignalEngine)
    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    engine.redis = MagicMock()
    engine.redis.hgetall = AsyncMock(
        return_value={
            "latest_time": "2026-05-13T15:45:00+00:00",
            "observed_max_source": "metar",
            "latest_source": "open_meteo_proxy",
        }
    )

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr("v2.signal_engine.datetime", FixedDateTime)

    metadata = _run(engine._d0_observation_metadata("NYC"))

    assert metadata["observed_max_source"] is None
    assert metadata["observed_max_age_min"] is None


def test_d0_observation_metadata_blocks_wrong_local_date(monkeypatch):
    import v2.signal_engine as signal_engine

    engine = object.__new__(SignalEngine)
    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    engine.redis = MagicMock()
    engine.redis.hgetall = AsyncMock(
        return_value={
            "latest_time": "2026-05-13T15:45:00+00:00",
            "observed_max_source": "metar",
            "latest_source": "metar",
        }
    )

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}},
    )

    metadata = _run(engine._d0_observation_metadata("NYC", target_date="2026-05-14"))

    assert metadata["observed_max_source"] is None
    assert metadata["observed_max_age_min"] == pytest.approx(15.0)


def test_d0_observation_metadata_blocks_stale_recorded_market_local_date(monkeypatch):
    import v2.signal_engine as signal_engine

    engine = object.__new__(SignalEngine)
    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    engine.redis = MagicMock()
    engine.redis.hgetall = AsyncMock(
        return_value={
            "latest_time": "2026-05-13T15:45:00+00:00",
            "observed_market_local_date": "2026-05-12",
            "observed_max_source": "metar",
            "latest_source": "metar",
        }
    )

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}},
    )

    metadata = _run(engine._d0_observation_metadata("NYC", target_date="2026-05-13"))

    assert metadata["observed_max_source"] is None
    assert metadata["observed_max_age_min"] == pytest.approx(15.0)


@pytest.mark.asyncio
async def test_intraday_analytics_skip_blocked_d0_observation_metadata(monkeypatch):
    import v2.config as v2cfg
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    class Redis:
        def __init__(self):
            self.calls = []

        async def hgetall(self, key):
            self.calls.append(key)
            if key == v2cfg.KEY_OBS.format(city="NYC"):
                return {
                    "max_so_far": "61.0",
                    "latest_time": "2026-05-13T15:45:00+00:00",
                    "observed_market_local_date": "2026-05-12",
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                }
            raise AssertionError(f"stale intraday analytics should not read {key}")

    engine = object.__new__(SignalEngine)
    engine.redis = Redis()
    engine.model_server = MagicMock()
    engine.model_server.is_loaded.return_value = True
    engine._last_run = {}
    engine._emitted = {}
    engine.oms = SimpleNamespace(mode="live")
    engine._log_signals = AsyncMock()

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}},
    )

    await engine._generate_intraday_signals("NYC", "2026-05-13")

    assert engine.redis.calls == [v2cfg.KEY_OBS.format(city="NYC")]
    engine.model_server.predict.assert_not_called()
    engine._log_signals.assert_not_awaited()


def test_d0_xgb_live_cycle_bypasses_d1_yes_lotto_prefilter(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    assert (
        SignalEngine._should_apply_d1_yes_lotto_live_prefilter(
            city="NYC",
            lead_hours=0,
            signal_source="xgb",
            variant="xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._should_apply_d1_yes_lotto_live_prefilter(
            city="NYC",
            lead_hours=24,
            signal_source="ols",
            variant="ols_base",
            target_date="2026-05-14",
            local_date="2026-05-13",
        )
        is True
    )


def test_d0_xgb_live_cycle_allows_bbo_rest_fallback(monkeypatch):
    import v2.config as v2cfg
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

    engine = object.__new__(SignalEngine)
    engine.oms = MagicMock(mode="live")

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}},
    )
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})

    assert engine._should_allow_live_bbo_fallback(
        "NYC",
        0,
        "YES",
        target_date="2026-05-13",
    )


def test_redis_obs_hydration_tracks_source_from_running_max_row(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "INSERT INTO station_daily VALUES (?, ?, ?, ?)", ("KLGA", "2026-05-13", 61.0, None)
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KLGA", "2026-05-13T15:45:00+00:00", 60.0, None, "nws"),
            ("KLGA", "2026-05-13T15:00:00+00:00", 61.0, None, "iem"),
        ],
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["latest_time"] == "2026-05-13T15:00:00+00:00"
    assert data["latest_source"] == "iem_asos"
    assert data["max_so_far"] == "61.0"
    assert data["observed_max_source"] == "iem_asos"
    assert data["observed_market_local_date"] == "2026-05-13"


def test_redis_obs_hydration_uses_fresh_metar_over_stale_iem(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KLGA", "2026-05-13T14:00:00+00:00", 75.0, None, "iem"),
            ("KLGA", "2026-05-13T15:45:00+00:00", 70.0, None, "metar"),
        ],
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)
    monkeypatch.setattr(redis_client.v2cfg, "V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN", 75)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["latest_time"] == "2026-05-13T15:45:00+00:00"
    assert data["latest_source"] == "metar"
    assert data["max_so_far"] == "70.0"
    assert data["observed_max_source"] == "metar"


def test_redis_obs_hydration_uses_metar_18m_over_iem_16m(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 20, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KLGA", "2026-05-13T16:04:00+00:00", 78.0, None, "iem"),
            ("KLGA", "2026-05-13T16:02:00+00:00", 77.0, None, "metar"),
        ],
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)
    monkeypatch.setattr(redis_client.v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
    monkeypatch.setattr(redis_client.v2cfg, "V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", 20.0)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["latest_time"] == "2026-05-13T16:02:00+00:00"
    assert data["latest_source"] == "metar"
    assert data["max_so_far"] == "77.0"
    assert data["observed_max_source"] == "metar"


def test_redis_obs_hydration_uses_fresh_metar_over_daily_iem_without_timestamp(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL, source TEXT)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "INSERT INTO station_daily VALUES (?, ?, ?, ?, ?)",
        ("KLGA", "2026-05-13", 75.0, None, "iem"),
    )
    conn.execute(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        ("KLGA", "2026-05-13T15:45:00+00:00", 70.0, None, "metar"),
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)
    monkeypatch.setattr(redis_client.v2cfg, "V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN", 75)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["max_so_far"] == "70.0"
    assert data["observed_max_source"] == "metar"
    assert data["latest_source"] == "metar"


def test_redis_obs_hydration_treats_zero_temp_as_valid_max(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("EHAM", "2026-05-13T15:45:00+00:00", None, -1.0, "open_meteo"),
            ("EHAM", "2026-05-13T15:00:00+00:00", None, 0.0, "metar"),
        ],
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"Amsterdam": {"primary_station": "EHAM", "tz": "Europe/Amsterdam"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: True)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:Amsterdam"]

    assert data["max_so_far"] == "0.0"
    assert data["observed_max_source"] == "metar"


def test_redis_obs_hydration_maps_open_meteo_current_source(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        ("EHAM", "2026-05-13T17:00", None, 22.0, "current"),
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"Amsterdam": {"primary_station": "EHAM", "tz": "Europe/Amsterdam"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: True)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:Amsterdam"]

    assert data["latest_source"] == "open_meteo_proxy"
    assert data["latest_time"] == "2026-05-13T15:00:00+00:00"
    assert data["observed_max_source"] == "open_meteo_proxy"


def test_redis_obs_hydration_prefers_station_source_over_hotter_proxy(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KLGA", "2026-05-13T15:45:00+00:00", 70.0, None, "metar"),
            ("KLGA", "2026-05-13T15:50:00+00:00", 80.0, None, "open_meteo"),
        ],
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["max_so_far"] == "70.0"
    assert data["observed_max_source"] == "metar"
    assert data["latest_source"] == "metar"
    assert data["latest_time"] == "2026-05-13T15:45:00+00:00"


def test_redis_obs_hydration_prefers_station_obs_over_proxy_daily(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL, source TEXT)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "INSERT INTO station_daily VALUES (?, ?, ?, ?, ?)",
        ("KLGA", "2026-05-13", 80.0, None, "open_meteo"),
    )
    conn.execute(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        ("KLGA", "2026-05-13T15:45:00+00:00", 70.0, None, "metar"),
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["max_so_far"] == "70.0"
    assert data["observed_max_source"] == "metar"
    assert data["latest_source"] == "metar"


def test_redis_obs_hydration_uses_fresh_hourly_proxy_over_daily_without_timestamp(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {
                "pm:obs:NYC": {
                    "latest_source": "open_meteo_proxy",
                    "latest_time": "2026-05-13T15:55:00+00:00",
                    "latest_temp": "80.0",
                }
            }

        def hset(self, key, mapping):
            self.mappings.setdefault(key, {}).update(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL, source TEXT)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "INSERT INTO station_daily VALUES (?, ?, ?, ?, ?)",
        ("KLGA", "2026-05-13", 72.0, None, "iem"),
    )
    conn.execute(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        ("KLGA", "2026-05-13T15:55:00+00:00", 80.0, None, "open_meteo"),
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["max_so_far"] == "80.0"
    assert data["observed_max_source"] == "open_meteo_proxy"
    assert data["latest_source"] == "open_meteo_proxy"
    assert data["latest_time"] == "2026-05-13T15:55:00+00:00"
    assert data["latest_temp"] == "80.0"


def test_redis_obs_hydration_uses_city_local_date_for_d0(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)  # 2026-05-14 in Tokyo

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.executemany(
        "INSERT INTO station_daily VALUES (?, ?, ?, ?)",
        [
            ("RJTT", "2026-05-13", None, 35.0),
            ("RJTT", "2026-05-14", None, 31.0),
        ],
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("RJTT", "2026-05-13T23:00", None, 35.0, "open_meteo"),
            ("RJTT", "2026-05-14T01:00", None, 31.0, "open_meteo"),
        ],
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"Tokyo": {"primary_station": "RJTT", "tz": "Asia/Tokyo"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: True)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:Tokyo"]

    assert data["max_so_far"] == "31.0"
    assert data["observed_max_source"] == "open_meteo_proxy"
    assert data["latest_time"] == "2026-05-13T16:00:00+00:00"


def test_redis_market_hydration_keeps_city_local_d0_after_process_midnight(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 14, 4, 30, tzinfo=timezone.utc)  # 23:30 May 13 in Dallas

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE market_snapshots (
               city TEXT,
               market_date TEXT,
               bucket_label TEXT,
               yes_price REAL,
               clob_token_yes TEXT,
               fetch_ts TEXT
           )"""
    )
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        ("Dallas", "2026-05-13", "90-91", 0.40, "yes-token", fixed_now.isoformat()),
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"Dallas": {"primary_station": "KDAL", "tz": "America/Chicago"}},
    )

    assert redis_client._hydrate_market_prices(redis, conn) == 1
    assert redis.mappings["pm:market:Dallas:2026-05-13"] == {"90-91": "0.4"}


def test_redis_obs_hydration_does_not_truncate_same_day_running_max(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 20, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {}

        def hset(self, key, mapping):
            self.mappings[key] = dict(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    rows = []
    start = datetime(2026, 5, 13, 4, 0, tzinfo=timezone.utc)
    for i in range(192):
        temp = 90.0 if i == 5 else 60.0 + (i % 10)
        rows.append(("KLGA", (start + timedelta(minutes=5 * i)).isoformat(), temp, None, "iem"))
    conn.executemany("INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)", rows)
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]

    assert data["max_so_far"] == "90.0"
    assert data["observed_max_source"] == "iem_asos"


def test_redis_obs_hydration_clears_stale_source_when_current_max_source_unknown(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        def __init__(self):
            self.mappings = {"pm:obs:NYC": {"observed_max_source": "metar"}}

        def hset(self, key, mapping):
            self.mappings.setdefault(key, {}).update(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "INSERT INTO station_daily VALUES (?, ?, ?, ?)", ("KLGA", "2026-05-13", 61.0, None)
    )
    conn.execute(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        ("KLGA", "2026-05-13T15:45:00+00:00", 61.0, None, "unknown_vendor"),
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)

    assert redis_client._hydrate_obs(redis, conn) == 1
    assert "observed_max_source" not in redis.mappings["pm:obs:NYC"]


def test_redis_obs_hydration_clears_stale_max_when_no_current_obs(monkeypatch):
    import v2.redis_client as redis_client

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

    class Redis:
        def __init__(self):
            self.mappings = {
                "pm:obs:NYC": {
                    "max_so_far": "90.0",
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                    "latest_time": "2026-05-12T20:00:00+00:00",
                }
            }

        def hset(self, key, mapping):
            self.mappings.setdefault(key, {}).update(mapping)

        def hdel(self, key, field):
            self.mappings.setdefault(key, {}).pop(field, None)

        def expire(self, key, ttl):
            return True

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE station_daily (station TEXT, date TEXT, max_temp_f REAL, max_temp_c REAL, source TEXT)"
    )
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.commit()
    redis = Redis()

    monkeypatch.setattr(redis_client, "datetime", FixedDateTime)
    monkeypatch.setattr(
        redis_client.config,
        "CITIES",
        {"NYC": {"primary_station": "KLGA", "tz": "America/New_York"}},
    )
    monkeypatch.setattr(redis_client.config, "is_celsius_city", lambda city: False)

    assert redis_client._hydrate_obs(redis, conn) == 1
    data = redis.mappings["pm:obs:NYC"]
    assert data["observed_market_local_date"] == "2026-05-13"
    assert "max_so_far" not in data
    assert "latest_time" not in data
    assert "observed_max_source" not in data


@pytest.mark.asyncio
async def test_d1_yes_lotto_shadow_only_dispatch_bypasses_live_lotto_budget(monkeypatch):
    import v2.config as v2cfg
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 12, 15, 0, tzinfo=timezone.utc)
    target_date = "2026-05-13"
    full_label = "Will the high be between 70-71°F on May 13?"

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        async def hgetall(self, key):
            if "forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": fixed_now.isoformat()}
            if "ensemble" in key:
                return {}
            if "market" in key:
                return {full_label: "0.08"}
            return {}

        async def hget(self, key, field):
            return fixed_now.isoformat() if field == "ts" else None

    class ModelServer:
        def __init__(self):
            self.registry = MagicMock()
            self.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
            self.registry.get_shadows.return_value = []

        def is_loaded(self, city):
            return True

        def xgb_loaded(self):
            return False

        def predict(
            self, city, forecasts, target_date, lead_hours, ensemble_spread=None, buckets=None
        ):
            assert lead_hours == 14
            return {
                "posterior_mean": 70.0,
                "posterior_std": 2.0,
                "bucket_probs": {full_label: 0.20},
            }

    engine = SignalEngine(ModelServer(), Redis())
    engine.oms = MagicMock(mode="live")
    engine.oms.on_signal = AsyncMock(return_value={"id": 1})
    engine._log_signals = AsyncMock(return_value=[321])
    engine._log_shadow_signals = AsyncMock()
    engine._load_deployed_capital = MagicMock(
        return_value=(1500.0, 1500.0, 0.0, 1500.0, 0.0, 0.0, 1500.0, 0.0, 0, 5, 0)
    )
    engine._load_d1_yes_lotto_deployed = MagicMock(return_value=(1500.0, 1500.0, 5))
    engine._lookup_token_ids_redis = AsyncMock(
        return_value={full_label: {"condition_id": "cond-yes", "clob_token_yes": "yes-token"}}
    )
    engine._read_token_bbo = AsyncMock(return_value=(0.07, 0.09))

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(signal_engine, "_DEFAULT_PEAK_HOUR", 16)
    monkeypatch.setattr(signal_engine, "_get_city_tier", lambda city: "T2")
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"Austin": {"tz": "America/Chicago", "temperature_unit": "fahrenheit"}},
    )
    monkeypatch.setattr(signal_engine.config, "BANKROLL", 10000)
    monkeypatch.setattr(signal_engine.config, "LIVE_AVOID_HOURS_ET", set())
    monkeypatch.setattr(signal_engine.config, "US_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(signal_engine.config, "INTL_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr("scripts.auto_tier.get_tier", lambda city: "T2")
    monkeypatch.setattr(v2cfg, "V2_LIVE_CITIES", {"Austin"})
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_CITIES", {"Austin"})
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_BUDGET_USD", 1500.0)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_SIZE_USD", 100.0)
    monkeypatch.setattr(v2cfg, "V2_D1_D2_NO_LIVE_BUDGET_USD", 1000.0)
    monkeypatch.setattr("v2.bankroll.effective_bankroll", lambda mode=None: 10000.0)

    await engine._generate_signals("Austin", target_date, "test")

    engine.oms.on_signal.assert_awaited_once()
    signal = engine.oms.on_signal.await_args.args[0]
    assert signal["city"] == "Austin"
    assert signal["side"] == "YES"
    assert signal["signal_source"] == "ols"
    assert signal["price"] == pytest.approx(0.08)
    assert signal["edge"] == pytest.approx(0.12)
    assert signal["size_usd"] > 0
    assert engine._cycle_metrics["budget_cap"] == 0


@pytest.mark.asyncio
async def test_d1_yes_lotto_shadow_only_dispatch_bypasses_portfolio_and_city_caps(
    monkeypatch,
):
    import v2.config as v2cfg
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 12, 15, 0, tzinfo=timezone.utc)
    target_date = "2026-05-13"
    full_label = "Will the high be between 70-71°F on May 13?"

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        async def hgetall(self, key):
            if "forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": fixed_now.isoformat()}
            if "ensemble" in key:
                return {}
            if "market" in key:
                return {full_label: "0.08"}
            return {}

        async def hget(self, key, field):
            return fixed_now.isoformat() if field == "ts" else None

    class ModelServer:
        def __init__(self):
            self.registry = MagicMock()
            self.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
            self.registry.get_shadows.return_value = []

        def is_loaded(self, city):
            return True

        def xgb_loaded(self):
            return False

        def predict(
            self, city, forecasts, target_date, lead_hours, ensemble_spread=None, buckets=None
        ):
            return {
                "posterior_mean": 70.0,
                "posterior_std": 2.0,
                "bucket_probs": {full_label: 0.20},
            }

    engine = SignalEngine(ModelServer(), Redis())
    engine.oms = MagicMock(mode="live")
    engine.oms.on_signal = AsyncMock(return_value={"id": 1})
    engine._log_signals = AsyncMock(return_value=[321])
    engine._log_shadow_signals = AsyncMock()
    engine._load_deployed_capital = MagicMock(
        return_value=(2500.0, 1200.0, 0.0, 2500.0, 0.0, 0.0, 1200.0, 0.0, 0, 5, 0)
    )
    engine._load_d1_yes_lotto_deployed = MagicMock(return_value=(0.0, 0.0, 0))
    engine._lookup_token_ids_redis = AsyncMock(
        return_value={full_label: {"condition_id": "cond-yes", "clob_token_yes": "yes-token"}}
    )
    engine._read_token_bbo = AsyncMock(return_value=(0.07, 0.09))

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(signal_engine, "_DEFAULT_PEAK_HOUR", 16)
    monkeypatch.setattr(signal_engine, "_get_city_tier", lambda city: "T2")
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"Austin": {"tz": "America/Chicago", "temperature_unit": "fahrenheit"}},
    )
    monkeypatch.setattr(signal_engine.config, "BANKROLL", 10000)
    monkeypatch.setattr(signal_engine.config, "LIVE_AVOID_HOURS_ET", set())
    monkeypatch.setattr(signal_engine.config, "US_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(signal_engine.config, "INTL_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr("scripts.auto_tier.get_tier", lambda city: "T2")
    monkeypatch.setattr(v2cfg, "V2_LIVE_CITIES", {"Austin"})
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_CITIES", {"Austin"})
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_SIZE_USD", 100.0)
    monkeypatch.setattr(v2cfg, "V2_D1_D2_NO_LIVE_BUDGET_USD", 1000.0)
    monkeypatch.setattr("v2.bankroll.effective_bankroll", lambda mode=None: 10000.0)

    await engine._generate_signals("Austin", target_date, "test")

    engine.oms.on_signal.assert_awaited_once()
    signal = engine.oms.on_signal.await_args.args[0]
    assert signal["side"] == "YES"
    assert signal["signal_source"] == "ols"
    assert signal["size_usd"] > 0


@pytest.mark.asyncio
async def test_d0_xgb_live_signal_engine_dispatch_uses_d0_budget_not_d1_yes_lotto(monkeypatch):
    import v2.config as v2cfg
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    target_date = (
        fixed_now.astimezone(signal_engine.ZoneInfo("America/New_York")).date().isoformat()
    )
    full_label = "Will the high be between 70-71°F on May 13?"

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        async def hgetall(self, key):
            if "forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": fixed_now.isoformat()}
            if "ensemble" in key:
                return {}
            if "market" in key:
                return {full_label: "0.10"}
            if key == "pm:obs:NYC":
                return {
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                    "latest_time": (fixed_now - timedelta(minutes=5)).isoformat(),
                    "observed_market_local_date": target_date,
                }
            return {}

        async def hget(self, key, field):
            return fixed_now.isoformat() if field == "ts" else None

    class ModelServer:
        def __init__(self):
            self.registry = MagicMock()
            self.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
            self.registry.get_shadows.return_value = []

        def is_loaded(self, city):
            return True

        def xgb_loaded(self):
            return True

        def predict(self, *args, **kwargs):
            raise AssertionError(
                "D0 XGB live cycle must force XGB even when registry primary is OLS"
            )

        def predict_xgb(
            self, city, forecasts, target_date, lead_hours, ensemble_spread=None, buckets=None
        ):
            assert buckets
            return {
                "posterior_mean": 71.0,
                "posterior_std": 2.0,
                "bucket_probs": {full_label: 0.35},
            }

        def predict_cqr(self, *args, **kwargs):
            return {"cqr_adjustment": 1.0}

    engine = SignalEngine(ModelServer(), Redis())
    engine.oms = MagicMock(mode="live")
    engine.oms.on_signal = AsyncMock(return_value={"id": 1})
    engine.dry_oms = MagicMock(mode="dry")
    engine.dry_oms.on_signal = AsyncMock(return_value={"id": 2})

    async def _log_signals_with_wallet_metadata(*args, **kwargs):
        signals = args[3]
        signals[0].update(
            {
                "wallet_pattern_label": "wallet_pattern_strong",
                "wallet_pattern_reasons": "historical_pf>=1.50",
                "wallet_pattern_sample_count": 22,
                "wallet_pattern_pf": 1.8,
            }
        )
        return [321]

    engine._log_signals = AsyncMock(side_effect=_log_signals_with_wallet_metadata)
    engine._log_shadow_signals = AsyncMock()
    engine._load_deployed_capital = MagicMock(
        return_value=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0)
    )
    engine._lookup_token_ids_redis = AsyncMock(
        return_value={full_label: {"condition_id": "cond", "clob_token_yes": "yes-token"}}
    )
    engine._read_token_bbo = AsyncMock(return_value=(0.09, 0.11))

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(signal_engine, "_DEFAULT_PEAK_HOUR", 16)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}},
    )
    monkeypatch.setattr(signal_engine.config, "BANKROLL", 10000)
    monkeypatch.setattr(signal_engine.config, "LIVE_AVOID_HOURS_ET", set())
    monkeypatch.setattr(signal_engine.config, "US_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(signal_engine.config, "INTL_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_BUDGET_USD", 2500.0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_CITY_DAY_USD", 200.0)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_BUDGET_USD", 0.0)

    with patch("scripts.auto_tier.get_tier", return_value="live"):
        await engine._generate_signals("NYC", target_date, "test")

    engine.oms.on_signal.assert_awaited()
    assert any(
        call.kwargs.get("allow_rest_fallback") is True
        for call in engine._read_token_bbo.await_args_list
    )
    signal = engine.oms.on_signal.await_args.args[0]
    assert signal["side"] == "YES"
    assert signal["signal_source"] == "xgb"
    assert signal["variant"] == "xgb_base"
    assert signal["observed_max_source"] == "metar"
    assert signal["wallet_pattern_label"] == "wallet_pattern_strong"
    assert signal["wallet_pattern_reasons"] == "historical_pf>=1.50"
    assert signal["wallet_pattern_sample_count"] == 22
    assert signal["wallet_pattern_pf"] == pytest.approx(1.8)
    assert signal["condition_id"] == "cond"
    assert signal["clob_token_id"] == "yes-token"
    assert signal["size_usd"] > 0.0

    engine.dry_oms.on_signal.assert_awaited()
    dry_signal = engine.dry_oms.on_signal.await_args.args[0]
    assert dry_signal["wallet_pattern_label"] == "wallet_pattern_strong"
    assert dry_signal["wallet_pattern_reasons"] == "historical_pf>=1.50"
    assert dry_signal["wallet_pattern_sample_count"] == 22
    assert dry_signal["wallet_pattern_pf"] == pytest.approx(1.8)


@pytest.mark.asyncio
async def test_d0_xgb_live_signal_engine_dispatch_routes_no_token(monkeypatch):
    import v2.config as v2cfg
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    target_date = (
        fixed_now.astimezone(signal_engine.ZoneInfo("America/New_York")).date().isoformat()
    )
    full_label = "Will the high be between 70-71°F on May 13?"

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        async def hgetall(self, key):
            if "forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": fixed_now.isoformat()}
            if "ensemble" in key:
                return {}
            if "market" in key:
                return {full_label: "0.79"}
            if key == "pm:obs:NYC":
                return {
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                    "latest_time": (fixed_now - timedelta(minutes=5)).isoformat(),
                    "observed_market_local_date": target_date,
                }
            return {}

        async def hget(self, key, field):
            return fixed_now.isoformat() if field == "ts" else None

    class ModelServer:
        def __init__(self):
            self.registry = MagicMock()
            self.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
            self.registry.get_shadows.return_value = []

        def is_loaded(self, city):
            return True

        def xgb_loaded(self):
            return True

        def predict(self, *args, **kwargs):
            raise AssertionError("D0 XGB live cycle must force XGB")

        def predict_xgb(
            self, city, forecasts, target_date, lead_hours, ensemble_spread=None, buckets=None
        ):
            return {
                "posterior_mean": 71.0,
                "posterior_std": 2.0,
                "bucket_probs": {full_label: 0.60},
            }

        def predict_cqr(self, *args, **kwargs):
            return {"cqr_adjustment": 1.0}

    engine = SignalEngine(ModelServer(), Redis())
    engine.oms = MagicMock(mode="live")
    engine.oms.on_signal = AsyncMock(return_value={"id": 1})
    engine._log_signals = AsyncMock()
    engine._log_shadow_signals = AsyncMock()
    engine._load_deployed_capital = MagicMock(
        return_value=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0)
    )
    engine._lookup_token_ids_redis = AsyncMock(
        return_value={full_label: {"condition_id": "cond-no", "clob_token_no": "no-token"}}
    )
    engine._read_token_bbo = AsyncMock(return_value=(0.09, 0.11))

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(signal_engine, "_DEFAULT_PEAK_HOUR", 16)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}},
    )
    monkeypatch.setattr(signal_engine.config, "BANKROLL", 10000)
    monkeypatch.setattr(signal_engine.config, "LIVE_AVOID_HOURS_ET", set())
    monkeypatch.setattr(signal_engine.config, "US_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(signal_engine.config, "INTL_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_BUDGET_USD", 2500.0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_CITY_DAY_USD", 200.0)

    with patch("scripts.auto_tier.get_tier", return_value="live"):
        await engine._generate_signals("NYC", target_date, "test")

    engine.oms.on_signal.assert_awaited()
    assert any(
        call.kwargs.get("allow_rest_fallback") is True
        for call in engine._read_token_bbo.await_args_list
    )
    signal = engine.oms.on_signal.await_args.args[0]
    assert signal["side"] == "NO"
    assert signal["signal_source"] == "xgb"
    assert signal["condition_id"] == "cond-no"
    assert signal["clob_token_id"] == "no-token"
    assert signal["observed_max_source"] == "metar"


@pytest.mark.asyncio
async def test_d0_xgb_live_intl_no_lotto_bypasses_legacy_filters(monkeypatch):
    import v2.config as v2cfg
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 13, 4, 0, tzinfo=timezone.utc)
    target_date = fixed_now.astimezone(signal_engine.ZoneInfo("Asia/Singapore")).date().isoformat()
    full_label = "Will the high be 32°C on May 13?"

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        async def hgetall(self, key):
            if "forecast" in key:
                return {"gfs": "32.0", "ecmwf": "32.0", "ts": fixed_now.isoformat()}
            if "ensemble" in key:
                return {}
            if "market" in key:
                return {full_label: "0.93"}
            if key == "pm:obs:Singapore":
                return {
                    "observed_max_source": "open_meteo_proxy",
                    "latest_source": "open_meteo_proxy",
                    "latest_time": (fixed_now - timedelta(minutes=5)).isoformat(),
                }
            return {}

        async def hget(self, key, field):
            return fixed_now.isoformat() if field == "ts" else None

    class ModelServer:
        def __init__(self):
            self.registry = MagicMock()
            self.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
            self.registry.get_shadows.return_value = []

        def is_loaded(self, city):
            return True

        def xgb_loaded(self):
            return True

        def predict(self, *args, **kwargs):
            raise AssertionError("D0 XGB live cycle must force XGB")

        def predict_xgb(
            self, city, forecasts, target_date, lead_hours, ensemble_spread=None, buckets=None
        ):
            return {
                "posterior_mean": 32.0,
                "posterior_std": 1.0,
                "bucket_probs": {full_label: 0.85},
            }

        def predict_cqr(self, *args, **kwargs):
            return {"cqr_adjustment": 1.0}

    engine = SignalEngine(ModelServer(), Redis())
    engine.oms = MagicMock(mode="live")
    engine.oms.on_signal = AsyncMock(return_value={"id": 1})
    engine._log_signals = AsyncMock()
    engine._log_shadow_signals = AsyncMock()
    engine._load_deployed_capital = MagicMock(
        return_value=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0)
    )
    engine._lookup_token_ids_redis = AsyncMock(
        return_value={full_label: {"condition_id": "cond-no", "clob_token_no": "no-token"}}
    )
    engine._read_token_bbo = AsyncMock(return_value=(0.06, 0.08))

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(signal_engine, "_DEFAULT_PEAK_HOUR", 16)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"Singapore": {"tz": "Asia/Singapore", "temperature_unit": "celsius"}},
    )
    monkeypatch.setattr(signal_engine.config, "BANKROLL", 10000)
    monkeypatch.setattr(signal_engine.config, "LIVE_AVOID_HOURS_ET", set())
    monkeypatch.setattr(signal_engine.config, "US_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(signal_engine.config, "INTL_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"Singapore"})
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_BUDGET_USD", 2500.0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_CITY_DAY_USD", 200.0)
    monkeypatch.setattr("v2.bankroll.effective_bankroll", lambda mode=None: 10000.0)

    with patch("scripts.auto_tier.get_tier", return_value="live"):
        await engine._generate_signals("Singapore", target_date, "test")

    engine.oms.on_signal.assert_awaited()
    assert any(
        call.kwargs.get("allow_rest_fallback") is True
        for call in engine._read_token_bbo.await_args_list
    )
    signal = engine.oms.on_signal.await_args.args[0]
    assert signal["side"] == "NO"
    assert signal["signal_source"] == "xgb"
    assert signal["condition_id"] == "cond-no"
    assert signal["clob_token_id"] == "no-token"
    assert signal["observed_max_source"] == "open_meteo_proxy"
