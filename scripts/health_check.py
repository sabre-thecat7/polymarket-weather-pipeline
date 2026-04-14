"""
Health check for the weather data pipeline.

Checks collector freshness, data quality, coverage gaps, and DB integrity.
Exit code 0 = healthy, 1 = warnings, 2 = critical.

Usage:
    uv run python -m scripts.health_check
    uv run python -m scripts.health_check --post-restart

The default report is broad. `--post-restart` is a faster operational gate that
focuses on current liveness and skips historical or maintenance-only warnings.

For deep SQLite verification, use scripts.db_maintenance instead of this script.
"""

import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collectors.db import get_db
from db_router import DB_PATHS, TIER_TABLES, get_conn, get_tier_tables, is_split

VERBOSE = "--verbose" in sys.argv or "-v" in sys.argv
POST_RESTART = "--post-restart" in sys.argv
FAST_DB_WAL_WARN_MB = 1024

# Max minutes since last successful collection before alerting.
COLLECTOR_THRESHOLDS = {
    "forecast": 90,  # runs every 60 min
    "ensemble": 420,  # runs every 6h
    "station": 90,  # runs every 60 min
    "market": 45,  # runs every 30 min
}

# Minimum expected rows per collection cycle.
MIN_ROWS_PER_RUN = {
    "forecast": 3,  # 3 models × N dates
    "ensemble": 2,  # 2 models
    "station": 1,  # at least 1 station
    "market": 9,  # at least 1 event × 9 buckets
}


def _parse_obs_ts(value: str):
    try:
        obs_time = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if obs_time.tzinfo is None:
            obs_time = obs_time.replace(tzinfo=timezone.utc)
        return obs_time
    except (ValueError, TypeError, AttributeError):
        return None


def _section(title):
    print(f"\n{'─' * 50}")
    print(f"  {title}")
    print(f"{'─' * 50}")


def check_collector_freshness(conn, issues):
    """Check each collector has run recently and successfully."""
    _section("COLLECTOR STATUS")

    for collector, max_minutes in COLLECTOR_THRESHOLDS.items():
        # Last successful run.
        ok_row = conn.execute(
            "SELECT ts, rows_inserted FROM collector_log "
            "WHERE collector = ? AND status = 'ok' "
            "ORDER BY ts DESC LIMIT 1",
            (collector,),
        ).fetchone()

        # Last run of any status.
        last_row = conn.execute(
            "SELECT ts, status, message FROM collector_log "
            "WHERE collector = ? ORDER BY ts DESC LIMIT 1",
            (collector,),
        ).fetchone()

        if not ok_row:
            issues.append(("CRIT", f"{collector}: never completed successfully"))
            print(f"  {collector:>10}  ✗ NEVER RUN")
            continue

        ts, rows = ok_row
        minutes_ago = conn.execute(
            "SELECT CAST((julianday('now') - julianday(?)) * 1440 AS INTEGER)",
            (ts,),
        ).fetchone()[0]

        # Check if last run was an error (even if a previous one was ok).
        last_ts, last_status, last_msg = last_row
        if last_status != "ok" and last_ts != ts:
            issues.append(("WARN", f"{collector}: last run errored — {last_msg}"))

        min_rows = MIN_ROWS_PER_RUN.get(collector, 1)
        row_flag = ""
        if rows < min_rows:
            issues.append(("WARN", f"{collector}: only {rows} rows (expected ≥{min_rows})"))
            row_flag = " ⚠ low"

        if minutes_ago > max_minutes:
            issues.append(
                ("CRIT", f"{collector}: stale — {minutes_ago}m ago (limit {max_minutes}m)")
            )
            print(f"  {collector:>10}  ✗ STALE  {minutes_ago}m ago  ({rows} rows{row_flag})")
        else:
            print(f"  {collector:>10}  ✓  {minutes_ago}m ago  ({rows} rows{row_flag})")

    # Recent error rate.
    error_count = conn.execute(
        "SELECT COUNT(*) FROM collector_log "
        "WHERE status != 'ok' AND ts > datetime('now', '-24 hours')"
    ).fetchone()[0]
    if error_count > 0:
        total = conn.execute(
            "SELECT COUNT(*) FROM collector_log WHERE ts > datetime('now', '-24 hours')"
        ).fetchone()[0]
        pct = error_count / total * 100 if total else 0
        print(f"\n  Errors (24h): {error_count}/{total} ({pct:.0f}%)")
        if pct > 20:
            issues.append(("WARN", f"High error rate: {pct:.0f}% in last 24h"))


def check_table_sizes(conn, issues):
    """Report table row counts and flag anomalies."""
    _section("TABLE SIZES")

    # Table names are hardcoded constants — validated against known set.
    KNOWN_TABLES = frozenset(
        {
            "nwp_forecasts",
            "ensemble_forecasts",
            "station_obs_hourly",
            "station_daily",
            "market_snapshots",
            "order_log",
            "collector_log",
            "raw_responses",
            "tp_tracking",
            "spread_log",
            "live_equity_log",
        }
    )
    tables = [
        ("nwp_forecasts", 100),
        ("ensemble_forecasts", 50),
        ("station_obs_hourly", 100),
        ("station_daily", 50),
        ("market_snapshots", 100),
        ("order_log", 0),
        ("collector_log", 10),
        ("raw_responses", 50),
        ("tp_tracking", 0),
        ("spread_log", 0),
        ("live_equity_log", 0),
    ]

    for table, min_expected in tables:
        if table not in KNOWN_TABLES:
            continue
        try:
            count = conn.execute(f"SELECT COUNT(*) FROM [{table}]").fetchone()[0]
        except Exception as e:
            count = 0
            if VERBOSE:
                print(f"  {table}: query failed — {e}")
        flag = " ⚠ low" if count < min_expected else ""
        print(f"  {table:>22}: {count:>8,} rows{flag}")
        if count < min_expected and min_expected > 0:
            issues.append(("WARN", f"{table}: only {count} rows (expected ≥{min_expected})"))


