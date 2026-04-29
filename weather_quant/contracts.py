"""Pydantic contracts for V3 weather market decision boundaries.

These models validate data as it crosses boundaries: source adapters, hot cache
payloads, durable records, replay fixtures, and order-intent handoff. Keep the
math-heavy internals free to use lighter structures once inputs are validated.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MARKET_KEY_HIGHEST_TEMPERATURE = "polymarket.weather.highest_temperature"

NonEmptyStr = Annotated[str, Field(min_length=1)]
Probability = Annotated[float, Field(ge=0.0, le=1.0)]
ClobPrice = Annotated[float, Field(gt=0.0, lt=1.0)]
NonNegativeFloat = Annotated[float, Field(ge=0.0)]
PositiveFloat = Annotated[float, Field(gt=0.0)]
Side = Literal["YES", "NO"]


class TemperatureUnit(StrEnum):
    """Supported temperature regimes for weather contracts."""

    CELSIUS = "celsius"
    FAHRENHEIT = "fahrenheit"


class WeatherQuantModel(BaseModel):
    """Shared strict defaults for V3 boundary contracts."""

    model_config = ConfigDict(
        allow_inf_nan=False,
        extra="forbid",
        frozen=True,
        validate_assignment=True,
    )


def _ensure_aware_datetime(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value


def _ensure_finite_mapping(mapping: dict[str, float], field_name: str) -> dict[str, float]:
    for key, value in mapping.items():
        if not key:
            raise ValueError(f"{field_name} keys must be non-empty")
        if not math.isfinite(value):
            raise ValueError(f"{field_name}.{key} must be finite")
    return mapping


class Bucket(WeatherQuantModel):
    """A resolved temperature bucket for a market."""

    bucket_id: NonEmptyStr
    label: NonEmptyStr
    unit: TemperatureUnit
    lower: float | None = None
    upper: float | None = None
    lower_inclusive: bool = True
    upper_inclusive: bool = True

    @model_validator(mode="after")
    def validate_bounds(self) -> Bucket:
        if self.lower is None and self.upper is None:
            raise ValueError("bucket must have at least one bound")
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError("bucket lower bound cannot exceed upper bound")
        return self


class MarketIdentity(WeatherQuantModel):
    """Stable identity for one city/date/high-temperature contract family."""

    market_key: NonEmptyStr = MARKET_KEY_HIGHEST_TEMPERATURE
    platform: Literal["polymarket"] = "polymarket"
    city: NonEmptyStr
    market_date: date
    lead_hours: int = Field(ge=0, le=240)
    unit: TemperatureUnit
    resolver: NonEmptyStr = "wunderground_daily_max"
    bucket_schema_version: NonEmptyStr = "v1"
    condition_id: str | None = None
    market_slug: str | None = None


class BucketProbability(WeatherQuantModel):
    """Probability assigned to one market bucket."""

    bucket_id: NonEmptyStr
    probability: Probability


class ForecastDistribution(WeatherQuantModel):
    """Model belief available at the decision cutoff."""

    forecast_distribution_id: NonEmptyStr
    market: MarketIdentity
    model_version_id: NonEmptyStr
    generated_at: datetime
    data_cutoff_at: datetime
    bucket_probabilities: tuple[BucketProbability, ...] = Field(min_length=1)
    calibration_version_id: str | None = None
    feature_spec_hash: str | None = None

    @field_validator("generated_at", "data_cutoff_at")
    @classmethod
    def datetimes_must_be_aware(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, "forecast datetime")

    @model_validator(mode="after")
    def validate_probabilities(self) -> ForecastDistribution:
        bucket_ids = [item.bucket_id for item in self.bucket_probabilities]
        if len(bucket_ids) != len(set(bucket_ids)):
            raise ValueError("bucket probabilities must have unique bucket_id values")
        total = sum(item.probability for item in self.bucket_probabilities)
        if not math.isclose(total, 1.0, rel_tol=0.0, abs_tol=1e-6):
            raise ValueError(f"bucket probabilities must sum to 1.0, got {total:.12f}")
        if self.data_cutoff_at > self.generated_at:
            raise ValueError("data_cutoff_at cannot be after generated_at")
        return self


class BucketQuote(WeatherQuantModel):
    """Executable or observed CLOB prices for one bucket."""

    bucket_id: NonEmptyStr
    observed_at: datetime
    yes_token_id: str | None = None
    no_token_id: str | None = None
    yes_bid: ClobPrice | None = None
    yes_ask: ClobPrice | None = None
    no_bid: ClobPrice | None = None
    no_ask: ClobPrice | None = None
    yes_bid_depth_usd: NonNegativeFloat | None = None
    yes_ask_depth_usd: NonNegativeFloat | None = None
    no_bid_depth_usd: NonNegativeFloat | None = None
    no_ask_depth_usd: NonNegativeFloat | None = None

    @field_validator("observed_at")
    @classmethod
    def observed_at_must_be_aware(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, "observed_at")

    @model_validator(mode="after")
    def validate_quote(self) -> BucketQuote:
        prices = (self.yes_bid, self.yes_ask, self.no_bid, self.no_ask)
        if all(price is None for price in prices):
            raise ValueError("quote must include at least one bid/ask price")
        if self.yes_bid is not None and self.yes_ask is not None and self.yes_bid > self.yes_ask:
            raise ValueError("YES bid cannot exceed YES ask")
        if self.no_bid is not None and self.no_ask is not None and self.no_bid > self.no_ask:
            raise ValueError("NO bid cannot exceed NO ask")
        return self


class MarketSurface(WeatherQuantModel):
    """Market state used by a decision."""

    market_surface_id: NonEmptyStr
    market: MarketIdentity
    as_of: datetime
    source: Literal["clob_ws", "rest_snapshot", "replay", "manual"]
    quotes: tuple[BucketQuote, ...] = Field(min_length=1)

    @field_validator("as_of")
    @classmethod
    def as_of_must_be_aware(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, "as_of")

    @model_validator(mode="after")
    def validate_quotes(self) -> MarketSurface:
        bucket_ids = [quote.bucket_id for quote in self.quotes]
        if len(bucket_ids) != len(set(bucket_ids)):
            raise ValueError("market surface quotes must have unique bucket_id values")
        if any(quote.observed_at > self.as_of for quote in self.quotes):
            raise ValueError("quote observed_at cannot be after market surface as_of")
        return self


class CandidateOrder(WeatherQuantModel):
    """Potential order considered by the decision policy."""

    bucket_id: NonEmptyStr
    side: Side
    limit_price: ClobPrice
    size_usd: PositiveFloat
    token_id: str | None = None
    reason_codes: tuple[NonEmptyStr, ...] = ()


class PayoffVector(WeatherQuantModel):
    """Outcome-dependent P&L for a candidate selected portfolio."""

    payoff_vector_id: NonEmptyStr
    currency: Literal["USDC"] = "USDC"
    cost_usd: NonNegativeFloat
    max_exposure_usd: NonNegativeFloat
    outcome_payoffs: dict[str, float] = Field(min_length=1)

    @field_validator("outcome_payoffs")
    @classmethod
    def payoff_values_must_be_finite(cls, value: dict[str, float]) -> dict[str, float]:
        return _ensure_finite_mapping(value, "outcome_payoffs")

    @property
    def worst_case_usd(self) -> float:
        return min(self.outcome_payoffs.values())

    @property
    def best_case_usd(self) -> float:
        return max(self.outcome_payoffs.values())


class MarketDecision(WeatherQuantModel):
    """Central V3 trade/pass record."""

    decision_id: NonEmptyStr
    market: MarketIdentity
    decided_at: datetime
    data_cutoff_at: datetime
    forecast_distribution_id: NonEmptyStr
    market_surface_id: NonEmptyStr
    policy_version_id: NonEmptyStr
    decision: Literal["trade", "pass"]
    candidate_orders: tuple[CandidateOrder, ...] = ()
    selected_orders: tuple[CandidateOrder, ...] = ()
    payoff_vector: PayoffVector | None = None
    reason_codes: tuple[NonEmptyStr, ...] = ()
    model_version_ids: tuple[NonEmptyStr, ...] = Field(min_length=1)
    calibration_version_ids: tuple[NonEmptyStr, ...] = ()

    @field_validator("decided_at", "data_cutoff_at")
    @classmethod
    def decision_datetimes_must_be_aware(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, "decision datetime")

    @model_validator(mode="after")
    def validate_decision(self) -> MarketDecision:
        if self.data_cutoff_at > self.decided_at:
            raise ValueError("data_cutoff_at cannot be after decided_at")
        if self.decision == "trade" and not self.selected_orders:
            raise ValueError("trade decision requires at least one selected order")
        if self.decision == "trade" and self.payoff_vector is None:
            raise ValueError("trade decision requires a payoff vector")
        if self.decision == "pass" and self.selected_orders:
            raise ValueError("pass decision cannot have selected orders")
        return self


class OrderIntent(WeatherQuantModel):
    """Recoverable order handoff from V3 into the execution gate/OMS adapter."""

    order_intent_id: NonEmptyStr
    decision_id: NonEmptyStr
    market: MarketIdentity
    created_at: datetime
    bucket_id: NonEmptyStr
    side: Side
    token_id: NonEmptyStr
    limit_price: ClobPrice
    size_usd: PositiveFloat
    time_in_force: Literal["GTC", "FOK", "IOC"] = "GTC"
    status: Literal["created", "blocked", "submitted", "acked", "rejected", "cancelled"] = "created"
    idempotency_key: NonEmptyStr
    reason_codes: tuple[NonEmptyStr, ...] = ()

    @field_validator("created_at")
    @classmethod
    def created_at_must_be_aware(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, "created_at")
