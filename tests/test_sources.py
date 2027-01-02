"""Taking a source back out of the wiki, and re-checking one that lives on the web."""

from __future__ import annotations

import json

import pytest

from conftest import _run_cli
from obsidian_wiki.lint import lint_vault
from obsidian_wiki.sources import SourceError, compare_url, list_urls, plan_removal, remove_source, save_url
from obsidian_wiki.staging import StagingError


def page(vault, rel, sources="[]", extra="", body="Body."):
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: {path.stem}\nsources: {sources}\n{extra}---\n\n{body}\n", encoding="utf-8")


def snapshot(vault):
    return {p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()}


ENTRIES = {
    "_raw/_archived/a.md": {"content_hash": "1", "pages_produced": ["concepts/only-a.md", "concepts/both.md", "concepts/gone.md"],
                            "pages_updated": ["concepts/cites-more", "concepts/signed.md", "_meta/profile.md", "../out.md"]},
    "_raw/_archived/b.md": {"content_hash": "2", "pages_created": ["concepts/b.md"], "pages_updated": ["concepts/both"]},
}


@pytest.fixture(params=["dict", "list"])
def vault(tmp_path, request):
    root = tmp_path / "vault"
    page(root, "concepts/only-a.md", '["agent:claude/1"]')  # an origin, not the manifest key
    page(root, "concepts/both.md")
    page(root, "concepts/b.md")
    page(root, "concepts/cites-more.md", '["_raw/_archived/a.md", "https://example.com/x"]')
    page(root, "concepts/signed.md", extra="lifecycle: verified\n")
    page(root, "_meta/profile.md")
    page(root, "_raw/_archived/a.md")
    (tmp_path / "out.md").write_text("outside")
    sources = ENTRIES if request.param == "dict" else [{"path": k, **e} for k, e in ENTRIES.items()]
    (root / ".manifest.json").write_text(json.dumps({"version": 1, "sources": sources, "projects": {"p": {}}}))
    return root


def test_plan_archives_only_what_nothing_else_supports_and_writes_nothing(vault):
    before = snapshot(vault)
    plan = remove_source(vault, "_raw/_archived/a.md")
    assert plan["archive"] == ["concepts/only-a.md"] and plan["missing"] == ["concepts/gone.md"]
    why = {item["page"]: item["why"] for item in plan["rebuild"]}
    assert set(why) == {"concepts/both.md", "concepts/cites-more.md", "concepts/signed.md"}
    assert plan["ignored"] == ["../out.md", "_meta/profile.md"]
    assert "b.md" in why["concepts/both.md"] and "example.com" in why["concepts/cites-more.md"]
    assert "verified" in why["concepts/signed.md"]
    assert snapshot(vault) == before


@pytest.mark.parametrize("cited", ["- _raw/_archived/a.md\n- https://example.com/x", '- "_raw/_archived/a.md"\n- "https://example.com/x" # origin'])
def test_a_list_not_indented_under_sources_still_counts_as_cited(tmp_path, cited):
    # PyYAML writes `sources:` items in the first column; the page still cites a second source.
    root = tmp_path / "vault"
    page(root, "concepts/cites-two.md", "\n" + cited)
    (root / ".manifest.json").write_text(json.dumps({"version": 1, "sources": {
        "_raw/_archived/a.md": {"content_hash": "1", "pages_produced": ["concepts/cites-two.md"]},
    }}))

    plan = plan_removal(root, "_raw/_archived/a.md")

    assert plan["archive"] == []
    assert [(item["page"], item["why"]) for item in plan["rebuild"]] == [("concepts/cites-two.md", "also cites https://example.com/x")]


def test_apply_is_recoverable_and_leaves_the_source_file(vault, tmp_path):
    kept = {p: b for p, b in snapshot(vault).items() if p.startswith("concepts/") and p != "concepts/only-a.md"}
    text = (vault / "concepts/only-a.md").read_text()
    done = remove_source(vault, str(vault / "_raw/_archived/a.md"), apply=True)

    assert not (vault / "concepts/only-a.md").exists()
    assert (vault / done["archive"][0]["archived_to"]).read_text() == text
    assert done["archive"][0]["archived_to"].startswith("_archives/forgotten/")
    after = snapshot(vault)
    assert kept.items() <= after.items() and "_raw/_archived/a.md" in after
    assert (tmp_path / "out.md").read_text() == "outside"

    manifest = json.loads(after[".manifest.json"])
    assert manifest["projects"] == {"p": {}}  # other manifest keys survive
    assert len(manifest["sources"]) == 1 and "b.md" in json.dumps(manifest["sources"])
    record = json.loads((vault / done["record"]).read_text())
    assert record["removed"][0]["key"] == "_raw/_archived/a.md"
    assert record["removed"][0]["entry"]["content_hash"] == "1"
    assert "SOURCE_REMOVE" in (vault / "log.md").read_text()
    todo = (vault / "_meta/todos.md").read_text()
    assert "concepts/both.md" in todo and "out.md" not in todo and "profile" not in todo
    with pytest.raises(SourceError):
        remove_source(vault, "_raw/_archived/a.md", apply=True)


