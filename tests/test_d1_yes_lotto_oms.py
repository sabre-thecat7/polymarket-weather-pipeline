import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _enable_live_order_placement(monkeypatch):
    from v2 import config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)


def test_live_buy_allows_d1_yes_lotto_policy(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", True)
    oms = OMS(exchange=None, mode="live")
    signal = {
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "edge": 0.10,
        "lead_hours": 24,
        "signal_source": "ols",
    }

    assert oms._live_buy_policy_reject_reason(signal) is None
    assert (
        oms._live_buy_policy_reject_reason({**signal, "edge": 0.0})
        == v2cfg.V2_D1_YES_LOTTO_EDGE_REJECT_REASON
    )
    assert (
        oms._live_buy_policy_reject_reason({**signal, "price": 0.10})
        == v2cfg.V2_D1_YES_LOTTO_PRICE_REJECT_REASON
    )
    assert (
        oms._live_buy_policy_reject_reason({**signal, "city": "NYC"})
        == v2cfg.V2_D1_YES_LOTTO_CITY_REJECT_REASON
    )


def test_live_buy_rejects_d1_yes_lotto_when_shadow_only_by_default(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    oms = OMS(exchange=None, mode="live")
    signal = {
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "edge": 0.10,
        "lead_hours": 24,
        "signal_source": "ols",
    }

    assert (
        oms._live_buy_policy_reject_reason(signal)
        == v2cfg.V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON
    )


def test_d1_yes_lotto_live_sizing_uses_aggressive_cap(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_SIZE_USD", 100.0)
    oms = OMS(exchange=MagicMock(), mode="live")
    signal = {
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "edge": 0.10,
        "lead_hours": 24,
        "signal_source": "xgb",
    }

    assert oms._apply_xgb_live_sizing_controls(signal, 250.0) == pytest.approx(250.0)
    assert oms._apply_d1_yes_lotto_live_sizing_controls(signal, 250.0) == pytest.approx(100.0)


def test_d1_yes_lotto_edge_aware_price_helpers(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_ENTRY_PRICE", 0.10)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE", 0.00)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_TICK_STEP", 0.01)
    oms = OMS(exchange=MagicMock(), mode="live")

    assert oms._d1_yes_lotto_all_in_edge({"price": 0.08, "edge": 0.03}, 0.09) == pytest.approx(
        0.015905
    )
    assert oms._d1_yes_lotto_max_executable_price({"price": 0.07, "edge": 0.05}) == pytest.approx(
        0.09
    )
    assert oms._d1_yes_lotto_next_limit_price(
        signal={"price": 0.07, "edge": 0.05},
        current_price=0.07,
        bid=0.07,
        ask=0.09,
    ) == pytest.approx(0.08)
    assert (
        oms._d1_yes_lotto_next_limit_price(
            signal={"price": 0.09, "edge": 0.001},
            current_price=0.09,
            bid=0.09,
            ask=0.10,
        )
        is None
    )


def test_d1_yes_lotto_revalidation_ttl_uses_sleeve_ttl(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_PASSIVE_TTL_S", 120)
    oms = OMS(exchange=MagicMock(), mode="live")
    order = {
        "side": "YES",
        "price": 0.09,
        "lead_hours": 24,
        "execution_algo": "d1_yes_lotto_limit_escalation",
    }

    assert oms._revalidation_ttl_for_order(order, 21600) == 120


def test_d1_yes_lotto_revalidation_cancels_when_shadow_only(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "0", "status": "LIVE"},
            {"size_matched": "0", "status": "CANCELLED"},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9906,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-only",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(
                oms,
                "_mark_order_cancelled_if_no_new_fill",
                return_value="cancelled",
            ) as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["cancelled"] == 1
    assert stats["reposted"] == 0
    assert stats["crossed"] == 0
    assert stats["kept"] == 0
    assert stats["errors"] == 0
    assert exchange.get_order.await_count == 2
    exchange.cancel_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-only")
    mock_mark_cancelled.assert_called_once_with(
        9906,
        v2cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY,
        baseline_cumulative=0.0,
    )


def test_d1_yes_lotto_shadow_only_cancel_runs_when_escalation_disabled(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", False)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "0", "status": "LIVE"},
            {"size_matched": "0", "status": "CANCELLED"},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9914,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-escalation-disabled",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "passive_limit_yes_lotto",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(
                oms,
                "_mark_order_cancelled_if_no_new_fill",
                return_value="cancelled",
            ) as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["cancelled"] == 1
    assert stats["errors"] == 0
    exchange.cancel_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-escalation-disabled")
    mock_mark_cancelled.assert_called_once_with(
        9914,
        v2cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY,
        baseline_cumulative=0.0,
    )


def test_d1_yes_lotto_shadow_only_keeps_sent_order_without_clob_id(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    oms = OMS(exchange=MagicMock(), mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9907,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": None,
        "status": "sent",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_mark_order_cancelled_if_no_new_fill") as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    mock_mark_cancelled.assert_not_called()


def test_d1_yes_lotto_shadow_only_keeps_unrecorded_clob_match(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(return_value={"size_matched": "2.0"})
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9908,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-partial",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(oms, "_mark_order_cancelled_if_no_new_fill") as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    exchange.get_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-partial")
    exchange.cancel_order.assert_not_called()
    mock_mark_cancelled.assert_not_called()


def test_d1_yes_lotto_shadow_only_cancels_after_pre_cancel_status_unavailable(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            None,
            {"size_matched": "0", "status": "CANCELLED"},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9909,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-unavailable",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(
                oms,
                "_mark_order_cancelled_if_no_new_fill",
                return_value="cancelled",
            ) as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 0
    assert stats["cancelled"] == 1
    assert stats["errors"] == 0
    assert exchange.get_order.await_count == 2
    exchange.cancel_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-unavailable")
    mock_mark_cancelled.assert_called_once_with(
        9909,
        v2cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY,
        baseline_cumulative=0.0,
    )


def test_d1_yes_lotto_shadow_only_keeps_when_post_cancel_status_unavailable(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "0", "status": "LIVE"},
            {},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9911,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-post-unavailable",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(oms, "_mark_order_cancelled_if_no_new_fill") as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    assert exchange.get_order.await_count == 2
    exchange.cancel_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-post-unavailable")
    mock_mark_cancelled.assert_not_called()


def test_d1_yes_lotto_shadow_only_keeps_when_post_cancel_size_missing(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "0", "status": "LIVE"},
            {"status": "CANCELLED"},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9915,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-size-missing",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(oms, "_mark_order_cancelled_if_no_new_fill") as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    assert exchange.get_order.await_count == 2
    exchange.cancel_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-size-missing")
    mock_mark_cancelled.assert_not_called()


def test_d1_yes_lotto_shadow_only_keeps_fill_race_after_clob_cancel(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "0", "status": "LIVE"},
            {"size_matched": "2.0", "status": "CANCELLED"},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9910,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-race",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(oms, "_mark_order_cancelled_if_no_new_fill") as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    assert exchange.get_order.await_count == 2
    exchange.cancel_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-race")
    mock_mark_cancelled.assert_not_called()


def test_d1_yes_lotto_shadow_only_keeps_when_post_cancel_status_still_live(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "0", "status": "LIVE"},
            {"size_matched": "0", "status": "LIVE"},
        ]
    )
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9912,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-still-live",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(oms, "_mark_order_cancelled_if_no_new_fill") as mock_mark_cancelled,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_mark_cancelled

    stats, mock_mark_cancelled = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    assert exchange.get_order.await_count == 2
    exchange.cancel_order.assert_awaited_once_with("clob-d1-yes-lotto-shadow-still-live")
    mock_mark_cancelled.assert_not_called()


def test_d1_yes_lotto_generic_revalidation_skips_stale_positive_edge_residual(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_PASSIVE_TTL_S", 120)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    oms = OMS(exchange=MagicMock(), mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9902,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-stale-positive",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond-1",
        "clob_token_id": "token-1",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=0.05),
            patch.object(
                oms,
                "_read_book_depth",
                new_callable=AsyncMock,
                return_value={"bid": 0.07, "ask": 0.09, "bid_depth": 20, "ask_depth": 20},
            ),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(
                oms,
                "on_signal",
                new_callable=AsyncMock,
                return_value={"id": 9903},
            ) as mock_on_signal,
        ):
            stats = await oms.revalidate_open_orders()
        return stats, mock_on_signal

    stats, mock_on_signal = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["reposted"] == 0
    mock_on_signal.assert_not_awaited()


def test_d1_yes_lotto_generic_revalidation_skips_market_price_all_in_edge(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_PASSIVE_TTL_S", 120)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    oms = OMS(exchange=MagicMock(), mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9904,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.02,
        "clob_order_id": "clob-d1-yes-lotto-stale-negative",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond-1",
        "clob_token_id": "token-1",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=0.01),
            patch.object(
                oms,
                "_get_current_edge_context",
                new_callable=AsyncMock,
                create=True,
                return_value={"edge": 0.01, "market_price": 0.07, "model_prob": 0.08},
            ) as mock_context,
            patch.object(
                oms,
                "_read_book_depth",
                new_callable=AsyncMock,
                return_value={"bid": 0.07, "ask": 0.09, "bid_depth": 20, "ask_depth": 20},
            ),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(
                oms, "_cancel_order", new_callable=AsyncMock, return_value=True
            ) as mock_cancel,
            patch.object(oms, "on_signal", new_callable=AsyncMock) as mock_on_signal,
        ):
            stats = await oms.revalidate_open_orders()
        return stats, mock_context, mock_cancel, mock_on_signal

    stats, mock_context, mock_cancel, mock_on_signal = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["reposted"] == 0
    assert stats["cancelled"] == 0
    mock_context.assert_not_awaited()
    mock_cancel.assert_not_awaited()
    mock_on_signal.assert_not_awaited()


def test_d1_yes_lotto_generic_revalidation_skips_replacement_policy(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_PASSIVE_TTL_S", 120)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_ABS_EDGE", 0.15)
    oms = OMS(exchange=MagicMock(), mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9905,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.04,
        "clob_order_id": "clob-d1-yes-lotto-stale-policy-reject",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond-1",
        "clob_token_id": "token-1",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(
                oms,
                "_get_current_edge_context",
                new_callable=AsyncMock,
                return_value={"edge": 0.16, "market_price": 0.07, "model_prob": 0.23},
            ),
            patch.object(
                oms,
                "_read_book_depth",
                new_callable=AsyncMock,
                return_value={"bid": 0.07, "ask": 0.09, "bid_depth": 20, "ask_depth": 20},
            ),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(
                oms, "_cancel_order", new_callable=AsyncMock, return_value=True
            ) as mock_cancel,
            patch.object(oms, "on_signal", new_callable=AsyncMock) as mock_on_signal,
        ):
            stats = await oms.revalidate_open_orders()
        return stats, mock_cancel, mock_on_signal

    stats, mock_cancel, mock_on_signal = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["kept"] == 1
    assert stats["reposted"] == 0
    assert stats["cancelled"] == 0
    mock_cancel.assert_not_awaited()
    mock_on_signal.assert_not_awaited()
