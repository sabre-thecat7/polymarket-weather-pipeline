"""
Tests for trading infrastructure: TP/SL, positions, risk limits, P&L, live tracker,
and live trading isolation.

All DB-dependent tests use a temporary SQLite database created via init_db schema.
No production database access.
"""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collectors.db import SCHEMA_SQL
from trading.positions import PositionManager
from trading.risk import RiskLimits, RiskMonitor, compute_initial_tp_sl

# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def tmp_db(tmp_path):
    """Create a temp SQLite DB with full schema, return its path."""
    db_path = str(tmp_path / "test_trading.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.close()
    return db_path


@pytest.fixture
def pm(tmp_db):
    """PositionManager wired to temp DB."""
    return PositionManager(db_path=tmp_db)


@pytest.fixture
def risk_limits(pm):
    """RiskLimits wired to temp DB via shared PositionManager."""
    return RiskLimits(position_mgr=pm, db_path=pm.db_path)


def _create_test_position(pm, **overrides):
    """Helper to create a position with sensible defaults."""
    defaults = dict(
        market_date="2026-03-10",
        bucket="52-53",
        condition_id="cond_abc",
        token_id="tok_abc",
        side="YES",
        entry_price=0.30,
        shares=100,
        cost_basis=30.0,
        order_id="order_001",
        model_fair_value=0.60,
        tp_price=0.48,
        sl_price=0.15,
        city="NYC",
    )
    defaults.update(overrides)
    return pm.create_position(**defaults)


# ==================================================================
# 1. compute_initial_tp_sl
# ==================================================================


class TestComputeInitialTpSl:
    def test_yes_position_basic(self):
        """YES entry=0.30, model_fv=0.60 -> TP above entry, SL below entry."""
        tp, sl = compute_initial_tp_sl(0.30, 0.60, "YES")
        assert tp > 0.30, f"TP {tp} should be above entry 0.30"
        assert sl < 0.30, f"SL {sl} should be below entry 0.30"
        # TP = 0.30 + 0.6 * 0.30 = 0.48
        assert tp == pytest.approx(0.48, abs=0.001)
        # SL = 0.30 * 0.30 = 0.09 (core tier: 30% of entry)
        assert sl == pytest.approx(0.09, abs=0.001)

    def test_no_position_basic(self):
        """NO position: entry=0.70 (NO cost=0.30), model_fv=0.40 -> sensible TP/SL.

        For NO side, entry_price passed to the function is the NO token price.
        If YES price is 0.70, NO cost is 0.30, and model says fair YES is 0.40
        so NO fair value is 0.60.
        """
        # NO token entry = 0.30, NO fair value = 0.60
        tp, sl = compute_initial_tp_sl(0.30, 0.60, "NO")
        assert tp > 0.30
        assert sl < 0.30
        assert tp == pytest.approx(0.48, abs=0.001)
        # Core tier: SL = 0.30 * 0.30 = 0.09
        assert sl == pytest.approx(0.09, abs=0.001)

    def test_no_positive_edge(self):
        """entry == model_fv -> no positive edge, should still return valid TP/SL."""
        tp, sl = compute_initial_tp_sl(0.50, 0.50, "YES")
        # Conservative defaults: tp = min(0.50*1.5, 0.95) = 0.75; sl = max(0.50*0.30, 0.01) = 0.15
        assert tp == pytest.approx(0.75, abs=0.001)
        assert sl == pytest.approx(0.15, abs=0.001)
        assert 0.0 < sl < tp < 1.0

    def test_model_below_entry(self):
        """model_fv < entry -> no positive edge, conservative defaults."""
        tp, sl = compute_initial_tp_sl(0.60, 0.40, "YES")
        assert tp == pytest.approx(min(0.60 * 1.5, 0.95), abs=0.001)
        # Expensive tier (>0.50): SL at 30% for no-edge conservative defaults
        assert sl == pytest.approx(max(0.60 * 0.30, 0.01), abs=0.001)

    def test_lotto_no_tp_no_sl(self):
        """Lotto tier (< $0.10): no TP, no SL — hold to binary resolution."""
        tp, sl = compute_initial_tp_sl(0.05, 0.99, "YES")
        assert tp == 0.0  # no TP for lotto
        assert sl == 0.0  # no SL for lotto

    def test_tp_between_entry_and_1(self):
        """TP must be between entry and 1.0."""
        for entry, fv in [(0.10, 0.50), (0.30, 0.60), (0.50, 0.80), (0.80, 0.95)]:
            tp, sl = compute_initial_tp_sl(entry, fv, "YES")
            assert entry < tp <= 1.0, f"entry={entry}, fv={fv}: TP={tp}"
            assert 0.0 < sl < entry, f"entry={entry}, fv={fv}: SL={sl}"


# ==================================================================
# 2. PositionManager
# ==================================================================


class TestPositionManager:
    def test_create_and_has_position(self, pm):
        """Create a position and verify it exists via has_position()."""
        assert not pm.has_position("2026-03-10", "52-53", "YES", city="NYC")
        _create_test_position(pm)
        assert pm.has_position("2026-03-10", "52-53", "YES", city="NYC")

    def test_dedup_same_position_twice(self, pm):
        """Creating the same (market_date, city, bucket, side) twice raises IntegrityError."""
        _create_test_position(pm)
        with pytest.raises(sqlite3.IntegrityError):
            _create_test_position(pm, order_id="order_002")

    def test_get_open_positions(self, pm):
        """get_open_positions returns only open/partial_exit/pending positions."""
        pid1 = _create_test_position(pm, bucket="52-53")
        pid2 = _create_test_position(pm, bucket="54-55", condition_id="cond_2", token_id="tok_2")
        pid3 = _create_test_position(pm, bucket=">=60", condition_id="cond_3", token_id="tok_3")

        # Close one position
        pm.update_status(pid3, "closed")

        open_positions = pm.get_open_positions()
        open_ids = {p["id"] for p in open_positions}
        assert pid1 in open_ids
        assert pid2 in open_ids
        assert pid3 not in open_ids

    def test_close_position(self, pm):
        """Closing a position changes status to 'closed'."""
        pid = _create_test_position(pm)
        pm.update_status(pid, "closed")

        # Should not appear in open positions
        assert len(pm.get_open_positions()) == 0

        # has_position should return False (only checks active statuses)
        assert not pm.has_position("2026-03-10", "52-53", "YES", city="NYC")

    def test_record_exit_full_close(self, pm):
        """Recording a full exit sets status to 'closed' and shares to 0."""
        pid = _create_test_position(pm, shares=100, cost_basis=30.0)
        pm.update_status(pid, "open")

        pm.record_exit(pid, "tp", exit_price=0.50, shares_exited=100, pnl=20.0)

        detail = pm.get_position_detail(pid)
        assert detail["status"] == "closed"
        assert detail["shares"] == 0

    def test_record_exit_partial(self, pm):
        """Partial exit reduces shares and sets status to 'partial_exit'."""
        pid = _create_test_position(pm, shares=100, cost_basis=30.0)
        pm.update_status(pid, "open")

        pm.record_exit(pid, "tp", exit_price=0.50, shares_exited=75, pnl=15.0)

        detail = pm.get_position_detail(pid)
        assert detail["status"] == "partial_exit"
        assert detail["shares"] == pytest.approx(25, abs=0.1)


# ==================================================================
# 3. RiskLimits
# ==================================================================


class TestRiskLimits:
    def test_fresh_state_can_trade(self, risk_limits):
        """With no positions or exits, can_trade() returns True."""
        allowed, reason = risk_limits.can_trade()
        assert allowed is True
        assert reason == "ok"

    def test_max_positions_reached(self, pm, risk_limits):
        """When max open positions reached, can_trade() returns False."""
        # Override limit to something small for testing
        risk_limits.MAX_OPEN_POSITIONS = 3

        for i in range(3):
            _create_test_position(
                pm,
                bucket=f"bucket_{i}",
                condition_id=f"cond_{i}",
                token_id=f"tok_{i}",
            )
            pm.update_status(pm.get_open_positions()[-1]["id"], "open")

        allowed, reason = risk_limits.can_trade()
        assert allowed is False
        assert "open positions" in reason

    def test_below_max_positions_can_trade(self, pm, risk_limits):
        """With fewer than max positions, can_trade() returns True."""
        risk_limits.MAX_OPEN_POSITIONS = 5

        _create_test_position(pm)
        pm.update_status(pm.get_open_positions()[0]["id"], "open")

        allowed, reason = risk_limits.can_trade()
        assert allowed is True


# ==================================================================
# 4. P&L calculation
# ==================================================================


class TestPnLCalculation:
    def test_yes_buy_resolves_yes(self, pm):
        """YES buy at 0.30, resolves to 1.0 -> profit = 0.70 * shares."""
        pid = _create_test_position(pm, entry_price=0.30, shares=100, cost_basis=30.0)
        pm.update_status(pid, "open")

        pnl = (1.0 - 0.30) * 100  # 70.0
        pm.record_exit(pid, "resolved", exit_price=1.0, shares_exited=100, pnl=pnl)

        summary = pm.get_pnl_summary()
        assert summary["total_pnl"] == pytest.approx(70.0, abs=0.01)

    def test_yes_buy_resolves_no(self, pm):
        """YES buy at 0.30, resolves to 0.0 -> loss = -0.30 * shares."""
        pid = _create_test_position(pm, entry_price=0.30, shares=100, cost_basis=30.0)
        pm.update_status(pid, "open")

        pnl = (0.0 - 0.30) * 100  # -30.0
        pm.record_exit(pid, "resolved", exit_price=0.0, shares_exited=100, pnl=pnl)

        summary = pm.get_pnl_summary()
        assert summary["total_pnl"] == pytest.approx(-30.0, abs=0.01)

    def test_no_buy_resolves_yes(self, pm):
        """NO buy at 0.30 (yes_price=0.70), resolves YES -> NO token worth 0 -> loss."""
        # NO token entry = 0.30, if YES resolves, NO token -> 0.0
        pid = _create_test_position(
            pm,
            side="NO",
            entry_price=0.30,
            shares=100,
            cost_basis=30.0,
        )
        pm.update_status(pid, "open")

        pnl = (0.0 - 0.30) * 100  # -30.0
        pm.record_exit(pid, "resolved", exit_price=0.0, shares_exited=100, pnl=pnl)

        summary = pm.get_pnl_summary()
        assert summary["total_pnl"] == pytest.approx(-30.0, abs=0.01)

    def test_no_buy_resolves_no(self, pm):
        """NO buy at 0.30, resolves NO -> NO token worth 1.0 -> profit."""
        pid = _create_test_position(
            pm,
            side="NO",
            entry_price=0.30,
            shares=100,
            cost_basis=30.0,
            bucket="54-55",
            condition_id="cond_no",
            token_id="tok_no",
        )
        pm.update_status(pid, "open")

        pnl = (1.0 - 0.30) * 100  # 70.0
        pm.record_exit(pid, "resolved", exit_price=1.0, shares_exited=100, pnl=pnl)

        summary = pm.get_pnl_summary()
        assert summary["total_pnl"] == pytest.approx(70.0, abs=0.01)


# ==================================================================
# 5. Live tracker bucket confirmation logic (unit tests, no DB)
# ==================================================================


class TestLiveTrackerBucketLogic:
    """
    Test the bucket confirmation logic from models/live_tracker.py.

    Reimplements the core decision logic inline so the tests are
    self-contained (no DB or market data required).
    """

    @staticmethod
    def _check_bucket(lo, hi, max_so_far):
        """
        Reproduce the bucket confirmation logic from live_tracker.live_signals().

        Returns (confirmed: bool, confirmed_yes: bool|None).
        """
        confirmed = False
        confirmed_yes = None

        if hi == float("inf"):
            # Open-ended upper: ">=N"
            if max_so_far >= lo:
                confirmed = True
                confirmed_yes = True
        elif lo == float("-inf"):
            # Open-ended lower: "<=N"
            if max_so_far >= hi:
                confirmed = True
                confirmed_yes = False
        else:
            # Range bucket: "[lo, hi)"
            if max_so_far >= hi:
                confirmed = True
                confirmed_yes = False

        return confirmed, confirmed_yes

    def test_ge60_confirmed_yes(self):
        """Bucket '>=60': max_so_far=65 -> confirmed YES."""
        confirmed, yes = self._check_bucket(60, float("inf"), 65)
        assert confirmed is True
        assert yes is True

    def test_ge60_not_confirmed(self):
        """Bucket '>=60': max_so_far=55 -> not confirmed."""
        confirmed, yes = self._check_bucket(60, float("inf"), 55)
        assert confirmed is False
        assert yes is None

    def test_range_52_53_confirmed_no(self):
        """Bucket '52-53' (range [52,54)): max_so_far=55 -> confirmed NO (above range)."""
        confirmed, yes = self._check_bucket(52, 54, 55)
        assert confirmed is True
        assert yes is False

    def test_range_52_53_not_confirmed(self):
        """Bucket '52-53' (range [52,54)): max_so_far=53 -> not confirmed (still in range)."""
        confirmed, yes = self._check_bucket(52, 54, 53)
        assert confirmed is False
        assert yes is None

    def test_le45_confirmed_no(self):
        """Bucket '<=45': max_so_far=50 -> confirmed NO (temp exceeded 45)."""
        # lo=-inf, hi=46 (<=45 means range [-inf, 46))
        confirmed, yes = self._check_bucket(float("-inf"), 46, 50)
        assert confirmed is True
        assert yes is False

    def test_le45_not_confirmed(self):
        """Bucket '<=45': max_so_far=40 -> not confirmed (can't confirm YES until day over)."""
        confirmed, yes = self._check_bucket(float("-inf"), 46, 40)
        assert confirmed is False
        assert yes is None

    def test_ge60_exactly_at_boundary(self):
        """Bucket '>=60': max_so_far=60 -> confirmed YES (boundary inclusive)."""
        confirmed, yes = self._check_bucket(60, float("inf"), 60)
        assert confirmed is True
        assert yes is True

    def test_range_boundary_exclusive_upper(self):
        """Bucket '52-53' [52,54): max_so_far=54 -> confirmed NO (at upper boundary)."""
        confirmed, yes = self._check_bucket(52, 54, 54)
        assert confirmed is True
        assert yes is False


# ==================================================================
# 6. RiskMonitor.check_position (bonus integration)
# ==================================================================


class TestRiskMonitorCheckPosition:
    """Test check_position action decisions."""

    def _make_position(self, **overrides):
        defaults = dict(
            id=1,
            entry_price=0.30,
            tp_price=0.48,
            sl_price=0.15,
            trail_high=0.30,
            status="open",
            side="YES",
            bucket="52-53",
            market_date="2026-03-10",
        )
        defaults.update(overrides)
        return defaults

    def test_hold_within_bounds(self):
        monitor = RiskMonitor.__new__(RiskMonitor)
        pos = self._make_position(trail_high=0.40)
        # Price 0.35 is between SL (0.15) and TP (0.48), and below trail_high (0.40)
        result = monitor.check_position(pos, 0.35)
        assert result["action"] == "hold"

    def test_stop_loss_triggered(self):
        monitor = RiskMonitor.__new__(RiskMonitor)
        pos = self._make_position()
        result = monitor.check_position(pos, 0.14)
        assert result["action"] == "sl"

    def test_take_profit_partial(self):
        monitor = RiskMonitor.__new__(RiskMonitor)
        pos = self._make_position()
        result = monitor.check_position(pos, 0.50)
        assert result["action"] == "tp_partial"

    def test_take_profit_full_runner(self):
        monitor = RiskMonitor.__new__(RiskMonitor)
        pos = self._make_position(status="partial_exit")
        result = monitor.check_position(pos, 0.50)
        assert result["action"] == "tp_full"

    def test_resolved_high(self):
        monitor = RiskMonitor.__new__(RiskMonitor)
        pos = self._make_position()
        result = monitor.check_position(pos, 0.97)
        assert result["action"] == "resolved"

    def test_resolved_low(self):
        monitor = RiskMonitor.__new__(RiskMonitor)
        pos = self._make_position()
        result = monitor.check_position(pos, 0.03)
        assert result["action"] == "resolved"

    def test_trail_update_new_high(self):
        monitor = RiskMonitor.__new__(RiskMonitor)
        pos = self._make_position(trail_high=0.30)
        result = monitor.check_position(pos, 0.40)
        assert result["action"] == "trail_update"
        assert result["new_trail_high"] == pytest.approx(0.40, abs=0.001)


# ==================================================================
# 7. Live Trading Isolation
# ==================================================================


class TestLiveTradingEquity:
    """Test equity calculator and live/dry isolation."""

    def test_effective_bankroll_initial(self, tmp_db):
        """No trades yet -> bankroll = LIVE_BANKROLL_START."""
        import config
        from trading.equity import get_effective_bankroll

        equity = get_effective_bankroll(client=None, db_path=tmp_db)
        assert equity["realized_equity"] == pytest.approx(config.LIVE_BANKROLL_START, abs=0.01)
        assert equity["effective_bankroll"] == pytest.approx(config.LIVE_BANKROLL_START, abs=0.01)

    def test_effective_bankroll_compounds(self, tmp_db):
        """After wins, realized equity grows above starting bankroll."""
        import config
        from trading.equity import get_effective_bankroll

        conn = sqlite3.connect(tmp_db)
        # Create order_log with a resolved live order
        conn.execute("""
            CREATE TABLE IF NOT EXISTS order_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT DEFAULT (datetime('now')),
                market_date TEXT, bucket TEXT, side TEXT,
                price REAL, size_usd REAL, order_id TEXT,
                status TEXT, city TEXT, edge REAL, lead_hours INTEGER,
                resolved INTEGER DEFAULT 0, won INTEGER DEFAULT 0, pnl REAL
            )
        """)
        conn.execute(
            "INSERT INTO order_log (market_date, bucket, side, price, size_usd, "
            "order_id, status, resolved, won, pnl) "
            "VALUES ('2026-03-15', '52-53', 'YES', 0.30, 30, 'live_001', 'placed', 1, 1, 70.0)"
        )
        conn.commit()
        conn.close()

        equity = get_effective_bankroll(client=None, db_path=tmp_db)
        expected = config.LIVE_BANKROLL_START + 70.0
        assert equity["realized_equity"] == pytest.approx(expected, abs=0.01)
        assert equity["effective_bankroll"] == pytest.approx(expected, abs=0.01)

    def test_daily_loss_cap_scales(self, tmp_db):
        """Daily loss cap is flat $500 (same as dry-run)."""
        from trading.equity import get_effective_bankroll

        equity = get_effective_bankroll(client=None, db_path=tmp_db)
        assert equity["daily_loss_cap"] == pytest.approx(-500.0, abs=0.01)

    def test_live_orders_isolated(self, tmp_db):
        """Live orders don't appear in dry-run P&L queries."""
        conn = sqlite3.connect(tmp_db)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS order_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT DEFAULT (datetime('now')),
                market_date TEXT, bucket TEXT, side TEXT,
                price REAL, size_usd REAL, order_id TEXT,
                status TEXT, city TEXT, edge REAL, lead_hours INTEGER,
                resolved INTEGER DEFAULT 0, won INTEGER DEFAULT 0, pnl REAL
            )
        """)
        # Live order
        conn.execute(
            "INSERT INTO order_log (market_date, bucket, side, price, size_usd, "
            "order_id, status, resolved, won, pnl) "
            "VALUES ('2026-03-15', '52-53', 'YES', 0.30, 30, 'live_001', 'placed', 1, 1, 70.0)"
        )
        # Dry-run order
        conn.execute(
            "INSERT INTO order_log (market_date, bucket, side, price, size_usd, "
            "order_id, status, resolved, won, pnl) "
            "VALUES ('2026-03-15', '54-55', 'NO', 0.20, 20, 'DRY_RUN', 'dry_run', 1, 0, -20.0)"
        )
        conn.commit()

        # Dry-run query should only see dry_run orders
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM order_log WHERE status = 'dry_run' AND resolved = 1"
        ).fetchone()
        dry_pnl = float(row[0])
        assert dry_pnl == pytest.approx(-20.0, abs=0.01)

        # Live query should only see non-dry orders
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM order_log "
            "WHERE status NOT IN ('dry_run', 'intraday_exit') AND resolved = 1"
        ).fetchone()
        live_pnl = float(row[0])
        assert live_pnl == pytest.approx(70.0, abs=0.01)

        conn.close()

    def test_dry_orders_isolated(self, tmp_db):
        """Dry orders don't count toward live budget via get_live_pnl."""
        from trading.equity import get_live_pnl

        conn = sqlite3.connect(tmp_db)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS order_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT DEFAULT (datetime('now')),
                market_date TEXT, bucket TEXT, side TEXT,
                price REAL, size_usd REAL, order_id TEXT,
                status TEXT, city TEXT, edge REAL, lead_hours INTEGER,
                resolved INTEGER DEFAULT 0, won INTEGER DEFAULT 0, pnl REAL
            )
        """)
        # Only dry-run orders
        conn.execute(
            "INSERT INTO order_log (market_date, bucket, side, price, size_usd, "
            "order_id, status, resolved, won, pnl) "
            "VALUES ('2026-03-15', '52-53', 'YES', 0.30, 30, 'DRY_RUN', 'dry_run', 1, 1, 70.0)"
        )
        conn.commit()
        conn.close()

        pnl = get_live_pnl(db_path=tmp_db)
        assert pnl == pytest.approx(0.0, abs=0.01)  # dry_run excluded


class TestLiveTradingFilters:
    """Test lead time and city filters for live mode."""

    def test_lead_filter_live(self):
        """D-2 (48h) dates should be filtered out when max_lead_hours=24."""
        from trading.autoexec import TradeConfig

        tc = TradeConfig(mode="live", max_lead_hours=24)
        dates = [
            {"lead_hours": 0, "city": "NYC"},
            {"lead_hours": 24, "city": "Chicago"},
            {"lead_hours": 48, "city": "Dallas"},
        ]
        filtered = [d for d in dates if d["lead_hours"] <= tc.max_lead_hours]
        assert len(filtered) == 2
        assert all(d["lead_hours"] <= 24 for d in filtered)

    def test_city_filter_live(self):
        """Hong Kong should be excluded in live mode."""
        from trading.autoexec import TradeConfig

        tc = TradeConfig(mode="live", excluded_cities={"Hong Kong"})
        cities = ["NYC", "Chicago", "Hong Kong", "London"]
        filtered = [c for c in cities if c not in tc.excluded_cities]
        assert "Hong Kong" not in filtered
        assert len(filtered) == 3

    def test_risk_limits_custom_daily_loss_cap(self, tmp_db):
        """RiskLimits accepts custom daily_loss_cap for live mode."""
        pm = PositionManager(db_path=tmp_db)
        rl = RiskLimits(position_mgr=pm, daily_loss_cap=-25.0)
        assert rl._daily_loss_cap == -25.0

        # Default should use MAX_DAILY_LOSS
        rl_default = RiskLimits(position_mgr=pm)
        assert rl_default._daily_loss_cap == RiskLimits.MAX_DAILY_LOSS


class TestSpreadLog:
    """Test spread logging."""

    def test_spread_log_written(self, tmp_db):
        """spread_log row is created when _log_spread is called."""
        conn = sqlite3.connect(tmp_db)
        conn.executescript(SCHEMA_SQL)
        conn.close()

        # Monkeypatch DB_PATH for the test (both config and collectors.db)
        import collectors.db as _db
        import config as _cfg
        from trading.executor import _log_spread

        orig_cfg = _cfg.DB_PATH
        orig_db = _db.DB_PATH
        _cfg.DB_PATH = tmp_db
        _db.DB_PATH = tmp_db
        try:
            _log_spread(
                "NYC",
                "2026-03-15",
                "52-53",
                "YES",
                "tok_abc",
                0.30,
                0.35,
                0.05,
                0.32,
            )
        finally:
            _cfg.DB_PATH = orig_cfg
            _db.DB_PATH = orig_db

        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT * FROM spread_log").fetchone()
        conn.close()
        assert row is not None
        # city=NYC is at index 2, side=YES at index 5
        assert row[2] == "NYC"
        assert row[5] == "YES"


# ==================================================================
# 8. Redemption
# ==================================================================


class TestRedemption:
    """Test redemption calldata and redeemable position detection."""

    def test_build_redeem_calldata(self):
        """redeemPositions calldata encodes correctly."""
        from trading.redeem import build_redeem_calldata

        cid = "0x" + "ab" * 32
        calldata = build_redeem_calldata(cid)
        # Should start with the function selector for redeemPositions
        assert calldata.startswith("0x")
        assert len(calldata) > 10

    def test_find_redeemable_empty(self, tmp_db):
        """No redeemable positions in fresh DB."""
        import collectors.db as _db
        import config as _cfg

        orig_cfg, orig_db = _cfg.DB_PATH, _db.DB_PATH
        _cfg.DB_PATH = tmp_db
        _db.DB_PATH = tmp_db
        try:
            from trading.redeem import find_redeemable_positions

            positions = find_redeemable_positions(db_path=tmp_db)
            assert positions == []
        finally:
            _cfg.DB_PATH = orig_cfg
            _db.DB_PATH = orig_db

    def test_redemption_log_table_created(self, tmp_db):
        """_init_redemption_log creates the table."""
        import collectors.db as _db
        import config as _cfg

        orig_cfg, orig_db = _cfg.DB_PATH, _db.DB_PATH
        _cfg.DB_PATH = tmp_db
        _db.DB_PATH = tmp_db
        try:
            from trading.redeem import _init_redemption_log

            _init_redemption_log()
            conn = sqlite3.connect(tmp_db)
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            conn.close()
            assert "redemption_log" in tables
        finally:
            _cfg.DB_PATH = orig_cfg
            _db.DB_PATH = orig_db


# ==================================================================
# 9. Data API Integration
# ==================================================================


class TestDataAPIClient:
    """Test DataAPIClient with mocked HTTP calls."""

    SAMPLE_POSITIONS = [
        {
            "conditionId": "0x" + "ab" * 32,
            "size": 100.0,
            "avgPrice": 0.30,
            "currentValue": 35.0,
            "curPrice": 0.35,
            "cashPnl": 5.0,
            "outcome": "YES",
            "title": "Will NYC high temp exceed 52°F?",
            "redeemable": False,
            "tokenId": "tok_yes_abc",
        },
        {
            "conditionId": "0x" + "cd" * 32,
            "size": 50.0,
            "avgPrice": 0.20,
            "currentValue": 10.0,
            "curPrice": 0.20,
            "cashPnl": 0.0,
            "outcome": "NO",
            "title": "Will Chicago high temp exceed 40°F?",
            "redeemable": True,
            "tokenId": "tok_no_def",
        },
    ]

    def _mock_urlopen(self, response_data):
        """Create a mock urlopen context manager returning JSON data."""
        from unittest.mock import MagicMock

        mock_resp = MagicMock()
        import json

        mock_resp.read.return_value = json.dumps(response_data).encode()
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        return mock_resp

    def test_get_positions(self):
        """get_positions returns parsed position list."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen(self.SAMPLE_POSITIONS)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            positions = api.get_positions()
            assert len(positions) == 2
            assert positions[0]["conditionId"] == "0x" + "ab" * 32
            assert positions[0]["size"] == 100.0
            assert positions[1]["outcome"] == "NO"

    def test_get_positions_filter_condition_ids(self):
        """get_positions filters by condition_ids client-side."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        target_cid = "0x" + "ab" * 32
        mock_resp = self._mock_urlopen(self.SAMPLE_POSITIONS)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            positions = api.get_positions(condition_ids=[target_cid])
            assert len(positions) == 1
            assert positions[0]["conditionId"] == target_cid

    def test_get_positions_redeemable_param(self):
        """get_positions passes redeemable to query string."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen([self.SAMPLE_POSITIONS[1]])
        with patch("trading.data_api.urlopen", return_value=mock_resp) as mock_url:
            api = DataAPIClient(wallet="0xtest")
            api.get_positions(redeemable=True)
            call_args = mock_url.call_args
            url = call_args[0][0].full_url
            assert "redeemable=true" in url

    def test_get_portfolio_value_list_response(self):
        """get_portfolio_value handles list-of-dict response (actual API format)."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen([{"user": "0xtest", "value": 2864.22}])
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            value = api.get_portfolio_value()
            assert value == pytest.approx(2864.22, abs=0.01)

    def test_get_portfolio_value_dict_response(self):
        """get_portfolio_value handles dict response with 'value' key."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen({"value": 1234.56})
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            value = api.get_portfolio_value()
            assert value == pytest.approx(1234.56, abs=0.01)

    def test_get_portfolio_value_numeric_response(self):
        """get_portfolio_value handles plain numeric response."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen(567.89)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            value = api.get_portfolio_value()
            assert value == pytest.approx(567.89, abs=0.01)

    def test_get_deployed_capital(self):
        """get_deployed_capital sums currentValue across positions."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen(self.SAMPLE_POSITIONS)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            capital = api.get_deployed_capital()
            # 35.0 + 10.0 = 45.0
            assert capital == pytest.approx(45.0, abs=0.01)

    def test_has_position_for_condition_true(self):
        """has_position_for_condition returns True when position exists with size > 0."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        target_cid = "0x" + "ab" * 32
        mock_resp = self._mock_urlopen(self.SAMPLE_POSITIONS)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            assert api.has_position_for_condition(target_cid) is True

    def test_has_position_for_condition_false(self):
        """has_position_for_condition returns False when no position found."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen(self.SAMPLE_POSITIONS)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            assert api.has_position_for_condition("0xnonexistent") is False

    def test_has_position_for_condition_zero_size(self):
        """has_position_for_condition returns False when position has size=0."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        zero_pos = [{"conditionId": "0xcond", "size": 0}]
        mock_resp = self._mock_urlopen(zero_pos)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            assert api.has_position_for_condition("0xcond") is False

    def test_get_daily_loss(self):
        """get_daily_loss sums realizedPnl from today's closed positions."""
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo

        from trading.data_api import DataAPIClient

        # Use today's date as unix timestamp so the filter matches
        today = datetime.now(ZoneInfo("America/New_York")).replace(hour=12)
        ts = int(today.timestamp())

        closed = [
            {"realizedPnl": -15.0, "timestamp": ts},
            {"realizedPnl": 8.0, "timestamp": ts},
            {"realizedPnl": -3.0, "timestamp": ts},
        ]
        mock_resp = self._mock_urlopen(closed)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            loss = api.get_daily_loss()
            # -15 + 8 + (-3) = -10
            assert loss == pytest.approx(-10.0, abs=0.01)

    def test_get_daily_loss_empty(self):
        """get_daily_loss returns 0 when no closed positions."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen([])
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            assert api.get_daily_loss() == 0.0

    def test_http_error_raises(self):
        """HTTP errors propagate from _get."""
        from unittest.mock import patch
        from urllib.error import HTTPError

        from trading.data_api import DataAPIClient

        with patch(
            "trading.data_api.urlopen",
            side_effect=HTTPError(None, 500, "Server Error", {}, None),
        ):
            api = DataAPIClient(wallet="0xtest")
            with pytest.raises(HTTPError):
                api.get_positions()

    def test_get_activity_passes_start_ts(self):
        """get_activity includes start param in URL."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        mock_resp = self._mock_urlopen([])
        with patch("trading.data_api.urlopen", return_value=mock_resp) as mock_url:
            api = DataAPIClient(wallet="0xtest")
            api.get_activity(start_ts="2026-03-16T05:00:00Z")
            url = mock_url.call_args[0][0].full_url
            assert "start=2026-03-16T05" in url

    def test_get_closed_positions(self):
        """get_closed_positions returns list."""
        from unittest.mock import patch

        from trading.data_api import DataAPIClient

        closed = [{"conditionId": "0xclosed", "realizedPnl": 42.0}]
        mock_resp = self._mock_urlopen(closed)
        with patch("trading.data_api.urlopen", return_value=mock_resp):
            api = DataAPIClient(wallet="0xtest")
            result = api.get_closed_positions()
            assert len(result) == 1
            assert result[0]["realizedPnl"] == 42.0


