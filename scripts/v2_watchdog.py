"""V2 watchdog — checks heartbeat/signal freshness, restarts if stale.

Run via launchd (every 5 min) or cron. Checks:
  1. V2 process alive (PID grep)
  2. Redis heartbeat age < threshold
  3. v2_signals table has recent output

If stale: kills V2 process, restarts `python -m v2.main`.

Usage:
    python -m scripts.v2_watchdog              # check + restart if needed
    python -m scripts.v2_watchdog --check      # check only, no restart
    python -m scripts.v2_watchdog --verbose     # detailed output
"""

import argparse
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db_router import get_path

log = logging.getLogger("v2_watchdog")

# ── Thresholds ────────────────────────────────────────────────────────
HEARTBEAT_MAX_AGE_S = 120  # Redis heartbeat stale after 2 min
SIGNAL_MAX_AGE_S = 600  # v2_signals stale after 10 min
PROCESS_RESTART_COOLDOWN_S = 300  # Don't restart more than once per 5 min

PROJECT_DIR = Path(__file__).resolve().parents[1]
VENV_PYTHON = PROJECT_DIR / ".venv" / "bin" / "python"
RESTART_MARKER = PROJECT_DIR / "data" / ".v2_last_restart"
LOG_PATH = PROJECT_DIR / "logs" / "v2_watchdog.log"


def _now_utc():
    return datetime.now(timezone.utc)


