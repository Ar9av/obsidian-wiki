"""Several machines and agents syncing one vault through git at the same moment.

Each clone stands for a machine (or an agent with its own checkout). They edit
the same notes, then all run `obsidian-wiki sync` at once: notes merge by the
wiki's rules, collisions become conflict copies, a rejected push retries, and
after a round everyone holds the same vault with nothing lost.
"""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from obsidian_wiki import cli
from obsidian_wiki.sync import configure_sync, run_sync


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _identify(repo: Path, name: str) -> None:
    _git(repo, "config", "user.email", f"{name}@example.com")
    _git(repo, "config", "user.name", name)


def _machines(tmp_path: Path, names=("one", "two", "three")) -> list[Path]:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    first = tmp_path / names[0]
    first.mkdir()
    _git(first, "init", "-q", "-b", "main")
    _identify(first, names[0])
    configure_sync(first, str(remote))
    (first / "a.md").write_text("para 1\n\npara 2\n\npara 3\n")
    (first / "same.md").write_text("title\nbody\nend\n")
    (first / "notes.md").write_text("---\ntitle: Notes\ntags: [seed]\nupdated: 2026-01-01\n---\n## Findings\n- seed\n\n## Next\n- later\n")
    (first / "log.md").write_text("# Log\n")
    (first / "index.md").write_text("# Index\n")
    assert run_sync(first)[0] == 0
    machines = [first]
    for name in names[1:]:
        clone = tmp_path / name
        subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
        _identify(clone, name)
        machines.append(clone)
    return machines


