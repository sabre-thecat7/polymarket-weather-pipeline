import asyncio
import json

import pytest

from wallet_analytics.service import (
    SNAPSHOT_SCHEMA_VERSION,
    DataApiWalletClient,
    TemperatureMarketIndex,
    TemperatureMarketMeta,
    WalletAnalyticsError,
    WalletSnapshotStore,
    build_wallet_analytics_payload,
    parse_city,
    parse_market_date,
    price_band,
)

WALLET = "0x5f211a24da4c005d9438a1ea269673b85ed0b376"


class StubClient:
    def __init__(self):
        self.calls = 0

    def fetch_snapshot(self, **kwargs):
        self.calls += 1
        return {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "wallet": WALLET,
            "fetched_at": "2026-04-27T18:30:00+00:00",
            "source": "stub",
            "limits": {
                "max_trades": kwargs["max_trades"],
                "max_activity": kwargs["max_activity"],
                "max_positions": kwargs["max_positions"],
                "max_closed": kwargs["max_closed"],
            },
            "pnl_history": [
                {"t": 1777300000, "p": 23546.06},
                {"t": 1777303600, "p": 22999.291},
            ],
            "pnl_error": None,
            "trades": [
                {
                    "timestamp": 1777300000,
                    "side": "BUY",
                    "price": 0.06,
                    "size": 26.28085,
                    "title": "Will the highest temperature in Lucknow be 42C on April 28?",
                    "eventSlug": "highest-temperature-in-lucknow-on-april-28-2026",
                    "conditionId": "0xtemp",
                    "outcome": "Yes",
                    "name": "dpnd",
                    "pseudonym": "Scientific-Sophomore",
                    "bio": "Pricing uncertainty. Farming miscalibration.",
                },
                {
                    "timestamp": 1777300100,
                    "side": "SELL",
                    "price": 0.50,
                    "size": 2,
                    "usdcSize": 1,
                    "title": "Will a bill pass?",
                    "eventSlug": "bill-market",
                    "conditionId": "0xother",
                    "outcome": "No",
                },
            ],
            "activity": [],
            "positions": [
                {
                    "title": "Will the highest temperature in Lucknow be 42C on April 28?",
                    "eventSlug": "highest-temperature-in-lucknow-on-april-28-2026",
                    "conditionId": "0xtemp",
                    "outcome": "Yes",
                    "size": 100,
                    "avgPrice": 0.04,
                    "curPrice": 0.05,
                    "currentValue": 5,
                    "cashPnl": 1,
                }
            ],
            "closed_positions": [{"realizedPnl": 42.5}],
        }


def test_parse_temperature_slug_city_and_date():
    slug = "highest-temperature-in-mexico-city-on-april-28-2026"

    assert parse_city(slug, "") == "Mexico City"
    assert parse_market_date(slug) == "2026-04-28"


def test_temperature_index_uses_condition_then_fallback():
    index = TemperatureMarketIndex(
        [
            TemperatureMarketMeta(
                condition_id="0xabc",
                event_id="123",
                event_slug="highest-temperature-in-nyc-on-april-28-2026",
                city="NYC",
                market_date="2026-04-28",
                question="Will the highest temperature in NYC be 70F?",
            )
        ]
    )

    direct = index.classify({"conditionId": "0xabc", "title": "Other"})
    fallback = index.classify(
        {
            "eventSlug": "highest-temperature-in-lagos-on-april-28-2026",
            "title": "Will the highest temperature in Lagos be 37C or higher on April 28?",
        }
    )

    assert direct["is_temperature"] is True
    assert direct["city"] == "NYC"
    assert fallback["is_temperature"] is True
    assert fallback["city"] == "Lagos"
    assert fallback["market_date"] == "2026-04-28"


def test_price_band_boundaries():
    assert price_band(0.009) == "<1c"
    assert price_band(0.01) == "1-5c"
    assert price_band(0.25) == "25-50c"
    assert price_band(0.50) == ">=50c"


