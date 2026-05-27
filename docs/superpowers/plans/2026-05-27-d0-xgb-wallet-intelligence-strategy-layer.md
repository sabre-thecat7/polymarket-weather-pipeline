# D0 XGB Wallet-Intelligence Strategy Layer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a D0-only strategy layer that tags and optionally gates D0 XGB candidates using learned smart-wallet pattern context, without copying wallet trades.

**Architecture:** Add a pure wallet-pattern classifier, a read-only wallet pattern store, recurring analytics that compare model-only versus wallet-pattern-confirmed D0 XGB performance, and OMS metadata/gating hooks. Runtime live gating must be controlled by an explicit config mode so the first rollout can tag/shadow safely before strict live filtering is enabled.

**Tech Stack:** Python 3.14, SQLite sidecar DB `data/wallet_analytics/wallet_intel.sqlite`, V2 SQLite trading DB, Redis-backed V2 runtime, pytest, existing recurring analytics runner.

---

## File Structure

| File | Responsibility |
|---|---|
| `wallet_analytics/patterns.py` | Pure wallet-pattern feature extraction and label classification. No DB, no network, no order routing. |
| `wallet_analytics/strategy_layer.py` | Read-only sidecar/trading DB aggregation that maps D0 XGB candidates to wallet-pattern labels. |
| `scripts/report_d0_xgb_wallet_strategy_layer.py` | Recurring report comparing D0 XGB model-only, wallet-pattern-strong, neutral, avoid, and unknown slices. |
| `scripts/recurring_analytics.py` | Register daily wallet-strategy report and JSON companion output. |
| `v2/config.py` | Add wallet-pattern gate config, labels, and reject reason constants. |
| `v2/signal_engine.py` | Add signal schema columns and attach wallet-pattern metadata to D0 XGB signals when available. |
| `v2/oms.py` | Persist wallet-pattern metadata to orders and optionally reject live D0 XGB orders by configured wallet-pattern mode. |
| `docs/RECURRING_ANALYTICS.md` | Document the report frequency, green/action conditions, and clean-window interpretation. |
| `docs/OPS_COMMANDS.md` | Add the report to `/edge-analysis` interpretation and remind operators this is pattern learning, not copy trading. |
| `tests/test_wallet_patterns.py` | Unit tests for pure classifier behavior. |
| `tests/test_d0_xgb_wallet_strategy_layer_report.py` | SQLite-backed report tests. |
| `tests/test_v2_config.py` | Config and reject reason tests. |
| `tests/test_oms.py` | OMS metadata/gating tests. |
| `tests/test_recurring_analytics.py` | Recurring registration and docs tests. |
| `tests/test_e2e_d0_xgb_wallet_strategy_layer.py` | End-to-end dry/live gating behavior with fake DBs. |

---

### Task 1: Pure Wallet-Pattern Classifier

**Files:**
- Create: `wallet_analytics/patterns.py`
- Test: `tests/test_wallet_patterns.py`

- [ ] **Step 1: Write classifier tests**

Add `tests/test_wallet_patterns.py`:

```python
import pytest

from wallet_analytics.patterns import (
    WalletPatternInput,
    bucket_shape,
    classify_wallet_pattern,
    edge_bucket,
    price_band,
)


def test_price_band_labels_lotto_core_and_expensive():
    assert price_band(0.045) == "lotto"
    assert price_band(0.22) == "core"
    assert price_band(0.62) == "mid"
    assert price_band(0.78) == "expensive"
    assert price_band(0.91) == "very_expensive"


def test_edge_bucket_uses_absolute_edge():
    assert edge_bucket(0.031) == "0-5%"
    assert edge_bucket(-0.071) == "5-10%"
    assert edge_bucket(0.121) == "10-15%"
    assert edge_bucket(-0.22) == "15%+"


def test_bucket_shape_identifies_tail_thresholds():
    assert bucket_shape("≥33°C") == "upper_tail_threshold"
    assert bucket_shape("≤60") == "lower_tail_threshold"
    assert bucket_shape("30°C") == "exact_bucket"
    assert bucket_shape("60-61") == "range_bucket"


def test_strong_pattern_requires_sample_and_positive_pf():
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="NO",
            price=0.72,
            edge=-0.18,
            lead_hours=0,
            local_hour=14,
            hours_to_peak=1.5,
            observed_max_source="metar",
            observed_max_age_min=9.0,
            historical_count=22,
            historical_pf=1.8,
            historical_pnl=84.0,
            avoid_count=0,
        )
    )

    assert label.label == "wallet_pattern_strong"
    assert "historical_pf>=1.50" in label.reasons


def test_avoid_pattern_wins_over_strong_inputs():
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="YES",
            price=0.07,
            edge=0.18,
            lead_hours=0,
            local_hour=12,
            hours_to_peak=2.0,
            observed_max_source="iem_asos",
            observed_max_age_min=5.0,
            historical_count=30,
            historical_pf=2.1,
            historical_pnl=120.0,
            avoid_count=4,
        )
    )

    assert label.label == "wallet_pattern_avoid"
    assert "avoid_count>=3" in label.reasons


@pytest.mark.parametrize(
    ("count", "pf", "expected"),
    [
        (0, None, "wallet_pattern_unknown"),
        (5, 3.0, "wallet_pattern_unknown"),
        (12, 1.1, "wallet_pattern_neutral"),
    ],
)
def test_unknown_and_neutral_patterns(count, pf, expected):
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="NO",
            price=0.64,
            edge=-0.12,
            lead_hours=0,
            local_hour=13,
            hours_to_peak=2.0,
            observed_max_source="metar",
            observed_max_age_min=8.0,
            historical_count=count,
            historical_pf=pf,
            historical_pnl=0.0,
            avoid_count=0,
        )
    )

    assert label.label == expected
```

