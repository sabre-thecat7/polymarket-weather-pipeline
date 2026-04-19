# Post-Epoch Lead Horizon Review

Date: 2026-04-18
Resolved window: 2026-04-07..2026-04-17 (11 resolved dates)
Source: latest deduped OLS `v2_signals` rows joined to `weather.wu_daily` through `db_router.get_conn("trading")`

Method:
- Use one latest signal per `(city, market_date, lead_hours, bucket, side, signal_source)`.
- Score forecast quality from `posterior_mean` versus `wu_daily.max_temp`.
- Score market versus model calibration from emitted signal rows using `our_prob` and `mkt_prob` against the realized bucket outcome.
- Score flat-stake economics from emitted signal prices only; this is a signal-quality proxy, not executed OMS P&L.

Caveats:
- D-0 and D-2 are shadow sleeves, so this is not live realized P&L.
- `backtest_results` stops at 2026-04-04 in this workspace, so it cannot answer the current post-epoch D-0/D-1/D-2 question.
- Market comparison here uses `mkt_prob` captured at signal time, which is the right post-epoch source for current routing decisions.

## Forecast Accuracy By Region x Lead

| Region | Lead | Events | Dates | MAE | Avg posterior std |
|---|---:|---:|---:|---:|---:|
| INTL | 0 | 283 | 11 | 1.83 | 1.35 |
| INTL | 24 | 261 | 11 | 2.10 | 1.59 |
| INTL | 48 | 188 | 10 | 3.39 | 1.44 |
| US | 0 | 80 | 11 | 3.75 | 2.21 |
| US | 24 | 69 | 11 | 3.81 | 2.51 |
| US | 48 | 33 | 10 | 5.12 | 3.23 |

Takeaway: D-1 is not globally bad. INTL D-1 remains reasonably accurate. US is materially worse than INTL at every lead, and US D-2 has the highest raw error.

## Signal Economics And Calibration By Region x Lead

| Region | Lead | Signals | Dates | Flat PnL | PF | WR | Avg entry | Breakeven gap | Model Brier | Market Brier | Mkt - Model |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| INTL | 0 | 1024 | 11 | +28.96 | 1.22 | 56.0% | 53.1% | +2.8 pts | 0.1855 | 0.1375 | -0.0480 |
| INTL | 24 | 968 | 11 | +35.29 | 1.24 | 63.0% | 59.4% | +3.6 pts | 0.1842 | 0.1612 | -0.0230 |
| INTL | 48 | 1007 | 10 | +67.78 | 1.64 | 66.6% | 59.9% | +6.7 pts | 0.1282 | 0.1255 | -0.0027 |
| US | 0 | 268 | 11 | +0.90 | 1.03 | 59.7% | 59.4% | +0.3 pts | 0.1886 | 0.1204 | -0.0682 |
| US | 24 | 201 | 11 | -5.78 | 0.85 | 53.7% | 56.6% | -2.9 pts | 0.2582 | 0.1798 | -0.0784 |
| US | 48 | 127 | 10 | +13.41 | 1.99 | 70.1% | 59.5% | +10.6 pts | 0.1466 | 0.1522 | +0.0057 |

Takeaways:
- The weakest live-relevant sleeve is US D-1, not D-1 broadly.
- Market calibration beats model calibration on every slice except D-2, and the market advantage is largest in US D-1.
- D-2 looks strongest economically in shadow, especially on NO, but it is still shadow-only and not ready to drive live routing.

## Side Breakdown Highlights

| Segment | Signals | Dates | Flat PnL | PF | WR | Avg entry | Breakeven gap |
|---|---:|---:|---:|---:|---:|---:|---:|
| INTL D-1 NO | 791 | 11 | +35.16 | 1.27 | 74.8% | 70.4% | +4.4 pts |
| INTL D-1 YES | 177 | 11 | +0.13 | 1.01 | 10.2% | 10.1% | +0.1 pts |
| US D-1 NO | 162 | 11 | -5.65 | 0.84 | 63.6% | 67.1% | -3.5 pts |
| US D-1 YES | 39 | 8 | -0.13 | 0.96 | 12.8% | 13.2% | -0.3 pts |
| INTL D-2 NO | 774 | 10 | +71.21 | 1.82 | 84.0% | 74.8% | +9.2 pts |
| US D-2 NO | 104 | 10 | +11.72 | 1.94 | 81.7% | 70.5% | +11.3 pts |

Wilson break-even checks:
- INTL D-0 NO, INTL D-1 NO, INTL D-2 NO, and US D-2 NO are above break-even with 95% Wilson lower bounds above average entry price.
- US D-1 NO is the only large sleeve here that is clearly negative on flat PnL and below break-even on the point estimate, but its Wilson interval still overlaps break-even. Treat it as strong governance evidence, not a final hard-kill proof.
- US D-1 YES has only 8 resolved dates and remains monitor-grade only.

## Conclusions

1. D-1 is not the structural problem. INTL D-1 remains positive on both forecast quality and flat-stake signal economics.
2. US D-1 is the problem sleeve. It has the worst live-relevant economics and the largest market-over-model calibration gap.
3. The market is doing a better job than the model in US D-1, especially on NO. That means the miss is not only direction selection; it is probability calibration versus current market information.
4. D-2 is promising in shadow, especially on NO, but it should stay research-only until it has execution-path evidence and bankroll-aware replay support.
5. Governance implication: keep live INTL-only, do not re-enable US directional routing, and extend the Apr 22 scorecard from region x side to region x lead x side.

## Apr 22 Actions Suggested By This Review

1. Keep US directional out of live routing through the Apr 22 governance review.
2. Add region x lead x side scoring to the governance package, not just region x side.
3. Use US D-1 NO as the main candidate for future routing suppression if the next review keeps it below breakeven.
4. Do not broadly cut D-1. INTL D-1 remains part of the baseline PF path.
5. Treat D-2 as a shadow research sleeve to validate further, not as an immediate live expansion path.