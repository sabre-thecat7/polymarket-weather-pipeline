"""V2-specific configuration: Redis, streams, TTLs."""

import math
import os

from config import CITIES as ROOT_CITIES
from v2.observation_sources import (
    D0_FULL_CONFIDENCE_SOURCES,
    D0_REDUCED_CONFIDENCE_SOURCES,
    normalize_observation_source,
)

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")


def _env_float(name: str, default: float) -> float:
    """Parse float env var with safe fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _env_float_strict(name: str, default: float, *, min_value: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a float, got {raw!r}") from exc
    if value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}")
    return value


def _env_float_bounded(
    name: str,
    default: float,
    *,
    min_value: float = 0.0,
    max_value: float = 1.0,
) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a float, got {raw!r}") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value}")
    if value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}")
    if value > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {value}")
    return value


def _env_float_max(name: str, default: float, *, max_value: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a float, got {raw!r}") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value}")
    if value > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {value}")
    return value


def _env_int(name: str, default: int) -> int:
    """Parse int env var with safe fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _env_int_strict(name: str, default: int, *, min_value: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an int, got {raw!r}") from exc
    if value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}")
    return value


def _env_bool(name: str, default: bool) -> bool:
    """Parse bool env var with safe fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_bool_strict(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a bool, got {raw!r}")


def _env_csv_set(name: str, default: str) -> set[str]:
    """Parse a comma-separated env var into a normalized string set."""
    raw = os.environ.get(name, default)
    return {item.strip() for item in raw.split(",") if item.strip()}


def _validate_city_names(name: str, cities: set[str]) -> None:
    unknown = sorted(cities - set(ROOT_CITIES))
    if unknown:
        raise ValueError(f"{name} contains unknown cities: " + ", ".join(unknown))


def _validate_allocation_sum(name: str, allocations: dict[str, float]) -> None:
    total = sum(allocations.values())
    if abs(total - 1.0) >= 1e-9:
        raise ValueError(f"{name} allocations must sum to 1.0, got {total}")


def _allocations_from_env_or_default(
    env_name: str,
    default_allocations: dict[str, float],
) -> dict[str, float]:
    raw = os.environ.get(env_name, "")
    if not raw:
        _validate_city_names(env_name, set(default_allocations))
        _validate_allocation_sum(env_name, default_allocations)
        return dict(default_allocations)

    cities = {city.strip() for city in raw.split(",") if city.strip()}
    if not cities:
        raise ValueError(f"{env_name} override parsed to an empty city set")
    _validate_city_names(env_name, cities)
    weight = 1.0 / len(cities)
    return {city: weight for city in cities}


def _combine_live_allocations(
    d1_allocations: dict[str, float],
    d2_allocations: dict[str, float],
    *,
    d1_weight: float,
    d2_weight: float,
) -> dict[str, float]:
    total_weight = d1_weight + d2_weight
    if total_weight <= 0:
        raise ValueError("D1/D2 live sleeve budget weights must be positive")
    combined: dict[str, float] = {}
    for city, allocation in d1_allocations.items():
        combined[city] = combined.get(city, 0.0) + allocation * d1_weight / total_weight
    for city, allocation in d2_allocations.items():
        combined[city] = combined.get(city, 0.0) + allocation * d2_weight / total_weight
    return combined


def live_entry_band(price: float | None) -> str:
    """Return the side-normalized live entry band used by policy gates."""
    if price is None:
        return "unknown"
    if price < 0.50:
        return "<50c"
    if price < 0.70:
        return "50-70c"
    if price < 0.85:
        return "70-85c"
    return "85c+"


# ── Redis key schema (prefix: "pm:" for polymarket) ──────────────────

# HASH keys — structured state
KEY_PRICES = "pm:prices:{token_id}"  # {yes, no, ts, city, bucket, market_date}
KEY_OBS = "pm:obs:{city}"  # {max_so_far, latest_temp, latest_time}
KEY_MODEL = "pm:model:{city}"  # {intercept, beta_json, gamma_json, ...}
KEY_MODEL_AUDIT = "pm:model_audit:{city}"  # {status, publish_ok, audit_json, ...}
KEY_MORNING_REEVAL = (
    "pm:morning_reval:{city}:{date}"  # {status, flagged_positions, blocked_keys_json, ...}
)
KEY_RISK = "pm:risk:state"  # {daily_pnl, open_count, consecutive_sl}
KEY_FORECASTS = "pm:forecasts:{city}:{date}"  # {model_name: temp, ...}
KEY_ENSEMBLE = "pm:ensemble:{city}:{date}"  # {spread, mean, ts}
KEY_MARKET = "pm:market:{city}:{date}"  # {bucket_label: yes_price, ...}
KEY_TOKENS = "pm:tokens:{city}:{date}"  # {bucket_label: "cond_id|token_yes|token_no", ...}
KEY_DEPTH = "pm:depth:{token_id}"  # {depth_at_ask, depth_at_bid, total_ask_5tick, total_bid_5tick, levels, ts}
KEY_RESOLVED = "pm:resolved:{condition_id}"  # {winning_token_id, winning_outcome, ts, source}

# SET keys
KEY_POSITIONS_OPEN = "pm:positions:open"  # set of position IDs
KEY_TOKENS_ACTIVE = "pm:tokens:active"  # set of clob_token_yes IDs

# LIST keys
KEY_SIGNAL_LOG = "pm:signals:v2"  # recent V2 signals for dashboard

# STRING keys
KEY_HEARTBEAT = "pm:v2:heartbeat"  # ISO timestamp, written every 30s

# ── Redis Streams (event channels) ───────────────────────────────────

STREAM_FORECAST = "pm:stream:forecast:{city}"
STREAM_STATION = "pm:stream:station:{city}"
STREAM_ENSEMBLE = "pm:stream:ensemble:{city}"
STREAM_MARKET = "pm:stream:market:{city}:{date}"
STREAM_BOOK = "pm:stream:book:{token_id}"
STREAM_MODEL = "pm:stream:model:{city}"
STREAM_HRRR = "pm:stream:hrrr:{city}"

# ── TTLs (seconds) ───────────────────────────────────────────────────

TTL_PRICES = 900  # Price data: 15min (WS reconnects every 10min; 120s was too short for thin markets — BBO expired between reconnects, leaving MM blind)
TTL_OBS = 3600  # Station obs: 1 hour (was 900s — expired between 16-min collector cycles, causing running_max to oscillate)
TTL_FORECASTS = 28800  # Forecast cache: 8 hours (was 4h — trainer runs every 6h, 4h TTL created race window where forecasts expire before next update)
TTL_ENSEMBLE = 7200
TTL_MARKET = 300  # REST-polled market prices: 5 min
TTL_DEPTH = 120  # L2 depth stale after 2min (websocket refreshes sub-second)

# Stream trimming — cap memory usage
STREAM_MAXLEN = 10_000

# ── OMS ──────────────────────────────────────────────────────────────

# ── Strategy J clean slate ──────────────────────────────────────────
# Only show/count positions for markets on or after this date.
# Positions before this are mode='legacy' and excluded from dashboard + bankroll.
DRY_EPOCH_DATE = "2026-04-07"

V2_TRADE_MODE = os.environ.get("V2_TRADE_MODE", "dry")  # "dry" or "live"
V2_COMPOUNDING = os.environ.get("V2_COMPOUNDING", "true").lower() == "true"  # True/False
# Live bankroll clean-slate timestamp. Closed live PnL before this timestamp is
# excluded from V2 live compounding so old order-state residue does not throttle
# the current deployment bankroll.
V2_LIVE_BANKROLL_EPOCH_TS = os.environ.get(
    "V2_LIVE_BANKROLL_EPOCH_TS",
    "2000-01-01T00:00:00Z",
)

# ── Live mode constraints ────────────────────────────────────────────
V2_LIVE_ORDER_PLACEMENT_ENABLED = _env_bool("V2_LIVE_ORDER_PLACEMENT_ENABLED", False)
V2_LIVE_ORDER_PLACEMENT_REJECT_REASON = "clob_v2_readiness_gate"
V2_TINY_LIVE_MAX_ORDERS = _env_int("V2_TINY_LIVE_MAX_ORDERS", 0)
V2_TINY_LIVE_MAX_NOTIONAL_USD = _env_float("V2_TINY_LIVE_MAX_NOTIONAL_USD", 0.0)
V2_TINY_LIVE_REJECT_REASON = "tiny_live_cap"
V2_YES_LIVE_BUY_DISABLED_REJECT_REASON = "yes_live_buy_disabled"
V2_LIVE_BUY_NOT_D1_REJECT_REASON = "live_buy_not_d1"
V2_LIVE_BUY_UNSUPPORTED_LEAD_REJECT_REASON = "live_buy_unsupported_lead"
V2_LIVE_BUY_INVALID_SIDE_REJECT_REASON = "invalid_live_side"
V2_LIVE_BUY_UNSUPPORTED_SOURCE_REJECT_REASON = "unsupported_live_signal_source"
V2_OLS_XGB_CONFIRMATION_REJECT_REASON = "ols_xgb_confirmation_missing"
V2_LIVE_PROBATION_READINESS_REJECT_REASON = "probation_city_readiness_incomplete"
V2_D1_NO_CITY_REJECT_REASON = "d1_no_city_not_live"
V2_D2_NO_LIVE_DISABLED_REJECT_REASON = "d2_no_live_disabled"
V2_D2_NO_CITY_REJECT_REASON = "d2_no_city_not_live"
V2_D1_NO_EDGE_REJECT_REASON = "d1_no_edge_below_min"
V2_D2_NO_EDGE_REJECT_REASON = "d2_no_edge_below_min"
V2_D1_NO_BAND_REJECT_REASON = "d1_no_entry_band_block"
V2_D2_NO_BAND_REJECT_REASON = "d2_no_entry_band_block"
V2_LIVE_NO_MISSING_PRICE_REJECT_REASON = "live_no_missing_price"
V2_LIVE_NO_MISSING_EDGE_REJECT_REASON = "live_no_missing_edge"
V2_LIVE_NO_85C_PLUS_REJECT_REASON = "live_no_85c_plus_block"
V2_POSTED_LIVE_NO_85C_PLUS_REJECT_REASON = "posted_live_no_85c_plus_block"
V2_D2_OLS_XGB_CONFIRMATION_REJECT_REASON = "d2_ols_xgb_confirmation_missing"
V2_LIVE_SAME_KEY_EXPOSURE_REJECT_REASON = "same_key_exposure_cap"
V2_XGB_LIVE_PILOT_ENABLED = _env_bool("V2_XGB_LIVE_PILOT_ENABLED", True)
V2_XGB_LIVE_PILOT_REJECT_REASON = "xgb_live_pilot_disabled"
V2_XGB_D2_LIVE_REJECT_REASON = "xgb_d2_live_disabled"
V2_XGB_LIVE_SIZE_MULTIPLIER = _env_float_strict("V2_XGB_LIVE_SIZE_MULTIPLIER", 0.25)
V2_XGB_LIVE_MAX_SIZE_USD = _env_float_strict("V2_XGB_LIVE_MAX_SIZE_USD", 10.0)
V2_LIVE_NO_70_85C_REJECT_REASON = "live_no_70_85c_block"
V2_POSTED_LIVE_NO_70_85C_REJECT_REASON = "posted_live_no_70_85c_block"
V2_XGB_NO_70_85C_REJECT_REASON = V2_LIVE_NO_70_85C_REJECT_REASON
V2_XGB_MISSING_PRICE_REJECT_REASON = "xgb_missing_price"
V2_D2_LIVE_ENABLED = _env_bool("V2_D2_LIVE_ENABLED", True)
V2_D1_D2_NO_LIVE_BUDGET_USD = _env_float_strict(
    "V2_D1_D2_NO_LIVE_BUDGET_USD",
    2200.0,
    min_value=1.0,
)
V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT = _env_float_strict(
    "V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT",
    0.50,
)
V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT = _env_float_strict(
    "V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT",
    0.50,
)
_live_no_sleeve_budget_pct_sum = V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT + V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT
if _live_no_sleeve_budget_pct_sum > 1.0 + 1e-9:
    raise ValueError(
        "D1/D2 live sleeve budget percentages must sum to <= 1.0, got "
        f"{_live_no_sleeve_budget_pct_sum}"
    )
V2_D1_NO_MIN_EDGE = _env_float_strict("V2_D1_NO_MIN_EDGE", 0.08)
V2_D2_NO_MIN_EDGE = _env_float_strict("V2_D2_NO_MIN_EDGE", 0.10)
V2_NO_BLOCK_85C_PLUS = _env_bool("V2_NO_BLOCK_85C_PLUS", True)
V2_D2_NO_REQUIRE_XGB_CONFIRM = _env_bool("V2_D2_NO_REQUIRE_XGB_CONFIRM", False)
V2_D1_NO_BLOCKED_ENTRY_BANDS = _env_csv_set("V2_D1_NO_BLOCKED_ENTRY_BANDS", "70-85c")
V2_D2_NO_BLOCKED_ENTRY_BANDS = _env_csv_set("V2_D2_NO_BLOCKED_ENTRY_BANDS", "")
V2_NO_EMPTY_BOOK_PASSIVE_ENABLED = _env_bool("V2_NO_EMPTY_BOOK_PASSIVE_ENABLED", True)
V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME = "passive_no_empty_book"
V2_NO_EMPTY_BOOK_PASSIVE_MIN_EDGE = _env_float_strict(
    "V2_NO_EMPTY_BOOK_PASSIVE_MIN_EDGE",
    0.15,
)
V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER = _env_float_strict(
    "V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER",
    0.25,
)
V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD = _env_float_strict(
    "V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD",
    25.0,
)
V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS = _env_int_strict(
    "V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS",
    10,
)
V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD = _env_float_strict(
    "V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD",
    200.0,
)
V2_NO_EMPTY_BOOK_PASSIVE_TTL_S = _env_int_strict(
    "V2_NO_EMPTY_BOOK_PASSIVE_TTL_S",
    120,
    min_value=30,
)
V2_NO_EMPTY_BOOK_PASSIVE_REJECT_REASON = "no_empty_book_passive_cap"
V2_D1_YES_LOTTO_LIVE_ENABLED = _env_bool("V2_D1_YES_LOTTO_LIVE_ENABLED", True)
# Candidate generation remains enabled so D1 YES can be measured in shadow.
# Live order placement is paused by default after live OLS D1 YES underperformed.
V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED = _env_bool(
    "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED",
    False,
)
V2_D1_YES_LOTTO_LIVE_BUDGET_USD = _env_float_strict(
    "V2_D1_YES_LOTTO_LIVE_BUDGET_USD",
    1500.0,
    min_value=1.0,
)
V2_D1_YES_LOTTO_MAX_SIZE_USD = _env_float_strict(
    "V2_D1_YES_LOTTO_MAX_SIZE_USD",
    100.0,
    min_value=1.0,
)
V2_D1_YES_LOTTO_MAX_ENTRY_PRICE = _env_float_strict(
    "V2_D1_YES_LOTTO_MAX_ENTRY_PRICE",
    0.10,
)
V2_D1_YES_LOTTO_MIN_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_MIN_EDGE",
    0.0,
)
V2_D1_YES_LOTTO_MAX_ABS_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_MAX_ABS_EDGE",
    0.15,
)
V2_D1_YES_LOTTO_PASSIVE_TTL_S = _env_int_strict(
    "V2_D1_YES_LOTTO_PASSIVE_TTL_S",
    120,
    min_value=30,
)
V2_D1_YES_LOTTO_ESCALATION_ENABLED = _env_bool("V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S = _env_int_strict(
    "V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S",
    30,
    min_value=10,
)
V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS = _env_int_strict(
    "V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS",
    4,
    min_value=1,
)
V2_D1_YES_LOTTO_ESCALATION_TICK_STEP = _env_float_strict(
    "V2_D1_YES_LOTTO_ESCALATION_TICK_STEP",
    0.01,
)
V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE",
    0.0,
)
V2_D1_YES_LOTTO_REVAL_INTERVAL_S = _env_int_strict(
    "V2_D1_YES_LOTTO_REVAL_INTERVAL_S",
    30,
    min_value=10,
)
V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S = _env_int_strict(
    "V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S",
    300,
    min_value=60,
)
V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE",
    0.015,
)
V2_D1_YES_LOTTO_MIN_TICKET_USD = _env_float_strict(
    "V2_D1_YES_LOTTO_MIN_TICKET_USD",
    5.0,
    min_value=0.0,
)
V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS = _env_int_strict(
    "V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS",
    4,
    min_value=0,
)
V2_D0_XGB_LIVE_ENABLED = _env_bool("V2_D0_XGB_LIVE_ENABLED", True)
V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE = _env_bool(
    "V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE",
    True,
)
V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED = _env_bool(
    "V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED",
    False,
)
V2_D0_XGB_LIVE_BUDGET_USD = _env_float_strict(
    "V2_D0_XGB_LIVE_BUDGET_USD",
    2500.0,
    min_value=1.0,
)
V2_D0_XGB_NO_BUDGET_USD = _env_float_strict(
    "V2_D0_XGB_NO_BUDGET_USD",
    1750.0,
    min_value=0.0,
)
V2_D0_XGB_YES_BUDGET_USD = _env_float_strict(
    "V2_D0_XGB_YES_BUDGET_USD",
    750.0,
    min_value=0.0,
)
_d0_xgb_side_budget_sum = V2_D0_XGB_NO_BUDGET_USD + V2_D0_XGB_YES_BUDGET_USD
if _d0_xgb_side_budget_sum > V2_D0_XGB_LIVE_BUDGET_USD + 1e-9:
    raise ValueError(
        "D0 XGB side budgets must sum to <= live budget, got "
        f"{_d0_xgb_side_budget_sum} > {V2_D0_XGB_LIVE_BUDGET_USD}"
    )
V2_D0_XGB_MAX_CITY_DAY_USD = _env_float_strict(
    "V2_D0_XGB_MAX_CITY_DAY_USD",
    200.0,
    min_value=1.0,
)
V2_D0_XGB_NO_MAX_CITY_DAY_USD = _env_float_strict(
    "V2_D0_XGB_NO_MAX_CITY_DAY_USD",
    150.0,
    min_value=1.0,
)
V2_D0_XGB_YES_MAX_CITY_DAY_USD = _env_float_strict(
    "V2_D0_XGB_YES_MAX_CITY_DAY_USD",
    75.0,
    min_value=1.0,
)
V2_D0_XGB_NO_MAX_SIZE_USD = _env_float_strict(
    "V2_D0_XGB_NO_MAX_SIZE_USD",
    75.0,
    min_value=1.0,
)
V2_D0_XGB_YES_CORE_MAX_SIZE_USD = _env_float_strict(
    "V2_D0_XGB_YES_CORE_MAX_SIZE_USD",
    50.0,
    min_value=1.0,
)
V2_D0_XGB_YES_LOTTO_MAX_SIZE_USD = _env_float_strict(
    "V2_D0_XGB_YES_LOTTO_MAX_SIZE_USD",
    30.0,
    min_value=1.0,
)
V2_D0_XGB_YES_EXPENSIVE_MAX_SIZE_USD = _env_float_strict(
    "V2_D0_XGB_YES_EXPENSIVE_MAX_SIZE_USD",
    25.0,
    min_value=1.0,
)
V2_D0_XGB_MIN_POST_NOTIONAL_USD = _env_float_strict(
    "V2_D0_XGB_MIN_POST_NOTIONAL_USD",
    1.05,
    min_value=1.0,
)
V2_D0_XGB_MIN_ORDER_SHARES = _env_float_strict(
    "V2_D0_XGB_MIN_ORDER_SHARES",
    5.0,
    min_value=0.0,
)
V2_D0_XGB_MIN_EDGE = _env_float_strict("V2_D0_XGB_MIN_EDGE", 0.05)
V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN = _env_float_strict(
    "V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN",
    75.0,
)
V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN = _env_float_strict(
    "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN",
    15.0,
)
V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN = _env_float_strict(
    "V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN",
    20.0,
)
V2_D0_XGB_STRATEGY_ROUTER_ENABLED = _env_bool_strict(
    "V2_D0_XGB_STRATEGY_ROUTER_ENABLED",
    True,
)
V2_D0_XGB_STRATEGY_ROUTER_VERSION = os.environ.get(
    "V2_D0_XGB_STRATEGY_ROUTER_VERSION",
    "v1_2026_05_29",
)
V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER = _env_float_bounded(
    "V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER",
    0.25,
)
V2_D0_XGB_YES_LOTTO_MULTIPLIER = _env_float_bounded(
    "V2_D0_XGB_YES_LOTTO_MULTIPLIER",
    0.50,
)
V2_D0_XGB_SHORT_PEAK_MULTIPLIER = _env_float_bounded(
    "V2_D0_XGB_SHORT_PEAK_MULTIPLIER",
    0.50,
)
V2_D0_XGB_LOCAL_NOON_MULTIPLIER = _env_float_bounded(
    "V2_D0_XGB_LOCAL_NOON_MULTIPLIER",
    0.50,
)
V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER = _env_float_bounded(
    "V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER",
    0.25,
)
V2_D0_XGB_IEM_MULTIPLIER = _env_float_bounded(
    "V2_D0_XGB_IEM_MULTIPLIER",
    0.50,
)
V2_D0_XGB_CITY_DRAWDOWN_USD = _env_float_max("V2_D0_XGB_CITY_DRAWDOWN_USD", -40.0)
V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT = _env_int_strict(
    "V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT",
    2,
)
V2_METAR_FAST_ENABLED = _env_bool("V2_METAR_FAST_ENABLED", True)
V2_METAR_FAST_INTERVAL_S = _env_int_strict(
    "V2_METAR_FAST_INTERVAL_S",
    180,
    min_value=60,
)
V2_METAR_FAST_MIN_REQUEST_GAP_S = _env_int_strict(
    "V2_METAR_FAST_MIN_REQUEST_GAP_S",
    60,
    min_value=30,
)
V2_METAR_FAST_BACKOFF_BASE_S = _env_int_strict(
    "V2_METAR_FAST_BACKOFF_BASE_S",
    60,
    min_value=30,
)
V2_METAR_FAST_BACKOFF_MAX_S = _env_int_strict(
    "V2_METAR_FAST_BACKOFF_MAX_S",
    900,
    min_value=60,
)
V2_IEM_BATCH_ENABLED = _env_bool("V2_IEM_BATCH_ENABLED", True)
V2_IEM_429_COOLDOWN_S = _env_int_strict(
    "V2_IEM_429_COOLDOWN_S",
    1800,
    min_value=60,
)
V2_D0_SOURCE_STALE_ALERT_PCT = _env_float_strict(
    "V2_D0_SOURCE_STALE_ALERT_PCT",
    0.40,
    min_value=0.0,
)
V2_D0_SOURCE_STALE_ALERT_CYCLES = _env_int_strict(
    "V2_D0_SOURCE_STALE_ALERT_CYCLES",
    2,
    min_value=1,
)
V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES = frozenset({"wu_intraday", "iem_asos", "metar"})


def d0_xgb_live_source_age_limit_min(observed_max_source: str | None) -> float:
    source = normalize_observation_source(observed_max_source)
    if source == "metar":
        return V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN
    return V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN


V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER = _env_float_strict(
    "V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER",
    0.50,
)
V2_D0_XGB_BLOCK_OPEN_METEO_LIVE = _env_bool("V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", True)
V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE = _env_bool("V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE", True)
V2_D0_XGB_WALLET_PATTERN_MODE = (
    os.environ.get(
        "V2_D0_XGB_WALLET_PATTERN_MODE",
        "shadow",
    )
    .strip()
    .lower()
)
if V2_D0_XGB_WALLET_PATTERN_MODE not in {"shadow", "strict"}:
    raise ValueError("V2_D0_XGB_WALLET_PATTERN_MODE must be 'shadow' or 'strict'")
V2_D0_XGB_REVAL_INTERVAL_S = _env_int_strict(
    "V2_D0_XGB_REVAL_INTERVAL_S",
    20,
    min_value=10,
)
V2_D0_XGB_MAX_ATTEMPT_AGE_S = _env_int_strict(
    "V2_D0_XGB_MAX_ATTEMPT_AGE_S",
    240,
    min_value=60,
)
V2_D0_XGB_GHOST_AUTO_RECONCILE_ENABLED = True
V2_D0_XGB_GHOST_AUTO_MIN_AGE_S = V2_D0_XGB_MAX_ATTEMPT_AGE_S
V2_D0_XGB_GHOST_AUTO_MAX_AGE_S = 6 * 60 * 60
V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS = 2
V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON = "auto_reconciled_no_clob_order_found"
V2_D0_XGB_PASSIVE_IMPROVEMENTS_BEFORE_CROSS = _env_int_strict(
    "V2_D0_XGB_PASSIVE_IMPROVEMENTS_BEFORE_CROSS",
    4,
    min_value=0,
)
V2_D0_XGB_TICK_STEP = _env_float_strict("V2_D0_XGB_TICK_STEP", 0.01)
V2_D0_XGB_YES_RETAINED_EDGE_MIN = _env_float_strict(
    "V2_D0_XGB_YES_RETAINED_EDGE_MIN",
    0.05,
)
V2_D0_XGB_NO_RETAINED_EDGE_MIN = _env_float_strict(
    "V2_D0_XGB_NO_RETAINED_EDGE_MIN",
    0.03,
)
V2_D0_XGB_NO_EXPENSIVE_RETAINED_EDGE_MIN = _env_float_strict(
    "V2_D0_XGB_NO_EXPENSIVE_RETAINED_EDGE_MIN",
    0.02,
)
_d0_xgb_live_cities_env = os.environ.get("V2_D0_XGB_LIVE_CITIES", "")
_env_d0_xgb_live_cities = {
    city.strip() for city in _d0_xgb_live_cities_env.split(",") if city.strip()
}
if _d0_xgb_live_cities_env and not _env_d0_xgb_live_cities:
    raise ValueError("V2_D0_XGB_LIVE_CITIES override parsed to an empty city set")
_validate_city_names("V2_D0_XGB_LIVE_CITIES", _env_d0_xgb_live_cities)
V2_D0_XGB_LIVE_CITIES: set[str] = (
    _env_d0_xgb_live_cities if _d0_xgb_live_cities_env else set(ROOT_CITIES)
)

V2_D0_XGB_ALGO_NAME = "d0_xgb_running_max_limit_escalation"
V2_D0_XGB_STAGE_PASSIVE = "passive"
V2_D0_XGB_STAGE_IMPROVE = "improve"
V2_D0_XGB_STAGE_CROSS = "cross"

V2_D0_XGB_DISABLED_REJECT_REASON = "d0_xgb_disabled"
V2_D0_XGB_NOT_D0_REJECT_REASON = "d0_xgb_not_d0"
V2_D0_XGB_SOURCE_REJECT_REASON = "d0_xgb_unsupported_source"
V2_D0_XGB_PRICE_REJECT_REASON = "d0_xgb_invalid_price"
V2_D0_XGB_EDGE_REJECT_REASON = "d0_xgb_edge_below_min"
V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON = "d0_xgb_open_meteo_live_block"
V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON = "d0_xgb_edge_5_10_block"
V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON = "d0_xgb_yes_lotto_15_plus_block"
V2_D0_XGB_SOURCE_STALE_REJECT_REASON = "d0_xgb_running_max_source_stale"
V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON = "d0_xgb_observed_source_missing"
V2_D0_XGB_OBSERVED_SOURCE_UNKNOWN_REJECT_REASON = "d0_xgb_observed_source_unknown"
V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON = "d0_xgb_observed_source_disallowed_nws"
V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON = (
    "d0_xgb_observed_source_disallowed_open_meteo"
)
V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_REJECT_REASON = "d0_xgb_observed_source_disallowed"
V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON = "d0_xgb_observed_age_invalid"
V2_D0_XGB_OBSERVED_AGE_STALE_LEGACY_REJECT_REASON = "d0_xgb_observed_age_stale_gt_15m"
V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON = "d0_xgb_observed_age_stale_gt_source_limit"
V2_D0_XGB_BUDGET_REJECT_REASON = "d0_xgb_budget_cap"
V2_D0_XGB_CITY_BUDGET_REJECT_REASON = "d0_xgb_city_budget_cap"
V2_D0_XGB_CITY_REJECT_REASON = "d0_xgb_city_not_enabled"
V2_D0_XGB_WALLET_PATTERN_UNKNOWN_REJECT_REASON = "d0_xgb_wallet_pattern_unknown"
V2_D0_XGB_WALLET_PATTERN_AVOID_REJECT_REASON = "d0_xgb_wallet_pattern_avoid"

V2_D1_YES_LOTTO_STAGE_PASSIVE = "passive"
V2_D1_YES_LOTTO_STAGE_IMPROVE = "improve"
V2_D1_YES_LOTTO_STAGE_CROSS = "cross"

V2_D1_YES_LOTTO_TERMINAL_FILLED = "filled"
V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL = "partial_then_cancel"
V2_D1_YES_LOTTO_TERMINAL_STALE = "cancel_stale"
V2_D1_YES_LOTTO_TERMINAL_EDGE_GONE = "cancel_edge_gone"
V2_D1_YES_LOTTO_TERMINAL_PRICE_NOT_LOTTO = "cancel_price_not_lotto"
V2_D1_YES_LOTTO_TERMINAL_BUDGET = "cancel_budget"
V2_D1_YES_LOTTO_TERMINAL_CLOB_ERROR = "cancel_clob_error"
V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY = "cancel_shadow_only"
V2_D1_YES_LOTTO_DISABLED_REJECT_REASON = "d1_yes_lotto_disabled"
V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON = "d1_yes_lotto_shadow_only"
V2_D1_YES_LOTTO_CITY_REJECT_REASON = "d1_yes_lotto_city_not_live"
V2_D1_YES_LOTTO_PRICE_REJECT_REASON = "d1_yes_lotto_price_not_lotto"
V2_D1_YES_LOTTO_EDGE_REJECT_REASON = "d1_yes_lotto_edge_out_of_band"
V2_D1_YES_LOTTO_SOURCE_REJECT_REASON = "d1_yes_lotto_unsupported_source"
V2_D1_YES_LOTTO_DISAGREEMENT_REJECT_REASON = "d1_yes_lotto_xgb_only_ols_no_shadow"
V2_D1_YES_LOTTO_BUDGET_REJECT_REASON = "d1_yes_lotto_budget_cap"
V2_D1_YES_LOTTO_CITY_BUDGET_REJECT_REASON = "d1_yes_lotto_city_budget_cap"

# City whitelist for live orders. Empty = all cities (dry mode ignores this).
# Comma-separated env var or hardcoded list. Only these cities generate live orders.
# Earlier Apr 15-29 roster history is preserved in docs/STORIES.md and
# docs/CHANGELOG.md. Apr 30 promotes a lead-aware NO-only rollout: D1 and D2
# each have their own top-10 roster, and the legacy global live whitelist is the
# union for defense-in-depth at the signal-engine and OMS boundaries.
_live_cities_env = os.environ.get("V2_LIVE_CITIES", "")

_DEFAULT_D1_NO_LIVE_ALLOCATIONS = {
    "Karachi": 0.11,
    "Seattle": 0.10,
    "Paris": 0.09,
    "San Francisco": 0.08,
    "Miami": 0.08,
    "Shenzhen": 0.07,
    "Madrid": 0.07,
    "Toronto": 0.06,
    "Tokyo": 0.06,
    "Warsaw": 0.06,
    "Shanghai": 0.05,
    "Mexico City": 0.05,
    "NYC": 0.04,
    "Istanbul": 0.04,
    "Houston": 0.04,
}
_DEFAULT_D2_NO_LIVE_ALLOCATIONS = {
    "Istanbul": 0.15,
    "Warsaw": 0.14,
    "Hong Kong": 0.12,
    "Busan": 0.11,
    "Chengdu": 0.10,
    "Moscow": 0.10,
    "Austin": 0.09,
    "Helsinki": 0.08,
    "Wuhan": 0.06,
    "Buenos Aires": 0.05,
}
_DEFAULT_D1_YES_LOTTO_LIVE_CITY_LIST = (
    "Austin",
    "Buenos Aires",
    "Chengdu",
    "Chicago",
    "Chongqing",
    "Dallas",
    "Denver",
    "Hong Kong",
    "Istanbul",
    "Jakarta",
    "Mexico City",
    "Moscow",
    "Paris",
    "Shanghai",
    "Shenzhen",
    "Singapore",
    "Taipei",
    "Tel Aviv",
    "Toronto",
)
_DEFAULT_D1_YES_LOTTO_LIVE_ALLOCATIONS = {
    city: 1.0 / len(_DEFAULT_D1_YES_LOTTO_LIVE_CITY_LIST)
    for city in _DEFAULT_D1_YES_LOTTO_LIVE_CITY_LIST
}
V2_D1_NO_LIVE_ALLOCATIONS = _allocations_from_env_or_default(
    "V2_D1_NO_LIVE_CITIES",
    _DEFAULT_D1_NO_LIVE_ALLOCATIONS,
)
V2_D2_NO_LIVE_ALLOCATIONS = _allocations_from_env_or_default(
    "V2_D2_NO_LIVE_CITIES",
    _DEFAULT_D2_NO_LIVE_ALLOCATIONS,
)
V2_D1_YES_LOTTO_LIVE_ALLOCATIONS = _allocations_from_env_or_default(
    "V2_D1_YES_LOTTO_LIVE_CITIES",
    _DEFAULT_D1_YES_LOTTO_LIVE_ALLOCATIONS,
)
V2_D1_NO_LIVE_CITIES = set(V2_D1_NO_LIVE_ALLOCATIONS)
V2_D2_NO_LIVE_CITIES = set(V2_D2_NO_LIVE_ALLOCATIONS)
V2_D1_YES_LOTTO_LIVE_CITIES = set(V2_D1_YES_LOTTO_LIVE_ALLOCATIONS)

_DEFAULT_LIVE_ALLOCATIONS = _combine_live_allocations(
    V2_D1_NO_LIVE_ALLOCATIONS,
    V2_D2_NO_LIVE_ALLOCATIONS,
    d1_weight=V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT,
    d2_weight=V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT,
)
V2_LIVE_PROBATION_CITIES = {"Lagos", "Guangzhou", "Kuala Lumpur"}
V2_LIVE_PROBATION_MAX_ALLOCATION = 0.02
V2_LIVE_PROBATION_READY_CITIES = _env_csv_set("V2_LIVE_PROBATION_READY_CITIES", "")
_validate_city_names("default live allocations", set(_DEFAULT_LIVE_ALLOCATIONS))
# Sanity: sum must equal 1.0. Use an explicit exception instead of assert so
# optimized Python runtimes cannot skip this live-capital invariant.
_validate_allocation_sum("live", _DEFAULT_LIVE_ALLOCATIONS)
_over_cap_probation_cities = sorted(
    city
    for city in V2_LIVE_PROBATION_CITIES
    if _DEFAULT_LIVE_ALLOCATIONS.get(city, 0.0) > V2_LIVE_PROBATION_MAX_ALLOCATION
)
if _over_cap_probation_cities:
    raise ValueError(
        "probation live allocations exceed cap: " + ", ".join(_over_cap_probation_cities)
    )
_unknown_probation_ready_cities = sorted(V2_LIVE_PROBATION_READY_CITIES - V2_LIVE_PROBATION_CITIES)
if _unknown_probation_ready_cities:
    raise ValueError(
        "V2_LIVE_PROBATION_READY_CITIES contains non-probation cities: "
        + ", ".join(_unknown_probation_ready_cities)
    )
_DEFAULT_LIVE_CITIES = set(_DEFAULT_LIVE_ALLOCATIONS) | V2_D1_YES_LOTTO_LIVE_CITIES
_env_live_cities = {c.strip() for c in _live_cities_env.split(",") if c.strip()}
if _live_cities_env and not _env_live_cities:
    raise ValueError("V2_LIVE_CITIES override parsed to an empty city set")
_unknown_env_live_cities = sorted(_env_live_cities - set(ROOT_CITIES))
if _unknown_env_live_cities:
    raise ValueError(
        "V2_LIVE_CITIES contains unknown cities: " + ", ".join(_unknown_env_live_cities)
    )
V2_LIVE_CITIES: set[str] = _env_live_cities if _live_cities_env else _DEFAULT_LIVE_CITIES
# Default live mode uses the reviewed weighted set above. An env override falls
# back to equal weights across the explicit override set.
V2_LIVE_ALLOCATIONS: dict[str, float] = (
    {c: 1.0 / max(len(V2_LIVE_CITIES), 1) for c in V2_LIVE_CITIES}
    if _live_cities_env
    else dict(_DEFAULT_LIVE_ALLOCATIONS)
)


def live_no_lead_bucket(lead_hours: int | None) -> int | None:
    """Return canonical D1/D2 live lead bucket for rolling lead hours."""
    try:
        lead = int(lead_hours or 0)
    except (TypeError, ValueError):
        return None
    if 12 <= lead <= 24:
        return 24
    if 24 < lead <= 48:
        return 48
    return None


def is_d1_no_live_lead_hours(lead_hours: int | None) -> bool:
    """Return True for D-1 NO live policy lead."""
    return live_no_lead_bucket(lead_hours) == 24


def is_d1_yes_lotto_live_lead_hours(lead_hours: int | None) -> bool:
    """Return True for the D-1 YES lotto live sleeve lead."""
    return live_no_lead_bucket(lead_hours) == 24


def is_d2_no_live_lead_hours(lead_hours: int | None) -> bool:
    """Return True for D-2 NO live policy lead."""
    return live_no_lead_bucket(lead_hours) == 48


def is_live_no_lead_hours(lead_hours: int | None) -> bool:
    """Return True for NO live leads enabled by this rollout."""
    return is_d1_no_live_lead_hours(lead_hours) or is_d2_no_live_lead_hours(lead_hours)


def live_no_blocked_entry_bands_for_lead(lead_hours: int | None) -> set[str]:
    """Return live NO entry bands blocked for the rolling lead bucket."""
    bands: set[str] = set()
    if V2_NO_BLOCK_85C_PLUS:
        bands.add("85c+")
    if is_d1_no_live_lead_hours(lead_hours):
        bands.update(V2_D1_NO_BLOCKED_ENTRY_BANDS)
    elif is_d2_no_live_lead_hours(lead_hours):
        bands.update(V2_D2_NO_BLOCKED_ENTRY_BANDS)
    return bands


# Max lead hours for live. Apr 30 D2 rollout needs 48h, while D0 remains blocked
# by lead-aware live BUY policy.
V2_LIVE_MAX_LEAD_HOURS = _env_int("V2_LIVE_MAX_LEAD_HOURS", 48)


def live_no_allocation_for_lead(city: str, lead_hours: int | None) -> float:
    """Return the lead-specific NO allocation for live sizing."""
    if is_d1_no_live_lead_hours(lead_hours) and city in V2_D1_NO_LIVE_ALLOCATIONS:
        return V2_D1_NO_LIVE_ALLOCATIONS[city]
    if is_d2_no_live_lead_hours(lead_hours) and city in V2_D2_NO_LIVE_ALLOCATIONS:
        return V2_D2_NO_LIVE_ALLOCATIONS[city]
    return V2_LIVE_ALLOCATIONS.get(city, 0.0)


def live_no_budget_for_lead(lead_hours: int | None) -> float:
    """Return the configured D1/D2 NO sleeve budget in USD."""
    if is_d1_no_live_lead_hours(lead_hours):
        return V2_D1_D2_NO_LIVE_BUDGET_USD * V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT
    if is_d2_no_live_lead_hours(lead_hours):
        return V2_D1_D2_NO_LIVE_BUDGET_USD * V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT
    return 0.0


def live_yes_lotto_allocation_for_city(city: str) -> float:
    """Return D1 YES lotto city allocation."""
    return V2_D1_YES_LOTTO_LIVE_ALLOCATIONS.get(city, 0.0)


def live_yes_lotto_budget_for_lead(lead_hours: int | None) -> float:
    """Return the D1 YES lotto sleeve budget when the lead qualifies."""
    if is_d1_yes_lotto_live_lead_hours(lead_hours):
        return V2_D1_YES_LOTTO_LIVE_BUDGET_USD
    return 0.0


def is_d0_xgb_live_lead_hours(lead_hours: int | float | str | None) -> bool:
    if isinstance(lead_hours, bool):
        return False
    try:
        lead = float(str(lead_hours).strip()) if isinstance(lead_hours, str) else float(lead_hours)
    except (TypeError, ValueError):
        return False
    return math.isfinite(lead) and lead == 0.0


def d0_xgb_price_tier(price: float | None) -> str | None:
    try:
        px = float(price)
    except (TypeError, ValueError):
        return None
    if not (px > 0.0 and px < 1.0):
        return None
    if px < 0.10:
        return "lotto"
    if px < 0.50:
        return "core"
    return "expensive"


def d0_xgb_edge_bucket(edge: float | None) -> str:
    try:
        value = abs(float(edge))
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(value):
        return "unknown"
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def d0_xgb_source_quality(
    observed_max_source: str | None,
    observed_max_age_min: float | None,
) -> str:
    source = normalize_observation_source(observed_max_source)
    try:
        age = float(observed_max_age_min)
    except (TypeError, ValueError):
        return "blocked"
    if not math.isfinite(age):
        return "blocked"
    if not source or age < 0 or age > V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN:
        return "blocked"
    if source in D0_FULL_CONFIDENCE_SOURCES:
        return "full"
    if source in D0_REDUCED_CONFIDENCE_SOURCES:
        return "reduced"
    return "blocked"


def live_d0_xgb_observed_source_reject_reason(
    observed_max_source: str | None,
    observed_max_age_min: float | None,
) -> str | None:
    raw_source = str(observed_max_source or "").strip()
    if not raw_source:
        return V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON

    source = normalize_observation_source(raw_source)
    if source is None:
        return V2_D0_XGB_OBSERVED_SOURCE_UNKNOWN_REJECT_REASON
    if source == "nws_latest":
        return V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    if source == "open_meteo_proxy":
        return V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    if source not in V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES:
        return V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_REJECT_REASON

    try:
        age = float(observed_max_age_min)
    except (TypeError, ValueError):
        return V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    if not math.isfinite(age) or age < 0:
        return V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    if age > d0_xgb_live_source_age_limit_min(source):
        return V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON

    return None


def d0_xgb_wallet_pattern_reject_reason(label: str | None) -> str | None:
    if V2_D0_XGB_WALLET_PATTERN_MODE != "strict":
        return None
    normalized = str(label or "").strip().lower()
    if normalized == "wallet_pattern_avoid":
        return V2_D0_XGB_WALLET_PATTERN_AVOID_REJECT_REASON
    if normalized == "wallet_pattern_strong":
        return None
    return V2_D0_XGB_WALLET_PATTERN_UNKNOWN_REJECT_REASON


def live_d0_xgb_reject_reason(
    *,
    city: str,
    lead_hours: int | None,
    side: str,
    price: float | None,
    edge: float | None,
    signal_source: str,
    variant: str | None,
    observed_max_source: str | None,
    observed_max_age_min: float | None,
) -> str | None:
    if not V2_D0_XGB_LIVE_ENABLED:
        return V2_D0_XGB_DISABLED_REJECT_REASON
    if not is_d0_xgb_live_lead_hours(lead_hours):
        return V2_D0_XGB_NOT_D0_REJECT_REASON
    if str(signal_source or "").lower() != "xgb" or str(variant or "") != "xgb_base":
        return V2_D0_XGB_SOURCE_REJECT_REASON
    if city not in V2_D0_XGB_LIVE_CITIES:
        return V2_D0_XGB_CITY_REJECT_REASON

    normalized_side = str(side or "").upper()
    if normalized_side not in {"YES", "NO"}:
        return V2_LIVE_BUY_INVALID_SIDE_REJECT_REASON

    tier = d0_xgb_price_tier(price)
    if tier is None:
        return V2_D0_XGB_PRICE_REJECT_REASON

    try:
        raw_edge = float(edge)
    except (TypeError, ValueError):
        return V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
    if not math.isfinite(raw_edge):
        return V2_LIVE_NO_MISSING_EDGE_REJECT_REASON

    if normalized_side == "YES":
        if raw_edge < V2_D0_XGB_MIN_EDGE:
            return V2_D0_XGB_EDGE_REJECT_REASON
    elif raw_edge > -V2_D0_XGB_MIN_EDGE:
        return V2_D0_XGB_EDGE_REJECT_REASON

    abs_edge = abs(raw_edge)
    source_reject = live_d0_xgb_observed_source_reject_reason(
        observed_max_source,
        observed_max_age_min,
    )
    if source_reject is not None:
        return source_reject

    if V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE and d0_xgb_edge_bucket(raw_edge) == "5-10%":
        return V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON
    if normalized_side == "YES" and tier == "lotto" and abs_edge >= 0.15:
        return V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON

    return None


def live_yes_lotto_reject_reason(
    *,
    city: str,
    lead_hours: int | None,
    side: str,
    price: float | None,
    edge: float | None,
    signal_source: str,
    xgb_confirmed: int | bool | None = None,
    xgb_disagree: int | bool | None = None,
) -> str | None:
    """Return a D1 YES lotto live reject reason, or None when eligible."""
    if not V2_D1_YES_LOTTO_LIVE_ENABLED:
        return V2_D1_YES_LOTTO_DISABLED_REJECT_REASON
    if str(side or "").upper() != "YES":
        return V2_LIVE_BUY_INVALID_SIDE_REJECT_REASON
    if not is_d1_yes_lotto_live_lead_hours(lead_hours):
        return V2_LIVE_BUY_NOT_D1_REJECT_REASON

    source = str(signal_source or "ols").lower()
    if source not in {"ols", "xgb"}:
        return V2_D1_YES_LOTTO_SOURCE_REJECT_REASON
    if source == "xgb" and int(xgb_disagree or 0) == 1:
        return V2_D1_YES_LOTTO_DISAGREEMENT_REJECT_REASON

    try:
        raw_price = float(price)
    except (TypeError, ValueError):
        return V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
    if not (raw_price > 0.0 and raw_price < V2_D1_YES_LOTTO_MAX_ENTRY_PRICE):
        return V2_D1_YES_LOTTO_PRICE_REJECT_REASON

    try:
        raw_edge = float(edge)
    except (TypeError, ValueError):
        return V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
    if not (raw_edge > V2_D1_YES_LOTTO_MIN_EDGE and raw_edge < V2_D1_YES_LOTTO_MAX_ABS_EDGE):
        return V2_D1_YES_LOTTO_EDGE_REJECT_REASON

    if city not in V2_D1_YES_LOTTO_LIVE_CITIES:
        return V2_D1_YES_LOTTO_CITY_REJECT_REASON

    return None


# ── TP execution toggle ───────────────────────────────────────────
# When True: ExitMonitor submits tracked SELL orders through OMS on TP trigger.
# YES lotto only (3x/15%/75%). Shadow-validated: hold PF 2.56 → TP PF 3.78.
# H2 plumbing verified Apr 17 (1 dry tracked SELL filled end-to-end).
TP_EXECUTE_SELLS = os.environ.get("V2_TP_EXECUTE_SELLS", "true").lower() == "true"

# H19: segment gate for TP exits. Dry mode uses this set directly. Live mode
# keeps legacy trailing TP restricted in PositionManager, while D0 XGB fixed TP
# can execute across enabled US and international cities.
# BBO-corrected sweep Apr 19 (bid/ask fills + entry-time path anchoring):
#   yes_lotto 4.0x: +$1,273 delta, PF 2.35→6.15 (upgraded from 3x)
#   yes_edge_5_plus 2.0x: +$108 delta, PF 1.04→1.24 (unchanged)
#   no_mid 1.05x: -$327 delta on 315 positions — DISABLED (spread at exit consumes gain)
#   no_expensive 1.2x: -$542 delta on 547 positions — DISABLED
#   no_core 1.5x: $0 delta (disabled, insufficient edge to justify)
TP_SHADOW_EXECUTE_ENABLED = os.environ.get("V2_TP_SHADOW_EXECUTE_ENABLED", "true").lower() == "true"
TP_SHADOW_EXECUTE_SEGMENTS = _env_csv_set(
    "V2_TP_SHADOW_EXECUTE_SEGMENTS",
    "yes_lotto,yes_lotto_tail,yes_edge_5_plus,d0_xgb_yes_lotto_fixed_tp,d0_xgb_no_fixed_tp",
)
# Safety: warn if broad legacy NO segments are configured. The source-gated
# d0_xgb_no_fixed_tp segment is the only approved live NO TP path.
_NO_LEGACY_HARMFUL_SEGMENTS = {"no_core", "no_mid", "no_expensive", "safety"}
if TP_SHADOW_EXECUTE_SEGMENTS & _NO_LEGACY_HARMFUL_SEGMENTS:
    import logging as _log

    _log.getLogger(__name__).warning(
        "TP_SHADOW_EXECUTE_SEGMENTS contains broad legacy NO segments %s. "
        "Only d0_xgb_no_fixed_tp is approved for live NO TP.",
        TP_SHADOW_EXECUTE_SEGMENTS & _NO_LEGACY_HARMFUL_SEGMENTS,
    )

# ── XGB training toggle ──────────────────────────────────────────────
# When False: skip XGB weekly retrain + daily warm-start entirely.
# OLS is primary model; XGB is shadow only. Disable to reduce CPU + DB load.
XGB_TRAINING_ENABLED = os.environ.get("V2_XGB_TRAINING", "false").lower() == "true"

# ── Story 9: order hash validation ──────────────────────────────────────
# Number of live orders with both order_hash and clob_order_id that must
# match before hash-based startup recovery is trusted. On first mismatch,
# hash recovery is disabled for the running process.
HASH_VALIDATION_COUNT = int(os.environ.get("V2_HASH_VALIDATION_COUNT", "5"))

# ── Execution routing (#75) ────────────────────────────────────────────
# Limit-first: all orders use PassiveLimit with side-specific slippage tolerance.
# YES lottos have higher tolerance (asymmetric payoff absorbs slippage).
# NO has tight tolerance (thin margins, every cent matters).
YES_SLIP_TOLERANCE = 0.15  # Accept YES fills up to 15% above signal price
NO_SLIP_TOLERANCE = 0.05  # Accept NO fills up to 5% above signal price

# ── Order lifecycle / revalidation ──────────────────────────────────
ORDER_TTL_LIVE_S = 21600  # 6h — aligned to GFS forecast cycle
ORDER_TTL_DRY_S = 43200  # 12h — dry can be more patient
ORDER_D0_CUTOFF_H = 15  # Cancel D-0 orders past 3pm local (peak temp hour)
ORDER_REVAL_INTERVAL_S = 900  # 15 min — piggyback on signal cycle
ORDER_MIN_EDGE = 0.03  # Cancel if edge drops below 3%

# ── Timing ───────────────────────────────────────────────────────────

SYNC_BRIDGE_INTERVAL = 60  # Sync SQLite → Redis every 60s
TRAINER_INTERVAL = 6 * 3600  # Refit models every 6 hours
WS_RECONNECT_BASE = 5  # Initial reconnect delay (seconds)
WS_RECONNECT_MAX = 60  # Max reconnect delay
WS_HEARTBEAT = 30  # Ping interval

# ── Running Max Guard (Pillar 1) ───────────────────────────────────────
# Shadow rollout default (Apr 18): walk-forward replay stayed positive with an
# earlier floor and slightly lower min p_hit, but runtime evidence is still
# shadow-only until replay/runtime reconciliation clears.
GUARD_SHADOW = os.environ.get("V2_GUARD_SHADOW", "true").lower() == "true"
GUARD_MIN_ENTRY_PRICE = 0.60  # Only guard NO positions >= 60c entry
GUARD_FLOOR_HOUR = _env_int(
    "V2_GUARD_FLOOR_HOUR", 13
)  # Apr 18 shadow recalibration: modestly higher coverage than 15h on held-out replay
GUARD_EV_MARGIN = 0.030  # Fitted from replay — exit_ev must exceed hold_ev by this
GUARD_EXIT_SLIPPAGE = 0.02  # 2% assumed slippage on guard exit sells
# Minimum p_bucket_hit to fire the guard in shadow mode.
# Apr 18 walk-forward replay favored 0.25 over 0.30 once floor_hour moved to 13,
# while keeping the 60c minimum entry gate unchanged.
GUARD_MIN_P_HIT = _env_float("V2_GUARD_MIN_P_HIT", 0.25)
GUARD_OBS_MAX_AGE_S = 7200  # Skip guard if Redis obs > 2h stale

# ── Story 14: INTL OLS NO runtime guardrails ─────────────────────────
# Block NO on severe model-vs-panel divergence, and require XGB confirmation
# when available. Designed as a live runtime safety layer (no retrain needed).
INTL_OLS_NO_DIVERGENCE_BLOCK_C = _env_float("V2_INTL_OLS_NO_DIVERGENCE_BLOCK_C", 3.0)
INTL_OLS_NO_DIVERGENCE_MIN_MODELS = max(1, _env_int("V2_INTL_OLS_NO_DIVERGENCE_MIN_MODELS", 5))

# Panel-gap circuit breaker — independent of guardrail_mode
# A-Hard: catastrophic model failure, blocks all signals for the city-cycle
PANEL_GAP_HARD_BLOCK_F = _env_float("V2_PANEL_GAP_HARD_BLOCK_F", 15.0)
PANEL_GAP_HARD_BLOCK_C = _env_float("V2_PANEL_GAP_HARD_BLOCK_C", 8.0)
# B-Shadow: elevated disagreement, logs warning but does not block
PANEL_GAP_SHADOW_WARN_F = _env_float("V2_PANEL_GAP_SHADOW_WARN_F", 10.0)
PANEL_GAP_SHADOW_WARN_C = _env_float("V2_PANEL_GAP_SHADOW_WARN_C", 5.0)
INTL_OLS_NO_XGB_CONFIRM_EDGE = _env_float("V2_INTL_OLS_NO_XGB_CONFIRM_EDGE", -0.03)
INTL_OLS_NO_XGB_FAIL_OPEN = os.environ.get("V2_INTL_OLS_NO_XGB_FAIL_OPEN", "true").lower() == "true"

# ── Story 17: carried INTL morning re-evaluation ───────────────────
# Forecast-driven pre-noon check for carried INTL NO positions.
# On divergence breach, block new adds for affected city/date/bucket pairs
# and emit operator-visible flags. This is log/block only (no auto-exit).
MORNING_REEVAL_ENABLED = os.environ.get("V2_MORNING_REEVAL_ENABLED", "true").lower() == "true"
MORNING_REEVAL_BLOCK_HOUR_LOCAL = max(
    0,
    min(23, _env_int("V2_MORNING_REEVAL_BLOCK_HOUR_LOCAL", 12)),
)
MORNING_REEVAL_DEBOUNCE_S = max(30, _env_int("V2_MORNING_REEVAL_DEBOUNCE_S", 300))
MORNING_REEVAL_MAX_FORECAST_AGE_S = max(
    900,
    _env_int("V2_MORNING_REEVAL_MAX_FORECAST_AGE_S", 14400),
)

# ── Story 16: model publish pathology audit ─────────────────────────
# Publish guardrails for model pathologies (effective weights + behavior).
# If any check fails, publish is blocked and last-good model state is kept.
MODEL_AUDIT_ENABLED = os.environ.get("V2_MODEL_AUDIT_ENABLED", "true").lower() == "true"
MODEL_AUDIT_MIN_WORST_WEIGHT = _env_float("V2_MODEL_AUDIT_MIN_WORST_WEIGHT", -1.5)
# Legacy count gate kept for comparison artifacts only. Story 20 no longer
# uses it as a hard publish block.
MODEL_AUDIT_MAX_NEGATIVE_WEIGHTS = max(0, _env_int("V2_MODEL_AUDIT_MAX_NEGATIVE_WEIGHTS", 8))
MODEL_AUDIT_MAX_NEGATIVE_RATIO_PCT = _env_float("V2_MODEL_AUDIT_MAX_NEGATIVE_RATIO_PCT", 50.0)
MODEL_AUDIT_MAX_NEGATIVE_SUM_ABS = _env_float("V2_MODEL_AUDIT_MAX_NEGATIVE_SUM_ABS", 3.0)
MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS = max(0, _env_int("V2_MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS", 24))
MODEL_AUDIT_MAX_EVAL_ROWS = max(20, _env_int("V2_MODEL_AUDIT_MAX_EVAL_ROWS", 180))
MODEL_AUDIT_MIN_PANEL_MODELS = max(1, _env_int("V2_MODEL_AUDIT_MIN_PANEL_MODELS", 3))
MODEL_AUDIT_PANEL_P95_MAX_C = _env_float("V2_MODEL_AUDIT_PANEL_P95_MAX_C", 3.0)
MODEL_AUDIT_PANEL_P95_MAX_F = _env_float("V2_MODEL_AUDIT_PANEL_P95_MAX_F", 5.0)
MODEL_AUDIT_PANEL_OVER_BLOCK_MAX_PCT = _env_float("V2_MODEL_AUDIT_PANEL_OVER_BLOCK_MAX_PCT", 40.0)

# ── Story 21: constrained ridge alpha selector ─────────────────────
# Use the most regularized alpha inside an admissible walk-forward MSE band.
# Global fits require more folds than per-lead fits because per-lead samples are smaller.
RIDGE_SELECTOR_GLOBAL_MIN_FOLDS = max(1, _env_int("V2_RIDGE_SELECTOR_GLOBAL_MIN_FOLDS", 5))
RIDGE_SELECTOR_PER_LEAD_MIN_FOLDS = max(1, _env_int("V2_RIDGE_SELECTOR_PER_LEAD_MIN_FOLDS", 3))
RIDGE_SELECTOR_GLOBAL_MIN_REL_MSE = _env_float("V2_RIDGE_SELECTOR_GLOBAL_MIN_REL_MSE", 0.01)
RIDGE_SELECTOR_GLOBAL_MAX_REL_MSE = _env_float("V2_RIDGE_SELECTOR_GLOBAL_MAX_REL_MSE", 0.03)
RIDGE_SELECTOR_PER_LEAD_MIN_REL_MSE = _env_float("V2_RIDGE_SELECTOR_PER_LEAD_MIN_REL_MSE", 0.02)
RIDGE_SELECTOR_PER_LEAD_MAX_REL_MSE = _env_float("V2_RIDGE_SELECTOR_PER_LEAD_MAX_REL_MSE", 0.05)
RIDGE_SELECTOR_STDERR_MULTIPLIER = _env_float("V2_RIDGE_SELECTOR_STDERR_MULTIPLIER", 1.0)

# ── Polymarket CLOB websocket ────────────────────────────────────────

CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
CLOB_REST_URL = "https://clob.polymarket.com"
