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
from collectors.station_collector import collect_metar
from collectors.wu_collector import collect_wu_daily
from config import setup_logging

log = logging.getLogger(__name__)

# Track per-city running max for event-driven intraday updates.
# Only trigger posterior narrowing when a city's running max actually changes.
_last_running_max: dict[str, float] = {}

# Cache morning priors to avoid re-fitting every 2 min.
# Keyed by (city, target_date), reset daily.
_morning_prior_cache: dict[tuple[str, str], dict[str, float]] = {}

# Cooldown: track positions we've already exited this session.
# Keyed by (city, date, bucket) — prevents repeated exit attempts.
_intraday_exit_cooldown: set[tuple[str, str, str]] = set()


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
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from models.live_tracker import live_signals
        from models.signals import _is_international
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

        # All cities with station observations
        tracker_cities = [name for name, cfg in config.CITIES.items() if cfg.get("stations")]

        n_orders = 0
        for city in tracker_cities:
            # Use per-city timezone for D-0 date (Asian cities may be a day ahead of NYC)
            city_cfg = config.CITIES.get(city, {})
            tz_name = city_cfg.get("tz", "America/New_York")
            city_tz = ZoneInfo(tz_name)
            city_now = datetime.now(city_tz)
            today = city_now.strftime("%Y-%m-%d")

            # Compute validation metrics (same as autoexec)
            local_hour = city_now.hour
            peak_hour = getattr(config, "DEFAULT_PEAK_HOUR_LOCAL", 15)
            mkt_date = datetime.strptime(today, "%Y-%m-%d").replace(hour=peak_hour, tzinfo=city_tz)
            hours_to_peak = round((mkt_date - city_now).total_seconds() / 3600, 1)
            local_lead = 0  # Always D-0

            # INTL hours-to-peak gate
            is_intl = _is_international(city)
            min_htp = config.INTL_MIN_HOURS_TO_PEAK if is_intl else config.US_MIN_HOURS_TO_PEAK
            if min_htp > 0 and hours_to_peak < min_htp:
                continue

            result = live_signals(today, city=city)
            if "error" in result or not result.get("actionable"):
                continue
            for s in result["actionable"]:
                order = execute_signal(
                    client,
                    s,
                    today,
                    dry_run,
                    position_mgr=pm,
                    city=city,
                    lead_hours=0,
                    local_hour=local_hour,
                    hours_to_peak=hours_to_peak,
                    local_lead=local_lead,
                )
                if order:
                    n_orders += 1
        if n_orders:
            log.info("D-0 fast [%s]: %d orders", mode, n_orders)
    except Exception as e:
        log.error("D-0 fast loop failed: %s", e)


def run_risk_check():
    """Fast risk monitor — runs every 3 min using snapshot prices already in DB.

    Checks TP/SL and resolution for all open positions. No extra CLOB API calls
    needed since market_collector just refreshed snapshots on the same 3-min cycle.

    Live mode: executes exits (limit sells for TP, records resolved).
    Dry mode: logs only.
    """
    try:
        from trading.risk import RiskMonitor

        live_mode = os.environ.get("LIVE_MODE", "false").lower() == "true"
        monitor = RiskMonitor()
        # Uses snapshot prices from DB (no price_fetcher = falls back to _price_from_snapshots)
        results = monitor.monitor_all(price_fetcher=None, dry_run=not live_mode)
        actions = [r for r in results if r.get("action") not in ("hold", "trail_update")]
        if actions:
            log.info(
                "Risk check: %d actions (%s)",
                len(actions),
                ", ".join(f"#{r['position']['id']}:{r['action']}" for r in actions),
            )

        # Auto-redeem resolved winners (live mode only)
        # Flow: snapshot → risk closes resolved positions → redeem claims payout at $1.00
        if live_mode:
            try:
                from trading.redeem import redeem_all

                result = redeem_all(dry_run=False)
                n = result.get("n_redeemable", 0)
                if n > 0:
                    log.info(
                        "Redeemed %d positions (%d conditions)", n, result.get("n_conditions", 0)
                    )
            except Exception as e:
                log.error("Redemption failed: %s", e)
    except Exception as e:
        log.error("Risk check failed: %s", e)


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


