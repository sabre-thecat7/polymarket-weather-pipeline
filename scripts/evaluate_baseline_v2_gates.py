"""Evaluate report-only baseline_v2 gates from WU OLS-vs-NWP benchmark CSVs."""

from __future__ import annotations

import argparse
import csv
import math
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
MIN_ROWS = 30
MIN_DATES = 6
MIN_PROFIT_FACTOR = 1.4


@dataclass(frozen=True)
class BenchmarkTables:
    stem: str
    source_overlap_rows: list[dict[str, str]]
    probability_rows: list[dict[str, str]]
    trade_rows: list[dict[str, str]]


@dataclass(frozen=True)
class GateResult:
    gate: str
    raw_evidence: str
    calibrated_evidence: str
    status: str
    action: str


@dataclass(frozen=True)
class ProbabilityResult:
    scope: str
    raw_evidence: str
    calibrated_evidence: str
    finding: str


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _display_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(ROOT))
    except ValueError:
        return str(path)


def latest_benchmark_stem(reports_dir: Path = REPORTS_DIR) -> str:
    reports = sorted(reports_dir.glob("ols_nwp_wu_benchmark_*_source_overlap.csv"))
    if not reports:
        raise FileNotFoundError(f"No WU source-overlap CSV reports found in {reports_dir}")
    return reports[-1].name.removesuffix("_source_overlap.csv")


def normalize_stem(value: str | None, reports_dir: Path = REPORTS_DIR) -> str:
    if value is None or value.strip() == "":
        return latest_benchmark_stem(reports_dir)
    stem = Path(value).stem
    for suffix in ("_source_overlap", "_probabilities", "_trades"):
        if stem.endswith(suffix):
            stem = stem.removesuffix(suffix)
    return stem


def load_benchmark_tables(stem: str, reports_dir: Path = REPORTS_DIR) -> BenchmarkTables:
    source_overlap_path = reports_dir / f"{stem}_source_overlap.csv"
    probability_path = reports_dir / f"{stem}_probabilities.csv"
    trades_path = reports_dir / f"{stem}_trades.csv"
    missing = [
        path for path in (source_overlap_path, probability_path, trades_path) if not path.exists()
    ]
    if missing:
        raise FileNotFoundError("Missing benchmark CSV(s): " + ", ".join(map(str, missing)))
    return BenchmarkTables(
        stem=stem,
        source_overlap_rows=_read_csv_rows(source_overlap_path),
        probability_rows=_read_csv_rows(probability_path),
        trade_rows=_read_csv_rows(trades_path),
    )


def _row_index(
    rows: Iterable[dict[str, str]], keys: tuple[str, ...]
) -> dict[tuple[str, ...], dict[str, str]]:
    return {tuple(row.get(key, "") for key in keys): row for row in rows}


def _as_int(value: str | None) -> int:
    if value is None or value == "":
        return 0
    return int(float(value))


def _as_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    if value == "inf":
        return math.inf
    return float(value)


def _fmt_money(value: str | float | None) -> str:
    parsed = _as_float(str(value)) if value is not None else None
    if parsed is None:
        return "n/a"
    return f"${parsed:+.2f}"


def _fmt_number(value: str | float | None, digits: int = 2) -> str:
    parsed = _as_float(str(value)) if value is not None else None
    if parsed is None:
        return "n/a"
    if math.isinf(parsed):
        return "inf"
    return f"{parsed:.{digits}f}"


def _fmt_pct(value: str | float | None) -> str:
    parsed = _as_float(str(value)) if value is not None else None
    if parsed is None:
        return "n/a"
    return f"{parsed * 100:.1f}%"


