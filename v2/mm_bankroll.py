"""MM bankroll — dynamic, compounding, separate from directional.

Mirrors v2/bankroll.py pattern but reads from mm_positions.
MM bankroll never affects directional capacity and vice versa.

Usage:
    from v2.mm_bankroll import effective_mm_bankroll
    bankroll = effective_mm_bankroll()  # $2,000 + realized P&L (or fixed)
"""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn
from v2 import mm_config as mmcfg

log = logging.getLogger(__name__)


def effective_mm_bankroll(compounding: bool = None, mode: str = None) -> float:
    """Compute effective MM bankroll.

    Args:
        compounding: Override config. None = use MM_COMPOUNDING.
        mode: Trade mode ('dry'/'live'). None = use MM_TRADE_MODE.

    Returns:
        Effective MM bankroll in USD.
    """
    if compounding is None:
        compounding = mmcfg.MM_COMPOUNDING
    if mode is None:
        mode = mmcfg.MM_TRADE_MODE

    base = mmcfg.MM_BANKROLL_START

    if not compounding:
        return base

    realized = _get_mm_realized_pnl(mode=mode)
    effective = base + realized

    floor = base * mmcfg.MM_BANKROLL_FLOOR_PCT
    if effective < floor:
        log.warning(
            "MM bankroll below floor: $%.0f < $%.0f. Using floor.",
            effective,
            floor,
        )
        effective = floor

    return effective


def mm_bankroll_summary(mode: str = None) -> dict:
    """Return bankroll summary for dashboard/logging.

    Returns:
        {start, realized_pnl, effective, floor, compounding, mode}
    """
    if mode is None:
        mode = mmcfg.MM_TRADE_MODE

    realized = _get_mm_realized_pnl(mode=mode)
    effective = effective_mm_bankroll(mode=mode)
    base = mmcfg.MM_BANKROLL_START
    floor = base * mmcfg.MM_BANKROLL_FLOOR_PCT

    return {
        "start": base,
        "realized_pnl": realized,
        "effective": effective,
        "floor": floor,
        "compounding": mmcfg.MM_COMPOUNDING,
        "mode": mode,
        "at_floor": effective <= floor,
    }


def _get_mm_realized_pnl(mode: str = "dry") -> float:
    """Sum realized P&L from closed mm_positions, scoped to mode."""
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM mm_positions WHERE status = 'closed' AND mode = ?",
            [mode],
        ).fetchone()
        return row[0] if row else 0.0
    except Exception:
        log.exception("Failed to read MM realized P&L — using 0")
        return 0.0
    finally:
        if conn:
            conn.close()
