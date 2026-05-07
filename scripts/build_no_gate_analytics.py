from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from db_router import DB_PATHS, is_split
from scripts.check_d1_d2_success_criteria import evaluate_success
from scripts.monitor_d1_d2_no_live import collect_monitor
from scripts.validate_v2_execution import collect_xgb_shadow_coverage
from v2 import config as v2cfg
from v2.bucket_calibrator import _actual_in_bucket, _parse_short_bucket

WINDOW_PRESETS: dict[str, str] = {
    "no_only_rollout": "2026-04-29 00:00:00",
    "tightened_gates": "2026-05-05 00:00:00",
}


def connect_readonly_tier(tier: str = "trading") -> sqlite3.Connection:
    if tier not in DB_PATHS:
        raise ValueError(f"Unknown DB tier '{tier}'. Valid: {list(DB_PATHS.keys())}")
    path = Path(DB_PATHS[tier]).expanduser().resolve(strict=False)
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA query_only=ON")
    if is_split():
        for other_tier, other_path in DB_PATHS.items():
            if other_tier == tier:
                continue
            attach_path = Path(other_path).expanduser().resolve(strict=False)
            try:
                conn.execute(
                    f'ATTACH DATABASE ? AS "{other_tier}"',
                    (f"{attach_path.as_uri()}?mode=ro",),
                )
            except sqlite3.Error:
                pass
    return conn


@dataclass(frozen=True)
class SimRow:
    city: str
    market_date: str
    lead: str
    signal_source: str
    entry_price: float
    size_usd: float
    pnl: float
    won: bool
    tier: str
    edge_bucket: str

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.city, self.market_date, self.lead, self.signal_source)


def _sqlite_utc_expr(column: str) -> str:
    return (
        "datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE("  # noqa: ISC003
        f"{column}, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', ''))"
    )


def _fmt_money(value: float | int | None) -> str:
    return f"${float(value or 0.0):,.2f}"


def _fmt_pct(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) * 100:.1f}%"


def _format_pf(value: float | str | None) -> str:
    if value is None:
        return "n/a"
    if value == "inf":
        return "inf"
    return f"{float(value):.2f}"


def _lead_label(lead_hours: int | None) -> str:
    if v2cfg.is_d1_no_live_lead_hours(lead_hours):
        return "D1"
    if v2cfg.is_d2_no_live_lead_hours(lead_hours):
        return "D2"
    return "other"


def _tier(price: float | None) -> str:
    if price is None:
        return "unknown"
    if price < 0.10:
        return "lotto"
    if price < 0.50:
        return "core"
    if price < 0.70:
        return "mid"
    if price < 0.85:
        return "expensive"
    return "very_exp"


def _edge_bucket(edge: float | None) -> str:
    if edge is None:
        return "unknown"
    edge = abs(float(edge))
    if edge < 0.05:
        return "<5%"
    if edge < 0.08:
        return "5-8%"
    if edge < 0.10:
        return "8-10%"
    if edge < 0.15:
        return "10-15%"
    return "15%+"


def _profit_factor(gross_profit: float, gross_loss: float) -> float | str | None:
    if gross_loss > 0:
        return round(gross_profit / gross_loss, 2)
    if gross_profit > 0:
        return "inf"
    return None


def perf(rows: list[dict[str, Any]]) -> dict[str, Any]:
    wins = sum(1 for row in rows if float(row.get("pnl") or 0.0) > 0)
    gross_profit = sum(
        float(row.get("pnl") or 0.0) for row in rows if float(row.get("pnl") or 0.0) > 0
    )
    gross_loss = sum(
        -(float(row.get("pnl") or 0.0)) for row in rows if float(row.get("pnl") or 0.0) < 0
    )
    pnl = sum(float(row.get("pnl") or 0.0) for row in rows)
    cost_basis = sum(float(row.get("cost_basis") or 0.0) for row in rows)
    return {
        "closed": len(rows),
        "resolved_dates": len({row.get("market_date") for row in rows if row.get("market_date")}),
        "wr": round(wins / len(rows), 4) if rows else None,
        "pf": _profit_factor(gross_profit, gross_loss),
        "pnl": round(pnl, 2),
        "roi": round(pnl / cost_basis, 4) if cost_basis else None,
        "cost_basis": round(cost_basis, 2),
    }


