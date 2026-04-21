"""Conformal shadow analysis script (#44).

Compare base vs conformal predictions on the same v2_signals.
Run after 7+ days of shadow data collection.

Usage:
    python -m scripts.analyze_conformal [--days 7] [--city NYC] [--verbose]
"""

import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn


def _get_conn():
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    return conn


def edge_comparison(conn, days: int, city: str | None):
    """Compare edge distributions: base vs conformal variants."""
    city_filter = "AND city = ?" if city else ""
    params = [days]
    if city:
        params.append(city)

    rows = conn.execute(
        f"""
        SELECT variant, side, AVG(ABS(edge)) AS avg_edge,
               COUNT(*) AS n,
               AVG(size_usd) AS avg_size,
               SUM(CASE WHEN ABS(edge) > 0.10 THEN 1 ELSE 0 END) AS edge_gt_10pct
        FROM v2_signals
        WHERE ts >= datetime('now', ? || ' days')
          AND variant IS NOT NULL
          {city_filter}
        GROUP BY variant, side
        ORDER BY variant, side
        """,
        params,
    ).fetchall()

    if not rows:
        print("No conformal shadow signals found yet. Collect data for 7+ days first.")
        return

    print(f"\n{'=' * 70}")
    print(f"Edge Distribution by Variant (last {days} days)")
    print(f"{'=' * 70}")
    print(
        f"{'Variant':<20} {'Side':<6} {'N':>6} {'Avg|Edge|':>10} {'Avg Size':>10} {'>10% Edge':>10}"
    )
    print("-" * 70)
    for r in rows:
        print(
            f"{r['variant']:<20} {r['side']:<6} {r['n']:>6} "
            f"{r['avg_edge']:>10.4f} ${r['avg_size']:>9.2f} {r['edge_gt_10pct']:>10}"
        )


def calibration_coverage(conn, days: int, city: str | None):
    """Check if conformal 90% intervals actually cover 90% of actuals."""
    city_filter = "AND s.city = ?" if city else ""
    params = [days]
    if city:
        params.append(city)

    rows = conn.execute(
        f"""
        SELECT s.city, s.variant, s.lead_hours,
               COUNT(*) AS n,
               SUM(CASE WHEN w.max_temp BETWEEN
                   (s.posterior_mean - s.conformal_width)
                   AND (s.posterior_mean + s.conformal_width)
                   THEN 1 ELSE 0 END) AS covered
        FROM v2_signals s
        JOIN wu_daily w ON s.city = w.city AND s.market_date = w.date
        WHERE s.ts >= datetime('now', ? || ' days')
          AND (s.variant LIKE '%conformal%' OR s.variant LIKE '%cqr%')
          AND s.conformal_width IS NOT NULL
          AND s.posterior_mean IS NOT NULL
          AND w.max_temp IS NOT NULL
          {city_filter}
        GROUP BY s.city, s.variant, s.lead_hours
        ORDER BY s.city, s.variant
        """,
        params,
    ).fetchall()

    if not rows:
        print("\nNo resolved conformal signals with conformal_width. Need data + wu_daily actuals.")
        return

    print(f"\n{'=' * 70}")
    print(f"Calibration Coverage (last {days} days) — target ≥85%")
    print(f"{'=' * 70}")
    print(f"{'City':<15} {'Variant':<20} {'Lead':>5} {'N':>5} {'Covered':>8} {'Coverage':>10}")
    print("-" * 70)
    for r in rows:
        cov = r["covered"] / r["n"] if r["n"] > 0 else 0
        flag = " ✓" if cov >= 0.85 else " ✗"
        print(
            f"{r['city']:<15} {r['variant']:<20} D-{r['lead_hours'] // 24:>1} "
            f"{r['n']:>5} {r['covered']:>8} {cov:>9.1%}{flag}"
        )


