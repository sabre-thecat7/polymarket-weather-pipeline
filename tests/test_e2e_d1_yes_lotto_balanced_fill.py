from datetime import datetime, timedelta, timezone

import pytest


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
