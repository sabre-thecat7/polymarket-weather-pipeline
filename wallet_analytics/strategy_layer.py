from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import Any

from wallet_analytics.patterns import (
    WalletPatternDecision,
    WalletPatternInput,
    bucket_shape,
    classify_wallet_pattern,
    price_band,
    source_quality,
)

UNKNOWN_STORE_UNAVAILABLE = "wallet_pattern_store_unavailable"


@dataclass(frozen=True)
class CandidateKey:
    city: str
    side: str
    bucket: str
    price: float | None
    edge: float | None
    lead_hours: int | float | None
    local_hour: int | None
    hours_to_peak: float | None
    observed_max_source: str | None
    observed_max_age_min: float | None


def lead_label(lead_hours: int | float | None) -> str:
    if lead_hours is None:
        return "unknown"
    try:
        value = float(lead_hours)
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(value):
        return "unknown"
    if value < 12:
        return "D-0"
    if value < 36:
        return "D-1"
    if value < 60:
        return "D-2"
    return "D-3+"


def ensure_wallet_strategy_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS wallet_pattern_results (
            city TEXT NOT NULL,
            side TEXT NOT NULL,
            lead_label TEXT NOT NULL,
            price_band TEXT NOT NULL,
            bucket_shape TEXT NOT NULL,
            source_quality TEXT NOT NULL,
            sample_count INTEGER NOT NULL,
            gross_profit REAL NOT NULL,
            gross_loss REAL NOT NULL,
            pnl REAL NOT NULL,
            avoid_count INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (
                city,
                side,
                lead_label,
                price_band,
                bucket_shape,
                source_quality
            )
        )
        """
    )
    conn.commit()


def wallet_pattern_store_status(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wallet_pattern_results'"
        ).fetchone()
    except sqlite3.Error:
        return "unavailable"
    if row is None:
        return "missing_table"
    try:
        count = conn.execute("SELECT COUNT(*) FROM wallet_pattern_results").fetchone()[0]
    except sqlite3.Error:
        return "unavailable"
    return "ready" if int(count or 0) > 0 else "empty"


def unavailable_decision(candidate: CandidateKey) -> WalletPatternDecision:
    decision = _classify_candidate(
        candidate,
        historical_count=0,
        historical_pf=None,
        historical_pnl=0.0,
        avoid_count=0,
    )
    return WalletPatternDecision(
        label=decision.label,
        reasons=(UNKNOWN_STORE_UNAVAILABLE, *decision.reasons),
        sample_count=decision.sample_count,
        historical_pf=decision.historical_pf,
        historical_pnl=decision.historical_pnl,
    )


class WalletStrategyStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def classify(self, candidate: CandidateKey) -> WalletPatternDecision:
        row = self.conn.execute(
            """
            SELECT sample_count, gross_profit, gross_loss, pnl, avoid_count
            FROM wallet_pattern_results
            WHERE LOWER(TRIM(city)) = LOWER(TRIM(?))
              AND UPPER(TRIM(side)) = ?
              AND lead_label = ?
              AND price_band = ?
              AND bucket_shape = ?
              AND source_quality = ?
            """,
            (
                candidate.city,
                _normalized_side(candidate.side),
                lead_label(candidate.lead_hours),
                price_band(candidate.price),
                bucket_shape(candidate.bucket),
                source_quality(
                    candidate.observed_max_source,
                    candidate.observed_max_age_min,
                ),
            ),
        ).fetchone()

        if row is None:
            return _classify_candidate(
                candidate,
                historical_count=0,
                historical_pf=None,
                historical_pnl=0.0,
                avoid_count=0,
            )

        gross_profit = float(_row_value(row, "gross_profit", 1) or 0.0)
        gross_loss = float(_row_value(row, "gross_loss", 2) or 0.0)
        historical_pf = gross_profit / gross_loss if gross_loss > 0 else None

        return _classify_candidate(
            candidate,
            historical_count=int(_row_value(row, "sample_count", 0) or 0),
            historical_pf=historical_pf,
            historical_pnl=float(_row_value(row, "pnl", 3) or 0.0),
            avoid_count=int(_row_value(row, "avoid_count", 4) or 0),
        )


def _normalized_side(side: str) -> str:
    return str(side).strip().upper()


def _row_value(row: Any, key: str, index: int) -> Any:
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        return row[index]


def _classify_candidate(
    candidate: CandidateKey,
    *,
    historical_count: int,
    historical_pf: float | None,
    historical_pnl: float,
    avoid_count: int,
) -> WalletPatternDecision:
    return classify_wallet_pattern(
        WalletPatternInput(
            side=_normalized_side(candidate.side),
            price=candidate.price,
            edge=candidate.edge,
            lead_hours=candidate.lead_hours,
            local_hour=candidate.local_hour,
            hours_to_peak=candidate.hours_to_peak,
            observed_max_source=candidate.observed_max_source,
            observed_max_age_min=candidate.observed_max_age_min,
            historical_count=historical_count,
            historical_pf=historical_pf,
            historical_pnl=historical_pnl,
            avoid_count=avoid_count,
        )
    )
