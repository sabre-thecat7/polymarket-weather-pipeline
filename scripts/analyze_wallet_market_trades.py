from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from wallet_analytics.intelligence import DEFAULT_INTEL_DB_PATH, PUBLIC_TRADE_PAGE_SIZE
from wallet_analytics.service import (
    DataApiWalletClient,
    WalletAnalyticsError,
    normalize_wallet,
    to_float,
)

DEFAULT_594E = "0x594edb9112f526fa6a80b8f858a6379c8a2c1c11"
STOPWORDS = {
    "be",
    "between",
    "for",
    "icon",
    "in",
    "on",
    "or",
    "temperature",
    "the",
    "will",
    "yes",
    "no",
}


def connect_readonly_db(db_path: Path) -> sqlite3.Connection:
    """Open the wallet sidecar DB read-only so trace reads cannot create files."""
    path = db_path.expanduser().resolve(strict=False)
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def parse_wallet(value: str) -> tuple[str, str]:
    if "=" in value:
        label, wallet = value.split("=", 1)
    else:
        label, wallet = "wallet", value
    return label.strip() or "wallet", normalize_wallet(wallet.strip())


def timestamp_to_iso(value: Any) -> str | None:
    try:
        seconds = float(value)
        if seconds > 10_000_000_000:
            seconds /= 1000
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def trade_notional(trade: dict[str, Any]) -> float:
    direct = to_float(trade.get("usdcSize"), default=-1.0)
    if direct >= 0:
        return direct
    return to_float(trade.get("price")) * to_float(trade.get("size"))


def normalized_text(value: str) -> str:
    # Split numeric-alpha boundaries so "50-51F" and "50-51°F" normalize compatibly.
    text = value.lower().replace("°", "")
    return " ".join(re.findall(r"[a-z]+|\d+", text))


def query_terms(query: str) -> list[str]:
    return [
        token
        for token in normalized_text(query).split()
        if len(token) > 1 and token not in STOPWORDS
    ]


def trade_haystack(trade: dict[str, Any]) -> str:
    return normalized_text(
        " ".join(
            str(trade.get(key) or "")
            for key in ("title", "question", "eventSlug", "event_slug", "outcome")
        )
    )


def matches_query(trade: dict[str, Any], query: str) -> bool:
    haystack = trade_haystack(trade)
    terms = query_terms(query)
    return bool(terms) and all(term in haystack for term in terms)


def fetch_public_trades(wallet: str, max_trades: int) -> tuple[list[dict[str, Any]], list[str]]:
    client = DataApiWalletClient()
    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    offset = 0
    while len(rows) < max_trades:
        page_size = min(PUBLIC_TRADE_PAGE_SIZE, max_trades - len(rows))
        try:
            page = client.get(
                "/trades",
                {"user": wallet, "limit": page_size, "offset": offset, "takerOnly": "false"},
            )
        except WalletAnalyticsError as exc:
            notes.append(f"Public trades stopped at offset {offset}: {exc}")
            break
        if not isinstance(page, list):
            notes.append(f"Public trades returned {type(page).__name__}; stopping")
            break
        rows.extend(item for item in page if isinstance(item, dict))
        if len(page) < page_size:
            break
        offset += page_size
    return rows, notes


