import sqlite3

from wallet_analytics.d0_replay import (
    _short_bucket,
    load_market_quote_at,
    load_running_max_at,
    load_wu_final_max,
)


def _weather_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE station_obs_hourly (
            station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT
        );
        CREATE TABLE wu_daily (
            station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT
        );
        """
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KLGA", "2026-05-02T14:00:00+00:00", 63.0, 17.2, "metar"),
            ("KLGA", "2026-05-02T15:00:00+00:00", 66.0, 18.9, "metar"),
            ("KLGA", "2026-05-02T18:00:00+00:00", 70.0, 21.1, "metar"),
        ],
    )
    conn.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-02', 70.0, 'e', 24, '2026-05-03T08:00:00+00:00')"
    )
    return conn


def _market_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE market_snapshots (
            fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT,
            yes_price REAL, no_price REAL
        );
        """
    )
    conn.executemany(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                "2026-05-02T14:30:00+00:00",
                "NYC",
                "2026-05-02",
                "Will the highest temperature in NYC be between 64-65°F on May 2?",
                0.40,
                0.60,
            ),
            (
                "2026-05-02T15:30:00+00:00",
                "NYC",
                "2026-05-02",
                "Will the highest temperature in NYC be between 64-65°F on May 2?",
                0.03,
                0.97,
            ),
            (
                "2026-05-02T15:40:00+00:00",
                "NYC",
                "2026-05-02",
                "Will the highest temperature in NYC be 64°F or below on May 2?",
                0.22,
                0.78,
            ),
            (
                "2026-05-02T15:50:00+00:00",
                "NYC",
                "2026-05-02",
                "Will the highest temperature in NYC be 66°F or higher on May 2?",
                0.31,
                0.69,
            ),
            (
                "2026-05-02T18:30:00+00:00",
                "NYC",
                "2026-05-02",
                "Will the highest temperature in NYC be between 64-65°F on May 2?",
                0.01,
                0.99,
            ),
        ],
    )
    return conn


def test_load_running_max_at_uses_only_observations_before_as_of():
    state = load_running_max_at(
        _weather_db(),
        city="NYC",
        market_date="2026-05-02",
        as_of_ts="2026-05-02T15:30:00+00:00",
    )
    assert state.observed_running_max == 66.0
    assert state.latest_obs_utc == "2026-05-02T15:00:00+00:00"
    assert state.observed_max_source == "metar"
    assert state.n_obs == 2


def test_load_running_max_at_uses_source_from_max_observation_not_latest():
    conn = _weather_db()
    conn.execute("DELETE FROM station_obs_hourly")
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KLGA", "2026-05-02T19:00:00+00:00", 70.0, 21.1, "iem_asos"),
            ("KLGA", "2026-05-02T20:00:00+00:00", 66.0, 18.9, "metar"),
        ],
    )

    state = load_running_max_at(
        conn,
        city="NYC",
        market_date="2026-05-02",
        as_of_ts="2026-05-02T20:30:00+00:00",
    )

    assert state.observed_running_max == 70.0
    assert state.observed_max_source == "iem_asos"
    assert state.latest_obs_utc == "2026-05-02T20:00:00+00:00"


def test_load_market_quote_at_uses_latest_snapshot_before_as_of():
    quote = load_market_quote_at(
        _market_db(),
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="NO",
        as_of_ts="2026-05-02T16:00:00+00:00",
    )
    assert quote.fetch_ts == "2026-05-02T15:30:00+00:00"
    assert quote.entry_price == 0.97
    assert quote.market_yield == 0.03


def test_load_market_quote_at_matches_full_below_question_label():
    quote = load_market_quote_at(
        _market_db(),
        city="NYC",
        market_date="2026-05-02",
        bucket="<=64",
        side="YES",
        as_of_ts="2026-05-02T16:00:00+00:00",
    )

    assert quote.fetch_ts == "2026-05-02T15:40:00+00:00"
    assert quote.entry_price == 0.22


def test_load_market_quote_at_matches_full_higher_question_label():
    quote = load_market_quote_at(
        _market_db(),
        city="NYC",
        market_date="2026-05-02",
        bucket=">=66",
        side="NO",
        as_of_ts="2026-05-02T16:00:00+00:00",
    )

    assert quote.fetch_ts == "2026-05-02T15:50:00+00:00"
    assert quote.entry_price == 0.69


def test_short_bucket_extracts_full_questions_and_preserves_short_labels():
    assert (
        _short_bucket("Will the highest temperature in NYC be between 64-65°F on May 2?") == "64-65"
    )
    assert _short_bucket("Will the highest temperature in NYC be 64F or below on May 2?") == "<=64"
    assert _short_bucket("Will the highest temperature in NYC be 66°F or above on May 2?") == ">=66"
    assert _short_bucket("Will the highest temperature in Paris be 24°C on May 2?") == "24"
    assert _short_bucket("≤64") == "<=64"
    assert _short_bucket(">=66") == ">=66"
    assert _short_bucket("24C") == "24"


def test_load_wu_final_max_reads_finalized_label_only():
    final_max = load_wu_final_max(_weather_db(), city="NYC", market_date="2026-05-02")
    assert final_max == 70.0
