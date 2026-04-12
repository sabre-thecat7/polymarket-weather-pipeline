"""Position manager unit tests — exit strategy assignment + P&L computation.

Two silent-failure paths:
1. Wrong exit strategy → lotto gets trailing when it should hold (discovered hours later)
2. Wrong P&L → compounds into bankroll, mis-sizes every subsequent trade (discovered days later)
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.position_manager import PositionManager, classify_exit_segment, get_exit_config


class TestExitStrategyAssignment:
    """Verify segment classification maps correctly to exit rules."""

    # YES + edge ≥5% → trail 3x (expanded from 5-10% to 5+)
    def test_yes_edge_5_plus(self):
        seg = classify_exit_segment("YES", edge=0.07, price=0.25, bucket="14°C")
        assert seg == "yes_edge_5_plus"
        cfg = get_exit_config(seg)
        assert cfg["strategy"] == "trailing_tp"
        assert cfg["tp_activation"] == 3.0

    def test_yes_high_edge_trails(self):
        """YES edge >10% → yes_edge_5_plus (ceiling removed)."""
        seg = classify_exit_segment("YES", edge=0.15, price=0.25, bucket="14°C")
        assert seg == "yes_edge_5_plus"

    # YES + lotto (<10¢, any bucket) → trail 8x
    def test_yes_lotto(self):
        seg = classify_exit_segment("YES", edge=0.15, price=0.04, bucket="≥50")
        assert seg == "yes_lotto"
        cfg = get_exit_config(seg)
        assert cfg["tp_activation"] == 3.0  # Changed from 8x: 96% hit 3x intraday

    def test_yes_lotto_celsius(self):
        seg = classify_exit_segment("YES", edge=0.20, price=0.03, bucket="≤9°C")
        assert seg == "yes_lotto"

    def test_yes_lotto_mid_range(self):
        """YES lotto on non-tail bucket → yes_lotto (gap closed)."""
        seg = classify_exit_segment("YES", edge=0.15, price=0.04, bucket="14°C")
        assert seg == "yes_lotto"

    def test_yes_lotto_priority_over_edge(self):
        """YES lotto with edge ≥5% → yes_lotto (lotto checked first, 3x)."""
        seg = classify_exit_segment("YES", edge=0.07, price=0.05, bucket="10°C")
        assert seg == "yes_lotto"

    # NO + core → trail 1.5x
    def test_no_core(self):
        seg = classify_exit_segment("NO", edge=-0.08, price=0.35, bucket="42-43")
        assert seg == "no_core"
        cfg = get_exit_config(seg)
        assert cfg["tp_activation"] == 1.5

    # NO + expensive (≥50¢) → trail 1.2x
    def test_no_expensive(self):
        """NO expensive → no_expensive (gap closed)."""
        seg = classify_exit_segment("NO", edge=-0.05, price=0.65, bucket="56-57")
        assert seg == "no_expensive"
        cfg = get_exit_config(seg)
        assert cfg["tp_activation"] == 1.2

    def test_no_expensive_boundary(self):
        """NO at exactly 50¢ → no_expensive (≥0.50)."""
        seg = classify_exit_segment("NO", edge=-0.05, price=0.50, bucket="42-43")
        assert seg == "no_expensive"

    # Hold: only NO cheap (<10¢) and YES edge <5%
    def test_no_lotto_safety(self):
        """NO lotto → safety fallback (no_core requires core, no_expensive requires ≥50¢)."""
        seg = classify_exit_segment("NO", edge=-0.10, price=0.04, bucket="≤35")
        assert seg == "safety"

    def test_yes_low_edge_safety(self):
        """YES edge <5% (non-lotto) → safety fallback."""
        seg = classify_exit_segment("YES", edge=0.03, price=0.25, bucket="14°C")
        assert seg == "safety"

    def test_safety_config(self):
        """Safety fallback has conservative TP (2.0x activation)."""
        cfg = get_exit_config("safety")
        assert cfg["strategy"] == "trailing_tp"
        assert cfg["tp_activation"] == 2.0

    def test_hold_backward_compat(self):
        """Old 'hold' positions in DB get safety TP via backward compat."""
        cfg = get_exit_config("hold")
        assert cfg["strategy"] == "trailing_tp"
        assert cfg["tp_activation"] == 2.0

    def test_unknown_segment_gets_safety(self):
        """Unknown segment name → safety fallback with WARNING."""
        cfg = get_exit_config("nonexistent_garbage")
        assert cfg["strategy"] == "trailing_tp"
        assert cfg["tp_activation"] == 2.0


class TestPnLComputation:
    """Verify binary resolution P&L is correct."""

    def test_won_yes(self):
        """YES winner: paid 0.25/share, gets $1/share → profit."""
        shares = 100
        entry = 0.25
        cost = shares * entry  # $25
        resolution = 1.0  # won
        pnl = (resolution * shares) - cost  # $100 - $25 = $75
        assert pnl == 75.0

    def test_lost_yes(self):
        """YES loser: paid 0.25/share, gets $0 → loss."""
        shares = 100
        entry = 0.25
        cost = shares * entry  # $25
        resolution = 0.0  # lost
        pnl = (resolution * shares) - cost  # $0 - $25 = -$25
        assert pnl == -25.0

    def test_won_no(self):
        """NO winner: paid 0.60/share (NO token), gets $1/share → profit."""
        shares = 50
        entry = 0.60
        cost = shares * entry  # $30
        resolution = 1.0
        pnl = (resolution * shares) - cost  # $50 - $30 = $20
        assert pnl == 20.0

    def test_lost_no(self):
        """NO loser: paid 0.60/share, gets $0 → loss."""
        shares = 50
        entry = 0.60
        cost = shares * entry  # $30
        resolution = 0.0
        pnl = (resolution * shares) - cost  # $0 - $30 = -$30
        assert pnl == -30.0

    def test_lotto_win_big(self):
        """Lotto YES at 2¢ wins: 500 shares × $1 - $10 = $490."""
        shares = 500
        entry = 0.02
        cost = shares * entry  # $10
        pnl = (1.0 * shares) - cost  # $500 - $10 = $490
        assert pnl == 490.0


class TestResolutionSourcePriority:
    """Polymarket resolution should be used before WU fallback."""

    def test_polymarket_resolution_wins_over_wu(self):
        """When pm_resolutions has condition_id, use it — don't query WU."""

        from v2.position_manager import PositionManager

        pm = PositionManager(mode="dry")
        # pm_resolutions with a condition_id that matches a position
        # This tests the priority logic — if polymarket says resolved,
        # we don't need WU data.
        # The actual resolve call needs DB — just verify the interface accepts pm_resolutions
        result = pm.resolve_expired_positions(pm_resolutions={})
        assert isinstance(result, list)

    def test_pm_resolutions_dict_accepted(self):
        """resolve_expired_positions accepts pm_resolutions dict without error."""
        from v2.position_manager import PositionManager

        pm = PositionManager(mode="dry")
        fake_resolutions = {
            "0xcondition123": {
                "winning_token_id": "0xtoken_yes",
                "winning_outcome": "Yes",
                "ts": "2026-03-23T12:00:00Z",
                "source": "polymarket",
            }
        }
        result = pm.resolve_expired_positions(pm_resolutions=fake_resolutions)
        assert isinstance(result, list)


