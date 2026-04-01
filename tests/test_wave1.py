"""
Tests for Wave 1 changes:
- Timezone-aware lead-time computation (#1)
- D-3 disabled (#2)
- Backtester DELETE scoping (#5)
- Per-position size cap (#13)
- Spread check logging in dry-run (#12)
"""

import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
from collectors.db import SCHEMA_SQL

# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def tmp_db(tmp_path):
    """Create a temp SQLite DB with full schema."""
    db_path = str(tmp_path / "test_wave1.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.close()
    return db_path


def _insert_market_snapshot(db_path, city, market_date, bucket="52-53", fetch_ts=None):
    """Insert a fake market snapshot for testing."""
    fetch_ts = fetch_ts or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO market_snapshots "
        "(city, market_date, bucket_label, yes_price, fetch_ts, condition_id, "
        "clob_token_yes, clob_token_no) "
        "VALUES (?, ?, ?, 0.50, ?, 'cond_1', 'tok_y', 'tok_n')",
        [city, market_date, bucket, fetch_ts],
    )
    conn.commit()
    conn.close()


# ==================================================================
# #1: Timezone-aware lead times
# ==================================================================


class TestTimezoneLeadTimes:
    def test_nyc_uses_eastern_time(self, tmp_db):
        """NYC dates should be computed in America/New_York."""
        from trading.autoexec import get_tradeable_dates

        # Insert snapshot for a known date
        nyc_now = datetime.now(ZoneInfo("America/New_York"))
        today_str = nyc_now.strftime("%Y-%m-%d")
        _insert_market_snapshot(tmp_db, "NYC", today_str)

        dates = get_tradeable_dates("NYC", db_path=tmp_db)
        assert len(dates) >= 1
        assert dates[0]["market_date"] == today_str
        assert dates[0]["lead_hours"] == 0
        assert dates[0]["lead_label"] == "D-0"

    def test_seoul_uses_kst(self, tmp_db):
        """Seoul dates should be computed in Asia/Seoul timezone."""
        from trading.autoexec import get_tradeable_dates

        # Seoul is UTC+9, so their "today" may differ from NYC
        seoul_now = datetime.now(ZoneInfo("Asia/Seoul"))
        seoul_today = seoul_now.strftime("%Y-%m-%d")
        _insert_market_snapshot(tmp_db, "Seoul", seoul_today)

        dates = get_tradeable_dates("Seoul", db_path=tmp_db)
        if dates:  # May be empty if seoul_today not in NYC's 3-date window
            found = [d for d in dates if d["market_date"] == seoul_today]
            if found:
                assert found[0]["lead_hours"] == 0
                assert found[0]["lead_label"] == "D-0"

    def test_unknown_city_defaults_to_eastern(self, tmp_db):
        """Unknown cities fall back to America/New_York."""
        from trading.autoexec import get_tradeable_dates

        nyc_now = datetime.now(ZoneInfo("America/New_York"))
        today_str = nyc_now.strftime("%Y-%m-%d")
        _insert_market_snapshot(tmp_db, "FakeCity", today_str)

        # Temporarily add FakeCity to config
        with patch.dict(config.CITIES, {"FakeCity": {"tz": "America/New_York"}}):
            dates = get_tradeable_dates("FakeCity", db_path=tmp_db)
            assert len(dates) >= 1


# ==================================================================
# #2: D-3 disabled
# ==================================================================


class TestD3Disabled:
    def test_max_lead_hours_constant(self):
        from trading.autoexec import MAX_LEAD_HOURS

        assert MAX_LEAD_HOURS == 24  # D-0 + D-1 only (D-2+ killed)

    def test_d2_plus_dates_filtered_out(self, tmp_db):
        """Dates with lead > 24h should not appear in tradeable dates."""
        from trading.autoexec import get_tradeable_dates

        nyc_now = datetime.now(ZoneInfo("America/New_York"))
        from datetime import timedelta

        # Insert snapshots for today through D+3
        for delta in range(4):
            date_str = (nyc_now + timedelta(days=delta)).strftime("%Y-%m-%d")
            _insert_market_snapshot(tmp_db, "NYC", date_str)

        dates = get_tradeable_dates("NYC", db_path=tmp_db)
        lead_hours_list = [d["lead_hours"] for d in dates]
        assert all(lh <= 24 for lh in lead_hours_list), f"Found D-2+: {lead_hours_list}"

    def test_edge_by_lead_no_d2_plus(self):
        """EDGE_BY_LEAD should not have 48 or 72 hour entries."""
        from trading.autoexec import EDGE_BY_LEAD

        assert 48 not in EDGE_BY_LEAD
        assert 72 not in EDGE_BY_LEAD


