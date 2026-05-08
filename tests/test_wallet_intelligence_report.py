from __future__ import annotations

import gc
import json
import sqlite3
import warnings
from contextlib import closing
from datetime import datetime

import pytest

from scripts import analyze_wallet_market_trades as market_trace
from scripts import build_wallet_intelligence_report as report
from wallet_analytics.intelligence import connect_intel_db, init_intel_db


def _ts(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def _insert_trade(
    conn: sqlite3.Connection,
    *,
    uid: str,
    wallet_label: str,
    city: str,
    market_date: str,
    bucket: str,
    side: str,
    price: float,
    notional: float,
    lead_label: str,
    time: str = "2026-05-02T05:00:00+00:00",
) -> None:
    conn.execute(
        """
        INSERT INTO wallet_trades (
            trade_uid, wallet, wallet_label, source_endpoint, timestamp, time,
            city, market_date, bucket, action, side, price, size, notional,
            lead_label, raw_json, fetched_at
        ) VALUES (?, ?, ?, '/trades', ?, ?, ?, ?, ?, 'BUY', ?, ?, ?, ?, ?, '{}', ?)
        """,
        (
            uid,
            "0x594edb9112f526fa6a80b8f858a6379c8a2c1c11",
            wallet_label,
            _ts(time),
            time,
            city,
            market_date,
            bucket,
            side,
            price,
            notional / price,
            notional,
            lead_label,
            time,
        ),
    )


def test_bucket_shape_and_bet_meaning_for_thresholds():
    assert report.bucket_shape("\u226566") == "upper_tail_threshold"
    assert report.bucket_shape("\u226469") == "lower_tail_threshold"
    assert report.bet_meaning("YES", "upper_tail_threshold") == "temp >= threshold"
    assert report.bet_meaning("NO", "upper_tail_threshold") == "temp < threshold"
    assert report.bet_meaning("NO", "lower_tail_threshold") == "temp > threshold"


def test_build_report_payload_emits_threshold_watch(tmp_path):
    db_path = tmp_path / "wallet_intel.sqlite"
    with connect_intel_db(db_path) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="yes-tail",
            wallet_label="wallet_594e",
            city="Austin",
            market_date="2026-05-04",
            bucket="\u226566",
            side="YES",
            price=0.99,
            notional=4160.0,
            lead_label="D-2",
        )
        _insert_trade(
            conn,
            uid="d0-no",
            wallet_label="wallet_594e",
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            price=0.97,
            notional=1200.0,
            lead_label="D-0",
        )
        _insert_trade(
            conn,
            uid="cheap-yes",
            wallet_label="original_friend",
            city="London",
            market_date="2026-05-04",
            bucket="24\u00b0C",
            side="YES",
            price=0.08,
            notional=8.0,
            lead_label="D-2",
        )
        conn.commit()

    payload = report.build_report_payload(db_path, lookback_days=7)

    threshold_watch = payload["watchlists"]["high_conf_threshold_watch"]
    assert threshold_watch[0]["city"] == "Austin"
    assert threshold_watch[0]["bet_meaning"] == "temp >= threshold"
    assert payload["watchlists"]["late_d0_no_watch"][0]["city"] == "NYC"
    assert payload["watchlists"]["cheap_yes_convex_watch"][0]["wallet"] == "original_friend"
    assert payload["watchlists"]["d0_nowcast_watchlist"] == []
    assert "D-0 Running-Max Nowcast" not in report.render_markdown(payload)


