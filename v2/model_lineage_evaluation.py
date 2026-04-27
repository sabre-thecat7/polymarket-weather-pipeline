"""Same-key evaluation recording for the model lineage registry."""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from trading.dry_pnl import _bucket_contains_temp
from v2.model_lineage import (
    MARKET_KEY_HIGHEST_TEMPERATURE,
    canonical_json,
    ensure_model_lineage_schema,
    stable_json_hash,
    upsert_evaluation_run,
    upsert_evaluation_slice,
)
from v2.model_lineage_baseline import MODEL_FAMILY_OLS_RIDGE, OLS_RIDGE_BASELINE_VERSION
from v2.model_lineage_markets import highest_temperature_market_spec

log = logging.getLogger(__name__)

OLS_SIGNAL_SOURCE = "ols"
EVALUATION_KIND_OLS_BASELINE = "ols_baseline_signal_simulation"

_US_CITIES = {
    "NYC",
    "Chicago",
    "Dallas",
    "Miami",
    "Atlanta",
    "Seattle",
    "Austin",
    "Denver",
    "Houston",
    "Los Angeles",
    "San Francisco",
}

_BBO_SPREADS = {
    ("YES", "lotto"): 0.020,
    ("YES", "core"): 0.078,
    ("YES", "expensive"): 0.081,
    ("NO", "lotto"): 0.030,
    ("NO", "core"): 0.089,
    ("NO", "expensive"): 0.060,
}


@dataclass(frozen=True)
class EvaluationSlicePlan:
    """A computed evaluation slice ready to be written or reported."""

    model_version_id: str
    entity_key: str
    lead_hours: int
    side: str
    tier: str
    signal_source: str
    n_keys: int
    n_predictions: int
    coverage: float
    brier: float
    pnl: float
    profit_factor: float | None
    win_rate: float
    segment: dict[str, Any]
    metrics: dict[str, Any]


@dataclass(frozen=True)
class EvaluationRecordResult:
    """Outcome for a same-key evaluation recording run."""

    dry_run: bool
    evaluation_run_id: str
    total_signal_rows: int
    deduped_signal_keys: int
    scored_signal_keys: int
    missing_actual_keys: int
    missing_model_version_keys: int
    planned_slice_count: int
    registered_slice_count: int
    score_start_date: str | None
    score_end_date: str | None


def record_ols_baseline_signal_evaluation(
    trading_conn: sqlite3.Connection,
    weather_conn: sqlite3.Connection,
    *,
    min_market_date: str,
    max_market_date: str | None = None,
    allowed_lead_hours: Iterable[int] | None = None,
    dry_run: bool = True,
    evaluation_run_id: str | None = None,
    notes: str | None = None,
) -> EvaluationRecordResult:
    """Record current OLS baseline signal simulation metrics as evaluation slices."""
    lead_filter = set(allowed_lead_hours) if allowed_lead_hours is not None else None
    raw_rows = _fetch_signal_rows(
        trading_conn,
        min_market_date=min_market_date,
        max_market_date=max_market_date,
        signal_source=OLS_SIGNAL_SOURCE,
        allowed_lead_hours=lead_filter,
    )
    deduped_rows = _dedupe_signal_rows(raw_rows)
    actuals = _load_actuals(weather_conn, deduped_rows, min_market_date, max_market_date)
    model_versions = _load_model_versions(trading_conn)

    scored_rows: list[dict[str, Any]] = []
    missing_actual_keys = 0
    missing_model_version_keys = 0
    for row in deduped_rows:
        actual = actuals.get((row["city"], row["market_date"]))
        if actual is None:
            missing_actual_keys += 1
            continue
        model_version_id = model_versions.get(row["city"])
        if model_version_id is None:
            missing_model_version_keys += 1
            continue
        scored_rows.append(_score_signal_row(row, actual, model_version_id))

    slices = _build_slices(scored_rows)
    score_start_date = min((row["market_date"] for row in scored_rows), default=None)
    score_end_date = max((row["market_date"] for row in scored_rows), default=None)
    run_id = evaluation_run_id or _evaluation_run_id(
        min_market_date=min_market_date,
        max_market_date=score_end_date,
        scored_rows=scored_rows,
    )

    registered_slice_count = 0
    if not dry_run:
        ensure_model_lineage_schema(trading_conn)
        same_key_policy = _same_key_policy(
            min_market_date=min_market_date,
            max_market_date=max_market_date,
            allowed_lead_hours=sorted(lead_filter) if lead_filter is not None else None,
        )
        upsert_evaluation_run(
            trading_conn,
            evaluation_run_id=run_id,
            market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
            score_start_date=score_start_date,
            score_end_date=score_end_date,
            resolution_source="Weather Underground",
            same_key_policy_json=canonical_json(same_key_policy),
            notes=notes,
        )
        for slice_plan in slices:
            upsert_evaluation_slice(
                trading_conn,
                evaluation_run_id=run_id,
                model_version_id=slice_plan.model_version_id,
                market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
                model_family=MODEL_FAMILY_OLS_RIDGE,
                entity_key=slice_plan.entity_key,
                lead_hours=slice_plan.lead_hours,
                side=slice_plan.side,
                tier=slice_plan.tier,
                signal_source=slice_plan.signal_source,
                segment_json=canonical_json(slice_plan.segment),
                n_keys=slice_plan.n_keys,
                n_predictions=slice_plan.n_predictions,
                coverage=slice_plan.coverage,
                brier=slice_plan.brier,
                pnl=slice_plan.pnl,
                profit_factor=slice_plan.profit_factor,
                win_rate=slice_plan.win_rate,
                metrics_json=canonical_json(slice_plan.metrics),
            )
            registered_slice_count += 1

    if missing_actual_keys:
        log.warning(
            "OLS baseline evaluation skipped %d signal keys with no WU actual",
            missing_actual_keys,
        )
    if missing_model_version_keys:
        log.warning(
            "OLS baseline evaluation skipped %d signal keys with no lineage model version",
            missing_model_version_keys,
        )

    return EvaluationRecordResult(
        dry_run=dry_run,
        evaluation_run_id=run_id,
        total_signal_rows=len(raw_rows),
        deduped_signal_keys=len(deduped_rows),
        scored_signal_keys=len(scored_rows),
        missing_actual_keys=missing_actual_keys,
        missing_model_version_keys=missing_model_version_keys,
        planned_slice_count=len(slices) if dry_run else 0,
        registered_slice_count=registered_slice_count,
        score_start_date=score_start_date,
        score_end_date=score_end_date,
    )


