"""V2 Position Manager (#32).

Creates positions from filled orders. Assigns hybrid exit strategy based on
segment classification. Resolves positions at binary outcome.

Exit strategy (from WAVE7_DESIGN.md):
  - Default: hold to binary resolution ($1 or $0)
  - YES + edge 5-10%: trailing TP at 3x activation, 15% pullback, sell 75%
  - YES + lotto + tail bucket (≤/≥): trailing TP at 8x activation
  - NO + core: trailing TP at 1.5x activation
  - Emergency: exit when model prob < 5%

Compounding handled separately (Story 16).
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

log = logging.getLogger(__name__)

# ── Exit Strategy Config (from WAVE7_DESIGN.md) ──────────────

EXIT_RULES = {
    # segment_name: (activation_mult, pullback_pct, take_pct)
    "yes_edge_5_10": (3.0, 0.15, 0.75),
    "yes_lotto_tail": (8.0, 0.15, 0.75),
    "no_core": (1.5, 0.15, 0.75),
}

# Default: hold to resolution (no trailing TP)
DEFAULT_EXIT = "hold"


# ── Segment Classification ───────────────────────────────────


def classify_exit_segment(side: str, edge: float, price: float, bucket: str) -> str:
    """Classify an order into an exit strategy segment.

    Args:
        side: "YES" or "NO"
        edge: absolute edge value
        price: entry price (token cost)
        bucket: bucket label (e.g., "≥50", "14°C", "42-43")

    Returns:
        Segment name: "yes_edge_5_10", "yes_lotto_tail", "no_core", or "hold"
    """
    abs_edge = abs(edge) if edge else 0
    is_tail = bucket.startswith("≤") or bucket.startswith("≥")
    is_lotto = price < 0.10
    is_core = 0.10 <= price < 0.50

    # YES + edge 5-10% → trail 3x
    if side == "YES" and 0.05 <= abs_edge < 0.10:
        return "yes_edge_5_10"

    # YES + lotto + tail bucket → trail 8x
    if side == "YES" and is_lotto and is_tail:
        return "yes_lotto_tail"

    # NO + core → trail 1.5x
    if side == "NO" and is_core:
        return "no_core"

    return DEFAULT_EXIT


def get_exit_config(segment: str) -> dict:
    """Get exit strategy config for a segment.

    Returns dict with:
        strategy: "trailing_tp" or "hold"
        tp_activation: activation multiplier (e.g., 3.0)
        tp_pullback: pullback percentage (e.g., 0.15)
        tp_take_pct: take percentage (e.g., 0.75)
    """
    if segment in EXIT_RULES:
        act, pb, take = EXIT_RULES[segment]
        return {
            "strategy": "trailing_tp",
            "tp_activation": act,
            "tp_pullback": pb,
            "tp_take_pct": take,
        }
    return {
        "strategy": "hold",
        "tp_activation": None,
        "tp_pullback": None,
        "tp_take_pct": None,
    }


# ── Position Manager ─────────────────────────────────────────


class PositionManager:
    """Creates and manages positions from filled orders."""

    def create_position(self, order: dict) -> int | None:
        """Create a position from a filled order.

        Assigns exit strategy based on segment classification.
        Returns position ID or None on failure.
        """
        segment = classify_exit_segment(
            side=order.get("side", ""),
            edge=order.get("edge", 0),
            price=order.get("price", 0),
            bucket=order.get("bucket", ""),
        )
        exit_cfg = get_exit_config(segment)

        now = datetime.now(timezone.utc).isoformat()
        entry_price = order.get("price", 0)
        shares = order.get("shares", 0)
        cost_basis = entry_price * shares

        conn = None
        try:
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
            cur = conn.execute(
                """INSERT INTO v2_positions
                (order_id, city, market_date, bucket, side, entry_price, shares,
                 cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
                 trail_peak, tp_activated, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'open', ?, ?)""",
                [
                    order.get("id"),
                    order.get("city", ""),
                    order.get("market_date", ""),
                    order.get("bucket", ""),
                    order.get("side", ""),
                    entry_price,
                    shares,
                    cost_basis,
                    segment,
                    exit_cfg["tp_activation"],
                    exit_cfg["tp_pullback"],
                    exit_cfg["tp_take_pct"],
                    entry_price,  # trail_peak starts at entry
                    now,
                    now,
                ],
            )
            conn.commit()
            pos_id = cur.lastrowid

            log.info(
                "Position created: %s %s %s %s, entry=%.3f, shares=%.0f, exit=%s%s",
                order.get("city"),
                order.get("market_date"),
                order.get("bucket"),
                order.get("side"),
                entry_price,
                shares,
                segment,
                f" (act={exit_cfg['tp_activation']}x)" if exit_cfg["tp_activation"] else "",
            )
            return pos_id

        except Exception:
            log.exception("Failed to create position for order %s", order.get("id"))
            return None
        finally:
            if conn:
                conn.close()

    def resolve_position(self, position_id: int, won: bool) -> float | None:
        """Resolve a position at binary outcome.

        Args:
            position_id: v2_positions.id
            won: True if the bucket resolved as winner ($1/share), False ($0)

        Returns:
            P&L amount, or None on failure.
        """
        conn = None
        try:
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
            conn.row_factory = sqlite3.Row
            pos = conn.execute("SELECT * FROM v2_positions WHERE id = ?", [position_id]).fetchone()

            if not pos:
                log.warning("Position %d not found for resolution", position_id)
                return None

            if pos["status"] != "open":
                log.warning(
                    "Position %d already %s, skipping resolution", position_id, pos["status"]
                )
                return None

            shares = pos["shares"]
            cost_basis = pos["cost_basis"]
            resolution_price = 1.0 if won else 0.0
            pnl = (resolution_price * shares) - cost_basis

            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """UPDATE v2_positions
                SET status = 'closed', exit_price = ?, exit_ts = ?,
                    pnl = ?, updated_at = ?
                WHERE id = ?""",
                [resolution_price, now, round(pnl, 2), now, position_id],
            )
            conn.commit()

            log.info(
                "Position resolved: %s %s %s %s → %s, P&L=$%+.0f",
                pos["city"],
                pos["market_date"],
                pos["bucket"],
                pos["side"],
                "WON" if won else "LOST",
                pnl,
            )
            return pnl

        except Exception:
            log.exception("Failed to resolve position %d", position_id)
            return None
        finally:
            if conn:
                conn.close()
