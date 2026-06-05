import math
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import v2.config as v2cfg


@pytest.fixture(autouse=True)
def _pin_oms_datetime_for_d0_policy_tests(monkeypatch):
    import v2.oms as oms_mod

    fixed_now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    monkeypatch.setattr(oms_mod, "datetime", FixedDateTime)


def reject_reason(**overrides):
    params = {
        "city": "NYC",
        "lead_hours": 0,
        "side": "YES",
        "price": 0.20,
        "edge": 0.10,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "observed_max_source": "metar",
        "observed_max_age_min": 10,
    }
    params.update(overrides)
    return v2cfg.live_d0_xgb_reject_reason(**params)


def test_d0_xgb_accepts_yes_core_ten_to_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.20, edge=0.10) is None
    assert reject_reason(side="YES", price=0.20, edge=0.149) is None


def test_d0_xgb_accepts_yes_lotto_ten_to_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.08, edge=0.10) is None
    assert reject_reason(side="YES", price=0.08, edge=0.149) is None


def test_d0_xgb_blocks_yes_lotto_fifteen_percent_plus_edge():
    assert (
        reject_reason(side="YES", price=0.08, edge=0.15)
        == v2cfg.V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON
    )


def test_d0_xgb_accepts_no_all_tiers_at_ten_percent_edge():
    assert reject_reason(side="NO", price=0.08, edge=-0.10) is None
    assert reject_reason(side="NO", price=0.25, edge=-0.10) is None
    assert reject_reason(side="NO", price=0.75, edge=-0.10) is None


def test_d0_xgb_blocks_open_meteo_live_source_by_default(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", True)

    assert (
        reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="open_meteo", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="current", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )


def test_d0_xgb_keeps_reduced_source_quality_for_shadow_but_not_live_routing(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", False)

    # The legacy Open-Meteo flag no longer re-enables live D0 XGB routing.
    # It only preserves reduced source quality for shadow/analytics consumers.
    assert v2cfg.d0_xgb_source_quality("open_meteo_proxy", 10) == "reduced"
    assert v2cfg.d0_xgb_source_quality("nws_latest", 10) == "reduced"
    assert (
        reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="nws_latest", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    )


def test_d0_xgb_keeps_iem_metar_and_wu_full_confidence():
    assert v2cfg.d0_xgb_source_quality("iem_asos", 10) == "full"
    assert v2cfg.d0_xgb_source_quality("metar", 10) == "full"
    assert v2cfg.d0_xgb_source_quality("wu_intraday", 10) == "full"


def test_d0_xgb_blocks_five_to_ten_percent_edge_live_by_default(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE", True)

    assert (
        reject_reason(side="YES", price=0.20, edge=0.05)
        == v2cfg.V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON
    )
    assert (
        reject_reason(side="NO", price=0.75, edge=-0.099)
        == v2cfg.V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON
    )
    assert reject_reason(side="YES", price=0.20, edge=0.10) is None
    assert reject_reason(side="NO", price=0.75, edge=-0.10) is None


def test_d0_xgb_accepts_only_exact_lead_zero():
    assert reject_reason(lead_hours=0) is None
    assert reject_reason(lead_hours=1) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON
    assert reject_reason(lead_hours=11) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON
    assert reject_reason(lead_hours=12) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON


def test_d0_xgb_blocks_non_xgb_or_non_base_variant():
    assert reject_reason(signal_source="ols") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON
    assert reject_reason(variant="xgb_cqr") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON


def test_d0_xgb_requires_known_allowed_fresh_observation_source():
    assert (
        reject_reason(observed_max_source=None)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="")
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="bad_source")
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_UNKNOWN_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="nws_latest", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="nws", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="open_meteo", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )


def test_d0_xgb_requires_observation_age_at_or_below_live_limit(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", 20.0)

    assert reject_reason(observed_max_source="wu_intraday", observed_max_age_min=15.0) is None
    assert reject_reason(observed_max_source="iem_asos", observed_max_age_min=15.0) is None
    assert reject_reason(observed_max_source="metar", observed_max_age_min=15.0) is None
    assert reject_reason(observed_max_source="metar", observed_max_age_min=20.0) is None
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=20.1)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="iem_asos", observed_max_age_min=15.1)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="wu_intraday", observed_max_age_min=15.1)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=None)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=math.nan)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=-0.1)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    )


def test_d0_xgb_rejects_non_finite_edges():
    for edge in (math.nan, math.inf, -math.inf):
        assert reject_reason(edge=edge) == v2cfg.V2_LIVE_NO_MISSING_EDGE_REJECT_REASON


def test_d0_xgb_requires_side_consistent_edge_sign():
    assert reject_reason(side="YES", edge=-0.08) == v2cfg.V2_D0_XGB_EDGE_REJECT_REASON
    assert reject_reason(side="NO", edge=0.08) == v2cfg.V2_D0_XGB_EDGE_REJECT_REASON


def test_oms_live_d0_xgb_rejects_non_current_local_date(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    signal = d0_signal()
    signal["signal_source"] = "xgb"
    signal["variant"] = "xgb_base"
    signal["lead_hours"] = 0
    signal["observed_max_source"] = "metar"
    signal["observed_max_age_min"] = 5.0

    monkeypatch.setattr(oms, "_d0_xgb_signal_matches_current_local_date", lambda signal: False)

    assert oms._live_buy_policy_reject_reason(signal) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON


def test_d0_xgb_signal_local_date_helper_uses_city_timezone(monkeypatch):
    import v2.oms as oms_mod
    from v2.oms import OMS

    fixed_now = datetime(2026, 5, 14, 3, 30, tzinfo=timezone.utc)  # May 13 in New York

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

    oms = OMS(mode="live")
    monkeypatch.setattr(oms_mod, "datetime", FixedDateTime)

    assert oms._d0_xgb_signal_matches_current_local_date(
        {"city": "NYC", "market_date": "2026-05-13"}
    )
    assert not oms._d0_xgb_signal_matches_current_local_date(
        {"city": "NYC", "market_date": "2026-05-14"}
    )


@pytest.mark.asyncio
async def test_d0_xgb_source_metadata_blocks_latest_source_mismatch(monkeypatch):
    from v2.oms import OMS

    class Redis:
        async def hgetall(self, key):
            return {
                "observed_max_source": "metar",
                "latest_source": "open_meteo_proxy",
                "latest_time": "2026-05-13T15:45:00+00:00",
            }

    oms = OMS(mode="live")
    oms.redis = Redis()
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)

    result = await oms._d0_xgb_current_source_metadata({"city": "NYC", "market_date": "2026-05-13"})

    assert result == {"observed_max_source": None, "observed_max_age_min": None}


