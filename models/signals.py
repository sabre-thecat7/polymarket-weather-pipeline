"""
Trading signal generator for Polymarket weather markets.

Compares model bucket probabilities to market prices, computes edge
and Kelly-optimal position sizes for each bucket.

Usage:
    python -m models.signals                    # Today's NYC signals
    python -m models.signals 2026-03-10         # Specific date
    python -m models.signals 2026-03-10 --lead 48  # At D-2 lead
"""

import re
import sqlite3
import sys
from datetime import datetime
from typing import Optional

import numpy as np

sys.path.insert(0, __file__.rsplit("/", 2)[0])
import config
from models.bayesian_temp import BayesianTempModel


def parse_bucket_boundaries(label: str, mid_f: float) -> tuple[float, float]:
    """
    Parse a Polymarket bucket label into (lo, hi) boundaries.

    Examples:
        "...51°F or below..." → (-inf, 52)
        "...between 52-53°F..." → (52, 54)
        "...66°F or higher..." → (66, inf)
    """
    # "N°F or below" / "N°F or lower"
    m = re.search(r"(\d+)°F or (?:below|lower)", label)
    if m:
        return -np.inf, float(m.group(1)) + 1  # "51 or below" means < 52

    # "N°F or higher" / "N°F or above"
    m = re.search(r"(\d+)°F or (?:higher|above)", label)
    if m:
        return float(m.group(1)), np.inf

    # "between N-M°F"
    m = re.search(r"between (\d+)-(\d+)°F", label)
    if m:
        return float(m.group(1)), float(m.group(2)) + 1  # "52-53" means [52, 54)

    # Fallback: use mid_f ± 1
    return mid_f - 1, mid_f + 1


def load_market_buckets(
    target_date: str, city: str = "NYC", db_path: Optional[str] = None
) -> list[dict]:
    """
    Load the latest market snapshot for a target date.

    Returns list of dicts with keys:
        label, mid_f, lo, hi, yes_price, volume, condition_id, clob_token_yes
    """
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("""
            WITH latest AS (
                SELECT bucket_label, bucket_mid_f, yes_price, volume,
                       condition_id, clob_token_yes,
                       ROW_NUMBER() OVER (
                           PARTITION BY bucket_label
                           ORDER BY fetch_ts DESC
                       ) AS rn
                FROM market_snapshots
                WHERE market_date = ? AND city = ?
            )
            SELECT * FROM latest WHERE rn = 1
            ORDER BY bucket_mid_f
        """, [target_date, city]).fetchall()
    finally:
        conn.close()

    buckets = []
    for r in rows:
        lo, hi = parse_bucket_boundaries(r["bucket_label"], r["bucket_mid_f"])
        buckets.append({
            "label": r["bucket_label"],
            "mid_f": r["bucket_mid_f"],
            "lo": lo,
            "hi": hi,
            "yes_price": r["yes_price"],
            "volume": r["volume"],
            "condition_id": r["condition_id"],
            "clob_token_yes": r["clob_token_yes"],
        })

    return buckets


def kelly_fraction(our_prob: float, market_prob: float) -> float:
    """
    Kelly criterion for a binary bet.

    f* = (p * (1/q) - 1) / ((1/q) - 1)

    where p = our probability, q = market price (implied prob).
    Returns fraction of bankroll to bet. Negative means bet NO.
    Capped at ±0.25 (quarter-Kelly for safety).
    """
    if market_prob <= 0.001 or market_prob >= 0.999:
        return 0.0
    if our_prob <= 0.0 or our_prob >= 1.0:
        return 0.0

    # Odds offered by market (decimal)
    odds = 1.0 / market_prob

    # Kelly for YES bet: edge / odds
    # f = (p * odds - 1) / (odds - 1)
    f_yes = (our_prob * odds - 1) / (odds - 1)

    # Cap at quarter-Kelly for practical sizing
    return max(-0.25, min(0.25, f_yes))


