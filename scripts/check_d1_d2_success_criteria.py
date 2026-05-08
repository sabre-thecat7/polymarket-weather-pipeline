from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.monitor_d1_d2_no_live import collect_monitor
from scripts.monitor_d1_d2_no_live import render_markdown as render_monitor_markdown
from v2 import config as v2cfg
from v2.bankroll import effective_bankroll


def evaluate_success(summary: dict[str, Any]) -> dict[str, Any]:
    bankroll = effective_bankroll(mode="live")
    rollout_budget = v2cfg.V2_D1_D2_NO_LIVE_BUDGET_USD
    exposure_total = float(summary["risk"]["open_exposure_total"] or 0.0)
    same_key_count = len(summary["risk"]["same_key_over_cap"])
    violation_count = int(summary["violation_count"])
    cap_pressure = summary["orders"].get("same_key_cap_pressure", {})
    cap_pressure_count = int(cap_pressure.get("orders", 0) or 0)
    reject_watch = summary["orders"].get("reject_watch", [])
    d1_budget = v2cfg.live_no_budget_for_lead(24)
    d2_budget = v2cfg.live_no_budget_for_lead(48)
    sleeve_pct_sum = v2cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT + v2cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT
    passive_open = summary["orders"]["no_empty_book_passive"]["open"]

    checks = [
        {
            "name": "d2_live_enabled",
            "passed": bool(v2cfg.V2_D2_LIVE_ENABLED) and int(v2cfg.V2_LIVE_MAX_LEAD_HOURS) >= 48,
            "detail": f"enabled={v2cfg.V2_D2_LIVE_ENABLED}, max_lead={v2cfg.V2_LIVE_MAX_LEAD_HOURS}",
        },
        {
            "name": "reviewed_rosters_present",
            "passed": len(v2cfg.V2_D1_NO_LIVE_CITIES) == 15
            and len(v2cfg.V2_D2_NO_LIVE_CITIES) == 10,
            "detail": f"D1={len(v2cfg.V2_D1_NO_LIVE_CITIES)}, D2={len(v2cfg.V2_D2_NO_LIVE_CITIES)}",
        },
        {
            "name": "d1_d2_budget_split",
            "passed": rollout_budget > 0.0
            and d1_budget >= 0.0
            and d2_budget >= 0.0
            and sleeve_pct_sum <= 1.0 + 1e-9
            and d1_budget + d2_budget <= rollout_budget + 1e-9,
            "detail": (
                f"total=${rollout_budget:,.2f}, "
                f"D1=${d1_budget:,.2f} ({v2cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT:.2%}), "
                f"D2=${d2_budget:,.2f} ({v2cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT:.2%}), "
                f"sum_pct={sleeve_pct_sum:.2%}"
            ),
        },
        {
            "name": "no_policy_violations",
            "passed": violation_count == 0,
            "detail": f"accepted_policy_violations={violation_count}",
        },
        {
            "name": "same_key_cap_clean",
            "passed": same_key_count == 0,
            "detail": f"same_key_over_cap={same_key_count}",
        },
        {
            "name": "exposure_within_d1_d2_budget",
            "passed": exposure_total <= rollout_budget + 1e-9,
            "detail": f"exposure=${exposure_total:,.2f}, cap=${rollout_budget:,.2f}",
        },
        {
            "name": "reject_telemetry_available",
            "passed": "reject_reasons" in summary["orders"],
            "detail": f"reject_reason_groups={len(summary['orders'].get('reject_reasons', []))}",
        },
        {
            "name": "no_empty_book_passive_caps",
            "passed": (
                int(passive_open.get("orders", 0)) <= v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS
                and float(passive_open.get("notional", 0.0))
                <= v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD + 1e-9
            ),
            "detail": (
                f"enabled={v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ENABLED}, "
                f"open_orders={passive_open.get('orders', 0)}/"
                f"{v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS}, "
                f"open_notional=${float(passive_open.get('notional', 0.0)):,.2f}/"
                f"${v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD:,.2f}"
            ),
        },
    ]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "lookback_hours": summary["lookback_hours"],
        "effective_live_bankroll": bankroll,
        "d1_d2_budget_usd": rollout_budget,
        "d1_budget_usd": v2cfg.live_no_budget_for_lead(24),
        "d2_budget_usd": v2cfg.live_no_budget_for_lead(48),
        "passed": all(check["passed"] for check in checks),
        "checks": checks,
        "watch_items": [
            {
                "name": "same_key_cap_pressure_rejections",
                "status": "WATCH" if cap_pressure_count else "OK",
                "detail": (
                    f"rejected_attempts={cap_pressure_count}, "
                    f"notional=${float(cap_pressure.get('notional', 0.0) or 0.0):,.2f}"
                ),
            },
            *[
                {
                    "name": f"reject_reason_{row['reason']}",
                    "status": row.get("status", "OK"),
                    "detail": f"count={int(row.get('count', 0) or 0)}",
                }
                for row in reject_watch
            ],
        ],
        "monitor": summary,
    }


def render_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# D1/D2 NO Success Criteria",
        "",
        f"- Generated: {payload['generated_at']}",
        f"- Lookback: {payload['lookback_hours']} hours",
        f"- Overall pass: `{payload['passed']}`",
        f"- Effective live bankroll: `${payload['effective_live_bankroll']:,.2f}`",
        f"- D1/D2 budget cap: `${payload['d1_d2_budget_usd']:,.2f}`",
        f"- D1 budget: `${payload['d1_budget_usd']:,.2f}`",
        f"- D2 budget: `${payload['d2_budget_usd']:,.2f}`",
        "",
        "## Criteria",
        "",
        "| Check | Pass | Detail |",
        "|---|---:|---|",
    ]
    for check in payload["checks"]:
        lines.append(f"| {check['name']} | `{check['passed']}` | {check['detail']} |")

    lines.extend(
        [
            "",
            "## Watch Items",
            "",
            "| Item | Status | Detail |",
            "|---|---|---|",
        ]
    )
    for item in payload.get("watch_items", []):
        lines.append(f"| {item['name']} | {item['status']} | {item['detail']} |")

    lines.extend(["", "## Monitor Snapshot", "", render_monitor_markdown(payload["monitor"])])
    return "\n".join(lines)


def _json_default(value: Any) -> str:
    return str(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check D1/D2 NO rollout success criteria.")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--no-fail", action="store_true")
    args = parser.parse_args(argv)

    summary = collect_monitor(args.hours)
    payload = evaluate_success(summary)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True, default=_json_default))
    else:
        print(render_markdown(payload))

    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        md_path = args.output_dir / f"d1_d2_no_success_criteria_{stamp}.md"
        json_path = args.output_dir / f"d1_d2_no_success_criteria_{stamp}.json"
        md_path.write_text(render_markdown(payload), encoding="utf-8")
        json_path.write_text(json.dumps(payload, indent=2, default=_json_default) + "\n")
        print(f"Wrote {md_path}")
        print(f"Wrote {json_path}")

    if not payload["passed"] and not args.no_fail:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
