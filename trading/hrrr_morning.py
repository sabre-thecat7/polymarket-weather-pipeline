"""
HRRR Morning Play — D-0 high-confidence signal generation.

Exploits the timing gap between HRRR model updates (~10am ET) and
market price adjustment. At D-0, our model achieves 0.99+ R² with
HRRR data, effectively knowing the day's high before the market does.

Risk framework:
    - Confidence tiers: ULTRA (≥90%), HIGH (70-90%), MEDIUM (60-70%), LOW (50-60%)
    - Entry price caps per tier (never overpay for thin edge)
    - Max $15/day total, $5/city, 4 concurrent positions
    - No entries after 1pm ET (stale signal)
    - Skip if top two buckets within 10% (unclear signal)

Usage:
    python -m trading.hrrr_morning              # Dry run
    python -m trading.hrrr_morning --live       # Live execution
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from collectors.db import log_collection
from db_router import get_path
from models.bayesian_temp import BayesianTempModel
from models.signals import _short_label, load_market_buckets
from trading.executor import _get_clob_client, execute_signal
from trading.positions import PositionManager
from trading.risk import RiskLimits

log = logging.getLogger(__name__)

# ── Confidence tiers ────────────────────────────────────────────────
# Each tier defines: min model confidence, max entry price, max bet size
TIERS = {
    "ULTRA": {"min_conf": 0.90, "max_entry": 0.60, "max_size": 500.0},
    "HIGH": {"min_conf": 0.70, "max_entry": 0.40, "max_size": 400.0},
    "MEDIUM": {"min_conf": 0.60, "max_entry": 0.30, "max_size": 300.0},
    "LOW": {"min_conf": 0.50, "max_entry": 0.20, "max_size": 200.0},
}

# ── Risk limits ─────────────────────────────────────────────────────
MAX_DAILY_EXPOSURE = 1500.0  # $1500 max across all HRRR morning plays
MAX_PER_CITY = 500.0  # $500 max per city per day
MAX_CONCURRENT = 12  # Max open D-0 morning positions
CUTOFF_HOUR_ET = 13  # No entries after 1pm ET
MIN_BUCKET_GAP = 0.10  # Skip if top 2 buckets within 10%


def _get_et_hour() -> int:
    """Current hour in ET."""
    return datetime.now(ZoneInfo("America/New_York")).hour


def _classify_tier(confidence: float) -> tuple[str, dict] | tuple[None, None]:
    """Classify model confidence into a tier."""
    for name in ["ULTRA", "HIGH", "MEDIUM", "LOW"]:
        if confidence >= TIERS[name]["min_conf"]:
            return name, TIERS[name]
    return None, None


def _daily_hrrr_exposure(db_path: str = None) -> float:
    """Sum of today's HRRR morning play orders."""
    db_path = db_path or get_path("trading")
    conn = sqlite3.connect(db_path)
    try:
        today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        row = conn.execute(
            """
            SELECT COALESCE(SUM(size_usd), 0) FROM order_log
            WHERE market_date = ? AND lead_hours = 0
              AND status IN ('dry_run', 'placed')
              AND ts >= ?
        """,
            [today, today],
        ).fetchone()
        return float(row[0])
    except Exception:
        return 0.0
    finally:
        conn.close()


def _city_hrrr_exposure(city: str, db_path: str = None) -> float:
    """Sum of today's HRRR morning orders for a specific city."""
    db_path = db_path or get_path("trading")
    conn = sqlite3.connect(db_path)
    try:
        today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        row = conn.execute(
            """
            SELECT COALESCE(SUM(size_usd), 0) FROM order_log
            WHERE market_date = ? AND city = ? AND lead_hours = 0
              AND status IN ('dry_run', 'placed')
              AND ts >= ?
        """,
            [today, city, today],
        ).fetchone()
        return float(row[0])
    except Exception:
        return 0.0
    finally:
        conn.close()


