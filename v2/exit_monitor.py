"""Real-time exit monitoring driven by WebSocket price updates.

Subscribes to CLOB WebSocket price changes via callback. On each price
update, checks affected positions for trailing TP activation/pullback
and price resolution (≥97%). Replaces the 5-minute batch lifecycle check
as the primary exit path; the batch loop remains as a 60s fallback.

Architecture:
  WebSocket → on_price_update() → asyncio.Queue → _exit_worker() → SQLite

V1 simulation: TP 3x on gap positions = +$55K vs hold on 882 orders.
Real-time checks capture sub-minute pullbacks that 5-min polling misses.
"""

import asyncio
import inspect
import logging
import os
import sqlite3
import sys
from dataclasses import dataclass
from time import monotonic

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn
from v2.guard_shadow import (
    checkpoint_guard_shadow_counters,
    ensure_guard_shadow_tables,
    load_guard_shadow_counters,
    load_guard_shadow_position_ids,
    record_guard_shadow_fire,
)

log = logging.getLogger(__name__)

# Config
QUEUE_MAX_SIZE = 5000  # Bounded queue; drops oldest on overflow (raised from 1000 — audit fix)
INDEX_REFRESH_INTERVAL = 60  # Seconds between position index rebuilds
DEBOUNCE_INTERVAL = 5.0  # Min seconds between checks for same position
SPREAD_GUARD = 0.20  # Skip prices with bid-ask spread > 20¢
STATS_LOG_INTERVAL = 300  # Log stats every 5 min
GUARD_COUNTER_FLUSH_INTERVAL = 60  # Persist guard counters every minute

# ── Snapshot fallback (spec 2026-04-27) ───────────────────────────
# When a position's realtime WS update is stale > 10 min, run a parallel
# activation path using market_snapshots. For fixed-TP segments only, fallback
# may submit a SELL after a current executable book bid confirms the trigger.
# Snapshot price is a trigger hint, never the execution price.
SNAPSHOT_FALLBACK_STALE_THRESHOLD_S = 600  # 10 min
SNAPSHOT_FALLBACK_ENABLED = True  # kill switch for emergencies
SNAPSHOT_FALLBACK_TRIGGER_SOURCE = "snapshot_fallback"
SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S = 600  # don't use snapshots older than 10 min
LAST_RT_TS_REDIS_KEY = "pm:exit:last_rt_ts"  # Redis hash: token_id → monotonic ts str


def _is_stale_for_fallback(last_rt_ts: float | None, now_monotonic: float) -> bool:
    """True if the last realtime update for this token is stale beyond threshold.

    Defensive: missing timestamp (never seen) is treated as stale so a fresh
    position on a quiet token gets fallback coverage immediately. Clock skew
    (last_rt_ts > now) is treated as not stale to avoid spurious fallbacks.
    """
    if last_rt_ts is None:
        return True
    age = now_monotonic - last_rt_ts
    if age < 0:
        return False
    return age > SNAPSHOT_FALLBACK_STALE_THRESHOLD_S


def _tp_yes_reference_price_for_side(side: str, yes_best_bid: float, yes_best_ask: float) -> float:
    """Return the YES-book reference price used by PositionManager TP checks.

    PositionManager converts NO positions as ``1 - current_yes_price``. For a
    NO sell, the conservative executable proxy is therefore ``1 - YES ask``,
    not ``1 - YES bid``.
    """
    return yes_best_bid if str(side).upper() == "YES" else yes_best_ask


def _position_price_from_yes_snapshot(side: str, yes_price: float) -> float:
    """Convert a YES-book snapshot into the held token's price."""
    return float(yes_price) if str(side).upper() == "YES" else 1.0 - float(yes_price)


def _fallback_decide(position: dict, snapshot_price: float) -> dict:
    """Decide what fallback action to take for a position given a snapshot price.

    Pure function — no DB or network. Returns a dict with:
      action: 'activate' | 'update_peak' | 'skip'
      new_peak: float (when action != 'skip')
      skip_reason: str (when action == 'skip')

    Spec scope: live D0 XGB fixed-TP positions only, must have tp_activation set.
    """
    import math

    # Scope filters
    side = str(position.get("side") or "").upper()
    if side not in {"YES", "NO"}:
        return {"action": "skip", "skip_reason": "side_not_yes"}
    if position.get("mode") != "live":
        return {"action": "skip", "skip_reason": "mode_not_live"}
    if position.get("status") != "open":
        return {"action": "skip", "skip_reason": "status_not_open"}

    tp_activation = position.get("tp_activation")
    if tp_activation is None:
        return {"action": "skip", "skip_reason": "no_tp_activation"}

    entry = position.get("entry_price") or 0.0
    if entry <= 0:
        return {"action": "skip", "skip_reason": "invalid_entry_price"}

    # Price sanity
    if snapshot_price is None or math.isnan(snapshot_price) or snapshot_price <= 0:
        return {"action": "skip", "skip_reason": "invalid_snapshot_price"}
    current_price = _position_price_from_yes_snapshot(side, float(snapshot_price))
    if current_price <= 0:
        return {"action": "skip", "skip_reason": "invalid_snapshot_price"}

    activation_price = entry * tp_activation
    tp_activated = position.get("tp_activated", 0)
    trail_peak = position.get("trail_peak") or entry

    # State machine
    if tp_activated == 0 and current_price >= activation_price:
        return {"action": "activate", "new_peak": current_price}
    if tp_activated == 1 and current_price > trail_peak:
        return {"action": "update_peak", "new_peak": current_price}

    return {"action": "skip", "skip_reason": "no_state_change"}