def _fetch_signal_rows(
    conn: sqlite3.Connection,
    *,
    min_market_date: str,
    max_market_date: str | None,
    signal_source: str,
    allowed_lead_hours: set[int] | None,
) -> list[dict[str, Any]]:
    clauses = ["signal_source = ?", "market_date >= ?"]
    params: list[Any] = [signal_source, min_market_date]
    if max_market_date is not None:
        clauses.append("market_date <= ?")
        params.append(max_market_date)
    if allowed_lead_hours is not None:
        if not allowed_lead_hours:
            return []
        clauses.append(
            "COALESCE(lead_hours, 24) IN ({})".format(", ".join("?" for _ in allowed_lead_hours))
        )
        params.extend(sorted(allowed_lead_hours))
    cursor = conn.execute(
        f"""
        SELECT city, market_date, bucket, side, edge, mkt_prob, our_prob,
               COALESCE(lead_hours, 24) AS lead_hours, signal_source, ts
        FROM v2_signals
        WHERE {" AND ".join(clauses)}
        ORDER BY ts DESC
        """,
        params,
    )
    columns = [description[0] for description in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _dedupe_signal_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    seen = set()
    deduped = []
    for row in rows:
        key = _same_key(row)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(dict(row))
    return deduped


def _same_key(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        row["city"],
        row["market_date"],
        row["bucket"],
        row["side"],
        int(row["lead_hours"]),
        row["signal_source"],
    )


def _load_actuals(
    conn: sqlite3.Connection,
    rows: Iterable[Mapping[str, Any]],
    min_market_date: str,
    max_market_date: str | None,
) -> dict[tuple[str, str], float]:
    cities = sorted({str(row["city"]) for row in rows})
    if not cities:
        return {}
    city_clause = ", ".join("?" for _ in cities)
    clauses = [f"city IN ({city_clause})", "date >= ?"]
    params: list[Any] = [*cities, min_market_date]
    if max_market_date is not None:
        clauses.append("date <= ?")
        params.append(max_market_date)
    actuals = {}
    for city, date, max_temp in conn.execute(
        f"SELECT city, date, max_temp FROM wu_daily WHERE {' AND '.join(clauses)}",
        params,
    ).fetchall():
        actuals[(city, date)] = float(max_temp)
    return actuals


def _load_model_versions(conn: sqlite3.Connection) -> dict[str, str]:
    table_exists = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'model_versions'"
    ).fetchone()[0]
    if not table_exists:
        return {}
    rows = conn.execute(
        """
        SELECT entity_key, model_version_id
        FROM model_versions
        WHERE market_key = ? AND model_family = ? AND publish_status = 'published'
          AND model_version_id LIKE ?
        """,
        [
            MARKET_KEY_HIGHEST_TEMPERATURE,
            MODEL_FAMILY_OLS_RIDGE,
            f"%.{OLS_RIDGE_BASELINE_VERSION}",
        ],
    ).fetchall()
    return {str(entity_key): str(model_version_id) for entity_key, model_version_id in rows}


