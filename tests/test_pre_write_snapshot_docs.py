"""Contract tests for destructive-skill pre-write snapshots."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SKILL_PATHS = (
    "skills/cross-linker/SKILL.md",
    "skills/wiki-dedup/SKILL.md",
    "skills/wiki-lint/SKILL.md",
)


def _skill_texts() -> list[tuple[str, str]]:
    return [
        (path, (ROOT / path).read_text(encoding="utf-8"))
        for path in SKILL_PATHS
    ]


def _snapshot_block(path: str) -> str:
    text = (ROOT / path).read_text(encoding="utf-8")
    return re.search(r"```bash\n(VAULT_REAL_PATH=.*?)```", text, re.DOTALL).group(1)


def _bash() -> str:
    if os.name != "nt":
        found = shutil.which("bash")
    else:
        # `bash` on PATH may be the WSL launcher; Git Bash ships beside git.
        git = Path(shutil.which("git") or "git")
        found = next((str(p / "bin" / "bash.exe") for p in git.parents
                      if (p / "bin" / "bash.exe").is_file()), None)
    if not found:
        pytest.skip("bash not available")
    return found


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q")
    (path / "page.md").write_text("one\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "init")
    return path


def _run_snapshot(skill: str, vault: Path) -> subprocess.CompletedProcess:
    script = _snapshot_block(skill) + 'echo "SHA=$SNAPSHOT_SHA"\n'
    # Bytes, so Windows does not turn the newlines into CRLF.
    return subprocess.run(
        [_bash(), "-s"], input=script.encode("utf-8"), capture_output=True,
        env={**os.environ, "OBSIDIAN_VAULT_PATH": str(vault)},
    )


@pytest.mark.parametrize("skill", SKILL_PATHS)
def test_clean_vault_records_head(skill: str, tmp_path: Path) -> None:
    vault = _repo(tmp_path / "vault")
    result = _run_snapshot(skill, vault)
    assert result.returncode == 0, result.stderr
    assert result.stdout.decode().strip() == f"SHA={_git(vault, 'rev-parse', 'HEAD')}"


@pytest.mark.parametrize("skill", SKILL_PATHS)
@pytest.mark.parametrize("change", ["modified", "staged", "untracked"])
def test_dirty_vault_stops_without_committing(skill: str, change: str, tmp_path: Path) -> None:
    vault = _repo(tmp_path / "vault")
    name = "unrelated.md" if change == "untracked" else "page.md"
    (vault / name).write_text("work in progress\n", encoding="utf-8")
    if change == "staged":
        _git(vault, "add", name)
    before = (_git(vault, "rev-parse", "HEAD"), _git(vault, "status", "--porcelain"))

    result = _run_snapshot(skill, vault)

    assert result.returncode == 1
    assert name in result.stderr.decode()
    assert "abort the skill without writing any vault files" in result.stderr.decode()
    assert (_git(vault, "rev-parse", "HEAD"), _git(vault, "status", "--porcelain")) == before


@pytest.mark.parametrize("skill", SKILL_PATHS)
def test_snapshot_only_runs_for_standalone_vault_repositories(skill: str, tmp_path: Path) -> None:
    vault = _repo(tmp_path / "project") / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("dirty\n", encoding="utf-8")
    result = _run_snapshot(skill, vault)
    assert result.returncode == 0, result.stderr
    assert result.stdout.decode().strip() == "SHA="


def test_snapshot_records_an_actionable_rollback_point() -> None:
    for path, text in _skill_texts():
        assert 'SNAPSHOT_SHA=$(git -C "$OBSIDIAN_VAULT_PATH" rev-parse HEAD)' in text, path
        assert 'reset --hard "$SNAPSHOT_SHA"' in text, path
        assert "clean -fd" in text, path
