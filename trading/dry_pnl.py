"""
Dry-run P&L tracker.

Resolves dry-run orders against actual temperature outcomes to compute
what the P&L would have been if trades were live.

Usage:
    python -m trading.dry_pnl            # show results
    python -m trading.dry_pnl --resolve  # resolve pending, then show
"""

import logging
import os
import re
import sqlite3
import sys
from datetime import date, datetime

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

log = logging.getLogger(__name__)


def _f_to_c(f):
    return (f - 32) * 5 / 9


def fetch_wu_daily_max(icao: str, obs_date: str, units: str = "e") -> float | None:
    """Fetch daily max temperature from Weather Underground API.

    Args:
        icao: Station ICAO code (e.g. "KLGA")
        obs_date: Date string "YYYY-MM-DD"
        units: "e" for °F, "m" for °C

    Returns:
        Max temperature for the day, or None if unavailable.
    """
    country = config.WU_COUNTRY_CODES.get(icao)
    if not country:
        return None

    location = f"{icao}:9:{country}"
    date_str = obs_date.replace("-", "")  # YYYYMMDD
    url = f"{config.WU_API_BASE}/{location}/observations/historical.json"
    params = {
        "apiKey": config.WU_API_KEY,
        "units": units,
        "startDate": date_str,
        "endDate": date_str,
    }

    try:
        with httpx.Client(timeout=15) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()

        obs_list = data.get("observations", [])
        if not obs_list:
            return None

        temps = [o["temp"] for o in obs_list if o.get("temp") is not None]
        if not temps:
            return None

        return max(temps)
    except Exception as e:
        log.warning("WU API fetch failed for %s %s: %s", icao, obs_date, e)
        return None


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
        ("resolution_source", "TEXT"),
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

    # Build station lookup from config
    city_stations = {}
    city_celsius = {}
    for name, cfg in config.CITIES.items():
        city_stations[name] = cfg.get("primary_station")
        city_celsius[name] = cfg.get("temperature_unit") == "celsius"

    # --- Primary source: WU data (matches Polymarket resolution) ---
    # Collect unique (city, date) pairs that need resolution
    # IMPORTANT: Only resolve if the market_date has fully ended in the city's
    # local timezone. Using system date would prematurely resolve orders for
    # cities ahead of UTC (e.g., Tel Aviv UTC+2, Tokyo UTC+9).
    city_dates_needed = set()
    for order in orders:
        o = dict(order)
        city = o.get("city") or "NYC"
        tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
        try:
            from zoneinfo import ZoneInfo

            city_now = datetime.now(ZoneInfo(tz_name))
            city_today = city_now.date().isoformat()
        except Exception:
            city_today = date.today().isoformat()
        if o["market_date"] < city_today:
            city_dates_needed.add((city, o["market_date"]))

    # First, check wu_daily table (populated by wu_collector with correct units)
    wu_actuals = {}  # (city, date) → {"temp": float, "source": str}
    for city, obs_date in city_dates_needed:
        station = city_stations.get(city)
        if not station:
            continue
        row = conn.execute(
            "SELECT max_temp, units FROM wu_daily WHERE station = ? AND date = ?",
            [station, obs_date],
        ).fetchone()
        if row and row["max_temp"] is not None:
            wu_actuals[(city, obs_date)] = {"temp": row["max_temp"], "source": "wu_daily"}

    # For any city-dates not in wu_daily, try live WU API
    for city, obs_date in city_dates_needed:
        if (city, obs_date) in wu_actuals:
            continue
        station = city_stations.get(city)
        if not station:
            continue
        is_c = city_celsius.get(city, False)
        units = "m" if is_c else "e"
        wu_temp = fetch_wu_daily_max(station, obs_date, units=units)
        if wu_temp is not None:
            # Sanity check: WU API sometimes ignores units=m for international
            # stations and returns °F. Detect and convert.
            if is_c and wu_temp > 60:
                log.warning(
                    "WU API returned %.1f for %s %s with units=m — looks like °F, converting to °C",
                    wu_temp,
                    city,
                    obs_date,
                )
                wu_temp = _f_to_c(wu_temp)
            wu_actuals[(city, obs_date)] = {"temp": wu_temp, "source": "wu_api"}

    # --- Fallback source: station_daily + hourly obs ---
    station_actuals = {}
    for row in conn.execute(
        "SELECT station, date, max_temp_f, max_temp_c FROM station_daily "
        "WHERE max_temp_f IS NOT NULL"
    ).fetchall():
        station_actuals[(row["station"], row["date"])] = {
            "f": row["max_temp_f"],
            "c": row["max_temp_c"],
        }

    # Hourly obs fallback for missing station_daily
    needed = set()
    for city, obs_date in city_dates_needed:
        station = city_stations.get(city)
        if station and (city, obs_date) not in wu_actuals:
            key = (station, obs_date)
            if key not in station_actuals:
                needed.add(key)

    for station, obs_date in needed:
        row = conn.execute(
            "SELECT MAX(temp_f) as mx_f, MAX(temp_c) as mx_c "
            "FROM station_obs_hourly "
            "WHERE station = ? AND DATE(obs_time) = ? AND temp_f IS NOT NULL",
            [station, obs_date],
        ).fetchone()
        if row and row["mx_f"] is not None:
            station_actuals[(station, obs_date)] = {"f": row["mx_f"], "c": row["mx_c"]}

    resolved_count = 0
    wu_count = 0
    fallback_count = 0

    for order in orders:
        o = dict(order)
        city = o.get("city") or "NYC"
        station = city_stations.get(city)
        if not station:
            continue

        is_c = city_celsius.get(city, False)
        actual_temp = None
        resolution_source = None

        # Try WU data first (matches Polymarket resolution)
        wu_data = wu_actuals.get((city, o["market_date"]))
        if wu_data is not None:
            actual_temp = wu_data["temp"]
            resolution_source = wu_data["source"]  # "wu_daily" or "wu_api"
            wu_count += 1
        else:
            # Fallback: station_daily / hourly obs
            sdata = station_actuals.get((station, o["market_date"]))
            if sdata is not None:
                if is_c:
                    # International city: MUST use °C column.
                    # Never fall through to °F — that's a unit bug.
                    if sdata["c"] is not None:
                        actual_temp = sdata["c"]
                    else:
                        # °C not available — convert from °F as last resort
                        if sdata["f"] is not None:
                            actual_temp = _f_to_c(sdata["f"])
                            log.warning(
                                "Station fallback for %s %s: max_temp_c is NULL, "
                                "converted %.1f°F → %.1f°C",
                                city,
                                o["market_date"],
                                sdata["f"],
                                actual_temp,
                            )
                        else:
                            continue  # No usable data
                else:
                    actual_temp = sdata["f"]
                resolution_source = "station_daily"
                fallback_count += 1

        if actual_temp is None:
            continue  # not yet resolved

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
            SET resolved = 1, won = ?, pnl = ?, actual_temp = ?,
                actual_bucket = ?, resolution_source = ?
            WHERE id = ?
        """,
            [
                1 if won else 0,
                round(pnl, 2),
                actual_temp,
                actual_bucket,
                resolution_source,
                o["id"],
            ],
        )
        resolved_count += 1

    conn.commit()
    conn.close()
    print(
        f"Resolved {resolved_count} dry-run orders "
        f"(WU API: {wu_count}, station fallback: {fallback_count})."
    )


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


def compare_resolution_sources():
    """Compare WU API vs station_daily for all resolved orders.

    Shows which orders would change outcome if resolved against WU API
    instead of station_daily. Answers: "do we need to re-simulate?"
    """
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row

    # Ensure resolution_source column exists
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
    if "resolution_source" not in cols:
        conn.execute("ALTER TABLE order_log ADD COLUMN resolution_source TEXT")
        conn.commit()

    rows = conn.execute("""
        SELECT id, market_date, bucket, side, price, size_usd, city,
               actual_temp, won, pnl, resolution_source
        FROM order_log
        WHERE status = 'dry_run' AND resolved = 1
        ORDER BY market_date, city
    """).fetchall()

    if not rows:
        print("No resolved orders to compare.")
        conn.close()
        return

    city_stations = {}
    city_celsius = {}
    for name, cfg in config.CITIES.items():
        city_stations[name] = cfg.get("primary_station")
        city_celsius[name] = cfg.get("temperature_unit") == "celsius"

    # Get unique city-dates and fetch WU data
    city_dates = set()
    for r in rows:
        city = r["city"] or "NYC"
        city_dates.add((city, r["market_date"]))

    print(f"Fetching WU API data for {len(city_dates)} city-dates...")
    wu_temps = {}
    station_temps = {}

    for city, obs_date in sorted(city_dates):
        station = city_stations.get(city)
        if not station:
            continue
        is_c = city_celsius.get(city, False)
        units = "m" if is_c else "e"

        wu_temp = fetch_wu_daily_max(station, obs_date, units=units)
        if wu_temp is not None:
            # Sanity check: WU API sometimes ignores units=m for intl stations
            if is_c and wu_temp > 60:
                wu_temp = _f_to_c(wu_temp)
            wu_temps[(city, obs_date)] = wu_temp

        # Get station_daily for comparison
        srow = conn.execute(
            "SELECT max_temp_f, max_temp_c FROM station_daily WHERE station = ? AND date = ?",
            [station, obs_date],
        ).fetchone()
        if srow:
            if is_c:
                if srow["max_temp_c"] is not None:
                    station_temps[(city, obs_date)] = srow["max_temp_c"]
                elif srow["max_temp_f"] is not None:
                    # Convert °F → °C rather than storing wrong unit
                    station_temps[(city, obs_date)] = _f_to_c(srow["max_temp_f"])
            elif srow["max_temp_f"] is not None:
                station_temps[(city, obs_date)] = srow["max_temp_f"]

    # Compare
    print("\n" + "=" * 75)
    print("RESOLUTION SOURCE COMPARISON: WU API vs Station Daily")
    print("=" * 75)

    changed_outcomes = []
    temp_diffs = []
    n_compared = 0

    for city, obs_date in sorted(city_dates):
        wu = wu_temps.get((city, obs_date))
        st = station_temps.get((city, obs_date))
        if wu is None or st is None:
            continue

        diff = wu - st
        is_c = city_celsius.get(city, False)
        unit = "°C" if is_c else "°F"
        temp_diffs.append((city, obs_date, wu, st, diff, unit))
        n_compared += 1

        if abs(diff) >= 0.5:
            # Check if any orders would flip
            date_orders = [
                r for r in rows if (r["city"] or "NYC") == city and r["market_date"] == obs_date
            ]
            for o in date_orders:
                old_hit = _bucket_contains_temp(o["bucket"], st)
                new_hit = _bucket_contains_temp(o["bucket"], wu)
                if old_hit != new_hit:
                    old_won = old_hit if o["side"] == "YES" else not old_hit
                    new_won = new_hit if o["side"] == "YES" else not new_hit
                    if old_won != new_won:
                        price = o["price"]
                        size = o["size_usd"]
                        shares = size / price if price > 0 else 0
                        old_pnl = (shares - size) if old_won else -size
                        new_pnl = (shares - size) if new_won else -size
                        changed_outcomes.append(
                            {
                                "id": o["id"],
                                "city": city,
                                "date": obs_date,
                                "bucket": o["bucket"],
                                "side": o["side"],
                                "station_temp": st,
                                "wu_temp": wu,
                                "diff": diff,
                                "unit": unit,
                                "old_won": old_won,
                                "new_won": new_won,
                                "old_pnl": round(old_pnl, 2),
                                "new_pnl": round(new_pnl, 2),
                                "pnl_change": round(new_pnl - old_pnl, 2),
                            }
                        )

    # Print temperature differences
    print(f"\n--- Temperature Differences ({n_compared} city-dates) ---")
    print(f"{'City':<12} {'Date':<12} {'WU':>7} {'Station':>7} {'Diff':>7} {'Unit'}")
    print("-" * 52)
    for city, obs_date, wu, st, diff, unit in sorted(temp_diffs, key=lambda x: -abs(x[4])):
        flag = " ***" if abs(diff) >= 2 else " *" if abs(diff) >= 1 else ""
        print(f"{city:<12} {obs_date:<12} {wu:>7.1f} {st:>7.1f} {diff:>+7.1f} {unit}{flag}")

    # Print outcome changes
    if changed_outcomes:
        print(f"\n--- OUTCOME CHANGES ({len(changed_outcomes)} orders affected) ---")
        print(
            f"{'ID':>5} {'City':<10} {'Date':<12} {'Bucket':<8} {'Side':<4} "
            f"{'Old':>4} {'New':>4} {'ΔPNL':>10}"
        )
        print("-" * 62)
        total_pnl_change = 0
        for c in changed_outcomes:
            old_s = "W" if c["old_won"] else "L"
            new_s = "W" if c["new_won"] else "L"
            print(
                f"{c['id']:>5} {c['city']:<10} {c['date']:<12} {c['bucket']:<8} "
                f"{c['side']:<4} {old_s:>4} {new_s:>4} ${c['pnl_change']:>+9.2f}"
            )
            total_pnl_change += c["pnl_change"]
        print(f"\nTotal P&L impact: ${total_pnl_change:+.2f}")
    else:
        print("\nNo outcome changes — all orders resolve the same with both sources.")

    # Summary stats
    diffs_abs = [abs(d[4]) for d in temp_diffs]
    if diffs_abs:
        print("\n--- Summary ---")
        print(f"City-dates compared: {n_compared}")
        print(f"Mean |diff|: {sum(diffs_abs) / len(diffs_abs):.2f}")
        print(f"Max |diff|: {max(diffs_abs):.1f}")
        print(f"Within ±1: {sum(1 for d in diffs_abs if d <= 1)}/{n_compared}")
        print(f"Off by >2: {sum(1 for d in diffs_abs if d > 2)}/{n_compared}")
        print(f"Orders with flipped outcome: {len(changed_outcomes)}")

    conn.close()


if __name__ == "__main__":
    if "--compare" in sys.argv:
        compare_resolution_sources()
    elif "--resolve" in sys.argv:
        resolve_dry_orders()
        print()
        print_dry_pnl()
    else:
        print_dry_pnl()
