"""Temporary Story 23 daily integrity validator.

Purpose:
- Run a focused daily validation for the Story 23 model_biases + panel-gap fix.
- Keep this separate from permanent ops metrics so it is explicit and easy to remove.
- Include TP live-exit validation until the first real tracked live SELL is observed.

Remove this script and its launchd plist after Story 23 validation is signed off.

Exit codes:
- 0 = PASS
- 1 = WARN
- 2 = CRITICAL

Usage:
    uv run python -m scripts.story23_daily_validation
    uv run python -m scripts.story23_daily_validation --json
    uv run python -m scripts.story23_daily_validation --base-date 2026-04-17
    uv run python -m scripts.story23_daily_validation --tp-audit-report-path reports/story23_tp_audit_20260420.md
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from db_router import DB_PATHS, get_conn
from scripts.audit_yes_tp_sells import NON_ALERTING_STATUSES, audit_yes_tp_sells
from v2 import config as v2cfg

ROOT = Path(__file__).resolve().parents[1]
V2_ERROR_LOG = ROOT / "logs" / "v2_error.log"
DEFAULT_TP_AUDIT_REPORT_DIR = ROOT / "reports"
PASS = 0
WARN = 1
CRITICAL = 2
LIVE_PANEL_GAP_WARN_C = 5.0
OUTLIER_WARN_C = 5.0
LOG_TAIL_BYTES = 2_000_000
TP_ELIGIBLE_SEGMENTS = frozenset(v2cfg.TP_SHADOW_EXECUTE_SEGMENTS)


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


def _runtime_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name) or _launchctl_getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _runtime_int(name: str, default: int) -> int:
    raw = os.environ.get(name) or _launchctl_getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _run_query(conn, query: str, params: list | tuple | None = None) -> pd.DataFrame:
    return pd.read_sql_query(query, conn, params=params or ())


def _city_placeholders(cities: list[str]) -> str:
    return ",".join("?" for _ in cities)


def _recent_log_matches(log_path: Path, cutoff_date: str, markers: tuple[str, ...]) -> list[str]:
    if not log_path.exists():
        return []

    size = log_path.stat().st_size
    with log_path.open("rb") as fh:
        if size > LOG_TAIL_BYTES:
            fh.seek(-LOG_TAIL_BYTES, os.SEEK_END)
        text = fh.read().decode("utf-8", errors="ignore")

    matches: list[str] = []
    for line in text.splitlines():
        if len(line) < 10 or line[:10] < cutoff_date:
            continue
        if any(marker in line for marker in markers):
            matches.append(line)
    return matches


def _check_redis_model_biases(live_cities: list[str]) -> dict:
    try:
        import redis
    except ImportError as exc:
        return {
            "redis_error": f"redis import failed: {exc}",
            "redis_model_keys_present": 0,
            "redis_model_keys_missing": list(live_cities),
            "redis_model_biases_field_missing": list(live_cities),
        }

    try:
        client = redis.from_url(v2cfg.REDIS_URL, decode_responses=True)
        missing_keys: list[str] = []
        missing_field: list[str] = []
        present = 0
        for city in live_cities:
            key = v2cfg.KEY_MODEL.format(city=city)
            if not client.exists(key):
                missing_keys.append(city)
                continue
            present += 1
            if client.hget(key, "model_biases") is None:
                missing_field.append(city)
        client.close()
        return {
            "redis_error": None,
            "redis_model_keys_present": present,
            "redis_model_keys_missing": missing_keys,
            "redis_model_biases_field_missing": missing_field,
        }
    except (redis.RedisError, OSError, ValueError) as exc:
        return {
            "redis_error": str(exc),
            "redis_model_keys_present": 0,
            "redis_model_keys_missing": list(live_cities),
            "redis_model_biases_field_missing": list(live_cities),
        }


def collect_story23_summary(base_date: str | None = None) -> dict:
    run_date = datetime.now().date().isoformat()
    if base_date is None:
        base_date = (datetime.now().date() - timedelta(days=1)).isoformat()

    live_cities = sorted(v2cfg.V2_LIVE_CITIES)
    live_max_lead_hours = _runtime_int("V2_LIVE_MAX_LEAD_HOURS", int(v2cfg.V2_LIVE_MAX_LEAD_HOURS))
    summary = {
        "run_date": run_date,
        "base_date": base_date,
        "trading_db": DB_PATHS["trading"],
        "weather_db": DB_PATHS["weather"],
        "live_cities": live_cities,
        "live_max_lead_hours": live_max_lead_hours,
        "live_order_placement_enabled": _runtime_bool(
            "V2_LIVE_ORDER_PLACEMENT_ENABLED",
            bool(v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED),
        ),
        "remove_after": "Remove after Story 23 validation closes.",
    }

    summary.update(_check_redis_model_biases(live_cities))
    summary["recent_parity_failures"] = _recent_log_matches(
        V2_ERROR_LOG,
        base_date,
        ("parity failure",),
    )

    with get_conn("trading") as conn:
        signal_query = f"""
        WITH latest_signals AS (
            SELECT city, market_date, panel_gap, posterior_mean, panel_mean, ts,
                   ROW_NUMBER() OVER (PARTITION BY city, market_date ORDER BY ts DESC) AS rn
            FROM v2_signals
            WHERE city IN ({_city_placeholders(live_cities)})
              AND lead_hours <= ?
              AND market_date >= ?
        )
        SELECT city, market_date, panel_gap, posterior_mean, panel_mean, ts
        FROM latest_signals
        WHERE rn = 1
        ORDER BY market_date, city
        """
        df_signals = _run_query(conn, signal_query, [*live_cities, live_max_lead_hours, base_date])
        summary["recent_live_signal_rows"] = len(df_signals)
        summary["max_abs_panel_gap"] = None
        summary["live_rows_panel_gap_over_warn"] = 0
        if not df_signals.empty:
            df_signals["abs_panel_gap"] = pd.to_numeric(
                df_signals["panel_gap"], errors="coerce"
            ).abs()
            if df_signals["abs_panel_gap"].notna().any():
                summary["max_abs_panel_gap"] = float(df_signals["abs_panel_gap"].max())
            summary["live_rows_panel_gap_over_warn"] = int(
                (df_signals["abs_panel_gap"] > LIVE_PANEL_GAP_WARN_C).sum()
            )

        block_query = """
        SELECT city, market_date, ts, panel_gap
        FROM v2_signal_blocks
        WHERE ts >= ?
          AND (lead_hours IS NULL OR lead_hours <= ?)
          AND reason = 'panel_gap_hard_block'
        ORDER BY ts DESC
        """
        df_blocks = _run_query(conn, block_query, [base_date, live_max_lead_hours])
        summary["hard_blocks_total"] = len(df_blocks)
        summary["hard_blocks_live"] = (
            int(df_blocks["city"].isin(live_cities).sum()) if not df_blocks.empty else 0
        )
        summary["hard_blocks_non_live"] = summary["hard_blocks_total"] - summary["hard_blocks_live"]
        summary["hard_block_top_cities"] = (
            {
                str(city): int(count)
                for city, count in df_blocks["city"].value_counts().head(5).items()
            }
            if not df_blocks.empty
            else {}
        )

        tp_orders_query = """
        SELECT COUNT(*) AS count
        FROM v2_orders
        WHERE mode = 'live'
          AND order_action = 'SELL'
          AND exit_reason = 'tp_trailing'
          AND created_at >= datetime('now', '-48 hours')
        """
        summary["tp_sell_orders_48h"] = int(_run_query(conn, tp_orders_query)["count"].iloc[0])

        tp_fills_query = """
        SELECT COUNT(*) AS count
        FROM v2_fills f
        JOIN v2_orders o ON f.order_id = o.id
        WHERE o.mode = 'live'
          AND o.order_action = 'SELL'
          AND o.exit_reason = 'tp_trailing'
          AND f.fill_ts >= datetime('now', '-48 hours')
        """
        summary["tp_sell_fills_48h"] = int(_run_query(conn, tp_fills_query)["count"].iloc[0])

        tp_event_query = """
        SELECT COUNT(*) AS count
        FROM v2_tp_events
        WHERE ts >= ?
        """
        summary["tp_event_rows_since_base_date"] = int(
            _run_query(conn, tp_event_query, [base_date])["count"].iloc[0]
        )

        tp_state_query = """
        SELECT exit_strategy, tp_activated
        FROM v2_positions
        WHERE mode = 'live'
          AND status = 'open'
          AND tp_activation IS NOT NULL
        """
        df_tp_state = _run_query(conn, tp_state_query)
        summary["tp_eligible_segments"] = sorted(TP_ELIGIBLE_SEGMENTS)
        summary["tp_live_open_armed"] = len(df_tp_state)
        summary["tp_live_open_activated"] = 0
        summary["tp_live_open_eligible"] = 0
        summary["tp_live_open_eligible_activated"] = 0
        summary["tp_live_open_ineligible_activated"] = 0
        if not df_tp_state.empty:
            tp_flags = pd.to_numeric(df_tp_state["tp_activated"], errors="coerce").fillna(0)
            eligible_mask = df_tp_state["exit_strategy"].isin(TP_ELIGIBLE_SEGMENTS)
            summary["tp_live_open_activated"] = int(tp_flags.sum())
            summary["tp_live_open_eligible"] = int(eligible_mask.sum())
            summary["tp_live_open_eligible_activated"] = int(tp_flags[eligible_mask].sum())
            summary["tp_live_open_ineligible_activated"] = (
                summary["tp_live_open_activated"] - summary["tp_live_open_eligible_activated"]
            )

        tp_audit_rows = audit_yes_tp_sells(
            mode="live",
            since_ts=base_date,
            include_ok=True,
            conn=conn,
        )
        tp_status_counts: dict[str, int] = {}
        for row in tp_audit_rows:
            status = str(row["audit_status"])
            tp_status_counts[status] = tp_status_counts.get(status, 0) + 1
        summary["tp_yes_audit_rows"] = len(tp_audit_rows)
        summary["tp_yes_audit_status_counts"] = tp_status_counts
        summary["tp_yes_audit_suspicious_rows"] = [
            {
                "order_id": int(row["order_id"]),
                "order_ts": str(row["order_ts"]),
                "city": str(row["city"]),
                "market_date": str(row["market_date"]),
                "bucket": str(row["bucket"]),
                "sell_price": round(float(row["sell_price"]), 3),
                "activation_price": (
                    None
                    if row["activation_price"] is None
                    else round(float(row["activation_price"]), 3)
                ),
                "recorded_peak_price": (
                    None
                    if row["recorded_peak_price"] is None
                    else round(float(row["recorded_peak_price"]), 3)
                ),
                "allowed_pullback_price": (
                    None
                    if row["allowed_pullback_price"] is None
                    else round(float(row["allowed_pullback_price"]), 3)
                ),
                "sell_vs_activation": (
                    None
                    if row["sell_vs_activation"] is None
                    else round(float(row["sell_vs_activation"]), 3)
                ),
                "audit_status": str(row["audit_status"]),
            }
            for row in tp_audit_rows
            if str(row["audit_status"]) not in NON_ALERTING_STATUSES
        ]
        summary["tp_yes_audit_suspicious_examples"] = summary["tp_yes_audit_suspicious_rows"][:5]

        accuracy_query = f"""
        WITH latest_signals AS (
            SELECT city, market_date, posterior_mean,
                   ROW_NUMBER() OVER (PARTITION BY city, market_date ORDER BY ts DESC) AS rn
            FROM v2_signals
            WHERE city IN ({_city_placeholders(live_cities)})
              AND lead_hours <= ?
              AND signal_source = 'ols'
              AND market_date >= ?
        )
        SELECT s.city, s.market_date, s.posterior_mean, w.max_temp, w.units
        FROM latest_signals s
        JOIN wu_daily w ON s.city = w.city AND s.market_date = w.date
        WHERE s.rn = 1
        ORDER BY s.market_date, s.city
        """
        df_accuracy = _run_query(
            conn,
            accuracy_query,
            [*live_cities, live_max_lead_hours, base_date],
        )
        summary["accuracy_rows"] = len(df_accuracy)
        summary["mae_by_date"] = {}
        summary["largest_outlier"] = None
        if not df_accuracy.empty:
            df_accuracy["abs_error"] = (
                df_accuracy["posterior_mean"] - df_accuracy["max_temp"]
            ).abs()
            summary["mae_by_date"] = {
                str(idx): float(value)
                for idx, value in df_accuracy.groupby("market_date")["abs_error"]
                .mean()
                .round(3)
                .items()
            }
            top_outlier = df_accuracy.sort_values("abs_error", ascending=False).iloc[0]
            summary["largest_outlier"] = {
                "city": str(top_outlier["city"]),
                "market_date": str(top_outlier["market_date"]),
                "abs_error": float(round(top_outlier["abs_error"], 3)),
                "posterior_mean": float(top_outlier["posterior_mean"]),
                "actual_max_temp": float(top_outlier["max_temp"]),
                "units": str(top_outlier["units"]),
            }

        pnl_query = """
        SELECT mode,
               COUNT(*) AS trades,
               ROUND(SUM(pnl), 2) AS pnl,
               ROUND(
                   SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END) /
                   NULLIF(ABS(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END)), 0),
                   3
               ) AS pf
        FROM v2_positions
        WHERE status = 'closed'
          AND market_date >= ?
          AND mode IN ('live', 'dry')
        GROUP BY mode
        ORDER BY mode
        """
        df_pnl = _run_query(conn, pnl_query, [base_date])
        summary["pnl_by_mode"] = {
            str(row["mode"]): {
                "trades": int(row["trades"]),
                "pnl": float(row["pnl"]),
                "pf": None if pd.isna(row["pf"]) else float(row["pf"]),
            }
            for _, row in df_pnl.iterrows()
        }

    return summary


def evaluate_story23_summary(summary: dict) -> tuple[int, list[str], list[str]]:
    critical: list[str] = []
    warnings: list[str] = []

    if summary.get("redis_error"):
        critical.append(f"Redis model check failed: {summary['redis_error']}")
    if summary.get("redis_model_keys_missing"):
        critical.append(
            "Missing Redis model keys for live cities: "
            + ", ".join(summary["redis_model_keys_missing"])
        )
    if summary.get("redis_model_biases_field_missing"):
        critical.append(
            "Missing Redis model_biases field for live cities: "
            + ", ".join(summary["redis_model_biases_field_missing"])
        )
    if summary.get("recent_parity_failures"):
        critical.append(
            f"Recent model_biases parity failures in logs: {len(summary['recent_parity_failures'])}"
        )

    if summary.get("recent_live_signal_rows", 0) == 0:
        warnings.append("No recent live-city signals since base date")
    if (summary.get("hard_blocks_live") or 0) > 0:
        warnings.append(
            f"Live panel-gap hard blocks since base date: {summary['hard_blocks_live']}"
        )
    if (summary.get("live_rows_panel_gap_over_warn") or 0) > 0:
        warnings.append(
            f"Live-city signal rows with abs(panel_gap) > {LIVE_PANEL_GAP_WARN_C:.1f}C: {summary['live_rows_panel_gap_over_warn']}"
        )
    if summary.get("accuracy_rows", 0) == 0:
        warnings.append("No resolved live-city accuracy rows yet")
    largest_outlier = summary.get("largest_outlier")
    if largest_outlier and largest_outlier["abs_error"] > OUTLIER_WARN_C:
        warnings.append(
            f"Largest resolved accuracy outlier is {largest_outlier['city']} at {largest_outlier['abs_error']:.2f}{largest_outlier['units'].upper()}"
        )

    tp_orders = summary.get("tp_sell_orders_48h", 0)
    tp_fills = summary.get("tp_sell_fills_48h", 0)
    live_order_placement_enabled = bool(summary.get("live_order_placement_enabled", True))
    tp_eligible_activated = summary.get("tp_live_open_eligible_activated", 0)
    tp_event_rows = summary.get("tp_event_rows_since_base_date", 0)
    tp_audit_counts = summary.get("tp_yes_audit_status_counts", {})
    tp_missing_exit_event = int(tp_audit_counts.get("missing_exit_event", 0))
    tp_missing_config = int(tp_audit_counts.get("missing_tp_config", 0))
    tp_unsupported = sum(
        count
        for status, count in tp_audit_counts.items()
        if status not in NON_ALERTING_STATUSES
        and status not in {"missing_exit_event", "missing_tp_config"}
    )
    if tp_orders == 0 and tp_fills == 0:
        if tp_eligible_activated > 0:
            if live_order_placement_enabled:
                warnings.append(
                    f"{tp_eligible_activated} live TP-eligible positions have tp_activated=1 but no live TP SELL orders/fills in the last 48h"
                )
    elif tp_orders > 0 and tp_fills == 0:
        warnings.append("Live TP SELL orders exist in the last 48h but none have filled yet")
    if tp_missing_config > 0:
        warnings.append(
            f"YES TP audit found {tp_missing_config} live tp_trailing sell(s) with missing TP config evidence"
        )
    if tp_unsupported > 0:
        warnings.append(
            f"YES TP audit found {tp_unsupported} suspicious live tp_trailing sell(s) without pullback support"
        )
    if tp_missing_exit_event > 0 and tp_event_rows > 0:
        warnings.append(
            f"YES TP audit found {tp_missing_exit_event} live tp_trailing sell(s) missing exit-order ledger evidence while TP events are otherwise present"
        )

    if critical:
        return CRITICAL, critical, warnings
    if warnings:
        return WARN, critical, warnings
    return PASS, critical, warnings


def _status_label(exit_code: int) -> str:
    return {PASS: "PASS", WARN: "WARN", CRITICAL: "CRITICAL"}[exit_code]


def default_tp_audit_report_path(run_date: str) -> Path:
    return DEFAULT_TP_AUDIT_REPORT_DIR / f"story23_tp_audit_{run_date.replace('-', '')}.md"


def render_tp_audit_markdown(
    summary: dict,
    exit_code: int,
    critical: list[str],
    warnings: list[str],
) -> str:
    tp_messages = [
        message
        for message in [*critical, *warnings]
        if "TP " in message or "tp_trailing" in message or "tp_activated" in message
    ]
    rows = summary.get("tp_yes_audit_suspicious_rows", [])

    lines = [
        f"# Story 23 TP Audit - {summary['run_date']}",
        "",
        f"- Validator status: {_status_label(exit_code)}",
        f"- Base date: {summary['base_date']}",
        f"- TP events since base date: {summary['tp_event_rows_since_base_date']}",
        f"- YES TP audit rows: {summary['tp_yes_audit_rows']}",
        f"- YES TP audit status counts: {summary['tp_yes_audit_status_counts']}",
        "- Scope: runtime execution evidence from v2_tp_events for live YES tp_trailing sells.",
        "",
    ]

    if tp_messages:
        lines.extend(["## TP Warnings", ""])
        lines.extend(f"- {message}" for message in tp_messages)
        lines.append("")

    lines.extend(["## Suspicious Rows", ""])
    if not rows:
        lines.append("No suspicious live YES tp_trailing sells found.")
        lines.append("")
    else:
        lines.extend(
            [
                "| order_id | ts | city | market_date | bucket | sell | activation | peak | allowed_pullback | delta_vs_activation | status |",
                "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for row in rows:
            lines.append(
                "| {order_id} | {order_ts} | {city} | {market_date} | {bucket} | {sell_price} | {activation_price} | {recorded_peak_price} | {allowed_pullback_price} | {sell_vs_activation} | {audit_status} |".format(
                    order_id=row["order_id"],
                    order_ts=row["order_ts"],
                    city=row["city"],
                    market_date=row["market_date"],
                    bucket=row["bucket"],
                    sell_price=row["sell_price"],
                    activation_price=row["activation_price"],
                    recorded_peak_price=row["recorded_peak_price"],
                    allowed_pullback_price=row["allowed_pullback_price"],
                    sell_vs_activation=row["sell_vs_activation"],
                    audit_status=row["audit_status"],
                )
            )
        lines.append("")

    return "\n".join(lines)


def write_tp_audit_report(
    summary: dict,
    exit_code: int,
    critical: list[str],
    warnings: list[str],
    path: Path | None = None,
) -> Path:
    report_path = path or default_tp_audit_report_path(summary["run_date"])
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        render_tp_audit_markdown(summary, exit_code, critical, warnings),
        encoding="utf-8",
    )
    return report_path


def print_story23_report(summary: dict, exit_code: int, critical: list[str], warnings: list[str]):
    print(f"STORY23 DAILY VALIDATION: {_status_label(exit_code)}")
    print(f"Run date: {summary['run_date']}  Base date: {summary['base_date']}")
    print(
        f"Measurement source: {summary['trading_db']} (weather via ATTACH: {summary['weather_db']})"
    )
    print(
        f"Redis model keys present: {summary['redis_model_keys_present']}/{len(summary['live_cities'])} live cities"
    )
    print(
        f"Live-city signals: {summary['recent_live_signal_rows']} rows, max abs panel_gap={summary['max_abs_panel_gap']}, over-warn rows={summary['live_rows_panel_gap_over_warn']}"
    )
    print(
        f"Hard blocks: total={summary['hard_blocks_total']} live={summary['hard_blocks_live']} non-live={summary['hard_blocks_non_live']} top={summary['hard_block_top_cities']}"
    )
    print(
        "TP validation: "
        f"orders_48h={summary['tp_sell_orders_48h']} fills_48h={summary['tp_sell_fills_48h']} "
        f"tp_events_since_base={summary['tp_event_rows_since_base_date']} "
        f"open_armed={summary['tp_live_open_armed']} open_activated={summary['tp_live_open_activated']} "
        f"eligible_open={summary['tp_live_open_eligible']} eligible_activated={summary['tp_live_open_eligible_activated']} "
        f"ineligible_activated={summary['tp_live_open_ineligible_activated']}"
    )
    print(
        f"YES TP audit: rows={summary['tp_yes_audit_rows']} status_counts={summary['tp_yes_audit_status_counts']} examples={summary['tp_yes_audit_suspicious_examples']}"
    )
    print(
        f"Accuracy rows: {summary['accuracy_rows']} MAE by date={summary['mae_by_date']} largest_outlier={summary['largest_outlier']}"
    )
    print(f"Closed P&L: {summary['pnl_by_mode']}")
    print(summary["remove_after"])
    if critical:
        print("Critical:")
        for msg in critical:
            print(f"- {msg}")
    if warnings:
        print("Warnings:")
        for msg in warnings:
            print(f"- {msg}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Temporary Story 23 daily validation")
    parser.add_argument(
        "--base-date", help="Base market_date / log date to validate from (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit JSON instead of human-readable text"
    )
    parser.add_argument(
        "--skip-tp-audit-report",
        action="store_true",
        help="Skip writing the compact TP audit markdown artifact on human-readable runs.",
    )
    parser.add_argument(
        "--tp-audit-report-path",
        help="Optional explicit output path for the TP audit markdown artifact.",
    )
    args = parser.parse_args()

    summary = collect_story23_summary(base_date=args.base_date)
    exit_code, critical, warnings = evaluate_story23_summary(summary)
    report_path = None
    report_error = None
    should_write_report = bool(args.tp_audit_report_path) or (
        not args.json and not args.skip_tp_audit_report
    )
    if should_write_report:
        try:
            report_path = write_tp_audit_report(
                summary,
                exit_code,
                critical,
                warnings,
                Path(args.tp_audit_report_path) if args.tp_audit_report_path else None,
            )
        except OSError as exc:
            report_error = str(exc)

    if args.json:
        payload = {
            "status": _status_label(exit_code),
            "exit_code": exit_code,
            "critical": critical,
            "warnings": warnings,
            "summary": summary,
            "tp_audit_report_path": None if report_path is None else str(report_path),
            "tp_audit_report_error": report_error,
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print_story23_report(summary, exit_code, critical, warnings)
        if report_path is not None:
            print(f"TP audit report: {report_path}")
        if report_error:
            print(f"TP audit report error: {report_error}")

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
