from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from typing import Any

from db_router import get_conn
from split_db_reads import load_wu_city_actuals
from trading.dry_pnl import _bucket_contains_temp
from wallet_analytics.service import (
    DEFAULT_WALLET,
    DataApiWalletClient,
    TemperatureMarketIndex,
    WalletAnalyticsError,
    normalize_trade,
    normalize_wallet,
    to_float,
)

DEFAULT_MAX_TRADES = 3200
PUBLIC_TRADE_PAGE_SIZE = 100
ALLOWED_SIGNAL_SOURCES = {"ols", "xgb"}
DEFAULT_LEADS = {"D-0", "D-1"}


def lead_label(hours: float | None) -> str:
    if hours is None:
        return "Unknown"
    if hours < 12:
        return "D-0"
    if hours < 36:
        return "D-1"
    if hours < 60:
        return "D-2"
    return "D-3+"


def signal_lead_label(lead_hours: int | float | None) -> str:
    if lead_hours is None:
        return "Unknown"
    value = float(lead_hours)
    if value <= 12:
        return "D-0"
    if value <= 36:
        return "D-1"
    if value <= 60:
        return "D-2"
    return "D-3+"


def price_band(price: float) -> str:
    if price < 0.01:
        return "<1c"
    if price < 0.05:
        return "1-5c"
    if price < 0.10:
        return "5-10c"
    if price < 0.25:
        return "10-25c"
    if price < 0.50:
        return "25-50c"
    return "50c+"


def parse_bucket_contract(item: dict[str, Any]) -> str | None:
    text = f"{item.get('title') or ''} {item.get('slug') or ''}".replace("−", "-")
    text = re.sub(r"\s+", " ", text)

    match = re.search(r"between\s+(-?\d+)\s*-\s*(-?\d+)\s*°?\s*([CF])?", text, re.I)
    if match:
        low, high, unit = match.group(1), match.group(2), (match.group(3) or "").upper()
        suffix = "°C" if unit == "C" else ""
        return f"{low}-{high}{suffix}"

    match = re.search(r"be\s+(-?\d+)\s*°?\s*([CF])?\s+or\s+higher", text, re.I)
    if match:
        value, unit = match.group(1), (match.group(2) or "").upper()
        suffix = "°C" if unit == "C" else ""
        return f"≥{value}{suffix}"

    match = re.search(r"be\s+(-?\d+)\s*°?\s*([CF])?\s+or\s+below", text, re.I)
    if match:
        value, unit = match.group(1), (match.group(2) or "").upper()
        suffix = "°C" if unit == "C" else ""
        return f"≤{value}{suffix}"

    match = re.search(r"be\s+(-?\d+)\s*°\s*C\b", text, re.I)
    if match:
        return f"{match.group(1)}°C"

    match = re.search(r"be\s+(-?\d+)\s*C\b", text, re.I)
    if match:
        return f"{match.group(1)}°C"

    match = re.search(r"be\s+(-?\d+)\s*°\s*F\b", text, re.I)
    if match:
        return match.group(1)

    return None


def trade_lead_hours(trade: dict[str, Any]) -> float | None:
    market_date = trade.get("market_date")
    timestamp = trade.get("timestamp")
    if not market_date or timestamp in (None, ""):
        return None
    try:
        seconds = float(timestamp)
        if seconds > 10_000_000_000:
            seconds /= 1000
        trade_time = datetime.fromtimestamp(seconds, timezone.utc)
        market_start = datetime.fromisoformat(f"{market_date}T00:00:00+00:00")
        return (market_start - trade_time).total_seconds() / 3600
    except (TypeError, ValueError, OSError):
        return None


