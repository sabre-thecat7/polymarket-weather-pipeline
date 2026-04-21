"""
End-to-end orchestration test: data → model → signals → execution → risk.

Verifies the full pipeline flows correctly using a temp SQLite DB
seeded with synthetic data. No production data or network calls.
"""

import os
import sqlite3
import tempfile
from datetime import datetime, timedelta
from unittest.mock import patch

import numpy as np

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

TEST_DATE = "2026-03-15"
TRAIN_DAYS = 40  # enough for model fitting (need >= 30)
STATION = "KLGA"
CITY = "NYC"
MODELS = ["gfs_seamless", "ecmwf_ifs025", "ncep_nbm_conus"]
BASE_TEMP = 55.0  # base high temp in °F for synthetic data


def _create_db(db_path: str):
    """Create all tables using the production schema."""
    # Import here so config.DB_PATH patch is active
    from collectors.db import SCHEMA_SQL

    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)

    # order_log table (created lazily in executor, need it for assertions)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS order_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT DEFAULT (datetime('now')),
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            order_id TEXT,
            status TEXT,
            city TEXT DEFAULT 'NYC',
            edge REAL,
            lead_hours INTEGER,
            resolved INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


def _seed_era5(conn: sqlite3.Connection):
    """Seed ERA5 climatology data (365 days, 2 years for window coverage)."""
    rows = []
    for year in range(2020, 2022):
        base = datetime(year, 1, 1)
        for d in range(365):
            dt = base + timedelta(days=d)
            doy = dt.timetuple().tm_yday
            # Realistic seasonal cycle: cold in winter, warm in summer
            seasonal = 30.0 * np.sin(2 * np.pi * (doy - 80) / 365)
            temp = 55.0 + seasonal + np.random.default_rng(year * 1000 + d).normal(0, 3)
            rows.append(
                (
                    f"{STATION}_ERA5",
                    dt.strftime("%Y-%m-%d"),
                    round(temp, 1),
                    None,
                    None,
                    None,
                    None,
                    "era5",
                )
            )
    conn.executemany(
        "INSERT INTO station_daily "
        "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
        "dominant_wind_dir, total_precip_in, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def _seed_training_data(conn: sqlite3.Connection):
    """
    Seed NWP forecasts + station actuals for TRAIN_DAYS dates before TEST_DATE.

    Each date gets forecasts from all 3 models at lead_hours 0 and 48,
    plus a station_daily actual.
    """
    rng = np.random.default_rng(42)
    test_dt = datetime.strptime(TEST_DATE, "%Y-%m-%d")

    nwp_rows = []
    actual_rows = []

    for i in range(TRAIN_DAYS):
        dt = test_dt - timedelta(days=TRAIN_DAYS - i)
        date_str = dt.strftime("%Y-%m-%d")
        # Actual temperature with some noise
        actual = BASE_TEMP + rng.normal(0, 5)

        actual_rows.append(
            (
                STATION,
                date_str,
                round(actual, 1),
                round(actual - 15, 1),
                None,
                None,
                None,
                "iem",
            )
        )

        for lead_hours in [0, 48]:
            # Distinct fetch_ts per lead to satisfy UNIQUE(fetch_ts, model, valid_date, city)
            fetch_ts = (dt - timedelta(hours=lead_hours + 6)).strftime("%Y-%m-%dT%H:%M:%SZ")
            for model in MODELS:
                # Forecast = actual + model-specific bias + noise
                bias = {"gfs_seamless": -1.0, "ecmwf_ifs025": -0.5, "ncep_nbm_conus": 0.3}[model]
                forecast = actual + bias + rng.normal(0, 2)
                nwp_rows.append(
                    (
                        fetch_ts,
                        model,
                        date_str,
                        lead_hours,
                        round(forecast, 1),
                        round(forecast - 15, 1),
                        None,
                        None,
                        None,
                        None,
                        CITY,
                    )
                )

    conn.executemany(
        "INSERT INTO station_daily "
        "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
        "dominant_wind_dir, total_precip_in, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        actual_rows,
    )

    conn.executemany(
        "INSERT INTO nwp_forecasts "
        "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
        "wind_max_mph, wind_dir_dominant, precip_sum_in, "
        "raw_response_id, city) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        nwp_rows,
    )


def _seed_test_day_forecasts(conn: sqlite3.Connection):
    """Seed NWP forecasts for TEST_DATE itself (the day we generate signals for)."""
    rows = []
    for lead_hours in [0, 48]:
        # Distinct fetch_ts per lead to satisfy UNIQUE constraint
        fetch_ts = f"{TEST_DATE}T{6 + lead_hours:02d}:00:00Z"
        for model in MODELS:
            # Forecast around 57°F for test date
            forecast = {"gfs_seamless": 56.5, "ecmwf_ifs025": 57.0, "ncep_nbm_conus": 57.8}[model]
            rows.append(
                (
                    fetch_ts,
                    model,
                    TEST_DATE,
                    lead_hours,
                    forecast,
                    forecast - 15,
                    None,
                    None,
                    None,
                    None,
                    CITY,
                )
            )
    conn.executemany(
        "INSERT INTO nwp_forecasts "
        "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
        "wind_max_mph, wind_dir_dominant, precip_sum_in, "
        "raw_response_id, city) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def _seed_market_snapshots(conn: sqlite3.Connection):
    """Seed market snapshot rows for TEST_DATE with realistic bucket labels."""
    fetch_ts = f"{TEST_DATE}T08:00:00Z"
    buckets = [
        (
            "Will the high temperature in New York be 51°F or below on March 15?",
            50.0,
            0.05,
            0.95,
            "cond_51below",
            "tok_yes_51below",
            "tok_no_51below",
        ),
        (
            "Will the high temperature in New York be between 52-53°F on March 15?",
            52.5,
            0.08,
            0.92,
            "cond_5253",
            "tok_yes_5253",
            "tok_no_5253",
        ),
        (
            "Will the high temperature in New York be between 54-55°F on March 15?",
            54.5,
            0.15,
            0.85,
            "cond_5455",
            "tok_yes_5455",
            "tok_no_5455",
        ),
        (
            "Will the high temperature in New York be between 56-57°F on March 15?",
            56.5,
            0.25,
            0.75,
            "cond_5657",
            "tok_yes_5657",
            "tok_no_5657",
        ),
        (
            "Will the high temperature in New York be between 58-59°F on March 15?",
            58.5,
            0.20,
            0.80,
            "cond_5859",
            "tok_yes_5859",
            "tok_no_5859",
        ),
        (
            "Will the high temperature in New York be between 60-61°F on March 15?",
            60.5,
            0.12,
            0.88,
            "cond_6061",
            "tok_yes_6061",
            "tok_no_6061",
        ),
        (
            "Will the high temperature in New York be 62°F or higher on March 15?",
            63.0,
            0.08,
            0.92,
            "cond_62above",
            "tok_yes_62above",
            "tok_no_62above",
        ),
    ]

    rows = []
    for label, mid_f, yes_price, no_price, cond_id, tok_yes, tok_no in buckets:
        rows.append(
            (
                fetch_ts,
                CITY,
                TEST_DATE,
                label,
                mid_f,
                yes_price,
                no_price,
                1000.0,
                cond_id,
                tok_yes,
                tok_no,
            )
        )

    conn.executemany(
        "INSERT INTO market_snapshots "
        "(fetch_ts, city, market_date, bucket_label, bucket_mid_f, "
        "yes_price, no_price, volume, condition_id, "
        "clob_token_yes, clob_token_no) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def _seed_hourly_obs(conn: sqlite3.Connection):
    """Seed station_obs_hourly rows for TEST_DATE (for live tracker)."""
    rows = []
    for hour in range(0, 16):
        obs_time = f"{TEST_DATE} {hour:02d}:00:00"
        # Temperature ramps up through the day, peaks at 62°F around 2pm
        if hour < 8:
            temp = 42.0 + hour * 1.5
        elif hour < 14:
            temp = 54.0 + (hour - 8) * 1.5
        else:
            temp = 63.0 - (hour - 14) * 0.5
        rows.append(
            (
                STATION,
                obs_time,
                round(temp, 1),
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                "iem",
            )
        )

    conn.executemany(
        "INSERT INTO station_obs_hourly "
        "(station, obs_time, temp_f, dewpoint_f, wind_dir, wind_speed_kt, "
        "wind_gust_kt, pressure_mb, visibility_mi, sky_condition, "
        "precip_1hr_in, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------


def test_e2e_pipeline():
    """
    Walk through the full pipeline linearly:
      1. Create temp DB with schema
      2. Seed synthetic data
      3. Fit Bayesian model
      4. Generate signals
      5. Execute signals (dry run)
      6. Run live tracker
      7. Check risk limits
      8. Verify position dedup
    """
    db_path = tempfile.mktemp(suffix=".db")

    try:
        # Patch config.DB_PATH globally so all modules use the temp DB
        with (
            patch("config.DB_PATH", db_path),
            patch("collectors.db.DB_PATH", db_path),
            patch(
                "db_router.DB_PATHS", {"trading": db_path, "weather": db_path, "market": db_path}
            ),
        ):
            # ── Step 1: Create schema ──────────────────────────────────
            _create_db(db_path)

            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA journal_mode=WAL")

            # ── Step 2: Seed data ──────────────────────────────────────
            _seed_era5(conn)
            _seed_training_data(conn)
            _seed_test_day_forecasts(conn)
            _seed_market_snapshots(conn)
            _seed_hourly_obs(conn)
            conn.commit()

            # Verify seeding
            nwp_count = conn.execute("SELECT COUNT(*) FROM nwp_forecasts").fetchone()[0]
            actual_count = conn.execute(
                "SELECT COUNT(*) FROM station_daily WHERE source = 'iem'"
            ).fetchone()[0]
            market_count = conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0]
            era5_count = conn.execute(
                "SELECT COUNT(*) FROM station_daily WHERE source = 'era5'"
            ).fetchone()[0]
            conn.close()

            assert nwp_count > 0, f"Expected NWP rows, got {nwp_count}"
            assert actual_count >= TRAIN_DAYS, f"Expected {TRAIN_DAYS}+ actuals"
            assert market_count == 7, f"Expected 7 market rows, got {market_count}"
            assert era5_count > 0, f"Expected ERA5 rows, got {era5_count}"

            # ── Step 3: Fit Bayesian model ─────────────────────────────
            from models.bayesian_temp import BayesianTempModel

            model = BayesianTempModel(db_path=db_path, city=CITY)
            model.fit()

            assert model.is_fitted, "Model should be fitted"
            assert model.n_samples >= TRAIN_DAYS, (
                f"Expected {TRAIN_DAYS}+ samples, got {model.n_samples}"
            )
            assert len(model.models_used) > 0, "Model should use at least 1 NWP model"
            assert model.residual_std > 0, "Residual std should be positive"

            # ── Step 4: Generate signals ───────────────────────────────
            from models.signals import generate_signals, load_market_buckets

            # Verify market buckets load correctly
            buckets = load_market_buckets(TEST_DATE, city=CITY, db_path=db_path)
            assert len(buckets) == 7, f"Expected 7 buckets, got {len(buckets)}"
            assert all(
                k in buckets[0] for k in ("label", "lo", "hi", "yes_price", "condition_id")
            ), "Bucket missing expected keys"

            # Generate signals with the pre-fitted model
            result = generate_signals(
                TEST_DATE,
                lead_hours=0,
                city=CITY,
                db_path=db_path,
                bankroll=1000.0,
                model=model,
            )

            assert "error" not in result, f"Signal generation error: {result.get('error')}"
            assert "signals" in result, "Result should have 'signals' key"
            assert len(result["signals"]) == 7, f"Expected 7 signals, got {len(result['signals'])}"

            # Verify signal structure
            for sig in result["signals"]:
                for key in (
                    "bucket",
                    "our_prob",
                    "mkt_prob",
                    "edge",
                    "side",
                    "size_usd",
                    "condition_id",
                ):
                    assert key in sig, f"Signal missing key: {key}"
                assert 0 <= sig["our_prob"] <= 1, "our_prob out of range"
                assert sig["side"] in ("YES", "NO", "PASS"), f"Unexpected side: {sig['side']}"

            # Model info should be populated
            mi = result["model_info"]
            assert "posterior_mean" in mi
            assert "posterior_std" in mi
            assert mi["posterior_std"] > 0

            # Portfolio info
            pf = result["portfolio"]
            assert pf["max_budget"] > 0

            # ── Step 5: Execute signals (dry run) ──────────────────────
            from trading.executor import execute_signal
            from trading.positions import PositionManager

            pm = PositionManager(db_path=db_path)

            actionable = [
                s for s in result["signals"] if s["side"] in ("YES", "NO") and s["size_usd"] >= 1.0
            ]
            assert len(actionable) > 0, "Should have at least 1 actionable signal"

            orders = []
            for sig in actionable:
                order = execute_signal(
                    client=None,
                    signal=sig,
                    target_date=TEST_DATE,
                    dry_run=True,
                    position_mgr=pm,
                    min_edge=0.01,  # low threshold so signals pass
                    city=CITY,
                    lead_hours=0,
                )
                if order:
                    orders.append(order)

            assert len(orders) > 0, "Should have placed at least 1 dry-run order"
            assert all(o["status"] == "dry_run" for o in orders), "All orders should be dry_run"

            # Verify order_log entries were created
            conn = sqlite3.connect(db_path)
            order_log_count = conn.execute(
                "SELECT COUNT(*) FROM order_log WHERE status = 'dry_run'"
            ).fetchone()[0]
            conn.close()
            assert order_log_count > 0, "order_log should have dry_run entries"

            # ── Step 6: Dedup — re-executing should be blocked ─────────
            # Execute the same signals again — dedup in executor should
            # prevent new order_log entries (dry_run dedup in _log_order).
            conn = sqlite3.connect(db_path)
            count_before = conn.execute("SELECT COUNT(*) FROM order_log").fetchone()[0]
            conn.close()

            for sig in actionable:
                execute_signal(
                    client=None,
                    signal=sig,
                    target_date=TEST_DATE,
                    dry_run=True,
                    position_mgr=pm,
                    min_edge=0.01,
                    city=CITY,
                    lead_hours=0,
                )

            conn = sqlite3.connect(db_path)
            count_after = conn.execute("SELECT COUNT(*) FROM order_log").fetchone()[0]
            conn.close()
            assert count_after == count_before, (
                f"Dedup failed: {count_after} > {count_before} order_log rows after re-execution"
            )

            # ── Step 7: Live tracker ───────────────────────────────────
            from models.live_tracker import live_signals

            live_result = live_signals(
                target_date=TEST_DATE,
                city=CITY,
                db_path=db_path,
            )
            assert "error" not in live_result, f"Live tracker error: {live_result.get('error')}"
            assert "signals" in live_result
            assert live_result["obs"]["max_so_far"] > 0, "Should have observed a max temp"
            assert live_result["obs"]["obs_count"] > 0

            # With max_so_far around 63°F, the ">=62" bucket should be
            # CONFIRMED YES, and lower buckets should be CONFIRMED NO.
            confirmed = [
                s for s in live_result["signals"] if s.get("status", "").startswith("CONFIRMED")
            ]
            assert len(confirmed) > 0, "Live tracker should have confirmed outcomes with 63°F max"

            # ── Step 8: Risk limits ────────────────────────────────────
            from trading.risk import RiskLimits, compute_initial_tp_sl

            risk = RiskLimits(position_mgr=pm, db_path=db_path)
            can_trade, reason = risk.can_trade()
            assert can_trade, f"Should be able to trade: {reason}"
            assert reason == "ok"

            # Daily stats should show clean state
            stats = risk.get_daily_stats()
            assert stats["n_open"] == 0, "No open positions (only dry-run orders)"
            assert stats["realized_pnl"] == 0.0

            # ── Step 9: Position creation + TP/SL ──────────────────────
            # Simulate creating a real position to verify lifecycle
            tp, sl = compute_initial_tp_sl(entry_price=0.25, model_fair_value=0.40, side="YES")
            assert tp > 0.25, "TP should be above entry for YES"
            assert sl < 0.25, "SL should be below entry for YES"
            assert sl > 0, "SL should be positive"

            pos_id = pm.create_position(
                market_date=TEST_DATE,
                bucket="56-57",
                condition_id="cond_5657",
                token_id="tok_yes_5657",
                side="YES",
                entry_price=0.25,
                shares=40,
                cost_basis=10.0,
                order_id="test_order_1",
                model_fair_value=0.40,
                city=CITY,
                tp_price=tp,
                sl_price=sl,
            )
            assert pos_id > 0, "Position should be created"

            # Verify position exists
            positions = pm.get_open_positions()
            assert len(positions) == 1
            assert positions[0]["bucket"] == "56-57"
            assert positions[0]["status"] == "open"

            # Dedup at position level: creating duplicate should fail
            try:
                pm.create_position(
                    market_date=TEST_DATE,
                    bucket="56-57",
                    condition_id="cond_5657",
                    token_id="tok_yes_5657",
                    side="YES",
                    entry_price=0.25,
                    shares=40,
                    cost_basis=10.0,
                    city=CITY,
                )
                assert False, "Duplicate position should raise IntegrityError"
            except sqlite3.IntegrityError:
                pass  # expected

            # has_position dedup should block executor
            assert pm.has_position(TEST_DATE, "56-57", "YES", city=CITY), (
                "has_position should detect existing position"
            )

            # Verify deployed capital tracking
            deployed = pm.get_deployed_capital()
            assert deployed == 10.0, f"Expected $10 deployed, got {deployed}"

            # Risk limits with position
            can_trade, reason = risk.can_trade()
            assert can_trade, "Should still be able to trade with 1 position"

            # ── Step 10: Verify pipeline chain ─────────────────────────
            # Model output → signals: posterior drives bucket probs
            assert result["model_info"]["posterior_mean"] > 0
            # Signals → executor: actionable signals produced orders
            assert len(orders) > 0
            # Executor → order_log: dry_run entries logged
            assert order_log_count > 0
            # Risk gate: can_trade returns True for clean state
            assert can_trade

            print("\n=== E2E Pipeline Test PASSED ===")
            print(
                f"  Model: {len(model.models_used)} NWP models, "
                f"{model.n_samples} samples, R²={model.r_squared:.3f}"
            )
            print(f"  Posterior: {mi['posterior_mean']:.1f} ± {mi['posterior_std']:.1f}°F")
            print(f"  Signals: {len(result['signals'])} total, {len(actionable)} actionable")
            print(f"  Orders: {len(orders)} dry-run")
            print(f"  Live tracker: {len(confirmed)} confirmed outcomes")
            print(f"  Risk: {'CLEAR' if can_trade else 'BLOCKED'}")

    finally:
        # Cleanup
        if os.path.exists(db_path):
            os.unlink(db_path)
        # WAL/SHM files
        for suffix in ("-wal", "-shm"):
            p = db_path + suffix
            if os.path.exists(p):
                os.unlink(p)


if __name__ == "__main__":
    test_e2e_pipeline()
