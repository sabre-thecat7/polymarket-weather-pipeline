---
name: validate
description: Post-migration schema validation, data flow checks, and integration testing
user-invocable: true
---

Run post-migration/deployment validation for the polymarket trading pipeline.

1. Run `python -m scripts.agents.integration_test --verbose` for the full test suite
2. Investigate any failures:
   - Schema failures: check if migration script needs to run (`python -m scripts.migrate_celsius_columns`)
   - Celsius flow failures: check collector logs and verify Open-Meteo API responses
   - Model failures: check calibration_state table and verify model can load state
   - Signal failures: run `python -m trading.executor <tomorrow_date>` to test signal generation
3. Verify data pipeline end-to-end:
   - Pick one US city (NYC) and one international city (London)
   - Trace data flow: forecast collection -> model prediction -> signal generation
   - Verify units are correct at each stage (°F for NYC, °C for London)
4. Check for pre-migration data that may have been incorrectly resolved:
   - Query: `SELECT city, actual_temp, bucket FROM order_log WHERE resolved=1 AND city IN (international cities) AND actual_temp > 60`
   - If found, re-resolve with correct °C temps
5. Summarize: what passed, what failed, what was fixed, and any remaining manual steps
