"""V2 Order Management System (#30).

Tracks every order through its lifecycle:
  Signal → NEW → SENT → ACKED → PARTIAL → FILLED → RESOLVED
                  │       │
                  ▼       ▼
               REJECTED  CANCELLED

Receives signals from signal engine via direct call (same process).
Dry mode: full pipeline, skip post_order(). Live mode: real CLOB orders.
"""

import asyncio
import enum
import logging
import math
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn
from v2 import config as v2cfg
from v2.d0_xgb_strategy_router import D0XGBStrategyContext, classify_d0_xgb_strategy
from v2.runtime_state import (
    HASH_RECOVERY_DISABLED_KEY,
    ensure_runtime_state_table,
    get_bool,
    set_bool,
)
from v2.tp_event_log import ensure_tp_event_tables
from wallet_analytics.patterns import format_pattern_reasons

log = logging.getLogger(__name__)

_DEFAULT_MIN_ORDER_SHARES = 5.0
_D0_XGB_ROUTER_METADATA_FIELDS = (
    "d0_xgb_strategy_label",
    "d0_xgb_strategy_reasons",
    "d0_xgb_size_multiplier",
    "d0_xgb_max_position_usd",
    "d0_xgb_router_version",
    "d0_xgb_pre_router_size_usd",
    "d0_xgb_post_router_size_usd",
)


def _d0_xgb_router_metadata(source: dict) -> dict:
    return {field: source.get(field) for field in _D0_XGB_ROUTER_METADATA_FIELDS}


def _lead_hours_float(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


# ── Order State Machine ──────────────────────────────────────


class OrderState(enum.Enum):
    """Order lifecycle states."""

    NEW = "new"  # Signal passed risk gate, order created
    SENT = "sent"  # post_order() called to CLOB API
    ACKED = "acked"  # CLOB responded with order_id
    PARTIAL = "partial"  # Some shares filled, order still open
    FILLED = "filled"  # All shares filled
    RESOLVED = "resolved"  # Market settled, P&L computed
    REJECTED = "rejected"  # Pre-flight or risk gate failed
    CANCELLED = "cancelled"  # Removed from book (timeout, manual, reprice)


# Valid state transitions — {from_state: {allowed_to_states}}
_TRANSITIONS: dict[OrderState, set[OrderState]] = {
    OrderState.NEW: {OrderState.SENT, OrderState.REJECTED},
    OrderState.SENT: {OrderState.ACKED, OrderState.REJECTED, OrderState.CANCELLED},
    OrderState.ACKED: {OrderState.PARTIAL, OrderState.FILLED, OrderState.CANCELLED},
    OrderState.PARTIAL: {OrderState.FILLED, OrderState.CANCELLED},
    OrderState.FILLED: {OrderState.RESOLVED},
    OrderState.RESOLVED: set(),  # terminal
    OrderState.REJECTED: set(),  # terminal
    OrderState.CANCELLED: set(),  # terminal
}


def validate_transition(from_state: OrderState, to_state: OrderState) -> bool:
    """Check if a state transition is valid. Returns True if allowed."""
    allowed = _TRANSITIONS.get(from_state, set())
    return to_state in allowed


def transition(from_state: OrderState, to_state: OrderState) -> OrderState:
    """Perform a state transition. Raises ValueError if invalid."""
    if not validate_transition(from_state, to_state):
        raise ValueError(
            f"Invalid transition: {from_state.value} → {to_state.value}. "
            f"Allowed: {', '.join(s.value for s in _TRANSITIONS.get(from_state, set())) or 'none (terminal)'}"
        )
    return to_state


# ── Schema ───────────────────────────────────────────────────

_CREATE_V2_ORDERS = """
CREATE TABLE IF NOT EXISTS v2_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    signal_id INTEGER,
    parent_order_id INTEGER,
    root_signal_id INTEGER,
    model_variant TEXT,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,
    price REAL NOT NULL,
    size_usd REAL NOT NULL,
    shares REAL,
    edge REAL,
    signal_source TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    clob_order_id TEXT,
    condition_id TEXT,
    clob_token_id TEXT,
    lead_hours INTEGER,
    local_hour INTEGER,
    hours_to_peak REAL,
    mode TEXT NOT NULL DEFAULT 'dry',
    order_action TEXT NOT NULL DEFAULT 'BUY',
    source_position_id INTEGER,
    exit_reason TEXT,
    reject_reason TEXT,
    latency_ms REAL,
    attempt_started_at TEXT,
    repost_count INTEGER DEFAULT 0,
    execution_stage TEXT,
    terminal_reason TEXT,
    model_prob REAL,
    observed_max_source TEXT,
    observed_max_age_min REAL,
    wallet_pattern_label TEXT,
    wallet_pattern_reasons TEXT,
    wallet_pattern_sample_count INTEGER,
    wallet_pattern_pf REAL,
    d0_xgb_strategy_label TEXT,
    d0_xgb_strategy_reasons TEXT,
    d0_xgb_size_multiplier REAL,
    d0_xgb_max_position_usd REAL,
    d0_xgb_router_version TEXT,
    d0_xgb_pre_router_size_usd REAL,
    d0_xgb_post_router_size_usd REAL,
    simulated_fill_price REAL,
    order_hash TEXT,
    posted_price REAL,
    posted_shares REAL,
    execution_algo TEXT,
    ghost_proof_count INTEGER DEFAULT 0,
    ghost_last_proof_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (signal_id) REFERENCES v2_signals(id)
)
"""

_CREATE_V2_FILLS = """
CREATE TABLE IF NOT EXISTS v2_fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    fill_ts TEXT NOT NULL,
    shares_filled REAL NOT NULL,
    fill_price REAL NOT NULL,
    cumulative_filled REAL,
    FOREIGN KEY (order_id) REFERENCES v2_orders(id)
)
"""

_CREATE_V2_POSITIONS = """
CREATE TABLE IF NOT EXISTS v2_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,
    entry_price REAL NOT NULL,
    shares REAL NOT NULL,
    cost_basis REAL NOT NULL,
    exit_strategy TEXT,
    tp_activation REAL,
    tp_pullback REAL,
    tp_take_pct REAL,
    trail_peak REAL,
    tp_activated INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    exit_price REAL,
    exit_ts TEXT,
    pnl REAL,
    mode TEXT NOT NULL DEFAULT 'dry',
    resolution_source TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (order_id) REFERENCES v2_orders(id)
)
"""

_CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_v2_orders_status ON v2_orders(status)",
    "CREATE INDEX IF NOT EXISTS idx_v2_orders_city_date ON v2_orders(city, market_date)",
    "CREATE INDEX IF NOT EXISTS idx_v2_orders_signal ON v2_orders(signal_id)",
    "CREATE INDEX IF NOT EXISTS idx_v2_orders_source_position ON v2_orders(source_position_id)",
    "CREATE INDEX IF NOT EXISTS idx_v2_positions_status ON v2_positions(status)",
    "CREATE INDEX IF NOT EXISTS idx_v2_fills_order ON v2_fills(order_id)",
    # Dedup constraint: one active BUY order per (city, date, bucket, side, mode)
    # Covers active statuses only via partial index — closed/resolved orders don't block.
    # order_action != 'SELL' excludes exit orders so a pending SELL doesn't block re-entry.
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_v2_orders_dedup ON v2_orders(city, market_date, bucket, side, mode) WHERE status IN ('new', 'sent', 'acked', 'partial') AND COALESCE(order_action, 'BUY') != 'SELL'",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_v2_orders_exit_dedup ON v2_orders(source_position_id, mode) WHERE order_action = 'SELL' AND status IN ('new', 'sent', 'acked', 'partial')",
]


# ── OMS Core ─────────────────────────────────────────────────


