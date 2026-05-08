from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from wallet_analytics.d0_nowcast import parse_bucket_bounds, score_candidate
from wallet_analytics.d0_replay import (
    connect_readonly_sqlite,
    load_market_quote_at,
    load_running_max_at,
)
from wallet_analytics.intelligence import DEFAULT_INTEL_DB_PATH

HIGH_CONF_PRICE = 0.95
CHEAP_YES_MAX_PRICE = 0.25


def connect_readonly_db(db_path: Path) -> sqlite3.Connection:
    """Open the wallet sidecar DB read-only so reports cannot mutate inputs."""
    path = db_path.expanduser().resolve(strict=False)
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def bucket_shape(bucket: str | None) -> str:
    text = str(bucket or "").strip()
    if text.startswith("\u2265") or text.startswith(">="):
        return "upper_tail_threshold"
    if text.startswith("\u2264") or text.startswith("<="):
        return "lower_tail_threshold"
    if "-" in text:
        return "range_bucket"
    return "exact_bucket"


def bet_meaning(side: str, shape: str) -> str:
    side = side.upper()
    if shape == "upper_tail_threshold":
        return "temp >= threshold" if side == "YES" else "temp < threshold"
    if shape == "lower_tail_threshold":
        return "temp <= threshold" if side == "YES" else "temp > threshold"
    if shape == "range_bucket":
        return "inside range" if side == "YES" else "outside range"
    return "exact hit" if side == "YES" else "not exact hit"


def price_band(price: float) -> str:
    if price >= 0.95:
        return ">=95c"
    if price >= 0.85:
        return "85-95c"
    if price >= 0.50:
        return "50-85c"
    if price >= 0.25:
        return "25-50c"
    if price >= 0.10:
        return "10-25c"
    if price >= 0.05:
        return "5-10c"
    return "<5c"


def _to_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _iso_from_timestamp(value: Any) -> str | None:
    try:
        seconds = float(value)
        if seconds > 10_000_000_000:
            seconds /= 1000
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["price"] = _to_float(item.get("price"))
    item["size"] = _to_float(item.get("size"))
    item["notional"] = _to_float(item.get("notional"))
    item["timestamp"] = _to_float(item.get("timestamp"))
    item["bucket_shape"] = bucket_shape(item.get("bucket"))
    item["bet_meaning"] = bet_meaning(str(item.get("side") or ""), item["bucket_shape"])
    item["price_band"] = price_band(item["price"])
    return item


