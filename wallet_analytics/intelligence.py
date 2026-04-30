from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from wallet_analytics.service import (
    DATA_DIR,
    DataApiWalletClient,
    TemperatureMarketIndex,
    WalletAnalyticsError,
    normalize_trade,
    normalize_wallet,
    to_float,
)

DEFAULT_INTEL_DB_PATH = DATA_DIR / "wallet_analytics" / "wallet_intel.sqlite"
PUBLIC_TRADE_PAGE_SIZE = 100
DEFAULT_WATCHED_WALLETS = {
    "original_friend": "0x5f211a24da4c005d9438a1ea269673b85ed0b376",
    "wallet_a49b": "0xa49b6ea0a604c581f2a9569db42c192b1c487054",
    "wallet_594e": "0x594edb9112f526fa6a80b8f858a6379c8a2c1c11",
}
DEFAULT_ALLOWED_LEADS = {"D-0", "D-1", "D-2", "D-3+", "Unknown"}
ALLOWED_SIGNAL_SOURCES = {"ols", "xgb"}


def _trading_db_path() -> Path:
    return Path(os.environ.get("DB_TRADING", str(DATA_DIR / "trading.db")))


@dataclass(frozen=True)
class WatchedWallet:
    label: str
    wallet: str

    @property
    def profile_url(self) -> str:
        return f"https://polymarket.com/profile/{self.wallet}"


class WalletIntelError(RuntimeError):
    """Raised when wallet intelligence sync or reporting fails."""


def default_watched_wallets() -> list[WatchedWallet]:
    return [
        WatchedWallet(label=label, wallet=normalize_wallet(wallet))
        for label, wallet in DEFAULT_WATCHED_WALLETS.items()
    ]


