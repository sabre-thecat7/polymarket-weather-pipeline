"""V2 event-driven signal engine (#24).

Subscribes to Redis Stream events (forecast updates, market price changes).
On each trigger, recomputes signals using the in-memory ModelServer and
current market prices from Redis. Logs signals to v2_signals table for
Phase 1 validation (comparison against V1 dry-run orders).

Does NOT execute orders in Phase 1 — signal logging only.

Noise filters (P1-P6):
  P1: Resolved market filter — skip buckets priced <=2c or >=98c
  P2: Signal dedup — one emission per (city, date, bucket, side) until
      market price moves >5% from last emission
  P3: Consensus filter — block NO when mkt_prob > 0.80
  P4: Min size/shares gate — skip sub-minimum signals
  P5: Portfolio budget — 80% bankroll cap, per-city allocation
  P6: Max signals per city-date — 8 (matching V1)
"""

import asyncio
import json
import logging
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from redis.exceptions import RedisError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn
from models.signals import (
    HARD_REJECT_EDGE,
    MAX_EDGE,
    MAX_EDGE_YES,
    MAX_PORTFOLIO_EXPOSURE,
    TIER_SIDE_POLICY,
    _get_city_tier,
    _is_international,
    _short_label,
    kelly_fraction,
    parse_bucket_boundaries,
    tier_cap,
)
from v2 import config as v2cfg
from v2.observation_sources import normalize_observation_source
from wallet_analytics.patterns import format_pattern_reasons
from wallet_analytics.strategy_layer import (
    CandidateKey,
    WalletStrategyStore,
    unavailable_decision,
    wallet_pattern_store_status,
)

log = logging.getLogger(__name__)

# Minimum edge thresholds by lead.
MIN_EDGE = {0: 0.05, 24: 0.08, 48: 0.05}
# International D-0 raised: 26% win rate, -$3,597. No edge at D-0 for 1°C buckets.
INTL_MIN_EDGE = {0: 0.12, 24: 0.08, 48: 0.05}

# Intraday narrowing: minimum edge to emit a narrowed signal
_INTRADAY_MIN_EDGE = 0.01

# Debounce: don't re-run signals for same city+date within this window
_DEBOUNCE_SECONDS = 300  # 5 min (was 30s — too noisy)
_HRRR_DEBOUNCE_SECONDS = 30  # 30s for priority HRRR events (#68)

# ── Noise filter thresholds ──────────────────────────────────────────
# P1: Market prices at these levels indicate resolved/illiquid markets
_RESOLVED_MKT_FLOOR = 0.02  # Skip YES when mkt <= 2c (no liquidity)
_RESOLVED_MKT_CEIL = 0.98  # Skip NO when mkt >= 98c (no liquidity)
# P3: NO consensus — don't bet NO when market strongly prices YES
_CONSENSUS_THRESHOLD = 0.80
# P4: Minimum order thresholds (Polymarket minimums)
_MIN_SIZE_USD = 1.0
_MIN_SHARES = 5
# P5: Per-signal budget cap percentages by tier (match V1)
_PER_SIGNAL_PCT = {"T1": 0.25, "T2": 0.30, "T3": 0.35, "T4": 0.50}
# P6: Max signals per city-date (match V1)
_MAX_SIGNALS_PER_CITY_DATE = 8
# P7: Extreme model certainty — when model posterior is 0 or 1 the "edge"
#     is phantom (model agrees with outcome, market is just slow to update).
#     Only trust model probs in the uncertain range.
_MODEL_PROB_FLOOR = 0.01  # Skip NO signals when our_prob < 1%
_MODEL_PROB_CEIL = 0.99  # Skip YES signals when our_prob > 99%
_REST_BBO_FALLBACK_TIMEOUT_S = 1.5  # keep fallback tight in the live path


def _d2_live_dispatch_enabled(city: str, lead_hours: int) -> bool:
    return (
        v2cfg.is_d2_no_live_lead_hours(lead_hours)
        and bool(v2cfg.V2_D2_LIVE_ENABLED)
        and city in v2cfg.V2_D2_NO_LIVE_CITIES
    )


def _lead_bucket_for_thresholds(lead_hours: int) -> int:
    """Map rolling lead hours to the configured D0/D1/D2 threshold bucket."""
    lead = int(lead_hours or 0)
    if lead < 12:
        return 0
    if lead <= 24:
        return 24
    if lead <= 48:
        return 48
    return lead


# ── Pillar 3: Sizing overlay (calibration confidence + XGB + drawdown) ──


def _sizing_multiplier(
    city: str,
    lead_hours: int,
    signal_source: str,
    side: str,
    xgb_bucket_prob: float | None,
    model_server=None,
    *,
    ignore_drawdown_throttle: bool = False,
) -> float:
    """Compute composite sizing multiplier from calibration quality, XGB overlay,
    and drawdown throttle. Returns a multiplier in (0, 1.1].

        Components:
            - Calibration confidence: isotonic sample count → 1.0/0.75/0.50
            - XGB overlay (NO only): <5% → 1.1x, 5-10% → 0.85x, else 1.0x
            - Drawdown throttle: 5%→0.8x, 10%→0.5x, 15%→0.25x
    """
    mult = 1.0

    # Calibration confidence from isotonic sample count
    if model_server is not None:
        try:
            n_iso = model_server.isotonic_sample_count(city, lead_hours, signal_source)
            if n_iso >= 50:
                mult *= 1.0
            elif n_iso >= 30:
                mult *= 0.75
            else:
                mult *= 0.50
        except Exception:
            mult *= 0.75  # Unknown calibration → conservative

        # H20: sigma stays in probability generation, not in position sizing.

    # XGB overlay — NO only, narrow and data-driven
    if side == "NO" and xgb_bucket_prob is not None:
        if xgb_bucket_prob < 0.05:
            mult *= 1.1  # Strong agreement — mild size-up
        elif xgb_bucket_prob < 0.10:
            mult *= 0.85  # Amber zone — modest haircut
        # >10%: baseline (non-monotonic, don't over-engineer)

    # Drawdown throttle
    if not ignore_drawdown_throttle:
        try:
            from v2.bankroll import drawdown_multiplier

            mult *= drawdown_multiplier()
        except Exception:
            pass

    return max(0.1, min(1.1, mult))


def _panel_snapshot_stats(city: str, forecasts_f: dict[str, float]) -> tuple[float | None, int]:
    """Return panel mean and model count for a city forecast snapshot."""
    city_models = config.CITIES.get(city, {}).get("nwp_models", [])
    values = [forecasts_f[m] for m in city_models if m in forecasts_f]
    if not values:
        values = list(forecasts_f.values())
    if not values:
        return None, 0
    return (sum(values) / len(values)), len(values)


# Schema for v2_signals table
_CREATE_V2_SIGNALS = """
CREATE TABLE IF NOT EXISTS v2_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    lead_hours INTEGER NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,
    our_prob REAL,
    mkt_prob REAL,
    edge REAL,
    kelly REAL,
    size_usd REAL,
    posterior_mean REAL,
    likelihood_mean REAL,
    panel_mean REAL,
    panel_gap REAL,
    xgb_confirmed INTEGER,
    xgb_disagree INTEGER,
    negative_weight_count INTEGER,
    posterior_std REAL,
    trigger_event TEXT,
    local_hour INTEGER,
    hours_to_peak REAL,
    local_lead INTEGER,
    signal_source TEXT DEFAULT 'ols',
    variant TEXT,
    conformal_width REAL,
    cqr_adjustment REAL,
    base_posterior_std REAL,
    xgb_q10 REAL,
    xgb_q50 REAL,
    xgb_q90 REAL,
    model_version_id TEXT,
    calibration_version_id TEXT,
    lineage_lookup_status TEXT,
    observed_running_max REAL,
    observed_max_source TEXT,
    observed_max_age_min REAL,
    observed_market_local_date TEXT,
    wallet_pattern_label TEXT,
    wallet_pattern_reasons TEXT,
    wallet_pattern_sample_count INTEGER,
    wallet_pattern_pf REAL
)
"""

_CREATE_V2_SIGNAL_BLOCKS = """
CREATE TABLE IF NOT EXISTS v2_signal_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    lead_hours INTEGER,
    bucket TEXT,
    side TEXT,
    reason TEXT NOT NULL,
    trigger_event TEXT,
    local_hour INTEGER,
    signal_source TEXT,
    variant TEXT,
    mkt_prob REAL,
    our_prob REAL,
    panel_mean REAL,
    likelihood_mean REAL,
    posterior_mean REAL,
    panel_gap REAL,
    xgb_prob REAL
)
"""

# Migration: add columns to existing table (safe to run multiple times)
_MIGRATE_V2_SIGNALS = [
    "ALTER TABLE v2_signals ADD COLUMN local_hour INTEGER",
    "ALTER TABLE v2_signals ADD COLUMN hours_to_peak REAL",
    "ALTER TABLE v2_signals ADD COLUMN local_lead INTEGER",
    "ALTER TABLE v2_signals ADD COLUMN signal_source TEXT DEFAULT 'ols'",
    "ALTER TABLE v2_signals ADD COLUMN variant TEXT",
    "ALTER TABLE v2_signals ADD COLUMN conformal_width REAL",
    "ALTER TABLE v2_signals ADD COLUMN cqr_adjustment REAL",
    "ALTER TABLE v2_signals ADD COLUMN base_posterior_std REAL",
    "ALTER TABLE v2_signals ADD COLUMN xgb_q10 REAL",
    "ALTER TABLE v2_signals ADD COLUMN xgb_q50 REAL",
    "ALTER TABLE v2_signals ADD COLUMN xgb_q90 REAL",
    "ALTER TABLE v2_signals ADD COLUMN sigma_multiplier REAL DEFAULT 1.0",
    "ALTER TABLE v2_signals ADD COLUMN likelihood_mean REAL",
    "ALTER TABLE v2_signals ADD COLUMN panel_mean REAL",
    "ALTER TABLE v2_signals ADD COLUMN panel_gap REAL",
    "ALTER TABLE v2_signals ADD COLUMN xgb_confirmed INTEGER",
    "ALTER TABLE v2_signals ADD COLUMN xgb_disagree INTEGER",
    "ALTER TABLE v2_signals ADD COLUMN negative_weight_count INTEGER",
    "ALTER TABLE v2_signals ADD COLUMN model_version_id TEXT",
    "ALTER TABLE v2_signals ADD COLUMN calibration_version_id TEXT",
    "ALTER TABLE v2_signals ADD COLUMN lineage_lookup_status TEXT",
    "ALTER TABLE v2_signals ADD COLUMN observed_running_max REAL",
    "ALTER TABLE v2_signals ADD COLUMN observed_max_source TEXT",
    "ALTER TABLE v2_signals ADD COLUMN observed_max_age_min REAL",
    "ALTER TABLE v2_signals ADD COLUMN observed_market_local_date TEXT",
    "ALTER TABLE v2_signals ADD COLUMN wallet_pattern_label TEXT",
    "ALTER TABLE v2_signals ADD COLUMN wallet_pattern_reasons TEXT",
    "ALTER TABLE v2_signals ADD COLUMN wallet_pattern_sample_count INTEGER",
    "ALTER TABLE v2_signals ADD COLUMN wallet_pattern_pf REAL",
]

# Peak hour for hours_to_peak computation (match V1: config.DEFAULT_PEAK_HOUR_LOCAL)
_DEFAULT_PEAK_HOUR = 15


