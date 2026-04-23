"""
Definitive OLS + XGB Signal & Position Analysis — Post-Epoch, All Leads, BBO-Adjusted.

Usage:
        python -m scripts.analyze_xgb_ols_definitive
        python -m scripts.analyze_xgb_ols_definitive --current-live-scope
    python -m scripts.analyze_xgb_ols_definitive --output-dir reports

Covers:
    A. Actual LIVE positions (D-1, real money)
    B. Actual DRY positions in scope
    C. OLS signal simulation (D-0, D-1, D-2) with BBO spreads
    D. XGB signal simulation (D-0, D-1, D-2) with BBO spreads
    E. Brier score comparison + calibration bands
    F. Lead-by-lead matched-key and additive-value comparison
    G. Live vs signal divergence analysis
"""

import argparse
import math
import sqlite3
import sys
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from config import CITIES
from db_router import get_conn
from scripts.validate_v2_execution import collect_xgb_shadow_coverage
from trading.dry_pnl import _bucket_contains_temp
from v2.config import DRY_EPOCH_DATE, V2_LIVE_CITIES

REPORTS_DIR = Path(__file__).resolve().parents[1] / "reports"
LEAD_ORDER = ("D-0", "D-1", "D-2")

conn_t = get_conn("trading")
conn_w = get_conn("weather")

_US = {
    "NYC",
    "Chicago",
    "Dallas",
    "Miami",
    "Atlanta",
    "Seattle",
    "Austin",
    "Denver",
    "Houston",
    "Los Angeles",
    "San Francisco",
}

# BBO spreads from 5.7M bbo_history records (post-epoch averages)
BBO = {
    ("YES", "lotto"): 0.020,
    ("YES", "core"): 0.078,
    ("YES", "expensive"): 0.081,
    ("NO", "lotto"): 0.030,
    ("NO", "core"): 0.089,
    ("NO", "expensive"): 0.060,
}


class _Tee:
    def __init__(self, *streams):
        self._streams = streams

    def write(self, data):
        for stream in self._streams:
            stream.write(data)
        return len(data)

    def flush(self):
        for stream in self._streams:
            stream.flush()


def get_spread(side, mid):
    t = "lotto" if mid < 0.10 else ("core" if mid < 0.50 else "expensive")
    return BBO.get((side, t), 0.06)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--min-market-date",
        default=DRY_EPOCH_DATE,
        help="Only include rows with market_date on or after this date.",
    )
    parser.add_argument(
        "--live-cities-only",
        action="store_true",
        help="Restrict analysis to the current runtime live-city roster.",
    )
    parser.add_argument(
        "--leads",
        default="D-0,D-1,D-2",
        help="Comma-separated lead labels to include, e.g. D-0,D-1.",
    )
    parser.add_argument(
        "--current-live-scope",
        action="store_true",
        help="Shortcut for post-epoch current live cities with D-0 and D-1 only.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Optional directory for a stamped markdown artifact.",
    )
    parser.add_argument(
        "--shadow-hours",
        type=int,
        default=168,
        help="Recent lookback window for the XGB shadow monitoring snapshot.",
    )
    args, _unknown = parser.parse_known_args(argv)
    if args.current_live_scope:
        args.min_market_date = DRY_EPOCH_DATE
        args.live_cities_only = True
        args.leads = "D-0,D-1"
    args.allowed_leads = {lead.strip() for lead in args.leads.split(",") if lead.strip()}
    return args


def lead_label(lead_hours):
    if lead_hours is None:
        return "D-1"
    if lead_hours < 12:
        return "D-0"
    if lead_hours < 36:
        return "D-1"
    if lead_hours < 60:
        return "D-2"
    return "D-3+"


def load_actuals(min_market_date):
    actuals = {}
    for city in CITIES:
        for d, t in conn_w.execute(
            "SELECT date, max_temp FROM wu_daily WHERE city=? AND date >= ?",
            (city, min_market_date),
        ).fetchall():
            actuals[(city, d)] = t
    return actuals


# ═══════════════════════════════════════════════════════════
# LOAD DATA
# ═══════════════════════════════════════════════════════════


