# D0 XGB Concentration Benchmark Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a reusable read-only D0 XGB concentration report that shows city/side risk, open MTM, PF, and analysis-only guard benchmarks before any live routing change.

**Architecture:** Add a focused analytics script that reads `v2_positions` and `v2_orders` from the trading DB and latest `market_snapshots` from the market DB. The script computes realized PF, MTM-adjusted PF, city/side concentration, and counterfactual skip/keep benchmarks for candidate concentration rules. Register it in recurring analytics and documentation; do not change OMS, sizing, or live routing.

**Tech Stack:** Python, SQLite, existing `db_router.get_conn`, existing `v2.config.V2_D0_XGB_ALGO_NAME`, pytest, recurring analytics registry.

---

## Scope

This plan is analysis-only.

It must answer:

- Are D0 XGB losses coming from concentrated city/side exposure?
- Which city/side/date clusters are carrying open MTM drawdown?
- Would simple concentration rules have improved current live PF or missed winners?
- Are NO clusters uniquely worse than YES clusters?

It must not:

- change live order routing;
- change OMS policy;
- change sizing;
- cancel or place orders;
- mutate trading tables.

## File Map

- Create `scripts/report_d0_xgb_concentration.py`
  - Read-only report builder and CLI.
  - Exposes `build_report_from_conns(trading_conn, market_conn, ...)` for tests.
  - Emits JSON by default and Markdown when `--format md` is passed.
- Create `tests/test_d0_xgb_concentration_report.py`
  - In-memory trading/market DB tests for realized PF, open MTM, city/side grouping, and guard benchmarks.
- Modify `scripts/recurring_analytics.py`
  - Register `d0_xgb_concentration_24h` as a daily report.
- Modify `docs/RECURRING_ANALYTICS.md`
  - Add frequency, command, output path, and action threshold.
- Modify `docs/OPS_COMMANDS.md`
  - Add the command under `/edge-analysis` and note that it is analysis-only.
- Modify `docs/superpowers/plans/2026-05-20-recurring-analytics-consolidation.md`
  - Add the new D0 XGB concentration benchmark to the existing recurring analytics consolidation plan so future workers see it as part of the canonical recurring suite.

---

## Task 1: Add Tests For Position Loading And Open MTM

**Files:**
- Create: `tests/test_d0_xgb_concentration_report.py`
- Later create: `scripts/report_d0_xgb_concentration.py`

- [ ] **Step 1: Write the failing test file**

Create `tests/test_d0_xgb_concentration_report.py`:

```python
import sqlite3

from scripts.report_d0_xgb_concentration import build_report_from_conns
from v2 import config as v2cfg


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _setup_trading(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            execution_algo TEXT,
            condition_id TEXT,
            clob_token_id TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            order_action TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            status TEXT,
            pnl REAL,
            created_at TEXT,
            mode TEXT,
            clob_token_id TEXT
        );
        """
    )


def _setup_market(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE market_snapshots (
            id INTEGER PRIMARY KEY,
            fetch_ts TEXT,
            condition_id TEXT,
            clob_token_yes TEXT,
            clob_token_no TEXT,
            yes_price REAL
        );
        """
    )


def _insert_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    city: str,
    side: str,
    bucket: str,
    price: float,
    shares: float,
    created_at: str,
    condition_id: str,
    token_id: str,
    edge: float = -0.16,
    market_date: str = "2026-05-22",
) -> None:
    conn.execute(
        """
        INSERT INTO v2_orders (
            id, created_at, city, market_date, bucket, side, price, size_usd,
            shares, edge, signal_source, status, mode, lead_hours, execution_algo,
            condition_id, clob_token_id, observed_max_source, observed_max_age_min,
            order_action
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'xgb', 'filled', 'live', 0, ?, ?, ?, 'metar', 10, 'BUY')
        """,
        (
            order_id,
            created_at,
            city,
            market_date,
            bucket,
            side,
            price,
            round(price * shares, 2),
            shares,
            edge,
            v2cfg.V2_D0_XGB_ALGO_NAME,
            condition_id,
            token_id,
        ),
    )


def _insert_position(
    conn: sqlite3.Connection,
    *,
    position_id: int,
    order_id: int,
    city: str,
    side: str,
    bucket: str,
    entry_price: float,
    shares: float,
    status: str,
    created_at: str,
    pnl: float | None = None,
    market_date: str = "2026-05-22",
    token_id: str = "tok-no",
) -> None:
    conn.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, status, pnl, created_at, mode, clob_token_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?)
        """,
        (
            position_id,
            order_id,
            city,
            market_date,
            bucket,
            side,
            entry_price,
            shares,
            round(entry_price * shares, 2),
            status,
            pnl,
            created_at,
            token_id,
        ),
    )


def _insert_snapshot(
    conn: sqlite3.Connection,
    *,
    condition_id: str,
    yes_token: str,
    no_token: str,
    yes_price: float,
    fetch_ts: str = "2026-05-22T01:00:00+00:00",
) -> None:
    conn.execute(
        """
        INSERT INTO market_snapshots (
            fetch_ts, condition_id, clob_token_yes, clob_token_no, yes_price
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (fetch_ts, condition_id, yes_token, no_token, yes_price),
    )


def test_concentration_report_prices_open_no_positions_from_latest_snapshot():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    _insert_order(
        trading,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        price=0.80,
        shares=100,
        created_at="2026-05-22T00:00:00+00:00",
        condition_id="cond-tor",
        token_id="tok-no",
    )
    _insert_position(
        trading,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-22T00:01:00+00:00",
        token_id="tok-no",
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor",
        yes_token="tok-yes",
        no_token="tok-no",
        yes_price=0.99,
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    summary = report["summary"]
    assert summary["position_count"] == 1
    assert summary["open_count"] == 1
    assert summary["open_cost"] == 80.0
    assert summary["open_mtm"] == -79.0
    assert summary["mtm_pnl"] == -79.0
    assert summary["mtm_pf"] == 0.0

    toronto = report["city_rows"][0]
    assert toronto["city"] == "Toronto"
    assert toronto["total_pnl"] == -79.0
    assert toronto["no_open_cost"] == 80.0
    assert toronto["no_open_mtm"] == -79.0
    assert toronto["near_zero_open_count"] == 1
```

