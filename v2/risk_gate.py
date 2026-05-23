"""V2 Pre-Trade Risk Gate (#33).

Composable checks run before every order. Each check returns (passed, reason).
If any check fails, the order is REJECTED with the reason logged.

Checks read from Redis (in-memory, <1ms) or SQLite (for daily P&L).
All rejections log WARNING with values. Per-cycle summary logged at INFO/WARNING.

Config: WAVE7_DESIGN.md #33, Strategy G Config section.
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn

log = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────

DAILY_LOSS_CAP_ENABLED = False
DAILY_LOSS_CAP_PCT = 0.20  # Kept for future redesign; currently not enforced.
# When enabled: loss_cap = -(effective_bankroll() × DAILY_LOSS_CAP_PCT)
# e.g., $1K bankroll → -$200 cap, $5K → -$1,000 cap.
MAX_OPEN_POSITIONS = (
    350  # Absolute max open positions (across all cities) — blocks new orders if hit
)
MAX_DATA_AGE_S = 300  # Stale data threshold (5 min — sync bridge runs every 60s)

# Bid/ask spread thresholds
# We use GTC limit orders (passive), so wide spreads are less dangerous —
# we post at our price and wait. Only block truly broken markets (>90%).
SPREAD_HARD_BLOCK = 0.90  # >90% → hard block (broken market / no liquidity)
SPREAD_HALF_SIZE = 0.15  # 15-90% → 50% size (thin but tradeable)
SPREAD_QUARTER_SIZE = 0.30  # >30% → 25% size (very thin, small probe only)

# Ensemble spread sizing (continuous scale, native units °F)
# °C cities: thresholds scaled by 5/9
SPREAD_RAMP_LOW = 3.0  # Below this → 50% size
SPREAD_SWEET_LOW = 6.0  # Sweet spot start
SPREAD_SWEET_HIGH = 10.0  # Sweet spot end
SPREAD_RAMP_HIGH = 15.0  # Above this → 50% size
SPREAD_FLOOR = 0.50  # Minimum sizing multiplier


# ── Fail-open circuit breaker ─────────────────────────────────
# Risk gate is fail-open (allow on error) because reject-on-unknown
# blocks valid trades. But consecutive failures indicate a real problem.
_fail_open_count = 0
_FAIL_OPEN_ESCALATE = 5  # Log CRITICAL after this many consecutive fail-opens


def _track_fail_open(check_name: str):
    """Track consecutive fail-open events. Escalate if persistent."""
    global _fail_open_count
    _fail_open_count += 1
    if _fail_open_count >= _FAIL_OPEN_ESCALATE:
        log.critical(
            "RISK GATE: %d consecutive fail-opens (%s) — DB may be down",
            _fail_open_count,
            check_name,
        )


def _reset_fail_open():
    """Reset counter on any successful check."""
    global _fail_open_count
    _fail_open_count = 0


# ── Check Functions ───────────────────────────────────────────


def check_daily_loss(db_path: str = None, mode: str = "dry") -> tuple[bool, str]:
    """Check if today's realized P&L exceeds loss cap.

    Disabled for live data collection. The old cap mixed realized P&L with
    noisy same-day open MTM and blocked orders before enough clean data existed.
    Keep this function callable so the risk gate interface stays stable.

    When re-enabled, loss cap scales with effective bankroll: 20%
    (e.g., $1K → -$200).
    Scoped to mode so dry and live loss caps are independent.

    Uses explicit market-tier connection for snapshot price lookups
    (no ATTACH dependency).
    """
    if not DAILY_LOSS_CAP_ENABLED:
        return True, "daily_loss_cap_disabled"

    from v2.bankroll import effective_bankroll
    from v2.mtm import compute_unrealized, get_snapshot_price

    loss_cap = -(effective_bankroll(mode=mode) * DAILY_LOSS_CAP_PCT)

    conn = None
    market_conn = None
    try:
        from zoneinfo import ZoneInfo

        conn = get_conn("trading") if not db_path else sqlite3.connect(db_path)
        today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

        # Realized P&L from closed positions today
        row = conn.execute(
            """SELECT COALESCE(SUM(p.pnl), 0) as daily_pnl
            FROM v2_positions p
            WHERE p.status = 'closed' AND p.mode = ? AND DATE(p.exit_ts) = ?""",
            [mode, today],
        ).fetchone()
        realized_pnl = row[0] if row else 0

        # Unrealized P&L from open positions (mark-to-market via latest snapshot)
        open_positions = conn.execute(
            """SELECT p.side, p.shares, p.cost_basis, o.condition_id, o.clob_token_id
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'open' AND p.mode = ?
              AND DATE(p.created_at) = ?""",
            [mode, today],
        ).fetchall()

        # MtM via explicit market-tier connection.
        # If market DB is unavailable, degrade to realized-only (not fail-open).
        unrealized_pnl = 0.0
        try:
            market_conn = get_conn("market") if not db_path else sqlite3.connect(db_path)

            # M10: Warn if latest snapshot is stale (>15 min)
            _stale_check = market_conn.execute(
                "SELECT MAX(fetch_ts) FROM market_snapshots"
            ).fetchone()
            if _stale_check and _stale_check[0]:
                try:
                    _latest_ts = _stale_check[0].replace("Z", "+00:00")
                    _latest_dt = datetime.fromisoformat(_latest_ts)
                    _age_s = (datetime.now(timezone.utc) - _latest_dt).total_seconds()
                    if _age_s > 900:  # 15 minutes
                        log.warning(
                            "risk_gate: snapshot price stale (>15min) for loss cap check "
                            "(age=%.0fs, latest=%s)",
                            _age_s,
                            _stale_check[0],
                        )
                except (ValueError, TypeError):
                    pass  # Malformed timestamp — skip staleness check

            _price_cache: dict[str, float | None] = {}  # token_id → yes_price
            for pos_row in open_positions:
                side, shares, cost, cond_id, token_id = pos_row
                if not cond_id or not token_id:
                    continue
                if token_id not in _price_cache:
                    _price_cache[token_id] = get_snapshot_price(cond_id, token_id, conn=market_conn)
                yes_price = _price_cache[token_id]
                if yes_price is not None:
                    unrealized_pnl += compute_unrealized(side, shares, cost, yes_price)
        except Exception:
            log.warning(
                "risk_gate: market-tier MtM failed — using realized-only for loss cap",
                exc_info=True,
            )
            unrealized_pnl = 0.0

        daily_pnl = realized_pnl + unrealized_pnl
        _reset_fail_open()
        if daily_pnl <= loss_cap:
            log.warning(
                "RISK GATE: daily loss cap hit ($%.0f <= $%.0f) — blocking all orders",
                daily_pnl,
                loss_cap,
            )
            return False, f"daily_loss_cap: ${daily_pnl:.0f} <= ${loss_cap:.0f}"
        return True, ""
    except Exception:
        log.exception("RISK GATE: daily loss check failed — allowing (fail-open)")
        _track_fail_open("daily_loss")
        return True, ""
    finally:
        if conn:
            conn.close()
        if market_conn:
            market_conn.close()


def check_max_positions(db_path: str = None, mode: str = "dry") -> tuple[bool, str]:
    """Check if open position count exceeds limit. Scoped to mode."""
    conn = None
    try:
        conn = get_conn("trading") if not db_path else sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT COUNT(*) FROM v2_positions WHERE status = 'open' AND mode = ?",
            [mode],
        ).fetchone()

        count = row[0] if row else 0
        _reset_fail_open()
        if count >= MAX_OPEN_POSITIONS:
            log.warning(
                "RISK GATE: max positions reached (%d >= %d) — blocking new orders",
                count,
                MAX_OPEN_POSITIONS,
            )
            return False, f"max_positions: {count} >= {MAX_OPEN_POSITIONS}"
        return True, ""
    except Exception:
        log.exception("RISK GATE: position count check failed — allowing (fail-open)")
        _track_fail_open("max_positions")
        return True, ""
    finally:
        if conn:
            conn.close()


def check_bid_ask_spread(bid: float, ask: float, entry_price: float) -> tuple[bool, str, float]:
    """Check bid/ask spread. Returns (passed, reason, size_multiplier).

    GTC limit orders post passively — wide spreads mean we wait longer, not worse fills.
    Only block truly broken markets (>90%). Scale size down for thin markets.
    - Spread > 90% → hard block (no real market)
    - Spread 30-90% → 25% size (very thin, small probe)
    - Spread 15-30% → 50% size (thin but tradeable)
    - Spread < 15% → full size
    """
    if entry_price <= 0 or bid <= 0 or ask <= 0:
        return True, "", 1.0  # No spread data available — allow

    spread = ask - bid
    spread_pct = spread / entry_price if entry_price > 0 else 0

    if spread_pct > SPREAD_HARD_BLOCK:
        log.warning(
            "RISK GATE: bid/ask spread broken (%.1f%% > %.0f%%) bid=%.3f ask=%.3f — blocking",
            spread_pct * 100,
            SPREAD_HARD_BLOCK * 100,
            bid,
            ask,
        )
        return False, f"spread_wide: {spread_pct:.1%} > {SPREAD_HARD_BLOCK:.0%}", 0.0

    if spread_pct > SPREAD_QUARTER_SIZE:
        log.info(
            "RISK GATE: bid/ask spread very thin (%.1f%%) — quarter size",
            spread_pct * 100,
        )
        return True, "", 0.25

    if spread_pct > SPREAD_HALF_SIZE:
        log.info(
            "RISK GATE: bid/ask spread thin (%.1f%%) — half size",
            spread_pct * 100,
        )
        return True, "", 0.5

    return True, "", 1.0


def check_stale_data(data_ts: str) -> tuple[bool, str]:
    """Check if data timestamp is within freshness threshold.

    Args:
        data_ts: ISO format timestamp of the data source.
    """
    if not data_ts:
        return True, ""  # No timestamp to check

    try:
        if data_ts.endswith("Z"):
            dt = datetime.fromisoformat(data_ts.replace("Z", "+00:00"))
        else:
            dt = datetime.fromisoformat(data_ts)

        # Fix naive datetime — assume UTC to prevent TypeError on tz-aware subtraction
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        age_s = (datetime.now(timezone.utc) - dt).total_seconds()
        if age_s > MAX_DATA_AGE_S:
            log.warning(
                "RISK GATE: stale data (%.0fs > %ds) — blocking",
                age_s,
                MAX_DATA_AGE_S,
            )
            return False, f"stale_data: {age_s:.0f}s > {MAX_DATA_AGE_S}s"
        return True, ""
    except (ValueError, TypeError):
        return True, ""  # Unparseable — allow


def ensemble_spread_sizing(spread: float, is_celsius: bool = False) -> float:
    """Compute sizing multiplier from ensemble spread (continuous scale).

    Returns a multiplier between SPREAD_FLOOR (0.5) and 1.0.
    Sweet spot: 6-10°F (full size). Ramps down outside.

    For °C cities, thresholds are scaled by 5/9.
    """
    if spread is None or spread <= 0:
        return 1.0  # No spread data — full size

    # Scale thresholds for °C cities
    scale = 5.0 / 9.0 if is_celsius else 1.0
    ramp_low = SPREAD_RAMP_LOW * scale
    sweet_low = SPREAD_SWEET_LOW * scale
    sweet_high = SPREAD_SWEET_HIGH * scale
    ramp_high = SPREAD_RAMP_HIGH * scale

    if spread <= ramp_low or spread > ramp_high:
        return SPREAD_FLOOR
    elif spread <= sweet_low:
        # Linear ramp: FLOOR → 1.0 over [ramp_low, sweet_low]
        frac = (spread - ramp_low) / (sweet_low - ramp_low)
        return SPREAD_FLOOR + frac * (1.0 - SPREAD_FLOOR)
    elif spread <= sweet_high:
        return 1.0  # Sweet spot
    else:
        # Linear ramp: 1.0 → FLOOR over [sweet_high, ramp_high]
        frac = (spread - sweet_high) / (ramp_high - sweet_high)
        return 1.0 - frac * (1.0 - SPREAD_FLOOR)


# ── Risk Gate Pipeline ────────────────────────────────────────


class RiskGate:
    """Composable pre-trade risk gate. Runs all checks, returns verdict."""

    def __init__(self, mode: str = "dry"):
        self.mode = mode
        self._cycle_stats = {
            "checked": 0,
            "passed": 0,
            "rejected": 0,
            "daily_loss_cap": 0,
            "max_positions": 0,
            "spread_wide": 0,
            "stale_data": 0,
        }

    def reset_cycle(self):
        for k in self._cycle_stats:
            self._cycle_stats[k] = 0

    def log_cycle_summary(self):
        s = self._cycle_stats
        if s["checked"] == 0:
            return
        level = logging.WARNING if s["rejected"] > 0 else logging.DEBUG
        log.log(
            level,
            "RISK GATE cycle: %d checked, %d passed, %d rejected "
            "(loss_cap=%d, positions=%d, spread=%d, stale=%d)",
            s["checked"],
            s["passed"],
            s["rejected"],
            s["daily_loss_cap"],
            s["max_positions"],
            s["spread_wide"],
            s["stale_data"],
        )

    def check(
        self,
        signal: dict,
        bid: float = 0,
        ask: float = 0,
        data_ts: str = "",
        ensemble_spread: float = None,
    ) -> tuple[bool, str, float]:
        """Run all pre-trade checks.

        Args:
            signal: order signal dict from signal engine
            bid: current best bid
            ask: current best ask
            data_ts: timestamp of latest forecast data
            ensemble_spread: ensemble spread in native units

        Returns:
            (passed, reject_reason, size_multiplier)
            size_multiplier: 0.5-1.0 from spread sizing, 1.0 if no adjustment
        """
        self._cycle_stats["checked"] += 1
        size_mult = 1.0

        # 1. Daily loss cap (scoped to mode)
        ok, reason = check_daily_loss(mode=self.mode)
        if not ok:
            self._cycle_stats["rejected"] += 1
            self._cycle_stats["daily_loss_cap"] += 1
            return False, reason, 0.0

        # 2. Max open positions (scoped to mode)
        ok, reason = check_max_positions(mode=self.mode)
        if not ok:
            self._cycle_stats["rejected"] += 1
            self._cycle_stats["max_positions"] += 1
            return False, reason, 0.0

        # 3. Bid/ask spread
        entry_price = signal.get("price", 0)
        ok, reason, spread_mult = check_bid_ask_spread(bid, ask, entry_price)
        if not ok:
            self._cycle_stats["rejected"] += 1
            self._cycle_stats["spread_wide"] += 1
            return False, reason, 0.0
        size_mult *= spread_mult

        # 4. Stale data
        ok, reason = check_stale_data(data_ts)
        if not ok:
            self._cycle_stats["rejected"] += 1
            self._cycle_stats["stale_data"] += 1
            return False, reason, 0.0

        # 5. Ensemble spread sizing (adjusts size, doesn't reject)
        is_celsius = (
            config.CITIES.get(signal.get("city", ""), {}).get("temperature_unit") == "celsius"
        )
        spread_sizing = ensemble_spread_sizing(ensemble_spread, is_celsius)
        size_mult *= spread_sizing

        self._cycle_stats["passed"] += 1
        return True, "", size_mult