- [ ] **Step 2: Run the failing classifier tests**

Run:

```bash
uv run pytest tests/test_wallet_patterns.py -q
```

Expected: FAIL because `wallet_analytics.patterns` does not exist.

- [ ] **Step 3: Implement the pure classifier**

Create `wallet_analytics/patterns.py`:

```python
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

WalletPatternLabel = Literal[
    "wallet_pattern_strong",
    "wallet_pattern_neutral",
    "wallet_pattern_avoid",
    "wallet_pattern_unknown",
]

FULL_CONFIDENCE_SOURCES = {"wu_intraday", "iem_asos", "metar"}


@dataclass(frozen=True)
class WalletPatternInput:
    side: str
    price: float | None
    edge: float | None
    lead_hours: int | float | None
    local_hour: int | None
    hours_to_peak: float | None
    observed_max_source: str | None
    observed_max_age_min: float | None
    historical_count: int
    historical_pf: float | None
    historical_pnl: float
    avoid_count: int = 0


@dataclass(frozen=True)
class WalletPatternDecision:
    label: WalletPatternLabel
    reasons: tuple[str, ...]
    sample_count: int
    historical_pf: float | None
    historical_pnl: float


def _safe_float(value: object) -> float | None:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def price_band(price: float | None) -> str:
    value = _safe_float(price)
    if value is None:
        return "unknown"
    if value < 0.10:
        return "lotto"
    if value < 0.50:
        return "core"
    if value < 0.70:
        return "mid"
    if value < 0.85:
        return "expensive"
    return "very_expensive"


def edge_bucket(edge: float | None) -> str:
    value = _safe_float(edge)
    if value is None:
        return "unknown"
    value = abs(value)
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def bucket_shape(bucket: str | None) -> str:
    text = str(bucket or "").strip()
    if text.startswith("≥"):
        return "upper_tail_threshold"
    if text.startswith("≤"):
        return "lower_tail_threshold"
    if re.search(r"-?\d+\s*-\s*-?\d+", text):
        return "range_bucket"
    if re.search(r"-?\d+", text):
        return "exact_bucket"
    return "unknown"


def source_quality(observed_max_source: str | None, observed_max_age_min: float | None) -> str:
    source = str(observed_max_source or "").strip().lower()
    age = _safe_float(observed_max_age_min)
    if source not in FULL_CONFIDENCE_SOURCES:
        return "reduced"
    if age is None or age < 0 or age > 45:
        return "stale"
    return "fresh"


def classify_wallet_pattern(item: WalletPatternInput) -> WalletPatternDecision:
    reasons: list[str] = []
    if item.avoid_count >= 3:
        reasons.append("avoid_count>=3")
        return WalletPatternDecision(
            "wallet_pattern_avoid",
            tuple(reasons),
            item.historical_count,
            item.historical_pf,
            item.historical_pnl,
        )

    if item.historical_count < 10:
        reasons.append("historical_count<10")
        return WalletPatternDecision(
            "wallet_pattern_unknown",
            tuple(reasons),
            item.historical_count,
            item.historical_pf,
            item.historical_pnl,
        )

    pf = _safe_float(item.historical_pf)
    if pf is not None and pf >= 1.50 and item.historical_pnl > 0:
        reasons.append("historical_pf>=1.50")
        reasons.append("historical_pnl>0")
        return WalletPatternDecision(
            "wallet_pattern_strong",
            tuple(reasons),
            item.historical_count,
            pf,
            item.historical_pnl,
        )

    reasons.append("sample_present_without_strong_pf")
    return WalletPatternDecision(
        "wallet_pattern_neutral",
        tuple(reasons),
        item.historical_count,
        pf,
        item.historical_pnl,
    )
```

- [ ] **Step 4: Run classifier tests**

Run:

```bash
uv run pytest tests/test_wallet_patterns.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit classifier**

Run:

```bash
git add wallet_analytics/patterns.py tests/test_wallet_patterns.py
git commit -m "Add wallet pattern classifier"
```

---

### Task 2: Wallet Pattern Strategy Store

**Files:**
- Create: `wallet_analytics/strategy_layer.py`
- Test: `tests/test_wallet_strategy_layer.py`

- [ ] **Step 1: Write store tests**

Add `tests/test_wallet_strategy_layer.py`:

```python
import sqlite3

from wallet_analytics.strategy_layer import (
    CandidateKey,
    WalletStrategyStore,
    ensure_wallet_strategy_schema,
)


