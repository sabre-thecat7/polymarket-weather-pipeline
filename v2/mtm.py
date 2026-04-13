"""Canonical mark-to-market pricing helper.

Single source of truth for snapshot price lookups and unrealized P&L math.
Uses explicit get_conn("market") to avoid ATTACH-dependent cross-tier reads.

Usage:
    from v2.mtm import get_snapshot_price, compute_unrealized

    price = get_snapshot_price(condition_id, token_id)
    pnl = compute_unrealized("NO", shares, cost_basis, price)
"""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn

log = logging.getLogger(__name__)


def get_snapshot_price(
    condition_id: str,
    token_id: str,
    conn=None,
) -> float | None:
    """Look up the latest yes_price from market_snapshots.

    Args:
        condition_id: Polymarket condition ID.
        token_id: CLOB token ID (YES or NO token).
        conn: Optional sqlite3.Connection to market-tier DB.
              If None, opens a fresh get_conn("market") connection.

    Returns:
        yes_price as float, or None if no snapshot found or on error.
    """
    if not condition_id or not token_id:
        return None

    own_conn = conn is None
    try:
        if own_conn:
            conn = get_conn("market")
        row = conn.execute(
            """SELECT yes_price FROM market_snapshots
            WHERE condition_id = ?
              AND (clob_token_yes = ? OR clob_token_no = ?)
            ORDER BY fetch_ts DESC LIMIT 1""",
            [condition_id, token_id, token_id],
        ).fetchone()
        return row[0] if row else None
    except Exception:
        log.warning(
            "mtm: snapshot lookup failed for condition=%s token=%s",
            condition_id[:20] if condition_id else "?",
            token_id[:20] if token_id else "?",
            exc_info=True,
        )
        return None
    finally:
        if own_conn and conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def compute_unrealized(
    side: str,
    shares: float,
    cost_basis: float,
    yes_price: float,
) -> float:
    """Compute unrealized P&L for a single position.

    Args:
        side: "YES" or "NO".
        shares: Number of shares held.
        cost_basis: Total cost paid (shares × entry_price).
        yes_price: Current YES price from market snapshot.

    Returns:
        Unrealized P&L in dollars. Positive = profit.
    """
    if side == "YES":
        return (yes_price * shares) - cost_basis
    else:
        return ((1.0 - yes_price) * shares) - cost_basis
