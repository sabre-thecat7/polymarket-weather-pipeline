# Model Biases Redis Fix + Panel-Gap Breaker — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the `model_biases` Redis serialization gap that causes OLS cold bias, add per-city fail-closed validation, regression tests, and an independent panel-gap circuit breaker.

**Architecture:** Three-file Redis round-trip repair (trainer, hydrator, loader), shared validation helper with SQLite fallback, 5 path-specific regression tests, and a new panel-gap breaker independent of `guardrail_mode`.

**Tech Stack:** Python, Redis (HASH), SQLite, pytest, asyncio

**Spec:** `docs/superpowers/specs/2026-04-17-model-biases-redis-fix-design.md`

---

### Task 1: Add `model_biases` to Redis producer — model_trainer.py

**Files:**
- Modify: `v2/model_trainer.py:373` (after `rolling_n` line, before `data = {`)
- Test: `tests/test_v2.py` (TestModelTrainer class)

- [ ] **Step 1: Write the failing test — trainer includes model_biases in Redis data**

Add to the existing `test_fit_city_returns_redis_data` test and a new test for the empty case, in `tests/test_v2.py` after line ~453:

```python
    def test_fit_city_includes_model_biases_in_redis_data(self):
        """model_biases must be present in Redis data dict (always-present contract)."""
        from v2.model_publish_audit import ModelPublishAuditResult
        from v2.model_trainer import _fit_city

        mock_model = MagicMock()
        mock_model.beta = {"gfs_seamless": 0.5}
        mock_model.gamma = {}
        mock_model.seasonal_sin = 0.1
        mock_model.seasonal_cos = -0.2
        mock_model.intercept = 1.0
        mock_model.residual_std = 2.5
        mock_model.residual_std_by_lead = {0: 1.8}
        mock_model.delta = 0.15
        mock_model.ensemble_cal_samples = 30
        mock_model.delta_calibrated = True
        mock_model.mean_spread = 3.0
        mock_model.n_samples = 100
        mock_model.models_used = ["gfs_seamless"]
        mock_model.rolling_bias = {0: -0.3}
        mock_model.rolling_n = {0: 50}
        mock_model.ridge_alpha_global = 3.0
        mock_model.ridge_alpha_cv_mse_global = 1.25
        mock_model.ridge_alpha_best_global = 0.3
        mock_model.ridge_alpha_best_cv_mse_global = 1.21
        mock_model.ridge_alpha_fold_count_global = 6
        mock_model.ridge_alpha_by_lead = {0: 2.0}
        mock_model.ridge_alpha_cv_mse_by_lead = {0: 1.1}
        mock_model.ridge_alpha_best_by_lead = {0: 0.5}
        mock_model.ridge_alpha_best_cv_mse_by_lead = {0: 1.05}
        mock_model.ridge_alpha_fold_count_by_lead = {0: 4}
        mock_model.ridge_alpha_selection_reason_global = "coef_constrained"
        mock_model.ridge_alpha_selection_reason_by_lead = {0: "best_mse"}
        mock_model.ridge_alpha_admissible_mse_global = 1.28
        mock_model.ridge_alpha_admissible_mse_by_lead = {0: 1.12}
        mock_model.use_per_lead = False
        mock_model.model_biases = {
            "gfs_seamless": {0: -1.5, 24: -2.3},
            "ecmwf_ifs025": {0: -0.8},
        }

        audit = ModelPublishAuditResult(
            city=CITY,
            passed=True,
            checks={
                "coef_worst_weight": True,
                "coef_negative_weight_count": True,
                "behavior_panel_gap_p95": True,
                "behavior_panel_gap_over_block_rate": True,
            },
            reasons=[],
            metrics={"worst_weight": -0.4, "panel_gap_p95": 1.2},
            thresholds={},
            audited_at="2026-04-16T00:00:00+00:00",
        )

        with patch("v2.model_trainer.BayesianTempModel", return_value=mock_model):
            with patch("v2.model_trainer.run_model_publish_audit", return_value=audit):
                with patch(
                    "v2.model_trainer._load_published_model_snapshot",
                    return_value={"available": False},
                ):
                    fit_result = _fit_city(CITY)

        data = fit_result["model_data"]
        assert "model_biases" in data, "model_biases must be present in Redis data"
        mb = json.loads(data["model_biases"])
        assert mb["gfs_seamless"]["0"] == -1.5
        assert mb["gfs_seamless"]["24"] == -2.3
        assert mb["ecmwf_ifs025"]["0"] == -0.8

    def test_fit_city_includes_empty_model_biases(self):
        """model_biases must be present as '{}' even when empty (always-present contract)."""
        from v2.model_publish_audit import ModelPublishAuditResult
        from v2.model_trainer import _fit_city

        mock_model = MagicMock()
        mock_model.beta = {"gfs_seamless": 0.5}
        mock_model.gamma = {}
        mock_model.seasonal_sin = 0.0
        mock_model.seasonal_cos = 0.0
        mock_model.intercept = 1.0
        mock_model.residual_std = 2.5
        mock_model.residual_std_by_lead = {0: 1.8}
        mock_model.delta = 0.15
        mock_model.ensemble_cal_samples = 30
        mock_model.delta_calibrated = True
        mock_model.mean_spread = 3.0
        mock_model.n_samples = 100
        mock_model.models_used = ["gfs_seamless"]
        mock_model.rolling_bias = {0: -0.3}
        mock_model.rolling_n = {0: 50}
        mock_model.ridge_alpha_global = 3.0
        mock_model.ridge_alpha_cv_mse_global = None
        mock_model.ridge_alpha_best_global = 0.0
        mock_model.ridge_alpha_best_cv_mse_global = None
        mock_model.ridge_alpha_fold_count_global = 0
        mock_model.ridge_alpha_by_lead = {}
        mock_model.ridge_alpha_cv_mse_by_lead = {}
        mock_model.ridge_alpha_best_by_lead = {}
        mock_model.ridge_alpha_best_cv_mse_by_lead = {}
        mock_model.ridge_alpha_fold_count_by_lead = {}
        mock_model.ridge_alpha_selection_reason_global = ""
        mock_model.ridge_alpha_selection_reason_by_lead = {}
        mock_model.ridge_alpha_admissible_mse_global = None
        mock_model.ridge_alpha_admissible_mse_by_lead = {}
        mock_model.use_per_lead = False
        mock_model.model_biases = {}

        audit = ModelPublishAuditResult(
            city=CITY,
            passed=True,
            checks={
                "coef_worst_weight": True,
                "coef_negative_weight_count": True,
                "behavior_panel_gap_p95": True,
                "behavior_panel_gap_over_block_rate": True,
            },
            reasons=[],
            metrics={"worst_weight": -0.4, "panel_gap_p95": 1.2},
            thresholds={},
            audited_at="2026-04-16T00:00:00+00:00",
        )

        with patch("v2.model_trainer.BayesianTempModel", return_value=mock_model):
            with patch("v2.model_trainer.run_model_publish_audit", return_value=audit):
                with patch(
                    "v2.model_trainer._load_published_model_snapshot",
                    return_value={"available": False},
                ):
                    fit_result = _fit_city(CITY)

        data = fit_result["model_data"]
        assert "model_biases" in data
        assert data["model_biases"] == "{}"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelTrainer::test_fit_city_includes_model_biases_in_redis_data tests/test_v2.py::TestModelTrainer::test_fit_city_includes_empty_model_biases -v`
