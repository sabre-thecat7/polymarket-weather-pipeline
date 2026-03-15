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
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from collectors.db import log_collection
from trading.fills import FillTracker
from trading.positions import PositionManager
from trading.risk import RiskLimits

log = logging.getLogger(__name__)

# Tiered MIN_EDGE by lead day.
# D-1 raised to 8% (2026-03-15): D-1 lotto was 0% win rate (-$3,206),
# D-1 core 16% win. Only expensive NOs profitable at D-1.
# D-3 disabled — confirmed zero edge (-0.2%).
EDGE_BY_LEAD = {
    48: 0.05,  # D-2: 5% — tighter than before, unproven lead time
    24: 0.08,  # D-1: 8% — raised from 3%, cuts losing lottos/core
    0: 0.05,  # D-0: 5% — primary trading window, proven edge
}
MAX_LEAD_HOURS = 48  # Don't trade beyond D-2


def get_tradeable_dates(city: str = "NYC", db_path: Optional[str] = None) -> list[dict]:
    """
    Find market dates that are open for trading for a given city.

    Returns dates where:
        - Market snapshots exist
        - Date is today (D-0) or tomorrow (D-1)
        - Market is not yet resolved
    """
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    try:
        # Use the city's local timezone to determine "today", not NYC server time.
        # This fixes lead-time mislabeling for international cities:
        # e.g., Seoul D-0 was labeled D-1 when computed from NYC's date.
        tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
        city_now = datetime.now(ZoneInfo(tz_name))

        today = city_now.strftime("%Y-%m-%d")
        tomorrow = (city_now + timedelta(days=1)).strftime("%Y-%m-%d")
        day_after = (city_now + timedelta(days=2)).strftime("%Y-%m-%d")

        rows = conn.execute(
            """
            SELECT market_date,
                   MAX(fetch_ts) as latest_fetch,
                   COUNT(DISTINCT bucket_label) as n_buckets
            FROM market_snapshots
            WHERE city = ?
              AND market_date IN (?, ?, ?)
            GROUP BY market_date
            ORDER BY market_date
        """,
            [city, today, tomorrow, day_after],
        ).fetchall()

        dates = []
        for r in rows:
            market_date = r[0]
            delta = (datetime.strptime(market_date, "%Y-%m-%d").date() - city_now.date()).days
            lead_label = f"D-{delta}" if delta >= 0 else "PAST"
            # Compute appropriate lead_hours for the model
            lead_hours = max(0, delta * 24)

            # Skip D-3+ (confirmed zero edge, Polymarket only has D-0/D-1/D-2)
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
    conn = sqlite3.connect(config.DB_PATH)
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


