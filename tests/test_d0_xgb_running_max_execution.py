import pytest

from v2.d0_xgb_running_max_execution import (
    D0XGBDecision,
    final_cross_decision,
    max_executable_price,
    next_passive_price,
    retained_edge,
    side_model_prob,
    taker_fee,
)


def test_side_model_prob_uses_yes_probability_for_yes():
    assert (
        D0XGBDecision(action="wait", price=None, terminal_reason=None, stage=None).action == "wait"
    )
    assert side_model_prob(side="YES", bucket_yes_prob=0.37) == pytest.approx(0.37)


def test_side_model_prob_inverts_yes_probability_for_no():
    assert side_model_prob(side="NO", bucket_yes_prob=0.37) == pytest.approx(0.63)


def test_side_model_prob_rejects_invalid_side_or_probability():
    assert side_model_prob(side="MAYBE", bucket_yes_prob=0.37) is None
    assert side_model_prob(side="YES", bucket_yes_prob=-0.01) is None
    assert side_model_prob(side="YES", bucket_yes_prob=1.01) is None


def test_taker_fee_matches_existing_conservative_weather_fee():
    assert taker_fee(0.20) == pytest.approx(0.008)


def test_retained_edge_subtracts_entry_price_and_fee_for_yes():
    assert retained_edge(side="YES", bucket_yes_prob=0.30, price=0.20) == pytest.approx(0.092)


def test_retained_edge_subtracts_entry_price_and_fee_for_no():
    assert retained_edge(side="NO", bucket_yes_prob=0.30, price=0.60) == pytest.approx(0.088)


def test_max_executable_price_uses_side_probability():
    assert max_executable_price(
        side="NO",
        bucket_yes_prob=0.20,
        min_edge=0.03,
        tick=0.01,
    ) == pytest.approx(0.76)


def test_next_passive_price_improves_one_tick_below_ask():
    decision = next_passive_price(
        side="YES",
        bucket_yes_prob=0.30,
        current_price=0.20,
        bid=0.21,
        ask=0.24,
        min_edge=0.05,
        tick=0.01,
        repost_count=0,
    )

    assert decision == D0XGBDecision(
        action="repost",
        price=0.22,
        terminal_reason=None,
        stage="improve_1",
    )


def test_next_passive_price_never_crosses_ask():
    decision = next_passive_price(
        side="YES",
        bucket_yes_prob=0.30,
        current_price=0.23,
        bid=0.23,
        ask=0.24,
        min_edge=0.05,
        tick=0.01,
        repost_count=1,
    )

    assert decision.action == "hold"
    assert decision.price is None


def test_next_passive_price_treats_empty_ask_as_no_ask_cap():
    decision = next_passive_price(
        side="YES",
        bucket_yes_prob=0.30,
        current_price=0.20,
        bid=0.21,
        ask=0.0,
        min_edge=0.05,
        tick=0.01,
        repost_count=0,
    )

    assert decision == D0XGBDecision(
        action="repost",
        price=0.22,
        terminal_reason=None,
        stage="improve_1",
    )


def test_next_passive_price_treats_missing_bid_as_zero():
    decision = next_passive_price(
        side="YES",
        bucket_yes_prob=0.30,
        current_price=0.20,
        bid=None,
        ask=0.24,
        min_edge=0.05,
        tick=0.01,
        repost_count=0,
    )

    assert decision == D0XGBDecision(
        action="repost",
        price=0.21,
        terminal_reason=None,
        stage="improve_1",
    )


def test_final_cross_uses_marketable_limit_when_edge_survives():
    decision = final_cross_decision(
        side="YES",
        bucket_yes_prob=0.30,
        ask=0.20,
        min_edge=0.05,
    )

    assert decision == D0XGBDecision(
        action="cross",
        price=0.20,
        terminal_reason=None,
        stage="cross",
    )


def test_final_cross_blocks_when_retained_edge_is_weak():
    decision = final_cross_decision(
        side="YES",
        bucket_yes_prob=0.30,
        ask=0.27,
        min_edge=0.05,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_edge_gone"


def test_final_cross_rounds_up_to_keep_limit_marketable():
    decision = final_cross_decision(
        side="YES",
        bucket_yes_prob=0.30,
        ask=0.205,
        min_edge=0.05,
    )

    assert decision == D0XGBDecision(
        action="cross",
        price=0.21,
        terminal_reason=None,
        stage="cross",
    )
