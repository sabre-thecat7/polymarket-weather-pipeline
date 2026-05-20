from __future__ import annotations

import argparse
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from scripts.recurring_analytics import (
    REPORTS,
    reports_for_cadence,
    run_report,
    write_manifest_entry,
)


def _git_sha() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        text=True,
        capture_output=True,
        check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else "unknown"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run canonical recurring analytics bundles.")
    parser.add_argument("--cadence", choices=["event", "daily", "weekly", "monthly"])
    parser.add_argument("--name", action="append", default=[])
    parser.add_argument("--output-root", default="reports/recurring")
    parser.add_argument("--stamp")
    parser.add_argument("--list", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list:
        for report in REPORTS:
            print(f"{report.cadence}\t{report.name}\t{' '.join(report.command)}")
        return 0

    selected = reports_for_cadence(args.cadence) if args.cadence else list(REPORTS)
    if args.name:
        wanted = set(args.name)
        selected = [report for report in selected if report.name in wanted]

    if not selected:
        print("No recurring analytics reports matched the requested filters.")
        return 1

    stamp = args.stamp or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    output_root = Path(args.output_root)
    manifest_path = output_root / "index.jsonl"
    git_sha = _git_sha()
    worst = 0
    for report in selected:
        result = run_report(report, root=output_root, stamp=stamp)
        write_manifest_entry(manifest_path, result, stamp=stamp, git_sha=git_sha)
        print(f"{result.status.upper()}\t{report.name}\t{result.output_path}")
        worst = max(worst, result.returncode)
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
