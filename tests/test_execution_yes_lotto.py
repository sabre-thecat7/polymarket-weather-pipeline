"""YES lotto passive-limit routing tests.

Covers: helper, per-city cap, kill switch, select_algo branch, regressions.
Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.execution import (
    YES_LOTTO_KILL_OPEN_COUNT,
    YES_LOTTO_KILL_OPEN_USD,
    YES_LOTTO_PASSIVE_ALGO_NAME,
    YES_LOTTO_PASSIVE_TIMEOUT_S,
    YES_LOTTO_PER_CITY_CAP,
    _is_yes_lotto,
)


class TestIsYesLotto:
    """Verify YES side + price classification for the _is_yes_lotto helper."""

    def test_yes_under_10c_is_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": 0.04}) is True

    def test_yes_at_5c_is_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": 0.05}) is True

    def test_yes_at_9c_is_lotto(self):
        """$0.09 is the highest realistic tick below the 10¢ lotto threshold."""
        assert _is_yes_lotto({"side": "YES", "price": 0.09}) is True

    def test_yes_at_10c_is_not_lotto(self):
        """Exactly $0.10 is core, not lotto."""
        assert _is_yes_lotto({"side": "YES", "price": 0.10}) is False

    def test_yes_above_10c_is_not_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": 0.30}) is False

    def test_no_low_price_is_not_lotto(self):
        """NO side never matches even at lotto prices."""
        assert _is_yes_lotto({"side": "NO", "price": 0.04}) is False

    def test_yes_zero_price_is_not_lotto(self):
        """Zero price is invalid, not lotto."""
        assert _is_yes_lotto({"side": "YES", "price": 0.0}) is False

    def test_yes_negative_price_is_not_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": -0.01}) is False

    def test_missing_side_is_not_lotto(self):
        assert _is_yes_lotto({"price": 0.04}) is False

    def test_missing_price_is_not_lotto(self):
        assert _is_yes_lotto({"side": "YES"}) is False


class TestConstants:
    """Verify constants are set to designed values."""

    def test_passive_timeout_is_900s(self):
        """15 minutes — matches signal cycle."""
        assert YES_LOTTO_PASSIVE_TIMEOUT_S == 900
        assert isinstance(YES_LOTTO_PASSIVE_TIMEOUT_S, int)

    def test_per_city_cap_is_3(self):
        assert YES_LOTTO_PER_CITY_CAP == 3
        assert isinstance(YES_LOTTO_PER_CITY_CAP, int)

    def test_kill_count_is_30(self):
        assert YES_LOTTO_KILL_OPEN_COUNT == 30
        assert isinstance(YES_LOTTO_KILL_OPEN_COUNT, int)

    def test_kill_usd_is_300(self):
        assert YES_LOTTO_KILL_OPEN_USD == 300
        assert isinstance(YES_LOTTO_KILL_OPEN_USD, (int, float))

    def test_algo_name_constant(self):
        assert YES_LOTTO_PASSIVE_ALGO_NAME == "passive_limit_yes_lotto"
        assert isinstance(YES_LOTTO_PASSIVE_ALGO_NAME, str)
