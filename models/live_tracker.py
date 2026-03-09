"""
D-0 live observation tracker for Polymarket weather markets.

Monitors real-time KLGA temperatures against market bucket boundaries.
When the observed high has already exceeded a bucket threshold, that
bucket is a confirmed outcome — compare to market price for free edge.

Usage:
    python -m models.live_tracker                # Today
    python -m models.live_tracker 2026-03-09     # Specific date
"""

import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config
from models.signals import (
    load_market_buckets, parse_bucket_boundaries, kelly_fraction,
    tier_cap, _short_label,
)


def get_live_obs(target_date: str, db_path: str = None) -> dict:
    """
    Get current KLGA observations for target_date.

    Returns dict with:
        max_so_far: highest temp observed today
        latest_temp: most recent temp reading
        latest_time: timestamp of most recent reading
        obs_count: number of temp readings today
    """
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    try:
        # IEM obs are local ET, NWS are UTC.
        # Query both with appropriate date logic.
        rows = conn.execute("""
            SELECT temp_f, obs_time, source FROM station_obs_hourly
            WHERE station = 'KLGA' AND temp_f IS NOT NULL
            AND (
                (source = 'iem' AND date(obs_time) = ?)
                OR (source = 'nws' AND date(obs_time, '-5 hours') = ?)
            )
            ORDER BY obs_time DESC
        """, [target_date, target_date]).fetchall()
    finally:
        conn.close()

    if not rows:
        return None

    temps = [r[0] for r in rows]
    return {
        "max_so_far": max(temps),
        "latest_temp": rows[0][0],
        "latest_time": rows[0][1],
        "obs_count": len(temps),
    }


def live_signals(
    target_date: str = None,
    db_path: str = None,
    bankroll: float = 1000.0,
) -> dict:
    """
    Generate D-0 live signals based on observed temps.

    For each market bucket:
    - If max_so_far >= bucket threshold: bucket is CONFIRMED
    - Compare confirmed probability (100%) to market price
    - If market hasn't fully priced it in, signal a trade

    Also provides probability update using current obs as constraint.
    """
    target_date = target_date or datetime.now().strftime("%Y-%m-%d")
    db_path = db_path or config.DB_PATH

    obs = get_live_obs(target_date, db_path)
    if not obs:
        return {"error": f"No observations for {target_date}"}

    buckets = load_market_buckets(target_date, db_path=db_path)
    if not buckets:
        return {"error": f"No market data for {target_date}"}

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
            signals.append({
                "bucket": short,
                "mkt_prob": round(mkt_prob, 4),
                "status": "LIVE",
                "max_so_far": max_so_far,
                "edge": None,
                "side": "WAIT",
                "size_usd": 0,
                "condition_id": b["condition_id"],
            })
            continue

        # We know the outcome. Compute edge.
        our_prob = 1.0 if confirmed_yes else 0.0
        edge = our_prob - mkt_prob

        if confirmed_yes and mkt_prob < 0.99:
            # Market hasn't fully priced in the confirmed YES.
            kelly = kelly_fraction(0.999, mkt_prob)
            raw_size = abs(kelly) * bankroll
            size = tier_cap("YES", mkt_prob, raw_size, bankroll)
            signals.append({
                "bucket": short,
                "mkt_prob": round(mkt_prob, 4),
                "status": "CONFIRMED YES",
                "edge": round(edge, 4),
                "side": "YES",
                "size_usd": round(size, 2),
                "condition_id": b["condition_id"],
            })
        elif not confirmed_yes and mkt_prob > 0.01:
            # Market hasn't fully priced in the confirmed NO.
            kelly = kelly_fraction(0.001, mkt_prob)
            raw_size = abs(kelly) * bankroll
            size = tier_cap("NO", mkt_prob, raw_size, bankroll)
            signals.append({
                "bucket": short,
                "mkt_prob": round(mkt_prob, 4),
                "status": "CONFIRMED NO",
                "edge": round(-mkt_prob, 4),
                "side": "NO",
                "size_usd": round(size, 2),
                "condition_id": b["condition_id"],
            })
        else:
            signals.append({
                "bucket": short,
                "mkt_prob": round(mkt_prob, 4),
                "status": "CONFIRMED " + ("YES" if confirmed_yes else "NO"),
                "edge": round(edge, 4),
                "side": "PRICED IN",
                "size_usd": 0,
                "condition_id": b["condition_id"],
            })

    actionable = [s for s in signals if s["side"] in ("YES", "NO")]

    return {
        "target_date": target_date,
        "obs": obs,
        "signals": signals,
        "actionable": actionable,
        "n_actionable": len(actionable),
    }


def main():
    target_date = datetime.now().strftime("%Y-%m-%d")
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        target_date = sys.argv[1]

    print(f"=== D-0 Live Tracker: NYC {target_date} ===\n")

    result = live_signals(target_date)

    if "error" in result:
        print(f"Error: {result['error']}")
        return

    obs = result["obs"]
    print(f"Max so far: {obs['max_so_far']:.1f}°F  |  "
          f"Latest: {obs['latest_temp']:.1f}°F at {obs['latest_time']}  |  "
          f"Obs: {obs['obs_count']}")
    print()

    print(f"{'Bucket':>8}  {'Mkt':>6}  {'Status':>15}  {'Side':>9}  "
          f"{'Edge':>7}  {'$Size':>7}")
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
        print(f"ACTIONABLE: {result['n_actionable']} confirmed outcomes "
              f"not fully priced in!")
        for s in result["actionable"]:
            print(f"  → {s['side']} {s['bucket']} at {s['mkt_prob']:.1%} "
                  f"(edge={s['edge']:+.1%}, ${s['size_usd']:.0f})")
    else:
        print("No confirmed outcomes with mispriced markets.")


if __name__ == "__main__":
    main()
