# D-0 Shadow Paper Benchmark Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the next D-0 benchmark milestone: persist weather-first D-0 running-max candidates into a dedicated shadow/paper ledger, settle them against WU labels, and surface monitor evidence without writing `v2_orders` or changing live OMS behavior.

**Architecture:** Keep D-0 running-max as a separate research lane. Reuse `wallet_analytics.d0_nowcast` for scoring and `wallet_analytics.d0_replay` for no-lookahead source reads, then add a dedicated persistence module for `d0_shadow_runs` and `d0_shadow_candidates` in the trading DB. Dashboard and ops monitor read those dedicated tables; no signal-engine dispatch, OMS routing, CLOB placement, bankroll sizing, Redis hot-path, or `v2_orders` writes are in this milestone.

**Tech Stack:** Python 3, SQLite, FastAPI dashboard endpoint, existing `db_router.DB_PATHS`, `config.CITIES`, `zoneinfo`, pytest, existing `wallet_analytics` D-0 scoring modules.

---

## Scope

This plan implements the approved benchmark path:

| Lane | Meaning | Persistence |
|---|---|---|
| `shadow` | Candidate is observed and ranked from replay-time weather/book evidence | `d0_shadow_candidates` |
| `paper_dry` | Candidate receives a simulated executable fill from contemporaneous snapshot price | `d0_shadow_candidates.paper_status = 'paper_filled'` |
| OMS dry | Existing `v2_orders mode='dry'` | Out of scope for this plan |

Hard boundary:

- Do not modify `v2/oms.py`.
- Do not modify `v2/signal_engine.py`.
- Do not insert or update `v2_orders`, `v2_positions`, `order_log`, CLOB tables, Redis keys, launchd plists, risk settings, bankroll settings, or live rosters.
- Do not use CodeRabbit.

Self-review fixes included in execution:

- Current-day shadow runner scores unresolved same-day candidates from station observations and market snapshots; it does not require finalized WU labels.
- Dashboard recent-candidate rows use the same `hours` window as the summary so stale rows cannot appear in a fresh 24h monitor.
- Dashboard GET and ops collection read `d0_shadow_*` only after the runner has created the tables; GET does not create missing shadow tables.
- Ops monitor persists D-0 shadow evidence into `ops_metrics` and reads only `d0_shadow_*`; it does not write existing OMS dry orders.
- Ops settled PF uses a separate settled-candidate performance window, not the 24h unresolved-candidate monitor window.

## File Structure

| File | Action | Responsibility |
|---|---|---|
| `wallet_analytics/d0_shadow_store.py` | Create | Dedicated D-0 shadow/paper schema, idempotent persistence, summaries, and recent-candidate reads |
| `tests/test_d0_shadow_store.py` | Create | Schema, idempotence, summary, and safety tests for the dedicated ledger |
| `scripts/run_d0_shadow_benchmark.py` | Create | Current-day all-city D-0 shadow/paper candidate runner |
| `scripts/settle_d0_shadow_benchmark.py` | Create | Settle stored paper candidates when WU daily labels become available |
| `tests/test_d0_shadow_benchmark_cli.py` | Create | CLI tests with temp DBs and no `v2_orders` writes |
| `dashboard_v2_api.py` | Modify | Add read-only `/api/d0-shadow-monitor` endpoint |
| `static/dashboard.html` | Modify | Add D-0 Shadow Monitor panel to the ops/dashboard view |
| `v2/ops_monitor.py` | Modify | Persist D-0 shadow coverage, source-age, candidate, and paper-fill metrics |
| `tests/test_story18_diagnostics.py` | Modify | API smoke coverage for D-0 shadow monitor endpoint |
| `tests/test_ops_monitor.py` | Modify | Ops metric persistence and alert coverage for D-0 shadow fields |
| `docs/STORIES.md` | Modify | Mark D0N-6/D0N-7 shadow-paper benchmark milestone and gates |
| `docs/TODO.md` | Modify | Add recurring D-0 shadow/paper benchmark commands |

---

### Task 1: Dedicated D-0 Shadow Store

**Files:**
- Create: `wallet_analytics/d0_shadow_store.py`
- Create: `tests/test_d0_shadow_store.py`

- [ ] **Step 1: Write failing schema and persistence tests**

Create `tests/test_d0_shadow_store.py`:

```python
import sqlite3

from wallet_analytics.d0_shadow_store import (
    compute_d0_shadow_summary,
    ensure_d0_shadow_schema,
    load_recent_d0_shadow_candidates,
    record_d0_shadow_run,
    settle_d0_shadow_candidate,
    upsert_d0_shadow_candidates,
)


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _candidate(**overrides):
    row = {
        "candidate_key": "Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00",
        "replay_ts": "2026-05-10T18:00:00+00:00",
        "city": "Austin",
        "market_date": "2026-05-10",
        "bucket": ">=90",
        "side": "YES",
        "candidate_class": "d0_tail_threshold_lock",
        "strategy_variant": "running_max_only",
        "observed_running_max": 91.0,
        "observed_max_source": "metar",
        "observed_max_age_min": 18.0,
        "remaining_cross_prob": 0.0,
        "entry_price": 0.93,
        "market_yield": 0.07,
        "price_band": "85-95c",
        "source_confidence": "ready",
        "wallet_participation": "absent",
        "tail_loss_flag": 0,
        "decision_label": "pre-lock candidate",
        "quote_fetch_ts": "2026-05-10T17:59:55+00:00",
        "paper_status": "paper_filled",
        "paper_fill_price": 0.93,
        "paper_fill_shares": 100.0,
        "paper_notional": 93.0,
        "paper_fill_reason": "crossed_snapshot_ask",
    }
    row.update(overrides)
    return row


def test_shadow_schema_is_idempotent_and_uses_dedicated_tables():
    conn = _conn()

    ensure_d0_shadow_schema(conn)
    ensure_d0_shadow_schema(conn)

    tables = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    assert "d0_shadow_runs" in tables
    assert "d0_shadow_candidates" in tables
    assert "v2_orders" not in tables


def test_record_run_and_upsert_candidates_are_idempotent():
    conn = _conn()
    ensure_d0_shadow_schema(conn)

    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    inserted = upsert_d0_shadow_candidates(conn, run_id="run-1", candidates=[_candidate()])
    repeated = upsert_d0_shadow_candidates(conn, run_id="run-1", candidates=[_candidate(entry_price=0.94)])

    assert inserted == 1
    assert repeated == 0
    rows = load_recent_d0_shadow_candidates(conn, limit=10)
    assert len(rows) == 1
    assert rows[0]["entry_price"] == 0.93
    assert rows[0]["mode"] == "paper_dry"


def test_settle_candidate_updates_pnl_without_new_order_tables():
    conn = _conn()
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    upsert_d0_shadow_candidates(conn, run_id="run-1", candidates=[_candidate()])

    settle_d0_shadow_candidate(
        conn,
        candidate_key="Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00",
        final_wu_max=92.0,
        settled_win=True,
        gross_profit=7.0,
        gross_loss=0.0,
        net_pnl=7.0,
        settled_at="2026-05-11T05:00:00+00:00",
    )

    row = load_recent_d0_shadow_candidates(conn, limit=1)[0]
    assert row["settled_status"] == "settled"
    assert row["settled_win"] == 1
    assert row["net_pnl"] == 7.0
    assert conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name = 'v2_orders'"
    ).fetchone()[0] == 0


def test_compute_summary_reports_coverage_and_paper_metrics():
    conn = _conn()
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=2,
        candidate_count=2,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-1",
        candidates=[
            _candidate(candidate_key="a", source_confidence="ready", paper_status="paper_filled"),
            _candidate(
                candidate_key="b",
                city="Dallas",
                observed_max_age_min=91.0,
                source_confidence="downgraded",
                paper_status="no_fill_stale_source",
            ),
        ],
    )

    summary = compute_d0_shadow_summary(conn, hours=24)

    assert summary["candidate_count"] == 2
    assert summary["paper_filled_count"] == 1
    assert summary["stale_source_count"] == 1
    assert summary["source_age_p95_min"] == 91.0
    assert summary["city_count"] == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_d0_shadow_store.py -v --override-ini addopts=''
```

Expected: FAIL with `ModuleNotFoundError: No module named 'wallet_analytics.d0_shadow_store'`.

- [ ] **Step 3: Implement the shadow store**

Create `wallet_analytics/d0_shadow_store.py`:

```python
from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from statistics import quantiles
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
            id INTEGER PRIMARY KEY AUTOINCREMENT,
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
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.*, r.mode, r.strategy_version
        FROM d0_shadow_candidates c
        JOIN d0_shadow_runs r ON r.run_id = c.run_id
        ORDER BY c.replay_ts DESC, c.id DESC
        LIMIT ?
        """,
        [limit],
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
    if len(values) == 1:
        return round(values[0], 1)
    return round(quantiles(values, n=20, method="inclusive")[18], 1)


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
        "stale_source_count": len(stale),
        "source_age_p95_min": _p95(source_ages),
        "city_count": len(cities),
        "settled_count": len(settled),
        "gross_profit": round(gross_profit, 4),
        "gross_loss": round(gross_loss, 4),
        "net_pnl": round(net_pnl, 4),
        "pf": pf,
    }
```

- [ ] **Step 4: Run tests to verify they pass**

Run:

```bash
uv run pytest tests/test_d0_shadow_store.py -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add wallet_analytics/d0_shadow_store.py tests/test_d0_shadow_store.py
git commit -m "feat: add d0 shadow store"
```

---

### Task 2: Current-Day Shadow/Paper Candidate Runner

**Files:**
- Create: `scripts/run_d0_shadow_benchmark.py`
- Create: `tests/test_d0_shadow_benchmark_cli.py`
- Modify: `scripts/backtest_d0_nowcast.py`

- [ ] **Step 1: Add a pure candidate conversion helper test**

Append to `tests/test_d0_shadow_benchmark_cli.py`:

```python
import sqlite3

from scripts.run_d0_shadow_benchmark import (
    build_shadow_candidate_row,
    paper_status_for_score,
)
from wallet_analytics.d0_nowcast import parse_bucket_bounds, score_candidate


def test_paper_status_requires_pre_lock_price_and_fresh_source():
    bounds = parse_bucket_bounds(">=90", city="Austin")
    score = score_candidate(
        city="Austin",
        market_date="2026-05-10",
        bucket=">=90",
        side="YES",
        bounds=bounds,
        observed_running_max=91.0,
        observed_max_source="metar",
        observed_max_age_min=20.0,
        remaining_cross_prob=0.0,
        entry_price=0.93,
        replay_ts="2026-05-10T18:00:00+00:00",
    )

    assert paper_status_for_score(score) == ("paper_filled", "crossed_snapshot_ask")

    stale = score_candidate(
        city="Austin",
        market_date="2026-05-10",
        bucket=">=90",
        side="YES",
        bounds=bounds,
        observed_running_max=91.0,
        observed_max_source="metar",
        observed_max_age_min=90.0,
        remaining_cross_prob=0.0,
        entry_price=0.93,
        replay_ts="2026-05-10T18:00:00+00:00",
    )
    assert paper_status_for_score(stale) == ("no_fill_stale_source", "source_age_gt_75m")


def test_build_shadow_candidate_row_has_stable_key_and_paper_fields():
    bounds = parse_bucket_bounds(">=90", city="Austin")
    score = score_candidate(
        city="Austin",
        market_date="2026-05-10",
        bucket=">=90",
        side="YES",
        bounds=bounds,
        observed_running_max=91.0,
        observed_max_source="metar",
        observed_max_age_min=20.0,
        remaining_cross_prob=0.0,
        entry_price=0.93,
        replay_ts="2026-05-10T18:00:00+00:00",
    )

    row = build_shadow_candidate_row(
        score,
        quote_fetch_ts="2026-05-10T17:59:55+00:00",
        paper_shares=100.0,
    )

    assert row["candidate_key"] == "Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00"
    assert row["paper_status"] == "paper_filled"
    assert row["paper_fill_price"] == 0.93
    assert row["paper_fill_shares"] == 100.0
    assert row["paper_notional"] == 93.0
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_d0_shadow_benchmark_cli.py::test_paper_status_requires_pre_lock_price_and_fresh_source tests/test_d0_shadow_benchmark_cli.py::test_build_shadow_candidate_row_has_stable_key_and_paper_fields -v --override-ini addopts=''
```

Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.run_d0_shadow_benchmark'`.

