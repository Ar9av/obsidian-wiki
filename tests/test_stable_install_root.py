"""A stable alias in OBSIDIAN_WIKI_REPO survives setup and upgrades (#405)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from obsidian_wiki import cli


def _install(root: Path, version: str) -> Path:
    """A versioned wheel install; returns its package dir."""
    pkg = root / version / "obsidian_wiki"
    skill = pkg / "_data" / "skills" / "wiki-query"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(f"{version}\n", encoding="utf-8")
    return pkg


def _point_latest(root: Path, version: str) -> None:
    latest = root / "latest"
    if latest.is_symlink():
        latest.unlink()
    try:
        latest.symlink_to(version, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config"
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", path)
    monkeypatch.setattr(cli, "_SYMLINK_FALLBACK", False)
    return path


def test_alias_is_kept_across_an_upgrade(tmp_path, monkeypatch, config) -> None:
    installs = tmp_path / "installs"
    old = _install(installs, "1.0.0")
    _point_latest(installs, "1.0.0")
    alias = installs / "latest" / "obsidian_wiki" / "_data"
    config.write_text(f'OBSIDIAN_WIKI_REPO="{alias}"\n', encoding="utf-8")
    monkeypatch.setattr(cli, "_pkg_dir", lambda: old.resolve())
    agent = tmp_path / "agent"

    cli.write_config("/vault", quiet=True)
    cli.install_skills(agent, "agent", quiet=True)

    assert cli._read_config_value("OBSIDIAN_WIKI_REPO") == str(alias)
    link = agent / "wiki-query"
    if not link.is_symlink():
        pytest.skip("skills were copied, not linked")
    assert "latest" in os.readlink(link)

    new = _install(installs, "2.0.0")
    _point_latest(installs, "2.0.0")
    monkeypatch.setattr(cli, "_pkg_dir", lambda: new.resolve())
    # The link follows the upgrade before any obsidian-wiki command has run.
    assert (link / "SKILL.md").read_text(encoding="utf-8") == "2.0.0\n"

    cli.write_config("/vault", quiet=True)
    cli.install_skills(agent, "agent", quiet=True)

    assert cli._read_config_value("OBSIDIAN_WIKI_REPO") == str(alias)
    assert "latest" in os.readlink(link)


@pytest.mark.parametrize("configured", ["other-install", "missing", "relative", "empty"])
def test_a_path_that_is_not_the_running_install_is_replaced(
    tmp_path, monkeypatch, config, configured: str
) -> None:
    installs = tmp_path / "installs"
    old = _install(installs, "1.0.0")
    running = _install(installs, "2.0.0").resolve()
    value = {
        "other-install": str(old / "_data"),
        "missing": str(tmp_path / "gone"),
        "relative": "obsidian_wiki/_data",
        "empty": "",
    }[configured]
    config.write_text(f'OBSIDIAN_WIKI_REPO="{value}"\n', encoding="utf-8")
    monkeypatch.setattr(cli, "_pkg_dir", lambda: running)
    monkeypatch.chdir(running.parent)  # a relative value must not match by luck of the cwd

    cli.write_config("/vault", quiet=True)

    assert cli._read_config_value("OBSIDIAN_WIKI_REPO") == str(running / "_data")
