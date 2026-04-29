"""Tests for the XGBoost temperature model."""

import os
import sqlite3
import sys
import tempfile

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.xgboost_temp import (
    CITY_ENCODING,
    FEATURE_NAMES,
    NWP_FEATURE_MODELS,
    XGBoostTempModel,
    _build_feature_names,
)

# ── Unit tests ──────────────────────────────────────────────────────


class TestFeatureEngineering:
    def test_nwp_columns_canonical_order(self):
        """NWP feature columns are in alphabetical order for stability."""
        assert NWP_FEATURE_MODELS == sorted(NWP_FEATURE_MODELS)

    def test_feature_names_stable(self):
        """Feature names list is deterministic."""
        assert _build_feature_names() == _build_feature_names()
        assert len(FEATURE_NAMES) > 20

    def test_missing_models_are_nan(self):
        """Missing NWP models produce NaN features, not errors."""
        model = XGBoostTempModel(city="NYC")
        row = {
            "date": "2026-03-15",
            "lead_hours": 0,
            "city": "NYC",
            "is_celsius": False,
            "gfs_seamless": 55.0,
            # Only one model — rest should be NaN
        }
        features = model._build_feature_vector(row)
        assert len(features) == len(FEATURE_NAMES)
        # gfs_seamless should not be NaN
        gfs_idx = NWP_FEATURE_MODELS.index("gfs_seamless")
        assert not np.isnan(features[gfs_idx])
        # ecmwf should be NaN (missing)
        ecmwf_idx = NWP_FEATURE_MODELS.index("ecmwf_ifs025")
        assert np.isnan(features[ecmwf_idx])

    def test_ensemble_stats_correct(self):
        """Ensemble mean/std/range/count are computed from available NWP values."""
        model = XGBoostTempModel(city="NYC")
        row = {
            "date": "2026-03-15",
            "lead_hours": 24,
            "city": "NYC",
            "is_celsius": False,
            "gfs_seamless": 50.0,
            "ecmwf_ifs025": 54.0,
            "icon_seamless": 52.0,
        }
        features = model._build_feature_vector(row)

        n_nwp = len(NWP_FEATURE_MODELS)
        ens_mean = features[n_nwp]  # ens_mean
        ens_std = features[n_nwp + 1]  # ens_std
        ens_range = features[n_nwp + 2]  # ens_range
        ens_count = features[n_nwp + 3]  # ens_count

        assert abs(ens_mean - 52.0) < 0.01
        assert abs(ens_range - 4.0) < 0.01
        assert ens_count == 3.0
        assert ens_std > 0

    def test_city_encoding_stable(self):
        """Same city always maps to the same integer."""
        assert CITY_ENCODING["NYC"] == CITY_ENCODING["NYC"]
        # Cities are alphabetically ordered
        cities = list(CITY_ENCODING.keys())
        assert cities == sorted(cities)

    def test_seasonality_features(self):
        """Month and day_of_year are extracted correctly."""
        model = XGBoostTempModel(city="NYC")
        row = {
            "date": "2026-06-15",
            "lead_hours": 0,
            "city": "NYC",
            "is_celsius": False,
        }
        features = model._build_feature_vector(row)
        # month index: after lead_hours(2) + city_id(1)
        n_nwp = len(NWP_FEATURE_MODELS)
        month_idx = n_nwp + 4 + 2 + 1  # ens(4) + lead(2) + city(1)
        assert features[month_idx] == 6.0  # June

    def test_is_celsius_not_in_global_feature_set(self):
        """is_celsius was removed because it is constant inside regional models."""
        model = XGBoostTempModel(city="Tokyo")
        row = {
            "date": "2026-03-15",
            "lead_hours": 0,
            "city": "Tokyo",
            "is_celsius": True,
        }
        features = model._build_feature_vector(row)
        assert "is_celsius" not in FEATURE_NAMES
        assert len(features) == len(FEATURE_NAMES)


