from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import redis

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config as app_cfg  # noqa: E402
from db_router import get_conn as get_tier_conn  # noqa: E402
from v2 import config as v2cfg  # noqa: E402
from v2.observation_sources import (  # noqa: E402
    normalize_observation_source,
    observation_source_rank,
)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def bucket_age(age_min: float | None) -> str:
    parsed_age = _safe_float(age_min)
    if parsed_age is None:
        return "unknown"
    if parsed_age < 0:
        return "invalid_future"
    if parsed_age <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"
    if parsed_age <= 30.0:
        return "near_fresh_15_30m"
    return "stale_gt_30m"


def bucket_source_age(source: str | None, age_min: float | None) -> str:
    parsed_age = _safe_float(age_min)
    if parsed_age is None:
        return "unknown"
    if parsed_age < 0:
        return "invalid_future"
    if parsed_age <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"

    normalized_source = normalize_observation_source(source)
    source_limit = v2cfg.d0_xgb_live_source_age_limit_min(normalized_source)
    if (
        normalized_source == "metar"
        and parsed_age <= source_limit
        and source_limit > v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN
    ):
        return "metar_live_15_20m"
    if parsed_age <= 30.0:
        return "near_fresh_15_30m"
    return "stale_gt_30m"


def _is_live_source_age(source: str | None, age_min: Any) -> bool:
    normalized_source = normalize_observation_source(source)
    parsed_age = _safe_float(age_min)
    if normalized_source not in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES or parsed_age is None:
        return False
    return 0 <= parsed_age <= v2cfg.d0_xgb_live_source_age_limit_min(normalized_source)


def source_issue(row: dict[str, Any]) -> str | None:
    raw_observed_source = row.get("observed_max_source")
    raw_latest_source = row.get("latest_source")
    observed_source = normalize_observation_source(row.get("observed_max_source"))
    latest_source = normalize_observation_source(row.get("latest_source"))
    if bool(raw_observed_source) != bool(raw_latest_source) or latest_source != observed_source:
        return "latest_source_mismatch"
    return v2cfg.live_d0_xgb_observed_source_reject_reason(
        row.get("observed_max_source"),
        row.get("observed_max_age_min"),
    )


def summarize_redis_obs(
    rows: list[dict[str, Any]],
    *,
    alert_pct: float | None = None,
    collector_status: dict[str, dict[str, str]] | None = None,
) -> dict:
    alert_pct = v2cfg.V2_D0_SOURCE_STALE_ALERT_PCT if alert_pct is None else alert_pct
    collector_status = collector_status or {}
    enriched_rows = []
    source_counts = Counter()
    age_bucket_counts = Counter()
    source_issue_counts = Counter()
    db_lookup_error_counts = Counter()
    redis_stale_but_db_fresh_rows = []
    shadow_30m_candidate_rows = []
    unhealthy = 0
    for row in rows:
        enriched = dict(row)
        source = normalize_observation_source(enriched.get("observed_max_source")) or "unknown"
        age_bucket = bucket_source_age(source, enriched.get("observed_max_age_min"))
        issue = source_issue(enriched)
        db_lookup_error = str(enriched.get("db_lookup_error") or "").strip()
        db_best_source = normalize_observation_source(enriched.get("db_best_fresh_source"))
        db_best_age = _safe_float(enriched.get("db_best_fresh_age_min"))
        redis_age = _safe_float(enriched.get("observed_max_age_min"))
        redis_is_stale = not _is_live_source_age(source, redis_age)
        db_is_fresh = _is_live_source_age(db_best_source, db_best_age)
        if redis_is_stale and db_is_fresh:
            redis_stale_but_db_fresh_rows.append(
                {
                    "city": enriched.get("city"),
                    "redis_source": source,
                    "redis_age_min": enriched.get("observed_max_age_min"),
                    "db_best_fresh_source": db_best_source,
                    "db_best_fresh_age_min": enriched.get("db_best_fresh_age_min"),
                    "db_best_fresh_latest_time_utc": enriched.get("db_best_fresh_latest_time_utc"),
                }
            )
        shadow_30m_candidate = (
            source in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES
            and redis_age is not None
            and redis_age > v2cfg.d0_xgb_live_source_age_limit_min(source)
            and redis_age <= 30.0
        )
        if shadow_30m_candidate:
            shadow_30m_candidate_rows.append(
                {
                    "city": enriched.get("city"),
                    "observed_max_source": source,
                    "observed_max_age_min": enriched.get("observed_max_age_min"),
                }
            )
        enriched["observed_max_source_normalized"] = source
        enriched["source_live_eligible"] = _is_live_source_age(
            source,
            enriched.get("observed_max_age_min"),
        )
        enriched["source_issue"] = issue
        source_counts[source] += 1
        age_bucket_counts[age_bucket] += 1
        if issue:
            source_issue_counts[issue] += 1
        if db_lookup_error:
            db_lookup_error_counts[db_lookup_error] += 1
        if not enriched["source_live_eligible"] or issue or db_lookup_error:
            unhealthy += 1
        enriched_rows.append(enriched)
    total = len(rows)
    stale = age_bucket_counts["near_fresh_15_30m"] + age_bucket_counts["stale_gt_30m"]
    stale_pct = (stale / total) if total else 0.0
    unhealthy_pct = (unhealthy / total) if total else 0.0
    db_lookup_error_count = sum(db_lookup_error_counts.values())
    metar_15_30m_count = sum(
        1
        for row in enriched_rows
        if row["observed_max_source_normalized"] == "metar"
        and _safe_float(row.get("observed_max_age_min")) is not None
        and v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN
        < _safe_float(row.get("observed_max_age_min"))
        <= 30.0
    )
    metar_20_30m_shadow_count = sum(
        1 for row in shadow_30m_candidate_rows if row["observed_max_source"] == "metar"
    )
    return {
        "total_cities": total,
        "source_counts": dict(source_counts),
        "age_bucket_counts": dict(age_bucket_counts),
        "source_issue_counts": dict(source_issue_counts),
        "db_lookup_error_counts": dict(db_lookup_error_counts),
        "db_lookup_error_count": db_lookup_error_count,
        "stale_pct": stale_pct,
        "unhealthy_pct": unhealthy_pct,
        "alert": unhealthy_pct > alert_pct or db_lookup_error_count > 0,
        "redis_stale_but_db_fresh_count": len(redis_stale_but_db_fresh_rows),
        "redis_stale_but_db_fresh_rows": redis_stale_but_db_fresh_rows,
        "shadow_30m_candidate_count": len(shadow_30m_candidate_rows),
        "shadow_30m_candidate_rows": shadow_30m_candidate_rows,
        "metar_15_30m_count": metar_15_30m_count,
        "metar_20_30m_shadow_count": metar_20_30m_shadow_count,
        "metar_15_20m_live_count": age_bucket_counts["metar_live_15_20m"],
        "iem_asos_15_30m_count": sum(
            1 for row in shadow_30m_candidate_rows if row["observed_max_source"] == "iem_asos"
        ),
        "collector_status": collector_status,
        "rows": enriched_rows,
    }


