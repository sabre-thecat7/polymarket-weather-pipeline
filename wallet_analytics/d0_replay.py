from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from config import CITIES


@dataclass(frozen=True)
class ObservedState:
    city: str
    market_date: str
    observed_running_max: float
    observed_max_source: str | None
    latest_obs_utc: str
    observed_max_age_min: float
    n_obs: int
    unit: str


@dataclass(frozen=True)
class MarketQuote:
    city: str
    market_date: str
    bucket: str
    side: str
    fetch_ts: str
    yes_price: float
    no_price: float
    entry_price: float
    market_yield: float


def connect_readonly_sqlite(path: Path) -> sqlite3.Connection:
    uri = f"file:{path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def parse_utc(value: str) -> datetime:
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"

    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _short_bucket(text: str) -> str:
    bucket = unicodedata.normalize("NFKC", text).strip().upper()
    bucket = bucket.replace("\u2265", ">=").replace("\u2264", "<=")
    bucket = bucket.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    bucket = bucket.replace("\u00b0", "")

    number = r"(-?\d+(?:\.\d+)?)"
    between_match = re.search(rf"\bBETWEEN\s+{number}\s*-\s*{number}\s*[CF]?\b", bucket)
    if between_match:
        return f"{between_match.group(1)}-{between_match.group(2)}"

    below_match = re.search(rf"(?<![\d.]){number}\s*[CF]?\s+OR\s+BELOW\b", bucket)
    if below_match:
        return f"<={below_match.group(1)}"

    above_match = re.search(rf"(?<![\d.]){number}\s*[CF]?\s+OR\s+(?:HIGHER|ABOVE)\b", bucket)
    if above_match:
        return f">={above_match.group(1)}"

    exact_match = re.search(rf"\bBE\s+{number}\s*[CF]\b", bucket)
    if exact_match:
        return exact_match.group(1)

    bucket = re.sub(r"\s+", "", bucket)
    bucket = re.sub(r"(?<=\d)[CF](?=$|-)", "", bucket)
    return bucket


def load_running_max_at(
    conn: sqlite3.Connection,
    *,
    city: str,
    market_date: str,
    as_of_ts: str,
) -> ObservedState | None:
    city_cfg = CITIES[city]
    station = city_cfg["primary_station"]
    city_tz = ZoneInfo(city_cfg.get("timezone") or city_cfg["tz"])
    use_celsius = city_cfg.get("temperature_unit") == "celsius"
    temp_col = "temp_c" if use_celsius else "temp_f"
    unit = "C" if use_celsius else "F"
    as_of_utc = parse_utc(as_of_ts)

    rows = conn.execute(
        f"""
        SELECT obs_time, {temp_col} AS temp, source
        FROM station_obs_hourly
        WHERE station = ?
        ORDER BY obs_time
        """,
        [station],
    ).fetchall()

    observations: list[tuple[datetime, float, str | None]] = []
    for row in rows:
        if row["temp"] is None:
            continue
        obs_utc = parse_utc(row["obs_time"])
        if obs_utc > as_of_utc:
            continue
        if obs_utc.astimezone(city_tz).date().isoformat() != market_date:
            continue
        observations.append((obs_utc, float(row["temp"]), row["source"]))

    if not observations:
        return None

    latest_obs_utc, _, _ = max(observations, key=lambda item: item[0])
    _, running_max, max_source = max(observations, key=lambda item: item[1])
    age_min = round((as_of_utc - latest_obs_utc).total_seconds() / 60.0, 1)

    return ObservedState(
        city=city,
        market_date=market_date,
        observed_running_max=running_max,
        observed_max_source=max_source,
        latest_obs_utc=latest_obs_utc.isoformat(),
        observed_max_age_min=age_min,
        n_obs=len(observations),
        unit=unit,
    )


def load_market_quote_at(
    conn: sqlite3.Connection,
    *,
    city: str,
    market_date: str,
    bucket: str,
    side: str,
    as_of_ts: str,
) -> MarketQuote | None:
    as_of_utc = parse_utc(as_of_ts)
    target_bucket = _short_bucket(bucket)

    rows = conn.execute(
        """
        SELECT fetch_ts, city, market_date, bucket_label, yes_price, no_price
        FROM market_snapshots
        WHERE city = ?
          AND market_date = ?
          AND yes_price IS NOT NULL
        ORDER BY fetch_ts DESC
        """,
        [city, market_date],
    ).fetchall()

    latest: sqlite3.Row | None = None
    latest_fetch_utc: datetime | None = None
    for row in rows:
        fetch_utc = parse_utc(row["fetch_ts"])
        if fetch_utc > as_of_utc:
            continue
        if _short_bucket(row["bucket_label"]) != target_bucket:
            continue
        if latest_fetch_utc is None or fetch_utc > latest_fetch_utc:
            latest = row
            latest_fetch_utc = fetch_utc

    if latest is None:
        return None

    side_upper = side.upper()
    if side_upper not in {"YES", "NO"}:
        raise ValueError(f"Unsupported side: {side}")

    yes_price = float(latest["yes_price"])
    no_price = (
        float(latest["no_price"]) if latest["no_price"] is not None else round(1.0 - yes_price, 10)
    )
    entry_price = yes_price if side_upper == "YES" else no_price

    return MarketQuote(
        city=city,
        market_date=market_date,
        bucket=bucket,
        side=side_upper,
        fetch_ts=latest["fetch_ts"],
        yes_price=yes_price,
        no_price=no_price,
        entry_price=entry_price,
        market_yield=round(1.0 - entry_price, 10),
    )


def load_wu_final_max(
    conn: sqlite3.Connection,
    *,
    city: str,
    market_date: str,
) -> float | None:
    row = conn.execute(
        """
        SELECT max_temp
        FROM wu_daily
        WHERE city = ?
          AND date = ?
          AND max_temp IS NOT NULL
        ORDER BY fetched_at DESC
        LIMIT 1
        """,
        [city, market_date],
    ).fetchone()
    if row is None:
        return None
    return float(row["max_temp"])


__all__ = [
    "MarketQuote",
    "ObservedState",
    "_short_bucket",
    "connect_readonly_sqlite",
    "load_market_quote_at",
    "load_running_max_at",
    "load_wu_final_max",
    "parse_utc",
]