def _files(vault: Path) -> dict[str, str]:
    return {p.relative_to(vault).as_posix(): p.read_text() for p in sorted(vault.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(vault).parts and p.name != ".gitignore"}


def test_three_machines_sync_the_same_notes_at_once(tmp_path):
    machines = _machines(tmp_path)
    for number, vault in enumerate(machines, 1):
        name = vault.name
        (vault / "a.md").write_text((vault / "a.md").read_text().replace(f"para {number}\n", f"para {number} by {name}\n"))
        (vault / "same.md").write_text(f"title\nbody by {name}\nend\n")
        notes = (vault / "notes.md").read_text()
        notes = notes.replace("- seed\n", f"- seed\n- found by {name}\n").replace("tags: [seed]", f"tags: [seed, {name}]")
        (vault / "notes.md").write_text(notes.replace("updated: 2026-01-01", f"updated: 2026-01-0{number + 1}"))
        (vault / "log.md").write_text((vault / "log.md").read_text() + f"- {name} was here\n")
        (vault / "index.md").write_text(f"# Index\n- rebuilt by {name}\n")
        (vault / "_raw").mkdir()
        (vault / "_raw" / f"capture-{name}.md").write_text(f"# Capture from {name}\n")

    results = {}
    threads = [threading.Thread(target=lambda v=v: results.__setitem__(v.name, run_sync(v))) for v in machines]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(code == 0 for code, _ in results.values()), results
    for _ in range(2):
        for vault in machines:
            assert run_sync(vault)[0] == 0

    everyone = [_files(vault) for vault in machines]
    assert everyone[0] == everyone[1] == everyone[2], "every machine holds the same vault"
    files = everyone[0]
    names = [vault.name for vault in machines]
    assert files["a.md"] == "para 1 by one\n\npara 2 by two\n\npara 3 by three\n"
    assert all(f"- found by {n}\n" in files["notes.md"] for n in names)
    assert "updated: 2026-01-04" in files["notes.md"] and "tags: [seed, " in files["notes.md"]
    assert all(n in files["notes.md"].split("\n")[2] for n in names), "tags union"
    assert all(f"- {n} was here\n" in files["log.md"] for n in names)
    assert files["index.md"].startswith("# Index\n- rebuilt by ") and not any("index.sync-conflict" in p for p in files)
    assert all(f"_raw/capture-{n}.md" in files for n in names)
    # The same line from three machines: one version stays, the other two are conflict copies.
    copies = [p for p in files if p.startswith("same.sync-conflict-")]
    assert len(copies) == 2
    kept = files["same.md"] + "".join(files[c] for c in copies)
    assert all(f"body by {n}" in kept for n in names)


def test_the_hook_syncs_once_per_vault_at_a_time_and_only_when_on(tmp_path, monkeypatch):
    one, two = _machines(tmp_path, ("one", "two"))
    monkeypatch.delenv("OBSIDIAN_AUTO_SYNC", raising=False)
    monkeypatch.setattr(cli, "_read_config_value", lambda key: "")

    # Two turns end together: both hook runs finish, one after the other, and push everything.
    (one / "_raw").mkdir()
    (one / "_raw" / "first.md").write_text("first\n")
    (one / "_raw" / "second.md").write_text("second\n")
    threads = [threading.Thread(target=cli._sync_from_hook, args=(one,)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    log = (one / ".git" / "obsidian-wiki-sync.log").read_text()
    assert log.count("wiki-sync:") == 2 and "pushed to" in log, log
    cli._sync_from_hook(two)  # the next session start on the other machine pulls them in
    assert (two / "_raw" / "first.md").read_text() == "first\n" and (two / "_raw" / "second.md").is_file()

    # Turned off: nothing is committed or pushed.
    monkeypatch.setenv("OBSIDIAN_AUTO_SYNC", "off")
    (one / "later.md").write_text("later\n")
    assert cli._sync_from_hook(one) == 0
    assert "later.md" in _git(one, "status", "--porcelain")

    # Another sync holds the vault: a run that cannot get in says so instead of raising.
    from obsidian_wiki.cache import advisory_lock
    from obsidian_wiki.sync import run_sync

    with advisory_lock(one / ".git" / "obsidian-wiki-sync.lock", timeout=5):
        assert run_sync(one, wait=0.2) == (1, "wiki-sync: another sync of this vault is running; try again shortly")

    # No remote: the hook is a no-op, never an error.
    monkeypatch.delenv("OBSIDIAN_AUTO_SYNC")
    plain = tmp_path / "plain"
    plain.mkdir()
    _git(plain, "init", "-q")
    assert cli._sync_from_hook(plain) == 0 and not (plain / ".git" / "obsidian-wiki-sync.log").exists()


def test_two_machines_creating_the_same_note_get_a_conflict_copy_and_a_killed_rebase_is_undone(tmp_path):
    one, two = _machines(tmp_path, ("one", "two"))
    (one / "concepts").mkdir()
    (two / "concepts").mkdir()
    (one / "concepts" / "x.md").write_text("written on one\n")
    (two / "concepts" / "x.md").write_text("written on two\n")
    assert run_sync(one)[0] == 0
    code, message = run_sync(two)
    assert code == 0 and "conflict cop" in message, message
    assert (two / "concepts" / "x.md").read_text() == "written on one\n"
    copy = next((two / "concepts").glob("x.sync-conflict-*.md"))
    assert copy.read_text() == "written on two\n"

    # A sync killed mid-rebase leaves the clone rebasing; the next run aborts it and finishes.
    assert run_sync(one)[0] == 0
    (one / "same.md").write_text("title\nfrom one\nend\n")
    assert run_sync(one)[0] == 0
    (two / "same.md").write_text("title\nfrom two\nend\n")
    _git(two, "add", "-A")
    _git(two, "commit", "-q", "-m", "local")
    _git(two, "fetch", "-q")
    subprocess.run(["git", "-C", str(two), "-c", "merge.obsidian-wiki.driver=false", "rebase", "origin/main"], capture_output=True)
    assert (two / ".git" / "rebase-merge").is_dir()
    code, message = run_sync(two)
    assert code == 0 and not (two / ".git" / "rebase-merge").exists(), message
    assert any("from two" in p.read_text() for p in two.glob("same*.md"))