def tier_cap(side: str, yes_price: float, kelly_size: float,
             bankroll: float) -> float:
    """
    Apply tier-based position caps.

    Tiers (based on cost to enter the position):
        Lotto:     YES < $0.10              → max $2
        Core:      YES $0.10-$0.50          → max 5% bankroll
        Expensive: YES > $0.50 or any NO    → max 4% bankroll

    Returns capped size in USD.
    """
    if side == "YES" and yes_price < 0.10:
        # Lotto tier — cheap longshots
        return min(kelly_size, 2.0)
    elif side == "YES" and yes_price <= 0.50:
        # Core tier — bread and butter
        return min(kelly_size, bankroll * 0.05)
    else:
        # Expensive YES (>50¢) or any NO position
        return min(kelly_size, bankroll * 0.04)


def _load_deployed_capital(db_path: str, exclude_date: Optional[str] = None) -> float:
    """
    Sum capital deployed in unresolved markets from the positions table.
    Returns 0.0 if no positions table exists yet.
    """
    conn = sqlite3.connect(db_path)
    try:
        # Check if positions table exists
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='positions'"
        ).fetchone()
        if not exists:
            return 0.0

        query = "SELECT COALESCE(SUM(cost_basis), 0) FROM positions WHERE status = 'open'"
        params = []
        if exclude_date:
            query += " AND market_date != ?"
            params.append(exclude_date)
        row = conn.execute(query, params).fetchone()
        return float(row[0])
    finally:
        conn.close()


# Maximum fraction of bankroll deployed across all active positions.
MAX_PORTFOLIO_EXPOSURE = 0.25


def generate_signals(
    target_date: str,
    lead_hours: int = 0,
    city: str = "NYC",
    db_path: Optional[str] = None,
    bankroll: float = 1000.0,
) -> dict:
    """
    Generate trade signals for a target date.

    Returns dict with:
        - signals: list of per-bucket signals with edge, kelly, tier, size
        - summary: overall recommendation
        - model_info: posterior mean/std, lead, etc.
        - portfolio: deployed capital, remaining budget
    """
    db_path = db_path or config.DB_PATH

    # Load market buckets.
    market_buckets = load_market_buckets(target_date, city, db_path)
    if not market_buckets:
        return {"error": f"No market data for {city} {target_date}"}

    # Build bucket list for the model.
    model_buckets = [
        (b["label"], b["lo"], b["hi"]) for b in market_buckets
    ]

    # Fit model and predict.
    model = BayesianTempModel(db_path, city=city)
    model.fit()
    try:
        prediction = model.predict_from_db(
            target_date, lead_hours=lead_hours, buckets=model_buckets
        )
    except ValueError as e:
        return {"error": str(e)}

    # Portfolio-level constraint: how much capital is already deployed?
    deployed = _load_deployed_capital(db_path, exclude_date=target_date)
    max_budget = bankroll * MAX_PORTFOLIO_EXPOSURE
    remaining_budget = max(0.0, max_budget - deployed)

    # Compute signals per bucket.
    signals = []
    for b in market_buckets:
        our_prob = prediction["bucket_probs"].get(b["label"], 0.0)
        mkt_prob = b["yes_price"]
        edge = our_prob - mkt_prob
        kelly = kelly_fraction(our_prob, mkt_prob)
        raw_size = round(abs(kelly) * bankroll, 2)
        side = "YES" if kelly > 0.001 else "NO" if kelly < -0.001 else "PASS"

        # Apply tier cap.
        if side != "PASS":
            capped_size = tier_cap(side, mkt_prob, raw_size, bankroll)
            # Determine tier label.
            if side == "YES" and mkt_prob < 0.10:
                tier = "lotto"
            elif side == "YES" and mkt_prob <= 0.50:
                tier = "core"
            else:
                tier = "expensive"
        else:
            capped_size = 0.0
            tier = "-"

        signals.append({
            "bucket": _short_label(b["label"]),
            "lo": b["lo"],
            "hi": b["hi"],
            "our_prob": round(our_prob, 4),
            "mkt_prob": round(mkt_prob, 4),
            "edge": round(edge, 4),
            "kelly": round(kelly, 4),
            "side": side,
            "tier": tier,
            "raw_size": raw_size,
            "size_usd": round(capped_size, 2),
            "volume": round(b["volume"], 0),
            "condition_id": b["condition_id"],
        })

    # Sort by absolute edge descending.
    signals.sort(key=lambda s: abs(s["edge"]), reverse=True)

    # Portfolio-level cap: trim sizes to fit remaining budget.
    day_total = 0.0
    for s in signals:
        if s["side"] == "PASS":
            continue
        allowed = max(0.0, remaining_budget - day_total)
        if s["size_usd"] > allowed:
            s["size_usd"] = round(allowed, 2)
            s["capped_by_portfolio"] = True
        day_total += s["size_usd"]

    # Summary: best trade.
    actionable = [s for s in signals if s["side"] != "PASS"]
    best = actionable[0] if actionable else None

    return {
        "target_date": target_date,
        "city": city,
        "lead_hours": lead_hours,
        "signals": signals,
        "best_trade": best,
        "model_info": {
            "posterior_mean": prediction["posterior_mean"],
            "posterior_std": prediction["posterior_std"],
            "effective_weights": prediction["effective_weights"],
            "ensemble_spread": prediction.get("ensemble_spread"),
            "sigma_scaling": prediction.get("sigma_scaling"),
            "bias_correction": prediction.get("bias_correction", 0.0),
        },
        "portfolio": {
            "deployed": round(deployed, 2),
            "max_budget": round(max_budget, 2),
            "remaining": round(remaining_budget, 2),
            "day_allocated": round(day_total, 2),
        },
        "n_actionable": len(actionable),
    }


