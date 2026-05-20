from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_repo_codex_ops_skill_exists_and_maps_commands():
    text = _read(".codex/skills/polymarket-ops/SKILL.md")

    assert "name: polymarket-ops" in text
    for command in ["/health", "/validate", "/edge-analysis", "/post-reset", "/new-market"]:
        assert command in text
    assert "uv run python -m scripts.health_check --post-restart" in text
    assert "uv run python -m scripts.validate_v2_execution --hours 24" in text
    assert "uv run python -m scripts.report_d0_xgb_running_max_metrics" in text
    assert "docs/OPS_COMMANDS.md" in text


def test_claude_skills_reference_ops_commands_source_of_truth():
    skill_paths = [
        ".claude/skills/health/SKILL.md",
        ".claude/skills/validate/SKILL.md",
        ".claude/skills/edge-analysis/SKILL.md",
        ".claude/skills/post-reset/SKILL.md",
        ".claude/skills/new-market/SKILL.md",
    ]

    for path in skill_paths:
        text = _read(path)
        assert "docs/OPS_COMMANDS.md" in text, path


def test_edge_analysis_skill_matches_current_d0_xgb_posture():
    text = _read(".claude/skills/edge-analysis/SKILL.md")

    stale_phrases = [
        "no XGB in production yet",
        "XGB backtesting in progress",
        "US D-0 killed",
        "Strategy J has only 2 resolved dates",
    ]
    for phrase in stale_phrases:
        assert phrase not in text

    assert "D0 XGB running-max is live" in text
    assert "May 21 or May 22" in text
    assert "scripts.report_d0_xgb_running_max_metrics" in text


def test_ops_commands_doc_lists_canonical_commands_and_clean_windows():
    text = _read("docs/OPS_COMMANDS.md")

    assert "# Polymarket Ops Commands" in text
    for heading in ["## /health", "## /validate", "## /edge-analysis", "## /post-reset", "## /new-market"]:
        assert heading in text
    assert "May 21 or May 22" in text
    assert "What | Why | How" in text
    assert "uv run python -m scripts.reconcile_live --api-check" in text


def test_codex_skill_installer_has_safe_default_copy_mode():
    text = _read("scripts/install_codex_ops_skill.py")

    assert "SOURCE = REPO_ROOT / \".codex\" / \"skills\" / \"polymarket-ops\"" in text
    assert "DEST = Path.home() / \".codex\" / \"skills\" / \"polymarket-ops\"" in text
    assert "--dry-run" in text
    assert "copytree" in text