@pytest.mark.asyncio
async def test_d0_xgb_source_metadata_blocks_wrong_obs_local_date(monkeypatch):
    import v2.oms as oms_mod
    from v2.oms import OMS

    fixed_now = datetime(2026, 5, 14, 5, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    class Redis:
        async def hgetall(self, key):
            return {
                "observed_max_source": "metar",
                "latest_source": "metar",
                "latest_time": "2026-05-14T04:30:00+00:00",
            }

    oms = OMS(mode="live")
    oms.redis = Redis()
    monkeypatch.setattr(oms_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)

    result = await oms._d0_xgb_current_source_metadata({"city": "NYC", "market_date": "2026-05-13"})

    assert result == {"observed_max_source": None, "observed_max_age_min": None}


def d0_signal(**overrides):
    signal = {
        "signal_id": 9001,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "size_usd": 500.0,
        "edge": -0.10,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "observed_max_source": "metar",
        "observed_max_age_min": 10,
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
    assert oms._live_buy_policy_reject_reason(d0_signal(side="NO", edge=-0.10)) is None
    assert oms._live_buy_policy_reject_reason(d0_signal(side="YES", price=0.20, edge=0.10)) is None


def test_oms_live_policy_keeps_d0_xgb_specific_reject_reasons():
    from v2.oms import OMS

    oms = OMS(mode="live")
    assert (
        oms._live_buy_policy_reject_reason(d0_signal(observed_max_age_min=999))
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
    assert (
        oms._live_buy_policy_reject_reason(d0_signal(edge=-0.01))
        == v2cfg.V2_D0_XGB_EDGE_REJECT_REASON
    )
    assert (
        oms._live_buy_policy_reject_reason(d0_signal(side="YES", price=0.08, edge=0.16))
        == v2cfg.V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON
    )


def test_d0_xgb_policy_edge_rejects_wrong_side_direction():
    from v2.oms import OMS

    oms = OMS(mode="live")

    assert oms._d0_xgb_policy_edge(side="YES", raw_edge=0.08) == pytest.approx(0.08)
    assert oms._d0_xgb_policy_edge(side="YES", raw_edge=-0.08) is None
    assert oms._d0_xgb_policy_edge(side="NO", raw_edge=0.08) == pytest.approx(-0.08)
    assert oms._d0_xgb_policy_edge(side="NO", raw_edge=-0.08) is None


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


def test_oms_does_not_apply_d0_xgb_live_sizing_to_disallowed_open_meteo(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", False)
    oms = OMS(mode="live")
    signal = d0_signal(side="NO", observed_max_source="open_meteo_proxy")

    assert (
        oms._live_buy_policy_reject_reason(signal)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
    size = oms._apply_d0_xgb_live_sizing_controls(
        signal,
        500.0,
    )
    assert size == pytest.approx(500.0)


def test_oms_applies_d0_xgb_min_post_notional_after_risk_sizing():
    from v2.oms import OMS

    oms = OMS(mode="live")
    signal = d0_signal(side="YES", price=0.03, edge=0.10)

    size = oms._apply_d0_xgb_live_min_post_notional(signal, 1.0)

    assert size == pytest.approx(v2cfg.V2_D0_XGB_MIN_POST_NOTIONAL_USD)
    rounded_price, shares, _ = oms._calculate_order_size_metrics(signal["price"], size, 5)
    assert round(rounded_price * shares, 4) > 1.0


def test_oms_d0_xgb_min_post_notional_leaves_larger_size_unchanged():
    from v2.oms import OMS

    oms = OMS(mode="live")

    size = oms._apply_d0_xgb_live_min_post_notional(d0_signal(side="NO"), 10.0)

    assert size == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_d0_xgb_live_order_tops_up_to_five_shares_before_below_min_reject(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    oms = OMS(exchange=MagicMock(), mode="live")

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_d0_xgb_budget_reject_reason", return_value=None),
        patch.object(oms, "_insert_order", return_value=4242) as mock_insert,
        patch.object(
            oms,
            "_read_book_depth",
            new_callable=AsyncMock,
            return_value={"ask_depth": 0, "bid_depth": 0},
        ),
        patch.object(oms, "_place_live_order", new_callable=AsyncMock),
    ):
        order = await oms.on_signal(d0_signal(side="NO", price=0.60, edge=-0.10, size_usd=1.20))

    assert order is not None
    inserted = mock_insert.call_args.args[0]
    assert inserted.get("reject_reason") is None
    assert inserted["size_usd"] == pytest.approx(3.0)
    assert inserted["shares"] == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_d0_xgb_min_share_top_up_still_respects_budget_caps(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    oms = OMS(exchange=MagicMock(), mode="live")

    def budget_reject(signal, next_size_usd):
        assert next_size_usd == pytest.approx(3.0)
        return v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_d0_xgb_budget_reject_reason", side_effect=budget_reject),
        patch.object(oms, "_insert_order", return_value=4243) as mock_insert,
    ):
        result = await oms.on_signal(d0_signal(side="NO", price=0.60, edge=-0.10, size_usd=1.20))

    assert result is None
    inserted = mock_insert.call_args.args[0]
    assert inserted["reject_reason"] == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
    assert inserted["size_usd"] == pytest.approx(3.0)


@pytest.mark.asyncio
async def test_d0_xgb_min_share_top_up_bypasses_risk_size_shrink_after_gate_passes(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    risk_gate = MagicMock()
    risk_gate.check.return_value = (True, None, 0.4)
    oms = OMS(exchange=MagicMock(), mode="live", risk_gate=risk_gate)

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_d0_xgb_budget_reject_reason", return_value=None),
        patch.object(oms, "_insert_order", return_value=4244) as mock_insert,
        patch.object(
            oms,
            "_read_book_depth",
            new_callable=AsyncMock,
            return_value={"ask_depth": 0, "bid_depth": 0},
        ),
        patch.object(oms, "_place_live_order", new_callable=AsyncMock),
    ):
        result = await oms.on_signal(d0_signal(side="NO", price=0.60, edge=-0.10, size_usd=5.0))

    assert result is not None
    inserted = mock_insert.call_args.args[0]
    assert inserted.get("reject_reason") is None
    assert inserted["size_usd"] == pytest.approx(3.0)
    assert inserted["shares"] == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_d0_xgb_min_share_top_up_allows_float_near_share_floor(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    oms = OMS(exchange=MagicMock(), mode="live")

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_d0_xgb_budget_reject_reason", return_value=None),
        patch.object(oms, "_insert_order", return_value=4245) as mock_insert,
        patch.object(
            oms,
            "_read_book_depth",
            new_callable=AsyncMock,
            return_value={"ask_depth": 0, "bid_depth": 0},
        ),
        patch.object(oms, "_place_live_order", new_callable=AsyncMock),
    ):
        result = await oms.on_signal(
            d0_signal(
                city="Moscow",
                bucket="29°C",
                side="NO",
                price=0.665,
                edge=-0.2357,
                size_usd=3.3,
            )
        )

    assert result is not None
    inserted = mock_insert.call_args.args[0]
    assert inserted.get("reject_reason") is None
    assert inserted["size_usd"] == pytest.approx(3.3)
    assert inserted["shares"] == pytest.approx(5.0)


def test_d0_xgb_min_share_top_up_does_not_apply_to_sell_actions(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    oms = OMS(mode="live")

    size = oms._apply_d0_xgb_live_min_shares(
        d0_signal(order_action="SELL", side="NO", price=0.60, edge=-0.10),
        size=1.20,
        rounded_price=0.60,
        min_order_shares=5.0,
    )

    assert size == pytest.approx(1.20)


@pytest.mark.parametrize(
    ("mode", "signal_overrides"),
    [
        ("dry", {}),
        ("live", {"signal_source": "ols"}),
    ],
)
def test_d0_xgb_min_share_top_up_does_not_apply_outside_live_xgb_sleeve(
    monkeypatch,
    mode,
    signal_overrides,
):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    oms = OMS(mode=mode)

    size = oms._apply_d0_xgb_live_min_shares(
        d0_signal(side="NO", price=0.60, edge=-0.10, **signal_overrides),
        size=1.20,
        rounded_price=0.60,
        min_order_shares=5.0,
    )

    assert size == pytest.approx(1.20)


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
            patch("v2.bankroll.effective_bankroll", return_value=2500.0),
            patch.object(oms, "_place_live_order", new_callable=AsyncMock),
        ):
            result = await oms.on_signal(d0_signal())
        return result, mock_insert

    result, mock_insert = asyncio.run(_run())

    assert result is not None
    inserted = mock_insert.call_args.args[0]
    assert inserted["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert inserted["execution_stage"] == v2cfg.V2_D0_XGB_STAGE_PASSIVE
    assert inserted["size_usd"] == pytest.approx(
        v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD * v2cfg.V2_D0_XGB_SHORT_PEAK_MULTIPLIER
    )
    assert inserted["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"


def test_d0_xgb_budget_rejects_when_total_cap_used(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_load_d0_xgb_deployed", lambda **kwargs: (2500.0, 0.0, 0.0, 0.0))

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
    )


def test_d0_xgb_budget_rejects_when_city_cap_used(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_load_d0_xgb_deployed", lambda **kwargs: (100.0, 200.0, 0.0, 0.0))

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_CITY_BUDGET_REJECT_REASON
    )


def test_d0_xgb_budget_rejects_when_side_cap_used(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(
        oms,
        "_load_d0_xgb_deployed",
        lambda **kwargs: (100.0, 0.0, v2cfg.V2_D0_XGB_NO_BUDGET_USD, 0.0),
    )

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
    )


def test_d0_xgb_budget_rejects_reprice_when_retained_exposure_breaches_total(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_load_d0_xgb_deployed", lambda **kwargs: (2490.0, 0.0, 0.0, 0.0))
    monkeypatch.setattr(oms, "_d0_xgb_retained_exposure_usd", lambda order_id: 15.0)

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(_reprice_cancel_db_id=17), 1.0)
        == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
    )


def test_d0_xgb_budget_rejects_when_city_side_cap_used(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(
        oms,
        "_load_d0_xgb_deployed",
        lambda **kwargs: (100.0, 0.0, 0.0, v2cfg.V2_D0_XGB_NO_MAX_CITY_DAY_USD),
    )

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_CITY_BUDGET_REJECT_REASON
    )


def test_d0_xgb_budget_rejects_when_yes_city_side_cap_used(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(
        oms,
        "_load_d0_xgb_deployed",
        lambda **kwargs: (100.0, 0.0, 0.0, v2cfg.V2_D0_XGB_YES_MAX_CITY_DAY_USD),
    )

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="YES", price=0.20, edge=0.10), 10.0)
        == v2cfg.V2_D0_XGB_CITY_BUDGET_REJECT_REASON
    )


def test_d0_xgb_live_policy_rejects_city_outside_d0_roster(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"Tokyo"})
    oms = OMS(mode="live")

    assert (
        oms._live_buy_policy_reject_reason(d0_signal(city="NYC"))
        == v2cfg.V2_D0_XGB_CITY_REJECT_REASON
    )


def test_load_d0_xgb_deployed_filters_live_buy_algo_and_active_status(tmp_path):
    import sqlite3

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_budget.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    conn = _conn()
    conn.execute(
        """CREATE TABLE v2_orders (
               mode TEXT,
               order_action TEXT,
               execution_algo TEXT,
               status TEXT,
               size_usd REAL,
               city TEXT,
               market_date TEXT,
               side TEXT
           )"""
    )
    rows = [
        ("live", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "filled", 10.0, "NYC", "2026-05-13", "NO"),
        ("live", None, v2cfg.V2_D0_XGB_ALGO_NAME, "new", 20.0, "NYC", "2026-05-13", "NO"),
        ("live", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "sent", 30.0, "NYC", "2026-05-13", "YES"),
        ("live", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "acked", 40.0, "Chicago", "2026-05-13", "NO"),
        ("live", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "partial", 50.0, "NYC", "2026-05-14", "NO"),
        ("dry", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "acked", 100.0, "NYC", "2026-05-13", "NO"),
        ("live", "SELL", v2cfg.V2_D0_XGB_ALGO_NAME, "acked", 100.0, "NYC", "2026-05-13", "NO"),
        ("live", "BUY", "other_algo", "acked", 100.0, "NYC", "2026-05-13", "NO"),
        ("live", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "cancelled", 100.0, "NYC", "2026-05-13", "NO"),
        ("live", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "resolved", 100.0, "NYC", "2026-05-13", "NO"),
        ("live", "BUY", v2cfg.V2_D0_XGB_ALGO_NAME, "rejected", 100.0, "NYC", "2026-05-13", "NO"),
    ]
    conn.executemany(
        """INSERT INTO v2_orders (
               mode, order_action, execution_algo, status, size_usd,
               city, market_date, side
           )
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    conn.close()

    oms = object.__new__(OMS)
    oms.mode = "live"
    with patch("v2.oms.get_conn", side_effect=_conn):
        total, city_total, side_total, city_side_total = oms._load_d0_xgb_deployed(
            city="NYC",
            market_date="2026-05-13",
            side="NO",
        )

    assert total == pytest.approx(150.0)
    assert city_total == pytest.approx(60.0)
    assert side_total == pytest.approx(120.0)
    assert city_side_total == pytest.approx(30.0)


def test_load_d0_xgb_deployed_counts_cancelled_partial_fills(tmp_path):
    import sqlite3

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_cancelled_partial_budget.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    conn = _conn()
    conn.execute(
        """CREATE TABLE v2_orders (
               id INTEGER PRIMARY KEY,
               mode TEXT,
               order_action TEXT,
               execution_algo TEXT,
               status TEXT,
               size_usd REAL,
               city TEXT,
               market_date TEXT,
               side TEXT
           )"""
    )
    conn.execute(
        """CREATE TABLE v2_fills (
               order_id INTEGER,
               shares_filled REAL,
               fill_price REAL
           )"""
    )
    conn.executemany(
        """INSERT INTO v2_orders (
               id, mode, order_action, execution_algo, status, size_usd,
               city, market_date, side
           )
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "live",
                "BUY",
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "acked",
                50.0,
                "NYC",
                "2026-05-13",
                "NO",
            ),
            (
                2,
                "live",
                "BUY",
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "cancelled",
                100.0,
                "NYC",
                "2026-05-13",
                "NO",
            ),
            (
                3,
                "live",
                "BUY",
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "cancelled",
                100.0,
                "Chicago",
                "2026-05-13",
                "YES",
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO v2_fills (order_id, shares_filled, fill_price) VALUES (?, ?, ?)",
        [(2, 20.0, 0.25), (3, 10.0, 0.30)],
    )
    conn.commit()
    conn.close()

    oms = object.__new__(OMS)
    oms.mode = "live"
    with patch("v2.oms.get_conn", side_effect=_conn):
        total, city_total, side_total, city_side_total = oms._load_d0_xgb_deployed(
            city="NYC",
            market_date="2026-05-13",
            side="NO",
        )

    assert total == pytest.approx(58.0)
    assert city_total == pytest.approx(55.0)
    assert side_total == pytest.approx(55.0)
    assert city_side_total == pytest.approx(55.0)


def test_load_d0_xgb_deployed_excludes_closed_positions(tmp_path):
    import sqlite3

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_closed_positions_budget.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    conn = _conn()
    conn.execute(
        """CREATE TABLE v2_orders (
               id INTEGER PRIMARY KEY,
               mode TEXT,
               order_action TEXT,
               execution_algo TEXT,
               status TEXT,
               size_usd REAL,
               city TEXT,
               market_date TEXT,
               side TEXT
           )"""
    )
    conn.execute("CREATE TABLE v2_positions (order_id INTEGER, status TEXT)")
    conn.executemany(
        """INSERT INTO v2_orders (
               id, mode, order_action, execution_algo, status, size_usd,
               city, market_date, side
           )
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "live",
                "BUY",
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "filled",
                100.0,
                "NYC",
                "2026-05-13",
                "NO",
            ),
            (
                2,
                "live",
                "BUY",
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "acked",
                25.0,
                "NYC",
                "2026-05-13",
                "NO",
            ),
        ],
    )
    conn.execute("INSERT INTO v2_positions (order_id, status) VALUES (?, ?)", (1, "closed"))
    conn.commit()
    conn.close()

    oms = object.__new__(OMS)
    oms.mode = "live"
    with patch("v2.oms.get_conn", side_effect=_conn):
        total, city_total, side_total, city_side_total = oms._load_d0_xgb_deployed(
            city="NYC",
            market_date="2026-05-13",
            side="NO",
        )

    assert total == pytest.approx(25.0)
    assert city_total == pytest.approx(25.0)
    assert side_total == pytest.approx(25.0)
    assert city_side_total == pytest.approx(25.0)


def test_load_d0_xgb_deployed_respects_exclude_order_id(tmp_path):
    import sqlite3

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_exclude_budget.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    conn = _conn()
    conn.execute(
        """CREATE TABLE v2_orders (
               id INTEGER PRIMARY KEY,
               mode TEXT,
               order_action TEXT,
               execution_algo TEXT,
               status TEXT,
               size_usd REAL,
               city TEXT,
               market_date TEXT,
               side TEXT
           )"""
    )
    conn.executemany(
        """INSERT INTO v2_orders (
               id, mode, order_action, execution_algo, status, size_usd,
               city, market_date, side
           )
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "live",
                "BUY",
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "acked",
                100.0,
                "NYC",
                "2026-05-13",
                "NO",
            ),
            (
                2,
                "live",
                "BUY",
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "acked",
                25.0,
                "NYC",
                "2026-05-13",
                "NO",
            ),
        ],
    )
    conn.commit()
    conn.close()

    oms = object.__new__(OMS)
    oms.mode = "live"
    with patch("v2.oms.get_conn", side_effect=_conn):
        total, city_total, side_total, city_side_total = oms._load_d0_xgb_deployed(
            city="NYC",
            market_date="2026-05-13",
            side="NO",
            exclude_order_id=1,
        )

    assert total == pytest.approx(25.0)
    assert city_total == pytest.approx(25.0)
    assert side_total == pytest.approx(25.0)
    assert city_side_total == pytest.approx(25.0)


def test_get_open_d0_xgb_orders_works_on_fresh_schema(tmp_path):
    import sqlite3

    from v2.oms import _CREATE_V2_ORDERS, OMS

    db_path = tmp_path / "d0_xgb_fresh_schema.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    conn = _conn()
    conn.execute(_CREATE_V2_ORDERS)
    conn.execute(
        """INSERT INTO v2_orders (
               ts, city, market_date, bucket, side, price, size_usd, shares,
           edge, signal_source, status, condition_id, clob_token_id,
           lead_hours, local_hour, hours_to_peak, mode, execution_algo,
           model_prob, observed_max_source, observed_max_age_min,
           parent_order_id, root_signal_id, model_variant,
           created_at, updated_at
       )
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "2026-05-13T12:00:00+00:00",
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            0.25,
            50.0,
            200.0,
            -0.08,
            "xgb",
            "acked",
            "cond",
            "token",
            0,
            15,
            1.0,
            "live",
            v2cfg.V2_D0_XGB_ALGO_NAME,
            0.20,
            "metar",
            12.0,
            10,
            9001,
            "xgb_base",
            "2026-05-13T12:00:00+00:00",
            "2026-05-13T12:00:00+00:00",
        ),
    )
    conn.commit()
    conn.close()

    oms = object.__new__(OMS)
    oms.mode = "live"
    with patch("v2.oms.get_conn", side_effect=_conn):
        orders = oms._get_open_d0_xgb_orders()

    assert len(orders) == 1
    assert orders[0]["model_prob"] == pytest.approx(0.20)
    assert orders[0]["observed_max_source"] == "metar"
    assert orders[0]["parent_order_id"] == 10
    assert orders[0]["root_signal_id"] == 9001
    assert orders[0]["model_variant"] == "xgb_base"


def test_insert_order_persists_replacement_lineage(tmp_path):
    import sqlite3

    from v2.oms import OMS, OrderState

    db_path = tmp_path / "d0_xgb_lineage_insert.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    oms = object.__new__(OMS)
    with patch("v2.oms.get_conn", side_effect=_conn):
        oms._ensure_tables()
        order_id = oms._insert_order(
            {
                "signal_id": 9002,
                "parent_order_id": 10,
                "root_signal_id": 9001,
                "model_variant": "xgb_base",
                "city": "NYC",
                "market_date": "2026-05-13",
                "bucket": "70-71",
                "side": "NO",
                "price": 0.27,
                "size_usd": 25.0,
                "shares": 92.59,
                "edge": -0.10,
                "signal_source": "xgb",
                "status": OrderState.NEW.value,
                "condition_id": "cond",
                "clob_token_id": "token",
                "lead_hours": 0,
                "local_hour": 15,
                "hours_to_peak": 1.0,
                "mode": "live",
                "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
                "created_at": "2026-05-13T12:00:00+00:00",
                "updated_at": "2026-05-13T12:00:00+00:00",
            }
        )

        conn = _conn()
        row = conn.execute(
            "SELECT parent_order_id, root_signal_id, model_variant FROM v2_orders WHERE id = ?",
            (order_id,),
        ).fetchone()
        conn.close()

    assert dict(row) == {
        "parent_order_id": 10,
        "root_signal_id": 9001,
        "model_variant": "xgb_base",
    }


def test_insert_order_defaults_root_signal_id_from_signal_id(tmp_path):
    import sqlite3

    from v2.oms import OMS, OrderState

    db_path = tmp_path / "d0_xgb_lineage_root_default.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    oms = object.__new__(OMS)
    with patch("v2.oms.get_conn", side_effect=_conn):
        oms._ensure_tables()
        order_id = oms._insert_order(
            {
                "signal_id": 9003,
                "model_variant": "xgb_base",
                "city": "NYC",
                "market_date": "2026-05-13",
                "bucket": "70-71",
                "side": "NO",
                "price": 0.27,
                "size_usd": 25.0,
                "shares": 92.59,
                "edge": -0.10,
                "signal_source": "xgb",
                "status": OrderState.NEW.value,
                "condition_id": "cond",
                "clob_token_id": "token",
                "lead_hours": 0,
                "local_hour": 15,
                "hours_to_peak": 1.0,
                "mode": "live",
                "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
                "created_at": "2026-05-13T12:00:00+00:00",
                "updated_at": "2026-05-13T12:00:00+00:00",
            }
        )

        conn = _conn()
        row = conn.execute(
            "SELECT signal_id, root_signal_id, model_variant FROM v2_orders WHERE id = ?",
            (order_id,),
        ).fetchone()
        conn.close()

    assert dict(row) == {
        "signal_id": 9003,
        "root_signal_id": 9003,
        "model_variant": "xgb_base",
    }


def test_oms_migrates_legacy_d0_xgb_order_metadata_columns(tmp_path):
    import sqlite3

    from v2.oms import _CREATE_V2_ORDERS, OMS

    db_path = tmp_path / "d0_xgb_legacy_schema.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    legacy_schema = _CREATE_V2_ORDERS
    for line in (
        "    attempt_started_at TEXT,\n",
        "    repost_count INTEGER DEFAULT 0,\n",
        "    execution_stage TEXT,\n",
        "    terminal_reason TEXT,\n",
        "    model_prob REAL,\n",
        "    observed_max_source TEXT,\n",
        "    observed_max_age_min REAL,\n",
        "    parent_order_id INTEGER,\n",
        "    root_signal_id INTEGER,\n",
        "    model_variant TEXT,\n",
    ):
        legacy_schema = legacy_schema.replace(line, "")

    conn = _conn()
    conn.execute(legacy_schema)
    conn.execute(
        """INSERT INTO v2_orders (
               ts, city, market_date, bucket, side, price, size_usd, shares,
               edge, signal_source, status, condition_id, clob_token_id,
               lead_hours, local_hour, hours_to_peak, mode, execution_algo,
               created_at, updated_at
           )
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "2026-05-13T12:00:00+00:00",
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            0.25,
            50.0,
            200.0,
            -0.08,
            "xgb",
            "acked",
            "cond",
            "token",
            0,
            15,
            1.0,
            "live",
            v2cfg.V2_D0_XGB_ALGO_NAME,
            "2026-05-13T12:00:00+00:00",
            "2026-05-13T12:00:00+00:00",
        ),
    )
    conn.commit()
    conn.close()

    oms = object.__new__(OMS)
    oms.mode = "live"
    with patch("v2.oms.get_conn", side_effect=_conn):
        oms._ensure_tables()
        columns_conn = _conn()
        columns = {row["name"] for row in columns_conn.execute("PRAGMA table_info(v2_orders)")}
        columns_conn.close()
        orders = oms._get_open_d0_xgb_orders()

    assert {
        "attempt_started_at",
        "repost_count",
        "execution_stage",
        "terminal_reason",
        "model_prob",
        "observed_max_source",
        "observed_max_age_min",
        "parent_order_id",
        "root_signal_id",
        "model_variant",
    } <= columns
    assert len(orders) == 1
    assert orders[0]["model_prob"] is None


