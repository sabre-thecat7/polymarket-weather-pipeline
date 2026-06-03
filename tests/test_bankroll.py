"""Bankroll unit test — effective_bankroll in fixed vs compound mode.

Wrong bankroll mis-sizes every subsequent trade. Compounds the error over days.
This is the one test that matters: fixed returns BANKROLL_START exactly,
compound adds realized P&L.
"""

import os
import sqlite3
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.bankroll import effective_bankroll


class TestEffectiveBankroll:
    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=0.0)
    def test_fixed_mode_returns_base(self, mock_pnl, mock_config):
        """Fixed mode: always returns BANKROLL_START regardless of P&L."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=False, mode="dry")
        assert result == 10000.0
        mock_pnl.assert_not_called()  # Should not even query P&L

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=5000.0)
    def test_compound_mode_adds_pnl(self, mock_pnl, mock_config):
        """Compound mode: base + realized P&L."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=True, mode="dry")
        assert result == 15000.0

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=-2000.0)
    def test_compound_mode_subtracts_losses(self, mock_pnl, mock_config):
        """Compound mode: base - losses."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=True, mode="dry")
        assert result == 8000.0

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=-9500.0)
    def test_compound_floor(self, mock_pnl, mock_config):
        """Compound mode: floor at 10% of base (never go to zero)."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=True, mode="dry")
        assert result == 1000.0  # 10% floor

    @patch("v2.bankroll.config")
    @patch("v2.bankroll._get_realized_pnl", return_value=5000.0)
    def test_fixed_ignores_pnl(self, mock_pnl, mock_config):
        """Fixed mode with $5K profit: still returns base."""
        mock_config.BANKROLL = 10000.0
        result = effective_bankroll(compounding=False, mode="dry")
        assert result == 10000.0


class TestDrawdownMultiplier:
    """Test drawdown_multiplier sizing throttle."""

    @patch("v2.bankroll.v2cfg")
    def test_no_compounding_returns_1(self, mock_cfg):
        """Drawdown throttle disabled when compounding off."""
        mock_cfg.V2_COMPOUNDING = False
        from v2.bankroll import drawdown_multiplier

        assert drawdown_multiplier() == 1.0

    @patch("v2.bankroll._get_peak_equity", return_value=10000.0)
    @patch("v2.bankroll._get_realized_pnl", return_value=-600.0)
    @patch("v2.bankroll.config")
    @patch("v2.bankroll.v2cfg")
    def test_5pct_drawdown(self, mock_cfg, mock_config, mock_pnl, mock_peak):
        """5% drawdown → 0.80x sizing."""
        mock_cfg.V2_COMPOUNDING = True
        mock_cfg.V2_TRADE_MODE = "dry"
        mock_config.BANKROLL = 10000.0
        from v2.bankroll import drawdown_multiplier

        result = drawdown_multiplier(mode="dry")
        assert result == 0.80

    @patch("v2.bankroll._get_peak_equity", return_value=10000.0)
    @patch("v2.bankroll._get_realized_pnl", return_value=-1200.0)
    @patch("v2.bankroll.config")
    @patch("v2.bankroll.v2cfg")
    def test_10pct_drawdown(self, mock_cfg, mock_config, mock_pnl, mock_peak):
        """10%+ drawdown → 0.50x sizing."""
        mock_cfg.V2_COMPOUNDING = True
        mock_cfg.V2_TRADE_MODE = "dry"
        mock_config.BANKROLL = 10000.0
        from v2.bankroll import drawdown_multiplier

        result = drawdown_multiplier(mode="dry")
        assert result == 0.50

    @patch("v2.bankroll._get_peak_equity", return_value=10000.0)
    @patch("v2.bankroll._get_realized_pnl", return_value=-1800.0)
    @patch("v2.bankroll.config")
    @patch("v2.bankroll.v2cfg")
    def test_15pct_drawdown(self, mock_cfg, mock_config, mock_pnl, mock_peak):
        """15%+ drawdown → 0.25x sizing."""
        mock_cfg.V2_COMPOUNDING = True
        mock_cfg.V2_TRADE_MODE = "dry"
        mock_config.BANKROLL = 10000.0
        from v2.bankroll import drawdown_multiplier

        result = drawdown_multiplier(mode="dry")
        assert result == 0.25

    @patch("v2.bankroll._get_peak_equity", return_value=10000.0)
    @patch("v2.bankroll._get_realized_pnl", return_value=500.0)
    @patch("v2.bankroll.config")
    @patch("v2.bankroll.v2cfg")
    def test_no_drawdown_returns_1(self, mock_cfg, mock_config, mock_pnl, mock_peak):
        """Above peak equity → 1.0x (no throttle)."""
        mock_cfg.V2_COMPOUNDING = True
        mock_cfg.V2_TRADE_MODE = "dry"
        mock_config.BANKROLL = 10000.0
        from v2.bankroll import drawdown_multiplier

        result = drawdown_multiplier(mode="dry")
        assert result == 1.0


