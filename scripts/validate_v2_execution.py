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
from v2 import config as v2cfg


def connect_trading_db() -> sqlite3.Connection:
    conn = sqlite3.connect(get_path("trading"))
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def _sqlite_utc_expr(column: str) -> str:
    """Normalize ISO-ish UTC timestamps for SQLite datetime comparisons."""
    return (
        "datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE("  # noqa: ISC003
        f"{column}, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', ''))"
    )


def _live_scope_clause(alias: str) -> tuple[str, list[object]]:
    """Return the SQL predicate + params that match OMS live-scope gating."""
    clauses = [f"{alias}.lead_hours <= ?"]
    params: list[object] = [v2cfg.V2_LIVE_MAX_LEAD_HOURS]

    live_cities = sorted(v2cfg.V2_LIVE_CITIES)
    if live_cities:
        placeholders = ", ".join("?" for _ in live_cities)
        clauses.append(f"{alias}.city IN ({placeholders})")
        params.extend(live_cities)

    return " AND ".join(clauses), params


def collect_live_scope_funnel(conn: sqlite3.Connection, hours: int) -> dict[str, object]:
    """Classify recent live-scope signal events into pre/post-OMS funnel buckets.

    The funnel is deliberately event-based: `v2_signal_blocks` covers candidates that
    never became signal rows, while `v2_signals -> v2_orders -> v2_positions` covers
    emitted signals that did reach OMS.
    """

    lookback = f"-{hours} hours"
    signal_ts = _sqlite_utc_expr("s.ts")
    block_ts = _sqlite_utc_expr("b.ts")
    order_ts = _sqlite_utc_expr("COALESCE(o.created_at, o.ts)")

    signal_scope_sql, signal_scope_params = _live_scope_clause("s")
    block_scope_sql, block_scope_params = _live_scope_clause("b")

    emitted_total = conn.execute(
        f"""SELECT COUNT(*) AS n
            FROM v2_signals s
            WHERE {signal_ts} > datetime('now', ?)""",
        [lookback],
    ).fetchone()[0]

    emitted_live_scope = conn.execute(
        f"""SELECT COUNT(*) AS n
            FROM v2_signals s
            WHERE {signal_ts} > datetime('now', ?)
              AND {signal_scope_sql}""",
        [lookback, *signal_scope_params],
    ).fetchone()[0]

    block_reason_rows = conn.execute(
        f"""SELECT b.reason, COUNT(*) AS n
            FROM v2_signal_blocks b
            WHERE {block_ts} > datetime('now', ?)
              AND {block_scope_sql}
            GROUP BY b.reason
            ORDER BY n DESC, b.reason ASC""",
        [lookback, *block_scope_params],
    ).fetchall()

    # Count rejected *orders* (not distinct signals) per reason so that
    # the totals stay consistent when one signal generates multiple
    # rejected orders with different reasons.
    reject_reason_rows = conn.execute(
        f"""SELECT COALESCE(NULLIF(o.reject_reason, ''), 'unknown') AS reject_reason,
                   COUNT(*) AS n
            FROM v2_orders o
            JOIN v2_signals s ON s.id = o.signal_id
            WHERE COALESCE(o.order_action, 'BUY') != 'SELL'
              AND o.mode = 'live'
              AND o.status = 'rejected'
              AND {order_ts} > datetime('now', ?)
              AND {signal_ts} > datetime('now', ?)
              AND {signal_scope_sql}
            GROUP BY COALESCE(NULLIF(o.reject_reason, ''), 'unknown')
            ORDER BY n DESC, reject_reason ASC""",
        [lookback, lookback, *signal_scope_params],
    ).fetchall()

    outcome_rows = conn.execute(
        f"""
        WITH order_rollup AS (
            SELECT
                o.signal_id,
                MAX(CASE WHEN o.status = 'rejected' THEN 1 ELSE 0 END) AS has_rejected,
                MAX(CASE WHEN o.status = 'cancelled' THEN 1 ELSE 0 END) AS has_cancelled,
                MAX(CASE WHEN o.status IN ('new', 'sent', 'acked') THEN 1 ELSE 0 END) AS has_active,
                MAX(CASE WHEN o.status IN ('filled', 'partial') THEN 1 ELSE 0 END) AS has_fill_event
            FROM v2_orders o
            WHERE COALESCE(o.order_action, 'BUY') != 'SELL'
              AND o.mode = 'live'
              AND {order_ts} > datetime('now', ?)
            GROUP BY o.signal_id
        ),
        position_rollup AS (
            SELECT o.signal_id, COUNT(DISTINCT p.id) AS position_count
            FROM v2_orders o
            JOIN v2_positions p ON p.order_id = o.id
            WHERE COALESCE(o.order_action, 'BUY') != 'SELL'
              AND o.mode = 'live'
              AND {order_ts} > datetime('now', ?)
            GROUP BY o.signal_id
        )
        SELECT
            CASE
                WHEN COALESCE(p.position_count, 0) > 0 THEN 'position_opened'
                WHEN COALESCE(o.has_fill_event, 0) = 1 THEN 'filled_no_position'
                WHEN COALESCE(o.has_active, 0) = 1 THEN 'live_order_active'
                WHEN COALESCE(o.has_cancelled, 0) = 1 THEN 'order_cancelled'
                WHEN COALESCE(o.has_rejected, 0) = 1 THEN 'oms_rejected'
                ELSE 'emitted_no_order'
            END AS outcome,
            COUNT(*) AS n
        FROM v2_signals s
        LEFT JOIN order_rollup o ON o.signal_id = s.id
        LEFT JOIN position_rollup p ON p.signal_id = s.id
        WHERE {signal_ts} > datetime('now', ?)
          AND {signal_scope_sql}
        GROUP BY outcome
        ORDER BY outcome
        """,
        [lookback, lookback, lookback, *signal_scope_params],
    ).fetchall()

    outcomes = {
        "emitted_no_order": 0,
        "oms_rejected": 0,
        "order_cancelled": 0,
        "live_order_active": 0,
        "filled_no_position": 0,
        "position_opened": 0,
    }
    for row in outcome_rows:
        outcomes[row["outcome"]] = row["n"]

    blocked_live_scope = sum(row["n"] for row in block_reason_rows)
    candidate_live_events = emitted_live_scope + blocked_live_scope

    return {
        "emitted_total": emitted_total,
        "emitted_live_scope": emitted_live_scope,
        "emitted_outside_live_scope": emitted_total - emitted_live_scope,
        "blocked_live_scope": blocked_live_scope,
        "candidate_live_events": candidate_live_events,
        "block_reasons": [(row["reason"], row["n"]) for row in block_reason_rows],
        "reject_reasons": [(row["reject_reason"], row["n"]) for row in reject_reason_rows],
        "outcomes": outcomes,
    }


