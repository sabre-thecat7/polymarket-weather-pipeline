"""Tests for MM dry-run fill simulator — fill detection, RT matching, rebates."""

import asyncio
import sqlite3

import pytest


@pytest.fixture()
def mm_env(tmp_path, monkeypatch):
    """Full MM environment with DB + OMS."""
    db_path = str(tmp_path / "trading.db")
    conn = sqlite3.connect(db_path)

    def mock_get_conn(tier="trading"):
        c = sqlite3.connect(db_path)
        c.execute("PRAGMA busy_timeout=5000")
        return c

    monkeypatch.setattr("v2.mm_oms.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_schema.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_bankroll.get_conn", mock_get_conn)
    monkeypatch.setattr("v2.mm_dry_sim.get_conn", mock_get_conn)

    from v2.mm_schema import init_mm_tables

    init_mm_tables(conn)

    from v2.mm_oms import MMOrderManager

    oms = MMOrderManager(mode="dry")
    yield conn, oms, mock_get_conn
    conn.close()


def _post_quote(oms, quote_side="bid", price=0.30, bucket="60-61"):
    quote = {
        "city": "NYC",
        "market_date": "2026-04-08",
        "bucket": bucket,
        "side": "YES",
        "quote_side": quote_side,
        "price": price,
        "size_usd": 10.0,
        "shares": round(10.0 / price, 1),
        "fair_value": 0.32,
        "model_edge": 0.02,
        "quote_mode": "symmetric",
        "spread_posted": 0.06,
        "condition_id": "c1",
        "clob_token_id": "t1",
        "lead_hours": 24,
    }
    return asyncio.run(oms.post_quote(quote))


FILL_CTX = {
    "fair_value": 0.32,
    "model_edge": 0.02,
    "quote_mode": "symmetric",
    "seconds_since_metar": 600,
    "metar_temp": 65.0,
    "seconds_since_nwp": 3600,
    "signal_source": "ols",
    "calibrated_prob": 0.33,
}


class TestFillDetection:
    def test_bid_fill_when_ask_crosses(self, mm_env):
        """Bid fill: we post bid@0.30, market ask drops to 0.29 → fill."""
        conn, oms, _ = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        _post_quote(oms, quote_side="bid", price=0.30)
        sim = MMDrySimulator(oms)

        # Ask drops to 0.29 — crosses our bid of 0.30
        pos_ids = asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.28, best_ask=0.29, context=FILL_CTX)
        )
        assert len(pos_ids) == 1
        assert sim.fill_count == 1

    def test_ask_fill_when_bid_crosses(self, mm_env):
        """Ask fill: we post ask@0.36, market bid rises to 0.37 → fill."""
        conn, oms, _ = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        _post_quote(oms, quote_side="ask", price=0.36)
        sim = MMDrySimulator(oms)

        # Bid rises to 0.37 — crosses our ask of 0.36
        pos_ids = asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.37, best_ask=0.40, context=FILL_CTX)
        )
        assert len(pos_ids) == 1

    def test_no_fill_when_no_cross(self, mm_env):
        """No fill when BBO doesn't cross our quote."""
        conn, oms, _ = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        _post_quote(oms, quote_side="bid", price=0.30)
        sim = MMDrySimulator(oms)

        # Ask stays above our bid
        pos_ids = asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.28, best_ask=0.32, context=FILL_CTX)
        )
        assert len(pos_ids) == 0
        assert sim.fill_count == 0

    def test_both_sides_fill(self, mm_env):
        """Both bid and ask fill in same update (rare but possible)."""
        conn, oms, _ = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        _post_quote(oms, quote_side="bid", price=0.30)
        _post_quote(oms, quote_side="ask", price=0.36)
        sim = MMDrySimulator(oms)

        # Extreme: bid rose above our ask AND ask dropped below our bid
        pos_ids = asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.37, best_ask=0.29, context=FILL_CTX)
        )
        assert len(pos_ids) == 2
        assert sim.fill_count == 2


