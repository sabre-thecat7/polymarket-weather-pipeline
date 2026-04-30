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


def _entry_price_expr(order_alias: str, signal_alias: str) -> str:
    """Return the side-normalized entry price SQL expression."""
    return (
        "COALESCE("  # noqa: ISC003
        f"{order_alias}.price, "
        f"CASE WHEN COALESCE({order_alias}.side, {signal_alias}.side) = 'YES' THEN {signal_alias}.mkt_prob "
        f"ELSE (1.0 - {signal_alias}.mkt_prob) END)"
    )


def _signal_price_expr(signal_alias: str) -> str:
    """Return the side-normalized signal price proxy."""
    return (
        f"CASE WHEN {signal_alias}.side = 'YES' THEN {signal_alias}.mkt_prob "
        f"ELSE (1.0 - {signal_alias}.mkt_prob) END"
    )


def _entry_tier_expr(price_expr: str) -> str:
    """Bucket entry prices into execution-relevant tiers."""
    return (
        "CASE "
        f"WHEN {price_expr} IS NULL THEN 'unknown' "
        f"WHEN {price_expr} < 0.10 THEN 'lotto' "
        f"WHEN {price_expr} < 0.50 THEN 'core' "
        f"WHEN {price_expr} < 0.70 THEN 'mid' "
        f"WHEN {price_expr} < 0.85 THEN 'expensive' "
        "ELSE 'very_exp' END"
    )


def _profit_factor(gross_profit: float, gross_loss: float) -> float | None:
    """Return profit factor with explicit no-loss/no-profit handling."""
    if gross_loss > 0:
        return gross_profit / gross_loss
    if gross_profit > 0:
        return float("inf")
    return None


