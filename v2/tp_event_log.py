"""Persistence helpers for trailing-TP audit evidence."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone

from db_router import get_conn

log = logging.getLogger(__name__)

_CREATE_V2_TP_EVENTS = """
CREATE TABLE IF NOT EXISTS v2_tp_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    position_id INTEGER NOT NULL,
    order_id INTEGER,
    event_type TEXT NOT NULL,
    trigger_source TEXT NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,
    mode TEXT NOT NULL,
    exit_strategy TEXT,
    entry_price REAL NOT NULL,
    current_price REAL NOT NULL,
    current_yes_price REAL NOT NULL,
    activation_multiple REAL,
    activation_price REAL,
    pullback_pct REAL,
    take_pct REAL,
    peak_price REAL,
    order_status TEXT,
    exit_reason TEXT
)
"""

_CREATE_V2_TP_EVENT_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_v2_tp_events_position_ts ON v2_tp_events(position_id, ts)",
    "CREATE INDEX IF NOT EXISTS idx_v2_tp_events_order ON v2_tp_events(order_id)",
    "CREATE INDEX IF NOT EXISTS idx_v2_tp_events_event_type ON v2_tp_events(event_type)",
    "CREATE INDEX IF NOT EXISTS idx_v2_tp_events_market_date ON v2_tp_events(market_date)",
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_value(position, key: str, default=None):
    if position is None:
        return default
    try:
        value = position[key]
    except Exception:
        value = position.get(key, default) if isinstance(position, dict) else default
    return default if value is None else value


def ensure_tp_event_tables(conn=None):
    """Create trailing-TP event tables if needed."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(_CREATE_V2_TP_EVENTS)
        for idx in _CREATE_V2_TP_EVENT_INDEXES:
            conn.execute(idx)
        if owns_conn:
            conn.commit()
    finally:
        if owns_conn and conn:
            conn.close()


def record_tp_event(
    position,
    *,
    event_type: str,
    trigger_source: str,
    current_price: float,
    current_yes_price: float,
    peak_price: float | None,
    activation_multiple: float | None,
    pullback_pct: float | None,
    take_pct: float | None,
    order_id: int | None = None,
    order_status: str | None = None,
    exit_reason: str | None = None,
    ts: str | None = None,
    conn=None,
) -> bool:
    """Persist one TP event for later audit/reporting."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_tp_event_tables(conn)
        entry_price = float(_get_value(position, "entry_price", 0.0) or 0.0)
        activation_price = (
            entry_price * float(activation_multiple)
            if activation_multiple is not None
            else None
        )
        conn.execute(
            """INSERT INTO v2_tp_events (
                   ts, position_id, order_id, event_type, trigger_source,
                   city, market_date, bucket, side, mode, exit_strategy,
                   entry_price, current_price, current_yes_price,
                   activation_multiple, activation_price,
                   pullback_pct, take_pct, peak_price,
                   order_status, exit_reason
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                ts or _utc_now(),
                int(_get_value(position, "id", 0) or 0),
                order_id,
                event_type,
                trigger_source,
                str(_get_value(position, "city", "")),
                str(_get_value(position, "market_date", "")),
                str(_get_value(position, "bucket", "")),
                str(_get_value(position, "side", "")),
                str(_get_value(position, "mode", "")),
                str(_get_value(position, "exit_strategy", "")) or None,
                entry_price,
                float(current_price),
                float(current_yes_price),
                float(activation_multiple) if activation_multiple is not None else None,
                activation_price,
                float(pullback_pct) if pullback_pct is not None else None,
                float(take_pct) if take_pct is not None else None,
                float(peak_price) if peak_price is not None else None,
                order_status,
                exit_reason,
            ],
        )
        if owns_conn:
            conn.commit()
        return True
    except Exception:
        log.exception(
            "Failed to persist TP event %s for position %s",
            event_type,
            _get_value(position, "id", "?"),
        )
        return False
    finally:
        if owns_conn and conn:
            conn.close()


def fetch_tp_events(
    *,
    position_id: int | None = None,
    order_id: int | None = None,
    event_type: str | None = None,
    market_date: str | None = None,
    mode: str | None = None,
    conn=None,
) -> list[dict]:
    """Fetch TP events for audit/reporting/tests."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_tp_event_tables(conn)
        conn.row_factory = sqlite3.Row
        where = []
        params: list = []
        if position_id is not None:
            where.append("position_id = ?")
            params.append(position_id)
        if order_id is not None:
            where.append("order_id = ?")
            params.append(order_id)
        if event_type is not None:
            where.append("event_type = ?")
            params.append(event_type)
        if market_date is not None:
            where.append("market_date = ?")
            params.append(market_date)
        if mode is not None:
            where.append("mode = ?")
            params.append(mode)

        query = "SELECT * FROM v2_tp_events"
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY id"
        return [dict(row) for row in conn.execute(query, params).fetchall()]
    except Exception:
        log.exception("Failed to fetch TP events")
        return []
    finally:
        if owns_conn and conn:
            conn.close()