"""Check new-market readiness for V2 live probation cities."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import CITIES
from db_router import get_conn
from v2 import config as v2cfg

MIN_NWP_ROWS = 1_000
MIN_ERA5_ROWS = 20_000
MIN_ATMOSPHERIC_PCT = 70.0
MIN_WU_DAYS = 30


@dataclass(frozen=True)
class ReadinessRow:
    city: str
    primary_station: str
    nwp_rows: int
    era5_rows: int
    atmospheric_pct: float
    wu_days: int
    ready: bool


def _nwp_rows(conn, city: str) -> int:
    return int(
        conn.execute("SELECT COUNT(*) FROM nwp_forecasts WHERE city = ?", [city]).fetchone()[0] or 0
    )


def _era5_rows(conn, city: str) -> tuple[str, int]:
    primary_station = CITIES[city]["primary_station"]
    era5_station = f"{primary_station}_ERA5"
    rows = conn.execute(
        "SELECT COUNT(*) FROM station_daily WHERE station = ? AND source = 'era5'",
        [era5_station],
    ).fetchone()[0]
    return primary_station, int(rows or 0)


def _atmospheric_pct(conn, city: str) -> float:
    value = conn.execute(
        """SELECT
               SUM(CASE WHEN shortwave_radiation_sum IS NOT NULL THEN 1 ELSE 0 END)
               * 100.0 / NULLIF(COUNT(*), 0)
           FROM nwp_forecasts
           WHERE city = ?""",
        [city],
    ).fetchone()[0]
    return float(value or 0.0)


def _wu_days(conn, city: str) -> int:
    return int(
        conn.execute("SELECT COUNT(*) FROM wu_daily WHERE city = ?", [city]).fetchone()[0] or 0
    )


def collect_readiness(cities: list[str] | None = None) -> list[ReadinessRow]:
    target_cities = cities or sorted(v2cfg.V2_LIVE_PROBATION_CITIES)
    unknown = sorted(set(target_cities) - set(CITIES))
    if unknown:
        raise ValueError("unknown city names: " + ", ".join(unknown))

    conn = get_conn("weather")
    try:
        rows: list[ReadinessRow] = []
        for city in target_cities:
            primary_station, era5_rows = _era5_rows(conn, city)
            nwp_rows = _nwp_rows(conn, city)
            atmospheric_pct = _atmospheric_pct(conn, city)
            wu_days = _wu_days(conn, city)
            ready = (
                nwp_rows > MIN_NWP_ROWS
                and era5_rows > MIN_ERA5_ROWS
                and atmospheric_pct > MIN_ATMOSPHERIC_PCT
                and wu_days > MIN_WU_DAYS
            )
            rows.append(
                ReadinessRow(
                    city=city,
                    primary_station=primary_station,
                    nwp_rows=nwp_rows,
                    era5_rows=era5_rows,
                    atmospheric_pct=round(atmospheric_pct, 1),
                    wu_days=wu_days,
                    ready=ready,
                )
            )
        return rows
    finally:
        conn.close()


def _print_table(rows: list[ReadinessRow]) -> None:
    print("City          Station  NWP Rows  ERA5 Rows  Atmo %  WU Days  Status")
    print("-" * 73)
    for row in rows:
        status = "READY" if row.ready else "INCOMPLETE"
        print(
            f"{row.city:<13s} {row.primary_station:<7s} {row.nwp_rows:>8d}"
            f" {row.era5_rows:>10d} {row.atmospheric_pct:>7.1f}"
            f" {row.wu_days:>8d}  {status}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", action="append", dest="cities", help="City to check")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of a table")
    args = parser.parse_args(argv)

    rows = collect_readiness(args.cities)
    if args.json:
        print(json.dumps([asdict(row) for row in rows], indent=2, sort_keys=True))
    else:
        _print_table(rows)
    return 0 if all(row.ready for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