def test_report_payload_can_include_d0_nowcast_watchlist(tmp_path):
    wallet_db = tmp_path / "wallet_intel.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with closing(connect_intel_db(wallet_db)) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="d0-no-weather",
            wallet_label="wallet_594e",
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            price=0.97,
            notional=970.0,
            lead_label="D-0",
            time="2026-05-02T15:30:00+00:00",
        )
        conn.commit()

    with closing(sqlite3.connect(weather_db)) as conn:
        conn.execute(
            "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
        )
        conn.execute(
            "CREATE TABLE wu_daily (station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT)"
        )
        conn.execute(
            "INSERT INTO station_obs_hourly VALUES ('KLGA', '2026-05-02T15:00:00+00:00', 66.0, 18.9, 'metar')"
        )
        conn.execute(
            "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-02', 70.0, 'e', 24, '2026-05-03T08:00:00+00:00')"
        )
        conn.commit()

    with closing(sqlite3.connect(market_db)) as conn:
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )
        conn.commit()

    payload = report.build_report_payload(
        wallet_db,
        lookback_days=7,
        include_d0_nowcast=True,
        weather_db_path=weather_db,
        market_db_path=market_db,
    )

    watch = payload["watchlists"]["d0_nowcast_watchlist"]
    assert watch[0]["city"] == "NYC"
    assert watch[0]["candidate_class"] == "d0_dead_bucket_no"
    assert watch[0]["strategy_variant"] == "wallet_plus_running_max"
    assert watch[0]["wallet_participation"] == "concurrent"
    assert "D-0 Running-Max Nowcast" in report.render_markdown(payload)


def test_d0_nowcast_watchlist_closes_weather_and_market_connections(tmp_path):
    wallet_db = tmp_path / "wallet_intel.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with closing(connect_intel_db(wallet_db)) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="d0-no-weather",
            wallet_label="wallet_594e",
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            price=0.97,
            notional=970.0,
            lead_label="D-0",
            time="2026-05-02T15:30:00+00:00",
        )
        conn.commit()

    with closing(sqlite3.connect(weather_db)) as conn:
        conn.execute(
            "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
        )
        conn.execute(
            "INSERT INTO station_obs_hourly VALUES ('KLGA', '2026-05-02T15:00:00+00:00', 66.0, 18.9, 'metar')"
        )
        conn.commit()

    with closing(sqlite3.connect(market_db)) as conn:
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )
        conn.commit()

    gc.collect()
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always", ResourceWarning)
        payload = report.build_report_payload(
            wallet_db,
            lookback_days=7,
            include_d0_nowcast=True,
            weather_db_path=weather_db,
            market_db_path=market_db,
        )
        gc.collect()

    assert payload["watchlists"]["d0_nowcast_watchlist"][0]["city"] == "NYC"
    resource_warnings = [
        warning for warning in captured if issubclass(warning.category, ResourceWarning)
    ]
    assert resource_warnings == []


def test_write_outputs_creates_report_and_watchlist(tmp_path):
    payload = {
        "generated_at": "2026-05-02T00:00:00+00:00",
        "lookback_days": 7,
        "window": {"cutoff_time": None, "latest_time": None},
        "watchlists": {
            "high_conf_threshold_watch": [],
            "late_d0_no_watch": [],
            "cheap_yes_convex_watch": [],
            "consensus_confirm_watch": [],
            "model_gap_watch": [],
        },
        "alignment": {"by_label": []},
        "archetypes": [],
        "lead_day_split": [],
        "notes": [],
        "commands": {},
    }

    outputs = report.write_outputs(payload, tmp_path)

    assert (tmp_path / "wallet_intelligence_daily_20260502.md").exists()
    assert (tmp_path / "wallet_intelligence_daily_20260502.json").exists()
    assert (tmp_path / "wallet_intelligence_watchlist_20260502.json").exists()
    assert set(outputs) == {"markdown", "json", "watchlist"}


def test_report_input_db_is_read_only_and_missing_db_is_not_created(tmp_path):
    missing = tmp_path / "missing_wallet_intel.sqlite"

    with pytest.raises(sqlite3.OperationalError):
        report.load_trade_rows(missing, lookback_days=7)

    assert not missing.exists()


def test_market_trace_input_db_is_read_only_and_missing_db_is_not_created(tmp_path):
    missing = tmp_path / "missing_wallet_intel.sqlite"

    with pytest.raises(sqlite3.OperationalError):
        market_trace.load_latest_raw_snapshot(missing, "0x594edb9112f526fa6a80b8f858a6379c8a2c1c11")

    assert not missing.exists()


