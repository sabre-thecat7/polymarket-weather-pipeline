from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from v2.collectors.iem_batch import IemBatchFetcher, group_iem_stations_by_network


def test_group_iem_stations_by_network_uses_city_default_network():
    cities = {
        "NYC": {
            "iem_network": "NY_ASOS",
            "stations": {
                "KLGA": {"iem_id": "LGA", "role": "primary"},
                "KEWR": {"iem_id": "EWR", "role": "crosscheck", "iem_network": "NJ_ASOS"},
            },
        }
    }

    groups = group_iem_stations_by_network(cities)

    assert groups["NY_ASOS"][0].station_icao == "KLGA"
    assert groups["NY_ASOS"][0].iem_id == "LGA"
    assert groups["NJ_ASOS"][0].station_icao == "KEWR"
    assert groups["NJ_ASOS"][0].iem_id == "EWR"


@pytest.mark.asyncio
async def test_iem_batch_fetcher_parses_multiple_station_rows():
    fetcher = IemBatchFetcher()
    fetcher.get_cities = lambda: {
        "Dallas": {
            "iem_network": "TX_ASOS",
            "stations": {
                "KDAL": {"iem_id": "DAL", "role": "primary"},
                "KDFW": {"iem_id": "DFW", "role": "crosscheck"},
            },
        }
    }
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.text = (
        "station,valid,tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp\n"
        "DAL,2026-05-28 13:51,86.0,65.0,180,8,12,0.00,10,CLR,1012.0\n"
        "DFW,2026-05-28 13:51,87.0,66.0,190,9,14,0.00,10,FEW,1011.0\n"
    )
    resp.raise_for_status = MagicMock()
    client = AsyncMock()
    client.get = AsyncMock(return_value=resp)

    rows = await fetcher.fetch_all(client, now=datetime(2026, 5, 28, 14, 0, tzinfo=timezone.utc))

    assert set(rows) == {"KDAL", "KDFW"}
    assert rows["KDAL"][0]["source"] == "iem"
    assert rows["KDAL"][0]["temp_f"] == 86.0
    assert rows["KDFW"][0]["temp_f"] == 87.0
    call_params = client.get.call_args.kwargs["params"]
    assert call_params["network"] == "TX_ASOS"
    assert call_params["station"] == "DAL,DFW"
    assert call_params["sts"] == "2026-05-28T12:00:00Z"
    assert call_params["ets"] == "2026-05-28T14:00:00Z"


@pytest.mark.asyncio
async def test_iem_batch_fetcher_uses_one_request_for_multiple_networks():
    fetcher = IemBatchFetcher()
    fetcher.get_cities = lambda: {
        "Dallas": {
            "iem_network": "TX_ASOS",
            "stations": {"KDAL": {"iem_id": "DAL", "role": "primary"}},
        },
        "NYC": {
            "iem_network": "NY_ASOS",
            "stations": {"KLGA": {"iem_id": "LGA", "role": "primary"}},
        },
    }
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.text = (
        "station,valid,tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp\n"
        "DAL,2026-05-28 13:51,86.0,65.0,180,8,12,0.00,10,CLR,1012.0\n"
        "LGA,2026-05-28 13:51,72.0,55.0,180,8,12,0.00,10,CLR,1014.0\n"
    )
    resp.raise_for_status = MagicMock()
    client = AsyncMock()
    client.get = AsyncMock(return_value=resp)

    rows = await fetcher.fetch_all(client, now=datetime(2026, 5, 28, 14, 0, tzinfo=timezone.utc))

    assert set(rows) == {"KDAL", "KLGA"}
    assert client.get.await_count == 1
    call_params = client.get.call_args.kwargs["params"]
    assert call_params["network"] == "TX_ASOS,NY_ASOS"
    assert call_params["station"] == "DAL,LGA"


@pytest.mark.asyncio
async def test_iem_batch_fetcher_cools_down_network_on_429():
    fetcher = IemBatchFetcher(cooldown_s=1800)
    fetcher.get_cities = lambda: {
        "Dallas": {
            "iem_network": "TX_ASOS",
            "stations": {"KDAL": {"iem_id": "DAL", "role": "primary"}},
        }
    }
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 429
    resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "rate limited",
        request=httpx.Request("GET", "https://example.test"),
        response=resp,
    )
    client = AsyncMock()
    client.get = AsyncMock(return_value=resp)

    rows = await fetcher.fetch_all(client, now=datetime(2026, 5, 28, 14, 0, tzinfo=timezone.utc))
    second = await fetcher.fetch_all(
        client,
        now=datetime(2026, 5, 28, 14, 5, tzinfo=timezone.utc),
    )

    assert rows == {}
    assert second == {}
    assert client.get.await_count == 1
    assert fetcher.last_status_by_network["TX_ASOS"] == "cooldown_active"
