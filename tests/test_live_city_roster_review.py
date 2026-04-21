from scripts.build_live_city_roster_review import CityMetrics, recommend_roster_actions


def _metric(
    city: str,
    *,
    trades: int,
    dates: int,
    gross_win: float,
    gross_loss: float,
    pnl: float,
    alloc: float | None = None,
) -> CityMetrics:
    return CityMetrics(
        city=city,
        mode="dry",
        trades=trades,
        dates=dates,
        wins=max(trades - 5, 0),
        gross_win=gross_win,
        gross_loss=gross_loss,
        pnl=pnl,
        configured_live_allocation=alloc,
    )


def test_decision_grade_requires_both_trade_and_date_thresholds():
    assert (
        _metric("Milan", trades=20, dates=10, gross_win=10, gross_loss=5, pnl=5).decision_grade
        is True
    )
    assert (
        _metric("Milan", trades=19, dates=10, gross_win=10, gross_loss=5, pnl=5).decision_grade
        is False
    )
    assert (
        _metric("Milan", trades=20, dates=9, gross_win=10, gross_loss=5, pnl=5).decision_grade
        is False
    )


def test_recommend_roster_actions_requires_clear_gap():
    incumbent = _metric(
        "Milan", trades=22, dates=10, gross_win=85, gross_loss=100, pnl=-15, alloc=0.05
    )
    candidate = _metric("Tokyo", trades=30, dates=12, gross_win=126, gross_loss=90, pnl=20)

    actions = recommend_roster_actions([incumbent], [candidate])

    assert actions == []


def test_recommend_roster_actions_swaps_clear_replacement_case():
    incumbent = _metric(
        "Milan", trades=22, dates=10, gross_win=85, gross_loss=100, pnl=-32.58, alloc=0.05
    )
    candidate = _metric(
        "Toronto", trades=41, dates=11, gross_win=325.76, gross_loss=163.9, pnl=325.76
    )

    actions = recommend_roster_actions([incumbent], [candidate])

    assert len(actions) == 1
    action = actions[0]
    assert action.remove_city == "Milan"
    assert action.add_city == "Toronto"
    assert action.allocation == 0.05
