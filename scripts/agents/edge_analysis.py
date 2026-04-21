"""
Edge Analysis Agent — Backtest performance and P&L calibration.

Compares model edge vs market crowd vs climatology, analyzes P&L
concentration, edge calibration, and US vs international performance.

Schedule: Weekly, or after model parameter changes.
Exit codes: 0 = edge confirmed, 1 = edge degraded, 2 = no edge.

Usage:
    python -m scripts.agents.edge_analysis
    python -m scripts.agents.edge_analysis --json
"""

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import config
from db_router import get_conn


def backtest_by_city(conn):
    rows = conn.execute("""
        SELECT city, COUNT(*) as n, AVG(abs_error) as mae, AVG(hit) as hit_rate,
               AVG(top_prob) as avg_top_prob
        FROM backtest_results GROUP BY city ORDER BY mae
    """).fetchall()
    return {
        r["city"]: {
            "n": r["n"],
            "mae": round(r["mae"], 2),
            "hit_pct": round(r["hit_rate"] * 100, 1),
            "avg_top_prob": round(r["avg_top_prob"] * 100, 1),
            "unit": "°C"
            if config.CITIES.get(r["city"], {}).get("temperature_unit") == "celsius"
            else "°F",
        }
        for r in rows
    }


def backtest_by_lead(conn):
    rows = conn.execute("""
        SELECT lead_hours, COUNT(*) as n, AVG(abs_error) as mae, AVG(hit) as hit_rate,
               AVG(top_prob) as avg_prob
        FROM backtest_results GROUP BY lead_hours ORDER BY lead_hours
    """).fetchall()
    return {
        f"D-{r['lead_hours'] // 24}": {
            "n": r["n"],
            "mae": round(r["mae"], 2),
            "hit_pct": round(r["hit_rate"] * 100, 1),
            "avg_prob": round(r["avg_prob"] * 100, 1),
        }
        for r in rows
    }


