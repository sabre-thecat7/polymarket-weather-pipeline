"""Post-reset operational gate for V2.

Purpose:
- Run the high-value restart checks that complement `/health` and `/validate`.
- Catch the common failure modes that can appear after a machine reboot, launchd
  restart, crash-loop, or manual service reset.

This script does NOT replace:
- `uv run python -m scripts.health_check --post-restart`
- `uv run python -m scripts.validate_v2_execution --hours 24`
- `uv run python -m scripts.validate_v2_collectors --hours 48 --check`

It adds the restart-specific checks that are currently spread across notes,
watchlists, and ad hoc commands.

Exit codes:
- 0 = PASS
- 1 = WARN
- 2 = CRITICAL

Usage:
    uv run python -m scripts.post_restart_gate
    uv run python -m scripts.post_restart_gate --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

import redis as redis_lib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn
from scripts.audit_yes_tp_sells import NON_ALERTING_STATUSES, audit_yes_tp_sells
from v2 import config as v2cfg
from v2.redis_client import get_redis

ROOT = Path(__file__).resolve().parents[1]
V2_ERROR_LOG = ROOT / "logs" / "v2_error.log"
LEGACY_MONOLITH = ROOT / "data" / "weather_trading.db"
PASS = 0
WARN = 1
CRITICAL = 2
LOG_TAIL_BYTES = 2_000_000
OBS_STALE_MINUTES = 120
OPS_METRICS_STALE_MINUTES = 30
WALLET_DRIFT_WARN_USD = 50.0
PRED_FAIL_WARN_PER_HOUR = 20
SIGNAL_RATIO_WARN = 0.70
SIGNAL_MIN_CITIES = 30
RUNTIME_ENV_NAMES = (
    "V2_TRADE_MODE",
    "V2_LIVE_ORDER_PLACEMENT_ENABLED",
    "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED",
    "V2_LIVE_BANKROLL_EPOCH_TS",
    "V2_LIVE_MAX_LEAD_HOURS",
)


@dataclass
class CheckResult:
    name: str
    status: int
    summary: str
    details: list[str]


def _label(status: int) -> str:
    return {PASS: "PASS", WARN: "WARN", CRITICAL: "CRITICAL"}[status]


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _latest_station_obs_time(conn, station: str | None = None) -> str | None:
    where_clauses = ["obs_time IS NOT NULL"]
    params: list[str] = []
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

    future_cutoff = _now_utc() + timedelta(minutes=60)
    fallback = rows[0][0]
    for row in rows:
        obs_time = row[0]
        parsed = _parse_ts(obs_time)
        if parsed is None:
            continue
        if parsed <= future_cutoff:
            return obs_time
    return fallback


def _result(name: str, status: int, summary: str, *details: str) -> CheckResult:
    return CheckResult(name=name, status=status, summary=summary, details=[d for d in details if d])


def _read_log_tail(path: Path) -> str:
    if not path.exists():
        return ""
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > LOG_TAIL_BYTES:
            fh.seek(-LOG_TAIL_BYTES, os.SEEK_END)
        return fh.read().decode("utf-8", errors="ignore")


def _run_module(module: str, *args: str, timeout: int = 300) -> tuple[int, str, str]:
    completed = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        env=_runtime_subprocess_env(),
        text=True,
        timeout=timeout,
    )
    return completed.returncode, completed.stdout.strip(), completed.stderr.strip()


def _launchctl_getenv(name: str) -> str | None:
    try:
        completed = subprocess.run(
            ["launchctl", "getenv", name],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except Exception:
        return None
    value = completed.stdout.strip()
    return value or None


def _runtime_subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    for name in RUNTIME_ENV_NAMES:
        if env.get(name):
            continue
        value = _launchctl_getenv(name)
        if value:
            env[name] = value
    return env


def _runtime_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name) or _launchctl_getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _tail_lines(text: str, limit: int = 5) -> list[str]:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-limit:]


def check_v2_process_count() -> CheckResult:
    result = subprocess.run(
        ["pgrep", "-fl", "v2.main"],
        check=False,
        capture_output=True,
        text=True,
    )
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) == 1:
        return _result("v2_process_count", PASS, "Exactly one v2.main process is running", lines[0])
    if len(lines) == 0:
        return _result(
            "v2_process_count",
            CRITICAL,
            "No v2.main process found after reset",
            "Start or restart com.polymarket.v2 before trusting the system state.",
        )
    return _result(
        "v2_process_count",
        CRITICAL,
        f"Multiple v2.main processes detected ({len(lines)})",
        *lines,
    )


def check_reconcile_fills() -> CheckResult:
    rc, stdout, stderr = _run_module("scripts.reconcile_live", "--fills")
    output = "\n".join(part for part in [stdout, stderr] if part)
    checked_match = re.search(r"Checked:\s+(\d+) positions", output)
    discrepancy_match = re.search(r"Discrepancies:\s+(\d+)", output)
    checked = int(checked_match.group(1)) if checked_match else None
    discrepancies = int(discrepancy_match.group(1)) if discrepancy_match else None

    if rc != 0:
        return _result(
            "reconcile_live_fills",
            WARN,
            f"reconcile_live --fills returned {rc}",
            *(_tail_lines(output) or ["No output captured"]),
        )
    if discrepancies is None:
        return _result(
            "reconcile_live_fills",
            WARN,
            "Could not parse reconcile_live --fills output",
            *(_tail_lines(output) or ["No output captured"]),
        )
    if discrepancies == 0:
        return _result(
            "reconcile_live_fills",
            PASS,
            f"Live fill reconcile clean ({checked or 0} positions checked)",
        )
    return _result(
        "reconcile_live_fills",
        WARN,
        f"Live fill reconcile found {discrepancies} discrepancies",
        *(_tail_lines(output) or ["No output captured"]),
    )


def check_story23_validator() -> CheckResult:
    rc, stdout, stderr = _run_module("scripts.story23_daily_validation", "--json")
    payload_text = stdout.strip() or stderr.strip()
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        return _result(
            "story23_daily_validation",
            WARN if rc <= 1 else CRITICAL,
            f"story23_daily_validation returned {rc} with non-JSON output",
            *(_tail_lines(payload_text) or ["No output captured"]),
        )

    status = int(payload.get("exit_code", rc))
    summary = payload.get("summary", {})
    warnings = payload.get("warnings", [])
    critical = payload.get("critical", [])
    detail_lines = []
    if summary:
        detail_lines.append(
            "TP: placement_enabled={placement} orders_48h={orders} fills_48h={fills} eligible_activated={eligible} ineligible_activated={ineligible}".format(
                placement=summary.get("live_order_placement_enabled", True),
                orders=summary.get("tp_sell_orders_48h", 0),
                fills=summary.get("tp_sell_fills_48h", 0),
                eligible=summary.get("tp_live_open_eligible_activated", 0),
                ineligible=summary.get("tp_live_open_ineligible_activated", 0),
            )
        )
        detail_lines.append(
            "Panel gap: live_hard_blocks={blocks} max_abs_panel_gap={gap}".format(
                blocks=summary.get("hard_blocks_live", 0),
                gap=summary.get("max_abs_panel_gap"),
            )
        )
        detail_lines.append(
            "YES TP audit: events_since_base={events} rows={rows} status_counts={counts}".format(
                events=summary.get("tp_event_rows_since_base_date", 0),
                rows=summary.get("tp_yes_audit_rows", 0),
                counts=summary.get("tp_yes_audit_status_counts", {}),
            )
        )
    report_path = payload.get("tp_audit_report_path")
    if report_path:
        detail_lines.append(f"TP audit report: {report_path}")
    report_error = payload.get("tp_audit_report_error")
    if report_error:
        detail_lines.append(f"TP audit report error: {report_error}")
    detail_lines.extend(critical[:3])
    detail_lines.extend(warnings[:3])

    if status == PASS:
        return _result(
            "story23_daily_validation", PASS, "Story 23 validator is clean", *detail_lines
        )
    if status == WARN:
        return _result(
            "story23_daily_validation", WARN, "Story 23 validator returned warnings", *detail_lines
        )
    return _result(
        "story23_daily_validation",
        CRITICAL,
        "Story 23 validator returned critical issues",
        *detail_lines,
    )


def check_live_bankroll_order_state() -> CheckResult:
    rc, stdout, stderr = _run_module(
        "scripts.report_live_bankroll_state", "--hours", "24", "--json"
    )
    payload_text = stdout.strip() or stderr.strip()
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        return _result(
            "live_bankroll_order_state",
            WARN if rc <= 1 else CRITICAL,
            f"live bankroll report returned {rc} with non-JSON output",
            *(_tail_lines(payload_text) or ["No output captured"]),
        )

    detail_keys = [
        "green",
        "bankroll_live",
        "drawdown_multiplier_live",
        "live_bankroll_epoch_configured",
        "live_bankroll_epoch_ts",
        "d0_xgb_hash_only_live_count",
        "d0_xgb_hash_only_recent_count",
        "d0_xgb_sent_without_clob_count",
        "d0_xgb_sent_without_clob_recent_count",
        "below_min_shares_reject_count",
        "working_live_with_clob_count",
        "bankroll_error",
        "schema_missing",
    ]
    details = [f"{key}={payload.get(key)}" for key in detail_keys if key in payload]
    if rc != 0:
        return _result(
            "live_bankroll_order_state",
            CRITICAL if rc > 1 else WARN,
            f"live bankroll report returned {rc}",
            *details,
        )
    if payload.get("green") is True:
        return _result(
            "live_bankroll_order_state",
            PASS,
            "Live bankroll and order-state gate is green",
            *details,
        )
    return _result(
        "live_bankroll_order_state",
        WARN,
        "Live bankroll and order-state gate needs attention",
        *details,
    )


def _fetch_json(url: str):
    with urlopen(url, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def check_dashboard_smoke() -> CheckResult:
    endpoints = {
        "summary": "http://localhost:8070/api/summary",
        "risk": "http://localhost:8070/api/risk",
        "ops_metrics": "http://localhost:8070/api/ops-metrics?" + urlencode({"hours": 2}),
    }
    details: list[str] = []
    failures: list[str] = []

    for name, url in endpoints.items():
        try:
            payload = _fetch_json(url)
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            failures.append(f"{name}: {exc}")
            continue

        if name == "ops_metrics":
            rows = len(payload) if isinstance(payload, list) else 0
            details.append(f"ops_metrics rows={rows}")
            if rows == 0:
                failures.append("ops_metrics: empty payload")
        elif isinstance(payload, dict):
            details.append(f"{name}: ok ({len(payload)} keys)")
        else:
            details.append(f"{name}: ok")

    if not failures:
        return _result("dashboard_smoke", PASS, "Dashboard API smoke passed", *details)
    return _result(
        "dashboard_smoke",
        WARN,
        f"Dashboard smoke has {len(failures)} issue(s)",
        *details,
        *failures,
    )


def check_latest_ops_metrics() -> CheckResult:
    conn = get_conn("trading")
    conn.row_factory = __import__("sqlite3").Row
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ops_metrics'"
        ).fetchone()
        if not exists:
            return _result("ops_metrics_snapshot", WARN, "ops_metrics table is missing")

        available = {r[1] for r in conn.execute("PRAGMA table_info(ops_metrics)").fetchall()}
        cols = [
            "ts",
            "heartbeat_age_s",
            "wallet_usdc",
            "deployed_live",
            "committed_live",
            "committed_live_db",
            "committed_live_gap_usdc",
            "wallet_expected_usdc",
            "wallet_drift_usdc",
            "wallet_basis_gap_usdc",
        ]
        selected = [col for col in cols if col in available]

        row = conn.execute(
            f"SELECT {', '.join(selected)} FROM ops_metrics ORDER BY ts DESC LIMIT 1"
        ).fetchone()
        if not row:
            return _result("ops_metrics_snapshot", WARN, "ops_metrics has no rows")

        values = {col: row[col] if col in selected else None for col in cols}

        ts = _parse_ts(values["ts"])
        age_minutes = None
        if ts is not None:
            age_minutes = (_now_utc() - ts).total_seconds() / 60

        drift = values["wallet_drift_usdc"]
        details = [
            f"ts={values['ts']}",
            f"wallet_drift_usdc={drift}",
            f"deployed_live={values['deployed_live']}",
            f"committed_live={values['committed_live']}",
        ]
        if values["committed_live_db"] is not None:
            details.append(f"committed_live_db={values['committed_live_db']}")
        if values["committed_live_gap_usdc"] is not None:
            details.append(f"committed_live_gap_usdc={values['committed_live_gap_usdc']}")
        if values["wallet_basis_gap_usdc"] is not None:
            details.append(f"wallet_basis_gap_usdc={values['wallet_basis_gap_usdc']}")

        warnings: list[str] = []
        if age_minutes is not None and age_minutes > OPS_METRICS_STALE_MINUTES:
            warnings.append(f"latest ops_metrics row is {age_minutes:.1f}m old")
        if drift is not None and float(drift) < -WALLET_DRIFT_WARN_USD:
            warnings.append(
                f"wallet cash deficit {float(drift):+.2f} exceeds ${WALLET_DRIFT_WARN_USD:.0f} warning threshold"
            )
        committed_gap = values["committed_live_gap_usdc"]
        if committed_gap is not None and abs(float(committed_gap)) > WALLET_DRIFT_WARN_USD:
            warnings.append(
                f"DB/CLOB committed cash gap {float(committed_gap):+.2f} exceeds ${WALLET_DRIFT_WARN_USD:.0f}"
            )
        if values["heartbeat_age_s"] is not None and float(values["heartbeat_age_s"]) > 120:
            warnings.append(f"heartbeat_age_s={values['heartbeat_age_s']}")

        if warnings:
            return _result(
                "ops_metrics_snapshot",
                WARN,
                "Latest ops metrics need attention",
                *details,
                *warnings,
            )
        return _result("ops_metrics_snapshot", PASS, "Latest ops metrics look healthy", *details)
    finally:
        conn.close()


def check_signal_volume() -> CheckResult:
    conn = get_conn("trading")
    try:
        now = _now_utc()
        start_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start_yesterday = start_today - timedelta(days=1)
        end_yesterday = start_yesterday + (now - start_today)

        today = conn.execute(
            "SELECT COUNT(*) as n, COUNT(DISTINCT city) as cities "
            "FROM v2_signals WHERE ts >= ? AND ts < ?",
            (start_today.isoformat(), now.isoformat()),
        ).fetchone()
        yesterday = conn.execute(
            "SELECT COUNT(*) as n, COUNT(DISTINCT city) as cities "
            "FROM v2_signals WHERE ts >= ? AND ts < ?",
            (start_yesterday.isoformat(), end_yesterday.isoformat()),
        ).fetchone()
        today_n, today_cities = int(today[0] or 0), int(today[1] or 0)
        yday_n, yday_cities = int(yesterday[0] or 0), int(yesterday[1] or 0)
        ratio = today_n / max(yday_n, 1)
        city_ratio = today_cities / max(yday_cities, 1)

        details = [
            f"today_window={start_today.isoformat()}..{now.isoformat()}",
            f"matched_yesterday={start_yesterday.isoformat()}..{end_yesterday.isoformat()}",
            f"today={today_n} signals across {today_cities} cities",
            f"matched_yesterday={yday_n} signals across {yday_cities} cities",
            f"ratio={ratio:.0%}",
            f"city_ratio={city_ratio:.0%}",
        ]

        warnings: list[str] = []
        if yday_cities >= SIGNAL_MIN_CITIES and city_ratio < SIGNAL_RATIO_WARN:
            warnings.append(
                f"signal city coverage dropped to {today_cities}/{yday_cities} of the matched yesterday window"
            )
        if yday_n > 100 and ratio < SIGNAL_RATIO_WARN:
            warnings.append(f"signal volume dropped to {ratio:.0%} of the matched yesterday window")

        if warnings:
            return _result(
                "signal_volume",
                WARN,
                "Signal generation volume is below expectations",
                *details,
                *warnings,
            )
        return _result("signal_volume", PASS, "Signal generation volume looks normal", *details)
    finally:
        conn.close()


def check_prediction_failures() -> CheckResult:
    tail = _read_log_tail(V2_ERROR_LOG)
    if not tail:
        return _result("prediction_failures", WARN, "v2_error.log is missing or empty")

    cutoff = _now_utc() - timedelta(hours=1)
    total = 0
    recent = 0
    by_city: dict[str, int] = {}
    for line in tail.splitlines():
        if "Prediction failed" not in line:
            continue
        total += 1
        ts_match = re.match(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})", line)
        ts = _parse_ts(ts_match.group(1)) if ts_match else None
        if ts is not None and ts >= cutoff:
            recent += 1
            city_match = re.search(r"Prediction failed \(ols\):\s+(\S+)", line)
            if city_match:
                city = city_match.group(1)
                by_city[city] = by_city.get(city, 0) + 1

    details = [f"total={total}", f"last_hour={recent}"]
    if by_city:
        top = sorted(by_city.items(), key=lambda item: item[1], reverse=True)[:5]
        details.extend([f"{city}: {count}" for city, count in top])

    if recent > PRED_FAIL_WARN_PER_HOUR:
        return _result(
            "prediction_failures",
            WARN,
            f"Prediction failures exceeded {PRED_FAIL_WARN_PER_HOUR}/hour",
            *details,
        )
    return _result("prediction_failures", PASS, "Prediction failure rate is acceptable", *details)


def check_tp_sell_chain() -> CheckResult:
    conn = get_conn("trading")
    try:
        cutoff_ts = (_now_utc() - timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S")
        tp_rows = conn.execute(
            """
            SELECT exit_strategy, tp_activated
            FROM v2_positions
            WHERE mode = 'live'
              AND status = 'open'
              AND tp_activation IS NOT NULL
            """
        ).fetchall()
        eligible_segments = set(v2cfg.TP_SHADOW_EXECUTE_SEGMENTS)
        open_armed = len(tp_rows)
        open_activated = sum(int(row[1] or 0) for row in tp_rows)
        eligible_open = sum(1 for row in tp_rows if row[0] in eligible_segments)
        eligible_activated = sum(int(row[1] or 0) for row in tp_rows if row[0] in eligible_segments)
        ineligible_activated = open_activated - eligible_activated
        live_order_placement_enabled = _runtime_bool(
            "V2_LIVE_ORDER_PLACEMENT_ENABLED",
            bool(v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED),
        )
        sell_orders = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM v2_orders
                WHERE mode = 'live' AND order_action = 'SELL'
                  AND exit_reason = 'tp_trailing'
                  AND created_at >= datetime('now', '-48 hours')
                """
            ).fetchone()[0]
        )
        sell_fills = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM v2_fills f
                JOIN v2_orders o ON o.id = f.order_id
                WHERE o.mode = 'live' AND o.order_action = 'SELL'
                  AND o.exit_reason = 'tp_trailing'
                  AND f.fill_ts >= datetime('now', '-48 hours')
                """
            ).fetchone()[0]
        )
        tp_audit_rows = audit_yes_tp_sells(
            mode="live",
            since_ts=cutoff_ts,
            include_ok=True,
            conn=conn,
        )
        tp_event_rows = int(
            conn.execute(
                "SELECT COUNT(*) FROM v2_tp_events WHERE ts >= ?",
                (cutoff_ts,),
            ).fetchone()[0]
        )
        tp_status_counts: dict[str, int] = {}
        suspicious_examples: list[str] = []
        for row in tp_audit_rows:
            status = str(row["audit_status"])
            tp_status_counts[status] = tp_status_counts.get(status, 0) + 1
            if status not in NON_ALERTING_STATUSES and len(suspicious_examples) < 3:
                suspicious_examples.append(f"{row['order_id']}:{status}")
        tp_missing_exit_event = int(tp_status_counts.get("missing_exit_event", 0))
        tp_missing_config = int(tp_status_counts.get("missing_tp_config", 0))
        tp_unsupported = sum(
            count
            for status, count in tp_status_counts.items()
            if status not in NON_ALERTING_STATUSES
            and status not in {"missing_exit_event", "missing_tp_config"}
        )

        details = [
            f"live_order_placement_enabled={live_order_placement_enabled}",
            f"open_armed={open_armed}",
            f"open_activated={open_activated}",
            f"eligible_open={eligible_open}",
            f"eligible_activated={eligible_activated}",
            f"ineligible_activated={ineligible_activated}",
            f"sell_orders_48h={sell_orders}",
            f"sell_fills_48h={sell_fills}",
            f"tp_events_48h={tp_event_rows}",
            f"tp_yes_audit_rows_48h={len(tp_audit_rows)}",
            f"tp_yes_audit_status_counts={tp_status_counts}",
        ]
        if suspicious_examples:
            details.append(f"tp_yes_audit_examples={', '.join(suspicious_examples)}")

        warning_details: list[str] = []
        if sell_orders > 0 and sell_fills == 0:
            warning_details.append("Live TP SELL orders exist but none have filled in the last 48h")
        if tp_missing_config > 0:
            warning_details.append(
                f"YES TP audit found {tp_missing_config} live tp_trailing sell(s) with missing TP config evidence"
            )
        if tp_unsupported > 0:
            warning_details.append(
                f"YES TP audit found {tp_unsupported} suspicious live tp_trailing sell(s) without pullback support"
            )
        if tp_missing_exit_event > 0 and tp_event_rows > 0:
            warning_details.append(
                f"YES TP audit found {tp_missing_exit_event} live tp_trailing sell(s) missing exit-order ledger evidence while TP events are otherwise present"
            )
        if warning_details:
            return _result(
                "tp_sell_chain",
                WARN,
                "Live TP SELL chain needs attention",
                *details,
                *warning_details,
            )
        if ineligible_activated > 0 and eligible_activated == 0:
            return _result(
                "tp_sell_chain",
                PASS,
                "No eligible live TP SELL trigger yet; current activated positions are non-eligible segments",
                *details,
            )
        if not live_order_placement_enabled and eligible_activated > 0:
            return _result(
                "tp_sell_chain",
                PASS,
                "Live TP SELL chain intentionally held by live placement freeze",
                *details,
            )
        if live_order_placement_enabled and eligible_activated > 0:
            return _result(
                "tp_sell_chain",
                PASS,
                "Live TP trailing positions are armed and waiting for pullback",
                *details,
            )
        if sell_orders > 0 or sell_fills > 0 or tp_audit_rows:
            return _result(
                "tp_sell_chain",
                PASS,
                "Live TP SELL chain and YES TP audit look consistent",
                *details,
            )
        return _result("tp_sell_chain", PASS, "No eligible live TP SELL trigger yet", *details)
    finally:
        conn.close()


def check_split_db_hygiene() -> CheckResult:
    if not LEGACY_MONOLITH.exists():
        return _result("split_db_hygiene", PASS, "Legacy monolith file is absent")

    completed = subprocess.run(
        ["lsof", str(LEGACY_MONOLITH)],
        check=False,
        capture_output=True,
        text=True,
    )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if len(lines) <= 1:
        return _result("split_db_hygiene", PASS, "No open handles on legacy monolith DB")
    return _result(
        "split_db_hygiene",
        WARN,
        f"Legacy monolith DB still has {len(lines) - 1} open handle(s)",
        *lines[:5],
    )


def check_live_obs_freshness() -> CheckResult:
    import config

    try:
        redis_client = get_redis()
    except (redis_lib.RedisError, OSError, ValueError) as exc:
        return _result("live_obs_freshness", WARN, f"Could not connect to Redis: {exc}")

    stale: list[str] = []
    weather_conn = None
    try:
        weather_conn = get_conn("weather")
        now = _now_utc()
        for city in sorted(v2cfg.V2_LIVE_CITIES):
            key = v2cfg.KEY_OBS.format(city=city)
            data = redis_client.hgetall(key)
            redis_ts = _parse_ts(data.get("latest_time")) if data else None
            redis_age_minutes = None
            if redis_ts is not None:
                redis_age_minutes = (now - redis_ts).total_seconds() / 60

            db_age_minutes = None
            station = config.CITIES.get(city, {}).get("primary_station")
            if station and weather_conn is not None:
                db_latest = _latest_station_obs_time(weather_conn, station=station)
                db_ts = _parse_ts(db_latest)
                if db_ts is not None:
                    db_age_minutes = (now - db_ts).total_seconds() / 60

            best_age_minutes = db_age_minutes if db_age_minutes is not None else redis_age_minutes
            if best_age_minutes is None:
                stale.append(f"{city}: missing obs key and station fallback")
                continue
            if best_age_minutes > OBS_STALE_MINUTES:
                stale.append(f"{city}: {best_age_minutes:.1f}m old")
    finally:
        if weather_conn is not None:
            weather_conn.close()
        redis_client.close()

    if not stale:
        return _result(
            "live_obs_freshness",
            PASS,
            f"Live-city obs keys are fresh for {len(v2cfg.V2_LIVE_CITIES)} cities",
        )
    return _result(
        "live_obs_freshness",
        WARN,
        f"{len(stale)} live-city obs key(s) are stale or missing",
        *stale[:10],
    )


def run_gate() -> tuple[int, list[CheckResult]]:
    checks = [
        check_v2_process_count(),
        check_reconcile_fills(),
        check_live_bankroll_order_state(),
        check_dashboard_smoke(),
        check_signal_volume(),
        check_prediction_failures(),
        check_tp_sell_chain(),
        check_split_db_hygiene(),
        check_live_obs_freshness(),
    ]
    if any(check.status == CRITICAL for check in checks):
        return CRITICAL, checks
    if any(check.status == WARN for check in checks):
        return WARN, checks
    return PASS, checks


def print_report(status: int, checks: list[CheckResult]):
    print(f"POST-RESET GATE: {_label(status)}")
    print(f"Run at: {_now_utc().isoformat()}")
    print("Complements: /health, /validate")
    print()
    for check in checks:
        print(f"[{_label(check.status):8s}] {check.name}: {check.summary}")
        for detail in check.details:
            print(f"  - {detail}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Post-reset operational gate")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text")
    args = parser.parse_args()

    status, checks = run_gate()
    if args.json:
        payload = {
            "status": _label(status),
            "exit_code": status,
            "checks": [asdict(check) for check in checks],
            "generated_at": _now_utc().isoformat(),
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print_report(status, checks)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