def test_a_source_matches_by_id_url_or_path_but_never_by_accident(tmp_path):
    (tmp_path / ".manifest.json").write_text(json.dumps({"sources": [
        {"source_id": "slack/team", "path": "slack:#general", "pages_produced": []},
        {"path": "url:https://example.com/post", "pages_produced": []},
        {"path": "Raw/notes.md", "pages_produced": []},
        {"path": "Raw/notes.md", "pages_created": []},  # duplicates are legal: remove them all
    ]}))
    matches = lambda s: plan_removal(tmp_path, s)["sources"]
    assert matches("slack/team") == matches("slack:#general") == ["slack:#general"]
    assert matches("https://example.com/post/") == ["url:https://example.com/post"]
    assert matches("Raw/notes.md") == ["Raw/notes.md"] * 2
    for wrong in ("notes.md", "https://example.com", ""):
        with pytest.raises(SourceError):
            plan_removal(tmp_path, wrong)


def test_a_page_whose_one_citation_is_another_source_is_kept(tmp_path):
    page(tmp_path, "concepts/p.md", "\n  - url:https://b.example/post")
    page(tmp_path, "concepts/q.md", extra='snapshots:\n  - "[[_raw/_archived/other|other]]"\n')
    (tmp_path / ".manifest.json").write_text(json.dumps({"sources": {
        "a.md": {"pages_produced": ["concepts/p.md", "concepts/q.md"]},
        "url:https://b.example/post": {"pages_produced": []}}}))
    assert remove_source(tmp_path, "a.md")["archive"] == []


def test_cli_shows_then_applies(vault):
    run = lambda *a: _run_cli(vault, "sources", "remove", *a, "--vault", str(vault))
    shown = run("_raw/_archived/a.md")
    assert shown.returncode == 0 and "dry run" in shown.stdout and (vault / "concepts/only-a.md").exists()
    assert run("nope").returncode == 1
    assert run("_raw/_archived/a.md", "--apply").returncode == 0
    assert not (vault / "concepts/only-a.md").exists()


# --- web sources --------------------------------------------------------------

URL = "https://example.com/post?id=1"
TEXT = "# Post\n\nPrice is $10 per month.\n\n" + "Filler sentence. " * 20


@pytest.mark.parametrize("empty", [{}, []])
def test_a_web_page_is_saved_compared_and_only_changed_on_request(tmp_path, empty):
    page(tmp_path, "misc/post.md", f'["{URL}"]')
    (tmp_path / ".manifest.json").write_text(json.dumps({"sources": empty}))
    with pytest.raises(SourceError):
        compare_url(tmp_path, URL, TEXT)
    first = save_url(tmp_path, URL, TEXT, ["misc/post.md"], fetched_with="defuddle")["snapshot"]
    assert first.startswith("_raw/_archived/web-example-com-post-id-1-")
    assert first.removesuffix(".md") in (tmp_path / "misc/post.md").read_text()

    # Spacing is not a change, and a blank or login page is not evidence of one.
    before = {p: b for p, b in snapshot(tmp_path).items() if p != ".manifest.json"}
    assert compare_url(tmp_path, f"url:{URL}", TEXT.replace("\n\n", "\n\n\n") + "  ")["status"] == "unchanged"
    for broken in ("", "Please log in"):
        assert compare_url(tmp_path, URL, broken)["status"] == "unusable"
    changed = compare_url(tmp_path, URL, TEXT.replace("$10", "$12"))
    assert changed["status"] == "changed" and changed["pages"] == ["misc/post.md"] and changed["fetched_with"] == "defuddle"
    assert "-Price is $10 per month." in changed["diff"] and "+Price is $12 per month." in changed["diff"]
    assert {p: b for p, b in snapshot(tmp_path).items() if p != ".manifest.json"} == before

    second = save_url(tmp_path, URL, TEXT.replace("$10", "$12"), ["misc/post.md"])["snapshot"]
    assert second != first and (tmp_path / first).exists()
    assert compare_url(tmp_path, URL, TEXT.replace("$10", "$12"))["status"] == "unchanged"
    [entry] = list_urls(tmp_path)
    assert entry["url"] == URL and entry["snapshot"] == second and not entry["due"]
    assert list_urls(tmp_path, older_than=0)[0]["due"]
    # Both saved copies belong to this source, so removing it still finds the page.
    assert remove_source(tmp_path, URL)["archive"] == ["misc/post.md"]


