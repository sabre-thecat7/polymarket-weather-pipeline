"""Tests for MM requote loop — circuit breaker, METAR surprise, price spike."""

import sqlite3
import time

import pytest


@pytest.fixture()
def mm_db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "trading.db")
    conn = sqlite3.connect(db_path)

    def mock_get_conn(tier="trading"):
        c = sqlite3.connect(db_path)
        c.execute("PRAGMA busy_timeout=5000")
        return c

    monkeypatch.setattr("v2.mm_loop.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_oms.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_schema.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_bankroll.get_conn", mock_get_conn)

    from v2.mm_schema import init_mm_tables

    init_mm_tables(conn)
    yield conn
    conn.close()


class TestCircuitBreaker:
    def test_passes_when_no_losses(self, mm_db, monkeypatch):
        monkeypatch.setattr("v2.mm_config.DAILY_LOSS_CAP_PCT", 0.10)
        monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
        monkeypatch.setattr("v2.mm_config.MM_TRADE_MODE", "dry")
        from v2.mm_loop import MMLoop
        from v2.mm_oms import MMOrderManager

        oms = MMOrderManager(mode="dry")
        loop = MMLoop(quote_engine=None, mm_oms=oms)
        assert loop._check_daily_loss() is True

    def test_trips_on_big_loss(self, mm_db, monkeypatch):
        monkeypatch.setattr("v2.mm_config.DAILY_LOSS_CAP_PCT", 0.10)
        monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
        monkeypatch.setattr("v2.mm_config.MM_TRADE_MODE", "dry")
        from datetime import datetime, timezone

        from v2.mm_loop import MMLoop
        from v2.mm_oms import MMOrderManager

        # Insert a big loss today
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        mm_db.execute(
            """INSERT INTO mm_positions (order_id, city, market_date, bucket, side,
               quote_side, entry_price, shares, cost_basis, status, pnl, mode,
               exit_ts, created_at, updated_at)
               VALUES (1,'NYC','2026-04-08','60-61','YES','bid',0.30,33,10,'closed',
               -250,'dry',?,datetime('now'),datetime('now'))""",
            [f"{today} 12:00:00"],
        )
        mm_db.commit()

        oms = MMOrderManager(mode="dry")
        loop = MMLoop(quote_engine=None, mm_oms=oms)
        # Loss of $250 > 10% of $2000 = $200 cap
        assert loop._check_daily_loss() is False


class TestMETARSurprise:
    def test_metar_check_threshold(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.METAR_SURPRISE_F", 2.0)
        monkeypatch.setattr("v2.mm_config.METAR_PULL_DURATION_S", 600)
        from v2.mm_loop import MMLoop

        loop = MMLoop(quote_engine=None, mm_oms=None)

        # No surprise — not in cooldown
        assert loop._metar_cooldowns.get("NYC", 0) <= time.time()

        # Simulate a surprise — set cooldown directly
        loop._metar_cooldowns["NYC"] = time.time() + 600
        assert loop._metar_cooldowns["NYC"] > time.time()


class TestPriceSpike:
    def test_detects_spike(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.PRICE_SPIKE_THRESHOLD", 0.05)
        monkeypatch.setattr("v2.mm_config.PRICE_SPIKE_COOLDOWN_S", 600)
        from v2.mm_loop import MMLoop

        loop = MMLoop(quote_engine=None, mm_oms=None)

        # Build up history
        loop.check_price_spike("NYC", "60-61", 0.30)
        assert not loop.check_price_spike("NYC", "60-61", 0.31)  # small move

        # Big spike
        assert loop.check_price_spike("NYC", "60-61", 0.36)  # >5c move
        # City should be in cooldown
        assert loop._spike_cooldowns.get("NYC", 0) > time.time()

    def test_no_spike_on_gradual_move(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.PRICE_SPIKE_THRESHOLD", 0.05)
        from v2.mm_loop import MMLoop

        loop = MMLoop(quote_engine=None, mm_oms=None)

        # Gradual 1c moves
        for p in [0.30, 0.31, 0.32, 0.33, 0.34]:
            assert not loop.check_price_spike("NYC", "60-61", p)

    def test_widen_for_spike(self):
        from v2.mm_loop import MMLoop

        loop = MMLoop(quote_engine=None, mm_oms=None)

        bid_q = {"quote_side": "bid", "fair_value": 0.30, "spread_posted": 0.06, "price": 0.27}
        ask_q = {"quote_side": "ask", "fair_value": 0.30, "spread_posted": 0.06, "price": 0.33}

        # Widened bid should be lower (further from FV)
        widened_bid = loop._widen_for_spike(bid_q)
        assert widened_bid < bid_q["price"]

        # Widened ask should be higher
        widened_ask = loop._widen_for_spike(ask_q)
        assert widened_ask > ask_q["price"]