def fetch_public_trades(
    client: DataApiWalletClient,
    wallet: str,
    max_trades: int,
    notes: list[str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while len(rows) < max_trades:
        page_size = min(PUBLIC_TRADE_PAGE_SIZE, max_trades - len(rows))
        try:
            page = client.get(
                "/trades",
                {
                    "user": wallet,
                    "limit": page_size,
                    "offset": offset,
                    "takerOnly": "false",
                },
            )
        except WalletAnalyticsError as exc:
            notes.append(f"Public trades stopped at offset {offset}: {exc}")
            break
        if not isinstance(page, list):
            notes.append(f"Public trades returned {type(page).__name__} at offset {offset}")
            break
        rows.extend(item for item in page if isinstance(item, dict))
        if len(page) < page_size:
            break
        offset += page_size
    return rows


def normalize_trader_trade(
    item: dict[str, Any], temp_index: TemperatureMarketIndex
) -> dict[str, Any] | None:
    classification = temp_index.classify(item)
    trade = normalize_trade(item, classification)
    if not trade["is_temperature"]:
        return None
    if trade["side"] != "BUY":
        return None
    if str(trade.get("outcome") or "").lower() != "yes":
        return None
    bucket = parse_bucket_contract(item)
    if not bucket:
        return None
    if not trade.get("city") or not trade.get("market_date"):
        return None
    hours = trade_lead_hours(trade)
    return {
        **trade,
        "bucket": bucket,
        "lead_hours": hours,
        "lead_label": lead_label(hours),
        "price_band": price_band(trade["price"]),
    }


def fetch_signal_rows(
    signal_source: str,
    min_market_date: str | None,
    max_market_date: str | None,
) -> list[dict[str, Any]]:
    params: list[Any] = [
        signal_source,
        min_market_date,
        min_market_date,
        max_market_date,
        max_market_date,
    ]

    conn = get_conn("trading")
    conn.row_factory = None
    try:
        cursor = conn.execute(
            """
            SELECT ts, city, market_date, lead_hours, bucket, side,
                   our_prob, mkt_prob, edge
            FROM v2_signals
            WHERE signal_source = ?
              AND (? IS NULL OR market_date >= ?)
              AND (? IS NULL OR market_date <= ?)
            ORDER BY ts DESC, id DESC
            """,
            params,
        )
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row, strict=False)) for row in cursor.fetchall()]
    finally:
        conn.close()


def _bucket_sort_value(bucket: str) -> tuple[int, str]:
    match = re.search(r"-?\d+", bucket or "")
    return (int(match.group(0)) if match else 9999, bucket or "")


def _bucket_numeric_value(bucket: str | None) -> float | None:
    if not bucket:
        return None
    match = re.search(r"-?\d+", bucket)
    return float(match.group(0)) if match else None


def _bucket_distance(left: str | None, right: str | None) -> float | None:
    left_value = _bucket_numeric_value(left)
    right_value = _bucket_numeric_value(right)
    if left_value is None or right_value is None:
        return None
    return abs(left_value - right_value)


