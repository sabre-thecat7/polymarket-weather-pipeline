"""
Clean WU data outliers: find and remove wu_daily entries where WU disagrees
with station_daily by >10°F. Cross-references NWP forecasts and neighboring
dates to determine which source is wrong.

Usage:
    python -m scripts.clean_wu_outliers           # dry-run (report only)
    python -m scripts.clean_wu_outliers --fix      # actually delete bad rows
"""

import argparse
import sqlite3
import sys

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config

US_STATIONS = ["KLGA", "KORD", "KDAL", "KMIA", "KATL", "KSEA"]
DIFF_THRESHOLD = 10  # °F — flag WU/station disagreements larger than this


def find_outliers(conn: sqlite3.Connection) -> list[dict]:
    """Find wu_daily rows that disagree with station_daily by >DIFF_THRESHOLD °F."""
    rows = conn.execute(
        """
        SELECT w.station, w.date, w.max_temp AS wu_temp, s.max_temp_f AS station_temp,
               ABS(w.max_temp - s.max_temp_f) AS diff
        FROM wu_daily w
        JOIN station_daily s ON w.station = s.station AND w.date = s.date
        WHERE w.station IN ({})
          AND s.source IN ('iem', 'obs_rollup', 'open_meteo')
          AND ABS(w.max_temp - s.max_temp_f) > ?
        ORDER BY diff DESC
        """.format(",".join(f"'{s}'" for s in US_STATIONS)),
        [DIFF_THRESHOLD],
    ).fetchall()

    outliers = []
    for r in rows:
        outliers.append(
            {
                "station": r[0],
                "date": r[1],
                "wu_temp": r[2],
                "station_temp": r[3],
                "diff": r[4],
            }
        )
    return outliers


def get_nwp_consensus(conn: sqlite3.Connection, city: str, date: str) -> float | None:
    """Get the average NWP D-0 forecast for a city/date as a cross-reference."""
    rows = conn.execute(
        """
        SELECT AVG(high_f) AS avg_forecast, COUNT(*) AS n_models
        FROM nwp_forecasts
        WHERE city = ? AND valid_date = ? AND lead_hours = 0 AND high_f IS NOT NULL
        """,
        [city, date],
    ).fetchone()
    if rows and rows[1] >= 2:
        return round(rows[0], 1)
    return None


def get_neighbor_wu(conn: sqlite3.Connection, station: str, date: str) -> list[float]:
    """Get WU temps for ±2 days around the target date."""
    rows = conn.execute(
        """
        SELECT date, max_temp FROM wu_daily
        WHERE station = ? AND date BETWEEN date(?, '-2 days') AND date(?, '+2 days')
          AND date != ? AND max_temp IS NOT NULL
        ORDER BY date
        """,
        [station, date, date, date],
    ).fetchall()
    return [r[1] for r in rows]


def get_neighbor_station(conn: sqlite3.Connection, station: str, date: str) -> list[float]:
    """Get station temps for ±2 days around the target date."""
    rows = conn.execute(
        """
        SELECT date, max_temp_f FROM station_daily
        WHERE station = ? AND date BETWEEN date(?, '-2 days') AND date(?, '+2 days')
          AND date != ? AND max_temp_f IS NOT NULL
          AND source IN ('iem', 'obs_rollup', 'open_meteo')
        ORDER BY date
        """,
        [station, date, date, date],
    ).fetchall()
    return [r[1] for r in rows]


def station_to_city(station: str) -> str:
    """Map ICAO station to city name."""
    for city, cfg in config.CITIES.items():
        if cfg.get("primary_station") == station:
            return city
    return "Unknown"