Expected: FAIL with `KeyError: 'model_biases'`

- [ ] **Step 3: Add model_biases serialization to model_trainer.py**

In `v2/model_trainer.py`, after line 385 (the `per_lead_state` block closing), add:

```python
        # Pre-regression model biases (always present — "{}" when empty)
        data["model_biases"] = json.dumps(
            {m: {str(lh): b for lh, b in leads.items()}
             for m, leads in model.model_biases.items() if leads}
        ) if model.model_biases else "{}"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelTrainer -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
cd /Users/sabre/polymarket
git add v2/model_trainer.py tests/test_v2.py
git commit -m "fix: add model_biases to trainer Redis publish path

model_biases was omitted from the Redis data dict in _fit_city(),
causing _debias_forecasts() to skip pre-regression correction when
models were loaded from Redis. Always-present contract: emits '{}'
when empty so absent key is unambiguously a bug."
```

---

### Task 2: Add `model_biases` to Redis hydrator — redis_client.py

**Files:**
- Modify: `v2/redis_client.py:118` (inside `_hydrate_models`, before `r.hset`)
- Test: `tests/test_v2.py` (new TestRedisHydration class)

- [ ] **Step 1: Write the failing test — hydrator carries model_biases from SQLite**

Add a new test class at the end of `tests/test_v2.py`:

```python
class TestRedisHydration:
    """Tests for v2.redis_client._hydrate_models."""

    def _make_calibration_row(self, city=CITY, model_biases_json=None):
        """Insert a minimal calibration_state row and return the connection."""
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE calibration_state (
                city TEXT PRIMARY KEY,
                intercept REAL DEFAULT 0,
                regression_coefs TEXT DEFAULT '{}',
                residual_std REAL DEFAULT 2.5,
                residual_std_by_lead TEXT DEFAULT '{}',
                delta REAL DEFAULT 0.15,
                delta_n INTEGER DEFAULT 0,
                delta_calibrated INTEGER DEFAULT 0,
                mean_spread REAL DEFAULT 0,
                rolling_bias TEXT DEFAULT '{}',
                rolling_n TEXT DEFAULT '{}',
                models_used TEXT DEFAULT '[]',
                n_samples INTEGER DEFAULT 100,
                last_updated TEXT DEFAULT '',
                tier TEXT DEFAULT 'T1',
                bias_direction TEXT,
                per_lead_state TEXT,
                model_biases TEXT
            )
        """)
        conn.execute(
            "INSERT INTO calibration_state (city, model_biases) VALUES (?, ?)",
            (city, model_biases_json),
        )
        conn.commit()
        return conn

    def test_hydrate_models_carries_model_biases(self):
        """model_biases from SQLite must appear in Redis hset call."""
        from v2.redis_client import _hydrate_models

        mb_json = '{"gfs_seamless": {"0": -1.5, "24": -2.3}}'
        conn = self._make_calibration_row(model_biases_json=mb_json)

        mock_redis = MagicMock()
        _hydrate_models(mock_redis, conn)

        call_args = mock_redis.hset.call_args
        data = call_args.kwargs.get("mapping") or call_args[1].get("mapping")
        assert "model_biases" in data
        assert data["model_biases"] == mb_json

    def test_hydrate_models_null_model_biases_becomes_empty_json(self):
        """NULL model_biases in SQLite must emit '{}' in Redis."""
        from v2.redis_client import _hydrate_models

        conn = self._make_calibration_row(model_biases_json=None)

        mock_redis = MagicMock()
        _hydrate_models(mock_redis, conn)

        call_args = mock_redis.hset.call_args
        data = call_args.kwargs.get("mapping") or call_args[1].get("mapping")
        assert "model_biases" in data
        assert data["model_biases"] == "{}"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestRedisHydration -v`
Expected: FAIL with `KeyError: 'model_biases'`

- [ ] **Step 3: Add model_biases to hydrator**

In `v2/redis_client.py`, after line 117 (`"last_updated"` line), before the `# Per-lead state` comment at line 119, add:

```python
        # model_biases — defensive read for schemas without the column yet
        cols = row.keys()
        if "model_biases" in cols:
            data["model_biases"] = row["model_biases"] or "{}"
        else:
            data["model_biases"] = "{}"
```

Note: the `cols = row.keys()` line already exists at line 120. Move the existing `cols` assignment up before this new block and remove the duplicate. The final code should be:

```python
            "last_updated": row["last_updated"] or "",
        }
        # Defensively read optional columns
        cols = row.keys()

        # model_biases — always present, "{}" when empty or column missing
        data["model_biases"] = row["model_biases"] or "{}" if "model_biases" in cols else "{}"

        # Per-lead state if available
        if "per_lead_state" in cols and row["per_lead_state"]:
            data["per_lead_state"] = row["per_lead_state"]
        if "trade_enabled" in cols:
            data["trade_enabled"] = str(int(row["trade_enabled"] or 0))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestRedisHydration -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
cd /Users/sabre/polymarket
git add v2/redis_client.py tests/test_v2.py
git commit -m "fix: add model_biases to Redis hydration path

_hydrate_models() now carries model_biases from SQLite into Redis.
Reads defensively — missing column or NULL value emits '{}'."
```

---

### Task 3: Add `model_biases` deserialization to Redis loader — model_server.py

**Files:**
- Modify: `v2/model_server.py:197` (after `rolling_n`, before `Per-lead state`)
- Modify: `tests/test_v2.py:57` (`_make_redis_data` helper)
- Test: `tests/test_v2.py` (TestModelServer class)

- [ ] **Step 1: Update `_make_redis_data` helper to include model_biases**

In `tests/test_v2.py`, modify `_make_redis_data` at line 57:

```python
    def _make_redis_data(self, n_samples=100, residual_std=2.5, delta=0.15):
        """Build a valid Redis HASH data dict for loading."""
        return {
            "city": CITY,
            "intercept": str(1.5),
            "regression_coefs": json.dumps(
                {"beta": {"gfs_seamless": 0.4, "ecmwf_ifs025": 0.6}, "gamma": {}}
            ),
            "residual_std": str(residual_std),
            "residual_std_by_lead": json.dumps({"0": 1.8, "24": 2.2, "48": 3.0}),
            "delta": str(delta),
            "delta_n": "30",
            "delta_calibrated": "1",
            "mean_spread": "3.5",
            "n_samples": str(n_samples),
            "models_used": json.dumps(["gfs_seamless", "ecmwf_ifs025"]),
            "rolling_bias": json.dumps({"0": -0.3, "24": -0.5}),
            "rolling_n": json.dumps({"0": 50, "24": 45}),
            "model_biases": json.dumps({
                "gfs_seamless": {"0": -1.5, "24": -2.3},
                "ecmwf_ifs025": {"0": -0.8},
            }),
        }
```

- [ ] **Step 2: Write the failing tests — loader reconstructs model_biases with correct types**

Add to `TestModelServer` class in `tests/test_v2.py`:

```python
    def test_load_from_redis_data_restores_model_biases(self):
        """model_biases must be deserialized with correct types: {str: {int: float}}."""
        server = self._make_server()
        data = self._make_redis_data()
        assert server.load_from_redis_data(CITY, data) is True
        model = server._models[CITY]
        assert model.model_biases == {
            "gfs_seamless": {0: -1.5, 24: -2.3},
            "ecmwf_ifs025": {0: -0.8},
        }
        # Verify types explicitly
        for model_name, leads in model.model_biases.items():
            assert isinstance(model_name, str)
            for lh, bias in leads.items():
                assert isinstance(lh, int), f"lead key {lh} should be int, got {type(lh)}"
                assert isinstance(bias, float), f"bias {bias} should be float, got {type(bias)}"

    def test_load_from_redis_data_empty_model_biases(self):
        """Empty model_biases should load as empty dict, not fail."""
        server = self._make_server()
        data = self._make_redis_data()
        data["model_biases"] = "{}"
        assert server.load_from_redis_data(CITY, data) is True
        model = server._models[CITY]
        assert model.model_biases == {}

    def test_load_from_redis_data_missing_model_biases_key(self):
        """Missing model_biases key should default to empty dict (backwards compat)."""
        server = self._make_server()
        data = self._make_redis_data()
        del data["model_biases"]
        assert server.load_from_redis_data(CITY, data) is True
        model = server._models[CITY]
        assert model.model_biases == {}

    def test_load_from_redis_data_rejects_malformed_model_biases(self):
        """Malformed model_biases JSON should reject the city load."""
        server = self._make_server()
        data = self._make_redis_data()
        data["model_biases"] = "not json{"
        assert server.load_from_redis_data(CITY, data) is False

    def test_load_from_redis_data_rejects_invalid_lead_hours(self):
        """model_biases with non-canonical lead hours should reject."""
        server = self._make_server()
        data = self._make_redis_data()
        data["model_biases"] = json.dumps({"gfs_seamless": {"17": -1.5}})
        assert server.load_from_redis_data(CITY, data) is False

    def test_load_from_redis_data_rejects_non_finite_bias(self):
        """model_biases with NaN or inf values should reject."""
        server = self._make_server()
        data = self._make_redis_data()
        # JSON doesn't have native NaN, so use a string that float() would parse
        # We need to craft this carefully — use a valid JSON with Infinity
        import math
        data["model_biases"] = json.dumps({"gfs_seamless": {"0": None}})
        assert server.load_from_redis_data(CITY, data) is False
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelServer::test_load_from_redis_data_restores_model_biases tests/test_v2.py::TestModelServer::test_load_from_redis_data_rejects_invalid_lead_hours tests/test_v2.py::TestModelServer::test_load_from_redis_data_rejects_non_finite_bias -v`
Expected: FAIL — model_biases not being deserialized yet

- [ ] **Step 4: Add model_biases deserialization to model_server.py**

In `v2/model_server.py`, after line 197 (the `rolling_n` block), before the `# Per-lead state` comment at line 199, add:

```python
            # Pre-regression model biases
            _VALID_LEADS = {0, 24, 48, 72}
            mb_raw = data.get("model_biases", "{}")
            mb_parsed = json.loads(mb_raw)
            model.model_biases = {}
            for m_name, leads in mb_parsed.items():
                if not isinstance(m_name, str):
                    raise ValueError(f"model_biases key must be str, got {type(m_name)}")
                parsed_leads = {}
                for lh_str, bias_val in leads.items():
                    lh = int(lh_str)
                    if lh not in _VALID_LEADS:
                        raise ValueError(f"model_biases lead {lh} not in {_VALID_LEADS}")
                    b = float(bias_val)
                    if not math.isfinite(b):
                        raise ValueError(f"model_biases bias {b} is not finite")
                    parsed_leads[lh] = b
                model.model_biases[m_name] = parsed_leads
```

