"""Build a reproducible shadow-filter review artifact for the current post-epoch window."""

from __future__ import annotations

import argparse
import csv
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from scipy.stats import mannwhitneyu

from db_router import get_conn
from scripts.analyze_xgb_guardrail import (
    XGB_CONFIRM_EDGE,
    _is_intl,
    _load_forecasts,
    _load_market_buckets,
    _short_label,
)
from v2 import config as v2cfg
from v2.model_server import ModelServer

EDGE_COMPARATOR_FLOOR = 0.07
PROMOTE_PVALUE = 0.05
DROP_PVALUE = 0.10


@dataclass
class GroupStats:
    count: int
    pnl: float
    pf: float | None
    win_rate: float | None


@dataclass
class FilterReview:
    filter_name: str
    decision: str
    evidence_type: str
    blocked_label: str
    passed_label: str
    blocked: GroupStats
    passed: GroupStats
    p_value: float | None
    sample_size: int
    note: str


def summarize_pnls(pnls: list[float]) -> GroupStats:
    if not pnls:
        return GroupStats(count=0, pnl=0.0, pf=None, win_rate=None)
    gross_win = sum(value for value in pnls if value > 0)
    gross_loss = sum(abs(value) for value in pnls if value < 0)
    wins = sum(1 for value in pnls if value > 0)
    pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else None
    win_rate = round(wins / len(pnls) * 100.0, 1)
    return GroupStats(count=len(pnls), pnl=round(sum(pnls), 2), pf=pf, win_rate=win_rate)


def decide_filter_action(
    *,
    blocked_n: int,
    passed_n: int,
    p_value: float | None,
    blocked_pnl: float,
    passed_pnl: float,
) -> str:
    if blocked_n == 0 or passed_n == 0 or p_value is None:
        return "INSUFFICIENT_DATA"
    if p_value < PROMOTE_PVALUE and blocked_pnl < passed_pnl:
        return "PROMOTE"
    if p_value > DROP_PVALUE:
        return "DROP"
    return "KEEP_SHADOW"


def _mann_whitney_pvalue(blocked: list[float], passed: list[float]) -> float | None:
    if not blocked or not passed:
        return None
    try:
        return float(mannwhitneyu(blocked, passed, alternative="less").pvalue)
    except ValueError:
        return None


def _load_closed_signal_rows(
    epoch: str, *, signal_source: str, side: str | None = None
) -> list[tuple]:
    conn = get_conn("trading")
    try:
        query = """
            SELECT p.city, p.market_date, p.bucket, p.side, p.pnl,
                   s.mkt_prob, s.edge, s.lead_hours, s.cqr_adjustment
            FROM v2_positions p
            JOIN v2_orders o ON p.order_id = o.id
            JOIN v2_signals s ON o.signal_id = s.id
            WHERE p.status = 'closed'
              AND p.mode = 'dry'
              AND p.market_date >= ?
              AND s.lead_hours = 24
              AND o.signal_source = ?
        """
        params: list[object] = [epoch, signal_source]
        if side is not None:
            query += " AND p.side = ?"
            params.append(side)
        query += " ORDER BY p.market_date, p.city"
        return conn.execute(query, params).fetchall()
    finally:
        conn.close()


def _review_from_groups(
    *,
    filter_name: str,
    evidence_type: str,
    blocked_label: str,
    passed_label: str,
    blocked_pnls: list[float],
    passed_pnls: list[float],
    note: str,
) -> FilterReview:
    blocked = summarize_pnls(blocked_pnls)
    passed = summarize_pnls(passed_pnls)
    p_value = _mann_whitney_pvalue(blocked_pnls, passed_pnls)
    decision = decide_filter_action(
        blocked_n=blocked.count,
        passed_n=passed.count,
        p_value=p_value,
        blocked_pnl=blocked.pnl,
        passed_pnl=passed.pnl,
    )
    return FilterReview(
        filter_name=filter_name,
        decision=decision,
        evidence_type=evidence_type,
        blocked_label=blocked_label,
        passed_label=passed_label,
        blocked=blocked,
        passed=passed,
        p_value=p_value,
        sample_size=blocked.count + passed.count,
        note=note,
    )


