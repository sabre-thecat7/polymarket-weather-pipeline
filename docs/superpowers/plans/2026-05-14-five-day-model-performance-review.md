# Five-Day Model Performance Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an analytics-only review that measures OLS D0/D1 and XGB D0/D1/D2 performance across YES/NO, lead, edge bucket, price tier, city, source quality, and execution outcome after the five-day live run.

**Architecture:** Add one reusable reporting script that reads SQLite data read-only, computes normalized slices, and emits JSON plus markdown. Reuse existing D0 XGB and D1 YES lotto metrics where useful, but keep this report model-agnostic so it can compare OLS and XGB across D0/D1/D2. Do not touch OMS, routing, budgets, risk gates, or execution policy.

**Tech Stack:** Python 3.14, SQLite, existing `db_router`, existing `v2.config`, pytest.

---

## File Map

- Create: `scripts/report_model_performance_review.py`
  - Read-only analytics CLI.
  - Computes live/dry/shadow slices for OLS and XGB.
  - Emits JSON and markdown reports.
- Create: `tests/test_model_performance_review.py`
  - Unit tests for PF, edge buckets, lead buckets, tier buckets, and report rows.
- Modify: `docs/TODO.md`
  - Add recurring five-day daily review command and post-run review checklist.
- Output at runtime: `reports/model_performance_review_YYYYMMDD_HHMMSS.json`
- Output at runtime: `reports/model_performance_review_YYYYMMDD_HHMMSS.md`

## Task 1: Add Slice Helpers

**Files:**
- Create: `scripts/report_model_performance_review.py`
- Test: `tests/test_model_performance_review.py`

- [ ] **Step 1: Write failing helper tests**

Add this to `tests/test_model_performance_review.py`:

```python
from scripts.report_model_performance_review import (
    edge_bucket,
    lead_bucket,
    price_tier,
    profit_factor,
)


def test_profit_factor_handles_profit_loss_and_no_loss():
    assert profit_factor([10.0, -5.0, 2.5]) == 2.5
    assert profit_factor([1.0, 2.0]) == float("inf")
    assert profit_factor([0.0, 0.0]) is None
    assert profit_factor([-1.0, -2.0]) == 0.0


def test_slice_bucket_helpers():
    assert lead_bucket(0) == "D0"
    assert lead_bucket(18) == "D1"
    assert lead_bucket(36) == "D2"
    assert lead_bucket(72) == "D3+"

    assert edge_bucket(0.01) == "0-5%"
    assert edge_bucket(-0.07) == "5-10%"
    assert edge_bucket(0.12) == "10-15%"
    assert edge_bucket(-0.20) == "15%+"

    assert price_tier(0.04) == "lotto"
    assert price_tier(0.25) == "core"
    assert price_tier(0.65) == "expensive"
    assert price_tier(0.90) == "very_expensive"
```

- [ ] **Step 2: Run helper tests and confirm failure**

Run:

```bash
uv run pytest tests/test_model_performance_review.py -q --no-cov
```

Expected: fail because `scripts.report_model_performance_review` does not exist.

- [ ] **Step 3: Implement helpers**

Create `scripts/report_model_performance_review.py`:

```python
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import DB_PATHS  # noqa: E402

REPORTS_DIR = REPO_ROOT / "reports"
TERMINAL_STATUSES = {"filled", "closed", "resolved", "settled"}
WORKING_STATUSES = {"new", "sent", "acked", "partial", "open"}


def parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_label(value: Any, fallback: str = "unknown") -> str:
    label = str(value or "").strip()
    return label or fallback


def profit_factor(pnls: list[float]) -> float | None:
    gross_profit = sum(value for value in pnls if value > 0)
    gross_loss = abs(sum(value for value in pnls if value < 0))
    if gross_profit == 0 and gross_loss == 0:
        return None
    if gross_loss == 0:
        return float("inf") if gross_profit > 0 else None
    return round(gross_profit / gross_loss, 4)


def lead_bucket(lead_hours: Any) -> str:
    lead = safe_float(lead_hours, -1)
    if lead == 0:
        return "D0"
    if 0 < lead <= 24:
        return "D1"
    if 24 < lead <= 48:
        return "D2"
    if lead > 48:
        return "D3+"
    return "unknown"


def edge_bucket(edge: Any) -> str:
    value = abs(safe_float(edge, -1))
    if value < 0:
        return "unknown"
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def price_tier(price: Any) -> str:
    value = safe_float(price, -1)
    if value < 0:
        return "unknown"
    if value < 0.10:
        return "lotto"
    if value < 0.60:
        return "core"
    if value < 0.85:
        return "expensive"
    return "very_expensive"
```

