"""Per-bucket probability calibration via isotonic regression + Brier-optimal sigma.

Two calibration layers, both targeting bucket probability accuracy:

Layer 1 — SigmaCalibrator (pre-norm.cdf):
  Finds a per-(city, lead, source) multiplier on sigma so that
  norm.cdf(hi, mean, sigma*mult) - norm.cdf(lo, mean, sigma*mult)
  produces bucket probs with minimal Brier score against actual outcomes.
  Fixes the root cause: sigma calibrated to temperature RMSE, not bucket hits.

Layer 2 — BucketCalibrator (post-norm.cdf):
  IsotonicRegression maps raw bucket probs → calibrated probs.
  Captures residual miscalibration that a single multiplier can't fix.

Both layers calibrate from v2_signals + wu_daily.
Recalibrated every 6h in the trainer loop.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np
from scipy.stats import norm
from sklearn.isotonic import IsotonicRegression

from db_router import get_conn
from split_db_reads import load_wu_city_actuals
from v2 import config as v2cfg

log = logging.getLogger(__name__)

# Minimum calibration pairs per (city, lead) to fit isotonic regression.
# Below this, raw probs pass through unchanged.
MIN_CALIBRATION_PAIRS = 50

_BUCKET_CALIBRATION_PK = ("city", "lead_hours", "signal_source", "side")


def _prune_city_lead_rows(conn, table_name: str, where_sql: str, where_params: list, keys: list[tuple[str, int]]) -> None:
    """Delete stale (city, lead) rows for one calibration lane/source."""
    if keys:
        placeholders = ", ".join(["(?, ?)"] * len(keys))
        params = [*where_params]
        for city, lead_h in keys:
            params.extend([city, lead_h])
        conn.execute(
            f"""DELETE FROM {table_name}
                   WHERE {where_sql}
                     AND (city, lead_hours) NOT IN ({placeholders})""",
            params,
        )
        return

    conn.execute(f"DELETE FROM {table_name} WHERE {where_sql}", where_params)


def _bucket_calibration_table_sql(table_name: str = "bucket_calibration_state") -> str:
    return f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            city TEXT NOT NULL,
            lead_hours INTEGER NOT NULL,
            signal_source TEXT NOT NULL DEFAULT 'ols',
            side TEXT NOT NULL DEFAULT 'all',
            n_pairs INTEGER,
            prob_min REAL,
            prob_max REAL,
            brier_raw REAL,
            brier_calibrated REAL,
            calibrated_at TEXT,
            isotonic_json TEXT,
            PRIMARY KEY (city, lead_hours, signal_source, side)
        )
    """


def _ensure_bucket_calibration_table(conn) -> None:
    exists = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='bucket_calibration_state'"
    ).fetchone()[0]
    if not exists:
        conn.execute(_bucket_calibration_table_sql())
        return

    cols = conn.execute("PRAGMA table_info(bucket_calibration_state)").fetchall()
    col_names = {row[1] for row in cols}
    pk_cols = tuple(row[1] for row in sorted(cols, key=lambda row: row[5]) if row[5] > 0)
    missing_cols = sorted({"signal_source", "side"} - col_names)

    if pk_cols == _BUCKET_CALIBRATION_PK and not missing_cols:
        return

    row_count = conn.execute("SELECT COUNT(*) FROM bucket_calibration_state").fetchone()[0]
    log.warning(
        "BucketCalibrator: migrating bucket_calibration_state schema "
        "(pk=%s missing=%s rows=%d)",
        pk_cols,
        missing_cols,
        row_count,
    )

    conn.execute("DROP TABLE IF EXISTS bucket_calibration_state_new")
    conn.execute(_bucket_calibration_table_sql("bucket_calibration_state_new"))

    signal_source_expr = "COALESCE(signal_source, 'ols')" if "signal_source" in col_names else "'ols'"
    side_expr = "COALESCE(side, 'all')" if "side" in col_names else "'all'"
    conn.execute(
        f"""
        INSERT OR REPLACE INTO bucket_calibration_state_new
            (city, lead_hours, signal_source, side, n_pairs, prob_min, prob_max,
             brier_raw, brier_calibrated, calibrated_at, isotonic_json)
        SELECT city,
               lead_hours,
               {signal_source_expr},
               {side_expr},
               n_pairs,
               prob_min,
               prob_max,
               brier_raw,
               brier_calibrated,
               calibrated_at,
               isotonic_json
        FROM bucket_calibration_state
        """
    )
    conn.execute("DROP TABLE bucket_calibration_state")
    conn.execute(
        "ALTER TABLE bucket_calibration_state_new RENAME TO bucket_calibration_state"
    )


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


