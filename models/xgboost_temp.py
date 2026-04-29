"""
XGBoost temperature model for Polymarket weather trading (Model B).

Global model trained on all 21 cities using quantile regression (q10, q50, q90).
Same interface as BayesianTempModel: predict() returns posterior_mean, posterior_std,
bucket_probs via ERA5 prior + Bayesian conjugate update.

Key differences from OLS model:
- Captures nonlinear feature interactions (model disagreement, weather regimes)
- Handles missing NWP models natively (XGBoost tree_method="hist")
- City as a feature (global model pools all data, ~7,600 samples)
- Quantile regression for calibrated uncertainty (no Gaussian assumption)
- Atmospheric features (radiation, sunshine, ET0) that OLS doesn't use
- Autoregressive signal (yesterday's actual temp)
- Forecast drift (cross-lead D-1 vs D-0 revision) and rolling model bias features
"""

import json
import logging
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np
from scipy.stats import norm

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config
from db_router import get_conn
from models.bayesian_temp import LEAD_HOURS, BayesianTempModel

log = logging.getLogger(__name__)

# Canonical NWP model order for feature columns (alphabetical for stability).
# H1 fix: include GraphCast — NaN for international cities, XGBoost handles natively.
NWP_FEATURE_MODELS = sorted(set(config.NWP_MODELS) | {"gfs_graphcast025"})

# US-only NWP models: always NaN for INTL cities, 0% feature importance in INTL model.
# Removed from INTL feature set to reduce noise.
_INTL_EXCLUDE_NWP = {"ncep_hrrr_conus", "ncep_nbm_conus"}

# City encoding: alphabetical order -> integer label.
CITY_ENCODING = {city: i for i, city in enumerate(sorted(config.CITIES.keys()))}

# Default hyperparameters — conservative for ~7,600 samples.
DEFAULT_PARAMS = {
    "n_estimators": 500,
    "max_depth": 5,
    "learning_rate": 0.05,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
    "min_child_weight": 10,
    "reg_alpha": 0.1,
    "reg_lambda": 1.0,
    "tree_method": "hist",
    "random_state": 42,
}


def _build_feature_names(region: str = "global") -> list[str]:
    """Return canonical feature column names for a region.

    Args:
        region: "global", "us", or "intl". INTL excludes US-only NWP models
                (HRRR, NBM) that are always NaN for international cities.
    """
    # Filter NWP models: INTL drops US-only models (0% importance, always NaN)
    if region == "intl":
        nwp_models = [m for m in NWP_FEATURE_MODELS if m not in _INTL_EXCLUDE_NWP]
    else:
        nwp_models = list(NWP_FEATURE_MODELS)

    names = []
    # NWP model forecasts
    for m in nwp_models:
        names.append(f"nwp_{m}")
    # Ensemble stats (4)
    names.extend(["ens_mean", "ens_std", "ens_range", "ens_count"])
    # Lead time (2)
    names.extend(["lead_hours", "lead_days"])
    # City (1)
    names.append("city_id")
    # Seasonality (4) — is_celsius removed: constant per region, 0% importance
    names.extend(["month", "days_since_equinox", "seasonal_sin", "seasonal_cos"])
    # Auxiliary weather — existing (2)
    names.extend(["wind_max_mph", "precip_sum_in"])
    # Atmospheric — new collection (6): decorrelated from OLS temp-only features
    names.extend(
        [
            "shortwave_radiation",
            "sunshine_hours",
            "precip_hours",
            "wind_gust_mph",
            "et0_mm",
            "wind_dir_dominant",
        ]
    )
    # DB-derived — no new collection needed (5): autoregressive + drift + rolling bias
    names.extend(
        [
            "yesterday_actual",
            "forecast_drift",
            "avg_rolling_bias",
            "max_abs_rolling_bias",
            "bias_drift",
        ]
    )
    return names


# Default feature names (US/global = 36 features, INTL = 34 features)
FEATURE_NAMES = _build_feature_names("global")


