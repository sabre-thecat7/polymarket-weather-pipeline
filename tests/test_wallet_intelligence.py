from __future__ import annotations

import inspect
import sqlite3
from datetime import datetime

import pytest

from scripts.sync_wallet_intelligence import parse_wallet_arg
from wallet_analytics import intelligence as intelligence_mod
from wallet_analytics.intelligence import (
    WatchedWallet,
    build_model_alignment_rows,
    connect_intel_db,
    fetch_signal_rows_readonly,
    init_intel_db,
    normalize_intelligence_trade,
    sync_wallet_intelligence,
)
from wallet_analytics.service import TemperatureMarketIndex

WALLET = "0x5f211a24da4c005d9438a1ea269673b85ed0b376"


def ts(value: str) -> int:
    return int(datetime.fromisoformat(value).timestamp())


def temp_trade(
    *,
    market_date: str = "2026-04-30",
    trade_time: str = "2026-04-29T00:00:00+00:00",
    side: str = "BUY",
    outcome: str = "Yes",
    bucket: str = "31°C",
    city: str = "Taipei",
    price: float = 0.11,
    size: float = 10.0,
) -> dict[str, object]:
    month = datetime.fromisoformat(f"{market_date}T00:00:00+00:00").strftime("%B").lower()
    day = int(market_date[-2:])
    year = market_date[:4]
    slug_city = city.lower().replace(" ", "-")
    return {
        "timestamp": ts(trade_time),
        "side": side,
        "price": price,
        "size": size,
        "title": f"Will the highest temperature in {city} be {bucket} on {month.title()} {day}?",
        "eventSlug": f"highest-temperature-in-{slug_city}-on-{month}-{day}-{year}",
        "conditionId": f"0x{slug_city}{bucket}".replace("°", ""),
        "outcome": outcome,
        "transactionHash": f"0x{slug_city}{side}{outcome}{trade_time}",
    }


def test_normalize_intelligence_trade_keeps_buy_yes_and_buy_no_only():
    watched = WatchedWallet(label="friend", wallet=WALLET)
    temp_index = TemperatureMarketIndex([])
    fetched_at = "2026-04-30T12:00:00+00:00"

    buy_yes = normalize_intelligence_trade(
        temp_trade(outcome="Yes"),
        watched_wallet=watched,
        temp_index=temp_index,
        fetched_at=fetched_at,
    )
    buy_no = normalize_intelligence_trade(
        temp_trade(outcome="No"),
        watched_wallet=watched,
        temp_index=temp_index,
        fetched_at=fetched_at,
    )
    sell_yes = normalize_intelligence_trade(
        temp_trade(side="SELL", outcome="Yes"),
        watched_wallet=watched,
        temp_index=temp_index,
        fetched_at=fetched_at,
    )
    non_temp = normalize_intelligence_trade(
        {
            "timestamp": ts("2026-04-29T00:00:00+00:00"),
            "side": "BUY",
            "price": 0.2,
            "size": 5,
            "title": "Will a bill pass?",
            "eventSlug": "bill-market",
            "conditionId": "0xother",
            "outcome": "Yes",
        },
        watched_wallet=watched,
        temp_index=temp_index,
        fetched_at=fetched_at,
    )

    assert buy_yes["action"] == "BUY"
    assert buy_yes["side"] == "YES"
    assert buy_no["side"] == "NO"
    assert sell_yes is None
    assert non_temp is None


def test_sync_wallet_intelligence_writes_sidecar_rows_and_lead_summary(tmp_path):
    db_path = tmp_path / "wallet_intel.sqlite"
    wallet = WatchedWallet(label="friend", wallet=WALLET)
    rows = [
        temp_trade(trade_time="2026-04-29T18:00:00+00:00", outcome="Yes", price=0.10),
        temp_trade(trade_time="2026-04-29T00:00:00+00:00", outcome="No", price=0.20),
        temp_trade(
            market_date="2026-05-02",
            trade_time="2026-04-30T00:00:00+00:00",
            outcome="Yes",
            price=0.05,
        ),
        temp_trade(side="SELL", outcome="Yes"),
    ]

    payload = sync_wallet_intelligence(
        db_path=db_path,
        watched_wallets=[wallet],
        wallet_trade_items={WALLET: rows},
        signal_source=None,
    )

    assert db_path.exists()
    assert payload["summary"]["trade_count"] == 3
    assert payload["summary"]["buy_yes_count"] == 2
    assert payload["summary"]["buy_no_count"] == 1
    lead_counts = {row["name"]: row["count"] for row in payload["summary"]["by_lead"]}
    assert lead_counts == {"D-0": 1, "D-1": 1, "D-2": 1}

    with sqlite3.connect(db_path) as conn:
        trades = conn.execute("SELECT action, side, lead_label FROM wallet_trades").fetchall()
        wallets = conn.execute("SELECT label, wallet FROM watched_wallets").fetchall()
    assert sorted(trades) == [("BUY", "NO", "D-1"), ("BUY", "YES", "D-0"), ("BUY", "YES", "D-2")]
    assert wallets == [("friend", WALLET)]


