"""Tests for the session-hook installer (`obsidian_wiki.hooks`).

The property that matters: a normal install must actually get both hooks,
without ever damaging a user's own Claude Code settings. Every test runs
against a throwaway HOME.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki import hooks as hk


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


def _settings(home: Path) -> dict:
    return json.loads(hk.settings_path(home).read_text(encoding="utf-8"))


def _commands(home: Path, event: str) -> list:
    return hk._registered_commands(_settings(home), event)


#: What a plain `hooks install` registers: everything but the opt-in hooks.
DEFAULT_HOOKS = [(event, name) for event, name in hk.HOOKS if event not in hk.OPT_IN]


def test_both_hooks_are_bundled_and_executable() -> None:
    for _event, name in hk.HOOKS:
        script = hk.hook_script(name)
        assert script is not None, f"{name} not found in the package or checkout"
        # Windows has no exec bit; the registered command runs `bash <script>`.
        if os.name != "nt":
            assert script.stat().st_mode & 0o111, f"{name} is not executable"


def test_install_registers_both_hooks_on_a_fresh_home(home: Path) -> None:
    result = hk.install(home)
    assert sorted(result["added"]) == sorted(name for _, name in DEFAULT_HOOKS)
    assert result["missing"] == []
    for event, name in DEFAULT_HOOKS:
        assert any(name in command for command in _commands(home, event))
    assert "UserPromptSubmit" not in _settings(home)["hooks"], "per-prompt recall is opt-in"


def test_the_opt_in_recall_hook_installs_only_when_named(home: Path) -> None:
    result = hk.install(home, only="UserPromptSubmit")
    assert result["added"] == ["wiki-prompt-recall.sh"]
    assert set(_settings(home)["hooks"]) == {"UserPromptSubmit"}
    hk.install(home)
    assert set(_settings(home)["hooks"]) == {event for event, _ in hk.HOOKS}
    assert sorted(hk.uninstall(home)["removed"]) == sorted({name for _, name in hk.HOOKS})


def test_install_is_idempotent(home: Path) -> None:
    hk.install(home)
    before = _settings(home)
    result = hk.install(home)
    assert result["added"] == []
    assert sorted(result["already"]) == sorted(name for _, name in DEFAULT_HOOKS)
    assert _settings(home) == before


def test_install_appends_and_never_clobbers_a_users_own_hook(home: Path) -> None:
    path = hk.settings_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "echo mine"}]}]},
    }), encoding="utf-8")

    hk.install(home)
    data = _settings(home)
    assert data["permissions"] == {"allow": ["Bash(ls)"]}, "unrelated settings must survive"
    stop = _commands(home, "Stop")
    assert any("echo mine" in command for command in stop)
    assert sum("wiki-stop-capture" in command for command in stop) == 1


def test_a_hook_registered_under_another_path_counts_as_registered(home: Path) -> None:
    """The repo's own settings.json uses a relative path; don't double-register."""
    path = hk.settings_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"hooks": {"SessionStart": [
        {"matcher": "", "hooks": [{"type": "command", "command": "bash .claude/hooks/wiki-session-recap.sh"}]}
    ]}}), encoding="utf-8")
    result = hk.install(home)
    assert "wiki-session-recap.sh" in result["already"]
    assert sum("wiki-session-recap" in c for c in _commands(home, "SessionStart")) == 1


def test_uninstall_removes_only_ours(home: Path) -> None:
    hk.install(home)
    path = hk.settings_path(home)
    data = _settings(home)
    data["hooks"]["Stop"].append({"matcher": "", "hooks": [{"type": "command", "command": "echo mine"}]})
    path.write_text(json.dumps(data), encoding="utf-8")

    result = hk.uninstall(home)
    assert sorted(result["removed"]) == sorted({name for _, name in DEFAULT_HOOKS})
    data = _settings(home)
    assert "SessionStart" not in data["hooks"]
    assert _commands(home, "Stop") == ["echo mine"]


def test_uninstall_on_a_clean_home_is_a_noop(home: Path) -> None:
    assert hk.uninstall(home)["removed"] == []
    assert not hk.settings_path(home).exists()


def test_only_limits_the_action_to_one_event(home: Path) -> None:
    result = hk.install(home, only="SessionStart")
    assert result["added"] == ["wiki-session-recap.sh", "wiki-auto-sync.sh"]
    assert "Stop" not in _settings(home)["hooks"]


def test_malformed_settings_are_refused_not_overwritten(home: Path) -> None:
    path = hk.settings_path(home)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        hk.install(home)
    assert path.read_text(encoding="utf-8") == "{not json"


def test_status_reports_each_hook(home: Path) -> None:
    assert [e.registered for e in hk.status(home)] == [False] * 6
    hk.install(home)
    entries = hk.status(home)
    assert [e.event for e in entries] == ["SessionStart", "SessionStart", "UserPromptSubmit", "PreCompact", "Stop", "Stop"]
    assert all(e.bundled and e.executable for e in entries)
    assert [e.registered for e in entries] == [True, True, False, True, True, True]


def test_reachability_reports_a_path_the_hook_can_use() -> None:
    reach = hk.reachability()
    # In the test interpreter the package is importable by definition; the
    # contract is that the dict says how, not that it is always true.
    assert set(reach) >= {"console_script", "python3_can_import", "reachable", "hint"}
    assert isinstance(reach["reachable"], bool)
    assert (reach["hint"] == "") == reach["reachable"]


def test_cli_status_exits_nonzero_until_installed(home: Path) -> None:
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    before = subprocess.run([sys.executable, "-m", "obsidian_wiki.cli", "hooks", "status"],
                            capture_output=True, text=True, env=env)
    assert before.returncode == 1
    assert "NOT registered" in before.stdout

    installed = subprocess.run([sys.executable, "-m", "obsidian_wiki.cli", "hooks", "install", "--json"],
                               capture_output=True, text=True, env=env)
    assert installed.returncode == 0, installed.stderr
    assert json.loads(installed.stdout)["added"]

    after = subprocess.run([sys.executable, "-m", "obsidian_wiki.cli", "hooks", "status", "--json"],
                           capture_output=True, text=True, env=env)
    if os.name == "nt" and not json.loads(after.stdout)["reachability"]["reachable"]:
        # The hooks find the package via `obsidian-wiki` or `python3`; a source
        # checkout on Windows has neither (python.org ships only python.exe).
        pytest.skip("hooks cannot reach obsidian_wiki without python3 on Windows")
    assert after.returncode == 0, "an unregistered opt-in hook must not fail status"
    data = json.loads(after.stdout)
    assert all(entry["registered"] for entry in data["hooks"] if entry["event"] not in hk.OPT_IN)


def test_memory_and_hooks_commands_do_not_print_the_stale_install_nag(home: Path, tmp_path: Path) -> None:
    """Those commands run from the SessionStart hook and from every write
    skill; a two-line warning on each call was noise, not signal."""
    vault = tmp_path / "vault"
    vault.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    for args in (["memory", "status", "--vault", str(vault)], ["hooks", "status"]):
        proc = subprocess.run([sys.executable, "-m", "obsidian_wiki.cli", *args],
                              capture_output=True, text=True, env=env)
        assert "setup has never been run" not in proc.stderr, args
        assert "Run: obsidian-wiki setup" not in proc.stderr, args


def test_setup_registers_the_hooks_by_default(tmp_path: Path) -> None:
    """Registration used to be a separate step people did not know about."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    proc = subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", "setup",
         "--vault", str(tmp_path / "brain"), "--project-only"],
        capture_output=True, text=True, env=env, timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Session hooks:" in proc.stdout
    assert all(entry.registered for entry in hk.status(home) if entry.event not in hk.OPT_IN)


