"""Shared utility functions used across collectors, models, trading, and scripts.

Temperature conversion, parsing helpers, HTTP retry, lead-hour computation,
and API key injection.
These are generic utilities — domain-specific logic belongs in its own module.
"""

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)


# ── Temperature conversion ─────────────────────────────────────────────


def f_to_c(f):
    """Convert Fahrenheit to Celsius."""
    return round((f - 32) * 5.0 / 9.0, 2)


def c_to_f(c):
    """Convert Celsius to Fahrenheit."""
    return round(c * 9.0 / 5.0 + 32, 2)


def is_celsius_city(city: str) -> bool:
    """Return True if this city uses °C (international)."""
    from config import CITIES

    cfg = CITIES.get(city, {})
    return cfg.get("temperature_unit") == "celsius"


# ── Parsing helpers ────────────────────────────────────────────────────


def parse_short_bucket(bucket: str) -> tuple[float, float]:
    """Parse short bucket label (e.g., '72-73', '15°C', '≥28°C', '≤32°C') to (lo, hi).

    Used by HRRR/running-max position re-evaluation where only the short label
    is stored in v2_positions/v2_orders. Returns (0.0, 0.0) if unparseable.

    Examples:
        '72-73' → (72.0, 74.0)  # US 2°F range
        '15°C' → (15.0, 16.0)   # INTL 1°C range
        '≥28°C' → (28.0, 100.0) # INTL upper bound
        '≤32°C' → (-50.0, 33.0) # INTL lower bound
        '84-85' → (84.0, 86.0)  # US 2°F range
    """
    import re

    b = bucket.strip()

    # US range: "72-73" or "-5--4" → (lo, hi+1)
    # Negative range: first number can be negative, separator is always between digits
    m = re.match(r"^(-?\d+)-(-?\d+)$", b)
    if m:
        lo = float(m.group(1))
        hi = float(m.group(2)) + 1
        return (lo, hi)

    # INTL exact: "15°C" or "-3°C" → (val, val+1)
    m = re.match(r"^(-?\d+)°C$", b)
    if m:
        lo = float(m.group(1))
        return (lo, lo + 1)

    # INTL upper bound: "≥28°C" or "≥-2°C" → (val, 100) — must check °C first
    m = re.match(r"^[≥>=]+\s*(-?\d+)°C$", b)
    if m:
        return (float(m.group(1)), 100.0)

    # INTL lower bound: "≤32°C" or "≤-1°C" → (-50, val+1)
    m = re.match(r"^[≤<=]+\s*(-?\d+)°C$", b)
    if m:
        return (-50.0, float(m.group(1)) + 1)

    # US upper bound: "≥74" → (74, 200) — no °C suffix
    m = re.match(r"^[≥>=]+\s*(-?\d+)$", b)
    if m:
        return (float(m.group(1)), 200.0)

    # US lower bound: "≤71" → (-50, 72)
    m = re.match(r"^[≤<=]+\s*(-?\d+)$", b)
    if m:
        return (-50.0, float(m.group(1)) + 1)

    log.warning("parse_short_bucket: unparseable bucket '%s'", bucket)
    return (0.0, 0.0)


def parse_float(val):
    """Safely parse a value to float. Returns None for None, '', or 'M' (IEM missing)."""
    if val is None or val == "" or val == "M":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def parse_int(val):
    """Safely parse a value to int. Handles float strings like '180.0'."""
    if val is None or val == "" or val == "M":
        return None
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


def nws_extract(props, key):
    """Extract value from NWS API nested {'value': X, 'unitCode': ...} fields."""
    obj = props.get(key)
    if isinstance(obj, dict):
        return obj.get("value")
    return obj


def kmh_to_kt(kmh):
    """Convert km/h to knots."""
    return round(kmh / 1.852, 1) if kmh is not None else None


# ── Lead-hour computation ──────────────────────────────────────────────


def compute_lead_hours(fetch_dt, valid_date_str, tz_name):
    """Compute lead hours from fetch time to noon local of the valid date.

    Uses the city's timezone for noon calculation, not UTC.
    """
    tz = ZoneInfo(tz_name)
    valid_noon = datetime.strptime(valid_date_str, "%Y-%m-%d").replace(hour=12, tzinfo=tz)
    delta_hours = (valid_noon - fetch_dt.astimezone(tz)).total_seconds() / 3600
    return max(0, round(delta_hours))


# ── HTTP retry ─────────────────────────────────────────────────────────


