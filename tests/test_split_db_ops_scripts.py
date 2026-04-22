import sqlite3
from datetime import datetime, timezone
from unittest.mock import patch

from scripts import analyze_conformal, backtester, daily_summary, v2_watchdog, validate_v2_execution
from scripts.agents import code_audit, health_ops, integration_test
from trading import data_api, positions


def _create_live_scope_funnel_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE v2_signals (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, lead_hours INTEGER, bucket TEXT, side TEXT, signal_source TEXT)"
    )
    conn.execute(
        "CREATE TABLE v2_signal_blocks (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, lead_hours INTEGER, bucket TEXT, side TEXT, reason TEXT, signal_source TEXT)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, signal_id INTEGER, ts TEXT, created_at TEXT, city TEXT, market_date TEXT, bucket TEXT, side TEXT, status TEXT, reject_reason TEXT, order_action TEXT, mode TEXT)"
    )
    conn.execute(
        "CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, order_id INTEGER, city TEXT, market_date TEXT, bucket TEXT, side TEXT, status TEXT, created_at TEXT)"
    )


def _create_lotto_gap_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE v2_signals (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, lead_hours INTEGER, bucket TEXT, side TEXT, signal_source TEXT, mkt_prob REAL)"
    )
    conn.execute(
        "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, signal_id INTEGER, ts TEXT, created_at TEXT, city TEXT, market_date TEXT, bucket TEXT, side TEXT, price REAL, status TEXT, reject_reason TEXT, order_action TEXT, mode TEXT)"
    )
    conn.execute(
        "CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, order_id INTEGER, city TEXT, market_date TEXT, bucket TEXT, side TEXT, status TEXT, created_at TEXT)"
    )


def test_integration_test_ops_conn_uses_trading_tier():
    conn = sqlite3.connect(":memory:")
    try:
        with patch("scripts.agents.integration_test.get_conn", return_value=conn) as mock_get_conn:
            routed = integration_test.get_ops_conn()
        assert routed is conn
        assert routed.row_factory == sqlite3.Row
        mock_get_conn.assert_called_once_with("trading")
    finally:
        conn.close()


def test_code_audit_conn_uses_trading_tier():
    conn = sqlite3.connect(":memory:")
    try:
        with patch("scripts.agents.code_audit.get_conn", return_value=conn) as mock_get_conn:
            routed = code_audit.get_audit_conn()
        assert routed is conn
        mock_get_conn.assert_called_once_with("trading")
    finally:
        conn.close()


def test_health_ops_conn_uses_trading_tier():
    conn = sqlite3.connect(":memory:")
    try:
        with patch("scripts.agents.health_ops.get_conn", return_value=conn) as mock_get_conn:
            routed = health_ops.get_ops_conn()
        assert routed is conn
        assert routed.row_factory == sqlite3.Row
        mock_get_conn.assert_called_once_with("trading")
    finally:
        conn.close()


def test_analyze_conformal_conn_uses_trading_tier():
    conn = sqlite3.connect(":memory:")
    try:
        with patch("scripts.analyze_conformal.get_conn", return_value=conn) as mock_get_conn:
            routed = getattr(analyze_conformal, "_get_conn")()
        assert routed is conn
        assert routed.row_factory == sqlite3.Row
        mock_get_conn.assert_called_once_with("trading")
    finally:
        conn.close()


def test_validate_v2_execution_connects_to_trading_path(tmp_path):
    db_path = tmp_path / "trading.db"
    with patch(
        "scripts.validate_v2_execution.get_path", return_value=str(db_path)
    ) as mock_get_path:
        conn = validate_v2_execution.connect_trading_db()
    try:
        conn.execute("CREATE TABLE smoke (id INTEGER)")
        conn.commit()
        assert conn.row_factory == sqlite3.Row
        mock_get_path.assert_called_once_with("trading")
    finally:
        conn.close()


def test_v2_watchdog_check_signals_reads_trading_db(tmp_path):
    db_path = tmp_path / "trading.db"
    now = datetime(2026, 4, 20, 12, 0, tzinfo=timezone.utc)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE v2_signals (ts TEXT)")
        conn.execute("INSERT INTO v2_signals (ts) VALUES (?)", (now.isoformat(),))
        conn.commit()
    finally:
        conn.close()

    with patch("scripts.v2_watchdog.get_path", return_value=str(db_path)) as mock_get_path:
        with patch("scripts.v2_watchdog._now_utc", return_value=now):
            result = v2_watchdog.check_signals()

    assert result["fresh"] is True
    assert result["count_1h"] == 1
    assert result["age_s"] == 0.0
    mock_get_path.assert_called_once_with("trading")


