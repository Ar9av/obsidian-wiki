"""The wiki's merge rules (obsidian_wiki/merge.py), the same ones the hosted hub uses."""
from obsidian_wiki.merge import merge


def test_edits_in_different_paragraphs_merge_and_the_same_line_conflicts():
    base = "a\n\nb\n\nc\n"
    assert merge("n.md", base, "A\n\nb\n\nc\n", "a\n\nb\n\nC\n") == "A\n\nb\n\nC\n"
    assert merge("n.md", base, "a\n\nB1\n\nc\n", "a\n\nB2\n\nc\n") is None


def test_bullets_added_at_the_same_spot_are_all_kept_but_a_change_there_conflicts():
    base = "# Note\n\n## Findings\n- one\n\n## Next\n- x\n"
    a, b = base.replace("- one\n", "- one\n- A\n"), base.replace("- one\n", "- one\n- B\n")
    assert merge("concepts/n.md", base, a, b) == base.replace("- one\n", "- one\n- A\n- B\n")
    assert merge("concepts/n.md", base, a, base.replace("- one\n", "- uno\n- B\n")) is None


def test_frontmatter_takes_the_later_updated_and_unions_tags():
    base = "---\ntitle: X\ntags: [a]\nupdated: 2026-01-01\n---\nbody\n"
    mine = "---\ntitle: X\ntags: [a, b]\nupdated: 2026-01-02\n---\nbody\n"
    theirs = "---\ntitle: X\ntags: [a, c]\nupdated: 2026-01-03\n---\nbody\nmore\n"
    assert merge("n.md", base, mine, theirs) == "---\ntitle: X\ntags: [a, b, c]\nupdated: 2026-01-03\n---\nbody\nmore\n"
    assert merge("n.md", base, base.replace("title: X", "title: Y"), base.replace("title: X", "title: Z")) is None


def test_log_keeps_every_append_and_index_takes_the_incoming_side():
    assert merge("log.md", "# Log\n", "# Log\n- a\n", "# Log\n- b\n") == "# Log\n- a\n- b\n"
    assert merge("journal/2026-01-01.md", "x\n", "x\ny\n", "x\nz\n") == "x\ny\nz\n"
    assert merge("index.md", "old\n", "mine\n", "theirs\n") == "theirs\n"


def test_two_writers_creating_the_same_note_conflict_instead_of_being_joined():
    assert merge("concepts/x.md", "", "mine\n", "theirs\n") is None
    assert merge("concepts/x.md", "", "same\n", "same\n") == "same\n"
    assert merge("log.md", "", "- a\n", "- b\n") == "- a\n- b\n"


def test_hot_takes_the_incoming_snapshot_but_keeps_both_sides_key_takeaways():
    base = "## Recent\nx\n\n## Key Takeaways\n- one\n\n## Next\nz\n"
    mine = base.replace("x\n", "x1\n").replace("- one\n", "- one\n- mine\n")
    theirs = base.replace("x\n", "x2\n").replace("- one\n", "- one\n- theirs\n")
    assert merge("hot.md", base, mine, theirs) == base.replace("x\n", "x2\n").replace("- one\n", "- one\n- mine\n- theirs\n")
    assert merge("hot.md", base, mine, base.replace("x\n", "x2\n")) == mine.replace("x1\n", "x2\n")


def test_a_stub_filled_in_on_both_sides_conflicts():
    stub = "---\ntitle: S\n---\n"
    assert merge("concepts/s.md", stub, stub + "alpha\n", stub + "beta\n") is None


def test_a_scalar_list_key_counts_as_one_item_and_an_emptied_list_stays_a_list():
    base = "---\ntitle: T\nsources: a.md\n---\nbody\n"
    mine = base.replace("sources: a.md", "sources:\n  - a.md\n  - b.md")
    theirs = base.replace("sources: a.md", "sources: [a.md, c.md]")
    assert merge("concepts/t.md", base, mine, theirs) == base.replace("sources: a.md", "sources:\n  - a.md\n  - b.md\n  - c.md")
    base = "---\ntitle: T\ntags: [a, b]\n---\nbody\n"
    assert merge("concepts/t.md", base, base.replace("[a, b]", "[a]"), base.replace("[a, b]", "[b]")) == base.replace("[a, b]", "[]")
