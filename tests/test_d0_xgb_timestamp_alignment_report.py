from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from scripts.report_d0_xgb_timestamp_alignment import build_timestamp_alignment_report
from v2 import config as v2cfg


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _create_trading_schema(
    conn: sqlite3.Connection,
    *,
    signal_source_cols: bool = True,
    signal_variant_col: bool = True,
) -> None:
    source_cols = (
        """
        observed_running_max REAL,
        observed_max_source TEXT,
        observed_max_age_min REAL,
        observed_market_local_date TEXT,
        """
        if signal_source_cols
        else ""
    )
    variant_col = "variant TEXT," if signal_variant_col else ""
    conn.executescript(
        f"""
        CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY,
            ts TEXT NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            lead_hours INTEGER NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            our_prob REAL,
            mkt_prob REAL,
            edge REAL,
            size_usd REAL,
            local_hour INTEGER,
            hours_to_peak REAL,
            signal_source TEXT,
            {variant_col}
            {source_cols}
            trigger_event TEXT
        );

        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            signal_id INTEGER,
            root_signal_id INTEGER,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            created_at TEXT,
            lead_hours INTEGER,
            local_hour INTEGER,
            hours_to_peak REAL,
            execution_algo TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            order_action TEXT
        );

        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            status TEXT,
            pnl REAL,
            created_at TEXT,
            updated_at TEXT,
            exit_ts TEXT,
            mode TEXT
        );
        """
    )


def _create_weather_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE wu_daily (
            station TEXT,
            city TEXT,
            date TEXT,
            max_temp REAL,
            units TEXT,
            n_obs INTEGER,
            fetched_at TEXT,
            PRIMARY KEY (station, date)
        )
        """
    )


def _insert_signal(
    conn: sqlite3.Connection,
    *,
    signal_id: int,
    ts: str,
    side: str,
    price: float,
    edge: float,
    source: str | None,
    lead_hours: int = 0,
    city: str = "NYC",
    market_date: str = "2026-05-20",
    bucket: str = "70-71",
    size_usd: float = 10.0,
) -> None:
    conn.execute(
        """
        INSERT INTO v2_signals (
            id, ts, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob,
            edge, size_usd, local_hour, hours_to_peak, signal_source, variant,
            observed_running_max, observed_max_source, observed_max_age_min,
            observed_market_local_date, trigger_event
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'xgb', 'xgb_base', ?, ?, ?, ?, ?)
        """,
        (
            signal_id,
            ts,
            city,
            market_date,
            lead_hours,
            bucket,
            side,
            0.9 if side == "YES" else 0.1,
            price if side == "YES" else 1.0 - price,
            edge,
            size_usd,
            14,
            1.5,
            69.0,
            source,
            8.0 if source else None,
            market_date if source else None,
            "test",
        ),
    )


def test_latest_key_shadow_differs_from_linked_signal_time_when_signal_updates() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.80,
        edge=0.06,
        source="metar",
        size_usd=100.0,
    )
    _insert_signal(
        trading,
        signal_id=2,
        ts="2026-05-20T15:00:00+00:00",
        side="YES",
        price=0.20,
        edge=0.16,
        source="nws_latest",
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, status, mode, created_at,
            lead_hours, local_hour, hours_to_peak, execution_algo,
            observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 1, 1, 'NYC', '2026-05-20', '70-71', 'YES', 0.82,
                10.0, 12.195, 0.06, 'xgb', 'filled', 'live',
                '2026-05-20T14:01:00+00:00', 0, 14, 1.5, ?,
                'nws_latest', 30.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, updated_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.82,
                12.195, 10.0, 'closed', 2.20, '2026-05-20T14:01:10+00:00',
                '2026-05-21T08:30:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    rows = {
        row["comparison_set"]: row
        for row in report["rows"]
        if row["group"] == "overall" and row["window_days"] == 7
    }
    assert rows["latest_key_shadow"]["pf"] is None
    assert rows["latest_key_shadow"]["realized_pnl"] == pytest.approx(40.0)
    assert rows["linked_signal_time"]["pf"] is None
    assert rows["linked_signal_time"]["realized_pnl"] == pytest.approx(2.5)
    assert rows["live_fill"]["realized_pnl"] == pytest.approx(2.2)
    assert rows["live_fill"]["avg_slippage"] == pytest.approx(0.02)
    linked_sources = {
        row["observed_max_source"]: row
        for row in report["rows"]
        if row["comparison_set"] == "linked_signal_time" and row["group"] == "observed_max_source"
    }
    live_sources = {
        row["observed_max_source"]: row
        for row in report["rows"]
        if row["comparison_set"] == "live_fill" and row["group"] == "observed_max_source"
    }
    assert set(linked_sources) == {"metar"}
    assert set(live_sources) == {"nws_latest"}


def test_report_filters_to_exact_d0_lead_and_keeps_unknown_source() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.executemany(
        "INSERT INTO wu_daily VALUES ('KLGA', ?, ?, ?, 'e', 24, ?)",
        [
            ("NYC", "2026-05-20", 70.0, "2026-05-21T08:00:00+00:00"),
            ("NYC", "2026-05-21", 75.0, "2026-05-22T08:00:00+00:00"),
        ],
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="NO",
        price=0.30,
        edge=-0.08,
        source=None,
        bucket="70-71",
    )
    _insert_signal(
        trading,
        signal_id=2,
        ts="2026-05-21T14:00:00+00:00",
        side="NO",
        price=0.30,
        edge=-0.08,
        source="nws_latest",
        lead_hours=24,
        market_date="2026-05-21",
        bucket="74-75",
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    source_rows = [
        row
        for row in report["rows"]
        if row["comparison_set"] == "latest_key_shadow" and row["group"] == "observed_max_source"
    ]
    assert {row["observed_max_source"] for row in source_rows} == {"unknown"}
    assert all(row["lead_filter"] == "lead_hours == 0" for row in report["rows"])


def test_report_works_with_old_v2_signals_schema_without_guessing_source() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading, signal_source_cols=False, signal_variant_col=False)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 72.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    trading.execute(
        """
        INSERT INTO v2_signals (
            id, ts, city, market_date, lead_hours, bucket, side, our_prob,
            mkt_prob, edge, size_usd, local_hour, hours_to_peak,
            signal_source, trigger_event
        )
        VALUES (1, '2026-05-20T14:00:00+00:00', 'NYC', '2026-05-20',
                0, '72-73', 'YES', 0.70, 0.40, 0.30, 10.0, 14, 1.0,
                'xgb', 'old_schema')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    source_rows = [
        row
        for row in report["rows"]
        if row["comparison_set"] == "latest_key_shadow" and row["group"] == "observed_max_source"
    ]
    assert source_rows
    assert source_rows[0]["observed_max_source"] == "unknown"


