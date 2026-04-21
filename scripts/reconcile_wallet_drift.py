"""Reconcile live wallet free cash against CLOB open BUY orders and DB state.

Purpose:
- Explain wallet free-cash drift using exchange-truth open orders.
- Show the gap between raw DB in-flight BUY notional and actual remaining BUY
  notional still open on CLOB.

Usage:
    uv run python -m scripts.reconcile_wallet_drift
    uv run python -m scripts.reconcile_wallet_drift --json
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn
from v2.bankroll import effective_bankroll
from v2.ops_monitor import (
    _get_db_open_buy_commitment,
    _get_open_order_metrics_cached,
    _get_wallet_usdc_cached,
)


@dataclass
class OffBookOrderRow:
    order_id: int
    city: str
    market_date: str
    bucket: str
    status: str
    price: float
    size_usd: float
    shares: float | None
    clob_order_id: str | None
    created_at: str | None


def collect_reconcile_payload() -> dict:
    now_ts = datetime.now(timezone.utc).timestamp()
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    try:
        deployed_live = float(
            conn.execute(
                "SELECT COALESCE(SUM(cost_basis), 0) FROM v2_positions WHERE status='open' AND mode='live'"
            ).fetchone()[0]
            or 0.0
        )
        db_rows = conn.execute(
            """
            SELECT id, city, market_date, bucket, status, price, size_usd, shares, clob_order_id, created_at
            FROM v2_orders
            WHERE mode='live' AND status IN ('new', 'sent', 'acked', 'partial')
              AND COALESCE(order_action, 'BUY') = 'BUY'
            ORDER BY created_at DESC
            """
        ).fetchall()
        committed_live_db = round(_get_db_open_buy_commitment(conn), 2)

        open_order_metrics = _get_open_order_metrics_cached(now_ts) or {
            "orders": [],
            "open_order_count": 0,
            "open_buy_order_count": 0,
            "committed_buy_usdc": committed_live_db,
        }
        open_ids = {
            str(row.get("id")) for row in open_order_metrics.get("orders", []) if row.get("id")
        }
        off_book_rows = [
            OffBookOrderRow(
                order_id=int(row["id"]),
                city=str(row["city"]),
                market_date=str(row["market_date"]),
                bucket=str(row["bucket"]),
                status=str(row["status"]),
                price=float(row["price"] or 0.0),
                size_usd=float(row["size_usd"] or 0.0),
                shares=float(row["shares"]) if row["shares"] is not None else None,
                clob_order_id=str(row["clob_order_id"]) if row["clob_order_id"] else None,
                created_at=str(row["created_at"]) if row["created_at"] else None,
            )
            for row in db_rows
            if not row["clob_order_id"] or str(row["clob_order_id"]) not in open_ids
        ]

        bankroll_live = float(effective_bankroll(mode="live"))
        wallet_usdc = _get_wallet_usdc_cached(now_ts)
        committed_live = float(
            open_order_metrics.get("committed_buy_usdc", committed_live_db) or 0.0
        )
        wallet_expected_usdc = None
        wallet_drift_usdc = None
        wallet_basis_gap_usdc = None
        if wallet_usdc is not None:
            wallet_expected_usdc = round(bankroll_live - deployed_live - committed_live, 2)
            wallet_drift_usdc = round(wallet_usdc - wallet_expected_usdc, 2)
            wallet_basis_gap_usdc = round(
                wallet_usdc + deployed_live + committed_live - bankroll_live, 2
            )

        return {
            "wallet_usdc": wallet_usdc,
            "bankroll_live": bankroll_live,
            "deployed_live": round(deployed_live, 2),
            "committed_live": round(committed_live, 2),
            "committed_live_db": committed_live_db,
            "committed_live_gap_usdc": round(committed_live_db - committed_live, 2),
            "wallet_expected_usdc": wallet_expected_usdc,
            "wallet_drift_usdc": wallet_drift_usdc,
            "wallet_basis_gap_usdc": wallet_basis_gap_usdc,
            "open_buy_order_count": int(open_order_metrics.get("open_buy_order_count", 0) or 0),
            "db_inflight_buy_order_count": len(db_rows),
            "off_book_db_buy_orders": [asdict(row) for row in off_book_rows[:20]],
        }
    finally:
        conn.close()


def print_report(payload: dict):
    print("LIVE WALLET RECONCILE")
    print(
        f"wallet_usdc={payload['wallet_usdc']} bankroll_live={payload['bankroll_live']:.2f} "
        f"deployed_live={payload['deployed_live']:.2f} committed_live={payload['committed_live']:.2f}"
    )
    print(
        f"committed_live_db={payload['committed_live_db']:.2f} "
        f"committed_live_gap_usdc={payload['committed_live_gap_usdc']:+.2f}"
    )
    print(
        f"wallet_expected_usdc={payload['wallet_expected_usdc']} "
        f"wallet_drift_usdc={payload['wallet_drift_usdc']} "
        f"wallet_basis_gap_usdc={payload['wallet_basis_gap_usdc']}"
    )
    print(
        f"open_buy_order_count={payload['open_buy_order_count']} "
        f"db_inflight_buy_order_count={payload['db_inflight_buy_order_count']}"
    )
    print()
    off_book = payload["off_book_db_buy_orders"]
    if not off_book:
        print("No off-book DB BUY orders found.")
        return
    print(f"Recent DB BUY orders not on current CLOB open-book snapshot: {len(off_book)}")
    for row in off_book:
        print(
            f"#{row['order_id']} {row['city']} {row['market_date']} {row['bucket']} "
            f"status={row['status']} size_usd={row['size_usd']:.2f} clob_order_id={row['clob_order_id']}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reconcile wallet free cash against live CLOB orders"
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text")
    args = parser.parse_args()

    payload = collect_reconcile_payload()
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print_report(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
