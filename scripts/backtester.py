"""
Backtest engine for the Bayesian temperature model.

Runs the model on every historical date where we have NWP forecasts + actuals.
Produces per-date predictions, bucket hit rates, calibration data, and
simulated edge estimates.

Supports both US cities (°F 2-degree buckets) and international cities
(°C single-degree buckets).

Usage:
    python -m scripts.backtester                # All 18 cities
    python -m scripts.backtester --city NYC      # Single city
    python -m scripts.backtester --us            # US cities only
"""

import json
import os
import sqlite3
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_conn
from models.bayesian_temp import DEFAULT_BUCKETS, BayesianTempModel
from models.signals import parse_bucket_boundaries

DEFAULT_SLIPPAGE_PCT = 0.02  # 2% slippage (half a typical 4% spread)

ALL_CITIES = list(config.CITIES.keys())
US_CITIES = [c for c in ALL_CITIES if config.CITIES.get(c, {}).get("temperature_unit") != "celsius"]
INTL_CITIES = [
    c for c in ALL_CITIES if config.CITIES.get(c, {}).get("temperature_unit") == "celsius"
]
LEAD_HOURS = [0, 24, 48, 72]
_LEGACY_MONOLITH_DB_PATH = os.path.expanduser("~/polymarket/data/weather_trading.db")


def _open_compat_db(tier: str, db_path: str = None) -> sqlite3.Connection:
    """Open a DB connection while honoring temp monolith overrides in tests.

    Older tests patch config.DB_PATH to point at a temporary monolith DB and
    expect all backtester reads/writes to use that file instead of routed split
    tiers. Keep routed behavior by default, but treat any non-canonical legacy
    DB path as an explicit runtime override.
    """
    if db_path:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    if config.DB_PATH != _LEGACY_MONOLITH_DB_PATH:
        conn = sqlite3.connect(config.DB_PATH)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    return get_conn(tier)


def _open_backtest_results_db() -> sqlite3.Connection:
    """Open the DB used for backtest_results persistence.

    Default to the routed trading tier in split-DB mode, but honor an explicit
    runtime override when callers patch config.DB_PATH to point at a temp DB.
    """
    return _open_compat_db("trading")


def _f_to_c(f: float) -> float:
    return (f - 32) * 5 / 9


def _c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def _make_celsius_buckets(center_c: int, n_inner: int = 7) -> list[tuple]:
    """
    Generate Polymarket-style °C single-degree buckets centered on center_c.

    Returns list of (label, lo_f, hi_f) tuples — boundaries in °F for
    model compatibility.

    Example for center_c=13:
        ≤9°C, 10°C, 11°C, 12°C, 13°C, 14°C, 15°C, 16°C, ≥17°C
    """
    half = n_inner // 2
    lo_c = center_c - half
    hi_c = center_c + half

    buckets = []
    # Lower tail: "≤X°C"
    buckets.append((f"≤{lo_c - 1}°C", -np.inf, _c_to_f(lo_c - 0.5)))

    # Inner single-degree buckets
    for c in range(lo_c, hi_c + 1):
        buckets.append((f"{c}°C", _c_to_f(c - 0.5), _c_to_f(c + 0.5)))

    # Upper tail: "≥X°C"
    buckets.append((f"≥{hi_c + 1}°C", _c_to_f(hi_c + 0.5), np.inf))

    return buckets


def _get_buckets_for_city(city: str, clim_mean: float) -> list[tuple]:
    """
    Get appropriate buckets for a city.

    US cities use DEFAULT_BUCKETS (°F, 2-degree wide).
    International cities use synthetic °C single-degree buckets
    centered on the climatological mean.

    clim_mean is in the city's native unit (°F for US, °C for intl)
    as returned by model.climatological_prior().
    """
    if city in US_CITIES:
        return DEFAULT_BUCKETS

    # clim_mean is already in °C for international cities — do NOT convert
    is_celsius = config.CITIES.get(city, {}).get("temperature_unit") == "celsius"
    center_c = round(clim_mean if is_celsius else _f_to_c(clim_mean))
    return _make_celsius_buckets(center_c)


def _bucket_for_temp(temp, buckets=None):
    """Return the bucket label that contains the given temperature."""
    if buckets is None:
        buckets = DEFAULT_BUCKETS
    for label, lo, hi in buckets:
        if lo <= temp < hi:
            return label
    return buckets[-1][0]


