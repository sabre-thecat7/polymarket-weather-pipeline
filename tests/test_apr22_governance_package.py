"""Focused tests for Apr 22 governance package helper decisions."""

from scripts.build_apr22_governance_package import (
    alpha_decay_recommendation,
    segment_governance_action,
)


def test_segment_governance_action_promote_d2_stays_shadow_only():
    action = segment_governance_action({"gate": "PROMOTE CANDIDATE", "lead": "D-2"})

    assert action == "SHADOW_PROMOTE_ONLY"


def test_segment_governance_action_negative_ci_overlaps_scales_down():
    action = segment_governance_action({"gate": "NEGATIVE / CI OVERLAPS", "lead": "D-1"})

    assert action == "SCALE_DOWN_OR_MONITOR"


def test_alpha_decay_recommendation_keeps_hold_when_negative():
    assert alpha_decay_recommendation(-12.5) == "KEEP_HOLD_BASELINE"


def test_alpha_decay_recommendation_research_when_positive():
    assert alpha_decay_recommendation(4.0) == "RESEARCH_FURTHER"