def print_live_scope_funnel(summary: dict[str, object]) -> None:
    """Render the live-scope funnel summary collected by collect_live_scope_funnel()."""
    outcomes = summary["outcomes"]
    candidate_total = summary["candidate_live_events"]
    emitted_live = summary["emitted_live_scope"]

    print("\n── 5. LIVE-SCOPE FUNNEL ──")
    print(f"  Emitted signals (all):            {summary['emitted_total']}")
    print(f"  Emitted signals in live scope:    {emitted_live}")
    print(f"  Emitted signals outside live:     {summary['emitted_outside_live_scope']}")
    print(f"  Pre-OMS blocked live events:      {summary['blocked_live_scope']}")
    print(f"  Total live candidate events:      {candidate_total}")

    if candidate_total > 0:
        print(
            f"  Position-open rate from live candidates: {outcomes['position_opened'] / candidate_total:.1%}"
        )
    if emitted_live > 0:
        print(
            f"  Position-open rate after emission:       {outcomes['position_opened'] / emitted_live:.1%}"
        )

    print("\n  Post-OMS outcomes (live-scope emitted signals):")
    print(f"    Silent no-order skips:          {outcomes['emitted_no_order']}")
    print(f"    OMS rejected orders:            {outcomes['oms_rejected']}")
    print(f"    Cancelled orders:               {outcomes['order_cancelled']}")
    print(f"    Active live orders:             {outcomes['live_order_active']}")
    print(f"    Filled without position:        {outcomes['filled_no_position']}")
    print(f"    Positions opened:               {outcomes['position_opened']}")

    if summary["reject_reasons"]:
        print("\n  Top OMS reject reasons:")
        for reason, count in summary["reject_reasons"][:5]:
            print(f"    {reason}: {count}")

    if summary["block_reasons"]:
        print("\n  Top pre-OMS block reasons:")
        for reason, count in summary["block_reasons"][:5]:
            print(f"    {reason}: {count}")


