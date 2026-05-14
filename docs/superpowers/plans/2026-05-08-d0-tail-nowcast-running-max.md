# D-0 Tail Nowcast Running Max Research Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Date:** 2026-05-08
**Status:** Living research plan
**Scope:** Analytics-only D-0 running-max and tail-nowcast research for wallet intelligence. No live routing, OMS, risk, CLOB, launchd, Redis hot-path, or bankroll behavior changes.

## Goal

Build a continuously updated reference for D-0 tail nowcast evidence: what source gives the current running max, what source estimates remaining heating/cooling risk, and what evidence is strong enough to rank wallet-observed same-day tail positions before they become fully priced.

The key principle: **running max is an observation problem, not a forecast-model problem**. Models estimate the remaining-day crossing probability; observations anchor what has already happened. For WU same-day observations, the queried market date must be the city/station local date, not the UTC date; returned UTC timestamps describe observation time, not the settlement calendar-day selector.

## Current Hypothesis

`wallet_594e` likely uses resolver-aligned or airport-observed intraday temperature state, then waits for the market to lag a bucket-elimination or threshold-lock event. For US markets, HRRR/NBM can help estimate remaining D-0 heat risk, but HRRR should not be treated as the running max. For international markets, the harder part is getting reliable intraday observation state aligned to WU/Polymarket settlement.

## Wallet Analytics Evidence Update

Current wallet analytics makes D-0 running max a first-class research input, not a nice-to-have feature. `wallet_594e` has a distinct D-0 pattern: high-price BUY NO entries on exact/range buckets, plus separate high-confidence `>=` / `<=` threshold locks. This is not a wallet-copy plan. The strategy should be ours: use observed same-day state, remaining-day risk, and executable market price to identify D-0 mispricing directly.

Treat wallet analytics as external evidence, a timing reference, and a benchmark. The D-0 research layer must decide whether a trade has enough weather evidence, executable yield, and remaining-day risk control without requiring wallet participation. A 98-99c wallet entry can confirm that the market eventually noticed the lock, but it may be too late to produce useful ROI. The plan should therefore make weather-first candidates primary, compare them against wallet behavior, and report whether the candidate was visible before 95c, 98c, and 99c.

Immediate research implication: D-0 running max should be accounted for in the wallet intelligence report and replay before any D-0 strategy discussion. Wallet participation is a comparison field, not a trigger requirement. Original research-only D-0 BUYs remain blocked. Exception: the later approved exact-D0 XGB running-max live sleeve is governed separately by `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md` and the May 14 ghost-order unblock runbook.

## Source Tiers

| Tier | Source | Use | Confidence | Notes |
|---:|---|---|---|---|
| 1 | Same-day WU station observations | Primary running max if available intraday | Highest | Needs immediate test for current-date availability, staleness, station coverage, and rate limits |
| 2 | METAR/ASOS/AWOS airport observations | Running max fallback and cross-check | High for US, medium for international until coverage is proven | US already uses IEM/NWS station collection; international needs global METAR validation against configured ICAO stations |
| 3 | Open-Meteo recent hourly | International proxy running max fallback | Medium/low | Useful coverage, but not airport-observed settlement truth; must be labeled as proxy |
| 4 | HRRR/NBM for CONUS | Remaining-day crossing probability | High for US D-0 | Not available internationally; use after observed running max anchor |
| 5 | Global/regional NWP panel | Remaining-day crossing probability | Medium, city-dependent | ECMWF/GFS/ICON/GEM/UKMO/ARPEGE plus configured regionals; not a replacement for observed max |
| 6 | Empirical `WU_daily_max - running_max_at_hour` deltas | Calibration from observed state to settlement | High after enough city-date samples | Existing concept in `v2/running_max_model.py`; should be refreshed by source tier |

## Existing Repo Anchors