def connect_intel_db(db_path: Path = DEFAULT_INTEL_DB_PATH) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_intel_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS watched_wallets (
            wallet TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            profile_url TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS api_snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            wallet TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            source TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            limit_count INTEGER NOT NULL,
            notes_json TEXT NOT NULL,
            raw_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS wallet_trades (
            trade_uid TEXT PRIMARY KEY,
            wallet TEXT NOT NULL,
            wallet_label TEXT NOT NULL,
            source_endpoint TEXT NOT NULL,
            transaction_hash TEXT,
            timestamp REAL,
            time TEXT,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action = 'BUY'),
            side TEXT NOT NULL CHECK (side IN ('YES', 'NO')),
            price REAL NOT NULL,
            size REAL NOT NULL,
            notional REAL NOT NULL,
            lead_hours REAL,
            lead_label TEXT NOT NULL,
            event_slug TEXT,
            condition_id TEXT,
            title TEXT,
            raw_json TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS wallet_model_alignment (
            alignment_uid TEXT PRIMARY KEY,
            trade_uid TEXT NOT NULL,
            wallet TEXT NOT NULL,
            signal_source TEXT NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('YES', 'NO')),
            lead_label TEXT NOT NULL,
            our_prob REAL,
            mkt_prob REAL,
            yes_edge REAL,
            no_edge REAL,
            wallet_edge REAL,
            model_best_side TEXT,
            model_best_bucket TEXT,
            model_best_edge REAL,
            alignment_label TEXT NOT NULL,
            generated_at TEXT NOT NULL,
            FOREIGN KEY (trade_uid) REFERENCES wallet_trades(trade_uid)
        );

        CREATE INDEX IF NOT EXISTS idx_wallet_trades_wallet_lead
            ON wallet_trades(wallet, lead_label, market_date);
        CREATE INDEX IF NOT EXISTS idx_wallet_trades_market_key
            ON wallet_trades(city, market_date, bucket, side, lead_label);
        CREATE INDEX IF NOT EXISTS idx_wallet_alignment_trade_source
            ON wallet_model_alignment(trade_uid, signal_source);
        """
    )
    conn.commit()


def seed_watched_wallets(conn: sqlite3.Connection, watched_wallets: list[WatchedWallet]) -> None:
    created_at = datetime.now(timezone.utc).isoformat()
    conn.executemany(
        """
        INSERT INTO watched_wallets (wallet, label, profile_url, active, created_at)
        VALUES (?, ?, ?, 1, ?)
        ON CONFLICT(wallet) DO UPDATE SET
            label = excluded.label,
            profile_url = excluded.profile_url,
            active = 1
        """,
        [
            (wallet.wallet, wallet.label, wallet.profile_url, created_at)
            for wallet in watched_wallets
        ],
    )


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def lead_label(hours: float | None) -> str:
    if hours is None:
        return "Unknown"
    if hours < 12:
        return "D-0"
    if hours < 36:
        return "D-1"
    if hours < 60:
        return "D-2"
    return "D-3+"


def parse_bucket_contract(item: dict[str, Any]) -> str | None:
    text = f"{item.get('title') or ''} {item.get('slug') or ''}".replace("−", "-")
    text = re.sub(r"\s+", " ", text)

    match = re.search(r"between\s+(-?\d+)\s*-\s*(-?\d+)\s*°?\s*([CF])?", text, re.I)
    if match:
        low, high, unit = match.group(1), match.group(2), (match.group(3) or "").upper()
        suffix = "°C" if unit == "C" else ""
        return f"{low}-{high}{suffix}"

    match = re.search(r"be\s+(-?\d+)\s*°?\s*([CF])?\s+or\s+higher", text, re.I)
    if match:
        value, unit = match.group(1), (match.group(2) or "").upper()
        suffix = "°C" if unit == "C" else ""
        return f"≥{value}{suffix}"

    match = re.search(r"be\s+(-?\d+)\s*°?\s*([CF])?\s+or\s+below", text, re.I)
    if match:
        value, unit = match.group(1), (match.group(2) or "").upper()
        suffix = "°C" if unit == "C" else ""
        return f"≤{value}{suffix}"

    match = re.search(r"be\s+(-?\d+)\s*°\s*C\b", text, re.I)
    if match:
        return f"{match.group(1)}°C"

    match = re.search(r"be\s+(-?\d+)\s*C\b", text, re.I)
    if match:
        return f"{match.group(1)}°C"

    match = re.search(r"be\s+(-?\d+)\s*°\s*F\b", text, re.I)
    if match:
        return match.group(1)

    return None


def trade_lead_hours(trade: dict[str, Any]) -> float | None:
    market_date = trade.get("market_date")
    timestamp = trade.get("timestamp")
    if not market_date or timestamp in (None, ""):
        return None
    try:
        seconds = float(timestamp)
        if seconds > 10_000_000_000:
            seconds /= 1000
        trade_time = datetime.fromtimestamp(seconds, timezone.utc)
        market_start = datetime.fromisoformat(f"{market_date}T00:00:00+00:00")
        return (market_start - trade_time).total_seconds() / 3600
    except (TypeError, ValueError, OSError):
        return None


def fetch_public_trades(
    client: DataApiWalletClient,
    wallet: str,
    max_trades: int,
    notes: list[str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while len(rows) < max_trades:
        page_size = min(PUBLIC_TRADE_PAGE_SIZE, max_trades - len(rows))
        try:
            page = client.get(
                "/trades",
                {
                    "user": wallet,
                    "limit": page_size,
                    "offset": offset,
                    "takerOnly": "false",
                },
            )
        except WalletAnalyticsError as exc:
            notes.append(f"Public trades stopped at offset {offset}: {exc}")
            break
        if not isinstance(page, list):
            notes.append(f"Public trades returned {type(page).__name__} at offset {offset}")
            break
        rows.extend(item for item in page if isinstance(item, dict))
        if len(page) < page_size:
            break
        offset += page_size
    return rows


def _trade_uid(wallet: str, row: dict[str, Any]) -> str:
    payload = {
        "wallet": wallet,
        "transaction_hash": row.get("transaction_hash"),
        "timestamp": row.get("timestamp"),
        "condition_id": row.get("condition_id"),
        "bucket": row.get("bucket"),
        "side": row.get("side"),
        "price": row.get("price"),
        "size": row.get("size"),
    }
    return hashlib.sha256(_json_dumps(payload).encode("utf-8")).hexdigest()


def _alignment_uid(trade_uid: str, signal_source: str) -> str:
    return hashlib.sha256(f"{trade_uid}:{signal_source}".encode("utf-8")).hexdigest()


def normalize_intelligence_trade(
    item: dict[str, Any],
    *,
    watched_wallet: WatchedWallet,
    temp_index: TemperatureMarketIndex,
    fetched_at: str,
) -> dict[str, Any] | None:
    classification = temp_index.classify(item)
    trade = normalize_trade(item, classification)
    if not trade["is_temperature"]:
        return None
    if trade["side"] != "BUY":
        return None
    side = str(trade.get("outcome") or "").strip().upper()
    if side not in {"YES", "NO"}:
        return None
    bucket = parse_bucket_contract(item)
    if not bucket:
        return None
    if not trade.get("city") or not trade.get("market_date"):
        return None

    hours = trade_lead_hours(trade)
    row = {
        **trade,
        "wallet": watched_wallet.wallet,
        "wallet_label": watched_wallet.label,
        "source_endpoint": "/trades",
        "bucket": bucket,
        "action": "BUY",
        "side": side,
        "lead_hours": hours,
        "lead_label": lead_label(hours),
        "raw_json": _json_dumps(item),
        "fetched_at": fetched_at,
    }
    row["trade_uid"] = _trade_uid(watched_wallet.wallet, row)
    return row


def store_api_snapshot(
    conn: sqlite3.Connection,
    *,
    wallet: str,
    fetched_at: str,
    endpoint: str,
    source: str,
    rows: list[dict[str, Any]],
    limit_count: int,
    notes: list[str],
) -> None:
    conn.execute(
        """
        INSERT INTO api_snapshots (
            wallet, fetched_at, endpoint, source, row_count, limit_count, notes_json, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            wallet,
            fetched_at,
            endpoint,
            source,
            len(rows),
            limit_count,
            _json_dumps(notes),
            _json_dumps(rows),
        ),
    )


