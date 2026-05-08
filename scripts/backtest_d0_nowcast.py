from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from db_router import DB_PATHS
from scripts.build_wallet_intelligence_report import load_trade_rows
from wallet_analytics.d0_nowcast import (
    BucketBounds,
    CandidateScore,
    parse_bucket_bounds,
    score_candidate,
    settlement_result,
)
from wallet_analytics.d0_replay import (
    _short_bucket,
    connect_readonly_sqlite,
    load_market_quote_at,
    load_running_max_at,
    load_wu_final_max,
)


def scored_trade_result(
    score: CandidateScore,
    *,
    bounds: BucketBounds,
    final_max: float,
    shares: float,
) -> dict[str, Any]:
    settlement = settlement_result(
        entry_price=score.entry_price,
        shares=shares,
        side=score.side,
        bounds=bounds,
        final_max=final_max,
    )

    return {
        **asdict(score),
        "shares": shares,
        "cost": round(shares * score.entry_price, 2),
        "final_max": final_max,
        "win": settlement.win,
        "gross_profit": settlement.gross_profit,
        "gross_loss": settlement.gross_loss,
        "net_pnl": settlement.net_pnl,
    }


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    gross_profit = round(sum(row.get("gross_profit", 0.0) for row in rows), 2)
    gross_loss = round(sum(row.get("gross_loss", 0.0) for row in rows), 2)
    net_pnl = round(sum(row.get("net_pnl", 0.0) for row in rows), 2)
    cost = round(sum(row.get("cost", 0.0) for row in rows), 2)
    market_yields = [row["market_yield"] for row in rows if row.get("market_yield") is not None]

    return {
        "trades": len(rows),
        "wins": sum(1 for row in rows if row.get("win") is True),
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "net_pnl": net_pnl,
        "cost": cost,
        "pf": round(gross_profit / gross_loss, 4) if gross_loss else None,
        "roi": round(net_pnl / cost, 4) if cost else 0.0,
        "avg_yield": (round(sum(market_yields) / len(market_yields), 4) if market_yields else 0.0),
        "max_loss": max((row.get("gross_loss", 0.0) for row in rows), default=0.0),
    }


