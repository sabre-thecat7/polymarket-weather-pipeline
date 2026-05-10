import sqlite3
from pathlib import Path

from scripts import run_d0_shadow_benchmark, settle_d0_shadow_benchmark
from scripts.run_d0_shadow_benchmark import (
    build_shadow_candidate_row,
    paper_status_for_score,
)
from wallet_analytics.d0_nowcast import parse_bucket_bounds, score_candidate
from wallet_analytics.d0_shadow_store import (
    ensure_d0_shadow_schema,
    record_d0_shadow_run,
    upsert_d0_shadow_candidates,
)


def test_paper_status_requires_pre_lock_price_and_fresh_source():
    bounds = parse_bucket_bounds(">=90", city="Austin")
    score = score_candidate(
        city="Austin",
        market_date="2026-05-10",
        bucket=">=90",
        side="YES",
        bounds=bounds,
        observed_running_max=91.0,
        observed_max_source="metar",
        observed_max_age_min=20.0,
        remaining_cross_prob=0.0,
        entry_price=0.93,
        replay_ts="2026-05-10T18:00:00+00:00",
    )

    assert paper_status_for_score(score) == ("paper_filled", "crossed_snapshot_ask")

    stale = score_candidate(
        city="Austin",
        market_date="2026-05-10",
        bucket=">=90",
        side="YES",
        bounds=bounds,
        observed_running_max=91.0,
        observed_max_source="metar",
        observed_max_age_min=90.0,
        remaining_cross_prob=0.0,
        entry_price=0.93,
        replay_ts="2026-05-10T18:00:00+00:00",
    )
    assert paper_status_for_score(stale) == ("no_fill_stale_source", "source_age_gt_75m")


def test_build_shadow_candidate_row_has_stable_key_and_paper_fields():
    bounds = parse_bucket_bounds(">=90", city="Austin")
    score = score_candidate(
        city="Austin",
        market_date="2026-05-10",
        bucket=">=90",
        side="YES",
        bounds=bounds,
        observed_running_max=91.0,
        observed_max_source="metar",
        observed_max_age_min=20.0,
        remaining_cross_prob=0.0,
        entry_price=0.93,
        replay_ts="2026-05-10T18:00:00+00:00",
    )

    row = build_shadow_candidate_row(
        score,
        quote_fetch_ts="2026-05-10T17:59:55+00:00",
        paper_shares=100.0,
    )

    assert row["candidate_key"] == "Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00"
    assert row["paper_status"] == "paper_filled"
    assert row["paper_fill_price"] == 0.93
    assert row["paper_fill_shares"] == 100.0
    assert row["paper_notional"] == 93.0


def _seed_weather_db(path: Path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE station_obs_hourly "
        "(station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "CREATE TABLE wu_daily "
        "(station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, "
        "n_obs INTEGER, fetched_at TEXT)"
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KAUS", "2026-05-10T17:30:00+00:00", 89.0, 31.7, "metar"),
            ("KAUS", "2026-05-10T18:00:00+00:00", 91.0, 32.8, "metar"),
        ],
    )
    conn.commit()
    conn.close()


def _seed_market_db(path: Path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE market_snapshots "
        "(fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, "
        "yes_price REAL, no_price REAL)"
    )
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        (
            "2026-05-10T18:00:00+00:00",
            "Austin",
            "2026-05-10",
            "90°F or higher",
            0.93,
            0.07,
        ),
    )
    conn.commit()
    conn.close()


def test_run_d0_shadow_benchmark_writes_dedicated_tables_only(tmp_path):
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    trading_db = tmp_path / "trading.db"
    _seed_weather_db(weather_db)
    _seed_market_db(market_db)

    exit_code = run_d0_shadow_benchmark.main(
        [
            "--weather-db-path",
            str(weather_db),
            "--market-db-path",
            str(market_db),
            "--trading-db-path",
            str(trading_db),
            "--city",
            "Austin",
            "--market-date",
            "2026-05-10",
            "--as-of-ts",
            "2026-05-10T18:00:00+00:00",
        ]
    )

    assert exit_code == 0
    conn = sqlite3.connect(trading_db)
    conn.row_factory = sqlite3.Row
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert "d0_shadow_candidates" in tables
    assert "d0_shadow_runs" in tables
    assert "v2_orders" not in tables
    candidate = conn.execute("SELECT * FROM d0_shadow_candidates").fetchone()
    assert candidate["city"] == "Austin"
    assert candidate["paper_status"] == "paper_filled"
    assert candidate["settled_status"] == "unresolved"
    conn.close()


