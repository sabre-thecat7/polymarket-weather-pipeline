"""A/B comparison: OLS Raw vs OLS+Isotonic vs XGB+Isotonic vs XGB+Isotonic+CQR.

Computes per-variant KPIs on post-retrain resolved trades:
  PF, Sharpe, Brier, WR, ROI, MAE, N trades

Breakdowns: side, region, lead, tier, edge bucket, D-2 analysis.
"""

import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_conn
from v2.bucket_calibrator import BucketCalibrator

# ── Load data ────────────────────────────────────────────────────────────

conn = get_conn("trading")
conn.execute("PRAGMA busy_timeout=60000")
US = set(c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") != "celsius")

# Load OLS and XGB calibrators
ols_cal = BucketCalibrator()
ols_cal.load_from_db(signal_source="ols")
xgb_cal = BucketCalibrator()
xgb_cal.load_from_db(signal_source="xgb")

# Get closed positions with both OLS and XGB signals matched
positions = conn.execute("""
    SELECT id, city, market_date, bucket, side, pnl, entry_price, exit_strategy
    FROM v2_positions WHERE status='closed' AND mode='dry' AND created_at>='2026-03-20'
""").fetchall()

T = []
for pid, city, mdate, bucket, side, pnl, entry, strat in positions:
    ols = conn.execute(
        "SELECT our_prob, mkt_prob, lead_hours, posterior_mean FROM v2_signals "
        "WHERE city=? AND market_date=? AND bucket=? AND signal_source='ols' "
        "AND (variant IS NULL OR variant='ols_base') AND posterior_mean BETWEEN -30 AND 130 LIMIT 1",
        (city, mdate, bucket),
    ).fetchone()
    xgb = conn.execute(
        "SELECT our_prob, cqr_adjustment, posterior_mean FROM v2_signals "
        "WHERE city=? AND market_date=? AND bucket=? AND signal_source='xgb' "
        "AND (variant='xgb_base' OR variant IS NULL) AND posterior_mean BETWEEN -30 AND 130 LIMIT 1",
        (city, mdate, bucket),
    ).fetchone()

    # Get WU actual for Brier/MAE
    wu = conn.execute(
        "SELECT max_temp FROM wu_daily WHERE city=? AND date=?", (city, mdate)
    ).fetchone()

    if not ols or not xgb or ols[0] is None or xgb[0] is None or ols[1] is None:
        continue

    op, mp, lead, ols_mean = ols
    xp, cqr, xgb_mean = xgb
    actual = wu[0] if wu and wu[0] is not None else None

    # Apply isotonic calibration
    ols_cal_prob = op
    if ols_cal.is_calibrated(city, lead):
        ols_cal_prob = ols_cal._calibrations[(city, lead)].apply(op)
    xgb_cal_prob = xp
    if xgb_cal.is_calibrated(city, lead):
        xgb_cal_prob = xgb_cal._calibrations[(city, lead)].apply(xp)

    r = "US" if city in US else "INTL"
    ld = "D-0" if lead < 12 else ("D-1" if lead < 36 else "D-2")
    ti = "lotto" if entry < 0.10 else ("core" if entry < 0.50 else "expensive")
    eb = (
        "<3%"
        if abs(op - mp) < 0.03
        else ("3-5%" if abs(op - mp) < 0.05 else ("5-10%" if abs(op - mp) < 0.10 else "10%+"))
    )
    s = "Y" if side == "YES" else "N"

    # Would each model agree with the trade?
    os_ = (s == "Y" and op - mp > 0.03) or (s == "N" and op - mp < -0.03)
    cs_ = (s == "Y" and ols_cal_prob - mp > 0.03) or (s == "N" and ols_cal_prob - mp < -0.03)
    xs_ = (s == "Y" and xgb_cal_prob - mp > 0.03) or (s == "N" and xgb_cal_prob - mp < -0.03)
    cb = "C" if cqr and cqr < 0.5 else "G"
    qp = pnl * 0.5 if cb == "C" and s == "N" else pnl

    # Brier score components (how calibrated is each model's probability?)
    won = 1.0 if pnl > 0 else 0.0

    T.append(
        dict(
            s=s,
            pnl=pnl,
            r=r,
            l=ld,
            ti=ti,
            eb=eb,
            st=strat or "?",
            os=os_,
            cs=cs_,
            xs=xs_,
            cb=cb,
            qp=qp,
            op=op,
            cp=ols_cal_prob,
            xp=xgb_cal_prob,
            mp=mp,
            won=won,
            ols_mean=ols_mean,
            xgb_mean=xgb_mean,
            actual=actual,
            city=city,
            lead=lead,
            entry=entry,
        )
    )

conn.close()


# ── KPI computation ──────────────────────────────────────────────────────


def compute_kpis(trades, pnl_key="pnl"):
    """Compute full KPI suite for a set of trades."""
    if not trades:
        return {"N": 0, "WR": 0, "PnL": 0, "PF": 0, "Sharpe": 0, "Brier": 0, "ROI": 0, "MAE": 0}
    n = len(trades)
    wins = sum(1 for t in trades if t[pnl_key] > 0)
    pnls = [t[pnl_key] for t in trades]
    total_pnl = sum(pnls)
    win_pnl = sum(p for p in pnls if p > 0)
    loss_pnl = abs(sum(p for p in pnls if p < 0))
    pf = win_pnl / loss_pnl if loss_pnl > 0 else 99.0
    wr = wins / n * 100

    # Sharpe (annualized, daily granularity)
    if len(pnls) > 1:
        daily_std = float(np.std(pnls))
        daily_mean = float(np.mean(pnls))
        sharpe = (daily_mean / daily_std * math.sqrt(252)) if daily_std > 0 else 0
    else:
        sharpe = 0

    # ROI
    wagered = sum(t["entry"] for t in trades if t["entry"] > 0)
    roi = total_pnl / wagered * 100 if wagered > 0 else 0

    # Brier score (lower = better calibrated)
    brier_scores = []
    for t in trades:
        brier_scores.append((t.get("_prob", 0.5) - t["won"]) ** 2)
    brier = float(np.mean(brier_scores)) if brier_scores else 0

    # MAE (point prediction vs actual)
    maes = []
    for t in trades:
        if t.get("actual") is not None and t.get("_mean") is not None:
            maes.append(abs(t["_mean"] - t["actual"]))
    mae = float(np.mean(maes)) if maes else 0

    return {
        "N": n,
        "WR": wr,
        "PnL": total_pnl,
        "PF": pf,
        "Sharpe": sharpe,
        "Brier": brier,
        "ROI": roi,
        "MAE": mae,
    }


def annotate(trades, prob_key, mean_key):
    """Add _prob and _mean keys for KPI computation."""
    for t in trades:
        t["_prob"] = t[prob_key]
        t["_mean"] = t.get(mean_key)
    return trades


def fmt_row(label, ols_kpi, iso_kpi, xgb_kpi, cqr_kpi):
    """Format one comparison row."""

    def f(k):
        def v(d):
            val = d[k]
            if k == "N":
                return f"{val:>4d}"
            if k == "WR":
                return f"{val:>4.0f}%"
            if k == "PnL":
                return f"${val:>+6.0f}"
            if k == "PF":
                return f"{val:>5.2f}" if val < 50 else "    *"
            if k == "Sharpe":
                return f"{val:>5.1f}"
            if k == "Brier":
                return f"{val:>.3f}"
            if k == "ROI":
                return f"{val:>+5.0f}%"
            if k == "MAE":
                return f"{val:>5.2f}" if val > 0 else "  n/a"
            return str(val)

        return v

    fv = f
    parts = []
    for d in [ols_kpi, iso_kpi, xgb_kpi, cqr_kpi]:
        parts.append(
            f"{fv('N')(d)} {fv('WR')(d)} {fv('PnL')(d)} {fv('PF')(d)} {fv('Sharpe')(d)} {fv('Brier')(d)}"
        )
    return f"  {label:16s}|{'|'.join(parts)}|"


def print_section(title, group_fn, keys=None):
    """Print a comparison table grouped by group_fn."""
    groups = {}
    for t in T:
        k = group_fn(t)
        groups.setdefault(k, []).append(t)

    print(f"\n  {title}")
    hdr = f"{'':16s}|{'  OLS Raw       ':^37s}|{'  OLS+Isotonic  ':^37s}|{'  XGB+Isotonic  ':^37s}|{'  XGB+Iso+CQR   ':^37s}|"
    sub = f"{'':16s}|{'   N  WR   P&L    PF Sharp Brier':^37s}|{'   N  WR   P&L    PF Sharp Brier':^37s}|{'   N  WR   P&L    PF Sharp Brier':^37s}|{'   N  WR   P&L    PF Sharp Brier':^37s}|"
    print(f"  {hdr}")
    print(f"  {sub}")
    print(f"  {'─' * 16}+{'─' * 37}+{'─' * 37}+{'─' * 37}+{'─' * 37}+")

    for k in keys or sorted(groups):
        if k not in groups:
            continue
        g = groups[k]

        # OLS Raw = all trades
        ols_trades = annotate(list(g), "op", "ols_mean")
        ols_kpi = compute_kpis(ols_trades)

        # OLS+Isotonic = trades isotonic agrees with
        iso_trades = annotate([t for t in g if t["cs"]], "cp", "ols_mean")
        iso_kpi = compute_kpis(iso_trades)

        # XGB+Isotonic = trades XGB isotonic agrees with
        xgb_trades = annotate([t for t in g if t["xs"]], "xp", "xgb_mean")
        xgb_kpi = compute_kpis(xgb_trades)

        # XGB+Isotonic+CQR = XGB trades with CQR sizing
        cqr_trades = annotate([t for t in g if t["xs"]], "xp", "xgb_mean")
        cqr_kpi = compute_kpis(cqr_trades, "qp")

        print(fmt_row(str(k), ols_kpi, iso_kpi, xgb_kpi, cqr_kpi))


# ── Main output ──────────────────────────────────────────────────────────

print("=" * 170)
print(f"  A/B COMPARISON: {len(T)} matched trades (post-fix, post-retrain)")
print(
    "  OLS Raw=actual | OLS+Isotonic=calibrated OLS | XGB+Isotonic=XGB calibrated | XGB+Iso+CQR=with sizing"
)
print("=" * 170)

print_section("BY SIDE", lambda t: t["s"], ["Y", "N"])
print_section(
    "BY REGION x SIDE", lambda t: f"{t['r']} {t['s']}", ["US Y", "US N", "INTL Y", "INTL N"]
)
print_section("BY LEAD", lambda t: t["ld"], ["D-0", "D-1", "D-2"])
print_section("BY TIER", lambda t: t["ti"], ["lotto", "core", "expensive"])
print_section("BY EDGE BUCKET", lambda t: t["eb"], ["<3%", "3-5%", "5-10%", "10%+"])
print_section("BY EXIT STRATEGY", lambda t: t["st"])

# CQR band breakdown for INTL NO
print("\n  CQR BAND (INTL NO)")
for band, label in [("C", "caution"), ("G", "go")]:
    g = [t for t in T if t["r"] == "INTL" and t["s"] == "N" and t["cb"] == band]
    if not g:
        continue
    n = len(g)
    w = sum(1 for t in g if t["pnl"] > 0)
    p = sum(t["pnl"] for t in g)
    qp = sum(t["qp"] for t in g)
    wp = sum(t["pnl"] for t in g if t["pnl"] > 0)
    lp = abs(sum(t["pnl"] for t in g if t["pnl"] < 0))
    pf = wp / lp if lp > 0 else 99
    print(
        f"  {label:16s} N={n:>3d} WR={w / n * 100:>4.0f}% P&L=${p:>+6.0f} PF={pf:>5.2f} | CQR_P&L=${qp:>+6.0f}"
    )

# Summary recommendation
print(f"\n{'=' * 170}")
print("  SUMMARY")
all_ols = compute_kpis(annotate(list(T), "op", "ols_mean"))
all_iso = compute_kpis(annotate([t for t in T if t["cs"]], "cp", "ols_mean"))
all_xgb = compute_kpis(annotate([t for t in T if t["xs"]], "xp", "xgb_mean"))
all_cqr = compute_kpis(annotate([t for t in T if t["xs"]], "xp", "xgb_mean"), "qp")
print(
    f"  {'Model':20s} {'N':>4s} {'WR':>5s} {'P&L':>7s} {'PF':>6s} {'Sharpe':>7s} {'Brier':>6s} {'ROI':>6s} {'MAE':>6s}"
)
print(
    f"  {'─' * 20} {'─' * 4} {'─' * 5} {'─' * 7} {'─' * 6} {'─' * 7} {'─' * 6} {'─' * 6} {'─' * 6}"
)
for name, kpi in [
    ("OLS Raw", all_ols),
    ("OLS+Isotonic", all_iso),
    ("XGB+Isotonic", all_xgb),
    ("XGB+Iso+CQR", all_cqr),
]:
    pf_s = f"{kpi['PF']:>6.2f}" if kpi["PF"] < 50 else "     *"
    mae_s = f"{kpi['MAE']:>6.2f}" if kpi["MAE"] > 0 else "   n/a"
    print(
        f"  {name:20s} {kpi['N']:>4d} {kpi['WR']:>4.0f}% ${kpi['PnL']:>+6.0f} {pf_s} {kpi['Sharpe']:>7.1f} {kpi['Brier']:>.4f} {kpi['ROI']:>+5.0f}% {mae_s}"
    )