def store_wallet_trades(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    inserted = 0
    for row in rows:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO wallet_trades (
                trade_uid, wallet, wallet_label, source_endpoint, transaction_hash,
                timestamp, time, city, market_date, bucket, action, side, price, size,
                notional, lead_hours, lead_label, event_slug, condition_id, title,
                raw_json, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["trade_uid"],
                row["wallet"],
                row["wallet_label"],
                row["source_endpoint"],
                row.get("transaction_hash"),
                row.get("timestamp"),
                row.get("time"),
                row["city"],
                row["market_date"],
                row["bucket"],
                row["action"],
                row["side"],
                row["price"],
                row["size"],
                row["notional"],
                row.get("lead_hours"),
                row["lead_label"],
                row.get("event_slug"),
                row.get("condition_id"),
                row.get("title"),
                row["raw_json"],
                row["fetched_at"],
            ),
        )
        inserted += cursor.rowcount
    return inserted


def _signal_lead_label(lead_hours: int | float | None) -> str:
    if lead_hours is None:
        return "Unknown"
    value = float(lead_hours)
    if value <= 12:
        return "D-0"
    if value <= 36:
        return "D-1"
    if value <= 60:
        return "D-2"
    return "D-3+"


def _build_signal_lookup(
    signal_rows: list[dict[str, Any]], allowed_leads: set[str]
) -> dict[tuple[str, str, str], dict[str, Any]]:
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    seen: set[tuple[str, str, str, str, str]] = set()
    for row in signal_rows:
        city = row.get("city")
        market_date = row.get("market_date")
        bucket = row.get("bucket")
        side = str(row.get("side") or "").upper()
        if not city or not market_date or not bucket or side not in {"YES", "NO"}:
            continue
        signal_lead = _signal_lead_label(row.get("lead_hours"))
        if signal_lead not in allowed_leads:
            continue
        seen_key = (city, market_date, signal_lead, bucket, side)
        if seen_key in seen:
            continue
        seen.add(seen_key)
        group_key = (city, market_date, signal_lead)
        group = groups.setdefault(group_key, {"curve": {}})
        curve = group["curve"].setdefault(
            bucket,
            {
                "bucket": bucket,
                "our_prob": None,
                "mkt_prob": None,
                "yes_edge": None,
                "no_edge": None,
            },
        )
        our_prob = to_float(row.get("our_prob"))
        mkt_prob = to_float(row.get("mkt_prob"))
        curve["our_prob"] = our_prob
        curve["mkt_prob"] = mkt_prob
        curve["yes_edge"] = our_prob - mkt_prob
        curve["no_edge"] = mkt_prob - our_prob

    for group in groups.values():
        curve_rows = list(group["curve"].values())
        best_any = max(
            curve_rows,
            key=lambda row: max(to_float(row.get("yes_edge")), to_float(row.get("no_edge"))),
            default=None,
        )
        if best_any:
            yes_edge = to_float(best_any.get("yes_edge"))
            no_edge = to_float(best_any.get("no_edge"))
            group["best_any"] = {
                "bucket": best_any["bucket"],
                "side": "YES" if yes_edge >= no_edge else "NO",
                "edge": max(yes_edge, no_edge),
            }
        else:
            group["best_any"] = None
    return groups