def test_snapshot_store_persists_latest_and_reuses_cache(tmp_path):
    store = WalletSnapshotStore(tmp_path)
    client = StubClient()
    index = TemperatureMarketIndex([])

    first = build_wallet_analytics_payload(
        wallet=WALLET,
        refresh=True,
        client=client,
        store=store,
        temp_index=index,
    )
    second = build_wallet_analytics_payload(
        wallet=WALLET,
        refresh=False,
        client=client,
        store=store,
        temp_index=index,
    )

    assert client.calls == 1
    assert first["snapshot"]["cache_status"] == "refreshed"
    assert second["snapshot"]["cache_status"] == "hit"
    latest_path = store.latest_path(WALLET)
    assert latest_path.exists()
    assert json.loads(latest_path.read_text())["wallet"] == WALLET


def test_build_wallet_analytics_payload_uses_canonical_profit(tmp_path):
    payload = build_wallet_analytics_payload(
        wallet=WALLET,
        refresh=True,
        client=StubClient(),
        store=WalletSnapshotStore(tmp_path),
        temp_index=TemperatureMarketIndex([]),
    )

    summary = payload["summary"]
    assert summary["trade_count"] == 2
    assert summary["temperature_trade_count"] == 1
    assert summary["trade_notional"] == pytest.approx(2.58, abs=0.01)
    assert summary["open_current_value"] == pytest.approx(5.0)
    assert summary["all_time_profit"] == pytest.approx(22999.29)
    assert summary["closed_position_sample_realized_pnl"] == pytest.approx(42.5)
    assert "combined_pnl" not in summary
    assert payload["profile"]["name"] == "dpnd"
    assert payload["recent_trades"][0]["side"] == "SELL"


def test_old_snapshot_schema_is_refreshed(tmp_path):
    store = WalletSnapshotStore(tmp_path)
    store.save(
        WALLET,
        {
            "schema_version": 1,
            "wallet": WALLET,
            "fetched_at": "2026-04-27T17:00:00+00:00",
            "limits": {
                "max_trades": 1000,
                "max_activity": 500,
                "max_positions": 1000,
                "max_closed": 500,
            },
            "trades": [],
            "activity": [],
            "positions": [],
            "closed_positions": [],
        },
    )
    client = StubClient()

    payload = build_wallet_analytics_payload(
        wallet=WALLET,
        refresh=False,
        client=client,
        store=store,
        temp_index=TemperatureMarketIndex([]),
    )

    assert client.calls == 1
    assert payload["snapshot"]["schema_version"] == SNAPSHOT_SCHEMA_VERSION


def test_wallet_validation_rejects_bad_address(tmp_path):
    with pytest.raises(WalletAnalyticsError):
        build_wallet_analytics_payload(
            wallet="not-a-wallet",
            client=StubClient(),
            store=WalletSnapshotStore(tmp_path),
            temp_index=TemperatureMarketIndex([]),
        )


def test_data_api_client_rejects_non_list_pages(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"not":"a-list"}'

    monkeypatch.setattr("wallet_analytics.service.urlopen", lambda *_args, **_kwargs: Response())
    client = DataApiWalletClient(base_url="https://example.test")

    with pytest.raises(WalletAnalyticsError):
        client.fetch_paginated("/trades", wallet=WALLET, limit=1)


def test_dashboard_wallet_endpoint_uses_analytics_builder(monkeypatch):
    import dashboard_v2_api

    captured = {}

    def fake_builder(**kwargs):
        captured.update(kwargs)
        return {"wallet": kwargs["wallet"], "summary": {"trade_count": 0}}

    monkeypatch.setattr(dashboard_v2_api, "build_wallet_analytics_payload", fake_builder)
    handler = getattr(dashboard_v2_api, "wallet_analytics")

    payload = asyncio.run(
        handler(
            wallet=WALLET,
            refresh=True,
            max_trades=42,
            max_activity=43,
            max_positions=45,
            max_closed=44,
        )
    )

    assert payload["wallet"] == WALLET
    assert captured["refresh"] is True
    assert captured["max_trades"] == 42
    assert captured["max_activity"] == 43
    assert captured["max_positions"] == 45
    assert captured["max_closed"] == 44


def test_dashboard_wallet_endpoint_maps_analytics_errors(monkeypatch):
    from fastapi import HTTPException

    import dashboard_v2_api

    def fake_builder(**_kwargs):
        raise WalletAnalyticsError("public API unavailable")

    monkeypatch.setattr(dashboard_v2_api, "build_wallet_analytics_payload", fake_builder)
    handler = getattr(dashboard_v2_api, "wallet_analytics")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(handler(wallet=WALLET))

    assert exc_info.value.status_code == 502
    assert "public API unavailable" in exc_info.value.detail
