from v2.tp_policy import (
    D0_XGB_NO_FIXED_TP,
    D0_XGB_YES_LOTTO_FIXED_TP,
    TP_EXIT_STYLE_FIXED,
    TP_EXIT_STYLE_TRAILING,
    select_tp_segment_for_order,
    tp_exit_style_for_segment,
)


def test_d0_xgb_yes_lotto_gets_fixed_3x_segment():
    order = {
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