class TestModelInterface:
    @pytest.fixture(autouse=True)
    def _setup_db(self, tmp_path):
        """Create a temp DB with ERA5 data for all predict tests."""
        self.db_path = str(tmp_path / "test.db")
        _create_minimal_db(self.db_path)
        _populate_era5(self.db_path)

    def test_return_shape(self):
        """predict() returns all required keys matching BayesianTempModel."""
        model = XGBoostTempModel(db_path=self.db_path, city="NYC")
        _fit_minimal_model(model)

        result = model.predict(
            {"gfs_seamless": 55.0, "ecmwf_ifs025": 54.0},
            "2026-03-15",
            lead_hours=0,
            buckets=[("50-51", 50, 52), ("52-53", 52, 54), ("54-55", 54, 56)],
        )

        required_keys = {
            "posterior_mean",
            "posterior_std",
            "bucket_probs",
            "prior",
            "likelihood",
            "effective_weights",
            "lead_hours",
            "intercept",
            "ensemble_spread",
            "sigma_scaling",
            "bias_correction",
            "stale_models",
        }
        assert required_keys.issubset(set(result.keys()))
        assert isinstance(result["posterior_mean"], float)
        assert isinstance(result["posterior_std"], float)
        assert result["posterior_std"] > 0
        assert isinstance(result["bucket_probs"], dict)

    def test_bucket_probs_sum_to_one(self):
        """Bucket probabilities sum to approximately 1."""
        model = XGBoostTempModel(db_path=self.db_path, city="NYC")
        _fit_minimal_model(model)

        from models.bayesian_temp import DEFAULT_BUCKETS

        result = model.predict(
            {"gfs_seamless": 55.0, "ecmwf_ifs025": 54.0},
            "2026-03-15",
            buckets=DEFAULT_BUCKETS,
        )
        total = sum(result["bucket_probs"].values())
        assert abs(total - 1.0) < 0.01

    def test_quantile_ordering(self):
        """q10 < q50 < q90 in predictions."""
        model = XGBoostTempModel(db_path=self.db_path, city="NYC")
        _fit_minimal_model(model)

        result = model.predict(
            {"gfs_seamless": 55.0, "ecmwf_ifs025": 54.0},
            "2026-03-15",
            buckets=[("50-51", 50, 52), ("52-53", 52, 54), ("54-55", 54, 56)],
        )
        q = result.get("xgb_quantiles", {})
        if q:
            assert q["q10"] <= q["q50"] <= q["q90"]

    def test_not_fitted_raises(self):
        """predict() raises RuntimeError if not fitted."""
        model = XGBoostTempModel(db_path=self.db_path, city="NYC")
        with pytest.raises(RuntimeError, match="fit"):
            model.predict({"gfs_seamless": 55.0}, "2026-03-15")

    def test_predict_from_db_no_data_raises(self):
        """predict_from_db() raises ValueError with empty DB."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        try:
            conn = sqlite3.connect(db_path)
            conn.executescript("""
                CREATE TABLE nwp_forecasts (
                    id INTEGER PRIMARY KEY, fetch_ts TEXT, model TEXT,
                    valid_date TEXT, lead_hours INTEGER, high_f REAL,
                    high_c REAL, city TEXT, wind_max_mph REAL, precip_sum_in REAL
                );
            """)
            conn.close()

            model = XGBoostTempModel(db_path=db_path, city="NYC")
            _fit_minimal_model(model)
            with pytest.raises(ValueError, match="No forecasts"):
                model.predict_from_db("2099-01-01")
        finally:
            os.unlink(db_path)


class TestWalkForward:
    def test_as_of_date_excludes_future(self):
        """as_of_date parameter prevents data leakage."""
        # We can't easily test against real DB, but verify the query param
        # is passed through by checking that an impossible future date
        # returns no data.
        model = XGBoostTempModel()
        data = model._load_all_training_data(as_of_date="2020-01-01")
        # Should return no data (our DB starts ~2025)
        assert len(data) == 0 or all(row["date"] < "2020-01-01" for row in data)


class TestStatePersistence:
    def test_save_load_roundtrip(self):
        """save_state() + load_state() preserves predictions."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        try:
            # Create minimal DB tables with ERA5 data
            _create_minimal_db(db_path)
            _populate_era5(db_path)

            model = XGBoostTempModel(db_path=db_path, city="NYC")
            _fit_minimal_model(model)

            # Predict before save
            result1 = model.predict(
                {"gfs_seamless": 55.0, "ecmwf_ifs025": 54.0},
                "2026-03-15",
                buckets=[("52-53", 52, 54), ("54-55", 54, 56)],
            )

            # Save and reload
            model.save_state()

            model2 = XGBoostTempModel(db_path=db_path, city="NYC")
            loaded = model2.load_state()
            assert loaded is True

            result2 = model2.predict(
                {"gfs_seamless": 55.0, "ecmwf_ifs025": 54.0},
                "2026-03-15",
                buckets=[("52-53", 52, 54), ("54-55", 54, 56)],
            )

            # Predictions should match
            assert abs(result1["posterior_mean"] - result2["posterior_mean"]) < 0.1
            assert result2["posterior_std"] > 0
        finally:
            os.unlink(db_path)

    def test_load_state_no_table(self):
        """load_state() returns False when table doesn't exist."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        try:
            model = XGBoostTempModel(db_path=db_path)
            assert model.load_state() is False
        finally:
            os.unlink(db_path)


# ── Integration tests (require real DB) ─────────────────────────────


@pytest.mark.skipif(
    os.environ.get("RUN_PROD_DB_TESTS") != "1"
    or not os.path.exists(os.path.expanduser("~/polymarket/data/weather_trading.db")),
    reason="requires RUN_PROD_DB_TESTS=1 and production DB",
)
class TestIntegration:
    def test_fit_with_real_data(self):
        """Model fits on real DB data."""
        model = XGBoostTempModel(city="NYC", use_wu=True)
        model.fit()
        assert model.is_fitted
        assert model.n_samples > 100

    def test_predict_from_db_valid(self):
        """predict_from_db returns valid result for recent date."""
        model = XGBoostTempModel(city="NYC", use_wu=True)
        model.fit()
        result = model.predict_from_db("2026-03-15", lead_hours=0)
        assert "posterior_mean" in result
        assert 20 < result["posterior_mean"] < 100  # reasonable °F range

    def test_signal_generation_xgboost(self):
        """generate_signals with model_type='xgboost' produces signals."""
        from models.signals import generate_signals

        result = generate_signals(
            "2026-03-15",
            lead_hours=0,
            city="NYC",
            bankroll=10000,
            model_type="xgboost",
        )
        assert "signals" in result or "error" in result


# ── Helpers ─────────────────────────────────────────────────────────


def _create_minimal_db(db_path):
    """Create minimal DB schema for testing."""
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS station_daily (
            id INTEGER PRIMARY KEY, station TEXT, date TEXT,
            max_temp_f REAL, max_temp_c REAL, min_temp_f REAL,
            max_wind_kt REAL, dominant_wind_dir INTEGER,
            total_precip_in REAL, source TEXT
        );
        CREATE TABLE IF NOT EXISTS nwp_forecasts (
            id INTEGER PRIMARY KEY, fetch_ts TEXT, model TEXT,
            valid_date TEXT, lead_hours INTEGER, high_f REAL,
            high_c REAL, city TEXT, wind_max_mph REAL, precip_sum_in REAL,
            low_f REAL, wind_dir_dominant INTEGER, raw_response_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS xgb_calibration_state (
            id INTEGER PRIMARY KEY, model_version TEXT NOT NULL,
            n_samples INTEGER, feature_names TEXT, city_encoding TEXT,
            model_q50 BLOB, model_q10 BLOB, model_q90 BLOB,
            residual_std REAL, residual_std_by_lead TEXT,
            feature_importances TEXT, train_metrics TEXT, last_updated TEXT
        );
    """)
    conn.close()


