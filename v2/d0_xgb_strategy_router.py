"""Pure deterministic strategy routing for D0 XGB live candidates."""

from __future__ import annotations

from dataclasses import dataclass

from v2 import config as v2cfg


@dataclass(frozen=True)
class D0XGBStrategyContext:
    side: str | None
    price: float | None = None
    price_tier: str | None = None
    edge: float | None = None
    edge_bucket: str | None = None
    hours_to_peak: float | None = None
    local_hour: int | None = None
    observed_max_source: str | None = None
    city_date_open_mtm: float | None = None
    city_date_near_zero_open_count: int = 0
    max_position_usd: float | None = None
    router_enabled: bool = v2cfg.V2_D0_XGB_STRATEGY_ROUTER_ENABLED
    router_version: str = v2cfg.V2_D0_XGB_STRATEGY_ROUTER_VERSION
    yes_defensive_multiplier: float = v2cfg.V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER
    yes_lotto_multiplier: float = v2cfg.V2_D0_XGB_YES_LOTTO_MULTIPLIER
    short_peak_multiplier: float = v2cfg.V2_D0_XGB_SHORT_PEAK_MULTIPLIER
    local_noon_multiplier: float = v2cfg.V2_D0_XGB_LOCAL_NOON_MULTIPLIER
    city_drawdown_multiplier: float = v2cfg.V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER
    iem_multiplier: float = v2cfg.V2_D0_XGB_IEM_MULTIPLIER
    city_drawdown_usd: float = v2cfg.V2_D0_XGB_CITY_DRAWDOWN_USD
    near_zero_open_count_limit: int = v2cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT


@dataclass(frozen=True)
class D0XGBStrategyDecision:
    label: str
    reasons: tuple[str, ...]
    size_multiplier: float
    max_position_usd: float | None
    router_version: str


def _safe_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _price_tier(ctx: D0XGBStrategyContext) -> str | None:
    if ctx.price_tier:
        return str(ctx.price_tier).strip().lower()
    price = _safe_float(ctx.price)
    if price is None:
        return None
    if price < 0.10:
        return "lotto"
    if price < 0.50:
        return "core"
    if price < 0.70:
        return "mid"
    if price < 0.85:
        return "expensive"
    return "very_expensive"


def classify_d0_xgb_strategy(ctx: D0XGBStrategyContext) -> D0XGBStrategyDecision:
    if not ctx.router_enabled:
        return D0XGBStrategyDecision(
            label="d0_xgb_router_disabled",
            reasons=("router_disabled",),
            size_multiplier=1.0,
            max_position_usd=ctx.max_position_usd,
            router_version=ctx.router_version,
        )

    side = (ctx.side or "").strip().upper()
    reasons: list[str] = []
    candidates: list[tuple[str, float]] = []
    city_date_open_mtm = _safe_float(ctx.city_date_open_mtm)
    city_drawdown_usd = _safe_float(ctx.city_drawdown_usd)
    near_zero_open_count = _safe_int(ctx.city_date_near_zero_open_count)
    near_zero_open_count_limit = _safe_int(ctx.near_zero_open_count_limit)
    hours_to_peak = _safe_float(ctx.hours_to_peak)
    local_hour = _safe_int(ctx.local_hour)

    if (
        city_date_open_mtm is not None
        and city_drawdown_usd is not None
        and city_date_open_mtm <= city_drawdown_usd
    ):
        reasons.append(f"city_date_open_mtm<={ctx.city_drawdown_usd}")
        candidates.append(("d0_xgb_city_drawdown_defensive", ctx.city_drawdown_multiplier))
    if (
        near_zero_open_count is not None
        and near_zero_open_count_limit is not None
        and near_zero_open_count >= near_zero_open_count_limit
    ):
        reasons.append(f"near_zero_open_count>={ctx.near_zero_open_count_limit}")
        candidates.append(("d0_xgb_city_drawdown_defensive", ctx.city_drawdown_multiplier))
    observed_max_source = str(ctx.observed_max_source or "").strip().lower()
    if observed_max_source == "iem_asos":
        reasons.append("source_iem_asos")
        candidates.append(("d0_xgb_iem_defensive", ctx.iem_multiplier))

    if side == "YES":
        if _price_tier(ctx) == "lotto":
            reasons.append("yes_lotto")
            candidates.append(("d0_xgb_yes_lotto_convex_small", ctx.yes_lotto_multiplier))
        else:
            reasons.append("yes_defensive")
            candidates.append(("d0_xgb_yes_defensive_min", ctx.yes_defensive_multiplier))
    elif side == "NO":
        if hours_to_peak is not None and hours_to_peak <= 4.0:
            reasons.append("hours_to_peak<=4.0")
            candidates.append(("d0_xgb_no_short_peak_defensive", ctx.short_peak_multiplier))
        if local_hour is not None and 10 <= local_hour <= 13:
            reasons.append("local_hour_10_13")
            candidates.append(("d0_xgb_no_local_noon_defensive", ctx.local_noon_multiplier))
        if not candidates:
            reasons.append("no_standard")
            candidates.append(("d0_xgb_no_standard", 1.0))

    if not candidates:
        reasons.append("default_standard")
        candidates.append(("d0_xgb_default_standard", 1.0))

    label, multiplier = min(candidates, key=lambda candidate: candidate[1])
    return D0XGBStrategyDecision(
        label=label,
        reasons=tuple(reasons),
        size_multiplier=multiplier,
        max_position_usd=ctx.max_position_usd,
        router_version=ctx.router_version,
    )