def check_data_freshness(conn, issues):
    """Check that key tables have recent data."""
    _section("DATA FRESHNESS")

    # Hardcoded table/column pairs — safe from injection.
    FRESHNESS_QUERIES = {
        "nwp_forecasts:fetch_ts": "SELECT MAX(fetch_ts) FROM nwp_forecasts",
        "ensemble_forecasts:fetch_ts": "SELECT MAX(fetch_ts) FROM ensemble_forecasts",
        "station_obs_hourly:obs_time": "SELECT MAX(obs_time) FROM station_obs_hourly",
        "station_daily:date": "SELECT MAX(date) FROM station_daily",
        "market_snapshots:fetch_ts": "SELECT MAX(fetch_ts) FROM market_snapshots",
    }
    checks = [
        ("nwp_forecasts:fetch_ts", "Latest NWP fetch", True),
        ("ensemble_forecasts:fetch_ts", "Latest ensemble fetch", True),
        ("station_obs_hourly:obs_time", "Latest station obs", True),
        ("station_daily:date", "Latest daily summary", False),
        ("market_snapshots:fetch_ts", "Latest market snapshot", True),
    ]

    for key, label, show_age in checks:
        table = key.split(":")[0]
        if key == "station_obs_hourly:obs_time":
            latest = _latest_station_obs_time(conn)
        else:
            row = conn.execute(FRESHNESS_QUERIES[key]).fetchone()
            latest = row[0] if row else None
        if latest:
            if show_age:
                minutes_ago = conn.execute(
                    "SELECT CAST((julianday('now') - julianday(?)) * 1440 AS INTEGER)",
                    (latest,),
                ).fetchone()[0]
                if minutes_ago >= 0:
                    age = (
                        f"{minutes_ago}m ago" if minutes_ago < 120 else f"{minutes_ago // 60}h ago"
                    )
                else:
                    age = f"+{-minutes_ago // 60}h ahead"
                print(f"  {label:>25}: {latest}  ({age})")
            else:
                print(f"  {label:>25}: {latest}")
        else:
            print(f"  {label:>25}: NO DATA")
            issues.append(("CRIT", f"{table}: no data at all"))


def _latest_station_obs_time(conn, station: str | None = None):
    """Return the latest station_obs_hourly timestamp across mixed text formats."""
    where_clauses = ["obs_time IS NOT NULL"]
    params = []
    if station is not None:
        where_clauses.append("station = ?")
        params.append(station)

    candidate_limit = 24 if station is not None else 256

    rows = conn.execute(
        "SELECT obs_time FROM station_obs_hourly "
        f"WHERE {' AND '.join(where_clauses)} "
        "ORDER BY julianday(REPLACE(obs_time, 'T', ' ')) DESC, "
        f"REPLACE(obs_time, 'T', ' ') DESC LIMIT {candidate_limit}",
        params,
    ).fetchall()
    if not rows:
        return None

    future_cutoff = datetime.now(timezone.utc) + timedelta(minutes=60)
    fallback = rows[0][0]
    for row in rows:
        obs_time = row[0]
        parsed = _parse_obs_ts(obs_time)
        if parsed is None:
            continue
        if parsed <= future_cutoff:
            return obs_time
    return fallback


def check_coverage_gaps(conn, issues):
    """Check for missing dates in station_daily and nwp_forecasts."""
    _section("COVERAGE GAPS")

    # Station daily gaps for KLGA (last 7 days).
    gaps = conn.execute("""
        WITH RECURSIVE dates(d) AS (
            SELECT date('now', '-7 days')
            UNION ALL
            SELECT date(d, '+1 day') FROM dates WHERE d < date('now', '-1 day')
        )
        SELECT d FROM dates
        WHERE d NOT IN (
            SELECT date FROM station_daily WHERE station = 'KLGA'
        )
        ORDER BY d
    """).fetchall()

    if gaps:
        gap_dates = ", ".join(r[0] for r in gaps)
        print(f"  KLGA daily missing: {gap_dates}")
        issues.append(("WARN", f"KLGA daily gaps (7d): {gap_dates}"))
    else:
        print("  KLGA daily: complete (last 7 days)")

    # NWP forecast gaps (last 3 days, should have all 3 models).
    model_gaps = conn.execute("""
        WITH RECURSIVE dates(d) AS (
            SELECT date('now', '-3 days')
            UNION ALL
            SELECT date(d, '+1 day') FROM dates WHERE d < date('now')
        )
        SELECT d, GROUP_CONCAT(DISTINCT model) AS models,
               COUNT(DISTINCT model) AS n_models
        FROM dates
        LEFT JOIN nwp_forecasts ON valid_date = d
        GROUP BY d
        HAVING n_models < 3
        ORDER BY d
    """).fetchall()

    if model_gaps:
        for d, models, n in model_gaps:
            present = models or "none"
            print(f"  NWP {d}: only {n}/3 models ({present})")
        issues.append(("WARN", "NWP model gaps in last 3 days"))
    else:
        print("  NWP forecasts: all 3 models present (last 3 days)")

    # Market snapshot gaps (should have NYC for upcoming dates).
    nyc_dates = conn.execute("""
        SELECT DISTINCT market_date FROM market_snapshots
        WHERE city = 'NYC' AND market_date >= date('now')
        ORDER BY market_date
    """).fetchall()

    if nyc_dates:
        dates_str = ", ".join(r[0] for r in nyc_dates)
        print(f"  NYC markets active: {dates_str}")
    else:
        print("  NYC markets: NO UPCOMING DATES")
        issues.append(("WARN", "No upcoming NYC market data"))


