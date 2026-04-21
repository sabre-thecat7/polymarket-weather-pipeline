"""
Post-backtest analysis: compare OLS vs XGB, simulate isotonic + CQR effects.

Run AFTER backtester completes:
    python -m scripts.backtest_analysis

Analyzes:
1. OLS vs XGB raw bucket accuracy + market edge P&L
2. Isotonic calibration simulation (per-bucket probability recalibration)
3. CQR simulation (quantile interval width → confidence gate)
4. Combined: OLS + isotonic, XGB + CQR, etc.
5. Breakdown by: side, lead, region, tier, edge bucket
"""

import json
import os
import sqlite3
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_conn

US_CITIES = [c for c in config.CITIES if config.CITIES[c].get("temperature_unit") != "celsius"]
INTL_CITIES = [c for c in config.CITIES if config.CITIES[c].get("temperature_unit") == "celsius"]

DEFAULT_SLIPPAGE_PCT = 0.02
BANKROLL = config.BANKROLL
MIN_EDGE = 0.03
MAX_EDGE = 0.15


def _load_results(table="backtest_results"):
    """Load backtest results from DB."""
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(f"SELECT * FROM {table} ORDER BY city, date, lead_hours").fetchall()
    conn.close()
    results = []
    for r in rows:
        d = dict(r)
        d["hit"] = bool(d["hit"])
        d["bucket_probs"] = json.loads(d["bucket_probs"])
        d["clim_probs"] = json.loads(d["clim_probs"])
        d["edges"] = json.loads(d["edges"])
        if d.get("market_prices"):
            d["market_prices"] = json.loads(d["market_prices"])
        if d.get("market_edges"):
            d["market_edges"] = json.loads(d["market_edges"])
        results.append(d)
    return results


def _simulate_isotonic(results):
    """Simulate isotonic calibration on bucket probabilities.

    Walk-forward: for each (city, lead), fit isotonic on all prior dates,
    then apply to current date. This prevents data leakage.
    """
    from sklearn.isotonic import IsotonicRegression

    # Group by (city, lead) for per-segment calibration
    groups = defaultdict(list)
    for r in results:
        groups[(r["city"], r["lead_hours"])].append(r)

    calibrated = []
    for key, group in groups.items():
        group.sort(key=lambda x: x["date"])

        # Walk-forward: train on dates before current
        train_probs = []
        train_hits = []
        for i, r in enumerate(group):
            if i < 10:
                # Not enough training data — use raw probs
                calibrated.append({**r, "isotonic_bucket_probs": r["bucket_probs"]})
                continue

            # Fit isotonic on all prior dates
            if len(train_probs) >= 10:
                iso = IsotonicRegression(y_min=0.001, y_max=0.999, out_of_bounds="clip")
                iso.fit(train_probs, train_hits)

                # Apply to current date's bucket probs
                iso_probs = {}
                for label, prob in r["bucket_probs"].items():
                    iso_probs[label] = float(iso.predict([prob])[0])

                # Normalize
                total = sum(iso_probs.values())
                if total > 0:
                    iso_probs = {k: v / total for k, v in iso_probs.items()}
            else:
                iso_probs = r["bucket_probs"]

            calibrated.append({**r, "isotonic_bucket_probs": iso_probs})

            # Add current date to training set
            for label, prob in r["bucket_probs"].items():
                train_probs.append(prob)
                train_hits.append(1.0 if label == r["actual_bucket"] else 0.0)

    return calibrated


