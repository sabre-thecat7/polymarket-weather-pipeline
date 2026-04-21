"""
Position lifecycle manager for Polymarket weather trading.

Tracks positions from order → fill → monitor → exit (TP/SL/resolved).
Provides deduplication, deployed capital tracking, and P&L computation.
"""

import logging
import os
import sqlite3
import sys
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_path

log = logging.getLogger(__name__)


class PositionManager:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or get_path("trading")

    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    # ------------------------------------------------------------------
    # Deduplication
    # ------------------------------------------------------------------

    def has_position(self, market_date: str, bucket: str, side: str, city: str = "NYC") -> bool:
        """Check if we already have an active position on this bucket."""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT id, status FROM positions "
                "WHERE market_date = ? AND city = ? AND bucket = ? AND side = ? "
                "AND status NOT IN ('closed', 'resolved', 'cancelled')",
                [market_date, city, bucket, side],
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def has_opposing_position(
        self, market_date: str, bucket: str, side: str, city: str = "NYC"
    ) -> bool:
        """Check if there's an active position on the OTHER side of this bucket.

        Prevents hedge-to-zero: holding both YES and NO on the same bucket
        guarantees a net loss equal to the spread paid.
        """
        opposite = "NO" if side == "YES" else "YES"
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT id, status FROM positions "
                "WHERE market_date = ? AND city = ? AND bucket = ? AND side = ? "
                "AND status NOT IN ('closed', 'resolved', 'cancelled')",
                [market_date, city, bucket, opposite],
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Create / Update
    # ------------------------------------------------------------------

    def create_position(
        self,
        market_date: str,
        bucket: str,
        condition_id: str,
        token_id: str,
        side: str,
        entry_price: float,
        shares: float,
        cost_basis: float,
        order_id: Optional[str] = None,
        model_fair_value: Optional[float] = None,
        tp_price: Optional[float] = None,
        sl_price: Optional[float] = None,
        city: str = "NYC",
    ) -> int:
        """
        Create a new position. Returns the position ID.
        Raises sqlite3.IntegrityError if position already exists (dedup).
        """
        conn = self._conn()
        try:
            cur = conn.execute(
                "INSERT INTO positions "
                "(market_date, city, bucket, condition_id, token_id, side, "
                "entry_price, shares, cost_basis, order_id, status, "
                "model_fair_value, tp_price, sl_price, trail_high) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)",
                [
                    market_date,
                    city,
                    bucket,
                    condition_id,
                    token_id,
                    side,
                    entry_price,
                    shares,
                    cost_basis,
                    order_id,
                    model_fair_value,
                    tp_price,
                    sl_price,
                    entry_price,
                ],
            )
            conn.commit()
            pos_id = cur.lastrowid
            log.info(
                "Position created: #%d %s %s %s @ %.3f (%d shares, $%.2f)",
                pos_id,
                side,
                bucket,
                market_date,
                entry_price,
                shares,
                cost_basis,
            )
            return pos_id
        finally:
            conn.close()

    def update_status(self, position_id: int, status: str):
        """Update position status."""
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE positions SET status = ?, updated_ts = datetime('now') WHERE id = ?",
                [status, position_id],
            )
            conn.commit()
        finally:
            conn.close()

    def update_trail(
        self, position_id: int, current_price: float, tp_price: float, sl_price: float
    ):
        """Update trailing high and TP/SL prices."""
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE positions SET trail_high = ?, tp_price = ?, sl_price = ?, "
                "updated_ts = datetime('now') WHERE id = ?",
                [current_price, tp_price, sl_price, position_id],
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Exits
    # ------------------------------------------------------------------

    def record_exit(
        self,
        position_id: int,
        exit_type: str,
        exit_price: float,
        shares_exited: float,
        pnl: float,
        order_id: Optional[str] = None,
    ):
        """Record a partial or full exit."""
        conn = self._conn()
        try:
            # Guard: don't exit already-closed positions (prevents duplicate exits
            # when risk monitor / intraday loop re-processes after scheduler restart)
            pos = conn.execute(
                "SELECT shares, cost_basis, status FROM positions WHERE id = ?",
                [position_id],
            ).fetchone()

            if not pos or pos["status"] == "closed" or pos["shares"] <= 0.01:
                log.warning(
                    "Skipping exit on closed position #%d (status=%s, shares=%.2f)",
                    position_id,
                    pos["status"] if pos else "NOT_FOUND",
                    pos["shares"] if pos else 0,
                )
                return

            conn.execute(
                "INSERT INTO exits "
                "(position_id, exit_type, exit_price, shares_exited, pnl, order_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [position_id, exit_type, exit_price, shares_exited, pnl, order_id],
            )

            remaining_shares = pos["shares"] - shares_exited
            if remaining_shares <= 0.01:
                # Fully closed
                conn.execute(
                    "UPDATE positions SET shares = 0, cost_basis = 0, "
                    "status = 'closed', updated_ts = datetime('now') WHERE id = ?",
                    [position_id],
                )
            else:
                # Partial exit — reduce cost_basis proportionally
                ratio = remaining_shares / pos["shares"]
                new_cost = pos["cost_basis"] * ratio
                conn.execute(
                    "UPDATE positions SET shares = ?, cost_basis = ?, "
                    "status = 'partial_exit', updated_ts = datetime('now') "
                    "WHERE id = ?",
                    [remaining_shares, new_cost, position_id],
                )

            conn.commit()
            log.info(
                "Exit recorded: position #%d %s %.0f shares @ %.3f pnl=$%.2f",
                position_id,
                exit_type,
                shares_exited,
                exit_price,
                pnl,
            )
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def get_open_positions(self) -> list[dict]:
        """All positions with status in ('open', 'partial_exit', 'pending')."""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM positions "
                "WHERE status IN ('open', 'partial_exit', 'pending') "
                "ORDER BY market_date, bucket",
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_positions_for_date(self, market_date: str, city: str = "NYC") -> list[dict]:
        """All positions for a specific market date."""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM positions WHERE market_date = ? AND city = ? ORDER BY bucket",
                [market_date, city],
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_deployed_capital(self, exclude_date: Optional[str] = None) -> float:
        """Sum of cost_basis for active positions."""
        conn = self._conn()
        try:
            query = (
                "SELECT COALESCE(SUM(cost_basis), 0) FROM positions "
                "WHERE status IN ('open', 'partial_exit', 'pending')"
            )
            params = []
            if exclude_date:
                query += " AND market_date != ?"
                params.append(exclude_date)
            row = conn.execute(query, params).fetchone()
            return float(row[0])
        finally:
            conn.close()

    def get_pnl_summary(self) -> dict:
        """Compute realized P&L from exits table."""
        conn = self._conn()
        try:
            row = conn.execute("SELECT COALESCE(SUM(pnl), 0), COUNT(*) FROM exits").fetchone()
            total_pnl = float(row[0])
            n_exits = row[1]

            # Breakdown by exit type
            by_type = conn.execute(
                "SELECT exit_type, SUM(pnl), COUNT(*) FROM exits "
                "GROUP BY exit_type ORDER BY exit_type"
            ).fetchall()

            return {
                "total_pnl": round(total_pnl, 2),
                "n_exits": n_exits,
                "by_type": {r[0]: {"pnl": round(r[1], 2), "count": r[2]} for r in by_type},
            }
        finally:
            conn.close()

    def get_position_detail(self, position_id: int) -> Optional[dict]:
        """Get full position detail with exits."""
        conn = self._conn()
        try:
            pos = conn.execute("SELECT * FROM positions WHERE id = ?", [position_id]).fetchone()
            if not pos:
                return None
            result = dict(pos)
            exits = conn.execute(
                "SELECT * FROM exits WHERE position_id = ? ORDER BY ts",
                [position_id],
            ).fetchall()
            result["exits"] = [dict(e) for e in exits]
            return result
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Display
    # ------------------------------------------------------------------

    def print_positions(self):
        """Print all active positions."""
        positions = self.get_open_positions()
        if not positions:
            print("No open positions.")
            return

        print(
            f"{'ID':>4}  {'Date':<12} {'Side':>4}  {'Bucket':<10} "
            f"{'Entry':>6} {'Shares':>7} {'Cost':>7} {'TP':>6} {'SL':>6} "
            f"{'Trail':>6} {'Status':<14}"
        )
        print("-" * 95)

        total_cost = 0
        for p in positions:
            tp = f"{p['tp_price']:.2f}" if p["tp_price"] else "  --"
            sl = f"{p['sl_price']:.2f}" if p["sl_price"] else "  --"
            th = f"{p['trail_high']:.2f}" if p["trail_high"] else "  --"
            print(
                f"{p['id']:>4}  {p['market_date']:<12} {p['side']:>4}  "
                f"{p['bucket']:<10} {p['entry_price']:>5.3f} "
                f"{p['shares']:>7.0f} ${p['cost_basis']:>6.2f} "
                f"{tp:>6} {sl:>6} {th:>6} {p['status']:<14}"
            )
            total_cost += p["cost_basis"]

        print(f"\nTotal deployed: ${total_cost:.2f}")

    def print_pnl(self):
        """Print P&L summary."""
        pnl = self.get_pnl_summary()
        print(f"Realized P&L: ${pnl['total_pnl']:.2f}  ({pnl['n_exits']} exits)")
        for exit_type, info in pnl["by_type"].items():
            print(f"  {exit_type:<12} ${info['pnl']:>+7.2f}  ({info['count']} trades)")
