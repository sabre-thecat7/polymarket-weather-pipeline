"""In-memory model server: holds fitted coefficients, serves predict() (#23).

Loads model state from Redis (or SQLite fallback). predict() is pure math,
no DB queries, <10ms per call. Hot-reloads when trainer publishes new coefficients.
"""

import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from models.bayesian_temp import BayesianTempModel

log = logging.getLogger(__name__)


class ModelServer:
    """Holds fitted model state in memory. predict() is pure math."""

    def __init__(self):
        self._models: dict[str, BayesianTempModel] = {}

    @property
    def cities(self) -> list[str]:
        return list(self._models.keys())

    def is_loaded(self, city: str) -> bool:
        m = self._models.get(city)
        return m is not None and m.is_fitted

    def load_from_sqlite(self, city: str) -> bool:
        """Load model state from SQLite via existing load_state()."""
        model = BayesianTempModel(city=city)
        if model.load_state():
            self._models[city] = model
            return True
        return False

    def load_all_from_sqlite(self) -> int:
        """Load all city models from SQLite. Returns count loaded."""
        count = 0
        for city_name in config.CITIES:
            if self.load_from_sqlite(city_name):
                count += 1
        log.info("Loaded %d/%d models from SQLite", count, len(config.CITIES))
        return count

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

            # Validate residual_std is positive (needed for predictions)
            if model.residual_std <= 0:
                log.warning(
                    "Skipping %s: residual_std=%.4f (non-positive)", city, model.residual_std
                )
                return False

            # Validate per-lead residual_std values (division-by-zero in _dynamic_sigma)
            bad_leads = [k for k, v in model.residual_std_by_lead.items() if v <= 0]
            if bad_leads:
                log.warning(
                    "Skipping %s: residual_std_by_lead has non-positive values for leads %s",
                    city,
                    bad_leads,
                )
                return False

            model.is_fitted = True
            self._models[city] = model
            log.info(
                "Model loaded from Redis for %s: N=%d, δ=%.4f",
                city,
                model.n_samples,
                model.delta,
            )
            return True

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
        """Load all city models from Redis. Falls back to SQLite."""
        count = 0
        for city_name in config.CITIES:
            if await self.load_from_redis(redis, city_name):
                count += 1
            elif self.load_from_sqlite(city_name):
                count += 1
        log.info("Loaded %d/%d models (Redis + SQLite fallback)", count, len(config.CITIES))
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
            lead_hours: 0, 24, 48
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

        return model.predict(
            forecasts,
            target_date,
            lead_hours,
            ensemble_spread=ensemble_spread,
            buckets=buckets,
        )

    async def on_model_refit(self, redis, city: str):
        """Called when trainer publishes new coefficients. Hot-reload."""
        if await self.load_from_redis(redis, city):
            log.info("Hot-reloaded model for %s", city)
        else:
            log.warning("Failed to hot-reload model for %s", city)
