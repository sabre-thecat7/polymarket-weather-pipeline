"""Async collector base class for V2 (#26).

All V2 collectors extend this base to get:
- Async HTTP with retry/backoff (httpx async)
- Parsed-field fingerprint dedup (SHA256 of data fields, not metadata)
- Dual-write: SQLite (durable) → Redis (cache) → Redis Stream (event)
- Structured error logging to collector_log
"""

import asyncio
import hashlib
import json
import logging
import sqlite3
import time as _time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx
import redis.asyncio as aioredis

from collectors.db import get_db, log_collection
from v2.event_bus import EventBus

log = logging.getLogger(__name__)


@dataclass
class CollectionResult:
    """Result of a single collection cycle."""

    collector: str
    cities_attempted: int = 0
    cities_succeeded: int = 0
    rows_inserted: int = 0
    rows_skipped: int = 0  # fingerprint dedup
    errors: list[str] = field(default_factory=list)
    duration_s: float = 0.0

    @property
    def ok(self) -> bool:
        """True if at least one city succeeded and errors < total."""
        return self.cities_succeeded > 0 and len(self.errors) < self.cities_attempted


@dataclass
class ParsedRecord:
    """A single parsed record ready for dual-write.

    Subclasses populate `fields` with the data columns that matter
    for fingerprinting and storage. `meta` holds non-fingerprinted
    metadata (fetch_ts, raw_response_id, etc.).
    """

    fields: dict[str, Any]
    meta: dict[str, Any] = field(default_factory=dict)

    def fingerprint(self) -> str:
        """SHA256 of sorted field values (not metadata)."""
        canonical = json.dumps(self.fields, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()


class AsyncCollector(ABC):
    """Base class for all V2 async collectors.

    Subclasses must implement:
        name         — collector name for logging (e.g., "forecast", "station")
        fetch()      — async HTTP fetch for one city, returns raw response data
        parse()      — parse raw response into list of ParsedRecord
        store_sqlite() — write records to SQLite, return rows inserted
        store_redis()  — write records to Redis cache
        stream_key()   — Redis Stream key for event publishing
    """

    # --- Abstract interface (subclasses implement) ---

    @property
    @abstractmethod
    def name(self) -> str:
        """Collector name for logging and collector_log table."""
        pass

    @abstractmethod
    async def fetch(self, client: httpx.AsyncClient, city: str, **kwargs) -> Any:
        """Fetch data for one city. Returns raw API response data."""
        pass

    @abstractmethod
    def parse(self, city: str, raw_data: Any, fetch_ts: str) -> list[ParsedRecord]:
        """Parse raw API response into a list of records."""
        pass

    @abstractmethod
    def store_sqlite(self, conn: sqlite3.Connection, records: list[ParsedRecord]) -> int:
        """Write records to SQLite. Returns number of rows inserted."""
        pass

    @abstractmethod
    async def store_redis(
        self, redis: aioredis.Redis, city: str, records: list[ParsedRecord]
    ) -> None:
        """Write records to Redis cache (latest values only)."""
        pass

    @abstractmethod
    def stream_key(self, city: str) -> str:
        """Return the Redis Stream key for event publishing."""
        pass

    # --- Concrete methods (shared by all collectors) ---

    def get_cities(self) -> dict[str, dict]:
        """Return cities to collect for. Default: all from config."""
        from config import CITIES

        return CITIES

    async def fetch_with_retry(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        params: dict | None = None,
        timeout: float = 30,
        max_retries: int = 3,
    ) -> httpx.Response:
        """Async HTTP GET with exponential backoff on 429/5xx/connection errors."""
        # Attach Open-Meteo API key if configured and URL is Open-Meteo
        if params is not None and "open-meteo.com" in url:
            from config import OPEN_METEO_API_KEY

            if OPEN_METEO_API_KEY:
                params = {**params, "apikey": OPEN_METEO_API_KEY}

        last_exc = None
        for attempt in range(max_retries):
            try:
                resp = await client.get(url, params=params, timeout=timeout)
            except (httpx.TransportError, OSError) as e:
                last_exc = e
                if attempt < max_retries - 1:
                    wait = 2 ** (attempt + 1)
                    log.warning(
                        "%s: connection error on %s (attempt %d): %s, retrying in %ds...",
                        self.name,
                        url,
                        attempt + 1,
                        type(e).__name__,
                        wait,
                    )
                    await asyncio.sleep(wait)
                    continue
                raise

            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt < max_retries - 1:
                    wait = 2**attempt
                    log.warning(
                        "%s: HTTP %d from %s, retrying in %ds...",
                        self.name,
                        resp.status_code,
                        url,
                        wait,
                    )
                    await asyncio.sleep(wait)
                    continue
            resp.raise_for_status()
            return resp

        if last_exc:
            raise last_exc
        raise httpx.HTTPStatusError(
            f"Failed after {max_retries} retries",
            request=resp.request,
            response=resp,
        )

    def dedup(self, records: list[ParsedRecord], seen: set[str]) -> list[ParsedRecord]:
        """Filter out records whose fingerprint is already in `seen`.

        Updates `seen` in place with new fingerprints.
        Returns only the new (unseen) records.
        """
        new_records = []
        for rec in records:
            fp = rec.fingerprint()
            if fp not in seen:
                seen.add(fp)
                new_records.append(rec)
        return new_records

    async def collect_city(
        self,
        client: httpx.AsyncClient,
        redis: aioredis.Redis,
        bus: EventBus,
        city: str,
        seen: set[str],
        **kwargs,
    ) -> tuple[int, int]:
        """Collect data for a single city. Returns (rows_inserted, rows_skipped)."""
        fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1. Fetch
        raw_data = await self.fetch(client, city, **kwargs)

        # 2. Parse
        records = self.parse(city, raw_data, fetch_ts)
        if not records:
            return 0, 0

        # 3. Fingerprint dedup
        new_records = self.dedup(records, seen)
        skipped = len(records) - len(new_records)
        if not new_records:
            return 0, skipped

        # 4. Store SQLite (durable first)
        conn = get_db()
        try:
            rows = self.store_sqlite(conn, new_records)
            conn.commit()
        finally:
            conn.close()

        # 5. Store Redis (cache)
        await self.store_redis(redis, city, new_records)

        # 6. Publish event
        stream = self.stream_key(city)
        await bus.publish(
            stream,
            {
                "type": f"{self.name}_sync",
                "city": city,
                "rows": str(rows),
                "ts": fetch_ts,
            },
        )

        return rows, skipped

    async def run_cycle(
        self,
        redis: aioredis.Redis,
        bus: EventBus,
        **kwargs,
    ) -> CollectionResult:
        """Run one full collection cycle across all cities.

        Creates a shared httpx.AsyncClient for connection pooling.
        Collects cities concurrently with a semaphore to limit parallelism.
        """
        start = _time.monotonic()
        cities = self.get_cities()
        result = CollectionResult(collector=self.name, cities_attempted=len(cities))
        seen: set[str] = set()
        sem = asyncio.Semaphore(2)  # max 2 concurrent city fetches (Open-Meteo free tier)
        _batch_delay = 2.0  # seconds between semaphore releases

        async def _collect_one(city: str) -> None:
            async with sem:
                try:
                    rows, skipped = await self.collect_city(
                        client, redis, bus, city, seen, **kwargs
                    )
                    result.rows_inserted += rows
                    result.rows_skipped += skipped
                    result.cities_succeeded += 1
                except Exception as e:
                    msg = f"{city}: {type(e).__name__}: {e}"
                    result.errors.append(msg)
                    log.warning("%s: %s", self.name, msg)
                finally:
                    await asyncio.sleep(_batch_delay)

        async with httpx.AsyncClient(
            headers={"User-Agent": "polymarket-weather-v2/1.0"},
            follow_redirects=True,
        ) as client:
            tasks = [_collect_one(city) for city in cities]
            await asyncio.gather(*tasks)

        result.duration_s = _time.monotonic() - start

        # Log to collector_log
        status = "ok" if result.ok else "error"
        message = (
            f"{result.cities_succeeded}/{result.cities_attempted} cities, "
            f"{result.rows_inserted} rows, {result.rows_skipped} skipped"
        )
        if result.errors:
            message += f", {len(result.errors)} errors"
        log_collection(self.name, status, message, result.rows_inserted)

        log.info(
            "%s: cycle complete in %.1fs — %s",
            self.name,
            result.duration_s,
            message,
        )

        return result