- [ ] **Step 4: Run helper tests and confirm pass**

Run:

```bash
uv run pytest tests/test_model_performance_review.py -q --no-cov
```

Expected: pass.

- [ ] **Step 5: Commit helper layer**

Run:

```bash
git add scripts/report_model_performance_review.py tests/test_model_performance_review.py
git commit -m "feat: add model performance review slice helpers"
```

## Task 2: Read Orders, Positions, And Fills

**Files:**
- Modify: `scripts/report_model_performance_review.py`
- Modify: `tests/test_model_performance_review.py`

- [ ] **Step 1: Write failing data-loading test**

Append to `tests/test_model_performance_review.py`:

```python
import sqlite3

from scripts.report_model_performance_review import build_report_from_conn


def test_build_report_reads_order_position_and_fill_rows():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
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
            terminal_reason TEXT,
            reject_reason TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            model_variant TEXT
        );
        CREATE TABLE v2_positions (
            order_id INTEGER,
            status TEXT,
            pnl REAL,
            realized_pnl REAL,
            cost_basis REAL,
            mode TEXT
        );
        CREATE TABLE v2_fills (
            order_id INTEGER,
            shares_filled REAL,
            fill_price REAL
        );
        """
    )
    conn.execute(
        """
        INSERT INTO v2_orders VALUES
        (1, '2026-05-14T12:00:00+00:00', 'NYC', '2026-05-14', '70-71', 'YES',
         0.08, 4.0, 50.0, 0.06, 'xgb', 'filled', 'live', 0,
         'd0_xgb_running_max_limit_escalation', 'filled', NULL, 'metar', 10, 'xgb_base'),
        (2, '2026-05-14T12:01:00+00:00', 'NYC', '2026-05-15', '72-73', 'NO',
         0.65, 10.0, 15.38, -0.11, 'ols', 'filled', 'live', 18,
         'passive_limit', 'filled', NULL, 'metar', 10, 'ols_base')
        """
    )
    conn.execute("INSERT INTO v2_positions VALUES (1, 'closed', 6.0, 6.0, 4.0, 'live')")
    conn.execute("INSERT INTO v2_positions VALUES (2, 'closed', -3.0, -3.0, 10.0, 'live')")
    conn.execute("INSERT INTO v2_fills VALUES (1, 50.0, 0.08)")
    conn.execute("INSERT INTO v2_fills VALUES (2, 15.38, 0.65)")

    report = build_report_from_conn(
        conn,
        mode="live",
        windows_days=[7],
        now="2026-05-15T00:00:00+00:00",
    )

    assert report["summary"]["orders"] == 2
    assert report["summary"]["filled_orders"] == 2
    assert report["summary"]["total_pnl"] == 3.0
    assert report["summary"]["profit_factor"] == 2.0
    keys = {row["model"] + "|" + row["lead_bucket"] + "|" + row["side"] for row in report["slices"]}
    assert "xgb|D0|YES" in keys
    assert "ols|D1|NO" in keys
```

- [ ] **Step 2: Run test and confirm failure**

Run:

```bash
uv run pytest tests/test_model_performance_review.py::test_build_report_reads_order_position_and_fill_rows -q --no-cov
```

Expected: fail because `build_report_from_conn` does not exist.

- [ ] **Step 3: Implement report builder**

Append to `scripts/report_model_performance_review.py`:

```python
def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        [table],
    ).fetchone()
    return row is not None


def columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def select_column(cols: set[str], name: str, default: str = "NULL") -> str:
    return name if name in cols else f"{default} AS {name}"


def fetch_orders(conn: sqlite3.Connection, *, mode: str, cutoff: datetime) -> list[dict[str, Any]]:
    if not table_exists(conn, "v2_orders"):
        return []
    cols = columns(conn, "v2_orders")
    if "mode" not in cols:
        return []
    query = f"""
        SELECT
            id, created_at, city, market_date, bucket, side, price, size_usd,
            shares, edge, signal_source, status, mode, lead_hours, execution_algo,
            {select_column(cols, "terminal_reason")},
            {select_column(cols, "reject_reason")},
            {select_column(cols, "observed_max_source")},
            {select_column(cols, "observed_max_age_min")},
            {select_column(cols, "model_variant")}
        FROM v2_orders
        WHERE mode = ?
        ORDER BY created_at ASC
    """
    rows = []
    for row in conn.execute(query, [mode]).fetchall():
        item = dict(row)
        ts = parse_ts(item.get("created_at"))
        if ts is not None and ts >= cutoff:
            rows.append(item)
    return rows


def fetch_position_pnl(conn: sqlite3.Connection, order_ids: list[int], mode: str) -> dict[int, float]:
    if not order_ids or not table_exists(conn, "v2_positions"):
        return {}
    cols = columns(conn, "v2_positions")
    if "order_id" not in cols:
        return {}
    pnl_col = "realized_pnl" if "realized_pnl" in cols else "pnl" if "pnl" in cols else None
    if pnl_col is None:
        return {}
    placeholders = ",".join("?" for _ in order_ids)
    params: list[Any] = list(order_ids)
    where = [f"order_id IN ({placeholders})"]
    if "mode" in cols:
        where.append("mode = ?")
        params.append(mode)
    rows = conn.execute(
        f"""
        SELECT order_id, COALESCE(SUM({pnl_col}), 0) AS pnl
        FROM v2_positions
        WHERE {' AND '.join(where)}
        GROUP BY order_id
        """,
        params,
    ).fetchall()
    return {int(row["order_id"]): safe_float(row["pnl"]) for row in rows}


def fetch_fill_notional(conn: sqlite3.Connection, order_ids: list[int]) -> dict[int, float]:
    if not order_ids or not table_exists(conn, "v2_fills"):
        return {}
    cols = columns(conn, "v2_fills")
    if not {"order_id", "shares_filled", "fill_price"}.issubset(cols):
        return {}
    placeholders = ",".join("?" for _ in order_ids)
    rows = conn.execute(
        f"""
        SELECT order_id, COALESCE(SUM(shares_filled * fill_price), 0) AS notional
        FROM v2_fills
        WHERE order_id IN ({placeholders})
        GROUP BY order_id
        """,
        list(order_ids),
    ).fetchall()
    return {int(row["order_id"]): safe_float(row["notional"]) for row in rows}


def source_quality(source: Any, age_min: Any) -> str:
    source_label = safe_label(source, "")
    age = safe_float(age_min, 999999)
    if not source_label or age > 75:
        return "blocked"
    if source_label == "open_meteo_proxy":
        return "reduced"
    return "full"


def status_bucket(status: Any) -> str:
    value = safe_label(status).lower()
    if value in WORKING_STATUSES:
        return "working"
    if value in {"cancelled", "canceled"}:
        return "cancelled"
    if value == "rejected":
        return "rejected"
    if value in TERMINAL_STATUSES:
        return "filled"
    return value


def model_label(row: dict[str, Any]) -> str:
    source = safe_label(row.get("signal_source")).lower()
    if source in {"ols", "xgb"}:
        return source
    variant = safe_label(row.get("model_variant")).lower()
    if variant.startswith("xgb"):
        return "xgb"
    if variant.startswith("ols"):
        return "ols"
    return source


def row_dimensions(row: dict[str, Any], window: str) -> dict[str, str]:
    return {
        "window": window,
        "mode": safe_label(row.get("mode")),
        "model": model_label(row),
        "lead_bucket": lead_bucket(row.get("lead_hours")),
        "lead_hours_bucket": safe_label(row.get("lead_hours")),
        "side": safe_label(row.get("side")).upper(),
        "price_tier": price_tier(row.get("price")),
        "edge_bucket": edge_bucket(row.get("edge")),
        "city": safe_label(row.get("city")),
        "source_quality": source_quality(row.get("observed_max_source"), row.get("observed_max_age_min")),
        "status_bucket": status_bucket(row.get("status")),
    }


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [safe_float(row.get("_pnl")) for row in rows if row.get("_has_pnl")]
    filled = [row for row in rows if status_bucket(row.get("status")) == "filled"]
    working = [row for row in rows if status_bucket(row.get("status")) == "working"]
    cancelled = [row for row in rows if status_bucket(row.get("status")) == "cancelled"]
    rejected = [row for row in rows if status_bucket(row.get("status")) == "rejected"]
    notional_submitted = sum(safe_float(row.get("size_usd")) for row in rows)
    notional_filled = sum(safe_float(row.get("_fill_notional")) for row in rows)
    total_pnl = sum(pnls)
    gross_cost = sum(safe_float(row.get("size_usd")) for row in filled)
    reasons = Counter(
        safe_label(row.get("terminal_reason") or row.get("reject_reason"))
        for row in rows
        if safe_label(row.get("terminal_reason") or row.get("reject_reason"), "")
    )
    return {
        "orders": len(rows),
        "filled_orders": len(filled),
        "working_orders": len(working),
        "cancelled_orders": len(cancelled),
        "rejected_orders": len(rejected),
        "notional_submitted": round(notional_submitted, 2),
        "notional_filled": round(notional_filled, 2),
        "total_pnl": round(total_pnl, 2),
        "roi": round(total_pnl / gross_cost, 4) if gross_cost else None,
        "profit_factor": profit_factor(pnls),
        "win_rate": round(sum(1 for pnl in pnls if pnl > 0) / len(pnls), 4) if pnls else None,
        "avg_entry_price": round(sum(safe_float(row.get("price")) for row in rows) / len(rows), 4) if rows else None,
        "avg_fill_price": round(notional_filled / sum(safe_float(row.get("shares")) for row in filled), 4) if filled and sum(safe_float(row.get("shares")) for row in filled) else None,
        "cancel_rate": round(len(cancelled) / len(rows), 4) if rows else None,
        "reject_rate": round(len(rejected) / len(rows), 4) if rows else None,
        "top_reasons": dict(reasons.most_common(5)),
    }


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str,
    windows_days: list[int],
    now: str | datetime | None = None,
) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    now_dt = parse_ts(now) if isinstance(now, str) else now
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    max_window = max(windows_days)
    orders = fetch_orders(conn, mode=mode, cutoff=now_dt - timedelta(days=max_window))
    order_ids = [int(row["id"]) for row in orders if row.get("id") is not None]
    pnl_by_order = fetch_position_pnl(conn, order_ids, mode)
    fill_notional_by_order = fetch_fill_notional(conn, order_ids)
    for row in orders:
        order_id = int(row["id"])
        row["_pnl"] = pnl_by_order.get(order_id, 0.0)
        row["_has_pnl"] = order_id in pnl_by_order
        row["_fill_notional"] = fill_notional_by_order.get(order_id, 0.0)

    slices = []
    for window_days in windows_days:
        window_name = f"{window_days}d"
        cutoff = now_dt - timedelta(days=window_days)
        window_rows = [
            row for row in orders if (parse_ts(row.get("created_at")) or now_dt) >= cutoff
        ]
        grouped: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        for row in window_rows:
            dims = row_dimensions(row, window_name)
            key = tuple(dims[name] for name in dims)
            grouped[key].append(row)
        for rows in grouped.values():
            dims = row_dimensions(rows[0], window_name)
            slices.append({**dims, **summarize_rows(rows)})

    return {
        "generated_at": now_dt.isoformat(),
        "mode": mode,
        "windows_days": windows_days,
        "summary": summarize_rows(orders),
        "slices": sorted(
            slices,
            key=lambda row: (
                row["window"],
                row["model"],
                row["lead_bucket"],
                row["side"],
                row["edge_bucket"],
                row["price_tier"],
                row["city"],
            ),
        ),
    }
```

