import json
from pathlib import Path

from scripts.recurring_analytics import (
    REPORTS,
    CompanionOutput,
    RecurringReport,
    RunResult,
    latest_path_for,
    reports_for_cadence,
    run_report,
    timestamped_output_path,
    write_manifest_entry,
    write_outputs,
)


def test_reports_catalog_contains_core_live_reviews():
    reports = {report.name: report for report in REPORTS}

    assert "d0_xgb_live_24h" in reports
    assert "d0_xgb_concentration_24h" in reports
    assert "strategy_performance_daily" in reports
    assert "d0_xgb_timestamp_alignment_daily" in reports
    assert "d0_observation_source_quality_daily" in reports
    assert "d1_yes_lotto_live_24h" in reports
    assert "d1_yes_lotto_shadow_24h" in reports
    assert reports["d1_yes_lotto_live_24h"].cadence == "event"
    assert reports["d1_yes_lotto_shadow_24h"].cadence == "daily"
    assert "--mode dry" in " ".join(reports["d1_yes_lotto_shadow_24h"].command)
    assert "execution_validate_24h" in reports
    assert "wallet_intelligence_daily" in reports
    assert "xgb_ols_weekly" in reports


def test_strategy_performance_daily_registered_with_json_companion():
    reports = {report.name: report for report in REPORTS}

    report = reports["strategy_performance_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert "scripts.report_strategy_performance" in " ".join(report.command)
    assert "--mode live" in " ".join(report.command)
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "strategy_performance_daily_json"
    assert companion.output_format == "json"
    assert "scripts.report_strategy_performance" in " ".join(companion.command)


def test_live_bankroll_order_state_report_registered():
    reports = {report.name: report for report in REPORTS}

    assert "live_bankroll_order_state" in reports
    report = reports["live_bankroll_order_state"]
    assert report.cadence == "daily"
    assert "scripts.report_live_bankroll_state" in " ".join(report.command)


def test_d1_yes_lotto_shadow_and_live_audit_paths_match_cadence(tmp_path):
    reports = {report.name: report for report in REPORTS}

    shadow = reports["d1_yes_lotto_shadow_24h"]
    live_audit = reports["d1_yes_lotto_live_24h"]

    assert timestamped_output_path(tmp_path, shadow, stamp="20260522_170000") == (
        tmp_path / "daily" / "d1_yes_lotto_shadow_24h" / "20260522_170000.md"
    )
    assert timestamped_output_path(tmp_path, live_audit, stamp="20260522_170000") == (
        tmp_path / "event" / "d1_yes_lotto_live_24h" / "20260522_170000.md"
    )


def test_observation_source_quality_report_registered_with_json_companion():
    reports = {report.name: report for report in REPORTS}

    report = reports["d0_observation_source_quality_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert "scripts.report_d0_observation_source_quality" in " ".join(report.command)
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "d0_observation_source_quality_daily_json"
    assert companion.output_format == "json"
    assert "scripts.report_d0_observation_source_quality" in " ".join(companion.command)


def test_d0_source_freshness_reports_registered():
    reports = {report.name: report for report in REPORTS}

    event_report = reports["d0_source_freshness_2h"]
    daily_report = reports["d0_source_freshness_daily"]

    assert event_report.cadence == "event"
    assert event_report.output_format == "json"
    assert "scripts.report_d0_source_freshness" in " ".join(event_report.command)
    assert daily_report.cadence == "daily"
    assert daily_report.output_format == "md"
    assert len(daily_report.companion_outputs) == 1
    companion = daily_report.companion_outputs[0]
    assert companion.name == "d0_source_freshness_daily_json"
    assert companion.output_format == "json"
    assert "scripts.report_d0_source_freshness" in " ".join(companion.command)
    assert "--format json" in " ".join(companion.command)


def test_timestamp_alignment_report_registered_with_json_companion():
    reports = {report.name: report for report in REPORTS}

    report = reports["d0_xgb_timestamp_alignment_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert "scripts.report_d0_xgb_timestamp_alignment" in " ".join(report.command)
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "d0_xgb_timestamp_alignment_daily_json"
    assert companion.output_format == "json"
    assert "scripts.report_d0_xgb_timestamp_alignment" in " ".join(companion.command)


def test_d0_xgb_tp_vs_hold_daily_registered():
    reports = {report.name: report for report in REPORTS}

    report = reports["d0_xgb_tp_vs_hold_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert "scripts.report_d0_xgb_tp_vs_hold" in " ".join(report.command)
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "d0_xgb_tp_vs_hold_daily_json"
    assert companion.output_format == "json"
    assert "scripts.report_d0_xgb_tp_vs_hold" in " ".join(companion.command)


def test_d0_xgb_wallet_strategy_layer_daily_registered_with_json_companion():
    reports = {report.name: report for report in REPORTS}

    report = reports["d0_xgb_wallet_strategy_layer_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert report.command == [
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
    ]
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "d0_xgb_wallet_strategy_layer_daily_json"
    assert companion.output_format == "json"
    assert companion.command == [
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
    ]


def test_d0_xgb_strategy_router_daily_is_registered():
    reports = {report.name: report for report in REPORTS}

    report = reports["d0_xgb_strategy_router_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert report.command == [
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
    ]
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "d0_xgb_strategy_router_daily_json"
    assert companion.output_format == "json"
    assert companion.command == [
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
    ]


def test_recurring_analytics_doc_lists_fixed_tp_sell_proof_green_condition():
    text = Path("docs/RECURRING_ANALYTICS.md").read_text(encoding="utf-8")

    assert "D0 XGB TP vs hold" in text
    assert "live_fixed_tp_triggered_no_clob_sell_count == 0" in text
    assert "live_fixed_tp_blocked_count == 0" in text
    assert "live_fixed_tp_blocked_missing_token_count == 0" in text
    assert "live_fixed_tp_blocked_price_above_max_count == 0" in text
    assert "live_fixed_tp_blocked_execution_gate_count == 0" in text
    assert "live_fixed_tp_blocked_unknown_count == 0" in text
    assert "TP_TRACKED" in text


def test_recurring_analytics_doc_lists_wallet_strategy_layer_purpose():
    text = Path("docs/RECURRING_ANALYTICS.md").read_text(encoding="utf-8")

    assert "D0 XGB wallet strategy layer" in text
    assert "pattern learning, not copy trading" in text


def test_fee_spend_daily_registered_with_json_companion():
    reports = {report.name: report for report in REPORTS}

    report = reports["fee_spend_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert report.command == [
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
    ]
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "fee_spend_daily_json"
    assert companion.output_format == "json"
    assert companion.command == [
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
    ]


def test_reports_for_cadence_filters_exact_cadence():
    reports = reports_for_cadence("daily")

    assert reports
    assert all(report.cadence == "daily" for report in reports)


def test_output_paths_are_structured_under_recurring_reports(tmp_path):
    report = RecurringReport(
        name="d0_xgb_live_24h",
        cadence="daily",
        command=[
            "python",
            "-m",
            "scripts.report_d0_xgb_running_max_metrics",
            "--mode",
            "live",
            "--hours",
            "24",
        ],
        output_format="json",
        purpose="D0 XGB review",
    )

    path = timestamped_output_path(tmp_path, report, stamp="20260520_120000")
    latest = latest_path_for(tmp_path, report)

    assert path == tmp_path / "daily" / "d0_xgb_live_24h" / "20260520_120000.json"
    assert latest == tmp_path / "latest" / "d0_xgb_live_24h.json"


def test_write_outputs_creates_timestamped_and_latest_files(tmp_path):
    report = RecurringReport(
        name="example",
        cadence="daily",
        command=["python", "-c", "print('ok')"],
        output_format="txt",
        purpose="Example report",
    )

    output_path, latest_path = write_outputs(
        tmp_path,
        report,
        stamp="20260520_120000",
        content="hello\n",
    )

    assert output_path.read_text() == "hello\n"
    assert latest_path.read_text() == "hello\n"


def test_failed_report_run_does_not_overwrite_latest_success(tmp_path):
    report = RecurringReport(
        name="example",
        cadence="daily",
        command=["python", "-c", "import sys; print('bad'); sys.exit(2)"],
        output_format="txt",
        purpose="Example report",
    )
    latest = latest_path_for(tmp_path, report)
    latest.parent.mkdir(parents=True)
    latest.write_text("last good\n", encoding="utf-8")

    result = run_report(report, root=tmp_path, stamp="20260520_120000")

    assert result.status == "failed"
    assert Path(result.output_path).read_text(encoding="utf-8") == "bad\n"
    assert latest.read_text(encoding="utf-8") == "last good\n"


def test_report_run_writes_companion_outputs(tmp_path):
    report = RecurringReport(
        name="example",
        cadence="daily",
        command=["python", "-c", "print('markdown')"],
        output_format="md",
        purpose="Example report",
        companion_outputs=(
            CompanionOutput(
                name="example_json",
                command=["python", "-c", "print('{\"ok\": true}')"],
                output_format="json",
            ),
        ),
    )

    result = run_report(report, root=tmp_path, stamp="20260522_120000")

    assert result.status == "ok"
    assert (tmp_path / "daily" / "example" / "20260522_120000.md").read_text(
        encoding="utf-8"
    ) == "markdown\n"
    assert (tmp_path / "daily" / "example_json" / "20260522_120000.json").read_text(
        encoding="utf-8"
    ) == '{"ok": true}\n'
    assert (tmp_path / "latest" / "example_json.json").read_text(
        encoding="utf-8"
    ) == '{"ok": true}\n'


def test_report_run_fails_when_companion_output_fails(tmp_path):
    report = RecurringReport(
        name="example",
        cadence="daily",
        command=["python", "-c", "print('markdown')"],
        output_format="md",
        purpose="Example report",
        companion_outputs=(
            CompanionOutput(
                name="example_json",
                command=["python", "-c", "import sys; print('json bad'); sys.exit(3)"],
                output_format="json",
            ),
        ),
    )

    result = run_report(report, root=tmp_path, stamp="20260522_120000")

    assert result.status == "failed"
    assert result.returncode == 3
    assert (tmp_path / "daily" / "example" / "20260522_120000.md").read_text(
        encoding="utf-8"
    ) == "markdown\n"
    assert (tmp_path / "daily" / "example_json" / "20260522_120000.json").read_text(
        encoding="utf-8"
    ) == "json bad\n"
    assert not (tmp_path / "latest" / "example.md").exists()
    assert not (tmp_path / "latest" / "example_json.json").exists()


def test_write_manifest_entry_appends_jsonl(tmp_path):
    result = RunResult(
        name="example",
        cadence="daily",
        command=["python", "-c", "print('ok')"],
        returncode=0,
        output_path="reports/recurring/daily/example/20260520_120000.txt",
        latest_path="reports/recurring/latest/example.txt",
        duration_s=0.12,
        status="ok",
        stderr="",
    )

    manifest = write_manifest_entry(
        tmp_path / "index.jsonl",
        result,
        stamp="20260520_120000",
        git_sha="abc123",
    )

    row = json.loads(manifest.read_text().strip())
    assert row["name"] == "example"
    assert row["status"] == "ok"
    assert row["git_sha"] == "abc123"
