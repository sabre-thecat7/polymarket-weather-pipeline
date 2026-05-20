# Story 21 Candidate-vs-Published Trainer Cycle Report

- Timestamp (UTC): 2026-04-23T12:55:25.097838+00:00
- Cities evaluated: 50
- Published: 40
- Audit failed / retained: 9
- Selector unavailable / retained: 1

## Retain reasons
- behavior_panel_gap_p95: 7
- coef_negative_ratio: 3

## Live cities
- Toronto: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Paris: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Munich: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Seoul: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=unavailable
- Tel Aviv: status=published, publish_ok=True, prev_alpha=0.3333333333333333, candidate_best_alpha=0.1, candidate_selected_alpha=0.3333333333333333, candidate_reason=admissible_regularized, retain_reason=unavailable
- Ankara: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_regularized, retain_reason=unavailable
- Sao Paulo: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Singapore: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Shanghai: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Taipei: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Chengdu: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Chongqing: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Shenzhen: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Istanbul: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=unavailable
- Jakarta: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=10.0, candidate_selected_alpha=30.0, candidate_reason=coef_constrained, retain_reason=unavailable

## Watch items
- Taipei: status=published, publish_ok=True, prev_worst=-0.5634941875893071, candidate_worst=-0.5634941875893071, candidate_panel_gap_p95=2.60166666666667, retain_reason=unavailable
- Istanbul: status=published, publish_ok=True, prev_worst=-0.6553203056853069, candidate_worst=-0.6553203056853069, candidate_panel_gap_p95=2.3133333333333326, retain_reason=unavailable

## All cities
- Amsterdam: status=published, publish_ok=True, prev_alpha=0.3, candidate_best_alpha=0.1, candidate_selected_alpha=0.3, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Ankara: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_regularized, retain_reason=unavailable, warnings=unavailable
- Atlanta: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Austin: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Beijing: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=unavailable, warnings=shadow_coef_negative_sum_abs
- Cape Town: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=10.0, candidate_selected_alpha=30.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Chengdu: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Chongqing: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Dallas: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Denver: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Guangzhou: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=10.0, candidate_selected_alpha=30.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Helsinki: status=published, publish_ok=True, prev_alpha=6.8478260869565215, candidate_best_alpha=3.0, candidate_selected_alpha=6.8478260869565215, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Houston: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Istanbul: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=unavailable, warnings=unavailable
- Jakarta: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=10.0, candidate_selected_alpha=30.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Jeddah: status=published, publish_ok=True, prev_alpha=2.087912087912088, candidate_best_alpha=0.3, candidate_selected_alpha=2.087912087912088, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Karachi: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=30.0, candidate_selected_alpha=30.0, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Lagos: status=published, publish_ok=True, prev_alpha=5.555555555555555, candidate_best_alpha=1.8518518518518516, candidate_selected_alpha=5.555555555555555, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- London: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Lucknow: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Manila: status=published, publish_ok=True, prev_alpha=3.0, candidate_best_alpha=1.0, candidate_selected_alpha=3.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Mexico City: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Milan: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Moscow: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Munich: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- NYC: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Paris: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_negative_sum_abs
- San Francisco: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Sao Paulo: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Seattle: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Seoul: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=unavailable, warnings=unavailable
- Shanghai: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Shenzhen: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Singapore: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Taipei: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Tel Aviv: status=published, publish_ok=True, prev_alpha=0.3333333333333333, candidate_best_alpha=0.1, candidate_selected_alpha=0.3333333333333333, candidate_reason=admissible_regularized, retain_reason=unavailable, warnings=unavailable
- Tokyo: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Toronto: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Warsaw: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Wuhan: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Buenos Aires: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95, warnings=unavailable
- Busan: status=audit_failed, publish_ok=False, prev_alpha=10.0, candidate_best_alpha=6.923076923076923, candidate_selected_alpha=10.0, candidate_reason=coef_constrained, retain_reason=behavior_panel_gap_p95, warnings=unavailable
- Chicago: status=audit_failed, publish_ok=False, prev_alpha=0.0, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=coef_negative_ratio, warnings=unavailable
- Hong Kong: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95, warnings=unavailable
- Kuala Lumpur: status=audit_failed, publish_ok=False, prev_alpha=0.0, candidate_best_alpha=10.0, candidate_selected_alpha=30.0, candidate_reason=coef_constrained, retain_reason=behavior_panel_gap_p95, warnings=unavailable
- Los Angeles: status=audit_failed, publish_ok=False, prev_alpha=0.0, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=coef_negative_ratio;behavior_panel_gap_p95, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Madrid: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=coef_negative_ratio, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Miami: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95, warnings=unavailable
- Panama City: status=selector_unavailable, publish_ok=False, prev_alpha=30.0, candidate_best_alpha=unavailable, candidate_selected_alpha=unavailable, candidate_reason=unavailable, retain_reason=unavailable, warnings=unavailable
- Wellington: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95, warnings=unavailable
