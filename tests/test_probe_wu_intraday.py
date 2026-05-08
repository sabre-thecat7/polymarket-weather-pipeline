import json
from dataclasses import asdict
from datetime import datetime, timezone

import httpx

from scripts.probe_wu_intraday import build_wu_request, parse_wu_observations, sanitize_http_error


def test_build_wu_request_uses_city_local_date():
    req = build_wu_request(
        station="KLGA",
        country="US",
        api_key="secret-key",
        units="e",
        local_date="2026-05-08",
    )

    assert req.location == "KLGA:9:US"
    assert req.params["startDate"] == "20260508"
    assert req.params["endDate"] == "20260508"
    assert req.params["apiKey"] == "secret-key"


def test_parse_wu_observations_preserves_latest_time_and_running_max():
    parsed = parse_wu_observations(
        [
            {"valid_time_gmt": 1778220000, "temp": 54},
            {"valid_time_gmt": 1778223600, "temp": 58},
        ],
        as_of=datetime.fromtimestamp(1778225400, timezone.utc),
    )

    assert parsed.n_obs == 2
    assert parsed.running_max == 58
    assert parsed.latest_obs_utc == "2026-05-08T07:00:00+00:00"
    assert parsed.latest_obs_age_min == 30.0


def test_parse_wu_observations_requires_valid_time_gmt():
    parsed = parse_wu_observations([{"temp": 54, "obsTimeUtc": "hidden"}])

    assert parsed.failure_class == "missing_valid_time_gmt"
    assert parsed.sample_keys == ["obsTimeUtc", "temp"]


def test_parse_wu_observations_ignores_non_finite_temps():
    parsed = parse_wu_observations(
        [
            {"valid_time_gmt": 1778220000, "temp": "NaN"},
            {"valid_time_gmt": 1778223600, "temp": 58},
        ],
        as_of=datetime.fromtimestamp(1778225400, timezone.utc),
    )

    assert parsed.n_obs == 2
    assert parsed.running_max == 58
    assert parsed.latest_obs_utc == "2026-05-08T07:00:00+00:00"
    assert parsed.latest_obs_age_min == 30.0
    json.dumps([asdict(parsed)], allow_nan=False)


def test_parse_wu_observations_keeps_latest_time_when_all_temps_invalid():
    parsed = parse_wu_observations(
        [
            {"valid_time_gmt": 1778220000, "temp": "NaN"},
            {"valid_time_gmt": 1778223600, "temp": None},
        ],
        as_of=datetime.fromtimestamp(1778225400, timezone.utc),
    )

    assert parsed.n_obs == 2
    assert parsed.running_max is None
    assert parsed.latest_obs_utc == "2026-05-08T07:00:00+00:00"
    assert parsed.latest_obs_age_min == 30.0


def test_parse_wu_observations_uses_first_malformed_sample_keys():
    parsed = parse_wu_observations(
        [
            {"valid_time_gmt": 1778220000, "temp": 54},
            {"obsTimeUtc": "hidden", "temp": 58, "quality": "bad"},
        ]
    )

    assert parsed.failure_class == "missing_valid_time_gmt"
    assert parsed.sample_keys == ["obsTimeUtc", "quality", "temp"]


def test_sanitize_http_error_excludes_url_and_api_key():
    request = httpx.Request("GET", "https://example.test/path?apiKey=secret-key")
    response = httpx.Response(400, request=request)
    exc = httpx.HTTPStatusError(
        "bad url https://example.test/path?apiKey=secret-key", request=request, response=response
    )

    assert sanitize_http_error("KDAL", exc) == {
        "station": "KDAL",
        "status_code": 400,
        "failure_class": "http_status_error",
    }
