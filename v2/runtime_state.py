"""Shared persisted runtime flags and counters for V2 restarts."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from db_router import get_conn

log = logging.getLogger(__name__)

HASH_RECOVERY_DISABLED_KEY = "hash_recovery_disabled"

_CREATE_RUNTIME_STATE = """
CREATE TABLE IF NOT EXISTS v2_runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_runtime_state_table(conn=None):
    """Create the runtime state table if needed."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(_CREATE_RUNTIME_STATE)
        if owns_conn:
            conn.commit()
    finally:
        if owns_conn and conn:
            conn.close()


def get_state_value(key: str, default=None, *, conn=None):
    """Read a persisted runtime value."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_runtime_state_table(conn)
        row = conn.execute("SELECT value FROM v2_runtime_state WHERE key = ?", [key]).fetchone()
        return row[0] if row else default
    except Exception:
        log.exception("Failed to read runtime state '%s'", key)
        return default
    finally:
        if owns_conn and conn:
            conn.close()


def set_state_value(key: str, value: str, *, conn=None) -> bool:
    """Persist a runtime value. Returns True on success."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_runtime_state_table(conn)
        conn.execute(
            """INSERT INTO v2_runtime_state (key, value, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET
                   value = excluded.value,
                   updated_at = excluded.updated_at""",
            [key, value, _now_iso()],
        )
        if owns_conn:
            conn.commit()
        return True
    except Exception:
        log.exception("Failed to persist runtime state '%s'", key)
        return False
    finally:
        if owns_conn and conn:
            conn.close()


def get_bool(
    key: str,
    default: bool = False,
    *,
    conn=None,
    fail_closed_on_error: bool = False,
) -> bool:
    """Read a boolean runtime value."""
    try:
        raw = get_state_value(key, default=None, conn=conn)
        if raw is None:
            return default
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}
    except Exception:
        log.exception("Failed to parse runtime bool '%s'", key)
        if fail_closed_on_error:
            return True
        return default


def set_bool(key: str, value: bool, *, conn=None) -> bool:
    """Persist a boolean runtime value."""
    return set_state_value(key, "1" if value else "0", conn=conn)


def get_int(key: str, default: int = 0, *, conn=None) -> int:
    """Read an integer runtime value."""
    try:
        raw = get_state_value(key, default=None, conn=conn)
        if raw is None:
            return default
        return int(raw)
    except Exception:
        log.exception("Failed to parse runtime integer '%s'", key)
        return default


def set_int(key: str, value: int, *, conn=None) -> bool:
    """Persist an integer runtime value."""
    return set_state_value(key, str(int(value)), conn=conn)
