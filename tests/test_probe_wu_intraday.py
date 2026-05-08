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
