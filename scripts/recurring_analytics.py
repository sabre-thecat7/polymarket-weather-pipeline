from __future__ import annotations

import json
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class CompanionOutput:
    name: str
    command: list[str]
    output_format: str


@dataclass(frozen=True)
class RecurringReport:
    name: str
    cadence: str
    command: list[str]
    output_format: str
    purpose: str
    companion_outputs: tuple[CompanionOutput, ...] = ()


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
        name="d0_source_freshness_2h",
        cadence="event",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_source_freshness",
            "--format",
            "json",
        ],
        output_format="json",
        purpose="Event-driven current D0 observed-source freshness snapshot.",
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
        name="d0_xgb_tp_vs_hold_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_tp_vs_hold",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose=(
            "D0 XGB fixed-harvest TP performance versus no-TP hold baseline by "
            "side, source, tier, edge, and city."
        ),
        companion_outputs=(
            CompanionOutput(
                name="d0_xgb_tp_vs_hold_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_xgb_tp_vs_hold",
                    "--mode",
                    "live",
                    "--hours",
                    "24",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
    ),
    RecurringReport(
        name="d0_xgb_wallet_strategy_layer_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_wallet_strategy_layer",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose=(
            "D0 XGB model-only versus wallet-pattern-confirmed strategy review; "
            "pattern learning, not copy trading."
        ),
        companion_outputs=(
            CompanionOutput(
                name="d0_xgb_wallet_strategy_layer_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_xgb_wallet_strategy_layer",
                    "--mode",
                    "live",
                    "--hours",
                    "24",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
    ),
    RecurringReport(
        name="strategy_performance_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_strategy_performance",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="Daily XGB D0 fixed-TP and OLS D1/D2 PnL/PF review.",
        companion_outputs=(
            CompanionOutput(
                name="strategy_performance_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_strategy_performance",
                    "--mode",
                    "live",
                    "--hours",
                    "24",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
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
        name="d0_xgb_strategy_router_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_strategy_router",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose=(
            "D0 XGB strategy-router realized and MTM PF/PnL by label, side, source, "
            "price tier, edge bucket, local hour, hours-to-peak, city, and TP state."
        ),
        companion_outputs=(
            CompanionOutput(
                name="d0_xgb_strategy_router_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_xgb_strategy_router",
                    "--mode",
                    "live",
                    "--hours",
                    "24",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
    ),
    RecurringReport(
        name="d0_xgb_timestamp_alignment_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_timestamp_alignment",
            "--days",
            "60",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="D0 XGB latest-key shadow vs linked signal-time vs live-fill source alignment.",
        companion_outputs=(
            CompanionOutput(
                name="d0_xgb_timestamp_alignment_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_xgb_timestamp_alignment",
                    "--days",
                    "60",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
    ),
    RecurringReport(
        name="d0_observation_source_quality_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_observation_source_quality",
            "--days",
            "60",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="D0 observation source quality versus WU daily settlement by city-local date.",
        companion_outputs=(
            CompanionOutput(
                name="d0_observation_source_quality_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_observation_source_quality",
                    "--days",
                    "60",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
    ),
    RecurringReport(
        name="d0_source_freshness_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_source_freshness",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="Daily current D0 source freshness/source mix/stale alert.",
        companion_outputs=(
            CompanionOutput(
                name="d0_source_freshness_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_source_freshness",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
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
        name="fee_spend_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_fee_spend",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="Daily read-only fee-spend review with CLOB maker/taker role classification.",
        companion_outputs=(
            CompanionOutput(
                name="fee_spend_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_fee_spend",
                    "--mode",
                    "live",
                    "--hours",
                    "24",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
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
    content = completed.stdout
    if completed.returncode != 0 and completed.stderr:
        content = content + ("\n" if content else "") + completed.stderr
    companion_results: list[tuple[CompanionOutput, subprocess.CompletedProcess[str], str]] = []
    if completed.returncode == 0:
        for companion in report.companion_outputs:
            companion_completed = subprocess.run(
                companion.command,
                text=True,
                capture_output=True,
                check=False,
            )
            companion_content = companion_completed.stdout
            if companion_completed.returncode != 0 and companion_completed.stderr:
                companion_content = (
                    companion_content
                    + ("\n" if companion_content else "")
                    + companion_completed.stderr
                )
            companion_results.append((companion, companion_completed, companion_content))
    returncode = max(
        (completed.returncode, *(result.returncode for _, result, _ in companion_results))
    )
    duration_s = round(time.monotonic() - started, 3)
    output_path, latest_path = write_outputs(
        root,
        report,
        stamp=stamp,
        content=content,
        promote_latest=returncode == 0,
    )
    for companion, companion_completed, companion_content in companion_results:
        companion_report = RecurringReport(
            name=companion.name,
            cadence=report.cadence,
            command=companion.command,
            output_format=companion.output_format,
            purpose=f"Companion output for {report.name}",
        )
        write_outputs(
            root,
            companion_report,
            stamp=stamp,
            content=companion_content,
            promote_latest=companion_completed.returncode == 0,
        )
    stderr_parts = [completed.stderr]
    stderr_parts.extend(
        f"{companion.name}: {result.stderr}"
        for companion, result, _ in companion_results
        if result.stderr
    )
    return RunResult(
        name=report.name,
        cadence=report.cadence,
        command=report.command,
        returncode=returncode,
        output_path=str(output_path),
        latest_path=str(latest_path),
        duration_s=duration_s,
        status="ok" if returncode == 0 else "failed",
        stderr="\n".join(part for part in stderr_parts if part),
    )