def load_signals(src, actuals, *, min_market_date, live_cities_only, allowed_leads):
    raw = conn_t.execute(
        """SELECT city, market_date, bucket, side, edge, mkt_prob, our_prob, lead_hours, ts
           FROM v2_signals
           WHERE signal_source=? AND market_date >= ?
           ORDER BY ts DESC""",
        (src, min_market_date),
    ).fetchall()
    seen = set()
    out = []
    for city, mdate, bucket, side, edge, mkt_prob, our_prob, lh, _ts in raw:
        if live_cities_only and city not in V2_LIVE_CITIES:
            continue
        lead = lead_label(lh)
        if lead not in allowed_leads:
            continue
        key = (city, mdate, bucket, side, lh)
        if key in seen:
            continue
        seen.add(key)
        actual = actuals.get((city, mdate))
        if actual is None:
            continue
        hit = _bucket_contains_temp(bucket, actual)
        if side == "YES":
            mid = mkt_prob
            won = hit
        else:
            mid = 1.0 - mkt_prob
            won = not hit
        sp = get_spread(side, mid)
        ask = mid + sp / 2
        pnl = (1.0 - ask) if won else (-ask)
        region = "US" if city in _US else "INTL"
        tier = "lotto" if ask < 0.10 else ("core" if ask < 0.50 else "expensive")
        ae = abs(edge)
        eb = (
            "<3%"
            if ae < 0.03
            else (
                "3-5%"
                if ae < 0.05
                else ("5-10%" if ae < 0.10 else ("10-15%" if ae < 0.15 else "15%+"))
            )
        )
        out.append(
            {
                "source": src,
                "city": city,
                "date": mdate,
                "side": side,
                "pnl": pnl,
                "won": won,
                "ask": ask,
                "region": region,
                "tier": tier,
                "lead": lead,
                "eb": eb,
                "our_prob": our_prob,
                "mkt_prob": mkt_prob,
                "key": key,
                "is_lotto": ask < 0.10,
            }
        )
    return out


def load_positions(mode, *, min_market_date, live_cities_only, allowed_leads):
    rows = conn_t.execute(
        """SELECT p.city, p.market_date, p.bucket, p.side, p.pnl, p.entry_price, p.shares,
                  o.lead_hours
           FROM v2_positions p
           LEFT JOIN v2_orders o ON o.id = (
               SELECT MIN(o2.id) FROM v2_orders o2
               WHERE o2.city=p.city AND o2.market_date=p.market_date
               AND o2.bucket=p.bucket AND o2.side=p.side AND o2.mode=p.mode
               AND o2.status IN ('filled','partial')
               AND COALESCE(o2.order_action,'BUY')='BUY'
           )
           WHERE p.status='closed' AND p.mode=? AND p.market_date >= ?""",
        (mode, min_market_date),
    ).fetchall()
    out = []
    for city, mdate, _bucket, side, pnl, entry, shares, lh in rows:
        if live_cities_only and city not in V2_LIVE_CITIES:
            continue
        region = "US" if city in _US else "INTL"
        tier = "lotto" if entry < 0.10 else ("core" if entry < 0.50 else "expensive")
        lead = lead_label(lh)
        if lead not in allowed_leads:
            continue
        out.append(
            {
                "city": city,
                "date": mdate,
                "side": side,
                "pnl": pnl,
                "won": pnl > 0,
                "entry": entry,
                "shares": shares,
                "region": region,
                "tier": tier,
                "lead": lead,
                "is_lotto": entry < 0.10,
            }
        )
    return out


# ═══════════════════════════════════════════════════════════
# METRICS
# ═══════════════════════════════════════════════════════════


def metrics(subset, label, indent=0):
    if not subset:
        return None
    n = len(subset)
    pnls = [r["pnl"] for r in subset]
    w = sum(1 for p in pnls if p > 0)
    wr = w / n * 100
    tot = sum(pnls)
    gw = sum(p for p in pnls if p > 0)
    gl = sum(abs(p) for p in pnls if p <= 0)
    pf = gw / gl if gl > 0 else float("inf")
    avg = tot / n
    # Sharpe (annualized from daily)
    dates = sorted(set(r["date"] for r in subset))
    if len(dates) > 2:
        daily = [sum(r["pnl"] for r in subset if r["date"] == d) for d in dates]
        sh = np.mean(daily) / np.std(daily) * math.sqrt(252) if np.std(daily) > 0 else 0
    else:
        sh = 0
    # Max DD
    cum = np.cumsum(pnls)
    peak = np.maximum.accumulate(cum)
    mdd = np.max(peak - cum) if len(cum) else 0
    # R:R
    avg_w = gw / w if w > 0 else 0
    avg_l = gl / (n - w) if (n - w) > 0 else 0
    rr = avg_w / avg_l if avg_l > 0 else 0

    pad = "  " * indent
    print(
        f"{pad}{label:48s} N={n:>5} WR={wr:5.1f}% PF={pf:5.2f} "
        f"P&L=${tot:>+9.1f} $/tr=${avg:>+6.2f} "
        f"Sh={sh:>5.1f} DD=${mdd:>6.1f} R:R={rr:>4.1f}"
    )
    return {"n": n, "wr": wr, "pf": pf, "pnl": tot, "sharpe": sh, "mdd": mdd}