def us_vs_international(conn):
    results = {}
    for label, unit in [("US", "fahrenheit"), ("International", "celsius")]:
        cities = [c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") == unit]
        ph = ",".join("?" * len(cities))
        row = conn.execute(
            f"SELECT COUNT(*) as n, AVG(abs_error) as mae, AVG(hit) as hit_rate, AVG(top_prob) as avg_prob "
            f"FROM backtest_results WHERE city IN ({ph})",
            cities,
        ).fetchone()
        if row["n"] > 0:
            results[label] = {
                "n": row["n"],
                "mae": round(row["mae"], 2),
                "hit_pct": round(row["hit_rate"] * 100, 1),
                "avg_prob": round(row["avg_prob"] * 100, 1),
            }
    return results


def pnl_vs_backtest(conn):
    dr = conn.execute("""
        SELECT city, COUNT(*) as n, SUM(won) as wins, SUM(pnl) as pnl, SUM(size_usd) as wagered
        FROM order_log WHERE status = 'dry_run' AND resolved = 1 GROUP BY city
    """).fetchall()
    bt = {
        r["city"]: {"mae": round(r["mae"], 2), "hit_pct": round(r["hit_rate"] * 100, 1)}
        for r in conn.execute(
            "SELECT city, AVG(abs_error) as mae, AVG(hit) as hit_rate FROM backtest_results GROUP BY city"
        ).fetchall()
    }
    results = {}
    for r in dr:
        city = r["city"] or "NYC"
        w = r["wins"] or 0
        roi = r["pnl"] / r["wagered"] * 100 if r["wagered"] else 0
        b = bt.get(city, {})
        results[city] = {
            "trades": r["n"],
            "wins": w,
            "win_pct": round(w / r["n"] * 100, 1),
            "pnl": round(r["pnl"], 2),
            "roi": round(roi, 1),
            "bt_mae": b.get("mae"),
            "bt_hit_pct": b.get("hit_pct"),
        }
    return results


def edge_calibration(conn):
    bins = [
        ("Tiny (<5%)", 0, 0.05),
        ("Low (5-10%)", 0.05, 0.10),
        ("Medium (10-20%)", 0.10, 0.20),
        ("High (20-40%)", 0.20, 0.40),
        ("Extreme (40%+)", 0.40, 1.0),
    ]
    results = {}
    for label, lo, hi in bins:
        r = conn.execute(
            "SELECT COUNT(*) as n, SUM(won) as wins, SUM(pnl) as pnl, AVG(edge) as avg_edge "
            "FROM order_log WHERE status = 'dry_run' AND resolved = 1 AND edge IS NOT NULL "
            "AND ABS(edge) >= ? AND ABS(edge) < ?",
            [lo, hi],
        ).fetchone()
        if r["n"] > 0:
            w = r["wins"] or 0
            results[label] = {
                "trades": r["n"],
                "win_pct": round(w / r["n"] * 100, 1),
                "pnl": round(r["pnl"], 2),
                "avg_edge": round(r["avg_edge"] * 100, 1),
            }
    return results


def pnl_concentration(conn):
    rows = conn.execute(
        "SELECT city, market_date, bucket, side, price, pnl FROM order_log "
        "WHERE status = 'dry_run' AND resolved = 1 ORDER BY pnl DESC"
    ).fetchall()
    if not rows:
        return {"status": "NO_DATA"}
    total_pnl = sum(r["pnl"] for r in rows)
    top5 = rows[:5]
    top5_pnl = sum(r["pnl"] for r in top5)
    return {
        "total_pnl": round(total_pnl, 2),
        "top5_pnl": round(top5_pnl, 2),
        "top5_pct": round(top5_pnl / total_pnl * 100, 1) if total_pnl else 0,
        "top5": [
            {
                "city": r["city"],
                "date": r["market_date"],
                "bucket": r["bucket"],
                "side": r["side"],
                "price": r["price"],
                "pnl": round(r["pnl"], 2),
            }
            for r in top5
        ],
        "bottom5_pnl": round(sum(r["pnl"] for r in rows[-5:]), 2),
    }


def side_analysis(conn):
    results = {}
    for side in ["YES", "NO"]:
        r = conn.execute(
            "SELECT COUNT(*) as n, SUM(won) as w, SUM(pnl) as pnl, SUM(size_usd) as wag, AVG(price) as avg_price "
            "FROM order_log WHERE status = 'dry_run' AND resolved = 1 AND side = ?",
            [side],
        ).fetchone()
        if r["n"] > 0:
            results[side] = {
                "trades": r["n"],
                "wins": r["w"] or 0,
                "win_pct": round((r["w"] or 0) / r["n"] * 100, 1),
                "pnl": round(r["pnl"], 2),
                "roi": round(r["pnl"] / r["wag"] * 100, 1) if r["wag"] else 0,
                "avg_price": round(r["avg_price"], 2),
            }
    return results


def xgb_shadow_comparison(conn):
    """Compare XGBoost shadow signals vs OLS actual performance."""
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "xgb_signal_log" not in tables:
        return {"status": "SKIP", "msg": "no xgb_signal_log table"}
    total = conn.execute("SELECT COUNT(*) FROM xgb_signal_log").fetchone()[0]
    if total == 0:
        return {"status": "NO_DATA", "total": 0}
    resolved = conn.execute(
        "SELECT COUNT(*) FROM xgb_signal_log WHERE resolved = 1 AND side IN ('YES', 'NO')"
    ).fetchone()[0]
    result = {"status": "OK", "total": total, "resolved": resolved}
    if resolved > 0:
        rows = conn.execute("""
            SELECT city, side, won, pnl, edge, ols_edge, ols_side
            FROM xgb_signal_log WHERE resolved = 1 AND side IN ('YES', 'NO')
        """).fetchall()
        wins = sum(1 for r in rows if r["won"])
        xgb_pnl = sum(r["pnl"] or 0 for r in rows)
        # Agreement
        agree = sum(1 for r in rows if r["side"] == r["ols_side"])
        result.update(
            {
                "wins": wins,
                "win_pct": round(wins / resolved * 100, 1),
                "pnl": round(xgb_pnl, 2),
                "agreement_pct": round(agree / resolved * 100, 1) if resolved else 0,
            }
        )
    # Actionable but unresolved
    pending = conn.execute(
        "SELECT COUNT(*) FROM xgb_signal_log WHERE resolved = 0 AND side IN ('YES', 'NO')"
    ).fetchone()[0]
    result["pending_actionable"] = pending
    return result


def live_pnl_analysis():
    """Analyze live trading P&L via Data API."""
    try:
        from trading.data_api import DataAPIClient

        api = DataAPIClient()
        positions = api.get_positions()
        closed = api.get_closed_positions(limit=500)

        # Open positions analysis
        total_cost = sum(float(p.get("size", 0)) * float(p.get("avgPrice", 0)) for p in positions)
        total_value = sum(float(p.get("currentValue", 0)) for p in positions)
        unrealized = total_value - total_cost

        # Closed positions analysis
        total_realized = sum(float(c.get("realizedPnl", 0)) for c in closed)

        # By-city breakdown from open positions
        city_data = {}
        for p in positions:
            title = p.get("title", "")
            import re

            m = re.search(r"temperature in (.+?) (?:be |on )", title, re.IGNORECASE)
            city = m.group(1) if m else "Unknown"
            if city not in city_data:
                city_data[city] = {"cost": 0, "value": 0, "count": 0}
            city_data[city]["cost"] += float(p.get("size", 0)) * float(p.get("avgPrice", 0))
            city_data[city]["value"] += float(p.get("currentValue", 0))
            city_data[city]["count"] += 1

        return {
            "status": "OK",
            "open_positions": len(positions),
            "cost_basis": round(total_cost, 2),
            "market_value": round(total_value, 2),
            "unrealized_pnl": round(unrealized, 2),
            "closed_count": len(closed),
            "realized_pnl": round(total_realized, 2),
            "by_city": {
                city: {
                    "count": d["count"],
                    "cost": round(d["cost"], 2),
                    "value": round(d["value"], 2),
                    "pnl": round(d["value"] - d["cost"], 2),
                }
                for city, d in sorted(city_data.items())
            },
        }
    except ImportError:
        return {"status": "SKIP", "msg": "data_api not available"}
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)}


