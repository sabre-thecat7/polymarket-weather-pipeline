# Model Refactor Plan — Modular Prediction Architecture

> Status: REQUIRED — Phases 1-4 are prerequisites for Wave 7 Strategy G live routing
> Created: 2026-03-20
> Updated: 2026-03-22 — XGBoost not yet in V2 ModelServer (blocker). 6 resolved XGB dates confirmed.

---

## Problem

Current model architecture has tight coupling:

1. **XGBoost is a single global model** — trained on all 25 cities with `city_id` encoding.
   US (23% hit) and INTL (93% hit) have fundamentally different characteristics but share one model.
2. **Adding a city breaks XGBoost** — changes alphabetical encoding indices, requires full retrain.
3. **OLS and XGB have different interfaces** — `BayesianTempModel` and `XGBoostTempModel` are
   separate classes with similar but not identical APIs. No shared interface.
4. **Strategy G routing is hardcoded** — "OLS for US, XGB for INTL" is a decision baked into
   signal generation, not a configurable routing layer.
5. **Region is implicit** — determined by `temperature_unit` in config, not an explicit attribute.
   "Domestic vs international" has no first-class representation.

---

## Target Architecture

```
Config (explicit region + model assignment)
│
├─ Region: US
│   ├─ Cities: NYC, Chicago, Dallas, Miami, Atlanta, Seattle + future US
│   ├─ Primary Model: OLS (BayesianTempModel)
│   ├─ Shadow Model: XGBoost-US (separate from INTL)
│   ├─ Unit: °F
│   ├─ Bucket width: 2°F
│   └─ Extra NWP: HRRR, NBM, GraphCast
│
├─ Region: INTL
│   ├─ Cities: all others
│   ├─ Primary Model: XGBoost-INTL
│   ├─ Shadow Model: OLS
│   ├─ Unit: °C
│   ├─ Bucket width: 1°C
│   └─ Extra NWP: none (global models only)
│
└─ Region: (future — e.g., ASIA, EUROPE, LATAM for finer splits)
```

---

## Phase 1: Explicit Region Config (no model changes)

Decouple "domestic vs international" from `temperature_unit`. Make region a first-class config attribute.

**Changes to `config.py`:**

```python
# Region definitions
REGIONS = {
    "US": {
        "unit": "fahrenheit",
        "bucket_width": 2,  # °F
        "extra_nwp": ["ncep_hrrr_conus", "ncep_nbm_conus", "gfs_graphcast025"],
        "primary_model": "ols",
        "shadow_model": "xgb",
    },
    "INTL": {
        "unit": "celsius",
        "bucket_width": 1,  # °C
        "extra_nwp": [],
        "primary_model": "xgb",
        "shadow_model": "ols",
    },
}

# Each city gets an explicit region
CITIES = {
    "NYC": {
        "region": "US",
        ...
    },
    "Tokyo": {
        "region": "INTL",
        ...
    },
}
```

**Helper functions:**

```python
def get_region(city: str) -> str:
    return CITIES[city]["region"]

def get_region_config(city: str) -> dict:
    return REGIONS[get_region(city)]

def is_us_city(city: str) -> bool:
    return get_region(city) == "US"

# Replace everywhere:
#   is_celsius_city(city)  →  get_region(city) == "INTL"
#   city in US_CITIES      →  is_us_city(city)
```

**Impact**: Config-only change. No model code modified. All existing code that checks
`temperature_unit == "celsius"` gets replaced with explicit region checks.

---

## Phase 2: PredictionModel Interface

Create a shared interface that both OLS and XGB implement.