def age_from_latest_time(value: str | None, *, now: datetime | None = None) -> float | None:
    latest_time = _parse_time(value)
    if latest_time is None:
        return None
    now = now or datetime.now(timezone.utc)
    age_min = (now - latest_time).total_seconds() / 60.0
    if not math.isfinite(age_min) or age_min < 0:
        return None
    return age_min


def load_db_fresh_sources(now: datetime | None = None) -> dict[str, dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=2)
    conn = get_tier_conn("weather")
    conn.row_factory = sqlite3.Row
    out: dict[str, dict[str, Any]] = {}
    try:
        for city in sorted(v2cfg.ROOT_CITIES):
            city_cfg = app_cfg.CITIES.get(city, {})
            stations = set()
            primary_station = city_cfg.get("primary_station")
            if primary_station:
                stations.add(str(primary_station))
            for station in city_cfg.get("stations") or {}:
                stations.add(str(station))
            if not stations:
                continue

            placeholders = ",".join("?" for _ in stations)
            rows = conn.execute(
                f"""
                SELECT station, obs_time, source
                FROM station_obs_hourly
                WHERE station IN ({placeholders})
                  AND obs_time >= ?
                ORDER BY obs_time DESC
                """,
                [*sorted(stations), cutoff.strftime("%Y-%m-%d %H:%M:%S")],
            ).fetchall()

            best = None
            for row in rows:
                source = normalize_observation_source(row["source"])
                if source not in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES:
                    continue
                latest_dt = _parse_time(row["obs_time"])
                if latest_dt is None:
                    continue
                age = age_from_latest_time(row["obs_time"], now=now)
                if not _is_live_source_age(source, age):
                    continue
                candidate = {
                    "db_best_fresh_source": source,
                    "db_best_fresh_age_min": round(age, 2),
                    "db_best_fresh_latest_time_utc": latest_dt.isoformat(),
                }
                if best is None:
                    best = candidate
                    continue
                best_source = normalize_observation_source(best["db_best_fresh_source"])
                if observation_source_rank(source) < observation_source_rank(best_source):
                    best = candidate
            if best:
                out[city] = best
    finally:
        conn.close()
    return out


