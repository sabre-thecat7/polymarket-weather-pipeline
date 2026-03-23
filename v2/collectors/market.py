"""Async market snapshot collector for V2 (#26).

Fetches active Polymarket temperature bucket prices via Gamma API.
Dual-writes to SQLite (market_snapshots) + Redis (pm:market:{city}:{date}).
Uses full-response fingerprint (all fields matter for market data).
"""

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

import httpx
import redis.asyncio as aioredis

import config as app_cfg
from utils import parse_float
from v2 import config as v2cfg
from v2.collectors.base import AsyncCollector, CollectionResult, ParsedRecord

log = logging.getLogger(__name__)

TITLE_PATTERN = re.compile(r"highest temperature in (.+?) on (.+)\?", re.IGNORECASE)
BUCKET_RANGE = re.compile(r"([\d.]+)\s*[-–]\s*([\d.]+)")
BUCKET_BELOW = re.compile(r"([\d.]+)\s*°?\s*[CF]?\s*or\s+below", re.IGNORECASE)
BUCKET_ABOVE = re.compile(r"([\d.]+)\s*°?\s*[CF]?\s*or\s+(?:higher|above)", re.IGNORECASE)

WEATHER_TAG_ID = 84
MAX_PAGES = 10


def _bounded_price(val):
    """Parse a price value, returning None if outside [0, 1]."""
    try:
        p = float(val)
    except (ValueError, TypeError):
        return None
    if p < 0 or p > 1:
        return None
    return p


def _parse_bucket_mid(question):
    """Extract midpoint temperature from bucket label."""
    match = BUCKET_RANGE.search(question)
    if match:
        lo = float(match.group(1))
        hi = float(match.group(2))
        return round((lo + hi) / 2, 1)
    match = BUCKET_BELOW.search(question)
    if match:
        return float(match.group(1))
    match = BUCKET_ABOVE.search(question)
    if match:
        return float(match.group(1))
    return None


def _parse_event_meta(event):
    """Extract city and market_date from event title."""
    title = event.get("title", "")
    match = TITLE_PATTERN.search(title)
    if not match:
        return None, None

    city = match.group(1).strip()
    date_str = match.group(2).strip()

    now = datetime.now(timezone.utc)
    try:
        dt = datetime.strptime(f"{date_str} {now.year}", "%B %d %Y")
        if (now.month - dt.month) > 6:
            dt = dt.replace(year=now.year + 1)
        market_date = dt.strftime("%Y-%m-%d")
    except ValueError:
        end_date = event.get("endDate", "")
        market_date = end_date[:10] if end_date else None

    return city, market_date


def _determine_lifecycle(market_date):
    """Determine D-2+, D-1, D-0, or RESOLVED based on current date."""
    if not market_date:
        return None
    try:
        md = datetime.strptime(market_date, "%Y-%m-%d").date()
    except ValueError:
        return None
    today = datetime.now(timezone.utc).date()
    delta = (md - today).days
    if delta >= 2:
        return "D-2+"
    elif delta == 1:
        return "D-1"
    elif delta == 0:
        return "D-0"
    else:
        return "RESOLVED"