def sizing_impact(conn, days: int, city: str | None):
    """Compare base_posterior_std vs conformal_width — how much does conformal widen/narrow?"""
    city_filter = "AND city = ?" if city else ""
    params = [days]
    if city:
        params.append(city)

    rows = conn.execute(
        f"""
        SELECT city, variant, lead_hours,
               COUNT(*) AS n,
               AVG(base_posterior_std) AS avg_base_std,
               AVG(conformal_width) AS avg_conf_width,
               AVG(conformal_width / NULLIF(base_posterior_std, 0)) AS avg_ratio
        FROM v2_signals
        WHERE ts >= datetime('now', ? || ' days')
          AND variant IS NOT NULL
          AND base_posterior_std IS NOT NULL
          AND conformal_width IS NOT NULL
          {city_filter}
        GROUP BY city, variant, lead_hours
        ORDER BY city, variant
        """,
        params,
    ).fetchall()

    if not rows:
        print("\nNo signals with base_posterior_std + conformal_width data yet.")
        return

    print(f"\n{'=' * 70}")
    print(f"Sizing Impact (last {days} days) — ratio >1 = wider, <1 = narrower")
    print(f"{'=' * 70}")
    print(
        f"{'City':<15} {'Variant':<20} {'Lead':>5} {'N':>5} {'Base σ':>8} {'Conf W':>8} {'Ratio':>8}"
    )
    print("-" * 70)
    for r in rows:
        print(
            f"{r['city']:<15} {r['variant']:<20} D-{r['lead_hours'] // 24:>1} "
            f"{r['n']:>5} {r['avg_base_std']:>8.2f} {r['avg_conf_width']:>8.2f} "
            f"{r['avg_ratio']:>7.2f}x"
        )


def xgb_quantile_analysis(conn, days: int, city: str | None):
    """Track XGB q10/q50/q90 spread and CQR adjustment by city/lead."""
    city_filter = "AND city = ?" if city else ""
    params = [days]
    if city:
        params.append(city)

    rows = conn.execute(
        f"""
        SELECT city, lead_hours,
               COUNT(*) AS n,
               AVG(xgb_q10) AS avg_q10,
               AVG(xgb_q50) AS avg_q50,
               AVG(xgb_q90) AS avg_q90,
               AVG(xgb_q90 - xgb_q10) AS avg_spread,
               AVG(cqr_adjustment) AS avg_cqr_adj
        FROM v2_signals
        WHERE ts >= datetime('now', ? || ' days')
          AND variant IN ('xgb_base', 'xgb_cqr')
          AND xgb_q10 IS NOT NULL
          {city_filter}
        GROUP BY city, lead_hours
        ORDER BY city, lead_hours
        """,
        params,
    ).fetchall()

    if not rows:
        print("\nNo XGB quantile data yet (xgb_q10/q90 columns).")
        return

    print(f"\n{'=' * 70}")
    print(f"XGB Quantile Analysis (last {days} days)")
    print(f"{'=' * 70}")
    print(
        f"{'City':<15} {'Lead':>5} {'N':>5} {'Avg Q10':>8} {'Avg Q50':>8} {'Avg Q90':>8} {'Spread':>8} {'CQR Adj':>8}"
    )
    print("-" * 70)
    for r in rows:
        cqr = f"{r['avg_cqr_adj']:.2f}" if r["avg_cqr_adj"] is not None else "n/a"
        print(
            f"{r['city']:<15} D-{r['lead_hours'] // 24:>1} "
            f"{r['n']:>5} {r['avg_q10']:>8.1f} {r['avg_q50']:>8.1f} {r['avg_q90']:>8.1f} "
            f"{r['avg_spread']:>8.1f} {cqr:>8}"
        )


