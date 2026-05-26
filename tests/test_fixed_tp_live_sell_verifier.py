import pytest

from scripts import verify_fixed_tp_live_sell as verifier


class FakeOMS:
    def __init__(self, quote=None, order=None, **kwargs):
        self.quote = quote or {"price": 0.42, "source": "test_book", "reason": None}
        self.order = order or {
            "id": 9001,
            "status": "acked",
            "shares": 5.0,
            "order_action": "SELL",
            "mode": "live",
            "order_hash": "0xhash",
            "clob_order_id": "0xorder",
        }
        self.kwargs = kwargs
        self.submitted = []

    async def get_executable_exit_price(self, position):
        assert position["id"] == 101
        return self.quote

    async def submit_position_exit(
        self,
        position,
        *,
        exit_price,
        take_pct,
        exit_reason,
        wait_for_post=False,
    ):
        self.submitted.append(
            {
                "position_id": position["id"],
                "exit_price": exit_price,
                "take_pct": take_pct,
                "exit_reason": exit_reason,
                "wait_for_post": wait_for_post,
            }
        )
        return dict(self.order)


def _position(shares=12.0):
    return {
        "id": 101,
        "order_id": 55,
        "city": "Toronto",
        "market_date": "2026-05-24",
        "bucket": "15°C",
        "side": "YES",
        "entry_price": 0.08,
        "shares": shares,
        "cost_basis": 0.96,
        "exit_strategy": "d0_xgb_yes_lotto_fixed_tp",
        "status": "open",
        "mode": "live",
        "clob_token_id": "token-101",
    }


@pytest.mark.asyncio
async def test_execute_requires_exact_confirmation():
    with pytest.raises(ValueError, match="LIVE_FIXED_TP_SELL"):
        await verifier.verify_fixed_tp_live_sell(execute=True, confirm="wrong")


@pytest.mark.asyncio
async def test_dry_run_quotes_without_submit(monkeypatch):
    selected = []

    def fake_load_position(position_id=None):
        selected.append(position_id)
        return _position(shares=12.0)

    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        fake_load_position,
    )
    oms = FakeOMS()

    result = await verifier.verify_fixed_tp_live_sell(position_id=101, max_shares=3.0, oms=oms)

    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["execute"] is False
    assert result["sell_shares"] == 3.0
    assert result["take_pct"] == pytest.approx(3.0 / 12.0)
    assert result["reason"] == "dry_run_no_order_submitted"
    assert selected == [101]
    assert oms.submitted == []


