"""Quota-safe Weather Underground same-day intraday probe."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config


@dataclass(frozen=True)
class WURequest:
    location: str
    params: dict[str, str]


@dataclass(frozen=True)
class ParsedWUObservations:
    n_obs: int
    running_max: float | None
    latest_obs_utc: str | None
    latest_obs_age_min: float | None
    failure_class: str | None = None
    sample_keys: list[str] | None = None


def build_wu_request(
    station: str,
    country: str,
    api_key: str,
    units: str,
    local_date: str,
) -> WURequest:
    date_str = local_date.replace("-", "")
    return WURequest(
        location=f"{station}:9:{country}",
        params={
            "apiKey": api_key,
            "units": units,
            "startDate": date_str,
            "endDate": date_str,
        },
    )


def parse_wu_observations(
    observations: list[dict[str, Any]],
    as_of: datetime | None = None,
) -> ParsedWUObservations:
    if as_of is None:
        as_of = datetime.now(timezone.utc)
    elif as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)

    if not observations:
        return ParsedWUObservations(
            n_obs=0,
            running_max=None,
            latest_obs_utc=None,
            latest_obs_age_min=None,
        )

    malformed_obs = next((obs for obs in observations if "valid_time_gmt" not in obs), None)
    if malformed_obs is not None:
        return ParsedWUObservations(
            n_obs=len(observations),
            running_max=None,
            latest_obs_utc=None,
            latest_obs_age_min=None,
            failure_class="missing_valid_time_gmt",
            sample_keys=sorted(malformed_obs.keys()),
        )

    latest_ts = max(float(obs["valid_time_gmt"]) for obs in observations)
    latest_obs = datetime.fromtimestamp(latest_ts, timezone.utc)
    temps = []
    for obs in observations:
        if obs.get("temp") is None:
            continue
        temp = float(obs["temp"])
        if math.isfinite(temp):
            temps.append(temp)
    age_min = round((as_of - latest_obs).total_seconds() / 60.0, 1)

    return ParsedWUObservations(
        n_obs=len(observations),
        running_max=max(temps) if temps else None,
        latest_obs_utc=latest_obs.isoformat(),
        latest_obs_age_min=age_min,
    )


def sanitize_http_error(station: str, exc: Exception) -> dict[str, Any]:
    if isinstance(exc, httpx.HTTPStatusError):
        return {
            "station": station,
            "status_code": exc.response.status_code,
            "failure_class": "http_status_error",
        }

    return {
        "station": station,
        "status_code": None,
        "failure_class": exc.__class__.__name__,
    }


def _units_for_city(city_cfg: dict[str, Any]) -> str:
    return "m" if city_cfg.get("temperature_unit") == "celsius" else "e"


def _probe_city(client: httpx.Client, city: str, local_date: str) -> dict[str, Any]:
    city_cfg = config.CITIES.get(city)
    if city_cfg is None:
        return {"city": city, "wu_status": "unknown_city"}

    station = city_cfg["primary_station"]
    country = config.WU_COUNTRY_CODES.get(station)
    if country is None:
        return {
            "city": city,
            "station": station,
            "wu_status": "no_country_code",
        }

    req = build_wu_request(
        station=station,
        country=country,
        api_key=config.WU_API_KEY,
        units=_units_for_city(city_cfg),
        local_date=local_date,
    )
    url = f"{config.WU_API_BASE}/{req.location}/observations/historical.json"

    try:
        response = client.get(url, params=req.params)
        response.raise_for_status()
        data = response.json()
        parsed = parse_wu_observations(data.get("observations", []))
    except Exception as exc:
        row = sanitize_http_error(station, exc)
        row["city"] = city
        row["wu_status"] = "failed"
        return row

    return {
        "city": city,
        "station": station,
        "wu_status": "ok" if parsed.failure_class is None else "parse_failed",
        **asdict(parsed),
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe WU same-day intraday observations")
    parser.add_argument(
        "--city", action="append", required=True, help="City to probe; repeat up to 5 times"
    )
    parser.add_argument("--local-date", required=True, help="City-local date in YYYY-MM-DD format")
    parser.add_argument("--output", help="Optional JSON output path")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if len(args.city) > 5:
        raise SystemExit("Refusing to probe more than 5 cities")

    with httpx.Client(timeout=15) as client:
        rows = [_probe_city(client, city, args.local_date) for city in args.city]

    output = json.dumps(rows, indent=2, sort_keys=True, allow_nan=False)
    print(output)

    if args.output:
        Path(args.output).write_text(output + "\n")


if __name__ == "__main__":
    main()
