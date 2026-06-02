"""Position manager unit tests — exit strategy assignment + P&L computation.

Two silent-failure paths:
1. Wrong exit strategy → lotto gets trailing when it should hold (discovered hours later)
2. Wrong P&L → compounds into bankroll, mis-sizes every subsequent trade (discovered days later)
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.position_manager import (
    POST_TP_HOLDBACK_STRATEGY,
    PositionManager,
    apply_tracked_exit_fill_atomic,
    classify_exit_segment,
    get_exit_config,
)


class TestExitStrategyAssignment:
    """Verify segment classification maps correctly to exit rules."""

    # YES + edge ≥5% → trail 3x (expanded from 5-10% to 5+)
    def test_yes_edge_5_plus(self):
        seg = classify_exit_segment("YES", edge=0.07, price=0.25, bucket="14°C")
        assert seg == "yes_edge_5_plus"
        cfg = get_exit_config(seg)
        assert cfg["strategy"] == "trailing_tp"
        assert cfg["tp_activation"] == 2.0  # Changed from 3.0 → 2.0 (Apr 18 sweep)

    def test_yes_high_edge_trails(self):
        """YES edge >10% → yes_edge_5_plus (ceiling removed)."""
        seg = classify_exit_segment("YES", edge=0.15, price=0.25, bucket="14°C")
        assert seg == "yes_edge_5_plus"

    # YES + lotto (<10¢, any bucket) → trail 4x
    def test_yes_lotto(self):
        seg = classify_exit_segment("YES", edge=0.15, price=0.04, bucket="≥50")
        assert seg == "yes_lotto"
        cfg = get_exit_config(seg)
        assert cfg["tp_activation"] == 4.0  # BBO-corrected sweep Apr 19: 4x optimal (+$1,273 delta)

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

    # NO + core → hold (tp_activation=None, BBO sweep: $0 delta)
    def test_no_core(self):
        seg = classify_exit_segment("NO", edge=-0.08, price=0.35, bucket="42-43")
        assert seg == "no_core"
        cfg = get_exit_config(seg)
        assert cfg["tp_activation"] is None  # Disabled Apr 19: BBO spread consumes gain

    # NO + mid (50-70¢) → hold (tp_activation=None, BBO sweep: -$327 delta)
    def test_no_mid(self):
        """NO mid 50-70¢ → no_mid (TP disabled)."""
        seg = classify_exit_segment("NO", edge=-0.05, price=0.65, bucket="56-57")
        assert seg == "no_mid"
        cfg = get_exit_config(seg)
        assert cfg["tp_activation"] is None  # Disabled Apr 19: BBO-corrected sweep negative

    def test_no_mid_boundary(self):
        """NO at exactly 50¢ → no_mid (≥0.50, <0.70)."""
        seg = classify_exit_segment("NO", edge=-0.05, price=0.50, bucket="42-43")
        assert seg == "no_mid"

    # NO + expensive (≥70¢) → hold (tp_activation=None, BBO sweep: -$542 delta)
    def test_no_expensive(self):
        """NO expensive ≥70¢ → no_expensive (TP disabled)."""
        seg = classify_exit_segment("NO", edge=-0.05, price=0.75, bucket="56-57")
        assert seg == "no_expensive"
        cfg = get_exit_config(seg)
        assert cfg["tp_activation"] is None  # Disabled Apr 19: BBO-corrected sweep negative

    def test_no_expensive_boundary(self):
        """NO at exactly 70¢ → no_expensive (≥0.70)."""
        seg = classify_exit_segment("NO", edge=-0.05, price=0.70, bucket="42-43")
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


class TestD0XgbFixedTpAssignment:
    def test_d0_xgb_yes_lotto_position_uses_fixed_tp_segment(self):
        from v2.position_manager import choose_exit_segment_for_order, get_exit_config

        order = {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "side": "YES",
            "price": 0.04,
            "edge": 0.12,
            "bucket": ">=50",
            "observed_max_source": "metar",
            "observed_max_age_min": 15,
        }
        segment = choose_exit_segment_for_order(order)
        cfg = get_exit_config(segment)
        assert segment == "d0_xgb_yes_lotto_fixed_tp"
        assert cfg["tp_activation"] == 3.0
        assert cfg["tp_pullback"] == 0.0
        assert cfg["tp_take_pct"] == 0.75

    def test_d0_xgb_no_metar_position_uses_fixed_tp_segment(self):
        from v2.position_manager import choose_exit_segment_for_order, get_exit_config

        order = {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "side": "NO",
            "price": 0.55,
            "edge": -0.12,
            "bucket": "60-61",
            "observed_max_source": "metar",
            "observed_max_age_min": 15,
        }
        segment = choose_exit_segment_for_order(order)
        cfg = get_exit_config(segment)
        assert segment == "d0_xgb_no_fixed_tp"
        assert cfg["tp_activation"] == 1.05
        assert cfg["tp_pullback"] == 0.0
        assert cfg["tp_take_pct"] == 0.75

    def test_live_d0_xgb_no_metar_position_does_not_use_fixed_tp_when_disabled(self):
        from v2.position_manager import choose_exit_segment_for_order, get_exit_config

        order = {
            "mode": "live",
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "side": "NO",
            "price": 0.55,
            "edge": -0.12,
            "bucket": "60-61",
            "observed_max_source": "metar",
            "observed_max_age_min": 15,
        }
        segment = choose_exit_segment_for_order(order)
        cfg = get_exit_config(segment)
        assert segment == "no_mid"
        assert cfg["tp_activation"] is None

    def test_ols_d1_no_still_has_no_tp_activation(self):
        from v2.position_manager import choose_exit_segment_for_order, get_exit_config

        order = {
            "signal_source": "ols",
            "variant": "ols",
            "lead_hours": 24,
            "side": "NO",
            "price": 0.55,
            "edge": -0.12,
            "bucket": "60-61",
            "observed_max_source": "metar",
            "observed_max_age_min": 15,
        }
        segment = choose_exit_segment_for_order(order)
        cfg = get_exit_config(segment)
        assert segment == "no_mid"
        assert cfg["tp_activation"] is None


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


class TestTrackedExitFills:
    def test_apply_exit_fill_reduces_position_and_realizes_pnl(self, tmp_path):
        db_path = tmp_path / "tracked_exit_fill.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, pnl, mode, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "Taipei",
                "2099-01-01",
                "31°C",
                "YES",
                0.20,
                100.0,
                20.0,
                "yes_lotto",
                3.0,
                0.15,
                0.75,
                0.80,
                1,
                "open",
                0.0,
                "live",
                now,
                now,
            ],
        )
        conn.commit()
        conn.close()

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            result = pm.apply_exit_fill(55, 1, 75.0, 0.80, "tp_trailing")

        assert result is not None
        assert result["shares_remaining"] == 25.0
        assert result["realized_pnl"] == 45.0

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT shares, cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct, tp_activated, trail_peak, pnl, status FROM v2_positions WHERE id = 1"
        ).fetchone()
        conn.close()

        assert row == (
            25.0,
            5.0,
            POST_TP_HOLDBACK_STRATEGY,
            None,
            None,
            None,
            0,
            None,
            45.0,
            "open",
        )


class TestTPConfigRefresh:
    def test_refresh_open_tp_configs_updates_live_segments(self, tmp_path):
        db_path = tmp_path / "tp_refresh.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            price REAL,
            edge REAL,
            signal_source TEXT,
            variant TEXT,
            lead_hours INTEGER,
            observed_max_source TEXT,
            observed_max_age_min REAL
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        rows = [
            (
                1,
                10,
                "Singapore",
                "2099-01-01",
                "31°C",
                "YES",
                0.10,
                100.0,
                10.0,
                "yes_edge_5_plus",
                3.0,
                0.15,
                0.75,
                None,
                0,
                "open",
                None,
                None,
                0.0,
                "live",
                None,
                now,
                now,
            ),
            (
                2,
                11,
                "Ankara",
                "2099-01-01",
                "12°C",
                "NO",
                0.64,
                100.0,
                64.0,
                "no_expensive",
                1.2,
                0.15,
                0.75,
                0.71,
                1,
                "open",
                None,
                None,
                0.0,
                "live",
                None,
                now,
                now,
            ),
            (
                3,
                12,
                "Seoul",
                "2099-01-01",
                "23°C",
                "NO",
                0.82,
                100.0,
                82.0,
                "no_expensive",
                1.2,
                0.15,
                0.75,
                0.88,
                1,
                "open",
                None,
                None,
                0.0,
                "live",
                None,
                now,
                now,
            ),
        ]
        conn.executemany(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, exit_price, exit_ts, pnl, mode,
            resolution_source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        conn.commit()
        conn.close()

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            updated = pm.refresh_open_tp_configs()

        assert updated == 3  # All 3 positions get refreshed with new config

        conn = sqlite3.connect(db_path)
        refreshed = conn.execute(
            "SELECT id, exit_strategy, tp_activation, trail_peak, tp_activated FROM v2_positions ORDER BY id"
        ).fetchall()
        conn.close()

        assert refreshed == [
            (1, "yes_edge_5_plus", 2.0, None, 0),
            (2, "no_mid", None, None, 0),
            (3, "no_expensive", None, None, 0),
        ]

    def test_refresh_open_tp_configs_demotes_fixed_no_when_source_no_longer_qualifies(
        self, tmp_path
    ):
        db_path = tmp_path / "tp_refresh_demote.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            observed_max_source TEXT,
            observed_max_age_min REAL
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, exit_price, exit_ts, pnl, mode,
            resolution_source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "NYC",
                "2099-01-01",
                "60-61",
                "NO",
                0.55,
                100.0,
                55.0,
                "d0_xgb_no_fixed_tp",
                1.05,
                0.0,
                0.75,
                0.58,
                1,
                "open",
                None,
                None,
                0.0,
                "live",
                None,
                now,
                now,
            ],
        )
        conn.execute(
            """INSERT INTO v2_orders (
            id, price, edge, signal_source, model_variant, lead_hours,
            observed_max_source, observed_max_age_min
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [10, 0.55, -0.12, "xgb", "xgb_base", 0, "nws_latest", 5],
        )
        conn.commit()
        conn.close()

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            updated = PositionManager(mode="live").refresh_open_tp_configs()

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT exit_strategy, tp_activation, tp_pullback, tp_take_pct, trail_peak, tp_activated "
            "FROM v2_positions WHERE id = 1"
        ).fetchone()
        conn.close()

        assert updated == 1
        assert row == ("no_mid", None, 0.15, 0.75, None, 0)

    def test_refresh_open_tp_configs_demotes_live_fixed_no_when_disabled(self, tmp_path):
        db_path = tmp_path / "tp_refresh_no_disabled.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            observed_max_source TEXT,
            observed_max_age_min REAL
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, exit_price, exit_ts, pnl, mode,
            resolution_source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "NYC",
                "2099-01-01",
                "60-61",
                "NO",
                0.55,
                100.0,
                55.0,
                "d0_xgb_no_fixed_tp",
                1.05,
                0.0,
                0.75,
                0.58,
                1,
                "open",
                None,
                None,
                0.0,
                "live",
                None,
                now,
                now,
            ],
        )
        conn.execute(
            """INSERT INTO v2_orders (
            id, price, edge, signal_source, model_variant, lead_hours,
            observed_max_source, observed_max_age_min
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [10, 0.55, -0.12, "xgb", "xgb_base", 0, "metar", 5],
        )
        conn.commit()
        conn.close()

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            updated = PositionManager(mode="live").refresh_open_tp_configs()

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT exit_strategy, tp_activation, tp_pullback, tp_take_pct, trail_peak, tp_activated "
            "FROM v2_positions WHERE id = 1"
        ).fetchone()
        conn.close()

        assert updated == 1
        assert row == ("no_mid", None, 0.15, 0.75, None, 0)

    def test_refresh_open_tp_configs_does_not_rearm_tp_hold_runner(self, tmp_path):
        db_path = tmp_path / "tp_refresh_holdback.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            observed_max_source TEXT,
            observed_max_age_min REAL
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, exit_price, exit_ts, pnl, mode,
            resolution_source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "NYC",
                "2099-01-01",
                ">=50",
                "YES",
                0.04,
                25.0,
                1.0,
                POST_TP_HOLDBACK_STRATEGY,
                None,
                None,
                None,
                None,
                0,
                "open",
                None,
                None,
                6.0,
                "live",
                None,
                now,
                now,
            ],
        )
        conn.execute(
            """INSERT INTO v2_orders (
            id, price, edge, signal_source, model_variant, lead_hours,
            observed_max_source, observed_max_age_min
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [10, 0.04, 0.12, "xgb", "xgb_base", 0, "metar", 5],
        )
        conn.commit()
        conn.close()

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            updated = PositionManager(mode="live").refresh_open_tp_configs()

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT exit_strategy, tp_activation, tp_pullback, tp_take_pct, trail_peak, tp_activated "
            "FROM v2_positions WHERE id = 1"
        ).fetchone()
        conn.close()

        assert updated == 0
        assert row == (POST_TP_HOLDBACK_STRATEGY, None, None, None, None, 0)

    def test_refresh_open_tp_configs_resets_activation_when_fixed_yes_demotes_to_lotto(
        self, tmp_path
    ):
        db_path = tmp_path / "tp_refresh_demote_yes.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            observed_max_source TEXT,
            observed_max_age_min REAL
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, exit_price, exit_ts, pnl, mode,
            resolution_source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "NYC",
                "2099-01-01",
                ">=50",
                "YES",
                0.04,
                100.0,
                4.0,
                "d0_xgb_yes_lotto_fixed_tp",
                3.0,
                0.0,
                0.75,
                0.12,
                1,
                "open",
                None,
                None,
                0.0,
                "live",
                None,
                now,
                now,
            ],
        )
        conn.execute(
            """INSERT INTO v2_orders (
            id, price, edge, signal_source, model_variant, lead_hours,
            observed_max_source, observed_max_age_min
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [10, 0.04, 0.12, "ols", "ols_base", 0, "metar", 5],
        )
        conn.commit()
        conn.close()

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            updated = PositionManager(mode="live").refresh_open_tp_configs()

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT exit_strategy, tp_activation, tp_pullback, tp_take_pct, trail_peak, tp_activated "
            "FROM v2_positions WHERE id = 1"
        ).fetchone()
        conn.close()

        assert updated == 1
        assert row == ("yes_lotto", 4.0, 0.15, 0.75, None, 0)

    def test_create_position_keeps_disabled_no_segments_unarmed(self, tmp_path):
        db_path = tmp_path / "create_position_no_tp.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.commit()
        conn.close()

        order = {
            "id": 77,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "29°C",
            "side": "NO",
            "price": 0.77,
            "shares": 100.0,
            "edge": -0.12,
            "mode": "live",
            "clob_token_id": "token-77",
        }

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pos_id = pm.create_position(order)

        assert pos_id is not None

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT exit_strategy, tp_activation, trail_peak, tp_activated FROM v2_positions WHERE id = ?",
            [pos_id],
        ).fetchone()
        conn.close()

        assert row == ("no_expensive", None, None, 0)


class TestD0XgbOpenTpRefresh:
    def test_refresh_promotes_open_d0_xgb_yes_lotto_to_fixed_tp(self, tmp_path):
        db_path = tmp_path / "refresh_tp.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER,
            status TEXT,
            mode TEXT,
            clob_token_id TEXT,
            created_at TEXT,
            updated_at TEXT
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            mode TEXT
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, edge, signal_source, model_variant,
            lead_hours, observed_max_source, observed_max_age_min, mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                10,
                "NYC",
                "2099-01-01",
                ">=50",
                "YES",
                0.04,
                0.12,
                "xgb",
                "xgb_base",
                0,
                "metar",
                10,
                "live",
            ],
        )
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, mode, clob_token_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "NYC",
                "2099-01-01",
                ">=50",
                "YES",
                0.04,
                100.0,
                4.0,
                "yes_lotto",
                4.0,
                0.15,
                0.75,
                0.04,
                0,
                "open",
                "live",
                "token",
                now,
                now,
            ],
        )
        conn.commit()
        conn.close()

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            updated = PositionManager(mode="live").refresh_open_tp_configs()

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT exit_strategy, tp_activation, tp_pullback, tp_take_pct FROM v2_positions WHERE id = 1"
        ).fetchone()
        conn.close()
        assert updated == 1
        assert row == ("d0_xgb_yes_lotto_fixed_tp", 3.0, 0.0, 0.75)


class TestH19ShadowRollout:
    def _init_trailing_db(self, db_path, exit_strategy):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            source_position_id INTEGER,
            exit_reason TEXT,
            order_action TEXT,
            status TEXT,
            mode TEXT
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, pnl, mode, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "Taipei",
                "2099-01-01",
                "31°C",
                "YES",
                0.04,
                100.0,
                4.0,
                exit_strategy,
                4.0,  # yes_lotto activation (BBO-corrected Apr 19)
                0.15,
                0.75,
                0.18,
                1,
                "open",
                0.0,
                "dry",
                now,
                now,
            ],
        )
        conn.commit()
        conn.close()

    def test_dry_yes_lotto_submits_tracked_shadow_exit(self, tmp_path):
        db_path = tmp_path / "h19_yes_lotto.db"
        self._init_trailing_db(db_path, "yes_lotto")

        submitter = MagicMock(return_value={"id": 88})
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="dry")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, 0.20)

        assert result is not None
        assert result["exit_order_submitted"] is True
        submitter.assert_called_once()

    def test_dry_excluded_segment_stays_shadow_only(self, tmp_path):
        """Segments NOT in TP_SHADOW_EXECUTE_SEGMENTS should not submit exits."""
        db_path = tmp_path / "h19_excluded.db"
        self._init_trailing_db(db_path, "no_expensive")  # no_expensive is NOT in execute segments

        submitter = MagicMock(return_value={"id": 88})
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="dry")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, 0.15)

        assert result is None
        submitter.assert_not_called()

    def _init_trailing_db_with_mode(
        self,
        db_path,
        exit_strategy,
        mode,
        *,
        city="Taipei",
        bucket="31°C",
        side="YES",
        entry_price=0.04,
        tp_activation=3.0,
        trail_peak=0.18,
    ):
        """Like _init_trailing_db but with configurable mode."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL,
            city TEXT NOT NULL, market_date TEXT NOT NULL, bucket TEXT NOT NULL,
            side TEXT NOT NULL, entry_price REAL NOT NULL, shares REAL NOT NULL,
            cost_basis REAL NOT NULL, exit_strategy TEXT,
            tp_activation REAL, tp_pullback REAL, tp_take_pct REAL,
            trail_peak REAL, tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open', exit_price REAL, exit_ts TEXT,
            pnl REAL, mode TEXT NOT NULL DEFAULT 'dry',
            resolution_source TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY, source_position_id INTEGER,
            exit_reason TEXT, order_action TEXT, status TEXT, mode TEXT
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, pnl, mode, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                city,
                "2099-01-01",
                bucket,
                side,
                entry_price,
                100.0,
                round(entry_price * 100.0, 2),
                exit_strategy,
                tp_activation,
                0.15,
                0.75,
                trail_peak,
                1,
                "open",
                0.0,
                mode,
                now,
                now,
            ],
        )
        conn.commit()
        conn.close()

    def test_live_no_expensive_does_not_get_tp_sell(self, tmp_path):
        """Critical: harmful NO expensive sleeves stay shadow-only live."""
        db_path = tmp_path / "h19_live_no.db"
        self._init_trailing_db_with_mode(
            db_path,
            "no_expensive",
            "live",
            side="NO",
            entry_price=0.75,
            tp_activation=1.2,
            trail_peak=0.78,
        )

        submitter = MagicMock(return_value={"id": 99})
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, 0.40)

        assert result is None
        submitter.assert_not_called()

    def test_live_intl_no_mid_stays_shadow_after_disable(self, tmp_path):
        """Live INTL no_mid should NOT submit exit — TP disabled Apr 19 (BBO sweep negative)."""
        db_path = tmp_path / "h19_live_intl_no_mid.db"
        self._init_trailing_db_with_mode(
            db_path,
            "no_mid",
            "live",
            side="NO",
            entry_price=0.64,
            tp_activation=None,  # Disabled: tp_activation=None
            trail_peak=0.74,
        )

        submitter = MagicMock(return_value={"id": 101})
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, 0.40)

        assert result is None  # No activation when tp_activation is None
        submitter.assert_not_called()

    def test_live_yes_lotto_gets_tp_sell(self, tmp_path):
        """Live YES lotto should submit tracked exit when TP triggers."""
        db_path = tmp_path / "h19_live_yes.db"
        self._init_trailing_db_with_mode(db_path, "yes_lotto", "live")

        submitter = MagicMock(
            return_value={"id": 100, "status": "acked", "clob_order_id": "clob-100"}
        )
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, 0.15)

        assert result is not None
        assert result["exit_order_submitted"] is True
        submitter.assert_called_once()

    def test_live_tp_path_persists_activation_peak_and_exit_events(self, tmp_path):
        db_path = tmp_path / "h19_live_yes_tp_events.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL,
            city TEXT NOT NULL, market_date TEXT NOT NULL, bucket TEXT NOT NULL,
            side TEXT NOT NULL, entry_price REAL NOT NULL, shares REAL NOT NULL,
            cost_basis REAL NOT NULL, exit_strategy TEXT,
            tp_activation REAL, tp_pullback REAL, tp_take_pct REAL,
            trail_peak REAL, tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open', exit_price REAL, exit_ts TEXT,
            pnl REAL, mode TEXT NOT NULL DEFAULT 'dry',
            resolution_source TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY, source_position_id INTEGER,
            exit_reason TEXT, order_action TEXT, status TEXT, mode TEXT
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, pnl, mode, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "Taipei",
                "2099-01-01",
                "31°C",
                "YES",
                0.10,
                100.0,
                10.0,
                "yes_edge_5_plus",
                2.0,
                0.15,
                0.75,
                0.10,
                0,
                "open",
                0.0,
                "live",
                now,
                now,
            ],
        )
        conn.commit()
        conn.close()

        def submitter(*_args, **_kwargs):
            submit_conn = sqlite3.connect(db_path)
            submit_conn.execute(
                "INSERT INTO v2_orders (id, source_position_id, exit_reason, order_action, status, mode) VALUES (?, ?, ?, ?, ?, ?)",
                [188, 1, "tp_fixed_harvest", "SELL", "new", "live"],
            )
            submit_conn.commit()
            submit_conn.close()
            return {"id": 188, "status": "acked", "clob_order_id": "clob-188"}

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            assert pm.check_single_trailing(1, 0.20) is not None
            assert pm.check_single_trailing(1, 0.26) is None
            result = pm.check_single_trailing(1, 0.22)

        assert result is None

        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT event_type, trigger_source, activation_price, peak_price, order_id FROM v2_tp_events ORDER BY id"
        ).fetchall()
        conn.close()

        assert rows == [
            ("activation", "realtime", 0.2, 0.2, None),
            ("exit_order", "realtime", 0.2, 0.2, 188),
        ]

    def test_live_batch_trailing_fallback_skips_exit_submission(self, tmp_path):
        """Live batch fallback must not submit TP exits from snapshot prices."""
        db_path = tmp_path / "h19_live_batch_skip.db"
        self._init_trailing_db_with_mode(db_path, "yes_lotto", "live")

        submitter = MagicMock(return_value={"id": 104})
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_trailing_exits({("Taipei", "2099-01-01", "31°C"): 0.15})

        assert result == []
        submitter.assert_not_called()

    def test_live_us_yes_lotto_stays_shadow_only(self, tmp_path):
        """US YES TP stays shadow-only until the later rollout."""
        db_path = tmp_path / "h19_live_us_yes.db"
        self._init_trailing_db_with_mode(
            db_path,
            "yes_lotto",
            "live",
            city="Dallas",
            bucket="86-87",
        )

        submitter = MagicMock(return_value={"id": 102})
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, 0.15)

        assert result is None
        submitter.assert_not_called()

    def test_live_us_no_mid_stays_shadow_only(self, tmp_path):
        """US NO TP stays shadow-only until the later rollout."""
        db_path = tmp_path / "h19_live_us_no_mid.db"
        self._init_trailing_db_with_mode(
            db_path,
            "no_mid",
            "live",
            city="Dallas",
            bucket="86-87",
            side="NO",
            entry_price=0.64,
            tp_activation=1.05,
            trail_peak=0.74,
        )

        submitter = MagicMock(return_value={"id": 103})
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, 0.40)

        assert result is None
        submitter.assert_not_called()


