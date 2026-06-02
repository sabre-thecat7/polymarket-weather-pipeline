from v2.tp_policy import (
    D0_XGB_NO_FIXED_TP,
    D0_XGB_YES_LOTTO_FIXED_TP,
    TP_BLOCKED_MIN_SHARES,
    TP_BLOCKED_PRICE_ABOVE_MAX,
    TP_EXIT_STYLE_FIXED,
    TP_EXIT_STYLE_TRAILING,
    compute_tp_exit_shares,
    is_activation_harvest_segment,
    maker_first_tp_price,
    select_tp_segment_for_order,
    tp_exit_style_for_segment,
)


def test_live_d0_xgb_no_fixed_tp_disabled_by_default():
    order = {
        "mode": "live",
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "metar",
        "observed_max_age_min": 30,
    }
    assert select_tp_segment_for_order(order) is None


def test_d0_xgb_yes_lotto_gets_fixed_3x_segment():
    order = {
        "mode": "live",
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "YES",
        "price": 0.04,
        "edge": 0.12,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_YES_LOTTO_FIXED_TP
    assert tp_exit_style_for_segment(D0_XGB_YES_LOTTO_FIXED_TP) == TP_EXIT_STYLE_FIXED


def test_non_live_d0_xgb_no_fixed_tp_remains_analyzable():
    order = {
        "mode": "dry",
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "metar",
        "observed_max_age_min": 30,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_NO_FIXED_TP


def test_live_d0_xgb_no_fixed_tp_can_be_enabled(monkeypatch):
    monkeypatch.setattr("v2.config.V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED", True)
    order = {
        "mode": "live",
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "metar",
        "observed_max_age_min": 30,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_NO_FIXED_TP


def test_d0_xgb_no_metar_edge_10_plus_gets_fixed_105_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "metar",
        "observed_max_age_min": 30,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_NO_FIXED_TP
    assert tp_exit_style_for_segment(D0_XGB_NO_FIXED_TP) == TP_EXIT_STYLE_FIXED


def test_d0_xgb_no_iem_edge_15_plus_gets_fixed_105_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.35,
        "edge": -0.22,
        "observed_max_source": "iem_asos",
        "observed_max_age_min": 12,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_NO_FIXED_TP


def test_d0_xgb_no_nws_stays_legacy_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "nws_latest",
        "observed_max_age_min": 5,
    }
    assert select_tp_segment_for_order(order) is None


def test_d0_xgb_no_open_meteo_stays_legacy_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "open_meteo_proxy",
        "observed_max_age_min": 5,
    }
    assert select_tp_segment_for_order(order) is None


def test_non_d0_or_non_xgb_stays_legacy_segment():
    assert select_tp_segment_for_order({"signal_source": "ols", "lead_hours": 0}) is None
    assert (
        select_tp_segment_for_order(
            {"signal_source": "xgb", "variant": "xgb_base", "lead_hours": 24}
        )
        is None
    )


def test_model_variant_key_is_supported_for_live_orders():
    order = {
        "signal_source": "xgb",
        "model_variant": "xgb_base",
        "lead_hours": 0,
        "side": "YES",
        "price": 0.04,
        "edge": 0.11,
        "observed_max_source": "metar",
        "observed_max_age_min": 10,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_YES_LOTTO_FIXED_TP


def test_existing_segments_remain_trailing_or_hold():
    assert tp_exit_style_for_segment("yes_lotto") == TP_EXIT_STYLE_TRAILING
    assert tp_exit_style_for_segment("no_mid") == "hold"


def test_compute_tp_exit_shares_uses_desired_when_above_minimum():
    shares, reason = compute_tp_exit_shares(
        position_shares=100.0,
        take_pct=0.75,
        min_order_shares=5.0,
    )
    assert shares == 75.0
    assert reason is None


def test_compute_tp_exit_shares_floors_to_five_when_position_can_support_it():
    shares, reason = compute_tp_exit_shares(
        position_shares=5.99,
        take_pct=0.75,
        min_order_shares=5.0,
    )
    assert shares == 5.0
    assert reason is None


def test_compute_tp_exit_shares_blocks_when_position_is_below_minimum():
    shares, reason = compute_tp_exit_shares(
        position_shares=4.99,
        take_pct=0.75,
        min_order_shares=5.0,
    )
    assert shares is None
    assert reason == TP_BLOCKED_MIN_SHARES


def test_compute_tp_exit_shares_blocks_tiny_sub_minimum_float():
    shares, reason = compute_tp_exit_shares(
        position_shares=4.9999999995,
        take_pct=0.75,
        min_order_shares=5.0,
    )
    assert shares is None
    assert reason == TP_BLOCKED_MIN_SHARES


def test_maker_first_tp_price_uses_activation_trigger_not_missing_bid():
    price, reason = maker_first_tp_price(
        entry_price=0.08,
        tp_activation=3.0,
        snapshot_price=None,
    )
    assert price == 0.24
    assert reason is None


def test_maker_first_tp_price_posts_above_live_bid_when_trigger_crossed():
    price, reason = maker_first_tp_price(
        entry_price=0.08,
        tp_activation=3.0,
        snapshot_price=0.25,
    )
    assert price == 0.26
    assert reason is None


def test_maker_first_tp_price_blocks_invalid_trigger_inputs():
    price, reason = maker_first_tp_price(
        entry_price=0.0,
        tp_activation=3.0,
        snapshot_price=0.31,
    )
    assert price is None
    assert reason == "blocked:missing_price"


def test_maker_first_tp_price_clamps_to_min_tick():
    price, reason = maker_first_tp_price(entry_price=0.001, tp_activation=3.0)
    assert price == 0.01
    assert reason is None


def test_maker_first_tp_price_clamps_to_max_tick():
    price, reason = maker_first_tp_price(entry_price=0.80, tp_activation=3.0)
    assert price is None
    assert reason == TP_BLOCKED_PRICE_ABOVE_MAX


def test_maker_first_tp_price_blocks_when_maker_tick_would_exceed_max():
    price, reason = maker_first_tp_price(
        entry_price=0.10,
        tp_activation=3.0,
        snapshot_price=0.99,
    )
    assert price is None
    assert reason == TP_BLOCKED_PRICE_ABOVE_MAX


def test_maker_first_tp_price_allows_max_tick_when_trigger_is_exact_max_without_bid():
    price, reason = maker_first_tp_price(entry_price=0.33, tp_activation=3.0)
    assert price == 0.99
    assert reason is None


def test_maker_first_tp_price_rounds_to_cent_tick():
    price, reason = maker_first_tp_price(entry_price=0.07, tp_activation=1.5)
    assert price == 0.11
    assert reason is None


def test_activation_harvest_scope_includes_d0_fixed_and_enabled_yes_segments():
    assert is_activation_harvest_segment("d0_xgb_yes_lotto_fixed_tp") is True
    assert is_activation_harvest_segment("d0_xgb_no_fixed_tp") is True
    assert is_activation_harvest_segment("yes_lotto") is True
    assert is_activation_harvest_segment("yes_lotto_tail") is True
    assert is_activation_harvest_segment("yes_edge_5_plus") is True
    assert is_activation_harvest_segment("no_mid") is False
