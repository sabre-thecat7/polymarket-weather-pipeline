"""
Migration: Add calibration_state table for per-city Bayesian model state.

This table stores the fitted model parameters (regression coefficients, δ,
residual stds, rolling bias) so each city can load its own calibration
without re-fitting from scratch.

Distinct from model_calibration (time-series log of per-model bias/MAE).
"""

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from models.bayesian_temp import BayesianTempModel


def migrate(db_path: str = None):
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS calibration_state (
            city              TEXT PRIMARY KEY,
            tier              INTEGER NOT NULL DEFAULT 1,
            n_samples         INTEGER NOT NULL DEFAULT 0,
            models_used       TEXT,     -- JSON list of model IDs
            intercept         REAL,
            regression_coefs  TEXT,     -- JSON: {"beta": {...}, "gamma": {...}}
            residual_std      REAL,
            residual_std_by_lead TEXT,  -- JSON: {"0": 1.5, "24": 2.1, ...}
            delta             REAL DEFAULT 0.15,
            delta_n           INTEGER DEFAULT 0,
            delta_calibrated  INTEGER DEFAULT 0,
            mean_spread       REAL DEFAULT 5.0,
            rolling_bias      TEXT,     -- JSON: {"0": 0.1, "24": -0.3, ...}
            rolling_n         TEXT,     -- JSON: {"0": 8, "24": 7, ...}
            bias_direction    TEXT DEFAULT 'unknown',
            last_updated      TEXT,
            trade_enabled     INTEGER DEFAULT 1
        )
    """)
    conn.commit()
    print("Created calibration_state table.")

    # Seed NYC from current fitted model
    _seed_nyc(conn)

    conn.close()
    print("Migration complete.")


def _seed_nyc(conn: sqlite3.Connection):
    """Fit the current NYC model and store its state as the initial row."""
    try:
        model = BayesianTempModel()
        model.fit()
    except Exception as e:
        print(f"Could not fit NYC model for seeding: {e}")
        return

    from datetime import datetime

    coefs = json.dumps({"beta": model.beta, "gamma": model.gamma})
    std_by_lead = json.dumps({str(k): v for k, v in model.residual_std_by_lead.items()})
    rolling_bias = json.dumps({str(k): v for k, v in model.rolling_bias.items()})
    rolling_n = json.dumps({str(k): v for k, v in model.rolling_n.items()})

    conn.execute(
        """
        INSERT OR REPLACE INTO calibration_state
        (city, tier, n_samples, models_used, intercept, regression_coefs,
         residual_std, residual_std_by_lead, delta, delta_n, delta_calibrated,
         mean_spread, rolling_bias, rolling_n, bias_direction, last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """,
        [
            "NYC",
            2,  # Stage 2 (has ensemble spread calibration)
            model.n_samples,
            json.dumps(model.models_used),
            model.intercept,
            coefs,
            model.residual_std,
            std_by_lead,
            model.delta,
            model.ensemble_cal_samples,
            1 if model.delta_calibrated else 0,
            model.mean_spread,
            rolling_bias,
            rolling_n,
            "warm",
            datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        ],
    )
    conn.commit()
    print(
        f"Seeded NYC: {model.n_samples} samples, δ={model.delta:.4f}, "
        f"tier=2, models={model.models_used}"
    )


if __name__ == "__main__":
    migrate()
