"""The standing rules setup adds to each agent's global instruction file."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki import agent_rules as ar

REPO = Path(__file__).resolve().parents[1]


def _statuses(entries: list) -> dict:
    return {entry["agent"]: entry["status"] for entry in entries}


def test_install_keeps_the_users_text_is_idempotent_and_remove_restores_it(tmp_path: Path) -> None:
    claude, codex = tmp_path / ".claude" / "CLAUDE.md", tmp_path / ".codex" / "AGENTS.md"
    claude.parent.mkdir()
    codex.parent.mkdir()
    claude.write_bytes(b"# Mine\r\nUse tabs.\r\n")

    assert _statuses(ar.install(tmp_path)) == {"Claude Code": "added", "Codex": "added"}
    once = claude.read_bytes()
    assert once.startswith(b"# Mine\r\nUse tabs.") and ar.RULES.encode() in once
    assert _statuses(ar.install(tmp_path)) == {"Claude Code": "current", "Codex": "current"}
    assert claude.read_bytes() == once

    # An older copy is replaced where it stands, with text on both sides kept.
    claude.write_text(f"# Mine\n\n{ar.START}\nold rules\n{ar.END}\n\n# After\n", encoding="utf-8")
    assert _statuses(ar.install(tmp_path))["Claude Code"] == "updated"
    text = claude.read_text(encoding="utf-8")
    assert "old rules" not in text and text.startswith("# Mine\n") and text.endswith("# After\n")

    assert _statuses(ar.remove(tmp_path)) == {"Claude Code": "removed", "Codex": "removed"}
    assert claude.read_text(encoding="utf-8") == "# Mine\n\n# After\n"
    assert codex.read_text(encoding="utf-8") == ""
    assert ar.remove(tmp_path) == []


def test_install_writes_where_the_agent_really_looks(tmp_path: Path) -> None:
    for folder in (".codex", ".config/opencode", ".kiro", ".pi/agent"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / ".codex" / "AGENTS.override.md").write_text("override\n", encoding="utf-8")
    (tmp_path / ".pi" / "agent" / "CLAUDE.md").write_text("pi\n", encoding="utf-8")
    ar.install(tmp_path)
    # Codex and Pi read one file: a new AGENTS.md would be ignored, or hide the user's.
    assert ar.RULES in (tmp_path / ".codex" / "AGENTS.override.md").read_text(encoding="utf-8")
    assert not (tmp_path / ".codex" / "AGENTS.md").exists()
    assert ar.RULES in (tmp_path / ".pi" / "agent" / "CLAUDE.md").read_text(encoding="utf-8")
    assert not (tmp_path / ".pi" / "agent" / "AGENTS.md").exists()
    # OpenCode reads ~/.claude/CLAUDE.md until it has its own file.
    assert not (tmp_path / ".config" / "opencode" / "AGENTS.md").exists()
    assert (tmp_path / ".kiro" / "steering" / "obsidian-wiki.md").is_file()
    assert not (tmp_path / ".gemini").exists(), "agents that are not installed get nothing"


def test_install_leaves_hosted_damaged_and_unreadable_files_alone(tmp_path: Path) -> None:
    contents = {
        ".claude/CLAUDE.md": b"<!-- obsidian-wiki:start -->\nhosted rule\n<!-- obsidian-wiki:end -->\n",
        ".codex/AGENTS.md": b"<!-- obsidian-wiki-rules:start -->\nno end marker\nmy own text\n",
        ".gemini/GEMINI.md": b"\xff\xfe not utf-8",
    }
    for rel, data in contents.items():
        (tmp_path / rel).parent.mkdir()
        (tmp_path / rel).write_bytes(data)
    (tmp_path / ".copilot").mkdir()
    status = _statuses(ar.install(tmp_path))
    assert status["Claude Code"] == "hosted" and status["Codex"] == "damaged"
    assert status["Gemini CLI"].startswith("failed")
    assert status["GitHub Copilot CLI"] == "added", "one bad file must not stop the rest"
    assert _statuses(ar.remove(tmp_path))["Codex"] == "damaged"
    for rel, data in contents.items():
        assert (tmp_path / rel).read_bytes() == data


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_install_writes_through_a_symlink_once(tmp_path: Path) -> None:
    shared = tmp_path / "dotfiles.md"
    shared.write_text("shared\n", encoding="utf-8")
    for link in (tmp_path / ".claude" / "CLAUDE.md", tmp_path / ".codex" / "AGENTS.md"):
        link.parent.mkdir()
        link.symlink_to(shared)
    assert len(ar.install(tmp_path)) == 1
    assert (tmp_path / ".claude" / "CLAUDE.md").is_symlink()
    assert shared.read_text(encoding="utf-8").count(ar.RULES) == 1


def _setup(tmp_path: Path, *flags: str, **env: str) -> str:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    proc = subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", "setup", "--vault", str(tmp_path / "brain"), "--no-hooks", *flags],
        capture_output=True, text=True, timeout=300, encoding="utf-8", stdin=subprocess.DEVNULL,
        env={**os.environ, "HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
             "PYTHONPATH": str(REPO), "PYTHONUTF8": "1", **env},
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_setup_adds_the_rules_by_default_and_can_be_told_not_to(tmp_path: Path) -> None:
    claude = tmp_path / "home" / ".claude" / "CLAUDE.md"
    assert "skipped (--no-rules)" in _setup(tmp_path, "--no-rules")
    assert "skipped (--project-only)" in _setup(tmp_path, "--project-only")
    assert "skipped (OBSIDIAN_AGENT_RULES=off)" in _setup(tmp_path, OBSIDIAN_AGENT_RULES="off")
    assert not claude.exists()
    out = _setup(tmp_path)
    assert str(claude) in out and "obsidian-wiki rules remove" in out
    assert ar.RULES in claude.read_text(encoding="utf-8")


def test_every_skill_the_rules_name_exists() -> None:
    for name in ("wiki-query", "wiki-update", "wiki-capture", "wiki-ingest"):
        assert name in ar.RULES and (REPO / "skills" / name / "SKILL.md").is_file()


def test_the_rules_say_which_vault_and_forbid_forcing_a_limit() -> None:
    """An unattended session once wrote to the global vault past a project's .env, and raised hot.md's word cap."""
    vault = ar.RULES.index("nearest `.env`")
    assert vault < ar.RULES.index("global config") < ar.RULES.index("wiki-query")
    assert "do not raise the limit" in ar.RULES


def test_grok_build_rules_land_only_where_they_are_not_already_loaded(tmp_path: Path) -> None:
    """Grok reads ~/.claude/CLAUDE.md through its Claude compatibility scan, so a
    second file of ours would load the same rules twice."""
    (tmp_path / ".grok").mkdir()

    # No instructions anywhere: create the file so Grok-only users get the rules.
    assert _statuses(ar.install(tmp_path)) == {"Grok Build": "added"}
    assert ar.RULES in (tmp_path / ".grok" / "AGENTS.md").read_text(encoding="utf-8")
    assert _statuses(ar.install(tmp_path)) == {"Grok Build": "current"}

    # A user's own file: keep it, do not create a second one.
    home = tmp_path
    (home / ".grok" / "AGENTS.md").unlink()
    (home / ".claude").mkdir()
    (home / ".claude" / "CLAUDE.md").write_text("# Mine\n", encoding="utf-8")
    assert _statuses(ar.install(home)) == {"Claude Code": "added"}
    assert not (home / ".grok" / "AGENTS.md").exists()

    # A file Grok already has wins over the compatibility scan.
    (home / ".grok" / "AGENTS.md").write_text("# Mine\n", encoding="utf-8")
    assert _statuses(ar.install(home)) == {"Claude Code": "current", "Grok Build": "added"}
    text = (home / ".grok" / "AGENTS.md").read_text(encoding="utf-8")
    assert text.startswith("# Mine\n") and ar.RULES in text

    # remove() restores both files and touches nothing else.
    assert _statuses(ar.remove(home)) == {"Claude Code": "removed", "Grok Build": "removed"}
    assert (home / ".grok" / "AGENTS.md").read_text(encoding="utf-8") == "# Mine\n"
    assert (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "# Mine\n"