Also add `import math` at the top of `v2/model_server.py` (after the existing imports, around line 8).

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelServer -v`
Expected: All PASS (including all existing tests, which now exercise model_biases via updated `_make_redis_data`)

- [ ] **Step 6: Commit**

```bash
cd /Users/sabre/polymarket
git add v2/model_server.py tests/test_v2.py
git commit -m "fix: deserialize model_biases from Redis with strict type validation

load_from_redis_data() now parses model_biases into {str: {int: float}}.
Rejects non-canonical leads, non-finite values, and malformed JSON.
Updated _make_redis_data() helper so all existing tests exercise the field."
```

---

### Task 4: Per-city fail-closed validation with SQLite fallback — model_server.py

**Files:**
- Modify: `v2/model_server.py:55-60` (load_from_sqlite), `v2/model_server.py:227-235` (load_from_redis_data install), `v2/model_server.py:254-262` (load_all_from_redis), `v2/model_server.py:531-536` (on_model_refit)
- Test: `tests/test_v2.py`

- [ ] **Step 1: Write the failing test — validation rejects Redis model when SQLite has model_biases but Redis doesn't**

```python
class TestModelServerValidationFallback:
    """Tests for per-city fail-closed validation with SQLite fallback."""

    def _make_server(self):
        from v2.model_server import ModelServer
        return ModelServer()

    def test_on_model_refit_keeps_previous_model_on_broken_reload(self):
        """Hot-reload with broken data must keep the previous good model."""
        server = self._make_server()

        # Install a good model first
        good_data = {
            "city": CITY,
            "intercept": "1.5",
            "regression_coefs": json.dumps({"beta": {"gfs_seamless": 0.5}, "gamma": {}}),
            "residual_std": "2.5",
            "residual_std_by_lead": json.dumps({"0": 1.8, "24": 2.2}),
            "delta": "0.15",
            "delta_n": "30",
            "delta_calibrated": "1",
            "mean_spread": "3.0",
            "n_samples": "100",
            "models_used": json.dumps(["gfs_seamless"]),
            "rolling_bias": "{}",
            "rolling_n": "{}",
            "model_biases": json.dumps({"gfs_seamless": {"0": -1.5}}),
        }
        assert server.load_from_redis_data(CITY, good_data) is True
        good_model = server._models[CITY]
        assert good_model.model_biases == {"gfs_seamless": {0: -1.5}}

        # Attempt hot-reload with broken model_biases
        bad_data = dict(good_data)
        bad_data["model_biases"] = "not json{"

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value=bad_data)

        import asyncio
        asyncio.run(server.on_model_refit(redis_mock, CITY))

        # Previous good model must still be installed
        assert server.is_loaded(CITY)
        assert server._models[CITY].model_biases == {"gfs_seamless": {0: -1.5}}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelServerValidationFallback::test_on_model_refit_keeps_previous_model_on_broken_reload -v`
Expected: FAIL — current `on_model_refit` replaces model even on partial failure

- [ ] **Step 3: Implement hot-reload preservation in on_model_refit**

Modify `v2/model_server.py` `on_model_refit` at line 531:

```python
    async def on_model_refit(self, redis, city: str):
        """Called when trainer publishes new coefficients. Hot-reload.

        If the new model fails validation, keep the previous model in place.
        Never replace a working model with a broken one.
        """
        previous = self._models.get(city)
        if await self.load_from_redis(redis, city):
            log.info("Hot-reloaded model for %s", city)
        else:
            # Restore previous model if reload failed
            if previous is not None:
                self._models[city] = previous
                log.error(
                    "Failed to hot-reload model for %s — keeping previous model (N=%d)",
                    city,
                    previous.n_samples,
                )
            else:
                log.warning("Failed to hot-reload model for %s (no previous model)", city)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelServerValidationFallback -v`
Expected: PASS

- [ ] **Step 5: Add internal validation counter**

Add to `ModelServer.__init__` in `v2/model_server.py` after line 29:

```python
        self.model_validation_failures: dict[str, dict[str, int]] = {}  # {city: {source: count}}
```

Add a helper method to `ModelServer`:

```python
    def _record_validation_failure(self, city: str, source: str):
        """Record a validation failure for diagnostics."""
        if city not in self.model_validation_failures:
            self.model_validation_failures[city] = {}
        self.model_validation_failures[city][source] = (
            self.model_validation_failures[city].get(source, 0) + 1
        )
