"""Reconcile live positions: Polymarket Data API vs local DB.

Finds positions on Polymarket that aren't tracked in v2_positions
and creates them. Run after restarts or if dashboard shows mismatches.

Usage:
    python -m scripts.reconcile_live          # dry run (show mismatches)
    python -m scripts.reconcile_live --fix    # create missing positions
"""

import argparse
import logging
import sys

sys.path.insert(0, ".")

from db_router import get_conn
from trading.data_api import DataAPIClient

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(message)s")


def reconcile(fix: bool = False):
    api = DataAPIClient()
    conn = get_conn("trading")
    conn.row_factory = __import__("sqlite3").Row

    # Get all open positions from Polymarket
    pm_positions = api.get_positions()
    pm_open = [p for p in pm_positions if float(p.get("size", 0)) > 0 and not p.get("redeemable")]

    # Get all open live positions from our DB
    db_positions = conn.execute(
        "SELECT p.order_id, p.city, p.market_date, p.bucket, p.side, o.condition_id "
        "FROM v2_positions p JOIN v2_orders o ON o.id = p.order_id "
        "WHERE p.status = 'open' AND p.mode = 'live'"
    ).fetchall()
    db_conditions = {r["condition_id"] for r in db_positions if r["condition_id"]}

    # Find mismatches
    missing = []
    for p in pm_open:
        cid = p.get("conditionId", "")
        if cid and cid not in db_conditions:
            missing.append(p)

    matched = len(pm_open) - len(missing)
    print(f"Polymarket open positions: {len(pm_open)}")
    print(f"DB live positions: {len(db_positions)}")
    print(f"Matched: {matched}")
    print(f"Missing from DB: {len(missing)}")

    if not missing:
        print("\nAll positions in sync.")
        conn.close()
        return

    print(f"\n{'Title':50s} {'Side':4s} {'Size':>6s} {'Value':>8s}")
    print("-" * 75)
    for p in missing:
        title = p.get("title", "")[:50]
        outcome = p.get("outcome", "?")
        size = float(p.get("size", 0))
        val = float(p.get("currentValue", 0))
        print(f"{title:50s} {outcome:4s} {size:6.1f} ${val:7.2f}")

    if not fix:
        print(f"\nRun with --fix to create {len(missing)} missing positions.")
        conn.close()
        return

    # Create missing positions
    from v2.position_manager import PositionManager

    pm = PositionManager(mode="live")
    created = 0

    for p in missing:
        cid = p.get("conditionId", "")
        # Find matching order in v2_orders
        order = conn.execute(
            "SELECT id, city, market_date, bucket, side, price, edge, signal_source, "
            "condition_id, clob_token_id, lead_hours "
            "FROM v2_orders WHERE mode = 'live' AND condition_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            [cid],
        ).fetchone()

        if not order:
            # Try matching by title parsing
            log.warning("No matching order for condition %s — skip", cid[:20])
            continue

        avg_price = float(p.get("avgPrice", order["price"]))
        size = float(p.get("size", 0))

        order_dict = {
            "id": order["id"],
            "city": order["city"],
            "market_date": order["market_date"],
            "bucket": order["bucket"],
            "side": order["side"],
            "price": avg_price,
            "shares": size,
            "edge": order["edge"],
            "signal_source": order["signal_source"],
            "condition_id": order["condition_id"],
            "clob_token_id": order["clob_token_id"],
            "lead_hours": order["lead_hours"],
            "mode": "live",
        }

        # Check for duplicate position before creating
        existing_pos = conn.execute(
            "SELECT id FROM v2_positions WHERE order_id = ? AND mode = 'live'",
            [order["id"]],
        ).fetchone()
        if existing_pos:
            print(
                f"  Position already exists (#{existing_pos[0]}) for {order['city']} {order['bucket']}, skipping"
            )
            continue

        pos_id = pm.create_position(order_dict)
        if pos_id:
            # Only mark filled AFTER position created successfully
            conn.execute(
                "UPDATE v2_orders SET status = 'filled' WHERE id = ? AND status != 'filled'",
                [order["id"]],
            )
            conn.commit()
            print(f"  Created position #{pos_id} for {order['city']} {order['bucket']}")
            created += 1
        else:
            print(f"  FAILED to create position for {order['city']} {order['bucket']}")

    print(f"\nCreated {created}/{len(missing)} positions.")
    conn.close()


