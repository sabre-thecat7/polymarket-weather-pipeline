"""Bankroll unit test — effective_bankroll in fixed vs compound mode.

Wrong bankroll mis-sizes every subsequent trade. Compounds the error over days.
This is the one test that matters: fixed returns BANKROLL_START exactly,
compound adds realized P&L.
"""

import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.bankroll import effective_bankroll


class TestEffectiveBankroll:
    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=0.0)
    def test_fixed_mode_returns_base(self, mock_pnl, mock_config):
        """Fixed mode: always returns BANKROLL_START regardless of P&L."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=False)
        assert result == 10000.0
        mock_pnl.assert_not_called()  # Should not even query P&L

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=5000.0)
    def test_compound_mode_adds_pnl(self, mock_pnl, mock_config):
        """Compound mode: base + realized P&L."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=True)
        assert result == 15000.0

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=-2000.0)
    def test_compound_mode_subtracts_losses(self, mock_pnl, mock_config):
        """Compound mode: base - losses."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=True)
        assert result == 8000.0

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=-9500.0)
    def test_compound_floor(self, mock_pnl, mock_config):
        """Compound mode: floor at 10% of base (never go to zero)."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=True)
        assert result == 1000.0  # 10% floor

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=5000.0)
    def test_fixed_ignores_pnl(self, mock_pnl, mock_config):
        """Fixed mode with $5K profit: still returns base."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=False)
        assert result == 10000.0
