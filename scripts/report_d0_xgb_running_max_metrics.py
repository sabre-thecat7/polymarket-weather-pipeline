from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402
from v2 import config as v2cfg  # noqa: E402
from v2.observation_sources import normalize_observation_source  # noqa: E402

WORKING_STATUSES = frozenset({"new", "sent", "acked", "partial"})
TERMINAL_POSITION_STATUSES = frozenset({"closed", "resolved", "settled"})
OPEN_METEO_SOURCES = frozenset({"open_meteo", "open_meteo_proxy"})
FRESH_ALLOWED_SOURCES = frozenset({"wu_intraday", "iem_asos", "metar"})
DISALLOWED_SOURCE_REJECT_REASONS = frozenset(
    {
        "d0_xgb_observed_source_disallowed_nws",
        "d0_xgb_observed_source_disallowed_open_meteo",
        "d0_xgb_observed_source_disallowed",
        "d0_xgb_observed_source_unknown",
        "d0_xgb_observed_source_missing",
        "d0_xgb_open_meteo_live_block",
    }
)
STALE_SOURCE_REJECT_REASONS = frozenset(
    {
        v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_LEGACY_REJECT_REASON,
        v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
        v2cfg.V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON,
        v2cfg.V2_D0_XGB_SOURCE_STALE_REJECT_REASON,
    }
)


def _row_dict(row) -> dict[str, Any]:
    return dict(row) if isinstance(row, sqlite3.Row) else dict(row)


def _parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _now(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = _parse_ts(value)
    if parsed is None:
        raise ValueError(f"Invalid now timestamp: {value}")
    return parsed


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = -999) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _price_tier(price: Any) -> str:
    return v2cfg.d0_xgb_price_tier(price) or "unknown"


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _select_column(columns: set[str], column: str, default: str = "NULL") -> str:
    return column if column in columns else f"{default} AS {column}"


def _has_text(value: Any) -> bool:
    return bool(str(value or "").strip())


def _status(row: dict[str, Any]) -> str:
    return str(row.get("status") or "").lower()


def _reason(row: dict[str, Any]) -> str:
    return str(row.get("terminal_reason") or row.get("reject_reason") or "").lower()


def _reason_values(row: dict[str, Any]) -> set[str]:
    return {
        str(value).strip().lower()
        for value in (row.get("reject_reason"), row.get("terminal_reason"))
        if str(value or "").strip()
    }


def _accepted_by_policy(row: dict[str, Any]) -> bool:
    return _status(row) != "rejected"


def _is_open_meteo_source(row: dict[str, Any]) -> bool:
    return str(row.get("observed_max_source") or "").strip().lower() in OPEN_METEO_SOURCES


def _order_key(row: dict[str, Any], *, include_side: bool = True) -> tuple[str, ...]:
    parts = [
        str(row.get("city") or ""),
        str(row.get("market_date") or ""),
        str(row.get("bucket") or ""),
    ]
    if include_side:
        parts.append(str(row.get("side") or "").upper())
    parts.append(str(row.get("mode") or ""))
    return tuple(parts)


def _opposite_side(side: Any) -> str | None:
    value = str(side or "").upper()
    if value == "YES":
        return "NO"
    if value == "NO":
        return "YES"
    return None


def _edge_bucket(edge: Any) -> str:
    try:
        value = abs(float(edge))
    except (TypeError, ValueError):
        return "unknown"
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def _source_age_bucket(value: Any, source: str | None = None) -> str:
    try:
        age = float(value)
    except (TypeError, ValueError):
        return "unknown"
    if not age >= 0:
        return "invalid"
    if age <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"
    normalized_source = normalize_observation_source(source)
    live_age_limit = v2cfg.d0_xgb_live_source_age_limit_min(normalized_source)
    if normalized_source == "metar" and age <= live_age_limit:
        return "metar_15_20m_live"
    return "stale_gt_source_limit"


def _source_age_policy_bucket(row: dict[str, Any]) -> str:
    source = normalize_observation_source(row.get("observed_max_source"))
    try:
        age = float(row.get("observed_max_age_min"))
    except (TypeError, ValueError):
        return "unknown"
    if not age >= 0:
        return "invalid"
    if source not in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES:
        return "disallowed_source"
    if age <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"
    if source == "metar" and age <= v2cfg.V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN:
        return "metar_live_15_20m"
    if age <= 30.0:
        return "shadow_20_30m"
    return "stale_gt_30m"


