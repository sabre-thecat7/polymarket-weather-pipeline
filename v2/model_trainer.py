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
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

import config
from models.bayesian_temp import BayesianTempModel
from models.xgboost_temp import XGBoostTempModel
from split_db_reads import load_wu_city_actuals
from v2 import config as v2cfg
from v2.bucket_calibrator import BucketCalibrator
from v2.conformal import ConformalOLSWrapper, ConformalXGBWrapper
from v2.model_publish_audit import run_model_publish_audit

log = logging.getLogger(__name__)

# XGB retrains weekly (Sunday). OLS retrains every TRAINER_INTERVAL (6h).
# Daily warm-start (Mon-Sat) adds 50 rounds on top of existing model.
_XGB_RETRAIN_DAY = 6  # 0=Mon, 6=Sun
_XGB_WARM_START_ROUNDS = 250  # Daily retrain rounds (was 50 — too few, caused 83% MAE regression vs Sunday 500-round model)
_XGB_MAX_OUTLIER_CITIES = 3  # Skip warm-start if >3 cities have WU outliers


def _fit_city(city: str) -> dict | None:
    """Fit + audit one city model (sync, runs in thread pool).

    Returns a dict with publish status, audit payload, and model_data (on pass).
    """
    try:
        model = BayesianTempModel(city=city, use_wu=config.WU_TRAIN_ENABLED)
        model.fit()

        audit = run_model_publish_audit(city, model)
        audit_dict = audit.to_dict()

        if not audit.passed:
            metrics = audit_dict.get("metrics", {})
            log.warning(
                "Model publish audit BLOCK for %s: reasons=%s worst_weight_d0d1=%s neg_ratio_d0d1=%s neg_abs_d0d1=%s p95_gap=%s",
                city,
                ",".join(audit_dict.get("reasons", [])),
                metrics.get("worst_weight_dispatched"),
                metrics.get("negative_ratio_dispatched_pct"),
                metrics.get("negative_sum_abs_dispatched"),
                metrics.get("panel_gap_p95"),
            )
            return {
                "city": city,
                "status": "audit_failed",
                "publish_ok": False,
                "audit": audit_dict,
                "error": None,
                "model_data": None,
            }

        # Audit passed — publish candidate is allowed to replace current state.
        model.save_state()  # Write to SQLite (canonical)

        # Build Redis-compatible data dict
        coefs = json.dumps(
            {
                "beta": model.beta,
                "gamma": model.gamma,
                "seasonal_sin": getattr(model, "seasonal_sin", 0.0),
                "seasonal_cos": getattr(model, "seasonal_cos", 0.0),
                "ridge_alpha_global": getattr(model, "ridge_alpha_global", 0.0),
                "ridge_alpha_cv_mse_global": getattr(model, "ridge_alpha_cv_mse_global", None),
                "ridge_alpha_by_lead": {
                    str(k): v for k, v in getattr(model, "ridge_alpha_by_lead", {}).items()
                },
                "ridge_alpha_cv_mse_by_lead": {
                    str(k): v for k, v in getattr(model, "ridge_alpha_cv_mse_by_lead", {}).items()
                },
            }
        )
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

        metrics = audit_dict.get("metrics", {})
        warnings = audit_dict.get("warnings", [])
        if warnings:
            log.warning(
                "Model publish audit WARNING for %s: warnings=%s worst_weight_shadow=%s neg_ratio_shadow=%s neg_abs_shadow=%s",
                city,
                ",".join(warnings),
                metrics.get("worst_weight_shadow"),
                metrics.get("negative_ratio_shadow_pct"),
                metrics.get("negative_sum_abs_shadow"),
            )
        log.info(
            "Fitted %s: N=%d, δ=%.4f%s, audit=PASS (worst_weight_d0d1=%s p95_gap=%s warnings=%d)",
            city,
            model.n_samples,
            model.delta,
            " (per-lead)" if model.use_per_lead else "",
            metrics.get("worst_weight_dispatched"),
            metrics.get("panel_gap_p95"),
            len(warnings),
        )
        return {
            "city": city,
            "status": "published",
            "publish_ok": True,
            "audit": audit_dict,
            "error": None,
            "model_data": data,
        }

    except Exception:
        log.exception("Fit failed for %s", city)
        return {
            "city": city,
            "status": "fit_failed",
            "publish_ok": False,
            "audit": None,
            "error": "fit_failed",
            "model_data": None,
        }