def fetch_public_records(
    path: str,
    *,
    wallet: str,
    limit: int,
    extra_params: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    client = DataApiWalletClient()
    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    offset = 0
    while len(rows) < limit:
        page_size = min(500, limit - len(rows))
        params = {"user": wallet, "limit": page_size, "offset": offset}
        if extra_params:
            params.update(extra_params)
        try:
            page = client.get(path, params)
        except WalletAnalyticsError as exc:
            notes.append(f"Public {path} stopped at offset {offset}: {exc}")
            break
        if not isinstance(page, list):
            notes.append(f"Public {path} returned {type(page).__name__}; stopping")
            break
        rows.extend(item for item in page if isinstance(item, dict))
        if len(page) < page_size:
            break
        offset += page_size
    return rows, notes


def load_latest_raw_snapshot(db_path: Path, wallet: str) -> tuple[list[dict[str, Any]], list[str]]:
    with connect_readonly_db(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """
            SELECT raw_json, fetched_at, notes_json
            FROM api_snapshots
            WHERE wallet = ? AND endpoint = '/trades'
            ORDER BY snapshot_id DESC
            LIMIT 1
            """,
            (wallet,),
        ).fetchone()
    if row is None:
        return [], ["No raw /trades snapshot found; rerun with --refresh or sync first."]
    try:
        rows = json.loads(row["raw_json"])
    except json.JSONDecodeError:
        return [], ["Latest raw snapshot JSON is invalid."]
    notes = [f"Loaded raw snapshot fetched_at={row['fetched_at']}"]
    try:
        notes.extend(json.loads(row["notes_json"]))
    except json.JSONDecodeError:
        pass
    return [item for item in rows if isinstance(item, dict)], notes


def _side_outcome_key(trade: dict[str, Any]) -> tuple[str, str]:
    return (str(trade.get("side") or "").upper(), str(trade.get("outcome") or "Unknown"))


def summarize_query(trades: list[dict[str, Any]], query: str) -> dict[str, Any]:
    matches = [trade for trade in trades if matches_query(trade, query)]
    matches.sort(key=lambda trade: to_float(trade.get("timestamp")))
    by_action: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"trades": 0, "size": 0.0, "notional": 0.0, "prices": []}
    )
    timeline = []
    for trade in matches:
        action_key = _side_outcome_key(trade)
        size = to_float(trade.get("size"))
        price = to_float(trade.get("price"))
        notional = trade_notional(trade)
        by_action[action_key]["trades"] += 1
        by_action[action_key]["size"] += size
        by_action[action_key]["notional"] += notional
        by_action[action_key]["prices"].append(price)
        timeline.append(
            {
                "time": timestamp_to_iso(trade.get("timestamp")),
                "side": str(trade.get("side") or "").upper(),
                "outcome": trade.get("outcome"),
                "price": round(price, 4),
                "size": round(size, 4),
                "notional": round(notional, 2),
                "title": trade.get("title") or trade.get("question"),
                "transaction_hash": trade.get("transactionHash"),
            }
        )
    action_rows = []
    for (side, outcome), data in sorted(by_action.items()):
        prices = sorted(data.pop("prices"))
        size = data["size"]
        notional = data["notional"]
        action_rows.append(
            {
                "side": side,
                "outcome": outcome,
                "trades": data["trades"],
                "size": round(size, 4),
                "notional": round(notional, 2),
                "cost_weighted_price": round(notional / size, 4) if size else None,
                "first_price": round(prices[0], 4) if prices else None,
                "last_price": round(prices[-1], 4) if prices else None,
            }
        )
    return {
        "query": query,
        "matched_trades": len(matches),
        "first_trade_time": timeline[0]["time"] if timeline else None,
        "last_trade_time": timeline[-1]["time"] if timeline else None,
        "by_action": action_rows,
        "timeline": timeline,
    }


def summarize_positions(positions: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    matches = [position for position in positions if matches_query(position, query)]
    out = []
    for position in matches:
        out.append(
            {
                "title": position.get("title") or position.get("question"),
                "slug": position.get("slug"),
                "outcome": position.get("outcome"),
                "size": round(to_float(position.get("size")), 4),
                "avg_price": round(to_float(position.get("avgPrice")), 4),
                "current_price": round(to_float(position.get("curPrice")), 4),
                "initial_value": round(to_float(position.get("initialValue")), 4),
                "current_value": round(to_float(position.get("currentValue")), 4),
                "cash_pnl": round(to_float(position.get("cashPnl")), 4),
                "realized_pnl": round(to_float(position.get("realizedPnl")), 4),
                "end_date": position.get("endDate"),
            }
        )
    return sorted(out, key=lambda item: item["current_value"], reverse=True)


def build_payload(
    *,
    wallet_label: str,
    wallet: str,
    queries: list[str],
    db_path: Path,
    max_trades: int,
    max_activity: int,
    max_positions: int,
    refresh: bool,
) -> dict[str, Any]:
    if refresh:
        trades, notes = fetch_public_trades(wallet, max_trades)
        source = "live data-api.polymarket.com /trades"
    else:
        trades, notes = load_latest_raw_snapshot(db_path, wallet)
        if not trades:
            fetched, fetch_notes = fetch_public_trades(wallet, max_trades)
            trades, source = fetched, "live fallback data-api.polymarket.com /trades"
            notes.extend(fetch_notes)
        else:
            source = f"sidecar raw snapshot {db_path}"
    activity, activity_notes = fetch_public_records(
        "/activity",
        wallet=wallet,
        limit=max_activity,
        extra_params={"type": "TRADE"},
    )
    positions, position_notes = fetch_public_records(
        "/positions",
        wallet=wallet,
        limit=max_positions,
    )
    notes.extend(activity_notes)
    notes.extend(position_notes)

    query_payloads = []
    for query in queries:
        trade_summary = summarize_query(trades, query)
        activity_summary = summarize_query(activity, query)
        query_payloads.append(
            {
                **trade_summary,
                "activity": activity_summary,
                "positions": summarize_positions(positions, query),
            }
        )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "wallet_label": wallet_label,
        "wallet": wallet,
        "source": source,
        "raw_trade_count": len(trades),
        "activity_count": len(activity),
        "position_count": len(positions),
        "queries": query_payloads,
        "notes": notes,
    }


def _fmt_money(value: Any) -> str:
    return f"${to_float(value):,.2f}"


