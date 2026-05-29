from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import redis

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2 import config as v2cfg  # noqa: E402
from v2.observation_sources import normalize_observation_source  # noqa: E402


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


def bucket_age(age_min: float | None) -> str:
    if age_min is None:
        return "unknown"
    if age_min < 0:
        return "invalid_future"
    if age_min <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"
    return "stale_gt_15m"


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


def summarize_redis_obs(rows: list[dict[str, Any]], *, alert_pct: float | None = None) -> dict:
    alert_pct = v2cfg.V2_D0_SOURCE_STALE_ALERT_PCT if alert_pct is None else alert_pct
    enriched_rows = []
    source_counts = Counter()
    age_bucket_counts = Counter()
    source_issue_counts = Counter()
    unhealthy = 0
    for row in rows:
        enriched = dict(row)
        source = normalize_observation_source(enriched.get("observed_max_source")) or "unknown"
        age_bucket = bucket_age(enriched.get("observed_max_age_min"))
        issue = source_issue(enriched)
        enriched["observed_max_source_normalized"] = source
        enriched["source_issue"] = issue
        source_counts[source] += 1
        age_bucket_counts[age_bucket] += 1
        if issue:
            source_issue_counts[issue] += 1
        if age_bucket != "fresh_le_15m" or issue:
            unhealthy += 1
        enriched_rows.append(enriched)
    total = len(rows)
    stale = age_bucket_counts["stale_gt_15m"]
    stale_pct = (stale / total) if total else 0.0
    unhealthy_pct = (unhealthy / total) if total else 0.0
    return {
        "total_cities": total,
        "source_counts": dict(source_counts),
        "age_bucket_counts": dict(age_bucket_counts),
        "source_issue_counts": dict(source_issue_counts),
        "stale_pct": stale_pct,
        "unhealthy_pct": unhealthy_pct,
        "alert": unhealthy_pct > alert_pct,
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


def load_redis_obs(redis_url: str) -> list[dict[str, Any]]:
    client = redis.Redis.from_url(redis_url, decode_responses=True)
    now = datetime.now(timezone.utc)
    rows: list[dict[str, Any]] = []
    for city in sorted(v2cfg.ROOT_CITIES):
        key = v2cfg.KEY_OBS.format(city=city)
        data = client.hgetall(key)
        latest_time = _parse_time(data.get("latest_time"))
        age_min = age_from_latest_time(data.get("latest_time"), now=now)
        rows.append(
            {
                "city": city,
                "latest_source": data.get("latest_source"),
                "observed_max_source": data.get("observed_max_source"),
                "latest_time_utc": latest_time.isoformat() if latest_time else None,
                "observed_max_age_min": None if age_min is None else round(age_min, 2),
                "fresh_le_15m": (
                    age_min is not None and age_min <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN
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
        f"- Stale >{v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:g}m pct: {summary['stale_pct']:.1%}",
        f"- Unhealthy source pct: {summary['unhealthy_pct']:.1%}",
        f"- Alert: {summary['alert']}",
        "",
        f"| City | Source | Latest source | Age min | Fresh <={v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:g}m | Source issue |",
        "|---|---|---|---:|---:|---|",
    ]
    for row in summary["rows"]:
        lines.append(
            "| {city} | {source} | {latest_source} | {age} | {fresh} | {issue} |".format(
                city=row["city"],
                source=row.get("observed_max_source_normalized") or "unknown",
                latest_source=normalize_observation_source(row.get("latest_source")) or "unknown",
                age="" if row.get("observed_max_age_min") is None else row["observed_max_age_min"],
                fresh=row.get("fresh_le_15m"),
                issue=row.get("source_issue") or "",
            )
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = summarize_redis_obs(load_redis_obs(args.redis_url))
    if args.format == "json":
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(render_md(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
