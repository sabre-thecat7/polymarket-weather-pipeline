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
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from v2 import config as v2cfg

log = logging.getLogger(__name__)


def effective_bankroll(compounding: bool = None) -> float:
    """Compute effective bankroll based on compounding mode.

    Args:
        compounding: Override config. None = use V2_COMPOUNDING config.

    Returns:
        Effective bankroll in USD.
    """
    if compounding is None:
        compounding = v2cfg.V2_COMPOUNDING

    base = config.BANKROLL

    if not compounding:
        return base

    # Compounding: base + realized P&L from closed v2_positions
    realized_pnl = _get_realized_pnl()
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


def _get_realized_pnl() -> float:
    """Sum realized P&L from closed v2_positions."""
    try:
        conn = sqlite3.connect(config.DB_PATH)
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM v2_positions WHERE status = 'closed'"
        ).fetchone()
        conn.close()
        return row[0] if row else 0.0
    except Exception:
        log.exception("Failed to read realized P&L — using 0")
        return 0.0