def test_side_aware_model_alignment_distinguishes_yes_and_no_edges():
    watched = WatchedWallet(label="friend", wallet=WALLET)
    temp_index = TemperatureMarketIndex([])
    fetched_at = "2026-04-30T12:00:00+00:00"
    buy_no = normalize_intelligence_trade(
        temp_trade(outcome="No", bucket="31°C", price=0.18),
        watched_wallet=watched,
        temp_index=temp_index,
        fetched_at=fetched_at,
    )
    buy_yes = normalize_intelligence_trade(
        temp_trade(outcome="Yes", bucket="32°C", price=0.12),
        watched_wallet=watched,
        temp_index=temp_index,
        fetched_at=fetched_at,
    )
    signal_rows = [
        {
            "city": "Taipei",
            "market_date": "2026-04-30",
            "lead_hours": 24,
            "bucket": "31°C",
            "side": "NO",
            "our_prob": 0.20,
            "mkt_prob": 0.70,
        },
        {
            "city": "Taipei",
            "market_date": "2026-04-30",
            "lead_hours": 24,
            "bucket": "32°C",
            "side": "YES",
            "our_prob": 0.15,
            "mkt_prob": 0.35,
        },
    ]

    rows = build_model_alignment_rows(
        [buy_no, buy_yes],
        signal_source="xgb",
        signal_rows=signal_rows,
        generated_at=fetched_at,
    )

    by_side = {row["side"]: row for row in rows}
    assert by_side["NO"]["wallet_edge"] == pytest.approx(0.5)
    assert by_side["NO"]["alignment_label"] == "best_any_edge"
    assert by_side["YES"]["wallet_edge"] == pytest.approx(-0.2)
    assert by_side["YES"]["alignment_label"] == "model_opposes_side"


def test_sidecar_module_does_not_depend_on_operational_db_router():
    import wallet_analytics.intelligence as intelligence

    source = inspect.getsource(intelligence)

    assert "edge_lab" not in source
    assert "db_router" not in source
    assert "get_conn" not in source
    assert "v2.main" not in source
    assert "trading.redeem" not in source


def test_signal_alignment_reads_trading_db_readonly(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE v2_signals (
                id INTEGER PRIMARY KEY,
                ts TEXT,
                city TEXT,
                market_date TEXT,
                lead_hours INTEGER,
                bucket TEXT,
                side TEXT,
                our_prob REAL,
                mkt_prob REAL,
                edge REAL,
                signal_source TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO v2_signals (
                ts, city, market_date, lead_hours, bucket, side,
                our_prob, mkt_prob, edge, signal_source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "2026-04-29T00:00:00+00:00",
                "Taipei",
                "2026-04-30",
                24,
                "31°C",
                "NO",
                0.2,
                0.7,
                -0.5,
                "xgb",
            ),
        )

    calls = []
    real_connect = sqlite3.connect

    def recording_connect(*args, **kwargs):
        calls.append((args, kwargs))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(intelligence_mod.sqlite3, "connect", recording_connect)

    rows = fetch_signal_rows_readonly("xgb", "2026-04-30", "2026-04-30", db_path=db_path)

    assert rows[0]["city"] == "Taipei"
    assert calls[0][0][0].startswith("file:")
    assert "mode=ro" in calls[0][0][0]
    assert calls[0][1]["uri"] is True


def test_init_only_schema_creates_expected_tables(tmp_path):
    db_path = tmp_path / "wallet_intel.sqlite"
    with connect_intel_db(db_path) as conn:
        init_intel_db(conn)

    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        }

    assert {
        "api_snapshots",
        "wallet_model_alignment",
        "wallet_trades",
        "watched_wallets",
    }.issubset(tables)


def test_cli_wallet_parser_accepts_label_and_normalizes_wallet():
    parsed = parse_wallet_arg(f"friend={WALLET.upper()}")

    assert parsed.label == "friend"
    assert parsed.wallet == WALLET