def run_auto_execute_unified():
    """Unified dry+live autoexec. Replaces separate dry/live jobs.

    Shares model fitting across modes, runs dry then live signals in one pass.
    Live is gated by LIVE_MODE=true (same as before).
    """
    try:
        from trading.autoexec import auto_execute_unified

        result = auto_execute_unified()
        dry_orders = len(result.get("dry", {}).get("orders", []))
        live_orders = len(result.get("live", {}).get("orders", []))
        log.info("Unified autoexec: dry=%d live=%d orders", dry_orders, live_orders)
    except Exception as e:
        log.error("Unified autoexec failed: %s", e)


def _check_exit_condition(side: str, signal: dict, max_so_far: float) -> str | None:
    """Check if an intraday signal warrants exiting a position.

    Returns exit reason string, or None if no exit needed.

    Exit conditions:
        YES + truncated: Running max exceeded bucket upper bound.
            The bucket can never be the final answer → YES is dead.
        NO + floor (prob > 40%): Running max is IN the bucket and model
            says >40% chance it stays there → NO is at risk.
    """
    if side == "YES" and signal.get("is_truncated"):
        return f"YES busted: bucket truncated (max={max_so_far:.1f})"

    if side == "NO" and signal.get("is_floor") and config.INTRADAY_NO_FLOOR_EXIT:
        narrowed_prob = signal.get("narrowed_prob", 0)
        if narrowed_prob > 0.40:
            return f"NO at risk: floor bucket (prob={narrowed_prob:.0%})"

    return None


def _manage_intraday_positions(
    city: str,
    target_date: str,
    signals: list[dict],
    max_so_far: float,
    dry_run: bool = True,
):
    """Match intraday signals to existing positions/orders and execute exits.

    Dry-run: looks up order_log for active dry-run orders, logs exits.
    Live: looks up positions table, records exits via PositionManager.
    """
    global _intraday_exit_cooldown

    signal_by_bucket = {s["bucket"]: s for s in signals}

    if dry_run:
        _manage_dryrun_exits(city, target_date, signal_by_bucket, max_so_far)
    else:
        _manage_live_exits(city, target_date, signal_by_bucket, max_so_far)


def _manage_dryrun_exits(city, target_date, signal_by_bucket, max_so_far):
    """Check dry-run orders against intraday signals and log exits."""
    global _intraday_exit_cooldown
    from collectors.db import open_db

    with open_db() as conn:
        orders = conn.execute(
            "SELECT id, bucket, side, price, size_usd FROM order_log "
            "WHERE market_date = ? AND city = ? AND status = 'dry_run' "
            "AND side IN ('YES', 'NO')",
            [target_date, city],
        ).fetchall()

        if not orders:
            return

        for oid, bucket, side, price, size in orders:
            cooldown_key = (city, target_date, bucket)
            if cooldown_key in _intraday_exit_cooldown:
                continue

            # Check DB for existing intraday exit (survives restarts)
            existing = conn.execute(
                "SELECT id FROM order_log "
                "WHERE market_date = ? AND city = ? AND bucket = ? "
                "AND status = 'intraday_exit' LIMIT 1",
                [target_date, city, bucket],
            ).fetchone()
            if existing:
                _intraday_exit_cooldown.add(cooldown_key)
                continue

            sig = signal_by_bucket.get(bucket)
            if not sig:
                continue

            exit_reason = _check_exit_condition(side, sig, max_so_far)
            if exit_reason:
                _intraday_exit_cooldown.add(cooldown_key)
                conn.execute(
                    "INSERT INTO order_log "
                    "(market_date, bucket, side, price, size_usd, "
                    "order_id, status, city, edge, lead_hours) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'intraday_exit', ?, ?, 0)",
                    [
                        target_date,
                        bucket,
                        f"EXIT_{side}",
                        price,
                        size,
                        f"intraday_{oid}",
                        city,
                        sig.get("edge"),
                    ],
                )
                conn.commit()
                log.info(
                    "Intraday EXIT [DRY] %s %s %s: %s (narrowed=%.2f)",
                    city,
                    side,
                    bucket,
                    exit_reason,
                    sig.get("narrowed_prob", 0),
                )


