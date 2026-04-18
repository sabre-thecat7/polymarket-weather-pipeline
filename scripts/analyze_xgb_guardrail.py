"""XGB Guardrail Impact Analysis — should XGB disagree block NO signals?

Replays XGB predictions on ALL resolved post-epoch NO positions.
Classifies each as XGB-agree or XGB-disagree based on the same logic
as the Story 14 guardrail. Compares P&L outcomes between groups.

Usage:
    python -m scripts.analyze_xgb_guardrail
    python -m scripts.analyze_xgb_guardrail --city Seoul
    python -m scripts.analyze_xgb_guardrail --verbose

ANALYSIS ONLY — does not modify any operational code or data.
"""

import argparse
import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import CITIES
from db_router import get_conn
from v2 import config as v2cfg
from v2.model_server import ModelServer

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger(__name__)

# The guardrail threshold: XGB edge >= this means XGB thinks YES is likely
# (i.e., XGB disagrees with OLS NO thesis)
XGB_CONFIRM_EDGE = v2cfg.INTL_OLS_NO_XGB_CONFIRM_EDGE  # -0.03


def _is_intl(city: str) -> bool:
    return CITIES.get(city, {}).get("temperature_unit", "fahrenheit") == "celsius"


def _short_label(label: str) -> str:
    """Shorten bucket label from market_snapshots to match position bucket format."""
    is_celsius = "°C" in label
    m = re.search(r"(-?\d+)°[FC] or (?:below|lower)", label)
    if m:
        return f"≤{m.group(1)}°C" if is_celsius else f"≤{m.group(1)}"
    m = re.search(r"(-?\d+)°[FC] or (?:higher|above)", label)
    if m:
        return f"≥{m.group(1)}°C" if is_celsius else f"≥{m.group(1)}"
    m = re.search(r"between (-?\d+)-(-?\d+)°[FC]", label)
    if m:
        return f"{m.group(1)}-{m.group(2)}°C" if is_celsius else f"{m.group(1)}-{m.group(2)}"
    m = re.search(r"be (-?\d+)°C", label)
    if m:
        return f"{m.group(1)}°C"
    return label[:20]


def _load_forecasts(conn_w, city: str, mdate: str, lead_hours: int) -> dict[str, float]:
    """Load NWP forecasts from weather.db, deduped to latest fetch_ts per model.

    Returns dict of {model_name: temperature} in native units (°C for INTL, °F for US).
    """
    is_celsius = _is_intl(city)
    temp_col = "high_c" if is_celsius else "high_f"

    rows = conn_w.execute(
        f"""SELECT model, {temp_col} as value, fetch_ts
            FROM nwp_forecasts
            WHERE city = ? AND valid_date = ? AND lead_hours = ?
              AND {temp_col} IS NOT NULL
            ORDER BY fetch_ts DESC""",
        (city, mdate, lead_hours),
    ).fetchall()

    # Dedup: latest fetch_ts per model
    forecasts = {}
    for model_name, value, _ts in rows:
        if model_name not in forecasts:
            forecasts[model_name] = float(value)
    return forecasts


def _load_market_buckets(conn_m, city: str, mdate: str) -> list[tuple[str, float, float]]:
    """Load bucket definitions from market_snapshots for a city+date.

    Returns list of (label, lo, hi) tuples where label is the full bucket_label.
    """
    from models.signals import parse_bucket_boundaries

    rows = conn_m.execute(
        """WITH latest AS (
               SELECT bucket_label, bucket_mid_f,
                      ROW_NUMBER() OVER (
                          PARTITION BY bucket_label
                          ORDER BY fetch_ts DESC
                      ) AS rn
               FROM market_snapshots
               WHERE market_date = ? AND city = ?
           )
           SELECT bucket_label, bucket_mid_f FROM latest WHERE rn = 1
           ORDER BY COALESCE(bucket_mid_f, 0)""",
        (mdate, city),
    ).fetchall()

    buckets = []
    for label, mid_f in rows:
        lo, hi = parse_bucket_boundaries(label, mid_f)
        buckets.append((label, float(lo), float(hi)))
    return buckets


