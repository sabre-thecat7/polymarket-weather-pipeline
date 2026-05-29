"""V2 process entry point: async event loop running alongside V1 scheduler.py.

Starts all V2 components as concurrent asyncio tasks:
  - Async collectors (forecast, station, METAR fast, ensemble, market)
  - Sync bridge (SQLite → Redis, every 60s) — safety net alongside collectors
  - Model trainer (refit every 6h)
  - Model server (in-memory predictions)
  - CLOB websocket (real-time price feed)

Usage:
    python -m v2.main
    python -m v2.main --no-trainer      # Skip model training
    python -m v2.main --no-ws           # Skip websocket
    python -m v2.main --no-collectors   # Disable V2 collectors, keep sync bridge
"""

import asyncio
import logging
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from v2 import config as v2cfg
from v2.clob_ws import ClobWebsocket, ws_refresh_loop
from v2.collector_runner import (
    run_ensemble_collector,
    run_forecast_collector,
    run_market_collector,
    run_metar_fast_collector,
    run_station_collector,
)
from v2.collectors.smart_poller import SmartPoller
from v2.event_bus import EventBus
from v2.hrrr_watcher import run_hrrr_watcher
from v2.model_server import ModelServer
from v2.model_trainer import trainer_loop
from v2.redis_client import get_async_redis, get_redis, hydrate_from_sqlite
from v2.signal_engine import SignalEngine
from v2.sync_bridge import SyncBridge

log = logging.getLogger(__name__)


def _cleanup_stale_orders():
    """Cancel orphaned orders left in non-terminal state from a previous run.

    On restart, orders in 'new', 'sent', or 'acked' state have no backing CLOB
    order — the exchange state was lost when the process died. Mark them cancelled
    so the dedup index doesn't block new orders for the same position.
    """
    from datetime import datetime, timezone

    from db_router import get_conn

    conn = get_conn("trading")
    try:
        now = datetime.now(timezone.utc).isoformat()

        stale_statuses = ("new", "sent", "acked", "partial")
        # M8: Skip live orders — reconcile_clob_on_startup handles those AFTER this
        cursor = conn.execute(
            f"SELECT id, city, market_date, bucket, side, status, mode FROM v2_orders "
            f"WHERE status IN ({','.join('?' for _ in stale_statuses)}) AND mode != 'live'",
            stale_statuses,
        )
        stale = cursor.fetchall()

        if not stale:
            log.info("Startup cleanup: no stale orders found")
            return

        ids = [row[0] for row in stale]
        conn.execute(
            f"UPDATE v2_orders SET status = 'cancelled', updated_at = ? "
            f"WHERE id IN ({','.join('?' for _ in ids)})",
            [now, *ids],
        )
        conn.commit()
    finally:
        conn.close()

    for row in stale:
        log.info(
            "Startup cleanup: cancelled stale %s order #%d (%s %s %s %s)",
            row[5],
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
        )
    log.info("Startup cleanup: %d stale DB orders cancelled", len(stale))


