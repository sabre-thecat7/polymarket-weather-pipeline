"""
Trading signal generator for Polymarket weather markets.

Compares model bucket probabilities to market prices, computes edge
and Kelly-optimal position sizes for each bucket.

Usage:
    python -m models.signals                    # Today's NYC signals
    python -m models.signals 2026-03-10         # Specific date
    python -m models.signals 2026-03-10 --lead 48  # At D-2 lead
"""

import logging
import re
import sqlite3
import sys
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np

import config
from db_router import get_conn
from models.bayesian_temp import BayesianTempModel

log = logging.getLogger(__name__)


def _connect_for_read(tier: str, db_path: Optional[str] = None) -> sqlite3.Connection:
    """Use explicit single-file DB overrides when provided; otherwise route by tier."""
    if db_path:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn
    return get_conn(tier)


def _c_to_f(c: float) -> float:
    """Convert Celsius to Fahrenheit."""
    return c * 9 / 5 + 32


def parse_bucket_boundaries(label: str, mid_f: float) -> tuple[float, float]:
    """
    Parse a Polymarket bucket label into (lo, hi) boundaries in native units.

    For °F labels: returns boundaries in °F (model predicts in °F).
    For °C labels: returns boundaries in °C (model predicts in °C).
    No cross-unit conversion — model and boundaries use the same unit.

    Examples:
        "...51°F or below..." → (-inf, 52)
        "...between 52-53°F..." → (52, 54)
        "...66°F or higher..." → (66, inf)
        "...10°C or below..." → (-inf, 11)
        "...be 11°C..." → (10.5, 11.5)
        "...18°C or higher..." → (18, inf)
    """
    # "N°F/°C or below" / "N°F/°C or lower" (handles negative temps like -11°C)
    m = re.search(r"(-?\d+)°[FC] or (?:below|lower)", label)
    if m:
        val = float(m.group(1)) + 1
        return -np.inf, val

    # "N°F/°C or higher" / "N°F/°C or above" (handles negative temps like -1°C)
    m = re.search(r"(-?\d+)°[FC] or (?:higher|above)", label)
    if m:
        val = float(m.group(1))
        return val, np.inf

    # "between N-M°F"
    m = re.search(r"between (\d+)-(\d+)°F", label)
    if m:
        return float(m.group(1)), float(m.group(2)) + 1  # "52-53" means [52, 54)

    # "be N°C" (exact degree — international single-degree buckets)
    m = re.search(r"be (-?\d+)°C", label)
    if m:
        c = float(m.group(1))
        return c - 0.5, c + 0.5

    # "between N-M°C" (international range buckets)
    m = re.search(r"between (-?\d+)-(-?\d+)°C", label)
    if m:
        lo_c, hi_c = float(m.group(1)), float(m.group(2))
        return lo_c, hi_c + 1

    # Fallback: use mid_f ± 1 (if available)
    if mid_f is not None:
        return mid_f - 1, mid_f + 1
    return 0, 0  # safe fallback, will produce no signal


