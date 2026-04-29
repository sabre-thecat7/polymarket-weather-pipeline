"""
Bayesian temperature model for Polymarket weather trading.

Stage 1.5: Multi-model regression with lead-time interaction terms.

Model: μ = α + Σ(β_m × f_m + γ_m × f_m × lead_days)

Where lead_days = lead_hours / 24 (0=D-0, 1=D-1, 2=D-2, 3=D-3).
β_m is the base weight for model m at D-0.
γ_m captures how model m's weight changes per day of lead time.
Effective weight at lead L: w_m(L) = β_m + γ_m × L

Combined with ERA5 climatological prior via normal-normal conjugate
Bayesian update to produce calibrated bucket probabilities.
"""

import json
import logging
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional
from zoneinfo import ZoneInfo

import numpy as np
from scipy.stats import norm
from sklearn.linear_model import Ridge

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config
from db_router import get_conn
from v2 import config as v2cfg

log = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")


class RidgeAlphaSelectionUnavailable(RuntimeError):
    """Raised when constrained walk-forward alpha selection cannot safely proceed."""


def _now_et_timestamp() -> str:
    return datetime.now(_ET).strftime("%Y-%m-%dT%H:%M:%S%z")


# Exponential decay half-life for sample weights in training.
# Recent data weighted more — yesterday=1.0, 14 days ago=0.5.
# Widens to 30 after 12-month backfill (Phase 2).
DECAY_HALF_LIFE_DAYS = 14

# Walk-forward alpha candidates for Ridge regularization.
# Dynamic scales around the heuristic alpha are added per fit call.
RIDGE_ALPHA_GRID = [0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0]


def _doy_features(date_str: str) -> tuple[float, float]:
    """Compute sin/cos seasonal features from date string.

    Returns (sin(2π·doy/365), cos(2π·doy/365)).
    """
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    doy = dt.timetuple().tm_yday
    angle = 2 * np.pi * doy / 365.25
    return float(np.sin(angle)), float(np.cos(angle))


# Default Polymarket NYC high-temp buckets (2°F wide).
DEFAULT_BUCKETS = [
    ("<30", -np.inf, 30),
    ("30-31", 30, 32),
    ("32-33", 32, 34),
    ("34-35", 34, 36),
    ("36-37", 36, 38),
    ("38-39", 38, 40),
    ("40-41", 40, 42),
    ("42-43", 42, 44),
    ("44-45", 44, 46),
    ("46-47", 46, 48),
    ("48-49", 48, 50),
    ("50-51", 50, 52),
    ("52-53", 52, 54),
    ("54-55", 54, 56),
    ("56-57", 56, 58),
    ("58-59", 58, 60),
    ("60-61", 60, 62),
    ("62-63", 62, 64),
    ("64-65", 64, 66),
    ("66-67", 66, 68),
    ("68-69", 68, 70),
    ("70-71", 70, 72),
    ("72-73", 72, 74),
    ("74-75", 74, 76),
    ("76-77", 76, 78),
    ("78-79", 78, 80),
    ("80+", 80, np.inf),
]

# Global fallback NWP models — overridden per-city in __init__.
_DEFAULT_CANDIDATE_MODELS = config.NWP_MODELS

# Canonical lead hours we train on.
LEAD_HOURS = [0, 24, 48, 72]

# Models that can be absent without blocking prediction — HRRR often
# unavailable (fetched on separate cycle), GraphCast US D-0 only,
# KMA upstream API has been returning 100% null temps since Apr 8. When
# any of these are missing, _regression_predict skips their contribution
# in the per-lead path rather than falling through to the ill-conditioned
# global interaction model.
_OPTIONAL_MODELS = {"ncep_hrrr_conus", "gfs_graphcast025", "kma_seamless"}

# Per-model coverage threshold overrides for global regression.
# Models not listed here use the default coverage_threshold (0.75).
# HRRR has high quality (MAE 1.4-2.0°F) but only ~65% coverage since
# it's a short-range model (D-0/D-1 only). Lowering its threshold lets
# it enter the global regression where it has data.
MODEL_COVERAGE_OVERRIDES = {
    "ncep_hrrr_conus": 0.50,  # HRRR: high quality but only D-0/D-1
}


