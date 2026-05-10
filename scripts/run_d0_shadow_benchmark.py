from __future__ import annotations

import argparse
import math
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config import CITIES
from db_router import DB_PATHS
from wallet_analytics.d0_nowcast import CandidateScore, parse_bucket_bounds, score_candidate
from wallet_analytics.d0_replay import (
    _short_bucket,
    connect_readonly_sqlite,
    load_running_max_at,
)
from wallet_analytics.d0_shadow_store import (
    ensure_d0_shadow_schema,
    record_d0_shadow_run,
    upsert_d0_shadow_candidates,
)

STRATEGY_VERSION = "d0_shadow_v1"


def paper_status_for_score(score: CandidateScore) -> tuple[str, str]:
    if score.candidate_class == "out_of_scope":
        return "no_fill_out_of_scope", "candidate_class_out_of_scope"
    if score.source_confidence == "downgraded":
        if score.observed_max_age_min > 75:
            return "no_fill_stale_source", "source_age_gt_75m"
        return "no_fill_source_downgraded", "source_confidence_downgraded"
    if score.tail_loss_flag:
        return "no_fill_tail_loss", "tail_loss_flag"
    if score.price_band in {"95-98c", "98-99c", "99c+"}:
        return "no_fill_late_price", f"price_band_{score.price_band}"
    return "paper_filled", "crossed_snapshot_ask"


def build_shadow_candidate_row(
    score: CandidateScore,
    *,
    quote_fetch_ts: str,
    paper_shares: float,
) -> dict[str, Any]:
    paper_status, paper_reason = paper_status_for_score(score)
    fill_price = score.entry_price if paper_status == "paper_filled" else None
    fill_shares = paper_shares if paper_status == "paper_filled" else None
    notional = (
        round(score.entry_price * paper_shares, 10) if paper_status == "paper_filled" else None
    )
    row = asdict(score)
    row.update(
        {
            "candidate_key": (
                f"{score.city}|{score.market_date}|{score.bucket}|{score.side}|{score.replay_ts}"
            ),
            "quote_fetch_ts": quote_fetch_ts,
            "tail_loss_flag": 1 if score.tail_loss_flag else 0,
            "paper_status": paper_status,
            "paper_fill_price": fill_price,
            "paper_fill_shares": fill_shares,
            "paper_notional": notional,
            "paper_fill_reason": paper_reason,
        }
    )
    return row


def _connect_trading(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _city_market_date(city: str, as_of_utc: datetime) -> str:
    cfg = CITIES[city]
    tz = ZoneInfo(cfg.get("timezone") or cfg["tz"])
    return as_of_utc.astimezone(tz).date().isoformat()


def _parse_utc(value: str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _candidate_rows_for_city(
    *,
    weather_db_path: Path,
    market_db_path: Path,
    city: str,
    market_date: str,
    as_of_ts: str,
    paper_shares: float,
) -> list[dict[str, Any]]:
    rows = []
    emitted_buckets: set[tuple[str, float, float]] = set()
    observed_cache: dict[str, Any] = {}
    with (
        closing(connect_readonly_sqlite(weather_db_path)) as weather_conn,
        closing(connect_readonly_sqlite(market_db_path)) as market_conn,
    ):
        snapshots = market_conn.execute(
            """
            SELECT fetch_ts, bucket_label, yes_price, no_price
            FROM market_snapshots
            WHERE city = ?
              AND market_date = ?
              AND yes_price IS NOT NULL
              AND fetch_ts <= ?
            ORDER BY fetch_ts DESC
            """,
            [city, market_date, as_of_ts],
        ).fetchall()

        for snap in snapshots:
            bucket = str(snap["bucket_label"])
            replay_ts = str(snap["fetch_ts"])
            if _parse_utc(replay_ts) > _parse_utc(as_of_ts):
                continue
            short_bucket = _short_bucket(bucket)
            try:
                bounds = parse_bucket_bounds(short_bucket, city=city)
            except ValueError:
                continue
            bucket_key = (bounds.shape, bounds.lo, bounds.hi)
            if bucket_key in emitted_buckets:
                continue

            if replay_ts not in observed_cache:
                observed_cache[replay_ts] = load_running_max_at(
                    weather_conn,
                    city=city,
                    market_date=market_date,
                    as_of_ts=replay_ts,
                )
            observed = observed_cache[replay_ts]
            if observed is None:
                continue
            yes_price = float(snap["yes_price"])
            no_price = (
                float(snap["no_price"])
                if snap["no_price"] is not None
                else round(1.0 - yes_price, 10)
            )
            for side in ("YES", "NO"):
                entry_price = yes_price if side == "YES" else no_price
                if not math.isfinite(entry_price) or entry_price <= 0:
                    continue
                score = score_candidate(
                    city=city,
                    market_date=market_date,
                    bucket=short_bucket,
                    side=side,
                    bounds=bounds,
                    observed_running_max=observed.observed_running_max,
                    observed_max_source=observed.observed_max_source or "",
                    observed_max_age_min=observed.observed_max_age_min,
                    remaining_cross_prob=0.0,
                    entry_price=entry_price,
                    replay_ts=replay_ts,
                    wallet_participation="absent",
                )
                if score.candidate_class == "out_of_scope":
                    continue
                rows.append(
                    build_shadow_candidate_row(
                        score,
                        quote_fetch_ts=replay_ts,
                        paper_shares=paper_shares,
                    )
                )
            emitted_buckets.add(bucket_key)
    return rows


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run D-0 shadow/paper benchmark.")
    parser.add_argument("--weather-db-path", default=DB_PATHS["weather"])
    parser.add_argument("--market-db-path", default=DB_PATHS["market"])
    parser.add_argument("--trading-db-path", default=DB_PATHS["trading"])
    parser.add_argument("--city", default=None)
    parser.add_argument("--market-date", default=None)
    parser.add_argument("--as-of-ts", default=None)
    parser.add_argument("--paper-shares", type=float, default=100.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    weather_db_path = Path(args.weather_db_path)
    market_db_path = Path(args.market_db_path)
    trading_db_path = Path(args.trading_db_path)
    as_of_utc = _parse_utc(args.as_of_ts)
    cities = [args.city] if args.city else sorted(CITIES)

    all_candidates: list[dict[str, Any]] = []
    for city in cities:
        market_date = args.market_date or _city_market_date(city, as_of_utc)
        all_candidates.extend(
            _candidate_rows_for_city(
                weather_db_path=weather_db_path,
                market_db_path=market_db_path,
                city=city,
                market_date=market_date,
                as_of_ts=as_of_utc.isoformat(),
                paper_shares=args.paper_shares,
            )
        )

    run_id = f"d0-shadow-{as_of_utc.strftime('%Y%m%dT%H%M%SZ')}"
    with closing(_connect_trading(trading_db_path)) as trading_conn:
        ensure_d0_shadow_schema(trading_conn)
        record_d0_shadow_run(
            trading_conn,
            run_id=run_id,
            run_ts=as_of_utc.isoformat(),
            mode="paper_dry",
            strategy_version=STRATEGY_VERSION,
            city_count=len(cities),
            candidate_count=len(all_candidates),
        )
        inserted = upsert_d0_shadow_candidates(
            trading_conn,
            run_id=run_id,
            candidates=all_candidates,
        )

    print(f"run_id={run_id} candidates={len(all_candidates)} inserted={inserted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