def _format_pf(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value == float("inf"):
        return "inf"
    return f"{value:.2f}"


def _summarize_yes_rows(rows: list[dict[str, object]]) -> dict[str, object]:
    closed_rows = [row for row in rows if row["is_closed"]]
    gross_profit = sum(row["pnl"] for row in closed_rows if row["pnl"] > 0)
    gross_loss = sum(abs(row["pnl"]) for row in closed_rows if row["pnl"] < 0)
    total_pnl = sum(row["pnl"] for row in closed_rows)
    closed_count = len(closed_rows)
    cost_basis_closed = sum(row["cost_basis"] for row in closed_rows)
    wins = sum(1 for row in closed_rows if row["pnl"] > 0)

    return {
        "opened_count": len(rows),
        "closed_count": closed_count,
        "open_count": len(rows) - closed_count,
        "resolved_dates": len({row["market_date"] for row in closed_rows}),
        "wins": wins,
        "win_rate": wins / closed_count if closed_count else None,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "pnl": total_pnl,
        "cost_basis_closed": cost_basis_closed,
        "roi": total_pnl / cost_basis_closed if cost_basis_closed else None,
        "profit_factor": _profit_factor(gross_profit, gross_loss),
    }


def _lead_label(lead_hours: int) -> str:
    """Render lead hours as the D-N shorthand used in reports."""
    if lead_hours == 0:
        return "D-0"
    if lead_hours == 24:
        return "D-1"
    if lead_hours == 48:
        return "D-2"
    return f"{lead_hours}h"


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
    lotto_price_expr = _entry_price_expr("o", "s")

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


def collect_dry_live_segment_gap(conn: sqlite3.Connection, hours: int) -> dict[str, object]:
    """Summarize dry-vs-live conversion gaps for the live-scope signal set.

    This keeps the denominator fixed to recent live-scope signals, then pivots dry/live
    order and position outcomes by lead x side x entry tier so that sleeve-level gaps
    are visible without conflating them with out-of-scope dry traffic.
    """

    lookback = f"-{hours} hours"
    signal_ts = _sqlite_utc_expr("s.ts")
    signal_scope_sql, signal_scope_params = _live_scope_clause("s")
    tier_expr = _entry_tier_expr(_signal_price_expr("s"))

    segment_rows = conn.execute(
        f"""
        WITH live_scope_signals AS (
            SELECT
                s.id,
                s.city,
                s.market_date,
                s.bucket,
                s.side,
                s.lead_hours,
                {tier_expr} AS tier
            FROM v2_signals s
            WHERE {signal_ts} > datetime('now', ?)
              AND {signal_scope_sql}
        ),
        signal_outcomes AS (
            SELECT
                s.id AS signal_id,
                s.city,
                s.market_date,
                s.bucket,
                s.side,
                s.lead_hours,
                s.tier,
                MAX(CASE WHEN o.mode = 'dry' THEN 1 ELSE 0 END) AS dry_has_order,
                MAX(CASE WHEN o.mode = 'live' THEN 1 ELSE 0 END) AS live_has_order,
                MAX(CASE WHEN o.mode = 'dry' AND p.id IS NOT NULL THEN 1 ELSE 0 END) AS dry_has_position,
                MAX(CASE WHEN o.mode = 'live' AND p.id IS NOT NULL THEN 1 ELSE 0 END) AS live_has_position,
                MAX(CASE WHEN o.mode = 'live' AND o.status = 'rejected' THEN 1 ELSE 0 END) AS live_rejected,
                MAX(CASE WHEN o.mode = 'live' AND o.status = 'cancelled' THEN 1 ELSE 0 END) AS live_cancelled,
                MAX(CASE WHEN o.mode = 'live' AND o.status IN ('new', 'sent', 'acked') THEN 1 ELSE 0 END) AS live_active,
                MAX(CASE
                        WHEN o.mode = 'live' AND o.status IN ('filled', 'partial') AND p.id IS NULL
                        THEN 1 ELSE 0 END) AS live_filled_no_position
            FROM live_scope_signals s
            LEFT JOIN v2_orders o ON o.signal_id = s.id
                AND COALESCE(o.order_action, 'BUY') != 'SELL'
            LEFT JOIN v2_positions p ON p.order_id = o.id
            GROUP BY s.id, s.city, s.market_date, s.bucket, s.side, s.lead_hours, s.tier
        )
        SELECT
            lead_hours,
            side,
            tier,
            COUNT(*) AS signal_count,
            SUM(dry_has_order) AS dry_ordered_signals,
            SUM(live_has_order) AS live_ordered_signals,
            SUM(dry_has_position) AS dry_opened_signals,
            SUM(live_has_position) AS live_opened_signals,
            SUM(CASE WHEN dry_has_order = 1 AND live_has_order = 0 THEN 1 ELSE 0 END) AS dry_only_ordered_signals,
            SUM(CASE WHEN dry_has_position = 1 AND live_has_position = 0 THEN 1 ELSE 0 END) AS dry_only_opened_signals,
            SUM(live_rejected) AS live_rejected_signals,
            SUM(live_cancelled) AS live_cancelled_signals,
            SUM(live_active) AS live_active_signals,
            SUM(live_filled_no_position) AS live_filled_no_position_signals
        FROM signal_outcomes
        GROUP BY lead_hours, side, tier
        ORDER BY dry_only_opened_signals DESC, dry_only_ordered_signals DESC, lead_hours ASC, side ASC, tier ASC
        """,
        [lookback, *signal_scope_params],
    ).fetchall()

    reject_reason_rows = conn.execute(
        f"""
        WITH live_scope_signals AS (
            SELECT
                s.id,
                s.side,
                s.lead_hours,
                {tier_expr} AS tier
            FROM v2_signals s
            WHERE {signal_ts} > datetime('now', ?)
              AND {signal_scope_sql}
        )
        SELECT
            s.lead_hours,
            s.side,
            s.tier,
            COALESCE(NULLIF(o.reject_reason, ''), 'unknown') AS reject_reason,
            COUNT(*) AS rejected_orders
        FROM live_scope_signals s
        JOIN v2_orders o ON o.signal_id = s.id
            AND COALESCE(o.order_action, 'BUY') != 'SELL'
            AND o.mode = 'live'
            AND o.status = 'rejected'
        GROUP BY s.lead_hours, s.side, s.tier, COALESCE(NULLIF(o.reject_reason, ''), 'unknown')
        ORDER BY s.lead_hours ASC, s.side ASC, s.tier ASC, rejected_orders DESC, reject_reason ASC
        """,
        [lookback, *signal_scope_params],
    ).fetchall()

    dry_only_rows = conn.execute(
        f"""
        WITH live_scope_signals AS (
            SELECT
                s.id,
                s.city,
                s.market_date,
                s.bucket,
                s.side,
                s.lead_hours,
                {tier_expr} AS tier
            FROM v2_signals s
            WHERE {signal_ts} > datetime('now', ?)
              AND {signal_scope_sql}
        ),
        signal_outcomes AS (
            SELECT
                s.city,
                s.market_date,
                s.bucket,
                s.side,
                s.lead_hours,
                s.tier,
                MAX(CASE WHEN o.mode = 'dry' THEN 1 ELSE 0 END) AS dry_has_order,
                MAX(CASE WHEN o.mode = 'live' THEN 1 ELSE 0 END) AS live_has_order,
                MAX(CASE WHEN o.mode = 'dry' AND p.id IS NOT NULL THEN 1 ELSE 0 END) AS dry_has_position,
                MAX(CASE WHEN o.mode = 'live' AND p.id IS NOT NULL THEN 1 ELSE 0 END) AS live_has_position
            FROM live_scope_signals s
            LEFT JOIN v2_orders o ON o.signal_id = s.id
                AND COALESCE(o.order_action, 'BUY') != 'SELL'
            LEFT JOIN v2_positions p ON p.order_id = o.id
            GROUP BY s.id, s.city, s.market_date, s.bucket, s.side, s.lead_hours, s.tier
        )
        SELECT city, market_date, bucket, side, lead_hours, tier
        FROM signal_outcomes
        WHERE dry_has_order = 1 AND live_has_order = 0
        ORDER BY lead_hours ASC, side ASC, tier ASC, city ASC, market_date ASC, bucket ASC
        """,
        [lookback, *signal_scope_params],
    ).fetchall()

    reject_reasons_by_segment: dict[tuple[int, str, str], list[dict[str, object]]] = {}
    for row in reject_reason_rows:
        key = (row["lead_hours"], row["side"], row["tier"])
        reject_reasons_by_segment.setdefault(key, []).append(
            {"reason": row["reject_reason"], "count": row["rejected_orders"]}
        )

    segments: list[dict[str, object]] = []
    for row in segment_rows:
        dry_ordered = row["dry_ordered_signals"]
        dry_opened = row["dry_opened_signals"]
        segment_key = (row["lead_hours"], row["side"], row["tier"])
        segments.append(
            {
                "lead_hours": row["lead_hours"],
                "lead_label": _lead_label(row["lead_hours"]),
                "side": row["side"],
                "tier": row["tier"],
                "signal_count": row["signal_count"],
                "dry_ordered_signals": dry_ordered,
                "live_ordered_signals": row["live_ordered_signals"],
                "dry_opened_signals": dry_opened,
                "live_opened_signals": row["live_opened_signals"],
                "dry_only_ordered_signals": row["dry_only_ordered_signals"],
                "dry_only_opened_signals": row["dry_only_opened_signals"],
                "live_rejected_signals": row["live_rejected_signals"],
                "live_cancelled_signals": row["live_cancelled_signals"],
                "live_active_signals": row["live_active_signals"],
                "live_filled_no_position_signals": row["live_filled_no_position_signals"],
                "reject_reasons": reject_reasons_by_segment.get(segment_key, []),
                "live_dry_order_ratio": (
                    row["live_ordered_signals"] / dry_ordered if dry_ordered > 0 else None
                ),
                "live_dry_open_ratio": (
                    row["live_opened_signals"] / dry_opened if dry_opened > 0 else None
                ),
            }
        )

    return {
        "segments": segments,
        "dry_only_keys": [
            (
                row["city"],
                row["market_date"],
                row["bucket"],
                row["side"],
                row["lead_hours"],
                row["tier"],
            )
            for row in dry_only_rows
        ],
    }


def collect_xgb_shadow_coverage(conn: sqlite3.Connection, hours: int) -> dict[str, object]:
    """Summarize recent XGB shadow coverage alongside OLS by lead.

    Coverage is deduped to exact signal keys `(city, market_date, bucket, side, lead)` so
    repeated cycle writes do not overstate either shadow availability or disagreement blocks.
    """

    lookback = f"-{hours} hours"
    signal_ts = _sqlite_utc_expr("ts")
    block_ts = _sqlite_utc_expr("ts")

    signal_columns = {row[1] for row in conn.execute("PRAGMA table_info(v2_signals)").fetchall()}
    block_table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_signal_blocks'"
    ).fetchone()

    has_xgb_confirmed = "xgb_confirmed" in signal_columns
    has_xgb_disagree = "xgb_disagree" in signal_columns
    select_columns = [
        "signal_source",
        "lead_hours",
        "city",
        "market_date",
        "bucket",
        "side",
        "ts",
    ]
    if has_xgb_confirmed:
        select_columns.append("xgb_confirmed")
    if has_xgb_disagree:
        select_columns.append("xgb_disagree")

    signal_rows = conn.execute(
        f"""SELECT {", ".join(select_columns)}
            FROM v2_signals
            WHERE {signal_ts} > datetime('now', ?)
              AND lead_hours BETWEEN 0 AND 48""",
        [lookback],
    ).fetchall()

    deduped_signals: dict[tuple[object, ...], dict[str, object]] = {}
    for row in signal_rows:
        source = (row["signal_source"] or "").lower()
        if source not in {"ols", "xgb"}:
            continue

        lead_hours = row["lead_hours"]
        if lead_hours is None:
            continue

        signal_key = (
            source,
            lead_hours,
            row["city"],
            row["market_date"],
            row["bucket"],
            row["side"],
        )
        record = deduped_signals.setdefault(
            signal_key,
            {
                "ts": row["ts"],
                "xgb_confirmed": False,
                "xgb_disagree": False,
            },
        )
        if (row["ts"] or "") > (record["ts"] or ""):
            record["ts"] = row["ts"]
        if has_xgb_confirmed and row["xgb_confirmed"]:
            record["xgb_confirmed"] = True
        if has_xgb_disagree and row["xgb_disagree"]:
            record["xgb_disagree"] = True

    lead_rollups: dict[int, dict[str, object]] = {}

    def _lead_metrics(lead_hours: int) -> dict[str, object]:
        return lead_rollups.setdefault(
            lead_hours,
            {
                "lead_hours": lead_hours,
                "lead_label": _lead_label(lead_hours),
                "ols_keys": set(),
                "xgb_keys": set(),
                "xgb_confirmed_keys": set(),
                "xgb_disagree_state_keys": set(),
                "active_block_keys": set(),
                "mis_scoped_active_block_keys": set(),
                "shadow_candidate_keys": set(),
                "last_ols_ts": None,
                "last_xgb_ts": None,
            },
        )

    for signal_key, record in deduped_signals.items():
        source, lead_hours, city, market_date, bucket, side = signal_key
        metrics = _lead_metrics(lead_hours)
        comparable_key = (lead_hours, city, market_date, bucket, side)
        ts_value = record["ts"]

        if source == "ols":
            metrics["ols_keys"].add(comparable_key)
            if record["xgb_confirmed"]:
                metrics["xgb_confirmed_keys"].add(comparable_key)
            if record["xgb_disagree"]:
                metrics["xgb_disagree_state_keys"].add(comparable_key)
            if ts_value and (metrics["last_ols_ts"] is None or ts_value > metrics["last_ols_ts"]):
                metrics["last_ols_ts"] = ts_value
        elif source == "xgb":
            metrics["xgb_keys"].add(comparable_key)
            if ts_value and (metrics["last_xgb_ts"] is None or ts_value > metrics["last_xgb_ts"]):
                metrics["last_xgb_ts"] = ts_value

    if block_table_exists:
        block_rows = conn.execute(
            f"""SELECT lead_hours, city, market_date, bucket, side, reason
                FROM v2_signal_blocks
                WHERE {block_ts} > datetime('now', ?)
                  AND reason IN ('xgb_disagree', 'xgb_disagree_shadow')""",
            [lookback],
        ).fetchall()

        for row in block_rows:
            lead_hours = row["lead_hours"]
            if lead_hours is None:
                continue

            metrics = _lead_metrics(lead_hours)
            comparable_key = (
                lead_hours,
                row["city"],
                row["market_date"],
                row["bucket"],
                row["side"],
            )
            if row["reason"] == "xgb_disagree":
                if lead_hours == 24:
                    metrics["active_block_keys"].add(comparable_key)
                else:
                    metrics["mis_scoped_active_block_keys"].add(comparable_key)
            elif row["reason"] == "xgb_disagree_shadow":
                metrics["shadow_candidate_keys"].add(comparable_key)

    leads: list[dict[str, object]] = []
    missing_shadow_keys: list[tuple[object, ...]] = []
    for lead_hours in sorted(lead_rollups):
        metrics = lead_rollups[lead_hours]
        ols_keys = metrics["ols_keys"]
        xgb_keys = metrics["xgb_keys"]
        matched_keys = ols_keys & xgb_keys
        missing_keys = sorted(ols_keys - xgb_keys)
        xgb_only_keys = xgb_keys - ols_keys
        missing_shadow_keys.extend(missing_keys)
        leads.append(
            {
                "lead_hours": lead_hours,
                "lead_label": metrics["lead_label"],
                "ols_signal_keys": len(ols_keys),
                "xgb_signal_keys": len(xgb_keys),
                "matched_signal_keys": len(matched_keys),
                "ols_without_xgb_keys": len(missing_keys),
                "xgb_only_signal_keys": len(xgb_only_keys),
                "shadow_coverage_ratio": (len(matched_keys) / len(ols_keys) if ols_keys else None),
                "xgb_confirmed_keys": len(metrics["xgb_confirmed_keys"]),
                "xgb_disagree_state_keys": len(metrics["xgb_disagree_state_keys"]),
                "active_block_keys": len(metrics["active_block_keys"]),
                "mis_scoped_active_block_keys": len(metrics["mis_scoped_active_block_keys"]),
                "shadow_candidate_keys": len(metrics["shadow_candidate_keys"]),
                "last_ols_ts": metrics["last_ols_ts"],
                "last_xgb_ts": metrics["last_xgb_ts"],
            }
        )

    missing_shadow_keys.sort()
    return {
        "leads": leads,
        "missing_shadow_keys": missing_shadow_keys,
    }


