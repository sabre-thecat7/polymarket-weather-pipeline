from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

import config as app_cfg
from utils import parse_float, parse_int
from v2 import config as v2cfg

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IemStation:
    station_icao: str
    iem_id: str
    network: str


def group_iem_stations_by_network(cities: dict[str, dict]) -> dict[str, list[IemStation]]:
    groups: dict[str, list[IemStation]] = {}
    for city_cfg in cities.values():
        default_network = city_cfg.get("iem_network")
        for station_icao, info in (city_cfg.get("stations") or {}).items():
            iem_id = info.get("iem_id")
            network = info.get("iem_network") or info.get("network") or default_network
            if not iem_id or not network:
                continue
            groups.setdefault(str(network), []).append(
                IemStation(str(station_icao), str(iem_id), str(network))
            )
    return groups


class IemBatchFetcher:
    def __init__(self, cooldown_s: int | None = None):
        self.cooldown_s = cooldown_s if cooldown_s is not None else v2cfg.V2_IEM_429_COOLDOWN_S
        self.cooldown_until_by_network: dict[str, datetime] = {}
        self.last_status_by_network: dict[str, str] = {}

    def get_cities(self) -> dict[str, dict]:
        return app_cfg.CITIES

    def _is_cooling_down(self, network: str, now: datetime) -> bool:
        until = self.cooldown_until_by_network.get(network)
        return until is not None and now < until

    def _parse_csv(self, text: str, stations: list[IemStation]) -> dict[str, list[dict]]:
        iem_to_icao = {station.iem_id: station.station_icao for station in stations}
        cleaned = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        reader = csv.DictReader(io.StringIO(cleaned))
        rows: dict[str, list[dict]] = {}
        for rec in reader:
            station_id = rec.get("station")
            station_icao = iem_to_icao.get(str(station_id or ""))
            obs_time = rec.get("valid")
            if not station_icao or not obs_time:
                continue
            rows.setdefault(station_icao, []).append(
                {
                    "station": station_icao,
                    "obs_time": obs_time,
                    "temp_f": parse_float(rec.get("tmpf")),
                    "temp_c": None,
                    "dewpoint_f": parse_float(rec.get("dwpf")),
                    "wind_dir": parse_int(rec.get("drct")),
                    "wind_speed_kt": parse_float(rec.get("sknt")),
                    "wind_gust_kt": parse_float(rec.get("gust")),
                    "pressure_mb": parse_float(rec.get("mslp")),
                    "visibility_mi": parse_float(rec.get("vsby")),
                    "sky_condition": rec.get("skyc1"),
                    "precip_1hr_in": parse_float(rec.get("p01i")),
                    "source": "iem",
                }
            )
        return rows

    @staticmethod
    def _iso_z(value: datetime) -> str:
        return value.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

    async def fetch_all(
        self,
        client: httpx.AsyncClient,
        *,
        now: datetime | None = None,
    ) -> dict[str, list[dict]]:
        now = now or datetime.now(timezone.utc)
        start = now - timedelta(hours=2)
        out: dict[str, list[dict]] = {}
        groups = group_iem_stations_by_network(self.get_cities())
        active_groups: dict[str, list[IemStation]] = {}
        for network, stations in groups.items():
            if self._is_cooling_down(network, now):
                self.last_status_by_network[network] = "cooldown_active"
                continue
            active_groups[network] = stations

        if not active_groups:
            return out

        active_stations = [station for stations in active_groups.values() for station in stations]
        params = {
            "station": ",".join(station.iem_id for station in active_stations),
            "network": ",".join(active_groups),
            "data": "tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp",
            "tz": "UTC",
            "format": "onlycomma",
            "latlon": "no",
            "elev": "no",
            "sts": self._iso_z(start),
            "ets": self._iso_z(now),
        }
        try:
            resp = await client.get(app_cfg.IEM_BASE, params=params, timeout=30)
            if resp.status_code in {429, 503}:
                self._start_cooldown_for_networks(active_groups, now, str(resp.status_code))
                return out
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {429, 503}:
                self._start_cooldown_for_networks(
                    active_groups,
                    now,
                    str(exc.response.status_code),
                )
                return out
            for network in active_groups:
                self.last_status_by_network[network] = type(exc).__name__
            log.warning("IEM batch failed: %s", exc)
            return out
        except httpx.HTTPError as exc:
            for network in active_groups:
                self.last_status_by_network[network] = type(exc).__name__
            log.warning("IEM batch failed: %s", exc)
            return out

        parsed = self._parse_csv(resp.text, active_stations)
        for station, rows in parsed.items():
            out.setdefault(station, []).extend(rows)
        for network in active_groups:
            self.last_status_by_network[network] = "ok"
        return out

    def _start_cooldown(self, network: str, now: datetime) -> None:
        self.cooldown_until_by_network[network] = now + timedelta(seconds=self.cooldown_s)
        self.last_status_by_network[network] = "429_cooldown"

    def _start_cooldown_for_networks(
        self,
        networks: dict[str, list[IemStation]],
        now: datetime,
        status_code: str,
    ) -> None:
        for network in networks:
            self.cooldown_until_by_network[network] = now + timedelta(seconds=self.cooldown_s)
            self.last_status_by_network[network] = f"{status_code}_cooldown"
