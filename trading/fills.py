"""
Fill tracking and market resolution for Polymarket positions.

Phase 3: Monitors pending orders for fills, detects resolved markets,
and auto-settles positions with realized P&L.

Usage:
    python -m trading.fills              # Check fills + resolutions (dry run)
    python -m trading.fills --live       # Execute settlements
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from trading.positions import PositionManager

log = logging.getLogger(__name__)


class FillTracker:
    """
    Tracks order fills and market resolutions.

    Responsibilities:
        1. Poll CLOB API for order status → update pending positions to open/cancelled
        2. Detect resolved markets → settle positions at final price
    """

    def __init__(self, position_mgr: Optional[PositionManager] = None):
        self.pm = position_mgr or PositionManager()

    # ------------------------------------------------------------------
    # 1. Order fill checking
    # ------------------------------------------------------------------

    def check_fills(self, dry_run: bool = True) -> list[dict]:
        """
        Check positions for order fills via CLOB API.

        Checks both 'pending' positions AND 'open' positions whose
        order_log status is still 'placed' (executor creates positions
        as 'open' immediately — order_log needs separate update).

        Returns list of {position_id, action, details}.
        """
        pending = self._get_pending_positions()
        placed_open = self._get_open_positions_with_placed_orders()

        all_to_check = pending + placed_open
        if not all_to_check:
            return []

        results = []

        if dry_run:
            for pos in all_to_check:
                src = "pending" if pos["status"] == "pending" else "placed"
                print(
                    f"  [DRY] {src} #{pos['id']} {pos['side']} {pos['bucket']} "
                    f"{pos['market_date']} order={pos['order_id'] or 'none'}"
                )
                results.append(
                    {
                        "position_id": pos["id"],
                        "action": src,
                        "details": "dry run — not checking CLOB",
                    }
                )
            return results

        # Live: check CLOB API
        try:
            from trading.executor import _get_clob_client

            client = _get_clob_client()
        except Exception as e:
            log.error("Failed to init CLOB client: %s", e)
            return []

        # Get all open orders and recent trades from CLOB
        try:
            open_orders = client.get_orders()
            open_order_ids = {o.get("id", o.get("orderID", "")): o for o in open_orders}
        except Exception as e:
            log.error("Failed to fetch orders: %s", e)
            open_order_ids = {}

        try:
            recent_trades = client.get_trades()
        except Exception as e:
            log.error("Failed to fetch trades: %s", e)
            recent_trades = []

        # Build set of filled order IDs from trades.
        # Polymarket trades have taker_order_id at top level and
        # maker order_ids nested in maker_orders[].order_id.
        filled_order_ids = set()
        for t in recent_trades:
            # Legacy field check
            oid = t.get("order_id", t.get("orderID", ""))
            if oid and t.get("status") in ("MATCHED", "FILLED", "matched", "filled", "CONFIRMED"):
                filled_order_ids.add(oid)
            # Taker order ID
            taker_oid = t.get("taker_order_id", "")
            if taker_oid:
                filled_order_ids.add(taker_oid)
            # Maker order IDs
            for mo in t.get("maker_orders", []):
                maker_oid = mo.get("order_id", "")
                if maker_oid:
                    filled_order_ids.add(maker_oid)

        for pos in all_to_check:
            order_id = pos.get("order_id")
            is_pending = pos["status"] == "pending"

            if not order_id or order_id == "DRY_RUN":
                if is_pending:
                    self.pm.update_status(pos["id"], "cancelled")
                    print(f"  Cancelled #{pos['id']} (no real order)")
                    results.append(
                        {
                            "position_id": pos["id"],
                            "action": "cancelled",
                            "details": "no order ID",
                        }
                    )
                continue

            # Check if order is still on the book (may be partial or unfilled)
            clob_order = open_order_ids.get(order_id)
            is_on_book = clob_order is not None
            has_trades = order_id in filled_order_ids

            # Determine fill state from CLOB order data
            size_matched = 0.0
            original_size = 0.0
            if clob_order:
                size_matched = float(clob_order.get("size_matched", 0))
                original_size = float(clob_order.get("original_size", clob_order.get("size", 0)))

            if is_on_book and size_matched > 0:
                # PARTIAL FILL: order has some matches but is still live on book
                fill_pct = (size_matched / original_size * 100) if original_size > 0 else 0
                price = float(clob_order.get("price", pos.get("entry_price", 0)))
                filled_usd = size_matched * price

                if is_pending:
                    self.pm.update_status(pos["id"], "open")

                # Update position to reflect actual filled shares and cost
                self._update_position_fill(pos["id"], size_matched, filled_usd)

                # Update order_log status to 'partial'
                self._update_order_log_status(order_id, "partial")
                self._update_order_log_size(order_id, filled_usd)

                print(
                    f"  Partial #{pos['id']} {pos['side']} {pos['bucket']} "
                    f"{pos['market_date']}  {size_matched:.0f}/{original_size:.0f} "
                    f"shares ({fill_pct:.0f}%) ${filled_usd:.2f}"
                )
                results.append(
                    {
                        "position_id": pos["id"],
                        "action": "partial",
                        "details": (
                            f"{size_matched:.0f}/{original_size:.0f} shares "
                            f"({fill_pct:.0f}%) ${filled_usd:.2f}"
                        ),
                    }
                )

            elif not is_on_book and has_trades:
                # FULLY FILLED: order is off the book and has trades
                fill_price = None
                for t in recent_trades:
                    t_oid = t.get("order_id", t.get("orderID", ""))
                    if t_oid == order_id:
                        fill_price = float(t.get("price", 0))
                        break

                if is_pending:
                    self.pm.update_status(pos["id"], "open")
                print(f"  Filled #{pos['id']} {pos['side']} {pos['bucket']} {pos['market_date']}")

                self._update_order_log_status(order_id, "filled")

                if fill_price is not None:
                    self._update_spread_on_fill(order_id, fill_price)

                results.append(
                    {
                        "position_id": pos["id"],
                        "action": "filled",
                        "details": f"order {order_id[:16]}... fully matched",
                    }
                )

            elif is_on_book and size_matched == 0:
                # UNFILLED: order is on the book with zero matches
                label = "pending" if is_pending else "open/unfilled"
                print(f"  Still {label} #{pos['id']} {pos['side']} {pos['bucket']}")
                results.append(
                    {
                        "position_id": pos["id"],
                        "action": "still_pending",
                        "details": "order still in book, 0 matched",
                    }
                )

            else:
                # GONE: order not on book and not in filled_order_ids.
                # But it might have had partial fills before being cancelled!
                # Check trade history for this specific order before giving up.
                from trading.reconcile import check_order_fills

                fill_check = check_order_fills(client, order_id, recent_trades)

                if fill_check["has_fills"]:
                    # Order had fills we missed! Record them.
                    filled_shares = fill_check["shares"]
                    filled_usd = fill_check["cost"]

                    if is_pending:
                        self.pm.update_status(pos["id"], "open")
                    self._update_position_fill(pos["id"], filled_shares, filled_usd)
                    self._update_order_log_status(order_id, "filled")
                    self._update_order_log_size(order_id, filled_usd)

                    print(
                        f"  Recovered fills #{pos['id']} {pos['side']} {pos['bucket']} "
                        f"{pos['market_date']} — {filled_shares:.0f} shares "
                        f"${filled_usd:.2f} ({fill_check['n_fills']} trades)"
                    )
                    results.append(
                        {
                            "position_id": pos["id"],
                            "action": "recovered_fill",
                            "details": (
                                f"{filled_shares:.0f} shares ${filled_usd:.2f} "
                                f"from {fill_check['n_fills']} trades"
                            ),
                        }
                    )
                elif is_pending:
                    self.pm.update_status(pos["id"], "cancelled")
                    print(f"  Cancelled #{pos['id']} (order not found in CLOB)")
                    results.append(
                        {
                            "position_id": pos["id"],
                            "action": "cancelled",
                            "details": "order not found — expired or cancelled",
                        }
                    )
                else:
                    # Truly gone with no fills — cancel both.
                    self._update_order_log_status(order_id, "cancelled")
                    self.pm.update_status(pos["id"], "cancelled")
                    print(
                        f"  Order gone #{pos['id']} {pos['side']} {pos['bucket']} "
                        f"— order_log + position → cancelled"
                    )
                    results.append(
                        {
                            "position_id": pos["id"],
                            "action": "cancelled",
                            "details": "order not found, no trades — position cancelled",
                        }
                    )

        return results

    def _update_position_fill(self, position_id: int, filled_shares: float, filled_usd: float):
        """Update position with actual filled shares, cost basis, and avg entry price.

        CLOB-first: entry_price is updated to the weighted average fill price
        (cost_basis / shares) so that TP levels reflect actual fill prices,
        not the original order price.
        """
        if filled_shares <= 0 or filled_usd <= 0:
            log.warning(
                "Skipping position fill update #%d: shares=%.2f, usd=%.2f",
                position_id,
                filled_shares,
                filled_usd,
            )
            return
        try:
            conn = self.pm._conn()
            try:
                avg_entry = filled_usd / filled_shares
                # Recompute TP from actual avg fill price (house money: 3x avg entry)
                from trading.risk import compute_initial_tp_sl

                # We don't have model_fair_value here, but TP only depends on entry_price
                tp, sl = compute_initial_tp_sl(avg_entry, avg_entry, "YES")

                conn.execute(
                    "UPDATE positions SET shares = ?, cost_basis = ?, "
                    "entry_price = ?, tp_price = ?, sl_price = ?, "
                    "updated_ts = datetime('now') WHERE id = ?",
                    [filled_shares, filled_usd, avg_entry, tp, sl, position_id],
                )
                conn.commit()
                log.info(
                    "Position #%d updated: %.0f shares, $%.2f, avg_entry=$%.4f, TP=$%.3f",
                    position_id,
                    filled_shares,
                    filled_usd,
                    avg_entry,
                    tp,
                )
            finally:
                conn.close()
        except Exception as e:
            log.warning("Failed to update position fill: %s", e)

    def _update_order_log_size(self, order_id: str, filled_usd: float):
        """Update order_log size_usd to reflect actual filled amount."""
        try:
            conn = sqlite3.connect(self.pm.db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                conn.execute(
                    "UPDATE order_log SET size_usd = ? WHERE order_id = ?",
                    [filled_usd, order_id],
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            log.warning("Failed to update order_log size: %s", e)

    def _update_order_log_status(self, order_id: str, status: str):
        """Update order_log status (e.g., 'placed' → 'filled')."""
        try:
            conn = sqlite3.connect(self.pm.db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                cur = conn.execute(
                    "UPDATE order_log SET status = ? WHERE order_id = ?",
                    [status, order_id],
                )
                conn.commit()
                if cur.rowcount:
                    log.info("order_log %s → %s", order_id[:16], status)
                else:
                    log.debug("order_log no row for %s", order_id[:16])
            finally:
                conn.close()
        except Exception as e:
            log.warning("Failed to update order_log status: %s", e)

    def _update_spread_on_fill(self, order_id: str, fill_price: float):
        """Update spread_log with actual fill price and compute slippage."""
        try:
            conn = sqlite3.connect(self.pm.db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                conn.execute(
                    """
                    UPDATE spread_log
                    SET fill_price = ?, slippage = ? - signal_price, status = 'filled'
                    WHERE order_id = ?
                """,
                    [fill_price, fill_price, order_id],
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            log.warning("Failed to update spread_log on fill: %s", e)

    def _get_pending_positions(self) -> list[dict]:
        """Get positions with status = 'pending'."""
        conn = self.pm._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM positions WHERE status = 'pending' ORDER BY created_ts",
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def _get_open_positions_with_placed_orders(self) -> list[dict]:
        """Get 'open' positions whose order_log status is 'placed' or 'partial'.

        The executor creates positions as 'open' immediately on order submission,
        but the order_log stays 'placed' until the CLOB confirms the fill.
        Partial fills also need re-checking to update fill progress.
        """
        conn = self.pm._conn()
        try:
            rows = conn.execute(
                """SELECT p.* FROM positions p
                   JOIN order_log o ON o.order_id = p.order_id
                   WHERE p.status = 'open'
                   AND o.status IN ('placed', 'partial')
                   AND p.order_id IS NOT NULL
                   AND p.order_id != 'DRY_RUN'
                   ORDER BY p.created_ts""",
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 1b. Stale order repricing
    # ------------------------------------------------------------------

    # Reprice if our order is >5% below best ask or >3 ticks away.
    REPRICE_PCT_THRESHOLD = 0.05
    REPRICE_TICK_THRESHOLD = 3
    # Don't reprice if remaining edge is below this (signal is stale).
    REPRICE_MIN_EDGE = 0.03

    def reprice_stale_orders(self, client, open_order_ids: dict) -> list[dict]:
        """Cancel and re-place orders that have drifted too far from the market.

        For each unfilled/partial order still on the book:
        1. Fetch current best ask for the token
        2. If order price is stale (too far below ask), cancel and re-place
        3. Only reprice if signal still has positive edge at new price

        Args:
            client: Initialized CLOB client.
            open_order_ids: Dict of order_id -> CLOB order data (from check_fills).

        Returns list of {position_id, action, old_price, new_price, details}.
        """
        from trading.executor import SLIPPAGE_PCT

        results = []

        # Get positions with orders still on the book
        positions = self._get_open_positions_with_placed_orders()
        if not positions:
            return results

        for pos in positions:
            order_id = pos.get("order_id")
            if not order_id or order_id not in open_order_ids:
                continue

            clob_order = open_order_ids[order_id]
            order_price = float(clob_order.get("price", 0))
            token_id = pos.get("token_id")
            if not token_id or order_price <= 0 or order_price > 1.0:
                continue

            # Get current book for this token
            try:
                book = client.get_order_book(token_id)
            except Exception as e:
                log.debug("Can't fetch book for reprice check: %s", e)
                continue

            asks = book.asks or []
            if not asks:
                continue
            best_ask = float(asks[0].price)

            if best_ask <= 0 or best_ask <= order_price:
                continue  # Our order is at or above ask — should fill soon

            # Check if order is stale
            pct_gap = (best_ask - order_price) / best_ask
            tick_size = 0.01
            tick_gap = (best_ask - order_price) / tick_size if tick_size > 0 else 0

            if pct_gap < self.REPRICE_PCT_THRESHOLD and tick_gap < self.REPRICE_TICK_THRESHOLD:
                continue  # Close enough — let it fill naturally

            # Check if signal still has edge at new price
            side = pos["side"]
            new_price = round(best_ask * (1 + SLIPPAGE_PCT), 4)
            new_price = min(new_price, 0.99)

            # For YES: edge = our_prob - mkt_prob, new mkt_prob = new_price
            # For NO: edge = mkt_prob - our_prob, new mkt_prob = 1 - new_price
            # We stored model_fair_value on the position — use it
            model_fv = pos.get("model_fair_value")
            if model_fv is None:
                continue  # Can't evaluate edge without model fair value

            if side == "YES":
                remaining_edge = model_fv - new_price
            else:
                remaining_edge = (1.0 - model_fv) - new_price

            if remaining_edge < self.REPRICE_MIN_EDGE:
                log.info(
                    "Reprice skip #%d %s %s: edge %.1f%% < %.0f%% at new price $%.3f",
                    pos["id"],
                    side,
                    pos["bucket"],
                    remaining_edge * 100,
                    self.REPRICE_MIN_EDGE * 100,
                    new_price,
                )
                continue

            # Calculate new shares for remaining unfilled amount
            size_matched = float(clob_order.get("size_matched", 0))
            original_size = float(clob_order.get("original_size", clob_order.get("size", 0)))
            remaining_shares = original_size - size_matched
            remaining_usd = remaining_shares * order_price  # original cost of unfilled portion

            # Re-compute shares at new price
            new_shares = round(remaining_usd / new_price, 2) if new_price > 0 else 0
            if new_shares < 5:  # Polymarket minimum
                log.info(
                    "Reprice skip #%d: %.1f shares below minimum at new price",
                    pos["id"],
                    new_shares,
                )
                continue

            # Cancel old order
            try:
                client.cancel(order_id)
                log.info("Cancelled stale order %s for reprice", order_id[:16])
            except Exception as e:
                log.error("Failed to cancel order %s for reprice: %s", order_id[:16], e)
                continue

            # Place new order
            try:
                from py_clob_client.clob_types import (
                    OrderArgs,
                    OrderType,
                    PartialCreateOrderOptions,
                )
                from py_clob_client.order_builder.constants import BUY

                # Round to tick
                def round_to_tick(p):
                    if tick_size <= 0:
                        return round(p, 3)
                    return round(round(p / tick_size) * tick_size, 4)

                new_price = round_to_tick(new_price)
                new_shares = round(remaining_usd / new_price, 2) if new_price > 0 else 0

                order_args = OrderArgs(
                    token_id=token_id,
                    price=new_price,
                    size=new_shares,
                    side=BUY,
                )
                options = PartialCreateOrderOptions(
                    tick_size=str(tick_size),
                    neg_risk=True,
                )
                order = client.create_order(order_args, options=options)
                resp = client.post_order(order, OrderType.GTC)
                new_order_id = resp.get("orderID", resp.get("id", str(resp)))

                # Update position with new order
                self._update_position_order(pos["id"], new_order_id, new_price)
                # Update order_log: old order → repriced, log new order
                self._update_order_log_status(order_id, "repriced")
                self._log_repriced_order(pos, new_order_id, new_price, remaining_usd)

                print(
                    f"  Repriced #{pos['id']} {side} {pos['bucket']} "
                    f"${order_price:.3f} → ${new_price:.3f} "
                    f"(ask=${best_ask:.3f}, edge={remaining_edge:+.1%}, "
                    f"{new_shares:.0f} shares)"
                )
                results.append(
                    {
                        "position_id": pos["id"],
                        "action": "repriced",
                        "old_price": order_price,
                        "new_price": new_price,
                        "details": (
                            f"${order_price:.3f} → ${new_price:.3f}, edge={remaining_edge:+.1%}"
                        ),
                    }
                )

            except Exception as e:
                log.error(
                    "Reprice failed for #%d (order cancelled but new order failed!): %s",
                    pos["id"],
                    e,
                )
                # Mark old order as cancelled — position stays open with no active order
                self._update_order_log_status(order_id, "cancelled")
                results.append(
                    {
                        "position_id": pos["id"],
                        "action": "reprice_failed",
                        "details": f"cancel ok but new order failed: {e}",
                    }
                )

        return results

    def _update_position_order(self, position_id: int, new_order_id: str, new_price: float):
        """Update position with new order ID and entry price after reprice."""
        try:
            conn = self.pm._conn()
            try:
                conn.execute(
                    "UPDATE positions SET order_id = ?, entry_price = ?, "
                    "updated_ts = datetime('now') WHERE id = ?",
                    [new_order_id, new_price, position_id],
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            log.warning("Failed to update position order: %s", e)

    def _log_repriced_order(self, pos: dict, new_order_id: str, new_price: float, size_usd: float):
        """Log the new repriced order to order_log."""
        try:
            conn = sqlite3.connect(self.pm.db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                conn.execute(
                    "INSERT INTO order_log (market_date, bucket, side, price, size_usd, "
                    "order_id, status, city, edge, lead_hours) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        pos["market_date"],
                        pos["bucket"],
                        pos["side"],
                        new_price,
                        size_usd,
                        new_order_id,
                        "placed",
                        pos.get("city", "NYC"),
                        None,
                        None,
                    ],
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            log.warning("Failed to log repriced order: %s", e)

    # ------------------------------------------------------------------
    # 2. Market resolution detection
    # ------------------------------------------------------------------

    def check_resolutions(self, dry_run: bool = True) -> list[dict]:
        """
        Check if any open positions are in resolved markets.

        Detection methods (in order):
            1. Market date is in the past → market should be resolved
            2. Latest snapshot price at extremes (≥0.95 or ≤0.05) → likely resolved
            3. Gamma API shows market as closed (if available)

        Returns list of {position_id, action, resolution_price, pnl}.
        """
        positions = self.pm.get_open_positions()
        if not positions:
            return []

        today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        results = []

        for pos in positions:
            if pos["status"] == "pending":
                continue  # Skip pending — handled by check_fills

            market_date = pos["market_date"]
            # Only check markets that are past their date
            if market_date >= today:
                continue

            # Get the final price from snapshots
            resolution = self._detect_resolution(pos, today)
            if not resolution:
                continue

            final_price = resolution["final_price"]
            pnl = (final_price - pos["entry_price"]) * pos["shares"]

            prefix = "[DRY] " if dry_run else ""
            print(
                f"  {prefix}RESOLVED #{pos['id']} {pos['side']} {pos['bucket']} "
                f"{pos['market_date']}  "
                f"entry=${pos['entry_price']:.3f} final=${final_price:.3f}  "
                f"pnl=${pnl:+.2f}  ({resolution['method']})"
            )

            if not dry_run:
                self.pm.record_exit(
                    pos["id"],
                    exit_type="resolved",
                    exit_price=final_price,
                    shares_exited=pos["shares"],
                    pnl=pnl,
                )

            results.append(
                {
                    "position_id": pos["id"],
                    "action": "resolved",
                    "resolution_price": final_price,
                    "pnl": round(pnl, 2),
                    "method": resolution["method"],
                }
            )

        return results

    def _detect_resolution(self, pos: dict, today: str) -> Optional[dict]:
        """
        Detect if a position's market has resolved.

        Returns dict with final_price and method, or None if not resolved.
        """
        conn = sqlite3.connect(self.pm.db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            # Method 1: Check latest snapshot price
            row = conn.execute(
                """
                SELECT yes_price, lifecycle, fetch_ts
                FROM market_snapshots
                WHERE condition_id = ?
                ORDER BY fetch_ts DESC LIMIT 1
            """,
                [pos["condition_id"]],
            ).fetchone()

            if not row:
                return None

            yes_price = row[0]
            lifecycle = row[1]

            # Get price relevant to our position side
            if pos["side"] == "YES":
                final_price = yes_price
            else:
                final_price = 1.0 - yes_price if yes_price is not None else None

            if final_price is None:
                return None

            # Check if price is at resolution extremes
            if yes_price >= 0.98 or yes_price <= 0.02:
                # Snap to 0 or 1 for clean resolution
                if yes_price >= 0.98:
                    resolved_yes = 1.0
                else:
                    resolved_yes = 0.0

                if pos["side"] == "YES":
                    final_price = resolved_yes
                else:
                    final_price = 1.0 - resolved_yes

                return {"final_price": final_price, "method": "price_extreme"}

            # Method 2: Check if lifecycle is RESOLVED in snapshot
            if lifecycle and lifecycle.upper() == "RESOLVED":
                return {"final_price": final_price, "method": "lifecycle_resolved"}

            # Method 3 removed: Previously snapped 0.85/0.15 to 0/1, which could
            # prematurely resolve positions still trading. Method 1 (≥0.95/≤0.05)
            # catches true extremes. Method 4 below handles stale markets.

            # If market date is >2 days past, force resolve at current price
            market_dt = datetime.strptime(pos["market_date"], "%Y-%m-%d")
            if (
                datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None) - market_dt
            ).days >= 2:
                return {"final_price": final_price, "method": "past_date_forced"}

            return None

        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 3. Combined check
    # ------------------------------------------------------------------

    def run_all(self, dry_run: bool = True) -> dict:
        """Run fill checks, reprice stale orders, and resolution checks."""
        print(f"--- Fill Check {'[DRY]' if dry_run else '[LIVE]'} ---")
        fills = self.check_fills(dry_run)
        if not fills:
            print("  No pending orders.")

        # Reprice stale orders (live only)
        reprices = []
        if not dry_run:
            print("\n--- Reprice Check ---")
            try:
                from trading.executor import _get_clob_client

                client = _get_clob_client()
                open_orders = client.get_orders()
                open_order_ids = {o.get("id", o.get("orderID", "")): o for o in open_orders}
                reprices = self.reprice_stale_orders(client, open_order_ids)
                if not reprices:
                    print("  No stale orders to reprice.")
            except Exception as e:
                log.error("Reprice check failed: %s", e)

        print(f"\n--- Resolution Check {'[DRY]' if dry_run else '[LIVE]'} ---")
        resolutions = self.check_resolutions(dry_run)
        if not resolutions:
            print("  No resolved markets.")

        return {
            "fills": fills,
            "reprices": reprices,
            "resolutions": resolutions,
            "n_filled": sum(1 for f in fills if f["action"] == "filled"),
            "n_partial": sum(1 for f in fills if f["action"] == "partial"),
            "n_repriced": sum(1 for r in reprices if r["action"] == "repriced"),
            "n_cancelled": sum(1 for f in fills if f["action"] == "cancelled"),
            "n_resolved": len(resolutions),
            "total_resolution_pnl": sum(r.get("pnl", 0) for r in resolutions),
        }


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------


def main():
    dry_run = "--live" not in sys.argv

    print(f"=== Fill & Resolution Tracker {'[DRY RUN]' if dry_run else '[LIVE]'} ===\n")

    tracker = FillTracker()
    result = tracker.run_all(dry_run)

    print(
        f"\nSummary: {result['n_filled']} filled, "
        f"{result['n_cancelled']} cancelled, "
        f"{result['n_resolved']} resolved"
    )
    if result["n_resolved"]:
        print(f"Resolution P&L: ${result['total_resolution_pnl']:+.2f}")

    # Show current positions
    print()
    tracker.pm.print_positions()
    print()
    tracker.pm.print_pnl()


if __name__ == "__main__":
    main()