def brier(subset, label):
    if not subset:
        return
    scores = []
    for r in subset:
        hit = (
            1.0
            if (r["won"] and r["side"] == "YES") or (not r["won"] and r["side"] == "NO")
            else 0.0
        )
        scores.append((r["our_prob"] - hit) ** 2)
    b = np.mean(scores)
    print(f"  {label:48s} Brier={b:.6f} N={len(scores)}")
    return b


def _rows_by_key(rows, lead):
    return {row["key"]: row for row in rows if row["lead"] == lead}


def _shadow_summary_by_lead(hours):
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    try:
        summary = collect_xgb_shadow_coverage(conn, hours)
    finally:
        conn.close()
    return {row["lead_label"]: row for row in summary.get("leads", [])}


# ═══════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════


def _run_analysis(args):
    actuals = load_actuals(args.min_market_date)
    ols_all = load_signals(
        "ols",
        actuals,
        min_market_date=args.min_market_date,
        live_cities_only=args.live_cities_only,
        allowed_leads=args.allowed_leads,
    )
    xgb_all = load_signals(
        "xgb",
        actuals,
        min_market_date=args.min_market_date,
        live_cities_only=args.live_cities_only,
        allowed_leads=args.allowed_leads,
    )
    live_pos = load_positions(
        "live",
        min_market_date=args.min_market_date,
        live_cities_only=args.live_cities_only,
        allowed_leads=args.allowed_leads,
    )
    dry_pos = load_positions(
        "dry",
        min_market_date=args.min_market_date,
        live_cities_only=args.live_cities_only,
        allowed_leads=args.allowed_leads,
    )
    shadow_by_lead = _shadow_summary_by_lead(args.shadow_hours)
    scope_bits = [f"market_date>={args.min_market_date}"]
    if args.live_cities_only:
        scope_bits.append("current_live_cities")
    scope_bits.append(f"leads={','.join(sorted(args.allowed_leads))}")
    scope_bits.append(f"shadow_hours={args.shadow_hours}")

    print("=" * 130)
    print("  DEFINITIVE ANALYSIS — Post-Epoch, All Leads, OLS + XGB, BBO-Adjusted")
    print(
        f"  Live: {len(live_pos)} actual positions. Dry: {len(dry_pos)}. "
        f"Signals: OLS {len(ols_all)}, XGB {len(xgb_all)}."
    )
    print(f"  Scope: {' | '.join(scope_bits)}")
    print("=" * 130)

    # ── A: LIVE ──
    print(f"\n{'─' * 130}")
    print("  A. GROUND TRUTH — Actual LIVE Positions (D-1, real money)")
    print(f"{'─' * 130}")
    metrics(live_pos, "LIVE ALL")
    for side in ["YES", "NO"]:
        metrics([r for r in live_pos if r["side"] == side], f"  {side}")
    for tier in ["lotto", "core", "expensive"]:
        sub = [r for r in live_pos if r["tier"] == tier]
        if len(sub) >= 3:
            metrics(sub, f"  {tier}")
    for region in ["INTL", "US"]:
        sub = [r for r in live_pos if r["region"] == region]
        if len(sub) >= 3:
            metrics(sub, f"  {region}")

    # ── B: DRY ──
    print(f"\n{'─' * 130}")
    print("  B. GROUND TRUTH — Actual DRY Positions (scoped leads)")
    print(f"{'─' * 130}")
    metrics(dry_pos, "DRY ALL")
    for side in ["YES", "NO"]:
        metrics([r for r in dry_pos if r["side"] == side], f"  {side}")
        for tier in ["lotto", "core", "expensive"]:
            sub = [r for r in dry_pos if r["side"] == side and r["tier"] == tier]
            if len(sub) >= 5:
                metrics(sub, f"    {tier} {side}")

    # ── C: OLS SIGNALS ──
    print(f"\n{'─' * 130}")
    print("  C. OLS SIGNAL SIMULATION — All Leads (BBO-adjusted, $1 notional)")
    print(f"{'─' * 130}")
    for lead in ["D-0", "D-1", "D-2"]:
        sub = [r for r in ols_all if r["lead"] == lead]
        if not sub:
            continue
        print(f"\n  ── {lead} ──")
        metrics(sub, f"OLS {lead} ALL")
        for side in ["YES", "NO"]:
            metrics([r for r in sub if r["side"] == side], f"  {side}")
        for region in ["INTL", "US"]:
            for side in ["YES", "NO"]:
                s = [r for r in sub if r["region"] == region and r["side"] == side]
                if len(s) >= 10:
                    metrics(s, f"    {region} {side}")
        for tier in ["lotto", "core", "expensive"]:
            for side in ["YES", "NO"]:
                s = [r for r in sub if r["tier"] == tier and r["side"] == side]
                if len(s) >= 10:
                    metrics(s, f"    {tier} {side}")
        print("  Edge (YES):")
        for eb in ["5-10%", "10-15%", "15%+"]:
            s = [r for r in sub if r["eb"] == eb and r["side"] == "YES"]
            if len(s) >= 10:
                metrics(s, f"    {eb}")

    # ── D: XGB SIGNALS ──
    print(f"\n{'─' * 130}")
    print("  D. XGB SIGNAL SIMULATION — All Leads (BBO-adjusted, $1 notional)")
    print(f"{'─' * 130}")
    for lead in LEAD_ORDER:
        sub = [r for r in xgb_all if r["lead"] == lead]
        if not sub:
            continue
        print(f"\n  ── {lead} ──")
        metrics(sub, f"XGB {lead} ALL")
        for side in ["YES", "NO"]:
            metrics([r for r in sub if r["side"] == side], f"  {side}")
        for region in ["INTL", "US"]:
            for side in ["YES", "NO"]:
                s = [r for r in sub if r["region"] == region and r["side"] == side]
                if len(s) >= 10:
                    metrics(s, f"    {region} {side}")
        for tier in ["lotto", "core", "expensive"]:
            for side in ["YES", "NO"]:
                s = [r for r in sub if r["tier"] == tier and r["side"] == side]
                if len(s) >= 10:
                    metrics(s, f"    {tier} {side}")
        print("  Edge (YES):")
        for eb in ["5-10%", "10-15%", "15%+"]:
            s = [r for r in sub if r["eb"] == eb and r["side"] == "YES"]
            if len(s) >= 10:
                metrics(s, f"    {eb}")

    # ── E: BRIER ──
    print(f"\n{'─' * 130}")
    print("  E. BRIER SCORE COMPARISON")
    print(f"{'─' * 130}")
    for lead in LEAD_ORDER:
        sub = [r for r in ols_all if r["lead"] == lead]
        if sub:
            brier(sub, f"OLS {lead} ALL")
            brier([r for r in sub if r["side"] == "YES"], f"  OLS {lead} YES")
            brier([r for r in sub if r["side"] == "NO"], f"  OLS {lead} NO")
    for lead in LEAD_ORDER:
        sub = [r for r in xgb_all if r["lead"] == lead]
        if sub:
            brier(sub, f"XGB {lead} ALL")
            brier([r for r in sub if r["side"] == "YES"], f"  XGB {lead} YES")
            brier([r for r in sub if r["side"] == "NO"], f"  XGB {lead} NO")

    # Calibration bands
    print("\n  Calibration bands (OLS D-1):")
    print(f"  {'Band':10s} {'N':>6} {'Predicted':>10} {'Actual Hit%':>12} {'Gap':>8}")
    d1_sigs = [r for r in ols_all if r["lead"] == "D-1"]
    for lo, hi, label in [
        (0, 0.10, "0-10%"),
        (0.10, 0.20, "10-20%"),
        (0.20, 0.50, "20-50%"),
        (0.50, 0.80, "50-80%"),
        (0.80, 1.01, "80-100%"),
    ]:
        sub = [r for r in d1_sigs if lo <= r["our_prob"] < hi]
        if not sub:
            continue
        pred = np.mean([r["our_prob"] for r in sub])
        hit = np.mean(
            [
                1.0
                if (r["won"] and r["side"] == "YES") or (not r["won"] and r["side"] == "NO")
                else 0.0
                for r in sub
            ]
        )
        print(f"  {label:10s} {len(sub):>6} {pred:>9.1%} {hit:>11.1%} {hit - pred:>+7.1%}")

    # ── F: SCENARIOS ──
    print(f"\n{'─' * 130}")
    print("  F. LEAD-BY-LEAD OLS vs XGB — Matched-Key and Additive Comparison")
    print(f"{'─' * 130}")
    print("\n  Recent XGB shadow monitoring snapshot:")
    print("  Lead  OLSKeys XGBKeys Match  Cov  Missing Conf Disag LiveBlk ScopeErr Shadow")
    print(f"  {'-' * 80}")
    for lead in LEAD_ORDER:
        monitor = shadow_by_lead.get(lead)
        if not monitor:
            print(
                f"  {lead:4s} {0:>7d} {0:>7d} {0:>5d} {'n/a':>4s} {0:>8d} {0:>4d} {0:>5d} {0:>7d} {0:>8d} {0:>6d}"
            )
            continue
        coverage_ratio = monitor.get("shadow_coverage_ratio")
        coverage_str = f"{coverage_ratio:.0%}" if coverage_ratio is not None else "n/a"
        print(
            f"  {lead:4s}"
            f" {monitor.get('ols_signal_keys', 0):>7d}"
            f" {monitor.get('xgb_signal_keys', 0):>7d}"
            f" {monitor.get('matched_signal_keys', 0):>5d}"
            f" {coverage_str:>4s}"
            f" {monitor.get('ols_without_xgb_keys', 0):>8d}"
            f" {monitor.get('xgb_confirmed_keys', 0):>4d}"
            f" {monitor.get('xgb_disagree_state_keys', 0):>5d}"
            f" {monitor.get('active_block_keys', 0):>7d}"
            f" {monitor.get('mis_scoped_active_block_keys', 0):>8d}"
            f" {monitor.get('shadow_candidate_keys', 0):>6d}"
        )

    for lead in LEAD_ORDER:
        ols_by_key = _rows_by_key(ols_all, lead)
        xgb_by_key = _rows_by_key(xgb_all, lead)
        if not ols_by_key and not xgb_by_key:
            continue

        matched_keys = sorted(set(ols_by_key) & set(xgb_by_key))
        ols_only_keys = sorted(set(ols_by_key) - set(xgb_by_key))
        xgb_only_keys = sorted(set(xgb_by_key) - set(ols_by_key))
        ols_matched = [ols_by_key[key] for key in matched_keys]
        xgb_matched = [xgb_by_key[key] for key in matched_keys]
        xgb_additive = [xgb_by_key[key] for key in xgb_only_keys]
        combined = list(ols_by_key.values()) + xgb_additive

        print(f"\n  ── {lead} ──")
        print(
            "  coverage: "
            f"OLS={len(ols_by_key)} | XGB={len(xgb_by_key)} | matched={len(matched_keys)} "
            f"| OLS-only={len(ols_only_keys)} | XGB-additive={len(xgb_only_keys)}"
        )
        if ols_matched:
            metrics(ols_matched, f"OLS {lead} matched keys")
            metrics(xgb_matched, f"XGB {lead} matched keys")
            brier(ols_matched, f"OLS {lead} matched keys")
            brier(xgb_matched, f"XGB {lead} matched keys")
        if xgb_additive:
            metrics(xgb_additive, f"XGB {lead} additive only")
            metrics(combined, f"COMBINED {lead}: OLS + XGB additive")

    print("\n  All-lead additive view:")
    ols_all_by_key = {row["key"]: row for row in ols_all}
    xgb_all_by_key = {row["key"]: row for row in xgb_all}
    xgb_all_additive = [
        xgb_all_by_key[key] for key in sorted(set(xgb_all_by_key) - set(ols_all_by_key))
    ]
    metrics(ols_all, "1. OLS ALL leads")
    metrics(xgb_all_additive, "2. XGB additive only (all leads)")
    metrics(ols_all + xgb_all_additive, "3. COMBINED: OLS + XGB additive (all leads)")

    # ── G: DIVERGENCE ──
    print(f"\n{'─' * 130}")
    print("  G. LIVE vs SIGNAL DIVERGENCE — Why Live YES Loses")
    print(f"{'─' * 130}")

    live_yes = [r for r in live_pos if r["side"] == "YES"]
    live_no = [r for r in live_pos if r["side"] == "NO"]
    sig_d1_yes = [r for r in ols_all if r["lead"] == "D-1" and r["side"] == "YES"]
    sig_d1_no = [r for r in ols_all if r["lead"] == "D-1" and r["side"] == "NO"]

    print(
        f"\n  {'Metric':25s} {'Live YES':>12} {'Signal YES':>12} {'Live NO':>12} {'Signal NO':>12}"
    )
    print(f"  {'─' * 25} {'─' * 12} {'─' * 12} {'─' * 12} {'─' * 12}")

    ly_n = len(live_yes)
    sy_n = len(sig_d1_yes)
    ln_n = len(live_no)
    sn_n = len(sig_d1_no)
    print(f"  {'N':25s} {ly_n:>12} {sy_n:>12} {ln_n:>12} {sn_n:>12}")

    ly_wr = sum(1 for r in live_yes if r["won"]) / ly_n * 100 if ly_n else 0
    sy_wr = sum(1 for r in sig_d1_yes if r["won"]) / sy_n * 100 if sy_n else 0
    ln_wr = sum(1 for r in live_no if r["won"]) / ln_n * 100 if ln_n else 0
    sn_wr = sum(1 for r in sig_d1_no if r["won"]) / sn_n * 100 if sn_n else 0
    print(f"  {'Win Rate':25s} {ly_wr:>11.1f}% {sy_wr:>11.1f}% {ln_wr:>11.1f}% {sn_wr:>11.1f}%")

    ly_pnl = sum(r["pnl"] for r in live_yes)
    sy_pnl = sum(r["pnl"] for r in sig_d1_yes)
    ln_pnl = sum(r["pnl"] for r in live_no)
    sn_pnl = sum(r["pnl"] for r in sig_d1_no)
    print(f"  {'P&L':25s} ${ly_pnl:>+11.0f} ${sy_pnl:>+11.0f} ${ln_pnl:>+11.0f} ${sn_pnl:>+11.0f}")

    ly_avg = np.mean([r["entry"] for r in live_yes]) if live_yes else 0
    sy_avg = np.mean([r["ask"] for r in sig_d1_yes]) if sig_d1_yes else 0
    ln_avg = np.mean([r["entry"] for r in live_no]) if live_no else 0
    sn_avg = np.mean([r["ask"] for r in sig_d1_no]) if sig_d1_no else 0
    print(
        f"  {'Avg Entry':25s} ${ly_avg:>11.3f} ${sy_avg:>11.3f} ${ln_avg:>11.3f} ${sn_avg:>11.3f}"
    )

    ly_shares = np.mean([r["shares"] for r in live_yes]) if live_yes else 0
    ln_shares = np.mean([r["shares"] for r in live_no]) if live_no else 0
    print(f"  {'Avg Shares (live)':25s} {ly_shares:>12.0f} {'—':>12} {ln_shares:>12.0f} {'—':>12}")

    ly_lotto = sum(1 for r in live_yes if r["is_lotto"]) / ly_n * 100 if ly_n else 0
    sy_lotto = sum(1 for r in sig_d1_yes if r["is_lotto"]) / sy_n * 100 if sy_n else 0
    print(f"  {'Lotto %':25s} {ly_lotto:>11.0f}% {sy_lotto:>11.0f}%")

    print(
        f"\n  Live NO WR ({ln_wr:.0f}%) >> Signal NO WR ({sn_wr:.0f}%) "
        f"because execution filters reject thin books"
    )


def _write_report(args):
    if not args.output_dir:
        _run_analysis(args)
        return None

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    report_path = output_dir / f"xgb_ols_post_epoch_{stamp}.md"

    with report_path.open("w", encoding="utf-8") as report_file:
        report_file.write("# XGB vs OLS Post-Epoch Analytics\n\n")
        report_file.write(f"- Generated: {datetime.now(timezone.utc).isoformat()}\n")
        report_file.write(
            f"- Scope: market_date >= {args.min_market_date}; leads={','.join(sorted(args.allowed_leads))}"
        )
        if args.live_cities_only:
            report_file.write("; current_live_cities_only")
        report_file.write(f"; shadow_hours={args.shadow_hours}")
        report_file.write("\n")
        report_file.write(
            "- Signal simulation is BBO-adjusted via post-epoch average side x tier spread haircuts derived from `bbo_history`.\n\n"
        )
        report_file.write("```text\n")
        with redirect_stdout(_Tee(sys.stdout, report_file)):
            _run_analysis(args)
        report_file.write("```\n")

    return report_path


def main(argv=None):
    args = parse_args(argv)
    report_path = _write_report(args)
    if report_path is not None:
        print(f"\nReport written: {report_path}")


if __name__ == "__main__":
    main()
