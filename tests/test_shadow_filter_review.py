"""Focused tests for shadow filter review decision helpers."""

from scripts.build_shadow_filter_review import decide_filter_action, summarize_pnls


def test_summarize_pnls_computes_pf_and_wr():
    stats = summarize_pnls([10.0, 5.0, -4.0, -6.0])

    assert stats.count == 4
    assert stats.pnl == 5.0
    assert stats.pf == 1.5
    assert stats.win_rate == 50.0


def test_decide_filter_action_promotes_significant_worse_group():
    decision = decide_filter_action(
        blocked_n=40,
        passed_n=120,
        p_value=0.012,
        blocked_pnl=-150.0,
        passed_pnl=420.0,
    )

    assert decision == "PROMOTE"


def test_decide_filter_action_drops_non_significant_filter():
    decision = decide_filter_action(
        blocked_n=60,
        passed_n=200,
        p_value=0.24,
        blocked_pnl=-10.0,
        passed_pnl=15.0,
    )

    assert decision == "DROP"


def test_decide_filter_action_marks_insufficient_when_group_missing():
    decision = decide_filter_action(
        blocked_n=0,
        passed_n=50,
        p_value=None,
        blocked_pnl=0.0,
        passed_pnl=25.0,
    )

    assert decision == "INSUFFICIENT_DATA"
