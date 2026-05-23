from v2.observation_sources import (
    D0_FULL_CONFIDENCE_SOURCES,
    D0_REDUCED_CONFIDENCE_SOURCES,
    OBSERVATION_SOURCE_PRIORITY,
    normalize_observation_source,
    observation_source_rank,
)


def test_normalize_observation_source_aliases() -> None:
    assert normalize_observation_source("WU_INTRADAY") == "wu_intraday"
    assert normalize_observation_source("iem") == "iem_asos"
    assert normalize_observation_source("asos") == "iem_asos"
    assert normalize_observation_source("METAR") == "metar"
    assert normalize_observation_source("nws") == "nws_latest"
    assert normalize_observation_source("current") == "open_meteo_proxy"
    assert normalize_observation_source("open_meteo") == "open_meteo_proxy"
    assert normalize_observation_source("unknown") is None


def test_d0_running_max_priority_order() -> None:
    assert observation_source_rank("wu_intraday") == 0
    assert observation_source_rank("iem_asos") == 1
    assert observation_source_rank("metar") == 2
    assert observation_source_rank("nws_latest") == 3
    assert observation_source_rank("open_meteo_proxy") == 4
    assert observation_source_rank("unknown") == 999
    assert OBSERVATION_SOURCE_PRIORITY["iem_asos"] < OBSERVATION_SOURCE_PRIORITY["metar"]
    assert OBSERVATION_SOURCE_PRIORITY["metar"] < OBSERVATION_SOURCE_PRIORITY["nws_latest"]


def test_d0_source_confidence_groups() -> None:
    assert D0_FULL_CONFIDENCE_SOURCES == {"wu_intraday", "iem_asos", "metar"}
    assert D0_REDUCED_CONFIDENCE_SOURCES == {"nws_latest", "open_meteo_proxy"}
