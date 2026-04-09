"""MM Engine configuration — all constants in one place.

Separate from directional config (v2/config.py). MM has its own bankroll,
limits, and risk parameters. Env vars override defaults for deployment.
"""

import os

# ── Bankroll ────────────────────────────────────────────────────────

MM_BANKROLL_START = float(os.environ.get("MM_BANKROLL_START", "2000"))
MM_COMPOUNDING = os.environ.get("MM_COMPOUNDING", "true").lower() == "true"
MM_BANKROLL_FLOOR_PCT = 0.10  # Never below 10% of start ($200 on $2K)

# ── Trade mode ──────────────────────────────────────────────────────

MM_TRADE_MODE = os.environ.get("MM_TRADE_MODE", "dry")  # "dry" or "live"
MM_ENABLED = os.environ.get("MM_ENABLED", "false").lower() == "true"

# ── Inventory limits ────────────────────────────────────────────────

MAX_NET_PER_BUCKET_USD = 25.0  # Max net exposure per (city, bucket)
MAX_GROSS_PER_CITY_USD = 100.0  # Max gross exposure per city
# Portfolio cap = MM bankroll (dynamic). Enforced by mm_bankroll.

# ── Quote parameters ───────────────────────────────────────────────

MIN_SPREAD_TO_QUOTE = 0.03  # 3c — don't quote if market spread < this
QUOTE_WIDTH_FLOOR = 0.03  # 3c absolute minimum quote width
QUOTE_WIDTH_RATIO = 0.65  # Quote at 65% of market spread (tighter = more fills + rebates)
MIN_QUOTE_USD = 5.0  # Polymarket minimum (5 shares)
MAX_QUOTE_USD = 15.0  # Per-quote cap
MM_KELLY_FRACTION = 0.25  # Quarter-Kelly for MM (lower than directional)
MAX_QUOTABLE_BUCKETS = 6  # Max buckets to quote per city (core + some expensive)

# ── Fair value ──────────────────────────────────────────────────────

# Isotonic-calibrated bucket_probs as fair value.
# When isotonic has <N samples, blend with market mid as safety net.
ISOTONIC_MIN_SAMPLES = 50  # Below this, blend with market
ISOTONIC_BLEND_WEIGHT = 0.70  # 70% calibrated + 30% market (fallback only)

# ── Lean (directional signal integration) ───────────────────────────

# Model edge thresholds for quote lean mode
LEAN_MILD_EDGE = 0.03  # |edge| >= 3% → mild lean
LEAN_STRONG_EDGE = 0.05  # |edge| >= 5% → strong lean
# Below LEAN_MILD_EDGE → symmetric quotes

# ── Time-of-day spread multipliers (city local time) ───────────────

# Key: (start_hour, end_hour) → multiplier
# Peak temp hours = higher adverse selection risk = wider spread
TOD_SCHEDULE = {
    (0, 10): 1.0,  # Overnight/morning: standard
    (10, 14): 1.5,  # Peak temp hours: widen 50%
    (14, 17): 2.0,  # Near resolution: widen 100%
    (17, 24): 1.0,  # Next-day markets: standard
}

# ── Requote loop ────────────────────────────────────────────────────

REQUOTE_INTERVAL_S = 30  # Base requote cycle
REST_BBO_POLL_INTERVAL_S = 300  # REST book fetch for tokens missing WS BBO (5 min)
BBO_CHANGE_THRESHOLD = 0.01  # 1c BBO change → immediate requote
PRICE_SPIKE_THRESHOLD = 0.05  # 5c in 5 min → widen 2x
PRICE_SPIKE_COOLDOWN_S = 600  # 10 min cooldown after spike

# ── Adverse selection defense ───────────────────────────────────────

METAR_SURPRISE_F = 2.0  # Pull quotes if METAR jumps >2°F from model
METAR_SURPRISE_C = 1.1  # Same for °C cities (~2°F)
METAR_PULL_DURATION_S = 600  # 10 min pull after METAR surprise

# ── Risk / circuit breaker ──────────────────────────────────────────

DAILY_LOSS_CAP_PCT = 0.10  # Pull all quotes if daily P&L < -10% of bankroll
MAX_OPEN_QUOTES = 528  # 44 cities × 6 buckets × 2 sides (bid+ask)

# ── Fee structure (Polymarket Weather, April 2026) ──────────────────

MAKER_FEE = 0.0  # We pay nothing to post resting orders
TAKER_FEE = 0.05  # Others pay 5% to cross our quotes
TAKER_REBATE_PCT = 0.25  # We receive 25% of taker fees on our fills
POST_ONLY = True  # ALWAYS. Never cross the spread.

# ── Analytics ───────────────────────────────────────────────────────

# Adverse selection detection window
ADVERSE_SELECTION_WINDOW_S = 300  # 5 min — flag fills within 5 min of info event
# Toxicity threshold for kill decision
TOXICITY_KILL_THRESHOLD = 0.50  # >50% toxic fills → kill MM

# ── Dashboard ───────────────────────────────────────────────────────

MM_DASHBOARD_PORT = 8071
