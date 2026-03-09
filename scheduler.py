"""
Main entry point for the weather data pipeline.
Runs all collectors on their scheduled intervals via APScheduler.

Usage:
    python scheduler.py          # Run all collectors once, then start scheduler
    python scheduler.py --once   # Run all collectors once and exit
"""

import logging
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import setup_logging
from apscheduler.schedulers.blocking import BlockingScheduler
from collectors.db import init_db
from collectors.forecast_collector import collect_forecasts
from collectors.ensemble_collector import collect_ensembles
from collectors.station_collector import collect_stations
from collectors.market_collector import collect_markets

log = logging.getLogger(__name__)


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
            "misfire_grace_time": None,  # Always run missed jobs on wake
        }
    )

    scheduler.add_job(collect_forecasts, "interval", minutes=60, id="forecasts")
    scheduler.add_job(collect_ensembles, "interval", hours=6, id="ensembles")
    scheduler.add_job(collect_stations, "interval", minutes=60, id="stations")
    scheduler.add_job(collect_markets, "interval", minutes=30, id="markets")

    log.info("Scheduler started. Ctrl+C to stop.")
    log.info("  forecasts: every 60 min | ensembles: every 6h | stations: every 60 min | markets: every 30 min")

    try:
        scheduler.start()
    except KeyboardInterrupt:
        log.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
