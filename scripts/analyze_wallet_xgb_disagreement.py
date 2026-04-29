from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from wallet_analytics.edge_lab import DEFAULT_MAX_TRADES, build_wallet_edge_payload
from wallet_analytics.service import DEFAULT_WALLET


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Review public wallet bucket disagreement vs OLS/XGB."
    )
    parser.add_argument("--wallet", default=DEFAULT_WALLET)
    parser.add_argument("--signal-source", choices=("ols", "xgb"), default="xgb")
    parser.add_argument("--max-trades", type=int, default=DEFAULT_MAX_TRADES)
    parser.add_argument("--output-dir", default="reports")
    parser.add_argument("--top", type=int, default=40)
    return parser.parse_args()


def pct(value: Any) -> str:
    return "-" if value is None else f"{float(value) * 100:.1f}%"


def money(value: Any) -> str:
    return "-" if value is None else f"${float(value):,.2f}"


def signal_label(signal: dict[str, Any] | None) -> str:
    if not signal:
        return "-"
    return f"{signal.get('bucket')} ({pct(signal.get('our_prob'))} / edge {pct(signal.get('yes_edge'))})"


def actual_label(actual: dict[str, Any] | None) -> str:
    if not actual:
        return "pending"
    units = actual.get("units") or ""
    suffix = "F" if units == "e" else "C" if units == "m" else str(units)
    return f"{actual.get('temp')} {suffix}".strip()


def bucket_list(rows: list[dict[str, Any]]) -> str:
    return ", ".join(f"{row['bucket']} ({row['count']})" for row in rows) or "-"


def table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(item) for item in row) + " |")
    return lines


def counter_table(rows: list[dict[str, Any]]) -> list[str]:
    return table(["Name", "Count"], [[row["name"], row["count"]] for row in rows])


def research_take(payload: dict[str, Any]) -> list[str]:
    summary = payload["summary"]
    verdicts = {row["name"]: row["count"] for row in payload["breakdowns"]["by_verdict"]}
    exact = summary["exact_signal_matches"]
    edge_like = verdicts.get("both", 0) + verdicts.get("best_edge", 0)
    likely_like = verdicts.get("both", 0) + verdicts.get("most_likely", 0)
    lines = []
    if exact:
        lines.append(
            f"- Exact matched buys are more edge-like ({edge_like}/{exact}, {edge_like / exact:.1%}) "
            f"than pure most-likely-like ({likely_like}/{exact}, {likely_like / exact:.1%})."
        )
    resolved = summary["trader_resolved_trade_count"]
    if resolved < 30:
        lines.append(
            f"- INSUFFICIENT DATA - {resolved} resolved trader trades in matched signal groups, "
            "need 30+ before outcome conclusions."
        )
    else:
        lines.append(
            f"- Resolved trader win share is {pct(summary['trader_win_share'])}; "
            f"approx public-entry P&L is {money(summary['trader_resolution_pnl'])}."
        )
    lines.append(
        "- Use disagreement rows as a settlement watchlist: if they win after WU actuals land, "
        "investigate forecast-input superiority; if not, treat the edge as execution/selection."
    )
    return lines


def build_report(payload: dict[str, Any], top: int) -> str:
    summary = payload["summary"]
    scope = payload["scope"]
    groups = payload.get("groups", [])
    dates = sorted({row["market_date"] for row in groups})
    lines = [
        f"# Wallet {scope['signal_source'].upper()} Disagreement Review",
        "",
        f"- Generated: {payload['generated_at']}",
        f"- Wallet: `{payload['wallet']}`",
        f"- Signal source: `{scope['signal_source']}`",
        f"- Trade window: {dates[0] if dates else '-'} to {dates[-1] if dates else '-'}",
        "",
        "## Summary",
        "",
    ]
    lines.extend(
        table(
            ["Metric", "Value"],
            [
                ["Public trades loaded", summary["public_trades_loaded"]],
                ["Parseable highest-temp BUY YES trades", summary["parseable_buy_yes_trades"]],
                ["Signal groups", summary["signal_groups"]],
                ["Matched signal groups", summary["matched_signal_groups"]],
                ["Trades with signal group", summary["trades_with_signal_group"]],
                ["Exact signal matches", summary["exact_signal_matches"]],
                ["Exact match share", pct(summary["exact_match_share"])],
                ["Aligned exact share", pct(summary["aligned_exact_share"])],
                ["Diverging signal groups", summary["diverging_signal_groups"]],
                ["Resolved signal groups", summary["resolved_signal_groups"]],
                ["Pending signal groups", summary["pending_signal_groups"]],
                ["Resolved trader trades", summary["trader_resolved_trade_count"]],
                ["Trader win share", pct(summary["trader_win_share"])],
                ["Approx public-entry P&L", money(summary["trader_resolution_pnl"])],
            ],
        )
    )
    lines.extend(["", "## Verdict Breakdown", ""])
    lines.extend(counter_table(payload["breakdowns"]["by_verdict"]))
    lines.extend(["", "## Cluster Breakdown", ""])
    lines.extend(counter_table(payload["breakdowns"]["by_cluster_alignment"]))
    lines.extend(["", "## Research Take", ""])
    lines.extend(research_take(payload))
    lines.extend(["", "## Disagreement Queue", ""])
    lines.extend(
        table(
            [
                "City",
                "Date",
                "Lead",
                "Trades",
                "Trader Buckets",
                "Cluster",
                "Most Likely",
                "Best YES Edge",
                "Actual",
                "Trader Win",
            ],
            [
                [
                    row["city"],
                    row["market_date"],
                    row["lead_label"],
                    row["trade_count"],
                    bucket_list(row["trader_buckets"][:5]),
                    row["cluster_alignment"],
                    signal_label(row["most_likely"]),
                    signal_label(row["best_yes_edge"]),
                    actual_label(row["actual"]),
                    pct(row["trader_win_share"]),
                ]
                for row in payload.get("disagreement_cases", [])[:top]
            ],
        )
    )
    if payload.get("notes"):
        lines.extend(["", "## Notes", ""])
        lines.extend(f"- {note}" for note in payload["notes"])
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    args = parse_args()
    payload = build_wallet_edge_payload(
        wallet=args.wallet,
        signal_source=args.signal_source,
        max_trades=args.max_trades,
    )
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    output_path = output_dir / f"wallet_{args.signal_source}_disagreement_review_{stamp}.md"
    output_path.write_text(build_report(payload, args.top), encoding="utf-8")
    print(output_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