async def _reconcile_clob_on_startup(exchange):
    """U1/U2: Reconcile DB with CLOB state on startup.

    On restart, fire-and-forget orders may have been placed on CLOB but
    the DB wasn't updated (process died before _update_order_acked ran).
    Also catches fills that happened during downtime.

    Flow:
    1. Query CLOB for all open orders → match to DB by clob_order_id
    2. Check DB orders in sent/acked/partial → poll CLOB for fill status
    3. Create positions for any fills found
    4. Cancel remaining unfilled CLOB orders (stale)
    """
    import math
    from datetime import datetime, timezone

    from db_router import get_conn
    from v2.position_manager import PositionManager, apply_tracked_exit_fill_atomic
    from v2.runtime_state import HASH_RECOVERY_DISABLED_KEY, get_bool

    conn = get_conn("trading")
    try:
        hash_recovery_disabled = get_bool(
            HASH_RECOVERY_DISABLED_KEY,
            default=False,
            conn=conn,
            fail_closed_on_error=True,
        )
        if hash_recovery_disabled:
            log.warning(
                "Startup reconcile: hash-based recovery disabled by persisted mismatch state"
            )

        def _coerce_float(value):
            try:
                if value in (None, ""):
                    return None
                return float(value)
            except (TypeError, ValueError):
                return None

        order_columns = {row[1] for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()}

        def _optional_order_column(
            column: str,
            alias: str | None = None,
            default: str = "NULL",
        ) -> str:
            output = alias or column
            if column in order_columns:
                return f"{column} AS {output}"
            return f"{default} AS {output}"

        if "model_variant" in order_columns:
            variant_select = "model_variant"
        elif "variant" in order_columns:
            variant_select = "variant AS model_variant"
        else:
            variant_select = "NULL AS model_variant"

        def _extract_open_order_id(open_order: dict) -> str | None:
            order_id = open_order.get("id") or open_order.get("orderID")
            return str(order_id) if order_id else None

        def _extract_open_order_token_id(open_order: dict) -> str | None:
            token_id = (
                open_order.get("asset_id")
                or open_order.get("assetId")
                or open_order.get("token_id")
                or open_order.get("tokenID")
                or open_order.get("tokenId")
                or open_order.get("clob_token_id")
            )
            return str(token_id) if token_id else None

        def _extract_open_order_side(open_order: dict) -> str | None:
            side = open_order.get("side") or open_order.get("side_type")
            if side is None:
                return None
            return str(side).strip().upper()

        def _normalize_open_orders(open_orders: list[dict]) -> list[dict]:
            normalized = []
            for open_order in open_orders or []:
                order_id = _extract_open_order_id(open_order)
                if not order_id:
                    continue
                normalized.append(
                    {
                        "id": order_id,
                        "token_id": _extract_open_order_token_id(open_order),
                        "side": _extract_open_order_side(open_order),
                        "price": _coerce_float(
                            open_order.get("price")
                            or open_order.get("limit_price")
                            or open_order.get("limitPrice")
                        ),
                        "shares": _coerce_float(
                            open_order.get("original_size")
                            or open_order.get("originalSize")
                            or open_order.get("size")
                            or open_order.get("quantity")
                        ),
                    }
                )
            return normalized

        def _sides_compatible(order_side: str, open_order_side: str | None) -> bool:
            if not open_order_side:
                return True
            # V2 stores the outcome side (YES/NO), while live entry orders buy the
            # corresponding token on the CLOB. BUY/BID is therefore compatible with
            # both YES and NO outcome rows during startup recovery.
            if open_order_side in {"BUY", "BID"}:
                return True
            return open_order_side == str(order_side).strip().upper()

        def _find_fingerprint_matches(
            token_id: str,
            side: str,
            posted_price: float,
            posted_shares: float,
            normalized_open_orders: list[dict],
            reserved_ids: set[str],
        ) -> list[dict]:
            matches = []
            for open_order in normalized_open_orders:
                if open_order["id"] in reserved_ids:
                    continue
                if open_order.get("token_id") != token_id:
                    continue
                if not _sides_compatible(side, open_order.get("side")):
                    continue
                if open_order.get("price") is None or open_order.get("shares") is None:
                    continue
                if not math.isclose(open_order["price"], posted_price, abs_tol=1e-6):
                    continue
                if not math.isclose(open_order["shares"], posted_shares, abs_tol=1e-6):
                    continue
                matches.append(open_order)
            return matches

        def _persist_stale_cancel(
            order_id: int, reason: str, order_hash: str | None = None
        ) -> bool:
            """Persist stale cancel with commit; never fail silently."""
            try:
                conn.execute(
                    "UPDATE v2_orders SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    [datetime.now(timezone.utc).isoformat(), order_id],
                )
                conn.commit()
                if order_hash:
                    log.info(
                        "Startup reconcile: order %d hash=%s cancelled (%s)",
                        order_id,
                        order_hash[:16],
                        reason,
                    )
                else:
                    log.info("Startup reconcile: order %d cancelled (%s)", order_id, reason)
                return True
            except Exception:
                if order_hash:
                    log.exception(
                        "Startup reconcile: failed to persist stale cancel for order %d hash=%s (%s)",
                        order_id,
                        order_hash[:16],
                        reason,
                    )
                else:
                    log.exception(
                        "Startup reconcile: failed to persist stale cancel for order %d (%s)",
                        order_id,
                        reason,
                    )
                return False

        def _existing_cumulative_fill(order_id: int) -> float:
            row = conn.execute(
                "SELECT COALESCE(MAX(COALESCE(cumulative_filled, shares_filled, 0)), 0) "
                "FROM v2_fills WHERE order_id = ?",
                [order_id],
            ).fetchone()
            return float((row[0] if row else 0) or 0)

        def _persist_clob_stale_cancel_if_safe(
            order_id: int,
            reason: str,
            baseline_cumulative: float,
        ) -> bool:
            """Persist CLOB cancel only if no fill was recorded during cancel."""
            try:
                now = datetime.now(timezone.utc).isoformat()
                cursor = conn.execute(
                    """
                    UPDATE v2_orders
                    SET status = 'cancelled', updated_at = ?
                    WHERE id = ?
                      AND status IN ('new', 'sent', 'acked', 'partial')
                      AND (
                          SELECT COALESCE(MAX(COALESCE(cumulative_filled, shares_filled, 0)), 0)
                          FROM v2_fills
                          WHERE order_id = ?
                      ) <= ?
                    """,
                    [now, order_id, order_id, baseline_cumulative + 1e-6],
                )
                conn.commit()
                if cursor.rowcount == 1:
                    log.info("Startup reconcile: order %d cancelled (%s)", order_id, reason)
                    return True

                log.warning(
                    "Startup reconcile: order %d cancel not persisted (%s) because status or fills changed",
                    order_id,
                    reason,
                )
                return False
            except Exception:
                log.exception(
                    "Startup reconcile: failed to persist safe stale cancel for order %d (%s)",
                    order_id,
                    reason,
                )
                return False

        open_orders_error = False
        normalized_open_orders = []
        try:
            open_orders = await exchange.get_open_orders()
            if open_orders is None:
                open_orders_error = True
            else:
                normalized_open_orders = _normalize_open_orders(open_orders)
        except Exception:
            open_orders_error = True
            log.exception("Startup reconcile: failed to fetch open orders for fingerprint recovery")
        open_order_ids = {
            str(open_order.get("id"))
            for open_order in normalized_open_orders
            if open_order.get("id")
        }

        # Step 1: Find DB orders that may have CLOB orders we lost track of
        orphans = conn.execute(
            f"""SELECT id, clob_order_id, city, market_date, bucket, side, price,
                      size_usd, shares, edge, signal_source, condition_id,
                      clob_token_id, lead_hours, status, order_hash,
                      posted_price, posted_shares,
                      COALESCE(order_action, 'BUY') AS order_action,
                      source_position_id, exit_reason, {variant_select},
                      {_optional_order_column("observed_max_source")},
                      {_optional_order_column("observed_max_age_min")}
            FROM v2_orders
            WHERE mode = 'live' AND status IN ('new', 'sent', 'acked', 'partial')"""
        ).fetchall()

        if not orphans:
            log.info("Startup reconcile: no in-flight live orders to check")
        else:
            log.info("Startup reconcile: checking %d in-flight orders", len(orphans))

        pm = PositionManager(mode="live", exchange=exchange)
        fills_found = 0
        cancelled_stale = 0
        hash_recovered = 0
        offbook_finalized = 0
        reserved_open_order_ids: set[str] = set()

        for row in orphans:
            order_id = row[0]
            clob_oid = row[1]
            order_hash = row[15] if len(row) > 15 else None
            posted_price = row[16] if len(row) > 16 else None
            posted_shares = row[17] if len(row) > 17 else None
            prefetched_status = None

            if not clob_oid:
                has_recovery_fingerprint = (
                    bool(row[12])
                    and bool(row[5])
                    and posted_price is not None
                    and posted_shares is not None
                )

                if has_recovery_fingerprint:
                    if open_orders_error:
                        log.error(
                            "Startup reconcile: fingerprint scan unavailable for order %d token=%s price=%.3f shares=%.6f — leaving sent",
                            order_id,
                            row[12],
                            posted_price,
                            posted_shares,
                        )
                        continue

                    matches = _find_fingerprint_matches(
                        row[12],
                        row[5],
                        float(posted_price),
                        float(posted_shares),
                        normalized_open_orders,
                        reserved_open_order_ids,
                    )
                    if not matches:
                        log.warning(
                            "Startup reconcile: no fingerprint match for order %d token=%s price=%.3f shares=%.6f — trying hash recovery",
                            order_id,
                            row[12],
                            posted_price,
                            posted_shares,
                        )
                        has_recovery_fingerprint = False

                    if has_recovery_fingerprint:
                        reserved_open_order_ids.update(match["id"] for match in matches)
                        if len(matches) > 1:
                            log.error(
                                "Startup reconcile: ambiguous fingerprint match for order %d token=%s price=%.3f shares=%.6f (%d candidates) — leaving sent",
                                order_id,
                                row[12],
                                posted_price,
                                posted_shares,
                                len(matches),
                            )
                            continue

                        clob_oid = matches[0]["id"]
                        try:
                            now = datetime.now(timezone.utc).isoformat()
                            conn.execute(
                                "UPDATE v2_orders SET clob_order_id = ?, updated_at = ? WHERE id = ?",
                                [clob_oid, now, order_id],
                            )
                            conn.commit()
                            log.warning(
                                "Startup reconcile: FINGERPRINT RECOVERY — order %d recovered via open order %s token=%s price=%.3f shares=%.6f",
                                order_id,
                                clob_oid,
                                row[12],
                                posted_price,
                                posted_shares,
                            )
                        except Exception:
                            log.exception(
                                "Startup reconcile: fingerprint match found but clob_order_id backfill failed for order %d token=%s — leaving sent",
                                order_id,
                                row[12],
                            )
                            continue

                if not clob_oid:
                    # Story 9: if order_hash is present, try CLOB lookup before cancelling.
                    # The order may have landed despite the process dying before ACK.
                    if order_hash:
                        if hash_recovery_disabled:
                            log.warning(
                                "Startup reconcile: hash recovery disabled for order %d hash=%s — leaving sent",
                                order_id,
                                order_hash[:16],
                            )
                            continue
                        try:
                            prefetched_status = await exchange.get_order(order_hash)
                        except Exception:
                            log.exception(
                                "Startup reconcile: hash lookup failed for order %d hash=%s — leaving sent",
                                order_id,
                                order_hash[:16] if order_hash else "?",
                            )
                            continue

                        if not prefetched_status:
                            log.warning(
                                "Startup reconcile: hash not found for order %d hash=%s — leaving sent for guarded recovery",
                                order_id,
                                order_hash[:16],
                            )
                            continue

                        # Hash found on CLOB — backfill clob_order_id and continue
                        # normal fill/cancel handling below.
                        clob_oid = order_hash
                        try:
                            now = datetime.now(timezone.utc).isoformat()
                            conn.execute(
                                "UPDATE v2_orders SET clob_order_id = ?, updated_at = ? WHERE id = ?",
                                [clob_oid, now, order_id],
                            )
                            conn.commit()
                            hash_recovered += 1
                            log.warning(
                                "Startup reconcile: HASH RECOVERY — order %d recovered via hash=%s",
                                order_id,
                                order_hash[:16],
                            )
                        except Exception:
                            # Keep the order retryable (sent) if backfill write fails.
                            log.exception(
                                "Startup reconcile: hash found but clob_order_id backfill failed for order %d hash=%s — leaving sent",
                                order_id,
                                order_hash[:16],
                            )
                            continue
                    else:
                        # No clob_order_id AND no order_hash — legacy row. Cancel as stale.
                        if _persist_stale_cancel(order_id, "legacy_no_id_no_hash"):
                            cancelled_stale += 1
                        continue

            if clob_oid:
                reserved_open_order_ids.add(str(clob_oid))

            # Poll CLOB for this order's status
            try:
                status = (
                    prefetched_status
                    if prefetched_status is not None
                    else await exchange.get_order(clob_oid)
                )
                if not status:
                    if open_orders_error:
                        continue
                    if str(clob_oid) in open_order_ids or (
                        order_hash and str(order_hash) in open_order_ids
                    ):
                        log.warning(
                            "Startup reconcile: order %d missing get_order payload but still present in open-order snapshot under a known identifier — leaving %s",
                            order_id,
                            row[14],
                        )
                        continue

                    existing_cumulative = _existing_cumulative_fill(order_id)
                    order_shares = float(row[8]) if row[8] else 0.0
                    if order_shares > 0 and float(existing_cumulative or 0) >= order_shares - 1e-6:
                        order_action = row[18] if len(row) > 18 else "BUY"
                        source_position_id = row[19] if len(row) > 19 else None
                        exit_reason = row[20] if len(row) > 20 else None
                        if order_action == "SELL" and source_position_id is not None:
                            exit_result = apply_tracked_exit_fill_atomic(
                                conn,
                                order_id=order_id,
                                position_id=source_position_id,
                                shares_filled=float(existing_cumulative or 0),
                                fill_price=float(row[6] or 0.01),
                                cumulative_filled=float(existing_cumulative or 0),
                                exit_reason=exit_reason or "tp_trailing",
                                target_status="filled",
                                mode="live",
                            )
                            if not exit_result:
                                log.error(
                                    "Startup reconcile: off-book exit order %d has recorded fill but position/order recovery failed — leaving %s",
                                    order_id,
                                    row[14],
                                )
                                continue
                        else:
                            conn.execute(
                                "UPDATE v2_orders SET status = 'filled', updated_at = ? WHERE id = ?",
                                [datetime.now(timezone.utc).isoformat(), order_id],
                            )
                            conn.commit()
                        offbook_finalized += 1
                        log.warning(
                            "Startup reconcile: order %d is off-book on CLOB snapshot -> filled (recorded_fill=%.2f / %.2f)",
                            order_id,
                            float(existing_cumulative or 0),
                            order_shares,
                        )
                    else:
                        log.warning(
                            "Startup reconcile: order %d get_order empty and absent from open-order snapshot, but no terminal proof — leaving %s (recorded_fill=%.2f / %.2f)",
                            order_id,
                            row[14],
                            float(existing_cumulative or 0),
                            order_shares,
                        )
                        log.warning(
                            "Startup reconcile: order %d needs later reconcile or manual audit",
                            order_id,
                        )
                    continue

                size_matched = float(status.get("size_matched", 0))
                order_price = row[6] or 0.01

                order_action = row[18] if len(row) > 18 else "BUY"
                source_position_id = row[19] if len(row) > 19 else None
                exit_reason = row[20] if len(row) > 20 else None

                if size_matched > 0:
                    # Fill recovery: position update first, then fill row + order status.
                    # All three committed atomically. On failure, nothing is committed
                    # and the order stays retryable on next restart.
                    fill_price = float(status.get("price", order_price))
                    order_shares = float(row[8]) if row[8] else size_matched
                    is_partial = size_matched < order_shares - 1e-6
                    target_status = "partial" if is_partial else "filled"

                    if order_action == "SELL" and source_position_id is not None:
                        exit_result = apply_tracked_exit_fill_atomic(
                            conn,
                            order_id=order_id,
                            position_id=source_position_id,
                            shares_filled=size_matched,
                            fill_price=fill_price,
                            cumulative_filled=size_matched,
                            exit_reason=exit_reason or "tp_trailing",
                            target_status=target_status,
                            mode="live",
                        )
                        if exit_result:
                            fills_found += 1
                            log.warning(
                                "Startup reconcile: FOUND EXIT FILL — order %d pos=%d %s %s (%s, %.0f shares)",
                                order_id,
                                source_position_id,
                                row[2],
                                row[4],
                                target_status,
                                exit_result.get("shares_applied", 0),
                            )
                        else:
                            log.error(
                                "Startup reconcile: exit order %d filled on CLOB but atomic position/fill/order update FAILED — leaving order as '%s' for retry",
                                order_id,
                                row[14],
                            )
                    else:
                        now = datetime.now(timezone.utc).isoformat()
                        existing_cumulative = conn.execute(
                            "SELECT COALESCE(MAX(cumulative_filled), 0) FROM v2_fills WHERE order_id = ?",
                            [order_id],
                        ).fetchone()[0]
                        delta_filled = max(0.0, size_matched - existing_cumulative)
                        if delta_filled <= 0:
                            conn.execute(
                                "UPDATE v2_orders SET status = ?, updated_at = ? WHERE id = ?",
                                [target_status, now, order_id],
                            )
                            conn.commit()
                            fills_found += 1
                            log.info(
                                "Startup reconcile: fill already recorded for order %d, status → %s",
                                order_id,
                                target_status,
                            )
                            continue
                        # BUY path — create position, then record fill + finalize order
                        existing = conn.execute(
                            "SELECT id FROM v2_positions WHERE order_id = ? AND mode = 'live'",
                            [order_id],
                        ).fetchone()
                        if not existing:
                            order_dict = {
                                "id": order_id,
                                "city": row[2],
                                "market_date": row[3],
                                "bucket": row[4],
                                "side": row[5],
                                "price": fill_price,
                                "shares": size_matched,
                                "edge": row[9],
                                "signal_source": row[10],
                                "condition_id": row[11],
                                "clob_token_id": row[12],
                                "lead_hours": row[13],
                                "model_variant": row[21],
                                "observed_max_source": row[22],
                                "observed_max_age_min": row[23],
                                "mode": "live",
                            }
                            pos_id = pm.create_position(order_dict)
                            if pos_id:
                                conn.execute(
                                    "INSERT INTO v2_fills (order_id, shares_filled, fill_price, cumulative_filled, fill_ts) "
                                    "VALUES (?, ?, ?, ?, ?)",
                                    [order_id, delta_filled, fill_price, size_matched, now],
                                )
                                conn.execute(
                                    "UPDATE v2_orders SET status = ?, updated_at = ? WHERE id = ?",
                                    [target_status, now, order_id],
                                )
                                conn.commit()
                                fills_found += 1
                                log.warning(
                                    "Startup reconcile: FOUND FILL — order %d %s %s → position %d (%s)",
                                    order_id,
                                    row[2],
                                    row[4],
                                    pos_id,
                                    target_status,
                                )
                            else:
                                # Do NOT commit — next restart retries
                                log.error(
                                    "Startup reconcile: order %d filled on CLOB but position "
                                    "creation FAILED — leaving as '%s' for retry",
                                    order_id,
                                    row[14],
                                )
                        else:
                            # Already has position — record fill + update order status
                            conn.execute(
                                "INSERT INTO v2_fills (order_id, shares_filled, fill_price, cumulative_filled, fill_ts) "
                                "VALUES (?, ?, ?, ?, ?)",
                                [order_id, delta_filled, fill_price, size_matched, now],
                            )
                            conn.execute(
                                "UPDATE v2_orders SET status = ?, updated_at = ? WHERE id = ?",
                                [target_status, now, order_id],
                            )
                            conn.commit()
                            fills_found += 1
                else:
                    # Not filled — cancel the stale CLOB order
                    baseline_cumulative = _existing_cumulative_fill(order_id)
                    cancelled = await exchange.cancel_order(clob_oid)
                    if not cancelled:
                        log.error(
                            "Startup reconcile: failed to cancel stale CLOB order %s for DB order %d — leaving status unchanged",
                            clob_oid,
                            order_id,
                        )
                        continue

                    try:
                        post_cancel_status = await exchange.get_order(clob_oid)
                    except Exception:
                        log.exception(
                            "Startup reconcile: failed to verify post-cancel CLOB order %s for DB order %d — leaving status unchanged",
                            clob_oid,
                            order_id,
                        )
                        continue

                    if not post_cancel_status:
                        log.error(
                            "Startup reconcile: post-cancel CLOB status unavailable for order %s DB order %d — leaving status unchanged",
                            clob_oid,
                            order_id,
                        )
                        continue

                    post_cancel_matched = _coerce_float(post_cancel_status.get("size_matched"))
                    if post_cancel_matched is None:
                        log.warning(
                            "Startup reconcile: order %d stale cancel missing matched-size proof — leaving status unchanged",
                            order_id,
                        )
                        continue
                    if post_cancel_matched > baseline_cumulative + 1e-6:
                        log.warning(
                            "Startup reconcile: order %d gained fill during stale cancel (%.2f -> %.2f) — leaving status unchanged for fill recovery",
                            order_id,
                            baseline_cumulative,
                            post_cancel_matched,
                        )
                        continue

                    post_cancel_state = (
                        str(
                            post_cancel_status.get("status")
                            or post_cancel_status.get("order_status")
                            or post_cancel_status.get("state")
                            or ""
                        )
                        .strip()
                        .upper()
                    )
                    if post_cancel_state not in {"CANCELED", "CANCELLED", "CANCELLED_BY_USER"}:
                        log.warning(
                            "Startup reconcile: order %d stale cancel not terminal on CLOB (status=%s) — leaving DB status unchanged",
                            order_id,
                            post_cancel_state or "unknown",
                        )
                        continue

                    if _persist_clob_stale_cancel_if_safe(
                        order_id,
                        f"clob_post_cancel_{post_cancel_state.lower()}",
                        baseline_cumulative,
                    ):
                        cancelled_stale += 1

            except Exception:
                log.exception("Startup reconcile: error checking order %d", order_id)

        log.info(
            "Startup reconcile: %d fills recovered, %d stale cancelled, %d hash recovered, %d off-book finalized",
            fills_found,
            cancelled_stale,
            hash_recovered,
            offbook_finalized,
        )

        # Step 2: Cancel any CLOB orders we don't know about (ghost prevention)
        # Story 9: match against both clob_order_id AND order_hash to avoid
        # cancelling orders that were placed via hash-tracked path.
        # U12: reserve fingerprint candidates so unresolved recovery rows are not
        # falsely swept as ghosts.
        try:
            known_ids = set()
            known_ids.update(reserved_open_order_ids)
            for r in conn.execute(
                """SELECT clob_order_id, order_hash FROM v2_orders
                WHERE mode = 'live' AND status IN ('sent', 'acked', 'partial')"""
            ).fetchall():
                if r[0]:
                    known_ids.add(r[0])
                if r[1]:
                    known_ids.add(r[1])
            ghost_ids = []
            for o in normalized_open_orders:
                oid = o.get("id", "")
                if oid and oid not in known_ids:
                    ghost_ids.append(oid)
            if ghost_ids:
                ghost_cancelled = await exchange.cancel_all(ghost_ids)
                log.warning("Startup reconcile: cancelled %d ghost CLOB orders", ghost_cancelled)
        except Exception:
            log.exception("Startup reconcile: ghost order check failed")
    finally:
        conn.close()