def _query_open_fixed_tp_live_positions() -> list:
    """Sync SELECT of open live fixed-TP positions with tp_activation set.

    Acquires its own DB connection (must run inside the thread that uses it
    to satisfy SQLite's default check_same_thread=True). Run via asyncio.to_thread.
    """
    conn = None
    try:
        conn = get_conn("trading")
        position_columns = {
            row["name"] if hasattr(row, "keys") and "name" in row.keys() else row[1]
            for row in conn.execute("PRAGMA table_info(v2_positions)").fetchall()
        }
        order_id_select = "order_id" if "order_id" in position_columns else "NULL AS order_id"
        return conn.execute(
            f"""SELECT id, {order_id_select}, city, market_date, bucket, side, entry_price,
                      shares, tp_activation, tp_pullback, tp_take_pct, trail_peak,
                      tp_activated, status, mode, exit_strategy, clob_token_id
               FROM v2_positions
               WHERE status='open' AND mode='live' AND side IN ('YES', 'NO')
                 AND tp_activation IS NOT NULL"""
        ).fetchall()
    finally:
        if conn is not None:
            conn.close()


def _row_to_position_dict(row) -> dict:
    """Convert a v2_positions tuple row to the position dict shape used by _fallback_decide."""
    return {
        "id": row[0],
        "order_id": row[1],
        "city": row[2],
        "market_date": row[3],
        "bucket": row[4],
        "side": row[5],
        "entry_price": row[6],
        "shares": row[7],
        "tp_activation": row[8],
        "tp_pullback": row[9],
        "tp_take_pct": row[10],
        "trail_peak": row[11],
        "tp_activated": row[12],
        "status": row[13],
        "mode": row[14],
        "exit_strategy": row[15],
        "clob_token_id": row[16],
    }


def _query_open_yes_live_positions() -> list:
    """Backward-compatible alias for older tests/imports."""
    return _query_open_fixed_tp_live_positions()


def _apply_decision_sync(pos: dict, decision: dict, snapshot_price: float, new_peak: float) -> str:
    """Sync UPDATE+INSERT+COMMIT.

    Acquires its own DB connection (must run inside the thread that uses it
    to satisfy SQLite's default check_same_thread=True). Run via asyncio.to_thread.

    Returns: 'activated' | 'peak_updated' | 'noop' (raced with another writer).
    """
    now_iso = _now_iso()
    conn = None
    try:
        conn = get_conn("trading")
        if decision["action"] == "activate":
            cursor = conn.execute(
                "UPDATE v2_positions SET tp_activated=1, trail_peak=?, updated_at=? "
                "WHERE id=? AND status='open' AND tp_activated=0",
                (new_peak, now_iso, pos["id"]),
            )
            if cursor.rowcount == 0:
                return "noop"
            _insert_fallback_tp_event_with_ts(
                conn, pos, snapshot_price, new_peak, "activation", now_iso
            )
            conn.commit()
            return "activated"

        if decision["action"] == "update_peak":
            cursor = conn.execute(
                "UPDATE v2_positions SET trail_peak=?, updated_at=? "
                "WHERE id=? AND status='open' AND tp_activated=1 AND trail_peak < ?",
                (new_peak, now_iso, pos["id"], new_peak),
            )
            if cursor.rowcount == 0:
                return "noop"
            _insert_fallback_tp_event_with_ts(conn, pos, snapshot_price, new_peak, "peak", now_iso)
            conn.commit()
            return "peak_updated"

        return "noop"
    finally:
        if conn is not None:
            conn.close()


async def _snapshot_fallback_sweep_impl(
    last_rt_ts: dict[str, float],
    now_monotonic: float,
    get_snapshot_price,
    get_executable_exit_price=None,
    submit_exit_order=None,
) -> dict:
    """Pure-ish sweep implementation — DB calls off-threaded with their own connections.

    Returns dict with counts: activated, peaks, stale_count, exit_attempts,
    exit_orders, exit_blocked, errors. The real ExitMonitor wires this to a
    market_snapshots query and optional fixed-TP exit handlers. Each sync helper
    acquires its own connection so SQLite's default check_same_thread=True is
    satisfied.
    """
    import asyncio as _asyncio

    # Initial position query — off-thread (blocking SELECT, opens own conn)
    rows = await _asyncio.to_thread(_query_open_fixed_tp_live_positions)
    counts = {
        "activated": 0,
        "peaks": 0,
        "stale_count": 0,
        "exit_attempts": 0,
        "exit_orders": 0,
        "exit_blocked": 0,
        "errors": 0,
    }

    for row in rows:
        try:
            pos = _row_to_position_dict(row)
            token = pos["clob_token_id"]
            if not _is_stale_for_fallback(last_rt_ts.get(token), now_monotonic):
                continue
            counts["stale_count"] += 1

            snapshot_price = await get_snapshot_price(
                pos["city"], pos["market_date"], pos["bucket"]
            )
            if snapshot_price is None:
                log.debug(
                    "snapshot fallback: no snapshot for pos=%d city=%s bucket=%s",
                    pos["id"],
                    pos["city"],
                    pos["bucket"],
                )
                continue

            token_snapshot_price = _position_price_from_yes_snapshot(
                pos["side"],
                float(snapshot_price),
            )
            decision = _fallback_decide(pos, float(snapshot_price))
            if decision["action"] == "skip":
                if not (
                    decision.get("skip_reason") == "no_state_change"
                    and _fallback_fixed_tp_triggered(pos, float(snapshot_price))
                ):
                    log.debug(
                        "snapshot fallback skip: pos=%d reason=%s",
                        pos["id"],
                        decision["skip_reason"],
                    )
                    continue
                new_peak = max(
                    float(pos.get("trail_peak") or 0.0),
                    token_snapshot_price,
                )
                outcome = "noop"
                log.debug(
                    "snapshot fallback retry fixed TP exit: pos=%d reason=%s",
                    pos["id"],
                    decision["skip_reason"],
                )
            else:
                new_peak = decision["new_peak"]

                # Off-thread the UPDATE+INSERT+COMMIT block (opens own conn)
                outcome = await _asyncio.to_thread(
                    _apply_decision_sync, pos, decision, token_snapshot_price, new_peak
                )
                if outcome == "activated":
                    counts["activated"] += 1
                elif outcome == "peak_updated":
                    counts["peaks"] += 1

            should_check_exit = outcome in {"activated", "peak_updated"}
            exit_peak = float(new_peak)
            if (
                not should_check_exit
                and decision.get("skip_reason") == "no_state_change"
                and _fallback_fixed_tp_triggered(pos, float(snapshot_price))
            ):
                should_check_exit = True
                exit_peak = max(
                    float(pos.get("trail_peak") or 0.0),
                    token_snapshot_price,
                )

            if should_check_exit:
                status, _order_id = await _maybe_submit_fallback_fixed_tp_exit(
                    pos,
                    snapshot_price=token_snapshot_price,
                    peak_price=exit_peak,
                    get_executable_exit_price=get_executable_exit_price,
                    submit_exit_order=submit_exit_order,
                )
                if status != "skip":
                    counts["exit_attempts"] += 1
                if status == "order":
                    counts["exit_orders"] += 1
                elif status == "blocked":
                    counts["exit_blocked"] += 1

        except Exception as exc:
            log.warning(
                "snapshot fallback sweep: error on position %s: %s",
                row[0] if row else "?",
                exc,
            )
            counts["errors"] += 1

    return counts


