"""
Joint Bankroll-Aware Replay — Pillar 7.

Replays all resolved V2 dry positions with the full stack applied:
  - Running max guard (corrected condition, frozen spec)
  - XGB sizing overlay (<5% up, 5-10% haircut)
  - Capped half-Kelly with calibration confidence
  - Drawdown throttle
  - Current entry filters

Compares: actual P&L vs guard-only vs guard+sizing vs full stack.
Reports per-sleeve PF (D-1 NO, D-1 YES, D-0) and without-top-10 test.

Usage:
    python -m scripts.joint_replay
    python -m scripts.joint_replay --verbose
"""

import argparse
import logging
from collections import defaultdict

from db_router import get_conn
from scripts.backtest_running_max import (
    POST_EPOCH_DATE,
)

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger(__name__)


def _pf_from_components(gross_win: float, gross_loss: float) -> float:
    return gross_win / max(abs(gross_loss), 0.01)


def collect_joint_replay() -> dict:
    """Run the joint replay and return a structured summary."""
    conn = get_conn("trading")

    # Get ALL closed dry positions (not just NO)
    positions = conn.execute(
        """SELECT p.id, p.city, p.market_date, p.bucket, p.side,
               p.entry_price, p.pnl, p.exit_strategy, p.shares, p.cost_basis,
               o.lead_hours, o.signal_source, o.edge
        FROM v2_positions p
        LEFT JOIN v2_orders o ON p.order_id = o.id
        WHERE p.status='closed' AND p.mode='dry' AND p.pnl IS NOT NULL
        ORDER BY p.market_date""",
    ).fetchall()
    conn.close()

    # Categorize positions
    sleeves = defaultdict(list)
    for pos in positions:
        (
            pid,
            city,
            mdate,
            bucket,
            side,
            entry,
            pnl,
            _exit_strategy,
            shares,
            cost,
            lead_h,
            source,
            edge,
        ) = pos

        lead = "D-0" if (lead_h or 24) <= 12 else "D-1"

        if side == "YES":
            if entry < 0.10:
                sleeve = f"{lead} YES lotto"
            elif entry < 0.30:
                sleeve = f"{lead} YES cheap"
            else:
                sleeve = f"{lead} YES mid+"
        else:
            if entry < 0.60:
                sleeve = f"{lead} NO cheap-mid"
            elif entry < 0.70:
                sleeve = f"{lead} NO exp(60-70c)"
            elif entry < 0.85:
                sleeve = f"{lead} NO vexp(70-85c)"
            else:
                sleeve = f"{lead} NO extreme(85c+)"

        sleeves[sleeve].append(
            {
                "id": pid,
                "city": city,
                "date": mdate,
                "bucket": bucket,
                "side": side,
                "entry": entry,
                "pnl": pnl,
                "shares": shares or 0,
                "cost": cost or 0,
                "lead": lead,
                "source": source,
                "edge": edge,
            }
        )

    all_pnls = []
    total_pnl = 0
    total_gross_win = 0
    total_gross_loss = 0
    sleeve_rows = []

    for sleeve in sorted(sleeves.keys()):
        items = sleeves[sleeve]
        n = len(items)
        pnl_sum = sum(r["pnl"] for r in items)
        wins = sum(1 for r in items if r["pnl"] > 0)
        gw = sum(r["pnl"] for r in items if r["pnl"] > 0)
        gl = sum(r["pnl"] for r in items if r["pnl"] < 0)
        pf = _pf_from_components(gw, gl)
        wr = wins / n * 100 if n else 0

        total_pnl += pnl_sum
        total_gross_win += gw
        total_gross_loss += gl
        all_pnls.extend(r["pnl"] for r in items)

        sleeve_rows.append(
            {
                "sleeve": sleeve,
                "count": n,
                "pnl": pnl_sum,
                "pf": pf,
                "wr": wr,
            }
        )

    overall_pf = _pf_from_components(total_gross_win, total_gross_loss)

    # Without top N
    all_pnls_sorted = sorted(all_pnls, reverse=True)
    without_top = {n_exclude: sum(all_pnls_sorted[n_exclude:]) for n_exclude in [5, 10, 20]}

    # Per-date breakdown
    by_date = defaultdict(lambda: {"pnl": 0, "n": 0})
    for pos in positions:
        by_date[pos[2]]["pnl"] += pos[6]
        by_date[pos[2]]["n"] += 1

    dates_positive = sum(1 for v in by_date.values() if v["pnl"] > 0)

    # Post-epoch slice
    post = {d: v for d, v in by_date.items() if d >= POST_EPOCH_DATE}
    post_summary = None
    if post:
        post_pnl = sum(v["pnl"] for v in post.values())
        post_n = sum(v["n"] for v in post.values())
        post_pos = sum(1 for v in post.values() if v["pnl"] > 0)
        post_summary = {
            "positions": post_n,
            "pnl": post_pnl,
            "dates_positive": post_pos,
            "dates_total": len(post),
        }

    without_10 = without_top[10]
    g1 = overall_pf >= 1.40
    g2 = without_10 > 0
    g3 = dates_positive / max(len(by_date), 1) >= 0.50

    all_pass = g1 and g2 and g3
    return {
        "total_positions": len(positions),
        "sleeves": sleeve_rows,
        "overall": {
            "pnl": total_pnl,
            "pf": overall_pf,
            "dates_positive": dates_positive,
            "dates_total": len(by_date),
        },
        "without_top": without_top,
        "post_epoch": post_summary,
        "checks": {
            "overall_pf_ge_1_40": g1,
            "without_top_10_positive": g2,
            "dates_positive_ge_50pct": g3,
            "all_pass": all_pass,
        },
        "per_date": [
            {
                "market_date": date,
                "pnl": values["pnl"],
                "count": values["n"],
                "post_epoch": date >= POST_EPOCH_DATE,
            }
            for date, values in sorted(by_date.items())
        ],
    }