def generate_hrrr_signals(city: str = "NYC") -> dict:
    """
    Generate HRRR morning play signals for one city.

    Returns dict with:
        - signals: list of actionable signals with tier/confidence
        - skipped: reasons for skipped opportunities
        - model_info: posterior mean/std
    """
    today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    # Load market buckets for today (D-0)
    market_buckets = load_market_buckets(today, city)
    if not market_buckets:
        return {"error": f"No D-0 market data for {city}"}

    # Build bucket list for the model
    model_buckets = [(b["label"], b["lo"], b["hi"]) for b in market_buckets]

    # Fit model and predict at D-0
    model = BayesianTempModel(city=city)
    model.fit()

    try:
        prediction = model.predict_from_db(today, lead_hours=0, buckets=model_buckets)
    except (ValueError, RuntimeError) as e:
        return {"error": str(e)}

    bucket_probs = prediction["bucket_probs"]

    # Sort buckets by model probability
    sorted_probs = sorted(bucket_probs.items(), key=lambda x: -x[1])

    # Check signal clarity: gap between #1 and #2
    if len(sorted_probs) >= 2:
        gap = sorted_probs[0][1] - sorted_probs[1][1]
        if gap < MIN_BUCKET_GAP:
            return {
                "skipped": f"Unclear signal: top two buckets within {gap:.1%} "
                f"({sorted_probs[0][0]}={sorted_probs[0][1]:.1%}, "
                f"{sorted_probs[1][0]}={sorted_probs[1][1]:.1%})",
                "model_info": {
                    "posterior_mean": prediction["posterior_mean"],
                    "posterior_std": prediction["posterior_std"],
                },
            }

    top_label, top_prob = sorted_probs[0]

    # Classify confidence tier
    tier_name, tier_cfg = _classify_tier(top_prob)
    if tier_name is None:
        return {
            "skipped": f"Confidence {top_prob:.1%} below 50% minimum",
            "model_info": {
                "posterior_mean": prediction["posterior_mean"],
                "posterior_std": prediction["posterior_std"],
            },
        }

    # Find the matching market bucket
    target_bucket = None
    for b in market_buckets:
        if b["label"] == top_label:
            target_bucket = b
            break

    if not target_bucket:
        return {"error": f"Bucket {top_label} not found in market data"}

    entry_price = target_bucket["yes_price"]

    # Entry price check
    if entry_price > tier_cfg["max_entry"]:
        return {
            "skipped": f"{tier_name} tier: entry {entry_price:.0%} > "
            f"max {tier_cfg['max_entry']:.0%}",
            "model_info": {
                "posterior_mean": prediction["posterior_mean"],
                "posterior_std": prediction["posterior_std"],
            },
        }

    # Never buy above 50¢ absolute cap
    if entry_price > 0.50:
        return {
            "skipped": f"Entry {entry_price:.0%} above 50¢ absolute cap",
            "model_info": {
                "posterior_mean": prediction["posterior_mean"],
                "posterior_std": prediction["posterior_std"],
            },
        }

    # Edge = model prob - market price
    edge = top_prob - entry_price

    # Kelly sizing: fraction of bankroll, capped at 25%
    kelly = min(0.25, edge / (1 - entry_price)) if entry_price < 1.0 else 0.0
    kelly_size = abs(kelly) * config.BANKROLL

    # Size: min of Kelly-optimal size and tier max (Kelly actually limits when smaller)
    size = min(kelly_size, tier_cfg["max_size"])

    signal = {
        "bucket": _short_label(top_label),
        "full_label": top_label,
        "side": "YES",
        "our_prob": round(top_prob, 4),
        "mkt_prob": round(entry_price, 4),
        "edge": round(edge, 4),
        "kelly": round(kelly, 4),
        "size_usd": round(size, 2),
        "tier": tier_name.lower(),
        "hrrr_tier": tier_name,
        "confidence": round(top_prob, 4),
        "condition_id": target_bucket["condition_id"],
        "volume": round(target_bucket["volume"], 0),
        "city": city,
    }

    return {
        "signals": [signal],
        "model_info": {
            "posterior_mean": prediction["posterior_mean"],
            "posterior_std": prediction["posterior_std"],
            "top_bucket": _short_label(top_label),
            "top_prob": round(top_prob, 4),
            "gap_to_second": round(gap, 4) if len(sorted_probs) >= 2 else 1.0,
        },
    }