def collect_xgb_live_policy_summary(conn: sqlite3.Connection, hours: int) -> dict[str, object]:
    """Summarize XGB live-pilot order outcomes by entry tier and reject reason."""

    lookback = f"-{hours} hours"
    signal_ts = _sqlite_utc_expr("s.ts")
    order_ts = _sqlite_utc_expr("COALESCE(o.created_at, o.ts)")
    signal_scope_sql, signal_scope_params = _live_scope_clause("s")
    tier_expr = _entry_tier_expr(_entry_price_expr("o", "s"))

    rows = conn.execute(
        f"""
        SELECT
            s.lead_hours,
            {tier_expr} AS tier,
            CASE
                WHEN o.id IS NULL THEN 'emitted_no_live_order'
                WHEN o.status = 'rejected' THEN 'rejected'
                ELSE 'accepted_or_pending'
            END AS outcome,
            CASE
                WHEN o.id IS NULL THEN 'no_live_order'
                WHEN o.status = 'rejected' THEN COALESCE(NULLIF(o.reject_reason, ''), 'unknown')
                ELSE COALESCE(NULLIF(o.status, ''), 'unknown')
            END AS reason,
            COUNT(*) AS n
        FROM v2_signals s
        LEFT JOIN v2_orders o ON o.signal_id = s.id
            AND COALESCE(o.order_action, 'BUY') != 'SELL'
            AND o.mode = 'live'
            AND {order_ts} > datetime('now', ?)
        WHERE {signal_ts} > datetime('now', ?)
          AND COALESCE(s.signal_source, '') = 'xgb'
          AND {signal_scope_sql}
        GROUP BY s.lead_hours, tier, outcome, reason
        ORDER BY s.lead_hours ASC, tier ASC, outcome ASC, n DESC, reason ASC
        """,
        [lookback, lookback, *signal_scope_params],
    ).fetchall()

    return {
        "rows": [
            {
                "lead_hours": row["lead_hours"],
                "lead_label": _lead_label(row["lead_hours"]),
                "tier": row["tier"],
                "outcome": row["outcome"],
                "reason": row["reason"],
                "count": row["n"],
            }
            for row in rows
        ]
    }


