from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

RUN_COLUMNS = (
    "run_id",
    "run_ts",
    "mode",
    "strategy_version",
    "city_count",
    "candidate_count",
)

CANDIDATE_COLUMNS = (
    "run_id",
    "candidate_key",
    "replay_ts",
    "city",
    "market_date",
    "bucket",
    "side",
    "candidate_class",
    "strategy_variant",
    "observed_running_max",
    "observed_max_source",
    "observed_max_age_min",
    "remaining_cross_prob",
    "entry_price",
    "market_yield",
    "price_band",
    "source_confidence",
    "wallet_participation",
    "tail_loss_flag",
    "decision_label",
    "quote_fetch_ts",
    "paper_status",
    "paper_fill_price",
    "paper_fill_shares",
    "paper_notional",
    "paper_fill_reason",
)


def d0_shadow_tables_exist(conn: sqlite3.Connection) -> bool:
    rows = conn.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name IN ('d0_shadow_runs', 'd0_shadow_candidates')
        """
    ).fetchall()
    return {row["name"] if isinstance(row, sqlite3.Row) else row[0] for row in rows} == {
        "d0_shadow_runs",
        "d0_shadow_candidates",
    }


def ensure_d0_shadow_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS d0_shadow_runs (
            run_id TEXT PRIMARY KEY,
            run_ts TEXT NOT NULL,
            mode TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            city_count INTEGER NOT NULL,
            candidate_count INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS d0_shadow_candidates (
            id INTEGER PRIMARY KEY,
            run_id TEXT NOT NULL,
            candidate_key TEXT NOT NULL UNIQUE,
            replay_ts TEXT NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            candidate_class TEXT NOT NULL,
            strategy_variant TEXT NOT NULL,
            observed_running_max REAL NOT NULL,
            observed_max_source TEXT NOT NULL,
            observed_max_age_min REAL NOT NULL,
            remaining_cross_prob REAL NOT NULL,
            entry_price REAL NOT NULL,
            market_yield REAL NOT NULL,
            price_band TEXT NOT NULL,
            source_confidence TEXT NOT NULL,
            wallet_participation TEXT NOT NULL,
            tail_loss_flag INTEGER NOT NULL,
            decision_label TEXT NOT NULL,
            quote_fetch_ts TEXT NOT NULL,
            paper_status TEXT NOT NULL,
            paper_fill_price REAL,
            paper_fill_shares REAL,
            paper_notional REAL,
            paper_fill_reason TEXT,
            settled_status TEXT NOT NULL DEFAULT 'unresolved',
            final_wu_max REAL,
            settled_win INTEGER,
            gross_profit REAL,
            gross_loss REAL,
            net_pnl REAL,
            settled_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (run_id) REFERENCES d0_shadow_runs(run_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_d0_shadow_candidates_replay
        ON d0_shadow_candidates(replay_ts)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_d0_shadow_candidates_city_date
        ON d0_shadow_candidates(city, market_date)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_d0_shadow_candidates_settled
        ON d0_shadow_candidates(settled_status, market_date)
        """
    )
    conn.commit()


def record_d0_shadow_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    run_ts: str,
    mode: str,
    strategy_version: str,
    city_count: int,
    candidate_count: int,
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO d0_shadow_runs (
            run_id, run_ts, mode, strategy_version, city_count, candidate_count
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [run_id, run_ts, mode, strategy_version, city_count, candidate_count],
    )
    conn.commit()


def _candidate_values(run_id: str, candidate: Mapping[str, Any]) -> list[Any]:
    values = []
    for column in CANDIDATE_COLUMNS:
        if column == "run_id":
            values.append(run_id)
        elif column == "tail_loss_flag":
            values.append(1 if candidate[column] else 0)
        else:
            values.append(candidate[column])
    return values


def upsert_d0_shadow_candidates(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    candidates: Sequence[Mapping[str, Any]],
) -> int:
    if not candidates:
        return 0
    placeholders = ", ".join("?" for _ in CANDIDATE_COLUMNS)
    inserted = 0
    for candidate in candidates:
        before = conn.total_changes
        conn.execute(
            f"""
            INSERT OR IGNORE INTO d0_shadow_candidates (
                {", ".join(CANDIDATE_COLUMNS)}
            )
            VALUES ({placeholders})
            """,
            _candidate_values(run_id, candidate),
        )
        if conn.total_changes > before:
            inserted += 1
    conn.commit()
    return inserted


def settle_d0_shadow_candidate(
    conn: sqlite3.Connection,
    *,
    candidate_key: str,
    final_wu_max: float,
    settled_win: bool,
    gross_profit: float,
    gross_loss: float,
    net_pnl: float,
    settled_at: str,
) -> int:
    cursor = conn.execute(
        """
        UPDATE d0_shadow_candidates
        SET settled_status = 'settled',
            final_wu_max = ?,
            settled_win = ?,
            gross_profit = ?,
            gross_loss = ?,
            net_pnl = ?,
            settled_at = ?
        WHERE candidate_key = ?
          AND settled_status = 'unresolved'
        """,
        [
            final_wu_max,
            1 if settled_win else 0,
            gross_profit,
            gross_loss,
            net_pnl,
            settled_at,
            candidate_key,
        ],
    )
    conn.commit()
    return cursor.rowcount


