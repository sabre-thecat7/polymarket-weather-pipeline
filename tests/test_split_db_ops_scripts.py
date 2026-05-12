import sqlite3
from datetime import datetime, timezone
from unittest.mock import patch

from scripts import (
    analyze_conformal,
    backtester,
    check_probation_city_readiness,
    daily_summary,
    replay_no_only_policy,
    v2_watchdog,
    validate_v2_execution,
)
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


def _create_xgb_shadow_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE v2_signals (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, lead_hours INTEGER, bucket TEXT, side TEXT, signal_source TEXT, xgb_confirmed INTEGER, xgb_disagree INTEGER)"
    )
    conn.execute(
        "CREATE TABLE v2_signal_blocks (id INTEGER PRIMARY KEY, ts TEXT, city TEXT, market_date TEXT, lead_hours INTEGER, bucket TEXT, side TEXT, reason TEXT, signal_source TEXT)"
    )


def _create_probation_readiness_tables(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE nwp_forecasts (city TEXT, shortwave_radiation_sum REAL)")
    conn.execute("CREATE TABLE station_daily (station TEXT, source TEXT)")
    conn.execute("CREATE TABLE wu_daily (city TEXT)")


def _create_yes_watch_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            signal_id INTEGER,
            ts TEXT,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            status TEXT,
            order_action TEXT,
            mode TEXT,
            lead_hours INTEGER,
            signal_source TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            status TEXT,
            pnl REAL,
            mode TEXT,
            created_at TEXT
        )"""
    )


def _replay_row(
    *,
    bucket: str,
    source: str,
    entry_price: float,
    xgb_confirmed: int | None = None,
    xgb_disagree: int | None = None,
    pnl: float = 10.0,
) -> replay_no_only_policy.ReplayRow:
    return replay_no_only_policy.ReplayRow(
        signal_id=1,
        city="Istanbul",
        market_date="2026-04-22",
        bucket=bucket,
        side="NO",
        signal_source=source,
        lead_hours=24,
        entry_price=entry_price,
        size_usd=10.0,
        pnl=pnl,
        won=pnl > 0,
        xgb_confirmed=xgb_confirmed,
        xgb_disagree=xgb_disagree,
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


def test_collect_dry_live_segment_gap_summarizes_signal_level_outcomes(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_lotto_gap_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-22', 24, '32°C', 'YES', 'ols', 0.08)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (2, ?, 'Singapore', '2026-04-22', 24, '33°C', 'NO', 'ols', 0.55)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (3, ?, 'Singapore', '2026-04-22', 24, '34°C', 'NO', 'ols', 0.20)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Singapore', '2026-04-22', '32°C', 'YES', 0.08, 'filled', NULL, NULL, 'dry')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (100, 10, 'Singapore', '2026-04-22', '32°C', 'YES', 'open', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 2, ?, ?, 'Singapore', '2026-04-22', '33°C', 'NO', 0.45, 'filled', NULL, NULL, 'dry')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (101, 11, 'Singapore', '2026-04-22', '33°C', 'NO', 'open', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (12, 2, ?, ?, 'Singapore', '2026-04-22', '33°C', 'NO', 0.46, 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (13, 3, ?, ?, 'Singapore', '2026-04-22', '34°C', 'NO', 0.80, 'filled', NULL, NULL, 'dry')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (102, 13, 'Singapore', '2026-04-22', '34°C', 'NO', 'open', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (14, 3, ?, ?, 'Singapore', '2026-04-22', '34°C', 'NO', 0.81, 'filled', NULL, NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (103, 14, 'Singapore', '2026-04-22', '34°C', 'NO', 'open', ?)",
            (now,),
        )
        conn.commit()

        with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_CITIES", {"Singapore"}):
            with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36):
                summary = validate_v2_execution.collect_dry_live_segment_gap(conn, 24)
    finally:
        conn.close()

    segments = {(row["lead_hours"], row["side"], row["tier"]): row for row in summary["segments"]}

    yes_lotto = segments[(24, "YES", "lotto")]
    assert yes_lotto["signal_count"] == 1
    assert yes_lotto["dry_ordered_signals"] == 1
    assert yes_lotto["live_ordered_signals"] == 0
    assert yes_lotto["dry_opened_signals"] == 1
    assert yes_lotto["live_opened_signals"] == 0
    assert yes_lotto["dry_only_ordered_signals"] == 1
    assert yes_lotto["live_dry_order_ratio"] == 0.0

    no_core = segments[(24, "NO", "core")]
    assert no_core["signal_count"] == 1
    assert no_core["dry_ordered_signals"] == 1
    assert no_core["live_ordered_signals"] == 1
    assert no_core["live_rejected_signals"] == 1
    assert no_core["live_opened_signals"] == 0
    assert no_core["live_dry_order_ratio"] == 1.0
    assert no_core["live_dry_open_ratio"] == 0.0
    assert no_core["reject_reasons"] == [{"reason": "trade_disabled", "count": 1}]

    no_expensive = segments[(24, "NO", "expensive")]
    assert no_expensive["signal_count"] == 1
    assert no_expensive["dry_ordered_signals"] == 1
    assert no_expensive["live_ordered_signals"] == 1
    assert no_expensive["live_opened_signals"] == 1
    assert no_expensive["live_dry_open_ratio"] == 1.0
    assert no_expensive["reject_reasons"] == []

    assert summary["dry_only_keys"] == [("Singapore", "2026-04-22", "32°C", "YES", 24, "lotto")]


def test_collect_dry_live_segment_gap_groups_segment_reject_reasons(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_lotto_gap_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-22', 24, '33°C', 'NO', 'ols', 0.55)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (2, ?, 'Singapore', '2026-04-22', 24, '34°C', 'NO', 'ols', 0.58)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (3, ?, 'Singapore', '2026-04-22', 24, '35°C', 'NO', 'ols', 0.52)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Singapore', '2026-04-22', '33°C', 'NO', 0.45, 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 2, ?, ?, 'Singapore', '2026-04-22', '34°C', 'NO', 0.42, 'rejected', 'duplicate_order_exists', NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (12, 3, ?, ?, 'Singapore', '2026-04-22', '35°C', 'NO', 0.47, 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.commit()

        with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_CITIES", {"Singapore"}):
            with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36):
                summary = validate_v2_execution.collect_dry_live_segment_gap(conn, 24)
    finally:
        conn.close()

    segments = {(row["lead_hours"], row["side"], row["tier"]): row for row in summary["segments"]}

    no_core = segments[(24, "NO", "core")]
    assert no_core["live_rejected_signals"] == 3
    assert no_core["reject_reasons"] == [
        {"reason": "trade_disabled", "count": 2},
        {"reason": "duplicate_order_exists", "count": 1},
    ]


def test_collect_xgb_live_policy_summary_groups_band_reasons(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_lotto_gap_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-22', 24, '33°C', 'NO', 'xgb', 0.25)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (2, ?, 'Singapore', '2026-04-22', 24, '34°C', 'NO', 'xgb', 0.40)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (3, ?, 'Singapore', '2026-04-22', 24, '35°C', 'NO', 'xgb', 0.35)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Singapore', '2026-04-22', '33°C', 'NO', 0.75, 'rejected', 'live_no_70_85c_block', NULL, 'live')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 2, ?, ?, 'Singapore', '2026-04-22', '34°C', 'NO', 0.60, 'new', NULL, NULL, 'live')",
            (now, now),
        )
        conn.commit()

        with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_CITIES", {"Singapore"}):
            with patch.object(validate_v2_execution.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36):
                summary = validate_v2_execution.collect_xgb_live_policy_summary(conn, 24)
    finally:
        conn.close()

    rows = {
        (row["lead_hours"], row["tier"], row["outcome"], row["reason"]): row["count"]
        for row in summary["rows"]
    }
    assert rows[(24, "expensive", "rejected", "live_no_70_85c_block")] == 1
    assert rows[(24, "mid", "accepted_or_pending", "new")] == 1
    assert rows[(24, "mid", "emitted_no_live_order", "no_live_order")] == 1


def test_probation_city_readiness_uses_primary_station_era5_key(tmp_path):
    db_path = tmp_path / "weather.db"
    conn = sqlite3.connect(db_path)
    try:
        _create_probation_readiness_tables(conn)
        conn.executemany(
            "INSERT INTO nwp_forecasts VALUES ('Lagos', ?)",
            [(1.0,) for _ in range(1001)],
        )
        conn.executemany(
            "INSERT INTO station_daily VALUES ('DNMM_ERA5', 'era5')",
            [() for _ in range(20001)],
        )
        conn.executemany("INSERT INTO wu_daily VALUES ('Lagos')", [() for _ in range(31)])
        conn.commit()
    finally:
        conn.close()

    def _conn(_tier):
        test_conn = sqlite3.connect(db_path)
        test_conn.row_factory = sqlite3.Row
        return test_conn

    with patch.object(check_probation_city_readiness, "get_conn", side_effect=_conn):
        rows = check_probation_city_readiness.collect_readiness(["Lagos"])

    assert len(rows) == 1
    assert rows[0].city == "Lagos"
    assert rows[0].primary_station == "DNMM"
    assert rows[0].era5_rows == 20001
    assert rows[0].atmospheric_pct == 100.0
    assert rows[0].ready is True


def test_probation_city_readiness_main_returns_nonzero_for_incomplete_city(tmp_path, capsys):
    db_path = tmp_path / "weather.db"
    conn = sqlite3.connect(db_path)
    try:
        _create_probation_readiness_tables(conn)
        conn.execute("INSERT INTO nwp_forecasts VALUES ('Lagos', NULL)")
        conn.commit()
    finally:
        conn.close()

    def _conn(_tier):
        test_conn = sqlite3.connect(db_path)
        test_conn.row_factory = sqlite3.Row
        return test_conn

    with patch.object(check_probation_city_readiness, "get_conn", side_effect=_conn):
        exit_code = check_probation_city_readiness.main(["--city", "Lagos"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "INCOMPLETE" in captured.out


def test_collect_xgb_shadow_coverage_summarizes_leads_and_dedupes_block_keys(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_xgb_shadow_tables(conn)
        conn.executemany(
            "INSERT INTO v2_signals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, now, "Singapore", "2026-04-22", 0, "32°C", "YES", "ols", None, None),
                (2, now, "Singapore", "2026-04-22", 24, "33°C", "NO", "ols", 1, 0),
                (3, now, "Singapore", "2026-04-22", 24, "33°C", "NO", "xgb", None, None),
                (4, now, "Seoul", "2026-04-22", 24, "34°C", "NO", "ols", 0, 1),
                (5, now, "Seoul", "2026-04-22", 24, "34°C", "NO", "xgb", None, None),
                (6, now, "Singapore", "2026-04-23", 48, "35°C", "YES", "ols", None, None),
                (7, now, "Singapore", "2026-04-23", 48, "35°C", "YES", "xgb", None, None),
                (8, now, "Singapore", "2026-04-23", 48, "36°C", "NO", "xgb", None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO v2_signal_blocks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, now, "Seoul", "2026-04-22", 24, "34°C", "NO", "xgb_disagree", "ols"),
                (2, now, "Seoul", "2026-04-22", 24, "34°C", "NO", "xgb_disagree", "ols"),
                (3, now, "Singapore", "2026-04-22", 24, "33°C", "NO", "xgb_disagree_shadow", "ols"),
                (4, now, "Singapore", "2026-04-23", 48, "36°C", "NO", "xgb_disagree", "ols"),
            ],
        )
        conn.commit()

        summary = validate_v2_execution.collect_xgb_shadow_coverage(conn, 48)
    finally:
        conn.close()

    leads = {row["lead_hours"]: row for row in summary["leads"]}

    d0 = leads[0]
    assert d0["lead_label"] == "D-0"
    assert d0["ols_signal_keys"] == 1
    assert d0["xgb_signal_keys"] == 0
    assert d0["matched_signal_keys"] == 0
    assert d0["ols_without_xgb_keys"] == 1
    assert d0["shadow_coverage_ratio"] == 0.0

    d1 = leads[24]
    assert d1["ols_signal_keys"] == 2
    assert d1["xgb_signal_keys"] == 2
    assert d1["matched_signal_keys"] == 2
    assert d1["ols_without_xgb_keys"] == 0
    assert d1["xgb_confirmed_keys"] == 1
    assert d1["xgb_disagree_state_keys"] == 1
    assert d1["active_block_keys"] == 1
    assert d1["mis_scoped_active_block_keys"] == 0
    assert d1["shadow_candidate_keys"] == 1

    d2 = leads[48]
    assert d2["ols_signal_keys"] == 1
    assert d2["xgb_signal_keys"] == 2
    assert d2["matched_signal_keys"] == 1
    assert d2["xgb_only_signal_keys"] == 1
    assert d2["active_block_keys"] == 0
    assert d2["mis_scoped_active_block_keys"] == 1

    assert summary["missing_shadow_keys"] == [(0, "Singapore", "2026-04-22", "32°C", "YES")]


def test_collect_yes_watch_summary_reports_live_dry_and_matched_keys(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    try:
        _create_yes_watch_tables(conn)
        conn.executemany(
            """INSERT INTO v2_orders (
                id, signal_id, ts, created_at, city, market_date, bucket, side,
                price, status, order_action, mode, lead_hours, signal_source
            ) VALUES (?, NULL, ?, ?, ?, ?, ?, 'YES', ?, ?, 'BUY', ?, ?, ?)""",
            [
                (1, now, now, "Singapore", "2026-04-22", "32°C", 0.08, "filled", "live", 24, "ols"),
                (2, now, now, "Singapore", "2026-04-23", "33°C", 0.25, "filled", "live", 24, "ols"),
                (3, now, now, "Singapore", "2026-04-24", "34°C", 0.07, "filled", "live", 0, "xgb"),
                (4, now, now, "Singapore", "2026-04-22", "32°C", 0.08, "filled", "dry", 24, "ols"),
                (5, now, now, "Singapore", "2026-04-23", "33°C", 0.25, "filled", "dry", 24, "ols"),
                (6, now, now, "Shanghai", "2026-04-23", "25°C", 0.05, "filled", "live", 24, "ols"),
                (7, now, now, "Singapore", "2026-04-25", "35°C", 0.05, "filled", "live", 24, "ols"),
            ],
        )
        conn.executemany(
            """INSERT INTO v2_positions (
                id, order_id, city, market_date, bucket, side, entry_price, shares,
                cost_basis, status, pnl, mode, created_at
            ) VALUES (?, ?, ?, ?, ?, 'YES', ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    101,
                    1,
                    "Singapore",
                    "2026-04-22",
                    "32°C",
                    0.08,
                    125.0,
                    10.0,
                    "closed",
                    -10.0,
                    "live",
                    now,
                ),
                (
                    102,
                    2,
                    "Singapore",
                    "2026-04-23",
                    "33°C",
                    0.25,
                    80.0,
                    20.0,
                    "closed",
                    20.0,
                    "live",
                    now,
                ),
                (
                    103,
                    3,
                    "Singapore",
                    "2026-04-24",
                    "34°C",
                    0.07,
                    100.0,
                    7.0,
                    "open",
                    None,
                    "live",
                    now,
                ),
                (
                    104,
                    4,
                    "Singapore",
                    "2026-04-22",
                    "32°C",
                    0.08,
                    125.0,
                    10.0,
                    "closed",
                    15.0,
                    "dry",
                    now,
                ),
                (
                    105,
                    5,
                    "Singapore",
                    "2026-04-23",
                    "33°C",
                    0.25,
                    80.0,
                    20.0,
                    "closed",
                    -20.0,
                    "dry",
                    now,
                ),
                (
                    106,
                    6,
                    "Shanghai",
                    "2026-04-23",
                    "25°C",
                    0.05,
                    100.0,
                    5.0,
                    "closed",
                    95.0,
                    "live",
                    now,
                ),
                (
                    107,
                    7,
                    "Singapore",
                    "2026-04-25",
                    "35°C",
                    0.05,
                    100.0,
                    5.0,
                    "closed",
                    95.0,
                    "live",
                    now,
                ),
            ],
        )
        conn.commit()

        summary = validate_v2_execution.collect_yes_watch_summary(
            conn,
            min_market_date="2026-04-22",
            live_cities={"Singapore"},
        )
    finally:
        conn.close()

    overall = {row["mode"]: row for row in summary["overall"]}
    live = overall["live"]
    assert live["opened_count"] == 4
    assert live["closed_count"] == 3
    assert live["open_count"] == 1
    assert live["resolved_dates"] == 3
    assert live["pnl"] == 105.0
    assert live["profit_factor"] == 11.5
    assert live["win_rate"] == 2 / 3
    assert live["roi"] == 105.0 / 35.0

    dry = overall["dry"]
    assert dry["opened_count"] == 2
    assert dry["closed_count"] == 2
    assert dry["pnl"] == -5.0

    live_cities = [row for row in summary["by_city"] if row["mode"] == "live"]
    assert [row["city"] for row in live_cities] == ["Singapore"]

    segments = {
        (row["mode"], row["lead_hours"], row["tier"], row["signal_source"]): row
        for row in summary["by_segment"]
    }
    assert segments[("live", 0, "lotto", "xgb")]["opened_count"] == 1
    assert segments[("live", 24, "core", "ols")]["pnl"] == 20.0
    assert segments[("live", 24, "lotto", "ols")]["pnl"] == 85.0

    matched = summary["matched"]
    assert matched["matched_key_count"] == 2
    assert matched["live_pnl"] == 10.0
    assert matched["dry_pnl"] == -5.0
    assert matched["live_minus_dry_pnl"] == 15.0
    assert matched["live_worse_key_count"] == 1
    assert matched["keys"][0] == {
        "city": "Singapore",
        "market_date": "2026-04-22",
        "bucket": "32°C",
        "side": "YES",
        "lead_hours": 24,
        "lead_label": "D-1",
        "live_pnl": -10.0,
        "dry_pnl": 15.0,
        "live_minus_dry_pnl": -25.0,
        "live_positions": 1,
        "dry_positions": 1,
    }