| Area | Current File | Current Role |
|---|---|---|
| WU settlement labels | `collectors/wu_collector.py` | Fetches WU daily max after the market date; current daily resolver source |
| US hourly station obs | `collectors/station_collector.py` | Fetches IEM ASOS and NWS latest for configured stations |
| International hourly proxy | `collectors/station_collector.py` | Fetches Open-Meteo recent hourly for international cities |
| Running max calibration | `v2/running_max_model.py` | Builds empirical delta distributions from `station_obs_hourly` plus `wu_daily` |
| Bias correction | `utils.py` | Contains preliminary METAR-WU bias correction by city |
| Wallet priority context | `docs/TODO.md` | Current wallet-intelligence priority and report requirements |
| Wallet sidecar | `data/wallet_analytics/wallet_intel.sqlite`, `scripts/sync_wallet_intelligence.py` | Research wallet trades/timing source; public position endpoints remain source for total realized wallet P&L |
| Market snapshots/book state | `market_snapshots` table, CLOB REST/book snapshots, `v2/clob_ws.py` | Candidate price/depth and executable yield source for replay; research only |

## D-0 Tail Nowcast Evidence Stack

For every candidate, compute and store these fields separately:

| Field | Meaning | Source Preference |
|---|---|---|
| `observed_running_max` | Highest observed temp so far for the settlement-relevant station/city | WU same-day obs, else METAR/ASOS, else Open-Meteo proxy |
| `observed_max_source` | Which source produced the running max | `wu_intraday`, `metar`, `iem_asos`, `nws_latest`, `open_meteo_proxy` |
| `observed_max_age_min` | Staleness of the latest observation used | Source timestamp |
| `observed_market_local_date` | City/station local market date used to select same-day observations | Required for WU `startDate`/`endDate` and no-lookahead replay |
| `wu_bias_adjusted_max` | Running max adjusted toward WU settlement if source is not WU | Historical WU-vs-source deltas |
| `remaining_cross_prob` | Probability final max crosses the bucket/threshold from here | Empirical deltas plus HRRR/NBM or global/regional NWP |
| `bucket_state` | Impossible, nearly dead, live, crossed, or threshold locked | Bucket parser plus observed/crossing probability |
| `market_yield` | Payout left after current executable price | CLOB/book snapshot or market data snapshot |
| `wallet_participation` | Whether 594e or another watched wallet entered, escalated, avoided, or came later | Wallet sidecar/raw public trades |
| `wallet_first_seen_ts` | First timestamp where the wallet trade became observable | Wallet sidecar/raw public trades |
| `wallet_entry_price_band` | Whether the entry was cheap, mid, high, or late confirmation | `<85c`, `85-95c`, `95-98c`, `98-99c`, `99c+` |
| `pre_lock_seen` | Whether the same candidate was observable before the high-price lock | Market snapshots/book state plus wallet first-entry time |
| `source_confidence` | How much to trust the observed running max for this city/date | Source tier, station match, staleness, unit, and city-local date correctness |
| `tail_loss_flag` | Whether a small-yield high-price trade can still lose if the final max crosses late | Remaining-day crossing probability and local time left |
| `decision_label` | Research-only action | watch, skip, late/chase, pre-lock candidate, model-gap candidate |

## D-0 Strategy Backtest Definition

Backtest the D-0 running-max/nowcast sleeve as our own weather-first strategy. The core question is whether observed same-day state plus remaining-day risk can find positive-EV D-0 trades directly. `wallet_594e` is useful as a benchmark and market-timing reference, not as the strategy definition.

Keep these sleeves separate:

| Sleeve | In-Scope Buckets | Side Logic | Required Weather Evidence | Purpose |
|---|---|---|---|---|
| `d0_dead_bucket_no` | Exact or range buckets | BUY NO only | Observed running max is already outside the bucket, usually above the bucket upper bound | Tests our D-0 bucket-elimination rule, with 594e as a benchmark |
| `d0_tail_threshold_lock` | `>=` and `<=` threshold buckets only | BUY YES or BUY NO depending on threshold direction | Observed running max already locks one side, or remaining-cross probability makes the opposite side nearly dead late in the local day | Tests high-confidence tail-end threshold behavior separately from exact/range buckets |
| `d0_nowcast_tail` | `>=`, `<=`, or outermost exact/range buckets only | YES or NO | Running max plus remaining-day crossing probability supports the side before the market fully reprices | Tests whether the nowcast can find pre-lock entries instead of 98-99c confirmations |