# ==================================================================
# 10. TP Tracking
# ==================================================================


class TestTPTracking:
    """Test tp_tracking table operations."""

    def test_record_and_check_not_taken(self, tmp_db):
        """After recording, TP should not be marked as taken yet."""
        from trading.data_api import has_tp_been_taken, record_tp_tracking

        record_tp_tracking("cond_001", 100.0, 0.30, db_path=tmp_db)
        assert has_tp_been_taken("cond_001", db_path=tmp_db) is False

    def test_mark_tp_taken(self, tmp_db):
        """After marking TP taken, has_tp_been_taken returns True."""
        from trading.data_api import has_tp_been_taken, mark_tp_taken, record_tp_tracking

        record_tp_tracking("cond_002", 100.0, 0.25, db_path=tmp_db)
        mark_tp_taken("cond_002", "sell_order_123", db_path=tmp_db)
        assert has_tp_been_taken("cond_002", db_path=tmp_db) is True

    def test_tp_not_taken_unknown_condition(self, tmp_db):
        """Unknown condition ID returns False (not tracked, not taken)."""
        from trading.data_api import has_tp_been_taken

        assert has_tp_been_taken("cond_unknown", db_path=tmp_db) is False

    def test_duplicate_record_ignored(self, tmp_db):
        """INSERT OR IGNORE prevents duplicates."""
        from trading.data_api import record_tp_tracking

        record_tp_tracking("cond_dup", 100.0, 0.30, db_path=tmp_db)
        # Should not raise
        record_tp_tracking("cond_dup", 200.0, 0.50, db_path=tmp_db)

        # Verify original values preserved
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT original_size, entry_price FROM tp_tracking WHERE condition_id = ?",
            ["cond_dup"],
        ).fetchone()
        conn.close()
        assert row[0] == pytest.approx(100.0)  # Original, not 200
        assert row[1] == pytest.approx(0.30)  # Original, not 0.50

    def test_tp_tracking_table_created_lazily(self, tmp_db):
        """init_tp_tracking creates table if it doesn't exist."""
        from trading.data_api import init_tp_tracking

        # Drop the table if it exists (SCHEMA_SQL may have created it)
        conn = sqlite3.connect(tmp_db)
        conn.execute("DROP TABLE IF EXISTS tp_tracking")
        conn.commit()
        conn.close()

        init_tp_tracking(db_path=tmp_db)

        conn = sqlite3.connect(tmp_db)
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tp_tracking'"
            ).fetchall()
        ]
        conn.close()
        assert "tp_tracking" in tables

    def test_mark_tp_records_order_id(self, tmp_db):
        """mark_tp_taken stores the sell order ID and timestamp."""
        from trading.data_api import mark_tp_taken, record_tp_tracking

        record_tp_tracking("cond_ts", 50.0, 0.10, db_path=tmp_db)
        mark_tp_taken("cond_ts", "order_xyz", db_path=tmp_db)

        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT tp_taken_at, tp_sell_order_id FROM tp_tracking WHERE condition_id = ?",
            ["cond_ts"],
        ).fetchone()
        conn.close()
        assert row[0] is not None  # timestamp set
        assert row[1] == "order_xyz"