def _decode_redis_hash(raw: dict[Any, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in raw.items():
        decoded_key = key.decode() if isinstance(key, bytes) else str(key)
        decoded_value = value.decode() if isinstance(value, bytes) else str(value)
        out[decoded_key] = decoded_value
    return out


def load_collector_status(redis_url: str) -> dict[str, dict[str, str]]:
    client = redis.Redis.from_url(redis_url, decode_responses=True)
    return {
        "metar_fast": _decode_redis_hash(
            client.hgetall("pm:d0_source_collector_status:metar_fast")
        ),
        "iem_batch": _decode_redis_hash(client.hgetall("pm:d0_source_collector_status:iem_batch")),
    }


def load_redis_obs(redis_url: str) -> list[dict[str, Any]]:
    client = redis.Redis.from_url(redis_url, decode_responses=True)
    now = datetime.now(timezone.utc)
    db_lookup_error = None
    try:
        db_fresh_sources = load_db_fresh_sources(now)
    except sqlite3.Error as exc:
        db_fresh_sources = {}
        db_lookup_error = f"{type(exc).__name__}: {exc}"
    rows: list[dict[str, Any]] = []
    for city in sorted(v2cfg.ROOT_CITIES):
        key = v2cfg.KEY_OBS.format(city=city)
        data = client.hgetall(key)
        latest_time = _parse_time(data.get("latest_time"))
        age_min = age_from_latest_time(data.get("latest_time"), now=now)
        db_fresh = db_fresh_sources.get(city, {})
        rows.append(
            {
                "city": city,
                "latest_source": data.get("latest_source"),
                "observed_max_source": data.get("observed_max_source"),
                "latest_time_utc": latest_time.isoformat() if latest_time else None,
                "observed_max_age_min": None if age_min is None else round(age_min, 2),
                "db_best_fresh_source": db_fresh.get("db_best_fresh_source"),
                "db_best_fresh_age_min": db_fresh.get("db_best_fresh_age_min"),
                "db_best_fresh_latest_time_utc": db_fresh.get("db_best_fresh_latest_time_utc"),
                "db_lookup_error": db_lookup_error,
                "fresh_le_15m": (
                    age_min is not None and age_min <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN
                ),
                "source_live_eligible": _is_live_source_age(
                    data.get("observed_max_source"),
                    age_min,
                ),
            }
        )
    return rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report D0 observed-source freshness from Redis.")
    parser.add_argument("--redis-url", default=v2cfg.REDIS_URL)
    parser.add_argument("--format", choices=["json", "md"], default="json")
    return parser.parse_args(argv)


def render_md(summary: dict[str, Any]) -> str:
    lines = [
        "# D0 Source Freshness",
        "",
        f"- Total cities: {summary['total_cities']}",
        f"- Source-policy stale pct: {summary['stale_pct']:.1%}",
        f"- Unhealthy source pct: {summary['unhealthy_pct']:.1%}",
        f"- Alert: {summary['alert']}",
        f"- Redis stale but DB fresh count: {summary['redis_stale_but_db_fresh_count']}",
        f"- Shadow <=30m candidate count: {summary.get('shadow_30m_candidate_count', 0)}",
        f"- METAR live 15-20m count: {summary.get('metar_15_20m_live_count', 0)}",
        f"- METAR 15-30m total count: {summary.get('metar_15_30m_count', 0)}",
        f"- METAR shadow >20-30m count: {summary.get('metar_20_30m_shadow_count', 0)}",
        f"- IEM ASOS 15-30m count: {summary.get('iem_asos_15_30m_count', 0)}",
        f"- DB lookup error count: {summary.get('db_lookup_error_count', 0)}",
        "",
        "| City | Source | Latest source | Age min | Live source fresh | Source issue |",
        "|---|---|---|---:|---:|---|",
    ]
    for row in summary["rows"]:
        lines.append(
            "| {city} | {source} | {latest_source} | {age} | {fresh} | {issue} |".format(
                city=row["city"],
                source=row.get("observed_max_source_normalized") or "unknown",
                latest_source=normalize_observation_source(row.get("latest_source")) or "unknown",
                age="" if row.get("observed_max_age_min") is None else row["observed_max_age_min"],
                fresh=row.get("source_live_eligible"),
                issue=row.get("source_issue") or "",
            )
        )
    stale_rows = summary.get("redis_stale_but_db_fresh_rows", [])
    lines.extend(
        [
            "",
            "## Redis Stale But DB Fresh",
            "",
            "| City | Redis source | Redis age min | DB fresh source | DB fresh age min | DB fresh latest time |",
            "|---|---|---:|---|---:|---|",
        ]
    )
    if stale_rows:
        for row in stale_rows:
            lines.append(
                "| {city} | {redis_source} | {redis_age} | {db_source} | {db_age} | {db_time} |".format(
                    city=row["city"],
                    redis_source=row["redis_source"],
                    redis_age=row["redis_age_min"],
                    db_source=row["db_best_fresh_source"],
                    db_age=row["db_best_fresh_age_min"],
                    db_time=row["db_best_fresh_latest_time_utc"],
                )
            )
    else:
        lines.append("| None |  |  |  |  |  |")
    collector_status = summary.get("collector_status") or {}
    lines.extend(
        [
            "",
            "## Collector Status",
            "",
            "| Collector | Status | Last cycle UTC |",
            "|---|---|---|",
        ]
    )
    for collector in ("metar_fast", "iem_batch"):
        status = collector_status.get(collector) or {}
        lines.append(
            "| {collector} | {status} | {last_cycle} |".format(
                collector=collector,
                status=status.get("status") or "",
                last_cycle=status.get("last_cycle_ts_utc") or "",
            )
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rows = load_redis_obs(args.redis_url)
    summary = summarize_redis_obs(
        rows,
        collector_status=load_collector_status(args.redis_url),
    )
    if args.format == "json":
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(render_md(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
