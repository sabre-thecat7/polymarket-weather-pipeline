"""
Running Max Exceedance Model — Pillar 1 of PF 1.5 strategy.

Computes P(WU_daily_max ∈ [bucket_lo, bucket_hi] | running_max, hour, city)
using empirical delta distributions: delta = WU_max - running_max_at_hour.

The model answers: given what we've observed so far today, how likely is the
WU daily max to land in a specific bucket? Used by ExitMonitor to decide
whether to exit NO positions before binary resolution.

Data sources:
  - station_obs_hourly (weather.db): hourly METAR temps per city
  - wu_daily (weather.db): WU resolution daily max temps

Usage:
  model = ExceedanceModel.from_db()    # precompute on startup
  p = model.p_bucket_hit(rm=85.0, lo=86.0, hi=88.0, city='Dallas', hour=15)
  start_h = model.guard_start_hour('Dallas')
"""

import bisect
import logging
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from config import CITIES
from db_router import get_conn

logger = logging.getLogger(__name__)

# Hour buckets (local time): 3h intervals
HOUR_BUCKETS = [
    (0, 3, "00-03"),
    (3, 6, "03-06"),
    (6, 9, "06-09"),
    (9, 12, "09-12"),
    (12, 15, "12-15"),
    (15, 18, "15-18"),
    (18, 21, "18-21"),
    (21, 24, "21-24"),
]

# Minimum samples per cell before using regime fallback
MIN_SAMPLES_PER_CELL = 5
# Minimum city-dates before trusting city-level data
MIN_CITY_DATES = 20


def _hour_to_bucket_label(hour: int) -> str:
    """Map a local hour (0-23) to its 3h bucket label."""
    for lo, hi, label in HOUR_BUCKETS:
        if lo <= hour < hi:
            return label
    return "21-24"


def _is_celsius(city: str) -> bool:
    cfg = CITIES.get(city, {})
    return cfg.get("temperature_unit", "fahrenheit") == "celsius"


def _bucket_width(city: str) -> float:
    """Bucket width in native units: 2°F for US, 1°C for international."""
    return 1.0 if _is_celsius(city) else 2.0


