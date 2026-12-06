"""Tests for `scripts/sync_agents.py` (canonical `.agent/` specs -> Claude/Gemini adapters)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts import sync_agents

GATED_OR_IMMUTABLE_FILES: frozenset[str] = frozenset(
    {
        "src/__init__.py",
        "src/core/security.py",
        "scripts/security_guard.py",
        "tests/__init__.py",
        "tests/unit/__init__.py",
        "tests/integration/__init__.py",
        "tests/unit/test_security.py",
        "tests/unit/test_security_guard.py",
    }
)
GATED_OR_IMMUTABLE_PREFIXES: tuple[str, ...] = ("tests/fixtures/",)
GENERATED_ADAPTER_PREFIXES: tuple[str, ...] = (
    ".claude/agents/",
    ".gemini/agents/",
)
GENERATED_ADAPTER_FILES: frozenset[str] = frozenset({".gemini/settings.json"})


def test_generated_agent_adapters_are_in_sync() -> None:
    rendered = sync_agents.render_all()
    stale = sync_agents.stale_files(rendered)
    assert stale == [], f"run `make agents-sync`: {stale}"


def test_every_agent_renders_for_both_platforms() -> None:
    agents = sync_agents.load_agents()
    names = {a.name for a in agents}
    assert {"broker-storage-eng", "quant-analytics-eng", "ui-frontend-eng"} <= names
    assert {
        "doc-sync-auditor",
        "qa-git-runner",
        "qa-usability-eng",
        "safety-reviewer",
        "ux-ui-reviewer",
        "refactoring-specialist",
        "performance-optimizer",
    } <= names
    rendered = sync_agents.render_all()
    assert len(rendered) == 2 * len(agents) + 1  # + .gemini/settings.json
    for path, content in rendered.items():
        if path.suffix == ".json":
            continue
        assert content.startswith("---\n"), path
        assert "[HANDOFF" in content, path


def _matches_ownership_pattern(rel_path: str, pattern: str) -> bool:
    clean = pattern.strip()
    if not clean or " " in clean:
        return False
    if clean.endswith("/"):
        return rel_path.startswith(clean)
    return rel_path == clean


def test_tracked_repo_files_have_unique_agent_ownership() -> None:
    root = sync_agents.ROOT
    proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    repo_files = sorted(line.strip() for line in proc.stdout.splitlines() if line.strip())
    assert repo_files, "expected git ls-files output"

    agents = sync_agents.load_agents()
    by_name = {a.name: a for a in agents}
    assert by_name["qa-usability-eng"].owns == ("tests/e2e/",)

    unowned: list[str] = []
    overlaps: list[str] = []
    for rel_path in repo_files:
        if rel_path in GENERATED_ADAPTER_FILES or rel_path.startswith(GENERATED_ADAPTER_PREFIXES):
            continue
        if rel_path in GATED_OR_IMMUTABLE_FILES or rel_path.startswith(GATED_OR_IMMUTABLE_PREFIXES):
            continue
        owners = [
            agent.name
            for agent in agents
            if any(_matches_ownership_pattern(rel_path, pat) for pat in agent.owns)
        ]
        if not owners:
            unowned.append(rel_path)
        elif len(owners) > 1:
            overlaps.append(f"{rel_path}: {owners}")

    assert unowned == [], f"Unowned repo files: {unowned}"
    assert overlaps == [], f"Overlapping agent ownership: {overlaps}"


def test_read_only_agents_have_no_mutation_tools() -> None:
    by_name = {a.name: a for a in sync_agents.load_agents()}
    for name in (
        "safety-reviewer",
        "ux-ui-reviewer",
        "refactoring-specialist",
        "performance-optimizer",
        "qa-git-runner",
    ):
        assert not {"edit", "write"} & set(by_name[name].tools), name


def test_unknown_profile_is_rejected(tmp_path: Path) -> None:
    spec = tmp_path / "bad-agent.md"
    spec.write_text(
        "---\nname: bad-agent\ndescription: x\nprofile: nope\ntools: [read]\n"
        "owns: []\nforbidden: []\n---\nbody\n",
        encoding="utf-8",
    )
    agents = [sync_agents.parse_agent(spec)]
    with pytest.raises(sync_agents.AgentSpecError, match="unknown profile"):
        sync_agents.validate(agents, sync_agents.load_models())


def test_name_must_match_filename(tmp_path: Path) -> None:
    spec = tmp_path / "file-name.md"
    spec.write_text(
        "---\nname: other-name\ndescription: x\nprofile: fast-executor\ntools: []\n"
        "owns: []\nforbidden: []\n---\nbody\n",
        encoding="utf-8",
    )
    with pytest.raises(sync_agents.AgentSpecError, match="match filename"):
        sync_agents.parse_agent(spec)


def test_gemini_thinking_overrides_follow_profiles() -> None:
    models = sync_agents.load_models()
    agents = sync_agents.load_agents()
    settings = json.loads(sync_agents.render_gemini_settings(agents, models, {"ui": {"x": 1}}))
    assert settings["ui"] == {"x": 1}  # unrelated user settings preserved
    assert set(models["gemini_models"].values()) >= {
        "gemini-4-neon",
        "gemini-4-argon",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
    }
    overrides = settings["agents"]["overrides"]
    allowed_levels = {"LOW", "MEDIUM", "HIGH", "XHIGH"}
    for agent in agents:
        gem = models["profiles"][agent.profile]["gemini"]
        cfg = overrides[agent.name]["modelConfig"]["generateContentConfig"]["thinkingConfig"]
        assert cfg == gem["thinking_config"]
        assert gem["model"] in set(models["gemini_models"].values())
        assert set(cfg) == {"thinkingLevel"}  # all profiles use the Gemini 3.x/4 level style
        assert cfg["thinkingLevel"] in allowed_levels
        if gem["model"] == "gemini-4-argon":
            assert cfg["thinkingLevel"] == "HIGH"
        if gem["model"] == "gemini-3.8-flash":
            assert cfg == {"thinkingLevel": "HIGH"}

    assert models["profiles"]["deep-reasoning"]["gemini"]["model"] == "gemini-4-argon"
    assert models["profiles"]["balanced-coding"]["gemini"]["model"] == "gemini-4-hydrogen"
    assert models["profiles"]["balanced-coding"]["gemini"]["thinking_config"] == {
        "thinkingLevel": "MEDIUM"
    }
    assert models["profiles"]["precise-writer"]["gemini"]["model"] == "gemini-4-hydrogen"
    assert models["profiles"]["precise-writer"]["gemini"]["thinking_config"] == {
        "thinkingLevel": "MEDIUM"
    }
    assert models["profiles"]["fast-executor"]["gemini"]["model"] == "gemini-4-hydrogen"
    assert models["profiles"]["fast-executor"]["gemini"]["thinking_config"] == {
        "thinkingLevel": "LOW"
    }