Do not mix arbitrary mid-distribution buckets into the D-0 running-max sleeve. For threshold contracts, require `bucket_shape in {upper_tail_threshold, lower_tail_threshold}`. For exact/range contracts, allow them only when they are already dead/impossible by observed running max or are explicitly tagged as outer-tail candidates by bucket bounds and forecast distribution. A running max inside an exact/range bucket is not a D-0 YES lock; it remains vulnerable to later overrun.

Backtest variants:

| Variant | Trigger | Entry Price | Question Answered |
|---|---|---|---|
| `running_max_only` | Any D-0 market candidate that passes the weather evidence rule, whether or not 594e traded | Nearest executable market price from BBO/snapshot | Does our weather-first rule stand alone? |
| `pre_lock_only` | Weather-first candidates first observable before 95c, 98c, and 99c cutoffs | Nearest executable market price at first observable timestamp | Can our strategy find the edge before it becomes tiny-yield confirmation? |
| `wallet_plus_running_max` | `wallet_594e` D-0 target-sleeve trades that also pass our weather evidence rule at or before first wallet entry | Wallet cost-weighted entry or nearest executable market price | Does wallet participation add timing/selectivity after our weather rule already exists? |
| `wallet_only_594e_d0` | All `wallet_594e` D-0 target-sleeve trades | Wallet cost-weighted entry | Diagnostic baseline only: what did the wallet pattern do without our weather filter? |

Settlement and PF rules:

- Resolve every simulated trade against finalized WU daily max for the city-local market date.
- BUY YES wins if final WU max satisfies the contract; BUY NO wins if it does not.
- Cost is `shares * entry_price`; gross profit on wins is `shares * (1 - entry_price)`; gross loss on losers is `shares * entry_price`.
- Report PF as `gross_profit / abs(gross_loss)`, plus ROI, win rate, net P&L, average yield, max loss, and tail-loss clusters.
- Report separately by side, bucket shape, price band, city, local hour, observation source, and whether `wallet_594e` participated.

## Model Boundary

WU intraday observations are D-0 observed-state inputs, not training updates for the existing daily OLS/XGB models. Do not use current-day partial WU observations to retrain, mutate, warm-start, overwrite, or bias-adjust OLS/XGB model weights. The existing daily models remain trained against finalized WU daily max labels.

After enough station-local intraday snapshots are logged, evaluate a separate D-0 nowcast/calibration layer that conditions on observed running max, local time remaining, latest observation age, forecast-panel context, and seasonality to predict final WU daily max or `final_wu_max - observed_running_max`. That later layer may feed `remaining_cross_prob`, but it must be no-lookahead, replay-time aware, and benchmarked against the simpler empirical-delta baseline before adoption.

## Open Questions

1. Does WU `observations/historical.json` return current-date intraday observations before final settlement?
2. How stale are same-day WU observations for US and international stations during active market hours?
3. Does WU use the same airport station identifiers as `config.CITIES[city]["primary_station"]` for every watched city?
4. For international cities with no reliable WU intraday feed, can global METAR cover the configured `primary_station`?
5. How large is the source bias: WU intraday vs METAR/IEM/NWS/Open-Meteo running max by city and local hour?
6. Which D-0 tail candidates would have been visible before 594e paid 98-99c?
7. After enough intraday snapshots exist, does a separate D-0 nowcast/calibration model improve `remaining_cross_prob` versus empirical deltas without introducing lookahead?

## Task 1: Test Same-Day WU Intraday Availability

**Files:** research-only script/report if needed; no live runtime changes.

