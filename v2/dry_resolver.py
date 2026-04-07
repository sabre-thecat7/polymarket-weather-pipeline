"""V2 dry-run position resolver.

Resolves V2 dry-run positions against actual outcomes using:
  1. Polymarket market snapshots (winning bucket YES price ≥ 97¢)
  2. WU daily temps (fallback — _bucket_contains_temp)

Runs as standalone CLI or wired into V2 main loop.

Usage:
    python -m v2.dry_resolver                # resolve all pending
    python -m v2.dry_resolver --date 2026-03-23  # resolve specific date
"""

import logging
import os
import re
import sqlite3
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn

log = logging.getLogger(__name__)


def _bucket_contains_temp(bucket: str, temp: float) -> bool:
    """Check if a temperature falls within a bucket label.

    Aligned with position_manager._check_bucket_match for consistent resolution.
    """
    # "42-43" → 42 <= temp <= 43 (inclusive both ends, matches Polymarket bucket semantics)
    m = re.match(r"(-?\d+)-(-?\d+)", bucket)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return lo <= temp <= hi

    # "27°C" → round(temp) == 27 (1°C bucket, matches position_manager)
    m = re.match(r"(-?\d+)°C$", bucket)
    if m:
        val = int(m.group(1))
        return round(temp) == val

    # "≤35" or "≤9°C" — at or below (aligned with position_manager._check_bucket_match)
    m = re.match(r"[≤<=]+(-?\d+)", bucket)
    if m:
        return temp <= int(m.group(1))

    # "≥50" or "≥17°C"
    m = re.match(r"[≥>=]+(-?\d+)", bucket)
    if m:
        return temp >= int(m.group(1))

    return False


