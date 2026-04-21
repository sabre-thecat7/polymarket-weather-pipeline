"""
Health & Operations Agent — Daily pipeline monitoring.

Checks collector freshness, resolves dry-run orders, reports P&L,
and validates data flow across all cities.

Schedule: Every 30 minutes (via scheduler) or on-demand.
Exit codes: 0 = healthy, 1 = warnings, 2 = critical.

Usage:
    python -m scripts.agents.health_ops
    python -m scripts.agents.health_ops --resolve   # also resolve dry orders
    python -m scripts.agents.health_ops --json       # structured output
"""

import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import config
from db_router import get_conn

COLLECTOR_THRESHOLDS = {
    "forecast": 90,
    "ensemble": 420,
    "station": 90,
    "market": 45,
}

TABLE_MINIMUMS = {
    "nwp_forecasts": 1000,
    "ensemble_forecasts": 100,
    "station_obs_hourly": 1000,
    "station_daily": 1000,
    "market_snapshots": 1000,
    "order_log": 0,
    "tp_tracking": 0,
    "spread_log": 0,
    "live_equity_log": 0,
}


def get_ops_conn() -> sqlite3.Connection:
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    return conn


def check_collectors(conn):
    results = {}
    for collector, max_min in COLLECTOR_THRESHOLDS.items():
        row = conn.execute(
            "SELECT ts, rows_inserted FROM collector_log "
            "WHERE collector = ? AND status = 'ok' "
            "ORDER BY ts DESC LIMIT 1",
            [collector],
        ).fetchone()
        if not row:
            results[collector] = {"status": "CRIT", "msg": "never ran"}
            continue
        ts = row["ts"]
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        mins_ago = (datetime.now(timezone.utc) - parsed).total_seconds() / 60
        status = "OK" if mins_ago <= max_min else ("WARN" if mins_ago <= max_min * 2 else "CRIT")
        results[collector] = {
            "status": status,
            "last_run": ts,
            "minutes_ago": round(mins_ago),
            "rows": row["rows_inserted"],
            "threshold": max_min,
        }
    return results


def check_table_sizes(conn):
    results = {}
    for table, minimum in TABLE_MINIMUMS.items():
        try:
            cnt = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            results[table] = {"rows": cnt, "status": "OK" if cnt >= minimum else "WARN"}
        except Exception as e:
            results[table] = {"rows": 0, "status": "CRIT", "error": str(e)}
    return results


def check_data_freshness(conn):
    checks = [
        ("nwp_forecasts", "fetch_ts", "Latest NWP fetch"),
        ("ensemble_forecasts", "fetch_ts", "Latest ensemble"),
        ("station_obs_hourly", "obs_time", "Latest station obs"),
        ("station_daily", "date", "Latest daily summary"),
        ("market_snapshots", "fetch_ts", "Latest market snapshot"),
    ]
    results = {}
    for table, col, label in checks:
        try:
            row = conn.execute(f"SELECT MAX({col}) FROM {table}").fetchone()
            results[label] = row[0]
        except Exception:
            results[label] = None
    return results


def check_celsius_flow(conn):
    intl_cities = [
        c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") == "celsius"
    ]
    results = {"cities_checked": len(intl_cities), "issues": []}
    for city in intl_cities:
        row = conn.execute(
            "SELECT COUNT(*) as n, COUNT(high_c) as with_c "
            "FROM nwp_forecasts WHERE city = ? AND fetch_ts > datetime('now', '-24 hours')",
            [city],
        ).fetchone()
        if row["n"] > 0 and row["with_c"] == 0:
            results["issues"].append(f"{city}: {row['n']} forecasts but 0 have high_c")
    for city in intl_cities:
        station = config.CITIES[city].get("primary_station", "")
        if not station:
            continue
        row = conn.execute(
            "SELECT COUNT(*) as n, COUNT(temp_c) as with_c "
            "FROM station_obs_hourly WHERE station = ? AND obs_time > datetime('now', '-24 hours')",
            [station],
        ).fetchone()
        if row["n"] > 0 and row["with_c"] == 0:
            results["issues"].append(f"{city} obs: {row['n']} hourly obs but 0 have temp_c")
    results["status"] = "OK" if not results["issues"] else "WARN"
    return results


