"""Story 23 validator TP-audit warning behavior."""

import sqlite3

from scripts import story23_daily_validation
from scripts.story23_daily_validation import (
    PASS,
    WARN,
    collect_story23_summary,
    evaluate_story23_summary,
    render_tp_audit_markdown,
    write_tp_audit_report,
)


def _base_summary() -> dict:
    return {
        "redis_error": None,
        "redis_model_keys_missing": [],
        "redis_model_biases_field_missing": [],
        "recent_parity_failures": [],
        "recent_live_signal_rows": 10,
        "hard_blocks_live": 0,
        "live_rows_panel_gap_over_warn": 0,
        "accuracy_rows": 5,
        "largest_outlier": None,
        "tp_sell_orders_48h": 0,
        "tp_sell_fills_48h": 0,
        "live_order_placement_enabled": True,
        "tp_live_open_eligible_activated": 0,
        "tp_event_rows_since_base_date": 0,
        "tp_yes_audit_status_counts": {},
    }


def test_story23_validator_warns_on_supported_suspicious_yes_tp_audit_rows():
    summary = _base_summary()
    summary["tp_event_rows_since_base_date"] = 3
    summary["tp_yes_audit_status_counts"] = {
        "sell_below_activation_without_pullback_support": 1,
    }

    exit_code, critical, warnings = evaluate_story23_summary(summary)

    assert exit_code == WARN
    assert critical == []
    assert any("suspicious live tp_trailing sell" in warning for warning in warnings)


def test_story23_validator_ignores_missing_exit_event_until_ledger_is_active():
    summary = _base_summary()
    summary["tp_yes_audit_status_counts"] = {"missing_exit_event": 1}

    exit_code, critical, warnings = evaluate_story23_summary(summary)

    assert exit_code == PASS
    assert critical == []
    assert warnings == []


def test_story23_validator_warns_on_missing_exit_event_once_ledger_is_active():
    summary = _base_summary()
    summary["tp_event_rows_since_base_date"] = 2
    summary["tp_yes_audit_status_counts"] = {"missing_exit_event": 1}

    exit_code, critical, warnings = evaluate_story23_summary(summary)

    assert exit_code == WARN
    assert critical == []
    assert any("missing exit-order ledger evidence" in warning for warning in warnings)


def test_story23_validator_treats_missing_tp_sells_as_expected_when_live_placement_frozen():
    summary = _base_summary()
    summary["live_order_placement_enabled"] = False
    summary["tp_live_open_eligible_activated"] = 3

    exit_code, critical, warnings = evaluate_story23_summary(summary)

    assert exit_code == PASS
    assert critical == []
    assert warnings == []


def test_story23_validator_ignores_pre_ledger_missing_exit_event_rows():
    summary = _base_summary()
    summary["tp_event_rows_since_base_date"] = 2
    summary["tp_yes_audit_status_counts"] = {"missing_exit_event_pre_ledger": 1}

    exit_code, critical, warnings = evaluate_story23_summary(summary)

    assert exit_code == PASS
    assert critical == []
    assert warnings == []


