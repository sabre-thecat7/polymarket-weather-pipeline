"""Observation source normalization and D0 running-max priority."""

from __future__ import annotations

OBSERVATION_SOURCE_ALIASES: dict[str, str] = {
    "wu_intraday": "wu_intraday",
    "metar": "metar",
    "iem": "iem_asos",
    "asos": "iem_asos",
    "iem_asos": "iem_asos",
    "nws": "nws_latest",
    "nws_latest": "nws_latest",
    "current": "open_meteo_proxy",
    "open_meteo": "open_meteo_proxy",
    "open_meteo_proxy": "open_meteo_proxy",
}

OBSERVATION_SOURCE_PRIORITY: dict[str, int] = {
    "wu_intraday": 0,
    "iem_asos": 1,
    "metar": 2,
    "nws_latest": 3,
    "open_meteo_proxy": 4,
}

D0_FULL_CONFIDENCE_SOURCES: set[str] = {"wu_intraday", "iem_asos", "metar"}
D0_REDUCED_CONFIDENCE_SOURCES: set[str] = {"nws_latest", "open_meteo_proxy"}


def normalize_observation_source(source: str | None) -> str | None:
    """Return canonical D0 observation source label."""
    return OBSERVATION_SOURCE_ALIASES.get(str(source or "").strip().lower())


def observation_source_rank(source: str | None, default: int = 999) -> int:
    """Return lower-is-better D0 running-max source rank."""
    normalized = normalize_observation_source(source)
    if normalized is None:
        return default
    return OBSERVATION_SOURCE_PRIORITY.get(normalized, default)