def resolve_v2_dry_positions(
    target_date: str | None = None,
    mode: str = "dry",
    positions_table: str = "v2_positions",
    orders_table: str = "v2_orders",
) -> dict:
    """Resolve open dry-run positions against actual outcomes.

    Works with both directional (v2_positions) and MM (mm_positions/mm_orders).

    Returns dict with counts: {resolved, polymarket, wu, skipped, errors}.
    """
    # #10: Allowlist table names to prevent SQL injection
    _ALLOWED = {"v2_positions", "mm_positions", "v2_orders", "mm_orders"}
    if positions_table not in _ALLOWED or orders_table not in _ALLOWED:
        raise ValueError(f"Invalid table: {positions_table}/{orders_table}")
    # TODO(phase3): split to separate tier connections — market_snapshots is market, wu_daily is weather
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row

    date_filter = "AND p.market_date = ?" if target_date else ""
    params = [mode]
    if target_date:
        params.append(target_date)

    # Get open positions for past market dates (don't resolve today — market still active)
    positions = conn.execute(
        f"""
        SELECT p.id, p.order_id, p.city, p.market_date, p.bucket, p.side,
               p.entry_price, p.shares, p.cost_basis, p.status,
               o.condition_id
        FROM {positions_table} p
        JOIN {orders_table} o ON p.order_id = o.id
        WHERE p.mode = ? AND p.status = 'open'
          {date_filter}
        ORDER BY p.market_date
        """,
        params,
    ).fetchall()

    if not positions:
        log.info("No open V2 %s positions to resolve", mode)
        conn.close()
        return {"resolved": 0, "polymarket": 0, "wu": 0, "skipped": 0, "errors": 0}

    # Filter to past dates only (don't resolve today's markets)
    past_positions = []
    for pos in positions:
        city = pos["city"]
        tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
        try:
            city_today = datetime.now(ZoneInfo(tz_name)).date().isoformat()
        except Exception:
            city_today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        if pos["market_date"] < city_today:
            past_positions.append(pos)

    if not past_positions:
        log.info("All open positions are for today or future — nothing to resolve yet")
        conn.close()
        return {"resolved": 0, "polymarket": 0, "wu": 0, "skipped": 0, "errors": 0}

    # Collect unique (city, date) pairs
    city_dates = set()
    for pos in past_positions:
        city_dates.add((pos["city"], pos["market_date"]))

    # ── Source 1: Polymarket market snapshot (winning bucket YES ≥ 95¢) ──
    # TODO(phase3): market_snapshots reads should use get_conn("market")
    from models.signals import _short_label

    pm_winners: dict[tuple, str] = {}  # (city, date) → winning bucket short label
    for city, mdate in city_dates:
        row = conn.execute(
            """
            SELECT bucket_label, yes_price
            FROM market_snapshots
            WHERE city = ? AND market_date = ?
              AND fetch_ts = (SELECT MAX(fetch_ts) FROM market_snapshots
                              WHERE city = ? AND market_date = ?)
            ORDER BY yes_price DESC
            LIMIT 1
            """,
            [city, mdate, city, mdate],
        ).fetchone()
        if row and row["yes_price"] is not None and row["yes_price"] >= 0.97:
            pm_winners[(city, mdate)] = _short_label(row["bucket_label"])

    # ── Source 2: WU daily temps (fallback) ──
    # TODO(phase3): wu_daily reads should use get_conn("weather")
    wu_temps: dict[tuple, float] = {}  # (city, date) → actual temp
    for city, mdate in city_dates:
        if (city, mdate) in pm_winners:
            continue  # already resolved via Polymarket
        station = config.CITIES.get(city, {}).get("primary_station")
        if not station:
            continue
        row = conn.execute(
            "SELECT max_temp FROM wu_daily WHERE station = ? AND date = ?",
            [station, mdate],
        ).fetchone()
        if row and row["max_temp"] is not None:
            wu_temps[(city, mdate)] = row["max_temp"]

    # ── Resolve positions ──
    stats = {"resolved": 0, "polymarket": 0, "wu": 0, "skipped": 0, "errors": 0}
    now = datetime.now(ZoneInfo("America/New_York")).isoformat()

    for pos in past_positions:
        city = pos["city"]
        mdate = pos["market_date"]
        bucket = pos["bucket"]
        side = pos["side"]
        won = None
        resolution_source = None

        # Priority 1: Polymarket snapshot
        pm_winner = pm_winners.get((city, mdate))
        if pm_winner is not None:
            bucket_hit = bucket == pm_winner
            won = bucket_hit if side == "YES" else not bucket_hit
            resolution_source = "polymarket"
            stats["polymarket"] += 1
        else:
            # Priority 2: WU daily
            actual_temp = wu_temps.get((city, mdate))
            if actual_temp is not None:
                bucket_hit = _bucket_contains_temp(bucket, actual_temp)
                won = bucket_hit if side == "YES" else not bucket_hit
                resolution_source = "wu_daily"
                stats["wu"] += 1
            else:
                stats["skipped"] += 1
                continue

        # Compute P&L
        shares = pos["shares"]
        cost_basis = pos["cost_basis"]
        resolution_price = 1.0 if won else 0.0
        pnl = (resolution_price * shares) - cost_basis

        try:
            # exit_type: 'binary_resolution' for MM, NULL ok for directional (no exit_type col)
            exit_type_clause = (
                ", exit_type = 'binary_resolution'" if positions_table == "mm_positions" else ""
            )
            conn.execute(
                f"""UPDATE {positions_table}
                SET status = 'closed', exit_price = ?, exit_ts = ?,
                    pnl = ?, resolution_source = ?{exit_type_clause}, updated_at = ?
                WHERE id = ? AND status = 'open'""",
                [resolution_price, now, round(pnl, 2), resolution_source, now, pos["id"]],
            )
            stats["resolved"] += 1
            log.info(
                "Resolved: %s %s %s %s → %s P&L=$%+.2f (%s)",
                city,
                mdate,
                bucket,
                side,
                "WON" if won else "LOST",
                pnl,
                resolution_source,
            )
        except Exception:
            log.exception("Failed to resolve position %d", pos["id"])
            stats["errors"] += 1

    conn.commit()
    conn.close()

    log.info(
        "V2 dry resolver: %d resolved (%d polymarket, %d wu), %d skipped, %d errors",
        stats["resolved"],
        stats["polymarket"],
        stats["wu"],
        stats["skipped"],
        stats["errors"],
    )
    return stats


def main():
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="V2 dry-run position resolver")
    parser.add_argument("--date", type=str, default=None, help="Resolve specific date only")
    parser.add_argument("--mode", type=str, default="dry", choices=["dry", "live"])
    args = parser.parse_args()

    stats = resolve_v2_dry_positions(target_date=args.date, mode=args.mode)
    print(f"\nResolved: {stats['resolved']} ({stats['polymarket']} polymarket, {stats['wu']} wu)")
    print(f"Skipped: {stats['skipped']} (no resolution data)")
    print(f"Errors: {stats['errors']}")


if __name__ == "__main__":
    main()