def build_no_70_85c_review(epoch: str) -> FilterReview:
    rows = _load_closed_signal_rows(epoch, signal_source="ols", side="NO")
    blocked = [
        float(pnl)
        for *_prefix, pnl, mkt_prob, _edge, _lead, _cqr in rows
        if 0.70 <= (1.0 - float(mkt_prob)) < 0.85
    ]
    passed = [
        float(pnl)
        for *_prefix, pnl, mkt_prob, _edge, _lead, _cqr in rows
        if not (0.70 <= (1.0 - float(mkt_prob)) < 0.85)
    ]
    return _review_from_groups(
        filter_name="no_70_85c",
        evidence_type="executed_ols_no",
        blocked_label="NO entry cost 70-85c",
        passed_label="other executed NO",
        blocked_pnls=blocked,
        passed_pnls=passed,
        note="D-1 post-epoch dry OLS NO positions; blocked group is 0.70 <= NO entry cost < 0.85.",
    )


def build_edge_15pct_review(epoch: str) -> FilterReview:
    rows = _load_closed_signal_rows(epoch, signal_source="ols")
    blocked = [
        float(pnl)
        for *_prefix, pnl, _mkt_prob, edge, _lead, _cqr in rows
        if abs(float(edge)) > 0.15
    ]
    passed = [
        float(pnl)
        for *_prefix, pnl, _mkt_prob, edge, _lead, _cqr in rows
        if EDGE_COMPARATOR_FLOOR <= abs(float(edge)) <= 0.15
    ]
    return _review_from_groups(
        filter_name="edge_15pct",
        evidence_type="executed_d1_baseline",
        blocked_label="abs(edge) > 15%",
        passed_label="7-15% executed baseline",
        blocked_pnls=blocked,
        passed_pnls=passed,
        note="D-1 post-epoch dry baseline book; compares >15% edge against the 7-15% executed sweet spot.",
    )


def build_cqr_caution_review(epoch: str) -> FilterReview:
    rows = _load_closed_signal_rows(epoch, signal_source="xgb", side="NO")
    blocked = [
        float(pnl)
        for *_prefix, pnl, _mkt_prob, _edge, _lead, cqr_adj in rows
        if cqr_adj is not None and float(cqr_adj) < 0.5
    ]
    passed = [
        float(pnl)
        for *_prefix, pnl, _mkt_prob, _edge, _lead, cqr_adj in rows
        if cqr_adj is not None and float(cqr_adj) >= 0.5
    ]
    note = "D-1 post-epoch dry XGB-primary NO positions; blocked group is cqr_adjustment < 0.5."
    if not blocked and not passed:
        note = "0 executed XGB-primary NO rows in the current post-epoch D-1 sample."
    return _review_from_groups(
        filter_name="cqr_caution",
        evidence_type="executed_xgb_no",
        blocked_label="cqr_adjustment < 0.5",
        passed_label="cqr_adjustment >= 0.5",
        blocked_pnls=blocked,
        passed_pnls=passed,
        note=note,
    )