def aggregate_results(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_variant: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_variant[row.get("strategy_variant", "unknown")].append(row)

    return {
        "overall": _summary(rows),
        "by_strategy_variant": [
            {"strategy_variant": variant, **_summary(variant_rows)}
            for variant, variant_rows in sorted(by_variant.items())
        ],
    }


def _required_text(row: dict[str, Any], key: str) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_float_or_none(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def run_wallet_benchmark_replay(
    wallet_db_path: str | Path,
    weather_db_path: str | Path,
    market_db_path: str | Path,
    *,
    lookback_days: int,
) -> list[dict[str, Any]]:
    trade_rows, _metadata = load_trade_rows(Path(wallet_db_path), lookback_days=lookback_days)
    results: list[dict[str, Any]] = []

    with (
        closing(connect_readonly_sqlite(Path(weather_db_path))) as weather_conn,
        closing(connect_readonly_sqlite(Path(market_db_path))) as market_conn,
    ):
        for row in trade_rows:
            if row.get("wallet_label") != "wallet_594e" or row.get("lead_label") != "D-0":
                continue

            try:
                city = _required_text(row, "city")
                market_date = _required_text(row, "market_date")
                bucket = _required_text(row, "bucket")
                side = _required_text(row, "side")
                replay_ts = _required_text(row, "time")
                if not all((city, market_date, bucket, side, replay_ts)):
                    continue

                notional = _to_float_or_none(row.get("notional"))
                if notional is None:
                    continue

                bounds = parse_bucket_bounds(bucket, city=city)

                observed = load_running_max_at(
                    weather_conn,
                    city=city,
                    market_date=market_date,
                    as_of_ts=replay_ts,
                )
                quote = load_market_quote_at(
                    market_conn,
                    city=city,
                    market_date=market_date,
                    bucket=bucket,
                    side=side,
                    as_of_ts=replay_ts,
                )
                final_max = load_wu_final_max(
                    weather_conn,
                    city=city,
                    market_date=market_date,
                )
                if observed is None or quote is None or final_max is None:
                    continue

                score = score_candidate(
                    city=city,
                    market_date=market_date,
                    bucket=bucket,
                    side=side,
                    bounds=bounds,
                    observed_running_max=observed.observed_running_max,
                    observed_max_source=observed.observed_max_source or "",
                    observed_max_age_min=observed.observed_max_age_min,
                    remaining_cross_prob=0.0,
                    entry_price=quote.entry_price,
                    replay_ts=replay_ts,
                    wallet_participation="concurrent",
                )
                if quote.entry_price <= 0:
                    continue
                shares = notional / quote.entry_price
                results.append(
                    scored_trade_result(score, bounds=bounds, final_max=final_max, shares=shares)
                )
            except (KeyError, ValueError, TypeError):
                continue

    return results


def generate_weather_first_candidates(
    weather_db_path: str | Path,
    market_db_path: str | Path,
    *,
    city: str,
    market_date: str,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    emitted: set[tuple[str, float, float, str]] = set()

    with (
        closing(connect_readonly_sqlite(Path(weather_db_path))) as weather_conn,
        closing(connect_readonly_sqlite(Path(market_db_path))) as market_conn,
    ):
        snapshots = market_conn.execute(
            """
            SELECT fetch_ts, bucket_label, yes_price, no_price
            FROM market_snapshots
            WHERE city = ? AND market_date = ? AND yes_price IS NOT NULL
            ORDER BY fetch_ts
            """,
            [city, market_date],
        ).fetchall()

        for snap in snapshots:
            bucket = str(snap["bucket_label"])
            replay_ts = str(snap["fetch_ts"])
            for side in ("YES", "NO"):
                try:
                    bounds = parse_bucket_bounds(_short_bucket(bucket), city=city)
                except ValueError:
                    continue

                candidate_key = (bounds.shape, bounds.lo, bounds.hi, side)
                if candidate_key in emitted:
                    continue

                observed = load_running_max_at(
                    weather_conn,
                    city=city,
                    market_date=market_date,
                    as_of_ts=replay_ts,
                )
                quote = load_market_quote_at(
                    market_conn,
                    city=city,
                    market_date=market_date,
                    bucket=bucket,
                    side=side,
                    as_of_ts=replay_ts,
                )
                final_max = load_wu_final_max(
                    weather_conn,
                    city=city,
                    market_date=market_date,
                )
                if observed is None or quote is None or final_max is None:
                    continue
                if not math.isfinite(quote.entry_price) or quote.entry_price <= 0:
                    continue

                score = score_candidate(
                    city=city,
                    market_date=market_date,
                    bucket=bucket,
                    side=side,
                    bounds=bounds,
                    observed_running_max=observed.observed_running_max,
                    observed_max_source=observed.observed_max_source or "",
                    observed_max_age_min=observed.observed_max_age_min,
                    remaining_cross_prob=0.0,
                    entry_price=quote.entry_price,
                    replay_ts=replay_ts,
                    wallet_participation="absent",
                )
                if score.candidate_class == "out_of_scope":
                    continue

                results.append(
                    scored_trade_result(score, bounds=bounds, final_max=final_max, shares=100.0)
                )
                emitted.add(candidate_key)

    return results


def render_markdown(payload: dict[str, Any]) -> str:
    overall = payload["summary"]["overall"]
    lines = [
        "# D-0 Running-Max Nowcast Backtest",
        "",
        (
            "Overall: "
            f"{overall['trades']} trades, "
            f"PF {overall['pf']}, "
            f"ROI {overall['roi']}, "
            f"Net P&L {overall['net_pnl']}, "
            f"Avg Yield {overall['avg_yield']}, "
            f"Max Loss {overall['max_loss']}"
        ),
        "",
        "| Strategy | Trades | PF | ROI | Net P&L | Avg Yield | Max Loss |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    strategy_rows = payload["summary"]["by_strategy_variant"]
    if strategy_rows:
        for row in strategy_rows:
            lines.append(
                "| "
                f"{row['strategy_variant']} | "
                f"{row['trades']} | "
                f"{row['pf']} | "
                f"{row['roi']} | "
                f"{row['net_pnl']} | "
                f"{row['avg_yield']} | "
                f"{row['max_loss']} |"
            )
    else:
        lines.append("| _none_ | 0 |  | 0.0 | 0.0 | 0.0 | 0.0 |")

    return "\n".join(lines) + "\n"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wallet-db-path", required=True)
    parser.add_argument("--weather-db-path", default=DB_PATHS["weather"])
    parser.add_argument("--market-db-path", default=DB_PATHS["market"])
    parser.add_argument("--output-dir", default="reports")
    parser.add_argument("--city", default=None)
    parser.add_argument("--market-date", default=None)
    parser.add_argument("--include-weather-first", action="store_true")
    return parser.parse_args(argv)


def _smoke_readonly(path: Path) -> None:
    with closing(connect_readonly_sqlite(path)) as conn:
        conn.execute("SELECT 1").fetchone()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.include_weather_first and (not args.city or not args.market_date):
        raise SystemExit("--city and --market-date are required with --include-weather-first")

    _smoke_readonly(Path(args.wallet_db_path))
    _smoke_readonly(Path(args.weather_db_path))
    _smoke_readonly(Path(args.market_db_path))

    weather_first_results = []
    if args.include_weather_first:
        weather_first_results = generate_weather_first_candidates(
            args.weather_db_path,
            args.market_db_path,
            city=args.city,
            market_date=args.market_date,
        )

    results = weather_first_results + run_wallet_benchmark_replay(
        args.wallet_db_path,
        args.weather_db_path,
        args.market_db_path,
        lookback_days=30,
    )
    payload = {
        "inputs": {
            "wallet_db_path": args.wallet_db_path,
            "weather_db_path": args.weather_db_path,
            "market_db_path": args.market_db_path,
        },
        "results": results,
        "summary": aggregate_results(results),
    }

    json_path = output_dir / "d0_running_max_nowcast_backtest.json"
    md_path = output_dir / "d0_running_max_nowcast_backtest.md"
    json_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(payload), encoding="utf-8")

    print(json_path)
    print(md_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
