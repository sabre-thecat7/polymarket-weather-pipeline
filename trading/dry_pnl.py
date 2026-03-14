"""
Dry-run P&L tracker.

Resolves dry-run orders against actual temperature outcomes to compute
what the P&L would have been if trades were live.

Usage:
    python -m trading.dry_pnl            # show results
    python -m trading.dry_pnl --resolve  # resolve pending, then show
"""

import os
import re
import sqlite3
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config


def _f_to_c(f):
    return (f - 32) * 5 / 9


def _bucket_contains_temp(bucket, temp):
    """
    Check if a temperature falls within a bucket label.

    temp should be in the same unit as the bucket label:
      - °F for US cities (bucket has °F)
      - °C for international cities (bucket has °C)
    """
    # "42-43" or "42-43°F" → 42 <= temp < 44
    m = re.match(r"(-?\d+)-(-?\d+)", bucket)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return lo <= temp < hi + 1

    # Single degree °C: "27°C" → 26.5 <= temp < 27.5
    m = re.match(r"(-?\d+)°C$", bucket)
    if m:
        val = int(m.group(1))
        return val - 0.5 <= temp < val + 0.5

    # "≤35" or "≤9°C" → temp < value + 1  (consistent with range bucket convention)
    # Range "42-43" uses [42, 44), so "≤35" should be (-inf, 36) not (-inf, 35]
    m = re.match(r"[≤<=]+(-?\d+)", bucket)
    if m:
        return temp < int(m.group(1)) + 1

    # "≥50" or "≥17°C" → temp >= value
    m = re.match(r"[≥>=]+(-?\d+)", bucket)
    if m:
        return temp >= int(m.group(1))

    return False