def render_markdown(payload: dict[str, Any]) -> str:
    lines = [
        f"# Wallet Market Trade Trace - {payload['wallet_label']}",
        "",
        f"Generated: {payload['generated_at']}",
        f"Wallet: `{payload['wallet']}`",
        f"Source: {payload['source']}",
        f"Raw trades scanned: {payload['raw_trade_count']}",
        f"Activity rows scanned: {payload['activity_count']}",
        f"Positions scanned: {payload['position_count']}",
        "",
    ]
    for query in payload["queries"]:
        activity = query.get("activity", {})
        positions = query.get("positions", [])
        lines.extend(
            [
                f"## {query['query']}",
                "",
                f"Matched /trades rows: {query['matched_trades']}",
                f"Matched /activity rows: {activity.get('matched_trades', 0)}",
                f"Matched /positions rows: {len(positions)}",
                f"First trade: {query['first_trade_time'] or 'n/a'}",
                f"Last trade: {query['last_trade_time'] or 'n/a'}",
                "",
                "### /trades Summary",
                "",
                "| Side | Outcome | Trades | Size | Notional | Cost-Wtd Price | First Price | Last Price |",
                "|---|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in query["by_action"]:
            lines.append(
                f"| {row['side']} | {row['outcome']} | {row['trades']} | {row['size']:,.4f} | "
                f"{_fmt_money(row['notional'])} | {row['cost_weighted_price']} | "
                f"{row['first_price']} | {row['last_price']} |"
            )
        if not query["by_action"]:
            lines.append("| none | n/a | 0 | 0 | $0.00 | n/a | n/a | n/a |")
        lines.extend(
            [
                "",
                "### /activity Summary",
                "",
                "| Side | Outcome | Trades | Size | Notional | Cost-Wtd Price | First Price | Last Price |",
                "|---|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in activity.get("by_action", []):
            lines.append(
                f"| {row['side']} | {row['outcome']} | {row['trades']} | {row['size']:,.4f} | "
                f"{_fmt_money(row['notional'])} | {row['cost_weighted_price']} | "
                f"{row['first_price']} | {row['last_price']} |"
            )
        if not activity.get("by_action"):
            lines.append("| none | n/a | 0 | 0 | $0.00 | n/a | n/a | n/a |")
        lines.extend(
            [
                "",
                "### Positions",
                "",
                "| Outcome | Size | Avg Price | Current Price | Initial | Current | Cash P&L | Realized P&L |",
                "|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in positions:
            lines.append(
                f"| {row['outcome']} | {row['size']:,.4f} | {row['avg_price']} | "
                f"{row['current_price']} | {_fmt_money(row['initial_value'])} | "
                f"{_fmt_money(row['current_value'])} | {_fmt_money(row['cash_pnl'])} | "
                f"{_fmt_money(row['realized_pnl'])} |"
            )
        if not positions:
            lines.append("| none | 0 | n/a | n/a | $0.00 | $0.00 | $0.00 | $0.00 |")
        lines.extend(
            [
                "",
                "### /activity Timeline",
                "",
                "| Time | Side | Outcome | Price | Size | Notional | Transaction |",
                "|---|---|---|---:|---:|---:|---|",
            ]
        )
        for row in activity.get("timeline", [])[:80]:
            tx = str(row.get("transaction_hash") or "")[:12]
            lines.append(
                f"| {row['time']} | {row['side']} | {row['outcome']} | {row['price']} | "
                f"{row['size']:,.4f} | {_fmt_money(row['notional'])} | {tx} |"
            )
        if not activity.get("timeline"):
            lines.append("| n/a | n/a | n/a | n/a | n/a | $0.00 | n/a |")
        lines.append("")
    lines.extend(["## Notes", ""])
    for note in payload["notes"]:
        lines.append(f"- {note}")
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Trace raw public wallet trades for specific markets."
    )
    parser.add_argument("--wallet", default=f"wallet_594e={DEFAULT_594E}")
    parser.add_argument("--query", action="append", required=True)
    parser.add_argument("--db-path", default=str(DEFAULT_INTEL_DB_PATH))
    parser.add_argument("--max-trades", type=int, default=3200)
    parser.add_argument("--max-activity", type=int, default=5000)
    parser.add_argument("--max-positions", type=int, default=5000)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    label, wallet = parse_wallet(args.wallet)
    payload = build_payload(
        wallet_label=label,
        wallet=wallet,
        queries=args.query,
        db_path=Path(args.db_path),
        max_trades=args.max_trades,
        max_activity=args.max_activity,
        max_positions=args.max_positions,
        refresh=args.refresh,
    )
    output = (
        json.dumps(payload, indent=2, sort_keys=True) if args.json else render_markdown(payload)
    )
    if args.output:
        Path(args.output).write_text(output, encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
