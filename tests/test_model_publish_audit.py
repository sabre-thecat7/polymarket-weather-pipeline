import config
from v2.model_publish_audit import run_model_publish_audit


def _pick_city() -> str:
    intl = [c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") == "celsius"]
    if intl:
        return intl[0]
    return next(iter(config.CITIES.keys()))


def _build_eval_rows(city: str, n: int = 36) -> tuple[list[dict], list[str]]:
    models = list(config.CITIES.get(city, {}).get("nwp_models", []))[:5]
    if len(models) < 3:
        models = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless", "metno_seamless"]

    rows = []
    for i in range(n):
        row = {
            "date": f"2026-03-{(i % 28) + 1:02d}",
            "lead_hours": 24,
        }
        for j, model_name in enumerate(models):
            row[model_name] = 27.5 + j * 0.3 + (i % 3) * 0.2
        rows.append(row)
    return rows, models


class _FakeModel:
    def __init__(
        self, weights_by_lead: dict[int, dict[str, float]], panel_gap: float, models: list[str]
    ):
        self._weights_by_lead = weights_by_lead
        self._panel_gap = panel_gap
        self.candidate_models = list(models)

    def effective_weights(self, lead_hours: int) -> dict[str, float]:
        return dict(self._weights_by_lead.get(lead_hours, {}))

    def predict(self, forecasts: dict[str, float], target_date: str, lead_hours: int):
        panel_mean = sum(forecasts.values()) / max(len(forecasts), 1)
        return {"posterior_mean": panel_mean - self._panel_gap}


def test_publish_audit_fails_on_coefficient_threshold():
    city = _pick_city()
    eval_rows, models = _build_eval_rows(city)

    fake = _FakeModel(
        weights_by_lead={
            0: {models[0]: -2.2, models[1]: 0.6, models[2]: 0.4},
            24: {models[0]: -1.9, models[1]: 0.5, models[2]: 0.3},
        },
        panel_gap=0.6,
        models=models,
    )

    audit = run_model_publish_audit(city, fake, eval_rows=eval_rows)

    assert audit.passed is False
    assert "coef_worst_weight" in audit.reasons
    assert audit.metrics["pred_rows"] > 0


def test_publish_audit_fails_on_behavioral_divergence():
    city = _pick_city()
    eval_rows, models = _build_eval_rows(city)

    fake = _FakeModel(
        weights_by_lead={
            0: {models[0]: 0.7, models[1]: 0.5, models[2]: 0.3},
            24: {models[0]: 0.6, models[1]: 0.4, models[2]: 0.2},
        },
        panel_gap=6.0,
        models=models,
    )

    audit = run_model_publish_audit(city, fake, eval_rows=eval_rows)

    assert audit.passed is False
    assert "behavior_panel_gap_p95" in audit.reasons
    assert audit.metrics["pred_rows"] > 0