def _economic_pass(
    row: dict[str, str] | None,
    *,
    pnl_field: str,
    profit_factor_field: str,
    min_rows: int = MIN_ROWS,
    min_dates: int = MIN_DATES,
    min_profit_factor: float = MIN_PROFIT_FACTOR,
) -> bool:
    if row is None or row.get("gate") != "SEGMENT-GRADE":
        return False
    pnl = _as_float(row.get(pnl_field))
    profit_factor = _as_float(row.get(profit_factor_field))
    return (
        _as_int(row.get("n")) >= min_rows
        and _as_int(row.get("resolved_dates")) >= min_dates
        and pnl is not None
        and pnl > 0.0
        and profit_factor is not None
        and profit_factor >= min_profit_factor
    )


def _overlap_evidence(row: dict[str, str] | None) -> str:
    if row is None:
        return "missing"
    return (
        f"N={_as_int(row.get('n'))}, {_as_int(row.get('resolved_dates'))} dates, "
        f"P&L {_fmt_money(row.get('nwp_pnl'))}, PF {_fmt_number(row.get('nwp_profit_factor'))}"
    )


def _trade_evidence(row: dict[str, str] | None) -> str:
    if row is None:
        return "missing"
    return (
        f"N={_as_int(row.get('n'))}, {_as_int(row.get('resolved_dates'))} dates, "
        f"P&L {_fmt_money(row.get('pnl'))}, PF {_fmt_number(row.get('profit_factor'))}"
    )


def _probability_evidence(row: dict[str, str] | None) -> str:
    if row is None:
        return "missing"
    return (
        f"Brier {_fmt_number(row.get('brier'), 4)}, "
        f"log loss {_fmt_number(row.get('log_loss'), 4)}, gap {_fmt_pct(row.get('calibration_gap'))}"
    )


def _candidate_gate(
    *,
    gate: str,
    raw: dict[str, str] | None,
    calibrated: dict[str, str] | None,
    action_pass: str,
    action_fail: str,
) -> GateResult:
    raw_pass = _economic_pass(raw, pnl_field="nwp_pnl", profit_factor_field="nwp_profit_factor")
    calibrated_pass = _economic_pass(
        calibrated, pnl_field="nwp_pnl", profit_factor_field="nwp_profit_factor"
    )
    status = "PASS" if raw_pass and calibrated_pass else "FAIL"
    return GateResult(
        gate=gate,
        raw_evidence=_overlap_evidence(raw),
        calibrated_evidence=_overlap_evidence(calibrated),
        status=status,
        action=action_pass if status == "PASS" else action_fail,
    )


def _exclusion_gate(
    *,
    gate: str,
    raw: dict[str, str] | None,
    calibrated: dict[str, str] | None,
    row_type: str,
    action_exclude: str,
    action_watch: str,
) -> GateResult:
    if row_type == "trade":
        raw_pass = _economic_pass(raw, pnl_field="pnl", profit_factor_field="profit_factor")
        calibrated_pass = _economic_pass(
            calibrated, pnl_field="pnl", profit_factor_field="profit_factor"
        )
        raw_evidence = _trade_evidence(raw)
        calibrated_evidence = _trade_evidence(calibrated)
    else:
        raw_pass = _economic_pass(raw, pnl_field="nwp_pnl", profit_factor_field="nwp_profit_factor")
        calibrated_pass = _economic_pass(
            calibrated, pnl_field="nwp_pnl", profit_factor_field="nwp_profit_factor"
        )
        raw_evidence = _overlap_evidence(raw)
        calibrated_evidence = _overlap_evidence(calibrated)
    status = "EXCLUDE" if not (raw_pass and calibrated_pass) else "WATCH"
    return GateResult(
        gate=gate,
        raw_evidence=raw_evidence,
        calibrated_evidence=calibrated_evidence,
        status=status,
        action=action_exclude if status == "EXCLUDE" else action_watch,
    )