async def _heartbeat_loop(redis):
    """Write a heartbeat timestamp to Redis every 30s."""
    from datetime import datetime, timezone

    while True:
        try:
            ts = datetime.now(timezone.utc).isoformat()
            await redis.set(v2cfg.KEY_HEARTBEAT, ts)
        except Exception:
            log.warning("Heartbeat write failed", exc_info=True)
        await asyncio.sleep(30)


async def _fetch_polymarket_resolutions(redis) -> dict[str, dict]:
    """Fetch all Polymarket market resolutions from Redis.

    Returns {condition_id: {winning_token_id, winning_outcome, ts, source}}.
    """

    resolutions = {}
    try:
        # Scan for pm:resolved:* keys
        cursor = b"0"
        while True:
            cursor, keys = await redis.scan(cursor, match="pm:resolved:*", count=100)
            for key in keys:
                data = await redis.hgetall(key)
                if data:
                    # Extract condition_id from key: "pm:resolved:{condition_id}"
                    cond_id = (
                        key.split(":", 2)[-1]
                        if isinstance(key, str)
                        else key.decode().split(":", 2)[-1]
                    )
                    resolutions[cond_id] = data
            if cursor == b"0" or cursor == 0:
                break
    except Exception:
        log.debug("Failed to fetch Polymarket resolutions from Redis")
    return resolutions


