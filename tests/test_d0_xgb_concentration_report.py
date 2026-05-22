import sqlite3

import pytest

from scripts.report_d0_xgb_concentration import build_report_from_conns, render_markdown
from v2 import config as v2cfg

_CONNS: list[sqlite3.Connection] = []


@pytest.fixture(autouse=True)
def _close_conns():
    _CONNS.clear()
    yield
    for conn in _CONNS:
        conn.close()


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _CONNS.append(conn)
    return conn


def _setup_trading(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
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
            lead_hours INTEGER,
            execution_algo TEXT,
            condition_id TEXT,
            clob_token_id TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            order_action TEXT
        );
        CREATE TABLE v2_positions (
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
            created_at TEXT,
            mode TEXT,
            clob_token_id TEXT
        );
        """
    )


def _setup_market(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE market_snapshots (
            id INTEGER PRIMARY KEY,
            fetch_ts TEXT,
            condition_id TEXT,
            clob_token_yes TEXT,
            clob_token_no TEXT,
            yes_price REAL
        );
        """
    )


def _insert_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    city: str,
    side: str,
    bucket: str,
    price: float,
    shares: float,
    created_at: str,
    condition_id: str,
    token_id: str,
    edge: float = -0.16,
    market_date: str = "2026-05-22",
) -> None:
    conn.execute(
        """
        INSERT INTO v2_orders (
            id, created_at, city, market_date, bucket, side, price, size_usd,
            shares, edge, signal_source, status, mode, lead_hours, execution_algo,
            condition_id, clob_token_id, observed_max_source, observed_max_age_min,
            order_action
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'xgb', 'filled', 'live', 0, ?, ?, ?, 'metar', 10, 'BUY')
        """,
        (
            order_id,
            created_at,
            city,
            market_date,
            bucket,
            side,
            price,
            round(price * shares, 2),
            shares,
            edge,
            v2cfg.V2_D0_XGB_ALGO_NAME,
            condition_id,
            token_id,
        ),
    )


def _insert_position(
    conn: sqlite3.Connection,
    *,
    position_id: int,
    order_id: int,
    city: str,
    side: str,
    bucket: str,
    entry_price: float,
    shares: float,
    status: str,
    created_at: str,
    pnl: float | None = None,
    market_date: str = "2026-05-22",
    token_id: str = "tok-no",
) -> None:
    conn.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, mode, clob_token_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?)
        """,
        (
            position_id,
            order_id,
            city,
            market_date,
            bucket,
            side,
            entry_price,
            shares,
            round(entry_price * shares, 2),
            status,
            pnl,
            created_at,
            token_id,
        ),
    )


def _insert_snapshot(
    conn: sqlite3.Connection,
    *,
    condition_id: str,
    yes_token: str,
    no_token: str,
    yes_price: float,
    fetch_ts: str = "2026-05-22T01:00:00+00:00",
) -> None:
    conn.execute(
        """
        INSERT INTO market_snapshots (
            fetch_ts, condition_id, clob_token_yes, clob_token_no, yes_price
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (fetch_ts, condition_id, yes_token, no_token, yes_price),
    )


