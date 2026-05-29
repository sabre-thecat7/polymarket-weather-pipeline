import pytest

from v2.d0_xgb_strategy_router import D0XGBStrategyContext, classify_d0_xgb_strategy


def _ctx(**overrides):
    base = {
        "router_enabled": True,
        "router_version": "test_router",
        "side": "NO",
        "price": 0.55,
        "edge": 0.08,
        "edge_bucket": "5-10%",
        "hours_to_peak": 8.0,
        "local_hour": 15,
        "observed_max_source": "wu_intraday",
        "city_date_open_mtm": 0.0,
        "city_date_near_zero_open_count": 0,
        "yes_defensive_multiplier": 0.25,
        "yes_lotto_multiplier": 0.50,
        "short_peak_multiplier": 0.50,
        "local_noon_multiplier": 0.50,
        "city_drawdown_multiplier": 0.25,
        "iem_multiplier": 0.50,
        "city_drawdown_usd": -40.0,
        "near_zero_open_count_limit": 2,
    }
    base.update(overrides)
    return D0XGBStrategyContext(**base)


def test_no_standard_for_no_without_defensive_candidates():
    decision = classify_d0_xgb_strategy(_ctx())

    assert decision.label == "d0_xgb_no_standard"
    assert decision.size_multiplier == pytest.approx(1.0)
    assert decision.reasons == ("no_standard",)
    assert decision.router_version == "test_router"


def test_no_short_peak_defensive():
    decision = classify_d0_xgb_strategy(_ctx(hours_to_peak=4.0))

    assert decision.label == "d0_xgb_no_short_peak_defensive"
    assert decision.size_multiplier == pytest.approx(0.50)
    assert decision.reasons == ("hours_to_peak<=4.0",)


def test_no_local_noon_defensive():
    decision = classify_d0_xgb_strategy(_ctx(local_hour=10))

    assert decision.label == "d0_xgb_no_local_noon_defensive"
    assert decision.size_multiplier == pytest.approx(0.50)
    assert decision.reasons == ("local_hour_10_13",)


def test_yes_lotto_convex_small_from_computed_price_tier():
    decision = classify_d0_xgb_strategy(_ctx(side="YES", price=0.09))

    assert decision.label == "d0_xgb_yes_lotto_convex_small"
    assert decision.size_multiplier == pytest.approx(0.50)
    assert decision.reasons == ("yes_lotto",)


def test_yes_lotto_convex_small_from_normalized_supplied_price_tier():
    decision = classify_d0_xgb_strategy(_ctx(side="YES", price=0.20, price_tier=" Lotto "))

    assert decision.label == "d0_xgb_yes_lotto_convex_small"
    assert decision.size_multiplier == pytest.approx(0.50)
    assert decision.reasons == ("yes_lotto",)


def test_yes_non_lotto_defensive_min():
    decision = classify_d0_xgb_strategy(_ctx(side="YES", price=0.20))

    assert decision.label == "d0_xgb_yes_defensive_min"
    assert decision.size_multiplier == pytest.approx(0.25)
    assert decision.reasons == ("yes_defensive",)


@pytest.mark.parametrize(
    ("price", "expected_label", "expected_reason"),
    [
        (0.49, "d0_xgb_yes_defensive_min", "yes_defensive"),
        (0.69, "d0_xgb_yes_defensive_min", "yes_defensive"),
        (0.84, "d0_xgb_yes_defensive_min", "yes_defensive"),
        (0.85, "d0_xgb_yes_defensive_min", "yes_defensive"),
    ],
)
def test_yes_computed_non_lotto_price_tiers_are_defensive(
    price,
    expected_label,
    expected_reason,
):
    decision = classify_d0_xgb_strategy(_ctx(side="YES", price=price))

    assert decision.label == expected_label
    assert decision.size_multiplier == pytest.approx(0.25)
    assert decision.reasons == (expected_reason,)


def test_city_drawdown_defensive_wins_lowest_multiplier_and_keeps_all_reasons():
    decision = classify_d0_xgb_strategy(
        _ctx(
            side="YES",
            price=0.09,
            city_date_open_mtm=-40.0,
            observed_max_source="iem_asos",
        )
    )

    assert decision.label == "d0_xgb_city_drawdown_defensive"
    assert decision.size_multiplier == pytest.approx(0.25)
    assert decision.reasons == (
        "city_date_open_mtm<=-40.0",
        "source_iem_asos",
        "yes_lotto",
    )


def test_near_zero_open_count_uses_city_drawdown_defensive():
    decision = classify_d0_xgb_strategy(_ctx(city_date_near_zero_open_count=2))

    assert decision.label == "d0_xgb_city_drawdown_defensive"
    assert decision.size_multiplier == pytest.approx(0.25)
    assert decision.reasons == ("near_zero_open_count>=2",)


def test_iem_source_defensive():
    decision = classify_d0_xgb_strategy(_ctx(observed_max_source=" IEM_ASOS "))

    assert decision.label == "d0_xgb_iem_defensive"
    assert decision.size_multiplier == pytest.approx(0.50)
    assert decision.reasons == ("source_iem_asos",)


def test_router_disabled_short_circuits():
    decision = classify_d0_xgb_strategy(
        _ctx(
            router_enabled=False,
            side="YES",
            price_tier="lotto",
            city_date_open_mtm=-100.0,
        )
    )

    assert decision.label == "d0_xgb_router_disabled"
    assert decision.size_multiplier == pytest.approx(1.0)
    assert decision.reasons == ("router_disabled",)


def test_unknown_side_uses_default_standard():
    decision = classify_d0_xgb_strategy(_ctx(side="MAYBE"))

    assert decision.label == "d0_xgb_default_standard"
    assert decision.size_multiplier == pytest.approx(1.0)
    assert decision.reasons == ("default_standard",)


def test_string_numeric_short_peak_fields_are_safe_parsed():
    decision = classify_d0_xgb_strategy(_ctx(hours_to_peak="3.0"))

    assert decision.label == "d0_xgb_no_short_peak_defensive"
    assert decision.size_multiplier == pytest.approx(0.50)
    assert decision.reasons == ("hours_to_peak<=4.0",)


def test_string_numeric_local_hour_is_safe_parsed():
    decision = classify_d0_xgb_strategy(_ctx(local_hour="12"))

    assert decision.label == "d0_xgb_no_local_noon_defensive"
    assert decision.size_multiplier == pytest.approx(0.50)
    assert decision.reasons == ("local_hour_10_13",)


def test_string_numeric_city_drawdown_is_safe_parsed():
    decision = classify_d0_xgb_strategy(_ctx(city_date_open_mtm="-45.0"))

    assert decision.label == "d0_xgb_city_drawdown_defensive"
    assert decision.size_multiplier == pytest.approx(0.25)
    assert decision.reasons == ("city_date_open_mtm<=-40.0",)


def test_string_numeric_near_zero_count_is_safe_parsed():
    decision = classify_d0_xgb_strategy(_ctx(city_date_near_zero_open_count="2"))

    assert decision.label == "d0_xgb_city_drawdown_defensive"
    assert decision.size_multiplier == pytest.approx(0.25)
    assert decision.reasons == ("near_zero_open_count>=2",)
