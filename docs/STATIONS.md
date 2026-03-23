# City & Station Reference

> 35 cities configured. 25 active (trading). 10 collecting data.
> All markets resolve via **Weather Underground** historical max temperature.
> Updated: 2026-03-23

---

## All Cities

### US Cities (°F, 2°F buckets)

| City | ICAO | Station | TZ | NWP Models | Alloc | Status | Added |
|------|------|---------|----|------------|-------|--------|-------|
| NYC | KLGA | LaGuardia Airport | ET | 11 (global + HRRR + NBM + GraphCast) | 3% T4 | Active | Launch |
| Chicago | KORD | O'Hare Intl | CT | 11 (global + HRRR + NBM + GraphCast) | 6% T2 | Active | Launch |
| Dallas | KDAL | Dallas Love Field | CT | 11 (global + HRRR + NBM + GraphCast) | 7% T1 | Active | Launch |
| Miami | KMIA | Miami Intl | ET | 11 (global + HRRR + NBM + GraphCast) | 5% T2 | Active | Launch |
| Atlanta | KATL | Hartsfield-Jackson | ET | 11 (global + HRRR + NBM + GraphCast) | 1% T4 | Active | Launch |
| Seattle | KSEA | Seattle-Tacoma Intl | PT | 11 (global + HRRR + NBM + GraphCast) | 2% T4 | Active | Launch |
| Austin | KAUS | Austin-Bergstrom | CT | 11 (global + HRRR + NBM) | 0% | Collecting | 2026-03-23 |
| Denver | KDEN | Denver Intl | MT | 11 (global + HRRR + NBM) | 0% | Collecting | 2026-03-23 |
| Houston | KIAH | George Bush Intercont. | CT | 11 (global + HRRR + NBM) | 0% | Collecting | 2026-03-23 |
| Los Angeles | KLAX | LAX Airport | PT | 11 (global + HRRR + NBM) | 0% | Collecting | 2026-03-23 |
| San Francisco | KSFO | SFO Airport | PT | 11 (global + HRRR + NBM) | 0% | Collecting | 2026-03-23 |

### Europe Cities (°C, 1°C buckets)

| City | ICAO | Station | TZ | NWP Models | Alloc | Status | Added |
|------|------|---------|----|------------|-------|--------|-------|
| London | EGLC | London City Airport | GMT/BST | 13 (global + icon_eu + knmi + metno) | 8% T1 | Active | Launch |
| Paris | LFPG | Charles de Gaulle | CET | 13 (global + icon_eu + knmi + metno + arome) | 8% T1 | Active | Launch |
| Munich | EDDM | Munich Airport | CET | 13 (global + icon_eu + icon_d2 + knmi + metno) | 6% T2 | Active | Launch |
| Madrid | LEMD | Barajas Airport | CET | 13 (global + icon_eu + knmi + metno) | 2% T4 | Active | 2026-01-18 |
| Milan | LIMC | Malpensa Airport | CET | 16 (global + icon_eu + icon_d2 + knmi + ukmo_2km + arome + metno) | 2% T4 | Active | 2026-01-18 |
| Warsaw | EPWA | Chopin Airport | CET | 13 (global + icon_eu + knmi + metno) | 2% T4 | Active | 2026-01-18 |
| Ankara | LTAC | Esenboğa Intl | TRT | 9 (global) | 3% T3 | Active | Launch |
| Tel Aviv | LLBG | Ben Gurion Intl | IST | 9 (global) | 6% T2 | Active | Launch |

### Asia-Pacific Cities (°C, 1°C buckets)

| City | ICAO | Station | TZ | NWP Models | Alloc | Status | Added |
|------|------|---------|----|------------|-------|--------|-------|
| Tokyo | RJTT | Haneda Airport | JST | 9 (global + jma_msm) | 3% T3 | Active | Launch |
| Seoul | RKSI | Incheon Intl | KST | 9 (global + kma_ldps) | 3% T3 | Active | Launch |
| Shanghai | ZSPD | Pudong Intl | CST | 9 (global) | 8% T1 | Active | Launch |
| Hong Kong | VHHH | HK Intl Airport | HKT | 9 (global) | 5% T2 | Active | Launch |
| Singapore | WSSS | Changi Airport | SGT | 9 (global) | 2% T4 | Active | Launch |
| Taipei | RCTP | Taoyuan Intl | CST | 12 (global + jma_msm) | 2% T4 | Active | 2026-01-18 |
| Lucknow | VILK | Chaudhary Charan Singh | IST | 9 (global) | 3% T3 | Active | Launch |
| Wellington | NZWN | Wellington Intl | NZST | 9 (global) | 3% T3 | Active | Launch |
| Beijing | ZBAA | Beijing Capital Intl | CST | 9 (global) | 0% | Collecting | 2026-03-23 |
| Chengdu | ZUUU | Shuangliu Intl | CST | 9 (global) | 0% | Collecting | 2026-03-23 |
| Chongqing | ZUCK | Jiangbei Intl | CST | 9 (global) | 0% | Collecting | 2026-03-23 |
| Shenzhen | ZGSZ | Bao'an Intl | CST | 9 (global) | 0% | Collecting | 2026-03-23 |
| Wuhan | ZHHH | Tianhe Intl | CST | 9 (global) | 0% | Collecting | 2026-03-23 |