- [ ] Probe WU historical observations for the current date for a small station set: at minimum one US city, one European city, one Asian city, and one city with recent wallet activity.
- [ ] Derive WU `startDate` and `endDate` from each city/station local timezone; never use UTC date as the D-0 selector.
- [ ] Use a standalone research probe or helper that preserves WU observation timestamps; the current daily collector returns only max temp and observation count.
- [ ] Parse `valid_time_gmt` from each WU observation as epoch seconds for latest-observation age; if that field is absent, report sanitized sample keys and stop rather than guessing.
- [ ] Record whether WU returns observations before the day is complete, the latest UTC and city-local observation timestamp, count, max temp so far, units, and HTTP/API failure mode.
- [ ] Keep the probe quota-safe: cache by station/local date, avoid high-frequency all-city polling, limit the first research probe to <= 5 stations, and confirm WU call limits before any full-city sweep.
- [ ] Compare current-day WU max against `station_obs_hourly` for the same station/city where available.
- [ ] If KDAL continues to return HTTP 400, retry the same local-date probe with KDFW (`KDFW:9:US`) and compare against station observations before deciding whether Dallas needs a WU fallback or station mapping change.
- [ ] Label whether WU same-day can be trusted as `Tier 1` running max, or whether it is delayed enough that METAR must remain primary intraday.
- [ ] Save a dated note or report under `reports/` only if results change a decision; otherwise update this plan's status table.

Suggested probe columns:

| City | Station | Country | Local Date | Units | WU Status | Latest WU Obs | WU N Obs | WU Running Max | Fallback Source | Fallback Running Max | Decision |
|---|---|---|---|---|---|---|---:|---:|---|---:|---|

Initial same-day probe on 2026-05-08. This table is informational only: it did not yet include explicit city-local query dates, and the US probe occurred early in the KLGA local day. Repeat during each city's market-relevant afternoon window, roughly 14:00-20:00 local, before final Tier 1 classification.

| City | Station | Units | WU Status | Latest WU Obs | WU N Obs | WU Running Max | Initial Decision |
|---|---|---|---|---|---:|---:|---|
| NYC | KLGA | F | OK | 2026-05-08T04:51:00+00:00 | 1 | 54 | WU same-day works, but early probe had sparse observations |
| Dallas | KDAL | F | HTTP 400 | n/a | 0 | n/a | Need station/location mapping check before using WU intraday |
| London | EGLC | C | OK | 2026-05-08T05:20:00+00:00 | 13 | 11 | WU same-day works for this international station |
| Tokyo | RJTT | C | OK | 2026-05-08T04:30:00+00:00 | 28 | 26 | WU same-day works for this international station |
| Singapore | WSSS | C | OK | 2026-05-08T05:30:00+00:00 | 28 | 30 | WU same-day works for this international station |

Probe caveat: WU/Weather.com raw error messages can include the request URL and API key. Future probes must sanitize failures and report only station, status code, and failure class. Future probes must also display the city-local query date next to UTC observation timestamps to avoid UTC/local-day confusion. If any probe extends `collectors/wu_collector.py`, fix its raw exception logging first; otherwise keep the probe standalone and never print request URLs.

Pass criteria:

- Same-day WU returns non-empty observations for at least the active target cities during market-relevant local hours.
- Latest WU observation lag is small enough to affect live D-0 decisions: target <= 30 minutes for 30-minute feeds and <= 75 minutes for hourly airport feeds.
- WU max can be parsed in the native market unit and mapped to `city/date/station` without manual intervention.

Fail criteria:

- WU does not return current-date observations until after the day closes.
- Observation lag is too large to beat market repricing.
- Station identifiers or units cannot be mapped reliably.

## Task 2: Validate International Observation Coverage

**Files:** research-only script/report if needed; no live runtime changes.

- [ ] For each active international city, list `primary_station`, local timezone, WU country code availability, and whether METAR observations are available from `aviationweather.gov` for the configured ICAO.
- [ ] Compare global METAR running max versus Open-Meteo hourly proxy and WU daily settlement for recent resolved days.
- [ ] Flag cities where Open-Meteo proxy is the only available same-day source.
- [ ] Produce a source-confidence label per city: `wu_intraday_ready`, `metar_ready`, `open_meteo_proxy_only`, or `blocked_no_intraday_anchor`.

## Task 3: Define D-0 Tail Candidate Scoring Inputs

**Files:** planned analytics/report section only.