def test_collect_story23_summary_ignores_shadow_leads_for_live_panel_checks(tmp_path, monkeypatch):
    trading_db = tmp_path / "trading.db"
    conn = sqlite3.connect(trading_db)
    conn.execute(
        """CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            side TEXT,
            posterior_mean REAL,
            panel_mean REAL,
            panel_gap REAL,
            signal_source TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_signal_blocks (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            reason TEXT,
            panel_gap REAL
        )"""
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, mode TEXT, order_action TEXT, exit_reason TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE v2_fills (order_id INTEGER, fill_ts TEXT)")
    conn.execute("CREATE TABLE v2_tp_events (ts TEXT)")
    conn.execute(
        "CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, mode TEXT, status TEXT, tp_activation REAL, exit_strategy TEXT, tp_activated INTEGER, pnl REAL, market_date TEXT)"
    )
    conn.execute("CREATE TABLE wu_daily (city TEXT, date TEXT, max_temp REAL, units TEXT)")
    conn.executemany(
        """INSERT INTO v2_signals
           (id, ts, city, market_date, lead_hours, bucket, side, posterior_mean, panel_mean, panel_gap, signal_source)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-04-21T05:00:00+00:00",
                "Seoul",
                "2026-04-22",
                24,
                "30°C",
                "YES",
                21.0,
                20.0,
                -1.0,
                "ols",
            ),
            (
                2,
                "2026-04-21T05:30:00+00:00",
                "Seoul",
                "2026-04-23",
                48,
                "30°C",
                "YES",
                23.0,
                17.0,
                -6.0,
                "ols",
            ),
        ],
    )
    conn.execute(
        "INSERT INTO v2_signal_blocks (ts, city, market_date, lead_hours, reason, panel_gap) VALUES (?, ?, ?, ?, ?, ?)",
        ("2026-04-21T05:31:00+00:00", "Seoul", "2026-04-23", 48, "panel_gap_hard_block", -6.0),
    )
    conn.execute(
        "INSERT INTO wu_daily (city, date, max_temp, units) VALUES (?, ?, ?, ?)",
        ("Seoul", "2026-04-22", 20.5, "c"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(
        story23_daily_validation, "get_conn", lambda tier: sqlite3.connect(trading_db)
    )
    monkeypatch.setattr(
        story23_daily_validation,
        "_check_redis_model_biases",
        lambda cities: {
            "redis_error": None,
            "redis_model_keys_missing": [],
            "redis_model_biases_field_missing": [],
        },
    )
    monkeypatch.setattr(story23_daily_validation, "_recent_log_matches", lambda *args, **kwargs: [])
    monkeypatch.setattr(story23_daily_validation, "audit_yes_tp_sells", lambda **kwargs: [])
    monkeypatch.setattr(story23_daily_validation, "_launchctl_getenv", lambda name: None)
    monkeypatch.setattr(story23_daily_validation.v2cfg, "V2_LIVE_CITIES", {"Seoul"})
    monkeypatch.setattr(story23_daily_validation.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36)

    summary = collect_story23_summary(base_date="2026-04-20")

    assert summary["live_max_lead_hours"] == 36
    assert summary["recent_live_signal_rows"] == 1
    assert summary["max_abs_panel_gap"] == 1.0
    assert summary["live_rows_panel_gap_over_warn"] == 0
    assert summary["hard_blocks_live"] == 0
    assert summary["accuracy_rows"] == 1


def test_collect_story23_summary_ignores_null_panel_gap_rows(tmp_path, monkeypatch):
    trading_db = tmp_path / "trading_null_panel_gap.db"
    conn = sqlite3.connect(trading_db)
    conn.execute(
        """CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            side TEXT,
            posterior_mean REAL,
            panel_mean REAL,
            panel_gap REAL,
            signal_source TEXT
        )"""
    )
    conn.execute(
        "CREATE TABLE v2_signal_blocks (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, lead_hours INTEGER, reason TEXT, panel_gap REAL)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, mode TEXT, order_action TEXT, exit_reason TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE v2_fills (order_id INTEGER, fill_ts TEXT)")
    conn.execute("CREATE TABLE v2_tp_events (ts TEXT)")
    conn.execute(
        "CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, mode TEXT, status TEXT, tp_activation REAL, exit_strategy TEXT, tp_activated INTEGER, pnl REAL, market_date TEXT)"
    )
    conn.execute("CREATE TABLE wu_daily (city TEXT, date TEXT, max_temp REAL, units TEXT)")
    conn.executemany(
        """INSERT INTO v2_signals
           (id, ts, city, market_date, lead_hours, bucket, side, posterior_mean, panel_mean, panel_gap, signal_source)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-04-21T05:00:00+00:00",
                "Seoul",
                "2026-04-22",
                24,
                "30°C",
                "YES",
                21.0,
                20.0,
                -1.0,
                "ols",
            ),
            (
                2,
                "2026-04-21T05:00:00+00:00",
                "Tokyo",
                "2026-04-22",
                24,
                "29°C",
                "YES",
                18.0,
                18.0,
                None,
                "ols",
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO wu_daily (city, date, max_temp, units) VALUES (?, ?, ?, ?)",
        [("Seoul", "2026-04-22", 20.5, "c"), ("Tokyo", "2026-04-22", 18.2, "c")],
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(
        story23_daily_validation, "get_conn", lambda tier: sqlite3.connect(trading_db)
    )
    monkeypatch.setattr(
        story23_daily_validation,
        "_check_redis_model_biases",
        lambda cities: {
            "redis_error": None,
            "redis_model_keys_missing": [],
            "redis_model_biases_field_missing": [],
        },
    )
    monkeypatch.setattr(story23_daily_validation, "_recent_log_matches", lambda *args, **kwargs: [])
    monkeypatch.setattr(story23_daily_validation, "audit_yes_tp_sells", lambda **kwargs: [])
    monkeypatch.setattr(story23_daily_validation, "_launchctl_getenv", lambda name: None)
    monkeypatch.setattr(story23_daily_validation.v2cfg, "V2_LIVE_CITIES", {"Seoul", "Tokyo"})
    monkeypatch.setattr(story23_daily_validation.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36)

    summary = collect_story23_summary(base_date="2026-04-20")

    assert summary["recent_live_signal_rows"] == 2
    assert summary["max_abs_panel_gap"] == 1.0
    assert summary["live_rows_panel_gap_over_warn"] == 0


def test_render_tp_audit_markdown_lists_suspicious_rows():
    summary = _base_summary()
    summary.update(
        {
            "run_date": "2026-04-20",
            "base_date": "2026-04-19",
            "tp_event_rows_since_base_date": 4,
            "tp_yes_audit_rows": 2,
            "tp_yes_audit_status_counts": {
                "sell_below_activation_without_pullback_support": 1,
                "sell_at_or_above_activation": 1,
            },
            "tp_yes_audit_suspicious_rows": [
                {
                    "order_id": 4833,
                    "order_ts": "2026-04-20 01:02:03",
                    "city": "Shenzhen",
                    "market_date": "2026-04-20",
                    "bucket": ">=32C",
                    "sell_price": 0.61,
                    "activation_price": 0.8,
                    "recorded_peak_price": 0.82,
                    "allowed_pullback_price": 0.697,
                    "sell_vs_activation": -0.19,
                    "audit_status": "sell_below_activation_without_pullback_support",
                }
            ],
        }
    )

    markdown = render_tp_audit_markdown(
        summary,
        WARN,
        [],
        ["YES TP audit found 1 suspicious live tp_trailing sell(s) without pullback support"],
    )

    assert "# Story 23 TP Audit - 2026-04-20" in markdown
    assert "TP events since base date: 4" in markdown
    assert "4833" in markdown
    assert "sell_below_activation_without_pullback_support" in markdown


def test_write_tp_audit_report_creates_markdown_file(tmp_path):
    summary = _base_summary()
    summary.update(
        {
            "run_date": "2026-04-20",
            "base_date": "2026-04-19",
            "tp_event_rows_since_base_date": 0,
            "tp_yes_audit_rows": 0,
            "tp_yes_audit_status_counts": {},
            "tp_yes_audit_suspicious_rows": [],
        }
    )
    report_path = tmp_path / "reports" / "story23_tp_audit_20260420.md"

    written_path = write_tp_audit_report(summary, PASS, [], [], report_path)

    assert written_path == report_path
    assert report_path.exists()
    assert "No suspicious live YES tp_trailing sells found." in report_path.read_text()