def slippage_analysis(conn):
    """Analyze execution slippage from spread_log."""
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "spread_log" not in tables:
        return {"status": "SKIP", "msg": "no spread_log table"}
    count = conn.execute("SELECT COUNT(*) FROM spread_log").fetchone()[0]
    if count == 0:
        return {"status": "NO_DATA", "total": 0}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(spread_log)").fetchall()}
    result = {"status": "OK", "total": count}
    if "bid" in cols and "ask" in cols:
        row = conn.execute(
            "SELECT AVG(ask - bid) as avg_spread, "
            "MIN(ask - bid) as min_spread, MAX(ask - bid) as max_spread "
            "FROM spread_log WHERE bid > 0 AND ask > 0"
        ).fetchone()
        if row and row["avg_spread"] is not None:
            result["avg_spread"] = round(row["avg_spread"], 4)
            result["min_spread"] = round(row["min_spread"], 4)
            result["max_spread"] = round(row["max_spread"], 4)
    return result


def run(as_json=False, city_filter=None):
    conn = get_conn("trading")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    bt_count = conn.execute("SELECT COUNT(*) FROM backtest_results").fetchone()[0]
    if bt_count == 0:
        print("No backtest results. Run: python -m scripts.backtester")
        return {"overall": "NO_DATA"}, 2
    report = {
        "agent": "edge_analysis",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "backtest_count": bt_count,
        "by_city": backtest_by_city(conn),
        "by_lead": backtest_by_lead(conn),
        "us_vs_intl": us_vs_international(conn),
        "pnl_vs_backtest": pnl_vs_backtest(conn),
        "edge_calibration": edge_calibration(conn),
        "pnl_concentration": pnl_concentration(conn),
        "side_analysis": side_analysis(conn),
        "xgb_shadow": xgb_shadow_comparison(conn),
        "live_pnl": live_pnl_analysis(),
        "slippage": slippage_analysis(conn),
    }
    conn.close()
    us = report["us_vs_intl"].get("US", {})
    intl = report["us_vs_intl"].get("International", {})
    total_n = us.get("n", 0) + intl.get("n", 0)
    avg_hit = (
        (us.get("hit_pct", 0) * us.get("n", 0) + intl.get("hit_pct", 0) * intl.get("n", 0))
        / total_n
        if total_n
        else 0
    )
    report["overall"] = (
        "EDGE_CONFIRMED" if avg_hit >= 45 else ("EDGE_MARGINAL" if avg_hit >= 30 else "NO_EDGE")
    )
    exit_code = 0 if avg_hit >= 45 else (1 if avg_hit >= 30 else 2)
    if as_json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_report(report)
    return report, exit_code