- [ ] Extend the wallet-intelligence D-0 watchlist schema conceptually with running max source, staleness, bucket state, and remaining crossing probability.
- [ ] Keep source-specific fields separate so WU, METAR, and Open-Meteo results are not blended silently.
- [ ] Require a confidence downgrade when running max comes from a proxy source or stale observation.
- [ ] Add optional wallet comparison fields: first seen timestamp, first entry price, cost-weighted price, notional, price band, escalation count, and whether 594e was early, concurrent, late confirmation, or absent.
- [ ] Add candidate class labels: `d0_dead_bucket_no`, `d0_tail_threshold_lock`, `d0_nowcast_tail`, `late_confirmation`, and `out_of_scope`.
- [ ] Add a minimum scoring contract: no candidate gets ranked without city-local market date, parsed bucket bounds, bucket shape, observed running max, observation source, observation age, market price/yield, and replay timestamp.
- [ ] Keep D-0 YES exceptions separate from the main 594e D-0 NO sleeve; do not let dust/hedge YES rows inflate a running-max strategy score.
- [ ] Add explicit confidence penalties for stale observations, proxy-only observations, station mismatches, missing market snapshots, and price bands where the remaining yield is too small.
- [ ] Add a no-lookahead replay plan that scores candidates at the timestamp they became observable, not after settlement.

## Task 4: Backtest D-0 Running-Max / Nowcast Sleeves With 594e Benchmark

**Files:** planned analytics/report section only.

- [ ] Before replay, query `station_obs_hourly` coverage for each target city/date/entry timestamp; report missing coverage before scoring PF.
- [ ] For weather-first candidates, reconstruct the first time our evidence rule could have fired; separately reconstruct 594e first entry time, price, bucket shape, and notional when the wallet participated.
- [ ] Parse bucket bounds and shape using existing wallet report helpers plus running-max bucket parsing; classify each trade as `d0_dead_bucket_no`, `d0_tail_threshold_lock`, `d0_nowcast_tail`, or out-of-scope.
- [ ] At first entry time, compute observed running max, remaining crossing probability, and market yield.
- [ ] Add checkpoint scoring at the earliest available market snapshot before the wallet entry where price was below 85c, 95c, 98c, and 99c, if snapshots exist.
- [ ] Record whether a trade was visible from weather evidence before the wallet's first entry, concurrent with wallet entry, after wallet entry, after market repricing, or with no wallet participation.
- [ ] If historical intraday observations are missing, label the source as proxy or unavailable; do not fill historical running max from settled WU daily max.
- [ ] Simulate `running_max_only`, `pre_lock_only`, `wallet_plus_running_max`, and `wallet_only_594e_d0` variants with identical settlement and PF math.
- [ ] Split outcomes by whether the candidate was detectable before 95c, 98c, and 99c.
- [ ] Report PF, ROI, win rate, net P&L, max loss, average yield, and miss/loss clusters by sleeve, side, bucket shape, source tier, city, local time, price band, and wallet participation.
- [ ] Compare `running_max_only` against `wallet_plus_running_max`; report whether wallet participation adds timing/selectivity beyond our weather rule.
- [ ] Compare `wallet_only_594e_d0` as a diagnostic baseline only; do not define success as matching wallet behavior.
- [ ] Reject promotion if PF comes only from 98-99c entries with poor ROI or from a tiny number of wins; require stable resolved sample by sleeve before any live discussion.

## Task 5: Later Evaluate Separate D-0 Nowcast Calibration

**Files:** future analytics/report only, after enough station-local intraday snapshots exist. Do not mutate existing OLS/XGB training.

- [ ] Define a logged snapshot schema with candidate timestamp, city, station, local date/time, source, observed running max, latest observation age, forecast-panel state, bucket lower bound, bucket upper bound, bucket state, market price/depth, and final WU daily max after settlement.
- [ ] Require no-lookahead replay: every feature must be available at the candidate timestamp, and final WU daily max is used only as the settled target.
- [ ] Benchmark against the current empirical-delta baseline (`final_wu_max - observed_running_max` by city/source/local hour) before trying learned models.
- [ ] If a learned nowcast is tested, keep it as a separate D-0 calibration layer that outputs final-max or remaining-delta probabilities; do not overwrite OLS/XGB probabilities or weights.
- [ ] Adopt only if it improves calibration and decision quality by source tier, city, local hour, and price band with enough resolved samples.