def check_data_quality(conn, issues):
    """Spot-check data quality — NULL rates, outliers, stale rollups."""
    _section("DATA QUALITY")

    # Temp readings per source in recent station obs.
    # IEM ASOS returns many M (NULL) fields — that's normal.
    # We care about having *some* non-NULL temps from at least one source.
    source_check = conn.execute("""
        SELECT source,
               COUNT(*) AS total,
               SUM(CASE WHEN temp_f IS NOT NULL THEN 1 ELSE 0 END) AS valid
        FROM station_obs_hourly
        WHERE station = 'KLGA'
        AND obs_time > datetime('now', '-24 hours')
        GROUP BY source
    """).fetchall()

    total_valid = 0
    for source, total, valid in source_check:
        total_valid += valid
        print(f"  KLGA {source} (24h): {valid}/{total} temps")

    if not source_check:
        print("  KLGA obs (24h): NO DATA")
        issues.append(("CRIT", "No KLGA obs in last 24h"))
    elif total_valid < 12:
        issues.append(("WARN", f"KLGA: only {total_valid} valid temp readings in 24h"))

    # Stale obs_rollup entries (should have been upgraded to iem).
    stale_rollups = conn.execute("""
        SELECT COUNT(*) FROM station_daily
        WHERE source = 'obs_rollup'
        AND station = 'KLGA'
        AND date < date('now', '-3 days')
    """).fetchone()[0]

    if stale_rollups > 0:
        print(f"  Stale obs_rollups (KLGA, >3d old): {stale_rollups} ⚠")
        issues.append(("WARN", f"{stale_rollups} stale obs_rollup entries not upgraded to IEM"))
    else:
        print("  obs_rollup→iem upgrades: all current")

    # Temperature outlier check (KLGA readings outside -20 to 120°F).
    outliers = conn.execute("""
        SELECT COUNT(*) FROM station_obs_hourly
        WHERE station = 'KLGA'
        AND (temp_f < -20 OR temp_f > 120)
    """).fetchone()[0]

    if outliers > 0:
        print(f"  KLGA temp outliers: {outliers} readings outside [-20, 120]°F ⚠")
        issues.append(("WARN", f"{outliers} KLGA temp outliers"))
    else:
        print("  KLGA temp range: all within bounds")

    # Market snapshot: check for missing clob_token_no.
    missing_tokens = conn.execute("""
        SELECT COUNT(*) FROM market_snapshots
        WHERE fetch_ts = (SELECT MAX(fetch_ts) FROM market_snapshots)
        AND clob_token_no IS NULL
    """).fetchone()[0]

    if missing_tokens > 0:
        print(f"  Latest snapshot missing clob_token_no: {missing_tokens} rows ⚠")
        issues.append(("WARN", f"{missing_tokens} market rows missing NO token"))
    else:
        print("  Market tokens: YES and NO both populated")


def check_db_integrity(_conn, issues):
    """Run a fast per-file DB gate suitable for live post-restart checks."""
    _section("DB FILES")

    for label, path, required_tables in _db_health_targets():
        result = _probe_db_file(label, path, required_tables)
        display = os.path.basename(path)

        if result["error"]:
            print(f"  {label:>10}: unreadable ✗ ({result['error']})")
            issues.append(("CRIT", f"{display} unreadable: {result['error']}"))
            continue

        present_required = result["required_count"] - len(result["missing_tables"])
        print(
            f"  {label:>10}: readable ✓  {present_required}/{result['required_count']} required tables, "
            f"{result['size_mb']:.1f} MB"
        )
        if result["probe_table"]:
            print(f"    Probe table: {result['probe_table']}")
        if result["wal_mb"]:
            print(f"    WAL: {result['wal_mb']:.1f} MB")

        if result["missing_tables"]:
            missing = ", ".join(result["missing_tables"])
            print(f"    Missing required: {missing}")
            issues.append(("CRIT", f"{display} missing required tables: {missing}"))

        if result["wal_mb"] > FAST_DB_WAL_WARN_MB:
            issues.append(
                (
                    "WARN",
                    f"{display} WAL {result['wal_mb']:.0f} MB — checkpoint may be lagging",
                )
            )


def _db_health_targets() -> list[tuple[str, str, list[str]]]:
    """Return physical DB files to probe for fast health checks."""
    if is_split():
        return [(tier, DB_PATHS[tier], list(TIER_TABLES[tier])) for tier in DB_PATHS]

    from config import DB_PATH

    all_required = []
    for tables in get_tier_tables().values():
        all_required.extend(tables)
    return [("main", DB_PATH, all_required)]


def _probe_db_file(label: str, path: str, required_tables: list[str]) -> dict:
    """Open a physical DB file directly and verify its schema is readable."""
    result = {
        "label": label,
        "path": path,
        "size_mb": 0.0,
        "wal_mb": 0.0,
        "required_count": len(required_tables),
        "missing_tables": [],
        "probe_table": None,
        "error": None,
    }

    if not os.path.exists(path):
        result["error"] = "file missing"
        return result

    result["size_mb"] = os.path.getsize(path) / (1024 * 1024)
    wal_path = path + "-wal"
    if os.path.exists(wal_path):
        result["wal_mb"] = os.path.getsize(wal_path) / (1024 * 1024)

    conn = sqlite3.connect(path)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        table_names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        result["missing_tables"] = [table for table in required_tables if table not in table_names]

        probe_table = next((table for table in required_tables if table in table_names), None)
        result["probe_table"] = probe_table
        if probe_table is not None:
            conn.execute(f'SELECT 1 FROM "{probe_table}" LIMIT 1').fetchone()
        else:
            conn.execute("SELECT 1").fetchone()
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    finally:
        conn.close()

    return result


def check_scheduler(issues):
    """Check if the scheduler process is running."""
    _section("SCHEDULER")

    import subprocess

    result = subprocess.run(
        ["pgrep", "-f", "scheduler.py"],
        capture_output=True,
        text=True,
    )
    pids = result.stdout.strip().split("\n") if result.stdout.strip() else []
    # Filter out our own process.
    pids = [p for p in pids if p]

    if len(pids) >= 2:  # parent + child
        print(f"  Scheduler: running (PIDs: {', '.join(pids)})")
    elif len(pids) == 1:
        print(f"  Scheduler: running (PID: {pids[0]})")
    else:
        print("  Scheduler: NOT RUNNING ✗")
        issues.append(("CRIT", "Scheduler process not found"))


