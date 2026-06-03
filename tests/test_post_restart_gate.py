import json
import sqlite3
from datetime import datetime, timedelta, timezone

from scripts import post_restart_gate


def test_runtime_env_names_include_d1_yes_live_order_gate():
    assert "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED" in post_restart_gate.RUNTIME_ENV_NAMES


def test_check_story23_validator_surfaces_yes_tp_audit_details(monkeypatch):
    payload = {
        "exit_code": 1,
        "summary": {
            "tp_sell_orders_48h": 1,
            "tp_sell_fills_48h": 1,
            "tp_live_open_eligible_activated": 0,
            "tp_live_open_ineligible_activated": 0,
            "hard_blocks_live": 0,
            "max_abs_panel_gap": 1.5,
            "tp_event_rows_since_base_date": 3,
            "tp_yes_audit_rows": 1,
            "tp_yes_audit_status_counts": {
                "sell_below_activation_without_pullback_support": 1,
            },
        },
        "warnings": [
            "YES TP audit found 1 suspicious live tp_trailing sell(s) without pullback support"
        ],
        "critical": [],
        "tp_audit_report_path": "reports/story23_tp_audit_20260420.md",
        "tp_audit_report_error": None,
    }

    monkeypatch.setattr(
        post_restart_gate,
        "_run_module",
        lambda *args, **kwargs: (1, json.dumps(payload), ""),
    )

    result = post_restart_gate.check_story23_validator()

    assert result.status == post_restart_gate.WARN
    assert any("YES TP audit: events_since_base=3 rows=1" in detail for detail in result.details)
    assert any(
        detail == "TP audit report: reports/story23_tp_audit_20260420.md"
        for detail in result.details
    )


def test_check_live_bankroll_order_state_passes_when_report_is_green(monkeypatch):
    payload = {
        "green": True,
        "bankroll_live": 2500.0,
        "drawdown_multiplier_live": 1.0,
        "live_bankroll_epoch_configured": True,
        "live_bankroll_epoch_ts": "2026-05-21T05:37:25Z",
        "d0_xgb_hash_only_live_count": 0,
        "d0_xgb_sent_without_clob_count": 0,
        "below_min_shares_reject_count": 0,
        "working_live_with_clob_count": 6,
    }
    monkeypatch.setattr(
        post_restart_gate,
        "_run_module",
        lambda *args, **kwargs: (0, json.dumps(payload), ""),
    )

    result = post_restart_gate.check_live_bankroll_order_state()

    assert result.status == post_restart_gate.PASS
    assert result.summary == "Live bankroll and order-state gate is green"
    assert "green=True" in result.details


def test_check_live_bankroll_order_state_warns_when_report_is_not_green(monkeypatch):
    payload = {
        "green": False,
        "bankroll_live": 2500.0,
        "drawdown_multiplier_live": 1.0,
        "live_bankroll_epoch_configured": True,
        "d0_xgb_hash_only_live_count": 1,
        "d0_xgb_sent_without_clob_count": 0,
        "below_min_shares_reject_count": 0,
    }
    monkeypatch.setattr(
        post_restart_gate,
        "_run_module",
        lambda *args, **kwargs: (0, json.dumps(payload), ""),
    )

    result = post_restart_gate.check_live_bankroll_order_state()

    assert result.status == post_restart_gate.WARN
    assert result.summary == "Live bankroll and order-state gate needs attention"
    assert "d0_xgb_hash_only_live_count=1" in result.details


