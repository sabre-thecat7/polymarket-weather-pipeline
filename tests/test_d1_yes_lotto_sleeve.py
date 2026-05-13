import asyncio
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


def _run(coro):
    return asyncio.run(coro)


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _create_full_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            reject_reason TEXT,
            execution_algo TEXT,
            lead_hours INTEGER,
            repost_count INTEGER,
            attempt_started_at TEXT,
            updated_at TEXT,
            execution_stage TEXT,
            terminal_reason TEXT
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
            cost_basis REAL,
            status TEXT,
            mode TEXT,
            pnl REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            fill_ts TEXT,
            shares_filled REAL,
            fill_price REAL
        )"""
    )
    conn.commit()


def _insert_order(conn: sqlite3.Connection, **overrides) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    row = {
        "id": 1,
        "ts": now,
        "created_at": now,
        "city": "Austin",
        "market_date": "2026-05-12",
        "bucket": "80-81",
        "side": "YES",
        "price": 0.08,
        "size_usd": 100.0,
        "shares": 1250.0,
        "edge": 0.04,
        "signal_source": "ols",
        "status": "filled",
        "mode": "dry",
        "reject_reason": None,
        "execution_algo": "passive_limit_yes_lotto",
        "lead_hours": 18,
        "repost_count": 0,
        "attempt_started_at": now,
        "updated_at": now,
        "execution_stage": "passive",
        "terminal_reason": None,
    }
    row.update(overrides)
    conn.execute(
        """INSERT INTO v2_orders (
            id, ts, created_at, city, market_date, bucket, side, price, size_usd,
            shares, edge, signal_source, status, mode, reject_reason,
            execution_algo, lead_hours, repost_count, attempt_started_at, updated_at,
            execution_stage, terminal_reason
        ) VALUES (
            :id, :ts, :created_at, :city, :market_date, :bucket, :side, :price,
            :size_usd, :shares, :edge, :signal_source, :status, :mode,
            :reject_reason, :execution_algo, :lead_hours, :repost_count,
            :attempt_started_at, :updated_at, :execution_stage, :terminal_reason
        )""",
        row,
    )


def _seed_full_report_db(db_path: Path) -> None:
    conn = _connect(db_path)
    _create_full_schema(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    old = (now - timedelta(hours=72)).isoformat()

    _insert_order(conn, id=1, city="Austin", signal_source="ols", size_usd=100.0)
    _insert_order(
        conn,
        id=2,
        city="Toronto",
        signal_source="xgb",
        execution_algo=None,
        price=0.09,
        lead_hours=24,
        size_usd=50.0,
    )
    _insert_order(
        conn,
        id=3,
        city="Chicago",
        price=0.12,
        size_usd=25.0,
        status="rejected",
        reject_reason="yes_lotto_global_cap",
        execution_algo="d1_yes_lotto_limit_escalation",
    )
    _insert_order(
        conn,
        id=4,
        city="Chicago",
        signal_source="ols",
        execution_algo=None,
        price=0.05,
        lead_hours=13,
        size_usd=200.0,
        status="acked",
    )
    _insert_order(
        conn,
        id=5,
        city="Dallas",
        size_usd=30.0,
        status="cancelled",
        repost_count=2,
    )
    _insert_order(conn, id=6, side="NO", price=0.05, lead_hours=18, execution_algo=None)
    _insert_order(conn, id=7, execution_algo=None, price=0.11, lead_hours=18)
    _insert_order(conn, id=8, execution_algo=None, price=0.08, lead_hours=30)
    _insert_order(conn, id=9, mode="live", city="Austin", size_usd=40.0)
    _insert_order(conn, id=10, created_at=old, ts=old, size_usd=500.0)

    conn.executemany(
        """INSERT INTO v2_positions
           (order_id, city, market_date, bucket, side, cost_basis, status, mode, pnl)
           VALUES (?, ?, '2026-05-12', '80-81', 'YES', ?, 'closed', ?, ?)""",
        [
            (1, "Austin", 100.0, "dry", 80.0),
            (2, "Toronto", 50.0, "dry", -50.0),
            (9, "Austin", 40.0, "live", 20.0),
        ],
    )
    conn.executemany(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price) VALUES (?, ?, ?, ?)",
        [(1, now.isoformat(), 1250.0, 0.08), (2, now.isoformat(), 555.0, 0.09)],
    )
    conn.commit()
    conn.close()


def test_d1_yes_lotto_metrics_report_writes_json_payload(tmp_path, capsys):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    _seed_full_report_db(db_path)

    exit_code = report_d1_yes_lotto_metrics.main(
        ["--trading-db-path", str(db_path), "--mode", "dry", "--hours", "48", "--json"]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) >= {"summary", "by_city", "by_source", "reject_reasons"}
    summary = payload["summary"]
    assert summary["order_count"] == 5
    assert summary["filled_count"] == 2
    assert summary["rejected_count"] == 1
    assert summary["open_count"] == 1
    assert summary["cancel_count"] == 1
    assert summary["fill_count"] == 2
    assert summary["repost_count"] == 2
    assert summary["net_pnl"] == 30.0
    assert summary["gross_profit"] == 80.0
    assert summary["gross_loss"] == 50.0
    assert summary["profit_factor"] == 1.6
    assert summary["cap_used_usd"] == 350.0
    assert summary["cap_limit_usd"] == 1500.0
    assert round(summary["cap_usage_pct"], 1) == 23.3
    assert payload["reject_reasons"] == [
        {"reason": "yes_lotto_global_cap", "count": 1, "size_usd": 25.0}
    ]
    assert {row["city"]: row["order_count"] for row in payload["by_city"]} == {
        "Chicago": 2,
        "Austin": 1,
        "Dallas": 1,
        "Toronto": 1,
    }
    assert {row["source"]: row["order_count"] for row in payload["by_source"]} == {
        "ols": 4,
        "xgb": 1,
    }


def test_d1_yes_lotto_metrics_report_direct_script_help_runs():
    repo_root = Path(__file__).resolve().parents[1]

    result = subprocess.run(
        [sys.executable, "scripts/report_d1_yes_lotto_metrics.py", "--help"],
        cwd=repo_root,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "Report D1 YES lotto sleeve metrics" in result.stdout


def test_d1_yes_lotto_metrics_report_writes_markdown(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    output_path = tmp_path / "report.md"
    _seed_full_report_db(db_path)

    exit_code = report_d1_yes_lotto_metrics.main(
        [
            "--trading-db-path",
            str(db_path),
            "--mode",
            "dry",
            "--hours",
            "48",
            "--output",
            str(output_path),
        ]
    )

    assert exit_code == 0
    report = output_path.read_text()
    assert "# D1 YES Lotto Metrics" in report
    assert "| Orders | 5 |" in report
    assert "| Net PnL | 30.0 |" in report
    assert "| Profit factor | 1.6 |" in report
    assert "yes_lotto_global_cap" in report
    assert "Chicago" in report


def test_d1_yes_lotto_metrics_report_handles_missing_optional_columns(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "minimal.db"
    conn = _connect(db_path)
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER
        )"""
    )
    conn.execute(
        "INSERT INTO v2_orders (id, ts, side, price, size_usd, status, mode, lead_hours) "
        "VALUES (1, ?, 'YES', 0.08, 10.0, 'filled', 'dry', 18)",
        [datetime.now(timezone.utc).replace(microsecond=0).isoformat()],
    )
    conn.commit()
    conn.close()

    payload = report_d1_yes_lotto_metrics.build_report(db_path, mode="dry", hours=48)

    assert payload["summary"]["order_count"] == 0
    assert payload["summary"]["net_pnl"] == 0.0
    assert payload["summary"]["fill_count"] == 0
    assert payload["summary"]["repost_count"] is None
    assert payload["by_city"] == []
    assert payload["by_source"] == []
    assert payload["reject_reasons"] == []
    assert payload["terminal_reasons"] == []
    assert payload["execution_stages"] == []


