from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config  # noqa: E402
from db_router import get_conn  # noqa: E402

SOURCE_MAP = {
    "": "unknown",
    "asos": "iem_asos",
    "current": "open_meteo_proxy",
    "iem": "iem_asos",
    "iem_asos": "iem_asos",
    "metar": "metar",
    "nws": "nws_latest",
    "nws_latest": "nws_latest",
    "open_meteo": "open_meteo_proxy",
    "open_meteo_proxy": "open_meteo_proxy",
    "wu_intraday": "wu_intraday",
}
LOCAL_NAIVE_SOURCES = {"current", "open_meteo", "open_meteo_proxy"}


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _normalize_source(value: Any) -> str:
    raw = str(value or "").strip().lower()
    return SOURCE_MAP.get(raw, raw or "unknown")


def _parse_ts(
    value: Any,
    *,
    city_tz: ZoneInfo,
    source: str = "",
) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    parsed: datetime | None = None
    try:
        if "T" in text:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        else:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
    except ValueError:
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        raw_source = str(source or "").strip().lower()
        parsed = parsed.replace(
            tzinfo=city_tz if raw_source in LOCAL_NAIVE_SOURCES else timezone.utc
        )
    return parsed.astimezone(timezone.utc)


def _as_utc(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return (
            value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
        )
    parsed = _parse_ts(value, city_tz=ZoneInfo("UTC"))
    if parsed is None:
        raise ValueError(f"Invalid timestamp: {value}")
    return parsed


def _target_is_celsius(city: str, units: str | None) -> bool:
    unit_text = str(units or "").strip().lower()
    if unit_text.startswith("m"):
        return True
    city_cfg = config.CITIES.get(city, {})
    return city_cfg.get("temperature_unit") == "celsius"


def _native_temp(
    row: sqlite3.Row | dict[str, Any], *, city: str, units: str | None
) -> float | None:
    keys = set(row.keys()) if hasattr(row, "keys") else set(row)
    temp_f = _safe_float(row["temp_f"]) if "temp_f" in keys else None
    temp_c = _safe_float(row["temp_c"]) if "temp_c" in keys else None
    if _target_is_celsius(city, units):
        if temp_c is not None:
            return temp_c
        if temp_f is not None:
            return round((temp_f - 32.0) * 5.0 / 9.0, 2)
        return None
    if temp_f is not None:
        return temp_f
    if temp_c is not None:
        return round((temp_c * 9.0 / 5.0) + 32.0, 2)
    return None


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (len(ordered) - 1) * pct
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return round(ordered[int(rank)], 3)
    weight = rank - lower
    return round(ordered[lower] * (1 - weight) + ordered[upper] * weight, 3)


def _age_bucket(age_min: float | None) -> str:
    if age_min is None or not math.isfinite(age_min):
        return "unknown"
    if age_min < 15:
        return "fresh_0_15m"
    if age_min < 45:
        return "ok_15_45m"
    if age_min < 90:
        return "stale_45_90m"
    return "very_stale_90m_plus"


def _load_wu_rows(
    conn: sqlite3.Connection, min_date: str, *, as_of: datetime
) -> list[dict[str, Any]]:
    if not _table_exists(conn, "wu_daily"):
        return []
    rows = conn.execute(
        """
        SELECT station, city, date, max_temp, units, n_obs, fetched_at
        FROM wu_daily
        WHERE date >= ?
          AND max_temp IS NOT NULL
        ORDER BY city, date, station
        """,
        (min_date,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        city = row["city"]
        city_tz = ZoneInfo(config.CITIES.get(city, {}).get("tz", "UTC"))
        fetched_at = _parse_ts(row["fetched_at"], city_tz=city_tz)
        if fetched_at is not None and fetched_at > as_of:
            continue
        out.append(dict(row))
    return out


def _load_obs_rows(
    conn: sqlite3.Connection,
    stations: set[str],
    *,
    min_date: str,
    max_date: str,
) -> dict[str, list[sqlite3.Row]]:
    if not stations or not _table_exists(conn, "station_obs_hourly"):
        return {}
    cols = _columns(conn, "station_obs_hourly")
    temp_f_expr = "temp_f" if "temp_f" in cols else "NULL AS temp_f"
    temp_c_expr = "temp_c" if "temp_c" in cols else "NULL AS temp_c"
    source_expr = "source" if "source" in cols else "NULL AS source"
    temp_filter = (
        " OR ".join(f"{column} IS NOT NULL" for column in ("temp_f", "temp_c") if column in cols)
        or "1 = 0"
    )
    placeholders = ",".join("?" for _ in stations)
    start = (datetime.fromisoformat(min_date) - timedelta(days=2)).date().isoformat()
    end = (datetime.fromisoformat(max_date) + timedelta(days=2)).date().isoformat()
    rows = conn.execute(
        f"""
        SELECT station, obs_time, {temp_f_expr}, {temp_c_expr}, {source_expr}
        FROM station_obs_hourly
        WHERE station IN ({placeholders})
          AND obs_time >= ?
          AND obs_time <= ?
          AND ({temp_filter})
        """,
        [*sorted(stations), start, end],
    ).fetchall()
    by_station: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        by_station[row["station"]].append(row)
    return by_station


def _daily_source_rows(
    conn: sqlite3.Connection,
    *,
    as_of: datetime,
    min_date: str,
) -> tuple[list[dict[str, Any]], set[tuple[str, str]]]:
    wu_rows = _load_wu_rows(conn, min_date, as_of=as_of)
    if not wu_rows:
        return [], set()
    wu_city_dates = {(str(row["city"]), str(row["date"])) for row in wu_rows}
    max_date = max(row["date"] for row in wu_rows)
    obs_by_station = _load_obs_rows(
        conn,
        {row["station"] for row in wu_rows if row.get("station")},
        min_date=min_date,
        max_date=max_date,
    )
    output: list[dict[str, Any]] = []
    for wu in wu_rows:
        city = str(wu["city"])
        city_cfg = config.CITIES.get(city, {})
        city_tz = ZoneInfo(city_cfg.get("tz", "UTC"))
        market_date = str(wu["date"])
        wu_max = _safe_float(wu["max_temp"])
        if wu_max is None:
            continue
        grouped: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
        for obs in obs_by_station.get(str(wu["station"]), []):
            source = _normalize_source(obs["source"] if "source" in obs.keys() else None)
            obs_dt = _parse_ts(obs["obs_time"], city_tz=city_tz, source=obs["source"])
            if obs_dt is None:
                continue
            if obs_dt > as_of:
                continue
            if obs_dt.astimezone(city_tz).date().isoformat() != market_date:
                continue
            temp = _native_temp(obs, city=city, units=wu.get("units"))
            if temp is None:
                continue
            grouped[source].append((obs_dt, temp))
        for source, values in grouped.items():
            latest_obs = max(obs_dt for obs_dt, _temp in values)
            source_max = max(temp for _obs_dt, temp in values)
            age_min = max(0.0, (as_of - latest_obs).total_seconds() / 60.0)
            error = source_max - wu_max
            output.append(
                {
                    "city": city,
                    "station": wu["station"],
                    "market_date": market_date,
                    "source": source,
                    "wu_max": round(wu_max, 3),
                    "source_running_max": round(source_max, 3),
                    "error": round(error, 3),
                    "abs_error": round(abs(error), 3),
                    "latest_obs": latest_obs.isoformat(),
                    "latest_age_min": round(age_min, 2),
                    "age_bucket": _age_bucket(age_min),
                }
            )
    return output, wu_city_dates


def _empty_stats(
    window_days: int, group: str, label: str, total_wu_city_dates: int
) -> dict[str, Any]:
    return {
        "window_days": window_days,
        "group": group,
        "label": label,
        "n_city_dates": 0,
        "unique_city_dates": 0,
        "total_wu_city_dates": total_wu_city_dates,
        "coverage_vs_wu": None,
        "mean_error": None,
        "mean_abs_error": None,
        "p50_abs_error": None,
        "p95_abs_error": None,
        "within_1": None,
        "within_2": None,
        "latest_age_p50_min": None,
        "latest_age_p95_min": None,
    }


def _aggregate(
    rows: list[dict[str, Any]],
    *,
    window_days: int,
    group: str,
    label: str,
    total_wu_city_dates: int,
) -> dict[str, Any]:
    stats = _empty_stats(window_days, group, label, total_wu_city_dates)
    if not rows:
        return stats
    errors = [float(row["error"]) for row in rows]
    abs_errors = [float(row["abs_error"]) for row in rows]
    ages = [float(row["latest_age_min"]) for row in rows if row.get("latest_age_min") is not None]
    unique_keys = {(row["city"], row["market_date"]) for row in rows}
    stats["n_city_dates"] = len(rows)
    stats["unique_city_dates"] = len(unique_keys)
    stats["coverage_vs_wu"] = (
        round(len(unique_keys) / total_wu_city_dates, 3) if total_wu_city_dates else None
    )
    stats["mean_error"] = round(sum(errors) / len(errors), 3)
    stats["mean_abs_error"] = round(sum(abs_errors) / len(abs_errors), 3)
    stats["p50_abs_error"] = _percentile(abs_errors, 0.50)
    stats["p95_abs_error"] = _percentile(abs_errors, 0.95)
    stats["within_1"] = round(sum(1 for value in abs_errors if value <= 1.0) / len(abs_errors), 3)
    stats["within_2"] = round(sum(1 for value in abs_errors if value <= 2.0) / len(abs_errors), 3)
    stats["latest_age_p50_min"] = _percentile(ages, 0.50)
    stats["latest_age_p95_min"] = _percentile(ages, 0.95)
    return stats


def _group_rows(
    rows: list[dict[str, Any]],
    *,
    window_days: int,
    total_wu_city_dates: int,
) -> list[dict[str, Any]]:
    output = [
        _aggregate(
            rows,
            window_days=window_days,
            group="overall",
            label="all",
            total_wu_city_dates=total_wu_city_dates,
        )
    ]
    for group, field in (
        ("source", "source"),
        ("city", "city"),
        ("age_bucket", "age_bucket"),
    ):
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            buckets[str(row.get(field) or "unknown")].append(row)
        for label, grouped in sorted(buckets.items()):
            output.append(
                _aggregate(
                    grouped,
                    window_days=window_days,
                    group=group,
                    label=label,
                    total_wu_city_dates=total_wu_city_dates,
                )
            )
    return output


def build_observation_source_quality_report(
    conn: sqlite3.Connection,
    *,
    as_of: datetime,
    windows: Sequence[int] = (7, 15, 30, 60),
) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    now = _as_utc(as_of)
    rows: list[dict[str, Any]] = []
    daily_rows: list[dict[str, Any]] = []
    normalized_windows = sorted(set(windows))
    max_window = max(normalized_windows) if normalized_windows else 60
    min_date = (now.date() - timedelta(days=max_window)).isoformat()
    all_source_rows, all_wu_city_dates = _daily_source_rows(
        conn,
        as_of=now,
        min_date=min_date,
    )
    for window in normalized_windows:
        cutoff_date = (now.date() - timedelta(days=window)).isoformat()
        source_rows = [
            row for row in all_source_rows if str(row.get("market_date") or "") >= cutoff_date
        ]
        total_wu_city_dates = len({key for key in all_wu_city_dates if key[1] >= cutoff_date})
        daily_rows.extend({**row, "window_days": window} for row in source_rows)
        rows.extend(
            _group_rows(
                source_rows,
                window_days=window,
                total_wu_city_dates=total_wu_city_dates,
            )
        )
    return {
        "generated_at": now.isoformat(),
        "windows": sorted(set(windows)),
        "rows": rows,
        "daily_rows": daily_rows,
    }


def _format_value(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def format_markdown(report: dict[str, Any]) -> str:
    max_window = max(report.get("windows") or [0])
    rows = [row for row in report["rows"] if row["window_days"] == max_window]
    lines = [
        "# D0 Observation Source Quality Report",
        "",
        f"Generated: {report['generated_at']}",
        "",
        "This is not a trading PF report. It measures observation source alignment to WU daily settlement by city-local market date.",
        "",
        "WU daily is the settlement label. WU intraday, METAR, IEM/ASOS, NWS latest, and Open-Meteo proxy must stay separate.",
        "",
        "## Source Quality",
        "",
        "| group | label | n_city_dates | unique_city_dates | total_wu_city_dates | coverage_vs_wu | mean_error | mean_abs_error | p50_abs_error | p95_abs_error | within_1 | within_2 | latest_age_p50_min | latest_age_p95_min |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            "| {group} | {label} | {n} | {unique} | {total} | {coverage} | {mean_error} | {mae} | {p50} | {p95} | {within_1} | {within_2} | {age50} | {age95} |".format(
                group=row["group"],
                label=row["label"],
                n=row["n_city_dates"],
                unique=row["unique_city_dates"],
                total=row["total_wu_city_dates"],
                coverage=_format_value(row["coverage_vs_wu"]),
                mean_error=_format_value(row["mean_error"]),
                mae=_format_value(row["mean_abs_error"]),
                p50=_format_value(row["p50_abs_error"]),
                p95=_format_value(row["p95_abs_error"]),
                within_1=_format_value(row["within_1"]),
                within_2=_format_value(row["within_2"]),
                age50=_format_value(row["latest_age_p50_min"]),
                age95=_format_value(row["latest_age_p95_min"]),
            )
        )
    lines.append("")
    return "\n".join(lines)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report D0 observation source quality vs WU daily")
    parser.add_argument("--days", type=int, default=60, help="Largest window in days")
    parser.add_argument("--format", choices=("json", "md"), default="md")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--as-of", help="UTC ISO timestamp for deterministic runs")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    windows = tuple(window for window in (7, 15, 30, 60) if window <= args.days)
    if args.days not in windows:
        windows = tuple(sorted(set(windows + (args.days,))))
    conn = get_conn("weather")
    try:
        report = build_observation_source_quality_report(
            conn,
            as_of=_as_utc(args.as_of),
            windows=windows,
        )
    finally:
        conn.close()
    content = (
        json.dumps(report, indent=2, sort_keys=True) + "\n"
        if args.format == "json"
        else format_markdown(report)
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(content, encoding="utf-8")
    else:
        print(content, end="" if content.endswith("\n") else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
