# Apr 22 Live-City Roster Review

Generated: 2026-04-21T21:20:01.621569+00:00
Epoch: 2026-04-07
Governance package: `reports/apr22_governance_package_20260421_211939.json`

## Governance Constraints

- Joint replay status: `NEEDS_WORK`. This review does not widen the live book or increase bankroll while replay concentration risk remains unresolved.
- Alpha-decay posture: `KEEP_HOLD_BASELINE`. Exit-path research does not justify roster churn by itself.
- US re-entry: `BLOCKED`. Keep the book INTL-only.
- D-2 posture: `SHADOW_ONLY`. Do not use D-2 strength as a live-add argument.
- Live-only evidence is still thin for `13/15` current live cities, so post-epoch dry remains the primary city-selection signal.

## Current Live Roster

| City | Alloc | Dry Trades | Dry Dates | Dry PF | Dry P&L | Dry YES / NO P&L | Live Trades | Live Dates | Live PF | Live P&L | Tier State |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|
| Chongqing | 14% | 44 | 14 | 1.95 | +176.30 | YES +0.00 / NO +176.30 | 7 | 3 | inf | +118.77 | suggested |
| Sao Paulo | 10% | 39 | 14 | 1.03 | +9.45 | YES +0.00 / NO +9.45 | 11 | 4 | 0.53 | -45.94 | suggested |
| Jakarta | 9% | 23 | 13 | 2.76 | +169.18 | YES +0.00 / NO +169.18 | 2 | 1 | inf | +13.45 | suggested |
| Singapore | 9% | 52 | 15 | 1.16 | +76.85 | YES -81.92 / NO +158.77 | 19 | 6 | 0.70 | -23.83 | suggested |
| Paris | 8% | 37 | 10 | 1.09 | +32.02 | YES +62.70 / NO -30.68 | 2 | 1 | inf | +15.15 | suggested |
| Munich | 7% | 37 | 13 | 1.53 | +126.74 | YES +0.00 / NO +126.74 | 3 | 1 | inf | +26.41 | suggested |
| Shanghai | 7% | 50 | 11 | 3.35 | +637.15 | YES +473.82 / NO +163.33 | 11 | 4 | 2.09 | +15.30 | suggested |
| Seoul | 6% | 48 | 12 | 0.83 | -35.31 | YES +0.00 / NO -35.31 | 14 | 5 | 1.08 | +8.31 | suggested |
| Tel Aviv | 6% | 55 | 15 | 1.00 | +1.98 | YES +51.12 / NO -49.14 | 1 | 1 | inf | +5.42 | held |
| Taipei | 5% | 57 | 12 | 3.45 | +1086.05 | YES +1077.47 / NO +8.58 | 33 | 10 | 1.68 | +69.43 | suggested |
| Ankara | 5% | 43 | 15 | 1.06 | +14.20 | YES +0.00 / NO +14.20 | 17 | 6 | 2.12 | +35.70 | suggested |
| Toronto | 5% | 47 | 12 | 1.69 | +299.44 | YES +234.06 / NO +65.38 | 9 | 5 | 0.99 | -0.23 | suggested |
| Chengdu | 4% | 35 | 11 | 1.24 | +44.01 | YES +0.00 / NO +44.01 | 8 | 4 | 1.24 | +9.95 | suggested |
| Istanbul | 3% | 65 | 16 | 2.72 | +571.60 | YES +511.78 / NO +59.82 | 34 | 11 | 0.79 | -19.11 | held |
| Shenzhen | 2% | 57 | 14 | 2.08 | +361.83 | YES +343.37 / NO +18.46 | 18 | 6 | 0.44 | -52.01 | suggested |

## Best Shadow Candidates

| City | Dry Trades | Dry Dates | Dry PF | Dry P&L | Dry YES / NO P&L | Tier Signal | Decision |
|---|---:|---:|---:|---:|---|---|---|
| Wellington | 30 | 10 | 1.53 | +67.67 | YES +0.00 / NO +67.67 | suggested | SWAP_FOR_SEOUL |
| Buenos Aires | 40 | 13 | 1.18 | +62.56 | YES +0.00 / NO +62.56 | held | NOT_CLEARLY_BETTER |
| Milan | 24 | 11 | 0.96 | -9.13 | YES +0.00 / NO -9.13 | held | NOT_CLEARLY_BETTER |
| Hong Kong | 44 | 15 | 0.91 | -26.70 | YES -36.14 / NO +9.44 | demoted | NOT_CLEARLY_BETTER |
| Tokyo | 43 | 13 | 0.91 | -35.29 | YES +0.00 / NO -35.29 | suggested | NOT_CLEARLY_BETTER |
| Helsinki | 28 | 12 | 0.77 | -86.65 | YES +0.00 / NO -86.65 | held | NOT_CLEARLY_BETTER |
| Warsaw | 26 | 12 | 0.75 | -85.80 | YES +0.00 / NO -85.80 | held | NOT_CLEARLY_BETTER |
| Wuhan | 47 | 14 | 0.65 | -270.25 | YES -281.77 / NO +11.52 | killed | NOT_CLEARLY_BETTER |

## Decision

- Review outcome: `TARGETED_SWAP`.
- Swap `Seoul` out for `Wellington` at `6%`. Seoul is decision-grade but sub-baseline (PF 0.83, P&L -35.31), while Wellington is decision-grade and materially stronger (PF 1.53, P&L +67.67).
- Keep every other current live city unchanged. The evidence does not support a broader re-rank while joint replay remains below its governance gate.
- Do not add US cities and do not promote D-2-driven candidates into the live roster from this review.

## Recommended Live Roster

- Chongqing: 14%
- Sao Paulo: 10%
- Jakarta: 9%
- Singapore: 9%
- Paris: 8%
- Munich: 7%
- Shanghai: 7%
- Tel Aviv: 6%
- Wellington: 6%
- Ankara: 5%
- Taipei: 5%
- Toronto: 5%
- Chengdu: 4%
- Istanbul: 3%
- Shenzhen: 2%

## Concentration Notes

- Taipei contributes +1086.05 of current live-roster dry P&L (30.4% of total).
- Shanghai contributes +637.15 of current live-roster dry P&L (17.8% of total).
- Istanbul contributes +571.60 of current live-roster dry P&L (16.0% of total).
