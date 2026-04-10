"""Risk gate unit tests — bid/ask spread calc + ensemble spread sizing.

These are the two money-math paths that fail silently:
- Wrong spread calc = overpay on every trade
- Wrong ensemble sizing = systematic over/under-sizing
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.risk_gate import check_bid_ask_spread, ensemble_spread_sizing


class TestBidAskSpread:
    """GTC limit orders: >90% blocks, 30-90% quarter, 15-30% half, <15% full."""

    def test_narrow_spread_full_size(self):
        """2% spread → full size."""
        ok, reason, mult = check_bid_ask_spread(bid=0.49, ask=0.51, entry_price=0.50)
        assert ok is True
        assert mult == 1.0

    def test_moderate_spread_half_size(self):
        """20% spread → half size (15-30% tier)."""
        ok, reason, mult = check_bid_ask_spread(bid=0.45, ask=0.55, entry_price=0.50)
        assert ok is True
        assert mult == 0.5

    def test_thin_spread_quarter_size(self):
        """50% spread → quarter size (30-90% tier)."""
        ok, reason, mult = check_bid_ask_spread(bid=0.375, ask=0.625, entry_price=0.50)
        assert ok is True
        assert mult == 0.25

    def test_broken_spread_blocks(self):
        """95% spread → hard block (>90% = broken market)."""
        ok, reason, mult = check_bid_ask_spread(bid=0.01, ask=0.485, entry_price=0.50)
        assert ok is False
        assert "spread_wide" in reason

    def test_zero_price_allows(self):
        """No price data → allow (don't block on missing data)."""
        ok, _, mult = check_bid_ask_spread(bid=0, ask=0, entry_price=0)
        assert ok is True

    def test_under_15pct_full_size(self):
        """12% spread → full size."""
        ok, _, mult = check_bid_ask_spread(bid=0.47, ask=0.53, entry_price=0.50)
        assert ok is True
        assert mult == 1.0

    def test_just_over_15pct_half_size(self):
        """16% spread → half size."""
        ok, _, mult = check_bid_ask_spread(bid=0.46, ask=0.54, entry_price=0.50)
        assert ok is True
        assert mult == 0.5


class TestEnsembleSpreadSizing:
    """Continuous scale: <3°F→50%, 3-6 ramp, 6-10 full, 10-15 ramp, >15→50%."""

    def test_sweet_spot_full_size(self):
        """8°F spread → 100% (in sweet spot 6-10)."""
        assert ensemble_spread_sizing(8.0) == 1.0

    def test_below_ramp_floor(self):
        """1°F spread → 50% (below ramp_low 3°F)."""
        assert ensemble_spread_sizing(1.0) == 0.5

    def test_above_ramp_floor(self):
        """20°F spread → 50% (above ramp_high 15°F)."""
        assert ensemble_spread_sizing(20.0) == 0.5

    def test_ramp_up_midpoint(self):
        """4.5°F → midpoint of ramp from 50% to 100% (3→6 range)."""
        result = ensemble_spread_sizing(4.5)
        assert 0.7 < result < 0.8  # ~0.75

    def test_ramp_down_midpoint(self):
        """12.5°F → midpoint of ramp from 100% to 50% (10→15 range)."""
        result = ensemble_spread_sizing(12.5)
        assert 0.7 < result < 0.8  # ~0.75

    def test_celsius_scaling(self):
        """°C thresholds = °F thresholds × 5/9. 4.4°C ≈ 8°F → sweet spot."""
        result = ensemble_spread_sizing(4.4, is_celsius=True)
        assert result == 1.0  # 4.4°C is in sweet spot (3.3-5.6°C)

    def test_celsius_below_floor(self):
        """0.5°C → below floor (ramp_low = 1.67°C)."""
        assert ensemble_spread_sizing(0.5, is_celsius=True) == 0.5

    def test_none_spread_full_size(self):
        """No spread data → full size."""
        assert ensemble_spread_sizing(None) == 1.0

    def test_zero_spread_full_size(self):
        """Zero spread → full size."""
        assert ensemble_spread_sizing(0) == 1.0