- [ ] **Step 2: Run the test and verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py::test_concentration_report_prices_open_no_positions_from_latest_snapshot -q
```

Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.report_d0_xgb_concentration'`.

---

## Task 2: Implement Read-Only Loader And MTM Summary

**Files:**
- Create: `scripts/report_d0_xgb_concentration.py`
- Test: `tests/test_d0_xgb_concentration_report.py`

- [ ] **Step 1: Create the report module**

Create `scripts/report_d0_xgb_concentration.py`:

```python
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402
from v2 import config as v2cfg  # noqa: E402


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
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _pf(gross_profit: float, gross_loss: float) -> float | None:
    if gross_loss > 0:
        return round(gross_profit / gross_loss, 3)
    if gross_profit > 0:
        return None
    return None


def _add_pnl(stats: dict[str, Any], prefix: str, pnl: float) -> None:
    stats[f"{prefix}_pnl"] += pnl
    if pnl >= 0:
        stats[f"{prefix}_gross_profit"] += pnl
    else:
        stats[f"{prefix}_gross_loss"] += abs(pnl)


def _empty_stats() -> dict[str, Any]:
    return {
        "position_count": 0,
        "closed_count": 0,
        "open_count": 0,
        "near_zero_open_count": 0,
        "missing_price_count": 0,
        "closed_pnl": 0.0,
        "closed_gross_profit": 0.0,
        "closed_gross_loss": 0.0,
        "open_cost": 0.0,
        "open_value": 0.0,
        "open_mtm": 0.0,
        "open_gross_profit": 0.0,
        "open_gross_loss": 0.0,
        "yes_open_cost": 0.0,
        "yes_open_mtm": 0.0,
        "yes_open_count": 0,
        "no_open_cost": 0.0,
        "no_open_mtm": 0.0,
        "no_open_count": 0,
        "yes_closed_pnl": 0.0,
        "no_closed_pnl": 0.0,
    }


def _latest_yes_price(
    market_conn: sqlite3.Connection,
    *,
    condition_id: str | None,
    token_id: str | None,
    cache: dict[tuple[str, str], float | None],
) -> float | None:
    if not condition_id or not token_id:
        return None
    key = (condition_id, token_id)
    if key in cache:
        return cache[key]
    row = market_conn.execute(
        """
        SELECT yes_price
        FROM market_snapshots
        WHERE condition_id = ?
          AND (clob_token_yes = ? OR clob_token_no = ?)
        ORDER BY fetch_ts DESC
        LIMIT 1
        """,
        (condition_id, token_id, token_id),
    ).fetchone()
    cache[key] = _safe_float(row["yes_price"]) if row else None
    return cache[key]


def _open_position_value(side: str, shares: float, yes_price: float | None) -> float | None:
    if yes_price is None:
        return None
    normalized = str(side or "").upper()
    if normalized == "YES":
        return shares * yes_price
    if normalized == "NO":
        return shares * (1.0 - yes_price)
    return None


def _finalize_stats(stats: dict[str, Any]) -> dict[str, Any]:
    closed_gp = stats["closed_gross_profit"]
    closed_gl = stats["closed_gross_loss"]
    mtm_gp = stats["closed_gross_profit"] + stats["open_gross_profit"]
    mtm_gl = stats["closed_gross_loss"] + stats["open_gross_loss"]
    stats["closed_pnl"] = round(stats["closed_pnl"], 2)
    stats["open_cost"] = round(stats["open_cost"], 2)
    stats["open_value"] = round(stats["open_value"], 2)
    stats["open_mtm"] = round(stats["open_mtm"], 2)
    stats["mtm_pnl"] = round(stats["closed_pnl"] + stats["open_mtm"], 2)
    stats["realized_pf"] = _pf(closed_gp, closed_gl)
    stats["mtm_pf"] = _pf(mtm_gp, mtm_gl)
    for key in (
        "yes_open_cost",
        "yes_open_mtm",
        "no_open_cost",
        "no_open_mtm",
        "yes_closed_pnl",
        "no_closed_pnl",
    ):
        stats[key] = round(stats[key], 2)
    return stats


def _load_positions(
    trading_conn: sqlite3.Connection,
    *,
    mode: str,
    cutoff: datetime,
) -> list[dict[str, Any]]:
    trading_conn.row_factory = sqlite3.Row
    rows = trading_conn.execute(
        """
        SELECT
            p.id AS position_id,
            p.order_id,
            p.city,
            p.market_date,
            p.bucket,
            p.side,
            p.entry_price,
            p.shares,
            p.cost_basis,
            p.status AS position_status,
            p.pnl,
            p.created_at AS position_created_at,
            p.clob_token_id AS position_token_id,
            o.condition_id,
            o.clob_token_id AS order_token_id,
            o.edge,
            o.price AS order_price,
            o.observed_max_source,
            o.observed_max_age_min
        FROM v2_positions p
        JOIN v2_orders o ON o.id = p.order_id
        WHERE p.mode = ?
          AND p.created_at >= ?
          AND o.execution_algo = ?
          AND LOWER(COALESCE(o.signal_source, '')) = 'xgb'
          AND o.lead_hours = 0
          AND COALESCE(o.order_action, 'BUY') = 'BUY'
        ORDER BY p.created_at ASC, p.id ASC
        """,
        (mode, cutoff.isoformat(), v2cfg.V2_D0_XGB_ALGO_NAME),
    ).fetchall()
    return [dict(row) for row in rows]


def build_report_from_conns(
    trading_conn: sqlite3.Connection,
    market_conn: sqlite3.Connection,
    *,
    mode: str = "live",
    hours: int = 24,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    current_time = _now(now)
    cutoff = current_time - timedelta(hours=hours)
    positions = _load_positions(trading_conn, mode=mode, cutoff=cutoff)
    price_cache: dict[tuple[str, str], float | None] = {}
    summary = _empty_stats()
    city_stats: dict[str, dict[str, Any]] = defaultdict(_empty_stats)
    cluster_stats: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(_empty_stats)

    for row in positions:
        city = str(row.get("city") or "unknown")
        market_date = str(row.get("market_date") or "unknown")
        side = str(row.get("side") or "unknown").upper()
        status = str(row.get("position_status") or "").lower()
        stats_list = [summary, city_stats[city], cluster_stats[(city, market_date, side)]]
        for stats in stats_list:
            stats["position_count"] += 1

        if status == "open":
            cost = _safe_float(row.get("cost_basis"))
            shares = _safe_float(row.get("shares"))
            token_id = row.get("position_token_id") or row.get("order_token_id")
            yes_price = _latest_yes_price(
                market_conn,
                condition_id=row.get("condition_id"),
                token_id=token_id,
                cache=price_cache,
            )
            value = _open_position_value(side, shares, yes_price)
            if value is None:
                value = 0.0
                for stats in stats_list:
                    stats["missing_price_count"] += 1
            mtm = value - cost
            near_zero = cost > 0 and value <= max(0.5, cost * 0.05)
            for stats in stats_list:
                stats["open_count"] += 1
                stats["open_cost"] += cost
                stats["open_value"] += value
                stats["open_mtm"] += mtm
                if mtm >= 0:
                    stats["open_gross_profit"] += mtm
                else:
                    stats["open_gross_loss"] += abs(mtm)
                if near_zero:
                    stats["near_zero_open_count"] += 1
                if side == "YES":
                    stats["yes_open_count"] += 1
                    stats["yes_open_cost"] += cost
                    stats["yes_open_mtm"] += mtm
                elif side == "NO":
                    stats["no_open_count"] += 1
                    stats["no_open_cost"] += cost
                    stats["no_open_mtm"] += mtm
        else:
            pnl = _safe_float(row.get("pnl"))
            for stats in stats_list:
                stats["closed_count"] += 1
                _add_pnl(stats, "closed", pnl)
                if side == "YES":
                    stats["yes_closed_pnl"] += pnl
                elif side == "NO":
                    stats["no_closed_pnl"] += pnl

    city_rows = []
    for city, stats in city_stats.items():
        row = _finalize_stats(dict(stats))
        row["city"] = city
        row["total_pnl"] = row["mtm_pnl"]
        city_rows.append(row)
    city_rows.sort(key=lambda item: item["total_pnl"])

    cluster_rows = []
    for (city, market_date, side), stats in cluster_stats.items():
        row = _finalize_stats(dict(stats))
        row["city"] = city
        row["market_date"] = market_date
        row["side"] = side
        row["total_pnl"] = row["mtm_pnl"]
        cluster_rows.append(row)
    cluster_rows.sort(key=lambda item: item["total_pnl"])

    return {
        "summary": _finalize_stats(summary),
        "city_rows": city_rows,
        "cluster_rows": cluster_rows,
        "meta": {
            "mode": mode,
            "hours": hours,
            "now": current_time.isoformat(),
            "cutoff": cutoff.isoformat(),
            "strategy": v2cfg.V2_D0_XGB_ALGO_NAME,
        },
    }
```

