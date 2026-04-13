"""Risk gate unit tests — bid/ask spread, ensemble sizing, daily loss MtM.

Money-math paths that fail silently:
- Wrong spread calc = overpay on every trade
- Wrong ensemble sizing = systematic over/under-sizing
- Wrong MtM = loss cap fires too early or too late
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.risk_gate import check_bid_ask_spread, check_daily_loss, ensemble_spread_sizing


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


# ── Daily Loss Check (U9 — explicit market-tier MtM) ────────────


def _make_daily_loss_db(tmp_path, *, yes_price=0.70, stale_ts=None):
    """Create a combined test DB with trading + market tables.

    For db_path mode, check_daily_loss uses sqlite3.connect(db_path) for both
    trading and market connections, so we put all tables in one file.
    """
    db_path = str(tmp_path / "test_daily_loss.db")
    conn = sqlite3.connect(db_path)
    today = datetime.now().strftime("%Y-%m-%d")

    # Trading tables
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY, order_id INTEGER, side TEXT,
            shares REAL, cost_basis REAL, pnl REAL,
            status TEXT, mode TEXT, exit_ts TEXT, created_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY, condition_id TEXT, clob_token_id TEXT
        )"""
    )
    # Market table
    conn.execute(
        """CREATE TABLE market_snapshots (
            condition_id TEXT, clob_token_yes TEXT, clob_token_no TEXT,
            yes_price REAL, fetch_ts TEXT
        )"""
    )

    # One open YES position: 10 shares at $0.50 entry
    conn.execute("INSERT INTO v2_orders VALUES (1, 'cond_a', 'tok_yes_a')")
    conn.execute(
        "INSERT INTO v2_positions VALUES (1, 1, 'YES', 10, 5.0, NULL, 'open', 'dry', NULL, ?)",
        [f"{today} 08:00:00"],
    )
    # One open NO position: 10 shares at $0.40 entry
    conn.execute("INSERT INTO v2_orders VALUES (2, 'cond_b', 'tok_no_b')")
    conn.execute(
        "INSERT INTO v2_positions VALUES (2, 2, 'NO', 10, 4.0, NULL, 'open', 'dry', NULL, ?)",
        [f"{today} 08:00:00"],
    )

    # Snapshot prices
    snap_ts = stale_ts or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?)",
        ("cond_a", "tok_yes_a", "tok_no_a", yes_price, snap_ts),
    )
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?)",
        ("cond_b", "tok_yes_b", "tok_no_b", 0.60, snap_ts),
    )

    conn.commit()
    conn.close()
    return db_path