def check_redis(issues):
    """Check Redis connectivity, key counts, memory, heartbeat, obs freshness, and streams."""
    _section("REDIS (V2)")

    try:
        from v2 import config as v2cfg
        from v2.redis_client import get_redis
    except ImportError:
        print("  Redis: v2 module not available, skipping")
        return

    try:
        r = get_redis()
        r.ping()
    except Exception as e:
        print(f"  Redis: NOT REACHABLE ✗ ({e})")
        issues.append(("CRIT", f"Redis unreachable: {e}"))
        return

    try:
        # ── Key counts ──
        total_keys = r.dbsize()
        model_keys = len(r.keys("pm:model:*"))
        forecast_keys = len(r.keys("pm:forecasts:*"))
        ensemble_keys = len(r.keys("pm:ensemble:*"))
        obs_keys = len(r.keys("pm:obs:*"))
        market_keys = len(r.keys("pm:market:*"))
        active_tokens = r.scard(v2cfg.KEY_TOKENS_ACTIVE)
        risk_exists = r.exists(v2cfg.KEY_RISK)

        print(f"  Redis: connected ({v2cfg.REDIS_URL})")
        print(f"  Total keys: {total_keys}")
        print(f"  Models: {model_keys}  Forecasts: {forecast_keys}  Ensemble: {ensemble_keys}")
        print(f"  Obs: {obs_keys}  Market: {market_keys}  Active tokens: {active_tokens}")
        print(f"  Risk state: {'present' if risk_exists else 'MISSING'}")

        # ── Memory ──
        info = r.info("memory")
        used_mb = info.get("used_memory", 0) / (1024 * 1024)
        print(f"  Memory: {info['used_memory_human']}")
        if used_mb > 100:
            issues.append(("WARN", f"Redis memory {used_mb:.0f}MB — check for key leaks"))

        # ── V2 heartbeat ──
        _check_heartbeat(r, v2cfg, issues)

        # ── V2 process liveness ──
        _check_v2_process(issues)

        # ── Obs data freshness (per-city) ──
        _check_obs_freshness(r, issues)

        # ── Redis Streams health ──
        _check_streams(r, issues)

        # ── Key count warnings ──
        if total_keys == 0:
            issues.append(("CRIT", "Redis has 0 keys — hydration may have failed"))
        if model_keys == 0:
            issues.append(("WARN", "Redis has 0 model keys — model server cannot load"))
        if not risk_exists:
            issues.append(("WARN", "Redis risk state missing"))
        if active_tokens == 0:
            issues.append(
                ("WARN", "Redis has 0 active tokens — websocket will have nothing to subscribe")
            )

        # ── Model data integrity (spot check) ──
        if model_keys > 0:
            sample_key = r.keys("pm:model:*")[0]
            fields = r.hgetall(sample_key)
            city = fields.get("city", "?")
            n_samples = fields.get("n_samples", "0")
            delta = fields.get("delta", "?")
            print(f"  Sample model ({city}): N={n_samples}, delta={delta}")
            if int(n_samples) == 0:
                issues.append(("WARN", f"Model {city} has 0 samples"))

        r.close()
    except Exception as e:
        print(f"  Redis checks failed: {e}")
        issues.append(("WARN", f"Redis check error: {e}"))


def _check_heartbeat(r, v2cfg, issues):
    """Check V2 heartbeat timestamp in Redis."""
    from datetime import datetime, timezone

    heartbeat = r.get(v2cfg.KEY_HEARTBEAT)
    if heartbeat:
        try:
            hb_time = datetime.fromisoformat(heartbeat)
            age_s = (datetime.now(timezone.utc) - hb_time).total_seconds()
            age_min = age_s / 60
            if age_s < 120:
                print(f"  V2 heartbeat: {age_s:.0f}s ago ✓")
            elif age_s < 600:
                print(f"  V2 heartbeat: {age_min:.1f}m ago ⚠ DEGRADED")
                issues.append(
                    ("WARN", f"V2 heartbeat degraded: {age_min:.0f}m ago — process may be stuck")
                )
            else:
                print(f"  V2 heartbeat: {age_min:.0f}m ago ✗ STALE")
                issues.append(
                    ("CRIT", f"V2 heartbeat stale: {age_min:.0f}m ago — process likely dead")
                )
        except (ValueError, TypeError):
            print(f"  V2 heartbeat: invalid value ({heartbeat})")
            issues.append(("WARN", "V2 heartbeat key has invalid value"))
    else:
        print("  V2 heartbeat: NOT SET (V2 never started or pre-heartbeat version)")
        issues.append(("WARN", "No V2 heartbeat — process may not be running"))


def _check_v2_process(issues):
    """Check V2 process state (running, suspended, zombie)."""
    import subprocess

    result = subprocess.run(["ps", "aux"], capture_output=True, text=True)
    v2_lines = [
        line
        for line in result.stdout.split("\n")
        if "v2" in line and "main" in line and "grep" not in line and "python" in line.lower()
    ]

    if not v2_lines:
        print("  V2 process: NOT RUNNING")
        issues.append(("WARN", "V2 process not found"))
        return

    for line in v2_lines:
        parts = line.split()
        if len(parts) >= 8:
            pid = parts[1]
            state = parts[7]  # STAT column
            cpu_time = parts[9] if len(parts) > 9 else "?"
            # S = sleeping (normal), R = running, SN = suspended, Z = zombie, T = stopped
            if "Z" in state:
                print(f"  V2 process: ZOMBIE (PID {pid}, state={state}) ✗")
                issues.append(("CRIT", f"V2 process is zombie (PID {pid}) — needs kill + restart"))
            elif "T" in state or state == "SN":
                print(f"  V2 process: SUSPENDED (PID {pid}, state={state}, CPU={cpu_time}) ⚠")
                issues.append(
                    ("WARN", f"V2 process suspended (PID {pid}, state={state}) — may be stalled")
                )
            else:
                print(f"  V2 process: running (PID {pid}, state={state}, CPU={cpu_time}) ✓")