- [ ] **Step 2: Run the first test and verify it passes**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py::test_concentration_report_prices_open_no_positions_from_latest_snapshot -q
```

Expected: PASS.

- [ ] **Step 3: Commit the loader**

Run:

```bash
git add scripts/report_d0_xgb_concentration.py tests/test_d0_xgb_concentration_report.py
git commit -m "feat: add d0 xgb concentration mtm loader"
```

---

## Task 3: Add City PF And Side Concentration Tests

**Files:**
- Modify: `tests/test_d0_xgb_concentration_report.py`
- Modify: `scripts/report_d0_xgb_concentration.py`

- [ ] **Step 1: Add tests for city sorting and side totals**

Append to `tests/test_d0_xgb_concentration_report.py`:

```python
def test_concentration_report_sorts_cities_by_total_pnl_and_splits_side_exposure():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    _insert_order(
        trading,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        price=0.80,
        shares=100,
        created_at="2026-05-22T00:00:00+00:00",
        condition_id="cond-tor",
        token_id="tor-no",
    )
    _insert_position(
        trading,
        position_id=1,
        order_id=1,
        city="Toronto",
        side="NO",
        bucket="15C",
        entry_price=0.80,
        shares=100,
        status="open",
        created_at="2026-05-22T00:01:00+00:00",
        token_id="tor-no",
    )
    _insert_snapshot(
        market,
        condition_id="cond-tor",
        yes_token="tor-yes",
        no_token="tor-no",
        yes_price=0.99,
    )

    _insert_order(
        trading,
        order_id=2,
        city="Mexico City",
        side="YES",
        bucket="25C",
        price=0.20,
        shares=100,
        created_at="2026-05-22T00:02:00+00:00",
        condition_id="cond-mex",
        token_id="mex-yes",
        edge=0.18,
    )
    _insert_position(
        trading,
        position_id=2,
        order_id=2,
        city="Mexico City",
        side="YES",
        bucket="25C",
        entry_price=0.20,
        shares=100,
        status="closed",
        created_at="2026-05-22T00:03:00+00:00",
        pnl=80.0,
        token_id="mex-yes",
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    assert [row["city"] for row in report["city_rows"]] == ["Toronto", "Mexico City"]
    assert report["summary"]["closed_pnl"] == 80.0
    assert report["summary"]["open_mtm"] == -79.0
    assert report["summary"]["mtm_pnl"] == 1.0
    assert report["summary"]["realized_pf"] is None
    assert report["summary"]["mtm_pf"] == 1.013

    toronto = report["city_rows"][0]
    assert toronto["no_open_cost"] == 80.0
    assert toronto["yes_open_cost"] == 0.0
```

- [ ] **Step 2: Run the city summary tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py::test_concentration_report_sorts_cities_by_total_pnl_and_splits_side_exposure -q
```

Expected: PASS. If it fails on rounding, adjust only report rounding so the output remains two-decimal dollars and three-decimal PF.

- [ ] **Step 3: Run all concentration tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py -q
```

Expected: PASS.

- [ ] **Step 4: Commit city/side summaries**

Run:

```bash
git add scripts/report_d0_xgb_concentration.py tests/test_d0_xgb_concentration_report.py
git commit -m "feat: summarize d0 xgb city concentration"
```

---

## Task 4: Add Analysis-Only Concentration Guard Benchmark

**Files:**
- Modify: `scripts/report_d0_xgb_concentration.py`
- Modify: `tests/test_d0_xgb_concentration_report.py`

The benchmark is not a live policy. It replays filled/open positions in created-time order and asks what the current result would look like if later positions in a bad city/side/date cluster had been skipped.

Policies to benchmark:

- `baseline`: keep all positions.
- `max_cluster_open_count_3`: skip a new open/closed position if the same `city + market_date + side` already has 3 kept positions.
- `near_zero_cluster_stop_3`: skip if the same cluster already has 3 kept near-zero open positions.
- `drawdown_stop_40_or_60pct`: skip if same cluster has kept open MTM <= `-$40` or open MTM / open cost <= `-60%`.
- `no_drawdown_stop_40_or_60pct`: same as drawdown rule, but only for NO clusters.

- [ ] **Step 1: Add a benchmark test**

Append to `tests/test_d0_xgb_concentration_report.py`:

```python
def test_concentration_benchmark_shows_avoided_loss_and_missed_winner():
    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)

    for order_id, bucket, cost in [
        (1, "15C", 20.0),
        (2, "16C", 20.0),
        (3, "17C", 20.0),
        (4, "18C", 20.0),
    ]:
        shares = cost / 0.80
        token_id = f"tor-no-{order_id}"
        _insert_order(
            trading,
            order_id=order_id,
            city="Toronto",
            side="NO",
            bucket=bucket,
            price=0.80,
            shares=shares,
            created_at=f"2026-05-22T00:0{order_id}:00+00:00",
            condition_id=f"cond-tor-{order_id}",
            token_id=token_id,
        )
        _insert_position(
            trading,
            position_id=order_id,
            order_id=order_id,
            city="Toronto",
            side="NO",
            bucket=bucket,
            entry_price=0.80,
            shares=shares,
            status="open",
            created_at=f"2026-05-22T00:0{order_id}:30+00:00",
            token_id=token_id,
        )
        _insert_snapshot(
            market,
            condition_id=f"cond-tor-{order_id}",
            yes_token=f"tor-yes-{order_id}",
            no_token=token_id,
            yes_price=0.99,
        )

    _insert_order(
        trading,
        order_id=5,
        city="Mexico City",
        side="YES",
        bucket="25C",
        price=0.20,
        shares=100,
        created_at="2026-05-22T00:10:00+00:00",
        condition_id="cond-mex",
        token_id="mex-yes",
        edge=0.18,
    )
    _insert_position(
        trading,
        position_id=5,
        order_id=5,
        city="Mexico City",
        side="YES",
        bucket="25C",
        entry_price=0.20,
        shares=100,
        status="closed",
        created_at="2026-05-22T00:10:30+00:00",
        pnl=80.0,
        token_id="mex-yes",
    )

    report = build_report_from_conns(
        trading,
        market,
        mode="live",
        hours=24,
        now="2026-05-22T02:00:00+00:00",
    )

    baseline = report["benchmarks"]["baseline"]
    count_guard = report["benchmarks"]["max_cluster_open_count_3"]

    assert baseline["kept_count"] == 5
    assert baseline["skipped_count"] == 0
    assert baseline["mtm_pnl"] == 1.0

    assert count_guard["kept_count"] == 4
    assert count_guard["skipped_count"] == 1
    assert count_guard["skipped_loss_avoided"] == 19.75
    assert count_guard["missed_profit"] == 0.0
    assert count_guard["mtm_pnl"] == 20.75