def test_d1_yes_lotto_metrics_exposes_execution_quality(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    conn = _connect(db_path)
    _create_full_schema(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    old = now - timedelta(seconds=180)

    _insert_order(
        conn,
        id=1,
        mode="live",
        status="cancelled",
        execution_stage="improve_2",
        terminal_reason="cancel_stale",
        attempt_started_at=old.isoformat(),
        updated_at=now.isoformat(),
        repost_count=2,
    )
    _insert_order(
        conn,
        id=2,
        mode="live",
        status="filled",
        execution_stage="cross",
        terminal_reason="filled",
        price=0.09,
        size_usd=9.0,
        attempt_started_at=old.isoformat(),
        updated_at=now.isoformat(),
    )
    conn.execute(
        """INSERT INTO v2_positions
           (order_id, city, market_date, bucket, side, cost_basis, status, mode, pnl)
           VALUES (2, 'Austin', '2026-05-12', '80-81', 'YES', 9.0, 'closed', 'live', 1.0)"""
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price) VALUES (?, ?, ?, ?)",
        (2, now.isoformat(), 100.0, 0.09),
    )
    conn.commit()
    conn.close()

    payload = report_d1_yes_lotto_metrics.build_report(db_path, mode="live", hours=48)

    summary = payload["summary"]
    assert summary["cross_fill_count"] == 1
    assert summary["passive_fill_count"] == 0
    assert summary["cancelled_unfilled_count"] == 1
    assert summary["avg_cancel_age_s"] == 180.0
    assert payload["terminal_reasons"] == [
        {"reason": "cancel_stale", "count": 1, "size_usd": 100.0},
        {"reason": "filled", "count": 1, "size_usd": 9.0},
    ]
    assert payload["execution_stages"] == [
        {"stage": "cross", "count": 1, "size_usd": 9.0},
        {"stage": "improve_2", "count": 1, "size_usd": 100.0},
    ]


def test_d1_yes_lotto_metrics_counts_cancelled_partial_fill_as_passive_fill(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    conn = _connect(db_path)
    _create_full_schema(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    old = now - timedelta(seconds=180)

    _insert_order(
        conn,
        id=1,
        mode="live",
        status="cancelled",
        execution_stage="improve_2",
        terminal_reason="partial_then_cancel",
        attempt_started_at=old.isoformat(),
        updated_at=now.isoformat(),
        repost_count=2,
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price) VALUES (?, ?, ?, ?)",
        (1, now.isoformat(), 25.0, 0.08),
    )
    conn.commit()
    conn.close()

    payload = report_d1_yes_lotto_metrics.build_report(db_path, mode="live", hours=48)

    summary = payload["summary"]
    assert summary["filled_count"] == 1
    assert summary["fill_count"] == 1
    assert summary["partial_fill_count"] == 1
    assert summary["cancelled_partial_fill_count"] == 1
    assert summary["cross_fill_count"] == 0
    assert summary["passive_fill_count"] == 1
    assert summary["cancelled_unfilled_count"] == 0
    assert summary["cap_used_usd"] == 2.0
    assert payload["by_city"][0]["filled_count"] == 1
    assert payload["by_city"][0]["cap_used_usd"] == 2.0


def test_d1_yes_lotto_metrics_unions_status_filled_and_fill_rows(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    conn = _connect(db_path)
    _create_full_schema(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    _insert_order(conn, id=1, mode="live", status="filled", size_usd=10.0)
    _insert_order(
        conn,
        id=2,
        mode="live",
        status="cancelled",
        size_usd=10.0,
        terminal_reason="partial_then_cancel",
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price) VALUES (?, ?, ?, ?)",
        (2, now.isoformat(), 25.0, 0.08),
    )
    conn.commit()
    conn.close()

    payload = report_d1_yes_lotto_metrics.build_report(db_path, mode="live", hours=48)

    summary = payload["summary"]
    assert summary["filled_count"] == 2
    assert summary["fill_count"] == 1
    assert summary["partial_fill_count"] == 1
    assert summary["cancelled_partial_fill_count"] == 1
    assert summary["cap_used_usd"] == 12.0


def test_d1_yes_lotto_metrics_counts_any_improve_stage_as_passive_fill(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    conn = _connect(db_path)
    _create_full_schema(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    _insert_order(
        conn,
        id=1,
        mode="live",
        status="filled",
        execution_stage="improve_5",
        size_usd=10.0,
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price) VALUES (?, ?, ?, ?)",
        (1, now.isoformat(), 100.0, 0.08),
    )
    conn.commit()
    conn.close()

    payload = report_d1_yes_lotto_metrics.build_report(db_path, mode="live", hours=48)

    assert payload["summary"]["passive_fill_count"] == 1


def test_d1_yes_lotto_budget_loader_is_separate_from_d1_no(tmp_path):
    from v2.signal_engine import SignalEngine

    db_path = tmp_path / "trading.db"
    conn = _connect(db_path)
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            status TEXT,
            mode TEXT,
            signal_source TEXT,
            execution_algo TEXT,
            lead_hours INTEGER
        )"""
    )
    conn.execute("CREATE TABLE v2_positions (order_id INTEGER, status TEXT)")
    rows = [
        (1, "Austin", "2099-01-02", "99+", "YES", 0.08, 100.0, "filled", "live", "ols", None, 24),
        (
            2,
            "Chicago",
            "2099-01-02",
            "99+",
            "YES",
            0.09,
            50.0,
            "acked",
            "live",
            "xgb",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (3, "Austin", "2099-01-02", "99+", "NO", 0.08, 900.0, "filled", "live", "ols", None, 24),
        (4, "Austin", "2099-01-02", "99+", "YES", 0.08, 75.0, "filled", "dry", "ols", None, 24),
        (5, "Austin", "2099-01-02", "99+", "YES", 0.08, 60.0, "filled", "live", "ols", None, 24),
    ]
    conn.executemany(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, size_usd, status, mode,
            signal_source, execution_algo, lead_hours
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.execute("INSERT INTO v2_positions (order_id, status) VALUES (5, 'closed')")
    conn.commit()

    with patch("v2.signal_engine.get_conn", return_value=conn):
        total, city_total, count = SignalEngine._load_d1_yes_lotto_deployed(
            "Austin", "2099-01-02", "live"
        )

    assert total == 150.0
    assert city_total == 100.0
    assert count == 2
    conn.close()


def test_d1_yes_lotto_metrics_report_live_mode(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    _seed_full_report_db(db_path)

    payload = report_d1_yes_lotto_metrics.build_report(db_path, mode="live", hours=48)

    assert payload["summary"]["order_count"] == 1
    assert payload["summary"]["net_pnl"] == 20.0
    assert payload["by_city"][0]["city"] == "Austin"


def test_dashboard_api_exposes_d1_yes_lotto_summary(tmp_path):
    import dashboard_v2_api

    db_path = tmp_path / "trading.db"
    conn = _connect(db_path)
    _create_full_schema(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    old = now - timedelta(seconds=180)

    _insert_order(
        conn,
        id=1,
        mode="live",
        status="cancelled",
        execution_stage="improve_2",
        terminal_reason="cancel_stale",
        attempt_started_at=old.isoformat(),
        updated_at=now.isoformat(),
        repost_count=2,
    )
    _insert_order(
        conn,
        id=2,
        mode="live",
        status="filled",
        execution_stage="cross",
        terminal_reason="filled",
        price=0.09,
        size_usd=9.0,
        attempt_started_at=old.isoformat(),
        updated_at=now.isoformat(),
    )
    conn.execute(
        """INSERT INTO v2_positions
           (order_id, city, market_date, bucket, side, cost_basis, status, mode, pnl)
           VALUES (2, 'Austin', '2026-05-12', '80-81', 'YES', 9.0, 'closed', 'live', 1.0)"""
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price) VALUES (?, ?, ?, ?)",
        (2, now.isoformat(), 100.0, 0.09),
    )
    conn.commit()
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.d1_yes_lotto_metrics(mode="live", hours=48))

    assert payload["summary"]["order_count"] == 2
    assert payload["summary"]["cross_fill_count"] == 1
    assert payload["summary"]["passive_fill_count"] == 0
    assert payload["summary"]["cancelled_unfilled_count"] == 1
    assert payload["summary"]["avg_cancel_age_s"] == 180.0
    assert payload["summary"]["partial_fill_count"] == 0
    assert payload["summary"]["cancelled_partial_fill_count"] == 0
    assert payload["terminal_reasons"][0]["reason"] == "cancel_stale"
    assert payload["execution_stages"][0]["stage"] == "cross"


def test_dashboard_d1_yes_lotto_empty_payload_matches_cap_source():
    import dashboard_v2_api

    payload = dashboard_v2_api._empty_d1_yes_lotto_payload(mode="live", hours=24)

    assert (
        payload["summary"]["cap_usage_source"]
        == "v2_orders.size_usd plus v2_fills for cancelled partials"
    )
    assert payload["summary"]["partial_fill_count"] == 0
    assert payload["summary"]["cancelled_partial_fill_count"] == 0


def test_dashboard_static_labels_d1_yes_lotto_panel():
    html = Path("static/dashboard.html").read_text(encoding="utf-8")

    assert "D1 YES Lotto" in html
    assert "/api/d1-yes-lotto-metrics" in html
    assert "d1-yes-lotto-orders" in html
    assert "Cap Usage" in html
