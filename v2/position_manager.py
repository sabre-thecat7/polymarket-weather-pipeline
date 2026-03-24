"""V2 Position Manager (#32).

Creates positions from filled orders. Assigns hybrid exit strategy based on
segment classification. Resolves positions at binary outcome.

Exit strategy (from WAVE7_DESIGN.md):
  - Default: hold to binary resolution ($1 or $0)
  - YES + edge 5-10%: trailing TP at 3x activation, 15% pullback, sell 75%
  - YES + lotto + tail bucket (≤/≥): trailing TP at 8x activation
  - NO + core: trailing TP at 1.5x activation
  - Emergency: exit when model prob < 5%

Compounding handled separately (Story 16).
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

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
    "yes_edge_5_10": (3.0, 0.15, 0.75),
    "yes_lotto_tail": (8.0, 0.15, 0.75),
    "no_core": (1.5, 0.15, 0.75),
}

# Default: hold to resolution (no trailing TP)
DEFAULT_EXIT = "hold"

# Stop-loss: max loss as fraction of cost basis (30% = lose at most 30% of what you paid)
STOP_LOSS_PCT = 0.30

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
        Segment name: "yes_edge_5_10", "yes_lotto_tail", "no_core", or "hold"
    """
    abs_edge = abs(edge) if edge else 0
    is_tail = bucket.startswith("≤") or bucket.startswith("≥")
    is_lotto = price < 0.10
    is_core = 0.10 <= price < 0.50

    # YES + edge 5-10% → trail 3x
    if side == "YES" and 0.05 <= abs_edge < 0.10:
        return "yes_edge_5_10"

    # YES + lotto + tail bucket → trail 8x
    if side == "YES" and is_lotto and is_tail:
        return "yes_lotto_tail"

    # NO + core → trail 1.5x
    if side == "NO" and is_core:
        return "no_core"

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
    return {
        "strategy": "hold",
        "tp_activation": None,
        "tp_pullback": None,
        "tp_take_pct": None,
    }


# ── Position Manager ─────────────────────────────────────────