```

- [ ] **Step 2: Run the benchmark test and verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py::test_concentration_benchmark_shows_avoided_loss_and_missed_winner -q
```

Expected: FAIL with `KeyError: 'benchmarks'`.

- [ ] **Step 3: Implement benchmark helpers**

Append these helpers before `build_report_from_conns()` in `scripts/report_d0_xgb_concentration.py`:

```python
def _row_current_pnl(row: dict[str, Any], market_conn: sqlite3.Connection, cache: dict[tuple[str, str], float | None]) -> tuple[float, bool]:
    status = str(row.get("position_status") or "").lower()
    if status == "open":
        cost = _safe_float(row.get("cost_basis"))
        shares = _safe_float(row.get("shares"))
        token_id = row.get("position_token_id") or row.get("order_token_id")
        yes_price = _latest_yes_price(
            market_conn,
            condition_id=row.get("condition_id"),
            token_id=token_id,
            cache=cache,
        )
        value = _open_position_value(str(row.get("side") or ""), shares, yes_price)
        if value is None:
            value = 0.0
        return value - cost, cost > 0 and value <= max(0.5, cost * 0.05)
    return _safe_float(row.get("pnl")), False


def _policy_should_skip(policy: str, row: dict[str, Any], cluster: dict[str, Any]) -> bool:
    side = str(row.get("side") or "").upper()
    if policy == "baseline":
        return False
    if policy == "max_cluster_open_count_3":
        return cluster["kept_count"] >= 3
    if policy == "near_zero_cluster_stop_3":
        return cluster["near_zero_open_count"] >= 3
    if policy in {"drawdown_stop_40_or_60pct", "no_drawdown_stop_40_or_60pct"}:
        if policy == "no_drawdown_stop_40_or_60pct" and side != "NO":
            return False
        open_cost = cluster["open_cost"]
        open_mtm = cluster["open_mtm"]
        drawdown_ratio = open_mtm / open_cost if open_cost > 0 else 0.0
        return open_mtm <= -40.0 or drawdown_ratio <= -0.60
    raise ValueError(f"Unknown concentration policy: {policy}")


def _benchmark_policies(
    positions: list[dict[str, Any]],
    market_conn: sqlite3.Connection,
) -> dict[str, dict[str, Any]]:
    policies = [
        "baseline",
        "max_cluster_open_count_3",
        "near_zero_cluster_stop_3",
        "drawdown_stop_40_or_60pct",
        "no_drawdown_stop_40_or_60pct",
    ]
    results: dict[str, dict[str, Any]] = {}
    for policy in policies:
        price_cache: dict[tuple[str, str], float | None] = {}
        clusters: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
            lambda: {"kept_count": 0, "open_cost": 0.0, "open_mtm": 0.0, "near_zero_open_count": 0}
        )
        kept_gp = kept_gl = skipped_loss_avoided = missed_profit = 0.0
        kept_count = skipped_count = 0
        skipped_examples: list[dict[str, Any]] = []
        for row in positions:
            key = (
                str(row.get("city") or "unknown"),
                str(row.get("market_date") or "unknown"),
                str(row.get("side") or "unknown").upper(),
            )
            current_pnl, near_zero = _row_current_pnl(row, market_conn, price_cache)
            cluster = clusters[key]
            if _policy_should_skip(policy, row, cluster):
                skipped_count += 1
                if current_pnl < 0:
                    skipped_loss_avoided += abs(current_pnl)
                else:
                    missed_profit += current_pnl
                if len(skipped_examples) < 10:
                    skipped_examples.append(
                        {
                            "city": key[0],
                            "market_date": key[1],
                            "side": key[2],
                            "bucket": row.get("bucket"),
                            "pnl": round(current_pnl, 2),
                        }
                    )
                continue
            kept_count += 1
            if current_pnl >= 0:
                kept_gp += current_pnl
            else:
                kept_gl += abs(current_pnl)
            cluster["kept_count"] += 1
            if str(row.get("position_status") or "").lower() == "open":
                cost = _safe_float(row.get("cost_basis"))
                cluster["open_cost"] += cost
                cluster["open_mtm"] += current_pnl
                if near_zero:
                    cluster["near_zero_open_count"] += 1
        results[policy] = {
            "kept_count": kept_count,
            "skipped_count": skipped_count,
            "gross_profit": round(kept_gp, 2),
            "gross_loss": round(kept_gl, 2),
            "mtm_pf": _pf(kept_gp, kept_gl),
            "mtm_pnl": round(kept_gp - kept_gl, 2),
            "skipped_loss_avoided": round(skipped_loss_avoided, 2),
            "missed_profit": round(missed_profit, 2),
            "skipped_examples": skipped_examples,
        }
    return results
```