def _short_label(label: str) -> str:
    """Shorten bucket label for display."""
    m = re.search(r"(\d+)°F or (?:below|lower)", label)
    if m:
        return f"≤{m.group(1)}"
    m = re.search(r"(\d+)°F or (?:higher|above)", label)
    if m:
        return f"≥{m.group(1)}"
    m = re.search(r"between (\d+)-(\d+)°F", label)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return label[:20]


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def main():
    target_date = datetime.now().strftime("%Y-%m-%d")
    lead_hours = 0

    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        target_date = sys.argv[1]
    if "--lead" in sys.argv:
        idx = sys.argv.index("--lead")
        if idx + 1 < len(sys.argv):
            lead_hours = int(sys.argv[idx + 1])

    print(f"=== Trade Signals: NYC {target_date} at D-{lead_hours//24} ===\n")

    result = generate_signals(target_date, lead_hours)

    if "error" in result:
        print(f"Error: {result['error']}")
        return

    mi = result["model_info"]
    spread = mi.get("ensemble_spread")
    spread_str = f"{spread:.1f}°F" if spread else "N/A"
    bias_corr = mi.get("bias_correction", 0.0)
    bias_str = f"  |  Bias correction: {bias_corr:+.1f}°F" if bias_corr else ""
    print(f"Model: {mi['posterior_mean']:.1f} ± {mi['posterior_std']:.1f} °F"
          f"  |  Ensemble spread: {spread_str}{bias_str}")
    print()

    # Portfolio status.
    pf = result["portfolio"]
    print(f"Portfolio: ${pf['deployed']:.0f} deployed  |  "
          f"${pf['remaining']:.0f} of ${pf['max_budget']:.0f} remaining")
    print()

    # Signal table.
    print(f"{'Bucket':>8}  {'Ours':>6}  {'Mkt':>6}  {'Edge':>7}  "
          f"{'Side':>4}  {'Tier':>9}  {'Kelly':>7}  {'$Size':>7}  {'Volume':>8}")
    print("-" * 82)

    for s in result["signals"]:
        cap_flag = "*" if s.get("capped_by_portfolio") else " "
        print(
            f"{s['bucket']:>8}  "
            f"{s['our_prob']:>5.1%}  "
            f"{s['mkt_prob']:>5.1%}  "
            f"{s['edge']:>+6.1%}  "
            f"{s['side']:>4}  "
            f"{s['tier']:>9}  "
            f"{s['kelly']:>+6.2%}  "
            f"${s['size_usd']:>6.0f}{cap_flag} "
            f"${s['volume']:>7.0f}"
        )

    print()
    best = result["best_trade"]
    if best:
        print(f"Best trade: {best['side']} {best['bucket']}  "
              f"(edge={best['edge']:+.1%}, kelly={best['kelly']:+.2%}, "
              f"${best['size_usd']:.0f}, tier={best['tier']})")
    else:
        print("No actionable trades (all edges too small).")

    print(f"\nActionable signals: {result['n_actionable']} / "
          f"{len(result['signals'])}  |  "
          f"Day allocation: ${pf['day_allocated']:.0f}")
    print("(* = capped by portfolio limit)")


if __name__ == "__main__":
    main()
