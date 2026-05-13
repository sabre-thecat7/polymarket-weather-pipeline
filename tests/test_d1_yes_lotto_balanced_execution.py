import pytest

from v2.d1_yes_lotto_execution import (
    D1YesLottoDecision,
    all_in_edge,
    final_cross_decision,
    max_executable_price,
    next_passive_price,
    taker_fee,
)


def test_taker_fee_uses_conservative_weather_fee():
    assert taker_fee(0.08) == pytest.approx(0.00368)


def test_all_in_edge_subtracts_price_and_fee():
    assert all_in_edge(model_prob=0.12, price=0.08) == pytest.approx(0.03632)


def test_max_executable_price_never_reaches_ten_cents():
    assert max_executable_price(model_prob=0.20, min_edge=0.015) == pytest.approx(0.09)


def test_max_executable_price_uses_tick_grid():
    assert max_executable_price(
        model_prob=0.20,
        min_edge=0.015,
        tick=0.03,
    ) == pytest.approx(0.09)


def test_max_executable_price_rejects_non_finite_inputs():
    assert max_executable_price(model_prob=float("nan"), min_edge=0.015) is None
    assert max_executable_price(model_prob=0.20, min_edge=float("nan")) is None
    assert max_executable_price(model_prob=0.20, min_edge=float("inf")) is None
    assert max_executable_price(model_prob=0.20, min_edge=0.015, tick=-0.01) is None
    assert max_executable_price(model_prob=0.20, min_edge=0.015, tick=float("nan")) is None
    assert max_executable_price(model_prob=0.20, min_edge=0.015, tick=float("inf")) is None


def test_max_executable_price_has_no_hidden_lower_floor():
    assert max_executable_price(model_prob=0.04, min_edge=0.015) == pytest.approx(0.02)


def test_max_executable_price_requires_edge_floor():
    assert max_executable_price(model_prob=0.02, min_edge=0.015) is None
    assert max_executable_price(model_prob=0.095, min_edge=0.015) == pytest.approx(0.07)


def test_max_executable_price_requires_strictly_positive_all_in_edge():
    breakeven_model_prob = 0.01 + taker_fee(0.01)

    assert max_executable_price(model_prob=breakeven_model_prob, min_edge=0.0) is None


def test_next_passive_price_improves_one_tick_below_ask():
    decision = next_passive_price(
        current_price=0.04,
        bid=0.05,
        ask=0.08,
        model_prob=0.12,
        min_edge=0.015,
        tick=0.01,
    )

    assert decision == D1YesLottoDecision(
        action="repost",
        price=0.06,
        terminal_reason=None,
        stage="improve_1",
    )


def test_next_passive_price_does_not_cross_ask():
    decision = next_passive_price(
        current_price=0.08,
        bid=0.08,
        ask=0.09,
        model_prob=0.20,
        min_edge=0.015,
        tick=0.01,
    )

    assert decision.action == "hold"
    assert decision.price is None


def test_next_passive_price_holds_on_non_finite_book_inputs():
    for kwargs in (
        {"current_price": 0.04, "bid": 0.05, "ask": float("nan")},
        {"current_price": 0.04, "bid": float("inf"), "ask": 0.08},
        {"current_price": float("nan"), "bid": 0.05, "ask": 0.08},
    ):
        decision = next_passive_price(
            **kwargs,
            model_prob=0.12,
            min_edge=0.015,
            tick=0.01,
        )

        assert decision.action == "hold"
        assert decision.price is None


def test_final_cross_allowed_only_when_ask_is_lotto_and_edge_pays():
    decision = final_cross_decision(
        ask=0.09,
        model_prob=0.13,
        min_edge=0.015,
    )

    assert decision == D1YesLottoDecision(
        action="cross",
        price=0.09,
        terminal_reason=None,
        stage="cross",
    )


def test_final_cross_blocks_ten_cent_ask():
    decision = final_cross_decision(
        ask=0.10,
        model_prob=0.20,
        min_edge=0.015,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_price_not_lotto"


def test_final_cross_blocks_ask_that_rounds_to_ten_cents():
    decision = final_cross_decision(
        ask=0.095,
        model_prob=0.20,
        min_edge=0.015,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_price_not_lotto"


def test_final_cross_blocks_non_finite_inputs():
    for kwargs in (
        {"ask": float("nan"), "model_prob": 0.20, "min_edge": 0.015},
        {"ask": 0.09, "model_prob": float("nan"), "min_edge": 0.015},
        {"ask": 0.09, "model_prob": 0.20, "min_edge": float("nan")},
    ):
        decision = final_cross_decision(**kwargs)

        assert decision.action == "cancel"


def test_final_cross_blocks_weak_edge():
    decision = final_cross_decision(
        ask=0.09,
        model_prob=0.10,
        min_edge=0.015,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_edge_gone"


def test_final_cross_blocks_exact_edge_floor():
    ask = 0.09
    min_edge = 0.015
    decision = final_cross_decision(
        ask=ask,
        model_prob=ask + taker_fee(ask) + min_edge,
        min_edge=min_edge,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_edge_gone"