# ==================================================================
# 11. Risk Monitor Live Mode (Data API)
# ==================================================================


class TestRiskMonitorLive:
    """Test _monitor_live and can_trade with mode parameter."""

    LIVE_POSITIONS = [
        {
            "conditionId": "cond_live_1",
            "size": 100.0,
            "avgPrice": 0.20,
            "curPrice": 0.35,
            "currentValue": 35.0,
            "outcome": "YES",
            "tokenId": "tok_live_1",
        },
        {
            "conditionId": "cond_live_2",
            "size": 50.0,
            "avgPrice": 0.30,
            "curPrice": 0.25,
            "currentValue": 12.5,
            "outcome": "NO",
            "tokenId": "tok_live_2",
        },
    ]

    def test_monitor_all_dry_uses_db(self, pm):
        """monitor_all(dry_run=True) uses _monitor_dry (DB positions)."""
        from unittest.mock import patch

        monitor = RiskMonitor(position_mgr=pm)

        with patch.object(monitor, "_monitor_dry", return_value=[]) as mock_dry:
            with patch.object(monitor, "_monitor_live") as mock_live:
                monitor.monitor_all(dry_run=True)
                mock_dry.assert_called_once()
                mock_live.assert_not_called()

    def test_monitor_all_live_uses_data_api(self, pm):
        """monitor_all(dry_run=False) uses _monitor_live (Data API)."""
        from unittest.mock import patch

        monitor = RiskMonitor(position_mgr=pm)

        with patch.object(monitor, "_monitor_live", return_value=[]) as mock_live:
            with patch.object(monitor, "_monitor_dry") as mock_dry:
                monitor.monitor_all(dry_run=False)
                mock_live.assert_called_once()
                mock_dry.assert_not_called()

    def test_monitor_live_fallback_on_error(self, pm):
        """monitor_all(dry_run=False) falls back to _monitor_dry on Data API error."""
        from unittest.mock import patch

        monitor = RiskMonitor(position_mgr=pm)

        with patch.object(monitor, "_monitor_live", side_effect=Exception("API down")):
            with patch.object(monitor, "_monitor_dry", return_value=[]) as mock_dry:
                monitor.monitor_all(dry_run=False)
                mock_dry.assert_called_once_with(None, dry_run=False)

    def test_monitor_live_hold(self, tmp_db):
        """_monitor_live returns hold when price is within bounds."""
        from unittest.mock import MagicMock, patch

        from trading.data_api import record_tp_tracking

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        # Record TP tracking but don't take it
        record_tp_tracking("cond_live_1", 100.0, 0.20, db_path=tmp_db)

        mock_api = MagicMock()
        mock_api.get_positions.return_value = [self.LIVE_POSITIONS[0]]

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            with patch("trading.data_api.has_tp_been_taken", return_value=False):
                results = monitor._monitor_live()

        assert len(results) == 1
        assert results[0]["action"] == "hold"
        assert results[0]["condition_id"] == "cond_live_1"

    def test_monitor_live_resolved_high(self, tmp_db):
        """_monitor_live detects resolution when price >= 0.95."""
        from unittest.mock import MagicMock, patch

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        resolved_pos = dict(self.LIVE_POSITIONS[0])
        resolved_pos["curPrice"] = 0.97

        mock_api = MagicMock()
        mock_api.get_positions.return_value = [resolved_pos]

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            results = monitor._monitor_live()

        assert len(results) == 1
        assert results[0]["action"] == "resolved"

    def test_monitor_live_resolved_low(self, tmp_db):
        """_monitor_live detects resolution when price <= 0.05."""
        from unittest.mock import MagicMock, patch

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        resolved_pos = dict(self.LIVE_POSITIONS[0])
        resolved_pos["curPrice"] = 0.03

        mock_api = MagicMock()
        mock_api.get_positions.return_value = [resolved_pos]

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            results = monitor._monitor_live()

        assert len(results) == 1
        assert results[0]["action"] == "resolved"

    def test_monitor_live_tp_triggered(self, tmp_db):
        """_monitor_live triggers TP when price >= 3x entry and TP not taken."""
        from unittest.mock import MagicMock, patch

        from trading.data_api import record_tp_tracking

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        # Position at 3x entry price (0.20 * 3 = 0.60)
        tp_pos = dict(self.LIVE_POSITIONS[0])
        tp_pos["curPrice"] = 0.65  # Above 3x entry

        record_tp_tracking("cond_live_1", 100.0, 0.20, db_path=tmp_db)

        mock_api = MagicMock()
        mock_api.get_positions.return_value = [tp_pos]

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            with patch("trading.data_api.has_tp_been_taken", return_value=False):
                with patch.object(
                    monitor, "_execute_live_tp", return_value={"status": "exited", "pnl": 22.5}
                ) as mock_tp:
                    results = monitor._monitor_live()

        assert len(results) == 1
        assert results[0]["action"] == "tp_partial"
        mock_tp.assert_called_once_with("cond_live_1", "tok_live_1", 100.0, 0.20, 0.65)

    def test_monitor_live_tp_already_taken(self, tmp_db):
        """_monitor_live holds when price >= 3x but TP already taken (runners ride)."""
        from unittest.mock import MagicMock, patch

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        tp_pos = dict(self.LIVE_POSITIONS[0])
        tp_pos["curPrice"] = 0.65

        mock_api = MagicMock()
        mock_api.get_positions.return_value = [tp_pos]

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            with patch("trading.data_api.has_tp_been_taken", return_value=True):
                results = monitor._monitor_live()

        assert len(results) == 1
        assert results[0]["action"] == "hold"

    def test_monitor_live_skips_zero_size(self, tmp_db):
        """_monitor_live skips positions with size=0."""
        from unittest.mock import MagicMock, patch

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        zero_pos = dict(self.LIVE_POSITIONS[0])
        zero_pos["size"] = 0

        mock_api = MagicMock()
        mock_api.get_positions.return_value = [zero_pos]

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            results = monitor._monitor_live()

        assert len(results) == 0

    def test_monitor_live_empty_positions(self, tmp_db):
        """_monitor_live returns empty list when no positions."""
        from unittest.mock import MagicMock, patch

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        mock_api = MagicMock()
        mock_api.get_positions.return_value = []

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            results = monitor._monitor_live()

        assert results == []

    def test_monitor_live_uses_price_fetcher(self, tmp_db):
        """_monitor_live overrides curPrice with price_fetcher when available."""
        from unittest.mock import MagicMock, patch

        monitor = RiskMonitor(position_mgr=PositionManager(db_path=tmp_db))

        mock_api = MagicMock()
        mock_api.get_positions.return_value = [self.LIVE_POSITIONS[0]]

        def mock_fetcher(token_id):
            return 0.97  # resolved price from CLOB

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            results = monitor._monitor_live(price_fetcher=mock_fetcher)

        # Should detect resolution at 0.97
        assert len(results) == 1
        assert results[0]["action"] == "resolved"


