"""
Polymarket Data API client for live position tracking.

The Data API is the source of truth for live trading — no auth required,
always reflects CLOB reality. Replaces positions/exits/fills/reconcile DB
state for live mode.

Dry-run stays in DB (never touches Polymarket). Live reads from Data API.

Endpoints (no auth):
    GET /positions?user={wallet}           — open positions
    GET /closed-positions?user={wallet}    — realized P&L
    GET /value?user={wallet}               — total portfolio value
    GET /activity?user={wallet}&start={ts} — trade activity with date filter

Usage:
    from trading.data_api import DataAPIClient
    api = DataAPIClient()
    positions = api.get_positions()
    value = api.get_portfolio_value()

CLI:
    python -m trading.data_api                  # Show positions from Data API
    python -m trading.data_api --compare        # Compare Data API vs DB
"""

import json
import logging
import os
import sqlite3
import sys
from datetime import datetime
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_path

log = logging.getLogger(__name__)

BASE_URL = "https://data-api.polymarket.com"
USER_AGENT = "polymarket-weather-trader/1.0"
DEFAULT_TIMEOUT = 15


def _get_proxy_wallet() -> str:
    """Resolve proxy wallet address from env → .env → Keychain."""
    from trading.executor import _get_keychain_secret, _load_env

    dotenv = _load_env()
    wallet = (
        os.environ.get("POLY_FUNDER")
        or dotenv.get("POLY_FUNDER")
        or _get_keychain_secret("polymarket", "funder")
    )
    if not wallet:
        raise RuntimeError(
            "POLY_FUNDER not found. Set proxy wallet address via env, .env, or Keychain."
        )
    return wallet


class DataAPIClient:
    """Read-only client for Polymarket Data API. No auth required."""

    def __init__(self, wallet: Optional[str] = None):
        self.wallet = wallet or _get_proxy_wallet()

    def _get(self, path: str, params: Optional[dict] = None) -> any:
        """HTTP GET with error handling. Returns parsed JSON."""
        url = f"{BASE_URL}{path}"
        if params:
            query = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
            if query:
                url = f"{url}?{query}"

        req = Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urlopen(req, timeout=DEFAULT_TIMEOUT) as resp:
                return json.loads(resp.read().decode())
        except HTTPError as e:
            log.error("Data API %s failed: HTTP %d", path, e.code)
            raise
        except URLError as e:
            log.error("Data API %s unreachable: %s", path, e.reason)
            raise

    # ── Positions ─────────────────────────────────────────────────────

    def get_positions(
        self,
        redeemable: Optional[bool] = None,
        condition_ids: Optional[list[str]] = None,
    ) -> list[dict]:
        """
        Fetch open positions from Data API.

        Each position has: conditionId, size, avgPrice, currentValue,
        cashPnl, curPrice, title, outcome, redeemable, etc.

        Args:
            redeemable: If True, only return redeemable positions.
            condition_ids: Filter to specific condition IDs (client-side).

        Returns list of position dicts.
        """
        params = {"user": self.wallet}
        if redeemable is not None:
            params["redeemable"] = str(redeemable).lower()

        positions = self._get("/positions", params)

        if condition_ids:
            cid_set = set(condition_ids)
            positions = [p for p in positions if p.get("conditionId") in cid_set]

        return positions

    def get_position_by_condition(self, condition_id: str) -> Optional[dict]:
        """Get a specific position by condition ID. Returns None if not found."""
        positions = self.get_positions(condition_ids=[condition_id])
        return positions[0] if positions else None

    # ── Closed Positions ──────────────────────────────────────────────

    def get_closed_positions(self, limit: int = 50) -> list[dict]:
        """
        Fetch closed (realized) positions.

        Each has: conditionId, realizedPnl, avgPrice, timestamp, etc.
        """
        params = {"user": self.wallet, "limit": str(limit)}
        return self._get("/closed-positions", params)

    # ── Portfolio Value ───────────────────────────────────────────────

    def get_portfolio_value(self) -> float:
        """
        Get total portfolio value (single number).

        Returns dollar value of all open positions at current prices.
        """
        resp = self._get("/value", {"user": self.wallet})
        if isinstance(resp, list) and resp:
            return float(resp[0].get("value", 0))
        if isinstance(resp, dict):
            return float(resp.get("value", 0))
        return float(resp) if resp else 0.0

    # ── Activity ──────────────────────────────────────────────────────

    def get_activity(
        self,
        start_ts: Optional[str] = None,
        type_filter: Optional[str] = None,
    ) -> list[dict]:
        """
        Fetch trade activity with optional date filter.

        Args:
            start_ts: ISO timestamp to filter from (e.g., "2026-03-16T00:00:00Z").
            type_filter: Activity type filter.

        Returns list of activity dicts.
        """
        params = {"user": self.wallet}
        if start_ts:
            params["start"] = start_ts
        if type_filter:
            params["type"] = type_filter
        return self._get("/activity", params)

    # ── Convenience Methods ───────────────────────────────────────────

    def get_deployed_capital(self) -> float:
        """Sum of currentValue across all open positions."""
        positions = self.get_positions()
        return sum(float(p.get("currentValue", 0)) for p in positions)

    def get_daily_loss(self) -> float:
        """
        Get today's realized P&L from closed positions.

        Returns negative number if losses, 0 if no activity.
        """
        from zoneinfo import ZoneInfo

        today_str = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

        try:
            closed = self.get_closed_positions(limit=200)
        except Exception as e:
            log.warning("Failed to fetch closed positions for daily loss: %s", e)
            return 0.0

        total_pnl = 0.0
        for c in closed:
            ts = c.get("timestamp")
            if ts:
                close_date = datetime.fromtimestamp(ts, tz=ZoneInfo("UTC")).strftime("%Y-%m-%d")
                if close_date == today_str:
                    pnl = c.get("realizedPnl", 0)
                    if pnl is not None:
                        total_pnl += float(pnl)

        return total_pnl

    def has_position_for_condition(self, condition_id: str) -> bool:
        """Check if we already hold a position for this condition ID."""
        pos = self.get_position_by_condition(condition_id)
        if not pos:
            return False
        return float(pos.get("size", 0)) > 0