### Americas Cities (°C, 1°C buckets)

| City | ICAO | Station | TZ | NWP Models | Alloc | Status | Added |
|------|------|---------|----|------------|-------|--------|-------|
| Toronto | CYYZ | Pearson Intl | ET | 9 (global + gem_hrdps) | 5% T2 | Active | Launch |
| Buenos Aires | SAEZ | Ezeiza Intl | ART | 9 (global) | 2% T4 | Active | Launch |
| Sao Paulo | SBGR | Guarulhos Intl | BRT | 9 (global) | 3% T3 | Active | Launch |

---

## Resolution

| Field | Detail |
|-------|--------|
| **Source** | Weather Underground (wunderground.com) |
| **URL pattern** | `https://www.wunderground.com/history/daily/{country}/{city}/{ICAO}` |
| **Metric** | Highest temperature recorded for all times on the calendar day |
| **Precision** | Whole degrees (°F for US, °C for international) |
| **Timing** | Full 24h local time |
| **Finality** | "Once information is finalized" — WU may update within hours of day end |
| **Revisions** | Not considered after finalization |
| **API** | `collectors/wu_collector.py` — daily 08:00 UTC cron, `config.WU_API_KEY` |

---

## Data Sources

| Source | Coverage | Frequency | Code |
|--------|----------|-----------|------|
| **Weather Underground API** | All 35 cities | Daily (08:00 UTC) | `collectors/wu_collector.py` |
| **aviationweather.gov METAR** | All 35 cities | ~2 min | `collectors/station_collector.py` |
| **IEM ASOS** | 11 US cities | ~5 min | `collectors/station_collector.py` |
| **NWS API** | 11 US cities | ~15 min | `collectors/station_collector.py` |
| **Open-Meteo reanalysis** | 24 INTL cities | ~60 min | `collectors/station_collector.py` |

---

## NWP Model Inventory

### Global Models (all cities)
`gfs_seamless`, `ecmwf_ifs025`, `icon_seamless`, `gem_seamless`, `ukmo_seamless`,
`jma_seamless`, `kma_seamless`, `cma_grapes_global`, `arpege_seamless`

### US-Only Models
`ncep_hrrr_conus` (D-0/D-1), `ncep_nbm_conus`, `gfs_graphcast025` (D-0 only, 6 original US cities)

### European Regional Models
`icon_eu`, `icon_d2`, `knmi_harmonie_arome_europe`, `metno_seamless`,
`arome_seamless`, `ukmo_uk_deterministic_2km`

### Asian Regional Models
`jma_msm` (Japan, Taiwan), `kma_ldps` (Korea)

---

## Onboarding Pipeline

New cities progress through: **Collecting → Backtest → Active**

1. **Collecting** (0% allocation, `trade_enabled=False`): WU + NWP data accumulating. Minimum 30 days.
2. **Backtest**: Walk-forward test when 30+ days. If D-0 hit rate >55% → enable.
3. **Active**: Assigned to T4 (2%) initially. Promoted based on hit rate + P&L after 30 days active.

Current collecting: Austin, Denver, Houston, Los Angeles, San Francisco, Beijing, Chengdu, Chongqing, Shenzhen, Wuhan.

---

## Historical Station Corrections

| City | Was | Corrected To | Date | Impact |
|------|-----|-------------|------|--------|
| Dallas | KDFW (DFW Airport) | KDAL (Love Field) | 2026-03-14 | 1-2°F difference |
| London | EGLL (Heathrow) | EGLC (London City) | 2026-03-14 | Urban vs suburban microclimate |
| Seoul | RKSS (Gimpo) | RKSI (Incheon) | 2026-03-14 | Coastal vs inland, 1-3°C |

---

## Future Expansion

| City | ICAO | Platform | Notes |
|------|------|----------|-------|
| DC | KDCA | Polymarket (not yet) | Reagan National |
| Phoenix | KPHX | Polymarket (not yet) | Sky Harbor |
| Dubai | OMDB | Polymarket (not yet) | Dubai Intl |
| Kalshi cities | Various | Kalshi | Different resolution source — verify before integrating |
