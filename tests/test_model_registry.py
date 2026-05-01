"""Tests for v2/model_registry.py — Model Registry routing (#47)."""

from unittest.mock import MagicMock, patch

import pytest

from v2.model_registry import ModelConfig, ModelRegistry, is_us, lead_bucket

# ── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture(name="registry")
def registry_fixture():
    """Default registry with the governed Apr 21 routing entries."""
    return ModelRegistry()


# ── US city routing ───────────────────────────────────────────────────────


class TestUSRouting:
    """US cities: OLS primary, XGB shadow across D-0/D-1/D-2."""

    @pytest.mark.parametrize("city", ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"])
    def test_us_d0_primary_is_ols(self, registry, city):
        primary = registry.get_primary(city, 0)
        assert primary is not None
        assert primary.name == "ols"
        assert primary.variant == "ols_base"
        assert primary.predict_fn == "predict"

    @pytest.mark.parametrize("city", ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"])
    def test_us_d0_shadow_is_xgb(self, registry, city):
        shadows = registry.get_shadows(city, 0)
        assert len(shadows) == 1
        assert shadows[0].name == "xgb"
        assert shadows[0].variant == "xgb_base"
        assert shadows[0].predict_fn == "predict_xgb"

    @pytest.mark.parametrize("city", ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"])
    def test_us_d1_primary_is_ols(self, registry, city):
        primary = registry.get_primary(city, 24)
        assert primary is not None
        assert primary.name == "ols"
        assert primary.variant == "ols_base"

    @pytest.mark.parametrize("city", ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"])
    def test_us_d1_shadow_is_xgb(self, registry, city):
        shadows = registry.get_shadows(city, 24)
        assert len(shadows) == 1
        assert shadows[0].name == "xgb"

    @pytest.mark.parametrize("city", ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"])
    def test_us_d2_primary_is_ols(self, registry, city):
        primary = registry.get_primary(city, 48)
        assert primary is not None
        assert primary.name == "ols"
        assert primary.variant == "ols_base"

    @pytest.mark.parametrize("city", ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"])
    def test_us_d2_shadow_is_xgb(self, registry, city):
        shadows = registry.get_shadows(city, 48)
        assert len(shadows) == 1
        assert shadows[0].name == "xgb"
        assert shadows[0].variant == "xgb_base"


# ── INTL city routing ────────────────────────────────────────────────────


class TestINTLRouting:
    """INTL cities: OLS primary, XGB shadow across D-0/D-1/D-2."""

    @pytest.mark.parametrize("city", ["Tokyo", "London", "Shanghai", "Paris", "Dubai", "Singapore"])
    def test_intl_d0_primary_is_ols(self, registry, city):
        primary = registry.get_primary(city, 0)
        assert primary is not None
        assert primary.name == "ols"
        assert primary.variant == "ols_base"
        assert primary.predict_fn == "predict"

    @pytest.mark.parametrize("city", ["Tokyo", "London", "Shanghai", "Paris", "Dubai", "Singapore"])
    def test_intl_d0_shadow_is_xgb(self, registry, city):
        shadows = registry.get_shadows(city, 0)
        assert len(shadows) == 1
        assert shadows[0].name == "xgb"
        assert shadows[0].variant == "xgb_base"

    @pytest.mark.parametrize("city", ["Tokyo", "London", "Shanghai", "Paris", "Dubai", "Singapore"])
    def test_intl_d1_primary_is_ols(self, registry, city):
        primary = registry.get_primary(city, 24)
        assert primary is not None
        assert primary.name == "ols"
        assert primary.variant == "ols_base"

    @pytest.mark.parametrize("city", ["Tokyo", "London", "Shanghai", "Paris", "Dubai", "Singapore"])
    def test_intl_d1_xgb_shadow(self, registry, city):
        """XGB D-1 is shadow for INTL."""
        shadows = registry.get_shadows(city, 24)
        xgb_shadows = [s for s in shadows if s.name == "xgb" and s.variant == "xgb_base"]
        assert len(xgb_shadows) == 1

    @pytest.mark.parametrize("city", ["Tokyo", "London", "Shanghai", "Paris", "Dubai", "Singapore"])
    def test_intl_d2_primary_is_ols(self, registry, city):
        primary = registry.get_primary(city, 48)
        assert primary is not None
        assert primary.name == "ols"
        assert primary.variant == "ols_base"

    @pytest.mark.parametrize("city", ["Tokyo", "London", "Shanghai", "Paris", "Dubai", "Singapore"])
    def test_intl_d2_xgb_shadow(self, registry, city):
        shadows = registry.get_shadows(city, 48)
        xgb_shadows = [s for s in shadows if s.name == "xgb" and s.variant == "xgb_base"]
        assert len(xgb_shadows) == 1


# ── Exchange filtering ────────────────────────────────────────────────────


class TestExchangeFiltering:
    def test_kalshi_returns_none_no_entries(self, registry):
        """No Kalshi entries registered yet — should return None."""
        primary = registry.get_primary("NYC", 0, exchange="kalshi")
        assert primary is None

    def test_kalshi_shadows_empty(self, registry):
        shadows = registry.get_shadows("NYC", 0, exchange="kalshi")
        assert shadows == []

    def test_polymarket_default_exchange(self, registry):
        """Default exchange is polymarket."""
        primary = registry.get_primary("NYC", 0)
        assert primary is not None
        assert primary.exchange == "polymarket"


# ── Fallback / edge cases ────────────────────────────────────────────────


class TestEdgeCases:
    def test_unknown_city_us_fallback(self, registry):
        """Cities not in config default to non-US (INTL routing)."""
        # If a city isn't in _US_CITIES, it routes as INTL
        primary = registry.get_primary("Atlantis", 0)
        # "Atlantis" is not in _US_CITIES, so it matches INTL rules
        if primary is not None:
            assert primary.name == "ols"

    def test_unsupported_lead_returns_none(self, registry):
        """Lead hours beyond the governed research sleeve should return no primary."""
        primary = registry.get_primary("NYC", 72)
        assert primary is None

    def test_unsupported_lead_no_shadows(self, registry):
        shadows = registry.get_shadows("NYC", 72)
        assert shadows == []

    @pytest.mark.parametrize(
        ("lead", "expected"),
        [(0, 0), (11, 0), (12, 24), (22, 24), (24, 24), (25, 48), (46, 48), (48, 48)],
    )
    def test_rolling_leads_map_to_model_buckets(self, lead, expected):
        assert lead_bucket(lead) == expected

    def test_rolling_d1_d2_leads_match_default_registry(self, registry):
        assert registry.get_primary("NYC", 22).variant == "ols_base"
        assert registry.get_primary("NYC", 46).variant == "ols_base"
        assert registry.get_shadows("Tokyo", 22)
        assert registry.get_shadows("Tokyo", 46)

    def test_get_all_includes_primary_and_shadow(self, registry):
        all_configs = registry.get_all("NYC", 0)
        roles = {c.role for c in all_configs}
        assert "primary" in roles
        assert "shadow" in roles
        # Disabled should NOT be in get_all
        assert "disabled" not in roles


# ── Registry mutation ─────────────────────────────────────────────────────


class TestRegistryMutation:
    def test_add_entry(self, registry):
        new_entry = ModelConfig(
            name="ols",
            variant="ols_conformal",
            region="US",
            leads=[0, 24],
            role="shadow",
            predict_fn="predict_conformal",
        )
        registry.add(new_entry)
        shadows = registry.get_shadows("NYC", 0)
        variants = [s.variant for s in shadows]
        assert "ols_conformal" in variants

    def test_remove_entry(self, registry):
        registry.remove("xgb_base")
        shadows = registry.get_shadows("NYC", 0)
        assert all(s.variant != "xgb_base" for s in shadows)

    def test_add_kalshi_entry(self, registry):
        kalshi_entry = ModelConfig(
            name="ols",
            variant="ols_base",
            region="US",
            leads=[0, 24],
            role="primary",
            predict_fn="predict",
            exchange="kalshi",
        )
        registry.add(kalshi_entry)
        primary = registry.get_primary("NYC", 0, exchange="kalshi")
        assert primary is not None
        assert primary.exchange == "kalshi"

    def test_empty_registry(self):
        """Empty registry returns None/empty for all queries."""
        empty = ModelRegistry(entries=[])
        assert empty.get_primary("NYC", 0) is None
        assert empty.get_shadows("NYC", 0) == []
        assert empty.get_all("NYC", 0) == []


# ── ModelConfig matching ──────────────────────────────────────────────────


class TestModelConfigMatching:
    def test_wildcard_region_matches_all(self):
        cfg = ModelConfig(name="ols", variant="ols_global", region="*", leads=[0, 24])
        assert cfg.matches("NYC", 0)
        assert cfg.matches("Tokyo", 0)
        assert cfg.matches("NYC", 24)

    def test_lead_filtering(self):
        cfg = ModelConfig(name="xgb", variant="xgb_d0_only", region="*", leads=[0])
        assert cfg.matches("NYC", 0)
        assert not cfg.matches("NYC", 24)

    def test_exchange_filtering(self):
        cfg = ModelConfig(
            name="ols", variant="ols_kalshi", region="US", leads=[0], exchange="kalshi"
        )
        assert cfg.matches("NYC", 0, exchange="kalshi")
        assert not cfg.matches("NYC", 0, exchange="polymarket")

    def test_is_us_function(self):
        """is_us should identify US cities from config."""
        assert is_us("NYC")
        assert is_us("Chicago")
        assert not is_us("Tokyo")
        assert not is_us("London")


# ── Behavioral parity with hardcoded Strategy G ──────────────────────────


class TestStrategyGParity:
    """Verify registry produces the current governed OLS-primary routing."""

    def _hardcoded_primary(self, city: str, lead_hours: int) -> str:
        """Current governed routing is OLS-primary across D-0/D-1/D-2."""
        del city, lead_hours
        return "ols"

    @pytest.mark.parametrize("city", ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"])
    @pytest.mark.parametrize("lead", [0, 24, 48])
    def test_us_parity(self, registry, city, lead):
        expected = self._hardcoded_primary(city, lead)
        primary = registry.get_primary(city, lead)
        assert primary is not None
        assert primary.name == expected

    @pytest.mark.parametrize("city", ["Tokyo", "London", "Shanghai", "Paris", "Dubai", "Singapore"])
    @pytest.mark.parametrize("lead", [0, 24, 48])
    def test_intl_parity(self, registry, city, lead):
        expected = self._hardcoded_primary(city, lead)
        primary = registry.get_primary(city, lead)
        assert primary is not None
        assert primary.name == expected


# ── ModelServer integration: conformal shadows via registry ───────────────


class TestModelServerConformalShadows:
    """Verify ModelServer registers conformal variants and resolves predict_fn."""

    def test_model_server_registers_conformal_shadows(self):
        from v2.model_server import ModelServer

        ms = ModelServer()
        # NYC D-0: should have xgb_base + xgb_cqr as shadows
        # (ols_conformal removed — replaced by per-bucket isotonic calibration in predict())
        shadows = ms.registry.get_shadows("NYC", 0)
        variants = {s.variant for s in shadows}
        assert "xgb_base" in variants
        assert "xgb_cqr" in variants

    def test_conformal_shadows_have_valid_predict_fn(self):
        from v2.model_server import ModelServer

        ms = ModelServer()
        shadows = ms.registry.get_shadows("NYC", 0)
        for s in shadows:
            fn = getattr(ms, s.predict_fn, None)
            assert fn is not None, f"ModelServer missing {s.predict_fn} for {s.variant}"
            assert callable(fn), f"{s.predict_fn} not callable"

    def test_intl_d1_conformal_shadows_include_xgb_base(self):
        """INTL D-1: xgb_base is shadow, CQR also present."""
        from v2.model_server import ModelServer

        ms = ModelServer()
        shadows = ms.registry.get_shadows("Tokyo", 24)
        variants = {s.variant for s in shadows}
        assert "xgb_base" in variants
        assert "xgb_cqr" in variants

    def test_d2_shadow_includes_xgb_base(self):
        from v2.model_server import ModelServer

        ms = ModelServer()
        shadows = ms.registry.get_shadows("Tokyo", 48)
        variants = {s.variant for s in shadows}
        assert "xgb_base" in variants

    def test_shadow_predict_fn_getattr_matches_signal_engine_pattern(self):
        """Signal engine does getattr(model_server, scfg.predict_fn) — verify it works."""
        from v2.model_server import ModelServer

        ms = ModelServer()
        for city in ["NYC", "Tokyo"]:
            for lead in [0, 24, 48]:
                shadows = ms.registry.get_shadows(city, lead)
                for scfg in shadows:
                    fn = getattr(ms, scfg.predict_fn, None)
                    assert fn is not None, (
                        f"getattr(ms, '{scfg.predict_fn}') returned None "
                        f"for {scfg.variant} ({city} D-{lead // 24})"
                    )

    def test_predict_conformal_returns_bucket_probs_key(self):
        """predict_conformal must return dict with bucket_probs key for shadow loop."""
        import json

        from v2.model_server import ModelServer

        ms = ModelServer()
        data = {
            "city": "NYC",
            "intercept": "1.5",
            "regression_coefs": json.dumps(
                {
                    "beta": {"gfs_seamless": 0.4, "ecmwf_ifs025": 0.6},
                    "gamma": {"gfs_seamless": 0.0, "ecmwf_ifs025": 0.0},
                }
            ),
            "residual_std": "2.5",
            "residual_std_by_lead": json.dumps({"0": 1.8, "24": 2.2}),
            "delta": "0.15",
            "delta_n": "30",
            "delta_calibrated": "1",
            "mean_spread": "3.5",
            "n_samples": "100",
            "models_used": json.dumps(["gfs_seamless", "ecmwf_ifs025"]),
            "rolling_bias": json.dumps({"0": -0.3}),
            "rolling_n": json.dumps({"0": 50}),
        }
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        with patch("v2.model_server.get_conn", return_value=mock_conn):
            assert ms.load_from_redis_data("NYC", data) is True

        result = ms.predict_conformal(
            "NYC",
            {"gfs_seamless": 75.0, "ecmwf_ifs025": 76.0},
            "2026-04-01",
            0,
            ensemble_spread=3.0,
            buckets=[("72-74", 72, 74), ("74-76", 74, 76), ("76-78", 76, 78)],
        )

        # Must have bucket_probs for shadow signal loop
        assert "bucket_probs" in result
        assert "conformal_bucket_probs" in result
        assert "base_bucket_probs" in result
        assert "conformal_width" in result
        # bucket_probs should be conformal (not base) — this is the critical test
        assert result["bucket_probs"] == result["conformal_bucket_probs"]
        # All buckets should have non-zero probs
        assert all(v > 0 for v in result["bucket_probs"].values())

    def test_predict_conformal_uncalibrated_still_has_bucket_probs(self):
        """Uncalibrated conformal should fallback but still have bucket_probs."""
        import json

        from v2.model_server import ModelServer

        ms = ModelServer()
        data = {
            "city": "NYC",
            "intercept": "1.5",
            "regression_coefs": json.dumps(
                {
                    "beta": {"gfs_seamless": 0.4, "ecmwf_ifs025": 0.6},
                    "gamma": {"gfs_seamless": 0.0, "ecmwf_ifs025": 0.0},
                }
            ),
            "residual_std": "2.5",
            "residual_std_by_lead": json.dumps({"0": 1.8}),
            "delta": "0.15",
            "delta_n": "0",
            "delta_calibrated": "0",
            "mean_spread": "3.5",
            "n_samples": "100",
            "models_used": json.dumps(["gfs_seamless", "ecmwf_ifs025"]),
            "rolling_bias": json.dumps({}),
            "rolling_n": json.dumps({}),
        }
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        with patch("v2.model_server.get_conn", return_value=mock_conn):
            assert ms.load_from_redis_data("NYC", data) is True
        # No conformal calibration — should fallback

        result = ms.predict_conformal(
            "NYC",
            {"gfs_seamless": 75.0, "ecmwf_ifs025": 76.0},
            "2026-04-01",
            0,
            buckets=[("74-76", 74, 76), ("76-78", 76, 78)],
        )

        assert "bucket_probs" in result
        assert result.get("conformal_fallback") is True
        # Fallback: conformal_bucket_probs == base bucket_probs
        assert result["conformal_bucket_probs"] == result["base_bucket_probs"]