class AsyncMarketCollector(AsyncCollector):
    """Async market snapshot collector.

    Fetches all active temperature events from Gamma API, parses bucket
    prices, and dual-writes to SQLite + Redis. Uses full-response
    fingerprint since all market fields are meaningful.
    """

    @property
    def name(self) -> str:
        return "market"

    def get_cities(self) -> dict[str, dict]:
        """Market collector discovers cities from API, not config.

        Override to return empty dict — collect_city is not used.
        Markets are fetched in bulk via run_cycle override.
        """
        from config import CITIES

        return CITIES

    async def fetch(self, client: httpx.AsyncClient, city: str, **kwargs) -> Any:
        """Not used — market collector fetches all events in bulk."""
        raise NotImplementedError("Use run_cycle directly")

    async def _fetch_all_events(self, client: httpx.AsyncClient) -> list[dict]:
        """Discover active temperature events via Weather tag."""
        events = []
        offset = 0
        limit = 50

        for _ in range(MAX_PAGES):
            resp = await self.fetch_with_retry(
                client,
                f"{app_cfg.GAMMA_API}/events",
                params={
                    "tag_id": WEATHER_TAG_ID,
                    "active": "true",
                    "closed": "false",
                    "limit": limit,
                    "offset": offset,
                },
                timeout=30,
            )
            batch = resp.json()
            if not batch:
                break

            for event in batch:
                title = event.get("title", "")
                if TITLE_PATTERN.search(title):
                    events.append(event)

            if len(batch) < limit:
                break
            offset += limit

        return events

    def parse(self, city: str, raw_data: Any, fetch_ts: str) -> list[ParsedRecord]:
        """Parse a single event's markets into ParsedRecords."""
        event = raw_data
        event_city, market_date = _parse_event_meta(event)
        if not event_city:
            return []

        lifecycle = _determine_lifecycle(market_date)
        markets = event.get("markets", [])
        records = []

        for mkt in markets:
            question = mkt.get("question", mkt.get("groupItemTitle", ""))
            bucket_mid = _parse_bucket_mid(question)

            prices_raw = mkt.get("outcomePrices", "")
            if isinstance(prices_raw, str):
                try:
                    prices = json.loads(prices_raw)
                except (json.JSONDecodeError, TypeError):
                    prices = []
            else:
                prices = prices_raw or []

            yes_price = _bounded_price(prices[0]) if len(prices) > 0 else None
            no_price = _bounded_price(prices[1]) if len(prices) > 1 else None

            volume = parse_float(mkt.get("volume"))
            condition_id = mkt.get("conditionId", mkt.get("condition_id"))
            clob_tokens = mkt.get("clobTokenIds", "")
            if isinstance(clob_tokens, str):
                try:
                    clob_tokens = json.loads(clob_tokens)
                except (json.JSONDecodeError, TypeError):
                    clob_tokens = []
            clob_token_yes = clob_tokens[0] if clob_tokens else None
            clob_token_no = clob_tokens[1] if len(clob_tokens) > 1 else None

            # Full-response fingerprint for market data (all fields matter)
            fields = {
                "city": event_city,
                "market_date": market_date,
                "bucket_label": question,
                "yes_price": yes_price,
                "no_price": no_price,
            }
            meta = {
                "fetch_ts": fetch_ts,
                "bucket_mid_f": bucket_mid,
                "volume": volume,
                "condition_id": condition_id,
                "clob_token_yes": clob_token_yes,
                "clob_token_no": clob_token_no,
                "lifecycle": lifecycle,
                "is_favorite": 0,
            }
            records.append(ParsedRecord(fields=fields, meta=meta))

        # Mark highest-priced bucket as favorite
        if records:
            max_idx = max(
                range(len(records)),
                key=lambda i: records[i].fields.get("yes_price") or 0,
            )
            records[max_idx].meta["is_favorite"] = 1

        return records

    def store_sqlite(self, conn: sqlite3.Connection, records: list[ParsedRecord]) -> int:
        """Write market snapshot records to market_snapshots table."""
        rows = []
        for rec in records:
            f = rec.fields
            m = rec.meta
            rows.append(
                (
                    m["fetch_ts"],
                    f["city"],
                    f["market_date"],
                    f["bucket_label"],
                    m["bucket_mid_f"],
                    f["yes_price"],
                    f["no_price"],
                    m["volume"],
                    m["condition_id"],
                    m["clob_token_yes"],
                    m["lifecycle"],
                    m["is_favorite"],
                    m["clob_token_no"],
                )
            )
        if not rows:
            return 0
        cur = conn.executemany(
            "INSERT OR IGNORE INTO market_snapshots "
            "(fetch_ts, city, market_date, bucket_label, bucket_mid_f, yes_price, "
            "no_price, volume, condition_id, clob_token_yes, lifecycle, is_favorite, "
            "clob_token_no) "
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
        """Update Redis market cache with latest prices + token IDs per city/date/bucket."""
        by_date: dict[str, dict[str, str]] = {}
        tokens_by_date: dict[str, dict[str, str]] = {}

        for rec in records:
            market_date = rec.fields["market_date"]
            bucket = rec.fields["bucket_label"]
            yes_price = rec.fields.get("yes_price")
            if yes_price is not None:
                if market_date not in by_date:
                    by_date[market_date] = {}
                    tokens_by_date[market_date] = {}
                by_date[market_date][bucket] = str(yes_price)

                # Store token IDs: "condition_id|clob_token_yes|clob_token_no"
                # Token IDs are in rec.meta (not rec.fields)
                cond = rec.meta.get("condition_id", "")
                tok_yes = rec.meta.get("clob_token_yes", "")
                tok_no = rec.meta.get("clob_token_no", "")
                if cond:
                    tokens_by_date[market_date][bucket] = f"{cond}|{tok_yes}|{tok_no}"

        for market_date, buckets in by_date.items():
            key = v2cfg.KEY_MARKET.format(city=city, date=market_date)
            await redis.hset(key, mapping=buckets)
            await redis.expire(key, v2cfg.TTL_MARKET)

            # Write token IDs hash
            tokens = tokens_by_date.get(market_date, {})
            if tokens:
                tok_key = v2cfg.KEY_TOKENS.format(city=city, date=market_date)
                await redis.hset(tok_key, mapping=tokens)
                await redis.expire(tok_key, v2cfg.TTL_MARKET)

    def stream_key(self, city: str) -> str:
        return v2cfg.STREAM_MARKET.format(city=city, date="*")

    async def run_cycle(
        self,
        redis: aioredis.Redis,
        bus,
        **kwargs,
    ) -> CollectionResult:
        """Override run_cycle — market collector fetches all events in bulk,
        not per-city. Parses and dual-writes per event.
        """
        import time as _time

        from collectors.db import get_db, log_collection

        start = _time.monotonic()
        result = CollectionResult(collector=self.name)
        fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        seen: set[str] = set()

        async with httpx.AsyncClient(
            headers={"User-Agent": "polymarket-weather-v2/1.0"},
            follow_redirects=True,
        ) as client:
            try:
                events = await self._fetch_all_events(client)
                result.cities_attempted = len(events)
            except Exception as e:
                result.errors.append(f"fetch_events: {e}")
                log.error("Market fetch failed: %s", e)
                return result

            for event in events:
                try:
                    records = self.parse("", event, fetch_ts)
                    if not records:
                        continue

                    new_records = self.dedup(records, seen)
                    skipped = len(records) - len(new_records)
                    result.rows_skipped += skipped

                    if not new_records:
                        result.cities_succeeded += 1
                        continue

                    city = new_records[0].fields["city"]

                    conn = get_db()
                    try:
                        rows = self.store_sqlite(conn, new_records)
                        conn.commit()
                    finally:
                        conn.close()

                    result.rows_inserted += rows
                    await self.store_redis(redis, city, new_records)

                    market_date = new_records[0].fields.get("market_date", "")
                    stream = v2cfg.STREAM_MARKET.format(city=city, date=market_date)
                    await bus.publish(
                        stream,
                        {
                            "type": "market_sync",
                            "city": city,
                            "market_date": market_date,
                            "rows": str(rows),
                            "ts": fetch_ts,
                        },
                    )
                    result.cities_succeeded += 1

                except Exception as e:
                    title = event.get("title", "?")
                    result.errors.append(f"{title}: {e}")
                    log.warning("Market event error: %s: %s", title, e)

        result.duration_s = _time.monotonic() - start
        status = "ok" if result.ok else "error"
        msg = f"{result.cities_succeeded}/{result.cities_attempted} events, {result.rows_inserted} rows"
        if result.errors:
            msg += f", {len(result.errors)} errors"
        log_collection(self.name, status, msg, result.rows_inserted)
        log.info("%s: cycle complete in %.1fs — %s", self.name, result.duration_s, msg)
        return result
