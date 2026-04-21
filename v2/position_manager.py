"""V2 Position Manager (#32).

Creates positions from filled orders. Assigns hybrid exit strategy based on
segment classification. Resolves positions at binary outcome.

Exit strategy (expanded 2026-03-26, H19 Apr 17, TP sweep Apr 18, BBO-corrected Apr 19):
  - yes_lotto: YES + <10¢ → trailing TP at 4x activation
  - yes_edge_5_plus: YES + edge ≥5% → trailing TP at 2.0x (sweep: PF 1.04→1.24)
  - no_core: NO + 10-50¢ → hold (BBO-corrected sweep: $0 delta, spread consumes gain)
  - no_mid: NO + 50-70¢ → hold (BBO-corrected sweep: -$327 delta at live 1.05x — disabled)
  - no_expensive: NO + 70¢+ → hold (BBO-corrected sweep: -$542 delta at 1.2x — disabled)
  - hold: everything else → hold to binary resolution ($1 or $0)

Compounding handled separately (Story 16).
"""

import logging
import os
import sqlite3
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn
from split_db_reads import load_market_snapshot_winners, load_wu_station_actuals
from v2.tp_event_log import record_tp_event

log = logging.getLogger(__name__)


def _check_bucket_match(short_label: str, actual_temp: float, is_celsius: bool) -> bool:
    """Check if actual temp falls in a short bucket label.

    Short labels: "60-61", "≤35", "≥68", "14°C", "≤9°C", "≥21°C"
    """
    import re

    label = short_label.strip()

    # "≤N" or "≤N°C" — at or below
    m = re.match(r"[≤<]=?\s*(-?\d+)", label)
    if m:
        return actual_temp <= int(m.group(1))

    # "≥N" or "≥N°C" — at or above
    m = re.match(r"[≥>]=?\s*(-?\d+)", label)
    if m:
        return actual_temp >= int(m.group(1))

    # "N-M" or "N-M°C" — range (inclusive both ends)
    m = re.match(r"(-?\d+)-(-?\d+)", label)
    if m:
        return int(m.group(1)) <= actual_temp <= int(m.group(2))

    # "N°C" — exact (1°C bucket, matches if temp rounds to N)
    m = re.match(r"(-?\d+)°C", label)
    if m:
        return round(actual_temp) == int(m.group(1))

    log.warning("Unparseable bucket label for resolution: '%s'", short_label)
    return False


# ── Exit Strategy Config (from WAVE7_DESIGN.md) ──────────────

EXIT_RULES = {
    # segment_name: (activation_mult, pullback_pct, take_pct)
    "yes_edge_5_plus": (
        2.0,
        0.15,
        0.75,
    ),  # YES + edge ≥5% — 2.0x optimal (sweep: PF 1.04→1.24, Sharpe 0.22→1.25, +$108 delta on 47 positions)
    "yes_lotto": (
        4.0,
        0.15,
        0.75,
    ),  # YES + lotto <10¢ — 4x optimal (BBO-corrected sweep: +$1,273 delta, PF 2.35→6.15; 3x gave $904)
    # NO segments: all held to binary resolution. BBO-corrected sweep (Apr 19) shows spread at
    # exit consumes the entire theoretical gain at every activation threshold:
    #   no_core 1.5x: $0 delta (18 positions — neutral, but threshold prevents activation)
    #   no_mid  1.05x: -$327 delta on 315 positions (was live — disabled Apr 19)
    #   no_expensive 1.2x: -$542 delta on 547 positions (disabled Apr 19)
    # Entries kept so existing DB positions keep their exit_strategy label but tp_activation is NULL.
    "no_core": (None, 0.15, 0.75),
    "no_mid": (None, 0.15, 0.75),
    "no_expensive": (None, 0.15, 0.75),
    # Safety fallback: conservative TP for any position that bypasses primary segments.
    # Should never fire under normal operation (MIN_EDGE=5% prevents the gap case).
    # Dead-man's switch: if it fires, something unexpected happened — still protected.
    "safety": (2.0, 0.20, 0.75),  # 2x activation, 20% pullback (conservative)
    # Legacy names (positions created before this change still reference them)
    "yes_edge_5_10": (2.0, 0.15, 0.75),  # Legacy: matches yes_edge_5_plus (was 3.0, updated Apr 18)
    "yes_lotto_tail": (3.0, 0.15, 0.75),  # Legacy name, same as yes_lotto
    "hold": (2.0, 0.20, 0.75),  # Backward compat: treat old "hold" as safety
}

# Default: safety fallback with conservative TP for newly opened positions that do not
# match a primary segment. Post-TP holdbacks are represented separately by null TP fields.
DEFAULT_EXIT = "safety"
POST_TP_HOLDBACK_STRATEGY = "tp_hold"

# Stop-loss: DISABLED for most segments. Shallow SL (<50%) destroys value — binary markets
# dip through 30% before resolving to $1. SL 30%: -$23K vs hold +$51K.
#
# Deep SL: DISABLED (2026-03-26). Implemented at 80% for no_expensive, but real-time
# checking every 5 min catches intraday dips that V1 simulation (end-of-day snapshots)
# missed. 35 SL triggers, 77% would have won if held. -$287 drag > entire realized P&L.
# Binary weather markets: positions dip to 1¢ intraday then recover to $1 on resolution.
# Constant kept for reference; check_deep_stop_loss() exists but is not called from lifecycle.
NO_EXPENSIVE_SL_PCT = 0.80  # NOT ACTIVE — lifecycle loop does not call check_deep_stop_loss()

# Price-based resolution: close winners early when market price confirms outcome
# YES token >= this → treat as won. NO token <= (1 - this) → treat as won.
PRICE_RESOLVED_THRESHOLD = 0.97


# ── Segment Classification ───────────────────────────────────


def classify_exit_segment(side: str, edge: float, price: float, bucket: str) -> str:
    """Classify an order into an exit strategy segment.

    Args:
        side: "YES" or "NO"
        edge: absolute edge value
        price: entry price (token cost)
        bucket: bucket label (e.g., "≥50", "14°C", "42-43")

    Returns:
        Segment name for EXIT_RULES lookup.
    """
    abs_edge = abs(edge) if edge else 0
    is_lotto = price < 0.10
    is_core = 0.10 <= price < 0.50
    is_mid = 0.50 <= price < 0.70
    is_expensive = price >= 0.70

    # YES + lotto (<10¢, any bucket) → trail 3x
    if side == "YES" and is_lotto:
        return "yes_lotto"

    # YES + edge ≥5% → trail 2x (sweep: PF 1.04→1.24, +$108 delta)
    if side == "YES" and abs_edge >= 0.05:
        return "yes_edge_5_plus"

    # NO + core (10-50¢) → trail 1.5x
    if side == "NO" and is_core:
        return "no_core"

    # NO + mid (50-70¢) → trail 1.05x (sweep: PF 0.94→1.17, +$346 delta on 287 positions)
    if side == "NO" and is_mid:
        return "no_mid"

    # NO + expensive (70¢+) → trail 1.2x (TP not beneficial — zero activations in sweep)
    if side == "NO" and is_expensive:
        return "no_expensive"

    return DEFAULT_EXIT