def _fallback_fixed_tp_triggered(pos: dict, snapshot_price: float) -> bool:
    """Return whether an activation-harvest position is already triggered by snapshot price."""
    from v2.tp_policy import is_activation_harvest_segment

    if not is_activation_harvest_segment(pos.get("exit_strategy")):
        return False
    if int(pos.get("tp_activated") or 0) != 1:
        return False
    try:
        trigger_price = float(pos["entry_price"]) * float(pos["tp_activation"])
        token_price = _position_price_from_yes_snapshot(
            pos.get("side", "YES"), float(snapshot_price)
        )
        return token_price >= trigger_price
    except (KeyError, TypeError, ValueError):
        return False


def _now_iso() -> str:
    """UTC ISO-8601 timestamp string for DB writes."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _insert_fallback_tp_event(conn, pos, current_price, peak_price, event_type):
    """Insert a v2_tp_events row tagged with trigger_source='snapshot_fallback'."""
    _insert_fallback_tp_event_with_ts(conn, pos, current_price, peak_price, event_type, _now_iso())


def _insert_fallback_tp_event_with_ts(
    conn, pos: dict, current_price: float, peak_price: float, event_type: str, ts: str
) -> None:
    """Insert a v2_tp_events row with an explicit ts (avoids _now_iso drift between updated_at and ts)."""
    activation_price = pos["entry_price"] * pos["tp_activation"]
    conn.execute(
        """INSERT INTO v2_tp_events (
            ts, position_id, event_type, trigger_source,
            city, market_date, bucket, side, mode, exit_strategy,
            entry_price, current_price, current_yes_price,
            activation_multiple, activation_price,
            pullback_pct, take_pct, peak_price
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ts,
            pos["id"],
            event_type,
            SNAPSHOT_FALLBACK_TRIGGER_SOURCE,
            pos["city"],
            pos["market_date"],
            pos["bucket"],
            pos["side"],
            pos["mode"],
            pos["exit_strategy"],
            pos["entry_price"],
            current_price,
            current_price if str(pos["side"]).upper() == "YES" else 1.0 - current_price,
            pos["tp_activation"],
            activation_price,
            pos["tp_pullback"],
            pos["tp_take_pct"],
            peak_price,
        ),
    )


