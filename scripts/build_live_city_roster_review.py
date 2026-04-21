"""Build the Apr 22 live-city roster review artifact."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db_router import get_conn  # noqa: E402
from models.signals import _is_international  # noqa: E402
from v2 import config as v2cfg  # noqa: E402

MIN_DECISION_DATES = 10
MIN_DECISION_TRADES = 20
UNDERPERFORM_PF = 1.0
REPLACEMENT_MIN_PF = 1.2
CLEAR_PF_DELTA = 0.4
CLEAR_PNL_DELTA = 50.0


@dataclass
class CityMetrics:
    city: str
    mode: str
    trades: int = 0
    dates: int = 0
    wins: int = 0
    gross_win: float = 0.0
    gross_loss: float = 0.0
    pnl: float = 0.0
    avg_entry: float = 0.0
    avg_cost_basis: float = 0.0
    yes_trades: int = 0
    yes_pnl: float = 0.0
    no_trades: int = 0
    no_pnl: float = 0.0
    configured_live_allocation: float | None = None
    active_tier: str | None = None
    active_allocation: float | None = None
    recommended_tier: str | None = None
    recommended_allocation: float | None = None
    recommended_action: str | None = None

    @property
    def pf(self) -> float | None:
        if self.gross_loss == 0:
            return None if self.gross_win == 0 else float("inf")
        return self.gross_win / self.gross_loss

    @property
    def wr(self) -> float:
        return self.wins / self.trades if self.trades else 0.0

    @property
    def decision_grade(self) -> bool:
        return self.trades >= MIN_DECISION_TRADES and self.dates >= MIN_DECISION_DATES

    @property
    def intl(self) -> bool:
        return _is_international(self.city)


@dataclass
class RosterAction:
    remove_city: str
    add_city: str
    allocation: float
    incumbent_pf: float | None
    candidate_pf: float | None
    incumbent_pnl: float
    candidate_pnl: float
    incumbent_dates: int
    candidate_dates: int
    incumbent_trades: int
    candidate_trades: int
    reason: str


def _format_money(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}"


def _format_pf(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value == float("inf"):
        return "inf"
    return f"{value:.2f}"


def _format_pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.{digits}f}%"


def _latest_governance_package(output_dir: Path) -> Path:
    matches = sorted(output_dir.glob("apr22_governance_package_*.json"))
    if not matches:
        raise FileNotFoundError("No Apr 22 governance package JSON artifacts found")
    return matches[-1]


def _load_governance_package(path: Path | None, output_dir: Path) -> tuple[Path, dict]:
    package_path = path or _latest_governance_package(output_dir)
    return package_path, json.loads(package_path.read_text(encoding="utf-8"))


def _load_city_metrics(epoch: str) -> dict[tuple[str, str], CityMetrics]:
    conn = get_conn("trading")
    try:
        rows = conn.execute(
            """
            SELECT p.city,
                   p.mode,
                   COUNT(*) AS trades,
                   COUNT(DISTINCT p.market_date) AS dates,
                   SUM(CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END) AS wins,
                   SUM(CASE WHEN p.pnl > 0 THEN p.pnl ELSE 0 END) AS gross_win,
                   ABS(SUM(CASE WHEN p.pnl < 0 THEN p.pnl ELSE 0 END)) AS gross_loss,
                   SUM(p.pnl) AS pnl,
                   AVG(COALESCE(p.entry_price, 0)) AS avg_entry,
                   AVG(COALESCE(p.cost_basis, 0)) AS avg_cost_basis
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'closed'
              AND p.market_date >= ?
              AND o.lead_hours <= ?
            GROUP BY p.city, p.mode
            """,
            [epoch, v2cfg.V2_LIVE_MAX_LEAD_HOURS],
        ).fetchall()

        metrics: dict[tuple[str, str], CityMetrics] = {}
        for row in rows:
            metrics[(row[0], row[1])] = CityMetrics(
                city=row[0],
                mode=row[1],
                trades=int(row[2] or 0),
                dates=int(row[3] or 0),
                wins=int(row[4] or 0),
                gross_win=float(row[5] or 0.0),
                gross_loss=float(row[6] or 0.0),
                pnl=float(row[7] or 0.0),
                avg_entry=float(row[8] or 0.0),
                avg_cost_basis=float(row[9] or 0.0),
                configured_live_allocation=v2cfg.V2_LIVE_ALLOCATIONS.get(row[0]),
            )

        side_rows = conn.execute(
            """
            SELECT p.city,
                   p.mode,
                   p.side,
                   COUNT(*) AS trades,
                   SUM(p.pnl) AS pnl
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'closed'
              AND p.market_date >= ?
              AND o.lead_hours <= ?
            GROUP BY p.city, p.mode, p.side
            """,
            [epoch, v2cfg.V2_LIVE_MAX_LEAD_HOURS],
        ).fetchall()
        for city, mode, side, trades, pnl in side_rows:
            metric = metrics[(city, mode)]
            if side == "YES":
                metric.yes_trades = int(trades or 0)
                metric.yes_pnl = float(pnl or 0.0)
            elif side == "NO":
                metric.no_trades = int(trades or 0)
                metric.no_pnl = float(pnl or 0.0)

        try:
            tier_rows = conn.execute(
                """
                SELECT city,
                       active_tier,
                       active_allocation,
                       recommended_tier,
                       recommended_allocation,
                       recommended_action
                FROM city_tier_state
                """
            ).fetchall()
        except sqlite3.OperationalError:
            tier_rows = []

        for (
            city,
            active_tier,
            active_alloc,
            recommended_tier,
            recommended_alloc,
            recommended_action,
        ) in tier_rows:
            metric = metrics.get((city, "dry"))
            if metric is None:
                continue
            metric.active_tier = active_tier
            metric.active_allocation = float(active_alloc) if active_alloc is not None else None
            metric.recommended_tier = recommended_tier
            metric.recommended_allocation = (
                float(recommended_alloc) if recommended_alloc is not None else None
            )
            metric.recommended_action = recommended_action
    finally:
        conn.close()
    return metrics


def _metric_or_stub(
    metrics: dict[tuple[str, str], CityMetrics], city: str, mode: str
) -> CityMetrics:
    metric = metrics.get((city, mode))
    if metric is not None:
        return metric
    return CityMetrics(
        city=city,
        mode=mode,
        configured_live_allocation=v2cfg.V2_LIVE_ALLOCATIONS.get(city),
    )


def recommend_roster_actions(
    live_metrics: list[CityMetrics],
    shadow_metrics: list[CityMetrics],
) -> list[RosterAction]:
    underperformers = sorted(
        [
            metric
            for metric in live_metrics
            if metric.decision_grade
            and metric.pf is not None
            and (metric.pf < UNDERPERFORM_PF or metric.pnl < 0)
        ],
        key=lambda metric: (metric.pf if metric.pf is not None else -1.0, metric.pnl, metric.city),
    )
    candidates = sorted(
        [
            metric
            for metric in shadow_metrics
            if metric.intl
            and metric.decision_grade
            and metric.pf is not None
            and metric.pf >= REPLACEMENT_MIN_PF
            and metric.pnl > 0
        ],
        key=lambda metric: (metric.pf if metric.pf is not None else -1.0, metric.pnl, metric.city),
        reverse=True,
    )

    actions: list[RosterAction] = []
    used_candidates: set[str] = set()
    for incumbent in underperformers:
        for candidate in candidates:
            if candidate.city in used_candidates:
                continue
            incumbent_pf = incumbent.pf or 0.0
            candidate_pf = candidate.pf or 0.0
            if candidate_pf - incumbent_pf < CLEAR_PF_DELTA:
                continue
            if candidate.pnl - incumbent.pnl < CLEAR_PNL_DELTA:
                continue
            allocation = incumbent.configured_live_allocation or 0.0
            actions.append(
                RosterAction(
                    remove_city=incumbent.city,
                    add_city=candidate.city,
                    allocation=allocation,
                    incumbent_pf=incumbent.pf,
                    candidate_pf=candidate.pf,
                    incumbent_pnl=incumbent.pnl,
                    candidate_pnl=candidate.pnl,
                    incumbent_dates=incumbent.dates,
                    candidate_dates=candidate.dates,
                    incumbent_trades=incumbent.trades,
                    candidate_trades=candidate.trades,
                    reason=(
                        f"{candidate.city} clears the decision-grade bar ({candidate.trades} trades / {candidate.dates} dates) "
                        f"and materially outperforms {incumbent.city} on post-epoch dry PF and P&L"
                    ),
                )
            )
            used_candidates.add(candidate.city)
            break
    return actions


def _recommended_roster(actions: list[RosterAction]) -> dict[str, float]:
    roster = dict(v2cfg.V2_LIVE_ALLOCATIONS)
    for action in actions:
        allocation = roster.pop(action.remove_city, action.allocation)
        roster[action.add_city] = allocation
    return dict(sorted(roster.items(), key=lambda item: (-item[1], item[0])))


def build_live_city_roster_review(
    *,
    output_dir: Path,
    governance_json: Path | None = None,
    epoch: str | None = None,
) -> tuple[Path, Path, dict]:
    epoch = epoch or v2cfg.DRY_EPOCH_DATE
    output_dir.mkdir(parents=True, exist_ok=True)
    governance_path, governance = _load_governance_package(governance_json, output_dir)
    metrics = _load_city_metrics(epoch)

    current_live = [
        _metric_or_stub(metrics, city, "dry")
        for city in sorted(
            v2cfg.V2_LIVE_CITIES, key=lambda item: v2cfg.V2_LIVE_ALLOCATIONS[item], reverse=True
        )
    ]
    shadow_cities = sorted(
        {
            city
            for city, mode in metrics.keys()
            if mode == "dry" and _is_international(city) and city not in v2cfg.V2_LIVE_CITIES
        }
    )
    shadow_metrics = [_metric_or_stub(metrics, city, "dry") for city in shadow_cities]
    live_runtime = {city: _metric_or_stub(metrics, city, "live") for city in v2cfg.V2_LIVE_CITIES}
    actions = recommend_roster_actions(current_live, shadow_metrics)
    recommended_roster = _recommended_roster(actions)

    total_live_dry_pnl = sum(metric.pnl for metric in current_live)
    ranked_live = sorted(current_live, key=lambda metric: metric.pnl, reverse=True)
    top_contributors = []
    for metric in ranked_live[:3]:
        share = None if total_live_dry_pnl == 0 else metric.pnl / total_live_dry_pnl
        top_contributors.append({"city": metric.city, "pnl": metric.pnl, "share": share})

    live_thin_count = sum(
        1
        for city in v2cfg.V2_LIVE_CITIES
        if not _metric_or_stub(metrics, city, "live").decision_grade
    )

    decision = "TARGETED_SWAP" if actions else "HOLD_CURRENT_ROSTER"
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    md_path = output_dir / f"live_city_roster_review_{timestamp}.md"
    json_path = output_dir / f"live_city_roster_review_{timestamp}.json"

    checks = governance["joint_replay"]["checks"]
    alpha = governance["alpha_decay"]["recommendation"]
    segment_actions = governance["segment_actions"]
    no_us_reentry = any(
        row["segment"] == "US D-1 NO" and row["action"] == "SCALE_DOWN_OR_MONITOR"
        for row in segment_actions
    )
    d2_shadow_only = any(row["action"] == "SHADOW_PROMOTE_ONLY" for row in segment_actions)

    lines = [
        "# Apr 22 Live-City Roster Review",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        f"Epoch: {epoch}",
        f"Governance package: `{governance_path}`",
        "",
        "## Governance Constraints",
        "",
        f"- Joint replay status: `{'PASS' if checks['all_pass'] else 'NEEDS_WORK'}`. This review does not widen the live book or increase bankroll while replay concentration risk remains unresolved.",
        f"- Alpha-decay posture: `{alpha}`. Exit-path research does not justify roster churn by itself.",
        f"- US re-entry: `{'BLOCKED' if no_us_reentry else 'NOT_REQUESTED'}`. Keep the book INTL-only.",
        f"- D-2 posture: `{'SHADOW_ONLY' if d2_shadow_only else 'UNCHANGED'}`. Do not use D-2 strength as a live-add argument.",
        f"- Live-only evidence is still thin for `{live_thin_count}/{len(v2cfg.V2_LIVE_CITIES)}` current live cities, so post-epoch dry remains the primary city-selection signal.",
        "",
        "## Current Live Roster",
        "",
        "| City | Alloc | Dry Trades | Dry Dates | Dry PF | Dry P&L | Dry YES / NO P&L | Live Trades | Live Dates | Live PF | Live P&L | Tier State |",
        "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|",
    ]
    for metric in current_live:
        live_metric = live_runtime[metric.city]
        tier_state = metric.recommended_action or metric.active_tier or "n/a"
        lines.append(
            f"| {metric.city} | {(metric.configured_live_allocation or 0.0):.0%} | {metric.trades} | {metric.dates} | {_format_pf(metric.pf)} | {_format_money(metric.pnl)} | "
            f"YES {_format_money(metric.yes_pnl)} / NO {_format_money(metric.no_pnl)} | {live_metric.trades} | {live_metric.dates} | {_format_pf(live_metric.pf)} | {_format_money(live_metric.pnl)} | {tier_state} |"
        )

    lines.extend(
        [
            "",
            "## Best Shadow Candidates",
            "",
            "| City | Dry Trades | Dry Dates | Dry PF | Dry P&L | Dry YES / NO P&L | Tier Signal | Decision |",
            "|---|---:|---:|---:|---:|---|---|---|",
        ]
    )
    shadow_ranked = sorted(
        shadow_metrics,
        key=lambda metric: (
            metric.decision_grade,
            metric.pf if metric.pf is not None else -1.0,
            metric.pnl,
            metric.city,
        ),
        reverse=True,
    )
    swap_targets = {action.add_city: action for action in actions}
    for metric in shadow_ranked[:8]:
        decision_label = "DEFER"
        if metric.city in swap_targets:
            decision_label = (
                f"SWAP_FOR_{swap_targets[metric.city].remove_city.upper().replace(' ', '_')}"
            )
        elif not metric.decision_grade:
            decision_label = "INSUFFICIENT_DATA"
        elif metric.pf is not None and metric.pf < REPLACEMENT_MIN_PF:
            decision_label = "NOT_CLEARLY_BETTER"
        lines.append(
            f"| {metric.city} | {metric.trades} | {metric.dates} | {_format_pf(metric.pf)} | {_format_money(metric.pnl)} | "
            f"YES {_format_money(metric.yes_pnl)} / NO {_format_money(metric.no_pnl)} | {metric.recommended_action or metric.recommended_tier or 'n/a'} | {decision_label} |"
        )

    lines.extend(
        [
            "",
            "## Decision",
            "",
            f"- Review outcome: `{decision}`.",
        ]
    )
    if actions:
        for action in actions:
            lines.append(
                f"- Swap `{action.remove_city}` out for `{action.add_city}` at `{action.allocation:.0%}`. "
                f"{action.remove_city} is decision-grade but sub-baseline (PF {_format_pf(action.incumbent_pf)}, P&L {_format_money(action.incumbent_pnl)}), "
                f"while {action.add_city} is decision-grade and materially stronger (PF {_format_pf(action.candidate_pf)}, P&L {_format_money(action.candidate_pnl)})."
            )
    else:
        lines.append(
            "- Hold the current 15-city roster. No shadow city clears the decision-grade replacement bar strongly enough to justify churn."
        )
    lines.append(
        "- Keep every other current live city unchanged. The evidence does not support a broader re-rank while joint replay remains below its governance gate."
    )
    lines.append(
        "- Do not add US cities and do not promote D-2-driven candidates into the live roster from this review."
    )

    lines.extend(
        [
            "",
            "## Recommended Live Roster",
            "",
        ]
    )
    for city, allocation in recommended_roster.items():
        lines.append(f"- {city}: {allocation:.0%}")

    if top_contributors:
        lines.extend(
            [
                "",
                "## Concentration Notes",
                "",
            ]
        )
        for row in top_contributors:
            share = "n/a" if row["share"] is None else _format_pct(row["share"])
            lines.append(
                f"- {row['city']} contributes {_format_money(row['pnl'])} of current live-roster dry P&L ({share} of total)."
            )

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    payload = {
        "epoch": epoch,
        "governance_json": str(governance_path),
        "decision": decision,
        "joint_replay_all_pass": checks["all_pass"],
        "alpha_decay_recommendation": alpha,
        "no_us_reentry": no_us_reentry,
        "d2_shadow_only": d2_shadow_only,
        "current_live": [
            asdict(metric)
            | {"pf": metric.pf, "wr": metric.wr, "decision_grade": metric.decision_grade}
            for metric in current_live
        ],
        "shadow_candidates": [
            asdict(metric)
            | {"pf": metric.pf, "wr": metric.wr, "decision_grade": metric.decision_grade}
            for metric in shadow_ranked[:8]
        ],
        "actions": [asdict(action) for action in actions],
        "recommended_roster": recommended_roster,
        "top_contributors": top_contributors,
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return md_path, json_path, payload


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build the Apr 22 live-city roster review artifact."
    )
    parser.add_argument("--output-dir", default="reports")
    parser.add_argument("--epoch", default=v2cfg.DRY_EPOCH_DATE)
    parser.add_argument("--governance-json", type=Path, default=None)
    parser.add_argument("--json", action="store_true", help="Print summary JSON to stdout")
    args = parser.parse_args()

    md_path, json_path, payload = build_live_city_roster_review(
        output_dir=Path(args.output_dir),
        governance_json=args.governance_json,
        epoch=args.epoch,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "markdown": str(md_path),
                    "json": str(json_path),
                    "decision": payload["decision"],
                    "actions": payload["actions"],
                    "recommended_roster": payload["recommended_roster"],
                },
                indent=2,
            )
        )
    else:
        print(md_path)
        print(json_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
