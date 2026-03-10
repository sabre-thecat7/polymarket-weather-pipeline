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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from collectors.db import log_collection
from trading.positions import PositionManager
from trading.risk import RiskLimits
from trading.fills import FillTracker

log = logging.getLogger(__name__)


def get_tradeable_dates(db_path: Optional[str] = None) -> list[dict]:
    """
    Find market dates that are open for trading.

    Returns dates where:
        - Market snapshots exist
        - Date is today (D-0) or tomorrow (D-1)
        - Market is not yet resolved
    """
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")

        rows = conn.execute("""
            SELECT market_date,
                   MAX(fetch_ts) as latest_fetch,
                   COUNT(DISTINCT bucket_label) as n_buckets
            FROM market_snapshots
            WHERE city = 'NYC'
              AND market_date IN (?, ?)
            GROUP BY market_date
            ORDER BY market_date
        """, [today, tomorrow]).fetchall()

        dates = []
        for r in rows:
            market_date = r[0]
            delta = (datetime.strptime(market_date, "%Y-%m-%d").date()
                     - datetime.now().date()).days
            lead_label = f"D-{delta}" if delta >= 0 else "PAST"
            # Compute appropriate lead_hours for the model
            lead_hours = max(0, delta * 24)

            dates.append({
                "market_date": market_date,
                "lead_label": lead_label,
                "lead_hours": lead_hours,
                "n_buckets": r[2],
                "latest_fetch": r[1],
            })

        return dates
    finally:
        conn.close()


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
            log.info("Fills: %d filled, %d resolved (pnl=$%.2f)",
                     fill_result["n_filled"], fill_result["n_resolved"],
                     fill_result["total_resolution_pnl"])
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

    # Step 4: Risk gate check before new orders
    pm = PositionManager()
    risk = RiskLimits(position_mgr=pm)
    can_trade, reason = risk.can_trade()
    if not can_trade:
        log.info("Risk gate blocked: %s", reason)
        summary["risk_blocked"] = reason
        _log_autoexec(run_id, mode, summary)
        return summary

    # Step 5: Find tradeable dates and generate signals
    dates = get_tradeable_dates()
    if not dates:
        log.info("No tradeable dates found")
        summary["no_dates"] = True
        _log_autoexec(run_id, mode, summary)
        return summary

    from trading.executor import (
        execute_signal, _get_clob_client, DEFAULT_BANKROLL
    )
    from models.signals import generate_signals

    client = None
    if not dry_run:
        try:
            client = _get_clob_client()
        except Exception as e:
            log.error("CLOB client init failed: %s", e)
            summary["clob_error"] = str(e)
            _log_autoexec(run_id, mode, summary)
            return summary

    for date_info in dates:
        target_date = date_info["market_date"]
        lead_hours = date_info["lead_hours"]

        log.info("Signals for %s (%s, lead=%dh)",
                 target_date, date_info["lead_label"], lead_hours)

        try:
            result = generate_signals(
                target_date, lead_hours, bankroll=DEFAULT_BANKROLL
            )
        except Exception as e:
            log.error("Signal generation failed for %s: %s", target_date, e)
            continue

        if "error" in result:
            log.warning("Signals error for %s: %s", target_date, result["error"])
            continue

        # Re-check risk gate (may have changed after earlier orders)
        can_trade, reason = risk.can_trade()
        if not can_trade:
            log.info("Risk gate blocked mid-loop: %s", reason)
            break

        actionable = [s for s in result["signals"]
                      if s["side"] in ("YES", "NO")]

        for signal in actionable:
            signal_info = {
                "date": target_date,
                "bucket": signal["bucket"],
                "side": signal["side"],
                "edge": signal["edge"],
                "size_usd": signal["size_usd"],
                "tier": signal["tier"],
            }
            summary["signals"].append(signal_info)

            try:
                order = execute_signal(
                    client, signal, target_date, dry_run, position_mgr=pm
                )
                if order and order.get("status") in ("placed", "dry_run"):
                    summary["orders"].append({
                        **signal_info,
                        "status": order["status"],
                        "order_id": order.get("order_id"),
                    })
            except Exception as e:
                log.error("Order failed for %s %s %s: %s",
                          signal["side"], signal["bucket"], target_date, e)

    n_orders = len(summary["orders"])
    log.info("Autoexec complete: %d signals, %d orders (%s)",
             len(summary["signals"]), n_orders, mode)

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
    print(f"\n{'='*50}")
    print(f"Run: {result.get('run_id', '?')}  Mode: {result['mode']}")

    fills = result.get("fills", {})
    if fills and not fills.get("error"):
        print(f"Fills: {fills.get('n_filled', 0)} filled, "
              f"{fills.get('n_cancelled', 0)} cancelled, "
              f"{fills.get('n_resolved', 0)} resolved")

    if result.get("risk_blocked"):
        print(f"Risk: BLOCKED — {result['risk_blocked']}")

    if result.get("risk_actions"):
        print(f"TP/SL: {', '.join(result['risk_actions'])}")

    signals = result.get("signals", [])
    orders = result.get("orders", [])
    print(f"Signals: {len(signals)}  Orders: {len(orders)}")

    for o in orders:
        print(f"  {o['side']:>3} {o['bucket']:<8} ${o['size_usd']:.2f} "
              f"(edge={o['edge']:+.1%}) → {o['status']}")

    # Show positions
    print()
    pm = PositionManager()
    pm.print_positions()
    print()
    RiskLimits(position_mgr=pm).print_status()


if __name__ == "__main__":
    main()
