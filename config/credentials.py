"""Centralized credentials registry + startup validation.

Every secret the system uses is enumerated here. Call
``validate_required_credentials(scope)`` at process start to fail fast
instead of discovering a missing key hours later via silent 401s.

Design rules:
- NEVER print key values. Only name, presence, and a 4-char fingerprint.
- Wallet private keys: present/absent only — no fingerprint.
- Resolvers are called lazily; this module does NOT eagerly resolve keys.
- No circular imports: this module imports from config (the top-level
  module), not the other way round.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Literal

log = logging.getLogger(__name__)

Scope = Literal["always", "live", "v2_runtime", "scheduler"]

# Scopes that are included when a given scope is requested.
# "always" ⊂ every scope; "live" also checks "always", etc.
_SCOPE_INCLUDES: dict[str, set[str]] = {
    "always": {"always"},
    "live": {"always", "live"},
    "v2_runtime": {"always", "v2_runtime"},
    "scheduler": {"always", "scheduler"},
}


@dataclass(frozen=True)
class Credential:
    """Descriptor for a single secret used by the system.

    ``resolver`` is a zero-argument callable that returns the secret value
    (empty string / None means absent).  It may raise — callers must catch.
    ``is_private_key`` suppresses even the 4-char fingerprint in reports.
    """

    name: str
    resolver: Callable[[], str]
    required_for: Scope
    description: str
    how_to_set: str
    is_private_key: bool = False


# ---------------------------------------------------------------------------
# Thin resolver wrappers — we wrap the config.py functions rather than
# copying them, so there is exactly one implementation of each resolver.
# ---------------------------------------------------------------------------


def _open_meteo_resolver() -> str:
    import config  # noqa: PLC0415 — deferred to avoid circular import at parse time

    return config._get_open_meteo_key()


def _wu_resolver() -> str:
    import config  # noqa: PLC0415

    return config._get_wu_api_key()


def _poly_builder_api_key_resolver() -> str:
    """Resolve POLY_BUILDER_API_KEY via env → .env → Keychain."""
    import os  # noqa: PLC0415

    key = os.environ.get("POLY_BUILDER_API_KEY", "")
    if key:
        return key
    try:
        from trading.executor import _get_keychain_secret, _load_env  # noqa: PLC0415

        dotenv = _load_env()
        key = dotenv.get("POLY_BUILDER_API_KEY", "")
        if key:
            return key
        key = _get_keychain_secret("polymarket", "builder_api_key") or ""
    except Exception:
        log.debug("Credentials: POLY_BUILDER_API_KEY keychain lookup failed", exc_info=True)
    return key or ""


def _poly_builder_secret_resolver() -> str:
    import os  # noqa: PLC0415

    key = os.environ.get("POLY_BUILDER_SECRET", "")
    if key:
        return key
    try:
        from trading.executor import _get_keychain_secret, _load_env  # noqa: PLC0415

        dotenv = _load_env()
        key = dotenv.get("POLY_BUILDER_SECRET", "")
        if key:
            return key
        key = _get_keychain_secret("polymarket", "builder_secret") or ""
    except Exception:
        log.debug("Credentials: POLY_BUILDER_SECRET keychain lookup failed", exc_info=True)
    return key or ""


def _poly_builder_passphrase_resolver() -> str:
    import os  # noqa: PLC0415

    key = os.environ.get("POLY_BUILDER_PASSPHRASE", "")
    if key:
        return key
    try:
        from trading.executor import _get_keychain_secret, _load_env  # noqa: PLC0415

        dotenv = _load_env()
        key = dotenv.get("POLY_BUILDER_PASSPHRASE", "")
        if key:
            return key
        key = _get_keychain_secret("polymarket", "builder_passphrase") or ""
    except Exception:
        log.debug("Credentials: POLY_BUILDER_PASSPHRASE keychain lookup failed", exc_info=True)
    return key or ""


def _poly_private_key_resolver() -> str:
    """Resolve POLY_PRIVATE_KEY via env → .env → Keychain."""
    import os  # noqa: PLC0415

    key = os.environ.get("POLY_PRIVATE_KEY", "")
    if key:
        return key
    try:
        from trading.executor import _get_private_key  # noqa: PLC0415

        return _get_private_key() or ""
    except Exception:
        # _get_private_key() raises RuntimeError when missing; treat as absent
        log.debug("Credentials: POLY_PRIVATE_KEY lookup failed", exc_info=True)
    return ""


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

CREDENTIALS: tuple[Credential, ...] = (
    Credential(
        name="OPEN_METEO_API_KEY",
        resolver=_open_meteo_resolver,
        required_for="always",
        description="Open Meteo paid tier — forecast, ensemble, archive collectors",
        how_to_set=(
            "security add-generic-password -s openmeteo -a apikey -w '<your_key>'\n"
            "  OR: export OPEN_METEO_API_KEY=<your_key>"
        ),
    ),
    Credential(
        name="WU_API_KEY",
        resolver=_wu_resolver,
        required_for="scheduler",
        description="Weather Underground daily resolution — WU collector uses this for 08:00 UTC cron",
        how_to_set=(
            "security add-generic-password -s weatherunderground -a apikey -w '<your_key>'\n"
            "  OR: export WU_API_KEY=<your_key>"
        ),
    ),
    Credential(
        name="POLY_BUILDER_API_KEY",
        resolver=_poly_builder_api_key_resolver,
        required_for="live",
        description="Polymarket Builder API key — required for live redemptions via Relayer",
        how_to_set=(
            "security add-generic-password -s polymarket -a builder_api_key -w '<your_key>'\n"
            "  OR: export POLY_BUILDER_API_KEY=<your_key>"
        ),
    ),
    Credential(
        name="POLY_BUILDER_SECRET",
        resolver=_poly_builder_secret_resolver,
        required_for="live",
        description="Polymarket Builder API secret — required alongside POLY_BUILDER_API_KEY",
        how_to_set=(
            "security add-generic-password -s polymarket -a builder_secret -w '<your_secret>'\n"
            "  OR: export POLY_BUILDER_SECRET=<your_secret>"
        ),
    ),
    Credential(
        name="POLY_BUILDER_PASSPHRASE",
        resolver=_poly_builder_passphrase_resolver,
        required_for="live",
        description="Polymarket Builder API passphrase — third leg of builder credentials",
        how_to_set=(
            "security add-generic-password -s polymarket -a builder_passphrase -w '<passphrase>'\n"
            "  OR: export POLY_BUILDER_PASSPHRASE=<passphrase>"
        ),
    ),
    Credential(
        name="POLY_PRIVATE_KEY",
        resolver=_poly_private_key_resolver,
        required_for="live",
        description="Ethereum private key — used for CLOB order signing and live redemptions",
        how_to_set=(
            "security add-generic-password -s polymarket -a private_key -w '0x...'\n"
            "  OR: export POLY_PRIVATE_KEY=0x..."
        ),
        is_private_key=True,
    ),
)

# Fast name→credential lookup
_BY_NAME: dict[str, Credential] = {c.name: c for c in CREDENTIALS}


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


def validate_required_credentials(
    scope: Scope,
) -> dict:
    """Check all credentials relevant to *scope*.

    Returns::

        {
            "ok": bool,           # True unless a hard-required credential is missing
            "missing": list[str], # hard-required credentials that are absent
            "warnings": list[str],# soft-required credentials that are absent
                                  # (currently unused — all required creds are hard)
            "checked": int,
            "details": list[dict],
        }

    Each element of ``details``::

        {
            "name": str,
            "present": bool,
            "required": bool,     # True for all creds in scope
            "required_for": str,
            "description": str,
            "how_to_set": str,
        }

    The resolver is wrapped in try/except so a broken resolver (e.g., keychain
    access denied) does not crash the whole validate — the credential is flagged
    as missing and a warning is logged.
    """
    included_scopes = _SCOPE_INCLUDES.get(scope, {"always"})
    relevant = [c for c in CREDENTIALS if c.required_for in included_scopes]

    missing: list[str] = []
    warnings: list[str] = []
    details: list[dict] = []

    for cred in relevant:
        present = False
        try:
            value = cred.resolver()
            present = bool(value)
        except Exception:
            log.warning(
                "Credentials: resolver for %s raised an exception — treating as missing",
                cred.name,
                exc_info=True,
            )
            present = False

        if not present:
            # All in-scope credentials are hard-required for now.
            # Extend here if soft-required semantics are ever needed.
            missing.append(cred.name)

        details.append(
            {
                "name": cred.name,
                "present": present,
                "required": True,
                "required_for": cred.required_for,
                "description": cred.description,
                "how_to_set": cred.how_to_set,
            }
        )

    return {
        "ok": len(missing) == 0,
        "missing": missing,
        "warnings": warnings,
        "checked": len(relevant),
        "details": details,
    }


# ---------------------------------------------------------------------------
# Human-readable printer
# ---------------------------------------------------------------------------


def print_credentials_report(scope: str) -> None:
    """Print a human-readable credential status table to stdout.

    Shows: name, present (yes/no), required_for, and a 4-char fingerprint
    for non-private keys (e.g. ``e1f1***``).  Private keys show only
    ``[private — fingerprint suppressed]``.
    """
    included_scopes = _SCOPE_INCLUDES.get(scope, {"always"})
    relevant = [c for c in CREDENTIALS if c.required_for in included_scopes]

    # Build rows
    rows: list[tuple[str, str, str, str]] = []
    for cred in relevant:
        present = False
        fingerprint = ""
        try:
            value = cred.resolver()
            present = bool(value)
            if present:
                if cred.is_private_key:
                    fingerprint = "[private — fingerprint suppressed]"
                else:
                    # Show first 4 chars then ***
                    fingerprint = value[:4] + "***"
        except Exception:
            present = False
            fingerprint = "[resolver error]"

        rows.append(
            (
                cred.name,
                "YES" if present else "NO ",
                cred.required_for,
                fingerprint,
            )
        )

    col_widths = [
        max(len(r[0]) for r in rows) if rows else 20,
        6,
        12,
        40,
    ]

    header = (
        f"{'NAME':<{col_widths[0]}}  "
        f"{'PRESENT':<{col_widths[1]}}  "
        f"{'SCOPE':<{col_widths[2]}}  "
        f"FINGERPRINT"
    )
    separator = "-" * (sum(col_widths) + 6)

    print(f"\nCredentials report — scope={scope!r}")
    print(separator)
    print(header)
    print(separator)
    for name, present, req_for, fp in rows:
        marker = "" if present == "YES" else "  <-- MISSING"
        print(
            f"{name:<{col_widths[0]}}  "
            f"{present:<{col_widths[1]}}  "
            f"{req_for:<{col_widths[2]}}  "
            f"{fp}{marker}"
        )
    print(separator)

    all_present = all(r[1] == "YES" for r in rows)
    if all_present:
        print(f"Status: OK ({len(rows)} credentials checked)\n")
    else:
        missing_names = [r[0] for r in rows if r[1] != "YES"]
        print(f"Status: MISSING {len(missing_names)}/{len(rows)} credentials: {missing_names}\n")
        for name in missing_names:
            cred = _BY_NAME.get(name)
            if cred:
                print(f"  Fix [{name}]:")
                for line in cred.how_to_set.splitlines():
                    print(f"    {line}")
        print()