def test_replay_no_only_policy_slices_drop_70_85c_and_prefer_ols():
    ols_mid = _replay_row(
        bucket="24°C", source="ols", entry_price=0.60, xgb_confirmed=1, xgb_disagree=0
    )
    ols_expensive = _replay_row(
        bucket="25°C", source="ols", entry_price=0.75, xgb_confirmed=1, xgb_disagree=0
    )
    ols_missing_confirm = _replay_row(bucket="26°C", source="ols", entry_price=0.60)
    xgb_same_key = _replay_row(bucket="24°C", source="xgb", entry_price=0.60, pnl=7.0)
    xgb_expensive = _replay_row(bucket="27°C", source="xgb", entry_price=0.75)
    xgb_extreme = _replay_row(bucket="28°C", source="xgb", entry_price=0.90, pnl=-5.0)

    slices = replay_no_only_policy.policy_slices(
        [ols_mid, ols_expensive, ols_missing_confirm, xgb_same_key, xgb_expensive, xgb_extreme]
    )

    assert slices["ols_confirmed_no_xgb_additive"] == [ols_mid]
    assert slices["xgb_d1_no_capped_additive"] == [xgb_same_key, xgb_extreme]
    assert slices["active_live_ols_confirmed_plus_capped_xgb"] == [ols_mid, xgb_extreme]


