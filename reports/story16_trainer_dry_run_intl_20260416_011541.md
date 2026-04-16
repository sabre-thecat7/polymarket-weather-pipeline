# Story 16 Trainer Dry-Run Validation

- Timestamp (UTC): 2026-04-16T01:15:41.037777+00:00\n- Scope: intl\n- Cities evaluated: 1\n- Publish pass: 0\n- Publish blocked: 1\n- Model refit events emitted: 0\n- Elapsed seconds: 35.0\n
## Block reasons
- coef_negative_weight_count: 1\n
## Blocked cities
- Toronto: status=audit_failed, reasons=coef_negative_weight_count, worst_weight=-0.32317965114446207, negative_weights=11, panel_gap_p95=1.0399999999999991, panel_gap_rate=None\n
## Highest panel_gap_p95
- Toronto: panel_gap_p95=1.0399999999999991, publish_ok=False, reasons=coef_negative_weight_count\n