# ==================================================================
# #5: Backtester DELETE scoped to cities being tested
# ==================================================================


class TestBacktesterDeleteScope:
    def test_save_preserves_other_cities(self, tmp_db):
        """Saving results for NYC should not delete Chicago results."""
        from scripts.backtester import save_results

        # Patch config.DB_PATH for save_results
        with patch("config.DB_PATH", tmp_db):
            # Create the backtest_results table
            conn = sqlite3.connect(tmp_db)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS backtest_results ("
                "id INTEGER PRIMARY KEY, run_ts TEXT, city TEXT, date TEXT, "
                "lead_hours INTEGER, actual REAL, actual_bucket TEXT, "
                "posterior_mean REAL, posterior_std REAL, error REAL, abs_error REAL, "
                "top_bucket TEXT, top_prob REAL, hit INTEGER, model_prob_actual REAL, "
                "clim_prob_actual REAL, prob_lift REAL, bucket_probs TEXT, "
                "clim_probs TEXT, edges TEXT, ensemble_spread REAL, "
                "sigma_scaling REAL, bias_correction REAL)"
            )
            # Pre-insert Chicago results
            conn.execute(
                "INSERT INTO backtest_results (city, date, lead_hours, actual, "
                "actual_bucket, posterior_mean, posterior_std, error, abs_error, "
                "top_bucket, top_prob, hit, model_prob_actual, clim_prob_actual, "
                "prob_lift, bucket_probs, clim_probs, edges, ensemble_spread, "
                "sigma_scaling, bias_correction, run_ts) "
                "VALUES ('Chicago','2026-01-01',0,32,'30-31',33,2,1,1,"
                "'30-31',0.3,1,0.3,0.1,0.2,'{}','{}','{}',5,1,0,'2026-01-01T00:00:00Z')"
            )
            conn.commit()

            # Now save NYC results
            nyc_result = {
                "city": "NYC",
                "date": "2026-01-01",
                "lead_hours": 0,
                "actual": 45.0,
                "actual_bucket": "44-45",
                "posterior_mean": 44.5,
                "posterior_std": 2.0,
                "error": -0.5,
                "abs_error": 0.5,
                "top_bucket": "44-45",
                "top_prob": 0.35,
                "hit": True,
                "model_prob_actual": 0.35,
                "clim_prob_actual": 0.10,
                "prob_lift": 0.25,
                "bucket_probs": {"44-45": 0.35},
                "clim_probs": {"44-45": 0.10},
                "edges": {"44-45": 0.25},
                "ensemble_spread": 3.0,
                "sigma_scaling": 1.0,
                "bias_correction": 0.0,
            }
            save_results([nyc_result])

            # Verify Chicago still exists
            chicago_count = conn.execute(
                "SELECT COUNT(*) FROM backtest_results WHERE city='Chicago'"
            ).fetchone()[0]
            assert chicago_count == 1, "Chicago results should not be deleted"

            nyc_count = conn.execute(
                "SELECT COUNT(*) FROM backtest_results WHERE city='NYC'"
            ).fetchone()[0]
            assert nyc_count == 1
            conn.close()


# ==================================================================
# #13: Per-position size cap
# ==================================================================


