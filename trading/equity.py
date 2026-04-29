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
from db_router import get_conn, get_path

log = logging.getLogger(__name__)


def _connect_trading(db_path: Optional[str] = None) -> sqlite3.Connection:
    """Open the explicit trading DB path when provided, otherwise use the router."""
    if db_path:
        return sqlite3.connect(db_path)
    return get_conn("trading")


def get_effective_bankroll(client=None, db_path: Optional[str] = None) -> dict:
    """
    Compute the live trading effective bankroll with compounding.

    Data API-first: uses /positions for open position value and /value for
    portfolio value. Falls back to DB if Data API is unavailable.

    1. Fetch wallet pUSD collateral balance via CLOB client (if available)
    2. Realized equity = LIVE_BANKROLL_START + SUM(pnl) from live orders
    3. Open positions value from Data API (or DB fallback)
    4. effective_bankroll = min(wallet_balance, realized_equity) if wallet available
    5. daily_loss_cap = -(effective_bankroll * LIVE_DAILY_LOSS_PCT)

    Returns dict with all equity components.
    """
    db_path = db_path or get_path("trading")

    # 1. Wallet balance from CLOB client
    wallet_balance = None
    if client:
        try:
            from v2.clob_client import get_collateral_balance_usdc

            wallet_balance = get_collateral_balance_usdc(client)
        except Exception as e:
            log.warning("Failed to fetch pUSD collateral balance: %s", e)

    # 2. Realized equity from live orders
    live_pnl = get_live_pnl(db_path)
    realized_equity = config.LIVE_BANKROLL_START + live_pnl

    # 3. Open positions — Data API first, DB fallback
    open_positions_cost = 0.0
    open_positions_mkt_value = 0.0
    n_open = 0

    try:
        from trading.data_api import DataAPIClient

        api = DataAPIClient()
        api_positions = api.get_positions()
        n_open = len(api_positions)

        for p in api_positions:
            size = float(p.get("size", 0))
            avg_price = float(p.get("avgPrice", 0))
            cur_value = float(p.get("currentValue", 0))
            open_positions_cost += size * avg_price
            open_positions_mkt_value += cur_value

        log.debug(
            "Equity via Data API: %d positions, cost=$%.2f, mkt=$%.2f",
            n_open,
            open_positions_cost,
            open_positions_mkt_value,
        )
    except Exception as e:
        log.warning("Data API equity failed, falling back to DB: %s", e)
        # DB fallback
        # TODO(phase3): split to separate connections per tier (market for snapshots JOIN)
        conn = _connect_trading(db_path)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(cost_basis), 0) as cost,
                       COUNT(*) as n
                FROM positions
                WHERE status IN ('open', 'partial_exit', 'pending')
            """
            ).fetchone()
            open_positions_cost = float(row["cost"])
            n_open = row["n"]

            pos_rows = conn.execute(
                """
                SELECT p.side, p.shares, p.cost_basis,
                       COALESCE(ms.yes_price, 0) as yes_price,
                       COALESCE(ms.no_price, 0) as no_price
                FROM positions p
                LEFT JOIN (
                    SELECT condition_id, yes_price, no_price
                    FROM market_snapshots
                    GROUP BY condition_id HAVING MAX(fetch_ts)
                ) ms ON p.condition_id = ms.condition_id
                WHERE p.status IN ('open', 'partial_exit', 'pending')
            """
            ).fetchall()
            open_positions_mkt_value = sum(
                r["shares"] * (r["yes_price"] if r["side"] == "YES" else r["no_price"])
                for r in pos_rows
            )
        finally:
            conn.close()

    # 4. Effective bankroll (cash available for new orders)
    if wallet_balance is not None:
        effective_bankroll = min(wallet_balance, realized_equity)
    else:
        effective_bankroll = realized_equity

    # Don't let it go below zero
    effective_bankroll = max(effective_bankroll, 0.0)

    # Total equity = cash + market value of positions
    # Wallet balance already has position cost deducted, so DON'T add cost_basis
    # (that would double-count). Add market value instead.
    if wallet_balance is not None:
        total_equity = wallet_balance + open_positions_mkt_value
    else:
        total_equity = effective_bankroll + open_positions_mkt_value

    # 5. Daily loss cap — flat $500 (same as dry-run)
    daily_loss_cap = -500.0

    return {
        "wallet_balance": wallet_balance,
        "realized_equity": round(realized_equity, 2),
        "effective_bankroll": round(effective_bankroll, 2),
        "open_positions_value": round(open_positions_cost, 2),
        "open_positions_mkt_value": round(open_positions_mkt_value, 2),
        "total_equity": round(total_equity, 2),
        "daily_loss_cap": round(daily_loss_cap, 2),
        "n_open_positions": n_open,
        "live_pnl": round(live_pnl, 2),
    }


def log_equity_snapshot(equity_data: dict, db_path: Optional[str] = None):
    """Insert equity snapshot into live_equity_log. Called each autoexec cycle."""
    conn = _connect_trading(db_path)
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
    conn = _connect_trading(db_path)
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
