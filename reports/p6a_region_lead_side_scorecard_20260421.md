# P6a Region x Lead x Side Scorecard

Date: 2026-04-21
Clean-slate epoch: 2026-04-07
Primary source: latest deduped OLS `v2_signals` rows joined to `wu_daily` actuals through `db_router.get_conn("trading")`
Execution reference: closed dry `v2_positions` joined to `v2_orders` (routed D-1 only)

Method:
- Use one latest signal per `(city, market_date, lead_hours, bucket, side, signal_source)`.
- Score flat-stake signal economics from emitted `mkt_prob`; this is the correct cross-lead governance view because D-0/D-2 remain shadow sleeves.
- Keep executed dry positions as a separate D-1 reference so routing decisions are not made from flat-stake proxies alone.
- Data reliability gates follow the Apr 22 governance rules: 6+ dates and 30+ signals for segment commentary, 10+ dates and 100+ signals for kill/promote candidates.

Post-epoch resolved window: 2026-04-07..2026-04-20 (14 resolved dates, 4919 deduped signal rows)
Legacy reference window: 2026-03-12..2026-04-04 (24 resolved dates, 5993 deduped signal rows)

## Post-Epoch Region x Lead Summary

| Region | Lead | Signals | Dates | Flat PnL | PF | WR | Mkt - Model | Gate |
|---|---|---|---|---|---|---|---|---|
| INTL | D-0 | 1316 | 14 | +40.49 | 1.24 | 56.2% | -0.0450 | PROMOTE CANDIDATE |
| INTL | D-1 | 1249 | 14 | +42.50 | 1.22 | 63.1% | -0.0246 | PROMOTE CANDIDATE |
| INTL | D-2 | 1560 | 13 | +110.37 | 1.70 | 67.7% | -0.0001 | PROMOTE CANDIDATE |
| US | D-0 | 336 | 14 | +0.75 | 1.02 | 59.8% | -0.0644 | POSITIVE / HOLD |
| US | D-1 | 270 | 14 | -3.68 | 0.93 | 56.7% | -0.0682 | NEGATIVE / CI OVERLAPS |
| US | D-2 | 188 | 13 | +15.91 | 1.82 | 66.5% | -0.0010 | PROMOTE CANDIDATE |

## Post-Epoch Region x Lead x Side Detail

| Region | Lead | Side | Signals | Dates | Flat PnL | PF | WR | Avg entry | Breakeven gap | Wilson95 | Mkt - Model | Gate |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| INTL | D-0 | NO | 962 | 14 | +44.54 | 1.34 | 70.3% | 65.6% | +4.6 pts | 67.3-73.1% | -0.0529 | PROMOTE CANDIDATE |
| INTL | D-0 | YES | 354 | 14 | -4.06 | 0.89 | 17.8% | 18.9% | -1.1 pts | 14.2-22.1% | -0.0236 | NEGATIVE / CI OVERLAPS |
| INTL | D-1 | NO | 1024 | 14 | +42.05 | 1.24 | 74.7% | 70.6% | +4.1 pts | 72.0-77.3% | -0.0255 | PROMOTE CANDIDATE |
| INTL | D-1 | YES | 225 | 14 | +0.46 | 1.03 | 10.2% | 10.0% | +0.2 pts | 6.9-14.9% | -0.0209 | POSITIVE / HOLD |
| INTL | D-2 | NO | 1220 | 13 | +116.94 | 1.88 | 84.6% | 75.0% | +9.6 pts | 82.5-86.5% | +0.0066 | PROMOTE CANDIDATE |
| INTL | D-2 | YES | 340 | 13 | -6.57 | 0.73 | 7.1% | 9.0% | -1.9 pts | 4.8-10.3% | -0.0241 | NEGATIVE / CI OVERLAPS |
| US | D-0 | NO | 272 | 14 | +1.28 | 1.03 | 68.4% | 67.9% | +0.5 pts | 62.6-73.6% | -0.0697 | POSITIVE / HOLD |
| US | D-0 | YES | 64 | 13 | -0.52 | 0.91 | 23.4% | 24.3% | -0.8 pts | 14.7-35.1% | -0.0417 | MONITOR |
| US | D-1 | NO | 220 | 14 | -3.71 | 0.92 | 66.4% | 68.0% | -1.7 pts | 59.9-72.3% | -0.0724 | NEGATIVE / CI OVERLAPS |
| US | D-1 | YES | 50 | 11 | +0.03 | 1.01 | 14.0% | 13.9% | +0.1 pts | 7.0-26.2% | -0.0500 | MONITOR |
| US | D-2 | NO | 146 | 13 | +14.89 | 1.89 | 82.2% | 72.0% | +10.2 pts | 75.2-87.5% | +0.0013 | PROMOTE CANDIDATE |
| US | D-2 | YES | 42 | 9 | +1.02 | 1.37 | 11.9% | 9.5% | +2.4 pts | 5.2-25.0% | -0.0093 | MONITOR |

