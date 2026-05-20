---
name: new-market
description: Onboard a new Polymarket temperature city — research data sources, configure, backfill, backtest, and run edge analysis
user-invocable: true
---

Onboard a new city for the polymarket weather trading system. This skill handles the full pipeline from detection to edge analysis.

Canonical operator reference: `docs/OPS_COMMANDS.md`. Prefer the commands there when
this skill conflicts with older inline notes.

**Usage**: `/new-market [city_name]` or triggered when health check detects an unknown city in market_snapshots.

## Steps

1. **Detect or confirm the new city**
   - If no city given, run `python -m scripts.health_check` and check for NEW MARKET DETECTION warnings
   - Verify the city exists in `market_snapshots` but not in `config.py` CITIES
   - Extract coordinates from Polymarket event data or geocode the city name

2. **Research available data sources**
   - Test ALL Open-Meteo models against the city's coordinates:
     ```python
     python -m scripts.agents.research_city --city "CityName" --lat XX.XX --lon YY.YY
     ```
   - This tests: global models (gfs, ecmwf, icon, gem, ukmo, jma, kma, cma, arpege), AI models (gfs_graphcast025), regional models (hrrr, nbm, icon_d2, icon_eu, arome, knmi_harmonie, ukmo_2km, jma_msm, kma_ldps, gem_hrdps, metno), and Australian (bom_access_global)
   - Identify which models return data for this location
   - Check if the city is US (has IEM/ASOS station) or international (Open-Meteo obs only)
   - Determine temperature unit (°F for US, °C for international)
   - Find the nearest major airport ICAO code for station data
   - For D0 running-max readiness, validate WU intraday first, then METAR/IEM, then Open-Meteo proxy. Keep the source label and observation age in every report.
   - Confirm WU country/station mapping before any live or shadow D0 enablement. If WU rejects the configured airport code, test the nearest resolver-aligned airport before changing config.

3. **Add city to config.py**
   - Add full city entry to `config.CITIES` with: lat, lon, tz, temperature_unit, primary_station, nwp_models (only those confirmed working), bias_direction, trade_enabled
   - Add to `config.CITY_ALLOCATIONS` at T4 level (2%) initially — rebalance existing allocations to sum to 1.00
   - If US city: add IEM network and stations dict

