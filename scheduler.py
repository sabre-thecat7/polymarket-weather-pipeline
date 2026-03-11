"""
Main entry point for the weather data pipeline.
Runs all collectors on their scheduled intervals via APScheduler.

Usage:
    python scheduler.py          # Run all collectors once, then start scheduler
    python scheduler.py --once   # Run all collectors once and exit
"""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from apscheduler.schedulers.blocking import BlockingScheduler

import config
from collectors.db import init_db
from collectors.ensemble_collector import collect_ensembles
from collectors.forecast_collector import collect_forecasts
from collectors.market_collector import collect_markets
from collectors.station_collector import collect_stations
from config import setup_logging

log = logging.getLogger(__name__)


def run_hrrr_morning():
    """HRRR Morning Play: D-0 high-confidence signal after HRRR 12z update."""
    try:
        from trading.hrrr_morning import run_hrrr_morning as hrrr

        mode = os.environ.get("AUTOEXEC_MODE", "dry").lower()
        result = hrrr(mode)
        n_orders = len(result.get("orders", []))
        if n_orders:
            log.info("HRRR morning [%s]: %d orders", mode, n_orders)
    except Exception as e:
        log.error("HRRR morning failed: %s", e)


def run_d0_fast():
    """Fast D-0 loop: live tracker confirmed outcomes only.

    Runs every 5 min to catch confirmed buckets quickly.
    Skips the full Bayesian model fitting — that stays on the 30-min cycle.
    """
    try:
        from models.live_tracker import live_signals
        from trading.executor import _get_clob_client, execute_signal
        from trading.positions import PositionManager
        from trading.risk import RiskLimits

        mode = os.environ.get("AUTOEXEC_MODE", "dry").lower()
        if mode == "off":
            return

        dry_run = mode != "live"
        pm = PositionManager()
        risk = RiskLimits(position_mgr=pm)
        can_trade, reason = risk.can_trade()
        if not can_trade:
            return

        client = None if dry_run else _get_clob_client()
        today = __import__("datetime").datetime.now().strftime("%Y-%m-%d")

        # All cities with station observations
        tracker_cities = [name for name, cfg in config.CITIES.items() if cfg.get("stations")]

        n_orders = 0
        for city in tracker_cities:
            result = live_signals(today, city=city)
            if "error" in result or not result.get("actionable"):
                continue
            for s in result["actionable"]:
                order = execute_signal(client, s, today, dry_run, position_mgr=pm, city=city)
                if order:
                    n_orders += 1
        if n_orders:
            log.info("D-0 fast [%s]: %d orders", mode, n_orders)
    except Exception as e:
        log.error("D-0 fast loop failed: %s", e)


def run_auto_execute():
    """Auto-execution loop: fills + risk monitor + signal generation + orders."""
    try:
        from trading.autoexec import auto_execute

        mode = os.environ.get("AUTOEXEC_MODE", "dry").lower()
        result = auto_execute(mode)
        n_orders = len(result.get("orders", []))
        if n_orders or result.get("risk_blocked"):
            log.info(
                "Autoexec [%s]: %d orders, blocked=%s",
                mode,
                n_orders,
                result.get("risk_blocked", "no"),
            )
    except Exception as e:
        log.error("Auto-execute failed: %s", e)


def run_all_once():
    """Run every collector once immediately."""
    log.info("=== Running all collectors ===")
    collect_forecasts()
    collect_ensembles()
    collect_stations()
    collect_markets()
    log.info("=== All collectors finished ===")


def main():
    setup_logging()
    init_db()

    run_all_once()

    if "--once" in sys.argv:
        return

    scheduler = BlockingScheduler(
        job_defaults={
            "coalesce": True,
            "max_instances": 1,
            "misfire_grace_time": 600,  # Skip jobs missed by >10 minutes
        }
    )

    autoexec_mode = os.environ.get("AUTOEXEC_MODE", "dry").lower()

    scheduler.add_job(collect_forecasts, "interval", minutes=60, id="forecasts")
    scheduler.add_job(collect_ensembles, "interval", hours=6, id="ensembles")
    scheduler.add_job(collect_stations, "interval", minutes=15, id="stations")
    scheduler.add_job(collect_markets, "interval", minutes=3, id="markets")
    scheduler.add_job(run_auto_execute, "interval", minutes=30, id="autoexec")
    scheduler.add_job(run_d0_fast, "interval", minutes=5, id="d0_fast")
    scheduler.add_job(
        run_hrrr_morning,
        "cron",
        hour="8-12",
        minute=15,
        timezone="America/New_York",
        id="hrrr_morning",
    )

    log.info("Scheduler started. Ctrl+C to stop.")
    log.info(
        "  forecasts: every 60m | ensembles: every 6h | stations: every 15m | markets: every 3m"
    )
    log.info(
        "  autoexec: every 30m (mode=%s) | d0_fast: every 5m | hrrr_morning: 8:15-12:15 ET",
        autoexec_mode,
    )

    try:
        scheduler.start()
    except KeyboardInterrupt:
        log.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