class OMS:
    """Order Management System — signal to order pipeline."""

    def __init__(
        self,
        exchange=None,
        mode: str = "dry",
        risk_gate=None,
        position_manager=None,
        redis=None,
        redis_client=None,
        books=None,
        model_server=None,
    ):
        """
        Args:
            exchange: Exchange adapter for CLOB API calls. None in dry mode.
            mode: "dry" (skip post_order) or "live" (real orders)
            risk_gate: RiskGate instance for pre-trade checks. None = no gate.
            position_manager: PositionManager for creating positions on fill.
            redis: Async Redis client for reading L2 depth (#31b).
            books: Reference to clob_ws in-memory book dict for dry fill simulation (#31b).
            model_server: ModelServer for order revalidation edge checks.
        """
        self.exchange = exchange
        self.mode = mode
        self.risk_gate = risk_gate
        self.position_manager = position_manager
        self.redis = redis if redis is not None else redis_client
        self.books = books or {}
        self.model_server = model_server
        # Story 9: hash validation gate — tracks whether order_hash == CLOB orderID.
        # Starts enabled; disabled on first mismatch for the rest of the process.
        self._hash_validated_count = 0
        self._hash_mismatch_count = 0
        self._hash_recovery_enabled = True
        self._tiny_live_started_at = datetime.now(timezone.utc).isoformat()
        self._ensure_tables()
        self._hash_recovery_enabled = not get_bool(HASH_RECOVERY_DISABLED_KEY, default=False)
        if not self._hash_recovery_enabled:
            log.warning("Hash recovery remains disabled by persisted mismatch state")

    def _live_order_placement_enabled(self) -> bool:
        """Return whether this OMS instance may post new live CLOB orders."""
        return self.mode != "live" or bool(v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED)

    def _tiny_live_cap_enabled(self) -> bool:
        """Return whether the opt-in tiny-live process caps are active."""
        return (
            self.mode == "live"
            and bool(v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED)
            and (v2cfg.V2_TINY_LIVE_MAX_ORDERS > 0 or v2cfg.V2_TINY_LIVE_MAX_NOTIONAL_USD > 0)
        )

    def _tiny_live_usage(self) -> tuple[int, float]:
        """Count non-terminal live CLOB placement attempts in this process window."""
        if not self._tiny_live_cap_enabled():
            return 0, 0.0

        conn = get_conn("trading")
        try:
            row = conn.execute(
                """SELECT COUNT(*), COALESCE(SUM(size_usd), 0)
                FROM v2_orders
                WHERE mode = 'live'
                  AND created_at >= ?
                  AND status IN ('new', 'sent', 'acked', 'partial', 'filled', 'cancelled')""",
                [self._tiny_live_started_at],
            ).fetchone()
            return int(row[0] or 0), float(row[1] or 0.0)
        finally:
            conn.close()

    def _tiny_live_cap_allows(self, next_size_usd: float) -> tuple[bool, str | None]:
        """Check whether the next live order fits the opt-in tiny-live caps."""
        if not self._tiny_live_cap_enabled():
            return True, None

        used_orders, used_notional = self._tiny_live_usage()
        max_orders = v2cfg.V2_TINY_LIVE_MAX_ORDERS
        max_notional = v2cfg.V2_TINY_LIVE_MAX_NOTIONAL_USD
        if max_orders > 0 and used_orders >= max_orders:
            return False, f"{v2cfg.V2_TINY_LIVE_REJECT_REASON}:orders"
        if max_notional > 0 and used_notional + float(next_size_usd or 0.0) > max_notional:
            return False, f"{v2cfg.V2_TINY_LIVE_REJECT_REASON}:notional"
        return True, None

    def _live_buy_policy_reject_reason(self, signal: dict) -> str | None:
        """Return a live BUY policy reject reason, or None when the signal may continue."""
        if self.mode != "live":
            return None
        order_action = str(signal.get("order_action", "BUY") or "BUY").upper()
        if order_action != "BUY":
            return None

        side = str(signal.get("side") or "").upper()
        if side not in {"YES", "NO"}:
            return v2cfg.V2_LIVE_BUY_INVALID_SIDE_REJECT_REASON
        d0_xgb_intent = self._is_d0_xgb_signal_intent(signal)
        if d0_xgb_intent and not self._d0_xgb_signal_matches_current_local_date(signal):
            return v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON
        d0_xgb_reject = v2cfg.live_d0_xgb_reject_reason(
            city=str(signal.get("city") or ""),
            lead_hours=signal.get("lead_hours"),
            side=side,
            price=signal.get("price"),
            edge=signal.get("edge"),
            signal_source=str(signal.get("signal_source") or ""),
            variant=signal.get("variant") or signal.get("model_variant"),
            observed_max_source=signal.get("observed_max_source"),
            observed_max_age_min=signal.get("observed_max_age_min"),
        )
        if d0_xgb_reject is None:
            if d0_xgb_intent:
                wallet_pattern_reject = self._d0_xgb_wallet_pattern_reject_reason(signal)
                if wallet_pattern_reject is not None:
                    return wallet_pattern_reject
            return None
        if d0_xgb_intent:
            return d0_xgb_reject
        if side == "YES":
            d1_yes_lotto_reject = v2cfg.live_yes_lotto_reject_reason(
                city=str(signal.get("city") or ""),
                lead_hours=signal.get("lead_hours"),
                side=side,
                price=signal.get("price"),
                edge=signal.get("edge"),
                signal_source=str(signal.get("signal_source", "ols") or "ols"),
                xgb_confirmed=signal.get("xgb_confirmed"),
                xgb_disagree=signal.get("xgb_disagree"),
            )
            if d1_yes_lotto_reject is not None:
                return d1_yes_lotto_reject
            if not v2cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED:
                return v2cfg.V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON
            return None

        try:
            lead_hours = int(signal.get("lead_hours"))
        except (TypeError, ValueError):
            return v2cfg.V2_LIVE_BUY_UNSUPPORTED_LEAD_REJECT_REASON
        if not v2cfg.is_live_no_lead_hours(lead_hours):
            return v2cfg.V2_LIVE_BUY_UNSUPPORTED_LEAD_REJECT_REASON

        is_d1_lead = v2cfg.is_d1_no_live_lead_hours(lead_hours)
        is_d2_lead = v2cfg.is_d2_no_live_lead_hours(lead_hours)

        city = str(signal.get("city") or "")
        if is_d1_lead and city not in v2cfg.V2_D1_NO_LIVE_CITIES:
            return v2cfg.V2_D1_NO_CITY_REJECT_REASON
        if is_d2_lead:
            if not v2cfg.V2_D2_LIVE_ENABLED:
                return v2cfg.V2_D2_NO_LIVE_DISABLED_REJECT_REASON
            if city not in v2cfg.V2_D2_NO_LIVE_CITIES:
                return v2cfg.V2_D2_NO_CITY_REJECT_REASON

        if (
            city in v2cfg.V2_LIVE_PROBATION_CITIES
            and city not in v2cfg.V2_LIVE_PROBATION_READY_CITIES
        ):
            return v2cfg.V2_LIVE_PROBATION_READINESS_REJECT_REASON

        try:
            price = float(signal.get("price"))
        except (TypeError, ValueError):
            return v2cfg.V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
        if not math.isfinite(price):
            return v2cfg.V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
        entry_band = v2cfg.live_entry_band(price)
        if entry_band == "85c+" and v2cfg.V2_NO_BLOCK_85C_PLUS:
            return v2cfg.V2_LIVE_NO_85C_PLUS_REJECT_REASON
        if is_d1_lead and entry_band in v2cfg.V2_D1_NO_BLOCKED_ENTRY_BANDS:
            if entry_band == "70-85c":
                return v2cfg.V2_LIVE_NO_70_85C_REJECT_REASON
            return v2cfg.V2_D1_NO_BAND_REJECT_REASON
        if is_d2_lead and entry_band in v2cfg.V2_D2_NO_BLOCKED_ENTRY_BANDS:
            return v2cfg.V2_D2_NO_BAND_REJECT_REASON

        try:
            edge_raw = float(signal.get("edge"))
        except (TypeError, ValueError):
            return v2cfg.V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
        if not math.isfinite(edge_raw):
            return v2cfg.V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
        edge = abs(edge_raw)
        if is_d1_lead and edge < v2cfg.V2_D1_NO_MIN_EDGE:
            return v2cfg.V2_D1_NO_EDGE_REJECT_REASON
        if is_d2_lead and edge < v2cfg.V2_D2_NO_MIN_EDGE:
            return v2cfg.V2_D2_NO_EDGE_REJECT_REASON

        signal_source = str(signal.get("signal_source", "ols") or "ols").lower()
        if signal_source == "ols":
            if is_d2_lead and not v2cfg.V2_D2_NO_REQUIRE_XGB_CONFIRM:
                return None
            xgb_confirmed = int(signal.get("xgb_confirmed") or 0) == 1
            xgb_disagree = int(signal.get("xgb_disagree") or 0) == 1
            if not xgb_confirmed or xgb_disagree:
                if is_d2_lead:
                    return v2cfg.V2_D2_OLS_XGB_CONFIRMATION_REJECT_REASON
                return v2cfg.V2_OLS_XGB_CONFIRMATION_REJECT_REASON
            return None

        if signal_source == "xgb":
            if not v2cfg.V2_XGB_LIVE_PILOT_ENABLED:
                return v2cfg.V2_XGB_LIVE_PILOT_REJECT_REASON
            if is_d2_lead:
                return v2cfg.V2_XGB_D2_LIVE_REJECT_REASON
            try:
                price = float(signal.get("price"))
            except (TypeError, ValueError):
                return v2cfg.V2_XGB_MISSING_PRICE_REJECT_REASON
            if is_d1_lead and v2cfg.live_entry_band(price) in v2cfg.V2_D1_NO_BLOCKED_ENTRY_BANDS:
                return v2cfg.V2_XGB_NO_70_85C_REJECT_REASON
            return None

        return v2cfg.V2_LIVE_BUY_UNSUPPORTED_SOURCE_REJECT_REASON

    def _is_d0_xgb_signal_intent(self, signal: dict) -> bool:
        """Return True for D0 XGB candidate signals before freshness/edge gates."""
        if not v2cfg.is_d0_xgb_live_lead_hours(signal.get("lead_hours")):
            return False
        if str(signal.get("signal_source") or "").lower() != "xgb":
            return False
        return str(signal.get("variant") or signal.get("model_variant") or "") == "xgb_base"

    def _is_d0_xgb_router_candidate_signal(self, signal: dict) -> bool:
        if str(signal.get("order_action", "BUY") or "BUY").upper() != "BUY":
            return False
        return self._is_d0_xgb_signal_intent(signal)

    def _d0_xgb_wallet_pattern_reject_reason(self, signal: dict) -> str | None:
        if self.mode != "live":
            return None
        if not self._is_d0_xgb_signal_intent(signal):
            return None
        return v2cfg.d0_xgb_wallet_pattern_reject_reason(signal.get("wallet_pattern_label"))

    def _apply_xgb_live_sizing_controls(self, signal: dict, size: float) -> float:
        """Apply XGB-only live pilot sizing without changing shadow/dry sizing."""
        if self.mode != "live":
            return size
        order_action = str(signal.get("order_action", "BUY") or "BUY").upper()
        signal_source = str(signal.get("signal_source", "ols") or "ols").lower()
        if self._is_d1_yes_lotto_signal(signal):
            return size
        if self._is_d0_xgb_running_max_signal(signal):
            return size
        if order_action != "BUY" or signal_source != "xgb":
            return size
        adjusted = float(size or 0.0) * v2cfg.V2_XGB_LIVE_SIZE_MULTIPLIER
        return round(min(adjusted, v2cfg.V2_XGB_LIVE_MAX_SIZE_USD), 2)

    def _is_d0_xgb_running_max_signal(self, signal: dict) -> bool:
        """Return True when a live signal belongs to the D0 XGB running-max sleeve."""
        return (
            v2cfg.live_d0_xgb_reject_reason(
                city=str(signal.get("city") or ""),
                lead_hours=signal.get("lead_hours"),
                side=str(signal.get("side") or ""),
                price=signal.get("price"),
                edge=signal.get("edge"),
                signal_source=str(signal.get("signal_source") or ""),
                variant=signal.get("variant") or signal.get("model_variant"),
                observed_max_source=signal.get("observed_max_source"),
                observed_max_age_min=signal.get("observed_max_age_min"),
            )
            is None
        )

    def _d0_xgb_price_tier(self, price) -> str | None:
        return v2cfg.d0_xgb_price_tier(price)

    def _d0_xgb_edge_bucket(self, edge) -> str:
        return v2cfg.d0_xgb_edge_bucket(edge)

    def _d0_xgb_city_date_open_context(self, signal: dict) -> dict:
        """Load live D0 XGB open city-date context, falling back defensively."""
        context = {
            "city_date_open_mtm": 0.0,
            "city_date_near_zero_open_count": 0,
        }
        defensive_context = {
            "city_date_open_mtm": float(v2cfg.V2_D0_XGB_CITY_DRAWDOWN_USD),
            "city_date_near_zero_open_count": int(v2cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT),
        }
        city = str(signal.get("city") or "")
        market_date = str(signal.get("market_date") or "")
        if not city or not market_date:
            return context

        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            rows = conn.execute(
                """
                SELECT
                    p.side,
                    p.shares,
                    p.cost_basis,
                    o.condition_id,
                    COALESCE(p.clob_token_id, o.clob_token_id) AS clob_token_id
                FROM v2_positions p
                JOIN v2_orders o ON o.id = p.order_id
                WHERE p.status = 'open'
                  AND p.mode = 'live'
                  AND p.city = ?
                  AND p.market_date = ?
                  AND o.mode = 'live'
                  AND o.execution_algo = ?
                  AND COALESCE(o.order_action, 'BUY') = 'BUY'
                """,
                [
                    city,
                    market_date,
                    v2cfg.V2_D0_XGB_ALGO_NAME,
                ],
            ).fetchall()
            snapshot_cutoff = (
                datetime.now(timezone.utc)
                - timedelta(minutes=float(v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN))
            ).strftime("%Y-%m-%d %H:%M:%S")
            open_mtm = 0.0
            near_zero_count = 0
            missing_price_count = 0
            price_cache: dict[tuple[str, str], float | None] = {}
            for row in rows:
                condition_id = str(row[3] or "")
                token_id = str(row[4] or "")
                if not condition_id or not token_id:
                    missing_price_count += 1
                    continue
                cache_key = (condition_id, token_id)
                if cache_key not in price_cache:
                    snapshot = conn.execute(
                        """
                        SELECT yes_price
                        FROM market_snapshots
                        WHERE condition_id = ?
                          AND (clob_token_yes = ? OR clob_token_no = ?)
                          AND datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(fetch_ts, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', '')) >= datetime(?)
                        ORDER BY fetch_ts DESC
                        LIMIT 1
                        """,
                        [condition_id, token_id, token_id, snapshot_cutoff],
                    ).fetchone()
                    try:
                        yes_price = float(snapshot[0]) if snapshot else None
                    except (TypeError, ValueError):
                        yes_price = None
                    price_cache[cache_key] = (
                        yes_price
                        if yes_price is not None
                        and math.isfinite(yes_price)
                        and 0.0 <= yes_price <= 1.0
                        else None
                    )
                yes_price = price_cache[cache_key]
                if yes_price is None:
                    missing_price_count += 1
                    continue
                shares = float(row[1] or 0.0)
                cost_basis = float(row[2] or 0.0)
                current_price = yes_price if str(row[0] or "").upper() == "YES" else 1.0 - yes_price
                current_value = shares * current_price
                open_mtm += current_value - cost_basis
                if current_price <= 0.02:
                    near_zero_count += 1
            if rows and missing_price_count:
                log.warning(
                    "D0 XGB strategy router city-date context defensive: missing fresh "
                    "market snapshot prices city=%s market_date=%s missing=%d open_rows=%d",
                    city,
                    market_date,
                    missing_price_count,
                    len(rows),
                )
                return defensive_context
            return {
                "city_date_open_mtm": round(open_mtm, 2),
                "city_date_near_zero_open_count": near_zero_count,
            }
        except Exception:
            log.exception("Failed to load D0 XGB strategy router city-date context")
            return defensive_context
        finally:
            if conn:
                conn.close()

    def _apply_d0_xgb_strategy_router(
        self,
        signal: dict,
        size: float,
        *,
        require_live_policy: bool = True,
    ) -> tuple[float, dict]:
        if self.mode != "live":
            return size, {}
        if require_live_policy:
            if not self._is_d0_xgb_running_max_signal(signal):
                return size, {}
        elif not self._is_d0_xgb_router_candidate_signal(signal):
            return size, {}

        if signal.get("_reprice_cancel_db_id") and signal.get("d0_xgb_strategy_label"):
            metadata = _d0_xgb_router_metadata(signal)
            signal.update(metadata)
            return size, metadata

        pre_router_size = round(float(size or 0.0), 2)
        city_date_context = self._d0_xgb_city_date_open_context(signal)
        context = D0XGBStrategyContext(
            side=str(signal.get("side") or "").upper(),
            price=signal.get("price"),
            price_tier=self._d0_xgb_price_tier(signal.get("price")),
            edge=signal.get("edge"),
            edge_bucket=self._d0_xgb_edge_bucket(signal.get("edge")),
            local_hour=signal.get("local_hour"),
            hours_to_peak=signal.get("hours_to_peak"),
            observed_max_source=signal.get("observed_max_source"),
            city_date_open_mtm=city_date_context["city_date_open_mtm"],
            city_date_near_zero_open_count=city_date_context["city_date_near_zero_open_count"],
        )
        decision = classify_d0_xgb_strategy(context)
        post_router_size = round(pre_router_size * float(decision.size_multiplier), 2)
        metadata = {
            "d0_xgb_strategy_label": decision.label,
            "d0_xgb_strategy_reasons": ";".join(decision.reasons),
            "d0_xgb_size_multiplier": float(decision.size_multiplier),
            "d0_xgb_max_position_usd": decision.max_position_usd,
            "d0_xgb_router_version": decision.router_version,
            "d0_xgb_pre_router_size_usd": pre_router_size,
            "d0_xgb_post_router_size_usd": post_router_size,
        }
        signal.update(metadata)
        return post_router_size, metadata

    def _apply_d0_xgb_live_sizing_controls(self, signal: dict, size: float) -> float:
        """Apply D0 XGB side/tier caps and source-quality downgrade."""
        if self.mode != "live":
            return size
        if str(signal.get("order_action", "BUY") or "BUY").upper() != "BUY":
            return size
        if not self._is_d0_xgb_running_max_signal(signal):
            return size

        side = str(signal.get("side") or "").upper()
        tier = self._d0_xgb_price_tier(signal.get("price"))
        if side == "NO":
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD)
        elif tier == "lotto":
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_YES_LOTTO_MAX_SIZE_USD)
        elif tier == "core":
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_YES_CORE_MAX_SIZE_USD)
        else:
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_YES_EXPENSIVE_MAX_SIZE_USD)

        quality = v2cfg.d0_xgb_source_quality(
            signal.get("observed_max_source"),
            signal.get("observed_max_age_min"),
        )
        if quality == "reduced":
            capped *= v2cfg.V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER
        return round(capped, 2)

    def _apply_d0_xgb_live_min_post_notional(
        self,
        signal: dict,
        size: float,
        *,
        max_size_usd: float | None = None,
    ) -> float:
        """Keep D0 XGB live posts above the CLOB marketable BUY notional floor."""
        if self.mode != "live":
            return size
        if str(signal.get("order_action", "BUY") or "BUY").upper() != "BUY":
            return size
        if not self._is_d0_xgb_running_max_signal(signal):
            return size

        size = float(size or 0.0)
        if size <= 0:
            return round(size, 2)
        required_size = float(v2cfg.V2_D0_XGB_MIN_POST_NOTIONAL_USD)
        if max_size_usd is not None and required_size > round(float(max_size_usd), 2):
            return round(size, 2)
        return round(max(size, required_size), 2)

    def _d0_xgb_live_config_size_cap(self, signal: dict) -> float | None:
        """Return the configured per-order cap for a D0 XGB live BUY signal."""
        if not self._is_d0_xgb_running_max_signal(signal):
            return None
        side = str(signal.get("side") or "").upper()
        tier = self._d0_xgb_price_tier(signal.get("price"))
        if side == "NO":
            return float(v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD)
        if tier == "lotto":
            return float(v2cfg.V2_D0_XGB_YES_LOTTO_MAX_SIZE_USD)
        if tier == "core":
            return float(v2cfg.V2_D0_XGB_YES_CORE_MAX_SIZE_USD)
        return float(v2cfg.V2_D0_XGB_YES_EXPENSIVE_MAX_SIZE_USD)

    def _apply_d0_xgb_live_min_shares(
        self,
        signal: dict,
        *,
        size: float,
        rounded_price: float,
        min_order_shares: float,
        max_size_usd: float | None = None,
    ) -> float:
        """Top up qualifying D0 XGB live BUYs to the configured CLOB share floor."""
        if self.mode != "live":
            return size
        if str(signal.get("order_action", "BUY") or "BUY").upper() != "BUY":
            return size
        if not self._is_d0_xgb_running_max_signal(signal):
            return size
        if rounded_price <= 0:
            return size

        required_shares = max(float(min_order_shares or 0.0), v2cfg.V2_D0_XGB_MIN_ORDER_SHARES)
        required_size = round(required_shares * rounded_price, 2)
        if required_size <= 0:
            return round(float(size or 0.0), 2)
        if max_size_usd is not None and required_size > round(float(max_size_usd), 2):
            return round(float(size or 0.0), 2)
        return round(max(float(size or 0.0), required_size), 2)

    def _is_d1_yes_lotto_signal(self, signal: dict) -> bool:
        """Return True when a signal is eligible for the D1 YES lotto sleeve."""
        return (
            v2cfg.live_yes_lotto_reject_reason(
                city=str(signal.get("city") or ""),
                lead_hours=signal.get("lead_hours"),
                side=str(signal.get("side") or ""),
                price=signal.get("price"),
                edge=signal.get("edge"),
                signal_source=str(signal.get("signal_source", "ols") or "ols"),
                xgb_confirmed=signal.get("xgb_confirmed"),
                xgb_disagree=signal.get("xgb_disagree"),
            )
            is None
        )

    def _apply_d1_yes_lotto_live_sizing_controls(self, signal: dict, size: float) -> float:
        """Apply the D1 YES lotto live max size without changing dry sizing."""
        if self.mode != "live":
            return size
        order_action = str(signal.get("order_action", "BUY") or "BUY").upper()
        if order_action != "BUY" or not self._is_d1_yes_lotto_signal(signal):
            return size
        return round(min(float(size or 0.0), v2cfg.V2_D1_YES_LOTTO_MAX_SIZE_USD), 2)

    def _load_d0_xgb_deployed(
        self,
        *,
        city: str,
        market_date: str,
        side: str,
        exclude_order_id: int | None = None,
    ) -> tuple[float, float, float, float]:
        """Return D0 XGB deployed total, city-day, and side live notional."""
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            positions_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'v2_positions'"
            ).fetchone()
            order_source = "v2_orders o"
            position_filter = ""
            if positions_exists:
                order_source = "v2_orders o LEFT JOIN v2_positions p ON p.order_id = o.id"
                position_filter = "AND (p.status IS NULL OR p.status = 'open')"
            exclude_clause = "AND id != ?" if exclude_order_id is not None else ""
            base = """
                o.mode = 'live'
                AND COALESCE(o.order_action, 'BUY') = 'BUY'
                AND o.execution_algo = ?
                AND o.status IN ('filled', 'new', 'sent', 'acked', 'partial')
                {position_filter}
                {exclude_clause}
            """
            base = base.format(
                position_filter=position_filter,
                exclude_clause=exclude_clause.replace("id", "o.id"),
            )
            base_params = [v2cfg.V2_D0_XGB_ALGO_NAME]
            if exclude_order_id is not None:
                base_params.append(int(exclude_order_id))
            total = conn.execute(
                f"SELECT COALESCE(SUM(o.size_usd), 0) FROM {order_source} WHERE {base}",
                base_params,
            ).fetchone()[0]
            city_total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM {order_source}
                    WHERE o.city = ? AND o.market_date = ? AND {base}""",
                [city, market_date, *base_params],
            ).fetchone()[0]
            side_total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM {order_source}
                    WHERE UPPER(o.side) = ? AND {base}""",
                [str(side or "").upper(), *base_params],
            ).fetchone()[0]
            city_side_total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM {order_source}
                    WHERE o.city = ? AND o.market_date = ? AND UPPER(o.side) = ? AND {base}""",
                [city, market_date, str(side or "").upper(), *base_params],
            ).fetchone()[0]

            fills_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'v2_fills'"
            ).fetchone()
            if not fills_exists:
                return (
                    float(total or 0.0),
                    float(city_total or 0.0),
                    float(side_total or 0.0),
                    float(city_side_total or 0.0),
                )

            cancelled_base = """
                o.mode = 'live'
                AND COALESCE(o.order_action, 'BUY') = 'BUY'
                AND o.execution_algo = ?
                AND o.status IN ('cancelled', 'canceled')
                {position_filter}
                {exclude_clause}
            """.format(
                position_filter=position_filter,
                exclude_clause=exclude_clause.replace("id", "o.id"),
            )
            cancelled_params = [v2cfg.V2_D0_XGB_ALGO_NAME]
            if exclude_order_id is not None:
                cancelled_params.append(int(exclude_order_id))
            fill_expr = "COALESCE(SUM(f.shares_filled * f.fill_price), 0)"
            cancelled_total = conn.execute(
                f"""SELECT {fill_expr}
                    FROM v2_orders o
                    JOIN v2_fills f ON f.order_id = o.id
                    {"LEFT JOIN v2_positions p ON p.order_id = o.id" if positions_exists else ""}
                    WHERE {cancelled_base}""",
                cancelled_params,
            ).fetchone()[0]
            cancelled_city_total = conn.execute(
                f"""SELECT {fill_expr}
                    FROM v2_orders o
                    JOIN v2_fills f ON f.order_id = o.id
                    {"LEFT JOIN v2_positions p ON p.order_id = o.id" if positions_exists else ""}
                    WHERE o.city = ? AND o.market_date = ? AND {cancelled_base}""",
                [city, market_date, *cancelled_params],
            ).fetchone()[0]
            cancelled_side_total = conn.execute(
                f"""SELECT {fill_expr}
                    FROM v2_orders o
                    JOIN v2_fills f ON f.order_id = o.id
                    {"LEFT JOIN v2_positions p ON p.order_id = o.id" if positions_exists else ""}
                    WHERE UPPER(o.side) = ? AND {cancelled_base}""",
                [str(side or "").upper(), *cancelled_params],
            ).fetchone()[0]
            cancelled_city_side_total = conn.execute(
                f"""SELECT {fill_expr}
                    FROM v2_orders o
                    JOIN v2_fills f ON f.order_id = o.id
                    {"LEFT JOIN v2_positions p ON p.order_id = o.id" if positions_exists else ""}
                    WHERE o.city = ? AND o.market_date = ? AND UPPER(o.side) = ? AND {cancelled_base}""",
                [city, market_date, str(side or "").upper(), *cancelled_params],
            ).fetchone()[0]
            return (
                float(total or 0.0) + float(cancelled_total or 0.0),
                float(city_total or 0.0) + float(cancelled_city_total or 0.0),
                float(side_total or 0.0) + float(cancelled_side_total or 0.0),
                float(city_side_total or 0.0) + float(cancelled_city_side_total or 0.0),
            )
        finally:
            conn.close()

    def _d0_xgb_retained_exposure_usd(self, order_id: int) -> float | None:
        """Return already-filled D0 XGB exposure on the order being replaced."""
        try:
            parsed_order_id = int(order_id)
        except (TypeError, ValueError):
            return 0.0

        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute(
                """SELECT COALESCE(SUM(shares_filled * fill_price), 0)
                   FROM v2_fills
                   WHERE order_id = ?""",
                [parsed_order_id],
            ).fetchone()
            fill_cost = float((row[0] if row else 0.0) or 0.0)
            if fill_cost > 0.0:
                return round(fill_cost, 2)

            row = conn.execute(
                """SELECT COALESCE(SUM(cost_basis), 0)
                   FROM v2_positions
                   WHERE order_id = ?
                     AND mode = 'live'
                     AND status = 'open'""",
                [parsed_order_id],
            ).fetchone()
            return round(float((row[0] if row else 0.0) or 0.0), 2)
        except Exception:
            log.exception("Failed to load retained D0 XGB exposure")
            return None
        finally:
            if conn:
                conn.close()

    def _d0_xgb_budget_reject_reason(self, signal: dict, next_size_usd: float) -> str | None:
        """Return D0 XGB budget reject reason, or None when the order fits."""
        if self.mode != "live" or not self._is_d0_xgb_running_max_signal(signal):
            return None

        side = str(signal.get("side") or "").upper()
        try:
            exclude_order_id = int(signal.get("_reprice_cancel_db_id"))
        except (TypeError, ValueError):
            exclude_order_id = None
        total, city_total, side_total, city_side_total = self._load_d0_xgb_deployed(
            city=str(signal.get("city") or ""),
            market_date=str(signal.get("market_date") or ""),
            side=side,
            exclude_order_id=exclude_order_id,
        )
        retained_exposure = 0.0
        if exclude_order_id is not None:
            retained = self._d0_xgb_retained_exposure_usd(exclude_order_id)
            if retained is None:
                return v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
            retained_exposure = max(0.0, float(retained or 0.0))
        size = max(0.0, float(next_size_usd or 0.0)) + retained_exposure
        if total + size > v2cfg.V2_D0_XGB_LIVE_BUDGET_USD + 1e-9:
            return v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
        if city_total + size > v2cfg.V2_D0_XGB_MAX_CITY_DAY_USD + 1e-9:
            return v2cfg.V2_D0_XGB_CITY_BUDGET_REJECT_REASON
        side_city_cap = (
            v2cfg.V2_D0_XGB_NO_MAX_CITY_DAY_USD
            if side == "NO"
            else v2cfg.V2_D0_XGB_YES_MAX_CITY_DAY_USD
        )
        if city_side_total + size > side_city_cap + 1e-9:
            return v2cfg.V2_D0_XGB_CITY_BUDGET_REJECT_REASON

        side_cap = v2cfg.V2_D0_XGB_NO_BUDGET_USD if side == "NO" else v2cfg.V2_D0_XGB_YES_BUDGET_USD
        if side_total + size > side_cap + 1e-9:
            return v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
        return None

    def _d0_xgb_remaining_usd(
        self,
        order: dict,
        *,
        filled_shares: float,
        current_price: float,
        target_price: float,
    ) -> float:
        """Return residual D0 XGB notional, capped by posted shares when available."""
        size_usd = float(order.get("size_usd") or 0.0)
        filled_shares = max(0.0, float(filled_shares or 0.0))
        current_price = max(0.0, float(current_price or 0.0))
        target_price = max(0.0, float(target_price or 0.0))
        original_remaining = max(0.0, size_usd - filled_shares * current_price)

        share_anchor = 0.0
        for key in ("posted_shares", "shares"):
            try:
                candidate_shares = float(order.get(key))
            except (TypeError, ValueError):
                candidate_shares = 0.0
            if candidate_shares > 0.0:
                share_anchor = candidate_shares
                break

        is_partial_order = (
            str(order.get("status") or "").lower() == "partial" or filled_shares > 0.0
        )
        if share_anchor <= 0.0 or target_price <= 0.0:
            if is_partial_order:
                return 0.0
            return round(original_remaining, 2)
        share_remaining = max(0.0, share_anchor - filled_shares) * target_price
        return round(min(original_remaining, share_remaining), 2)

    def _d0_xgb_retained_edge_floor(self, side: str, current_price: float) -> float:
        """Return retained-edge floor for D0 XGB side and price tier."""
        normalized_side = str(side or "").upper()
        if normalized_side == "YES":
            return v2cfg.V2_D0_XGB_YES_RETAINED_EDGE_MIN
        tier = v2cfg.d0_xgb_price_tier(current_price)
        if tier == "expensive":
            return v2cfg.V2_D0_XGB_NO_EXPENSIVE_RETAINED_EDGE_MIN
        return v2cfg.V2_D0_XGB_NO_RETAINED_EDGE_MIN

    def _d0_xgb_policy_edge(self, *, side: str, raw_edge: float | None) -> float | None:
        """Normalize current-edge context to the D0 live policy sign convention."""
        try:
            edge = float(raw_edge)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(edge):
            return None

        normalized_side = str(side or "").upper()
        if normalized_side == "YES":
            return edge if edge > 0 else None
        if normalized_side == "NO":
            return -edge if edge > 0 else None
        return None

    def _d1_yes_lotto_implied_model_prob(self, signal: dict) -> float | None:
        """Return model YES probability implied by explicit prob or price + edge."""
        for key in ("model_prob", "prob", "yes_prob", "p_yes", "our_prob"):
            value = signal.get(key)
            if value is not None:
                try:
                    return float(value)
                except (TypeError, ValueError):
                    return None
        try:
            return float(signal.get("price")) + float(signal.get("edge"))
        except (TypeError, ValueError):
            return None

    def _d1_yes_lotto_taker_fee_per_share(self, price: float) -> float:
        """Conservative weather taker fee in probability-price units."""
        return 0.05 * float(price) * (1.0 - float(price))

    def _d1_yes_lotto_all_in_edge(self, signal: dict, candidate_price: float) -> float | None:
        """Return YES edge after candidate price and conservative taker fee."""
        model_prob = self._d1_yes_lotto_implied_model_prob(signal)
        if model_prob is None:
            return None
        price = float(candidate_price)
        return model_prob - price - self._d1_yes_lotto_taker_fee_per_share(price)

    def _d1_yes_lotto_max_executable_price(self, signal: dict) -> float | None:
        """Highest sub-10c price that still keeps positive all-in edge."""
        tick = 0.01
        max_strict_lotto_price = v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE - tick
        best_price = None
        for cent in range(1, int(round(max_strict_lotto_price * 100)) + 1):
            candidate_price = round(cent / 100.0, 2)
            all_in_edge = self._d1_yes_lotto_all_in_edge(signal, candidate_price)
            if all_in_edge is not None and all_in_edge > v2cfg.V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE:
                best_price = candidate_price
        return best_price

    def _d1_yes_lotto_next_limit_price(
        self,
        *,
        signal: dict,
        current_price: float,
        bid: float,
        ask: float,
    ) -> float | None:
        """Choose the next D1 YES lotto replacement price if edge still pays."""
        max_price = self._d1_yes_lotto_max_executable_price(signal)
        if max_price is None:
            return None
        current_price = float(current_price or 0.0)
        bid = float(bid or 0.0)
        ask = float(ask or 0.0)
        if ask > 0:
            passive_ceiling = round(max(0.0, ask - v2cfg.V2_D1_YES_LOTTO_ESCALATION_TICK_STEP), 2)
            if passive_ceiling <= 0.0:
                return None
            max_price = min(max_price, passive_ceiling)
        next_price = round(
            min(max_price, max(current_price, bid) + v2cfg.V2_D1_YES_LOTTO_ESCALATION_TICK_STEP),
            2,
        )
        if next_price <= current_price:
            return None
        return next_price

    def _d1_yes_lotto_remaining_usd(
        self,
        order: dict,
        *,
        filled_shares: float,
        current_price: float,
        target_price: float,
    ) -> float:
        """Return residual D1 YES lotto notional, capped by posted shares when known."""
        size_usd = float(order.get("size_usd") or 0.0)
        filled_shares = max(0.0, float(filled_shares or 0.0))
        current_price = max(0.0, float(current_price or 0.0))
        target_price = max(0.0, float(target_price or 0.0))
        original_remaining = max(0.0, size_usd - filled_shares * current_price)
        share_anchor = 0.0
        for key in ("posted_shares", "shares"):
            try:
                candidate_shares = float(order.get(key))
            except (TypeError, ValueError):
                candidate_shares = 0.0
            if candidate_shares > 0.0:
                share_anchor = candidate_shares
                break
        is_partial_order = (
            str(order.get("status") or "").lower() == "partial" or filled_shares > 0.0
        )
        if share_anchor <= 0.0 or target_price <= 0.0:
            if is_partial_order:
                return 0.0
            return round(original_remaining, 2)
        share_remaining = max(0.0, share_anchor - filled_shares) * target_price
        return round(min(original_remaining, share_remaining), 2)

    def _load_d1_yes_lotto_deployed_for_replacement(
        self,
        *,
        city: str,
        market_date: str,
        exclude_order_id: int | None,
    ) -> tuple[float, float] | None:
        """Load D1 YES lotto deployed sleeve and city-date capital, excluding old row."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            algos = ("passive_limit_yes_lotto", "d1_yes_lotto_limit_escalation")
            roster = sorted(v2cfg.V2_D1_YES_LOTTO_LIVE_CITIES)
            roster_placeholders = ", ".join("?" for _ in roster) or "''"
            exclude_clause = "AND o.id != ?" if exclude_order_id is not None else ""
            sleeve_filter = f"""
                UPPER(COALESCE(o.side, '')) = 'YES'
                AND o.lead_hours >= 12
                AND o.lead_hours <= 24
                AND (
                    COALESCE(o.execution_algo, '') IN (?, ?)
                    OR (
                        o.price > 0
                        AND o.price < ?
                        AND LOWER(COALESCE(o.signal_source, '')) IN ('ols', 'xgb')
                        AND o.city IN ({roster_placeholders})
                    )
                )
                AND o.status IN ('filled', 'new', 'sent', 'acked', 'partial')
                AND o.mode = 'live'
                AND (p.status IS NULL OR p.status = 'open')
                {exclude_clause}
            """
            cancelled_partial_filter = f"""
                UPPER(COALESCE(o.side, '')) = 'YES'
                AND o.lead_hours >= 12
                AND o.lead_hours <= 24
                AND (
                    COALESCE(o.execution_algo, '') IN (?, ?)
                    OR (
                        o.price > 0
                        AND o.price < ?
                        AND LOWER(COALESCE(o.signal_source, '')) IN ('ols', 'xgb')
                        AND o.city IN ({roster_placeholders})
                    )
                )
                AND o.status IN ('cancelled', 'canceled')
                AND o.mode = 'live'
                AND (p.status IS NULL OR p.status = 'open')
                {exclude_clause}
            """
            params = [
                *algos,
                v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE,
                *roster,
            ]
            if exclude_order_id is not None:
                params.append(exclude_order_id)
            total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE {sleeve_filter}""",
                params,
            ).fetchone()[0]

            city_params = [city, market_date, *params]
            city_total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.city = ? AND o.market_date = ? AND {sleeve_filter}""",
                city_params,
            ).fetchone()[0]
            cancelled_partial_total = conn.execute(
                f"""SELECT COALESCE(SUM(f.shares_filled * f.fill_price), 0)
                FROM v2_orders o
                JOIN v2_fills f ON f.order_id = o.id
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE {cancelled_partial_filter}""",
                params,
            ).fetchone()[0]
            cancelled_partial_city_total = conn.execute(
                f"""SELECT COALESCE(SUM(f.shares_filled * f.fill_price), 0)
                FROM v2_orders o
                JOIN v2_fills f ON f.order_id = o.id
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.city = ? AND o.market_date = ? AND {cancelled_partial_filter}""",
                city_params,
            ).fetchone()[0]
            return (
                float(total or 0.0) + float(cancelled_partial_total or 0.0),
                float(city_total or 0.0) + float(cancelled_partial_city_total or 0.0),
            )
        except Exception:
            log.exception("Failed to load D1 YES lotto replacement budget")
            return None
        finally:
            if conn:
                conn.close()

    def _d1_yes_lotto_retained_exposure_usd(self, order: dict) -> float | None:
        """Return already-filled exposure on the order being replaced."""
        try:
            order_id = int(order.get("id"))
        except (TypeError, ValueError):
            return 0.0

        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute(
                """SELECT COALESCE(SUM(shares_filled * fill_price), 0)
                   FROM v2_fills
                   WHERE order_id = ?""",
                [order_id],
            ).fetchone()
            fill_cost = float((row[0] if row else 0.0) or 0.0)
            if fill_cost > 0.0:
                return round(fill_cost, 2)

            row = conn.execute(
                """SELECT COALESCE(SUM(cost_basis), 0)
                   FROM v2_positions
                   WHERE order_id = ?
                     AND mode = 'live'
                     AND status = 'open'""",
                [order_id],
            ).fetchone()
            return round(float((row[0] if row else 0.0) or 0.0), 2)
        except Exception:
            log.exception("Failed to load retained D1 YES lotto exposure")
            return None
        finally:
            if conn:
                conn.close()

    def _d1_yes_lotto_replacement_reject_reason(
        self, order: dict, remaining_usd: float
    ) -> str | None:
        """Return terminal reason if D1 YES lotto replacement would breach budget."""
        if self.mode != "live":
            return None
        lead_hours = order.get("lead_hours")
        total_budget = v2cfg.live_yes_lotto_budget_for_lead(lead_hours)
        city_budget = total_budget * v2cfg.live_yes_lotto_allocation_for_city(
            str(order.get("city") or "")
        )
        if total_budget <= 0.0 or city_budget <= 0.0:
            return v2cfg.V2_D1_YES_LOTTO_TERMINAL_BUDGET
        try:
            exclude_order_id = int(order.get("id"))
        except (TypeError, ValueError):
            exclude_order_id = None
        deployed = self._load_d1_yes_lotto_deployed_for_replacement(
            city=str(order.get("city") or ""),
            market_date=str(order.get("market_date") or ""),
            exclude_order_id=exclude_order_id,
        )
        if deployed is None:
            return v2cfg.V2_D1_YES_LOTTO_TERMINAL_BUDGET
        total_deployed, city_deployed = deployed
        retained_exposure = self._d1_yes_lotto_retained_exposure_usd(order)
        if retained_exposure is None:
            return v2cfg.V2_D1_YES_LOTTO_TERMINAL_BUDGET
        remaining_usd = max(0.0, float(remaining_usd or 0.0))
        replacement_exposure = retained_exposure + remaining_usd
        if total_deployed + replacement_exposure > total_budget + 1e-9:
            return v2cfg.V2_D1_YES_LOTTO_TERMINAL_BUDGET
        if city_deployed + replacement_exposure > city_budget + 1e-9:
            return v2cfg.V2_D1_YES_LOTTO_TERMINAL_BUDGET
        return None

    def _is_no_empty_book_passive_candidate(self, signal: dict) -> bool:
        """Return True when a live NO candidate may use the empty-book passive pilot."""
        if self.mode != "live" or not v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ENABLED:
            return False
        if str(signal.get("order_action", "BUY") or "BUY").upper() != "BUY":
            return False
        if str(signal.get("side") or "").upper() != "NO":
            return False
        if str(signal.get("signal_source", "ols") or "ols").lower() != "ols":
            return False
        try:
            lead_hours = int(signal.get("lead_hours"))
        except (TypeError, ValueError):
            return False
        city = str(signal.get("city") or "")
        if v2cfg.is_d1_no_live_lead_hours(lead_hours) and city not in v2cfg.V2_D1_NO_LIVE_CITIES:
            return False
        if v2cfg.is_d2_no_live_lead_hours(lead_hours) and city not in v2cfg.V2_D2_NO_LIVE_CITIES:
            return False
        if not v2cfg.is_live_no_lead_hours(lead_hours):
            return False
        try:
            edge = abs(float(signal.get("edge")))
        except (TypeError, ValueError):
            edge = 0.0
        if edge < v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MIN_EDGE:
            return False
        try:
            bid = float(signal.get("bid") or 0.0)
            ask = float(signal.get("ask") or 0.0)
        except (TypeError, ValueError):
            bid = 0.0
            ask = 0.0
        return bid <= 0.0 and ask <= 0.0

    def _apply_no_empty_book_passive_sizing_controls(
        self,
        size: float,
        *,
        min_size_usd: float = 0.0,
    ) -> float:
        adjusted = float(size or 0.0) * v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER
        adjusted = max(adjusted, float(min_size_usd or 0.0))
        return round(min(adjusted, v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD), 2)

    def _no_empty_book_passive_usage(self) -> tuple[int, float]:
        conn = get_conn("trading")
        try:
            row = conn.execute(
                """SELECT COUNT(*), COALESCE(SUM(size_usd), 0)
                FROM v2_orders
                WHERE mode = 'live'
                  AND COALESCE(order_action, 'BUY') = 'BUY'
                  AND execution_algo = ?
                  AND status IN ('new', 'sent', 'acked', 'partial')""",
                [v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME],
            ).fetchone()
            return int(row[0] or 0), float(row[1] or 0.0)
        finally:
            conn.close()

    def _no_empty_book_passive_cap_allows(self, next_size_usd: float) -> tuple[bool, str | None]:
        used_orders, used_notional = self._no_empty_book_passive_usage()
        max_orders = v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS
        max_notional = v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD
        if max_orders > 0 and used_orders >= max_orders:
            return False, f"{v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_REJECT_REASON}:orders"
        if max_notional > 0 and used_notional + float(next_size_usd or 0.0) > max_notional:
            return False, f"{v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_REJECT_REASON}:notional"
        return True, None

    def _is_trade_enabled(self, city: str) -> tuple[bool, str | None]:
        """Check if trading is enabled for this city (dashboard toggle).

        Returns (enabled, reject_reason).  reject_reason is non-None only when
        enabled is False, and is safe to read without shared-state concerns.
        """
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute(
                "SELECT trade_enabled FROM calibration_state WHERE city = ?",
                [city],
            ).fetchone()
            if row and row[0] == 0:
                log.debug("OMS: %s trading disabled via dashboard", city)
                return False, "trade_disabled"
            return True, None
        except Exception:
            log.warning("OMS: trade_enabled check failed for %s — blocking (fail-closed)", city)
            return False, "trade_enabled_check_failed"  # fail-closed
        finally:
            if conn:
                conn.close()

    async def _read_book_depth(self, token_id: str) -> dict:
        """Read L2 depth from Redis for execution algo sizing (#31b).

        Returns dict with BBO and depth (USD within 5 ticks), or zeros if unavailable.
        """
        if not self.redis or not token_id:
            return {"ask_depth": 0, "bid_depth": 0, "bid": 0, "ask": 0}

        try:
            depth_key = v2cfg.KEY_DEPTH.format(token_id=token_id)
            data = await self.redis.hgetall(depth_key)
            if not data:
                log.debug("No depth data for %s — algos will use fallback sizing", token_id)
                return {"ask_depth": 0, "bid_depth": 0, "bid": 0, "ask": 0}
            return {
                "ask_depth": float(data.get("total_ask_5tick", 0)),
                "bid_depth": float(data.get("total_bid_5tick", 0)),
                "bid": float(data.get("best_bid", 0)),
                "ask": float(data.get("best_ask", 0)),
            }
        except Exception:
            log.debug("Failed to read depth for %s — using 0", token_id)
            return {"ask_depth": 0, "bid_depth": 0, "bid": 0, "ask": 0}

    async def _read_bbo_price(self, token_id: str) -> dict:
        """Read token BBO from Redis price cache for exit pricing."""
        if not self.redis or not token_id:
            return {"bid": 0, "ask": 0, "ts": None}

        try:
            price_key = v2cfg.KEY_PRICES.format(token_id=token_id)
            data = await self.redis.hgetall(price_key)
            if not data:
                return {"bid": 0, "ask": 0, "ts": None}
            return {
                "bid": float(data.get("best_bid", data.get("bid", 0)) or 0),
                "ask": float(data.get("best_ask", data.get("ask", 0)) or 0),
                "ts": data.get("ts"),
            }
        except Exception:
            log.debug("Failed to read BBO price for %s — using 0", token_id)
            return {"bid": 0, "ask": 0, "ts": None}

    async def get_executable_exit_price(self, position: dict) -> dict:
        """Return executable bid for selling a position's side token.

        The return shape is intentionally dict-based so callers can record
        block reasons in v2_tp_events without guessing.
        """
        token_id = position.get("clob_token_id")
        if not token_id:
            return {"price": None, "source": "redis_depth", "reason": "missing_token_id"}

        depth = await self._read_book_depth(str(token_id))
        bid_raw = depth.get("bid")
        try:
            bid = float(bid_raw)
        except (TypeError, ValueError):
            bid = 0.0

        if bid > 0:
            return {"price": bid, "source": "redis_depth", "reason": None}

        bbo = await self._read_bbo_price(str(token_id))
        bbo_bid_raw = bbo.get("bid")
        try:
            bbo_bid = float(bbo_bid_raw)
        except (TypeError, ValueError):
            bbo_bid = 0.0

        if bbo_bid <= 0:
            return {"price": None, "source": "redis_depth", "reason": "missing_bid"}

        return {"price": bbo_bid, "source": "redis_bbo", "reason": None}

    def _is_duplicate(self, signal: dict) -> bool:
        """Check if we already have an active order on this city+date+bucket+side.
        Also blocks opposing positions (YES+NO on same bucket = guaranteed loss).
        Scoped to self.mode so dry and live dedup independently.

        U5: In live mode, if an active unfilled order exists at a DIFFERENT price,
        cancel-and-replace instead of blocking. Prevents stale limit orders from
        sitting 30min on an outdated price.
        """
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")

            city = signal.get("city", "")
            mdate = signal.get("market_date", "")
            bucket = signal.get("bucket", "")
            side = signal.get("side", "")
            new_price = signal.get("price", 0)

            # Same side dedup (scoped to mode — dry and live are independent)
            # Exclude filled orders whose positions are already closed (allow re-entry)
            row = conn.execute(
                """SELECT o.id, o.price, o.clob_order_id, o.status, o.lead_hours,
                          o.posted_price
                FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.city = ? AND o.market_date = ? AND o.bucket = ? AND o.side = ?
                  AND o.mode = ?
                  AND o.status IN ('new', 'sent', 'acked', 'partial', 'filled')
                  AND (o.status != 'filled' OR p.status IS NULL OR p.status = 'open')
                LIMIT 1""",
                [city, mdate, bucket, side, self.mode],
            ).fetchone()

            # U5: Flag for cancel-and-replace if price changed (live mode, unfilled only).
            # Only flags intent here — actual CLOB cancel + DB update happen in on_signal
            # AFTER cancel is confirmed. No DB writes until CLOB cancel succeeds (H11).
            # H11: Only reprice if old order has a cancellable CLOB ID.
            # Orders in 'sent' state may not have clob_order_id yet (persisted on ack).
            # Without an ID, CLOB cancel is impossible — dedup blocks until ack arrives.
            is_d1_yes_lotto_replacement = (
                str(signal.get("_execution_algo_hint") or "") == "d1_yes_lotto_limit_escalation"
                and str(signal.get("side") or "").upper() == "YES"
                and v2cfg.is_d1_yes_lotto_live_lead_hours(signal.get("lead_hours"))
            )
            is_d0_xgb_replacement = str(
                signal.get("_execution_algo_hint") or ""
            ) == v2cfg.V2_D0_XGB_ALGO_NAME and v2cfg.is_d0_xgb_live_lead_hours(
                signal.get("lead_hours")
            )
            reprice_status = None
            if row:
                reprice_status = row[3]
            is_repriceable_status = reprice_status in ("sent", "acked") or (
                reprice_status == "partial"
                and (is_d1_yes_lotto_replacement or is_d0_xgb_replacement)
            )
            if row and self.mode == "live" and is_repriceable_status and row[2]:
                try:
                    existing_lead = int(row[4]) if len(row) > 4 and row[4] is not None else None
                    new_lead = int(signal.get("lead_hours"))
                except (TypeError, ValueError):
                    existing_lead = None
                    new_lead = None

                # U5 reprice is only valid when lead_hours is identical.
                # Different leads must stay blocked so same-key caps are enforced.
                if existing_lead is not None and existing_lead == new_lead:
                    old_price = row[5] if len(row) > 5 and row[5] is not None else row[1] or 0
                    price_diff = abs(new_price - old_price) / old_price if old_price > 0 else 1
                    if price_diff > 0.01:  # >1% price change → flag for reprice
                        signal["_reprice_cancel_clob_id"] = row[2]  # CLOB order to cancel
                        signal["_reprice_cancel_db_id"] = row[0]  # DB order to mark cancelled
                        log.info(
                            "OMS reprice: flagged order %d for cancel (%s %s %s @ %.3f) → new @ %.3f (%.1f%% change)",
                            row[0],
                            city,
                            bucket,
                            side,
                            old_price,
                            new_price,
                            price_diff * 100,
                        )
                        return False  # Allow new order through

            if not row:
                # Opposing position check — block YES if NO exists on same bucket (and vice versa)
                opposite = "NO" if side == "YES" else "YES"
                row = conn.execute(
                    """SELECT o.id FROM v2_orders o
                    LEFT JOIN v2_positions p ON p.order_id = o.id
                    WHERE o.city = ? AND o.market_date = ? AND o.bucket = ? AND o.side = ?
                      AND o.mode = ?
                      AND o.status IN ('new', 'sent', 'acked', 'partial', 'filled')
                      AND (o.status != 'filled' OR p.status IS NULL OR p.status = 'open')
                    LIMIT 1""",
                    [city, mdate, bucket, opposite, self.mode],
                ).fetchone()
                if row:
                    signal["_oms_skip_reason"] = "opposing_order_exists"
                    log.debug(
                        "OMS opposing block: %s %s %s %s blocked (opposing %s order %d exists)",
                        city,
                        mdate,
                        bucket,
                        side,
                        opposite,
                        row[0],
                    )
                    return True
            if row:
                try:
                    existing_lead = int(row[4]) if len(row) > 4 and row[4] is not None else None
                    new_lead = int(signal.get("lead_hours"))
                except (TypeError, ValueError):
                    existing_lead = None
                    new_lead = None
                signal["_oms_skip_reason"] = (
                    v2cfg.V2_LIVE_SAME_KEY_EXPOSURE_REJECT_REASON
                    if self.mode == "live"
                    and existing_lead is not None
                    and existing_lead != new_lead
                    else "duplicate_order_exists"
                )
                log.debug(
                    "OMS dedup: skipping %s %s %s %s (order %d exists)",
                    signal.get("city"),
                    signal.get("market_date"),
                    signal.get("bucket"),
                    signal.get("side"),
                    row[0],
                )
                return True
            return False
        except Exception:
            if self.mode == "live":
                signal["_oms_skip_reason"] = "dedup_check_failed"
                log.exception("OMS dedup check failed — rejecting live order fail-closed")
                return True
            log.exception("OMS dedup check failed — allowing non-live order")
            return False
        finally:
            if conn:
                conn.close()

    def _build_rejected_order(
        self,
        signal: dict,
        *,
        now: str,
        size_usd: float,
        shares: float,
        reject_reason: str,
        price: float | None = None,
    ) -> dict:
        """Construct a consistent rejected-order audit payload."""
        if self.mode == "live" and not signal.get("d0_xgb_strategy_label"):
            try:
                self._apply_d0_xgb_strategy_router(
                    signal,
                    float(size_usd or 0.0),
                    require_live_policy=False,
                )
            except Exception:
                log.exception("Failed to attach D0 XGB router metadata to rejected order")
        try:
            audit_price = float(signal.get("price", 0) if price is None else price)
        except (TypeError, ValueError):
            audit_price = 0.0
        if not math.isfinite(audit_price):
            audit_price = 0.0
        order = {
            "signal_id": signal.get("signal_id"),
            "parent_order_id": signal.get("parent_order_id"),
            "root_signal_id": signal.get("root_signal_id") or signal.get("signal_id"),
            "model_variant": signal.get("model_variant") or signal.get("variant"),
            "city": signal.get("city", ""),
            "market_date": signal.get("market_date", ""),
            "bucket": signal.get("bucket", ""),
            "side": signal.get("side", ""),
            "price": audit_price,
            "size_usd": size_usd,
            "shares": shares,
            "edge": signal.get("edge"),
            "signal_source": signal.get("signal_source", "ols"),
            "status": OrderState.REJECTED.value,
            "condition_id": signal.get("condition_id"),
            "clob_token_id": signal.get("clob_token_id"),
            "lead_hours": signal.get("lead_hours"),
            "local_hour": signal.get("local_hour"),
            "hours_to_peak": signal.get("hours_to_peak"),
            "mode": self.mode,
            "reject_reason": reject_reason,
            "execution_algo": signal.get("_execution_algo_hint"),
            "model_prob": signal.get("model_prob"),
            "attempt_started_at": signal.get("_attempt_started_at") or now,
            "repost_count": int(signal.get("_repost_count") or 0),
            "execution_stage": signal.get("_execution_stage"),
            "terminal_reason": signal.get("_terminal_reason") or reject_reason,
            "observed_max_source": signal.get("observed_max_source"),
            "observed_max_age_min": signal.get("observed_max_age_min"),
            "wallet_pattern_label": signal.get("wallet_pattern_label"),
            "wallet_pattern_reasons": format_pattern_reasons(signal.get("wallet_pattern_reasons")),
            "wallet_pattern_sample_count": signal.get("wallet_pattern_sample_count"),
            "wallet_pattern_pf": signal.get("wallet_pattern_pf"),
            "created_at": now,
            "updated_at": now,
        }
        order.update(_d0_xgb_router_metadata(signal))
        return order

    def _d0_xgb_router_metadata_for_position(self, position: dict) -> dict:
        metadata = {
            key: value
            for key, value in _d0_xgb_router_metadata(position).items()
            if value is not None
        }
        if metadata:
            return metadata
        order_id = position.get("order_id")
        if order_id is None:
            return {}
        conn = None
        try:
            conn = get_conn("trading")
            row = conn.execute(
                """
                SELECT d0_xgb_strategy_label, d0_xgb_strategy_reasons,
                       d0_xgb_size_multiplier, d0_xgb_max_position_usd,
                       d0_xgb_router_version, d0_xgb_pre_router_size_usd,
                       d0_xgb_post_router_size_usd
                FROM v2_orders
                WHERE id = ?
                """,
                [order_id],
            ).fetchone()
            if not row:
                return {}
            return {
                field: row[index]
                for index, field in enumerate(_D0_XGB_ROUTER_METADATA_FIELDS)
                if row[index] is not None
            }
        except Exception:
            log.exception(
                "Failed to load D0 XGB router metadata for position %s", position.get("id")
            )
            return {}
        finally:
            if conn:
                conn.close()

    def _ensure_tables(self):
        """Create v2_orders/fills/positions tables if they don't exist."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(_CREATE_V2_ORDERS)
            conn.execute(_CREATE_V2_FILLS)
            conn.execute(_CREATE_V2_POSITIONS)
            ensure_runtime_state_table(conn)
            ensure_tp_event_tables(conn)
            # Migration: add latency_ms column if missing
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN latency_ms REAL")
            except sqlite3.OperationalError:
                pass  # already exists
            # Audit fix: add clob_token_id to positions (needed for TP SELL orders)
            try:
                conn.execute("ALTER TABLE v2_positions ADD COLUMN clob_token_id TEXT")
            except sqlite3.OperationalError:
                pass  # already exists
            # Story 9: pre-post order identity for restart reconciliation
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN order_hash TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add order_hash column: %s", e)
                    raise
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN posted_price REAL")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add posted_price column: %s", e)
                    raise
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN posted_shares REAL")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add posted_shares column: %s", e)
                    raise
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN order_action TEXT DEFAULT 'BUY'")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add order_action column: %s", e)
                    raise
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN source_position_id INTEGER")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add source_position_id column: %s", e)
                    raise
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN exit_reason TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add exit_reason column: %s", e)
                    raise
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN reject_reason TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add reject_reason column: %s", e)
                    raise
            try:
                conn.execute("ALTER TABLE v2_orders ADD COLUMN execution_algo TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    log.error("Failed to add execution_algo column: %s", e)
                    raise
            for column_name, column_sql in (
                ("attempt_started_at", "TEXT"),
                ("repost_count", "INTEGER DEFAULT 0"),
                ("execution_stage", "TEXT"),
                ("terminal_reason", "TEXT"),
                ("model_prob", "REAL"),
                ("observed_max_source", "TEXT"),
                ("observed_max_age_min", "REAL"),
                ("wallet_pattern_label", "TEXT"),
                ("wallet_pattern_reasons", "TEXT"),
                ("wallet_pattern_sample_count", "INTEGER"),
                ("wallet_pattern_pf", "REAL"),
                ("parent_order_id", "INTEGER"),
                ("root_signal_id", "INTEGER"),
                ("signal_id", "INTEGER"),
                ("model_variant", "TEXT"),
                ("ghost_proof_count", "INTEGER DEFAULT 0"),
                ("ghost_last_proof_at", "TEXT"),
                ("d0_xgb_strategy_label", "TEXT"),
                ("d0_xgb_strategy_reasons", "TEXT"),
                ("d0_xgb_size_multiplier", "REAL"),
                ("d0_xgb_max_position_usd", "REAL"),
                ("d0_xgb_router_version", "TEXT"),
                ("d0_xgb_pre_router_size_usd", "REAL"),
                ("d0_xgb_post_router_size_usd", "REAL"),
            ):
                try:
                    conn.execute(f"ALTER TABLE v2_orders ADD COLUMN {column_name} {column_sql}")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.error("Failed to add %s column: %s", column_name, e)
                        raise
            self._migrate_exit_dedup_index(conn)
            for idx in _CREATE_INDEXES:
                conn.execute(idx)
            conn.commit()
        except Exception:
            log.exception("Failed to create OMS tables")
            raise
        finally:
            if conn:
                conn.close()

    def _migrate_exit_dedup_index(self, conn: sqlite3.Connection):
        """Replace legacy exit dedupe keyed by reason with one active SELL per position."""
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_v2_orders_exit_dedup'"
        ).fetchone()
        existing_sql = str((row[0] if row else "") or "").lower()
        if "source_position_id, mode" in existing_sql and "exit_reason" not in existing_sql:
            return

        duplicates = conn.execute(
            """
            SELECT source_position_id, mode, COUNT(*) AS n
            FROM v2_orders
            WHERE order_action = 'SELL'
              AND status IN ('new', 'sent', 'acked', 'partial')
              AND source_position_id IS NOT NULL
            GROUP BY source_position_id, mode
            HAVING COUNT(*) > 1
            LIMIT 5
            """
        ).fetchall()
        if not isinstance(duplicates, list):
            # Unit tests sometimes use MagicMock connections that do not model
            # sqlite cursor return types. Real sqlite always returns a list.
            return
        if duplicates:
            summary = [
                f"pos={row[0]} mode={row[1]} active_sell_count={row[2]}" for row in duplicates
            ]
            raise RuntimeError(
                "Cannot migrate active SELL dedupe index while duplicate active exits exist: "
                + "; ".join(summary)
            )

        conn.execute("DROP INDEX IF EXISTS idx_v2_orders_exit_dedup")

    def _resolve_min_order_shares(self, signal: dict) -> float:
        """Get the market minimum order size in shares.

        Weather books currently advertise a 5-share minimum. If a caller later
        provides a market-specific override from the order book, use it.
        """
        raw_min = signal.get("min_order_size")
        if raw_min is None:
            return _DEFAULT_MIN_ORDER_SHARES

        try:
            min_shares = float(raw_min)
            if min_shares > 0:
                return min_shares
        except (TypeError, ValueError):
            pass

        log.warning(
            "OMS: invalid min_order_size=%r for %s %s %s — using %.0f-share fallback",
            raw_min,
            signal.get("city", ""),
            signal.get("bucket", ""),
            signal.get("side", ""),
            _DEFAULT_MIN_ORDER_SHARES,
        )
        return _DEFAULT_MIN_ORDER_SHARES

    def _calculate_order_size_metrics(
        self,
        price: float,
        size_usd: float,
        min_order_shares: float,
    ) -> tuple[float, float, float]:
        """Return rounded price, shares, and required USD to meet the minimum size."""
        from v2.exchange import round_to_tick

        rounded_price = round_to_tick(price)
        if rounded_price <= 0:
            return rounded_price, 0.0, 0.0

        shares = size_usd / rounded_price
        min_size_usd = round(min_order_shares * rounded_price, 2)
        return rounded_price, shares, min_size_usd

    async def on_signal(self, signal: dict) -> dict | None:
        """Process a signal from the signal engine.

        Creates a v2_orders row, then either simulates fill (dry) or
        places a real CLOB order (live).

        Args:
            signal: dict with keys: signal_id, city, market_date, bucket, side,
                    price, size_usd, edge, signal_source, lead_hours, local_hour,
                    hours_to_peak, condition_id, clob_token_id

        Returns:
            Order dict with id and status, or None if rejected.
        """
        import time

        t0 = time.monotonic()
        now = datetime.now(timezone.utc).isoformat()
        entry_price = signal.get("price", 0)
        size = signal.get("size_usd", 0)
        city = signal.get("city", "")
        lead_hours = signal.get("lead_hours", 0)
        lead_hours_for_limit = _lead_hours_float(lead_hours)
        if self.mode == "live" and self._is_d0_xgb_signal_intent(signal):
            signal["_execution_algo_hint"] = v2cfg.V2_D0_XGB_ALGO_NAME

        # Live mode city + lead whitelist
        if self.mode == "live":
            d0_xgb_city_allowed = self._is_d0_xgb_signal_intent(signal)
            if (
                v2cfg.V2_LIVE_CITIES
                and city not in v2cfg.V2_LIVE_CITIES
                and not d0_xgb_city_allowed
            ):
                return None  # Not in live whitelist — skip silently (dry mode still processes)
            policy_reject_reason = self._live_buy_policy_reject_reason(signal)
            if policy_reject_reason:
                log.warning(
                    "OMS live BUY policy reject: %s %s %s source=%s lead=%s (%s)",
                    signal.get("city", ""),
                    signal.get("bucket", ""),
                    signal.get("side", ""),
                    signal.get("signal_source", ""),
                    signal.get("lead_hours", ""),
                    policy_reject_reason,
                )
                reject_order = self._build_rejected_order(
                    signal,
                    now=now,
                    size_usd=size,
                    shares=0,
                    reject_reason=policy_reject_reason,
                    price=entry_price,
                )
                await asyncio.to_thread(self._insert_order, reject_order)
                return None
            if lead_hours_for_limit is None or lead_hours_for_limit > v2cfg.V2_LIVE_MAX_LEAD_HOURS:
                return None  # Beyond live lead limit
            if not self._live_order_placement_enabled():
                reject_reason = v2cfg.V2_LIVE_ORDER_PLACEMENT_REJECT_REASON
                log.warning(
                    "OMS live order placement frozen: rejecting %s %s %s (%s)",
                    signal.get("city", ""),
                    signal.get("bucket", ""),
                    signal.get("side", ""),
                    reject_reason,
                )
                reject_order = self._build_rejected_order(
                    signal,
                    now=now,
                    size_usd=size,
                    shares=0,
                    reject_reason=reject_reason,
                    price=entry_price,
                )
                await asyncio.to_thread(self._insert_order, reject_order)
                return None

        # trade_enabled check — respect dashboard toggle (calibration_state.trade_enabled)
        trade_ok, trade_reject_reason = self._is_trade_enabled(city)
        if not trade_ok:
            reject_order = self._build_rejected_order(
                signal,
                now=now,
                size_usd=size,
                shares=0,
                reject_reason=trade_reject_reason or "trade_disabled",
            )
            await asyncio.to_thread(self._insert_order, reject_order)
            return None

        # Dedup + opposing position check
        if self._is_duplicate(signal):
            reject_order = self._build_rejected_order(
                signal,
                now=now,
                size_usd=size,
                shares=0,
                reject_reason=signal.get("_oms_skip_reason", "duplicate_or_opposing_order"),
            )
            await asyncio.to_thread(self._insert_order, reject_order)
            return None

        # Per-position size cap: 8% of bankroll (match V1 executor.py:437)
        from v2.bankroll import effective_bankroll

        size = self._apply_xgb_live_sizing_controls(signal, size)
        size = self._apply_d1_yes_lotto_live_sizing_controls(signal, size)
        size = self._apply_d0_xgb_live_sizing_controls(signal, size)
        size, d0_xgb_router_metadata = self._apply_d0_xgb_strategy_router(signal, size)
        max_position = effective_bankroll(mode=self.mode) * 0.08
        router_max_position = d0_xgb_router_metadata.get("d0_xgb_max_position_usd")
        if router_max_position is not None:
            try:
                max_position = min(max_position, float(router_max_position))
            except (TypeError, ValueError):
                pass
        if size > max_position:
            size = round(max_position, 2)
        d0_xgb_hard_size_cap = None
        if self.mode == "live" and self._is_d0_xgb_running_max_signal(signal):
            configured_cap = self._d0_xgb_live_config_size_cap(signal)
            if configured_cap is not None:
                d0_xgb_hard_size_cap = round(min(float(configured_cap), float(max_position)), 2)

        # Pre-trade risk gate
        if self.risk_gate is not None:
            passed, reject_reason, size_mult = self.risk_gate.check(
                signal,
                bid=signal.get("bid", 0),
                ask=signal.get("ask", 0),
                data_ts=signal.get("data_ts", ""),
                ensemble_spread=signal.get("ensemble_spread"),
            )
            if not passed:
                log.info(
                    "OMS reject: risk gate blocked %s %s %s — %s",
                    signal.get("city", ""),
                    signal.get("bucket", ""),
                    signal.get("side", ""),
                    reject_reason,
                )
                reject_order = self._build_rejected_order(
                    signal,
                    now=now,
                    size_usd=size,
                    shares=0,
                    reject_reason=reject_reason or "risk_gate",
                    price=entry_price,
                )
                await asyncio.to_thread(self._insert_order, reject_order)
                return None

            # Apply size adjustment from risk gate (e.g., spread sizing)
            size = round(size * size_mult, 2)
            # D0 XGB treats a passing risk gate as permission to post the CLOB
            # minimum ticket. Budget gates below still bound the topped-up size.

        size = self._apply_d0_xgb_live_min_post_notional(
            signal,
            size,
            max_size_usd=d0_xgb_hard_size_cap,
        )

        min_order_shares = self._resolve_min_order_shares(signal)
        rounded_price, shares, min_size_usd = self._calculate_order_size_metrics(
            entry_price,
            size,
            min_order_shares,
        )
        topped_size = self._apply_d0_xgb_live_min_shares(
            signal,
            size=size,
            rounded_price=rounded_price,
            min_order_shares=min_order_shares,
            max_size_usd=d0_xgb_hard_size_cap,
        )
        if topped_size != size:
            size = topped_size
            rounded_price, shares, min_size_usd = self._calculate_order_size_metrics(
                entry_price,
                size,
                min_order_shares,
            )

        execution_algo = None
        if self._is_no_empty_book_passive_candidate(signal):
            execution_algo = v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME
            signal["_execution_algo_hint"] = execution_algo
            size = self._apply_no_empty_book_passive_sizing_controls(
                size,
                min_size_usd=min_size_usd,
            )
            passive_allowed, passive_reject_reason = self._no_empty_book_passive_cap_allows(size)
            if not passive_allowed:
                log.warning(
                    "OMS NO empty-book passive cap blocked %s %s %s $%.2f (%s)",
                    signal.get("city", ""),
                    signal.get("bucket", ""),
                    signal.get("side", ""),
                    size,
                    passive_reject_reason,
                )
                reject_order = self._build_rejected_order(
                    signal,
                    now=now,
                    size_usd=size,
                    shares=0,
                    reject_reason=passive_reject_reason
                    or v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_REJECT_REASON,
                    price=entry_price,
                )
                await asyncio.to_thread(self._insert_order, reject_order)
                return None

            rounded_price, shares, min_size_usd = self._calculate_order_size_metrics(
                entry_price,
                size,
                min_order_shares,
            )

        if self.mode == "live" and self._is_d0_xgb_running_max_signal(signal):
            execution_algo = v2cfg.V2_D0_XGB_ALGO_NAME
            signal["_execution_algo_hint"] = execution_algo

        if self.mode == "live" and self._is_d1_yes_lotto_signal(signal):
            execution_algo = (
                "d1_yes_lotto_limit_escalation"
                if v2cfg.V2_D1_YES_LOTTO_ESCALATION_ENABLED
                else "passive_limit_yes_lotto"
            )
            signal["_execution_algo_hint"] = execution_algo

        if rounded_price <= 0:
            log.error(
                "OMS reject: invalid rounded price %.4f for %s %s %s",
                rounded_price,
                signal.get("city", ""),
                signal.get("bucket", ""),
                signal.get("side", ""),
            )
            reject_order = self._build_rejected_order(
                signal,
                now=now,
                size_usd=size,
                shares=0,
                reject_reason="invalid_price",
                price=entry_price,
            )
            await asyncio.to_thread(self._insert_order, reject_order)
            return None

        if shares + 1e-9 < min_order_shares:
            log.info(
                "OMS reject: %s %s %s %.2f shares below %.0f-share minimum after sizing ($%.2f < $%.2f required @ %.3f)",
                signal.get("city", ""),
                signal.get("bucket", ""),
                signal.get("side", ""),
                shares,
                min_order_shares,
                size,
                min_size_usd,
                rounded_price,
            )
            reject_reason = (
                "no_empty_book_passive_below_min_shares"
                if execution_algo == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME
                else "below_min_shares"
            )
            reject_order = self._build_rejected_order(
                signal,
                now=now,
                size_usd=size,
                shares=shares,
                reject_reason=reject_reason,
                price=entry_price,
            )
            await asyncio.to_thread(self._insert_order, reject_order)
            return None

        d0_xgb_budget_reject = self._d0_xgb_budget_reject_reason(signal, size)
        if d0_xgb_budget_reject is not None:
            reject_order = self._build_rejected_order(
                signal,
                now=now,
                size_usd=size,
                shares=shares,
                reject_reason=d0_xgb_budget_reject,
                price=entry_price,
            )
            await asyncio.to_thread(self._insert_order, reject_order)
            return None

        if self.mode == "live":
            tiny_allowed, tiny_reject_reason = await asyncio.to_thread(
                self._tiny_live_cap_allows,
                size,
            )
            if not tiny_allowed:
                log.warning(
                    "OMS tiny-live cap blocked %s %s %s $%.2f (%s)",
                    signal.get("city", ""),
                    signal.get("bucket", ""),
                    signal.get("side", ""),
                    size,
                    tiny_reject_reason,
                )
                reject_order = self._build_rejected_order(
                    signal,
                    now=now,
                    size_usd=size,
                    shares=shares,
                    reject_reason=tiny_reject_reason or v2cfg.V2_TINY_LIVE_REJECT_REASON,
                    price=entry_price,
                )
                await asyncio.to_thread(self._insert_order, reject_order)
                return None

        execution_stage = signal.get("_execution_stage")
        if execution_stage is None and self.mode == "live":
            if self._is_d0_xgb_running_max_signal(signal):
                execution_stage = v2cfg.V2_D0_XGB_STAGE_PASSIVE
            elif self._is_d1_yes_lotto_signal(signal):
                execution_stage = v2cfg.V2_D1_YES_LOTTO_STAGE_PASSIVE

        # Create order in NEW state
        order = {
            "signal_id": signal.get("signal_id"),
            "parent_order_id": signal.get("parent_order_id"),
            "root_signal_id": signal.get("root_signal_id") or signal.get("signal_id"),
            "model_variant": signal.get("model_variant") or signal.get("variant"),
            "city": signal["city"],
            "market_date": signal["market_date"],
            "bucket": signal["bucket"],
            "side": signal["side"],
            "price": entry_price,
            "size_usd": size,
            "shares": shares,
            "edge": signal.get("edge"),
            "signal_source": signal.get("signal_source", "ols"),
            "status": OrderState.NEW.value,
            "condition_id": signal.get("condition_id"),
            "clob_token_id": signal.get("clob_token_id"),
            "lead_hours": signal.get("lead_hours"),
            "local_hour": signal.get("local_hour"),
            "hours_to_peak": signal.get("hours_to_peak"),
            "bid": signal.get("bid", 0),
            "ask": signal.get("ask", 0),
            "mode": self.mode,
            "execution_algo": execution_algo,
            "model_prob": signal.get("model_prob"),
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "attempt_started_at": signal.get("_attempt_started_at") or now,
            "repost_count": int(signal.get("_repost_count") or 0),
            "execution_stage": execution_stage,
            "terminal_reason": signal.get("_terminal_reason"),
            "observed_max_source": signal.get("observed_max_source"),
            "observed_max_age_min": signal.get("observed_max_age_min"),
            "wallet_pattern_label": signal.get("wallet_pattern_label"),
            "wallet_pattern_reasons": format_pattern_reasons(signal.get("wallet_pattern_reasons")),
            "wallet_pattern_sample_count": signal.get("wallet_pattern_sample_count"),
            "wallet_pattern_pf": signal.get("wallet_pattern_pf"),
            "created_at": now,
            "updated_at": now,
        }
        order.update(_d0_xgb_router_metadata(signal))

        # H11: For live reprices, confirm CLOB cancel BEFORE inserting replacement
        # order. If cancel fails, abort — next signal cycle retries implicitly.
        reprice_clob_id = signal.get("_reprice_cancel_clob_id")
        reprice_db_id = signal.get("_reprice_cancel_db_id")
        if self.mode == "live" and reprice_clob_id:
            if not self.exchange:
                log.warning("OMS reprice: no exchange — cannot cancel %s", reprice_clob_id[:20])
                return None
            if not reprice_db_id:
                log.warning(
                    "OMS reprice: missing DB id for CLOB cancel %s — aborting reprice",
                    reprice_clob_id[:20],
                )
                return None

            cancel_result = await self._cancel_live_clob_order_verified(
                order_id=int(reprice_db_id),
                clob_oid=reprice_clob_id,
                reason="reprice",
            )
            if cancel_result != "cancelled":
                log.warning(
                    "OMS reprice: verified CLOB cancel failed for %s (result=%s) — aborting reprice",
                    reprice_clob_id[:20],
                    cancel_result,
                )
                return None

            log.info("OMS reprice: CLOB cancel terminal for %s", reprice_clob_id[:20])

        # Persist new order to DB
        order_id = await asyncio.to_thread(self._insert_order, order)
        if order_id is None:
            return None
        order["id"] = order_id

        # Read L2 depth from Redis (#31b) — feeds into execution algo sizing
        depth = await self._read_book_depth(signal.get("clob_token_id"))
        order["book_depth"] = depth["ask_depth"]
        order["bid_depth"] = depth["bid_depth"]

        if self.mode == "dry":
            # Dry mode: simulate full lifecycle → SENT → ACKED → FILLED
            await self._simulate_dry_fill(order)
        else:
            # C2: Fire-and-forget — don't block signal pipeline waiting for
            # live order post/reconciliation. Fill monitor loop (C1) handles
            # ACKED → FILLED → position creation.
            task = asyncio.ensure_future(self._place_live_order(order))
            task.add_done_callback(
                lambda t: (
                    t.result()
                    if not t.cancelled() and t.exception() is None
                    else log.error("Live order task failed: %s", t.exception())
                    if t.exception()
                    else None
                )
            )

        return order

    async def submit_position_exit(
        self,
        position: dict,
        *,
        exit_price: float,
        take_pct: float,
        exit_reason: str = "tp_trailing",
        wait_for_post: bool = False,
    ) -> dict | None:
        """Create a tracked SELL order for an existing position."""
        from v2.exchange import round_to_tick
        from v2.tp_policy import TP_BLOCKED_MIN_SHARES, compute_tp_exit_shares

        position_id = position.get("id")
        if not position_id:
            return None

        existing = await asyncio.to_thread(self._get_active_exit_order, position_id)
        if existing is not None:
            return existing

        if not self._live_order_placement_enabled():
            log.warning(
                "Live exit order placement frozen: rejecting pos=%s %s %s (%s)",
                position_id,
                position.get("city", ""),
                position.get("bucket", ""),
                v2cfg.V2_LIVE_ORDER_PLACEMENT_REJECT_REASON,
            )
            return None

        rounded_price = round_to_tick(exit_price)
        raw_position_shares = position.get("shares", 0.0)
        raw_take_pct = take_pct
        try:
            position_shares = float(raw_position_shares or 0.0)
        except (TypeError, ValueError):
            position_shares = 0.0
        if not math.isfinite(position_shares):
            position_shares = 0.0
        try:
            parsed_take_pct = float(raw_take_pct)
        except (TypeError, ValueError):
            parsed_take_pct = 0.0
        if not math.isfinite(parsed_take_pct):
            parsed_take_pct = 0.0

        raw_shares_to_sell = position_shares * parsed_take_pct
        if rounded_price <= 0 or raw_shares_to_sell <= 0:
            log.error(
                "SELL rejected: position %d %s %s %s — rounded_price=%.4f shares_to_sell=%.2f"
                " (raw exit_price=%.4f shares=%.2f take_pct=%.2f)",
                position_id,
                position.get("city", ""),
                position.get("bucket", ""),
                position.get("side", ""),
                rounded_price,
                raw_shares_to_sell,
                exit_price,
                position_shares,
                parsed_take_pct,
            )
            return None

        min_order_shares = self._resolve_min_order_shares({})
        shares_to_sell, block_reason = compute_tp_exit_shares(
            position_shares=position_shares,
            take_pct=parsed_take_pct,
            min_order_shares=min_order_shares,
        )
        if block_reason == TP_BLOCKED_MIN_SHARES:
            log.warning(
                "Exit order skipped: position %s %s %s %.2f shares below %.0f-share minimum",
                position.get("city", ""),
                position.get("bucket", ""),
                position.get("side", ""),
                position_shares,
                min_order_shares,
            )
            return None
        if rounded_price <= 0 or not shares_to_sell or shares_to_sell <= 0:
            log.error(
                "SELL rejected: position %d %s %s %s — rounded_price=%.4f shares_to_sell=%.2f"
                " (raw exit_price=%.4f shares=%.2f take_pct=%.2f)",
                position_id,
                position.get("city", ""),
                position.get("bucket", ""),
                position.get("side", ""),
                rounded_price,
                shares_to_sell or 0.0,
                exit_price,
                position_shares,
                parsed_take_pct,
            )
            return None

        now = datetime.now(timezone.utc).isoformat()
        size_usd = rounded_price * shares_to_sell
        if self.mode == "live":
            if not str(position.get("clob_token_id") or "").strip():
                log.warning(
                    "SELL rejected: position %d %s %s %s missing clob_token_id",
                    position_id,
                    position.get("city", ""),
                    position.get("bucket", ""),
                    position.get("side", ""),
                )
                return None
            tiny_allowed, tiny_reject_reason = await asyncio.to_thread(
                self._tiny_live_cap_allows,
                size_usd,
            )
            if not tiny_allowed:
                log.warning(
                    "SELL tiny-live cap blocked pos=%s %s %s $%.2f (%s)",
                    position_id,
                    position.get("city", ""),
                    position.get("bucket", ""),
                    size_usd,
                    tiny_reject_reason,
                )
                return None

        order = {
            "signal_id": position.get("signal_id"),
            "city": position.get("city", ""),
            "market_date": position.get("market_date", ""),
            "bucket": position.get("bucket", ""),
            "side": position.get("side", ""),
            "price": rounded_price,
            "size_usd": size_usd,
            "shares": shares_to_sell,
            "edge": None,
            "signal_source": "tp_exit",
            "status": OrderState.NEW.value,
            "condition_id": position.get("condition_id"),
            "clob_token_id": position.get("clob_token_id"),
            "lead_hours": position.get("lead_hours"),
            "local_hour": position.get("local_hour"),
            "hours_to_peak": position.get("hours_to_peak"),
            "mode": self.mode,
            "order_action": "SELL",
            "source_position_id": position_id,
            "exit_reason": exit_reason,
            "created_at": now,
            "updated_at": now,
        }
        order.update(self._d0_xgb_router_metadata_for_position(position))

        order_id = await asyncio.to_thread(self._insert_order, order)
        if order_id is None:
            return None
        order["id"] = order_id

        if self.mode == "dry":
            order["status"] = OrderState.FILLED.value
            await asyncio.to_thread(self._update_order_status, order_id, OrderState.FILLED)
            await asyncio.to_thread(
                self._insert_fill,
                order_id,
                shares_to_sell,
                rounded_price,
                shares_to_sell,
            )
            if self.position_manager is not None:
                await asyncio.to_thread(
                    self.position_manager.apply_exit_fill,
                    order_id,
                    position_id,
                    shares_to_sell,
                    rounded_price,
                    exit_reason,
                )
            return order

        if wait_for_post:
            await self._place_live_exit_order(order)
        else:
            task = asyncio.ensure_future(self._place_live_exit_order(order))
            task.add_done_callback(
                lambda t: (
                    t.result()
                    if not t.cancelled() and t.exception() is None
                    else log.error("Live exit order task failed: %s", t.exception())
                    if t.exception()
                    else None
                )
            )
        return order

    def _get_active_exit_order(self, source_position_id: int) -> dict | None:
        """Return an active SELL order for a position if one already exists."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            table_columns = {
                row["name"] if hasattr(row, "keys") and "name" in row.keys() else row[1]
                for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()
            }
            optional_selects = [
                column if column in table_columns else f"NULL AS {column}"
                for column in ("clob_order_id", "order_hash", "posted_price", "posted_shares")
            ]
            if self.mode == "live":
                if "clob_order_id" not in table_columns:
                    return None
                status_filter = (
                    "status IN ('acked', 'partial') "
                    "AND NULLIF(TRIM(COALESCE(clob_order_id, '')), '') IS NOT NULL"
                )
            else:
                status_filter = "status IN ('new', 'sent', 'acked', 'partial')"
            row = conn.execute(
                f"""SELECT id, status, price, shares, exit_reason,
                          {", ".join(optional_selects)}
                FROM v2_orders
                WHERE source_position_id = ? AND mode = ?
                  AND order_action = 'SELL'
                  AND {status_filter}
                ORDER BY id DESC LIMIT 1""",
                [source_position_id, self.mode],
            ).fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "status": row[1],
                "price": row[2],
                "shares": row[3],
                "mode": self.mode,
                "order_action": "SELL",
                "source_position_id": source_position_id,
                "exit_reason": row[4],
                "clob_order_id": row[5],
                "order_hash": row[6],
                "posted_price": row[7],
                "posted_shares": row[8],
            }
        except Exception:
            log.exception("Failed to look up active exit order for position %d", source_position_id)
            return None
        finally:
            if conn:
                conn.close()

    def _insert_order(self, order: dict) -> int | None:
        """Insert order into v2_orders. Returns order ID.

        Uses INSERT OR IGNORE to handle TOCTOU dedup race — if concurrent
        coroutine already inserted same (city, date, bucket, side, mode),
        the UNIQUE partial index blocks the duplicate atomically.
        """
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")

            # Rejected orders bypass dedup constraint (no conflict possible)
            insert_verb = "INSERT" if order["status"] == "rejected" else "INSERT OR IGNORE"

            cur = conn.execute(
                f"""{insert_verb} INTO v2_orders
                (ts, signal_id, parent_order_id, root_signal_id, model_variant,
                 city, market_date, bucket, side, price, size_usd,
                 shares, edge, signal_source, status, condition_id, clob_token_id,
                 lead_hours, local_hour, hours_to_peak, mode, order_action,
                 source_position_id, exit_reason, reject_reason, execution_algo, latency_ms,
                 attempt_started_at, repost_count, execution_stage, terminal_reason,
                 model_prob, observed_max_source, observed_max_age_min,
                 wallet_pattern_label, wallet_pattern_reasons,
                 wallet_pattern_sample_count, wallet_pattern_pf,
                 d0_xgb_strategy_label, d0_xgb_strategy_reasons,
                 d0_xgb_size_multiplier, d0_xgb_max_position_usd,
                 d0_xgb_router_version, d0_xgb_pre_router_size_usd,
                 d0_xgb_post_router_size_usd,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    order["created_at"],
                    order["signal_id"],
                    order.get("parent_order_id"),
                    order.get("root_signal_id") or order.get("signal_id"),
                    order.get("model_variant") or order.get("variant"),
                    order["city"],
                    order["market_date"],
                    order["bucket"],
                    order["side"],
                    order["price"],
                    order["size_usd"],
                    order["shares"],
                    order["edge"],
                    order["signal_source"],
                    order["status"],
                    order["condition_id"],
                    order["clob_token_id"],
                    order["lead_hours"],
                    order["local_hour"],
                    order["hours_to_peak"],
                    order["mode"],
                    order.get("order_action", "BUY"),
                    order.get("source_position_id"),
                    order.get("exit_reason"),
                    order.get("reject_reason"),
                    order.get("execution_algo"),
                    order.get("latency_ms"),
                    order.get("attempt_started_at"),
                    order.get("repost_count", 0),
                    order.get("execution_stage"),
                    order.get("terminal_reason"),
                    order.get("model_prob"),
                    order.get("observed_max_source"),
                    order.get("observed_max_age_min"),
                    order.get("wallet_pattern_label"),
                    order.get("wallet_pattern_reasons"),
                    order.get("wallet_pattern_sample_count"),
                    order.get("wallet_pattern_pf"),
                    order.get("d0_xgb_strategy_label"),
                    order.get("d0_xgb_strategy_reasons"),
                    order.get("d0_xgb_size_multiplier"),
                    order.get("d0_xgb_max_position_usd"),
                    order.get("d0_xgb_router_version"),
                    order.get("d0_xgb_pre_router_size_usd"),
                    order.get("d0_xgb_post_router_size_usd"),
                    order["created_at"],
                    order["updated_at"],
                ],
            )
            conn.commit()
            if cur.rowcount == 0:
                log.debug(
                    "Dedup constraint blocked duplicate: %s %s %s %s",
                    order["city"],
                    order["market_date"],
                    order["bucket"],
                    order["side"],
                )
                return None
            return cur.lastrowid
        except Exception:
            log.exception("Failed to insert order")
            return None
        finally:
            if conn:
                conn.close()

    async def _simulate_dry_fill(self, order: dict):
        """Simulate full lifecycle for dry mode: NEW → SENT → ACKED → FILLED.

        Runs algo selection and logs which algo + target price would be used
        in live mode, so dry-run data matches live behavior.
        """
        from v2.execution import select_algo

        order_id = order["id"]

        # Compute book slippage for algo routing (#41)
        bid = order.get("bid", 0)
        ask = order.get("ask", 0)
        target_price = order.get("price", 0)
        book_slippage = None
        if ask > 0 and target_price > 0:
            book_slippage = (ask - target_price) / target_price

        # Select execution algo — slippage-first, then edge
        algo = select_algo(order, book_slippage=book_slippage)

        if algo is None:
            # Slippage too high (>10%) — skip this trade
            reason = f"slippage_too_high: {(book_slippage or 0) * 100:.1f}%"
            log.info(
                "Dry order skipped (slippage %.1f%%): %s %s %s",
                (book_slippage or 0) * 100,
                order["city"],
                order["bucket"],
                order["side"],
            )
            order["status"] = OrderState.REJECTED.value
            await asyncio.to_thread(self._mark_order_rejected, order_id, reason)
            return

        # Run algo in dry mode (exchange=None → no CLOB call, just compute price)
        book_depth = order.get("book_depth", 0)
        exec_result = await algo.execute(
            exchange=None,
            order=order,
            bid=bid,
            ask=ask,
            book_depth=book_depth,
        )

        # Check if algo skipped (e.g., PassiveLimit queue too deep)
        if exec_result.get("skipped"):
            skip_reason = exec_result.get("skip_reason", "algo_skip")
            log.info(
                "Dry order skipped by algo: %s %s %s — %s",
                order["city"],
                order["bucket"],
                algo.name,
                skip_reason,
            )
            order["status"] = OrderState.REJECTED.value
            await asyncio.to_thread(
                self._mark_order_rejected, order_id, f"algo_skip: {skip_reason}"
            )
            return

        # Use algo's target price for the fill
        signal_price = order["price"]  # original signal price (before algo override)
        target_price = exec_result.get("target_price", signal_price)

        # Walk the book to simulate realistic fill price (#31b)
        # Try in-memory book first (from WebSocket L2), fall back to REST /book
        from v2.execution import walk_book

        token_id = order.get("clob_token_id", "")
        book = self.books.get(token_id)

        # Fallback: fetch book via REST if WS has no data for this token
        # (most weather tokens have empty books — WS only sends data for active ones)
        # M3: Use asyncio.to_thread to avoid blocking event loop
        if not book and token_id and self.mode == "dry":
            try:
                import httpx

                resp = await asyncio.to_thread(
                    httpx.get,
                    "https://clob.polymarket.com/book",
                    params={"token_id": token_id},
                    timeout=5,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    bid_book = {
                        float(b["price"]): float(b["size"])
                        for b in data.get("bids", [])
                        if b.get("price") and b.get("size")
                    }
                    ask_book = {
                        float(a["price"]): float(a["size"])
                        for a in data.get("asks", [])
                        if a.get("price") and a.get("size")
                    }
                    if ask_book or bid_book:
                        book = {"bids": bid_book, "asks": ask_book}
                        log.debug(
                            "REST book fallback for %s: %d asks, %d bids",
                            token_id[:16],
                            len(ask_book),
                            len(bid_book),
                        )
            except Exception:
                log.debug("REST book fetch failed for %s", token_id[:16])

        # Walk book to find real ask price
        simulated_price = None
        if book:
            ask_levels = book.get("asks", {})
            simulated_price = walk_book(ask_levels, order["size_usd"], side="BUY")

        # Limit-first execution (#75): all orders simulate as limit orders.
        # Side-specific slippage tolerance: YES absorbs more (lotto payoff), NO is tight.
        # If ask is within tolerance: fill at ask (realistic — we'd post limit and get crossed)
        # If ask is beyond tolerance: fill at signal price (we'd post limit and wait)
        side = order.get("side", "YES")
        slip_tolerance = v2cfg.YES_SLIP_TOLERANCE if side == "YES" else v2cfg.NO_SLIP_TOLERANCE

        if simulated_price is not None and signal_price > 0:
            slippage_pct = (simulated_price - signal_price) / signal_price

            if slippage_pct > slip_tolerance:
                # Ask beyond tolerance — simulate limit fill at max acceptable price
                max_price = signal_price * (1 + slip_tolerance)
                fill_price = round(max_price, 2)  # round to cent (tick size)
                log.info(
                    "Limit fill (slip %.1f%% > %s %.0f%%): %s %s %s signal=%.3f ask=%.3f → fill at %.3f",
                    slippage_pct * 100,
                    side,
                    slip_tolerance * 100,
                    order["city"],
                    order["bucket"],
                    side,
                    signal_price,
                    simulated_price,
                    fill_price,
                )
            elif slippage_pct <= 0:
                # Ask is at or below signal — fill at signal (best case)
                fill_price = signal_price
            else:
                # Ask within tolerance — fill at ask (realistic)
                fill_price = simulated_price
                log.debug(
                    "Fill at ask (slip %.1f%% ≤ %s %.0f%%): %s %s %s signal=%.3f fill=%.3f",
                    slippage_pct * 100,
                    side,
                    slip_tolerance * 100,
                    order["city"],
                    order["bucket"],
                    side,
                    signal_price,
                    simulated_price,
                )
        else:
            fill_price = target_price
            if not book:
                log.debug(
                    "No book data for %s — dry fill at target price %.3f",
                    token_id,
                    target_price,
                )

        # Track both prices for analysis
        order["simulated_fill_price"] = simulated_price  # what ask actually was
        order["price"] = fill_price  # what we'd actually pay (target if limit, ask if aggressive)
        order["shares"] = order["size_usd"] / fill_price if fill_price > 0 else 0

        # NEW → SENT → ACKED → FILLED
        transition(OrderState.NEW, OrderState.SENT)
        transition(OrderState.SENT, OrderState.ACKED)
        transition(OrderState.ACKED, OrderState.FILLED)

        order["status"] = OrderState.FILLED.value
        order["algo"] = algo.name
        await asyncio.to_thread(self._update_order_status, order_id, OrderState.FILLED)
        await asyncio.to_thread(self._update_simulated_fill_price, order_id, simulated_price)

        # Record simulated fill at book-walked price
        await asyncio.to_thread(self._insert_fill, order_id, order["shares"], fill_price)

        # Create position from filled order (uses updated price/shares)
        if self.position_manager:
            await asyncio.to_thread(self.position_manager.create_position, order)

        log.debug(
            "Dry order filled: %s %s %s %s $%.0f algo=%s @ %.3f (sim=%.3f)",
            order["city"],
            order["market_date"],
            order["bucket"],
            order["side"],
            order["size_usd"],
            algo.name,
            fill_price,
            simulated_price or 0,
        )

    async def _place_live_order(self, order: dict):
        """Place a real order via execution algo + Exchange adapter."""
        from v2.execution import select_algo

        if not self._live_order_placement_enabled():
            log.warning(
                "Live order task blocked by placement gate: order=%s %s %s",
                order.get("id"),
                order.get("city", ""),
                order.get("bucket", ""),
            )
            await asyncio.to_thread(
                self._mark_order_rejected,
                order["id"],
                v2cfg.V2_LIVE_ORDER_PLACEMENT_REJECT_REASON,
            )
            order["status"] = OrderState.REJECTED.value
            return

        if self.exchange is None:
            log.error("Live mode but no Exchange adapter — order %d rejected", order["id"])
            await asyncio.to_thread(self._mark_order_rejected, order["id"], "no_exchange_adapter")
            order["status"] = OrderState.REJECTED.value
            return

        # NEW → SENT
        transition(OrderState.NEW, OrderState.SENT)
        await asyncio.to_thread(self._update_order_status, order["id"], OrderState.SENT)
        order["status"] = OrderState.SENT.value

        is_single_order_algo = False  # set inside try after algo selection
        try:
            bid = order.get("bid", 0)
            ask = order.get("ask", 0)
            target_price = order.get("price", 0)
            book_slippage = (
                (ask - target_price) / target_price if ask > 0 and target_price > 0 else None
            )

            algo = select_algo(order, book_slippage=book_slippage)
            if algo is None:
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                reason = f"slippage_too_high: {(book_slippage or 0) * 100:.1f}%"
                await asyncio.to_thread(self._mark_order_rejected, order["id"], reason)
                log.warning(
                    "Live order skipped (slippage %.1f%%): %s %s",
                    (book_slippage or 0) * 100,
                    order["city"],
                    order["bucket"],
                )
                return

            book_depth = order.get("book_depth", 0)

            # Story 9/U12: the live OMS owns the CLOB call directly for single-order
            # algos so we can persist recovery identity between create and post
            # with no retry-with-fresh-salt ambiguity.
            #
            # Flow: algo.execute(exchange=None) computes target_price without
            # making a CLOB call → OMS does create → persist pre-post identity →
            # post (single attempt). If post fails after a successful persist, the
            # order stays in 'sent' for restart reconciliation. If the persist
            # itself fails, fail closed locally rather than risking an
            # unrecoverable live order.
            #
            # Multi-step algos (IcebergOrder, LimitWithEscalation) fall back to
            # the wrapper path via algo.execute(exchange=self.exchange) — hash
            # tracking is out of scope for those (Story 9 note).
            # Both default PassiveLimit and YES lotto override (Task 4) are single-order algos.
            # Tuple must be kept in sync with PassiveLimit name overrides defined in v2/execution.py
            # (e.g., YES_LOTTO_PASSIVE_ALGO_NAME). Drift is caught by the regression test in
            # tests/test_execution_yes_lotto.py::test_yes_lotto_name_in_oms_single_order_tuple.
            is_single_order_algo = algo.name in (
                "passive_limit",
                "passive_limit_yes_lotto",
                "d1_yes_lotto_limit_escalation",
                "passive_no_empty_book",
                v2cfg.V2_D0_XGB_ALGO_NAME,
            )

            if is_single_order_algo:
                # Step 1: algo computes target price (no CLOB call)
                exec_result = await algo.execute(
                    exchange=None,
                    order=order,
                    bid=bid,
                    ask=ask,
                    book_depth=book_depth,
                )
                if exec_result.get("skipped"):
                    skip_reason = exec_result.get("skip_reason", "algo_skip")
                    transition(OrderState.SENT, OrderState.REJECTED)
                    order["status"] = OrderState.REJECTED.value
                    await asyncio.to_thread(
                        self._mark_order_rejected, order["id"], f"algo_skip: {skip_reason}"
                    )
                    log.warning(
                        "Live order skipped (%s): %s %s",
                        skip_reason,
                        order["city"],
                        order["bucket"],
                    )
                    return
                algo_price = exec_result.get("target_price", target_price)

                # Step 2: create signed order
                created = await asyncio.to_thread(
                    self.exchange.create_signed_order,
                    order.get("clob_token_id"),
                    order.get("side"),
                    algo_price,
                    order["size_usd"],
                    condition_id=order.get("condition_id"),
                )
                if created is None:
                    transition(OrderState.SENT, OrderState.REJECTED)
                    order["status"] = OrderState.REJECTED.value
                    await asyncio.to_thread(
                        self._mark_order_rejected, order["id"], "create_signed_order_failed"
                    )
                    log.warning("Live order create failed: %s %s", order["city"], order["bucket"])
                    return

                if not created.get("order_hash"):
                    transition(OrderState.SENT, OrderState.REJECTED)
                    order["status"] = OrderState.REJECTED.value
                    await asyncio.to_thread(
                        self._mark_order_rejected, order["id"], "missing_order_hash"
                    )
                    log.error(
                        "Live order rejected before post: missing order_hash for %s %s",
                        order["city"],
                        order["bucket"],
                    )
                    return

                # Step 3: persist pre-post identity before the first post.
                persisted_identity = await asyncio.to_thread(
                    self._persist_pre_post_order_identity,
                    order["id"],
                    created["order_hash"],
                    created["rounded_price"],
                    created["shares"],
                )
                if not persisted_identity:
                    transition(OrderState.SENT, OrderState.REJECTED)
                    order["status"] = OrderState.REJECTED.value
                    await asyncio.to_thread(
                        self._mark_order_rejected, order["id"], "persist_identity_failed"
                    )
                    log.error(
                        "Live order rejected before post: failed to persist pre-post identity for %s %s",
                        order["city"],
                        order["bucket"],
                    )
                    return

                order["order_hash"] = created["order_hash"]
                order["posted_price"] = created["rounded_price"]
                order["posted_shares"] = created["shares"]

                # Step 4: post (single attempt — no retry with fresh salt)
                clob_response = await self.exchange.post_signed_order(
                    created["signed_order"],
                    side=order.get("side", ""),
                    token_id=order.get("clob_token_id", ""),
                    price=created["rounded_price"],
                    size=order["size_usd"],
                )
            else:
                # Multi-step algo: use wrapper path (no hash tracking)
                exec_result = await algo.execute(
                    exchange=self.exchange,
                    order=order,
                    bid=bid,
                    ask=ask,
                    book_depth=book_depth,
                )
                # Pre-exchange skip (e.g., empty book) — propagates skip_reason
                if exec_result.get("skipped"):
                    skip_reason = exec_result.get("skip_reason", "algo_skip")
                    transition(OrderState.SENT, OrderState.REJECTED)
                    order["status"] = OrderState.REJECTED.value
                    await asyncio.to_thread(
                        self._mark_order_rejected, order["id"], f"algo_skip: {skip_reason}"
                    )
                    log.warning(
                        "Live order skipped (%s): %s %s algo=%s",
                        skip_reason,
                        order["city"],
                        order["bucket"],
                        algo.name,
                    )
                    return
                clob_response = exec_result.get("clob_response")
                # M8: IcebergOrder partial success
                responses = exec_result.get("clob_responses", [])
                first_success = next((r for r in responses if r and r.get("orderID")), None)
                if not clob_response and first_success:
                    clob_response = first_success

            if clob_response and clob_response.get("orderID"):
                # SENT → ACKED
                transition(OrderState.SENT, OrderState.ACKED)
                order["clob_order_id"] = clob_response["orderID"]
                order["status"] = OrderState.ACKED.value
                persisted_algo = order.get("execution_algo") or algo.name
                order["algo"] = persisted_algo
                await asyncio.to_thread(
                    self._update_order_acked,
                    order["id"],
                    clob_response["orderID"],
                    persisted_algo,
                )
                log.info(
                    "Live order ACKED: %s %s %s %s $%.0f algo=%s → %s",
                    order["city"],
                    order["market_date"],
                    order["bucket"],
                    order["side"],
                    order["size_usd"],
                    persisted_algo,
                    clob_response["orderID"],
                )
                # Story 9: validate order_hash == CLOB orderID on single-order path.
                if is_single_order_algo and order.get("order_hash"):
                    self._validate_order_hash(
                        order["order_hash"], clob_response["orderID"], order["id"]
                    )
            elif clob_response and clob_response.get("rejected"):
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                reason = str(clob_response.get("reject_reason") or "clob_terminal_reject")
                await asyncio.to_thread(self._mark_order_rejected, order["id"], reason)
                log.warning(
                    "Live order terminal CLOB reject: order=%s reason=%s status=%s",
                    order["id"],
                    reason,
                    clob_response.get("status_code"),
                )
            elif is_single_order_algo and order.get("order_hash"):
                # Story 9: post failed or returned no response, but order_hash
                # is persisted. Leave row in 'sent' so startup reconciliation
                # can query CLOB by hash — the post may have landed despite
                # the timeout/error. Reconciliation handles fill recovery or
                # stale cancel after confirming CLOB state.
                log.warning(
                    "Live order post unclear (hash=%s): %s %s — leaving sent for reconciliation",
                    order.get("order_hash", "?")[:16],
                    order["city"],
                    order["bucket"],
                )
            else:
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                await asyncio.to_thread(self._mark_order_rejected, order["id"], "clob_no_response")
                log.warning("Live order rejected: algo=%s resp=%s", algo.name, clob_response)

        except Exception:
            if is_single_order_algo and order.get("order_hash"):
                # Story 9: exception after hash persisted — leave sent for reconciliation.
                log.exception(
                    "Live order %d failed after hash persist (hash=%s) — leaving sent",
                    order["id"],
                    order.get("order_hash", "?")[:16],
                )
            else:
                log.exception("Failed to place live order %d", order["id"])
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                await asyncio.to_thread(
                    self._mark_order_rejected, order["id"], "place_order_exception"
                )

    async def _place_live_exit_order(self, order: dict):
        """Place a tracked SELL order for a live position exit."""
        if not self._live_order_placement_enabled():
            log.warning(
                "Live exit order task blocked by placement gate: order=%s pos=%s %s",
                order.get("id"),
                order.get("source_position_id"),
                order.get("bucket", ""),
            )
            await asyncio.to_thread(
                self._mark_order_rejected,
                order["id"],
                v2cfg.V2_LIVE_ORDER_PLACEMENT_REJECT_REASON,
            )
            order["status"] = OrderState.REJECTED.value
            return

        if self.exchange is None:
            log.error("Live exit but no Exchange adapter — order %d rejected", order["id"])
            await asyncio.to_thread(self._mark_order_rejected, order["id"], "no_exchange_adapter")
            order["status"] = OrderState.REJECTED.value
            return

        transition(OrderState.NEW, OrderState.SENT)
        await asyncio.to_thread(self._update_order_status, order["id"], OrderState.SENT)
        order["status"] = OrderState.SENT.value

        try:
            created = await asyncio.to_thread(
                self.exchange.create_signed_order,
                order.get("clob_token_id"),
                "SELL",
                order.get("price", 0),
                order["size_usd"],
                condition_id=order.get("condition_id"),
            )
            if created is None:
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                await asyncio.to_thread(
                    self._mark_order_rejected, order["id"], "create_signed_order_failed"
                )
                log.warning(
                    "Live exit order create failed: pos=%s %s %s",
                    order.get("source_position_id"),
                    order.get("city", ""),
                    order.get("bucket", ""),
                )
                return

            if not created.get("order_hash"):
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                await asyncio.to_thread(
                    self._mark_order_rejected, order["id"], "missing_order_hash"
                )
                log.error(
                    "Live exit order rejected before post: missing order_hash for pos=%s",
                    order.get("source_position_id"),
                )
                return

            persisted_identity = await asyncio.to_thread(
                self._persist_pre_post_order_identity,
                order["id"],
                created["order_hash"],
                created["rounded_price"],
                created["shares"],
            )
            if not persisted_identity:
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                await asyncio.to_thread(
                    self._mark_order_rejected, order["id"], "persist_identity_failed"
                )
                log.error(
                    "Live exit order rejected before post: failed to persist identity for pos=%s",
                    order.get("source_position_id"),
                )
                return

            order["order_hash"] = created["order_hash"]
            order["posted_price"] = created["rounded_price"]
            order["posted_shares"] = created["shares"]

            clob_response = await self.exchange.post_signed_order(
                created["signed_order"],
                side="SELL",
                token_id=order.get("clob_token_id", ""),
                price=created["rounded_price"],
                size=order["size_usd"],
            )
            if clob_response and clob_response.get("orderID"):
                transition(OrderState.SENT, OrderState.ACKED)
                order["clob_order_id"] = clob_response["orderID"]
                order["status"] = OrderState.ACKED.value
                await asyncio.to_thread(
                    self._update_order_acked,
                    order["id"],
                    clob_response["orderID"],
                )
                log.info(
                    "Live exit order ACKED: pos=%s %s %s %s $%.2f → %s",
                    order.get("source_position_id"),
                    order.get("city", ""),
                    order.get("bucket", ""),
                    order.get("side", ""),
                    order["size_usd"],
                    clob_response["orderID"],
                )
                if order.get("order_hash"):
                    self._validate_order_hash(
                        order["order_hash"], clob_response["orderID"], order["id"]
                    )
            elif clob_response and clob_response.get("rejected"):
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                reason = str(clob_response.get("reject_reason") or "clob_terminal_reject")
                await asyncio.to_thread(self._mark_order_rejected, order["id"], reason)
                log.warning(
                    "Live exit order terminal CLOB reject: order=%s pos=%s reason=%s status=%s",
                    order["id"],
                    order.get("source_position_id"),
                    reason,
                    clob_response.get("status_code"),
                )
            elif order.get("order_hash"):
                log.warning(
                    "Live exit order post unclear (hash=%s): pos=%s %s — leaving sent for reconciliation",
                    order.get("order_hash", "?")[:16],
                    order.get("source_position_id"),
                    order.get("bucket", ""),
                )
            else:
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                await asyncio.to_thread(self._mark_order_rejected, order["id"], "clob_no_response")
                log.warning(
                    "Live exit order rejected: pos=%s resp=%s",
                    order.get("source_position_id"),
                    clob_response,
                )
        except Exception:
            if order.get("order_hash"):
                log.exception(
                    "Live exit order %d failed after hash persist (hash=%s) — leaving sent",
                    order["id"],
                    order.get("order_hash", "?")[:16],
                )
            else:
                log.exception("Failed to place live exit order %d", order["id"])
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                await asyncio.to_thread(
                    self._mark_order_rejected, order["id"], "place_order_exception"
                )

    def _validate_order_hash(self, order_hash: str, clob_order_id: str, order_id: int):
        """Story 9: compare pre-computed hash against CLOB response orderID.

        If they match and recovery is still enabled, increment validated count.
        If they don't match, log ERROR and disable hash-based recovery permanently.
        Once disabled, no further validation logging occurs — the decision is final.
        """
        if not self._hash_recovery_enabled:
            # Already disabled by a prior mismatch. No further validation.
            return

        if order_hash == clob_order_id:
            self._hash_validated_count += 1
            if self._hash_validated_count <= v2cfg.HASH_VALIDATION_COUNT:
                log.info(
                    "Hash validation %d/%d PASS: order %d hash=%s == orderID",
                    self._hash_validated_count,
                    v2cfg.HASH_VALIDATION_COUNT,
                    order_id,
                    order_hash[:16],
                )
            if self._hash_validated_count == v2cfg.HASH_VALIDATION_COUNT:
                log.info(
                    "Hash validation COMPLETE: %d/%d orders matched. "
                    "Hash-based recovery is trusted for this process.",
                    self._hash_validated_count,
                    v2cfg.HASH_VALIDATION_COUNT,
                )
        else:
            self._hash_mismatch_count += 1
            self._hash_recovery_enabled = False
            persisted = set_bool(HASH_RECOVERY_DISABLED_KEY, True)
            log.error(
                "Hash validation MISMATCH: order %d hash=%s != orderID=%s. "
                "Hash-based recovery DISABLED for this process. "
                "(mismatches=%d, validated=%d)",
                order_id,
                order_hash,
                clob_order_id,
                self._hash_mismatch_count,
                self._hash_validated_count,
            )
            if not persisted:
                log.error(
                    "Hash validation MISMATCH: failed to persist disable flag; in-process disable still active"
                )

    @property
    def hash_recovery_enabled(self) -> bool:
        """Whether hash-based startup recovery is trusted.

        True if no mismatches observed. Chunk 4 reconciliation reads this.
        """
        return self._hash_recovery_enabled

    def _persist_pre_post_order_identity(
        self,
        order_id: int,
        order_hash: str | None,
        posted_price: float | None,
        posted_shares: float | None,
    ) -> bool:
        """Persist pre-post recovery fields before the first CLOB post."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """UPDATE v2_orders
                SET order_hash = ?, posted_price = ?, posted_shares = ?, updated_at = ?
                WHERE id = ?""",
                [
                    order_hash,
                    posted_price,
                    posted_shares,
                    datetime.now(timezone.utc).isoformat(),
                    order_id,
                ],
            )
            conn.commit()
            log.debug(
                "Persisted pre-post identity for order %d: hash=%s posted_price=%s posted_shares=%s",
                order_id,
                order_hash[:16] if order_hash else None,
                posted_price,
                posted_shares,
            )
            return True
        except Exception:
            log.exception(
                "Failed to persist pre-post identity for order %d",
                order_id,
            )
            return False
        finally:
            if conn:
                conn.close()

    def _update_order_hash(self, order_id: int, order_hash: str):
        """Best-effort persist order_hash before CLOB post (Story 9).

        Failures are logged but do not block placement — the hash is a
        recovery aid, not a hard requirement for order placement.
        """
        self._persist_pre_post_order_identity(order_id, order_hash, None, None)

    def _update_order_status(self, order_id: int, new_status: OrderState):
        """Update order status in DB. Fire-and-forget — swallows exceptions."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            terminal_reason = None
            if new_status == OrderState.FILLED:
                terminal_reason = v2cfg.V2_D1_YES_LOTTO_TERMINAL_FILLED
            elif new_status == OrderState.CANCELLED:
                terminal_reason = "cancelled"
            conn.execute(
                """UPDATE v2_orders
                   SET status = ?,
                       terminal_reason = COALESCE(terminal_reason, ?),
                       updated_at = ?
                   WHERE id = ?""",
                [
                    new_status.value,
                    terminal_reason,
                    datetime.now(timezone.utc).isoformat(),
                    order_id,
                ],
            )
            conn.commit()
        except Exception:
            log.exception("Failed to update order %d status to %s", order_id, new_status.value)
        finally:
            if conn:
                conn.close()

    def _mark_order_rejected(self, order_id: int, reason: str):
        """Update order to rejected with reason. Fire-and-forget."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                "UPDATE v2_orders SET status = 'rejected', reject_reason = ?, updated_at = ? WHERE id = ?",
                [reason, datetime.now(timezone.utc).isoformat(), order_id],
            )
            conn.commit()
        except Exception:
            log.exception("Failed to mark order %d rejected (reason=%s)", order_id, reason)
        finally:
            if conn:
                conn.close()

    def _mark_order_cancelled(self, order_id: int, reason: str) -> bool:
        """Mark order cancelled in DB. Returns True on success, False on failure.

        Unlike _update_order_status, this reports success/failure so callers
        can decide whether to proceed (H11: reprice needs to know).
        """
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """UPDATE v2_orders
                   SET status = 'cancelled',
                       terminal_reason = COALESCE(?, terminal_reason),
                       updated_at = ?
                   WHERE id = ?""",
                [reason, datetime.now(timezone.utc).isoformat(), order_id],
            )
            conn.commit()
            log.info("Marked order %d cancelled (reason=%s)", order_id, reason)
            return True
        except Exception:
            log.exception("Failed to mark order %d cancelled (reason=%s)", order_id, reason)
            return False
        finally:
            if conn:
                conn.close()

    def _mark_order_cancelled_if_no_new_fill(
        self,
        order_id: int,
        reason: str,
        *,
        baseline_cumulative: float,
    ) -> str:
        """Cancel an order only if no fill was recorded after the caller's baseline.

        Returns ``cancelled``, ``kept``, or ``error``.
        """
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT o.status,
                          COALESCE(
                              MAX(COALESCE(f.cumulative_filled, f.shares_filled, 0)),
                              0
                          ) AS recorded_cumulative
                   FROM v2_orders o
                   LEFT JOIN v2_fills f ON f.order_id = o.id
                   WHERE o.id = ?
                   GROUP BY o.id, o.status""",
                [order_id],
            ).fetchone()
            if row is None:
                conn.rollback()
                log.warning("Order %d not found for conditional cancel", order_id)
                return "error"

            status = str(row[0] or "")
            recorded_cumulative = float(row[1] or 0.0)
            if recorded_cumulative > float(baseline_cumulative or 0.0) + 1e-6:
                conn.rollback()
                log.warning(
                    "Keeping order %d open after cancel because recorded fills advanced "
                    "%.6f > %.6f",
                    order_id,
                    recorded_cumulative,
                    float(baseline_cumulative or 0.0),
                )
                return "kept"
            if status not in {
                OrderState.SENT.value,
                OrderState.ACKED.value,
                OrderState.PARTIAL.value,
            }:
                conn.rollback()
                log.warning(
                    "Keeping order %d unchanged after cancel because status is %s",
                    order_id,
                    status,
                )
                return "kept"

            conn.execute(
                """UPDATE v2_orders
                   SET status = 'cancelled',
                       terminal_reason = COALESCE(?, terminal_reason),
                       updated_at = ?
                   WHERE id = ?""",
                [reason, datetime.now(timezone.utc).isoformat(), order_id],
            )
            conn.commit()
            log.info("Marked order %d cancelled (reason=%s)", order_id, reason)
            return "cancelled"
        except Exception:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            log.exception(
                "Failed to conditionally mark order %d cancelled (reason=%s)", order_id, reason
            )
            return "error"
        finally:
            if conn:
                conn.close()

    def _record_d0_xgb_ghost_proof(
        self,
        order_id: int,
        order_hash: str,
        now_iso: str,
        min_spacing_s: float,
    ) -> int:
        """Record one D0 XGB hash-only absence proof if the row is still eligible."""

        def _parse_iso(value: str | None) -> datetime | None:
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed

        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT COALESCE(ghost_proof_count, 0), ghost_last_proof_at
                   FROM v2_orders
                   WHERE id = ?
                     AND mode = 'live'
                     AND execution_algo = ?
                     AND order_hash = ?
                     AND COALESCE(clob_order_id, '') = ''
                     AND status IN ('sent', 'acked', 'partial')""",
                [order_id, v2cfg.V2_D0_XGB_ALGO_NAME, order_hash],
            ).fetchone()
            if not row:
                conn.commit()
                return 0

            current_count = int(row[0] or 0)
            now_dt = _parse_iso(now_iso)
            last_dt = _parse_iso(row[1])
            if now_dt and last_dt and (now_dt - last_dt).total_seconds() < min_spacing_s:
                conn.commit()
                return current_count

            next_count = current_count + 1
            cur = conn.execute(
                """UPDATE v2_orders
                   SET ghost_proof_count = ?,
                       ghost_last_proof_at = ?,
                       updated_at = ?
                   WHERE id = ?
                     AND mode = 'live'
                     AND execution_algo = ?
                     AND order_hash = ?
                     AND COALESCE(clob_order_id, '') = ''
                     AND status IN ('sent', 'acked', 'partial')""",
                [
                    next_count,
                    now_iso,
                    now_iso,
                    order_id,
                    v2cfg.V2_D0_XGB_ALGO_NAME,
                    order_hash,
                ],
            )
            conn.commit()
            if cur.rowcount <= 0:
                return 0
            return next_count
        except Exception:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            log.exception("Failed to record D0 XGB ghost proof for order %d", order_id)
            return 0
        finally:
            if conn:
                conn.close()

    def _reset_d0_xgb_ghost_proof(self, order_id: int, order_hash: str) -> bool:
        """Reset D0 XGB absence proofs when a non-missing signal breaks consecutiveness."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            cur = conn.execute(
                """UPDATE v2_orders
                   SET ghost_proof_count = 0,
                       ghost_last_proof_at = NULL,
                       updated_at = ?
                   WHERE id = ?
                     AND mode = 'live'
                     AND execution_algo = ?
                     AND order_hash = ?
                     AND COALESCE(clob_order_id, '') = ''
                     AND status IN ('sent', 'acked', 'partial')""",
                [
                    datetime.now(timezone.utc).isoformat(),
                    order_id,
                    v2cfg.V2_D0_XGB_ALGO_NAME,
                    order_hash,
                ],
            )
            conn.commit()
            return cur.rowcount > 0
        except Exception:
            log.exception("Failed to reset D0 XGB ghost proof for order %d", order_id)
            return False
        finally:
            if conn:
                conn.close()

    def _attach_d0_xgb_clob_id_if_current(
        self,
        order_id: int,
        order_hash: str,
        clob_order_id: str,
    ) -> bool:
        """Attach a recovered CLOB id only if the D0 XGB hash-only row still matches."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            cur = conn.execute(
                """UPDATE v2_orders
                   SET status = CASE WHEN LOWER(status) = 'partial' THEN status ELSE ? END,
                       clob_order_id = ?,
                       execution_algo = ?,
                       ghost_proof_count = 0,
                       ghost_last_proof_at = NULL,
                       updated_at = ?
                   WHERE id = ?
                     AND mode = 'live'
                     AND execution_algo = ?
                     AND order_hash = ?
                     AND COALESCE(clob_order_id, '') = ''
                     AND status IN ('sent', 'acked', 'partial')""",
                [
                    OrderState.ACKED.value,
                    clob_order_id,
                    v2cfg.V2_D0_XGB_ALGO_NAME,
                    datetime.now(timezone.utc).isoformat(),
                    order_id,
                    v2cfg.V2_D0_XGB_ALGO_NAME,
                    order_hash,
                ],
            )
            conn.commit()
            if cur.rowcount > 0:
                log.info("Attached recovered CLOB id for D0 XGB order %d", order_id)
                return True
            return False
        except Exception:
            log.exception("Failed to attach recovered CLOB id for D0 XGB order %d", order_id)
            return False
        finally:
            if conn:
                conn.close()

    def _mark_d0_xgb_ghost_auto_terminalized(
        self,
        order_id: int,
        order_hash: str,
        required_proofs: int,
        reason: str,
    ) -> bool:
        """Cancel a D0 XGB hash ghost only if the row still matches the proof target."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            cur = conn.execute(
                """UPDATE v2_orders
                   SET status = 'cancelled',
                       terminal_reason = ?,
                       updated_at = ?
                   WHERE id = ?
                     AND mode = 'live'
                     AND execution_algo = ?
                     AND order_hash = ?
                     AND COALESCE(clob_order_id, '') = ''
                     AND status IN ('sent', 'acked', 'partial')
                     AND COALESCE(ghost_proof_count, 0) >= ?
                     AND NOT EXISTS (
                         SELECT 1
                         FROM v2_fills f
                         WHERE f.order_id = v2_orders.id
                           AND COALESCE(f.shares_filled, 0) > 0
                     )""",
                [
                    reason,
                    datetime.now(timezone.utc).isoformat(),
                    order_id,
                    v2cfg.V2_D0_XGB_ALGO_NAME,
                    order_hash,
                    required_proofs,
                ],
            )
            conn.commit()
            if cur.rowcount > 0:
                log.info("Marked D0 XGB ghost order %d cancelled (reason=%s)", order_id, reason)
                return True
            return False
        except Exception:
            log.exception("Failed to mark D0 XGB ghost order %d cancelled", order_id)
            return False
        finally:
            if conn:
                conn.close()

    def _update_simulated_fill_price(self, order_id: int, simulated_price: float | None):
        """Write simulated_fill_price to v2_orders (#31b)."""
        if simulated_price is None:
            return
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                "UPDATE v2_orders SET simulated_fill_price = ? WHERE id = ?",
                [simulated_price, order_id],
            )
            conn.commit()
        except Exception:
            log.exception("Failed to write simulated fill price for order %d", order_id)
        finally:
            if conn:
                conn.close()

    def _update_order_acked(
        self, order_id: int, clob_order_id: str, execution_algo: str | None = None
    ):
        """Update order with CLOB order ID and ACKED status."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """UPDATE v2_orders
                SET status = ?, clob_order_id = ?,
                    execution_algo = COALESCE(?, execution_algo), updated_at = ?
                WHERE id = ?""",
                [
                    OrderState.ACKED.value,
                    clob_order_id,
                    execution_algo,
                    datetime.now(timezone.utc).isoformat(),
                    order_id,
                ],
            )
            conn.commit()
        except Exception:
            log.exception("Failed to ACK order %d", order_id)
        finally:
            if conn:
                conn.close()

    def _revalidation_ttl_for_order(self, order: dict, default_ttl_s: int) -> int:
        """Return the age limit for an open live order during revalidation."""
        execution_algo = order.get("execution_algo")
        if execution_algo == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME:
            return v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_TTL_S
        if self._is_live_d1_yes_lotto_order(order):
            return v2cfg.V2_D1_YES_LOTTO_PASSIVE_TTL_S

        if self.mode == "live":
            from v2.execution import (
                PASSIVE_LIMIT_TIMEOUT_S,
                YES_LOTTO_PASSIVE_ALGO_NAME,
                YES_LOTTO_PASSIVE_TIMEOUT_S,
            )

            if execution_algo == YES_LOTTO_PASSIVE_ALGO_NAME:
                return YES_LOTTO_PASSIVE_TIMEOUT_S
            if execution_algo in (None, "", "passive_limit"):
                return PASSIVE_LIMIT_TIMEOUT_S

        return default_ttl_s

    def _revalidation_min_edge_for_order(self, order: dict, default_min_edge: float) -> float:
        """Return the live-policy edge floor for an open order."""
        if self.mode == "live" and str(order.get("side") or "").upper() == "NO":
            lead_hours = order.get("lead_hours")
            if v2cfg.is_d1_no_live_lead_hours(lead_hours):
                return v2cfg.V2_D1_NO_MIN_EDGE
            if v2cfg.is_d2_no_live_lead_hours(lead_hours):
                return v2cfg.V2_D2_NO_MIN_EDGE
        return default_min_edge

    def _is_live_d1_d2_no_order(self, order: dict) -> bool:
        if self.mode != "live" or str(order.get("side") or "").upper() != "NO":
            return False
        lead_hours = order.get("lead_hours")
        return v2cfg.is_d1_no_live_lead_hours(lead_hours) or v2cfg.is_d2_no_live_lead_hours(
            lead_hours
        )

    def _is_live_d1_yes_lotto_order(self, order: dict) -> bool:
        """Return True for live D1 YES lotto open orders."""
        if self.mode != "live" or str(order.get("side") or "").upper() != "YES":
            return False
        try:
            price = float(order.get("price"))
        except (TypeError, ValueError):
            return False
        if not (price > 0.0 and price < v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE):
            return False
        if not v2cfg.is_d1_yes_lotto_live_lead_hours(order.get("lead_hours")):
            return False
        return order.get("execution_algo") in (
            "passive_limit_yes_lotto",
            "d1_yes_lotto_limit_escalation",
        )

    def _is_live_d0_xgb_order(self, order: dict) -> bool:
        """Return True for live D0 XGB running-max orders."""
        return self.mode == "live" and order.get("execution_algo") == v2cfg.V2_D0_XGB_ALGO_NAME

    def _d0_xgb_signal_matches_current_local_date(self, signal: dict) -> bool:
        """D0 signals may only place against the current city-local market date."""
        try:
            from zoneinfo import ZoneInfo

            import config as app_cfg

            city_cfg = app_cfg.CITIES.get(str(signal.get("city") or ""), {})
            tz = ZoneInfo(city_cfg.get("tz", "UTC"))
            local_today = datetime.now(timezone.utc).astimezone(tz).date().isoformat()
            return str(signal.get("market_date") or "") == local_today
        except Exception:
            return False

    def _d0_xgb_order_matches_current_local_date(self, order: dict) -> bool:
        """D0 orders may only revalidate against the same city-local market date."""
        try:
            from zoneinfo import ZoneInfo

            import config as app_cfg

            city_cfg = app_cfg.CITIES.get(str(order.get("city") or ""), {})
            tz = ZoneInfo(city_cfg.get("tz", "UTC"))
            local_today = datetime.now(timezone.utc).astimezone(tz).date().isoformat()
            return str(order.get("market_date") or "") == local_today
        except Exception:
            return False

    def _build_d0_xgb_replacement_signal(
        self,
        *,
        order: dict,
        current_edge: float,
        model_prob: float | None,
        next_price: float,
        remaining_usd: float,
        execution_stage: str,
    ) -> dict:
        """Build a D0 XGB replacement signal that uses the existing OMS reprice path."""
        observed_max_source = order.get("observed_max_source")
        observed_max_age_min = order.get("observed_max_age_min")
        replacement = {
            "signal_id": order.get("signal_id"),
            "parent_order_id": order.get("id"),
            "root_signal_id": order.get("root_signal_id")
            or order.get("signal_id")
            or order.get("id"),
            "model_variant": order.get("model_variant") or order.get("variant") or "xgb_base",
            "city": order["city"],
            "market_date": order["market_date"],
            "bucket": order["bucket"],
            "side": str(order["side"]).upper(),
            "price": float(next_price),
            "size_usd": round(float(remaining_usd), 2),
            "edge": float(current_edge),
            "signal_source": "xgb",
            "variant": order.get("model_variant") or order.get("variant") or "xgb_base",
            "lead_hours": order.get("lead_hours"),
            "local_hour": order.get("local_hour"),
            "hours_to_peak": order.get("hours_to_peak"),
            "order_action": "BUY",
            "condition_id": order.get("condition_id"),
            "clob_token_id": order.get("clob_token_id"),
            "observed_max_source": observed_max_source,
            "observed_max_age_min": observed_max_age_min,
            "_execution_algo_hint": v2cfg.V2_D0_XGB_ALGO_NAME,
            "_attempt_started_at": order.get("attempt_started_at") or order.get("created_at"),
            "_repost_count": int(order.get("repost_count") or 0) + 1,
            "_execution_stage": execution_stage,
            "_reprice_cancel_clob_id": order.get("clob_order_id"),
            "_reprice_cancel_db_id": order.get("id"),
        }
        replacement.update(_d0_xgb_router_metadata(order))
        if model_prob is not None and math.isfinite(float(model_prob)):
            replacement["model_prob"] = float(model_prob)
        return replacement

    def _build_d1_yes_lotto_replacement_signal(
        self,
        *,
        order: dict,
        current_edge: float,
        model_prob: float | None,
        next_price: float,
        remaining_usd: float,
        execution_stage: str,
    ) -> dict:
        """Build a replacement signal that uses the existing OMS reprice path."""
        replacement = {
            "city": order["city"],
            "market_date": order["market_date"],
            "bucket": order["bucket"],
            "side": "YES",
            "price": float(next_price),
            "size_usd": round(float(remaining_usd), 2),
            "edge": float(current_edge),
            "signal_source": str(order.get("signal_source") or "ols"),
            "lead_hours": order.get("lead_hours"),
            "order_action": "BUY",
            "condition_id": order.get("condition_id"),
            "clob_token_id": order.get("clob_token_id"),
            "_execution_algo_hint": "d1_yes_lotto_limit_escalation",
            "_attempt_started_at": order.get("attempt_started_at") or order.get("created_at"),
            "_repost_count": int(order.get("repost_count") or 0) + 1,
            "_execution_stage": execution_stage,
            "_reprice_cancel_clob_id": order.get("clob_order_id"),
            "_reprice_cancel_db_id": order.get("id"),
        }
        if model_prob is not None and math.isfinite(float(model_prob)):
            replacement["model_prob"] = float(model_prob)
        return replacement

    def _insert_fill(
        self,
        order_id: int,
        shares: float,
        price: float,
        cumulative_filled: float | None = None,
    ) -> bool:
        """Record a fill event in v2_fills."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled)
                VALUES (?, ?, ?, ?, ?)""",
                [
                    order_id,
                    datetime.now(timezone.utc).isoformat(),
                    shares,
                    price,
                    shares if cumulative_filled is None else cumulative_filled,
                ],
            )
            conn.commit()
            return True
        except Exception:
            log.exception("Failed to insert fill for order %d", order_id)
            return False
        finally:
            if conn:
                conn.close()

    def _apply_exit_fill_and_record(
        self,
        order_id: int,
        position_id: int,
        shares_filled: float,
        fill_price: float,
        cumulative_filled: float,
        exit_reason: str,
        target_status: OrderState,
    ) -> dict | None:
        """Atomically apply a tracked SELL fill, record it, and update order status."""
        from v2.position_manager import apply_tracked_exit_fill_atomic

        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            return apply_tracked_exit_fill_atomic(
                conn,
                order_id=order_id,
                position_id=position_id,
                shares_filled=shares_filled,
                fill_price=fill_price,
                cumulative_filled=cumulative_filled,
                exit_reason=exit_reason,
                target_status=target_status.value,
                mode=self.mode,
            )
        except Exception:
            log.exception("Exit fill atomic helper failed for order %d", order_id)
            return None
        finally:
            if conn:
                conn.close()

    def _get_recorded_cumulative_fill(self, order_id: int) -> float:
        """Return the latest cumulative matched shares recorded for an order."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute(
                "SELECT COALESCE(MAX(cumulative_filled), 0) FROM v2_fills WHERE order_id = ?",
                [order_id],
            ).fetchone()
            return float((row[0] if row else 0) or 0)
        except Exception:
            log.exception("Failed to load cumulative fills for order %d", order_id)
            return 0.0
        finally:
            if conn:
                conn.close()

    def _get_position_for_order(self, order_id: int) -> int | None:
        """Return the position ID for a given order, or None."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute(
                "SELECT id FROM v2_positions WHERE order_id = ? AND mode = 'live' AND status = 'open'",
                [order_id],
            ).fetchone()
            return row[0] if row else None
        except Exception:
            log.exception("Failed to find position for order %d", order_id)
            return None
        finally:
            if conn:
                conn.close()

    # ── C1: Async Fill Monitor ────────────────────────────────────

    async def fill_monitor_loop(self, poll_interval_s: int = 15):
        """Poll ACKED/PARTIAL orders on CLOB, detect fills, create positions.

        C1 fix: Without this, live orders stay ACKED forever — no positions
        created, no P&L tracked. This loop runs as a background task in main.py.
        """
        if self.mode != "live" or self.exchange is None:
            log.info("Fill monitor: skipped (mode=%s)", self.mode)
            return

        log.info("Fill monitor: started (poll every %ds)", poll_interval_s)

        while True:
            try:
                await self._poll_live_fills()
            except Exception:
                log.exception("Fill monitor: poll failed (retrying next cycle)")
            await asyncio.sleep(poll_interval_s)

    async def _poll_live_fills(self):
        """Check all ACKED/PARTIAL orders for fills via CLOB API."""
        open_order_ids: set[str] | None = None
        open_order_snapshot_loaded = False

        async def _load_open_order_ids() -> set[str] | None:
            nonlocal open_order_ids, open_order_snapshot_loaded

            if open_order_snapshot_loaded:
                return open_order_ids

            open_order_snapshot_loaded = True
            open_orders = await self.exchange.get_open_orders() if self.exchange else None
            if open_orders is None:
                log.warning(
                    "Fill monitor: open-order snapshot unavailable; off-book terminalization disabled this cycle"
                )
                open_order_ids = None
                return None

            snapshot_orders = open_orders or []
            open_order_ids = {
                str(open_order.get("id") or open_order.get("orderID"))
                for open_order in snapshot_orders
                if open_order and (open_order.get("id") or open_order.get("orderID"))
            }
            return open_order_ids

        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT id, clob_order_id, price, size_usd, shares, city,
                          market_date, bucket, side, edge, signal_source,
                          condition_id, clob_token_id, lead_hours, status,
                          COALESCE(order_action, 'BUY') AS order_action,
                          source_position_id, exit_reason, model_variant,
                          observed_max_source, observed_max_age_min
                FROM v2_orders
                WHERE status IN ('sent', 'acked', 'partial')
                AND mode = 'live' AND clob_order_id IS NOT NULL"""
            ).fetchall()
        finally:
            if conn:
                conn.close()

        if not rows:
            return

        for row in rows:
            order_id = row["id"]
            clob_oid = row["clob_order_id"]
            order_price = row["price"] or 0
            if order_price <= 0:
                log.warning("Fill monitor: order %d has price=0, skipping", order_id)
                continue
            order_shares = row["shares"] or (row["size_usd"] / order_price)
            order_action = row["order_action"] or "BUY"
            source_position_id = row["source_position_id"]
            exit_reason = row["exit_reason"] or "tp_trailing"

            try:
                current_status = OrderState(row["status"])
            except ValueError:
                log.warning(
                    "Fill monitor: order %d has invalid status '%s', skipping",
                    order_id,
                    row["status"],
                )
                continue

            try:
                status = await self.exchange.get_order(clob_oid)
                if not status:
                    snapshot_ids = await _load_open_order_ids()
                    if snapshot_ids is None:
                        continue
                    if str(clob_oid) in snapshot_ids:
                        log.warning(
                            "Fill monitor: order %d missing get_order payload but still present in open-order snapshot",
                            order_id,
                        )
                        continue

                    recorded_cumulative = await asyncio.to_thread(
                        self._get_recorded_cumulative_fill,
                        order_id,
                    )
                    if order_shares > 0 and recorded_cumulative >= order_shares - 1e-6:
                        if order_action == "SELL" and source_position_id is not None:
                            exit_result = await asyncio.to_thread(
                                self._apply_exit_fill_and_record,
                                order_id,
                                source_position_id,
                                recorded_cumulative,
                                order_price,
                                recorded_cumulative,
                                exit_reason,
                                OrderState.FILLED,
                            )
                            if exit_result is None:
                                log.error(
                                    "Fill monitor: off-book exit order %d has recorded fill but position/order recovery failed",
                                    order_id,
                                )
                                continue
                        elif current_status != OrderState.FILLED:
                            await asyncio.to_thread(
                                self._update_order_status, order_id, OrderState.FILLED
                            )
                        log.warning(
                            "Fill monitor: order %d is off-book on CLOB snapshot -> filled (recorded_fill=%.2f / %.2f)",
                            order_id,
                            recorded_cumulative,
                            order_shares,
                        )
                    else:
                        log.warning(
                            "Fill monitor: order %d absent from get_order/open snapshot without terminal proof — leaving %s (recorded_fill=%.2f / %.2f)",
                            order_id,
                            current_status.value,
                            recorded_cumulative,
                            order_shares,
                        )
                    continue

                size_matched = float(status.get("size_matched", 0))
                clob_status = status.get("status", "").upper()

                if size_matched <= 0:
                    # Check if CLOB cancelled the order (expired, etc.)
                    if clob_status in ("CANCELED", "CANCELLED"):
                        await asyncio.to_thread(
                            self._update_order_status, order_id, OrderState.CANCELLED
                        )
                        log.info("Fill monitor: order %d cancelled by CLOB", order_id)
                    continue

                # Overfill detection (logging only)

                if size_matched > order_shares * 1.05 and order_shares > 0:
                    log.warning(
                        "Fill monitor: order %d OVERFILL (%.1f matched vs %.1f ordered)",
                        order_id,
                        size_matched,
                        order_shares,
                    )

                if order_action == "SELL" and source_position_id is not None and size_matched > 0:
                    fill_price = float(status.get("price", order_price))
                    target_status = (
                        OrderState.FILLED
                        if size_matched >= order_shares - 1e-6
                        or clob_status in {"FILLED", "MATCHED", "EXECUTED"}
                        else OrderState.CANCELLED
                        if clob_status in {"CANCELED", "CANCELLED"}
                        else OrderState.PARTIAL
                    )
                    exit_result = await asyncio.to_thread(
                        self._apply_exit_fill_and_record,
                        order_id,
                        source_position_id,
                        size_matched,
                        fill_price,
                        size_matched,
                        exit_reason,
                        target_status,
                    )
                    if exit_result is None:
                        log.error(
                            "Fill monitor: exit order %d filled but atomic position/fill update FAILED",
                            order_id,
                        )
                        continue
                    log.warning(
                        "Fill monitor: exit order %d %s %.0f recorded / %.0f applied @ %.3f → remaining %.0f",
                        order_id,
                        exit_reason,
                        exit_result.get("shares_filled", 0),
                        exit_result.get("shares_applied", 0),
                        fill_price,
                        exit_result.get("shares_remaining", 0),
                    )
                    continue

                if size_matched > 0:
                    # ── BUY fill path: cumulative tracking (mirrors SELL path) ──
                    fill_price = float(status.get("price", order_price))
                    recorded_cumulative = await asyncio.to_thread(
                        self._get_recorded_cumulative_fill,
                        order_id,
                    )
                    delta_filled = max(0.0, size_matched - recorded_cumulative)

                    if delta_filled > 0:
                        if recorded_cumulative == 0:
                            if not self.position_manager:
                                log.error(
                                    "Fill monitor: order %d BUY fill but position manager is unavailable",
                                    order_id,
                                )
                                continue

                            # First fill: create position before persisting fill/state so a
                            # failed create_position() leaves the order retryable.
                            order_dict = {
                                "id": order_id,
                                "city": row["city"],
                                "market_date": row["market_date"],
                                "bucket": row["bucket"],
                                "side": row["side"],
                                "price": fill_price,
                                "shares": delta_filled,
                                "edge": row["edge"],
                                "signal_source": row["signal_source"],
                                "condition_id": row["condition_id"],
                                "clob_token_id": row["clob_token_id"],
                                "lead_hours": row["lead_hours"],
                                "model_variant": row["model_variant"],
                                "observed_max_source": row["observed_max_source"],
                                "observed_max_age_min": row["observed_max_age_min"],
                                "mode": "live",
                            }
                            pos_id = await asyncio.to_thread(
                                self.position_manager.create_position, order_dict
                            )
                            if pos_id is None:
                                log.error(
                                    "Fill monitor: order %d BUY fill but position creation FAILED",
                                    order_id,
                                )
                                continue
                            fill_recorded = await asyncio.to_thread(
                                self._insert_fill,
                                order_id,
                                delta_filled,
                                fill_price,
                                size_matched,
                            )
                            if not fill_recorded:
                                continue
                            log.info(
                                "Fill monitor: order %d BUY %.0f shares @ %.3f → position %d",
                                order_id,
                                delta_filled,
                                fill_price,
                                pos_id,
                            )
                        else:
                            fill_recorded = await asyncio.to_thread(
                                self._insert_fill,
                                order_id,
                                delta_filled,
                                fill_price,
                                size_matched,
                            )
                            if not fill_recorded:
                                continue

                            if self.position_manager:
                                # Subsequent fill: augment existing position
                                pos_id = await asyncio.to_thread(
                                    self._get_position_for_order, order_id
                                )
                                if not pos_id:
                                    log.error(
                                        "Fill monitor: order %d position not found for augment "
                                        "(%.0f shares lost)",
                                        order_id,
                                        delta_filled,
                                    )
                                else:
                                    ok = await asyncio.to_thread(
                                        self.position_manager.augment_position,
                                        pos_id,
                                        delta_filled,
                                        fill_price,
                                    )
                                    if not ok:
                                        log.error(
                                            "Fill monitor: order %d augment FAILED "
                                            "(pos %d, +%.0f shares)",
                                            order_id,
                                            pos_id,
                                            delta_filled,
                                        )
                                    else:
                                        log.info(
                                            "Fill monitor: order %d BUY +%.0f shares @ %.3f (total %.0f)",
                                            order_id,
                                            delta_filled,
                                            fill_price,
                                            size_matched,
                                        )

                    # Determine correct status (matches SELL path — no transition() validation)
                    target_status = (
                        OrderState.FILLED
                        if size_matched >= order_shares - 1e-6
                        or clob_status in {"FILLED", "MATCHED", "EXECUTED"}
                        else OrderState.CANCELLED
                        if clob_status in {"CANCELED", "CANCELLED"}
                        else OrderState.PARTIAL
                    )
                    if current_status != target_status:
                        await asyncio.to_thread(self._update_order_status, order_id, target_status)

            except Exception:
                log.exception("Fill monitor: error checking order %d", order_id)

    def get_live_order_ids(self) -> list[str]:
        """Get all live CLOB order IDs (for shutdown cancel)."""
        conn = get_conn("trading")
        try:
            rows = conn.execute(
                """SELECT clob_order_id FROM v2_orders
                WHERE status IN ('acked', 'partial') AND mode = 'live'
                AND clob_order_id IS NOT NULL"""
            ).fetchall()
            return [r[0] for r in rows]
        finally:
            conn.close()

    # ── Order Revalidation ──────────────────────────────────────────

    def _get_open_unfilled_orders(self) -> list[dict]:
        """Get all open unfilled orders for this OMS mode.

        Returns list of dicts with order details needed for revalidation.
        """
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            rows = conn.execute(
                """SELECT id, city, market_date, bucket, side, price, edge,
                      clob_order_id, status, created_at, lead_hours, size_usd,
                      execution_algo, signal_source, condition_id, clob_token_id,
                      posted_price, posted_shares
                FROM v2_orders
                WHERE status IN ('sent', 'acked', 'partial') AND mode = ?
                ORDER BY created_at""",
                [self.mode],
            ).fetchall()
            return [
                {
                    "id": r[0],
                    "city": r[1],
                    "market_date": r[2],
                    "bucket": r[3],
                    "side": r[4],
                    "price": r[5],
                    "edge": r[6],
                    "clob_order_id": r[7],
                    "status": r[8],
                    "created_at": r[9],
                    "lead_hours": r[10],
                    "size_usd": r[11],
                    "execution_algo": r[12],
                    "signal_source": r[13],
                    "condition_id": r[14],
                    "clob_token_id": r[15],
                    "posted_price": r[16],
                    "posted_shares": r[17],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def _get_open_d1_yes_lotto_orders(self) -> list[dict]:
        """Return open live D1 YES lotto orders for fast revalidation."""
        if self.mode != "live":
            return []
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            rows = conn.execute(
                """SELECT id, city, market_date, bucket, side, price, edge,
                          clob_order_id, status, created_at, updated_at, lead_hours,
                          size_usd, shares, posted_price, posted_shares,
                          execution_algo, signal_source, condition_id,
                          clob_token_id, attempt_started_at, repost_count, execution_stage
                FROM v2_orders
                WHERE mode = 'live'
                  AND side = 'YES'
                  AND price > 0
                  AND price < ?
                  AND status IN ('sent', 'acked', 'partial')
                  AND execution_algo IN ('passive_limit_yes_lotto', 'd1_yes_lotto_limit_escalation')
                ORDER BY created_at""",
                [v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE],
            ).fetchall()
            orders = []
            for r in rows:
                order = {
                    "id": r[0],
                    "city": r[1],
                    "market_date": r[2],
                    "bucket": r[3],
                    "side": r[4],
                    "price": r[5],
                    "edge": r[6],
                    "clob_order_id": r[7],
                    "status": r[8],
                    "created_at": r[9],
                    "updated_at": r[10],
                    "lead_hours": r[11],
                    "size_usd": r[12],
                    "shares": r[13],
                    "posted_price": r[14],
                    "posted_shares": r[15],
                    "execution_algo": r[16],
                    "signal_source": r[17],
                    "condition_id": r[18],
                    "clob_token_id": r[19],
                    "attempt_started_at": r[20] or r[9],
                    "repost_count": int(r[21] or 0),
                    "execution_stage": r[22],
                }
                if v2cfg.is_d1_yes_lotto_live_lead_hours(order["lead_hours"]):
                    orders.append(order)
            return orders
        finally:
            conn.close()

    def _get_open_d0_xgb_orders(self) -> list[dict]:
        """Return open live D0 XGB running-max orders for fast revalidation."""
        if self.mode != "live":
            return []
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            rows = conn.execute(
                """SELECT id, signal_id, parent_order_id, root_signal_id, model_variant,
                          city, market_date, bucket, side, price, edge,
                          clob_order_id, status, created_at, updated_at, lead_hours,
                          local_hour, hours_to_peak, size_usd, shares, posted_price, posted_shares,
                          execution_algo, signal_source, condition_id, clob_token_id,
                          attempt_started_at, repost_count, execution_stage, model_prob,
                          observed_max_source, observed_max_age_min, order_hash,
                          COALESCE(ghost_proof_count, 0), ghost_last_proof_at,
                          d0_xgb_strategy_label, d0_xgb_strategy_reasons,
                          d0_xgb_size_multiplier, d0_xgb_max_position_usd,
                          d0_xgb_router_version, d0_xgb_pre_router_size_usd,
                          d0_xgb_post_router_size_usd
                   FROM v2_orders
                   WHERE mode = 'live'
                     AND execution_algo = ?
                     AND status IN ('sent', 'acked', 'partial')
                   ORDER BY created_at""",
                [v2cfg.V2_D0_XGB_ALGO_NAME],
            ).fetchall()
            return [
                {
                    "id": r[0],
                    "signal_id": r[1],
                    "parent_order_id": r[2],
                    "root_signal_id": r[3],
                    "model_variant": r[4],
                    "city": r[5],
                    "market_date": r[6],
                    "bucket": r[7],
                    "side": r[8],
                    "price": r[9],
                    "edge": r[10],
                    "clob_order_id": r[11],
                    "status": r[12],
                    "created_at": r[13],
                    "updated_at": r[14],
                    "lead_hours": r[15],
                    "local_hour": r[16],
                    "hours_to_peak": r[17],
                    "size_usd": r[18],
                    "shares": r[19],
                    "posted_price": r[20],
                    "posted_shares": r[21],
                    "execution_algo": r[22],
                    "signal_source": r[23],
                    "condition_id": r[24],
                    "clob_token_id": r[25],
                    "attempt_started_at": r[26] or r[13],
                    "repost_count": int(r[27] or 0),
                    "execution_stage": r[28],
                    "model_prob": r[29],
                    "observed_max_source": r[30],
                    "observed_max_age_min": r[31],
                    "order_hash": r[32],
                    "ghost_proof_count": int(r[33] or 0),
                    "ghost_last_proof_at": r[34],
                    "d0_xgb_strategy_label": r[35],
                    "d0_xgb_strategy_reasons": r[36],
                    "d0_xgb_size_multiplier": r[37],
                    "d0_xgb_max_position_usd": r[38],
                    "d0_xgb_router_version": r[39],
                    "d0_xgb_pre_router_size_usd": r[40],
                    "d0_xgb_post_router_size_usd": r[41],
                }
                for r in rows
            ]
        finally:
            conn.close()

    async def _d0_xgb_current_source_metadata(self, order: dict) -> dict:
        """Refresh D0 running-max source metadata from Redis; fail closed when unavailable."""
        blocked = {"observed_max_source": None, "observed_max_age_min": None}
        if not self._d0_xgb_order_matches_current_local_date(order):
            return blocked
        if not self.redis:
            return blocked

        try:
            obs_key = v2cfg.KEY_OBS.format(city=order.get("city"))
            obs_data = await self.redis.hgetall(obs_key)
        except Exception:
            log.warning("D0 XGB reval: failed to refresh running-max source metadata")
            return blocked
        if not obs_data:
            return {"observed_max_source": None, "observed_max_age_min": None}

        def _decode(value):
            return value.decode() if isinstance(value, bytes) else value

        def _get(*keys):
            for key in keys:
                if key in obs_data:
                    return _decode(obs_data[key])
                bkey = key.encode()
                if bkey in obs_data:
                    return _decode(obs_data[bkey])
            return None

        raw_source = str(_get("observed_max_source") or "").strip().lower()
        source_map = {
            "wu_intraday": "wu_intraday",
            "metar": "metar",
            "iem": "iem_asos",
            "asos": "iem_asos",
            "iem_asos": "iem_asos",
            "nws": "nws_latest",
            "nws_latest": "nws_latest",
            "current": "open_meteo_proxy",
            "open_meteo": "open_meteo_proxy",
            "open_meteo_proxy": "open_meteo_proxy",
        }
        source = source_map.get(raw_source)

        latest_time = _get("latest_time", "last_obs_utc")
        latest_source = source_map.get(str(_get("latest_source") or "").strip().lower())
        if latest_time and (not source or latest_source != source):
            return blocked

        from zoneinfo import ZoneInfo

        import config as app_cfg

        city_cfg = app_cfg.CITIES.get(str(order.get("city") or ""), {})
        city_tz = ZoneInfo(city_cfg.get("tz", "UTC"))
        market_date = str(order.get("market_date") or "")
        recorded_local_date = _get("observed_market_local_date")
        if recorded_local_date and str(recorded_local_date) != market_date:
            return blocked
        age_min = None
        if latest_time:
            try:
                obs_dt = datetime.fromisoformat(str(latest_time).replace("Z", "+00:00"))
                if obs_dt.tzinfo is None:
                    if latest_source == "open_meteo_proxy":
                        obs_dt = obs_dt.replace(tzinfo=city_tz)
                    else:
                        obs_dt = obs_dt.replace(tzinfo=timezone.utc)
                if obs_dt.astimezone(city_tz).date().isoformat() != market_date:
                    return blocked
                age_min = round(
                    (datetime.now(timezone.utc) - obs_dt.astimezone(timezone.utc)).total_seconds()
                    / 60.0,
                    1,
                )
            except (TypeError, ValueError):
                age_min = None

        return {"observed_max_source": source, "observed_max_age_min": age_min}

    async def _get_current_edge_context(
        self,
        city: str,
        market_date: str,
        bucket: str,
        side: str,
        *,
        signal_source: str | None = None,
        variant: str | None = None,
        lead_hours: int | None = None,
    ) -> dict | None:
        """Compute current edge context from latest model + market price.

        Returns edge context or None if data unavailable.
        Uses Redis for both forecasts and market prices (same data signal engine uses).
        """
        if not self.redis or not self.model_server:
            return None

        try:
            # 1. Get current market price for this bucket
            market_key = v2cfg.KEY_MARKET.format(city=city, date=market_date)
            market_prices = await self.redis.hgetall(market_key)
            if not market_prices:
                return None

            from models.signals import _short_label, parse_bucket_boundaries

            short = _short_label(bucket)
            model_buckets = []

            # Find the YES price for this bucket (try exact match and common variants)
            yes_price = None
            matched_label = None
            for label, price_str in market_prices.items():
                label_str = label.decode() if isinstance(label, bytes) else label
                price_val = price_str.decode() if isinstance(price_str, bytes) else price_str
                label_short = _short_label(str(label_str))
                lo, hi = parse_bucket_boundaries(str(label_str), None)
                if not (lo == 0 and hi == 0):
                    model_buckets.append((str(label_str), lo, hi))
                if yes_price is None:
                    if (
                        label_str == bucket
                        or label_short == short
                        or label_short == bucket
                        or short in str(label_str)
                    ):
                        try:
                            yes_price = float(price_val)
                            matched_label = str(label_str)
                        except (ValueError, TypeError):
                            continue

            if yes_price is None:
                log.debug("Reval: no market price for %s %s %s", city, market_date, bucket)
                return None

            # 2. Get forecasts from Redis
            forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=market_date)
            forecasts_raw = await self.redis.hgetall(forecast_key)
            if not forecasts_raw:
                return None

            forecasts_f = {}
            for model_name, temp_str in forecasts_raw.items():
                try:
                    key = model_name.decode() if isinstance(model_name, bytes) else model_name
                    val = temp_str.decode() if isinstance(temp_str, bytes) else temp_str
                    forecasts_f[key] = float(val)
                except (ValueError, TypeError):
                    continue
            forecasts_f.pop("ts", None)  # Remove timestamp field

            if not forecasts_f:
                return None

            # 3. Get model prediction (all buckets — no boundary parsing needed)
            current_lead_hours = lead_hours
            if current_lead_hours is None:
                # Determine lead hours using city local time (matches signal_engine)
                import config as app_cfg

                city_cfg = app_cfg.CITIES.get(city, {})
                tz_str = city_cfg.get("tz", "UTC")
                try:
                    from zoneinfo import ZoneInfo

                    local_now = datetime.now(timezone.utc).astimezone(ZoneInfo(tz_str))
                    mdate = datetime.strptime(market_date, "%Y-%m-%d").date()
                    current_lead_hours = max(0, (mdate - local_now.date()).days * 24)
                except (ValueError, Exception):
                    current_lead_hours = 0

            if str(signal_source or "").lower() == "xgb" and str(variant or "") == "xgb_base":
                predictor = getattr(self.model_server, "predict_xgb", None)
                if predictor is None:
                    return None
            else:
                predictor = getattr(self.model_server, "predict", None)
                if predictor is None:
                    return None

            prediction = await asyncio.to_thread(
                predictor,
                city,
                forecasts_f,
                market_date,
                current_lead_hours,
                None,
                model_buckets or None,
            )

            # Look up bucket prob by short or full market label.
            bucket_probs = prediction.get("bucket_probs", {})
            our_prob = None
            for prob_key in (matched_label, short, bucket):
                if prob_key is not None and prob_key in bucket_probs:
                    our_prob = bucket_probs[prob_key]
                    break
            if our_prob is None:
                for prob_key, prob_value in bucket_probs.items():
                    if _short_label(str(prob_key)) == short:
                        our_prob = prob_value
                        break
            if our_prob is None:
                log.debug(
                    "Reval: no prob for %s %s %s (short=%s)", city, market_date, bucket, short
                )
                return None

            # 4. Compute edge (same logic as signal_engine)
            if side == "YES":
                edge = our_prob - yes_price
            else:
                edge = yes_price - our_prob  # NO edge: market overpricing YES

            return {"edge": edge, "market_price": yes_price, "model_prob": our_prob}

        except Exception:
            log.warning("Reval: edge lookup failed for %s %s %s", city, market_date, bucket)
            return None

    async def _get_current_edge(
        self, city: str, market_date: str, bucket: str, side: str
    ) -> float | None:
        """Compute current edge for a bucket using latest model + market price."""
        context = await self._get_current_edge_context(city, market_date, bucket, side)
        if context is None:
            return None
        try:
            return float(context["edge"])
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _float_or_none(value) -> float | None:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        return result if math.isfinite(result) else None

    @staticmethod
    def _clob_cancel_state(status: dict | None) -> str:
        if not isinstance(status, dict):
            return ""
        return (
            str(status.get("status") or status.get("order_status") or status.get("state") or "")
            .strip()
            .upper()
        )

    def _clob_size_matched(self, status: dict | None) -> float | None:
        if not isinstance(status, dict):
            return None
        for key in ("size_matched", "sizeMatched", "matched_size", "matchedSize"):
            matched = self._float_or_none(status.get(key))
            if matched is not None:
                return matched
        return None

    async def _cancel_live_clob_order_verified(
        self,
        *,
        order_id: int,
        clob_oid: str,
        reason: str,
        baseline_cumulative: float | None = None,
    ) -> str:
        """Cancel live CLOB order only after post-cancel terminal proof.

        Returns ``cancelled``, ``kept``, or ``error``.
        """
        if not self.exchange:
            log.warning(
                "Reval: no exchange for live CLOB cancel on order %d (%s) — retry next cycle",
                order_id,
                reason,
            )
            return "error"

        if baseline_cumulative is None:
            baseline_cumulative = await asyncio.to_thread(
                self._get_recorded_cumulative_fill,
                order_id,
            )

        try:
            cancelled = await self.exchange.cancel_order(clob_oid)
            if not cancelled:
                log.warning(
                    "Reval: CLOB cancel failed for order %d (%s) — retry next cycle",
                    order_id,
                    reason,
                )
                return "error"
        except Exception:
            log.warning(
                "Reval: CLOB cancel error for order %d (%s) — retry next cycle",
                order_id,
                reason,
                exc_info=True,
            )
            return "error"

        try:
            post_cancel_status = await self.exchange.get_order(clob_oid)
        except Exception:
            log.warning(
                "Reval: post-cancel CLOB status error for order %d (%s) — leaving DB open",
                order_id,
                reason,
                exc_info=True,
            )
            return "error"

        if not post_cancel_status:
            log.warning(
                "Reval: post-cancel CLOB status unavailable for order %d (%s) — leaving DB open",
                order_id,
                reason,
            )
            return "error"

        post_cancel_matched = self._clob_size_matched(post_cancel_status)
        if post_cancel_matched is None:
            log.warning(
                "Reval: order %d CLOB cancel terminal proof missing matched-size data (%s) — leaving DB open",
                order_id,
                reason,
            )
            return "kept"
        if post_cancel_matched > float(baseline_cumulative or 0.0) + 1e-6:
            log.warning(
                "Reval: order %d gained fill during CLOB cancel %.6f -> %.6f (%s)",
                order_id,
                float(baseline_cumulative or 0.0),
                float(post_cancel_matched),
                reason,
            )
            return "kept"

        post_cancel_state = self._clob_cancel_state(post_cancel_status)
        if post_cancel_state not in {"CANCELED", "CANCELLED", "CANCELLED_BY_USER"}:
            log.warning(
                "Reval: order %d CLOB cancel not terminal after cancel_order (status=%s, reason=%s)",
                order_id,
                post_cancel_state or "unknown",
                reason,
            )
            return "kept"

        return await asyncio.to_thread(
            self._mark_order_cancelled_if_no_new_fill,
            order_id,
            reason,
            baseline_cumulative=float(baseline_cumulative or 0.0),
        )

    async def _cancel_order(self, order: dict, reason: str) -> bool:
        """Cancel an open order. Live: cancel on CLOB + DB. Dry: DB only.

        Returns True if cancelled successfully.
        """
        order_id = order["id"]
        clob_oid = order.get("clob_order_id")
        now = datetime.now(timezone.utc).isoformat()

        # Cancel on CLOB first (live only) — must succeed before DB update
        # CRITICAL: never mark DB cancelled if CLOB cancel fails (prevents ghost orders)
        if self.mode == "live":
            if clob_oid:
                result = await self._cancel_live_clob_order_verified(
                    order_id=order_id,
                    clob_oid=clob_oid,
                    reason=reason,
                )
                return result == "cancelled"
            log.warning(
                "Reval: live order %d has no CLOB order id for cancel (%s) — leaving DB open",
                order_id,
                reason,
            )
            return False

        # Update DB (only reached if CLOB cancel succeeded or dry/no-clob-id mode)
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """UPDATE v2_orders
                   SET status = 'cancelled',
                       terminal_reason = COALESCE(?, terminal_reason),
                       updated_at = ?
                   WHERE id = ?""",
                [reason, now, order_id],
            )
            conn.commit()
        except Exception:
            log.warning("Reval: DB cancel failed for order %d", order_id)
            return False
        finally:
            if conn:
                conn.close()

        log.info(
            "Reval: cancelled order %d (%s %s %s %s, edge=%.1f%%, age=%s) reason=%s",
            order_id,
            order["city"],
            order["bucket"],
            order["side"],
            self.mode,
            (order.get("edge") or 0) * 100,
            order.get("created_at", "?")[:16],
            reason,
        )
        return True

    async def revalidate_d0_xgb_orders(self) -> dict:
        """Revalidate live D0 XGB running-max orders with bounded reposts and final cross."""
        from v2.d0_xgb_running_max_execution import final_cross_decision, next_passive_price

        stats = {
            "checked": 0,
            "reposted": 0,
            "crossed": 0,
            "cancelled": 0,
            "kept": 0,
            "errors": 0,
        }
        if self.mode != "live":
            return stats
        if not v2cfg.V2_D0_XGB_LIVE_ENABLED:
            return stats

        try:
            orders = await asyncio.to_thread(self._get_open_d0_xgb_orders)
        except Exception:
            log.exception("D0 XGB reval: failed to load open orders")
            stats["errors"] += 1
            return stats

        now = datetime.now(timezone.utc)
        normalized_open_orders = None
        if self.exchange:
            try:
                from v2.d0_xgb_ghosts import normalize_open_orders

                open_orders_payload = await self.exchange.get_open_orders()
                if open_orders_payload is not None:
                    normalized_open_orders = normalize_open_orders(open_orders_payload)
            except Exception:
                normalized_open_orders = None

        def _parse_dt(value: str | None) -> datetime | None:
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed

        def _clob_size_matched(status: dict | None) -> float | None:
            if not isinstance(status, dict):
                return None
            for key in ("size_matched", "sizeMatched", "matched_size", "matchedSize"):
                matched = self._float_or_none(status.get(key))
                if matched is not None:
                    return matched
            return None

        async def _cancel_and_count(order: dict, reason: str) -> None:
            if await self._cancel_order(order, reason):
                stats["cancelled"] += 1
            else:
                stats["errors"] += 1

        async def _mark_d0_xgb_ghost_terminalized_and_count(order: dict, reason: str) -> None:
            if await asyncio.to_thread(
                self._mark_d0_xgb_ghost_auto_terminalized,
                int(order["id"]),
                str(order.get("order_hash") or ""),
                v2cfg.V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS,
                reason,
            ):
                stats["cancelled"] += 1
            else:
                stats["errors"] += 1

        async def _fresh_d0_xgb_hash_proof(order: dict):
            if not self.exchange:
                return None
            order_hash = str(order.get("order_hash") or "")
            if not order_hash:
                return None
            try:
                from v2.d0_xgb_ghosts import normalize_open_orders, prove_hash_only_order_absence

                open_orders_payload = await self.exchange.get_open_orders()
                if open_orders_payload is None:
                    return None
                hash_status = await self.exchange.get_order(order_hash)
                return prove_hash_only_order_absence(
                    order,
                    get_order_status=hash_status,
                    normalized_open_orders=normalize_open_orders(open_orders_payload),
                )
            except Exception:
                log.warning(
                    "D0 XGB reval: fresh ghost proof lookup failed for order %s hash=%s",
                    order.get("id"),
                    order_hash[:16],
                )
                return None

        async def _handle_non_missing_hash_proof(order: dict, proof) -> bool:
            """Return True when a recovered CLOB id lets normal validation continue."""
            order_hash = str(order.get("order_hash") or "")
            if proof and proof.outcome == "attach_clob_id" and proof.clob_order_id:
                attached = await asyncio.to_thread(
                    self._attach_d0_xgb_clob_id_if_current,
                    int(order["id"]),
                    order_hash,
                    proof.clob_order_id,
                )
                if attached:
                    order["clob_order_id"] = proof.clob_order_id
                    return True
                stats["errors"] += 1
                return False
            if order_hash:
                await asyncio.to_thread(
                    self._reset_d0_xgb_ghost_proof,
                    int(order["id"]),
                    order_hash,
                )
            return False

        for order in orders:
            stats["checked"] += 1
            try:
                attempt_started = _parse_dt(
                    order.get("attempt_started_at") or order.get("created_at")
                )
                attempt_age_s = (now - attempt_started).total_seconds() if attempt_started else 0.0

                clob_order_id = order.get("clob_order_id")
                if not clob_order_id:
                    order_hash = str(order.get("order_hash") or "")
                    if order_hash and self.exchange and self.hash_recovery_enabled:
                        try:
                            hash_status = await self.exchange.get_order(order_hash)
                        except Exception:
                            hash_status = None
                            log.warning(
                                "D0 XGB reval: hash lookup failed for order %s hash=%s",
                                order.get("id"),
                                str(order_hash)[:16],
                            )
                        if hash_status is not None:
                            try:
                                from v2.d0_xgb_ghosts import (
                                    clob_order_id_from_status,
                                    is_not_found_response,
                                )
                            except Exception:
                                clob_order_id_from_status = None
                                is_not_found_response = None
                            hash_not_found = (
                                bool(is_not_found_response(hash_status))
                                if is_not_found_response
                                else False
                            )
                            recovered_clob_id = (
                                clob_order_id_from_status(hash_status)
                                if clob_order_id_from_status and not hash_not_found
                                else None
                            )
                            if recovered_clob_id:
                                clob_order_id = recovered_clob_id
                                attached = await asyncio.to_thread(
                                    self._attach_d0_xgb_clob_id_if_current,
                                    int(order["id"]),
                                    order_hash,
                                    clob_order_id,
                                )
                                if attached:
                                    order["clob_order_id"] = clob_order_id
                                else:
                                    stats["errors"] += 1
                                    continue
                            elif not hash_not_found:
                                await asyncio.to_thread(
                                    self._reset_d0_xgb_ghost_proof,
                                    int(order["id"]),
                                    order_hash,
                                )
                                stats["kept"] += 1
                                continue
                        elif attempt_age_s >= v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S:
                            cancel_result = await self._cancel_live_clob_order_verified(
                                order_id=int(order["id"]),
                                clob_oid=order_hash,
                                reason="cancel_hash_cancelled",
                            )
                            if cancel_result == "cancelled":
                                stats["cancelled"] += 1
                                continue
                            if cancel_result == "error":
                                log.warning(
                                    "D0 XGB reval: cannot confirm/cancel hash for order %s "
                                    "hash=%s; attempting guarded ghost proof",
                                    order.get("id"),
                                    str(order_hash)[:16],
                                )
                            else:
                                stats["kept"] += 1
                                continue
                        else:
                            stats["kept"] += 1
                            continue
                    if order_hash and not order.get("clob_order_id"):
                        proof = None
                        if self.exchange and normalized_open_orders is not None:
                            try:
                                from v2.d0_xgb_ghosts import (
                                    prove_hash_only_order_absence,
                                    utc_now_iso,
                                )

                                hash_status = await self.exchange.get_order(order_hash)
                                proof = prove_hash_only_order_absence(
                                    order,
                                    get_order_status=hash_status,
                                    normalized_open_orders=normalized_open_orders,
                                )
                            except Exception:
                                proof = None
                                log.warning(
                                    "D0 XGB reval: ghost proof lookup failed for order %s hash=%s",
                                    order.get("id"),
                                    str(order_hash)[:16],
                                )

                        if proof and proof.outcome == "attach_clob_id" and proof.clob_order_id:
                            if await _handle_non_missing_hash_proof(order, proof):
                                clob_order_id = order.get("clob_order_id")
                            else:
                                continue
                        elif (
                            proof
                            and proof.outcome == "missing"
                            and self.hash_recovery_enabled
                            and v2cfg.V2_D0_XGB_GHOST_AUTO_RECONCILE_ENABLED
                            and attempt_age_s >= v2cfg.V2_D0_XGB_GHOST_AUTO_MIN_AGE_S
                            and attempt_age_s <= v2cfg.V2_D0_XGB_GHOST_AUTO_MAX_AGE_S
                        ):
                            fresh_proof = await _fresh_d0_xgb_hash_proof(order)
                            if not fresh_proof:
                                await asyncio.to_thread(
                                    self._reset_d0_xgb_ghost_proof,
                                    int(order["id"]),
                                    order_hash,
                                )
                                stats["kept"] += 1
                                continue
                            if fresh_proof.outcome != "missing":
                                if await _handle_non_missing_hash_proof(order, fresh_proof):
                                    clob_order_id = order.get("clob_order_id")
                                else:
                                    stats["kept"] += 1
                                    continue
                                if not clob_order_id:
                                    stats["kept"] += 1
                                    continue

                            proof_count = await asyncio.to_thread(
                                self._record_d0_xgb_ghost_proof,
                                int(order["id"]),
                                order_hash,
                                utc_now_iso(now),
                                max(5.0, float(v2cfg.V2_D0_XGB_REVAL_INTERVAL_S) / 2.0),
                            )
                            if proof_count >= v2cfg.V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS:
                                if self._get_recorded_cumulative_fill(int(order["id"])) > 0:
                                    stats["kept"] += 1
                                    continue
                                final_proof = await _fresh_d0_xgb_hash_proof(order)
                                if not final_proof:
                                    stats["kept"] += 1
                                    continue
                                if final_proof.outcome != "missing":
                                    await _handle_non_missing_hash_proof(order, final_proof)
                                    stats["kept"] += 1
                                    continue
                                await _mark_d0_xgb_ghost_terminalized_and_count(
                                    order,
                                    v2cfg.V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON,
                                )
                            else:
                                stats["kept"] += 1
                            continue
                        else:
                            if proof:
                                await _handle_non_missing_hash_proof(order, proof)
                            elif order_hash:
                                await asyncio.to_thread(
                                    self._reset_d0_xgb_ghost_proof,
                                    int(order["id"]),
                                    order_hash,
                                )
                            stats["kept"] += 1
                            continue
                    if not order_hash:
                        if attempt_age_s >= v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S:
                            await _cancel_and_count(order, "cancel_missing_clob_id")
                            continue
                        stats["kept"] += 1
                        continue

                if not v2cfg.is_d0_xgb_live_lead_hours(order.get("lead_hours")):
                    await _cancel_and_count(order, v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON)
                    continue

                if not self._d0_xgb_order_matches_current_local_date(order):
                    await _cancel_and_count(order, "cancel_local_date_mismatch")
                    continue

                filled_shares = self._get_recorded_cumulative_fill(int(order["id"]))
                if self.exchange:
                    try:
                        clob_status = await self.exchange.get_order(clob_order_id)
                    except Exception:
                        clob_status = None
                    if clob_status is None:
                        log.warning(
                            "D0 XGB reval: keeping order %s because CLOB status lookup "
                            "is unavailable for clob_order_id=%s",
                            order.get("id"),
                            str(clob_order_id)[:16],
                        )
                        stats["kept"] += 1
                        continue
                    size_matched = _clob_size_matched(clob_status)
                    if size_matched is not None and size_matched > filled_shares + 1e-6:
                        log.info(
                            "D0 XGB reval: keeping order %s because CLOB matched shares "
                            "%.6f exceed DB %.6f",
                            order.get("id"),
                            size_matched,
                            filled_shares,
                        )
                        stats["kept"] += 1
                        continue

                current_price = (
                    self._float_or_none(order.get("posted_price"))
                    or self._float_or_none(order.get("price"))
                    or 0.0
                )
                if current_price <= 0.0:
                    await _cancel_and_count(order, "cancel_price_invalid")
                    continue

                edge_context = await self._get_current_edge_context(
                    order["city"],
                    order["market_date"],
                    order["bucket"],
                    order["side"],
                    signal_source="xgb",
                    variant="xgb_base",
                    lead_hours=order.get("lead_hours"),
                )
                if edge_context is None:
                    await _cancel_and_count(order, "cancel_edge_gone")
                    continue

                model_prob = self._float_or_none(edge_context.get("model_prob"))
                context_edge = self._float_or_none(edge_context.get("edge"))
                if model_prob is None or context_edge is None:
                    await _cancel_and_count(order, "cancel_edge_gone")
                    continue

                policy_edge = self._d0_xgb_policy_edge(
                    side=str(order.get("side") or ""),
                    raw_edge=context_edge,
                )
                if policy_edge is None:
                    await _cancel_and_count(order, "cancel_edge_gone")
                    continue

                source_metadata = await self._d0_xgb_current_source_metadata(order)
                order["observed_max_source"] = source_metadata.get("observed_max_source")
                order["observed_max_age_min"] = source_metadata.get("observed_max_age_min")
                source_reject = v2cfg.live_d0_xgb_observed_source_reject_reason(
                    order.get("observed_max_source"),
                    order.get("observed_max_age_min"),
                )
                if source_reject is not None:
                    await _cancel_and_count(order, source_reject)
                    continue

                min_edge = self._d0_xgb_retained_edge_floor(
                    str(order.get("side") or ""),
                    current_price,
                )
                depth = await self._read_book_depth(order.get("clob_token_id"))
                bid = self._float_or_none(depth.get("bid")) or 0.0
                ask = self._float_or_none(depth.get("ask")) or 0.0

                repost_count = int(order.get("repost_count") or 0)
                should_cross = (
                    attempt_age_s >= v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S
                    or repost_count >= v2cfg.V2_D0_XGB_PASSIVE_IMPROVEMENTS_BEFORE_CROSS
                )
                if should_cross:
                    decision = final_cross_decision(
                        side=str(order.get("side") or ""),
                        bucket_yes_prob=model_prob,
                        ask=ask,
                        min_edge=min_edge,
                    )
                    if decision.action == "cross" and decision.price is not None:
                        if float(decision.price) <= current_price + 1e-9:
                            await _cancel_and_count(order, "cancel_stale")
                            continue
                        remaining_usd = self._d0_xgb_remaining_usd(
                            order,
                            filled_shares=filled_shares,
                            current_price=current_price,
                            target_price=float(decision.price),
                        )
                        min_ticket = self._resolve_min_order_shares(order) * float(decision.price)
                        if remaining_usd < min_ticket:
                            reason = "partial_then_cancel" if filled_shares > 0 else "cancel_stale"
                            await _cancel_and_count(order, reason)
                            continue
                        replacement = self._build_d0_xgb_replacement_signal(
                            order=order,
                            current_edge=policy_edge,
                            model_prob=model_prob,
                            next_price=float(decision.price),
                            remaining_usd=remaining_usd,
                            execution_stage=v2cfg.V2_D0_XGB_STAGE_CROSS,
                        )
                        replacement_order = await self.on_signal(replacement)
                        if replacement_order is not None:
                            stats["crossed"] += 1
                        else:
                            await _cancel_and_count(order, "cancel_reprice_rejected")
                        continue
                    await _cancel_and_count(order, decision.terminal_reason or "cancel_stale")
                    continue

                decision = next_passive_price(
                    side=str(order.get("side") or ""),
                    bucket_yes_prob=model_prob,
                    current_price=current_price,
                    bid=bid,
                    ask=ask,
                    min_edge=min_edge,
                    tick=v2cfg.V2_D0_XGB_TICK_STEP,
                    repost_count=repost_count,
                )
                if decision.action == "repost" and decision.price is not None:
                    remaining_usd = self._d0_xgb_remaining_usd(
                        order,
                        filled_shares=filled_shares,
                        current_price=current_price,
                        target_price=float(decision.price),
                    )
                    min_ticket = self._resolve_min_order_shares(order) * float(decision.price)
                    if remaining_usd < min_ticket:
                        reason = "partial_then_cancel" if filled_shares > 0 else "cancel_stale"
                        await _cancel_and_count(order, reason)
                        continue
                    replacement = self._build_d0_xgb_replacement_signal(
                        order=order,
                        current_edge=policy_edge,
                        model_prob=model_prob,
                        next_price=float(decision.price),
                        remaining_usd=remaining_usd,
                        execution_stage=decision.stage
                        or f"{v2cfg.V2_D0_XGB_STAGE_IMPROVE}_{repost_count + 1}",
                    )
                    replacement_order = await self.on_signal(replacement)
                    if replacement_order is not None:
                        stats["reposted"] += 1
                    else:
                        await _cancel_and_count(order, "cancel_reprice_rejected")
                    continue
                if decision.action == "cancel":
                    await _cancel_and_count(order, decision.terminal_reason or "cancel_stale")
                    continue

                remaining_usd_at_current = self._d0_xgb_remaining_usd(
                    order,
                    filled_shares=filled_shares,
                    current_price=current_price,
                    target_price=current_price,
                )
                min_ticket = self._resolve_min_order_shares(order) * current_price
                if remaining_usd_at_current < min_ticket:
                    reason = "partial_then_cancel" if filled_shares > 0 else "cancel_stale"
                    await _cancel_and_count(order, reason)
                    continue
                stats["kept"] += 1
            except Exception:
                log.exception("D0 XGB reval: error checking order %s", order.get("id"))
                stats["errors"] += 1

        return stats

    async def revalidate_d1_yes_lotto_orders(self) -> dict:
        """Revalidate live D1 YES lotto orders with bounded reposts and final cross."""
        from v2.d1_yes_lotto_execution import final_cross_decision, next_passive_price

        stats = {
            "checked": 0,
            "reposted": 0,
            "crossed": 0,
            "cancelled": 0,
            "kept": 0,
            "errors": 0,
        }
        if self.mode != "live":
            return stats
        if (
            not v2cfg.V2_D1_YES_LOTTO_ESCALATION_ENABLED
            and v2cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED
        ):
            return stats

        try:
            orders = await asyncio.to_thread(self._get_open_d1_yes_lotto_orders)
        except Exception:
            log.exception("D1 YES lotto reval: failed to load open orders")
            stats["errors"] += 1
            return stats

        now = datetime.now(timezone.utc)

        def _parse_dt(value: str | None) -> datetime | None:
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed

        def _float_or_none(value) -> float | None:
            try:
                result = float(value)
            except (TypeError, ValueError):
                return None
            return result if math.isfinite(result) else None

        def _clob_size_matched(status: dict | None) -> float | None:
            if not isinstance(status, dict):
                return None
            for key in ("size_matched", "sizeMatched", "matched_size", "matchedSize"):
                matched = _float_or_none(status.get(key))
                if matched is not None:
                    return matched
            return None

        async def _cancel_and_count(order: dict, reason: str) -> None:
            if await self._cancel_order(order, reason):
                stats["cancelled"] += 1
            else:
                stats["errors"] += 1

        async def _shadow_cancel_and_count(
            order: dict,
            *,
            clob_order_id: str,
            filled_shares: float,
        ) -> None:
            if not self.exchange:
                log.warning(
                    "D1 YES lotto reval: no exchange for shadow-only CLOB cancel on order %s",
                    order.get("id"),
                )
                stats["errors"] += 1
                return

            try:
                cancelled = await self.exchange.cancel_order(clob_order_id)
            except Exception:
                log.warning(
                    "D1 YES lotto reval: CLOB cancel error for shadow-only order %s",
                    order.get("id"),
                    exc_info=True,
                )
                stats["errors"] += 1
                return
            if not cancelled:
                log.warning(
                    "D1 YES lotto reval: CLOB cancel failed for shadow-only order %s",
                    order.get("id"),
                )
                stats["errors"] += 1
                return

            try:
                post_cancel_status = await self.exchange.get_order(clob_order_id)
            except Exception:
                post_cancel_status = None
            if not post_cancel_status:
                log.warning(
                    "D1 YES lotto reval: keeping shadow-only order %s after CLOB cancel "
                    "because post-cancel status lookup is unavailable",
                    order.get("id"),
                )
                stats["kept"] += 1
                return

            post_cancel_matched = _clob_size_matched(post_cancel_status)
            if post_cancel_matched is None:
                log.warning(
                    "D1 YES lotto reval: keeping shadow-only order %s after CLOB cancel "
                    "because post-cancel matched-size proof is unavailable",
                    order.get("id"),
                )
                stats["kept"] += 1
                return
            if post_cancel_matched > filled_shares + 1e-6:
                log.warning(
                    "D1 YES lotto reval: keeping shadow-only order %s after CLOB cancel "
                    "because matched shares increased %.6f > DB %.6f",
                    order.get("id"),
                    post_cancel_matched,
                    filled_shares,
                )
                stats["kept"] += 1
                return
            clob_status = self._clob_cancel_state(post_cancel_status)
            if clob_status not in {"CANCELED", "CANCELLED", "CANCELLED_BY_USER"}:
                log.warning(
                    "D1 YES lotto reval: keeping shadow-only order %s after CLOB cancel "
                    "because post-cancel status is non-terminal: %s",
                    order.get("id"),
                    clob_status or "unknown",
                )
                stats["kept"] += 1
                return

            mark_result = await asyncio.to_thread(
                self._mark_order_cancelled_if_no_new_fill,
                int(order["id"]),
                v2cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY,
                baseline_cumulative=filled_shares,
            )
            if mark_result == "cancelled":
                stats["cancelled"] += 1
            elif mark_result == "kept":
                stats["kept"] += 1
            else:
                stats["errors"] += 1

        if not v2cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED:
            for order in orders:
                stats["checked"] += 1
                try:
                    clob_order_id = order.get("clob_order_id")
                    if not clob_order_id:
                        log.debug(
                            "D1 YES lotto reval: keeping shadow-only order %s without CLOB id "
                            "(status=%s)",
                            order.get("id"),
                            order.get("status"),
                        )
                        stats["kept"] += 1
                        continue

                    filled_shares = self._get_recorded_cumulative_fill(int(order["id"]))
                    if self.exchange:
                        try:
                            clob_status = await self.exchange.get_order(clob_order_id)
                        except Exception:
                            clob_status = None
                        if not clob_status:
                            log.warning(
                                "D1 YES lotto reval: attempting shadow-only cancel for order %s "
                                "even though pre-cancel CLOB status is unavailable "
                                "for clob_order_id=%s",
                                order.get("id"),
                                str(clob_order_id)[:16],
                            )
                        else:
                            size_matched = _clob_size_matched(clob_status)
                            if size_matched is not None and size_matched > filled_shares + 1e-6:
                                log.info(
                                    "D1 YES lotto reval: keeping shadow-only order %s because "
                                    "CLOB matched shares %.6f exceed DB %.6f",
                                    order.get("id"),
                                    size_matched,
                                    filled_shares,
                                )
                                stats["kept"] += 1
                                continue

                    await _shadow_cancel_and_count(
                        order,
                        clob_order_id=str(clob_order_id),
                        filled_shares=filled_shares,
                    )
                except Exception:
                    log.exception(
                        "D1 YES lotto reval: error checking shadow-only order %s",
                        order.get("id"),
                    )
                    stats["errors"] += 1
            return stats

        for order in orders:
            stats["checked"] += 1
            try:
                clob_order_id = order.get("clob_order_id")
                if not clob_order_id:
                    log.debug(
                        "D1 YES lotto reval: keeping order %s without CLOB id (status=%s)",
                        order.get("id"),
                        order.get("status"),
                    )
                    stats["kept"] += 1
                    continue

                filled_shares = self._get_recorded_cumulative_fill(int(order["id"]))
                if self.exchange:
                    clob_status = await self.exchange.get_order(clob_order_id)
                    size_matched = _clob_size_matched(clob_status)
                    if size_matched is not None and size_matched > filled_shares + 1e-6:
                        log.info(
                            "D1 YES lotto reval: keeping order %s because CLOB matched "
                            "shares %.6f exceed DB %.6f",
                            order.get("id"),
                            size_matched,
                            filled_shares,
                        )
                        stats["kept"] += 1
                        continue

                attempt_started = _parse_dt(
                    order.get("attempt_started_at") or order.get("created_at")
                )
                attempt_age_s = (now - attempt_started).total_seconds() if attempt_started else 0.0

                edge_context = await self._get_current_edge_context(
                    order["city"],
                    order["market_date"],
                    order["bucket"],
                    order["side"],
                )
                current_edge = None
                model_prob = None
                if edge_context:
                    current_edge = _float_or_none(edge_context.get("edge"))
                    model_prob = _float_or_none(edge_context.get("model_prob"))
                if model_prob is None and current_edge is not None:
                    order_price = _float_or_none(order.get("price"))
                    if order_price is not None:
                        model_prob = order_price + current_edge
                if model_prob is None:
                    await _cancel_and_count(order, v2cfg.V2_D1_YES_LOTTO_TERMINAL_EDGE_GONE)
                    continue

                depth = await self._read_book_depth(order.get("clob_token_id"))
                bid = _float_or_none(depth.get("bid")) or 0.0
                ask = _float_or_none(depth.get("ask")) or 0.0
                current_price = (
                    _float_or_none(order.get("posted_price"))
                    or _float_or_none(order.get("price"))
                    or 0.0
                )
                if current_edge is None:
                    current_edge = model_prob - current_price

                remaining_usd_at_current = self._d1_yes_lotto_remaining_usd(
                    order,
                    filled_shares=filled_shares,
                    current_price=current_price,
                    target_price=current_price,
                )

                repost_count = int(order.get("repost_count") or 0)
                should_cross = (
                    attempt_age_s >= v2cfg.V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S
                    or repost_count >= v2cfg.V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS
                )
                if should_cross:
                    decision = final_cross_decision(
                        ask=ask,
                        model_prob=model_prob,
                        min_edge=v2cfg.V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE,
                    )
                    if decision.action == "cross" and decision.price is not None:
                        if float(decision.price) <= current_price + 1e-9:
                            log.info(
                                "D1 YES lotto reval: cancelling stale order %s because final cross "
                                "price %.2f is not above current %.2f",
                                order.get("id"),
                                float(decision.price),
                                current_price,
                            )
                            await _cancel_and_count(order, v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE)
                            continue
                        remaining_usd = self._d1_yes_lotto_remaining_usd(
                            order,
                            filled_shares=filled_shares,
                            current_price=current_price,
                            target_price=float(decision.price),
                        )
                        if remaining_usd < v2cfg.V2_D1_YES_LOTTO_MIN_TICKET_USD:
                            reason = (
                                v2cfg.V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL
                                if filled_shares > 0
                                else v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE
                            )
                            await _cancel_and_count(order, reason)
                            continue
                        replacement_reject = self._d1_yes_lotto_replacement_reject_reason(
                            order, remaining_usd
                        )
                        if replacement_reject is not None:
                            await _cancel_and_count(order, replacement_reject)
                            continue
                        replacement = self._build_d1_yes_lotto_replacement_signal(
                            order=order,
                            current_edge=float(current_edge),
                            model_prob=model_prob,
                            next_price=float(decision.price),
                            remaining_usd=remaining_usd,
                            execution_stage=v2cfg.V2_D1_YES_LOTTO_STAGE_CROSS,
                        )
                        replacement_order = await self.on_signal(replacement)
                        if replacement_order is not None:
                            stats["crossed"] += 1
                        else:
                            stats["errors"] += 1
                        continue
                    await _cancel_and_count(
                        order,
                        decision.terminal_reason or v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE,
                    )
                    continue

                decision = next_passive_price(
                    current_price=current_price,
                    bid=bid,
                    ask=ask,
                    model_prob=model_prob,
                    min_edge=v2cfg.V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE,
                    tick=v2cfg.V2_D1_YES_LOTTO_ESCALATION_TICK_STEP,
                    repost_count=repost_count,
                )
                if decision.action == "repost" and decision.price is not None:
                    remaining_usd = self._d1_yes_lotto_remaining_usd(
                        order,
                        filled_shares=filled_shares,
                        current_price=current_price,
                        target_price=float(decision.price),
                    )
                    if remaining_usd < v2cfg.V2_D1_YES_LOTTO_MIN_TICKET_USD:
                        reason = (
                            v2cfg.V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL
                            if filled_shares > 0
                            else v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE
                        )
                        await _cancel_and_count(order, reason)
                        continue
                    replacement_reject = self._d1_yes_lotto_replacement_reject_reason(
                        order, remaining_usd
                    )
                    if replacement_reject is not None:
                        await _cancel_and_count(order, replacement_reject)
                        continue
                    stage = decision.stage or (
                        f"{v2cfg.V2_D1_YES_LOTTO_STAGE_IMPROVE}_{repost_count + 1}"
                    )
                    replacement = self._build_d1_yes_lotto_replacement_signal(
                        order=order,
                        current_edge=float(current_edge),
                        model_prob=model_prob,
                        next_price=float(decision.price),
                        remaining_usd=remaining_usd,
                        execution_stage=stage,
                    )
                    replacement_order = await self.on_signal(replacement)
                    if replacement_order is not None:
                        stats["reposted"] += 1
                    else:
                        stats["errors"] += 1
                    continue
                if decision.action == "cancel":
                    await _cancel_and_count(
                        order,
                        decision.terminal_reason or v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE,
                    )
                    continue
                if remaining_usd_at_current < v2cfg.V2_D1_YES_LOTTO_MIN_TICKET_USD:
                    reason = (
                        v2cfg.V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL
                        if filled_shares > 0
                        else v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE
                    )
                    await _cancel_and_count(order, reason)
                    continue
                stats["kept"] += 1
            except Exception:
                log.exception("D1 YES lotto reval: error checking order %s", order.get("id"))
                stats["errors"] += 1

        return stats

    async def revalidate_open_orders(self) -> dict:
        """Revalidate all open unfilled orders. Cancel stale or edge-gone orders.

        Called every signal cycle (~15 min). Returns stats dict.

        Checks (in order):
        1. TTL — order older than ORDER_TTL_{LIVE,DRY}_S
        2. D-0 peak cutoff — D-0 order past 3pm local time
        3. Edge check — current edge < ORDER_MIN_EDGE or flipped direction
        """
        stats = {"checked": 0, "cancelled": 0, "kept": 0, "errors": 0, "reposted": 0}

        try:
            orders = await asyncio.to_thread(self._get_open_unfilled_orders)
        except Exception:
            log.warning("Reval: failed to load open orders")
            stats["errors"] += 1
            return stats

        if not orders:
            return stats

        now = datetime.now(timezone.utc)
        ttl = v2cfg.ORDER_TTL_LIVE_S if self.mode == "live" else v2cfg.ORDER_TTL_DRY_S
        min_edge = v2cfg.ORDER_MIN_EDGE

        for order in orders:
            stats["checked"] += 1

            try:
                if self._is_live_d0_xgb_order(order):
                    stats["kept"] += 1
                    continue
                if (
                    self._is_live_d1_yes_lotto_order(order)
                    and order.get("status") == OrderState.SENT.value
                    and not order.get("clob_order_id")
                ):
                    stats["kept"] += 1
                    continue
                if (
                    self._is_live_d1_yes_lotto_order(order)
                    and v2cfg.V2_D1_YES_LOTTO_ESCALATION_ENABLED
                ):
                    stats["kept"] += 1
                    continue

                # 1. TTL check
                created_str = order.get("created_at", "")
                if created_str:
                    try:
                        created = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
                        if created.tzinfo is None:
                            created = created.replace(tzinfo=timezone.utc)
                        age_s = (now - created).total_seconds()
                        order_ttl = self._revalidation_ttl_for_order(order, ttl)
                        if age_s > order_ttl:
                            if await self._cancel_order(order, f"ttl_expired ({age_s / 60:.1f}m)"):
                                stats["cancelled"] += 1
                            else:
                                stats["errors"] += 1
                            continue
                    except (ValueError, TypeError):
                        pass  # Unparseable timestamp — skip TTL check

                # 2. D-0 peak cutoff (cancel D-0 orders past 3pm local)
                lead = order.get("lead_hours")
                if lead is not None and lead <= 12:
                    city = order["city"]
                    import config as app_cfg

                    city_cfg = app_cfg.CITIES.get(city, {})
                    tz_str = city_cfg.get("tz", "UTC")
                    try:
                        from zoneinfo import ZoneInfo

                        local_now = now.astimezone(ZoneInfo(tz_str))
                        if local_now.hour >= v2cfg.ORDER_D0_CUTOFF_H:
                            if await self._cancel_order(
                                order, f"past_d0_peak (local {local_now.hour}:00)"
                            ):
                                stats["cancelled"] += 1
                            else:
                                stats["errors"] += 1
                            continue
                    except Exception:
                        pass  # Timezone error — skip this check

                # 3. Edge check — recompute current edge
                live_d1_d2_no_order = self._is_live_d1_d2_no_order(order)
                if live_d1_d2_no_order:
                    try:
                        order_price = float(order.get("price"))
                    except (TypeError, ValueError):
                        if await self._cancel_order(order, "price_unavailable_live_no"):
                            stats["cancelled"] += 1
                        else:
                            stats["errors"] += 1
                        continue
                    if not math.isfinite(order_price):
                        if await self._cancel_order(order, "price_unavailable_live_no"):
                            stats["cancelled"] += 1
                        else:
                            stats["errors"] += 1
                        continue

                current_edge = await self._get_current_edge(
                    order["city"], order["market_date"], order["bucket"], order["side"]
                )

                order_min_edge = self._revalidation_min_edge_for_order(order, min_edge)
                if current_edge is None and live_d1_d2_no_order:
                    if await self._cancel_order(order, "edge_unavailable_live_no"):
                        stats["cancelled"] += 1
                    else:
                        stats["errors"] += 1
                    continue
                if current_edge is not None and not math.isfinite(current_edge):
                    if live_d1_d2_no_order:
                        if await self._cancel_order(order, "edge_unavailable_live_no"):
                            stats["cancelled"] += 1
                        else:
                            stats["errors"] += 1
                        continue
                    current_edge = None

                if current_edge is not None:
                    # Edge flipped direction (was positive, now negative)
                    original_edge = order.get("edge") or 0
                    if original_edge > 0 and current_edge < 0:
                        if await self._cancel_order(
                            order, f"edge_flipped ({original_edge:.1%} → {current_edge:.1%})"
                        ):
                            stats["cancelled"] += 1
                        else:
                            stats["errors"] += 1
                        continue

                    # Edge below minimum threshold
                    edge_below_min = (
                        current_edge <= order_min_edge
                        if live_d1_d2_no_order
                        else abs(current_edge) < order_min_edge
                    )
                    if edge_below_min:
                        if await self._cancel_order(
                            order,
                            f"edge_gone ({current_edge:.1%} <= {order_min_edge:.0%})",
                        ):
                            stats["cancelled"] += 1
                        else:
                            stats["errors"] += 1
                        continue

                # If we get here, order is still valid
                stats["kept"] += 1

            except Exception:
                log.warning("Reval: error checking order %d", order["id"])
                stats["errors"] += 1

        if stats["checked"] > 0:
            log.info(
                "REVALIDATION: checked=%d cancelled=%d kept=%d errors=%d (mode=%s)",
                stats["checked"],
                stats["cancelled"],
                stats["kept"],
                stats["errors"],
                self.mode,
            )

        return stats

    async def order_revalidation_loop(self, interval_s: int | None = None):
        """Async task: revalidate open orders every signal cycle.

        Runs indefinitely. Catches all exceptions to prevent task death.
        """
        if interval_s is None:
            interval_s = v2cfg.ORDER_REVAL_INTERVAL_S

        log.info("Order revalidation starting (mode=%s, interval=%ds)", self.mode, interval_s)

        while True:
            try:
                await asyncio.sleep(interval_s)
                await self.revalidate_open_orders()
            except asyncio.CancelledError:
                log.info("Order revalidation cancelled (mode=%s)", self.mode)
                break
            except Exception:
                log.exception(
                    "Order revalidation error (mode=%s) — will retry next cycle", self.mode
                )

    async def d1_yes_lotto_revalidation_loop(self, interval_s: int | None = None):
        """Fast lifecycle loop for live D1 YES lotto orders."""
        if self.mode != "live":
            log.info("D1 YES lotto revalidation skipped (mode=%s)", self.mode)
            return
        if interval_s is None:
            interval_s = v2cfg.V2_D1_YES_LOTTO_REVAL_INTERVAL_S
        log.info("D1 YES lotto revalidation starting (interval=%ds)", interval_s)
        while True:
            try:
                await asyncio.sleep(interval_s)
                await self.revalidate_d1_yes_lotto_orders()
            except asyncio.CancelledError:
                log.info("D1 YES lotto revalidation cancelled")
                break
            except Exception:
                log.exception("D1 YES lotto revalidation loop error — will retry")

    async def d0_xgb_revalidation_loop(self, interval_s: int | None = None):
        """Fast lifecycle loop for live D0 XGB running-max orders."""
        if self.mode != "live":
            log.info("D0 XGB revalidation skipped (mode=%s)", self.mode)
            return
        if interval_s is None:
            interval_s = v2cfg.V2_D0_XGB_REVAL_INTERVAL_S
        log.info("D0 XGB revalidation starting (interval=%ds)", interval_s)
        while True:
            try:
                await asyncio.sleep(interval_s)
                await self.revalidate_d0_xgb_orders()
            except asyncio.CancelledError:
                log.info("D0 XGB revalidation cancelled")
                break
            except Exception:
                log.exception("D0 XGB revalidation loop error — will retry")