Then add this field to the `return` payload in `build_report_from_conns()`:

```python
"benchmarks": _benchmark_policies(positions, market_conn),
```

- [ ] **Step 4: Run benchmark tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit benchmark support**

Run:

```bash
git add scripts/report_d0_xgb_concentration.py tests/test_d0_xgb_concentration_report.py
git commit -m "feat: benchmark d0 xgb concentration guards"
```

---

## Task 5: Add CLI JSON And Markdown Output

**Files:**
- Modify: `scripts/report_d0_xgb_concentration.py`
- Modify: `tests/test_d0_xgb_concentration_report.py`

- [ ] **Step 1: Add CLI test**

Append to `tests/test_d0_xgb_concentration_report.py`:

```python
def test_concentration_report_cli_writes_json(tmp_path, monkeypatch):
    from scripts import report_d0_xgb_concentration as report_mod

    trading = _conn()
    market = _conn()
    _setup_trading(trading)
    _setup_market(market)
    monkeypatch.setattr(report_mod, "get_conn", lambda name: trading if name == "trading" else market)

    output = tmp_path / "concentration.json"
    exit_code = report_mod.main(
        [
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "json",
            "--output",
            str(output),
            "--now",
            "2026-05-22T02:00:00+00:00",
        ]
    )

    assert exit_code == 0
    text = output.read_text()
    assert '"summary"' in text
    assert '"benchmarks"' in text
```

