"""
D-0 live observation tracker for Polymarket weather markets.

Monitors real-time station temperatures against market bucket boundaries.
When the observed high has already exceeded a bucket threshold, that
bucket is a confirmed outcome — compare to market price for free edge.

Supports all cities with station observations configured in config.CITIES.

Usage:
    python -m models.live_tracker                # Today, all cities
    python -m models.live_tracker 2026-03-09     # Specific date, all cities
    python -m models.live_tracker --city NYC     # Specific city
"""

import sqlite3
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config
from models.signals import (
    _short_label,
    kelly_fraction,
    load_market_buckets,
    tier_cap,
)


def _utc_offset_hours(tz_name: str) -> int:
    """Get current UTC offset for timezone, accounting for DST."""
    try:
        tz = ZoneInfo(tz_name)
        now = datetime.now(tz)
        offset_seconds = now.utcoffset().total_seconds()
        return int(offset_seconds // 3600)
    except Exception:
        return 0


def get_live_obs(target_date: str, city: str = "NYC", db_path: str = None) -> dict:
    """
    Get current station observations for target_date in the given city.

    Returns dict with:
        max_so_far: highest temp observed today
        latest_temp: most recent temp reading
        latest_time: timestamp of most recent reading
        obs_count: number of temp readings today
    """
    db_path = db_path or config.DB_PATH
    city_cfg = config.CITIES.get(city)
    if not city_cfg:
        return None

    station = city_cfg["primary_station"]
    if not station:
        return None

    utc_off = _utc_offset_hours(city_cfg["tz"])
    offset_str = f"{utc_off:+d} hours"

    is_celsius = city_cfg.get("temperature_unit") == "celsius"
    temp_col = "COALESCE(temp_c, ROUND((temp_f - 32) * 5.0 / 9.0, 2))" if is_celsius else "temp_f"

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        # All sources need timezone adjustment to get the correct local date.
        # IEM obs_time is UTC (e.g., "2026-03-16 00:02" = 6pm Chicago on Mar 15).
        # Without adjustment, early-UTC obs from previous evening inflate max_so_far.
        rows = conn.execute(
            f"""
            SELECT {temp_col}, obs_time, source FROM station_obs_hourly
            WHERE station = ? AND temp_f IS NOT NULL
            AND (
                (source = 'iem' AND date(obs_time, ?) = ?)
                OR (source = 'nws' AND date(obs_time, ?) = ?)
                OR (source = 'open_meteo' AND date(obs_time, ?) = ?)
                OR (source = 'metar' AND date(obs_time, ?) = ?)
            )
            ORDER BY obs_time DESC
        """,
            [
                station,
                offset_str,
                target_date,
                offset_str,
                target_date,
                offset_str,
                target_date,
                offset_str,
                target_date,
            ],
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return None

    temps = [r[0] for r in rows if r[0] is not None]
    if not temps:
        return None
    return {
        "max_so_far": max(temps),
        "latest_temp": rows[0][0],
        "latest_time": rows[0][1],
        "obs_count": len(temps),
    }


def live_signals(
    target_date: str = None,
    city: str = "NYC",
    db_path: str = None,
    bankroll: float = 1000.0,
) -> dict:
    """
    Generate D-0 live signals based on observed temps for a given city.

    For each market bucket:
    - If max_so_far >= bucket threshold: bucket is CONFIRMED
    - Compare confirmed probability (100%) to market price
    - If market hasn't fully priced it in, signal a trade
    """
    target_date = target_date or datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    db_path = db_path or config.DB_PATH

    obs = get_live_obs(target_date, city=city, db_path=db_path)
    if not obs:
        return {"error": f"No observations for {city} on {target_date}"}

    buckets = load_market_buckets(target_date, city=city, db_path=db_path)
    if not buckets:
        return {"error": f"No market data for {city} on {target_date}"}

    max_so_far = obs["max_so_far"]

    signals = []
    for b in buckets:
        mkt_prob = b["yes_price"]
        lo, hi = b["lo"], b["hi"]
        short = _short_label(b["label"])

        # Check if this bucket is confirmed by observations.
        # A bucket like "≥60" is confirmed if max_so_far >= 60.
        # A bucket like "52-53" (meaning [52,54)) is confirmed if
        # max_so_far is in [52, 54).
        # The "or below" bucket: confirmed only if day is over.

        confirmed = False
        confirmed_yes = None

        if hi == float("inf"):
            # Open-ended upper bucket: "≥N". Confirmed YES if max >= lo.
            if max_so_far >= lo:
                confirmed = True
                confirmed_yes = True
        elif lo == float("-inf"):
            # Open-ended lower bucket: "≤N". Can only confirm NO
            # (if max_so_far > hi, this bucket is impossible).
            if max_so_far >= hi:
                confirmed = True
                confirmed_yes = False
        else:
            # Range bucket: "[lo, hi)".
            # Confirmed NO if max_so_far >= hi (actual is above this range).
            if max_so_far >= hi:
                confirmed = True
                confirmed_yes = False
            # Can't confirm YES for range buckets until day is over.

        if not confirmed:
            signals.append(
                {
                    "bucket": short,
                    "mkt_prob": round(mkt_prob, 4),
                    "status": "LIVE",
                    "max_so_far": max_so_far,
                    "edge": None,
                    "side": "WAIT",
                    "size_usd": 0,
                    "condition_id": b["condition_id"],
                    "city": city,
                }
            )
            continue

        # We know the outcome. Compute edge.
        our_prob = 1.0 if confirmed_yes else 0.0
        edge = our_prob - mkt_prob

        if confirmed_yes and mkt_prob < 0.99:
            # Market hasn't fully priced in the confirmed YES.
            kelly = kelly_fraction(0.999, mkt_prob)
            raw_size = abs(kelly) * bankroll
            size = tier_cap("YES", mkt_prob, raw_size, bankroll)  # YES cost = mkt_prob
            signals.append(
                {
                    "bucket": short,
                    "mkt_prob": round(mkt_prob, 4),
                    "status": "CONFIRMED YES",
                    "edge": round(edge, 4),
                    "side": "YES",
                    "size_usd": round(size, 2),
                    "condition_id": b["condition_id"],
                    "city": city,
                    "our_prob": 0.999,
                }
            )
        elif not confirmed_yes and mkt_prob > 0.01:
            # Market hasn't fully priced in the confirmed NO.
            kelly = kelly_fraction(0.001, mkt_prob)
            raw_size = abs(kelly) * bankroll
            size = tier_cap("NO", 1.0 - mkt_prob, raw_size, bankroll)  # NO cost = 1 - yes_price
            signals.append(
                {
                    "bucket": short,
                    "mkt_prob": round(mkt_prob, 4),
                    "status": "CONFIRMED NO",
                    "edge": round(-mkt_prob, 4),
                    "side": "NO",
                    "size_usd": round(size, 2),
                    "condition_id": b["condition_id"],
                    "city": city,
                    "our_prob": 0.001,
                }
            )
        else:
            signals.append(
                {
                    "bucket": short,
                    "mkt_prob": round(mkt_prob, 4),
                    "status": "CONFIRMED " + ("YES" if confirmed_yes else "NO"),
                    "edge": round(edge, 4),
                    "side": "PRICED IN",
                    "size_usd": 0,
                    "condition_id": b["condition_id"],
                    "city": city,
                }
            )

    actionable = [s for s in signals if s["side"] in ("YES", "NO")]

    return {
        "target_date": target_date,
        "city": city,
        "obs": obs,
        "signals": signals,
        "actionable": actionable,
        "n_actionable": len(actionable),
    }


def _print_city_result(result):
    """Print live tracker output for one city."""
    obs = result["obs"]
    city = result.get("city", "NYC")
    city_cfg = config.CITIES.get(city, {})
    unit = "°C" if city_cfg.get("temperature_unit") == "celsius" else "°F"
    print(
        f"Max so far: {obs['max_so_far']:.1f}{unit}  |  "
        f"Latest: {obs['latest_temp']:.1f}{unit} at {obs['latest_time']}  |  "
        f"Obs: {obs['obs_count']}"
    )
    print()

    print(f"{'Bucket':>8}  {'Mkt':>6}  {'Status':>15}  {'Side':>9}  {'Edge':>7}  {'$Size':>7}")
    print("-" * 65)

    for s in result["signals"]:
        edge_str = f"{s['edge']:>+6.1%}" if s["edge"] is not None else "   N/A"
        print(
            f"{s['bucket']:>8}  "
            f"{s['mkt_prob']:>5.1%}  "
            f"{s['status']:>15}  "
            f"{s['side']:>9}  "
            f"{edge_str}  "
            f"${s['size_usd']:>6.0f}"
        )

    print()
    if result["actionable"]:
        print(f"ACTIONABLE: {result['n_actionable']} confirmed outcomes not fully priced in!")
        for s in result["actionable"]:
            print(
                f"  → {s['side']} {s['bucket']} at {s['mkt_prob']:.1%} "
                f"(edge={s['edge']:+.1%}, ${s['size_usd']:.0f})"
            )
    else:
        print("No confirmed outcomes with mispriced markets.")


def main():
    target_date = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    city_filter = None
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--city" and i + 1 < len(args):
            city_filter = args[i + 1]
            i += 2
        elif not args[i].startswith("-"):
            target_date = args[i]
            i += 1
        else:
            i += 1

    # Determine which cities to run
    if city_filter:
        cities = [city_filter]
    else:
        cities = [name for name, cfg in config.CITIES.items() if cfg.get("stations")]

    for city in cities:
        print(f"\n=== D-0 Live Tracker: {city} {target_date} ===\n")
        result = live_signals(target_date, city=city)
        if "error" in result:
            print(f"  {result['error']}")
            continue
        _print_city_result(result)


if __name__ == "__main__":
    main()
