"""Unit tests for V2 async collector base class.

Tests: fingerprint dedup, retry logic, dual-write orchestration,
error handling, and CollectionResult.
"""

import hashlib
import json
import sqlite3
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import redis.asyncio as aioredis

from v2.collectors.base import AsyncCollector, CollectionResult, ParsedRecord
from v2.event_bus import EventBus

# ── Test ParsedRecord fingerprint ──────────────────────────────────────


class TestParsedRecord:
    def test_fingerprint_deterministic(self):
        """Same fields produce same fingerprint."""
        r1 = ParsedRecord(fields={"city": "NYC", "temp": 72.0, "date": "2026-03-20"})
        r2 = ParsedRecord(fields={"city": "NYC", "temp": 72.0, "date": "2026-03-20"})
        assert r1.fingerprint() == r2.fingerprint()

    def test_fingerprint_ignores_meta(self):
        """Fingerprint uses fields only, not meta."""
        r1 = ParsedRecord(
            fields={"city": "NYC", "temp": 72.0},
            meta={"fetch_ts": "2026-03-20T10:00:00Z"},
        )
        r2 = ParsedRecord(
            fields={"city": "NYC", "temp": 72.0},
            meta={"fetch_ts": "2026-03-20T11:00:00Z"},
        )
        assert r1.fingerprint() == r2.fingerprint()

    def test_fingerprint_changes_on_data_change(self):
        """Different field values produce different fingerprints."""
        r1 = ParsedRecord(fields={"city": "NYC", "temp": 72.0})
        r2 = ParsedRecord(fields={"city": "NYC", "temp": 73.0})
        assert r1.fingerprint() != r2.fingerprint()

    def test_fingerprint_is_sha256(self):
        """Fingerprint is a valid SHA256 hex string."""
        r = ParsedRecord(fields={"x": 1})
        fp = r.fingerprint()
        assert len(fp) == 64
        # Verify it matches manual SHA256
        canonical = json.dumps({"x": 1}, sort_keys=True, default=str)
        expected = hashlib.sha256(canonical.encode()).hexdigest()
        assert fp == expected

    def test_fingerprint_order_independent(self):
        """Field insertion order doesn't affect fingerprint (sort_keys=True)."""
        r1 = ParsedRecord(fields={"b": 2, "a": 1})
        r2 = ParsedRecord(fields={"a": 1, "b": 2})
        assert r1.fingerprint() == r2.fingerprint()


# ── Test CollectionResult ──────────────────────────────────────────────


class TestCollectionResult:
    def test_ok_when_some_succeed(self):
        r = CollectionResult(collector="test", cities_attempted=5, cities_succeeded=3)
        assert r.ok is True

    def test_not_ok_when_none_succeed(self):
        r = CollectionResult(collector="test", cities_attempted=5, cities_succeeded=0)
        assert r.ok is False

    def test_not_ok_when_all_error(self):
        r = CollectionResult(
            collector="test",
            cities_attempted=5,
            cities_succeeded=3,
            errors=["e1", "e2", "e3", "e4", "e5"],
        )
        assert r.ok is False

    def test_ok_with_partial_errors(self):
        r = CollectionResult(
            collector="test",
            cities_attempted=5,
            cities_succeeded=4,
            errors=["e1"],
        )
        assert r.ok is True


# ── Concrete test collector ────────────────────────────────────────────


class FakeCollector(AsyncCollector):
    """Minimal concrete implementation for testing the base class."""

    @property
    def name(self) -> str:
        return "fake"

    async def fetch(self, client, city, **kwargs):
        return {"temp": 72.0, "city": city}

    def parse(self, city, raw_data, fetch_ts):
        return [
            ParsedRecord(
                fields={"city": city, "temp": raw_data["temp"]},
                meta={"fetch_ts": fetch_ts},
            )
        ]

    def store_sqlite(self, conn, records):
        # Simulate insert — just return count
        return len(records)

    async def store_redis(self, redis, city, records):
        pass

    def stream_key(self, city):
        return f"pm:stream:fake:{city}"


# ── Test dedup ─────────────────────────────────────────────────────────


class TestDedup:
    def test_dedup_filters_duplicates(self):
        collector = FakeCollector()
        seen = set()
        records = [
            ParsedRecord(fields={"city": "NYC", "temp": 72.0}),
            ParsedRecord(fields={"city": "NYC", "temp": 72.0}),  # duplicate
            ParsedRecord(fields={"city": "NYC", "temp": 73.0}),  # different
        ]
        new = collector.dedup(records, seen)
        assert len(new) == 2
        assert len(seen) == 2

    def test_dedup_remembers_across_calls(self):
        collector = FakeCollector()
        seen = set()
        r1 = [ParsedRecord(fields={"city": "NYC", "temp": 72.0})]
        r2 = [ParsedRecord(fields={"city": "NYC", "temp": 72.0})]  # same as r1

        new1 = collector.dedup(r1, seen)
        new2 = collector.dedup(r2, seen)

        assert len(new1) == 1
        assert len(new2) == 0  # filtered by seen set

    def test_dedup_empty_input(self):
        collector = FakeCollector()
        seen = set()
        new = collector.dedup([], seen)
        assert new == []
        assert len(seen) == 0


# ── Test fetch_with_retry ──────────────────────────────────────────────


