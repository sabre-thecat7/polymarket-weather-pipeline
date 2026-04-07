"""Tests for MM OMS — inventory limits, state machine, fill handling."""

import sqlite3

import pytest


@pytest.fixture()
def mm_db(tmp_path, monkeypatch):
    """Temp DB with MM tables."""
    db_path = str(tmp_path / "trading.db")
    conn = sqlite3.connect(db_path)

    # Create MM tables via schema
    def mock_get_conn(tier="trading"):
        c = sqlite3.connect(db_path)
        c.execute("PRAGMA busy_timeout=5000")
        return c

    monkeypatch.setattr("v2.mm_oms.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_schema.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_bankroll.get_conn", mock_get_conn)

    from v2.mm_schema import init_mm_tables

    init_mm_tables(conn)
    yield conn, mock_get_conn
    conn.close()


def _seed_position(
    conn, city="NYC", bucket="60-61", side="YES", cost=10.0, status="open", mode="dry"
):
    conn.execute(
        """INSERT INTO mm_positions
           (order_id, city, market_date, bucket, side, quote_side,
            entry_price, shares, cost_basis, status, mode, created_at, updated_at)
           VALUES (1, ?, '2026-04-08', ?, ?, 'bid', 0.30, 33, ?, ?, ?, datetime('now'), datetime('now'))""",
        [city, bucket, side, cost, status, mode],
    )
    conn.commit()


# ── Inventory Tracker ──────────────────────────────────────────────


class TestInventoryTracker:
    def test_empty_inventory(self, mm_db):
        from v2.mm_oms import InventoryTracker

        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        assert inv.net_per_bucket("NYC", "60-61") == 0.0
        assert inv.gross_per_city("NYC") == 0.0
        assert inv.gross_total() == 0.0

    def test_yes_position_is_positive(self, mm_db):
        from v2.mm_oms import InventoryTracker

        _seed_position(mm_db[0], city="NYC", side="YES", cost=15.0)
        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        assert inv.net_per_bucket("NYC", "60-61") == 15.0
        assert inv.gross_per_city("NYC") == 15.0

    def test_no_position_is_negative(self, mm_db):
        from v2.mm_oms import InventoryTracker

        _seed_position(mm_db[0], city="NYC", side="NO", cost=10.0)
        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        assert inv.net_per_bucket("NYC", "60-61") == -10.0
        assert inv.gross_per_city("NYC") == 10.0

    def test_can_quote_within_limits(self, mm_db, monkeypatch):
        from v2.mm_oms import InventoryTracker

        monkeypatch.setattr("v2.mm_config.MAX_NET_PER_BUCKET_USD", 25.0)
        monkeypatch.setattr("v2.mm_config.MAX_GROSS_PER_CITY_USD", 100.0)
        _seed_position(mm_db[0], cost=10.0, side="YES")
        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        allowed, reason = inv.can_quote("NYC", "60-61", "bid")
        assert allowed is True

    def test_bucket_limit_blocks_bid(self, mm_db, monkeypatch):
        from v2.mm_oms import InventoryTracker

        monkeypatch.setattr("v2.mm_config.MAX_NET_PER_BUCKET_USD", 25.0)
        _seed_position(mm_db[0], cost=25.0, side="YES")
        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        allowed, reason = inv.can_quote("NYC", "60-61", "bid")
        assert allowed is False
        assert "bucket_net" in reason

    def test_bucket_limit_allows_opposite(self, mm_db, monkeypatch):
        """At positive limit, can still post ask (reduces exposure)."""
        from v2.mm_oms import InventoryTracker

        monkeypatch.setattr("v2.mm_config.MAX_NET_PER_BUCKET_USD", 25.0)
        _seed_position(mm_db[0], cost=25.0, side="YES")
        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        allowed, _ = inv.can_quote("NYC", "60-61", "ask")
        assert allowed is True

    def test_city_limit_blocks(self, mm_db, monkeypatch):
        from v2.mm_oms import InventoryTracker

        monkeypatch.setattr("v2.mm_config.MAX_NET_PER_BUCKET_USD", 50.0)
        monkeypatch.setattr("v2.mm_config.MAX_GROSS_PER_CITY_USD", 20.0)
        _seed_position(mm_db[0], bucket="60-61", cost=10.0, side="YES")
        _seed_position(mm_db[0], bucket="62-63", cost=12.0, side="NO")
        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        # City gross = 10 + 12 = 22 > 20
        allowed, reason = inv.can_quote("NYC", "64-65", "bid")
        assert allowed is False
        assert "city_gross" in reason

    def test_closed_positions_excluded(self, mm_db):
        from v2.mm_oms import InventoryTracker

        _seed_position(mm_db[0], cost=100.0, status="closed")
        inv = InventoryTracker(mode="dry")
        inv.refresh(mm_db[0])
        assert inv.gross_per_city("NYC") == 0.0

    def test_mode_isolation(self, mm_db):
        from v2.mm_oms import InventoryTracker

        _seed_position(mm_db[0], cost=15.0, mode="dry")
        _seed_position(mm_db[0], cost=25.0, mode="live")
        inv_dry = InventoryTracker(mode="dry")
        inv_dry.refresh(mm_db[0])
        inv_live = InventoryTracker(mode="live")
        inv_live.refresh(mm_db[0])
        assert inv_dry.gross_per_city("NYC") == 15.0
        assert inv_live.gross_per_city("NYC") == 25.0