class TestLiveBankrollEpoch:
    def _conn(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY,
                status TEXT,
                mode TEXT,
                market_date TEXT,
                exit_ts TEXT,
                updated_at TEXT,
                created_at TEXT,
                pnl REAL
            )"""
        )
        return conn

    def test_live_realized_pnl_uses_exit_ts_epoch(self, monkeypatch):
        from v2 import bankroll

        conn = self._conn()
        conn.executemany(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            [
                (
                    "closed",
                    "live",
                    "2026-05-20",
                    "2026-05-20T12:00:00Z",
                    "2026-05-20T12:00:00Z",
                    "2026-05-20T11:00:00Z",
                    -600.0,
                ),
                (
                    "closed",
                    "live",
                    "2026-05-20",
                    "2026-05-21T04:30:00Z",
                    "2026-05-21T04:30:00Z",
                    "2026-05-20T23:30:00Z",
                    7.0,
                ),
                (
                    "closed",
                    "live",
                    "2026-05-21",
                    "2026-05-21T05:00:00+00:00",
                    "2026-05-21T05:00:00+00:00",
                    "2026-05-21T04:30:00+00:00",
                    25.0,
                ),
                (
                    "closed",
                    "live",
                    "2026-05-21",
                    "not-a-timestamp",
                    "2026-05-21T05:10:00Z",
                    "2026-05-21T04:30:00Z",
                    3.0,
                ),
                (
                    "closed",
                    "dry",
                    "2026-05-21",
                    "2026-05-21T05:00:00Z",
                    "2026-05-21T05:00:00Z",
                    "2026-05-21T04:30:00Z",
                    999.0,
                ),
                (
                    "open",
                    "live",
                    "2026-05-21",
                    None,
                    "2026-05-21T05:00:00Z",
                    "2026-05-21T04:30:00Z",
                    100.0,
                ),
            ],
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        monkeypatch.setattr(
            bankroll.v2cfg,
            "V2_LIVE_BANKROLL_EPOCH_TS",
            "2026-05-21T04:00:00Z",
        )

        assert bankroll._get_realized_pnl(mode="live") == 35.0

    def test_dry_realized_pnl_keeps_date_only_epoch(self, monkeypatch):
        from v2 import bankroll

        conn = self._conn()
        conn.executemany(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            [
                (
                    "closed",
                    "dry",
                    "2026-05-20",
                    "2026-05-20T23:00:00Z",
                    "2026-05-20T23:00:00Z",
                    "2026-05-20T23:00:00Z",
                    99.0,
                ),
                (
                    "closed",
                    "dry",
                    "2026-05-21",
                    "2000-01-01T00:00:00Z",
                    "2000-01-01T00:00:00Z",
                    "2000-01-01T00:00:00Z",
                    42.0,
                ),
            ],
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        monkeypatch.setattr(bankroll.v2cfg, "DRY_EPOCH_DATE", "2026-05-21")

        assert bankroll._get_realized_pnl(mode="dry") == 42.0

        conn = self._conn()
        conn.executemany(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            [
                (
                    "closed",
                    "dry",
                    "2026-05-20",
                    "2026-05-20T23:00:00Z",
                    "2026-05-20T23:00:00Z",
                    "2026-05-20T23:00:00Z",
                    99.0,
                ),
                (
                    "closed",
                    "dry",
                    "2026-05-21",
                    "2000-01-01T00:00:00Z",
                    "2000-01-01T00:00:00Z",
                    "2000-01-01T00:00:00Z",
                    42.0,
                ),
            ],
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        assert bankroll._get_peak_equity(mode="dry", base=1000.0) == 1042.0

    def test_live_effective_bankroll_resets_to_base_when_no_post_epoch_closed_pnl(
        self,
        monkeypatch,
    ):
        from v2 import bankroll

        conn = self._conn()
        conn.execute(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            (
                "closed",
                "live",
                "2026-05-20",
                "2026-05-20T12:00:00Z",
                "2026-05-20T12:00:00Z",
                "2026-05-20T11:00:00Z",
                -600.0,
            ),
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        monkeypatch.setattr(bankroll.config, "LIVE_BANKROLL_START", 2500.0)
        monkeypatch.setattr(
            bankroll.v2cfg,
            "V2_LIVE_BANKROLL_EPOCH_TS",
            "2026-05-21T04:00:00Z",
        )

        assert bankroll.effective_bankroll(compounding=True, mode="live") == 2500.0

    def test_live_drawdown_multiplier_uses_post_epoch_peak(self, monkeypatch):
        from v2 import bankroll

        conn = self._conn()
        conn.executemany(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            [
                (
                    "closed",
                    "live",
                    "2026-05-20",
                    "2026-05-20T12:00:00Z",
                    "2026-05-20T12:00:00Z",
                    "2026-05-20T11:00:00Z",
                    -600.0,
                ),
                (
                    "closed",
                    "live",
                    "2026-05-21",
                    "2026-05-21T05:00:00Z",
                    "2026-05-21T05:00:00Z",
                    "2026-05-21T04:30:00Z",
                    10.0,
                ),
            ],
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        monkeypatch.setattr(bankroll.config, "LIVE_BANKROLL_START", 2500.0)
        monkeypatch.setattr(bankroll.v2cfg, "V2_COMPOUNDING", True)
        monkeypatch.setattr(
            bankroll.v2cfg,
            "V2_LIVE_BANKROLL_EPOCH_TS",
            "2026-05-21T04:00:00Z",
        )

        assert bankroll.drawdown_multiplier(mode="live") == 1.0

    def test_live_invalid_epoch_raises_before_sizing(self, monkeypatch):
        from v2 import bankroll

        monkeypatch.setattr(
            bankroll.v2cfg,
            "V2_LIVE_BANKROLL_EPOCH_TS",
            "not-a-date",
        )

        with pytest.raises(ValueError, match="V2_LIVE_BANKROLL_EPOCH_TS"):
            bankroll._get_realized_pnl(mode="live")
        with pytest.raises(ValueError, match="V2_LIVE_BANKROLL_EPOCH_TS"):
            bankroll.effective_bankroll(compounding=True, mode="live")
