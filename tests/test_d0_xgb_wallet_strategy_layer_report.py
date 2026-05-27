import json
import sqlite3

import pytest

from scripts.report_d0_xgb_wallet_strategy_layer import (
    build_report_from_conn,
    format_markdown,
)
from v2 import config as v2cfg
from wallet_analytics.strategy_layer import ensure_wallet_strategy_schema


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            mode TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            lead_hours INTEGER,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            wallet_pattern_label TEXT,
            wallet_pattern_sample_count INTEGER,
            wallet_pattern_pf REAL,
            order_action TEXT,
            execution_algo TEXT,
            status TEXT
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
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            pnl REAL,
            created_at TEXT
        );
        """
    )
    ensure_wallet_strategy_schema(conn)


def _insert_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    city: str,
    side: str,
    bucket: str,
    price: float,
    edge: float,
    created_at: str = "2026-05-27T00:00:00+00:00",
    source: str = "metar",
    age_min: float = 5.0,
    execution_algo: str | None = v2cfg.V2_D0_XGB_ALGO_NAME,
    mode: str = "live",
    lead_hours: object = 0,
    wallet_pattern_label: str | None = None,
    wallet_pattern_sample_count: int | None = None,
    wallet_pattern_pf: float | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO v2_orders (
            id, created_at, mode, city, market_date, bucket, side, lead_hours,
            price, edge, signal_source, model_variant, observed_max_source,
            observed_max_age_min, wallet_pattern_label, wallet_pattern_sample_count,
            wallet_pattern_pf, order_action, execution_algo, status
        )
        VALUES (?, ?, ?, ?, '2026-05-27', ?, ?, ?, ?, ?, 'xgb',
                'xgb_base', ?, ?, ?, ?, ?, 'BUY', ?, 'filled')
        """,
        (
            order_id,
            created_at,
            mode,
            city,
            bucket,
            side,
            lead_hours,
            price,
            edge,
            source,
            age_min,
            wallet_pattern_label,
            wallet_pattern_sample_count,
            wallet_pattern_pf,
            execution_algo,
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
    cost_basis: float,
    pnl: float,
    created_at: str = "2026-05-27T00:01:00+00:00",
    status: str = "closed",
) -> None:
    conn.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, status, mode, city, market_date, bucket, side,
            entry_price, shares, cost_basis, exit_strategy, pnl, created_at
        )
        VALUES (?, ?, ?, 'live', ?, '2026-05-27', ?, ?, ?, ?, ?, 'd0_xgb_no_fixed_tp', ?, ?)
        """,
        (
            position_id,
            order_id,
            status,
            city,
            bucket,
            side,
            entry_price,
            shares,
            cost_basis,
            pnl,
            created_at,
        ),
    )


def test_report_groups_toronto_no_d0_xgb_strong_wallet_pattern() -> None:
    conn = _conn()
    _schema(conn)
    conn.execute(
        """
        INSERT INTO wallet_pattern_results (
            city, side, lead_label, price_band, bucket_shape, source_quality,
            sample_count, gross_profit, gross_loss, pnl, avoid_count, updated_at
        )
        VALUES (
            'Toronto', 'NO', 'D-0', 'expensive', 'exact_bucket', 'fresh',
            20, 80, 40, 40, 0, '2026-05-27T00:00:00+00:00'
        )
        """
    )
    _insert_order(
        conn,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="27C",
        price=0.76,
        edge=-0.16,
        wallet_pattern_label="wallet_pattern_strong",
        wallet_pattern_sample_count=20,
        wallet_pattern_pf=2.0,
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="27C",
        entry_price=0.76,
        shares=10,
        cost_basis=7.6,
        pnl=4.2,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["summary"]["closed"] == 1
    assert report["summary"]["pnl"] == 4.2
    assert report["summary"]["pf"] == "inf"
    assert report["by_wallet_pattern"][0]["value"] == "wallet_pattern_strong"
    assert report["by_wallet_pattern"][0]["pf"] == "inf"
    assert report["by_side"][0]["value"] == "NO"
    assert report["by_city"][0]["value"] == "Toronto"
    assert report["by_source"][0]["value"] == "metar"
    assert report["by_price_band"][0]["value"] == "expensive"
    assert report["by_edge_bucket"][0]["value"] == "15%+"
    assert report["by_wallet_pattern_source"][0]["value"] == "signal_time"


def test_report_marks_london_yes_without_pattern_as_unknown() -> None:
    conn = _conn()
    _schema(conn)
    _insert_order(
        conn,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        price=0.04,
        edge=0.18,
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        entry_price=0.04,
        shares=100,
        cost_basis=4.0,
        pnl=-4.0,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["by_wallet_pattern"][0]["value"] == "wallet_pattern_unknown"
    assert report["by_wallet_pattern"][0]["pnl"] == -4.0
    assert report["by_side"][0]["value"] == "YES"
    assert report["by_city"][0]["value"] == "London"
    assert report["by_wallet_pattern_source"][0]["value"] == "missing_signal_time"
    assert report["by_current_wallet_pattern"][0]["value"] == "wallet_pattern_unknown"


def test_report_prefers_signal_time_wallet_pattern_label_over_current_store() -> None:
    conn = _conn()
    _schema(conn)
    conn.execute(
        """
        INSERT INTO wallet_pattern_results (
            city, side, lead_label, price_band, bucket_shape, source_quality,
            sample_count, gross_profit, gross_loss, pnl, avoid_count, updated_at
        )
        VALUES (
            'Toronto', 'NO', 'D-0', 'expensive', 'exact_bucket', 'fresh',
            20, 80, 40, 40, 0, '2026-05-27T00:00:00+00:00'
        )
        """
    )
    _insert_order(
        conn,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="27C",
        price=0.76,
        edge=-0.16,
    )
    conn.execute(
        """
        UPDATE v2_orders
        SET wallet_pattern_label = 'wallet_pattern_avoid',
            wallet_pattern_sample_count = 99,
            wallet_pattern_pf = 0.4
        WHERE id = 1
        """
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="27C",
        entry_price=0.76,
        shares=10,
        cost_basis=7.6,
        pnl=-7.6,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["by_wallet_pattern"][0]["value"] == "wallet_pattern_avoid"
    assert report["by_wallet_pattern_source"][0]["value"] == "signal_time"


def test_report_warns_when_wallet_pattern_store_missing() -> None:
    conn = _conn()
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            mode TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            lead_hours INTEGER,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            wallet_pattern_label TEXT,
            wallet_pattern_sample_count INTEGER,
            wallet_pattern_pf REAL,
            order_action TEXT,
            execution_algo TEXT,
            status TEXT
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
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            pnl REAL,
            created_at TEXT
        );
        """
    )
    _insert_order(
        conn,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        price=0.04,
        edge=0.18,
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        entry_price=0.04,
        shares=100,
        cost_basis=4.0,
        pnl=-4.0,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["wallet_pattern_store_status"] == "missing_table"
    assert any(
        "wallet_pattern_results store is missing_table" in item
        for item in report["schema_warnings"]
    )


def test_report_filters_to_d0_xgb_algo_and_outputs_json_safe_values() -> None:
    conn = _conn()
    _schema(conn)
    _insert_order(
        conn,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        price=0.04,
        edge=0.18,
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        entry_price=0.04,
        shares=100,
        cost_basis=4.0,
        pnl=-4.0,
    )
    _insert_order(
        conn,
        order_id=2,
        city="Toronto",
        side="NO",
        bucket="27C",
        price=0.76,
        edge=-0.16,
        execution_algo="other_algo",
    )
    _insert_position(
        conn,
        position_id=2,
        order_id=2,
        city="Toronto",
        side="NO",
        bucket="27C",
        entry_price=0.76,
        shares=10,
        cost_basis=7.6,
        pnl=100.0,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["summary"]["orders"] == 1
    assert report["summary"]["pnl"] == -4.0
    assert report["by_city"][0]["value"] == "London"
    json.dumps(report, sort_keys=True)
    assert "# D0 XGB Wallet Strategy Layer" in format_markdown(report)


def test_report_filters_order_mode_and_strict_d0_lead() -> None:
    conn = _conn()
    _schema(conn)
    _insert_order(
        conn,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        price=0.04,
        edge=0.18,
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        entry_price=0.04,
        shares=100,
        cost_basis=4.0,
        pnl=-4.0,
    )
    _insert_order(
        conn,
        order_id=2,
        city="Toronto",
        side="NO",
        bucket="27C",
        price=0.76,
        edge=-0.16,
        mode="dry",
    )
    _insert_position(
        conn,
        position_id=2,
        order_id=2,
        city="Toronto",
        side="NO",
        bucket="27C",
        entry_price=0.76,
        shares=10,
        cost_basis=7.6,
        pnl=100.0,
    )
    _insert_order(
        conn,
        order_id=3,
        city="Paris",
        side="NO",
        bucket="27C",
        price=0.76,
        edge=-0.16,
        lead_hours="abc",
    )
    _insert_position(
        conn,
        position_id=3,
        order_id=3,
        city="Paris",
        side="NO",
        bucket="27C",
        entry_price=0.76,
        shares=10,
        cost_basis=7.6,
        pnl=100.0,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["summary"]["orders"] == 1
    assert report["by_city"][0]["value"] == "London"


def test_report_restores_connection_row_factory() -> None:
    conn = sqlite3.connect(":memory:")
    assert conn.row_factory is None
    _schema(conn)
    _insert_order(
        conn,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        price=0.04,
        edge=0.18,
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        entry_price=0.04,
        shares=100,
        cost_basis=4.0,
        pnl=-4.0,
    )
    conn.commit()

    build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert conn.row_factory is None


def test_report_invalid_now_does_not_mutate_connection_row_factory() -> None:
    conn = sqlite3.connect(":memory:")
    assert conn.row_factory is None

    with pytest.raises(ValueError):
        build_report_from_conn(conn, mode="live", hours=48, now="not-a-time")

    assert conn.row_factory is None


def test_report_surfaces_schema_warnings_instead_of_false_zero_report() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            mode TEXT,
            signal_source TEXT,
            lead_hours INTEGER,
            execution_algo TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            mode TEXT,
            created_at TEXT
        )
        """
    )

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["summary"]["orders"] == 0
    assert any("missing v2_positions columns" in item for item in report["schema_warnings"])
    assert "Schema Warnings" in format_markdown(report)


def test_report_roi_uses_same_closed_rows_as_realized_pnl() -> None:
    conn = _conn()
    _schema(conn)
    _insert_order(
        conn,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        price=0.04,
        edge=0.18,
    )
    _insert_position(
        conn,
        position_id=1,
        order_id=1,
        city="London",
        side="YES",
        bucket="15C",
        entry_price=0.04,
        shares=100,
        cost_basis=4.0,
        pnl=-4.0,
    )
    _insert_order(
        conn,
        order_id=2,
        city="Toronto",
        side="NO",
        bucket="27C",
        price=0.76,
        edge=-0.16,
    )
    _insert_position(
        conn,
        position_id=2,
        order_id=2,
        city="Toronto",
        side="NO",
        bucket="27C",
        entry_price=0.76,
        shares=10,
        cost_basis=100.0,
        pnl=None,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["summary"]["closed"] == 2
    assert report["summary"]["missing_pnl"] == 1
    assert report["summary"]["cost_basis"] == 4.0
    assert report["summary"]["roi"] == -1.0
