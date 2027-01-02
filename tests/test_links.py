"""Links resolve the way Obsidian resolves them, across every graph consumer.

A vault of per-project sub-wikis has pages that share a name
(`projects/*/index.md`, the same concept in two projects) and links written
relative to their project. Before `obsidian_wiki/links.py`, graph-analyse,
graph-query, and lint keyed pages by bare filename, so those pages merged into
one node and project-relative links were reported missing.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from obsidian_wiki.graph_analysis import neighborhood, parse_vault_graph, shortest_path
from obsidian_wiki.graphrag import build_index
from obsidian_wiki.links import PageIndex, strip_code
from obsidian_wiki.lint import lint_vault
from obsidian_wiki.page_names import page_stem


def _write(vault: Path, rel: str, body: str = "", frontmatter: str = "") -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    head = (
        f"---\ntitle: {path.stem}\ncategory: concepts\ntags: [a]\nsources: []\n"
        f"created: 2026-01-01\nupdated: 2026-01-01\nsummary: s\n{frontmatter}---\n\n"
    )
    path.write_text(head + body + "\n", encoding="utf-8")


def _two_projects(vault: Path) -> None:
    for name in ("alpha", "beta"):
        _write(vault, f"projects/{name}/index.md", f"[[concepts/plan]] [[decisions/{name}-choice]]")
        _write(vault, f"projects/{name}/concepts/plan.md", "See [[index]].")
        _write(vault, f"projects/{name}/decisions/{name}-choice.md", "[[../concepts/plan]]")
    _write(vault, "concepts/shared.md", "No collision here: [[projects/alpha/concepts/plan]]")


# -- PageIndex --------------------------------------------------------------


def test_unique_names_keep_their_bare_ids() -> None:
    index = PageIndex(["concepts/Vector Search.md", "entities/karpathy.md"])
    assert sorted(index.ids()) == ["karpathy", "vector-search"]
    assert index.resolve("Vector Search", "synthesis/x.md") == "vector-search"
    assert index.resolve("concepts/vector-search.md", None) == "vector-search"


def test_shared_names_get_path_ids_and_resolve_to_the_nearest_page() -> None:
    index = PageIndex(["projects/a/concepts/plan.md", "projects/b/concepts/plan.md"])
    assert sorted(index.ids()) == ["projects/a/concepts/plan", "projects/b/concepts/plan"]
    assert index.resolve("plan", "projects/b/index.md") == "projects/b/concepts/plan"
    assert index.resolve("concepts/plan", "projects/a/index.md") == "projects/a/concepts/plan"
    assert index.resolve("../concepts/plan", "projects/b/decisions/d.md") == "projects/b/concepts/plan"
    assert not index.is_ambiguous("plan", "projects/a/index.md")
    assert index.is_ambiguous("plan", "synthesis/elsewhere.md")  # nothing breaks the tie


def test_relative_link_cannot_escape_the_vault() -> None:
    assert PageIndex(["a.md"]).resolve("../../a", "x/y.md") is None
    assert PageIndex(["a.md"]).resolve("../", "index.md") is None
    assert PageIndex(["a.md"]).resolve("..\\..\\a", "x\\y.md") is None


def test_relative_link_resolves_root_file_starting_with_double_dot() -> None:
    index = PageIndex(["..notes.md", "...draft.md", "index.md", "sub/a.md"])
    assert index.resolve("./..notes", "index.md") == "..notes"
    assert index.resolve("./..notes.md", "index.md") == "..notes"
    assert index.resolve("./...draft", "index.md") == "...draft"
    assert index.resolve("../..notes", "sub/a.md") == "..notes"
    assert index.resolve(".\\..notes", "index.md") == "..notes"


def test_windows_backslash_paths_and_targets_normalize_to_posix_keys() -> None:
    index = PageIndex([r"projects\a\concepts\plan.md", r"projects\b\concepts\plan.md", r"concepts\My Page.md"])
    assert sorted(index.ids()) == ["my-page", "projects/a/concepts/plan", "projects/b/concepts/plan"]
    assert index.id_for(r"projects\a\concepts\plan.md") == "projects/a/concepts/plan"
    assert index.resolve("My Page", r"projects\a\index.md") == "my-page"
    assert index.resolve(r"concepts\plan", r"projects\a\index.md") == "projects/a/concepts/plan"
    assert index.resolve(r"..\concepts\plan", r"projects\b\decisions\d.md") == "projects/b/concepts/plan"
    # Table-escaped trailing backslash (from `[[My Page\|alias]]`) still resolves cleanly.
    assert index.resolve("My Page\\") == "my-page"


@pytest.mark.parametrize("name", ["Café Notes", "로그인 정책"])
@pytest.mark.parametrize("file_form", ["NFC", "NFD"])
@pytest.mark.parametrize("link_form", ["NFC", "NFD"])
def test_a_link_resolves_in_either_unicode_form(name: str, file_form: str, link_form: str) -> None:
    """macOS text is often decomposed (NFD); page names are written composed (NFC)."""
    stem, link = unicodedata.normalize(file_form, name), unicodedata.normalize(link_form, name)
    index = PageIndex([f"concepts/{stem}.md", "concepts/other.md"])
    page_id = index.id_for(f"concepts/{stem}.md")
    assert page_id == stem.lower().replace(" ", "-")  # ids keep the file's own form
    for target in (link, f"concepts/{link}.md", f"./{link}"):
        assert index.resolve(target, "concepts/other.md") == page_id
        assert not index.is_ambiguous(target, "concepts/other.md")


@pytest.mark.parametrize("title", [
    "葛\U000e0100城",        # ideographic variation sequence
    "ᠠ\u180bᠨ\u180f",        # Mongolian free variation selectors
    "漢\ufe00字 Cafe\u0301",  # together with a decomposed letter
])
def test_a_link_with_glyph_selectors_resolves_with_or_without_them_in_the_name(title: str) -> None:
    """`page_stem` leaves them out, but a file named by hand may keep them."""
    saved, by_hand = page_stem(title, "note"), title.lower().replace(" ", "-")
    for stem in (saved, by_hand):
        index = PageIndex([f"concepts/{stem}.md", "concepts/other.md"])
        for target in (title, f"concepts/{title}.md", f"./{title}"):
            assert index.resolve(target, "concepts/other.md") == stem
    both = PageIndex([f"concepts/{saved}.md", f"concepts/{by_hand}.md"])
    assert both.ids() == [saved, by_hand]
    assert (both.resolve(saved), both.resolve(title)) == (saved, by_hand)


def test_two_files_that_differ_only_in_unicode_form_stay_two_pages() -> None:
    """Possible on Linux. Each link goes to the file spelled the same way."""
    forms = [unicodedata.normalize(form, "café") for form in ("NFC", "NFD")]
    index = PageIndex([f"concepts/{stem}.md" for stem in forms])
    assert [index.resolve(stem) for stem in forms] == index.ids() == forms


def test_strip_code_drops_fences_and_inline_spans_only() -> None:
    text = "Real [[a]]. Example `[[b]]`.\n```\n[[c]]\n```\nAfter [[d]]."
    kept = strip_code(text)
    assert "[[a]]" in kept and "[[d]]" in kept
    assert "[[b]]" not in kept and "[[c]]" not in kept


def test_strip_code_fences_follow_commonmark() -> None:
    cases = [
        "````md\n```js\n[[a]]\n```\n````\n[[b]]",  # longer fence wraps a shorter one
        "```\nx\n```python\n[[a]]\n```\n[[b]]",  # an info string does not close
        "~~~\n```\n[[a]]\n~~~\n[[b]]",  # only the same character closes
        "```\n[[a]]\n``` x\n```\n[[b]]",  # trailing text does not close
        "```\r\n[[a]]\r\n```\r\n[[b]]",
        "   ```\n[[a]]\n```\n[[b]]",  # up to 3 spaces of indent
        "```\n```\n[[b]]\n```\n[[a]]",  # empty block, then one to the end
        "``` a`b\n[[b]]",  # a backtick in the info string: not a fence
    ]
    for text in cases:
        kept = strip_code(text)
        assert "[[a]]" not in kept and "[[b]]" in kept, text


# -- every consumer ---------------------------------------------------------


def test_graph_keeps_same_named_pages_apart(tmp_path: Path) -> None:
    _two_projects(tmp_path)
    outgoing, _ = parse_vault_graph(tmp_path)
    assert "projects/alpha/index" in outgoing and "projects/beta/index" in outgoing
    assert "index" not in outgoing
    assert sorted(outgoing["projects/beta/index"]) == ["beta-choice", "projects/beta/concepts/plan"]
    assert outgoing["projects/alpha/concepts/plan"] == ["projects/alpha/index"]
    assert outgoing["beta-choice"] == ["projects/beta/concepts/plan"]
    assert outgoing["shared"] == ["projects/alpha/concepts/plan"]


def test_graph_queries_accept_a_bare_name_for_a_shared_page(tmp_path: Path) -> None:
    _two_projects(tmp_path)
    outgoing, _ = parse_vault_graph(tmp_path)
    assert shortest_path(outgoing, "beta-choice", "projects/beta/index") is not None
    assert neighborhood(outgoing, "plan", depth=1)  # a bare shared name still finds a node


def test_graph_query_index_matches_the_graph(tmp_path: Path) -> None:
    _two_projects(tmp_path)
    index = build_index(tmp_path)
    assert index["projects/alpha/index"]["path"] == "projects/alpha/index.md"
    assert sorted(index["projects/alpha/concepts/plan"]["in_links"]) == [
        "alpha-choice", "projects/alpha/index", "shared",
    ]


def test_lint_resolves_project_relative_links_and_relationships(tmp_path: Path) -> None:
    _two_projects(tmp_path)
    _write(
        tmp_path,
        "projects/alpha/concepts/router.md",
        "Uses the plan.",
        frontmatter='relationships:\n  - target: "[[concepts/plan]]"\n    type: uses\n',
    )
    findings = lint_vault(tmp_path, require_trust_ledger=False)["findings"]
    assert findings["broken_links"] == []
    assert findings["typed_relationship_issues"] == []


def test_lint_ignores_links_in_code_and_still_reports_real_breaks(tmp_path: Path) -> None:
    _write(tmp_path, "concepts/a.md", "Write `[[wikilinks]]` like this.\n\n```\n[[example]]\n```\n[[missing]]")
    broken = lint_vault(tmp_path, require_trust_ledger=False)["findings"]["broken_links"]
    assert broken == [{"page": "concepts/a.md", "target": "missing"}]


def test_lint_and_graph_follow_a_decomposed_link(tmp_path: Path) -> None:
    _write(tmp_path, "concepts/café.md")
    _write(tmp_path, "concepts/other.md", f"[[{unicodedata.normalize('NFD', 'Café')}]]")
    assert lint_vault(tmp_path, require_trust_ledger=False)["findings"]["broken_links"] == []
    assert parse_vault_graph(tmp_path)[0]["other"] == build_index(tmp_path)["other"]["out_links"] == ["café"]


def test_agent_instruction_files_are_not_pages(tmp_path: Path) -> None:
    _write(tmp_path, "concepts/a.md", "Conventions live in [[CLAUDE]].")  # still a real link target
    for rel in ("AGENTS.md", "README.md", "projects/alpha/CLAUDE.md", "projects/alpha/AGENTS.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("# Instructions\n", encoding="utf-8")
    _write(tmp_path, "projects/alpha/README.md")  # below the root a README can be a page

    report = lint_vault(tmp_path, require_trust_ledger=False)
    assert report["stats"]["pages"] == 2
    assert "README" not in str(report["findings"]["missing_frontmatter"])
    assert report["findings"]["broken_links"] == []


def test_a_percent_encoded_markdown_link_resolves():
    index = PageIndex(["concepts/Offline first.md", "concepts/100%25.md", "concepts/100%.md"])
    assert index.resolve("../concepts/Offline%20first.md", "notes/a.md") == "offline-first"
    assert index.resolve("100%25") == "100%25"