class TestRTMatching:
    def test_matches_bid_and_ask(self, mm_env):
        """Round-trip: bid fill + ask fill → matched, spread P&L booked."""
        conn, oms, get_conn_fn = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        # Post and fill bid (price=0.25, size=10 → shares=40)
        _post_quote(oms, quote_side="bid", price=0.25)
        sim = MMDrySimulator(oms)
        asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.23, best_ask=0.24, context=FILL_CTX)
        )

        # Post and fill ask (same price → same shares for RT match)
        _post_quote(oms, quote_side="ask", price=0.25)
        asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.26, best_ask=0.40, context=FILL_CTX)
        )

        # Check RT matched — at least 1 pair closed (both sides)
        c = get_conn_fn("trading")
        c.row_factory = sqlite3.Row
        closed = c.execute("SELECT * FROM mm_positions WHERE status='closed'").fetchall()
        assert len(closed) >= 1  # at minimum the matched pair
        assert any(p["exit_type"] == "rt_match" for p in closed)

        # Check fill_log marked as RT
        fills = c.execute("SELECT is_rt_matched FROM mm_fill_log").fetchall()
        assert all(f["is_rt_matched"] == 1 for f in fills)
        c.close()

    def test_no_match_same_side(self, mm_env):
        """Two bid fills don't match each other."""
        conn, oms, get_conn_fn = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        sim = MMDrySimulator(oms)

        # Two bid fills
        _post_quote(oms, quote_side="bid", price=0.30)
        asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.28, best_ask=0.29, context=FILL_CTX)
        )
        _post_quote(oms, quote_side="bid", price=0.28)
        asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.26, best_ask=0.27, context=FILL_CTX)
        )

        c = get_conn_fn("trading")
        open_count = c.execute("SELECT COUNT(*) FROM mm_positions WHERE status='open'").fetchone()[
            0
        ]
        assert open_count == 2  # both still open, no RT match
        c.close()


class TestRebate:
    def test_rebate_in_fill_log(self, mm_env):
        """Fill log captures data needed for rebate calculation."""
        conn, oms, get_conn_fn = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        _post_quote(oms, quote_side="bid", price=0.30)
        sim = MMDrySimulator(oms)
        asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.28, best_ask=0.29, context=FILL_CTX)
        )

        c = get_conn_fn("trading")
        c.row_factory = sqlite3.Row
        fill = c.execute("SELECT * FROM mm_fill_log LIMIT 1").fetchone()
        # Has all fields needed for rebate calc: fill_price, fill_shares
        assert fill["fill_price"] == 0.30
        assert fill["fill_shares"] > 0
        c.close()


class TestDailyRollup:
    def test_rollup_writes_to_pnl_daily(self, mm_env, monkeypatch):
        """daily_rollup writes to mm_pnl_daily via analytics engine."""
        conn, oms, get_conn_fn = mm_env
        # Patch get_conn in mm_dry_sim (where daily_rollup calls it)
        monkeypatch.setattr("v2.mm_dry_sim.get_conn", get_conn_fn)

        from v2.mm_dry_sim import MMDrySimulator

        # Create a fill
        _post_quote(oms, quote_side="bid", price=0.30)
        sim = MMDrySimulator(oms)
        asyncio.run(
            sim.on_bbo_update("NYC", "60-61", best_bid=0.28, best_ask=0.29, context=FILL_CTX)
        )

        result = sim.daily_rollup()
        assert result is not None
        assert result["total_fills"] >= 1

        # Verify in DB
        c = get_conn_fn("trading")
        row = c.execute("SELECT * FROM mm_pnl_daily LIMIT 1").fetchone()
        assert row is not None
        c.close()


class TestResolver:
    def test_resolve_calls_dry_resolver(self, mm_env):
        """resolve_positions delegates to dry_resolver with mm tables."""
        conn, oms, _ = mm_env
        from v2.mm_dry_sim import MMDrySimulator

        sim = MMDrySimulator(oms)
        result = sim.resolve_positions(target_date="2026-04-08")
        # No positions to resolve, but should not error
        assert result["resolved"] == 0
        assert result["errors"] == 0