def load_market_buckets(
    target_date: str, city: str = "NYC", db_path: Optional[str] = None
) -> list[dict]:
    """
    Load the latest market snapshot for a target date.

    Returns list of dicts with keys:
        label, mid_f, lo, hi, yes_price, volume, condition_id, clob_token_yes
    """
    conn = _connect_for_read("market", db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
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
            ORDER BY COALESCE(bucket_mid_f, 0)
        """,
            [target_date, city],
        ).fetchall()
    finally:
        conn.close()

    buckets = []
    for r in rows:
        lo, hi = parse_bucket_boundaries(r["bucket_label"], r["bucket_mid_f"])
        buckets.append(
            {
                "label": r["bucket_label"],
                "mid_f": r["bucket_mid_f"],
                "lo": lo,
                "hi": hi,
                "yes_price": r["yes_price"],
                "volume": r["volume"],
                "condition_id": r["condition_id"],
                "clob_token_yes": r["clob_token_yes"],
            }
        )

    return buckets


def kelly_fraction(our_prob: float, market_prob: float) -> float:
    """
    Kelly criterion for a binary bet.

    YES Kelly: f = (our_prob - market_prob) / (1 - market_prob)
    NO Kelly:  f = (market_prob - our_prob) / market_prob

    These are NOT symmetric — using |f_yes| as NO size is wrong.
    Returns fraction of bankroll to bet. Negative means bet NO.
    Capped at ±0.50 (half-Kelly).
    """
    if market_prob <= 0.001 or market_prob >= 0.999:
        return 0.0
    if our_prob <= 0.0 or our_prob >= 1.0:
        return 0.0

    # YES Kelly: f = (our_prob - market_prob) / (1 - market_prob)
    f_yes = (our_prob - market_prob) / (1 - market_prob)

    if f_yes >= 0:
        # Bet YES — cap at half-Kelly
        return min(0.50, f_yes)
    else:
        # Bet NO — must use proper NO Kelly, NOT |f_yes|
        # NO Kelly: f = (market_prob - our_prob) / market_prob
        # |f_yes| = (mkt - our) / (1 - mkt), wrong denominator for NO
        # Example: mkt=0.90, our=0.80 → |f_yes|=1.0 but f_no=0.11 (9x oversize!)
        f_no = (market_prob - our_prob) / market_prob
        return -min(0.50, f_no)


def tier_cap(side: str, entry_cost: float, kelly_size: float, bankroll: float) -> float:
    """
    Apply tier-based position caps.

    entry_cost = yes_price for YES, (1 - yes_price) for NO.

    Tiers (based on cost to enter the position):
        Lotto:     cost < $0.10     → max 3% bankroll
        Core:      cost $0.10-$0.50 → max 8% bankroll
        Expensive: cost > $0.50     → max 6% bankroll

    Returns capped size in USD.
    """
    if entry_cost < 0.10:
        return min(kelly_size, bankroll * 0.03)
    elif entry_cost <= 0.50:
        return min(kelly_size, bankroll * 0.08)
    else:
        return min(kelly_size, bankroll * 0.06)


def _load_deployed_capital(
    db_path: str, target_date: Optional[str] = None, mode: str = "dry"
) -> float:
    """
    Sum capital deployed across all unresolved orders/positions.

    If target_date is None, counts ALL dates (portfolio-level constraint).
    If target_date is set, counts only that date.

    mode="dry": count dry-run orders (for dry-run budget tracking).
    mode="live": count only live positions (ignore dry-run orders).
    """
    conn = _connect_for_read("trading", db_path)
    try:
        total = 0.0

        # Live positions (real money — always count in live mode)
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='positions'"
        ).fetchone()
        if exists:
            query = "SELECT COALESCE(SUM(cost_basis), 0) FROM positions WHERE status = 'open'"
            params = []
            if target_date:
                query += " AND market_date = ?"
                params.append(target_date)
            total += float(conn.execute(query, params).fetchone()[0])

        if mode == "live":
            # Live mode: only count live orders that DON'T already have an
            # open position (positions.cost_basis already counted above).
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='order_log'"
            ).fetchone()
            if exists:
                query = (
                    "SELECT COALESCE(SUM(o.size_usd), 0) FROM order_log o "
                    "WHERE o.status IN ('placed', 'filled') "
                    "AND (o.resolved IS NULL OR o.resolved = 0)"
                )
                params = []
                if target_date:
                    query += " AND o.market_date = ?"
                    params.append(target_date)
                # Exclude orders that have matching open positions (already counted above)
                has_positions = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='positions'"
                ).fetchone()
                if has_positions:
                    query += (
                        " AND NOT EXISTS (SELECT 1 FROM positions p "
                        "WHERE p.market_date = o.market_date "
                        "AND p.city = o.city AND p.bucket = o.bucket "
                        "AND p.status = 'open')"
                    )
                total += float(conn.execute(query, params).fetchone()[0])
        else:
            # Dry mode: count unresolved dry-run orders
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='order_log'"
            ).fetchone()
            if exists:
                query = (
                    "SELECT COALESCE(SUM(o.size_usd), 0) FROM order_log o "
                    "WHERE o.status = 'dry_run' AND (o.resolved IS NULL OR o.resolved = 0)"
                )
                params = []
                if target_date:
                    query += " AND o.market_date = ?"
                    params.append(target_date)
                # Exclude dry-run orders that have matching open positions
                has_positions = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='positions'"
                ).fetchone()
                if has_positions:
                    query += (
                        " AND NOT EXISTS (SELECT 1 FROM positions p "
                        "WHERE p.market_date = o.market_date "
                        "AND p.city = o.city AND p.bucket = o.bucket "
                        "AND p.status = 'open')"
                    )
                total += float(conn.execute(query, params).fetchone()[0])

        return total
    finally:
        conn.close()


def _load_city_deployed_capital(
    db_path: str, city: str, target_date: str, mode: str = "dry"
) -> float:
    """Sum capital already deployed for a specific city + market date."""
    conn = _connect_for_read("trading", db_path)
    try:
        total = 0.0
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='order_log'"
        ).fetchone()
        if exists:
            if mode == "live":
                statuses = "('placed', 'filled')"
            else:
                statuses = "('dry_run', 'placed')"
            total = float(
                conn.execute(
                    f"SELECT COALESCE(SUM(size_usd), 0) FROM order_log "
                    f"WHERE status IN {statuses} "
                    "AND (resolved IS NULL OR resolved = 0) "
                    "AND market_date = ? AND city = ?",
                    [target_date, city],
                ).fetchone()[0]
            )
        return total
    finally:
        conn.close()


# Maximum fraction of bankroll deployed across all active positions.
MAX_PORTFOLIO_EXPOSURE = 0.80

# Cap edge for Kelly sizing — 15% is the PF-optimal cap (1.47 PF, 3x P&L vs 10%).
# 10-15% bucket is the single most profitable segment (PF 1.48).
MAX_EDGE = 0.15

# Hard rejection — signals above this are model malfunctions, not real edge.
# V1: 50%+ has 17% WR, PF 0.11. V2: 50%+ is noise. Both sides.
HARD_REJECT_EDGE = 0.50

# YES-specific cap — YES >20% is -EV (17% WR, -$225 on 82 trades).
# YES P&L peaks at 20% cap (+$1,473) then declines.
MAX_EDGE_YES = 0.20

# Minimum edge for any signal. Model can't reliably distinguish
# probabilities at sub-3% precision — signals below this are noise.
MIN_EDGE = 0.03

# Per-tier side policy.
# Tiers derived from CITY_ALLOCATIONS: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3%.
#   yes_factor: multiplier on YES trade sizing (0.0 = block, 0.5 = half size, 1.0 = full)
#   no_factor:  multiplier on NO trade sizing
#   yes_min_edge: minimum edge override for YES trades (None = use default)
TIER_SIDE_POLICY = {
    "T1": {"yes_factor": 1.0, "no_factor": 1.0, "yes_min_edge": None},
    "T2": {"yes_factor": 1.0, "no_factor": 1.0, "yes_min_edge": None},
    "T3": {"yes_factor": 0.5, "no_factor": 1.0, "yes_min_edge": 0.05},
    "kill": {"yes_factor": 0.0, "no_factor": 0.0, "yes_min_edge": None},  # killed — no trading
    "T4": {
        "yes_factor": 0.0,
        "no_factor": 1.0,
        "yes_min_edge": None,
    },  # NO only — YES 0% win in backtest
}


def _is_international(city: str) -> bool:
    """Check if a city uses °C buckets (international, not US)."""
    city_cfg = config.CITIES.get(city, {})
    return city_cfg.get("temperature_unit", "celsius") == "celsius"


def _xgb_confidence_factor(
    ols_mean: float,
    city: str,
    target_date: str,
    lead_hours: int,
    db_path: Optional[str] = None,
) -> tuple[float, Optional[float]]:
    """Compute sizing multiplier based on OLS vs XGBoost disagreement.

    Returns (factor, disagreement) where factor is 0.0-1.0 and
    disagreement is the absolute difference in predicted means (or None on error).

    Thresholds derived from walk-forward agreement analysis (2026-03-16):
      <1° apart:  1.00 (OLS MAE 0.99, models agree)
      1-2° apart: 0.85 (OLS MAE 0.98, slight uncertainty)
      2-3° apart: 0.60 (OLS MAE 1.03, moderate uncertainty)
      3°+ apart:  0.35 (OLS MAE 1.36, high uncertainty — models diverge)
    """
    try:
        from models.xgboost_temp import XGBoostTempModel

        xgb = XGBoostTempModel(db_path or config.DB_PATH, city=city)
        if not xgb.load_state():
            return 1.0, None

        # Quick prediction — just need the posterior mean
        buckets = [("dummy", -999, 999)]  # minimal bucket, we only need mean
        pred = xgb.predict_from_db(target_date, lead_hours=lead_hours, buckets=buckets)
        xgb_mean = pred["posterior_mean"]

        disagreement = abs(ols_mean - xgb_mean)

        if disagreement < 1.0:
            return 1.0, disagreement
        elif disagreement < 2.0:
            return 0.85, disagreement
        elif disagreement < 3.0:
            return 0.60, disagreement
        else:
            return 0.35, disagreement

    except Exception:
        return 1.0, None


def _get_city_tier(city: str) -> str:
    """Determine allocation tier for a city. DB-first, config fallback."""
    try:
        from scripts.auto_tier import get_tier

        return get_tier(city)
    except Exception:
        log.warning("auto_tier import failed for %s — using config fallback", city, exc_info=True)
        alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
        if alloc >= 0.08:
            return "T1"
        if alloc >= 0.05:
            return "T2"
        if alloc >= 0.03:
            return "T3"
        return "T4"


def generate_signals(
    target_date: str,
    lead_hours: int = 0,
    city: str = "NYC",
    db_path: Optional[str] = None,
    bankroll: float = 1000.0,
    extra_deployed: float = 0.0,
    model: Optional["BayesianTempModel"] = None,
    max_city_spend: Optional[float] = None,
    model_type: str = "bayesian",
    mode: str = "dry",
) -> dict:
    """
    Generate trade signals for a target date.

    Returns dict with:
        - signals: list of per-bucket signals with edge, kelly, tier, size
        - summary: overall recommendation
        - model_info: posterior mean/std, lead, etc.
        - portfolio: deployed capital, remaining budget

    Pass a pre-fitted `model` to avoid re-fitting for the same city.
    Pass `max_city_spend` to cap total spend for this city (allocation-based).
    """
    db_path = db_path or config.DB_PATH

    # Load market buckets.
    market_buckets = load_market_buckets(target_date, city, db_path)
    if not market_buckets:
        return {"error": f"No market data for {city} {target_date}"}

    # Build bucket list for the model.
    model_buckets = [(b["label"], b["lo"], b["hi"]) for b in market_buckets]

    # Fit model and predict (reuse pre-fitted model if provided).
    if model is None:
        if model_type == "xgboost":
            from models.xgboost_temp import XGBoostTempModel

            model = XGBoostTempModel(db_path, city=city, use_wu=config.WU_TRAIN_ENABLED)
            if not model.load_state():
                model.fit()
        else:
            model = BayesianTempModel(db_path, city=city, use_wu=config.WU_TRAIN_ENABLED)
            model.fit()
    try:
        prediction = model.predict_from_db(
            target_date, lead_hours=lead_hours, buckets=model_buckets
        )
    except ValueError as e:
        return {"error": str(e)}

    # Portfolio-level constraint: how much capital is already deployed across ALL dates?
    # Must count all unresolved orders/positions, not just this date — otherwise
    # orders on different dates each get their own full budget, blowing the cap.
    # extra_deployed accounts for orders placed earlier in the same autoexec loop.
    deployed = _load_deployed_capital(db_path, target_date=None, mode=mode) + extra_deployed
    max_budget = bankroll * MAX_PORTFOLIO_EXPOSURE
    remaining_budget = max(0.0, max_budget - deployed)

    # Per-city allocation cap: each city gets its fair share of the bankroll
    if max_city_spend is not None:
        remaining_budget = min(remaining_budget, max_city_spend)

    # Compute signals per bucket.
    signals = []
    for b in market_buckets:
        our_prob = prediction["bucket_probs"].get(b["label"], 0.0)
        mkt_prob = b["yes_price"] or 0.0
        edge = our_prob - mkt_prob

        # Cap absolute edge for Kelly sizing to prevent extreme overconfidence
        # from creating oversized positions. Clamp our_prob so |edge| <= MAX_EDGE.
        clamped_prob = our_prob
        if edge > MAX_EDGE:
            clamped_prob = mkt_prob + MAX_EDGE
        elif edge < -MAX_EDGE:
            clamped_prob = mkt_prob - MAX_EDGE
        clamped_prob = max(0.001, min(0.999, clamped_prob))

        kelly = kelly_fraction(clamped_prob, mkt_prob)
        raw_size = round(abs(kelly) * bankroll, 2)
        side = "YES" if kelly > 0.001 else "NO" if kelly < -0.001 else "PASS"

        # Market consensus filter: don't bet NO against strong YES consensus.
        # When market is >80% on a bucket, it has priced in intraday data
        # our morning NWP model can't compete with. Lotto YES bets are fine
        # (low cost, high payout when correct — our most profitable trades).
        CONSENSUS_THRESHOLD = 0.80
        if side == "NO" and mkt_prob > CONSENSUS_THRESHOLD:
            side = "PASS"
            raw_size = 0.0

        # Apply tier cap.
        # For NO positions, the actual cost is 1 - yes_price
        if side != "PASS":
            entry_cost = mkt_prob if side == "YES" else (1.0 - mkt_prob)
            capped_size = tier_cap(side, entry_cost, raw_size, bankroll)
            # Determine tier label based on entry cost.
            if entry_cost < 0.10:
                tier = "lotto"
            elif entry_cost <= 0.50:
                tier = "core"
            else:
                tier = "expensive"
        else:
            capped_size = 0.0
            tier = "-"

        signals.append(
            {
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
                "volume": round(b["volume"] or 0, 0),
                "condition_id": b["condition_id"],
            }
        )

    # Filter signals below minimum edge — model noise at these levels.
    for s in signals:
        if s["side"] in ("YES", "NO") and abs(s["edge"]) < MIN_EDGE:
            s["side"] = "PASS"
            s["size_usd"] = 0.0

    # Apply per-tier side policy: T4 = NO only, T3 = YES at half size.
    city_tier = _get_city_tier(city)
    policy = TIER_SIDE_POLICY.get(city_tier, TIER_SIDE_POLICY["T2"])

    for s in signals:
        if s["side"] == "YES":
            factor = policy["yes_factor"]
            min_edge = policy.get("yes_min_edge")
            if factor == 0.0:
                # T4: block YES trades entirely
                s["side"] = "PASS"
                s["size_usd"] = 0.0
                s["tier"] = "-"
            elif min_edge and abs(s["edge"]) < min_edge:
                # T3: require higher edge for YES
                s["side"] = "PASS"
                s["size_usd"] = 0.0
                s["tier"] = "-"
            elif factor < 1.0:
                # T3: reduce YES sizing
                s["size_usd"] = round(s["size_usd"] * factor, 2)
                s["raw_size"] = round(s["raw_size"] * factor, 2)
        elif s["side"] == "NO":
            factor = policy["no_factor"]
            if factor != 1.0:
                s["size_usd"] = round(s["size_usd"] * factor, 2)
                s["raw_size"] = round(s["raw_size"] * factor, 2)

    # International lotto NO filter: 0/7 win rate, structurally -EV.
    # 1°C buckets are too tight — lotto NOs bet against the consensus bucket
    # at <10¢ but the consensus is right ~75% of the time.
    if _is_international(city):
        for s in signals:
            if s["side"] == "NO" and s["tier"] == "lotto":
                s["side"] = "PASS"
                s["size_usd"] = 0.0
                s["tier"] = "-"

    # XGBoost confidence filter: compute disagreement for later sizing adjustment.
    # Only applies to OLS signals (model_type == "bayesian").
    xgb_disagreement = None
    xgb_conf_factor = 1.0
    if model_type == "bayesian" and config.XGB_CONFIDENCE_ENABLED:
        xgb_conf_factor, xgb_disagreement = _xgb_confidence_factor(
            prediction["posterior_mean"],
            city,
            target_date,
            lead_hours,
            db_path,
        )

    # Sort by absolute edge descending.
    signals.sort(key=lambda s: abs(s["edge"]), reverse=True)

    # Limit actionable signals per city-date.
    # Aggressive for dry-run data collection, tighten for live.
    MAX_SIGNALS_PER_CITY_DATE = 8
    actionable_count = 0
    for s in signals:
        if s["side"] == "PASS":
            continue
        actionable_count += 1
        if actionable_count > MAX_SIGNALS_PER_CITY_DATE:
            s["side"] = "PASS"
            s["size_usd"] = 0.0
            s["tier"] = "-"

    # Per-signal budget cap: prevent any single signal from eating the
    # entire city budget. Tier-aware — T1 cities spread across more signals.
    #   T1 (≥8% alloc): 25% per signal → up to 4 signals
    #   T2 (≥5%):        30% per signal → up to 3 signals
    #   T3 (≥3%):        35% per signal → up to 3 signals
    #   T4 (<3%):        50% per signal → up to 2 signals
    TIER_SIGNAL_CAP = {"T1": 0.25, "T2": 0.30, "T3": 0.35, "T4": 0.50}
    per_signal_pct = TIER_SIGNAL_CAP.get(city_tier, 0.30)
    per_signal_max = remaining_budget * per_signal_pct

    # Portfolio-level cap: trim sizes to fit remaining budget.
    day_total = 0.0
    for s in signals:
        if s["side"] == "PASS":
            continue
        allowed = min(per_signal_max, max(0.0, remaining_budget - day_total))
        if s["size_usd"] > allowed:
            s["size_usd"] = round(allowed, 2)
            s["capped_by_portfolio"] = True
        day_total += s["size_usd"]

    # Apply XGBoost confidence filter AFTER all caps — this is a final
    # multiplier that reduces sizing when XGBoost strongly disagrees with OLS.
    if xgb_conf_factor < 1.0:
        for s in signals:
            if s["side"] != "PASS":
                s["size_usd"] = round(s["size_usd"] * xgb_conf_factor, 2)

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
            "xgb_disagreement": xgb_disagreement,
            "xgb_confidence_factor": xgb_conf_factor,
        },
        "portfolio": {
            "deployed": round(deployed, 2),
            "max_budget": round(max_budget, 2),
            "remaining": round(remaining_budget, 2),
            "day_allocated": round(day_total, 2),
        },
        "n_actionable": len(actionable),
    }


def generate_intraday_signals(
    target_date: str,
    city: str,
    max_so_far: float,
    hour_local: int,
    minute: int = 0,
    morning_probs: Optional[dict[str, float]] = None,
    db_path: Optional[str] = None,
    bankroll: float = 1000.0,
) -> dict:
    """
    Generate intraday trade signals using posterior narrowing.

    Takes the morning model posterior, narrows it using the observed running
    max temperature and time-of-day decay, then compares against current
    market prices to find edges.

    Args:
        target_date: "YYYY-MM-DD" (must be today, D-0).
        city: City name.
        max_so_far: Running maximum observed temperature in native units.
        hour_local: Current hour in the city's local timezone (0-23).
        minute: Minute within the hour.
        morning_probs: Pre-computed morning posterior {label: prob}.
            If None, will fit the model and compute fresh.
        db_path: Path to the SQLite database.
        bankroll: Total bankroll for sizing.

    Returns dict with:
        - signals: list of per-bucket signals with narrowed edge
        - morning_probs: original morning posterior (for caching)
        - narrowed_probs: updated posterior after narrowing
        - alpha: decay parameter used
        - max_so_far: running max used
    """
    from models.bayesian_temp import narrow_posterior

    db_path = db_path or config.DB_PATH

    # Load market buckets
    market_buckets = load_market_buckets(target_date, city, db_path)
    if not market_buckets:
        return {"error": f"No market data for {city} {target_date}"}

    model_buckets = [(b["label"], b["lo"], b["hi"]) for b in market_buckets]

    # Get or compute morning prior
    if morning_probs is None:
        try:
            model = BayesianTempModel(db_path, city=city, use_wu=config.WU_TRAIN_ENABLED)
            model.fit()
            prediction = model.predict_from_db(target_date, lead_hours=0, buckets=model_buckets)
            morning_probs = prediction["bucket_probs"]
        except (ValueError, RuntimeError) as e:
            return {"error": f"Morning model failed: {e}"}

    # Apply posterior narrowing
    narrowed_probs = narrow_posterior(
        prior_probs=morning_probs,
        bucket_bounds=model_buckets,
        max_so_far=max_so_far,
        hour_local=hour_local,
        city=city,
        minute=minute,
    )

    # Get alpha for diagnostics
    from models.decay_curve import get_decay_alpha

    alpha = get_decay_alpha(hour_local, city, minute)

    # Compute signals against market
    signals = []
    for b in market_buckets:
        label = b["label"]
        our_prob = narrowed_probs.get(label, 0.0)
        morning_prob = morning_probs.get(label, 0.0)
        mkt_prob = b["yes_price"] or 0.0
        edge = our_prob - mkt_prob

        # Kelly sizing with edge cap
        clamped_prob = our_prob
        if edge > MAX_EDGE:
            clamped_prob = mkt_prob + MAX_EDGE
        elif edge < -MAX_EDGE:
            clamped_prob = mkt_prob - MAX_EDGE
        clamped_prob = max(0.001, min(0.999, clamped_prob))

        kelly = kelly_fraction(clamped_prob, mkt_prob)
        raw_size = round(abs(kelly) * bankroll, 2)
        side = "YES" if kelly > 0.001 else "NO" if kelly < -0.001 else "PASS"

        if side != "PASS":
            entry_cost = mkt_prob if side == "YES" else (1.0 - mkt_prob)
            capped_size = tier_cap(side, entry_cost, raw_size, bankroll)
            if entry_cost < 0.10:
                tier = "lotto"
            elif entry_cost <= 0.50:
                tier = "core"
            else:
                tier = "expensive"
        else:
            capped_size = 0.0
            tier = "-"

        signals.append(
            {
                "bucket": _short_label(label),
                "label": label,
                "lo": b["lo"],
                "hi": b["hi"],
                "morning_prob": round(morning_prob, 4),
                "narrowed_prob": round(our_prob, 4),
                "mkt_prob": round(mkt_prob, 4),
                "edge": round(edge, 4),
                "morning_edge": round(morning_prob - mkt_prob, 4),
                "kelly": round(kelly, 4),
                "side": side,
                "tier": tier,
                "size_usd": round(capped_size, 2),
                "condition_id": b["condition_id"],
                "is_truncated": our_prob == 0.0 and morning_prob > 0.0,
                "is_floor": our_prob > morning_prob and b["lo"] <= max_so_far < b["hi"],
            }
        )

    signals.sort(key=lambda s: abs(s["edge"]), reverse=True)

    actionable = [s for s in signals if s["side"] != "PASS"]

    return {
        "target_date": target_date,
        "city": city,
        "signals": signals,
        "morning_probs": morning_probs,
        "narrowed_probs": narrowed_probs,
        "alpha": round(alpha, 4),
        "max_so_far": max_so_far,
        "hour_local": hour_local,
        "n_actionable": len(actionable),
        "best_trade": actionable[0] if actionable else None,
    }


def _short_label(label: str) -> str:
    """Shorten bucket label for display.

    Must produce labels matching the model's bucket labels:
    - US (°F): "60-61", "≤35", "≥68" (no °F suffix)
    - International (°C): "15°C", "≤9°C", "≥21°C" (keep °C suffix)
    """
    is_celsius = "°C" in label

    # "N°F/°C or below"
    m = re.search(r"(-?\d+)°[FC] or (?:below|lower)", label)
    if m:
        return f"≤{m.group(1)}°C" if is_celsius else f"≤{m.group(1)}"
    # "N°F/°C or higher"
    m = re.search(r"(-?\d+)°[FC] or (?:higher|above)", label)
    if m:
        return f"≥{m.group(1)}°C" if is_celsius else f"≥{m.group(1)}"
    # "between N-M°F"
    m = re.search(r"between (-?\d+)-(-?\d+)°[FC]", label)
    if m:
        return f"{m.group(1)}-{m.group(2)}°C" if is_celsius else f"{m.group(1)}-{m.group(2)}"
    # "be N°C" (single degree)
    m = re.search(r"be (-?\d+)°C", label)
    if m:
        return f"{m.group(1)}°C"
    return label[:20]


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------


def main():
    target_date = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    lead_hours = 0

    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        target_date = sys.argv[1]
    if "--lead" in sys.argv:
        idx = sys.argv.index("--lead")
        if idx + 1 < len(sys.argv):
            lead_hours = int(sys.argv[idx + 1])

    print(f"=== Trade Signals: NYC {target_date} at D-{lead_hours // 24} ===\n")

    result = generate_signals(target_date, lead_hours)

    if "error" in result:
        print(f"Error: {result['error']}")
        return

    mi = result["model_info"]
    spread = mi.get("ensemble_spread")
    spread_str = f"{spread:.1f}°F" if spread else "N/A"
    bias_corr = mi.get("bias_correction", 0.0)
    bias_str = f"  |  Bias correction: {bias_corr:+.1f}°F" if bias_corr else ""
    print(
        f"Model: {mi['posterior_mean']:.1f} ± {mi['posterior_std']:.1f} °F"
        f"  |  Ensemble spread: {spread_str}{bias_str}"
    )
    print()

    # Portfolio status.
    pf = result["portfolio"]
    print(
        f"Portfolio: ${pf['deployed']:.0f} deployed  |  "
        f"${pf['remaining']:.0f} of ${pf['max_budget']:.0f} remaining"
    )
    print()

    # Signal table.
    print(
        f"{'Bucket':>8}  {'Ours':>6}  {'Mkt':>6}  {'Edge':>7}  "
        f"{'Side':>4}  {'Tier':>9}  {'Kelly':>7}  {'$Size':>7}  {'Volume':>8}"
    )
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
        print(
            f"Best trade: {best['side']} {best['bucket']}  "
            f"(edge={best['edge']:+.1%}, kelly={best['kelly']:+.2%}, "
            f"${best['size_usd']:.0f}, tier={best['tier']})"
        )
    else:
        print("No actionable trades (all edges too small).")

    print(
        f"\nActionable signals: {result['n_actionable']} / "
        f"{len(result['signals'])}  |  "
        f"Day allocation: ${pf['day_allocated']:.0f}"
    )
    print("(* = capped by portfolio limit)")


if __name__ == "__main__":
    main()