def test_replay_no_only_policy_loads_live_city_scope_with_bound_json(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """CREATE TABLE v2_signals (
                id INTEGER PRIMARY KEY,
                ts TEXT,
                city TEXT,
                market_date TEXT,
                lead_hours INTEGER,
                bucket TEXT,
                side TEXT,
                signal_source TEXT,
                mkt_prob REAL,
                size_usd REAL,
                xgb_confirmed INTEGER,
                xgb_disagree INTEGER
            )"""
        )
        conn.execute("CREATE TABLE wu_daily (city TEXT, date TEXT, max_temp REAL)")
        for idx, city in enumerate(["Istanbul", "NotLive"], start=1):
            conn.execute(
                """INSERT INTO v2_signals
                   (id, ts, city, market_date, lead_hours, bucket, side, signal_source,
                    mkt_prob, size_usd, xgb_confirmed, xgb_disagree)
                   VALUES (?, '2026-04-22T12:00:00+00:00', ?, '2026-04-22', 24,
                           '24°C', 'NO', 'ols', 0.40, 10.0, 1, 0)""",
                [idx, city],
            )
            conn.execute(
                "INSERT INTO wu_daily VALUES (?, '2026-04-22', 30.0)",
                [city],
            )
        conn.commit()
    finally:
        conn.close()

    def _conn(_tier):
        return sqlite3.connect(db_path)

    with (
        patch.object(replay_no_only_policy, "get_conn", side_effect=_conn),
        patch.object(replay_no_only_policy.v2cfg, "V2_LIVE_ALLOCATIONS", {"Istanbul": 1.0}),
    ):
        rows = replay_no_only_policy.load_resolved_no_rows("2026-04-07")

    assert [row.city for row in rows] == ["Istanbul"]


def test_replay_no_only_policy_summary_reports_pf_and_roi():
    rows = [
        _replay_row(bucket="24°C", source="ols", entry_price=0.60, pnl=15.0),
        _replay_row(bucket="25°C", source="ols", entry_price=0.60, pnl=-5.0),
    ]

    summary = replay_no_only_policy.summarize(rows)

    assert summary["n"] == 2
    assert summary["resolved_dates"] == 1
    assert summary["profit_factor"] == 3.0
    assert summary["pnl"] == 10.0
    assert summary["roi"] == 0.5
