"""
Auto-execution loop for Polymarket weather trading.

Phase 5: Fully automated signal generation → order placement → monitoring.
Designed to run as a scheduler job every 30 minutes.

Control via environment variable:
    AUTOEXEC_MODE=dry      → generate signals, log them, but don't place orders (default)
    AUTOEXEC_MODE=live     → generate and execute real orders
    AUTOEXEC_MODE=off      → skip entirely

Usage:
    python -m trading.autoexec              # Run once (respects AUTOEXEC_MODE)
    python -m trading.autoexec --live       # Force live execution
    python -m trading.autoexec --dry        # Force dry run
"""

import logging
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from collectors.db import log_collection
from db_router import get_conn, get_path
from trading.fills import FillTracker
from trading.positions import PositionManager
from trading.risk import RiskLimits

log = logging.getLogger(__name__)


def _connect_for_market(db_path: Optional[str] = None):
    if db_path:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn
    return get_conn("market")


# Tiered MIN_EDGE by lead day.
# D-1 raised to 8% (2026-03-15): D-1 lotto was 0% win rate (-$3,206),
# D-1 core 16% win. Only expensive NOs profitable at D-1.
# D-3 disabled — confirmed zero edge (-0.2%).
EDGE_BY_LEAD = {
    24: 0.08,  # D-1: 8% — raised from 3%, cuts losing lottos/core
    0: 0.05,  # D-0: 5% — primary trading window, proven edge
}
# International D-0 raised to 12%: intl D-0 is 26% win rate, -$3,597.
# Model has no edge over market at D-0 for 1°C buckets.
INTL_EDGE_BY_LEAD = {
    24: 0.08,
    0: 0.12,  # D-0: 12% for international (vs 5% US)
}
MAX_LEAD_HOURS = 24  # D-0 + D-1 only. D-2+ is net negative (-$2,148, -9% ROI).


@dataclass
class TradeConfig:
    """Configuration for an autoexec run (dry or live)."""

    mode: str = "dry"  # "dry" or "live"
    bankroll: float = 2_500.0  # effective bankroll for sizing (matches config.BANKROLL)
    max_lead_hours: int = 24  # D-0 + D-1 only (D-2+ killed, net negative)
    excluded_cities: set = field(default_factory=set)
    daily_loss_cap: float = -500.0  # -500 for dry, dynamic for live
    log_spreads: bool = False  # True for live (spread_log)


def get_tradeable_dates(city: str = "NYC", db_path: Optional[str] = None) -> list[dict]:
    """
    Find market dates that are open for trading for a given city.

    Returns dates where:
        - Market snapshots exist
        - Date is today (D-0) or tomorrow (D-1)
        - Market is not yet resolved
    """
    conn = _connect_for_market(db_path)
    try:
        # Use the city's local timezone to determine "today", not NYC server time.
        # This fixes lead-time mislabeling for international cities:
        # e.g., Seoul D-0 was labeled D-1 when computed from NYC's date.
        tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
        city_now = datetime.now(ZoneInfo(tz_name))

        today = city_now.strftime("%Y-%m-%d")
        tomorrow = (city_now + timedelta(days=1)).strftime("%Y-%m-%d")

        rows = conn.execute(
            """
            SELECT market_date,
                   MAX(fetch_ts) as latest_fetch,
                   COUNT(DISTINCT bucket_label) as n_buckets
            FROM market_snapshots
            WHERE city = ?
              AND market_date IN (?, ?)
            GROUP BY market_date
            ORDER BY market_date
        """,
            [city, today, tomorrow],
        ).fetchall()

        dates = []
        for r in rows:
            market_date = r[0]
            delta = (datetime.strptime(market_date, "%Y-%m-%d").date() - city_now.date()).days
            lead_label = f"D-{delta}" if delta >= 0 else "PAST"
            # Compute appropriate lead_hours for the model
            lead_hours = max(0, delta * 24)

            # Skip leads beyond MAX_LEAD_HOURS (D-2+ killed — net negative)
            if lead_hours > MAX_LEAD_HOURS:
                continue

            dates.append(
                {
                    "market_date": market_date,
                    "lead_label": lead_label,
                    "lead_hours": lead_hours,
                    "n_buckets": r[2],
                    "latest_fetch": r[1],
                    "city": city,
                }
            )

        return dates
    finally:
        conn.close()


def _get_trade_enabled_cities() -> list[str]:
    """
    Get cities with trading enabled.

    Checks calibration_state.trade_enabled (DB) first — if a row exists,
    its value overrides config. Falls back to config.trade_enabled for
    cities without a calibration_state row.
    """
    conn = get_conn("trading")
    try:
        # Check if calibration_state table exists
        has_table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='calibration_state'"
        ).fetchone()
        if has_table:
            rows = conn.execute("SELECT city, trade_enabled FROM calibration_state").fetchall()
            db_overrides = {r[0]: bool(r[1]) for r in rows}
        else:
            db_overrides = {}
    finally:
        conn.close()

    cities = []
    for name, cfg in config.CITIES.items():
        if name in db_overrides:
            enabled = db_overrides[name]
        else:
            enabled = cfg.get("trade_enabled", False)
        if enabled:
            cities.append(name)
    return cities


