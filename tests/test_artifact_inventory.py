from scripts.audit_artifact_inventory import classify_report, classify_script


def test_classify_canonical_recurring_scripts():
    assert classify_script("report_d0_xgb_running_max_metrics.py") == "canonical_recurring"
    assert classify_script("report_d1_yes_lotto_metrics.py") == "canonical_recurring"
    assert classify_script("build_wallet_intelligence_report.py") == "canonical_recurring"
    assert classify_script("validate_v2_execution.py") == "canonical_recurring"
    assert classify_script("recurring_analytics.py") == "canonical_recurring"
    assert classify_script("run_recurring_analytics.py") == "canonical_recurring"


def test_classify_live_ops_scripts():
    assert classify_script("health_check.py") == "live_ops"
    assert classify_script("post_restart_gate.py") == "live_ops"
    assert classify_script("reconcile_live.py") == "live_ops"


def test_classify_historical_story_scripts():
    assert classify_script("story15_alpha_comparison.py") == "archive_candidate"
    assert classify_script("story16_trainer_dry_run.py") == "archive_candidate"
    assert classify_script("story17_morning_replay.py") == "archive_candidate"


def test_classify_report_artifacts():
    assert (
        classify_report("story21_candidate_vs_published_20260520_065354.md") == "archive_candidate"
    )
    assert classify_report("xgb_ols_post_epoch_20260506_140601.md") == "canonical_artifact"
    assert classify_report("wallet_intelligence_daily_20260513.md") == "canonical_artifact"