class BayesianTempModel:
    """
    Stage 2 Bayesian high-temperature model.

    Stage 1.5: Lead-time interaction regression.
        μ = α + Σ(β_m × f_m + γ_m × f_m × lead_days)

    Stage 2: Heteroscedastic σ driven by ensemble spread.
        σ(lead, spread) = σ_base(lead) × (1 + δ × normalized_spread)

    When ensemble members agree (tight spread), σ shrinks → sharper
    bucket probs → larger Kelly sizes. When they disagree, σ grows →
    flatter probs → smaller bets. This makes sizing weather-aware.

    δ is calibrated from ensemble-spread-vs-error data when enough
    samples exist (≥15), otherwise uses a literature-based prior (0.15).
    """

    # Minimum samples needed to calibrate δ from data.
    # 30 unique (date, lead) pairs ≈ 8 days × 4 leads.
    MIN_ENSEMBLE_CAL_SAMPLES = 30

    # Literature-based prior for δ: ensemble spread explains ~15% of
    # residual variance scaling. Conservative default — will be replaced
    # once enough data accumulates.
    DEFAULT_DELTA = 0.15

    # Cap δ to prevent overfitting from small samples.
    # At max, wide spread (2× mean) doubles σ.
    MAX_DELTA = 0.50

    # Kalshi station mapping: Polymarket city → Kalshi NWS station (ICAO).
    # Only listed where Kalshi station differs from Polymarket. Same-station
    # cities (Miami, Austin, SF, etc.) use primary_station from config.
    # Decoupled: this dict is the ONLY place Kalshi station info lives in models.
    KALSHI_STATION_MAP = {
        "NYC": "KNYC",  # Poly=KLGA, Kalshi=KNYC (Central Park)
        "Chicago": "KMDW",  # Poly=KORD, Kalshi=KMDW (Midway)
        "Dallas": "KDFW",  # Poly=KDAL, Kalshi=KDFW (DFW Airport)
        "Houston": "KHOU",  # Poly=KIAH, Kalshi=KHOU (Hobby)
    }

    def __init__(
        self,
        db_path: Optional[str] = None,
        city: str = "NYC",
        use_wu: bool = False,
        use_nws: bool = False,
    ):
        self.db_path = db_path or config.DB_PATH
        self._explicit_db_path = db_path is not None
        self.city = city
        if use_wu and use_nws:
            raise ValueError("use_wu and use_nws are mutually exclusive")
        self.use_wu = use_wu  # Train against WU API actuals (Polymarket resolution)
        self.use_nws = use_nws  # Train against NWS/NOAA actuals (Kalshi resolution)
        city_cfg = config.CITIES.get(city)
        if not city_cfg:
            raise ValueError(f"Unknown city: {city}")
        self.station = city_cfg["primary_station"]
        # Kalshi station: use divergent mapping if exists, else same as Polymarket
        self.nws_station = self.KALSHI_STATION_MAP.get(city, self.station)
        self.is_celsius = city_cfg.get("temperature_unit") == "celsius"
        # Use per-city model list (includes regional models), deduplicated
        self.candidate_models = list(
            dict.fromkeys(city_cfg.get("nwp_models", _DEFAULT_CANDIDATE_MODELS))
        )
        self.models_used: list[str] = []
        # β_m: base weight per model (at lead=0)
        self.beta: dict[str, float] = {}
        # γ_m: lead-time interaction per model (weight shift per lead_day)
        self.gamma: dict[str, float] = {}
        # Seasonal coefficients: δ·sin(2π·doy/365) + ε·cos(2π·doy/365)
        self.seasonal_sin: float = 0.0
        self.seasonal_cos: float = 0.0
        self.intercept: float = 0.0
        self.residual_std: float = 0.0
        # Per-lead residual std for more accurate uncertainty
        self.residual_std_by_lead: dict[int, float] = {}
        self.biases: dict[str, dict[int, float]] = {}  # {model: {lead: bias}}
        # Pre-regression debiasing: per-model per-lead bias subtracted from
        # forecasts BEFORE OLS fitting. This lets regression focus on noise
        # reduction rather than bias correction. Only populated when ≥10
        # samples exist for that model-lead combination.
        self.model_biases: dict[str, dict[int, float]] = {}  # {model: {lead: bias}}
        self.r_squared: float = 0.0
        self.n_samples: int = 0
        self._training_data: Optional[dict] = None
        self._era5_cache: Optional[list] = None
        # Stage 2: ensemble spread calibration
        self.delta: float = self.DEFAULT_DELTA
        self.delta_calibrated: bool = False
        self.ensemble_cal_samples: int = 0
        self.mean_spread: float = 5.0  # normalizer, updated during fit
        self.is_fitted = False
        # Stage 3: adaptive rolling bias correction
        self.rolling_bias: dict[int, float] = {}  # {lead_hours: bias}
        self.rolling_n: dict[int, int] = {}  # sample count per lead
        self._last_window_days: dict[int, int] = {}  # diagnostic: {lead: window_days}
        # Per-lead model fitting (allows different model sets per lead)
        self.per_lead_models: dict[int, list[str]] = {}
        self.per_lead_intercept: dict[int, float] = {}
        self.per_lead_beta: dict[int, dict[str, float]] = {}
        self.per_lead_n: dict[int, int] = {}
        self.per_lead_r2: dict[int, float] = {}
        self.use_per_lead: bool = False  # set True when per-lead fitting activates
        # Story 15: audit-friendly Ridge alpha selection metadata.
        self.ridge_alpha_mode: str = "walkforward"
        self.ridge_alpha_global: float = 0.0
        self.ridge_alpha_cv_mse_global: float | None = None
        self.ridge_alpha_by_lead: dict[int, float] = {}
        self.ridge_alpha_cv_mse_by_lead: dict[int, float] = {}
        self.ridge_alpha_best_global: float = 0.0
        self.ridge_alpha_best_cv_mse_global: float | None = None
        self.ridge_alpha_fold_count_global: int = 0
        self.ridge_alpha_best_by_lead: dict[int, float] = {}
        self.ridge_alpha_best_cv_mse_by_lead: dict[int, float] = {}
        self.ridge_alpha_fold_count_by_lead: dict[int, int] = {}
        self.ridge_alpha_selection_reason_global: str = ""
        self.ridge_alpha_selection_reason_by_lead: dict[int, str] = {}
        self.ridge_alpha_admissible_mse_global: float | None = None
        self.ridge_alpha_admissible_mse_by_lead: dict[int, float] = {}
        self.ridge_alpha_frontier_global: dict[str, dict[str, float]] = {}
        self.ridge_alpha_frontier_by_lead: dict[int, dict[str, dict[str, float]]] = {}

    def _connect(self, tier: str) -> sqlite3.Connection:
        """Use explicit single-file DB overrides when supplied; otherwise use split DB routing."""
        if self._explicit_db_path:
            return sqlite3.connect(self.db_path)
        return get_conn(tier)

    # ------------------------------------------------------------------
    # Feature detection
    # ------------------------------------------------------------------

    def detect_features(self) -> dict:
        """
        Auto-detect available features for this city from the DB.

        Returns dict with feature availability and computed tier:
            tier 1: NWP forecasts only (regression)
            tier 2: + ensemble spread + bias correction (enough actuals)
            tier 3: + station obs (regime detection, future)
        """
        conn = self._connect("weather")
        try:
            nwp = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT model) FROM nwp_forecasts "
                "WHERE city = ? AND high_f IS NOT NULL",
                [self.city],
            ).fetchone()

            ensemble = conn.execute(
                "SELECT COUNT(*) FROM ensemble_forecasts "
                "WHERE city = ? AND high_spread_f IS NOT NULL",
                [self.city],
            ).fetchone()

            if self.use_nws:
                actuals = conn.execute(
                    "SELECT COUNT(*) FROM nws_daily WHERE icao = ? AND max_temp IS NOT NULL",
                    [self.nws_station],
                ).fetchone()
            elif self.use_wu:
                actuals = conn.execute(
                    "SELECT COUNT(*) FROM wu_daily WHERE station = ? AND max_temp IS NOT NULL",
                    [self.station],
                ).fetchone()
            else:
                actuals = conn.execute(
                    "SELECT COUNT(*) FROM station_daily "
                    "WHERE station = ? AND source IN ('iem', 'obs_rollup', 'open_meteo') "
                    "AND max_temp_f IS NOT NULL",
                    [self.station],
                ).fetchone()

            era5 = conn.execute(
                "SELECT COUNT(*) FROM station_daily WHERE station = ? AND source = 'era5'",
                [f"{self.station}_ERA5"],
            ).fetchone()

            hourly = conn.execute(
                "SELECT COUNT(*) FROM station_obs_hourly WHERE station = ?",
                [self.station],
            ).fetchone()
        finally:
            conn.close()

        has_nwp = nwp[0] > 0
        has_ensemble = ensemble[0] > 0
        has_actuals = actuals[0] >= config.MIN_CALIBRATION_SAMPLES
        has_era5 = era5[0] > 0
        has_hourly = hourly[0] > 0

        # Tier: highest stage the model can run
        tier = 1
        if has_ensemble and has_actuals:
            tier = 2
        if has_hourly:
            tier = 3  # future: regime detection

        features = {
            "nwp": has_nwp,
            "nwp_rows": nwp[0],
            "nwp_models": nwp[1],
            "ensemble_spread": has_ensemble,
            "bias_correction": has_actuals,
            "actuals_count": actuals[0],
            "era5_climatology": has_era5,
            "station_obs": has_hourly,
            "tier": tier,
            "can_fit": has_nwp and has_actuals and has_era5,
        }
        return features

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _load_training_data(self, as_of_date: Optional[str] = None) -> list[dict]:
        """
        Load (valid_date, lead_hours, model→high_f, actual) rows.

        Each row is one observation: a specific date at a specific lead time,
        with forecasts from all available models at that (date, lead).

        If as_of_date is provided, only loads data BEFORE that date (exclusive)
        to support walk-forward validation without data leakage.

        If self.use_wu is True, joins against wu_daily (WU API data, matches
        Polymarket resolution) instead of station_daily. Falls back to
        station_daily for dates not in wu_daily.
        """
        conn = self._connect("weather")
        conn.row_factory = sqlite3.Row
        try:
            date_filter = ""
            params = [self.station, self.city]
            if as_of_date:
                date_filter = "AND n.valid_date < ?"
                params.append(as_of_date)

            # Use native °C columns for international cities if available,
            # falling back to °F columns (for pre-migration data).
            if self.is_celsius:
                fc_col = "COALESCE(n.high_c, ROUND((n.high_f - 32) * 5.0 / 9.0, 2))"
            else:
                fc_col = "n.high_f"

            if self.use_nws:
                # NWS/NOAA actuals — matches Kalshi resolution source.
                # nws_daily.icao is the ICAO code (KNYC, KMDW, etc.).
                # All Kalshi cities are US/°F. nws_daily stores °F.
                nws_params = [self.nws_station, self.city]
                if as_of_date:
                    nws_params.append(as_of_date)

                rows = conn.execute(
                    f"""
                    SELECT n.valid_date, n.lead_hours, n.model,
                           {fc_col} AS forecast,
                           w.max_temp AS actual
                    FROM nwp_forecasts n
                    JOIN nws_daily w
                      ON n.valid_date = w.date
                     AND w.icao = ?
                    WHERE n.high_f IS NOT NULL
                      AND w.max_temp IS NOT NULL
                      AND n.lead_hours IN (0, 24, 48, 72)
                      AND n.city = ?
                      {date_filter}
                    ORDER BY n.valid_date, n.lead_hours, n.model
                """,
                    nws_params,
                ).fetchall()
            elif self.use_wu:
                # WU API actuals — matches Polymarket resolution source.
                # wu_daily stores native units (°C for intl, °F for US).
                # Forecasts are in native units too, so no conversion needed.
                if self.is_celsius:
                    act_col = "w.max_temp"
                else:
                    act_col = "w.max_temp"

                rows = conn.execute(
                    f"""
                    SELECT n.valid_date, n.lead_hours, n.model,
                           {fc_col} AS forecast,
                           {act_col} AS actual
                    FROM nwp_forecasts n
                    JOIN wu_daily w
                      ON n.valid_date = w.date
                     AND w.station = ?
                    WHERE n.high_f IS NOT NULL
                      AND w.max_temp IS NOT NULL
                      AND n.lead_hours IN (0, 24, 48, 72)
                      AND n.city = ?
                      {date_filter}
                    ORDER BY n.valid_date, n.lead_hours, n.model
                """,
                    params,
                ).fetchall()
            else:
                if self.is_celsius:
                    act_col = "COALESCE(s.max_temp_c, ROUND((s.max_temp_f - 32) * 5.0 / 9.0, 2))"
                else:
                    act_col = "s.max_temp_f"

                rows = conn.execute(
                    f"""
                    SELECT n.valid_date, n.lead_hours, n.model,
                           {fc_col} AS forecast,
                           {act_col} AS actual
                    FROM nwp_forecasts n
                    JOIN station_daily s
                      ON n.valid_date = s.date
                     AND s.station = ?
                     AND s.source IN ('iem', 'obs_rollup', 'open_meteo')
                    WHERE n.high_f IS NOT NULL
                      AND s.max_temp_f IS NOT NULL
                      AND n.lead_hours IN (0, 24, 48, 72)
                      AND n.city = ?
                      {date_filter}
                    ORDER BY n.valid_date, n.lead_hours, n.model
                """,
                    params,
                ).fetchall()
        finally:
            conn.close()

        # Pivot: group by (date, lead) → {model: forecast, actual: temp}
        key_map: dict[tuple, dict] = {}
        for r in rows:
            key = (r["valid_date"], r["lead_hours"])
            if key not in key_map:
                key_map[key] = {"actual": r["actual"]}
            key_map[key][r["model"]] = r["forecast"]

        return [{"date": k[0], "lead_hours": k[1], **v} for k, v in sorted(key_map.items())]

    def _load_era5(self) -> list[tuple[str, float]]:
        """Load all ERA5 climatology records (cached).

        Tries primary station first, then falls back to other stations
        in the city config (handles Dallas where ERA5 is under KDFW but
        primary is KDAL).
        """
        if self._era5_cache is not None:
            return self._era5_cache

        if self.is_celsius:
            temp_col = "COALESCE(max_temp_c, ROUND((max_temp_f - 32) * 5.0 / 9.0, 2))"
        else:
            temp_col = "max_temp_f"

        # Build list of ERA5 station IDs to try
        era5_stations = [f"{self.station}_ERA5"]
        city_cfg = config.CITIES.get(self.city, {})
        for stn in city_cfg.get("stations", {}):
            candidate = f"{stn}_ERA5"
            if candidate not in era5_stations:
                era5_stations.append(candidate)

        conn = self._connect("weather")
        try:
            rows = []
            for era5_stn in era5_stations:
                rows = conn.execute(
                    f"""
                    SELECT date, {temp_col} AS max_temp
                    FROM station_daily
                    WHERE station = ?
                      AND source  = 'era5'
                      AND max_temp_f IS NOT NULL
                    ORDER BY date
                """,
                    [era5_stn],
                ).fetchall()
                if rows:
                    break
        finally:
            conn.close()
        self._era5_cache = rows
        return rows

    @staticmethod
    def _decay_weights(dates: list[str]) -> np.ndarray:
        """Compute exponential-decay sample weights from date strings."""
        ref_date = max(dates)
        age_days = np.array(
            [
                (datetime.strptime(ref_date, "%Y-%m-%d") - datetime.strptime(d, "%Y-%m-%d")).days
                for d in dates
            ],
            dtype=float,
        )
        return np.exp(-age_days * np.log(2) / DECAY_HALF_LIFE_DAYS)

    @staticmethod
    def _select_ridge_alpha_walkforward(
        X_aug: np.ndarray,
        y: np.ndarray,
        dates: list[str],
        *,
        alphas: list[float],
        min_train_rows: int,
        sample_weight: Optional[np.ndarray] = None,
    ) -> tuple[dict[float, dict[str, float]], int]:
        """Compute walk-forward frontier stats for Ridge alpha selection."""
        if len(y) == 0 or len(set(dates)) < 3:
            return {}, 0

        date_arr = np.array(dates)
        unique_dates = sorted(set(dates))

        fold_mse_by_alpha: dict[float, list[float]] = {
            float(a): [] for a in sorted(set(float(a) for a in alphas if a > 0))
        }
        n_by_alpha = {alpha: 0 for alpha in fold_mse_by_alpha}
        folds = 0

        for val_date in unique_dates[1:]:
            train_mask = date_arr < val_date
            val_mask = date_arr == val_date
            if int(train_mask.sum()) < min_train_rows or int(val_mask.sum()) == 0:
                continue

            X_tr = X_aug[train_mask]
            y_tr = y[train_mask]
            X_val = X_aug[val_mask]
            y_val = y[val_mask]
            w_tr = sample_weight[train_mask] if sample_weight is not None else None

            fold_used = False
            for alpha in sorted(fold_mse_by_alpha):
                model = Ridge(alpha=alpha, fit_intercept=False)
                try:
                    if w_tr is not None:
                        model.fit(X_tr, y_tr, sample_weight=w_tr)
                    else:
                        model.fit(X_tr, y_tr)
                except Exception:
                    continue

                pred = model.predict(X_val)
                err = pred - y_val
                fold_mse_by_alpha[alpha].append(float(np.mean(err * err)))
                n_by_alpha[alpha] += len(y_val)
                fold_used = True

            if fold_used:
                folds += 1

        frontier = {}
        for alpha, fold_mses in fold_mse_by_alpha.items():
            if not fold_mses:
                continue
            mean_mse = float(np.mean(fold_mses))
            stderr_mse = (
                float(np.std(fold_mses, ddof=1) / np.sqrt(len(fold_mses)))
                if len(fold_mses) > 1
                else 0.0
            )
            frontier[alpha] = {
                "mean_mse": mean_mse,
                "stderr_mse": stderr_mse,
                "fold_count": float(len(fold_mses)),
                "eval_rows": float(n_by_alpha[alpha]),
            }
        return frontier, folds

    @staticmethod
    def _selector_coef_envelope(
        weights_by_lead: dict[int, dict[str, float]],
    ) -> tuple[bool, dict[str, float | None]]:
        """Evaluate the Story 20 dispatched-lead coefficient envelope on raw weight maps."""
        lead_stats = []
        for lead_hours, weights in sorted(weights_by_lead.items()):
            if lead_hours > v2cfg.MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS:
                continue
            values = [float(weight) for weight in weights.values()]
            if not values:
                continue
            negatives = [weight for weight in values if weight < 0]
            lead_stats.append(
                {
                    "lead_hours": int(lead_hours),
                    "worst_weight": float(min(values)),
                    "negative_ratio_pct": float(len(negatives) / len(values) * 100.0),
                    "negative_sum_abs": float(sum(abs(weight) for weight in negatives)),
                }
            )

        if not lead_stats:
            return True, {
                "worst_weight_dispatched": None,
                "negative_ratio_dispatched_pct": None,
                "negative_sum_abs_dispatched": 0.0,
            }

        worst_entry = min(lead_stats, key=lambda item: item["worst_weight"])
        total_weights = 0
        negative_weights = 0
        negative_sum_abs_total = 0.0
        for lead_hours, weights in sorted(weights_by_lead.items()):
            if lead_hours > v2cfg.MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS:
                continue
            values = [float(weight) for weight in weights.values()]
            total_weights += len(values)
            negative_values = [weight for weight in values if weight < 0]
            negative_weights += len(negative_values)
            negative_sum_abs_total += sum(abs(weight) for weight in negative_values)

        negative_ratio_pct = (
            float(negative_weights / total_weights * 100.0) if total_weights else None
        )
        metrics = {
            "worst_weight_dispatched": float(worst_entry["worst_weight"]),
            "negative_ratio_dispatched_pct": negative_ratio_pct,
            "negative_sum_abs_dispatched": float(negative_sum_abs_total),
        }
        passes = (
            metrics["worst_weight_dispatched"] is not None
            and metrics["worst_weight_dispatched"] >= v2cfg.MODEL_AUDIT_MIN_WORST_WEIGHT
            and metrics["negative_ratio_dispatched_pct"] is not None
            and metrics["negative_ratio_dispatched_pct"] <= v2cfg.MODEL_AUDIT_MAX_NEGATIVE_RATIO_PCT
            and metrics["negative_sum_abs_dispatched"] <= v2cfg.MODEL_AUDIT_MAX_NEGATIVE_SUM_ABS
        )
        return passes, metrics

    @staticmethod
    def _select_constrained_ridge_alpha(
        frontier: dict[float, dict[str, float]],
        *,
        min_required_folds: int,
        min_rel_mse_tolerance: float,
        max_rel_mse_tolerance: float,
        stderr_multiplier: float,
        coef_eval: Callable[[float], tuple[bool, dict[str, float | None]]] | None = None,
    ) -> dict[str, Any]:
        """Pick the most regularized alpha in the admissible band, subject to coef constraints."""
        if not frontier:
            return {
                "status": "unavailable",
                "reason": "no_frontier",
                "fold_count": 0,
            }

        available_folds = int(max(stats["fold_count"] for stats in frontier.values()))
        if available_folds < min_required_folds:
            return {
                "status": "unavailable",
                "reason": "insufficient_folds",
                "fold_count": available_folds,
            }

        best_alpha = min(sorted(frontier), key=lambda alpha: frontier[alpha]["mean_mse"])
        best_stats = frontier[best_alpha]
        base_mse = max(float(best_stats["mean_mse"]), 1e-9)
        stderr_delta = float(best_stats["stderr_mse"]) * float(stderr_multiplier)
        tolerance_delta = min(
            max(stderr_delta, base_mse * float(min_rel_mse_tolerance)),
            base_mse * float(max_rel_mse_tolerance),
        )
        admissible_mse_max = float(best_stats["mean_mse"] + tolerance_delta)
        admissible_alphas = [
            alpha
            for alpha, stats in frontier.items()
            if float(stats["mean_mse"]) <= admissible_mse_max
        ]
        admissible_alphas = sorted(admissible_alphas, reverse=True)

        best_coef_ok = None
        best_coef_metrics = None
        if coef_eval is not None:
            best_coef_ok, best_coef_metrics = coef_eval(best_alpha)

        selected_alpha = None
        selected_reason = "admissible_regularized"
        selected_coef_metrics = None
        for alpha in admissible_alphas:
            if coef_eval is None:
                selected_alpha = alpha
                break
            passes, coef_metrics = coef_eval(alpha)
            if passes:
                selected_alpha = alpha
                selected_coef_metrics = coef_metrics
                selected_reason = "best_mse" if alpha == best_alpha else "coef_constrained"
                break

        if selected_alpha is None:
            selected_alpha = admissible_alphas[0]
            selected_reason = "admissible_band_fallback"
            if coef_eval is not None:
                _, selected_coef_metrics = coef_eval(selected_alpha)

        if selected_coef_metrics is None and coef_eval is not None:
            _, selected_coef_metrics = coef_eval(selected_alpha)

        return {
            "status": "selected",
            "reason": selected_reason,
            "fold_count": available_folds,
            "best_alpha": float(best_alpha),
            "best_mse": float(best_stats["mean_mse"]),
            "best_stderr": float(best_stats["stderr_mse"]),
            "best_coef_ok": best_coef_ok,
            "best_coef_metrics": best_coef_metrics,
            "selected_alpha": float(selected_alpha),
            "selected_mse": float(frontier[selected_alpha]["mean_mse"]),
            "admissible_mse_max": admissible_mse_max,
        }

    # ------------------------------------------------------------------
    # Fitting
    # ------------------------------------------------------------------

    def fit(
        self,
        as_of_date: Optional[str] = None,
        coverage_threshold: float = 0.75,
        ridge_alpha_mode: str = "walkforward",
    ) -> "BayesianTempModel":
        """
        Fit lead-time interaction regression with per-lead model selection.

        Two-pass fitting:
        1. Global model: uses models with ≥coverage_threshold across all leads
           (same as before — provides γ interaction terms for smooth
           interpolation).
        2. Per-lead models: for each lead time, selects models with ≥50%
           coverage at THAT specific lead. This lets short-range models
           (HRRR, D-0/D-1 only) contribute where they have data.

        If any lead gains extra models from per-lead fitting, predictions
        at that lead use the per-lead regression instead of the global one.

        Args:
            as_of_date: If provided, only train on data BEFORE this date
                        (exclusive). Used for walk-forward backtesting to
                        prevent data leakage.
            coverage_threshold: Minimum fraction of training samples a model
                        must appear in to be included in the global OLS.
                        Default 0.75 (75%). Lower to include newer models
                        with less history.
            ridge_alpha_mode: Alpha selection mode for Ridge regularization.
                        "walkforward" (default): time-aware CV selection.
                        "heuristic": use legacy heuristic alpha directly.
        """
        if ridge_alpha_mode not in {"walkforward", "heuristic"}:
            raise ValueError(
                f"Unsupported ridge_alpha_mode '{ridge_alpha_mode}'. "
                "Expected 'walkforward' or 'heuristic'."
            )
        self.ridge_alpha_mode = ridge_alpha_mode
        # Reset alpha metadata on each fit.
        self.ridge_alpha_global = 0.0
        self.ridge_alpha_cv_mse_global = None
        self.ridge_alpha_by_lead = {}
        self.ridge_alpha_cv_mse_by_lead = {}
        self.ridge_alpha_best_global = 0.0
        self.ridge_alpha_best_cv_mse_global = None
        self.ridge_alpha_fold_count_global = 0
        self.ridge_alpha_best_by_lead = {}
        self.ridge_alpha_best_cv_mse_by_lead = {}
        self.ridge_alpha_fold_count_by_lead = {}
        self.ridge_alpha_selection_reason_global = ""
        self.ridge_alpha_selection_reason_by_lead = {}
        self.ridge_alpha_admissible_mse_global = None
        self.ridge_alpha_admissible_mse_by_lead = {}
        self.ridge_alpha_frontier_global = {}
        self.ridge_alpha_frontier_by_lead = {}

        raw_data = self._load_training_data(as_of_date=as_of_date)
        if not raw_data:
            raise RuntimeError("No forecast-actual pairs found in database.")

        # --- Per-model per-lead bias (computed on all raw data) ---
        all_models_seen = set()
        for obs in raw_data:
            for m in self.candidate_models:
                if m in obs:
                    all_models_seen.add(m)
        for m in all_models_seen:
            self.biases[m] = {}
        # Collect per-model per-lead errors and sample counts
        _bias_errors: dict[str, dict[int, list]] = {m: {} for m in all_models_seen}
        for obs in raw_data:
            lh = obs["lead_hours"]
            for m in all_models_seen:
                if m in obs:
                    if lh not in _bias_errors[m]:
                        _bias_errors[m][lh] = []
                    _bias_errors[m][lh].append(obs[m] - obs["actual"])
        for m in all_models_seen:
            for lh, vals in _bias_errors[m].items():
                self.biases[m][lh] = float(np.mean(vals))

        # --- Pre-regression debiasing with decay weights (>=10 samples required) ---
        # Compute model_biases: recent observations weighted more via exponential decay.
        # These biases are subtracted from forecasts BEFORE OLS, allowing
        # the regression to focus on noise rather than systematic offset.
        MIN_DEBIAS_SAMPLES = 10
        ref_date_str = max(obs["date"] for obs in raw_data)
        ref_dt = datetime.strptime(ref_date_str, "%Y-%m-%d")

        # Collect errors with dates for decay weighting
        _bias_dated: dict[str, dict[int, list[tuple[float, str]]]] = {
            m: {} for m in all_models_seen
        }
        for obs in raw_data:
            lh = obs["lead_hours"]
            for m in all_models_seen:
                if m in obs:
                    if lh not in _bias_dated[m]:
                        _bias_dated[m][lh] = []
                    _bias_dated[m][lh].append((obs[m] - obs["actual"], obs["date"]))

        self.model_biases = {}
        for m in all_models_seen:
            self.model_biases[m] = {}
            for lh, dated_vals in _bias_dated[m].items():
                if len(dated_vals) >= MIN_DEBIAS_SAMPLES:
                    errors = np.array([v[0] for v in dated_vals])
                    ages = np.array(
                        [(ref_dt - datetime.strptime(v[1], "%Y-%m-%d")).days for v in dated_vals],
                        dtype=float,
                    )
                    weights = np.exp(-ages * np.log(2) / DECAY_HALF_LIFE_DAYS)
                    self.model_biases[m][lh] = float(np.average(errors, weights=weights))

        # Log debiasing summary
        n_debiased = sum(len(leads) for leads in self.model_biases.values())
        if n_debiased > 0:
            log.info(
                "Pre-regression debiasing for %s: %d model-lead combos debiased",
                self.city,
                n_debiased,
            )
            for m in sorted(self.model_biases):
                for lh in sorted(self.model_biases[m]):
                    bias_val = self.model_biases[m][lh]
                    n_samp = len(_bias_errors[m][lh])
                    unit = "C" if self.is_celsius else "F"
                    log.info(
                        "  %s D-%d: bias=%+.2f%s (n=%d)",
                        m,
                        lh // 24,
                        bias_val,
                        unit,
                        n_samp,
                    )

        # Apply debiasing to raw_data forecasts (create debiased copies).
        # The debiased forecasts are used for OLS fitting so the regression
        # sees zero-mean residual noise rather than systematic model offsets.
        debiased_data = []
        for obs in raw_data:
            d_obs = dict(obs)  # shallow copy
            lh = d_obs["lead_hours"]
            for m in all_models_seen:
                if m in d_obs and m in self.model_biases and lh in self.model_biases[m]:
                    d_obs[m] = d_obs[m] - self.model_biases[m][lh]
            debiased_data.append(d_obs)

        # ========== Pass 1: Global model (models with >=75% coverage) ==========
        n_obs = len(debiased_data)
        model_counts = {}
        for obs in debiased_data:
            for m in self.candidate_models:
                if m in obs:
                    model_counts[m] = model_counts.get(m, 0) + 1

        self.models_used = [
            m
            for m in self.candidate_models
            if model_counts.get(m, 0) >= MODEL_COVERAGE_OVERRIDES.get(m, coverage_threshold) * n_obs
        ]
        if not self.models_used:
            best = max(model_counts, key=model_counts.get)
            self.models_used = [best]

        per_lead_plan: dict[int, dict[str, Any]] = {}
        for lh in LEAD_HOURS:
            lead_obs = [obs for obs in debiased_data if obs["lead_hours"] == lh]
            n_lead = len(lead_obs)
            if n_lead < 10:
                continue
            lead_model_counts = {}
            for obs in lead_obs:
                for model_name in self.candidate_models:
                    if model_name in obs:
                        lead_model_counts[model_name] = lead_model_counts.get(model_name, 0) + 1

            lead_models = [
                model_name
                for model_name in self.candidate_models
                if lead_model_counts.get(model_name, 0)
                >= MODEL_COVERAGE_OVERRIDES.get(model_name, coverage_threshold) * n_lead
            ]
            if not lead_models:
                continue
            extra_models = set(lead_models) - set(self.models_used)
            missing_models = set(self.models_used) - set(lead_models)
            per_lead_plan[lh] = {
                "lead_models": lead_models,
                "will_override": bool(extra_models or missing_models),
                "n_lead": n_lead,
            }

        # Build design matrix for global model (using debiased forecasts).
        dates_leads = []
        X_rows = []
        y_rows = []
        lead_hours_arr = []

        global_raw_indices = []
        for raw_idx, obs in enumerate(debiased_data):
            if not all(m in obs for m in self.models_used):
                continue
            lead_days = obs["lead_hours"] / 24.0
            base = [obs[m] for m in self.models_used]
            interaction = [obs[m] * lead_days for m in self.models_used]
            sin_doy, cos_doy = _doy_features(obs["date"])
            X_rows.append(base + interaction + [sin_doy, cos_doy])
            y_rows.append(obs["actual"])
            dates_leads.append((obs["date"], obs["lead_hours"]))
            lead_hours_arr.append(obs["lead_hours"])
            global_raw_indices.append(raw_idx)
        raw_to_global = {ri: gi for gi, ri in enumerate(global_raw_indices)}

        X = np.array(X_rows)
        y = np.array(y_rows)
        leads = np.array(lead_hours_arr)
        self.n_samples = len(y)
        k = len(self.models_used)

        n_params = 2 * k + 3  # intercept + k betas + k gammas + sin + cos
        if self.n_samples < n_params + 1:
            raise RuntimeError(
                f"Only {self.n_samples} samples for {n_params} parameters — "
                f"need at least {n_params + 1}."
            )

        self._training_data = {"X": X, "y": y, "dates_leads": dates_leads, "leads": leads}

        # Ridge regression: y = α + β·f + γ·f·L + δ·sin(2π·doy/365) + ε·cos(2π·doy/365)
        # Ridge prevents gamma explosion from multicollinearity.
        # Story 15: alpha is selected by walk-forward CV (time-aware RidgeCV-equivalent).
        X_aug = np.column_stack([np.ones(self.n_samples), X])
        default_alpha = max(1.0, n_params / max(self.n_samples, 1) * 10)
        decay_weights = self._decay_weights([d for d, _ in dates_leads])
        if ridge_alpha_mode == "heuristic":
            self.ridge_alpha_global = float(default_alpha)
            self.ridge_alpha_cv_mse_global = None
            self.ridge_alpha_best_global = float(default_alpha)
            self.ridge_alpha_best_cv_mse_global = None
            self.ridge_alpha_fold_count_global = 0
            self.ridge_alpha_selection_reason_global = "heuristic"
            log.info(
                "Ridge alpha global heuristic for %s: alpha=%.3f",
                self.city,
                self.ridge_alpha_global,
            )
        else:
            alpha_grid = sorted(
                set(RIDGE_ALPHA_GRID + [default_alpha / 3.0, default_alpha, default_alpha * 3.0])
            )
            frontier_global, _ = self._select_ridge_alpha_walkforward(
                X_aug,
                y,
                [d for d, _ in dates_leads],
                alphas=alpha_grid,
                min_train_rows=n_params + 1,
                sample_weight=decay_weights,
            )
            self.ridge_alpha_frontier_global = {
                str(alpha): dict(stats) for alpha, stats in frontier_global.items()
            }

            global_envelope_leads = [
                lh
                for lh in LEAD_HOURS
                if lh <= v2cfg.MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS
                and not per_lead_plan.get(lh, {}).get("will_override", False)
            ]

            def _global_coef_eval(alpha: float) -> tuple[bool, dict[str, float | None]]:
                ridge_candidate = Ridge(alpha=alpha, fit_intercept=False)
                ridge_candidate.fit(X_aug, y, sample_weight=decay_weights)
                beta_candidate = ridge_candidate.coef_
                candidate_weights = {}
                for lead_hours in global_envelope_leads:
                    lead_days = lead_hours / 24.0
                    candidate_weights[lead_hours] = {
                        model_name: float(
                            beta_candidate[1 + idx] + beta_candidate[1 + k + idx] * lead_days
                        )
                        for idx, model_name in enumerate(self.models_used)
                    }
                return self._selector_coef_envelope(candidate_weights)

            selection_global = self._select_constrained_ridge_alpha(
                frontier_global,
                min_required_folds=v2cfg.RIDGE_SELECTOR_GLOBAL_MIN_FOLDS,
                min_rel_mse_tolerance=v2cfg.RIDGE_SELECTOR_GLOBAL_MIN_REL_MSE,
                max_rel_mse_tolerance=v2cfg.RIDGE_SELECTOR_GLOBAL_MAX_REL_MSE,
                stderr_multiplier=v2cfg.RIDGE_SELECTOR_STDERR_MULTIPLIER,
                coef_eval=_global_coef_eval if global_envelope_leads else None,
            )
            if selection_global["status"] != "selected":
                raise RidgeAlphaSelectionUnavailable(
                    f"{self.city}: global constrained alpha selection unavailable "
                    f"({selection_global['reason']}, folds={selection_global['fold_count']}, "
                    f"required={v2cfg.RIDGE_SELECTOR_GLOBAL_MIN_FOLDS})"
                )

            self.ridge_alpha_best_global = float(selection_global["best_alpha"])
            self.ridge_alpha_best_cv_mse_global = float(selection_global["best_mse"])
            self.ridge_alpha_fold_count_global = int(selection_global["fold_count"])
            self.ridge_alpha_global = float(selection_global["selected_alpha"])
            self.ridge_alpha_cv_mse_global = float(selection_global["selected_mse"])
            self.ridge_alpha_selection_reason_global = str(selection_global["reason"])
            self.ridge_alpha_admissible_mse_global = float(selection_global["admissible_mse_max"])
            if self.ridge_alpha_selection_reason_global == "admissible_band_fallback":
                log.warning(
                    "Ridge alpha global fallback for %s: selected=%.3f best=%.3f (no admissible alpha passed coefficient envelope)",
                    self.city,
                    self.ridge_alpha_global,
                    self.ridge_alpha_best_global,
                )
            log.info(
                "Ridge alpha global for %s: selected=%.3f best=%.3f selected_wf_mse=%.4f best_wf_mse=%.4f folds=%d reason=%s",
                self.city,
                self.ridge_alpha_global,
                self.ridge_alpha_best_global,
                self.ridge_alpha_cv_mse_global,
                self.ridge_alpha_best_cv_mse_global,
                self.ridge_alpha_fold_count_global,
                self.ridge_alpha_selection_reason_global,
            )

        ridge = Ridge(alpha=self.ridge_alpha_global, fit_intercept=False)
        ridge.fit(X_aug, y, sample_weight=decay_weights)
        beta_vec = ridge.coef_

        self.intercept = float(beta_vec[0])
        for i, m in enumerate(self.models_used):
            self.beta[m] = float(beta_vec[1 + i])
            self.gamma[m] = float(beta_vec[1 + k + i])
        self.seasonal_sin = float(beta_vec[1 + 2 * k])
        self.seasonal_cos = float(beta_vec[1 + 2 * k + 1])

        # Global residuals.
        y_hat = X_aug @ beta_vec
        residuals = y - y_hat

        n_params = len(beta_vec)
        # Floor is 1.0°F or ~0.56°C depending on city unit
        std_floor = 0.56 if self.is_celsius else 1.0
        self.residual_std = max(float(np.std(residuals, ddof=n_params)), std_floor)

        for lh in LEAD_HOURS:
            mask = leads == lh
            if mask.sum() >= 5:
                self.residual_std_by_lead[lh] = max(
                    float(np.std(residuals[mask], ddof=1)), std_floor
                )
            else:
                self.residual_std_by_lead[lh] = self.residual_std

        ss_res = np.sum(residuals**2)
        ss_tot = np.sum((y - np.mean(y)) ** 2)
        self.r_squared = float(1.0 - ss_res / ss_tot) if ss_tot > 0 else 0.0

        # ========== Pass 2: Per-lead models ==========
        self.use_per_lead = False
        for lh in LEAD_HOURS:
            plan = per_lead_plan.get(lh)
            if not plan:
                continue
            lead_models = plan["lead_models"]
            if not plan["will_override"]:
                self.per_lead_models[lh] = list(self.models_used)
                continue

            # Fit per-lead regression: y = α_l + Σ(β_m × f_m) using debiased data
            X_lead = []
            y_lead = []
            lead_dates = []
            per_lead_raw_indices = []
            for raw_idx, obs in enumerate(debiased_data):
                if obs["lead_hours"] != lh:
                    continue
                if all(m in obs for m in lead_models):
                    X_lead.append([obs[m] for m in lead_models])
                    y_lead.append(obs["actual"])
                    lead_dates.append(obs["date"])
                    per_lead_raw_indices.append(raw_idx)

            X_l = np.array(X_lead)
            y_l = np.array(y_lead)
            n_l = len(y_l)
            k_l = len(lead_models)

            if n_l < k_l + 2:
                continue

            X_l_aug = np.column_stack([np.ones(n_l), X_l])
            default_alpha_l = max(1.0, k_l / max(n_l, 1) * 10)
            decay_weights_l = self._decay_weights(lead_dates)
            if ridge_alpha_mode == "heuristic":
                ridge_alpha_l = float(default_alpha_l)
                ridge_mse_l = None
                self.ridge_alpha_best_by_lead[lh] = float(default_alpha_l)
                self.ridge_alpha_best_cv_mse_by_lead[lh] = None
                self.ridge_alpha_fold_count_by_lead[lh] = 0
                self.ridge_alpha_selection_reason_by_lead[lh] = "heuristic"
            else:
                alpha_grid_l = sorted(
                    set(
                        RIDGE_ALPHA_GRID
                        + [default_alpha_l / 3.0, default_alpha_l, default_alpha_l * 3.0]
                    )
                )
                frontier_l, _ = self._select_ridge_alpha_walkforward(
                    X_l_aug,
                    y_l,
                    lead_dates,
                    alphas=alpha_grid_l,
                    min_train_rows=k_l + 2,
                    sample_weight=decay_weights_l,
                )
                self.ridge_alpha_frontier_by_lead[lh] = {
                    str(alpha): dict(stats) for alpha, stats in frontier_l.items()
                }

                def _make_lead_coef_eval(
                    lead_hours: int,
                    X_l_aug_local: np.ndarray,
                    y_l_local: np.ndarray,
                    decay_weights_l_local: np.ndarray,
                    lead_models_local: list[str],
                ) -> Callable[[float], tuple[bool, dict[str, float | None]]]:
                    def _lead_coef_eval(alpha: float) -> tuple[bool, dict[str, float | None]]:
                        if lead_hours > v2cfg.MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS:
                            return True, {
                                "worst_weight_dispatched": None,
                                "negative_ratio_dispatched_pct": None,
                                "negative_sum_abs_dispatched": 0.0,
                            }
                        ridge_candidate = Ridge(alpha=alpha, fit_intercept=False)
                        ridge_candidate.fit(
                            X_l_aug_local,
                            y_l_local,
                            sample_weight=decay_weights_l_local,
                        )
                        beta_candidate = ridge_candidate.coef_
                        candidate_weights = {
                            lead_hours: {
                                model_name: float(beta_candidate[1 + idx])
                                for idx, model_name in enumerate(lead_models_local)
                            }
                        }
                        return self._selector_coef_envelope(candidate_weights)

                    return _lead_coef_eval

                lead_coef_eval = _make_lead_coef_eval(
                    lh,
                    X_l_aug,
                    y_l,
                    decay_weights_l,
                    list(lead_models),
                )

                selection_lead = self._select_constrained_ridge_alpha(
                    frontier_l,
                    min_required_folds=v2cfg.RIDGE_SELECTOR_PER_LEAD_MIN_FOLDS,
                    min_rel_mse_tolerance=v2cfg.RIDGE_SELECTOR_PER_LEAD_MIN_REL_MSE,
                    max_rel_mse_tolerance=v2cfg.RIDGE_SELECTOR_PER_LEAD_MAX_REL_MSE,
                    stderr_multiplier=v2cfg.RIDGE_SELECTOR_STDERR_MULTIPLIER,
                    coef_eval=lead_coef_eval
                    if lh <= v2cfg.MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS
                    else None,
                )
                if selection_lead["status"] != "selected":
                    raise RidgeAlphaSelectionUnavailable(
                        f"{self.city}: D-{lh // 24} constrained alpha selection unavailable "
                        f"({selection_lead['reason']}, folds={selection_lead['fold_count']}, "
                        f"required={v2cfg.RIDGE_SELECTOR_PER_LEAD_MIN_FOLDS})"
                    )
                ridge_alpha_l = float(selection_lead["selected_alpha"])
                ridge_mse_l = float(selection_lead["selected_mse"])
                self.ridge_alpha_best_by_lead[lh] = float(selection_lead["best_alpha"])
                self.ridge_alpha_best_cv_mse_by_lead[lh] = float(selection_lead["best_mse"])
                self.ridge_alpha_fold_count_by_lead[lh] = int(selection_lead["fold_count"])
                self.ridge_alpha_selection_reason_by_lead[lh] = str(selection_lead["reason"])
                self.ridge_alpha_admissible_mse_by_lead[lh] = float(
                    selection_lead["admissible_mse_max"]
                )
                if self.ridge_alpha_selection_reason_by_lead[lh] == "admissible_band_fallback":
                    log.warning(
                        "Ridge alpha per-lead fallback for %s D-%d: selected=%.3f best=%.3f (no admissible alpha passed coefficient envelope)",
                        self.city,
                        lh // 24,
                        ridge_alpha_l,
                        self.ridge_alpha_best_by_lead[lh],
                    )
            self.ridge_alpha_by_lead[lh] = float(ridge_alpha_l)
            if ridge_mse_l is not None:
                self.ridge_alpha_cv_mse_by_lead[lh] = float(ridge_mse_l)

            ridge_l = Ridge(alpha=ridge_alpha_l, fit_intercept=False)
            ridge_l.fit(X_l_aug, y_l, sample_weight=decay_weights_l)
            b_l = ridge_l.coef_

            self.per_lead_models[lh] = lead_models
            self.per_lead_intercept[lh] = float(b_l[0])
            self.per_lead_beta[lh] = {m: float(b_l[1 + i]) for i, m in enumerate(lead_models)}
            self.per_lead_n[lh] = n_l

            # Per-lead R² and residual std
            y_hat_l = X_l_aug @ b_l
            resid_l = y_l - y_hat_l
            ss_res_l = np.sum(resid_l**2)
            ss_tot_l = np.sum((y_l - np.mean(y_l)) ** 2)
            self.per_lead_r2[lh] = float(1 - ss_res_l / ss_tot_l) if ss_tot_l > 0 else 0.0

            # Update residual std for this lead from per-lead fit
            self.residual_std_by_lead[lh] = max(float(np.std(resid_l, ddof=k_l + 1)), std_floor)

            # Update residuals array for this lead (for δ calibration)
            for pl_idx, raw_idx in enumerate(per_lead_raw_indices):
                gi = raw_to_global.get(raw_idx)
                if gi is not None:
                    residuals[gi] = resid_l[pl_idx]

            self.use_per_lead = True
            log.info(
                "Per-lead fit D-%d: %d models (%s), n=%d, R²=%.4f, selected_alpha=%.3f, best_alpha=%.3f, reason=%s",
                lh // 24,
                k_l,
                ", ".join(lead_models),
                n_l,
                self.per_lead_r2[lh],
                ridge_alpha_l,
                self.ridge_alpha_best_by_lead.get(lh, ridge_alpha_l),
                self.ridge_alpha_selection_reason_by_lead.get(lh, "heuristic"),
            )

        # --- Stage 2: calibrate δ from ensemble spread vs |residual| ---
        self._calibrate_ensemble_delta(residuals, dates_leads, as_of_date=as_of_date)

        # --- Stage 3: rolling bias correction ---
        self._compute_rolling_bias(residuals, dates_leads, leads, as_of_date=as_of_date)

        self.is_fitted = True
        return self

    def _calibrate_ensemble_delta(self, residuals, dates_leads, *, as_of_date=None):
        """
        Fit δ in: σ = σ_base × (1 + δ × spread/mean_spread)

        Uses the regression residuals paired with ensemble spread data.
        If < MIN_ENSEMBLE_CAL_SAMPLES pairs exist, uses DEFAULT_DELTA.

        If as_of_date is provided, only uses ensemble data before that date.
        """
        conn = self._connect("weather")
        try:
            date_filter = ""
            params = [self.city]
            if as_of_date:
                date_filter = "AND valid_date < ?"
                params.append(as_of_date)

            if self.is_celsius:
                spread_expr = "COALESCE(high_spread_c, ROUND(high_spread_f * 5.0 / 9.0, 2))"
            else:
                spread_expr = "high_spread_f"
            rows = conn.execute(
                f"""
                SELECT valid_date, AVG({spread_expr}) as avg_spread
                FROM ensemble_forecasts
                WHERE high_spread_f IS NOT NULL AND member_count > 0
                  AND city = ?
                  {date_filter}
                GROUP BY valid_date
            """,
                params,
            ).fetchall()
        finally:
            conn.close()

        spread_by_date = {r[0]: r[1] for r in rows}

        # Match residuals to spreads
        paired = []  # (|residual|, spread, lead_hours)
        for i, (date, lh) in enumerate(dates_leads):
            if date in spread_by_date:
                paired.append(
                    (
                        abs(residuals[i]),
                        spread_by_date[date],
                        lh,
                    )
                )

        self.ensemble_cal_samples = len(paired)

        if len(paired) < self.MIN_ENSEMBLE_CAL_SAMPLES:
            self.delta = self.DEFAULT_DELTA
            self.delta_calibrated = False
            if paired:
                self.mean_spread = float(np.mean([p[1] for p in paired]))
            return

        # Enough data to calibrate.
        abs_resid = np.array([p[0] for p in paired])
        spreads = np.array([p[1] for p in paired])
        leads_paired = np.array([p[2] for p in paired])

        self.mean_spread = float(np.mean(spreads))
        norm_spread = spreads / self.mean_spread

        # Get the expected σ_base for each sample's lead
        sigma_base = np.array(
            [self.residual_std_by_lead.get(int(lh), self.residual_std) for lh in leads_paired]
        )

        # Fit: |residual| / σ_base ≈ 1 + δ × norm_spread
        # Using simple OLS: ratio = a + δ × norm_spread
        ratio = abs_resid / sigma_base
        A = np.column_stack([np.ones(len(ratio)), norm_spread])
        coefs, *_ = np.linalg.lstsq(A, ratio, rcond=None)

        # δ should be non-negative and capped to prevent overfitting.
        raw_delta = max(0.0, float(coefs[1]))
        self.delta = min(raw_delta, self.MAX_DELTA)
        self.delta_calibrated = True

    def _compute_rolling_bias(self, residuals, dates_leads, leads, *, as_of_date=None):
        """
        Compute rolling bias from recent training data using an adaptive window.

        Adaptive window: narrows to 7 days when bias is drifting fast (seasonal
        transition), widens to 21 days when stable. Detects drift by comparing
        7-day vs 21-day mean bias — large divergence = rapid shift = use short window.

        residuals = actual - predicted (positive = model was too cold)

        If as_of_date is provided, the rolling window ends at that date
        instead of today. This prevents forward-looking bias in backtests.
        """
        SHORT_WINDOW = 7
        LONG_WINDOW = 21
        # Drift threshold: if |7d_bias - 21d_bias| exceeds this, use short window
        drift_threshold = 0.28 if self.is_celsius else 0.5  # °C / °F

        ref_date = (
            datetime.strptime(as_of_date, "%Y-%m-%d")
            if as_of_date
            else datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
        )
        ref_str = ref_date.strftime("%Y-%m-%d")
        cutoff_short = (ref_date - timedelta(days=SHORT_WINDOW)).strftime("%Y-%m-%d")
        cutoff_long = (ref_date - timedelta(days=LONG_WINDOW)).strftime("%Y-%m-%d")

        for lh in LEAD_HOURS:
            # Collect residuals for both windows
            short_resid = []
            long_resid = []
            for i, (date, obs_lh) in enumerate(dates_leads):
                if obs_lh != lh or date >= ref_str:
                    continue
                if date >= cutoff_short:
                    short_resid.append(residuals[i])
                if date >= cutoff_long:
                    long_resid.append(residuals[i])

            # Decide which window to use based on drift
            if len(short_resid) >= 3 and len(long_resid) >= 5:
                short_mean = float(np.mean(short_resid))
                long_mean = float(np.mean(long_resid))
                drift = abs(short_mean - long_mean)
                if drift > drift_threshold:
                    # Fast drift — use short window for responsiveness
                    chosen_resid = short_resid
                    self._last_window_days[lh] = SHORT_WINDOW
                else:
                    # Stable — use long window for lower noise
                    chosen_resid = long_resid
                    self._last_window_days[lh] = LONG_WINDOW
            elif len(long_resid) >= 5:
                chosen_resid = long_resid
                self._last_window_days[lh] = LONG_WINDOW
            elif len(short_resid) >= 3:
                chosen_resid = short_resid
                self._last_window_days[lh] = SHORT_WINDOW
            else:
                self.rolling_bias[lh] = 0.0
                self.rolling_n[lh] = 0
                self._last_window_days[lh] = 0
                continue

            self.rolling_bias[lh] = float(np.mean(chosen_resid))
            self.rolling_n[lh] = len(chosen_resid)

    def store_calibration(self):
        """
        Persist calibration metrics to model_calibration table.
        Stores both all-time and rolling window stats per model per lead.
        """
        if not self.is_fitted:
            return

        cal_ts = _now_et_timestamp()
        conn = self._connect("trading")
        try:
            # Per-model per-lead raw bias (forecast - actual)
            for m in self.models_used:
                for lh in LEAD_HOURS:
                    bias = self.biases[m].get(lh)
                    if bias is None:
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO model_calibration "
                        "(cal_ts, model, lead_hours, window, n_samples, "
                        "bias, mae, rmse, cold_pct) "
                        "VALUES (?, ?, ?, 'all', ?, ?, ?, ?, ?)",
                        [cal_ts, m, lh, self.n_samples, bias, abs(bias), abs(bias), 0.0],
                    )

            # Rolling regression bias per lead
            for lh in LEAD_HOURS:
                n = self.rolling_n.get(lh, 0)
                if n > 0:
                    conn.execute(
                        "INSERT OR REPLACE INTO model_calibration "
                        "(cal_ts, model, lead_hours, window, n_samples, "
                        "bias, mae, rmse, cold_pct) "
                        "VALUES (?, 'regression', ?, 'rolling', ?, ?, ?, ?, ?)",
                        [
                            cal_ts,
                            lh,
                            n,
                            self.rolling_bias[lh],
                            abs(self.rolling_bias[lh]),
                            abs(self.rolling_bias[lh]),
                            0.0,
                        ],
                    )

            # Pre-regression debiasing values (for observability)
            for m in self.model_biases:
                for lh in LEAD_HOURS:
                    debias = self.model_biases[m].get(lh)
                    if debias is None:
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO model_calibration "
                        "(cal_ts, model, lead_hours, window, n_samples, "
                        "bias, mae, rmse, cold_pct) "
                        "VALUES (?, ?, ?, 'debias', ?, ?, ?, ?, ?)",
                        [cal_ts, m, lh, self.n_samples, debias, abs(debias), abs(debias), 0.0],
                    )

            conn.commit()
            log.info(
                "Calibration stored: %d models × %d leads", len(self.models_used), len(LEAD_HOURS)
            )
        finally:
            conn.close()

    def _regression_coefs_payload(self) -> dict[str, Any]:
        return {
            "beta": self.beta,
            "gamma": self.gamma,
            "seasonal_sin": self.seasonal_sin,
            "seasonal_cos": self.seasonal_cos,
            "ridge_alpha_mode": self.ridge_alpha_mode,
            "ridge_alpha_global": self.ridge_alpha_global,
            "ridge_alpha_cv_mse_global": self.ridge_alpha_cv_mse_global,
            "ridge_alpha_best_global": self.ridge_alpha_best_global,
            "ridge_alpha_best_cv_mse_global": self.ridge_alpha_best_cv_mse_global,
            "ridge_alpha_fold_count_global": self.ridge_alpha_fold_count_global,
            "ridge_alpha_by_lead": {str(k): v for k, v in self.ridge_alpha_by_lead.items()},
            "ridge_alpha_cv_mse_by_lead": {
                str(k): v for k, v in self.ridge_alpha_cv_mse_by_lead.items()
            },
            "ridge_alpha_best_by_lead": {
                str(k): v for k, v in self.ridge_alpha_best_by_lead.items()
            },
            "ridge_alpha_best_cv_mse_by_lead": {
                str(k): v for k, v in self.ridge_alpha_best_cv_mse_by_lead.items()
            },
            "ridge_alpha_fold_count_by_lead": {
                str(k): v for k, v in self.ridge_alpha_fold_count_by_lead.items()
            },
            "ridge_alpha_selection_reason_global": self.ridge_alpha_selection_reason_global,
            "ridge_alpha_selection_reason_by_lead": {
                str(k): v for k, v in self.ridge_alpha_selection_reason_by_lead.items()
            },
            "ridge_alpha_admissible_mse_global": self.ridge_alpha_admissible_mse_global,
            "ridge_alpha_admissible_mse_by_lead": {
                str(k): v for k, v in self.ridge_alpha_admissible_mse_by_lead.items()
            },
        }

    def _per_lead_state_payload(self) -> dict[str, dict[str, Any]] | None:
        if not self.use_per_lead:
            return None
        return {
            "models": {str(k): v for k, v in self.per_lead_models.items()},
            "intercept": {str(k): v for k, v in self.per_lead_intercept.items()},
            "beta": {str(k): v for k, v in self.per_lead_beta.items()},
            "n": {str(k): v for k, v in self.per_lead_n.items()},
            "r2": {str(k): v for k, v in self.per_lead_r2.items()},
        }

    def _model_biases_payload(self) -> dict[str, dict[str, float]]:
        if not self.model_biases:
            return {}
        return {
            model_name: {str(lead_hours): bias for lead_hours, bias in leads.items()}
            for model_name, leads in self.model_biases.items()
            if leads
        }

    @staticmethod
    def _decode_json_value(value: Any, default: Any):
        if value in (None, ""):
            return default
        if isinstance(value, str):
            return json.loads(value)
        return value

    def to_redis_dict(self, *, updated_at: str | None = None) -> dict[str, str]:
        """Serialize the fitted model into the canonical Redis HASH payload."""
        if not self.is_fitted:
            raise RuntimeError("Cannot serialize an unfitted model")

        data = {
            "city": self.city,
            "intercept": str(self.intercept),
            "regression_coefs": json.dumps(self._regression_coefs_payload()),
            "residual_std": str(self.residual_std),
            "residual_std_by_lead": json.dumps(
                {str(k): v for k, v in self.residual_std_by_lead.items()}
            ),
            "delta": str(self.delta),
            "delta_n": str(self.ensemble_cal_samples),
            "delta_calibrated": str(int(self.delta_calibrated)),
            "mean_spread": str(self.mean_spread),
            "rolling_bias": json.dumps({str(k): v for k, v in self.rolling_bias.items()}),
            "rolling_n": json.dumps({str(k): v for k, v in self.rolling_n.items()}),
            "models_used": json.dumps(self.models_used),
            "n_samples": str(self.n_samples),
            "last_updated": updated_at or datetime.now(timezone.utc).isoformat(),
            "model_biases": json.dumps(self._model_biases_payload()) if self.model_biases else "{}",
        }

        per_lead_state = self._per_lead_state_payload()
        if per_lead_state is not None:
            data["per_lead_state"] = json.dumps(per_lead_state)

        return data

    def load_serialized_state(self, data: Mapping[str, Any]) -> None:
        """Load the canonical serialized model payload into this instance."""
        coefs = self._decode_json_value(data.get("regression_coefs", "{}"), {})
        self.beta = coefs.get("beta", {})
        self.gamma = coefs.get("gamma", {})
        self.seasonal_sin = float(coefs.get("seasonal_sin", 0.0) or 0.0)
        self.seasonal_cos = float(coefs.get("seasonal_cos", 0.0) or 0.0)
        self.ridge_alpha_mode = coefs.get("ridge_alpha_mode", "walkforward")
        self.ridge_alpha_global = float(coefs.get("ridge_alpha_global", 0.0) or 0.0)
        ridge_mse_global = coefs.get("ridge_alpha_cv_mse_global")
        self.ridge_alpha_cv_mse_global = (
            float(ridge_mse_global) if ridge_mse_global is not None else None
        )
        self.ridge_alpha_best_global = float(coefs.get("ridge_alpha_best_global", 0.0) or 0.0)
        ridge_best_mse_global = coefs.get("ridge_alpha_best_cv_mse_global")
        self.ridge_alpha_best_cv_mse_global = (
            float(ridge_best_mse_global) if ridge_best_mse_global is not None else None
        )
        self.ridge_alpha_fold_count_global = int(coefs.get("ridge_alpha_fold_count_global", 0) or 0)
        self.ridge_alpha_by_lead = {
            int(k): float(v) for k, v in coefs.get("ridge_alpha_by_lead", {}).items()
        }
        self.ridge_alpha_cv_mse_by_lead = {
            int(k): float(v) for k, v in coefs.get("ridge_alpha_cv_mse_by_lead", {}).items()
        }
        self.ridge_alpha_best_by_lead = {
            int(k): float(v) for k, v in coefs.get("ridge_alpha_best_by_lead", {}).items()
        }
        self.ridge_alpha_best_cv_mse_by_lead = {
            int(k): float(v) for k, v in coefs.get("ridge_alpha_best_cv_mse_by_lead", {}).items()
        }
        self.ridge_alpha_fold_count_by_lead = {
            int(k): int(v) for k, v in coefs.get("ridge_alpha_fold_count_by_lead", {}).items()
        }
        self.ridge_alpha_selection_reason_global = coefs.get(
            "ridge_alpha_selection_reason_global", ""
        )
        self.ridge_alpha_selection_reason_by_lead = {
            int(k): str(v) for k, v in coefs.get("ridge_alpha_selection_reason_by_lead", {}).items()
        }
        admissible_global = coefs.get("ridge_alpha_admissible_mse_global")
        self.ridge_alpha_admissible_mse_global = (
            float(admissible_global) if admissible_global is not None else None
        )
        self.ridge_alpha_admissible_mse_by_lead = {
            int(k): float(v) for k, v in coefs.get("ridge_alpha_admissible_mse_by_lead", {}).items()
        }

        self.intercept = float(data.get("intercept", 0) or 0.0)
        self.residual_std = float(data.get("residual_std", 0) or 0.0)
        residual_std_by_lead = self._decode_json_value(data.get("residual_std_by_lead", "{}"), {})
        self.residual_std_by_lead = {int(k): float(v) for k, v in residual_std_by_lead.items()}

        self.delta = float(data.get("delta", self.DEFAULT_DELTA) or self.DEFAULT_DELTA)
        self.ensemble_cal_samples = int(data.get("delta_n", 0) or 0)
        delta_calibrated = str(data.get("delta_calibrated", "0")).lower()
        self.delta_calibrated = delta_calibrated in {"1", "true", "yes"}
        self.mean_spread = float(data.get("mean_spread", 0) or 0.0)
        self.n_samples = int(data.get("n_samples", 0) or 0)
        self.models_used = list(self._decode_json_value(data.get("models_used", "[]"), []))

        rolling_bias = self._decode_json_value(data.get("rolling_bias", "{}"), {})
        self.rolling_bias = {int(k): float(v) for k, v in rolling_bias.items()}
        rolling_n = self._decode_json_value(data.get("rolling_n", "{}"), {})
        self.rolling_n = {int(k): int(v) for k, v in rolling_n.items()}

        self.per_lead_models = {}
        self.per_lead_intercept = {}
        self.per_lead_beta = {}
        self.per_lead_n = {}
        self.per_lead_r2 = {}
        self.use_per_lead = False
        per_lead_raw = data.get("per_lead_state")
        if per_lead_raw:
            pls = self._decode_json_value(per_lead_raw, {})
            self.per_lead_models = {int(k): v for k, v in pls.get("models", {}).items()}
            self.per_lead_intercept = {
                int(k): float(v) for k, v in pls.get("intercept", {}).items()
            }
            self.per_lead_beta = {int(k): v for k, v in pls.get("beta", {}).items()}
            self.per_lead_n = {int(k): int(v) for k, v in pls.get("n", {}).items()}
            self.per_lead_r2 = {int(k): float(v) for k, v in pls.get("r2", {}).items()}
            self.use_per_lead = True

        self.model_biases = {}
        model_biases_raw = data.get("model_biases")
        if model_biases_raw:
            mb = self._decode_json_value(model_biases_raw, {})
            self.model_biases = {
                model_name: {int(lead_hours): float(bias) for lead_hours, bias in leads.items()}
                for model_name, leads in mb.items()
            }

        self.is_fitted = True

    @classmethod
    def from_redis_dict(
        cls,
        city: str,
        data: Mapping[str, Any],
        *,
        use_wu: bool = False,
        use_nws: bool = False,
    ) -> "BayesianTempModel":
        """Construct a model instance from the canonical Redis HASH payload."""
        model = cls(city=city, use_wu=use_wu, use_nws=use_nws)
        model.load_serialized_state(data)
        return model

    def save_state(self):
        """Persist fitted model state to calibration_state table."""
        if not self.is_fitted:
            return

        coefs = json.dumps(self._regression_coefs_payload())
        std_by_lead = json.dumps({str(k): v for k, v in self.residual_std_by_lead.items()})
        rolling_bias = json.dumps({str(k): v for k, v in self.rolling_bias.items()})
        rolling_n = json.dumps({str(k): v for k, v in self.rolling_n.items()})
        per_lead_state_payload = self._per_lead_state_payload()
        per_lead_state = json.dumps(per_lead_state_payload) if per_lead_state_payload else None
        model_biases_payload = self._model_biases_payload()
        model_biases_json = json.dumps(model_biases_payload) if model_biases_payload else None

        tier = self.detect_features()["tier"]

        conn = self._connect("trading")
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS calibration_state (
                    city TEXT PRIMARY KEY,
                    tier INTEGER NOT NULL DEFAULT 1,
                    n_samples INTEGER NOT NULL DEFAULT 0,
                    models_used TEXT,
                    intercept REAL,
                    regression_coefs TEXT,
                    residual_std REAL,
                    residual_std_by_lead TEXT,
                    delta REAL DEFAULT 0.15,
                    delta_n INTEGER DEFAULT 0,
                    delta_calibrated INTEGER DEFAULT 0,
                    mean_spread REAL DEFAULT 5.0,
                    rolling_bias TEXT,
                    rolling_n TEXT,
                    bias_direction TEXT DEFAULT 'unknown',
                    last_updated TEXT,
                    trade_enabled INTEGER DEFAULT 1,
                    per_lead_state TEXT,
                    model_biases TEXT
                )
            """)
            # Ensure new columns exist
            cols = {r[1] for r in conn.execute("PRAGMA table_info(calibration_state)").fetchall()}
            if "per_lead_state" not in cols:
                conn.execute("ALTER TABLE calibration_state ADD COLUMN per_lead_state TEXT")
            if "model_biases" not in cols:
                conn.execute("ALTER TABLE calibration_state ADD COLUMN model_biases TEXT")

            conn.execute(
                """
                INSERT OR REPLACE INTO calibration_state
                (city, tier, n_samples, models_used, intercept,
                 regression_coefs, residual_std, residual_std_by_lead,
                 delta, delta_n, delta_calibrated, mean_spread,
                 rolling_bias, rolling_n, bias_direction, last_updated,
                 per_lead_state, model_biases)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                [
                    self.city,
                    tier,
                    self.n_samples,
                    json.dumps(self.models_used),
                    self.intercept,
                    coefs,
                    self.residual_std,
                    std_by_lead,
                    self.delta,
                    self.ensemble_cal_samples,
                    1 if self.delta_calibrated else 0,
                    self.mean_spread,
                    rolling_bias,
                    rolling_n,
                    config.CITIES[self.city].get("bias_direction", "unknown"),
                    _now_et_timestamp(),
                    per_lead_state,
                    model_biases_json,
                ],
            )
            conn.commit()
            log.info(
                "Calibration state saved for %s: %d samples, δ=%.4f%s",
                self.city,
                self.n_samples,
                self.delta,
                " (per-lead)" if self.use_per_lead else "",
            )
        finally:
            conn.close()

    def load_state(self) -> bool:
        """
        Load fitted model state from calibration_state table.

        Returns True if state was loaded, False if no state exists.
        Allows predict() without re-fitting from raw data.
        """
        conn = self._connect("trading")
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM calibration_state WHERE city = ?",
                [self.city],
            ).fetchone()
        finally:
            conn.close()

        if not row:
            return False

        self.load_serialized_state(
            {
                "intercept": row["intercept"],
                "regression_coefs": row["regression_coefs"],
                "residual_std": row["residual_std"],
                "residual_std_by_lead": row["residual_std_by_lead"],
                "delta": row["delta"],
                "delta_n": row["delta_n"],
                "delta_calibrated": row["delta_calibrated"],
                "mean_spread": row["mean_spread"],
                "n_samples": row["n_samples"],
                "models_used": row["models_used"],
                "rolling_bias": row["rolling_bias"],
                "rolling_n": row["rolling_n"],
                "per_lead_state": row["per_lead_state"] if "per_lead_state" in row.keys() else None,
                "model_biases": row["model_biases"] if "model_biases" in row.keys() else None,
            }
        )
        log.info(
            "Calibration state loaded for %s: %d samples, δ=%.4f%s",
            self.city,
            self.n_samples,
            self.delta,
            " (per-lead)" if self.use_per_lead else "",
        )
        return True

    def get_bias_correction(self, lead_hours: int) -> float:
        """
        Return bias correction to apply to predictions.

        Uses rolling bias if it's significant (|bias| > threshold and
        n >= 3 samples). Minimum n lowered from 5 to 3 to match the
        adaptive 7-day short window (which may only have 3-7 samples).

        Returns correction in native units (°F or °C).
        """
        lh = self._snap_lead(lead_hours)
        rolling = self.rolling_bias.get(lh, 0.0)
        n = self.rolling_n.get(lh, 0)

        bias_threshold = 0.28 if self.is_celsius else 0.5
        if n >= 3 and abs(rolling) > bias_threshold:
            return rolling
        return 0.0

    @staticmethod
    def _snap_lead(lead_hours: int) -> int:
        """Snap arbitrary lead hours to nearest canonical lead."""
        return min(LEAD_HOURS, key=lambda lh: abs(lh - lead_hours))

    # H11: Cache staleness results to avoid hitting SQLite per predict() call.
    # Cache is per-(city, frozenset(models)) with 5-minute TTL.
    _staleness_cache: dict = {}
    _staleness_cache_ts: float = 0
    _STALENESS_CACHE_TTL_S = 300  # 5 minutes

    def check_staleness(self, forecasts: dict[str, float]) -> dict[str, float]:
        """
        Check NWP forecast freshness. Returns deweight factors per model.

        Models with no forecast in the last STALE_THRESHOLD_HOURS are deweighted.
        Returns {model_name: weight_factor} where 1.0 = fresh, <1.0 = stale.
        """
        import time

        cache_key = (self.city, frozenset(forecasts.keys()))
        now = time.monotonic()
        if (
            now - self._staleness_cache_ts < self._STALENESS_CACHE_TTL_S
            and cache_key in self._staleness_cache
        ):
            return self._staleness_cache[cache_key]

        STALE_THRESHOLD_HOURS = 12
        DEWEIGHT_FACTOR = 0.3  # Stale models contribute 30% of normal weight

        conn = self._connect("weather")
        try:
            factors = {}
            for model in forecasts:
                row = conn.execute(
                    """
                    SELECT fetch_ts FROM nwp_forecasts
                    WHERE model = ? AND city = ?
                    ORDER BY fetch_ts DESC LIMIT 1
                """,
                    [model, self.city],
                ).fetchone()

                if not row:
                    factors[model] = DEWEIGHT_FACTOR
                    log.warning("NWP staleness: %s has no forecasts for %s", model, self.city)
                    continue

                try:
                    try:
                        last_fetch = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
                    except ValueError:
                        last_fetch = datetime.fromisoformat(row[0].replace("Z", "+00:00"))
                    # Ensure both sides are UTC-aware for correct comparison
                    if last_fetch.tzinfo is None:
                        last_fetch = last_fetch.replace(tzinfo=timezone.utc)

                    age_hours = (datetime.now(timezone.utc) - last_fetch).total_seconds() / 3600
                    if age_hours > STALE_THRESHOLD_HOURS:
                        factors[model] = DEWEIGHT_FACTOR
                        log.warning(
                            "NWP staleness: %s is %.1fh old (threshold %dh) — deweighting to %.0f%%",
                            model,
                            age_hours,
                            STALE_THRESHOLD_HOURS,
                            DEWEIGHT_FACTOR * 100,
                        )
                    else:
                        factors[model] = 1.0
                except (ValueError, TypeError, OSError):
                    # Can't parse timestamp — assume fresh to avoid false positives
                    factors[model] = 1.0
            self._staleness_cache[cache_key] = factors
            self._staleness_cache_ts = now
            return factors
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Climatological prior
    # ------------------------------------------------------------------

    def climatological_prior(
        self, month: int, day: int, window_days: int = 15
    ) -> tuple[float, float]:
        """
        ERA5 climatological mean and std for a calendar date,
        using a ±window_days window across 65 years.
        """
        era5 = self._load_era5()
        if not era5:
            raise RuntimeError("No ERA5 climatology data found.")

        try:
            target_doy = datetime(2001, month, day).timetuple().tm_yday
        except ValueError:
            target_doy = datetime(2001, 2, 28).timetuple().tm_yday

        temps = []
        for date_str, temp in era5:
            dt = datetime.strptime(date_str, "%Y-%m-%d")
            doy = dt.timetuple().tm_yday
            diff = abs(doy - target_doy)
            diff = min(diff, 365 - diff)
            if diff <= window_days:
                temps.append(temp)

        if len(temps) < 10:
            raise RuntimeError(
                f"Insufficient ERA5 data near {month:02d}-{day:02d} (found {len(temps)} records)."
            )

        arr = np.array(temps)
        return float(np.mean(arr)), float(np.std(arr, ddof=1))

    # ------------------------------------------------------------------
    # Prediction
    # ------------------------------------------------------------------

    def effective_weights(self, lead_hours: int) -> dict[str, float]:
        """
        Compute effective model weight at a given lead time.

        Uses per-lead weights if a per-lead model was fitted for this lead
        (i.e., extra models like HRRR are available). Otherwise falls back
        to global interaction model: w_m(L) = β_m + γ_m × (lead_hours / 24).
        """
        lh = self._snap_lead(lead_hours)
        if self.use_per_lead and lh in self.per_lead_beta:
            return dict(self.per_lead_beta[lh])
        L = lead_hours / 24.0
        return {m: self.beta[m] + self.gamma[m] * L for m in self.models_used}

    def _debias_forecasts(self, forecasts: dict[str, float], lead_hours: int) -> dict[str, float]:
        """
        Apply pre-regression debiasing to incoming forecasts.

        Subtracts the per-model per-lead bias learned during fit(), so that
        prediction-time forecasts are on the same debiased scale as the
        training data the OLS was fit on.

        Returns a new dict with debiased values (original dict is not modified).
        """
        if not self.model_biases:
            return forecasts
        lh = self._snap_lead(lead_hours)
        debiased = dict(forecasts)
        for m in debiased:
            if m in self.model_biases and lh in self.model_biases[m]:
                debiased[m] = debiased[m] - self.model_biases[m][lh]
        return debiased

    def _regression_predict(
        self, forecasts: dict[str, float], lead_hours: int, target_date: str = "2026-04-01"
    ) -> float:
        """Apply fitted regression for specific forecasts and lead time.

        Forecasts are debiased before being fed to the regression, matching
        the debiased training data the OLS coefficients were fit on.
        """
        lh = self._snap_lead(lead_hours)

        # Debias forecasts to match training-time preprocessing
        db_forecasts = self._debias_forecasts(forecasts, lead_hours)

        # Use per-lead model if available. Optional models (KMA/HRRR/GraphCast)
        # may be missing upstream; substitute the mean of available per-lead
        # forecasts for the missing one so its coefficient term stays centered.
        # This prevents the ill-conditioned global interaction model fallback
        # (which amplified errors into ±20-40°F posteriors when KMA went 100%
        # null after Apr 8).
        if self.use_per_lead and lh in self.per_lead_beta:
            plm = self.per_lead_models[lh]
            missing = [m for m in plm if m not in db_forecasts]
            required_missing = [m for m in missing if m not in _OPTIONAL_MODELS]
            if not required_missing:
                present_vals = [db_forecasts[m] for m in plm if m in db_forecasts]
                if present_vals:
                    fill_val = sum(present_vals) / len(present_vals)
                    result = self.per_lead_intercept[lh]
                    for m in plm:
                        f = db_forecasts.get(m, fill_val)
                        result += self.per_lead_beta[lh][m] * f
                    return float(result)
            # else: fall through to global model

        # Fall back to global interaction model with seasonal terms.
        # Missing optional models are replaced with the ensemble mean of
        # available debiased forecasts. The global gamma coefficients are
        # large at L > 1, so skipping a missing model entirely would leave
        # its paired coefficient term unbalanced.
        L = lead_hours / 24.0
        present_vals = [db_forecasts[m] for m in self.models_used if m in db_forecasts]
        fill_val = sum(present_vals) / len(present_vals) if present_vals else 0.0
        result = self.intercept
        for m in self.models_used:
            f = db_forecasts.get(m, fill_val)
            result += self.beta[m] * f + self.gamma[m] * f * L
        # Seasonal correction: δ·sin(2π·doy/365) + ε·cos(2π·doy/365)
        sin_doy, cos_doy = _doy_features(target_date)
        result += self.seasonal_sin * sin_doy + self.seasonal_cos * cos_doy
        return float(result)

    def _dynamic_sigma(self, lead_hours: int, ensemble_spread: Optional[float] = None) -> float:
        """
        Compute σ, optionally scaled by ensemble spread.

        σ = σ_base(lead) × (1 + δ × spread / mean_spread)

        If ensemble_spread is None, returns σ_base (Stage 1.5 behavior).
        """
        lh = self._snap_lead(lead_hours)
        sigma_base = self.residual_std_by_lead.get(lh, self.residual_std)
        if ensemble_spread is None or self.mean_spread <= 0:
            return sigma_base
        scale = 1.0 + self.delta * (ensemble_spread / self.mean_spread)
        return sigma_base * max(scale, 0.5)  # floor at 50% of base

    def predict(
        self,
        forecasts: dict[str, float],
        target_date: str,
        lead_hours: int = 0,
        ensemble_spread: Optional[float] = None,
        buckets: Optional[list[tuple[str, float, float]]] = None,
        sigma_multiplier: float = 1.0,
    ) -> dict:
        """
        Bayesian prediction at a specific lead time.

        Args:
            forecasts: {model_name: high_f} for models in self.models_used.
            target_date: "YYYY-MM-DD".
            lead_hours: 0 (D-0), 24 (D-1), 48 (D-2), or 72 (D-3).
            ensemble_spread: Optional ensemble spread (°F). When provided,
                σ is scaled dynamically (Stage 2). When None, uses fixed
                per-lead σ (Stage 1.5 fallback).
            buckets: Optional custom bucket list.
            sigma_multiplier: Brier-optimal multiplier on posterior_std.
                Calibrates norm.cdf to bucket outcomes instead of temperature
                RMSE. 1.0 = no change (default). Set by SigmaCalibrator.

        Returns dict with posterior_mean, posterior_std, bucket_probs,
        effective_weights, and diagnostics.
        """
        if not self.is_fitted:
            raise RuntimeError("Model must be fit() before predict().")

        # Determine which models are needed for this lead.
        # _regression_predict tries per-lead first, then global.
        # We accept if EITHER path has all models present.
        lh = self._snap_lead(lead_hours)

        if self.use_per_lead and lh in self.per_lead_models:
            per_lead_missing = [m for m in self.per_lead_models[lh] if m not in forecasts]
        else:
            per_lead_missing = None  # no per-lead path

        global_missing = [m for m in self.models_used if m not in forecasts]

        has_per_lead = per_lead_missing is not None and len(per_lead_missing) == 0
        has_global = len(global_missing) == 0

        # If only optional models are missing, proceed with available models
        if not has_per_lead and not has_global:
            required_missing_pl = [m for m in (per_lead_missing or []) if m not in _OPTIONAL_MODELS]
            required_missing_gl = [m for m in global_missing if m not in _OPTIONAL_MODELS]
            if required_missing_pl and required_missing_gl:
                missing = (
                    required_missing_pl if per_lead_missing is not None else required_missing_gl
                )
                raise ValueError(f"Missing forecasts for: {missing}")
            # Optional models missing — proceed with wider sigma (handled by staleness below)
            log.debug(
                "Optional models missing: %s — proceeding with available forecasts",
                [m for m in (per_lead_missing or global_missing) if m in _OPTIONAL_MODELS],
            )

        # --- Staleness check: inflate uncertainty for stale models ---
        staleness = self.check_staleness(forecasts)
        stale_count = sum(1 for f in staleness.values() if f < 1.0)

        # --- Likelihood from lead-aware regression ---
        reg_mean = self._regression_predict(forecasts, lead_hours, target_date)
        reg_std = self._dynamic_sigma(lead_hours, ensemble_spread)

        # Inflate σ when stale models are contributing
        if stale_count > 0:
            inflation = 1.0 + 0.25 * (stale_count / max(len(staleness), 1))
            reg_std *= inflation

        # --- Stage 3: rolling bias correction ---
        bias_correction = self.get_bias_correction(lead_hours)
        reg_mean += bias_correction

        # --- Prior from ERA5 climatology ---
        dt = datetime.strptime(target_date, "%Y-%m-%d")
        clim_mean, clim_std = self.climatological_prior(dt.month, dt.day)

        # --- Bayesian conjugate update ---
        prior_prec = 1.0 / (clim_std**2)
        like_prec = 1.0 / (reg_std**2)
        post_prec = prior_prec + like_prec
        post_mean = (prior_prec * clim_mean + like_prec * reg_mean) / post_prec
        post_std = float(np.sqrt(1.0 / post_prec))

        # --- Brier-optimal sigma scaling ---
        # Multiplier calibrated to minimize Brier score on bucket outcomes.
        # Applied after Bayesian update, before norm.cdf, so that the
        # probability spread across buckets matches actual hit rates.
        raw_post_std = post_std
        if sigma_multiplier != 1.0:
            post_std = post_std * max(0.5, min(3.0, sigma_multiplier))

        # --- Bucket probabilities ---
        if buckets is None:
            buckets = DEFAULT_BUCKETS

        bucket_probs = {}
        for label, lo, hi in buckets:
            p = norm.cdf(hi, post_mean, post_std) - norm.cdf(lo, post_mean, post_std)
            bucket_probs[label] = float(p)

        eff_weights = self.effective_weights(lead_hours)

        return {
            "posterior_mean": round(float(post_mean), 2),
            "posterior_std": round(post_std, 2),
            "raw_posterior_std": round(raw_post_std, 2),
            "sigma_multiplier": round(sigma_multiplier, 2),
            "bucket_probs": bucket_probs,
            "prior": {"mean": round(clim_mean, 2), "std": round(clim_std, 2)},
            "likelihood": {"mean": round(reg_mean, 2), "std": round(reg_std, 2)},
            "effective_weights": {m: round(w, 4) for m, w in eff_weights.items()},
            "lead_hours": lead_hours,
            "intercept": round(self.intercept, 3),
            "ensemble_spread": ensemble_spread,
            "sigma_scaling": round(
                reg_std / self.residual_std_by_lead.get(lead_hours, self.residual_std), 3
            )
            if ensemble_spread
            else 1.0,
            "bias_correction": round(bias_correction, 2),
            "stale_models": stale_count,
        }

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    def evaluate(self) -> dict:
        """Leave-one-out cross-validation, overall and per-lead."""
        if self._training_data is None:
            raise RuntimeError("Model must be fit() before evaluate().")

        X = self._training_data["X"]
        y = self._training_data["y"]
        leads = self._training_data["leads"]
        n = len(y)
        errors = np.zeros(n)

        for i in range(n):
            X_train = np.delete(X, i, axis=0)
            y_train = np.delete(y, i, axis=0)
            X_aug = np.column_stack([np.ones(n - 1), X_train])
            b, *_ = np.linalg.lstsq(X_aug, y_train, rcond=None)
            x_test = np.concatenate([[1.0], X[i]])
            errors[i] = y[i] - x_test @ b

        abs_err = np.abs(errors)
        result = {
            "overall": {
                "mae": float(np.mean(abs_err)),
                "rmse": float(np.sqrt(np.mean(errors**2))),
                "max_error": float(np.max(abs_err)),
                "bias": float(np.mean(errors)),
                "n": n,
            },
            "by_lead": {},
        }

        for lh in LEAD_HOURS:
            mask = leads == lh
            if mask.sum() < 3:
                continue
            e = errors[mask]
            ae = np.abs(e)
            result["by_lead"][lh] = {
                "mae": float(np.mean(ae)),
                "rmse": float(np.sqrt(np.mean(e**2))),
                "bias": float(np.mean(e)),
                "n": int(mask.sum()),
            }

        return result

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def diagnostics(self) -> str:
        """Human-readable summary of model fit."""
        if not self.is_fitted:
            return "Model not fitted yet."

        lines = [
            "=" * 65,
            "Bayesian Temperature Model — Stage 2 Diagnostics",
            "=" * 65,
            "",
            f"Training samples:  {self.n_samples}",
            f"Models used:       {', '.join(self.models_used)}",
            "",
            "--- Regression coefficients ---",
            f"  {'':25s}  {'β (base)':>10s}  {'γ (×lead)':>10s}",
            f"  {'intercept':25s}  {self.intercept:>+10.3f}",
        ]
        for m in self.models_used:
            lines.append(f"  {m:25s}  {self.beta[m]:>+10.4f}  {self.gamma[m]:>+10.6f}")

        lines.extend(["", "--- Effective weights by lead ---"])
        header = f"  {'model':25s}" + "".join(f"  {'D-' + str(lh // 24):>6s}" for lh in LEAD_HOURS)
        lines.append(header)
        for m in self.models_used:
            vals = "".join(
                f"  {self.beta[m] + self.gamma[m] * (lh / 24):>+6.3f}" for lh in LEAD_HOURS
            )
            lines.append(f"  {m:25s}{vals}")

        lines.extend(
            [
                "",
                "--- Per-model per-lead bias (forecast − actual) ---",
            ]
        )
        header2 = f"  {'model':25s}" + "".join(f"  {'D-' + str(lh // 24):>6s}" for lh in LEAD_HOURS)
        lines.append(header2)
        for m in self.models_used:
            vals = ""
            for lh in LEAD_HOURS:
                b = self.biases[m].get(lh)
                vals += f"  {b:>+6.2f}" if b is not None else "     --"
            lines.append(f"  {m:25s}{vals}")

        # Pre-regression debiasing
        if self.model_biases:
            all_debias_models = sorted({m for m in self.model_biases if self.model_biases[m]})
            if all_debias_models:
                lines.extend(
                    [
                        "",
                        "--- Pre-regression debiasing (subtracted before OLS) ---",
                    ]
                )
                header_db = f"  {'model':25s}" + "".join(
                    f"  {'D-' + str(lh // 24):>6s}" for lh in LEAD_HOURS
                )
                lines.append(header_db)
                for m in all_debias_models:
                    vals = ""
                    for lh in LEAD_HOURS:
                        db = self.model_biases[m].get(lh)
                        vals += f"  {db:>+6.2f}" if db is not None else "     --"
                    lines.append(f"  {m:25s}{vals}")

        lines.extend(
            [
                "",
                "--- Residual std by lead ---",
            ]
        )
        for lh in LEAD_HOURS:
            s = self.residual_std_by_lead.get(lh, self.residual_std)
            lines.append(f"  D-{lh // 24}: {s:.2f} °F")
        lines.append(f"  Global: {self.residual_std:.2f} °F")

        lines.append(f"\nR²: {self.r_squared:.4f}")

        # Per-lead models
        if self.use_per_lead:
            lines.extend(["", "--- Per-lead model fitting ---"])
            for lh in LEAD_HOURS:
                if lh in self.per_lead_beta:
                    plm = self.per_lead_models[lh]
                    extra = set(plm) - set(self.models_used)
                    extra_str = f" (+{', '.join(extra)})" if extra else ""
                    lines.append(
                        f"  D-{lh // 24}: {', '.join(plm)}{extra_str}  "
                        f"n={self.per_lead_n.get(lh, '?')}  "
                        f"R²={self.per_lead_r2.get(lh, 0):.4f}"
                    )
                    weights = self.per_lead_beta[lh]
                    for m in plm:
                        lines.append(f"    {m:25s}  β={weights[m]:+.4f}")
                else:
                    lines.append(f"  D-{lh // 24}: (global model)")

        lines.extend(
            [
                "",
                "--- Stage 2: Ensemble spread → dynamic σ ---",
                f"  δ (spread scaling):  {self.delta:.4f}"
                f"  {'(calibrated)' if self.delta_calibrated else '(prior — need ≥' + str(self.MIN_ENSEMBLE_CAL_SAMPLES) + ' samples)'}",
                f"  Calibration samples: {self.ensemble_cal_samples}",
                f"  Mean spread:         {self.mean_spread:.1f} °F",
                f"  Effect: σ scales by (1 + {self.delta:.3f} × spread/{self.mean_spread:.1f})",
            ]
        )

        # Stage 3: rolling bias.
        lines.extend(
            [
                "",
                f"--- Stage 3: Rolling bias correction (adaptive, windows {dict(self._last_window_days)}) ---",
            ]
        )
        for lh in LEAD_HOURS:
            n = self.rolling_n.get(lh, 0)
            bias = self.rolling_bias.get(lh, 0.0)
            correction = self.get_bias_correction(lh)
            active = "ACTIVE" if correction != 0.0 else "inactive"
            lines.append(
                f"  D-{lh // 24}: bias={bias:+.2f}°F  n={n}  → correction={correction:+.2f}  [{active}]"
            )

        # LOO-CV.
        try:
            ev = self.evaluate()
            ov = ev["overall"]
            lines.extend(
                [
                    "",
                    "--- Leave-one-out cross-validation ---",
                    f"  Overall:  MAE={ov['mae']:.2f}  RMSE={ov['rmse']:.2f}  "
                    f"Bias={ov['bias']:+.2f}  Max={ov['max_error']:.2f}  "
                    f"n={ov['n']}",
                ]
            )
            for lh in LEAD_HOURS:
                if lh in ev["by_lead"]:
                    bl = ev["by_lead"][lh]
                    lines.append(
                        f"  D-{lh // 24}:       MAE={bl['mae']:.2f}  "
                        f"RMSE={bl['rmse']:.2f}  Bias={bl['bias']:+.2f}  "
                        f"n={bl['n']}"
                    )
        except Exception as e:
            lines.append(f"\nCross-validation failed: {e}")

        lines.extend(["", "=" * 65])
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Convenience: predict from DB
    # ------------------------------------------------------------------

    def _load_ensemble_spread(self, target_date: str) -> Optional[float]:
        """Load average ensemble spread for a target date, or None.

        Returns spread in native units (°C for international, °F for US).
        """
        if self.is_celsius:
            spread_col = "COALESCE(high_spread_c, ROUND(high_spread_f * 5.0 / 9.0, 2))"
        else:
            spread_col = "high_spread_f"

        conn = self._connect("weather")
        try:
            row = conn.execute(
                f"""
                SELECT AVG({spread_col})
                FROM ensemble_forecasts
                WHERE valid_date = ?
                  AND high_spread_f IS NOT NULL
                  AND member_count > 0
                  AND city = ?
            """,
                [target_date, self.city],
            ).fetchone()
        finally:
            conn.close()
        return row[0] if row and row[0] is not None else None

    def predict_from_db(
        self,
        target_date: str,
        lead_hours: int = 0,
        buckets: Optional[list[tuple[str, float, float]]] = None,
    ) -> dict:
        """
        Load the best available forecasts and ensemble spread for
        target_date and run predict().
        """
        # Determine which models to fetch — per-lead set if available
        lh = self._snap_lead(lead_hours)
        required = (
            self.per_lead_models.get(lh, self.models_used)
            if self.use_per_lead
            else self.models_used
        )
        # Also fetch global models as fallback
        all_needed = list(set(required) | set(self.models_used))

        conn = self._connect("weather")
        try:
            placeholders = ",".join("?" * len(all_needed))
            # Use native °C for international cities, °F for US
            if self.is_celsius:
                fc_col = "COALESCE(high_c, ROUND((high_f - 32) * 5.0 / 9.0, 2))"
            else:
                fc_col = "high_f"

            # For D-0 (lead_hours <= 12): prefer freshest forecast within a
            # reasonable lead window (0-18h). Stale lead=0 data from midnight
            # is worse than fresh lead=10 data from the morning run.
            # For D-1+: prefer closest lead match, then freshest.
            if lead_hours <= 12:
                max_lead = 18
                order_clause = "ORDER BY fetch_ts DESC, ABS(COALESCE(lead_hours, 0) - ?) ASC"
            else:
                max_lead = lead_hours + 12
                order_clause = "ORDER BY ABS(COALESCE(lead_hours, 0) - ?) ASC, fetch_ts DESC"

            rows = conn.execute(
                f"""
                WITH ranked AS (
                    SELECT model, {fc_col} AS forecast, lead_hours, fetch_ts,
                           ROW_NUMBER() OVER (
                               PARTITION BY model
                               {order_clause}
                           ) AS rn
                    FROM nwp_forecasts
                    WHERE valid_date = ?
                      AND high_f IS NOT NULL
                      AND model IN ({placeholders})
                      AND city = ?
                      AND COALESCE(lead_hours, 0) <= ?
                )
                SELECT model, forecast, lead_hours FROM ranked WHERE rn = 1
            """,
                [lead_hours, target_date] + all_needed + [self.city, max_lead],
            ).fetchall()
        finally:
            conn.close()

        forecasts = {m: h for m, h, _ in rows}

        # predict() checks both per-lead and global paths. Let it decide.
        # Only fail here if we have zero models at all.
        if not forecasts:
            raise ValueError(f"No forecasts in DB for {target_date} near lead={lead_hours}h")

        spread = self._load_ensemble_spread(target_date)
        return self.predict(forecasts, target_date, lead_hours, spread, buckets)