- [ ] **Step 4: Run data-loading test and confirm pass**

Run:

```bash
uv run pytest tests/test_model_performance_review.py::test_build_report_reads_order_position_and_fill_rows -q --no-cov
```

Expected: pass.

- [ ] **Step 5: Commit data layer**

Run:

```bash
git add scripts/report_model_performance_review.py tests/test_model_performance_review.py
git commit -m "feat: load model performance review data"
```

## Task 3: Add CLI And Markdown Output

**Files:**
- Modify: `scripts/report_model_performance_review.py`
- Modify: `tests/test_model_performance_review.py`

- [ ] **Step 1: Write failing markdown test**

Append to `tests/test_model_performance_review.py`:

```python
from scripts.report_model_performance_review import render_markdown


def test_render_markdown_includes_required_review_sections():
    report = {
        "generated_at": "2026-05-20T00:00:00+00:00",
        "mode": "live",
        "windows_days": [7],
        "summary": {
            "orders": 2,
            "filled_orders": 1,
            "total_pnl": 3.0,
            "profit_factor": 2.0,
            "top_reasons": {"filled": 1},
        },
        "slices": [
            {
                "window": "7d",
                "model": "xgb",
                "lead_bucket": "D0",
                "side": "YES",
                "edge_bucket": "5-10%",
                "price_tier": "lotto",
                "city": "NYC",
                "orders": 1,
                "filled_orders": 1,
                "total_pnl": 3.0,
                "profit_factor": 2.0,
                "roi": 0.3,
                "reject_rate": 0.0,
                "cancel_rate": 0.0,
            }
        ],
    }

    text = render_markdown(report)

    assert "# Model Performance Review" in text
    assert "## Summary" in text
    assert "## Top Slices" in text
    assert "xgb" in text
    assert "D0" in text
```

