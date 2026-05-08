import sqlite3

import pytest

from scripts import backtest_d0_nowcast as backtest
from scripts.backtest_d0_nowcast import (
    aggregate_results,
    generate_weather_first_candidates,
    run_wallet_benchmark_replay,
    scored_trade_result,
)
from tests.test_wallet_intelligence_report import _insert_trade
from wallet_analytics.d0_nowcast import parse_bucket_bounds, score_candidate
from wallet_analytics.intelligence import connect_intel_db, init_intel_db


def test_scored_trade_result_resolves_against_wu_final_max():
    bounds = parse_bucket_bounds("64-65", city="NYC")
    score = score_candidate(
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="NO",
        bounds=bounds,
        observed_running_max=66,
        observed_max_source="metar",
        observed_max_age_min=20,
        remaining_cross_prob=0.0,
        entry_price=0.97,
        replay_ts="2026-05-02T15:30:00+00:00",
        wallet_participation="absent",
    )

    result = scored_trade_result(score, bounds=bounds, final_max=70, shares=100)

    assert result["win"] is True
    assert result["gross_profit"] == 3.0
    assert result["net_pnl"] == 3.0


def test_aggregate_results_reports_pf_roi_and_slices():
    rows = [
        {
            "strategy_variant": "running_max_only",
            "gross_profit": 3.0,
            "gross_loss": 0.0,
            "net_pnl": 3.0,
            "cost": 97.0,
            "win": True,
        },
        {
            "strategy_variant": "running_max_only",
            "gross_profit": 0.0,
            "gross_loss": 50.0,
            "net_pnl": -50.0,
            "cost": 50.0,
            "win": False,
        },
    ]

    summary = aggregate_results(rows)

    assert summary["overall"]["trades"] == 2
    assert summary["overall"]["pf"] == 0.06
    assert summary["overall"]["roi"] == -0.3197
    assert summary["by_strategy_variant"][0]["strategy_variant"] == "running_max_only"


def test_run_wallet_benchmark_replay_scores_weather_evidence(tmp_path):
    wallet_db = tmp_path / "wallet.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="wallet-row",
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

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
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

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )

    rows = run_wallet_benchmark_replay(wallet_db, weather_db, market_db, lookback_days=30)

    assert rows[0]["candidate_class"] == "d0_dead_bucket_no"
    assert rows[0]["strategy_variant"] == "wallet_plus_running_max"
    assert rows[0]["win"] is True
    assert rows[0]["gross_profit"] == 30.0


def test_generate_weather_first_candidates_does_not_require_wallet(tmp_path):
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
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

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )

    rows = generate_weather_first_candidates(
        weather_db, market_db, city="NYC", market_date="2026-05-02"
    )

    assert rows[0]["strategy_variant"] == "running_max_only"
    assert rows[0]["wallet_participation"] == "absent"
    assert rows[0]["candidate_class"] == "d0_dead_bucket_no"
    assert rows[0]["shares"] == 100.0
    assert "wallet_label" not in rows[0]


def test_generate_weather_first_candidates_dedupes_logical_bucket_labels(tmp_path):
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"
    full_label = "Will the high temperature in NYC be between 64-65F on May 2?"

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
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

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', ?, 0.03, 0.97)",
            [full_label],
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:31:00+00:00', 'NYC', '2026-05-02', '64-65', 0.04, 0.96)"
        )

    rows = generate_weather_first_candidates(
        weather_db, market_db, city="NYC", market_date="2026-05-02"
    )
    no_rows = [
        row for row in rows if row["side"] == "NO" and row["candidate_class"] == "d0_dead_bucket_no"
    ]

    assert len(no_rows) == 1
    assert no_rows[0]["bucket"] == full_label
    assert no_rows[0]["entry_price"] == 0.97


def test_generate_weather_first_candidates_skips_invalid_entry_price(tmp_path):
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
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

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 1.0, 0.0)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:31:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )

    rows = generate_weather_first_candidates(
        weather_db, market_db, city="NYC", market_date="2026-05-02"
    )
    no_rows = [
        row for row in rows if row["side"] == "NO" and row["candidate_class"] == "d0_dead_bucket_no"
    ]

    assert len(no_rows) == 1
    assert no_rows[0]["entry_price"] == 0.97
    assert no_rows[0]["replay_ts"] == "2026-05-02T15:31:00+00:00"


def test_run_wallet_benchmark_replay_sizes_exposure_at_replay_quote(tmp_path):
    wallet_db = tmp_path / "wallet.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="wallet-row",
            wallet_label="wallet_594e",
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            price=0.80,
            notional=960.0,
            lead_label="D-0",
            time="2026-05-02T15:30:00+00:00",
        )
        conn.commit()

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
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

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.04, 0.96)"
        )

    rows = run_wallet_benchmark_replay(wallet_db, weather_db, market_db, lookback_days=30)

    assert rows[0]["entry_price"] == 0.96
    assert rows[0]["shares"] == 1000.0
    assert rows[0]["cost"] == 960.0
    assert rows[0]["gross_profit"] == 40.0


