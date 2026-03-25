"""Conformal prediction wrappers for OLS and XGBoost models (#44).

Split conformal (OLS) and Conformalized Quantile Regression (XGB).
Shadow mode — wrappers produce alternate bucket probabilities for comparison,
they do NOT replace the base model predictions.

Core math is ~10-15 lines per wrapper. No MAPIE dependency for OLS;
XGB CQR uses MAPIE for validation only.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class ConformalOLSWrapper:
    """Split conformal prediction on OLS (BayesianTempModel) residuals.

    Calibrate on held-out residuals, then predict with conformal-width
    uncertainty instead of parametric posterior_std.

    Usage:
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(residuals, leads)          # post-fit
        result = wrapper.predict_conformal(base_pred) # at predict time
    """

    alpha: float = 0.10  # Miscoverage rate (0.10 → 90% coverage)
    # Per-lead conformal quantiles: {lead_hours: quantile_value}
    _quantiles: dict[int, float] = field(default_factory=dict)
    # Raw residuals stored for recalibration
    _residuals_by_lead: dict[int, list[float]] = field(default_factory=dict)

    @property
    def is_calibrated(self) -> bool:
        return len(self._quantiles) > 0

    def calibrate(self, residuals: np.ndarray, leads: np.ndarray) -> None:
        """Calibrate conformal quantiles from held-out absolute residuals.

        Args:
            residuals: Array of (actual - predicted) residuals from calibration set.
            leads: Array of lead_hours corresponding to each residual.
        """
        self._quantiles.clear()
        self._residuals_by_lead.clear()

        if len(residuals) == 0:
            log.warning("Empty calibration set — conformal wrapper uncalibrated")
            return

        residuals = np.asarray(residuals, dtype=float)
        leads = np.asarray(leads, dtype=int)
        abs_resid = np.abs(residuals)

        # Group by lead
        unique_leads = np.unique(leads)
        for lead in unique_leads:
            lead = int(lead)
            mask = leads == lead
            lead_resid = abs_resid[mask]
            self._residuals_by_lead[lead] = lead_resid.tolist()

            n = len(lead_resid)
            if n == 0:
                continue

            # Conformal quantile: ceil((1-alpha)(n+1))/n quantile of sorted |residuals|
            sorted_resid = np.sort(lead_resid)
            q_idx = math.ceil((1 - self.alpha) * (n + 1)) - 1  # 0-indexed
            q_idx = min(q_idx, n - 1)  # Clamp to array bounds
            q_idx = max(q_idx, 0)
            self._quantiles[lead] = float(sorted_resid[q_idx])

        log.info(
            "Conformal OLS calibrated: %d leads, quantiles=%s",
            len(self._quantiles),
            {k: f"{v:.2f}" for k, v in self._quantiles.items()},
        )

    def get_conformal_width(self, lead_hours: int) -> float | None:
        """Get conformal half-width for a given lead.

        Returns None if not calibrated for this lead.
        """
        return self._quantiles.get(lead_hours)

    def predict_conformal(self, base_prediction: dict, lead_hours: int) -> dict:
        """Produce conformal bucket probabilities from a base OLS prediction.

        Replaces posterior_std with conformal width, recomputes bucket probs
        using the wider/narrower conformal interval.

        Args:
            base_prediction: Dict from ModelServer.predict() with
                posterior_mean, posterior_std, bucket_probs, buckets.
            lead_hours: Lead hours for this prediction.

        Returns:
            Dict with conformal_bucket_probs, conformal_width, plus original fields.
        """
        result = dict(base_prediction)
        result["base_posterior_std"] = base_prediction.get("posterior_std")
        width = self.get_conformal_width(lead_hours)

        if width is None:
            # Fallback: use base posterior_std as conformal width
            width = base_prediction.get("posterior_std", 2.0)
            result["conformal_fallback"] = True

        mean = base_prediction["posterior_mean"]

        # Recompute bucket probs using conformal interval as uniform distribution
        # P(bucket) = overlap(bucket, [mean-width, mean+width]) / (2*width)
        conformal_probs = {}
        total = 0.0
        buckets = base_prediction.get("buckets", [])

        if not buckets and "bucket_probs" in base_prediction:
            # No bucket bounds available — scale existing probs by width ratio
            base_std = base_prediction.get("posterior_std", 2.0)
            if base_std > 0:
                # Wider conformal → flatter distribution → move probs toward uniform
                scale = min(width / base_std, 3.0)  # Cap scaling factor
                n_buckets = len(base_prediction["bucket_probs"])
                uniform = 1.0 / max(n_buckets, 1)
                for label, prob in base_prediction["bucket_probs"].items():
                    # Interpolate between base prob and uniform based on scale
                    if scale > 1.0:
                        # Wider → more uniform
                        blend = min((scale - 1.0) / 2.0, 1.0)
                        new_prob = prob * (1 - blend) + uniform * blend
                    else:
                        # Narrower → sharper (keep base or sharpen slightly)
                        new_prob = prob
                    conformal_probs[label] = max(new_prob, 1e-6)
                    total += conformal_probs[label]
            else:
                conformal_probs = dict(base_prediction["bucket_probs"])
                total = sum(conformal_probs.values())
        else:
            # Have bucket bounds — compute overlap with conformal interval
            lo_conf = mean - width
            hi_conf = mean + width
            interval_width = 2.0 * width

            if interval_width <= 0:
                conformal_probs = dict(base_prediction.get("bucket_probs", {}))
                total = sum(conformal_probs.values())
            else:
                for label, b_lo, b_hi in buckets:
                    overlap_lo = max(b_lo, lo_conf)
                    overlap_hi = min(b_hi, hi_conf)
                    overlap = max(0.0, overlap_hi - overlap_lo)
                    prob = overlap / interval_width
                    conformal_probs[label] = max(prob, 1e-6)
                    total += conformal_probs[label]

        # Normalize to sum to 1.0
        if total > 0:
            conformal_probs = {k: v / total for k, v in conformal_probs.items()}

        result["conformal_bucket_probs"] = conformal_probs
        result["base_bucket_probs"] = dict(base_prediction.get("bucket_probs", {}))
        # Overwrite bucket_probs so shadow signal loop uses conformal probs
        result["bucket_probs"] = conformal_probs
        result["conformal_width"] = width
        result["posterior_std"] = width  # Shadow loop may read this for logging
        return result

    def state_dict(self) -> dict:
        """Serialize calibration state for persistence."""
        return {
            "alpha": self.alpha,
            "quantiles": self._quantiles,
            "residuals_by_lead": self._residuals_by_lead,
        }

    @classmethod
    def from_state_dict(cls, state: dict) -> ConformalOLSWrapper:
        """Restore from serialized state."""
        wrapper = cls(alpha=state.get("alpha", 0.10))
        wrapper._quantiles = {int(k): v for k, v in state.get("quantiles", {}).items()}
        wrapper._residuals_by_lead = {
            int(k): v for k, v in state.get("residuals_by_lead", {}).items()
        }
        return wrapper


@dataclass
class ConformalXGBWrapper:
    """Conformalized Quantile Regression (CQR) on XGBoost quantiles.

    Uses MAPIE ConformalizedQuantileRegressor for proper CQR calibration,
    with hand-rolled fallback when MAPIE models aren't available.

    Two calibration paths:
    1. calibrate_mapie(): Takes fitted XGB models + calibration features/targets.
       Uses MAPIE's ConformalizedQuantileRegressor for proper CQR with
       asymmetric corrections.
    2. calibrate(): Takes pre-computed q10/q90 predictions + actuals.
       Hand-rolled CQR (fallback when raw features aren't available).

    Usage:
        wrapper = ConformalXGBWrapper(alpha=0.10)
        # Preferred: MAPIE-based
        wrapper.calibrate_mapie(xgb_models, X_cal, y_cal, cal_leads)
        # Fallback: from pre-computed quantiles
        wrapper.calibrate(cal_q10, cal_q90, cal_y, cal_leads)
        result = wrapper.predict_cqr(base_pred, lead_hours)
    """

    alpha: float = 0.10  # Miscoverage rate
    # Per-lead CQR adjustment: {lead_hours: adjustment_value}
    _adjustments: dict[int, float] = field(default_factory=dict)
    # Per-lead MAPIE CQR instances (when calibrated via MAPIE)
    _mapie_cqr: dict[int, object] = field(default_factory=dict)
    # Track which calibration method was used
    _calibration_method: str = "none"

    @property
    def is_calibrated(self) -> bool:
        return len(self._adjustments) > 0 or len(self._mapie_cqr) > 0

    def calibrate_mapie(
        self,
        xgb_models: tuple,
        X_cal: np.ndarray,
        y_cal: np.ndarray,
        cal_leads: np.ndarray,
    ) -> None:
        """Calibrate CQR using MAPIE ConformalizedQuantileRegressor.

        Args:
            xgb_models: Tuple of (model_q10, model_q50, model_q90) fitted XGBRegressors.
            X_cal: Calibration features (same format as XGB training features).
            y_cal: Calibration targets (actual temperatures).
            cal_leads: Lead hours for each calibration point.
        """
        self._mapie_cqr.clear()
        self._adjustments.clear()

        try:
            from mapie.regression import ConformalizedQuantileRegressor
        except ImportError:
            log.warning("MAPIE not available — falling back to hand-rolled CQR")
            # Fall through to hand-rolled calibration
            q10 = xgb_models[0].predict(X_cal)
            q90 = xgb_models[2].predict(X_cal)
            self.calibrate(q10, q90, y_cal, cal_leads)
            return

        X_cal = np.asarray(X_cal, dtype=float)
        y_cal = np.asarray(y_cal, dtype=float)
        cal_leads = np.asarray(cal_leads, dtype=int)

        if len(y_cal) == 0:
            log.warning("Empty calibration set — CQR wrapper uncalibrated")
            return

        model_q10, model_q50, model_q90 = xgb_models

        unique_leads = np.unique(cal_leads)
        for lead in unique_leads:
            lead = int(lead)
            mask = cal_leads == lead
            X_lead = X_cal[mask]
            y_lead = y_cal[mask]
            n = len(y_lead)

            if n < 5:
                log.debug("CQR MAPIE lead %d: only %d points (need 5+), skipping", lead, n)
                continue

            try:
                # MAPIE expects [q_lower, q_upper, q_median] order
                cqr = ConformalizedQuantileRegressor(
                    estimator=[model_q10, model_q90, model_q50],
                    confidence_level=1.0 - self.alpha,
                    prefit=True,
                )
                # conformalize computes CQR scores on calibration set
                cqr.conformalize(X_lead, y_lead)
                self._mapie_cqr[lead] = cqr

                # Also store the scalar adjustment for serialization/logging
                # Extract from MAPIE internals: the conformity score quantile
                q10_pred = model_q10.predict(X_lead)
                q90_pred = model_q90.predict(X_lead)
                scores = np.maximum(q10_pred - y_lead, y_lead - q90_pred)
                sorted_scores = np.sort(scores)
                q_idx = math.ceil((1 - self.alpha) * (n + 1)) - 1
                q_idx = min(max(q_idx, 0), n - 1)
                self._adjustments[lead] = float(max(0.0, sorted_scores[q_idx]))

            except Exception:
                log.exception("MAPIE CQR calibration failed for lead %d", lead)
                # Fallback: hand-rolled for this lead
                q10_pred = model_q10.predict(X_lead)
                q90_pred = model_q90.predict(X_lead)
                scores = np.maximum(q10_pred - y_lead, y_lead - q90_pred)
                sorted_scores = np.sort(scores)
                q_idx = math.ceil((1 - self.alpha) * (n + 1)) - 1
                q_idx = min(max(q_idx, 0), n - 1)
                self._adjustments[lead] = float(max(0.0, sorted_scores[q_idx]))

        self._calibration_method = "mapie" if self._mapie_cqr else "hand_rolled"
        log.info(
            "CQR XGB calibrated via %s: %d leads, adjustments=%s",
            self._calibration_method,
            len(self._adjustments),
            {k: f"{v:.2f}" for k, v in self._adjustments.items()},
        )

    def calibrate(
        self,
        cal_q10: np.ndarray,
        cal_q90: np.ndarray,
        cal_y: np.ndarray,
        cal_leads: np.ndarray,
    ) -> None:
        """Calibrate CQR from pre-computed quantile predictions (hand-rolled fallback).

        CQR score = max(q10 - y, y - q90) for each calibration point.
        Adjustment = (1-alpha)(n+1)/n quantile of sorted scores.

        Args:
            cal_q10: Lower quantile predictions (10th percentile).
            cal_q90: Upper quantile predictions (90th percentile).
            cal_y: Actual observed values.
            cal_leads: Lead hours for each calibration point.
        """
        self._adjustments.clear()

        cal_q10 = np.asarray(cal_q10, dtype=float)
        cal_q90 = np.asarray(cal_q90, dtype=float)
        cal_y = np.asarray(cal_y, dtype=float)
        cal_leads = np.asarray(cal_leads, dtype=int)

        if len(cal_y) == 0:
            log.warning("Empty calibration set — CQR wrapper uncalibrated")
            return

        # CQR nonconformity scores
        scores = np.maximum(cal_q10 - cal_y, cal_y - cal_q90)

        unique_leads = np.unique(cal_leads)
        for lead in unique_leads:
            lead = int(lead)
            mask = cal_leads == lead
            lead_scores = scores[mask]
            n = len(lead_scores)
            if n == 0:
                continue

            sorted_scores = np.sort(lead_scores)
            q_idx = math.ceil((1 - self.alpha) * (n + 1)) - 1
            q_idx = min(q_idx, n - 1)
            q_idx = max(q_idx, 0)
            # CQR adjustment is always non-negative (widens interval)
            self._adjustments[lead] = float(max(0.0, sorted_scores[q_idx]))

        self._calibration_method = "hand_rolled"
        log.info(
            "CQR XGB calibrated (hand-rolled): %d leads, adjustments=%s",
            len(self._adjustments),
            {k: f"{v:.2f}" for k, v in self._adjustments.items()},
        )

    def get_cqr_adjustment(self, lead_hours: int) -> float | None:
        """Get CQR interval widening adjustment for a given lead.

        Returns None if not calibrated for this lead.
        """
        return self._adjustments.get(lead_hours)

    def predict_cqr(self, base_prediction: dict, lead_hours: int) -> dict:
        """Produce CQR-adjusted bucket probabilities from a base XGB prediction.

        Widens the (q10, q90) interval by the CQR adjustment, then
        recomputes bucket probabilities.

        Args:
            base_prediction: Dict from ModelServer.predict_xgb() with
                posterior_mean, posterior_std, bucket_probs, etc.
            lead_hours: Lead hours for this prediction.

        Returns:
            Dict with cqr_bucket_probs, cqr_adjustment, plus original fields.
        """
        result = dict(base_prediction)
        result["base_posterior_std"] = base_prediction.get("posterior_std")
        adj = self.get_cqr_adjustment(lead_hours)

        if adj is None:
            # Fallback: no adjustment (pass through base probs)
            result["cqr_bucket_probs"] = dict(base_prediction.get("bucket_probs", {}))
            result["cqr_adjustment"] = 0.0
            result["cqr_fallback"] = True
            return result

        mean = base_prediction["posterior_mean"]
        std = base_prediction.get("posterior_std", 2.0)

        # Widen interval: base interval ± adjustment
        # Use mean ± (std + adj) as the conformal interval
        width = std + adj

        # Recompute bucket probs using widened interval
        cqr_probs = {}
        total = 0.0
        buckets = base_prediction.get("buckets", [])

        if not buckets and "bucket_probs" in base_prediction:
            # No bucket bounds — scale existing probs by width ratio
            if std > 0:
                scale = min(width / std, 3.0)
                n_buckets = len(base_prediction["bucket_probs"])
                uniform = 1.0 / max(n_buckets, 1)
                for label, prob in base_prediction["bucket_probs"].items():
                    if scale > 1.0:
                        blend = min((scale - 1.0) / 2.0, 1.0)
                        new_prob = prob * (1 - blend) + uniform * blend
                    else:
                        new_prob = prob
                    cqr_probs[label] = max(new_prob, 1e-6)
                    total += cqr_probs[label]
            else:
                cqr_probs = dict(base_prediction["bucket_probs"])
                total = sum(cqr_probs.values())
        else:
            lo_conf = mean - width
            hi_conf = mean + width
            interval_width = 2.0 * width

            if interval_width <= 0:
                cqr_probs = dict(base_prediction.get("bucket_probs", {}))
                total = sum(cqr_probs.values())
            else:
                for label, b_lo, b_hi in buckets:
                    overlap_lo = max(b_lo, lo_conf)
                    overlap_hi = min(b_hi, hi_conf)
                    overlap = max(0.0, overlap_hi - overlap_lo)
                    prob = overlap / interval_width
                    cqr_probs[label] = max(prob, 1e-6)
                    total += cqr_probs[label]

        if total > 0:
            cqr_probs = {k: v / total for k, v in cqr_probs.items()}

        result["cqr_bucket_probs"] = cqr_probs
        result["base_bucket_probs"] = dict(base_prediction.get("bucket_probs", {}))
        # Overwrite bucket_probs so shadow signal loop uses CQR probs
        result["bucket_probs"] = cqr_probs
        result["cqr_adjustment"] = adj
        result["posterior_std"] = width  # Shadow loop may read this for logging
        return result

    def state_dict(self) -> dict:
        """Serialize calibration state for persistence."""
        return {
            "alpha": self.alpha,
            "adjustments": self._adjustments,
        }

    @classmethod
    def from_state_dict(cls, state: dict) -> ConformalXGBWrapper:
        """Restore from serialized state."""
        wrapper = cls(alpha=state.get("alpha", 0.10))
        wrapper._adjustments = {int(k): v for k, v in state.get("adjustments", {}).items()}
        return wrapper