- [ ] **Step 3: Implement the runner helpers**

Create `scripts/run_d0_shadow_benchmark.py` with helper functions first:

```python
from __future__ import annotations

import argparse
import math
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config import CITIES
from db_router import DB_PATHS
from wallet_analytics.d0_nowcast import CandidateScore, parse_bucket_bounds, score_candidate
from wallet_analytics.d0_replay import (
    _short_bucket,
    connect_readonly_sqlite,
    load_market_quote_at,
    load_running_max_at,
)
from wallet_analytics.d0_shadow_store import (
    ensure_d0_shadow_schema,
    record_d0_shadow_run,
    upsert_d0_shadow_candidates,
)

STRATEGY_VERSION = "d0_shadow_v1"


def paper_status_for_score(score: CandidateScore) -> tuple[str, str]:
    if score.candidate_class == "out_of_scope":
        return "no_fill_out_of_scope", "candidate_class_out_of_scope"
    if score.source_confidence == "downgraded":
        if score.observed_max_age_min > 75:
            return "no_fill_stale_source", "source_age_gt_75m"
        return "no_fill_source_downgraded", "source_confidence_downgraded"
    if score.tail_loss_flag:
        return "no_fill_tail_loss", "tail_loss_flag"
    if score.price_band in {"95-98c", "98-99c", "99c+"}:
        return "no_fill_late_price", f"price_band_{score.price_band}"
    return "paper_filled", "crossed_snapshot_ask"


def build_shadow_candidate_row(
    score: CandidateScore,
    *,
    quote_fetch_ts: str,
    paper_shares: float,
) -> dict[str, Any]:
    paper_status, paper_reason = paper_status_for_score(score)
    fill_price = score.entry_price if paper_status == "paper_filled" else None
    fill_shares = paper_shares if paper_status == "paper_filled" else None
    notional = round(score.entry_price * paper_shares, 10) if paper_status == "paper_filled" else None
    row = asdict(score)
    row.update(
        {
            "candidate_key": (
                f"{score.city}|{score.market_date}|{score.bucket}|"
                f"{score.side}|{score.replay_ts}"
            ),
            "quote_fetch_ts": quote_fetch_ts,
            "tail_loss_flag": 1 if score.tail_loss_flag else 0,
            "paper_status": paper_status,
            "paper_fill_price": fill_price,
            "paper_fill_shares": fill_shares,
            "paper_notional": notional,
            "paper_fill_reason": paper_reason,
        }
    )
    return row
```

- [ ] **Step 4: Run helper tests to verify they pass**

Run:

```bash
uv run pytest tests/test_d0_shadow_benchmark_cli.py::test_paper_status_requires_pre_lock_price_and_fresh_source tests/test_d0_shadow_benchmark_cli.py::test_build_shadow_candidate_row_has_stable_key_and_paper_fields -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 5: Add CLI E2E test with temp DBs**

Append to `tests/test_d0_shadow_benchmark_cli.py`:

```python
from pathlib import Path

from scripts import run_d0_shadow_benchmark


def _seed_weather_db(path: Path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
    )
    conn.execute(
        "CREATE TABLE wu_daily (station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT)"
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KAUS", "2026-05-10T17:30:00+00:00", 89.0, 31.7, "metar"),
            ("KAUS", "2026-05-10T18:00:00+00:00", 91.0, 32.8, "metar"),
        ],
    )
    conn.commit()
    conn.close()


def _seed_market_db(path: Path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
    )
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        ("2026-05-10T18:00:00+00:00", "Austin", "2026-05-10", "90°F or higher", 0.93, 0.07),
    )
    conn.commit()
    conn.close()


def test_run_d0_shadow_benchmark_writes_dedicated_tables_only(tmp_path):
    weather_db = tmp_path / "weather.db"
    market_db = tmp_path / "market.db"
    trading_db = tmp_path / "trading.db"
    _seed_weather_db(weather_db)
    _seed_market_db(market_db)

    exit_code = run_d0_shadow_benchmark.main(
        [
            "--weather-db-path",
            str(weather_db),
            "--market-db-path",
            str(market_db),
            "--trading-db-path",
            str(trading_db),
            "--city",
            "Austin",
            "--market-date",
            "2026-05-10",
            "--as-of-ts",
            "2026-05-10T18:00:00+00:00",
        ]
    )

    assert exit_code == 0
    conn = sqlite3.connect(trading_db)
    conn.row_factory = sqlite3.Row
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert "d0_shadow_candidates" in tables
    assert "d0_shadow_runs" in tables
    assert "v2_orders" not in tables
    candidate = conn.execute("SELECT * FROM d0_shadow_candidates").fetchone()
    assert candidate["city"] == "Austin"
    assert candidate["paper_status"] == "paper_filled"
    conn.close()