async def _position_lifecycle_loop(redis, pos_mgr):
    """Check trailing exits + resolve expired positions every 5 min."""
    _consecutive_failures = 0
    _MAX_CONSECUTIVE_FAILURES = 10
    while True:
        try:
            # Build price map from Redis for trailing TP checks
            price_map = {}
            # M1: Use cursor-based scan instead of keys() to avoid memory spikes with 10K+ keys
            market_keys = []
            scan_cursor = b"0"
            while True:
                scan_cursor, batch = await redis.scan(scan_cursor, match="pm:market:*", count=200)
                market_keys.extend(batch)
                if scan_cursor == b"0" or scan_cursor == 0:
                    break
            for key in market_keys:
                parts = key.split(":")
                if len(parts) >= 4:
                    city = parts[2]
                    mdate = ":".join(parts[3:])  # handles dates
                    prices = await redis.hgetall(key)
                    for label, price_str in prices.items():
                        try:
                            from models.signals import _short_label

                            short = _short_label(label)
                            price_map[(city, mdate, short)] = float(price_str)
                        except (ValueError, TypeError):
                            pass

            # Each operation is independent — isolate errors so one failure
            # doesn't block the others for this 5-minute cycle.

            # 1. Trailing TP exits
            if price_map:
                try:
                    exits = await asyncio.to_thread(pos_mgr.check_trailing_exits, price_map)
                    if exits:
                        log.info("Trailing TP: %d exits triggered", len(exits))
                except Exception:
                    log.exception("Trailing TP check failed")

                # 2. Deep stop-loss: DISABLED. 77% of SL'd positions would have won.
                # -$287 drag > entire realized P&L. Binary markets dip intraday then recover.
                # See edge analysis 2026-03-26.

                # 3. Price-based resolution: close winners at >=97% market price
                try:
                    pr_exits = await asyncio.to_thread(pos_mgr.check_price_resolution, price_map)
                    if pr_exits:
                        total_pr_pnl = sum(e["pnl"] for e in pr_exits)
                        log.info(
                            "Price resolved: %d positions, P&L=$%+.0f", len(pr_exits), total_pr_pnl
                        )
                except Exception:
                    log.exception("Price resolution check failed")

            # 3. Resolve expired positions: Polymarket first, WU fallback
            try:
                pm_resolutions = await _fetch_polymarket_resolutions(redis)
                resolutions = await asyncio.to_thread(
                    pos_mgr.resolve_expired_positions, pm_resolutions
                )
                if resolutions:
                    log.info(
                        "Position resolver: %d resolved, P&L=$%+.0f",
                        len(resolutions),
                        sum(r["pnl"] for r in resolutions),
                    )
            except Exception:
                log.exception("Position resolver failed")

            # M3: Cycle completed without fatal error — reset consecutive failure counter
            _consecutive_failures = 0

        except Exception:
            _consecutive_failures += 1
            log.exception(
                "Position lifecycle loop error (consecutive failures: %d/%d)",
                _consecutive_failures,
                _MAX_CONSECUTIVE_FAILURES,
            )
            if _consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                log.critical(
                    "Position lifecycle loop: %d consecutive failures — raising to trigger task restart",
                    _consecutive_failures,
                )
                raise

        # WAL checkpoint every cycle — prevents unbounded WAL growth.
        # V2's persistent connections prevent passive checkpoint from outside.
        # Running it HERE, between cycles, briefly allows the checkpoint.
        try:
            from db_router import get_conn as _get_conn

            # Checkpoint all three tier DBs
            for _tier in ("trading", "weather", "market"):
                _wconn = None
                try:
                    _wconn = _get_conn(_tier)
                    _wconn.execute("PRAGMA journal_size_limit=1073741824")
                    _wr = _wconn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                    if _wr and _wr[1] > 0:
                        log.debug("WAL checkpoint [%s]: moved %d/%d pages", _tier, _wr[2], _wr[1])
                finally:
                    if _wconn:
                        _wconn.close()
        except Exception:
            log.debug("WAL checkpoint failed", exc_info=True)

        _log_fd_count()
        await asyncio.sleep(60)  # every 60s (fallback — ExitMonitor is primary real-time path)