def _load_real_buckets_map(city: str, db_path: str = None) -> dict[str, list[tuple]]:
    """
    Load real market bucket definitions for all dates with snapshots.

    Returns {date_str: [(label, lo_f, hi_f), ...]} mapping.
    Falls back to empty dict if no snapshots exist.
    """
    conn = _open_compat_db("market", db_path=db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            WITH latest AS (
                SELECT market_date, bucket_label, bucket_mid_f,
                       yes_price,
                       ROW_NUMBER() OVER (
                           PARTITION BY market_date, bucket_label
                           ORDER BY fetch_ts DESC
                       ) AS rn
                FROM market_snapshots
                WHERE city = ?
            )
            SELECT market_date, bucket_label, bucket_mid_f, yes_price
            FROM latest WHERE rn = 1
            ORDER BY market_date, COALESCE(bucket_mid_f, 0)
        """,
            [city],
        ).fetchall()
    finally:
        conn.close()

    buckets_map: dict[str, list[tuple]] = {}
    prices_map: dict[str, dict[str, float]] = {}
    for r in rows:
        date = r["market_date"]
        lo, hi = parse_bucket_boundaries(r["bucket_label"], r["bucket_mid_f"])
        if date not in buckets_map:
            buckets_map[date] = []
            prices_map[date] = {}
        buckets_map[date].append((r["bucket_label"], lo, hi))
        if r["yes_price"] is not None:
            prices_map[date][r["bucket_label"]] = r["yes_price"]

    return buckets_map, prices_map


def run_backtest(city="NYC", walk_forward=False, use_wu=False, model_type="bayesian"):
    """
    Run backtest for one city.

    For each historical date with NWP forecasts + actual:
    - Load forecasts at each lead time
    - Run model prediction (bucket probabilities)
    - Record which bucket the actual landed in
    - Compute simulated edge vs climatological prior

    If use_wu=True, loads actuals from wu_daily table (WU API data,
    matches Polymarket resolution) instead of station_daily.

    If walk_forward=True, re-fits the model before each date using only
    data strictly before that date. This prevents data leakage but is
    significantly slower.

    If model_type="xgboost", uses XGBoostTempModel instead of BayesianTempModel.

    Returns list of result dicts, one per (date, lead).
    """
    if model_type == "xgboost":
        from models.xgboost_temp import XGBoostTempModel

        model = XGBoostTempModel(city=city, use_wu=use_wu)
    else:
        model = BayesianTempModel(city=city, use_wu=use_wu)
    if not walk_forward:
        model.fit()

    station = config.CITIES[city]["primary_station"]
    conn = get_conn("weather")
    conn.row_factory = sqlite3.Row

    is_celsius = config.CITIES[city].get("temperature_unit") == "celsius"

    try:
        # Get all dates with actuals
        # Store in NATIVE units (°F for US, °C for intl) to match buckets
        actuals = {}
        if use_wu:
            # WU API data — matches Polymarket resolution source
            # wu_daily stores native units (°F for US, °C for intl)
            for r in conn.execute(
                "SELECT date, max_temp FROM wu_daily WHERE station = ? AND max_temp IS NOT NULL",
                [station],
            ).fetchall():
                actuals[r["date"]] = r["max_temp"]
        else:
            if is_celsius:
                for r in conn.execute(
                    "SELECT date, COALESCE(max_temp_c, ROUND((max_temp_f - 32) * 5.0 / 9.0, 2)) as temp "
                    "FROM station_daily "
                    "WHERE station = ? AND source IN ('iem', 'obs_rollup', 'open_meteo') "
                    "AND (max_temp_c IS NOT NULL OR max_temp_f IS NOT NULL)",
                    [station],
                ).fetchall():
                    actuals[r["date"]] = r["temp"]
            else:
                for r in conn.execute(
                    "SELECT date, max_temp_f FROM station_daily "
                    "WHERE station = ? AND source IN ('iem', 'obs_rollup', 'open_meteo') "
                    "AND max_temp_f IS NOT NULL",
                    [station],
                ).fetchall():
                    actuals[r["date"]] = r["max_temp_f"]

        # Get all forecast data grouped by (date, lead, model)
        forecasts_raw = conn.execute(
            """
            SELECT valid_date, lead_hours, model, high_f,
                   ROW_NUMBER() OVER (
                       PARTITION BY valid_date, lead_hours, model
                       ORDER BY fetch_ts DESC
                   ) AS rn
            FROM nwp_forecasts
            WHERE city = ? AND high_f IS NOT NULL
              AND lead_hours IN (0, 24, 48, 72)
        """,
            [city],
        ).fetchall()

        # Group: {(date, lead): {model: forecast_in_native_units}}
        forecast_map = {}
        for r in forecasts_raw:
            if r["rn"] != 1:
                continue
            key = (r["valid_date"], r["lead_hours"])
            if key not in forecast_map:
                forecast_map[key] = {}
            # Model was trained in native units (°C for intl, °F for US)
            # so we must feed forecasts in the same units
            val = r["high_f"]
            if is_celsius:
                val = _f_to_c(val)
            forecast_map[key][r["model"]] = val

        # Get ensemble spreads (convert to native units for celsius cities)
        spreads = {}
        for r in conn.execute(
            "SELECT valid_date, AVG(high_spread_f) as spread "
            "FROM ensemble_forecasts "
            "WHERE city = ? AND high_spread_f IS NOT NULL "
            "GROUP BY valid_date",
            [city],
        ).fetchall():
            spread = r["spread"]
            if is_celsius:
                spread = spread * 5.0 / 9.0  # spread is a delta, not absolute
            spreads[r["valid_date"]] = spread

    finally:
        conn.close()

    # Load real market bucket definitions (if available)
    real_buckets_map, market_prices_map = _load_real_buckets_map(city)
    n_real_used = 0

    results = []
    _last_wf_date = None  # Track last walk-forward fit date to avoid redundant refits
    _wf_skip_count = 0  # Count walk-forward fit failures (log first, suppress rest)
    for (date, lead_hours), fc in sorted(forecast_map.items()):
        if date not in actuals:
            continue

        # Walk-forward: re-fit model using only data before this date
        if walk_forward and date != _last_wf_date:
            _last_wf_date = date
            try:
                model.fit(as_of_date=date)
            except Exception as e:
                # Not enough training data, NaN features, or XGBoost internal error — skip date
                if _wf_skip_count == 0:
                    print(f"    [walk-forward] {city} skipping {date}: {type(e).__name__}: {e}")
                _wf_skip_count += 1
                continue

        # Check that at least the global models are present
        missing = [m for m in model.models_used if m not in fc]
        if missing:
            continue

        actual = actuals[date]
        spread = spreads.get(date)

        # Get climatological prior for bucket generation
        dt = datetime.strptime(date, "%Y-%m-%d")
        try:
            clim_mean, clim_std = model.climatological_prior(
                dt.month,
                dt.day,
            )
        except RuntimeError:
            continue

        # Use real market buckets when available, else fall back to synthetic
        has_real_buckets = date in real_buckets_map and len(real_buckets_map[date]) >= 3
        if has_real_buckets:
            buckets = real_buckets_map[date]
            n_real_used += 1
        else:
            buckets = _get_buckets_for_city(city, clim_mean)

        try:
            pred = model.predict(
                fc,
                date,
                lead_hours,
                spread,
                buckets=buckets,
            )
        except Exception:
            continue

        actual_bucket = _bucket_for_temp(actual, buckets)
        model_prob_actual = pred["bucket_probs"].get(actual_bucket, 0)

        # Climatological baseline probability for each bucket
        from scipy.stats import norm

        clim_probs = {}
        for label, lo, hi in buckets:
            p = norm.cdf(hi, clim_mean, clim_std) - norm.cdf(lo, clim_mean, clim_std)
            clim_probs[label] = float(p)
        clim_prob_actual = clim_probs.get(actual_bucket, 0)

        # Top predicted bucket
        top_bucket = max(
            pred["bucket_probs"],
            key=pred["bucket_probs"].get,
        )
        top_prob = pred["bucket_probs"][top_bucket]

        # Prediction error
        error = pred["posterior_mean"] - actual

        # Simulated edge: model prob vs climatological prob for each bucket
        edges = {}
        for label in pred["bucket_probs"]:
            model_p = pred["bucket_probs"][label]
            clim_p = clim_probs.get(label, 0)
            if clim_p > 0.01:
                edges[label] = model_p - clim_p

        # Market edge: model prob vs market YES price (when real snapshots available)
        mkt_prices = market_prices_map.get(date, {})
        market_edges = {}
        for label in pred["bucket_probs"]:
            if label in mkt_prices and mkt_prices[label] > 0.01:
                market_edges[label] = pred["bucket_probs"][label] - mkt_prices[label]
        mkt_price_actual = mkt_prices.get(actual_bucket)

        results.append(
            {
                "city": city,
                "date": date,
                "lead_hours": lead_hours,
                "actual": actual,
                "actual_bucket": actual_bucket,
                "posterior_mean": pred["posterior_mean"],
                "posterior_std": pred["posterior_std"],
                "error": round(error, 2),
                "abs_error": round(abs(error), 2),
                "top_bucket": top_bucket,
                "top_prob": round(top_prob, 4),
                "hit": top_bucket == actual_bucket,
                "model_prob_actual": round(model_prob_actual, 4),
                "clim_prob_actual": round(clim_prob_actual, 4),
                "prob_lift": round(model_prob_actual - clim_prob_actual, 4),
                "bucket_probs": pred["bucket_probs"],
                "clim_probs": clim_probs,
                "edges": edges,
                "market_edges": market_edges,
                "market_prices": mkt_prices if mkt_prices else None,
                "mkt_price_actual": mkt_price_actual,
                "ensemble_spread": spread,
                "sigma_scaling": pred.get("sigma_scaling", 1.0),
                "bias_correction": pred.get("bias_correction", 0.0),
                "used_real_buckets": has_real_buckets,
            }
        )

    if _wf_skip_count > 0:
        print(f"    [walk-forward] {city}: {_wf_skip_count} dates skipped due to fit errors")

    return results


def run_all_cities(cities=None, walk_forward=False, use_wu=False, model_type="bayesian"):
    """Run backtest across multiple cities."""
    if cities is None:
        cities = ALL_CITIES
    all_results = []
    for city in cities:
        mode = " (walk-forward)" if walk_forward else ""
        wu_tag = " [WU actuals]" if use_wu else ""
        model_tag = f" [{model_type}]" if model_type != "bayesian" else ""
        print(f"Backtesting {city}{mode}{wu_tag}{model_tag}...")
        try:
            results = run_backtest(
                city, walk_forward=walk_forward, use_wu=use_wu, model_type=model_type
            )
            all_results.extend(results)
            hits = sum(1 for r in results if r["hit"])
            n = len(results)
            mae = np.mean([r["abs_error"] for r in results]) if results else 0
            unit = "°C" if city in INTL_CITIES else "°F"
            mae_display = mae  # already in native units (°F for US, °C for intl)
            real_ct = sum(1 for r in results if r.get("used_real_buckets"))
            real_info = f", {real_ct} with real buckets" if real_ct else ""
            print(
                f"  {n} predictions, {hits}/{n} top-bucket hits "
                f"({hits / n:.0%}), MAE={mae_display:.2f}{unit}{real_info}"
            )
        except Exception as e:
            print(f"  ERROR: {e}")
    return all_results


def save_results(results):
    """Save backtest results to DB, replacing any previous run."""
    if not results:
        return

    run_ts = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = _open_backtest_results_db()
    try:
        # Add new columns if missing (safe migration for existing DBs)
        for col, dtype in [
            ("market_edges", "TEXT"),
            ("market_prices", "TEXT"),
            ("mkt_price_actual", "REAL"),
            ("used_real_buckets", "INTEGER"),
        ]:
            try:
                conn.execute(f"ALTER TABLE backtest_results ADD COLUMN {col} {dtype}")
            except sqlite3.OperationalError:
                pass  # Column already exists

        # Clear previous results for the cities being tested (not all cities)
        cities_in_run = list({r["city"] for r in results})
        placeholders = ",".join("?" for _ in cities_in_run)
        conn.execute(f"DELETE FROM backtest_results WHERE city IN ({placeholders})", cities_in_run)

        conn.executemany(
            "INSERT INTO backtest_results "
            "(run_ts, city, date, lead_hours, actual, actual_bucket, "
            "posterior_mean, posterior_std, error, abs_error, "
            "top_bucket, top_prob, hit, model_prob_actual, "
            "clim_prob_actual, prob_lift, bucket_probs, clim_probs, "
            "edges, market_edges, market_prices, mkt_price_actual, "
            "ensemble_spread, sigma_scaling, bias_correction, used_real_buckets) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    run_ts,
                    r["city"],
                    r["date"],
                    r["lead_hours"],
                    r["actual"],
                    r["actual_bucket"],
                    r["posterior_mean"],
                    r["posterior_std"],
                    r["error"],
                    r["abs_error"],
                    r["top_bucket"],
                    r["top_prob"],
                    1 if r["hit"] else 0,
                    r["model_prob_actual"],
                    r["clim_prob_actual"],
                    r["prob_lift"],
                    json.dumps(r["bucket_probs"]),
                    json.dumps(r["clim_probs"]),
                    json.dumps(r["edges"]),
                    json.dumps(r.get("market_edges")) if r.get("market_edges") else None,
                    json.dumps(r.get("market_prices")) if r.get("market_prices") else None,
                    r.get("mkt_price_actual"),
                    r["ensemble_spread"],
                    r["sigma_scaling"],
                    r["bias_correction"],
                    1 if r.get("used_real_buckets") else 0,
                )
                for r in results
            ],
        )
        conn.commit()
        print(f"\nSaved {len(results)} results to backtest_results (run_ts={run_ts})")
    finally:
        conn.close()


def load_results():
    """Load backtest results from DB. Returns list of dicts."""
    conn = _open_backtest_results_db()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM backtest_results ORDER BY city, date, lead_hours"
        ).fetchall()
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
    finally:
        conn.close()


def get_last_run_ts():
    """Get timestamp of last backtest run, or None."""
    conn = _open_backtest_results_db()
    try:
        row = conn.execute("SELECT MAX(run_ts) FROM backtest_results").fetchone()
        return row[0] if row and row[0] else None
    finally:
        conn.close()


def backtest_market_price(results=None, cities=None, min_edge=0.05):
    """
    Simulate trading using real market prices from snapshots.

    For each D-0/D-1/D-2 prediction with real market data:
    - Compute edge = model_prob - market_price per bucket
    - Enter YES trades where edge > min_edge
    - P&L = (resolution - effective_entry) × size
    - Apply slippage to entry

    Returns list of simulated trade dicts.
    """

    if results is None:
        results = load_results()
    if cities:
        results = [r for r in results if r["city"] in cities]

    # Filter to results with real market prices
    priced_results = [r for r in results if r.get("market_prices")]

    trades = []
    for r in priced_results:
        bucket_probs = r["bucket_probs"]
        mkt_prices = r["market_prices"]

        for label, model_prob in bucket_probs.items():
            if label not in mkt_prices:
                continue
            mkt_price = mkt_prices[label]
            if mkt_price < 0.01 or mkt_price > 0.95:
                continue  # Skip near-certain outcomes

            edge = model_prob - mkt_price
            if edge < min_edge:
                continue

            # Apply slippage
            effective_entry = mkt_price * (1.0 + DEFAULT_SLIPPAGE_PCT)

            # Resolution: did this bucket win?
            won = r["actual_bucket"] == label
            payout = (1.0 - effective_entry) if won else -effective_entry

            # Size: proportional to edge, capped by tier logic
            kelly = min(edge / (1.0 - mkt_price), 0.25) if mkt_price < 1.0 else 0
            size_usd = min(kelly * 10000 * 0.5, 300)  # Half-Kelly, $300 cap
            if size_usd < 5:
                continue  # Below Polymarket minimum

            pnl = payout * size_usd

            trades.append(
                {
                    "city": r["city"],
                    "date": r["date"],
                    "lead_hours": r["lead_hours"],
                    "bucket": label,
                    "model_prob": round(model_prob, 4),
                    "mkt_price": round(mkt_price, 4),
                    "edge": round(edge, 4),
                    "effective_entry": round(effective_entry, 4),
                    "slippage": round(effective_entry - mkt_price, 4),
                    "size_usd": round(size_usd, 2),
                    "won": won,
                    "pnl": round(pnl, 2),
                    "actual_bucket": r["actual_bucket"],
                }
            )

    # Report
    print(f"\n{'=' * 70}")
    print(
        f"MARKET-PRICE BACKTEST: {len(trades)} trades from {len(priced_results)} priced predictions"
    )
    print(f"  (min edge: {min_edge:.0%}, slippage: {DEFAULT_SLIPPAGE_PCT:.0%})")
    print(f"{'=' * 70}")

    if not trades:
        print("  No qualifying trades (need predictions with real market prices)")
        return trades

    wins = sum(1 for t in trades if t["won"])
    total_pnl = sum(t["pnl"] for t in trades)
    total_risked = sum(t["effective_entry"] * t["size_usd"] for t in trades)
    avg_edge = np.mean([t["edge"] for t in trades])
    avg_size = np.mean([t["size_usd"] for t in trades])
    total_slippage = sum(t["slippage"] * t["size_usd"] for t in trades)

    print(f"\n  Win rate:         {wins}/{len(trades)} ({wins / len(trades):.0%})")
    print(f"  Total P&L:        ${total_pnl:+,.2f}")
    print(f"  Total risked:     ${total_risked:,.2f}")
    print(f"  ROI:              {total_pnl / total_risked:.1%}" if total_risked > 0 else "")
    print(f"  Avg edge:         {avg_edge:.1%}")
    print(f"  Avg size:         ${avg_size:.2f}")
    print(f"  Total slippage:   ${total_slippage:.2f}")

    # Per-lead breakdown
    print(f"\n  {'Lead':>6} {'N':>5} {'Wins':>5} {'Win%':>6} {'P&L':>10} {'Avg Edge':>9}")
    print(f"  {'-' * 46}")
    for lh in sorted(set(t["lead_hours"] for t in trades)):
        lead_trades = [t for t in trades if t["lead_hours"] == lh]
        lw = sum(1 for t in lead_trades if t["won"])
        lp = sum(t["pnl"] for t in lead_trades)
        le = np.mean([t["edge"] for t in lead_trades])
        print(
            f"  D-{lh // 24:>2}  {len(lead_trades):>5} {lw:>5} {lw / len(lead_trades):>5.0%} ${lp:>9,.2f} {le:>8.1%}"
        )

    # Per-city breakdown
    city_set = sorted({t["city"] for t in trades})
    if len(city_set) > 1:
        print(f"\n  {'City':<12} {'N':>4} {'Wins':>5} {'Win%':>6} {'P&L':>10}")
        print(f"  {'-' * 40}")
        for c in city_set:
            ct = [t for t in trades if t["city"] == c]
            cw = sum(1 for t in ct if t["won"])
            cp = sum(t["pnl"] for t in ct)
            print(f"  {c:<12} {len(ct):>4} {cw:>5} {cw / len(ct):>5.0%} ${cp:>9,.2f}")

    return trades


def backtest_hrrr_morning(results=None, cities=None):
    """
    Simulate HRRR morning play on backtest results.

    Filters for D-0 predictions (lead_hours=0) that have real market prices,
    applies the HRRR tier classification, and simulates P&L.

    Uses the same tier definitions and risk parameters as trading/hrrr_morning.py.
    """
    from trading.hrrr_morning import MIN_BUCKET_GAP, _classify_tier

    if results is None:
        results = load_results()

    if cities:
        results = [r for r in results if r["city"] in cities]

    # Filter to D-0 only
    d0_results = [r for r in results if r["lead_hours"] == 0]

    signals = []
    for r in d0_results:
        bucket_probs = r["bucket_probs"]
        if not bucket_probs:
            continue

        # Sort buckets by model probability
        sorted_probs = sorted(bucket_probs.items(), key=lambda x: -x[1])
        if len(sorted_probs) < 2:
            continue

        top_label, top_prob = sorted_probs[0]
        gap = top_prob - sorted_probs[1][1]

        # Signal clarity check
        if gap < MIN_BUCKET_GAP:
            continue

        # Tier classification
        tier_name, tier_cfg = _classify_tier(top_prob)
        if tier_name is None:
            continue

        # Check market price (need real market data for entry price)
        mkt_prices = r.get("market_prices")
        if not mkt_prices or top_label not in mkt_prices:
            continue

        entry_price = mkt_prices[top_label]

        # Entry price cap per tier
        if entry_price > tier_cfg["max_entry"]:
            continue

        # 50¢ absolute cap
        if entry_price > 0.50:
            continue

        edge = top_prob - entry_price
        if edge <= 0:
            continue

        # Determine if this trade would have won
        won = r["actual_bucket"] == top_label
        # Apply slippage: entry is worse by DEFAULT_SLIPPAGE_PCT
        effective_entry = entry_price * (1.0 + DEFAULT_SLIPPAGE_PCT)
        payout = (1.0 - effective_entry) if won else -effective_entry
        size_usd = tier_cfg["max_size"]
        pnl = payout * size_usd

        signals.append(
            {
                "city": r["city"],
                "date": r["date"],
                "bucket": top_label,
                "tier": tier_name,
                "confidence": top_prob,
                "gap": gap,
                "entry_price": entry_price,
                "effective_entry": effective_entry,
                "slippage": effective_entry - entry_price,
                "edge": edge,
                "size_usd": size_usd,
                "won": won,
                "pnl": pnl,
                "actual_bucket": r["actual_bucket"],
            }
        )

    # Report
    print(f"\n{'=' * 70}")
    print(
        f"HRRR MORNING PLAY BACKTEST: {len(signals)} qualifying signals from {len(d0_results)} D-0 predictions"
    )
    print(f"{'=' * 70}")

    if not signals:
        print("  No qualifying signals found (need D-0 predictions with real market prices)")
        return signals

    wins = sum(1 for s in signals if s["won"])
    total_pnl = sum(s["pnl"] for s in signals)
    total_risked = sum(s["entry_price"] * s["size_usd"] for s in signals)
    avg_edge = np.mean([s["edge"] for s in signals])
    avg_conf = np.mean([s["confidence"] for s in signals])

    print(f"\n  Win rate:         {wins}/{len(signals)} ({wins / len(signals):.0%})")
    print(f"  Total P&L:        ${total_pnl:+,.2f}")
    print(f"  Total risked:     ${total_risked:,.2f}")
    print(f"  ROI:              {total_pnl / total_risked:.1%}" if total_risked > 0 else "")
    print(f"  Avg confidence:   {avg_conf:.1%}")
    print(f"  Avg edge:         {avg_edge:.1%}")

    # Per-tier breakdown
    print(f"\n  {'Tier':<8} {'N':>4} {'Wins':>5} {'Win%':>6} {'P&L':>10} {'Avg Edge':>9}")
    print(f"  {'-' * 46}")
    for tier in ["ULTRA", "HIGH", "MEDIUM", "LOW"]:
        tier_sigs = [s for s in signals if s["tier"] == tier]
        if not tier_sigs:
            continue
        tw = sum(1 for s in tier_sigs if s["won"])
        tp = sum(s["pnl"] for s in tier_sigs)
        te = np.mean([s["edge"] for s in tier_sigs])
        print(
            f"  {tier:<8} {len(tier_sigs):>4} {tw:>5} {tw / len(tier_sigs):>5.0%} ${tp:>9,.2f} {te:>8.1%}"
        )

    # Per-city breakdown
    city_set = sorted({s["city"] for s in signals})
    if len(city_set) > 1:
        print(f"\n  {'City':<12} {'N':>4} {'Wins':>5} {'Win%':>6} {'P&L':>10}")
        print(f"  {'-' * 40}")
        for c in city_set:
            cs = [s for s in signals if s["city"] == c]
            cw = sum(1 for s in cs if s["won"])
            cp = sum(s["pnl"] for s in cs)
            print(f"  {c:<12} {len(cs):>4} {cw:>5} {cw / len(cs):>5.0%} ${cp:>9,.2f}")

    return signals


def backtest_price_path_exits(results=None, cities=None, min_edge=0.05):
    """
    Simulate TP/SL exits using real intraday price paths from market_snapshots.

    For each backtest result:
    1. Load the full snapshot time series for each bucket
    2. Use earliest snapshot as entry price (not stored market_prices which are post-resolution)
    3. Compute edge using early prices, enter if edge > min_edge
    4. Walk through subsequent snapshots checking for TP/SL triggers
    5. Compare: hold-to-resolution vs active exit management

    Returns list of trade dicts with exit details.
    """
    from trading.risk import compute_initial_tp_sl, trailing_distance

    if results is None:
        results = load_results()
    if cities:
        results = [r for r in results if r["city"] in cities]

    conn = get_conn("market")
    conn.row_factory = sqlite3.Row

    # Pre-load all snapshot data grouped by (city, market_date, bucket_label)
    # Use earliest non-extreme prices as entry prices
    print("  Loading snapshot price paths...")
    snapshot_cache = {}
    for row in conn.execute(
        """
        SELECT city, market_date, bucket_label, fetch_ts, yes_price
        FROM market_snapshots
        WHERE yes_price IS NOT NULL
        ORDER BY city, market_date, bucket_label, fetch_ts
        """
    ).fetchall():
        key = (row["city"], row["market_date"], row["bucket_label"])
        if key not in snapshot_cache:
            snapshot_cache[key] = []
        snapshot_cache[key].append({"ts": row["fetch_ts"], "yes_price": row["yes_price"]})

    print(f"  Loaded {len(snapshot_cache)} bucket price paths")

    trades = []
    city_date_counts = {}  # Track signals per city-date (max 5)

    for r in results:
        city = r["city"]
        market_date = r["date"]
        bucket_probs = r["bucket_probs"]

        cd_key = (city, market_date)

        # Determine signal generation time based on lead hours.
        # D-0: signal generated morning of market date (~10:00 UTC)
        # D-1: signal generated morning of day before
        # D-2: signal generated morning of 2 days before
        lead_hours = r.get("lead_hours", 0)
        try:
            from datetime import datetime, timedelta

            mdt = datetime.strptime(market_date, "%Y-%m-%d")
            signal_dt = mdt - timedelta(hours=lead_hours)
            # Assume signal generated at 10:00 UTC on that day
            signal_ts = signal_dt.strftime("%Y-%m-%d") + "T10:00:00Z"
        except Exception:
            signal_ts = market_date + "T10:00:00Z"

        # Build edge list using snapshot price at signal time (not earliest)
        bucket_edges = []
        for label, model_prob in bucket_probs.items():
            snap_key = (city, market_date, label)
            snaps = snapshot_cache.get(snap_key, [])
            if len(snaps) < 5:
                continue

            # Find the first snapshot AFTER signal generation time
            entry_yp = None
            entry_idx = None
            for i, s in enumerate(snaps):
                if s["ts"] >= signal_ts:
                    yp = s["yes_price"]
                    if 0.01 < yp < 0.99:
                        entry_yp = yp
                        entry_idx = i
                        break

            if entry_yp is None:
                continue
            bucket_edges.append(
                (label, model_prob, entry_yp, abs(model_prob - entry_yp), entry_idx)
            )
        bucket_edges.sort(key=lambda x: -x[3])

        for label, model_prob, entry_yp, _, entry_idx in bucket_edges:
            # Check edge for both YES and NO side
            yes_edge = model_prob - entry_yp

            if yes_edge >= min_edge:
                side = "YES"
                entry_price = entry_yp * (1 + DEFAULT_SLIPPAGE_PCT)
                fair_value = model_prob
            elif -yes_edge >= min_edge:
                side = "NO"
                entry_price = (1 - entry_yp) * (1 + DEFAULT_SLIPPAGE_PCT)
                fair_value = 1 - model_prob
            else:
                continue

            if entry_price < 0.03:
                continue  # Can't realistically fill at sub-3¢

            # Max 5 signals per city-date
            if city_date_counts.get(cd_key, 0) >= 5:
                continue

            # Load the full price path for this bucket — only AFTER entry
            snap_key = (city, market_date, label)
            snapshots = snapshot_cache.get(snap_key, [])

            if entry_idx is None or entry_idx >= len(snapshots):
                continue

            # Only use snapshots after the entry point
            post_entry_snaps = snapshots[entry_idx + 1 :]
            if len(post_entry_snaps) < 3:
                continue

            # Convert to token price series (YES or NO token)
            price_path = []
            for s in post_entry_snaps:
                yp = s["yes_price"]
                token_price = yp if side == "YES" else (1.0 - yp)
                price_path.append({"ts": s["ts"], "price": token_price})

            if len(price_path) < 5:
                continue

            # Resolution outcome
            won = r["actual_bucket"] == label
            if side == "NO":
                won = not won
            resolution_price = 1.0 if won else 0.0

            # --- Simulate TP/SL exits ---
            tp, sl = compute_initial_tp_sl(entry_price, fair_value, side)
            trail_high = entry_price

            # Realistic sizing: tier caps (lotto/core/expensive)
            if entry_price < 0.10:
                max_size = 300  # Lotto: 3% of $10k
            elif entry_price <= 0.50:
                max_size = 800  # Core: 8%
            else:
                max_size = 600  # Expensive: 6%
            # Half-Kelly capped
            edge_pct = abs(fair_value - entry_price) / entry_price if entry_price > 0 else 0
            kelly_size = min(edge_pct * 0.5 * 10000, max_size)
            kelly_size = max(kelly_size, 5)  # Polymarket minimum
            shares = kelly_size / entry_price
            remaining_shares = shares
            exit_pnl = 0.0
            exit_type = "hold_to_resolution"
            exit_ts = None
            partial_exits = 0
            last_price = entry_price  # Track last valid price for no-expiry

            for pt in price_path:
                p = pt["price"]
                last_price = p

                # Check SL (sl=0 means disabled for lotto tier)
                if sl and p <= sl and remaining_shares > 0:
                    exit_p = p * (1 - DEFAULT_SLIPPAGE_PCT)  # Exit slippage
                    exit_pnl += (exit_p - entry_price) * remaining_shares
                    exit_type = "sl"
                    exit_ts = pt["ts"]
                    remaining_shares = 0
                    break

                # Check TP (partial: sell 75%, keep 25% runners)
                if tp and p >= tp and remaining_shares > 0:
                    exit_p = p * (1 - DEFAULT_SLIPPAGE_PCT)  # Exit slippage
                    if partial_exits == 0:
                        # First TP: sell 75%
                        exit_shares = remaining_shares * 0.75
                        exit_pnl += (exit_p - entry_price) * exit_shares
                        remaining_shares -= exit_shares
                        partial_exits += 1
                        exit_type = "tp_partial"
                        exit_ts = pt["ts"]
                        # Set new TP for runners (higher target)
                        tp = min(p + 0.10, 0.95)
                        sl = max(entry_price, sl) if sl else 0  # Move SL to breakeven (if enabled)
                    else:
                        # Runner TP
                        exit_pnl += (exit_p - entry_price) * remaining_shares
                        remaining_shares = 0
                        exit_type = "tp_full"
                        exit_ts = pt["ts"]
                        break

                # Trailing stop logic (only if SL enabled)
                if sl and p > trail_high:
                    trail_high = p
                    dist = trailing_distance(p)
                    # Move SL to breakeven once 5¢ in profit
                    if p >= entry_price + 0.05:
                        sl = max(sl, entry_price)
                    # Trailing SL ratchet
                    trail_sl = trail_high - dist - 0.05
                    if trail_sl > sl:
                        sl = trail_sl

            # Add remaining shares at resolution
            no_expiry_pnl = exit_pnl  # Save pre-resolution state
            if remaining_shares > 0:
                exit_pnl += (resolution_price - entry_price) * remaining_shares
                # No-expiry: exit at last market price with slippage
                last_exit_p = last_price * (1 - DEFAULT_SLIPPAGE_PCT)
                no_expiry_pnl += (last_exit_p - entry_price) * remaining_shares

            # Compare with pure hold-to-resolution
            hold_pnl = (resolution_price - entry_price) * shares

            # Already sized realistically via Kelly + tier caps
            size_usd = round(shares * entry_price, 2)

            city_date_counts[cd_key] = city_date_counts.get(cd_key, 0) + 1

            trades.append(
                {
                    "city": city,
                    "date": market_date,
                    "lead_hours": r["lead_hours"],
                    "bucket": label,
                    "side": side,
                    "entry_price": round(entry_price, 4),
                    "fair_value": round(fair_value, 4),
                    "tp": round(tp or 0, 4),
                    "sl_initial": round(sl or 0, 4),
                    "snapshots": len(price_path),
                    "won": won,
                    "exit_type": exit_type,
                    "exit_ts": exit_ts,
                    "size_usd": round(size_usd, 2),
                    "exit_pnl": round(exit_pnl, 2),
                    "hold_pnl": round(hold_pnl, 2),
                    "pnl_diff": round(exit_pnl - hold_pnl, 2),
                    "no_expiry_pnl": round(no_expiry_pnl, 2),
                    "partial_exits": partial_exits,
                }
            )

    conn.close()

    # --- Report ---
    print(f"\n{'=' * 70}")
    print(f"PRICE-PATH EXIT BACKTEST: {len(trades)} trades with intraday TP/SL simulation")
    print(f"  (min edge: {min_edge:.0%}, slippage: {DEFAULT_SLIPPAGE_PCT:.0%})")
    print(f"{'=' * 70}")

    if not trades:
        print("  No qualifying trades (need predictions with snapshot price paths)")
        return trades

    # Overall comparison — 3 strategies
    total_exit_pnl = sum(t["exit_pnl"] for t in trades)
    total_hold_pnl = sum(t["hold_pnl"] for t in trades)
    total_no_expiry = sum(t["no_expiry_pnl"] for t in trades)
    exit_wins = sum(1 for t in trades if t["exit_pnl"] > 0)
    hold_wins = sum(1 for t in trades if t["hold_pnl"] > 0)
    ne_wins = sum(1 for t in trades if t["no_expiry_pnl"] > 0)

    print(f"\n  {'Strategy':<22} {'P&L':>10} {'Win Rate':>10} {'Avg P&L':>10}")
    print(f"  {'-' * 55}")
    print(
        f"  {'TP/SL (resolve)':<22} ${total_exit_pnl:>9,.2f} "
        f"{exit_wins / len(trades):>9.0%} ${total_exit_pnl / len(trades):>9.2f}"
    )
    print(
        f"  {'TP/SL (no-expiry)':<22} ${total_no_expiry:>9,.2f} "
        f"{ne_wins / len(trades):>9.0%} ${total_no_expiry / len(trades):>9.2f}"
    )
    print(
        f"  {'Hold to Resolution':<22} ${total_hold_pnl:>9,.2f} "
        f"{hold_wins / len(trades):>9.0%} ${total_hold_pnl / len(trades):>9.2f}"
    )
    best = max(total_exit_pnl, total_no_expiry, total_hold_pnl)
    best_name = (
        "TP/SL" if best == total_exit_pnl else ("No-expiry" if best == total_no_expiry else "Hold")
    )
    print(f"\n  Best strategy: {best_name} (${best:+,.2f})")

    # By exit type
    exit_types = {}
    for t in trades:
        et = t["exit_type"]
        if et not in exit_types:
            exit_types[et] = {"n": 0, "pnl": 0}
        exit_types[et]["n"] += 1
        exit_types[et]["pnl"] += t["exit_pnl"]

    print(f"\n  {'Exit Type':<22} {'N':>5} {'P&L':>10} {'Avg':>8}")
    print(f"  {'-' * 48}")
    for et in ["tp_partial", "tp_full", "sl", "hold_to_resolution"]:
        if et in exit_types:
            d = exit_types[et]
            print(f"  {et:<22} {d['n']:>5} ${d['pnl']:>9,.2f} ${d['pnl'] / d['n']:>7.2f}")

    # By side
    print(f"\n  {'Side':<6} {'N':>5} {'TP/SL':>10} {'No-expiry':>10} {'Hold':>10}")
    print(f"  {'-' * 44}")
    for side_name in ["YES", "NO"]:
        st_ = [t for t in trades if t["side"] == side_name]
        if st_:
            se = sum(t["exit_pnl"] for t in st_)
            sne = sum(t["no_expiry_pnl"] for t in st_)
            sh = sum(t["hold_pnl"] for t in st_)
            print(f"  {side_name:<6} {len(st_):>5} ${se:>9,.2f} ${sne:>9,.2f} ${sh:>9,.2f}")

    # By city
    city_set = sorted({t["city"] for t in trades})
    if len(city_set) > 1:
        print(f"\n  {'City':<12} {'N':>4} {'Exit P&L':>10} {'Hold P&L':>10} {'Diff':>10}")
        print(f"  {'-' * 50}")
        for c in city_set:
            ct = [t for t in trades if t["city"] == c]
            ce = sum(t["exit_pnl"] for t in ct)
            ch = sum(t["hold_pnl"] for t in ct)
            print(f"  {c:<12} {len(ct):>4} ${ce:>9,.2f} ${ch:>9,.2f} ${ce - ch:>+9,.2f}")

    return trades


if __name__ == "__main__":
    cities = ALL_CITIES
    if "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            cities = [sys.argv[idx + 1]]
    elif "--us" in sys.argv:
        cities = US_CITIES
    elif "--intl" in sys.argv:
        cities = INTL_CITIES

    wf = "--walk-forward" in sys.argv
    hrrr = "--hrrr" in sys.argv
    mkt_price = "--market-price" in sys.argv
    price_path = "--price-path" in sys.argv
    use_wu = "--wu" in sys.argv
    model_type = "bayesian"
    if "--model" in sys.argv:
        idx = sys.argv.index("--model")
        if idx + 1 < len(sys.argv):
            model_type = sys.argv[idx + 1]

    if price_path:
        # Price-path mode: use cached results, no need to re-run backtest
        print("Price-path exit backtest: simulating TP/SL on intraday snapshots")
        cached = load_results()
        if cities != ALL_CITIES:
            cached = [r for r in cached if r["city"] in cities]
        backtest_price_path_exits(cached, cities)
        sys.exit(0)

    if wf:
        print("Walk-forward mode: model re-fits for each date (slower, no data leakage)")
    if use_wu:
        print("Using WU API actuals (matches Polymarket resolution source)")

    results = run_all_cities(cities, walk_forward=wf, use_wu=use_wu, model_type=model_type)
    save_results(results)
    print(f"Total: {len(results)} predictions across {len(cities)} cities")

    if hrrr:
        backtest_hrrr_morning(results, cities)
    if mkt_price:
        backtest_market_price(results, cities)