def _shadow_30m_candidate(row: dict[str, Any]) -> bool:
    if _status(row) != "rejected":
        return False
    if not (_reason_values(row) & STALE_SOURCE_REJECT_REASONS):
        return False
    source = normalize_observation_source(row.get("observed_max_source"))
    if source not in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES:
        return False
    try:
        age = float(row.get("observed_max_age_min"))
    except (TypeError, ValueError):
        return False
    live_age_limit = v2cfg.d0_xgb_live_source_age_limit_min(source)
    return live_age_limit < age <= 30.0


def _pf_summary(rows: list[dict[str, Any]]) -> dict[str, float | int | None]:
    gross_profit = round(sum(max(0.0, _safe_float(row.get("realized_pnl"))) for row in rows), 2)
    gross_loss = round(
        abs(sum(min(0.0, _safe_float(row.get("realized_pnl"))) for row in rows)),
        2,
    )
    pf = None if gross_loss == 0.0 else round(gross_profit / gross_loss, 3)
    return {
        "count": len(rows),
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "pf": pf,
        "pnl": round(sum(_safe_float(row.get("realized_pnl")) for row in rows), 2),
    }


def _fetch_position_pnl(
    conn: sqlite3.Connection, order_ids: list[Any], mode: str
) -> dict[Any, float]:
    if not order_ids:
        return {}
    placeholders = ", ".join("?" for _ in order_ids)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(v2_positions)").fetchall()}
    if not columns or "order_id" not in columns:
        return {}
    pnl_expr = "realized_pnl" if "realized_pnl" in columns else "pnl" if "pnl" in columns else None
    if pnl_expr is None:
        return {}
    where = [f"order_id IN ({placeholders})"]
    params: list[Any] = list(order_ids)
    if "mode" in columns:
        where.append("mode = ?")
        params.append(mode)
    if "status" in columns:
        placeholders_status = ", ".join("?" for _ in TERMINAL_POSITION_STATUSES)
        where.append(f"LOWER(status) IN ({placeholders_status})")
        params.extend(sorted(TERMINAL_POSITION_STATUSES))
    rows = conn.execute(
        f"SELECT order_id, COALESCE(SUM({pnl_expr}), 0) AS pnl FROM v2_positions WHERE {' AND '.join(where)} GROUP BY order_id",
        params,
    ).fetchall()
    return {row["order_id"]: _safe_float(row["pnl"]) for row in rows}


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str = "live",
    hours: int = 24,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    cutoff = _now(now) - timedelta(hours=hours)
    order_columns = _columns(conn, "v2_orders")
    source_metadata_available = {
        "observed_max_source",
        "observed_max_age_min",
    }.issubset(order_columns)
    rows = []
    if "execution_algo" in order_columns:
        all_rows = [
            _row_dict(row)
            for row in conn.execute(
                """SELECT id, created_at, city, market_date, bucket, side, price, size_usd,
                          shares, edge, signal_source, status, mode, lead_hours,
                          execution_algo, {execution_stage}, {terminal_reason}, {reject_reason},
                          {observed_max_source}, {observed_max_age_min},
                          {parent_order_id}, {root_signal_id}, {model_variant},
                          {clob_order_id}, {order_hash}, {ghost_proof_count}, {ghost_last_proof_at}
                   FROM v2_orders
                   WHERE mode = ?
                     AND execution_algo = ?
                   ORDER BY created_at DESC""".format(
                    execution_stage=_select_column(order_columns, "execution_stage"),
                    terminal_reason=_select_column(order_columns, "terminal_reason"),
                    reject_reason=_select_column(order_columns, "reject_reason"),
                    observed_max_source=_select_column(order_columns, "observed_max_source"),
                    observed_max_age_min=_select_column(order_columns, "observed_max_age_min"),
                    parent_order_id=_select_column(order_columns, "parent_order_id"),
                    root_signal_id=_select_column(order_columns, "root_signal_id"),
                    model_variant=_select_column(order_columns, "model_variant"),
                    clob_order_id=_select_column(order_columns, "clob_order_id", "''"),
                    order_hash=_select_column(order_columns, "order_hash", "''"),
                    ghost_proof_count=_select_column(order_columns, "ghost_proof_count", "0"),
                    ghost_last_proof_at=_select_column(order_columns, "ghost_last_proof_at"),
                ),
                [mode, v2cfg.V2_D0_XGB_ALGO_NAME],
            ).fetchall()
        ]
    else:
        all_rows = []
    rows = [row for row in all_rows if (_parse_ts(row.get("created_at")) or cutoff) >= cutoff]
    row_ids = {row.get("id") for row in rows}
    active_hash_only_context_rows = [
        row
        for row in all_rows
        if row.get("id") not in row_ids
        and _status(row) in WORKING_STATUSES
        and _has_text(row.get("order_hash"))
        and not _has_text(row.get("clob_order_id"))
    ]

    order_ids = [row.get("id") for row in rows if row.get("id") is not None]
    pnl_by_order = _fetch_position_pnl(conn, order_ids, mode)
    for row in rows:
        row["realized_pnl"] = round(pnl_by_order.get(row.get("id"), 0.0), 2)

    side_counts = Counter(str(row.get("side") or "unknown").upper() for row in rows)
    status_counts = Counter(str(row.get("status") or "unknown").lower() for row in rows)
    tier_counts = Counter(_price_tier(row.get("price")) for row in rows)
    edge_counts = Counter(_edge_bucket(row.get("edge")) for row in rows)
    stage_counts = Counter(str(row.get("execution_stage") or "unknown") for row in rows)
    city_counts = Counter(str(row.get("city") or "unknown") for row in rows)
    model_variant_counts = Counter(str(row.get("model_variant") or "unknown") for row in rows)
    replacement_count = sum(1 for row in rows if row.get("parent_order_id") is not None)
    lineage_missing_count = sum(
        1
        for row in rows
        if str(row.get("execution_algo") or "") == v2cfg.V2_D0_XGB_ALGO_NAME
        and (row.get("root_signal_id") is None or not str(row.get("model_variant") or "").strip())
    )
    non_exact_d0_count = sum(1 for row in rows if _safe_int(row.get("lead_hours")) != 0)
    if source_metadata_available:
        source_counts = Counter(str(row.get("observed_max_source") or "unknown") for row in rows)
        source_quality_counts = Counter(
            v2cfg.d0_xgb_source_quality(
                row.get("observed_max_source"),
                row.get("observed_max_age_min"),
            )
            for row in rows
        )
    else:
        source_counts = Counter()
        source_quality_counts = Counter()
    terminal_counts = Counter(
        str(row.get("terminal_reason") or row.get("reject_reason") or "unknown") for row in rows
    )
    active_working_rows = [row for row in all_rows if _status(row) in WORKING_STATUSES]
    hash_only_working_rows = [
        row
        for row in active_working_rows
        if _status(row) in WORKING_STATUSES
        and _has_text(row.get("order_hash"))
        and not _has_text(row.get("clob_order_id"))
    ]
    active_hash_only_working_keys = {
        _order_key(row)
        for row in all_rows
        if _status(row) in WORKING_STATUSES
        and _has_text(row.get("order_hash"))
        and not _has_text(row.get("clob_order_id"))
    }
    db_clob_id_working_count = sum(
        1
        for row in active_working_rows
        if _status(row) in WORKING_STATUSES and _has_text(row.get("clob_order_id"))
    )
    sent_without_clob_id_count = sum(
        1
        for row in active_working_rows
        if _status(row) == "sent" and not _has_text(row.get("clob_order_id"))
    )
    ghost_blocked_duplicate_count = sum(
        1
        for row in rows
        if _status(row) == "rejected"
        and _reason(row) == "duplicate_order_exists"
        and _order_key(row) in active_hash_only_working_keys
    )
    ghost_blocked_opposing_count = 0
    for row in rows:
        if _status(row) != "rejected" or _reason(row) != "opposing_order_exists":
            continue
        opposite_side = _opposite_side(row.get("side"))
        if opposite_side is None:
            continue
        opposite_key = (
            str(row.get("city") or ""),
            str(row.get("market_date") or ""),
            str(row.get("bucket") or ""),
            opposite_side,
            str(row.get("mode") or ""),
        )
        if opposite_key in active_hash_only_working_keys:
            ghost_blocked_opposing_count += 1

    pnl_by_side: dict[str, float] = defaultdict(float)
    for row in rows:
        pnl_by_side[str(row.get("side") or "unknown").upper()] += _safe_float(
            row.get("realized_pnl")
        )

    gross_profit = sum(max(0.0, _safe_float(row.get("realized_pnl"))) for row in rows)
    gross_loss = abs(sum(min(0.0, _safe_float(row.get("realized_pnl"))) for row in rows))
    profit_factor = None if gross_loss == 0.0 else round(gross_profit / gross_loss, 3)
    source_ages = (
        sorted(
            _safe_float(row.get("observed_max_age_min"))
            for row in rows
            if row.get("observed_max_age_min") is not None
        )
        if source_metadata_available
        else []
    )
    source_age_p95 = None
    if source_ages:
        idx = min(len(source_ages) - 1, int((len(source_ages) - 1) * 0.95 + 0.999999))
        source_age_p95 = round(source_ages[idx], 1)

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = "|".join(
            [
                str(row.get("side") or "unknown").upper(),
                _edge_bucket(row.get("edge")),
                _price_tier(row.get("price")),
                str(row.get("observed_max_source") or "unknown"),
            ]
        )
        grouped[key].append(row)
    pf_by_side_edge_tier_source = {
        key: _pf_summary(group_rows) for key, group_rows in sorted(grouped.items())
    }
    reject_reason_counts = Counter(
        str(row.get("reject_reason") or row.get("terminal_reason") or "unknown")
        for row in rows
        if _status(row) == "rejected"
    )
    source_age_bucket_counts = Counter(
        _source_age_bucket(row.get("observed_max_age_min"), row.get("observed_max_source"))
        for row in rows
    )
    accepted_source_age_bucket_counts = Counter(
        _source_age_bucket(row.get("observed_max_age_min"), row.get("observed_max_source"))
        for row in rows
        if _accepted_by_policy(row)
    )
    source_age_policy_bucket_counts = Counter(_source_age_policy_bucket(row) for row in rows)
    accepted_source_age_policy_bucket_counts = Counter(
        _source_age_policy_bucket(row) for row in rows if _accepted_by_policy(row)
    )
    metar_15_20_live_policy_count = sum(
        1
        for row in rows
        if normalize_observation_source(row.get("observed_max_source")) == "metar"
        and _source_age_policy_bucket(row) == "metar_live_15_20m"
    )
    accepted_metar_15_20_live_policy_count = sum(
        1
        for row in rows
        if _accepted_by_policy(row)
        and normalize_observation_source(row.get("observed_max_source")) == "metar"
        and _source_age_policy_bucket(row) == "metar_live_15_20m"
    )
    fresh_allowed_source_accepted_count = sum(
        1
        for row in rows
        if _accepted_by_policy(row)
        and str(row.get("observed_max_source") or "").strip().lower() in FRESH_ALLOWED_SOURCES
        and _source_age_bucket(row.get("observed_max_age_min"), row.get("observed_max_source"))
        in {"fresh_le_15m", "metar_15_20m_live"}
    )
    disallowed_source_reject_count = sum(
        reject_reason_counts.get(reason, 0) for reason in DISALLOWED_SOURCE_REJECT_REASONS
    )
    stale_source_reject_count = sum(
        reject_reason_counts.get(reason, 0) for reason in STALE_SOURCE_REJECT_REASONS
    )
    shadow_30m_rows = [row for row in rows if _shadow_30m_candidate(row)]
    shadow_30m_candidate_by_source = Counter(
        normalize_observation_source(row.get("observed_max_source")) or "unknown"
        for row in shadow_30m_rows
    )
    accepted_open_meteo_count = sum(
        1 for row in rows if _accepted_by_policy(row) and _is_open_meteo_source(row)
    )
    accepted_edge_5_10_count = sum(
        1 for row in rows if _accepted_by_policy(row) and _edge_bucket(row.get("edge")) == "5-10%"
    )
    accepted_policy_violation_count = sum(
        1
        for row in rows
        if _accepted_by_policy(row)
        and (_is_open_meteo_source(row) or _edge_bucket(row.get("edge")) == "5-10%")
    )
    min_order_shares_floor = round(float(v2cfg.V2_D0_XGB_MIN_ORDER_SHARES), 3)
    accepted_below_min_share_count = sum(
        1
        for row in rows
        if _accepted_by_policy(row)
        and _safe_float(row.get("shares")) > 0
        and _safe_float(row.get("shares")) + 1e-9 < min_order_shares_floor
    )

    window_working_count = sum(status_counts.get(s, 0) for s in WORKING_STATUSES)
    working_count = len(active_working_rows)
    summary = {
        "mode": mode,
        "hours": hours,
        "order_count": len(rows),
        "filled_count": status_counts.get("filled", 0),
        "cancelled_count": status_counts.get("cancelled", 0) + status_counts.get("canceled", 0),
        "rejected_count": status_counts.get("rejected", 0),
        "working_count": working_count,
        "window_working_count": window_working_count,
        "active_working_count": working_count,
        "hash_only_working_count": len(hash_only_working_rows),
        "sent_without_clob_id_count": sent_without_clob_id_count,
        "confirmed_working_count": db_clob_id_working_count,
        "db_clob_id_working_count": db_clob_id_working_count,
        "confirmed_working_source": "db_clob_id_present_not_clob_verified",
        "ghost_blocked_duplicate_count": ghost_blocked_duplicate_count,
        "ghost_blocked_opposing_count": ghost_blocked_opposing_count,
        "ghost_rate": round(len(hash_only_working_rows) / working_count, 3) if working_count else 0,
        "confirmed_working_rate": round(db_clob_id_working_count / working_count, 3)
        if working_count
        else 0,
        "size_usd": round(sum(_safe_float(row.get("size_usd")) for row in rows), 2),
        "realized_pnl": round(sum(_safe_float(row.get("realized_pnl")) for row in rows), 2),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "profit_factor": profit_factor,
        "side_counts": dict(side_counts),
        "status_counts": dict(status_counts),
        "tier_counts": dict(tier_counts),
        "edge_bucket_counts": dict(edge_counts),
        "execution_stage_counts": dict(stage_counts),
        "city_counts": dict(city_counts),
        "replacement_count": replacement_count,
        "lineage_missing_count": lineage_missing_count,
        "non_exact_d0_count": non_exact_d0_count,
        "model_variant_counts": dict(model_variant_counts),
        "source_counts": dict(source_counts),
        "source_quality_counts": dict(source_quality_counts),
        "source_age_bucket_counts": dict(source_age_bucket_counts),
        "accepted_source_age_bucket_counts": dict(accepted_source_age_bucket_counts),
        "source_age_policy_bucket_counts": dict(source_age_policy_bucket_counts),
        "accepted_source_age_policy_bucket_counts": dict(accepted_source_age_policy_bucket_counts),
        "metar_15_20_live_policy_count": metar_15_20_live_policy_count,
        "accepted_metar_15_20_live_policy_count": accepted_metar_15_20_live_policy_count,
        "source_age_p95_min": source_age_p95,
        "stale_source_count": source_quality_counts.get("blocked", 0),
        "terminal_reason_counts": dict(terminal_counts),
        "reject_reason_counts": dict(reject_reason_counts),
        "fresh_allowed_source_accepted_count": fresh_allowed_source_accepted_count,
        "disallowed_source_reject_count": disallowed_source_reject_count,
        "stale_source_reject_count": stale_source_reject_count,
        "shadow_30m_candidate_count": len(shadow_30m_rows),
        "shadow_30m_candidate_by_source": dict(shadow_30m_candidate_by_source),
        "min_order_shares_floor": min_order_shares_floor,
        "below_min_shares_count": reject_reason_counts.get("below_min_shares", 0),
        "accepted_below_min_share_count": accepted_below_min_share_count,
        "open_meteo_block_count": reject_reason_counts.get(
            getattr(
                v2cfg,
                "V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON",
                "d0_xgb_open_meteo_live_block",
            ),
            0,
        ),
        "accepted_open_meteo_live_d0_xgb_count": accepted_open_meteo_count,
        "accepted_edge_5_10_live_d0_xgb_count": accepted_edge_5_10_count,
        "accepted_policy_violation_count": accepted_policy_violation_count,
        "pf_by_side_edge_tier_source": pf_by_side_edge_tier_source,
        "pnl_by_side": {side: round(pnl, 2) for side, pnl in pnl_by_side.items()},
    }
    return {
        "summary": summary,
        "orders": rows,
        "active_hash_only_orders": active_hash_only_context_rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report D0 XGB running-max metrics.")
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--output", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    conn = get_conn("trading")
    try:
        report = build_report_from_conn(conn, mode=args.mode, hours=args.hours)
    finally:
        conn.close()
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
