"""End-to-end YES lotto passive limit flow.

Verifies: signal → select_algo → PassiveLimit.execute → exchange call.
Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md
"""

import os
import sqlite3
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _TradingDB:
    """Minimal proxy mirroring the fixture from test_execution_yes_lotto.py.

    .close() is intentionally a no-op — fixture owns the underlying connection
    lifecycle. The helpers under test call .close() per invocation, but the
    same in-memory DB must survive across multiple calls in one test.
    """

    def __init__(self, conn):
        self._conn = conn

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def close(self):
        pass


@pytest.fixture
def trading_db():
    """In-memory sqlite with v2_orders table, returned via _TradingDB wrapper."""
    raw = sqlite3.connect(":memory:")
    raw.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, market_date TEXT, bucket TEXT, side TEXT,
            price REAL, size_usd REAL, status TEXT, mode TEXT,
            created_at TEXT, reject_reason TEXT
        )
        """
    )
    raw.commit()
    yield _TradingDB(raw)
    raw.close()


def _seed_open_lotto(raw_conn, city: str, count: int, mode: str = "live"):
    """Insert `count` open YES lotto rows in the given city/mode."""
    for _ in range(count):
        raw_conn.execute(
            "INSERT INTO v2_orders (city, market_date, bucket, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, '2026-04-28', 'X', 'YES', 0.04, 10, 'acked', ?, '2026-04-27T12:00:00')",
            (city, mode),
        )
    raw_conn.commit()


@pytest.mark.asyncio
async def test_yes_lotto_signal_to_order_dry(trading_db):
    """Dry-mode YES lotto signal: select_algo returns YES lotto override, execute computes target price.

    Empty book (bid=ask=0) → target_price falls back to signal price (the actual fix —
    LimitWithEscalation would have returned skipped='empty_book').
    """
    from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

    order = {
        "side": "YES",
        "price": 0.05,
        "size_usd": 10.0,
        "edge": 0.08,
        "mode": "dry",
        "city": "Toronto",
        "bucket": "14°C",
        "bid_depth": 0,
        "clob_token_id": "TOK123",
    }

    with patch("v2.execution.get_conn", return_value=trading_db):
        algo = select_algo(order)
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME
        assert algo.timeout_s == 900

        # Empty book — should fall back to signal price (no skip)
        result = await algo.execute(exchange=None, order=order, bid=0.0, ask=0.0)

    assert result["algo"] == YES_LOTTO_PASSIVE_ALGO_NAME
    # target_price should be near order["price"] = 0.05 (rounded to tick)
    assert abs(result["target_price"] - 0.05) < 0.005
    assert not result.get("skipped"), f"Should not be skipped, got: {result.get('skip_reason')}"


@pytest.mark.asyncio
async def test_yes_lotto_signal_to_order_live_mock(trading_db):
    """Live-mode YES lotto: exchange.place_order called with bid+1tick price, then cancel after timeout."""
    from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, select_algo

    exchange = MagicMock()
    exchange.place_order = AsyncMock(return_value={"orderID": "OID123"})
    exchange.get_order = AsyncMock(return_value={"size_matched": "0"})
    exchange.cancel_order = AsyncMock(return_value=True)

    order = {
        "side": "YES",
        "price": 0.05,
        "size_usd": 10.0,
        "edge": 0.08,
        "mode": "live",
        "city": "Toronto",
        "bucket": "14°C",
        "bid_depth": 0,
        "clob_token_id": "TOK123",
    }

    with patch("v2.execution.get_conn", return_value=trading_db):
        algo = select_algo(order)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

        # Patch sleep so test doesn't wait 900s
        with patch("asyncio.sleep", new=AsyncMock()):
            await algo.execute(exchange=exchange, order=order, bid=0.04, ask=0.06)

    # place_order called once with bid+1tick (0.04 + 0.01 = 0.05)
    exchange.place_order.assert_called_once()
    call_kwargs = exchange.place_order.call_args.kwargs
    assert call_kwargs["side"] == "YES"
    assert call_kwargs["size"] == 10.0
    # bid 0.04 + 1 tick (DEFAULT_TICK=0.01) = 0.05 (rounded to tick)
    assert abs(call_kwargs["price"] - 0.05) < 0.005

    # Order didn't fill in mock → cancel was called
    exchange.cancel_order.assert_called_once_with("OID123")


@pytest.mark.asyncio
async def test_d1_yes_lotto_sleeve_live_mock_routes_escalation(trading_db):
    """D1 YES lotto live mock uses the short-TTL escalation tag without crossing ask."""
    from v2.execution import D1_YES_LOTTO_ESCALATION_ALGO_NAME, select_algo

    exchange = MagicMock()
    exchange.place_order = AsyncMock(return_value={"orderID": "OID-D1-YES"})
    exchange.get_order = AsyncMock(return_value={"size_matched": "0"})
    exchange.cancel_order = AsyncMock(return_value=True)

    order = {
        "side": "YES",
        "price": 0.08,
        "size_usd": 75.0,
        "edge": 0.06,
        "mode": "live",
        "city": "Austin",
        "bucket": "99+",
        "bid_depth": 0,
        "clob_token_id": "TOK-D1-YES",
        "execution_algo": D1_YES_LOTTO_ESCALATION_ALGO_NAME,
        "lead_hours": 24,
        "signal_source": "ols",
    }

    with patch("v2.execution.get_conn", return_value=trading_db):
        algo = select_algo(order)
        assert algo.name == D1_YES_LOTTO_ESCALATION_ALGO_NAME
        assert algo.timeout_s == 30

        with patch("asyncio.sleep", new=AsyncMock()):
            await algo.execute(exchange=exchange, order=order, bid=0.08, ask=0.09)

    exchange.place_order.assert_called_once()
    call_kwargs = exchange.place_order.call_args.kwargs
    assert call_kwargs["side"] == "YES"
    assert call_kwargs["price"] == pytest.approx(0.08)
    assert call_kwargs["price"] < 0.09
    exchange.cancel_order.assert_called_once_with("OID-D1-YES")


@pytest.mark.asyncio
async def test_d1_yes_lotto_sleeve_caps_rounded_target_below_ten_cents(trading_db):
    """A 9.5c signal must not round up into a 10c live limit."""
    from v2.execution import D1_YES_LOTTO_ESCALATION_ALGO_NAME, select_algo

    order = {
        "side": "YES",
        "price": 0.095,
        "size_usd": 10.0,
        "edge": 0.06,
        "mode": "live",
        "city": "Shenzhen",
        "bucket": "28°C",
        "bid_depth": 0,
        "clob_token_id": "TOK-D1-YES",
        "execution_algo": D1_YES_LOTTO_ESCALATION_ALGO_NAME,
        "lead_hours": 24,
        "signal_source": "ols",
    }

    with patch("v2.execution.get_conn", return_value=trading_db):
        algo = select_algo(order)
        result = await algo.execute(exchange=None, order=order, bid=0.0, ask=0.0)

    assert result["target_price"] == pytest.approx(0.09)
    assert result["target_price"] < 0.10


@pytest.mark.asyncio
async def test_yes_lotto_dry_unaffected_by_live_kill(trading_db):
    """Even with live kill active, dry-mode YES lotto still routes to YES lotto branch."""
    # Seed 31 open live YES lotto orders → live kill triggers
    _seed_open_lotto(trading_db._conn, "AnyCity", 31, mode="live")

    from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, select_algo

    dry_order = {
        "side": "YES",
        "price": 0.05,
        "size_usd": 10.0,
        "edge": 0.08,
        "mode": "dry",
        "city": "Toronto",
        "bucket": "14°C",
        "bid_depth": 0,
        "clob_token_id": "TOK",
    }

    with patch("v2.execution.get_conn", return_value=trading_db):
        algo = select_algo(dry_order)
    # Live kill is active, but dry mode is unaffected — still routes to YES lotto branch
    assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME


@pytest.mark.asyncio
async def test_yes_lotto_per_city_cap_blocks_4th_attempt(trading_db):
    """End-to-end: select_algo + execute with 3 already open in city → cap fires."""
    # Seed 3 open YES lotto in Toronto for live mode
    _seed_open_lotto(trading_db._conn, "Toronto", 3, mode="live")

    from v2.execution import select_algo

    order = {
        "side": "YES",
        "price": 0.05,
        "size_usd": 10.0,
        "edge": 0.08,
        "mode": "live",
        "city": "Toronto",
        "bucket": "14°C",
        "bid_depth": 0,
        "clob_token_id": "TOK",
    }

    with patch("v2.execution.get_conn", return_value=trading_db):
        algo = select_algo(order)
        # Even when kill is inactive (only 3 open), the per-city cap should fire on the 4th
        result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

    assert result.get("skipped") is True
    assert result.get("skip_reason") == "yes_lotto_per_city_cap"


@pytest.mark.asyncio
async def test_yes_lotto_kill_active_falls_back_to_limit_escalation(trading_db):
    """End-to-end: select_algo with 31 open returns LimitWithEscalation (kill active)."""
    _seed_open_lotto(trading_db._conn, "AnyCity", 31, mode="live")

    from v2.execution import LimitWithEscalation, select_algo

    order = {
        "side": "YES",
        "price": 0.05,
        "size_usd": 10.0,
        "edge": 0.08,
        "mode": "live",
        "city": "Toronto",
        "bucket": "14°C",
        "clob_token_id": "TOK",
    }

    with patch("v2.execution.get_conn", return_value=trading_db):
        algo = select_algo(order)
    # Kill active → falls through to existing rules → LimitWithEscalation (edge>5%)
    assert isinstance(algo, LimitWithEscalation)