def test_concentration_report_prices_open_no_positions_from_latest_snapshot():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    trading.execute(
        """
        INSERT INTO v2_orders (
            id, created_at, city, market_date, bucket, side, price, size_usd,
            shares, edge, signal_source, status, mode, lead_hours, execution_algo,
            condition_id, clob_token_id
        )
        VALUES (
            1, '2026-05-22T00:00:00+00:00', 'Toronto', '2026-05-22',
            '15C', 'NO', 0.80, 80.0, 100, -0.16, 'xgb', 'filled',
            'live', 0, ?, 'cond-tor', 'tok-no'
        )
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    _insert_position(
        trading,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-22T00:01:00+00:00",
        token_id="tok-no",
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor",
        yes_token="tok-yes",
        no_token="tok-no",
        yes_price=0.99,
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    summary = report["summary"]
    assert summary["position_count"] == 1
    assert summary["open_count"] == 1
    assert summary["open_cost"] == 80.0
    assert summary["open_mtm"] == -79.0
    assert summary["mtm_pnl"] == -79.0
    assert summary["mtm_pf"] == 0.0

    toronto = report["city_rows"][0]
    assert toronto["city"] == "Toronto"
    assert toronto["total_pnl"] == -79.0
    assert toronto["no_open_cost"] == 80.0
    assert toronto["no_open_mtm"] == -79.0
    assert toronto["near_zero_open_count"] == 1


def test_concentration_report_sorts_cities_by_total_pnl_and_splits_side_exposure():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    _insert_order(
        trading,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        price=0.80,
        shares=100,
        created_at="2026-05-22T00:00:00+00:00",
        condition_id="cond-tor",
        token_id="tor-no",
    )
    _insert_position(
        trading,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-22T00:01:00+00:00",
        token_id="tor-no",
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor",
        yes_token="tor-yes",
        no_token="tor-no",
        yes_price=0.99,
    )

    _insert_order(
        trading,
        order_id=2,
        city="Mexico City",
        side="YES",
        bucket="25C",
        price=0.20,
        shares=100,
        created_at="2026-05-22T00:02:00+00:00",
        condition_id="cond-mex",
        token_id="mex-yes",
        edge=0.18,
    )
    _insert_position(
        trading,
        position_id=2,
        order_id=2,
        city="Mexico City",
        side="YES",
        bucket="25C",
        entry_price=0.20,
        shares=100,
        status="closed",
        created_at="2026-05-22T00:03:00+00:00",
        pnl=80.0,
        token_id="mex-yes",
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    assert [row["city"] for row in report["city_rows"]] == ["Toronto", "Mexico City"]
    assert report["summary"]["closed_pnl"] == 80.0
    assert report["summary"]["open_mtm"] == -79.0
    assert report["summary"]["mtm_pnl"] == 1.0
    assert report["summary"]["realized_pf"] is None
    assert report["summary"]["mtm_pf"] == 1.013

    toronto = report["city_rows"][0]
    assert toronto["no_open_cost"] == 80.0
    assert toronto["yes_open_cost"] == 0.0


def test_concentration_benchmark_shows_avoided_loss_and_missed_winner():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    for order_id, bucket, cost in [
        (1, "15C", 20.0),
        (2, "16C", 20.0),
        (3, "17C", 20.0),
        (4, "18C", 20.0),
    ]:
        shares = cost / 0.80
        token_id = f"tor-no-{order_id}"
        _insert_order(
            trading,
            order_id=order_id,
            city="Toronto",
            side="NO",
            bucket=bucket,
            price=0.80,
            shares=shares,
            created_at=f"2026-05-22T00:0{order_id}:00+00:00",
            condition_id=f"cond-tor-{order_id}",
            token_id=token_id,
        )
        _insert_position(
            trading,
            position_id=order_id,
            order_id=order_id,
            city="Toronto",
            side="NO",
            bucket=bucket,
            entry_price=0.80,
            shares=shares,
            status="open",
            created_at=f"2026-05-22T00:0{order_id}:30+00:00",
            token_id=token_id,
        )
        _insert_snapshot(
            market,
            condition_id=f"cond-tor-{order_id}",
            yes_token=f"tor-yes-{order_id}",
            no_token=token_id,
            yes_price=0.99,
        )

    _insert_order(
        trading,
        order_id=5,
        city="Mexico City",
        side="YES",
        bucket="25C",
        price=0.20,
        shares=100,
        created_at="2026-05-22T00:10:00+00:00",
        condition_id="cond-mex",
        token_id="mex-yes",
        edge=0.18,
    )
    _insert_position(
        trading,
        position_id=5,
        order_id=5,
        city="Mexico City",
        side="YES",
        bucket="25C",
        entry_price=0.20,
        shares=100,
        status="closed",
        created_at="2026-05-22T00:10:30+00:00",
        pnl=80.0,
        token_id="mex-yes",
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    baseline = report["benchmarks"]["baseline"]
    count_guard = report["benchmarks"]["max_cluster_open_count_3"]

    assert baseline["kept_count"] == 5
    assert baseline["skipped_count"] == 0
    assert baseline["mtm_pnl"] == 1.0

    assert count_guard["kept_count"] == 4
    assert count_guard["skipped_count"] == 1
    assert count_guard["skipped_loss_avoided"] == 19.75
    assert count_guard["missed_profit"] == 0.0
    assert count_guard["mtm_pnl"] == 20.75


def test_concentration_report_includes_old_open_positions_but_excludes_old_closed():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    _insert_order(
        trading,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        price=0.80,
        shares=100,
        created_at="2026-05-20T00:00:00+00:00",
        condition_id="cond-tor-old-open",
        token_id="tor-old-open-no",
        market_date="2026-05-20",
    )
    _insert_position(
        trading,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-20T00:01:00+00:00",
        market_date="2026-05-20",
        token_id="tor-old-open-no",
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor-old-open",
        yes_token="tor-old-open-yes",
        no_token="tor-old-open-no",
        yes_price=0.99,
    )
    _insert_order(
        trading,
        order_id=2,
        city="Toronto",
        side="YES",
        bucket="16C",
        price=0.20,
        shares=100,
        created_at="2026-05-20T00:02:00+00:00",
        condition_id="cond-tor-old-closed",
        token_id="tor-old-closed-yes",
        market_date="2026-05-20",
    )
    _insert_position(
        trading,
        position_id=2,
        order_id=2,
        city="Toronto",
        side="YES",
        bucket="16C",
        entry_price=0.20,
        shares=100,
        status="closed",
        created_at="2026-05-20T00:03:00+00:00",
        pnl=-20.0,
        market_date="2026-05-20",
        token_id="tor-old-closed-yes",
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    assert report["summary"]["position_count"] == 1
    assert report["summary"]["open_count"] == 1
    assert report["summary"]["closed_count"] == 0
    assert report["summary"]["open_mtm"] == -79.0
    assert report["cluster_rows"][0]["market_date"] == "2026-05-20"


def test_max_cluster_open_count_benchmark_ignores_closed_rows_for_open_cap():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    for order_id in range(1, 4):
        _insert_order(
            trading,
            order_id=order_id,
            city="Toronto",
            side="NO",
            bucket=f"{14 + order_id}C",
            price=0.20,
            shares=100,
            created_at=f"2026-05-22T00:0{order_id}:00+00:00",
            condition_id=f"cond-tor-closed-{order_id}",
            token_id=f"tor-closed-no-{order_id}",
        )
        _insert_position(
            trading,
            position_id=order_id,
            order_id=order_id,
            city="Toronto",
            side="NO",
            bucket=f"{14 + order_id}C",
            entry_price=0.20,
            shares=100,
            status="closed",
            created_at=f"2026-05-22T00:0{order_id}:30+00:00",
            pnl=10.0,
            token_id=f"tor-closed-no-{order_id}",
        )

    _insert_order(
        trading,
        order_id=4,
        city="Toronto",
        side="NO",
        bucket="18C",
        price=0.80,
        shares=100,
        created_at="2026-05-22T00:04:00+00:00",
        condition_id="cond-tor-open",
        token_id="tor-open-no",
    )
    _insert_position(
        trading,
        position_id=4,
        order_id=4,
        city="Toronto",
        side="NO",
        bucket="18C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-22T00:04:30+00:00",
        token_id="tor-open-no",
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor-open",
        yes_token="tor-open-yes",
        no_token="tor-open-no",
        yes_price=0.99,
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    count_guard = report["benchmarks"]["max_cluster_open_count_3"]
    assert count_guard["kept_count"] == 4
    assert count_guard["skipped_count"] == 0
    assert count_guard["mtm_pnl"] == -49.0


def test_concentration_report_cli_writes_json(tmp_path, monkeypatch):
    from scripts import report_d0_xgb_concentration as report_mod

    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)
    monkeypatch.setattr(
        report_mod, "get_conn", lambda name: trading if name == "trading" else market
    )

    output = tmp_path / "concentration.json"
    exit_code = report_mod.main(
        [
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "json",
            "--output",
            str(output),
            "--now",
            "2026-05-22T02:00:00+00:00",
        ]
    )

    assert exit_code == 0
    text = output.read_text()
    assert '"summary"' in text
    assert '"benchmarks"' in text


def test_concentration_markdown_includes_city_side_date_clusters():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    trading.execute(
        """
        INSERT INTO v2_orders (
            id, created_at, city, market_date, bucket, side, price, size_usd,
            shares, edge, signal_source, status, mode, lead_hours, execution_algo,
            condition_id, clob_token_id
        )
        VALUES (
            1, '2026-05-22T00:00:00+00:00', 'Toronto', '2026-05-22',
            '15C', 'NO', 0.80, 80.0, 100, -0.16, 'xgb', 'filled',
            'live', 0, ?, 'cond-tor', 'tok-no'
        )
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    _insert_position(
        trading,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-22T00:01:00+00:00",
        token_id="tok-no",
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor",
        yes_token="tok-yes",
        no_token="tok-no",
        yes_price=0.99,
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    markdown = render_markdown(report)

    assert "## City/Side/Date Clusters" in markdown
    assert "| Toronto | 2026-05-22 | NO | $-79.00 |" in markdown


def test_missing_market_price_is_unpriced_not_full_loss():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    _insert_order(
        trading,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        price=0.80,
        shares=100,
        created_at="2026-05-22T00:00:00+00:00",
        condition_id="cond-tor",
        token_id="tok-no",
    )
    _insert_position(
        trading,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-22T00:01:00+00:00",
        token_id="tok-no",
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    summary = report["summary"]
    assert summary["open_cost"] == 80.0
    assert summary["missing_price_count"] == 1
    assert summary["open_mtm"] == 0.0
    assert summary["mtm_pnl"] == 0.0
    assert summary["near_zero_open_count"] == 0
    assert summary["no_open_mtm"] == 0.0
    assert report["benchmarks"]["baseline"]["unpriced_count"] == 1
    assert report["benchmarks"]["baseline"]["mtm_pnl"] == 0.0


def test_concentration_loader_tolerates_optional_legacy_columns_missing():
    trading = _conn()
    market = _conn()
    trading.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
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
            lead_hours INTEGER,
            execution_algo TEXT,
            condition_id TEXT,
            clob_token_id TEXT
        );
        CREATE TABLE v2_positions (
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
            created_at TEXT,
            mode TEXT
        );
        """
    )
    _setup_market(market)
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, created_at, city, market_date, bucket, side, price, size_usd,
            shares, edge, signal_source, status, mode, lead_hours, execution_algo,
            condition_id, clob_token_id
        )
        VALUES (
            1, '2026-05-22T00:00:00+00:00', 'Toronto', '2026-05-22',
            '15C', 'NO', 0.80, 80.0, 100, -0.16, 'xgb', 'filled',
            'live', 0, ?, 'cond-tor', 'tok-no'
        )
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, mode
        )
        VALUES (1, 1, 'Toronto', '2026-05-22', '15C', 'NO', 0.80, 100, 80.0, 'open', NULL, '2026-05-22T00:01:00+00:00', 'live')
        """
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor",
        yes_token="tok-yes",
        no_token="tok-no",
        yes_price=0.99,
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    assert report["summary"]["position_count"] == 1
    assert report["summary"]["open_mtm"] == -79.0