@pytest.mark.asyncio
async def test_execute_caps_live_sell_to_max_five_shares(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS()

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is True
    assert result["dry_run"] is False
    assert result["sell_shares"] == 5.0
    assert result["take_pct"] == pytest.approx(5.0 / 12.0)
    assert oms.submitted == [
        {
            "position_id": 101,
            "exit_price": 0.42,
            "take_pct": pytest.approx(5.0 / 12.0),
            "exit_reason": "tp_live_verification",
            "wait_for_post": True,
        }
    ]
    assert result["status"] == "sell_posted"
    assert result["reason"] == "sell_posted"


@pytest.mark.asyncio
async def test_execute_requires_clob_identity_after_submit(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(order={"id": 9001, "status": "new", "shares": 5.0})

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is False
    assert result["status"] == "sell_not_proven"
    assert result["reason"] == "sell_not_proven"
    assert result["order"]["id"] == 9001


@pytest.mark.asyncio
async def test_execute_requires_live_sell_fields_after_submit(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(
        order={
            "id": 9001,
            "status": "acked",
            "shares": 5.0,
            "order_action": "BUY",
            "mode": "live",
            "order_hash": "0xhash",
        }
    )

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is False
    assert result["status"] == "sell_not_proven"
    assert result["reason"] == "sell_not_proven"
    assert result["order"]["order_action"] == "BUY"


@pytest.mark.asyncio
async def test_execute_rejects_hash_only_rejected_order(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(
        order={
            "id": 9001,
            "status": "rejected",
            "shares": 5.0,
            "order_action": "SELL",
            "mode": "live",
            "order_hash": "0xhash",
        }
    )

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is False
    assert result["status"] == "sell_not_proven"
    assert result["reason"] == "sell_not_proven"
    assert result["order"]["status"] == "rejected"
    assert result["order"]["order_hash"] == "0xhash"


@pytest.mark.asyncio
async def test_execute_rejects_hash_only_sent_order(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(
        order={
            "id": 9001,
            "status": "sent",
            "shares": 5.0,
            "order_action": "SELL",
            "mode": "live",
            "order_hash": "0xhash",
        }
    )

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is False
    assert result["status"] == "sell_not_proven"
    assert result["reason"] == "sell_not_proven"
    assert result["order"]["status"] == "sent"
    assert result["order"]["order_hash"] == "0xhash"


@pytest.mark.asyncio
async def test_execute_rejects_cancelled_order_with_clob_id(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(
        order={
            "id": 9001,
            "status": "cancelled",
            "shares": 5.0,
            "order_action": "SELL",
            "mode": "live",
            "clob_order_id": "0xorder",
        }
    )

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is False
    assert result["status"] == "sell_not_proven"
    assert result["reason"] == "sell_not_proven"
    assert result["order"]["status"] == "cancelled"
    assert result["order"]["clob_order_id"] == "0xorder"


@pytest.mark.asyncio
async def test_execute_accepts_acked_live_clob_sell(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(
        order={
            "id": 9001,
            "status": "acked",
            "shares": 5.0,
            "order_action": "SELL",
            "mode": "live",
            "order_hash": "0xhash",
            "clob_order_id": "0xorder",
        }
    )

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is True
    assert result["status"] == "sell_posted"
    assert result["reason"] == "sell_posted"
    assert result["order"]["order_action"] == "SELL"
    assert result["order"]["mode"] == "live"
    assert result["order"]["clob_order_id"] == "0xorder"


@pytest.mark.asyncio
async def test_verifier_requires_live_tp_sell_proof_for_success(monkeypatch):
    position = _position()
    oms = FakeOMS(
        order={
            "id": 999,
            "status": "acked",
            "order_action": "SELL",
            "mode": "live",
            "order_hash": "0xhash",
            "clob_order_id": "0xorder",
        }
    )
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: position,
    )

    result = await verifier.verify_fixed_tp_live_sell(
        position_id=101,
        max_shares=5.0,
        execute=True,
        confirm="LIVE_FIXED_TP_SELL",
        oms=oms,
    )

    assert result["status"] == "sell_posted"
    assert result["order"]["order_action"] == "SELL"
    assert result["order"]["mode"] == "live"
    assert result["order"]["clob_order_id"] == "0xorder"


@pytest.mark.asyncio
async def test_execute_rejects_oversized_verification_sell():
    with pytest.raises(ValueError, match="--max-shares"):
        await verifier.verify_fixed_tp_live_sell(
            execute=True,
            confirm=verifier.CONFIRM_TOKEN,
            max_shares=6.0,
        )


@pytest.mark.asyncio
async def test_standalone_verifier_wires_redis_into_oms(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.closed = False

        async def aclose(self):
            self.closed = True

    fake_redis = FakeRedis()
    created = []

    class RecordingOMS(FakeOMS):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            created.append(self)

    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    monkeypatch.setattr(verifier, "get_async_redis", lambda: fake_redis)
    monkeypatch.setattr(verifier, "Exchange", lambda: "fake-exchange")
    monkeypatch.setattr(verifier, "OMS", RecordingOMS)

    result = await verifier.verify_fixed_tp_live_sell(position_id=101)

    assert result["ok"] is True
    assert result["dry_run"] is True
    assert created[0].kwargs["mode"] == "live"
    assert created[0].kwargs["redis"] is fake_redis
    assert created[0].kwargs["exchange"] == "fake-exchange"
    assert fake_redis.closed is True