class TestFetchWithRetry:
    @pytest.mark.asyncio
    async def test_success_on_first_try(self):
        collector = FakeCollector()
        mock_response = MagicMock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_response)

        resp = await collector.fetch_with_retry(client, "https://example.com", timeout=5)
        assert resp.status_code == 200
        assert client.get.call_count == 1

    @pytest.mark.asyncio
    async def test_retry_on_500(self):
        collector = FakeCollector()

        fail_response = MagicMock(spec=httpx.Response)
        fail_response.status_code = 500

        ok_response = MagicMock(spec=httpx.Response)
        ok_response.status_code = 200
        ok_response.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(side_effect=[fail_response, ok_response])

        resp = await collector.fetch_with_retry(
            client, "https://example.com", timeout=5, max_retries=2
        )
        assert resp.status_code == 200
        assert client.get.call_count == 2

    @pytest.mark.asyncio
    async def test_retry_on_transport_error(self):
        collector = FakeCollector()

        ok_response = MagicMock(spec=httpx.Response)
        ok_response.status_code = 200
        ok_response.raise_for_status = MagicMock()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(side_effect=[httpx.ConnectTimeout("timeout"), ok_response])

        resp = await collector.fetch_with_retry(
            client, "https://example.com", timeout=5, max_retries=2
        )
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_exhausted_retries_raises(self):
        collector = FakeCollector()

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(side_effect=httpx.ConnectTimeout("timeout"))

        with pytest.raises(httpx.ConnectTimeout):
            await collector.fetch_with_retry(
                client, "https://example.com", timeout=5, max_retries=2
            )


# ── Test collect_city (dual-write orchestration) ───────────────────────


class TestCollectCity:
    @pytest.mark.asyncio
    async def test_collect_city_dual_write(self):
        """Verify the full fetch → parse → dedup → sqlite → redis → event flow."""
        collector = FakeCollector()

        # Mock dependencies
        client = AsyncMock(spec=httpx.AsyncClient)
        redis = AsyncMock(spec=aioredis.Redis)
        bus = AsyncMock(spec=EventBus)
        bus.publish = AsyncMock(return_value="msg-id")
        seen = set()

        # Patch get_db to return an in-memory SQLite
        mock_conn = MagicMock(spec=sqlite3.Connection)
        with patch("v2.collectors.base.get_db", return_value=mock_conn):
            rows, skipped = await collector.collect_city(client, redis, bus, "NYC", seen)

        assert rows == 1
        assert skipped == 0
        # SQLite written
        mock_conn.commit.assert_called_once()
        # Event published
        bus.publish.assert_called_once()
        call_args = bus.publish.call_args
        assert call_args[0][0] == "pm:stream:fake:NYC"
        assert call_args[0][1]["type"] == "fake_sync"
        assert call_args[0][1]["city"] == "NYC"

    @pytest.mark.asyncio
    async def test_collect_city_dedup_skips(self):
        """Second call for same city data should be skipped by fingerprint."""
        collector = FakeCollector()

        client = AsyncMock(spec=httpx.AsyncClient)
        redis = AsyncMock(spec=aioredis.Redis)
        bus = AsyncMock(spec=EventBus)
        bus.publish = AsyncMock(return_value="msg-id")
        seen = set()

        mock_conn = MagicMock(spec=sqlite3.Connection)
        with patch("v2.collectors.base.get_db", return_value=mock_conn):
            rows1, skip1 = await collector.collect_city(client, redis, bus, "NYC", seen)
            rows2, skip2 = await collector.collect_city(client, redis, bus, "NYC", seen)

        assert rows1 == 1
        assert skip1 == 0
        assert rows2 == 0
        assert skip2 == 1
        # Event published only once (first call)
        assert bus.publish.call_count == 1


# ── Test run_cycle ─────────────────────────────────────────────────────


class TestRunCycle:
    @pytest.mark.asyncio
    async def test_run_cycle_collects_all_cities(self):
        """run_cycle should attempt all cities from config."""
        collector = FakeCollector()

        # Override get_cities to return a small set
        collector.get_cities = lambda: {"NYC": {}, "Chicago": {}, "London": {}}

        redis = AsyncMock(spec=aioredis.Redis)
        bus = AsyncMock(spec=EventBus)
        bus.publish = AsyncMock(return_value="msg-id")

        mock_conn = MagicMock(spec=sqlite3.Connection)
        with (
            patch("v2.collectors.base.get_db", return_value=mock_conn),
            patch("v2.collectors.base.log_collection"),
        ):
            result = await collector.run_cycle(redis, bus)

        assert result.collector == "fake"
        assert result.cities_attempted == 3
        assert result.cities_succeeded == 3
        assert result.rows_inserted == 3
        assert result.ok is True

    @pytest.mark.asyncio
    async def test_run_cycle_handles_partial_failure(self):
        """If one city fails, others should still succeed."""
        collector = FakeCollector()
        collector.get_cities = lambda: {"NYC": {}, "BadCity": {}}

        # Make fetch fail for BadCity
        original_fetch = collector.fetch

        async def failing_fetch(client, city, **kwargs):
            if city == "BadCity":
                raise httpx.ConnectTimeout("timeout")
            return await original_fetch(client, city, **kwargs)

        collector.fetch = failing_fetch

        redis = AsyncMock(spec=aioredis.Redis)
        bus = AsyncMock(spec=EventBus)
        bus.publish = AsyncMock(return_value="msg-id")

        mock_conn = MagicMock(spec=sqlite3.Connection)
        with (
            patch("v2.collectors.base.get_db", return_value=mock_conn),
            patch("v2.collectors.base.log_collection"),
        ):
            result = await collector.run_cycle(redis, bus)

        assert result.cities_attempted == 2
        assert result.cities_succeeded == 1
        assert len(result.errors) == 1
        assert "BadCity" in result.errors[0]
        assert result.ok is True  # 1 success > 0, errors < attempted
