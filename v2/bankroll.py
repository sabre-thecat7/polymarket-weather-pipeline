"""Effective bankroll computation — fixed or compounding.

When COMPOUNDING=True: effective_bankroll = BANKROLL_START + realized_pnl
When COMPOUNDING=False: effective_bankroll = BANKROLL_START (always)

The effective bankroll feeds into:
  - Signal engine: Kelly sizing, portfolio cap, per-city budgets
  - Risk gate: daily loss cap relative to bankroll
  - OMS: order sizing

Config: v2/config.py V2_COMPOUNDING, main config.py BANKROLL
"""

import logging
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn
from v2 import config as v2cfg

log = logging.getLogger(__name__)


def _parse_epoch_ts(ts_epoch: str) -> str:
    try:
        parsed = datetime.fromisoformat(ts_epoch.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid V2_LIVE_BANKROLL_EPOCH_TS: {ts_epoch!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"V2_LIVE_BANKROLL_EPOCH_TS must include timezone: {ts_epoch!r}")
    return ts_epoch


def _epoch_for_mode(mode: str) -> tuple[str, str | None]:
    """Return (date_epoch, ts_epoch) for bankroll PnL filters.

    Dry mode intentionally keeps the historical date-only filter. Live mode gets
    an additional timestamp filter so old live PnL before a reset does not
    throttle the current bankroll.
    """
    if mode == "live":
        ts_epoch = getattr(v2cfg, "V2_LIVE_BANKROLL_EPOCH_TS", "2000-01-01T00:00:00Z")
        _parse_epoch_ts(ts_epoch)
        return ts_epoch[:10], ts_epoch
    return v2cfg.DRY_EPOCH_DATE, None


def _position_ts_expr() -> str:
    return (
        "COALESCE("
        "datetime(replace(exit_ts, 'Z', '+00:00')), "
        "datetime(replace(updated_at, 'Z', '+00:00')), "
        "datetime(replace(created_at, 'Z', '+00:00')), "
        "datetime(market_date || 'T00:00:00+00:00'))"
    )


def _live_ts_filter() -> tuple[str, list[str]]:
    _, ts_epoch = _epoch_for_mode("live")
    return (
        f"AND {_position_ts_expr()} >= datetime(replace(?, 'Z', '+00:00'))",
        [ts_epoch or "2000-01-01T00:00:00Z"],
    )


def effective_bankroll(compounding: bool = None, mode: str = None) -> float:
    """Compute effective bankroll based on compounding mode.

    Args:
        compounding: Override config. None = use V2_COMPOUNDING config.
        mode: Trade mode ('dry'/'live'). None = use V2_TRADE_MODE config.

    Returns:
        Effective bankroll in USD.
    """
    if compounding is None:
        compounding = v2cfg.V2_COMPOUNDING
    if mode is None:
        mode = v2cfg.V2_TRADE_MODE

    base = config.LIVE_BANKROLL_START if mode == "live" else config.BANKROLL

    if not compounding:
        return base

    # Compounding: base + realized P&L from closed v2_positions (scoped to mode)
    realized_pnl = _get_realized_pnl(mode=mode)
    effective = base + realized_pnl

    # Floor at 10% of base — never go below minimum viable bankroll
    floor = base * 0.10
    if effective < floor:
        log.warning(
            "Effective bankroll below floor: $%.0f < $%.0f (floor). Using $%.0f",
            effective,
            floor,
            floor,
        )
        effective = floor

    return effective


def drawdown_multiplier(mode: str = None) -> float:
    """Compute sizing multiplier based on drawdown from peak equity.

    Protects compounding bankroll from negative spirals.
      5% DD → 0.80x sizing
     10% DD → 0.50x sizing
     15% DD → 0.25x sizing (near-halt)

    Returns 1.0 when no drawdown or compounding is off.
    """
    if mode is None:
        mode = v2cfg.V2_TRADE_MODE

    if not v2cfg.V2_COMPOUNDING:
        return 1.0

    base = config.LIVE_BANKROLL_START if mode == "live" else config.BANKROLL
    realized = _get_realized_pnl(mode=mode)
    peak = _get_peak_equity(mode=mode, base=base)

    current = base + realized
    if peak <= 0 or current >= peak:
        return 1.0

    dd_pct = (peak - current) / peak

    if dd_pct >= 0.15:
        mult = 0.25
    elif dd_pct >= 0.10:
        mult = 0.50
    elif dd_pct >= 0.05:
        mult = 0.80
    else:
        mult = 1.0

    if mult < 1.0:
        log.info(
            "Drawdown throttle: %.1f%% DD from peak $%.0f → %.0fx sizing (mode=%s)",
            dd_pct * 100,
            peak,
            mult,
            mode,
        )

    return mult


def _get_peak_equity(mode: str = "dry", base: float = 0) -> float:
    """Get peak cumulative equity from daily P&L snapshots.

    Uses pnl_daily table if available, otherwise tracks from realized P&L.
    """
    conn = None
    try:
        conn = get_conn("trading")
        date_epoch, ts_epoch = _epoch_for_mode(mode)

        if ts_epoch:
            ts_filter, ts_params = _live_ts_filter()
            rows = conn.execute(
                f"""SELECT pnl
                   FROM v2_positions
                   WHERE status='closed'
                     AND mode=?
                     {ts_filter}
                   ORDER BY {_position_ts_expr()}, id""",
                [mode, *ts_params],
            ).fetchall()

            cum = base
            peak = base
            for (pnl,) in rows:
                cum += pnl or 0
                peak = max(peak, cum)

            return peak

        where = """status='closed'
                 AND mode=?
                 AND market_date >= ?"""
        params = [mode, date_epoch]

        # Running max of (base + cumulative P&L) across resolved dates
        rows = conn.execute(
            f"""SELECT market_date, SUM(pnl) as day_pnl
               FROM v2_positions
               WHERE {where}
               GROUP BY market_date ORDER BY market_date""",
            params,
        ).fetchall()

        if not rows:
            return base

        cum = base
        peak = base
        for _, day_pnl in rows:
            cum += day_pnl or 0
            peak = max(peak, cum)

        return peak
    except Exception as exc:
        if isinstance(exc, ValueError) and "V2_LIVE_BANKROLL_EPOCH_TS" in str(exc):
            raise
        log.debug("Failed to compute peak equity — returning base")
        return base
    finally:
        if conn:
            conn.close()


def _get_realized_pnl(mode: str = "dry") -> float:
    """Sum realized P&L from closed v2_positions, scoped to mode.

    For dry mode, only counts positions created after Strategy J clean slate
    (DRY_EPOCH) so the bankroll computation starts fresh.
    """
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        date_epoch, ts_epoch = _epoch_for_mode(mode)
        if ts_epoch:
            ts_filter, ts_params = _live_ts_filter()
            row = conn.execute(
                f"""SELECT COALESCE(SUM(pnl), 0)
                   FROM v2_positions
                   WHERE status = 'closed'
                     AND mode = ?
                     {ts_filter}""",
                [mode, *ts_params],
            ).fetchone()
            return row[0] if row else 0.0

        where = """status = 'closed'
                 AND mode = ?
                 AND market_date >= ?"""
        params = [mode, date_epoch]

        row = conn.execute(
            f"""SELECT COALESCE(SUM(pnl), 0)
               FROM v2_positions
               WHERE {where}""",
            params,
        ).fetchone()
        return row[0] if row else 0.0
    except Exception as exc:
        if isinstance(exc, ValueError) and "V2_LIVE_BANKROLL_EPOCH_TS" in str(exc):
            raise
        log.exception("Failed to read realized P&L — using 0")
        return 0.0
    finally:
        if conn:
            conn.close()
