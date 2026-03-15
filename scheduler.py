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
from collectors.station_collector import collect_metar, collect_stations
from collectors.wu_collector import collect_wu_daily
from config import setup_logging

log = logging.getLogger(__name__)

# Track per-city running max for event-driven intraday updates.
# Only trigger posterior narrowing when a city's running max actually changes.
_last_running_max: dict[str, float] = {}

# Cache morning priors to avoid re-fitting every 2 min.
# Keyed by (city, target_date), reset daily.
_morning_prior_cache: dict[tuple[str, str], dict[str, float]] = {}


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


def run_metar_intraday():
    """Fetch METARs for all 21 cities; trigger intraday signals on running max changes."""
    global _last_running_max, _morning_prior_cache
    try:
        running_maxes = collect_metar()
        if not running_maxes:
            return

        # Detect cities where running max changed
        changed_cities = []
        for city, data in running_maxes.items():
            prev = _last_running_max.get(city)
            current = data["max_so_far"]
            if prev is None or current > prev:
                changed_cities.append(city)
                _last_running_max[city] = current

        if not changed_cities:
            return

        log.info("Running max changed for %d cities: %s", len(changed_cities), changed_cities)

        # Generate intraday signals for changed cities
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from models.signals import generate_intraday_signals

        for city in changed_cities:
            try:
                data = running_maxes[city]
                cfg = config.CITIES.get(city)
                if not cfg:
                    continue

                tz = ZoneInfo(cfg["tz"])
                now_local = datetime.now(tz)
                target_date = now_local.strftime("%Y-%m-%d")
                hour = now_local.hour
                minute = now_local.minute

                # Clear stale morning prior cache (wrong date)
                cache_key = (city, target_date)
                stale_keys = [
                    k for k in _morning_prior_cache if k[0] == city and k[1] != target_date
                ]
                for k in stale_keys:
                    del _morning_prior_cache[k]

                # Use cached morning priors if available
                morning_probs = _morning_prior_cache.get(cache_key)

                result = generate_intraday_signals(
                    target_date=target_date,
                    city=city,
                    max_so_far=data["max_so_far"],
                    hour_local=hour,
                    minute=minute,
                    morning_probs=morning_probs,
                    bankroll=config.BANKROLL,
                )

                if "error" in result:
                    log.warning("Intraday %s: %s", city, result["error"])
                    continue

                # Cache morning priors for next call
                if result.get("morning_probs") and cache_key not in _morning_prior_cache:
                    _morning_prior_cache[cache_key] = result["morning_probs"]

                n_act = result.get("n_actionable", 0)
                if n_act > 0:
                    best = result["best_trade"]
                    log.info(
                        "Intraday %s: α=%.2f, max=%.1f°%s, %d signals, best=%s %s edge=%+.1f%%",
                        city,
                        result["alpha"],
                        data["max_so_far"],
                        data["unit"],
                        n_act,
                        best["side"],
                        best["bucket"],
                        best["edge"] * 100,
                    )
            except Exception as e:
                log.warning("Intraday %s failed: %s", city, e)

    except Exception as e:
        log.error("METAR intraday failed: %s", e)


def run_all_once():
    """Run every collector once immediately."""
    log.info("=== Running all collectors ===")
    collect_forecasts()
    collect_ensembles()
    collect_stations()
    collect_markets()
    collect_metar()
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
    scheduler.add_job(run_metar_intraday, "interval", minutes=2, id="metar_intraday")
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
    scheduler.add_job(collect_wu_daily, "cron", hour=8, minute=0, id="collect_wu_daily")

    log.info("Scheduler started. Ctrl+C to stop.")
    log.info(
        "  forecasts: every 60m | ensembles: every 6h | stations: every 15m | markets: every 3m"
    )
    log.info(
        "  metar_intraday: every 2m | autoexec: every 30m (mode=%s) | d0_fast: every 5m",
        autoexec_mode,
    )
    log.info("  hrrr_morning: 8:15-12:15 ET | wu_daily: 08:00 UTC")

    try:
        scheduler.start()
    except KeyboardInterrupt:
        log.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