def _populate_era5(db_path):
    """Insert synthetic ERA5 climatology data for testing."""
    conn = sqlite3.connect(db_path)
    # Generate 65 years of daily data around March 15
    rows = []
    for year in range(1960, 2025):
        for month in range(1, 13):
            for day in [1, 15]:
                try:
                    date_str = f"{year}-{month:02d}-{day:02d}"
                    # Seasonal pattern: ~50°F in March
                    temp = 50.0 + 20.0 * np.sin((month - 4) * np.pi / 6) + np.random.randn() * 5
                    rows.append(("KLGA_ERA5", date_str, temp, None, None, None, None, "era5"))
                except ValueError:
                    pass
    conn.executemany(
        "INSERT INTO station_daily (station, date, max_temp_f, min_temp_f, "
        "max_wind_kt, dominant_wind_dir, total_precip_in, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()


def _fit_minimal_model(model):
    """Fit model on synthetic data for interface testing."""
    import xgboost as xgb

    n = 200
    n_features = len(FEATURE_NAMES)
    rng = np.random.RandomState(42)

    X = rng.randn(n, n_features).astype(np.float32)
    # Make target correlated with first feature
    y = (50.0 + 5.0 * X[:, 0] + rng.randn(n) * 2.0).astype(np.float32)

    for quantile, attr in [(0.5, "model_q50"), (0.1, "model_q10"), (0.9, "model_q90")]:
        m = xgb.XGBRegressor(
            objective="reg:quantileerror",
            quantile_alpha=quantile,
            n_estimators=10,
            max_depth=3,
            random_state=42,
        )
        m.fit(X, y, verbose=False)
        setattr(model, attr, m)

    model.n_samples = n
    model.residual_std = 2.0
    model.residual_std_by_lead = {0: 1.5, 24: 2.0, 48: 2.5, 72: 3.0}
    model.feature_importances = {name: 1.0 / n_features for name in FEATURE_NAMES}
    model.is_fitted = True
