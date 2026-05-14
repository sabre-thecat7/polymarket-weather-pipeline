import math

import v2.config as v2cfg


def reject_reason(**overrides):
    params = {
        "city": "NYC",
        "lead_hours": 3,
        "side": "YES",
        "price": 0.20,
        "edge": 0.08,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    params.update(overrides)
    return v2cfg.live_d0_xgb_reject_reason(**params)


def test_d0_xgb_accepts_yes_core_five_to_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.20, edge=0.05) is None
    assert reject_reason(side="YES", price=0.20, edge=0.149) is None


def test_d0_xgb_accepts_yes_lotto_below_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.08, edge=0.05) is None
    assert reject_reason(side="YES", price=0.08, edge=0.149) is None


def test_d0_xgb_blocks_yes_lotto_fifteen_percent_plus_edge():
    assert (
        reject_reason(side="YES", price=0.08, edge=0.15)
        == v2cfg.V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON
    )


def test_d0_xgb_accepts_no_all_tiers_at_five_percent_edge():
    assert reject_reason(side="NO", price=0.08, edge=-0.05) is None
    assert reject_reason(side="NO", price=0.25, edge=-0.05) is None
    assert reject_reason(side="NO", price=0.75, edge=-0.05) is None


def test_d0_xgb_blocks_non_xgb_or_non_d0():
    assert reject_reason(signal_source="ols") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON
    assert reject_reason(variant="xgb_cqr") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON
    assert reject_reason(lead_hours=12) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON


def test_d0_xgb_requires_fresh_observation_source():
    assert reject_reason(observed_max_source=None) == v2cfg.V2_D0_XGB_SOURCE_STALE_REJECT_REASON
    assert reject_reason(observed_max_age_min=999) == v2cfg.V2_D0_XGB_SOURCE_STALE_REJECT_REASON
    assert (
        reject_reason(observed_max_age_min=math.nan) == v2cfg.V2_D0_XGB_SOURCE_STALE_REJECT_REASON
    )


def test_d0_xgb_rejects_non_finite_edges():
    for edge in (math.nan, math.inf, -math.inf):
        assert reject_reason(edge=edge) == v2cfg.V2_LIVE_NO_MISSING_EDGE_REJECT_REASON


def test_d0_xgb_requires_side_consistent_edge_sign():
    assert reject_reason(side="YES", edge=-0.08) == v2cfg.V2_D0_XGB_EDGE_REJECT_REASON
    assert reject_reason(side="NO", edge=0.08) == v2cfg.V2_D0_XGB_EDGE_REJECT_REASON