class ExceedanceModel:
    """Empirical delta distribution model for running max → WU daily max."""

    def __init__(
        self,
        deltas: dict[str, dict[str, list[float]]],
        regime_deltas: dict[str, dict[str, list[float]]],
        city_date_counts: dict[str, int],
        guard_start_hours: dict[str, int],
    ):
        """
        Args:
            deltas: {city: {hour_bucket_label: [sorted delta values]}}
            regime_deltas: {'F': {label: [sorted]}, 'C': {label: [sorted]}}
            city_date_counts: {city: N dates used}
            guard_start_hours: {city: earliest local hour to run guard}
        """
        self._deltas = deltas
        self._regime_deltas = regime_deltas
        self._city_date_counts = city_date_counts
        self._guard_start_hours = guard_start_hours

    @classmethod
    def from_db(cls) -> "ExceedanceModel":
        """Build model from station_obs_hourly + wu_daily."""
        conn_w = get_conn("weather")
        try:
            return cls._build(conn_w)
        finally:
            conn_w.close()

    @classmethod
    def _build(cls, conn_w) -> "ExceedanceModel":
        # {city: {hour_label: [delta, ...]}}
        deltas = defaultdict(lambda: defaultdict(list))
        city_date_counts = defaultdict(int)

        cities_with_data = 0
        for city, cfg in CITIES.items():
            station = cfg.get("primary_station", "")
            tz_name = cfg.get("tz", "UTC")
            is_c = cfg.get("temperature_unit", "fahrenheit") == "celsius"

            if not station:
                continue

            try:
                tz = ZoneInfo(tz_name)
            except Exception:
                logger.warning("ExceedanceModel: bad timezone %s for %s", tz_name, city)
                continue

            # Get WU daily max temps
            wu_rows = conn_w.execute(
                "SELECT date, max_temp FROM wu_daily WHERE city=? AND max_temp IS NOT NULL",
                (city,),
            ).fetchall()
            wu_by_date = {r[0]: r[1] for r in wu_rows}

            if not wu_by_date:
                logger.warning("ExceedanceModel: no wu_daily for %s", city)
                continue

            # Get station obs — native temp column
            temp_col = "temp_c" if is_c else "temp_f"
            obs_rows = conn_w.execute(
                f"""SELECT obs_time, {temp_col} as temp
                    FROM station_obs_hourly
                    WHERE station=? AND {temp_col} IS NOT NULL
                    ORDER BY obs_time""",
                (station,),
            ).fetchall()

            if not obs_rows:
                logger.warning("ExceedanceModel: no station obs for %s (%s)", city, station)
                continue

            # Group obs by local date
            obs_by_local_date: dict[str, list[tuple[int, float]]] = defaultdict(list)
            for obs_time_str, temp in obs_rows:
                try:
                    if "T" in str(obs_time_str):
                        dt = datetime.fromisoformat(str(obs_time_str).replace("Z", "+00:00"))
                    else:
                        dt = datetime.strptime(str(obs_time_str), "%Y-%m-%d %H:%M:%S").replace(
                            tzinfo=timezone.utc
                        )
                    local_dt = dt.astimezone(tz)
                    local_date = local_dt.strftime("%Y-%m-%d")
                    obs_by_local_date[local_date].append((local_dt.hour, temp))
                except Exception:
                    continue

            # Compute deltas for each date with both obs and WU
            dates_used = 0
            for date_str, obs_list in obs_by_local_date.items():
                wu_max = wu_by_date.get(date_str)
                if wu_max is None:
                    continue

                obs_list.sort(key=lambda x: x[0])

                # Build running max at each hour bucket boundary
                running_max = float("-inf")
                obs_by_hour: dict[int, list[float]] = defaultdict(list)
                for hour, temp in obs_list:
                    obs_by_hour[hour].append(temp)

                for h_lo, h_hi, label in HOUR_BUCKETS:
                    for h in range(h_lo, h_hi):
                        for t in obs_by_hour.get(h, []):
                            running_max = max(running_max, t)

                    if running_max > float("-inf"):
                        delta = wu_max - running_max
                        deltas[city][label].append(delta)

                dates_used += 1

            city_date_counts[city] = dates_used
            if dates_used > 0:
                cities_with_data += 1

        # Sort all delta arrays for fast percentile lookups
        for city in deltas:
            for label in deltas[city]:
                deltas[city][label].sort()

        # Build regime-level fallback (pool all °F cities, all °C cities)
        regime_deltas: dict[str, dict[str, list[float]]] = {
            "F": defaultdict(list),
            "C": defaultdict(list),
        }
        for city in deltas:
            regime = "C" if _is_celsius(city) else "F"
            for label, vals in deltas[city].items():
                regime_deltas[regime][label].extend(vals)

        for regime in regime_deltas:
            for label in regime_deltas[regime]:
                regime_deltas[regime][label].sort()

        # Derive guard_start_hour per city
        guard_start_hours = {}
        for city in deltas:
            guard_start_hours[city] = cls._derive_guard_start_hour(deltas[city], city)

        logger.info(
            "ExceedanceModel: %d cities, %d total city-dates",
            cities_with_data,
            sum(city_date_counts.values()),
        )

        return cls(
            deltas=dict(deltas),
            regime_deltas=dict(regime_deltas),
            city_date_counts=dict(city_date_counts),
            guard_start_hours=guard_start_hours,
        )

    @staticmethod
    def _derive_guard_start_hour(city_deltas: dict[str, list[float]], city: str) -> int:
        """Find the earliest hour bucket where delta std < 1 bucket width.

        This is when the running max is informative enough to guard on —
        the remaining upside is smaller than one bucket, so the running max
        is a reliable proxy for the daily max.
        """
        bw = _bucket_width(city)
        for h_lo, _, label in HOUR_BUCKETS:
            vals = city_deltas.get(label, [])
            if len(vals) >= MIN_SAMPLES_PER_CELL:
                std = statistics.stdev(vals) if len(vals) > 1 else float("inf")
                if std < bw:
                    return h_lo
        # Fallback: 15 for °F (peak earlier), 12 for °C (wider uncertainty)
        return 15 if not _is_celsius(city) else 12

    def _get_deltas(self, city: str, hour_label: str) -> list[float]:
        """Get delta distribution for a city+hour, with regime fallback.

        Uses regime fallback if:
          - city has < MIN_CITY_DATES total dates (unreliable overall), OR
          - specific hour cell has < MIN_SAMPLES_PER_CELL samples
        """
        # Hard gate: cities below MIN_CITY_DATES always use regime fallback
        if self._city_date_counts.get(city, 0) < MIN_CITY_DATES:
            regime = "C" if _is_celsius(city) else "F"
            regime_vals = self._regime_deltas.get(regime, {}).get(hour_label, [])
            if regime_vals:
                return regime_vals
            # If no regime data either, fall through to city data as last resort

        city_vals = self._deltas.get(city, {}).get(hour_label, [])

        if len(city_vals) >= MIN_SAMPLES_PER_CELL:
            return city_vals

        # Regime fallback
        regime = "C" if _is_celsius(city) else "F"
        regime_vals = self._regime_deltas.get(regime, {}).get(hour_label, [])

        if city_vals and len(city_vals) < MIN_SAMPLES_PER_CELL:
            logger.warning(
                "ExceedanceModel: %s/%s has %d samples, using %s regime fallback (%d)",
                city,
                hour_label,
                len(city_vals),
                regime,
                len(regime_vals),
            )

        return regime_vals if regime_vals else city_vals

    def p_bucket_hit(
        self,
        running_max: float,
        bucket_lo: float,
        bucket_hi: float,
        city: str,
        hour: int,
    ) -> float:
        """P(WU_daily_max ∈ [bucket_lo, bucket_hi] | running_max at hour in city).

        Uses the empirical delta distribution: WU_max ≈ running_max + delta.
        Returns fraction of historical deltas where bucket_lo <= rm + delta < bucket_hi.

        For open-ended buckets (lo=-inf or hi=inf), handles correctly.
        """
        hour_label = _hour_to_bucket_label(hour)
        deltas = self._get_deltas(city, hour_label)

        if not deltas:
            return 0.0

        n = len(deltas)

        # Target: bucket_lo <= running_max + delta < bucket_hi
        # => (bucket_lo - running_max) <= delta < (bucket_hi - running_max)
        need_lo = bucket_lo - running_max
        need_hi = bucket_hi - running_max

        # Handle infinite bounds
        if bucket_lo == float("-inf") or bucket_lo < -500:
            idx_lo = 0
        else:
            idx_lo = bisect.bisect_left(deltas, need_lo)

        if bucket_hi == float("inf") or bucket_hi > 500:
            idx_hi = n
        else:
            idx_hi = bisect.bisect_left(deltas, need_hi)

        count = idx_hi - idx_lo
        return count / n

    def guard_start_hour(self, city: str) -> int:
        """Earliest local hour the guard should activate for this city."""
        if city in self._guard_start_hours:
            return self._guard_start_hours[city]
        # Fallback by regime
        return 15 if not _is_celsius(city) else 12

    def city_date_count(self, city: str) -> int:
        """Number of city-dates used to build this city's distributions."""
        return self._city_date_counts.get(city, 0)

    def summary(self) -> str:
        """Human-readable summary of the model."""
        lines = ["ExceedanceModel Summary:"]
        for city in sorted(self._deltas.keys()):
            n_dates = self._city_date_counts.get(city, 0)
            start_h = self._guard_start_hours.get(city, "?")
            regime = "°C" if _is_celsius(city) else "°F"
            sample_label = "15-18"
            vals = self._deltas.get(city, {}).get(sample_label, [])
            if vals:
                med = statistics.median(vals)
                std = statistics.stdev(vals) if len(vals) > 1 else 0
                lines.append(
                    f"  {city:<18} {regime} {n_dates:>3}d  "
                    f"guard>={start_h:02d}h  "
                    f"15-18h: med={med:+.1f} std={std:.1f} N={len(vals)}"
                )
            else:
                lines.append(f"  {city:<18} {regime} {n_dates:>3}d  (no 15-18h data)")
        return "\n".join(lines)
