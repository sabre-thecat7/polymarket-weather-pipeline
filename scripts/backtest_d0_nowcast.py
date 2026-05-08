from __future__ import annotations

import argparse
import json
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from db_router import DB_PATHS
from wallet_analytics.d0_nowcast import BucketBounds, CandidateScore, settlement_result
from wallet_analytics.d0_replay import connect_readonly_sqlite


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
    return parser.parse_args(argv)


def _smoke_readonly(path: Path) -> None:
    with closing(connect_readonly_sqlite(path)) as conn:
        conn.execute("SELECT 1").fetchone()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    _smoke_readonly(Path(args.wallet_db_path))
    _smoke_readonly(Path(args.weather_db_path))
    _smoke_readonly(Path(args.market_db_path))

    results: list[dict[str, Any]] = []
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
