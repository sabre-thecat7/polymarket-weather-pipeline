"""
Position reconciliation: sync DB positions with actual Polymarket CLOB state.

The DB is NOT the source of truth — the CLOB is. This module:
1. Queries all trades from Polymarket API
2. Computes actual token holdings per asset_id
3. Maps asset_ids back to city/date/bucket via market_snapshots
4. Creates/updates DB positions to match reality

Run:
    python -m trading.reconcile              # dry run (show discrepancies)
    python -m trading.reconcile --execute    # fix discrepancies in DB
"""

import logging
import os
import re
import sqlite3
import sys
from collections import defaultdict
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db_router import get_conn

log = logging.getLogger(__name__)

OUR_OWNER = "76ac8341-300d-058a-6b73-1b1d4fe45258"


def _connect_trading(db_path: Optional[str] = None) -> sqlite3.Connection:
    if db_path is not None:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn
    return get_conn("trading")


def _short_label(label: str) -> str:
    """Parse full bucket question text to short label (e.g. '46-47', '12°C')."""
    is_celsius = "°C" in label

    m = re.search(r"(-?\d+)°[FC] or (?:below|lower)", label)
    if m:
        return f"≤{m.group(1)}°C" if is_celsius else f"≤{m.group(1)}"
    m = re.search(r"(-?\d+)°[FC] or (?:higher|above)", label)
    if m:
        return f"≥{m.group(1)}°C" if is_celsius else f"≥{m.group(1)}"
    m = re.search(r"between (-?\d+)-(-?\d+)°[FC]", label)
    if m:
        return f"{m.group(1)}-{m.group(2)}°C" if is_celsius else f"{m.group(1)}-{m.group(2)}"
    m = re.search(r"be (-?\d+)°C", label)
    if m:
        return f"{m.group(1)}°C"
    return label[:20]


def get_clob_positions(client) -> dict:
    """
    Fetch actual token holdings from Polymarket trade history.

    Returns {asset_id: {shares, cost, avg_price, outcome, order_ids, trades}}.
    """
    trades = client.get_trades()
    if not trades:
        return {}

    positions = defaultdict(
        lambda: {
            "shares": 0.0,
            "cost": 0.0,
            "outcome": None,
            "order_ids": set(),
            "trade_count": 0,
        }
    )

    for t in trades:
        # We can be taker or maker on each trade
        # Check taker side
        if t.get("owner") == OUR_OWNER:
            asset_id = t.get("asset_id", "")
            price = float(t.get("price", 0))
            size = float(t.get("size", 0))
            if t["side"] == "BUY":
                positions[asset_id]["shares"] += size
                positions[asset_id]["cost"] += price * size
            else:
                positions[asset_id]["shares"] -= size
                positions[asset_id]["cost"] -= price * size
            positions[asset_id]["outcome"] = t.get("outcome")
            positions[asset_id]["order_ids"].add(t.get("taker_order_id", ""))
            positions[asset_id]["trade_count"] += 1

        # Check maker side
        for mo in t.get("maker_orders", []):
            if mo.get("owner") == OUR_OWNER:
                asset_id = mo.get("asset_id", t.get("asset_id", ""))
                price = float(mo.get("price", 0))
                size = float(mo.get("matched_amount", 0))
                if mo["side"] == "BUY":
                    positions[asset_id]["shares"] += size
                    positions[asset_id]["cost"] += price * size
                else:
                    positions[asset_id]["shares"] -= size
                    positions[asset_id]["cost"] -= price * size
                positions[asset_id]["outcome"] = mo.get("outcome")
                positions[asset_id]["order_ids"].add(mo.get("order_id", ""))
                positions[asset_id]["trade_count"] += 1

    # Filter to non-zero holdings
    return {k: v for k, v in positions.items() if abs(v["shares"]) > 0.01}


