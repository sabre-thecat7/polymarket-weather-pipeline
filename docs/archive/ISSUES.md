# Known Issues & Technical Debt

> Updated: 2026-03-24
> Source: Health check, audit, codebase review

---

## Active Issues

### HIGH — Affect trading or data quality

| # | Issue | File | Impact | Fix |
|---|---|---|---|---|
| I1 | **V1 budget violations on V2 $1K bankroll** | health_check.py | V1 health check reports budget violations because it still uses old $10K city allocations against $1K bankroll. False positives. | Update health_check to use current BANKROLL or ignore V1 violations post-V2 |
| I2 | **Slippage data not populating** | v2/oms.py | REST /book fallback just deployed. Need to verify next signal cycle produces `simulated_fill_price`. If REST also returns empty books, slippage will remain null. | Monitor next cycle. May need to accept that thin weather markets have no book data. |
| I3 | **DB at 6.9 GB** | data/ | market_snapshots = 9M rows, growing ~500K/day. DB will hit 10GB within a week. | DB archival script needed (Wave 8 #35). Archive snapshots >7 days. |
| I4 | **13 Mar 23 SL positions remain closed** | v2_positions | These were past-peak SL exits — actually valid behavior for Mar 23. But SL is now disabled. These won't match future analysis if we compare pre/post SL data. | Leave as-is. Note in analysis: "13 positions closed by SL on Mar 23 before SL removal." |
| I5 | **60 V1 live positions pending redemption** | trading/redeem.py | V1 winning positions need CTF redemption. Not blocking V2 but represents uncollected capital. | `python -m trading.redeem --execute` |
| I6 | **Obs data stale for 11 cities** | Redis/collectors | NYC, Chicago, Dallas etc. showing stale station obs in Redis. Sync bridge should refresh but may have gaps. | Check sync bridge cycle. May need manual hydrate. |
| I7 | **D-1 over-deployed ($754 > $383 budget)** | v2/signal_engine.py | Existing D-1 positions exceed the new 40% cap. New D-1 signals blocked until positions resolve. Expected behavior — will clear as Mar 24 positions resolve. | Self-resolving. Monitor. |

### MEDIUM — Technical debt

| # | Issue | File | Impact | Fix |
|---|---|---|---|---|
| I8 | **5 pre-existing test failures** | tests/test_v2.py | TestSignalEngine tests fail on MIN_EDGE[48] (D-2 killed), debounce timing, and full pipeline mock. Not related to production code. | Fix test expectations to match current config. Low priority. |
| I9 | **V1 live equity snapshot stale (9431 min)** | trading/equity.py | V1 live mode not running. Equity snapshot not updating. | Expected — V1 live is off. Clear the warning or disable check. |
| I10 | **Backtester US_CITIES was hardcoded** | scripts/backtester.py | Fixed this session to derive from config. But `ALL_CITIES` still comes from `config.CITIES.keys()` which includes 10 non-trading cities. | Backtester should filter to `trade_enabled=True` cities only. |
| I11 | **XGB backtest results mixed with OLS in backtest_results** | scripts/backtester.py | No `model_type` column — can't distinguish OLS vs XGB runs. | Add `model_type` column to `backtest_results` table. |
| I12 | **clob_ws.py in-memory book grows unbounded** | v2/clob_ws.py | Resolved/inactive token books stay in `self._books` dict. ~200KB max — negligible but should clean up. | Add periodic cleanup: remove books for tokens not in `pm:tokens:active`. |
| I13 | **position_manager.check_price_resolution log says "stop losses"** | v2/position_manager.py | Exception handler says "Failed to check stop losses" but method was renamed. Cosmetic. | Update log message. |
| I14 | **Dashboard doesn't show Available budget** | static/dashboard.html | Removed Available line when adding D-0/D-1 split. Should still show total available. | Re-add Available = max_portfolio - deployed. |

### LOW — Nice to have

| # | Issue | File | Impact | Fix |
|---|---|---|---|---|
| I15 | **No log rotation** | logs/ | v2_error.log grows without rotation. Currently small but will grow. | Wave 8 #35 — logrotate config or Python rotating handler. |
| I16 | **No dashboard launchd plist** | static/ | Dashboard must be manually started after reboot. | Wave 8 #35 — create com.polymarket.dashboard.plist. |
| I17 | **DST transition untested** | v2/signal_engine.py | EU cities switch Mar 28-29. Timezone handling should be correct (uses ZoneInfo) but untested. | Verify h2p calculations for EU cities after Mar 29. |
| I18 | **market_snapshots bucket_label mismatch** | models/signals.py | `_short_label()` does string matching to convert full question text to short labels. Fragile if Polymarket changes question format. | Add unit test for `_short_label()` with current format samples. |
| I19 | **REST /book known staleness issue** | v2/oms.py | GitHub #180: Polymarket REST /book can serve stale data. The fallback may get outdated book snapshots. | Accept the risk. WS is primary, REST is best-effort fallback. |
| I20 | **Conformal prediction not yet prototyped** | models/ | Fixed `residual_std` means suboptimal sizing. MAPIE prototype would take 1 day. | Backlog — after #34 validation. |

---

## Resolved This Session

| Issue | Resolution |
|---|---|
| SL 30% destroying value | Removed entirely. Backtested on 5.5M snapshots: every variant negative. |
| D-1 blocking D-0 budget | 60/40 budget split implemented. |
| Position resolver only used WU | Added Polymarket WS + price resolution (≥97%). |
| No order book depth | #31b: L2 WebSocket + REST fallback + book walk fill simulation. |
| Mode isolation missing | v2_positions.mode column, all layers scoped. |
| Budget not freed on close | _load_deployed_capital JOINs to positions, excludes closed. |
| H2P timezone leak (Wellington D+2) | h2p > 36 gate, per-city peak hour check. |
| Dashboard missing budget/slippage | Added deployed, D-0/D-1 split, slippage %, resolution badges. |