class XGBoostTempModel:
    """
    XGBoost quantile regression model for temperature prediction.

    Trains a global model on all cities. Uses quantile regression (q10, q50, q90)
    for mean and uncertainty estimation. Plugs into the same Bayesian conjugate
    update as BayesianTempModel for identical output format.
    """

    # Region IDs for save_state/load_state row selection
    REGION_IDS = {"global": 1, "us": 2, "intl": 3}

    def __init__(
        self,
        db_path: Optional[str] = None,
        city: Optional[str] = None,
        use_wu: bool = False,
        use_nws: bool = False,
        train_cities: Optional[list[str]] = None,
        region: str = "global",
    ):
        self.db_path = db_path or config.DB_PATH
        self._explicit_db_path = db_path is not None
        self.city = city  # None = global; set for prediction filtering
        if use_wu and use_nws:
            raise ValueError("use_wu and use_nws are mutually exclusive")
        self.use_wu = use_wu
        self.use_nws = use_nws
        self.train_cities = train_cities  # None = all cities; set for regional split
        self.region = region  # "global", "us", or "intl" — used for save/load row ID
        self.model_q50 = None
        self.model_q10 = None
        self.model_q90 = None
        # Region-aware feature names and NWP model list
        self.feature_names = _build_feature_names(region)
        if region == "intl":
            self._nwp_feature_models = [m for m in NWP_FEATURE_MODELS if m not in _INTL_EXCLUDE_NWP]
        else:
            self._nwp_feature_models = list(NWP_FEATURE_MODELS)
        self.models_used = []  # backtester compat — XGBoost handles missing via NaN
        self.n_samples = 0
        self.residual_std = 2.0  # fallback
        self.residual_std_by_lead: dict[int, float] = {}
        self.feature_importances: dict[str, float] = {}
        self.train_metrics: dict = {}
        self.is_fitted = False
        self.last_updated: Optional[str] = None  # ISO timestamp of last training
        self._era5_models: dict[str, BayesianTempModel] = {}  # cache for priors

    def _connect(self, tier: str) -> sqlite3.Connection:
        """Use explicit single-file DB overrides when supplied; otherwise use split DB routing."""
        if self._explicit_db_path:
            return sqlite3.connect(self.db_path)
        return get_conn(tier)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _load_all_training_data(
        self, as_of_date: Optional[str] = None, cities_override: list[str] | None = None
    ) -> list[dict]:
        """
        Load training data for all 21 cities by reusing BayesianTempModel's
        data loading logic. Each row: {city, date, lead_hours, model->forecast, actual}.

        Args:
            cities_override: If provided, use this city list instead of self.train_cities.
                             Avoids thread-unsafe mutation of instance state.
        """
        all_data = []
        effective_cities = cities_override if cities_override is not None else self.train_cities
        cities = sorted(effective_cities) if effective_cities else sorted(config.CITIES.keys())
        for city_name in cities:
            if city_name not in config.CITIES:
                continue
            try:
                btm = BayesianTempModel(
                    self.db_path, city=city_name, use_wu=self.use_wu, use_nws=self.use_nws
                )
                rows = btm._load_training_data(as_of_date=as_of_date)
                for row in rows:
                    row["city"] = city_name
                all_data.extend(rows)
            except Exception as e:
                log.warning("Skipping %s: %s", city_name, e)
        return all_data

    def _load_wind_precip(self, as_of_date: Optional[str] = None) -> dict:
        """
        Load auxiliary weather features from nwp_forecasts,
        keyed by (city, date, lead_hours).

        Includes wind, precip, and atmospheric features (radiation, sunshine,
        precip hours, gusts, ET0, wind direction).
        """
        conn = self._connect("weather")
        try:
            date_filter = ""
            params = []
            if as_of_date:
                date_filter = "AND valid_date < ?"
                params.append(as_of_date)

            rows = conn.execute(
                f"""
                SELECT city, valid_date, lead_hours,
                       AVG(wind_max_mph) as avg_wind,
                       AVG(precip_sum_in) as avg_precip,
                       AVG(shortwave_radiation_sum) as avg_sr,
                       AVG(sunshine_hours) as avg_sunshine,
                       AVG(precip_hours) as avg_precip_hrs,
                       AVG(wind_gust_mph) as avg_gust,
                       AVG(et0_mm) as avg_et0,
                       AVG(wind_dir_dominant) as avg_wind_dir
                FROM nwp_forecasts
                WHERE lead_hours IN (0, 24, 48, 72)
                  {date_filter}
                GROUP BY city, valid_date, lead_hours
            """,
                params,
            ).fetchall()
        finally:
            conn.close()

        result = {}
        for r in rows:
            result[(r[0], r[1], r[2])] = {
                "wind": r[3],
                "precip": r[4],
                "shortwave": r[5],
                "sunshine": r[6],
                "precip_hours": r[7],
                "wind_gust": r[8],
                "et0": r[9],
                "wind_dir": r[10],
            }
        return result

    def _load_forecast_drift(self, as_of_date: Optional[str] = None) -> dict:
        """
        Cross-lead forecast drift: how much each model revised its prediction
        from D-1 (lead=24) to D-0 (lead=0) for the same target date.

        Returns average abs drift across all models, keyed by (city, date).
        100% coverage from existing nwp_forecasts data.

        High drift = models changed their minds as event approached = higher uncertainty.
        OLS uses static debiasing and doesn't see this temporal revision signal.
        """
        conn = self._connect("weather")
        try:
            q = "AND a.valid_date < ?" if as_of_date else ""
            p = [as_of_date] if as_of_date else []
            rows = conn.execute(
                f"""
                SELECT a.city, a.valid_date,
                       AVG(ABS(a.high_f - b.high_f)) as avg_drift
                FROM nwp_forecasts a
                JOIN nwp_forecasts b
                    ON a.city = b.city
                    AND a.valid_date = b.valid_date
                    AND a.model = b.model
                    AND a.lead_hours = 0 AND b.lead_hours = 24
                WHERE a.high_f IS NOT NULL AND b.high_f IS NOT NULL {q}
                GROUP BY a.city, a.valid_date
                HAVING COUNT(*) >= 3
            """,
                p,
            ).fetchall()
        finally:
            conn.close()

        return {(r[0], r[1]): r[2] for r in rows if r[2] is not None}

    def _load_rolling_bias(self, as_of_date: Optional[str] = None) -> dict:
        """
        Rolling 7-day model bias per city: how far off NWP forecasts have been
        from WU actuals over the prior 7 days.

        Returns two values keyed by (city, date):
          - avg_bias: mean signed error across all models (positive = overshooting)
          - max_abs_bias: largest absolute bias from any single model

        100% coverage for any city with 7+ days of history.
        OLS uses static mean debiasing from training; this captures dynamic regime shifts.
        """
        conn = self._connect("weather")
        try:
            q = "AND n.valid_date < ?" if as_of_date else ""
            p = [as_of_date] if as_of_date else []
            # Join D-0 forecasts with actuals (WU for Polymarket, NWS for Kalshi).
            # Uses city-based JOIN (not icao) because this query spans ALL cities at once.
            # OLS _load_training_data uses icao for per-city precision, but here
            # nws_daily has exactly one row per (city, date) so city JOIN is equivalent.
            if self.use_nws:
                actuals_join = "JOIN nws_daily w ON n.city = w.city AND n.valid_date = w.date"
            else:
                actuals_join = "JOIN wu_daily w ON n.city = w.city AND n.valid_date = w.date"
            rows = conn.execute(
                f"""
                SELECT n.city, n.valid_date, n.model,
                       n.high_f - w.max_temp as error
                FROM nwp_forecasts n
                {actuals_join}
                WHERE n.lead_hours = 0
                  AND n.high_f IS NOT NULL
                  AND w.max_temp IS NOT NULL
                  {q}
                ORDER BY n.city, n.valid_date
            """,
                p,
            ).fetchall()
        finally:
            conn.close()

        # Build per-city per-date per-model error lookup
        # errors[(city, date)] = [(model, error), ...]
        daily_errors = defaultdict(list)
        for city, date, model, error in rows:
            daily_errors[(city, date)].append((model, error))

        # For each (city, date), compute 7-day rolling bias from prior dates
        result = {}
        # Get sorted dates per city
        city_dates = defaultdict(list)
        for city, date in daily_errors:
            city_dates[city].append(date)
        for city in city_dates:
            city_dates[city] = sorted(set(city_dates[city]))

        from bisect import bisect_left

        for city, dates in city_dates.items():
            for i, date in enumerate(dates):
                dt = datetime.strptime(date, "%Y-%m-%d")
                cutoff_7 = (dt - timedelta(days=7)).strftime("%Y-%m-%d")
                cutoff_21 = (dt - timedelta(days=21)).strftime("%Y-%m-%d")

                short_errors = []
                long_errors = []
                model_errors = defaultdict(list)
                # Binary search: jump directly to 21-day window (O(21) vs O(n))
                start = bisect_left(dates, cutoff_21)
                for prior_date in dates[start:i]:
                    for model, error in daily_errors.get((city, prior_date), []):
                        long_errors.append(error)
                        model_errors[model].append(error)
                        if prior_date >= cutoff_7:
                            short_errors.append(error)

                if len(long_errors) < 5:
                    continue

                avg_bias = sum(long_errors) / len(long_errors)
                max_abs_bias = 0.0
                for model, errs in model_errors.items():
                    model_avg = abs(sum(errs) / len(errs))
                    if model_avg > max_abs_bias:
                        max_abs_bias = model_avg

                # Drift: how fast is bias shifting (|7d - 21d|)
                if len(short_errors) >= 3:
                    short_mean = sum(short_errors) / len(short_errors)
                    bias_drift = abs(short_mean - avg_bias)
                else:
                    bias_drift = 0.0

                result[(city, date)] = {
                    "avg_bias": avg_bias,
                    "max_abs_bias": max_abs_bias,
                    "bias_drift": bias_drift,
                }

        return result

    @staticmethod
    def _compute_yesterday_actuals(data: list[dict]) -> dict:
        """
        Build (city, date) -> actual_temp lookup from training data.

        Used to compute yesterday's actual for each row (autoregressive signal).
        No DB query needed — derived from existing training data.
        """
        actual_lookup = {}
        for row in data:
            if row.get("actual") is not None:
                key = (row.get("city", ""), row.get("date", ""))
                if key not in actual_lookup:
                    actual_lookup[key] = row["actual"]
        return actual_lookup

    # ------------------------------------------------------------------
    # Feature engineering
    # ------------------------------------------------------------------

    def _build_feature_vector(
        self,
        row: dict,
        wind_precip: Optional[dict] = None,
        yesterday_actuals: Optional[dict] = None,
        forecast_drift: Optional[dict] = None,
        rolling_bias: Optional[dict] = None,
    ) -> list:
        """
        Build a single feature vector from a training row.

        Returns list of floats (NaN for missing values -- XGBoost handles natively).
        """
        features = []
        nan = float("nan")

        # NWP model forecasts (region-filtered: INTL excludes HRRR/NBM)
        for m in self._nwp_feature_models:
            features.append(row.get(m, nan))

        # Ensemble stats from available NWP (region-filtered)
        nwp_vals = [row[m] for m in self._nwp_feature_models if m in row and row[m] is not None]
        if len(nwp_vals) >= 2:
            features.append(np.mean(nwp_vals))  # ens_mean
            features.append(np.std(nwp_vals))  # ens_std
            features.append(max(nwp_vals) - min(nwp_vals))  # ens_range
        else:
            features.extend([nan] * 3)
        features.append(float(len(nwp_vals)))  # ens_count

        # Lead time
        lead_hours = row.get("lead_hours", 0)
        features.append(float(lead_hours))
        features.append(lead_hours / 24.0)

        # City
        city = row.get("city", self.city or "NYC")
        features.append(float(CITY_ENCODING.get(city, -1)))  # -1 = unknown city

        # Seasonality (is_celsius removed — constant per region, 0% importance)
        from models.seasonal import days_since_equinox as _dse

        try:
            dt = datetime.strptime(row["date"], "%Y-%m-%d")
            features.append(float(dt.month))
            features.append(_dse(city, row["date"]))
        except (KeyError, ValueError):
            features.extend([nan] * 2)
        # Sin/cos seasonal features (smooth, cyclical)
        try:
            doy = dt.timetuple().tm_yday
            angle = 2 * np.pi * doy / 365.25
            features.append(float(np.sin(angle)))
            features.append(float(np.cos(angle)))
        except Exception:
            features.extend([nan] * 2)

        # Auxiliary weather (wind, precip + atmospheric features)
        key = (city, row.get("date", ""), lead_hours)
        if wind_precip and key in wind_precip:
            wp = wind_precip[key]
            features.append(wp["wind"] if wp["wind"] is not None else nan)
            features.append(wp["precip"] if wp["precip"] is not None else nan)
            # Atmospheric features (new collection — NaN until data collected)
            features.append(wp.get("shortwave") if wp.get("shortwave") is not None else nan)
            features.append(wp.get("sunshine") if wp.get("sunshine") is not None else nan)
            features.append(wp.get("precip_hours") if wp.get("precip_hours") is not None else nan)
            features.append(wp.get("wind_gust") if wp.get("wind_gust") is not None else nan)
            features.append(wp.get("et0") if wp.get("et0") is not None else nan)
            features.append(wp.get("wind_dir") if wp.get("wind_dir") is not None else nan)
        else:
            features.extend([nan] * 8)

        # Yesterday's actual temp (autoregressive signal — OLS doesn't have this)
        if yesterday_actuals:
            try:
                yesterday = (
                    datetime.strptime(row["date"], "%Y-%m-%d") - timedelta(days=1)
                ).strftime("%Y-%m-%d")
                val = yesterday_actuals.get((city, yesterday))
                features.append(val if val is not None else nan)
            except (KeyError, ValueError):
                features.append(nan)
        else:
            features.append(nan)

        # Forecast drift: avg abs change from D-1 to D-0 across models (OLS doesn't see this)
        city_date = (city, row.get("date", ""))
        if forecast_drift and city_date in forecast_drift:
            features.append(forecast_drift[city_date])
        else:
            features.append(nan)

        # Rolling model bias + drift (dynamic regime shift detection)
        if rolling_bias and city_date in rolling_bias:
            rb = rolling_bias[city_date]
            features.append(rb["avg_bias"])
            features.append(rb["max_abs_bias"])
            features.append(rb.get("bias_drift", nan))
        else:
            features.extend([nan] * 3)

        # Guard: feature count must match expected (US=36, INTL=34)
        expected = len(self.feature_names)
        if len(features) != expected:
            log.warning(
                "XGB feature mismatch: got %d, expected %d (%s) — padding/truncating",
                len(features),
                expected,
                self.region,
            )
            if len(features) < expected:
                features.extend([float("nan")] * (expected - len(features)))
            else:
                features = features[:expected]

        return features

    def _build_feature_matrix(
        self,
        data: list[dict],
        wind_precip: Optional[dict] = None,
        yesterday_actuals: Optional[dict] = None,
        forecast_drift: Optional[dict] = None,
        rolling_bias: Optional[dict] = None,
    ) -> tuple:
        """
        Build feature matrix X and target vector y from training data.

        Returns (X, y, meta) where meta is list of {city, date, lead_hours}.
        """
        X_rows = []
        y_rows = []
        meta = []

        for row in data:
            if "actual" not in row or row["actual"] is None:
                continue
            features = self._build_feature_vector(
                row,
                wind_precip,
                yesterday_actuals,
                forecast_drift,
                rolling_bias,
            )
            X_rows.append(features)
            y_rows.append(row["actual"])
            meta.append(
                {
                    "city": row.get("city", ""),
                    "date": row.get("date", ""),
                    "lead_hours": row.get("lead_hours", 0),
                }
            )

        X = np.array(X_rows, dtype=np.float32)
        y = np.array(y_rows, dtype=np.float32)
        return X, y, meta

    # ------------------------------------------------------------------
    # Fitting
    # ------------------------------------------------------------------

    def fit(
        self, as_of_date: Optional[str] = None, params: Optional[dict] = None
    ) -> "XGBoostTempModel":
        """
        Train 3 XGBoost quantile models (q10, q50, q90) on all cities.

        Args:
            as_of_date: Train only on data before this date (walk-forward).
            params: Optional hyperparameter overrides.
        """
        import xgboost as xgb

        hp = {**DEFAULT_PARAMS, **(params or {})}

        # Load data
        raw_data = self._load_all_training_data(as_of_date=as_of_date)
        if not raw_data:
            raise RuntimeError("No training data found across any city.")

        # Load all auxiliary data
        wind_precip = self._load_wind_precip(as_of_date=as_of_date)
        yesterday_actuals = self._compute_yesterday_actuals(raw_data)
        forecast_drift = self._load_forecast_drift(as_of_date=as_of_date)
        rolling_bias = self._load_rolling_bias(as_of_date=as_of_date)

        X, y, meta = self._build_feature_matrix(
            raw_data,
            wind_precip,
            yesterday_actuals,
            forecast_drift,
            rolling_bias,
        )
        self.n_samples = len(y)

        if self.n_samples < 50:
            raise RuntimeError(f"Only {self.n_samples} samples — need at least 50.")

        # Guard against NaN/Inf in features or targets (causes XGBoost C++ crash)
        nan_rows = np.isnan(y).sum()
        if nan_rows > 0:
            valid = ~np.isnan(y)
            X, y = X[valid], y[valid]
            meta = [m for m, v in zip(meta, valid) if v]
            self.n_samples = len(y)
            log.warning("Dropped %d NaN target rows, %d remaining", nan_rows, self.n_samples)
            if self.n_samples < 50:
                raise RuntimeError(f"Only {self.n_samples} samples after NaN removal — need 50.")

        # Note: NaN features are OK — XGBoost handles missing values natively
        # (learns optimal split direction for missing). Only NaN targets are fatal.

        log.info("XGBoost training: %d samples, %d features", self.n_samples, X.shape[1])

        # Temporal train/val split (last 20% by date for early stopping)
        dates = sorted(set(m["date"] for m in meta))
        val_cutoff = dates[int(len(dates) * 0.8)]
        train_mask = np.array([m["date"] < val_cutoff for m in meta])
        val_mask = ~train_mask

        if val_mask.sum() < 10:
            # Not enough val data — train on everything, no early stopping
            log.warning("Insufficient validation data, training without early stopping")
            train_mask = np.ones(len(y), dtype=bool)
            val_mask = None

        # Train 3 quantile models
        for quantile, attr in [(0.5, "model_q50"), (0.1, "model_q10"), (0.9, "model_q90")]:
            model = xgb.XGBRegressor(
                objective="reg:quantileerror",
                quantile_alpha=quantile,
                **hp,
            )

            if val_mask is not None and val_mask.sum() >= 10:
                model.set_params(early_stopping_rounds=30)
                model.fit(
                    X[train_mask],
                    y[train_mask],
                    eval_set=[(X[val_mask], y[val_mask])],
                    verbose=False,
                )
            else:
                model.fit(X[train_mask], y[train_mask], verbose=False)

            setattr(self, attr, model)

        # Compute residual stats on VALIDATION set only (avoid leakage)
        # If no validation set (small data), use full data as fallback
        eval_mask = (
            val_mask
            if val_mask is not None and val_mask.sum() >= 10
            else np.ones(len(y), dtype=bool)
        )
        pred_q50_eval = self.model_q50.predict(X[eval_mask])
        residuals_eval = y[eval_mask] - pred_q50_eval
        self.residual_std = max(float(np.std(residuals_eval)), 0.5)

        leads_arr = np.array([m["lead_hours"] for m in meta])
        eval_leads = leads_arr[eval_mask]
        for lh in LEAD_HOURS:
            mask = eval_leads == lh
            if mask.sum() >= 5:
                self.residual_std_by_lead[lh] = max(float(np.std(residuals_eval[mask])), 0.5)
            else:
                self.residual_std_by_lead[lh] = self.residual_std

        # Full-data residuals for per-city metrics (training diagnostics, not used for uncertainty)
        pred_q50 = self.model_q50.predict(X)
        residuals = y - pred_q50

        # Feature importances from q50 model
        importances = self.model_q50.feature_importances_
        self.feature_importances = {
            name: float(imp) for name, imp in zip(self.feature_names, importances)
        }

        # Per-city per-lead metrics
        self.train_metrics = {}
        cities_arr = np.array([m["city"] for m in meta])
        for city_name in sorted(set(cities_arr)):
            self.train_metrics[city_name] = {}
            for lh in LEAD_HOURS:
                mask = (cities_arr == city_name) & (leads_arr == lh)
                if mask.sum() >= 3:
                    errs = np.abs(residuals[mask])
                    self.train_metrics[city_name][lh] = {
                        "mae": round(float(np.mean(errs)), 3),
                        "n": int(mask.sum()),
                    }

        self.is_fitted = True
        log.info(
            "XGBoost fitted: %d samples, %d features, residual_std=%.2f, top features: %s",
            self.n_samples,
            X.shape[1],
            self.residual_std,
            ", ".join(
                f"{k}={v:.3f}"
                for k, v in sorted(self.feature_importances.items(), key=lambda x: -x[1])[:5]
            ),
        )
        return self

    def build_calibration_set(
        self, cities: list[str] | None = None, days: int = 30
    ) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray | None]:
        """Build calibration features/targets for MAPIE CQR from recent data.

        Returns (X_cal, y_cal, leads_cal) or (None, None, None) if insufficient data.
        Uses the same feature pipeline as fit() but restricted to the last N days.
        """
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        cutoff = (datetime.now(ZoneInfo("America/New_York")) - timedelta(days=days)).strftime(
            "%Y-%m-%d"
        )

        # Use cities_override to avoid thread-unsafe mutation of self.train_cities
        try:
            raw_data = self._load_all_training_data(cities_override=cities)
            if not raw_data:
                return None, None, None

            # Filter to recent data only
            raw_data = [r for r in raw_data if r.get("date", "") >= cutoff]
            if len(raw_data) < 10:
                return None, None, None

            wind_precip = self._load_wind_precip()
            yesterday_actuals = self._compute_yesterday_actuals(raw_data)
            forecast_drift = self._load_forecast_drift()
            rolling_bias = self._load_rolling_bias()

            X, y, meta = self._build_feature_matrix(
                raw_data, wind_precip, yesterday_actuals, forecast_drift, rolling_bias
            )

            # Remove NaN targets
            valid = ~np.isnan(y)
            if valid.sum() < 10:
                return None, None, None

            X, y = X[valid], y[valid]
            meta = [m for m, v in zip(meta, valid) if v]
            leads = np.array([m["lead_hours"] for m in meta], dtype=int)

            return X, y, leads
        except Exception:
            log.exception("Failed to build calibration set")
            return None, None, None

    # ------------------------------------------------------------------
    # Climatological prior (delegates to BayesianTempModel)
    # ------------------------------------------------------------------

    def climatological_prior(self, month: int, day: int) -> tuple[float, float]:
        """ERA5 climatological prior for the prediction city."""
        city = self.city or "NYC"
        if city not in self._era5_models:
            self._era5_models[city] = BayesianTempModel(self.db_path, city=city)
        return self._era5_models[city].climatological_prior(month, day)

    # ------------------------------------------------------------------
    # Prediction
    # ------------------------------------------------------------------

    def predict(
        self,
        forecasts: dict[str, float],
        target_date: str,
        lead_hours: int = 0,
        ensemble_spread: Optional[float] = None,
        buckets: Optional[list[tuple[str, float, float]]] = None,
        aux_features: Optional[dict] = None,
        sigma_multiplier: float = 1.0,
    ) -> dict:
        """
        XGBoost prediction with Bayesian conjugate update.

        Same interface and return format as BayesianTempModel.predict().

        aux_features: optional dict with keys like 'yesterday_actual',
            'forecast_drift', 'avg_rolling_bias', 'max_abs_rolling_bias',
            'shortwave', etc.
        sigma_multiplier: Brier-optimal multiplier on posterior_std.
            Calibrates norm.cdf to bucket outcomes. 1.0 = no change.
        """
        if not self.is_fitted:
            raise RuntimeError("Model must be fit() before predict().")

        city = self.city or "NYC"

        # Build feature vector for this prediction
        row = {
            "date": target_date,
            "lead_hours": lead_hours,
            "city": city,
        }
        # Add NWP forecasts (region-filtered)
        for m in self._nwp_feature_models:
            if m in forecasts:
                row[m] = forecasts[m]

        # Build auxiliary data dicts from aux_features
        wind_precip = None
        yesterday_actuals = None
        forecast_drift = None
        rolling_bias = None

        if aux_features:
            key = (city, target_date, lead_hours)
            wind_precip = {
                key: {
                    "wind": aux_features.get("wind"),
                    "precip": aux_features.get("precip"),
                    "shortwave": aux_features.get("shortwave"),
                    "sunshine": aux_features.get("sunshine"),
                    "precip_hours": aux_features.get("precip_hours"),
                    "wind_gust": aux_features.get("wind_gust"),
                    "et0": aux_features.get("et0"),
                    "wind_dir": aux_features.get("wind_dir"),
                }
            }
            if aux_features.get("yesterday_actual") is not None:
                yesterday = (
                    datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=1)
                ).strftime("%Y-%m-%d")
                yesterday_actuals = {(city, yesterday): aux_features["yesterday_actual"]}
            if aux_features.get("forecast_drift") is not None:
                forecast_drift = {(city, target_date): aux_features["forecast_drift"]}
            if aux_features.get("avg_rolling_bias") is not None:
                rolling_bias = {
                    (city, target_date): {
                        "avg_bias": aux_features["avg_rolling_bias"],
                        "max_abs_bias": aux_features.get("max_abs_rolling_bias", 0.0),
                        "bias_drift": aux_features.get("bias_drift", 0.0),
                    }
                }

        features = self._build_feature_vector(
            row,
            wind_precip,
            yesterday_actuals,
            forecast_drift,
            rolling_bias,
        )
        X = np.array([features], dtype=np.float32)

        # Quantile predictions
        q50 = float(self.model_q50.predict(X)[0])
        q10 = float(self.model_q10.predict(X)[0])
        q90 = float(self.model_q90.predict(X)[0])

        # Audit fix: guard against NaN from XGB (common with sparse international features)
        if np.isnan(q50) or np.isnan(q10) or np.isnan(q90):
            log.warning(
                "XGB NaN prediction: %s %s (q10=%.2f q50=%.2f q90=%.2f)",
                city,
                target_date,
                q10,
                q50,
                q90,
            )
            return None

        # Ensure ordering: q10 <= q50 <= q90
        q10 = min(q10, q50)
        q90 = max(q90, q50)

        # Derive std from quantile spread
        reg_mean = q50
        reg_std = max((q90 - q10) / 2.56, 0.5)  # 80% interval -> ~2.56 x sigma

        # Bayesian conjugate update with ERA5 prior
        dt = datetime.strptime(target_date, "%Y-%m-%d")
        clim_mean, clim_std = self.climatological_prior(dt.month, dt.day)

        prior_prec = 1.0 / (clim_std**2)
        like_prec = 1.0 / (reg_std**2)
        post_prec = prior_prec + like_prec
        post_mean = (prior_prec * clim_mean + like_prec * reg_mean) / post_prec
        post_std = float(np.sqrt(1.0 / post_prec))

        # Brier-optimal sigma scaling (same as OLS — shared norm.cdf bottleneck)
        raw_post_std = post_std
        if sigma_multiplier != 1.0:
            post_std = post_std * max(0.5, min(3.0, sigma_multiplier))

        # Bucket probabilities
        from models.bayesian_temp import DEFAULT_BUCKETS

        if buckets is None:
            buckets = DEFAULT_BUCKETS

        bucket_probs = {}
        for label, lo, hi in buckets:
            p = norm.cdf(hi, post_mean, post_std) - norm.cdf(lo, post_mean, post_std)
            bucket_probs[label] = float(p)

        # Effective weights: use feature importances for NWP models
        eff_weights = {}
        for m in self._nwp_feature_models:
            key = f"nwp_{m}"
            if key in self.feature_importances:
                eff_weights[m] = round(self.feature_importances[key], 4)

        return {
            "posterior_mean": round(float(post_mean), 2),
            "posterior_std": round(post_std, 2),
            "raw_posterior_std": round(raw_post_std, 2),
            "sigma_multiplier": round(sigma_multiplier, 2),
            "bucket_probs": bucket_probs,
            "prior": {"mean": round(clim_mean, 2), "std": round(clim_std, 2)},
            "likelihood": {"mean": round(reg_mean, 2), "std": round(reg_std, 2)},
            "effective_weights": eff_weights,
            "lead_hours": lead_hours,
            "intercept": 0.0,  # XGBoost has no explicit intercept
            "ensemble_spread": ensemble_spread,
            "sigma_scaling": 1.0,
            "bias_correction": 0.0,
            "stale_models": 0,
            "xgb_quantiles": {"q10": round(q10, 2), "q50": round(q50, 2), "q90": round(q90, 2)},
        }

    def predict_from_db(
        self,
        target_date: str,
        lead_hours: int = 0,
        buckets: Optional[list[tuple[str, float, float]]] = None,
    ) -> dict:
        """
        Load forecasts from DB and run predict(). Same interface as BayesianTempModel.
        """
        city = self.city or "NYC"
        is_celsius = config.CITIES.get(city, {}).get("temperature_unit") == "celsius"

        conn = self._connect("weather")
        try:
            if is_celsius:
                fc_col = "COALESCE(high_c, ROUND((high_f - 32) * 5.0 / 9.0, 2))"
            else:
                fc_col = "high_f"

            # Filter by lead_hours range to prevent using distant forecasts
            if lead_hours <= 12:
                max_lead = 18
            else:
                max_lead = lead_hours + 12

            rows = conn.execute(
                f"""
                WITH ranked AS (
                    SELECT model, {fc_col} AS forecast, lead_hours,
                           ROW_NUMBER() OVER (
                               PARTITION BY model
                               ORDER BY ABS(COALESCE(lead_hours, 0) - ?) ASC,
                                        fetch_ts DESC
                           ) AS rn
                    FROM nwp_forecasts
                    WHERE valid_date = ?
                      AND high_f IS NOT NULL
                      AND city = ?
                      AND COALESCE(lead_hours, 0) <= ?
                )
                SELECT model, forecast, lead_hours FROM ranked WHERE rn = 1
            """,
                [lead_hours, target_date, city, max_lead],
            ).fetchall()
            forecasts = {m: h for m, h, _ in rows}
            if not forecasts:
                raise ValueError(
                    f"No forecasts in DB for {city} {target_date} near lead={lead_hours}h"
                )

            all_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            nwp_cols = {r[1] for r in conn.execute("PRAGMA table_info(nwp_forecasts)").fetchall()}

            def _avg_expr(column: str) -> str:
                return f"AVG({column})" if column in nwp_cols else "NULL"

            # Load atmospheric auxiliary features for this prediction
            atmo = conn.execute(
                f"""
                SELECT {_avg_expr("wind_max_mph")}, {_avg_expr("precip_sum_in")},
                       {_avg_expr("shortwave_radiation_sum")}, {_avg_expr("sunshine_hours")},
                       {_avg_expr("precip_hours")}, {_avg_expr("wind_gust_mph")},
                       {_avg_expr("et0_mm")}, {_avg_expr("wind_dir_dominant")}
                FROM nwp_forecasts
                WHERE city = ? AND valid_date = ? AND COALESCE(lead_hours, 0) <= ?
            """,
                [city, target_date, max_lead],
            ).fetchone()

            # Yesterday's actual (best effort from wu_daily/nws_daily/station_daily)
            yesterday = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=1)).strftime(
                "%Y-%m-%d"
            )
            yesterday_actual = None

            # Try NWS first if use_nws, then WU, then station_daily
            if self.use_nws and "nws_daily" in all_tables:
                nws_row = conn.execute(
                    "SELECT max_temp FROM nws_daily WHERE city = ? AND date = ?",
                    [city, yesterday],
                ).fetchone()
                if nws_row and nws_row[0] is not None:
                    yesterday_actual = nws_row[0]

            if yesterday_actual is None and "wu_daily" in all_tables:
                wu_row = conn.execute(
                    "SELECT max_temp FROM wu_daily WHERE city = ? AND date = ?",
                    [city, yesterday],
                ).fetchone()
                if wu_row and wu_row[0] is not None:
                    yesterday_actual = wu_row[0]

            if yesterday_actual is None and "station_daily" in all_tables:
                station = config.CITIES.get(city, {}).get("primary_station", "")
                if station:
                    temp_col = "max_temp_c" if is_celsius else "max_temp_f"
                    sd_row = conn.execute(
                        f"SELECT COALESCE({temp_col}, max_temp_f) FROM station_daily "
                        "WHERE station = ? AND date = ?",
                        [station, yesterday],
                    ).fetchone()
                    if sd_row and sd_row[0] is not None:
                        yesterday_actual = sd_row[0]

            # Forecast drift: avg abs change from D-1 to D-0 across models
            drift = None
            drift_row = conn.execute(
                """
                SELECT AVG(ABS(a.high_f - b.high_f))
                FROM nwp_forecasts a
                JOIN nwp_forecasts b
                    ON a.city = b.city AND a.valid_date = b.valid_date
                    AND a.model = b.model
                    AND a.lead_hours = 0 AND b.lead_hours = 24
                WHERE a.city = ? AND a.valid_date = ?
                  AND a.high_f IS NOT NULL AND b.high_f IS NOT NULL
                HAVING COUNT(*) >= 3
            """,
                [city, target_date],
            ).fetchone()
            if drift_row and drift_row[0] is not None:
                drift = drift_row[0]

            # Rolling 7-day model bias (NWS for Kalshi, WU for Polymarket).
            # Per-city query — uses city JOIN (consistent with _load_rolling_bias).
            avg_bias = None
            max_abs_bias = None
            bias_table = "nws_daily" if self.use_nws else "wu_daily"
            if bias_table in all_tables:
                bias_rows = conn.execute(
                    f"""
                    SELECT n.model, n.high_f - w.max_temp as error
                    FROM nwp_forecasts n
                    JOIN {bias_table} w ON n.city = w.city AND n.valid_date = w.date
                    WHERE n.city = ? AND n.lead_hours = 0
                      AND n.high_f IS NOT NULL AND w.max_temp IS NOT NULL
                      AND n.valid_date >= date(?, '-7 days') AND n.valid_date < ?
                """,
                    [city, target_date, target_date],
                ).fetchall()
                if len(bias_rows) >= 5:
                    errors = [r[1] for r in bias_rows]
                    avg_bias = sum(errors) / len(errors)
                    # Per-model average bias
                    model_errs = defaultdict(list)
                    for model, error in bias_rows:
                        model_errs[model].append(error)
                    max_abs_bias = max(abs(sum(errs) / len(errs)) for errs in model_errs.values())

        finally:
            conn.close()

        # Package auxiliary features for predict()
        aux_features = {
            "wind": atmo[0] if atmo else None,
            "precip": atmo[1] if atmo else None,
            "shortwave": atmo[2] if atmo else None,
            "sunshine": atmo[3] if atmo else None,
            "precip_hours": atmo[4] if atmo else None,
            "wind_gust": atmo[5] if atmo else None,
            "et0": atmo[6] if atmo else None,
            "wind_dir": atmo[7] if atmo else None,
            "yesterday_actual": yesterday_actual,
            "forecast_drift": drift,
            "avg_rolling_bias": avg_bias,
            "max_abs_rolling_bias": max_abs_bias,
        }

        return self.predict(
            forecasts, target_date, lead_hours, buckets=buckets, aux_features=aux_features
        )

    # ------------------------------------------------------------------
    # State persistence
    # ------------------------------------------------------------------

    def save_state(self):
        """Serialize and save 3 XGBoost models to xgb_calibration_state."""
        if not self.is_fitted:
            return

        model_version = (
            f"xgb_v2_{datetime.now(ZoneInfo('America/New_York')).strftime('%Y%m%d_%H%M%S')}"
        )

        # Serialize models to bytes via booster
        blobs = {}
        for attr in ("model_q50", "model_q10", "model_q90"):
            model = getattr(self, attr)
            raw_bytes = model.get_booster().save_raw()
            blobs[attr] = raw_bytes

        conn = self._connect("trading")
        try:
            # Ensure table exists
            conn.execute("""
                CREATE TABLE IF NOT EXISTS xgb_calibration_state (
                    id INTEGER PRIMARY KEY,
                    model_version TEXT NOT NULL,
                    n_samples INTEGER,
                    feature_names TEXT,
                    city_encoding TEXT,
                    model_q50 BLOB,
                    model_q10 BLOB,
                    model_q90 BLOB,
                    residual_std REAL,
                    residual_std_by_lead TEXT,
                    feature_importances TEXT,
                    train_metrics TEXT,
                    last_updated TEXT
                )
            """)

            now_str = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%dT%H:%M:%S%z")
            conn.execute(
                """
                INSERT OR REPLACE INTO xgb_calibration_state
                (id, model_version, n_samples, feature_names, city_encoding,
                 model_q50, model_q10, model_q90,
                 residual_std, residual_std_by_lead,
                 feature_importances, train_metrics, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                [
                    self.REGION_IDS.get(self.region, 1),
                    model_version,
                    self.n_samples,
                    json.dumps(self.feature_names),
                    json.dumps(CITY_ENCODING),
                    blobs["model_q50"],
                    blobs["model_q10"],
                    blobs["model_q90"],
                    self.residual_std,
                    json.dumps({str(k): v for k, v in self.residual_std_by_lead.items()}),
                    json.dumps(self.feature_importances),
                    json.dumps(self.train_metrics),
                    now_str,
                ],
            )
            conn.commit()
            self.last_updated = now_str
            log.info("XGBoost state saved: %s (%d samples)", model_version, self.n_samples)
        finally:
            conn.close()

    def load_state(self) -> bool:
        """
        Load serialized XGBoost models from xgb_calibration_state.

        Returns True if loaded, False if no saved state exists.
        """
        import xgboost as xgb

        conn = self._connect("trading")
        conn.row_factory = sqlite3.Row
        try:
            # Check if table exists
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='xgb_calibration_state'"
            ).fetchone()
            if not exists:
                return False

            region_id = self.REGION_IDS.get(self.region, 1)
            row = conn.execute(
                "SELECT * FROM xgb_calibration_state WHERE id = ?", [region_id]
            ).fetchone()
            if not row and region_id != 1:
                # Fall back to global model if regional not yet trained
                row = conn.execute("SELECT * FROM xgb_calibration_state WHERE id = 1").fetchone()
        finally:
            conn.close()

        if not row:
            return False

        self.n_samples = row["n_samples"]
        saved_feature_names = json.loads(row["feature_names"])
        expected_features = _build_feature_names(self.region)
        if len(saved_feature_names) != len(expected_features):
            log.warning(
                "XGB-%s feature count mismatch: saved=%d, expected=%d. "
                "Model needs retrain with new feature set.",
                self.region.upper(),
                len(saved_feature_names),
                len(expected_features),
            )
        # Use saved feature names (model was trained with these)
        self.feature_names = saved_feature_names
        self.residual_std = row["residual_std"]
        self.residual_std_by_lead = {
            int(k): v for k, v in json.loads(row["residual_std_by_lead"]).items()
        }
        self.feature_importances = json.loads(row["feature_importances"])
        self.train_metrics = json.loads(row["train_metrics"])

        # C4 fix: use XGBRegressor.load_model() instead of private _Booster attribute
        for attr in ("model_q50", "model_q10", "model_q90"):
            raw_bytes = row[attr]
            if raw_bytes is None:
                return False
            model = xgb.XGBRegressor()
            model.load_model(bytearray(raw_bytes))
            setattr(self, attr, model)

        # Restore the city encoding that was used during training.
        # Adding new cities to config shifts alphabetical indices, breaking
        # inference for ALL existing cities if we use the runtime encoding.
        saved_encoding = row["city_encoding"]
        if saved_encoding:
            global CITY_ENCODING
            CITY_ENCODING = json.loads(saved_encoding)
            log.info("Restored saved city_encoding (%d cities)", len(CITY_ENCODING))

        # Rebuild NWP model list from saved feature names
        # (ensures predict() uses same NWP set as training)
        self._nwp_feature_models = [
            name.replace("nwp_", "") for name in self.feature_names if name.startswith("nwp_")
        ]

        self.is_fitted = True
        self.last_updated = row["last_updated"]
        log.info(
            "XGBoost state loaded: %d samples, %d features, version=%s, updated=%s",
            self.n_samples,
            len(self.feature_names),
            row["model_version"],
            self.last_updated,
        )
        return True

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def diagnostics(self) -> str:
        """Human-readable summary."""
        if not self.is_fitted:
            return "XGBoost model not fitted yet."

        lines = [
            "=" * 65,
            "XGBoost Temperature Model — Diagnostics",
            "=" * 65,
            "",
            f"Training samples:  {self.n_samples}",
            f"Feature count:     {len(self.feature_names)}",
            f"Residual std:      {self.residual_std:.2f}",
            "",
            "--- Residual std by lead ---",
        ]
        for lh in LEAD_HOURS:
            s = self.residual_std_by_lead.get(lh, self.residual_std)
            lines.append(f"  D-{lh // 24}: {s:.2f}")

        lines.extend(["", "--- Top 15 feature importances ---"])
        sorted_fi = sorted(self.feature_importances.items(), key=lambda x: -x[1])[:15]
        for name, imp in sorted_fi:
            lines.append(f"  {name:25s}  {imp:.4f}")

        if self.train_metrics:
            lines.extend(["", "--- Per-city MAE (all leads) ---"])
            for city_name in sorted(self.train_metrics):
                city_data = self.train_metrics[city_name]
                maes = [v["mae"] for v in city_data.values() if "mae" in v]
                if maes:
                    unit = (
                        "°C"
                        if config.CITIES.get(city_name, {}).get("temperature_unit") == "celsius"
                        else "°F"
                    )
                    lines.append(f"  {city_name:15s}  MAE={np.mean(maes):.2f}{unit}")

        return "\n".join(lines)