def test_daily_summary_print_summary_reads_trading_tier(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE order_log (city TEXT, side TEXT, price REAL, size_usd REAL, won INTEGER, pnl REAL, market_date TEXT, resolved INTEGER, ts TEXT)"
        )
        conn.execute(
            "INSERT INTO order_log VALUES ('Singapore', 'YES', 0.41, 100.0, 1, 144.0, '2026-04-20', 1, '2026-04-20T10:00:00Z')"
        )
        conn.execute(
            "INSERT INTO order_log VALUES ('Singapore', 'NO', 0.52, 75.0, 0, NULL, '2026-04-21', 0, '2026-04-20T12:00:00Z')"
        )
        conn.commit()

        with patch("scripts.daily_summary.get_conn", return_value=conn) as mock_get_conn:
            summary = daily_summary.print_summary("2026-04-20")
        conn = None

        assert summary["resolved"]["total"]["n"] == 1
        assert summary["resolved"]["total"]["pnl"] == 144.0
        assert summary["new_orders"]["total"]["n"] == 2
        mock_get_conn.assert_called_once_with("trading")
    finally:
        if conn:
            conn.close()


def test_data_api_tp_tracking_defaults_to_trading_path(tmp_path):
    db_path = tmp_path / "trading.db"
    with patch("trading.data_api.get_path", return_value=str(db_path)) as mock_get_path:
        data_api.init_tp_tracking()

    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tp_tracking'"
        ).fetchone()
        assert row is not None
        mock_get_path.assert_called_once_with("trading")
    finally:
        conn.close()


def test_position_manager_defaults_to_trading_path():
    with patch("trading.positions.get_path", return_value="/tmp/trading.db") as mock_get_path:
        manager = positions.PositionManager()

    assert manager.db_path == "/tmp/trading.db"
    mock_get_path.assert_called_once_with("trading")


def test_backtester_real_bucket_loader_uses_market_tier(tmp_path):
    db_path = tmp_path / "market.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE market_snapshots (city TEXT, market_date TEXT, bucket_label TEXT, bucket_mid_f REAL, yes_price REAL, fetch_ts TEXT)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('NYC', '2026-04-20', 'between 70-71°F', 70.5, 0.44, '2026-04-19T10:00:00Z')"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('NYC', '2026-04-20', 'between 70-71°F', 70.5, 0.47, '2026-04-19T11:00:00Z')"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('NYC', '2026-04-20', 'between 72-73°F', 72.5, 0.21, '2026-04-19T11:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()

    routed = sqlite3.connect(db_path)
    try:
        with patch("scripts.backtester.get_conn", return_value=routed) as mock_get_conn:
            buckets_map, prices_map = getattr(backtester, "_load_real_buckets_map")("NYC")

        mock_get_conn.assert_called_once_with("market")
        assert [bucket[0] for bucket in buckets_map["2026-04-20"]] == [
            "between 70-71°F",
            "between 72-73°F",
        ]
        assert prices_map["2026-04-20"]["between 70-71°F"] == 0.47
    finally:
        routed.close()


def test_validate_v2_execution_treats_filled_tp_exit_sell_as_non_orphan(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, bucket TEXT, side TEXT, status TEXT, order_action TEXT, exit_reason TEXT, source_position_id INTEGER)"
        )
        conn.execute(
            "CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, order_id INTEGER, city TEXT, market_date TEXT, bucket TEXT, side TEXT, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO v2_positions (id, order_id, city, market_date, bucket, side, created_at) VALUES (101, 1, 'Singapore', '2026-04-21', '30°C', 'YES', ?) ",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders (id, ts, city, market_date, bucket, side, status, order_action, exit_reason, source_position_id) VALUES (2, ?, 'Singapore', '2026-04-21', '30°C', 'YES', 'filled', 'SELL', 'tp_trailing', 101)",
            (now,),
        )
        conn.commit()

        entry_orphans, exit_orphans = validate_v2_execution.find_orphan_orders(conn, 24)
    finally:
        conn.close()

    assert entry_orphans == []
    assert exit_orphans == []


def test_validate_v2_execution_flags_exit_sell_without_source_position(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, bucket TEXT, side TEXT, status TEXT, order_action TEXT, exit_reason TEXT, source_position_id INTEGER)"
        )
        conn.execute(
            "CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, order_id INTEGER, city TEXT, market_date TEXT, bucket TEXT, side TEXT, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO v2_orders (id, ts, city, market_date, bucket, side, status, order_action, exit_reason, source_position_id) VALUES (2, ?, 'Singapore', '2026-04-21', '30°C', 'YES', 'filled', 'SELL', 'tp_trailing', 999)",
            (now,),
        )
        conn.commit()

        entry_orphans, exit_orphans = validate_v2_execution.find_orphan_orders(conn, 24)
    finally:
        conn.close()

    assert entry_orphans == []
    assert len(exit_orphans) == 1
    assert exit_orphans[0]["id"] == 2