4. **Backfill historical data (3 steps — all required)**

   **RATE LIMITING**: We have Open-Meteo **Professional tier** (`customer-api.open-meteo.com`).
   Rate limits are generous — no need for aggressive throttling between cities.
   - Can run cities sequentially without sleep between them
   - If 429 error occurs (rare on Pro), wait **30 seconds** before retrying
   - Batch onboarding is straightforward:
     ```bash
     for city in "City1" "City2" "City3"; do
         python -m scripts.backfill_era5 --city "$city"
     done
     ```

   **Step 4a: NWP forecasts**
   ```python
   python -m scripts.agents.research_city --city "CityName" --backfill --days 90
   ```
   - Uses Open-Meteo Previous Runs API to fetch historical forecasts (up to 92 days)
   - Inserts into `nwp_forecasts` table with proper schema (high_f, high_c, etc.)
   - Fetches station observations from Open-Meteo Historical API for actuals
   - Professional tier: proceed directly to Step 4b (no wait needed)

   **Step 4b: ERA5 climatology (REQUIRED — model won't predict without it)**
   ```python
   python -m scripts.backfill_era5 --city "CityName"
   ```
   - Fetches 65 years of ERA5 daily high temps (1960-2024) from Open-Meteo Archive API
   - Stored in `station_daily` with `source='era5'` and station `{ICAO}_ERA5`
   - Without ERA5, `climatological_prior()` raises RuntimeError → ALL predictions fail silently
   - ~23,742 rows per city, single API call

   **Step 4c: Atmospheric data (REQUIRED — XGB unusable without it)**
   ```python
   python -m scripts.backfill_nwp --atmospheric --city "CityName" --start-date 2025-01-01
   ```
   - Backfills shortwave radiation, sunshine hours, precip hours, wind gusts, ET0
   - Updates existing `nwp_forecasts` rows with atmospheric columns
   - Without this, XGB has ~15% feature coverage (vs 76%+ for existing cities)
   - Slower than other backfills — fetches per-model per-date-range

   **Step 4d: WU daily temps**
   ```python
   python -m scripts.backfill_wu --city "CityName" --days 90
   ```
   - Fetches actual daily max temps from Weather Underground API
   - Used for resolution source matching (Polymarket resolves against WU)
   - Also used as training actuals when `WU_TRAIN_ENABLED=True`
   - WU API has its own rate limit — script handles internally

   **Backfill verification (run after all 4 steps):**
   ```python
   python3 -c "
   import sys; sys.path.insert(0, '.')
   from db_router import get_conn
   city = 'CityName'
   wconn = get_conn('weather')
   nwp = wconn.execute('SELECT COUNT(*) FROM nwp_forecasts WHERE city=?', [city]).fetchone()[0]
   era5_station = city.upper().replace(' ', '_') + '_ERA5'  # e.g. AMSTERDAM_ERA5
   era5 = wconn.execute(\"SELECT COUNT(*) FROM station_daily WHERE station=? AND source='era5'\", [era5_station]).fetchone()[0]
   atmo = wconn.execute('SELECT SUM(CASE WHEN shortwave_radiation_sum IS NOT NULL THEN 1 ELSE 0 END)*100.0/NULLIF(COUNT(*),0) FROM nwp_forecasts WHERE city=?', [city]).fetchone()[0] or 0
   wu = wconn.execute('SELECT COUNT(*) FROM wu_daily WHERE city=?', [city]).fetchone()[0]
   print(f'NWP: {nwp} rows | ERA5: {era5} rows | Atmospheric: {atmo:.0f}% | WU: {wu} days')
   status = 'READY' if nwp > 1000 and era5 > 20000 and atmo > 70 and wu > 30 else 'INCOMPLETE'
   print(f'Status: {status}')
   "
   ```
   All four must pass: NWP >1,000 rows, ERA5 >20,000 rows, Atmospheric >70%, WU >30 days.

5. **Test model performance**
   - Run walk-forward backtest for the new city:
     ```
     python -m scripts.backtester --city "CityName" --walk-forward --wu
     ```
   - **Must use `--wu` flag** — new cities don't have station_daily data, only wu_daily
   - Check D-0 hit rate, MAE, and edge vs climatology
   - Compare to existing tier thresholds: T1 (≥70% D-0), T2 (65-70%), T3 (60-65%), T4 (<60%)

6. **Integrate into system**
   - Verify market collector picks up the city's markets automatically (it should — uses tag_id scan)
   - Verify forecast collector fetches all configured models
   - Run `python -m trading.executor YYYY-MM-DD` to test signal generation
   - Check dashboard shows the new city

7. **Run edge analysis**
   - `/edge-analysis` to compare new city against existing portfolio
   - Recommend initial tier placement and allocation
   - Flag if the city improves or degrades overall portfolio edge

8. **Update documentation (MANDATORY)**
   - **docs/STATIONS.md**: Add row to the appropriate section (US or International/China).
     Include: City, ICAO, Station Name, Wunderground Path, IEM Network (if US),
     Lat, Lon, Unit (°F/°C), NWP model count, Status (Collecting/Active/Disabled).
   - **docs/CHANGELOG.md**: Add entry with city name, date onboarded, data sources.
   - **memory/MEMORY.md**: Update city count and note new cities in "New cities" line.
   - **config.py comments**: Note the onboard date and initial tier.
   This step is NOT optional — undocumented cities cause confusion in future sessions.

9. **Report findings**
   - Data sources available (models, stations)
   - Resolution source (WU station ICAO + country code)
   - NWP models available (count + list)
   - Backtest results (hit rate, MAE, edge) — if sufficient data
   - Recommended tier and allocation
   - Any concerns (narrow range like Singapore, limited history, etc.)
   - WU backfill status (days backfilled, any gaps)
   - NWP backfill status (models backfilled, date range)
