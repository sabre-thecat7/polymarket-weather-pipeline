"""V2 Execution Layer Validation (#34).

Three checks:
1. V2 orders vs V1 order_log comparison (signals per city-date)
2. Signal → order latency measurement
3. Orphan check (orders without positions, positions without orders)

Usage:
    python -m scripts.validate_v2_execution [--hours N]
"""

import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_path


def connect_trading_db() -> sqlite3.Connection:
    conn = sqlite3.connect(get_path("trading"))
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def find_orphan_orders(
    conn: sqlite3.Connection, hours: int
) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    """Return orphan entry orders and orphan exit orders for the lookback window.

    Entry orders should create a v2_positions row linked by v2_positions.order_id.
    Exit orders should reference an existing source position via source_position_id.
    """
    lookback = [f"-{hours} hours"]
    entry_orphans = conn.execute(
        """SELECT o.id, o.city, o.market_date, o.bucket, o.side, o.status,
                  o.order_action, o.exit_reason, o.source_position_id
           FROM v2_orders o
           LEFT JOIN v2_positions p ON p.order_id = o.id
           WHERE o.status = 'filled'
             AND COALESCE(o.order_action, 'BUY') != 'SELL'
             AND p.id IS NULL
             AND o.ts > datetime('now', ?)""",
        lookback,
    ).fetchall()
    exit_orphans = conn.execute(
        """SELECT o.id, o.city, o.market_date, o.bucket, o.side, o.status,
                  o.order_action, o.exit_reason, o.source_position_id
           FROM v2_orders o
           LEFT JOIN v2_positions p ON p.id = o.source_position_id
           WHERE o.status = 'filled'
             AND o.order_action = 'SELL'
             AND (o.source_position_id IS NULL OR p.id IS NULL)
             AND o.ts > datetime('now', ?)""",
        lookback,
    ).fetchall()
    return entry_orphans, exit_orphans


