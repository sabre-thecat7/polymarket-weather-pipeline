"""V2-specific configuration: Redis, streams, TTLs."""

import os

from config import CITIES as ROOT_CITIES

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


def _env_int(name: str, default: int) -> int:
    """Parse int env var with safe fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    """Parse bool env var with safe fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_csv_set(name: str, default: str) -> set[str]:
    """Parse a comma-separated env var into a normalized string set."""
    raw = os.environ.get(name, default)
    return {item.strip() for item in raw.split(",") if item.strip()}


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

# ── Live mode constraints ────────────────────────────────────────────
V2_LIVE_ORDER_PLACEMENT_ENABLED = _env_bool("V2_LIVE_ORDER_PLACEMENT_ENABLED", False)
V2_LIVE_ORDER_PLACEMENT_REJECT_REASON = "clob_v2_readiness_gate"
V2_TINY_LIVE_MAX_ORDERS = _env_int("V2_TINY_LIVE_MAX_ORDERS", 0)
V2_TINY_LIVE_MAX_NOTIONAL_USD = _env_float("V2_TINY_LIVE_MAX_NOTIONAL_USD", 0.0)
V2_TINY_LIVE_REJECT_REASON = "tiny_live_cap"
V2_YES_LIVE_BUY_DISABLED_REJECT_REASON = "yes_live_buy_disabled"
V2_LIVE_BUY_NOT_D1_REJECT_REASON = "live_buy_not_d1"
V2_LIVE_BUY_INVALID_SIDE_REJECT_REASON = "invalid_live_side"
V2_LIVE_BUY_UNSUPPORTED_SOURCE_REJECT_REASON = "unsupported_live_signal_source"
V2_OLS_XGB_CONFIRMATION_REJECT_REASON = "ols_xgb_confirmation_missing"
V2_LIVE_PROBATION_READINESS_REJECT_REASON = "probation_city_readiness_incomplete"
V2_XGB_LIVE_PILOT_ENABLED = _env_bool("V2_XGB_LIVE_PILOT_ENABLED", True)
V2_XGB_LIVE_PILOT_REJECT_REASON = "xgb_live_pilot_disabled"
V2_XGB_LIVE_SIZE_MULTIPLIER = _env_float_strict("V2_XGB_LIVE_SIZE_MULTIPLIER", 0.25)
V2_XGB_LIVE_MAX_SIZE_USD = _env_float_strict("V2_XGB_LIVE_MAX_SIZE_USD", 10.0)
V2_LIVE_NO_70_85C_REJECT_REASON = "live_no_70_85c_block"
V2_XGB_NO_70_85C_REJECT_REASON = V2_LIVE_NO_70_85C_REJECT_REASON
V2_XGB_MISSING_PRICE_REJECT_REASON = "xgb_missing_price"

# City whitelist for live orders. Empty = all cities (dry mode ignores this).
# Comma-separated env var or hardcoded list. Only these cities generate live orders.
# Earlier Apr 15-26 roster history is preserved in docs/STORIES.md and
# docs/CHANGELOG.md. Apr 29 NR-1 replaces the default live roster with a
# NO-only D-1 target set based on post-epoch same-key OLS/XGB shadow review.
_live_cities_env = os.environ.get("V2_LIVE_CITIES", "")
# Apr 29 NO-only D-1 rebalance:
# - Live-city target policy (OLS D-1 NO when XGB confirms + XGB D-1 NO, with
#   all live NO BUYs outside the 70-85c NO price band) scored PF >= 1.5 in the
#   Apr 29 NR-6 replay.
# - All-city broad NO diluted to PF 1.15, so expansion stays selective.
# - Removed weaker default live cities: Ankara, Buenos Aires, Jakarta, Sao Paulo.
# - Added shadow pass cities: Beijing, Moscow, Tokyo, Chicago, Dallas.
# - Added capped probation cities: Lagos, Guangzhou, Kuala Lumpur.
# - Chengdu is retained by operator decision despite sitting just below PF 1.5.
_DEFAULT_LIVE_ALLOCATIONS = {
    "Istanbul": 0.12,
    "Chongqing": 0.11,
    "Singapore": 0.10,
    "Taipei": 0.08,
    "Beijing": 0.08,
    "Shenzhen": 0.07,
    "Moscow": 0.07,
    "Toronto": 0.06,
    "Shanghai": 0.06,
    "Tokyo": 0.06,
    "Chengdu": 0.05,
    "Chicago": 0.04,
    "Dallas": 0.04,
    "Lagos": 0.02,
    "Guangzhou": 0.02,
    "Kuala Lumpur": 0.02,
}
V2_LIVE_PROBATION_CITIES = {"Lagos", "Guangzhou", "Kuala Lumpur"}
V2_LIVE_PROBATION_MAX_ALLOCATION = 0.02
V2_LIVE_PROBATION_READY_CITIES = _env_csv_set("V2_LIVE_PROBATION_READY_CITIES", "")
_unknown_default_live_cities = sorted(set(_DEFAULT_LIVE_ALLOCATIONS) - set(ROOT_CITIES))
if _unknown_default_live_cities:
    raise ValueError(
        "default live allocations reference unknown cities: "
        + ", ".join(_unknown_default_live_cities)
    )
