"""
Integration Test Agent — Post-migration and schema validation.

Validates end-to-end data flow: DB schema, collectors, model, signals.

Schedule: After schema/pipeline changes, or on-demand.
Exit codes: 0 = pass, 1 = warnings, 2 = failures.

Usage:
    python -m scripts.agents.integration_test
    python -m scripts.agents.integration_test --json
    python -m scripts.agents.integration_test --verbose
"""

import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import config

RESULTS = []


def _pass(test, detail=""):
    RESULTS.append({"test": test, "status": "PASS", "detail": detail})


def _fail(test, detail=""):
    RESULTS.append({"test": test, "status": "FAIL", "detail": detail})


def _warn(test, detail=""):
    RESULTS.append({"test": test, "status": "WARN", "detail": detail})


def test_db_schema(conn):
    expected = {
        "nwp_forecasts": ["city", "model", "valid_date", "high_f", "high_c", "low_c", "fetch_ts"],
        "ensemble_forecasts": [
            "city",
            "model",
            "valid_date",
            "high_mean_f",
            "high_mean_c",
            "high_spread_f",
            "high_spread_c",
            "high_std_f",
            "high_std_c",
        ],
        "station_obs_hourly": ["station", "obs_time", "temp_f", "temp_c", "source"],
        "station_daily": [
            "station",
            "date",
            "max_temp_f",
            "max_temp_c",
            "min_temp_f",
            "min_temp_c",
            "source",
        ],
        "market_snapshots": [
            "condition_id",
            "city",
            "market_date",
            "bucket_label",
            "yes_price",
            "fetch_ts",
        ],
        "order_log": [
            "market_date",
            "bucket",
            "side",
            "price",
            "size_usd",
            "status",
            "city",
            "edge",
        ],
        "calibration_state": ["city", "per_lead_state"],
        "backtest_results": [
            "city",
            "date",
            "lead_hours",
            "actual",
            "abs_error",
            "hit",
            "top_prob",
        ],
        "tp_tracking": ["condition_id", "original_size"],
        "spread_log": ["order_id"],
        "live_equity_log": [
            "wallet_balance",
            "effective_bankroll",
            "total_equity",
            "n_open_positions",
        ],
    }
    for table, required_cols in expected.items():
        actual = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if not actual:
            _fail(f"schema:{table}", "Table does not exist")
            continue
        missing = [c for c in required_cols if c not in actual]
        if missing:
            _fail(f"schema:{table}", f"Missing columns: {missing}")
        else:
            _pass(f"schema:{table}", f"{len(actual)} columns OK")


def test_celsius_data_flow(conn):
    intl_cities = [
        c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") == "celsius"
    ]
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    for city in intl_cities[:5]:
        row = conn.execute(
            "SELECT COUNT(*) as n, COUNT(high_c) as with_c "
            "FROM nwp_forecasts WHERE city = ? AND fetch_ts > ?",
            [city, cutoff],
        ).fetchone()
        if row["n"] == 0:
            _warn(f"celsius:nwp:{city}", "No recent forecasts")
        elif row["with_c"] == 0:
            _fail(f"celsius:nwp:{city}", f"{row['n']} forecasts, 0 have high_c")
        else:
            _pass(f"celsius:nwp:{city}", f"{row['with_c']}/{row['n']} have high_c")
    for city in intl_cities[:5]:
        row = conn.execute(
            "SELECT COUNT(*) as n, COUNT(high_mean_c) as with_c "
            "FROM ensemble_forecasts WHERE city = ? AND fetch_ts > ?",
            [city, cutoff],
        ).fetchone()
        if row["n"] == 0:
            _warn(f"celsius:ensemble:{city}", "No recent ensembles")
        elif row["with_c"] == 0:
            _fail(f"celsius:ensemble:{city}", f"{row['n']} ensembles, 0 have high_mean_c")
        else:
            _pass(f"celsius:ensemble:{city}", f"{row['with_c']}/{row['n']} have high_mean_c")
    for city in intl_cities[:5]:
        station = config.CITIES[city].get("primary_station", "")
        if not station:
            continue
        row = conn.execute(
            "SELECT COUNT(*) as n, COUNT(temp_c) as with_c "
            "FROM station_obs_hourly WHERE station = ? AND obs_time > ?",
            [station, cutoff],
        ).fetchone()
        if row["n"] == 0:
            _warn(f"celsius:obs:{city}", "No recent obs")
        elif row["with_c"] == 0:
            _fail(f"celsius:obs:{city}", f"{row['n']} obs, 0 have temp_c")
        else:
            _pass(f"celsius:obs:{city}", f"{row['with_c']}/{row['n']} have temp_c")


