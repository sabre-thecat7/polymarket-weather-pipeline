"""Build the unified Apr 22 governance package artifact."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

from scripts.build_p6a_scorecard import (
    POST_EPOCH_LABEL,
    _build_execution_metrics,
    _build_signal_metrics,
    _load_execution_rows,
    _load_signal_rows,
    build_scorecard,
)
from scripts.build_shadow_filter_review import (
    build_shadow_filter_review,
    write_shadow_filter_review,
)
from scripts.joint_replay import collect_joint_replay
from scripts.sim_exit_strategies import compute_stats, load_positions, run_simulation
from v2 import config as v2cfg


def _format_money(value: float) -> str:
    return f"{value:+.2f}"


def _format_pf(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value == float("inf"):
        return "inf"
    return f"{value:.2f}"


def _format_pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


def _detail_lookup(rows: list[dict]) -> dict[tuple[str, str, str, str], dict]:
    return {(row["window"], row["region"], row["lead"], row["side"]): row for row in rows}


def _execution_lookup(rows: list[dict]) -> dict[tuple[str, str, str], dict]:
    return {(row["region"], row["lead"], row["side"]): row for row in rows}


def segment_governance_action(row: dict) -> str:
    if row["gate"] == "KILL CANDIDATE":
        return "KILL_CANDIDATE"
    if row["gate"] == "PROMOTE CANDIDATE" and row["lead"] == "D-2":
        return "SHADOW_PROMOTE_ONLY"
    if row["gate"] == "PROMOTE CANDIDATE":
        return "SCALE_CANDIDATE"
    if row["gate"] == "NEGATIVE / CI OVERLAPS":
        return "SCALE_DOWN_OR_MONITOR"
    return "HOLD"


def alpha_decay_recommendation(delta_pnl: float) -> str:
    return "KEEP_HOLD_BASELINE" if delta_pnl <= 0 else "RESEARCH_FURTHER"


def _alpha_decay_summary(epoch: str) -> dict:
    positions = [
        position
        for position in load_positions(lead_filter="d1")
        if position["market_date"] >= epoch
    ]
    if not positions:
        return {
            "position_count": 0,
            "recommendation": "INSUFFICIENT_DATA",
            "overall": None,
            "intl_yes_lotto": None,
            "d1_no_expensive": None,
        }

    results = run_simulation(positions, strategies=["hold", "D"])

    def _filtered(strategy: str, **filters):
        return [
            row
            for row in results[strategy]
            if all(row.get(key) == value for key, value in filters.items())
        ]

    hold = compute_stats(results["hold"])
    decay = compute_stats(results["alpha_decay"])
    hold = hold or {"pnl": 0.0, "pf": None, "n": 0, "triggered": 0}
    decay = decay or {"pnl": 0.0, "pf": None, "n": 0, "triggered": 0}

    intl_yes_lotto_hold = compute_stats(_filtered("hold", region="INTL", side="YES", tier="lotto"))
    intl_yes_lotto_decay = compute_stats(
        _filtered("alpha_decay", region="INTL", side="YES", tier="lotto")
    )
    d1_no_expensive_hold = compute_stats(_filtered("hold", side="NO", tier="expensive"))
    d1_no_expensive_decay = compute_stats(_filtered("alpha_decay", side="NO", tier="expensive"))

    return {
        "position_count": len(positions),
        "recommendation": alpha_decay_recommendation(decay["pnl"] - hold["pnl"]),
        "overall": {
            "hold": hold,
            "alpha_decay": decay,
            "delta_pnl": round(decay["pnl"] - hold["pnl"], 2),
            "delta_pf": None
            if hold["pf"] is None
            or decay["pf"] is None
            or hold["pf"] == float("inf")
            or decay["pf"] == float("inf")
            else round(decay["pf"] - hold["pf"], 3),
        },
        "intl_yes_lotto": {
            "hold": intl_yes_lotto_hold,
            "alpha_decay": intl_yes_lotto_decay,
            "delta_pnl": None
            if not intl_yes_lotto_hold or not intl_yes_lotto_decay
            else round(intl_yes_lotto_decay["pnl"] - intl_yes_lotto_hold["pnl"], 2),
        },
        "d1_no_expensive": {
            "hold": d1_no_expensive_hold,
            "alpha_decay": d1_no_expensive_decay,
            "delta_pnl": None
            if not d1_no_expensive_hold or not d1_no_expensive_decay
            else round(d1_no_expensive_decay["pnl"] - d1_no_expensive_hold["pnl"], 2),
        },
    }


def _lead_horizon_summary(summary_rows: list[dict], detail_rows: list[dict]) -> list[str]:
    post_summary = [row for row in summary_rows if row["window"] == POST_EPOCH_LABEL]
    summary_lookup = {(row["region"], row["lead"]): row for row in post_summary}
    detail_lookup = _detail_lookup(detail_rows)
    bullets = []

    intl_d1 = summary_lookup.get(("INTL", "D-1"))
    us_d1 = summary_lookup.get(("US", "D-1"))
    intl_d2_no = detail_lookup.get((POST_EPOCH_LABEL, "INTL", "D-2", "NO"))
    us_d1_no = detail_lookup.get((POST_EPOCH_LABEL, "US", "D-1", "NO"))

    if intl_d1:
        bullets.append(
            "INTL D-1 remains baseline-positive: "
            f"flat PnL {_format_money(intl_d1['flat_pnl'])}, PF {_format_pf(intl_d1['pf'])}, "
            f"WR {_format_pct(intl_d1['wr'])}."
        )
    if us_d1:
        bullets.append(
            "US D-1 remains the weak live-relevant lead: "
            f"flat PnL {_format_money(us_d1['flat_pnl'])}, PF {_format_pf(us_d1['pf'])}, "
            f"WR {_format_pct(us_d1['wr'])}."
        )
    if us_d1_no:
        bullets.append(
            "US D-1 NO is still the primary suppression candidate: "
            f"{us_d1_no['signals']} signals across {us_d1_no['dates']} dates, gate `{us_d1_no['gate']}`."
        )
    if intl_d2_no:
        bullets.append(
            "INTL D-2 NO is still strongest in shadow, but remains research-only: "
            f"flat PnL {_format_money(intl_d2_no['flat_pnl'])}, PF {_format_pf(intl_d2_no['pf'])}."
        )
    return bullets


def _segment_actions(detail_rows: list[dict], execution_rows: list[dict]) -> list[dict]:
    execution_lookup = _execution_lookup(execution_rows)
    actions = []
    for row in detail_rows:
        if row["window"] != POST_EPOCH_LABEL or row["side"] == "ALL":
            continue
        action = segment_governance_action(row)
        if action == "HOLD":
            continue
        execution = execution_lookup.get((row["region"], row["lead"], row["side"]))
        actions.append(
            {
                "segment": f"{row['region']} {row['lead']} {row['side']}",
                "action": action,
                "gate": row["gate"],
                "flat_pnl": row["flat_pnl"],
                "pf": row["pf"],
                "signals": row["signals"],
                "dates": row["dates"],
                "execution_pnl": None if execution is None else execution["pnl"],
                "execution_pf": None if execution is None else execution["pf"],
            }
        )
    action_order = {
        "KILL_CANDIDATE": 0,
        "SCALE_DOWN_OR_MONITOR": 1,
        "SCALE_CANDIDATE": 2,
        "SHADOW_PROMOTE_ONLY": 3,
    }
    actions.sort(key=lambda row: (action_order.get(row["action"], 99), row["segment"]))
    return actions


def build_governance_package(
    report_date: str, output_dir: Path, *, epoch: str
) -> tuple[Path, Path, dict]:
    signal_rows = _load_signal_rows(epoch)
    summary_rows, detail_rows = _build_signal_metrics(signal_rows)
    execution_rows = _build_execution_metrics(_load_execution_rows(epoch))

    p6a_md, p6a_csv = build_scorecard(report_date, output_dir)
    shadow_reviews = build_shadow_filter_review(epoch)
    shadow_csv, shadow_md = write_shadow_filter_review(shadow_reviews, output_dir, epoch=epoch)
    replay = collect_joint_replay()
    alpha_decay = _alpha_decay_summary(epoch)
    lead_horizon = _lead_horizon_summary(summary_rows, detail_rows)
    segment_actions = _segment_actions(detail_rows, execution_rows)

    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    md_path = output_dir / f"apr22_governance_package_{timestamp}.md"
    json_path = output_dir / f"apr22_governance_package_{timestamp}.json"

    checks = replay["checks"]
    overall = replay["overall"]
    post_epoch = replay["post_epoch"]
    alpha_overall = alpha_decay["overall"]

    lines = [
        "# Apr 22 Governance Package",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        f"Epoch: {epoch}",
        "",
        "## Artifact Index",
        "",
        f"- P6a scorecard markdown: `{p6a_md}`",
        f"- P6a scorecard CSV: `{p6a_csv}`",
        f"- Shadow filter markdown: `{shadow_md}`",
        f"- Shadow filter CSV: `{shadow_csv}`",
        "- Lead-horizon context: `reports/lead_horizon_review_20260418.md`",
        "- PF path context: `reports/pf_path_review_20260418.md`",
        "",
        "## Joint Replay",
        "",
        f"- Overall PF: `{overall['pf']:.2f}`",
        f"- Overall P&L: `{_format_money(overall['pnl'])}`",
        f"- Without top 10: `{_format_money(replay['without_top'][10])}`",
        f"- Positive dates: `{overall['dates_positive']}/{overall['dates_total']}`",
        f"- Joint replay status: `{'PASS' if checks['all_pass'] else 'NEEDS_WORK'}`",
    ]
    if post_epoch:
        lines.append(
            f"- Post-epoch slice: `{post_epoch['positions']}` positions, `{_format_money(post_epoch['pnl'])}`, "
            f"`{post_epoch['dates_positive']}/{post_epoch['dates_total']}` dates positive"
        )

    lines.extend(
        [
            "",
            "## Alpha Decay",
            "",
            f"- D-1 positions replayed: `{alpha_decay['position_count']}`",
            f"- Recommendation: `{alpha_decay['recommendation']}`",
        ]
    )
    if alpha_overall:
        lines.append(
            f"- Hold vs alpha-decay delta: hold `{_format_money(alpha_overall['hold']['pnl'])}` / PF `{_format_pf(alpha_overall['hold']['pf'])}`, "
            f"alpha `{_format_money(alpha_overall['alpha_decay']['pnl'])}` / PF `{_format_pf(alpha_overall['alpha_decay']['pf'])}`, "
            f"delta `{_format_money(alpha_overall['delta_pnl'])}`"
        )
    intl_yes_lotto = alpha_decay["intl_yes_lotto"]
    if intl_yes_lotto and intl_yes_lotto["delta_pnl"] is not None:
        lines.append(
            f"- INTL YES lotto delta: `{_format_money(intl_yes_lotto['delta_pnl'])}` vs hold baseline"
        )
    d1_no_expensive = alpha_decay["d1_no_expensive"]
    if d1_no_expensive and d1_no_expensive["delta_pnl"] is not None:
        lines.append(
            f"- D-1 NO expensive delta: `{_format_money(d1_no_expensive['delta_pnl'])}` vs hold baseline"
        )

    lines.extend(
        [
            "",
            "## Lead Horizon",
            "",
        ]
    )
    for bullet in lead_horizon:
        lines.append(f"- {bullet}")

    lines.extend(
        [
            "",
            "## Shadow Filters",
            "",
        ]
    )
    for review in shadow_reviews:
        p_value = "n/a" if review.p_value is None else f"{review.p_value:.4f}"
        lines.append(
            f"- `{review.filter_name}` -> `{review.decision}` "
            f"(blocked PF `{_format_pf(review.blocked.pf)}`, passed PF `{_format_pf(review.passed.pf)}`, p=`{p_value}`)"
        )

    lines.extend(
        [
            "",
            "## Segment Kill/Scale",
            "",
            "| Segment | Action | Gate | Flat PnL | PF | Signals | Dates | Dry Execution PnL | Dry Execution PF |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in segment_actions:
        lines.append(
            f"| {row['segment']} | {row['action']} | {row['gate']} | {row['flat_pnl']:+.2f} | {_format_pf(row['pf'])} | "
            f"{row['signals']} | {row['dates']} | "
            f"{'n/a' if row['execution_pnl'] is None else f'{row["execution_pnl"]:+.2f}'} | "
            f"{'n/a' if row['execution_pf'] is None else _format_pf(row['execution_pf'])} |"
        )

    lines.extend(
        [
            "",
            "## Governance Call",
            "",
        ]
    )
    if checks["all_pass"]:
        lines.append(
            "- Joint replay is not blocking the package; the current stack still clears the PF 1.40 replay gate."
        )
    else:
        lines.append(
            "- Joint replay still fails at least one core replay gate; treat scale-up as deferred until concentration risk improves."
        )
    lines.append(
        "- Alpha decay is not a promotion candidate unless the hold-vs-decay delta turns positive on fresh D-1 data."
    )
    lines.append(
        "- Use the P6a kill/scale rows to govern region x lead x side sleeves; do not widen live routing from shadow-only D-2 evidence."
    )
    lines.append(
        "- Use the refreshed shadow filter artifact, not the Apr 20 checklist values, for filter governance."
    )

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    package_data = {
        "report_date": report_date,
        "epoch": epoch,
        "p6a_markdown": str(p6a_md),
        "p6a_csv": str(p6a_csv),
        "shadow_markdown": str(shadow_md),
        "shadow_csv": str(shadow_csv),
        "joint_replay": replay,
        "alpha_decay": alpha_decay,
        "lead_horizon": lead_horizon,
        "segment_actions": segment_actions,
        "shadow_reviews": [asdict(review) for review in shadow_reviews],
    }
    json_path.write_text(json.dumps(package_data, indent=2), encoding="utf-8")
    return md_path, json_path, package_data


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the Apr 22 governance package.")
    parser.add_argument("--report-date", default=date.today().isoformat())
    parser.add_argument("--epoch", default=v2cfg.DRY_EPOCH_DATE)
    parser.add_argument("--output-dir", default="reports")
    parser.add_argument("--json", action="store_true", help="Print package summary JSON to stdout")
    args = parser.parse_args()

    md_path, json_path, package_data = build_governance_package(
        args.report_date,
        Path(args.output_dir),
        epoch=args.epoch,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "markdown": str(md_path),
                    "json": str(json_path),
                    "joint_replay": package_data["joint_replay"]["checks"],
                    "alpha_decay": package_data["alpha_decay"]["recommendation"],
                    "segment_actions": package_data["segment_actions"][:6],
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