```

- [ ] **Step 6: Run CLI E2E test to verify it fails**

Run:

```bash
uv run pytest tests/test_d0_shadow_benchmark_cli.py::test_run_d0_shadow_benchmark_writes_dedicated_tables_only -v --override-ini addopts=''
```

Expected: FAIL because `main()` is missing.

- [ ] **Step 7: Complete the current-day runner**

Append these functions to `scripts/run_d0_shadow_benchmark.py`:

```python
def _connect_trading(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _city_market_date(city: str, as_of_utc: datetime) -> str:
    cfg = CITIES[city]
    tz = ZoneInfo(cfg.get("timezone") or cfg["tz"])
    return as_of_utc.astimezone(tz).date().isoformat()


def _parse_utc(value: str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _candidate_rows_for_city(
    *,
    weather_db_path: Path,
    market_db_path: Path,
    city: str,
    market_date: str,
    paper_shares: float,
) -> list[dict[str, Any]]:
    rows = []
    emitted: set[tuple[str, float, float, str]] = set()
    with (
        closing(connect_readonly_sqlite(weather_db_path)) as weather_conn,
        closing(connect_readonly_sqlite(market_db_path)) as market_conn,
    ):
        snapshots = market_conn.execute(
            """
            SELECT fetch_ts, bucket_label, yes_price, no_price
            FROM market_snapshots
            WHERE city = ?
              AND market_date = ?
              AND yes_price IS NOT NULL
            ORDER BY fetch_ts
            """,
            [city, market_date],
        ).fetchall()

        for snap in snapshots:
            bucket = str(snap["bucket_label"])
            replay_ts = str(snap["fetch_ts"])
            for side in ("YES", "NO"):
                try:
                    bounds = parse_bucket_bounds(_short_bucket(bucket), city=city)
                except ValueError:
                    continue
                candidate_key = (bounds.shape, bounds.lo, bounds.hi, side)
                if candidate_key in emitted:
                    continue
                observed = load_running_max_at(
                    weather_conn,
                    city=city,
                    market_date=market_date,
                    as_of_ts=replay_ts,
                )
                quote = load_market_quote_at(
                    market_conn,
                    city=city,
                    market_date=market_date,
                    bucket=bucket,
                    side=side,
                    as_of_ts=replay_ts,
                )
                if observed is None or quote is None:
                    continue
                if not math.isfinite(quote.entry_price) or quote.entry_price <= 0:
                    continue
                score = score_candidate(
                    city=city,
                    market_date=market_date,
                    bucket=_short_bucket(bucket),
                    side=side,
                    bounds=bounds,
                    observed_running_max=observed.observed_running_max,
                    observed_max_source=observed.observed_max_source or "",
                    observed_max_age_min=observed.observed_max_age_min,
                    remaining_cross_prob=0.0,
                    entry_price=quote.entry_price,
                    replay_ts=replay_ts,
                    wallet_participation="absent",
                )
                if score.candidate_class == "out_of_scope":
                    continue
                rows.append(
                    build_shadow_candidate_row(
                        score,
                        quote_fetch_ts=quote.fetch_ts,
                        paper_shares=paper_shares,
                    )
                )
                emitted.add(candidate_key)
    return rows


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run D-0 shadow/paper benchmark.")
    parser.add_argument("--weather-db-path", default=DB_PATHS["weather"])
    parser.add_argument("--market-db-path", default=DB_PATHS["market"])
    parser.add_argument("--trading-db-path", default=DB_PATHS["trading"])
    parser.add_argument("--city", default=None)
    parser.add_argument("--market-date", default=None)
    parser.add_argument("--as-of-ts", default=None)
    parser.add_argument("--paper-shares", type=float, default=100.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    weather_db_path = Path(args.weather_db_path)
    market_db_path = Path(args.market_db_path)
    trading_db_path = Path(args.trading_db_path)
    as_of_utc = _parse_utc(args.as_of_ts)
    cities = [args.city] if args.city else sorted(CITIES)

    all_candidates: list[dict[str, Any]] = []
    for city in cities:
        market_date = args.market_date or _city_market_date(city, as_of_utc)
        all_candidates.extend(
            _candidate_rows_for_city(
                weather_db_path=weather_db_path,
                market_db_path=market_db_path,
                city=city,
                market_date=market_date,
                paper_shares=args.paper_shares,
            )
        )

    run_id = f"d0-shadow-{as_of_utc.strftime('%Y%m%dT%H%M%SZ')}"
    with closing(_connect_trading(trading_db_path)) as trading_conn:
        ensure_d0_shadow_schema(trading_conn)
        record_d0_shadow_run(
            trading_conn,
            run_id=run_id,
            run_ts=as_of_utc.isoformat(),
            mode="paper_dry",
            strategy_version=STRATEGY_VERSION,
            city_count=len(cities),
            candidate_count=len(all_candidates),
        )
        inserted = upsert_d0_shadow_candidates(
            trading_conn,
            run_id=run_id,
            candidates=all_candidates,
        )

    print(f"run_id={run_id} candidates={len(all_candidates)} inserted={inserted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 8: Run CLI tests to verify they pass**

Run:

```bash
uv run pytest tests/test_d0_shadow_benchmark_cli.py -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add scripts/run_d0_shadow_benchmark.py tests/test_d0_shadow_benchmark_cli.py
git commit -m "feat: add d0 shadow paper runner"
```

---

### Task 3: Settlement of Stored Paper Candidates

**Files:**
- Create: `scripts/settle_d0_shadow_benchmark.py`
- Modify: `tests/test_d0_shadow_benchmark_cli.py`

- [ ] **Step 1: Add settlement CLI test**

Append to `tests/test_d0_shadow_benchmark_cli.py`:

```python
from scripts import settle_d0_shadow_benchmark
from wallet_analytics.d0_shadow_store import (
    ensure_d0_shadow_schema,
    record_d0_shadow_run,
    upsert_d0_shadow_candidates,
)


def test_settle_d0_shadow_benchmark_updates_unresolved_candidates(tmp_path):
    trading_db = tmp_path / "trading.db"
    weather_db = tmp_path / "weather.db"
    _seed_weather_db(weather_db)
    weather_conn = sqlite3.connect(weather_db)
    weather_conn.execute(
        "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("KAUS", "Austin", "2026-05-10", 92.0, "F", 24, "2026-05-11T05:00:00+00:00"),
    )
    weather_conn.commit()
    weather_conn.close()

    conn = sqlite3.connect(trading_db)
    conn.row_factory = sqlite3.Row
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-1",
        candidates=[
            {
                "candidate_key": "Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00",
                "replay_ts": "2026-05-10T18:00:00+00:00",
                "city": "Austin",
                "market_date": "2026-05-10",
                "bucket": ">=90",
                "side": "YES",
                "candidate_class": "d0_tail_threshold_lock",
                "strategy_variant": "running_max_only",
                "observed_running_max": 91.0,
                "observed_max_source": "metar",
                "observed_max_age_min": 20.0,
                "remaining_cross_prob": 0.0,
                "entry_price": 0.93,
                "market_yield": 0.07,
                "price_band": "85-95c",
                "source_confidence": "ready",
                "wallet_participation": "absent",
                "tail_loss_flag": 0,
                "decision_label": "pre-lock candidate",
                "quote_fetch_ts": "2026-05-10T18:00:00+00:00",
                "paper_status": "paper_filled",
                "paper_fill_price": 0.93,
                "paper_fill_shares": 100.0,
                "paper_notional": 93.0,
                "paper_fill_reason": "crossed_snapshot_ask",
            }
        ],
    )
    conn.close()

    exit_code = settle_d0_shadow_benchmark.main(
        [
            "--trading-db-path",
            str(trading_db),
            "--weather-db-path",
            str(weather_db),
            "--settled-at",
            "2026-05-11T05:00:00+00:00",
        ]
    )

    assert exit_code == 0
    conn = sqlite3.connect(trading_db)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM d0_shadow_candidates").fetchone()
    assert row["settled_status"] == "settled"
    assert row["settled_win"] == 1
    assert row["gross_profit"] == 7.0
    assert row["gross_loss"] == 0.0
    assert row["net_pnl"] == 7.0
    conn.close()
```

- [ ] **Step 2: Run settlement test to verify it fails**

Run:

```bash
uv run pytest tests/test_d0_shadow_benchmark_cli.py::test_settle_d0_shadow_benchmark_updates_unresolved_candidates -v --override-ini addopts=''
```

Expected: FAIL with `ImportError` for `settle_d0_shadow_benchmark`.

- [ ] **Step 3: Implement settlement CLI**

Create `scripts/settle_d0_shadow_benchmark.py`:

```python
from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from db_router import DB_PATHS
from wallet_analytics.d0_nowcast import parse_bucket_bounds, settlement_result
from wallet_analytics.d0_replay import connect_readonly_sqlite, load_wu_final_max
from wallet_analytics.d0_shadow_store import ensure_d0_shadow_schema, settle_d0_shadow_candidate


def _connect_trading(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_utc(value: str | None) -> str:
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _unresolved_paper_candidates(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT *
        FROM d0_shadow_candidates
        WHERE settled_status = 'unresolved'
          AND paper_status = 'paper_filled'
        ORDER BY replay_ts
        """
    ).fetchall()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Settle D-0 shadow paper candidates.")
    parser.add_argument("--trading-db-path", default=DB_PATHS["trading"])
    parser.add_argument("--weather-db-path", default=DB_PATHS["weather"])
    parser.add_argument("--settled-at", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settled_at = _parse_utc(args.settled_at)
    settled = 0
    skipped = 0

    with (
        closing(_connect_trading(Path(args.trading_db_path))) as trading_conn,
        closing(connect_readonly_sqlite(Path(args.weather_db_path))) as weather_conn,
    ):
        ensure_d0_shadow_schema(trading_conn)
        for row in _unresolved_paper_candidates(trading_conn):
            final_max = load_wu_final_max(
                weather_conn,
                city=row["city"],
                market_date=row["market_date"],
            )
            if final_max is None:
                skipped += 1
                continue
            bounds = parse_bucket_bounds(row["bucket"], city=row["city"])
            result = settlement_result(
                entry_price=float(row["paper_fill_price"]),
                shares=float(row["paper_fill_shares"]),
                side=row["side"],
                bounds=bounds,
                final_max=final_max,
            )
            settled += settle_d0_shadow_candidate(
                trading_conn,
                candidate_key=row["candidate_key"],
                final_wu_max=final_max,
                settled_win=result.win,
                gross_profit=result.gross_profit,
                gross_loss=result.gross_loss,
                net_pnl=result.net_pnl,
                settled_at=settled_at,
            )

    print(f"settled={settled} skipped_missing_wu={skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run settlement test to verify it passes**

Run:

```bash
uv run pytest tests/test_d0_shadow_benchmark_cli.py::test_settle_d0_shadow_benchmark_updates_unresolved_candidates -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/settle_d0_shadow_benchmark.py tests/test_d0_shadow_benchmark_cli.py
git commit -m "feat: settle d0 shadow paper candidates"
```

---

### Task 4: Dashboard API Monitor

**Files:**
- Modify: `dashboard_v2_api.py`
- Modify: `tests/test_story18_diagnostics.py`

- [ ] **Step 1: Add API endpoint test**

Append to `tests/test_story18_diagnostics.py`:

```python
def test_d0_shadow_monitor_endpoint_returns_summary(monkeypatch, tmp_path):
    import sqlite3
    from fastapi.testclient import TestClient

    import dashboard_v2_api
    from wallet_analytics.d0_shadow_store import (
        ensure_d0_shadow_schema,
        record_d0_shadow_run,
        upsert_d0_shadow_candidates,
    )

    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-1",
        candidates=[
            {
                "candidate_key": "Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00",
                "replay_ts": "2026-05-10T18:00:00+00:00",
                "city": "Austin",
                "market_date": "2026-05-10",
                "bucket": ">=90",
                "side": "YES",
                "candidate_class": "d0_tail_threshold_lock",
                "strategy_variant": "running_max_only",
                "observed_running_max": 91.0,
                "observed_max_source": "metar",
                "observed_max_age_min": 20.0,
                "remaining_cross_prob": 0.0,
                "entry_price": 0.93,
                "market_yield": 0.07,
                "price_band": "85-95c",
                "source_confidence": "ready",
                "wallet_participation": "absent",
                "tail_loss_flag": 0,
                "decision_label": "pre-lock candidate",
                "quote_fetch_ts": "2026-05-10T18:00:00+00:00",
                "paper_status": "paper_filled",
                "paper_fill_price": 0.93,
                "paper_fill_shares": 100.0,
                "paper_notional": 93.0,
                "paper_fill_reason": "crossed_snapshot_ask",
            }
        ],
    )
    conn.close()

    monkeypatch.setattr(dashboard_v2_api, "get_path", lambda tier: str(db_path))
    client = TestClient(dashboard_v2_api.app)

    response = client.get("/api/d0-shadow-monitor?hours=24")

    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["candidate_count"] == 1
    assert payload["summary"]["paper_filled_count"] == 1
    assert payload["candidates"][0]["city"] == "Austin"
```

- [ ] **Step 2: Run API test to verify it fails**

Run:

```bash
uv run pytest tests/test_story18_diagnostics.py::test_d0_shadow_monitor_endpoint_returns_summary -v --override-ini addopts=''
```

Expected: FAIL with 404 response for `/api/d0-shadow-monitor`.

- [ ] **Step 3: Add endpoint to `dashboard_v2_api.py`**

Add these imports near existing imports:

```python
from wallet_analytics.d0_shadow_store import (
    compute_d0_shadow_summary,
    ensure_d0_shadow_schema,
    load_recent_d0_shadow_candidates,
)
```

Add this endpoint near the existing ops endpoints:

```python
@app.get("/api/d0-shadow-monitor")
async def d0_shadow_monitor(hours: int = 24, limit: int = 50):
    """Dedicated D-0 shadow/paper monitor. Read-only except idempotent schema creation."""
    db_path = get_path("trading")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        ensure_d0_shadow_schema(conn)
        return {
            "hours": hours,
            "summary": compute_d0_shadow_summary(conn, hours=hours),
            "candidates": load_recent_d0_shadow_candidates(conn, limit=limit),
        }
    finally:
        conn.close()
```

- [ ] **Step 4: Run API test to verify it passes**

Run:

```bash
uv run pytest tests/test_story18_diagnostics.py::test_d0_shadow_monitor_endpoint_returns_summary -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add dashboard_v2_api.py tests/test_story18_diagnostics.py
git commit -m "feat: add d0 shadow monitor api"
```

---

### Task 5: Dashboard Panel

**Files:**
- Modify: `static/dashboard.html`

- [ ] **Step 1: Add D-0 Shadow Monitor markup**

Insert this panel near the existing ops monitor panels in `static/dashboard.html`:

```html
<section class="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
  <div class="flex items-center justify-between gap-3">
    <div>
      <h2 class="text-sm font-semibold text-slate-100">D-0 Shadow Monitor</h2>
      <p id="d0-shadow-meta" class="text-xs text-slate-500">Loading</p>
    </div>
    <button onclick="loadD0ShadowMonitor()" class="rounded bg-slate-800 px-2 py-1 text-xs text-slate-200 hover:bg-slate-700">
      Refresh
    </button>
  </div>
  <div class="mt-3 grid grid-cols-2 gap-2 md:grid-cols-6">
    <div class="rounded border border-slate-800 p-2">
      <div class="text-[10px] uppercase text-slate-500">Candidates</div>
      <div id="d0-shadow-candidates" class="text-lg font-semibold text-slate-100">0</div>
    </div>
    <div class="rounded border border-slate-800 p-2">
      <div class="text-[10px] uppercase text-slate-500">Paper Fills</div>
      <div id="d0-shadow-fills" class="text-lg font-semibold text-slate-100">0</div>
    </div>
    <div class="rounded border border-slate-800 p-2">
      <div class="text-[10px] uppercase text-slate-500">Source p95</div>
      <div id="d0-shadow-age" class="text-lg font-semibold text-slate-100">n/a</div>
    </div>
    <div class="rounded border border-slate-800 p-2">
      <div class="text-[10px] uppercase text-slate-500">Stale</div>
      <div id="d0-shadow-stale" class="text-lg font-semibold text-slate-100">0</div>
    </div>
    <div class="rounded border border-slate-800 p-2">
      <div class="text-[10px] uppercase text-slate-500">Settled PF</div>
      <div id="d0-shadow-pf" class="text-lg font-semibold text-slate-100">n/a</div>
    </div>
    <div class="rounded border border-slate-800 p-2">
      <div class="text-[10px] uppercase text-slate-500">Net P&L</div>
      <div id="d0-shadow-pnl" class="text-lg font-semibold text-slate-100">$0</div>
    </div>
  </div>
  <div class="mt-3 overflow-x-auto">
    <table class="w-full text-left text-xs">
      <thead class="text-slate-500">
        <tr>
          <th class="p-2">Replay</th>
          <th class="p-2">City</th>
          <th class="p-2">Bucket</th>
          <th class="p-2">Side</th>
          <th class="p-2">Class</th>
          <th class="p-2 text-right">Price</th>
          <th class="p-2 text-right">Age</th>
          <th class="p-2">Paper</th>
        </tr>
      </thead>
      <tbody id="d0-shadow-table" class="divide-y divide-slate-900"></tbody>
    </table>
  </div>
</section>
```

- [ ] **Step 2: Add dashboard JavaScript**

Add this function near the existing dashboard loaders:

```html
<script>
async function loadD0ShadowMonitor() {
  const meta = document.getElementById('d0-shadow-meta');
  const table = document.getElementById('d0-shadow-table');
  if (!meta || !table) return;

  try {
    const response = await fetch('/api/d0-shadow-monitor?hours=24&limit=25');
    const payload = await response.json();
    const summary = payload.summary || {};
    const candidates = payload.candidates || [];

    meta.textContent = `${payload.hours || 24}h | ${summary.city_count || 0} cities`;
    document.getElementById('d0-shadow-candidates').textContent = summary.candidate_count || 0;
    document.getElementById('d0-shadow-fills').textContent = summary.paper_filled_count || 0;
    document.getElementById('d0-shadow-age').textContent =
      summary.source_age_p95_min == null ? 'n/a' : `${summary.source_age_p95_min}m`;
    document.getElementById('d0-shadow-stale').textContent = summary.stale_source_count || 0;
    document.getElementById('d0-shadow-pf').textContent = summary.pf == null ? 'n/a' : summary.pf;
    document.getElementById('d0-shadow-pnl').textContent =
      `$${Math.round(summary.net_pnl || 0)}`;

    table.innerHTML = candidates.length
      ? candidates.map(row => `
        <tr class="text-slate-300">
          <td class="p-2 font-mono text-slate-500">${(row.replay_ts || '').slice(5, 16)}</td>
          <td class="p-2">${row.city || ''}</td>
          <td class="p-2 font-mono">${row.bucket || ''}</td>
          <td class="p-2">${row.side || ''}</td>
          <td class="p-2">${row.candidate_class || ''}</td>
          <td class="p-2 text-right font-mono">${row.entry_price == null ? '' : Number(row.entry_price).toFixed(3)}</td>
          <td class="p-2 text-right font-mono">${row.observed_max_age_min == null ? '' : `${row.observed_max_age_min}m`}</td>
          <td class="p-2">${row.paper_status || ''}</td>
        </tr>
      `).join('')
      : '<tr><td colspan="8" class="p-3 text-center text-slate-500">No D-0 shadow candidates in the lookback.</td></tr>';
  } catch (err) {
    meta.textContent = 'D-0 shadow monitor unavailable';
    table.innerHTML = '<tr><td colspan="8" class="p-3 text-center text-red-400">Failed to load D-0 shadow monitor.</td></tr>';
  }
}
</script>
```

Add `loadD0ShadowMonitor();` to the existing initial dashboard refresh block.

- [ ] **Step 3: Smoke-check static references**

Run:

```bash
rg -n "d0-shadow-monitor|loadD0ShadowMonitor|d0-shadow-table" static/dashboard.html dashboard_v2_api.py
```

Expected: matches in both files.

- [ ] **Step 4: Commit**

```bash
git add static/dashboard.html
git commit -m "feat: add d0 shadow dashboard panel"
```

---

### Task 6: Ops Metrics and Alerts

**Files:**
- Modify: `v2/ops_monitor.py`
- Modify: `tests/test_ops_monitor.py`

- [ ] **Step 1: Add ops metric persistence test**

Append to `tests/test_ops_monitor.py`:

```python
def test_ops_metrics_persists_d0_shadow_fields(tmp_path, monkeypatch):
    import sqlite3

    from v2 import ops_monitor

    db_path = tmp_path / "trading.db"
    monkeypatch.setattr(ops_monitor, "TRADING_DB_PATH", str(db_path))
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ops_monitor._ensure_ops_schema(conn)
    ops_monitor._persist_metrics(
        conn,
        {
            "ts": "2026-05-10T18:00:00+00:00",
            "d0_shadow_candidates_24h": 3,
            "d0_shadow_paper_fills_24h": 2,
            "d0_shadow_source_age_p95_min": 28.0,
            "d0_shadow_stale_source_count": 0,
            "d0_shadow_settled_pf": 1.4,
            "d0_shadow_settled_net_pnl": 12.5,
        },
    )

    row = conn.execute("SELECT * FROM ops_metrics").fetchone()
    assert row["d0_shadow_candidates_24h"] == 3
    assert row["d0_shadow_paper_fills_24h"] == 2
    assert row["d0_shadow_source_age_p95_min"] == 28.0
    assert row["d0_shadow_settled_pf"] == 1.4
    conn.close()
```

- [ ] **Step 2: Run ops test to verify it fails**

Run:

```bash
uv run pytest tests/test_ops_monitor.py::test_ops_metrics_persists_d0_shadow_fields -v --override-ini addopts=''
```

Expected: FAIL because the new columns are missing.

- [ ] **Step 3: Add ops metric columns and collection**

In `v2/ops_monitor.py`, add these columns to the required-column map:

```python
"d0_shadow_candidates_24h": "INTEGER",
"d0_shadow_paper_fills_24h": "INTEGER",
"d0_shadow_source_age_p95_min": "REAL",
"d0_shadow_stale_source_count": "INTEGER",
"d0_shadow_settled_pf": "REAL",
"d0_shadow_settled_net_pnl": "REAL",
```

Add these fields to the persistence column list:

```python
"d0_shadow_candidates_24h",
"d0_shadow_paper_fills_24h",
"d0_shadow_source_age_p95_min",
"d0_shadow_stale_source_count",
"d0_shadow_settled_pf",
"d0_shadow_settled_net_pnl",
```

Add this helper near existing metric collectors:

```python
def _collect_d0_shadow_metrics(conn) -> dict:
    try:
        from wallet_analytics.d0_shadow_store import (
            compute_d0_shadow_summary,
            ensure_d0_shadow_schema,
        )

        ensure_d0_shadow_schema(conn)
        summary = compute_d0_shadow_summary(conn, hours=24)
        return {
            "d0_shadow_candidates_24h": summary["candidate_count"],
            "d0_shadow_paper_fills_24h": summary["paper_filled_count"],
            "d0_shadow_source_age_p95_min": summary["source_age_p95_min"],
            "d0_shadow_stale_source_count": summary["stale_source_count"],
            "d0_shadow_settled_pf": summary["pf"],
            "d0_shadow_settled_net_pnl": summary["net_pnl"],
        }
    except Exception as exc:
        log.warning("D0 shadow metrics unavailable: %s", exc)
        return {
            "d0_shadow_candidates_24h": 0,
            "d0_shadow_paper_fills_24h": 0,
            "d0_shadow_source_age_p95_min": None,
            "d0_shadow_stale_source_count": 0,
            "d0_shadow_settled_pf": None,
            "d0_shadow_settled_net_pnl": 0.0,
        }
```

In `collect_metrics`, after the trading DB connection is available, merge:

```python
metrics.update(_collect_d0_shadow_metrics(conn))
```

- [ ] **Step 4: Add alert thresholds**

Add warning thresholds where `_THRESHOLDS` is defined:

```python
"d0_shadow_stale_sources": {
    "field": "d0_shadow_stale_source_count",
    "level": "WARN",
    "condition": lambda v: v is not None and v > 0,
    "message": "D-0 shadow has stale observation sources",
},
"d0_shadow_source_age_p95": {
    "field": "d0_shadow_source_age_p95_min",
    "level": "WARN",
    "condition": lambda v: v is not None and v > 75,
    "message": "D-0 shadow source age p95 exceeds 75 minutes",
},
"d0_shadow_settled_pf_low": {
    "field": "d0_shadow_settled_pf",
    "level": "WARN",
    "condition": lambda v: v is not None and v < 1.0,
    "message": "D-0 shadow settled PF is below 1.0",
},
```

- [ ] **Step 5: Run ops tests**

Run:

```bash
uv run pytest tests/test_ops_monitor.py -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/ops_monitor.py tests/test_ops_monitor.py
git commit -m "feat: add d0 shadow ops metrics"
```

---

### Task 7: Docs and Recurring Commands

**Files:**
- Modify: `docs/STORIES.md`
- Modify: `docs/TODO.md`
- Modify: `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`

- [ ] **Step 1: Update D0N story table**

In `docs/STORIES.md`, add these rows under the D0N section:

```markdown
| D0N-6 Dedicated shadow/paper ledger | Planned in `2026-05-10-d0-shadow-paper-benchmark.md` | Persist D-0 weather-first candidates and paper fills in `d0_shadow_*` tables without writing `v2_orders` |
| D0N-7 Dashboard and ops monitor | Planned in `2026-05-10-d0-shadow-paper-benchmark.md` | Dashboard and ops metrics show D-0 source age, candidate count, paper fills, settled PF, and stale-source alerts |
| D0N-8 Dry-OMS bridge review gate | Deferred until shadow/paper gate passes | Existing `v2_orders mode='dry'` integration requires 10 active days of clean shadow/paper evidence and a separate approved plan |
```

- [ ] **Step 2: Update recurring analytics**

In `docs/TODO.md`, add these commands under D-0 recurring analytics:

```markdown
| Each active D-0 cycle | D-0 shadow/paper candidate run | `python -m scripts.run_d0_shadow_benchmark` | Writes only `d0_shadow_runs` and `d0_shadow_candidates`; no `v2_orders` writes |
| Daily after WU labels update | D-0 shadow settlement | `python -m scripts.settle_d0_shadow_benchmark` | Converts paper fills into settled PF/ROI evidence using finalized WU daily max |
| Daily ops review | D-0 dashboard monitor | `/api/d0-shadow-monitor` and dashboard D-0 Shadow Monitor panel | Review source p95 age, stale-source count, paper fills, settled PF, and Dallas/KDAL notes |
```

- [ ] **Step 3: Update research plan status**

In `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`, add this status row:

```markdown
| 2026-05-10 | Planned dedicated D-0 shadow/paper benchmark ledger before any dry-OMS bridge. | Benchmark writes to `d0_shadow_*` tables first; existing `v2_orders mode='dry'` integration is deferred until shadow/paper evidence passes explicit gates. |
```

- [ ] **Step 4: Verify docs references**

Run:

```bash
rg -n "d0_shadow|run_d0_shadow_benchmark|settle_d0_shadow_benchmark|v2_orders mode='dry'" docs/STORIES.md docs/TODO.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
```

Expected: matches in all three files.

- [ ] **Step 5: Commit**

```bash
git add docs/STORIES.md docs/TODO.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
git commit -m "docs: add d0 shadow paper benchmark plan"
```

---

### Task 8: Full Verification

**Files:**
- No new files

- [ ] **Step 1: Run focused D-0 benchmark tests**

Run:

```bash
uv run pytest tests/test_d0_shadow_store.py tests/test_d0_shadow_benchmark_cli.py tests/test_story18_diagnostics.py tests/test_ops_monitor.py -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 2: Run existing D-0 regression pack**

Run:

```bash
uv run pytest tests/test_d0_nowcast.py tests/test_d0_replay.py tests/test_probe_wu_intraday.py tests/test_d0_backtest.py tests/test_wallet_intelligence_report.py tests/test_d0_e2e.py tests/test_d0_shadow_store.py tests/test_d0_shadow_benchmark_cli.py -v --override-ini addopts=''
```

Expected: PASS.

- [ ] **Step 3: Run static safety checks**

Run:

```bash
rg -n "INSERT INTO v2_orders|UPDATE v2_orders|order_log|place_order|post_order|CLOB" wallet_analytics/d0_shadow_store.py scripts/run_d0_shadow_benchmark.py scripts/settle_d0_shadow_benchmark.py
```

Expected: no matches.

- [ ] **Step 4: Run lint on touched Python files**

Run:

```bash
uv run ruff check wallet_analytics/d0_shadow_store.py scripts/run_d0_shadow_benchmark.py scripts/settle_d0_shadow_benchmark.py tests/test_d0_shadow_store.py tests/test_d0_shadow_benchmark_cli.py dashboard_v2_api.py v2/ops_monitor.py tests/test_story18_diagnostics.py tests/test_ops_monitor.py
```

Expected: PASS.

- [ ] **Step 5: Run diff whitespace check**

Run:

```bash
git diff --check
```

Expected: no output.

- [ ] **Step 6: Run local real-DB smoke without settlement**

Run from `/Users/sabre/polymarket` after the branch is checked out or merged:

```bash
python -m scripts.run_d0_shadow_benchmark --trading-db-path data/trading.db --weather-db-path data/weather.db --market-db-path data/market_ts.db
```

Expected: stdout like `run_id=d0-shadow-YYYYMMDDTHHMMSSZ candidates=N inserted=M`, with `N >= 0`, `M >= 0`, and no new rows in `v2_orders`.

- [ ] **Step 7: Verify no D-0 OMS dry orders were created by the smoke**

Run:

```bash
sqlite3 data/trading.db "SELECT COUNT(*) FROM v2_orders WHERE lead_hours=0 AND mode='dry' AND ts >= datetime('now','-30 minutes');"
```

Expected: `0`.

- [ ] **Step 8: Final commit if verification required small fixes**

If verification required fixes, commit those files:

```bash
git add wallet_analytics/d0_shadow_store.py scripts/run_d0_shadow_benchmark.py scripts/settle_d0_shadow_benchmark.py dashboard_v2_api.py static/dashboard.html v2/ops_monitor.py tests/test_d0_shadow_store.py tests/test_d0_shadow_benchmark_cli.py tests/test_story18_diagnostics.py tests/test_ops_monitor.py docs/STORIES.md docs/TODO.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
git commit -m "fix: verify d0 shadow paper benchmark"
```

---

## Promotion Gate After This Plan

Do not bridge D-0 into existing `v2_orders mode='dry'` until all conditions are true:

| Gate | Required Evidence |
|---|---|
| Active shadow duration | At least 10 active D-0 market-days with `d0_shadow_*` rows |
| Paper sample | At least 20 paper-filled candidates |
| Source health | Zero stale-source critical alerts in the latest two daily runs |
| Settled performance | Settled PF `>= 1.0`, ROI `>= 0`, and no loss cluster above 35% |
| Dry-OMS bridge approval | Separate plan explicitly touching `v2/signal_engine.py`, `v2/oms.py`, and `v2_orders` with live-blocking tests |