def test_oms_migrates_legacy_d0_xgb_ghost_proof_columns(tmp_path):
    import sqlite3

    from v2.oms import _CREATE_V2_ORDERS, OMS

    db_path = tmp_path / "d0_xgb_legacy_ghost_schema.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    legacy_schema = _CREATE_V2_ORDERS.replace(
        "    ghost_proof_count INTEGER DEFAULT 0,\n", ""
    ).replace("    ghost_last_proof_at TEXT,\n", "")

    conn = _conn()
    conn.execute(legacy_schema)
    conn.execute(
        """INSERT INTO v2_orders (
               ts, city, market_date, bucket, side, price, size_usd,
               status, mode, execution_algo, order_hash, clob_order_id,
               created_at, updated_at
           ) VALUES (
               '2026-05-13T15:00:00+00:00', 'NYC', '2026-05-13',
               '70-71', 'NO', 0.5, 10.0, 'sent', 'live', ?,
               '0xhash', NULL, '2026-05-13T15:00:00+00:00',
               '2026-05-13T15:00:00+00:00'
           )""",
        [v2cfg.V2_D0_XGB_ALGO_NAME],
    )
    conn.commit()
    conn.close()

    oms = object.__new__(OMS)
    oms.mode = "live"
    with patch("v2.oms.get_conn", side_effect=_conn):
        oms._ensure_tables()
        columns_conn = _conn()
        columns = {
            row["name"]: row
            for row in columns_conn.execute("PRAGMA table_info(v2_orders)").fetchall()
        }
        row = columns_conn.execute(
            "SELECT ghost_proof_count, ghost_last_proof_at FROM v2_orders WHERE id = 1"
        ).fetchone()
        columns_conn.close()
        orders = oms._get_open_d0_xgb_orders()

    assert "ghost_proof_count" in columns
    assert "ghost_last_proof_at" in columns
    assert row["ghost_proof_count"] == 0
    assert row["ghost_last_proof_at"] is None
    assert orders[0]["ghost_proof_count"] == 0
    assert orders[0]["ghost_last_proof_at"] is None