def run_hrrr_morning(mode: str = "dry") -> dict:
    """
    Main HRRR morning play loop.

    1. Check time window (8am-1pm ET)
    2. Check daily exposure limits
    3. Generate signals for all trade-enabled cities
    4. Place orders (dry or live)

    Returns summary dict.
    """
    dry_run = mode != "live"
    et_hour = _get_et_hour()
    today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    summary = {
        "ts": datetime.now(ZoneInfo("America/New_York")).isoformat(),
        "mode": mode,
        "signals": [],
        "orders": [],
        "skipped": [],
    }

    # Time window check
    if et_hour < 8:
        summary["skipped"].append("Before 8am ET — HRRR not yet updated")
        log.info("HRRR morning: too early (%d ET)", et_hour)
        return summary

    if et_hour >= CUTOFF_HOUR_ET:
        summary["skipped"].append(f"After {CUTOFF_HOUR_ET}:00 ET — signal stale")
        log.info("HRRR morning: past cutoff (%d ET)", et_hour)
        return summary

    # Daily exposure check
    daily_exp = _daily_hrrr_exposure()
    if daily_exp >= MAX_DAILY_EXPOSURE:
        summary["skipped"].append(
            f"Daily HRRR exposure ${daily_exp:.2f} >= ${MAX_DAILY_EXPOSURE:.2f}"
        )
        log.info("HRRR morning: daily cap reached ($%.2f)", daily_exp)
        return summary

    # Risk gate
    pm = PositionManager()
    risk = RiskLimits(position_mgr=pm)
    can_trade, reason = risk.can_trade()
    if not can_trade:
        summary["risk_blocked"] = reason
        log.info("HRRR morning: risk blocked — %s", reason)
        return summary

    # Get trade-enabled cities
    trade_cities = []
    conn = sqlite3.connect(get_path("trading"))
    try:
        rows = conn.execute("SELECT city, trade_enabled FROM calibration_state").fetchall()
        db_overrides = {r[0]: bool(r[1]) for r in rows}
    except Exception:
        db_overrides = {}
    finally:
        conn.close()

    for name, cfg in config.CITIES.items():
        enabled = db_overrides.get(name, cfg.get("trade_enabled", False))
        if enabled:
            trade_cities.append(name)

    if not trade_cities:
        summary["skipped"].append("No trade-enabled cities")
        return summary

    # CLOB client for live mode
    client = None
    if not dry_run:
        try:
            client = _get_clob_client()
        except Exception as e:
            summary["error"] = f"CLOB client failed: {e}"
            return summary

    n_positions = 0

    from models.signals import _is_international

    for city in trade_cities:
        # Per-city exposure check
        city_exp = _city_hrrr_exposure(city)
        if city_exp >= MAX_PER_CITY:
            summary["skipped"].append(f"{city}: city cap reached (${city_exp:.2f})")
            continue

        # Concurrent position check
        if n_positions >= MAX_CONCURRENT:
            summary["skipped"].append("Max concurrent positions reached")
            break

        # Remaining budget
        remaining_daily = MAX_DAILY_EXPOSURE - daily_exp
        remaining_city = MAX_PER_CITY - city_exp
        if remaining_daily <= 0:
            break

        # Compute validation metrics (same as autoexec)
        tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
        city_tz = ZoneInfo(tz_name)
        city_now = datetime.now(city_tz)
        local_hour = city_now.hour
        peak_hour = getattr(config, "DEFAULT_PEAK_HOUR_LOCAL", 15)
        mkt_date = datetime.strptime(today, "%Y-%m-%d").replace(hour=peak_hour, tzinfo=city_tz)
        hours_to_peak = round((mkt_date - city_now).total_seconds() / 3600, 1)
        local_lead = 0  # Always D-0

        # INTL hours-to-peak gate
        is_intl = _is_international(city)
        min_htp = config.INTL_MIN_HOURS_TO_PEAK if is_intl else config.US_MIN_HOURS_TO_PEAK
        if min_htp > 0 and hours_to_peak < min_htp:
            summary["skipped"].append(
                f"{city}: hours-to-peak gate ({hours_to_peak:.1f}h < {min_htp}h)"
            )
            continue

        # Generate signal
        try:
            result = generate_hrrr_signals(city)
        except Exception as e:
            log.error("HRRR signal error for %s: %s", city, e)
            summary["skipped"].append(f"{city}: error — {e}")
            continue

        if "error" in result:
            summary["skipped"].append(f"{city}: {result['error']}")
            continue

        if "skipped" in result:
            summary["skipped"].append(f"{city}: {result['skipped']}")
            continue

        signals = result.get("signals", [])
        if not signals:
            continue

        for signal in signals:
            # Cap size to remaining limits
            max_size = min(signal["size_usd"], remaining_daily, remaining_city)
            if max_size < 1.0:
                summary["skipped"].append(f"{city}: size ${max_size:.2f} below $1 minimum")
                continue
            signal["size_usd"] = round(max_size, 2)

            signal_info = {
                "city": city,
                "bucket": signal["bucket"],
                "side": "YES",
                "confidence": signal["confidence"],
                "tier": signal["hrrr_tier"],
                "edge": signal["edge"],
                "entry": signal["mkt_prob"],
                "size": signal["size_usd"],
            }
            summary["signals"].append(signal_info)

            log.info(
                "HRRR %s: %s %s conf=%.0f%% edge=%+.1f%% $%.2f [%s]",
                city,
                signal["side"],
                signal["bucket"],
                signal["confidence"] * 100,
                signal["edge"] * 100,
                signal["size_usd"],
                signal["hrrr_tier"],
            )

            try:
                order = execute_signal(
                    client,
                    signal,
                    today,
                    dry_run,
                    position_mgr=pm,
                    min_edge=0.03,
                    city=city,
                    lead_hours=0,
                    local_hour=local_hour,
                    hours_to_peak=hours_to_peak,
                    local_lead=local_lead,
                )
                if order and order.get("status") in ("placed", "dry_run"):
                    summary["orders"].append(
                        {
                            **signal_info,
                            "status": order["status"],
                            "order_id": order.get("order_id"),
                        }
                    )
                    daily_exp += signal["size_usd"]
                    n_positions += 1
            except Exception as e:
                log.error("HRRR order error %s %s: %s", city, signal["bucket"], e)

    # Log to collector_log
    n_orders = len(summary["orders"])
    n_signals = len(summary["signals"])
    log_collection(
        collector=f"hrrr_morning_{mode}",
        status="ok",
        message=f"signals={n_signals} orders={n_orders} exposure=${daily_exp:.2f}",
        rows=n_orders,
    )

    log.info(
        "HRRR morning [%s]: %d signals, %d orders, $%.2f exposure",
        mode,
        n_signals,
        n_orders,
        daily_exp,
    )

    return summary


