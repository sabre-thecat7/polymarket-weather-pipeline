"""MM Order Management System — separate state machine for market making.

Shares Exchange and RiskGate with directional OMS, but has its own:
  - State machine (quoting → sent → filled → resolved)
  - Tables (mm_orders, mm_positions, mm_fill_log)
  - Inventory tracking (per-bucket, per-city, portfolio)
  - Dedup (one active quote per city/bucket/side)

Usage:
    mm_oms = MMOrderManager(exchange=exchange, risk_gate=risk_gate, mode="dry")
    result = await mm_oms.post_quote(quote)   # post a new quote
    await mm_oms.cancel_quote(city, bucket, quote_side)  # cancel active quote
    await mm_oms.on_fill(order_id, fill_price, fill_shares, context)  # handle fill
    mm_oms.pull_all()                          # pull all quotes (circuit breaker)
"""

import enum
import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn
from v2 import mm_config as mmcfg
from v2.mm_schema import init_mm_tables

log = logging.getLogger(__name__)


# ── State Machine ──────────────────────────────────────────────────


class MMOrderState(enum.Enum):
    QUOTING = "quoting"  # Quote computed, ready to post
    SENT = "sent"  # Posted to CLOB (live) or logged (dry)
    FILLED = "filled"  # Counterparty traded against us
    CANCELLED = "cancelled"  # We cancelled (requote, pull, inventory)
    RESOLVED = "resolved"  # Binary outcome settled, P&L computed


_MM_TRANSITIONS: dict[MMOrderState, set[MMOrderState]] = {
    MMOrderState.QUOTING: {MMOrderState.SENT, MMOrderState.CANCELLED},
    MMOrderState.SENT: {MMOrderState.FILLED, MMOrderState.CANCELLED},
    MMOrderState.FILLED: {MMOrderState.RESOLVED},
    MMOrderState.RESOLVED: set(),
    MMOrderState.CANCELLED: set(),
}


def _validate_mm_transition(from_s: MMOrderState, to_s: MMOrderState) -> bool:
    return to_s in _MM_TRANSITIONS.get(from_s, set())


# ── Inventory Tracker ──────────────────────────────────────────────


class InventoryTracker:
    """Track MM inventory per bucket and per city from mm_positions."""

    def __init__(self, mode: str = "dry"):
        self.mode = mode
        self._cache: dict[tuple, float] = {}  # (city, bucket) → net USD
        self._city_cache: dict[str, float] = {}  # city → gross USD
        self._total_gross: float = 0.0

    def refresh(self, conn=None) -> None:
        """Reload inventory from mm_positions. Call periodically or after fills."""
        close = False
        if conn is None:
            conn = get_conn("trading")
            close = True
        try:
            # Net per bucket: YES cost_basis is positive, NO is negative
            rows = conn.execute(
                """SELECT city, bucket, side,
                          COALESCE(SUM(cost_basis), 0) as total_cost
                   FROM mm_positions
                   WHERE status = 'open' AND mode = ?
                   GROUP BY city, bucket, side""",
                [self.mode],
            ).fetchall()

            self._cache.clear()
            self._city_cache.clear()
            bucket_net: dict[tuple, float] = {}

            for city, bucket, side, cost in rows:
                key = (city, bucket)
                sign = 1.0 if side == "YES" else -1.0
                bucket_net[key] = bucket_net.get(key, 0.0) + sign * cost

                # City gross = sum of absolute cost_basis
                self._city_cache[city] = self._city_cache.get(city, 0.0) + abs(cost)

            self._cache = bucket_net
            self._total_gross = sum(self._city_cache.values())
        except Exception:
            log.exception("InventoryTracker.refresh failed")
        finally:
            if close:
                conn.close()

    def net_per_bucket(self, city: str, bucket: str) -> float:
        """Net USD exposure for a specific bucket. Positive = long YES."""
        return self._cache.get((city, bucket), 0.0)

    def gross_per_city(self, city: str) -> float:
        """Gross USD exposure across all buckets for a city."""
        return self._city_cache.get(city, 0.0)

    def gross_total(self) -> float:
        """Total gross USD exposure across all cities."""
        return self._total_gross

    def can_quote(self, city: str, bucket: str, quote_side: str) -> tuple[bool, str]:
        """Check if we can post a new quote without breaching limits.

        Args:
            quote_side: 'bid' (we buy YES) or 'ask' (we sell YES / buy NO)

        Returns:
            (allowed, reason). reason is empty string if allowed.
        """
        net = self.net_per_bucket(city, bucket)

        # Bid adds positive exposure, ask adds negative
        if quote_side == "bid" and net >= mmcfg.MAX_NET_PER_BUCKET_USD:
            return False, f"bucket_net={net:.0f} >= limit={mmcfg.MAX_NET_PER_BUCKET_USD}"
        if quote_side == "ask" and net <= -mmcfg.MAX_NET_PER_BUCKET_USD:
            return False, f"bucket_net={net:.0f} <= -limit={mmcfg.MAX_NET_PER_BUCKET_USD}"

        city_gross = self.gross_per_city(city)
        if city_gross >= mmcfg.MAX_GROSS_PER_CITY_USD:
            return False, f"city_gross={city_gross:.0f} >= limit={mmcfg.MAX_GROSS_PER_CITY_USD}"

        # Portfolio-level cap: gross total cannot exceed MM bankroll
        from v2.mm_bankroll import effective_mm_bankroll

        bankroll = effective_mm_bankroll(mode=self.mode)
        if self._total_gross >= bankroll:
            return False, f"portfolio_gross={self._total_gross:.0f} >= bankroll={bankroll:.0f}"

        return True, ""


