"""Effective bankroll computation — fixed or compounding.

When COMPOUNDING=True: effective_bankroll = BANKROLL_START + realized_pnl
When COMPOUNDING=False: effective_bankroll = BANKROLL_START (always)

The effective bankroll feeds into:
  - Signal engine: Kelly sizing, portfolio cap, per-city budgets
  - Risk gate: daily loss cap relative to bankroll
  - OMS: order sizing

Config: v2/config.py V2_COMPOUNDING, main config.py BANKROLL
"""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn
from v2 import config as v2cfg

log = logging.getLogger(__name__)


def effective_bankroll(compounding: bool = None, mode: str = None) -> float:
    """Compute effective bankroll based on compounding mode.

    Args:
        compounding: Override config. None = use V2_COMPOUNDING config.
        mode: Trade mode ('dry'/'live'). None = use V2_TRADE_MODE config.

    Returns:
        Effective bankroll in USD.
    """
    if compounding is None:
        compounding = v2cfg.V2_COMPOUNDING
    if mode is None:
        mode = v2cfg.V2_TRADE_MODE

    base = config.LIVE_BANKROLL_START if mode == "live" else config.BANKROLL

    if not compounding:
        return base

    # Compounding: base + realized P&L from closed v2_positions (scoped to mode)
    realized_pnl = _get_realized_pnl(mode=mode)
    effective = base + realized_pnl

    # Floor at 10% of base — never go below minimum viable bankroll
    floor = base * 0.10
    if effective < floor:
        log.warning(
            "Effective bankroll below floor: $%.0f < $%.0f (floor). Using $%.0f",
            effective,
            floor,
            floor,
        )
        effective = floor

    return effective


def _get_realized_pnl(mode: str = "dry") -> float:
    """Sum realized P&L from closed v2_positions, scoped to mode.

    For dry mode, only counts positions created after Strategy J clean slate
    (DRY_EPOCH) so the bankroll computation starts fresh.
    """
    # Strategy J clean slate — single source of truth in v2/config.py
    DRY_EPOCH_DATE = v2cfg.DRY_EPOCH_DATE
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        epoch = DRY_EPOCH_DATE if mode == "dry" else "2000-01-01"
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM v2_positions WHERE status = 'closed' AND mode = ? AND market_date >= ?",
            [mode, epoch],
        ).fetchone()
        return row[0] if row else 0.0
    except Exception:
        log.exception("Failed to read realized P&L — using 0")
        return 0.0
    finally:
        if conn:
            conn.close()