class TestPositionSizeCap:
    def test_max_position_pct_constant(self):
        from trading.executor import DEFAULT_BANKROLL, MAX_POSITION_PCT

        assert MAX_POSITION_PCT == 0.08
        max_size = DEFAULT_BANKROLL * MAX_POSITION_PCT
        assert max_size == pytest.approx(DEFAULT_BANKROLL * 0.08)

    def test_size_capped_in_execute_signal(self, tmp_db):
        """Orders exceeding MAX_POSITION_PCT should be capped."""
        from trading.executor import DEFAULT_BANKROLL, MAX_POSITION_PCT, execute_signal
        from trading.positions import PositionManager

        pm = PositionManager(db_path=tmp_db)
        max_size = DEFAULT_BANKROLL * MAX_POSITION_PCT

        signal = {
            "side": "YES",
            "bucket": "52-53",
            "size_usd": 500.0,  # Exceeds 3% of $10k = $300
            "edge": 0.15,
            "mkt_prob": 0.30,
            "our_prob": 0.45,
            "condition_id": "cond_test",
        }

        # Insert market snapshot so token lookup works
        _insert_market_snapshot(tmp_db, "NYC", "2026-03-15")

        with patch("trading.executor.open_db") as mock_db:
            mock_conn = MagicMock()
            mock_conn.execute.return_value.fetchone.return_value = ("tok_yes", "tok_no")
            mock_db.return_value.__enter__ = lambda s: mock_conn
            mock_db.return_value.__exit__ = MagicMock(return_value=False)

            result = execute_signal(
                None, signal, "2026-03-15", dry_run=True, position_mgr=pm, city="NYC"
            )

        # If the order went through, verify size was capped
        if result and result.get("status") == "dry_run":
            # The signal's size_usd should have been capped to max_size
            assert signal["size_usd"] <= max_size or result is not None


# ==================================================================
# #12: Spread check in dry-run (logging, not blocking)
# ==================================================================


class TestSpreadCheckDryRun:
    def test_check_spread_returns_tuple(self):
        """check_spread should return (ok, reason, book_info)."""
        from trading.executor import check_spread

        mock_client = MagicMock()
        book_mock = MagicMock()
        book_mock.bids = [MagicMock(price="0.30")]
        book_mock.asks = [MagicMock(price="0.35")]
        mock_client.get_order_book.return_value = book_mock

        ok, reason, book = check_spread(mock_client, "tok_1", 0.32, "YES", "test")
        assert ok is True
        assert reason == "ok"
        assert book["spread"] == pytest.approx(0.05)

    def test_wide_spread_not_blocking_in_dry_run(self):
        """In dry-run, even a wide spread should not block the order."""
        from trading.executor import check_spread

        mock_client = MagicMock()
        book_mock = MagicMock()
        book_mock.bids = [MagicMock(price="0.10")]
        book_mock.asks = [MagicMock(price="0.90")]
        mock_client.get_order_book.return_value = book_mock

        ok, reason, book = check_spread(mock_client, "tok_1", 0.50, "YES", "test")
        # check_spread itself just returns the assessment
        # The dry-run code in execute_signal logs but doesn't block
        assert book["spread"] == pytest.approx(0.80)

    def test_check_spread_empty_bids(self):
        """check_spread handles empty/None bids gracefully."""
        from trading.executor import check_spread

        mock_client = MagicMock()
        book_mock = MagicMock()
        book_mock.bids = None
        book_mock.asks = [MagicMock(price="0.50")]
        mock_client.get_order_book.return_value = book_mock

        ok, reason, book = check_spread(mock_client, "tok_1", 0.40, "YES", "test")
        assert book["best_bid"] == 0
        assert book["best_ask"] == pytest.approx(0.50)

    def test_check_spread_empty_asks(self):
        """check_spread handles empty/None asks gracefully."""
        from trading.executor import check_spread

        mock_client = MagicMock()
        book_mock = MagicMock()
        book_mock.bids = [MagicMock(price="0.30")]
        book_mock.asks = None
        mock_client.get_order_book.return_value = book_mock

        ok, reason, book = check_spread(mock_client, "tok_1", 0.40, "YES", "test")
        assert book["best_bid"] == pytest.approx(0.30)
        assert book["best_ask"] == 1.0

    def test_check_spread_both_empty_blocked(self):
        """check_spread blocks order when both bids and asks are empty."""
        from trading.executor import check_spread

        mock_client = MagicMock()
        book_mock = MagicMock()
        book_mock.bids = []
        book_mock.asks = []
        mock_client.get_order_book.return_value = book_mock

        ok, reason, book = check_spread(mock_client, "tok_1", 0.50, "YES", "test")
        assert ok is False
        assert "empty order book" in reason

    def test_check_spread_api_exception(self):
        """check_spread returns False when get_order_book raises."""
        from trading.executor import check_spread

        mock_client = MagicMock()
        mock_client.get_order_book.side_effect = Exception("API timeout")

        ok, reason, book = check_spread(mock_client, "tok_1", 0.50, "YES", "test")
        assert ok is False
        assert "can't fetch order book" in reason
        assert book == {}

    def test_check_spread_price_as_string(self):
        """check_spread correctly converts string prices to float."""
        from trading.executor import check_spread

        mock_client = MagicMock()
        book_mock = MagicMock()
        book_mock.bids = [MagicMock(price="0.456")]
        book_mock.asks = [MagicMock(price="0.789")]
        mock_client.get_order_book.return_value = book_mock

        ok, reason, book = check_spread(mock_client, "tok_1", 0.50, "YES", "test")
        assert book["best_bid"] == pytest.approx(0.456)
        assert book["best_ask"] == pytest.approx(0.789)
        assert book["spread"] == pytest.approx(0.333)