# ── MMOrderManager ─────────────────────────────────────────────────


class MMOrderManager:
    """MM-specific OMS. Shares Exchange + RiskGate with directional."""

    def __init__(
        self,
        exchange=None,
        risk_gate=None,
        mode: str = None,
        books: dict = None,
    ):
        self.exchange = exchange
        self.risk_gate = risk_gate
        self.mode = mode or mmcfg.MM_TRADE_MODE
        self.books = books or {}  # In-memory L2 books from WebSocket
        self.inventory = InventoryTracker(mode=self.mode)

        # Active quotes: {(city, bucket, quote_side): order_id}
        self._active: dict[tuple, int] = {}

        # Ensure tables exist
        init_mm_tables()
        self.inventory.refresh()
        self._rebuild_active()  # #7: restore active quotes from DB on restart
        log.info(
            "MMOrderManager started: mode=%s, inventory_gross=$%.0f, active_quotes=%d",
            self.mode,
            self.inventory.gross_total(),
            len(self._active),
        )

    def _rebuild_active(self):
        """Restore _active dict from DB on restart (fix #7: stale SENT orders)."""
        conn = get_conn("trading")
        try:
            rows = conn.execute(
                "SELECT id, city, bucket, quote_side FROM mm_orders WHERE status='sent' AND mode=?",
                [self.mode],
            ).fetchall()
            for row in rows:
                self._active[(row[1], row[2], row[3])] = row[0]
            if rows:
                log.info("Rebuilt %d active MM quotes from DB", len(rows))
        except Exception:
            log.exception("_rebuild_active failed")
        finally:
            conn.close()

    async def post_quote(self, quote: dict) -> dict | None:
        """Post a new MM quote (bid or ask).

        Args:
            quote: {city, market_date, bucket, side, quote_side, price, size_usd,
                    shares, fair_value, model_edge, quote_mode, spread_posted,
                    condition_id, clob_token_id, lead_hours}

        Returns:
            Order dict with id and status, or None if rejected.
        """
        city = quote["city"]
        bucket = quote["bucket"]
        qside = quote["quote_side"]
        key = (city, bucket, qside)

        # Dedup: cancel existing quote on same key
        if key in self._active:
            await self.cancel_quote(city, bucket, qside, reason="requote")

        # Inventory check
        allowed, reason = self.inventory.can_quote(city, bucket, qside)
        if not allowed:
            log.debug("MM quote rejected: %s/%s/%s — %s", city, bucket, qside, reason)
            self._log_quote(quote, action="cancel", reason=f"inventory:{reason}")
            return None

        # Risk gate (shared with directional)
        if self.risk_gate:
            passed, rg_reason, _ = self.risk_gate.check(
                quote,
                bid=quote.get("best_bid", 0),
                ask=quote.get("best_ask", 0),
            )
            if not passed:
                log.debug("MM quote rejected by risk gate: %s", rg_reason)
                self._log_quote(quote, action="cancel", reason=f"risk_gate:{rg_reason}")
                return None

        # Create order
        now = datetime.now(timezone.utc).isoformat()
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            cur = conn.execute(
                """INSERT INTO mm_orders
                   (ts, city, market_date, bucket, side, quote_side, price, size_usd,
                    shares, fair_value, model_edge, quote_mode, spread_posted,
                    status, condition_id, clob_token_id, lead_hours, mode,
                    created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    now,
                    city,
                    quote["market_date"],
                    bucket,
                    quote["side"],
                    qside,
                    quote["price"],
                    quote["size_usd"],
                    quote.get("shares"),
                    quote.get("fair_value"),
                    quote.get("model_edge"),
                    quote.get("quote_mode"),
                    quote.get("spread_posted"),
                    MMOrderState.QUOTING.value,
                    quote.get("condition_id"),
                    quote.get("clob_token_id"),
                    quote.get("lead_hours"),
                    self.mode,
                    now,
                    now,
                ],
            )
            order_id = cur.lastrowid
            conn.commit()

            # Transition to SENT
            if self.mode == "live" and self.exchange:
                # Live: post to CLOB with post_only
                resp = await self.exchange.place_order(
                    token_id=quote["clob_token_id"],
                    side=quote["side"],
                    price=quote["price"],
                    size=quote["size_usd"],
                    condition_id=quote.get("condition_id"),
                )
                clob_id = resp.get("orderID") if resp else None
                conn.execute(
                    "UPDATE mm_orders SET status=?, clob_order_id=?, updated_at=? WHERE id=?",
                    [MMOrderState.SENT.value, clob_id, now, order_id],
                )
            else:
                # Dry: mark as sent immediately
                conn.execute(
                    "UPDATE mm_orders SET status=?, updated_at=? WHERE id=?",
                    [MMOrderState.SENT.value, now, order_id],
                )
            conn.commit()

            self._active[key] = order_id
            self._log_quote(quote, action="post", order_id=order_id)

            return {"id": order_id, "status": MMOrderState.SENT.value, "key": key}

        except Exception:
            log.exception("post_quote failed: %s/%s/%s", city, bucket, qside)
            # #3: Clean up orphaned QUOTING row
            try:
                if order_id:
                    conn.execute(
                        "UPDATE mm_orders SET status=?, updated_at=? WHERE id=? AND status=?",
                        [MMOrderState.CANCELLED.value, now, order_id, MMOrderState.QUOTING.value],
                    )
                    conn.commit()
            except Exception:
                pass
            return None
        finally:
            conn.close()

    async def cancel_quote(
        self, city: str, bucket: str, quote_side: str, reason: str = "manual"
    ) -> bool:
        """Cancel an active MM quote."""
        key = (city, bucket, quote_side)
        order_id = self._active.pop(key, None)
        if order_id is None:
            return False

        now = datetime.now(timezone.utc).isoformat()
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")

            # Live: cancel on CLOB
            if self.mode == "live" and self.exchange:
                row = conn.execute(
                    "SELECT clob_order_id FROM mm_orders WHERE id=?", [order_id]
                ).fetchone()
                if row and row[0]:
                    await self.exchange.cancel_order(row[0])

            conn.execute(
                "UPDATE mm_orders SET status=?, updated_at=? WHERE id=?",
                [MMOrderState.CANCELLED.value, now, order_id],
            )
            conn.commit()
            self._log_quote(
                {"city": city, "bucket": bucket, "quote_side": quote_side},
                action="cancel",
                reason=reason,
                order_id=order_id,
            )
            return True
        except Exception:
            log.exception("cancel_quote failed: %s/%s/%s", city, bucket, quote_side)
            return False
        finally:
            conn.close()

    async def on_fill(
        self, order_id: int, fill_price: float, fill_shares: float, context: dict
    ) -> int | None:
        """Handle a fill on an MM order. Creates position + fill_log entry.

        Args:
            order_id: mm_orders.id
            fill_price: actual fill price
            fill_shares: shares filled
            context: snapshot at fill time {fair_value, model_edge, quote_mode,
                     best_bid, best_ask, market_mid, market_spread,
                     seconds_since_metar, metar_temp, seconds_since_nwp,
                     signal_source, calibrated_prob}

        Returns:
            mm_positions.id or None on failure.
        """
        now = datetime.now(timezone.utc).isoformat()
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")

            # Get order details
            conn.row_factory = sqlite3.Row
            order = conn.execute("SELECT * FROM mm_orders WHERE id=?", [order_id]).fetchone()
            conn.row_factory = None
            if not order:
                log.error("on_fill: order %d not found", order_id)
                return None

            o = dict(order)

            # #8: Guard state transition — only fill SENT orders
            if o["status"] != MMOrderState.SENT.value:
                log.warning(
                    "on_fill: order %d status='%s', expected 'sent' — skipping",
                    order_id,
                    o["status"],
                )
                return None

            # Transition order to FILLED (atomic: only if still sent)
            conn.execute(
                "UPDATE mm_orders SET status=?, updated_at=? WHERE id=? AND status=?",
                [MMOrderState.FILLED.value, now, order_id, MMOrderState.SENT.value],
            )

            cost_basis = fill_price * fill_shares

            # Create position
            cur = conn.execute(
                """INSERT INTO mm_positions
                   (order_id, city, market_date, bucket, side, quote_side,
                    entry_price, shares, cost_basis, fair_value_at_fill, quote_mode,
                    status, mode, condition_id, clob_token_id,
                    created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    order_id,
                    o["city"],
                    o["market_date"],
                    o["bucket"],
                    o["side"],
                    o["quote_side"],
                    fill_price,
                    fill_shares,
                    cost_basis,
                    context.get("fair_value"),
                    context.get("quote_mode"),
                    "open",
                    self.mode,
                    o.get("condition_id"),
                    o.get("clob_token_id"),
                    now,
                    now,
                ],
            )
            position_id = cur.lastrowid

            # Write fill log with full context
            mid = context.get("market_mid") or 0
            spread = context.get("market_spread") or 0
            conn.execute(
                """INSERT INTO mm_fill_log
                   (ts, order_id, position_id, city, market_date, bucket, side,
                    quote_side, fill_price, fill_size_usd, fill_shares,
                    fair_value, model_edge, quote_mode, signal_source, calibrated_prob,
                    best_bid, best_ask, market_mid, market_spread,
                    seconds_since_metar, metar_temp_at_fill, seconds_since_nwp,
                    inventory_net_bucket, inventory_gross_city, inventory_gross_total,
                    mode)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    now,
                    order_id,
                    position_id,
                    o["city"],
                    o["market_date"],
                    o["bucket"],
                    o["side"],
                    o["quote_side"],
                    fill_price,
                    cost_basis,
                    fill_shares,
                    context.get("fair_value"),
                    context.get("model_edge"),
                    context.get("quote_mode"),
                    context.get("signal_source"),
                    context.get("calibrated_prob"),
                    context.get("best_bid"),
                    context.get("best_ask"),
                    mid,
                    spread,
                    context.get("seconds_since_metar"),
                    context.get("metar_temp"),
                    context.get("seconds_since_nwp"),
                    self.inventory.net_per_bucket(o["city"], o["bucket"]),
                    self.inventory.gross_per_city(o["city"]),
                    self.inventory.gross_total(),
                    self.mode,
                ],
            )

            conn.commit()

            # Remove from active quotes
            key = (o["city"], o["bucket"], o["quote_side"])
            self._active.pop(key, None)

            # Refresh inventory cache
            self.inventory.refresh(conn)

            log.info(
                "MM fill: %s %s/%s %s @%.2f $%.1f (inv_net=$%.0f)",
                o["quote_side"],
                o["city"],
                o["bucket"],
                o["side"],
                fill_price,
                cost_basis,
                self.inventory.net_per_bucket(o["city"], o["bucket"]),
            )

            # Log quote event
            self._log_quote(
                {"city": o["city"], "bucket": o["bucket"], "quote_side": o["quote_side"]},
                action="fill",
                order_id=order_id,
            )

            return position_id

        except Exception:
            log.exception("on_fill failed for order %d", order_id)
            return None
        finally:
            conn.close()

    async def pull_all(self, reason: str = "circuit_breaker") -> int:
        """Cancel all active MM quotes. Returns count cancelled.

        In live mode, also cancels CLOB orders (#6 fix).
        """
        count = 0
        for key in list(self._active.keys()):
            city, bucket, qside = key
            order_id = self._active.pop(key, None)
            if order_id is None:
                continue
            now = datetime.now(timezone.utc).isoformat()
            conn = None
            try:
                conn = get_conn("trading")
                conn.execute("PRAGMA busy_timeout=5000")

                # Live: cancel on CLOB first
                if self.mode == "live" and self.exchange:
                    row = conn.execute(
                        "SELECT clob_order_id FROM mm_orders WHERE id=?", [order_id]
                    ).fetchone()
                    if row and row[0]:
                        try:
                            await self.exchange.cancel_order(row[0])
                        except Exception:
                            log.warning("pull_all: CLOB cancel failed for %s", row[0])

                conn.execute(
                    "UPDATE mm_orders SET status=?, updated_at=? WHERE id=? AND status=?",
                    [MMOrderState.CANCELLED.value, now, order_id, MMOrderState.SENT.value],
                )
                conn.commit()
                count += 1
            except Exception:
                log.exception("pull_all: failed to cancel order %d", order_id)
            finally:
                if conn:
                    conn.close()

            self._log_quote(
                {"city": city, "bucket": bucket, "quote_side": qside},
                action="pull",
                reason=reason,
                order_id=order_id,
            )

        log.warning("MM pull_all: cancelled %d quotes, reason=%s", count, reason)
        return count

    def active_quote_count(self) -> int:
        """Number of currently active quotes."""
        return len(self._active)

    def _log_quote(
        self, quote: dict, action: str, reason: str = None, order_id: int = None
    ) -> None:
        """Write to mm_quote_log for audit trail."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """INSERT INTO mm_quote_log
                   (ts, city, market_date, bucket, quote_side, action, reason,
                    price, size_usd, fair_value, spread_posted,
                    inventory_net_bucket, clob_order_id, mode)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    datetime.now(timezone.utc).isoformat(),
                    quote.get("city", ""),
                    quote.get("market_date", ""),
                    quote.get("bucket", ""),
                    quote.get("quote_side", ""),
                    action,
                    reason,
                    quote.get("price"),
                    quote.get("size_usd"),
                    quote.get("fair_value"),
                    quote.get("spread_posted"),
                    self.inventory.net_per_bucket(quote.get("city", ""), quote.get("bucket", "")),
                    str(order_id) if order_id else None,
                    self.mode,
                ],
            )
            conn.commit()
        except Exception:
            log.debug("_log_quote failed (non-critical)")
        finally:
            if conn:
                conn.close()