def collect_yes_watch_summary(
    conn: sqlite3.Connection,
    *,
    min_market_date: str | None = None,
    live_cities: set[str] | None = None,
) -> dict[str, object]:
    """Summarize live/dry YES performance for the current live-city roster.

    The report is position-based so it reflects what actually opened. Matched
    keys compare live and dry positions on the same city/date/bucket/lead tuple.
    """

    start_date = min_market_date or v2cfg.DRY_EPOCH_DATE
    scoped_cities = sorted(v2cfg.V2_LIVE_CITIES if live_cities is None else live_cities)
    city_clause = ""
    city_params: list[object] = []
    if scoped_cities:
        city_clause = " AND p.city IN ({})".format(", ".join("?" for _ in scoped_cities))
        city_params = list(scoped_cities)

    tier_expr = _entry_tier_expr("p.entry_price")
    position_rows = conn.execute(
        f"""
        SELECT
            p.mode,
            p.city,
            p.market_date,
            p.bucket,
            p.side,
            p.entry_price,
            p.shares,
            COALESCE(p.cost_basis, p.entry_price * p.shares, 0.0) AS cost_basis,
            p.status,
            p.pnl,
            COALESCE(o.lead_hours, 0) AS lead_hours,
            COALESCE(NULLIF(o.signal_source, ''), 'unknown') AS signal_source,
            {tier_expr} AS tier
        FROM v2_positions p
        JOIN v2_orders o ON o.id = p.order_id
        WHERE p.mode IN ('live', 'dry')
          AND p.side = 'YES'
          AND COALESCE(o.order_action, 'BUY') != 'SELL'
          AND p.market_date >= ?
          {city_clause}
        ORDER BY p.mode ASC, p.city ASC, p.market_date ASC, p.bucket ASC
        """,
        [start_date, *city_params],
    ).fetchall()

    normalized_rows: list[dict[str, object]] = []
    for row in position_rows:
        is_closed = row["status"] == "closed" and row["pnl"] is not None
        normalized_rows.append(
            {
                "mode": row["mode"],
                "city": row["city"],
                "market_date": row["market_date"],
                "bucket": row["bucket"],
                "side": row["side"],
                "entry_price": float(row["entry_price"] or 0.0),
                "shares": float(row["shares"] or 0.0),
                "cost_basis": float(row["cost_basis"] or 0.0),
                "status": row["status"],
                "pnl": float(row["pnl"] or 0.0) if is_closed else 0.0,
                "is_closed": is_closed,
                "lead_hours": int(row["lead_hours"] or 0),
                "lead_label": _lead_label(int(row["lead_hours"] or 0)),
                "signal_source": row["signal_source"],
                "tier": row["tier"],
            }
        )

    overall = []
    for mode in ("live", "dry"):
        stats = _summarize_yes_rows([row for row in normalized_rows if row["mode"] == mode])
        overall.append({"mode": mode, **stats})

    by_city: list[dict[str, object]] = []
    for mode in ("live", "dry"):
        cities = sorted({row["city"] for row in normalized_rows if row["mode"] == mode})
        for city in cities:
            stats = _summarize_yes_rows(
                [row for row in normalized_rows if row["mode"] == mode and row["city"] == city]
            )
            by_city.append({"mode": mode, "city": city, **stats})

    by_segment: list[dict[str, object]] = []
    segment_keys = sorted(
        {
            (row["mode"], row["lead_hours"], row["tier"], row["signal_source"])
            for row in normalized_rows
        },
        key=lambda key: (key[0], key[1], str(key[2]), str(key[3])),
    )
    for mode, lead_hours, tier, signal_source in segment_keys:
        stats = _summarize_yes_rows(
            [
                row
                for row in normalized_rows
                if row["mode"] == mode
                and row["lead_hours"] == lead_hours
                and row["tier"] == tier
                and row["signal_source"] == signal_source
            ]
        )
        by_segment.append(
            {
                "mode": mode,
                "lead_hours": lead_hours,
                "lead_label": _lead_label(lead_hours),
                "tier": tier,
                "signal_source": signal_source,
                **stats,
            }
        )

    key_rollup: dict[tuple[object, ...], dict[str, dict[str, object]]] = {}
    for row in normalized_rows:
        if not row["is_closed"]:
            continue
        key = (
            row["city"],
            row["market_date"],
            row["bucket"],
            row["side"],
            row["lead_hours"],
        )
        mode_stats = key_rollup.setdefault(key, {})
        current = mode_stats.setdefault(
            row["mode"],
            {
                "pnl": 0.0,
                "cost_basis": 0.0,
                "positions": 0,
                "wins": 0,
                "lead_label": row["lead_label"],
            },
        )
        current["pnl"] += row["pnl"]
        current["cost_basis"] += row["cost_basis"]
        current["positions"] += 1
        if row["pnl"] > 0:
            current["wins"] += 1

    matched_keys: list[dict[str, object]] = []
    for key, modes in key_rollup.items():
        if "live" not in modes or "dry" not in modes:
            continue
        city, market_date, bucket, side, lead_hours = key
        live_stats = modes["live"]
        dry_stats = modes["dry"]
        matched_keys.append(
            {
                "city": city,
                "market_date": market_date,
                "bucket": bucket,
                "side": side,
                "lead_hours": lead_hours,
                "lead_label": _lead_label(lead_hours),
                "live_pnl": live_stats["pnl"],
                "dry_pnl": dry_stats["pnl"],
                "live_minus_dry_pnl": live_stats["pnl"] - dry_stats["pnl"],
                "live_positions": live_stats["positions"],
                "dry_positions": dry_stats["positions"],
            }
        )

    matched_keys.sort(key=lambda row: (row["live_minus_dry_pnl"], row["city"], row["market_date"]))
    matched_live_pnl = sum(row["live_pnl"] for row in matched_keys)
    matched_dry_pnl = sum(row["dry_pnl"] for row in matched_keys)
    matched = {
        "matched_key_count": len(matched_keys),
        "live_pnl": matched_live_pnl,
        "dry_pnl": matched_dry_pnl,
        "live_minus_dry_pnl": matched_live_pnl - matched_dry_pnl,
        "live_worse_key_count": sum(1 for row in matched_keys if row["live_minus_dry_pnl"] < 0),
        "keys": matched_keys,
    }

    by_city.sort(key=lambda row: (row["mode"] != "live", row["pnl"]))
    by_segment.sort(key=lambda row: (row["mode"] != "live", row["pnl"]))
    return {
        "min_market_date": start_date,
        "live_cities": scoped_cities,
        "overall": overall,
        "by_city": by_city,
        "by_segment": by_segment,
        "matched": matched,
    }