def _seed(conn: sqlite3.Connection) -> None:
    ensure_wallet_strategy_schema(conn)
    conn.executemany(
        """
        INSERT INTO wallet_pattern_results
        (city, side, lead_label, price_band, bucket_shape, source_quality,
         sample_count, gross_profit, gross_loss, pnl, avoid_count, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("Toronto", "NO", "D-0", "expensive", "exact_bucket", "fresh", 24, 90, 40, 50, 0, "2026-05-27T00:00:00+00:00"),
            ("Toronto", "YES", "D-0", "lotto", "upper_tail_threshold", "fresh", 8, 0, 0, 0, 0, "2026-05-27T00:00:00+00:00"),
            ("London", "YES", "D-0", "lotto", "exact_bucket", "fresh", 20, 10, 80, -70, 4, "2026-05-27T00:00:00+00:00"),
        ],
    )
    conn.commit()


def test_strategy_store_labels_strong_pattern():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _seed(conn)
    store = WalletStrategyStore(conn)

    decision = store.classify(
        CandidateKey(
            city="Toronto",
            side="NO",
            bucket="27°C",
            price=0.78,
            edge=-0.16,
            lead_hours=0,
            local_hour=13,
            hours_to_peak=2.0,
            observed_max_source="metar",
            observed_max_age_min=10.0,
        )
    )

    assert decision.label == "wallet_pattern_strong"
    assert decision.sample_count == 24
    assert decision.historical_pf == 2.25


def test_strategy_store_labels_unknown_when_sample_is_small():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _seed(conn)
    store = WalletStrategyStore(conn)

    decision = store.classify(
        CandidateKey(
            city="Toronto",
            side="YES",
            bucket="≥30°C",
            price=0.04,
            edge=0.18,
            lead_hours=0,
            local_hour=12,
            hours_to_peak=2.0,
            observed_max_source="iem_asos",
            observed_max_age_min=6.0,
        )
    )

    assert decision.label == "wallet_pattern_unknown"


def test_strategy_store_labels_avoid_when_bad_pattern_repeats():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _seed(conn)
    store = WalletStrategyStore(conn)

    decision = store.classify(
        CandidateKey(
            city="London",
            side="YES",
            bucket="13°C",
            price=0.06,
            edge=0.17,
            lead_hours=0,
            local_hour=11,
            hours_to_peak=2.0,
            observed_max_source="metar",
            observed_max_age_min=7.0,
        )
    )

    assert decision.label == "wallet_pattern_avoid"
```

- [ ] **Step 2: Run store tests to verify failure**

Run:

```bash
uv run pytest tests/test_wallet_strategy_layer.py -q
```

Expected: FAIL because `wallet_analytics.strategy_layer` does not exist.

- [ ] **Step 3: Implement read-only strategy store**

Create `wallet_analytics/strategy_layer.py`:

```python
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from wallet_analytics.patterns import (
    WalletPatternDecision,
    WalletPatternInput,
    bucket_shape,
    classify_wallet_pattern,
    price_band,
    source_quality,
)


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
    value = float(lead_hours)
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
            PRIMARY KEY (city, side, lead_label, price_band, bucket_shape, source_quality)
        )
        """
    )
    conn.commit()


class WalletStrategyStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row

    def classify(self, candidate: CandidateKey) -> WalletPatternDecision:
        band = price_band(candidate.price)
        shape = bucket_shape(candidate.bucket)
        quality = source_quality(candidate.observed_max_source, candidate.observed_max_age_min)
        row = self.conn.execute(
            """
            SELECT sample_count, gross_profit, gross_loss, pnl, avoid_count
            FROM wallet_pattern_results
            WHERE city = ?
              AND side = ?
              AND lead_label = ?
              AND price_band = ?
              AND bucket_shape = ?
              AND source_quality = ?
            """,
            (
                candidate.city,
                candidate.side.upper(),
                lead_label(candidate.lead_hours),
                band,
                shape,
                quality,
            ),
        ).fetchone()
        if row is None:
            return classify_wallet_pattern(
                WalletPatternInput(
                    side=candidate.side,
                    price=candidate.price,
                    edge=candidate.edge,
                    lead_hours=candidate.lead_hours,
                    local_hour=candidate.local_hour,
                    hours_to_peak=candidate.hours_to_peak,
                    observed_max_source=candidate.observed_max_source,
                    observed_max_age_min=candidate.observed_max_age_min,
                    historical_count=0,
                    historical_pf=None,
                    historical_pnl=0.0,
                    avoid_count=0,
                )
            )
        gross_profit = float(row["gross_profit"] or 0.0)
        gross_loss = float(row["gross_loss"] or 0.0)
        historical_pf = gross_profit / gross_loss if gross_loss > 0 else None
        return classify_wallet_pattern(
            WalletPatternInput(
                side=candidate.side,
                price=candidate.price,
                edge=candidate.edge,
                lead_hours=candidate.lead_hours,
                local_hour=candidate.local_hour,
                hours_to_peak=candidate.hours_to_peak,
                observed_max_source=candidate.observed_max_source,
                observed_max_age_min=candidate.observed_max_age_min,
                historical_count=int(row["sample_count"] or 0),
                historical_pf=historical_pf,
                historical_pnl=float(row["pnl"] or 0.0),
                avoid_count=int(row["avoid_count"] or 0),
            )
        )
```

- [ ] **Step 4: Run strategy store tests**

Run:

```bash
uv run pytest tests/test_wallet_strategy_layer.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit strategy store**

Run:

```bash
git add wallet_analytics/strategy_layer.py tests/test_wallet_strategy_layer.py
git commit -m "Add wallet strategy pattern store"
```

---

### Task 3: Wallet Strategy Recurring Report

**Files:**
- Create: `scripts/report_d0_xgb_wallet_strategy_layer.py`
- Test: `tests/test_d0_xgb_wallet_strategy_layer_report.py`

- [ ] **Step 1: Write report tests**

Add `tests/test_d0_xgb_wallet_strategy_layer_report.py`:

```python
import sqlite3

from scripts.report_d0_xgb_wallet_strategy_layer import build_report_from_conn
from wallet_analytics.strategy_layer import ensure_wallet_strategy_schema


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            mode TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            lead_hours INTEGER,
            price REAL,
            edge REAL,
            signal_source TEXT,
            model_variant TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            order_action TEXT,
            execution_algo TEXT,
            status TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            status TEXT,
            mode TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            pnl REAL,
            created_at TEXT
        );
        """
    )
    ensure_wallet_strategy_schema(conn)


def test_report_groups_model_only_and_wallet_pattern_slices():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _schema(conn)
    conn.execute(
        """
        INSERT INTO wallet_pattern_results
        VALUES ('Toronto','NO','D-0','expensive','exact_bucket','fresh',20,80,40,40,0,'2026-05-27T00:00:00+00:00')
        """
    )
    conn.execute(
        """
        INSERT INTO v2_orders
        VALUES (1,'2026-05-27T00:00:00+00:00','live','Toronto','2026-05-27','27°C','NO',0,0.76,-0.16,'xgb','xgb_base','metar',5.0,'BUY','d0_xgb_running_max_limit_escalation','filled')
        """
    )
    conn.execute(
        """
        INSERT INTO v2_positions
        VALUES (1,1,'closed','live','Toronto','2026-05-27','27°C','NO',0.76,10,7.6,'d0_xgb_no_fixed_tp',4.2,'2026-05-27T00:01:00+00:00')
        """
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["summary"]["closed"] == 1
    assert report["summary"]["pnl"] == 4.2
    assert report["by_wallet_pattern"][0]["value"] == "wallet_pattern_strong"
    assert report["by_wallet_pattern"][0]["pf"] == "inf"


def test_report_marks_missing_pattern_as_unknown():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _schema(conn)
    conn.execute(
        """
        INSERT INTO v2_orders
        VALUES (1,'2026-05-27T00:00:00+00:00','live','London','2026-05-27','15°C','YES',0,0.04,0.18,'xgb','xgb_base','metar',5.0,'BUY','d0_xgb_running_max_limit_escalation','filled')
        """
    )
    conn.execute(
        """
        INSERT INTO v2_positions
        VALUES (1,1,'closed','live','London','2026-05-27','15°C','YES',0.04,100,4.0,'d0_xgb_yes_lotto_fixed_tp',-4.0,'2026-05-27T00:01:00+00:00')
        """
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-28T00:00:00+00:00",
    )

    assert report["by_wallet_pattern"][0]["value"] == "wallet_pattern_unknown"
    assert report["by_wallet_pattern"][0]["pnl"] == -4.0
```

- [ ] **Step 2: Run report tests to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_wallet_strategy_layer_report.py -q
```

Expected: FAIL because report module does not exist.

- [ ] **Step 3: Implement report module**

Create `scripts/report_d0_xgb_wallet_strategy_layer.py` with:

```python
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from db_router import get_conn
from wallet_analytics.strategy_layer import CandidateKey, WalletStrategyStore