def _manage_live_exits(city, target_date, signal_by_bucket, max_so_far):
    """Check live positions against intraday signals and execute exits."""
    global _intraday_exit_cooldown
    from trading.positions import PositionManager
    from trading.risk import RiskMonitor

    pm = PositionManager()
    positions = pm.get_positions_for_date(target_date, city)

    if not positions:
        return

    monitor = RiskMonitor(pm)

    for pos in positions:
        if pos["status"] not in ("open", "partial_exit"):
            continue

        bucket = pos["bucket"]
        cooldown_key = (city, target_date, bucket)
        if cooldown_key in _intraday_exit_cooldown:
            continue

        sig = signal_by_bucket.get(bucket)
        if not sig:
            continue

        side = pos["side"]
        exit_reason = _check_exit_condition(side, sig, max_so_far)
        if exit_reason:
            _intraday_exit_cooldown.add(cooldown_key)

            current_price = monitor._price_from_snapshots(pos)
            if current_price is None:
                log.warning(
                    "No price for position #%d %s %s, skipping exit",
                    pos["id"],
                    city,
                    bucket,
                )
                continue

            pnl = (current_price - pos["entry_price"]) * pos["shares"]
            pm.record_exit(
                pos["id"],
                exit_type="intraday",
                exit_price=current_price,
                shares_exited=pos["shares"],
                pnl=pnl,
            )
            log.info(
                "Intraday EXIT [LIVE] #%d %s %s %s: %s (pnl=$%.2f)",
                pos["id"],
                city,
                side,
                bucket,
                exit_reason,
                pnl,
            )


def run_auto_execute_live():
    """Live trading autoexec with compounding equity. Gated by LIVE_MODE=true."""
    if os.environ.get("LIVE_MODE", "").lower() != "true":
        return
    try:
        from trading.autoexec import auto_execute_live

        result = auto_execute_live()
        n_orders = len(result.get("orders", []))
        if n_orders or result.get("risk_blocked"):
            log.info(
                "Autoexec LIVE: %d orders, blocked=%s",
                n_orders,
                result.get("risk_blocked", "no"),
            )
    except Exception as e:
        log.error("Auto-execute LIVE failed: %s", e)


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

        live_mode = os.environ.get("LIVE_MODE", "").lower() == "true"
        mode = "live" if live_mode else os.environ.get("AUTOEXEC_MODE", "dry").lower()
        dry_run = mode != "live"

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

                # --- #45: Intraday Position Management ---
                # Check existing positions against narrowed signals.
                # Exit YES positions when bucket is truncated (running max above).
                # Exit NO positions when running max is in bucket (floor, prob>40%).
                signals = result.get("signals", [])
                if signals:
                    _manage_intraday_positions(
                        city,
                        target_date,
                        signals,
                        data["max_so_far"],
                        dry_run,
                    )

            except Exception as e:
                log.warning("Intraday %s failed: %s", city, e)

    except Exception as e:
        log.error("METAR intraday failed: %s", e)


def _collect_nws():
    """Collect NWS/NOAA daily temps (K1 — Kalshi data). Scheduled at 10:00 UTC."""
    try:
        from collectors.nws_collector import collect_nws_daily

        n = collect_nws_daily()
        if n:
            log.info("NWS daily: %d rows collected", n)
    except Exception as e:
        log.error("NWS daily collection failed: %s", e)


def run_portfolio_sim():
    """Re-run portfolio simulation daily so dashboard stays current.

    Scheduled at 09:30 UTC — after WU collection (08:00) and cross-check (09:00),
    so all yesterday's orders are resolved before the sim runs.
    """
    import subprocess

    try:
        result = subprocess.run(
            [sys.executable, "-m", "scripts.portfolio_sim"],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=os.path.dirname(os.path.abspath(__file__)),
        )
        if result.returncode == 0:
            lines = result.stdout.strip().split("\n")
            saved = [line for line in lines if "Saved" in line]
            log.info("Portfolio sim complete: %s", saved[-1] if saved else "OK")
        else:
            log.error("Portfolio sim failed: %s", result.stderr[-300:])
    except subprocess.TimeoutExpired:
        log.error("Portfolio sim timed out (>180s)")
    except Exception as e:
        log.error("Portfolio sim error: %s", e)


