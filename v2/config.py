"""V2-specific configuration: Redis, streams, TTLs."""

import os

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


def _env_int(name: str, default: int) -> int:
    """Parse int env var with safe fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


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
# City whitelist for live orders. Empty = all cities (dry mode ignores this).
# Comma-separated env var or hardcoded list. Only these cities generate live orders.
# Apr 15 Story 11 follow-through: the default live set is now the post-epoch
# recommendation, weighted toward the current INTL winners instead of the old
# equal-weight 10-city book.
_live_cities_env = os.environ.get("V2_LIVE_CITIES", "")
_DEFAULT_LIVE_ALLOCATIONS = {
    "Taipei": 0.15,  # post-epoch core
    "Istanbul": 0.15,  # post-epoch core
    "Shenzhen": 0.15,  # add core
    "Singapore": 0.125,  # add standard
    "Wuhan": 0.125,  # keep standard
    "Sao Paulo": 0.10,  # add small
    "Ankara": 0.10,  # add small
    "Seoul": 0.10,  # add small / lowest-confidence slot
}
_DEFAULT_LIVE_CITIES = set(_DEFAULT_LIVE_ALLOCATIONS)
V2_LIVE_CITIES: set[str] = (
    {c.strip() for c in _live_cities_env.split(",") if c.strip()}
    if _live_cities_env
    else _DEFAULT_LIVE_CITIES
)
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
# When False: ExitMonitor still tracks activations + trail_peak (shadow data)
# but does NOT execute partial sells. Positions hold to binary resolution.
# Backtest evidence: hold beats TP by 8x on binary markets ($30.6K vs $3.9K).
TP_EXECUTE_SELLS = os.environ.get("V2_TP_EXECUTE_SELLS", "false").lower() == "true"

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
# Frozen spec from backtest: +$330 delta, b/c 3.91, 67% active-date stability.
# Shadow mode until OOS sample clears 70% active-date gate.
GUARD_SHADOW = os.environ.get("V2_GUARD_SHADOW", "true").lower() == "true"
GUARD_MIN_ENTRY_PRICE = 0.60  # Only guard NO positions >= 60c entry
GUARD_FLOOR_HOUR = 12  # Hard floor: never fire before 12h local
GUARD_EV_MARGIN = 0.030  # Fitted from replay — exit_ev must exceed hold_ev by this
GUARD_EXIT_SLIPPAGE = 0.02  # 2% assumed slippage on guard exit sells
GUARD_OBS_MAX_AGE_S = 7200  # Skip guard if Redis obs > 2h stale

# ── Story 14: INTL OLS NO runtime guardrails ─────────────────────────
# Block NO on severe model-vs-panel divergence, and require XGB confirmation
# when available. Designed as a live runtime safety layer (no retrain needed).
INTL_OLS_NO_DIVERGENCE_BLOCK_C = _env_float("V2_INTL_OLS_NO_DIVERGENCE_BLOCK_C", 3.0)
INTL_OLS_NO_DIVERGENCE_MIN_MODELS = max(1, _env_int("V2_INTL_OLS_NO_DIVERGENCE_MIN_MODELS", 5))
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

# ── Polymarket CLOB websocket ────────────────────────────────────────

CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
CLOB_REST_URL = "https://clob.polymarket.com"