def build_signal_groups(
    signal_rows: list[dict[str, Any]],
    allowed_leads: set[str],
    relevant_city_dates: set[tuple[str, str]],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    seen: set[tuple[str, str, str, str, str]] = set()
    for row in signal_rows:
        city = row.get("city")
        market_date = row.get("market_date")
        bucket = row.get("bucket")
        side = str(row.get("side") or "").upper()
        if not city or not market_date or not bucket or side not in {"YES", "NO"}:
            continue
        if relevant_city_dates and (city, market_date) not in relevant_city_dates:
            continue
        signal_lead = signal_lead_label(row.get("lead_hours"))
        if signal_lead not in allowed_leads:
            continue
        seen_key = (city, market_date, signal_lead, bucket, side)
        if seen_key in seen:
            continue
        seen.add(seen_key)

        group_key = (city, market_date, signal_lead)
        group = groups.setdefault(
            group_key,
            {"city": city, "market_date": market_date, "lead_label": signal_lead, "curve": {}},
        )
        curve = group["curve"].setdefault(
            bucket,
            {
                "bucket": bucket,
                "our_prob": None,
                "mkt_prob": None,
                "yes_edge": None,
                "no_edge": None,
                "has_yes_signal": False,
                "has_no_signal": False,
            },
        )
        our_prob = to_float(row.get("our_prob"))
        mkt_prob = to_float(row.get("mkt_prob"))
        curve["our_prob"] = our_prob
        curve["mkt_prob"] = mkt_prob
        curve["yes_edge"] = our_prob - mkt_prob
        curve["no_edge"] = mkt_prob - our_prob
        curve["has_yes_signal"] = curve["has_yes_signal"] or side == "YES"
        curve["has_no_signal"] = curve["has_no_signal"] or side == "NO"

    for group in groups.values():
        curve_rows = sorted(
            group["curve"].values(), key=lambda item: _bucket_sort_value(item["bucket"])
        )
        group["curve"] = curve_rows
        yes_rows = [row for row in curve_rows if row["has_yes_signal"]]
        most_likely = max(curve_rows, key=lambda row: to_float(row.get("our_prob")), default=None)
        best_yes_edge = max(
            yes_rows or curve_rows, key=lambda row: to_float(row.get("yes_edge")), default=None
        )
        best_any_edge = max(
            curve_rows,
            key=lambda row: max(to_float(row.get("yes_edge")), to_float(row.get("no_edge"))),
            default=None,
        )
        group["most_likely"] = _signal_summary(most_likely)
        group["best_yes_edge"] = _signal_summary(best_yes_edge)
        group["best_any_edge"] = _signal_summary(best_any_edge)
    return groups


def _signal_summary(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    yes_edge = to_float(row.get("yes_edge"))
    no_edge = to_float(row.get("no_edge"))
    return {
        "bucket": row["bucket"],
        "our_prob": round(to_float(row.get("our_prob")), 6),
        "mkt_prob": round(to_float(row.get("mkt_prob")), 6),
        "yes_edge": round(yes_edge, 6),
        "no_edge": round(no_edge, 6),
        "side": "YES" if yes_edge >= no_edge else "NO",
        "edge": round(max(yes_edge, no_edge), 6),
    }


def load_settled_actuals(
    city_dates: set[tuple[str, str]], settled_before_date: date | None = None
) -> dict[tuple[str, str], dict[str, Any]]:
    cutoff = settled_before_date or datetime.now(timezone.utc).date()
    eligible = {
        (city, market_date) for city, market_date in city_dates if market_date < cutoff.isoformat()
    }
    return load_wu_city_actuals(eligible, include_units=True)


def bucket_won(bucket: str, actual: dict[str, Any] | None) -> bool | None:
    if not actual or actual.get("temp") is None:
        return None
    return bool(_bucket_contains_temp(bucket, float(actual["temp"])))


def _annotated_curve(
    group: dict[str, Any],
    bucket_trades: dict[str, list[dict[str, Any]]],
    actual: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    rows = []
    for curve_row in group.get("curve", []):
        bucket = curve_row["bucket"]
        trades = bucket_trades.get(bucket, [])
        total_size = sum(to_float(trade.get("size")) for trade in trades)
        total_notional = sum(to_float(trade.get("notional")) for trade in trades)
        rows.append(
            {
                **curve_row,
                "trader_buy_count": len(trades),
                "trader_total_size": round(total_size, 6),
                "trader_total_notional": round(total_notional, 6),
                "trader_avg_price": round(total_notional / total_size, 6) if total_size else None,
                "trader_won": bucket_won(bucket, actual),
            }
        )
    return rows


def _trade_resolution_pnl(
    trades: list[dict[str, Any]], actual: dict[str, Any] | None
) -> float | None:
    if not actual:
        return None
    pnl = 0.0
    for trade in trades:
        won = bucket_won(str(trade.get("bucket") or ""), actual)
        if won is None:
            continue
        size = to_float(trade.get("size"))
        price = to_float(trade.get("price"))
        pnl += (1.0 - price) * size if won else -price * size
    return round(pnl, 6)


def _cluster_alignment(counter: Counter[str], group: dict[str, Any]) -> str:
    if not counter:
        return "none"
    total = sum(counter.values())
    dominant_bucket, dominant_count = counter.most_common(1)[0]
    meaningful = {bucket for bucket, count in counter.items() if count / total >= 0.20}
    most = (group.get("most_likely") or {}).get("bucket")
    best = (group.get("best_yes_edge") or {}).get("bucket")
    if most and best and most == best:
        if dominant_bucket == most:
            return "dominant_both"
        if most in meaningful:
            return "cluster_contains_both"
        distance = _bucket_distance(dominant_bucket, most)
        return "adjacent_both" if distance is not None and distance <= 1 else "disagrees_with_xgb"
    if dominant_bucket == best:
        return "dominant_best_edge"
    if dominant_bucket == most:
        return "dominant_most_likely"
    if best and best in meaningful:
        return "cluster_contains_best_edge"
    if most and most in meaningful:
        return "cluster_contains_most_likely"
    best_distance = _bucket_distance(dominant_bucket, best)
    most_distance = _bucket_distance(dominant_bucket, most)
    if best_distance is not None and best_distance <= 1:
        return "adjacent_best_edge"
    if most_distance is not None and most_distance <= 1:
        return "adjacent_most_likely"
    return "disagrees_with_xgb"


def _summarize_group_research(
    group: dict[str, Any], trades: list[dict[str, Any]], actual: dict[str, Any] | None
) -> dict[str, Any]:
    counter = Counter(str(trade.get("bucket")) for trade in trades if trade.get("bucket"))
    dominant_bucket, dominant_count = counter.most_common(1)[0] if counter else (None, 0)
    resolved_trades = 0
    winning_trades = 0
    if actual:
        for trade in trades:
            won = bucket_won(str(trade.get("bucket") or ""), actual)
            if won is None:
                continue
            resolved_trades += 1
            winning_trades += int(won)
    most = (group.get("most_likely") or {}).get("bucket")
    best = (group.get("best_yes_edge") or {}).get("bucket")
    return {
        "resolved": bool(actual),
        "actual": actual,
        "cluster_alignment": _cluster_alignment(counter, group),
        "dominant_trader_bucket": dominant_bucket,
        "dominant_trader_bucket_count": dominant_count,
        "trader_buckets": [
            {"bucket": bucket, "count": count} for bucket, count in counter.most_common()
        ],
        "dominant_distance_to_most_likely": _bucket_distance(dominant_bucket, most),
        "dominant_distance_to_best_yes_edge": _bucket_distance(dominant_bucket, best),
        "trader_resolved_trade_count": resolved_trades,
        "trader_winning_trade_count": winning_trades,
        "trader_win_share": round(winning_trades / resolved_trades, 6) if resolved_trades else None,
        "trader_resolution_pnl": _trade_resolution_pnl(trades, actual),
        "most_likely_won": bucket_won(str(most or ""), actual) if most else None,
        "best_yes_edge_won": bucket_won(str(best or ""), actual) if best else None,
    }


def classify_alignment(trade: dict[str, Any], group: dict[str, Any] | None) -> str:
    if not group:
        return "no_signal_group"
    bucket = trade.get("bucket")
    curve_buckets = {row["bucket"] for row in group.get("curve", [])}
    if bucket not in curve_buckets:
        return "no_exact_signal"
    most = (group.get("most_likely") or {}).get("bucket")
    best = (group.get("best_yes_edge") or {}).get("bucket")
    if bucket == most and bucket == best:
        return "both"
    if bucket == best:
        return "best_edge"
    if bucket == most:
        return "most_likely"
    return "other_signal_bucket"


def _counter_rows(counter: Counter[str]) -> list[dict[str, Any]]:
    return [{"name": name, "count": count} for name, count in counter.most_common()]


def _disagreement_case(row: dict[str, Any]) -> dict[str, Any]:
    research = row["research"]
    return {
        "city": row["city"],
        "market_date": row["market_date"],
        "lead_label": row["lead_label"],
        "trade_count": row["trade_count"],
        "notional": row["notional"],
        "cluster_alignment": row["cluster_alignment"],
        "trader_buckets": research["trader_buckets"][:8],
        "most_likely": row["most_likely"],
        "best_yes_edge": row["best_yes_edge"],
        "actual": row["actual"],
        "trader_win_share": research["trader_win_share"],
        "trader_resolution_pnl": research["trader_resolution_pnl"],
    }


def build_wallet_edge_payload(
    *,
    wallet: str = DEFAULT_WALLET,
    signal_source: str = "xgb",
    max_trades: int = DEFAULT_MAX_TRADES,
    allowed_leads: set[str] | None = None,
    client: DataApiWalletClient | None = None,
    temp_index: TemperatureMarketIndex | None = None,
    trade_items: list[dict[str, Any]] | None = None,
    signal_rows: list[dict[str, Any]] | None = None,
    actuals: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    wallet = normalize_wallet(wallet)
    signal_source = signal_source.lower().strip()
    if signal_source not in ALLOWED_SIGNAL_SOURCES:
        raise WalletAnalyticsError(f"signal_source must be one of {sorted(ALLOWED_SIGNAL_SOURCES)}")
    allowed_leads = allowed_leads or DEFAULT_LEADS
    notes: list[str] = []
    client = client or DataApiWalletClient()
    temp_index = temp_index or TemperatureMarketIndex.from_csv()

    raw_trades = (
        trade_items
        if trade_items is not None
        else fetch_public_trades(client, wallet, max_trades, notes)
    )
    trader_trades = [
        trade
        for item in raw_trades[:max_trades]
        if (trade := normalize_trader_trade(item, temp_index)) is not None
        and trade["lead_label"] in allowed_leads
    ]
    city_dates = {(trade["city"], trade["market_date"]) for trade in trader_trades}
    market_dates = [trade["market_date"] for trade in trader_trades if trade.get("market_date")]
    if signal_rows is None:
        signal_rows = fetch_signal_rows(
            signal_source,
            min(market_dates) if market_dates else None,
            max(market_dates) if market_dates else None,
        )
    signal_groups = build_signal_groups(signal_rows, allowed_leads, city_dates)
    if actuals is None:
        actuals = load_settled_actuals(city_dates)

    matches = []
    by_verdict: Counter[str] = Counter()
    by_price: Counter[str] = Counter()
    grouped_trades: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for trade in trader_trades:
        key = (trade["city"], trade["market_date"], trade["lead_label"])
        group = signal_groups.get(key)
        verdict = classify_alignment(trade, group)
        by_verdict[verdict] += 1
        by_price[trade["price_band"]] += 1
        grouped_trades[key].append(trade)
        matches.append(
            {
                "time": trade.get("time"),
                "city": trade["city"],
                "market_date": trade["market_date"],
                "bucket": trade["bucket"],
                "lead_label": trade["lead_label"],
                "price": trade["price"],
                "size": trade["size"],
                "notional": trade["notional"],
                "verdict": verdict,
                "most_likely": group.get("most_likely") if group else None,
                "best_yes_edge": group.get("best_yes_edge") if group else None,
                "actual": actuals.get((trade["city"], trade["market_date"])),
                "won": bucket_won(
                    trade["bucket"], actuals.get((trade["city"], trade["market_date"]))
                ),
            }
        )

    group_rows = []
    by_cluster: Counter[str] = Counter()
    resolved_signal_groups = 0
    trader_resolved_trade_count = 0
    trader_winning_trade_count = 0
    trader_resolution_pnl = 0.0
    for key, trades in grouped_trades.items():
        group = signal_groups.get(key)
        if not group:
            continue
        city, market_date, group_lead = key
        bucket_trades: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for trade in trades:
            bucket_trades[trade["bucket"]].append(trade)
        actual = actuals.get((city, market_date))
        research = _summarize_group_research(group, trades, actual)
        by_cluster[research["cluster_alignment"]] += 1
        resolved_signal_groups += int(bool(actual))
        trader_resolved_trade_count += research["trader_resolved_trade_count"]
        trader_winning_trade_count += research["trader_winning_trade_count"]
        if research["trader_resolution_pnl"] is not None:
            trader_resolution_pnl += research["trader_resolution_pnl"]
        group_rows.append(
            {
                "city": city,
                "market_date": market_date,
                "lead_label": group_lead,
                "trade_count": len(trades),
                "notional": round(sum(to_float(trade.get("notional")) for trade in trades), 6),
                "most_likely": group.get("most_likely"),
                "best_yes_edge": group.get("best_yes_edge"),
                "best_any_edge": group.get("best_any_edge"),
                "actual": actual,
                "resolved": bool(actual),
                "cluster_alignment": research["cluster_alignment"],
                "trader_buckets": research["trader_buckets"],
                "curve": _annotated_curve(group, bucket_trades, actual),
                "research": research,
            }
        )

    group_rows.sort(key=lambda row: (row["trade_count"], row["notional"]), reverse=True)
    disagreement_cases = [
        _disagreement_case(row)
        for row in group_rows
        if row["cluster_alignment"]
        in {"disagrees_with_xgb", "adjacent_best_edge", "adjacent_most_likely"}
    ]
    exact_matches = sum(
        count
        for name, count in by_verdict.items()
        if name in {"both", "best_edge", "most_likely", "other_signal_bucket"}
    )
    aligned_exact = sum(
        count for name, count in by_verdict.items() if name in {"both", "best_edge", "most_likely"}
    )
    matched_groups = {key for key in grouped_trades if key in signal_groups}
    summary = {
        "public_trades_loaded": len(raw_trades),
        "parseable_buy_yes_trades": len(trader_trades),
        "signal_groups": len(signal_groups),
        "matched_signal_groups": len(matched_groups),
        "trades_with_signal_group": sum(
            count for name, count in by_verdict.items() if name != "no_signal_group"
        ),
        "exact_signal_matches": exact_matches,
        "exact_match_share": round(exact_matches / len(trader_trades), 6) if trader_trades else 0,
        "aligned_exact_matches": aligned_exact,
        "aligned_exact_share": round(aligned_exact / exact_matches, 6) if exact_matches else 0,
        "diverging_signal_groups": len(disagreement_cases),
        "diverging_group_share": round(len(disagreement_cases) / len(group_rows), 6)
        if group_rows
        else 0,
        "resolved_signal_groups": resolved_signal_groups,
        "pending_signal_groups": len(group_rows) - resolved_signal_groups,
        "trader_resolved_trade_count": trader_resolved_trade_count,
        "trader_winning_trade_count": trader_winning_trade_count,
        "trader_win_share": round(trader_winning_trade_count / trader_resolved_trade_count, 6)
        if trader_resolved_trade_count
        else None,
        "trader_resolution_pnl": round(trader_resolution_pnl, 6)
        if trader_resolved_trade_count
        else None,
    }
    return {
        "wallet": wallet,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": {
            "signal_source": signal_source,
            "max_trades": max_trades,
            "allowed_leads": sorted(allowed_leads),
        },
        "summary": summary,
        "breakdowns": {
            "by_verdict": _counter_rows(by_verdict),
            "by_price_band": _counter_rows(by_price),
            "by_cluster_alignment": _counter_rows(by_cluster),
        },
        "groups": group_rows[:250],
        "disagreement_cases": disagreement_cases[:100],
        "matches": matches[:1000],
        "notes": notes,
    }