async def _model_reload_loop(bus, model_server, redis):
    """Subscribe to model_refit events and hot-reload the model server."""
    streams = [v2cfg.STREAM_MODEL.format(city=city) for city in config.CITIES]
    log.info("Model reload loop subscribing to %d model streams", len(streams))

    async def _on_refit(stream, msg_id, data):
        city = data.get("city", "")
        if city and data.get("type") == "model_refit":
            await model_server.on_model_refit(redis, city)

    await bus.subscribe(
        streams,
        group="model_reload",
        consumer="mr_1",
        handler=_on_refit,
    )


async def main(
    skip_trainer: bool = False,
    skip_ws: bool = False,
    skip_collectors: bool = False,
):
    """V2 event loop. Runs alongside V1 scheduler.py."""
    config.setup_logging()
    log.info("V2 process starting...")

    # -1. Credentials gate — fail fast before touching Redis, DB, or CLOB.
    try:
        from config.credentials import (  # noqa: PLC0415
            CREDENTIALS,
            print_credentials_report,
            validate_required_credentials,
        )

        print_credentials_report("v2_runtime")
        result = validate_required_credentials("v2_runtime")
        if not result["ok"]:
            log.error("V2 STARTUP ABORT: missing required credentials: %s", result["missing"])
            for name in result["missing"]:
                cred = next((c for c in CREDENTIALS if c.name == name), None)
                if cred:
                    log.error("  Fix [%s]: %s", name, cred.how_to_set)
            sys.exit(1)
        if result["warnings"]:
            log.warning("V2 STARTUP: missing soft-required credentials: %s", result["warnings"])

        if os.environ.get("LIVE_MODE", "").lower() == "true":
            live_result = validate_required_credentials("live")
            if not live_result["ok"]:
                log.error(
                    "V2 LIVE STARTUP ABORT: missing live credentials: %s",
                    live_result["missing"],
                )
                for name in live_result["missing"]:
                    cred = next((c for c in CREDENTIALS if c.name == name), None)
                    if cred:
                        log.error("  Fix [%s]: %s", name, cred.how_to_set)
                sys.exit(1)
    except SystemExit:
        raise
    except Exception:
        log.exception("Credentials gate raised unexpectedly — proceeding (non-fatal)")

    # 0. Clean up stale orders from previous run (#5 Gate 3).
    # On restart, any orders left in 'new', 'sent', or 'acked' status are orphaned —
    # the CLOB state is gone but our DB still thinks they're active. Cancel them so
    # the dedup index doesn't block new orders for the same (city, date, bucket, side).
    try:
        _cleanup_stale_orders()
    except Exception:
        log.exception("Stale order cleanup failed (non-fatal)")

    # 1. Hydrate Redis from SQLite (sync, one-time)
    log.info("Hydrating Redis from SQLite...")
    try:
        r_sync = get_redis()
        counts = hydrate_from_sqlite(r=r_sync, flush=True)
        log.info("Hydration: %s", counts)
        r_sync.close()
    except Exception:
        log.exception("Redis hydration failed — is Redis running?")
        raise RuntimeError("Redis hydration failed — cannot start without Redis") from None

    # 2. Connect async Redis
    redis = get_async_redis()
    bus = EventBus(redis)

    # 3. Load model server
    model_server = ModelServer()
    loaded = await model_server.load_all_from_redis(redis)
    if loaded == 0:
        log.warning("No models loaded — predictions will fail until trainer runs")
    else:
        log.info("Model server: %d/%d cities loaded", loaded, len(config.CITIES))

    # 4. Start components
    bridge = SyncBridge(redis, bus)
    ws_client = ClobWebsocket(redis, bus)  # exit_monitor attached below

    # OMS: dry mode by default, live mode via V2_TRADE_MODE env var
    trade_mode = os.environ.get("V2_TRADE_MODE", "dry")
    exchange = None
    if trade_mode == "live":
        from v2.exchange import Exchange

        exchange = Exchange()
        if v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED:
            log.info("V2 OMS: LIVE mode — real CLOB orders are enabled")
        else:
            log.warning(
                "V2 OMS: LIVE mode requested, but live CLOB order placement is FROZEN "
                "until V2_LIVE_ORDER_PLACEMENT_ENABLED=true"
            )
        # U1/U2: Startup CLOB reconciliation — sync DB with actual CLOB state
        # before cancelling anything. Catches fills that happened during downtime.
        try:
            await _reconcile_clob_on_startup(exchange)
        except Exception:
            log.exception("Startup: CLOB reconciliation failed (non-fatal)")
    else:
        log.info("V2 OMS: DRY mode — orders simulated, no CLOB calls")

    from v2.oms import OMS
    from v2.position_manager import PositionManager
    from v2.risk_gate import RiskGate

    risk_gate = RiskGate(mode=trade_mode)
    pos_mgr = PositionManager(mode=trade_mode, redis=redis, exchange=exchange)
    if trade_mode == "live":
        pos_mgr.refresh_open_tp_configs()

    # ExitMonitor: real-time TP/resolution checks driven by WebSocket prices
    from v2.exit_monitor import ExitMonitor

    # Running Max Guard (Pillar 1): exceedance model for NO position protection
    _exceedance_model = None
    try:
        from v2.running_max_model import ExceedanceModel

        _exceedance_model = ExceedanceModel.from_db()
        log.info(
            "Running max guard: exceedance model loaded (%d cities)", len(_exceedance_model._deltas)
        )
    except Exception:
        log.warning("Running max guard: failed to load exceedance model — guard disabled")

    exit_monitor = ExitMonitor(
        position_manager=pos_mgr,
        mode=trade_mode,
        exceedance_model=_exceedance_model,
        redis=redis,
    )
    ws_client._exit_monitor = exit_monitor  # Wire WebSocket → ExitMonitor callback

    # BBO Logger: persist WebSocket bid/ask to SQLite for spread analysis (#74)
    from v2.bbo_logger import BboLogger

    bbo_logger = BboLogger()
    ws_client._bbo_logger = bbo_logger  # Wire WebSocket → BboLogger callback

    oms = OMS(
        exchange=exchange,
        mode=trade_mode,
        risk_gate=risk_gate,
        position_manager=pos_mgr,
        redis=redis,
        books=ws_client._books,
        model_server=model_server,
    )

    def _make_exit_submitter(exit_oms):
        loop = asyncio.get_running_loop()

        def _submit(position, *, exit_price, take_pct, exit_reason, wait_for_post=False):
            future = asyncio.run_coroutine_threadsafe(
                exit_oms.submit_position_exit(
                    position,
                    exit_price=exit_price,
                    take_pct=take_pct,
                    exit_reason=exit_reason,
                    wait_for_post=wait_for_post,
                ),
                loop,
            )
            return future.result(timeout=15)

        return _submit

    pos_mgr.set_exit_order_submitter(_make_exit_submitter(oms))
    exit_monitor.set_fallback_exit_handlers(
        get_executable_exit_price=oms.get_executable_exit_price,
        submit_exit_order=oms.submit_position_exit,
    )

    # Parallel dry OMS: shadow simulation alongside live.
    # Same risk gate logic, same filters — but simulated fills for all 44 cities.
    # Gives a proper dry-vs-live comparison when V2_TRADE_MODE=live.
    dry_oms = None
    dry_pos_mgr = None
    if trade_mode == "live":
        dry_risk_gate = RiskGate(mode="dry")
        dry_pos_mgr = PositionManager(mode="dry", redis=redis, exchange=None)
        dry_oms = OMS(
            exchange=None,  # No CLOB calls
            mode="dry",
            risk_gate=dry_risk_gate,
            position_manager=dry_pos_mgr,
            redis=redis,
            books=ws_client._books,
            model_server=model_server,
        )
        dry_pos_mgr.set_exit_order_submitter(_make_exit_submitter(dry_oms))
        log.info("V2 parallel dry OMS active (shadow simulation for all 44 cities)")

    signal_engine = SignalEngine(model_server, redis, bus, oms=oms, dry_oms=dry_oms)
    poller = SmartPoller()

    # ── MM Engine (peer of signal_engine) ──────────────────────────
    from v2 import mm_config as mmcfg

    mm_loop_instance = None
    if mmcfg.MM_ENABLED:
        from v2.mm_engine import QuoteEngine
        from v2.mm_loop import MMLoop
        from v2.mm_oms import MMOrderManager

        mm_oms = MMOrderManager(
            exchange=exchange,  # shared with directional
            risk_gate=None,  # MM has own inventory limits; directional spread gate kills MM quotes
            mode=mmcfg.MM_TRADE_MODE,
            books=ws_client._books,
        )
        quote_engine = QuoteEngine(model_server=model_server)
        mm_loop_instance = MMLoop(
            quote_engine=quote_engine,
            mm_oms=mm_oms,
            redis=redis,
            bus=bus,
            model_server=model_server,
        )
        log.info(
            "MM engine: ENABLED (mode=%s, bankroll=$%.0f)",
            mmcfg.MM_TRADE_MODE,
            mmcfg.MM_BANKROLL_START,
        )
    else:
        log.info("MM engine: DISABLED (MM_ENABLED=false)")

    tasks = [
        asyncio.create_task(signal_engine.run(bus), name="signal_engine"),
        asyncio.create_task(_model_reload_loop(bus, model_server, redis), name="model_reload"),
        asyncio.create_task(_heartbeat_loop(redis), name="heartbeat"),
        asyncio.create_task(_position_lifecycle_loop(redis, pos_mgr), name="position_lifecycle"),
    ]

    # C1: Fill monitor — polls ACKED live orders for fills, creates positions
    if trade_mode == "live":
        tasks.append(asyncio.create_task(oms.fill_monitor_loop(), name="fill_monitor"))
        # Dry positions need their own lifecycle loop when V2 is in live mode.
        # Without this, dry positions accumulate indefinitely (no resolver runs).
        # Safe: dry_pos_mgr has exchange=None and mode='dry' — cannot touch CLOB or live data.
        if dry_pos_mgr:
            tasks.append(
                asyncio.create_task(
                    _position_lifecycle_loop(redis, dry_pos_mgr),
                    name="position_lifecycle_dry",
                )
            )
            # task_factories entry added below after dict is created

    # Add MM loop as peer task
    if mm_loop_instance:
        tasks.append(asyncio.create_task(mm_loop_instance.run(), name="mm_loop"))

    # Collectors + sync bridge both run — collectors fetch from APIs,
    # sync bridge re-hydrates Redis from SQLite as a safety net when
    # smart poller has nothing to fetch and TTLs expire (see REDIS_ISSUES_2026-03-21.md)
    if not skip_collectors:
        tasks.extend(
            [
                asyncio.create_task(
                    run_forecast_collector(redis, bus, poller), name="collector_forecast"
                ),
                asyncio.create_task(run_station_collector(redis, bus), name="collector_station"),
                asyncio.create_task(run_ensemble_collector(redis, bus), name="collector_ensemble"),
                asyncio.create_task(run_market_collector(redis, bus), name="collector_market"),
                asyncio.create_task(run_hrrr_watcher(redis, bus), name="hrrr_watcher"),
            ]
        )
        if v2cfg.V2_METAR_FAST_ENABLED:
            tasks.append(
                asyncio.create_task(
                    run_metar_fast_collector(redis, bus),
                    name="collector_metar_fast",
                )
            )
    else:
        log.info("V2 collectors disabled")
    # Sync bridge always runs — prevents forecast/ensemble TTL blackouts
    tasks.append(asyncio.create_task(bridge.run(), name="sync_bridge"))
    log.info("V2 sync bridge active (safety net for Redis TTL gaps)")

    if not skip_trainer:
        tasks.append(
            asyncio.create_task(trainer_loop(redis, bus, model_server=model_server), name="trainer")
        )

    if not skip_ws:
        tasks.append(asyncio.create_task(ws_client.run(), name="clob_ws"))
        tasks.append(asyncio.create_task(ws_refresh_loop(ws_client), name="ws_refresh"))
        tasks.append(asyncio.create_task(exit_monitor.run(), name="exit_monitor"))
        tasks.append(asyncio.create_task(bbo_logger.run(), name="bbo_logger"))

    # Position price poller: REST fallback for tokens WebSocket misses
    from v2.clob_ws import position_price_poller

    tasks.append(asyncio.create_task(position_price_poller(redis=redis), name="price_poller"))

    # OPS observability — metrics collection + alerting (15min cycle)
    from v2.ops_monitor import ops_metrics_loop

    tasks.append(asyncio.create_task(ops_metrics_loop(redis=redis), name="ops_monitor"))

    # Order revalidation — cancel stale/edge-gone orders every 15 min
    tasks.append(asyncio.create_task(oms.order_revalidation_loop(), name="order_reval"))
    if trade_mode == "live":
        tasks.append(
            asyncio.create_task(
                oms.d1_yes_lotto_revalidation_loop(),
                name="order_reval_d1_yes_lotto",
            )
        )
        tasks.append(
            asyncio.create_task(
                oms.d0_xgb_revalidation_loop(),
                name="order_reval_d0_xgb",
            )
        )
    if dry_oms:
        tasks.append(asyncio.create_task(dry_oms.order_revalidation_loop(), name="order_reval_dry"))

    log.info(
        "V2 running: %d tasks (%s)",
        len(tasks),
        ", ".join(t.get_name() for t in tasks),
    )

    # 5. Wait for shutdown
    shutdown_event = asyncio.Event()

    async def _cancel_live_orders_on_shutdown():
        """C6: Cancel all live CLOB orders on shutdown to prevent orphan fills."""
        if trade_mode != "live":
            return
        try:
            open_orders = await exchange.get_open_orders()
            if open_orders:
                ids = [o.get("id", o.get("orderID", "")) for o in open_orders if o]
                ids = [i for i in ids if i]
                if ids:
                    cancelled = await exchange.cancel_all(ids)
                    log.info("Shutdown: cancelled %d/%d live CLOB orders", cancelled, len(ids))
        except Exception:
            log.exception("Shutdown: failed to cancel live CLOB orders")

    _shutdown_in_progress = False

    def _shutdown(sig):
        nonlocal _shutdown_in_progress
        if _shutdown_in_progress:
            log.warning("Shutdown already in progress, forcing exit")
            return
        _shutdown_in_progress = True
        log.info("Received signal %s, shutting down...", sig)

        async def _graceful_shutdown():
            # Audit fix: await cancel completion before stopping tasks
            await _cancel_live_orders_on_shutdown()
            bus.stop()
            ws_client.stop()
            if mm_loop_instance:
                mm_loop_instance.stop()
            shutdown_event.set()

        asyncio.ensure_future(_graceful_shutdown())

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _shutdown, sig)

    # Map task names to their factory functions for auto-restart
    task_factories = {
        "signal_engine": lambda: signal_engine.run(bus),
        "model_reload": lambda: _model_reload_loop(bus, model_server, redis),
        "heartbeat": lambda: _heartbeat_loop(redis),
        "position_lifecycle": lambda: _position_lifecycle_loop(redis, pos_mgr),
    }
    if not skip_collectors:
        task_factories["collector_forecast"] = lambda: run_forecast_collector(redis, bus, poller)
        task_factories["collector_station"] = lambda: run_station_collector(redis, bus)
        task_factories["collector_ensemble"] = lambda: run_ensemble_collector(redis, bus)
        task_factories["collector_market"] = lambda: run_market_collector(redis, bus)
        if v2cfg.V2_METAR_FAST_ENABLED:
            task_factories["collector_metar_fast"] = lambda: run_metar_fast_collector(redis, bus)
        task_factories["hrrr_watcher"] = lambda: run_hrrr_watcher(redis, bus)
    # Sync bridge always registered (runs alongside collectors as safety net)
    task_factories["sync_bridge"] = lambda: bridge.run()
    if not skip_trainer:
        task_factories["trainer"] = lambda: trainer_loop(redis, bus, model_server=model_server)
    if not skip_ws:
        task_factories["clob_ws"] = lambda: ws_client.run()
        task_factories["ws_refresh"] = lambda: ws_refresh_loop(ws_client)
        task_factories["exit_monitor"] = lambda: exit_monitor.run()
        task_factories["bbo_logger"] = lambda: bbo_logger.run()
    task_factories["price_poller"] = lambda: position_price_poller(redis=redis)
    # C1 audit fix: fill_monitor must auto-restart if it crashes in live mode
    if trade_mode == "live":
        task_factories["fill_monitor"] = lambda: oms.fill_monitor_loop()
    if mm_loop_instance:
        task_factories["mm_loop"] = lambda: mm_loop_instance.run()
    task_factories["ops_monitor"] = lambda: ops_metrics_loop(redis=redis)
    task_factories["order_reval"] = lambda: oms.order_revalidation_loop()
    if trade_mode == "live":
        task_factories["order_reval_d1_yes_lotto"] = lambda: oms.d1_yes_lotto_revalidation_loop()
        task_factories["order_reval_d0_xgb"] = lambda: oms.d0_xgb_revalidation_loop()
    if dry_oms:
        task_factories["order_reval_dry"] = lambda: dry_oms.order_revalidation_loop()
    if dry_pos_mgr:
        task_factories["position_lifecycle_dry"] = lambda: _position_lifecycle_loop(
            redis, dry_pos_mgr
        )

    try:
        # Supervise tasks: restart crashed ones, exit on shutdown signal
        shutdown_task = asyncio.create_task(shutdown_event.wait(), name="shutdown")
        max_restarts = 5  # per task, then give up

        restart_counts: dict[str, int] = {t.get_name(): 0 for t in tasks}

        while not shutdown_event.is_set():
            done, _ = await asyncio.wait(
                tasks + [shutdown_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in done:
                name = task.get_name()
                if name == "shutdown":
                    continue

                # Task completed or crashed — check why
                try:
                    exc = task.exception()
                except asyncio.CancelledError:
                    continue

                if exc:
                    restart_counts[name] = restart_counts.get(name, 0) + 1
                    count = restart_counts[name]
                    if count <= max_restarts and name in task_factories:
                        backoff = min(2**count, 60)
                        log.error(
                            "Task %s crashed (attempt %d/%d), restarting in %ds: %s",
                            name,
                            count,
                            max_restarts,
                            backoff,
                            exc,
                        )
                        await asyncio.sleep(backoff)
                        new_task = asyncio.create_task(task_factories[name](), name=name)
                        tasks = [t for t in tasks if t is not task] + [new_task]
                    else:
                        log.critical(
                            "Task %s exceeded max restarts (%d), shutting down: %s",
                            name,
                            max_restarts,
                            exc,
                        )
                        shutdown_event.set()
                else:
                    # Task returned normally (shouldn't happen for infinite loops)
                    log.warning("Task %s returned unexpectedly, restarting", name)
                    if name in task_factories:
                        new_task = asyncio.create_task(task_factories[name](), name=name)
                        tasks = [t for t in tasks if t is not task] + [new_task]

            if shutdown_event.is_set():
                break

    finally:
        # Cancel remaining tasks with timeout
        for task in tasks:
            if not task.done():
                task.cancel()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=10.0)
        except asyncio.TimeoutError:
            log.warning("Tasks did not terminate within 10s")

        await redis.aclose()
        log.info("V2 process stopped.")


_LOCK_FILE = os.path.expanduser("~/.polymarket_v2.lock")  # Persistent — /tmp can be cleared by OS


def _write_pid(fd: int):
    """Truncate lock file and write current PID (caller must hold flock)."""
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, str(os.getpid()).encode())
    os.fsync(fd)