def print_yes_watch_summary(summary: dict[str, object]) -> None:
    """Render live/dry YES watch metrics for current live cities."""
    print("\n── 9. LIVE YES WATCH ──")
    print(f"  Market-date floor: {summary['min_market_date']}")
    print(f"  Live-city scope:   {len(summary['live_cities'])} cities")

    def _render_row(label: str, stats: dict[str, object]) -> str:
        win_rate = stats["win_rate"]
        win_rate_str = f"{win_rate:.0%}" if win_rate is not None else " n/a"
        roi = stats["roi"]
        roi_str = f"{roi:.1%}" if roi is not None else " n/a"
        return (
            f"  {label:24s}"
            f" {stats['opened_count']:>5d}"
            f" {stats['closed_count']:>5d}"
            f" {stats['resolved_dates']:>5d}"
            f" {win_rate_str:>5s}"
            f" {_format_pf(stats['profit_factor']):>5s}"
            f" {roi_str:>7s}"
            f" ${stats['pnl']:>+9.2f}"
        )

    print("\n  Scope                    Open Closed Dates   WR    PF     ROI        P&L")
    print("  " + "-" * 78)
    for row in summary["overall"]:
        print(_render_row(f"{row['mode']} YES", row))

    live_city_rows = [row for row in summary["by_city"] if row["mode"] == "live"]
    if live_city_rows:
        print("\n  Live YES by city:")
        for row in live_city_rows[:10]:
            print(_render_row(row["city"], row))

    live_segment_rows = [row for row in summary["by_segment"] if row["mode"] == "live"]
    if live_segment_rows:
        print("\n  Live YES by lead x tier x source:")
        for row in live_segment_rows[:8]:
            label = f"{row['lead_label']} {row['tier']} {row['signal_source']}"
            print(_render_row(label, row))

    matched = summary["matched"]
    print("\n  Matched live/dry YES closed keys:")
    print(f"    Keys:          {matched['matched_key_count']}")
    print(f"    Live P&L:      ${matched['live_pnl']:+.2f}")
    print(f"    Dry P&L:       ${matched['dry_pnl']:+.2f}")
    print(f"    Live - Dry:    ${matched['live_minus_dry_pnl']:+.2f}")
    print(f"    Live worse:    {matched['live_worse_key_count']} keys")
    if matched["keys"]:
        print("\n  Worst matched live-vs-dry YES keys:")
        for row in matched["keys"][:8]:
            print(
                f"    {row['lead_label']} {row['city']} {row['market_date']} {row['bucket']}: "
                f"live ${row['live_pnl']:+.2f}, dry ${row['dry_pnl']:+.2f}, "
                f"delta ${row['live_minus_dry_pnl']:+.2f}"
            )


