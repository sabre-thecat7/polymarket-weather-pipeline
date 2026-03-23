---
name: new-market
description: Onboard a new Polymarket temperature city — research data sources, configure, backfill, backtest, and run edge analysis
user-invocable: true
---

Onboard a new city for the polymarket weather trading system. This skill handles the full pipeline from detection to edge analysis.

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

3. **Add city to config.py**
   - Add full city entry to `config.CITIES` with: lat, lon, tz, temperature_unit, primary_station, nwp_models (only those confirmed working), bias_direction, trade_enabled
   - Add to `config.CITY_ALLOCATIONS` at T4 level (2%) initially — rebalance existing allocations to sum to 1.00
   - If US city: add IEM network and stations dict

4. **Backfill historical forecast data**
   ```python
   python -m scripts.agents.research_city --city "CityName" --backfill --days 90
   ```
   - Uses Open-Meteo previous-runs API to fetch historical forecasts (up to 92 days)
   - Inserts into `nwp_forecasts` table with proper schema (high_f, high_c, etc.)
   - Fetches station observations from Open-Meteo historical API for actuals

5. **Test model performance**
   - Run walk-forward backtest for the new city:
     ```
     python -m scripts.backtester --city "CityName" --walk-forward
     ```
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