def _simulate_cqr(results):
    """Simulate CQR (Conformal Quantile Regression) gating.

    Uses posterior_std as proxy for prediction interval width.
    Walk-forward: compute rolling percentiles of posterior_std,
    classify as "confident" (narrow) or "cautious" (wide).
    """
    # Group by (city, lead)
    groups = defaultdict(list)
    for r in results:
        groups[(r["city"], r["lead_hours"])].append(r)

    cqr_results = []
    for key, group in groups.items():
        group.sort(key=lambda x: x["date"])
        stds = []
        for i, r in enumerate(group):
            std = r.get("posterior_std", 0) or 0
            if i < 20 or not stds:
                # Not enough history — mark as neutral
                cqr_results.append({**r, "cqr_confidence": "neutral", "cqr_percentile": 0.5})
            else:
                # Rolling percentile of std
                pctl = sum(1 for s in stds if s <= std) / len(stds)
                if pctl < 0.5:
                    conf = "confident"  # narrow interval — model is sure
                elif pctl > 0.8:
                    conf = "cautious"  # wide interval — model is uncertain
                else:
                    conf = "neutral"
                cqr_results.append({**r, "cqr_confidence": conf, "cqr_percentile": round(pctl, 3)})
            stds.append(std)

    return cqr_results


def _simulate_trades(
    results, probs_key="bucket_probs", min_edge=MIN_EDGE, max_edge=MAX_EDGE, cqr_gate=None, label=""
):
    """Simulate trades from backtest results using market prices.

    Args:
        results: list of backtest result dicts
        probs_key: which bucket_probs to use ('bucket_probs' or 'isotonic_bucket_probs')
        min_edge: minimum edge to enter
        max_edge: maximum edge cap
        cqr_gate: if set, only trade when cqr_confidence matches this value
        label: description for output
    """
    trades = []
    for r in results:
        mkt_prices = r.get("market_prices")
        if not mkt_prices:
            continue

        bucket_probs = r.get(probs_key, r["bucket_probs"])

        # CQR gate
        if (
            cqr_gate
            and r.get("cqr_confidence") != cqr_gate
            and r.get("cqr_confidence") != "neutral"
        ):
            continue

        for label_b, model_prob in bucket_probs.items():
            if label_b not in mkt_prices:
                continue
            mkt_price = mkt_prices[label_b]
            if mkt_price < 0.01 or mkt_price > 0.99:
                continue

            # Determine side
            if model_prob > mkt_price:
                side = "YES"
                edge = model_prob - mkt_price
                entry = mkt_price * (1 + DEFAULT_SLIPPAGE_PCT)
            elif (1 - model_prob) > (1 - mkt_price):
                side = "NO"
                edge = (1 - model_prob) - (1 - mkt_price)
                entry = (1 - mkt_price) * (1 + DEFAULT_SLIPPAGE_PCT)
            else:
                continue

            if edge < min_edge or edge > max_edge:
                continue

            # Tier
            if side == "YES" and mkt_price < 0.10:
                tier = "lotto"
            elif side == "NO" and mkt_price >= 0.50:
                tier = "no_expensive"
            elif side == "NO" and 0.10 <= mkt_price < 0.50:
                tier = "no_core"
            else:
                tier = "yes_edge"

            # Kelly sizing
            if side == "YES":
                kelly = min(edge / (1 - mkt_price), 0.25) if mkt_price < 1 else 0
            else:
                kelly = min(edge / mkt_price, 0.25) if mkt_price > 0 else 0
            size = min(kelly * BANKROLL * 0.5, 50)  # Half-Kelly, $50 cap per signal
            if size < 1:
                continue

            # Resolution
            won = r["actual_bucket"] == label_b
            if side == "YES":
                pnl = (1 - entry) * size if won else -entry * size
            else:
                pnl = entry * size if not won else -(1 - entry) * size

            trades.append(
                {
                    "city": r["city"],
                    "date": r["date"],
                    "lead_hours": r["lead_hours"],
                    "bucket": label_b,
                    "side": side,
                    "tier": tier,
                    "model_prob": round(model_prob, 4),
                    "mkt_price": round(mkt_price, 4),
                    "edge": round(edge, 4),
                    "entry": round(entry, 4),
                    "size": round(size, 2),
                    "won": won,
                    "pnl": round(pnl, 2),
                    "region": "US" if r["city"] in US_CITIES else "INTL",
                }
            )

    return trades


