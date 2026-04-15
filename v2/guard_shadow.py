"""Persistence helpers for running-max guard shadow evidence."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone

from db_router import get_conn

log = logging.getLogger(__name__)

_CREATE_GUARD_SHADOW_EVENTS = """
CREATE TABLE IF NOT EXISTS guard_shadow_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    position_id INTEGER NOT NULL UNIQUE,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    entry_price REAL NOT NULL,
    running_max REAL NOT NULL,
    local_hour INTEGER NOT NULL,
    p_hit REAL NOT NULL,
    exit_ev REAL NOT NULL,
    hold_ev REAL NOT NULL,
    margin REAL NOT NULL,
    yes_best_bid REAL NOT NULL,
    yes_best_ask REAL NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL
)
"""

_CREATE_GUARD_SHADOW_COUNTERS = """
CREATE TABLE IF NOT EXISTS guard_shadow_counters (
    counter_date TEXT PRIMARY KEY,
    guard_checks INTEGER NOT NULL DEFAULT 0,
    guard_fires INTEGER NOT NULL DEFAULT 0,
    guard_exits INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
"""

_CREATE_GUARD_SHADOW_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_guard_shadow_events_market_date ON guard_shadow_events(market_date)",
    "CREATE INDEX IF NOT EXISTS idx_guard_shadow_events_city ON guard_shadow_events(city)",
    "CREATE INDEX IF NOT EXISTS idx_guard_shadow_events_ts ON guard_shadow_events(ts)",
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _counter_date_default() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def ensure_guard_shadow_tables(conn=None):
    """Create guard shadow persistence tables if needed."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(_CREATE_GUARD_SHADOW_EVENTS)
        conn.execute(_CREATE_GUARD_SHADOW_COUNTERS)
        for idx in _CREATE_GUARD_SHADOW_INDEXES:
            conn.execute(idx)
        if owns_conn:
            conn.commit()
    finally:
        if owns_conn and conn:
            conn.close()


def load_guard_shadow_counters(counter_date: str | None = None, *, conn=None) -> dict[str, int]:
    """Load persisted guard shadow counters for a date."""
    counter_date = counter_date or _counter_date_default()
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_guard_shadow_tables(conn)
        row = conn.execute(
            "SELECT guard_checks, guard_fires, guard_exits FROM guard_shadow_counters WHERE counter_date = ?",
            [counter_date],
        ).fetchone()
        if not row:
            return {"guard_checks": 0, "guard_fires": 0, "guard_exits": 0}
        return {
            "guard_checks": int(row[0]),
            "guard_fires": int(row[1]),
            "guard_exits": int(row[2]),
        }
    except Exception:
        log.exception("Failed to load guard shadow counters for %s", counter_date)
        return {"guard_checks": 0, "guard_fires": 0, "guard_exits": 0}
    finally:
        if owns_conn and conn:
            conn.close()


def checkpoint_guard_shadow_counters(
    counters: dict[str, int],
    counter_date: str | None = None,
    *,
    conn=None,
) -> bool:
    """Persist cumulative guard shadow counters for restart-safe stats."""
    counter_date = counter_date or _counter_date_default()
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_guard_shadow_tables(conn)
        conn.execute(
            """INSERT INTO guard_shadow_counters (
                   counter_date, guard_checks, guard_fires, guard_exits, updated_at
               ) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(counter_date) DO UPDATE SET
                   guard_checks = excluded.guard_checks,
                   guard_fires = excluded.guard_fires,
                   guard_exits = excluded.guard_exits,
                   updated_at = excluded.updated_at""",
            [
                counter_date,
                int(counters.get("guard_checks", 0)),
                int(counters.get("guard_fires", 0)),
                int(counters.get("guard_exits", 0)),
                _utc_now(),
            ],
        )
        if owns_conn:
            conn.commit()
        return True
    except Exception:
        log.exception("Failed to checkpoint guard shadow counters for %s", counter_date)
        return False
    finally:
        if owns_conn and conn:
            conn.close()


def load_guard_shadow_position_ids(*, conn=None) -> set[int]:
    """Load positions that already emitted a frozen guard shadow decision."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_guard_shadow_tables(conn)
        rows = conn.execute("SELECT position_id FROM guard_shadow_events").fetchall()
        return {int(row[0]) for row in rows}
    except Exception:
        log.exception("Failed to load frozen guard shadow position ids")
        return set()
    finally:
        if owns_conn and conn:
            conn.close()


def record_guard_shadow_fire(
    guard: dict,
    *,
    yes_best_bid: float,
    yes_best_ask: float,
    mode: str = "shadow",
    conn=None,
) -> bool:
    """Persist the first guard fire per position as replayable evidence."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_guard_shadow_tables(conn)
        inserted = conn.execute(
            """INSERT OR IGNORE INTO guard_shadow_events (
                   ts, position_id, city, market_date, bucket, entry_price,
                   running_max, local_hour, p_hit, exit_ev, hold_ev, margin,
                   yes_best_bid, yes_best_ask, mode, status
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                _utc_now(),
                int(guard["position_id"]),
                guard["city"],
                guard["market_date"],
                guard["bucket"],
                float(guard["entry_price"]),
                float(guard["running_max"]),
                int(guard["local_hour"]),
                float(guard["p_hit"]),
                float(guard["exit_ev"]),
                float(guard["hold_ev"]),
                float(guard["margin"]),
                float(yes_best_bid),
                float(yes_best_ask),
                mode,
                "shadow_fire" if mode == "shadow" else "live_fire",
            ],
        ).rowcount
        if owns_conn:
            conn.commit()
        return inserted > 0
    except Exception:
        log.exception(
            "Failed to persist guard shadow fire for position %s",
            guard.get("position_id", "?"),
        )
        return False
    finally:
        if owns_conn and conn:
            conn.close()


def fetch_guard_shadow_events(
    *,
    city: str | None = None,
    market_date: str | None = None,
    since_ts: str | None = None,
    conn=None,
) -> list[dict]:
    """Fetch guard shadow evidence rows for export/reporting."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_guard_shadow_tables(conn)
        conn.row_factory = sqlite3.Row
        where = []
        params: list = []
        if city:
            where.append("city = ?")
            params.append(city)
        if market_date:
            where.append("market_date = ?")
            params.append(market_date)
        if since_ts:
            where.append("ts >= ?")
            params.append(since_ts)

        query = "SELECT * FROM guard_shadow_events"
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY ts"
        return [dict(row) for row in conn.execute(query, params).fetchall()]
    except Exception:
        log.exception("Failed to fetch guard shadow events")
        return []
    finally:
        if owns_conn and conn:
            conn.close()
