"""An agent started inside a vault must use that vault, not the default one."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki.cli import scaffold_vault
from obsidian_wiki.client import resolve_vault

REPO = Path(__file__).resolve().parents[1]
needs_bash = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs bash")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A home whose default vault is `default`, next to a second vault, `other`."""
    home = tmp_path.resolve() / "home"
    for name in ("default", "other"):
        scaffold_vault(home / name)
    config = home / ".config" / "obsidian-wiki"
    config.mkdir(parents=True)
    (config / "config").write_text(
        f"OBSIDIAN_VAULT_PATH={home / 'default'}\nOBSIDIAN_ALLOWED_LIFECYCLES=default-only\n", encoding="utf-8"
    )
    return home


def _env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"OBSIDIAN_VAULT_PATH", "XDG_CONFIG_HOME"}}
    return {**env, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(REPO),
            "OBSIDIAN_WIKI_NO_UPDATE_CHECK": "1"}


def _cli(home: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "obsidian_wiki.cli", *args], cwd=cwd, env=_env(home),
                          capture_output=True, text=True, encoding="utf-8")


def _vault_used(home: Path, cwd: Path) -> str:
    out = _cli(home, cwd, "memory", "status").stdout
    return Path(out.splitlines()[0].split(":", 1)[1].strip()).name


def test_cli_uses_the_vault_it_is_run_in(home: Path) -> None:
    other = home / "other"
    assert _vault_used(home, other) == "other"
    assert _vault_used(home, other / "concepts") == "other"
    assert _vault_used(home, home) == "default"

    assert _cli(home, other, "memory", "todo", "add", "typed in other").returncode == 0
    assert "typed in other" in (other / "_meta" / "todos.md").read_text(encoding="utf-8")
    default_todos = home / "default" / "_meta" / "todos.md"
    assert not default_todos.exists() or "typed in other" not in default_todos.read_text(encoding="utf-8")


def test_query_uses_the_vault_it_is_run_in(home: Path) -> None:
    page = "---\ntitle: Zebra limiter\nsummary: Token bucket.\n---\n\n# Zebra limiter\n"
    (home / "other" / "concepts" / "zebra-limiter.md").write_text(page, encoding="utf-8")
    assert "zebra-limiter" in _cli(home, home / "other", "query", "zebra limiter", "--json").stdout
    assert "zebra-limiter" not in _cli(home, home, "query", "zebra limiter", "--json").stdout


def test_nearest_wins_between_a_vault_and_a_dot_env(home: Path) -> None:
    default, other = home / "default", home / "other"
    (home / ".env").write_text(f"OBSIDIAN_VAULT_PATH={default}\n", encoding="utf-8")
    assert _vault_used(home, other) == "other"
    (other / ".env").write_text(f"OBSIDIAN_VAULT_PATH={default}\n", encoding="utf-8")
    assert _vault_used(home, other) == "default"


def test_a_rebuild_archive_is_not_a_vault(home: Path) -> None:
    archive = home / "other" / "_archives" / "2026-12-01T00-00-00Z"
    archive.mkdir(parents=True)
    for name in (".manifest.json", "index.md"):
        shutil.copy(home / "other" / name, archive / name)
    assert _vault_used(home, archive) == "other"


def test_settings_come_only_from_the_config_that_names_the_vault(home: Path) -> None:
    def schema(cwd: Path) -> str:
        return _cli(home, cwd, "lint", "--json").stdout

    assert "default-only" in schema(home / "default")
    assert "default-only" not in schema(home / "other")
    named = home / ".config" / "obsidian-wiki" / "config.work"
    named.write_text(f"OBSIDIAN_VAULT_PATH={home / 'other'}\nOBSIDIAN_ALLOWED_LIFECYCLES=work-only\n", encoding="utf-8")
    assert "work-only" in schema(home / "other")
    # A project `.env` next to its own vault keeps its settings from inside that vault.
    (home / ".env").write_text(f"OBSIDIAN_VAULT_PATH={home / 'other'}\nOBSIDIAN_ALLOWED_LIFECYCLES=env-only\n", encoding="utf-8")
    assert "env-only" in schema(home / "other")


def test_link_format_does_not_leak_from_the_default_vault(home: Path) -> None:
    with (home / ".config" / "obsidian-wiki" / "config").open("a", encoding="utf-8") as config:
        config.write("OBSIDIAN_LINK_FORMAT=markdown\n")
    for name, link in (("default", "](concepts/zebra.md)"), ("other", "[[concepts/zebra")):
        (home / name / "concepts" / "zebra.md").write_text("---\ntitle: Zebra\nsummary: Stripes.\n---\n", encoding="utf-8")
        assert _cli(home, home / name, "memory", "index").returncode == 0
        assert link in (home / name / "index.md").read_text(encoding="utf-8")


def test_python_client_uses_the_vault_it_is_run_in(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(home / "other" / "concepts")
    assert resolve_vault() == home / "other"
    monkeypatch.chdir(home)
    assert resolve_vault() == home / "default"


@needs_bash
def test_recap_hook_and_daily_script_use_the_vault_they_are_run_in(home: Path) -> None:
    other = home / "other"
    _cli(home, other, "memory", "todo", "add", "typed in other")
    hook = subprocess.run(["bash", str(REPO / ".claude/hooks/wiki-session-recap.sh")], cwd=other / "concepts",
                          env=_env(home), capture_output=True, text=True, input="{}")
    assert f"SessionStart hook from {other}." in hook.stdout

    subprocess.run(["bash", str(REPO / "scripts/daily-update.sh")], cwd=other, env=_env(home), capture_output=True)
    state = home / ".config" / "obsidian-wiki" / "state"
    assert [p.read_text(encoding="utf-8").strip() for p in state.glob("*/.vault_path")] == [str(other)]
