import sqlite3

import pytest

from scripts import backtest_d0_nowcast as backtest
from scripts.backtest_d0_nowcast import aggregate_results, scored_trade_result
from wallet_analytics.d0_nowcast import parse_bucket_bounds, score_candidate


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


def test_main_smokes_input_dbs_and_writes_reports(tmp_path, capsys):
    wallet_db = tmp_path / "wallet.db"
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    output_dir = tmp_path / "reports"
    for db_path in (wallet_db, weather_db, market_db):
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
