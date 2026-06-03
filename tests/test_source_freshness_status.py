from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from v2.source_freshness_status import (
    KEY_PREFIX,
    read_source_status,
    source_status_key,
    write_source_status,
)


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.expirations = {}

    async def hset(self, key, mapping):
        self.data.setdefault(key, {}).update(mapping)

    async def expire(self, key, ttl):
        self.expirations[key] = ttl

    async def hgetall(self, key):
        return dict(self.data.get(key, {}))


class FailingRedis:
    async def hset(self, key, mapping):
        raise RuntimeError("redis unavailable")

    async def expire(self, key, ttl):
        raise RuntimeError("redis unavailable")


class SlowRedis:
    async def hset(self, key, mapping):
        await asyncio.sleep(1)

    async def expire(self, key, ttl):
        await asyncio.sleep(1)


@pytest.mark.asyncio
async def test_write_source_status_normalizes_values():
    redis = FakeRedis()
    now = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)

    await write_source_status(
        redis,
        "metar_fast",
        now=now,
        status="ok",
        fields={
            "cities_attempted": 50,
            "rows_inserted": 12,
            "payload_source": "api",
            "bad_none": None,
        },
    )

    key = source_status_key("metar_fast")
    assert key == f"{KEY_PREFIX}:metar_fast"
    assert redis.data[key]["collector"] == "metar_fast"
    assert redis.data[key]["last_cycle_ts_utc"] == "2026-06-03T12:00:00+00:00"
    assert redis.data[key]["status"] == "ok"
    assert redis.data[key]["cities_attempted"] == "50"
    assert redis.data[key]["rows_inserted"] == "12"
    assert redis.data[key]["payload_source"] == "api"
    assert "bad_none" not in redis.data[key]
    assert redis.expirations[key] == 172800


@pytest.mark.asyncio
async def test_read_source_status_decodes_bytes():
    redis = FakeRedis()
    key = source_status_key("iem_batch")
    redis.data[key] = {b"collector": b"iem_batch", b"status": b"ok"}

    assert await read_source_status(redis, "iem_batch") == {
        "collector": "iem_batch",
        "status": "ok",
    }


@pytest.mark.asyncio
async def test_write_source_status_does_not_raise_on_redis_error():
    await write_source_status(
        FailingRedis(),
        "metar_fast",
        status="error",
        fields={"last_message": "api failed"},
    )


@pytest.mark.asyncio
async def test_write_source_status_does_not_hang_on_redis_timeout():
    await write_source_status(
        SlowRedis(),
        "metar_fast",
        status="ok",
        fields={"last_message": "slow redis"},
        timeout_s=0.001,
    )