def test_setup_honours_no_hooks(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    proc = subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", "setup",
         "--vault", str(tmp_path / "brain"), "--project-only", "--no-hooks"],
        capture_output=True, text=True, env=env, timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    assert "skipped (--no-hooks)" in proc.stdout
    assert not any(entry.registered for entry in hk.status(home))


def test_the_registered_command_pins_the_installing_interpreter(home: Path) -> None:
    """A venv/pipx install puts `obsidian-wiki` somewhere a hook's PATH lacks.

    Without pinning, the hooks register fine and silently do nothing — the
    worst outcome, because a quiet hook is invisible from inside a session.
    Only a clean-venv install surfaced this; the test suite runs from a source
    tree where the ambient PATH happens to work.
    """
    hk.install(home)
    command = _commands(home, "SessionStart")[0]
    assert command.startswith('PATH="')
    assert hk._git_bash_path(Path(sys.executable).parent) in command


def test_the_pinned_path_is_not_symlink_resolved() -> None:
    """A venv's bin/python3 is a symlink to the system interpreter, so
    resolving it hands back /usr/bin — an install without the package."""
    bin_dir = hk._bin_dir()
    assert bin_dir == Path(sys.executable).parent
    command = hk._command_for(Path("/x/hook.sh"))
    assert f'PATH="{hk._git_bash_path(Path(sys.executable).parent)}:$PATH"' in command


