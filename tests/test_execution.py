"""Execution algo unit tests — selection routing, mid calc, chunk sizing.

Three silent-failure paths:
1. Wrong algo selected → wrong fill price strategy (hours to notice)
2. Wrong mid price → order sits unfilled, wastes time (hours)
3. Wrong chunk sizing → market impact from oversized chunks (money)
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.execution import (
    IcebergOrder,
    LimitWithEscalation,
    PassiveLimit,
    select_algo,
    walk_book,
)


class TestAlgoSelection:
    """Verify edge + size thresholds route to correct algo."""

    def test_large_size_iceberg(self):
        """Size > $200 → IcebergOrder regardless of edge."""
        algo = select_algo({"size_usd": 300, "edge": 0.03})
        assert isinstance(algo, IcebergOrder)

    def test_large_size_high_edge_still_iceberg(self):
        """Size > $200 + high edge → still IcebergOrder (size wins)."""
        algo = select_algo({"size_usd": 500, "edge": 0.15})
        assert isinstance(algo, IcebergOrder)

    def test_high_edge_limit_escalation(self):
        """Edge > 8% → LimitWithEscalation (AggressiveTaker disabled post fee update)."""
        algo = select_algo({"size_usd": 50, "edge": 0.09})
        assert isinstance(algo, LimitWithEscalation)

    def test_medium_edge_limit_escalation(self):
        """Edge 5-8% → LimitWithEscalation."""
        algo = select_algo({"size_usd": 50, "edge": 0.06})
        assert isinstance(algo, LimitWithEscalation)

    def test_low_edge_passive(self):
        """Edge < 5% → PassiveLimit."""
        algo = select_algo({"size_usd": 50, "edge": 0.04})
        assert isinstance(algo, PassiveLimit)

    def test_boundary_8pct(self):
        """Exactly 8% → LimitWithEscalation (8% is > 5% threshold)."""
        algo = select_algo({"size_usd": 50, "edge": 0.08})
        assert isinstance(algo, LimitWithEscalation)

    def test_boundary_5pct(self):
        """Exactly 5% → PassiveLimit (5% is not > 5%)."""
        algo = select_algo({"size_usd": 50, "edge": 0.05})
        assert isinstance(algo, PassiveLimit)

    def test_negative_edge_uses_abs(self):
        """Negative edge (NO side) → uses absolute value for selection."""
        algo = select_algo({"size_usd": 50, "edge": -0.09})
        assert isinstance(algo, LimitWithEscalation)  # AggressiveTaker disabled post fee update

    def test_no_empty_book_hint_routes_short_passive_pilot(self):
        """OMS can explicitly tag qualified NO empty-book candidates for the passive pilot."""
        from v2 import config as v2cfg

        algo = select_algo(
            {
                "size_usd": 15,
                "edge": -0.22,
                "side": "NO",
                "price": 0.58,
                "mode": "live",
                "city": "Istanbul",
                "bucket": "12°C",
                "execution_algo": v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME,
            }
        )
        assert isinstance(algo, PassiveLimit)
        assert algo.name == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME
        assert algo.timeout_s == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_TTL_S

    def test_high_slippage_still_posts_passive_limit(self):
        """H17: wide spreads should still use PassiveLimit, not reject."""
        algo = select_algo(
            {"size_usd": 50, "edge": 0.04, "city": "Taipei", "bucket": "31°C"},
            book_slippage=0.147,
        )
        assert isinstance(algo, PassiveLimit)

    def test_extreme_slippage_for_high_edge_falls_back_to_passive(self):
        """H17: even high-edge orders should post passively when the spread is extreme."""
        algo = select_algo(
            {"size_usd": 50, "edge": 0.09, "city": "Shanghai", "bucket": "28°C"},
            book_slippage=0.38,
        )
        assert isinstance(algo, PassiveLimit)


class TestLimitEscalationMid:
    """Mid price = (bid+ask)/2, rounded to tick."""

    def test_mid_price_basic(self):
        """bid=0.40 ask=0.50 → mid=0.45."""
        from v2.exchange import round_to_tick

        bid, ask = 0.40, 0.50
        mid = round_to_tick((bid + ask) / 2)
        assert mid == 0.45

    def test_mid_price_odd(self):
        """bid=0.41 ask=0.44 → mid=0.425 → rounds to 0.42 (nearest tick)."""
        from v2.exchange import round_to_tick

        bid, ask = 0.41, 0.44
        mid = round_to_tick((bid + ask) / 2)
        assert mid == 0.42

    def test_mid_price_tight(self):
        """bid=0.50 ask=0.51 → mid=0.505 → rounds to 0.50 (nearest tick)."""
        from v2.exchange import round_to_tick

        bid, ask = 0.50, 0.51
        mid = round_to_tick((bid + ask) / 2)
        assert mid == 0.50


class TestIcebergChunking:
    """Chunk = min(25% of book depth, total). Min $5."""

    def test_depth_based_chunking(self):
        """$80 visible depth → max chunk = $20 (25%)."""
        iceberg = IcebergOrder()
        chunk = iceberg.compute_chunk_size(total_usd=300, book_depth_usd=80)
        assert chunk == 20.0

    def test_chunk_respects_minimum(self):
        """Very thin book ($8 depth) → 25% = $2, but floor at $5."""
        iceberg = IcebergOrder()
        chunk = iceberg.compute_chunk_size(total_usd=100, book_depth_usd=8)
        assert chunk == 5.0

    def test_no_depth_data_splits_evenly(self):
        """No book depth → split into 4 chunks."""
        iceberg = IcebergOrder()
        chunk = iceberg.compute_chunk_size(total_usd=400, book_depth_usd=0)
        assert chunk == 100.0  # 400/4

    def test_small_order_one_chunk(self):
        """$10 order with $100 depth → max chunk = $25, but order is only $10."""
        iceberg = IcebergOrder()
        chunk = iceberg.compute_chunk_size(total_usd=10, book_depth_usd=100)
        assert chunk == 10.0  # capped at total

    def test_large_depth_still_caps(self):
        """$1000 depth → 25% = $250, but order is $300 → chunk = $250."""
        iceberg = IcebergOrder()
        chunk = iceberg.compute_chunk_size(total_usd=300, book_depth_usd=1000)
        assert chunk == 250.0


class TestPassiveLimitQueueSkip:
    """PassiveLimit skips when bid queue too deep (low fill probability)."""

    def _run(self, coro):
        import asyncio

        return asyncio.run(coro)

    def test_skip_when_queue_exceeds_max(self):
        """Bid queue > $500 → skip with reason."""
        algo = PassiveLimit()
        order = {"price": 0.40, "size_usd": 10, "side": "YES", "bid_depth": 600}
        result = self._run(
            algo.execute(exchange=None, order=order, bid=0.40, ask=0.45, book_depth=0)
        )
        assert result["skipped"] is True
        assert result["target_price"] == 0
        assert "bid_queue_depth" in result["skip_reason"]

    def test_no_skip_when_queue_below_max(self):
        """Bid queue < $500 → proceed normally."""
        algo = PassiveLimit()
        order = {"price": 0.40, "size_usd": 10, "side": "YES", "bid_depth": 200}
        result = self._run(
            algo.execute(exchange=None, order=order, bid=0.40, ask=0.45, book_depth=0)
        )
        assert result.get("skipped") is not True
        assert result["target_price"] > 0

    def test_no_skip_when_no_depth_data(self):
        """No depth data (bid_depth=0) → proceed normally (don't block on missing data)."""
        algo = PassiveLimit()
        order = {"price": 0.40, "size_usd": 10, "side": "YES"}
        result = self._run(
            algo.execute(exchange=None, order=order, bid=0.40, ask=0.45, book_depth=0)
        )
        assert result.get("skipped") is not True
        assert result["target_price"] > 0


class TestWalkBook:
    """walk_book simulates filling by walking order book levels."""

    def test_single_level_exact_fill(self):
        """Order fills entirely at one price level."""
        asks = {0.45: 100}  # 100 shares at $0.45 = $45 available
        price = walk_book(asks, size_usd=20, side="BUY")
        assert price == pytest.approx(0.45)

    def test_multi_level_walk(self):
        """Order spans two levels — avg price higher than best ask."""
        asks = {0.45: 20, 0.46: 100}  # $9 at 0.45, then rest at 0.46
        price = walk_book(asks, size_usd=15, side="BUY")
        # Fill: $9 at 0.45 (20 shares) + $6 at 0.46 (13.04 shares)
        # Avg = $15 / 33.04 shares = 0.4539...
        assert price is not None
        assert price > 0.45  # walked past best ask
        assert price < 0.46  # didn't fill entirely at worst level

    def test_insufficient_liquidity(self):
        """Not enough depth to fill → returns None."""
        asks = {0.45: 5}  # only $2.25 available
        price = walk_book(asks, size_usd=100, side="BUY")
        # Partial fill — should still return the avg of what was available
        assert price == pytest.approx(0.45)

    def test_empty_book(self):
        """Empty book → None."""
        price = walk_book({}, size_usd=10, side="BUY")
        assert price is None

    def test_zero_size(self):
        """Zero order size → None."""
        asks = {0.45: 100}
        price = walk_book(asks, size_usd=0, side="BUY")
        assert price is None

    def test_three_levels_realistic(self):
        """Realistic weather market: thin book with 3 levels."""
        asks = {0.45: 30, 0.47: 50, 0.50: 200}
        # $13.50 at 0.45, $23.50 at 0.47, rest at 0.50
        price = walk_book(asks, size_usd=50, side="BUY")
        assert price is not None
        assert price > 0.45
        assert price < 0.50