- [ ] **Step 2: Run markdown test and confirm failure**

Run:

```bash
uv run pytest tests/test_model_performance_review.py::test_render_markdown_includes_required_review_sections -q --no-cov
```

Expected: fail because `render_markdown` does not exist.

- [ ] **Step 3: Implement markdown and CLI**

Append to `scripts/report_model_performance_review.py`:

```python
def fmt(value: Any) -> str:
    if value is None:
        return "-"
    if value == float("inf"):
        return "inf"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# Model Performance Review",
        "",
        f"Generated: `{report['generated_at']}`",
        f"Mode: `{report['mode']}`",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Orders | {summary['orders']} |",
        f"| Filled orders | {summary['filled_orders']} |",
        f"| Total P&L | {fmt(summary['total_pnl'])} |",
        f"| PF | {fmt(summary['profit_factor'])} |",
        f"| ROI | {fmt(summary.get('roi'))} |",
        f"| Reject rate | {fmt(summary.get('reject_rate'))} |",
        f"| Cancel rate | {fmt(summary.get('cancel_rate'))} |",
        "",
        "## Top Reasons",
        "",
        "| Reason | Count |",
        "|---|---:|",
    ]
    for reason, count in summary.get("top_reasons", {}).items():
        lines.append(f"| {reason} | {count} |")

    lines.extend(
        [
            "",
            "## Top Slices",
            "",
            "| Window | Model | Lead | Side | Edge | Tier | City | Orders | Filled | P&L | PF | ROI | Reject | Cancel |",
            "|---|---|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    ranked = sorted(
        report["slices"],
        key=lambda row: (
            row.get("profit_factor") is None,
            -(row.get("total_pnl") or 0),
            -((row.get("filled_orders") or 0)),
        ),
    )
    for row in ranked[:80]:
        lines.append(
            "| {window} | {model} | {lead_bucket} | {side} | {edge_bucket} | {price_tier} | "
            "{city} | {orders} | {filled_orders} | {pnl} | {pf} | {roi} | {reject} | {cancel} |".format(
                window=row["window"],
                model=row["model"],
                lead_bucket=row["lead_bucket"],
                side=row["side"],
                edge_bucket=row["edge_bucket"],
                price_tier=row["price_tier"],
                city=row["city"],
                orders=row["orders"],
                filled_orders=row["filled_orders"],
                pnl=fmt(row["total_pnl"]),
                pf=fmt(row["profit_factor"]),
                roi=fmt(row.get("roi")),
                reject=fmt(row.get("reject_rate")),
                cancel=fmt(row.get("cancel_rate")),
            )
        )
    lines.append("")
    return "\n".join(lines)


def write_outputs(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"model_performance_review_{stamp}.json"
    md_path = output_dir / f"model_performance_review_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    md_path.write_text(render_markdown(report))
    return json_path, md_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Review OLS/XGB model performance by slice.")
    parser.add_argument("--mode", choices=["live", "dry"], default="live")
    parser.add_argument("--windows-days", default="7,15,30,60")
    parser.add_argument("--db", type=Path, default=DB_PATHS["trading"])
    parser.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("--json-only", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    windows_days = [int(part.strip()) for part in args.windows_days.split(",") if part.strip()]
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        report = build_report_from_conn(conn, mode=args.mode, windows_days=windows_days)
    finally:
        conn.close()

    json_path, md_path = write_outputs(report, args.output_dir)
    if args.json_only:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"Wrote JSON: {json_path}")
        print(f"Wrote markdown: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests and CLI smoke**

Run:

```bash
uv run pytest tests/test_model_performance_review.py -q --no-cov
uv run python -m scripts.report_model_performance_review --mode live --windows-days 7 --output-dir reports
```

Expected: tests pass and the CLI prints paths for JSON and markdown reports.

- [ ] **Step 5: Commit CLI**

Run:

```bash
git add scripts/report_model_performance_review.py tests/test_model_performance_review.py reports/model_performance_review_*.json reports/model_performance_review_*.md
git commit -m "feat: add model performance review report"
```

## Task 4: Add Recurring Review Instructions

**Files:**
- Modify: `docs/TODO.md`
- Test: `tests/test_model_performance_review.py`

- [ ] **Step 1: Add docs test**

Append to `tests/test_model_performance_review.py`:

```python
from pathlib import Path