```python
@dataclass
class PredictionResult:
    """Standardized output from any prediction model."""
    mean: float                    # predicted temperature (native units)
    std: float                     # prediction uncertainty
    bucket_probs: dict[str, float] # {bucket_label: probability}
    model_name: str                # which model produced this
    metadata: dict                 # model-specific extras (weights, quantiles, etc.)


class PredictionModel(ABC):
    """Base interface for all prediction models."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Model identifier (e.g., 'ols', 'xgb_us', 'xgb_intl')."""

    @abstractmethod
    def fit(self, cities: list[str] = None, as_of_date: str = None) -> None:
        """Train the model. Optional city filter and walk-forward date."""

    @abstractmethod
    def predict(
        self, city: str, target_date: str, lead_hours: int, forecasts: dict
    ) -> PredictionResult:
        """Generate prediction for one city/date/lead."""

    @abstractmethod
    def save_state(self) -> None:
        """Persist trained state to DB/Redis."""

    @abstractmethod
    def load_state(self) -> bool:
        """Load trained state from DB/Redis. Returns True if successful."""
```

**Wrap existing models** (don't rewrite):

```python
class OLSModel(PredictionModel):
    """Wraps BayesianTempModel with the PredictionModel interface."""

    def __init__(self):
        self._models = {}  # {city: BayesianTempModel}

    def fit(self, cities=None, as_of_date=None):
        for city in (cities or config.CITIES):
            m = BayesianTempModel(city=city, use_wu=True)
            m.fit(as_of_date=as_of_date)
            self._models[city] = m

    def predict(self, city, target_date, lead_hours, forecasts):
        result = self._models[city].predict(...)
        return PredictionResult(
            mean=result["posterior_mean"],
            std=result["posterior_std"],
            bucket_probs=result["bucket_probs"],
            model_name="ols",
            metadata={"weights": result["effective_weights"]},
        )
```

**Impact**: New interface wraps existing code. `BayesianTempModel` and `XGBoostTempModel`
are unchanged internally. The interface is the new contract for the OMS and signal engine.

---

## Phase 3: Split XGBoost by Region

The core change. Replace one global XGB with region-specific models.

```python
class XGBoostRegionalModel(PredictionModel):
    """XGBoost with per-region training."""

    def __init__(self, region: str):
        self.region = region
        self._model = XGBoostTempModel()  # existing class
        self._cities = [c for c, cfg in config.CITIES.items()
                       if cfg["region"] == region]

    @property
    def name(self):
        return f"xgb_{self.region.lower()}"

    def fit(self, cities=None, as_of_date=None):
        train_cities = cities or self._cities
        # Train ONLY on this region's cities
        self._model.fit(
            city_filter=train_cities,
            as_of_date=as_of_date,
        )

    def predict(self, city, target_date, lead_hours, forecasts):
        if city not in self._cities:
            raise ValueError(f"{city} not in region {self.region}")
        result = self._model.predict(city, target_date, lead_hours, forecasts)
        return PredictionResult(...)
```

**Changes to `XGBoostTempModel.fit()`:**

```python
def fit(self, as_of_date=None, city_filter=None):
    """Train on filtered cities only."""
    raw_data = self._load_all_training_data(
        as_of_date=as_of_date,
        cities=city_filter,  # NEW: only load these cities
    )
    # No city_id encoding needed for single-region models
    # (or use simpler encoding within region)
```

**Benefits of the split:**
- US XGB: 6 cities, ~2,000 samples, HRRR/NBM/GraphCast features available
- INTL XGB: 19 cities, ~6,000 samples, °C native, no US-specific models
- Adding a new INTL city: joins INTL training pool, no US model impact
- Adding a new US city: joins US training pool, no INTL model impact
- Each can have tuned hyperparameters independently

---

## Phase 4: Model Router

The OMS and signal engine talk to a router, not individual models.

```python
class ModelRouter:
    """Routes prediction requests to the correct model based on config."""

    def __init__(self):
        self.models: dict[str, PredictionModel] = {}
        # e.g., {"ols": OLSModel(), "xgb_us": XGBoostRegionalModel("US"),
        #        "xgb_intl": XGBoostRegionalModel("INTL")}

    def register(self, model: PredictionModel):
        self.models[model.name] = model

    def predict(self, city: str, target_date: str, lead_hours: int,
                forecasts: dict) -> PredictionResult:
        """Route to the primary model for this city's region."""
        region_cfg = get_region_config(city)
        model_name = region_cfg["primary_model"]

        # Map generic name to specific model
        if model_name == "xgb":
            model_name = f"xgb_{get_region(city).lower()}"

        model = self.models[model_name]
        return model.predict(city, target_date, lead_hours, forecasts)

    def predict_shadow(self, city, target_date, lead_hours, forecasts):
        """Run the shadow model for comparison logging."""
        region_cfg = get_region_config(city)
        shadow_name = region_cfg["shadow_model"]
        if shadow_name == "xgb":
            shadow_name = f"xgb_{get_region(city).lower()}"
        return self.models[shadow_name].predict(city, target_date, lead_hours, forecasts)

    def fit_all(self, as_of_date=None):
        """Retrain all registered models."""
        for model in self.models.values():
            model.fit(as_of_date=as_of_date)
```

**V2 integration:**

```python
# In v2/main.py startup:
router = ModelRouter()
router.register(OLSModel())
router.register(XGBoostRegionalModel("US"))
router.register(XGBoostRegionalModel("INTL"))

# Signal engine uses router:
result = router.predict(city, target_date, lead_hours, forecasts)
shadow = router.predict_shadow(city, target_date, lead_hours, forecasts)
```

---

## Phase 5: Per-City Models (future, when data is sufficient)

When a city accumulates enough training data (e.g., 200+ samples), it can get its own model.

```python
class XGBoostCityModel(PredictionModel):
    """Per-city XGBoost. Falls back to regional model if insufficient data."""

    def __init__(self, city: str, min_samples: int = 200):
        self.city = city
        self.min_samples = min_samples
        self._city_model = None
        self._fallback = None  # regional model

    def fit(self, ...):
        data = self._load_training_data(city=self.city)
        if len(data) >= self.min_samples:
            self._city_model = self._train(data)
        else:
            self._city_model = None  # use fallback

    def predict(self, city, ...):
        if self._city_model:
            return self._city_model.predict(...)
        return self._fallback.predict(city, ...)
```

Not needed now — 60-95 samples per city is too few. Enable when cities have 200+ samples (~6 months of data).

---

## Implementation Order

```
Phase 1: Explicit region config          ← Config change only, low risk
  ↓
Phase 2: PredictionModel interface       ← Wrapper, no internal model changes
  ↓
Phase 3: Split XGBoost by region         ← Core change: 1 model → 2 models
  ↓
Phase 4: ModelRouter                     ← Wire into V2 signal engine + OMS
  ↓
Phase 5: Per-city models (future)        ← When data is sufficient
```

**When to execute:**
- **Pre-#30 (now)**: Simple wiring — load global XGB in ModelServer, if/else on region.
  No ABC interface yet. Gets Strategy G running immediately.
- **Phase 1-2**: When adding a 3rd model or during Wave 8 refactor. Building an abstraction
  for 2 models is premature — wait until we have 3+.
- **Phase 3-4**: When data supports regional split (see timeline below).
- **Phase 5**: When per-city data reaches 200+ samples.

---

## XGB Decomposition Timeline (data-driven, updated 2026-03-22)

### Current State

OLS is **already per-city** — each city has its own regression with its own coefficients.
No decomposition needed or possible. OLS is at maximum granularity.

XGBoost is **one global model** trained on all 25 cities (2,307 samples) with `city_id`
as a feature. This mixes °F/°C, 2°F/1°C buckets, and different NWP availability (HRRR/NBM
are US-only). Decomposition improves signal quality by removing cross-region noise.

### Data Accumulation (as of 2026-03-22)

```
Region   Cities   Samples   Rate       Status
US       6        585       ~6/day     Thin for standalone XGB
INTL     19       1,722     ~19/day    Ready for regional split
Total    25       2,307     ~25/day    Global model (current)
```

Per-city: 21 original cities at ~98 samples each. 4 newer cities (Madrid, Milan, Taipei,
Warsaw) at ~63 samples (started Jan 18). Rate: 1 sample/day/city (1 WU daily observation).

### Decision Gates

```
Milestone                       Target Date     Samples         Decision Gate
─────────────────────────────────────────────────────────────────────────────────
NOW: Global XGB + region route  2026-03-22      2,307 total     Ship Strategy G
                                                                 ↓
Regional split (XGB-INTL)       ~2026-04-27     INTL ≥1,722     Compare global vs regional
                                                US ≥800          on 10+ resolved XGB dates.
                                                                 Split if INTL MAE improves >5%.
                                                                 ↓
Per-city (early adopters)       ~2026-06-30     21 cities ≥200  Start with highest-volume cities.
                                                                 Evaluate per-city vs regional MAE.
                                                                 Fallback to regional if overfitting.
                                                                 ↓
Per-city (all cities)           ~2026-08-06     25 cities ≥200  Warsaw/Taipei/Milan/Madrid catch up.
                                                                 Full per-city coverage possible.
                                                                 ↓
Per-city robust                 ~2026-11-14     25 cities ≥300  Full seasonal cycle (summer+winter).
                                                                 Model sees all weather regimes.
```

### Why These Thresholds

- **800 regional**: XGBoost with 34 features needs ~20x features in training data for
  stable quantile regression. 800 / 34 ≈ 24x — sufficient.
- **200 per-city**: Minimum for per-city XGB with city-specific feature interactions.
  Below 200, the model overfits to the training window's weather regime.
- **300 per-city**: Covers one full seasonal cycle (Dec-Nov). The model sees both
  winter (tight forecast consensus) and summer (wide spread, convective uncertainty).
  Without summer data, the model is calibrated only for the current season.

### Architecture Supports All Levels

The ModelRouter pattern handles every decomposition level as a config change:

```python
# Today: global model, route by region
router.register("xgb", XGBoostModel())          # all 25 cities

# April: regional split
router.register("xgb_us", XGBoostRegionalModel("US"))
router.register("xgb_intl", XGBoostRegionalModel("INTL"))

# August: per-city (progressive rollout)
router.register("xgb_nyc", XGBoostCityModel("NYC"))    # N=200, ready
router.register("xgb_tokyo", XGBoostCityModel("Tokyo")) # N=200, ready
# Warsaw still at 160 → falls back to XGBoostRegionalModel("INTL")
```

No code changes between levels — just config + model registration. Per-city models
automatically fall back to regional when insufficient data (Phase 5 design above).

---

## Migration Notes

- `is_celsius_city()` → `get_region(city) == "INTL"` (or keep as alias)
- `config.NWP_MODELS` per-city → derived from region config + city overrides
- XGB `city_encoding` → removed for regional models (not needed within a region, or use simple int index)
- XGB `xgb_calibration_state` table → add `region` column, one row per region instead of one global row
- Backtester `--model xgboost` → `--model xgb_us` or `--model xgb_intl`
- Shadow logging → regional: `xgb_us_signal_log`, `xgb_intl_signal_log` (or keep one table with `model` column)
- Model trainer in V2 → trains each registered model independently on its schedule

---

## Config Example (final state)

```python
REGIONS = {
    "US": {
        "unit": "fahrenheit",
        "bucket_width_degrees": 2,
        "primary_model": "ols",
        "shadow_model": "xgb",
        "extra_nwp": ["ncep_hrrr_conus", "ncep_nbm_conus", "gfs_graphcast025"],
        "min_edge": 0.03,
        "max_price_ols": 0.50,     # kill OLS expensive for US
    },
    "INTL": {
        "unit": "celsius",
        "bucket_width_degrees": 1,
        "primary_model": "xgb",
        "shadow_model": "ols",
        "extra_nwp": [],
        "min_edge": 0.03,
        "max_price_ols": 1.0,      # OLS expensive OK for INTL (shadow only)
    },
}
```

Adding a new region (e.g., splitting INTL into EUROPE/ASIA):
1. Add region to `REGIONS` config
2. Update city configs with new region name
3. Register a new `XGBoostRegionalModel("EUROPE")` in the router
4. No code changes — just config + registration
