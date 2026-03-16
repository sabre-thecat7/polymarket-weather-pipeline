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

        # Build set of filled order IDs from trades
        filled_order_ids = set()
        for t in recent_trades:
            oid = t.get("order_id", t.get("orderID", ""))
            if oid and t.get("status") in ("MATCHED", "FILLED", "matched", "filled"):
                filled_order_ids.add(oid)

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

            if order_id in filled_order_ids:
                # Order was filled — get fill price from trades
                fill_price = None
                for t in recent_trades:
                    t_oid = t.get("order_id", t.get("orderID", ""))
                    if t_oid == order_id:
                        fill_price = float(t.get("price", 0))
                        break

                if is_pending:
                    self.pm.update_status(pos["id"], "open")
                print(f"  Filled #{pos['id']} {pos['side']} {pos['bucket']} {pos['market_date']}")

                # Update order_log status from 'placed' to 'filled'
                self._update_order_log_status(order_id, "filled")

                # Update spread_log with actual fill price and slippage
                if fill_price is not None:
                    self._update_spread_on_fill(order_id, fill_price)

                results.append(
                    {
                        "position_id": pos["id"],
                        "action": "filled",
                        "details": f"order {order_id[:16]}... matched",
                    }
                )
            elif order_id in open_order_ids:
                # Order still open on the book — not yet filled
                label = "pending" if is_pending else "open/unfilled"
                print(f"  Still {label} #{pos['id']} {pos['side']} {pos['bucket']}")
                results.append(
                    {
                        "position_id": pos["id"],
                        "action": "still_pending",
                        "details": "order still in book",
                    }
                )
            else:
                # Order not in open or trades — likely expired/cancelled
                if is_pending:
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
                    # Position is 'open' but order vanished — mark order as cancelled
                    # but keep position open (may have been partially filled)
                    self._update_order_log_status(order_id, "cancelled")
                    print(
                        f"  Order gone #{pos['id']} {pos['side']} {pos['bucket']} — order_log → cancelled"
                    )
                    results.append(
                        {
                            "position_id": pos["id"],
                            "action": "order_cancelled",
                            "details": "order not found in CLOB — position kept open",
                        }
                    )

        return results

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
        """Get 'open' positions whose order_log status is still 'placed'.

        The executor creates positions as 'open' immediately on order submission,
        but the order_log stays 'placed' until the CLOB confirms the fill.
        This method finds those positions so we can update order_log.
        """
        conn = self.pm._conn()
        try:
            rows = conn.execute(
                """SELECT p.* FROM positions p
                   JOIN order_log o ON o.order_id = p.order_id
                   WHERE p.status = 'open'
                   AND o.status = 'placed'
                   AND p.order_id IS NOT NULL
                   AND p.order_id != 'DRY_RUN'
                   ORDER BY p.created_ts""",
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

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
            if yes_price >= 0.95 or yes_price <= 0.05:
                # Snap to 0 or 1 for clean resolution
                if yes_price >= 0.95:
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
        """Run fill checks and resolution checks."""
        print(f"--- Fill Check {'[DRY]' if dry_run else '[LIVE]'} ---")
        fills = self.check_fills(dry_run)
        if not fills:
            print("  No pending orders.")

        print(f"\n--- Resolution Check {'[DRY]' if dry_run else '[LIVE]'} ---")
        resolutions = self.check_resolutions(dry_run)
        if not resolutions:
            print("  No resolved markets.")

        return {
            "fills": fills,
            "resolutions": resolutions,
            "n_filled": sum(1 for f in fills if f["action"] == "filled"),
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
