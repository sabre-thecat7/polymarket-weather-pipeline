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

import v2.risk_gate as risk_gate
from v2.risk_gate import RiskGate, check_bid_ask_spread, check_daily_loss, ensemble_spread_sizing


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
    """Daily loss cap is disabled while collecting clean live data."""

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_disabled_cap_allows_under_cap_fixture(self, mock_bankroll, tmp_path):
        db_path = _make_daily_loss_db(tmp_path, yes_price=0.70)

        ok, reason = check_daily_loss(db_path=db_path, mode="dry")

        assert ok is True
        assert reason == "daily_loss_cap_disabled"

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_disabled_cap_allows_even_when_old_cap_would_trigger(self, mock_bankroll, tmp_path):
        db_path = str(tmp_path / "test_loss.db")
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
            "INSERT INTO v2_positions VALUES (1, 1, 'YES', 10, 5.0, -250.0, 'closed', 'dry', ?, ?)",
            [f"{today} 09:00:00", f"{today} 08:00:00"],
        )
        conn.commit()
        conn.close()

        ok, reason = check_daily_loss(db_path=db_path, mode="dry")

        assert ok is True
        assert reason == "daily_loss_cap_disabled"

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_disabled_cap_does_not_require_market_snapshots(self, mock_bankroll, tmp_path):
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
        conn.execute("INSERT INTO v2_orders VALUES (1, 'cond_x', 'tok_x')")
        conn.execute(
            "INSERT INTO v2_positions VALUES (1, 1, 'YES', 100, 50.0, NULL, 'open', 'dry', NULL, ?)",
            [f"{today} 08:00:00"],
        )
        conn.commit()
        conn.close()

        ok, reason = check_daily_loss(db_path=db_path, mode="dry")

        assert ok is True
        assert reason == "daily_loss_cap_disabled"

    @patch("v2.bankroll.effective_bankroll", return_value=1000.0)
    def test_disabled_cap_does_not_evaluate_yes_no_mtm(self, mock_bankroll, tmp_path):
        db_path = _make_daily_loss_db(tmp_path, yes_price=0.70)

        ok, reason = check_daily_loss(db_path=db_path, mode="dry")

        assert ok is True
        assert reason == "daily_loss_cap_disabled"

    def test_disabled_cap_does_not_reset_fail_open_counter(self):
        risk_gate._fail_open_count = 4

        ok, reason = check_daily_loss(mode="dry")

        assert ok is True
        assert reason == "daily_loss_cap_disabled"
        assert risk_gate._fail_open_count == 4

    def test_disabled_cap_does_not_mask_repeated_max_position_fail_open(self, tmp_path):
        db_path = str(tmp_path / "empty.db")
        sqlite3.connect(db_path).close()
        risk_gate._fail_open_count = 0

        for _ in range(6):
            ok, reason = check_daily_loss(mode="dry")
            assert ok is True
            assert reason == "daily_loss_cap_disabled"
            ok, reason = risk_gate.check_max_positions(db_path=db_path, mode="dry")
            assert ok is True
            assert reason == ""

        assert risk_gate._fail_open_count == 6

    def test_successful_max_positions_read_resets_fail_open_counter(self, tmp_path):
        db_path = str(tmp_path / "positions.db")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE v2_positions (status TEXT, mode TEXT)")
        conn.execute("INSERT INTO v2_positions VALUES ('open', 'dry')")
        conn.commit()
        conn.close()
        risk_gate._fail_open_count = 4

        ok, reason = risk_gate.check_max_positions(db_path=db_path, mode="dry")

        assert ok is True
        assert reason == ""
        assert risk_gate._fail_open_count == 0

    def test_risk_gate_pipeline_does_not_count_daily_loss_reject_when_disabled(self, monkeypatch):
        gate = RiskGate(mode="live")
        monkeypatch.setattr(
            "v2.risk_gate.check_daily_loss",
            lambda mode="live": (True, "daily_loss_cap_disabled"),
        )
        monkeypatch.setattr("v2.risk_gate.check_max_positions", lambda mode="live": (True, ""))
        monkeypatch.setattr(
            "v2.risk_gate.check_bid_ask_spread",
            lambda bid, ask, entry_price: (True, "", 1.0),
        )
        monkeypatch.setattr("v2.risk_gate.check_stale_data", lambda data_ts: (True, ""))

        ok, reason, multiplier = gate.check(
            signal={"city": "NYC", "price": 0.10},
            bid=0.09,
            ask=0.11,
            data_ts="2026-05-22T12:00:00+00:00",
        )

        assert ok is True
        assert reason == ""
        assert multiplier == 1.0
        assert gate._cycle_stats["daily_loss_cap"] == 0
