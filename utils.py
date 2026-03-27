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
