from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError

from weather_quant.contracts import (
    Bucket,
    BucketProbability,
    BucketQuote,
    CandidateOrder,
    ForecastDistribution,
    MarketDecision,
    MarketIdentity,
    MarketSurface,
    OrderIntent,
    PayoffVector,
    TemperatureUnit,
)


def _market() -> MarketIdentity:
    return MarketIdentity(
        city="Singapore",
        market_date=date(2026, 4, 29),
        lead_hours=24,
        unit=TemperatureUnit.CELSIUS,
        condition_id="condition-1",
    )


def _now() -> datetime:
    return datetime(2026, 4, 28, 12, 0, tzinfo=UTC)


def _payoff() -> PayoffVector:
    return PayoffVector(
        payoff_vector_id="payoff-1",
        cost_usd=10.0,
        max_exposure_usd=10.0,
        outcome_payoffs={"bucket-a": 4.0, "bucket-b": -10.0},
    )


def _order() -> CandidateOrder:
    return CandidateOrder(bucket_id="bucket-a", side="YES", limit_price=0.42, size_usd=10.0)


def test_bucket_requires_at_least_one_bound() -> None:
    with pytest.raises(ValidationError, match="at least one bound"):
        Bucket(bucket_id="open", label="Any temp", unit=TemperatureUnit.CELSIUS)


def test_forecast_distribution_requires_probability_sum_to_one() -> None:
    with pytest.raises(ValidationError, match="sum to 1.0"):
        ForecastDistribution(
            forecast_distribution_id="forecast-1",
            market=_market(),
            model_version_id="ols-v1",
            generated_at=_now(),
            data_cutoff_at=_now() - timedelta(minutes=5),
            bucket_probabilities=(
                BucketProbability(bucket_id="bucket-a", probability=0.6),
                BucketProbability(bucket_id="bucket-b", probability=0.3),
            ),
        )


def test_forecast_distribution_rejects_naive_datetimes() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        ForecastDistribution(
            forecast_distribution_id="forecast-1",
            market=_market(),
            model_version_id="ols-v1",
            generated_at=datetime(2026, 4, 28, 12, 0),
            data_cutoff_at=datetime(2026, 4, 28, 11, 55),
            bucket_probabilities=(BucketProbability(bucket_id="bucket-a", probability=1.0),),
        )


def test_market_surface_rejects_crossed_yes_book() -> None:
    with pytest.raises(ValidationError, match="YES bid cannot exceed YES ask"):
        MarketSurface(
            market_surface_id="surface-1",
            market=_market(),
            as_of=_now(),
            source="clob_ws",
            quotes=(
                BucketQuote(
                    bucket_id="bucket-a",
                    observed_at=_now(),
                    yes_bid=0.61,
                    yes_ask=0.60,
                ),
            ),
        )


def test_market_surface_rejects_duplicate_bucket_quotes() -> None:
    quote = BucketQuote(bucket_id="bucket-a", observed_at=_now(), yes_bid=0.40)
    with pytest.raises(ValidationError, match="unique bucket_id"):
        MarketSurface(
            market_surface_id="surface-1",
            market=_market(),
            as_of=_now(),
            source="clob_ws",
            quotes=(quote, quote),
        )


def test_payoff_vector_rejects_non_finite_values() -> None:
    with pytest.raises(ValidationError):
        PayoffVector(
            payoff_vector_id="payoff-1",
            cost_usd=10.0,
            max_exposure_usd=10.0,
            outcome_payoffs={"bucket-a": float("nan")},
        )


def test_trade_decision_requires_selected_order_and_payoff() -> None:
    with pytest.raises(ValidationError, match="selected order"):
        MarketDecision(
            decision_id="decision-1",
            market=_market(),
            decided_at=_now(),
            data_cutoff_at=_now() - timedelta(minutes=5),
            forecast_distribution_id="forecast-1",
            market_surface_id="surface-1",
            policy_version_id="policy-v1",
            decision="trade",
            model_version_ids=("ols-v1",),
        )


def test_pass_decision_rejects_selected_orders() -> None:
    with pytest.raises(ValidationError, match="pass decision cannot have selected orders"):
        MarketDecision(
            decision_id="decision-1",
            market=_market(),
            decided_at=_now(),
            data_cutoff_at=_now() - timedelta(minutes=5),
            forecast_distribution_id="forecast-1",
            market_surface_id="surface-1",
            policy_version_id="policy-v1",
            decision="pass",
            selected_orders=(_order(),),
            model_version_ids=("ols-v1",),
        )


def test_valid_trade_decision_round_trips_to_json() -> None:
    decision = MarketDecision(
        decision_id="decision-1",
        market=_market(),
        decided_at=_now(),
        data_cutoff_at=_now() - timedelta(minutes=5),
        forecast_distribution_id="forecast-1",
        market_surface_id="surface-1",
        policy_version_id="policy-v1",
        decision="trade",
        candidate_orders=(_order(),),
        selected_orders=(_order(),),
        payoff_vector=_payoff(),
        reason_codes=("positive_ev",),
        model_version_ids=("ols-v1",),
    )

    restored = MarketDecision.model_validate_json(decision.model_dump_json())
    assert restored == decision
    assert restored.payoff_vector is not None
    assert restored.payoff_vector.worst_case_usd == -10.0


def test_order_intent_forbids_extra_fields_and_bad_price() -> None:
    payload = {
        "order_intent_id": "intent-1",
        "decision_id": "decision-1",
        "market": _market().model_dump(),
        "created_at": _now().isoformat(),
        "bucket_id": "bucket-a",
        "side": "YES",
        "token_id": "token-yes-a",
        "limit_price": 1.01,
        "size_usd": 10.0,
        "idempotency_key": "decision-1:bucket-a:YES",
        "unexpected": "nope",
    }

    with pytest.raises(ValidationError) as exc_info:
        OrderIntent.model_validate(payload)

    errors = exc_info.value.errors()
    assert any(error["type"] == "less_than" for error in errors)
    assert any(error["type"] == "extra_forbidden" for error in errors)