def collect_lotto_dry_live_gap(conn: sqlite3.Connection, hours: int) -> dict[str, object]:
    """Compare lotto entry fire/open rates between dry and live modes.

    Lotto classification is side-normalized: YES uses YES price, NO uses NO-equivalent
    price from market probability. This catches cheap-entry contracts regardless of side.
    """

    lookback = f"-{hours} hours"
    order_ts = _sqlite_utc_expr("COALESCE(o.created_at, o.ts)")
    signal_ts = _sqlite_utc_expr("s.ts")
    lotto_price_expr = (
        "COALESCE(o.price, CASE WHEN o.side = 'YES' THEN s.mkt_prob ELSE (1.0 - s.mkt_prob) END)"
    )

    fired_rows = conn.execute(
        f"""SELECT o.mode, COUNT(*) AS n
            FROM v2_orders o
            LEFT JOIN v2_signals s ON s.id = o.signal_id
            WHERE COALESCE(o.order_action, 'BUY') != 'SELL'
              AND {order_ts} > datetime('now', ?)
              AND {lotto_price_expr} < 0.10
            GROUP BY o.mode""",
        [lookback],
    ).fetchall()

    opened_rows = conn.execute(
        f"""SELECT o.mode, COUNT(DISTINCT p.id) AS n
            FROM v2_orders o
            JOIN v2_positions p ON p.order_id = o.id
            LEFT JOIN v2_signals s ON s.id = o.signal_id
            WHERE COALESCE(o.order_action, 'BUY') != 'SELL'
              AND {order_ts} > datetime('now', ?)
              AND {lotto_price_expr} < 0.10
            GROUP BY o.mode""",
        [lookback],
    ).fetchall()

    signal_rows = conn.execute(
        f"""SELECT s.signal_source, COUNT(*) AS n
            FROM v2_signals s
            WHERE {signal_ts} > datetime('now', ?)
              AND s.mkt_prob < 0.10
            GROUP BY s.signal_source""",
        [lookback],
    ).fetchall()

    dry_only_rows = conn.execute(
        f"""
        WITH lotto_entries AS (
            SELECT o.mode, o.city, o.market_date, o.bucket, o.side, COUNT(*) AS n
            FROM v2_orders o
            LEFT JOIN v2_signals s ON s.id = o.signal_id
            WHERE COALESCE(o.order_action, 'BUY') != 'SELL'
              AND {order_ts} > datetime('now', ?)
              AND {lotto_price_expr} < 0.10
            GROUP BY o.mode, o.city, o.market_date, o.bucket, o.side
        ),
        pivoted AS (
            SELECT
                city,
                market_date,
                bucket,
                side,
                SUM(CASE WHEN mode = 'dry' THEN n ELSE 0 END) AS dry_count,
                SUM(CASE WHEN mode = 'live' THEN n ELSE 0 END) AS live_count
            FROM lotto_entries
            GROUP BY city, market_date, bucket, side
        )
        SELECT city, market_date, bucket, side, dry_count, live_count
        FROM pivoted
        WHERE dry_count > 0 AND live_count = 0
        ORDER BY dry_count DESC, city ASC, market_date ASC, bucket ASC, side ASC
        """,
        [lookback],
    ).fetchall()

    fired_by_mode = {"dry": 0, "live": 0}
    for row in fired_rows:
        mode = row["mode"]
        if mode in fired_by_mode:
            fired_by_mode[mode] = row["n"]

    opened_by_mode = {"dry": 0, "live": 0}
    for row in opened_rows:
        mode = row["mode"]
        if mode in opened_by_mode:
            opened_by_mode[mode] = row["n"]

    signals_by_source = {"ols": 0, "xgb": 0}
    for row in signal_rows:
        source = row["signal_source"]
        if source in signals_by_source:
            signals_by_source[source] = row["n"]

    dry_live_fire_ratio = (
        fired_by_mode["live"] / fired_by_mode["dry"] if fired_by_mode["dry"] > 0 else None
    )
    dry_live_open_ratio = (
        opened_by_mode["live"] / opened_by_mode["dry"] if opened_by_mode["dry"] > 0 else None
    )

    return {
        "signals_by_source": signals_by_source,
        "fired_by_mode": fired_by_mode,
        "opened_by_mode": opened_by_mode,
        "dry_live_fire_ratio": dry_live_fire_ratio,
        "dry_live_open_ratio": dry_live_open_ratio,
        "dry_only_keys": [
            (row["city"], row["market_date"], row["bucket"], row["side"], row["dry_count"])
            for row in dry_only_rows
        ],
    }


