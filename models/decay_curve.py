"""
Time-of-day decay curve: alpha(h) = P(daily_high > running_max | hour h).

Phase 1: Parametric sigmoid calibrated to meteorological diurnal patterns.
Phase 2: Empirical fit from station_obs_hourly data (requires >=30 days).

The decay curve is the core input to narrow_posterior(). It answers:
"Given the current running max at hour h, what's the probability
the temperature will still go higher today?"
"""

import math
import sqlite3
from typing import Optional

# Sigmoid: alpha(h) = 1 / (1 + exp(k * (h - h_mid)))
# h_mid = hour when alpha crosses 0.50 (typical peak time)
# k = steepness (higher = sharper transition)

_SIGMOID_PARAMS = {
    "default": {"h_mid": 14.5, "k": 0.55},
    "tropical": {"h_mid": 13.5, "k": 0.65},
    "maritime": {"h_mid": 15.0, "k": 0.45},
}

_CITY_CLIMATE = {
    "Miami": "tropical",
    "Singapore": "tropical",
    "Hong Kong": "tropical",
    "Sao Paulo": "tropical",
    "Lucknow": "tropical",
    "Seattle": "maritime",
    "Wellington": "maritime",
    "London": "maritime",
}

# Cache for empirical parameters once fitted
_empirical_cache: dict[str, dict] = {}


def _sigmoid(h: float, h_mid: float, k: float) -> float:
    """Core sigmoid: 1 / (1 + exp(k * (h - h_mid)))."""
    x = k * (h - h_mid)
    # Clamp to avoid overflow
    if x > 30:
        return 0.0
    if x < -30:
        return 1.0
    return 1.0 / (1.0 + math.exp(x))


def get_decay_alpha(hour_local: int, city: str = "NYC", minute: int = 0) -> float:
    """
    Return alpha(h) = P(daily_high > current running max | local hour h).

    Args:
        hour_local: Hour in city's local timezone (0-23).
        city: City name for climate-specific parameters.
        minute: Minute within hour for sub-hour interpolation.

    Returns:
        Float in [0, 1]. ~0.95 at 8 AM, ~0.50 at ~14:30, ~0.03 after 18:00.
    """
    h = hour_local + minute / 60.0

    # Before 6 AM: temperature hasn't started rising yet
    if h < 6.0:
        return 1.0
    # After 22: cooling well past peak, daily high is set
    if h >= 22.0:
        return 0.0

    # Use empirical if available, else parametric
    if city in _empirical_cache:
        params = _empirical_cache[city]
    else:
        climate = _CITY_CLIMATE.get(city, "default")
        params = _SIGMOID_PARAMS[climate]

    return _sigmoid(h, params["h_mid"], params["k"])


def build_empirical_curve(
    station: str,
    city: str,
    db_path: str,
    min_days: int = 30,
) -> Optional[dict]:
    """
    Build empirical alpha(h) from historical data.

    For each day with sufficient hourly obs and a known daily high:
    1. Compute running max at each hour.
    2. Check if final daily high exceeded running max at that hour.
    3. alpha(h) = fraction of days where daily_high > running_max(h).

    Returns dict with fitted parameters or None if insufficient data.
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # Get daily highs
    daily_rows = conn.execute(
        """SELECT date, max_temp_f FROM station_daily
           WHERE station = ? AND max_temp_f IS NOT NULL
           ORDER BY date""",
        (station,),
    ).fetchall()

    if len(daily_rows) < min_days:
        conn.close()
        return None

    daily_highs = {r["date"]: r["max_temp_f"] for r in daily_rows}

    # For each day, get hourly obs and compute running max at each hour
    # hour_exceeded[h] = count of days where daily_high > running_max at hour h
    # hour_total[h] = count of days with an observation at hour h
    hour_exceeded = [0] * 24
    hour_total = [0] * 24
    days_used = 0

    from zoneinfo import ZoneInfo

    tz = ZoneInfo(
        next(cfg["tz"] for c, cfg in _get_cities().items() if cfg["primary_station"] == station)
    )
    # Compute UTC offset for timezone-correct date filtering
    from datetime import datetime as _dt

    _utc_off = _dt.now(tz).utcoffset().total_seconds() / 3600
    _offset_str = f"{int(_utc_off):+d} hours"

    for date_str, daily_high in daily_highs.items():
        obs_rows = conn.execute(
            """SELECT obs_time, temp_f FROM station_obs_hourly
               WHERE station = ? AND temp_f IS NOT NULL
               AND date(obs_time, ?) = ?
               ORDER BY obs_time""",
            (station, _offset_str, date_str),
        ).fetchall()

        if len(obs_rows) < 12:
            continue

        days_used += 1
        running_max = -999.0
        obs_by_hour: dict[int, float] = {}

        for row in obs_rows:
            temp = row["temp_f"]
            running_max = max(running_max, temp)
            # Parse hour in local time
            from datetime import datetime

            try:
                obs_dt = datetime.fromisoformat(row["obs_time"].replace("Z", "+00:00"))
                local_hour = obs_dt.astimezone(tz).hour
            except (ValueError, AttributeError):
                continue
            obs_by_hour[local_hour] = running_max

        for h, rm in obs_by_hour.items():
            hour_total[h] += 1
            if daily_high > rm:
                hour_exceeded[h] += 1

    conn.close()

    if days_used < min_days:
        return None

    # Compute empirical alpha per hour
    empirical = {}
    for h in range(24):
        if hour_total[h] > 0:
            empirical[h] = hour_exceeded[h] / hour_total[h]

    # Fit sigmoid to empirical points (simple grid search)
    best_params = _fit_sigmoid(empirical)

    result = {
        "h_mid": best_params["h_mid"],
        "k": best_params["k"],
        "n_days": days_used,
        "empirical": empirical,
    }

    # Cache it
    _empirical_cache[city] = result
    return result


def _fit_sigmoid(empirical: dict[int, float]) -> dict:
    """Fit sigmoid parameters to empirical alpha(h) points via grid search."""
    best_loss = float("inf")
    best = {"h_mid": 14.5, "k": 0.55}

    for h_mid_10 in range(120, 170):  # 12.0 to 17.0
        h_mid = h_mid_10 / 10.0
        for k_10 in range(30, 90):  # 0.3 to 0.9
            k = k_10 / 100.0
            loss = 0.0
            for h, alpha_emp in empirical.items():
                if 6 <= h <= 22:
                    alpha_pred = _sigmoid(float(h), h_mid, k)
                    loss += (alpha_pred - alpha_emp) ** 2
            if loss < best_loss:
                best_loss = loss
                best = {"h_mid": h_mid, "k": k}

    return best


def _get_cities():
    """Lazy import to avoid circular dependency."""
    import config

    return config.CITIES