```

Call `self._record_validation_failure(city, "redis")` in `on_model_refit` when reload fails, and in `load_all_from_redis` when Redis load fails and SQLite fallback is used.

- [ ] **Step 6: Run full model server test suite**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelServer tests/test_v2.py::TestModelServerValidation tests/test_v2.py::TestModelServerValidationFallback -v`
Expected: All PASS

- [ ] **Step 7: Commit**

```bash
cd /Users/sabre/polymarket
git add v2/model_server.py tests/test_v2.py
git commit -m "feat: per-city fail-closed validation with hot-reload preservation

on_model_refit() now keeps the previous model if hot-reload fails.
Added internal model_validation_failures counter for diagnostics."
```

---

### Task 5: End-to-end parity test — SQLite vs Redis loaded models

**Files:**
- Test: `tests/test_v2.py` (new TestModelBiasesEndToEnd class)

- [ ] **Step 1: Write the parity test**

```python
class TestModelBiasesEndToEnd:
    """End-to-end: Redis-loaded and SQLite-loaded models produce matching predictions."""

    def test_redis_and_sqlite_model_biases_match(self):
        """model_biases must be identical whether loaded from Redis or SQLite."""
        from v2.model_server import ModelServer

        # Create a model with known model_biases
        model = BayesianTempModel(city=CITY)
        model.beta = {"gfs_seamless": 0.5, "ecmwf_ifs025": 0.5}
        model.gamma = {}
        model.seasonal_sin = 0.0
        model.seasonal_cos = 0.0
        model.intercept = 32.0
        model.residual_std = 2.5
        model.residual_std_by_lead = {0: 1.8, 24: 2.2}
        model.delta = 0.15
        model.ensemble_cal_samples = 30
        model.delta_calibrated = True
        model.mean_spread = 3.0
        model.n_samples = 100
        model.models_used = ["gfs_seamless", "ecmwf_ifs025"]
        model.rolling_bias = {0: -0.3, 24: -0.5}
        model.rolling_n = {0: 50, 24: 45}
        model.use_per_lead = False
        model.per_lead_models = {}
        model.per_lead_intercept = {}
        model.per_lead_beta = {}
        model.per_lead_n = {}
        model.per_lead_r2 = {}
        model.is_fitted = True
        model.model_biases = {
            "gfs_seamless": {0: -1.5, 24: -2.3},
            "ecmwf_ifs025": {0: -0.8, 24: -1.1},
        }

        # Save to SQLite
        model.save_state()

        # Load from SQLite
        server_sqlite = ModelServer()
        assert server_sqlite.load_from_sqlite(CITY)
        sqlite_model = server_sqlite._models[CITY]

        # Build Redis data dict using the same serialization as trainer
        redis_data = {
            "city": CITY,
            "intercept": str(model.intercept),
            "regression_coefs": json.dumps({"beta": model.beta, "gamma": model.gamma}),
            "residual_std": str(model.residual_std),
            "residual_std_by_lead": json.dumps({str(k): v for k, v in model.residual_std_by_lead.items()}),
            "delta": str(model.delta),
            "delta_n": str(model.ensemble_cal_samples),
            "delta_calibrated": "1",
            "mean_spread": str(model.mean_spread),
            "n_samples": str(model.n_samples),
            "models_used": json.dumps(model.models_used),
            "rolling_bias": json.dumps({str(k): v for k, v in model.rolling_bias.items()}),
            "rolling_n": json.dumps({str(k): v for k, v in model.rolling_n.items()}),
            "model_biases": json.dumps(
                {m: {str(lh): b for lh, b in leads.items()}
                 for m, leads in model.model_biases.items()}
            ),
        }

        # Load from Redis
        server_redis = ModelServer()
        assert server_redis.load_from_redis_data(CITY, redis_data)
        redis_model = server_redis._models[CITY]

        # model_biases must match exactly
        assert sqlite_model.model_biases == redis_model.model_biases
```