def print_lotto_dry_live_gap(summary: dict[str, object]) -> None:
    """Render dry-vs-live lotto fire/open gap telemetry."""
    fired = summary["fired_by_mode"]
    opened = summary["opened_by_mode"]

    print("\n── 6. LOTTO DRY-vs-LIVE FIRE GAP ──")
    print(f"  Lotto signals (OLS):              {summary['signals_by_source']['ols']}")
    print(f"  Lotto signals (XGB):              {summary['signals_by_source']['xgb']}")
    print(f"  Fired lotto entries (dry):        {fired['dry']}")
    print(f"  Fired lotto entries (live):       {fired['live']}")
    print(f"  Opened lotto positions (dry):     {opened['dry']}")
    print(f"  Opened lotto positions (live):    {opened['live']}")

    fire_ratio = summary["dry_live_fire_ratio"]
    if fire_ratio is not None:
        print(f"  Live/Dry fire ratio:              {fire_ratio:.1%}")

    open_ratio = summary["dry_live_open_ratio"]
    if open_ratio is not None:
        print(f"  Live/Dry open ratio:              {open_ratio:.1%}")

    if summary["dry_only_keys"]:
        print("\n  Top dry-only lotto keys (no live fire):")
        for city, market_date, bucket, side, dry_count in summary["dry_only_keys"][:10]:
            print(f"    {city} {market_date} {bucket} {side}: dry={dry_count}, live=0")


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

    try:
        print_live_scope_funnel(collect_live_scope_funnel(conn, hours))
    except sqlite3.OperationalError as exc:
        print("\n── 5. LIVE-SCOPE FUNNEL ──")
        print(f"  Unavailable: {exc}")

    try:
        print_lotto_dry_live_gap(collect_lotto_dry_live_gap(conn, hours))
    except sqlite3.OperationalError as exc:
        print("\n── 6. LOTTO DRY-vs-LIVE FIRE GAP ──")
        print(f"  Unavailable: {exc}")

    conn.close()
    return check1_pass and check3_pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="V2 execution validation")
    parser.add_argument("--hours", type=int, default=48, help="Lookback window (hours)")
    args = parser.parse_args()
    ok = run_validation(args.hours)
    sys.exit(0 if ok else 1)