def resolve_window(window: str, since: str | None) -> tuple[str, str]:
    if since:
        return "custom", since
    if window not in WINDOW_PRESETS:
        raise ValueError(f"unknown window: {window}")
    return window, WINDOW_PRESETS[window]


def current_policy_notes() -> list[str]:
    return [
        "May 5 tighten: D2 live NO minimum edge is 10%.",
        "May 5 tighten: global live NO 85c+ is blocked by default.",
        "D1 still blocks NO 70-85c and still requires same-key XGB confirmation for OLS.",
        f"Current D1/D2 sleeve cap remains {_fmt_money(v2cfg.V2_D1_D2_NO_LIVE_BUDGET_USD)} total.",
    ]


def collect_live_no_performance(since: str) -> dict[str, Any]:
    conn = connect_readonly_tier("trading")
    conn.row_factory = None
    order_ts = _sqlite_utc_expr("COALESCE(o.created_at, o.ts)")
    rows = conn.execute(
        f"""
        SELECT p.status, p.pnl, p.cost_basis, o.city, o.market_date, o.lead_hours, o.side, o.price, o.edge
        FROM v2_positions p
        JOIN v2_orders o ON o.id = p.order_id
        WHERE o.mode = 'live'
          AND COALESCE(o.order_action, 'BUY') = 'BUY'
          AND {order_ts} >= datetime(?)
        """,
        [since],
    ).fetchall()
    conn.close()

    closed: list[dict[str, Any]] = []
    open_rows: list[dict[str, Any]] = []
    for row in rows:
        if (row[6] or "").upper() != "NO":
            continue
        lead = _lead_label(row[5])
        if lead not in {"D1", "D2"}:
            continue
        item = {
            "status": row[0],
            "pnl": float(row[1] or 0.0),
            "cost_basis": float(row[2] or 0.0),
            "city": row[3],
            "market_date": row[4],
            "lead": lead,
            "tier": _tier(float(row[7]) if row[7] is not None else None),
            "edge_bucket": _edge_bucket(float(row[8]) if row[8] is not None else None),
        }
        if item["status"] == "closed":
            closed.append(item)
        elif item["status"] == "open":
            open_rows.append(item)

    def _group(rows: list[dict[str, Any]], field: str) -> dict[str, Any]:
        values = sorted({str(row[field]) for row in rows})
        return {value: perf([row for row in rows if str(row[field]) == value]) for value in values}

    city_rows = []
    for city in sorted({row["city"] for row in closed}):
        stats = perf([row for row in closed if row["city"] == city])
        stats["city"] = city
        city_rows.append(stats)
    city_rows.sort(key=lambda row: (float(row["pnl"]), row["closed"]))

    open_exposure_by_lead = defaultdict(float)
    open_exposure_by_tier = defaultdict(float)
    for row in open_rows:
        open_exposure_by_lead[row["lead"]] += row["cost_basis"]
        open_exposure_by_tier[row["tier"]] += row["cost_basis"]

    return {
        "overall": perf(closed),
        "by_lead": _group(closed, "lead"),
        "by_tier": _group(closed, "tier"),
        "by_edge": _group(closed, "edge_bucket"),
        "top_winners": list(reversed(city_rows[-15:])),
        "top_losers": city_rows[:15],
        "open_exposure": {
            "total": round(sum(row["cost_basis"] for row in open_rows), 2),
            "positions": len(open_rows),
            "by_lead": {
                lead: round(value, 2) for lead, value in sorted(open_exposure_by_lead.items())
            },
            "by_tier": {
                tier: round(value, 2) for tier, value in sorted(open_exposure_by_tier.items())
            },
        },
    }