# ==================================================================
# 12. Risk Limits Mode Parameter
# ==================================================================


class TestRiskLimitsMode:
    """Test can_trade and check_daily_loss with mode parameter."""

    def test_can_trade_dry_mode_default(self, risk_limits):
        """can_trade() defaults to dry mode (no Data API call)."""
        allowed, reason = risk_limits.can_trade()
        assert allowed is True
        assert reason == "ok"

    def test_can_trade_dry_mode_explicit(self, risk_limits):
        """can_trade(mode='dry') uses exits table."""
        allowed, reason = risk_limits.can_trade(mode="dry")
        assert allowed is True

    def test_can_trade_live_mode_uses_data_api(self, risk_limits):
        """can_trade(mode='live') calls Data API for daily loss."""
        from unittest.mock import MagicMock, patch

        mock_api = MagicMock()
        mock_api.get_daily_loss.return_value = -50.0  # Within limit

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            allowed, reason = risk_limits.can_trade(mode="live")

        assert allowed is True
        mock_api.get_daily_loss.assert_called_once()

    def test_can_trade_live_mode_blocked_by_loss(self, risk_limits):
        """can_trade(mode='live') blocks when Data API loss exceeds cap."""
        from unittest.mock import MagicMock, patch

        mock_api = MagicMock()
        mock_api.get_daily_loss.return_value = -600.0  # Exceeds -$500 default

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            allowed, reason = risk_limits.can_trade(mode="live")

        assert allowed is False
        assert "daily loss" in reason

    def test_check_daily_loss_live_fallback_on_error(self, risk_limits):
        """check_daily_loss(mode='live') falls back to DB on Data API error."""
        from unittest.mock import patch

        with patch(
            "trading.data_api.DataAPIClient",
            side_effect=Exception("Network error"),
        ):
            # Should fall through to DB path (exits table is empty -> ok)
            allowed, reason = risk_limits.check_daily_loss(mode="live")
            assert allowed is True

    def test_check_daily_loss_dry_never_calls_api(self, risk_limits):
        """check_daily_loss(mode='dry') never touches Data API."""
        from unittest.mock import patch

        with patch("trading.data_api.DataAPIClient") as mock_cls:
            allowed, reason = risk_limits.check_daily_loss(mode="dry")
            mock_cls.assert_not_called()
            assert allowed is True