- [ ] **Step 2: Run the CLI test and verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py::test_concentration_report_cli_writes_json -q
```

Expected: FAIL with `AttributeError: module 'scripts.report_d0_xgb_concentration' has no attribute 'main'`.

- [ ] **Step 3: Implement Markdown renderer and CLI**

Append to `scripts/report_d0_xgb_concentration.py`:

```python
def _money(value: Any) -> str:
    return f"${_safe_float(value):+,.2f}"


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# D0 XGB Concentration Report",
        "",
        f"- Mode: `{report['meta']['mode']}`",
        f"- Hours: `{report['meta']['hours']}`",
        f"- Cutoff: `{report['meta']['cutoff']}`",
        f"- Closed PnL: `{_money(summary['closed_pnl'])}`",
        f"- Open MTM: `{_money(summary['open_mtm'])}`",
        f"- Total MTM PnL: `{_money(summary['mtm_pnl'])}`",
        f"- Realized PF: `{summary['realized_pf']}`",
        f"- MTM PF: `{summary['mtm_pf']}`",
        "",
        "## City Rows",
        "",
        "| City | Total PnL | MTM PF | Realized PF | Closed PnL | Open MTM | Open Cost | Open | Near Zero | NO Open Cost/MTM | YES Open Cost/MTM |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["city_rows"]:
        lines.append(
            "| {city} | {total} | {mtm_pf} | {realized_pf} | {closed} | {open_mtm} | {open_cost} | {open_count} | {near_zero} | {no_cost}/{no_mtm} | {yes_cost}/{yes_mtm} |".format(
                city=row["city"],
                total=_money(row["total_pnl"]),
                mtm_pf=row["mtm_pf"],
                realized_pf=row["realized_pf"],
                closed=_money(row["closed_pnl"]),
                open_mtm=_money(row["open_mtm"]),
                open_cost=f"${row['open_cost']:,.2f}",
                open_count=row["open_count"],
                near_zero=row["near_zero_open_count"],
                no_cost=f"${row['no_open_cost']:,.2f}",
                no_mtm=_money(row["no_open_mtm"]),
                yes_cost=f"${row['yes_open_cost']:,.2f}",
                yes_mtm=_money(row["yes_open_mtm"]),
            )
        )
    lines.extend(
        [
            "",
            "## Benchmarks",
            "",
            "| Policy | Kept | Skipped | MTM PnL | MTM PF | Loss Avoided | Missed Profit |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for name, row in report["benchmarks"].items():
        lines.append(
            f"| {name} | {row['kept_count']} | {row['skipped_count']} | {_money(row['mtm_pnl'])} | {row['mtm_pf']} | {_money(row['skipped_loss_avoided'])} | {_money(row['missed_profit'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report live D0 XGB concentration and analysis-only guard benchmarks.")
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=["json", "md"], default="json")
    parser.add_argument("--output")
    parser.add_argument("--now")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    trading_conn = get_conn("trading")
    market_conn = get_conn("market")
    try:
        report = build_report_from_conns(
            trading_conn,
            market_conn,
            mode=args.mode,
            hours=args.hours,
            now=args.now,
        )
    finally:
        trading_conn.close()
        market_conn.close()

    if args.format == "md":
        text = render_markdown(report)
    else:
        text = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run CLI tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py -q
```

Expected: PASS.

- [ ] **Step 5: Smoke test CLI against local DB**

Run:

```bash
uv run python -m scripts.report_d0_xgb_concentration --mode live --hours 48 --format md --output /tmp/d0_xgb_concentration.md
sed -n '1,80p' /tmp/d0_xgb_concentration.md
```

Expected: command exits `0`; output begins with `# D0 XGB Concentration Report` and includes `City Rows` and `Benchmarks`.

- [ ] **Step 6: Commit CLI**

Run:

```bash
git add scripts/report_d0_xgb_concentration.py tests/test_d0_xgb_concentration_report.py
git commit -m "feat: add d0 xgb concentration report cli"
```

---

## Task 6: Register Recurring Analytics And Docs

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Modify: `docs/superpowers/plans/2026-05-20-recurring-analytics-consolidation.md`

- [ ] **Step 1: Add recurring report entry**

In `scripts/recurring_analytics.py`, insert this `RecurringReport` after `d0_xgb_live_24h`:

```python
    RecurringReport(
        name="d0_xgb_concentration_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_concentration",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="D0 XGB city/side concentration, open MTM, and analysis-only guard benchmark.",
    ),
```

- [ ] **Step 2: Update recurring analytics documentation**

In `docs/RECURRING_ANALYTICS.md`, add this row after the D0 XGB live PF row:

```markdown
| Daily | D0 XGB city/side concentration benchmark | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_concentration_24h` | `reports/recurring/daily/d0_xgb_concentration_24h/` | Review city/side/date open cost, open MTM, near-zero count, MTM PF, and analysis-only guard benchmarks before any live concentration cap change |
```

- [ ] **Step 3: Update ops commands**

In `docs/OPS_COMMANDS.md`, under `/edge-analysis`, add:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_concentration_24h
```

Then add this note near the D0 XGB edge-analysis notes:

```markdown
| D0 XGB concentration | Shows whether open losses are repeated city/side/date exposure or broad model failure | Use `scripts.report_d0_xgb_concentration`; it is analysis-only and must not be treated as a live guard until separately approved |
```

- [ ] **Step 4: Update the recurring analytics consolidation plan**

In `docs/superpowers/plans/2026-05-20-recurring-analytics-consolidation.md`, add `d0_xgb_concentration_24h` to the recurring catalog notes. If the plan still has a `REPORTS` code block, add this entry immediately after the existing `d0_xgb_live_24h` entry:

```python
    RecurringReport(
        name="d0_xgb_concentration_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_concentration",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="D0 XGB city/side concentration, open MTM, and analysis-only guard benchmark.",
    ),
```

Also add this note near the task summary or status section:

```markdown
Follow-up recurring report added by the D0 XGB concentration benchmark plan: `d0_xgb_concentration_24h` should run daily beside `d0_xgb_live_24h` and remain analysis-only until a separate live risk-gate plan is approved.
```

- [ ] **Step 5: Run registry smoke test**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --list | rg 'd0_xgb_concentration_24h'
```

Expected: output includes `daily	d0_xgb_concentration_24h`.

- [ ] **Step 6: Run recurring report**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_concentration_24h --stamp test_d0_xgb_concentration
```

Expected: output includes:

```text
OK	d0_xgb_concentration_24h	reports/recurring/daily/d0_xgb_concentration_24h/test_d0_xgb_concentration.md
```

- [ ] **Step 7: Commit recurring analytics registration**

Run:

```bash
git add scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md docs/superpowers/plans/2026-05-20-recurring-analytics-consolidation.md
git commit -m "docs: add d0 xgb concentration recurring review"
```

---

## Task 7: Final Verification

**Files:**
- All files touched in this plan.

- [ ] **Step 1: Run focused tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_concentration_report.py tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: PASS.

- [ ] **Step 2: Run recurring analytics smoke**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_concentration_24h --stamp final_d0_xgb_concentration_check
```

Expected: PASS and writes:

```text
reports/recurring/daily/d0_xgb_concentration_24h/final_d0_xgb_concentration_check.md
reports/recurring/latest/d0_xgb_concentration_24h.md
```

- [ ] **Step 3: Run existing ops health commands without changing live state**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json >/tmp/d0_xgb_live_24h.json
```

Expected: commands exit `0`. If `health_check` reports non-D0 unrelated warnings, include them in the final summary but do not fix them in this plan.

- [ ] **Step 4: Review git diff**

Run:

```bash
git diff --stat HEAD
git diff -- scripts/report_d0_xgb_concentration.py tests/test_d0_xgb_concentration_report.py scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md docs/superpowers/plans/2026-05-20-recurring-analytics-consolidation.md
```

Expected: diff only includes the new concentration report, tests, registry entry, and docs.

- [ ] **Step 5: Run final implementation review**

Ask a separate reviewer to inspect the full diff, with explicit attention to:

- whether recurring Markdown shows city/side/date clusters;
- whether missing/stale market snapshots are reported as unpriced rather than full-loss MTM;
- whether current open D0 XGB positions remain visible even when opened before the report lookback;
- whether analysis-only benchmark policies use open exposure counts for open-exposure caps;
- whether optional SQLite columns are guarded for partially migrated local DBs.

Expected: no blocking or important findings.

- [ ] **Step 6: Final commit if any verification-only doc edits were needed**

If Step 4 shows uncommitted changes, run:

```bash
git add scripts/report_d0_xgb_concentration.py tests/test_d0_xgb_concentration_report.py tests/test_recurring_analytics.py scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md docs/superpowers/plans/2026-05-20-recurring-analytics-consolidation.md docs/superpowers/plans/2026-05-22-d0-xgb-concentration-benchmark.md
git commit -m "chore: finalize d0 xgb concentration analytics"
```

If Step 4 shows no uncommitted changes, do not create an empty commit.

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Plan creates a reusable concentration report, city PF table, city/side/date clusters, open MTM, near-zero counts, and analysis-only guard benchmarks. |
| Review hardening | Report keeps all currently open D0 XGB exposure in scope, marks missing prices as unpriced, guards optional DB columns, and uses open-row counts for open-exposure cap benchmarks. |
| Placeholder scan | No placeholders, no deferred requirements in implementation, no live-routing changes. |
| Type consistency | Public entry point is consistently `build_report_from_conns`; CLI module is consistently `scripts.report_d0_xgb_concentration`. |
| Safety boundary | The plan only reads SQLite and writes report files. OMS, sizing, live placement, and existing orders are untouched. |

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-05-22-d0-xgb-concentration-benchmark.md`.

Two execution options:

1. **Subagent-Driven (recommended)** - Dispatch a fresh subagent per task, review between tasks, fast iteration.
2. **Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints.