def _acquire_lock() -> int:
    """Acquire PID lockfile. Returns lock fd or exits if another instance is running.

    Opens WITHOUT O_TRUNC so the incumbent's PID is preserved for the stale check.
    PID is written only after flock succeeds.
    """
    import fcntl

    # Open/create without truncating — preserves incumbent PID for stale check
    fd = os.open(_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        # Lock held by another process — read their PID to check liveness
        try:
            content = os.pread(fd, 32, 0).decode().strip()
            old_pid = int(content)
            os.kill(old_pid, 0)  # signal 0 = check if alive
            log.error(
                "V2 already running (pid=%d). Refusing to start. Remove %s to force.",
                old_pid,
                _LOCK_FILE,
            )
            os.close(fd)
            sys.exit(1)
        except (ValueError, ProcessLookupError, PermissionError):
            # Stale lock — holder is dead. Close our fd and force-acquire.
            os.close(fd)
            log.warning("Stale lockfile found (old process dead). Re-acquiring.")
            fd = os.open(_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                log.error("Cannot acquire lock after stale cleanup. Exiting.")
                os.close(fd)
                sys.exit(1)

    _write_pid(fd)
    log.info("PID lockfile acquired: %s (pid=%d)", _LOCK_FILE, os.getpid())
    return fd


def _release_lock(fd: int):
    """Release PID lockfile.

    Unlocks and closes the fd but does NOT unlink the file.  The next
    _acquire_lock() will open the same inode, flock it, and overwrite the
    PID.  Unlinking here would create a window where a new owner locks the
    file, then this process deletes it, and a third process creates a fresh
    inode — the same class of race that O_TRUNC caused on the acquire side.
    """
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    except OSError:
        pass


def _raise_fd_limit(target: int = 4096) -> tuple[int, int]:
    """Raise the soft FD limit to at least `target`.

    Returns (old_soft, new_soft).  Logs a WARNING if the hard limit
    prevents reaching the target.
    """
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft >= target:
        log.info("FD limit already sufficient: soft=%d hard=%d", soft, hard)
        return soft, soft
    new_soft = min(target, hard)
    resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
    if new_soft < target:
        log.warning("FD limit raised to %d (wanted %d, hard limit=%d)", new_soft, target, hard)
    else:
        log.info("FD limit raised: %d → %d (hard=%d)", soft, new_soft, hard)
    return soft, new_soft


def _log_fd_count():
    """Log current open FD count. Called periodically for observability."""
    try:
        fd_count = len(os.listdir("/dev/fd"))
    except OSError:
        try:
            import subprocess

            result = subprocess.run(
                ["lsof", "-p", str(os.getpid())],
                capture_output=True,
                text=True,
                timeout=5,
            )
            fd_count = max(0, result.stdout.count("\n") - 1)
        except Exception:
            return
    import resource

    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    pct = (fd_count / soft * 100) if soft > 0 else 0
    level = logging.WARNING if pct >= 80 else logging.INFO
    log.log(level, "FD usage: %d / %d (%.0f%%)", fd_count, soft, pct)


if __name__ == "__main__":
    _raise_fd_limit()
    lock_fd = _acquire_lock()
    try:
        skip = "--no-trainer" in sys.argv
        no_ws = "--no-ws" in sys.argv
        no_collectors = "--no-collectors" in sys.argv
        asyncio.run(main(skip_trainer=skip, skip_ws=no_ws, skip_collectors=no_collectors))
    finally:
        _release_lock(lock_fd)