def test_collect_live_scope_funnel_classifies_live_scope_events(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_live_scope_funnel_tables(conn)
        conn.execute(
            "INSERT INTO v2_signal_blocks (ts, city, market_date, lead_hours, bucket, side, reason, signal_source) VALUES (?, 'Singapore', '2026-04-21', 24, '30°C', 'YES', 'panel_gap_hard_block', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-21', 24, '31°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (2, ?, 'Singapore', '2026-04-21', 24, '32°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (3, ?, 'Singapore', '2026-04-21', 24, '33°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (4, ?, 'Singapore', '2026-04-21', 24, '34°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (5, ?, 'Tokyo', '2026-04-21', 48, '35°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 2, ?, ?, 'Singapore', '2026-04-21', '32°C', 'YES', 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 3, ?, ?, 'Singapore', '2026-04-21', '33°C', 'YES', 'cancelled', NULL, NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (12, 4, ?, ?, 'Singapore', '2026-04-21', '34°C', 'YES', 'filled', NULL, NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (100, 12, 'Singapore', '2026-04-21', '34°C', 'YES', 'open', ?)",
            (now,),
        )
        conn.commit()

        with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_CITIES", {"Singapore"}):
            with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36):
                summary = validate_v2_execution.collect_live_scope_funnel(conn, 24)
    finally:
        conn.close()

    assert summary["emitted_total"] == 5
    assert summary["emitted_live_scope"] == 4
    assert summary["emitted_outside_live_scope"] == 1
    assert summary["blocked_live_scope"] == 1
    assert summary["candidate_live_events"] == 5
    assert summary["block_reasons"] == [("panel_gap_hard_block", 1)]
    assert summary["reject_reasons"] == [("trade_disabled", 1)]
    assert summary["outcomes"] == {
        "emitted_no_order": 1,
        "oms_rejected": 1,
        "order_cancelled": 1,
        "live_order_active": 0,
        "filled_no_position": 0,
        "position_opened": 1,
    }


def test_collect_live_scope_funnel_prefers_position_opened_over_cancelled_history(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_live_scope_funnel_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-21', 24, '34°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Singapore', '2026-04-21', '34°C', 'YES', 'cancelled', NULL, NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 1, ?, ?, 'Singapore', '2026-04-21', '34°C', 'YES', 'filled', NULL, NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (100, 11, 'Singapore', '2026-04-21', '34°C', 'YES', 'open', ?)",
            (now,),
        )
        conn.commit()

        with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_CITIES", {"Singapore"}):
            with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36):
                summary = validate_v2_execution.collect_live_scope_funnel(conn, 24)
    finally:
        conn.close()

    assert summary["candidate_live_events"] == 1
    assert summary["blocked_live_scope"] == 0
    assert summary["reject_reasons"] == []
    assert summary["outcomes"]["position_opened"] == 1
    assert summary["outcomes"]["order_cancelled"] == 0


def test_collect_live_scope_funnel_groups_reject_reasons(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_live_scope_funnel_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-21', 24, '31°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (2, ?, 'Singapore', '2026-04-21', 24, '32°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (3, ?, 'Singapore', '2026-04-21', 24, '33°C', 'YES', 'ols')",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Singapore', '2026-04-21', '31°C', 'YES', 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 2, ?, ?, 'Singapore', '2026-04-21', '32°C', 'YES', 'rejected', 'duplicate_order_exists', NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (12, 3, ?, ?, 'Singapore', '2026-04-21', '33°C', 'YES', 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.commit()

        with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_CITIES", {"Singapore"}):
            with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36):
                summary = validate_v2_execution.collect_live_scope_funnel(conn, 24)
    finally:
        conn.close()

    assert summary["outcomes"]["oms_rejected"] == 3
    assert summary["reject_reasons"] == [
        ("trade_disabled", 2),
        ("duplicate_order_exists", 1),
    ]


def test_collect_lotto_dry_live_gap_reports_dry_only_keys(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_lotto_gap_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-22', 24, '32°C', 'YES', 'ols', 0.05)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (2, ?, 'Singapore', '2026-04-22', 24, '33°C', 'YES', 'xgb', 0.06)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Singapore', '2026-04-22', '32°C', 'YES', 0.06, 'filled', NULL, NULL, 'dry')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 2, ?, ?, 'Singapore', '2026-04-22', '33°C', 'YES', 0.07, 'filled', NULL, NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (100, 10, 'Singapore', '2026-04-22', '32°C', 'YES', 'open', ?)",
            (now,),
        )
        conn.commit()

        summary = validate_v2_execution.collect_lotto_dry_live_gap(conn, 24)
    finally:
        conn.close()

    assert summary["signals_by_source"] == {"ols": 1, "xgb": 1}
    assert summary["fired_by_mode"] == {"dry": 1, "live": 1}
    assert summary["opened_by_mode"] == {"dry": 1, "live": 0}
    assert summary["dry_live_fire_ratio"] == 1.0
    assert summary["dry_live_open_ratio"] == 0.0
    assert summary["dry_only_keys"] == [("Singapore", "2026-04-22", "32°C", "YES", 1)]


def test_collect_lotto_dry_live_gap_uses_signal_prob_fallback(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_lotto_gap_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Tokyo', '2026-04-22', 24, '31°C', 'NO', 'ols', 0.95)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Tokyo', '2026-04-22', '31°C', 'NO', NULL, 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.commit()

        summary = validate_v2_execution.collect_lotto_dry_live_gap(conn, 24)
    finally:
        conn.close()

    assert summary["fired_by_mode"] == {"dry": 0, "live": 1}
    assert summary["opened_by_mode"] == {"dry": 0, "live": 0}
    assert summary["dry_live_fire_ratio"] is None
    assert summary["dry_only_keys"] == []