def print_xgb_shadow_coverage(summary: dict[str, object]) -> None:
    """Render recent XGB shadow coverage by lead."""
    print("\n── 8. XGB SHADOW COVERAGE ──")

    leads = summary["leads"]
    if not leads:
        print("  No OLS/XGB signal rows found in the lookback window")
        return

    print(
        "  Lead   OLS   XGB Match  Cov Missing XGBOnly Conf Disag ActBlk ScopeErr Shadow  Last XGB"
    )
    print("  " + "-" * 97)
    for lead in leads:
        coverage_ratio = lead["shadow_coverage_ratio"]
        coverage_str = f"{coverage_ratio:.0%}" if coverage_ratio is not None else " n/a"
        last_xgb_ts = lead["last_xgb_ts"] or "-"
        print(
            f"  {lead['lead_label']:5s}"
            f" {lead['ols_signal_keys']:>5d}"
            f" {lead['xgb_signal_keys']:>5d}"
            f" {lead['matched_signal_keys']:>5d}"
            f" {coverage_str:>5s}"
            f" {lead['ols_without_xgb_keys']:>7d}"
            f" {lead['xgb_only_signal_keys']:>7d}"
            f" {lead['xgb_confirmed_keys']:>4d}"
            f" {lead['xgb_disagree_state_keys']:>5d}"
            f" {lead['active_block_keys']:>6d}"
            f" {lead['mis_scoped_active_block_keys']:>8d}"
            f" {lead['shadow_candidate_keys']:>6d}"
            f"  {last_xgb_ts}"
        )

    if summary["missing_shadow_keys"]:
        print("\n  Top OLS keys without XGB shadow in lookback:")
        for lead_hours, city, market_date, bucket, side in summary["missing_shadow_keys"][:10]:
            print(f"    {_lead_label(lead_hours)} {side}: {city} {market_date} {bucket}")