# ── TP Tracking (minimal DB table for house money strategy) ───────────


def init_tp_tracking(db_path: Optional[str] = None):
    """Create tp_tracking table if it doesn't exist."""
    db_path = db_path or get_path("trading")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tp_tracking (
                condition_id TEXT PRIMARY KEY,
                original_size REAL NOT NULL,
                entry_price REAL,
                tp_taken_at TEXT,
                tp_sell_order_id TEXT
            )
        """)
        conn.commit()
    finally:
        conn.close()


def record_tp_tracking(
    condition_id: str,
    original_size: float,
    entry_price: float,
    db_path: Optional[str] = None,
):
    """Record a new position for TP tracking (called on live BUY order)."""
    db_path = db_path or get_path("trading")
    init_tp_tracking(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        conn.execute(
            "INSERT OR IGNORE INTO tp_tracking (condition_id, original_size, entry_price) "
            "VALUES (?, ?, ?)",
            [condition_id, original_size, entry_price],
        )
        conn.commit()
    finally:
        conn.close()


def mark_tp_taken(
    condition_id: str,
    sell_order_id: str,
    db_path: Optional[str] = None,
):
    """Mark that TP partial sell has been executed for this position."""
    db_path = db_path or get_path("trading")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        conn.execute(
            "UPDATE tp_tracking SET tp_taken_at = datetime('now'), "
            "tp_sell_order_id = ? WHERE condition_id = ?",
            [sell_order_id, condition_id],
        )
        conn.commit()
    finally:
        conn.close()


def has_tp_been_taken(condition_id: str, db_path: Optional[str] = None) -> bool:
    """Check if TP partial sell has already been taken for this condition."""
    db_path = db_path or get_path("trading")
    init_tp_tracking(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        row = conn.execute(
            "SELECT tp_taken_at FROM tp_tracking WHERE condition_id = ?",
            [condition_id],
        ).fetchone()
        return row is not None and row[0] is not None
    finally:
        conn.close()


# ── CLI ───────────────────────────────────────────────────────────────


def _compare_with_db():
    """Compare Data API positions with DB positions table."""
    api = DataAPIClient()
    positions = api.get_positions()

    print(f"Data API: {len(positions)} open positions\n")

    conn = sqlite3.connect(get_path("trading"))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        db_rows = conn.execute(
            "SELECT * FROM positions WHERE status IN ('open', 'partial_exit', 'pending')"
        ).fetchall()
        db_by_cid = {}
        for r in db_rows:
            cid = r["condition_id"]
            if cid:
                db_by_cid[cid] = dict(r)
    finally:
        conn.close()

    print(f"DB: {len(db_by_cid)} active positions\n")

    # Compare
    api_cids = {p.get("conditionId") for p in positions if p.get("size", 0) > 0}
    db_cids = set(db_by_cid.keys())

    api_only = api_cids - db_cids
    db_only = db_cids - api_cids
    shared = api_cids & db_cids

    if api_only:
        print(f"API-only ({len(api_only)} positions not in DB):")
        for cid in api_only:
            p = next(pp for pp in positions if pp.get("conditionId") == cid)
            print(
                f"  {p.get('title', '?')[:50]}  "
                f"size={p.get('size', 0):.1f}  "
                f"avg=${p.get('avgPrice', 0):.3f}  "
                f"value=${p.get('currentValue', 0):.2f}"
            )
        print()

    if db_only:
        print(f"DB-only ({len(db_only)} positions not in API):")
        for cid in db_only:
            d = db_by_cid[cid]
            print(
                f"  {d.get('city', '?')} {d.get('market_date', '?')} "
                f"{d.get('side', '?')} {d.get('bucket', '?')}  "
                f"shares={d.get('shares', 0):.1f}  "
                f"cost=${d.get('cost_basis', 0):.2f}"
            )
        print()

    if shared:
        print(f"Shared ({len(shared)} positions):")
        discrepancies = 0
        for cid in shared:
            p = next(pp for pp in positions if pp.get("conditionId") == cid)
            d = db_by_cid[cid]
            api_size = float(p.get("size", 0))
            db_size = d.get("shares", 0) or 0
            size_diff = abs(api_size - db_size)

            if size_diff > 0.5:
                discrepancies += 1
                print(
                    f"  MISMATCH {d.get('city', '?')} {d.get('side', '?')} "
                    f"{d.get('bucket', '?')}: "
                    f"API={api_size:.1f} DB={db_size:.1f} "
                    f"(diff={size_diff:.1f})"
                )
            else:
                print(
                    f"  OK {d.get('city', '?')} {d.get('side', '?')} "
                    f"{d.get('bucket', '?')}: "
                    f"{api_size:.1f} shares"
                )

        if discrepancies:
            print(f"\n{discrepancies} discrepancies found")
        else:
            print(f"\nAll {len(shared)} shared positions match")

    # Portfolio value
    try:
        value = api.get_portfolio_value()
        print(f"\nPortfolio value (API): ${value:.2f}")
    except Exception as e:
        print(f"\nPortfolio value: failed ({e})")


def main():
    config.setup_logging()

    if "--compare" in sys.argv:
        print("=== Data API vs DB Comparison ===\n")
        _compare_with_db()
        return

    api = DataAPIClient()

    print("=== Data API Positions ===\n")
    positions = api.get_positions()

    if not positions:
        print("No open positions.")
    else:
        for p in positions:
            redeemable = " [REDEEMABLE]" if p.get("redeemable") else ""
            print(
                f"  {p.get('title', '?')[:60]}\n"
                f"    outcome={p.get('outcome', '?')}  "
                f"size={p.get('size', 0):.1f}  "
                f"avg=${p.get('avgPrice', 0):.3f}  "
                f"cur=${p.get('curPrice', 0):.3f}  "
                f"value=${p.get('currentValue', 0):.2f}  "
                f"pnl=${p.get('cashPnl', 0):.2f}"
                f"{redeemable}"
            )

    print(f"\nTotal: {len(positions)} positions")

    try:
        value = api.get_portfolio_value()
        print(f"Portfolio value: ${value:.2f}")
    except Exception as e:
        print(f"Portfolio value: failed ({e})")

    # Show redeemable
    redeemable = [p for p in positions if p.get("redeemable")]
    if redeemable:
        print(f"\nRedeemable: {len(redeemable)} positions")
        for p in redeemable:
            print(
                f"  {p.get('conditionId', '?')[:16]}... "
                f"size={p.get('size', 0):.1f}  "
                f"value=${p.get('currentValue', 0):.2f}"
            )


if __name__ == "__main__":
    main()