def _map_asset_to_market(asset_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    """
    Map a CLOB asset_id (token ID) to city/date/bucket/side.

    Looks up market_snapshots for the token, returns metadata dict or None.
    """
    conn = _connect_trading(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Try YES token first
        row = conn.execute(
            """
            SELECT city, market_date, bucket_label, condition_id,
                   clob_token_yes, clob_token_no
            FROM market_snapshots
            WHERE clob_token_yes = ?
            ORDER BY fetch_ts DESC LIMIT 1
            """,
            [asset_id],
        ).fetchone()
        if row:
            return {
                "city": row["city"],
                "market_date": row["market_date"],
                "bucket": _short_label(row["bucket_label"]),
                "bucket_label": row["bucket_label"],
                "condition_id": row["condition_id"],
                "token_id": asset_id,
                "side": "YES",
                "clob_token_yes": row["clob_token_yes"],
                "clob_token_no": row["clob_token_no"],
            }

        # Try NO token
        row = conn.execute(
            """
            SELECT city, market_date, bucket_label, condition_id,
                   clob_token_yes, clob_token_no
            FROM market_snapshots
            WHERE clob_token_no = ?
            ORDER BY fetch_ts DESC LIMIT 1
            """,
            [asset_id],
        ).fetchone()
        if row:
            return {
                "city": row["city"],
                "market_date": row["market_date"],
                "bucket": _short_label(row["bucket_label"]),
                "bucket_label": row["bucket_label"],
                "condition_id": row["condition_id"],
                "token_id": asset_id,
                "side": "NO",
                "clob_token_yes": row["clob_token_yes"],
                "clob_token_no": row["clob_token_no"],
            }

        return None
    finally:
        conn.close()


def reconcile_positions(
    dry_run: bool = True,
    db_path: Optional[str] = None,
) -> dict:
    """
    Reconcile DB positions with actual Polymarket CLOB holdings.

    1. Fetch all trades from CLOB API
    2. Compute real token holdings per asset_id
    3. Compare with DB positions
    4. Create/update missing positions

    Returns summary dict with n_orphans, n_fixed, n_discrepancies, details.
    """
    # Get CLOB client
    from trading.executor import _get_clob_client

    client = _get_clob_client()

    # Get real positions from trades
    clob_positions = get_clob_positions(client)
    print(f"CLOB: {len(clob_positions)} token positions from trade history")

    # Get DB positions
    conn = _connect_trading(db_path)
    conn.row_factory = sqlite3.Row

    db_positions_by_token = {}
    db_rows = conn.execute("SELECT * FROM positions WHERE status NOT IN ('dry_run')").fetchall()
    for row in db_rows:
        token_id = row["token_id"]
        if token_id:
            db_positions_by_token[token_id] = dict(row)

    result = {
        "n_clob_positions": len(clob_positions),
        "n_db_positions": len(
            [r for r in db_rows if r["status"] in ("open", "partial_exit", "pending")]
        ),
        "n_orphans": 0,
        "n_discrepancies": 0,
        "n_fixed": 0,
        "details": [],
    }

    for asset_id, clob_data in clob_positions.items():
        shares = clob_data["shares"]
        cost = clob_data["cost"]
        avg_price = abs(cost) / abs(shares) if shares != 0 else 0

        # Check if this position exists in DB
        db_pos = db_positions_by_token.get(asset_id)

        if db_pos and db_pos["status"] in ("open", "partial_exit", "pending"):
            # Position exists — check for share discrepancy
            db_shares = db_pos["shares"] or 0
            if abs(db_shares - shares) > 0.5:
                result["n_discrepancies"] += 1
                detail = (
                    f"DISCREPANCY {db_pos['city']} {db_pos['market_date']} "
                    f"{db_pos['side']} {db_pos['bucket']}: "
                    f"DB={db_shares:.1f} shares CLOB={shares:.1f} shares "
                    f"(diff={shares - db_shares:.1f})"
                )
                print(f"  {detail}")
                result["details"].append(detail)

                if not dry_run:
                    conn.execute(
                        "UPDATE positions SET shares = ?, cost_basis = ?, "
                        "updated_ts = datetime('now') WHERE id = ?",
                        [shares, cost, db_pos["id"]],
                    )
                    conn.commit()
                    result["n_fixed"] += 1
            continue

        # Position NOT in DB (or cancelled/closed) — this is an orphan
        # Map asset_id to market metadata
        market_info = _map_asset_to_market(asset_id, db_path)
        if not market_info:
            detail = f"ORPHAN (unmapped) asset={asset_id[:30]}... {shares:.1f} shares ${cost:.2f}"
            print(f"  {detail}")
            result["details"].append(detail)
            result["n_orphans"] += 1
            continue

        city = market_info["city"]
        market_date = market_info["market_date"]
        bucket = market_info["bucket"]
        side = market_info["side"]
        condition_id = market_info["condition_id"]

        detail = (
            f"ORPHAN {city} {market_date} {side} {bucket}: "
            f"{shares:.1f} shares, ${cost:.2f} cost, "
            f"avg_price={avg_price:.4f}"
        )
        print(f"  {detail}")
        result["details"].append(detail)
        result["n_orphans"] += 1

        if not dry_run:
            # Check if there's a cancelled/closed position in this slot
            existing = conn.execute(
                "SELECT id, status FROM positions "
                "WHERE market_date = ? AND city = ? AND bucket = ? AND side = ?",
                [market_date, city, bucket, side],
            ).fetchone()

            if existing:
                # Don't reactivate closed positions — tokens may still show on CLOB
                # for resolved-but-unredeemed markets. Reactivating causes infinite
                # resolve→reactivate→resolve loops with duplicate exits.
                if existing["status"] == "closed":
                    log.debug(
                        "Skipping closed position #%d (tokens still on CLOB, awaiting redemption)",
                        existing["id"],
                    )
                    continue

                # Reactivate cancelled/other positions with real data
                conn.execute(
                    "UPDATE positions SET status = 'open', shares = ?, "
                    "cost_basis = ?, entry_price = ?, token_id = ?, "
                    "condition_id = ?, updated_ts = datetime('now') "
                    "WHERE id = ?",
                    [shares, cost, avg_price, asset_id, condition_id, existing["id"]],
                )
                conn.commit()
                print(f"    → Reactivated position #{existing['id']} (was {existing['status']})")
            else:
                # Create new position
                try:
                    conn.execute(
                        "INSERT INTO positions "
                        "(market_date, city, bucket, condition_id, token_id, "
                        "side, entry_price, shares, cost_basis, status) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')",
                        [
                            market_date,
                            city,
                            bucket,
                            condition_id,
                            asset_id,
                            side,
                            avg_price,
                            shares,
                            cost,
                        ],
                    )
                    conn.commit()
                    print("    → Created new position")
                except sqlite3.IntegrityError as e:
                    log.warning("Failed to create position: %s", e)
                    print(f"    → FAILED: {e}")

            result["n_fixed"] += 1

    conn.close()

    # Summary
    print("\nReconciliation summary:")
    print(f"  CLOB positions: {result['n_clob_positions']}")
    print(f"  DB positions (active): {result['n_db_positions']}")
    print(f"  Orphans found: {result['n_orphans']}")
    print(f"  Discrepancies: {result['n_discrepancies']}")
    if not dry_run:
        print(f"  Fixed: {result['n_fixed']}")
    else:
        print("  (dry run — use --execute to fix)")

    return result


def check_order_fills(client, order_id: str, all_trades: list) -> dict:
    """
    Check if an order had any fills by searching trade history.

    Returns {has_fills, shares, cost, avg_price} or {has_fills: False}.
    Used by fills.py GONE branch before cancelling.
    """
    # Search for trades matching this order_id (as taker or maker)
    matching = []
    for t in all_trades:
        if t.get("taker_order_id") == order_id:
            matching.append(
                {
                    "size": float(t.get("size", 0)),
                    "price": float(t.get("price", 0)),
                }
            )
        for mo in t.get("maker_orders", []):
            if mo.get("order_id") == order_id:
                matching.append(
                    {
                        "size": float(mo.get("matched_amount", 0)),
                        "price": float(mo.get("price", 0)),
                    }
                )

    if not matching:
        return {"has_fills": False}

    total_shares = sum(m["size"] for m in matching)
    total_cost = sum(m["size"] * m["price"] for m in matching)
    avg_price = total_cost / total_shares if total_shares > 0 else 0

    return {
        "has_fills": True,
        "shares": total_shares,
        "cost": total_cost,
        "avg_price": avg_price,
        "n_fills": len(matching),
    }


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    execute = "--execute" in sys.argv

    if execute:
        print("=== POSITION RECONCILIATION (EXECUTING) ===\n")
    else:
        print("=== POSITION RECONCILIATION (DRY RUN) ===\n")

    result = reconcile_positions(dry_run=not execute)

    if result["n_orphans"] or result["n_discrepancies"]:
        sys.exit(1 if not execute else 0)