def analyze_outlier(conn: sqlite3.Connection, outlier: dict) -> dict:
    """
    Determine which source (WU or station) is likely wrong.

    Logic:
    - If NWP consensus is close to station (within 5°F) but far from WU → WU is bad
    - If NWP consensus is close to WU but far from station → station is bad
    - If neighbor WU temps are consistent with station → WU outlier date is bad
    - If neighbor station temps are consistent with WU → station outlier date is bad
    """
    station = outlier["station"]
    date = outlier["date"]
    wu = outlier["wu_temp"]
    stn = outlier["station_temp"]
    city = station_to_city(station)

    nwp = get_nwp_consensus(conn, city, date)
    neighbor_wu = get_neighbor_wu(conn, station, date)
    neighbor_stn = get_neighbor_station(conn, station, date)

    # Score: positive = WU is bad, negative = station is bad
    score = 0.0
    reasons = []

    # NWP cross-reference
    if nwp is not None:
        nwp_to_wu = abs(nwp - wu)
        nwp_to_stn = abs(nwp - stn)
        if nwp_to_stn < 5 and nwp_to_wu > 10:
            score += 2.0
            reasons.append(
                f"NWP={nwp:.0f}°F agrees with station ({nwp_to_stn:.0f}°F off), far from WU ({nwp_to_wu:.0f}°F off)"
            )
        elif nwp_to_wu < 5 and nwp_to_stn > 10:
            score -= 2.0
            reasons.append(
                f"NWP={nwp:.0f}°F agrees with WU ({nwp_to_wu:.0f}°F off), far from station ({nwp_to_stn:.0f}°F off)"
            )
        elif nwp_to_stn < nwp_to_wu:
            score += 0.5
            reasons.append(f"NWP={nwp:.0f}°F slightly favors station")
        else:
            score -= 0.5
            reasons.append(f"NWP={nwp:.0f}°F slightly favors WU")
    else:
        reasons.append("No NWP forecast available for cross-reference")

    # Neighbor consistency
    if neighbor_wu:
        avg_neighbor_wu = sum(neighbor_wu) / len(neighbor_wu)
        # If neighboring WU days are close to station value → this WU is an outlier
        if abs(avg_neighbor_wu - stn) < abs(avg_neighbor_wu - wu):
            score += 1.0
            reasons.append(
                f"Neighbor WU avg={avg_neighbor_wu:.0f}°F closer to station than outlier WU"
            )
        else:
            score -= 1.0
            reasons.append(f"Neighbor WU avg={avg_neighbor_wu:.0f}°F closer to WU outlier")

    if neighbor_stn:
        avg_neighbor_stn = sum(neighbor_stn) / len(neighbor_stn)
        # If neighboring station days are close to WU → station might be the outlier
        if abs(avg_neighbor_stn - wu) < abs(avg_neighbor_stn - stn):
            score -= 1.0
            reasons.append(f"Neighbor station avg={avg_neighbor_stn:.0f}°F closer to WU")
        else:
            score += 1.0
            reasons.append(f"Neighbor station avg={avg_neighbor_stn:.0f}°F closer to station value")

    # Determine verdict
    if score > 0:
        verdict = "WU_BAD"
    elif score < 0:
        verdict = "STATION_BAD"
    else:
        verdict = "AMBIGUOUS"

    return {
        **outlier,
        "city": city,
        "nwp_consensus": nwp,
        "neighbor_wu": neighbor_wu,
        "neighbor_stn": neighbor_stn,
        "score": score,
        "verdict": verdict,
        "reasons": reasons,
    }


def main():
    parser = argparse.ArgumentParser(description="Clean WU data outliers")
    parser.add_argument(
        "--fix", action="store_true", help="Actually delete bad WU rows (default: dry-run)"
    )
    parser.add_argument(
        "--threshold", type=int, default=DIFF_THRESHOLD, help="Disagreement threshold in °F"
    )
    args = parser.parse_args()

    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")

    try:
        outliers = find_outliers(conn)
        if not outliers:
            print("No WU/station outliers found with >{}°F disagreement.".format(args.threshold))
            return

        print(f"\n{'=' * 80}")
        print(f"WU vs Station Outlier Analysis (>{args.threshold}°F disagreement)")
        print(f"{'=' * 80}\n")

        analyses = []
        for outlier in outliers:
            analysis = analyze_outlier(conn, outlier)
            analyses.append(analysis)

        # Print report
        wu_bad = [a for a in analyses if a["verdict"] == "WU_BAD"]
        stn_bad = [a for a in analyses if a["verdict"] == "STATION_BAD"]
        ambiguous = [a for a in analyses if a["verdict"] == "AMBIGUOUS"]

        for analysis in analyses:
            v = analysis["verdict"]
            marker = {
                "WU_BAD": "** DELETE WU **",
                "STATION_BAD": "(station issue)",
                "AMBIGUOUS": "(ambiguous)",
            }[v]
            print(
                f"{analysis['city']:12s} {analysis['station']} {analysis['date']}: "
                f"WU={analysis['wu_temp']:.1f}°F  station={analysis['station_temp']:.1f}°F  "
                f"diff={analysis['diff']:.1f}°F  → {marker}"
            )
            for reason in analysis["reasons"]:
                print(f"    - {reason}")
            print()

        print(
            f"\nSummary: {len(wu_bad)} WU bad, {len(stn_bad)} station bad, {len(ambiguous)} ambiguous"
        )
        print(f"Total outliers: {len(analyses)}")

        # Delete bad WU entries
        to_delete = wu_bad  # Only delete WU entries we're confident are wrong
        if not to_delete:
            print("\nNo WU entries to clean.")
            return

        print(f"\n{'=' * 80}")
        if args.fix:
            print(f"DELETING {len(to_delete)} bad WU entries...")
            for a in to_delete:
                conn.execute(
                    "DELETE FROM wu_daily WHERE station = ? AND date = ?",
                    [a["station"], a["date"]],
                )
                print(
                    f"  Deleted: {a['station']} {a['date']} (WU={a['wu_temp']:.1f}°F, should be ~{a['station_temp']:.1f}°F)"
                )
            conn.commit()
            print(f"\nDone. Deleted {len(to_delete)} bad WU rows.")
            print("Re-run model training (backtester or scheduler) to use cleaned data.")
        else:
            print(f"DRY RUN: Would delete {len(to_delete)} bad WU entries:")
            for a in to_delete:
                print(
                    f"  {a['station']} {a['date']} (WU={a['wu_temp']:.1f}°F, should be ~{a['station_temp']:.1f}°F)"
                )
            print("\nRun with --fix to actually delete these rows.")

    finally:
        conn.close()


if __name__ == "__main__":
    main()