# ==================================================================
# 13. Equity Data API Integration
# ==================================================================


class TestEquityDataAPI:
    """Test equity.py Data API path for live mode."""

    def test_equity_uses_data_api_positions(self, tmp_db):
        """get_effective_bankroll uses Data API for position values when available."""
        from unittest.mock import MagicMock, patch

        api_positions = [
            {"size": 100.0, "avgPrice": 0.30, "currentValue": 35.0},
            {"size": 50.0, "avgPrice": 0.20, "currentValue": 12.0},
        ]
        mock_api = MagicMock()
        mock_api.get_positions.return_value = api_positions

        with patch("trading.data_api.DataAPIClient", return_value=mock_api):
            from trading.equity import get_effective_bankroll

            equity = get_effective_bankroll(client=None, db_path=tmp_db)
            # open_positions_mkt_value should be 35 + 12 = 47
            assert equity["open_positions_mkt_value"] == pytest.approx(47.0, abs=0.01)
            # n_open_positions should be 2
            assert equity["n_open_positions"] == 2

    def test_equity_falls_back_to_db(self, tmp_db):
        """get_effective_bankroll falls back to DB when Data API fails."""
        from unittest.mock import patch

        with patch(
            "trading.data_api.DataAPIClient",
            side_effect=Exception("API unreachable"),
        ):
            from trading.equity import get_effective_bankroll

            equity = get_effective_bankroll(client=None, db_path=tmp_db)
            # Should still return valid equity with DB fallback (no positions)
            assert "effective_bankroll" in equity
            assert equity["n_open_positions"] == 0
