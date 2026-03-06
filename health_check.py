"""
Health check for the weather data pipeline.
Alerts if any collector hasn't logged "ok" within its expected window.

Usage: python health_check.py
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from collectors.db import get_db

# Max minutes since last successful collection before alerting
EXPECTED = {
    "forecast": 90,     # runs every 60 min
    "ensemble": 420,    # runs every 6h
    "station": 90,      # runs every 60 min
    "market": 45,       # runs every 30 min
}


def check_health():
    conn = get_db()
    try:
        issues = []

        for collector, max_minutes in EXPECTED.items():
            row = conn.execute(
                "SELECT ts, status, message, rows_inserted "
                "FROM collector_log "
                "WHERE collector = ? AND status = 'ok' "
                "ORDER BY ts DESC LIMIT 1",
                (collector,),
            ).fetchone()

            if not row:
                issues.append(f"  {collector}: NEVER RUN")
                continue

            ts, status, message, rows = row
            minutes_ago = conn.execute(
                "SELECT CAST((julianday('now') - julianday(?)) * 1440 AS INTEGER)",
                (ts,),
            ).fetchone()[0]

            if minutes_ago > max_minutes:
                issues.append(
                    f"  {collector}: STALE — last ok {minutes_ago} min ago "
                    f"(threshold: {max_minutes} min)"
                )
            else:
                print(f"  {collector}: ok — {minutes_ago} min ago, {rows} rows")

        # Check table row counts
        print()
        for table in ["nwp_forecasts", "ensemble_forecasts", "station_obs_hourly",
                       "station_daily", "market_snapshots", "raw_responses"]:
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"  {table}: {count} rows")

        if issues:
            print(f"\nWARNINGS:")
            for issue in issues:
                print(issue)
            return False
        else:
            print(f"\nAll collectors healthy.")
            return True

    finally:
        conn.close()


if __name__ == "__main__":
    ok = check_health()
    sys.exit(0 if ok else 1)
