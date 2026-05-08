import sqlite3

from scripts import build_wallet_intelligence_report as report
from scripts.backtest_d0_nowcast import run_wallet_benchmark_replay
from tests.test_wallet_intelligence_report import _insert_trade
from wallet_analytics.intelligence import connect_intel_db, init_intel_db


def _seed_wallet_db(path):
    with connect_intel_db(path) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="e2e-d0-no",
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


def _seed_weather_db(path):
    with sqlite3.connect(path) as conn:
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


def _seed_market_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )


def test_d0_nowcast_report_and_backtest_e2e(tmp_path):
    wallet_db = tmp_path / "wallet.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"
    _seed_wallet_db(wallet_db)
    _seed_weather_db(weather_db)
    _seed_market_db(market_db)

    payload = report.build_report_payload(
        wallet_db,
        lookback_days=30,
        include_d0_nowcast=True,
        weather_db_path=weather_db,
        market_db_path=market_db,
    )
    rendered = report.render_markdown(payload)
    replay_rows = run_wallet_benchmark_replay(wallet_db, weather_db, market_db, lookback_days=30)

    assert (
        payload["watchlists"]["d0_nowcast_watchlist"][0]["candidate_class"] == "d0_dead_bucket_no"
    )
    assert "D-0 Running-Max Nowcast" in rendered
    assert replay_rows[0]["strategy_variant"] == "wallet_plus_running_max"
    assert replay_rows[0]["win"] is True
