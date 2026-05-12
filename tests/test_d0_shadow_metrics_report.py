import json
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from wallet_analytics.d0_shadow_store import (
    ensure_d0_shadow_schema,
    record_d0_shadow_run,
    upsert_d0_shadow_candidates,
)


def _candidate(**overrides):
    replay_ts = datetime.now(timezone.utc).isoformat()
    row = {
        "candidate_key": "Hong Kong|2026-05-11|25|NO|fill",
        "replay_ts": replay_ts,
        "city": "Hong Kong",
        "market_date": "2026-05-11",
        "bucket": "25",
        "side": "NO",
        "candidate_class": "d0_dead_bucket_no",
        "strategy_variant": "running_max_only",
        "observed_running_max": 27.0,
        "observed_max_source": "metar",
        "observed_max_age_min": 16.4,
        "remaining_cross_prob": 0.0,
        "entry_price": 0.39,
        "market_yield": 0.61,
        "price_band": "<85c",
        "source_confidence": "ready",
        "wallet_participation": "absent",
        "tail_loss_flag": 0,
        "decision_label": "pre-lock candidate",
        "quote_fetch_ts": replay_ts,
        "paper_status": "paper_filled",
        "paper_fill_price": 0.39,
        "paper_fill_shares": 100.0,
        "paper_notional": 39.0,
        "paper_fill_reason": "crossed_snapshot_ask",
    }
    row.update(overrides)
    return row


def _seed_report_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-report",
        run_ts=datetime.now(timezone.utc).isoformat(),
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=2,
        candidate_count=2,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-report",
        candidates=[
            _candidate(),
            _candidate(
                candidate_key="NYC|2026-05-11|99|NO|late",
                city="NYC",
                bucket="99",
                entry_price=0.99,
                market_yield=0.01,
                price_band="99c+",
                paper_status="no_fill_late_price",
                paper_fill_price=None,
                paper_fill_shares=None,
                paper_notional=None,
                paper_fill_reason="price_band_99c+",
            ),
        ],
    )
    conn.close()


def test_d0_shadow_metrics_report_writes_markdown(tmp_path):
    from scripts import report_d0_shadow_metrics

    db_path = tmp_path / "trading.db"
    output_path = tmp_path / "report.md"
    _seed_report_db(db_path)

    exit_code = report_d0_shadow_metrics.main(
        [
            "--trading-db-path",
            str(db_path),
            "--hours",
            "24",
            "--output",
            str(output_path),
        ]
    )

    assert exit_code == 0
    report = output_path.read_text()
    assert "# D0 Running Max Shadow Metrics" in report
    assert "| Candidates | 2 |" in report
    assert "| Paper fills | 1 |" in report
    assert "| No-fills | 1 |" in report
    assert "price_band_99c+" in report
    assert "Hong Kong" in report


def test_d0_shadow_metrics_report_writes_json_to_stdout(tmp_path, capsys):
    from scripts import report_d0_shadow_metrics

    db_path = tmp_path / "trading.db"
    _seed_report_db(db_path)

    exit_code = report_d0_shadow_metrics.main(
        ["--trading-db-path", str(db_path), "--hours", "24", "--json"]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["candidate_count"] == 2
    assert "settled" in payload


def test_d0_shadow_metrics_report_handles_missing_shadow_tables(tmp_path):
    from scripts import report_d0_shadow_metrics

    db_path = tmp_path / "trading.db"
    output_path = tmp_path / "missing_tables.md"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    conn.close()

    exit_code = report_d0_shadow_metrics.main(
        ["--trading-db-path", str(db_path), "--hours", "24", "--output", str(output_path)]
    )

    assert exit_code == 0
    report = output_path.read_text()
    assert "# D0 Running Max Shadow Metrics" in report
    assert "| Candidates | 0 |" in report
    assert "| Paper fills | 0 |" in report


def test_d0_shadow_metrics_report_missing_db_raises_and_does_not_create(tmp_path):
    from scripts import report_d0_shadow_metrics

    db_path = tmp_path / "missing.db"

    with pytest.raises(FileNotFoundError, match=f"D0 shadow metrics DB not found: {db_path}"):
        report_d0_shadow_metrics.main(["--trading-db-path", str(db_path)])

    assert not db_path.exists()


def test_d0_shadow_metrics_report_creates_output_parent_directory(tmp_path):
    from scripts import report_d0_shadow_metrics

    db_path = tmp_path / "trading.db"
    output_path = tmp_path / "nested" / "reports" / "report.md"
    _seed_report_db(db_path)

    exit_code = report_d0_shadow_metrics.main(
        ["--trading-db-path", str(db_path), "--output", str(output_path)]
    )

    assert exit_code == 0
    assert output_path.exists()
    assert "# D0 Running Max Shadow Metrics" in output_path.read_text()


def test_d0_shadow_metrics_report_escapes_markdown_cells():
    from scripts.report_d0_shadow_metrics import build_markdown

    summary = {
        "candidate_count": 2,
        "paper_filled_count": 1,
        "no_fill_count": 1,
        "paper_fill_rate": 0.5,
        "city_count": 2,
        "source_age_p95_min": 16.4,
        "stale_source_count": 0,
        "status_counts": {"paper_filled": 1},
        "reason_counts": {"price|band\n99c+": "bad-count", "crossed_snapshot_ask": 1},
        "no_fill_reason_counts": {"price|band\n99c+": "bad-count"},
        "city_counts": {"Hong|Kong\nIsland": 1},
    }
    settled = {
        "sample_complete": False,
        "settled_count": 0,
        "active_market_day_count": 0,
        "pf": None,
        "net_pnl": 0.0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
    }

    report = build_markdown(summary, settled, hours=24)

    assert "price\\|band 99c+" in report
    assert "Hong\\|Kong Island" in report
    assert "bad-count" in report


def test_d0_shadow_metrics_report_runs_as_direct_script_from_repo_root(tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    python = repo_root / ".venv" / "bin" / "python"
    db_path = tmp_path / "trading.db"
    output_path = tmp_path / "direct.md"
    _seed_report_db(db_path)

    result = subprocess.run(
        [
            str(python),
            "scripts/report_d0_shadow_metrics.py",
            "--trading-db-path",
            str(db_path),
            "--hours",
            "24",
            "--output",
            str(output_path),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "# D0 Running Max Shadow Metrics" in output_path.read_text()