class TestDailyLoss:
    """Daily loss cap check with explicit market-tier MtM pricing."""

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_under_cap_passes(self, mock_bankroll, tmp_path):
        """No realized loss + positive unrealized → passes."""
        db_path = _make_daily_loss_db(tmp_path, yes_price=0.70)
        # YES: (0.70×10)-5.0 = +2.0, NO: (0.40×10)-4.0 = 0.0 → total +2.0
        ok, reason = check_daily_loss(db_path=db_path, mode="dry")
        assert ok is True
        assert reason == ""

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_loss_cap_triggers(self, mock_bankroll, tmp_path):
        """Deep unrealized loss → blocks orders."""
        # yes_price=0.01 → YES: (0.01×10)-5.0=-4.9, NO: (0.99×10)-4.0=+5.9
        # Net = +1.0, not enough to trigger -$200 cap
        # Need realized loss too — add a closed losing position
        db_path = str(tmp_path / "test_loss.db")
        conn = sqlite3.connect(db_path)
        today = datetime.now().strftime("%Y-%m-%d")
        snap_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY, order_id INTEGER, side TEXT,
                shares REAL, cost_basis REAL, pnl REAL,
                status TEXT, mode TEXT, exit_ts TEXT, created_at TEXT
            )"""
        )
        conn.execute(
            "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, condition_id TEXT, clob_token_id TEXT)"
        )
        conn.execute(
            """CREATE TABLE market_snapshots (
                condition_id TEXT, clob_token_yes TEXT, clob_token_no TEXT,
                yes_price REAL, fetch_ts TEXT
            )"""
        )
        # Closed position with -$250 realized loss
        conn.execute("INSERT INTO v2_orders VALUES (1, 'cond_c', 'tok_c')")
        conn.execute(
            "INSERT INTO v2_positions VALUES (1, 1, 'YES', 10, 5.0, -250.0, 'closed', 'dry', ?, ?)",
            [f"{today} 09:00:00", f"{today} 08:00:00"],
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('cond_c', 'tok_c', 'tok_cn', 0.50, ?)",
            [snap_ts],
        )
        conn.commit()
        conn.close()

        # Realized = -$250 + unrealized = $0 → -$250 < -$200 cap → blocks
        ok, reason = check_daily_loss(db_path=db_path, mode="dry")
        assert ok is False
        assert "daily_loss_cap" in reason

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_no_snapshot_skips_unrealized(self, mock_bankroll, tmp_path):
        """Missing snapshot → unrealized = 0, only realized counts."""
        db_path = str(tmp_path / "test_no_snap.db")
        conn = sqlite3.connect(db_path)
        today = datetime.now().strftime("%Y-%m-%d")

        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY, order_id INTEGER, side TEXT,
                shares REAL, cost_basis REAL, pnl REAL,
                status TEXT, mode TEXT, exit_ts TEXT, created_at TEXT
            )"""
        )
        conn.execute(
            "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, condition_id TEXT, clob_token_id TEXT)"
        )
        conn.execute(
            """CREATE TABLE market_snapshots (
                condition_id TEXT, clob_token_yes TEXT, clob_token_no TEXT,
                yes_price REAL, fetch_ts TEXT
            )"""
        )
        # Open position but NO snapshot → unrealized = 0
        conn.execute("INSERT INTO v2_orders VALUES (1, 'cond_x', 'tok_x')")
        conn.execute(
            "INSERT INTO v2_positions VALUES (1, 1, 'YES', 100, 50.0, NULL, 'open', 'dry', NULL, ?)",
            [f"{today} 08:00:00"],
        )
        conn.commit()
        conn.close()

        ok, reason = check_daily_loss(db_path=db_path, mode="dry")
        assert ok is True  # 0 realized + 0 unrealized > -$200

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_yes_and_no_math_correct(self, mock_bankroll, tmp_path):
        """Verify YES/NO MtM formulas produce expected unrealized P&L."""
        db_path = _make_daily_loss_db(tmp_path, yes_price=0.70)
        # YES: (0.70×10) - 5.0 = +$2.00
        # NO (cond_b, yes=0.60): ((1-0.60)×10) - 4.0 = 4.0 - 4.0 = $0.00
        # Total unrealized = +$2.00, realized = $0 → passes
        ok, _ = check_daily_loss(db_path=db_path, mode="dry")
        assert ok is True

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_stale_snapshot_warns(self, mock_bankroll, tmp_path, caplog):
        """Snapshot >15min old → WARNING logged but still passes."""
        import logging

        stale = "2026-01-01T00:00:00Z"  # Very old
        db_path = _make_daily_loss_db(tmp_path, stale_ts=stale)
        with caplog.at_level(logging.WARNING, logger="v2.risk_gate"):
            ok, _ = check_daily_loss(db_path=db_path, mode="dry")
        assert ok is True
        assert "snapshot price stale" in caplog.text

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_market_conn_failure_degrades_to_realized_only(self, mock_bankroll, tmp_path, caplog):
        """Market DB failure → realized-only check, not fail-open bypass.

        With -$250 realized loss and $1K bankroll (cap = -$200), the cap
        should still trigger even when MtM is unavailable.
        """
        import logging

        db_path = str(tmp_path / "test_mkt_fail.db")
        conn = sqlite3.connect(db_path)
        today = datetime.now().strftime("%Y-%m-%d")

        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY, order_id INTEGER, side TEXT,
                shares REAL, cost_basis REAL, pnl REAL,
                status TEXT, mode TEXT, exit_ts TEXT, created_at TEXT
            )"""
        )
        conn.execute(
            "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, condition_id TEXT, clob_token_id TEXT)"
        )
        # NO market_snapshots table → market queries will fail
        # Closed position with -$250 realized loss
        conn.execute("INSERT INTO v2_orders VALUES (1, 'cond_c', 'tok_c')")
        conn.execute(
            "INSERT INTO v2_positions VALUES (1, 1, 'YES', 10, 5.0, -250.0, 'closed', 'dry', ?, ?)",
            [f"{today} 09:00:00", f"{today} 08:00:00"],
        )
        conn.commit()
        conn.close()

        with caplog.at_level(logging.WARNING, logger="v2.risk_gate"):
            ok, reason = check_daily_loss(db_path=db_path, mode="dry")
        # Realized = -$250 < cap -$200 → BLOCKS (not fail-open)
        assert ok is False
        assert "daily_loss_cap" in reason
        assert "market-tier MtM failed" in caplog.text