def test_addresses_recorded_before_copies_were_kept_are_listed_and_due(tmp_path):
    (tmp_path / ".manifest.json").write_text(json.dumps({"sources": [
        {"source_url": URL, "ingested_at": "2020-01-01T00:00:00Z", "pages_created": ["misc/post.md"]},
        {"path": "notes.md"}, {"path": "slack:#x"}]}))
    [entry] = list_urls(tmp_path)
    assert entry["due"] and entry["snapshot"] is None and entry["pages"] == ["misc/post.md"]
    assert compare_url(tmp_path, URL, TEXT)["status"] == "no_baseline"


def test_a_change_nobody_acted_on_stays_due(tmp_path):
    page(tmp_path, "misc/post.md")
    save_url(tmp_path, URL, TEXT, ["misc/post.md"])
    path = tmp_path / ".manifest.json"
    manifest = json.loads(path.read_text())
    manifest["sources"][f"url:{URL}"].update(last_ingested="2020-01-01", last_checked="2020-01-01")
    path.write_text(json.dumps(manifest))
    assert compare_url(tmp_path, URL, TEXT + "\nNew.")["status"] == "changed"
    assert list_urls(tmp_path)[0]["due"]
    assert compare_url(tmp_path, URL, TEXT)["status"] == "unchanged"
    assert not list_urls(tmp_path)[0]["due"]


def test_save_refuses_bad_input_before_writing(tmp_path):
    page(tmp_path, "misc/post.md")
    before = snapshot(tmp_path)
    for url, text, pages in (("file:///etc/passwd", TEXT, ["misc/post.md"]), (URL, " \n", ["misc/post.md"]),
                             (URL, "x" * 1_000_001, ["misc/post.md"]), (URL, TEXT, ["misc/none.md"]),
                             (URL, TEXT, ["../out.md"]), (URL + "\nevil: 1", TEXT, ["misc/post.md"])):
        with pytest.raises((SourceError, StagingError)):
            save_url(tmp_path, url, text, pages)
    assert snapshot(tmp_path) == before


def test_a_page_waiting_for_review_gets_the_copy_not_its_live_version(tmp_path):
    page(tmp_path, "misc/post.md")
    page(tmp_path, "_staging/misc/post.md", body="Draft.")
    page(tmp_path, "_staging/misc/new.md")
    live = (tmp_path / "misc/post.md").read_bytes()
    save_url(tmp_path, URL, TEXT, ["misc/post.md", "misc/new.md"])
    assert (tmp_path / "misc/post.md").read_bytes() == live
    for rel in ("_staging/misc/post.md", "_staging/misc/new.md"):
        assert "snapshots:" in (tmp_path / rel).read_text()


def test_a_saved_page_lints_clean_and_its_copy_can_be_cited(tmp_path):
    page(tmp_path, "misc/post.md", f'["url:{URL}"]')
    copy = save_url(tmp_path, URL, TEXT, ["misc/post.md"])["snapshot"]
    at = (tmp_path / copy).read_text().splitlines().index("Price is $10 per month.") + 1
    with (tmp_path / "misc/post.md").open("a") as handle:
        handle.write(f"\n$10 a month. ^[{copy}:{at}]\n")
    found = lint_vault(tmp_path)["findings"]
    assert not found["snapshot_mismatch"] and not found["broken_citations"] and not found["broken_links"]


def test_cli_web_commands(tmp_path):
    page(tmp_path, "misc/post.md")
    (tmp_path / "f.txt").write_text(TEXT)
    run = lambda *a: _run_cli(tmp_path, "sources", *a, "--vault", str(tmp_path))
    assert run("save", URL, "f.txt", "--pages", "misc/post.md", "--with", "defuddle").returncode == 0
    assert "unchanged" in run("compare", URL, "f.txt").stdout
    assert "0 of 1" in run("urls").stdout
    assert run("compare", URL, "missing.txt").returncode == 1


def test_saving_a_url_replaces_a_count_only_page_field(tmp_path):
    page(tmp_path, "misc/post.md", f'["{URL}"]')
    legacy = {"sources": {f"url:{URL}": {"source_url": URL, "pages_produced": 3}}}
    (tmp_path / ".manifest.json").write_text(json.dumps(legacy))
    save_url(tmp_path, URL, TEXT, ["misc/post.md"])
    [entry] = json.loads((tmp_path / ".manifest.json").read_text())["sources"].values()
    assert entry["pages_produced"] == ["misc/post.md"]
