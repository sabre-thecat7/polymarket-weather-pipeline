"""Tests for MM Quote Engine — fair value, spread, sizing, TOD, mode classification."""

import pytest

# ── Fair Value ─────────────────────────────────────────────────────


class TestComputeFairValue:
    def test_calibrated_used_when_enough_samples(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.ISOTONIC_MIN_SAMPLES", 50)
        from v2.mm_engine import compute_fair_value

        fv, method = compute_fair_value(
            calibrated_prob=0.40, market_mid=0.30, isotonic_n_samples=100
        )
        assert fv == 0.40
        assert method == "calibrated"

    def test_blended_when_thin_calibration(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.ISOTONIC_MIN_SAMPLES", 50)
        monkeypatch.setattr("v2.mm_config.ISOTONIC_BLEND_WEIGHT", 0.70)
        from v2.mm_engine import compute_fair_value

        fv, method = compute_fair_value(
            calibrated_prob=0.40, market_mid=0.30, isotonic_n_samples=30
        )
        # 0.70 * 0.40 + 0.30 * 0.30 = 0.28 + 0.09 = 0.37
        assert fv == pytest.approx(0.37, abs=0.01)
        assert method == "blended"

    def test_market_when_no_model(self):
        from v2.mm_engine import compute_fair_value

        fv, method = compute_fair_value(calibrated_prob=None, market_mid=0.35, isotonic_n_samples=0)
        assert fv == 0.35
        assert method == "market"

    def test_clamped_to_bounds(self):
        from v2.mm_engine import compute_fair_value

        fv_lo, _ = compute_fair_value(
            calibrated_prob=0.001, market_mid=0.01, isotonic_n_samples=100
        )
        fv_hi, _ = compute_fair_value(
            calibrated_prob=0.999, market_mid=0.99, isotonic_n_samples=100
        )
        assert fv_lo >= 0.01
        assert fv_hi <= 0.99


# ── Spread ─────────────────────────────────────────────────────────


class TestComputeSpread:
    def test_floor_enforced(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_FLOOR", 0.03)
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_RATIO", 0.65)
        from v2.mm_engine import compute_spread

        # Market spread of 2c * 0.65 = 1.3c < floor 3c → use floor
        spread = compute_spread(market_spread=0.02, fair_value=0.30)
        assert spread >= 0.03

    def test_ratio_applied(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_FLOOR", 0.03)
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_RATIO", 0.65)
        from v2.mm_engine import compute_spread

        # Market spread 10c * 0.65 = 6.5c > floor 3c → use ratio
        spread = compute_spread(market_spread=0.10, fair_value=0.30)
        assert spread == pytest.approx(0.065, abs=0.005)

    def test_base_capped_at_market_before_tod(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_FLOOR", 0.03)
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_RATIO", 0.65)
        from v2.mm_engine import compute_spread

        # Without TOD, base capped at market spread
        spread_no_tod = compute_spread(market_spread=0.04, fair_value=0.30, local_hour=5)
        assert spread_no_tod <= 0.04
        # With TOD=2x, base is capped THEN widened (intentional: adverse selection defense)
        spread_tod = compute_spread(market_spread=0.04, fair_value=0.30, local_hour=15)
        assert spread_tod > spread_no_tod  # TOD actually widens now

    def test_tod_widens_spread(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_FLOOR", 0.03)
        monkeypatch.setattr("v2.mm_config.QUOTE_WIDTH_RATIO", 0.65)
        monkeypatch.setattr(
            "v2.mm_config.TOD_SCHEDULE", {(0, 10): 1.0, (10, 14): 1.5, (14, 17): 2.0, (17, 24): 1.0}
        )
        from v2.mm_engine import compute_spread

        # Large spread so TOD can actually widen without hitting market cap
        spread_morning = compute_spread(market_spread=0.20, fair_value=0.30, local_hour=5)
        spread_peak = compute_spread(market_spread=0.20, fair_value=0.30, local_hour=12)
        spread_res = compute_spread(market_spread=0.20, fair_value=0.30, local_hour=15)
        assert spread_peak > spread_morning
        assert spread_res > spread_peak


# ── Size ───────────────────────────────────────────────────────────


class TestComputeSize:
    def test_within_bounds(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.MIN_QUOTE_USD", 5.0)
        monkeypatch.setattr("v2.mm_config.MAX_QUOTE_USD", 15.0)
        monkeypatch.setattr("v2.mm_config.MM_KELLY_FRACTION", 0.25)
        from v2.mm_engine import compute_size

        size = compute_size(fair_value=0.30, spread=0.06, mm_bankroll=2000)
        assert 5.0 <= size <= 15.0

    def test_floor_on_tiny_spread(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.MIN_QUOTE_USD", 5.0)
        monkeypatch.setattr("v2.mm_config.MM_KELLY_FRACTION", 0.25)
        from v2.mm_engine import compute_size

        # Tiny spread → tiny Kelly → floor
        size = compute_size(fair_value=0.50, spread=0.01, mm_bankroll=500)
        assert size == 5.0

    def test_cap_on_wide_spread(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.MAX_QUOTE_USD", 15.0)
        monkeypatch.setattr("v2.mm_config.MM_KELLY_FRACTION", 0.25)
        from v2.mm_engine import compute_size

        # Wide spread + big bankroll → cap
        size = compute_size(fair_value=0.30, spread=0.20, mm_bankroll=10000)
        assert size == 15.0

    def test_scales_with_bankroll(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.MIN_QUOTE_USD", 5.0)
        monkeypatch.setattr("v2.mm_config.MAX_QUOTE_USD", 100.0)
        monkeypatch.setattr("v2.mm_config.MM_KELLY_FRACTION", 0.25)
        from v2.mm_engine import compute_size

        small = compute_size(fair_value=0.30, spread=0.06, mm_bankroll=500)
        big = compute_size(fair_value=0.30, spread=0.06, mm_bankroll=5000)
        assert big > small


# ── TOD Multiplier ─────────────────────────────────────────────────


class TestTodMultiplier:
    def test_schedule(self, monkeypatch):
        monkeypatch.setattr(
            "v2.mm_config.TOD_SCHEDULE", {(0, 10): 1.0, (10, 14): 1.5, (14, 17): 2.0, (17, 24): 1.0}
        )
        from v2.mm_engine import get_tod_multiplier

        assert get_tod_multiplier(5) == 1.0
        assert get_tod_multiplier(12) == 1.5
        assert get_tod_multiplier(15) == 2.0
        assert get_tod_multiplier(20) == 1.0
        assert get_tod_multiplier(None) == 1.0


# ── Quote Mode ─────────────────────────────────────────────────────


class TestQuoteMode:
    def test_classification(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.LEAN_MILD_EDGE", 0.03)
        monkeypatch.setattr("v2.mm_config.LEAN_STRONG_EDGE", 0.05)
        from v2.mm_engine import classify_quote_mode

        assert classify_quote_mode(None) == "symmetric"
        assert classify_quote_mode(0.02) == "symmetric"
        assert classify_quote_mode(0.04) == "lean_mild"
        assert classify_quote_mode(-0.04) == "lean_mild"
        assert classify_quote_mode(0.08) == "lean_strong"
        assert classify_quote_mode(-0.10) == "lean_strong"


# ── QuoteEngine Integration ───────────────────────────────────────


class TestQuoteEngine:
    def test_produces_bid_and_ask(self):
        from v2.mm_engine import QuoteEngine

        engine = QuoteEngine(model_server=None)
        buckets = [{"label": "60-61", "condition_id": "c1", "token_yes": "t1", "token_no": "t2"}]
        bbo = {"60-61": {"best_bid": 0.25, "best_ask": 0.35, "mid": 0.30, "spread": 0.10}}

        quotes = engine.compute_quotes(
            city="NYC",
            market_date="2026-04-08",
            buckets=buckets,
            bbo=bbo,
            mm_bankroll=2000,
        )
        assert len(quotes) == 2  # bid + ask
        sides = {q["quote_side"] for q in quotes}
        assert sides == {"bid", "ask"}

    def test_skips_tight_spread(self, monkeypatch):
        monkeypatch.setattr("v2.mm_config.MIN_SPREAD_TO_QUOTE", 0.05)
        from v2.mm_engine import QuoteEngine

        engine = QuoteEngine(model_server=None)
        buckets = [{"label": "60-61", "condition_id": "c1", "token_yes": "t1", "token_no": "t2"}]
        bbo = {"60-61": {"best_bid": 0.29, "best_ask": 0.31, "mid": 0.30, "spread": 0.02}}

        quotes = engine.compute_quotes(
            city="NYC",
            market_date="2026-04-08",
            buckets=buckets,
            bbo=bbo,
            mm_bankroll=2000,
        )
        assert len(quotes) == 0  # skipped

    def test_directional_lean_shifts_quotes(self):
        from v2.mm_engine import QuoteEngine

        engine = QuoteEngine(model_server=None)
        buckets = [{"label": "60-61", "condition_id": "c1", "token_yes": "t1", "token_no": "t2"}]
        bbo = {"60-61": {"best_bid": 0.25, "best_ask": 0.35, "mid": 0.30, "spread": 0.10}}

        # Without signal
        q_neutral = engine.compute_quotes(
            city="NYC",
            market_date="2026-04-08",
            buckets=buckets,
            bbo=bbo,
            mm_bankroll=2000,
        )
        bid_neutral = [q for q in q_neutral if q["quote_side"] == "bid"][0]["price"]

        # With positive directional signal (model says price should be higher)
        engine.on_directional_signal("NYC", "60-61", edge=0.10)
        q_lean = engine.compute_quotes(
            city="NYC",
            market_date="2026-04-08",
            buckets=buckets,
            bbo=bbo,
            mm_bankroll=2000,
        )
        bid_lean = [q for q in q_lean if q["quote_side"] == "bid"][0]["price"]

        # Leaned bid should be higher (more eager to buy)
        assert bid_lean > bid_neutral

    def test_quote_mode_tagged(self):
        from v2.mm_engine import QuoteEngine

        engine = QuoteEngine(model_server=None)
        buckets = [{"label": "60-61", "condition_id": "c1", "token_yes": "t1", "token_no": "t2"}]
        bbo = {"60-61": {"best_bid": 0.25, "best_ask": 0.35, "mid": 0.30, "spread": 0.10}}

        quotes = engine.compute_quotes(
            city="NYC",
            market_date="2026-04-08",
            buckets=buckets,
            bbo=bbo,
            mm_bankroll=2000,
        )
        assert all(q["quote_mode"] == "symmetric" for q in quotes)

        engine.on_directional_signal("NYC", "60-61", edge=0.08)
        quotes = engine.compute_quotes(
            city="NYC",
            market_date="2026-04-08",
            buckets=buckets,
            bbo=bbo,
            mm_bankroll=2000,
        )
        assert all(q["quote_mode"] == "lean_strong" for q in quotes)
