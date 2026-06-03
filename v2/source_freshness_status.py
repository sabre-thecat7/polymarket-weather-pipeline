from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

KEY_PREFIX = "pm:d0_source_collector_status"
DEFAULT_TTL_S = 172800
DEFAULT_WRITE_TIMEOUT_S = 1.0


def source_status_key(collector: str) -> str:
    safe = str(collector or "").strip().lower().replace(" ", "_")
    return f"{KEY_PREFIX}:{safe}"


def _to_redis_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


async def write_source_status(
    redis: Any,
    collector: str,
    *,
    now: datetime | None = None,
    status: str,
    fields: dict[str, Any] | None = None,
    ttl_s: int = DEFAULT_TTL_S,
    timeout_s: float = DEFAULT_WRITE_TIMEOUT_S,
) -> None:
    now = now or datetime.now(timezone.utc)
    mapping: dict[str, str] = {
        "collector": str(collector),
        "last_cycle_ts_utc": now.astimezone(timezone.utc).isoformat(),
        "status": str(status),
    }
    for key, value in (fields or {}).items():
        redis_value = _to_redis_value(value)
        if redis_value is not None:
            mapping[str(key)] = redis_value
    redis_key = source_status_key(collector)
    try:
        await asyncio.wait_for(redis.hset(redis_key, mapping=mapping), timeout=timeout_s)
        await asyncio.wait_for(redis.expire(redis_key, ttl_s), timeout=timeout_s)
    except TimeoutError:
        log.warning(
            "Timed out writing D0 source collector status for %s after %.2fs",
            collector,
            timeout_s,
        )
    except Exception as exc:
        log.warning("Could not write D0 source collector status for %s: %s", collector, exc)


async def read_source_status(redis: Any, collector: str) -> dict[str, str]:
    raw = await redis.hgetall(source_status_key(collector))
    out: dict[str, str] = {}
    for key, value in raw.items():
        decoded_key = key.decode() if isinstance(key, bytes) else str(key)
        decoded_value = value.decode() if isinstance(value, bytes) else str(value)
        out[decoded_key] = decoded_value
    return out
