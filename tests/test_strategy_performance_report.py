import sqlite3

from scripts.report_strategy_performance import build_report_from_conn, format_markdown


def _make_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            price REAL,
            edge REAL,
            order_action TEXT,
            created_at TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            status TEXT,
            mode TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            cost_basis REAL,
            pnl REAL,
            exit_strategy TEXT,
            created_at TEXT
        );
        """
    )
    return conn


def _insert_order(conn, order_id, source, lead, price, edge, created_at):
    conn.execute(
        """INSERT INTO v2_orders
           (id, signal_source, model_variant, lead_hours, price, edge, order_action, created_at)
           VALUES (?, ?, ?, ?, ?, ?, 'BUY', ?)""",
        (order_id, source, f"{source}_base", lead, price, edge, created_at),
    )


def _insert_position(
    conn,
    position_id,
    order_id,
    status,
    mode,
    side,
    pnl,
    exit_strategy,
    created_at,
):
    conn.execute(
        """INSERT INTO v2_positions
           (id, order_id, status, mode, city, market_date, bucket, side, entry_price,
            cost_basis, pnl, exit_strategy, created_at)
           VALUES (?, ?, ?, ?, ?, '2026-05-26', '30°C', ?, 0.20, 10.0, ?, ?, ?)""",
        (
            position_id,
            order_id,
            status,
            mode,
            f"City {position_id}",
            side,
            pnl,
            exit_strategy,
            created_at,
        ),
    )


def test_strategy_performance_report_groups_xgb_d0_tp_and_ols_d1_d2():
    conn = _make_conn()
    now = "2026-05-26T12:00:00+00:00"
    created = "2026-05-26T10:00:00+00:00"

    _insert_order(conn, 1, "xgb", 0, 0.20, 0.12, created)
    _insert_position(conn, 1, 1, "closed", "live", "NO", 12.0, "d0_xgb_no_fixed_tp", created)
    _insert_order(conn, 2, "xgb", 0, 0.08, 0.13, created)
    _insert_position(
        conn, 2, 2, "closed", "live", "YES", -4.0, "d0_xgb_yes_lotto_fixed_tp", created
    )
    _insert_order(conn, 3, "ols", 18, 0.62, 0.11, created)
    _insert_position(conn, 3, 3, "closed", "live", "NO", 6.0, "no_expensive", created)
    _insert_order(conn, 4, "ols", 35, 0.70, 0.16, created)
    _insert_position(conn, 4, 4, "closed", "live", "NO", -3.0, "no_expensive", created)
    _insert_order(conn, 5, "ols", 6, 0.30, 0.10, created)
    _insert_position(conn, 5, 5, "closed", "live", "NO", 99.0, "ignored", created)

    report = build_report_from_conn(conn, mode="live", hours=24, now=now)

    by_family = {row["family"]: row for row in report["by_family"]}
    assert by_family["XGB D0 fixed TP"]["pnl"] == 8.0
    assert by_family["XGB D0 fixed TP"]["pf"] == 3.0
    assert by_family["OLS D1"]["pnl"] == 6.0
    assert by_family["OLS D1"]["pf"] == "inf"
    assert by_family["OLS D2"]["pnl"] == -3.0
    assert by_family["OLS D2"]["pf"] == 0.0

    markdown = format_markdown(report)
    assert "XGB D0 fixed TP" in markdown
    assert "OLS D1" in markdown
    assert "OLS D2" in markdown
    assert "$+8.00" in markdown