def connect_signal_db() -> sqlite3.Connection:
    conn = sqlite3.connect(get_path("trading"))
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def check_process() -> dict:
    """Check if V2 process is running. Returns {alive, pid, state}."""
    try:
        result = subprocess.run(
            ["pgrep", "-f", "v2.main"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            pids = result.stdout.strip().split("\n")
            # Get process state
            pid = int(pids[0])
            ps = subprocess.run(
                ["ps", "-o", "state=", "-p", str(pid)],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            state = ps.stdout.strip() if ps.returncode == 0 else "unknown"
            return {"alive": True, "pid": pid, "state": state}
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.warning("Process check failed: %s", e)
    return {"alive": False, "pid": None, "state": None}


def check_heartbeat() -> dict:
    """Check Redis heartbeat age. Returns {fresh, age_s, ts}."""
    try:
        import redis
    except ImportError as e:
        log.warning("Redis heartbeat check unavailable: %s", e)
        return {"fresh": False, "age_s": None, "ts": None}

    try:
        r = redis.Redis()
        try:
            hb = r.get("pm:v2:heartbeat")
        finally:
            r.close()
        if hb:
            ts = datetime.fromisoformat(hb.decode())
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            age = (_now_utc() - ts).total_seconds()
            return {"fresh": age < HEARTBEAT_MAX_AGE_S, "age_s": age, "ts": ts.isoformat()}
    except (OSError, ValueError, UnicodeDecodeError, redis.exceptions.RedisError) as e:
        log.warning("Redis heartbeat check failed: %s", e)
    return {"fresh": False, "age_s": None, "ts": None}


def check_signals() -> dict:
    """Check v2_signals table for recent output. Returns {fresh, age_s, count_1h}."""
    try:
        with closing(connect_signal_db()) as conn:
            row = conn.execute("SELECT max(ts) FROM v2_signals").fetchone()

            if row and row[0]:
                now = _now_utc()
                ts_str = row[0]
                ts = datetime.fromisoformat(ts_str)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                age = (now - ts).total_seconds()

                cutoff = (now - timedelta(hours=1)).isoformat()
                # Compare parsed datetimes so ISO strings with timezone offsets count correctly.
                count = conn.execute(
                    "SELECT count(*) FROM v2_signals WHERE ts IS NOT NULL AND julianday(ts) >= julianday(?)",
                    (cutoff,),
                ).fetchone()[0]
                return {"fresh": age < SIGNAL_MAX_AGE_S, "age_s": age, "count_1h": count}
    except (sqlite3.Error, TypeError, ValueError) as e:
        log.warning("Signal check failed: %s", e)
    return {"fresh": False, "age_s": None, "count_1h": 0}


def kill_v2(pid: int) -> bool:
    """Kill the V2 process."""
    try:
        os.kill(pid, signal.SIGTERM)
        # Wait up to 10s for graceful shutdown
        for _ in range(10):
            time.sleep(1)
            try:
                os.kill(pid, 0)  # Check if still alive
            except ProcessLookupError:
                log.info("V2 process %d terminated gracefully", pid)
                return True
        # Force kill
        os.kill(pid, signal.SIGKILL)
        log.warning("V2 process %d force-killed", pid)
        return True
    except ProcessLookupError:
        log.info("V2 process %d already dead", pid)
        return True
    except OSError as e:
        log.error("Failed to kill V2 process %d: %s", pid, e)
        return False


def start_v2() -> int | None:
    """Start V2 process in background. Returns PID."""
    python = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable

    # Ensure log directory exists
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    log_out = open(PROJECT_DIR / "logs" / "v2.log", "a", encoding="utf-8")
    log_err = open(PROJECT_DIR / "logs" / "v2_error.log", "a", encoding="utf-8")

    proc = subprocess.Popen(
        ["caffeinate", "-ims", python, "-m", "v2.main"],
        cwd=str(PROJECT_DIR),
        stdout=log_out,
        stderr=log_err,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        start_new_session=True,  # Detach from watchdog
    )

    # Write restart marker
    RESTART_MARKER.parent.mkdir(parents=True, exist_ok=True)
    RESTART_MARKER.write_text(_now_utc().isoformat())

    log.info("Started V2 process: PID %d", proc.pid)
    return proc.pid


def _recently_restarted() -> bool:
    """Check if we restarted within the cooldown window."""
    if RESTART_MARKER.exists():
        with suppress(OSError, ValueError):
            ts = datetime.fromisoformat(RESTART_MARKER.read_text().strip())
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            age = (_now_utc() - ts).total_seconds()
            if age < PROCESS_RESTART_COOLDOWN_S:
                log.info(
                    "Recently restarted %.0fs ago (cooldown %ds), skipping",
                    age,
                    PROCESS_RESTART_COOLDOWN_S,
                )
                return True
    return False


def run(check_only: bool = False, verbose: bool = False) -> dict:
    """Run the watchdog check. Returns status dict."""
    proc = check_process()
    heartbeat = check_heartbeat()
    signals = check_signals()

    status = {
        "ts": _now_utc().isoformat(),
        "process": proc,
        "heartbeat": heartbeat,
        "signals": signals,
        "healthy": False,
        "action": None,
    }

    if verbose:
        print(
            f"Process:   {'ALIVE' if proc['alive'] else 'DEAD'} (PID={proc['pid']}, state={proc['state']})"
        )
        hb_age = f"{heartbeat['age_s']:.0f}s" if heartbeat["age_s"] is not None else "N/A"
        print(f"Heartbeat: {'FRESH' if heartbeat['fresh'] else 'STALE'} (age={hb_age})")
        sig_age = f"{signals['age_s']:.0f}s" if signals["age_s"] is not None else "N/A"
        print(
            f"Signals:   {'FRESH' if signals['fresh'] else 'STALE'} (age={sig_age}, count_1h={signals['count_1h']})"
        )

    # Decision logic:
    # - Process dead → restart
    # - Process alive but both heartbeat AND signals stale → kill + restart
    # - Process alive and at least one is fresh → healthy
    if not proc["alive"]:
        status["action"] = "start"
        log.warning("V2 process not running — needs start")
    elif not heartbeat["fresh"] and not signals["fresh"]:
        status["action"] = "restart"
        log.warning(
            "V2 stale — heartbeat age=%s, signal age=%s — needs restart",
            heartbeat.get("age_s"),
            signals.get("age_s"),
        )
    else:
        status["healthy"] = True
        if verbose:
            print("Status:    HEALTHY")

    if status["action"] and not check_only:
        if _recently_restarted():
            status["action"] = "cooldown"
            if verbose:
                print("Status:    STALE but in cooldown — skipping restart")
        else:
            if verbose:
                print(f"Status:    {status['action'].upper()} — taking action")

            # Kill if running
            if proc["alive"] and proc["pid"]:
                kill_v2(proc["pid"])
                time.sleep(2)

            # Start fresh
            new_pid = start_v2()
            status["new_pid"] = new_pid
            if verbose:
                print(f"Restarted: PID {new_pid}")
    elif status["action"] and check_only:
        if verbose:
            print(f"Status:    {status['action'].upper()} (check-only, no action taken)")

    return status


def main():
    parser = argparse.ArgumentParser(description="V2 watchdog")
    parser.add_argument("--check", action="store_true", help="Check only, don't restart")
    parser.add_argument("--verbose", action="store_true", help="Print detailed output")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(str(LOG_PATH), mode="a", encoding="utf-8")
            if LOG_PATH.parent.exists()
            else logging.StreamHandler(),
        ],
    )

    result = run(check_only=args.check, verbose=args.verbose)
    sys.exit(0 if result["healthy"] else 1)


if __name__ == "__main__":
    main()