def test_config_consistency():
    required_keys = ["lat", "lon", "tz", "temperature_unit", "primary_station"]
    for city, cfg in config.CITIES.items():
        missing = [k for k in required_keys if k not in cfg]
        if missing:
            _fail(f"config:{city}", f"Missing keys: {missing}")
        else:
            _pass(f"config:{city}")
        unit = cfg.get("temperature_unit")
        if unit not in ("fahrenheit", "celsius"):
            _fail(f"config:unit:{city}", f"Invalid temperature_unit: {unit}")


def test_model_predictions(conn):
    for city in ["NYC", "London", "Tokyo"]:
        if city not in config.CITIES:
            _warn(f"model:{city}", "City not in config")
            continue
        try:
            from models.bayesian_temp import BayesianTempModel

            model = BayesianTempModel(db_path=config.DB_PATH, city=city)
            if not model.load_state():
                _warn(f"model:{city}", "No saved state — needs fit")
                continue
            is_c = config.CITIES[city].get("temperature_unit") == "celsius"
            pred = model.predict_from_db(
                target_date=(datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d"),
                lead_hours=24,
            )
            if pred is None:
                _warn(
                    f"model:{city}", "predict_from_db returned None — data may not be available yet"
                )
                continue
            mean, std = pred["posterior_mean"], pred["posterior_std"]
            if is_c:
                if not (-30 <= mean <= 50):
                    _fail(f"model:{city}", f"°C mean {mean} out of range")
                else:
                    _pass(f"model:{city}", f"mean={mean:.1f}°C, std={std:.1f}°C")
            else:
                if not (-20 <= mean <= 120):
                    _fail(f"model:{city}", f"°F mean {mean} out of range")
                else:
                    _pass(f"model:{city}", f"mean={mean:.1f}°F, std={std:.1f}°F")
        except Exception as e:
            err = str(e)
            if "No forecasts" in err or "no data" in err.lower():
                _warn(f"model:{city}", f"data not available: {err}")
            else:
                _fail(f"model:{city}", f"Error: {err}")


def test_signal_generation():
    try:
        from models.signals import generate_signals

        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
        for city in ["NYC", "London"]:
            if city not in config.CITIES:
                continue
            result = generate_signals(tomorrow, lead_hours=24, city=city)
            if result is None:
                _warn(f"signals:{city}", "returned None")
            elif isinstance(result, dict) and "error" in result:
                _warn(f"signals:{city}", f"no data: {result['error']}")
            elif not isinstance(result, dict) or "signals" not in result:
                _warn(f"signals:{city}", "Unexpected return type")
            else:
                sigs = result["signals"]
                tradeable = [s for s in sigs if s.get("side") in ("YES", "NO")]
                _pass(f"signals:{city}", f"{len(sigs)} buckets, {len(tradeable)} tradeable")
    except Exception as e:
        _fail("signals", f"Error: {e}")


def test_us_city_fahrenheit(conn):
    us_cities = [
        c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") == "fahrenheit"
    ]
    for city in us_cities[:3]:
        station = config.CITIES[city].get("primary_station", "")
        if not station:
            continue
        row = conn.execute(
            "SELECT AVG(temp_f) as avg_f FROM station_obs_hourly "
            "WHERE station = ? AND obs_time > datetime('now', '-48 hours') AND temp_f IS NOT NULL",
            [station],
        ).fetchone()
        if row["avg_f"] is None:
            _warn(f"us_data:{city}", "No recent obs")
        elif not (0 <= row["avg_f"] <= 120):
            _fail(f"us_data:{city}", f"Avg temp {row['avg_f']:.1f}°F out of range")
        else:
            _pass(f"us_data:{city}", f"Avg temp {row['avg_f']:.1f}°F")


def test_dry_pnl_resolution(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
    if "actual_temp" not in cols:
        _warn("dry_pnl:schema", "actual_temp column missing")
        return
    intl_cities = [
        c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") == "celsius"
    ]
    for city in intl_cities:
        rows = conn.execute(
            "SELECT actual_temp, market_date FROM order_log "
            "WHERE city = ? AND status = 'dry_run' AND resolved = 1 AND actual_temp IS NOT NULL "
            "AND market_date >= '2026-03-11'",
            [city],
        ).fetchall()
        for r in rows:
            if r["actual_temp"] > 60:
                _fail(
                    f"dry_pnl:{city}",
                    f"actual_temp={r['actual_temp']} on {r['market_date']} looks like °F",
                )
                return
        if rows:
            _pass(f"dry_pnl:{city}", f"{len(rows)} post-migration orders, temps in °C range")


def test_xgboost_model():
    """Validate XGBoost model can load state and predict."""
    try:
        from models.xgboost_temp import XGBoostTempModel
    except ImportError:
        _warn("xgboost:import", "xgboost package not installed")
        return
    try:
        model = XGBoostTempModel(city="NYC")
        if not model.load_state():
            _warn("xgboost:state", "no saved model state — run scripts/train_xgboost.py")
            return
        _pass("xgboost:state", f"model loaded (v={getattr(model, 'model_version', '?')})")
        # Test prediction for NYC
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tomorrow = (datetime.now(ZoneInfo("America/New_York"))).strftime("%Y-%m-%d")
        pred = model.predict_from_db(tomorrow, lead_hours=24)
        if pred and "posterior_mean" in pred:
            mean = pred["posterior_mean"]
            _pass(
                "xgboost:predict_nyc",
                f"NYC D-1: {mean:.1f}°F, std={pred.get('posterior_std', 0):.1f}",
            )
        else:
            _warn("xgboost:predict_nyc", f"prediction returned: {pred}")
        # Test for an international city
        model.city = "London"
        pred_intl = model.predict_from_db(tomorrow, lead_hours=24)
        if pred_intl and "posterior_mean" in pred_intl:
            mean = pred_intl["posterior_mean"]
            _pass(
                "xgboost:predict_london",
                f"London D-1: {mean:.1f}°C, std={pred_intl.get('posterior_std', 0):.1f}",
            )
        else:
            _warn("xgboost:predict_london", f"prediction returned: {pred_intl}")
    except Exception as e:
        _fail("xgboost:predict", str(e))


def test_data_api_connectivity():
    """Validate Data API endpoints are reachable and return expected data."""
    try:
        from trading.data_api import DataAPIClient

        api = DataAPIClient()

        # Positions endpoint
        positions = api.get_positions()
        if not isinstance(positions, list):
            _fail("data_api:positions", f"Expected list, got {type(positions)}")
        else:
            _pass("data_api:positions", f"{len(positions)} positions returned")

        # Portfolio value
        try:
            value = api.get_portfolio_value()
            if isinstance(value, (int, float)) and value >= 0:
                _pass("data_api:value", f"${value:,.2f}")
            else:
                _warn("data_api:value", f"Unexpected value: {value}")
        except Exception as e:
            _fail("data_api:value", str(e))

        # Closed positions
        try:
            closed = api.get_closed_positions(limit=5)
            if isinstance(closed, list):
                _pass("data_api:closed", f"{len(closed)} closed positions")
            else:
                _warn("data_api:closed", f"Expected list, got {type(closed)}")
        except Exception as e:
            _fail("data_api:closed", str(e))

        # Validate position data shape
        if positions:
            p = positions[0]
            expected_fields = ["size", "avgPrice", "currentValue", "conditionId"]
            missing = [f for f in expected_fields if f not in p]
            if missing:
                _warn("data_api:schema", f"Position missing fields: {missing}")
            else:
                _pass("data_api:schema", "Position fields OK")

    except ImportError:
        _warn("data_api:import", "trading.data_api not available")
    except Exception as e:
        _fail("data_api:connectivity", str(e))


def test_live_dry_isolation():
    """Verify live and dry-run orders are properly isolated in order_log."""
    try:
        conn = sqlite3.connect(config.DB_PATH)
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row

        # Check that live orders don't have dry_run status
        leak = conn.execute(
            "SELECT COUNT(*) FROM order_log "
            "WHERE status = 'dry_run' AND order_id IS NOT NULL "
            "AND order_id NOT LIKE 'dry_%'"
        ).fetchone()[0]

        if leak > 0:
            _fail("isolation:leak", f"{leak} orders look live but have dry_run status")
        else:
            _pass("isolation:leak", "No live/dry status leaks")

        # Check mode column exists for explicit isolation
        cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
        if "status" in cols:
            live_count = conn.execute(
                "SELECT COUNT(*) FROM order_log WHERE status NOT IN ('dry_run', 'intraday_exit')"
            ).fetchone()[0]
            dry_count = conn.execute(
                "SELECT COUNT(*) FROM order_log WHERE status = 'dry_run'"
            ).fetchone()[0]
            _pass("isolation:counts", f"live={live_count}, dry={dry_count}")

        conn.close()
    except Exception as e:
        _fail("isolation", str(e))


def run(as_json=False, verbose=False):
    RESULTS.clear()
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    test_db_schema(conn)
    test_celsius_data_flow(conn)
    test_config_consistency()
    test_model_predictions(conn)
    test_signal_generation()
    test_us_city_fahrenheit(conn)
    test_dry_pnl_resolution(conn)
    conn.close()
    test_xgboost_model()
    test_data_api_connectivity()
    test_live_dry_isolation()
    report = {
        "agent": "integration_test",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "results": RESULTS,
        "summary": {
            "pass": sum(1 for r in RESULTS if r["status"] == "PASS"),
            "warn": sum(1 for r in RESULTS if r["status"] == "WARN"),
            "fail": sum(1 for r in RESULTS if r["status"] == "FAIL"),
            "total": len(RESULTS),
        },
    }
    fails = report["summary"]["fail"]
    report["overall"] = "FAIL" if fails else ("WARN" if report["summary"]["warn"] else "PASS")
    exit_code = 2 if fails else (1 if report["summary"]["warn"] else 0)
    if as_json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_report(report, verbose)
    return report, exit_code


def _print_report(r, verbose=False):
    s = r["summary"]
    print("=" * 60)
    print(f"  INTEGRATION TEST — {r['timestamp']}")
    print(f"  Status: {r['overall']}  ({s['pass']} pass, {s['warn']} warn, {s['fail']} fail)")
    print("=" * 60)
    for result in r["results"]:
        if result["status"] == "PASS" and not verbose:
            continue
        icon = {"PASS": "OK", "WARN": "!!", "FAIL": "XX"}[result["status"]]
        detail = f" — {result['detail']}" if result.get("detail") else ""
        print(f"  [{icon}] {result['test']}{detail}")


if __name__ == "__main__":
    _, code = run(as_json="--json" in sys.argv, verbose="--verbose" in sys.argv or "-v" in sys.argv)
    sys.exit(code)
