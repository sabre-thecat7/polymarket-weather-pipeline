import pytest

from v2.d0_xgb_running_max_execution import (
    D0XGBDecision,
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