def test_report_canonicalizes_observation_source_aliases() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.20,
        edge=0.12,
        source="nws",
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, status, mode, created_at,
            lead_hours, local_hour, hours_to_peak, execution_algo,
            observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 1, 1, 'NYC', '2026-05-20', '70-71', 'YES', 0.22,
                10.0, 45.45, 0.12, 'xgb', 'filled', 'live',
                '2026-05-20T14:01:00+00:00', 0, 14, 1.5, ?,
                'current', 30.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, updated_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.22,
                45.45, 10.0, 'closed', 1.00, '2026-05-20T14:01:10+00:00',
                '2026-05-21T08:30:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    sources = {
        (row["comparison_set"], row["observed_max_source"])
        for row in report["rows"]
        if row["group"] == "observed_max_source"
    }
    assert ("latest_key_shadow", "nws_latest") in sources
    assert ("linked_signal_time", "nws_latest") in sources
    assert ("live_fill", "open_meteo_proxy") in sources


def test_linked_signal_time_requires_real_linked_signal_but_live_fill_can_use_order_metadata() -> (
    None
):
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, status, mode, created_at,
            lead_hours, local_hour, hours_to_peak, execution_algo,
            observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 99, 99, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                10.0, 20.0, 0.20, 'xgb', 'filled', 'live',
                '2026-05-20T14:01:00+00:00', 0, 14, 1.5, ?,
                'nws_latest', 30.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, updated_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                20.0, 10.0, 'closed', 10.0, '2026-05-20T14:02:00+00:00',
                '2026-05-21T08:30:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    rows = {
        row["comparison_set"]: row
        for row in report["rows"]
        if row["group"] == "overall" and row["window_days"] == 7
    }
    assert rows["linked_signal_time"]["n"] == 0
    assert rows["live_fill"]["n"] == 1


