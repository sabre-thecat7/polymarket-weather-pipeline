"""
Daily D-0 trading summary — resolved trades, new orders, P&L by city.

Shows today's (or a given date's) trading activity from order_log:
  - Resolved trades with P&L and win rate
  - New orders placed today with deployed capital
  - Breakdown by YES vs NO side
  - Per-city P&L with YES/NO split

Usage:
    python -m scripts.daily_summary
    python -m scripts.daily_summary --date 2026-03-15
"""

import argparse
import os
import sqlite3
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db_router import get_conn


def _sign(val: float) -> str:
    """Format a dollar value with sign."""
    if val >= 0:
        return f"+${val:,.0f}"
    return f"-${abs(val):,.0f}"


def _pct(num: int, denom: int) -> str:
    """Format a percentage, or 'N/A' if denominator is 0."""
    if denom == 0:
        return "N/A"
    return f"{num / denom * 100:.0f}%"


def get_resolved_trades(conn: sqlite3.Connection, target_date: str) -> list[dict]:
    """Get all resolved trades for the given market_date."""
    rows = conn.execute(
        """
        SELECT city, side, price, size_usd, won, pnl
        FROM order_log
        WHERE market_date = ? AND resolved = 1
        ORDER BY city, side
        """,
        (target_date,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_new_orders(conn: sqlite3.Connection, target_date: str) -> list[dict]:
    """Get all orders placed today (by ts), regardless of market_date."""
    rows = conn.execute(
        """
        SELECT city, side, price, size_usd, market_date
        FROM order_log
        WHERE ts LIKE ? || '%'
        ORDER BY city, side
        """,
        (target_date,),
    ).fetchall()
    return [dict(r) for r in rows]


def _side_stats(trades: list[dict]) -> dict:
    """Compute count, wins, P&L for a list of trades."""
    n = len(trades)
    wins = sum(1 for t in trades if t.get("won") == 1)
    pnl = sum(t.get("pnl", 0) or 0 for t in trades)
    return {"n": n, "wins": wins, "pnl": pnl}


def _side_order_stats(orders: list[dict]) -> dict:
    """Compute count and total deployed for a list of new orders."""
    n = len(orders)
    deployed = sum(t.get("size_usd", 0) or 0 for t in orders)
    return {"n": n, "deployed": deployed}


def print_summary(target_date: str) -> dict:
    """Print the daily summary and return structured data."""
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row

    resolved = get_resolved_trades(conn, target_date)
    new_orders = get_new_orders(conn, target_date)
    conn.close()

    # -- Resolved trades --
    res_yes = [t for t in resolved if t["side"] == "YES"]
    res_no = [t for t in resolved if t["side"] == "NO"]
    all_stats = _side_stats(resolved)
    yes_stats = _side_stats(res_yes)
    no_stats = _side_stats(res_no)

    # -- New orders --
    new_yes = [t for t in new_orders if t["side"] == "YES"]
    new_no = [t for t in new_orders if t["side"] == "NO"]
    all_new = _side_order_stats(new_orders)
    yes_new = _side_order_stats(new_yes)
    no_new = _side_order_stats(new_no)

    # -- By city (resolved) --
    city_data: dict[str, dict[str, dict]] = {}
    for t in resolved:
        city = t["city"]
        side = t["side"]
        if city not in city_data:
            city_data[city] = {}
        if side not in city_data[city]:
            city_data[city][side] = {"n": 0, "wins": 0, "pnl": 0.0}
        city_data[city][side]["n"] += 1
        if t.get("won") == 1:
            city_data[city][side]["wins"] += 1
        city_data[city][side]["pnl"] += t.get("pnl", 0) or 0

    # -- Print --
    print()
    print(f"{'=' * 3} D-0 DAILY SUMMARY — {target_date} {'=' * 3}")
    print()

    # Resolved section
    print(f"RESOLVED: {all_stats['n']} trades, P&L {_sign(all_stats['pnl'])}")
    print(
        f"  YES: {yes_stats['n']} trades, "
        + (f"{_pct(yes_stats['wins'], yes_stats['n'])} win, " if yes_stats["n"] > 0 else "")
        + f"{_sign(yes_stats['pnl'])}"
    )
    print(
        f"  NO:  {no_stats['n']} trades, "
        + (f"{_pct(no_stats['wins'], no_stats['n'])} win, " if no_stats["n"] > 0 else "")
        + f"{_sign(no_stats['pnl'])}"
    )
    print()

    # New orders section
    print(f"NEW ORDERS: {all_new['n']} trades, ${all_new['deployed']:,.0f} deployed")
    print(f"  YES: {yes_new['n']} trades, ${yes_new['deployed']:,.0f}")
    print(f"  NO:  {no_new['n']} trades, ${no_new['deployed']:,.0f}")

    # By city section
    if city_data:
        print()
        print("BY CITY (resolved):")
        header = f"  {'City':<14} {'Side':<5} {'N':>3} {'Win%':>5} {'P&L':>10}"
        print(header)

        # Sort cities by total P&L descending
        city_order = sorted(
            city_data.keys(),
            key=lambda c: sum(s["pnl"] for s in city_data[c].values()),
            reverse=True,
        )

        for city in city_order:
            sides = city_data[city]
            for side in ["YES", "NO"]:
                if side in sides:
                    s = sides[side]
                    win_pct = _pct(s["wins"], s["n"])
                    pnl_str = _sign(s["pnl"])
                    print(f"  {city:<14} {side:<5} {s['n']:>3} {win_pct:>5} {pnl_str:>10}")

    print()

    # Return structured data for programmatic use
    return {
        "date": target_date,
        "resolved": {
            "total": all_stats,
            "yes": yes_stats,
            "no": no_stats,
            "by_city": city_data,
        },
        "new_orders": {
            "total": all_new,
            "yes": yes_new,
            "no": no_new,
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Daily D-0 trading summary")
    parser.add_argument(
        "--date",
        type=str,
        default=date.today().isoformat(),
        help="Target date (YYYY-MM-DD), defaults to today",
    )
    args = parser.parse_args()
    print_summary(args.date)


if __name__ == "__main__":
    main()