def _report(trades, label=""):
    """Print trade summary with KPIs."""
    if not trades:
        print(f"  {label}: NO TRADES")
        return {}

    n = len(trades)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    losses = n - wins
    total_pnl = sum(t["pnl"] for t in trades)
    gp = sum(t["pnl"] for t in trades if t["pnl"] > 0)
    gl = abs(sum(t["pnl"] for t in trades if t["pnl"] < 0))
    pf = gp / gl if gl > 0 else float("inf")
    wr = wins / n * 100 if n else 0
    total_risked = sum(t["entry"] * t["size"] for t in trades)
    roi = total_pnl / total_risked * 100 if total_risked else 0

    # Sharpe (daily)
    from collections import Counter

    daily_pnl = Counter()
    for t in trades:
        daily_pnl[t["date"]] += t["pnl"]
    daily_vals = list(daily_pnl.values())
    sharpe = (
        (np.mean(daily_vals) / np.std(daily_vals) * np.sqrt(252))
        if len(daily_vals) > 1 and np.std(daily_vals) > 0
        else 0
    )

    # Brier score
    brier_scores = []
    for t in trades:
        outcome = 1.0 if t["won"] else 0.0
        if t["side"] == "YES":
            brier_scores.append((t["model_prob"] - outcome) ** 2)
        else:
            brier_scores.append(((1 - t["model_prob"]) - (1 - outcome)) ** 2)
    brier = np.mean(brier_scores) if brier_scores else 0

    # Max drawdown
    cumul = 0
    peak = 0
    mdd = 0
    for pnl_val in sorted(daily_pnl.items()):
        cumul += pnl_val[1]
        if cumul > peak:
            peak = cumul
        dd = peak - cumul
        if dd > mdd:
            mdd = dd

    print(f"  {label}")
    print(f"    Trades: {n} ({wins}W/{losses}L, {wr:.1f}% WR)")
    print(f"    P&L: ${total_pnl:+,.2f}  ROI: {roi:.1f}%")
    print(f"    PF: {pf:.2f}  Sharpe: {sharpe:.2f}  Brier: {brier:.4f}")
    print(f"    MaxDD: ${mdd:.2f}  Risked: ${total_risked:,.2f}")

    return {
        "label": label,
        "n": n,
        "wins": wins,
        "wr": wr,
        "pnl": total_pnl,
        "roi": roi,
        "pf": pf,
        "sharpe": sharpe,
        "brier": brier,
        "mdd": mdd,
    }


def _breakdown(trades, label=""):
    """Print breakdown by side, lead, region, tier, edge bucket."""
    if not trades:
        return

    def _sub(subset, name):
        if not subset:
            return
        n = len(subset)
        w = sum(1 for t in subset if t["pnl"] > 0)
        pnl = sum(t["pnl"] for t in subset)
        gp = sum(t["pnl"] for t in subset if t["pnl"] > 0)
        gl = abs(sum(t["pnl"] for t in subset if t["pnl"] < 0))
        pf = gp / gl if gl else float("inf")
        print(
            f"      {name:<20} {n:>5} trades  {w:>5}W  {w / n * 100:>5.1f}%  ${pnl:>+9.2f}  PF {pf:.2f}"
        )

    print(f"\n  --- {label} Breakdown ---")

    print("    By Side:")
    for s in ["YES", "NO"]:
        _sub([t for t in trades if t["side"] == s], s)

    print("    By Lead:")
    for lh in sorted(set(t["lead_hours"] for t in trades)):
        _sub([t for t in trades if t["lead_hours"] == lh], f"D-{lh // 24}")

    print("    By Region:")
    for reg in ["US", "INTL"]:
        _sub([t for t in trades if t["region"] == reg], reg)

    print("    By Tier:")
    for tier in ["lotto", "yes_edge", "no_core", "no_expensive"]:
        _sub([t for t in trades if t["tier"] == tier], tier)

    print("    By Edge Bucket:")
    for lo, hi, name in [
        (0.03, 0.05, "3-5%"),
        (0.05, 0.07, "5-7%"),
        (0.07, 0.10, "7-10%"),
        (0.10, 0.15, "10-15%"),
    ]:
        _sub([t for t in trades if lo <= t["edge"] < hi], name)