def build_xgb_disagree_review(epoch: str) -> FilterReview:
    ms = ModelServer()
    if not ms.load_xgb():
        return _review_from_groups(
            filter_name="xgb_disagree",
            evidence_type="retrospective_replay",
            blocked_label="XGB disagrees with OLS NO",
            passed_label="XGB agrees with OLS NO",
            blocked_pnls=[],
            passed_pnls=[],
            note="XGB model unavailable; retrospective replay could not be run.",
        )

    conn_t = get_conn("trading")
    conn_w = get_conn("weather")
    conn_m = get_conn("market")
    try:
        rows = conn_t.execute(
            """
            SELECT p.pnl, p.city, p.market_date, p.bucket, s.mkt_prob, s.lead_hours
            FROM v2_positions p
            JOIN v2_orders o ON p.order_id = o.id
            JOIN v2_signals s ON o.signal_id = s.id
            WHERE p.status = 'closed'
              AND p.side = 'NO'
              AND p.mode = 'dry'
              AND p.market_date >= ?
              AND s.lead_hours = 24
              AND o.signal_source = 'ols'
            ORDER BY p.market_date, p.city
            """,
            [epoch],
        ).fetchall()

        agree: list[float] = []
        disagree: list[float] = []
        bucket_cache: dict[tuple[str, str], list[tuple[str, float, float]]] = {}
        skipped = 0

        for pnl, city, market_date, bucket, mkt_prob, lead_hours in rows:
            if not _is_intl(city):
                continue
            if not ms._get_xgb_for_city(city):
                skipped += 1
                continue

            forecasts = _load_forecasts(conn_w, city, market_date, lead_hours or 24)
            if len(forecasts) < 3:
                skipped += 1
                continue

            cache_key = (city, market_date)
            if cache_key not in bucket_cache:
                bucket_cache[cache_key] = _load_market_buckets(conn_m, city, market_date)
            market_buckets = bucket_cache[cache_key]
            if not market_buckets:
                skipped += 1
                continue

            try:
                prediction = ms.predict_xgb(
                    city, forecasts, market_date, lead_hours or 24, buckets=market_buckets
                )
            except Exception:
                skipped += 1
                continue
            if not prediction:
                skipped += 1
                continue

            bucket_probs = prediction.get("bucket_probs", {})
            xgb_prob = bucket_probs.get(bucket)
            if xgb_prob is None:
                for label, prob in bucket_probs.items():
                    if _short_label(label) == bucket:
                        xgb_prob = prob
                        break
            if xgb_prob is None:
                bucket_nums = re.findall(r"-?\d+", bucket)
                for label, prob in bucket_probs.items():
                    label_nums = re.findall(r"-?\d+", label)
                    if bucket_nums and label_nums and bucket_nums[0] == label_nums[0]:
                        xgb_prob = prob
                        break
            if xgb_prob is None:
                skipped += 1
                continue

            if (float(xgb_prob) - float(mkt_prob)) < XGB_CONFIRM_EDGE:
                agree.append(float(pnl))
            else:
                disagree.append(float(pnl))

        return _review_from_groups(
            filter_name="xgb_disagree",
            evidence_type="retrospective_replay",
            blocked_label="XGB disagrees with OLS NO",
            passed_label="XGB agrees with OLS NO",
            blocked_pnls=disagree,
            passed_pnls=agree,
            note=(
                "Retrospective INTL OLS NO replay using current XGB models and live market buckets. "
                f"Skipped {skipped} rows due to missing XGB, forecasts, or bucket alignment."
            ),
        )
    finally:
        conn_t.close()
        conn_w.close()
        conn_m.close()


def build_shadow_filter_review(epoch: str) -> list[FilterReview]:
    return [
        build_no_70_85c_review(epoch),
        build_edge_15pct_review(epoch),
        build_cqr_caution_review(epoch),
        build_xgb_disagree_review(epoch),
    ]


