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


def test_d0_xgb_budget_rejects_when_total_cap_used(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_load_d0_xgb_deployed", lambda **kwargs: (2500.0, 0.0, 0.0))

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
    )


def test_d0_xgb_budget_rejects_when_city_cap_used(monkeypatch):
    from v2.oms import OMS

    oms = OMS(mode="live")
    monkeypatch.setattr(oms, "_load_d0_xgb_deployed", lambda **kwargs: (100.0, 200.0, 0.0))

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
        lambda **kwargs: (100.0, 0.0, v2cfg.V2_D0_XGB_NO_BUDGET_USD),
    )

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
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
        total, city_total, side_total = oms._load_d0_xgb_deployed(
            city="NYC",
            market_date="2026-05-13",
            side="NO",
        )

    assert total == pytest.approx(150.0)
    assert city_total == pytest.approx(60.0)
    assert side_total == pytest.approx(120.0)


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
        "edge": -0.08,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 3,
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
        current_edge=-0.08,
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
    assert replacement["model_prob"] == 0.25
    assert replacement["_repost_count"] == 2
    assert replacement["_execution_stage"] == "improve_2"
    assert replacement["_reprice_cancel_clob_id"] == "clob-1"
    assert replacement["_reprice_cancel_db_id"] == 10


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_reposts_no_before_final_cross(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.08,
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
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d0_xgb_orders()

    assert stats["reposted"] == 1
    assert posted[0]["side"] == "NO"
    assert posted[0]["price"] == 0.27
    assert posted[0]["edge"] == pytest.approx(-0.20)
    assert posted[0]["_execution_stage"] == "improve_1"


@pytest.mark.asyncio
async def test_d0_xgb_revalidation_crosses_after_attempt_age(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    oms = OMS(mode="live")
    old = (
        datetime.now(timezone.utc) - timedelta(seconds=v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S + 5)
    ).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.08,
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
    old = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.08,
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
    old = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    order = {
        "id": 1,
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.08,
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
    assert cancelled == [v2cfg.V2_D0_XGB_SOURCE_STALE_REJECT_REASON]


@pytest.mark.asyncio
async def test_d0_xgb_live_signal_then_revalidation_reposts_replacement(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value=True)
    exchange.get_order = AsyncMock(return_value={"size_matched": 0.0})
    oms = OMS(exchange=exchange, mode="live")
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
        initial = await oms.on_signal(d0_signal(side="NO", edge=-0.08, size_usd=500.0))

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
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_insert_order", side_effect=insert_order),
        patch.object(oms, "_read_book_depth", side_effect=depth),
        patch.object(oms, "_place_live_order", new_callable=AsyncMock),
    ):
        stats = await oms.revalidate_d0_xgb_orders()

    assert stats["reposted"] == 1
    exchange.cancel_order.assert_awaited_once_with("clob-1")
    assert inserted[1]["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert inserted[1]["execution_stage"].startswith("improve_")
    assert inserted[1]["price"] > inserted[0]["price"]