def build_model_alignment_rows(
    trades: list[dict[str, Any]],
    *,
    signal_source: str,
    signal_rows: list[dict[str, Any]],
    generated_at: str,
) -> list[dict[str, Any]]:
    signal_source = signal_source.lower().strip()
    if signal_source not in ALLOWED_SIGNAL_SOURCES:
        raise WalletIntelError(f"signal_source must be one of {sorted(ALLOWED_SIGNAL_SOURCES)}")
    allowed_leads = {trade["lead_label"] for trade in trades} or DEFAULT_ALLOWED_LEADS
    groups = _build_signal_lookup(signal_rows, allowed_leads)
    rows = []
    for trade in trades:
        key = (trade["city"], trade["market_date"], trade["lead_label"])
        group = groups.get(key)
        curve = group.get("curve", {}) if group else {}
        signal = curve.get(trade["bucket"])
        best_any = group.get("best_any") if group else None
        if not group:
            alignment_label = "no_signal_group"
        elif not signal:
            alignment_label = "no_exact_signal"
        else:
            yes_edge = to_float(signal.get("yes_edge"))
            no_edge = to_float(signal.get("no_edge"))
            wallet_edge = yes_edge if trade["side"] == "YES" else no_edge
            model_best_side = "YES" if yes_edge >= no_edge else "NO"
            if (
                best_any
                and trade["bucket"] == best_any["bucket"]
                and trade["side"] == best_any["side"]
            ):
                alignment_label = "best_any_edge"
            elif wallet_edge > 0 and model_best_side == trade["side"]:
                alignment_label = "same_bucket_positive_edge"
            elif wallet_edge < 0:
                alignment_label = "model_opposes_side"
            else:
                alignment_label = "model_neutral"
        signal = signal or {}
        yes_edge = to_float(signal.get("yes_edge")) if signal else None
        no_edge = to_float(signal.get("no_edge")) if signal else None
        wallet_edge = None
        model_best_side = None
        if signal:
            wallet_edge = yes_edge if trade["side"] == "YES" else no_edge
            model_best_side = "YES" if to_float(yes_edge) >= to_float(no_edge) else "NO"
        row = {
            "alignment_uid": _alignment_uid(trade["trade_uid"], signal_source),
            "trade_uid": trade["trade_uid"],
            "wallet": trade["wallet"],
            "signal_source": signal_source,
            "city": trade["city"],
            "market_date": trade["market_date"],
            "bucket": trade["bucket"],
            "side": trade["side"],
            "lead_label": trade["lead_label"],
            "our_prob": signal.get("our_prob"),
            "mkt_prob": signal.get("mkt_prob"),
            "yes_edge": yes_edge,
            "no_edge": no_edge,
            "wallet_edge": wallet_edge,
            "model_best_side": model_best_side,
            "model_best_bucket": best_any.get("bucket") if best_any else None,
            "model_best_edge": best_any.get("edge") if best_any else None,
            "alignment_label": alignment_label,
            "generated_at": generated_at,
        }
        rows.append(row)
    return rows