def load_trade_rows(
    db_path: Path,
    *,
    lookback_days: int,
    as_of: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with closing(connect_readonly_db(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        latest = conn.execute(
            "SELECT MAX(timestamp) AS latest_timestamp FROM wallet_trades"
        ).fetchone()["latest_timestamp"]
        if latest is None:
            return [], {"latest_time": None, "cutoff_time": None}
        latest_ts = _to_float(latest)
        as_of_ts = as_of.timestamp() if as_of else latest_ts
        cutoff_ts = as_of_ts - lookback_days * 24 * 3600
        rows = conn.execute(
            """
            SELECT wallet_label, wallet, time, timestamp, city, market_date, bucket, side,
                   price, size, notional, lead_label, lead_hours, event_slug, title
            FROM wallet_trades
            WHERE timestamp >= ?
            ORDER BY timestamp DESC, trade_uid DESC
            """,
            (cutoff_ts,),
        ).fetchall()
    return [_row_dict(row) for row in rows], {
        "latest_time": _iso_from_timestamp(latest_ts),
        "cutoff_time": _iso_from_timestamp(cutoff_ts),
    }


def _cluster_rows(
    rows: list[dict[str, Any]], *, include_wallet: bool = True
) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        key = (
            row["wallet_label"],
            row["city"],
            row["market_date"],
            row["bucket"],
            row["lead_label"],
            row["side"],
        )
        if not include_wallet:
            key = key[1:]
        group = groups.setdefault(
            key,
            {
                "wallet": row["wallet_label"] if include_wallet else None,
                "city": row["city"],
                "market_date": row["market_date"],
                "bucket": row["bucket"],
                "lead": row["lead_label"],
                "side": row["side"],
                "bucket_shape": row["bucket_shape"],
                "bet_meaning": row["bet_meaning"],
                "trades": 0,
                "notional": 0.0,
                "size": 0.0,
                "first_time": None,
                "last_time": None,
                "prices": [],
            },
        )
        group["trades"] += 1
        group["notional"] += row["notional"]
        group["size"] += row["size"]
        group["prices"].append(row["price"])
        group["first_time"] = (
            row["time"]
            if group["first_time"] is None
            else min(str(group["first_time"]), str(row["time"]))
        )
        group["last_time"] = (
            row["time"]
            if group["last_time"] is None
            else max(str(group["last_time"]), str(row["time"]))
        )

    clusters = []
    for group in groups.values():
        prices = sorted(group.pop("prices"))
        size = group.pop("size")
        group["notional"] = round(group["notional"], 2)
        group["cost_weighted_price"] = round(group["notional"] / size, 4) if size else None
        group["median_price"] = round(prices[len(prices) // 2], 4) if prices else None
        clusters.append(group)
    return sorted(clusters, key=lambda item: item["notional"], reverse=True)


def _summarize(rows: list[dict[str, Any]], key_fields: list[str]) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    total_notional = sum(row["notional"] for row in rows)
    for row in rows:
        key = tuple(row.get(field) for field in key_fields)
        group = groups.setdefault(
            key,
            {"key": list(key), "trades": 0, "notional": 0.0, "size": 0.0},
        )
        group["trades"] += 1
        group["notional"] += row["notional"]
        group["size"] += row["size"]
    out = []
    for group in groups.values():
        size = group.pop("size")
        notional = group["notional"]
        group["notional"] = round(notional, 2)
        group["share_notional"] = round(notional / total_notional, 4) if total_notional else 0.0
        group["cost_weighted_price"] = round(notional / size, 4) if size else None
        out.append(group)
    return sorted(out, key=lambda item: item["notional"], reverse=True)


def _alignment_summary(db_path: Path, cutoff_time: str | None) -> dict[str, Any]:
    if cutoff_time is None:
        return {"by_label": [], "top_gaps": []}
    with closing(connect_readonly_db(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT t.wallet_label, t.city, t.market_date, t.bucket, t.side, t.lead_label,
                       t.notional, a.signal_source, a.alignment_label
                FROM wallet_model_alignment a
                JOIN wallet_trades t ON t.trade_uid = a.trade_uid
                WHERE t.time >= ?
                """,
                (cutoff_time,),
            ).fetchall()
        except sqlite3.OperationalError:
            return {"by_label": [], "top_gaps": []}
    label_groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"trades": 0, "notional": 0.0}
    )
    gaps = []
    for row in rows:
        label = str(row["alignment_label"])
        source = str(row["signal_source"])
        label_groups[(source, label)]["trades"] += 1
        label_groups[(source, label)]["notional"] += _to_float(row["notional"])
        if label in {"no_exact_signal", "no_signal_group", "model_opposes_side"}:
            gaps.append(
                {
                    "wallet": row["wallet_label"],
                    "source": source,
                    "label": label,
                    "city": row["city"],
                    "market_date": row["market_date"],
                    "bucket": row["bucket"],
                    "side": row["side"],
                    "lead": row["lead_label"],
                    "notional": round(_to_float(row["notional"]), 2),
                }
            )
    return {
        "by_label": [
            {
                "source": source,
                "label": label,
                "trades": data["trades"],
                "notional": round(data["notional"], 2),
            }
            for (source, label), data in sorted(
                label_groups.items(), key=lambda item: item[1]["notional"], reverse=True
            )
        ],
        "top_gaps": sorted(gaps, key=lambda item: item["notional"], reverse=True)[:25],
    }


def _consensus_watch(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str, str, str], dict[str, Any]] = defaultdict(
        lambda: {"wallets": defaultdict(float), "trades": 0}
    )
    for row in rows:
        key = (row["city"], row["market_date"], row["bucket"], row["lead_label"], row["side"])
        groups[key]["wallets"][row["wallet_label"]] += row["notional"]
        groups[key]["trades"] += 1
    watch = []
    for (city, market_date, bucket, lead, side), data in groups.items():
        wallets = dict(data["wallets"])
        if "wallet_a49b" not in wallets:
            continue
        others = {wallet: value for wallet, value in wallets.items() if wallet != "wallet_a49b"}
        if not others:
            continue
        watch.append(
            {
                "city": city,
                "market_date": market_date,
                "bucket": bucket,
                "lead": lead,
                "side": side,
                "wallet_a49b_notional": round(wallets["wallet_a49b"], 2),
                "other_wallets": {key: round(value, 2) for key, value in others.items()},
                "trades": data["trades"],
            }
        )
    return sorted(
        watch,
        key=lambda item: item["wallet_a49b_notional"] + sum(item["other_wallets"].values()),
        reverse=True,
    )[:25]


def _d0_nowcast_watchlist(
    rows: list[dict[str, Any]],
    weather_db_path: Path | None,
    market_db_path: Path | None,
) -> list[dict[str, Any]]:
    if weather_db_path is None or market_db_path is None:
        return []

    watch: list[dict[str, Any]] = []
    with (
        closing(connect_readonly_sqlite(weather_db_path)) as weather_conn,
        closing(connect_readonly_sqlite(market_db_path)) as market_conn,
    ):
        for row in rows:
            replay_ts = row.get("time")
            if row.get("lead_label") != "D-0" or not replay_ts:
                continue

            city = str(row.get("city") or "")
            market_date = str(row.get("market_date") or "")
            bucket = str(row.get("bucket") or "")
            side = str(row.get("side") or "")
            try:
                bounds = parse_bucket_bounds(bucket, city)
            except ValueError:
                continue

            observed = load_running_max_at(
                weather_conn,
                city=city,
                market_date=market_date,
                as_of_ts=str(replay_ts),
            )
            quote = load_market_quote_at(
                market_conn,
                city=city,
                market_date=market_date,
                bucket=bucket,
                side=side,
                as_of_ts=str(replay_ts),
            )
            if observed is None or quote is None:
                continue

            wallet_label = str(row.get("wallet_label") or "")
            wallet_participation = "concurrent" if wallet_label == "wallet_594e" else "other_wallet"
            score = score_candidate(
                city=city,
                market_date=market_date,
                bucket=bucket,
                side=side,
                bounds=bounds,
                observed_running_max=observed.observed_running_max,
                observed_max_source=observed.observed_max_source or "unknown",
                observed_max_age_min=observed.observed_max_age_min,
                remaining_cross_prob=0.0,
                entry_price=quote.entry_price,
                replay_ts=str(replay_ts),
                wallet_participation=wallet_participation,
            )
            item = asdict(score)
            item["wallet"] = wallet_label
            item["notional"] = round(_to_float(row.get("notional")), 2)
            watch.append(item)

    return sorted(
        watch,
        key=lambda item: (item["decision_label"] != "pre-lock candidate", -item["notional"]),
    )


def build_report_payload(
    db_path: Path = DEFAULT_INTEL_DB_PATH,
    *,
    lookback_days: int = 7,
    as_of: datetime | None = None,
    include_d0_nowcast: bool = False,
    weather_db_path: Path | None = None,
    market_db_path: Path | None = None,
) -> dict[str, Any]:
    rows, window = load_trade_rows(db_path, lookback_days=lookback_days, as_of=as_of)
    total_notional = round(sum(row["notional"] for row in rows), 2)
    clusters = _cluster_rows(rows)

    late_d0_no_rows = [
        row
        for row in rows
        if row["wallet_label"] == "wallet_594e"
        and row["lead_label"] == "D-0"
        and row["side"] == "NO"
        and row["price"] >= 0.85
    ]
    threshold_rows = [
        row
        for row in rows
        if row["wallet_label"] == "wallet_594e"
        and row["price"] >= HIGH_CONF_PRICE
        and row["bucket_shape"] in {"upper_tail_threshold", "lower_tail_threshold"}
    ]
    cheap_yes_rows = [
        row
        for row in rows
        if row["wallet_label"] == "original_friend"
        and row["side"] == "YES"
        and row["lead_label"] in {"D-1", "D-2"}
        and row["price"] <= CHEAP_YES_MAX_PRICE
    ]
    a49b_rows = [row for row in rows if row["wallet_label"] == "wallet_a49b"]

    watchlists = {
        "late_d0_no_watch": _cluster_rows(late_d0_no_rows)[:25],
        "high_conf_threshold_watch": _cluster_rows(threshold_rows)[:25],
        "cheap_yes_convex_watch": _cluster_rows(cheap_yes_rows)[:25],
        "consensus_confirm_watch": _consensus_watch(rows),
        "model_gap_watch": _alignment_summary(db_path, window["cutoff_time"])["top_gaps"],
        "d0_nowcast_watchlist": (
            _d0_nowcast_watchlist(rows, weather_db_path, market_db_path)
            if include_d0_nowcast
            else []
        ),
    }
    alignment = _alignment_summary(db_path, window["cutoff_time"])

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "db_path": str(db_path),
        "lookback_days": lookback_days,
        "include_d0_nowcast": include_d0_nowcast,
        "window": window,
        "summary": {
            "trades": len(rows),
            "notional": total_notional,
            "by_wallet": _summarize(rows, ["wallet_label"]),
            "by_wallet_side_lead": _summarize(rows, ["wallet_label", "side", "lead_label"]),
            "by_wallet_bucket_shape": _summarize(
                rows, ["wallet_label", "side", "lead_label", "bucket_shape", "bet_meaning"]
            ),
        },
        "archetypes": [
            {
                "wallet": "original_friend",
                "pattern": "D-1/D-2 cheap YES convex scout",
                "evidence": f"{len(cheap_yes_rows)} cheap YES trades / ${sum(row['notional'] for row in cheap_yes_rows):,.2f}",
                "use": "Watch clusters before repricing; compare against model gaps.",
                "caution": "Micro-ticket flow is a cluster signal, not a single-trade copy signal.",
            },
            {
                "wallet": "wallet_594e",
                "pattern": "High-confidence bucket and threshold certainty",
                "evidence": f"{len(late_d0_no_rows)} high-price D-0 NO rows and {len(threshold_rows)} high-confidence threshold rows",
                "use": "Separate dead-bucket NO elimination from tail-threshold YES/NO locks.",
                "caution": "Most 95c+ entries may be confirmation after the alpha window is nearly gone.",
            },
            {
                "wallet": "wallet_a49b",
                "pattern": "Consensus/confirmation wallet",
                "evidence": f"{len(a49b_rows)} rows in the lookback window",
                "use": "Increase confidence only when same-side with another wallet or model context.",
                "caution": "Do not promote standalone until resolved PF improves.",
            },
        ],
        "lead_day_split": [
            {
                "lead": "D-0",
                "primary_wallets": "wallet_594e",
                "alpha_type": "running-max / nowcast bucket elimination",
                "daily_question": "Which exact/range buckets are dead after same-day evidence?",
                "current_action": "Shadow-score D-0 NO and boundary-risk losers.",
            },
            {
                "lead": "D-1",
                "primary_wallets": "wallet_594e, original_friend, wallet_a49b",
                "alpha_type": "late forecast confirmation and early convexity",
                "daily_question": "Which wallet clusters confirm, oppose, or predate model support?",
                "current_action": "Report only; require model/weather confirmation before promotion.",
            },
            {
                "lead": "D-2",
                "primary_wallets": "wallet_594e, original_friend",
                "alpha_type": "upper/lower threshold certainty and cheap YES convexity",
                "daily_question": "Can we detect 594e-style tail locks before they trade at 98-99c?",
                "current_action": "Rank high-confidence threshold locks and cheap YES clusters separately.",
            },
        ],
        "watchlists": watchlists,
        "alignment": alignment,
        "notes": [
            "Research-only output. Do not route orders, change OMS/risk, connect to CLOB, mutate routed DBs, Redis, or launchd.",
            "Normalized sidecar rows are highest-temperature BUY YES / BUY NO only; use scripts.analyze_wallet_market_trades for arbitrary raw public markets.",
            "Public /trades depth is sample-limited and has recently stopped at offset 3100.",
        ],
        "commands": {
            "sync": "python -m scripts.sync_wallet_intelligence --max-trades 3200 --signal-source xgb",
            "daily_report": "python -m scripts.build_wallet_intelligence_report --lookback-days 7",
            "focus_trace": "python -m scripts.analyze_wallet_market_trades --wallet wallet_594e=0x594edb9112f526fa6a80b8f858a6379c8a2c1c11 --query '<market question>' --refresh",
        },
        "top_clusters": clusters[:25],
    }


def _fmt_money(value: Any) -> str:
    return f"${_to_float(value):,.2f}"


def _cluster_label(row: dict[str, Any]) -> str:
    return f"{row['wallet']} {row['city']} {row['market_date']} {row['bucket']} {row['lead']} {row['side']}"


def _append_table(lines: list[str], headers: list[str], rows: list[list[Any]]) -> None:
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        lines.append("| " + " | ".join(str(value) for value in row) + " |")


def render_markdown(payload: dict[str, Any]) -> str:
    watchlists = payload["watchlists"]
    threshold = watchlists["high_conf_threshold_watch"]
    late_no = watchlists["late_d0_no_watch"]
    cheap_yes = watchlists["cheap_yes_convex_watch"]
    d0_nowcast = (
        watchlists.get("d0_nowcast_watchlist") if payload.get("include_d0_nowcast") else None
    )
    lines = [
        f"# Wallet Intelligence Daily Report - {payload['generated_at'][:10]}",
        "",
        f"Generated: {payload['generated_at']}",
        f"Lookback: {payload['lookback_days']} days ({payload['window']['cutoff_time']} to {payload['window']['latest_time']})",
        "",
        "## Quick Findings",
        "",
    ]
    _append_table(
        lines,
        ["Finding", "Evidence", "Meaning", "Action"],
        [
            [
                "594e threshold locks",
                f"{len(threshold)} high-confidence threshold clusters",
                "594e now trades tail certainty, especially BUY YES on upper-tail thresholds.",
                "Track pre-lock prices before 95c+.",
            ],
            [
                "594e D-0 NO",
                f"{len(late_no)} high-price D-0 NO clusters",
                "Original dead-bucket sleeve remains separate from threshold locks.",
                "Score with running max and boundary risk.",
            ],
            [
                "original_friend YES",
                f"{len(cheap_yes)} cheap D-1/D-2 YES clusters",
                "Convex scout remains a different alpha shape.",
                "Compare to model gaps and later settlement.",
            ],
        ],
    )

    lines.extend(["", "## Simple Takeaways", ""])
    _append_table(
        lines,
        ["Question", "Short Answer"],
        [
            [
                "What changed?",
                "594e has a second sleeve: high-confidence threshold/tail certainty.",
            ],
            [
                "Is it cheap YES?",
                "No. It is mostly 95c+ threshold confirmation, not original_friend convexity.",
            ],
            ["What is actionable?", "Find the same D-2 tail locks before they become 98-99c."],
            [
                "Can it route live?",
                "No. Report-only until resolved evidence and promotion gates exist.",
            ],
        ],
    )

    lines.extend(["", "## Lead-Day Split", ""])
    _append_table(
        lines,
        ["Lead", "Primary Wallets", "Alpha Type", "Daily Question", "Current Action"],
        [
            [
                row["lead"],
                row["primary_wallets"],
                row["alpha_type"],
                row["daily_question"],
                row["current_action"],
            ]
            for row in payload["lead_day_split"]
        ],
    )

    lines.extend(["", "## Wallet Archetypes", ""])
    _append_table(
        lines,
        ["Wallet", "Pattern", "Evidence", "Use", "Caution"],
        [
            [row["wallet"], row["pattern"], row["evidence"], row["use"], row["caution"]]
            for row in payload["archetypes"]
        ],
    )

    lines.extend(["", "## 594e Threshold Certainty", ""])
    _append_table(
        lines,
        ["Candidate", "Meaning", "Notional", "Price", "First", "Last"],
        [
            [
                _cluster_label(row),
                row["bet_meaning"],
                _fmt_money(row["notional"]),
                row["cost_weighted_price"],
                row["first_time"],
                row["last_time"],
            ]
            for row in threshold[:10]
        ]
        or [["none", "n/a", "$0.00", "n/a", "n/a", "n/a"]],
    )

    if d0_nowcast is not None:
        lines.extend(["", "## D-0 Running-Max Nowcast", ""])
        _append_table(
            lines,
            [
                "Candidate",
                "Class",
                "Decision",
                "Running Max",
                "Entry",
                "Yield",
                "Wallet",
                "Notional",
            ],
            [
                [
                    f"{row['city']} {row['market_date']} {row['bucket']} {row['side']}",
                    row["candidate_class"],
                    row["decision_label"],
                    row["observed_running_max"],
                    row["entry_price"],
                    row["market_yield"],
                    row["wallet_participation"],
                    _fmt_money(row["notional"]),
                ]
                for row in d0_nowcast[:10]
            ]
            or [["none", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a", "$0.00"]],
        )

    lines.extend(["", "## Watchlist Actions", ""])
    _append_table(
        lines,
        ["Watch", "Trigger", "Why", "Action", "Safety"],
        [
            [
                "late_d0_no_watch",
                "594e D-0 BUY NO at 85c+",
                "Dead-bucket elimination signal.",
                "Score with running max, local time, and model context.",
                "Reject blind NO below 85c.",
            ],
            [
                "high_conf_threshold_watch",
                "594e 95c+ BUY YES/NO on >= or <= buckets",
                "Tail threshold certainty, not exact-bucket only.",
                "Search for earlier pre-lock entries below 95c.",
                "Do not copy 99c without independent weather support.",
            ],
            [
                "cheap_yes_convex_watch",
                "original_friend D-1/D-2 YES <=25c",
                "Potential underpriced upside tail.",
                "Rank clusters and compare against model gaps.",
                "Require clustering; ignore isolated dust.",
            ],
            [
                "consensus_confirm_watch",
                "a49b agrees same-side with another wallet",
                "Confirmation only.",
                "Use as confidence bump, not standalone alpha.",
                "No promotion until resolved PF improves.",
            ],
        ],
    )

    lines.extend(["", "## Model Gaps", ""])
    _append_table(
        lines,
        ["Source", "Label", "Trades", "Notional"],
        [
            [row["source"], row["label"], row["trades"], _fmt_money(row["notional"])]
            for row in payload["alignment"]["by_label"][:12]
        ]
        or [["n/a", "no alignment rows", 0, "$0.00"]],
    )

    lines.extend(["", "## Commands", ""])
    for name, command in payload["commands"].items():
        lines.append(f"- {name}: `{command}`")
    lines.extend(["", "## Notes", ""])
    for note in payload["notes"]:
        lines.append(f"- {note}")
    return "\n".join(lines) + "\n"


def write_outputs(payload: dict[str, Any], output_dir: Path) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = payload["generated_at"][:10].replace("-", "")
    md_path = output_dir / f"wallet_intelligence_daily_{stamp}.md"
    json_path = output_dir / f"wallet_intelligence_daily_{stamp}.json"
    watchlist_path = output_dir / f"wallet_intelligence_watchlist_{stamp}.json"
    md_path.write_text(render_markdown(payload), encoding="utf-8")
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    watchlist_path.write_text(
        json.dumps(payload["watchlists"], indent=2, sort_keys=True), encoding="utf-8"
    )
    return {"markdown": str(md_path), "json": str(json_path), "watchlist": str(watchlist_path)}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build recurring wallet intelligence reports.")
    parser.add_argument("--db-path", default=str(DEFAULT_INTEL_DB_PATH))
    parser.add_argument("--lookback-days", type=int, default=7)
    parser.add_argument("--output-dir", default="reports")
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--include-d0-nowcast", action="store_true")
    parser.add_argument("--weather-db-path")
    parser.add_argument("--market-db-path")
    parser.add_argument(
        "--json", action="store_true", help="Print JSON payload instead of markdown."
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    payload = build_report_payload(
        Path(args.db_path),
        lookback_days=args.lookback_days,
        include_d0_nowcast=args.include_d0_nowcast,
        weather_db_path=Path(args.weather_db_path) if args.weather_db_path else None,
        market_db_path=Path(args.market_db_path) if args.market_db_path else None,
    )
    if not args.no_write:
        payload["outputs"] = write_outputs(payload, Path(args.output_dir))
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render_markdown(payload))
        if not args.no_write:
            for kind, path in payload["outputs"].items():
                print(f"{kind}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