# ----------------------------------------------------------------------
# Intraday posterior narrowing
# ----------------------------------------------------------------------


def narrow_posterior(
    prior_probs: dict[str, float],
    bucket_bounds: list[tuple[str, float, float]],
    max_so_far: float,
    hour_local: int,
    city: str = "NYC",
    minute: int = 0,
) -> dict[str, float]:
    """
    Narrow the morning Bayesian posterior using the observed running max.

    Uses two physical facts:
    1. Daily high >= running max (hard truncation of lower buckets).
    2. P(temp still rising) decreases throughout the day (decay curve).

    Args:
        prior_probs: {bucket_label: probability} from morning model.
        bucket_bounds: [(label, lo, hi), ...] in native units (°F or °C).
        max_so_far: Running maximum observed temp in native units.
        hour_local: Current hour in the city's local timezone (0-23).
        city: City name (for climate-specific decay parameters).
        minute: Minute within the hour for sub-hour interpolation.

    Returns:
        {bucket_label: updated_probability} summing to ~1.0.
    """
    from models.decay_curve import get_decay_alpha

    alpha = get_decay_alpha(hour_local, city, minute)

    floor_label = None
    truncated = set()
    eligible = []

    for label, lo, hi in bucket_bounds:
        if hi <= max_so_far:
            # Entire bucket is below running max — impossible
            truncated.add(label)
        elif lo <= max_so_far < hi:
            # Floor bucket: contains the running max
            floor_label = label
            eligible.append(label)
        else:
            # Bucket is entirely above running max
            eligible.append(label)

    # Edge case: max_so_far above all buckets (shouldn't happen but be safe)
    if not eligible:
        # Return prior unchanged — something is off with the data
        log.warning(
            "narrow_posterior: max_so_far=%.1f above all buckets, returning prior",
            max_so_far,
        )
        return dict(prior_probs)

    # If no floor bucket found (max_so_far below all buckets), no truncation needed.
    # Just return prior scaled by alpha (early morning, everything still possible).
    if floor_label is None:
        return dict(prior_probs)

    # Z = sum of prior mass over eligible buckets
    z = sum(prior_probs.get(lbl, 0.0) for lbl in eligible)

    # Guard against Z ≈ 0 (prior assigned ~0 to all eligible buckets)
    if z < 1e-12:
        # Fall back to uniform over eligible buckets
        log.warning("narrow_posterior: Z≈0 for eligible buckets, falling back to uniform")
        n_elig = len(eligible)
        return {
            label: (1.0 / n_elig if label in eligible else 0.0) for label, _, _ in bucket_bounds
        }

    result = {}
    for label, lo, hi in bucket_bounds:
        if label in truncated:
            result[label] = 0.0
        elif label == floor_label:
            # Floor bucket: (1-α) + α · π₀(floor) / Z
            prior_mass = prior_probs.get(label, 0.0)
            result[label] = (1.0 - alpha) + alpha * prior_mass / z
        else:
            # Above floor: α · π₀(bᵢ) / Z
            prior_mass = prior_probs.get(label, 0.0)
            result[label] = alpha * prior_mass / z

    return result


