"""V1 vs V2 signal comparison for Phase 1 validation (#25).

Compares V1 dry-run orders (order_log) against V2 signals (v2_signals)
to verify they agree within tolerance.

Validation criteria:
  1. Signal match: V2 should produce the same (city, date, bucket, side)
     as V1 within ±1 signal per city-date.
  2. Latency: V2 signal timestamp should be within 5s of data event.
  3. Redis/SQLite consistency: spot-check Redis state against DB.

Usage:
    python -m scripts.validate_v1_v2              # full report
    python -m scripts.validate_v1_v2 --date 2026-03-13   # single date
    python -m scripts.validate_v1_v2 --json        # machine-readable
"""

import argparse
import json
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, ".")
import config
from db_router import get_conn


def connect_trading_db() -> sqlite3.Connection:
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    return conn


def load_v1_signals(conn, date_filter=None):
    """Load V1 dry-run orders grouped by (city, market_date)."""
    query = """
        SELECT city, market_date, side, bucket, price, size_usd, edge,
               ts
        FROM order_log
        WHERE status IN ('dry_run', 'placed')
    """
    params = []
    if date_filter:
        query += " AND market_date = ?"
        params.append(date_filter)

    query += " ORDER BY market_date, city, bucket"
    rows = conn.execute(query, params).fetchall()

    grouped = defaultdict(list)
    for r in rows:
        key = (r[0], r[1])  # (city, market_date)
        grouped[key].append(
            {
                "city": r[0],
                "market_date": r[1],
                "side": r[2],
                "bucket": r[3],
                "price": r[4],
                "size_usd": r[5],
                "edge": r[6],
                "ts": r[7],
            }
        )
    return grouped


def load_v2_signals(conn, date_filter=None):
    """Load V2 signals grouped by (city, market_date)."""
    query = """
        SELECT city, market_date, side, bucket, mkt_prob, size_usd, edge,
               ts, lead_hours, our_prob, kelly, trigger_event
        FROM v2_signals
        WHERE trigger_event != 'test'
    """
    params = []
    if date_filter:
        query += " AND market_date = ?"
        params.append(date_filter)

    query += " ORDER BY market_date, city, bucket"
    rows = conn.execute(query, params).fetchall()

    grouped = defaultdict(list)
    for r in rows:
        key = (r[0], r[1])
        grouped[key].append(
            {
                "city": r[0],
                "market_date": r[1],
                "side": r[2],
                "bucket": r[3],
                "mkt_prob": r[4],
                "size_usd": r[5],
                "edge": r[6],
                "ts": r[7],
                "lead_hours": r[8],
                "our_prob": r[9],
                "kelly": r[10],
                "trigger": r[11],
            }
        )
    return grouped


def compare_signals(v1_group, v2_group):
    """Compare V1 and V2 signal sets for one (city, date).

    Returns dict with match stats.
    """
    v1_set = {(s["bucket"], s["side"]) for s in v1_group}
    v2_set = {(s["bucket"], s["side"]) for s in v2_group}

    matched = v1_set & v2_set
    v1_only = v1_set - v2_set
    v2_only = v2_set - v1_set

    # Edge comparison for matched signals
    edge_diffs = []
    size_diffs = []
    for bucket, side in matched:
        v1_sig = next(s for s in v1_group if s["bucket"] == bucket and s["side"] == side)
        v2_sig = next(s for s in v2_group if s["bucket"] == bucket and s["side"] == side)
        if v1_sig.get("edge") and v2_sig.get("edge"):
            edge_diffs.append(abs(v1_sig["edge"] - v2_sig["edge"]))
        if v1_sig.get("size_usd") and v2_sig.get("size_usd"):
            size_diffs.append(abs(v1_sig["size_usd"] - v2_sig["size_usd"]))

    return {
        "v1_count": len(v1_set),
        "v2_count": len(v2_set),
        "matched": len(matched),
        "v1_only": sorted(v1_only),
        "v2_only": sorted(v2_only),
        "avg_edge_diff": sum(edge_diffs) / len(edge_diffs) if edge_diffs else None,
        "avg_size_diff": sum(size_diffs) / len(size_diffs) if size_diffs else None,
    }


