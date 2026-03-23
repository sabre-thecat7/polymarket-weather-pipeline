# Polymarket Resolution Stations

All Polymarket temperature markets resolve via **Weather Underground** historical data.
Resolution text: _"...the highest temperature recorded at the {Station Name} in degrees {F/C} on {date}..."_
Resolution URL pattern: `https://www.wunderground.com/history/daily/{country}/{city}/{ICAO}`

## Station Reference

### US Cities (IEM + NWS data)

| City    | ICAO | Station Name            | Wunderground Path        | IEM Network | Lat     | Lon       | Unit |
| ------- | ---- | ----------------------- | ------------------------ | ----------- | ------- | --------- | ---- |
| NYC     | KLGA | LaGuardia Airport       | us/ny/new-york-city/KLGA | NY_ASOS     | 40.7731 | -73.8712  | °F   |
| Chicago | KORD | O'Hare Intl Airport     | us/il/chicago/KORD       | IL_ASOS     | 41.9742 | -87.9073  | °F   |
| Dallas  | KDAL | Dallas Love Field       | us/tx/dallas/KDAL        | TX_ASOS     | 32.8471 | -96.8518  | °F   |
| Miami   | KMIA | Miami Intl Airport      | us/fl/miami/KMIA         | FL_ASOS     | 25.7959 | -80.2870  | °F   |
| Atlanta | KATL | Hartsfield-Jackson Intl | us/ga/atlanta/KATL       | GA_ASOS     | 33.6407 | -84.4277  | °F   |
| Seattle | KSEA | Seattle-Tacoma Intl     | us/wa/seatac/KSEA        | WA_ASOS     | 47.4502 | -122.3088 | °F   |

### International Cities (Open-Meteo data, migrating to METAR)

| City         | ICAO | Station Name                | Wunderground Path   | Lat      | Lon      | Unit |
| ------------ | ---- | --------------------------- | ------------------- | -------- | -------- | ---- |
| Toronto      | CYYZ | Pearson Intl Airport        | ca/mississauga/CYYZ | 43.6777  | -79.6248 | °C   |
| London       | EGLC | London City Airport         | gb/london/EGLC      | 51.5053  | 0.0553   | °C   |
| Paris        | LFPG | Charles de Gaulle Airport   | fr/paris/LFPG       | 49.0097  | 2.5479   | °C   |
| Munich       | EDDM | Munich Airport              | de/munich/EDDM      | 48.3537  | 11.7750  | °C   |
| Seoul        | RKSI | Incheon Intl Airport        | kr/incheon/RKSI     | 37.4602  | 126.4407 | °C   |
| Tokyo        | RJTT | Tokyo Haneda Airport        | jp/tokyo/RJTT       | 35.5523  | 139.7798 | °C   |
| Tel Aviv     | LLBG | Ben Gurion Intl Airport     | il/tel-aviv/LLBG    | 32.0114  | 34.8867  | °C   |
| Ankara       | LTAC | Esenboğa Intl Airport       | tr/çubuk/LTAC       | 40.1281  | 32.9951  | °C   |
| Lucknow      | VILK | Chaudhary Charan Singh Intl | in/lucknow/VILK     | 26.7606  | 80.8893  | °C   |
| Buenos Aires | SAEZ | Minister Pistarini Intl     | ar/ezeiza/SAEZ      | -34.8222 | -58.5358 | °C   |
| Sao Paulo    | SBGR | Guarulhos Intl Airport      | br/guarulhos/SBGR   | -23.4356 | -46.4731 | °C   |
| Wellington   | NZWN | Wellington Intl Airport     | nz/wellington/NZWN  | -41.3272 | 174.8053 | °C   |
| Singapore    | WSSS | Changi Airport              | sg/singapore/WSSS   | 1.3502   | 103.9940 | °C   |
| Shanghai     | ZSPD | Pudong Intl Airport         | cn/shanghai/ZSPD    | 31.1443  | 121.8083 | °C   |
| Hong Kong    | VHHH | HK Intl Airport             | hk/hong-kong/VHHH   | 22.3089  | 113.9146 | °C   |

## Data Sources

### Current (V1)

| Source         | Coverage                    | Update Freq               | Method                                                               |
| -------------- | --------------------------- | ------------------------- | -------------------------------------------------------------------- |
| **IEM ASOS**   | 6 US cities (METAR scrape)  | ~5 min raw, ~15 min valid | `collectors/station_collector.py` → `fetch_iem_hourly()`             |
| **NWS API**    | 6 US cities                 | ~15 min                   | `collectors/station_collector.py` → `fetch_nws_latest()`             |
| **Open-Meteo** | 15 intl cities (reanalysis) | ~60 min (collector cycle) | `collectors/station_collector.py` → `collect_international_hourly()` |

### Active — Intraday Posterior Narrowing (implemented 2026-03-15)