def run_wu_cross_check():
    """Compare yesterday's METAR running max vs WU daily max for all cities.

    Flags discrepancies > 1°F (US) or > 0.5°C (international).
    Logs to data_quality_log table and via logger warnings.
    Scheduled at 09:00 UTC (1 hour after WU collection at 08:00).
    """
    import sqlite3
    from datetime import date, timedelta

    import collectors.db as collectors_db
    from collectors.station_collector import get_running_max_from_db
    from db_router import get_conn

    yesterday = (date.today() - timedelta(days=1)).isoformat()
    discrepancies = []
    checked = 0

    try:
        trading_conn = None
        weather_conn = None
        if collectors_db.DB_PATH != config.DB_PATH:
            trading_conn = sqlite3.connect(collectors_db.DB_PATH)
            weather_conn = sqlite3.connect(collectors_db.DB_PATH)
        else:
            trading_conn = get_conn("trading")
            weather_conn = get_conn("weather")
        try:
            # Ensure data_quality_log table exists
            trading_conn.execute(
                "CREATE TABLE IF NOT EXISTS data_quality_log ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "ts TEXT DEFAULT (datetime('now')), "
                "check_type TEXT NOT NULL, "
                "city TEXT, "
                "date TEXT, "
                "detail TEXT, "
                "severity TEXT DEFAULT 'warning')"
            )
            trading_conn.commit()

            for city_name, cfg in config.CITIES.items():
                is_celsius = cfg.get("temperature_unit") == "celsius"
                threshold = 0.5 if is_celsius else 1.0
                unit = "°C" if is_celsius else "°F"

                # Get WU daily max
                wu_row = weather_conn.execute(
                    "SELECT max_temp FROM main.wu_daily WHERE city = ? AND date = ?",
                    [city_name, yesterday],
                ).fetchone()
                if not wu_row:
                    continue
                wu_max = wu_row[0]

                # Get METAR running max from station_obs_hourly
                metar_data = get_running_max_from_db(city_name, yesterday)
                if not metar_data:
                    continue

                metar_max = metar_data["max_so_far"]
                checked += 1
                diff = abs(metar_max - wu_max)

                if diff > threshold:
                    severity = "critical" if diff > threshold * 3 else "warning"
                    detail = (
                        f"METAR={metar_max:.1f}{unit} vs WU={wu_max:.1f}{unit} "
                        f"(diff={diff:.1f}{unit})"
                    )
                    discrepancies.append(
                        {
                            "city": city_name,
                            "metar_max": metar_max,
                            "wu_max": wu_max,
                            "diff": diff,
                            "severity": severity,
                        }
                    )
                    trading_conn.execute(
                        "INSERT INTO data_quality_log "
                        "(check_type, city, date, detail, severity) "
                        "VALUES ('wu_metar_crosscheck', ?, ?, ?, ?)",
                        [city_name, yesterday, detail, severity],
                    )
                    log.warning("WU cross-check %s %s: %s", city_name, yesterday, detail)

            trading_conn.commit()
        finally:
            if weather_conn:
                weather_conn.close()
            if trading_conn:
                trading_conn.close()

        if discrepancies:
            log.warning(
                "WU cross-check: %d/%d cities with discrepancies for %s",
                len(discrepancies),
                checked,
                yesterday,
            )
        else:
            log.info(
                "WU cross-check: all %d cities within threshold for %s",
                checked,
                yesterday,
            )
    except Exception as e:
        log.error("WU cross-check failed: %s", e)


def run_all_once(include_forecasts: bool = False):
    """Run collectors once on startup.

    V1 collectors DISABLED since wave 7b (2026-03-26) — V2 handles all collection.
    Only WU daily and METAR (not in V2) still run here.
    """
    log.info("=== V1 startup: collectors disabled (V2 handles collection) ===")
    # V2 handles forecast, ensemble, station, market collection.
    # Only collect METAR (intraday, not in V2) on startup.
    collect_metar()
    log.info("=== Startup finished (METAR only) ===")