def _reconstruct_bucket_prob(
    posterior_mean: float, posterior_std: float, lo: float, hi: float
) -> float:
    """Rebuild the raw bucket probability surface runtime feeds into isotonic."""
    safe_std = max(float(posterior_std), 0.1)
    prob = float(norm.cdf(hi, posterior_mean, safe_std) - norm.cdf(lo, posterior_mean, safe_std))
    return float(np.clip(prob, 0.001, 0.999))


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

        # Guard: reject calibration if it makes Brier worse (strict >)
        if cal.brier_calibrated > cal.brier_raw:
            log.warning(
                "Calibration rejected for %s D-%d: Brier worsened (%.4f → %.4f, N=%d)",
                city,
                lead_hours // 24,
                cal.brier_raw,
                cal.brier_calibrated,
                cal.n_pairs,
            )
            cal.isotonic = None

        self._calibrations[(city, lead_hours)] = cal
        return cal

    def apply(self, city: str, lead_hours: int, bucket_probs: dict[str, float]) -> dict[str, float]:
        """Apply calibration to a full set of bucket probabilities.

        Maps each raw prob → calibrated prob, then renormalizes to sum to 1.0.
        Returns raw probs unchanged if not calibrated or if calibration is degenerate.

        Degeneracy detection: if max/min ratio of calibrated values < 3.0, the
        isotonic has flattened the distribution (all outputs near-identical). This
        happens when training data shows all buckets have similar hit rates, making
        the calibrator destroy the model's discriminative signal. In this case,
        raw (sigma-calibrated) probabilities are more informative.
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

        # Guard: detect degenerate (flat) calibration
        cal_values = list(calibrated.values())
        if len(cal_values) >= 2:
            min_val = min(cal_values)
            max_val = max(cal_values)
            ratio = max_val / max(min_val, 1e-9)
            if ratio < 3.0:
                log.warning(
                    "Degenerate calibration for %s D-%d: max/min ratio %.1f < 3.0, "
                    "using raw probs (max_cal=%.4f, min_cal=%.4f)",
                    city,
                    lead_hours // 24,
                    ratio,
                    max_val,
                    min_val,
                )
                return bucket_probs

        # Renormalize to sum to 1.0
        if total > 0:
            calibrated = {k: v / total for k, v in calibrated.items()}

        return calibrated

    def calibrate_from_db(
        self, city: str | None = None, signal_source: str = "ols", side: str | None = None
    ) -> dict[str, int]:
        """Load calibration data from v2_signals + wu_daily and fit all cities.

        For each resolved (city, date):
                    - Reconstruct the raw bucket prob surface for the given source
                        from stored posterior_mean/posterior_std
          - Get actual temp from wu_daily
          - Determine which bucket was hit
                    - Build (raw_prob, hit) pairs
          - Fit IsotonicRegression per (city, lead)

        Args:
            city: Optional city to calibrate. If None, calibrates all cities.
            signal_source: "ols" or "xgb" — which model's signals to calibrate.
                           OLS and XGB produce structurally different bucket probs
                           and MUST be calibrated separately.
            side: Optional "NO" or "YES" — train isotonic on one side only.
                  NO side is monotone (isotonic fits well).
                  YES side is non-monotone below 10% (use pooled fallback).
                  None = pooled (both sides, backward-compatible default).

        Returns:
            {city: n_pairs_calibrated} summary.
        """
        conn = None
        try:
            conn = get_conn("trading")

            if city is None:
                self._calibrations.clear()
            else:
                stale_keys = [key for key in self._calibrations if key[0] == city]
                for key in stale_keys:
                    self._calibrations.pop(key, None)

            city_filter = ""
            side_filter = ""
            params: list = [v2cfg.DRY_EPOCH_DATE]
            if city:
                city_filter = "AND s.city = ?"
                params.append(city)
            if side:
                side_filter = "AND s.side = ?"
                params.append(side)

            # Source-specific variant filter
            if signal_source == "xgb":
                source_filter = (
                    "s.signal_source = 'xgb' AND (s.variant = 'xgb_base' OR s.variant IS NULL)"
                )
            else:
                source_filter = (
                    "s.signal_source = 'ols' AND (s.variant IS NULL OR s.variant = 'ols_base')"
                )

            signal_rows = conn.execute(
                f"""
                SELECT s.city, s.market_date, s.lead_hours, s.bucket,
                       s.posterior_mean, s.posterior_std
                FROM v2_signals s
                WHERE {source_filter}
                AND s.our_prob IS NOT NULL
                AND s.posterior_mean IS NOT NULL
                AND s.posterior_std IS NOT NULL
                AND s.posterior_std > 0
                AND s.market_date >= ?
                AND s.market_date <= date('now', '-1 day')
                AND s.posterior_mean BETWEEN -30 AND 130
                {city_filter}
                {side_filter}
                ORDER BY s.city, s.lead_hours, s.market_date
                """,
                params,
            ).fetchall()

            actuals = load_wu_city_actuals(
                ((row[0], row[1]) for row in signal_rows), include_units=True
            )
            rows = [
                (
                    row[0],
                    row[1],
                    row[2],
                    row[3],
                    row[4],
                    row[5],
                    actuals[(row[0], row[1])]["temp"],
                )
                for row in signal_rows
                if (row[0], row[1]) in actuals
            ]

            if not rows:
                log.warning("BucketCalibrator[%s]: no calibration data found", signal_source)
                return {}

            # Group by (city, lead_hours)
            pairs_by_key: dict[tuple[str, int], tuple[list[float], list[float]]] = {}
            _warned_labels: set[str] = set()

            for (
                row_city,
                _mdate,
                lead_h,
                bucket_label,
                posterior_mean,
                posterior_std,
                actual_temp,
            ) in rows:
                if actual_temp is None:
                    continue

                key = (row_city, lead_h)
                if key not in pairs_by_key:
                    pairs_by_key[key] = ([], [])

                # Parse short bucket label (v2_signals stores short labels)
                lo, hi = _parse_short_bucket(bucket_label)
                if lo == 0 and hi == 0:
                    if bucket_label not in _warned_labels:
                        log.warning("Skipping unparseable bucket label: %s", bucket_label)
                        _warned_labels.add(bucket_label)
                    continue  # Failed to parse

                # Determine if actual temp hit this bucket
                hit = 1.0 if _actual_in_bucket(actual_temp, lo, hi) else 0.0
                raw_prob = _reconstruct_bucket_prob(posterior_mean, posterior_std, lo, hi)

                pairs_by_key[key][0].append(raw_prob)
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

    def save_to_db(self, signal_source: str = "ols", side: str | None = None) -> int:
        """Persist calibration state to SQLite.

        Args:
            signal_source: "ols" or "xgb" — stored in DB to separate calibrations.
            side: "NO", "YES", or None (pooled). Stored in DB for per-side calibrations.

        Returns number of calibrations saved.
        """
        conn = None
        try:
            conn = get_conn("trading")
            _ensure_bucket_calibration_table(conn)

            side_val = side or "all"
            rows_to_save = []
            current_keys = []
            for (city, lead_h), cal in self._calibrations.items():
                if cal.isotonic is None:
                    continue
                rows_to_save.append((city, lead_h, cal))
                current_keys.append((city, lead_h))

            _prune_city_lead_rows(
                conn,
                "bucket_calibration_state",
                "signal_source = ? AND COALESCE(side, 'all') = ?",
                [signal_source, side_val],
                current_keys,
            )

            saved = 0
            for city, lead_h, cal in rows_to_save:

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
                       (city, lead_hours, signal_source, side, n_pairs, prob_min, prob_max,
                        brier_raw, brier_calibrated, calibrated_at, isotonic_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        city,
                        lead_h,
                        signal_source,
                        side_val,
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

    def load_from_db(self, signal_source: str = "ols", side: str = "all") -> int:
        """Restore one side's calibration state from SQLite.

        Args:
            signal_source: "ols" or "xgb" — load only calibrations for this source.
            side: Calibration lane to load. Live runtime should keep using pooled
                  `all` rows until apply semantics become side-aware.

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

            _ensure_bucket_calibration_table(conn)
            self._calibrations.clear()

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

            selected_side = side or "all"
            rows = conn.execute(
                f"""SELECT city, lead_hours, n_pairs, prob_min, prob_max,
                          brier_raw, brier_calibrated, calibrated_at, isotonic_json
                   FROM bucket_calibration_state
                   WHERE isotonic_json IS NOT NULL {source_filter}
                     AND COALESCE(side, 'all') = ?""",
                [*params, selected_side],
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

            log.info(
                "BucketCalibrator[%s/%s]: loaded %d calibrations from DB",
                signal_source,
                selected_side,
                loaded,
            )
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
                        log.warning("Skipping unparseable bucket label: %s", bucket)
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


# ---------------------------------------------------------------------------
# Layer 1: Brier-Optimal Sigma Calibration
# ---------------------------------------------------------------------------

# Multiplier candidates to scan.  1.0 = current (uncalibrated).
SIGMA_MULTIPLIERS = [0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.5, 1.8, 2.0]

# Minimum resolved (city, date) pairs to calibrate sigma for a (city, lead).
MIN_SIGMA_PAIRS = 30


@dataclass
class SigmaCal:
    """Optimal sigma multiplier for one (city, lead_hours, signal_source)."""

    city: str
    lead_hours: int
    signal_source: str
    multiplier: float = 1.0
    brier_at_1x: float | None = None
    brier_optimal: float | None = None
    n_pairs: int = 0
    calibrated_at: str | None = None


class SigmaCalibrator:
    """Find Brier-optimal sigma multipliers per (city, lead, source).

    For each candidate multiplier, recomputes bucket probs from stored
    posterior_mean and posterior_std via norm.cdf, scores against actual
    bucket outcomes (Brier), and picks the multiplier with lowest Brier.

    The multiplier is applied in _dynamic_sigma() at predict time:
        sigma = sigma_base * ensemble_scale * brier_multiplier
    """

    def __init__(self) -> None:
        self._calibrations: dict[tuple[str, int, str], SigmaCal] = {}

    def get_multiplier(self, city: str, lead_hours: int, signal_source: str = "ols") -> float:
        """Return stored multiplier, or 1.0 if not calibrated."""
        cal = self._calibrations.get((city, lead_hours, signal_source))
        if cal is None:
            return 1.0
        # Clamp to safe range
        return max(0.5, min(3.0, cal.multiplier))

    def calibrate_from_db(self, signal_source: str = "ols") -> dict[str, float]:
        """Scan multipliers on historical data, find Brier-optimal per (city, lead).

        Reads v2_signals (posterior_mean, posterior_std, bucket, market_date)
        joined with wu_daily (actual temp) for resolved dates.

        For each (city, lead), tries every candidate multiplier:
          1. Recompute post_std = posterior_std * mult / current_mult
             (posterior_std in DB already includes Bayesian update, so we
              scale proportionally — doubling sigma_base doubles post_std
              approximately, exact when prior_prec << like_prec)
          2. Recompute bucket_prob = norm.cdf(hi, posterior_mean, new_post_std)
                                   - norm.cdf(lo, posterior_mean, new_post_std)
          3. Brier = mean((bucket_prob - hit)^2)
          4. Pick mult with lowest Brier.

        Returns {city: optimal_multiplier} summary.
        """
        conn = None
        try:
            conn = get_conn("trading")
            params = [v2cfg.DRY_EPOCH_DATE]

            stale_keys = [key for key in self._calibrations if key[2] == signal_source]
            for key in stale_keys:
                self._calibrations.pop(key, None)

            if signal_source == "xgb":
                source_filter = (
                    "s.signal_source = 'xgb' AND (s.variant = 'xgb_base' OR s.variant IS NULL)"
                )
            else:
                source_filter = (
                    "s.signal_source = 'ols' AND (s.variant IS NULL OR s.variant = 'ols_base')"
                )

            signal_rows = conn.execute(
                f"""
                SELECT s.city, s.market_date, s.lead_hours, s.bucket,
                      s.posterior_mean, s.posterior_std, s.our_prob
                FROM v2_signals s
                WHERE {source_filter}
                AND s.posterior_mean IS NOT NULL
                AND s.posterior_std IS NOT NULL
                AND s.posterior_std > 0
                AND s.our_prob IS NOT NULL
                AND s.market_date >= ?
                AND s.market_date <= date('now', '-1 day')
                AND s.posterior_mean BETWEEN -30 AND 130
                ORDER BY s.city, s.lead_hours, s.market_date
                """,
                params,
            ).fetchall()

            actuals = load_wu_city_actuals(
                ((row[0], row[1]) for row in signal_rows), include_units=True
            )
            rows = [
                (
                    row[0],
                    row[1],
                    row[2],
                    row[3],
                    row[4],
                    row[5],
                    row[6],
                    actuals[(row[0], row[1])]["temp"],
                    actuals[(row[0], row[1])].get("units"),
                )
                for row in signal_rows
                if (row[0], row[1]) in actuals
            ]

            if not rows:
                log.warning("SigmaCalibrator[%s]: no data found", signal_source)
                return {}

            # Group by (city, lead_hours)
            groups: dict[
                tuple[str, int],
                list[tuple[float, float, str, float]],
            ] = {}
            for (
                city,
                _mdate,
                lead_h,
                bucket_label,
                post_mean,
                post_std,
                _our_prob,
                actual_temp,
                _units,
            ) in rows:
                if actual_temp is None:
                    continue
                key = (city, lead_h)
                if key not in groups:
                    groups[key] = []

                lo, hi = _parse_short_bucket(bucket_label)
                if lo == 0.0 and hi == 0.0:
                    log.warning("Skipping unparseable bucket label: %s", bucket_label)
                    continue

                hit = 1.0 if _actual_in_bucket(actual_temp, lo, hi) else 0.0
                groups[key].append((post_mean, post_std, lo, hi, hit))

            summary: dict[str, float] = {}
            total_calibrated = 0

            for (city, lead_h), data in groups.items():
                if len(data) < MIN_SIGMA_PAIRS:
                    log.debug(
                        "SigmaCalibrator %s D-%d: %d pairs (need %d), skipping",
                        city,
                        lead_h // 24,
                        len(data),
                        MIN_SIGMA_PAIRS,
                    )
                    continue

                means = np.array([d[0] for d in data])
                stds = np.array([d[1] for d in data])
                los = np.array([d[2] for d in data])
                his = np.array([d[3] for d in data])
                hits = np.array([d[4] for d in data])

                best_mult = 1.0
                best_brier = float("inf")
                brier_1x = None

                for mult in SIGMA_MULTIPLIERS:
                    # Scale posterior_std proportionally
                    scaled_stds = stds * mult
                    # Guard against zero/negative std
                    scaled_stds = np.maximum(scaled_stds, 0.1)

                    # Recompute bucket probs at this sigma
                    probs = norm.cdf(his, means, scaled_stds) - norm.cdf(los, means, scaled_stds)
                    probs = np.clip(probs, 0.001, 0.999)

                    brier = float(np.mean((probs - hits) ** 2))

                    if mult == 1.0:
                        brier_1x = brier
                    if brier < best_brier:
                        best_brier = brier
                        best_mult = mult

                cal = SigmaCal(
                    city=city,
                    lead_hours=lead_h,
                    signal_source=signal_source,
                    multiplier=best_mult,
                    brier_at_1x=brier_1x,
                    brier_optimal=best_brier,
                    n_pairs=len(data),
                    calibrated_at=datetime.now(timezone.utc).isoformat(),
                )
                self._calibrations[(city, lead_h, signal_source)] = cal
                total_calibrated += 1

                improvement = (
                    (brier_1x - best_brier) / brier_1x * 100 if brier_1x and brier_1x > 0 else 0
                )
                if best_mult != 1.0:
                    log.info(
                        "SigmaCalibrator %s D-%d [%s]: mult=%.1f, "
                        "Brier %.4f→%.4f (%.1f%% improvement), n=%d",
                        city,
                        lead_h // 24,
                        signal_source,
                        best_mult,
                        brier_1x,
                        best_brier,
                        improvement,
                        len(data),
                    )

                summary[city] = best_mult

            log.info(
                "SigmaCalibrator[%s]: calibrated %d (city, lead) pairs",
                signal_source,
                total_calibrated,
            )
            return summary

        except Exception:
            log.exception("SigmaCalibrator: calibrate_from_db failed")
            return {}
        finally:
            if conn:
                conn.close()

    def save_to_db(self, signal_source: str = "ols") -> int:
        """Persist sigma calibration state to SQLite."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sigma_calibration_state (
                    city TEXT NOT NULL,
                    lead_hours INTEGER NOT NULL,
                    signal_source TEXT NOT NULL DEFAULT 'ols',
                    multiplier REAL NOT NULL DEFAULT 1.0,
                    brier_at_1x REAL,
                    brier_optimal REAL,
                    n_pairs INTEGER,
                    calibrated_at TEXT,
                    PRIMARY KEY (city, lead_hours, signal_source)
                )
            """)

            rows_to_save = []
            current_keys = []
            for (city, lead_h, src), cal in self._calibrations.items():
                if src != signal_source:
                    continue
                rows_to_save.append((city, lead_h, cal))
                current_keys.append((city, lead_h))

            _prune_city_lead_rows(
                conn,
                "sigma_calibration_state",
                "signal_source = ?",
                [signal_source],
                current_keys,
            )

            saved = 0
            for city, lead_h, cal in rows_to_save:
                conn.execute(
                    """INSERT OR REPLACE INTO sigma_calibration_state
                       (city, lead_hours, signal_source, multiplier,
                        brier_at_1x, brier_optimal, n_pairs, calibrated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        city,
                        lead_h,
                        signal_source,
                        cal.multiplier,
                        cal.brier_at_1x,
                        cal.brier_optimal,
                        cal.n_pairs,
                        cal.calibrated_at,
                    ),
                )
                saved += 1

            conn.commit()
            log.info(
                "SigmaCalibrator[%s]: saved %d calibrations to DB",
                signal_source,
                saved,
            )
            return saved
        except Exception:
            log.exception("SigmaCalibrator: save_to_db failed")
            return 0
        finally:
            if conn:
                conn.close()

    def load_from_db(self, signal_source: str = "ols") -> int:
        """Restore sigma calibration state from SQLite."""
        conn = None
        try:
            conn = get_conn("trading")

            exists = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master "
                "WHERE type='table' AND name='sigma_calibration_state'"
            ).fetchone()[0]
            if not exists:
                log.debug("SigmaCalibrator: no sigma calibration table yet")
                return 0

            rows = conn.execute(
                """SELECT city, lead_hours, multiplier, brier_at_1x,
                          brier_optimal, n_pairs, calibrated_at
                   FROM sigma_calibration_state
                   WHERE signal_source = ?""",
                (signal_source,),
            ).fetchall()

            loaded = 0
            for city, lead_h, mult, b1x, bopt, n_pairs, cal_at in rows:
                # Clamp to safe range
                safe_mult = max(0.5, min(3.0, mult))
                if safe_mult != mult:
                    log.warning(
                        "SigmaCalibrator: clamped %s D-%d mult %.2f → %.2f",
                        city,
                        lead_h // 24,
                        mult,
                        safe_mult,
                    )

                self._calibrations[(city, lead_h, signal_source)] = SigmaCal(
                    city=city,
                    lead_hours=lead_h,
                    signal_source=signal_source,
                    multiplier=safe_mult,
                    brier_at_1x=b1x,
                    brier_optimal=bopt,
                    n_pairs=n_pairs,
                    calibrated_at=cal_at,
                )
                loaded += 1

            log.info(
                "SigmaCalibrator[%s]: loaded %d calibrations from DB",
                signal_source,
                loaded,
            )
            return loaded
        except Exception:
            log.exception("SigmaCalibrator: load_from_db failed")
            return 0
        finally:
            if conn:
                conn.close()

    def backtest_report(self, signal_source: str = "ols") -> list[dict]:
        """Generate a comparison report: Brier at 1.0x vs optimal per (city, lead).

        Returns list of dicts for each calibrated (city, lead) with:
          city, lead_hours, multiplier, brier_1x, brier_optimal,
          improvement_pct, n_pairs
        """
        results = []
        for (city, lead_h, src), cal in sorted(self._calibrations.items()):
            if src != signal_source:
                continue
            improvement = (
                (cal.brier_at_1x - cal.brier_optimal) / cal.brier_at_1x * 100
                if cal.brier_at_1x and cal.brier_at_1x > 0
                else 0.0
            )
            results.append(
                {
                    "city": city,
                    "lead_hours": lead_h,
                    "multiplier": cal.multiplier,
                    "brier_1x": cal.brier_at_1x,
                    "brier_optimal": cal.brier_optimal,
                    "improvement_pct": round(improvement, 1),
                    "n_pairs": cal.n_pairs,
                }
            )
        return results