## Status Table

| Date | Update | Decision |
|---|---|---|
| 2026-05-08 | Created plan and made WU same-day intraday availability the first test. | Do not treat HRRR/NWP as running max; use observations for max-so-far and models only for remaining-day risk. |
| 2026-05-08 | Initial same-day WU probe returned current-date observations for KLGA, EGLC, RJTT, and WSSS; KDAL returned HTTP 400. | WU intraday is promising enough to test station coverage and staleness more broadly; keep METAR/Open-Meteo fallbacks until mapping and lag are proven. |
| 2026-05-08 | Added model-boundary rule and future separate D-0 nowcast-calibration task. | WU intraday does not retrain or mutate OLS/XGB; any learned D-0 layer is later, separate, no-lookahead, and benchmarked against empirical deltas. |
| 2026-05-08 | Audited plan for separate-worker execution and added concrete handoff guardrails. | Probe timestamp parsing, quota safety, KDAL/KDFW fallback, global METAR source, historical coverage checks, and replay source anchors are explicit. |
| 2026-05-08 | Added D-0 running-max/nowcast strategy backtest definition. | Backtest our weather-first variants, use `wallet_594e` only as a benchmark, and keep tail-threshold locks separate from exact/range dead-bucket NO. |
| 2026-05-08 | Reframed wallet analytics as external evidence and benchmark for our D-0 strategy. | The strategy is weather-first running-max/nowcast selection; wallet participation is optional comparison data, not a trigger requirement or copy rule. |
| 2026-05-08 | Implementation plan created for D-0 running-max nowcast research milestone. | Build weather-first scoring, replay, and reporting first; defer learned D-0 calibration until enough no-lookahead snapshots exist. |
| 2026-05-08 | Added regression, smoke, and E2E proof requirements to the D-0 implementation plan. | D-0 nowcast research is not complete until pure tests, report smoke, backtest smoke, and temp-DB E2E all pass. |
| 2026-05-08 | Added gated LIVE readiness, observability, and recurring analytics requirements. | D-0 nowcast can only move toward LIVE through research replay, daily shadow, paper-trade shadow, explicit approval, and a separate tiny-canary implementation plan. |
| 2026-05-08 | Tightened D-0 readiness gates with numeric replay and alert thresholds. | Require minimum settled evidence, PF/ROI thresholds, slice coverage, loser-cluster limits, source freshness, coverage, candidate-count, and shadow/replay performance alert bounds before any promotion discussion. |
| 2026-05-08 | Tightened daily shadow and paper-trade shadow promotion gates. | Daily shadow now requires 10 active market-days, dated `reports/` artifacts, complete D-0 fields, and zero stale-source critical alerts; paper shadow now requires 10 active market-days, 20 paper candidates/fills, executable snapshots, PF/ROI floors, and loss-cluster control. |
| 2026-05-08 | Tightened final docs wording for wallet benchmark and shadow gates. | Copy-trigger language now reads as benchmark-only timing, and shadow gates define explicit fill/no-fill outcomes plus source-age threshold breaches. |
| 2026-05-10 | Added dedicated D-0 shadow/paper benchmark ledger, dashboard monitor, and ops metrics path. | Benchmark writes first to `d0_shadow_*` tables only; existing `v2_orders mode='dry'` bridge is deferred until shadow/paper gates pass and operator approval is explicit. |
| 2026-05-11 | Planned dashboard tracking for D-0 running-max candidates, fills, no-fills, and recurring metrics. | Dashboard visibility must show all D-0 shadow decisions, not only paper-filled rows; no OMS dry bridge or live routing is included. |

## Non-Goals

- Do not route D-0 live BUYs from this research.
- Do not modify OMS/risk/execution policy.
- Do not replace WU daily settlement labels.
- Do not retrain or mutate OLS/XGB model weights with same-day partial WU observations.
- Do not merge WU, METAR, and Open-Meteo running max values without source labels and bias/staleness metadata.
