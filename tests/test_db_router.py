from db_router import OPTIONAL_TIER_TABLES, TIER_TABLES, get_tier_tables


def test_required_tier_tables_exclude_optional_analysis_tables():
    assert "xgb_backtest_results" not in TIER_TABLES["trading"]
    assert "era5_daily" not in TIER_TABLES["weather"]
    assert "xgb_backtest_results" in OPTIONAL_TIER_TABLES["trading"]


def test_get_tier_tables_can_include_optional_tables():
    required = get_tier_tables()
    all_tables = get_tier_tables(include_optional=True)

    assert "xgb_backtest_results" not in required["trading"]
    assert "xgb_backtest_results" in all_tables["trading"]
    assert "era5_daily" not in all_tables["weather"]