def _insert_fallback_exit_event_with_ts(
    conn,
    pos: dict,
    *,
    event_type: str,
    current_price: float,
    peak_price: float,
    order_id: int | None,
    order_status: str | None,
    exit_reason: str,
    ts: str,
) -> None:
    activation_price = pos["entry_price"] * pos["tp_activation"]
    conn.execute(
        """INSERT INTO v2_tp_events (
            ts, position_id, order_id, event_type, trigger_source,
            city, market_date, bucket, side, mode, exit_strategy,
            entry_price, current_price, current_yes_price,
            activation_multiple, activation_price,
            pullback_pct, take_pct, peak_price,
            order_status, exit_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ts,
            pos["id"],
            order_id,
            event_type,
            SNAPSHOT_FALLBACK_TRIGGER_SOURCE,
            pos["city"],
            pos["market_date"],
            pos["bucket"],
            pos["side"],
            pos["mode"],
            pos["exit_strategy"],
            pos["entry_price"],
            current_price,
            current_price if str(pos["side"]).upper() == "YES" else 1.0 - current_price,
            pos["tp_activation"],
            activation_price,
            pos["tp_pullback"],
            pos["tp_take_pct"],
            peak_price,
            order_status,
            exit_reason,
        ),
    )


async def _maybe_submit_fallback_fixed_tp_exit(
    pos: dict,
    *,
    snapshot_price: float,
    peak_price: float,
    get_executable_exit_price,
    submit_exit_order,
) -> tuple[str, int | None]:
    """Submit activation-harvest TP SELL from fallback using maker-first pricing.

    Returns:
      ("order", order_id), ("blocked", None), or ("skip", None).
    """
    from v2 import config as v2cfg
    from v2.tp_policy import (
        D0_XGB_NO_FIXED_TP,
        D0_XGB_YES_LOTTO_FIXED_TP,
        TP_BLOCKED_D0_XGB_NO_FIXED_TP_LIVE_DISABLED,
        TP_BLOCKED_MIN_SHARES,
        is_activation_harvest_segment,
        is_d0_xgb_no_fixed_tp_live_disabled,
        maker_first_tp_price,
    )

    def record_event(
        *,
        event_type: str,
        current_price: float,
        order_id: int | None,
        order_status: str | None,
        ts: str | None = None,
    ) -> None:
        conn = get_conn("trading")
        try:
            _insert_fallback_exit_event_with_ts(
                conn,
                pos,
                event_type=event_type,
                current_price=current_price,
                peak_price=peak_price,
                order_id=order_id,
                order_status=order_status,
                exit_reason="tp_fixed_harvest",
                ts=ts or _now_iso(),
            )
            conn.commit()
        finally:
            conn.close()

    if get_executable_exit_price is None or submit_exit_order is None:
        return "skip", None
    if not is_activation_harvest_segment(pos.get("exit_strategy")):
        return "skip", None
    if not v2cfg.TP_EXECUTE_SELLS:
        return "skip", None
    segment = str(pos.get("exit_strategy") or "")
    if segment not in {D0_XGB_YES_LOTTO_FIXED_TP, D0_XGB_NO_FIXED_TP}:
        return "skip", None
    if segment == D0_XGB_NO_FIXED_TP and is_d0_xgb_no_fixed_tp_live_disabled(pos):
        record_event(
            event_type="exit_blocked",
            current_price=float(snapshot_price or 0.0),
            order_id=None,
            order_status=TP_BLOCKED_D0_XGB_NO_FIXED_TP_LIVE_DISABLED,
        )
        return "blocked", None
    if segment not in v2cfg.TP_SHADOW_EXECUTE_SEGMENTS:
        return "skip", None

    quote = await get_executable_exit_price(pos)
    reason = "missing_bid"
    quote_price = None
    if isinstance(quote, dict):
        quote_reason = quote.get("reason")
        if quote_reason:
            reason = quote_reason
        else:
            try:
                quote_price = float(quote.get("price"))
            except (TypeError, ValueError):
                quote_price = None
            if quote_price is not None and quote_price > 0:
                reason = "bid_available"
    elif quote is not None:
        try:
            quote_price = float(quote)
        except (TypeError, ValueError):
            quote_price = None
        if quote_price is not None and quote_price > 0:
            reason = "bid_available"

    exit_price, price_reason = maker_first_tp_price(
        pos.get("entry_price"),
        pos.get("tp_activation"),
        quote_price,
    )
    if exit_price is None:
        record_event(
            event_type="exit_attempt",
            current_price=0.0,
            order_id=None,
            order_status=f"attempting:maker_first:{reason}",
        )
        record_event(
            event_type="exit_blocked",
            current_price=0.0,
            order_id=None,
            order_status=price_reason or "blocked:missing_price",
        )
        return "blocked", None

    if reason != "bid_available" or quote_price is None or quote_price <= 0:
        record_event(
            event_type="exit_attempt",
            current_price=0.0,
            order_id=None,
            order_status=f"attempting:maker_first:{reason}",
        )
        record_event(
            event_type="exit_blocked",
            current_price=0.0,
            order_id=None,
            order_status=f"blocked:{reason}",
        )
        return "blocked", None

    try:
        trigger_price = float(pos.get("entry_price")) * float(pos.get("tp_activation"))
    except (TypeError, ValueError):
        trigger_price = 0.0
    if float(snapshot_price) < trigger_price:
        return "skip", None

    record_event(
        event_type="exit_attempt",
        current_price=exit_price,
        order_id=None,
        order_status=f"attempting:maker_first:{reason}",
    )

    if reason == "missing_token_id" or not str(pos.get("clob_token_id") or "").strip():
        record_event(
            event_type="exit_blocked",
            current_price=exit_price,
            order_id=None,
            order_status="blocked:missing_token_id",
        )
        return "blocked", None

    maybe_order = submit_exit_order(
        pos,
        exit_price=exit_price,
        take_pct=float(pos["tp_take_pct"]),
        exit_reason="tp_fixed_harvest",
        wait_for_post=True,
    )
    order = await maybe_order if inspect.isawaitable(maybe_order) else maybe_order
    if not order:
        pos_shares = float(pos.get("shares") or 0.0)
        blocked_reason = (
            TP_BLOCKED_MIN_SHARES if pos_shares < 5.0 else "blocked:submit_returned_none"
        )
        record_event(
            event_type="exit_blocked",
            current_price=exit_price,
            order_id=None,
            order_status=blocked_reason,
        )
        return "blocked", None

    order_id = order.get("id")
    if not str(order.get("clob_order_id") or "").strip():
        record_event(
            event_type="exit_blocked",
            current_price=exit_price,
            order_id=order_id,
            order_status="blocked:clob_not_visible",
        )
        return "blocked", None

    order_status = str(order.get("status") or "").lower()
    if order_status not in {"acked", "partial", "filled", "closed"}:
        record_event(
            event_type="exit_blocked",
            current_price=exit_price,
            order_id=order_id,
            order_status=f"blocked:clob_status:{order_status or 'missing'}",
        )
        return "blocked", None

    record_event(
        event_type="exit_order",
        current_price=exit_price,
        order_id=order_id,
        order_status=order.get("status"),
    )
    return "order", order_id


def _bucket_like_patterns(bucket: str) -> list[str]:
    """Generate candidate LIKE patterns for a short bucket label.

    Examples:
      "19°C"   → ["%19°C%"]
      "≤19°C"  → ["%≤19°C%", "%19°C or below%"]
      "≥19°C"  → ["%≥19°C%", "%19°C or higher%", "%19°C or above%"]
      "≥86"    → ["%≥86%", "%86 or higher%", "%86 or above%"]
      "≤55"    → ["%≤55%", "%55 or below%"]

    The first pattern is the literal short label; subsequent patterns cover
    the canonical boundary text used in market_snapshots.bucket_label.
    """
    import re

    patterns = [f"%{bucket}%"]
    m = re.match(r"≤(-?\d+)(°[CF])?", bucket)
    if m:
        num, unit = m.group(1), m.group(2) or ""
        patterns.append(f"%{num}{unit} or below%")
    m = re.match(r"≥(-?\d+)(°[CF])?", bucket)
    if m:
        num, unit = m.group(1), m.group(2) or ""
        patterns.append(f"%{num}{unit} or higher%")
        patterns.append(f"%{num}{unit} or above%")
    return patterns


async def _fetch_latest_snapshot_price(city: str, market_date: str, bucket: str) -> float | None:
    """Fetch the latest market_snapshots.yes_price for (city, market_date, bucket).

    Returns None if no snapshot exists or the latest snapshot is older than
    SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S.

    bucket_label in market_snapshots is the full question text. Boundary buckets
    use "or below"/"or higher"/"or above" text instead of ≤/≥ chars. We try all
    candidate patterns so e.g. "≤19°C" matches "be 19°C or below" and
    "≥19°C" matches "be 19°C or higher".
    """
    import asyncio as _asyncio
    from datetime import datetime, timedelta, timezone

    cutoff = (
        datetime.now(timezone.utc) - timedelta(seconds=SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S)
    ).isoformat()
    patterns = _bucket_like_patterns(bucket)

    def _query():
        conn = None
        try:
            conn = get_conn("market")
            for pattern in patterns:
                row = conn.execute(
                    "SELECT yes_price FROM market_snapshots "
                    "WHERE city=? AND market_date=? AND bucket_label LIKE ? "
                    "AND fetch_ts > ? "
                    "ORDER BY fetch_ts DESC LIMIT 1",
                    (city, market_date, pattern, cutoff),
                ).fetchone()
                if row is not None:
                    return row[0]
            return None
        finally:
            if conn is not None:
                conn.close()

    return await _asyncio.to_thread(_query)


@dataclass(frozen=True)
class PositionSnapshot:
    """Lightweight position metadata for the reverse token lookup index."""

    position_id: int
    city: str
    market_date: str
    bucket: str
    side: str  # "YES" or "NO"
    entry_price: float
    exit_strategy: str
    tp_activation: float | None
    clob_token_yes: str  # YES token ID (WebSocket subscribes to this)


class ExitMonitor:
    """Real-time exit checking driven by WebSocket price updates."""

    def __init__(self, position_manager, mode: str = "dry", exceedance_model=None, redis=None):
        self.pos_mgr = position_manager
        self.mode = mode
        self._exceedance_model = exceedance_model
        self._redis = redis  # optional async redis client for last_rt_ts persistence
        self._price_queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX_SIZE)
        self._token_index: dict[str, list[PositionSnapshot]] = {}
        self._last_check: dict[int, float] = {}  # position_id → last check timestamp
        self._running = True
        self._stats = {
            "checks": 0,
            "tp_activations": 0,
            "tp_exits": 0,
            "price_resolutions": 0,
            "guard_checks": 0,
            "guard_fires": 0,
            "guard_exits": 0,
            "queue_drops": 0,
            "debounced": 0,
            "spread_skips": 0,
        }
        self._guard_shadow_frozen_positions: set[int] = set()
        # Snapshot fallback (spec 2026-04-27): tracks last WS-fed price update per
        # token so the fallback sweep can detect stale tokens. monotonic seconds.
        self._last_realtime_update_ts: dict[str, float] = {}
        self._fallback_get_executable_exit_price = None
        self._fallback_submit_exit_order = None

    # ── Public: called from WebSocket handler ──────────────────────

    def set_fallback_exit_handlers(self, *, get_executable_exit_price, submit_exit_order):
        """Wire live fixed-TP fallback execution handlers from OMS.

        Snapshot fallback uses these only after stale-token detection and
        executable-book confirmation. Tests can inject mocks directly into
        _snapshot_fallback_sweep_impl.
        """
        self._fallback_get_executable_exit_price = get_executable_exit_price
        self._fallback_submit_exit_order = submit_exit_order

    def on_price_update(self, token_id: str, best_bid: float, best_ask: float):
        """Called from clob_ws._handle_price_changes. Non-blocking.

        Pushes (token_id, mid_price) to queue for the exit worker.
        Uses mid for trigger detection; worker reads best_bid separately
        for P&L valuation if needed.
        """
        # 1. Only process tokens that have open positions (fast O(1) check; bounds dict size)
        if token_id not in self._token_index:
            return

        # 2. Record realtime update time — proves WS is alive for this tracked token.
        # Must fire before the spread guard so consistently wide-spread tokens (e.g.
        # thin lotto markets early in the day) still refresh the staleness timestamp
        # even when their spread is too wide to action.
        # Snapshot fallback (spec 2026-04-27): records realtime update time for staleness check
        self._last_realtime_update_ts[token_id] = monotonic()
        # Persist to Redis for cross-process observability (ops_monitor, audit script)
        if self._redis is not None:
            import asyncio as _asyncio

            try:
                # Schedule async write — don't await (on_price_update is sync, called from WS callback)
                _asyncio.get_running_loop().create_task(
                    self._persist_last_rt_ts(token_id, self._last_realtime_update_ts[token_id])
                )
            except RuntimeError:
                # No running event loop (test context) — skip persistence
                pass

        # 3. Spread guard: skip unreliable prices for downstream queue-puts and TP fires
        spread = best_ask - best_bid
        if spread > SPREAD_GUARD or best_bid <= 0 or best_ask <= 0:
            self._stats["spread_skips"] += 1
            return

        mid = (best_bid + best_ask) / 2.0

        try:
            # Queue (token_id, best_bid, best_ask, mid)
            # bid for TP trailing (#76), ask for guard NO liquidation, mid for price resolution
            self._price_queue.put_nowait((token_id, best_bid, best_ask, mid))
        except asyncio.QueueFull:
            # Drop oldest by getting and discarding, then putting new
            try:
                self._price_queue.get_nowait()
                self._price_queue.put_nowait((token_id, best_bid, best_ask, mid))
            except asyncio.QueueEmpty:
                log.warning("ExitMonitor: queue overflow AND empty — potential data loss")
            self._stats["queue_drops"] += 1
            if self._stats["queue_drops"] % 100 == 1:
                log.warning(
                    "ExitMonitor: queue overflow (drops=%d, size=%d/%d)",
                    self._stats["queue_drops"],
                    self._price_queue.qsize(),
                    QUEUE_MAX_SIZE,
                )

    async def _persist_last_rt_ts(self, token_id: str, ts: float) -> None:
        """Fire-and-forget Redis write — failures don't propagate."""
        try:
            await self._redis.hset(LAST_RT_TS_REDIS_KEY, token_id, str(ts))
        except Exception:
            pass  # Redis unavailable; in-process dict still authoritative for the sweep

    # ── Index: token_id → positions ────────────────────────────────

    def _refresh_position_index(self):
        """Rebuild reverse lookup from SQLite + Redis. Runs in thread."""
        # M6: Fetch all data into memory first, close conn immediately,
        # THEN build the index. Prevents holding DB connection open during
        # the entire index-building loop.

        # Phase 1: Fetch all needed data from DB into memory
        rows = []
        snapshot_tokens: dict[tuple, str] = {}  # (city, date, bucket) → yes_token from snapshots
        try:
            # TODO(phase3): market_snapshots reads for token lookup should use get_conn("market")
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            rows = [
                dict(r)
                for r in conn.execute(
                    """SELECT p.id, p.city, p.market_date, p.bucket, p.side,
                              p.entry_price, p.exit_strategy, p.tp_activation,
                              o.clob_token_id, o.condition_id
                    FROM v2_positions p
                    JOIN v2_orders o ON o.id = p.order_id
                    WHERE p.status = 'open' AND p.mode = ?
                      AND o.clob_token_id IS NOT NULL""",
                    [self.mode],
                ).fetchall()
            ]

            # Pre-fetch snapshot tokens for NO-only buckets (need YES token from market_snapshots)
            bucket_yes_tokens_tmp: dict[tuple, str] = {}
            bucket_no_tokens_tmp: dict[tuple, str] = {}
            for r in rows:
                key = (r["city"], r["market_date"], r["bucket"])
                if r["side"] == "YES":
                    bucket_yes_tokens_tmp[key] = r["clob_token_id"]
                else:
                    bucket_no_tokens_tmp[key] = r["clob_token_id"]

            missing_buckets = set(bucket_no_tokens_tmp.keys()) - set(bucket_yes_tokens_tmp.keys())
            for city, mdate, bucket in missing_buckets:
                snap_rows = conn.execute(
                    """SELECT bucket_label, clob_token_yes FROM market_snapshots
                    WHERE city = ? AND market_date = ? AND clob_token_yes IS NOT NULL
                    ORDER BY fetch_ts DESC""",
                    [city, mdate],
                ).fetchall()
                snapshot_tokens[(city, mdate, bucket)] = [
                    (sr["bucket_label"], sr["clob_token_yes"]) for sr in snap_rows
                ]

            conn.close()
        except Exception:
            log.exception("ExitMonitor: index refresh — DB fetch failed")
            return

        # Phase 2: Build index from in-memory data (no DB connection held)
        try:
            # Build index keyed by token_id
            # The WebSocket subscribes to YES tokens. For YES positions,
            # clob_token_id IS the YES token. For NO positions, we need
            # the YES token for the same bucket to match WebSocket updates.
            # Since we don't have clob_token_yes directly, we use the fact
            # that signal engine stores the side-appropriate token in clob_token_id.
            # For NO positions: the YES price comes from the same WebSocket
            # subscription as the complementary YES token. We need to find it.

            # Strategy: group by (city, market_date, bucket) to find YES token
            # for each bucket, regardless of position side.
            bucket_yes_tokens: dict[tuple, str] = {}  # (city, date, bucket) → yes_token_id
            bucket_no_tokens: dict[tuple, str] = {}

            for r in rows:
                key = (r["city"], r["market_date"], r["bucket"])
                if r["side"] == "YES":
                    bucket_yes_tokens[key] = r["clob_token_id"]
                else:
                    bucket_no_tokens[key] = r["clob_token_id"]

            # Resolve missing YES tokens from pre-fetched snapshot data
            missing_buckets = set(bucket_no_tokens.keys()) - set(bucket_yes_tokens.keys())
            for city, mdate, bucket in missing_buckets:
                from models.signals import _short_label

                snap_data = snapshot_tokens.get((city, mdate, bucket), [])
                for label, token_yes in snap_data:
                    if token_yes and _short_label(label) == bucket:
                        bucket_yes_tokens[(city, mdate, bucket)] = token_yes
                        break

            # Build the reverse index
            new_index: dict[str, list[PositionSnapshot]] = {}
            for r in rows:
                key = (r["city"], r["market_date"], r["bucket"])
                yes_token = bucket_yes_tokens.get(key)
                if not yes_token:
                    continue  # Can't monitor without YES token

                snap = PositionSnapshot(
                    position_id=r["id"],
                    city=r["city"],
                    market_date=r["market_date"],
                    bucket=r["bucket"],
                    side=r["side"],
                    entry_price=r["entry_price"],
                    exit_strategy=r["exit_strategy"],
                    tp_activation=r["tp_activation"],
                    clob_token_yes=yes_token,
                )

                if yes_token not in new_index:
                    new_index[yes_token] = []
                new_index[yes_token].append(snap)

            self._token_index = new_index
            log.debug(
                "ExitMonitor: index refreshed — %d tokens, %d positions",
                len(new_index),
                sum(len(v) for v in new_index.values()),
            )

        except Exception:
            log.exception("ExitMonitor: index refresh — index build failed")

    def _load_guard_shadow_state(self):
        """Load persisted guard counters and frozen shadow decisions."""
        try:
            ensure_guard_shadow_tables()
            counters = load_guard_shadow_counters()
            self._stats["guard_checks"] = counters["guard_checks"]
            self._stats["guard_fires"] = counters["guard_fires"]
            self._stats["guard_exits"] = counters["guard_exits"]
            self._guard_shadow_frozen_positions = load_guard_shadow_position_ids()
            log.info(
                "ExitMonitor: loaded guard shadow state — checks=%d fires=%d exits=%d frozen=%d",
                self._stats["guard_checks"],
                self._stats["guard_fires"],
                self._stats["guard_exits"],
                len(self._guard_shadow_frozen_positions),
            )
        except Exception:
            log.exception("ExitMonitor: failed to load guard shadow state")

    def _checkpoint_guard_counters(self):
        """Persist cumulative guard counters for restart-safe stats."""
        ok = checkpoint_guard_shadow_counters(
            {
                "guard_checks": self._stats["guard_checks"],
                "guard_fires": self._stats["guard_fires"],
                "guard_exits": self._stats["guard_exits"],
            }
        )
        if not ok:
            log.error("ExitMonitor: failed to checkpoint guard shadow counters")

    async def _snapshot_fallback_sweep(self) -> dict:
        """Run one snapshot-fallback sweep cycle.

        Returns counts dict for stat-cycle logging. Safe to call without WS
        connectivity. Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
        """
        if not SNAPSHOT_FALLBACK_ENABLED:
            return {
                "activated": 0,
                "peaks": 0,
                "stale_count": 0,
                "exit_attempts": 0,
                "exit_orders": 0,
                "exit_blocked": 0,
                "errors": 0,
            }

        from time import monotonic as _monotonic

        now_mono = _monotonic()

        return await _snapshot_fallback_sweep_impl(
            last_rt_ts=self._last_realtime_update_ts,
            now_monotonic=now_mono,
            get_snapshot_price=_fetch_latest_snapshot_price,
            get_executable_exit_price=self._fallback_get_executable_exit_price,
            submit_exit_order=self._fallback_submit_exit_order,
        )

    # ── Worker: drains queue, dispatches exit checks ───────────────

    async def _exit_worker(self):
        """Main worker loop. Drains queue, coalesces, dispatches checks."""
        while self._running:
            try:
                # Wait for first item (blocks until available)
                first = await self._price_queue.get()
                # Queue items are (token_id, best_bid, best_ask, mid)
                batch = {first[0]: (first[1], first[2], first[3])}  # token_id → (bid, ask, mid)

                # Drain remaining items (non-blocking, coalesce same token)
                while not self._price_queue.empty():
                    try:
                        token_id, bid, ask, mid = self._price_queue.get_nowait()
                        batch[token_id] = (bid, ask, mid)  # Keep latest
                    except asyncio.QueueEmpty:
                        break

                # Process each token's positions
                for token_id, (best_bid, best_ask, yes_price) in batch.items():
                    positions = self._token_index.get(token_id, [])
                    for pos in positions:
                        # Debounce: skip if checked recently
                        now = monotonic()
                        last = self._last_check.get(pos.position_id, 0)
                        if now - last < DEBOUNCE_INTERVAL:
                            self._stats["debounced"] += 1
                            continue
                        self._last_check[pos.position_id] = now

                        # Skip positions with no active TP configuration.
                        if pos.tp_activation is None:
                            # Still check price resolution
                            try:
                                pr = await asyncio.to_thread(
                                    self.pos_mgr.check_single_price_resolution,
                                    pos.position_id,
                                    yes_price,
                                )
                                if pr:
                                    self._stats["price_resolutions"] += 1
                                    log.info(
                                        "RT price resolved: %s %s %s P&L=$%+.0f",
                                        pr["city"],
                                        pr["bucket"],
                                        pr["side"],
                                        pr["pnl"],
                                    )
                            except Exception:
                                log.debug(
                                    "RT price resolution check failed for pos %d",
                                    pos.position_id,
                                )
                            self._stats["checks"] += 1
                            continue

                        # Check trailing TP using the executable side of the book.
                        # YES sell trails YES bid. NO sell uses 1 - YES ask inside
                        # PositionManager, which is the conservative NO bid proxy.
                        try:
                            tp_yes_reference = _tp_yes_reference_price_for_side(
                                pos.side,
                                best_bid,
                                best_ask,
                            )
                            tp_result = await asyncio.to_thread(
                                self.pos_mgr.check_single_trailing,
                                pos.position_id,
                                tp_yes_reference,
                            )
                            if tp_result:
                                if tp_result.get("activated"):
                                    self._stats["tp_activations"] += 1
                                    log.info(
                                        "RT TP activated: %s %s %s @ ref=%.3f",
                                        tp_result["city"],
                                        tp_result["bucket"],
                                        tp_result["side"],
                                        tp_yes_reference,
                                    )
                                if tp_result.get("exited"):
                                    self._stats["tp_exits"] += 1
                                    log.warning(
                                        "RT TP EXIT: %s %s %s P&L=$%+.0f",
                                        tp_result["city"],
                                        tp_result["bucket"],
                                        tp_result["side"],
                                        tp_result["pnl"],
                                    )
                        except Exception:
                            log.debug(
                                "RT trailing check failed for pos %d",
                                pos.position_id,
                            )

                        # Check price resolution
                        try:
                            pr = await asyncio.to_thread(
                                self.pos_mgr.check_single_price_resolution,
                                pos.position_id,
                                yes_price,
                            )
                            if pr:
                                self._stats["price_resolutions"] += 1
                                log.info(
                                    "RT price resolved: %s %s %s P&L=$%+.0f",
                                    pr["city"],
                                    pr["bucket"],
                                    pr["side"],
                                    pr["pnl"],
                                )
                        except Exception:
                            log.debug(
                                "RT price resolution check failed for pos %d",
                                pos.position_id,
                            )

                        # Running max guard — NO positions only
                        if pos.side == "NO" and self._exceedance_model is not None:
                            try:
                                guard = await asyncio.to_thread(
                                    self.pos_mgr.check_running_max_guard,
                                    pos.position_id,
                                    best_bid,  # yes_best_bid
                                    best_ask,  # yes_best_ask (executable, not mid)
                                    self._exceedance_model,
                                )
                                if guard:
                                    self._stats["guard_checks"] += 1
                                    if guard["should_fire"]:
                                        if guard.get("shadow", True):
                                            if (
                                                pos.position_id
                                                not in self._guard_shadow_frozen_positions
                                            ):
                                                persisted = await asyncio.to_thread(
                                                    record_guard_shadow_fire,
                                                    guard,
                                                    yes_best_bid=best_bid,
                                                    yes_best_ask=best_ask,
                                                    mode="shadow",
                                                )
                                                if persisted:
                                                    self._guard_shadow_frozen_positions.add(
                                                        pos.position_id
                                                    )
                                                    self._stats["guard_fires"] += 1
                                                    await asyncio.to_thread(
                                                        self._checkpoint_guard_counters
                                                    )
                                                else:
                                                    log.error(
                                                        "ExitMonitor: failed to persist guard shadow evidence for pos %d",
                                                        pos.position_id,
                                                    )
                                        else:
                                            self._stats["guard_fires"] += 1
                                        # Shadow mode: persist once per position, no sell
                                        # Live mode: execute_guard_exit (Story 3 Chunk 3)
                            except Exception:
                                log.debug(
                                    "RT guard check failed for pos %d",
                                    pos.position_id,
                                )

                        self._stats["checks"] += 1

            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ExitMonitor worker error")
                await asyncio.sleep(1)

    # ── Refresh + Stats loops ──────────────────────────────────────

    async def _refresh_loop(self):
        """Rebuild position index every 60s."""
        while self._running:
            try:
                await asyncio.to_thread(self._refresh_position_index)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ExitMonitor refresh error")
            await asyncio.sleep(INDEX_REFRESH_INTERVAL)

    async def _log_stats(self):
        """Emit one stats log line, including snapshot-fallback sweep counts."""
        try:
            sweep = await self._snapshot_fallback_sweep()
        except Exception:
            log.exception("ExitMonitor snapshot fallback sweep error in stats cycle")
            sweep = {
                "activated": 0,
                "peaks": 0,
                "stale_count": 0,
                "exit_attempts": 0,
                "exit_orders": 0,
                "exit_blocked": 0,
                "errors": 0,
            }
        s = self._stats
        n_tokens = len(self._token_index)
        n_positions = sum(len(v) for v in self._token_index.values())
        qsize = self._price_queue.qsize()
        log.info(
            "ExitMonitor: %d checks, %d TP activations, %d TP exits, "
            "%d price resolutions, guard=%d/%d/%d (checks/fires/exits), "
            "%d debounced, %d spread skips, "
            "%d queue drops, queue=%d, tokens=%d, positions=%d"
            " | fallback=%d/%d/%d/%d/%d/%d (act/peak/stale/attempt/order/blocked)",
            s["checks"],
            s["tp_activations"],
            s["tp_exits"],
            s["price_resolutions"],
            s["guard_checks"],
            s["guard_fires"],
            s["guard_exits"],
            s["debounced"],
            s["spread_skips"],
            s["queue_drops"],
            qsize,
            n_tokens,
            n_positions,
            sweep["activated"],
            sweep["peaks"],
            sweep["stale_count"],
            sweep.get("exit_attempts", 0),
            sweep.get("exit_orders", 0),
            sweep.get("exit_blocked", 0),
        )

    async def _stats_loop(self):
        """Log stats every 5 min."""
        while self._running:
            await asyncio.sleep(STATS_LOG_INTERVAL)
            await self._log_stats()

    async def _guard_counter_loop(self):
        """Persist guard counters periodically so restarts keep the evidence totals."""
        while self._running:
            await asyncio.sleep(GUARD_COUNTER_FLUSH_INTERVAL)
            try:
                await asyncio.to_thread(self._checkpoint_guard_counters)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ExitMonitor guard counter checkpoint error")

    # ── Main entry point ──────────────────────────────────────────

    async def run(self):
        """Start all ExitMonitor loops. Called as an asyncio task from main.py."""
        log.info("ExitMonitor starting (mode=%s)", self.mode)

        await asyncio.to_thread(self._load_guard_shadow_state)
        # Initial index build
        await asyncio.to_thread(self._refresh_position_index)

        # Run worker + refresh + stats concurrently
        # return_exceptions=True prevents one subtask crash from killing all three
        results = await asyncio.gather(
            self._exit_worker(),
            self._refresh_loop(),
            self._stats_loop(),
            self._guard_counter_loop(),
            return_exceptions=True,
        )
        for i, r in enumerate(results):
            if isinstance(r, Exception):
                log.error("ExitMonitor subtask %d crashed: %s", i, r)