def _run_xgb_shadow(run_id: str, all_dates: list, ols_results: dict):
    """Run XGBoost model in shadow mode, log signals for A/B comparison.

    Fire-and-forget — all exceptions caught internally. Never blocks OLS trading.

    Args:
        run_id: Autoexec run identifier.
        all_dates: Same date list used by OLS loop.
        ols_results: Dict of (city, market_date) -> generate_signals() result from OLS.
    """
    try:
        from models.xgboost_temp import XGBoostTempModel
    except ImportError:
        log.warning("XGBoost not available — skipping shadow run")
        return

    now_str = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn("trading")

    # Load XGBoost model once (global model, shared across cities)
    xgb = XGBoostTempModel(city="NYC")
    if not xgb.load_state():
        try:
            xgb.fit()
            xgb.save_state()
        except Exception as e:
            log.warning("XGBoost fit failed — skipping shadow: %s", e)
            conn.close()
            return

    # Weekly retrain: every Sunday, retrain once to capture new data
    now_et = datetime.now(ZoneInfo("America/New_York"))
    already_retrained_today = False
    if xgb.last_updated:
        try:
            updated = datetime.fromisoformat(xgb.last_updated)
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=ZoneInfo("America/New_York"))
            already_retrained_today = updated.date() == now_et.date()
        except (ValueError, TypeError):
            pass
    if now_et.weekday() == 6 and not already_retrained_today:  # Sunday = 6
        try:
            xgb.fit()
            xgb.save_state()
            log.info("XGBoost weekly retrain complete: %d samples", xgb.n_samples)
        except Exception as e:
            log.warning("XGBoost retrain failed (will use stale model): %s", e)

    # Deduplicate: one run per (city, market_date, lead_hours)
    seen = set()
    rows_to_insert = []

    for date_info in all_dates:
        target_date = date_info["market_date"]
        lead_hours = date_info["lead_hours"]
        city = date_info["city"]

        key = (city, target_date, lead_hours)
        if key in seen:
            continue
        seen.add(key)

        try:
            xgb.city = city
            from models.signals import generate_signals

            xgb_result = generate_signals(
                target_date,
                lead_hours,
                city=city,
                bankroll=config.BANKROLL,
                model_type="xgboost",
            )
            if "error" in xgb_result:
                continue

            # Get OLS results for comparison
            ols_result = ols_results.get((city, target_date))
            ols_by_bucket = {}
            if ols_result and "signals" in ols_result:
                for s in ols_result["signals"]:
                    ols_by_bucket[s["bucket"]] = s
            ols_info = ols_result.get("model_info", {}) if ols_result else {}

            xgb_info = xgb_result.get("model_info", {})

            for s in xgb_result["signals"]:
                ols_s = ols_by_bucket.get(s["bucket"], {})
                rows_to_insert.append(
                    (
                        now_str,
                        run_id,
                        target_date,
                        city,
                        lead_hours,
                        s["bucket"],
                        s.get("side", "PASS"),
                        s.get("edge"),
                        s.get("our_prob"),
                        s.get("mkt_prob"),
                        s.get("size_usd", 0),
                        s.get("tier"),
                        xgb_info.get("posterior_mean"),
                        xgb_info.get("posterior_std"),
                        ols_s.get("edge"),
                        ols_s.get("side"),
                        ols_s.get("our_prob"),
                        ols_info.get("posterior_mean"),
                        ols_info.get("posterior_std"),
                    )
                )
        except Exception as e:
            log.debug("XGBoost shadow failed for %s %s: %s", city, target_date, e)
            continue

    if rows_to_insert:
        conn.executemany(
            """INSERT INTO xgb_signal_log
               (ts, run_id, market_date, city, lead_hours, bucket, side,
                edge, our_prob, mkt_prob, size_usd, tier,
                xgb_mean, xgb_std, ols_edge, ols_side, ols_our_prob,
                ols_mean, ols_std)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows_to_insert,
        )
        conn.commit()
        log.info("XGBoost shadow: logged %d signals", len(rows_to_insert))

    conn.close()


def auto_execute(
    mode: str = "dry",
    trade_config: Optional[TradeConfig] = None,
    model_cache: Optional[dict] = None,
    skip_shared_steps: bool = False,
    clob_client=None,
) -> dict:
    """
    Main auto-execution loop. Runs the full pipeline:

    1. Check fills on pending orders
    2. Check for resolved markets
    3. Run risk monitor on open positions
    4. Generate signals for tradeable dates
    5. Place orders (if mode == "live")

    Args:
        mode: "dry" (log only), "live" (execute), "off" (skip)
        trade_config: Optional TradeConfig for bankroll, lead filter, etc.
            If None, defaults are constructed from config.BANKROLL / dry-run settings.
        model_cache: Optional pre-fitted model cache {city: BayesianTempModel}.
            If provided, skip model fitting (used by unified execution).
        skip_shared_steps: If True, skip fills/reconciliation/redemption/risk monitor.
            Used by auto_execute_unified() to avoid running shared steps twice.
        clob_client: Optional pre-initialized CLOB client. If provided, skip client init.

    Returns summary dict with all actions taken.
    """
    if mode == "off":
        log.info("Autoexec: mode=off, skipping")
        return {"mode": "off", "skipped": True}

    dry_run = mode != "live"

    # Build default TradeConfig if not provided
    if trade_config is None:
        trade_config = TradeConfig(
            mode=mode,
            bankroll=config.BANKROLL,
            max_lead_hours=MAX_LEAD_HOURS,
            excluded_cities=set(),
            daily_loss_cap=-500.0,
            log_spreads=False,
        )
    run_id = datetime.now(ZoneInfo("America/New_York")).strftime("%Y%m%d_%H%M%S")
    summary = {
        "run_id": run_id,
        "mode": mode,
        "ts": datetime.now(ZoneInfo("America/New_York")).isoformat(),
        "fills": {},
        "resolutions": {},
        "risk_actions": [],
        "signals": [],
        "orders": [],
    }

    log.info("=== Autoexec [%s] run=%s ===", mode.upper(), run_id)

    if not skip_shared_steps:
        # Step 1+2: Check fills and resolutions
        # LIVE: skip fill tracking — Data API is source of truth for positions.
        # DRY: always run fill tracking to settle dry positions in DB.
        if dry_run:
            try:
                tracker = FillTracker()
                fill_result = tracker.run_all(dry_run=False)  # Always settle fills
                summary["fills"] = {
                    "n_filled": fill_result["n_filled"],
                    "n_cancelled": fill_result["n_cancelled"],
                    "n_resolved": fill_result["n_resolved"],
                    "resolution_pnl": fill_result["total_resolution_pnl"],
                }
                if fill_result["n_filled"] or fill_result["n_resolved"]:
                    log.info(
                        "Fills: %d filled, %d resolved (pnl=$%.2f)",
                        fill_result["n_filled"],
                        fill_result["n_resolved"],
                        fill_result["total_resolution_pnl"],
                    )
            except Exception as e:
                log.error("Fill check failed: %s", e)
                summary["fills"] = {"error": str(e)}
        else:
            log.debug("Live mode: skipping fill tracking (Data API is source of truth)")

        # Step 2a: Position reconciliation — REMOVED for live.
        # Data API IS the reconciled truth. No DB sync needed.
        # reconcile.py kept as diagnostic-only CLI tool.

        # Step 2b: Redeem winning positions (live mode only)
        # DISABLED — manual redemption for now. Automated redeem was spamming
        # the activity log with no-op redeemPositions() calls every 30 min.
        # Re-enable once neg-risk redemption flow is fixed.
        # See: trading/redeem.py

        # Step 3: Risk monitor — TP/SL/trailing on open positions
        # Live: reads Data API positions. Dry: reads DB positions.
        try:
            from trading.risk import RiskMonitor

            monitor = RiskMonitor()
            risk_results = monitor.monitor_all(dry_run=dry_run)
            actions = [r["action"] for r in risk_results if r["action"] != "hold"]
            summary["risk_actions"] = actions
            if actions:
                log.info("Risk monitor: %s", ", ".join(actions))
        except Exception as e:
            log.error("Risk monitor failed: %s", e)

    # Step 3b: HRRR Morning Play (D-0 high-confidence)
    try:
        from trading.hrrr_morning import run_hrrr_morning

        hrrr_result = run_hrrr_morning(mode)
        summary["hrrr_signals"] = hrrr_result.get("signals", [])
        summary["hrrr_orders"] = hrrr_result.get("orders", [])
        if hrrr_result.get("orders"):
            log.info("HRRR morning: %d orders placed", len(hrrr_result["orders"]))
    except Exception as e:
        log.error("HRRR morning play failed: %s", e)

    # Step 4: Risk gate check before new orders (moved above live tracker)
    pm = PositionManager()
    risk = RiskLimits(position_mgr=pm, daily_loss_cap=trade_config.daily_loss_cap)
    can_trade, reason = risk.can_trade(mode=mode)
    if not can_trade:
        log.info("Risk gate blocked: %s", reason)
        summary["risk_blocked"] = reason
        _log_autoexec(run_id, mode, summary)
        return summary

    # Step 4b: Live tracker — confirmed D-0 outcomes from station obs
    # Runs AFTER risk gate so daily loss cap and position limits are respected.
    try:
        from models.live_tracker import live_signals as live_tracker_signals
        from trading.executor import _get_clob_client, execute_signal

        tracker_orders = []
        # Only cities with station data, respecting trade_config exclusions
        tracker_cities = [
            name
            for name, cfg in config.CITIES.items()
            if cfg.get("stations") and name not in (trade_config.excluded_cities or set())
        ]
        dry_run = mode != "live"
        client = None if dry_run else _get_clob_client()
        pm_tracker = PositionManager()
        for city in tracker_cities:
            # Use city-local date, not server time (fixes Seoul/Tokyo/Singapore)
            tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
            city_now = datetime.now(ZoneInfo(tz_name))
            today = city_now.strftime("%Y-%m-%d")

            # Validation metrics (same pattern as main loop)
            local_hour = city_now.hour
            peak_hour = getattr(config, "DEFAULT_PEAK_HOUR_LOCAL", 15)
            mkt_date_dt = datetime.strptime(today, "%Y-%m-%d").replace(
                hour=peak_hour, tzinfo=ZoneInfo(tz_name)
            )
            hours_to_peak = round((mkt_date_dt - city_now).total_seconds() / 3600, 1)
            local_lead = 0  # Live tracker is always D-0

            result = live_tracker_signals(today, city=city)
            if "error" in result or not result.get("actionable"):
                continue
            for s in result["actionable"]:
                order = execute_signal(
                    client,
                    s,
                    today,
                    dry_run,
                    position_mgr=pm_tracker,
                    city=city,
                    lead_hours=0,
                    local_hour=local_hour,
                    hours_to_peak=hours_to_peak,
                    local_lead=local_lead,
                )
                if order:
                    tracker_orders.append(order)
        summary["tracker_orders"] = tracker_orders
        if tracker_orders:
            log.info(
                "Live tracker: %d orders across %d cities", len(tracker_orders), len(tracker_cities)
            )
    except Exception as e:
        log.error("Live tracker failed: %s", e)

    # Step 5: Find tradeable dates across all trade_enabled cities
    # DB override (calibration_state.trade_enabled) takes precedence over config
    trade_cities = _get_trade_enabled_cities()
    # Apply excluded cities from trade_config
    if trade_config.excluded_cities:
        trade_cities = [c for c in trade_cities if c not in trade_config.excluded_cities]
    if not trade_cities:
        log.info("No cities with trade_enabled=True")
        summary["no_cities"] = True
        _log_autoexec(run_id, mode, summary)
        return summary

    all_dates = []
    for city in trade_cities:
        all_dates.extend(get_tradeable_dates(city=city))

    # Filter by max_lead_hours from trade_config
    all_dates = [d for d in all_dates if d["lead_hours"] <= trade_config.max_lead_hours]

    if not all_dates:
        log.info("No tradeable dates found")
        summary["no_dates"] = True
        _log_autoexec(run_id, mode, summary)
        return summary

    # Sort by lead_hours ascending (D-0 first), then by city allocation
    # descending so highest-conviction cities get budget priority.
    all_dates.sort(
        key=lambda d: (
            d["lead_hours"],
            -config.CITY_ALLOCATIONS.get(d["city"], 0.02),
        )
    )

    tc_bankroll = trade_config.bankroll

    from models.bayesian_temp import BayesianTempModel
    from models.signals import _is_international, _load_city_deployed_capital, generate_signals
    from trading.executor import _get_clob_client, execute_signal

    client = clob_client
    if client is None:
        try:
            client = _get_clob_client()
        except Exception as e:
            if not dry_run:
                log.error("CLOB client init failed: %s", e)
                summary["clob_error"] = str(e)
                _log_autoexec(run_id, mode, summary)
                return summary
            else:
                log.info("CLOB client unavailable in dry-run (spread checks skipped): %s", e)

    # Cache fitted models per city — fit once, reuse for all dates.
    if model_cache is None:
        model_cache = {}

    loop_deployed_by_date = {}  # Track portfolio spend per market_date within this loop
    loop_deployed_by_city_date = {}  # Track per-city spend per market_date
    loop_deployed_total = 0.0  # Track total spend across all dates
    ols_results_for_xgb = {}  # Stash OLS results for XGBoost shadow comparison

    for date_info in all_dates:
        target_date = date_info["market_date"]
        lead_hours = date_info["lead_hours"]
        city = date_info["city"]

        # ── Compute validation metrics (local_hour, hours_to_peak, local_lead) ──
        tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
        city_now = datetime.now(ZoneInfo(tz_name))
        local_hour = city_now.hour
        peak_hour = getattr(config, "DEFAULT_PEAK_HOUR_LOCAL", 15)
        mkt_date = datetime.strptime(target_date, "%Y-%m-%d").replace(
            hour=peak_hour, tzinfo=ZoneInfo(tz_name)
        )
        hours_to_peak = round((mkt_date - city_now).total_seconds() / 3600, 1)
        local_delta = (datetime.strptime(target_date, "%Y-%m-%d").date() - city_now.date()).days
        local_lead = max(0, local_delta * 24)

        # ── INTL hours-to-peak gate ──
        is_intl = _is_international(city)
        min_htp = config.INTL_MIN_HOURS_TO_PEAK if is_intl else config.US_MIN_HOURS_TO_PEAK
        if min_htp > 0 and hours_to_peak < min_htp:
            log.info(
                "Hours-to-peak gate: %s %s blocked (%.1fh < %dh min, local_hour=%d)",
                city,
                target_date,
                hours_to_peak,
                min_htp,
                local_hour,
            )
            continue

        # Global budget gate: cap spend per loop.
        # Matches MAX_PORTFOLIO_EXPOSURE so all cities can fire in a single run.
        # Tune down for live if needed — dry-run stress tests this.
        budget_pct = 0.80
        max_loop_budget = tc_bankroll * budget_pct
        if loop_deployed_total >= max_loop_budget:
            log.info(
                "Loop budget exhausted: $%.2f / $%.2f deployed",
                loop_deployed_total,
                max_loop_budget,
            )
            break

        # Fit model once per city, cache for reuse
        if city not in model_cache:
            try:
                m = BayesianTempModel(city=city)
                m.fit()
                model_cache[city] = m
                log.info("Fitted model for %s (cached)", city)
            except Exception as e:
                log.error("Model fit failed for %s: %s", city, e)
                model_cache[city] = None

        cached_model = model_cache.get(city)

        edge_table = INTL_EDGE_BY_LEAD if is_intl else EDGE_BY_LEAD
        min_edge = edge_table.get(lead_hours, 0.08)
        log.info(
            "Signals for %s %s (%s, lead=%dh, min_edge=%.0f%%)",
            city,
            target_date,
            date_info["lead_label"],
            lead_hours,
            min_edge * 100,
        )

        # Per-city allocation budget: scale allocation to fit within 40% cap.
        # city_budget = alloc × bankroll × MAX_EXPOSURE so all cities sum to 40%.
        from models.signals import MAX_PORTFOLIO_EXPOSURE

        city_alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
        city_budget = tc_bankroll * city_alloc * MAX_PORTFOLIO_EXPOSURE
        # Subtract what this city already has deployed (DB + this loop)
        db_city_deployed = _load_city_deployed_capital(
            get_path("trading"), city, target_date, mode=mode
        )
        loop_city_spent = loop_deployed_by_city_date.get((city, target_date), 0.0)
        city_remaining = max(0.0, city_budget - db_city_deployed - loop_city_spent)

        if city_remaining <= 0:
            log.info(
                "City budget exhausted for %s %s: $%.2f / $%.2f",
                city,
                target_date,
                db_city_deployed + loop_city_spent,
                city_budget,
            )
            continue

        try:
            # extra_deployed=0: orders placed earlier in this loop are already
            # committed to DB by _log_order(), so _load_deployed_capital(target_date=None)
            # picks them up. Passing loop_deployed_total would double-count.
            result = generate_signals(
                target_date,
                lead_hours,
                city=city,
                bankroll=tc_bankroll,
                extra_deployed=0,
                max_city_spend=city_remaining,
                model=cached_model,
                mode=mode,
            )
        except Exception as e:
            log.error("Signal generation failed for %s %s: %s", city, target_date, e)
            continue

        if "error" in result:
            log.warning("Signals error for %s %s: %s", city, target_date, result["error"])
            continue

        # Stash OLS result for XGBoost shadow comparison
        ols_results_for_xgb[(city, target_date)] = result

        # Re-check risk gate (may have changed after earlier orders)
        can_trade, reason = risk.can_trade(mode=mode)
        if not can_trade:
            log.info("Risk gate blocked mid-loop: %s", reason)
            break

        actionable = [s for s in result["signals"] if s["side"] in ("YES", "NO")]

        for signal in actionable:
            signal_info = {
                "date": target_date,
                "city": city,
                "bucket": signal["bucket"],
                "side": signal["side"],
                "edge": signal["edge"],
                "size_usd": signal["size_usd"],
                "tier": signal["tier"],
            }
            summary["signals"].append(signal_info)

            try:
                order = execute_signal(
                    client,
                    signal,
                    target_date,
                    dry_run,
                    position_mgr=pm,
                    min_edge=min_edge,
                    city=city,
                    lead_hours=lead_hours,
                    log_spreads=trade_config.log_spreads,
                    bankroll=trade_config.bankroll,
                    local_hour=local_hour,
                    hours_to_peak=hours_to_peak,
                    local_lead=local_lead,
                )
                if order and order.get("status") in ("placed", "dry_run"):
                    summary["orders"].append(
                        {
                            **signal_info,
                            "status": order["status"],
                            "order_id": order.get("order_id"),
                        }
                    )
                    spent = signal["size_usd"]
                    loop_deployed_by_date[target_date] = (
                        loop_deployed_by_date.get(target_date, 0.0) + spent
                    )
                    loop_deployed_by_city_date[(city, target_date)] = (
                        loop_deployed_by_city_date.get((city, target_date), 0.0) + spent
                    )
                    loop_deployed_total += spent
            except Exception as e:
                log.error(
                    "Order failed for %s %s %s %s: %s",
                    city,
                    signal["side"],
                    signal["bucket"],
                    target_date,
                    e,
                )

    # Step 6: Resolve dry-run orders against actual temperatures
    if dry_run:
        try:
            from trading.dry_pnl import resolve_dry_orders, resolve_xgb_shadow

            resolve_dry_orders()
            resolve_xgb_shadow()
        except Exception as e:
            log.error("Dry-run resolution failed: %s", e)

    # Step 7: XGBoost shadow — run in parallel, log for A/B comparison
    try:
        _run_xgb_shadow(run_id, all_dates, ols_results_for_xgb)
    except Exception as e:
        log.error("XGBoost shadow failed (non-blocking): %s", e)

    n_orders = len(summary["orders"])
    log.info(
        "Autoexec complete: %d signals, %d orders (%s)", len(summary["signals"]), n_orders, mode
    )

    _log_autoexec(run_id, mode, summary)
    return summary


def auto_execute_live() -> dict:
    """Live trading with compounding equity.

    Computes effective bankroll from wallet + realized P&L,
    logs equity snapshot, then runs auto_execute with live TradeConfig.
    """
    from trading.equity import get_effective_bankroll, log_equity_snapshot
    from trading.executor import _get_clob_client

    client = _get_clob_client()
    equity = get_effective_bankroll(client)
    log_equity_snapshot(equity)

    log.info(
        "Live equity: bankroll=$%.2f, pnl=$%.2f, open=$%.2f, cap=$%.2f",
        equity["effective_bankroll"],
        equity["live_pnl"],
        equity["open_positions_value"],
        equity["daily_loss_cap"],
    )

    tc = TradeConfig(
        mode="live",
        bankroll=equity["effective_bankroll"],
        max_lead_hours=config.LIVE_MAX_LEAD_HOURS,
        excluded_cities=config.LIVE_EXCLUDED_CITIES,
        daily_loss_cap=equity["daily_loss_cap"],
        log_spreads=True,
    )
    return auto_execute("live", trade_config=tc)


def auto_execute_unified() -> dict:
    """Unified dry + live execution in a single pass.

    Shares expensive operations (model fitting, fill tracking, risk monitor)
    while maintaining full isolation between modes:
    - Separate budget tracking (dry counts dry_run orders, live counts placed/filled)
    - Separate dedup (dry_run status not in live dedup set, and vice versa)
    - Separate risk gates (different daily_loss_cap per mode)
    - CLOB failure aborts live but dry continues

    Execution order: shared steps → dry signals+orders → live signals+orders.
    Dry runs first since it has no CLOB side effects.
    """
    from models.bayesian_temp import BayesianTempModel
    from trading.executor import _get_clob_client

    run_id = datetime.now(ZoneInfo("America/New_York")).strftime("%Y%m%d_%H%M%S")
    log.info("=== Autoexec UNIFIED run=%s ===", run_id)

    result = {"run_id": run_id, "dry": None, "live": None}

    # ── Step 1: Shared infrastructure (run once) ──────────────────────
    # Fill tracking, reconciliation, redemption, risk monitor
    # Run with live mode if enabled, so CLOB exits actually fire.
    live_enabled = os.environ.get("LIVE_MODE", "").lower() == "true"

    # Get CLOB client once — needed for live execution + spread checks
    client = None
    try:
        client = _get_clob_client()
    except Exception as e:
        if live_enabled:
            log.error("CLOB client failed — live disabled for this run: %s", e)
            live_enabled = False
        else:
            log.info("CLOB client unavailable (spread checks skipped): %s", e)

    # ── Shared steps ────────────────────────────────────────────────
    # Fill tracking: dry-run only (settles DB positions).
    # Live positions tracked by Data API — no fill tracking needed.
    try:
        tracker = FillTracker()
        fill_result = tracker.run_all(dry_run=False)
        if fill_result["n_filled"] or fill_result["n_resolved"]:
            log.info(
                "Fills: %d filled, %d resolved (pnl=$%.2f)",
                fill_result["n_filled"],
                fill_result["n_resolved"],
                fill_result["total_resolution_pnl"],
            )
    except Exception as e:
        log.error("Fill check failed: %s", e)

    # Redemption (live only) — DISABLED, manual redemption for now.
    # Automated redeem was spamming activity log with no-op calls.
    # if live_enabled and client:
    #     from trading.redeem import redeem_all
    #     redeem_result = redeem_all(dry_run=False)

    # Risk monitor — live reads Data API positions, dry reads DB
    try:
        from trading.risk import RiskMonitor

        monitor = RiskMonitor()
        risk_results = monitor.monitor_all(dry_run=not live_enabled)
        actions = [r["action"] for r in risk_results if r["action"] != "hold"]
        if actions:
            log.info("Risk monitor: %s", ", ".join(actions))
    except Exception as e:
        log.error("Risk monitor failed: %s", e)

    # ── Step 2: Pre-fit models (shared, expensive) ────────────────────
    trade_cities = _get_trade_enabled_cities()
    shared_model_cache = {}

    for city in trade_cities:
        try:
            m = BayesianTempModel(city=city)
            m.fit()
            shared_model_cache[city] = m
        except Exception as e:
            log.error("Model fit failed for %s: %s", city, e)
            shared_model_cache[city] = None

    log.info(
        "Model cache: %d/%d cities fitted",
        sum(1 for v in shared_model_cache.values() if v),
        len(trade_cities),
    )

    # ── Step 3: DRY execution ─────────────────────────────────────────
    dry_config = TradeConfig(
        mode="dry",
        bankroll=config.BANKROLL,
        max_lead_hours=MAX_LEAD_HOURS,
        excluded_cities=set(),
        daily_loss_cap=-500.0,
        log_spreads=False,
    )
    log.info("Running DRY signals+orders...")
    result["dry"] = auto_execute(
        "dry",
        trade_config=dry_config,
        model_cache=shared_model_cache,
        skip_shared_steps=True,
        clob_client=client,
    )
    dry_orders = len(result["dry"].get("orders", []))
    log.info("DRY complete: %d orders", dry_orders)

    # ── Step 4: LIVE execution (if enabled) ───────────────────────────
    if live_enabled and client:
        try:
            from trading.equity import get_effective_bankroll, log_equity_snapshot

            equity = get_effective_bankroll(client)
            log_equity_snapshot(equity)

            log.info(
                "Live equity: bankroll=$%.2f, pnl=$%.2f, cap=$%.2f",
                equity["effective_bankroll"],
                equity["live_pnl"],
                equity["daily_loss_cap"],
            )

            # Avoid-hours gate: skip live signal generation during historically losing hours
            now_et = datetime.now(ZoneInfo("America/New_York"))
            avoid_hours = getattr(config, "LIVE_AVOID_HOURS_ET", [])
            if now_et.hour in avoid_hours:
                log.info(
                    "LIVE skipped: hour %d ET is in LIVE_AVOID_HOURS_ET %s",
                    now_et.hour,
                    avoid_hours,
                )
                result["live"] = {
                    "mode": "live",
                    "skipped": True,
                    "reason": f"avoid_hour_{now_et.hour}_ET",
                }
            else:
                live_config = TradeConfig(
                    mode="live",
                    bankroll=equity["effective_bankroll"],
                    max_lead_hours=config.LIVE_MAX_LEAD_HOURS,
                    excluded_cities=config.LIVE_EXCLUDED_CITIES,
                    daily_loss_cap=equity["daily_loss_cap"],
                    log_spreads=True,
                )
                log.info("Running LIVE signals+orders...")
                result["live"] = auto_execute(
                    "live",
                    trade_config=live_config,
                    model_cache=shared_model_cache,
                    skip_shared_steps=True,
                    clob_client=client,
                )
            if not result["live"].get("skipped"):
                live_orders = len(result["live"].get("orders", []))
                log.info("LIVE complete: %d orders", live_orders)
        except Exception as e:
            log.error("Live execution failed: %s", e)
            result["live"] = {"mode": "live", "error": str(e)}

    # ── Step 5: Audit — compare dry vs live for consistency ───────────
    if result.get("live") and not result["live"].get("error") and not result["live"].get("skipped"):
        _audit_unified_orders(result["dry"], result["live"])

    log.info(
        "Unified complete: dry=%d live=%d orders",
        len(result.get("dry", {}).get("orders", [])) if result.get("dry") else 0,
        len(result.get("live", {}).get("orders", [])) if result.get("live") else 0,
    )

    return result


def _audit_unified_orders(dry_result: dict, live_result: dict):
    """Compare dry vs live orders for consistency. Log anomalies."""
    dry_orders = {
        (o["city"], o["date"], o["bucket"], o["side"]): o for o in dry_result.get("orders", [])
    }
    live_orders = {
        (o["city"], o["date"], o["bucket"], o["side"]): o for o in live_result.get("orders", [])
    }

    # Orders in live but not dry (shouldn't happen — live has tighter lead filter)
    live_only = set(live_orders.keys()) - set(dry_orders.keys())
    if live_only:
        for key in live_only:
            o = live_orders[key]
            log.warning(
                "AUDIT: live-only order %s %s %s %s (edge=%+.1f%%) — no dry counterpart",
                *key,
                o.get("edge", 0) * 100,
            )

    # Orders in dry but not live (expected — dry has D-2 and more cities)
    dry_only = set(dry_orders.keys()) - set(live_orders.keys())

    # Orders in both — compare edges for divergence
    shared = set(dry_orders.keys()) & set(live_orders.keys())
    for key in shared:
        d_edge = dry_orders[key].get("edge", 0)
        l_edge = live_orders[key].get("edge", 0)
        if abs(d_edge - l_edge) > 0.02:
            log.warning(
                "AUDIT: edge divergence %s %s %s %s: dry=%+.1f%% live=%+.1f%%",
                *key,
                d_edge * 100,
                l_edge * 100,
            )

    log.info(
        "AUDIT: %d shared, %d dry-only, %d live-only orders",
        len(shared),
        len(dry_only),
        len(live_only),
    )


def _log_autoexec(run_id: str, mode: str, summary: dict):
    """Log autoexec run to collector_log for audit trail."""
    n_orders = len(summary.get("orders", []))
    n_signals = len(summary.get("signals", []))
    fills = summary.get("fills", {})

    msg_parts = [f"run={run_id}"]
    if fills.get("n_resolved"):
        msg_parts.append(f"resolved={fills['n_resolved']}")
    if summary.get("risk_blocked"):
        msg_parts.append(f"blocked={summary['risk_blocked']}")
    msg_parts.append(f"signals={n_signals}")
    msg_parts.append(f"orders={n_orders}")

    log_collection(
        collector=f"autoexec_{mode}",
        status="ok" if not summary.get("risk_blocked") else "blocked",
        message=" | ".join(msg_parts),
        rows=n_orders,
    )


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------


def main():
    # Determine mode: CLI flag > env var > default (dry)
    if "--unified" in sys.argv:
        config.setup_logging()
        print("=== Auto-Execution [UNIFIED dry+live] ===\n")
        result = auto_execute_unified()

        # Print unified summary
        print(f"\n{'=' * 50}")
        print(f"Run: {result.get('run_id', '?')}  Mode: UNIFIED")
        for mode_key in ("dry", "live"):
            sub = result.get(mode_key)
            if not sub or sub.get("error"):
                print(f"  {mode_key.upper()}: {'error' if sub else 'skipped'}")
                continue
            orders = sub.get("orders", [])
            signals = sub.get("signals", [])
            print(f"  {mode_key.upper()}: {len(signals)} signals, {len(orders)} orders")
            for o in orders:
                print(
                    f"    {o['side']:>3} {o['bucket']:<8} ${o['size_usd']:.2f} "
                    f"(edge={o['edge']:+.1%}) → {o['status']}"
                )
        print()
        pm = PositionManager()
        pm.print_positions()
        print()
        RiskLimits(position_mgr=pm).print_status()
        return

    if "--live" in sys.argv:
        mode = "live"
    elif "--dry" in sys.argv:
        mode = "dry"
    elif "--off" in sys.argv:
        mode = "off"
    else:
        mode = os.environ.get("AUTOEXEC_MODE", "dry").lower()

    config.setup_logging()

    print(f"=== Auto-Execution [{mode.upper()}] ===\n")

    if mode == "live":
        result = auto_execute_live()
    else:
        result = auto_execute(mode)

    # Print summary
    print(f"\n{'=' * 50}")
    print(f"Run: {result.get('run_id', '?')}  Mode: {result['mode']}")

    fills = result.get("fills", {})
    if fills and not fills.get("error"):
        print(
            f"Fills: {fills.get('n_filled', 0)} filled, "
            f"{fills.get('n_cancelled', 0)} cancelled, "
            f"{fills.get('n_resolved', 0)} resolved"
        )

    if result.get("risk_blocked"):
        print(f"Risk: BLOCKED — {result['risk_blocked']}")

    if result.get("risk_actions"):
        print(f"TP/SL: {', '.join(result['risk_actions'])}")

    signals = result.get("signals", [])
    orders = result.get("orders", [])
    print(f"Signals: {len(signals)}  Orders: {len(orders)}")

    for o in orders:
        print(
            f"  {o['side']:>3} {o['bucket']:<8} ${o['size_usd']:.2f} "
            f"(edge={o['edge']:+.1%}) → {o['status']}"
        )

    # Show positions
    print()
    pm = PositionManager()
    pm.print_positions()
    print()
    RiskLimits(position_mgr=pm).print_status()


if __name__ == "__main__":
    main()