def test_live_d0_xgb_placement_preserves_algo_and_posts_order_price(monkeypatch):
    import asyncio

    from v2.oms import OMS

    class Exchange:
        def __init__(self):
            self.created = None
            self.posted = None

        def create_signed_order(self, token_id, side, price, size, condition_id=None):
            self.created = {
                "token_id": token_id,
                "side": side,
                "price": price,
                "size": size,
                "condition_id": condition_id,
            }
            return {
                "order_hash": "0xabc",
                "rounded_price": price,
                "shares": size / price,
                "signed_order": {"hash": "0xabc"},
            }

        async def post_signed_order(self, signed_order, *, side, token_id, price, size):
            self.posted = {
                "signed_order": signed_order,
                "side": side,
                "token_id": token_id,
                "price": price,
                "size": size,
            }
            return {"orderID": "0xabc"}

    exchange = Exchange()
    oms = OMS(exchange=exchange, mode="live")
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)

    acked = []
    with (
        patch.object(oms, "_update_order_status"),
        patch.object(oms, "_persist_pre_post_order_identity", return_value=True),
        patch.object(oms, "_update_order_acked", side_effect=lambda *args: acked.append(args)),
        patch.object(oms, "_validate_order_hash"),
    ):
        asyncio.run(
            oms._place_live_order(
                {
                    "id": 77,
                    "city": "NYC",
                    "market_date": "2026-05-13",
                    "bucket": "70-71",
                    "side": "NO",
                    "price": 0.47,
                    "size_usd": 47.0,
                    "bid": 0.45,
                    "ask": 0.50,
                    "book_depth": 25.0,
                    "mode": "live",
                    "condition_id": "cond",
                    "clob_token_id": "token",
                    "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
                }
            )
        )

    assert exchange.created["price"] == pytest.approx(0.47)
    assert exchange.posted["price"] == pytest.approx(0.47)
    assert acked[-1] == (77, "0xabc", v2cfg.V2_D0_XGB_ALGO_NAME)