def reconcile_fills(fix: bool = False):
    """Check live position share counts against CLOB actual fills.

    The BUY fill tracking bug (Story 22) caused positions to record only the
    first partial fill amount. This compares DB shares to CLOB size_matched
    and optionally corrects mismatches.
    """
    import asyncio

    from v2.exchange import PolymarketExchange

    conn = get_conn("trading")
    conn.row_factory = __import__("sqlite3").Row

    rows = conn.execute("""
        SELECT o.id as order_id, o.clob_order_id, o.price, o.shares as ordered_shares,
               o.city, o.market_date, o.bucket, o.side,
               p.id as pos_id, p.shares as pos_shares, p.cost_basis, p.entry_price
        FROM v2_orders o
        JOIN v2_positions p ON p.order_id = o.id AND p.mode = 'live'
        WHERE o.mode = 'live' AND o.clob_order_id IS NOT NULL
        AND p.status = 'open'
    """).fetchall()
    conn.close()

    if not rows:
        print("No open live positions with CLOB orders.")
        return

    exchange = PolymarketExchange()
    discrepancies = []

    async def check_all():
        for row in rows:
            try:
                status = await exchange.get_order(row["clob_order_id"])
                if not status:
                    log.warning("Order %d: CLOB returned empty", row["order_id"])
                    continue

                clob_matched = float(status.get("size_matched", 0))
                db_shares = row["pos_shares"]
                fill_price = float(status.get("price", row["price"]))

                if abs(clob_matched - db_shares) > 0.5:
                    discrepancies.append(
                        {
                            "order_id": row["order_id"],
                            "pos_id": row["pos_id"],
                            "city": row["city"],
                            "bucket": row["bucket"],
                            "side": row["side"],
                            "db_shares": db_shares,
                            "clob_shares": clob_matched,
                            "fill_price": fill_price,
                        }
                    )
                    print(
                        f"MISMATCH: {row['city']} {row['bucket']} {row['side']} "
                        f"DB={db_shares:.1f} CLOB={clob_matched:.1f} "
                        f"(Δ={clob_matched - db_shares:+.1f})"
                    )
                else:
                    print(
                        f"  OK: {row['city']} {row['bucket']} DB={db_shares:.1f} CLOB={clob_matched:.1f}"
                    )
            except Exception as e:
                log.error("Error checking order %d: %s", row["order_id"], e)

    asyncio.run(check_all())

    print(f"\nChecked: {len(rows)} positions")
    print(f"Discrepancies: {len(discrepancies)}")

    if fix and discrepancies:
        conn = get_conn("trading")
        for d in discrepancies:
            new_cost = d["clob_shares"] * d["fill_price"]
            conn.execute(
                "UPDATE v2_positions SET shares = ?, cost_basis = ? WHERE id = ?",
                [d["clob_shares"], new_cost, d["pos_id"]],
            )
            print(
                f"FIXED: pos {d['pos_id']} {d['city']} {d['bucket']} → "
                f"{d['clob_shares']:.1f} shares, ${new_cost:.2f} cost"
            )
        conn.commit()
        conn.close()
        print(f"\n{len(discrepancies)} positions corrected.")
    elif discrepancies:
        print("\nRun with --fix-fills to apply corrections.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fix", action="store_true", help="Create missing positions")
    parser.add_argument("--fills", action="store_true", help="Check share counts vs CLOB")
    parser.add_argument("--fix-fills", action="store_true", help="Fix wrong share counts")
    args = parser.parse_args()
    if args.fills or args.fix_fills:
        reconcile_fills(fix=args.fix_fills)
    else:
        reconcile(fix=args.fix)