def _check_obs_freshness(r, issues):
    """Check per-city obs data freshness in Redis."""
    import config

    obs_keys = r.keys("pm:obs:*")
    if not obs_keys:
        print("  Obs data: NONE in Redis")
        issues.append(("WARN", "No obs data in Redis — sync bridge may be down"))
        return

    now = datetime.now(timezone.utc)
    stale_cities = []
    missing_cities = []
    redis_lag_only = []
    fresh_count = 0

    weather_conn = None
    try:
        weather_conn = get_conn("weather")

        for city in config.CITIES:
            station = config.CITIES[city].get("primary_station")
            key = f"pm:obs:{city}"
            data = r.hgetall(key)

            redis_age_min = None
            latest_time = data.get("latest_time") if data else None
            redis_obs_time = _parse_obs_ts(latest_time) if latest_time else None
            if redis_obs_time is not None:
                redis_age_min = (now - redis_obs_time).total_seconds() / 60

            db_age_min = None
            if station:
                db_latest = _latest_station_obs_time(weather_conn, station=station)
                if db_latest:
                    db_obs_time = _parse_obs_ts(db_latest)
                    if db_obs_time is not None:
                        db_age_min = (now - db_obs_time).total_seconds() / 60

            best_age_min = db_age_min if db_age_min is not None else redis_age_min

            if best_age_min is None:
                missing_cities.append(city)
                continue

            if best_age_min > 120:
                stale_cities.append((city, int(best_age_min)))
                continue

            fresh_count += 1
            if redis_age_min is not None and redis_age_min > 120 and db_age_min is not None:
                redis_lag_only.append((city, int(redis_age_min), int(db_age_min)))
    finally:
        if weather_conn:
            weather_conn.close()

    print(
        f"  Obs freshness: {fresh_count} fresh, {len(stale_cities)} stale, {len(missing_cities)} missing"
    )
    if stale_cities and VERBOSE:
        for city, age in stale_cities[:5]:
            age_str = f"{age}m" if age > 0 else "invalid timestamp"
            print(f"    {city}: {age_str} ago")
    if redis_lag_only and VERBOSE:
        for city, redis_age, db_age in redis_lag_only[:5]:
            print(f"    {city}: Redis latest_time {redis_age}m old, SQLite obs {db_age}m old")
    if missing_cities and VERBOSE:
        print(f"    Missing: {', '.join(missing_cities[:5])}")

    if len(stale_cities) > len(config.CITIES) // 2:
        issues.append(
            (
                "CRIT",
                f"Obs data stale for {len(stale_cities)}/{len(config.CITIES)} cities — sync bridge down?",
            )
        )
    elif stale_cities:
        issues.append(
            (
                "WARN",
                f"Obs data stale for {len(stale_cities)} cities: {', '.join(c for c, _ in stale_cities[:3])}",
            )
        )


def _check_streams(r, issues):
    """Check Redis Streams health: stream counts, consumer group lag."""
    stream_keys = r.keys("pm:stream:*")
    if not stream_keys:
        print("  Streams: NONE")
        issues.append(("WARN", "No Redis Streams — event bus not active"))
        return

    # Categorize streams
    forecast_streams = [s for s in stream_keys if ":forecast:" in s]
    station_streams = [s for s in stream_keys if ":station:" in s]
    book_streams = [s for s in stream_keys if ":book:" in s]
    other_streams = [
        s
        for s in stream_keys
        if ":forecast:" not in s and ":station:" not in s and ":book:" not in s
    ]

    print(
        f"  Streams: {len(stream_keys)} total "
        f"(forecast={len(forecast_streams)}, station={len(station_streams)}, "
        f"book={len(book_streams)}, other={len(other_streams)})"
    )

    # Check consumer group pending (lag) on forecast streams
    total_pending = 0
    lagging_groups = []
    for stream in forecast_streams[:5]:  # spot-check first 5
        try:
            groups = r.xinfo_groups(stream)
            for g in groups:
                pending = g.get("pending", 0)
                total_pending += pending
                if pending > 100:
                    lagging_groups.append((stream, g.get("name", "?"), pending))
        except Exception:
            pass  # stream might be empty

    if lagging_groups:
        print(f"  Consumer lag: {len(lagging_groups)} groups behind")
        for stream, group, pending in lagging_groups[:3]:
            print(f"    {stream} / {group}: {pending} pending")
        issues.append(
            (
                "WARN",
                f"Redis consumer groups lagging: {len(lagging_groups)} groups with >100 pending msgs",
            )
        )
    else:
        print(
            f"  Consumer lag: OK (checked {min(5, len(forecast_streams))} streams, {total_pending} total pending)"
        )


def check_new_markets(conn, issues):
    """Detect new cities on Polymarket that aren't in our config."""
    import config

    _section("NEW MARKET DETECTION")

    market_cities = conn.execute("SELECT DISTINCT city FROM market_snapshots").fetchall()
    market_set = {r[0] for r in market_cities}
    config_set = set(config.CITIES.keys())

    unknown = sorted(market_set - config_set)
    if unknown:
        print(f"  NEW CITIES DETECTED: {unknown}")
        issues.append(("WARN", f"New Polymarket cities not in config: {unknown}"))
    else:
        print(f"  All {len(market_set)} market cities are in config ✓")

    # Also check for cities in config with no recent market data (disabled?)
    stale_cities = sorted(config_set - market_set)
    if stale_cities:
        print(f"  Config cities with no market data: {stale_cities}")


