# Story 21 Candidate-vs-Published Trainer Cycle Report

- Timestamp (UTC): 2026-04-29T17:17:38.132447+00:00
- Cities evaluated: 50
- Published: 45
- Audit failed / retained: 5
- Selector unavailable / retained: 0

## Retain reasons
- behavior_panel_gap_p95: 3
- coef_negative_ratio: 1
- coef_negative_sum_abs: 1

## Live cities
- Toronto: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Ankara: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_regularized, retain_reason=unavailable
- Buenos Aires: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Sao Paulo: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Singapore: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Shanghai: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Taipei: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Chengdu: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Chongqing: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Shenzhen: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable
- Istanbul: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95
- Jakarta: status=published, publish_ok=True, prev_alpha=10.0, candidate_best_alpha=4.222222222222222, candidate_selected_alpha=10.0, candidate_reason=coef_constrained, retain_reason=unavailable

## Watch items
- Taipei: status=published, publish_ok=True, prev_worst=-1.1678586103654753, candidate_worst=-1.1639196841724648, candidate_panel_gap_p95=2.6754545454545493, retain_reason=unavailable
- Istanbul: status=audit_failed, publish_ok=False, prev_worst=-0.7729002424086618, candidate_worst=-1.2047141958680747, candidate_panel_gap_p95=4.346666666666668, retain_reason=behavior_panel_gap_p95

## All cities
- Amsterdam: status=published, publish_ok=True, prev_alpha=1.4615384615384617, candidate_best_alpha=0.1, candidate_selected_alpha=1.4285714285714284, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Ankara: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_regularized, retain_reason=unavailable, warnings=unavailable
- Atlanta: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=unavailable, warnings=unavailable
- Austin: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Beijing: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Buenos Aires: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Busan: status=published, publish_ok=True, prev_alpha=4.285714285714285, candidate_best_alpha=4.1911764705882355, candidate_selected_alpha=4.1911764705882355, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Cape Town: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=10.0, candidate_selected_alpha=30.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Chengdu: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Chicago: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Chongqing: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Dallas: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Guangzhou: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=30.0, candidate_selected_alpha=30.0, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Helsinki: status=published, publish_ok=True, prev_alpha=3.0, candidate_best_alpha=1.4074074074074074, candidate_selected_alpha=3.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Hong Kong: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Houston: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Jakarta: status=published, publish_ok=True, prev_alpha=10.0, candidate_best_alpha=4.222222222222222, candidate_selected_alpha=10.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Jeddah: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=10.0, candidate_selected_alpha=30.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Karachi: status=published, publish_ok=True, prev_alpha=30.0, candidate_best_alpha=30.0, candidate_selected_alpha=30.0, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Kuala Lumpur: status=published, publish_ok=True, prev_alpha=10.0, candidate_best_alpha=10.0, candidate_selected_alpha=10.0, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Lagos: status=published, publish_ok=True, prev_alpha=1.5789473684210527, candidate_best_alpha=0.5102040816326531, candidate_selected_alpha=1.5306122448979593, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- London: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Lucknow: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Madrid: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Manila: status=published, publish_ok=True, prev_alpha=3.0, candidate_best_alpha=1.0, candidate_selected_alpha=5.181818181818182, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Mexico City: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Miami: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Moscow: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Munich: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_negative_ratio
- NYC: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Panama City: status=published, publish_ok=True, prev_alpha=10.0, candidate_best_alpha=4.222222222222222, candidate_selected_alpha=10.0, candidate_reason=coef_constrained, retain_reason=unavailable, warnings=unavailable
- Paris: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- San Francisco: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_negative_sum_abs
- Sao Paulo: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Seoul: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Shanghai: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Shenzhen: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Singapore: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Taipei: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Tel Aviv: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_regularized, retain_reason=unavailable, warnings=unavailable
- Tokyo: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Toronto: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Warsaw: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=shadow_coef_negative_sum_abs
- Wellington: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Wuhan: status=published, publish_ok=True, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=unavailable, warnings=unavailable
- Denver: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Istanbul: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95, warnings=unavailable
- Los Angeles: status=audit_failed, publish_ok=False, prev_alpha=0.0, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=best_mse, retain_reason=behavior_panel_gap_p95, warnings=shadow_coef_worst_weight;shadow_coef_negative_sum_abs
- Milan: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=coef_negative_sum_abs, warnings=shadow_coef_negative_sum_abs
- Seattle: status=audit_failed, publish_ok=False, prev_alpha=0.1, candidate_best_alpha=0.1, candidate_selected_alpha=0.1, candidate_reason=admissible_band_fallback, retain_reason=coef_negative_ratio, warnings=unavailable
