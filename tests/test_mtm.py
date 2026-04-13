"""Unit tests for v2/mtm.py — canonical MtM pricing helper.

Tests: snapshot hit, snapshot miss, connection failure, YES math, NO math.
"""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.mtm import compute_unrealized, get_snapshot_price

# ── Fixtures ─────────────────────────────────────────────────────


def _make_market_db(tmp_path):
    """Create a minimal market_snapshots table with test data."""
    db_path = str(tmp_path / "market_test.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE market_snapshots (
            condition_id TEXT,
            clob_token_yes TEXT,
            clob_token_no TEXT,
            yes_price REAL,
            fetch_ts TEXT
        )"""
    )
    # Two snapshots for same market — different timestamps
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?)",
        ("cond_abc", "tok_yes_1", "tok_no_1", 0.65, "2026-04-13T10:00:00Z"),
    )
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?)",
        ("cond_abc", "tok_yes_1", "tok_no_1", 0.70, "2026-04-13T12:00:00Z"),
    )
    # Different market
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?)",
        ("cond_xyz", "tok_yes_2", "tok_no_2", 0.30, "2026-04-13T11:00:00Z"),
    )
    conn.commit()
    return conn


# ── get_snapshot_price tests ─────────────────────────────────────


class TestGetSnapshotPrice:
    def test_hit_returns_latest_price(self, tmp_path):
        """Fetches latest yes_price by fetch_ts DESC."""
        conn = _make_market_db(tmp_path)
        price = get_snapshot_price("cond_abc", "tok_yes_1", conn=conn)
        assert price == 0.70  # Latest snapshot (12:00, not 10:00)
        conn.close()

    def test_hit_via_no_token(self, tmp_path):
        """Matches on clob_token_no column too."""
        conn = _make_market_db(tmp_path)
        price = get_snapshot_price("cond_abc", "tok_no_1", conn=conn)
        assert price == 0.70
        conn.close()

    def test_miss_returns_none(self, tmp_path):
        """Unknown condition_id → None."""
        conn = _make_market_db(tmp_path)
        price = get_snapshot_price("cond_unknown", "tok_yes_1", conn=conn)
        assert price is None
        conn.close()

    def test_empty_inputs_returns_none(self):
        """Empty condition_id or token_id → None without DB hit."""
        assert get_snapshot_price("", "tok", conn=None) is None
        assert get_snapshot_price("cond", "", conn=None) is None
        assert get_snapshot_price(None, None, conn=None) is None

    def test_connection_failure_returns_none(self, tmp_path):
        """Closed connection → None (warning logged, no crash)."""
        conn = _make_market_db(tmp_path)
        conn.close()  # Force failure
        price = get_snapshot_price("cond_abc", "tok_yes_1", conn=conn)
        assert price is None


# ── compute_unrealized tests ─────────────────────────────────────


class TestComputeUnrealized:
    def test_yes_profit(self):
        """YES: bought 10 shares at $0.50, now at $0.70 → +$2.00."""
        pnl = compute_unrealized("YES", shares=10, cost_basis=5.0, yes_price=0.70)
        assert abs(pnl - 2.0) < 0.001

    def test_yes_loss(self):
        """YES: bought 10 shares at $0.50, now at $0.30 → -$2.00."""
        pnl = compute_unrealized("YES", shares=10, cost_basis=5.0, yes_price=0.30)
        assert abs(pnl - (-2.0)) < 0.001

    def test_no_profit(self):
        """NO: bought 10 shares at $0.40, now yes=0.70 → NO worth 0.30 → 3.0-4.0 = -$1.00."""
        pnl = compute_unrealized("NO", shares=10, cost_basis=4.0, yes_price=0.70)
        assert abs(pnl - (-1.0)) < 0.001

    def test_no_breakeven(self):
        """NO: bought 10 shares at $0.40, now yes=0.60 → NO worth 0.40 → 4.0-4.0 = $0."""
        pnl = compute_unrealized("NO", shares=10, cost_basis=4.0, yes_price=0.60)
        assert abs(pnl) < 0.001

    def test_no_winning(self):
        """NO: bought 10 shares at $0.40, now yes=0.20 → NO worth 0.80 → 8.0-4.0 = +$4.00."""
        pnl = compute_unrealized("NO", shares=10, cost_basis=4.0, yes_price=0.20)
        assert abs(pnl - 4.0) < 0.001
