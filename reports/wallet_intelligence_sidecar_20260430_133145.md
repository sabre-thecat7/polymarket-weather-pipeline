# Wallet Intelligence Sidecar Report

- Generated: 2026-04-30T13:30:40.153827+00:00
- DB path: `/Users/sabre/polymarket/data/wallet_analytics/wallet_intel.sqlite`
- Scope: highest-temperature public wallet BUY YES / BUY NO analytics only
- Operational safety: no OMS, CLOB, risk, Redis, launchd, or production DB writes

## Watched Wallets

| Label | Wallet |
|---|---|
| original_friend | `0x5f211a24da4c005d9438a1ea269673b85ed0b376` |
| wallet_a49b | `0xa49b6ea0a604c581f2a9569db42c192b1c487054` |
| wallet_594e | `0x594edb9112f526fa6a80b8f858a6379c8a2c1c11` |

## Summary

| Metric | Value |
|---|---:|
| BUY YES trades | 5301 |
| BUY NO trades | 1381 |
| Total notional | $104,033.97 |
| New trade rows inserted | 6665 |
| Model alignment rows written | 6682 |

## Lead Activity

| Lead | Trades | Notional |
|---|---:|---:|
| D-0 | 2993 | $75,037.17 |
| D-1 | 1597 | $15,707.82 |
| D-2 | 2092 | $13,288.98 |

## Wallet By Lead

| Wallet | Lead | Trades | Notional |
|---|---|---:|---:|
| original_friend | D-0 | 350 | $260.46 |
| original_friend | D-1 | 652 | $762.47 |
| original_friend | D-2 | 1977 | $927.94 |
| wallet_594e | D-0 | 2093 | $72,051.67 |
| wallet_594e | D-1 | 207 | $11,954.02 |
| wallet_594e | D-2 | 74 | $12,161.34 |
| wallet_a49b | D-0 | 550 | $2,725.05 |
| wallet_a49b | D-1 | 738 | $2,991.33 |
| wallet_a49b | D-2 | 41 | $199.71 |

## Model Alignment

| Label | Count |
|---|---:|
| no_signal_group | 4590 |
| no_exact_signal | 903 |
| model_opposes_side | 569 |
| same_bucket_positive_edge | 510 |
| best_any_edge | 110 |

## Notes

- original_friend: Public trades stopped at offset 3100: API /trades returned HTTP 400
- wallet_a49b: Public trades stopped at offset 3100: API /trades returned HTTP 400
- wallet_594e: Public trades stopped at offset 3100: API /trades returned HTTP 400