def run_validation(hours: int = 48):
    conn = connect_trading_db()

    print("=" * 80)
    print(f"  V2 EXECUTION LAYER VALIDATION — last {hours}h")
    print("=" * 80)

    # ── 1. V2 vs V1 order comparison ─────────────────────────
    print("\n── 1. V2 vs V1 ORDER COMPARISON ──")

    v1_orders = conn.execute(
        """SELECT city, market_date, COUNT(*) as n, ROUND(SUM(size_usd), 0) as wagered
        FROM order_log
        WHERE status = 'dry_run' AND ts > datetime('now', ?)
        GROUP BY city, market_date
        ORDER BY city, market_date""",
        [f"-{hours} hours"],
    ).fetchall()

    v2_orders = conn.execute(
        """SELECT city, market_date, COUNT(*) as n, ROUND(SUM(size_usd), 0) as wagered
        FROM v2_orders
        WHERE mode = 'dry' AND status = 'filled'
          AND ts > datetime('now', ?)
        GROUP BY city, market_date
        ORDER BY city, market_date""",
        [f"-{hours} hours"],
    ).fetchall()

    v1_map = {(r["city"], r["market_date"]): r for r in v1_orders}
    v2_map = {(r["city"], r["market_date"]): r for r in v2_orders}
    all_keys = sorted(set(v1_map.keys()) | set(v2_map.keys()))

    mismatches = 0
    v1_only = 0
    v2_only = 0
    matched = 0

    print(
        f"\n  {'City':15s} {'Date':12s} {'V1 N':>5s} {'V2 N':>5s} {'Diff':>5s} {'V1 $':>7s} {'V2 $':>7s} {'Status':>8s}"
    )
    print(f"  {'-' * 65}")

    for key in all_keys:
        v1 = v1_map.get(key)
        v2 = v2_map.get(key)
        v1_n = v1["n"] if v1 else 0
        v2_n = v2["n"] if v2 else 0
        v1_w = v1["wagered"] if v1 else 0
        v2_w = v2["wagered"] if v2 else 0
        diff = abs(v1_n - v2_n)

        if not v1:
            status = "V2 only"
            v2_only += 1
        elif not v2:
            status = "V1 only"
            v1_only += 1
        elif diff <= 1:
            status = "OK"
            matched += 1
        else:
            status = f"DIFF {diff}"
            mismatches += 1

        if status != "OK":
            print(
                f"  {key[0]:15s} {key[1]:12s} {v1_n:>5d} {v2_n:>5d} {diff:>5d} ${v1_w:>5.0f} ${v2_w:>5.0f} {status:>8s}"
            )

    total = len(all_keys)
    print(
        f"\n  Total: {total} city-dates | Matched: {matched} | V1-only: {v1_only} | V2-only: {v2_only} | Mismatches: {mismatches}"
    )
    check1_pass = mismatches == 0

    # ── 2. Latency measurement ───────────────────────────────
    print("\n── 2. SIGNAL → ORDER LATENCY ──")

    # Normalize timestamps: v2_signals.ts is ISO with tz, v2_orders.created_at is ISO UTC
    # Use REPLACE to strip timezone suffix for julianday compatibility
    latencies = conn.execute(
        """SELECT
            o.city, o.market_date,
            ROUND(
                (julianday(REPLACE(o.created_at, '+00:00', ''))
                 - julianday(REPLACE(REPLACE(s.ts, '+00:00', ''), 'Z', '')))
                * 86400, 1
            ) as latency_s
        FROM v2_orders o
        JOIN v2_signals s ON o.signal_id = s.id
        WHERE o.ts > datetime('now', ?)
          AND o.signal_id IS NOT NULL
          AND o.created_at > datetime('now', ?)
        ORDER BY latency_s DESC
        LIMIT 100""",
        [f"-{hours} hours", f"-{hours} hours"],
    ).fetchall()

    if latencies:
        lats = [r["latency_s"] for r in latencies if r["latency_s"] is not None]
        if lats:
            avg_lat = sum(lats) / len(lats)
            max_lat = max(lats)
            min_lat = min(lats)
            p95 = sorted(lats)[int(len(lats) * 0.95)] if len(lats) > 20 else max_lat
            print(f"  Samples: {len(lats)}")
            print(
                f"  Avg: {avg_lat:.1f}s | P95: {p95:.1f}s | Max: {max_lat:.1f}s | Min: {min_lat:.1f}s"
            )
            if max_lat > 10:
                print(f"  ⚠ Max latency {max_lat:.1f}s exceeds 10s target")
        else:
            print("  No valid latency measurements (signal_id may be NULL)")
    else:
        print("  No orders with signal_id linkage found")

    # Latency is informational, not a gate

    # ── 3. Orphan check ──────────────────────────────────────
    print("\n── 3. ORPHAN CHECK ──")

    entry_orphans, exit_orphans = find_orphan_orders(conn, hours)

    # Positions without orders
    orphan_positions = conn.execute(
        """SELECT p.id, p.city, p.market_date, p.bucket, p.side
        FROM v2_positions p
        LEFT JOIN v2_orders o ON o.id = p.order_id
        WHERE o.id IS NULL
          AND p.created_at > datetime('now', ?)""",
        [f"-{hours} hours"],
    ).fetchall()

    print(f"  Filled entry orders without positions: {len(entry_orphans)}")
    if entry_orphans:
        for r in entry_orphans[:5]:
            print(
                f"    Entry order {r['id']}: {r['city']} {r['market_date']} {r['bucket']} {r['side']}"
            )

    print(f"  Filled exit orders without valid source positions: {len(exit_orphans)}")
    if exit_orphans:
        for r in exit_orphans[:5]:
            print(
                "    Exit order {id}: {city} {market_date} {bucket} {side} source_position_id={source_position_id}".format(
                    id=r["id"],
                    city=r["city"],
                    market_date=r["market_date"],
                    bucket=r["bucket"],
                    side=r["side"],
                    source_position_id=r["source_position_id"],
                )
            )

    print(f"  Positions without orders: {len(orphan_positions)}")
    if orphan_positions:
        for r in orphan_positions[:5]:
            print(
                f"    Position {r['id']}: {r['city']} {r['market_date']} {r['bucket']} {r['side']}"
            )

    check3_pass = len(entry_orphans) == 0 and len(exit_orphans) == 0 and len(orphan_positions) == 0

    # ── 4. Position lifecycle status ─────────────────────────
    print("\n── 4. POSITION LIFECYCLE STATUS ──")

    pos_stats = conn.execute(
        """SELECT status, exit_strategy, COUNT(*) as n,
                  ROUND(SUM(COALESCE(pnl, 0)), 0) as total_pnl
        FROM v2_positions
        GROUP BY status, exit_strategy
        ORDER BY status, exit_strategy"""
    ).fetchall()

    print(f"  {'Status':10s} {'Exit Strategy':20s} {'Count':>6s} {'P&L':>10s}")
    print(f"  {'-' * 50}")
    for r in pos_stats:
        print(
            f"  {r['status']:10s} {r['exit_strategy'] or 'N/A':20s} {r['n']:>6d} ${r['total_pnl']:>+8.0f}"
        )

    # Trailing TP activity
    tp_activated = conn.execute(
        "SELECT COUNT(*) as n FROM v2_positions WHERE tp_activated = 1"
    ).fetchone()
    print(f"\n  Trailing TP activated: {tp_activated['n']}")

    # ── Summary ──────────────────────────────────────────────
    print(f"\n{'=' * 80}")
    print(f"  VERDICT: {'PASS' if (check1_pass and check3_pass) else 'ISSUES FOUND'}")
    print(f"    Order comparison: {'PASS' if check1_pass else 'FAIL — mismatches found'}")
    print(f"    Orphan check:     {'PASS' if check3_pass else 'FAIL — orphans found'}")
    print(f"{'=' * 80}")

    conn.close()
    return check1_pass and check3_pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="V2 execution validation")
    parser.add_argument("--hours", type=int, default=48, help="Lookback window (hours)")
    args = parser.parse_args()
    ok = run_validation(args.hours)
    sys.exit(0 if ok else 1)