def main():
    setup_logging()

    # Credentials gate — fail fast before starting any jobs.
    try:
        from config.credentials import (  # noqa: PLC0415
            print_credentials_report,
            validate_required_credentials,
        )

        print_credentials_report("scheduler")
        result = validate_required_credentials("scheduler")
        if not result["ok"]:
            log.error(
                "SCHEDULER STARTUP ABORT: missing required credentials: %s", result["missing"]
            )
            sys.exit(1)
        if result["warnings"]:
            log.warning(
                "SCHEDULER STARTUP: missing soft-required credentials: %s", result["warnings"]
            )
    except SystemExit:
        raise
    except Exception:
        log.exception("Credentials gate raised unexpectedly — proceeding (non-fatal)")

    init_db()

    include_forecasts = "--with-forecasts" in sys.argv
    run_all_once(include_forecasts=include_forecasts)

    if "--once" in sys.argv:
        return

    scheduler = BlockingScheduler(
        job_defaults={
            "coalesce": True,
            "max_instances": 1,
            "misfire_grace_time": 600,  # Skip jobs missed by >10 minutes
        }
    )

    # V1 collectors DISABLED — V2 async collectors handle all collection (wave 7b, 2026-03-26).
    # Dual collectors doubled API calls and caused Open-Meteo 429 rate limits.
    # V2 collectors: forecast (smart poll 60s), station (15m), ensemble (6h), market (3m).
    # scheduler.add_job(collect_forecasts, "interval", minutes=60, id="forecasts")
    # scheduler.add_job(collect_ensembles, "interval", hours=6, id="ensembles")
    # scheduler.add_job(collect_stations, "interval", minutes=15, id="stations")
    # scheduler.add_job(collect_markets, "interval", minutes=3, id="markets")
    # V1 trading jobs DISABLED (R1 refactor, 2026-03-31) — V2 handles all signal
    # generation, execution, risk monitoring, and position management.
    # V2 equivalents: signal_engine (event-driven), oms, risk_gate, exit_monitor,
    # position_manager, hrrr_watcher. Disabling saves CPU and prevents duplicate
    # dry-run orders in order_log. Safe because:
    #   - V2 doesn't read order_log for trading decisions (has v2_orders)
    #   - V2 doesn't import from trading/ (except exchange.py → _get_clob_client)
    #   - WU collector, cross-check, and portfolio_sim remain active below
    # scheduler.add_job(run_risk_check, "interval", minutes=3, id="risk_check")
    # scheduler.add_job(run_metar_intraday, "interval", minutes=2, id="metar_intraday")
    # scheduler.add_job(run_auto_execute_unified, "interval", minutes=30, id="autoexec_unified")
    # scheduler.add_job(run_d0_fast, "interval", minutes=5, id="d0_fast")
    # scheduler.add_job(
    #     run_hrrr_morning,
    #     "cron",
    #     hour="8-12",
    #     minute=15,
    #     timezone="America/New_York",
    #     id="hrrr_morning",
    # )

    # V1 data jobs — STILL ACTIVE (V2 has no WU collector or portfolio sim)
    scheduler.add_job(collect_wu_daily, "cron", hour=8, minute=0, id="collect_wu_daily")
    scheduler.add_job(run_wu_cross_check, "cron", hour=9, minute=0, id="wu_cross_check")
    scheduler.add_job(run_portfolio_sim, "cron", hour=9, minute=30, id="portfolio_sim")
    # NWS/NOAA daily collector (K1 — Kalshi data, decoupled from WU)
    scheduler.add_job(_collect_nws, "cron", hour=10, minute=0, id="collect_nws_daily")

    log.info("Scheduler started (R1 slim mode — V2 handles trading). Ctrl+C to stop.")
    log.info(
        "  ACTIVE: wu_daily 08:00 UTC | wu_cross_check 09:00 UTC | portfolio_sim 09:30 UTC | nws_daily 10:00 UTC"
    )
    log.info(
        "  DISABLED (V2 handles): collectors, autoexec, risk_check, d0_fast, hrrr_morning, metar_intraday"
    )

    try:
        scheduler.start()
    except KeyboardInterrupt:
        log.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
