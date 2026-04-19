"""In-memory model server: holds fitted coefficients, serves predict() (#23).

Loads model state from Redis (or SQLite fallback). predict() is pure math,
no DB queries, <10ms per call. Hot-reloads when trainer publishes new coefficients.
"""

import json
import logging
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn
from models.bayesian_temp import BayesianTempModel
from models.xgboost_temp import XGBoostTempModel
from v2.bucket_calibrator import BucketCalibrator, SigmaCalibrator
from v2.conformal import ConformalOLSWrapper, ConformalXGBWrapper
from v2.model_registry import ModelConfig, ModelRegistry, is_us

log = logging.getLogger(__name__)

VALID_MODEL_BIAS_LEADS = {0, 24, 48, 72}


class ModelServer:
    """Holds fitted OLS + XGB model state in memory. predict() is pure math."""

    def __init__(self, registry: ModelRegistry | None = None):
        self._models: dict[str, BayesianTempModel] = {}  # OLS per-city
        self.model_validation_failures: dict[str, dict[str, int]] = {}  # {city: {source: count}}
        self._xgb: XGBoostTempModel | None = None  # XGB fallback (global)
        self._xgb_us: XGBoostTempModel | None = None  # XGB regional US
        self._xgb_intl: XGBoostTempModel | None = None  # XGB regional INTL
        self._registry = registry or ModelRegistry()
        # Conformal wrappers (shadow mode)
        self._conformal_ols: dict[str, ConformalOLSWrapper] = {}  # city → wrapper
        self._conformal_xgb_us: ConformalXGBWrapper | None = None
        self._conformal_xgb_intl: ConformalXGBWrapper | None = None
        # Per-bucket isotonic calibration (replaces conformal OLS)
        self._bucket_calibrator = BucketCalibrator()  # OLS calibrations
        self._xgb_bucket_calibrator = BucketCalibrator()  # XGB calibrations (separate)
        # Brier-optimal sigma multipliers (Layer 1: pre-norm.cdf)
        self._sigma_calibrator = SigmaCalibrator()  # OLS sigma
        self._xgb_sigma_calibrator = SigmaCalibrator()  # XGB sigma
        # Register shadow variants (CQR only — conformal OLS replaced by calibrator)
        self._register_conformal_shadows()

    @property
    def cities(self) -> list[str]:
        return list(self._models.keys())

    def is_loaded(self, city: str) -> bool:
        m = self._models.get(city)
        return m is not None and m.is_fitted

    def load_from_sqlite(self, city: str) -> bool:
        """Load model state from SQLite and validate before installing."""
        model = BayesianTempModel(city=city)
        if model.load_state():
            return self._validate_and_install(city, model, source="sqlite")
        return False

    def load_all_from_sqlite(self) -> int:
        """Load all city models from SQLite. Returns count loaded."""
        count = 0
        for city_name in config.CITIES:
            if self.load_from_sqlite(city_name):
                count += 1
        log.info("Loaded %d/%d OLS models from SQLite", count, len(config.CITIES))
        return count

    def load_xgb(self) -> bool:
        """Load regional XGBoost models (US + INTL) with global fallback."""
        loaded = 0
        for region, attr in [("us", "_xgb_us"), ("intl", "_xgb_intl"), ("global", "_xgb")]:
            try:
                model = XGBoostTempModel(region=region)
                if model.load_state():
                    setattr(self, attr, model)
                    log.info(
                        "XGB-%s loaded: N=%d, residual_std=%.2f, last=%s",
                        region.upper(),
                        model.n_samples,
                        model.residual_std,
                        model.last_updated or "?",
                    )
                    loaded += 1
            except Exception:
                log.exception("Failed to load XGB-%s", region.upper())

        if loaded == 0:
            log.warning("No XGB models loaded — XGB predictions unavailable")
            return False
        return True

    def xgb_loaded(self) -> bool:
        return (
            (self._xgb_us is not None and self._xgb_us.is_fitted)
            or (self._xgb_intl is not None and self._xgb_intl.is_fitted)
            or (self._xgb is not None and self._xgb.is_fitted)
        )

    @property
    def registry(self) -> ModelRegistry:
        return self._registry

    def _get_xgb_for_city(self, city: str) -> XGBoostTempModel | None:
        """Get the right XGB model for a city (regional first, global fallback)."""
        if is_us(city):
            if self._xgb_us and self._xgb_us.is_fitted:
                return self._xgb_us
        else:
            if self._xgb_intl and self._xgb_intl.is_fitted:
                return self._xgb_intl
        # Fallback to global
        return self._xgb if self._xgb and self._xgb.is_fitted else None

    def load_from_redis_data(self, city: str, data: dict) -> bool:
        """Load model state from a Redis HASH data dict.

        The Redis HASH stores the same fields as calibration_state,
        so we reconstruct the model the same way load_state() does.
        """
        model = BayesianTempModel(city=city)

        try:
            # Validate minimum required fields
            if not data.get("n_samples") or int(data.get("n_samples", 0)) == 0:
                log.warning("Skipping %s: no samples in Redis state", city)
                return False

            coefs = json.loads(data.get("regression_coefs", "{}"))
            model.beta = coefs.get("beta", {})
            model.gamma = coefs.get("gamma", {})
            model.seasonal_sin = coefs.get("seasonal_sin", 0.0)
            model.seasonal_cos = coefs.get("seasonal_cos", 0.0)
            model.ridge_alpha_global = float(coefs.get("ridge_alpha_global", 0.0) or 0.0)
            model.ridge_alpha_cv_mse_global = coefs.get("ridge_alpha_cv_mse_global")
            if model.ridge_alpha_cv_mse_global is not None:
                model.ridge_alpha_cv_mse_global = float(model.ridge_alpha_cv_mse_global)
            model.ridge_alpha_best_global = float(coefs.get("ridge_alpha_best_global", 0.0) or 0.0)
            best_cv_mse = coefs.get("ridge_alpha_best_cv_mse_global")
            model.ridge_alpha_best_cv_mse_global = (
                float(best_cv_mse) if best_cv_mse is not None else None
            )
            model.ridge_alpha_fold_count_global = int(
                coefs.get("ridge_alpha_fold_count_global", 0) or 0
            )
            model.ridge_alpha_by_lead = {
                int(k): float(v) for k, v in coefs.get("ridge_alpha_by_lead", {}).items()
            }
            model.ridge_alpha_cv_mse_by_lead = {
                int(k): float(v) for k, v in coefs.get("ridge_alpha_cv_mse_by_lead", {}).items()
            }
            model.ridge_alpha_best_by_lead = {
                int(k): float(v) for k, v in coefs.get("ridge_alpha_best_by_lead", {}).items()
            }
            model.ridge_alpha_best_cv_mse_by_lead = {
                int(k): float(v)
                for k, v in coefs.get("ridge_alpha_best_cv_mse_by_lead", {}).items()
            }
            model.ridge_alpha_fold_count_by_lead = {
                int(k): int(v) for k, v in coefs.get("ridge_alpha_fold_count_by_lead", {}).items()
            }
            model.ridge_alpha_selection_reason_global = coefs.get(
                "ridge_alpha_selection_reason_global", ""
            )
            model.ridge_alpha_selection_reason_by_lead = {
                int(k): str(v)
                for k, v in coefs.get("ridge_alpha_selection_reason_by_lead", {}).items()
            }
            admissible_global = coefs.get("ridge_alpha_admissible_mse_global")
            model.ridge_alpha_admissible_mse_global = (
                float(admissible_global) if admissible_global is not None else None
            )
            model.ridge_alpha_admissible_mse_by_lead = {
                int(k): float(v)
                for k, v in coefs.get("ridge_alpha_admissible_mse_by_lead", {}).items()
            }
            model.intercept = float(data.get("intercept", 0))
            model.residual_std = float(data.get("residual_std", 0))
            model.residual_std_by_lead = {
                int(k): float(v)
                for k, v in json.loads(data.get("residual_std_by_lead", "{}")).items()
            }
            model.delta = float(data.get("delta", 0.15))
            model.ensemble_cal_samples = int(data.get("delta_n", 0))
            model.delta_calibrated = data.get("delta_calibrated", "0") == "1"
            model.mean_spread = float(data.get("mean_spread", 0))
            model.n_samples = int(data.get("n_samples", 0))
            model.models_used = json.loads(data.get("models_used", "[]"))
            model.rolling_bias = {
                int(k): float(v) for k, v in json.loads(data.get("rolling_bias", "{}")).items()
            }
            model.rolling_n = {
                int(k): int(v) for k, v in json.loads(data.get("rolling_n", "{}")).items()
            }

            # Pre-regression model biases (type coercion + validation in _normalize_model_biases)
            model.model_biases = json.loads(data.get("model_biases", "{}"))

            # Per-lead state
            pls_raw = data.get("per_lead_state")
            if pls_raw:
                pls = json.loads(pls_raw)
                model.per_lead_models = {int(k): v for k, v in pls["models"].items()}
                model.per_lead_intercept = {int(k): float(v) for k, v in pls["intercept"].items()}
                model.per_lead_beta = {int(k): v for k, v in pls["beta"].items()}
                model.per_lead_n = {int(k): int(v) for k, v in pls["n"].items()}
                model.per_lead_r2 = {int(k): float(v) for k, v in pls["r2"].items()}
                model.use_per_lead = True

            return self._validate_and_install(city, model, source="redis")

        except (json.JSONDecodeError, ValueError, KeyError, TypeError) as e:
            log.error("Failed to deserialize model from Redis for %s: %s", city, e)
            return False
        except Exception:
            log.exception("Unexpected error loading model from Redis for %s", city)
            return False

    async def load_from_redis(self, redis, city: str) -> bool:
        """Load model state from Redis HASH."""
        from v2 import config as v2cfg

        key = v2cfg.KEY_MODEL.format(city=city)
        data = await redis.hgetall(key)
        if not data:
            return False
        return self.load_from_redis_data(city, data)

    async def load_all_from_redis(self, redis) -> int:
        """Load all city models from Redis. Falls back to SQLite. Also loads XGB."""
        count = 0
        for city_name in config.CITIES:
            if await self.load_from_redis(redis, city_name):
                count += 1
            elif self.load_from_sqlite(city_name):
                self._record_validation_failure(city_name, "redis_fallback")
                log.error(
                    "Redis load failed for %s — fell back to SQLite (degraded redundancy)",
                    city_name,
                )
                count += 1
            else:
                log.critical(
                    "Both Redis and SQLite failed for %s — city will not trade",
                    city_name,
                )
        log.info("Loaded %d/%d OLS models (Redis + SQLite fallback)", count, len(config.CITIES))

        # Load XGB global model (SQLite only — not stored in Redis)
        self.load_xgb()

        # Load Brier-optimal sigma multipliers (Layer 1) — OLS + XGB separate
        try:
            sig_ols = self._sigma_calibrator.load_from_db(signal_source="ols")
            sig_xgb = self._xgb_sigma_calibrator.load_from_db(signal_source="xgb")
            if sig_ols == 0 and sig_xgb == 0:
                log.info("No sigma calibrations in DB — using mult=1.0 (uncalibrated)")
            else:
                log.info("Loaded sigma calibrations: OLS=%d, XGB=%d", sig_ols, sig_xgb)
        except Exception:
            log.warning("Failed to load sigma calibrations", exc_info=True)

        # Load per-bucket isotonic calibration (Layer 2) — OLS + XGB separate
        try:
            loaded_ols = self._bucket_calibrator.load_from_db(signal_source="ols")
            loaded_xgb = self._xgb_bucket_calibrator.load_from_db(signal_source="xgb")
            if loaded_ols == 0 and loaded_xgb == 0:
                log.info("No bucket calibrations in DB — will calibrate on first trainer cycle")
            else:
                log.info("Loaded bucket calibrations: OLS=%d, XGB=%d", loaded_ols, loaded_xgb)
        except Exception:
            log.warning("Failed to load bucket calibrations", exc_info=True)

        return count

    def predict(
        self,
        city: str,
        forecasts: dict[str, float],
        target_date: str,
        lead_hours: int,
        ensemble_spread: float | None = None,
        buckets: list | None = None,
    ) -> dict:
        """Pure math prediction. No DB queries. <10ms.

        Args:
            city: City name
            forecasts: {model_name: temp_f} dict
            target_date: YYYY-MM-DD
            lead_hours: 0, 24
            ensemble_spread: Ensemble spread in °F (optional)
            buckets: List of (label, lo, hi) tuples (optional)

        Returns:
            Dict with posterior_mean, posterior_std, bucket_probs, etc.
        """
        model = self._models.get(city)
        if not model or not model.is_fitted:
            raise RuntimeError(f"No fitted model for {city}")

        # Ensure ensemble_spread is float (Redis stores strings)
        if ensemble_spread is not None:
            ensemble_spread = float(ensemble_spread)

        # Layer 1: Brier-optimal sigma multiplier
        sigma_mult = self._sigma_calibrator.get_multiplier(city, lead_hours, "ols")

        result = model.predict(
            forecasts,
            target_date,
            lead_hours,
            ensemble_spread=ensemble_spread,
            buckets=buckets,
            sigma_multiplier=sigma_mult,
        )

        # Layer 2: per-bucket isotonic calibration
        if self._bucket_calibrator.is_calibrated(city, lead_hours):
            raw_probs = result["bucket_probs"]
            calibrated_probs = self._bucket_calibrator.apply(city, lead_hours, raw_probs)
            if calibrated_probs is not raw_probs:
                # Calibration applied (not degeneracy fallback)
                result["raw_bucket_probs"] = dict(raw_probs)
                result["bucket_probs"] = calibrated_probs
                result["calibrated"] = True

        return result

    def predict_xgb(
        self,
        city: str,
        forecasts: dict[str, float],
        target_date: str,
        lead_hours: int,
        ensemble_spread: float | None = None,
        buckets: list | None = None,
    ) -> dict:
        """XGBoost prediction. Routes to regional model (US/INTL) with global fallback."""
        xgb_model = self._get_xgb_for_city(city)
        if not xgb_model:
            raise RuntimeError("XGB model not loaded")

        # Create a city-scoped deep copy to avoid race conditions
        # (shallow copy shares mutable _era5_models dict — concurrent city predictions corrupt priors)
        import copy

        xgb_local = copy.deepcopy(xgb_model)
        xgb_local.city = city

        if ensemble_spread is not None:
            ensemble_spread = float(ensemble_spread)

        # Layer 1: Brier-optimal sigma multiplier for XGB
        sigma_mult = self._xgb_sigma_calibrator.get_multiplier(city, lead_hours, "xgb")

        result = xgb_local.predict(
            forecasts,
            target_date,
            lead_hours,
            ensemble_spread=ensemble_spread,
            buckets=buckets,
            sigma_multiplier=sigma_mult,
        )

        # Layer 2: per-bucket isotonic calibration for XGB
        if self._xgb_bucket_calibrator.is_calibrated(city, lead_hours):
            raw_probs = result["bucket_probs"]
            calibrated_probs = self._xgb_bucket_calibrator.apply(city, lead_hours, raw_probs)
            if calibrated_probs is not raw_probs:
                result["raw_bucket_probs"] = dict(raw_probs)
                result["bucket_probs"] = calibrated_probs
                result["xgb_calibrated"] = True

        return result

    def primary_model(self, city: str, lead_hours: int = 0) -> str:
        """Strategy G routing via registry. Returns model name ("ols" or "xgb")."""
        cfg = self._registry.get_primary(city, lead_hours)
        if cfg is not None:
            # For XGB, verify model is actually loaded; fallback to OLS
            if cfg.name == "xgb" and not self.xgb_loaded():
                return "ols"
            return cfg.name
        # Fallback: OLS always available
        return "ols"

    def _register_conformal_shadows(self):
        """Register shadow prediction variants in registry.

        Note: ols_conformal removed — replaced by per-bucket isotonic calibration
        applied directly in predict(). Only CQR remains as shadow.
        """
        self._registry.add(
            ModelConfig(
                name="xgb",
                variant="xgb_cqr",
                region="*",
                leads=[0, 24],
                role="shadow",
                predict_fn="predict_cqr",
            )
        )

    def set_conformal_ols(self, city: str, wrapper: ConformalOLSWrapper):
        """Set a calibrated OLS conformal wrapper for a city."""
        self._conformal_ols[city] = wrapper

    def set_conformal_xgb(self, region: str, wrapper: ConformalXGBWrapper):
        """Set a calibrated XGB CQR wrapper for a region."""
        if region == "us":
            self._conformal_xgb_us = wrapper
        else:
            self._conformal_xgb_intl = wrapper

    def predict_conformal(
        self,
        city: str,
        forecasts: dict[str, float],
        target_date: str,
        lead_hours: int,
        ensemble_spread: float | None = None,
        buckets: list | None = None,
    ) -> dict:
        """OLS prediction with conformal uncertainty intervals."""
        # Run base OLS prediction
        base = self.predict(city, forecasts, target_date, lead_hours, ensemble_spread, buckets)

        # Apply conformal wrapper if calibrated for this city
        wrapper = self._conformal_ols.get(city)
        if wrapper and wrapper.is_calibrated:
            return wrapper.predict_conformal(base, lead_hours)

        # Fallback: return base prediction with marker (bucket_probs unchanged = base OLS)
        base["conformal_bucket_probs"] = dict(base.get("bucket_probs", {}))
        base["base_bucket_probs"] = dict(base.get("bucket_probs", {}))
        base["conformal_width"] = base.get("posterior_std", 2.0)
        base["conformal_fallback"] = True
        return base

    def predict_cqr(
        self,
        city: str,
        forecasts: dict[str, float],
        target_date: str,
        lead_hours: int,
        ensemble_spread: float | None = None,
        buckets: list | None = None,
    ) -> dict:
        """XGB prediction with CQR-adjusted uncertainty intervals."""
        # Run base XGB prediction
        base = self.predict_xgb(city, forecasts, target_date, lead_hours, ensemble_spread, buckets)

        # Apply CQR wrapper if calibrated for this region
        wrapper = self._conformal_xgb_us if is_us(city) else self._conformal_xgb_intl
        if wrapper and wrapper.is_calibrated:
            return wrapper.predict_cqr(base, lead_hours)

        # Fallback: return base prediction with marker (bucket_probs unchanged = base XGB)
        base["cqr_bucket_probs"] = dict(base.get("bucket_probs", {}))
        base["base_bucket_probs"] = dict(base.get("bucket_probs", {}))
        base["cqr_adjustment"] = 0.0
        base["cqr_fallback"] = True
        return base

    # ── Pillar 3 helpers: calibration quality + XGB bucket prob ──────────

    def isotonic_sample_count(self, city: str, lead_hours: int, source: str = "ols") -> int:
        """Number of isotonic calibration samples for (city, lead, source)."""
        try:
            conn = get_conn("trading")
            lead_bucket = "d0" if lead_hours <= 12 else "d1"
            row = conn.execute(
                """SELECT n_pairs FROM bucket_calibration_state
                   WHERE city=? AND lead=? AND signal_source=? AND side='all'
                   LIMIT 1""",
                (city, lead_bucket, source),
            ).fetchone()
            conn.close()
            return row[0] if row else 0
        except Exception:
            return 0

    def sigma_multiplier_for(self, city: str, lead_hours: int, source: str = "ols") -> float:
        """Sigma multiplier for (city, lead, source). 1.0 if uncalibrated."""
        try:
            conn = get_conn("trading")
            lead_bucket = "d0" if lead_hours <= 12 else "d1"
            row = conn.execute(
                """SELECT sigma_multiplier FROM sigma_calibration_state
                   WHERE city=? AND lead=? AND signal_source=?
                   LIMIT 1""",
                (city, lead_bucket, source),
            ).fetchone()
            conn.close()
            return row[0] if row and row[0] else 1.0
        except Exception:
            return 1.0

    def xgb_bucket_prob(self, city: str, target_date: str, bucket_short: str) -> float | None:
        """XGB probability for a specific bucket from most recent signal."""
        try:
            conn = get_conn("trading")
            row = conn.execute(
                """SELECT our_prob FROM v2_signals
                   WHERE city=? AND market_date=? AND bucket=?
                   AND signal_source='xgb'
                   ORDER BY ts DESC LIMIT 1""",
                (city, target_date, bucket_short),
            ).fetchone()
            conn.close()
            return row[0] if row else None
        except Exception:
            return None

    def _normalize_model_biases(self, model: BayesianTempModel) -> None:
        """Normalize and validate model_biases into {str: {int: float}}."""
        normalized: dict[str, dict[int, float]] = {}
        for model_name, leads in (model.model_biases or {}).items():
            if not isinstance(model_name, str):
                raise ValueError(f"model_biases key must be str, got {type(model_name)}")
            if not isinstance(leads, dict):
                raise ValueError(f"model_biases[{model_name}] must be dict, got {type(leads)}")

            parsed_leads: dict[int, float] = {}
            for lead_raw, bias_raw in leads.items():
                lead = int(lead_raw)
                if lead not in VALID_MODEL_BIAS_LEADS:
                    raise ValueError(f"model_biases lead {lead} not in {VALID_MODEL_BIAS_LEADS}")
                bias = float(bias_raw)
                if not math.isfinite(bias):
                    raise ValueError(f"model_biases bias {bias} is not finite")
                parsed_leads[lead] = bias

            normalized[model_name] = parsed_leads

        model.model_biases = normalized

    def _validate_and_install(self, city: str, model: BayesianTempModel, source: str) -> bool:
        """Validate a loaded model and install it only when it is safe to serve."""
        if model.n_samples <= 0:
            log.warning("Skipping %s: n_samples=%d from %s", city, model.n_samples, source)
            self._record_validation_failure(city, f"{source}_validation")
            return False

        if model.residual_std <= 0:
            log.warning(
                "Skipping %s: residual_std=%.4f (non-positive, source=%s)",
                city,
                model.residual_std,
                source,
            )
            self._record_validation_failure(city, f"{source}_validation")
            return False

        bad_leads = [lead for lead, value in model.residual_std_by_lead.items() if value <= 0]
        if bad_leads:
            log.warning(
                "Skipping %s: residual_std_by_lead has non-positive values for leads %s (source=%s)",
                city,
                bad_leads,
                source,
            )
            self._record_validation_failure(city, f"{source}_validation")
            return False

        try:
            self._normalize_model_biases(model)
        except ValueError as exc:
            log.warning("Skipping %s: invalid model_biases from %s: %s", city, source, exc)
            self._record_validation_failure(city, f"{source}_validation")
            return False

        if source == "redis" and not self._check_model_biases_parity(city, model):
            self._record_validation_failure(city, "redis_parity")
            return False

        model.is_fitted = True
        self._models[city] = model
        log.info(
            "Model loaded from %s for %s: N=%d, δ=%.4f",
            source.upper(),
            city,
            model.n_samples,
            model.delta,
        )
        return True

    def _check_model_biases_parity(self, city: str, model: BayesianTempModel) -> bool:
        """Check if model_biases from Redis matches SQLite ground truth.

        Returns False if SQLite has non-empty model_biases but the model doesn't.
        Used only for Redis-sourced loads (SQLite is the source of truth).
        """
        if model.model_biases:
            return True
        conn = None
        try:
            conn = get_conn("trading")
            row = conn.execute(
                "SELECT model_biases FROM calibration_state WHERE city = ?", (city,)
            ).fetchone()
            if row is None:
                return True
            sqlite_mb = row[0] if isinstance(row, (tuple, list)) else row["model_biases"]
            if not sqlite_mb or sqlite_mb in ("{}", "null"):
                return True
            parsed = json.loads(sqlite_mb)
            if not parsed or all(not leads for leads in parsed.values()):
                return True
            log.error(
                "model_biases parity failure for %s: SQLite has %d model-lead combos "
                "but Redis-loaded model has none",
                city,
                sum(len(leads) for leads in parsed.values()),
            )
            return False
        except Exception:
            log.warning(
                "model_biases parity check failed for %s (DB error), allowing load",
                city,
                exc_info=True,
            )
            return True
        finally:
            if conn is not None:
                conn.close()

    def _record_validation_failure(self, city: str, source: str):
        """Record a validation failure for diagnostics."""
        city_failures = self.model_validation_failures.setdefault(city, {})
        city_failures[source] = city_failures.get(source, 0) + 1

    async def on_model_refit(self, redis, city: str):
        """Called when trainer publishes new coefficients. Hot-reload.

        If the new model fails validation, keep the previous model in place.
        Never replace a working model with a broken one.
        """
        previous = self._models.get(city)
        if await self.load_from_redis(redis, city):
            log.info("Hot-reloaded model for %s", city)
        else:
            # Restore previous model if reload failed
            if previous is not None:
                self._models[city] = previous
                self._record_validation_failure(city, "redis")
                log.error(
                    "Failed to hot-reload model for %s — keeping previous model (N=%d)",
                    city,
                    previous.n_samples,
                )
            else:
                log.warning("Failed to hot-reload model for %s (no previous model)", city)