def test_run_d0_shadow_benchmark_does_not_score_future_snapshots(tmp_path):
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    trading_db = tmp_path / "trading.db"
    _seed_weather_db(weather_db)
    conn = sqlite3.connect(market_db)
    conn.execute(
        "CREATE TABLE market_snapshots "
        "(fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, "
        "yes_price REAL, no_price REAL)"
    )
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        (
            "2026-05-10T19:00:00+00:00",
            "Austin",
            "2026-05-10",
            "90°F or higher",
            0.93,
            0.07,
        ),
    )
    conn.commit()
    conn.close()

    exit_code = run_d0_shadow_benchmark.main(
        [
            "--weather-db-path",
            str(weather_db),
            "--market-db-path",
            str(market_db),
            "--trading-db-path",
            str(trading_db),
            "--city",
            "Austin",
            "--market-date",
            "2026-05-10",
            "--as-of-ts",
            "2026-05-10T18:00:00+00:00",
        ]
    )

    assert exit_code == 0
    conn = sqlite3.connect(trading_db)
    count = conn.execute("SELECT COUNT(*) FROM d0_shadow_candidates").fetchone()[0]
    assert count == 0
    conn.close()


def test_run_d0_shadow_benchmark_uses_latest_snapshot_before_as_of(tmp_path):
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    trading_db = tmp_path / "trading.db"
    _seed_weather_db(weather_db)
    conn = sqlite3.connect(market_db)
    conn.execute(
        "CREATE TABLE market_snapshots "
        "(fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, "
        "yes_price REAL, no_price REAL)"
    )
    conn.executemany(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                "2026-05-10T18:00:00+00:00",
                "Austin",
                "2026-05-10",
                "90°F or higher",
                0.50,
                0.50,
            ),
            (
                "2026-05-10T18:30:00+00:00",
                "Austin",
                "2026-05-10",
                "90°F or higher",
                0.93,
                0.07,
            ),
        ],
    )
    conn.commit()
    conn.close()

    exit_code = run_d0_shadow_benchmark.main(
        [
            "--weather-db-path",
            str(weather_db),
            "--market-db-path",
            str(market_db),
            "--trading-db-path",
            str(trading_db),
            "--city",
            "Austin",
            "--market-date",
            "2026-05-10",
            "--as-of-ts",
            "2026-05-10T18:30:00+00:00",
        ]
    )

    assert exit_code == 0
    conn = sqlite3.connect(trading_db)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT replay_ts, entry_price FROM d0_shadow_candidates WHERE side = 'YES'"
    ).fetchone()
    assert row["replay_ts"] == "2026-05-10T18:30:00+00:00"
    assert row["entry_price"] == 0.93
    conn.close()


def test_settle_d0_shadow_benchmark_updates_unresolved_candidates(tmp_path):
    trading_db = tmp_path / "trading.db"
    weather_db = tmp_path / "weather.db"
    _seed_weather_db(weather_db)
    weather_conn = sqlite3.connect(weather_db)
    weather_conn.execute(
        "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("KAUS", "Austin", "2026-05-10", 92.0, "F", 24, "2026-05-11T05:00:00+00:00"),
    )
    weather_conn.commit()
    weather_conn.close()

    conn = sqlite3.connect(trading_db)
    conn.row_factory = sqlite3.Row
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-1",
        candidates=[
            {
                "candidate_key": "Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00",
                "replay_ts": "2026-05-10T18:00:00+00:00",
                "city": "Austin",
                "market_date": "2026-05-10",
                "bucket": ">=90",
                "side": "YES",
                "candidate_class": "d0_tail_threshold_lock",
                "strategy_variant": "running_max_only",
                "observed_running_max": 91.0,
                "observed_max_source": "metar",
                "observed_max_age_min": 20.0,
                "remaining_cross_prob": 0.0,
                "entry_price": 0.93,
                "market_yield": 0.07,
                "price_band": "85-95c",
                "source_confidence": "ready",
                "wallet_participation": "absent",
                "tail_loss_flag": 0,
                "decision_label": "pre-lock candidate",
                "quote_fetch_ts": "2026-05-10T18:00:00+00:00",
                "paper_status": "paper_filled",
                "paper_fill_price": 0.93,
                "paper_fill_shares": 100.0,
                "paper_notional": 93.0,
                "paper_fill_reason": "crossed_snapshot_ask",
            }
        ],
    )
    conn.close()

    exit_code = settle_d0_shadow_benchmark.main(
        [
            "--trading-db-path",
            str(trading_db),
            "--weather-db-path",
            str(weather_db),
            "--settled-at",
            "2026-05-11T05:00:00+00:00",
        ]
    )

    assert exit_code == 0
    conn = sqlite3.connect(trading_db)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM d0_shadow_candidates").fetchone()
    assert row["settled_status"] == "settled"
    assert row["settled_win"] == 1
    assert row["gross_profit"] == 7.0
    assert row["gross_loss"] == 0.0
    assert row["net_pnl"] == 7.0
    assert (
        conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'v2_orders'").fetchone()[0]
        == 0
    )
    conn.close()