def test_run_wallet_benchmark_replay_skips_malformed_rows(tmp_path):
    wallet_db = tmp_path / "wallet.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="valid-row",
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
        conn.execute("PRAGMA ignore_check_constraints = ON")
        malformed_rows = [
            (
                "bad-city-row",
                1_777_737_000.0,
                "2026-05-02T15:50:00+00:00",
                "BAD",
                "2026-05-02",
                "64-65",
                "NO",
                0.97,
                100.0,
                97.0,
            ),
            (
                "bad-time-row",
                1_777_736_400.0,
                "not-a-timestamp",
                "NYC",
                "2026-05-02",
                "64-65",
                "NO",
                0.97,
                100.0,
                97.0,
            ),
            (
                "bad-side-row",
                1_777_735_800.0,
                "2026-05-02T15:30:00+00:00",
                "NYC",
                "2026-05-02",
                "64-65",
                "MAYBE",
                0.97,
                100.0,
                97.0,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO wallet_trades (
                trade_uid, wallet, wallet_label, source_endpoint, timestamp, time,
                city, market_date, bucket, action, side, price, size, notional,
                lead_label, raw_json, fetched_at
            ) VALUES (
                ?, '0x594edb9112f526fa6a80b8f858a6379c8a2c1c11',
                'wallet_594e', '/trades', ?, ?, ?, ?, ?, 'BUY', ?, ?, ?, ?,
                'D-0', '{}', '2026-05-02T16:00:00+00:00'
            )
            """,
            malformed_rows,
        )
        conn.commit()

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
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

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )

    rows = run_wallet_benchmark_replay(wallet_db, weather_db, market_db, lookback_days=30)

    assert len(rows) == 1
    assert rows[0]["city"] == "NYC"
    assert rows[0]["replay_ts"] == "2026-05-02T15:30:00+00:00"
    assert rows[0]["gross_profit"] == 30.0


def test_run_wallet_benchmark_replay_raises_on_missing_replay_tables(tmp_path):
    wallet_db = tmp_path / "wallet.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="wallet-row",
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

    sqlite3.connect(weather_db).close()
    with sqlite3.connect(market_db) as conn:
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )

    with pytest.raises(sqlite3.OperationalError):
        run_wallet_benchmark_replay(wallet_db, weather_db, market_db, lookback_days=30)


def test_main_smokes_input_dbs_and_writes_reports(tmp_path, capsys):
    wallet_db = tmp_path / "wallet.db"
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    output_dir = tmp_path / "reports"
    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
    for db_path in (weather_db, market_db):
        sqlite3.connect(db_path).close()

    result = backtest.main(
        [
            "--wallet-db-path",
            str(wallet_db),
            "--weather-db-path",
            str(weather_db),
            "--market-db-path",
            str(market_db),
            "--output-dir",
            str(output_dir),
        ]
    )

    assert result == 0
    assert (output_dir / "d0_running_max_nowcast_backtest.json").exists()
    assert (output_dir / "d0_running_max_nowcast_backtest.md").exists()
    stdout = capsys.readouterr().out
    assert "d0_running_max_nowcast_backtest.json" in stdout
    assert "d0_running_max_nowcast_backtest.md" in stdout


def test_main_missing_wallet_db_raises_before_writing_reports(tmp_path, capsys):
    wallet_db = tmp_path / "missing-wallet.db"
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    output_dir = tmp_path / "reports"
    for db_path in (weather_db, market_db):
        sqlite3.connect(db_path).close()

    with pytest.raises(sqlite3.OperationalError):
        backtest.main(
            [
                "--wallet-db-path",
                str(wallet_db),
                "--weather-db-path",
                str(weather_db),
                "--market-db-path",
                str(market_db),
                "--output-dir",
                str(output_dir),
            ]
        )

    assert not (output_dir / "d0_running_max_nowcast_backtest.json").exists()
    assert not (output_dir / "d0_running_max_nowcast_backtest.md").exists()
    assert capsys.readouterr().out == ""


def test_main_include_weather_first_requires_city_and_market_date(tmp_path):
    wallet_db = tmp_path / "wallet.db"
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    output_dir = tmp_path / "reports"
    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
    for db_path in (weather_db, market_db):
        sqlite3.connect(db_path).close()

    with pytest.raises(SystemExit, match="--city and --market-date are required"):
        backtest.main(
            [
                "--wallet-db-path",
                str(wallet_db),
                "--weather-db-path",
                str(weather_db),
                "--market-db-path",
                str(market_db),
                "--output-dir",
                str(output_dir),
                "--include-weather-first",
            ]
        )


def test_smoke_readonly_closes_connection(monkeypatch, tmp_path):
    events = []
    db_path = tmp_path / "wallet.db"

    class FakeCursor:
        def fetchone(self):
            events.append("fetchone")

    class FakeConnection:
        def execute(self, sql):
            events.append(("execute", sql))
            return FakeCursor()

        def __enter__(self):
            events.append("enter")
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            events.append("exit")

        def close(self):
            events.append("close")

    def fake_connect_readonly_sqlite(path):
        assert path == db_path
        return FakeConnection()

    monkeypatch.setattr(backtest, "connect_readonly_sqlite", fake_connect_readonly_sqlite)

    backtest._smoke_readonly(db_path)

    assert events[-1] == "close"