@pytest.mark.asyncio
async def test_live_single_order_terminal_post_reject_does_not_leave_sent(monkeypatch):
    from v2.oms import OMS

    exchange = MagicMock()
    exchange.create_signed_order.return_value = {
        "signed_order": object(),
        "order_hash": "0x" + "ab" * 32,
        "rounded_price": 0.5,
        "shares": 20.0,
    }
    exchange.post_signed_order = AsyncMock(
        return_value={
            "rejected": True,
            "reject_reason": "clob_region_restricted",
            "status_code": 403,
        }
    )
    oms = OMS(mode="live", exchange=exchange)
    order = {
        "id": 777,
        "city": "NYC",
        "market_date": "2026-05-14",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.5,
        "size_usd": 10.0,
        "bid": 0.49,
        "ask": 0.51,
        "book_depth": 100.0,
        "clob_token_id": "token-no",
        "condition_id": "condition",
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
    }

    with (
        patch.object(oms, "_live_order_placement_enabled", return_value=True),
        patch.object(oms, "_update_order_status", return_value=True),
        patch.object(oms, "_persist_pre_post_order_identity", return_value=True),
        patch.object(oms, "_mark_order_rejected", return_value=True) as mark_rejected,
    ):
        await oms._place_live_order(order)

    mark_rejected.assert_called_once_with(777, "clob_region_restricted")
    assert order["status"] == "rejected"


@pytest.mark.asyncio
async def test_live_exit_terminal_post_reject_does_not_leave_sent():
    from v2.oms import OMS

    exchange = MagicMock()
    exchange.create_signed_order.return_value = {
        "signed_order": object(),
        "order_hash": "0x" + "cd" * 32,
        "rounded_price": 0.5,
        "shares": 20.0,
    }
    exchange.post_signed_order = AsyncMock(
        return_value={
            "rejected": True,
            "reject_reason": "clob_auth_rejected",
            "status_code": 401,
        }
    )
    oms = OMS(mode="live", exchange=exchange)
    order = {
        "id": 778,
        "source_position_id": 42,
        "city": "NYC",
        "market_date": "2026-05-14",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.5,
        "size_usd": 10.0,
        "clob_token_id": "token-no",
        "condition_id": "condition",
        "status": "new",
    }

    def set_status(order_id, new_status):
        assert order_id == 778
        order["status"] = new_status.value
        return True

    def mark_rejected(order_id, reason):
        assert order_id == 778
        order["status"] = "rejected"
        order["reject_reason"] = reason
        return True

    with (
        patch.object(oms, "_live_order_placement_enabled", return_value=True),
        patch.object(oms, "_update_order_status", side_effect=set_status),
        patch.object(oms, "_persist_pre_post_order_identity", return_value=True),
        patch.object(oms, "_mark_order_rejected", side_effect=mark_rejected) as mark_rejected,
        patch.object(oms, "_update_order_acked") as update_acked,
    ):
        await oms._place_live_exit_order(order)

    mark_rejected.assert_called_once_with(778, "clob_auth_rejected")
    update_acked.assert_not_called()
    assert order["reject_reason"] == "clob_auth_rejected"
    assert order["status"] == "rejected"


def test_get_current_edge_context_uses_xgb_for_d0_revalidation():
    import asyncio

    from v2.oms import OMS

    class Redis:
        async def hgetall(self, key):
            if "market" in key:
                return {"70-71": "0.60"}
            if "forecast" in key:
                return {"gfs": "70", "ts": "2026-05-13T12:00:00+00:00"}
            return {}

    class ModelServer:
        def __init__(self):
            self.called = None

        def predict_xgb(
            self,
            city,
            forecasts,
            market_date,
            lead_hours,
            ensemble_spread=None,
            buckets=None,
        ):
            self.called = ("xgb", city, market_date, lead_hours, dict(forecasts))
            self.buckets = buckets
            return {"bucket_probs": {"70-71": 0.40}}

        def predict(self, *args, **kwargs):
            raise AssertionError("D0 XGB revalidation must not use OLS predict")

    model_server = ModelServer()
    oms = OMS(mode="live", redis_client=Redis(), model_server=model_server)

    context = asyncio.run(
        oms._get_current_edge_context(
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            signal_source="xgb",
            variant="xgb_base",
            lead_hours=0,
        )
    )

    assert context["edge"] == pytest.approx(0.20)
    assert context["model_prob"] == pytest.approx(0.40)
    assert model_server.called[:4] == ("xgb", "NYC", "2026-05-13", 0)


def test_get_current_edge_context_matches_full_market_labels():
    import asyncio

    from v2.oms import OMS

    full_label = "Will the high be between 70-71°F on May 13?"

    class Redis:
        async def hgetall(self, key):
            if "market" in key:
                return {full_label: "0.60"}
            if "forecast" in key:
                return {"gfs": "70"}
            return {}

    class ModelServer:
        def __init__(self):
            self.buckets = None

        def predict_xgb(
            self,
            city,
            forecasts,
            market_date,
            lead_hours,
            ensemble_spread=None,
            buckets=None,
        ):
            self.buckets = buckets
            return {"bucket_probs": {full_label: 0.40}}

    model_server = ModelServer()
    oms = OMS(mode="live", redis_client=Redis(), model_server=model_server)

    context = asyncio.run(
        oms._get_current_edge_context(
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            signal_source="xgb",
            variant="xgb_base",
            lead_hours=0,
        )
    )

    assert context["market_price"] == pytest.approx(0.60)
    assert context["model_prob"] == pytest.approx(0.40)
    assert model_server.buckets == [(full_label, 70.0, 72.0)]


def test_oms_persists_d0_xgb_budget_rejection(monkeypatch):
    import asyncio

    from v2.oms import OMS, OrderState

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    oms = OMS(exchange=MagicMock(), mode="live")

    async def _run():
        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(
                oms,
                "_d0_xgb_budget_reject_reason",
                return_value=v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON,
            ),
            patch.object(oms, "_insert_order", return_value=4243) as mock_insert,
        ):
            result = await oms.on_signal(d0_signal())
        return result, mock_insert

    result, mock_insert = asyncio.run(_run())

    assert result is None
    inserted = mock_insert.call_args.args[0]
    assert inserted["status"] == OrderState.REJECTED.value
    assert inserted["reject_reason"] == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON


