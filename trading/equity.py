"""
Compounding equity calculator for live trading pilot.

Tracks wallet balance, realized P&L, and computes effective bankroll
for position sizing. Logs equity snapshots each autoexec cycle.

Usage:
    from trading.equity import get_effective_bankroll, log_equity_snapshot
    equity = get_effective_bankroll(client)
    log_equity_snapshot(equity)
"""

import logging
import sqlite3
from typing import Optional

import config

log = logging.getLogger(__name__)


def get_effective_bankroll(client=None, db_path: Optional[str] = None) -> dict:
    """
    Compute the live trading effective bankroll with compounding.

    1. Fetch wallet USDC balance via CLOB client (if available)
    2. Realized equity = LIVE_BANKROLL_START + SUM(pnl) from live orders
    3. Open positions value = SUM(cost_basis) from active live positions
    4. effective_bankroll = min(wallet_balance, realized_equity) if wallet available
    5. daily_loss_cap = -(effective_bankroll * LIVE_DAILY_LOSS_PCT)

    Returns dict with all equity components.
    """
    db_path = db_path or config.DB_PATH

    # 1. Wallet balance from CLOB client
    wallet_balance = None
    if client:
        try:
            from py_clob_client.clob_types import AssetType, BalanceAllowanceParams

            resp = client.get_balance_allowance(
                BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
            )
            wallet_balance = float(resp.get("balance", 0)) / 1e6  # USDC has 6 decimals
        except Exception as e:
            log.warning("Failed to fetch wallet balance: %s", e)

    # 2. Realized equity from live orders
    live_pnl = get_live_pnl(db_path)
    realized_equity = config.LIVE_BANKROLL_START + live_pnl

    # 3. Open positions value
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(cost_basis), 0), COUNT(*)
            FROM positions
            WHERE status IN ('open', 'partial_exit', 'pending')
        """
        ).fetchone()
        open_positions_value = float(row[0])
        n_open = row[1]
    finally:
        conn.close()

    # 4. Effective bankroll
    if wallet_balance is not None:
        effective_bankroll = min(wallet_balance, realized_equity)
    else:
        effective_bankroll = realized_equity

    # Don't let it go below zero
    effective_bankroll = max(effective_bankroll, 0.0)

    total_equity = effective_bankroll + open_positions_value

    # 5. Daily loss cap (negative value)
    daily_loss_cap = -(effective_bankroll * config.LIVE_DAILY_LOSS_PCT)

    return {
        "wallet_balance": wallet_balance,
        "realized_equity": round(realized_equity, 2),
        "effective_bankroll": round(effective_bankroll, 2),
        "open_positions_value": round(open_positions_value, 2),
        "total_equity": round(total_equity, 2),
        "daily_loss_cap": round(daily_loss_cap, 2),
        "n_open_positions": n_open,
        "live_pnl": round(live_pnl, 2),
    }


def log_equity_snapshot(equity_data: dict, db_path: Optional[str] = None):
    """Insert equity snapshot into live_equity_log. Called each autoexec cycle."""
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        conn.execute(
            """
            INSERT INTO live_equity_log
                (wallet_balance, realized_equity, effective_bankroll,
                 open_positions_value, total_equity, daily_loss_cap, n_open_positions)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
            [
                equity_data.get("wallet_balance"),
                equity_data["realized_equity"],
                equity_data["effective_bankroll"],
                equity_data["open_positions_value"],
                equity_data["total_equity"],
                equity_data["daily_loss_cap"],
                equity_data["n_open_positions"],
            ],
        )
        conn.commit()
    finally:
        conn.close()


def get_live_pnl(db_path: Optional[str] = None) -> float:
    """Get total realized P&L from live (non-dry-run) orders."""
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        # Check if order_log has the columns we need
        cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
        if "pnl" not in cols or "resolved" not in cols:
            return 0.0

        row = conn.execute(
            """
            SELECT COALESCE(SUM(pnl), 0)
            FROM order_log
            WHERE status NOT IN ('dry_run', 'intraday_exit')
              AND resolved = 1
        """
        ).fetchone()
        return float(row[0])
    except sqlite3.OperationalError:
        # order_log doesn't exist yet
        return 0.0
    finally:
        conn.close()