def check_order_health(conn, issues):
    """Check order_log for budget violations, duplicates, and anomalies."""
    import config

    _section("ORDER HEALTH")

    # 1. Check per-city-date budget violations (V2 orders only — V1 used different bankroll)
    city_date_spend = conn.execute("""
        SELECT city, market_date, SUM(size_usd) AS total_spend, COUNT(*) AS n_orders
        FROM v2_orders
        WHERE mode = 'dry' AND status = 'filled'
        AND DATE(created_at) > date('now', '-7 days')
        GROUP BY city, market_date
        ORDER BY total_spend DESC
    """).fetchall()

    violation_count = 0
    for city, mkt_date, total_spend, n_orders in city_date_spend:
        alloc = config.CITY_ALLOCATIONS.get(city, 0.05)
        budget = config.BANKROLL * alloc * 0.80  # MAX_PORTFOLIO_EXPOSURE
        if total_spend > budget * 1.05:  # 5% tolerance for rounding
            violation_count += 1
            print(
                f"  BUDGET VIOLATION: {city} {mkt_date}: ${total_spend:.0f} spent > ${budget:.0f} cap ({n_orders} orders)"
            )
            issues.append(
                ("WARN", f"Budget violation: {city} {mkt_date} ${total_spend:.0f} > ${budget:.0f}")
            )

    if violation_count == 0:
        recent_count = len(city_date_spend)
        print(f"  Per-city budgets: {recent_count} city-dates, all within caps")

    # 2. Check for duplicate orders (same city, date, bucket, side, within 5 min)
    dupes = conn.execute("""
        SELECT city, market_date, bucket, side, COUNT(*) AS n,
               GROUP_CONCAT(ts) AS timestamps
        FROM order_log
        WHERE status = 'dry_run'
        AND ts > datetime('now', '-7 days')
        GROUP BY city, market_date, bucket, side
        HAVING n > 1
    """).fetchall()

    if dupes:
        print(f"  Duplicate signals: {len(dupes)} city-date-bucket-side combos with >1 order")
        for city, mkt_date, bucket, side, n, timestamps in dupes[:5]:
            print(f"    {city} {mkt_date} {bucket} {side}: {n} orders")
        if len(dupes) > 5:
            print(f"    ... and {len(dupes) - 5} more")
        issues.append(("WARN", f"{len(dupes)} duplicate order groups detected"))
    else:
        print("  Duplicates: none detected")

    # 3. Check for orders with suspicious sizing
    suspicious = conn.execute("""
        SELECT city, market_date, size_usd, price, side, bucket
        FROM order_log
        WHERE status = 'dry_run'
        AND ts > datetime('now', '-7 days')
        AND (size_usd > 500 OR size_usd < 0.50 OR price <= 0 OR price >= 1.0)
    """).fetchall()

    if suspicious:
        print(f"  Suspicious orders: {len(suspicious)}")
        for city, mkt_date, size, price, side, bucket in suspicious[:5]:
            print(f"    {city} {mkt_date}: ${size:.2f} @ {price:.2f} {side} {bucket}")
        issues.append(("WARN", f"{len(suspicious)} orders with suspicious size/price"))
    else:
        print("  Order sizes/prices: all within bounds")

    # 4. Check resolution rate (should be resolving daily)
    unresolved = conn.execute("""
        SELECT COUNT(*) FROM order_log
        WHERE status = 'dry_run' AND resolved = 0
        AND market_date < date('now')
    """).fetchone()[0]

    if unresolved > 0:
        print(f"  Unresolved past orders: {unresolved} (should be 0)")
        issues.append(("WARN", f"{unresolved} past dry-run orders still unresolved"))
    else:
        print("  Resolution: all past orders resolved")

    # 5. Today's order summary
    today_orders = conn.execute("""
        SELECT city, market_date, side, COUNT(*) AS n, SUM(size_usd) AS total
        FROM order_log
        WHERE status = 'dry_run'
        AND ts > datetime('now', '-24 hours')
        GROUP BY city, market_date, side
        ORDER BY total DESC
    """).fetchall()

    if today_orders:
        total_today = sum(r[4] for r in today_orders)
        n_today = sum(r[3] for r in today_orders)
        cities_today = len(set(r[0] for r in today_orders))
        print(f"  Last 24h: {n_today} orders, ${total_today:.0f} across {cities_today} cities")
    else:
        print("  Last 24h: no orders placed")


def check_data_api(issues):
    """Check Polymarket Data API connectivity and position data."""
    _section("DATA API (LIVE)")

    try:
        from trading.data_api import DataAPIClient

        api = DataAPIClient()
        positions = api.get_positions()
        n = len(positions)
        total_value = sum(float(p.get("currentValue", 0)) for p in positions)
        total_cost = sum(float(p.get("size", 0)) * float(p.get("avgPrice", 0)) for p in positions)
        unrealized = total_value - total_cost

        print(f"  Positions: {n}")
        print(f"  Cost basis: ${total_cost:,.2f}")
        print(f"  Market value: ${total_value:,.2f}")
        print(f"  Unrealized P&L: ${unrealized:+,.2f}")

        # Check portfolio value endpoint
        try:
            portfolio_val = api.get_portfolio_value()
            print(f"  Portfolio value: ${portfolio_val:,.2f}")
        except Exception as e:
            print(f"  Portfolio value: FAILED ({e})")
            issues.append(("WARN", f"Data API /value failed: {e}"))

        # Check closed positions
        try:
            closed = api.get_closed_positions(limit=10)
            print(f"  Recent closed: {len(closed)} (last 10)")
        except Exception as e:
            print(f"  Closed positions: FAILED ({e})")
            issues.append(("WARN", f"Data API /closed-positions failed: {e}"))

        # Check for redeemable positions (info only — will be redeemed before go-live)
        redeemable = [p for p in positions if p.get("redeemable")]
        if redeemable:
            print(
                f"  Redeemable: {len(redeemable)} positions pending redemption (pre-live cleanup)"
            )

    except ImportError:
        print("  Data API: trading.data_api not available")
        issues.append(("WARN", "Data API module not importable"))
    except Exception as e:
        print(f"  Data API: UNREACHABLE ({e})")
        issues.append(("CRIT", f"Data API unreachable: {e}"))


