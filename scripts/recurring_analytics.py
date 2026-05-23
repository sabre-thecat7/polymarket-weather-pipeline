from __future__ import annotations

import json
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class RecurringReport:
    name: str
    cadence: str
    command: list[str]
    output_format: str
    purpose: str


REPORTS: tuple[RecurringReport, ...] = (
    RecurringReport(
        name="d0_xgb_live_2h",
        cadence="event",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_running_max_metrics",
            "--mode",
            "live",
            "--hours",
            "2",
            "--json",
        ],
        output_format="json",
        purpose="D0 XGB rollout order-health check.",
    ),
    RecurringReport(
        name="d0_xgb_live_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_running_max_metrics",
            "--mode",
            "live",
            "--hours",
            "24",
            "--json",
        ],
        output_format="json",
        purpose="D0 XGB live PF, rejects, source, side, edge, and order-health review.",
    ),
    RecurringReport(
        name="d0_xgb_concentration_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_concentration",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="D0 XGB city/side concentration, open MTM, and analysis-only guard benchmark.",
    ),
    RecurringReport(
        name="d1_yes_lotto_live_24h",
        cadence="event",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d1_yes_lotto_metrics",
            "--mode",
            "live",
            "--hours",
            "24",
        ],
        output_format="md",
        purpose=(
            "On-demand D1 YES lotto live audit while live BUYs are paused; "
            "checks any remaining live fills, cancels, PF, and fill quality."
        ),
    ),
    RecurringReport(
        name="d1_yes_lotto_shadow_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d1_yes_lotto_metrics",
            "--mode",
            "dry",
            "--hours",
            "24",
        ],
        output_format="md",
        purpose=(
            "D1 YES lotto dry/shadow PF/PnL, source split, fill simulation, "
            "and city concentration while live BUYs are paused."
        ),
    ),
    RecurringReport(
        name="live_bankroll_order_state",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_live_bankroll_state",
            "--hours",
            "24",
            "--json",
        ],
        output_format="json",
        purpose="Live bankroll basis, drawdown multiplier, and D0 XGB order-state blockers.",
    ),
    RecurringReport(
        name="execution_validate_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.validate_v2_execution",
            "--hours",
            "24",
        ],
        output_format="txt",
        purpose="Live execution, reject, dry/live gap, and XGB coverage validation.",
    ),
    RecurringReport(
        name="wallet_intelligence_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.build_wallet_intelligence_report",
            "--lookback-days",
            "7",
            "--no-write",
        ],
        output_format="md",
        purpose="Daily wallet intelligence research report without direct routing impact.",
    ),
    RecurringReport(
        name="no_gate_analytics",
        cadence="weekly",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.build_no_gate_analytics",
            "--window",
            "tightened_gates",
        ],
        output_format="md",
        purpose="NO gate policy, D1/D2 NO performance, and rejected-policy replay.",
    ),
    RecurringReport(
        name="xgb_ols_weekly",
        cadence="weekly",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.analyze_xgb_ols_definitive",
            "--min-market-date",
            "2026-04-07",
            "--leads",
            "D-0,D-1,D-2",
            "--shadow-hours",
            "168",
        ],
        output_format="md",
        purpose="All-lead OLS/XGB matched-key, additive, calibration, and PF review.",
    ),
)


def reports_for_cadence(cadence: str) -> list[RecurringReport]:
    return [report for report in REPORTS if report.cadence == cadence]


def timestamped_output_path(root: Path, report: RecurringReport, *, stamp: str) -> Path:
    return root / report.cadence / report.name / f"{stamp}.{report.output_format}"


def latest_path_for(root: Path, report: RecurringReport) -> Path:
    return root / "latest" / f"{report.name}.{report.output_format}"


@dataclass(frozen=True)
class RunResult:
    name: str
    cadence: str
    command: list[str]
    returncode: int
    output_path: str
    latest_path: str
    duration_s: float
    status: str
    stderr: str


def write_outputs(
    root: Path,
    report: RecurringReport,
    *,
    stamp: str,
    content: str,
    promote_latest: bool = True,
) -> tuple[Path, Path]:
    output_path = timestamped_output_path(root, report, stamp=stamp)
    latest_path = latest_path_for(root, report)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    if promote_latest:
        latest_path.parent.mkdir(parents=True, exist_ok=True)
        latest_path.write_text(content, encoding="utf-8")
    return output_path, latest_path


def write_manifest_entry(
    manifest_path: Path,
    result: RunResult,
    *,
    stamp: str,
    git_sha: str,
) -> Path:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(result)
    payload["stamp"] = stamp
    payload["git_sha"] = git_sha
    with manifest_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")
    return manifest_path


def run_report(report: RecurringReport, *, root: Path, stamp: str) -> RunResult:
    started = time.monotonic()
    completed = subprocess.run(report.command, text=True, capture_output=True, check=False)
    duration_s = round(time.monotonic() - started, 3)
    content = completed.stdout
    if completed.returncode != 0 and completed.stderr:
        content = content + ("\n" if content else "") + completed.stderr
    output_path, latest_path = write_outputs(
        root,
        report,
        stamp=stamp,
        content=content,
        promote_latest=completed.returncode == 0,
    )
    return RunResult(
        name=report.name,
        cadence=report.cadence,
        command=report.command,
        returncode=completed.returncode,
        output_path=str(output_path),
        latest_path=str(latest_path),
        duration_s=duration_s,
        status="ok" if completed.returncode == 0 else "failed",
        stderr=completed.stderr,
    )