def main():
    # Load results
    print("Loading OLS backtest results...")
    ols_results = _load_results("backtest_results")
    print(f"  {len(ols_results)} OLS predictions")

    xgb_results = []
    try:
        xgb_results = _load_results("backtest_results_xgb")
        print(f"  {len(xgb_results)} XGB predictions")
    except Exception:
        print("  No XGB results (backtest_results_xgb table not found)")

    if not ols_results:
        print("ERROR: No backtest results found. Run backtester first.")
        return

    # Filter to results with market prices
    ols_priced = [r for r in ols_results if r.get("market_prices")]
    xgb_priced = [r for r in xgb_results if r.get("market_prices")]
    print(f"  {len(ols_priced)} OLS with market prices, {len(xgb_priced)} XGB with market prices")

    # === 1. Raw model comparison ===
    print(f"\n{'=' * 70}")
    print("1. RAW MODEL COMPARISON (bucket hit rate + MAE)")
    print(f"{'=' * 70}")

    for name, res in [("OLS", ols_results), ("XGB", xgb_results)]:
        if not res:
            continue
        hits = sum(1 for r in res if r["hit"])
        mae = np.mean([r["abs_error"] for r in res])
        # By lead
        print(
            f"\n  {name}: {len(res)} predictions, {hits}/{len(res)} hits ({hits / len(res) * 100:.1f}%), MAE={mae:.2f}"
        )
        for lh in [0, 24, 48, 72]:
            sub = [r for r in res if r["lead_hours"] == lh]
            if sub:
                h = sum(1 for r in sub if r["hit"])
                m = np.mean([r["abs_error"] for r in sub])
                print(
                    f"    D-{lh // 24}: {len(sub)} pred, {h}/{len(sub)} ({h / len(sub) * 100:.1f}%), MAE={m:.2f}"
                )

    # === 2. Trade simulation: OLS raw ===
    print(f"\n{'=' * 70}")
    print("2. TRADE SIMULATION: OLS RAW vs XGB RAW")
    print(f"{'=' * 70}")

    ols_trades = _simulate_trades(ols_priced, label="OLS Raw")
    kpi_ols = _report(ols_trades, "OLS Raw")
    _breakdown(ols_trades, "OLS Raw")

    if xgb_priced:
        xgb_trades = _simulate_trades(xgb_priced, label="XGB Raw")
        kpi_xgb = _report(xgb_trades, "XGB Raw")
        _breakdown(xgb_trades, "XGB Raw")

    # === 3. Isotonic calibration ===
    print(f"\n{'=' * 70}")
    print("3. ISOTONIC CALIBRATION SIMULATION")
    print(f"{'=' * 70}")

    print("\n  Fitting isotonic (walk-forward) on OLS...")
    ols_iso = _simulate_isotonic(ols_priced)
    ols_iso_trades = _simulate_trades(
        ols_iso, probs_key="isotonic_bucket_probs", label="OLS+Isotonic"
    )
    kpi_ols_iso = _report(ols_iso_trades, "OLS + Isotonic")
    _breakdown(ols_iso_trades, "OLS + Isotonic")

    if xgb_priced:
        print("\n  Fitting isotonic (walk-forward) on XGB...")
        xgb_iso = _simulate_isotonic(xgb_priced)
        xgb_iso_trades = _simulate_trades(
            xgb_iso, probs_key="isotonic_bucket_probs", label="XGB+Isotonic"
        )
        kpi_xgb_iso = _report(xgb_iso_trades, "XGB + Isotonic")
        _breakdown(xgb_iso_trades, "XGB + Isotonic")

    # === 4. CQR gating ===
    print(f"\n{'=' * 70}")
    print("4. CQR CONFIDENCE GATING SIMULATION")
    print(f"{'=' * 70}")

    ols_cqr = _simulate_cqr(ols_priced)

    # Show distribution
    conf_dist = defaultdict(int)
    for r in ols_cqr:
        conf_dist[r.get("cqr_confidence", "?")] += 1
    print(f"\n  OLS CQR distribution: {dict(conf_dist)}")

    # Trade with confident only
    ols_cqr_conf = _simulate_trades(ols_cqr, cqr_gate="confident", label="OLS CQR-Confident")
    kpi_cqr_conf = _report(ols_cqr_conf, "OLS (CQR confident only)")
    _breakdown(ols_cqr_conf, "OLS CQR-Confident")

    # Trade with NO cautious removed
    ols_cqr_no_caution = [r for r in ols_cqr if not (r.get("cqr_confidence") == "cautious")]
    ols_no_caution_trades = _simulate_trades(ols_cqr_no_caution, label="OLS CQR-NoCaution")
    kpi_no_caution = _report(ols_no_caution_trades, "OLS (remove cautious)")

    if xgb_priced:
        xgb_cqr = _simulate_cqr(xgb_priced)
        conf_dist_x = defaultdict(int)
        for r in xgb_cqr:
            conf_dist_x[r.get("cqr_confidence", "?")] += 1
        print(f"\n  XGB CQR distribution: {dict(conf_dist_x)}")

        xgb_cqr_conf = _simulate_trades(xgb_cqr, cqr_gate="confident", label="XGB CQR-Confident")
        kpi_xgb_cqr = _report(xgb_cqr_conf, "XGB (CQR confident only)")
        _breakdown(xgb_cqr_conf, "XGB CQR-Confident")

    # === 5. Combined: isotonic + CQR ===
    print(f"\n{'=' * 70}")
    print("5. COMBINED: ISOTONIC + CQR")
    print(f"{'=' * 70}")

    # OLS + isotonic + CQR confident
    ols_iso_cqr = _simulate_cqr(_simulate_isotonic(ols_priced))
    ols_iso_cqr_trades = _simulate_trades(
        ols_iso_cqr, probs_key="isotonic_bucket_probs", cqr_gate="confident", label="OLS+Iso+CQR"
    )
    kpi_combo = _report(ols_iso_cqr_trades, "OLS + Isotonic + CQR confident")
    _breakdown(ols_iso_cqr_trades, "OLS+Iso+CQR")

    # === 6. Summary comparison table ===
    print(f"\n{'=' * 70}")
    print("6. SUMMARY COMPARISON")
    print(f"{'=' * 70}")
    all_kpis = [
        k
        for k in [
            kpi_ols,
            kpi_xgb if xgb_priced else None,
            kpi_ols_iso,
            kpi_xgb_iso if xgb_priced else None,
            kpi_cqr_conf,
            kpi_no_caution,
            kpi_xgb_cqr if xgb_priced else None,
            kpi_combo,
        ]
        if k
    ]

    print(
        f"\n  {'Strategy':<30} {'N':>5} {'WR%':>6} {'P&L':>10} {'ROI%':>6} {'PF':>6} {'Sharpe':>7} {'Brier':>7} {'MaxDD':>8}"
    )
    print(f"  {'─' * 91}")
    for k in all_kpis:
        print(
            f"  {k['label']:<30} {k['n']:>5} {k['wr']:>5.1f}% ${k['pnl']:>+9.2f} {k['roi']:>5.1f}% {k['pf']:>6.2f} {k['sharpe']:>7.2f} {k['brier']:>7.4f} ${k['mdd']:>7.2f}"
        )


if __name__ == "__main__":
    main()