def check_live_positions(conn, issues):
    """Check live order health — equity, daily loss, budget utilization."""
    _section("LIVE TRADING")

    try:
        # Live order counts
        cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
        if "status" not in cols:
            print("  No order_log table")
            return

        live_orders = conn.execute(
            "SELECT COUNT(*) FROM order_log WHERE status NOT IN ('dry_run', 'intraday_exit')"
        ).fetchone()[0]
        print(f"  Live orders (total): {live_orders}")

        live_active = conn.execute(
            "SELECT COUNT(*) FROM order_log "
            "WHERE status IN ('placed', 'partial', 'filled') "
            "AND market_date >= date('now')"
        ).fetchone()[0]
        print(f"  Live active (open): {live_active}")

        # Live equity log freshness
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        # Live equity log — V1 only. V2 uses effective_bankroll() from compounding.
        # Skip stale warning since V1 live mode is off.
        if "live_equity_log" in tables:
            eq = conn.execute(
                "SELECT ts, wallet_balance, effective_bankroll, total_equity, n_open_positions "
                "FROM live_equity_log ORDER BY ts DESC LIMIT 1"
            ).fetchone()
            if eq:
                print(
                    f"  Last equity snapshot (V1, historical): "
                    f"wallet=${eq[1]:,.2f}, eff=${eq[2]:,.2f}, total=${eq[3]:,.2f}, pos={eq[4]}"
                )

        # TP tracking
        if "tp_tracking" in tables:
            tp_count = conn.execute("SELECT COUNT(*) FROM tp_tracking").fetchone()[0]
            tp_taken = conn.execute(
                "SELECT COUNT(*) FROM tp_tracking WHERE tp_taken_at IS NOT NULL"
            ).fetchone()[0]
            print(f"  TP tracking: {tp_count} entries, {tp_taken} TP exits taken")
        else:
            print("  TP tracking: table not created")

        # Spread log
        if "spread_log" in tables:
            spread_count = conn.execute("SELECT COUNT(*) FROM spread_log").fetchone()[0]
            print(f"  Spread log: {spread_count} entries")

        # Cancelled orders with potential partial fills
        cancelled = conn.execute(
            "SELECT COUNT(*) FROM order_log WHERE status = 'cancelled' AND status != 'dry_run'"
        ).fetchone()[0]
        if cancelled > 0:
            print(f"  Cancelled live orders: {cancelled}")

    except Exception as e:
        print(f"  Live trading check failed: {e}")
        issues.append(("WARN", f"Live trading check error: {e}"))


def check_kalshi_nws(conn, issues):
    """Check Kalshi NWS/NOAA data collection health."""
    _section("KALSHI / NWS")

    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='nws_daily'"
            ).fetchall()
        ]

        if "nws_daily" not in tables:
            print("  nws_daily table not found — run: python -m collectors.nws_collector --days 90")
            issues.append(("WARN", "NWS collector not initialized"))
            return

        # Row count and freshness
        total = conn.execute("SELECT COUNT(*) FROM nws_daily").fetchone()[0]
        stations = conn.execute("SELECT COUNT(DISTINCT icao) FROM nws_daily").fetchone()[0]
        latest = conn.execute("SELECT MAX(date) FROM nws_daily").fetchone()[0]
        oldest = conn.execute("SELECT MIN(date) FROM nws_daily").fetchone()[0]

        print(f"  Stations: {stations}/20")
        print(f"  Rows: {total}")
        print(f"  Date range: {oldest} to {latest}")

        if stations < 20:
            missing = conn.execute("""
                SELECT icao FROM (VALUES ('KNYC'),('KMIA'),('KLAX'),('KAUS'),('KMDW'),
                    ('KPHX'),('KSFO'),('KATL'),('KPHL'),('KDCA'),('KDEN'),('KSEA'),
                    ('KHOU'),('KMSP'),('KBOS'),('KLAS'),('KOKC'),('KMSY'),('KDFW'),('KSAT'))
                WHERE icao NOT IN (SELECT DISTINCT icao FROM nws_daily)
            """).fetchall()
            if missing:
                print(f"  Missing stations: {[r[0] for r in missing]}")
                issues.append(("WARN", f"NWS missing {len(missing)} stations"))

        # Data freshness — should be within 7 days of today (NCEI has 5-7 day lag)
        from datetime import date

        days_old = (date.today() - date.fromisoformat(latest)).days if latest else 999
        if days_old > 10:
            print(f"  ⚠ Latest data is {days_old} days old (NCEI lag is normally 5-7 days)")
            issues.append(("WARN", f"NWS data {days_old} days stale"))
        else:
            print(f"  Freshness: {days_old} days old (NCEI lag ~5-7 days — OK)")

        # Moscow UUWW status
        moscow = conn.execute("SELECT COUNT(*) FROM nws_daily WHERE icao='UUWW'").fetchone()[0]
        if moscow == 0:
            print("  Moscow (UUWW): not in NCEI — needs weather.gov scraper")
        else:
            print(f"  Moscow (UUWW): {moscow} rows")

    except Exception as e:
        print(f"  Kalshi/NWS check failed: {e}")
        issues.append(("WARN", f"Kalshi/NWS check error: {e}"))


