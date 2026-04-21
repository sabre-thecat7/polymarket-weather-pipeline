"""4-model comparison: OLS Raw vs OLS+Isotonic vs XGB vs XGB+CQR."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_conn
from v2.bucket_calibrator import BucketCalibrator

conn = get_conn("trading")
conn.execute("PRAGMA busy_timeout=60000")
US = set(c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") != "celsius")
cal = BucketCalibrator()
cal.load_from_db()

# Efficient: get positions then lookup signals per position
positions = conn.execute("""
    SELECT id, city, market_date, bucket, side, pnl, entry_price, exit_strategy
    FROM v2_positions WHERE status='closed' AND mode='dry' AND created_at>='2026-03-20'
""").fetchall()

T = []
for pid, city, mdate, bucket, side, pnl, entry, strat in positions:
    ols = conn.execute(
        "SELECT our_prob, mkt_prob, lead_hours FROM v2_signals "
        "WHERE city=? AND market_date=? AND bucket=? AND signal_source='ols' "
        "AND (variant IS NULL OR variant='ols_base') AND posterior_mean BETWEEN -30 AND 130 LIMIT 1",
        (city, mdate, bucket),
    ).fetchone()
    xgb = conn.execute(
        "SELECT our_prob, cqr_adjustment FROM v2_signals "
        "WHERE city=? AND market_date=? AND bucket=? AND signal_source='xgb' "
        "AND (variant='xgb_base' OR variant IS NULL) AND posterior_mean BETWEEN -30 AND 130 LIMIT 1",
        (city, mdate, bucket),
    ).fetchone()
    if not ols or not xgb or ols[0] is None or xgb[0] is None or ols[1] is None:
        continue
    op, mp, lead = ols
    xp, cqr = xgb
    cp = op
    if cal.is_calibrated(city, lead):
        cp = cal._calibrations[(city, lead)].apply(op)
    r = "US" if city in US else "IN"
    ld = "D0" if lead < 12 else "D1"
    ti = "lot" if entry < 0.10 else ("cor" if entry < 0.50 else "exp")
    eb = (
        "<3"
        if abs(op - mp) < 0.03
        else ("3-5" if abs(op - mp) < 0.05 else ("5-10" if abs(op - mp) < 0.10 else "10+"))
    )
    s = "Y" if side == "YES" else "N"
    os_ = (s == "Y" and op - mp > 0.03) or (s == "N" and op - mp < -0.03)
    xs_ = (s == "Y" and xp - mp > 0.03) or (s == "N" and xp - mp < -0.03)
    cs_ = (s == "Y" and cp - mp > 0.03) or (s == "N" and cp - mp < -0.03)
    cb = "C" if cqr and cqr < 0.5 else "G"
    qp = pnl * 0.5 if cb == "C" and s == "N" else pnl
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
            xs=xs_,
            cs=cs_,
            cb=cb,
            qp=qp,
        )
    )


def grp(title, kfn):
    gs = {}
    for t in T:
        gs.setdefault(kfn(t), []).append(t)
    print("\n  " + title)
    print("  %-12s| OLS Raw         | OLS+Isotonic    | XGB Simulated   | XGB+CQR         |" % "")
    print(
        "  %-12s| N  WR%%  P&L  PF | N  WR%%  P&L  PF | N  WR%%  P&L  PF | N  WR%%  P&L  PF |" % ""
    )
    print("  " + "-" * 12 + "+" + ("-" * 17 + "+") * 4)
    for k in sorted(gs):
        g = gs[k]

        def m(g2, pk="pnl"):
            n = len(g2)
            if n == 0:
                return 0, 0, 0, 0
            w = sum(1 for t in g2 if t[pk] > 0)
            p = sum(t[pk] for t in g2)
            wp = sum(t[pk] for t in g2 if t[pk] > 0)
            lp = abs(sum(t[pk] for t in g2 if t[pk] < 0))
            return n, w / n * 100, p, wp / lp if lp > 0 else 99

        on, owr, op, opf = m(g)
        cn, cwr, cpv, cpf = m([t for t in g if t["cs"]])
        xn, xwr, xpv, xpf = m([t for t in g if t["xs"]])
        xg = [t for t in g if t["xs"]]
        qn, qwr, qpv, qpf = m(xg, "qp")

        def f(v):
            return "%4.1f" % v if v < 50 else "   *"

        print(
            "  %-12s|%3d %3.0f%% %+5.0f %s|%3d %3.0f%% %+5.0f %s|%3d %3.0f%% %+5.0f %s|%3d %3.0f%% %+5.0f %s|"
            % (
                str(k),
                on,
                owr,
                op,
                f(opf),
                cn,
                cwr,
                cpv,
                f(cpf),
                xn,
                xwr,
                xpv,
                f(xpf),
                qn,
                qwr,
                qpv,
                f(qpf),
            )
        )


print("=" * 84)
print("  4-MODEL COMPARISON: %d matched trades (post-fix)" % len(T))
print("  OLS Raw=actual | Isotonic=OLS calibrated | XGB=if primary | XGB+CQR=with sizing")
print("=" * 84)
grp("SIDE", lambda t: t["s"])
grp("REGION*SIDE", lambda t: "%s %s" % (t["r"], t["s"]))
grp("LEAD", lambda t: t["l"])
grp("TIER", lambda t: t["ti"])
grp("EDGE", lambda t: t["eb"])
grp("EXIT", lambda t: t["st"])