def store_model_alignment(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    inserted = 0
    for row in rows:
        cursor = conn.execute(
            """
            INSERT OR REPLACE INTO wallet_model_alignment (
                alignment_uid, trade_uid, wallet, signal_source, city, market_date, bucket,
                side, lead_label, our_prob, mkt_prob, yes_edge, no_edge, wallet_edge,
                model_best_side, model_best_bucket, model_best_edge, alignment_label,
                generated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["alignment_uid"],
                row["trade_uid"],
                row["wallet"],
                row["signal_source"],
                row["city"],
                row["market_date"],
                row["bucket"],
                row["side"],
                row["lead_label"],
                row.get("our_prob"),
                row.get("mkt_prob"),
                row.get("yes_edge"),
                row.get("no_edge"),
                row.get("wallet_edge"),
                row.get("model_best_side"),
                row.get("model_best_bucket"),
                row.get("model_best_edge"),
                row["alignment_label"],
                row["generated_at"],
            ),
        )
        inserted += cursor.rowcount
    return inserted


def _counter_rows(counter: Counter[str]) -> list[dict[str, Any]]:
    return [{"name": name, "count": count} for name, count in counter.most_common()]


def summarize_trades(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_wallet = Counter(row["wallet_label"] for row in rows)
    by_lead = Counter(row["lead_label"] for row in rows)
    by_side = Counter(row["side"] for row in rows)
    by_wallet_lead: dict[str, dict[str, dict[str, float]]] = defaultdict(
        lambda: defaultdict(lambda: {"count": 0, "notional": 0.0})
    )
    by_lead_notional: dict[str, float] = defaultdict(float)
    for row in rows:
        wallet_label = row["wallet_label"]
        lead = row["lead_label"]
        notional = to_float(row.get("notional"))
        by_wallet_lead[wallet_label][lead]["count"] += 1
        by_wallet_lead[wallet_label][lead]["notional"] += notional
        by_lead_notional[lead] += notional

    wallet_lead_rows = []
    for wallet_label, lead_rows in by_wallet_lead.items():
        for lead, metrics in lead_rows.items():
            wallet_lead_rows.append(
                {
                    "wallet_label": wallet_label,
                    "lead_label": lead,
                    "count": int(metrics["count"]),
                    "notional": round(metrics["notional"], 6),
                }
            )
    wallet_lead_rows.sort(key=lambda row: (row["wallet_label"], row["lead_label"]))

    return {
        "trade_count": len(rows),
        "buy_yes_count": by_side.get("YES", 0),
        "buy_no_count": by_side.get("NO", 0),
        "notional": round(sum(to_float(row.get("notional")) for row in rows), 6),
        "by_wallet": _counter_rows(by_wallet),
        "by_side": _counter_rows(by_side),
        "by_lead": [
            {
                "name": lead,
                "count": by_lead.get(lead, 0),
                "notional": round(by_lead_notional.get(lead, 0.0), 6),
            }
            for lead in ["D-0", "D-1", "D-2", "D-3+", "Unknown"]
            if by_lead.get(lead, 0)
        ],
        "by_wallet_lead": wallet_lead_rows,
    }


def summarize_alignment(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_label = Counter(row["alignment_label"] for row in rows)
    by_source = Counter(row["signal_source"] for row in rows)
    return {
        "alignment_count": len(rows),
        "by_label": _counter_rows(by_label),
        "by_source": _counter_rows(by_source),
    }


def _readonly_sqlite_uri(path: Path) -> str:
    return f"file:{quote(str(path), safe='/')}?mode=ro"


def fetch_signal_rows_readonly(
    signal_source: str,
    min_market_date: str | None,
    max_market_date: str | None,
    *,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    path = Path(db_path) if db_path is not None else _trading_db_path()
    if not path.exists():
        raise WalletIntelError(f"trading DB not found for read-only alignment: {path}")
    params: list[Any] = [
        signal_source,
        min_market_date,
        min_market_date,
        max_market_date,
        max_market_date,
    ]
    with sqlite3.connect(_readonly_sqlite_uri(path), uri=True) as conn:
        cursor = conn.execute(
            """
            SELECT ts, city, market_date, lead_hours, bucket, side,
                   our_prob, mkt_prob, edge
            FROM v2_signals
            WHERE signal_source = ?
              AND (? IS NULL OR market_date >= ?)
              AND (? IS NULL OR market_date <= ?)
            ORDER BY ts DESC, id DESC
            """,
            params,
        )
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row, strict=False)) for row in cursor.fetchall()]


def _fetch_signal_rows_for_trades(
    signal_source: str, trades: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    market_dates = [trade["market_date"] for trade in trades if trade.get("market_date")]
    if not market_dates:
        return []
    return fetch_signal_rows_readonly(signal_source, min(market_dates), max(market_dates))


def sync_wallet_intelligence(
    *,
    db_path: Path = DEFAULT_INTEL_DB_PATH,
    watched_wallets: list[WatchedWallet] | None = None,
    max_trades: int = 3200,
    client: DataApiWalletClient | None = None,
    temp_index: TemperatureMarketIndex | None = None,
    wallet_trade_items: dict[str, list[dict[str, Any]]] | None = None,
    signal_source: str | None = "xgb",
    signal_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    watched_wallets = watched_wallets or default_watched_wallets()
    client = client or DataApiWalletClient()
    temp_index = temp_index or TemperatureMarketIndex.from_csv()
    fetched_at = datetime.now(timezone.utc).isoformat()
    all_trades: list[dict[str, Any]] = []
    notes: list[str] = []

    with connect_intel_db(db_path) as conn:
        init_intel_db(conn)
        seed_watched_wallets(conn, watched_wallets)
        for watched_wallet in watched_wallets:
            raw_notes: list[str] = []
            if wallet_trade_items is not None:
                raw_items = wallet_trade_items.get(watched_wallet.wallet, [])
                source = "fixture"
            else:
                raw_items = fetch_public_trades(
                    client, watched_wallet.wallet, max_trades, raw_notes
                )
                source = "data-api.polymarket.com"
            notes.extend(f"{watched_wallet.label}: {note}" for note in raw_notes)
            store_api_snapshot(
                conn,
                wallet=watched_wallet.wallet,
                fetched_at=fetched_at,
                endpoint="/trades",
                source=source,
                rows=raw_items,
                limit_count=max_trades,
                notes=raw_notes,
            )
            normalized = [
                row
                for item in raw_items[:max_trades]
                if (
                    row := normalize_intelligence_trade(
                        item,
                        watched_wallet=watched_wallet,
                        temp_index=temp_index,
                        fetched_at=fetched_at,
                    )
                )
                is not None
            ]
            all_trades.extend(normalized)
        inserted_trades = store_wallet_trades(conn, all_trades)

        alignment_rows: list[dict[str, Any]] = []
        inserted_alignment = 0
        if signal_source:
            source = signal_source.lower().strip()
            if source not in ALLOWED_SIGNAL_SOURCES:
                raise WalletIntelError(
                    f"signal_source must be one of {sorted(ALLOWED_SIGNAL_SOURCES)}"
                )
            rows_for_alignment = signal_rows
            if rows_for_alignment is None:
                rows_for_alignment = _fetch_signal_rows_for_trades(source, all_trades)
            alignment_rows = build_model_alignment_rows(
                all_trades,
                signal_source=source,
                signal_rows=rows_for_alignment,
                generated_at=fetched_at,
            )
            inserted_alignment = store_model_alignment(conn, alignment_rows)
        conn.commit()

    return {
        "generated_at": fetched_at,
        "db_path": str(Path(db_path)),
        "watched_wallets": [
            wallet.__dict__ | {"profile_url": wallet.profile_url} for wallet in watched_wallets
        ],
        "summary": summarize_trades(all_trades),
        "alignment_summary": summarize_alignment(alignment_rows),
        "inserted_trades": inserted_trades,
        "inserted_alignment": inserted_alignment,
        "notes": notes,
    }


def render_markdown_report(payload: dict[str, Any]) -> str:
    lines = [
        "# Wallet Intelligence Sidecar Report",
        "",
        f"- Generated: {payload['generated_at']}",
        f"- DB path: `{payload['db_path']}`",
        "- Scope: highest-temperature public wallet BUY YES / BUY NO analytics only",
        "- Operational safety: no OMS, CLOB, risk, Redis, launchd, or production DB writes",
        "",
        "## Watched Wallets",
        "",
        "| Label | Wallet |",
        "|---|---|",
    ]
    for wallet in payload["watched_wallets"]:
        lines.append(f"| {wallet['label']} | `{wallet['wallet']}` |")

    summary = payload["summary"]
    lines.extend(
        [
            "",
            "## Summary",
            "",
            "| Metric | Value |",
            "|---|---:|",
            f"| BUY YES trades | {summary['buy_yes_count']} |",
            f"| BUY NO trades | {summary['buy_no_count']} |",
            f"| Total notional | ${summary['notional']:,.2f} |",
            f"| New trade rows inserted | {payload['inserted_trades']} |",
            f"| Model alignment rows written | {payload['inserted_alignment']} |",
            "",
            "## Lead Activity",
            "",
            "| Lead | Trades | Notional |",
            "|---|---:|---:|",
        ]
    )
    for row in summary["by_lead"]:
        lines.append(f"| {row['name']} | {row['count']} | ${row['notional']:,.2f} |")

    lines.extend(
        [
            "",
            "## Wallet By Lead",
            "",
            "| Wallet | Lead | Trades | Notional |",
            "|---|---|---:|---:|",
        ]
    )
    for row in summary["by_wallet_lead"]:
        lines.append(
            f"| {row['wallet_label']} | {row['lead_label']} | {row['count']} | ${row['notional']:,.2f} |"
        )

    lines.extend(["", "## Model Alignment", "", "| Label | Count |", "|---|---:|"])
    for row in payload["alignment_summary"]["by_label"]:
        lines.append(f"| {row['name']} | {row['count']} |")

    if payload.get("notes"):
        lines.extend(["", "## Notes", ""])
        lines.extend(f"- {note}" for note in payload["notes"])
    lines.append("")
    return "\n".join(lines)