# Sanity: sum must equal 1.0. Use an explicit exception instead of assert so
# optimized Python runtimes cannot skip this live-capital invariant.
_default_live_allocation_sum = sum(_DEFAULT_LIVE_ALLOCATIONS.values())
if abs(_default_live_allocation_sum - 1.0) >= 1e-9:
    raise ValueError(f"live allocations must sum to 1.0, got {_default_live_allocation_sum}")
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
_DEFAULT_LIVE_CITIES = set(_DEFAULT_LIVE_ALLOCATIONS)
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
# Max lead hours for live (D-1 only = 24h, D-0+D-1 = 48h)
V2_LIVE_MAX_LEAD_HOURS = int(os.environ.get("V2_LIVE_MAX_LEAD_HOURS", "36"))

# ── TP execution toggle ───────────────────────────────────────────
# When True: ExitMonitor submits tracked SELL orders through OMS on TP trigger.
# YES lotto only (3x/15%/75%). Shadow-validated: hold PF 2.56 → TP PF 3.78.
# H2 plumbing verified Apr 17 (1 dry tracked SELL filled end-to-end).
TP_EXECUTE_SELLS = os.environ.get("V2_TP_EXECUTE_SELLS", "true").lower() == "true"

# H19: segment gate for TP exits. Dry mode uses this set directly; live mode
# also requires the position city to be INTL (celsius) inside PositionManager.
# BBO-corrected sweep Apr 19 (bid/ask fills + entry-time path anchoring):
#   yes_lotto 4.0x: +$1,273 delta, PF 2.35→6.15 (upgraded from 3x)
#   yes_edge_5_plus 2.0x: +$108 delta, PF 1.04→1.24 (unchanged)
#   no_mid 1.05x: -$327 delta on 315 positions — DISABLED (spread at exit consumes gain)
#   no_expensive 1.2x: -$542 delta on 547 positions — DISABLED
#   no_core 1.5x: $0 delta (disabled, insufficient edge to justify)
TP_SHADOW_EXECUTE_ENABLED = os.environ.get("V2_TP_SHADOW_EXECUTE_ENABLED", "true").lower() == "true"
TP_SHADOW_EXECUTE_SEGMENTS = _env_csv_set(
    "V2_TP_SHADOW_EXECUTE_SEGMENTS",
    "yes_lotto,yes_lotto_tail,yes_edge_5_plus",
)
# Safety: warn if any NO segments are configured (TP destroys value on all NO segments)
_NO_HARMFUL_SEGMENTS = {"no_core", "no_mid", "no_expensive", "safety"}
if TP_SHADOW_EXECUTE_SEGMENTS & _NO_HARMFUL_SEGMENTS:
    import logging as _log

    _log.getLogger(__name__).warning(
        "TP_SHADOW_EXECUTE_SEGMENTS contains harmful NO segments %s — no_expensive/no_core TP is not beneficial",
        TP_SHADOW_EXECUTE_SEGMENTS & _NO_HARMFUL_SEGMENTS,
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
