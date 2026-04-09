"""V2-specific configuration: Redis, streams, TTLs."""

import os

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

# ── Redis key schema (prefix: "pm:" for polymarket) ──────────────────

# HASH keys — structured state
KEY_PRICES = "pm:prices:{token_id}"  # {yes, no, ts, city, bucket, market_date}
KEY_OBS = "pm:obs:{city}"  # {max_so_far, latest_temp, latest_time}
KEY_MODEL = "pm:model:{city}"  # {intercept, beta_json, gamma_json, ...}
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
# Top 5 grind cities: 2 US (NO grind) + 3 INTL (NO grind + lotto upside).
# $500/5 = $100/city = $12.50/signal. Scale to 10 when bankroll > $2K.
_live_cities_env = os.environ.get("V2_LIVE_CITIES", "")
_DEFAULT_LIVE_CITIES = {
    "NYC",  # US — NO PF 3.50, 73% WR (n=59)
    "Dallas",  # US — NO PF 7.07, 76% WR (n=66)
    "Warsaw",  # EU — NO PF 1.97, 78% WR (n=54)
    "Taipei",  # Asia — NO PF 1.46, 82% WR (n=73), YES PF 2.31
    "Istanbul",  # ME — NO PF 13.84, 93% WR (n=29), YES PF 6.45
}
V2_LIVE_CITIES: set[str] = (
    set(_live_cities_env.split(",")) if _live_cities_env else _DEFAULT_LIVE_CITIES
)
# Equal-weight allocations for live cities (overrides config.CITY_ALLOCATIONS for live mode)
# 5 cities at 20% each = $100/city on $500 bankroll = $12.50/signal
V2_LIVE_ALLOCATIONS: dict[str, float] = {
    c: 1.0 / len(_DEFAULT_LIVE_CITIES) for c in _DEFAULT_LIVE_CITIES
}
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

# ── Execution routing (#75) ────────────────────────────────────────────
# Limit-first: all orders use PassiveLimit with side-specific slippage tolerance.
# YES lottos have higher tolerance (asymmetric payoff absorbs slippage).
# NO has tight tolerance (thin margins, every cent matters).
YES_SLIP_TOLERANCE = 0.15  # Accept YES fills up to 15% above signal price
NO_SLIP_TOLERANCE = 0.05  # Accept NO fills up to 5% above signal price
LIMIT_TIMEOUT_S = 7200  # Cancel unfilled limit orders after 2 hours

# ── Timing ───────────────────────────────────────────────────────────

SYNC_BRIDGE_INTERVAL = 60  # Sync SQLite → Redis every 60s
TRAINER_INTERVAL = 6 * 3600  # Refit models every 6 hours
WS_RECONNECT_BASE = 5  # Initial reconnect delay (seconds)
WS_RECONNECT_MAX = 60  # Max reconnect delay
WS_HEARTBEAT = 30  # Ping interval

# ── Polymarket CLOB websocket ────────────────────────────────────────

CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
CLOB_REST_URL = "https://clob.polymarket.com"
