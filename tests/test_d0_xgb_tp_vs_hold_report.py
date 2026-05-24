import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

from scripts.report_d0_xgb_tp_vs_hold import build_report, main, render_markdown


def _create_fixture_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE v2_orders (
        id INTEGER PRIMARY KEY,
        city TEXT, market_date TEXT, bucket TEXT, side TEXT, price REAL, shares REAL,
        size_usd REAL, edge REAL, signal_source TEXT, variant TEXT, lead_hours INTEGER,
        observed_max_source TEXT, observed_max_age_min REAL, status TEXT, mode TEXT,
        order_action TEXT, created_at TEXT, source_position_id INTEGER, exit_reason TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY,
        order_id INTEGER, city TEXT, market_date TEXT, bucket TEXT, side TEXT,
        entry_price REAL, shares REAL, cost_basis REAL, exit_strategy TEXT,
        status TEXT, exit_price REAL, pnl REAL, mode TEXT, created_at TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_tp_events (
        id INTEGER PRIMARY KEY,
        position_id INTEGER, event_type TEXT, exit_reason TEXT, order_id INTEGER,
        current_price REAL, take_pct REAL, ts TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_fills (
        id INTEGER PRIMARY KEY,
        order_id INTEGER,
        shares_filled REAL,
        fill_price REAL,
        cumulative_filled REAL
    )"""
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            1,
            "NYC",
            "2099-01-01",
            ">=50",
            "YES",
            0.04,
            100,
            4,
            0.12,
            "xgb",
            "xgb_base",
            0,
            "metar",
            10,
            "filled",
            "live",
            "BUY",
            "2099-01-01T10:00:00+00:00",
            None,
            None,
        ],
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            2,
            "NYC",
            "2099-01-01",
            ">=50",
            "YES",
            0.12,
            18.75,
            2.25,
            None,
            "xgb",
            "xgb_base",
            0,
            "metar",
            10,
            "cancelled",
            "live",
            "SELL",
            "2099-01-01T11:00:00+00:00",
            10,
            "tp_fixed_harvest",
        ],
    )
    conn.execute(
        "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            10,
            1,
            "NYC",
            "2099-01-01",
            ">=50",
            "YES",
            0.04,
            25,
            1,
            "tp_hold",
            "open",
            None,
            8.0,
            "live",
            "2099-01-01T10:00:00+00:00",
        ],
    )
    conn.execute(
        "INSERT INTO v2_tp_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            100,
            10,
            "exit_order",
            "tp_fixed_harvest",
            2,
            0.12,
            0.75,
            "2099-01-01T11:00:00+00:00",
        ],
    )
    conn.execute(
        "INSERT INTO v2_fills VALUES (?, ?, ?, ?, ?)",
        [1, 1, 100.0, 0.04, 100.0],
    )
    conn.execute(
        "INSERT INTO v2_fills VALUES (?, ?, ?, ?, ?)",
        [2, 2, 75.0, 0.12, 75.0],
    )
    conn.commit()
    conn.close()


def test_tp_vs_hold_report_splits_by_side_source_and_segment(tmp_path):
    db_path = tmp_path / "tp_vs_hold.db"
    _create_fixture_db(db_path)

    with patch(
        "scripts.report_d0_xgb_tp_vs_hold.get_conn",
        side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
    ):
        report = build_report(hours=24, mode="live", now="2099-01-02T00:00:00+00:00")

    assert report["summary"]["mode"] == "live"
    assert report["summary"]["xgb_d0_buy_count"] == 1
    assert report["summary"]["fixed_tp_exit_count"] == 1
    assert report["summary"]["fixed_tp_signal_events"] == 1
    assert report["summary"]["fixed_tp_filled_exit_count"] == 1
    assert report["summary"]["actual_pnl"] == 8.0
    assert report["summary"]["fixed_tp_sim_pnl"] == 6.0

    groups = {(row["group"], row["value"]): row for row in report["groups"]}
    assert groups[("side", "YES")]["orders"] == 1
    assert groups[("observed_max_source", "metar")]["fixed_tp_signal_events"] == 1
    assert groups[("observed_max_source", "metar")]["fixed_tp_filled_exit_count"] == 1
    assert groups[("exit_strategy", "tp_hold")]["actual_pnl"] == 8.0
    assert groups[("edge_bucket", "10-15%")]["orders"] == 1
    assert groups[("price_tier", "lotto")]["orders"] == 1
    assert groups[("city", "NYC")]["orders"] == 1


def test_tp_vs_hold_report_renders_markdown_and_json_output(tmp_path):
    db_path = tmp_path / "tp_vs_hold.db"
    _create_fixture_db(db_path)
    json_path = tmp_path / "report.json"

    with patch(
        "scripts.report_d0_xgb_tp_vs_hold.get_conn",
        side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
    ):
        exit_code = main(
            [
                "--hours",
                "24",
                "--mode",
                "live",
                "--format",
                "json",
                "--output",
                str(json_path),
                "--now",
                "2099-01-02T00:00:00+00:00",
            ]
        )

    assert exit_code == 0
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["summary"]["fixed_tp_exit_count"] == 1
    assert payload["summary"]["fixed_tp_signal_events"] == 1

    markdown = render_markdown(payload)
    assert "# D0 XGB TP vs Hold" in markdown
    assert "| Group | Value | Orders | TP Signals | Filled TP Exits | Actual PnL |" in markdown
