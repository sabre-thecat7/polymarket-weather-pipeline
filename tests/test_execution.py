"""Execution algo unit tests — selection routing, mid calc, chunk sizing.

Three silent-failure paths:
1. Wrong algo selected → wrong fill price strategy (hours to notice)
2. Wrong mid price → order sits unfilled, wastes time (hours)
3. Wrong chunk sizing → market impact from oversized chunks (money)
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.execution import (
    AggressiveTaker,
    IcebergOrder,
    LimitWithEscalation,
    PassiveLimit,
    select_algo,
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

    def test_high_edge_aggressive(self):
        """Edge > 8% + normal size → AggressiveTaker."""
        algo = select_algo({"size_usd": 50, "edge": 0.09})
        assert isinstance(algo, AggressiveTaker)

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
        assert isinstance(algo, AggressiveTaker)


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