def load_recent_d0_shadow_candidates(
    conn: sqlite3.Connection,
    *,
    limit: int = 50,
    hours: int | None = None,
) -> list[dict[str, Any]]:
    params: list[Any] = []
    where_clause = ""
    if hours is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        where_clause = "WHERE c.replay_ts >= ?"
        params.append(cutoff.isoformat())
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT c.*, r.mode, r.strategy_version
        FROM d0_shadow_candidates c
        JOIN d0_shadow_runs r ON r.run_id = c.run_id
        {where_clause}
        ORDER BY c.replay_ts DESC, c.id DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def _parse_utc(value: str) -> datetime:
    normalized = str(value).strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, int(len(ordered) * 0.95 + 0.999999) - 1)
    return round(ordered[index], 1)


def _counts_by(payload: list[dict[str, Any]], field: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in payload:
        key = str(row.get(field) or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def compute_d0_shadow_summary(conn: sqlite3.Connection, *, hours: int = 24) -> dict[str, Any]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = conn.execute(
        """
        SELECT *
        FROM d0_shadow_candidates
        WHERE replay_ts >= ?
        """,
        [cutoff.isoformat()],
    ).fetchall()
    payload = [dict(row) for row in rows]
    source_ages = [float(row["observed_max_age_min"]) for row in payload]
    cities = {str(row["city"]) for row in payload}
    paper_filled = [row for row in payload if row["paper_status"] == "paper_filled"]
    no_fill = [row for row in payload if row["paper_status"] != "paper_filled"]
    fill_rate = round(len(paper_filled) / len(payload), 4) if payload else 0.0
    stale = [row for row in payload if float(row["observed_max_age_min"]) > 75.0]
    settled = [row for row in payload if row["settled_status"] == "settled"]
    gross_profit = sum(float(row["gross_profit"] or 0.0) for row in settled)
    gross_loss = sum(float(row["gross_loss"] or 0.0) for row in settled)
    net_pnl = sum(float(row["net_pnl"] or 0.0) for row in settled)
    pf = None if gross_loss == 0 else round(gross_profit / abs(gross_loss), 4)

    return {
        "hours": hours,
        "candidate_count": len(payload),
        "paper_filled_count": len(paper_filled),
        "no_fill_count": len(no_fill),
        "paper_fill_rate": fill_rate,
        "status_counts": _counts_by(payload, "paper_status"),
        "reason_counts": _counts_by(payload, "paper_fill_reason"),
        "no_fill_reason_counts": _counts_by(no_fill, "paper_fill_reason"),
        "city_counts": _counts_by(payload, "city"),
        "stale_source_count": len(stale),
        "source_age_p95_min": _p95(source_ages),
        "city_count": len(cities),
        "settled_count": len(settled),
        "gross_profit": round(gross_profit, 4),
        "gross_loss": round(gross_loss, 4),
        "net_pnl": round(net_pnl, 4),
        "pf": pf,
    }


def compute_d0_shadow_settled_performance(
    conn: sqlite3.Connection,
    *,
    min_candidates: int = 20,
    active_market_days: int = 10,
) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT *
        FROM d0_shadow_candidates
        WHERE settled_status = 'settled'
        ORDER BY market_date DESC, COALESCE(settled_at, replay_ts) DESC, id DESC
        """
    ).fetchall()
    selected: list[dict[str, Any]] = []
    market_dates: set[str] = set()
    for row in rows:
        payload = dict(row)
        selected.append(payload)
        market_dates.add(str(payload["market_date"]))
        if len(selected) >= min_candidates and len(market_dates) >= active_market_days:
            break

    gross_profit = sum(float(row["gross_profit"] or 0.0) for row in selected)
    gross_loss = sum(float(row["gross_loss"] or 0.0) for row in selected)
    net_pnl = sum(float(row["net_pnl"] or 0.0) for row in selected)
    pf = None if gross_loss == 0 else round(gross_profit / abs(gross_loss), 4)

    return {
        "window": "latest_20_candidates_or_10_active_market_days",
        "min_candidates": min_candidates,
        "required_active_market_days": active_market_days,
        "settled_count": len(selected),
        "active_market_day_count": len(market_dates),
        "sample_complete": (
            len(selected) >= min_candidates and len(market_dates) >= active_market_days
        ),
        "gross_profit": round(gross_profit, 4),
        "gross_loss": round(gross_loss, 4),
        "net_pnl": round(net_pnl, 4),
        "pf": pf,
    }
