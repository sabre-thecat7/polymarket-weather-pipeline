"""Prediction-time lineage lookup helpers for signal persistence."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from v2.model_lineage import MARKET_KEY_HIGHEST_TEMPERATURE
from v2.model_lineage_baseline import MODEL_FAMILY_OLS_RIDGE

log = logging.getLogger(__name__)

SIGNAL_LINEAGE_COLUMNS = (
    "ALTER TABLE v2_signals ADD COLUMN model_version_id TEXT",
    "ALTER TABLE v2_signals ADD COLUMN calibration_version_id TEXT",
    "ALTER TABLE v2_signals ADD COLUMN lineage_lookup_status TEXT",
)


@dataclass(frozen=True)
class PredictionLineage:
    """Resolved model/calibration identifiers for a signal row."""

    model_version_id: str | None
    calibration_version_id: str | None
    status: str


def ensure_signal_lineage_columns(conn: sqlite3.Connection) -> None:
    """Add nullable lineage columns to v2_signals if needed."""
    for statement in SIGNAL_LINEAGE_COLUMNS:
        try:
            conn.execute(statement)
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


def lookup_prediction_lineage(
    conn: sqlite3.Connection,
    *,
    city: str,
    signal_source: str | None,
    variant: str | None = None,
) -> PredictionLineage:
    """Resolve lineage identifiers for the current signal source if available."""
    source = signal_source or "ols"
    if source != "ols":
        return PredictionLineage(None, None, f"unsupported_signal_source:{source}")
    if not _tables_exist(conn, "model_versions", "model_calibration_versions"):
        return PredictionLineage(None, None, "missing_lineage_tables")

    row = conn.execute(
        """
        SELECT model_version_id
        FROM model_versions
        WHERE market_key = ?
          AND model_family = ?
          AND entity_key = ?
          AND publish_status = 'published'
          AND serving_table = 'calibration_state'
        ORDER BY created_at DESC, model_version_id DESC
        LIMIT 1
        """,
        [MARKET_KEY_HIGHEST_TEMPERATURE, MODEL_FAMILY_OLS_RIDGE, city],
    ).fetchone()
    if row is None:
        log.warning(
            "Prediction lineage missing OLS model version for %s variant=%s",
            city,
            variant,
        )
        return PredictionLineage(None, None, "missing_model_version")

    model_version_id = str(row[0])
    calibration_row = conn.execute(
        """
        SELECT calibration_version_id
        FROM model_calibration_versions
        WHERE model_version_id = ? AND status = 'active'
        ORDER BY created_at DESC, calibration_version_id DESC
        LIMIT 1
        """,
        [model_version_id],
    ).fetchone()
    if calibration_row is None:
        log.warning(
            "Prediction lineage missing calibration version for %s model_version_id=%s",
            city,
            model_version_id,
        )
        return PredictionLineage(model_version_id, None, "missing_calibration_version")

    return PredictionLineage(model_version_id, str(calibration_row[0]), "resolved")


def _tables_exist(conn: sqlite3.Connection, *table_names: str) -> bool:
    placeholders = ", ".join("?" for _ in table_names)
    row = conn.execute(
        f"SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name IN ({placeholders})",
        list(table_names),
    ).fetchone()
    return bool(row and int(row[0]) == len(table_names))