def resolve_dry_orders():
    """Match dry-run orders against actual outcomes, compute P&L."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row

    # Ensure result columns exist
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
    for col, typedef in [
        ("resolved", "INTEGER DEFAULT 0"),
        ("won", "INTEGER"),
        ("pnl", "REAL"),
        ("actual_temp", "REAL"),
        ("actual_bucket", "TEXT"),
        ("city", "TEXT DEFAULT 'NYC'"),
        ("edge", "REAL"),
        ("lead_hours", "INTEGER"),
    ]:
        if col not in cols:
            conn.execute(f"ALTER TABLE order_log ADD COLUMN {col} {typedef}")
    conn.commit()

    # Get unresolved dry-run orders
    orders = conn.execute("""
        SELECT id, market_date, bucket, side, price, size_usd, city
        FROM order_log
        WHERE status = 'dry_run' AND (resolved IS NULL OR resolved = 0)
        ORDER BY market_date
    """).fetchall()

    if not orders:
        print("No unresolved dry-run orders.")
        conn.close()
        return

    # Get actuals from station_daily, with hourly obs fallback
    # Build station lookup from config
    city_stations = {}
    city_celsius = {}
    for name, cfg in config.CITIES.items():
        city_stations[name] = cfg.get("primary_station")
        city_celsius[name] = cfg.get("temperature_unit") == "celsius"

    # Get all station daily data — use native °C for international, °F for US
    actuals = {}
    for row in conn.execute(
        "SELECT station, date, max_temp_f, max_temp_c FROM station_daily "
        "WHERE max_temp_f IS NOT NULL"
    ).fetchall():
        actuals[(row["station"], row["date"])] = {
            "f": row["max_temp_f"],
            "c": row["max_temp_c"],
        }

    # Fallback: for past dates with NULL station_daily, compute max from hourly obs.
    # This handles cases where daily aggregation failed but hourly data exists.
    today = date.today().isoformat()
    needed = set()
    for order in orders:
        o = dict(order)
        city = o.get("city") or "NYC"
        station = city_stations.get(city)
        if station and o["market_date"] < today:
            key = (station, o["market_date"])
            if key not in actuals:
                needed.add(key)

    for station, obs_date in needed:
        row = conn.execute(
            "SELECT MAX(temp_f) as mx_f, MAX(temp_c) as mx_c "
            "FROM station_obs_hourly "
            "WHERE station = ? AND DATE(obs_time) = ? AND temp_f IS NOT NULL",
            [station, obs_date],
        ).fetchone()
        if row and row["mx_f"] is not None:
            actuals[(station, obs_date)] = {"f": row["mx_f"], "c": row["mx_c"]}

    resolved_count = 0
    for order in orders:
        o = dict(order)
        city = o.get("city") or "NYC"
        station = city_stations.get(city)
        if not station:
            continue

        actual_data = actuals.get((station, o["market_date"]))
        if actual_data is None:
            continue  # not yet resolved

        # Use native unit: °C for international cities, °F for US
        is_c = city_celsius.get(city, False)
        if is_c and actual_data["c"] is not None:
            actual_temp = actual_data["c"]
        else:
            actual_temp = actual_data["f"]

        if actual_temp is None:
            continue

        # Determine if the bet won
        bucket_hit = _bucket_contains_temp(o["bucket"], actual_temp)

        if o["side"] == "YES":
            won = bucket_hit
        else:  # NO
            won = not bucket_hit

        # Compute P&L
        # price = token cost (YES price for YES side, NO price for NO side)
        # shares = size_usd / price, payout = shares * $1 if won
        price = o["price"]
        size = o["size_usd"]
        if price > 0:
            shares = size / price
            payout = shares * 1.0 if won else 0
            pnl = payout - size
        else:
            pnl = -size

        # Find actual bucket label
        actual_bucket = _temp_to_bucket_label(actual_temp, o["market_date"], city, conn)

        conn.execute(
            """
            UPDATE order_log
            SET resolved = 1, won = ?, pnl = ?, actual_temp = ?, actual_bucket = ?
            WHERE id = ?
        """,
            [1 if won else 0, round(pnl, 2), actual_temp, actual_bucket, o["id"]],
        )
        resolved_count += 1

    conn.commit()
    conn.close()
    print(f"Resolved {resolved_count} dry-run orders.")


def _temp_to_bucket_label(temp, market_date, city, conn):
    """Find the winning bucket label from market snapshots."""
    row = conn.execute(
        """
        SELECT bucket_label FROM market_snapshots
        WHERE city = ? AND market_date = ? AND yes_price = 1.0
        LIMIT 1
    """,
        [city, market_date],
    ).fetchone()
    if row:
        return row["bucket_label"]

    # Fallback: construct from temp
    lo = int(temp) if int(temp) % 2 == 0 else int(temp) - 1
    return f"{lo}-{lo + 1}"


def print_dry_pnl():
    """Print dry-run P&L summary."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row

    # Check columns exist
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
    if "resolved" not in cols or "pnl" not in cols:
        print("No resolved dry-run orders yet. Run with --resolve first.")
        conn.close()
        return

    # All dry-run orders
    total = conn.execute("SELECT COUNT(*) FROM order_log WHERE status = 'dry_run'").fetchone()[0]
    resolved = conn.execute(
        "SELECT COUNT(*) FROM order_log WHERE status = 'dry_run' AND resolved = 1"
    ).fetchone()[0]
    pending = total - resolved

    print("=" * 60)
    print("DRY-RUN P&L TRACKER")
    print("=" * 60)
    print(f"Total dry orders: {total}  |  Resolved: {resolved}  |  Pending: {pending}")
    print()

    if resolved == 0:
        print("No resolved orders yet.")
        conn.close()
        return

    # Overall stats
    rows = conn.execute("""
        SELECT * FROM order_log
        WHERE status = 'dry_run' AND resolved = 1
        ORDER BY market_date, city
    """).fetchall()

    wins = sum(1 for r in rows if r["won"])
    total_pnl = sum(r["pnl"] for r in rows)
    total_wagered = sum(r["size_usd"] for r in rows)
    roi = (total_pnl / total_wagered * 100) if total_wagered > 0 else 0

    print(f"Win Rate:  {wins}/{resolved} ({wins / resolved:.0%})")
    print(f"Wagered:   ${total_wagered:.2f}")
    print(f"P&L:       ${total_pnl:+.2f}")
    print(f"ROI:       {roi:+.1f}%")

    # By city
    print("\n--- By City ---")
    print(f"{'City':<10} {'W':>3} {'L':>3} {'Win%':>6} {'P&L':>10} {'ROI':>7}")
    print("-" * 43)

    cities = sorted(set(r["city"] or "NYC" for r in rows))
    for city in cities:
        cr = [r for r in rows if (r["city"] or "NYC") == city]
        cw = sum(1 for r in cr if r["won"])
        cl = len(cr) - cw
        cpnl = sum(r["pnl"] for r in cr)
        cwag = sum(r["size_usd"] for r in cr)
        croi = cpnl / cwag * 100 if cwag > 0 else 0
        print(f"{city:<10} {cw:>3} {cl:>3} {cw / len(cr):>6.0%} ${cpnl:>+9.2f} {croi:>+6.1f}%")

    # By side
    print("\n--- By Side ---")
    for side in ["YES", "NO"]:
        sr = [r for r in rows if r["side"] == side]
        if not sr:
            continue
        sw = sum(1 for r in sr if r["won"])
        spnl = sum(r["pnl"] for r in sr)
        swag = sum(r["size_usd"] for r in sr)
        sroi = spnl / swag * 100 if swag > 0 else 0
        print(
            f"  {side}: {len(sr)} trades, win={sw / len(sr):.0%}, "
            f"P&L=${spnl:+.2f}, ROI={sroi:+.1f}%"
        )

    # By date
    print("\n--- By Date ---")
    print(f"{'Date':<12} {'Trades':>6} {'W':>3} {'L':>3} {'P&L':>10}")
    print("-" * 38)

    dates = sorted(set(r["market_date"] for r in rows))
    cum_pnl = 0
    for mkt_date in dates:
        dr = [r for r in rows if r["market_date"] == mkt_date]
        dw = sum(1 for r in dr if r["won"])
        dl = len(dr) - dw
        dpnl = sum(r["pnl"] for r in dr)
        cum_pnl += dpnl
        print(f"{mkt_date:<12} {len(dr):>6} {dw:>3} {dl:>3} ${dpnl:>+9.2f}  (cum: ${cum_pnl:+.2f})")

    # Recent trades detail
    print("\n--- Recent Orders (last 20) ---")
    print(
        f"{'Date':<12} {'City':<8} {'Side':<4} {'Bucket':<8} "
        f"{'Price':>6} {'Size':>6} {'Won':>4} {'P&L':>8}"
    )
    print("-" * 62)

    recent = rows[-20:] if len(rows) > 20 else rows
    for r in recent:
        won_str = "W" if r["won"] else "L"
        city = r["city"] or "NYC"
        print(
            f"{r['market_date']:<12} {city:<8} {r['side']:<4} {r['bucket']:<8} "
            f"${r['price']:>5.2f} ${r['size_usd']:>5.2f} {won_str:>4} "
            f"${r['pnl']:>+7.2f}"
        )

    conn.close()


if __name__ == "__main__":
    if "--resolve" in sys.argv:
        resolve_dry_orders()
        print()
    print_dry_pnl()