def _parse_now(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _pf(values: list[float]) -> float | str | None:
    gross_profit = sum(value for value in values if value > 0)
    gross_loss = -sum(value for value in values if value < 0)
    if gross_loss > 0:
        return round(gross_profit / gross_loss, 3)
    if gross_profit > 0:
        return "inf"
    return None


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [row for row in rows if str(row.get("status") or "").lower() == "closed"]
    pnl_values = [float(row.get("pnl") or 0.0) for row in closed]
    cost = sum(float(row.get("cost_basis") or 0.0) for row in closed)
    return {
        "orders": len(rows),
        "closed": len(closed),
        "open": sum(1 for row in rows if str(row.get("status") or "").lower() == "open"),
        "pnl": round(sum(pnl_values), 2),
        "pf": _pf(pnl_values),
        "cost_basis": round(cost, 2),
        "roi": round(sum(pnl_values) / cost, 3) if cost else None,
    }


def _group(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get(field) or "unknown")].append(row)
    output = []
    for value, items in grouped.items():
        item = _summary(items)
        item["value"] = value
        output.append(item)
    return sorted(output, key=lambda item: (item["pnl"], item["closed"]), reverse=True)


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    cutoff = (_parse_now(now) - timedelta(hours=hours)).isoformat()
    store = WalletStrategyStore(conn)
    rows = [
        dict(row)
        for row in conn.execute(
            """
            SELECT
                p.id AS position_id,
                p.status,
                p.pnl,
                p.cost_basis,
                p.exit_strategy,
                p.created_at,
                o.city,
                o.market_date,
                o.bucket,
                o.side,
                o.lead_hours,
                o.price,
                o.edge,
                o.signal_source,
                o.model_variant,
                o.observed_max_source,
                o.observed_max_age_min
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.mode = ?
              AND p.created_at >= ?
              AND COALESCE(o.order_action, 'BUY') = 'BUY'
              AND o.signal_source = 'xgb'
              AND o.lead_hours = 0
            """,
            (mode, cutoff),
        )
    ]
    for row in rows:
        decision = store.classify(
            CandidateKey(
                city=str(row["city"]),
                side=str(row["side"]),
                bucket=str(row["bucket"]),
                price=row["price"],
                edge=row["edge"],
                lead_hours=row["lead_hours"],
                local_hour=None,
                hours_to_peak=None,
                observed_max_source=row["observed_max_source"],
                observed_max_age_min=row["observed_max_age_min"],
            )
        )
        row["wallet_pattern_label"] = decision.label
        row["wallet_pattern_sample_count"] = decision.sample_count
        row["wallet_pattern_pf"] = decision.historical_pf

    return {
        "generated_at": _parse_now(now).isoformat(),
        "mode": mode,
        "hours": hours,
        "summary": _summary(rows),
        "by_wallet_pattern": _group(rows, "wallet_pattern_label"),
        "by_side": _group(rows, "side"),
        "by_city": _group(rows, "city")[:25],
        "by_source": _group(rows, "observed_max_source"),
    }


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# D0 XGB Wallet Strategy Layer",
        "",
        f"Generated: `{report['generated_at']}`",
        f"Mode: `{report['mode']}`",
        f"Hours: `{report['hours']}`",
        "",
        "## Summary",
        "",
        "| orders | closed | open | pnl | pf | roi |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    summary = report["summary"]
    lines.append(
        f"| {summary['orders']} | {summary['closed']} | {summary['open']} | "
        f"{summary['pnl']} | {summary['pf']} | {summary['roi']} |"
    )
    for section in ("by_wallet_pattern", "by_side", "by_source", "by_city"):
        lines.extend(["", f"## {section}", "", "| value | orders | closed | pnl | pf |", "|---|---:|---:|---:|---:|"])
        for row in report[section]:
            lines.append(f"| {row['value']} | {row['orders']} | {row['closed']} | {row['pnl']} | {row['pf']} |")
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", default="live")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=["json", "md"], default="md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    conn = get_conn("trading")
    try:
        report = build_report_from_conn(conn, mode=args.mode, hours=args.hours)
    finally:
        conn.close()
    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_markdown(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run report tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_wallet_strategy_layer_report.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit report**

Run:

```bash
git add scripts/report_d0_xgb_wallet_strategy_layer.py tests/test_d0_xgb_wallet_strategy_layer_report.py
git commit -m "Add D0 XGB wallet strategy report"
```

---

### Task 4: Recurring Analytics Registration and Docs

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Test: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Add recurring analytics test**

Append to `tests/test_recurring_analytics.py`:

```python
def test_d0_xgb_wallet_strategy_layer_report_registered():
    reports = {report.name: report for report in REPORTS}

    report = reports["d0_xgb_wallet_strategy_layer_daily"]

    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert "scripts.report_d0_xgb_wallet_strategy_layer" in " ".join(report.command)
    assert "--mode live" in " ".join(report.command)
    assert len(report.companion_outputs) == 1
    companion = report.companion_outputs[0]
    assert companion.name == "d0_xgb_wallet_strategy_layer_daily_json"
    assert companion.output_format == "json"
    assert "scripts.report_d0_xgb_wallet_strategy_layer" in " ".join(companion.command)


def test_recurring_docs_describe_wallet_strategy_layer():
    text = Path("docs/RECURRING_ANALYTICS.md").read_text(encoding="utf-8")

    assert "D0 XGB wallet strategy layer" in text
    assert "pattern learning, not copy trading" in text
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py::test_d0_xgb_wallet_strategy_layer_report_registered tests/test_recurring_analytics.py::test_recurring_docs_describe_wallet_strategy_layer -q
```

Expected: FAIL because the report is not registered and docs do not mention it.

- [ ] **Step 3: Register report**

Add this `RecurringReport` in `scripts/recurring_analytics.py` after `d0_xgb_tp_vs_hold_daily`:

```python
    RecurringReport(
        name="d0_xgb_wallet_strategy_layer_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_wallet_strategy_layer",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose=(
            "D0 XGB model-only versus wallet-pattern-confirmed strategy review; "
            "pattern learning, not copy trading."
        ),
        companion_outputs=(
            CompanionOutput(
                name="d0_xgb_wallet_strategy_layer_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_xgb_wallet_strategy_layer",
                    "--mode",
                    "live",
                    "--hours",
                    "24",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
    ),
```

- [ ] **Step 4: Update recurring docs**

In `docs/RECURRING_ANALYTICS.md`, add a daily row after `D0 XGB TP vs hold`:

```markdown
| Daily | D0 XGB wallet strategy layer | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_wallet_strategy_layer_daily` | `reports/recurring/daily/d0_xgb_wallet_strategy_layer_daily/` and paired JSON under `reports/recurring/daily/d0_xgb_wallet_strategy_layer_daily_json/` | Pattern learning, not copy trading; compare D0 XGB model-only, wallet-pattern-strong, neutral, avoid, and unknown slices by PF, PnL, side, city, source, tier, and edge bucket |
```

In `docs/OPS_COMMANDS.md`, add this command under `/edge-analysis`:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_wallet_strategy_layer_daily
```

Add this interpretation row:

```markdown
| D0 XGB wallet strategy layer | Shows whether wallet-learned strategy patterns improve D0 XGB selection without copying wallets | Use `d0_xgb_wallet_strategy_layer_daily`; compare wallet-pattern-strong, neutral, avoid, unknown, and model-only slices before changing live gates |
```

- [ ] **Step 5: Run recurring analytics tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit recurring analytics registration**

Run:

```bash
git add scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_recurring_analytics.py
git commit -m "Register D0 XGB wallet strategy analytics"
```

---

### Task 5: Signal and Order Metadata Columns

**Files:**
- Modify: `v2/signal_engine.py`
- Modify: `v2/oms.py`
- Test: `tests/test_oms.py`

- [ ] **Step 1: Add schema test**

Append to `tests/test_oms.py`:

```python
def test_oms_schema_adds_wallet_pattern_metadata(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())

    OMS(redis=_Redis(), mode="live")

    columns = {row[1] for row in raw.execute("PRAGMA table_info(v2_orders)").fetchall()}
    assert "wallet_pattern_label" in columns
    assert "wallet_pattern_reasons" in columns
    assert "wallet_pattern_sample_count" in columns
    assert "wallet_pattern_pf" in columns
```

- [ ] **Step 2: Run schema test to verify failure**

Run:

```bash
uv run pytest tests/test_oms.py::test_oms_schema_adds_wallet_pattern_metadata -q
```

Expected: FAIL because the columns are missing.

- [ ] **Step 3: Add signal schema columns**

In `v2/signal_engine.py`, extend the `CREATE TABLE IF NOT EXISTS v2_signals` schema with:

```sql
    wallet_pattern_label TEXT,
    wallet_pattern_reasons TEXT,
    wallet_pattern_sample_count INTEGER,
    wallet_pattern_pf REAL,
```

Extend the migration list with:

```python
"ALTER TABLE v2_signals ADD COLUMN wallet_pattern_label TEXT",
"ALTER TABLE v2_signals ADD COLUMN wallet_pattern_reasons TEXT",
"ALTER TABLE v2_signals ADD COLUMN wallet_pattern_sample_count INTEGER",
"ALTER TABLE v2_signals ADD COLUMN wallet_pattern_pf REAL",
```

Extend signal insert column/value lists in the main `INSERT INTO v2_signals` path with:

```python
s.get("wallet_pattern_label"),
s.get("wallet_pattern_reasons"),
s.get("wallet_pattern_sample_count"),
s.get("wallet_pattern_pf"),
```

- [ ] **Step 4: Add order schema columns**

In `v2/oms.py`, extend schema migrations where optional `v2_orders` columns are added:

```python
("wallet_pattern_label", "TEXT"),
("wallet_pattern_reasons", "TEXT"),
("wallet_pattern_sample_count", "INTEGER"),
("wallet_pattern_pf", "REAL"),
```

In order payload construction, include:

```python
"wallet_pattern_label": signal.get("wallet_pattern_label"),
"wallet_pattern_reasons": signal.get("wallet_pattern_reasons"),
"wallet_pattern_sample_count": signal.get("wallet_pattern_sample_count"),
"wallet_pattern_pf": signal.get("wallet_pattern_pf"),
```

In the `INSERT INTO v2_orders` column/value list, persist those four fields.

- [ ] **Step 5: Run schema test**

Run:

```bash
uv run pytest tests/test_oms.py::test_oms_schema_adds_wallet_pattern_metadata -q
```

Expected: PASS.

- [ ] **Step 6: Commit metadata schema**

Run:

```bash
git add v2/signal_engine.py v2/oms.py tests/test_oms.py
git commit -m "Persist wallet pattern metadata on D0 XGB orders"
```

---

### Task 6: D0 XGB Wallet-Pattern Gate

**Files:**
- Modify: `v2/config.py`
- Modify: `v2/oms.py`
- Test: `tests/test_v2_config.py`
- Test: `tests/test_oms.py`

- [ ] **Step 1: Add config tests**

Append to `tests/test_v2_config.py`:

```python
def test_d0_xgb_wallet_pattern_reject_reason_shadow_by_default():
    from v2 import config as v2cfg

    assert v2cfg.V2_D0_XGB_WALLET_PATTERN_MODE == "shadow"
    assert (
        v2cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_unknown")
        is None
    )


def test_d0_xgb_wallet_pattern_reject_reason_strict(monkeypatch):
    import importlib

    monkeypatch.setenv("V2_D0_XGB_WALLET_PATTERN_MODE", "strict")
    import v2.config as cfg

    cfg = importlib.reload(cfg)

    assert cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_strong") is None
    assert cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_neutral") is None
    assert (
        cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_unknown")
        == "d0_xgb_wallet_pattern_unknown"
    )
    assert (
        cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_avoid")
        == "d0_xgb_wallet_pattern_avoid"
    )
```

- [ ] **Step 2: Run config tests to verify failure**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_d0_xgb_wallet_pattern_reject_reason_shadow_by_default tests/test_v2_config.py::test_d0_xgb_wallet_pattern_reject_reason_strict -q
```

Expected: FAIL because config values do not exist.

- [ ] **Step 3: Add config mode and reject helper**

In `v2/config.py`, add near D0 XGB config:

```python
V2_D0_XGB_WALLET_PATTERN_MODE = os.environ.get(
    "V2_D0_XGB_WALLET_PATTERN_MODE",
    "shadow",
).strip().lower()
if V2_D0_XGB_WALLET_PATTERN_MODE not in {"shadow", "strict"}:
    raise ValueError("V2_D0_XGB_WALLET_PATTERN_MODE must be 'shadow' or 'strict'")

V2_D0_XGB_WALLET_PATTERN_UNKNOWN_REJECT_REASON = "d0_xgb_wallet_pattern_unknown"
V2_D0_XGB_WALLET_PATTERN_AVOID_REJECT_REASON = "d0_xgb_wallet_pattern_avoid"


def d0_xgb_wallet_pattern_reject_reason(label: str | None) -> str | None:
    if V2_D0_XGB_WALLET_PATTERN_MODE != "strict":
        return None
    normalized = str(label or "").strip().lower()
    if normalized == "wallet_pattern_avoid":
        return V2_D0_XGB_WALLET_PATTERN_AVOID_REJECT_REASON
    if normalized in {"wallet_pattern_strong", "wallet_pattern_neutral"}:
        return None
    return V2_D0_XGB_WALLET_PATTERN_UNKNOWN_REJECT_REASON
```

- [ ] **Step 4: Add OMS gate tests**

Append to `tests/test_oms.py`:

```python
def test_d0_xgb_wallet_pattern_gate_blocks_avoid(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    oms = OMS(exchange=None, mode="live")
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict")

    reason = oms._d0_xgb_wallet_pattern_reject_reason(
        {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "wallet_pattern_label": "wallet_pattern_avoid",
        }
    )

    assert reason == "d0_xgb_wallet_pattern_avoid"


def test_d0_xgb_wallet_pattern_gate_allows_strong(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    oms = OMS(exchange=None, mode="live")
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict")

    reason = oms._d0_xgb_wallet_pattern_reject_reason(
        {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "wallet_pattern_label": "wallet_pattern_strong",
        }
    )

    assert reason is None
```

- [ ] **Step 5: Implement OMS gate helper and call site**

In `v2/oms.py`, add:

```python
    def _d0_xgb_wallet_pattern_reject_reason(self, signal: dict) -> str | None:
        if self.mode != "live":
            return None
        if not self._is_d0_xgb_signal_intent(signal):
            return None
        return v2cfg.d0_xgb_wallet_pattern_reject_reason(
            signal.get("wallet_pattern_label")
        )
```

In the live BUY rejection path, after base D0 XGB source/edge gates and before CLOB placement, call:

```python
wallet_pattern_reject = self._d0_xgb_wallet_pattern_reject_reason(signal)
if wallet_pattern_reject:
    return wallet_pattern_reject
```

Place this in the same area that returns other D0 XGB reject reasons so the row is logged as a rejected order with the correct reason.

- [ ] **Step 6: Run config and OMS tests**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_d0_xgb_wallet_pattern_reject_reason_shadow_by_default tests/test_v2_config.py::test_d0_xgb_wallet_pattern_reject_reason_strict tests/test_oms.py::test_d0_xgb_wallet_pattern_gate_blocks_avoid tests/test_oms.py::test_d0_xgb_wallet_pattern_gate_allows_strong -q
```

Expected: PASS.

- [ ] **Step 7: Commit wallet-pattern gate**

Run:

```bash
git add v2/config.py v2/oms.py tests/test_v2_config.py tests/test_oms.py
git commit -m "Add configurable D0 XGB wallet pattern gate"
```

---

### Task 7: Attach Pattern Metadata to D0 XGB Signals

**Files:**
- Modify: `v2/signal_engine.py`
- Test: `tests/test_e2e_d0_xgb_wallet_strategy_layer.py`

- [ ] **Step 1: Write e2e metadata test**

Create `tests/test_e2e_d0_xgb_wallet_strategy_layer.py`:

```python
def test_d0_xgb_signal_carries_wallet_pattern_metadata():
    signal = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "city": "Toronto",
        "market_date": "2026-05-27",
        "bucket": "27°C",
        "side": "NO",
        "price": 0.78,
        "edge": -0.16,
        "observed_max_source": "metar",
        "observed_max_age_min": 8.0,
    }

    from v2.signal_engine import attach_wallet_pattern_metadata

    tagged = attach_wallet_pattern_metadata(
        signal,
        label="wallet_pattern_strong",
        reasons=("historical_pf>=1.50",),
        sample_count=22,
        historical_pf=1.75,
    )

    assert tagged["wallet_pattern_label"] == "wallet_pattern_strong"
    assert tagged["wallet_pattern_reasons"] == "historical_pf>=1.50"
    assert tagged["wallet_pattern_sample_count"] == 22
    assert tagged["wallet_pattern_pf"] == 1.75
```

- [ ] **Step 2: Run e2e metadata test to verify failure**

Run:

```bash
uv run pytest tests/test_e2e_d0_xgb_wallet_strategy_layer.py -q
```

Expected: FAIL because `attach_wallet_pattern_metadata` does not exist.

- [ ] **Step 3: Implement metadata helper**

In `v2/signal_engine.py`, add a pure helper near other D0 helper functions:

```python
def attach_wallet_pattern_metadata(
    signal: dict,
    *,
    label: str,
    reasons: tuple[str, ...],
    sample_count: int,
    historical_pf: float | None,
) -> dict:
    tagged = dict(signal)
    tagged["wallet_pattern_label"] = label
    tagged["wallet_pattern_reasons"] = ",".join(reasons)
    tagged["wallet_pattern_sample_count"] = int(sample_count)
    tagged["wallet_pattern_pf"] = historical_pf
    return tagged
```

Wire the helper into the D0 XGB signal path after observed max metadata is attached. Use `WalletStrategyStore` only when a read-only connection can be opened. If the store cannot classify a signal, attach `wallet_pattern_unknown` with reason `wallet_pattern_store_unavailable` instead of blocking signal generation.

The classification call should use:

```python
CandidateKey(
    city=str(signal.get("city") or ""),
    side=str(signal.get("side") or ""),
    bucket=str(signal.get("bucket") or ""),
    price=signal.get("price"),
    edge=signal.get("edge"),
    lead_hours=signal.get("lead_hours"),
    local_hour=signal.get("local_hour"),
    hours_to_peak=signal.get("hours_to_peak"),
    observed_max_source=signal.get("observed_max_source"),
    observed_max_age_min=signal.get("observed_max_age_min"),
)
```

- [ ] **Step 4: Run e2e metadata test**

Run:

```bash
uv run pytest tests/test_e2e_d0_xgb_wallet_strategy_layer.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit signal metadata attachment**

Run:

```bash
git add v2/signal_engine.py tests/test_e2e_d0_xgb_wallet_strategy_layer.py
git commit -m "Attach wallet pattern metadata to D0 XGB signals"
```

---

### Task 8: Dashboard/Operator Labels

**Files:**
- Modify: `dashboard_v2_api.py`
- Test: `tests/test_d0_xgb_running_max_dashboard.py`

- [ ] **Step 1: Add dashboard test**

Add this test to `tests/test_d0_xgb_running_max_dashboard.py`:

```python
def test_wallet_pattern_display_fields_are_rendered():
    from dashboard_v2_api import _wallet_pattern_display, _wallet_pattern_reasons

    assert _wallet_pattern_display("wallet_pattern_strong") == "Wallet Pattern: Strong"
    assert _wallet_pattern_display("wallet_pattern_neutral") == "Wallet Pattern: Neutral"
    assert _wallet_pattern_display("wallet_pattern_avoid") == "Wallet Pattern: Avoid"
    assert _wallet_pattern_display("wallet_pattern_unknown") == "Wallet Pattern: Unknown"

    assert _wallet_pattern_reasons("historical_pf>=1.50,historical_pnl>0") == [
        "historical_pf>=1.50",
        "historical_pnl>0",
    ]
```

- [ ] **Step 2: Run dashboard test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py::test_wallet_pattern_display_fields_are_rendered -q
```

Expected: FAIL because dashboard output lacks wallet-pattern fields.

- [ ] **Step 3: Add payload helpers**

In `dashboard_v2_api.py`, add near the other formatting helpers:

```python
def _wallet_pattern_display(label: str | None) -> str | None:
    mapping = {
        "wallet_pattern_strong": "Wallet Pattern: Strong",
        "wallet_pattern_neutral": "Wallet Pattern: Neutral",
        "wallet_pattern_avoid": "Wallet Pattern: Avoid",
        "wallet_pattern_unknown": "Wallet Pattern: Unknown",
    }
    return mapping.get(str(label or "").strip().lower())


def _wallet_pattern_reasons(value: str | None) -> list[str]:
    return [part for part in str(value or "").split(",") if part]
```

- [ ] **Step 4: Expose payload fields**

Where `dashboard_v2_api.py` builds open position, recent order, and tradebook rows from `v2_orders`, include these keys:

```python
"wallet_pattern_label": row.get("wallet_pattern_label"),
"wallet_pattern_display": _wallet_pattern_display(row.get("wallet_pattern_label")),
"wallet_pattern_reasons": _wallet_pattern_reasons(row.get("wallet_pattern_reasons")),
```

- [ ] **Step 5: Run dashboard/API tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py tests/test_dashboard_dry_budget_origin.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit dashboard labels**

Run:

```bash
git add dashboard_v2_api.py tests/test_d0_xgb_running_max_dashboard.py
git commit -m "Show wallet pattern labels on dashboard"
```

---

### Task 9: Full Verification

**Files:**
- No source edits unless a test fails and the fix belongs to a previous task.

- [ ] **Step 1: Run focused regression tests**

Run:

```bash
uv run pytest \
  tests/test_wallet_patterns.py \
  tests/test_wallet_strategy_layer.py \
  tests/test_d0_xgb_wallet_strategy_layer_report.py \
  tests/test_recurring_analytics.py \
  tests/test_v2_config.py \
  tests/test_oms.py \
  tests/test_e2e_d0_xgb_wallet_strategy_layer.py \
  -q
```

Expected: PASS.

- [ ] **Step 2: Run existing D0 XGB regression tests**

Run:

```bash
uv run pytest tests/test_e2e_d0_xgb_running_max.py tests/test_d0_xgb_timestamp_alignment_report.py -q
```

Expected: PASS.

- [ ] **Step 3: Run recurring analytics smoke test**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_wallet_strategy_layer_daily --stamp test_wallet_strategy_layer
```

Expected: prints `OK	d0_xgb_wallet_strategy_layer_daily	...`.

- [ ] **Step 4: Run ops validation**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

Expected: health `Overall: GO`; validate `VERDICT: PASS` or known non-blocking warnings already documented in `docs/OPS_COMMANDS.md`.

---

### Task 10: Rollout Notes

**Files:**
- Modify: `docs/OPS_COMMANDS.md`
- Modify: `docs/RECURRING_ANALYTICS.md`

- [ ] **Step 1: Document runtime modes**

Add to `docs/OPS_COMMANDS.md` under current live posture:

```markdown
| D0 XGB wallet-pattern gate | Shadow by default until enough clean post-TP data exists | `V2_D0_XGB_WALLET_PATTERN_MODE=shadow`; switch to `strict` only after `d0_xgb_wallet_strategy_layer_daily` shows wallet-pattern-strong beats model-only |
```

- [ ] **Step 2: Document promotion rule**

Add to `docs/RECURRING_ANALYTICS.md` rules:

```markdown
- `d0_xgb_wallet_strategy_layer_daily` is the daily promotion report for wallet-pattern filtering. Do not switch `V2_D0_XGB_WALLET_PATTERN_MODE` from `shadow` to `strict` unless wallet-pattern-strong beats model-only on closed PF and open-MTM risk in the clean TP-proven window.
```

- [ ] **Step 3: Run docs tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py -q
```

Expected: PASS.

- [ ] **Step 4: Commit rollout docs**

Run:

```bash
git add docs/OPS_COMMANDS.md docs/RECURRING_ANALYTICS.md tests/test_recurring_analytics.py
git commit -m "Document D0 XGB wallet strategy rollout"
```

---

## Final Review Checklist

- [ ] No CodeRabbit.
- [ ] Run `git diff --check`.
- [ ] Run `uv run pytest tests/test_wallet_patterns.py tests/test_wallet_strategy_layer.py tests/test_d0_xgb_wallet_strategy_layer_report.py tests/test_recurring_analytics.py tests/test_v2_config.py tests/test_oms.py tests/test_e2e_d0_xgb_wallet_strategy_layer.py -q`.
- [ ] Run `uv run pytest tests/test_e2e_d0_xgb_running_max.py tests/test_d0_xgb_timestamp_alignment_report.py -q`.
- [ ] Run `uv run python -m scripts.run_recurring_analytics --name d0_xgb_wallet_strategy_layer_daily --stamp test_wallet_strategy_layer`.
- [ ] Run `uv run python -m scripts.health_check --post-restart`.
- [ ] Run `uv run python -m scripts.validate_v2_execution --hours 24`.
- [ ] Review latest report output and confirm it has `wallet_pattern_strong`, `wallet_pattern_neutral`, `wallet_pattern_avoid`, and `wallet_pattern_unknown` slices.
- [ ] Confirm runtime default is `V2_D0_XGB_WALLET_PATTERN_MODE=shadow`.

## Execution Handoff

Plan complete. Two execution options:

1. **Subagent-Driven (recommended)** - Dispatch a fresh subagent per task, review between tasks, fast iteration.
2. **Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints.
