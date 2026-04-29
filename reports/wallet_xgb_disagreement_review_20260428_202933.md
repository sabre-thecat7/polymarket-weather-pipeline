# Wallet XGB Disagreement Review

- Generated: 2026-04-28T20:29:33.526248+00:00
- Wallet: `0x5f211a24da4c005d9438a1ea269673b85ed0b376`
- Signal source: `xgb`
- Trade window: 2026-04-29 to 2026-04-29

## Summary

| Metric | Value |
|---|---|
| Public trades loaded | 3100 |
| Parseable highest-temp BUY YES trades | 2588 |
| Signal groups | 56 |
| Matched signal groups | 48 |
| Trades with signal group | 1697 |
| Exact signal matches | 1493 |
| Exact match share | 57.7% |
| Aligned exact share | 20.4% |
| Diverging signal groups | 32 |
| Resolved signal groups | 0 |
| Pending signal groups | 48 |
| Resolved trader trades | 0 |
| Trader win share | - |
| Approx public-entry P&L | - |

## Verdict Breakdown

| Name | Count |
|---|---|
| other_signal_bucket | 1188 |
| no_signal_group | 891 |
| no_exact_signal | 204 |
| best_edge | 133 |
| most_likely | 99 |
| both | 73 |

## Cluster Breakdown

| Name | Count |
|---|---|
| disagrees_with_xgb | 22 |
| adjacent_most_likely | 7 |
| cluster_contains_both | 3 |
| dominant_best_edge | 3 |
| adjacent_both | 3 |
| dominant_most_likely | 3 |
| adjacent_best_edge | 3 |
| dominant_both | 3 |
| cluster_contains_most_likely | 1 |

## Research Take

- Exact matched buys are more edge-like (206/1493, 13.8%) than pure most-likely-like (172/1493, 11.5%).
- INSUFFICIENT DATA - 0 resolved trader trades in matched signal groups, need 30+ before outcome conclusions.
- Use disagreement rows as a settlement watchlist: if they win after WU actuals land, investigate forecast-input superiority; if not, treat the edge as execution/selection.

## Disagreement Queue