def evaluate_gate_results(tables: BenchmarkTables) -> tuple[list[GateResult], list[GateResult]]:
    overlap = _row_index(
        tables.source_overlap_rows,
        ("dimension", "segment", "nwp_source", "overlap_type"),
    )
    trades = _row_index(tables.trade_rows, ("dimension", "segment", "source"))

    candidates = [
        _candidate_gate(
            gate="D-2 shared OLS/NWP agreement",
            raw=overlap.get(("lead", "D-2", "nwp_empirical", "both_same_side")),
            calibrated=overlap.get(("lead", "D-2", "nwp_calibrated", "both_same_side")),
            action_pass="Primary baseline_v2 candidate",
            action_fail="Do not promote D-2 shared gate",
        ),
        _candidate_gate(
            gate="NWP-only NO incremental sleeve",
            raw=overlap.get(("decision_side", "NO", "nwp_empirical", "nwp_only")),
            calibrated=overlap.get(("decision_side", "NO", "nwp_calibrated", "nwp_only")),
            action_pass="Secondary baseline_v2 candidate; monitor thin calibrated N",
            action_fail="Do not add NWP-only NO sleeve",
        ),
    ]
    exclusions = [
        _exclusion_gate(
            gate="Broad all-lead NWP",
            raw=trades.get(("all", "ALL", "nwp_empirical")),
            calibrated=trades.get(("all", "ALL", "nwp_calibrated")),
            row_type="trade",
            action_exclude="Do not promote broad NWP",
            action_watch="Review; broad NWP unexpectedly clears gate",
        ),
        _exclusion_gate(
            gate="D-0 NWP",
            raw=trades.get(("lead", "D-0", "nwp_empirical")),
            calibrated=trades.get(("lead", "D-0", "nwp_calibrated")),
            row_type="trade",
            action_exclude="Exclude D-0",
            action_watch="Review; D-0 unexpectedly clears gate",
        ),
        _exclusion_gate(
            gate="D-1 NWP",
            raw=trades.get(("lead", "D-1", "nwp_empirical")),
            calibrated=trades.get(("lead", "D-1", "nwp_calibrated")),
            row_type="trade",
            action_exclude="Exclude D-1",
            action_watch="Review; D-1 unexpectedly clears gate",
        ),
        _exclusion_gate(
            gate="YES-only NWP",
            raw=overlap.get(("decision_side", "YES", "nwp_empirical", "nwp_only")),
            calibrated=overlap.get(("decision_side", "YES", "nwp_calibrated", "nwp_only")),
            row_type="overlap",
            action_exclude="Exclude YES-only NWP",
            action_watch="Review; YES-only unexpectedly clears gate",
        ),
        _exclusion_gate(
            gate="OLS/NWP conflicts",
            raw=overlap.get(("decision_side", "CONFLICT", "nwp_empirical", "both_conflict")),
            calibrated=overlap.get(
                ("decision_side", "CONFLICT", "nwp_calibrated", "both_conflict")
            ),
            row_type="overlap",
            action_exclude="Pass/no-trade when sources conflict",
            action_watch="Review; conflicts unexpectedly clear gate",
        ),
    ]
    return candidates, exclusions


def evaluate_probability_results(tables: BenchmarkTables) -> list[ProbabilityResult]:
    probabilities = _row_index(tables.probability_rows, ("dimension", "segment", "source"))
    specs = [
        ("Overall", ("all", "ALL"), "Calibration fixes reliability, not economics"),
        ("D-2", ("lead", "D-2"), "Use calibrated NWP for scoring/monitoring"),
        ("NO side", ("side", "NO"), "Calibration materially improves NO reliability"),
        ("YES side", ("side", "YES"), "Reliability alone is not enough; economics are negative"),
    ]
    return [
        ProbabilityResult(
            scope=scope,
            raw_evidence=_probability_evidence(probabilities.get((*key, "nwp_empirical"))),
            calibrated_evidence=_probability_evidence(probabilities.get((*key, "nwp_calibrated"))),
            finding=finding,
        )
        for scope, key, finding in specs
    ]


def markdown_table(headers: list[str], rows: list[list[object]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(value) for value in row) + " |")
    return "\n".join(lines)