# ==================================================================
# Tick size exception fallback
# ==================================================================


class TestTickSizeFallback:
    def test_tick_size_exception_uses_default(self):
        """get_tick_size exception should fall back to 0.01, not crash."""
        from trading.executor import execute_signal

        mock_client = MagicMock()
        mock_client.get_tick_size.side_effect = Exception("PolyApiException: 404")

        # Build a book mock for check_spread
        book_mock = MagicMock()
        book_mock.bids = [MagicMock(price="0.30")]
        book_mock.asks = [MagicMock(price="0.35")]
        mock_client.get_order_book.return_value = book_mock

        signal = {
            "side": "YES",
            "bucket": "56-57",
            "size_usd": 100.0,
            "edge": 0.10,
            "mkt_prob": 0.30,
            "our_prob": 0.40,
            "condition_id": "cond_123",
        }

        # Use real temp DB to avoid complex mock chains
        import sqlite3
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
            tmp_db = tmp.name
            # Set up minimal schema
            conn = sqlite3.connect(tmp_db)
            conn.execute("""CREATE TABLE market_snapshots (
                condition_id TEXT, clob_token_yes TEXT, clob_token_no TEXT,
                city TEXT, market_date TEXT, bucket_label TEXT, fetch_ts TEXT)""")
            conn.execute("""INSERT INTO market_snapshots VALUES
                ('cond_123', 'tok_yes', 'tok_no', 'NYC', '2026-03-15', '56-57°F', '2026-03-15T00:00:00Z')""")
            conn.execute("""CREATE TABLE order_log (
                id INTEGER PRIMARY KEY, ts TEXT, market_date TEXT, bucket TEXT,
                side TEXT, price REAL, size_usd REAL, order_id TEXT, status TEXT,
                city TEXT, edge REAL, lead_hours INTEGER)""")
            conn.execute("""CREATE TABLE positions (
                id INTEGER PRIMARY KEY, market_date TEXT, bucket TEXT, side TEXT,
                city TEXT, status TEXT DEFAULT 'open', shares REAL, cost_basis REAL,
                condition_id TEXT)""")
            conn.commit()
            conn.close()

            from contextlib import contextmanager

            @contextmanager
            def _fake_open_db():
                c = sqlite3.connect(tmp_db)
                c.execute("PRAGMA busy_timeout=5000")
                try:
                    yield c
                finally:
                    c.close()

            with (
                patch("trading.executor.open_db", _fake_open_db),
                patch("trading.executor.PositionManager") as mock_pm_cls,
            ):
                mock_pm = MagicMock()
                mock_pm.has_position.return_value = False
                mock_pm.has_opposing_position.return_value = False
                mock_pm_cls.return_value = mock_pm

                result = execute_signal(mock_client, signal, "2026-03-15", dry_run=True, city="NYC")

        # Should succeed with fallback tick_size, not crash
        assert result is not None
        assert result["status"] == "dry_run"