def test_linked_signal_time_missing_signal_source_stays_unknown_not_order_source() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.50,
        edge=0.20,
        source=None,
        market_date="2026-05-20",
        bucket="70-71",
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, status, mode, created_at,
            lead_hours, local_hour, hours_to_peak, execution_algo,
            observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 1, 1, 'NYC', '2026-05-20', '70-71', 'YES', 0.52,
                10.0, 19.23, 0.20, 'xgb', 'filled', 'live',
                '2026-05-20T14:01:00+00:00', 0, 14, 1.5, ?,
                'nws_latest', 30.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, updated_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.52,
                19.23, 10.0, 'closed', 9.23, '2026-05-20T14:02:00+00:00',
                '2026-05-21T08:30:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    linked_sources = {
        row["observed_max_source"]: row
        for row in report["rows"]
        if row["comparison_set"] == "linked_signal_time" and row["group"] == "observed_max_source"
    }
    live_sources = {
        row["observed_max_source"]: row
        for row in report["rows"]
        if row["comparison_set"] == "live_fill" and row["group"] == "observed_max_source"
    }
    assert set(linked_sources) == {"unknown"}
    assert set(live_sources) == {"nws_latest"}


def test_live_report_does_not_crash_without_v2_signals_table() -> None:
    trading = _conn()
    weather = _conn()
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    trading.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            signal_id INTEGER,
            root_signal_id INTEGER,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            price REAL,
            size_usd REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            created_at TEXT,
            lead_hours INTEGER,
            execution_algo TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            order_action TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL,
            cost_basis REAL,
            status TEXT,
            pnl REAL,
            created_at TEXT,
            updated_at TEXT,
            mode TEXT
        );
        """
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, edge, signal_source, status, mode, created_at, lead_hours,
            execution_algo, observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 99, 99, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                10.0, 0.20, 'xgb', 'filled', 'live', '2026-05-20T14:01:00+00:00',
                0, ?, 'metar', 8.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, cost_basis,
            status, pnl, created_at, updated_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.50, 10.0,
                'closed', 10.0, '2026-05-20T14:02:00+00:00',
                '2026-05-21T08:30:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    rows = {
        row["comparison_set"]: row
        for row in report["rows"]
        if row["group"] == "overall" and row["window_days"] == 7
    }
    assert rows["latest_key_shadow"]["n"] == 0
    assert rows["linked_signal_time"]["n"] == 0
    assert rows["live_fill"]["n"] == 1


def test_closed_position_without_terminal_timestamp_is_open_for_replay() -> None:
    trading = _conn()
    weather = _conn()
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-20T15:00:00+00:00",),
    )
    trading.executescript(
        """
        CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY,
            ts TEXT NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            lead_hours INTEGER NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            mkt_prob REAL,
            edge REAL,
            size_usd REAL,
            signal_source TEXT,
            variant TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL
        );
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            signal_id INTEGER,
            root_signal_id INTEGER,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            price REAL,
            size_usd REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            created_at TEXT,
            lead_hours INTEGER,
            execution_algo TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            order_action TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL,
            cost_basis REAL,
            status TEXT,
            pnl REAL,
            created_at TEXT,
            mode TEXT
        );
        """
    )
    trading.execute(
        """
        INSERT INTO v2_signals (
            id, ts, city, market_date, lead_hours, bucket, side, mkt_prob,
            edge, size_usd, signal_source, variant, observed_max_source,
            observed_max_age_min
        )
        VALUES (1, '2026-05-20T14:00:00+00:00', 'NYC', '2026-05-20',
                0, '70-71', 'YES', 0.50, 0.20, 10.0, 'xgb',
                'xgb_base', 'metar', 8.0)
        """
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, edge, signal_source, status, mode, created_at, lead_hours,
            execution_algo, observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 1, 1, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                10.0, 0.20, 'xgb', 'filled', 'live', '2026-05-20T14:10:00+00:00',
                0, ?, 'metar', 8.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, cost_basis,
            status, pnl, created_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.50, 10.0,
                'closed', 10.0, '2026-05-20T14:10:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 20, 15, 30, tzinfo=timezone.utc),
        windows=(7,),
    )

    live = next(
        row
        for row in report["rows"]
        if row["comparison_set"] == "live_fill"
        and row["group"] == "overall"
        and row["window_days"] == 7
    )
    assert live["closed_n"] == 0
    assert live["open_n"] == 1
    assert live["realized_pnl"] == pytest.approx(0.0)
    assert live["mtm_pnl"] == pytest.approx(10.0)


def test_wu_actual_selection_is_deterministic_when_multiple_station_rows_exist() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.executemany(
        "INSERT INTO wu_daily VALUES (?, 'NYC', '2026-05-20', ?, 'e', 24, ?)",
        [
            ("AAA", 71.0, "2026-05-21T08:00:00+00:00"),
            ("BBB", 70.0, "2026-05-21T09:00:00+00:00"),
        ],
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.50,
        edge=0.20,
        source="metar",
        market_date="2026-05-20",
        bucket="70-71",
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    latest = next(
        row
        for row in report["rows"]
        if row["comparison_set"] == "latest_key_shadow"
        and row["group"] == "overall"
        and row["window_days"] == 7
    )
    assert latest["realized_pnl"] == pytest.approx(10.0)


def test_latest_key_shadow_excludes_signals_after_wu_fetch_or_as_of() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.80,
        edge=0.06,
        source="metar",
    )
    _insert_signal(
        trading,
        signal_id=2,
        ts="2026-05-21T09:00:00+00:00",
        side="YES",
        price=0.20,
        edge=0.16,
        source="nws_latest",
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    rows = [
        row
        for row in report["rows"]
        if row["comparison_set"] == "latest_key_shadow" and row["group"] == "overall"
    ]
    assert rows[0]["avg_signal_price"] == pytest.approx(0.8)
    assert rows[0]["realized_pnl"] == pytest.approx(2.5)


def test_as_of_excludes_future_settlements_and_live_positions() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.executemany(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', ?, ?, 'e', 24, ?)",
        [
            ("2026-05-20", 70.0, "2026-05-21T08:00:00+00:00"),
            ("2026-05-21", 72.0, "2026-05-22T08:00:00+00:00"),
        ],
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.50,
        edge=0.20,
        source="metar",
        market_date="2026-05-20",
        bucket="70-71",
    )
    _insert_signal(
        trading,
        signal_id=2,
        ts="2026-05-21T14:00:00+00:00",
        side="YES",
        price=0.50,
        edge=0.20,
        source="metar",
        market_date="2026-05-21",
        bucket="72-73",
    )
    for order_id, signal_id, market_date, bucket, created_at in [
        (10, 1, "2026-05-20", "70-71", "2026-05-20T14:01:00+00:00"),
        (11, 2, "2026-05-21", "72-73", "2026-05-21T14:01:00+00:00"),
    ]:
        trading.execute(
            """
            INSERT INTO v2_orders (
                id, signal_id, root_signal_id, city, market_date, bucket, side, price,
                size_usd, shares, edge, signal_source, status, mode, created_at,
                lead_hours, local_hour, hours_to_peak, execution_algo,
                observed_max_source, observed_max_age_min, order_action
            )
            VALUES (?, ?, ?, 'NYC', ?, ?, 'YES', 0.50,
                    10.0, 20.0, 0.20, 'xgb', 'filled', 'live',
                    ?, 0, 14, 1.5, ?, 'metar', 8.0, 'BUY')
            """,
            (
                order_id,
                signal_id,
                signal_id,
                market_date,
                bucket,
                created_at,
                v2cfg.V2_D0_XGB_ALGO_NAME,
            ),
        )
        trading.execute(
            """
            INSERT INTO v2_positions (
                id, order_id, city, market_date, bucket, side, entry_price, shares,
                cost_basis, status, pnl, created_at, mode
            )
            VALUES (?, ?, 'NYC', ?, ?, 'YES', 0.50, 20.0, 10.0,
                    'closed', 10.0, ?, 'live')
            """,
            (order_id + 100, order_id, market_date, bucket, created_at),
        )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        windows=(7,),
    )

    rows = {
        row["comparison_set"]: row
        for row in report["rows"]
        if row["group"] == "overall" and row["window_days"] == 7
    }
    assert rows["latest_key_shadow"]["n"] == 1
    assert rows["linked_signal_time"]["n"] == 1
    assert rows["live_fill"]["n"] == 1


def test_live_rows_after_wu_fetch_are_excluded_from_timestamp_replay() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-20T15:00:00+00:00",),
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.50,
        edge=0.20,
        source="metar",
        market_date="2026-05-20",
        bucket="70-71",
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, status, mode, created_at,
            lead_hours, local_hour, hours_to_peak, execution_algo,
            observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 1, 1, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                10.0, 20.0, 0.20, 'xgb', 'filled', 'live',
                '2026-05-20T16:00:00+00:00', 0, 14, 1.5, ?,
                'metar', 8.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, updated_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                20.0, 10.0, 'closed', 10.0, '2026-05-20T16:00:00+00:00',
                '2026-05-20T16:10:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 20, 17, 0, tzinfo=timezone.utc),
        windows=(7,),
    )

    rows = {
        row["comparison_set"]: row
        for row in report["rows"]
        if row["group"] == "overall" and row["window_days"] == 7
    }
    assert rows["latest_key_shadow"]["n"] == 1
    assert rows["linked_signal_time"]["n"] == 0
    assert rows["live_fill"]["n"] == 0


def test_terminal_position_after_as_of_is_counted_as_open_mtm_not_realized() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-20T15:00:00+00:00",),
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.50,
        edge=0.20,
        source="metar",
        market_date="2026-05-20",
        bucket="70-71",
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, status, mode, created_at,
            lead_hours, local_hour, hours_to_peak, execution_algo,
            observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 1, 1, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                10.0, 20.0, 0.20, 'xgb', 'filled', 'live',
                '2026-05-20T14:10:00+00:00', 0, 14, 1.5, ?,
                'metar', 8.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, updated_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.50,
                20.0, 10.0, 'closed', 10.0, '2026-05-20T14:10:00+00:00',
                '2026-05-20T16:10:00+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 20, 15, 30, tzinfo=timezone.utc),
        windows=(7,),
    )

    live = next(
        row
        for row in report["rows"]
        if row["comparison_set"] == "live_fill"
        and row["group"] == "overall"
        and row["window_days"] == 7
    )
    assert live["closed_n"] == 0
    assert live["open_n"] == 1
    assert live["realized_pnl"] == pytest.approx(0.0)
    assert live["mtm_pnl"] == pytest.approx(10.0)


def test_linked_and_live_use_their_own_tier_and_edge_context() -> None:
    trading = _conn()
    weather = _conn()
    _create_trading_schema(trading)
    _create_weather_schema(weather)
    weather.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 70.0, 'e', 24, ?)",
        ("2026-05-21T08:00:00+00:00",),
    )
    _insert_signal(
        trading,
        signal_id=1,
        ts="2026-05-20T14:00:00+00:00",
        side="YES",
        price=0.05,
        edge=0.20,
        source="metar",
        bucket="70-71",
    )
    trading.execute(
        """
        INSERT INTO v2_orders (
            id, signal_id, root_signal_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, status, mode, created_at,
            lead_hours, local_hour, hours_to_peak, execution_algo,
            observed_max_source, observed_max_age_min, order_action
        )
        VALUES (10, 1, 1, 'NYC', '2026-05-20', '70-71', 'YES', 0.20,
                10.0, 50.0, 0.03, 'xgb', 'filled', 'live',
                '2026-05-20T14:01:00+00:00', 0, 14, 1.5, ?,
                'metar', 8.0, 'BUY')
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME,),
    )
    trading.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, mode
        )
        VALUES (20, 10, 'NYC', '2026-05-20', '70-71', 'YES', 0.20,
                50.0, 10.0, 'closed', 40.0, '2026-05-20T14:01:10+00:00', 'live')
        """
    )

    report = build_timestamp_alignment_report(
        trading,
        weather,
        as_of=datetime(2026, 5, 22, tzinfo=timezone.utc),
        windows=(7,),
    )

    linked_tiers = {
        row["tier"]
        for row in report["rows"]
        if row["comparison_set"] == "linked_signal_time" and row["group"] == "tier"
    }
    live_tiers = {
        row["tier"]
        for row in report["rows"]
        if row["comparison_set"] == "live_fill" and row["group"] == "tier"
    }
    linked_edges = {
        row["edge_bucket"]
        for row in report["rows"]
        if row["comparison_set"] == "linked_signal_time" and row["group"] == "edge_bucket"
    }
    live_edges = {
        row["edge_bucket"]
        for row in report["rows"]
        if row["comparison_set"] == "live_fill" and row["group"] == "edge_bucket"
    }
    assert linked_tiers == {"lotto"}
    assert live_tiers == {"core"}
    assert linked_edges == {"15%+"}
    assert live_edges == {"0-5%"}
