from pathlib import Path

import pytest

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
    assert "uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h" in text


def test_active_ops_skills_do_not_reintroduce_stale_counts_or_posture():
    paths = [
        ".claude/skills/health/SKILL.md",
        ".claude/skills/validate/SKILL.md",
        ".claude/skills/edge-analysis/SKILL.md",
        ".claude/skills/post-reset/SKILL.md",
        ".claude/skills/new-market/SKILL.md",
        ".codex/skills/polymarket-ops/SKILL.md",
        "docs/OPS_COMMANDS.md",
    ]
    stale_phrases = [
        "no XGB in production yet",
        "XGB backtesting in progress",
        "US D-0 killed",
        "Strategy J has only 2 resolved dates",
        "37 cities",
        "37/37",
        "44 cities",
    ]
    for path in paths:
        text = _read(path)
        for phrase in stale_phrases:
            assert phrase not in text, f"{phrase!r} found in {path}"


def test_validate_skill_lists_d0_xgb_live_checks():
    text = _read(".claude/skills/validate/SKILL.md")

    for expected in [
        "### D0 XGB Live Validation",
        "non_exact_d0_count",
        "accepted_policy_violation_count",
        "below_min_shares",
        "terminal_reason",
        "observed_max_source",
        "open_meteo_proxy",
    ]:
        assert expected in text


def test_ops_commands_doc_lists_canonical_commands_and_clean_windows():
    text = _read("docs/OPS_COMMANDS.md")

    assert "# Polymarket Ops Commands" in text
    for heading in [
        "## /health",
        "## /validate",
        "## /edge-analysis",
        "## /post-reset",
        "## /new-market",
    ]:
        assert heading in text
    assert "May 21 or May 22" in text
    assert "What | Why | How" in text
    assert "uv run python -m scripts.reconcile_live --api-check" in text
    assert "uv run python -m scripts.verify_fixed_tp_live_sell" in text
    assert "--position-id <v2_position_id>" in text
    assert "--max-shares 5" in text
    assert (
        "uv run python -m scripts.verify_fixed_tp_live_sell --position-id "
        "<v2_position_id> --max-shares 5 --execute --confirm "
        "LIVE_FIXED_TP_SELL"
    ) in text
    assert "script caps the SELL at 5 shares" in text
    assert "D0 XGB full-size METAR 20m pilot" in text
    assert "permits METAR source age `<=20m`" in text
    assert "keeps IEM/WU `<=15m`" in text
    assert "accepted_metar_15_20_live_policy_count" in text


def test_codex_skill_installer_has_safe_default_copy_mode():
    text = _read("scripts/install_codex_ops_skill.py")

    assert 'SOURCE = REPO_ROOT / ".codex" / "skills" / "polymarket-ops"' in text
    assert 'DEST = Path.home() / ".codex" / "skills" / "polymarket-ops"' in text
    assert "--dry-run" in text
    assert "--force" in text
    assert "copytree" in text


def test_codex_skill_installer_requires_force_for_different_existing_dest(tmp_path, monkeypatch):
    from scripts import install_codex_ops_skill

    source = tmp_path / "source"
    dest = tmp_path / "dest"
    source.mkdir()
    dest.mkdir()
    (source / "SKILL.md").write_text("source skill\n", encoding="utf-8")
    (dest / "SKILL.md").write_text("local edits\n", encoding="utf-8")

    monkeypatch.setattr(install_codex_ops_skill, "SOURCE", source)
    monkeypatch.setattr(install_codex_ops_skill, "DEST", dest)

    with pytest.raises(FileExistsError):
        install_codex_ops_skill.install()

    assert (dest / "SKILL.md").read_text(encoding="utf-8") == "local edits\n"

    install_codex_ops_skill.install(force=True)

    assert (dest / "SKILL.md").read_text(encoding="utf-8") == "source skill\n"
