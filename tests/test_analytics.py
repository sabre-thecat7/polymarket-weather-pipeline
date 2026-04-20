"""Tests for v2/analytics.py — reusable analytics engine."""

import sqlite3

import pytest


@pytest.fixture()
def analytics_db(tmp_path, monkeypatch):
    """Create temp DB with mm_fill_log, mm_quote_log, mm_positions, mm_pnl_daily."""
    db_path = str(tmp_path / "trading.db")
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE mm_fill_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT, city TEXT, bucket TEXT, side TEXT, quote_side TEXT,
            fill_price REAL, fill_size_usd REAL, fill_shares REAL,
            fair_value REAL, model_edge REAL, quote_mode TEXT,
            signal_source TEXT, calibrated_prob REAL,
            best_bid REAL, best_ask REAL, market_mid REAL, market_spread REAL,
            seconds_since_metar REAL, metar_temp_at_fill REAL,
            seconds_since_nwp REAL,
            inventory_net_bucket REAL, inventory_gross_city REAL, inventory_gross_total REAL,
            is_rt_matched INTEGER DEFAULT 0, rt_partner_id INTEGER,
            pnl REAL, mode TEXT DEFAULT 'dry'
        );
        CREATE TABLE mm_quote_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT, city TEXT, market_date TEXT, bucket TEXT, quote_side TEXT,
            action TEXT, reason TEXT, price REAL, size_usd REAL,
            fair_value REAL, spread_posted REAL, inventory_net_bucket REAL,
            clob_order_id TEXT, mode TEXT DEFAULT 'dry'
        );
        CREATE TABLE mm_positions (
            id INTEGER PRIMARY KEY, city TEXT, market_date TEXT, bucket TEXT,
            cost_basis REAL, status TEXT, mode TEXT, created_at TEXT
        );
        CREATE TABLE mm_pnl_daily (
            date TEXT, mode TEXT, spread_pnl REAL, inventory_pnl REAL,
            rebate_income REAL, adverse_selection_cost REAL, net_pnl REAL,
            total_fills INTEGER, bid_fills INTEGER, ask_fills INTEGER,
            rt_matched INTEGER, fill_rate REAL, rt_completion_rate REAL,
            toxicity_rate REAL, avg_spread_captured REAL,
            lean_pnl REAL, symmetric_pnl REAL,
            max_inventory_gross REAL, avg_inventory_net REAL,
            total_volume REAL, quotes_posted INTEGER, quotes_pulled INTEGER,
            mm_bankroll_start REAL, mm_bankroll_end REAL,
            PRIMARY KEY (date, mode)
        );
    """)
    conn.commit()
    yield conn
    conn.close()


def _insert_fill(conn, **kwargs):
    """Helper to insert a fill with defaults."""
    defaults = {
        "ts": "2026-04-08 12:00:00",
        "city": "NYC",
        "bucket": "60-61",
        "side": "YES",
        "quote_side": "bid",
        "fill_price": 0.30,
        "fill_size_usd": 10,
        "fill_shares": 33.3,
        "fair_value": 0.35,
        "model_edge": 0.05,
        "quote_mode": "symmetric",
        "seconds_since_metar": 600,
        "seconds_since_nwp": 3600,
        "is_rt_matched": 0,
        "pnl": None,
        "mode": "dry",
        "calibrated_prob": 0.35,
    }
    defaults.update(kwargs)
    cols = ", ".join(defaults.keys())
    placeholders = ", ".join("?" for _ in defaults)
    conn.execute(
        f"INSERT INTO mm_fill_log ({cols}) VALUES ({placeholders})", list(defaults.values())
    )
    conn.commit()


def _insert_quote(conn, action="post", **kwargs):
    defaults = {
        "ts": "2026-04-08 12:00:00",
        "city": "NYC",
        "market_date": "2026-04-08",
        "bucket": "60-61",
        "quote_side": "bid",
        "action": action,
        "mode": "dry",
    }
    defaults.update(kwargs)
    cols = ", ".join(defaults.keys())
    placeholders = ", ".join("?" for _ in defaults)
    conn.execute(
        f"INSERT INTO mm_quote_log ({cols}) VALUES ({placeholders})", list(defaults.values())
    )
    conn.commit()


# ── P&L Decomposition Tests ────────────────────────────────────────


class TestPnlDecomposition:
    def test_empty(self, analytics_db):
        from v2.analytics import compute_pnl_decomposition

        result = compute_pnl_decomposition(analytics_db)
        assert result["net_pnl"] == 0.0
        assert result["total_fills"] == 0

    def test_rt_spread_pnl(self, analytics_db):
        from v2.analytics import compute_pnl_decomposition

        _insert_fill(analytics_db, is_rt_matched=1, pnl=2.50, quote_mode="symmetric")
        _insert_fill(analytics_db, is_rt_matched=1, pnl=1.80, quote_mode="symmetric")
        result = compute_pnl_decomposition(analytics_db)
        assert result["spread_pnl"] == 4.30
        assert result["rt_matched"] == 2

    def test_inventory_pnl(self, analytics_db):
        from v2.analytics import compute_pnl_decomposition

        _insert_fill(analytics_db, is_rt_matched=0, pnl=5.00)
        _insert_fill(analytics_db, is_rt_matched=0, pnl=-2.00)
        result = compute_pnl_decomposition(analytics_db)
        assert result["inventory_pnl"] == 3.00
        assert result["spread_pnl"] == 0.0

    def test_rebate_calculation(self, analytics_db):
        """Rebate = shares * 5% taker fee * p*(1-p) * 25% (official Polymarket formula)."""
        from v2.analytics import compute_pnl_decomposition

        # fill_price=0.30, shares=33.3
        # taker_fee = 33.3 * 0.05 * 0.30 * 0.70 = 33.3 * 0.05 * 0.21 = 0.3497
        # rebate = 0.3497 * 0.25 = 0.0874 → rounds to 0.09
        _insert_fill(analytics_db, fill_price=0.30, fill_shares=33.3, pnl=0)
        result = compute_pnl_decomposition(analytics_db)
        assert 0.07 < result["rebate_income"] < 0.11

    def test_adverse_selection(self, analytics_db):
        """Fills near METAR with negative P&L flagged as adverse selection cost."""
        from v2.analytics import compute_pnl_decomposition

        # Near METAR (60s < 300s window), lost money
        _insert_fill(analytics_db, seconds_since_metar=60, pnl=-3.00)
        # Far from METAR, lost money (NOT adverse selection)
        _insert_fill(analytics_db, seconds_since_metar=600, pnl=-2.00)
        result = compute_pnl_decomposition(analytics_db)
        assert result["adverse_selection_cost"] == 3.00  # only the near-METAR fill

    def test_lean_vs_symmetric_split(self, analytics_db):
        from v2.analytics import compute_pnl_decomposition

        _insert_fill(analytics_db, quote_mode="lean_strong", pnl=5.00)
        _insert_fill(analytics_db, quote_mode="lean_mild", pnl=2.00)
        _insert_fill(analytics_db, quote_mode="symmetric", pnl=1.00)
        result = compute_pnl_decomposition(analytics_db)
        assert result["lean_pnl"] == 7.00
        assert result["symmetric_pnl"] == 1.00

    def test_mode_isolation(self, analytics_db):
        from v2.analytics import compute_pnl_decomposition

        _insert_fill(analytics_db, mode="dry", pnl=10.0)
        _insert_fill(analytics_db, mode="live", pnl=-5.0)
        dry = compute_pnl_decomposition(analytics_db, mode="dry")
        live = compute_pnl_decomposition(analytics_db, mode="live")
        assert dry["net_pnl"] != live["net_pnl"]


# ── Fill Metrics Tests ─────────────────────────────────────────────


class TestFillMetrics:
    def test_fill_rate(self, analytics_db):
        from v2.analytics import compute_fill_metrics

        # 2 fills, 10 quotes posted
        _insert_fill(analytics_db, quote_side="bid")
        _insert_fill(analytics_db, quote_side="ask")
        for _ in range(10):
            _insert_quote(analytics_db, action="post")
        result = compute_fill_metrics(analytics_db)
        assert result["total_fills"] == 2
        assert result["bid_fills"] == 1
        assert result["ask_fills"] == 1
        assert result["quotes_posted"] == 10
        assert result["fill_rate"] == pytest.approx(0.2, abs=0.01)

    def test_rt_completion(self, analytics_db):
        from v2.analytics import compute_fill_metrics

        _insert_fill(analytics_db, is_rt_matched=1, pnl=1.0)
        _insert_fill(analytics_db, is_rt_matched=1, pnl=1.0)
        _insert_fill(analytics_db, is_rt_matched=0, pnl=-0.5)
        _insert_quote(analytics_db, action="post")
        result = compute_fill_metrics(analytics_db)
        # 2 RT fills out of 3 total. RT rate = (2*2)/3 = 1.33 — capped interpretation
        assert result["rt_completion_rate"] == pytest.approx(4 / 3, abs=0.01)

    def test_toxicity(self, analytics_db):
        from v2.analytics import compute_fill_metrics

        # 1 toxic fill (near METAR, lost money)
        _insert_fill(analytics_db, seconds_since_metar=60, pnl=-1.0)
        # 1 clean fill
        _insert_fill(analytics_db, seconds_since_metar=600, pnl=2.0)
        _insert_quote(analytics_db, action="post")
        result = compute_fill_metrics(analytics_db)
        assert result["toxicity_rate"] == pytest.approx(0.5, abs=0.01)


# ── Adverse Selection Tests ────────────────────────────────────────


class TestAdverseSelection:
    def test_detects_metar_fills(self, analytics_db):
        from v2.analytics import detect_adverse_selection

        _insert_fill(analytics_db, seconds_since_metar=30, pnl=-2.0)
        _insert_fill(analytics_db, seconds_since_metar=600, pnl=-1.0)
        results = detect_adverse_selection(analytics_db)
        assert len(results) == 1
        assert "metar" in results[0]["adverse_reason"]

    def test_empty_on_clean_data(self, analytics_db):
        from v2.analytics import detect_adverse_selection

        _insert_fill(analytics_db, seconds_since_metar=600, seconds_since_nwp=3600)
        results = detect_adverse_selection(analytics_db)
        assert len(results) == 0


# ── Model Quality Tests ────────────────────────────────────────────


class TestModelQuality:
    def test_calibration_curve(self, analytics_db):
        from v2.analytics import calibration_curve

        # 10 fills: 5 at prob=0.80 with 4 wins, 5 at prob=0.20 with 1 win
        for _ in range(4):
            _insert_fill(analytics_db, calibrated_prob=0.82, pnl=5.0)
        _insert_fill(analytics_db, calibrated_prob=0.85, pnl=-3.0)
        _insert_fill(analytics_db, calibrated_prob=0.15, pnl=8.0)
        for _ in range(4):
            _insert_fill(analytics_db, calibrated_prob=0.18, pnl=-1.0)
        result = calibration_curve(analytics_db, n_bins=5)
        assert len(result) == 2  # two populated bins
        # The high-prob bin should have ~80% win rate
        high_bin = [b for b in result if b["avg_predicted"] > 0.5][0]
        assert high_bin["actual_win_rate"] == pytest.approx(0.8, abs=0.01)

    def test_lean_vs_symmetric(self, analytics_db):
        from v2.analytics import lean_vs_symmetric

        _insert_fill(analytics_db, quote_mode="lean_strong", pnl=3.0)
        _insert_fill(analytics_db, quote_mode="lean_mild", pnl=2.0)
        _insert_fill(analytics_db, quote_mode="symmetric", pnl=0.5)
        result = lean_vs_symmetric(analytics_db)
        assert result["lean"]["n"] == 2
        assert result["lean"]["pnl"] == 5.0
        assert result["symmetric"]["n"] == 1
        assert result["lean_better"] is True

    def test_edge_vs_outcome(self, analytics_db):
        from v2.analytics import edge_vs_outcome

        _insert_fill(analytics_db, model_edge=0.03, pnl=1.0)
        _insert_fill(analytics_db, model_edge=0.08, pnl=3.0)
        _insert_fill(analytics_db, model_edge=0.15, pnl=-1.0)
        result = edge_vs_outcome(analytics_db, n_bins=3)
        assert len(result) == 3
        # Each bin should have 1 fill
        assert all(b["n"] == 1 for b in result)


# ── Slicer Tests ───────────────────────────────────────────────────


class TestSlicer:
    def test_slice_by_city(self, analytics_db):
        from v2.analytics import slice_by

        _insert_fill(analytics_db, city="NYC", pnl=5.0)
        _insert_fill(analytics_db, city="NYC", pnl=2.0)
        _insert_fill(analytics_db, city="London", pnl=-1.0)
        result = slice_by(analytics_db, dimension="city")
        assert len(result) == 2
        nyc = [r for r in result if r["value"] == "NYC"][0]
        assert nyc["n"] == 2
        assert nyc["pnl"] == 7.0

    def test_slice_by_tier(self, analytics_db):
        from v2.analytics import slice_by

        _insert_fill(analytics_db, fill_price=0.05, pnl=10.0)  # lotto
        _insert_fill(analytics_db, fill_price=0.30, pnl=2.0)  # core
        _insert_fill(analytics_db, fill_price=0.70, pnl=-1.0)  # expensive
        result = slice_by(analytics_db, dimension="tier")
        assert len(result) == 3
        lotto = [r for r in result if r["value"] == "lotto"][0]
        assert lotto["pnl"] == 10.0

    def test_slice_by_quote_mode(self, analytics_db):
        from v2.analytics import slice_by

        _insert_fill(analytics_db, quote_mode="symmetric", pnl=1.0)
        _insert_fill(analytics_db, quote_mode="lean_strong", pnl=3.0)
        result = slice_by(analytics_db, dimension="quote_mode")
        assert len(result) == 2


# ── Daily Rollup Tests ─────────────────────────────────────────────


class TestDailyRollup:
    def test_writes_to_pnl_daily(self, analytics_db):
        from v2.analytics import compute_daily_rollup

        _insert_fill(analytics_db, ts="2026-04-08 12:00:00", pnl=5.0, is_rt_matched=1)
        _insert_fill(analytics_db, ts="2026-04-08 13:00:00", pnl=-1.0, is_rt_matched=0)
        _insert_quote(analytics_db, ts="2026-04-08 12:00:00", action="post")
        result = compute_daily_rollup(analytics_db, date="2026-04-08")
        assert result is not None
        assert result["net_pnl"] > 0

        # Verify written to DB
        row = analytics_db.execute(
            "SELECT net_pnl FROM mm_pnl_daily WHERE date = '2026-04-08'"
        ).fetchone()
        assert row is not None
        assert row[0] > 0

    def test_upsert_overwrites(self, analytics_db):
        from v2.analytics import compute_daily_rollup

        _insert_fill(analytics_db, ts="2026-04-08 12:00:00", pnl=5.0)
        compute_daily_rollup(analytics_db, date="2026-04-08")
        # Add another fill and recompute
        _insert_fill(analytics_db, ts="2026-04-08 14:00:00", pnl=3.0)
        compute_daily_rollup(analytics_db, date="2026-04-08")
        # Should be one row, updated
        rows = analytics_db.execute(
            "SELECT COUNT(*) FROM mm_pnl_daily WHERE date = '2026-04-08'"
        ).fetchone()
        assert rows[0] == 1