# ----------------------------------------------------------------------
# CLI entry point
# ----------------------------------------------------------------------


def main():
    print("Fitting Bayesian temperature model (Stages 1.5 → 2 → 3)...\n")
    model = BayesianTempModel()
    model.fit()
    model.store_calibration()
    print(model.diagnostics())

    # Demo predictions at different lead times.
    today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    for lh in [0, 48]:
        print(f"\n--- Prediction for {today} at D-{lh // 24} (lead={lh}h) ---")
        try:
            result = model.predict_from_db(today, lead_hours=lh)
            ew = result["effective_weights"]
            weights_str = ", ".join(f"{m.split('_')[0]}={w:+.3f}" for m, w in ew.items())
            spread = result.get("ensemble_spread")
            spread_str = f"{spread:.1f}°F" if spread else "N/A"
            sigma_scale = result.get("sigma_scaling", 1.0)
            print(f"  Posterior: {result['posterior_mean']:.1f} ± {result['posterior_std']:.1f} °F")
            print(f"  Weights: [{weights_str}]")
            print(f"  Ensemble spread: {spread_str}  σ scaling: {sigma_scale:.3f}×")
            print("  Top buckets:")
            for label, prob in sorted(result["bucket_probs"].items(), key=lambda x: -x[1])[:5]:
                print(f"    {label:8s}  {prob * 100:5.1f}%")
        except (ValueError, RuntimeError) as e:
            print(f"  Skipped: {e}")

    # Show ensemble spread effect: compare tight vs wide spread
    print("\n--- Stage 2 demonstration: spread impact on σ ---")
    try:
        # Use D-2 to show the effect most clearly
        model.predict_from_db(today, lead_hours=48)
        base_std = model.residual_std_by_lead.get(48, model.residual_std)

        tight = model._dynamic_sigma(48, ensemble_spread=2.0)
        avg = model._dynamic_sigma(48, ensemble_spread=model.mean_spread)
        wide = model._dynamic_sigma(48, ensemble_spread=15.0)
        print(f"  D-2 base σ: {base_std:.2f}°F")
        print(f"  Tight spread (2°F):    σ = {tight:.2f}°F  ({tight / base_std:.2f}× base)")
        print(
            f"  Average spread ({model.mean_spread:.0f}°F):  σ = {avg:.2f}°F  "
            f"({avg / base_std:.2f}× base)"
        )
        print(f"  Wide spread (15°F):    σ = {wide:.2f}°F  ({wide / base_std:.2f}× base)")
    except Exception as e:
        print(f"  Skipped: {e}")


if __name__ == "__main__":
    main()