def _audit_redis_payload(city: str, fit_result: dict) -> dict[str, str]:
    """Build machine-readable audit payload for Redis."""
    audit = fit_result.get("audit") or {}
    return {
        "city": city,
        "status": fit_result.get("status", "unknown"),
        "publish_ok": str(int(bool(fit_result.get("publish_ok")))),
        "error": fit_result.get("error") or "",
        "audit_json": json.dumps(audit, sort_keys=True),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


async def train_city(redis, bus, city: str) -> bool:
    """Fit one city in a thread, publish to Redis + event bus."""
    # Run sync fit() in thread pool
    fit_result = await asyncio.to_thread(_fit_city, city)
    if fit_result is None:
        return False

    # Always persist machine-readable audit state for this publish attempt.
    audit_key = v2cfg.KEY_MODEL_AUDIT.format(city=city)
    audit_payload = _audit_redis_payload(city, fit_result)
    try:
        await redis.hset(audit_key, mapping=audit_payload)
    except Exception:
        log.exception("Model audit persistence failed for %s — blocking publish", city)
        return False

    if not fit_result.get("publish_ok"):
        return False

    data = fit_result.get("model_data") or {}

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


def _fit_xgb() -> bool:
    """Retrain regional XGBoost models (US + INTL) and global fallback."""
    us_cities = [c for c in config.CITIES if config.CITIES[c].get("temperature_unit") != "celsius"]
    intl_cities = [
        c for c in config.CITIES if config.CITIES[c].get("temperature_unit") == "celsius"
    ]

    ok = True
    for region, cities in [("us", us_cities), ("intl", intl_cities)]:
        try:
            model = XGBoostTempModel(
                use_wu=config.WU_TRAIN_ENABLED,
                train_cities=cities,
                region=region,
            )
            model.fit()
            model.save_state()
            log.info(
                "XGB-%s retrained: N=%d, residual_std=%.2f, MAE=%.2f (%d cities)",
                region.upper(),
                model.n_samples,
                model.residual_std,
                model.train_metrics.get("mae", 0),
                len(cities),
            )
        except Exception:
            log.exception("XGB-%s retrain failed", region.upper())
            ok = False

    return ok


def _has_new_wu_data() -> bool:
    """Check if WU daily data arrived for yesterday.

    wu_daily lives in weather.db (written by WU collector via get_conn("weather")).
    """
    from zoneinfo import ZoneInfo

    from db_router import get_conn

    conn = None
    try:
        conn = get_conn("weather")  # wu_daily is in weather tier
        yesterday = (
            datetime.now(ZoneInfo("America/New_York")).date() - timedelta(days=1)
        ).isoformat()
        row = conn.execute("SELECT COUNT(*) FROM wu_daily WHERE date = ?", [yesterday]).fetchone()
        count = row[0] if row else 0
        if count == 0:
            log.debug("No WU data for %s — skipping daily XGB retrain", yesterday)
        return count > 0
    except Exception:
        log.exception("Failed to check WU data availability")
        return False
    finally:
        if conn:
            conn.close()


def _compute_xgb_mae(metrics: dict) -> float:
    """Extract overall MAE from XGBoostTempModel.train_metrics (nested dict).

    train_metrics structure: {city: {lead: {"mae": float, "n": int}}}
    Returns weighted average MAE across all cities and leads.
    """
    total_mae = 0.0
    total_n = 0
    for city_metrics in metrics.values():
        if not isinstance(city_metrics, dict):
            continue
        for lead_metrics in city_metrics.values():
            if isinstance(lead_metrics, dict) and "mae" in lead_metrics and "n" in lead_metrics:
                total_mae += lead_metrics["mae"] * lead_metrics["n"]
                total_n += lead_metrics["n"]
    return total_mae / total_n if total_n > 0 else 0.0


def _fit_xgb_daily() -> bool:
    """Daily XGB retrain with reduced rounds (Mon-Sat).

    Full retrain on latest data with n_estimators=50 (vs 500 on Sunday).
    Faster than full retrain (~10s vs ~60s) while incorporating new WU data.
    Sanity check: if MAE worsens >20% vs previous model, keep old model.
    """
    import time

    t0 = time.monotonic()
    us_cities = [c for c in config.CITIES if config.CITIES[c].get("temperature_unit") != "celsius"]
    intl_cities = [
        c for c in config.CITIES if config.CITIES[c].get("temperature_unit") == "celsius"
    ]

    ok = True
    for region, cities in [("us", us_cities), ("intl", intl_cities)]:
        try:
            # Load existing model for MAE comparison
            existing = XGBoostTempModel(
                use_wu=config.WU_TRAIN_ENABLED,
                train_cities=cities,
                region=region,
            )
            if not existing.load_state():
                log.warning("XGB-%s daily: no existing model, skipping", region.upper())
                continue

            old_mae = _compute_xgb_mae(existing.train_metrics)
            old_n = existing.n_samples

            # Retrain with reduced rounds on latest data
            new_model = XGBoostTempModel(
                use_wu=config.WU_TRAIN_ENABLED,
                train_cities=cities,
                region=region,
            )
            new_model.fit(params={"n_estimators": _XGB_WARM_START_ROUNDS})

            new_mae = _compute_xgb_mae(new_model.train_metrics)

            # Sanity check: MAE should not worsen by more than 20%
            if old_mae > 0 and new_mae > old_mae * 1.2:
                log.warning(
                    "XGB-%s daily: %d-round retrain MAE %.3f → %.3f (+%.0f%%). Trying full 500-round fallback.",
                    region.upper(),
                    _XGB_WARM_START_ROUNDS,
                    old_mae,
                    new_mae,
                    (new_mae / old_mae - 1) * 100,
                )
                # Fallback: full retrain with 500 rounds (same as Sunday)
                fallback = XGBoostTempModel(
                    use_wu=config.WU_TRAIN_ENABLED,
                    train_cities=cities,
                    region=region,
                )
                fallback.fit(params={"n_estimators": 500})
                fb_mae = _compute_xgb_mae(fallback.train_metrics)
                if old_mae > 0 and fb_mae > old_mae * 1.2:
                    log.warning(
                        "XGB-%s daily: 500-round fallback also failed (MAE %.3f → %.3f). Keeping old model.",
                        region.upper(),
                        old_mae,
                        fb_mae,
                    )
                    continue
                new_model = fallback
                new_mae = fb_mae
                log.info(
                    "XGB-%s daily: 500-round fallback succeeded (MAE %.3f → %.3f)",
                    region.upper(),
                    old_mae,
                    fb_mae,
                )

            new_model.save_state()
            duration = time.monotonic() - t0
            log.info(
                "XGB-%s daily retrain: N=%d→%d, MAE=%.3f→%.3f, %d rounds, %.1fs",
                region.upper(),
                old_n,
                new_model.n_samples,
                old_mae,
                new_mae,
                _XGB_WARM_START_ROUNDS,
                duration,
            )

        except Exception:
            log.exception("XGB-%s daily retrain failed — existing model unchanged", region.upper())
            ok = False

    return ok


def _calibrate_conformal_ols(city: str) -> ConformalOLSWrapper | None:
    """Calibrate conformal wrapper for OLS model using rolling 14-day residuals."""
    from db_router import get_conn

    try:
        conn = get_conn("trading")
        signal_rows = conn.execute(
            """
            SELECT s.market_date, s.lead_hours, s.posterior_mean
            FROM v2_signals s
            WHERE s.city = ? AND s.market_date >= date('now', '-14 days')
              AND s.market_date >= '2026-03-19'
              AND (s.variant IS NULL OR s.variant = 'ols_base')
              AND s.signal_source = 'ols'
              AND s.posterior_mean IS NOT NULL
            GROUP BY s.market_date, s.lead_hours
            ORDER BY s.market_date DESC
            """,
            (city,),
        ).fetchall()
        conn.close()

        actuals = load_wu_city_actuals(((city, row[0]) for row in signal_rows))
        rows = [
            (row[1], actuals[(city, row[0])]["temp"] - row[2])
            for row in signal_rows
            if (city, row[0]) in actuals
        ]

        if len(rows) < 5:
            log.debug("Conformal OLS %s: only %d residuals (need 5+), skipping", city, len(rows))
            return None

        leads = np.array([r[0] for r in rows], dtype=int)
        residuals = np.array([r[1] for r in rows], dtype=float)

        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(residuals, leads)

        if wrapper.is_calibrated:
            log.info("Conformal OLS calibrated for %s: %d residuals", city, len(rows))
        return wrapper

    except Exception:
        log.exception("Conformal OLS calibration failed for %s", city)
        return None


def _calibrate_conformal_xgb(region: str, cities: list[str]) -> ConformalXGBWrapper | None:
    """Calibrate CQR wrapper for XGB using MAPIE ConformalizedQuantileRegressor.

    Tries MAPIE-based calibration first (requires fitted XGB models + raw features).
    Falls back to hand-rolled CQR from pre-computed q10/q90 in v2_signals.
    """
    from db_router import get_conn
    from models.xgboost_temp import XGBoostTempModel

    wrapper = ConformalXGBWrapper(alpha=0.10)

    # --- Try MAPIE path: load fitted XGB models + build calibration features ---
    try:
        xgb_model = XGBoostTempModel(region=region)
        if xgb_model.load_state() and xgb_model.model_q10 and xgb_model.model_q90:
            # Build calibration features from recent data (last 30 days)
            X_cal, y_cal, leads_cal = xgb_model.build_calibration_set(cities=cities, days=30)
            if X_cal is not None and len(y_cal) >= 10:
                xgb_models = (xgb_model.model_q10, xgb_model.model_q50, xgb_model.model_q90)
                wrapper.calibrate_mapie(xgb_models, X_cal, y_cal, leads_cal)
                if wrapper.is_calibrated:
                    log.info(
                        "CQR XGB-%s calibrated via MAPIE: %d points", region.upper(), len(y_cal)
                    )
                    return wrapper
    except Exception:
        log.warning("MAPIE CQR calibration failed for %s — trying hand-rolled fallback", region)

    # --- Fallback: hand-rolled CQR from v2_signals q10/q90 ---
    try:
        conn = get_conn("trading")

        # XGB q10/q90 and wu_daily.max_temp are both in native units.
        # Exclude pre-Mar-19 data where INTL predictions were in °F (pre-migration).
        # Mar 18 was migration day: lead=24 signals were still in °F for INTL cities.
        placeholders = ",".join("?" for _ in cities)
        signal_rows = conn.execute(
            f"""
            SELECT s.market_date, s.city, s.lead_hours, s.xgb_q10, s.xgb_q90
            FROM v2_signals s
            WHERE s.city IN ({placeholders})
              AND s.variant = 'xgb_base'
              AND s.xgb_q10 IS NOT NULL AND s.xgb_q90 IS NOT NULL
              AND s.market_date >= '2026-03-19'
            GROUP BY s.market_date, s.lead_hours, s.city
            ORDER BY s.market_date DESC
            """,
            cities,
        ).fetchall()
        conn.close()

        actuals = load_wu_city_actuals(((row[1], row[0]) for row in signal_rows))
        rows = [
            (row[2], row[3], row[4], actuals[(row[1], row[0])]["temp"])
            for row in signal_rows
            if (row[1], row[0]) in actuals
        ]

        if len(rows) < 10:
            log.debug("CQR XGB %s: only %d points (need 10+), skipping", region, len(rows))
            return None

        leads = np.array([r[0] for r in rows], dtype=int)
        q10 = np.array([r[1] for r in rows], dtype=float)
        q90 = np.array([r[2] for r in rows], dtype=float)
        actuals = np.array([r[3] for r in rows], dtype=float)

        wrapper.calibrate(q10, q90, actuals, leads)

        if wrapper.is_calibrated:
            log.info(
                "CQR XGB-%s calibrated (hand-rolled fallback): %d points", region.upper(), len(rows)
            )
        return wrapper

    except Exception:
        log.exception("CQR XGB calibration failed for %s", region)
        return None


async def calibrate_conformal(model_server):
    """Post-fit conformal calibration for all models. Runs after OLS/XGB refit."""
    if model_server is None:
        return

    # OLS conformal: per-city, rolling 30-day window
    for city_name in config.CITIES:
        wrapper = await asyncio.to_thread(_calibrate_conformal_ols, city_name)
        if wrapper:
            model_server.set_conformal_ols(city_name, wrapper)

    # XGB CQR: per-region
    us_cities = [c for c in config.CITIES if config.CITIES[c].get("temperature_unit") != "celsius"]
    intl_cities = [
        c for c in config.CITIES if config.CITIES[c].get("temperature_unit") == "celsius"
    ]

    for region, cities in [("us", us_cities), ("intl", intl_cities)]:
        wrapper = await asyncio.to_thread(_calibrate_conformal_xgb, region, cities)
        if wrapper:
            model_server.set_conformal_xgb(region, wrapper)

    log.info(
        "Conformal calibration complete: %d OLS wrappers, XGB-US=%s, XGB-INTL=%s",
        len(model_server._conformal_ols),
        model_server._conformal_xgb_us is not None,
        model_server._conformal_xgb_intl is not None,
    )


async def retrain_xgb(model_server):
    """Retrain XGB in thread pool, then hot-reload into ModelServer."""
    ok = await asyncio.to_thread(_fit_xgb)
    if ok and model_server is not None:
        model_server.load_xgb()
        log.info("XGB hot-reloaded into ModelServer")
    return ok


async def trainer_loop(redis, bus, model_server=None):
    """Background loop: fit OLS every 6h, XGB weekly on Sunday."""
    last_xgb_retrain = None

    while True:
        # ── OLS: every cycle (6h) ──
        log.info("Starting OLS training cycle for %d cities", len(config.CITIES))
        fitted = 0
        failed = []
        for city_name in config.CITIES:
            if await train_city(redis, bus, city_name):
                fitted += 1
            else:
                failed.append(city_name)
            await asyncio.sleep(1)

        if failed:
            log.warning(
                "Training cycle: %d/%d fitted, failed: %s",
                fitted,
                len(config.CITIES),
                ", ".join(failed),
            )
        else:
            log.info("Training cycle complete: %d/%d cities fitted", fitted, len(config.CITIES))

        # ── XGB: weekly on Sunday + daily warm-start ──
        from v2 import config as v2cfg

        now = datetime.now(timezone.utc)
        is_post_wu = now.hour >= 8  # WU collector runs at 08:00 UTC

        is_retrain_day = now.weekday() == _XGB_RETRAIN_DAY

        if not v2cfg.XGB_TRAINING_ENABLED:
            log.debug("XGB training disabled (V2_XGB_TRAINING=false)")
        else:
            already_retrained_today = (
                last_xgb_retrain is not None and last_xgb_retrain.date() == now.date()
            )

            if is_retrain_day and not already_retrained_today:
                log.info("Sunday XGB full retrain triggered")
                if await retrain_xgb(model_server):
                    last_xgb_retrain = now

            # ── XGB: daily warm-start (Mon-Sat, after WU ~08:00 UTC) ──
            is_warmstart_day = not is_retrain_day  # Mon-Sat only
            already_warmstarted_today = (
                last_xgb_retrain is not None and last_xgb_retrain.date() == now.date()
            )

            if is_warmstart_day and is_post_wu and not already_warmstarted_today:
                if _has_new_wu_data():
                    log.info("Daily XGB warm-start triggered (Mon-Sat, post-WU)")
                    ok = await asyncio.to_thread(_fit_xgb_daily)
                    if ok and model_server is not None:
                        model_server.load_xgb()
                        log.info("XGB warm-start hot-reloaded into ModelServer")
                        last_xgb_retrain = now
            else:
                log.debug("Daily XGB warm-start skipped — no new WU data")

        # ── Per-bucket isotonic calibration: after every OLS/XGB refit ──
        # ── Layer 1: Brier-optimal sigma calibration ──
        # Finds per-(city, lead) multiplier on posterior_std that minimizes Brier.
        # Must run BEFORE isotonic (Layer 2), since isotonic trains on sigma-adjusted probs.
        if model_server is not None:
            for src, sc_attr in [("ols", "_sigma_calibrator"), ("xgb", "_xgb_sigma_calibrator")]:
                try:
                    sc = getattr(model_server, sc_attr)
                    sigma_summary = await asyncio.to_thread(sc.calibrate_from_db, src)
                    if sigma_summary:
                        saved = await asyncio.to_thread(sc.save_to_db, src)
                        log.info(
                            "%s sigma calibration: %d cities, %d saved to DB",
                            src.upper(),
                            len(sigma_summary),
                            saved,
                        )
                except Exception:
                    log.exception("%s sigma calibration failed (non-fatal)", src.upper())

        # ── Layer 2: Per-bucket isotonic calibration ──
        # Isotonic regression maps raw bucket_probs → calibrated probs per (city, lead).
        # OLS and XGB are calibrated SEPARATELY (different probability distributions).
        # Per-side calibrations (NO, YES) trained alongside pooled for fallback.
        if model_server is not None:
            for src, cal_attr in [("ols", "_bucket_calibrator"), ("xgb", "_xgb_bucket_calibrator")]:
                cal = getattr(model_server, cal_attr)
                # Pooled calibration (backward-compat, used as fallback)
                try:
                    summary = await asyncio.to_thread(cal.calibrate_from_db, None, src, None)
                    if summary:
                        saved = await asyncio.to_thread(cal.save_to_db, src, None)
                        log.info(
                            "%s bucket calibration (pooled): %d cities, %d saved",
                            src.upper(),
                            len(summary),
                            saved,
                        )
                except Exception:
                    log.exception("%s bucket calibration (pooled) failed (non-fatal)", src.upper())
                # Per-side NO calibration (monotone — isotonic fits well)
                try:
                    no_cal = BucketCalibrator()
                    no_summary = await asyncio.to_thread(no_cal.calibrate_from_db, None, src, "NO")
                    if no_summary:
                        no_saved = await asyncio.to_thread(no_cal.save_to_db, src, "NO")
                        log.info(
                            "%s bucket calibration (NO-side): %d cities, %d saved",
                            src.upper(),
                            len(no_summary),
                            no_saved,
                        )
                except Exception:
                    log.exception("%s bucket calibration (NO-side) failed (non-fatal)", src.upper())
                # Per-side YES calibration (non-monotone below 10% — may underperform pooled)
                try:
                    yes_cal = BucketCalibrator()
                    yes_summary = await asyncio.to_thread(
                        yes_cal.calibrate_from_db, None, src, "YES"
                    )
                    if yes_summary:
                        yes_saved = await asyncio.to_thread(yes_cal.save_to_db, src, "YES")
                        log.info(
                            "%s bucket calibration (YES-side): %d cities, %d saved",
                            src.upper(),
                            len(yes_summary),
                            yes_saved,
                        )
                except Exception:
                    log.exception(
                        "%s bucket calibration (YES-side) failed (non-fatal)", src.upper()
                    )

        # ── Legacy conformal (CQR XGB only — OLS conformal removed) ──
        try:
            await calibrate_conformal(model_server)
        except Exception:
            log.exception("CQR conformal calibration failed (non-fatal)")

        # ── Auto-tier: weekly on Sunday (after XGB full retrain + conformal) ──
        if is_retrain_day:
            try:
                from scripts.auto_tier import evaluate

                changes = await asyncio.to_thread(evaluate, False)
                actions = [c for c in changes if c["action"] != "held"]
                n_demoted = sum(1 for c in actions if "demot" in c["action"])
                n_promoted = sum(1 for c in actions if c["action"] == "promoted")
                n_suggested = sum(1 for c in actions if c["action"] == "suggested")
                n_killed = sum(1 for c in actions if c["action"] == "killed")
                log.info(
                    "Auto-tier: %d demotions, %d promotions, %d suggested, %d kills",
                    n_demoted,
                    n_promoted,
                    n_suggested,
                    n_killed,
                )
            except Exception:
                log.exception("Auto-tier evaluation failed (non-fatal)")

        # ── NWS CLI: Kalshi resolution data (every 6h) ──
        # Fetches official daily max/min from NWS Climatological Reports.
        # Published ~4-5 PM local per office. 4x/day covers all timezones.
        try:
            if (
                not hasattr(trainer_loop, "_last_nws_cli")
                or (now - trainer_loop._last_nws_cli).total_seconds() > 21600
            ):
                n_cli = await asyncio.to_thread(
                    lambda: __import__(
                        "collectors.nws_cli_collector", fromlist=["collect_nws_cli"]
                    ).collect_nws_cli()
                )
                trainer_loop._last_nws_cli = now
                if n_cli:
                    log.info("NWS CLI: %d rows collected (Kalshi resolution)", n_cli)
        except Exception:
            log.warning("NWS CLI collection failed (non-fatal)", exc_info=True)

        # ── Daily P&L snapshot (once per day, after WU data) ──
        if is_post_wu:
            try:
                if (
                    not hasattr(trainer_loop, "_last_pnl_snapshot")
                    or trainer_loop._last_pnl_snapshot.date() != now.date()
                ):
                    from v2.ops_monitor import daily_pnl_snapshot

                    await asyncio.to_thread(daily_pnl_snapshot)
                    trainer_loop._last_pnl_snapshot = now
            except Exception:
                log.warning("Daily P&L snapshot failed (non-fatal)", exc_info=True)

        # ── WAL checkpoint: prevent WAL bloat (was 104GB from duplicate processes) ──
        try:
            from db_router import get_conn as _get_conn

            _wal_conn = _get_conn("trading")
            _wal_conn.execute("PRAGMA journal_size_limit=1073741824")  # 1GB max WAL
            result = _wal_conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            _wal_conn.close()
            if result:
                log.info("WAL checkpoint: busy=%d, pages=%d, moved=%d", *result)
        except Exception:
            log.warning("WAL checkpoint failed (non-fatal)", exc_info=True)

        await asyncio.sleep(v2cfg.TRAINER_INTERVAL)