| City | Date | Lead | Trades | Trader Buckets | Cluster | Most Likely | Best YES Edge | Actual | Trader Win |
|---|---|---|---|---|---|---|---|---|---|
| Wellington | 2026-04-29 | D-1 | 133 | 16°C (71), 17°C (41), 19°C (12), 20°C (3), 18°C (3) | disagrees_with_xgb | 18°C (49.3% / edge 17.8%) | 19°C (25.8% / edge 18.8%) | pending | - |
| Moscow | 2026-04-29 | D-1 | 102 | 8°C (48), 7°C (23), ≥9°C (10), 6°C (9), 2°C (6) | disagrees_with_xgb | 4°C (23.2% / edge -23.8%) | 3°C (20.2% / edge 9.2%) | pending | - |
| Lucknow | 2026-04-29 | D-1 | 86 | 39°C (47), 38°C (17), 40°C (17), ≤37°C (5) | adjacent_best_edge | ≤37°C (13.8% / edge -61.2%) | 40°C (13.8% / edge 11.7%) | pending | - |
| Beijing | 2026-04-29 | D-1 | 75 | 28°C (22), 26°C (14), 22°C (12), 27°C (10), ≤21°C (9) | disagrees_with_xgb | 26°C (15.2% / edge -13.3%) | 22°C (10.7% / edge 8.6%) | pending | - |
| Milan | 2026-04-29 | D-1 | 62 | 25°C (20), ≥26°C (19), 23°C (12), 24°C (11) | adjacent_most_likely | 24°C (15.3% / edge 8.8%) | 20°C (13.3% / edge 11.2%) | pending | - |
| Seoul | 2026-04-29 | D-1 | 61 | 15°C (27), 14°C (10), 16°C (9), 17°C (7), 13°C (3) | disagrees_with_xgb | 18°C (16.7% / edge -11.8%) | 13°C (11.2% / edge -8.1%) | pending | - |
| Kuala Lumpur | 2026-04-29 | D-1 | 61 | 34°C (21), 31°C (15), 36°C (9), 33°C (8), 37°C (5) | disagrees_with_xgb | ≤28°C (18.4% / edge -31.6%) | 32°C (15.3% / edge 8.8%) | pending | - |
| Guangzhou | 2026-04-29 | D-1 | 56 | ≥26°C (30), 22°C (12), 24°C (9), 23°C (4), 21°C (1) | disagrees_with_xgb | 24°C (24.3% / edge 9.3%) | 24°C (24.3% / edge 9.3%) | pending | - |
| Shanghai | 2026-04-29 | D-1 | 55 | ≤12°C (24), 13°C (10), 16°C (10), 14°C (7), 15°C (4) | disagrees_with_xgb | 15°C (27.7% / edge 16.2%) | 15°C (27.7% / edge 16.2%) | pending | - |
| Warsaw | 2026-04-29 | D-1 | 48 | 12°C (25), 11°C (8), 7°C (8), 9°C (4), 13°C (2) | disagrees_with_xgb | 10°C (32.8% / edge 8.3%) | 8°C (20.2% / edge 11.7%) | pending | - |
| Madrid | 2026-04-29 | D-1 | 45 | 17°C (17), 21°C (7), 20°C (6), 22°C (4), 16°C (4) | adjacent_most_likely | 18°C (32.0% / edge 11.5%) | 21°C (18.5% / edge 14.6%) | pending | - |
| Helsinki | 2026-04-29 | D-1 | 44 | 12°C (11), 7°C (10), 11°C (8), 13°C (6), 8°C (5) | adjacent_best_edge | 9°C (33.1% / edge 11.6%) | 11°C (28.2% / edge 12.2%) | pending | - |
| Miami | 2026-04-29 | D-1 | 41 | 90-91 (12), 88-89 (11), ≥92 (9), 82-83 (6), 86-87 (3) | disagrees_with_xgb | 82-83 (19.0% / edge 13.5%) | 82-83 (19.0% / edge 13.5%) | pending | - |
| Austin | 2026-04-29 | D-1 | 37 | ≥90 (23), 88-89 (8), 84-85 (3), 86-87 (2), 82-83 (1) | disagrees_with_xgb | 80-81 (36.4% / edge 14.0%) | 80-81 (36.4% / edge 14.0%) | pending | - |
| Chengdu | 2026-04-29 | D-1 | 34 | 22°C (11), ≥28°C (9), 21°C (6), 26°C (4), 27°C (2) | adjacent_most_likely | 23°C (16.2% / edge -23.3%) | 27°C (14.2% / edge 9.2%) | pending | - |
| Munich | 2026-04-29 | D-1 | 29 | 16°C (19), ≥20°C (3), 15°C (3), 17°C (2), 19°C (1) | adjacent_best_edge | 18°C (38.5% / edge -18.0%) | 17°C (31.6% / edge 8.6%) | pending | - |
| Atlanta | 2026-04-29 | D-1 | 28 | 86-87 (17), 82-83 (7), 84-85 (3), ≥88 (1) | disagrees_with_xgb | 76-77 (20.9% / edge 11.4%) | 76-77 (20.9% / edge 11.4%) | pending | - |
| Chongqing | 2026-04-29 | D-1 | 27 | 18°C (20), 19°C (3), ≥23°C (3), 17°C (1) | disagrees_with_xgb | 22°C (19.0% / edge -16.5%) | ≥23°C (16.0% / edge 9.5%) | pending | - |
| Buenos Aires | 2026-04-29 | D-1 | 26 | 24°C (11), ≥25°C (6), 22°C (5), 23°C (2), 19°C (2) | adjacent_most_likely | 23°C (24.9% / edge -9.0%) | 22°C (22.1% / edge -22.4%) | pending | - |
| Paris | 2026-04-29 | D-1 | 26 | 24°C (9), ≥26°C (8), 21°C (3), 23°C (2), 20°C (2) | disagrees_with_xgb | 22°C (15.8% / edge 9.3%) | 22°C (15.8% / edge 9.3%) | pending | - |
| Los Angeles | 2026-04-29 | D-1 | 25 | 64-65 (8), 66-67 (4), 68-69 (4), 58-59 (3), 62-63 (3) | disagrees_with_xgb | ≥70 (86.8% / edge 31.8%) | ≥70 (86.8% / edge 31.8%) | pending | - |
| London | 2026-04-29 | D-1 | 23 | 16°C (10), 14°C (8), 17°C (2), 15°C (2), 19°C (1) | adjacent_most_likely | 17°C (24.9% / edge -32.6%) | 19°C (18.2% / edge 15.6%) | pending | - |
| Istanbul | 2026-04-29 | D-1 | 22 | 14°C (10), 13°C (7), 17°C (3), 15°C (1), 16°C (1) | disagrees_with_xgb | 16°C (34.0% / edge -14.0%) | 16°C (34.0% / edge -14.0%) | pending | - |
| Lagos | 2026-04-29 | D-1 | 22 | 36°C (7), ≤28°C (3), 35°C (3), 33°C (3), 37°C (2) | disagrees_with_xgb | 30°C (17.4% / edge 11.9%) | 29°C (17.2% / edge 14.8%) | pending | - |
| Amsterdam | 2026-04-29 | D-1 | 20 | 17°C (7), 16°C (6), 18°C (3), ≤13°C (2), 14°C (2) | disagrees_with_xgb | 19°C (18.9% / edge -10.1%) | 21°C (10.7% / edge 8.1%) | pending | - |
| Sao Paulo | 2026-04-29 | D-1 | 20 | 29°C (7), 32°C (6), 27°C (3), 28°C (3), 30°C (1) | adjacent_most_likely | 28°C (17.4% / edge -26.6%) | 27°C (15.7% / edge 9.7%) | pending | - |
| Singapore | 2026-04-29 | D-1 | 17 | 35°C (9), 34°C (3), 33°C (3), 32°C (1), ≥36°C (1) | disagrees_with_xgb | 30°C (19.7% / edge -30.4%) | 28°C (13.9% / edge 10.4%) | pending | - |
| Shenzhen | 2026-04-29 | D-1 | 16 | 24°C (7), 26°C (4), 27°C (3), 29°C (2) | disagrees_with_xgb | 28°C (23.0% / edge 9.0%) | 28°C (23.0% / edge 9.0%) | pending | - |
| Cape Town | 2026-04-29 | D-1 | 16 | 19°C (6), 17°C (4), 22°C (3), 18°C (2), 23°C (1) | adjacent_most_likely | 20°C (24.8% / edge -13.7%) | 21°C (24.8% / edge 12.3%) | pending | - |
| Manila | 2026-04-29 | D-1 | 15 | 34°C (7), 33°C (5), 37°C (3) | disagrees_with_xgb | 38°C (11.1% / edge 8.5%) | 32°C (10.8% / edge 8.8%) | pending | - |
| Panama City | 2026-04-29 | D-1 | 7 | ≥33°C (6), 32°C (1) | disagrees_with_xgb | 30°C (19.9% / edge 15.2%) | 29°C (18.1% / edge 16.0%) | pending | - |
| Tel Aviv | 2026-04-29 | D-1 | 4 | 25°C (2), 26°C (1), 24°C (1) | disagrees_with_xgb | 23°C (14.2% / edge 10.8%) | 23°C (14.2% / edge 10.8%) | pending | - |

## Notes

- Public trades stopped at offset 3100: API /trades returned HTTP 400
