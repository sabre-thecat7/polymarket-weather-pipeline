# XGB vs OLS Shadow Comparison — Segmented Results

**Date**: 2026-04-18T17:48Z
**Records with both signals**: 799

| Segment | N | OLS MAE | XGB MAE | MAE Δ | OLS WR | XGB WR | WR Δ | Agree% |
|---------|---|---------|---------|-------|--------|--------|------|--------|
| Overall | 799 | 2.42 | 1.69 | -0.73 | 73.3% | 71.0% | -2.4% | 87% |
| INTL | 677 | 2.12 | 1.71 | -0.41 | 74.9% | 72.8% | -2.1% | 88% |
| US | 122 | 4.06 | 1.57 | -2.49 | 64.8% | 60.6% | -4.2% | 85% |
| Tier: core 10-50c | 17 | 2.92 | 2.11 | -0.81 | 58.8% | 53.3% | -5.5% | 88% |
| Tier: mid 50-70c | 265 | 2.44 | 1.59 | -0.85 | 64.2% | 62.4% | -1.7% | 92% |
| Tier: expensive 70-85c | 443 | 2.33 | 1.73 | -0.60 | 76.5% | 74.8% | -1.7% | 87% |
| Tier: very_exp 85c+ | 74 | 2.77 | 1.69 | -1.08 | 90.5% | 87.0% | -3.5% | 73% |
| Edge: 7-10% | 165 | 2.25 | 1.75 | -0.50 | 83.0% | 80.7% | -2.3% | 82% |
| Edge: 10-15% | 185 | 2.26 | 1.83 | -0.42 | 78.9% | 75.6% | -3.3% | 84% |
| Edge: 15%+ | 449 | 2.55 | 1.61 | -0.94 | 67.5% | 65.9% | -1.6% | 91% |

## Top 10 Cities Where XGB Beats OLS (negative MAE delta)

| City | N | XGB-OLS MAE Δ |
|------|---|---------------|
| Dallas | 13 | -5.19 |
| Austin | 18 | -3.80 |
| San Francisco | 27 | -3.63 |
| Taipei | 35 | -2.54 |
| Wellington | 26 | -2.54 |
| Busan | 9 | -2.53 |
| Seattle | 16 | -2.47 |
| Hong Kong | 28 | -1.48 |
| Helsinki | 8 | -1.40 |
| Buenos Aires | 28 | -1.39 |

## Bottom 10 Cities Where OLS Beats XGB

| City | N | XGB-OLS MAE Δ |
|------|---|---------------|
| Mexico City | 5 | +0.24 |
| Wuhan | 17 | +0.43 |
| Warsaw | 18 | +0.58 |
| Panama City | 6 | +0.60 |
| Jakarta | 12 | +0.62 |
| Madrid | 12 | +0.62 |
| Seoul | 38 | +0.65 |
| Munich | 26 | +0.79 |
| Chengdu | 21 | +0.88 |
| Lucknow | 31 | +1.22 |