def fetch_with_retry(client, url, *, params=None, timeout=30, max_retries=3):
    """Sync HTTP GET with exponential backoff on 429/5xx/connection errors."""
    import httpx

    last_exc = None
    for attempt in range(max_retries):
        try:
            resp = client.get(url, params=params, timeout=timeout)
        except (httpx.TransportError, OSError) as e:
            last_exc = e
            if attempt < max_retries - 1:
                wait = 2 ** (attempt + 1)
                log.warning(
                    "Connection error on %s (attempt %d): %s, retrying in %ds...",
                    url,
                    attempt + 1,
                    type(e).__name__,
                    wait,
                )
                time.sleep(wait)
                continue
            raise

        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt < max_retries - 1:
                wait = 2**attempt
                log.warning(
                    "HTTP %d from %s, retrying in %ds...",
                    resp.status_code,
                    url,
                    wait,
                )
                time.sleep(wait)
                continue
        resp.raise_for_status()
        return resp
    if last_exc:
        raise last_exc
    raise httpx.HTTPStatusError(
        f"Failed after {max_retries} retries",
        request=resp.request,
        response=resp,
    )


# ── METAR-WU bias correction (#67) ────────────────────────────────────

# Per-city METAR-WU bias: METAR running max minus WU actual (30-day avg).
# Positive = METAR reads warm, subtract to correct. Negative = METAR reads cool, add.
# Updated monthly from wu_daily vs station_obs_hourly. See docs/STRATEGY_NEXT.md.
_METAR_WU_BIAS = {
    # US cities (°F)
    "NYC": 0.2,
    "Chicago": 0.4,
    "Dallas": 0.1,
    "Miami": 0.3,
    "Atlanta": 0.2,
    "Seattle": 0.2,
    "Austin": 0.2,
    "Denver": 0.3,
    "Houston": 0.2,
    "Los Angeles": 0.2,
    "San Francisco": 0.2,
    # INTL cities (°C) — note: negative means METAR reads cool
    "London": -0.2,
    "Tokyo": 0.1,
    "Hong Kong": -0.2,
    "Shanghai": -0.8,
    "Toronto": -0.3,
    "Seoul": -0.2,
    "Singapore": 0.0,
    "Taipei": 0.0,
    "Tel Aviv": 0.0,
    "Wellington": 0.0,
    "Munich": 0.0,
    "Paris": 0.0,
    "Madrid": 0.0,
    "Milan": 0.0,
    "Warsaw": 0.0,
    "Ankara": 0.0,
    "Buenos Aires": 0.0,
    "Sao Paulo": 0.0,
    "Lucknow": 0.0,
    "Beijing": 0.0,
    "Chengdu": 0.0,
    "Chongqing": 0.0,
    "Shenzhen": 0.0,
    "Wuhan": 0.0,
    "Istanbul": 0.0,  # New city — calibrate after 30 days of data
    "Mexico City": 0.0,  # New city — calibrate after 30 days of data
}


def correct_metar_bias(city: str, max_so_far: float) -> float:
    """Apply per-city METAR-WU bias correction to running max.

    METAR stations have systematic biases vs WU (Polymarket resolution source).
    E.g., Shanghai METAR reads 0.77°C cool → add 0.8°C to align with WU.

    Args:
        city: City name (must be in config.CITIES)
        max_so_far: Raw METAR running max (native units: °F for US, °C for INTL)

    Returns:
        Bias-corrected running max (same units as input)
    """
    bias = _METAR_WU_BIAS.get(city, 0.0)
    corrected = max_so_far - bias
    if abs(bias) > 0.05:
        log.debug(
            "METAR bias correction: %s %.2f → %.2f (bias=%+.2f)",
            city,
            max_so_far,
            corrected,
            bias,
        )
    return corrected


# ── Alpha-gated sizing (#67) ─────────────────────────────────────────


def alpha_sizing_multiplier(alpha: float) -> float:
    """Return Kelly sizing multiplier based on observation confidence (alpha).

    alpha is from get_decay_alpha(): P(daily_high > running_max | hour).
    Low alpha (afternoon) = observations dominate = high confidence = bigger bets.
    High alpha (morning) = forecast dominates = low confidence = smaller bets.

    Note: alpha is INVERTED from confidence — alpha=0 means "day is over" (most certain),
    alpha=1 means "morning" (least certain about observations).

    Args:
        alpha: Decay alpha in [0, 1]. Low = afternoon, high = morning.

    Returns:
        Sizing multiplier: 1.5x when alpha < 0.3 (afternoon),
        1.0x when 0.3 <= alpha <= 0.7, 0.5x when alpha > 0.7 (morning).
    """
    if alpha < 0.3:
        return 1.5  # Afternoon: observations dominate, high confidence
    if alpha > 0.7:
        return 0.5  # Morning: forecast dominates, low confidence
    return 1.0  # Blended zone: normal sizing


# ── Open-Meteo API key injection ──────────────────────────────────────


def add_open_meteo_key(params: dict) -> dict:
    """Attach Open-Meteo API key to request params if configured.

    Used by backfill scripts and any direct Open-Meteo HTTP calls.
    V2 collectors inject the key automatically via base.py fetch_with_retry.
    """
    from config import OPEN_METEO_API_KEY

    if OPEN_METEO_API_KEY:
        return {**params, "apikey": OPEN_METEO_API_KEY}
    return params
