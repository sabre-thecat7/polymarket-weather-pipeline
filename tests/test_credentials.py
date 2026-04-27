"""Tests for config/credentials.py — registry, validator, and ops_metrics helper.

Because ``Credential`` is a frozen dataclass, we cannot patch its ``resolver``
attribute directly.  Instead we patch the underlying module-level resolver
functions that the Credential objects reference, or we build a temporary
CREDENTIALS tuple with inline lambdas and patch
``config.credentials.CREDENTIALS``.
"""

from __future__ import annotations

from unittest.mock import patch

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _names_in_credentials():
    from config.credentials import CREDENTIALS

    return [c.name for c in CREDENTIALS]


def _make_cred(name, resolver, required_for="always"):
    """Build a Credential with a custom resolver for testing."""
    from config.credentials import Credential

    return Credential(
        name=name,
        resolver=resolver,
        required_for=required_for,
        description="test",
        how_to_set="test_how_to_set",
    )


# ---------------------------------------------------------------------------
# Test 1: Registry completeness
# ---------------------------------------------------------------------------


def test_credentials_constant_has_all_expected_names():
    names = _names_in_credentials()
    assert "OPEN_METEO_API_KEY" in names
    assert "WU_API_KEY" in names
    assert "POLY_BUILDER_API_KEY" in names
    assert "POLY_BUILDER_SECRET" in names
    assert "POLY_BUILDER_PASSPHRASE" in names
    assert "POLY_PRIVATE_KEY" in names


# ---------------------------------------------------------------------------
# Test 2: ok=True when all present
# ---------------------------------------------------------------------------


def test_validate_returns_ok_when_all_present():
    from config.credentials import validate_required_credentials

    fake_creds = (
        _make_cred("FAKE_KEY_A", lambda: "some-value", required_for="always"),
        _make_cred("FAKE_KEY_B", lambda: "other-value", required_for="always"),
    )
    with patch("config.credentials.CREDENTIALS", fake_creds):
        result = validate_required_credentials("always")

    assert result["ok"] is True
    assert result["missing"] == []
    assert result["checked"] == 2


# ---------------------------------------------------------------------------
# Test 3: Missing hard-required credential
# ---------------------------------------------------------------------------


def test_validate_flags_missing_hard_required():
    from config.credentials import validate_required_credentials

    fake_creds = (
        _make_cred("PRESENT_KEY", lambda: "has-value", required_for="always"),
        _make_cred("MISSING_KEY", lambda: "", required_for="always"),
    )
    with patch("config.credentials.CREDENTIALS", fake_creds):
        result = validate_required_credentials("always")

    assert result["ok"] is False
    assert "MISSING_KEY" in result["missing"]
    assert "PRESENT_KEY" not in result["missing"]
    assert result["checked"] == 2


# ---------------------------------------------------------------------------
# Test 4: Scope filtering — scheduler cred absent doesn't affect "always" scope
# ---------------------------------------------------------------------------


def test_validate_flags_missing_soft_required():
    """A 'scheduler'-scoped credential missing does not affect 'always' scope check."""
    from config.credentials import validate_required_credentials

    fake_creds = (
        _make_cred("ALWAYS_KEY", lambda: "present", required_for="always"),
        _make_cred("SCHED_KEY", lambda: "", required_for="scheduler"),
    )
    with patch("config.credentials.CREDENTIALS", fake_creds):
        result_always = validate_required_credentials("always")

    # The scheduler cred is not in scope for "always"
    assert result_always["ok"] is True
    assert "SCHED_KEY" not in result_always["missing"]
    assert "SCHED_KEY" not in result_always["warnings"]


# ---------------------------------------------------------------------------
# Test 5: Resolver exception → flagged as missing, no crash
# ---------------------------------------------------------------------------


def test_validate_handles_resolver_exception():
    from config.credentials import validate_required_credentials

    def _bad_resolver():
        raise RuntimeError("Keychain access denied")

    fake_creds = (_make_cred("BROKEN_KEY", _bad_resolver, required_for="always"),)
    with patch("config.credentials.CREDENTIALS", fake_creds):
        # Must NOT raise
        result = validate_required_credentials("always")

    assert "BROKEN_KEY" in result["missing"]
    assert result["ok"] is False


# ---------------------------------------------------------------------------
# Test 6: Scope filtering — live cred absent fails "live" but not "always"
# ---------------------------------------------------------------------------


def test_validate_scope_filtering():
    from config.credentials import validate_required_credentials

    fake_creds = (
        _make_cred("ALWAYS_KEY", lambda: "present", required_for="always"),
        _make_cred("LIVE_KEY", lambda: "", required_for="live"),
    )
    with patch("config.credentials.CREDENTIALS", fake_creds):
        result_always = validate_required_credentials("always")
        result_live = validate_required_credentials("live")

    # "always" scope does not include live creds
    assert "LIVE_KEY" not in result_always["missing"]
    assert result_always["ok"] is True

    # "live" scope includes always + live creds — LIVE_KEY is missing → fail
    assert "LIVE_KEY" in result_live["missing"]
    assert result_live["ok"] is False


# ---------------------------------------------------------------------------
# Test 7: print_report includes remediation hint when a cred is missing
# ---------------------------------------------------------------------------


def test_print_report_includes_remediation_hint(capsys):
    from config.credentials import print_credentials_report

    fake_creds = (_make_cred("MISSING_KEY", lambda: "", required_for="always"),)
    with patch("config.credentials.CREDENTIALS", fake_creds):
        with patch("config.credentials._BY_NAME", {"MISSING_KEY": fake_creds[0]}):
            print_credentials_report("always")

    captured = capsys.readouterr()
    assert "test_how_to_set" in captured.out
    assert "MISSING_KEY" in captured.out


# ---------------------------------------------------------------------------
# Test 8: _compute_credentials_metrics returns zeros when all present
# ---------------------------------------------------------------------------


def test_credentials_metrics_zero_when_all_present():
    from v2.ops_monitor import _compute_credentials_metrics

    with patch(
        "config.credentials.validate_required_credentials",
        return_value={
            "ok": True,
            "missing": [],
            "warnings": [],
            "checked": 1,
            "details": [],
        },
    ):
        metrics = _compute_credentials_metrics()

    assert metrics["credentials_missing_count"] == 0
    assert metrics["credentials_missing_names"] == ""


# ---------------------------------------------------------------------------
# Test 9: _compute_credentials_metrics count matches missing + warnings
# ---------------------------------------------------------------------------


def test_credentials_metrics_count_matches_missing():
    from v2.ops_monitor import _compute_credentials_metrics

    with patch(
        "config.credentials.validate_required_credentials",
        return_value={
            "ok": False,
            "missing": ["OPEN_METEO_API_KEY", "WU_API_KEY"],
            "warnings": ["POLY_BUILDER_API_KEY"],
            "checked": 3,
            "details": [],
        },
    ):
        metrics = _compute_credentials_metrics()

    assert metrics["credentials_missing_count"] == 3  # 2 missing + 1 warning
    names = metrics["credentials_missing_names"].split(",")
    assert "OPEN_METEO_API_KEY" in names
    assert "WU_API_KEY" in names
    assert "POLY_BUILDER_API_KEY" in names