def auto_execute(mode: str = "dry") -> dict:
    """
    Main auto-execution loop. Runs the full pipeline:

    1. Check fills on pending orders
    2. Check for resolved markets
    3. Run risk monitor on open positions
    4. Generate signals for tradeable dates
    5. Place orders (if mode == "live")

    Args:
        mode: "dry" (log only), "live" (execute), "off" (skip)

    Returns summary dict with all actions taken.
    """
    if mode == "off":
        log.info("Autoexec: mode=off, skipping")
        return {"mode": "off", "skipped": True}

    dry_run = mode != "live"
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    summary = {
        "run_id": run_id,
        "mode": mode,
        "ts": datetime.now().isoformat(),
        "fills": {},
        "resolutions": {},
        "risk_actions": [],
        "signals": [],
        "orders": [],
    }

    log.info("=== Autoexec [%s] run=%s ===", mode.upper(), run_id)

    # Step 1+2: Check fills and resolutions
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

    # Step 3: Risk monitor — TP/SL/trailing on open positions
    try:
        from trading.risk import RiskMonitor

        monitor = RiskMonitor()
        # Risk monitor executes exits even in dry autoexec mode,
        # because TP/SL should always be enforced once positions exist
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

    # Step 3c: Live tracker — confirmed D-0 outcomes from station obs
    try:
        from models.live_tracker import live_signals as live_tracker_signals
        from trading.executor import _get_clob_client, execute_signal

        tracker_orders = []
        # Only cities with station data
        tracker_cities = [name for name, cfg in config.CITIES.items() if cfg.get("stations")]
        dry_run = mode != "live"
        client = None if dry_run else _get_clob_client()
        pm_tracker = PositionManager()
        for city in tracker_cities:
            today = datetime.now().strftime("%Y-%m-%d")
            result = live_tracker_signals(today, city=city)
            if "error" in result or not result.get("actionable"):
                continue
            for s in result["actionable"]:
                order = execute_signal(
                    client, s, today, dry_run, position_mgr=pm_tracker, city=city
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

    # Step 4: Risk gate check before new orders
    pm = PositionManager()
    risk = RiskLimits(position_mgr=pm)
    can_trade, reason = risk.can_trade()
    if not can_trade:
        log.info("Risk gate blocked: %s", reason)
        summary["risk_blocked"] = reason
        _log_autoexec(run_id, mode, summary)
        return summary

    # Step 5: Find tradeable dates across all trade_enabled cities
    # DB override (calibration_state.trade_enabled) takes precedence over config
    trade_cities = _get_trade_enabled_cities()
    if not trade_cities:
        log.info("No cities with trade_enabled=True")
        summary["no_cities"] = True
        _log_autoexec(run_id, mode, summary)
        return summary

    all_dates = []
    for city in trade_cities:
        all_dates.extend(get_tradeable_dates(city=city))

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

    from models.bayesian_temp import BayesianTempModel
    from models.signals import _load_city_deployed_capital, generate_signals
    from trading.executor import DEFAULT_BANKROLL, _get_clob_client, execute_signal

    client = None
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
    model_cache = {}

    loop_deployed_by_date = {}  # Track portfolio spend per market_date within this loop
    loop_deployed_by_city_date = {}  # Track per-city spend per market_date
    loop_deployed_total = 0.0  # Track total spend across all dates

    for date_info in all_dates:
        target_date = date_info["market_date"]
        lead_hours = date_info["lead_hours"]
        city = date_info["city"]

        # Global budget gate: cap spend per loop.
        # Matches MAX_PORTFOLIO_EXPOSURE so all cities can fire in a single run.
        # Tune down for live if needed — dry-run stress tests this.
        budget_pct = 0.80
        max_loop_budget = DEFAULT_BANKROLL * budget_pct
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

        min_edge = EDGE_BY_LEAD.get(lead_hours, 0.08)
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
        city_budget = DEFAULT_BANKROLL * city_alloc * MAX_PORTFOLIO_EXPOSURE
        # Subtract what this city already has deployed (DB + this loop)
        db_city_deployed = _load_city_deployed_capital(config.DB_PATH, city, target_date)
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
            result = generate_signals(
                target_date,
                lead_hours,
                city=city,
                bankroll=DEFAULT_BANKROLL,
                extra_deployed=loop_deployed_by_date.get(target_date, 0.0),
                max_city_spend=city_remaining,
                model=cached_model,
            )
        except Exception as e:
            log.error("Signal generation failed for %s %s: %s", city, target_date, e)
            continue

        if "error" in result:
            log.warning("Signals error for %s %s: %s", city, target_date, result["error"])
            continue

        # Re-check risk gate (may have changed after earlier orders)
        can_trade, reason = risk.can_trade()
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
            from trading.dry_pnl import resolve_dry_orders

            resolve_dry_orders()
        except Exception as e:
            log.error("Dry-run resolution failed: %s", e)

    n_orders = len(summary["orders"])
    log.info(
        "Autoexec complete: %d signals, %d orders (%s)", len(summary["signals"]), n_orders, mode
    )

    _log_autoexec(run_id, mode, summary)
    return summary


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