def test_market_trace_matches_low_temp_query_and_summarizes_open():
    trades = [
        {
            "timestamp": _ts("2026-05-02T03:00:00+00:00"),
            "side": "BUY",
            "outcome": "Yes",
            "price": 0.032,
            "size": 3.2,
            "title": "Will the lowest temperature in New York City be between 50-51\u00b0F on May 2?",
            "transactionHash": "0xabc",
        },
        {
            "timestamp": _ts("2026-05-02T04:00:00+00:00"),
            "side": "BUY",
            "outcome": "Yes",
            "price": 0.07,
            "size": 11.0,
            "title": "Will the highest temperature in Jeddah be 37\u00b0C on May 2?",
            "transactionHash": "0xdef",
        },
    ]

    summary = market_trace.summarize_query(
        trades,
        "Will the lowest temperature in New York City be between 50-51\u00b0F on May 2?",
    )

    assert summary["matched_trades"] == 1
    assert summary["first_trade_time"] == "2026-05-02T03:00:00+00:00"
    assert summary["by_action"][0]["cost_weighted_price"] == 0.032


def test_market_trace_matches_ascii_temp_query_variants():
    trades = [
        {
            "timestamp": _ts("2026-05-02T03:00:00+00:00"),
            "side": "BUY",
            "outcome": "Yes",
            "price": 0.032,
            "size": 3.2,
            "title": "Will the lowest temperature in New York City be between 50-51°F on May 2?",
            "transactionHash": "0xabc",
        },
        {
            "timestamp": _ts("2026-05-02T04:00:00+00:00"),
            "side": "BUY",
            "outcome": "Yes",
            "price": 0.07,
            "size": 11.0,
            "title": "Will the highest temperature in Jeddah be 37°C on May 2?",
            "transactionHash": "0xdef",
        },
    ]

    nyc = market_trace.summarize_query(
        trades,
        "Will the lowest temperature in New York City be between 50-51F on May 2?",
    )
    jeddah = market_trace.summarize_query(
        trades,
        "Will the highest temperature in Jeddah be 37C on May 2?",
    )

    assert nyc["matched_trades"] == 1
    assert jeddah["matched_trades"] == 1


def test_market_trace_summarizes_matching_positions():
    positions = [
        {
            "title": "Will the lowest temperature in New York City be between 50-51\u00b0F on May 2?",
            "outcome": "Yes",
            "size": 3.2154,
            "avgPrice": 0.0319,
            "curPrice": 0.989,
            "initialValue": 0.1025,
            "currentValue": 3.18,
            "cashPnl": 3.0774,
            "realizedPnl": 10.7661,
        }
    ]

    summary = market_trace.summarize_positions(
        positions,
        "Will the lowest temperature in New York City be between 50-51\u00b0F on May 2?",
    )

    assert summary == [
        {
            "title": "Will the lowest temperature in New York City be between 50-51\u00b0F on May 2?",
            "slug": None,
            "outcome": "Yes",
            "size": 3.2154,
            "avg_price": 0.0319,
            "current_price": 0.989,
            "initial_value": 0.1025,
            "current_value": 3.18,
            "cash_pnl": 3.0774,
            "realized_pnl": 10.7661,
            "end_date": None,
        }
    ]


def test_market_trace_loads_latest_raw_snapshot(tmp_path):
    db_path = tmp_path / "wallet_intel.sqlite"
    wallet = "0x594edb9112f526fa6a80b8f858a6379c8a2c1c11"
    with connect_intel_db(db_path) as conn:
        init_intel_db(conn)
        conn.execute(
            """
            INSERT INTO api_snapshots (
                wallet, fetched_at, endpoint, source, row_count, limit_count, notes_json, raw_json
            ) VALUES (?, ?, '/trades', 'test', 1, 1, '[]', ?)
            """,
            (
                wallet,
                "2026-05-02T00:00:00+00:00",
                json.dumps([{"title": "Will the highest temperature in Jeddah be 37C on May 2?"}]),
            ),
        )
        conn.commit()

    rows, notes = market_trace.load_latest_raw_snapshot(db_path, wallet)

    assert rows[0]["title"].startswith("Will the highest temperature")
    assert notes[0].startswith("Loaded raw snapshot")
