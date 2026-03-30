"""BBO (Best Bid/Offer) history logger (#74).

Persists WebSocket price updates to SQLite for historical spread analysis.
Samples at configurable intervals to avoid flooding the DB with sub-second
ticks (~100K+ ticks/day → sampled to ~5K rows/day).

Design:
  - Called from clob_ws.py on every price change (same path as ExitMonitor)
  - In-memory buffer with per-token last-write timestamp
  - Flushes to SQLite in batches (every 30s or 100 rows)
  - Keeps 14 days of history (archival handled by db_maintenance)

Schema: bbo_history(token_id, ts, best_bid, best_ask, mid, spread, city, bucket, side)
  - token_id: CLOB token (YES side) — maps to position via v2_orders.clob_token_id
  - city + bucket + side: denormalized from Redis pm:tokens for fast queries
  - Indexed on (city, ts) for per-city spread analysis
"""

import asyncio
import logging
import sqlite3
import time
from collections import deque
from datetime import datetime, timezone

import config

log = logging.getLogger(__name__)

# Sampling: write at most once per MIN_INTERVAL_S per token,
# OR immediately if price moved >= MIN_DELTA from last write
MIN_INTERVAL_S = 30  # one row per token per 30s at most
MIN_DELTA = 0.01  # write immediately if bid or ask moved >= 1¢
FLUSH_INTERVAL_S = 30  # batch-write to SQLite every 30s
FLUSH_BATCH_SIZE = 100  # or when buffer hits this size

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS bbo_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    best_bid REAL NOT NULL,
    best_ask REAL NOT NULL,
    mid REAL,
    spread REAL,
    city TEXT,
    bucket TEXT,
    side TEXT
);
"""
_CREATE_INDEX = """
CREATE INDEX IF NOT EXISTS idx_bbo_city_ts ON bbo_history(city, ts);
"""
_CREATE_INDEX2 = """
CREATE INDEX IF NOT EXISTS idx_bbo_token_ts ON bbo_history(token_id, ts);
"""


class BboLogger:
    """Samples and persists WebSocket BBO data to SQLite.

    Lifecycle:
        1. clob_ws calls on_price_update(token_id, bid, ask) on every tick
        2. BboLogger checks sampling criteria (time + delta)
        3. Accepted rows buffered in memory
        4. Background task flushes buffer to SQLite every 30s
    """

    def __init__(self, token_map: dict[str, dict] | None = None):
        """
        Args:
            token_map: Optional {token_id: {city, bucket, side}} for denormalization.
                       If None, city/bucket/side columns are NULL (still queryable via JOIN).
        """
        self._buffer: deque = deque(maxlen=10_000)
        self._last_write: dict[str, tuple[float, float, float]] = {}  # token → (ts, bid, ask)
        self._token_map = token_map or {}
        self._running = True
        self._stats = {"received": 0, "sampled": 0, "flushed": 0, "errors": 0}
        self._ensure_table()

    def _ensure_table(self):
        """Create bbo_history table if not exists."""
        try:
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(_CREATE_TABLE)
            conn.execute(_CREATE_INDEX)
            conn.execute(_CREATE_INDEX2)
            conn.commit()
            conn.close()
        except Exception:
            log.exception("Failed to create bbo_history table")

    def update_token_map(self, token_map: dict[str, dict]):
        """Update the token → city/bucket/side mapping (called periodically)."""
        self._token_map = token_map

    def on_price_update(self, token_id: str, best_bid: float, best_ask: float):
        """Called from clob_ws on every price tick. Non-blocking.

        Checks sampling criteria and buffers if accepted.
        """
        self._stats["received"] += 1
        now = time.monotonic()

        # Check sampling criteria
        last = self._last_write.get(token_id)
        if last is not None:
            last_ts, last_bid, last_ask = last
            elapsed = now - last_ts
            delta = max(abs(best_bid - last_bid), abs(best_ask - last_ask))

            if elapsed < MIN_INTERVAL_S and delta < MIN_DELTA:
                return  # Skip — too soon and no significant change

        # Accept this sample
        self._last_write[token_id] = (now, best_bid, best_ask)
        self._stats["sampled"] += 1

        mid = round((best_bid + best_ask) / 2, 4) if best_bid > 0 and best_ask < 1 else None
        spread = round(best_ask - best_bid, 4)
        ts = datetime.now(timezone.utc).isoformat()

        # Denormalize city/bucket/side if available
        info = self._token_map.get(token_id, {})

        self._buffer.append(
            (
                token_id,
                ts,
                best_bid,
                best_ask,
                mid,
                spread,
                info.get("city"),
                info.get("bucket"),
                info.get("side"),
            )
        )

    async def run(self):
        """Background flush loop. Run as an asyncio task."""
        log.info(
            "BboLogger started: sample every %ds or %.0f¢ delta, flush every %ds",
            MIN_INTERVAL_S,
            MIN_DELTA * 100,
            FLUSH_INTERVAL_S,
        )
        while self._running:
            try:
                if len(self._buffer) >= FLUSH_BATCH_SIZE:
                    await asyncio.to_thread(self._flush)
                await asyncio.sleep(FLUSH_INTERVAL_S)
                if self._buffer:
                    await asyncio.to_thread(self._flush)
            except asyncio.CancelledError:
                # Final flush on shutdown
                if self._buffer:
                    self._flush()
                break
            except Exception:
                log.exception("BboLogger flush error")
                self._stats["errors"] += 1
                await asyncio.sleep(10)

        self._log_stats()

    def _flush(self):
        """Batch-write buffered rows to SQLite."""
        if not self._buffer:
            return

        rows = []
        while self._buffer:
            try:
                rows.append(self._buffer.popleft())
            except IndexError:
                break

        if not rows:
            return

        conn = None
        try:
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executemany(
                """INSERT INTO bbo_history
                   (token_id, ts, best_bid, best_ask, mid, spread, city, bucket, side)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
            conn.commit()
            self._stats["flushed"] += len(rows)
        except Exception:
            log.exception("BboLogger: SQLite write failed (%d rows lost)", len(rows))
            self._stats["errors"] += 1
        finally:
            if conn:
                conn.close()

    def stop(self):
        """Signal the logger to stop."""
        self._running = False

    def _log_stats(self):
        """Log cumulative stats."""
        s = self._stats
        ratio = s["sampled"] / s["received"] * 100 if s["received"] else 0
        log.info(
            "BboLogger stats: received=%d sampled=%d (%.1f%%) flushed=%d errors=%d",
            s["received"],
            s["sampled"],
            ratio,
            s["flushed"],
            s["errors"],
        )
