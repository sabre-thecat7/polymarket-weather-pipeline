"""
Tests for Wave 3 changes:
- #6: Market-price backtest using real snapshots
- #14: NWP staleness detection and auto-deweighting
- #15: Correlated position risk discount
- #16: Slippage model in backtester
"""

import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collectors.db import SCHEMA_SQL

STATION = "KLGA"
CITY = "NYC"
MODELS = ["gfs_seamless", "ecmwf_ifs025", "ncep_nbm_conus"]


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def tmp_db(tmp_path):
    """Create a temp DB with schema + synthetic data."""
    db_path = str(tmp_path / "test_wave3.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)

    today = datetime.now()
    for day_offset in range(60, 0, -1):
        date = (today - timedelta(days=day_offset)).strftime("%Y-%m-%d")
        fetch_ts = f"{date} 06:00:00"
        actual = 55.0 + np.random.normal(0, 3)

        conn.execute(
            "INSERT INTO station_daily (station, date, source, max_temp_f) VALUES (?, ?, 'iem', ?)",
            [STATION, date, actual],
        )

        for model in MODELS:
            for lh in [0, 24, 48]:
                forecast = actual + np.random.normal(0, 2)
                lh_fetch_ts = f"{date} {6 + lh // 24:02d}:00:00"
                conn.execute(
                    "INSERT INTO nwp_forecasts "
                    "(fetch_ts, model, valid_date, lead_hours, high_f, city) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [lh_fetch_ts, model, date, lh, forecast, CITY],
                )

        conn.execute(
            "INSERT INTO ensemble_forecasts "
            "(fetch_ts, model, valid_date, member_count, high_spread_f, city) "
            "VALUES (?, 'gfs_ensemble', ?, 30, ?, ?)",
            [fetch_ts, date, np.random.uniform(2, 6), CITY],
        )

    # ERA5 climatology
    for doy in range(1, 366):
        d = datetime(2024, 1, 1) + timedelta(days=doy - 1)
        date_str = d.strftime("2024-%m-%d")
        clim_temp = 55 + 20 * np.sin(2 * np.pi * (doy - 80) / 365)
        conn.execute(
            "INSERT INTO station_daily (station, date, source, max_temp_f) "
            "VALUES (?, ?, 'era5', ?)",
            [f"{STATION}_ERA5", date_str, clim_temp],
        )

    conn.commit()
    conn.close()
    return db_path


# ==================================================================
# #14: NWP staleness detection
# ==================================================================


class TestStalenessDetection:
    def test_fresh_models_return_1(self, tmp_db):
        """Recently-fetched models should have factor 1.0."""
        from models.bayesian_temp import BayesianTempModel

        # Insert very recent forecasts to guarantee freshness
        conn = sqlite3.connect(tmp_db)
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        today = datetime.now().strftime("%Y-%m-%d")
        for model_name in MODELS:
            conn.execute(
                "INSERT OR REPLACE INTO nwp_forecasts "
                "(fetch_ts, model, valid_date, lead_hours, high_f, city) "
                "VALUES (?, ?, ?, 0, 55.0, ?)",
                [now_ts, model_name, today, CITY],
            )
        conn.commit()
        conn.close()

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        forecasts = {m: 55.0 for m in MODELS}
        staleness = model.check_staleness(forecasts)

        for m in MODELS:
            assert staleness[m] == 1.0

    def test_stale_model_detected(self, tmp_db):
        """Models with old fetch_ts should be flagged stale."""
        from models.bayesian_temp import BayesianTempModel

        # Insert a model with very old data
        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO nwp_forecasts "
            "(fetch_ts, model, valid_date, lead_hours, high_f, city) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ["2020-01-01 00:00:00", "stale_model", "2020-01-01", 0, 50.0, CITY],
        )
        conn.commit()
        conn.close()

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        forecasts = {"stale_model": 55.0}
        staleness = model.check_staleness(forecasts)

        assert staleness["stale_model"] < 1.0  # Should be deweighted

    def test_staleness_inflates_sigma(self, tmp_db):
        """Stale models should inflate prediction uncertainty."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        model.fit()

        # Get a prediction date from training data
        data = model._load_training_data()
        test_obs = data[-1]
        forecasts = {m: test_obs[m] for m in model.models_used if m in test_obs}
        date = test_obs["date"]

        # Normal prediction
        pred_fresh = model.predict(forecasts, date, lead_hours=0)

        # Mock check_staleness to report all stale
        with patch.object(
            model,
            "check_staleness",
            return_value={m: 0.3 for m in forecasts},
        ):
            pred_stale = model.predict(forecasts, date, lead_hours=0)

        # Stale prediction should have wider posterior std
        assert pred_stale["posterior_std"] >= pred_fresh["posterior_std"]
        assert pred_stale["stale_models"] > 0


# ==================================================================
# #15: Correlated position risk discount
# ==================================================================


class TestCorrelationDiscount:
    def test_no_positions_returns_1(self, tmp_db):
        """No existing positions → discount factor = 1.0."""
        from trading.risk import RiskLimits

        rl = RiskLimits(db_path=tmp_db)
        discount = rl.correlation_discount("NYC", "2026-03-15")
        assert discount == 1.0

    def test_existing_positions_reduce_discount(self, tmp_db):
        """Existing same-date positions should reduce the discount."""
        from trading.positions import PositionManager
        from trading.risk import RiskLimits

        pm = PositionManager(db_path=tmp_db)
        rl = RiskLimits(position_mgr=pm)

        # Add a position for NYC on a specific date (using schema from SCHEMA_SQL)
        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO positions (city, market_date, bucket, side, shares, "
            "entry_price, cost_basis, tp_price, sl_price, status, "
            "condition_id, token_id) "
            "VALUES ('NYC', '2026-03-15', '52-53', 'YES', 100, 0.30, 30.0, "
            "0.60, 0.15, 'open', 'cond_1', 'tok_1')"
        )
        conn.commit()
        conn.close()

        discount = rl.correlation_discount("NYC", "2026-03-15")
        assert discount < 1.0
        assert discount > 0.0

        # Different city-date should still be 1.0
        discount_other = rl.correlation_discount("Chicago", "2026-03-15")
        assert discount_other == 1.0

    def test_more_positions_more_discount(self, tmp_db):
        """More correlated positions should produce stronger discount."""
        from trading.positions import PositionManager
        from trading.risk import RiskLimits

        pm = PositionManager(db_path=tmp_db)
        rl = RiskLimits(position_mgr=pm)

        conn = sqlite3.connect(tmp_db)
        for i in range(3):
            conn.execute(
                "INSERT INTO positions (city, market_date, bucket, side, shares, "
                "entry_price, cost_basis, tp_price, sl_price, status, "
                "condition_id, token_id) "
                f"VALUES ('NYC', '2026-03-15', '{50 + i * 2}-{51 + i * 2}', 'YES', "
                f"100, 0.30, 30.0, 0.60, 0.15, 'open', 'cond_{i}', 'tok_{i}')"
            )
        conn.commit()
        conn.close()

        discount = rl.correlation_discount("NYC", "2026-03-15")
        # 3 correlated positions: 1/(1 + 0.15*3) = 1/1.45 ≈ 0.69
        assert discount == pytest.approx(1 / (1 + 0.15 * 3), abs=0.01)


# ==================================================================
# #16: Slippage model
# ==================================================================


class TestSlippageModel:
    def test_slippage_constant_exists(self):
        """DEFAULT_SLIPPAGE_PCT should be defined in backtester."""
        from scripts.backtester import DEFAULT_SLIPPAGE_PCT

        assert DEFAULT_SLIPPAGE_PCT > 0
        assert DEFAULT_SLIPPAGE_PCT < 0.10  # Sanity: less than 10%

    def test_hrrr_backtest_includes_slippage(self):
        """HRRR backtest signals should include slippage fields."""
        from scripts.backtester import backtest_hrrr_morning

        fake_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 0,
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {
                "52-53": 0.10,
                "54-55": 0.75,
                "56-57": 0.10,
                "58-59": 0.05,
            },
            "market_prices": {
                "52-53": 0.08,
                "54-55": 0.20,
                "56-57": 0.10,
                "58-59": 0.05,
            },
            "hit": True,
        }

        signals = backtest_hrrr_morning(results=[fake_result])
        assert len(signals) == 1
        s = signals[0]
        assert "slippage" in s
        assert s["slippage"] > 0
        assert s["effective_entry"] > s["entry_price"]

    def test_slippage_reduces_pnl(self):
        """Slippage should reduce P&L compared to zero-slippage."""
        from scripts.backtester import backtest_hrrr_morning

        fake_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 0,
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {"54-55": 0.75, "52-53": 0.10, "56-57": 0.15},
            "market_prices": {"54-55": 0.20, "52-53": 0.08, "56-57": 0.10},
            "hit": True,
        }

        signals = backtest_hrrr_morning(results=[fake_result])
        s = signals[0]
        # With slippage, effective entry is higher → lower payout on win
        no_slip_pnl = (1.0 - s["entry_price"]) * s["size_usd"]
        assert s["pnl"] < no_slip_pnl


# ==================================================================
# #6: Market-price backtest
# ==================================================================


class TestMarketPriceBacktest:
    def test_returns_list(self):
        """backtest_market_price should return a list."""
        from scripts.backtester import backtest_market_price

        trades = backtest_market_price(results=[], cities=["NYC"])
        assert isinstance(trades, list)
        assert len(trades) == 0

    def test_finds_trades_with_edge(self):
        """Should identify trades with positive edge vs market."""
        from scripts.backtester import backtest_market_price

        fake_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 0,
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {
                "52-53": 0.05,
                "54-55": 0.60,  # Model says 60%
                "56-57": 0.20,
                "58-59": 0.15,
            },
            "market_prices": {
                "52-53": 0.08,
                "54-55": 0.30,  # Market says 30% → edge = 30%
                "56-57": 0.25,
                "58-59": 0.10,
            },
        }

        trades = backtest_market_price(results=[fake_result], min_edge=0.05)
        assert len(trades) >= 1
        # The 54-55 bucket should have been traded (60% - 30% = 30% edge)
        t55 = [t for t in trades if t["bucket"] == "54-55"]
        assert len(t55) == 1
        assert t55[0]["won"] is True
        assert t55[0]["pnl"] > 0

    def test_skips_low_edge(self):
        """Should skip trades below min_edge."""
        from scripts.backtester import backtest_market_price

        fake_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 0,
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {"54-55": 0.35, "56-57": 0.30, "52-53": 0.35},
            "market_prices": {"54-55": 0.33, "56-57": 0.30, "52-53": 0.35},
        }

        # Edge is only ~2% — should be filtered at 5%
        trades = backtest_market_price(results=[fake_result], min_edge=0.05)
        assert len(trades) == 0

    def test_trade_includes_slippage(self):
        """Market-price trades should include slippage."""
        from scripts.backtester import backtest_market_price

        fake_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 0,
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {"54-55": 0.60, "56-57": 0.20, "52-53": 0.20},
            "market_prices": {"54-55": 0.30, "56-57": 0.15, "52-53": 0.15},
        }

        trades = backtest_market_price(results=[fake_result])
        if trades:
            t = trades[0]
            assert t["slippage"] > 0
            assert t["effective_entry"] > t["mkt_price"]