| Source                      | Coverage                     | Update Freq            | Method                                            |
| --------------------------- | ---------------------------- | ---------------------- | ------------------------------------------------- |
| **aviationweather.gov**     | All 25 cities (global METAR) | ~2 min per airport     | `collectors/station_collector.py`, METAR parsing   |
| **Weather Underground API** | All 25 cities                | Hourly (~45 min lag)   | Resolution source match, `collectors/wu_collector.py` |

## Resolution Details

- **Precision**: Whole degrees (°F for US, °C for international since ~Mar 2025)
- **Timing**: "highest temperature recorded for all times on this day" — full 24h local time
- **Finality**: "once information is finalized" — WU may update within hours of day end
- **Revisions**: "Any revisions to temperatures recorded after data is finalized will not be considered"

## Station Mismatches (Fixed 2026-03-14)

| City   | Was                | Now (correct)      | Distance | Impact                                     |
| ------ | ------------------ | ------------------ | -------- | ------------------------------------------ |
| Dallas | KDFW (DFW Airport) | KDAL (Love Field)  | ~15 mi   | 1-2°F difference possible                  |
| London | EGLL (Heathrow)    | EGLC (London City) | ~20 mi   | Different microclimate (urban vs suburban) |
| Seoul  | RKSS (Gimpo)       | RKSI (Incheon)     | ~25 mi   | Coastal vs inland, can differ 1-3°C        |

### New US Cities (added 2026-03-23, data collection only)

| City          | ICAO | Station Name             | Wunderground Path            | IEM Network | Lat     | Lon       | Unit | NWP Models | Status |
| ------------- | ---- | ------------------------ | ---------------------------- | ----------- | ------- | --------- | ---- | ---------- | ------ |
| Austin        | KAUS | Austin-Bergstrom Intl    | us/tx/austin/KAUS            | TX_ASOS     | 30.2672 | -97.7431  | °F   | 11 (US+HRRR+NBM) | Collecting |
| Denver        | KDEN | Denver Intl Airport      | us/co/denver/KDEN            | CO_ASOS     | 39.7392 | -104.9903 | °F   | 11 (US+HRRR+NBM) | Collecting |
| Houston       | KIAH | George Bush Intercont.   | us/tx/houston/KIAH           | TX_ASOS     | 29.7604 | -95.3698  | °F   | 11 (US+HRRR+NBM) | Collecting |
| Los Angeles   | KLAX | Los Angeles Intl Airport | us/ca/los-angeles/KLAX       | CA_ASOS     | 34.0522 | -118.2437 | °F   | 11 (US+HRRR+NBM) | Collecting |
| San Francisco | KSFO | San Francisco Intl       | us/ca/san-francisco/KSFO     | CA_ASOS     | 37.7749 | -122.4194 | °F   | 11 (US+HRRR+NBM) | Collecting |

### New China Cities (added 2026-03-23, data collection only)

| City      | ICAO | Station Name              | Wunderground Path       | Lat     | Lon      | Unit | NWP Models | Status |
| --------- | ---- | ------------------------- | ----------------------- | ------- | -------- | ---- | ---------- | ------ |
| Beijing   | ZBAA | Beijing Capital Intl      | cn/beijing/ZBAA         | 39.9042 | 116.4074 | °C   | 9 (global) | Collecting |
| Chengdu   | ZUUU | Chengdu Shuangliu Intl    | cn/chengdu/ZUUU         | 30.5728 | 104.0668 | °C   | 9 (global) | Collecting |
| Chongqing | ZUCK | Chongqing Jiangbei Intl   | cn/chongqing/ZUCK       | 29.4316 | 106.9123 | °C   | 9 (global) | Collecting |
| Shenzhen  | ZGSZ | Shenzhen Bao'an Intl      | cn/shenzhen/ZGSZ        | 22.5431 | 114.0579 | °C   | 9 (global) | Collecting |
| Wuhan     | ZHHH | Wuhan Tianhe Intl         | cn/wuhan/ZHHH           | 30.5928 | 114.3055 | °C   | 9 (global) | Collecting |

**Resolution source**: All cities resolve via Weather Underground (same as existing cities).
**NWP models**: US cities get 11 models (9 global + HRRR + NBM). China cities get 9 global models (no HRRR/NBM/GraphCast).
**Trade status**: All `trade_enabled=False`, allocation=0%. Data collection only until 30+ days of WU + NWP data accumulated and models trained.
**Onboarding timeline**: ~30 days data collection → backtest → if hit rate >55% → enable at T4 (2%).

## Expansion Candidates (not yet on Polymarket)

| City    | ICAO | Station Name            | Wunderground Path     |
| ------- | ---- | ----------------------- | --------------------- |
| DC      | KDCA | Reagan National Airport | us/dc/washington/KDCA |
| Phoenix | KPHX | Sky Harbor Intl Airport | us/az/phoenix/KPHX    |
| Dubai   | OMDB | Dubai Intl Airport      | ae/dubai/OMDB         |

## Kalshi Weather Markets (Future)

Kalshi also operates temperature markets. When integrating:
1. Verify Kalshi's resolution source (may differ from Polymarket)
2. Add `resolution_source` field to city config to support multiple platforms
3. If same station → shared data pipeline; if different → parallel station collection