def _score_candidate(
    *,
    city: str,
    market_date: str,
    bucket: str,
    signal_source: str,
    lead_hours: int,
    entry_price: float,
    size_usd: float,
    edge: float,
    xgb_confirmed: int | None,
    xgb_disagree: int | None,
    max_temp: float,
) -> SimRow | None:
    lo, hi = _parse_short_bucket(bucket)
    if lo == 0 and hi == 0:
        return None
    lead = _lead_label(lead_hours)
    if lead not in {"D1", "D2"}:
        return None
    if entry_price <= 0.0 or entry_price >= 1.0:
        return None
    if v2cfg.live_entry_band(entry_price) in v2cfg.live_no_blocked_entry_bands_for_lead(lead_hours):
        return None
    abs_edge = abs(edge)
    if lead == "D1":
        if abs_edge < v2cfg.V2_D1_NO_MIN_EDGE:
            return None
        if signal_source == "ols":
            if xgb_confirmed != 1 or (xgb_disagree or 0) != 0:
                return None
        elif signal_source == "xgb":
            if not v2cfg.V2_XGB_LIVE_PILOT_ENABLED:
                return None
            size_usd = round(
                min(size_usd * v2cfg.V2_XGB_LIVE_SIZE_MULTIPLIER, v2cfg.V2_XGB_LIVE_MAX_SIZE_USD),
                2,
            )
        else:
            return None
    else:
        if signal_source != "ols":
            return None
        if abs_edge < v2cfg.V2_D2_NO_MIN_EDGE:
            return None
        if v2cfg.V2_D2_NO_REQUIRE_XGB_CONFIRM and (xgb_confirmed != 1 or (xgb_disagree or 0) != 0):
            return None

    bucket_hit = _actual_in_bucket(float(max_temp), lo, hi)
    no_won = not bucket_hit
    pnl = (size_usd / entry_price) * (1.0 - entry_price) if no_won else -size_usd
    return SimRow(
        city=city,
        market_date=market_date,
        lead=lead,
        signal_source=signal_source,
        entry_price=entry_price,
        size_usd=size_usd,
        pnl=pnl,
        won=no_won,
        tier=_tier(entry_price),
        edge_bucket=_edge_bucket(edge),
    )


def collect_counterfactual_all_city_rankings(since: str, top_n: int = 15) -> dict[str, Any]:
    conn = connect_readonly_tier("trading")
    conn.row_factory = None
    rows = conn.execute(
        """
        WITH resolved AS (
            SELECT s.id, s.city, s.market_date, s.bucket, LOWER(COALESCE(s.signal_source, '')) AS signal_source,
                   s.lead_hours, s.mkt_prob, s.size_usd, s.edge, s.xgb_confirmed, s.xgb_disagree,
                   w.max_temp,
                   ROW_NUMBER() OVER (
                       PARTITION BY s.city, s.market_date, s.bucket, s.side, LOWER(COALESCE(s.signal_source, '')), s.lead_hours
                       ORDER BY datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(s.ts, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', '')) DESC,
                                s.id DESC
                   ) AS rn
            FROM v2_signals s
            JOIN wu_daily w ON w.city = s.city AND w.date = s.market_date
            WHERE s.market_date >= date(?)
              AND s.side = 'NO'
              AND s.lead_hours BETWEEN 12 AND 48
              AND s.mkt_prob IS NOT NULL
              AND s.size_usd IS NOT NULL
              AND s.edge IS NOT NULL
        )
        SELECT id, city, market_date, bucket, signal_source, lead_hours, mkt_prob,
               size_usd, edge, xgb_confirmed, xgb_disagree, max_temp
        FROM resolved
        WHERE rn = 1
        ORDER BY market_date, city, bucket, signal_source
        """,
        [since],
    ).fetchall()
    conn.close()

    d1_candidates: dict[tuple[str, str, str], SimRow] = {}
    d2_candidates: list[SimRow] = []
    for row in rows:
        lead_hours = int(row[5])
        entry_price = 1.0 - float(row[6])
        scored = _score_candidate(
            city=row[1],
            market_date=row[2],
            bucket=row[3],
            signal_source=row[4],
            lead_hours=lead_hours,
            entry_price=entry_price,
            size_usd=float(row[7] or 0.0),
            edge=float(row[8] or 0.0),
            xgb_confirmed=row[9],
            xgb_disagree=row[10],
            max_temp=float(row[11]),
        )
        if scored is None:
            continue
        if scored.lead == "D1":
            key = (scored.city, scored.market_date, row[3])
            if scored.signal_source == "ols":
                d1_candidates[key] = scored
            else:
                d1_candidates.setdefault(key, scored)
        else:
            d2_candidates.append(scored)

    def _group_city(rows: Iterable[SimRow]) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            groups[row.city].append(
                {
                    "market_date": row.market_date,
                    "pnl": row.pnl,
                    "cost_basis": row.size_usd,
                }
            )
        out = []
        for city, city_rows in groups.items():
            stats = perf(city_rows)
            stats["city"] = city
            out.append(stats)
        out.sort(key=lambda row: (float(row["pnl"]), row["closed"]))
        return out

    d1_rows = list(d1_candidates.values())
    d1_perf_rows = _group_city(d1_rows)
    d2_perf_rows = _group_city(d2_candidates)
    # Counterfactual: if D2 did require same-key XGB confirmation, retain only rows
    # whose source is OLS and whose original signal carried confirmation.
    d2_confirmed_rows = []
    for row in rows:
        lead_hours = int(row[5])
        if _lead_label(lead_hours) != "D2":
            continue
        if row[4] != "ols" or row[9] != 1 or (row[10] or 0) != 0:
            continue
        entry_price = 1.0 - float(row[6])
        scored = _score_candidate(
            city=row[1],
            market_date=row[2],
            bucket=row[3],
            signal_source=row[4],
            lead_hours=lead_hours,
            entry_price=entry_price,
            size_usd=float(row[7] or 0.0),
            edge=float(row[8] or 0.0),
            xgb_confirmed=row[9],
            xgb_disagree=row[10],
            max_temp=float(row[11]),
        )
        if scored is not None:
            d2_confirmed_rows.append(scored)
    d2_confirmed_perf = perf(
        [
            {"market_date": row.market_date, "pnl": row.pnl, "cost_basis": row.size_usd}
            for row in d2_confirmed_rows
        ]
    )

    return {
        "D1": {
            "overall": perf(
                [
                    {"market_date": row.market_date, "pnl": row.pnl, "cost_basis": row.size_usd}
                    for row in d1_rows
                ]
            ),
            "top_cities": list(reversed(d1_perf_rows[-top_n:])),
            "bottom_cities": d1_perf_rows[:top_n],
        },
        "D2": {
            "overall": perf(
                [
                    {"market_date": row.market_date, "pnl": row.pnl, "cost_basis": row.size_usd}
                    for row in d2_candidates
                ]
            ),
            "top_cities": list(reversed(d2_perf_rows[-top_n:])),
            "bottom_cities": d2_perf_rows[:top_n],
            "with_xgb_confirm_counterfactual": d2_confirmed_perf,
        },
    }