def write_shadow_filter_review(
    reviews: list[FilterReview], output_dir: Path, *, epoch: str
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    md_path = output_dir / f"shadow_filter_review_{timestamp}.md"
    csv_path = output_dir / f"shadow_filter_review_{timestamp}.csv"

    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "filter_name",
                "decision",
                "evidence_type",
                "blocked_label",
                "passed_label",
                "blocked_count",
                "blocked_pnl",
                "blocked_pf",
                "blocked_win_rate",
                "passed_count",
                "passed_pnl",
                "passed_pf",
                "passed_win_rate",
                "p_value",
                "sample_size",
                "note",
            ],
        )
        writer.writeheader()
        for review in reviews:
            writer.writerow(
                {
                    "filter_name": review.filter_name,
                    "decision": review.decision,
                    "evidence_type": review.evidence_type,
                    "blocked_label": review.blocked_label,
                    "passed_label": review.passed_label,
                    "blocked_count": review.blocked.count,
                    "blocked_pnl": review.blocked.pnl,
                    "blocked_pf": review.blocked.pf,
                    "blocked_win_rate": review.blocked.win_rate,
                    "passed_count": review.passed.count,
                    "passed_pnl": review.passed.pnl,
                    "passed_pf": review.passed.pf,
                    "passed_win_rate": review.passed.win_rate,
                    "p_value": review.p_value,
                    "sample_size": review.sample_size,
                    "note": review.note,
                }
            )

    lines = [
        "# Shadow Filter Review",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        f"Epoch: {epoch}",
        "",
        "## Decisions",
        "",
    ]
    for review in reviews:
        p_value = "n/a" if review.p_value is None else f"{review.p_value:.4f}"
        blocked_pf = "n/a" if review.blocked.pf is None else f"{review.blocked.pf:.3f}"
        passed_pf = "n/a" if review.passed.pf is None else f"{review.passed.pf:.3f}"
        lines.append(
            f"- `{review.filter_name}` -> `{review.decision}` "
            f"(`{review.blocked_label}` PF {blocked_pf}, `{review.passed_label}` PF {passed_pf}, p={p_value})"
        )
    lines.extend(
        [
            "",
            "## Detail",
            "",
            "| Filter | Decision | Evidence | Blocked N | Blocked P&L | Blocked PF | Passed N | Passed P&L | Passed PF | p-value |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for review in reviews:
        blocked_pf = "n/a" if review.blocked.pf is None else f"{review.blocked.pf:.3f}"
        passed_pf = "n/a" if review.passed.pf is None else f"{review.passed.pf:.3f}"
        p_value = "n/a" if review.p_value is None else f"{review.p_value:.4f}"
        lines.append(
            f"| {review.filter_name} | {review.decision} | {review.evidence_type} | "
            f"{review.blocked.count} | {review.blocked.pnl:+.2f} | {blocked_pf} | "
            f"{review.passed.count} | {review.passed.pnl:+.2f} | {passed_pf} | {p_value} |"
        )
    lines.append("")
    for review in reviews:
        lines.append(f"### {review.filter_name}")
        lines.append("")
        lines.append(f"- Decision: `{review.decision}`")
        lines.append(f"- Evidence type: `{review.evidence_type}`")
        lines.append(
            f"- Blocked comparator: `{review.blocked_label}` ({review.blocked.count} rows, {review.blocked.pnl:+.2f} P&L)"
        )
        lines.append(
            f"- Passed comparator: `{review.passed_label}` ({review.passed.count} rows, {review.passed.pnl:+.2f} P&L)"
        )
        lines.append(f"- Note: {review.note}")
        lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    return csv_path, md_path


def main():
    parser = argparse.ArgumentParser(description="Build shadow-filter review artifacts")
    parser.add_argument(
        "--epoch", default=v2cfg.DRY_EPOCH_DATE, help="Epoch date floor (YYYY-MM-DD)"
    )
    parser.add_argument("--output-dir", default="reports", help="Artifact output directory")
    parser.add_argument("--json", action="store_true", help="Print JSON summary to stdout")
    args = parser.parse_args()

    reviews = build_shadow_filter_review(args.epoch)
    csv_path, md_path = write_shadow_filter_review(reviews, Path(args.output_dir), epoch=args.epoch)

    summary = {
        "epoch": args.epoch,
        "csv": str(csv_path),
        "markdown": str(md_path),
        "reviews": [asdict(review) for review in reviews],
    }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"Wrote {csv_path}")
        print(f"Wrote {md_path}")


if __name__ == "__main__":
    main()