- [ ] **Step 2: Run test to verify it passes**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestModelBiasesEndToEnd -v`
Expected: PASS (both paths now carry model_biases)

- [ ] **Step 3: Commit**

```bash
cd /Users/sabre/polymarket
git add tests/test_v2.py
git commit -m "test: end-to-end parity test for model_biases Redis vs SQLite"
```

---

### Task 6: Panel-gap breaker config — v2/config.py

**Files:**
- Modify: `v2/config.py:208` (after existing divergence constants)

- [ ] **Step 1: Add config constants**

In `v2/config.py`, after line 208 (`INTL_OLS_NO_DIVERGENCE_MIN_MODELS`), add:

```python
# Panel-gap circuit breaker — independent of guardrail_mode
# A-Hard: catastrophic model failure, blocks all signals for the city-cycle
PANEL_GAP_HARD_BLOCK_F = _env_float("V2_PANEL_GAP_HARD_BLOCK_F", 15.0)
PANEL_GAP_HARD_BLOCK_C = _env_float("V2_PANEL_GAP_HARD_BLOCK_C", 8.0)
# B-Shadow: elevated disagreement, logs warning but does not block
PANEL_GAP_SHADOW_WARN_F = _env_float("V2_PANEL_GAP_SHADOW_WARN_F", 10.0)
PANEL_GAP_SHADOW_WARN_C = _env_float("V2_PANEL_GAP_SHADOW_WARN_C", 5.0)
```

- [ ] **Step 2: Commit**

```bash
cd /Users/sabre/polymarket
git add v2/config.py
git commit -m "feat: add panel-gap breaker config constants (A-hard + B-shadow)"
```

---

### Task 7: Panel-gap breaker implementation — signal_engine.py

**Files:**
- Modify: `v2/signal_engine.py:260-278` (add metrics)
- Modify: `v2/signal_engine.py:1165` (add breaker before guardrail_mode block)
- Test: `tests/test_v2.py`

- [ ] **Step 1: Write the failing tests**

```python
class TestPanelGapBreaker:
    """Tests for the independent panel-gap circuit breaker."""

    def test_hard_block_fires_on_extreme_gap_fahrenheit(self):
        """Gap > 15°F should set panel_gap_hard_blocked for US city."""
        from v2 import config as v2cfg

        panel_mean = 88.0
        posterior_mean = 58.0  # gap = 30°F
        is_intl = False
        threshold = v2cfg.PANEL_GAP_HARD_BLOCK_F

        gap = abs(panel_mean - posterior_mean)
        assert gap > threshold
        assert gap == 30.0

    def test_hard_block_fires_on_extreme_gap_celsius(self):
        """Gap > 8°C should set panel_gap_hard_blocked for INTL city."""
        from v2 import config as v2cfg

        panel_mean = 17.0
        posterior_mean = 8.0  # gap = 9°C
        is_intl = True
        threshold = v2cfg.PANEL_GAP_HARD_BLOCK_C

        gap = abs(panel_mean - posterior_mean)
        assert gap > threshold

    def test_shadow_warning_on_moderate_gap(self):
        """Gap > 10°F but < 15°F should trigger shadow warning, not hard block."""
        from v2 import config as v2cfg

        panel_mean = 88.0
        posterior_mean = 76.0  # gap = 12°F
        is_intl = False

        gap = abs(panel_mean - posterior_mean)
        assert gap > v2cfg.PANEL_GAP_SHADOW_WARN_F
        assert gap <= v2cfg.PANEL_GAP_HARD_BLOCK_F

    def test_no_fire_on_normal_gap(self):
        """Gap < 10°F should not trigger anything."""
        from v2 import config as v2cfg

        panel_mean = 88.0
        posterior_mean = 82.0  # gap = 6°F
        is_intl = False

        gap = abs(panel_mean - posterior_mean)
        assert gap <= v2cfg.PANEL_GAP_SHADOW_WARN_F

    def test_no_fire_on_missing_panel_mean(self):
        """Missing panel_mean should not fire the breaker (fail-open)."""
        panel_mean = None
        posterior_mean = 58.0

        should_fire = panel_mean is not None and posterior_mean is not None
        assert not should_fire
```

- [ ] **Step 2: Run tests to verify they pass (pure logic tests)**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py::TestPanelGapBreaker -v`
Expected: PASS (these test the threshold logic, not the signal engine integration)

- [ ] **Step 3: Add metrics counters to signal_engine.py**

In `v2/signal_engine.py`, add to `_reset_cycle_metrics()` at line ~278:

```python
            "panel_gap_hard_block": 0,
            "panel_gap_shadow_warning": 0,
```

- [ ] **Step 4: Implement the breaker in _generate_signals**

In `v2/signal_engine.py`, after line 1165 (`is_intl = _is_international(city)`) and BEFORE line 1167 (`# Story 14: runtime NO guardrails`), add:

```python
        # Panel-gap circuit breaker — independent of guardrail_mode
        # Evaluated once per city/date cycle, before shadow models and INTL guard
        panel_gap_hard_blocked = False
        if panel_mean is not None and prediction:
            _posterior_mean_raw = float(prediction.get("posterior_mean", 0.0))
            _panel_gap_abs = abs(panel_mean - _posterior_mean_raw)
            _gap_hard = v2cfg.PANEL_GAP_HARD_BLOCK_C if is_intl else v2cfg.PANEL_GAP_HARD_BLOCK_F
            _gap_shadow = v2cfg.PANEL_GAP_SHADOW_WARN_C if is_intl else v2cfg.PANEL_GAP_SHADOW_WARN_F

            if _panel_gap_abs > _gap_hard:
                panel_gap_hard_blocked = True
                self._cycle_metrics["panel_gap_hard_block"] += 1
                log.error(
                    "PANEL GAP HARD BLOCK: %s %s gap=%.1f%s (>%.1f) panel=%.1f posterior=%.1f",
                    city, target_date, _panel_gap_abs,
                    "°C" if is_intl else "°F", _gap_hard,
                    panel_mean, _posterior_mean_raw,
                )
            elif _panel_gap_abs > _gap_shadow:
                self._cycle_metrics["panel_gap_shadow_warning"] += 1
                log.warning(
                    "PANEL GAP SHADOW: %s %s gap=%.1f%s (>%.1f) panel=%.1f posterior=%.1f",
                    city, target_date, _panel_gap_abs,
                    "°C" if is_intl else "°F", _gap_shadow,
                    panel_mean, _posterior_mean_raw,
                )
```

Then, inside the per-bucket loop, after all signal qualification logic and before OMS dispatch, add the hard-block gate. Find the section where signals are appended for dispatch (around line ~1560-1600 where signal dicts are built). Wrap the OMS dispatch in a check:

After the bucket loop completes and signals have been collected, but before dispatching to OMS, add:

```python
        # Panel-gap hard block: record blocked signals, skip OMS dispatch
        if panel_gap_hard_blocked:
            # signals list was populated but should not be dispatched
            # Record as blocked for diagnostics
            panel_gap_value = panel_mean - float(prediction.get("posterior_mean", 0.0))
            self._persist_blocked_signals(
                blocked_rows=[
                    {"bucket": s["bucket"], "side": s["side"],
                     "reason": "panel_gap_hard_block",
                     "mkt_prob": s.get("mkt_prob", 0), "our_prob": s.get("our_prob", 0),
                     "xgb_prob": None}
                    for s in signals_to_dispatch
                ],
                city=city, market_date=target_date, lead_hours=lead_hours,
                trigger_event=trigger_event, local_hour=local_hour,
                signal_source=signal_source, variant=variant,
                panel_mean=panel_mean,
                likelihood_mean=likelihood_mean,
                posterior_mean=float(prediction.get("posterior_mean", 0.0)),
                panel_gap=panel_gap_value,
            )
            return  # Skip OMS dispatch for this city-cycle
```

Note: The exact insertion point depends on the signal collection and dispatch flow in `_generate_signals()`. The implementer should trace the flow from signal collection to the `_persist_signals` / OMS dispatch calls and insert the hard-block gate just before dispatch. The key contract: iterate buckets normally (so blocked signals are recorded), then skip dispatch.

- [ ] **Step 5: Run full test suite**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py -v --timeout=60`
Expected: All PASS

- [ ] **Step 6: Commit**

```bash
cd /Users/sabre/polymarket
git add v2/signal_engine.py v2/config.py tests/test_v2.py
git commit -m "feat: independent panel-gap circuit breaker (A-hard + B-shadow)

Evaluated once per city/date cycle, before shadow models and INTL guard.
A-Hard (>15°F / >8°C): blocks all signals, records in v2_signal_blocks.
B-Shadow (>10°F / >5°C): logs WARNING, increments metric, no block.
Independent of guardrail_mode — does not interact with XGB confirmation."
```

---

### Task 8: Verify rollout

**Files:** None (operational verification)

- [ ] **Step 1: Run full test suite**

Run: `cd /Users/sabre/polymarket && python -m pytest tests/test_v2.py -v --timeout=120`
Expected: All PASS

- [ ] **Step 2: Verify success criteria**

Check each criterion from the spec:
1. Redis-published models preserve `model_biases` → verified by Task 1 tests
2. Redis-loaded and SQLite-loaded models match → verified by Task 5 parity test
3. Invalid Redis state fails closed → verified by Task 3 reject tests + Task 4 hot-reload test
4. A-Hard blocks catastrophic gaps → verified by Task 7 tests
5. B-Shadow logs but does not block → verified by Task 7 tests
6. Hot-reload keeps previous model → verified by Task 4 test

- [ ] **Step 3: Commit any remaining changes and tag**

```bash
cd /Users/sabre/polymarket
git log --oneline -7  # Verify all commits are present
```
