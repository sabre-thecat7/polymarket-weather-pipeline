"""
Tests for Wave 2 changes:
- Walk-forward validation in backtester (#3)
- Forward-looking bias fix in bayesian_temp.py (#4)
  - _load_training_data respects as_of_date
  - _compute_rolling_bias uses as_of_date instead of datetime.now()
  - _calibrate_ensemble_delta respects as_of_date
- Real market buckets in backtester (#8)
- HRRR morning play backtest (#7)
"""

import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collectors.db import SCHEMA_SQL

# Shared constants
STATION = "KLGA"
CITY = "NYC"
MODELS = ["gfs_seamless", "ecmwf_ifs025", "ncep_nbm_conus"]
BASE_TEMP = 55.0


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def tmp_db(tmp_path):
    """Create a temp SQLite DB with full schema + synthetic training data."""
    db_path = str(tmp_path / "test_wave2.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)

    # Seed with 60 days of synthetic data ending yesterday
    today = datetime.now()
    for day_offset in range(60, 0, -1):
        date = (today - timedelta(days=day_offset)).strftime("%Y-%m-%d")
        fetch_ts = f"{date} 06:00:00"
        actual = BASE_TEMP + np.random.normal(0, 3)

        # Station daily (actual)
        conn.execute(
            "INSERT INTO station_daily (station, date, source, max_temp_f) VALUES (?, ?, 'iem', ?)",
            [STATION, date, actual],
        )

        # NWP forecasts for each model at each lead
        for model in MODELS:
            for lh in [0, 24, 48]:
                forecast = actual + np.random.normal(0, 2)
                # Vary fetch_ts by lead to avoid UNIQUE constraint
                lh_fetch_ts = f"{date} {6 + lh // 24:02d}:00:00"
                conn.execute(
                    "INSERT INTO nwp_forecasts "
                    "(fetch_ts, model, valid_date, lead_hours, high_f, city) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [lh_fetch_ts, model, date, lh, forecast, CITY],
                )

        # Ensemble forecasts
        conn.execute(
            "INSERT INTO ensemble_forecasts "
            "(fetch_ts, model, valid_date, member_count, high_spread_f, city) "
            "VALUES (?, 'gfs_ensemble', ?, 30, ?, ?)",
            [fetch_ts, date, np.random.uniform(2, 6), CITY],
        )

    # ERA5 climatology (one per calendar day, 365 days)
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


@contextmanager
def patched_backtester_db(db_path):
    """Route split-DB reads in backtester/model code to this single temp DB."""

    def connect(_tier="weather", **kwargs):
        conn = sqlite3.connect(db_path, **kwargs)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    with (
        patch("config.DB_PATH", db_path),
        patch("models.bayesian_temp.get_conn", side_effect=connect),
        patch("scripts.backtester.get_conn", side_effect=connect),
    ):
        yield


def heuristic_fit(original_fit):
    """Speed tests that only need fitted-model behavior, not selector economics."""

    def fit(self, *args, **kwargs):
        kwargs["ridge_alpha_mode"] = "heuristic"
        return original_fit(self, *args, **kwargs)

    return fit


# ==================================================================
# #4: Forward-looking bias fix — _load_training_data
# ==================================================================


class TestLoadTrainingDataCutoff:
    def test_no_cutoff_loads_all(self, tmp_db):
        """Without as_of_date, all training data is loaded."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        data = model._load_training_data()
        assert len(data) > 0
        dates = {d["date"] for d in data}
        assert len(dates) >= 50  # We seeded 60 days

    def test_cutoff_excludes_future(self, tmp_db):
        """as_of_date should exclude data on or after that date."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        all_data = model._load_training_data()
        all_dates = sorted({d["date"] for d in all_data})

        # Cut at the midpoint
        mid_date = all_dates[len(all_dates) // 2]
        cut_data = model._load_training_data(as_of_date=mid_date)
        cut_dates = {d["date"] for d in cut_data}

        # No date in cut_data should be >= mid_date
        assert all(d < mid_date for d in cut_dates)
        # Should be strictly fewer observations
        assert len(cut_data) < len(all_data)

    def test_early_cutoff_returns_empty(self, tmp_db):
        """Cutting before all data should return empty."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        data = model._load_training_data(as_of_date="2020-01-01")
        assert len(data) == 0


# ==================================================================
# #4: Forward-looking bias fix — _compute_rolling_bias
# ==================================================================


class TestRollingBiasFix:
    def test_rolling_bias_uses_as_of_date(self, tmp_db):
        """Rolling bias with as_of_date should not peek at future data."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)

        # Fit with full data first to get residuals
        model.fit()

        # Manually call _compute_rolling_bias with an as_of_date
        residuals = np.random.normal(0, 1, model.n_samples)
        dates_leads = model._training_data["dates_leads"]
        leads = model._training_data["leads"]

        # Get a date in the middle of our data
        all_dates = sorted({dl[0] for dl in dates_leads})
        mid_date = all_dates[len(all_dates) // 2]

        model._compute_rolling_bias(residuals, dates_leads, leads, as_of_date=mid_date)

        # The rolling bias should only consider dates in the window before mid_date
        # (not dates after mid_date). It should have computed something.
        # Just check it runs without error and produces results.
        from models.bayesian_temp import LEAD_HOURS

        for lh in LEAD_HOURS:
            assert lh in model.rolling_bias


# ==================================================================
# #4: Forward-looking bias fix — fit with as_of_date
# ==================================================================


class TestFitAsOfDate:
    def test_fit_with_as_of_date(self, tmp_db):
        """Model should fit successfully with an as_of_date cutoff."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)

        # Get dates to find a reasonable cutoff
        data = model._load_training_data()
        all_dates = sorted({d["date"] for d in data})

        # Use a cutoff that leaves enough data to fit (~30 days minimum)
        cutoff = all_dates[-20]  # Leave 20 days out

        model.fit(as_of_date=cutoff)
        assert model.is_fitted
        assert model.n_samples > 0

        # The model should have fewer samples than a full fit
        full_model = BayesianTempModel(city=CITY, db_path=tmp_db)
        full_model.fit()
        assert model.n_samples < full_model.n_samples

    def test_fit_too_early_raises(self, tmp_db):
        """Fitting with too-early cutoff should raise RuntimeError."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)

        with pytest.raises(RuntimeError):
            model.fit(as_of_date="2020-01-01")


# ==================================================================
# Story 15: Ridge alpha walk-forward selection metadata
# ==================================================================


class TestRidgeAlphaSelection:
    def test_fit_sets_ridge_alpha_metadata(self, tmp_db):
        """fit() should select and persist global/per-lead ridge alpha metadata in memory."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        model.fit()

        assert model.ridge_alpha_global > 0
        assert model.ridge_alpha_best_global > 0
        assert model.ridge_alpha_fold_count_global >= 0
        assert isinstance(model.ridge_alpha_by_lead, dict)
        assert isinstance(model.ridge_alpha_cv_mse_by_lead, dict)
        assert isinstance(model.ridge_alpha_best_by_lead, dict)
        assert isinstance(model.ridge_alpha_fold_count_by_lead, dict)
        if model.ridge_alpha_cv_mse_global is not None:
            assert model.ridge_alpha_cv_mse_global >= 0

    def test_save_load_preserves_ridge_alpha_metadata(self, tmp_db):
        """save_state/load_state should round-trip ridge alpha selection metadata."""
        from models.bayesian_temp import BayesianTempModel

        m1 = BayesianTempModel(city=CITY, db_path=tmp_db)
        m1.fit()
        m1.save_state()

        m2 = BayesianTempModel(city=CITY, db_path=tmp_db)
        assert m2.load_state() is True

        assert m2.ridge_alpha_global == pytest.approx(m1.ridge_alpha_global)
        assert m2.ridge_alpha_best_global == pytest.approx(m1.ridge_alpha_best_global)
        assert m2.ridge_alpha_fold_count_global == m1.ridge_alpha_fold_count_global
        assert m2.ridge_alpha_by_lead.keys() == m1.ridge_alpha_by_lead.keys()
        for lh, alpha in m1.ridge_alpha_by_lead.items():
            assert m2.ridge_alpha_by_lead[lh] == pytest.approx(alpha)
        assert m2.ridge_alpha_best_by_lead.keys() == m1.ridge_alpha_best_by_lead.keys()
        for lh, alpha in m1.ridge_alpha_best_by_lead.items():
            assert m2.ridge_alpha_best_by_lead[lh] == pytest.approx(alpha)

    def test_fit_heuristic_mode_sets_mode_metadata(self, tmp_db):
        """fit(..., ridge_alpha_mode='heuristic') should keep heuristic mode metadata."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY, db_path=tmp_db)
        model.fit(ridge_alpha_mode="heuristic")

        assert model.ridge_alpha_mode == "heuristic"
        assert model.ridge_alpha_global > 0
        assert model.ridge_alpha_best_global == pytest.approx(model.ridge_alpha_global)
        assert model.ridge_alpha_cv_mse_global is None
        assert model.ridge_alpha_selection_reason_global == "heuristic"

    def test_walkforward_frontier_records_mean_stderr_and_fold_count(self):
        """Walk-forward selector should emit per-alpha frontier stats for Story 21."""
        from models.bayesian_temp import BayesianTempModel

        X_aug = np.array(
            [
                [1.0, 0.1],
                [1.0, 0.2],
                [1.0, 0.3],
                [1.0, 0.4],
                [1.0, 0.5],
                [1.0, 0.6],
                [1.0, 0.7],
                [1.0, 0.8],
            ],
            dtype=float,
        )
        y = np.array([1.0, 1.1, 1.2, 1.35, 1.5, 1.65, 1.8, 1.95], dtype=float)
        dates = [
            "2026-01-01",
            "2026-01-01",
            "2026-01-02",
            "2026-01-02",
            "2026-01-03",
            "2026-01-03",
            "2026-01-04",
            "2026-01-04",
        ]

        frontier, folds = BayesianTempModel._select_ridge_alpha_walkforward(
            X_aug,
            y,
            dates,
            alphas=[0.1, 1.0],
            min_train_rows=2,
        )

        assert folds >= 1
        assert set(frontier.keys()) == {0.1, 1.0}
        for stats in frontier.values():
            assert stats["mean_mse"] >= 0
            assert stats["stderr_mse"] >= 0
            assert stats["fold_count"] >= 1
            assert stats["eval_rows"] >= 1

    def test_selector_coef_envelope_enforces_dispatch_thresholds(self):
        """Selector envelope should pass stable coefficients and block unstable ones."""
        from models.bayesian_temp import BayesianTempModel

        passes, metrics = BayesianTempModel._selector_coef_envelope(
            {
                0: {"gfs": 0.25, "ecmwf": 0.18},
                24: {"gfs": 0.22, "ecmwf": 0.15},
            }
        )
        assert passes is True
        assert metrics["worst_weight_dispatched"] is not None

        fails, fail_metrics = BayesianTempModel._selector_coef_envelope(
            {
                0: {"gfs": -2.5, "ecmwf": -1.8},
                24: {"gfs": -1.9, "ecmwf": -1.4},
            }
        )
        assert fails is False
        assert fail_metrics["worst_weight_dispatched"] is not None
        assert fail_metrics["worst_weight_dispatched"] < 0

    def test_constrained_selector_prefers_regularized_alpha_within_band(self):
        """Within the admissible band, choose the most regularized alpha that passes coef checks."""
        from models.bayesian_temp import BayesianTempModel

        frontier = {
            0.1: {"mean_mse": 1.00, "stderr_mse": 0.0, "fold_count": 6.0, "eval_rows": 60.0},
            1.0: {"mean_mse": 1.01, "stderr_mse": 0.0, "fold_count": 6.0, "eval_rows": 60.0},
            10.0: {"mean_mse": 1.04, "stderr_mse": 0.0, "fold_count": 6.0, "eval_rows": 60.0},
        }

        selection = BayesianTempModel._select_constrained_ridge_alpha(
            frontier,
            min_required_folds=5,
            min_rel_mse_tolerance=0.01,
            max_rel_mse_tolerance=0.03,
            stderr_multiplier=1.0,
            coef_eval=lambda alpha: (alpha >= 1.0, {}),
        )

        assert selection["status"] == "selected"
        assert selection["best_alpha"] == pytest.approx(0.1)
        assert selection["selected_alpha"] == pytest.approx(1.0)
        assert selection["reason"] == "coef_constrained"

    def test_constrained_selector_band_fallback_when_no_alpha_passes_envelope(self):
        """If no admissible alpha passes coef checks, pick the most regularized alpha in-band."""
        from models.bayesian_temp import BayesianTempModel

        frontier = {
            0.1: {"mean_mse": 1.00, "stderr_mse": 0.0, "fold_count": 6.0, "eval_rows": 60.0},
            1.0: {"mean_mse": 1.01, "stderr_mse": 0.0, "fold_count": 6.0, "eval_rows": 60.0},
            10.0: {"mean_mse": 1.04, "stderr_mse": 0.0, "fold_count": 6.0, "eval_rows": 60.0},
        }

        selection = BayesianTempModel._select_constrained_ridge_alpha(
            frontier,
            min_required_folds=5,
            min_rel_mse_tolerance=0.01,
            max_rel_mse_tolerance=0.03,
            stderr_multiplier=1.0,
            coef_eval=lambda alpha: (False, {}),
        )

        assert selection["status"] == "selected"
        assert selection["selected_alpha"] == pytest.approx(1.0)
        assert selection["reason"] == "admissible_band_fallback"

    def test_constrained_selector_marks_insufficient_folds_unavailable(self):
        """Selector should reject walk-forward frontiers that do not meet fold minimums."""
        from models.bayesian_temp import BayesianTempModel

        frontier = {
            0.1: {"mean_mse": 1.00, "stderr_mse": 0.02, "fold_count": 2.0, "eval_rows": 20.0},
            1.0: {"mean_mse": 1.01, "stderr_mse": 0.02, "fold_count": 2.0, "eval_rows": 20.0},
        }

        selection = BayesianTempModel._select_constrained_ridge_alpha(
            frontier,
            min_required_folds=5,
            min_rel_mse_tolerance=0.01,
            max_rel_mse_tolerance=0.03,
            stderr_multiplier=1.0,
        )

        assert selection["status"] == "unavailable"
        assert selection["reason"] == "insufficient_folds"


# ==================================================================
# #3: Walk-forward backtester
# ==================================================================


class TestWalkForwardBacktest:
    def test_run_backtest_walk_forward(self, tmp_db):
        """Walk-forward backtest should produce results without data leakage."""
        from models.bayesian_temp import BayesianTempModel
        from scripts.backtester import run_backtest

        with (
            patched_backtester_db(tmp_db),
            patch.object(BayesianTempModel, "fit", heuristic_fit(BayesianTempModel.fit)),
        ):
            results = run_backtest(city=CITY, walk_forward=True)

        # Should produce some results (may be fewer than non-WF due to
        # early dates not having enough training data)
        assert isinstance(results, list)
        # Some dates should have been processable
        if results:
            # Verify result structure
            r = results[0]
            assert "city" in r
            assert "date" in r
            assert "actual" in r
            assert "posterior_mean" in r

    def test_walk_forward_fewer_or_equal_results(self, tmp_db):
        """Walk-forward should produce <= results vs standard (early dates may fail to fit)."""
        from models.bayesian_temp import BayesianTempModel
        from scripts.backtester import run_backtest

        with (
            patched_backtester_db(tmp_db),
            patch.object(BayesianTempModel, "fit", heuristic_fit(BayesianTempModel.fit)),
        ):
            standard = run_backtest(city=CITY, walk_forward=False)
            wf = run_backtest(city=CITY, walk_forward=True)

        assert len(wf) <= len(standard)

    def test_walk_forward_no_future_leakage(self, tmp_db):
        """Each WF prediction should only use data before its date."""
        from models.bayesian_temp import BayesianTempModel
        from scripts.backtester import run_backtest

        # Track fit calls and their as_of_date
        fit_calls = []
        original_fit = BayesianTempModel.fit

        def tracking_fit(self, as_of_date=None):
            fit_calls.append(as_of_date)
            return original_fit(self, as_of_date=as_of_date, ridge_alpha_mode="heuristic")

        with patched_backtester_db(tmp_db), patch.object(BayesianTempModel, "fit", tracking_fit):
            results = run_backtest(city=CITY, walk_forward=True)

        if results:
            # All fit calls (except first which may be None) should have as_of_date set
            # In walk-forward mode, every fit should have an as_of_date
            for call_date in fit_calls:
                assert call_date is not None, "Walk-forward fit should always pass as_of_date"


# ==================================================================
# #8: Real market buckets in backtester
# ==================================================================


@pytest.fixture
def tmp_db_with_snapshots(tmp_db):
    """Extend tmp_db with market_snapshots for a known date."""
    conn = sqlite3.connect(tmp_db)
    today = datetime.now()
    test_date = (today - timedelta(days=5)).strftime("%Y-%m-%d")
    fetch_ts = f"{test_date} 10:00:00"

    # Insert 9 real-ish market snapshot buckets
    buckets = [
        ("Will the highest temperature in New York City be 49°F or below on test?", 48.0),
        ("Will the highest temperature in New York City be between 50-51°F on test?", 50.5),
        ("Will the highest temperature in New York City be between 52-53°F on test?", 52.5),
        ("Will the highest temperature in New York City be between 54-55°F on test?", 54.5),
        ("Will the highest temperature in New York City be between 56-57°F on test?", 56.5),
        ("Will the highest temperature in New York City be between 58-59°F on test?", 58.5),
        ("Will the highest temperature in New York City be between 60-61°F on test?", 60.5),
        ("Will the highest temperature in New York City be between 62-63°F on test?", 62.5),
        ("Will the highest temperature in New York City be 64°F or higher on test?", 65.0),
    ]
    for label, mid_f in buckets:
        conn.execute(
            "INSERT INTO market_snapshots "
            "(fetch_ts, city, market_date, bucket_label, bucket_mid_f, yes_price, "
            "condition_id, clob_token_yes, clob_token_no) "
            "VALUES (?, 'NYC', ?, ?, ?, 0.11, 'cond_1', 'tok_y', 'tok_n')",
            [fetch_ts, test_date, label, mid_f],
        )

    conn.commit()
    conn.close()
    return tmp_db, test_date


class TestRealMarketBuckets:
    def test_load_real_buckets_map(self, tmp_db_with_snapshots):
        """_load_real_buckets_map should return buckets from market_snapshots."""
        from scripts.backtester import _load_real_buckets_map

        db_path, test_date = tmp_db_with_snapshots
        buckets_map, prices_map = _load_real_buckets_map("NYC", db_path=db_path)

        assert test_date in buckets_map
        assert len(buckets_map[test_date]) == 9
        # Each bucket should be a (label, lo, hi) tuple
        for label, lo, hi in buckets_map[test_date]:
            assert isinstance(label, str)
            assert lo < hi or lo == float("-inf") or hi == float("inf")

    def test_real_buckets_used_in_backtest(self, tmp_db_with_snapshots):
        """Backtest should use real buckets when available."""
        from scripts.backtester import run_backtest

        db_path, test_date = tmp_db_with_snapshots
        with patched_backtester_db(db_path):
            results = run_backtest(city=CITY)

        # Check results that landed on our test_date use real buckets
        test_results = [r for r in results if r["date"] == test_date]
        for r in test_results:
            assert r.get("used_real_buckets") is True

    def test_fallback_to_default_buckets(self, tmp_db):
        """Dates without snapshots should fall back to synthetic buckets."""
        from scripts.backtester import run_backtest

        with patched_backtester_db(tmp_db):
            results = run_backtest(city=CITY)

        # No market_snapshots seeded in base tmp_db → all should use default
        for r in results:
            assert r.get("used_real_buckets") is False

    def test_market_prices_included(self, tmp_db_with_snapshots):
        """Results with real buckets should include market_prices."""
        from scripts.backtester import run_backtest

        db_path, test_date = tmp_db_with_snapshots
        with patched_backtester_db(db_path):
            results = run_backtest(city=CITY)

        test_results = [r for r in results if r["date"] == test_date]
        for r in test_results:
            assert r.get("market_prices") is not None
            assert isinstance(r["market_prices"], dict)


# ==================================================================
# #7: HRRR morning play backtest
# ==================================================================


class TestHRRRMorningBacktest:
    def test_backtest_hrrr_returns_list(self):
        """backtest_hrrr_morning should return a list of signal dicts."""
        from scripts.backtester import backtest_hrrr_morning

        # Pass empty results — should return empty signals
        signals = backtest_hrrr_morning(results=[], cities=["NYC"])
        assert isinstance(signals, list)
        assert len(signals) == 0

    def test_backtest_hrrr_with_qualifying_signal(self):
        """Should identify qualifying HRRR signals from synthetic results."""
        from scripts.backtester import backtest_hrrr_morning

        # Create a synthetic D-0 result with high confidence + market prices
        fake_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 0,
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {
                "52-53": 0.10,
                "54-55": 0.75,  # High confidence top bucket
                "56-57": 0.10,
                "58-59": 0.05,
            },
            "market_prices": {
                "52-53": 0.08,
                "54-55": 0.20,  # Market price well below model prob → edge
                "56-57": 0.10,
                "58-59": 0.05,
            },
            "hit": True,
        }

        signals = backtest_hrrr_morning(results=[fake_result])
        assert len(signals) == 1
        s = signals[0]
        assert s["tier"] == "HIGH"  # 75% → HIGH tier
        assert s["won"] is True
        assert s["edge"] > 0
        assert s["pnl"] > 0  # Won trade should have positive P&L

    def test_backtest_hrrr_skips_non_d0(self):
        """Should skip D-1/D-2 predictions."""
        from scripts.backtester import backtest_hrrr_morning

        d1_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 24,  # D-1, not D-0
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {"54-55": 0.80, "56-57": 0.20},
            "market_prices": {"54-55": 0.20, "56-57": 0.10},
        }

        signals = backtest_hrrr_morning(results=[d1_result])
        assert len(signals) == 0

    def test_backtest_hrrr_rejects_expensive_entry(self):
        """Should reject signals where market price exceeds tier max_entry."""
        from scripts.backtester import backtest_hrrr_morning

        expensive_result = {
            "city": "NYC",
            "date": "2026-03-10",
            "lead_hours": 0,
            "actual": 55.0,
            "actual_bucket": "54-55",
            "bucket_probs": {"54-55": 0.75, "56-57": 0.15, "52-53": 0.10},
            "market_prices": {
                "54-55": 0.65,  # Too expensive for HIGH tier (max_entry=0.40)
                "56-57": 0.10,
                "52-53": 0.05,
            },
        }

        signals = backtest_hrrr_morning(results=[expensive_result])
        assert len(signals) == 0