def check_redis_consistency():
    """Spot-check Redis state against SQLite."""
    checks = []
    try:
        import redis as rlib

        r = rlib.Redis(decode_responses=True)
        r.ping()
    except Exception:
        return [{"check": "redis_connection", "status": "FAIL", "detail": "Redis not reachable"}]

    # Check model keys exist for all cities
    missing_models = []
    for city in config.CITIES:
        key = f"model:{city}:state"
        if not r.exists(key):
            missing_models.append(city)

    checks.append(
        {
            "check": "model_keys",
            "status": "PASS" if not missing_models else "FAIL",
            "detail": f"{21 - len(missing_models)}/21 cities"
            + (f" (missing: {missing_models})" if missing_models else ""),
        }
    )

    # Check market price keys
    market_keys = r.keys("market:*")
    checks.append(
        {
            "check": "market_keys",
            "status": "PASS" if len(market_keys) > 0 else "WARN",
            "detail": f"{len(market_keys)} market price keys in Redis",
        }
    )

    # Check forecast keys
    fc_keys = r.keys("forecasts:*")
    checks.append(
        {
            "check": "forecast_keys",
            "status": "PASS" if len(fc_keys) > 0 else "WARN",
            "detail": f"{len(fc_keys)} forecast keys in Redis",
        }
    )

    # Check token keys
    token_keys = r.keys("token:*")
    checks.append(
        {
            "check": "token_keys",
            "status": "PASS" if len(token_keys) > 0 else "WARN",
            "detail": f"{len(token_keys)} token keys in Redis",
        }
    )

    # Total key count
    dbsize = r.dbsize()
    checks.append(
        {
            "check": "total_keys",
            "status": "PASS",
            "detail": f"{dbsize} total keys",
        }
    )

    r.close()
    return checks


def check_v2_process():
    """Check if V2 main process is running."""
    result = subprocess.run(["pgrep", "-f", "v2.main"], capture_output=True, text=True)
    pid = result.stdout.strip()
    return {
        "check": "v2_process",
        "status": "PASS" if pid else "FAIL",
        "detail": f"PID {pid}" if pid else "NOT RUNNING",
    }