def _print_report(r):
    print("=" * 60)
    print(f"  EDGE ANALYSIS — {r['timestamp']}")
    print(f"  Status: {r['overall']}  ({r['backtest_count']:,} predictions)")
    print("=" * 60)
    print("\n--- US vs International ---")
    for label, data in r["us_vs_intl"].items():
        print(f"  {label}: N={data['n']}, MAE={data['mae']}, Hit={data['hit_pct']}%")
    print("\n--- By Lead Time ---")
    for lead, data in r["by_lead"].items():
        print(f"  {lead}: N={data['n']}, MAE={data['mae']}, Hit={data['hit_pct']}%")
    cities = sorted(r["by_city"].items(), key=lambda x: x[1]["mae"])
    print("\n--- Top 5 Cities ---")
    for city, data in cities[:5]:
        print(f"  {city:<15} MAE={data['mae']:<5} Hit={data['hit_pct']}% {data['unit']}")
    print("\n--- Bottom 5 Cities ---")
    for city, data in cities[-5:]:
        print(f"  {city:<15} MAE={data['mae']:<5} Hit={data['hit_pct']}% {data['unit']}")
    if r["edge_calibration"]:
        print("\n--- Edge Calibration ---")
        for tier, data in r["edge_calibration"].items():
            print(
                f"  {tier:<20} {data['trades']} trades, {data['win_pct']}% win, ${data['pnl']:+,.2f}"
            )
    conc = r.get("pnl_concentration", {})
    if conc.get("total_pnl"):
        print("\n--- P&L Concentration ---")
        print(
            f"  Top 5 = ${conc['top5_pnl']:+,.2f} ({conc['top5_pct']}% of ${conc['total_pnl']:+,.2f})"
        )
    if r["side_analysis"]:
        print("\n--- YES vs NO ---")
        for side, data in r["side_analysis"].items():
            print(
                f"  {side}: {data['trades']} trades, {data['win_pct']}% win, ${data['pnl']:+,.2f}, ROI={data['roi']:+.1f}%"
            )
    xgb = r.get("xgb_shadow", {})
    if xgb and xgb.get("status") == "OK":
        print("\n--- XGBoost Shadow ---")
        print(
            f"  Signals: {xgb['total']}, Resolved: {xgb['resolved']}, Pending: {xgb.get('pending_actionable', 0)}"
        )
        if xgb.get("resolved", 0) > 0:
            print(f"  Win Rate: {xgb['win_pct']}%, Hypo P&L: ${xgb['pnl']:+,.2f}")
            print(f"  OLS Agreement: {xgb.get('agreement_pct', 0)}%")

    lp = r.get("live_pnl", {})
    if lp and lp.get("status") == "OK":
        print("\n--- Live Trading P&L ---")
        print(
            f"  Open: {lp['open_positions']} positions, "
            f"Cost: ${lp['cost_basis']:,.2f}, Value: ${lp['market_value']:,.2f}, "
            f"Unrealized: ${lp['unrealized_pnl']:+,.2f}"
        )
        print(f"  Closed: {lp['closed_count']}, Realized: ${lp['realized_pnl']:+,.2f}")
        if lp.get("by_city"):
            print(f"\n  {'City':<15} {'Pos':>4} {'Cost':>8} {'Value':>8} {'P&L':>10}")
            print("  " + "-" * 47)
            for city, d in lp["by_city"].items():
                print(
                    f"  {city:<15} {d['count']:>4} ${d['cost']:>7,.2f} ${d['value']:>7,.2f} ${d['pnl']:>+9,.2f}"
                )

    slip = r.get("slippage", {})
    if slip and slip.get("status") == "OK":
        print("\n--- Slippage Analysis ---")
        print(f"  Trades logged: {slip['total']}")
        if "avg_spread" in slip:
            print(
                f"  Spread: avg={slip['avg_spread']:.4f}, "
                f"min={slip['min_spread']:.4f}, max={slip['max_spread']:.4f}"
            )

    pvb = r.get("pnl_vs_backtest", {})
    if pvb:
        print("\n--- Dry-Run P&L vs Backtest ---")
        print(f"  {'City':<12} {'Trades':>6} {'Win%':>6} {'P&L':>10} {'BT_MAE':>7} {'BT_Hit':>7}")
        print("  " + "-" * 52)
        for city, d in sorted(pvb.items()):
            bm = f"{d['bt_mae']:.2f}" if d.get("bt_mae") else "N/A"
            bh = f"{d['bt_hit_pct']}%" if d.get("bt_hit_pct") else "N/A"
            print(
                f"  {city:<12} {d['trades']:>6} {d['win_pct']:>5.0f}% ${d['pnl']:>+9,.2f} {bm:>7} {bh:>7}"
            )


if __name__ == "__main__":
    _, code = run(as_json="--json" in sys.argv)
    sys.exit(code)