def test_check_tp_sell_chain_warns_on_suspicious_yes_audit_rows(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE v2_positions (mode TEXT, status TEXT, tp_activation REAL, exit_strategy TEXT, tp_activated INTEGER)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, mode TEXT, order_action TEXT, exit_reason TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE v2_fills (order_id INTEGER, fill_ts TEXT)")
    conn.execute("CREATE TABLE v2_tp_events (ts TEXT)")
    conn.execute(
        "INSERT INTO v2_positions (mode, status, tp_activation, exit_strategy, tp_activated) VALUES (?, ?, ?, ?, ?)",
        ("live", "open", 0.8, "yes_lotto", 1),
    )
    conn.execute("INSERT INTO v2_tp_events (ts) VALUES ('2026-04-20 10:00:00')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(post_restart_gate, "get_conn", lambda tier: sqlite3.connect(db_path))
    monkeypatch.setattr(
        post_restart_gate,
        "audit_yes_tp_sells",
        lambda **kwargs: [
            {
                "order_id": 4833,
                "audit_status": "sell_below_activation_without_pullback_support",
            }
        ],
    )

    result = post_restart_gate.check_tp_sell_chain()

    assert result.status == post_restart_gate.WARN
    assert result.summary == "Live TP SELL chain needs attention"
    assert any(
        detail == "tp_yes_audit_status_counts={'sell_below_activation_without_pullback_support': 1}"
        for detail in result.details
    )
    assert any(
        detail
        == "YES TP audit found 1 suspicious live tp_trailing sell(s) without pullback support"
        for detail in result.details
    )


def test_check_tp_sell_chain_passes_when_live_placement_is_frozen(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE v2_positions (mode TEXT, status TEXT, tp_activation REAL, exit_strategy TEXT, tp_activated INTEGER)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, mode TEXT, order_action TEXT, exit_reason TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE v2_fills (order_id INTEGER, fill_ts TEXT)")
    conn.execute("CREATE TABLE v2_tp_events (ts TEXT)")
    conn.execute(
        "INSERT INTO v2_positions (mode, status, tp_activation, exit_strategy, tp_activated) VALUES (?, ?, ?, ?, ?)",
        ("live", "open", 0.8, "yes_lotto", 1),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(post_restart_gate, "get_conn", lambda tier: sqlite3.connect(db_path))
    monkeypatch.setattr(post_restart_gate, "audit_yes_tp_sells", lambda **kwargs: [])
    monkeypatch.setenv("V2_LIVE_ORDER_PLACEMENT_ENABLED", "false")
    monkeypatch.setattr(post_restart_gate.v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", False)
    monkeypatch.setattr(post_restart_gate, "_launchctl_getenv", lambda name: None)

    result = post_restart_gate.check_tp_sell_chain()

    assert result.status == post_restart_gate.PASS
    assert result.summary == "Live TP SELL chain intentionally held by live placement freeze"
    assert "live_order_placement_enabled=False" in result.details


def test_check_tp_sell_chain_passes_when_trailing_position_is_armed(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE v2_positions (mode TEXT, status TEXT, tp_activation REAL, exit_strategy TEXT, tp_activated INTEGER)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, mode TEXT, order_action TEXT, exit_reason TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE v2_fills (order_id INTEGER, fill_ts TEXT)")
    conn.execute("CREATE TABLE v2_tp_events (ts TEXT)")
    conn.execute(
        "INSERT INTO v2_positions (mode, status, tp_activation, exit_strategy, tp_activated) VALUES (?, ?, ?, ?, ?)",
        ("live", "open", 0.8, "yes_lotto", 1),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(post_restart_gate, "get_conn", lambda tier: sqlite3.connect(db_path))
    monkeypatch.setattr(post_restart_gate, "audit_yes_tp_sells", lambda **kwargs: [])
    monkeypatch.setattr(post_restart_gate.v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(post_restart_gate, "_launchctl_getenv", lambda name: None)

    result = post_restart_gate.check_tp_sell_chain()

    assert result.status == post_restart_gate.PASS
    assert result.summary == "Live TP trailing positions are armed and waiting for pullback"
    assert "live_order_placement_enabled=True" in result.details


def test_check_tp_sell_chain_passes_when_live_yes_tp_audit_is_supported(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE v2_positions (mode TEXT, status TEXT, tp_activation REAL, exit_strategy TEXT, tp_activated INTEGER)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, mode TEXT, order_action TEXT, exit_reason TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE v2_fills (order_id INTEGER, fill_ts TEXT)")
    conn.execute("CREATE TABLE v2_tp_events (ts TEXT)")
    conn.execute(
        "INSERT INTO v2_orders (id, mode, order_action, exit_reason, created_at) VALUES (?, ?, ?, ?, ?)",
        (4926, "live", "SELL", "tp_trailing", "2026-04-20 10:00:00"),
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts) VALUES (?, ?)",
        (4926, "2026-04-20 10:01:00"),
    )
    conn.execute("INSERT INTO v2_tp_events (ts) VALUES ('2026-04-20 10:00:00')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(post_restart_gate, "get_conn", lambda tier: sqlite3.connect(db_path))
    monkeypatch.setattr(
        post_restart_gate,
        "audit_yes_tp_sells",
        lambda **kwargs: [
            {
                "order_id": 4926,
                "audit_status": "sell_below_activation_with_pullback_support",
            }
        ],
    )

    result = post_restart_gate.check_tp_sell_chain()

    assert result.status == post_restart_gate.PASS
    assert result.summary == "Live TP SELL chain and YES TP audit look consistent"


def test_check_tp_sell_chain_ignores_pre_ledger_missing_exit_event_rows(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE v2_positions (mode TEXT, status TEXT, tp_activation REAL, exit_strategy TEXT, tp_activated INTEGER)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, mode TEXT, order_action TEXT, exit_reason TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE v2_fills (order_id INTEGER, fill_ts TEXT)")
    conn.execute("CREATE TABLE v2_tp_events (ts TEXT)")
    conn.execute(
        "INSERT INTO v2_orders (id, mode, order_action, exit_reason, created_at) VALUES (?, ?, ?, ?, ?)",
        (4926, "live", "SELL", "tp_trailing", "2026-04-20 10:00:00"),
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts) VALUES (?, ?)",
        (4926, "2026-04-20 10:01:00"),
    )
    conn.execute("INSERT INTO v2_tp_events (ts) VALUES ('2026-04-21 04:11:05')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(post_restart_gate, "get_conn", lambda tier: sqlite3.connect(db_path))
    monkeypatch.setattr(
        post_restart_gate,
        "audit_yes_tp_sells",
        lambda **kwargs: [
            {
                "order_id": 4926,
                "audit_status": "missing_exit_event_pre_ledger",
            }
        ],
    )

    result = post_restart_gate.check_tp_sell_chain()

    assert result.status == post_restart_gate.PASS
    assert result.summary == "Live TP SELL chain and YES TP audit look consistent"


def test_check_signal_volume_uses_matched_yesterday_window(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE v2_signals (ts TEXT, city TEXT)")

    now = datetime(2026, 4, 21, 1, 0, tzinfo=timezone.utc)
    start_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_yesterday = start_today - timedelta(days=1)

    for idx in range(100):
        ts = start_today + timedelta(seconds=idx * 30)
        conn.execute(
            "INSERT INTO v2_signals (ts, city) VALUES (?, ?)",
            (ts.isoformat(), f"CITY_{idx % 35:02d}"),
        )
    for idx in range(120):
        ts = start_yesterday + timedelta(seconds=idx * 30)
        conn.execute(
            "INSERT INTO v2_signals (ts, city) VALUES (?, ?)",
            (ts.isoformat(), f"CITY_{idx % 36:02d}"),
        )
    for idx in range(4000):
        ts = start_yesterday + timedelta(hours=2, seconds=idx * 10)
        conn.execute(
            "INSERT INTO v2_signals (ts, city) VALUES (?, ?)",
            (ts.isoformat(), f"CITY_{idx % 45:02d}"),
        )
    conn.commit()
    conn.close()

    monkeypatch.setattr(post_restart_gate, "get_conn", lambda tier: sqlite3.connect(db_path))
    monkeypatch.setattr(post_restart_gate, "_now_utc", lambda: now)

    result = post_restart_gate.check_signal_volume()

    assert result.status == post_restart_gate.PASS
    assert any(detail == "ratio=83%" for detail in result.details)
    assert any(detail == "city_ratio=97%" for detail in result.details)


def test_check_live_obs_freshness_prefers_weather_db_fallback(monkeypatch, tmp_path):
    import config

    db_path = tmp_path / "weather.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT)")
    conn.execute(
        "INSERT INTO station_obs_hourly (station, obs_time) VALUES (?, ?)",
        ("CYYZ", "2026-04-21 02:30:00"),
    )
    conn.commit()
    conn.close()

    now = datetime(2026, 4, 21, 3, 0, tzinfo=timezone.utc)

    class FakeRedis:
        def hgetall(self, key):
            return {"latest_time": "2026-04-21T00:00:00+00:00"}

        def close(self):
            return None

    monkeypatch.setattr(post_restart_gate, "get_redis", lambda: FakeRedis())
    monkeypatch.setattr(
        post_restart_gate,
        "get_conn",
        lambda tier: sqlite3.connect(db_path) if tier == "weather" else sqlite3.connect(db_path),
    )
    monkeypatch.setattr(post_restart_gate, "_now_utc", lambda: now)
    monkeypatch.setattr(post_restart_gate.v2cfg, "V2_LIVE_CITIES", ["Toronto"])
    monkeypatch.setattr(config, "CITIES", {"Toronto": {"primary_station": "CYYZ"}})

    result = post_restart_gate.check_live_obs_freshness()

    assert result.status == post_restart_gate.PASS
    assert result.summary == "Live-city obs keys are fresh for 1 cities"