def test_reachability_searches_the_path_the_hook_will_get(home: Path) -> None:
    """Judging reachability against the ambient PATH would report a venv
    install as broken, or a broken one as fine."""
    reach = hk.reachability()
    if reach["console_script"]:
        assert str(Path(sys.executable).parent) in reach["console_script"] or reach["reachable"]
    assert isinstance(reach["reachable"], bool)


def test_windows_paths_are_written_in_git_bash_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code runs hooks in Git Bash, where `C:\\Users\\...` collapses to
    `C:Users...` — the backslashes are escapes — and the hook exits 127 (#265)."""
    # Build the paths *before* patching os.name. Python 3.9's pathlib picks the
    # flavour when a Path is instantiated, so `Path("C:/...")` while os.name is
    # "nt" tries to build a WindowsPath on posix and raises NotImplementedError.
    # 3.12 dropped that check, which is why this only broke the 3.9 CI leg. And
    # because `hk.os` is the global os module, the patch is process-wide: the
    # raise lands inside pytest's own failure reporting (`Path(os.getcwd())`),
    # surfacing as an INTERNALERROR that masks whatever actually failed.
    script = Path("C:/Users/Callum/h.sh")
    bin_dir = Path("C:/py/Scripts")
    monkeypatch.setattr(hk.os, "name", "nt")
    assert hk._git_bash_path(script) == "/c/Users/Callum/h.sh"
    monkeypatch.setattr(hk, "_bin_dir", lambda: bin_dir)
    command = hk._command_for(script)
    assert "\\" not in command
    assert command == 'PATH="/c/py/Scripts:$PATH" bash "/c/Users/Callum/h.sh"'


def test_the_script_path_is_quoted(home: Path) -> None:
    """Home directories have spaces in them."""
    hk.install(home)
    for event, name in DEFAULT_HOOKS:
        command = next(c for c in _commands(home, event) if name in c)
        assert f'"{hk._git_bash_path(hk.hook_script(name))}"' in command


def test_install_rewrites_a_backslash_registration(home: Path) -> None:
    """Pre-fix Windows installs look registered but can never run, so install
    must replace them instead of skipping them."""
    path = hk.settings_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"hooks": {"SessionStart": [
        {"matcher": "", "hooks": [
            {"type": "command", "command": "bash C:\\Users\\Callum\\wiki-session-recap.sh"},
            {"type": "command", "command": "echo mine"},
        ]}
    ]}}), encoding="utf-8")
    hk.install(home)
    commands = _commands(home, "SessionStart")
    assert "echo mine" in commands
    recap = [c for c in commands if "wiki-session-recap" in c]
    assert len(recap) == 1 and "\\" not in recap[0]


def _bash() -> str:
    """The bash that runs hooks. On Windows a bare `bash` can be WSL's launcher, which
    cannot run a hook script, so use the Git Bash next to `git` (the shell Claude Code uses)."""
    if os.name != "nt":
        return "bash"
    git = shutil.which("git")
    candidate = Path(git).parents[1] / "bin" / "bash.exe" if git else None
    if candidate is None or not candidate.is_file():
        pytest.skip("Git Bash not found")
    return str(candidate)


def test_precompact_hook_asks_the_summary_to_keep_capture_candidates() -> None:
    """Compaction drops findings before Stop can capture them; the hook's
    stdout is summary instructions, so it must ask for them and never block."""
    script = hk.hook_script("wiki-precompact-capture.sh")
    run = lambda env: subprocess.run(  # noqa: E731
        [_bash(), hk._git_bash_path(script)], input='{"trigger": "auto"}', capture_output=True,
        text=True, env={**os.environ, **env},
    )
    on = run({"WIKI_PRECOMPACT_CAPTURE": ""})
    assert on.returncode == 0
    assert "Wiki capture candidates" in on.stdout
    off = run({"WIKI_PRECOMPACT_CAPTURE": "off"})
    assert off.returncode == 0 and off.stdout == ""
