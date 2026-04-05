"""Model Registry: declarative routing for model variants (#44/#47).

Code-driven registry that maps (city, lead_hours, exchange) → primary + shadow
model configs. Replaces hardcoded Strategy G routing in signal_engine.py and
model_server.py with a single source of truth.

Extensible for: Kalshi exchange, per-city XGB, weighted ensembles, conformal
prediction variants — all without signal engine code changes.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

log = logging.getLogger(__name__)

# US cities (fahrenheit) — derived from config, same source of truth as model_server
_US_CITIES: set[str] = set()
_INTL_CITIES: set[str] = set()


def _init_city_sets():
    """Populate US/INTL city sets from config.CITIES."""
    global _US_CITIES, _INTL_CITIES
    for city_name, city_cfg in config.CITIES.items():
        if city_cfg.get("temperature_unit") == "celsius":
            _INTL_CITIES.add(city_name)
        else:
            _US_CITIES.add(city_name)


_init_city_sets()


def is_us(city: str) -> bool:
    return city in _US_CITIES


@dataclass(frozen=True)
class ModelConfig:
    """A model variant registration."""

    name: str  # "ols", "xgb"
    variant: str  # "ols_base", "ols_conformal", "xgb_base", "xgb_cqr"
    region: str  # "US", "INTL", "*"
    leads: list[int] = field(default_factory=lambda: [0, 24])
    role: str = "primary"  # "primary" | "shadow" | "disabled"
    predict_fn: str = "predict"  # method name on ModelServer
    exchange: str = "polymarket"  # "polymarket" | "kalshi"

    def matches(self, city: str, lead_hours: int, exchange: str = "polymarket") -> bool:
        """Check if this config applies to the given query."""
        if self.exchange != exchange:
            return False
        if lead_hours not in self.leads:
            return False
        if self.region == "*":
            return True
        if self.region == "US" and is_us(city):
            return True
        if self.region == "INTL" and not is_us(city):
            return True
        return False


# ── Default registry entries (reproduce current Strategy G routing) ──────

_DEFAULT_ENTRIES: list[ModelConfig] = [
    # US: OLS primary for all leads
    ModelConfig(
        name="ols",
        variant="ols_base",
        region="US",
        leads=[0, 24],
        role="primary",
        predict_fn="predict",
    ),
    # US: XGB shadow for all leads
    ModelConfig(
        name="xgb",
        variant="xgb_base",
        region="US",
        leads=[0, 24],
        role="shadow",
        predict_fn="predict_xgb",
    ),
    # INTL D-0: XGB primary
    ModelConfig(
        name="xgb",
        variant="xgb_base",
        region="INTL",
        leads=[0],
        role="primary",
        predict_fn="predict_xgb",
    ),
    # INTL D-0: OLS shadow
    ModelConfig(
        name="ols",
        variant="ols_base",
        region="INTL",
        leads=[0],
        role="shadow",
        predict_fn="predict",
    ),
    # INTL D-1: OLS primary (XGB D-1 PF 0.57 — not trusted)
    ModelConfig(
        name="ols",
        variant="ols_base",
        region="INTL",
        leads=[24],
        role="primary",
        predict_fn="predict",
    ),
    # INTL D-1: XGB shadow (was disabled — PF 0.57 pre-seasonal.
    # Re-enabled as shadow Apr 5 to collect post-seasonal data. Evaluate Apr 13.)
    ModelConfig(
        name="xgb",
        variant="xgb_base",
        region="INTL",
        leads=[24],
        role="shadow",
        predict_fn="predict_xgb",
    ),
    # ── Kalshi exchange variants (NWS-trained, disabled until K4 wires them) ──
    ModelConfig(
        name="ols",
        variant="ols_nws",
        region="US",
        leads=[0, 24],
        role="disabled",  # Enabled when Kalshi signal engine is built (K4)
        predict_fn="predict",
        exchange="kalshi",
    ),
    ModelConfig(
        name="xgb",
        variant="xgb_nws",
        region="US",
        leads=[0, 24],
        role="disabled",
        predict_fn="predict_xgb",
        exchange="kalshi",
    ),
]


class ModelRegistry:
    """Code-driven model registry. Maps (city, lead, exchange) → model configs.

    Usage:
        registry = ModelRegistry()  # loads defaults
        primary = registry.get_primary("NYC", 0)       # → ModelConfig(ols_base)
        shadows = registry.get_shadows("NYC", 0)        # → [ModelConfig(xgb_base)]
        shadows = registry.get_shadows("Tokyo", 24)      # → [] (xgb disabled)
    """

    def __init__(self, entries: list[ModelConfig] | None = None):
        self._entries = list(entries) if entries is not None else list(_DEFAULT_ENTRIES)

    @property
    def entries(self) -> list[ModelConfig]:
        return list(self._entries)

    def add(self, config: ModelConfig):
        """Add a model config to the registry."""
        self._entries.append(config)

    def remove(self, variant: str):
        """Remove all entries with the given variant name."""
        self._entries = [e for e in self._entries if e.variant != variant]

    def get_primary(
        self, city: str, lead_hours: int, exchange: str = "polymarket"
    ) -> ModelConfig | None:
        """Get the primary model config for a (city, lead, exchange) tuple.

        Returns None if no primary is registered (e.g., Kalshi with no entries).
        """
        for entry in self._entries:
            if entry.role == "primary" and entry.matches(city, lead_hours, exchange):
                return entry
        return None

    def get_shadows(
        self, city: str, lead_hours: int, exchange: str = "polymarket"
    ) -> list[ModelConfig]:
        """Get all shadow model configs for a (city, lead, exchange) tuple.

        Disabled entries are excluded. Returns empty list if no shadows.
        """
        return [
            e for e in self._entries if e.role == "shadow" and e.matches(city, lead_hours, exchange)
        ]

    def get_all(
        self, city: str, lead_hours: int, exchange: str = "polymarket"
    ) -> list[ModelConfig]:
        """Get all matching configs (primary + shadow, excluding disabled)."""
        return [
            e
            for e in self._entries
            if e.role in ("primary", "shadow") and e.matches(city, lead_hours, exchange)
        ]