def signal_filtering_impact(conn, days: int, city: str | None):
    """How many base signals would conformal filter out (edge below threshold)?"""
    city_filter = "AND city = ?" if city else ""
    params = [days]
    if city:
        params.append(city)

    # Compare base variant signal count vs conformal
    rows = conn.execute(
        f"""
        SELECT variant,
               COUNT(*) AS total_signals,
               SUM(CASE WHEN ABS(edge) >= 0.05 THEN 1 ELSE 0 END) AS above_5pct,
               SUM(CASE WHEN ABS(edge) >= 0.03 THEN 1 ELSE 0 END) AS above_3pct
        FROM v2_signals
        WHERE ts >= datetime('now', ? || ' days')
          AND variant IS NOT NULL
          {city_filter}
        GROUP BY variant
        ORDER BY variant
        """,
        params,
    ).fetchall()

    if not rows:
        return

    print(f"\n{'=' * 70}")
    print(f"Signal Filtering Impact (last {days} days)")
    print(f"{'=' * 70}")
    print(f"{'Variant':<20} {'Total':>8} {'≥5% Edge':>10} {'≥3% Edge':>10} {'Filter Rate':>12}")
    print("-" * 70)
    for r in rows:
        filter_rate = 1.0 - (r["above_5pct"] / r["total_signals"]) if r["total_signals"] > 0 else 0
        print(
            f"{r['variant']:<20} {r['total_signals']:>8} "
            f"{r['above_5pct']:>10} {r['above_3pct']:>10} "
            f"{filter_rate:>11.1%}"
        )


def lotto_impact(conn, days: int, city: str | None):
    """How many lotto signals (<10c) would conformal kill?"""
    city_filter = "AND city = ?" if city else ""
    params = [days]
    if city:
        params.append(city)

    rows = conn.execute(
        f"""
        SELECT variant, side,
               COUNT(*) AS total_lotto,
               SUM(CASE WHEN ABS(edge) >= 0.03 THEN 1 ELSE 0 END) AS surviving,
               AVG(ABS(edge)) AS avg_edge
        FROM v2_signals
        WHERE ts >= datetime('now', ? || ' days')
          AND variant IS NOT NULL
          AND mkt_prob < 0.10
          {city_filter}
        GROUP BY variant, side
        ORDER BY variant, side
        """,
        params,
    ).fetchall()

    if not rows:
        print("\nNo lotto signals (<10c) found in conformal shadow data.")
        return

    print(f"\n{'=' * 70}")
    print(f"Lotto Impact (<10c entry, last {days} days)")
    print(f"{'=' * 70}")
    print(
        f"{'Variant':<20} {'Side':<6} {'Total':>8} {'Surviving':>10} {'Kill Rate':>10} {'Avg|Edge|':>10}"
    )
    print("-" * 70)
    for r in rows:
        kill_rate = 1.0 - (r["surviving"] / r["total_lotto"]) if r["total_lotto"] > 0 else 0
        print(
            f"{r['variant']:<20} {r['side']:<6} {r['total_lotto']:>8} "
            f"{r['surviving']:>10} {kill_rate:>9.1%} {r['avg_edge']:>10.4f}"
        )

    print("\nTarget: conformal filters <20% of lotto signals (acceptable loss).")


def main():
    parser = argparse.ArgumentParser(description="Conformal shadow analysis")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days")
    parser.add_argument("--city", type=str, default=None, help="Filter to specific city")
    parser.add_argument("--verbose", action="store_true", help="Detailed per-signal output")
    args = parser.parse_args()

    days_str = f"-{args.days}"
    conn = _get_conn()

    print(f"Conformal Shadow Analysis — last {args.days} days")
    if args.city:
        print(f"City filter: {args.city}")

    edge_comparison(conn, days_str, args.city)
    signal_filtering_impact(conn, days_str, args.city)
    calibration_coverage(conn, days_str, args.city)
    sizing_impact(conn, days_str, args.city)
    xgb_quantile_analysis(conn, days_str, args.city)
    lotto_impact(conn, days_str, args.city)

    conn.close()
    print(f"\n{'=' * 70}")
    print("Done. Review results above before promoting conformal to primary.")


if __name__ == "__main__":
    main()
