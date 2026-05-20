"""Story 16 trainer dry-run validation.

Runs the real V2 train_city() path with in-memory Redis/event bus stubs and
monkey-patched BayesianTempModel.save_state() so no model state is persisted.
Produces CSV + Markdown artifacts under reports/ for rollout sign-off.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config as app_config  # noqa: E402
from models.bayesian_temp import BayesianTempModel  # noqa: E402
from v2 import config as v2cfg  # noqa: E402
from v2.model_trainer import train_city  # noqa: E402


@dataclass
class DryRunResult:
    rows: list[dict]
    reason_counts: Counter
    warning_counts: Counter
    elapsed_seconds: float
    event_count: int


class InMemoryRedis:
    def __init__(self) -> None:
        self.data: dict[str, dict[str, str]] = {}

    async def hset(self, key: str, mapping: dict[str, str]) -> int:
        self.data.setdefault(key, {}).update(mapping)
        return len(mapping)


class InMemoryBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def publish(self, stream: str, data: dict) -> str:
        self.events.append((stream, dict(data)))
        return str(len(self.events))


def _scope_cities(scope: str) -> list[str]:
    if scope == "intl":
        return [
            city
            for city, cfg in app_config.CITIES.items()
            if cfg.get("temperature_unit") == "celsius"
        ]
    if scope == "us":
        return [
            city
            for city, cfg in app_config.CITIES.items()
            if cfg.get("temperature_unit") != "celsius"
        ]
    return list(app_config.CITIES.keys())


async def run_dry_validation(cities: list[str]) -> DryRunResult:
    fake_redis = InMemoryRedis()
    fake_bus = InMemoryBus()
    rows: list[dict] = []

    original_save_state = BayesianTempModel.save_state
    BayesianTempModel.save_state = lambda self: None

    started = time.monotonic()
    try:
        for idx, city in enumerate(cities, start=1):
            publish_ok = await train_city(fake_redis, fake_bus, city)
            audit_key = v2cfg.KEY_MODEL_AUDIT.format(city=city)
            payload = fake_redis.data.get(audit_key, {})

            audit: dict = {}
            if payload.get("audit_json"):
                try:
                    audit = json.loads(payload["audit_json"])
                except Exception:
                    audit = {}

            metrics = audit.get("metrics", {}) if isinstance(audit, dict) else {}
            reasons = audit.get("reasons", []) if isinstance(audit, dict) else []
            warnings = audit.get("warnings", []) if isinstance(audit, dict) else []

            row = {
                "city": city,
                "publish_ok": bool(publish_ok),
                "status": payload.get("status", ""),
                "legacy_would_block": bool(metrics.get("legacy_negative_weight_count_exceeded")),
                "worst_weight": metrics.get("worst_weight"),
                "worst_weight_dispatched": metrics.get("worst_weight_dispatched"),
                "worst_weight_shadow": metrics.get("worst_weight_shadow"),
                "negative_weights": metrics.get("negative_weights"),
                "negative_ratio_dispatched_pct": metrics.get("negative_ratio_dispatched_pct"),
                "negative_sum_abs_dispatched": metrics.get("negative_sum_abs_dispatched"),
                "negative_ratio_shadow_pct": metrics.get("negative_ratio_shadow_pct"),
                "negative_sum_abs_shadow": metrics.get("negative_sum_abs_shadow"),
                "panel_gap_p95": metrics.get("panel_gap_p95"),
                "panel_gap_over_block_pct": metrics.get("panel_gap_over_block_pct"),
                "reasons": ";".join(reasons) if reasons else "",
                "warnings": ";".join(warnings) if warnings else "",
            }
            rows.append(row)

            print(
                f"[{idx:02d}/{len(cities)}] {city:<14} "
                f"{'PASS' if publish_ok else 'BLOCK'} "
                f"status={row['status'] or 'unknown'} "
                f"reasons={row['reasons'] or '-'} "
                f"warnings={row['warnings'] or '-'}"
            )

    finally:
        BayesianTempModel.save_state = original_save_state

    reason_counts: Counter = Counter()
    warning_counts: Counter = Counter()
    for row in rows:
        if not row["reasons"]:
            pass
        else:
            for reason in row["reasons"].split(";"):
                reason_counts[reason] += 1
        if row["warnings"]:
            for warning in row["warnings"].split(";"):
                warning_counts[warning] += 1

    return DryRunResult(
        rows=rows,
        reason_counts=reason_counts,
        warning_counts=warning_counts,
        elapsed_seconds=time.monotonic() - started,
        event_count=len(fake_bus.events),
    )


def write_reports(result: DryRunResult, scope: str, report_prefix: str) -> tuple[Path, Path]:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base = Path("reports") / f"{report_prefix}_{scope}_{ts}"
    csv_path = base.with_suffix(".csv")
    md_path = base.with_suffix(".md")

    csv_fields = [
        "city",
        "publish_ok",
        "status",
        "legacy_would_block",
        "worst_weight",
        "worst_weight_dispatched",
        "worst_weight_shadow",
        "negative_weights",
        "negative_ratio_dispatched_pct",
        "negative_sum_abs_dispatched",
        "negative_ratio_shadow_pct",
        "negative_sum_abs_shadow",
        "panel_gap_p95",
        "panel_gap_over_block_pct",
        "reasons",
        "warnings",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields)
        writer.writeheader()
        writer.writerows(result.rows)

    passed = sum(1 for row in result.rows if row["publish_ok"])
    blocked = len(result.rows) - passed
    legacy_blocked = sum(1 for row in result.rows if row["legacy_would_block"])

    blocked_rows = [row for row in result.rows if not row["publish_ok"]]
    warning_rows = [row for row in result.rows if row["warnings"]]
    flipped_to_pass = [
        row for row in result.rows if row["publish_ok"] and row["legacy_would_block"]
    ]
    top_gap = sorted(
        [row for row in result.rows if row["panel_gap_p95"] is not None],
        key=lambda row: float(row["panel_gap_p95"]),
        reverse=True,
    )[:10]

    with md_path.open("w", encoding="utf-8") as f:
        f.write("# Story 20 Magnitude-Aware Trainer Dry-Run Validation\n\n")
        f.write(f"- Timestamp (UTC): {datetime.now(timezone.utc).isoformat()}\\n")
        f.write(f"- Scope: {scope}\\n")
        f.write(f"- Cities evaluated: {len(result.rows)}\\n")
        f.write(f"- Publish pass: {passed}\\n")
        f.write(f"- Publish blocked: {blocked}\\n")
        f.write(f"- Legacy count gate would block: {legacy_blocked}\\n")
        f.write(f"- Model refit events emitted: {result.event_count}\\n")
        f.write(f"- Elapsed seconds: {result.elapsed_seconds:.1f}\\n")

        f.write("\n## Block reasons\n")
        if result.reason_counts:
            for reason, count in sorted(result.reason_counts.items(), key=lambda x: (-x[1], x[0])):
                f.write(f"- {reason}: {count}\\n")
        else:
            f.write("- none\\n")

        f.write("\n## Warning reasons\n")
        if result.warning_counts:
            for warning, count in sorted(
                result.warning_counts.items(), key=lambda x: (-x[1], x[0])
            ):
                f.write(f"- {warning}: {count}\\n")
        else:
            f.write("- none\\n")

        f.write("\n## Legacy count-gate flips to PASS\n")
        if flipped_to_pass:
            for row in flipped_to_pass:
                f.write(
                    f"- {row['city']}: worst_weight_d0d1={row['worst_weight_dispatched']}, "
                    f"neg_ratio_d0d1={row['negative_ratio_dispatched_pct']}, "
                    f"neg_abs_d0d1={row['negative_sum_abs_dispatched']}, "
                    f"warnings={row['warnings'] or '-'}\\n"
                )
        else:
            f.write("- none\\n")

        f.write("\n## Blocked cities\n")
        if blocked_rows:
            for row in blocked_rows:
                f.write(
                    f"- {row['city']}: status={row['status']}, reasons={row['reasons'] or '-'}, "
                    f"worst_weight_d0d1={row['worst_weight_dispatched']}, "
                    f"neg_ratio_d0d1={row['negative_ratio_dispatched_pct']}, "
                    f"neg_abs_d0d1={row['negative_sum_abs_dispatched']}, "
                    f"panel_gap_p95={row['panel_gap_p95']}, "
                    f"panel_gap_over_block_pct={row['panel_gap_over_block_pct']}, "
                    f"warnings={row['warnings'] or '-'}\\n"
                )
        else:
            f.write("- none\\n")

        f.write("\n## Warning-only shadow cities\n")
        if warning_rows:
            for row in warning_rows:
                f.write(
                    f"- {row['city']}: warnings={row['warnings']}, "
                    f"worst_weight_shadow={row['worst_weight_shadow']}, "
                    f"neg_ratio_shadow={row['negative_ratio_shadow_pct']}, "
                    f"neg_abs_shadow={row['negative_sum_abs_shadow']}\\n"
                )
        else:
            f.write("- none\\n")

        f.write("\n## Highest panel_gap_p95\n")
        for row in top_gap:
            f.write(
                f"- {row['city']}: panel_gap_p95={row['panel_gap_p95']}, "
                f"publish_ok={row['publish_ok']}, reasons={row['reasons'] or '-'}, "
                f"warnings={row['warnings'] or '-'}\\n"
            )

    return csv_path, md_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Story 16 trainer dry-run validation")
    parser.add_argument(
        "--scope",
        choices=["intl", "us", "all"],
        default="intl",
        help="City scope for the dry run (default: intl)",
    )
    parser.add_argument(
        "--city",
        action="append",
        default=[],
        help="Optional explicit city override; can be passed multiple times",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional limit on number of cities after scope filtering",
    )
    parser.add_argument(
        "--report-prefix",
        default="story16_trainer_dry_run",
        help="Prefix for generated report filenames",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.city:
        unknown = [city for city in args.city if city not in app_config.CITIES]
        if unknown:
            print(f"ERROR: unknown cities: {', '.join(unknown)}")
            return 2
        cities = args.city
    else:
        cities = _scope_cities(args.scope)

    if args.limit > 0:
        cities = cities[: args.limit]

    if not cities:
        print("ERROR: no cities selected")
        return 2

    print(f"Running Story 16 dry-run on {len(cities)} cities (scope={args.scope})")
    result = asyncio.run(run_dry_validation(cities))

    csv_path, md_path = write_reports(result, args.scope, args.report_prefix)

    passed = sum(1 for row in result.rows if row["publish_ok"])
    blocked = len(result.rows) - passed

    print("\n=== SUMMARY ===")
    print(f"Cities: {len(result.rows)}")
    print(f"Publish pass: {passed}")
    print(f"Publish blocked: {blocked}")
    print(f"Reason counts: {dict(result.reason_counts)}")
    print(f"Model refit events emitted: {result.event_count}")
    print(f"Elapsed seconds: {result.elapsed_seconds:.1f}")
    print(f"CSV: {csv_path}")
    print(f"MD: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
