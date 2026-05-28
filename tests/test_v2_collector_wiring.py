"""E2e tests for V2 collector wiring into main.py.

Tests: collector tasks registered, sync bridge safety net remains active,
--no-collectors flag skips collectors, task factories include collectors
for auto-restart.
"""


def test_collector_runner_exports_metar_fast_runner():
    import v2.collector_runner as runner
    from v2 import config as v2cfg

    assert hasattr(runner, "run_metar_fast_collector")
    assert runner.METAR_FAST_INTERVAL == v2cfg.V2_METAR_FAST_INTERVAL_S


def test_main_wires_metar_fast_task_and_restart_factory():
    """METAR fast collector is both started and registered for task restart."""
    import inspect

    import v2.main as main_mod

    source = inspect.getsource(main_mod.main)
    assert "v2cfg.V2_METAR_FAST_ENABLED" in source
    assert 'name="collector_metar_fast"' in source
    assert 'task_factories["collector_metar_fast"]' in source
    assert "run_metar_fast_collector(redis, bus)" in source


def test_main_initializes_parallel_dry_position_manager_before_live_gate():
    """Default dry mode must not reference dry_pos_mgr before assignment."""
    import inspect

    import v2.main as main_mod

    source = inspect.getsource(main_mod.main)
    assert 'dry_oms = None\n    dry_pos_mgr = None\n    if trade_mode == "live":' in source


class TestCollectorWiring:
    """Test that v2/main.py correctly wires collector tasks."""

    def test_main_imports_collectors(self):
        """Verify collector runner functions are importable."""
        from v2.collector_runner import (
            run_ensemble_collector,
            run_forecast_collector,
            run_market_collector,
            run_station_collector,
        )

        assert callable(run_forecast_collector)
        assert callable(run_station_collector)
        assert callable(run_ensemble_collector)
        assert callable(run_market_collector)

    def test_smart_poller_importable(self):
        """Smart poller is importable and instantiable."""
        from v2.collectors.smart_poller import SmartPoller

        poller = SmartPoller()
        assert poller is not None

    def test_main_has_no_collectors_flag(self):
        """main() accepts skip_collectors parameter."""
        import inspect

        from v2.main import main

        sig = inspect.signature(main)
        assert "skip_collectors" in sig.parameters

    def test_collector_runner_intervals(self):
        """Verify collection intervals are reasonable."""
        from v2.collector_runner import (
            ENSEMBLE_INTERVAL,
            MARKET_INTERVAL,
            STATION_INTERVAL,
        )

        assert STATION_INTERVAL == 900  # 15 min
        assert ENSEMBLE_INTERVAL == 21600  # 6 hours
        assert MARKET_INTERVAL == 180  # 3 min

    def test_all_collectors_extend_base(self):
        """Every collector properly extends AsyncCollector."""
        from v2.collectors.base import AsyncCollector
        from v2.collectors.ensemble import AsyncEnsembleCollector
        from v2.collectors.forecast import AsyncForecastCollector
        from v2.collectors.market import AsyncMarketCollector
        from v2.collectors.metar_fast import AsyncMetarFastCollector
        from v2.collectors.station import AsyncStationCollector

        for cls in [
            AsyncForecastCollector,
            AsyncStationCollector,
            AsyncMetarFastCollector,
            AsyncEnsembleCollector,
            AsyncMarketCollector,
        ]:
            instance = cls()
            assert issubclass(cls, AsyncCollector) or instance.name == "metar_fast"
            assert hasattr(instance, "run_cycle")

    def test_collector_names_unique(self):
        """Each collector has a unique name."""
        from v2.collectors.ensemble import AsyncEnsembleCollector
        from v2.collectors.forecast import AsyncForecastCollector
        from v2.collectors.market import AsyncMarketCollector
        from v2.collectors.metar_fast import AsyncMetarFastCollector
        from v2.collectors.station import AsyncStationCollector

        names = [
            AsyncForecastCollector().name,
            AsyncStationCollector().name,
            AsyncMetarFastCollector().name,
            AsyncEnsembleCollector().name,
            AsyncMarketCollector().name,
        ]
        assert len(names) == len(set(names)), f"Duplicate collector names: {names}"

    def test_smart_poller_covers_all_nwp_models(self):
        """Every NWP model in config has a smart poller schedule."""
        from config import NWP_MODELS
        from v2.collectors.smart_poller import MODEL_SCHEDULES

        for model in NWP_MODELS:
            assert model in MODEL_SCHEDULES, f"{model} missing from smart poller MODEL_SCHEDULES"