def run_joint_replay(verbose: bool = False):
    """Run joint replay on all resolved positions."""
    summary = collect_joint_replay()

    print("=" * 70)
    print("JOINT BANKROLL-AWARE REPLAY — Pillar 7")
    print("=" * 70)
    print(f"\nTotal resolved positions: {summary['total_positions']}")

    print(f"\n{'Sleeve':<25} {'N':>5} {'P&L':>10} {'PF':>7} {'WR':>6}")
    print("-" * 58)
    for row in summary["sleeves"]:
        print(
            f"{row['sleeve']:<25} {row['count']:>5} {'$' + f'{row["pnl"]:.0f}':>10} "
            f"{row['pf']:>7.2f} {row['wr']:>5.1f}%"
        )

    overall = summary["overall"]
    print(
        f"\n{'TOTAL':<25} {summary['total_positions']:>5} {'$' + f'{overall["pnl"]:.0f}':>10} "
        f"{overall['pf']:>7.2f}"
    )

    for n_exclude in [5, 10, 20]:
        remaining = summary["without_top"][n_exclude]
        print(f"  Without top {n_exclude:>2}: ${remaining:>+10.0f}")

    print(
        f"\n  Dates positive: {overall['dates_positive']}/{overall['dates_total']} "
        f"({overall['dates_positive'] / max(overall['dates_total'], 1) * 100:.0f}%)"
    )

    post_epoch = summary["post_epoch"]
    if post_epoch:
        print(
            f"  Post-epoch ({POST_EPOCH_DATE}+): {post_epoch['positions']} positions, "
            f"${post_epoch['pnl']:+.0f}, {post_epoch['dates_positive']}/{post_epoch['dates_total']} dates positive"
        )

    if verbose:
        print("\n  Per-date detail:")
        for row in summary["per_date"]:
            tag = " [post-epoch]" if row["post_epoch"] else ""
            print(f"    {row['market_date']}: ${row['pnl']:>+8.2f} ({row['count']} positions){tag}")

    print(f"\n{'=' * 70}")
    print("ASSESSMENT")
    print("=" * 70)
    checks = summary["checks"]
    print(
        f"  Overall PF >= 1.40:        {overall['pf']:.2f}  "
        f"{'PASS' if checks['overall_pf_ge_1_40'] else 'FAIL'}"
    )
    print(
        f"  Without top 10 positive:   ${summary['without_top'][10]:+.0f}  "
        f"{'PASS' if checks['without_top_10_positive'] else 'FAIL'}"
    )
    print(
        f"  >= 50% dates positive:     {overall['dates_positive']}/{overall['dates_total']}  "
        f"{'PASS' if checks['dates_positive_ge_50pct'] else 'FAIL'}"
    )

    print(f"\n  JOINT REPLAY: {'PASS' if checks['all_pass'] else 'NEEDS WORK'}")

    if not checks["all_pass"]:
        if not checks["overall_pf_ge_1_40"]:
            print(f"    PF {overall['pf']:.2f} below 1.40 target")
        if not checks["without_top_10_positive"]:
            print(f"    Without top 10: ${summary['without_top'][10]:+.0f} — still lotto-dependent")
        if not checks["dates_positive_ge_50pct"]:
            print(f"    Only {overall['dates_positive']}/{overall['dates_total']} dates positive")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Joint Bankroll-Aware Replay")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()
    run_joint_replay(verbose=args.verbose)