class PositionManager:
    """Creates and manages positions from filled orders."""

    def __init__(self, mode: str = "dry", redis=None):
        self.mode = mode
        self.redis = redis

    def create_position(self, order: dict) -> int | None:
        """Create a position from a filled order.

        Assigns exit strategy based on segment classification.
        Returns position ID or None on failure.
        """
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
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
            cur = conn.execute(
                """INSERT INTO v2_positions
                (order_id, city, market_date, bucket, side, entry_price, shares,
                 cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
                 trail_peak, tp_activated, status, mode, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'open', ?, ?, ?)""",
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
                    entry_price,  # trail_peak starts at entry
                    order.get("mode", "dry"),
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

    def resolve_position(
        self, position_id: int, won: bool, resolution_source: str = "wu"
    ) -> float | None:
        """Resolve a position at binary outcome.

        Args:
            position_id: v2_positions.id
            won: True if the bucket resolved as winner ($1/share), False ($0)
            resolution_source: "polymarket" (WebSocket event) or "wu" (WU daily temps)

        Returns:
            P&L amount, or None on failure.
        """
        conn = None
        try:
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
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
            resolution_price = 1.0 if won else 0.0
            pnl = (resolution_price * shares) - cost_basis

            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """UPDATE v2_positions
                SET status = 'closed', exit_price = ?, exit_ts = ?,
                    pnl = ?, resolution_source = ?, updated_at = ?
                WHERE id = ?""",
                [resolution_price, now, round(pnl, 2), resolution_source, now, position_id],
            )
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
            if conn:
                conn.close()

    def check_trailing_exits(self, price_map: dict) -> list[dict]:
        """Check all open trailing positions against current prices.

        Args:
            price_map: {(city, market_date, bucket_short): current_yes_price}

        Returns:
            List of exit events: [{position_id, exit_price, shares_sold, pnl}]
        """
        conn = None
        exits = []
        try:
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
            conn.row_factory = sqlite3.Row

            # Get all open positions with trailing TP config (scoped to mode)
            positions = conn.execute(
                """SELECT * FROM v2_positions
                WHERE status = 'open' AND mode = ? AND exit_strategy != 'hold'
                  AND tp_activation IS NOT NULL""",
                [self.mode],
            ).fetchall()

            now = datetime.now(timezone.utc).isoformat()

            for pos in positions:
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
                        "UPDATE v2_positions SET tp_activated = 1, trail_peak = ?, updated_at = ? WHERE id = ?",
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

                if tp_activated:
                    # Update peak
                    if current_price > trail_peak:
                        trail_peak = current_price
                        conn.execute(
                            "UPDATE v2_positions SET trail_peak = ?, updated_at = ? WHERE id = ?",
                            [trail_peak, now, pos["id"]],
                        )

                    # Check pullback
                    pullback_threshold = trail_peak * (1 - pullback)
                    if current_price <= pullback_threshold:
                        # TRIGGER: sell take_pct of shares
                        shares_to_sell = pos["shares"] * take_pct
                        remaining = pos["shares"] - shares_to_sell
                        sell_revenue = shares_to_sell * current_price
                        partial_pnl = sell_revenue - (pos["cost_basis"] * take_pct)

                        # Update position: reduce shares, record partial exit
                        conn.execute(
                            """UPDATE v2_positions
                            SET shares = ?, cost_basis = ?,
                                exit_strategy = 'hold', tp_activation = NULL,
                                tp_pullback = NULL, tp_take_pct = NULL,
                                tp_activated = 0, trail_peak = NULL,
                                pnl = COALESCE(pnl, 0) + ?,
                                updated_at = ?
                            WHERE id = ?""",
                            [
                                remaining,
                                pos["cost_basis"] * (1 - take_pct),
                                round(partial_pnl, 2),
                                now,
                                pos["id"],
                            ],
                        )

                        exits.append(
                            {
                                "position_id": pos["id"],
                                "city": pos["city"],
                                "market_date": pos["market_date"],
                                "bucket": pos["bucket"],
                                "side": pos["side"],
                                "exit_price": current_price,
                                "shares_sold": shares_to_sell,
                                "shares_remaining": remaining,
                                "partial_pnl": round(partial_pnl, 2),
                                "peak": trail_peak,
                            }
                        )

                        log.warning(
                            "TRAILING TP EXIT: %s %s %s %s — sold %.0f shares @ %.3f "
                            "(peak=%.3f, pullback=%.0f%%), P&L=$%+.0f, %.0f shares remain (hold)",
                            pos["city"],
                            pos["market_date"],
                            pos["bucket"],
                            pos["side"],
                            shares_to_sell,
                            current_price,
                            trail_peak,
                            pullback * 100,
                            partial_pnl,
                            remaining,
                        )

            conn.commit()

        except Exception:
            log.exception("Failed to check trailing exits")
        finally:
            if conn:
                conn.close()

        return exits

    def check_stop_losses(self, price_map: dict) -> list[dict]:
        """Check all open positions for stop-loss trigger.

        SL fires when unrealized loss exceeds STOP_LOSS_PCT of cost basis.
        Closes the ENTIRE position (not partial like trailing TP).

        Args:
            price_map: {(city, date, bucket): yes_price} from Redis

        Returns:
            List of SL exit events: [{position_id, city, pnl, ...}]
        """
        conn = None
        exits = []
        try:
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
            conn.row_factory = sqlite3.Row

            positions = conn.execute(
                "SELECT * FROM v2_positions WHERE status = 'open' AND mode = ?",
                [self.mode],
            ).fetchall()

            now = datetime.now(timezone.utc).isoformat()
            today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()

            for pos in positions:
                key = (pos["city"], pos["market_date"], pos["bucket"])
                current_yes = price_map.get(key)
                if current_yes is None:
                    continue

                # Check if this city's peak has passed (city local time, not ET)
                # SL should only fire after the high temp is recorded
                city_cfg = config.CITIES.get(pos["city"], {})
                city_tz = city_cfg.get("tz", "America/New_York")
                city_now = datetime.now(ZoneInfo(city_tz))
                try:
                    market_dt = datetime.strptime(pos["market_date"], "%Y-%m-%d").replace(
                        tzinfo=ZoneInfo(city_tz)
                    )
                    peak_dt = market_dt.replace(hour=15)  # 3pm local = typical daily high
                    is_past_peak = city_now > peak_dt
                except (ValueError, KeyError):
                    is_past_peak = pos["market_date"] < today  # fallback to ET date

                if pos["side"] == "YES":
                    current_price = current_yes
                else:
                    current_price = 1.0 - current_yes

                entry = pos["entry_price"]
                shares = pos["shares"]
                cost = pos["cost_basis"]
                unrealized_pnl = (current_price - entry) * shares

                # Price-based resolution: winner confirmed by market price
                # YES side wins when yes_price >= 97%, NO side wins when yes_price <= 3%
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
                            pnl = ?, resolution_source = 'price_resolved', updated_at = ?
                        WHERE id = ?""",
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
                    continue  # skip SL check — already resolved

                # SL trigger: loss exceeds threshold
                # Only fire after city's peak hour (3pm local) — before peak,
                # price drift is noise, not signal. Timezone-aware per city.
                max_loss = cost * STOP_LOSS_PCT
                if is_past_peak and unrealized_pnl < 0 and abs(unrealized_pnl) >= max_loss:
                    # Close entire position at current price
                    exit_pnl = (current_price * shares) - cost

                    conn.execute(
                        """UPDATE v2_positions
                        SET status = 'closed', exit_price = ?, exit_ts = ?,
                            pnl = ?, resolution_source = 'stop_loss', updated_at = ?
                        WHERE id = ?""",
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
                            "loss_pct": round(abs(exit_pnl) / cost * 100, 1),
                        }
                    )

                    log.warning(
                        "STOP LOSS EXIT: %s %s %s %s — entry=%.3f exit=%.3f, "
                        "P&L=$%+.0f (%.0f%% of cost), SL threshold=%.0f%%",
                        pos["city"],
                        pos["market_date"],
                        pos["bucket"],
                        pos["side"],
                        entry,
                        current_price,
                        exit_pnl,
                        abs(exit_pnl) / cost * 100 if cost > 0 else 0,
                        STOP_LOSS_PCT * 100,
                    )

            conn.commit()

        except Exception:
            log.exception("Failed to check stop losses")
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
            conn = sqlite3.connect(config.DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000")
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

            for pos in positions:
                won = None
                source = None

                # --- Source 1: Polymarket resolution (fastest) ---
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

                # --- Source 2: WU daily temps (fallback) ---
                if won is None:
                    actual = conn.execute(
                        "SELECT max_temp_f, max_temp_c FROM wu_daily WHERE city = ? AND date = ?",
                        [pos["city"], pos["market_date"]],
                    ).fetchone()

                    if not actual:
                        continue  # Neither source available yet

                    is_celsius = (
                        config.CITIES.get(pos["city"], {}).get("temperature_unit") == "celsius"
                    )
                    actual_temp = actual["max_temp_c"] if is_celsius else actual["max_temp_f"]
                    if actual_temp is None:
                        continue

                    won_bucket = _check_bucket_match(pos["bucket"], actual_temp, is_celsius)
                    won = won_bucket if pos["side"] == "YES" else not won_bucket
                    source = "wu"

                # --- Resolve ---
                pnl = self.resolve_position(pos["pos_id"], won, resolution_source=source)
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
