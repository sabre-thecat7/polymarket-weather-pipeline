"""Story 17 targeted dry-run replay.

Runs a deterministic carried INTL NO morning scenario through the real
SignalEngine paths:
1) Morning carried-position re-evaluation on forecast updates.
2) Add-block enforcement during regular signal generation.

This script is read/write only against a temporary SQLite DB and in-memory
Redis stub. It does not touch live Redis or production DB tiers.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config as app_config  # noqa: E402
from models.signals import _short_label  # noqa: E402
from v2 import config as v2cfg  # noqa: E402
from v2.signal_engine import SignalEngine  # noqa: E402


@dataclass
class ReplayRow:
    city: str
    target_date: str
    carried_positions: int
    flagged_positions: int
    blocked_adds: int
    signal_rows: int
    status: str
    divergence_c: float | None
    blocked_keys: str
    budget_cap: int
    no_edge: int
    guardrail_divergence_block: int
    forecast_miss: int
    market_miss: int
    pass_replay: bool
    error: str


@dataclass
class ReplayResult:
    rows: list[ReplayRow]
    elapsed_seconds: float


class InMemoryRedis:
    def __init__(self) -> None:
        self.data: dict[str, dict[str, str]] = {}

    async def hgetall(self, key: str) -> dict:
        payload = self.data.get(key, {})
        return dict(payload)

    async def hset(self, key: str, mapping: dict[str, str]) -> int:
        slot = self.data.setdefault(key, {})
        for k, v in mapping.items():
            slot[str(k)] = str(v)
        return len(mapping)


def _scope_cities(scope: str) -> list[str]:
    if scope == "intl":
        return [
            city
            for city, cfg in app_config.CITIES.items()
            if cfg.get("temperature_unit") == "celsius"
        ]
    if scope == "us":
        return [
            city
            for city, cfg in app_config.CITIES.items()
            if cfg.get("temperature_unit") != "celsius"
        ]
    return list(app_config.CITIES.keys())


def _make_model_server(bucket_label: str):
    server = MagicMock()
    server.is_loaded.return_value = True
    server.xgb_loaded.return_value = False
    server.registry = MagicMock()
    server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
    server.registry.get_shadows.return_value = []
    server.isotonic_sample_count.return_value = 120
    server.sigma_multiplier_for.return_value = 1.0

    def _predict(_city, _forecasts, _target_date, _lead_hours, **kwargs):
        # Morning re-eval call has no buckets argument: force divergence breach.
        if kwargs.get("buckets") is None:
            return {
                "posterior_mean": 24.0,
                "posterior_std": 2.0,
                "bucket_probs": {},
            }
        # Regular signal generation call: keep divergence below Story 14 block,
        # so Story 17 add-block is the active blocker.
        return {
            "posterior_mean": 28.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.21},
        }

    server.predict.side_effect = _predict
    return server


def _setup_db(
    db_path: str, city: str, target_date: str, carried_created_utc: str, bucket_short: str
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS v2_orders (
                id INTEGER PRIMARY KEY,
                signal_id INTEGER,
                signal_source TEXT,
                created_at TEXT,
                city TEXT,
                market_date TEXT,
                bucket TEXT,
                side TEXT,
                status TEXT,
                size_usd REAL,
                lead_hours INTEGER,
                mode TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS v2_positions (
                id INTEGER PRIMARY KEY,
                order_id INTEGER,
                city TEXT,
                market_date TEXT,
                bucket TEXT,
                side TEXT,
                status TEXT,
                mode TEXT,
                created_at TEXT
            )"""
        )

        conn.execute(
            """INSERT INTO v2_signals
               (id, ts, city, market_date, lead_hours, bucket, side, signal_source, variant)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                1,
                datetime.now(timezone.utc).isoformat(),
                city,
                target_date,
                24,
                bucket_short,
                "NO",
                "ols",
                "ols_base",
            ),
        )
        conn.execute(
            """INSERT INTO v2_orders
               (id, signal_id, signal_source, created_at, city, market_date, bucket, side,
                status, size_usd, lead_hours, mode)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                1,
                1,
                "ols",
                carried_created_utc,
                city,
                target_date,
                bucket_short,
                "NO",
                "filled",
                0.0,
                24,
                v2cfg.V2_TRADE_MODE,
            ),
        )
        conn.execute(
            """INSERT INTO v2_positions
               (id, order_id, city, market_date, bucket, side, status, mode, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                1,
                1,
                city,
                target_date,
                bucket_short,
                "NO",
                "open",
                v2cfg.V2_TRADE_MODE,
                carried_created_utc,
            ),
        )
        conn.commit()
    finally:
        conn.close()


async def _run_city_replay(city: str) -> ReplayRow:
    city_cfg = app_config.CITIES.get(city)
    if not city_cfg:
        return ReplayRow(
            city,
            "",
            0,
            0,
            0,
            0,
            "error",
            None,
            "",
            0,
            0,
            0,
            0,
            0,
            False,
            "city_missing",
        )

    if city_cfg.get("temperature_unit") != "celsius":
        return ReplayRow(
            city,
            "",
            0,
            0,
            0,
            0,
            "skipped_non_intl",
            None,
            "",
            0,
            0,
            0,
            0,
            0,
            False,
            "not_celsius",
        )

    tz = ZoneInfo(city_cfg["tz"])
    local_now_real = datetime.now(tz)
    local_date = local_now_real.date()
    now_local = datetime.combine(local_date, time(9, 0), tz)
    target_date = (local_date + timedelta(days=1)).isoformat()

    # Carried means order was placed on a prior local day.
    carried_local_dt = datetime.combine(local_date - timedelta(days=1), time(10, 0), tz)
    carried_created_utc = carried_local_dt.astimezone(timezone.utc).isoformat()

    bucket_label = "Will the high be between 30-31\u00b0C on March 12?"
    bucket_short = _short_label(bucket_label)

    model_names = city_cfg.get("nwp_models") or []
    if len(model_names) < v2cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS:
        model_names = [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "metno_seamless",
        ]

    redis = InMemoryRedis()
    forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=target_date)
    redis.data[forecast_key] = {name: f"{30.0 + i * 0.1:.2f}" for i, name in enumerate(model_names)}
    redis.data[forecast_key]["ts"] = datetime.now(timezone.utc).isoformat()

    market_key = v2cfg.KEY_MARKET.format(city=city, date=target_date)
    redis.data[market_key] = {bucket_label: "0.60"}

    server = _make_model_server(bucket_label)

    with tempfile.NamedTemporaryFile(suffix=".db") as f:
        with patch(
            "v2.signal_engine.get_conn",
            side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
        ):
            engine = SignalEngine(server, redis)
            _setup_db(f.name, city, target_date, carried_created_utc, bucket_short)

            with (
                patch("v2.bankroll.effective_bankroll", return_value=10000.0),
                patch("v2.bankroll.drawdown_multiplier", return_value=1.0),
                patch("scripts.auto_tier.get_allocation", return_value=0.20),
                patch("v2.signal_engine.config.LIVE_AVOID_HOURS_ET", set()),
            ):
                await engine._re_evaluate_carried_intl_positions_morning(
                    city,
                    target_date,
                    now_local,
                    now_local.astimezone(timezone.utc).timestamp(),
                )
                await engine._generate_signals(city, target_date, "story17_replay")

            morning_key = v2cfg.KEY_MORNING_REEVAL.format(city=city, date=target_date)
            status_payload = redis.data.get(morning_key, {})
            status = status_payload.get("status", "")
            flagged_positions = int(status_payload.get("flagged_positions", "0") or 0)
            carried_positions = int(status_payload.get("carried_positions", "0") or 0)
            divergence_raw = status_payload.get("divergence_c", "")
            divergence_c = float(divergence_raw) if divergence_raw else None
            blocked_keys_json = status_payload.get("blocked_keys_json", "[]")

            conn = sqlite3.connect(f.name)
            try:
                signal_rows = conn.execute(
                    "SELECT COUNT(*) FROM v2_signals WHERE trigger_event = 'story17_replay'"
                ).fetchone()[0]
            finally:
                conn.close()

            blocked_adds = int(engine._cycle_metrics.get("morning_reval_blocked_adds", 0))

    budget_cap = int(engine._cycle_metrics.get("budget_cap", 0))
    no_edge = int(engine._cycle_metrics.get("no_edge", 0))
    guardrail_divergence_block = int(engine._cycle_metrics.get("guardrail_divergence_block", 0))
    forecast_miss = int(engine._cycle_metrics.get("forecast_miss", 0))
    market_miss = int(engine._cycle_metrics.get("market_miss", 0))

    pass_replay = (
        status == "flagged"
        and flagged_positions >= 1
        and carried_positions >= 1
        and blocked_adds >= 1
        and signal_rows == 0
    )

    return ReplayRow(
        city=city,
        target_date=target_date,
        carried_positions=carried_positions,
        flagged_positions=flagged_positions,
        blocked_adds=blocked_adds,
        signal_rows=signal_rows,
        status=status,
        divergence_c=divergence_c,
        blocked_keys=blocked_keys_json,
        budget_cap=budget_cap,
        no_edge=no_edge,
        guardrail_divergence_block=guardrail_divergence_block,
        forecast_miss=forecast_miss,
        market_miss=market_miss,
        pass_replay=pass_replay,
        error="",
    )


async def run_replay(cities: list[str]) -> ReplayResult:
    started = datetime.now(timezone.utc)
    rows: list[ReplayRow] = []
    for city in cities:
        try:
            row = await _run_city_replay(city)
        except Exception as exc:
            row = ReplayRow(
                city,
                "",
                0,
                0,
                0,
                0,
                "error",
                None,
                "",
                0,
                0,
                0,
                0,
                0,
                False,
                str(exc),
            )
        rows.append(row)
        verdict = "PASS" if row.pass_replay else "FAIL"
        print(
            f"{verdict:4s} {city:<14} status={row.status or '-'} "
            f"carried={row.carried_positions} flagged={row.flagged_positions} "
            f"blocked_adds={row.blocked_adds} signals={row.signal_rows} "
            f"budget_cap={row.budget_cap} no_edge={row.no_edge} "
            f"guard_div_block={row.guardrail_divergence_block} "
            f"forecast_miss={row.forecast_miss} market_miss={row.market_miss}"
        )

    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    return ReplayResult(rows=rows, elapsed_seconds=elapsed)


def write_reports(result: ReplayResult, scope: str, report_prefix: str) -> tuple[Path, Path]:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base = Path("reports") / f"{report_prefix}_{scope}_{ts}"
    csv_path = base.with_suffix(".csv")
    md_path = base.with_suffix(".md")

    fields = [
        "city",
        "target_date",
        "status",
        "carried_positions",
        "flagged_positions",
        "blocked_adds",
        "signal_rows",
        "divergence_c",
        "blocked_keys",
        "budget_cap",
        "no_edge",
        "guardrail_divergence_block",
        "forecast_miss",
        "market_miss",
        "pass_replay",
        "error",
    ]

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in result.rows:
            writer.writerow(
                {
                    "city": row.city,
                    "target_date": row.target_date,
                    "status": row.status,
                    "carried_positions": row.carried_positions,
                    "flagged_positions": row.flagged_positions,
                    "blocked_adds": row.blocked_adds,
                    "signal_rows": row.signal_rows,
                    "divergence_c": "" if row.divergence_c is None else f"{row.divergence_c:.4f}",
                    "blocked_keys": row.blocked_keys,
                    "budget_cap": row.budget_cap,
                    "no_edge": row.no_edge,
                    "guardrail_divergence_block": row.guardrail_divergence_block,
                    "forecast_miss": row.forecast_miss,
                    "market_miss": row.market_miss,
                    "pass_replay": row.pass_replay,
                    "error": row.error,
                }
            )

    total = len(result.rows)
    passed = sum(1 for row in result.rows if row.pass_replay)
    failed = total - passed

    with md_path.open("w", encoding="utf-8") as f:
        f.write("# Story 17 Morning Carried Replay\n\n")
        f.write(f"- Timestamp (UTC): {datetime.now(timezone.utc).isoformat()}\n")
        f.write(f"- Scope: {scope}\n")
        f.write(f"- Cities evaluated: {total}\n")
        f.write(f"- Replay pass: {passed}\n")
        f.write(f"- Replay fail: {failed}\n")
        f.write(f"- Elapsed seconds: {result.elapsed_seconds:.2f}\n")

        f.write("\n## Replay criteria\n")
        f.write("- Morning status must be `flagged` with at least one carried position\n")
        f.write("- Add-block metric must increment (`morning_reval_blocked_adds >= 1`)\n")
        f.write("- No `story17_replay` signal rows should be logged for blocked combos\n")

        f.write("\n## Failed rows\n")
        fail_rows = [row for row in result.rows if not row.pass_replay]
        if not fail_rows:
            f.write("- none\n")
        else:
            for row in fail_rows:
                f.write(
                    "- "
                    f"{row.city}: status={row.status}, carried={row.carried_positions}, "
                    f"flagged={row.flagged_positions}, blocked_adds={row.blocked_adds}, "
                    f"signals={row.signal_rows}, budget_cap={row.budget_cap}, "
                    f"no_edge={row.no_edge}, guard_div_block={row.guardrail_divergence_block}, "
                    f"forecast_miss={row.forecast_miss}, market_miss={row.market_miss}, "
                    f"error={row.error or '-'}\n"
                )

    return csv_path, md_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Story 17 morning carried replay")
    parser.add_argument(
        "--scope",
        choices=["intl", "us", "all"],
        default="intl",
        help="City scope (default: intl)",
    )
    parser.add_argument(
        "--city",
        action="append",
        default=[],
        help="Optional city override; can be used multiple times",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional city count limit after filtering",
    )
    parser.add_argument(
        "--report-prefix",
        default="story17_morning_replay",
        help="Output report prefix",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.city:
        unknown = [city for city in args.city if city not in app_config.CITIES]
        if unknown:
            print(f"ERROR: unknown cities: {', '.join(unknown)}")
            return 2
        cities = args.city
    else:
        cities = _scope_cities(args.scope)

    if args.limit > 0:
        cities = cities[: args.limit]

    if args.scope == "intl":
        cities = [
            city
            for city in cities
            if app_config.CITIES.get(city, {}).get("temperature_unit") == "celsius"
        ]

    if not cities:
        print("ERROR: no cities selected")
        return 2

    print(f"Running Story 17 replay on {len(cities)} cities (scope={args.scope})")
    result = asyncio.run(run_replay(cities))
    csv_path, md_path = write_reports(result, args.scope, args.report_prefix)

    passed = sum(1 for row in result.rows if row.pass_replay)
    failed = len(result.rows) - passed

    print("\n=== SUMMARY ===")
    print(f"Cities: {len(result.rows)}")
    print(f"Replay pass: {passed}")
    print(f"Replay fail: {failed}")
    print(f"Elapsed seconds: {result.elapsed_seconds:.2f}")
    print(f"CSV: {csv_path}")
    print(f"MD: {md_path}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