def get_exit_config(segment: str) -> dict:
    """Get exit strategy config for a segment.

    Returns dict with:
        strategy: "trailing_tp" or "hold"
        tp_activation: activation multiplier (e.g., 3.0)
        tp_pullback: pullback percentage (e.g., 0.15)
        tp_take_pct: take percentage (e.g., 0.75)
    """
    if segment in EXIT_RULES:
        act, pb, take = EXIT_RULES[segment]
        return {
            "strategy": "trailing_tp",
            "tp_activation": act,
            "tp_pullback": pb,
            "tp_take_pct": take,
        }
    # Unknown segment — use safety fallback for new positions.
    log.warning("Unknown exit segment '%s' — using safety fallback TP (2.0x, 20%%)", segment)
    act, pb, take = EXIT_RULES["safety"]
    return {
        "strategy": "trailing_tp",
        "tp_activation": act,
        "tp_pullback": pb,
        "tp_take_pct": take,
    }


# ── Position Manager ─────────────────────────────────────────


class PositionManager:
    """Creates and manages positions from filled orders."""

    def __init__(self, mode: str = "dry", redis=None, exchange=None):
        self.mode = mode
        self.redis = redis
        self.exchange = exchange
        self._exit_order_submitter: Callable[..., dict | None] | None = None

    def set_exit_order_submitter(self, submitter: Callable[..., dict | None]):
        """Attach a synchronous tracked-exit submitter from the OMS layer."""
        self._exit_order_submitter = submitter

    def _record_tp_event(
        self,
        conn: sqlite3.Connection,
        pos: sqlite3.Row,
        *,
        event_type: str,
        trigger_source: str,
        current_yes_price: float,
        current_price: float,
        peak_price: float | None,
        activation: float | None,
        pullback: float | None,
        take_pct: float | None,
        order_id: int | None = None,
        exit_reason: str | None = None,
        order_status: str | None = None,
        ts: str | None = None,
    ):
        record_tp_event(
            pos,
            event_type=event_type,
            trigger_source=trigger_source,
            current_price=current_price,
            current_yes_price=current_yes_price,
            peak_price=peak_price,
            activation_multiple=activation,
            pullback_pct=pullback,
            take_pct=take_pct,
            order_id=order_id,
            order_status=order_status,
            exit_reason=exit_reason,
            ts=ts,
            conn=conn,
        )

    def _should_execute_trailing_exit(self, pos: sqlite3.Row) -> bool:
        """Return whether a triggered TP should submit a tracked exit order now.

        Live TP execution is limited to INTL cities only. Dry/shadow uses the
        segment gate across all regions.

        Enabled segments (Apr 19): yes_lotto, yes_lotto_tail, yes_edge_5_plus.
        NO segments disabled (BBO-corrected sweep shows spread destroys gain).
        TP_EXECUTE_SELLS is the master kill switch for both modes.
        """
        from v2 import config as v2cfg

        if not v2cfg.TP_EXECUTE_SELLS:
            return False
        segment = str(pos["exit_strategy"])
        if self.mode == "live":
            if not config.is_celsius_city(str(pos["city"] or "")):
                return False
            return segment in v2cfg.TP_SHADOW_EXECUTE_SEGMENTS
        if not v2cfg.TP_SHADOW_EXECUTE_ENABLED:
            return False
        return segment in v2cfg.TP_SHADOW_EXECUTE_SEGMENTS

    def _resolve_open_tp_segment(self, pos: sqlite3.Row) -> str | None:
        """Return the current TP segment for an open position, if refreshable."""
        segment = str(pos["exit_strategy"] or "")
        if not segment or segment == POST_TP_HOLDBACK_STRATEGY:
            return None

        side = str(pos["side"] or "").upper()
        if side == "YES":
            if segment in {"yes_lotto", "yes_lotto_tail"}:
                return "yes_lotto"
            if segment in {"yes_edge_5_plus", "yes_edge_5_10"}:
                return "yes_edge_5_plus"
            return segment

        if side == "NO" and segment in {"no_core", "no_mid", "no_expensive"}:
            return classify_exit_segment(
                side="NO",
                edge=0.0,
                price=float(pos["entry_price"] or 0.0),
                bucket=str(pos["bucket"] or ""),
            )

        return segment

    def refresh_open_tp_configs(self) -> int:
        """Refresh open TP positions to the current segment config for this mode."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT id, city, bucket, side, entry_price, exit_strategy,
                          tp_activation, tp_pullback, tp_take_pct,
                          tp_activated, trail_peak
                   FROM v2_positions
                   WHERE status = 'open' AND mode = ?""",
                [self.mode],
            ).fetchall()

            now = datetime.now(timezone.utc).isoformat()
            updates = []
            for pos in rows:
                desired_segment = self._resolve_open_tp_segment(pos)
                if not desired_segment:
                    continue

                desired_cfg = get_exit_config(desired_segment)
                current_segment = str(pos["exit_strategy"] or "")
                current_activation = pos["tp_activation"]
                current_pullback = pos["tp_pullback"]
                current_take_pct = pos["tp_take_pct"]
                current_tp_activated = int(pos["tp_activated"] or 0)
                current_trail_peak = pos["trail_peak"]
                desired_tp_activated = (
                    0 if desired_cfg["tp_activation"] is None else current_tp_activated
                )
                desired_trail_peak = (
                    None if desired_cfg["tp_activation"] is None else current_trail_peak
                )

                if (
                    current_segment == desired_segment
                    and current_activation == desired_cfg["tp_activation"]
                    and current_pullback == desired_cfg["tp_pullback"]
                    and current_take_pct == desired_cfg["tp_take_pct"]
                    and current_tp_activated == desired_tp_activated
                    and current_trail_peak == desired_trail_peak
                ):
                    continue

                updates.append(
                    [
                        desired_segment,
                        desired_cfg["tp_activation"],
                        desired_cfg["tp_pullback"],
                        desired_cfg["tp_take_pct"],
                        desired_trail_peak,
                        desired_tp_activated,
                        now,
                        pos["id"],
                        self.mode,
                    ]
                )

            if not updates:
                return 0

            conn.executemany(
                """UPDATE v2_positions
                   SET exit_strategy = ?,
                       tp_activation = ?,
                       tp_pullback = ?,
                       tp_take_pct = ?,
                       trail_peak = ?,
                       tp_activated = ?,
                       updated_at = ?
                   WHERE id = ? AND status = 'open' AND mode = ?""",
                updates,
            )
            conn.commit()
            log.info("TP config refresh: updated %d open %s positions", len(updates), self.mode)
            return len(updates)
        except Exception:
            log.exception("Failed to refresh open TP configs for mode=%s", self.mode)
            return 0
        finally:
            if conn:
                conn.close()

    def create_position(self, order: dict) -> int | None:
        """Create a position from a filled order.

        Assigns exit strategy based on segment classification.
        Returns position ID or None on failure.
        Deduplicates: if a position already exists for this order_id + mode, returns
        the existing position ID instead of creating a duplicate.
        """
        if order.get("id") is None:
            log.error("create_position called with order_id=None — aborting")
            return None

        segment = classify_exit_segment(
            side=order.get("side", ""),
            edge=order.get("edge", 0),
            price=order.get("price", 0),
            bucket=order.get("bucket", ""),
        )
        exit_cfg = get_exit_config(segment)

        now = datetime.now(timezone.utc).isoformat()
        entry_price = order.get("price", 0)
        shares = order.get("shares", 0)
        cost_basis = entry_price * shares

        conn = None
        try:
            conn = get_conn("trading")

            # Dedup: check if position already exists for this order
            existing = conn.execute(
                "SELECT id FROM v2_positions WHERE order_id = ? AND mode = ?",
                [order.get("id"), order.get("mode", "dry")],
            ).fetchone()
            if existing:
                log.debug(
                    "Position already exists for order %d (pos=%d), skipping duplicate",
                    order.get("id", 0),
                    existing[0],
                )
                return existing[0]

            cur = conn.execute(
                """INSERT INTO v2_positions
                (order_id, city, market_date, bucket, side, entry_price, shares,
                 cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
                 trail_peak, tp_activated, status, mode, clob_token_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'open', ?, ?, ?, ?)""",
                [
                    order.get("id"),
                    order.get("city", ""),
                    order.get("market_date", ""),
                    order.get("bucket", ""),
                    order.get("side", ""),
                    entry_price,
                    shares,
                    cost_basis,
                    segment,
                    exit_cfg["tp_activation"],
                    exit_cfg["tp_pullback"],
                    exit_cfg["tp_take_pct"],
                    entry_price if exit_cfg["tp_activation"] is not None else None,
                    order.get("mode", "dry"),
                    order.get("clob_token_id", ""),
                    now,
                    now,
                ],
            )
            conn.commit()
            pos_id = cur.lastrowid

            log.info(
                "Position created: %s %s %s %s, entry=%.3f, shares=%.0f, exit=%s%s",
                order.get("city"),
                order.get("market_date"),
                order.get("bucket"),
                order.get("side"),
                entry_price,
                shares,
                segment,
                f" (act={exit_cfg['tp_activation']}x)" if exit_cfg["tp_activation"] else "",
            )
            return pos_id

        except Exception:
            log.exception("Failed to create position for order %s", order.get("id"))
            return None
        finally:
            if conn:
                conn.close()

    def augment_position(
        self,
        position_id: int,
        additional_shares: float,
        fill_price: float,
    ) -> bool:
        """Add shares from an incremental BUY fill to an existing position.

        Updates shares, cost_basis, and updated_at. Does NOT change entry_price
        (used for TP activation — changing it mid-position would break exit logic).

        Returns True on success, False on failure.
        """
        if additional_shares <= 0:
            log.warning("augment_position: ignoring non-positive shares %.4f", additional_shares)
            return False

        conn = None
        try:
            conn = get_conn("trading")
            conn.execute("PRAGMA busy_timeout=5000")

            # Atomic UPDATE — no read-then-write race with ExitMonitor
            conn.execute(
                """UPDATE v2_positions
                SET shares = shares + ?,
                    cost_basis = cost_basis + (? * ?),
                    updated_at = ?
                WHERE id = ? AND status = 'open'""",
                [
                    additional_shares,
                    additional_shares,
                    fill_price,
                    datetime.now(timezone.utc).isoformat(),
                    position_id,
                ],
            )
            if conn.total_changes == 0:
                log.error("augment_position: position %d not found or not open", position_id)
                return False

            conn.commit()

            # Read back for logging
            row = conn.execute(
                "SELECT shares, cost_basis FROM v2_positions WHERE id = ?",
                [position_id],
            ).fetchone()
            log.info(
                "augment_position: pos %d += %.1f shares @ %.3f → total %.1f shares, $%.2f cost",
                position_id,
                additional_shares,
                fill_price,
                row[0] if row else 0,
                row[1] if row else 0,
            )
            return True
        except Exception:
            log.exception("augment_position failed for position %d", position_id)
            return False
        finally:
            if conn:
                conn.close()

    def apply_exit_fill(
        self,
        order_id: int,
        position_id: int,
        shares_filled: float,
        fill_price: float,
        exit_reason: str,
    ) -> dict | None:
        """Apply a tracked SELL fill against an open position."""
        if shares_filled <= 0:
            return None

        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row
            pos = conn.execute(
                "SELECT * FROM v2_positions WHERE id = ? AND status = 'open' AND mode = ?",
                [position_id, self.mode],
            ).fetchone()
            if not pos:
                log.warning(
                    "apply_exit_fill: position %d not found/open for order %d",
                    position_id,
                    order_id,
                )
                return None

            current_shares = float(pos["shares"] or 0)
            if current_shares <= 0:
                return None

            realized_shares = min(float(shares_filled), current_shares)
            cost_fraction = float(pos["cost_basis"] or 0) * (realized_shares / current_shares)
            realized_pnl = (realized_shares * fill_price) - cost_fraction
            shares_remaining = max(0.0, current_shares - realized_shares)
            cost_remaining = max(0.0, float(pos["cost_basis"] or 0) - cost_fraction)
            now = datetime.now(timezone.utc).isoformat()

            if shares_remaining <= 1e-6:
                conn.execute(
                    """UPDATE v2_positions
                    SET shares = 0,
                        cost_basis = 0,
                        status = 'closed',
                        exit_price = ?,
                        exit_ts = ?,
                        pnl = COALESCE(pnl, 0) + ?,
                        resolution_source = ?,
                        tp_activated = 0,
                        trail_peak = NULL,
                        updated_at = ?
                    WHERE id = ? AND status = 'open'""",
                    [fill_price, now, round(realized_pnl, 2), exit_reason, now, position_id],
                )
            else:
                conn.execute(
                    """UPDATE v2_positions
                    SET shares = ?,
                        cost_basis = ?,
                        exit_strategy = ?,
                        tp_activation = NULL,
                        tp_pullback = NULL,
                        tp_take_pct = NULL,
                        tp_activated = 0,
                        trail_peak = NULL,
                        pnl = COALESCE(pnl, 0) + ?,
                        updated_at = ?
                    WHERE id = ? AND status = 'open'""",
                    [
                        shares_remaining,
                        cost_remaining,
                        POST_TP_HOLDBACK_STRATEGY,
                        round(realized_pnl, 2),
                        now,
                        position_id,
                    ],
                )

            conn.commit()

            log.warning(
                "Tracked exit fill: order %d pos=%d %s %s %s %.0f @ %.3f P&L=$%+.2f remaining=%.0f",
                order_id,
                position_id,
                pos["city"],
                pos["bucket"],
                pos["side"],
                realized_shares,
                fill_price,
                realized_pnl,
                shares_remaining,
            )
            return {
                "position_id": position_id,
                "city": pos["city"],
                "bucket": pos["bucket"],
                "side": pos["side"],
                "shares_filled": realized_shares,
                "shares_remaining": shares_remaining,
                "realized_pnl": round(realized_pnl, 2),
                "closed": shares_remaining <= 1e-6,
            }
        except Exception:
            log.exception(
                "Failed to apply exit fill for order %d position %d", order_id, position_id
            )
            return None
        finally:
            if conn:
                conn.close()

    def _has_active_exit_order(
        self, conn: sqlite3.Connection, position_id: int, exit_reason: str
    ) -> bool:
        row = conn.execute(
            """SELECT 1 FROM v2_orders
            WHERE source_position_id = ? AND exit_reason = ? AND mode = ?
              AND order_action = 'SELL'
              AND status IN ('new', 'sent', 'acked', 'partial')
            LIMIT 1""",
            [position_id, exit_reason, self.mode],
        ).fetchone()
        return row is not None

    def _submit_trailing_exit_order(
        self,
        conn: sqlite3.Connection,
        pos: sqlite3.Row,
        current_price: float,
        take_pct: float,
    ) -> dict | None:
        if self._exit_order_submitter is None:
            log.error(
                "TP exit triggered with no tracked-exit submitter: pos=%d %s %s",
                pos["id"],
                pos["city"],
                pos["bucket"],
            )
            return None
        if self._has_active_exit_order(conn, pos["id"], "tp_trailing"):
            return None
        try:
            return self._exit_order_submitter(
                dict(pos),
                exit_price=current_price,
                take_pct=take_pct,
                exit_reason="tp_trailing",
            )
        except Exception:
            log.exception("Failed to submit tracked TP exit order for position %d", pos["id"])
            return None

    def resolve_position(
        self, position_id: int, won: bool, resolution_source: str = "wu", conn=None
    ) -> float | None:
        """Resolve a position at binary outcome.

        Args:
            position_id: v2_positions.id
            won: True if the bucket resolved as winner ($1/share), False ($0)
            resolution_source: "polymarket" (WebSocket event) or "wu" (WU daily temps)
            conn: Optional existing DB connection (avoids nested connections)

        Returns:
            P&L amount, or None on failure.
        """
        own_conn = conn is None
        try:
            if own_conn:
                conn = get_conn("trading")
                conn.row_factory = sqlite3.Row
            pos = conn.execute("SELECT * FROM v2_positions WHERE id = ?", [position_id]).fetchone()

            if not pos:
                log.warning("Position %d not found for resolution", position_id)
                return None

            if pos["status"] != "open":
                log.warning(
                    "Position %d already %s, skipping resolution", position_id, pos["status"]
                )
                return None

            shares = pos["shares"]
            cost_basis = pos["cost_basis"]
            entry_price = pos["entry_price"]
            resolution_price = 1.0 if won else 0.0
            raw_pnl = (resolution_price * shares) - cost_basis

            # H4: Fee accounting — Polymarket fee = shares * feeRate * p * (1-p)
            # Taker fee 5% on weather markets, makers pay 0%.
            # Conservative: assume taker on entry (passive limit may get maker).
            fee_rate = 0.05
            entry_fee = shares * fee_rate * entry_price * (1 - entry_price)
            pnl = raw_pnl - entry_fee

            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """UPDATE v2_positions
                SET status = 'closed', exit_price = ?, exit_ts = ?,
                    pnl = COALESCE(pnl, 0) + ?, resolution_source = ?, updated_at = ?
                WHERE id = ? AND status = 'open'""",
                [resolution_price, now, round(pnl, 2), resolution_source, now, position_id],
            )
            if own_conn:
                conn.commit()

            log.info(
                "Position resolved: %s %s %s %s → %s, P&L=$%+.0f",
                pos["city"],
                pos["market_date"],
                pos["bucket"],
                pos["side"],
                "WON" if won else "LOST",
                pnl,
            )
            return pnl

        except Exception:
            log.exception("Failed to resolve position %d", position_id)
            return None
        finally:
            if own_conn and conn:
                conn.close()

    def check_trailing_exits(self, price_map: dict) -> list[dict]:
        """Check all open trailing positions against current prices.

        Args:
            price_map: {(city, market_date, bucket_short): current_yes_price}

        Returns:
            List of exit events: [{position_id, exit_price, shares_sold, pnl}]
        """
        if self.mode == "live":
            # Live TP must only arm/trigger from the executable bid-driven ExitMonitor path.
            # The batch lifecycle fallback uses snapshot `pm:market` prices, which can exceed
            # executable bids and falsely arm YES lotto positions.
            return []

        conn = None
        exits = []
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            # Get all open positions with trailing TP config (scoped to mode)
            positions = conn.execute(
                """SELECT p.* FROM v2_positions p
                WHERE status = 'open' AND mode = ? AND exit_strategy != 'hold'
                  AND tp_activation IS NOT NULL""",
                [self.mode],
            ).fetchall()

            now = datetime.now(timezone.utc).isoformat()

            for pos in positions:
                try:
                    key = (pos["city"], pos["market_date"], pos["bucket"])
                    current_yes = price_map.get(key)
                    if current_yes is None:
                        continue

                    # Token price depends on side
                    if pos["side"] == "YES":
                        current_price = current_yes
                    else:
                        current_price = 1.0 - current_yes

                    entry = pos["entry_price"]
                    activation = pos["tp_activation"]
                    pullback = pos["tp_pullback"]
                    take_pct = pos["tp_take_pct"]
                    trail_peak = pos["trail_peak"]
                    tp_activated = pos["tp_activated"]

                    # Check activation
                    if not tp_activated and current_price >= entry * activation:
                        # ACTIVATE trailing
                        conn.execute(
                            "UPDATE v2_positions SET tp_activated = 1, trail_peak = ?, updated_at = ? WHERE id = ? AND status = 'open'",
                            [current_price, now, pos["id"]],
                        )
                        tp_activated = 1
                        trail_peak = current_price
                        log.info(
                            "TRAILING TP ACTIVATED: %s %s %s %s @ %.3f (entry=%.3f, act=%.1fx)",
                            pos["city"],
                            pos["market_date"],
                            pos["bucket"],
                            pos["side"],
                            current_price,
                            entry,
                            activation,
                        )
                        self._record_tp_event(
                            conn,
                            pos,
                            event_type="activation",
                            trigger_source="batch",
                            current_yes_price=current_yes,
                            current_price=current_price,
                            peak_price=trail_peak,
                            activation=activation,
                            pullback=pullback,
                            take_pct=take_pct,
                            ts=now,
                        )

                    if tp_activated:
                        # Update peak
                        if current_price > trail_peak:
                            trail_peak = current_price
                            conn.execute(
                                "UPDATE v2_positions SET trail_peak = ?, updated_at = ? WHERE id = ? AND status = 'open'",
                                [trail_peak, now, pos["id"]],
                            )
                            self._record_tp_event(
                                conn,
                                pos,
                                event_type="peak",
                                trigger_source="batch",
                                current_yes_price=current_yes,
                                current_price=current_price,
                                peak_price=trail_peak,
                                activation=activation,
                                pullback=pullback,
                                take_pct=take_pct,
                                ts=now,
                            )

                        # Check pullback
                        pullback_threshold = trail_peak * (1 - pullback)
                        if current_price <= pullback_threshold:
                            # TRIGGER: sell take_pct of shares
                            # ExitMonitor path (#76): current_price = best_bid (realistic sell price)
                            # Batch lifecycle path: current_price = snapshot mid (less accurate fallback)
                            # Live mode: route through OMS → LimitWithEscalation SELL (#77)
                            if not self._should_execute_trailing_exit(pos):
                                # Shadow mode: log what WOULD happen, don't execute
                                log.info(
                                    "TP SHADOW (no sell): %s %s %s %s — would sell %.0f%% @ %.3f "
                                    "(peak=%.3f, pullback=%.0f%%)",
                                    pos["city"],
                                    pos["market_date"],
                                    pos["bucket"],
                                    pos["side"],
                                    take_pct * 100,
                                    current_price,
                                    trail_peak,
                                    pullback * 100,
                                )
                            else:
                                conn.commit()
                                exit_order = self._submit_trailing_exit_order(
                                    conn,
                                    pos,
                                    current_price,
                                    take_pct,
                                )
                                if exit_order:
                                    self._record_tp_event(
                                        conn,
                                        pos,
                                        event_type="exit_order",
                                        trigger_source="batch",
                                        current_yes_price=current_yes,
                                        current_price=current_price,
                                        peak_price=trail_peak,
                                        activation=activation,
                                        pullback=pullback,
                                        take_pct=take_pct,
                                        order_id=exit_order.get("id"),
                                        exit_reason="tp_trailing",
                                        order_status=exit_order.get("status"),
                                    )
                                    exits.append(
                                        {
                                            "position_id": pos["id"],
                                            "city": pos["city"],
                                            "market_date": pos["market_date"],
                                            "bucket": pos["bucket"],
                                            "side": pos["side"],
                                            "exit_price": current_price,
                                            "take_pct": take_pct,
                                            "exit_order_id": exit_order.get("id"),
                                            "peak": trail_peak,
                                        }
                                    )
                                    log.warning(
                                        "TRAILING TP EXIT ORDER: %s %s %s %s — order=%s sell %.0f%% @ %.3f "
                                        "(peak=%.3f, pullback=%.0f%%)",
                                        pos["city"],
                                        pos["market_date"],
                                        pos["bucket"],
                                        pos["side"],
                                        exit_order.get("id"),
                                        take_pct * 100,
                                        current_price,
                                        trail_peak,
                                        pullback * 100,
                                    )

                except Exception:
                    # M11: Per-position safety — one failure must not block remaining positions
                    log.exception(
                        "Failed trailing exit check for position %d (%s %s)",
                        pos["id"],
                        pos.get("city", "?"),
                        pos.get("bucket", "?"),
                    )

            conn.commit()
            return exits

        except Exception:
            log.exception("Failed to check trailing exits")
        finally:
            if conn:
                conn.close()
        return exits

    def check_single_trailing(self, position_id: int, current_yes_price: float) -> dict | None:
        """Check trailing TP for a single position. Called by ExitMonitor on each price tick.

        Args:
            position_id: v2_positions.id
            current_yes_price: Current YES token price from WebSocket mid

        Returns:
            Dict with {activated: bool, exited: bool, city, bucket, side, pnl} or None.
        """
        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            pos = conn.execute(
                """SELECT p.* FROM v2_positions p
                WHERE id = ? AND status = 'open' AND mode = ?
                  AND exit_strategy != 'hold' AND tp_activation IS NOT NULL""",
                [position_id, self.mode],
            ).fetchone()

            if not pos:
                return None

            # Token price depends on side
            if pos["side"] == "YES":
                current_price = current_yes_price
            else:
                current_price = 1.0 - current_yes_price

            entry = pos["entry_price"]
            activation = pos["tp_activation"]
            pullback = pos["tp_pullback"]
            take_pct = pos["tp_take_pct"]
            trail_peak = pos["trail_peak"]
            tp_activated = pos["tp_activated"]

            now = datetime.now(timezone.utc).isoformat()
            result = {
                "city": pos["city"],
                "market_date": pos["market_date"],
                "bucket": pos["bucket"],
                "side": pos["side"],
                "activated": False,
                "exited": False,
                "pnl": 0,
            }

            # Check activation
            if not tp_activated and current_price >= entry * activation:
                conn.execute(
                    "UPDATE v2_positions SET tp_activated = 1, trail_peak = ?, updated_at = ? WHERE id = ? AND status = 'open'",
                    [current_price, now, position_id],
                )
                tp_activated = 1
                trail_peak = current_price
                result["activated"] = True
                log.info(
                    "RT TRAILING TP ACTIVATED: %s %s %s @ %.3f (entry=%.3f, act=%.1fx)",
                    pos["city"],
                    pos["bucket"],
                    pos["side"],
                    current_price,
                    entry,
                    activation,
                )
                self._record_tp_event(
                    conn,
                    pos,
                    event_type="activation",
                    trigger_source="realtime",
                    current_yes_price=current_yes_price,
                    current_price=current_price,
                    peak_price=trail_peak,
                    activation=activation,
                    pullback=pullback,
                    take_pct=take_pct,
                    ts=now,
                )

            if tp_activated:
                # Update peak
                if current_price > trail_peak:
                    trail_peak = current_price
                    conn.execute(
                        "UPDATE v2_positions SET trail_peak = ?, updated_at = ? WHERE id = ? AND status = 'open'",
                        [trail_peak, now, position_id],
                    )
                    self._record_tp_event(
                        conn,
                        pos,
                        event_type="peak",
                        trigger_source="realtime",
                        current_yes_price=current_yes_price,
                        current_price=current_price,
                        peak_price=trail_peak,
                        activation=activation,
                        pullback=pullback,
                        take_pct=take_pct,
                        ts=now,
                    )

                # Check pullback
                pullback_threshold = trail_peak * (1 - pullback)
                if current_price <= pullback_threshold:
                    if not self._should_execute_trailing_exit(pos):
                        # Shadow mode: log what WOULD happen, don't execute
                        log.info(
                            "RT TP SHADOW (no sell): %s %s %s %s — would sell %.0f%% @ %.3f "
                            "(peak=%.3f, pullback=%.0f%%, shares=%.0f, entry=%.3f)",
                            pos["city"],
                            pos["market_date"],
                            pos["bucket"],
                            pos["side"],
                            take_pct * 100,
                            current_price,
                            trail_peak,
                            pullback * 100,
                            pos["shares"],
                            entry,
                        )
                    else:
                        conn.commit()
                        exit_order = self._submit_trailing_exit_order(
                            conn,
                            pos,
                            current_price,
                            take_pct,
                        )
                        if exit_order:
                            self._record_tp_event(
                                conn,
                                pos,
                                event_type="exit_order",
                                trigger_source="realtime",
                                current_yes_price=current_yes_price,
                                current_price=current_price,
                                peak_price=trail_peak,
                                activation=activation,
                                pullback=pullback,
                                take_pct=take_pct,
                                order_id=exit_order.get("id"),
                                exit_reason="tp_trailing",
                                order_status=exit_order.get("status"),
                            )
                            result["exit_order_submitted"] = True
                            log.warning(
                                "RT TRAILING TP EXIT ORDER: %s %s %s — order=%s sell %.0f%% @ %.3f "
                                "(peak=%.3f, pullback=%.0f%%)",
                                pos["city"],
                                pos["bucket"],
                                pos["side"],
                                exit_order.get("id"),
                                take_pct * 100,
                                current_price,
                                trail_peak,
                                pullback * 100,
                            )

            conn.commit()
            return (
                result
                if (result["activated"] or result["exited"] or result.get("exit_order_submitted"))
                else None
            )

        except Exception:
            log.exception("RT trailing check failed for position %d", position_id)
            return None
        finally:
            if conn:
                conn.close()

    def check_single_price_resolution(
        self, position_id: int, current_yes_price: float
    ) -> dict | None:
        """Check if market price confirms winner for a single position.

        Args:
            position_id: v2_positions.id
            current_yes_price: Current YES token price from WebSocket mid

        Returns:
            Dict with {city, bucket, side, pnl, resolution} or None.
        """
        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            pos = conn.execute(
                "SELECT * FROM v2_positions WHERE id = ? AND status = 'open' AND mode = ?",
                [position_id, self.mode],
            ).fetchone()

            if not pos:
                return None

            entry = pos["entry_price"]
            shares = pos["shares"]
            cost = pos["cost_basis"]

            if pos["side"] == "YES":
                current_price = current_yes_price
            else:
                current_price = 1.0 - current_yes_price

            # Price-based resolution: winner confirmed
            won_by_price = False
            if pos["side"] == "YES" and current_yes_price >= PRICE_RESOLVED_THRESHOLD:
                won_by_price = True
            elif pos["side"] == "NO" and current_yes_price <= (1 - PRICE_RESOLVED_THRESHOLD):
                won_by_price = True

            if not won_by_price:
                return None

            exit_pnl = (current_price * shares) - cost
            now = datetime.now(timezone.utc).isoformat()

            conn.execute(
                """UPDATE v2_positions
                SET status = 'closed', exit_price = ?, exit_ts = ?,
                    pnl = COALESCE(pnl, 0) + ?, resolution_source = 'price_resolved',
                    updated_at = ?
                WHERE id = ? AND status = 'open'""",
                [current_price, now, round(exit_pnl, 2), now, position_id],
            )
            conn.commit()

            log.info(
                "RT PRICE RESOLVED: %s %s %s — entry=%.3f exit=%.3f, P&L=$%+.0f",
                pos["city"],
                pos["bucket"],
                pos["side"],
                entry,
                current_price,
                exit_pnl,
            )

            return {
                "position_id": position_id,
                "city": pos["city"],
                "market_date": pos["market_date"],
                "bucket": pos["bucket"],
                "side": pos["side"],
                "entry_price": entry,
                "exit_price": current_price,
                "pnl": round(exit_pnl, 2),
                "resolution": "price_resolved",
            }

        except Exception:
            log.exception("RT price resolution check failed for position %d", position_id)
            return None
        finally:
            if conn:
                conn.close()

    def check_deep_stop_loss(self, price_map: dict) -> list[dict]:
        """Check NO expensive positions for deep stop-loss (80% loss from entry).

        Only applies to no_expensive segment. At 80% loss, the NO token is ~14¢
        (YES at 86%) — position is almost certainly dead. V1 sim: kills 3% of
        winners, saves all losers, net +$482 on 565 orders.

        Args:
            price_map: {(city, market_date, bucket_short): current_yes_price}

        Returns:
            List of SL exit events.
        """
        conn = None
        exits = []
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            positions = conn.execute(
                """SELECT * FROM v2_positions
                WHERE status = 'open' AND mode = ?
                  AND exit_strategy IN ('no_expensive')""",
                [self.mode],
            ).fetchall()

            now = datetime.now(timezone.utc).isoformat()

            for pos in positions:
                key = (pos["city"], pos["market_date"], pos["bucket"])
                current_yes = price_map.get(key)
                if current_yes is None:
                    continue

                current_price = 1.0 - current_yes  # NO token price
                entry = pos["entry_price"]

                # Deep SL: position lost 80%+ of entry value
                if current_price <= entry * (1 - NO_EXPENSIVE_SL_PCT):
                    shares = pos["shares"]
                    cost = pos["cost_basis"]
                    # Dry mode: fill at mid price
                    sl_pnl = (current_price * shares) - cost

                    conn.execute(
                        """UPDATE v2_positions
                        SET status = 'closed', exit_price = ?, exit_ts = ?,
                            pnl = COALESCE(pnl, 0) + ?, resolution_source = 'stop_loss',
                            updated_at = ?
                        WHERE id = ? AND status = 'open'""",
                        [current_price, now, round(sl_pnl, 2), now, pos["id"]],
                    )

                    exits.append(
                        {
                            "position_id": pos["id"],
                            "city": pos["city"],
                            "market_date": pos["market_date"],
                            "bucket": pos["bucket"],
                            "side": pos["side"],
                            "entry_price": entry,
                            "exit_price": current_price,
                            "pnl": round(sl_pnl, 2),
                            "resolution": "stop_loss",
                        }
                    )

                    log.warning(
                        "DEEP SL EXIT: %s %s %s NO — entry=%.3f exit=%.3f (-%d%%), P&L=$%+.0f",
                        pos["city"],
                        pos["market_date"],
                        pos["bucket"],
                        entry,
                        current_price,
                        NO_EXPENSIVE_SL_PCT * 100,
                        sl_pnl,
                    )

            conn.commit()

        except Exception:
            log.exception("Failed to check deep stop-loss")
        finally:
            if conn:
                conn.close()

        return exits

    def check_price_resolution(self, price_map: dict) -> list[dict]:
        """Close positions where market price confirms outcome (>=97%).

        Frees capital without waiting for Polymarket WebSocket or WU data.

        Args:
            price_map: {(city, date, bucket): yes_price} from Redis

        Returns:
            List of price-resolved exits.
        """
        conn = None
        exits = []
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            positions = conn.execute(
                "SELECT * FROM v2_positions WHERE status = 'open' AND mode = ?",
                [self.mode],
            ).fetchall()

            now = datetime.now(timezone.utc).isoformat()

            for pos in positions:
                key = (pos["city"], pos["market_date"], pos["bucket"])
                current_yes = price_map.get(key)
                if current_yes is None:
                    continue

                if pos["side"] == "YES":
                    current_price = current_yes
                else:
                    current_price = 1.0 - current_yes

                entry = pos["entry_price"]
                shares = pos["shares"]
                cost = pos["cost_basis"]

                # Price-based resolution: winner confirmed by market price
                won_by_price = False
                if pos["side"] == "YES" and current_yes >= PRICE_RESOLVED_THRESHOLD:
                    won_by_price = True
                elif pos["side"] == "NO" and current_yes <= (1 - PRICE_RESOLVED_THRESHOLD):
                    won_by_price = True

                if won_by_price:
                    exit_pnl = (current_price * shares) - cost
                    conn.execute(
                        """UPDATE v2_positions
                        SET status = 'closed', exit_price = ?, exit_ts = ?,
                            pnl = COALESCE(pnl, 0) + ?, resolution_source = 'price_resolved', updated_at = ?
                        WHERE id = ? AND status = 'open'""",
                        [current_price, now, round(exit_pnl, 2), now, pos["id"]],
                    )
                    exits.append(
                        {
                            "position_id": pos["id"],
                            "city": pos["city"],
                            "market_date": pos["market_date"],
                            "bucket": pos["bucket"],
                            "side": pos["side"],
                            "entry_price": entry,
                            "exit_price": current_price,
                            "pnl": round(exit_pnl, 2),
                            "resolution": "price_resolved",
                        }
                    )
                    log.info(
                        "PRICE RESOLVED: %s %s %s %s — entry=%.3f exit=%.3f, "
                        "P&L=$%+.0f (market %.1f%% confirms winner)",
                        pos["city"],
                        pos["market_date"],
                        pos["bucket"],
                        pos["side"],
                        entry,
                        current_price,
                        exit_pnl,
                        current_yes * 100 if pos["side"] == "YES" else (1 - current_yes) * 100,
                    )

            conn.commit()

        except Exception:
            log.exception("Failed to check price resolution")
        finally:
            if conn:
                conn.close()

        return exits

    def resolve_expired_positions(self, pm_resolutions: dict = None) -> list[dict]:
        """Resolve open positions. Polymarket resolution first, WU actuals as fallback.

        Resolution priority:
          1. Polymarket WebSocket `market_resolved` event (via Redis pm:resolved:*)
          2. WU daily temps (queries wu_daily for actual max temp)

        This design is modular — additional resolution sources (e.g., Kalshi)
        can be added by extending pm_resolutions with their condition_id mappings.

        Args:
            pm_resolutions: {condition_id: {winning_token_id, winning_outcome, ...}}
                            Pre-fetched from Redis by the async lifecycle loop.

        Returns list of resolution events.
        """
        if pm_resolutions is None:
            pm_resolutions = {}

        conn = None
        resolutions = []
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()

            # Get open positions for past dates (scoped to mode)
            positions = conn.execute(
                """SELECT p.*, p.id as pos_id, o.condition_id, o.clob_token_id
                FROM v2_positions p
                LEFT JOIN v2_orders o ON p.order_id = o.id
                WHERE p.status = 'open' AND p.mode = ? AND p.market_date < ?""",
                [self.mode, today],
            ).fetchall()

            if not positions:
                return []

            city_dates = set((p["city"], p["market_date"]) for p in positions)
            snapshot_winners = load_market_snapshot_winners(city_dates, min_yes_price=0.97)

            station_dates: set[tuple[str, str]] = set()
            for pos in positions:
                key = (pos["city"], pos["market_date"])
                if key in snapshot_winners:
                    continue
                station = config.CITIES.get(pos["city"], {}).get("primary_station")
                if station:
                    station_dates.add((station, pos["market_date"]))
            wu_actuals = load_wu_station_actuals(station_dates)

            for pos in positions:
                won = None
                source = None

                # --- Source 1: Polymarket WebSocket resolution (fastest) ---
                cond_id = pos["condition_id"]
                if cond_id and cond_id in pm_resolutions:
                    resolution = pm_resolutions[cond_id]
                    winning_token = resolution.get("winning_token_id", "")
                    our_token = pos["clob_token_id"] or ""
                    if winning_token and our_token:
                        won = our_token == winning_token
                        source = "polymarket"
                        log.debug(
                            "Polymarket resolution: %s %s %s → %s",
                            pos["city"],
                            pos["bucket"],
                            pos["side"],
                            "WON" if won else "LOST",
                        )

                # --- Source 1.5: Market snapshot (winning bucket ≥97¢) ---
                if won is None:
                    pm_winner = snapshot_winners.get((pos["city"], pos["market_date"]))
                    if pm_winner is not None:
                        bucket_hit = pos["bucket"] == pm_winner
                        won = bucket_hit if pos["side"] == "YES" else not bucket_hit
                        source = "snapshot"

                # --- Source 2: WU daily temps (fallback) ---
                if won is None:
                    station = config.CITIES.get(pos["city"], {}).get("primary_station")
                    if not station:
                        continue
                    actual = wu_actuals.get((station, pos["market_date"]))
                    if not actual:
                        continue  # Neither source available yet

                    is_celsius = (
                        config.CITIES.get(pos["city"], {}).get("temperature_unit") == "celsius"
                    )
                    actual_temp = actual["temp"]

                    won_bucket = _check_bucket_match(pos["bucket"], actual_temp, is_celsius)
                    won = won_bucket if pos["side"] == "YES" else not won_bucket
                    source = "wu"

                # --- Resolve (pass conn to avoid nested DB connections) ---
                pnl = self.resolve_position(pos["pos_id"], won, resolution_source=source, conn=conn)
                if pnl is not None:
                    resolutions.append(
                        {
                            "position_id": pos["pos_id"],
                            "city": pos["city"],
                            "market_date": pos["market_date"],
                            "bucket": pos["bucket"],
                            "side": pos["side"],
                            "won": won,
                            "pnl": pnl,
                            "resolution_source": source,
                        }
                    )

            # Commit all resolutions in one transaction (resolve_position skips commit with shared conn)
            if resolutions:
                conn.commit()

        except Exception:
            log.exception("Failed to resolve expired positions")
        finally:
            if conn:
                conn.close()

        if resolutions:
            total_pnl = sum(r["pnl"] for r in resolutions)
            wins = sum(1 for r in resolutions if r["won"])
            log.info(
                "Position resolver: %d resolved (%d won), P&L=$%+.0f",
                len(resolutions),
                wins,
                total_pnl,
            )

        return resolutions

    # ── Running Max Guard (Pillar 1) ──────────────────────────────────

    def check_running_max_guard(
        self,
        position_id: int,
        yes_best_bid: float,
        yes_best_ask: float,
        exceedance_model=None,
    ) -> dict | None:
        """Check if a NO position should be exited based on running max obs.

        Uses the exceedance model to compute P(WU_max in bucket), then
        compares exit_ev vs hold_ev. Only fires for NO positions with
        entry >= GUARD_MIN_ENTRY_PRICE, after city-specific guard_start_hour.

        Args:
            position_id: v2_positions.id
            yes_best_bid: Current YES best bid from WebSocket
            yes_best_ask: Current YES best ask from WebSocket
            exceedance_model: ExceedanceModel instance (passed from ExitMonitor)

        Returns:
            Dict with guard decision details, or None if guard doesn't apply/fire.
        """
        from v2 import config as v2cfg

        if exceedance_model is None:
            return None

        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row

            pos = conn.execute(
                "SELECT * FROM v2_positions WHERE id = ? AND status = 'open' AND mode = ?",
                [position_id, self.mode],
            ).fetchone()

            if not pos:
                return None

            # Guard only applies to NO positions
            if pos["side"] != "NO":
                return None

            # Guard only applies to entry >= GUARD_MIN_ENTRY_PRICE
            entry_price = pos["entry_price"]
            if entry_price < v2cfg.GUARD_MIN_ENTRY_PRICE:
                return None

            city = pos["city"]
            bucket = pos["bucket"]
            market_date = pos["market_date"]

            city_cfg = config.CITIES.get(city, {})
            tz_name = city_cfg.get("tz", "UTC")

            try:
                tz = ZoneInfo(tz_name)
            except Exception:
                return None

            # Check local hour vs guard start
            now_local = datetime.now(timezone.utc).astimezone(tz)
            local_hour = now_local.hour
            guard_start = max(
                exceedance_model.guard_start_hour(city),
                v2cfg.GUARD_FLOOR_HOUR,
            )

            if local_hour < guard_start:
                return None

            # Get running max from Redis (sync — this runs in a worker thread
            # via asyncio.to_thread, so there is no running event loop here)
            import redis as sync_redis

            try:
                r = sync_redis.from_url(v2cfg.REDIS_URL, decode_responses=True)
                obs_data = r.hgetall(v2cfg.KEY_OBS.format(city=city))
                r.close()
            except Exception:
                log.debug("Guard: Redis connection failed for %s", city)
                return None

            if not obs_data:
                log.debug("Guard: no Redis obs for %s", city)
                return None

            # Check obs freshness
            latest_time_str = obs_data.get("latest_time", "")
            if latest_time_str:
                try:
                    latest_dt = datetime.fromisoformat(latest_time_str.replace("Z", "+00:00"))
                    age_s = (datetime.now(timezone.utc) - latest_dt).total_seconds()
                    if age_s > v2cfg.GUARD_OBS_MAX_AGE_S:
                        log.debug("Guard: stale obs for %s (%.0fs old)", city, age_s)
                        return None
                except Exception:
                    pass

            running_max_str = obs_data.get("max_so_far")
            if not running_max_str:
                return None

            try:
                running_max = float(running_max_str)
            except (ValueError, TypeError):
                return None

            # Parse bucket bounds
            from scripts.backtest_running_max import parse_bucket_bounds

            bounds = parse_bucket_bounds(bucket, city)
            if bounds is None:
                log.warning("Guard: unparseable bucket '%s' for %s", bucket, city)
                return None

            bucket_lo, bucket_hi = bounds

            # Compute P(bucket hit)
            p_hit = exceedance_model.p_bucket_hit(
                running_max, bucket_lo, bucket_hi, city, local_hour
            )

            # Skip low-confidence fires — p_hit < threshold is 100% false positive
            if p_hit < v2cfg.GUARD_MIN_P_HIT:
                return None

            # Side-aware liquidation: NO position, sell at ~(1 - yes_best_ask)
            no_liquidation = max(0.0, (1.0 - yes_best_ask) - v2cfg.GUARD_EXIT_SLIPPAGE)
            exit_ev = no_liquidation - entry_price

            # Hold EV: binary resolution expected value
            hold_ev = (1.0 - p_hit) * (1.0 - entry_price) - p_hit * entry_price

            # Guard fires when exit_ev > hold_ev + margin
            should_fire = exit_ev > hold_ev + v2cfg.GUARD_EV_MARGIN

            result = {
                "position_id": position_id,
                "city": city,
                "market_date": market_date,
                "bucket": bucket,
                "entry_price": entry_price,
                "running_max": running_max,
                "local_hour": local_hour,
                "p_hit": round(p_hit, 4),
                "exit_ev": round(exit_ev, 4),
                "hold_ev": round(hold_ev, 4),
                "margin": v2cfg.GUARD_EV_MARGIN,
                "should_fire": should_fire,
                "shadow": v2cfg.GUARD_SHADOW,
            }

            if should_fire:
                log.warning(
                    "GUARD %s: %s %s %s rm=%.1f p_hit=%.1f%% exit_ev=%.3f hold_ev=%.3f [%s]",
                    "SHADOW" if v2cfg.GUARD_SHADOW else "FIRE",
                    city,
                    bucket,
                    market_date,
                    running_max,
                    p_hit * 100,
                    exit_ev,
                    hold_ev,
                    "would exit" if v2cfg.GUARD_SHADOW else "exiting",
                )

            return result

        except Exception:
            log.exception("Guard check failed for position %d", position_id)
            return None
        finally:
            if conn:
                conn.close()