## Post-Epoch Dry Execution Reference

| Region | Lead | Side | Trades | Dates | Realized PnL | PF | WR | Avg entry | ROI |
|---|---|---|---|---|---|---|---|---|---|
| INTL | D-1 | NO | 974 | 16 | +652.64 | 1.09 | 76.6% | 73.5% | 2.2% |
| INTL | D-1 | YES | 144 | 15 | +2377.80 | 2.08 | 20.1% | 9.8% | 91.8% |
| US | D-1 | NO | 168 | 15 | -277.10 | 0.84 | 69.0% | 72.0% | -4.7% |
| US | D-1 | YES | 38 | 10 | -535.39 | 0.18 | 10.5% | 14.6% | -78.9% |

## Legacy Reference

| Region | Lead | Side | Signals | Dates | Flat PnL | PF | WR | Avg entry | Breakeven gap | Wilson95 | Mkt - Model | Gate |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| INTL | D-0 | NO | 1421 | 22 | +104.69 | 1.66 | 73.3% | 65.9% | +7.4 pts | 70.9-75.5% | -0.0720 | PROMOTE CANDIDATE |
| INTL | D-0 | YES | 866 | 22 | -3.07 | 0.96 | 20.3% | 20.7% | -0.4 pts | 17.8-23.1% | -0.1490 | NEGATIVE / CI OVERLAPS |
| INTL | D-1 | NO | 1228 | 23 | +44.67 | 1.24 | 76.7% | 73.1% | +3.6 pts | 74.3-79.0% | -0.0331 | PROMOTE CANDIDATE |
| INTL | D-1 | YES | 617 | 20 | -1.66 | 0.97 | 11.3% | 11.6% | -0.3 pts | 9.1-14.1% | -0.0638 | NEGATIVE / CI OVERLAPS |
| US | D-0 | NO | 644 | 23 | +51.93 | 1.99 | 73.3% | 65.2% | +8.1 pts | 69.7-76.6% | -0.1066 | PROMOTE CANDIDATE |
| US | D-0 | YES | 462 | 23 | +5.13 | 1.17 | 17.1% | 16.0% | +1.1 pts | 13.9-20.8% | -0.1024 | POSITIVE / HOLD |
| US | D-1 | NO | 491 | 23 | +19.34 | 1.26 | 75.4% | 71.4% | +3.9 pts | 71.4-79.0% | -0.0304 | POSITIVE / HOLD |
| US | D-1 | YES | 264 | 23 | +6.68 | 1.30 | 15.2% | 12.6% | +2.5 pts | 11.3-20.0% | -0.0329 | POSITIVE / HOLD |

## Findings

1. US D-1 NO remains the weakest decision-grade NO sleeve: 220 signals across 14 dates, flat PnL -3.71, PF 0.92, WR 66.4%, avg entry 68.0%, Wilson95 59.9-72.3%. Evidence is strong enough for shadow telemetry, but not yet kill-grade because the interval still overlaps break-even.
2. INTL D-1 NO stays positive and decision-grade: flat PnL +42.05, PF 1.24, WR 74.7%, avg entry 70.6%. Do not broaden D-1 suppression beyond the US D-1 candidate lane.
3. INTL D-2 NO is the strongest shadow sleeve in the current scorecard: flat PnL +116.94, PF 1.88, WR 84.6%. Keep it research-only until execution-path evidence exists.
4. US D-1 YES is still monitor-only: 50 signals across 11 dates, flat PnL +0.03, PF 1.01.
5. Executed dry D-1 reference agrees with the signal scorecard for US D-1 NO: 168 closed dry trades across 15 dates, realized PnL -277.10, PF 0.84, ROI -4.7%.