def run_analysis(city_filter: str | None = None, verbose: bool = False):
    """Replay XGB on resolved NO positions and compare agree vs disagree outcomes."""

    # Load XGB model
    ms = ModelServer()
    if not ms.load_xgb():
        log.error("Cannot load XGB model — analysis aborted")
        return
    log.info("XGB model loaded: xgb_loaded=%s", ms.xgb_loaded())

    conn_t = get_conn("trading")
    conn_w = get_conn("weather")
    conn_m = get_conn("market")

    # Load resolved NO positions with full signal data
    query = """
        SELECT p.id, p.city, p.market_date, p.bucket, p.side,
               p.entry_price, p.pnl, p.shares, p.cost_basis,
               s.our_prob, s.mkt_prob, s.edge, s.posterior_mean, s.posterior_std,
               s.lead_hours, s.xgb_confirmed, s.xgb_disagree,
               o.signal_source
        FROM v2_positions p
        JOIN v2_orders o ON p.order_id = o.id
        JOIN v2_signals s ON o.signal_id = s.id
        WHERE p.status = 'closed' AND p.side = 'NO' AND p.mode = 'dry'
          AND p.market_date >= '2026-04-07'
          AND s.posterior_mean IS NOT NULL
          AND o.signal_source = 'ols'
    """
    params = []
    if city_filter:
        query += " AND p.city = ?"
        params.append(city_filter)
    query += " ORDER BY p.market_date, p.city"

    positions = conn_t.execute(query, params).fetchall()
    log.info("Loaded %d resolved NO positions (OLS, post-epoch)", len(positions))

    # Cache: market buckets per (city, date)
    _bucket_cache: dict[tuple[str, str], list[tuple[str, float, float]]] = {}

    results = []
    skipped_no_forecast = 0
    skipped_no_xgb = 0
    skipped_not_intl = 0
    skipped_no_buckets = 0

    for pos in positions:
        (
            pos_id,
            city,
            mdate,
            bucket,
            side,
            entry_price,
            pnl,
            shares,
            cost_basis,
            our_prob,
            mkt_prob,
            edge,
            post_mean,
            post_std,
            lead_hours,
            xgb_confirmed_stored,
            xgb_disagree_stored,
            signal_source,
        ) = pos

        # Only INTL cities have the guardrail
        if not _is_intl(city):
            skipped_not_intl += 1
            continue

        # Check XGB model availability for this city
        xgb_model = ms._get_xgb_for_city(city)
        if not xgb_model:
            skipped_no_xgb += 1
            continue

        # Load forecasts for this city+date from nwp_forecasts
        effective_lead = lead_hours if lead_hours else 24
        forecasts = _load_forecasts(conn_w, city, mdate, effective_lead)

        if len(forecasts) < 3:
            skipped_no_forecast += 1
            continue

        # Load market buckets for this city+date (cached)
        cache_key = (city, mdate)
        if cache_key not in _bucket_cache:
            _bucket_cache[cache_key] = _load_market_buckets(conn_m, city, mdate)
        market_buckets = _bucket_cache[cache_key]

        if not market_buckets:
            skipped_no_buckets += 1
            continue

        # Run XGB prediction with proper buckets
        try:
            xgb_pred = ms.predict_xgb(
                city,
                forecasts,
                mdate,
                effective_lead,
                buckets=market_buckets,
            )
            if xgb_pred is None:
                skipped_no_xgb += 1
                continue
            xgb_bucket_probs = xgb_pred.get("bucket_probs", {})
        except Exception as e:
            if verbose:
                log.warning("XGB predict failed for %s %s: %s", city, mdate, e)
            skipped_no_xgb += 1
            continue

        # Find the XGB probability for this bucket.
        # bucket_probs keys are full labels from market_snapshots;
        # position bucket is a short label like "16°C".
        # Match by converting full labels to short labels.
        xgb_prob = None
        for label, prob in xgb_bucket_probs.items():
            short = _short_label(label)
            if short == bucket:
                xgb_prob = prob
                break

        # Fallback: direct match (in case bucket_probs already uses short labels)
        if xgb_prob is None:
            xgb_prob = xgb_bucket_probs.get(bucket)

        # Fallback: numeric extraction match
        if xgb_prob is None:
            bucket_nums = re.findall(r"-?\d+", bucket)
            for label, prob in xgb_bucket_probs.items():
                label_nums = re.findall(r"-?\d+", label)
                if bucket_nums and label_nums and bucket_nums[0] == label_nums[0]:
                    xgb_prob = prob
                    break

        if xgb_prob is None:
            skipped_no_xgb += 1
            if verbose:
                log.warning(
                    "No bucket match: %s %s bucket=%s, xgb_keys=%s",
                    city,
                    mdate,
                    bucket,
                    list(xgb_bucket_probs.keys())[:3],
                )
            continue

        # Classify: does XGB agree or disagree with the NO thesis?
        # XGB disagree = XGB thinks YES is likely (xgb_prob - mkt_prob >= threshold)
        # This matches signal_engine.py line 1460
        xgb_edge = xgb_prob - mkt_prob
        xgb_agrees = xgb_edge < XGB_CONFIRM_EDGE  # XGB also thinks NO

        results.append(
            {
                "id": pos_id,
                "city": city,
                "date": mdate,
                "bucket": bucket,
                "entry_price": entry_price,
                "pnl": pnl,
                "shares": shares,
                "our_prob": our_prob,
                "mkt_prob": mkt_prob,
                "xgb_prob": xgb_prob,
                "xgb_edge": xgb_edge,
                "xgb_agrees": xgb_agrees,
                "was_winner": pnl > 0,
            }
        )

    conn_t.close()
    conn_w.close()
    conn_m.close()

    log.info(
        "Replayed %d positions (skipped: %d no forecast, %d no XGB/bucket, %d US, %d no market buckets)",
        len(results),
        skipped_no_forecast,
        skipped_no_xgb,
        skipped_not_intl,
        skipped_no_buckets,
    )

    if not results:
        log.error("No results — cannot analyze")
        return

    # === ANALYSIS ===
    agree = [r for r in results if r["xgb_agrees"]]
    disagree = [r for r in results if not r["xgb_agrees"]]

    def metrics(subset, label):
        if not subset:
            print(f"  {label}: 0 positions")
            return
        n = len(subset)
        pnls = [r["pnl"] for r in subset]
        gw = sum(p for p in pnls if p > 0)
        gl = sum(abs(p) for p in pnls if p < 0)
        pf = gw / gl if gl > 0 else float("inf")
        wr = sum(1 for p in pnls if p > 0) / n * 100
        total = sum(pnls)
        print(
            f"  {label}: N={n}, P&L=${total:.0f}, PF={pf:.2f}, WR={wr:.0f}%, "
            f"GW=${gw:.0f}, GL=${gl:.0f}"
        )

    print("\n" + "=" * 80)
    print("XGB GUARDRAIL IMPACT ANALYSIS")
    print(f"Replayed {len(results)} INTL NO positions (post-epoch, OLS source)")
    print(f"XGB confirm threshold: {XGB_CONFIRM_EDGE}")
    print("=" * 80)

    print("\n--- OVERALL ---")
    metrics(results, "ALL")
    metrics(agree, "XGB AGREES (would pass guardrail)")
    metrics(disagree, "XGB DISAGREES (would be blocked)")

    print("\n--- GUARDRAIL VALUE ---")
    agree_pnl = sum(r["pnl"] for r in agree)
    disagree_pnl = sum(r["pnl"] for r in disagree)
    print(f"  If guardrail active:   P&L = ${agree_pnl:.0f} (only agree trades)")
    print(f"  If guardrail inactive: P&L = ${agree_pnl + disagree_pnl:.0f} (all trades)")
    print(f"  Guardrail delta:       ${agree_pnl - (agree_pnl + disagree_pnl):+.0f}")
    if disagree_pnl > 0:
        print(f"  VERDICT: Guardrail HURTS — blocks ${disagree_pnl:.0f} in profitable trades")
    elif disagree_pnl < 0:
        print(f"  VERDICT: Guardrail HELPS — prevents ${abs(disagree_pnl):.0f} in losses")
    else:
        print("  VERDICT: Guardrail NEUTRAL")

    # By city
    print("\n--- BY CITY ---")
    cities = sorted(set(r["city"] for r in results))
    print(
        f"  {'City':15s} {'Agree':>6s} {'Disagree':>9s} {'Agree PF':>9s} {'Dis PF':>9s} {'Dis P&L':>9s} {'Verdict':>10s}"
    )
    for city in cities:
        city_agree = [r for r in agree if r["city"] == city]
        city_disagree = [r for r in disagree if r["city"] == city]
        if not city_agree and not city_disagree:
            continue
        a_gw = sum(r["pnl"] for r in city_agree if r["pnl"] > 0)
        a_gl = sum(abs(r["pnl"]) for r in city_agree if r["pnl"] < 0)
        a_pf = a_gw / a_gl if a_gl > 0 else 0
        d_gw = sum(r["pnl"] for r in city_disagree if r["pnl"] > 0)
        d_gl = sum(abs(r["pnl"]) for r in city_disagree if r["pnl"] < 0)
        d_pf = d_gw / d_gl if d_gl > 0 else 0
        d_pnl = sum(r["pnl"] for r in city_disagree)
        verdict = "HELPS" if d_pnl < -5 else "HURTS" if d_pnl > 5 else "FLAT"
        print(
            f"  {city:15s} {len(city_agree):6d} {len(city_disagree):9d} "
            f"{a_pf:9.2f} {d_pf:9.2f} ${d_pnl:8.0f} {verdict:>10s}"
        )

    # By XGB probability bucket
    print("\n--- BY XGB PROBABILITY (disagree group only) ---")
    for lo, hi, label in [
        (0.0, 0.3, "XGB<30%"),
        (0.3, 0.5, "30-50%"),
        (0.5, 0.7, "50-70%"),
        (0.7, 0.9, "70-90%"),
        (0.9, 1.0, "90%+"),
    ]:
        sub = [r for r in disagree if lo <= r["xgb_prob"] < hi]
        if not sub:
            continue
        pnl = sum(r["pnl"] for r in sub)
        wr = sum(1 for r in sub if r["pnl"] > 0) / len(sub) * 100
        print(f"  {label}: N={len(sub)}, P&L=${pnl:.0f}, WR={wr:.0f}%")

    # Verbose: show individual disagree positions
    if verbose:
        print("\n--- DISAGREE POSITIONS (sorted by P&L) ---")
        print(
            f"  {'City':15s} {'Date':12s} {'Bucket':8s} {'Entry':>6s} {'P&L':>8s} "
            f"{'OurP':>6s} {'MktP':>6s} {'XGB':>6s} {'XGBedge':>8s}"
        )
        for r in sorted(disagree, key=lambda x: x["pnl"]):
            print(
                f"  {r['city']:15s} {r['date']:12s} {r['bucket']:8s} {r['entry_price']:6.2f} "
                f"${r['pnl']:7.1f} {r['our_prob']:6.3f} {r['mkt_prob']:6.3f} "
                f"{r['xgb_prob']:6.3f} {r['xgb_edge']:+7.3f}"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="XGB guardrail impact analysis")
    parser.add_argument("--city", type=str, help="Filter to single city")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()
    run_analysis(city_filter=args.city, verbose=args.verbose)