# ── Fill Context Snapshot ──────────────────────────────────────────


class TestFillContext:
    def test_on_fill_creates_position_and_fill_log(self, mm_db):
        import asyncio

        from v2.mm_oms import MMOrderManager

        oms = MMOrderManager(mode="dry")

        # Create an order first
        quote = {
            "city": "NYC",
            "market_date": "2026-04-08",
            "bucket": "60-61",
            "side": "YES",
            "quote_side": "bid",
            "price": 0.30,
            "size_usd": 10.0,
            "shares": 33.3,
            "fair_value": 0.35,
            "model_edge": 0.05,
            "quote_mode": "lean_mild",
            "spread_posted": 0.06,
            "condition_id": "cond1",
            "clob_token_id": "tok1",
            "lead_hours": 24,
        }
        result = asyncio.run(oms.post_quote(quote))
        assert result is not None
        order_id = result["id"]

        # Simulate fill
        context = {
            "fair_value": 0.35,
            "model_edge": 0.05,
            "quote_mode": "lean_mild",
            "best_bid": 0.29,
            "best_ask": 0.36,
            "market_mid": 0.325,
            "market_spread": 0.07,
            "seconds_since_metar": 120,
            "metar_temp": 65.2,
            "seconds_since_nwp": 3600,
            "signal_source": "ols",
            "calibrated_prob": 0.36,
        }
        pos_id = asyncio.run(
            oms.on_fill(order_id, fill_price=0.30, fill_shares=33.3, context=context)
        )
        assert pos_id is not None

        # Verify position created
        conn = mm_db[1]("trading")
        pos = conn.execute("SELECT * FROM mm_positions WHERE id=?", [pos_id]).fetchone()
        assert pos is not None

        # Verify fill_log has context
        conn.row_factory = sqlite3.Row
        fill = conn.execute("SELECT * FROM mm_fill_log WHERE order_id=?", [order_id]).fetchone()
        assert fill is not None
        assert fill["seconds_since_metar"] == 120
        assert fill["fair_value"] == 0.35
        assert fill["quote_mode"] == "lean_mild"
        assert fill["calibrated_prob"] == 0.36
        conn.close()


# ── State Machine ──────────────────────────────────────────────────


class TestStateMachine:
    def test_valid_transitions(self):
        from v2.mm_oms import MMOrderState, _validate_mm_transition

        assert _validate_mm_transition(MMOrderState.QUOTING, MMOrderState.SENT)
        assert _validate_mm_transition(MMOrderState.SENT, MMOrderState.FILLED)
        assert _validate_mm_transition(MMOrderState.FILLED, MMOrderState.RESOLVED)
        assert _validate_mm_transition(MMOrderState.QUOTING, MMOrderState.CANCELLED)
        assert _validate_mm_transition(MMOrderState.SENT, MMOrderState.CANCELLED)

    def test_invalid_transitions(self):
        from v2.mm_oms import MMOrderState, _validate_mm_transition

        assert not _validate_mm_transition(MMOrderState.FILLED, MMOrderState.SENT)
        assert not _validate_mm_transition(MMOrderState.RESOLVED, MMOrderState.QUOTING)
        assert not _validate_mm_transition(MMOrderState.CANCELLED, MMOrderState.SENT)
