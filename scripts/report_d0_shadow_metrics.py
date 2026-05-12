from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import DB_PATHS  # noqa: E402
from wallet_analytics.d0_shadow_store import (  # noqa: E402
    compute_d0_shadow_settled_performance,
    compute_d0_shadow_summary,
    d0_shadow_tables_exist,
)


def _connect(path: Path) -> sqlite3.Connection:
    db_path = path.expanduser()
    if not db_path.exists():
        raise FileNotFoundError(f"D0 shadow metrics DB not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _zero_summary(hours: int) -> dict[str, Any]:
    return {
        "hours": hours,
        "candidate_count": 0,
        "paper_filled_count": 0,
        "no_fill_count": 0,
        "paper_fill_rate": 0.0,
        "status_counts": {},
        "reason_counts": {},
        "no_fill_reason_counts": {},
        "city_counts": {},
        "stale_source_count": 0,
        "source_age_p95_min": None,
        "city_count": 0,
        "settled_count": 0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "net_pnl": 0.0,
        "pf": None,
    }


def _zero_settled() -> dict[str, Any]:
    return {
        "window": "latest_20_candidates_or_10_active_market_days",
        "min_candidates": 20,
        "required_active_market_days": 10,
        "settled_count": 0,
        "active_market_day_count": 0,
        "sample_complete": False,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "net_pnl": 0.0,
        "pf": None,
    }


def _table(title: str, rows: list[tuple[str, Any]]) -> str:
    lines = [f"## {title}", "", "| Metric | Value |", "|---|---:|"]
    lines.extend(f"| {_markdown_cell(name)} | {_markdown_cell(value)} |" for name, value in rows)
    return "\n".join(lines)


def _markdown_cell(value: Any) -> str:
    return str(value).replace("|", r"\|").replace("\n", " ")


def _count_sort_value(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _counts_table(title: str, key_name: str, counts: dict[str, Any]) -> str:
    lines = [f"## {title}", "", f"| {key_name} | Count |", "|---|---:|"]
    for key, count in sorted(
        counts.items(),
        key=lambda item: (-_count_sort_value(item[1]), str(item[0])),
    ):
        lines.append(f"| {_markdown_cell(key)} | {_markdown_cell(count)} |")
    return "\n".join(lines)


def build_markdown(summary: dict[str, Any], settled: dict[str, Any], *, hours: int) -> str:
    generated_at = datetime.now(timezone.utc).isoformat()
    sections = [
        "# D0 Running Max Shadow Metrics",
        "",
        f"Generated at: `{generated_at}`",
        f"Lookback: `{hours}h`",
        "",
        _table(
            "Core KPIs",
            [
                ("Candidates", summary["candidate_count"]),
                ("Paper fills", summary["paper_filled_count"]),
                ("No-fills", summary.get("no_fill_count", 0)),
                ("Fill rate", f"{summary.get('paper_fill_rate', 0.0):.2%}"),
                ("Cities", summary["city_count"]),
                ("Source age p95 min", summary["source_age_p95_min"]),
                ("Stale source candidates", summary["stale_source_count"]),
            ],
        ),
        "",
        _table(
            "Settled Performance",
            [
                ("Sample complete", settled["sample_complete"]),
                ("Settled count", settled["settled_count"]),
                ("Active market days", settled["active_market_day_count"]),
                ("PF", settled["pf"]),
                ("Net PnL", settled["net_pnl"]),
                ("Gross profit", settled["gross_profit"]),
                ("Gross loss", settled["gross_loss"]),
            ],
        ),
        "",
        _counts_table("Status Counts", "Status", summary.get("status_counts", {})),
        "",
        _counts_table("Reason Counts", "Reason", summary.get("reason_counts", {})),
        "",
        _counts_table(
            "No-Fill Reason Counts",
            "Reason",
            summary.get("no_fill_reason_counts", {}),
        ),
        "",
        _counts_table("City Counts", "City", summary.get("city_counts", {})),
        "",
    ]
    return "\n".join(str(section) for section in sections)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report D0 running max shadow metrics.")
    parser.add_argument("--trading-db-path", default=DB_PATHS["trading"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--output", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    trading_db_path = Path(args.trading_db_path)
    with closing(_connect(trading_db_path)) as conn:
        if d0_shadow_tables_exist(conn):
            summary = compute_d0_shadow_summary(conn, hours=args.hours)
            settled = compute_d0_shadow_settled_performance(conn)
        else:
            summary = _zero_summary(args.hours)
            settled = _zero_settled()

    if args.as_json:
        payload = {"hours": args.hours, "summary": summary, "settled": settled}
        text = json.dumps(payload, indent=2, sort_keys=True)
    else:
        text = build_markdown(summary, settled, hours=args.hours)

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
