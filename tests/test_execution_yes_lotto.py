"""YES lotto passive-limit routing tests.

Covers: helper, per-city cap, kill switch, select_algo branch, regressions.
Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md
"""

import os
import sqlite3
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.execution import (
    PASSIVE_LIMIT_TIMEOUT_S,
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

    def test_default_passive_timeout_is_3600s(self):
        """60 minutes — fill-age guard against stale passive adverse selection."""
        assert PASSIVE_LIMIT_TIMEOUT_S == 3600
        assert isinstance(PASSIVE_LIMIT_TIMEOUT_S, int)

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


class _TradingDB:
    """Minimal proxy around a sqlite3.Connection for test setup.

    .close() is intentionally a no-op — the fixture owns the underlying
    connection lifecycle and closes it during teardown. The helper under
    test calls .close() on every invocation, but the same in-memory DB
    must survive across multiple helper calls within a single test.
    """

    def __init__(self, conn):
        self._conn = conn

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def close(self):
        pass  # see docstring

    def insert(
        self,
        city,
        side,
        price,
        status,
        mode,
        size_usd=10.0,
        reject_reason=None,
        market_date="2026-04-28",
        bucket="X",
    ):
        self._conn.execute(
            "INSERT INTO v2_orders (city, market_date, bucket, side, price, size_usd, status, mode, created_at, reject_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '2026-04-27T12:00:00', ?)",
            (city, market_date, bucket, side, price, size_usd, status, mode, reject_reason),
        )
        self._conn.commit()


@pytest.fixture
def in_memory_trading_db():
    """In-memory SQLite with v2_orders table populated."""
    raw = sqlite3.connect(":memory:")
    raw.execute("""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            status TEXT,
            mode TEXT,
            created_at TEXT,
            reject_reason TEXT
        )
    """)
    db = _TradingDB(raw)
    yield db
    db._conn.close()  # close the underlying connection directly; db.close() is a no-op


class TestYesLottoOpenCountForCity:
    """Query for open YES lotto limits in a city + mode."""

    def test_no_open_returns_zero(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_counts_yes_lotto_open_in_city(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.04, "acked", "live")
        in_memory_trading_db.insert("Toronto", "YES", 0.06, "acked", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 2

    def test_excludes_filled(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.04, "filled", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_rejected(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.04, "rejected", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_other_cities(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Buenos Aires", "YES", 0.04, "acked", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_other_mode(self, in_memory_trading_db):
        """Dry orders don't count toward live cap."""
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.04, "acked", "dry")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_no_side(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "NO", 0.04, "acked", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_yes_above_10c(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.30, "acked", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_includes_partial_fills(self, in_memory_trading_db):
        """Partial fills are still in the book, count toward cap."""
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.04, "partial", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 1

    def test_counts_new_status(self, in_memory_trading_db):
        """status='new' (just-inserted, pre-send) counts as open."""
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.04, "new", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 1

    def test_counts_sent_status(self, in_memory_trading_db):
        """status='sent' (sent to exchange, pre-ack) counts as open."""
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.04, "sent", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 1

    def test_excludes_yes_at_exactly_10c(self, in_memory_trading_db):
        """Price exactly 0.10 → excluded (boundary, < not <=)."""
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.10, "acked", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_yes_at_zero_price(self, in_memory_trading_db):
        """Price exactly 0 → excluded (helper requires price > 0)."""
        from v2.execution import _yes_lotto_open_count_for_city

        in_memory_trading_db.insert("Toronto", "YES", 0.0, "acked", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0


class TestYesLottoKillActive:
    """Hard kill switch — fires when live open count or USD exceeds threshold."""

    def test_inactive_below_thresholds(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_kill_active

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is False

    def test_triggers_at_count_threshold(self, in_memory_trading_db):
        """31 open YES lotto > 30 threshold → kill active."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is True

    def test_does_not_trigger_at_count_30(self, in_memory_trading_db):
        """Exactly 30 (the threshold value) → still inactive."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(30):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            # 30 open × $5 = $150, well under $300, and count == threshold (not >)
            assert _yes_lotto_kill_active(mode="live") is False

    def test_triggers_at_usd_threshold(self, in_memory_trading_db):
        """Total open USD > $300 → kill active even with low count."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(10):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=35)
        # 10 × $35 = $350 > $300
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is True

    def test_kill_only_counts_live(self, in_memory_trading_db):
        """100 dry orders open, 0 live → kill stays inactive."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(100):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "dry", size_usd=10)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is False

    def test_kill_for_dry_mode_returns_false(self, in_memory_trading_db):
        """Kill switch is live-only; dry mode never kills, even if live thresholds blown."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=20)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            # Even though live thresholds are exceeded, asking about dry returns False
            assert _yes_lotto_kill_active(mode="dry") is False

    def test_kill_excludes_filled_and_rejected(self, in_memory_trading_db):
        """Only open orders count toward kill thresholds — terminal states excluded."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(20):
            in_memory_trading_db.insert(
                f"FilledCity{i}", "YES", 0.04, "filled", "live", size_usd=20
            )
        for i in range(20):
            in_memory_trading_db.insert(
                f"RejectedCity{i}", "YES", 0.04, "rejected", "live", size_usd=20
            )
        # 40 rows total, $800 total — but all terminal states, none counted
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is False

    def test_kill_default_mode_is_live(self, in_memory_trading_db):
        """Calling without explicit mode argument defaults to 'live'."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active() is True

    def test_does_not_trigger_at_usd_300(self, in_memory_trading_db):
        """Total open USD == 300 (the threshold value) → still inactive (strict >)."""
        from v2.execution import _yes_lotto_kill_active

        for i in range(10):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=30)
        # 10 × $30 = $300 exactly, count == 10 well under 30 → both checks fail
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is False


class TestPassiveLimitNameOverride:
    """PassiveLimit accepts an optional name override so YES lotto orders are tagged distinctly."""

    def test_default_name_unchanged(self):
        from v2.execution import PassiveLimit

        algo = PassiveLimit()
        assert algo.name == "passive_limit"

    def test_name_override_applies(self):
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit

        algo = PassiveLimit(name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        assert algo.name == "passive_limit_yes_lotto"

    def test_name_override_with_custom_timeout(self):
        from v2.execution import PassiveLimit

        algo = PassiveLimit(timeout_s=900, name_override="custom_name")
        assert algo.name == "custom_name"
        assert algo.timeout_s == 900

    def test_name_override_none_uses_default(self):
        from v2.execution import PassiveLimit

        algo = PassiveLimit(name_override=None)
        assert algo.name == "passive_limit"

    def test_name_override_empty_string_uses_default(self):
        """Empty string falsy → default applies (consistent with truthy check)."""
        from v2.execution import PassiveLimit

        algo = PassiveLimit(name_override="")
        assert algo.name == "passive_limit"

    def test_default_timeout_unchanged(self):
        """Existing default timeout still applies when not overridden."""
        from v2.execution import PASSIVE_LIMIT_TIMEOUT_S, PassiveLimit

        algo = PassiveLimit()
        assert algo.timeout_s == PASSIVE_LIMIT_TIMEOUT_S

    def test_yes_lotto_name_in_oms_single_order_tuple(self):
        """Catch drift between PassiveLimit overrides and the OMS single-order guard.

        v2/oms.py:~1226 has a tuple `("passive_limit", "passive_limit_yes_lotto")`
        that gates Story 9 hash tracking + reconciliation. If a new PassiveLimit
        name override is added in v2/execution.py without updating that tuple,
        the new variant silently loses Story 9 protection. This test re-reads
        the OMS source line and asserts our YES lotto name is present.
        """
        import re
        from pathlib import Path

        from v2.execution import NO_EMPTY_BOOK_PASSIVE_ALGO_NAME, YES_LOTTO_PASSIVE_ALGO_NAME

        oms_src = Path(__file__).parent.parent.joinpath("v2", "oms.py").read_text()
        # Find the is_single_order_algo assignment line (anchored to the variable name)
        match = re.search(
            r"is_single_order_algo\s*=\s*algo\.name\s+in\s+\(([^)]+)\)",
            oms_src,
        )
        assert match, "could not find is_single_order_algo tuple in v2/oms.py"
        tuple_contents = match.group(1)
        assert YES_LOTTO_PASSIVE_ALGO_NAME in tuple_contents, (
            f"v2/oms.py is_single_order_algo tuple missing {YES_LOTTO_PASSIVE_ALGO_NAME!r}: "
            f"{tuple_contents}"
        )
        assert NO_EMPTY_BOOK_PASSIVE_ALGO_NAME in tuple_contents, (
            f"v2/oms.py is_single_order_algo tuple missing {NO_EMPTY_BOOK_PASSIVE_ALGO_NAME!r}: "
            f"{tuple_contents}"
        )
        # Defense check: default PassiveLimit name must also still be there
        assert "passive_limit" in tuple_contents, (
            "v2/oms.py is_single_order_algo tuple missing default 'passive_limit'"
        )

    def test_class_attribute_name_falls_back_to_default(self):
        """PassiveLimit.name (class access) returns default for introspection.

        Restored after the _DEFAULT_NAME refactor accidentally regressed this
        by removing the class-level attribute (would have inherited 'base'
        from ExecutionAlgo). Other algos still set name as a class attribute,
        so this preserves consistency.
        """
        from v2.execution import PassiveLimit

        assert PassiveLimit.name == "passive_limit"


class TestPassiveLimitYesLottoCap:
    """Per-city cap fires only for YES lotto algo instances, only at count >= 3."""

    @pytest.mark.asyncio
    async def test_cap_blocks_at_3_existing(self, in_memory_trading_db):
        """3 already open in city → 4th post returns skipped."""
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit

        for _ in range(3):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "acked", "live")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        assert result.get("skipped") is True
        assert result.get("skip_reason") == "yes_lotto_per_city_cap"

    @pytest.mark.asyncio
    async def test_cap_allows_at_2_existing(self, in_memory_trading_db):
        """2 already open in city → 3rd post is NOT blocked by the cap (cap is on count >= 3)."""
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit

        for _ in range(2):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "acked", "live")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        # Not blocked by cap; falls through to existing PassiveLimit path.
        # Positive check: the normal passive path computes a target price and chunks=1.
        assert result.get("skip_reason") != "yes_lotto_per_city_cap"
        assert result.get("chunks") == 1
        assert result.get("target_price", 0) > 0

    @pytest.mark.asyncio
    async def test_cap_per_city_isolated(self, in_memory_trading_db):
        """3 in Toronto does not block Buenos Aires."""
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit

        for _ in range(3):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "acked", "live")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Buenos Aires",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        assert result.get("skip_reason") != "yes_lotto_per_city_cap"

    @pytest.mark.asyncio
    async def test_cap_only_counts_live(self, in_memory_trading_db):
        """3 dry orders open, 0 live → live post not blocked."""
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit

        for _ in range(3):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "acked", "dry")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        assert result.get("skip_reason") != "yes_lotto_per_city_cap"

    @pytest.mark.asyncio
    async def test_non_lotto_passive_no_cap_check(self, in_memory_trading_db):
        """A default-named PassiveLimit instance never hits the cap pre-check.

        Even if 10 YES lotto limits are open in Toronto, a default PassiveLimit
        (used for non-lotto signals) ignores the cap.
        """
        from v2.execution import PassiveLimit

        for _ in range(10):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "acked", "live")

        # Default name (passive_limit) — not the YES lotto override
        algo = PassiveLimit()
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.30,
            "size_usd": 50.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.25, ask=0.32)

        assert result.get("skip_reason") != "yes_lotto_per_city_cap"


class TestSelectAlgoYesLottoRouting:
    """select_algo routes YES lotto to PassiveLimit with override + 900s timeout."""

    def test_yes_lotto_low_price_routes_passive(self, in_memory_trading_db):
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME
        assert algo.timeout_s == 900

    @pytest.mark.asyncio
    async def test_d1_yes_lotto_cross_stage_posts_order_price(self):
        from v2 import config as v2cfg
        from v2.execution import D1_YES_LOTTO_ESCALATION_ALGO_NAME, select_algo

        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.09,
            "size_usd": 10.0,
            "edge": 0.08,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
            "execution_algo": D1_YES_LOTTO_ESCALATION_ALGO_NAME,
            "execution_stage": v2cfg.V2_D1_YES_LOTTO_STAGE_CROSS,
        }

        algo = select_algo(order, book_slippage=0.0)
        result = await algo.execute(exchange=None, order=order, bid=0.08, ask=0.09)

        assert result["algo"] == D1_YES_LOTTO_ESCALATION_ALGO_NAME
        assert result["target_price"] == 0.09

    @pytest.mark.asyncio
    async def test_d1_yes_lotto_cross_stage_ignores_passive_bid_queue_depth(self):
        from v2 import config as v2cfg
        from v2.execution import D1_YES_LOTTO_ESCALATION_ALGO_NAME, select_algo

        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.09,
            "size_usd": 10.0,
            "edge": 0.08,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 600,
            "execution_algo": D1_YES_LOTTO_ESCALATION_ALGO_NAME,
            "execution_stage": v2cfg.V2_D1_YES_LOTTO_STAGE_CROSS,
        }

        algo = select_algo(order, book_slippage=0.0)
        result = await algo.execute(exchange=None, order=order, bid=0.08, ask=0.09)

        assert result.get("skipped") is not True
        assert result["target_price"] == 0.09

    @pytest.mark.asyncio
    async def test_d1_yes_lotto_initial_passive_caps_to_all_in_edge_safe_price(self):
        from v2.execution import D1_YES_LOTTO_ESCALATION_ALGO_NAME, select_algo

        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.04,
            "size_usd": 10.0,
            "edge": 0.015,
            "mode": "live",
            "lead_hours": 18,
            "clob_token_id": "TOK",
            "bid_depth": 0,
            "execution_algo": D1_YES_LOTTO_ESCALATION_ALGO_NAME,
        }

        algo = select_algo(order, book_slippage=0.0)
        result = await algo.execute(exchange=None, order=order, bid=0.08, ask=0.09)

        assert result.get("skipped") is not True
        assert result["target_price"] == 0.05

    @pytest.mark.asyncio
    async def test_d1_yes_lotto_initial_passive_uses_all_in_execution_edge_floor(self, monkeypatch):
        from v2 import config as v2cfg
        from v2.execution import D1_YES_LOTTO_ESCALATION_ALGO_NAME, select_algo

        monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MIN_EDGE", 0.0)
        monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE", 0.02)
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.04,
            "size_usd": 10.0,
            "edge": 0.015,
            "mode": "live",
            "lead_hours": 18,
            "clob_token_id": "TOK",
            "bid_depth": 0,
            "execution_algo": D1_YES_LOTTO_ESCALATION_ALGO_NAME,
        }

        algo = select_algo(order, book_slippage=0.0)
        result = await algo.execute(exchange=None, order=order, bid=0.08, ask=0.09)

        assert result.get("skipped") is not True
        assert result["target_price"] == 0.03

    def test_yes_lotto_high_edge_still_passive(self, in_memory_trading_db):
        """Edge 20% — would normally be LimitWithEscalation (edge>5%), but YES lotto branch wins first."""
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.20,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    def test_yes_lotto_with_book_slippage_still_routes_yes_lotto(self, in_memory_trading_db):
        """Even when book_slippage is provided, YES lotto branch fires first."""
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                },
                book_slippage=0.05,
            )
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    def test_yes_lotto_kill_active_falls_through(self, in_memory_trading_db):
        """Kill switch active → routing falls through to existing rules (LimitWithEscalation for edge>5%)."""
        from v2.execution import LimitWithEscalation, select_algo

        # Seed 31 open live YES lotto → kill triggers
        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        # Falls back to existing routing — edge 0.08 > 0.05 → LimitWithEscalation
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_lotto_dry_unaffected_by_live_kill(self, in_memory_trading_db):
        """Even when live kill is active, dry mode still routes YES lotto to PassiveLimit."""
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "acked", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "dry",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    def test_iceberg_still_fires_for_large_yes_lotto(self, in_memory_trading_db):
        """Size > $200 → IcebergOrder takes precedence over YES lotto branch."""
        from v2.execution import IcebergOrder, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.04,
                    "size_usd": 300,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, IcebergOrder)

    def test_yes_lotto_mode_defaults_to_live_when_absent(self, in_memory_trading_db):
        """When `mode` key is absent from the order dict, select_algo defaults it to 'live'.

        Verified via behavior: with no live YES lotto open (kill inactive in live),
        a YES lotto order with no `mode` key still routes to the YES lotto branch.
        """
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.08,
                    # no "mode" key — should default to "live"
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME


class TestSelectAlgoRegressionSweep:
    """Verify existing routing for non-YES-lotto signals is unchanged after Task 6."""

    def test_no_lotto_unchanged(self, in_memory_trading_db):
        """NO at lotto price ($0.04): existing routing applies (edge 0.08 → LimitWithEscalation)."""
        from v2.execution import LimitWithEscalation, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "NO",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_core_unchanged(self, in_memory_trading_db):
        """YES at $0.30 (core): edge 0.08 → LimitWithEscalation (existing routing, NOT YES lotto branch)."""
        from v2.execution import LimitWithEscalation, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.30,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_at_10c_boundary_is_not_lotto(self, in_memory_trading_db):
        """Exactly $0.10 → not lotto, existing routing applies."""
        from v2.execution import LimitWithEscalation, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.10,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_mid_unchanged(self, in_memory_trading_db):
        """YES at $0.55 (mid tier): edge 0.08 → LimitWithEscalation."""
        from v2.execution import LimitWithEscalation, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.55,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_expensive_unchanged(self, in_memory_trading_db):
        """YES at $0.78 (expensive tier): existing routing."""
        from v2.execution import LimitWithEscalation, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "YES",
                    "price": 0.78,
                    "size_usd": 10,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, LimitWithEscalation)

    def test_no_at_low_price_low_edge_passive(self, in_memory_trading_db):
        """NO at any price with low edge: PassiveLimit (existing default route).
        Importantly: NOT the YES lotto override — verify by checking the name.
        """
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "NO",
                    "price": 0.04,
                    "size_usd": 10,
                    "edge": 0.04,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, PassiveLimit)
        # NOT the YES lotto override
        assert algo.name != YES_LOTTO_PASSIVE_ALGO_NAME
        assert algo.name == "passive_limit"

    def test_existing_iceberg_path_for_large_no(self, in_memory_trading_db):
        """Large NO order ($500): still IcebergOrder."""
        from v2.execution import IcebergOrder, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "NO",
                    "price": 0.04,
                    "size_usd": 500,
                    "edge": 0.08,
                    "mode": "live",
                    "city": "Toronto",
                }
            )
        assert isinstance(algo, IcebergOrder)

    def test_slippage_routing_unchanged_for_non_yes_lotto(self, in_memory_trading_db):
        """High book_slippage on a NO order still goes to PassiveLimit (existing routing).
        Importantly: NOT the YES lotto override.
        """
        from v2.execution import YES_LOTTO_PASSIVE_ALGO_NAME, PassiveLimit, select_algo

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {
                    "side": "NO",
                    "price": 0.30,
                    "size_usd": 10,
                    "edge": 0.04,
                    "mode": "live",
                    "city": "Toronto",
                },
                book_slippage=0.12,
            )
        assert isinstance(algo, PassiveLimit)
        # NOT the YES lotto override
        assert algo.name != YES_LOTTO_PASSIVE_ALGO_NAME
        assert algo.name == "passive_limit"
