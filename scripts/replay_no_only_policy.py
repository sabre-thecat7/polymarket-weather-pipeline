"""Replay the Apr 29 NO-only live BUY policy against resolved V2 signals.

This is the NR-6 exact-policy check for the live roster/routing rebalance.
It scores resolved NO signal-ledger rows for selected lead horizons
for the current live city roster,
dedupes to the latest signal per city/date/bucket/source, and reports the
implemented live policy plus the optional XGB pilot sleeve.

Usage:
    python -m scripts.replay_no_only_policy
    python -m scripts.replay_no_only_policy --output-dir reports
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from db_router import get_conn
from v2 import config as v2cfg
from v2.bucket_calibrator import _actual_in_bucket, _parse_short_bucket

POST_EPOCH_DATE = "2026-04-07"


@dataclass(frozen=True)
class ReplayRow:
    signal_id: int
    city: str
    market_date: str
    bucket: str
    side: str
    signal_source: str
    lead_hours: int
    entry_price: float
    size_usd: float
    pnl: float
    won: bool
    xgb_confirmed: int | None
    xgb_disagree: int | None

    @property
    def key(self) -> tuple[str, str, str, str, int]:
        return (self.city, self.market_date, self.bucket, self.side, self.lead_hours)

    @property
    def price_band(self) -> str:
        return entry_band(self.entry_price)


def entry_band(entry_price: float) -> str:
    if entry_price < 0.50:
        return "<50c"
    if entry_price < 0.70:
        return "50-70c"
    if entry_price < 0.85:
        return "70-85c"
    return "85c+"


def profit_factor(gross_profit: float, gross_loss: float) -> float | None:
    if gross_loss > 0:
        return gross_profit / gross_loss
    if gross_profit > 0:
        return math.inf
    return None


def summarize(rows: list[ReplayRow]) -> dict[str, object]:
    gross_profit = sum(row.pnl for row in rows if row.pnl > 0)
    gross_loss = sum(abs(row.pnl) for row in rows if row.pnl < 0)
    cost = sum(row.size_usd for row in rows)
    pnl = gross_profit - gross_loss
    wins = sum(1 for row in rows if row.won)
    count = len(rows)
    resolved_dates = len({row.market_date for row in rows})
    return {
        "n": count,
        "resolved_dates": resolved_dates,
        "cities": len({row.city for row in rows}),
        "wins": wins,
        "win_rate": wins / count if count else None,
        "pnl": pnl,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": profit_factor(gross_profit, gross_loss),
        "cost_basis": cost,
        "roi": pnl / cost if cost else None,
    }


def _score_signal(row, *, cap_xgb: bool) -> ReplayRow | None:
    lo, hi = _parse_short_bucket(row["bucket"])
    if lo == 0 and hi == 0:
        return None

    entry_price = 1.0 - float(row["mkt_prob"])
    if entry_price <= 0.0 or entry_price >= 1.0:
        return None

    signal_source = str(row["signal_source"] or "ols").lower()
    size_usd = float(row["size_usd"] or 0.0)
    if signal_source == "xgb" and cap_xgb:
        size_usd = round(
            min(
                size_usd * v2cfg.V2_XGB_LIVE_SIZE_MULTIPLIER,
                v2cfg.V2_XGB_LIVE_MAX_SIZE_USD,
            ),
            2,
        )

    bucket_hit = _actual_in_bucket(float(row["max_temp"]), lo, hi)
    no_won = not bucket_hit
    pnl = (size_usd / entry_price) * (1.0 - entry_price) if no_won else -size_usd
    return ReplayRow(
        signal_id=int(row["id"]),
        city=row["city"],
        market_date=row["market_date"],
        bucket=row["bucket"],
        side="NO",
        signal_source=signal_source,
        lead_hours=int(row["lead_hours"]),
        entry_price=entry_price,
        size_usd=size_usd,
        pnl=pnl,
        won=no_won,
        xgb_confirmed=row["xgb_confirmed"],
        xgb_disagree=row["xgb_disagree"],
    )


def load_resolved_no_rows(
    epoch: str = POST_EPOCH_DATE,
    lead_hours: tuple[int, ...] = (24,),
) -> list[ReplayRow]:
    live_cities = sorted(v2cfg.V2_LIVE_ALLOCATIONS)
    conn = get_conn("trading")
    conn.row_factory = None
    if not lead_hours:
        return []
    lead_hours = tuple(sorted(set(lead_hours)))
    lead_placeholders = ", ".join("?" for _ in lead_hours)
    params: list[object] = [epoch, *lead_hours, json.dumps(live_cities)]
    try:
        rows = conn.execute(
            """
            WITH resolved AS (
                SELECT s.*, w.max_temp,
                       ROW_NUMBER() OVER (
                           PARTITION BY s.city, s.market_date, s.bucket, s.side, s.signal_source
                           ORDER BY datetime(REPLACE(REPLACE(s.ts, 'T', ' '), '+00:00', '')) DESC,
                                    s.id DESC
                       ) AS rn
                FROM v2_signals s
                JOIN wu_daily w ON w.city = s.city AND w.date = s.market_date
                WHERE s.market_date >= ?
                  AND s.lead_hours IN ({})
                  AND s.side = 'NO'
                  AND s.city IN (SELECT value FROM json_each(?))
                  AND s.mkt_prob IS NOT NULL
                  AND s.size_usd IS NOT NULL
            )
            SELECT id, city, market_date, bucket, side, signal_source, mkt_prob, lead_hours,
                   size_usd, xgb_confirmed, xgb_disagree, max_temp
            FROM resolved
            WHERE rn = 1
            ORDER BY market_date, city, bucket, signal_source
            """.format(lead_placeholders),
            params,
        ).fetchall()
    finally:
        conn.close()

    columns = [
        "id",
        "city",
        "market_date",
        "bucket",
        "side",
        "signal_source",
        "mkt_prob",
        "lead_hours",
        "size_usd",
        "xgb_confirmed",
        "xgb_disagree",
        "max_temp",
    ]
    scored: list[ReplayRow] = []
    for raw_row in rows:
        row = dict(zip(columns, raw_row, strict=True))
        scored_row = _score_signal(row, cap_xgb=True)
        if scored_row is not None:
            scored.append(scored_row)
    return scored


def policy_slices(rows: list[ReplayRow]) -> dict[str, list[ReplayRow]]:
    ols_confirmed = [
        row
        for row in rows
        if row.signal_source == "ols"
        and row.xgb_confirmed == 1
        and (row.xgb_disagree or 0) == 0
        and row.price_band != "70-85c"
    ]
    xgb_pilot = [row for row in rows if row.signal_source == "xgb" and row.price_band != "70-85c"]

    combined_by_key: dict[tuple[str, str, str, str, int], ReplayRow] = {}
    for row in ols_confirmed:
        combined_by_key[row.key] = row
    for row in xgb_pilot:
        combined_by_key.setdefault(row.key, row)

    return {
        "ols_confirmed_no_xgb_additive": ols_confirmed,
        "xgb_d1_no_capped_additive": xgb_pilot,
        "active_live_ols_confirmed_plus_capped_xgb": list(combined_by_key.values()),
    }


def grouped_summary(rows: list[ReplayRow], field: str) -> dict[str, dict[str, object]]:
    groups: dict[str, list[ReplayRow]] = {}
    for row in rows:
        if field == "price_band":
            key = row.price_band
        else:
            key = str(getattr(row, field))
        groups.setdefault(key, []).append(row)
    return {key: summarize(group_rows) for key, group_rows in sorted(groups.items())}


def collect_replay(
    epoch: str = POST_EPOCH_DATE,
    lead_hours: tuple[int, ...] = (24,),
) -> dict[str, object]:
    rows = load_resolved_no_rows(epoch, lead_hours=lead_hours)
    slices = policy_slices(rows)
    policies = {name: summarize(policy_rows) for name, policy_rows in slices.items()}
    combined = slices["active_live_ols_confirmed_plus_capped_xgb"]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "epoch": epoch,
        "live_cities": sorted(v2cfg.V2_LIVE_ALLOCATIONS),
        "all_resolved_no_rows": summarize(rows),
        "policies": policies,
        "combined_by_city": grouped_summary(combined, "city"),
        "combined_by_price_band": grouped_summary(combined, "price_band"),
        "combined_by_source": grouped_summary(combined, "signal_source"),
        "gate": {
            "min_resolved_dates": 6,
            "min_profit_factor": 1.5,
            "ols_confirmed_pass": (
                policies["ols_confirmed_no_xgb_additive"]["resolved_dates"] >= 6
                and (policies["ols_confirmed_no_xgb_additive"]["profit_factor"] or 0) >= 1.5
            ),
            "active_live_pass": (
                policies["active_live_ols_confirmed_plus_capped_xgb"]["resolved_dates"] >= 6
                and (policies["active_live_ols_confirmed_plus_capped_xgb"]["profit_factor"] or 0)
                >= 1.5
            ),
        },
    }


def _fmt_money(value: object) -> str:
    return f"${float(value):+,.2f}"


def _fmt_pct(value: object) -> str:
    return "n/a" if value is None else f"{float(value) * 100:.1f}%"


def _fmt_pf(value: object) -> str:
    if value is None:
        return "n/a"
    if value == math.inf:
        return "inf"
    return f"{float(value):.2f}"


def render_markdown(summary: dict[str, object]) -> str:
    policies = summary["policies"]
    gate = summary["gate"]
    lines = [
        "# NO-Only D-1/D-2 Policy Replay",
        "",
        f"Generated: {summary['generated_at']}",
        f"Epoch: `{summary['epoch']}`",
        "",
        "## Gate Result",
        "",
        f"- Active live posture pass: `{gate['active_live_pass']}`",
        f"- OLS-confirmed rollback pass: `{gate['ols_confirmed_pass']}`",
        f"- Gate: resolved dates >= {gate['min_resolved_dates']} and PF >= {gate['min_profit_factor']}",
        "",
        "## Policy Summary",
        "",
        "| Policy | N | Dates | Cities | WR | PF | P&L | ROI |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, row in policies.items():
        lines.append(
            f"| {name} | {row['n']} | {row['resolved_dates']} | {row['cities']} | "
            f"{_fmt_pct(row['win_rate'])} | {_fmt_pf(row['profit_factor'])} | "
            f"{_fmt_money(row['pnl'])} | {_fmt_pct(row['roi'])} |"
        )

    lines.extend(
        [
            "",
            "## Combined Policy By Price Band",
            "",
            "| Band | N | Dates | WR | PF | P&L | ROI |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for band, row in summary["combined_by_price_band"].items():
        lines.append(
            f"| {band} | {row['n']} | {row['resolved_dates']} | {_fmt_pct(row['win_rate'])} | "
            f"{_fmt_pf(row['profit_factor'])} | {_fmt_money(row['pnl'])} | {_fmt_pct(row['roi'])} |"
        )

    lines.extend(
        [
            "",
            "## Combined Policy By Source",
            "",
            "| Source | N | Dates | WR | PF | P&L | ROI |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for source, row in summary["combined_by_source"].items():
        lines.append(
            f"| {source} | {row['n']} | {row['resolved_dates']} | {_fmt_pct(row['win_rate'])} | "
            f"{_fmt_pf(row['profit_factor'])} | {_fmt_money(row['pnl'])} | {_fmt_pct(row['roi'])} |"
        )

    lines.extend(
        [
            "",
            "## Combined Policy By City",
            "",
            "| City | N | Dates | WR | PF | P&L | ROI |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    by_city = sorted(
        summary["combined_by_city"].items(),
        key=lambda item: (item[1]["profit_factor"] or 0, item[1]["pnl"]),
        reverse=True,
    )
    for city, row in by_city:
        lines.append(
            f"| {city} | {row['n']} | {row['resolved_dates']} | {_fmt_pct(row['win_rate'])} | "
            f"{_fmt_pf(row['profit_factor'])} | {_fmt_money(row['pnl'])} | {_fmt_pct(row['roi'])} |"
        )

    lines.extend(
        [
            "",
            "## Notes",
            "",
            "- Uses latest resolved D-1 NO signal per city/date/bucket/source from `v2_signals`.",
            "- Scores against `wu_daily.max_temp` with native-unit bucket parsing.",
            "- OLS requires `xgb_confirmed=1` and `xgb_disagree=0`.",
            "- The NO `70-85c` entry band is excluded for all live BUY candidates.",
            "- XGB pilot rows use `V2_XGB_LIVE_SIZE_MULTIPLIER` and `V2_XGB_LIVE_MAX_SIZE_USD` sizing controls.",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epoch", default=POST_EPOCH_DATE)
    parser.add_argument(
        "--lead-hours",
        default="24",
        help="Comma-separated lead-hours to include (default: 24). Use 24,48 for D-1/D-2 replay.",
    )
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)

    requested_leads = tuple(
        int(item.strip()) for item in args.lead_hours.split(",") if item.strip()
    )

    summary = collect_replay(args.epoch, lead_hours=requested_leads)
    markdown = render_markdown(summary)
    print(markdown)

    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        md_path = args.output_dir / f"no_only_policy_replay_{stamp}.md"
        json_path = args.output_dir / f"no_only_policy_replay_{stamp}.json"
        md_path.write_text(markdown)
        json_path.write_text(json.dumps(summary, indent=2, default=str) + "\n")
        print(f"Wrote {md_path}")
        print(f"Wrote {json_path}")

    gate = summary["gate"]
    return 0 if gate["active_live_pass"] and gate["ols_confirmed_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