def check_scheduler():
    try:
        result = subprocess.run(["pgrep", "-f", "scheduler.py"], capture_output=True, text=True)
        pids = result.stdout.strip().split("\n") if result.stdout.strip() else []
        return {"status": "OK" if pids else "CRIT", "pids": pids}
    except Exception:
        return {"status": "UNKNOWN"}


def check_redis():
    try:
        import redis

        redis_url = getattr(config, "REDIS_URL", None)
        if not redis_url:
            try:
                from v2 import config as v2cfg

                redis_url = v2cfg.REDIS_URL
            except ImportError:
                redis_url = "redis://localhost:6379/0"
        r = redis.from_url(redis_url)
        r.ping()
        keys = r.keys("*")
        prefixes = {}
        for k in keys:
            prefix = k.decode().split(":")[0] if isinstance(k, bytes) else k.split(":")[0]
            prefixes[prefix] = prefixes.get(prefix, 0) + 1
        info = r.info("memory")
        return {
            "status": "OK",
            "total_keys": len(keys),
            "by_prefix": prefixes,
            "memory": info.get("used_memory_human", "?"),
        }
    except ImportError:
        return {"status": "SKIP", "msg": "redis not installed"}
    except Exception as e:
        return {"status": "CRIT", "error": str(e)}


def get_dry_pnl(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
    if "resolved" not in cols or "pnl" not in cols:
        return {"status": "NO_DATA"}
    total = conn.execute("SELECT COUNT(*) FROM order_log WHERE status = 'dry_run'").fetchone()[0]
    resolved = conn.execute(
        "SELECT COUNT(*) FROM order_log WHERE status = 'dry_run' AND resolved = 1"
    ).fetchone()[0]
    if resolved == 0:
        return {"total": total, "resolved": 0, "pending": total, "status": "NO_RESOLVED"}
    rows = conn.execute(
        "SELECT city, side, won, pnl, size_usd FROM order_log "
        "WHERE status = 'dry_run' AND resolved = 1"
    ).fetchall()
    wins = sum(1 for r in rows if r["won"])
    total_pnl = sum(r["pnl"] for r in rows)
    total_wagered = sum(r["size_usd"] for r in rows)
    roi = (total_pnl / total_wagered * 100) if total_wagered > 0 else 0
    by_side = {}
    for side in ["YES", "NO"]:
        sr = [r for r in rows if r["side"] == side]
        if sr:
            sw = sum(1 for r in sr if r["won"])
            spnl = sum(r["pnl"] for r in sr)
            swag = sum(r["size_usd"] for r in sr)
            by_side[side] = {
                "trades": len(sr),
                "wins": sw,
                "win_pct": round(sw / len(sr) * 100, 1),
                "pnl": round(spnl, 2),
                "roi": round(spnl / swag * 100, 1) if swag > 0 else 0,
            }
    by_city = {}
    cities = sorted(set(r["city"] or "NYC" for r in rows))
    for city in cities:
        cr = [r for r in rows if (r["city"] or "NYC") == city]
        cw = sum(1 for r in cr if r["won"])
        cpnl = sum(r["pnl"] for r in cr)
        cwag = sum(r["size_usd"] for r in cr)
        by_city[city] = {
            "trades": len(cr),
            "wins": cw,
            "win_pct": round(cw / len(cr) * 100, 1),
            "pnl": round(cpnl, 2),
            "roi": round(cpnl / cwag * 100, 1) if cwag > 0 else 0,
        }
    return {
        "status": "OK",
        "total": total,
        "resolved": resolved,
        "pending": total - resolved,
        "wins": wins,
        "win_pct": round(wins / resolved * 100, 1),
        "pnl": round(total_pnl, 2),
        "wagered": round(total_wagered, 2),
        "roi": round(roi, 1),
        "by_side": by_side,
        "by_city": by_city,
    }


def check_live_trading(conn):
    """Check live trading state via Data API and equity log."""
    result = {"status": "OK"}

    # Data API positions
    try:
        from trading.data_api import DataAPIClient

        api = DataAPIClient()
        positions = api.get_positions()
        total_value = sum(float(p.get("currentValue", 0)) for p in positions)
        total_cost = sum(float(p.get("size", 0)) * float(p.get("avgPrice", 0)) for p in positions)
        result["data_api"] = {
            "positions": len(positions),
            "cost_basis": round(total_cost, 2),
            "market_value": round(total_value, 2),
            "unrealized_pnl": round(total_value - total_cost, 2),
        }

        # Portfolio value
        try:
            result["portfolio_value"] = round(api.get_portfolio_value(), 2)
        except Exception:
            result["portfolio_value"] = None

        # Closed positions (realized P&L)
        try:
            closed = api.get_closed_positions(limit=500)
            total_realized = sum(float(c.get("realizedPnl", 0)) for c in closed)
            result["closed"] = {
                "count": len(closed),
                "realized_pnl": round(total_realized, 2),
            }
        except Exception:
            result["closed"] = None

        # Redeemable
        redeemable = [p for p in positions if p.get("redeemable")]
        result["redeemable"] = len(redeemable)

    except ImportError:
        result["data_api"] = {"status": "SKIP", "msg": "data_api module not available"}
    except Exception as e:
        result["data_api"] = {"status": "ERROR", "msg": str(e)}

    # Equity log freshness
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "live_equity_log" in tables:
        eq = conn.execute(
            "SELECT ts, wallet_balance, effective_bankroll, total_equity, n_open_positions "
            "FROM live_equity_log ORDER BY ts DESC LIMIT 1"
        ).fetchone()
        if eq:
            parsed = datetime.fromisoformat(str(eq["ts"]).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_min = (datetime.now(timezone.utc) - parsed).total_seconds() / 60
            result["equity_snapshot"] = {
                "ts": eq["ts"],
                "age_minutes": round(age_min),
                "wallet": eq["wallet_balance"],
                "effective_bankroll": eq["effective_bankroll"],
                "total_equity": eq["total_equity"],
                "positions": eq["n_open_positions"],
                "status": "OK" if age_min < 60 else "STALE",
            }
            if age_min > 60:
                result["status"] = "WARN"
        else:
            result["equity_snapshot"] = {"status": "EMPTY"}
    else:
        result["equity_snapshot"] = {"status": "NO_TABLE"}

    # Live order stats from DB
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
    if "status" in cols:
        live = conn.execute(
            "SELECT COUNT(*) as n, COALESCE(SUM(size_usd), 0) as total "
            "FROM order_log WHERE status NOT IN ('dry_run', 'intraday_exit')"
        ).fetchone()
        result["live_orders"] = {"count": live["n"], "total_wagered": round(live["total"], 2)}

    return result


def check_xgb_shadow(conn):
    """Check XGBoost shadow signal logging health."""
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "xgb_signal_log" not in tables:
        return {"status": "SKIP", "msg": "table not created yet"}
    total = conn.execute("SELECT COUNT(*) FROM xgb_signal_log").fetchone()[0]
    if total == 0:
        return {"status": "WARN", "msg": "no shadow signals yet", "total": 0}
    resolved = conn.execute("SELECT COUNT(*) FROM xgb_signal_log WHERE resolved = 1").fetchone()[0]
    latest = conn.execute("SELECT MAX(ts) FROM xgb_signal_log").fetchone()[0]
    # Check model state exists
    model_ok = False
    if "xgb_calibration_state" in tables:
        model_row = conn.execute("SELECT COUNT(*) FROM xgb_calibration_state").fetchone()[0]
        model_ok = model_row > 0
    result = {
        "status": "OK",
        "total": total,
        "resolved": resolved,
        "pending": total - resolved,
        "latest_signal": latest,
        "model_state": "OK" if model_ok else "MISSING",
    }
    if resolved > 0:
        pnl = conn.execute(
            "SELECT ROUND(SUM(pnl), 2), SUM(CASE WHEN won=1 THEN 1 ELSE 0 END) "
            "FROM xgb_signal_log WHERE resolved = 1 AND side IN ('YES', 'NO')"
        ).fetchone()
        result["pnl"] = pnl[0] or 0
        result["wins"] = pnl[1] or 0
    return result


def run(resolve=False, as_json=False):
    conn = get_ops_conn()
    report = {
        "agent": "health_ops",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "collectors": check_collectors(conn),
        "tables": check_table_sizes(conn),
        "freshness": check_data_freshness(conn),
        "celsius_flow": check_celsius_flow(conn),
        "scheduler": check_scheduler(),
        "redis": check_redis(),
    }
    if resolve:
        from trading.dry_pnl import resolve_dry_orders

        resolve_dry_orders()
    report["dry_pnl"] = get_dry_pnl(conn)
    report["live_trading"] = check_live_trading(conn)
    report["xgboost_shadow"] = check_xgb_shadow(conn)

    # Spot-check all resolved orders for resolution source disagreements
    from trading.dry_pnl import spot_check

    disagreements = spot_check(check_all=True)
    report["spot_check"] = {
        "status": "WARN" if disagreements else "OK",
        "disagreements": len(disagreements),
        "details": [
            {
                "city": d["city"],
                "date": d["date"],
                "buckets": d["buckets"],
            }
            for d in disagreements
        ],
    }
    conn.close()
    statuses = []
    for section in ["collectors", "tables"]:
        for k, v in report[section].items():
            if isinstance(v, dict) and "status" in v:
                statuses.append(v["status"])
    statuses.append(report["scheduler"].get("status", "OK"))
    statuses.append(report["celsius_flow"].get("status", "OK"))
    statuses.append(report.get("spot_check", {}).get("status", "OK"))
    if "CRIT" in statuses:
        report["overall"] = "CRITICAL"
        exit_code = 2
    elif "WARN" in statuses:
        report["overall"] = "WARNING"
        exit_code = 1
    else:
        report["overall"] = "HEALTHY"
        exit_code = 0
    if as_json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_report(report)
    return report, exit_code


def _print_report(r):
    print("=" * 60)
    print(f"  HEALTH & OPS REPORT — {r['timestamp']}")
    print(f"  Status: {r['overall']}")
    print("=" * 60)
    print("\n--- Collectors ---")
    for name, c in r["collectors"].items():
        print(
            f"  {name:<12} {c.get('status', '?'):<5} {c.get('minutes_ago', '?')}m ago, {c.get('rows', '?')} rows"
        )
    print("\n--- Table Sizes ---")
    for name, t in r["tables"].items():
        print(f"  {name:<25} {t['rows']:>10,} rows  {t['status']}")
    print("\n--- Data Freshness ---")
    for label, ts in r["freshness"].items():
        print(f"  {label:<28} {ts}")
    print(f"\n--- Celsius Flow: {r['celsius_flow']['status']} ---")
    for issue in r["celsius_flow"].get("issues", []):
        print(f"  WARN: {issue}")
    if not r["celsius_flow"].get("issues"):
        print(f"  All {r['celsius_flow']['cities_checked']} international cities flowing °C data")
    print(f"\n--- Scheduler: {r['scheduler']['status']} ---")
    if r["scheduler"].get("pids"):
        print(f"  PIDs: {', '.join(r['scheduler']['pids'])}")
    ri = r["redis"]
    print(f"\n--- Redis: {ri['status']} ---")
    if ri["status"] == "OK":
        print(f"  Keys: {ri['total_keys']}, Memory: {ri['memory']}")
    pnl = r.get("dry_pnl", {})
    if pnl.get("status") == "OK":
        print("\n--- Dry-Run P&L ---")
        print(f"  Total: {pnl['total']}  Resolved: {pnl['resolved']}  Pending: {pnl['pending']}")
        print(f"  Win Rate: {pnl['wins']}/{pnl['resolved']} ({pnl['win_pct']}%)")
        print(f"  P&L: ${pnl['pnl']:+,.2f}  ROI: {pnl['roi']:+.1f}%")
        if pnl.get("by_side"):
            print("  By Side:")
            for side, s in pnl["by_side"].items():
                print(f"    {side}: {s['trades']} trades, {s['win_pct']}% win, ${s['pnl']:+,.2f}")
    lt = r.get("live_trading", {})
    if lt:
        print(f"\n--- Live Trading: {lt.get('status', '?')} ---")
        da = lt.get("data_api", {})
        if isinstance(da, dict) and "positions" in da:
            print(
                f"  Positions: {da['positions']}, Cost: ${da['cost_basis']:,.2f}, "
                f"Value: ${da['market_value']:,.2f}, P&L: ${da['unrealized_pnl']:+,.2f}"
            )
        elif isinstance(da, dict) and "msg" in da:
            print(f"  Data API: {da['msg']}")
        pv = lt.get("portfolio_value")
        if pv is not None:
            print(f"  Portfolio value: ${pv:,.2f}")
        closed = lt.get("closed")
        if closed:
            print(f"  Closed: {closed['count']}, Realized P&L: ${closed['realized_pnl']:+,.2f}")
        rdm = lt.get("redeemable", 0)
        if rdm:
            print(f"  Redeemable: {rdm} pending")
        eq = lt.get("equity_snapshot", {})
        if eq.get("ts"):
            print(
                f"  Equity ({eq['age_minutes']}m ago): wallet=${eq['wallet']:,.2f}, "
                f"total=${eq['total_equity']:,.2f}, {eq['positions']} pos"
            )
        lo = lt.get("live_orders", {})
        if lo:
            print(f"  Live orders: {lo['count']}, wagered: ${lo['total_wagered']:,.2f}")

    xgb = r.get("xgboost_shadow", {})
    if xgb:
        print(f"\n--- XGBoost Shadow: {xgb.get('status', '?')} ---")
        if xgb.get("status") == "OK":
            print(
                f"  Signals: {xgb['total']} total, {xgb['resolved']} resolved, {xgb['pending']} pending"
            )
            print(f"  Latest: {xgb.get('latest_signal', '?')}")
            print(f"  Model state: {xgb.get('model_state', '?')}")
            if "pnl" in xgb:
                print(f"  Hypothetical P&L: ${xgb['pnl']:+,.2f} ({xgb.get('wins', 0)} wins)")
        elif xgb.get("msg"):
            print(f"  {xgb['msg']}")

    sc = r.get("spot_check", {})
    if sc:
        print(f"\n--- Spot Check: {sc.get('status', '?')} ---")
        n = sc.get("disagreements", 0)
        if n > 0:
            print(f"  {n} resolution source disagreement(s):")
            for d in sc.get("details", []):
                buckets = d.get("buckets", {})
                parts = [f"{src}={b}" for src, b in buckets.items()]
                print(f"    {d['city']} {d['date']}: {', '.join(parts)}")
        else:
            print("  All resolution sources agree")


if __name__ == "__main__":
    resolve = "--resolve" in sys.argv
    as_json = "--json" in sys.argv
    _, code = run(resolve=resolve, as_json=as_json)
    sys.exit(code)
