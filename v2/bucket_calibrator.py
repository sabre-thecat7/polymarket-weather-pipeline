"""Per-bucket probability calibration via isotonic regression.

Calibrates OLS bucket probabilities against actual resolution data.
Instead of conformal width (one fixed number per lead), this produces
per-prediction, per-city calibrated probabilities.

Flow:
  1. OLS predicts bucket_probs via N(mean, std) CDF
  2. BucketCalibrator maps each raw prob → calibrated prob via IsotonicRegression
  3. Calibrated probs used for edge computation: edge = calibrated_prob - mkt_prob

Calibration data comes from v2_signals + wu_daily:
  - For each resolved (city, date), OLS assigned our_prob to each bucket
  - wu_daily tells us which bucket actually hit
  - (our_prob, hit) pairs → IsotonicRegression per (city, lead)

Recalibrated every 6h in the trainer loop.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np
from sklearn.isotonic import IsotonicRegression

from db_router import get_conn

log = logging.getLogger(__name__)

# Minimum calibration pairs per (city, lead) to fit isotonic regression.
# Below this, raw probs pass through unchanged.
MIN_CALIBRATION_PAIRS = 50


def _parse_short_bucket(label: str) -> tuple[float, float]:
    """Parse short bucket label into (lo, hi) boundaries.

    Short labels from v2_signals.bucket:
      US °F: "60-61" → [60, 62), "≤35" → (-inf, 36), "≥68" → [68, inf)
      INTL °C: "15°C" → [14.5, 15.5), "≤9°C" → (-inf, 10), "≥21°C" → [21, inf)

    Returns (lo, hi) in native units matching Polymarket resolution.
    """
    import re

    # "≤N" or "≤N°C"
    m = re.match(r"[≤<=](-?\d+)(°C)?$", label)
    if m:
        val = float(m.group(1))
        return -np.inf, val + 1  # "≤35" means actual ≤ 35 → [−∞, 36)

    # "≥N" or "≥N°C"
    m = re.match(r"[≥>=](-?\d+)(°C)?$", label)
    if m:
        val = float(m.group(1))
        return val, np.inf

    # "N-M" (US 2°F range)
    m = re.match(r"(-?\d+)-(-?\d+)$", label)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        return lo, hi + 1  # "60-61" → [60, 62)

    # "N°C" (INTL single degree)
    m = re.match(r"(-?\d+)°C$", label)
    if m:
        c = float(m.group(1))
        return c - 0.5, c + 0.5

    return 0.0, 0.0  # unparseable


def _actual_in_bucket(actual_temp: float, lo: float, hi: float) -> bool:
    """Check if actual temperature falls in bucket [lo, hi).

    Matches Polymarket resolution logic:
    - US 2°F buckets "60-61" → [60, 62): hit if 60 ≤ actual < 62
    - INTL 1°C "15°C" → [14.5, 15.5): hit if 14.5 ≤ actual < 15.5
    - "≤35" → (-inf, 36): hit if actual < 36
    - "≥68" → [68, inf): hit if actual ≥ 68
    """
    if math.isinf(lo) and lo < 0:
        return actual_temp < hi
    if math.isinf(hi) and hi > 0:
        return actual_temp >= lo
    return lo <= actual_temp < hi


@dataclass
class CityLeadCalibration:
    """Calibration state for one (city, lead_hours) pair."""

    city: str
    lead_hours: int
    n_pairs: int = 0
    isotonic: IsotonicRegression | None = None
    # Store the training range for clipping at predict time
    prob_min: float = 0.0
    prob_max: float = 1.0
    brier_raw: float | None = None
    brier_calibrated: float | None = None
    calibrated_at: str | None = None

    def apply(self, raw_prob: float) -> float:
        """Map raw probability → calibrated probability.

        Returns raw_prob unchanged if not calibrated.
        """
        if self.isotonic is None:
            return raw_prob
        # Clip to training range (isotonic extrapolates poorly)
        clipped = np.clip(raw_prob, self.prob_min, self.prob_max)
        calibrated = float(self.isotonic.predict([clipped])[0])
        # Ensure valid probability
        return max(0.001, min(0.999, calibrated))


class BucketCalibrator:
    """Per-city, per-lead isotonic probability calibration.

    Usage:
        cal = BucketCalibrator()
        cal.calibrate_from_db()                         # fit on historical data
        probs = cal.apply("NYC", 24, bucket_probs)      # calibrate a prediction
        cal.save_to_db()                                 # persist state
        cal.load_from_db()                               # restore on restart
    """

    def __init__(self):
        self._calibrations: dict[tuple[str, int], CityLeadCalibration] = {}

    @property
    def calibrated_cities(self) -> set[str]:
        """Cities with at least one calibrated lead."""
        return {city for city, _ in self._calibrations}

    def is_calibrated(self, city: str, lead_hours: int) -> bool:
        """Check if calibration exists for (city, lead)."""
        cal = self._calibrations.get((city, lead_hours))
        return cal is not None and cal.isotonic is not None

    def calibrate(
        self, city: str, lead_hours: int, probs: np.ndarray, hits: np.ndarray
    ) -> CityLeadCalibration:
        """Fit isotonic regression on (prob, hit) pairs for one (city, lead).

        Args:
            city: City name.
            lead_hours: Lead hours (0 or 24).
            probs: Array of predicted probabilities (0-1).
            hits: Array of binary outcomes (0 or 1).

        Returns:
            CityLeadCalibration with fitted model, or unfitted if insufficient data.
        """
        cal = CityLeadCalibration(city=city, lead_hours=lead_hours)

        if len(probs) < MIN_CALIBRATION_PAIRS:
            log.debug(
                "Calibration %s D-%d: only %d pairs (need %d), skipping",
                city,
                lead_hours // 24,
                len(probs),
                MIN_CALIBRATION_PAIRS,
            )
            self._calibrations[(city, lead_hours)] = cal
            return cal

        probs = np.asarray(probs, dtype=float)
        hits = np.asarray(hits, dtype=float)

        # Fit isotonic regression: maps prob → calibrated_prob monotonically
        iso = IsotonicRegression(y_min=0.001, y_max=0.999, out_of_bounds="clip")
        iso.fit(probs, hits)

        cal.isotonic = iso
        cal.n_pairs = len(probs)
        cal.prob_min = float(probs.min())
        cal.prob_max = float(probs.max())
        cal.calibrated_at = datetime.now(timezone.utc).isoformat()

        # Brier score comparison (lower = better)
        cal.brier_raw = float(np.mean((probs - hits) ** 2))
        calibrated_probs = iso.predict(probs)
        cal.brier_calibrated = float(np.mean((calibrated_probs - hits) ** 2))

        self._calibrations[(city, lead_hours)] = cal
        return cal

    def apply(self, city: str, lead_hours: int, bucket_probs: dict[str, float]) -> dict[str, float]:
        """Apply calibration to a full set of bucket probabilities.

        Maps each raw prob → calibrated prob, then renormalizes to sum to 1.0.
        Returns raw probs unchanged if not calibrated for this (city, lead).

        Args:
            city: City name.
            lead_hours: Lead hours.
            bucket_probs: {bucket_label: raw_probability}.

        Returns:
            {bucket_label: calibrated_probability}, normalized to sum ~1.0.
        """
        cal = self._calibrations.get((city, lead_hours))
        if cal is None or cal.isotonic is None:
            return bucket_probs

        calibrated = {}
        total = 0.0
        for label, raw_prob in bucket_probs.items():
            cp = cal.apply(raw_prob)
            calibrated[label] = cp
            total += cp

        # Renormalize to sum to 1.0
        if total > 0:
            calibrated = {k: v / total for k, v in calibrated.items()}

        return calibrated

    def calibrate_from_db(
        self, city: str | None = None, signal_source: str = "ols"
    ) -> dict[str, int]:
        """Load calibration data from v2_signals + wu_daily and fit all cities.

        For each resolved (city, date):
          - Get signal bucket probs for the given source
          - Get actual temp from wu_daily
          - Determine which bucket was hit
          - Build (our_prob, hit) pairs
          - Fit IsotonicRegression per (city, lead)

        Args:
            city: Optional city to calibrate. If None, calibrates all cities.
            signal_source: "ols" or "xgb" — which model's signals to calibrate.
                           OLS and XGB produce structurally different bucket probs
                           and MUST be calibrated separately.

        Returns:
            {city: n_pairs_calibrated} summary.
        """
        conn = None
        try:
            # TODO(phase3): split to separate tier connections — v2_signals is trading, wu_daily is weather
            conn = get_conn("trading")

            city_filter = ""
            params: list = []
            if city:
                city_filter = "AND s.city = ?"
                params = [city]

            # Source-specific variant filter
            if signal_source == "xgb":
                source_filter = (
                    "s.signal_source = 'xgb' AND (s.variant = 'xgb_base' OR s.variant IS NULL)"
                )
            else:
                source_filter = (
                    "s.signal_source = 'ols' AND (s.variant IS NULL OR s.variant = 'ols_base')"
                )

            # Load signals with actual temps for the given source
            # TODO(phase3): v2_signals JOIN wu_daily spans trading + weather tiers
            rows = conn.execute(
                f"""
                SELECT s.city, s.market_date, s.lead_hours, s.bucket, s.our_prob,
                       w.max_temp, w.units
                FROM v2_signals s
                JOIN wu_daily w ON w.city = s.city AND w.date = s.market_date
                WHERE {source_filter}
                AND s.our_prob IS NOT NULL
                AND s.market_date <= date('now', '-1 day')
                AND s.posterior_mean BETWEEN -30 AND 130
                {city_filter}
                ORDER BY s.city, s.lead_hours, s.market_date
                """,
                params,
            ).fetchall()

            if not rows:
                log.warning("BucketCalibrator[%s]: no calibration data found", signal_source)
                return {}

            # Group by (city, lead_hours)
            pairs_by_key: dict[tuple[str, int], tuple[list[float], list[float]]] = {}

            for row_city, mdate, lead_h, bucket_label, our_prob, actual_temp, units in rows:
                if actual_temp is None or our_prob is None:
                    continue

                key = (row_city, lead_h)
                if key not in pairs_by_key:
                    pairs_by_key[key] = ([], [])

                # Parse short bucket label (v2_signals stores short labels)
                lo, hi = _parse_short_bucket(bucket_label)
                if lo == 0 and hi == 0:
                    continue  # Failed to parse

                # Determine if actual temp hit this bucket
                hit = 1.0 if _actual_in_bucket(actual_temp, lo, hi) else 0.0

                pairs_by_key[key][0].append(our_prob)
                pairs_by_key[key][1].append(hit)

            # Fit calibration for each (city, lead)
            summary = {}
            total_calibrated = 0
            for (cal_city, lead_h), (probs_list, hits_list) in pairs_by_key.items():
                probs_arr = np.array(probs_list)
                hits_arr = np.array(hits_list)

                cal = self.calibrate(cal_city, lead_h, probs_arr, hits_arr)

                if cal.isotonic is not None:
                    total_calibrated += 1
                    brier_reduction = (
                        (cal.brier_raw - cal.brier_calibrated) / cal.brier_raw * 100
                        if cal.brier_raw and cal.brier_raw > 0
                        else 0
                    )
                    log.info(
                        "Calibrated %s D-%d: %d pairs, Brier %.4f→%.4f (%.1f%% reduction)",
                        cal_city,
                        lead_h // 24,
                        cal.n_pairs,
                        cal.brier_raw,
                        cal.brier_calibrated,
                        brier_reduction,
                    )

                summary[cal_city] = summary.get(cal_city, 0) + len(probs_list)

            log.info(
                "BucketCalibrator[%s]: %d (city, lead) pairs calibrated from %d total data points",
                signal_source,
                total_calibrated,
                sum(len(p) for p, _ in pairs_by_key.values()),
            )
            return summary

        except Exception:
            log.exception("BucketCalibrator: calibrate_from_db failed")
            return {}
        finally:
            if conn:
                conn.close()

    def save_to_db(self, signal_source: str = "ols") -> int:
        """Persist calibration state to SQLite.

        Args:
            signal_source: "ols" or "xgb" — stored in DB to separate calibrations.

        Returns number of calibrations saved.
        """
        conn = None
        try:
            conn = get_conn("trading")
            # New schema with signal_source in PK for OLS/XGB separation
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bucket_calibration_state (
                    city TEXT NOT NULL,
                    lead_hours INTEGER NOT NULL,
                    signal_source TEXT NOT NULL DEFAULT 'ols',
                    n_pairs INTEGER,
                    prob_min REAL,
                    prob_max REAL,
                    brier_raw REAL,
                    brier_calibrated REAL,
                    calibrated_at TEXT,
                    isotonic_json TEXT,
                    PRIMARY KEY (city, lead_hours, signal_source)
                )
            """)
            # Migrate old rows without signal_source column
            try:
                conn.execute(
                    "ALTER TABLE bucket_calibration_state ADD COLUMN signal_source TEXT NOT NULL DEFAULT 'ols'"
                )
                log.info("BucketCalibrator: migrated DB schema — added signal_source column")
            except Exception:
                pass  # Column already exists

            saved = 0
            for (city, lead_h), cal in self._calibrations.items():
                if cal.isotonic is None:
                    continue

                # Serialize isotonic regression as JSON (X_, y_ arrays)
                iso_state = {
                    "X_thresholds": cal.isotonic.X_thresholds_.tolist(),
                    "y_thresholds": cal.isotonic.y_thresholds_.tolist(),
                    "X_min": float(cal.isotonic.X_min_),
                    "X_max": float(cal.isotonic.X_max_),
                    "y_min": float(cal.isotonic.y_min),
                    "y_max": float(cal.isotonic.y_max),
                    "increasing": bool(cal.isotonic.increasing_),
                }

                conn.execute(
                    """INSERT OR REPLACE INTO bucket_calibration_state
                       (city, lead_hours, signal_source, n_pairs, prob_min, prob_max,
                        brier_raw, brier_calibrated, calibrated_at, isotonic_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        city,
                        lead_h,
                        signal_source,
                        cal.n_pairs,
                        cal.prob_min,
                        cal.prob_max,
                        cal.brier_raw,
                        cal.brier_calibrated,
                        cal.calibrated_at,
                        json.dumps(iso_state),
                    ),
                )
                saved += 1

            conn.commit()
            log.info("BucketCalibrator: saved %d calibrations to DB", saved)
            return saved
        except Exception:
            log.exception("BucketCalibrator: save_to_db failed")
            return 0
        finally:
            if conn:
                conn.close()

    def load_from_db(self, signal_source: str = "ols") -> int:
        """Restore calibration state from SQLite.

        Args:
            signal_source: "ols" or "xgb" — load only calibrations for this source.

        Returns number of calibrations loaded.
        """
        conn = None
        try:
            conn = get_conn("trading")

            # Check if table exists
            exists = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='bucket_calibration_state'"
            ).fetchone()[0]
            if not exists:
                log.debug("BucketCalibrator: no calibration table yet")
                return 0

            # Check if signal_source column exists (backward compat)
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(bucket_calibration_state)").fetchall()
            }
            if "signal_source" in cols:
                source_filter = "AND (signal_source = ? OR signal_source IS NULL)"
                params: list = [signal_source]
            else:
                source_filter = ""
                params = []

            rows = conn.execute(
                f"""SELECT city, lead_hours, n_pairs, prob_min, prob_max,
                          brier_raw, brier_calibrated, calibrated_at, isotonic_json
                   FROM bucket_calibration_state
                   WHERE isotonic_json IS NOT NULL {source_filter}""",
                params,
            ).fetchall()

            loaded = 0
            for (
                city,
                lead_h,
                n_pairs,
                prob_min,
                prob_max,
                brier_raw,
                brier_cal,
                cal_at,
                iso_json,
            ) in rows:
                try:
                    state = json.loads(iso_json)

                    # Reconstruct IsotonicRegression by re-fitting on saved thresholds.
                    # Can't set attributes directly — sklearn needs fit() to build
                    # the internal interpolation function (f_).
                    X_thresh = np.array(state["X_thresholds"])
                    y_thresh = np.array(state["y_thresholds"])
                    iso = IsotonicRegression(
                        y_min=state.get("y_min", 0.001),
                        y_max=state.get("y_max", 0.999),
                        out_of_bounds="clip",
                    )
                    iso.fit(X_thresh, y_thresh)

                    cal = CityLeadCalibration(
                        city=city,
                        lead_hours=lead_h,
                        n_pairs=n_pairs,
                        isotonic=iso,
                        prob_min=prob_min,
                        prob_max=prob_max,
                        brier_raw=brier_raw,
                        brier_calibrated=brier_cal,
                        calibrated_at=cal_at,
                    )
                    self._calibrations[(city, lead_h)] = cal
                    loaded += 1
                except Exception:
                    log.warning("Failed to load calibration for %s D-%d", city, lead_h // 24)

            log.info("BucketCalibrator: loaded %d calibrations from DB", loaded)
            return loaded
        except Exception:
            log.exception("BucketCalibrator: load_from_db failed")
            return 0
        finally:
            if conn:
                conn.close()

    def reliability_data(self, city: str | None = None, n_bins: int = 10) -> list[dict]:
        """Produce reliability diagram data for validation.

        Returns list of {bin_center, raw_prob, hit_rate, count} dicts.
        """
        conn = None
        try:
            # TODO(phase3): split to separate tier connections — v2_signals is trading, wu_daily is weather
            conn = get_conn("trading")

            city_filter = "AND s.city = ?" if city else ""
            params = [city] if city else []

            # TODO(phase3): v2_signals JOIN wu_daily spans trading + weather tiers
            rows = conn.execute(
                f"""
                SELECT s.city, s.bucket, s.our_prob, w.max_temp
                FROM v2_signals s
                JOIN wu_daily w ON w.city = s.city AND w.date = s.market_date
                WHERE s.signal_source = 'ols'
                AND (s.variant IS NULL OR s.variant = 'ols_base')
                AND s.our_prob IS NOT NULL
                AND s.posterior_mean BETWEEN -30 AND 130
                {city_filter}
                """,
                params,
            ).fetchall()

            probs = []
            hits = []
            for _, bucket, our_prob, actual in rows:
                if actual is None:
                    continue
                try:
                    lo, hi = _parse_short_bucket(bucket)
                    if lo == 0 and hi == 0:
                        continue
                    hit = 1.0 if _actual_in_bucket(actual, lo, hi) else 0.0
                    probs.append(our_prob)
                    hits.append(hit)
                except Exception:
                    continue

            if not probs:
                return []

            probs_arr = np.array(probs)
            hits_arr = np.array(hits)

            # Bin by predicted probability
            bins = np.linspace(0, 1, n_bins + 1)
            result = []
            for i in range(n_bins):
                mask = (probs_arr >= bins[i]) & (probs_arr < bins[i + 1])
                if mask.sum() == 0:
                    continue
                result.append(
                    {
                        "bin_lo": float(bins[i]),
                        "bin_hi": float(bins[i + 1]),
                        "bin_center": float((bins[i] + bins[i + 1]) / 2),
                        "mean_predicted": float(probs_arr[mask].mean()),
                        "actual_hit_rate": float(hits_arr[mask].mean()),
                        "count": int(mask.sum()),
                    }
                )
            return result
        except Exception:
            log.exception("BucketCalibrator: reliability_data failed")
            return []
        finally:
            if conn:
                conn.close()