class SignalEngine:
    """Event-driven signal generator using ModelServer + Redis state."""

    def __init__(self, model_server, redis, bus=None, oms=None, dry_oms=None):
        self.model_server = model_server
        self.oms = oms  # OMS for signal-to-order pipeline (None = signal logging only)
        self.dry_oms = dry_oms  # Parallel dry OMS for shadow simulation alongside live
        self.redis = redis
        self.bus = bus
        self._last_run: dict[str, float] = {}  # "city:date" → timestamp
        # P2: Signal dedup — "city:date:bucket:side" → mkt_prob at emission
        self._emitted: dict[str, float] = {}
        # P5: Portfolio budget tracking (reset daily)
        self._budget_deployed: float = 0.0
        self._budget_by_city: dict[str, float] = {}  # "city:date" → deployed
        self._budget_date: str = ""  # date when budget was last reset
        # Observability: per-cycle metrics (reset on each event)
        self._cycle_metrics: dict[str, int] = {}
        # Story 17: city/date/bucket/side combinations blocked by morning carried re-eval.
        self._morning_reval_blocks: dict[str, dict[str, str]] = {}
        self._reset_cycle_metrics()
        self._ensure_table()

    @staticmethod
    def _bbo_has_book(bid: float, ask: float) -> bool:
        return bid > 0.0 or 0.0 < ask < 1.0

    @staticmethod
    def _parse_price_levels(levels: list[dict]) -> dict[float, float]:
        parsed: dict[float, float] = {}
        for level in levels or []:
            try:
                price = float(level.get("price"))
                size = float(level.get("size"))
            except (AttributeError, TypeError, ValueError):
                continue
            if price > 0 and size > 0:
                parsed[price] = size
        return parsed

    @staticmethod
    def _depth_from_levels(
        bids: dict[float, float],
        asks: dict[float, float],
        best_bid: float,
        best_ask: float,
        *,
        n_ticks: int = 5,
    ) -> dict[str, str]:
        tick = 0.01
        depth_at_ask = asks.get(best_ask, 0.0) * best_ask if best_ask > 0 else 0.0
        depth_at_bid = bids.get(best_bid, 0.0) * best_bid if best_bid > 0 else 0.0
        ask_upper = best_ask + n_ticks * tick if best_ask > 0 else 0.0
        bid_lower = best_bid - n_ticks * tick if best_bid > 0 else 0.0
        total_ask = (
            sum(size * price for price, size in asks.items() if best_ask <= price <= ask_upper)
            if best_ask > 0
            else 0.0
        )
        total_bid = (
            sum(size * price for price, size in bids.items() if bid_lower <= price <= best_bid)
            if best_bid > 0
            else 0.0
        )
        return {
            "depth_at_ask": str(round(depth_at_ask, 2)),
            "depth_at_bid": str(round(depth_at_bid, 2)),
            "total_ask_5tick": str(round(total_ask, 2)),
            "total_bid_5tick": str(round(total_bid, 2)),
            "ask_levels": str(len(asks)),
            "bid_levels": str(len(bids)),
        }

    async def _fetch_rest_bbo(self, token_id: str) -> tuple[float, float] | None:
        """Fetch a fresh CLOB BBO for live dispatch when Redis has no book."""
        if not token_id:
            return None

        try:
            async with httpx.AsyncClient(timeout=_REST_BBO_FALLBACK_TIMEOUT_S) as client:
                resp = await client.get(
                    f"{v2cfg.CLOB_REST_URL}/book",
                    params={"token_id": token_id},
                )
            if resp.status_code != 200:
                if resp.status_code == 429 or resp.status_code >= 500:
                    log.warning(
                        "REST BBO fallback non-200 for token %s status=%s",
                        token_id[:8],
                        resp.status_code,
                    )
                else:
                    log.debug(
                        "REST BBO fallback non-200 for token %s status=%s",
                        token_id[:8],
                        resp.status_code,
                    )
                return None
            data = resp.json()
        except (httpx.HTTPError, TypeError, ValueError):
            log.debug("REST BBO fallback failed for token %s", token_id[:8], exc_info=True)
            return None

        bids = self._parse_price_levels(data.get("bids") or [])
        asks = self._parse_price_levels(data.get("asks") or [])
        best_bid = max(bids, default=0.0)
        best_ask = min(asks, default=0.0)
        if not self._bbo_has_book(best_bid, best_ask):
            return None

        now = datetime.now(timezone.utc).isoformat()
        price_data = {
            "best_bid": str(best_bid),
            "best_ask": str(best_ask),
            "ts": now,
            "source": "rest_fallback",
        }
        if best_bid > 0.0 and best_ask > 0.0:
            price_data["spread"] = str(round(best_ask - best_bid, 4))
            price_data["mid"] = str(round((best_bid + best_ask) / 2, 4))

        try:
            price_key = v2cfg.KEY_PRICES.format(token_id=token_id)
            await self.redis.hset(price_key, mapping=price_data)
            await self.redis.expire(price_key, v2cfg.TTL_PRICES)

            depth = self._depth_from_levels(bids, asks, best_bid, best_ask)
            depth["ts"] = now
            depth_key = v2cfg.KEY_DEPTH.format(token_id=token_id)
            await self.redis.hset(depth_key, mapping=depth)
            await self.redis.expire(depth_key, v2cfg.TTL_DEPTH)
        except (RedisError, TypeError, ValueError):
            log.debug("Redis write failed for REST BBO fallback %s", token_id[:8], exc_info=True)

        log.info(
            "REST BBO fallback refreshed token %s bid=%.3f ask=%.3f",
            token_id[:8],
            best_bid,
            best_ask,
        )
        return best_bid, best_ask

    async def _read_token_bbo(
        self,
        token_id: str | None,
        *,
        allow_rest_fallback: bool = False,
    ) -> tuple[float, float]:
        if not token_id:
            return 0.0, 0.0

        bid, ask = 0.0, 0.0
        price_key = v2cfg.KEY_PRICES.format(token_id=token_id)
        price_data = await self.redis.hgetall(price_key)
        if price_data:
            try:
                bid = float(price_data.get("best_bid", 0) or 0)
                ask = float(price_data.get("best_ask", 0) or 0)
            except (ValueError, TypeError):
                bid, ask = 0.0, 0.0

        if allow_rest_fallback and not self._bbo_has_book(bid, ask):
            rest_bbo = await self._fetch_rest_bbo(token_id)
            if rest_bbo is not None:
                return rest_bbo

        return bid, ask

    def _should_allow_live_bbo_fallback(
        self, city: str, lead_hours: int, side: str, *, target_date: str | None = None
    ) -> bool:
        """Allow REST fallback only for routable live D1/D2 NO candidates."""
        if not self.oms or getattr(self.oms, "mode", None) != "live":
            return False
        local_today = datetime.now(ZoneInfo(config.CITIES[city]["tz"])).date().isoformat()
        if (
            v2cfg.is_d0_xgb_live_lead_hours(lead_hours)
            and city in v2cfg.V2_D0_XGB_LIVE_CITIES
            and target_date == local_today
        ):
            return True
        if str(side or "").upper() != "NO":
            return False
        if v2cfg.is_d1_no_live_lead_hours(lead_hours):
            return city in v2cfg.V2_D1_NO_LIVE_CITIES
        if v2cfg.is_d2_no_live_lead_hours(lead_hours):
            return bool(v2cfg.V2_D2_LIVE_ENABLED) and city in v2cfg.V2_D2_NO_LIVE_CITIES
        return False

    @staticmethod
    def _is_d0_xgb_live_cycle(
        city: str,
        lead_hours: int,
        signal_source: str | None,
        variant: str | None,
        *,
        target_date: str | None = None,
        local_date: str | None = None,
    ) -> bool:
        return (
            target_date is not None
            and local_date is not None
            and target_date == local_date
            and v2cfg.is_d0_xgb_live_lead_hours(lead_hours)
            and str(signal_source or "").lower() == "xgb"
            and str(variant or "") == "xgb_base"
            and city in v2cfg.V2_D0_XGB_LIVE_CITIES
        )

    @classmethod
    def _should_apply_d1_yes_lotto_live_prefilter(
        cls,
        *,
        city: str,
        lead_hours: int,
        signal_source: str | None,
        variant: str | None,
        target_date: str | None = None,
        local_date: str | None = None,
    ) -> bool:
        return not cls._is_d0_xgb_live_cycle(
            city,
            lead_hours,
            signal_source,
            variant,
            target_date=target_date,
            local_date=local_date,
        )

    @staticmethod
    def _decode_redis_value(value):
        return value.decode() if isinstance(value, bytes) else value

    @classmethod
    def _normalize_obs_source(cls, source: str | None) -> str | None:
        return normalize_observation_source(source)

    async def _d0_observation_metadata(
        self,
        city: str,
        target_date: str | None = None,
        obs_data: dict | None = None,
    ) -> dict:
        if obs_data is None:
            obs_key = v2cfg.KEY_OBS.format(city=city)
            obs_data = await self.redis.hgetall(obs_key)
        if not obs_data:
            return {
                "observed_running_max": None,
                "observed_max_source": None,
                "observed_max_age_min": None,
                "observed_market_local_date": None,
            }

        def _get(*keys):
            for key in keys:
                if key in obs_data:
                    return self._decode_redis_value(obs_data[key])
                bkey = key.encode()
                if bkey in obs_data:
                    return self._decode_redis_value(obs_data[bkey])
            return None

        raw_source = _get("observed_max_source")
        latest_time = _get("latest_time", "last_obs_utc")
        recorded_local_date = _get("observed_market_local_date")
        observed_running_max = _get("observed_running_max", "max_so_far")
        try:
            observed_running_max = float(observed_running_max)
        except (TypeError, ValueError):
            observed_running_max = None
        latest_source = self._normalize_obs_source(_get("latest_source"))
        source = self._normalize_obs_source(raw_source)
        if latest_time and (not source or latest_source != source):
            return {
                "observed_running_max": observed_running_max,
                "observed_max_source": None,
                "observed_max_age_min": None,
                "observed_market_local_date": recorded_local_date,
            }

        age_min = None
        obs_dt = None
        if latest_time:
            try:
                obs_dt = datetime.fromisoformat(str(latest_time).replace("Z", "+00:00"))
                if obs_dt.tzinfo is None:
                    if latest_source == "open_meteo_proxy":
                        obs_dt = obs_dt.replace(tzinfo=ZoneInfo(config.CITIES[city]["tz"]))
                    else:
                        obs_dt = obs_dt.replace(tzinfo=timezone.utc)
                age_min = round(
                    (datetime.now(timezone.utc) - obs_dt.astimezone(timezone.utc)).total_seconds()
                    / 60.0,
                    1,
                )
            except (TypeError, ValueError):
                age_min = None
                obs_dt = None
        if target_date and recorded_local_date and str(recorded_local_date) != target_date:
            return {
                "observed_running_max": observed_running_max,
                "observed_max_source": None,
                "observed_max_age_min": age_min,
                "observed_market_local_date": recorded_local_date,
            }
        if target_date and obs_dt is not None:
            local_obs_date = (
                obs_dt.astimezone(ZoneInfo(config.CITIES[city]["tz"])).date().isoformat()
            )
            if local_obs_date != target_date:
                return {
                    "observed_running_max": observed_running_max,
                    "observed_max_source": None,
                    "observed_max_age_min": age_min,
                    "observed_market_local_date": recorded_local_date,
                }
        return {
            "observed_running_max": observed_running_max,
            "observed_max_source": source,
            "observed_max_age_min": age_min,
            "observed_market_local_date": recorded_local_date,
        }

    @staticmethod
    def _live_oms_candidate_key(
        city: str, target_date: str, lead_hours: int, signal: dict
    ) -> tuple[str, str, str, str, int]:
        return (
            city,
            target_date,
            str(signal.get("bucket") or ""),
            str(signal.get("side") or "").upper(),
            int(lead_hours),
        )

    @staticmethod
    def _live_oms_candidate_priority(signal: dict) -> int:
        """Prefer OLS over additive XGB for duplicate live BUY candidates."""
        signal_source = str(signal.get("signal_source") or "").lower()
        if signal_source == "ols":
            return 0
        if signal_source == "xgb":
            return 1
        return 2

    def _dedupe_live_oms_candidates(
        self, city: str, target_date: str, lead_hours: int, signals: list[dict]
    ) -> list[tuple[int, dict]]:
        """Return one live OMS candidate per key, preferring OLS over additive XGB."""
        dispatch_by_key: dict[tuple[str, str, str, str, int], tuple[int, int, dict]] = {}
        for signal_index, signal in enumerate(signals):
            live_key = self._live_oms_candidate_key(city, target_date, lead_hours, signal)
            priority = self._live_oms_candidate_priority(signal)
            existing = dispatch_by_key.get(live_key)
            if existing is not None:
                self._cycle_metrics["live_oms_duplicate_skip"] = (
                    self._cycle_metrics.get("live_oms_duplicate_skip", 0) + 1
                )
                existing_priority, _, existing_signal = existing
                if priority < existing_priority:
                    dispatch_by_key[live_key] = (priority, signal_index, signal)
                    kept_source = signal.get("signal_source", "")
                    skipped_source = existing_signal.get("signal_source", "")
                else:
                    kept_source = existing_signal.get("signal_source", "")
                    skipped_source = signal.get("signal_source", "")
                log.info(
                    "Skipping duplicate live OMS candidate before OMS: %s %s %s %s lead=%s kept_source=%s skipped_source=%s",
                    city,
                    target_date,
                    signal.get("bucket", ""),
                    signal.get("side", ""),
                    lead_hours,
                    kept_source,
                    skipped_source,
                )
                continue
            dispatch_by_key[live_key] = (priority, signal_index, signal)
        return [
            (signal_index, signal)
            for _, signal_index, signal in sorted(
                dispatch_by_key.values(),
                key=lambda item: item[1],
            )
        ]

    def _reset_cycle_metrics(self):
        """Reset per-cycle counters for observability."""
        self._cycle_metrics = {
            "cities_attempted": 0,
            "cities_processed": 0,
            "signals_generated": 0,
            "forecast_miss": 0,
            "market_miss": 0,
            "model_miss": 0,
            "budget_cap": 0,
            "no_edge": 0,
            "hard_reject": 0,
            "yes_edge_cap": 0,
            "prediction_failures": 0,
            "guardrail_divergence_block": 0,
            "guardrail_xgb_disagree_block": 0,
            "edge_15pct_block": 0,
            "live_oms_duplicate_skip": 0,
            "us_d1_no_shadow": 0,
            "guardrail_fail_open": 0,
            "morning_reval_positions": 0,
            "morning_reval_flagged": 0,
            "morning_reval_blocked_adds": 0,
            "morning_reval_fail_open": 0,
            "panel_gap_hard_block": 0,
            "panel_gap_shadow_warning": 0,
        }

    def _ensure_table(self):
        """Create v2_signals table if it doesn't exist, and migrate new columns."""
        conn = None
        try:
            conn = get_conn("trading")
            conn.execute(_CREATE_V2_SIGNALS)
            conn.execute(_CREATE_V2_SIGNAL_BLOCKS)
            # Migrate: add columns if missing (safe to run on every startup)
            for stmt in _MIGRATE_V2_SIGNALS:
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError:
                    pass  # column already exists
            conn.commit()
        except Exception:
            log.exception("Failed to create/migrate v2_signals table")
        finally:
            if conn:
                conn.close()

    async def run(self, bus):
        """Subscribe to events and generate signals on triggers."""
        hrrr_cities = [
            c for c, cfg in config.CITIES.items() if "ncep_hrrr_conus" in cfg.get("nwp_models", [])
        ]
        streams = (
            [v2cfg.STREAM_FORECAST.format(city=city) for city in config.CITIES]
            + [v2cfg.STREAM_STATION.format(city=city) for city in config.CITIES]
            + [v2cfg.STREAM_HRRR.format(city=city) for city in hrrr_cities]
        )

        log.info("Signal engine subscribing to %d streams", len(streams))
        await bus.subscribe(
            streams,
            group="signal_engine",
            consumer="se_1",
            handler=self._on_event,
        )

    async def _on_event(self, stream: str, msg_id: str, data: dict):
        """Handle an incoming event — trigger signal generation."""
        self._reset_cycle_metrics()
        event_type = data.get("type", "")
        city = data.get("city", "")

        if not city or city not in config.CITIES:
            return

        # Determine target dates (today, tomorrow, D+2 in city's local time).
        # D-2 can route live for the approved NO top-10 sleeve; other D-2 rows stay shadow.
        tz = ZoneInfo(config.CITIES[city]["tz"])
        now_local = datetime.now(tz)
        target_dates = [
            now_local.date().isoformat(),
            (now_local.date() + timedelta(days=1)).isoformat(),
            (now_local.date() + timedelta(days=2)).isoformat(),
        ]

        now_ts = datetime.now(timezone.utc).timestamp()

        # Prune stale debounce entries (older than 48h)
        if len(self._last_run) > 100:
            stale = [k for k, ts in self._last_run.items() if now_ts - ts > 172800]
            for k in stale:
                del self._last_run[k]

        # Prune stale dedup entries (keep only today/tomorrow signals)
        if len(self._emitted) > 500:
            tz_local = ZoneInfo(config.CITIES[city]["tz"])
            today_local = datetime.now(tz_local).date().isoformat()
            tmrw_local = (datetime.now(tz_local).date() + timedelta(days=1)).isoformat()
            d2_local = (datetime.now(tz_local).date() + timedelta(days=2)).isoformat()
            self._emitted = {
                k: v
                for k, v in self._emitted.items()
                if today_local in k or tmrw_local in k or d2_local in k
            }

        # Station events trigger intraday narrowing for today (D-0)
        is_station_event = "station" in stream
        if is_station_event:
            today_str = now_local.date().isoformat()
            try:
                await self._generate_intraday_signals(city, today_str)
            except Exception:
                log.exception("Intraday signal generation failed: %s %s", city, today_str)

        # HRRR events: priority handling with shorter debounce (#68)
        is_hrrr_event = "hrrr" in stream
        if is_hrrr_event:
            today_str = data.get("market_date", now_local.date().isoformat())
            hrrr_debounce_key = f"hrrr:{city}:{today_str}"
            if hrrr_debounce_key not in self._last_run or (
                now_ts - self._last_run[hrrr_debounce_key] >= _HRRR_DEBOUNCE_SECONDS
            ):
                self._last_run[hrrr_debounce_key] = now_ts
                delta_f = data.get("delta_f", "?")
                log.info(
                    "HRRR priority signal: %s %s delta=%sF — re-evaluating all buckets",
                    city,
                    today_str,
                    delta_f,
                )
                try:
                    await self._generate_signals(city, today_str, "hrrr_update")
                except Exception:
                    log.exception("HRRR signal generation failed: %s %s", city, today_str)
                # Also update regular debounce so the for-loop below skips today
                self._last_run[f"{city}:{today_str}"] = now_ts
                try:
                    await self._re_evaluate_positions_hrrr(city, today_str, data)
                except Exception:
                    log.exception("HRRR position re-evaluation failed: %s %s", city, today_str)
            else:
                log.debug(
                    "HRRR debounced: %s %s (%.0fs since last)",
                    city,
                    today_str,
                    now_ts - self._last_run.get(hrrr_debounce_key, 0),
                )

        # Story 17: forecast-driven carried-position re-evaluation (separate from running max)
        is_forecast_event = "forecast" in stream
        if is_forecast_event:
            today_str = now_local.date().isoformat()
            try:
                await self._re_evaluate_carried_intl_positions_morning(
                    city,
                    today_str,
                    now_local,
                    now_ts,
                )
            except Exception:
                log.exception("Morning re-evaluation failed: %s %s", city, today_str)

        for target_date in target_dates:
            debounce_key = f"{city}:{target_date}"

            if debounce_key in self._last_run:
                elapsed = now_ts - self._last_run[debounce_key]
                if elapsed < _DEBOUNCE_SECONDS:
                    continue

            self._last_run[debounce_key] = now_ts

            try:
                await self._generate_signals(city, target_date, event_type)
            except Exception:
                log.exception("Signal generation failed: %s %s", city, target_date)

        # Per-cycle summary log — distinguishes "no edge" from "system broken"
        m = self._cycle_metrics
        if m["cities_attempted"] > 0:
            # Only WARNING for real problems (forecast/model miss), not market miss
            # (D+2 markets often don't exist yet — expected, not a problem)
            real_misses = m["forecast_miss"] + m["model_miss"]
            level = logging.WARNING if real_misses > 0 else logging.DEBUG
            log.log(
                level,
                "Signal cycle: city=%s trigger=%s cities=%d/%d signals=%d "
                "forecast_miss=%d market_miss=%d model_miss=%d budget_cap=%d no_edge=%d "
                "guard_div_block=%d guard_xgb_block=%d edge15_block=%d us_d1_no_shadow=%d guard_fail_open=%d "
                "morning_pos=%d morning_flagged=%d morning_block_add=%d morning_fail_open=%d",
                city,
                event_type,
                m["cities_processed"],
                m["cities_attempted"],
                m["signals_generated"],
                m["forecast_miss"],
                m["market_miss"],
                m["model_miss"],
                m["budget_cap"],
                m["no_edge"],
                m["guardrail_divergence_block"],
                m["guardrail_xgb_disagree_block"],
                m["edge_15pct_block"],
                m["us_d1_no_shadow"],
                m["guardrail_fail_open"],
                m["morning_reval_positions"],
                m["morning_reval_flagged"],
                m["morning_reval_blocked_adds"],
                m["morning_reval_fail_open"],
            )

    @staticmethod
    def _morning_block_key(city: str, target_date: str, bucket: str, side: str) -> str:
        return f"{city}:{target_date}:{bucket}:{side}"

    @staticmethod
    def _decode_redis_scalar(raw):
        if isinstance(raw, bytes):
            return raw.decode()
        return raw

    @staticmethod
    def _parse_iso_ts(raw) -> datetime | None:
        if raw is None:
            return None
        value = raw
        if isinstance(value, bytes):
            value = value.decode()
        if not isinstance(value, str):
            value = str(value)
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return None

    def _clear_morning_reval_blocks_for(self, city: str, target_date: str) -> None:
        prefix = f"{city}:{target_date}:"
        stale = [k for k in self._morning_reval_blocks if k.startswith(prefix)]
        for key in stale:
            self._morning_reval_blocks.pop(key, None)

    async def _attach_wallet_pattern_metadata(
        self,
        *,
        city: str,
        lead_hours: int,
        local_hour: int,
        hours_to_peak: float,
        signal_source: str,
        signals: list[dict],
    ) -> None:
        """Attach signal-time wallet-pattern labels for D0 XGB candidates.

        The wallet layer is advisory by default. Missing or unavailable store
        state must produce an explicit unknown label, not break signal
        generation or silently leave strict-mode inputs blank.
        """
        if not signals or not v2cfg.is_d0_xgb_live_lead_hours(lead_hours):
            return
        if str(signal_source or "").lower() != "xgb" and not any(
            str(s.get("signal_source") or "").lower() == "xgb" for s in signals
        ):
            return

        def _classify_all() -> list[tuple[str, str | None, int, float | None]]:
            conn = None
            try:
                conn = get_conn("trading")
                status = wallet_pattern_store_status(conn)
                store = WalletStrategyStore(conn) if status == "ready" else None
                output: list[tuple[str, str | None, int, float | None]] = []
                for signal in signals:
                    mkt_prob = signal.get("mkt_prob")
                    try:
                        mkt_prob_float = float(mkt_prob)
                    except (TypeError, ValueError):
                        mkt_prob_float = None
                    side = str(signal.get("side") or "").upper()
                    entry_price = (
                        mkt_prob_float
                        if side == "YES"
                        else (1.0 - mkt_prob_float if mkt_prob_float is not None else None)
                    )
                    candidate = CandidateKey(
                        city=city,
                        side=side,
                        bucket=str(signal.get("bucket") or signal.get("label") or ""),
                        price=entry_price,
                        edge=signal.get("edge"),
                        lead_hours=lead_hours,
                        local_hour=local_hour,
                        hours_to_peak=hours_to_peak,
                        observed_max_source=signal.get("observed_max_source"),
                        observed_max_age_min=signal.get("observed_max_age_min"),
                    )
                    try:
                        decision = (
                            store.classify(candidate) if store else unavailable_decision(candidate)
                        )
                    except sqlite3.Error:
                        decision = unavailable_decision(candidate)
                    output.append(
                        (
                            decision.label,
                            format_pattern_reasons(decision.reasons),
                            decision.sample_count,
                            decision.historical_pf,
                        )
                    )
                return output
            except Exception:
                log.exception("Wallet pattern metadata unavailable for %s D0 XGB", city)
                return [
                    (
                        unavailable_decision(
                            CandidateKey(
                                city=city,
                                side=str(signal.get("side") or "").upper(),
                                bucket=str(signal.get("bucket") or signal.get("label") or ""),
                                price=None,
                                edge=signal.get("edge"),
                                lead_hours=lead_hours,
                                local_hour=local_hour,
                                hours_to_peak=hours_to_peak,
                                observed_max_source=signal.get("observed_max_source"),
                                observed_max_age_min=signal.get("observed_max_age_min"),
                            )
                        ).label,
                        "wallet_pattern_store_unavailable",
                        0,
                        None,
                    )
                    for signal in signals
                ]
            finally:
                if conn is not None:
                    conn.close()

        labels = await asyncio.to_thread(_classify_all)
        for signal, (label, reasons, sample_count, pf) in zip(signals, labels, strict=False):
            signal.setdefault("wallet_pattern_label", label)
            signal.setdefault("wallet_pattern_reasons", reasons)
            signal.setdefault("wallet_pattern_sample_count", sample_count)
            signal.setdefault("wallet_pattern_pf", pf)

    async def _load_carried_intl_positions(
        self,
        city: str,
        target_date: str,
        target_local_date: date,
        tz: ZoneInfo,
    ) -> list[dict]:
        """Load open INTL NO positions carried in from a prior local date.

        Carried eligibility uses order creation time in city-local time. We only
        evaluate OLS positions with a resolvable source signal reference.
        """

        def _read_rows() -> list[sqlite3.Row]:
            conn = None
            try:
                conn = get_conn("trading")
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """SELECT p.id AS position_id,
                              p.bucket AS bucket,
                              p.side AS side,
                              p.created_at AS position_created_at,
                              o.id AS order_id,
                              o.signal_id AS signal_id,
                              o.signal_source AS signal_source,
                              o.created_at AS order_created_at,
                              s.id AS thesis_signal_id
                       FROM v2_positions p
                       JOIN v2_orders o ON o.id = p.order_id
                       LEFT JOIN v2_signals s ON s.id = o.signal_id
                       WHERE p.city = ?
                         AND p.market_date = ?
                         AND p.status = 'open'
                         AND p.mode = ?
                         AND p.side = 'NO'""",
                    [city, target_date, v2cfg.V2_TRADE_MODE],
                ).fetchall()
                return rows
            except Exception:
                log.exception(
                    "Morning re-eval: failed to read open positions for %s %s", city, target_date
                )
                return []
            finally:
                if conn:
                    conn.close()

        rows = await asyncio.to_thread(_read_rows)
        carried: list[dict] = []
        for row in rows:
            signal_source = (row["signal_source"] or "").lower()
            if signal_source != "ols":
                continue

            thesis_signal_id = row["thesis_signal_id"] or row["signal_id"]
            if not thesis_signal_id:
                log.warning(
                    "Morning re-eval skip: pos#%s %s %s missing original thesis signal reference",
                    row["position_id"],
                    city,
                    target_date,
                )
                continue

            created_raw = row["order_created_at"] or row["position_created_at"]
            created_ts = self._parse_iso_ts(created_raw)
            if created_ts is None:
                log.warning(
                    "Morning re-eval skip: pos#%s %s %s has unparseable created_at=%r",
                    row["position_id"],
                    city,
                    target_date,
                    created_raw,
                )
                continue

            if created_ts.astimezone(tz).date() >= target_local_date:
                continue

            carried.append(
                {
                    "position_id": row["position_id"],
                    "order_id": row["order_id"],
                    "bucket": row["bucket"],
                    "side": row["side"],
                    "thesis_signal_id": thesis_signal_id,
                    "signal_source": signal_source,
                }
            )

        return carried

    async def _publish_morning_reval_state(
        self,
        city: str,
        target_date: str,
        *,
        status: str,
        carried_count: int,
        flagged_count: int,
        panel_mean: float | None,
        posterior_mean: float | None,
        divergence_c: float | None,
        block_keys: list[str],
    ) -> None:
        """Persist machine-readable morning re-eval status for operator visibility."""
        if not hasattr(self.redis, "hset"):
            return

        key = v2cfg.KEY_MORNING_REEVAL.format(city=city, date=target_date)
        mapping = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "carried_positions": str(carried_count),
            "flagged_positions": str(flagged_count),
            "panel_mean": "" if panel_mean is None else f"{panel_mean:.4f}",
            "posterior_mean": "" if posterior_mean is None else f"{posterior_mean:.4f}",
            "divergence_c": "" if divergence_c is None else f"{divergence_c:.4f}",
            "blocked_keys_json": json.dumps(sorted(block_keys)),
        }
        try:
            await self.redis.hset(key, mapping=mapping)
        except Exception:
            log.warning(
                "Morning re-eval: failed to persist redis state for %s %s", city, target_date
            )

    async def _re_evaluate_carried_intl_positions_morning(
        self,
        city: str,
        target_date: str,
        now_local: datetime,
        now_ts: float,
    ) -> None:
        """Story 17 morning check for carried INTL NO positions.

        This is intentionally separate from running-max logic: it only uses latest
        forecast updates + model posterior divergence and never auto-exits positions.
        """
        if not v2cfg.MORNING_REEVAL_ENABLED:
            return
        city_unit = config.CITIES.get(city, {}).get("temperature_unit")
        if city_unit != "celsius":
            return

        if now_local.hour >= v2cfg.MORNING_REEVAL_BLOCK_HOUR_LOCAL:
            self._clear_morning_reval_blocks_for(city, target_date)
            return

        debounce_key = f"morning_reval:{city}:{target_date}"
        last_ts = self._last_run.get(debounce_key)
        if last_ts is not None and (now_ts - last_ts) < v2cfg.MORNING_REEVAL_DEBOUNCE_S:
            return
        self._last_run[debounce_key] = now_ts

        try:
            target_local_date = date.fromisoformat(target_date)
        except ValueError:
            return

        tz = ZoneInfo(config.CITIES[city]["tz"])
        carried_positions = await self._load_carried_intl_positions(
            city,
            target_date,
            target_local_date,
            tz,
        )
        self._cycle_metrics["morning_reval_positions"] += len(carried_positions)

        if not carried_positions:
            self._clear_morning_reval_blocks_for(city, target_date)
            await self._publish_morning_reval_state(
                city,
                target_date,
                status="no_carried_positions",
                carried_count=0,
                flagged_count=0,
                panel_mean=None,
                posterior_mean=None,
                divergence_c=None,
                block_keys=[],
            )
            return

        forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=target_date)
        forecasts = await self.redis.hgetall(forecast_key)
        if not isinstance(forecasts, dict):
            self._cycle_metrics["morning_reval_fail_open"] += 1
            self._clear_morning_reval_blocks_for(city, target_date)
            log.warning(
                "Morning re-eval fail-open: %s %s malformed forecast payload (%s)",
                city,
                target_date,
                type(forecasts).__name__,
            )
            await self._publish_morning_reval_state(
                city,
                target_date,
                status="forecast_malformed",
                carried_count=len(carried_positions),
                flagged_count=0,
                panel_mean=None,
                posterior_mean=None,
                divergence_c=None,
                block_keys=[],
            )
            return
        if not forecasts:
            self._cycle_metrics["morning_reval_fail_open"] += 1
            self._clear_morning_reval_blocks_for(city, target_date)
            log.warning(
                "Morning re-eval fail-open: %s %s missing latest panel forecasts",
                city,
                target_date,
            )
            await self._publish_morning_reval_state(
                city,
                target_date,
                status="forecast_missing",
                carried_count=len(carried_positions),
                flagged_count=0,
                panel_mean=None,
                posterior_mean=None,
                divergence_c=None,
                block_keys=[],
            )
            return

        ts_raw = self._decode_redis_scalar(forecasts.get("ts") or forecasts.get(b"ts"))
        forecast_ts = self._parse_iso_ts(ts_raw)
        if forecast_ts is not None:
            forecast_age_s = (datetime.now(timezone.utc) - forecast_ts).total_seconds()
            if forecast_age_s > v2cfg.MORNING_REEVAL_MAX_FORECAST_AGE_S:
                self._cycle_metrics["morning_reval_fail_open"] += 1
                self._clear_morning_reval_blocks_for(city, target_date)
                log.warning(
                    "Morning re-eval fail-open: %s %s forecast stale (%.1fh)",
                    city,
                    target_date,
                    forecast_age_s / 3600,
                )
                await self._publish_morning_reval_state(
                    city,
                    target_date,
                    status="forecast_stale",
                    carried_count=len(carried_positions),
                    flagged_count=0,
                    panel_mean=None,
                    posterior_mean=None,
                    divergence_c=None,
                    block_keys=[],
                )
                return

        forecasts_f: dict[str, float] = {}
        for model_name, temp_raw in forecasts.items():
            model_key = self._decode_redis_scalar(model_name)
            if model_key == "ts":
                continue
            try:
                forecasts_f[model_key] = float(self._decode_redis_scalar(temp_raw))
            except (TypeError, ValueError):
                continue

        panel_mean, panel_count = _panel_snapshot_stats(city, forecasts_f)
        if panel_mean is None or panel_count < v2cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS:
            self._cycle_metrics["morning_reval_fail_open"] += 1
            self._clear_morning_reval_blocks_for(city, target_date)
            log.warning(
                "Morning re-eval fail-open: %s %s panel unavailable (%d models, min=%d)",
                city,
                target_date,
                panel_count,
                v2cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS,
            )
            await self._publish_morning_reval_state(
                city,
                target_date,
                status="panel_unavailable",
                carried_count=len(carried_positions),
                flagged_count=0,
                panel_mean=panel_mean,
                posterior_mean=None,
                divergence_c=None,
                block_keys=[],
            )
            return

        try:
            prediction = self.model_server.predict(city, forecasts_f, target_date, 0)
            posterior_mean = float(prediction.get("posterior_mean", 0.0))
        except Exception:
            self._cycle_metrics["morning_reval_fail_open"] += 1
            self._clear_morning_reval_blocks_for(city, target_date)
            log.exception(
                "Morning re-eval fail-open: prediction failed for %s %s", city, target_date
            )
            await self._publish_morning_reval_state(
                city,
                target_date,
                status="prediction_error",
                carried_count=len(carried_positions),
                flagged_count=0,
                panel_mean=panel_mean,
                posterior_mean=None,
                divergence_c=None,
                block_keys=[],
            )
            return

        divergence_c = panel_mean - posterior_mean

        self._clear_morning_reval_blocks_for(city, target_date)
        if divergence_c <= v2cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C:
            await self._publish_morning_reval_state(
                city,
                target_date,
                status="pass",
                carried_count=len(carried_positions),
                flagged_count=0,
                panel_mean=panel_mean,
                posterior_mean=posterior_mean,
                divergence_c=divergence_c,
                block_keys=[],
            )
            return

        block_keys: list[str] = []
        for pos in carried_positions:
            block_key = self._morning_block_key(
                city,
                target_date,
                pos["bucket"],
                pos["side"],
            )
            self._morning_reval_blocks[block_key] = {
                "reason": "morning_divergence",
                "position_id": str(pos["position_id"]),
            }
            block_keys.append(block_key)
            log.warning(
                "Morning carried flag: pos#%s %s %s %s gap=%.2fC (panel=%.2f posterior=%.2f) -> block new adds",
                pos["position_id"],
                city,
                target_date,
                pos["bucket"],
                divergence_c,
                panel_mean,
                posterior_mean,
            )

        self._cycle_metrics["morning_reval_flagged"] += len(block_keys)
        await self._publish_morning_reval_state(
            city,
            target_date,
            status="flagged",
            carried_count=len(carried_positions),
            flagged_count=len(block_keys),
            panel_mean=panel_mean,
            posterior_mean=posterior_mean,
            divergence_c=divergence_c,
            block_keys=block_keys,
        )

    async def _generate_signals(self, city: str, target_date: str, trigger: str):
        """Generate signals for one city+date using Redis state."""
        self._cycle_metrics["cities_attempted"] += 1

        if not self.model_server.is_loaded(city):
            self._cycle_metrics["model_miss"] += 1
            log.warning("Model not loaded for %s — skipping signal generation", city)
            return

        # Compute lead hours from city's local time
        tz = ZoneInfo(config.CITIES[city]["tz"])
        now_local = datetime.now(tz)
        city_local_date = now_local.date().isoformat()
        try:
            target_dt = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=tz)
        except ValueError:
            return
        lead_seconds = (target_dt - now_local).total_seconds()
        lead_hours = max(0, int(lead_seconds // 3600))
        if lead_hours > 48:  # D-3+ killed — only trade D-0, D-1, D-2
            return

        # D-2: approved top-10 NO sleeve routes to OMS when enabled; the rest stays shadow.
        _d2_shadow = lead_hours > 24 and not _d2_live_dispatch_enabled(city, lead_hours)
        is_intl = _is_international(city)
        primary_suppressed_reason: str | None = None

        # Avoid-hours filter (PF < 1.0 at these ET hours, saves ~$5K losses)
        et_hour = datetime.now(ZoneInfo("America/New_York")).hour
        if et_hour in config.LIVE_AVOID_HOURS_ET:
            if lead_hours < 12:
                primary_suppressed_reason = "d0_avoid_hours_shadow_only"
                log.debug(
                    "D-0 avoid-hour primary suppress: %s %s ET hour=%d; keeping shadow generation",
                    city,
                    target_date,
                    et_hour,
                )
            else:
                return

        # Compute validation metrics (match V1 autoexec.py:549-559)
        local_hour = now_local.hour
        peak_dt = target_dt.replace(hour=_DEFAULT_PEAK_HOUR)
        hours_to_peak = round((peak_dt - now_local).total_seconds() / 3600, 1)
        local_lead = lead_hours

        # Max hours-to-peak gate: 36h for trading leads, 60h for D-2 shadow.
        # Original 36h gate prevents far-ahead cities (Wellington UTC+13) from
        # trading D+2 (ET perspective) that passes the crude delta_days check.
        # D-2 shadow needs up to ~60h (peak is 2 days out).
        h2p_cap = 60 if lead_hours > 24 else 36
        if hours_to_peak > h2p_cap:
            log.debug(
                "H2P cap: %s %s blocked (%.1fh > %dh max)",
                city,
                target_date,
                hours_to_peak,
                h2p_cap,
            )
            return

        # D-0 gates (statistically validated 2026-04-01):
        #
        # Gate 1 — US D-0 KILL: block ALL US D-0 signals (p=0.017, PF 0.48, -$154).
        #   Market is too efficient on same-day US weather. Model has 12 NWP sources
        #   including GraphCast + HRRR but can't beat the market on 2°F buckets.
        #   US D-1 is PF 1.68 (+$368) with the same model — edge is at D-1.
        #   Shadow signals still logged for running max/HRRR validation.
        #
        # Gate 2 — INTL D-0 noon gate: block before noon local.
        #   APAC D-0 works (PF 2.16) because ET morning = APAC evening (peak known).
        #   Europe D-0 is marginal (PF 1.06) — noon gate blocks the worst entries.
        # Gate 1: US D-0 → suppress primary/live, but keep shadow rows.
        if not is_intl and lead_hours < 12:
            primary_suppressed_reason = "us_d0_shadow_only"
            log.debug(
                "US D-0 primary suppress: %s %s (p=0.017); keeping shadow generation",
                city,
                target_date,
            )

        # Gate 2: INTL D-0 before noon local → suppress primary/live, keep shadow rows.
        if lead_hours < 12 and local_hour < 12:
            primary_suppressed_reason = "intl_d0_noon_shadow_only"
            log.debug(
                "D-0 noon primary suppress: %s %s local_hour=%d < 12; keeping shadow generation",
                city,
                target_date,
                local_hour,
            )

        # Note: Gate B (US post-5PM) removed — Gate 1 above blocks ALL US D-0.

        # INTL hours-to-peak gate (match V1 autoexec.py:561-573)
        # Blocks signals when too close to or past peak — INTL D-0 is -55% ROI without this
        min_htp = (
            config.INTL_MIN_HOURS_TO_PEAK if is_intl else getattr(config, "US_MIN_HOURS_TO_PEAK", 0)
        )
        if min_htp > 0 and hours_to_peak < min_htp:
            if lead_hours < 12:
                primary_suppressed_reason = "d0_hours_to_peak_shadow_only"
                log.debug(
                    "D-0 H2P primary suppress: %s %s %.1fh < %dh min; keeping shadow generation",
                    city,
                    target_date,
                    hours_to_peak,
                    min_htp,
                )
            else:
                log.debug(
                    "Hours-to-peak gate: %s %s blocked (%.1fh < %dh min)",
                    city,
                    target_date,
                    hours_to_peak,
                    min_htp,
                )
                return

        lead_bucket = _lead_bucket_for_thresholds(lead_hours)
        edge_table = INTL_MIN_EDGE if is_intl else MIN_EDGE
        min_edge = edge_table.get(lead_bucket, 0.05)

        # Load forecasts from Redis — with age check
        forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=target_date)
        forecasts = await self.redis.hgetall(forecast_key)
        if not forecasts:
            self._cycle_metrics["forecast_miss"] += 1
            log.warning("No forecast data in Redis for %s %s — skipping", city, target_date)
            return

        # Reject stale forecasts (>4h old = collector likely down)
        _MAX_FORECAST_AGE_S = 14400  # 4 hours
        forecast_ts = None
        try:
            _fc_ts = forecasts.get(b"ts") or forecasts.get("ts")
            if _fc_ts:
                _fc_ts_str = _fc_ts.decode() if isinstance(_fc_ts, bytes) else _fc_ts
                forecast_ts = datetime.fromisoformat(_fc_ts_str.replace("Z", "+00:00"))
                _fc_age = (datetime.now(timezone.utc) - forecast_ts).total_seconds()
                if _fc_age > _MAX_FORECAST_AGE_S:
                    self._cycle_metrics["forecast_miss"] += 1
                    log.warning(
                        "Stale forecast for %s %s (%.0fh old) — skipping",
                        city,
                        target_date,
                        _fc_age / 3600,
                    )
                    return
        except Exception:
            pass  # parse error — allow through, better than blocking

        # Convert string values to float
        forecasts_f = {}
        for model_name, temp_str in forecasts.items():
            try:
                forecasts_f[model_name] = float(temp_str)
            except (ValueError, TypeError):
                continue

        if not forecasts_f:
            self._cycle_metrics["forecast_miss"] += 1
            log.warning("All forecast values unparseable for %s %s", city, target_date)
            return

        panel_mean, panel_count = _panel_snapshot_stats(city, forecasts_f)

        # Load ensemble spread from Redis
        ensemble_key = v2cfg.KEY_ENSEMBLE.format(city=city, date=target_date)
        ensemble_data = await self.redis.hgetall(ensemble_key)
        ensemble_spread = None
        if ensemble_data and ensemble_data.get("spread"):
            try:
                ensemble_spread = float(ensemble_data["spread"])
            except (ValueError, TypeError):
                pass

        # Load market prices from Redis
        market_key = v2cfg.KEY_MARKET.format(city=city, date=target_date)
        market_prices = await self.redis.hgetall(market_key)
        if not market_prices:
            self._cycle_metrics["market_miss"] += 1
            # D+2 markets often don't exist yet — DEBUG not WARNING
            log.debug(
                "No market prices in Redis for %s %s — market not yet created", city, target_date
            )
            return

        # Build bucket list from market data
        # Market prices are stored as bucket_label → yes_price
        buckets = []
        for label, price_str in market_prices.items():
            try:
                yes_price = float(price_str)
            except (ValueError, TypeError):
                continue
            mid_f = None  # We don't store mid_f in Redis market keys
            lo, hi = parse_bucket_boundaries(label, mid_f)
            if lo == 0 and hi == 0:
                log.warning("Unparseable bucket label: %s (skipping)", label)
                continue
            short = _short_label(label)
            buckets.append(
                {
                    "label": label,
                    "short": short,
                    "lo": lo,
                    "hi": hi,
                    "yes_price": yes_price,
                }
            )

        if not buckets:
            return

        # Run model prediction — Strategy G routing via registry
        model_buckets = [(b["label"], b["lo"], b["hi"]) for b in buckets]
        primary_cfg = self.model_server.registry.get_primary(city, lead_hours)
        signal_source = primary_cfg.name if primary_cfg else "ols"
        variant = primary_cfg.variant if primary_cfg else "ols_base"
        d0_xgb_target_today = (
            target_date == city_local_date
            and v2cfg.is_d0_xgb_live_lead_hours(lead_hours)
            and city in v2cfg.V2_D0_XGB_LIVE_CITIES
        )
        if d0_xgb_target_today and self.model_server.xgb_loaded():
            signal_source = "xgb"
            variant = "xgb_base"
        # XGB fallback to OLS if not loaded
        if signal_source == "xgb" and not self.model_server.xgb_loaded():
            signal_source = "ols"
            variant = "ols_base"

        is_d0_xgb_live_cycle = self._is_d0_xgb_live_cycle(
            city,
            lead_hours,
            signal_source,
            variant,
            target_date=target_date,
            local_date=city_local_date,
        )
        if primary_suppressed_reason and is_d0_xgb_live_cycle:
            log.info(
                "D0 XGB live override: %s %s lead=%s clears legacy shadow gate %s",
                city,
                target_date,
                lead_hours,
                primary_suppressed_reason,
            )
            primary_suppressed_reason = None
        if is_d0_xgb_live_cycle:
            min_edge = v2cfg.V2_D0_XGB_MIN_EDGE

        # CQR sizing multiplier: adj < 0.5 → 0.5x (overconfident), adj ≥ 0.5 → 1.0x
        _CQR_CAUTION_THRESHOLD = 0.5
        _CQR_CAUTION_MULTIPLIER = 0.5
        cqr_sizing_mult = 1.0  # default: no adjustment

        try:
            if signal_source == "xgb":
                prediction = self.model_server.predict_xgb(
                    city,
                    forecasts_f,
                    target_date,
                    lead_hours,
                    ensemble_spread=ensemble_spread,
                    buckets=model_buckets,
                )
                # Get CQR adjustment for sizing (XGB primary → CQR available)
                try:
                    cqr_pred = self.model_server.predict_cqr(
                        city,
                        forecasts_f,
                        target_date,
                        lead_hours,
                        ensemble_spread=ensemble_spread,
                        buckets=model_buckets,
                    )
                    cqr_adj = cqr_pred.get("cqr_adjustment", 0)
                    if cqr_adj is not None and cqr_adj < _CQR_CAUTION_THRESHOLD:
                        cqr_sizing_mult = _CQR_CAUTION_MULTIPLIER
                except Exception:
                    log.debug("CQR sizing unavailable for %s — using 1.0x", city)
            else:
                prediction = self.model_server.predict(
                    city,
                    forecasts_f,
                    target_date,
                    lead_hours,
                    ensemble_spread=ensemble_spread,
                    buckets=model_buckets,
                )
        except Exception:
            log.exception("Prediction failed (%s): %s %s", signal_source, city, target_date)
            self._cycle_metrics["prediction_failures"] = (
                self._cycle_metrics.get("prediction_failures", 0) + 1
            )
            return

        # Unit sanity check: catch °F/°C mismatches before they contaminate signals
        # INTL: hottest cities ~50°C (Lucknow). 55°C threshold catches °F contamination.
        # US: coldest realistic is ~-40°F (polar vortex). Below that = °C contamination.
        _pred_mean = prediction.get("posterior_mean", 0)
        if is_intl and _pred_mean > 55:
            log.error(
                "Unit mismatch: %s predicted %.1f for INTL city %s (expected °C, got °F?). Skipping.",
                signal_source,
                _pred_mean,
                city,
            )
            return
        if not is_intl and _pred_mean < -40:
            log.error(
                "Unit mismatch: %s predicted %.1f for US city %s (expected °F, got °C?). Skipping.",
                signal_source,
                _pred_mean,
                city,
            )
            return

        # Panel-gap circuit breaker — independent of guardrail_mode
        # Evaluated once per city/date cycle before shadow models and NO guardrails.
        panel_gap_hard_blocked = False
        if panel_mean is not None and prediction:
            posterior_raw = float(prediction.get("posterior_mean", 0.0))
            gap_abs = abs(panel_mean - posterior_raw)
            gap_hard = v2cfg.PANEL_GAP_HARD_BLOCK_C if is_intl else v2cfg.PANEL_GAP_HARD_BLOCK_F
            gap_shadow = v2cfg.PANEL_GAP_SHADOW_WARN_C if is_intl else v2cfg.PANEL_GAP_SHADOW_WARN_F
            unit = "°C" if is_intl else "°F"

            if gap_abs > gap_hard:
                panel_gap_hard_blocked = True
                self._cycle_metrics["panel_gap_hard_block"] += 1
                log.error(
                    "PANEL GAP HARD BLOCK: %s %s gap=%.1f%s (>%.1f) panel=%.1f posterior=%.1f",
                    city,
                    target_date,
                    gap_abs,
                    unit,
                    gap_hard,
                    panel_mean,
                    posterior_raw,
                )
            elif gap_abs > gap_shadow:
                self._cycle_metrics["panel_gap_shadow_warning"] += 1
                log.warning(
                    "PANEL GAP SHADOW: %s %s gap=%.1f%s (>%.1f) panel=%.1f posterior=%.1f",
                    city,
                    target_date,
                    gap_abs,
                    unit,
                    gap_shadow,
                    panel_mean,
                    posterior_raw,
                )

        # Shadow models: run all registered shadows for comparison logging
        shadow_cfgs = []
        shadow_results: list[tuple] = []  # (cfg, prediction)
        if not panel_gap_hard_blocked:
            shadow_cfgs = self.model_server.registry.get_shadows(city, lead_hours)
            for scfg in shadow_cfgs:
                try:
                    predict_fn = getattr(self.model_server, scfg.predict_fn, None)
                    if predict_fn is None:
                        continue
                    # Skip XGB shadow if not loaded
                    if scfg.name == "xgb" and not self.model_server.xgb_loaded():
                        continue
                    if scfg.name == "ols" and not self.model_server.is_loaded(city):
                        continue
                    spred = predict_fn(
                        city,
                        forecasts_f,
                        target_date,
                        lead_hours,
                        ensemble_spread=ensemble_spread,
                        buckets=model_buckets,
                    )
                    shadow_results.append((scfg, spred))
                except Exception:
                    pass  # Shadow failure is not critical

        # Compute signals — use effective bankroll (fixed or compounding)
        from v2.bankroll import effective_bankroll

        bankroll = effective_bankroll(mode=self.oms.mode if self.oms else None)
        d0_obs_metadata = (
            await self._d0_observation_metadata(city, target_date=target_date)
            if d0_xgb_target_today
            else {}
        )
        await self._log_shadow_signals(
            city,
            target_date,
            lead_hours,
            buckets,
            shadow_results,
            trigger,
            min_edge=min_edge,
            bankroll=bankroll,
            local_hour=local_hour,
            hours_to_peak=hours_to_peak,
            local_lead=local_lead,
            obs_metadata=d0_obs_metadata,
        )

        if primary_suppressed_reason:
            self._cycle_metrics["cities_processed"] += 1
            self._cycle_metrics["no_edge"] += 1
            log.debug(
                "Primary signal generation suppressed for %s %s lead=%s reason=%s; shadow logging complete",
                city,
                target_date,
                lead_hours,
                primary_suppressed_reason,
            )
            return

        city_tier = _get_city_tier(city)
        policy = TIER_SIDE_POLICY.get(city_tier, TIER_SIDE_POLICY["T2"])

        max_edge = MAX_EDGE  # Cap edge for Kelly sizing (prevents overconfidence)

        # Story 14: runtime NO guardrails for INTL OLS D-1 path only.
        # Calibrated on D-1 data; D-0/D-2 do not have backtest evidence for these thresholds.
        guardrail_mode = (
            (not panel_gap_hard_blocked)
            and is_intl
            and signal_source == "ols"
            and lead_bucket == 24
        )
        divergence_block_no = False
        xgb_fail_open_logged = False
        xgb_shadow_expected = False
        if guardrail_mode:
            if panel_mean is None:
                self._cycle_metrics["guardrail_fail_open"] += 1
                log.warning(
                    "Guard fail-open: %s %s panel mean unavailable (INTL OLS NO guard bypassed)",
                    city,
                    target_date,
                )
            elif panel_count < v2cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS:
                self._cycle_metrics["guardrail_fail_open"] += 1
                log.warning(
                    "Guard fail-open: %s %s panel has %d models < %d minimum",
                    city,
                    target_date,
                    panel_count,
                    v2cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS,
                )
            elif forecast_ts and forecast_ts > datetime.now(timezone.utc):
                self._cycle_metrics["guardrail_fail_open"] += 1
                log.warning(
                    "Guard fail-open: %s %s forecast ts is in the future (%s)",
                    city,
                    target_date,
                    forecast_ts.isoformat(),
                )
            else:
                posterior_mean = float(prediction.get("posterior_mean", 0.0))
                divergence_c = panel_mean - posterior_mean
                divergence_block_no = divergence_c > v2cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C
                if divergence_block_no:
                    log.warning(
                        "NO divergence guard armed: %s %s panel=%.2f posterior=%.2f gap=%.2fC (>%.2fC)",
                        city,
                        target_date,
                        panel_mean,
                        posterior_mean,
                        divergence_c,
                        v2cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C,
                    )

        # Extract XGB bucket probs from current-cycle shadow predictions (not DB)
        # Avoids stale/wrong-lead cross-contamination from xgb_bucket_prob() DB query
        # bucket_probs keys are full labels; build short-label lookup for sizing overlay
        _label_to_short = {b["label"]: b["short"] for b in buckets}
        _xgb_bucket_probs: dict[str, float] = {}
        xgb_shadow_expected = guardrail_mode and any(
            scfg.name == "xgb" and scfg.variant == "xgb_base" for scfg in shadow_cfgs
        )
        for scfg, spred in shadow_results:
            if scfg.name == "xgb" and spred and "bucket_probs" in spred:
                for label_key, prob in spred["bucket_probs"].items():
                    short_key = _label_to_short.get(label_key, label_key)
                    _xgb_bucket_probs[short_key] = prob

        likelihood_mean = None
        likelihood = prediction.get("likelihood")
        if isinstance(likelihood, dict):
            try:
                likelihood_mean = float(likelihood.get("mean"))
            except (TypeError, ValueError):
                likelihood_mean = None

        try:
            posterior_mean_diag = float(prediction.get("posterior_mean", 0.0))
        except (TypeError, ValueError):
            posterior_mean_diag = 0.0

        panel_gap = panel_mean - posterior_mean_diag if panel_mean is not None else None

        negative_weight_count = None
        eff_weights = prediction.get("effective_weights")
        if isinstance(eff_weights, dict):
            negative_weight_count = sum(
                1
                for weight in eff_weights.values()
                if isinstance(weight, (int, float)) and weight < 0
            )

        blocked_rows: list[dict] = []

        # Pillar 4: concentration caps (live tighter than dry)
        is_live = (self.oms.mode if self.oms else "dry") == "live"
        d1_yes_lotto_live_orders_enabled = bool(v2cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED)
        max_portfolio = (
            v2cfg.V2_D1_D2_NO_LIVE_BUDGET_USD
            + (v2cfg.V2_D1_YES_LOTTO_LIVE_BUDGET_USD if d1_yes_lotto_live_orders_enabled else 0.0)
            + (v2cfg.V2_D0_XGB_LIVE_BUDGET_USD if is_d0_xgb_live_cycle else 0.0)
            if is_live
            else bankroll * MAX_PORTFOLIO_EXPOSURE
        )
        MAX_CITY_CONCENTRATION = 0.25 if is_live else 0.35  # % of deployed capital

        # P5: Portfolio + city budget gates (DB-backed, survives restarts).
        # Live D1/D2 now use separate NO sleeves; dry keeps the legacy D0/D1 split.
        if is_live:
            D0_BUDGET_PCT = max(
                0.0,
                1.0 - v2cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT - v2cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT,
            )
            D1_BUDGET_PCT = v2cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT
            D2_BUDGET_PCT = v2cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT
            D0_LIVE_BUDGET_USD = v2cfg.V2_D0_XGB_LIVE_BUDGET_USD if is_d0_xgb_live_cycle else 0.0
            D1_LIVE_BUDGET_USD = v2cfg.live_no_budget_for_lead(24)
            D2_LIVE_BUDGET_USD = v2cfg.live_no_budget_for_lead(48)
        elif is_intl:
            D0_BUDGET_PCT = 0.20
            D1_BUDGET_PCT = 0.80
            D2_BUDGET_PCT = 0.0
            D0_LIVE_BUDGET_USD = max_portfolio * D0_BUDGET_PCT
            D1_LIVE_BUDGET_USD = max_portfolio * D1_BUDGET_PCT
            D2_LIVE_BUDGET_USD = max_portfolio * D2_BUDGET_PCT
        else:
            D0_BUDGET_PCT = 0.10
            D1_BUDGET_PCT = 0.90
            D2_BUDGET_PCT = 0.0
            D0_LIVE_BUDGET_USD = max_portfolio * D0_BUDGET_PCT
            D1_LIVE_BUDGET_USD = max_portfolio * D1_BUDGET_PCT
            D2_LIVE_BUDGET_USD = max_portfolio * D2_BUDGET_PCT

        # Per-lead position count caps (prevents over-diversification)
        D0_MAX_POSITIONS = 150
        D1_MAX_POSITIONS = 180
        D2_MAX_POSITIONS = 170

        (
            deployed_total,
            deployed_city,
            deployed_d0,
            deployed_d1,
            deployed_d2,
            deployed_city_d0,
            deployed_city_d1,
            deployed_city_d2,
            d0_pos_count,
            d1_pos_count,
            d2_pos_count,
        ) = await asyncio.to_thread(
            self._load_deployed_capital,
            city,
            target_date,
            self.oms.mode if self.oms else None,
        )
        d1_yes_lotto_deployed = 0.0
        d1_yes_lotto_city_deployed = 0.0
        d1_yes_lotto_pos_count = 0
        d1_yes_lotto_budget = 0.0
        d1_yes_lotto_city_budget = 0.0
        if is_live and v2cfg.is_d1_yes_lotto_live_lead_hours(lead_hours):
            (
                d1_yes_lotto_deployed,
                d1_yes_lotto_city_deployed,
                d1_yes_lotto_pos_count,
            ) = await asyncio.to_thread(
                self._load_d1_yes_lotto_deployed,
                city,
                target_date,
                self.oms.mode if self.oms else None,
            )
            d1_yes_lotto_budget = v2cfg.live_yes_lotto_budget_for_lead(lead_hours)
            d1_yes_lotto_city_budget = (
                d1_yes_lotto_budget * v2cfg.live_yes_lotto_allocation_for_city(city)
            )
        d1_no_deployed = max(0.0, float(deployed_d1 or 0.0) - d1_yes_lotto_deployed)
        d1_no_city_deployed = max(0.0, float(deployed_city_d1 or 0.0) - d1_yes_lotto_city_deployed)
        d1_no_pos_count = max(0, int(d1_pos_count or 0) - d1_yes_lotto_pos_count)
        cap_deployed_total = float(deployed_total or 0.0)
        cap_deployed_city = float(deployed_city or 0.0)
        if is_live and not d1_yes_lotto_live_orders_enabled:
            cap_deployed_total = max(0.0, cap_deployed_total - d1_yes_lotto_deployed)
            cap_deployed_city = max(0.0, cap_deployed_city - d1_yes_lotto_city_deployed)

        # Lead-specific budget check
        is_d0 = lead_hours < 12
        is_d2 = lead_hours > 24
        is_live_d1 = is_live and not is_d0 and not is_d2
        if is_d0:
            lead_budget = D0_LIVE_BUDGET_USD
            lead_deployed = deployed_d0
            lead_pos_count = d0_pos_count
            lead_pos_cap = D0_MAX_POSITIONS
        elif is_d2:
            lead_budget = D2_LIVE_BUDGET_USD
            lead_deployed = deployed_d2
            lead_pos_count = d2_pos_count
            lead_pos_cap = D2_MAX_POSITIONS
        else:
            lead_budget = D1_LIVE_BUDGET_USD
            lead_deployed = deployed_d1
            lead_pos_count = d1_pos_count
            lead_pos_cap = D1_MAX_POSITIONS

        if not is_live_d1 and lead_pos_count >= lead_pos_cap:
            self._cycle_metrics["budget_cap"] += 1
            log.debug(
                "Lead position cap: D-%d has %d positions >= %d limit",
                0 if is_d0 else 2 if is_d2 else 1,
                lead_pos_count,
                lead_pos_cap,
            )
            return

        if not is_live_d1 and lead_deployed >= lead_budget:
            self._cycle_metrics["budget_cap"] += 1
            log.debug(
                "Lead budget cap: %s D-%d deployed $%.0f >= $%.0f limit",
                city,
                0 if is_d0 else 2 if is_d2 else 1,
                lead_deployed,
                lead_budget,
            )
            return

        portfolio_cap_blocked = cap_deployed_total >= max_portfolio
        city_concentration_blocked = (
            cap_deployed_total > 0
            and cap_deployed_city / cap_deployed_total > MAX_CITY_CONCENTRATION
        )

        # Overall portfolio cap still applies. When D1 YES live orders are
        # paused, keep processing D1 so eligible YES candidates can reach OMS
        # and be logged as shadow-only rejected telemetry.
        bypass_preloop_caps_for_d1_yes_shadow = is_live_d1 and not d1_yes_lotto_live_orders_enabled
        if portfolio_cap_blocked and not bypass_preloop_caps_for_d1_yes_shadow:
            self._cycle_metrics["budget_cap"] += 1
            return

        # Pillar 4: city concentration cap
        if city_concentration_blocked and not bypass_preloop_caps_for_d1_yes_shadow:
            self._cycle_metrics["budget_cap"] += 1
            log.debug(
                "City concentration cap: %s at %.0f%% > %.0f%% limit",
                city,
                cap_deployed_city / cap_deployed_total * 100,
                MAX_CITY_CONCENTRATION * 100,
            )
            return

        # City budget — also split by lead (30/70 D-0/D-1)
        # Live mode uses the reviewed per-city weighted allocations.
        if is_live and is_d0_xgb_live_cycle:
            city_alloc = 1.0
            live_city_budget_total = v2cfg.V2_D0_XGB_MAX_CITY_DAY_USD
        elif self.oms and self.oms.mode == "live" and hasattr(v2cfg, "V2_LIVE_ALLOCATIONS"):
            city_alloc = v2cfg.live_no_allocation_for_lead(city, lead_hours)
            live_city_budget_total = v2cfg.live_no_budget_for_lead(lead_hours) * city_alloc
        else:
            try:
                from scripts.auto_tier import get_allocation

                city_alloc = get_allocation(city)
            except Exception:
                city_alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
            live_city_budget_total = bankroll * city_alloc * MAX_PORTFOLIO_EXPOSURE

        city_budget_total = live_city_budget_total
        # In live mode, live_city_budget_total already applies lead sleeve budget.
        # Split only by lead bucket for deployed tracking.
        city_lead_budget = city_budget_total
        if is_d2:
            city_lead_deployed = deployed_city_d2
        elif is_d0:
            city_lead_budget = city_budget_total
            city_lead_deployed = deployed_city_d0
        else:
            city_lead_deployed = deployed_city_d1

        if not is_live_d1 and city_lead_deployed >= city_lead_budget:
            self._cycle_metrics["budget_cap"] += 1
            return

        signals = []
        for b in buckets:
            our_prob = prediction["bucket_probs"].get(b["label"], 0.0)
            mkt_prob = b["yes_price"]
            edge = our_prob - mkt_prob
            xgb_confirmed_state = None
            xgb_disagree_state = None

            # P1: Skip resolved/illiquid markets
            if mkt_prob <= _RESOLVED_MKT_FLOOR or mkt_prob >= _RESOLVED_MKT_CEIL:
                continue

            # P8: Hard reject — absurd edge = model malfunction (50%+ is 17% WR, PF 0.11)
            if abs(edge) >= HARD_REJECT_EDGE:
                self._cycle_metrics["hard_reject"] += 1
                continue

            # P7: Skip phantom edge from collapsed posterior
            # Model says 0% → NO "edge" is just the model agreeing with resolution
            # Model says 100% → YES "edge" is just the model agreeing with resolution
            if our_prob <= _MODEL_PROB_FLOOR and mkt_prob < 0.50:
                continue  # Model sure it won't hit, market also leaning NO — no edge
            if our_prob >= _MODEL_PROB_CEIL and mkt_prob > 0.50:
                continue  # Model sure it will hit, market also leaning YES — no edge

            # Cap absolute edge for Kelly sizing (15% optimal — PF 1.47, 3x P&L vs 10%)
            clamped_prob = our_prob
            if edge > max_edge:
                clamped_prob = mkt_prob + max_edge
            elif edge < -max_edge:
                clamped_prob = mkt_prob - max_edge
            clamped_prob = max(0.001, min(0.999, clamped_prob))

            kelly = kelly_fraction(clamped_prob, mkt_prob)
            side = "YES" if kelly > 0.001 else "NO" if kelly < -0.001 else "PASS"

            if side == "PASS" or abs(edge) < min_edge:
                continue

            # P9: YES edge cap — YES >20% is -EV (17% WR, -$225 on 82 trades)
            if side == "YES" and edge > MAX_EDGE_YES and not is_d0_xgb_live_cycle:
                self._cycle_metrics["yes_edge_cap"] += 1
                continue

            applies_d1_yes_lotto_prefilter = (
                is_live
                and side == "YES"
                and self._should_apply_d1_yes_lotto_live_prefilter(
                    city=city,
                    lead_hours=lead_hours,
                    signal_source=signal_source,
                    variant=variant,
                    target_date=target_date,
                    local_date=city_local_date,
                )
            )
            is_d1_yes_lotto_shadow_only_candidate = (
                applies_d1_yes_lotto_prefilter and not d1_yes_lotto_live_orders_enabled
            )

            if applies_d1_yes_lotto_prefilter:
                yes_reject_reason = v2cfg.live_yes_lotto_reject_reason(
                    city=city,
                    lead_hours=lead_hours,
                    side=side,
                    price=mkt_prob,
                    edge=edge,
                    signal_source=signal_source,
                    xgb_confirmed=xgb_confirmed_state,
                    xgb_disagree=xgb_disagree_state,
                )
                if yes_reject_reason is not None:
                    blocked_rows.append(
                        {
                            "bucket": b["short"],
                            "side": side,
                            "reason": yes_reject_reason,
                            "mkt_prob": mkt_prob,
                            "our_prob": our_prob,
                            "xgb_prob": None,
                        }
                    )
                    continue
                if (
                    d1_yes_lotto_live_orders_enabled
                    and d1_yes_lotto_deployed >= d1_yes_lotto_budget
                ):
                    self._cycle_metrics["budget_cap"] += 1
                    blocked_rows.append(
                        {
                            "bucket": b["short"],
                            "side": side,
                            "reason": v2cfg.V2_D1_YES_LOTTO_BUDGET_REJECT_REASON,
                            "mkt_prob": mkt_prob,
                            "our_prob": our_prob,
                            "xgb_prob": None,
                        }
                    )
                    continue
                if (
                    d1_yes_lotto_live_orders_enabled
                    and d1_yes_lotto_city_deployed >= d1_yes_lotto_city_budget
                ):
                    self._cycle_metrics["budget_cap"] += 1
                    blocked_rows.append(
                        {
                            "bucket": b["short"],
                            "side": side,
                            "reason": v2cfg.V2_D1_YES_LOTTO_CITY_BUDGET_REJECT_REASON,
                            "mkt_prob": mkt_prob,
                            "our_prob": our_prob,
                            "xgb_prob": None,
                        }
                    )
                    continue

            if portfolio_cap_blocked and not is_d1_yes_lotto_shadow_only_candidate:
                self._cycle_metrics["budget_cap"] += 1
                blocked_rows.append(
                    {
                        "bucket": b["short"],
                        "side": side,
                        "reason": "portfolio_cap",
                        "mkt_prob": mkt_prob,
                        "our_prob": our_prob,
                        "xgb_prob": None,
                    }
                )
                continue

            if city_concentration_blocked and not is_d1_yes_lotto_shadow_only_candidate:
                self._cycle_metrics["budget_cap"] += 1
                blocked_rows.append(
                    {
                        "bucket": b["short"],
                        "side": side,
                        "reason": "city_concentration_cap",
                        "mkt_prob": mkt_prob,
                        "our_prob": our_prob,
                        "xgb_prob": None,
                    }
                )
                continue

            if is_live and side == "NO" and v2cfg.is_d1_no_live_lead_hours(lead_hours):
                d1_no_budget = v2cfg.live_no_budget_for_lead(lead_hours)
                d1_no_city_budget = d1_no_budget * v2cfg.live_no_allocation_for_lead(
                    city, lead_hours
                )
                if d1_no_pos_count >= D1_MAX_POSITIONS:
                    self._cycle_metrics["budget_cap"] += 1
                    blocked_rows.append(
                        {
                            "bucket": b["short"],
                            "side": side,
                            "reason": "d1_no_position_cap",
                            "mkt_prob": mkt_prob,
                            "our_prob": our_prob,
                            "xgb_prob": None,
                        }
                    )
                    continue
                if d1_no_deployed >= d1_no_budget:
                    self._cycle_metrics["budget_cap"] += 1
                    blocked_rows.append(
                        {
                            "bucket": b["short"],
                            "side": side,
                            "reason": "d1_no_budget_cap",
                            "mkt_prob": mkt_prob,
                            "our_prob": our_prob,
                            "xgb_prob": None,
                        }
                    )
                    continue
                if d1_no_city_deployed >= d1_no_city_budget:
                    self._cycle_metrics["budget_cap"] += 1
                    blocked_rows.append(
                        {
                            "bucket": b["short"],
                            "side": side,
                            "reason": "d1_no_city_budget_cap",
                            "mkt_prob": mkt_prob,
                            "our_prob": our_prob,
                            "xgb_prob": None,
                        }
                    )
                    continue

            # P3: Consensus filter — don't bet NO when market strongly prices YES
            if side == "NO" and mkt_prob > _CONSENSUS_THRESHOLD and not is_d0_xgb_live_cycle:
                continue

            # Story 14 P0-a: block INTL OLS NO when posterior is too cold vs panel
            if side == "NO" and divergence_block_no:
                self._cycle_metrics["guardrail_divergence_block"] += 1
                blocked_rows.append(
                    {
                        "bucket": b["short"],
                        "side": side,
                        "reason": "guardrail_divergence_block",
                        "mkt_prob": mkt_prob,
                        "our_prob": our_prob,
                        "xgb_prob": None,
                    }
                )
                continue

            # Story 14 P0-b: Apr 20 governance restored XGB disagreement as an
            # active D-1 INTL OLS NO block at the existing confirm threshold.
            # Keep telemetry for stricter candidate thresholds that are still shadow-only.
            if side == "NO" and guardrail_mode and not xgb_shadow_expected:
                if not xgb_fail_open_logged:
                    self._cycle_metrics["guardrail_fail_open"] += 1
                    xgb_fail_open_logged = True
            elif side == "NO" and guardrail_mode and xgb_shadow_expected:
                xgb_prob = _xgb_bucket_probs.get(b["short"])
                if xgb_prob is None:
                    if v2cfg.INTL_OLS_NO_XGB_FAIL_OPEN and not xgb_fail_open_logged:
                        self._cycle_metrics["guardrail_fail_open"] += 1
                        xgb_fail_open_logged = True
                        log.warning(
                            "Guard fail-open: %s %s XGB shadow unavailable for current D-1 NO check",
                            city,
                            target_date,
                        )
                else:
                    xgb_edge = xgb_prob - mkt_prob
                    xgb_disagree_state = 1 if xgb_edge >= v2cfg.INTL_OLS_NO_XGB_CONFIRM_EDGE else 0
                    xgb_confirmed_state = 1 - xgb_disagree_state
                    # Shadow telemetry: would-block at current and candidate thresholds
                    would_block_current = xgb_edge >= v2cfg.INTL_OLS_NO_XGB_CONFIRM_EDGE
                    would_block_000 = xgb_edge >= 0.00
                    would_block_003 = xgb_edge >= 0.03
                    if would_block_current:
                        self._cycle_metrics["guardrail_xgb_disagree_block"] += 1
                        blocked_rows.append(
                            {
                                "bucket": b["short"],
                                "side": side,
                                "reason": "xgb_disagree",
                                "mkt_prob": mkt_prob,
                                "our_prob": our_prob,
                                "xgb_prob": xgb_prob,
                            }
                        )
                        continue
                    # Keep telemetry for stricter candidate thresholds that are not active.
                    if would_block_000 or would_block_003:
                        blocked_rows.append(
                            {
                                "bucket": b["short"],
                                "side": side,
                                "reason": "xgb_disagree_shadow",
                                "mkt_prob": mkt_prob,
                                "our_prob": our_prob,
                                "xgb_prob": xgb_prob,
                            }
                        )
                    # NO continue — signal passes through regardless

            # Story 17: if morning carried re-eval flagged this combo, block new adds.
            morning_block = self._morning_reval_blocks.get(
                self._morning_block_key(city, target_date, b["short"], side)
            )
            if morning_block:
                self._cycle_metrics["morning_reval_blocked_adds"] += 1
                log.info(
                    "Morning carried add block: %s %s %s %s (%s)",
                    city,
                    target_date,
                    b["short"],
                    side,
                    morning_block.get("reason", "morning_divergence"),
                )
                blocked_rows.append(
                    {
                        "bucket": b["short"],
                        "side": side,
                        "reason": morning_block.get("reason", "morning_divergence"),
                        "mkt_prob": mkt_prob,
                        "our_prob": our_prob,
                        "xgb_prob": None,
                    }
                )
                continue

            # Apply tier side policy
            if side == "YES" and not is_d0_xgb_live_cycle:
                if policy["yes_factor"] == 0.0:
                    continue
                yes_min = policy.get("yes_min_edge")
                if yes_min and abs(edge) < yes_min:
                    continue

            # ── Strategy J Shadow Filters (log-only, collecting data for stat tests) ──
            # These filters are NOT blocking trades yet. They log what WOULD be blocked
            # so we can measure P&L impact over 2+ weeks before activating.
            entry_cost = mkt_prob if side == "YES" else (1.0 - mkt_prob)
            _shadow_tags = []

            # Shadow: NO 70-85c dead zone (p=0.053, borderline)
            if side == "NO" and 0.70 <= entry_cost < 0.85:
                _shadow_tags.append("no_70_85c")

            # Shadow: XGB confirmation for NO (p=0.266)
            if side == "NO":
                _xgb_available = False
                _xgb_agrees = False
                for scfg, spred in shadow_results:
                    if scfg.name == "xgb" and scfg.variant == "xgb_base":
                        _xgb_available = True
                        xgb_prob = spred.get("bucket_probs", {}).get(b["label"], 0)
                        xgb_edge = xgb_prob - mkt_prob
                        if xgb_edge < -0.03:  # XGB also says NO
                            _xgb_agrees = True
                        break
                if _xgb_available and not _xgb_agrees:
                    _shadow_tags.append("xgb_disagree")

            # Shadow: CQR caution for NO (p=0.114)
            if side == "NO" and cqr_sizing_mult < 1.0:
                _shadow_tags.append("cqr_caution")

            # Shadow: US D-1 NO suppression candidate. Persist telemetry only
            # after the signal survives all downstream gates.
            if side == "NO" and signal_source == "ols" and not is_intl and lead_bucket == 24:
                _shadow_tags.append("us_d1_no")

            if _shadow_tags:
                log.info(
                    "SHADOW_FILTER: %s %s %s %s entry=%.2f edge=%.1f%% tags=[%s]",
                    city,
                    target_date,
                    b["short"],
                    side,
                    entry_cost,
                    abs(edge) * 100,
                    ",".join(_shadow_tags),
                )

            # Size — capped half-Kelly with calibration + XGB + drawdown overlay (Pillar 3)
            raw_size = abs(kelly) * bankroll
            size = tier_cap(side, entry_cost, raw_size, bankroll)

            if side == "YES" and not is_d0_xgb_live_cycle and policy["yes_factor"] < 1.0:
                size *= policy["yes_factor"]
            is_d1_yes_lotto_sleeve = applies_d1_yes_lotto_prefilter
            is_d1_yes_lotto_shadow_only = is_d1_yes_lotto_shadow_only_candidate

            if is_d1_yes_lotto_sleeve:
                size = min(size, v2cfg.V2_D1_YES_LOTTO_MAX_SIZE_USD)

            # CQR sizing: reduce size when XGB is overconfident (adj < 0.5)
            if cqr_sizing_mult < 1.0 and side == "NO":
                size *= cqr_sizing_mult

            # Pillar 3: composite sizing multiplier (calibration + XGB + drawdown)
            # Use in-memory XGB probs from current cycle (not DB — avoids stale/wrong-lead)
            _xgb_bp = _xgb_bucket_probs.get(b["short"]) if side == "NO" else None
            sizing_mult = _sizing_multiplier(
                city,
                lead_hours,
                signal_source,
                side,
                _xgb_bp,
                self.model_server,
                ignore_drawdown_throttle=(
                    is_live and is_d0_xgb_live_cycle and v2cfg.V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE
                ),
            )
            size *= sizing_mult

            # P5: Per-signal budget cap (tier-aware, match V1)
            per_signal_pct = _PER_SIGNAL_PCT.get(city_tier, 0.30)
            city_remaining = city_lead_budget - city_lead_deployed
            if is_live and is_d0_xgb_live_cycle:
                d0_side_budget = (
                    v2cfg.V2_D0_XGB_YES_BUDGET_USD
                    if side == "YES"
                    else v2cfg.V2_D0_XGB_NO_BUDGET_USD
                )
                max_signal = min(max(0.0, city_remaining), d0_side_budget) * per_signal_pct
            elif is_d1_yes_lotto_shadow_only:
                max_signal = v2cfg.V2_D1_YES_LOTTO_MAX_SIZE_USD
            elif is_d1_yes_lotto_sleeve:
                yes_city_remaining = max(0.0, d1_yes_lotto_city_budget - d1_yes_lotto_city_deployed)
                yes_total_remaining = max(0.0, d1_yes_lotto_budget - d1_yes_lotto_deployed)
                max_signal = min(yes_city_remaining, yes_total_remaining)
            elif is_live and side == "NO" and v2cfg.is_d1_no_live_lead_hours(lead_hours):
                d1_no_budget = v2cfg.live_no_budget_for_lead(lead_hours)
                d1_no_city_budget = d1_no_budget * v2cfg.live_no_allocation_for_lead(
                    city, lead_hours
                )
                d1_no_city_remaining = max(0.0, d1_no_city_budget - d1_no_city_deployed)
                d1_no_total_remaining = max(0.0, d1_no_budget - d1_no_deployed)
                max_signal = min(d1_no_city_remaining, d1_no_total_remaining) * per_signal_pct
            else:
                max_signal = city_remaining * per_signal_pct
            size = min(size, max_signal)

            # Track cumulative within-batch budget (prevents each signal claiming full %)
            if not is_d1_yes_lotto_shadow_only:
                city_lead_deployed += size
            if is_d1_yes_lotto_sleeve and d1_yes_lotto_live_orders_enabled:
                d1_yes_lotto_deployed += size
                d1_yes_lotto_city_deployed += size
            if is_live and side == "NO" and v2cfg.is_d1_no_live_lead_hours(lead_hours):
                d1_no_deployed += size
                d1_no_city_deployed += size
                d1_no_pos_count += 1

            # P4: Minimum size/shares gate
            if size < _MIN_SIZE_USD:
                continue
            shares = size / entry_cost if entry_cost > 0 else 0
            if shares < _MIN_SHARES:
                continue

            # P2: Signal dedup — skip if already emitted and market hasn't moved
            dedup_key = f"{city}:{target_date}:{b['short']}:{side}"
            prev_mkt = self._emitted.get(dedup_key)
            if prev_mkt is not None:
                mkt_move = abs(mkt_prob - prev_mkt)
                if mkt_move < 0.05:  # Market hasn't moved >5% since last emission
                    continue

            signals.append(
                {
                    "bucket": b["short"],
                    "label": b["label"],
                    "side": side,
                    "our_prob": round(our_prob, 4),
                    "mkt_prob": round(mkt_prob, 4),
                    "edge": round(edge, 4),
                    "kelly": round(kelly, 4),
                    "size_usd": round(size, 2),
                    "panel_mean": panel_mean,
                    "likelihood_mean": likelihood_mean,
                    "panel_gap": panel_gap,
                    "xgb_confirmed": (xgb_confirmed_state if side == "NO" else None),
                    "xgb_disagree": (xgb_disagree_state if side == "NO" else None),
                    "negative_weight_count": negative_weight_count,
                    "us_d1_no_shadow": (
                        side == "NO"
                        and signal_source == "ols"
                        and not is_intl
                        and lead_bucket == 24
                    ),
                }
            )

        # International lotto NO filter: 0/7 win rate, structurally -EV on 1°C buckets
        if is_intl and not is_d0_xgb_live_cycle:
            for s in signals:
                entry_cost = s["mkt_prob"] if s["side"] == "YES" else (1.0 - s["mkt_prob"])
                if s["side"] == "NO" and entry_cost < 0.10:
                    s["side"] = "PASS"
                    s["size_usd"] = 0.0

        signals = [s for s in signals if s["side"] != "PASS"]

        # P6: Sort by absolute edge, limit to top 8 per city-date (match V1)
        signals.sort(key=lambda s: abs(s["edge"]), reverse=True)
        signals = signals[:_MAX_SIGNALS_PER_CITY_DATE]

        for s in signals:
            if s.get("us_d1_no_shadow"):
                self._cycle_metrics["us_d1_no_shadow"] += 1
                blocked_rows.append(
                    {
                        "bucket": s["bucket"],
                        "side": s["side"],
                        "reason": "us_d1_no_shadow",
                        "mkt_prob": s.get("mkt_prob", 0),
                        "our_prob": s.get("our_prob", 0),
                        "xgb_prob": None,
                    }
                )

        # Panel-gap hard block: record blocked signals, skip OMS dispatch
        if panel_gap_hard_blocked and signals:
            for s in signals:
                blocked_rows.append(
                    {
                        "bucket": s["bucket"],
                        "side": s["side"],
                        "reason": "panel_gap_hard_block",
                        "mkt_prob": s.get("mkt_prob", 0),
                        "our_prob": s.get("our_prob", 0),
                        "xgb_prob": None,
                    }
                )
            log.error(
                "PANEL GAP HARD BLOCK: %s %s — %d signals blocked (gap=%.1f)",
                city,
                target_date,
                len(signals),
                panel_gap,
            )
            await self._log_signal_blocks(
                city,
                target_date,
                lead_hours,
                blocked_rows,
                trigger,
                local_hour=local_hour,
                signal_source=signal_source,
                variant=variant,
                panel_mean=panel_mean,
                likelihood_mean=likelihood_mean,
                posterior_mean=posterior_mean_diag,
                panel_gap=panel_gap,
            )
            self._cycle_metrics["cities_processed"] += 1
            return

        if blocked_rows:
            await self._log_signal_blocks(
                city,
                target_date,
                lead_hours,
                blocked_rows,
                trigger,
                local_hour=local_hour,
                signal_source=signal_source,
                variant=variant,
                panel_mean=panel_mean,
                likelihood_mean=likelihood_mean,
                posterior_mean=posterior_mean_diag,
                panel_gap=panel_gap,
            )

        self._cycle_metrics["cities_processed"] += 1
        if not signals:
            self._cycle_metrics["no_edge"] += 1

        if signals:
            self._cycle_metrics["signals_generated"] += len(signals)
            if d0_obs_metadata:
                for signal in signals:
                    if signal.get("observed_running_max") is None:
                        signal["observed_running_max"] = d0_obs_metadata.get("observed_running_max")
                    if signal.get("observed_max_source") is None:
                        signal["observed_max_source"] = d0_obs_metadata.get("observed_max_source")
                    if signal.get("observed_max_age_min") is None:
                        signal["observed_max_age_min"] = d0_obs_metadata.get("observed_max_age_min")
                    if signal.get("observed_market_local_date") is None:
                        signal["observed_market_local_date"] = d0_obs_metadata.get(
                            "observed_market_local_date"
                        )
            await self._attach_wallet_pattern_metadata(
                city=city,
                lead_hours=lead_hours,
                local_hour=local_hour,
                hours_to_peak=hours_to_peak,
                signal_source=signal_source,
                signals=signals,
            )
            # P2: Record emitted signals for dedup
            for s in signals:
                dedup_key = f"{city}:{target_date}:{s['bucket']}:{s['side']}"
                self._emitted[dedup_key] = s["mkt_prob"]

            log.info(
                "V2 signals for %s %s (D-%d, trigger=%s): %d signals, best=%s %s edge=%.1f%%",
                city,
                target_date,
                lead_hours // 24,
                trigger,
                len(signals),
                signals[0]["side"],
                signals[0]["bucket"],
                signals[0]["edge"] * 100,
            )
            signal_ids = await self._log_signals(
                city,
                target_date,
                lead_hours,
                signals,
                prediction,
                trigger,
                local_hour=local_hour,
                hours_to_peak=hours_to_peak,
                local_lead=local_lead,
                signal_source=signal_source,
                variant=variant,
            )

            # Kill check: skip OMS dispatch for killed cities, but still log signals + shadows
            is_killed = False
            try:
                from scripts.auto_tier import get_tier

                is_killed = get_tier(city) == "kill"
            except Exception:
                pass
            if is_killed:
                log.debug("Skipping OMS dispatch for killed city %s (auto-tier)", city)

            # Token map lookup — shared by live and dry OMS dispatch
            token_map = None

            # Dispatch to OMS (signal → order pipeline)
            # Defense-in-depth: skip OMS dispatch for non-live cities in live mode
            _skip_live = (
                self.oms is not None
                and self.oms.mode == "live"
                and v2cfg.V2_LIVE_CITIES
                and city not in v2cfg.V2_LIVE_CITIES
                and not is_d0_xgb_live_cycle
            )
            if self.oms is not None and not is_killed and not _d2_shadow and not _skip_live:
                # Look up token IDs from Redis (fast) with SQLite fallback
                token_map = await self._lookup_token_ids_redis(city, target_date)

                live_signal_iter = enumerate(signals)
                if getattr(self.oms, "mode", None) == "live":
                    live_signal_iter = iter(
                        self._dedupe_live_oms_candidates(city, target_date, lead_hours, signals)
                    )

                for signal_index, signal in live_signal_iter:
                    signal_source_for_dispatch = signal.get("signal_source") or signal_source
                    mkt_yes = signal["mkt_prob"]
                    entry_price = mkt_yes if signal["side"] == "YES" else (1.0 - mkt_yes)
                    token_info = token_map.get(signal["label"], {})
                    signal_id = signal_ids[signal_index] if signal_index < len(signal_ids) else None

                    # Look up executable BBO. If the Redis WS cache is missing
                    # for a live order, refresh once from CLOB REST before OMS
                    # classifies the token as empty-book.
                    tok_id = token_info.get(
                        "clob_token_yes" if signal["side"] == "YES" else "clob_token_no"
                    )
                    allow_bbo_fallback = self._should_allow_live_bbo_fallback(
                        city,
                        lead_hours,
                        signal["side"],
                        target_date=target_date,
                    )
                    bid, ask = await self._read_token_bbo(
                        tok_id,
                        allow_rest_fallback=allow_bbo_fallback,
                    )

                    # Forecast timestamp for stale data check
                    forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=target_date)
                    data_ts = await self.redis.hget(forecast_key, "ts") or ""

                    try:
                        await self.oms.on_signal(
                            {
                                "signal_id": signal_id,
                                "city": city,
                                "market_date": target_date,
                                "bucket": signal["bucket"],
                                "side": signal["side"],
                                "price": entry_price,
                                "size_usd": signal["size_usd"],
                                "edge": signal["edge"],
                                "signal_source": signal_source_for_dispatch,
                                "variant": signal.get("variant") or variant,
                                "model_prob": signal.get("model_prob", signal.get("our_prob")),
                                "observed_max_source": signal.get("observed_max_source")
                                or d0_obs_metadata.get("observed_max_source"),
                                "observed_max_age_min": signal.get("observed_max_age_min")
                                if signal.get("observed_max_age_min") is not None
                                else d0_obs_metadata.get("observed_max_age_min"),
                                "wallet_pattern_label": signal.get("wallet_pattern_label"),
                                "wallet_pattern_reasons": signal.get("wallet_pattern_reasons"),
                                "wallet_pattern_sample_count": signal.get(
                                    "wallet_pattern_sample_count"
                                ),
                                "wallet_pattern_pf": signal.get("wallet_pattern_pf"),
                                "xgb_confirmed": signal.get("xgb_confirmed"),
                                "xgb_disagree": signal.get("xgb_disagree"),
                                "lead_hours": lead_hours,
                                "local_hour": local_hour,
                                "hours_to_peak": hours_to_peak,
                                "ensemble_spread": ensemble_spread,
                                "bid": bid,
                                "ask": ask,
                                "data_ts": data_ts,
                                "condition_id": token_info.get("condition_id"),
                                "clob_token_id": tok_id,
                            }
                        )
                    except Exception:
                        log.exception(
                            "OMS dispatch failed: %s %s %s",
                            city,
                            signal["bucket"],
                            signal["side"],
                        )

            # ── Parallel dry OMS: shadow simulation alongside live ──
            # Same signals, same filters, same strategy — but simulated fills.
            # Runs for ALL cities (not just live whitelist) so we can compare.
            if self.dry_oms is not None and not is_killed and not _d2_shadow:
                if not token_map:
                    token_map = await self._lookup_token_ids_redis(city, target_date)
                for i, s in enumerate(signals):
                    mkt_yes = s["mkt_prob"]
                    entry_price = mkt_yes if s["side"] == "YES" else (1.0 - mkt_yes)
                    token_info = token_map.get(s["label"], {}) if token_map else {}
                    signal_id = signal_ids[i] if i < len(signal_ids) else None
                    tok_id = token_info.get(
                        "clob_token_yes" if s["side"] == "YES" else "clob_token_no"
                    )
                    bid, ask = await self._read_token_bbo(tok_id)
                    forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=target_date)
                    data_ts = await self.redis.hget(forecast_key, "ts") or ""
                    try:
                        await self.dry_oms.on_signal(
                            {
                                "signal_id": signal_id,
                                "city": city,
                                "market_date": target_date,
                                "bucket": s["bucket"],
                                "side": s["side"],
                                "price": entry_price,
                                "size_usd": s["size_usd"],
                                "edge": s["edge"],
                                "signal_source": signal_source,
                                "variant": s.get("variant") or variant,
                                "model_prob": s.get("model_prob", s.get("our_prob")),
                                "observed_max_source": s.get("observed_max_source")
                                or d0_obs_metadata.get("observed_max_source"),
                                "observed_max_age_min": s.get("observed_max_age_min")
                                if s.get("observed_max_age_min") is not None
                                else d0_obs_metadata.get("observed_max_age_min"),
                                "wallet_pattern_label": s.get("wallet_pattern_label"),
                                "wallet_pattern_reasons": s.get("wallet_pattern_reasons"),
                                "wallet_pattern_sample_count": s.get("wallet_pattern_sample_count"),
                                "wallet_pattern_pf": s.get("wallet_pattern_pf"),
                                "xgb_confirmed": s.get("xgb_confirmed"),
                                "xgb_disagree": s.get("xgb_disagree"),
                                "lead_hours": lead_hours,
                                "local_hour": local_hour,
                                "hours_to_peak": hours_to_peak,
                                "ensemble_spread": ensemble_spread,
                                "bid": bid,
                                "ask": ask,
                                "data_ts": data_ts,
                                "condition_id": token_info.get("condition_id"),
                                "clob_token_id": tok_id,
                            }
                        )
                    except Exception:
                        log.warning("Dry OMS dispatch failed: %s %s", city, s["bucket"])

    async def _log_shadow_signals(
        self,
        city: str,
        target_date: str,
        lead_hours: int,
        buckets: list[dict],
        shadow_results: list[tuple],
        trigger: str,
        *,
        min_edge: float,
        bankroll: float,
        local_hour: int | None = None,
        hours_to_peak: float | None = None,
        local_lead: int | None = None,
        obs_metadata: dict | None = None,
    ) -> None:
        """Log registered shadow model signals independent of primary/live gates."""
        obs_metadata = obs_metadata or {}
        for shadow_cfg, shadow_prediction in shadow_results:
            shadow_sigs = []
            for bucket in buckets:
                shadow_prob = shadow_prediction["bucket_probs"].get(bucket["label"], 0.0)
                market_prob = bucket["yes_price"]
                shadow_edge = shadow_prob - market_prob
                if (
                    abs(shadow_edge) < min_edge
                    or market_prob <= _RESOLVED_MKT_FLOOR
                    or market_prob >= _RESOLVED_MKT_CEIL
                ):
                    continue
                shadow_kelly = kelly_fraction(max(0.001, min(0.999, shadow_prob)), market_prob)
                shadow_side = (
                    "YES" if shadow_kelly > 0.001 else ("NO" if shadow_kelly < -0.001 else "PASS")
                )
                if shadow_side == "PASS":
                    continue
                entry_cost = market_prob if shadow_side == "YES" else (1.0 - market_prob)
                shadow_size = tier_cap(
                    shadow_side, entry_cost, abs(shadow_kelly) * bankroll, bankroll
                )
                if shadow_size < _MIN_SIZE_USD:
                    continue
                shadow_sigs.append(
                    {
                        "bucket": bucket["short"],
                        "label": bucket["label"],
                        "side": shadow_side,
                        "our_prob": round(shadow_prob, 4),
                        "mkt_prob": round(market_prob, 4),
                        "edge": round(shadow_edge, 4),
                        "kelly": round(shadow_kelly, 4),
                        "size_usd": round(shadow_size, 2),
                        "observed_running_max": obs_metadata.get("observed_running_max"),
                        "observed_max_source": obs_metadata.get("observed_max_source"),
                        "observed_max_age_min": obs_metadata.get("observed_max_age_min"),
                        "observed_market_local_date": obs_metadata.get(
                            "observed_market_local_date"
                        ),
                    }
                )
            shadow_sigs.sort(key=lambda signal: abs(signal["edge"]), reverse=True)
            shadow_sigs = shadow_sigs[:_MAX_SIGNALS_PER_CITY_DATE]
            if shadow_sigs:
                await self._log_signals(
                    city,
                    target_date,
                    lead_hours,
                    shadow_sigs,
                    shadow_prediction,
                    f"shadow_{trigger}",
                    local_hour=local_hour,
                    hours_to_peak=hours_to_peak,
                    local_lead=local_lead,
                    signal_source=shadow_cfg.name,
                    variant=shadow_cfg.variant,
                )

    async def _re_evaluate_positions_hrrr(self, city: str, target_date: str, hrrr_data: dict):
        """Re-evaluate open D-0 positions after HRRR forecast shift (#68).

        When HRRR shifts >= 1.5F, check each open position on this city-date
        against the new forecast. If HRRR now forecasts INTO a NO bucket or
        FAR from a YES bucket, log a WARNING for manual review / ExitMonitor.

        NOTE: Log-only — does NOT auto-close positions (27% of HRRR shifts
        move away from actual). Invalidation logging feeds into /edge-analysis
        validation. DB-level flagging deferred until ExitMonitor integration.

        When HRRR shifts >= 1.5F, re-compute model edge for each open position
        on this city-date. If edge has flipped sign (was positive → now negative
        or vice versa), flag the position as 'hrrr_invalidated' and log it.

        Does NOT auto-close positions (27% of shifts are away from actual).
        Invalidation is logged for ExitMonitor + manual review.
        """
        import sqlite3

        new_high = hrrr_data.get("new_high_f")
        old_high = hrrr_data.get("old_high_f")
        delta = hrrr_data.get("delta_f", "?")

        if not new_high or not old_high:
            log.warning("HRRR re-eval: missing high values for %s %s", city, target_date)
            return

        # Load open positions for this city-date
        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row
            positions = conn.execute(
                """SELECT p.id, p.bucket, p.side, p.entry_price, o.edge as original_edge,
                          o.signal_source
                   FROM v2_positions p
                   JOIN v2_orders o ON o.id = p.order_id
                   WHERE p.city = ? AND p.market_date = ? AND p.status = 'open'
                   AND p.mode = ?""",
                (city, target_date, v2cfg.V2_TRADE_MODE),
            ).fetchall()
        except Exception:
            log.exception("HRRR re-eval: DB read failed for %s %s", city, target_date)
            return
        finally:
            if conn:
                conn.close()

        if not positions:
            return

        # Re-compute bucket probabilities with updated HRRR forecast
        # For now, we check if the HRRR shift makes any position's bucket
        # clearly wrong (e.g., NO on a bucket the HRRR now predicts)
        new_high_f = float(new_high)
        invalidated = 0

        for pos in positions:
            bucket = pos["bucket"]
            side = pos["side"]
            original_edge = pos["original_edge"] or 0

            # Parse bucket boundaries from short label
            from utils import parse_short_bucket

            lo, hi = parse_short_bucket(bucket)
            if lo == 0.0 and hi == 0.0:
                log.warning("HRRR re-eval: unparseable bucket '%s' for pos#%d", bucket, pos["id"])
                continue

            # Check if HRRR forecast invalidates this position
            # YES position: we want the actual to land IN this bucket
            # NO position: we want the actual to land OUTSIDE this bucket
            reason = None
            if side == "YES":
                # HRRR now forecasts well outside this bucket
                if new_high_f > hi + 4 or new_high_f < lo - 4:
                    reason = f"HRRR {new_high_f:.0f}F far from bucket {bucket} ({lo}-{hi})"
            elif side == "NO":
                # HRRR now forecasts INTO this bucket
                if lo <= new_high_f < hi:
                    reason = f"HRRR {new_high_f:.0f}F now IN bucket {bucket} ({lo}-{hi})"

            if reason:
                invalidated += 1
                log.warning(
                    "HRRR INVALIDATION: pos#%d %s %s %s — %s (delta=%sF, original_edge=%.3f)",
                    pos["id"],
                    city,
                    bucket,
                    side,
                    reason,
                    delta,
                    original_edge,
                )

        if invalidated > 0:
            log.info(
                "HRRR re-eval: %s %s — %d/%d positions flagged (HRRR %.0f→%.0fF)",
                city,
                target_date,
                invalidated,
                len(positions),
                float(old_high),
                new_high_f,
            )
        else:
            log.debug(
                "HRRR re-eval: %s %s — %d positions OK (HRRR %.0f→%.0fF)",
                city,
                target_date,
                len(positions),
                float(old_high),
                new_high_f,
            )

    async def _generate_intraday_signals(self, city: str, target_date: str):
        """Generate intraday narrowed signals for D-0 using station obs from Redis.

        Reads max_so_far from pm:obs:{city}, applies posterior narrowing
        (truncation + decay curve), and emits signals where the narrowed
        posterior diverges from market prices.
        """
        from models.bayesian_temp import narrow_posterior
        from models.decay_curve import get_decay_alpha
        from utils import alpha_sizing_multiplier, correct_metar_bias

        if not self.model_server.is_loaded(city):
            return

        # Read station obs from Redis
        obs_key = v2cfg.KEY_OBS.format(city=city)
        obs_data = await self.redis.hgetall(obs_key)
        if not obs_data or not obs_data.get("max_so_far"):
            return

        obs_metadata = await self._d0_observation_metadata(
            city,
            target_date=target_date,
            obs_data=obs_data,
        )
        if (
            v2cfg.d0_xgb_source_quality(
                obs_metadata.get("observed_max_source"),
                obs_metadata.get("observed_max_age_min"),
            )
            == "blocked"
        ):
            log.debug(
                "Intraday skip: %s %s blocked obs source=%s age=%s",
                city,
                target_date,
                obs_metadata.get("observed_max_source"),
                obs_metadata.get("observed_max_age_min"),
            )
            return

        try:
            max_so_far_raw = float(obs_data["max_so_far"])
        except (ValueError, TypeError):
            return

        # METAR staleness check: skip narrowing if obs too old (>30 min)
        latest_time = obs_data.get("latest_time", "")
        if latest_time:
            try:
                obs_ts = datetime.fromisoformat(latest_time.replace("Z", "+00:00"))
                obs_age_s = (datetime.now(timezone.utc) - obs_ts).total_seconds()
                if obs_age_s > 1800:  # 30 minutes
                    log.debug(
                        "Intraday skip: %s obs stale (%.0fs old, >30min)",
                        city,
                        obs_age_s,
                    )
                    return
            except (ValueError, TypeError):
                pass  # If we can't parse time, proceed with caution

        # Apply per-city METAR-WU bias correction (#67)
        max_so_far = correct_metar_bias(city, max_so_far_raw)

        # Debounce: 5 min for intraday (same as regular signals)
        debounce_key = f"intraday:{city}:{target_date}"
        now_ts = datetime.now(timezone.utc).timestamp()
        if debounce_key in self._last_run:
            if now_ts - self._last_run[debounce_key] < _DEBOUNCE_SECONDS:
                return
        self._last_run[debounce_key] = now_ts

        # Get city local time
        tz = ZoneInfo(config.CITIES[city]["tz"])
        now_local = datetime.now(tz)
        hour_local = now_local.hour
        minute = now_local.minute

        # Alpha gate: skip observation blend when alpha > 0.85 (#67)
        # Very early morning: forecast-only, running max too unreliable
        # Alpha 0.7-0.85: blend allowed but 0.5x sizing (low confidence)
        alpha = get_decay_alpha(hour_local, city=city, minute=minute)
        if alpha > 0.85:
            log.debug(
                "Intraday alpha gate: %s alpha=%.2f (>0.85) — forecast-only, skipping blend",
                city,
                alpha,
            )
            return

        # Alpha-gated sizing multiplier (#67)
        sizing_mult = alpha_sizing_multiplier(alpha)

        # Load market prices from Redis
        market_key = v2cfg.KEY_MARKET.format(city=city, date=target_date)
        market_prices = await self.redis.hgetall(market_key)
        if not market_prices:
            return

        # Build bucket list
        buckets = []
        for label, price_str in market_prices.items():
            try:
                yes_price = float(price_str)
            except (ValueError, TypeError):
                continue
            lo, hi = parse_bucket_boundaries(label, None)
            if lo == 0 and hi == 0:
                continue
            short = _short_label(label)
            buckets.append(
                {"label": label, "short": short, "lo": lo, "hi": hi, "yes_price": yes_price}
            )

        if not buckets:
            return

        # Get morning posterior from model (or cache)
        model_buckets = [(b["label"], b["lo"], b["hi"]) for b in buckets]

        # Load forecasts for morning prediction
        forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=target_date)
        forecasts = await self.redis.hgetall(forecast_key)
        if not forecasts:
            return
        forecasts_f = {}
        for model_name, temp_str in forecasts.items():
            try:
                forecasts_f[model_name] = float(temp_str)
            except (ValueError, TypeError):
                continue
        if not forecasts_f:
            return

        ensemble_key = v2cfg.KEY_ENSEMBLE.format(city=city, date=target_date)
        ensemble_data = await self.redis.hgetall(ensemble_key)
        ensemble_spread = None
        if ensemble_data and ensemble_data.get("spread"):
            try:
                ensemble_spread = float(ensemble_data["spread"])
            except (ValueError, TypeError):
                pass

        try:
            prediction = self.model_server.predict(
                city,
                forecasts_f,
                target_date,
                0,
                ensemble_spread=ensemble_spread,
                buckets=model_buckets,
            )
        except Exception:
            log.exception("Intraday morning prediction failed: %s", city)
            return

        morning_probs = prediction["bucket_probs"]

        # Apply posterior narrowing
        narrowed_probs = narrow_posterior(
            prior_probs=morning_probs,
            bucket_bounds=model_buckets,
            max_so_far=max_so_far,
            hour_local=hour_local,
            city=city,
            minute=minute,
        )

        # Compute signals from narrowed posterior vs market
        from v2.bankroll import effective_bankroll

        bankroll = effective_bankroll(mode=self.oms.mode if self.oms else None)
        max_edge = MAX_EDGE
        is_intl = _is_international(city)
        city_tier = _get_city_tier(city)
        policy = TIER_SIDE_POLICY.get(city_tier, TIER_SIDE_POLICY["T2"])

        signals = []
        for b in buckets:
            our_prob = narrowed_probs.get(b["label"], 0.0)
            morning_prob = morning_probs.get(b["label"], 0.0)
            mkt_prob = b["yes_price"]
            edge = our_prob - mkt_prob

            # P1: Skip resolved/illiquid markets
            if mkt_prob <= _RESOLVED_MKT_FLOOR or mkt_prob >= _RESOLVED_MKT_CEIL:
                continue

            # P8: Hard reject — absurd edge = model malfunction
            if abs(edge) >= HARD_REJECT_EDGE:
                continue

            # P7: Skip phantom edge from collapsed posterior
            if our_prob <= _MODEL_PROB_FLOOR and mkt_prob < 0.50:
                continue
            if our_prob >= _MODEL_PROB_CEIL and mkt_prob > 0.50:
                continue

            # Cap absolute edge for Kelly sizing
            clamped_prob = our_prob
            if edge > max_edge:
                clamped_prob = mkt_prob + max_edge
            elif edge < -max_edge:
                clamped_prob = mkt_prob - max_edge
            clamped_prob = max(0.001, min(0.999, clamped_prob))

            kelly = kelly_fraction(clamped_prob, mkt_prob)
            side = "YES" if kelly > 0.001 else "NO" if kelly < -0.001 else "PASS"

            if side == "PASS" or abs(edge) < _INTRADAY_MIN_EDGE:
                continue

            # P9: YES edge cap
            if side == "YES" and edge > MAX_EDGE_YES:
                continue

            # P3: Consensus filter
            if side == "NO" and mkt_prob > _CONSENSUS_THRESHOLD:
                continue

            # Tier side policy
            if side == "YES":
                if policy["yes_factor"] == 0.0:
                    continue
                yes_min = policy.get("yes_min_edge")
                if yes_min and abs(edge) < yes_min:
                    continue

            raw_size = abs(kelly) * bankroll
            entry_cost = mkt_prob if side == "YES" else (1.0 - mkt_prob)
            size = tier_cap(side, entry_cost, raw_size, bankroll)
            if side == "YES" and policy["yes_factor"] < 1.0:
                size *= policy["yes_factor"]

            # Alpha-gated sizing (#67): scale by observation confidence
            size *= sizing_mult

            # P4: Minimum size/shares gate
            if size < _MIN_SIZE_USD:
                continue
            shares = size / entry_cost if entry_cost > 0 else 0
            if shares < _MIN_SHARES:
                continue

            # P2: Signal dedup (intraday uses "intraday:" prefix)
            dedup_key = f"intraday:{city}:{target_date}:{b['short']}:{side}"
            prev_mkt = self._emitted.get(dedup_key)
            if prev_mkt is not None:
                mkt_move = abs(mkt_prob - prev_mkt)
                if mkt_move < 0.05:
                    continue

            is_truncated = our_prob == 0.0 and morning_prob > 0.0
            is_floor = our_prob > morning_prob and b["lo"] <= max_so_far < b["hi"]

            # Dual logging (#67): compute original edge (without narrowing) for A/B
            original_edge = morning_prob - mkt_prob

            signals.append(
                {
                    "bucket": b["short"],
                    "label": b["label"],
                    "side": side,
                    "our_prob": round(our_prob, 4),
                    "mkt_prob": round(mkt_prob, 4),
                    "edge": round(edge, 4),
                    "original_edge": round(original_edge, 4),
                    "kelly": round(kelly, 4),
                    "size_usd": round(size, 2),
                    "is_truncated": is_truncated,
                    "is_floor": is_floor,
                    "alpha": round(alpha, 3),
                    "sizing_mult": sizing_mult,
                    "bias_corrected_max": round(max_so_far, 2),
                }
            )

        # International lotto NO filter (match V1)
        if is_intl:
            for s in signals:
                entry_cost = s["mkt_prob"] if s["side"] == "YES" else (1.0 - s["mkt_prob"])
                if s["side"] == "NO" and entry_cost < 0.10:
                    s["side"] = "PASS"
                    s["size_usd"] = 0.0

        signals = [s for s in signals if s["side"] != "PASS"]
        signals.sort(key=lambda s: abs(s["edge"]), reverse=True)
        signals = signals[:_MAX_SIGNALS_PER_CITY_DATE]

        if signals:
            # P2: Record emitted signals for dedup
            for s in signals:
                dedup_key = f"intraday:{city}:{target_date}:{s['bucket']}:{s['side']}"
                self._emitted[dedup_key] = s["mkt_prob"]

            log.info(
                "V2 intraday %s %s: max=%.1f(bias=%.1f) α=%.2f sizing=%.1fx %d signals, best=%s %s edge=%.1f%% (orig=%.1f%%)",
                city,
                target_date,
                max_so_far,
                max_so_far_raw,
                alpha,
                sizing_mult,
                len(signals),
                signals[0]["side"],
                signals[0]["bucket"],
                signals[0]["edge"] * 100,
                signals[0].get("original_edge", 0) * 100,
            )
            # Compute intraday validation metrics
            tz = ZoneInfo(config.CITIES[city]["tz"])
            now_local = datetime.now(tz)
            intra_local_hour = now_local.hour
            intra_peak_dt = datetime.strptime(target_date, "%Y-%m-%d").replace(
                hour=_DEFAULT_PEAK_HOUR, tzinfo=tz
            )
            intra_hours_to_peak = round((intra_peak_dt - now_local).total_seconds() / 3600, 1)

            await self._log_signals(
                city,
                target_date,
                0,
                signals,
                prediction,
                f"intraday(max={max_so_far:.1f})",
                local_hour=intra_local_hour,
                hours_to_peak=intra_hours_to_peak,
                local_lead=0,
                signal_source="ols",
            )

    async def _log_signals(
        self,
        city,
        target_date,
        lead_hours,
        signals,
        prediction,
        trigger,
        *,
        local_hour=None,
        hours_to_peak=None,
        local_lead=None,
        signal_source="ols",
        variant=None,
    ) -> list[int]:
        """Write signals to v2_signals table. Returns list of inserted IDs."""
        ts = datetime.now(timezone.utc).isoformat()

        # Extract conformal metadata (None for non-conformal predictions)
        conformal_width = prediction.get("conformal_width")
        cqr_adjustment = prediction.get("cqr_adjustment")
        base_posterior_std = prediction.get("base_posterior_std")
        xgb_q = prediction.get("xgb_quantiles") or {}
        xgb_q10 = xgb_q.get("q10")
        xgb_q50 = xgb_q.get("q50")
        xgb_q90 = xgb_q.get("q90")
        sigma_mult = prediction.get("sigma_multiplier", 1.0)
        is_d0_xgb_signal_log = str(
            signal_source or ""
        ).lower() == "xgb" and v2cfg.is_d0_xgb_live_lead_hours(lead_hours)

        def _wallet_label(signal: dict) -> str | None:
            return signal.get("wallet_pattern_label") or (
                "wallet_pattern_unknown" if is_d0_xgb_signal_log else None
            )

        def _wallet_reasons(signal: dict) -> str | None:
            reasons = signal.get("wallet_pattern_reasons") or (
                "wallet_pattern_missing_signal_time" if is_d0_xgb_signal_log else None
            )
            return format_pattern_reasons(reasons)

        def _wallet_sample_count(signal: dict) -> int | None:
            sample_count = signal.get("wallet_pattern_sample_count")
            if sample_count is not None:
                return sample_count
            return 0 if is_d0_xgb_signal_log else None

        rows = [
            (
                ts,
                city,
                target_date,
                lead_hours,
                s["bucket"],
                s["side"],
                s["our_prob"],
                s["mkt_prob"],
                s["edge"],
                s["kelly"],
                s["size_usd"],
                prediction["posterior_mean"],
                s.get("likelihood_mean"),
                s.get("panel_mean"),
                s.get("panel_gap"),
                s.get("xgb_confirmed"),
                s.get("xgb_disagree"),
                s.get("negative_weight_count"),
                prediction["posterior_std"],
                trigger,
                local_hour,
                hours_to_peak,
                local_lead,
                signal_source,
                variant,
                conformal_width,
                cqr_adjustment,
                base_posterior_std,
                xgb_q10,
                xgb_q50,
                xgb_q90,
                sigma_mult,
                s.get("observed_running_max"),
                s.get("observed_max_source"),
                s.get("observed_max_age_min"),
                s.get("observed_market_local_date"),
                _wallet_label(s),
                _wallet_reasons(s),
                _wallet_sample_count(s),
                s.get("wallet_pattern_pf"),
            )
            for s in signals
        ]

        def _write():
            conn = None
            ids = []
            try:
                conn = get_conn("trading")
                try:
                    from v2.model_prediction_lineage import (
                        ensure_signal_lineage_columns,
                        lookup_prediction_lineage,
                    )

                    ensure_signal_lineage_columns(conn)
                    lineage = lookup_prediction_lineage(
                        conn,
                        city=city,
                        signal_source=signal_source,
                        variant=variant,
                    )
                except (ImportError, RuntimeError, ValueError, TypeError, sqlite3.DatabaseError):
                    log.warning(
                        "Prediction lineage lookup failed for %s %s source=%s; signal insert will continue",
                        city,
                        target_date,
                        signal_source,
                        exc_info=True,
                    )
                    lineage = None
                for row in rows:
                    cur = conn.execute(
                        "INSERT INTO v2_signals "
                        "(ts, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, "
                        "edge, kelly, size_usd, posterior_mean, likelihood_mean, panel_mean, panel_gap, "
                        "xgb_confirmed, xgb_disagree, negative_weight_count, posterior_std, trigger_event, "
                        "local_hour, hours_to_peak, local_lead, signal_source, variant, "
                        "conformal_width, cqr_adjustment, base_posterior_std, "
                        "xgb_q10, xgb_q50, xgb_q90, sigma_multiplier, "
                        "observed_running_max, observed_max_source, observed_max_age_min, "
                        "observed_market_local_date, "
                        "wallet_pattern_label, wallet_pattern_reasons, "
                        "wallet_pattern_sample_count, wallet_pattern_pf, "
                        "model_version_id, calibration_version_id, lineage_lookup_status) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        row
                        + (
                            lineage.model_version_id if lineage else None,
                            lineage.calibration_version_id if lineage else None,
                            lineage.status if lineage else "lookup_error",
                        ),
                    )
                    ids.append(cur.lastrowid)
                conn.commit()
            except Exception:
                log.exception("Failed to log V2 signals")
            finally:
                if conn:
                    conn.close()
            return ids

        # Run blocking SQLite in thread pool to avoid blocking event loop
        return await asyncio.to_thread(_write)

    async def _log_signal_blocks(
        self,
        city: str,
        target_date: str,
        lead_hours: int,
        blocked_rows: list[dict],
        trigger: str,
        *,
        local_hour=None,
        signal_source="ols",
        variant=None,
        panel_mean: float | None = None,
        likelihood_mean: float | None = None,
        posterior_mean: float | None = None,
        panel_gap: float | None = None,
    ) -> None:
        """Persist blocked-trade reasons for dashboard/runtime diagnostics."""
        if not blocked_rows:
            return

        normalized_rows = []
        normalized_xgb_disagree = False
        for blocked_row in blocked_rows:
            reason = blocked_row.get("reason")
            if reason == "xgb_disagree" and not v2cfg.is_d1_no_live_lead_hours(lead_hours):
                normalized_row = dict(blocked_row)
                normalized_row["reason"] = "xgb_disagree_shadow"
                normalized_rows.append(normalized_row)
                normalized_xgb_disagree = True
            else:
                normalized_rows.append(blocked_row)

        if normalized_xgb_disagree:
            log.warning(
                "Normalizing mis-scoped xgb_disagree telemetry to shadow: %s %s lead=%s",
                city,
                target_date,
                lead_hours,
            )

        ts = datetime.now(timezone.utc).isoformat()
        rows = [
            (
                ts,
                city,
                target_date,
                lead_hours,
                br.get("bucket"),
                br.get("side"),
                br.get("reason"),
                trigger,
                local_hour,
                signal_source,
                variant,
                br.get("mkt_prob"),
                br.get("our_prob"),
                panel_mean,
                likelihood_mean,
                posterior_mean,
                panel_gap,
                br.get("xgb_prob"),
            )
            for br in normalized_rows
        ]

        def _write_blocks():
            conn = None
            try:
                conn = get_conn("trading")
                conn.executemany(
                    "INSERT INTO v2_signal_blocks "
                    "(ts, city, market_date, lead_hours, bucket, side, reason, trigger_event, "
                    "local_hour, signal_source, variant, mkt_prob, our_prob, panel_mean, "
                    "likelihood_mean, posterior_mean, panel_gap, xgb_prob) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                conn.commit()
            except Exception:
                log.warning("Failed to log signal block diagnostics", exc_info=True)
            finally:
                if conn:
                    conn.close()

        await asyncio.to_thread(_write_blocks)

    @staticmethod
    def _load_deployed_capital(
        city: str, target_date: str, mode: str | None = None
    ) -> tuple[float, float, float, float, float, float, float, float, int, int, int]:
        """Load deployed capital from v2_orders (DB-backed, survives restarts).

        Returns (total, city_date, d0_total, d1_total, d2_total, city_d0,
                 city_d1, city_d2, d0_pos_count, d1_pos_count, d2_pos_count).
        D-0 = lead_hours < 12, D-1 = 12..24h, D-2 = 25..48h.
        Mode parameter ensures dry OMS uses dry budget, live uses live.
        """
        conn = None
        try:
            from v2 import config as v2cfg

            if mode is None:
                mode = v2cfg.V2_TRADE_MODE
            conn = get_conn("trading")

            _open_filter = """
                o.status IN ('filled', 'new', 'sent', 'acked', 'partial')
                AND o.mode = ?
                AND (p.status IS NULL OR p.status = 'open')
            """

            # Total deployed (open positions only)
            total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE {_open_filter}""",
                [mode],
            ).fetchone()[0]

            # Per city-date
            city_total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.city = ? AND o.market_date = ? AND {_open_filter}""",
                [city, target_date, mode],
            ).fetchone()[0]

            # D-0 deployed + count (lead_hours < 12)
            row = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0), COUNT(*) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.lead_hours < 12 AND {_open_filter}""",
                [mode],
            ).fetchone()
            d0, d0_count = row[0], row[1]

            # D-1 deployed + count (12h <= lead_hours <= 24h)
            row = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0), COUNT(*) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.lead_hours >= 12 AND o.lead_hours <= 24 AND {_open_filter}""",
                [mode],
            ).fetchone()
            d1, d1_count = row[0], row[1]

            # D-2 deployed + count (24h < lead_hours <= 48h; D-3+ is killed upstream)
            row = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0), COUNT(*) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.lead_hours > 24 AND o.lead_hours <= 48 AND {_open_filter}""",
                [mode],
            ).fetchone()
            d2, d2_count = row[0], row[1]

            # Per city-date by lead
            city_d0 = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.city = ? AND o.market_date = ? AND o.lead_hours < 12 AND {_open_filter}""",
                [city, target_date, mode],
            ).fetchone()[0]

            city_d1 = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.city = ? AND o.market_date = ? AND o.lead_hours >= 12
                                    AND o.lead_hours <= 24 AND {_open_filter}""",
                [city, target_date, mode],
            ).fetchone()[0]

            city_d2 = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                                WHERE o.city = ? AND o.market_date = ? AND o.lead_hours > 24
                                    AND o.lead_hours <= 48 AND {_open_filter}""",
                [city, target_date, mode],
            ).fetchone()[0]

            return (
                total,
                city_total,
                d0,
                d1,
                d2,
                city_d0,
                city_d1,
                city_d2,
                d0_count,
                d1_count,
                d2_count,
            )
        except Exception:
            log.exception("Failed to load deployed capital")
            return 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0
        finally:
            if conn:
                conn.close()

    @staticmethod
    def _load_d1_yes_lotto_deployed(
        city: str, target_date: str, mode: str | None = None
    ) -> tuple[float, float, int]:
        """Load open D1 YES lotto sleeve exposure independent of the D1 NO sleeve."""
        conn = None
        try:
            from v2 import config as v2cfg

            if mode is None:
                mode = v2cfg.V2_TRADE_MODE
            conn = get_conn("trading")

            algos = ("passive_limit_yes_lotto", "d1_yes_lotto_limit_escalation")
            roster = sorted(v2cfg.V2_D1_YES_LOTTO_LIVE_CITIES)
            roster_placeholders = ", ".join("?" for _ in roster) or "''"
            sleeve_filter = f"""
                UPPER(COALESCE(o.side, '')) = 'YES'
                AND o.lead_hours >= 12
                AND o.lead_hours <= 24
                AND (
                    COALESCE(o.execution_algo, '') IN (?, ?)
                    OR (
                        o.price > 0
                        AND o.price < ?
                        AND LOWER(COALESCE(o.signal_source, '')) IN ('ols', 'xgb')
                        AND o.city IN ({roster_placeholders})
                    )
                )
            """
            open_filter = """
                o.status IN ('filled', 'new', 'sent', 'acked', 'partial')
                AND o.mode = ?
                AND (p.status IS NULL OR p.status = 'open')
            """
            base_params = [
                *algos,
                v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE,
                *roster,
            ]
            row = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0), COUNT(*) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE {sleeve_filter} AND {open_filter}""",
                [*base_params, mode],
            ).fetchone()
            total, count = float(row[0] or 0.0), int(row[1] or 0)

            city_total = conn.execute(
                f"""SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.city = ? AND o.market_date = ? AND {sleeve_filter} AND {open_filter}""",
                [city, target_date, *base_params, mode],
            ).fetchone()[0]
            return total, float(city_total or 0.0), count
        except Exception:
            log.exception("Failed to load D1 YES lotto deployed capital")
            return 0.0, 0.0, 0
        finally:
            if conn:
                conn.close()

    async def _lookup_token_ids_redis(self, city: str, market_date: str) -> dict:
        """Look up token IDs from Redis (fast, <1ms).

        Falls back to SQLite if Redis key missing.
        Returns {bucket_label: {condition_id, clob_token_yes, clob_token_no}}.
        """
        tok_key = v2cfg.KEY_TOKENS.format(city=city, date=market_date)
        data = await self.redis.hgetall(tok_key)
        if data:
            result = {}
            for label, packed in data.items():
                parts = packed.split("|")
                if len(parts) == 3:
                    result[label] = {
                        "condition_id": parts[0],
                        "clob_token_yes": parts[1],
                        "clob_token_no": parts[2],
                    }
            return result

        # Fallback to SQLite
        return await asyncio.to_thread(self._lookup_token_ids_sqlite, city, market_date)

    @staticmethod
    def _lookup_token_ids_sqlite(city: str, market_date: str) -> dict:
        """Fallback: look up token IDs from SQLite when Redis key missing."""
        conn = None
        try:
            conn = get_conn("market")
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT DISTINCT bucket_label, condition_id, clob_token_yes, clob_token_no
                FROM market_snapshots
                WHERE city = ? AND market_date = ?
                  AND condition_id IS NOT NULL
                ORDER BY fetch_ts DESC""",
                [city, market_date],
            ).fetchall()
            result = {}
            for r in rows:
                label = r["bucket_label"]
                if label not in result:  # keep most recent per bucket
                    result[label] = {
                        "condition_id": r["condition_id"],
                        "clob_token_yes": r["clob_token_yes"],
                        "clob_token_no": r["clob_token_no"],
                    }
            return result
        except Exception:
            log.exception("Failed to look up token IDs for %s %s", city, market_date)
            return {}
        finally:
            if conn:
                conn.close()

    async def generate_all_now(self):
        """One-shot: generate signals for all cities and dates. For testing."""
        today = date.today().isoformat()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day_after = (date.today() + timedelta(days=2)).isoformat()

        count = 0
        for city_name in config.CITIES:
            for target_date in [today, tomorrow, day_after]:
                try:
                    await self._generate_signals(city_name, target_date, "manual")
                    count += 1
                except Exception:
                    log.exception("Manual signal gen failed: %s %s", city_name, target_date)

        log.info("Manual signal generation: %d city-dates processed", count)


# ── CLI ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    config.setup_logging()
    logging.getLogger().setLevel(logging.INFO)

    from v2.model_server import ModelServer
    from v2.redis_client import get_async_redis

    async def main():
        redis = get_async_redis()
        try:
            # Load model server
            server = ModelServer()
            loaded = await server.load_all_from_redis(redis)
            print(f"Models loaded: {loaded}")

            engine = SignalEngine(server, redis)
            await engine.generate_all_now()

            # Show what was logged
            conn = get_conn("trading")
            rows = conn.execute(
                "SELECT city, market_date, bucket, side, edge, size_usd "
                "FROM v2_signals ORDER BY ts DESC LIMIT 20"
            ).fetchall()
            conn.close()

            print(f"\nLatest V2 signals ({len(rows)}):")
            for r in rows:
                print(f"  {r[0]:>12} {r[1]} {r[2]:>8} {r[3]:>3} edge={r[4]:+.1%} ${r[5]:.0f}")
        finally:
            await redis.aclose()

    asyncio.run(main())
