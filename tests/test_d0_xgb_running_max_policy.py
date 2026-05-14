import math
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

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


def d0_signal(**overrides):
    signal = {
        "signal_id": 9001,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "size_usd": 500.0,
        "edge": -0.08,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 3,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
        "order_action": "BUY",
        "local_hour": 15,
        "hours_to_peak": 1.0,
        "clob_token_id": "token_d0_xgb",
    }
    signal.update(overrides)
    return signal


def test_oms_identifies_d0_xgb_signal():
    from v2.oms import OMS

    oms = OMS(mode="live")
    assert oms._is_d0_xgb_running_max_signal(d0_signal()) is True


def test_oms_blocks_bad_d0_xgb_signal():
    from v2.oms import OMS

    oms = OMS(mode="live")
    assert oms._is_d0_xgb_running_max_signal(d0_signal(signal_source="ols")) is False


def test_oms_live_policy_allows_d0_xgb_yes_and_no():
    from v2.oms import OMS

    oms = OMS(mode="live")
    assert oms._live_buy_policy_reject_reason(d0_signal(side="NO", edge=-0.08)) is None
    assert oms._live_buy_policy_reject_reason(d0_signal(side="YES", price=0.20, edge=0.08)) is None


def test_oms_d0_xgb_skips_generic_xgb_live_size_cap(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_SIZE_MULTIPLIER", 0.5)
    monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_MAX_SIZE_USD", 7.0)
    oms = OMS(mode="live")

    size = oms._apply_xgb_live_sizing_controls(d0_signal(side="NO"), 500.0)
    size = oms._apply_d0_xgb_live_sizing_controls(d0_signal(side="NO"), size)

    assert size == pytest.approx(v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD)


def test_oms_applies_d0_xgb_no_size_cap():
    from v2.oms import OMS

    oms = OMS(mode="live")
    assert oms._apply_d0_xgb_live_sizing_controls(
        d0_signal(side="NO"),
        500.0,
    ) == pytest.approx(v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD)


def test_oms_applies_d0_xgb_proxy_source_size_downgrade():
    from v2.oms import OMS

    oms = OMS(mode="live")
    size = oms._apply_d0_xgb_live_sizing_controls(
        d0_signal(side="NO", observed_max_source="open_meteo_proxy"),
        500.0,
    )
    assert size == pytest.approx(
        v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD * v2cfg.V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER
    )


def test_oms_tags_live_d0_xgb_order_for_dashboard(monkeypatch):
    import asyncio

    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    oms = OMS(exchange=MagicMock(), mode="live")

    async def _run():
        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_insert_order", return_value=4242) as mock_insert,
            patch.object(
                oms,
                "_read_book_depth",
                new_callable=AsyncMock,
                return_value={"ask_depth": 0, "bid_depth": 0},
            ),
            patch.object(oms, "_place_live_order", new_callable=AsyncMock),
        ):
            result = await oms.on_signal(d0_signal())
        return result, mock_insert

    result, mock_insert = asyncio.run(_run())

    assert result is not None
    inserted = mock_insert.call_args.args[0]
    assert inserted["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert inserted["execution_stage"] == v2cfg.V2_D0_XGB_STAGE_PASSIVE
    assert inserted["size_usd"] == pytest.approx(v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD)