def print_xgb_live_policy_summary(summary: dict[str, object]) -> None:
    """Render XGB live-pilot accept/reject telemetry by entry tier."""
    print("\n── 9. XGB LIVE POLICY ──")

    rows = summary["rows"]
    if not rows:
        print("  No XGB live-scope signals found in the lookback window")
        return

    print("  Lead  Tier       Outcome                Reason                         Count")
    print("  " + "-" * 75)
    for row in rows[:16]:
        print(
            f"  {row['lead_label']:5s}"
            f" {row['tier']:<10s}"
            f" {row['outcome']:<22s}"
            f" {row['reason']:<30s}"
            f" {row['count']:>5d}"
        )


def print_dry_live_segment_gap(summary: dict[str, object]) -> None:
    """Render sleeve-level dry-vs-live conversion gaps."""
    print("\n── 7. DRY-vs-LIVE SEGMENT GAP ──")

    segments = summary["segments"]
    if not segments:
        print("  No live-scope signals found in the lookback window")
        return

    print(
        "  Segment                        Signals DryOrd LiveOrd  O%  DryOpen LiveOpen  P%  Rej Canc Active FNP DryOnly"
    )
    print("  " + "-" * 108)
    for segment in segments[:12]:
        order_ratio = segment["live_dry_order_ratio"]
        open_ratio = segment["live_dry_open_ratio"]
        label = f"{segment['lead_label']} {segment['side']} {segment['tier']}"
        order_ratio_str = f"{order_ratio:.0%}" if order_ratio is not None else " n/a"
        open_ratio_str = f"{open_ratio:.0%}" if open_ratio is not None else " n/a"
        print(
            f"  {label:28s}"
            f" {segment['signal_count']:>7d}"
            f" {segment['dry_ordered_signals']:>6d}"
            f" {segment['live_ordered_signals']:>7d}"
            f" {order_ratio_str:>4s}"
            f" {segment['dry_opened_signals']:>8d}"
            f" {segment['live_opened_signals']:>8d}"
            f" {open_ratio_str:>4s}"
            f" {segment['live_rejected_signals']:>4d}"
            f" {segment['live_cancelled_signals']:>4d}"
            f" {segment['live_active_signals']:>6d}"
            f" {segment['live_filled_no_position_signals']:>4d}"
            f" {segment['dry_only_ordered_signals']:>7d}"
        )
        if segment["reject_reasons"]:
            reason_str = ", ".join(
                f"{reason['reason']}={reason['count']}" for reason in segment["reject_reasons"][:3]
            )
            print(f"    reject reasons: {reason_str}")

    if summary["dry_only_keys"]:
        print("\n  Top dry-only live-scope keys (dry ordered, live silent):")
        for city, market_date, bucket, side, lead_hours, tier in summary["dry_only_keys"][:10]:
            print(f"    {_lead_label(lead_hours)} {side} {tier}: {city} {market_date} {bucket}")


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

    try:
        print_dry_live_segment_gap(collect_dry_live_segment_gap(conn, hours))
    except sqlite3.OperationalError as exc:
        print("\n── 7. DRY-vs-LIVE SEGMENT GAP ──")
        print(f"  Unavailable: {exc}")

    try:
        print_xgb_shadow_coverage(collect_xgb_shadow_coverage(conn, hours))
    except sqlite3.OperationalError as exc:
        print("\n── 8. XGB SHADOW COVERAGE ──")
        print(f"  Unavailable: {exc}")

    try:
        print_xgb_live_policy_summary(collect_xgb_live_policy_summary(conn, hours))
    except sqlite3.OperationalError as exc:
        print("\n── 9. XGB LIVE POLICY ──")
        print(f"  Unavailable: {exc}")

    try:
        print_yes_watch_summary(collect_yes_watch_summary(conn))
    except sqlite3.OperationalError as exc:
        print("\n── 10. LIVE YES WATCH ──")
        print(f"  Unavailable: {exc}")

    conn.close()
    return check1_pass and check3_pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="V2 execution validation")
    parser.add_argument("--hours", type=int, default=48, help="Lookback window (hours)")
    args = parser.parse_args()
    ok = run_validation(args.hours)
    sys.exit(0 if ok else 1)