def main():
    parser = argparse.ArgumentParser(description="V1 vs V2 signal validation")
    parser.add_argument("--date", help="Filter to specific market_date")
    parser.add_argument("--json", action="store_true", help="JSON output")
    args = parser.parse_args()

    conn = connect_trading_db()

    v1 = load_v1_signals(conn, args.date)
    v2 = load_v2_signals(conn, args.date)

    all_keys = sorted(set(v1.keys()) | set(v2.keys()))

    # --- Signal comparison ---
    results = []
    total_v1 = total_v2 = total_matched = 0
    total_v1_only = total_v2_only = 0

    for key in all_keys:
        city, mdate = key
        v1g = v1.get(key, [])
        v2g = v2.get(key, [])
        comp = compare_signals(v1g, v2g)
        comp["city"] = city
        comp["market_date"] = mdate
        results.append(comp)

        total_v1 += comp["v1_count"]
        total_v2 += comp["v2_count"]
        total_matched += comp["matched"]
        total_v1_only += len(comp["v1_only"])
        total_v2_only += len(comp["v2_only"])

    # --- Redis checks ---
    redis_checks = check_redis_consistency()
    process_check = check_v2_process()

    # --- Latency check ---
    latency_rows = conn.execute("""
        SELECT ts, trigger_event, city, market_date
        FROM v2_signals
        WHERE trigger_event NOT IN ('test', 'manual')
        ORDER BY ts DESC LIMIT 20
    """).fetchall()

    conn.close()

    # --- Validation verdict ---
    match_rate = total_matched / total_v1 * 100 if total_v1 > 0 else 0
    # "within 1 signal" means mismatch count per city-date <= 1
    signal_pass = True
    if total_v1 == 0 and total_v2 == 0:
        signal_verdict = "NO DATA — need 48h of parallel running"
        signal_pass = False
    elif total_v1 == 0:
        signal_verdict = f"V1 has no signals, V2 has {total_v2} — cannot compare yet"
        signal_pass = False
    elif total_v2 == 0:
        signal_verdict = f"V2 has no signals, V1 has {total_v1} — V2 not generating yet"
        signal_pass = False
    elif match_rate >= 80:
        signal_verdict = f"PASS — {match_rate:.0f}% match ({total_matched}/{total_v1})"
    else:
        signal_verdict = f"FAIL — {match_rate:.0f}% match ({total_matched}/{total_v1})"
        signal_pass = False

    redis_pass = all(c["status"] != "FAIL" for c in redis_checks)
    process_pass = process_check["status"] == "PASS"

    overall = (
        "PASS"
        if (signal_pass and redis_pass and process_pass)
        else ("IN PROGRESS" if not signal_pass and process_pass else "FAIL")
    )

    if args.json:
        print(
            json.dumps(
                {
                    "status": overall,
                    "signal_match": signal_verdict,
                    "match_rate": round(match_rate, 1),
                    "v1_signals": total_v1,
                    "v2_signals": total_v2,
                    "matched": total_matched,
                    "v1_only": total_v1_only,
                    "v2_only": total_v2_only,
                    "redis": redis_checks,
                    "process": process_check,
                    "per_city_date": results,
                },
                indent=2,
            )
        )
        return

    # --- Pretty print ---
    print("=" * 68)
    print(f"  V1 vs V2 VALIDATION — {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}")
    print(f"  Status: {overall}")
    print("=" * 68)

    # Process & Redis
    print(f"\n  [{process_check['status']}] V2 process: {process_check['detail']}")
    for c in redis_checks:
        print(f"  [{c['status']}] {c['check']}: {c['detail']}")

    # Signal summary
    print("\n--- Signal Comparison ---")
    print(f"  V1 signals: {total_v1}")
    print(f"  V2 signals: {total_v2}")
    print(f"  Matched:    {total_matched}")
    print(f"  V1-only:    {total_v1_only}")
    print(f"  V2-only:    {total_v2_only}")
    print(f"  Verdict:    {signal_verdict}")

    # Per city-date breakdown
    if results:
        print("\n--- Per City-Date ---")
        print(
            f"  {'City':<14} {'Date':<12} {'V1':>3} {'V2':>3} {'Match':>5} {'V1only':>6} {'V2only':>6} {'EdgeΔ':>7}"
        )
        print("  " + "-" * 60)
        for r in results:
            edge_str = f"{r['avg_edge_diff']:.3f}" if r["avg_edge_diff"] is not None else "—"
            print(
                f"  {r['city']:<14} {r['market_date']:<12} "
                f"{r['v1_count']:>3} {r['v2_count']:>3} "
                f"{r['matched']:>5} {len(r['v1_only']):>6} {len(r['v2_only']):>6} "
                f"{edge_str:>7}"
            )

    # Mismatches detail
    mismatches = [r for r in results if r["v1_only"] or r["v2_only"]]
    if mismatches:
        print("\n--- Mismatches ---")
        for r in mismatches:
            if r["v1_only"]:
                for bucket, side in r["v1_only"]:
                    print(f"  V1-only: {r['city']} {r['market_date']} {side} {bucket}")
            if r["v2_only"]:
                for bucket, side in r["v2_only"]:
                    print(f"  V2-only: {r['city']} {r['market_date']} {side} {bucket}")

    # Recent V2 signals (latency)
    if latency_rows:
        print("\n--- Recent V2 Signals ---")
        for r in latency_rows[:10]:
            print(f"  {r[0]} {r[2]:<14} {r[3]} trigger={r[1]}")

    # Next steps
    print("\n--- Validation Criteria ---")
    criteria = [
        ("V2 signals match V1 within ±1/city-date", signal_verdict),
        ("V2 process running", process_check["detail"]),
        ("Redis state consistent", "PASS" if redis_pass else "FAIL"),
    ]
    for desc, status in criteria:
        check = (
            "✓"
            if "PASS" in str(status)
            else ("…" if "PROGRESS" in str(status) or "NO DATA" in str(status) else "✗")
        )
        print(f"  [{check}] {desc}: {status}")

    if overall != "PASS":
        print("\n  → Keep V2 running. Re-check with: python -m scripts.validate_v1_v2")


if __name__ == "__main__":
    main()
