"""Staged-write promotion: inventory, promote, discard, and the conflict path."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from obsidian_wiki.staging import (
    StagingConflict,
    StagingError,
    discard,
    is_rejected,
    list_staged,
    log_decisions,
    promote,
    revision,
    triage,
)


def write(vault, rel, body):
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


@pytest.fixture
def vault(tmp_path):
    write(tmp_path, "concepts/live.md", "---\ntitle: Live\n---\n\noriginal\n")
    write(tmp_path, "_staging/concepts/live.md", "---\ntitle: Live\n---\n\nrevised\n")
    write(tmp_path, "_staging/concepts/fresh.md", "---\ntitle: Fresh\n---\n\nbrand new\n")
    write(tmp_path, "_staging/concepts/live.patch.md", "+ added\n- removed\n")
    return tmp_path


def test_listing_classifies_new_update_and_patch(vault):
    by_staged = {e.staged_path: e for e in list_staged(vault)}
    assert by_staged["_staging/concepts/fresh.md"].kind == "new"
    assert by_staged["_staging/concepts/live.md"].kind == "update"

    patch = by_staged["_staging/concepts/live.patch.md"]
    assert patch.kind == "patch"
    # A patch targets the page it is named after, with the .patch infix dropped.
    assert patch.live_path == "concepts/live.md"


def test_listing_pins_both_revisions(vault):
    entries = {e.staged_path: e for e in list_staged(vault)}
    update = entries["_staging/concepts/live.md"]
    assert update.staged_revision == revision(vault / "_staging/concepts/live.md")
    assert update.live_revision == revision(vault / "concepts/live.md")
    # There is no live page for a new one, and that absence is itself the revision.
    assert entries["_staging/concepts/fresh.md"].live_revision is None


def test_empty_staging_lists_nothing(tmp_path):
    assert list_staged(tmp_path) == []


def test_promoting_a_new_page_moves_it_live(vault):
    result = promote(vault, "concepts/fresh.md")
    assert result["kind"] == "new"
    assert (vault / "concepts/fresh.md").read_text(encoding="utf-8") == (
        "---\ntitle: Fresh\n---\n\nbrand new\n"
    )
    assert not (vault / "_staging/concepts/fresh.md").exists()


def test_promoting_an_update_replaces_the_live_page(vault):
    assert promote(vault, "concepts/live.md")["kind"] == "update"
    assert "revised" in (vault / "concepts/live.md").read_text(encoding="utf-8")


def test_promotion_preserves_arbitrary_frontmatter_byte_for_byte(vault):
    staged = write(
        vault,
        "_staging/references/odd.md",
        "---\ntitle: Odd\nhouse_style: {a: 1}\ntags: [x, y]\n---\n\nbody  with   spacing\n",
    )
    original = staged.read_bytes()
    promote(vault, "references/odd.md")
    # A rename, not a rewrite: nothing normalises frontmatter, prose or links.
    assert (vault / "references/odd.md").read_bytes() == original


def test_promotion_accepts_either_path_spelling(vault):
    promote(vault, "_staging/concepts/fresh.md")
    assert (vault / "concepts/fresh.md").is_file()


def test_promotion_refuses_a_patch(vault):
    with pytest.raises(StagingError, match="is a patch"):
        promote(vault, "concepts/live.patch.md")
    assert (vault / "_staging/concepts/live.patch.md").is_file()


def test_promotion_refuses_when_the_live_page_moved_on(vault):
    reviewed = revision(vault / "concepts/live.md")
    # An agent rewrites the live page while a human is still reading the diff.
    write(vault, "concepts/live.md", "---\ntitle: Live\n---\n\nagent wrote this\n")

    with pytest.raises(StagingConflict, match="changed since it was reviewed"):
        promote(vault, "concepts/live.md", expected_live_revision=reviewed)

    assert "agent wrote this" in (vault / "concepts/live.md").read_text(encoding="utf-8")
    assert (vault / "_staging/concepts/live.md").is_file()


def test_promotion_refuses_when_the_staged_file_moved_on(vault):
    reviewed = revision(vault / "_staging/concepts/fresh.md")
    write(vault, "_staging/concepts/fresh.md", "---\ntitle: Fresh\n---\n\nrestaged\n")

    with pytest.raises(StagingConflict):
        promote(vault, "concepts/fresh.md", expected_staged_revision=reviewed)
    assert not (vault / "concepts/fresh.md").exists()


def test_pin_live_absent_catches_a_page_that_appeared(vault):
    """A bare expected_live_revision=None cannot say "there was no page"."""
    write(vault, "concepts/fresh.md", "---\ntitle: Fresh\n---\n\nsomeone got there first\n")

    with pytest.raises(StagingConflict, match="was created since"):
        promote(vault, "concepts/fresh.md", pin_live_absent=True)
    assert "got there first" in (vault / "concepts/fresh.md").read_text(encoding="utf-8")


def test_matching_revisions_promote_normally(vault):
    # Keyed by staged path: a page and its patch share one live_path.
    entry = {e.staged_path: e for e in list_staged(vault)}["_staging/concepts/live.md"]
    promote(
        vault,
        entry.staged_path,
        expected_staged_revision=entry.staged_revision,
        expected_live_revision=entry.live_revision,
    )
    assert "revised" in (vault / "concepts/live.md").read_text(encoding="utf-8")


def test_discard_moves_the_file_to_raw(vault):
    result = discard(vault, "concepts/fresh.md")
    assert result["raw_path"] == "_raw/rejected-concepts-fresh.md"
    assert is_rejected(Path(result["raw_path"]).name) and not is_rejected("2026-12-22-draft.md")
    assert not is_rejected("rejected-claims.pdf")  # a dropped file, not a page from review
    assert "brand new" in (vault / result["raw_path"]).read_text(encoding="utf-8")
    assert not (vault / "_staging/concepts/fresh.md").exists()


def test_discarding_a_patch_is_labelled_as_one(vault):
    assert discard(vault, "concepts/live.patch.md")["raw_path"] == (
        "_raw/rejected-patch-concepts-live.md"
    )


def test_a_second_rejection_does_not_clobber_the_first(vault):
    discard(vault, "concepts/fresh.md")
    write(vault, "_staging/concepts/fresh.md", "---\ntitle: Fresh\n---\n\nsecond attempt\n")

    assert discard(vault, "concepts/fresh.md")["raw_path"] == "_raw/rejected-concepts-fresh-2.md"
    assert "brand new" in (vault / "_raw/rejected-concepts-fresh.md").read_text(encoding="utf-8")


def test_emptied_staging_directories_are_pruned(vault):
    for rel in ("concepts/live.md", "concepts/fresh.md"):
        promote(vault, rel)
    discard(vault, "concepts/live.patch.md")
    assert not (vault / "_staging/concepts").exists()


def test_a_traversing_path_is_refused_outright(vault):
    with pytest.raises(StagingError, match="escapes the vault"):
        promote(vault, "../../etc/passwd")


@pytest.mark.parametrize("rel", ["/etc/passwd", "concepts/absent.md"])
def test_odd_but_contained_paths_fail_as_missing(vault, rel):
    """Anchoring under _staging/ and stripping a leading slash contains these."""
    with pytest.raises(StagingError, match="no staged file"):
        promote(vault, rel)


@pytest.mark.parametrize(
    "rel",
    ["../concepts/live.md", "_staging/../concepts/live.md", "concepts/../../escape.md"],
)
def test_a_live_page_cannot_be_promoted_as_if_it_were_staged(vault, rel):
    """Inside the vault is not enough — `..` reaches live pages from _staging/."""
    with pytest.raises(StagingError, match="not under _staging/"):
        promote(vault, rel)
    with pytest.raises(StagingError, match="not under _staging/"):
        discard(vault, rel)
    assert (vault / "concepts/live.md").read_text(encoding="utf-8").endswith("original\n")


def test_missing_staged_file_is_reported(vault):
    with pytest.raises(StagingError, match="no staged file"):
        promote(vault, "concepts/absent.md")


def test_log_records_one_line_per_batch(vault):
    log_decisions(vault, [promote(vault, "concepts/fresh.md"), discard(vault, "concepts/live.md")])
    assert "STAGE_COMMIT accepted=1 rejected=1" in (vault / "log.md").read_text(encoding="utf-8")


def test_log_is_silent_when_nothing_happened(vault):
    log_decisions(vault, [])
    assert not (vault / "log.md").exists()


def test_list_staged_honors_okignore(tmp_path):
    write(tmp_path, "_staging/concepts/kept.md", "kept\n")
    write(tmp_path, "_staging/private/hidden.md", "hidden\n")
    # Staged over an ignored live page: listing it would diff against that page.
    write(tmp_path, "notes/old/live.md", "secret\n")
    write(tmp_path, "_staging/notes/old/live.md", "revised\n")
    write(tmp_path, ".okignore", "_staging/private\n/notes/old\n")

    assert [Path(entry.live_path).as_posix() for entry in list_staged(tmp_path)] == ["concepts/kept.md"]


def test_list_staged_does_not_follow_a_symlinked_directory(tmp_path):
    vault = tmp_path / "vault"
    write(vault, "_staging/concepts/kept.md", "kept\n")
    write(tmp_path, "outside/secret.md", "secret\n")
    try:
        (vault / "_staging" / "link").symlink_to(tmp_path / "outside", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    assert [Path(entry.live_path).as_posix() for entry in list_staged(vault)] == ["concepts/kept.md"]


# --- WIKI_STAGED_WRITES=risky: only pages that need a person wait -------------

GOOD = {"title": "T", "category": "concepts", "tags": "[a]", "sources": "[s]", "created": "2026-01-01",
        "updated": "2026-01-01", "base_confidence": "0.45"}


def draft(vault, rel, body="Fine.", **over):
    front = {k: v for k, v in {**GOOD, **over}.items() if v is not None}
    return write(vault, rel, "---\n" + "".join(f"{k}: {v}\n" for k, v in front.items()) + f"---\n\n{body}\n")


CONTRADICTS = '\n  - target: "[[concepts/old]]"\n    type: contradicts'


@pytest.mark.parametrize("body, over, why", [
    ("Fine.", {}, None),
    ("Use `^[ambiguous]` to mark a dispute.", {}, None),  # documentation, not a dispute
    ("Fine.", {"base_confidence": "0.37"}, "low confidence"),
    ("Fine.", {"base_confidence": None}, "low confidence"),
    ("Fine.", {"base_confidence": "nan"}, "low confidence"),
    ("Two sources differ. ^[ambiguous]", {}, "contradiction"),
    ("Fine.", {"relationships": CONTRADICTS}, "contradiction"),
    ("Fine.", {"superseded_by": '"[[new]]"'}, "contradiction"),
    ("Fine.", {"sources": None}, "incomplete"),
    ("Fine.", {"superseded_by": "null"}, None),  # what the _raw/ template writes
])
def test_only_risky_pages_are_held(tmp_path, body, over, why):
    draft(tmp_path, "_staging/concepts/p.md", body, **over)
    result = triage(tmp_path, ["concepts/p.md"])
    assert (tmp_path / "concepts/p.md").exists() is (why is None)
    assert (tmp_path / "_staging/concepts/p.md").exists() is (why is not None)
    if why:
        assert result["held"][0]["why"][0].startswith(why)


def test_an_accepted_dispute_does_not_hold_later_edits(tmp_path):
    body = "Two sources differ. ^[ambiguous]"
    draft(tmp_path, "concepts/p.md", body, relationships=CONTRADICTS)
    draft(tmp_path, "_staging/concepts/p.md", body + " More.", relationships=CONTRADICTS)
    assert len(triage(tmp_path, ["concepts/p.md"])["promoted"]) == 1


LONG = "Intro.\n\n## Setup\n\n" + "word " * 100 + "\n\n```sh\n" + "run it\n" * 60 + "```\n\n## Usage\n\nMore."


@pytest.mark.parametrize("update, why", [
    (LONG + " One more fact.", None),
    (LONG.replace("## Setup", "##  setup ##"), None),
    ("Intro.\n\n## Setup\n\n## Usage\n\nMore.", "content loss: 25 of 733 "),
    (LONG.replace("run it\n", ""), "content loss: "),  # only the code went
    (LONG.replace("## Usage\n\n", ""), "content loss: no longer has “Usage”"),
    (LONG.replace("## Usage", "## `usage`"), "content loss: no longer has “Usage”"),
])
def test_an_update_that_drops_content_is_held(tmp_path, update, why):
    draft(tmp_path, "concepts/p.md", LONG)
    draft(tmp_path, "_staging/concepts/p.md", update)
    held = triage(tmp_path, ["concepts/p.md"])["held"]
    assert bool(held) is (why is not None)
    if why:
        assert held[0]["why"][0].startswith(why)


def test_a_gutted_page_is_held_in_a_language_without_spaces(tmp_path):
    draft(tmp_path, "concepts/p.md", "## 說明\n\n" + "這段文字記錄了一個重要的決定。" * 50)
    draft(tmp_path, "_staging/concepts/p.md", "## 說明\n\n這段文字記錄了一個重要的決定。")
    assert "content loss" in triage(tmp_path, ["concepts/p.md"])["held"][0]["why"][0]


def test_dropping_a_section_named_in_code_is_held(tmp_path):
    draft(tmp_path, "concepts/p.md", "Intro.\n\n## `recall`\n\nOne.")
    draft(tmp_path, "_staging/concepts/p.md", "Intro.\n\nOne.")
    assert triage(tmp_path, ["concepts/p.md"])["held"][0]["why"] == ["content loss: no longer has “`recall`”"]


def test_trimming_a_short_page_is_not_content_loss(tmp_path):
    draft(tmp_path, "concepts/p.md", "One two three four five six.")
    draft(tmp_path, "_staging/concepts/p.md", "One two.")
    assert triage(tmp_path, ["concepts/p.md"])["held"] == []


def test_triage_touches_only_the_named_pages(tmp_path):
    import os

    draft(tmp_path, "_staging/concepts/mine.md")
    draft(tmp_path, "_staging/skills/playbook.md")  # staged by something that is always reviewed
    write(tmp_path, "_staging/concepts/x.patch.md", "+ a\n")
    live = draft(tmp_path, "concepts/raced.md", "edited since")
    stale = draft(tmp_path, "_staging/concepts/raced.md")
    os.utime(stale, (live.stat().st_mtime - 60,) * 2)
    result = triage(tmp_path, ["_staging/concepts/mine.md", "concepts/x.patch.md", "concepts/raced.md"])
    assert [p["live_path"] for p in result["promoted"]] == ["concepts/mine.md"]
    assert [h["why"][0].split(":")[0] for h in result["held"]] == ["patch", "conflict"]
    assert "edited since" in live.read_text() and (tmp_path / "_staging/skills/playbook.md").exists()

    draft(tmp_path, "_staging/concepts/ok.md")
    with pytest.raises(StagingError):
        triage(tmp_path, ["concepts/ok.md", "../concepts/raced.md"])
    assert not (tmp_path / "concepts/ok.md").exists()


def test_a_live_page_that_appears_during_triage_is_not_overwritten(tmp_path, monkeypatch):
    from obsidian_wiki import staging

    draft(tmp_path, "_staging/concepts/p.md")

    def race(vault, path, **_):
        draft(tmp_path, "concepts/p.md", "written meanwhile")
        return []

    monkeypatch.setattr(staging, "risks", race)
    assert triage(tmp_path, ["concepts/p.md"])["held"][0]["why"][0].startswith("conflict")
    assert "written meanwhile" in (tmp_path / "concepts/p.md").read_text()


def test_triage_command_reads_the_floor_from_config(tmp_path):
    from conftest import _run_cli

    vault = tmp_path / "vault"
    draft(vault, "_staging/concepts/p.md")
    env = tmp_path / ".env"
    run = lambda: _run_cli(tmp_path, "staging", "triage", "concepts/p.md", env_overrides={"HOME": str(tmp_path)})
    env.write_text(f"OBSIDIAN_VAULT_PATH={vault}\nWIKI_REVIEW_MIN_CONFIDENCE=half\n")
    assert run().returncode == 1
    assert _run_cli(tmp_path, "staging", "list", env_overrides={"HOME": str(tmp_path)}).returncode == 0
    env.write_text(f"OBSIDIAN_VAULT_PATH={vault}\nWIKI_REVIEW_MIN_CONFIDENCE=0.5\n")
    assert "held" in run().stdout
    listed = _run_cli(tmp_path, "staging", "list", "--json", env_overrides={"HOME": str(tmp_path)})
    assert json.loads(listed.stdout)[0]["risks"][0].startswith("low confidence")
    env.write_text(f"OBSIDIAN_VAULT_PATH={vault}\n")
    assert "live" in run().stdout and (vault / "concepts/p.md").exists()