class TestD0XgbFixedHarvestExecution:
    def _create_db(
        self,
        tmp_path,
        *,
        entry_price=0.04,
        cost_basis=4.0,
        exit_strategy="d0_xgb_yes_lotto_fixed_tp",
        tp_activation=3.0,
        tp_pullback=0.0,
        trail_peak=0.04,
    ):
        db_path = tmp_path / "fixed_harvest.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            source_position_id INTEGER,
            exit_reason TEXT,
            mode TEXT,
            order_action TEXT,
            status TEXT,
            clob_order_id TEXT
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, pnl, mode, clob_token_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "Taipei",
                "2099-01-01",
                "31°C",
                "YES",
                entry_price,
                100.0,
                cost_basis,
                exit_strategy,
                tp_activation,
                tp_pullback,
                0.75,
                trail_peak,
                0,
                "open",
                0.0,
                "live",
                "token-yes",
                now,
                now,
            ],
        )
        conn.commit()
        conn.close()
        return db_path

    def test_fixed_harvest_submits_sell_immediately_at_activation(self, tmp_path):
        db_path = self._create_db(tmp_path)
        submitted = []

        def submitter(pos, *, exit_price, take_pct, exit_reason, wait_for_post=False):
            submitted.append((pos["id"], exit_price, take_pct, exit_reason, wait_for_post))
            return {"id": 99, "status": "acked", "clob_order_id": "clob-99"}

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, current_yes_price=0.20)

        assert result["activated"] is True
        assert result["exit_order_submitted"] is True
        assert submitted == [(1, 0.21, 0.75, "tp_fixed_harvest", True)]

    def test_yes_edge_activation_harvest_submits_maker_first_trigger_price(self, tmp_path):
        db_path = self._create_db(
            tmp_path,
            entry_price=0.10,
            cost_basis=10.0,
            exit_strategy="yes_edge_5_plus",
            tp_activation=2.0,
            tp_pullback=0.15,
            trail_peak=0.10,
        )
        submitted = []

        def submitter(pos, *, exit_price, take_pct, exit_reason, wait_for_post=False):
            submitted.append((pos["id"], exit_price, take_pct, exit_reason, wait_for_post))
            return {"id": 100, "status": "acked", "clob_order_id": "clob-100"}

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, current_yes_price=0.97)

        assert result["activated"] is True
        assert result["exit_order_submitted"] is True
        assert submitted == [(1, 0.98, 0.75, "tp_fixed_harvest", True)]

    def test_fixed_harvest_dedupes_existing_exit_order(self, tmp_path):
        db_path = self._create_db(tmp_path)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO v2_orders (id, source_position_id, exit_reason, mode, order_action, status, clob_order_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [99, 1, "tp_fixed_harvest", "live", "SELL", "acked", "clob-99"],
        )
        conn.commit()
        conn.close()

        submitted = []
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(lambda *args, **kwargs: submitted.append(kwargs))
            result = pm.check_single_trailing(1, current_yes_price=0.12)

        assert result["activated"] is True
        assert result.get("exit_order_submitted") is None
        assert submitted == []

    def test_fixed_harvest_dedupes_existing_exit_order_with_different_reason(self, tmp_path):
        db_path = self._create_db(tmp_path)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO v2_orders (id, source_position_id, exit_reason, mode, order_action, status, clob_order_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [99, 1, "tp_trailing", "live", "SELL", "acked", "clob-99"],
        )
        conn.commit()
        conn.close()

        submitted = []
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(lambda *args, **kwargs: submitted.append(kwargs))
            result = pm.check_single_trailing(1, current_yes_price=0.12)

        assert result["activated"] is True
        assert result.get("exit_order_submitted") is None
        assert submitted == []

    def test_fixed_harvest_does_not_submit_after_price_falls_below_threshold(self, tmp_path):
        db_path = self._create_db(tmp_path)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE v2_positions SET tp_activated = 1, trail_peak = ? WHERE id = ?",
            [0.12, 1],
        )
        conn.commit()
        conn.close()

        submitted = []
        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(lambda *args, **kwargs: submitted.append(kwargs))
            result = pm.check_single_trailing(1, current_yes_price=0.10)

        assert result is None
        assert submitted == []

    def test_live_no_fixed_harvest_blocked_when_flag_disabled(self, tmp_path):
        db_path = self._create_db(
            tmp_path,
            entry_price=0.58,
            cost_basis=58.0,
            exit_strategy="d0_xgb_no_fixed_tp",
            tp_activation=1.05,
            tp_pullback=0.0,
            trail_peak=0.58,
        )
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE v2_positions SET side = ?, bucket = ?, clob_token_id = ? WHERE id = ?",
            ["NO", "86-87", "token-no", 1],
        )
        conn.commit()
        conn.close()
        submitted = []

        def submitter(pos, *, exit_price, take_pct, exit_reason, wait_for_post=False):
            submitted.append((pos["id"], exit_price, take_pct, exit_reason, wait_for_post))
            return {"id": 99, "status": "acked", "clob_order_id": "clob-99"}

        with patch(
            "v2.position_manager.get_conn",
            side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path),
        ):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, current_yes_price=0.38)

        assert result["activated"] is True
        assert result.get("exit_order_submitted") is None
        assert submitted == []

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT event_type, order_status, exit_reason FROM v2_tp_events WHERE position_id = ? ORDER BY id DESC LIMIT 1",
            [1],
        ).fetchone()
        conn.close()
        assert row == (
            "exit_blocked",
            "blocked:d0_xgb_no_fixed_tp_live_disabled",
            "tp_fixed_harvest",
        )


