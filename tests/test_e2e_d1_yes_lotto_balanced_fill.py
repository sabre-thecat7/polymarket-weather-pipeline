import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest


@pytest.fixture(autouse=True)
def _enable_d1_yes_lotto_live_order_route_for_balanced_fill_tests(monkeypatch):
    from v2 import config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", True)


@pytest.mark.asyncio
async def test_d1_yes_lotto_passive_reprice_cross_fill_flow(monkeypatch):
    from v2.oms import OMS

    class Redis:
        async def hgetall(self, key):
            return {}

    class Exchange:
        def __init__(self):
            self.cancelled = []

        async def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            return True

        async def get_order(self, order_id):
            return {"size_matched": "0", "price": "0.08", "status": "LIVE"}

    oms = OMS(redis=Redis(), mode="live")
    oms.exchange = Exchange()

    attempt_start = (datetime.now(timezone.utc) - timedelta(seconds=330)).isoformat()
    order = {
        "id": 101,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.08,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": attempt_start,
        "attempt_started_at": attempt_start,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 125.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 4,
        "execution_stage": "improve_4",
    }

    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.08}

    async def depth(token_id):
        return {"bid": 0.08, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    created = []

    async def on_signal(signal):
        created.append(signal)
        return {"id": 202, "status": "new"}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "_d1_yes_lotto_replacement_reject_reason", lambda *args: None)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["crossed"] == 1
    assert created == [
        {
            "city": "Toronto",
            "market_date": "2026-05-13",
            "bucket": "18°C",
            "side": "YES",
            "price": 0.09,
            "size_usd": 10.0,
            "edge": 0.08,
            "model_prob": 0.13,
            "signal_source": "ols",
            "lead_hours": 18,
            "order_action": "BUY",
            "condition_id": "cond",
            "clob_token_id": "token",
            "_execution_algo_hint": "d1_yes_lotto_limit_escalation",
            "_reprice_cancel_clob_id": "0xold",
            "_reprice_cancel_db_id": 101,
            "_attempt_started_at": attempt_start,
            "_repost_count": 5,
            "_execution_stage": "cross",
        }
    ]


@pytest.mark.asyncio
async def test_d1_yes_lotto_reprice_flow_cancels_old_row_and_inserts_replacement(
    monkeypatch,
):
    from v2 import config as v2cfg
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def rollback(self):
            return raw.rollback()

        def close(self):
            pass

    class Redis:
        async def hgetall(self, key):
            return {}

    class Exchange:
        def __init__(self):
            self.cancelled = []

        async def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            return True

        async def get_order(self, order_id):
            return {"size_matched": "0", "price": "0.08", "status": "CANCELLED"}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": ConnProxy())
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    oms = OMS(redis=Redis(), exchange=Exchange(), mode="live")
    monkeypatch.setattr(oms, "_place_live_order", AsyncMock())

    attempt_start = (datetime.now(timezone.utc) - timedelta(seconds=330)).isoformat()
    raw.execute(
        """INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares, edge,
            clob_order_id, status, mode, execution_algo, signal_source,
            condition_id, clob_token_id, lead_hours, created_at, updated_at,
            attempt_started_at, repost_count, execution_stage
        ) VALUES (
            101, ?, 'Toronto', '2099-05-13', '18°C', 'YES', 0.08, 10.0, 125.0, 0.08,
            '0xold', 'acked', 'live', 'd1_yes_lotto_limit_escalation', 'ols',
            'cond', 'token', 18, ?, ?, ?, 4, 'improve_4'
        )""",
        (attempt_start, attempt_start, attempt_start, attempt_start),
    )
    raw.commit()

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.08}

    async def depth(token_id):
        return {"bid": 0.08, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "_is_trade_enabled", lambda city: (True, None))

    stats = await oms.revalidate_d1_yes_lotto_orders()

    rows = raw.execute(
        "SELECT id, status, price, size_usd, execution_stage, terminal_reason "
        "FROM v2_orders ORDER BY id"
    ).fetchall()
    raw.close()

    assert stats["crossed"] == 1
    assert oms.exchange.cancelled == ["0xold"]
    assert rows[0] == (101, "cancelled", 0.08, 10.0, "improve_4", "reprice")
    assert rows[1][1:] == ("new", 0.09, 10.0, "cross", None)