def build_report_payload(*, window: str, since: str, hours: int, top_n: int) -> dict[str, Any]:
    monitor_summary = collect_monitor(hours)
    success_payload = evaluate_success(monitor_summary)
    with connect_readonly_tier("trading") as conn:
        conn.row_factory = sqlite3.Row
        xgb_shadow = collect_xgb_shadow_coverage(conn, hours)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window": window,
        "since": since,
        "policy_notes": current_policy_notes(),
        "monitor": {
            "passed": success_payload["passed"],
            "open_exposure_total": monitor_summary["risk"]["open_exposure_total"],
            "same_key_cap_pressure": monitor_summary["orders"].get("same_key_cap_pressure", {}),
            "reject_reasons": monitor_summary["orders"].get("reject_reasons", [])[:10],
        },
        "live_no_performance": collect_live_no_performance(since),
        "all_city_counterfactual": collect_counterfactual_all_city_rankings(since, top_n=top_n),
        "xgb_shadow_coverage": xgb_shadow,
    }


def render_markdown(payload: dict[str, Any]) -> str:
    live = payload["live_no_performance"]
    counter = payload["all_city_counterfactual"]
    lines = [
        "# NO Gate Analytics",
        "",
        f"- Generated: {payload['generated_at']}",
        f"- Window: {payload['window']}",
        f"- Since: {payload['since']}",
        "",
        "## Tightened Policy",
        "",
    ]
    lines.extend(f"- {note}" for note in payload["policy_notes"])

    lines.extend(
        [
            "",
            "## Current Monitor",
            "",
            "| Check | Value |",
            "|---|---:|",
            f"| Success gate | {payload['monitor']['passed']} |",
            f"| Open exposure | {_fmt_money(payload['monitor']['open_exposure_total'])} |",
            f"| Same-key cap pressure orders | {payload['monitor']['same_key_cap_pressure'].get('orders', 0)} |",
            f"| Same-key cap pressure notional | {_fmt_money(payload['monitor']['same_key_cap_pressure'].get('notional', 0.0))} |",
            "",
            "## Live NO Performance",
            "",
            "| Slice | Closed | Dates | PF | P&L | ROI |",
            "|---|---:|---:|---:|---:|---:|",
            f"| Overall | {live['overall']['closed']} | {live['overall']['resolved_dates']} | {_format_pf(live['overall']['pf'])} | {_fmt_money(live['overall']['pnl'])} | {_fmt_pct(live['overall']['roi'])} |",
        ]
    )
    for lead, stats in live["by_lead"].items():
        lines.append(
            f"| {lead} | {stats['closed']} | {stats['resolved_dates']} | {_format_pf(stats['pf'])} | {_fmt_money(stats['pnl'])} | {_fmt_pct(stats['roi'])} |"
        )

    lines.extend(
        [
            "",
            "## Live NO By Tier",
            "",
            "| Tier | Closed | Dates | PF | P&L | ROI |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for tier, stats in live["by_tier"].items():
        lines.append(
            f"| {tier} | {stats['closed']} | {stats['resolved_dates']} | {_format_pf(stats['pf'])} | {_fmt_money(stats['pnl'])} | {_fmt_pct(stats['roi'])} |"
        )

    lines.extend(
        [
            "",
            "## Live NO By Edge Bucket",
            "",
            "| Edge | Closed | Dates | PF | P&L | ROI |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for bucket, stats in live["by_edge"].items():
        lines.append(
            f"| {bucket} | {stats['closed']} | {stats['resolved_dates']} | {_format_pf(stats['pf'])} | {_fmt_money(stats['pnl'])} | {_fmt_pct(stats['roi'])} |"
        )

    lines.extend(["", "## Open NO Exposure", "", "| Slice | Value |", "|---|---:|"])
    lines.append(f"| Total open cost basis | {_fmt_money(live['open_exposure']['total'])} |")
    lines.append(f"| Open positions | {live['open_exposure']['positions']} |")
    for lead, value in live["open_exposure"]["by_lead"].items():
        lines.append(f"| Open {lead} | {_fmt_money(value)} |")
    for tier, value in live["open_exposure"]["by_tier"].items():
        lines.append(f"| Open {tier} | {_fmt_money(value)} |")

    for lead in ["D1", "D2"]:
        lines.extend(
            [
                "",
                f"## Counterfactual All-City {lead}",
                "",
                "| City | Closed | Dates | PF | P&L | ROI |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for row in counter[lead]["top_cities"]:
            lines.append(
                f"| {row['city']} | {row['closed']} | {row['resolved_dates']} | {_format_pf(row['pf'])} | {_fmt_money(row['pnl'])} | {_fmt_pct(row['roi'])} |"
            )
        if lead == "D2":
            confirm = counter[lead]["with_xgb_confirm_counterfactual"]
            lines.extend(
                [
                    "",
                    f"D2 with XGB confirmation counterfactual: closed={confirm['closed']}, dates={confirm['resolved_dates']}, PF={_format_pf(confirm['pf'])}, P&L={_fmt_money(confirm['pnl'])}, ROI={_fmt_pct(confirm['roi'])}",
                ]
            )

    lines.extend(
        [
            "",
            "## XGB Shadow Coverage",
            "",
            "| Lead | OLS keys | XGB keys | Match | Coverage | Missing XGB |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for row in payload["xgb_shadow_coverage"]["leads"]:
        lines.append(
            f"| {row['lead_label']} | {row['ols_signal_keys']} | {row['xgb_signal_keys']} | {row['matched_signal_keys']} | {_fmt_pct(row['shadow_coverage_ratio'])} | {row['ols_without_xgb_keys']} |"
        )
    return "\n".join(lines) + "\n"


def write_outputs(payload: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    md_path = output_dir / f"no_gate_analytics_{stamp}.md"
    json_path = output_dir / f"no_gate_analytics_{stamp}.json"
    md_path.write_text(render_markdown(payload), encoding="utf-8")
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return md_path, json_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the recurring NO Gate Analytics report.")
    parser.add_argument("--window", default="tightened_gates", choices=sorted(WINDOW_PRESETS))
    parser.add_argument("--since")
    parser.add_argument("--hours", type=int, default=168)
    parser.add_argument("--top-n", type=int, default=15)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    window, since = resolve_window(args.window, args.since)
    payload = build_report_payload(window=window, since=since, hours=args.hours, top_n=args.top_n)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render_markdown(payload))

    if args.output_dir:
        md_path, json_path = write_outputs(payload, args.output_dir)
        print(f"Wrote {md_path}")
        print(f"Wrote {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