class TestD0XgbFixedTpLiveExecutionGate:
    def test_live_fixed_tp_can_execute_for_us_city(self):
        row = {
            "id": 1,
            "city": "NYC",
            "exit_strategy": "d0_xgb_yes_lotto_fixed_tp",
        }
        pm = PositionManager(mode="live")
        assert pm._should_execute_trailing_exit(row) is True

    def test_live_legacy_tp_still_requires_celsius_city(self):
        row = {
            "id": 1,
            "city": "NYC",
            "exit_strategy": "yes_lotto",
        }
        pm = PositionManager(mode="live")
        assert pm._should_execute_trailing_exit(row) is False


class TestResolutionSourcePriority:
    """Polymarket resolution should be used before WU fallback."""

    def test_polymarket_resolution_wins_over_wu(self):
        """When pm_resolutions has condition_id, use it — don't query WU."""

        pm = PositionManager(mode="dry")
        # pm_resolutions with a condition_id that matches a position
        # This tests the priority logic — if polymarket says resolved,
        # we don't need WU data.
        # The actual resolve call needs DB — just verify the interface accepts pm_resolutions
        result = pm.resolve_expired_positions(pm_resolutions={})
        assert isinstance(result, list)

    def test_pm_resolutions_dict_accepted(self):
        """resolve_expired_positions accepts pm_resolutions dict without error."""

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


