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
        """Daily loss cap = 5% of effective bankroll."""
        import config
        from trading.equity import get_effective_bankroll

        equity = get_effective_bankroll(client=None, db_path=tmp_db)
        expected_cap = -(config.LIVE_BANKROLL_START * config.LIVE_DAILY_LOSS_PCT)
        assert equity["daily_loss_cap"] == pytest.approx(expected_cap, abs=0.01)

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
