"""`_raw/` expiry sweep: only unpromoted notes with a past `expires:` date are swept."""

from __future__ import annotations

import json

from obsidian_wiki.raw import expiry, sweep


def write(vault, rel, text):
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def note(expires=None):
    front = f"expires: {expires}\n" if expires else ""
    return f"---\ntitle: T\n{front}---\n\nbody\n"


def test_expiry_parses_bare_quoted_and_rejects_bad_dates(tmp_path):
    assert expiry(write(tmp_path, "a.md", note("2026-01-02"))) == "2026-01-02"
    assert expiry(write(tmp_path, "b.md", "---\nexpires: \"2026-01-02\"\n---\n")) == "2026-01-02"
    assert expiry(write(tmp_path, "c.md", note("2026-13-40"))) is None
    assert expiry(write(tmp_path, "d.md", note())) is None


def test_sweep_dry_run_then_apply_archives_task_notes(tmp_path):
    old = write(tmp_path, "_raw/soc2/old.md", note("2026-01-01"))
    write(tmp_path, "_raw/soc2/_index.md", note("2026-01-01"))
    write(tmp_path, "_raw/soc2/fresh.md", note("2027-01-01"))
    write(tmp_path, "_raw/soc2/forever.md", note())
    write(tmp_path, "_raw/_archived/promoted.md", note("2026-01-01"))
    write(tmp_path, "_raw/hosted-proxy/ingested.md", note("2026-01-01"))
    (tmp_path / ".manifest.json").write_text(
        json.dumps({"sources": {"_raw/hosted-proxy/ingested.md": {}}}), encoding="utf-8"
    )

    dry = sweep(tmp_path, "2026-06-01")
    assert [r.path for r in dry] == ["_raw/soc2/old.md"]
    assert old.exists()

    done = sweep(tmp_path, "2026-06-01", apply=True)
    assert done[0].dest == "_raw/_expired/soc2/old.md"
    assert not old.exists()
    assert (tmp_path / "_raw/_expired/soc2/old.md").exists()
    assert (tmp_path / "_raw/soc2/_index.md").exists()
    assert (tmp_path / "_raw/hosted-proxy/ingested.md").exists()
    assert sweep(tmp_path, "2026-06-01", apply=True) == []


def test_expires_today_is_not_yet_expired_and_delete_removes(tmp_path):
    keep = write(tmp_path, "_raw/n.md", note("2026-06-01"))
    assert sweep(tmp_path, "2026-06-01", apply=True) == []
    assert keep.exists()
    assert sweep(tmp_path, "2026-06-02", apply=True, delete=True)[0].action == "delete"
    assert not keep.exists()
