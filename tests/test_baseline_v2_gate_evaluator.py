import csv

from scripts.evaluate_baseline_v2_gates import (
    BenchmarkTables,
    evaluate_gate_results,
    evaluate_probability_results,
    latest_benchmark_stem,
    normalize_stem,
    render_report,
)


def _overlap_rows():
    base = {
        "gate": "SEGMENT-GRADE",
        "resolved_dates": "19",
        "ols_trades": "100",
        "nwp_trades": "100",
        "ols_win_rate": "0.7",
        "nwp_win_rate": "0.7",
        "ols_pnl": "10.0",
        "nwp_minus_ols_pnl": "0.0",
        "ols_profit_factor": "1.5",
        "avg_ols_edge": "0.12",
        "avg_nwp_edge": "0.14",
    }
    return [
        {
            **base,
            "dimension": "lead",
            "segment": "D-2",
            "nwp_source": "nwp_empirical",
            "overlap_type": "both_same_side",
            "n": "120",
            "nwp_pnl": "12.0",
            "nwp_profit_factor": "1.7",
        },
        {
            **base,
            "dimension": "lead",
            "segment": "D-2",
            "nwp_source": "nwp_calibrated",
            "overlap_type": "both_same_side",
            "n": "110",
            "nwp_pnl": "9.0",
            "nwp_profit_factor": "1.6",
        },
        {
            **base,
            "dimension": "decision_side",
            "segment": "NO",
            "nwp_source": "nwp_empirical",
            "overlap_type": "nwp_only",
            "n": "80",
            "ols_trades": "0",
            "nwp_pnl": "4.0",
            "nwp_profit_factor": "1.5",
        },
        {
            **base,
            "dimension": "decision_side",
            "segment": "NO",
            "nwp_source": "nwp_calibrated",
            "overlap_type": "nwp_only",
            "n": "70",
            "ols_trades": "0",
            "nwp_pnl": "3.0",
            "nwp_profit_factor": "1.45",
        },
        {
            **base,
            "dimension": "decision_side",
            "segment": "YES",
            "nwp_source": "nwp_empirical",
            "overlap_type": "nwp_only",
            "n": "70",
            "ols_trades": "0",
            "nwp_pnl": "-3.0",
            "nwp_profit_factor": "0.45",
        },
        {
            **base,
            "dimension": "decision_side",
            "segment": "YES",
            "nwp_source": "nwp_calibrated",
            "overlap_type": "nwp_only",
            "n": "70",
            "ols_trades": "0",
            "nwp_pnl": "-4.0",
            "nwp_profit_factor": "0.39",
        },
        {
            **base,
            "dimension": "decision_side",
            "segment": "CONFLICT",
            "nwp_source": "nwp_empirical",
            "overlap_type": "both_conflict",
            "n": "100",
            "nwp_pnl": "-10.0",
            "nwp_profit_factor": "0.7",
        },
        {
            **base,
            "dimension": "decision_side",
            "segment": "CONFLICT",
            "nwp_source": "nwp_calibrated",
            "overlap_type": "both_conflict",
            "n": "90",
            "nwp_pnl": "-8.0",
            "nwp_profit_factor": "0.8",
        },
    ]


def _trade_rows():
    base = {"gate": "SEGMENT-GRADE", "resolved_dates": "19", "win_rate": "0.5"}
    return [
        {
            **base,
            "dimension": "all",
            "segment": "ALL",
            "source": "nwp_empirical",
            "n": "200",
            "pnl": "2.0",
            "profit_factor": "1.02",
        },
        {
            **base,
            "dimension": "all",
            "segment": "ALL",
            "source": "nwp_calibrated",
            "n": "200",
            "pnl": "-1.0",
            "profit_factor": "0.98",
        },
        {
            **base,
            "dimension": "lead",
            "segment": "D-0",
            "source": "nwp_empirical",
            "n": "120",
            "pnl": "-5.0",
            "profit_factor": "0.8",
        },
        {
            **base,
            "dimension": "lead",
            "segment": "D-0",
            "source": "nwp_calibrated",
            "n": "120",
            "pnl": "-6.0",
            "profit_factor": "0.7",
        },
        {
            **base,
            "dimension": "lead",
            "segment": "D-1",
            "source": "nwp_empirical",
            "n": "120",
            "pnl": "-4.0",
            "profit_factor": "0.8",
        },
        {
            **base,
            "dimension": "lead",
            "segment": "D-1",
            "source": "nwp_calibrated",
            "n": "120",
            "pnl": "-5.0",
            "profit_factor": "0.8",
        },
    ]


def _probability_rows():
    rows = []
    for dimension, segment in (("all", "ALL"), ("lead", "D-2"), ("side", "NO"), ("side", "YES")):
        rows.append(
            {
                "dimension": dimension,
                "segment": segment,
                "source": "nwp_empirical",
                "n": "100",
                "resolved_dates": "10",
                "avg_prob": "0.2",
                "hit_rate": "0.25",
                "calibration_gap": "-0.05",
                "brier": "0.2",
                "log_loss": "0.9",
                "gate": "SEGMENT-GRADE",
            }
        )
        rows.append(
            {
                "dimension": dimension,
                "segment": segment,
                "source": "nwp_calibrated",
                "n": "100",
                "resolved_dates": "10",
                "avg_prob": "0.25",
                "hit_rate": "0.25",
                "calibration_gap": "0.0",
                "brier": "0.16",
                "log_loss": "0.5",
                "gate": "SEGMENT-GRADE",
            }
        )
    return rows


def _tables():
    return BenchmarkTables(
        stem="ols_nwp_wu_benchmark_20260427_183409",
        source_overlap_rows=_overlap_rows(),
        probability_rows=_probability_rows(),
        trade_rows=_trade_rows(),
    )


def _write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def test_normalize_stem_accepts_csv_paths_and_latest(tmp_path):
    stem = "ols_nwp_wu_benchmark_20260427_183409"
    _write_csv(tmp_path / f"{stem}_source_overlap.csv", _overlap_rows())

    assert normalize_stem(f"reports/{stem}_trades.csv") == stem
    assert latest_benchmark_stem(tmp_path) == stem


def test_evaluate_gate_results_selects_candidates_and_exclusions():
    candidates, exclusions = evaluate_gate_results(_tables())

    assert [result.status for result in candidates] == ["PASS", "PASS"]
    assert candidates[0].action == "Primary baseline_v2 candidate"
    assert {result.status for result in exclusions} == {"EXCLUDE"}
    assert exclusions[0].action == "Do not promote broad NWP"


def test_probability_results_and_report_rendering():
    tables = _tables()
    candidates, exclusions = evaluate_gate_results(tables)
    probabilities = evaluate_probability_results(tables)
    report = render_report(
        tables=tables,
        candidate_results=candidates,
        exclusion_results=exclusions,
        probability_results=probabilities,
        generated_at="2026-04-27T00:00:00+00:00",
    )

    assert len(probabilities) == 4
    assert "D-2 shared OLS/NWP agreement" in report
    assert "No model training" in report
    assert "require both views" in report
