import json
import sqlite3


def _make_conn(*, algo_column: str = "algo"):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        f"""CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            status TEXT,
            mode TEXT,
            {algo_column} TEXT,
            clob_order_id TEXT,
            order_hash TEXT,
            reject_reason TEXT,
            created_at TEXT,
            updated_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            status TEXT,
            mode TEXT,
            market_date TEXT,
            exit_ts TEXT,
            updated_at TEXT,
            created_at TEXT,
            pnl REAL
        )"""
    )
    return conn


def test_build_report_counts_live_order_blockers(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    conn.executemany(
        """INSERT INTO v2_orders(status, mode, algo, clob_order_id, order_hash, reject_reason, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        [
            (
                "sent",
                "live",
                "d0_xgb_running_max_limit_escalation",
                None,
                "0xhash",
                None,
                "2026-05-21T04:00:00Z",
            ),
            (
                "working",
                "live",
                "d0_xgb_running_max_limit_escalation",
                "0xclob",
                None,
                None,
                "2026-05-21T04:00:00Z",
            ),
            (
                "rejected",
                "live",
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "below_min_shares",
                "2026-05-21T04:00:00Z",
            ),
            (
                "working",
                "dry",
                "d0_xgb_running_max_limit_escalation",
                None,
                "0xdry",
                None,
                "2026-05-21T04:00:00Z",
            ),
        ],
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_cutoff", lambda hours: "2026-05-21T00:00:00Z")
    monkeypatch.setattr(report, "_d0_hash_only_stale_cutoff", lambda: "2026-05-21T04:05:00Z")
    monkeypatch.setattr(report, "_live_epoch_ts", lambda: "2026-05-21T00:00:00Z")

    payload = report.build_report(hours=24)

    assert payload["bankroll_live"] == report.config.LIVE_BANKROLL_START
    assert payload["drawdown_multiplier_live"] == 1.0
    assert payload["live_order_count"] == 3
    assert payload["d0_xgb_hash_only_live_count"] == 1
    assert payload["d0_xgb_hash_only_recent_count"] == 0
    assert payload["d0_xgb_sent_without_clob_count"] == 1
    assert payload["d0_xgb_sent_without_clob_recent_count"] == 0
    assert payload["below_min_shares_reject_count"] == 1
    assert payload["working_live_with_clob_count"] == 1


def test_build_report_counts_old_active_d0_blockers(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    conn.execute(
        """INSERT INTO v2_orders(status, mode, algo, clob_order_id, order_hash, reject_reason, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (
            "sent",
            "live",
            "d0_xgb_running_max_limit_escalation",
            "",
            "0xoldhash",
            None,
            "2026-05-19T04:00:00Z",
        ),
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_cutoff", lambda hours: "2026-05-21T00:00:00Z")
    monkeypatch.setattr(report, "_d0_hash_only_stale_cutoff", lambda: "2026-05-21T00:00:00Z")

    payload = report.build_report(hours=24)

    assert payload["live_order_count"] == 0
    assert payload["d0_xgb_hash_only_live_count"] == 1
    assert payload["d0_xgb_sent_without_clob_count"] == 1
    assert payload["green"] is False


def test_build_report_does_not_block_on_recent_hash_only_order(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    conn.execute(
        """INSERT INTO v2_orders(status, mode, algo, clob_order_id, order_hash, reject_reason, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (
            "sent",
            "live",
            "d0_xgb_running_max_limit_escalation",
            "",
            "0xrecenthash",
            None,
            "2026-05-21T04:03:00Z",
        ),
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_cutoff", lambda hours: "2026-05-21T00:00:00Z")
    monkeypatch.setattr(report, "_d0_hash_only_stale_cutoff", lambda: "2026-05-21T04:00:00Z")
    monkeypatch.setattr(report, "_live_epoch_ts", lambda: "2026-05-21T00:00:00Z")

    payload = report.build_report(hours=24)

    assert payload["d0_xgb_hash_only_live_count"] == 0
    assert payload["d0_xgb_hash_only_recent_count"] == 1
    assert payload["d0_xgb_sent_without_clob_count"] == 0
    assert payload["d0_xgb_sent_without_clob_recent_count"] == 1
    assert payload["green"] is True


def test_build_report_uses_updated_at_for_hash_only_staleness(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    conn.execute(
        """INSERT INTO v2_orders(status, mode, algo, clob_order_id, order_hash, reject_reason, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            "sent",
            "live",
            "d0_xgb_running_max_limit_escalation",
            "",
            "0xactivehash",
            None,
            "2026-05-21T04:00:00Z",
            "2026-05-21T04:06:00Z",
        ),
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_cutoff", lambda hours: "2026-05-21T00:00:00Z")
    monkeypatch.setattr(report, "_d0_hash_only_stale_cutoff", lambda: "2026-05-21T04:05:00Z")
    monkeypatch.setattr(report, "_live_epoch_ts", lambda: "2026-05-21T00:00:00Z")

    payload = report.build_report(hours=24)

    assert payload["d0_xgb_hash_only_live_count"] == 0
    assert payload["d0_xgb_hash_only_recent_count"] == 1
    assert payload["d0_xgb_sent_without_clob_count"] == 0
    assert payload["d0_xgb_sent_without_clob_recent_count"] == 1
    assert payload["green"] is True


def test_build_report_uses_execution_algo_when_present(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn(algo_column="execution_algo")
    conn.executemany(
        """INSERT INTO v2_orders(status, mode, execution_algo, clob_order_id, order_hash, reject_reason, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        [
            (
                "sent",
                "live",
                "d0_xgb_running_max_limit_escalation",
                "",
                "0xhash",
                None,
                "2026-05-21T04:00:00Z",
            ),
            ("sent", "live", "other_algo", "", "0xother", None, "2026-05-21T04:00:00Z"),
        ],
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_cutoff", lambda hours: "2026-05-21T00:00:00Z")
    monkeypatch.setattr(report, "_d0_hash_only_stale_cutoff", lambda: "2026-05-21T04:05:00Z")

    payload = report.build_report(hours=24)

    assert payload["live_order_count"] == 2
    assert payload["d0_xgb_hash_only_live_count"] == 1
    assert payload["d0_xgb_sent_without_clob_count"] == 1


def test_main_json_output(monkeypatch, capsys):
    import scripts.report_live_bankroll_state as report

    monkeypatch.setattr(
        report,
        "build_report",
        lambda hours: {"bankroll_live": 2500.0, "hours": hours},
    )

    assert report.main(["--hours", "2", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"bankroll_live": 2500.0, "hours": 2}


def test_build_report_degrades_on_missing_schema(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE v2_orders (status TEXT, mode TEXT)")
    conn.execute("CREATE TABLE v2_positions (status TEXT, mode TEXT)")
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)

    payload = report.build_report(hours=24)

    assert payload["schema_ok"] is False
    assert payload["bankroll_read_ok"] is False
    assert payload["green"] is False
    assert "v2_orders.created_at" in payload["schema_missing"]
    assert "v2_positions.pnl" in payload["schema_missing"]


def test_build_report_degrades_when_algo_identity_column_missing(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            status TEXT,
            mode TEXT,
            clob_order_id TEXT,
            order_hash TEXT,
            reject_reason TEXT,
            created_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            status TEXT,
            mode TEXT,
            market_date TEXT,
            exit_ts TEXT,
            updated_at TEXT,
            created_at TEXT,
            pnl REAL
        )"""
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)

    payload = report.build_report(hours=24)

    assert payload["schema_ok"] is False
    assert payload["green"] is False
    assert "v2_orders.execution_algo_or_algo" in payload["schema_missing"]


def test_strict_live_bankroll_counts_post_epoch_close_for_prior_market_date(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    conn.execute(
        """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
           VALUES (?,?,?,?,?,?,?)""",
        (
            "closed",
            "live",
            "2026-05-20",
            "2026-05-21T05:00:00Z",
            "2026-05-21T05:00:00Z",
            "2026-05-20T23:00:00Z",
            -50.0,
        ),
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report.v2cfg, "V2_LIVE_BANKROLL_EPOCH_TS", "2026-05-21T04:00:00Z")

    payload = report.build_report(hours=24)

    assert payload["bankroll_read_ok"] is True
    assert payload["bankroll_live"] == report.config.LIVE_BANKROLL_START - 50.0
    assert payload["drawdown_multiplier_live"] == 1.0
    assert payload["green"] is False


def test_build_report_rejects_default_or_invalid_live_epoch(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_live_epoch_ts", lambda: report.DEFAULT_LIVE_BANKROLL_EPOCH_TS)
    monkeypatch.setattr(
        report.v2cfg,
        "V2_LIVE_BANKROLL_EPOCH_TS",
        report.DEFAULT_LIVE_BANKROLL_EPOCH_TS,
    )

    default_payload = report.build_report(hours=24)

    assert default_payload["live_bankroll_epoch_configured"] is False
    assert default_payload["bankroll_read_ok"] is True
    assert default_payload["green"] is False

    conn = _make_conn()
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_live_epoch_ts", lambda: "not-a-date")

    invalid_payload = report.build_report(hours=24)

    assert invalid_payload["live_bankroll_epoch_configured"] is True
    assert invalid_payload["bankroll_read_ok"] is False
    assert invalid_payload["bankroll_error"] == "ValueError"
    assert invalid_payload["green"] is False


def test_below_min_reject_count_starts_at_live_epoch(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    conn.executemany(
        """INSERT INTO v2_orders(status, mode, algo, clob_order_id, order_hash, reject_reason, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        [
            (
                "rejected",
                "live",
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "below_min_shares",
                "2026-05-21T04:00:00Z",
            ),
            (
                "rejected",
                "live",
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "below_min_shares",
                "2026-05-21T06:00:00Z",
            ),
        ],
    )
    monkeypatch.setattr(report, "_open_trading_conn", lambda: conn)
    monkeypatch.setattr(report, "_cutoff", lambda hours: "2026-05-20T05:00:00Z")
    monkeypatch.setattr(report, "_live_epoch_ts", lambda: "2026-05-21T05:37:25Z")

    payload = report.build_report(hours=24)

    assert payload["issue_cutoff_ts"] == "2026-05-21T05:37:25Z"
    assert payload["below_min_shares_reject_count"] == 1


def test_live_epoch_uses_launchctl_fallback_when_env_default(monkeypatch):
    import scripts.report_live_bankroll_state as report

    class Completed:
        stdout = "2026-05-21T05:37:25Z\n"

    monkeypatch.setattr(
        report.v2cfg,
        "V2_LIVE_BANKROLL_EPOCH_TS",
        report.DEFAULT_LIVE_BANKROLL_EPOCH_TS,
    )
    monkeypatch.setattr(report.subprocess, "run", lambda *args, **kwargs: Completed())

    assert report._live_epoch_ts() == "2026-05-21T05:37:25Z"