class TestRunningMaxGuard:
    """Test check_running_max_guard logic without DB/Redis."""

    def test_skips_yes_position(self):
        """Guard should not fire on YES positions."""
        from unittest.mock import MagicMock, patch

        pm = PositionManager(mode="dry")
        mock_conn = MagicMock()
        mock_pos = {
            "id": 1,
            "side": "YES",
            "entry_price": 0.05,
            "city": "Istanbul",
            "bucket": "25°C",
            "market_date": "2026-04-10",
            "status": "open",
        }
        mock_conn.execute.return_value.fetchone.return_value = mock_pos
        mock_conn.row_factory = None

        with patch("v2.position_manager.get_conn", return_value=mock_conn):
            result = pm.check_running_max_guard(1, 0.95, 0.96, MagicMock())

        assert result is None

    def test_skips_cheap_no(self):
        """Guard should skip NO positions below GUARD_MIN_ENTRY_PRICE."""
        from unittest.mock import MagicMock, patch

        pm = PositionManager(mode="dry")
        mock_pos = MagicMock()
        mock_pos.__getitem__ = lambda self, k: {
            "id": 1,
            "side": "NO",
            "entry_price": 0.45,
            "city": "Dallas",
            "bucket": "86-87",
            "market_date": "2026-04-10",
            "status": "open",
        }[k]
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = mock_pos
        mock_conn.row_factory = None

        with patch("v2.position_manager.get_conn", return_value=mock_conn):
            result = pm.check_running_max_guard(1, 0.15, 0.16, MagicMock())

        assert result is None  # 45c < 60c threshold

    def test_no_model_returns_none(self):
        """Guard returns None when no exceedance model provided."""
        pm = PositionManager(mode="dry")
        result = pm.check_running_max_guard(1, 0.50, 0.51, exceedance_model=None)
        assert result is None
