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
        status TEXT, exit_price REAL, pnl REAL, mode TEXT, created_at TEXT,
        tp_activation REAL, tp_activated INTEGER, trail_peak REAL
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
        "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
            None,
            0,
            None,
        ],
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            3,
            "Toronto",
            "2099-01-01",
            "15°C",
            "YES",
            0.08,
            65,
            5.2,
            0.10,
            "xgb",
            "xgb_base",
            0,
            "metar",
            12,
            "filled",
            "live",
            "BUY",
            "2099-01-01T12:00:00+00:00",
            None,
            None,
        ],
    )
    conn.execute(
        "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            11,
            3,
            "Toronto",
            "2099-01-01",
            "15°C",
            "YES",
            0.08,
            65,
            5.2,
            "d0_xgb_yes_lotto_fixed_tp",
            "open",
            None,
            0.0,
            "live",
            "2099-01-01T12:00:00+00:00",
            3.0,
            1,
            0.45,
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
        "INSERT INTO v2_tp_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            101,
            11,
            "activation",
            None,
            None,
            0.25,
            0.75,
            "2099-01-01T12:30:00+00:00",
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
    assert report["summary"]["xgb_d0_buy_count"] == 2
    assert report["summary"]["fixed_tp_exit_count"] == 1
    assert report["summary"]["fixed_tp_signal_events"] == 1
    assert report["summary"]["fixed_tp_filled_exit_count"] == 1
    assert report["summary"]["missed_fixed_tp_trigger_count"] == 1
    assert report["summary"]["missed_fixed_tp_trigger_cost"] == 5.2
    assert report["summary"]["actual_pnl"] == 8.0
    assert report["summary"]["fixed_tp_sim_pnl"] == 6.0
    assert report["missed_fixed_tp_triggers"] == [
        {
            "position_id": 11,
            "city": "Toronto",
            "market_date": "2099-01-01",
            "bucket": "15°C",
            "side": "YES",
            "entry_price": 0.08,
            "shares": 65.0,
            "cost_basis": 5.2,
            "exit_strategy": "d0_xgb_yes_lotto_fixed_tp",
            "tp_activation": 3.0,
            "trigger_price": 0.24,
            "peak_price": 0.45,
            "sell_orders": 0,
            "filled_sell_orders": 0,
        }
    ]

    groups = {(row["group"], row["value"]): row for row in report["groups"]}
    assert groups[("side", "YES")]["orders"] == 2
    assert groups[("observed_max_source", "metar")]["fixed_tp_signal_events"] == 1
    assert groups[("observed_max_source", "metar")]["fixed_tp_filled_exit_count"] == 1
    assert groups[("exit_strategy", "tp_hold")]["actual_pnl"] == 8.0
    assert groups[("edge_bucket", "10-15%")]["orders"] == 2
    assert groups[("price_tier", "lotto")]["orders"] == 2
    assert groups[("city", "NYC")]["orders"] == 1
    assert groups[("city", "Toronto")]["orders"] == 1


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
    assert payload["summary"]["missed_fixed_tp_trigger_count"] == 1

    markdown = render_markdown(payload)
    assert "# D0 XGB TP vs Hold" in markdown
    assert "| Group | Value | Orders | TP Signals | Filled TP Exits | Actual PnL |" in markdown
    assert "## Missed Fixed TP Triggers" in markdown
    assert (
        "| 11 | Toronto | 2099-01-01 | 15°C | YES | 0.080 | 0.240 | 0.450 | 65.00 | $5.20 |"
        in markdown
    )


def test_tp_vs_hold_report_counts_live_fixed_tp_clob_proof_metrics(tmp_path):
    db_path = tmp_path / "tp_clob_proof.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE v2_orders (
        id INTEGER PRIMARY KEY,
        city TEXT, market_date TEXT, bucket TEXT, side TEXT, price REAL,
        signal_source TEXT, lead_hours INTEGER, status TEXT, mode TEXT,
        order_action TEXT, created_at TEXT, source_position_id INTEGER,
        exit_reason TEXT, clob_order_id TEXT, order_hash TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_tp_events (
        id INTEGER PRIMARY KEY,
        position_id INTEGER, event_type TEXT, mode TEXT, exit_strategy TEXT,
        order_status TEXT, ts TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY,
        shares REAL
    )"""
    )
    conn.executemany(
        "INSERT INTO v2_positions VALUES (?, ?)",
        [(101, 65.0), (102, 65.0), (109, 4.0)],
    )
    conn.executemany(
        "INSERT INTO v2_tp_events VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                1,
                101,
                "activation",
                "live",
                "d0_xgb_yes_lotto_fixed_tp",
                None,
                "2099-01-01T10:00:00+00:00",
            ),
            (
                2,
                102,
                "exit_attempt",
                "live",
                "d0_xgb_no_fixed_tp",
                None,
                "2099-01-01T10:05:00+00:00",
            ),
            (
                3,
                103,
                "activation",
                "dry",
                "d0_xgb_yes_lotto_fixed_tp",
                None,
                "2099-01-01T10:10:00+00:00",
            ),
            (
                4,
                104,
                "activation",
                "live",
                "tp_hold",
                None,
                "2099-01-01T10:15:00+00:00",
            ),
            (
                5,
                105,
                "activation",
                "live",
                "d0_xgb_no_fixed_tp",
                None,
                "2098-12-30T10:15:00+00:00",
            ),
            (
                6,
                106,
                "exit_blocked",
                "live",
                "d0_xgb_yes_lotto_fixed_tp",
                "blocked:min_shares",
                "2099-01-01T10:20:00+00:00",
            ),
            (
                7,
                107,
                "exit_blocked",
                "live",
                "d0_xgb_no_fixed_tp",
                "blocked:missing_token_id",
                "2099-01-01T10:21:00+00:00",
            ),
            (
                8,
                108,
                "exit_blocked",
                "live",
                "d0_xgb_yes_lotto_fixed_tp",
                "blocked:price_above_max",
                "2099-01-01T10:22:00+00:00",
            ),
            (
                9,
                109,
                "activation",
                "live",
                "d0_xgb_yes_lotto_fixed_tp",
                None,
                "2099-01-01T10:25:00+00:00",
            ),
            (
                10,
                110,
                "exit_blocked",
                "live",
                "d0_xgb_yes_lotto_fixed_tp",
                "blocked:missing_bid",
                "2099-01-01T10:26:00+00:00",
            ),
            (
                11,
                111,
                "exit_blocked",
                "live",
                "d0_xgb_no_fixed_tp",
                "blocked:clob_not_visible",
                "2099-01-01T10:27:00+00:00",
            ),
            (
                12,
                112,
                "exit_blocked",
                "live",
                "d0_xgb_yes_lotto_fixed_tp",
                "blocked:clob_status:sent",
                "2099-01-01T10:28:00+00:00",
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                201,
                "NYC",
                "2099-01-01",
                ">=50",
                "YES",
                0.50,
                "xgb",
                0,
                "rejected",
                "live",
                "SELL",
                "2099-01-01T11:00:00+00:00",
                101,
                "tp_fixed_harvest",
                None,
                "0xrejected",
            ),
            (
                202,
                "Toronto",
                "2099-01-01",
                "15°C",
                "YES",
                0.52,
                "xgb",
                0,
                "sent",
                "live",
                "SELL",
                "2099-01-01T11:05:00+00:00",
                102,
                "tp_fixed_harvest",
                None,
                "0xhash",
            ),
            (
                204,
                "Old",
                "2098-12-30",
                ">=50",
                "NO",
                0.52,
                "xgb",
                0,
                "sent",
                "live",
                "SELL",
                "2098-12-30T11:05:00+00:00",
                105,
                "tp_fixed_harvest",
                None,
                "0xold",
            ),
            (
                205,
                "Toronto",
                "2099-01-01",
                "15°C",
                "YES",
                0.52,
                "xgb",
                0,
                "cancelled",
                "live",
                "SELL",
                "2099-01-01T11:06:00+00:00",
                102,
                "tp_fixed_harvest",
                "0xcancelled",
                None,
            ),
            (
                203,
                "NYC",
                "2099-01-01",
                ">=50",
                "YES",
                0.50,
                "xgb",
                0,
                "sent",
                "dry",
                "SELL",
                "2099-01-01T11:10:00+00:00",
                103,
                "tp_fixed_harvest",
                "0xdry",
                None,
            ),
        ],
    )
    conn.commit()
    conn.close()

    with patch(
        "scripts.report_d0_xgb_tp_vs_hold.get_conn",
        side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
    ):
        report = build_report(hours=24, mode="live", now="2099-01-02T00:00:00+00:00")

    assert report["summary"]["live_fixed_tp_trigger_count"] == 3
    assert report["summary"]["live_fixed_tp_clob_sell_count"] == 0
    assert report["summary"]["live_fixed_tp_triggered_no_clob_sell_count"] == 2
    assert report["summary"]["live_fixed_tp_sell_posted_count"] == 0
    assert report["summary"]["live_fixed_tp_sell_filled_count"] == 0
    assert report["summary"]["live_fixed_tp_sell_cancelled_count"] == 1
    assert report["summary"]["live_fixed_tp_sell_rejected_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_count"] == 6
    assert report["summary"]["live_fixed_tp_blocked_min_shares_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_missing_price_count"] == 0
    assert report["summary"]["live_fixed_tp_blocked_submit_failed_count"] == 0
    assert report["summary"]["live_fixed_tp_blocked_missing_token_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_price_above_max_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_execution_gate_count"] == 0
    assert report["summary"]["live_fixed_tp_blocked_missing_bid_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_clob_not_visible_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_clob_status_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_unknown_count"] == 0

    with patch(
        "scripts.report_d0_xgb_tp_vs_hold.get_conn",
        side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
    ):
        dry_report = build_report(hours=24, mode="dry", now="2099-01-02T00:00:00+00:00")

    assert dry_report["summary"]["live_fixed_tp_trigger_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_clob_sell_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_triggered_no_clob_sell_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_sell_posted_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_sell_filled_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_sell_cancelled_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_sell_rejected_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_min_shares_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_missing_price_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_submit_failed_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_missing_token_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_price_above_max_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_execution_gate_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_missing_bid_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_clob_not_visible_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_clob_status_count"] == 0
    assert dry_report["summary"]["live_fixed_tp_blocked_unknown_count"] == 0


def test_tp_vs_hold_report_tolerates_older_position_schema(tmp_path):
    db_path = tmp_path / "old_tp_vs_hold.db"
    conn = sqlite3.connect(db_path)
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
    conn.commit()
    conn.close()

    with patch(
        "scripts.report_d0_xgb_tp_vs_hold.get_conn",
        side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
    ):
        report = build_report(hours=24, mode="live", now="2099-01-02T00:00:00+00:00")

    assert report["summary"]["missed_fixed_tp_trigger_count"] == 0
    assert report["summary"]["missed_fixed_tp_trigger_cost"] == 0
    assert report["missed_fixed_tp_triggers"] == []


def test_missed_fixed_tp_uses_trigger_event_time_not_position_created_at(tmp_path):
    db_path = tmp_path / "tp_trigger_time.db"
    _create_fixture_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE v2_positions SET created_at=? WHERE id=11",
        ["2098-12-30T12:00:00+00:00"],
    )
    conn.commit()
    conn.close()

    with patch(
        "scripts.report_d0_xgb_tp_vs_hold.get_conn",
        side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
    ):
        report = build_report(hours=24, mode="live", now="2099-01-02T00:00:00+00:00")

    assert report["summary"]["missed_fixed_tp_trigger_count"] == 1
    assert report["missed_fixed_tp_triggers"][0]["position_id"] == 11


def test_missed_fixed_tp_summary_not_limited_to_detail_rows(tmp_path):
    db_path = tmp_path / "tp_many_missed.db"
    _create_fixture_db(db_path)
    conn = sqlite3.connect(db_path)
    for offset in range(55):
        order_id = 1000 + offset
        position_id = 2000 + offset
        conn.execute(
            "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                order_id,
                "Toronto",
                "2099-01-01",
                "15°C",
                "YES",
                0.08,
                10,
                0.8,
                0.10,
                "xgb",
                "xgb_base",
                0,
                "metar",
                12,
                "filled",
                "live",
                "BUY",
                "2099-01-01T12:00:00+00:00",
                None,
                None,
            ],
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                position_id,
                order_id,
                "Toronto",
                "2099-01-01",
                "15°C",
                "YES",
                0.08,
                10,
                0.8,
                "d0_xgb_yes_lotto_fixed_tp",
                "open",
                None,
                0.0,
                "live",
                "2099-01-01T12:00:00+00:00",
                3.0,
                1,
                0.25,
            ],
        )
        conn.execute(
            "INSERT INTO v2_tp_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                1000 + offset,
                position_id,
                "activation",
                None,
                None,
                0.25,
                0.75,
                "2099-01-01T12:30:00+00:00",
            ],
        )
    conn.commit()
    conn.close()

    with patch(
        "scripts.report_d0_xgb_tp_vs_hold.get_conn",
        side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
    ):
        report = build_report(hours=24, mode="live", now="2099-01-02T00:00:00+00:00")

    assert report["summary"]["missed_fixed_tp_trigger_count"] == 56
    assert report["summary"]["missed_fixed_tp_trigger_cost"] == 49.2
    assert len(report["missed_fixed_tp_triggers"]) == 50