def _score_signal_row(
    row: Mapping[str, Any], actual: float, model_version_id: str
) -> dict[str, Any]:
    bucket_hit = bool(_bucket_contains_temp(str(row["bucket"]), actual))
    side = str(row["side"])
    won = bucket_hit if side == "YES" else not bucket_hit
    market_probability = float(row["mkt_prob"] or 0.0)
    side_mid = market_probability if side == "YES" else 1.0 - market_probability
    tier = _price_tier(side_mid)
    ask = side_mid + _BBO_SPREADS.get((side, tier), 0.06) / 2
    pnl = (1.0 - ask) if won else -ask
    model_probability = float(row["our_prob"] or 0.0)
    return {
        **dict(row),
        "actual": actual,
        "bucket_hit": bucket_hit,
        "bucket_outcome": 1.0 if bucket_hit else 0.0,
        "won": won,
        "ask": ask,
        "tier": tier,
        "pnl": pnl,
        "brier_component": (model_probability - (1.0 if bucket_hit else 0.0)) ** 2,
        "model_version_id": model_version_id,
        "region": "US" if row["city"] in _US_CITIES else "INTL",
    }


def _price_tier(price: float) -> str:
    if price < 0.10:
        return "lotto"
    if price < 0.50:
        return "core"
    return "expensive"


def _build_slices(rows: Iterable[Mapping[str, Any]]) -> list[EvaluationSlicePlan]:
    groups: dict[tuple[Any, ...], list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[
            (
                row["model_version_id"],
                row["city"],
                int(row["lead_hours"]),
                row["side"],
                row["tier"],
                row["signal_source"],
            )
        ].append(row)

    slices = []
    for key in sorted(groups, key=lambda item: (item[1], item[2], item[3], item[4], item[5])):
        model_version_id, city, lead_hours, side, tier, signal_source = key
        group = groups[key]
        pnls = [float(row["pnl"]) for row in group]
        wins = sum(1 for row in group if row["won"])
        gross_profit = sum(pnl for pnl in pnls if pnl > 0)
        gross_loss = sum(abs(pnl) for pnl in pnls if pnl < 0)
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else None
        segment = {
            "evaluation_kind": EVALUATION_KIND_OLS_BASELINE,
            "market_key": MARKET_KEY_HIGHEST_TEMPERATURE,
            "model_family": MODEL_FAMILY_OLS_RIDGE,
            "entity_key": city,
            "lead_hours": lead_hours,
            "side": side,
            "tier": tier,
            "signal_source": signal_source,
            "score_type": "signal_simulation_bbo_adjusted",
        }
        metrics = {
            "n_keys": len(group),
            "n_predictions": len(group),
            "date_count": len({row["market_date"] for row in group}),
            "win_count": wins,
            "loss_count": len(group) - wins,
            "gross_profit": gross_profit,
            "gross_loss": gross_loss,
            "mean_model_probability": sum(float(row["our_prob"] or 0.0) for row in group)
            / len(group),
            "mean_market_probability": sum(float(row["mkt_prob"] or 0.0) for row in group)
            / len(group),
            "mean_entry_ask": sum(float(row["ask"]) for row in group) / len(group),
            "region": group[0]["region"],
        }
        slices.append(
            EvaluationSlicePlan(
                model_version_id=str(model_version_id),
                entity_key=str(city),
                lead_hours=int(lead_hours),
                side=str(side),
                tier=str(tier),
                signal_source=str(signal_source),
                n_keys=len(group),
                n_predictions=len(group),
                coverage=1.0,
                brier=sum(float(row["brier_component"]) for row in group) / len(group),
                pnl=sum(pnls),
                profit_factor=profit_factor,
                win_rate=wins / len(group),
                segment=segment,
                metrics=metrics,
            )
        )
    return slices


def _same_key_policy(
    *,
    min_market_date: str,
    max_market_date: str | None,
    allowed_lead_hours: list[int] | None,
) -> dict[str, Any]:
    market_spec = highest_temperature_market_spec()
    return {
        **market_spec["same_key_policy"],
        "evaluation_kind": EVALUATION_KIND_OLS_BASELINE,
        "score_window": {
            "min_market_date": min_market_date,
            "max_market_date": max_market_date,
        },
        "allowed_lead_hours": allowed_lead_hours,
        "dedupe_policy": "latest_signal_per_city_date_bucket_side_lead_source",
        "score_type": "signal_simulation_bbo_adjusted",
    }


def _evaluation_run_id(
    *,
    min_market_date: str,
    max_market_date: str | None,
    scored_rows: list[Mapping[str, Any]],
) -> str:
    signature = [
        {
            "key": list(_same_key(row)),
            "actual": row["actual"],
            "our_prob": row["our_prob"],
            "mkt_prob": row["mkt_prob"],
            "pnl": row["pnl"],
        }
        for row in sorted(scored_rows, key=_same_key)
    ]
    signature_hash = stable_json_hash(signature)[:12]
    end = max_market_date or "open"
    return f"ols_baseline_signal_eval.{min_market_date}.{end}.{signature_hash}"