def test_todo_documents_recurring_model_performance_review():
    text = Path("docs/TODO.md").read_text()
    assert "model performance review" in text.lower()
    assert "scripts.report_model_performance_review" in text
    assert "OLS D0/D1" in text
    assert "XGB D0/D1/D2" in text
```

- [ ] **Step 2: Run docs test and confirm failure**

Run:

```bash
uv run pytest tests/test_model_performance_review.py::test_todo_documents_recurring_model_performance_review -q --no-cov
```

Expected: fail until `docs/TODO.md` is updated.

- [ ] **Step 3: Update TODO**

Add this section to `docs/TODO.md`:

```markdown
## Recurring Model Performance Review

- Daily while live D0 XGB is running:
  - Run `uv run python -m scripts.health_check --post-restart`.
  - Run `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24`.
  - Run `uv run python -m scripts.report_model_performance_review --mode live --windows-days 7,15,30,60`.
- After the five-day run:
  - Review OLS D0/D1 and XGB D0/D1/D2.
  - Split by YES/NO, lead, edge bucket, price tier, city, and source quality.
  - Promote only slices with positive P&L, PF >= 1.5, enough fills, and no severe execution blocker.
  - Mark negative or execution-blocked slices as disable candidates in a dated report.
```

- [ ] **Step 4: Run docs test and confirm pass**

Run:

```bash
uv run pytest tests/test_model_performance_review.py::test_todo_documents_recurring_model_performance_review -q --no-cov
```

Expected: pass.

- [ ] **Step 5: Commit docs**

Run:

```bash
git add docs/TODO.md tests/test_model_performance_review.py
git commit -m "docs: add recurring model performance review"
```

## Task 5: Verification And Handoff

**Files:**
- Verify only.

- [ ] **Step 1: Run focused tests**

Run:

```bash
uv run pytest tests/test_model_performance_review.py tests/test_d0_xgb_running_max_metrics.py tests/test_d1_yes_lotto_metrics.py -q --no-cov
```

Expected: pass.

- [ ] **Step 2: Run full regression**

Run:

```bash
uv run pytest -q --no-cov
```

Expected: pass.

- [ ] **Step 3: Run live report smoke**

Run:

```bash
uv run python -m scripts.report_model_performance_review --mode live --windows-days 7,15,30,60 --output-dir reports
```

Expected: writes JSON and markdown report paths.

- [ ] **Step 4: Confirm live operational health**

Run:

```bash
uv run python -m scripts.health_check --post-restart
ps aux | rg -i 'python.*v2\\.main' | rg -v 'rg -i'
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2
```

Expected:

- Health check prints `Overall: GO`.
- Exactly one `python -m v2.main` process is present.
- D0 XGB metrics include filled or working live rows and no active ghost blocker.

- [ ] **Step 5: Commit final report artifact**

Run:

```bash
git add reports/model_performance_review_*.json reports/model_performance_review_*.md
git commit -m "reports: capture model performance review baseline"
```

## Review Output Standard

The final five-day review should summarize:

| What | Why | How |
|---|---|---|
| Best OLS D0/D1 slice | Decide if OLS deserves capital | PF, P&L, fills, edge bucket, tier |
| Best XGB D0/D1/D2 slice | Decide if XGB deserves capital | PF, P&L, fills, edge bucket, tier |
| Worst slice | Decide what to disable | Negative P&L or severe execution blocker |
| Execution quality | Separate model quality from fill quality | reject/cancel/fill rates and top reasons |
| Source quality | Avoid stale/proxy-driven false confidence | PF by source quality and observation age |
| Recommendation | Avoid guessing | scale/watch/disable labels with evidence |

## Self-Review

- Spec coverage: OLS D0/D1, XGB D0/D1/D2, YES/NO, lead, edge bucket, tier, PF, recurring analytics, and operational checks are covered.
- Placeholder scan: no placeholder tasks remain.
- Type consistency: helper names in tests match implementation names.
- Safety: plan is analytics-only and does not modify live trading behavior.