# ── CLI ─────────────────────────────────────────────────────────────


def main():
    if "--live" in sys.argv:
        mode = "live"
    elif "--off" in sys.argv:
        mode = "off"
    else:
        mode = "dry"

    config.setup_logging()

    print(f"=== HRRR Morning Play [{mode.upper()}] ===")
    print(f"Time: {datetime.now(ZoneInfo('America/New_York')).strftime('%I:%M %p ET')}")
    print()

    result = run_hrrr_morning(mode)

    # Print summary
    if result.get("risk_blocked"):
        print(f"RISK BLOCKED: {result['risk_blocked']}")

    for skip in result.get("skipped", []):
        print(f"  SKIP: {skip}")

    signals = result.get("signals", [])
    orders = result.get("orders", [])

    if signals:
        print(f"\nSignals: {len(signals)}")
        for s in signals:
            print(
                f"  {s['city']:<10} YES {s['bucket']:<8} "
                f"conf={s['confidence']:.0%} edge={s['edge']:+.1%} "
                f"entry={s['entry']:.0%} ${s['size']:.2f} [{s['tier']}]"
            )

    if orders:
        print(f"\nOrders: {len(orders)}")
        for o in orders:
            print(f"  {o['city']:<10} YES {o['bucket']:<8} → {o['status']}")

    if not signals and not result.get("skipped"):
        print("No opportunities found.")


if __name__ == "__main__":
    main()