def render_report(
    *,
    tables: BenchmarkTables,
    candidate_results: list[GateResult],
    exclusion_results: list[GateResult],
    probability_results: list[ProbabilityResult],
    generated_at: str,
) -> str:
    candidate_table = markdown_table(
        ["Gate", "Raw Evidence", "Calibrated Evidence", "Status", "Action"],
        [
            [
                result.gate,
                result.raw_evidence,
                result.calibrated_evidence,
                result.status,
                result.action,
            ]
            for result in candidate_results
        ],
    )
    exclusion_table = markdown_table(
        ["Gate", "Raw Evidence", "Calibrated Evidence", "Status", "Action"],
        [
            [
                result.gate,
                result.raw_evidence,
                result.calibrated_evidence,
                result.status,
                result.action,
            ]
            for result in exclusion_results
        ],
    )
    probability_table = markdown_table(
        ["Scope", "Raw NWP", "Calibrated NWP", "Finding"],
        [
            [result.scope, result.raw_evidence, result.calibrated_evidence, result.finding]
            for result in probability_results
        ],
    )
    next_table = markdown_table(
        ["Priority", "Task", "Output"],
        [
            [1, "Run this evaluator after each weekly WU refresh", "Gate drift table"],
            [2, "Register only repeated passing candidates", "Durable model-governance evidence"],
            [
                3,
                "Keep runtime unchanged until promotion approval",
                "No implicit routing/sizing change",
            ],
        ],
    )
    return f"""# baseline_v2 Gate Review

- Generated: {generated_at}
- Evidence stem: `{tables.stem}`
- Scope: report-only WU-resolved baseline_v2 gate evaluation.
- Resolver/label: WU daily max temperature. WU is not a live feature.
- Runtime impact: none. No model training, live routing, sizing, OMS behavior, or publish-state change.
- Gate: candidates require raw and date-folded calibrated NWP variants to be segment-grade with at least {MIN_DATES} resolved dates, {MIN_ROWS} rows, positive P&L, and PF >= {MIN_PROFIT_FACTOR:.1f}.

## Candidate Gates

{candidate_table}

## Exclusion Gates

{exclusion_table}

## Probability Reliability

{probability_table}

## Interpretation

Raw NWP remains more aggressive as a trading selector, while calibrated NWP is more reliable probabilistically. `baseline_v2` should therefore require both views: calibrated NWP for monitoring/scoring discipline and raw NWP as corroborating evidence that a sleeve still has useful market-selection power.

## Next To Do

{next_table}
"""


def write_report(report: str, output_dir: Path = REPORTS_DIR) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    path = output_dir / f"baseline_v2_gate_review_{stamp}.md"
    path.write_text(report, encoding="utf-8")
    return path


def run_evaluation(args: argparse.Namespace) -> dict[str, object]:
    reports_dir = Path(args.reports_dir)
    stem = normalize_stem(args.benchmark_stem, reports_dir)
    tables = load_benchmark_tables(stem, reports_dir)
    candidate_results, exclusion_results = evaluate_gate_results(tables)
    probability_results = evaluate_probability_results(tables)
    report = render_report(
        tables=tables,
        candidate_results=candidate_results,
        exclusion_results=exclusion_results,
        probability_results=probability_results,
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
    report_path = write_report(report, Path(args.output_dir))
    return {
        "report_path": report_path,
        "candidate_passes": sum(1 for result in candidate_results if result.status == "PASS"),
        "candidate_count": len(candidate_results),
        "exclusion_count": len(exclusion_results),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark-stem", help="Benchmark stem or CSV path. Defaults to latest.")
    parser.add_argument("--reports-dir", default=str(REPORTS_DIR))
    parser.add_argument("--output-dir", default=str(REPORTS_DIR))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = run_evaluation(args)
    print(f"Report: {_display_path(Path(result['report_path']))}")
    print(f"Candidate passes: {result['candidate_passes']}/{result['candidate_count']}")
    print(f"Exclusion gates:  {result['exclusion_count']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