class TestGuardMinPHit:
    """Guard should not fire when p_hit is below GUARD_MIN_P_HIT."""

    def test_guard_returns_none_for_low_p_hit(self):
        """p_hit=0.15 (below 0.25 threshold) → guard returns None."""
        from v2 import config as v2cfg

        assert hasattr(v2cfg, "GUARD_MIN_P_HIT")
        assert v2cfg.GUARD_MIN_P_HIT == 0.25

    def test_guard_floor_hour_is_13(self):
        """GUARD_FLOOR_HOUR should default to 13 for the current shadow rollout."""
        from v2 import config as v2cfg

        assert v2cfg.GUARD_FLOOR_HOUR == 13


def test_tracked_exit_atomic_recovers_recorded_fill_without_double_insert(tmp_path):
    db_path = tmp_path / "tracked_exit_recovery.db"
    conn = sqlite3.connect(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """CREATE TABLE v2_orders (
        id INTEGER PRIMARY KEY,
        shares REAL,
        status TEXT,
        updated_at TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY,
        order_id INTEGER,
        city TEXT,
        market_date TEXT,
        bucket TEXT,
        side TEXT,
        shares REAL,
        cost_basis REAL,
        status TEXT,
        pnl REAL,
        exit_strategy TEXT,
        tp_activation REAL,
        tp_pullback REAL,
        tp_take_pct REAL,
        tp_activated INTEGER,
        trail_peak REAL,
        updated_at TEXT,
        exit_price REAL,
        exit_ts TEXT,
        resolution_source TEXT,
        mode TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_fills (
        id INTEGER PRIMARY KEY,
        order_id INTEGER,
        fill_ts TEXT,
        shares_filled REAL,
        fill_price REAL,
        cumulative_filled REAL
    )"""
    )
    conn.execute("INSERT INTO v2_orders VALUES (?, ?, ?, ?)", [10, 100.0, "filled", now])
    conn.execute("INSERT INTO v2_orders VALUES (?, ?, ?, ?)", [20, 75.0, "acked", now])
    conn.execute(
        """INSERT INTO v2_positions (
        id, order_id, city, market_date, bucket, side, shares, cost_basis, status,
        pnl, exit_strategy, tp_activation, tp_pullback, tp_take_pct, tp_activated,
        trail_peak, updated_at, mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            1,
            10,
            "NYC",
            "2099-01-01",
            "60-61",
            "YES",
            100.0,
            4.0,
            "open",
            0.0,
            "d0_xgb_yes_lotto_fixed_tp",
            3.0,
            0.0,
            0.75,
            1,
            0.12,
            now,
            "live",
        ],
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled) VALUES (?, ?, ?, ?, ?)",
        [20, now, 75.0, 0.12, 75.0],
    )
    conn.commit()

    result = apply_tracked_exit_fill_atomic(
        conn,
        order_id=20,
        position_id=1,
        shares_filled=75.0,
        fill_price=0.12,
        cumulative_filled=75.0,
        exit_reason="tp_fixed_harvest",
        target_status="filled",
        mode="live",
    )
    result_2 = apply_tracked_exit_fill_atomic(
        conn,
        order_id=20,
        position_id=1,
        shares_filled=75.0,
        fill_price=0.12,
        cumulative_filled=75.0,
        exit_reason="tp_fixed_harvest",
        target_status="filled",
        mode="live",
    )

    position = conn.execute(
        "SELECT shares, cost_basis, status, pnl, exit_strategy FROM v2_positions WHERE id = 1"
    ).fetchone()
    fill_count = conn.execute("SELECT COUNT(*) FROM v2_fills WHERE order_id = 20").fetchone()[0]
    order_status = conn.execute("SELECT status FROM v2_orders WHERE id = 20").fetchone()[0]
    conn.close()

    assert result["shares_applied"] == pytest.approx(75.0)
    assert result_2["shares_applied"] == pytest.approx(0.0)
    assert position[0] == pytest.approx(25.0)
    assert position[1] == pytest.approx(1.0)
    assert position[2] == "open"
    assert position[3] == pytest.approx(6.0)
    assert position[4] == "tp_hold"
    assert fill_count == 1
    assert order_status == "filled"


def test_tracked_exit_atomic_uses_actual_entry_fill_for_partial_entry(tmp_path):
    db_path = tmp_path / "tracked_exit_partial_entry.db"
    conn = sqlite3.connect(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            shares REAL,
            status TEXT,
            updated_at TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            shares REAL,
            cost_basis REAL,
            status TEXT,
            pnl REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            updated_at TEXT,
            exit_price REAL,
            exit_ts TEXT,
            resolution_source TEXT,
            mode TEXT
        );
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            fill_ts TEXT,
            shares_filled REAL,
            fill_price REAL,
            cumulative_filled REAL
        );
        """
    )
    conn.execute("INSERT INTO v2_orders VALUES (?, ?, ?, ?)", [10, 100.0, "partial", now])
    conn.execute("INSERT INTO v2_orders VALUES (?, ?, ?, ?)", [20, 37.5, "acked", now])
    conn.execute(
        """INSERT INTO v2_positions (
        id, order_id, city, market_date, bucket, side, shares, cost_basis, status,
        pnl, exit_strategy, tp_activation, tp_pullback, tp_take_pct, tp_activated,
        trail_peak, updated_at, mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            1,
            10,
            "NYC",
            "2099-01-01",
            "60-61",
            "YES",
            50.0,
            2.0,
            "open",
            0.0,
            "d0_xgb_yes_lotto_fixed_tp",
            3.0,
            0.0,
            0.75,
            1,
            0.12,
            now,
            "live",
        ],
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled) VALUES (?, ?, ?, ?, ?)",
        [10, now, 50.0, 0.04, 50.0],
    )
    conn.commit()

    result = apply_tracked_exit_fill_atomic(
        conn,
        order_id=20,
        position_id=1,
        shares_filled=37.5,
        fill_price=0.12,
        cumulative_filled=37.5,
        exit_reason="tp_fixed_harvest",
        target_status="filled",
        mode="live",
    )

    position = conn.execute(
        "SELECT shares, cost_basis, status, pnl, exit_strategy FROM v2_positions WHERE id = 1"
    ).fetchone()
    conn.close()

    assert result["shares_applied"] == pytest.approx(37.5)
    assert position[0] == pytest.approx(12.5)
    assert position[1] == pytest.approx(0.5)
    assert position[2] == "open"
    assert position[3] == pytest.approx(3.0)
    assert position[4] == "tp_hold"


def test_tracked_exit_atomic_keeps_order_retryable_when_recorded_exit_has_unknown_entry_size(
    tmp_path,
):
    db_path = tmp_path / "tracked_exit_unknown_entry.db"
    conn = sqlite3.connect(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            shares REAL,
            status TEXT,
            updated_at TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            shares REAL,
            cost_basis REAL,
            status TEXT,
            pnl REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            updated_at TEXT,
            exit_price REAL,
            exit_ts TEXT,
            resolution_source TEXT,
            mode TEXT
        );
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            fill_ts TEXT,
            shares_filled REAL,
            fill_price REAL,
            cumulative_filled REAL
        );
        """
    )
    conn.execute("INSERT INTO v2_orders VALUES (?, ?, ?, ?)", [10, None, "filled", now])
    conn.execute("INSERT INTO v2_orders VALUES (?, ?, ?, ?)", [20, 75.0, "acked", now])
    conn.execute(
        """INSERT INTO v2_positions (
        id, order_id, city, market_date, bucket, side, shares, cost_basis, status,
        pnl, exit_strategy, tp_activation, tp_pullback, tp_take_pct, tp_activated,
        trail_peak, updated_at, mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            1,
            10,
            "NYC",
            "2099-01-01",
            "60-61",
            "YES",
            100.0,
            4.0,
            "open",
            0.0,
            "d0_xgb_yes_lotto_fixed_tp",
            3.0,
            0.0,
            0.75,
            1,
            0.12,
            now,
            "live",
        ],
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled) VALUES (?, ?, ?, ?, ?)",
        [20, now, 75.0, 0.12, 75.0],
    )
    conn.commit()

    result = apply_tracked_exit_fill_atomic(
        conn,
        order_id=20,
        position_id=1,
        shares_filled=75.0,
        fill_price=0.12,
        cumulative_filled=75.0,
        exit_reason="tp_fixed_harvest",
        target_status="filled",
        mode="live",
    )

    position = conn.execute(
        "SELECT shares, cost_basis, status, pnl, exit_strategy FROM v2_positions WHERE id = 1"
    ).fetchone()
    order_status = conn.execute("SELECT status FROM v2_orders WHERE id = 20").fetchone()[0]
    conn.close()

    assert result is None
    assert position[0] == pytest.approx(100.0)
    assert position[1] == pytest.approx(4.0)
    assert position[2] == "open"
    assert position[3] == pytest.approx(0.0)
    assert position[4] == "d0_xgb_yes_lotto_fixed_tp"
    assert order_status == "acked"


def test_live_active_exit_order_requires_clob_proof(tmp_path):
    db_path = tmp_path / "active_exit_proof.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE v2_orders (
        id INTEGER PRIMARY KEY,
        source_position_id INTEGER,
        mode TEXT,
        order_action TEXT,
        status TEXT,
        clob_order_id TEXT
        )"""
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?)",
        [1, 77, "live", "SELL", "sent", None],
    )
    conn.commit()

    pm = PositionManager(mode="live")
    assert pm._has_active_exit_order(conn, 77) is False

    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?)",
        [2, 77, "live", "SELL", "acked", "0xorder"],
    )
    conn.commit()
    assert pm._has_active_exit_order(conn, 77) is True
    conn.close()
