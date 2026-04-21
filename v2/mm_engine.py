"""MM Quote Engine — informed quote computation.

Computes fair value from isotonic-calibrated bucket_probs, sets quote width,
sizes positions, and leans quotes toward directional signals.

This is the brain of the MM engine. It does NOT post quotes directly —
it computes quote parameters and hands them to MMOrderManager.

Usage:
    engine = QuoteEngine(model_server=ms)
    quotes = engine.compute_quotes(city, market_date, buckets, bbo, signal=None)
    # quotes = [{city, bucket, side, quote_side, price, size_usd, fair_value, ...}, ...]
"""

import logging
import os
import sys
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from v2 import mm_config as mmcfg

log = logging.getLogger(__name__)


def _round_price_tick(price: float) -> float:
    """Round to 1-cent ticks using half-up market-style rounding."""
    return float(Decimal(str(price)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _quote_price_from_fv(fair_value: float, spread: float, quote_side: str) -> float:
    """Convert fair value and spread into a 1-cent quote price."""
    fair_value_dec = Decimal(str(fair_value))
    half_spread_dec = Decimal(str(spread)) / Decimal("2")
    if quote_side == "bid":
        raw_price = max(fair_value_dec - half_spread_dec, Decimal("0.01"))
    else:
        raw_price = min(fair_value_dec + half_spread_dec, Decimal("0.99"))
    return float(raw_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def compute_fair_value(
    calibrated_prob: float | None,
    market_mid: float,
    isotonic_n_samples: int = 0,
) -> tuple[float, str]:
    """Compute fair value for a bucket.

    Uses isotonic-calibrated bucket prob as primary. Falls back to blend
    with market mid when calibration is thin (<ISOTONIC_MIN_SAMPLES).

    Args:
        calibrated_prob: Isotonic-calibrated probability (None if unavailable).
        market_mid: Current (best_bid + best_ask) / 2.
        isotonic_n_samples: Number of samples the isotonic calibrator was trained on.

    Returns:
        (fair_value, method) where method is 'calibrated', 'blended', or 'market'.
    """
    if calibrated_prob is None:
        return market_mid, "market"

    # Clamp to [0.01, 0.99] — avoid quoting at extremes
    calibrated_prob = max(0.01, min(0.99, calibrated_prob))

    if isotonic_n_samples >= mmcfg.ISOTONIC_MIN_SAMPLES:
        return calibrated_prob, "calibrated"

    # Thin calibration — blend with market as safety net
    w = mmcfg.ISOTONIC_BLEND_WEIGHT
    blended = w * calibrated_prob + (1 - w) * market_mid
    return max(0.01, min(0.99, blended)), "blended"


def compute_spread(
    market_spread: float,
    fair_value: float,
    local_hour: int | None = None,
) -> float:
    """Compute quote spread width.

    Width = MAX(QUOTE_WIDTH_FLOOR, market_spread * QUOTE_WIDTH_RATIO),
    adjusted by time-of-day multiplier.

    Args:
        market_spread: Current best_ask - best_bid.
        fair_value: Our fair value (used for relative floor).
        local_hour: City local hour (0-23) for TOD adjustment. None = 1.0x.

    Returns:
        Quote spread in price units (e.g., 0.06 = 6 cents).
    """
    # Base spread: fraction of market, floored
    base = max(mmcfg.QUOTE_WIDTH_FLOOR, market_spread * mmcfg.QUOTE_WIDTH_RATIO)
    # Cap base at market spread (before TOD — we want to improve best bid/ask)
    base = min(base, market_spread) if market_spread > 0 else base

    # Time-of-day multiplier: applied AFTER market cap so widening works
    tod_mult = get_tod_multiplier(local_hour)
    spread = base * tod_mult

    return round(max(spread, mmcfg.QUOTE_WIDTH_FLOOR), 4)


def get_tod_multiplier(local_hour: int | None) -> float:
    """Time-of-day spread multiplier from mm_config.TOD_SCHEDULE."""
    if local_hour is None:
        return 1.0
    for (start, end), mult in mmcfg.TOD_SCHEDULE.items():
        if start <= local_hour < end:
            return mult
    return 1.0


def compute_size(
    fair_value: float,
    spread: float,
    mm_bankroll: float,
) -> float:
    """Compute quote size in USD using quarter-Kelly.

    Args:
        fair_value: Our fair value for the bucket.
        spread: Our posted spread width.
        mm_bankroll: Current effective MM bankroll.

    Returns:
        Size in USD, clamped to [MIN_QUOTE_USD, MAX_QUOTE_USD].
    """
    # Kelly for binary MM: spread / (2 * p * (1-p))
    denom = 2 * fair_value * (1 - fair_value)
    if denom <= 0:
        return mmcfg.MIN_QUOTE_USD

    kelly = spread / denom
    size = kelly * mm_bankroll * mmcfg.MM_KELLY_FRACTION

    return round(max(mmcfg.MIN_QUOTE_USD, min(size, mmcfg.MAX_QUOTE_USD)), 2)


def classify_quote_mode(model_edge: float | None) -> str:
    """Classify quote mode based on model edge magnitude.

    Returns:
        'symmetric', 'lean_mild', or 'lean_strong'.
    """
    if model_edge is None:
        return "symmetric"
    ae = abs(model_edge)
    if ae >= mmcfg.LEAN_STRONG_EDGE:
        return "lean_strong"
    if ae >= mmcfg.LEAN_MILD_EDGE:
        return "lean_mild"
    return "symmetric"


def get_local_hour(city: str) -> int | None:
    """Get current local hour for a city from config timezone."""
    cfg = config.CITIES.get(city)
    if not cfg:
        return None
    tz_name = cfg.get("tz", "America/New_York")
    try:
        return datetime.now(ZoneInfo(tz_name)).hour
    except Exception:
        return None


class QuoteEngine:
    """Computes informed quotes for all buckets in a city.

    Reads model predictions, BBO data, and directional signals to produce
    quote parameters for MMOrderManager.
    """

    def __init__(self, model_server=None):
        """
        Args:
            model_server: ModelServer instance for bucket_probs. None in tests.
        """
        self.model_server = model_server
        # Active directional signals: {(city, bucket): edge}
        self._dir_signals: dict[tuple, float] = {}

    def on_directional_signal(self, city: str, bucket: str, edge: float) -> None:
        """Register a directional signal for quote leaning.

        Called by signal_engine when a new signal fires. Expires after 6h.
        """
        import time

        self._dir_signals[(city, bucket)] = (edge, time.time())

    def clear_signals(self, city: str) -> None:
        """Clear directional signals for a city (on market resolution)."""
        to_remove = [k for k in self._dir_signals if k[0] == city]
        for k in to_remove:
            del self._dir_signals[k]

    def compute_quotes(
        self,
        city: str,
        market_date: str,
        buckets: list[dict],
        bbo: dict[str, dict],
        mm_bankroll: float,
        forecasts: dict | None = None,
        lead_hours: int = 24,
    ) -> list[dict]:
        """Compute bid+ask quotes for all eligible buckets in a city.

        Args:
            city: City name.
            market_date: Target date (YYYY-MM-DD).
            buckets: List of {label, condition_id, token_yes, token_no}.
            bbo: {bucket_label: {best_bid, best_ask, mid, spread}}.
            mm_bankroll: Current effective MM bankroll.
            forecasts: NWP forecasts dict for model prediction. None = market-only.
            lead_hours: Lead time (0 or 24).

        Returns:
            List of quote dicts ready for MMOrderManager.post_quote().
        """
        # Get model predictions if available
        bucket_probs = {}
        isotonic_samples = 0
        if self.model_server and forecasts:
            try:
                pred = self.model_server.predict(
                    city=city,
                    forecasts=forecasts,
                    target_date=market_date,
                    lead_hours=lead_hours,
                )
                bucket_probs = pred.get("bucket_probs", {})
                # Check isotonic sample count
                cal = self.model_server._bucket_calibrator
                cl = cal._calibrations.get((city, lead_hours))
                isotonic_samples = cl.n_pairs if cl else 0
            except Exception:
                log.warning("QuoteEngine: model predict failed for %s, using market", city)

        local_hour = get_local_hour(city)
        quotes = []

        for b in buckets[: mmcfg.MAX_QUOTABLE_BUCKETS]:
            label = b["label"]
            bb = bbo.get(label)
            if not bb:
                continue

            best_bid = bb.get("best_bid", 0)
            best_ask = bb.get("best_ask", 0)
            if not best_bid or not best_ask or best_ask <= best_bid:
                continue  # Empty or invalid book
            mid = bb.get("mid") or (best_bid + best_ask) / 2
            mkt_spread = bb.get("spread") or (best_ask - best_bid)

            if mkt_spread < mmcfg.MIN_SPREAD_TO_QUOTE:
                continue
            if mid <= 0.02 or mid >= 0.98:
                continue  # Near-resolved, skip

            # Fair value
            cal_prob = bucket_probs.get(label)
            fv, fv_method = compute_fair_value(cal_prob, mid, isotonic_samples)

            # Model edge
            model_edge = (fv - mid) if cal_prob else None

            # Directional signal lean (with 6h expiry)
            dir_entry = self._dir_signals.get((city, label))
            dir_edge = None
            if dir_entry is not None:
                import time

                edge_val, edge_ts = dir_entry
                if time.time() - edge_ts < 21600:  # 6 hours
                    dir_edge = edge_val
                else:
                    del self._dir_signals[(city, label)]  # expired
            if dir_edge is not None:
                # Shift fair value toward directional signal
                fv = float(Decimal(str(fv)) + (Decimal(str(dir_edge)) * Decimal("0.3")))
                fv = round(max(0.01, min(0.99, fv)), 4)

            # Quote mode
            effective_edge = dir_edge if dir_edge is not None else model_edge
            qmode = classify_quote_mode(effective_edge)

            # Spread + size
            spread = compute_spread(mkt_spread, fv, local_hour)
            size = compute_size(fv, spread, mm_bankroll)

            # Bid and ask prices
            bid_price = _quote_price_from_fv(fv, spread, "bid")
            ask_price = _quote_price_from_fv(fv, spread, "ask")

            # Improve best bid/ask by 1 tick (be top of book)
            # If our bid is below best, raise to best+1tick (only if still below FV)
            if bid_price <= best_bid and best_bid + 0.01 < fv:
                bid_price = _round_price_tick(best_bid + 0.01)
            # If our ask is above best, lower to best-1tick (only if still above FV)
            if ask_price >= best_ask and best_ask - 0.01 > fv:
                ask_price = _round_price_tick(best_ask - 0.01)

            if ask_price <= bid_price + 0.01:
                continue  # Crossed or too tight

            shares = size / bid_price if bid_price > 0 else 0

            base_quote = {
                "city": city,
                "market_date": market_date,
                "bucket": label,
                "fair_value": round(fv, 4),
                "model_edge": round(model_edge, 4) if model_edge is not None else None,
                "quote_mode": qmode,
                "spread_posted": round(ask_price - bid_price, 4),
                "condition_id": b.get("condition_id"),
                "lead_hours": lead_hours,
                "best_bid": best_bid,
                "best_ask": best_ask,
            }

            # Bid quote (we buy YES)
            quotes.append(
                {
                    **base_quote,
                    "side": "YES",
                    "quote_side": "bid",
                    "price": bid_price,
                    "size_usd": size,
                    "shares": round(shares, 1),
                    "clob_token_id": b.get("token_yes"),
                }
            )

            # Ask quote (we sell YES / buy NO)
            ask_shares = size / ask_price if ask_price > 0 else 0
            quotes.append(
                {
                    **base_quote,
                    "side": "YES",
                    "quote_side": "ask",
                    "price": ask_price,
                    "size_usd": size,
                    "shares": round(ask_shares, 1),
                    "clob_token_id": b.get("token_yes"),
                }
            )

        return quotes
