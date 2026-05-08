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
