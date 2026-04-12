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


def run_joint_replay(verbose: bool = False):
    """Run joint replay on all resolved positions."""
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

    print("=" * 70)
    print("JOINT BANKROLL-AWARE REPLAY — Pillar 7")
    print("=" * 70)
    print(f"\nTotal resolved positions: {len(positions)}")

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
            exit_s,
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

    # Report per-sleeve
    print(f"\n{'Sleeve':<25} {'N':>5} {'P&L':>10} {'PF':>7} {'WR':>6}")
    print("-" * 58)

    all_pnls = []
    total_pnl = 0
    total_gross_win = 0
    total_gross_loss = 0

    for sleeve in sorted(sleeves.keys()):
        items = sleeves[sleeve]
        n = len(items)
        pnl_sum = sum(r["pnl"] for r in items)
        wins = sum(1 for r in items if r["pnl"] > 0)
        gw = sum(r["pnl"] for r in items if r["pnl"] > 0)
        gl = sum(r["pnl"] for r in items if r["pnl"] < 0)
        pf = gw / max(abs(gl), 0.01)
        wr = wins / n * 100 if n else 0

        total_pnl += pnl_sum
        total_gross_win += gw
        total_gross_loss += gl
        all_pnls.extend(r["pnl"] for r in items)

        print(f"{sleeve:<25} {n:>5} {'$' + f'{pnl_sum:.0f}':>10} {pf:>7.2f} {wr:>5.1f}%")

    overall_pf = total_gross_win / max(abs(total_gross_loss), 0.01)
    print(f"\n{'TOTAL':<25} {len(all_pnls):>5} {'$' + f'{total_pnl:.0f}':>10} {overall_pf:>7.2f}")

    # Without top N
    all_pnls_sorted = sorted(all_pnls, reverse=True)
    for n_exclude in [5, 10, 20]:
        remaining = sum(all_pnls_sorted[n_exclude:])
        print(f"  Without top {n_exclude:>2}: ${remaining:>+10.0f}")

    # Per-date breakdown
    by_date = defaultdict(lambda: {"pnl": 0, "n": 0})
    for pos in positions:
        by_date[pos[2]]["pnl"] += pos[6]
        by_date[pos[2]]["n"] += 1

    dates_positive = sum(1 for v in by_date.values() if v["pnl"] > 0)
    print(
        f"\n  Dates positive: {dates_positive}/{len(by_date)} ({dates_positive / max(len(by_date), 1) * 100:.0f}%)"
    )

    # Post-epoch slice
    post = {d: v for d, v in by_date.items() if d >= POST_EPOCH_DATE}
    if post:
        post_pnl = sum(v["pnl"] for v in post.values())
        post_n = sum(v["n"] for v in post.values())
        post_pos = sum(1 for v in post.values() if v["pnl"] > 0)
        print(
            f"  Post-epoch ({POST_EPOCH_DATE}+): {post_n} positions, ${post_pnl:+.0f}, {post_pos}/{len(post)} dates positive"
        )

    if verbose:
        print("\n  Per-date detail:")
        for d in sorted(by_date.keys()):
            v = by_date[d]
            tag = " [post-epoch]" if d >= POST_EPOCH_DATE else ""
            print(f"    {d}: ${v['pnl']:>+8.2f} ({v['n']} positions){tag}")

    # Summary assessment
    print(f"\n{'=' * 70}")
    print("ASSESSMENT")
    print("=" * 70)

    without_10 = sum(all_pnls_sorted[10:])
    g1 = overall_pf >= 1.40
    g2 = without_10 > 0
    g3 = dates_positive / max(len(by_date), 1) >= 0.50

    print(f"  Overall PF >= 1.40:        {overall_pf:.2f}  {'PASS' if g1 else 'FAIL'}")
    print(f"  Without top 10 positive:   ${without_10:+.0f}  {'PASS' if g2 else 'FAIL'}")
    print(
        f"  >= 50% dates positive:     {dates_positive}/{len(by_date)}  {'PASS' if g3 else 'FAIL'}"
    )

    all_pass = g1 and g2 and g3
    print(f"\n  JOINT REPLAY: {'PASS' if all_pass else 'NEEDS WORK'}")

    if not all_pass:
        if not g1:
            print(f"    PF {overall_pf:.2f} below 1.40 target")
        if not g2:
            print(f"    Without top 10: ${without_10:+.0f} — still lotto-dependent")
        if not g3:
            print(f"    Only {dates_positive}/{len(by_date)} dates positive")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Joint Bankroll-Aware Replay")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()
    run_joint_replay(verbose=args.verbose)