def test_oms_persists_d0_xgb_policy_rejection_with_strategy_tag(monkeypatch):
    import asyncio

    from v2.oms import OMS, OrderState

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    oms = OMS(exchange=MagicMock(), mode="live")

    async def _run():
        with patch.object(oms, "_insert_order", return_value=4244) as mock_insert:
            result = await oms.on_signal(d0_signal(observed_max_source=None))
        return result, mock_insert

    result, mock_insert = asyncio.run(_run())

    assert result is None
    inserted = mock_insert.call_args.args[0]
    assert inserted["status"] == OrderState.REJECTED.value
    assert inserted["reject_reason"] == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON
    assert inserted["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert inserted["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"
    assert inserted["d0_xgb_size_multiplier"] == pytest.approx(
        v2cfg.V2_D0_XGB_SHORT_PEAK_MULTIPLIER
    )


def test_build_d0_xgb_replacement_signal_preserves_side_and_attempt():
    from v2.oms import OMS

    oms = OMS(mode="live")
    order = {
        "id": 10,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "signal_id": 9002,
        "root_signal_id": 9001,
        "model_variant": "xgb_base",
        "lead_hours": 0,
        "local_hour": 12,
        "hours_to_peak": 3.0,
        "condition_id": "cond",
        "clob_token_id": "token",
        "attempt_started_at": "2026-05-13T12:00:00+00:00",
        "created_at": "2026-05-13T12:00:00+00:00",
        "repost_count": 1,
        "clob_order_id": "clob-1",
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }

    replacement = oms._build_d0_xgb_replacement_signal(
        order=order,
        current_edge=-0.10,
        model_prob=0.25,
        next_price=0.27,
        remaining_usd=25.0,
        execution_stage="improve_2",
    )

    assert replacement["side"] == "NO"
    assert replacement["price"] == 0.27
    assert replacement["size_usd"] == 25.0
    assert replacement["signal_source"] == "xgb"
    assert replacement["variant"] == "xgb_base"
    assert replacement["signal_id"] == 9002
    assert replacement["parent_order_id"] == 10
    assert replacement["root_signal_id"] == 9001
    assert replacement["model_variant"] == "xgb_base"
    assert replacement["local_hour"] == 12
    assert replacement["hours_to_peak"] == 3.0
    assert replacement["model_prob"] == 0.25
    assert replacement["_repost_count"] == 2
    assert replacement["_execution_stage"] == "improve_2"
    assert replacement["_reprice_cancel_clob_id"] == "clob-1"
    assert replacement["_reprice_cancel_db_id"] == 10


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_cancels_non_exact_d0_open_order(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 3,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    cancel = AsyncMock(return_value=True)
    get_edge = AsyncMock(return_value={"edge": -0.20, "model_prob": 0.20})
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_cancel_order", cancel)
    monkeypatch.setattr(oms, "_get_current_edge_context", get_edge)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["checked"] == 1
    assert stats["cancelled"] == 1
    assert stats["reposted"] == 0
    assert stats["crossed"] == 0
    assert cancel.await_args.args[1] == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON
    get_edge.assert_not_awaited()


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_cancels_old_sent_hash_with_terminal_proof(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            None,
            {"status": "CANCELLED", "size_matched": "0"},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    oms._hash_recovery_enabled = True
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (
        datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
        - timedelta(seconds=v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S + 5)
    ).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": None,
        "order_hash": "0xhash",
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    mark_cancelled = MagicMock(return_value="cancelled")
    monkeypatch.setattr(oms, "_mark_order_cancelled_if_no_new_fill", mark_cancelled)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert exchange.get_order.await_count == 2
    exchange.cancel_order.assert_awaited_once_with("0xhash")
    mark_cancelled.assert_called_once_with(
        1,
        "cancel_hash_cancelled",
        baseline_cumulative=0.0,
    )


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_keeps_old_sent_hash_without_terminal_proof(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    exchange = MagicMock()
    exchange.get_order = AsyncMock(side_effect=[None, None])
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    oms._hash_recovery_enabled = True
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (
        datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
        - timedelta(seconds=v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S + 5)
    ).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": None,
        "order_hash": "0xhash",
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    mark_cancelled = MagicMock(return_value="cancelled")
    monkeypatch.setattr(oms, "_mark_order_cancelled_if_no_new_fill", mark_cancelled)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 0
    assert stats["kept"] == 1
    exchange.cancel_order.assert_awaited_once_with("0xhash")
    mark_cancelled.assert_not_called()


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_keeps_hash_row_when_hash_cancel_fails(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    exchange = MagicMock()
    exchange.get_order = AsyncMock(return_value=None)
    exchange.cancel_order = AsyncMock(return_value=False)
    oms = OMS(exchange=exchange, mode="live")
    oms._hash_recovery_enabled = True
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (
        datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
        - timedelta(seconds=v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S + 5)
    ).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": None,
        "order_hash": "0xhash",
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    mark_cancelled = MagicMock(return_value=True)
    monkeypatch.setattr(oms, "_mark_order_cancelled", mark_cancelled)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    assert stats["kept"] == 1
    exchange.cancel_order.assert_awaited_once_with("0xhash")
    mark_cancelled.assert_not_called()


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_auto_terminalizes_hash_only_after_two_absence_proofs(
    tmp_path, monkeypatch
):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_auto_terminalize.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={"status": "not found"})
    exchange.cancel_order = AsyncMock(return_value=False)

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 240)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_ATTEMPT_AGE_S", 999)

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, mode="live")
        oms._hash_recovery_enabled = True
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   ghost_last_proof_at, created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 1, ?, ?, ?
               )""",
            [
                old,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                old,
                (now - timedelta(seconds=120)).isoformat(),
                old,
                old,
            ],
        )
        conn.commit()
        conn.close()

        stats = await oms.revalidate_d0_xgb_orders()
        conn = _conn()
        row = conn.execute(
            "SELECT status, terminal_reason, ghost_proof_count FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert stats["cancelled"] == 1
    assert row["status"] == "cancelled"
    assert row["terminal_reason"] == v2cfg.V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON
    assert row["ghost_proof_count"] == 2
    exchange.cancel_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_first_absence_proof_increments_and_keeps(tmp_path, monkeypatch):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_first_proof.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={"status": "not found"})

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 240)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, mode="live")
        oms._hash_recovery_enabled = True
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 0, ?, ?
               )""",
            [old, v2cfg.V2_D0_XGB_ALGO_NAME, old, old, old],
        )
        conn.commit()
        conn.close()

        stats = await oms.revalidate_d0_xgb_orders()
        conn = _conn()
        row = conn.execute(
            "SELECT status, terminal_reason, ghost_proof_count, ghost_last_proof_at "
            "FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None
    assert row["ghost_proof_count"] == 1
    assert row["ghost_last_proof_at"] is not None


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_does_not_auto_terminalize_when_hash_recovery_disabled(
    monkeypatch,
):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={"status": "not found"})
    exchange.cancel_order = AsyncMock(return_value=False)
    oms = OMS(exchange=exchange, mode="live")
    oms._hash_recovery_enabled = False
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.5,
        "edge": -0.1,
        "clob_order_id": None,
        "order_hash": "0xmissing",
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 10.0,
        "shares": 20.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token-no",
        "posted_price": 0.5,
        "posted_shares": 20.0,
        "repost_count": 0,
        "execution_stage": "passive",
    }
    record_proof = MagicMock(return_value=2)
    terminalize = MagicMock(return_value=True)
    reset_proof = MagicMock(return_value=True)
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    monkeypatch.setattr(oms, "_record_d0_xgb_ghost_proof", record_proof)
    monkeypatch.setattr(oms, "_mark_d0_xgb_ghost_auto_terminalized", terminalize)
    monkeypatch.setattr(oms, "_reset_d0_xgb_ghost_proof", reset_proof)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 0
    assert stats["kept"] == 1
    record_proof.assert_not_called()
    terminalize.assert_not_called()
    reset_proof.assert_called_once_with(1, "0xmissing")


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_truthy_not_found_enters_guarded_proof_path(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={"status": "not found"})
    exchange.cancel_order = AsyncMock(return_value=False)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 240)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)
    oms = OMS(exchange=exchange, mode="live")
    oms._hash_recovery_enabled = True
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.5,
        "edge": -0.1,
        "clob_order_id": None,
        "order_hash": "0xmissing",
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 10.0,
        "shares": 20.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token-no",
        "posted_price": 0.5,
        "posted_shares": 20.0,
        "repost_count": 0,
        "execution_stage": "passive",
    }
    record_proof = MagicMock(return_value=2)
    terminalize = MagicMock(return_value=True)
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    monkeypatch.setattr(oms, "_record_d0_xgb_ghost_proof", record_proof)
    monkeypatch.setattr(oms, "_mark_d0_xgb_ghost_auto_terminalized", terminalize)
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert stats["kept"] == 0
    exchange.cancel_order.assert_not_awaited()
    assert exchange.get_order.await_count >= 3
    record_proof.assert_called_once()
    terminalize.assert_called_once_with(
        1,
        "0xmissing",
        2,
        v2cfg.V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON,
    )


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_terminalize_guard_preserves_row_that_gained_clob_id(
    tmp_path, monkeypatch
):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_terminalize_guard.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={"status": "not found"})

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 240)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, mode="live")
        oms._hash_recovery_enabled = True
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   ghost_last_proof_at, created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 1, ?, ?, ?
               )""",
            [
                old,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                old,
                (now - timedelta(seconds=120)).isoformat(),
                old,
                old,
            ],
        )
        conn.commit()
        conn.close()

        def record_and_attach(order_id, order_hash, now_iso, min_spacing_s):
            assert order_hash == "0xmissing"
            conn = _conn()
            conn.execute(
                "UPDATE v2_orders SET clob_order_id = 'clob-raced', updated_at = ? WHERE id = ?",
                [now_iso, order_id],
            )
            conn.commit()
            conn.close()
            return v2cfg.V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS

        monkeypatch.setattr(oms, "_record_d0_xgb_ghost_proof", record_and_attach)

        stats = await oms.revalidate_d0_xgb_orders()
        conn = _conn()
        row = conn.execute(
            "SELECT status, terminal_reason, clob_order_id, ghost_proof_count "
            "FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert stats["cancelled"] == 0
    assert stats["errors"] == 1
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None
    assert row["clob_order_id"] == "clob-raced"
    assert row["ghost_proof_count"] == 1


def test_mark_d0_xgb_ghost_auto_terminalized_refuses_local_fill(tmp_path):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_terminalize_fill_guard.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(mode="live")
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 2, ?, ?
               )""",
            [old, v2cfg.V2_D0_XGB_ALGO_NAME, old, old, old],
        )
        conn.execute(
            """INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price)
               VALUES (1, ?, 5, 0.5)""",
            [now.isoformat()],
        )
        conn.commit()
        conn.close()

        result = oms._mark_d0_xgb_ghost_auto_terminalized(
            1,
            "0xmissing",
            required_proofs=2,
            reason=v2cfg.V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON,
        )
        conn = _conn()
        row = conn.execute(
            "SELECT status, terminal_reason, ghost_proof_count FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert result is False
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None
    assert row["ghost_proof_count"] == 2


def test_attach_d0_xgb_clob_id_preserves_partial_status(tmp_path):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_attach_partial.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(mode="live")
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'partial', 'cond', 'token-no',
                   0, 'live', ?, '0xpartial', 0.5,
                   20.0, ?, 1, ?, ?
               )""",
            [old, v2cfg.V2_D0_XGB_ALGO_NAME, old, old, old],
        )
        conn.commit()
        conn.close()

        result = oms._attach_d0_xgb_clob_id_if_current(1, "0xpartial", "clob-partial")
        conn = _conn()
        row = conn.execute(
            "SELECT status, clob_order_id, ghost_proof_count FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert result is True
    assert row["status"] == "partial"
    assert row["clob_order_id"] == "clob-partial"
    assert row["ghost_proof_count"] == 0


def test_record_d0_xgb_ghost_proof_spacing_does_not_double_count(tmp_path):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_proof_spacing.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(mode="live")
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 0, ?, ?
               )""",
            [old, v2cfg.V2_D0_XGB_ALGO_NAME, old, old, old],
        )
        conn.commit()
        conn.close()

        first_count = oms._record_d0_xgb_ghost_proof(
            1, "0xmissing", now.isoformat(), min_spacing_s=10
        )
        same_window_count = oms._record_d0_xgb_ghost_proof(
            1,
            "0xmissing",
            now.isoformat(),
            min_spacing_s=10,
        )
        later_count = oms._record_d0_xgb_ghost_proof(
            1,
            "0xmissing",
            (now + timedelta(seconds=11)).isoformat(),
            min_spacing_s=10,
        )
        conn = _conn()
        row = conn.execute(
            "SELECT ghost_proof_count, ghost_last_proof_at FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert first_count == 1
    assert same_window_count == 1
    assert later_count == 2
    assert row["ghost_proof_count"] == 2
    assert row["ghost_last_proof_at"] == (now + timedelta(seconds=11)).isoformat()


def test_record_d0_xgb_ghost_proof_requires_matching_order_hash(tmp_path):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_proof_hash_guard.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(mode="live")
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xcurrent', 0.5,
                   20.0, ?, 0, ?, ?
               )""",
            [old, v2cfg.V2_D0_XGB_ALGO_NAME, old, old, old],
        )
        conn.commit()
        conn.close()

        count = oms._record_d0_xgb_ghost_proof(1, "0xstale", now.isoformat(), min_spacing_s=10)
        conn = _conn()
        row = conn.execute(
            "SELECT ghost_proof_count, ghost_last_proof_at FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert count == 0
    assert row["ghost_proof_count"] == 0
    assert row["ghost_last_proof_at"] is None


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_open_order_match_keeps_without_proof(tmp_path, monkeypatch):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_open_order_match.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(
        return_value=[
            {
                "id": "0xmissing",
                "asset_id": "token-no",
                "side": "BUY",
                "price": "0.5",
                "original_size": "20.0",
            }
        ]
    )
    exchange.get_order = AsyncMock(return_value={"status": "not found"})

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 240)

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, mode="live")
        oms._hash_recovery_enabled = False
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 1, ?, ?
               )""",
            [old, v2cfg.V2_D0_XGB_ALGO_NAME, old, old, old],
        )
        conn.commit()
        conn.close()

        stats = await oms.revalidate_d0_xgb_orders()
        conn = _conn()
        row = conn.execute(
            "SELECT status, clob_order_id, terminal_reason, ghost_proof_count "
            "FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert stats["kept"] >= 0
    assert stats["cancelled"] == 0
    assert row["status"] == "acked"
    assert row["clob_order_id"] == "0xmissing"
    assert row["terminal_reason"] is None
    assert row["ghost_proof_count"] == 0


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_final_absence_proof_prevents_landed_order_cancel(
    tmp_path, monkeypatch
):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_final_proof.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(
        side_effect=[
            {"status": "not found"},
            {"status": "not found"},
            {"orderID": "0xlanded"},
        ]
    )

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 240)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, mode="live")
        oms._hash_recovery_enabled = True
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   ghost_last_proof_at, created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 1, ?, ?, ?
               )""",
            [
                old,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                old,
                (now - timedelta(seconds=120)).isoformat(),
                old,
                old,
            ],
        )
        conn.commit()
        conn.close()

        stats = await oms.revalidate_d0_xgb_orders()
        conn = _conn()
        row = conn.execute(
            "SELECT status, terminal_reason, clob_order_id, ghost_proof_count "
            "FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert stats["cancelled"] == 0
    assert row["status"] == "acked"
    assert row["terminal_reason"] is None
    assert row["clob_order_id"] == "0xlanded"
    assert row["ghost_proof_count"] == 0
    assert exchange.get_order.await_count == 3


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_hash_recovery_cancel_failure_enters_proof_path(
    tmp_path, monkeypatch
):
    import sqlite3
    from datetime import timedelta

    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_hash_recovery_proof.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=300)).isoformat()
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={"status": "not found"})
    exchange.cancel_order = AsyncMock(return_value=False)

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_ATTEMPT_AGE_S", 240)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 240)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, mode="live")
        oms._hash_recovery_enabled = True
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, condition_id, clob_token_id,
                   lead_hours, mode, execution_algo, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   ghost_last_proof_at, created_at, updated_at
               ) VALUES (
                   ?, 'NYC', '2026-05-13', '70-71', 'NO', 0.5, 10.0, 20.0,
                   -0.1, 'xgb', 'sent', 'cond', 'token-no',
                   0, 'live', ?, '0xmissing', 0.5,
                   20.0, ?, 1, ?, ?, ?
               )""",
            [
                old,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                old,
                (now - timedelta(seconds=120)).isoformat(),
                old,
                old,
            ],
        )
        conn.commit()
        conn.close()

        stats = await oms.revalidate_d0_xgb_orders()
        conn = _conn()
        row = conn.execute(
            "SELECT status, terminal_reason, ghost_proof_count FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

    assert stats["cancelled"] == 1
    assert stats["errors"] == 0
    assert row["status"] == "cancelled"
    assert row["terminal_reason"] == v2cfg.V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON
    assert row["ghost_proof_count"] == 2
    exchange.cancel_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_cancels_when_market_date_is_not_local_today(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-12",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    cancel = AsyncMock(return_value=True)
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: False)
    monkeypatch.setattr(oms, "_cancel_order", cancel)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert cancel.await_args.args[1] == "cancel_local_date_mismatch"


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_recovers_hash_before_local_date_cancel(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        return_value={"orderID": "clob-real", "status": "LIVE", "size_matched": "0"}
    )
    oms = OMS(exchange=exchange, mode="live")
    oms._hash_recovery_enabled = True
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-12",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": None,
        "order_hash": "0xhash",
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    cancel = AsyncMock(return_value=True)
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: False)
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    monkeypatch.setattr(oms, "_attach_d0_xgb_clob_id_if_current", MagicMock(return_value=True))
    monkeypatch.setattr(oms, "_cancel_order", cancel)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert order["clob_order_id"] == "clob-real"
    oms._attach_d0_xgb_clob_id_if_current.assert_called_once_with(1, "0xhash", "clob-real")
    cancel.assert_awaited_once()
    assert cancel.await_args.args[0]["clob_order_id"] == "clob-real"
    assert cancel.await_args.args[1] == "cancel_local_date_mismatch"


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_attach_clob_id_falls_through_to_local_date_cancel(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from v2.oms import OMS

    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={"status": "not found"})
    oms = OMS(exchange=exchange, mode="live")
    oms._hash_recovery_enabled = False
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-12",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": None,
        "order_hash": "0xhash",
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    cancel = AsyncMock(return_value=True)
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: False)
    monkeypatch.setattr(oms, "_attach_d0_xgb_clob_id_if_current", MagicMock(return_value=True))
    monkeypatch.setattr(oms, "_cancel_order", cancel)

    monkeypatch.setattr(
        "v2.d0_xgb_ghosts.prove_hash_only_order_absence",
        lambda *args, **kwargs: SimpleNamespace(
            outcome="attach_clob_id",
            clob_order_id="clob-attached",
        ),
    )

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert order["clob_order_id"] == "clob-attached"
    cancel.assert_awaited_once()
    assert cancel.await_args.args[0]["clob_order_id"] == "clob-attached"
    assert cancel.await_args.args[1] == "cancel_local_date_mismatch"


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_reposts_no_before_final_cross(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
        "model_prob": 0.40,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.20, "model_prob": 0.40, "market_price": 0.60}

    async def depth(token_id):
        return {"bid": 0.26, "ask": 0.30, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(
        oms,
        "_d0_xgb_current_source_metadata",
        AsyncMock(return_value={"observed_max_source": "metar", "observed_max_age_min": 5.0}),
    )
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["reposted"] == 1
    assert posted[0]["side"] == "NO"
    assert posted[0]["price"] == 0.27
    assert posted[0]["edge"] == pytest.approx(-0.20)
    assert posted[0]["_execution_stage"] == "improve_1"
    assert posted[0]["observed_max_source"] == "metar"
    assert posted[0]["observed_max_age_min"] == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_keeps_when_clob_status_unavailable(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    exchange = MagicMock()
    exchange.get_order = AsyncMock(return_value=None)
    oms = OMS(exchange=exchange, mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    cancel = AsyncMock(return_value=True)
    get_edge = AsyncMock(return_value={"edge": 0.20, "model_prob": 0.40})
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    monkeypatch.setattr(oms, "_cancel_order", cancel)
    monkeypatch.setattr(oms, "_get_current_edge_context", get_edge)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["reposted"] == 0
    cancel.assert_not_awaited()
    get_edge.assert_not_awaited()


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_crosses_after_attempt_age(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (
        datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
        - timedelta(seconds=v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S + 5)
    ).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 4,
        "execution_stage": "improve_4",
        "model_prob": 0.40,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.20, "model_prob": 0.40, "market_price": 0.60}

    async def depth(token_id):
        return {"bid": 0.27, "ask": 0.28, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(
        oms,
        "_d0_xgb_current_source_metadata",
        AsyncMock(return_value={"observed_max_source": "metar", "observed_max_age_min": 5.0}),
    )
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["crossed"] == 1
    assert posted[0]["price"] == 0.28
    assert posted[0]["edge"] == pytest.approx(-0.20)
    assert posted[0]["_execution_stage"] == v2cfg.V2_D0_XGB_STAGE_CROSS


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_fails_closed_without_current_edge_context(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
        "model_prob": 0.40,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    cancelled = []
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    monkeypatch.setattr(oms, "_get_current_edge_context", AsyncMock(return_value=None))
    monkeypatch.setattr(
        oms,
        "_cancel_order",
        AsyncMock(side_effect=lambda order, reason: cancelled.append(reason) or True),
    )

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert cancelled == ["cancel_edge_gone"]


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_fails_closed_without_running_max_source(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
        "model_prob": 0.40,
    }
    cancelled = []
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    monkeypatch.setattr(
        oms,
        "_get_current_edge_context",
        AsyncMock(return_value={"edge": 0.20, "model_prob": 0.40, "market_price": 0.60}),
    )
    monkeypatch.setattr(
        oms,
        "_cancel_order",
        AsyncMock(side_effect=lambda order, reason: cancelled.append(reason) or True),
    )

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert cancelled == [v2cfg.V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON]


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_cancels_old_order_when_replacement_rejected(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    old = (datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.10,
        "clob_order_id": "clob-1",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 0,
        "size_usd": 75.0,
        "shares": 300.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": None,
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
        "model_prob": 0.40,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    cancelled = []
    edge_kwargs = []
    monkeypatch.setattr(oms, "_get_open_d0_xgb_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        edge_kwargs.append(kwargs)
        return {"edge": 0.20, "model_prob": 0.40, "market_price": 0.60}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(
        oms,
        "_d0_xgb_current_source_metadata",
        AsyncMock(return_value={"observed_max_source": "metar", "observed_max_age_min": 5.0}),
    )
    monkeypatch.setattr(
        oms,
        "_read_book_depth",
        AsyncMock(return_value={"bid": 0.26, "ask": 0.30, "ask_depth": 100, "bid_depth": 100}),
    )
    monkeypatch.setattr(oms, "on_signal", AsyncMock(return_value=None))
    monkeypatch.setattr(
        oms,
        "_cancel_order",
        AsyncMock(side_effect=lambda order, reason: cancelled.append(reason) or True),
    )

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    assert cancelled == ["cancel_reprice_rejected"]
    assert edge_kwargs[0]["signal_source"] == "xgb"
    assert edge_kwargs[0]["variant"] == "xgb_base"


@pytest.mark.asyncio
async def test_d0_xgb_live_signal_then_revalidation_reposts_replacement(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value=True)
    exchange.get_order = AsyncMock(return_value={"size_matched": 0.0, "status": "CANCELLED"})
    oms = OMS(exchange=exchange, mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_order_matches_current_local_date", lambda order: True)
    inserted = []

    def insert_order(order):
        saved = dict(order)
        saved["id"] = len(inserted) + 1
        inserted.append(saved)
        return saved["id"]

    async def depth(token_id):
        return {"bid": 0.26, "ask": 0.30, "ask_depth": 100, "bid_depth": 100}

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_insert_order", side_effect=insert_order),
        patch.object(oms, "_read_book_depth", side_effect=depth),
        patch.object(oms, "_place_live_order", new_callable=AsyncMock),
    ):
        initial = await oms.on_signal(d0_signal(side="NO", edge=-0.10, size_usd=500.0))

    assert initial is not None
    assert inserted[0]["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert inserted[0]["execution_stage"] == v2cfg.V2_D0_XGB_STAGE_PASSIVE

    open_order = dict(inserted[0])
    open_order.update(
        {
            "clob_order_id": "clob-1",
            "status": "acked",
            "posted_price": inserted[0]["price"],
            "posted_shares": inserted[0]["shares"],
        }
    )

    async def edge_context(*args, **kwargs):
        return {"edge": 0.20, "model_prob": 0.40, "market_price": 0.60}

    with (
        patch.object(oms, "_get_open_d0_xgb_orders", return_value=[open_order]),
        patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
        patch.object(oms, "_get_current_edge_context", side_effect=edge_context),
        patch.object(
            oms,
            "_d0_xgb_current_source_metadata",
            new_callable=AsyncMock,
            return_value={"observed_max_source": "metar", "observed_max_age_min": 5.0},
        ),
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_insert_order", side_effect=insert_order),
        patch.object(oms, "_read_book_depth", side_effect=depth),
        patch.object(
            oms,
            "_cancel_live_clob_order_verified",
            new_callable=AsyncMock,
            return_value="cancelled",
        ) as cancel_verified,
        patch.object(oms, "_place_live_order", new_callable=AsyncMock),
    ):
        stats = await oms.revalidate_d0_xgb_orders()

    assert stats["reposted"] == 1
    cancel_verified.assert_awaited_once_with(order_id=1, clob_oid="clob-1", reason="reprice")
    assert inserted[1]["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert inserted[1]["execution_stage"].startswith("improve_")
    assert inserted[1]["price"] > inserted[0]["price"]
