"""Background model trainer: fits models periodically, publishes to Redis (#23).

Runs BayesianTempModel.fit() unchanged, then serializes coefficients to Redis
and publishes a model_refit event. Trainer runs in a thread pool to avoid
blocking the async event loop.
"""

import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from models.bayesian_temp import BayesianTempModel
from v2 import config as v2cfg

log = logging.getLogger(__name__)


def _fit_city(city: str) -> dict | None:
    """Fit model for one city (sync, runs in thread pool).

    Returns Redis HASH data dict on success, None on failure.
    """
    try:
        model = BayesianTempModel(city=city, use_wu=config.WU_TRAIN_ENABLED)
        model.fit()
        model.save_state()  # Write to SQLite (canonical)

        # Build Redis-compatible data dict
        coefs = json.dumps({"beta": model.beta, "gamma": model.gamma})
        std_by_lead = json.dumps({str(k): v for k, v in model.residual_std_by_lead.items()})
        rolling_bias = json.dumps({str(k): v for k, v in model.rolling_bias.items()})
        rolling_n = json.dumps({str(k): v for k, v in model.rolling_n.items()})

        data = {
            "city": city,
            "intercept": str(model.intercept),
            "regression_coefs": coefs,
            "residual_std": str(model.residual_std),
            "residual_std_by_lead": std_by_lead,
            "delta": str(model.delta),
            "delta_n": str(model.ensemble_cal_samples),
            "delta_calibrated": str(int(model.delta_calibrated)),
            "mean_spread": str(model.mean_spread),
            "rolling_bias": rolling_bias,
            "rolling_n": rolling_n,
            "models_used": json.dumps(model.models_used),
            "n_samples": str(model.n_samples),
            "last_updated": datetime.now(timezone.utc).isoformat(),
        }

        # Per-lead state
        if model.use_per_lead:
            data["per_lead_state"] = json.dumps(
                {
                    "models": {str(k): v for k, v in model.per_lead_models.items()},
                    "intercept": {str(k): v for k, v in model.per_lead_intercept.items()},
                    "beta": {str(k): v for k, v in model.per_lead_beta.items()},
                    "n": {str(k): v for k, v in model.per_lead_n.items()},
                    "r2": {str(k): v for k, v in model.per_lead_r2.items()},
                }
            )

        log.info(
            "Fitted %s: N=%d, δ=%.4f%s",
            city,
            model.n_samples,
            model.delta,
            " (per-lead)" if model.use_per_lead else "",
        )
        return data

    except Exception:
        log.exception("Fit failed for %s", city)
        return None


async def train_city(redis, bus, city: str) -> bool:
    """Fit one city in a thread, publish to Redis + event bus."""
    # Run sync fit() in thread pool
    data = await asyncio.to_thread(_fit_city, city)
    if data is None:
        return False

    # Write to Redis
    key = v2cfg.KEY_MODEL.format(city=city)
    await redis.hset(key, mapping=data)

    # Publish refit event
    if bus is not None:
        stream = v2cfg.STREAM_MODEL.format(city=city)
        await bus.publish(
            stream,
            {
                "type": "model_refit",
                "city": city,
                "n_samples": data["n_samples"],
                "delta": data["delta"],
            },
        )

    return True


async def trainer_loop(redis, bus):
    """Background loop: fit all cities periodically."""
    while True:
        log.info("Starting model training cycle for %d cities", len(config.CITIES))
        fitted = 0
        failed = []
        for city_name in config.CITIES:
            if await train_city(redis, bus, city_name):
                fitted += 1
            else:
                failed.append(city_name)
            # Small delay between cities to avoid CPU spikes
            await asyncio.sleep(1)

        if failed:
            log.warning(
                "Training cycle: %d/%d fitted, failed: %s",
                fitted,
                len(config.CITIES),
                ", ".join(failed),
            )
        else:
            log.info(
                "Training cycle complete: %d/%d cities fitted",
                fitted,
                len(config.CITIES),
            )
        await asyncio.sleep(v2cfg.TRAINER_INTERVAL)