def check_model_units(conn, issues):
    """Check for °F/°C unit contamination in recent model predictions."""
    _section("MODEL UNIT VALIDATION")

    try:
        import config

        intl_cities = [
            c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") == "celsius"
        ]
        us_cities = [c for c in config.CITIES if c not in intl_cities]

        # Check recent INTL signals for °F contamination (posterior_mean > 50°C is impossible)
        intl_bad = conn.execute(
            """SELECT city, COUNT(*), ROUND(AVG(posterior_mean), 1)
               FROM v2_signals
               WHERE signal_source = 'ols' AND posterior_mean > 50
               AND city IN ({})
               AND DATE(ts) >= date('now', '-2 days')
               GROUP BY city""".format(",".join(f"'{c}'" for c in intl_cities))
        ).fetchall()

        if intl_bad:
            for city, cnt, avg in intl_bad:
                msg = (
                    f"°F/°C contamination: {city} has {cnt} signals with mean={avg}° (expected °C)"
                )
                print(f"  ✗ CRITICAL: {msg}")
                issues.append(("CRIT", msg))
        else:
            print(f"  INTL ({len(intl_cities)} cities): no °F contamination in last 48h")

        # Check recent US signals for °C contamination (posterior_mean < -10°F is very unlikely)
        us_bad = conn.execute(
            """SELECT city, COUNT(*), ROUND(AVG(posterior_mean), 1)
               FROM v2_signals
               WHERE signal_source = 'ols' AND posterior_mean < -10
               AND city IN ({})
               AND DATE(ts) >= date('now', '-2 days')
               GROUP BY city""".format(",".join(f"'{c}'" for c in us_cities))
        ).fetchall()

        if us_bad:
            for city, cnt, avg in us_bad:
                msg = (
                    f"°C/°F contamination: {city} has {cnt} signals with mean={avg}° (expected °F)"
                )
                print(f"  ✗ CRITICAL: {msg}")
                issues.append(("CRIT", msg))
        else:
            print(f"  US ({len(us_cities)} cities): no °C contamination in last 48h")

        # Check calibration health
        try:
            cal_count = conn.execute(
                "SELECT COUNT(*) FROM bucket_calibration_state WHERE isotonic_json IS NOT NULL"
            ).fetchone()[0]
            print(f"  Bucket calibrations: {cal_count} (city, lead) pairs")
            if cal_count == 0:
                issues.append(("WARN", "No bucket calibrations — recalibrate needed"))
        except Exception:
            print("  Bucket calibration: not initialized yet")

    except Exception as e:
        print(f"  Error: {e}")
        issues.append(("WARN", f"Model unit check failed: {e}"))


def check_auto_tier(conn, issues):
    """Check auto-tier status: pending promotions, recent kills, last run."""
    _section("AUTO-TIER")

    try:
        # Check if tier_overrides exists
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('tier_overrides', 'tier_audit_log')"
            ).fetchall()
        ]

        if "tier_overrides" not in tables:
            print("  tier_overrides table not found — run: python -m scripts.auto_tier --seed")
            issues.append(("WARN", "Auto-tier not initialized"))
            return

        # Pending promotions (action='suggested')
        pending = conn.execute(
            "SELECT city, new_tier, pf, wr, trades FROM tier_audit_log "
            "WHERE action = 'suggested' AND applied_at >= datetime('now', '-14 days') "
            "ORDER BY applied_at DESC"
        ).fetchall()

        if pending:
            print(f"  ⚠ {len(pending)} PENDING PROMOTIONS (need human confirmation):")
            for city, new_tier, pf, wr, trades in pending:
                print(
                    f"    → {city}: promote to {new_tier} (PF={pf:.2f}, WR={wr:.1f}%, {trades} trades)"
                )
            issues.append(("WARN", f"{len(pending)} auto-tier promotions pending confirmation"))
        else:
            print("  No pending promotions")

        # Recent kills
        kills = conn.execute(
            "SELECT city, applied_at FROM tier_audit_log "
            "WHERE action = 'killed' AND applied_at >= datetime('now', '-7 days') "
            "ORDER BY applied_at DESC"
        ).fetchall()
        if kills:
            print(f"  {len(kills)} cities killed this week:")
            for city, ts in kills:
                print(f"    ✗ {city} (killed {ts[:10]})")

        # Recent demotions
        demotions = conn.execute(
            "SELECT COUNT(*) FROM tier_audit_log "
            "WHERE action IN ('demoted', 'emergency_demoted') AND applied_at >= datetime('now', '-7 days')"
        ).fetchone()[0]
        if demotions:
            print(f"  {demotions} demotions this week")

        # Last auto-tier run
        last_run = conn.execute("SELECT MAX(applied_at) FROM tier_audit_log").fetchone()[0]
        if last_run:
            print(f"  Last auto-tier run: {last_run[:16]}")
        else:
            print("  No auto-tier runs yet")

        # Tier distribution
        tiers = conn.execute(
            "SELECT tier, COUNT(*) FROM tier_overrides GROUP BY tier ORDER BY tier"
        ).fetchall()
        if tiers:
            dist = ", ".join(f"{t}: {n}" for t, n in tiers)
            print(f"  Current distribution: {dist}")

    except Exception as e:
        print(f"  Auto-tier check failed: {e}")
        issues.append(("WARN", f"Auto-tier check error: {e}"))


def check_health(post_restart: bool = False):
    issues = []

    print("=" * 50)
    print("  POST-RESTART GATE" if post_restart else "  PIPELINE HEALTH CHECK")
    print("=" * 50)

    conn = get_db()
    try:
        check_collector_freshness(conn, issues)
        check_data_freshness(conn, issues)
        check_db_integrity(conn, issues)
        check_live_positions(conn, issues)
        check_model_units(conn, issues)
        if not post_restart:
            check_table_sizes(conn, issues)
            check_coverage_gaps(conn, issues)
            check_data_quality(conn, issues)
            check_new_markets(conn, issues)
            check_order_health(conn, issues)
            check_auto_tier(conn, issues)
            check_kalshi_nws(conn, issues)
    finally:
        conn.close()

    check_scheduler(issues)
    check_redis(issues)
    check_data_api(issues)

    # Summary.
    _section("SUMMARY")

    crits = [i for i in issues if i[0] == "CRIT"]
    warns = [i for i in issues if i[0] == "WARN"]

    if crits:
        print(f"\n  CRITICAL ({len(crits)}):")
        for _, msg in crits:
            print(f"    ✗ {msg}")

    if warns:
        print(f"\n  WARNINGS ({len(warns)}):")
        for _, msg in warns:
            print(f"    ⚠ {msg}")

    if post_restart:
        if crits:
            overall = "STOP"
            result_code = 2
        elif len(warns) > 2:
            overall = "WARN"
            result_code = 1
        else:
            overall = "GO"
            result_code = 0
        print(f"\n  Overall: {overall}")
        return result_code

    if not issues:
        print("\n  All checks passed. Pipeline is healthy.")
        return 0
    if crits:
        return 2
    return 1


if __name__ == "__main__":
    exit_code = check_health(post_restart=POST_RESTART)
    sys.exit(exit_code)
