"""Reading one section of a page (`memory_read` and `GET /v1/pages` with `section` or `outline`)."""

from __future__ import annotations

import pytest

from obsidian_wiki.sections import outline, read_section

GUIDE = """---
title: Ferry guide
# a comment, not a heading
---
# Ferry guide

Lead paragraph.

## Setup

Buy a ticket.

### On Linux

Run the script.

## Setup on Windows

Run the installer.

## Timetable

Every hour. ^hourly
"""


def test_outline_lists_the_headings_and_a_section_holds_its_subsections():
    assert outline(GUIDE) == ["# Ferry guide", "## Setup", "### On Linux", "## Setup on Windows", "## Timetable"]
    assert read_section(GUIDE, "Setup") == "## Setup\n\nBuy a ticket.\n\n### On Linux\n\nRun the script."
    assert read_section(GUIDE, "On Linux") == "### On Linux\n\nRun the script."
    assert read_section(GUIDE, "Timetable").endswith("^hourly")
    assert read_section(GUIDE, "Ferry guide") == GUIDE.split("---\n", 2)[2].rstrip()


@pytest.mark.parametrize("name", ["## Setup", "#Setup", "  setup ", "SETUP", "Setup:", "Ferry guide#Setup", "#Ferry guide#Setup"])
def test_a_name_may_be_spelled_as_the_outline_or_a_link_spells_it(name):
    assert read_section(GUIDE, name).startswith("## Setup\n")


# "Set" and "Windows" are parts of a heading, "^hourly" is a block id, "Setup#Timetable" is not a real path.
@pytest.mark.parametrize("name", ["Set", "Windows", "^hourly", "^setup", "Setup#Timetable", "Setup#^hourly", "  ", "#", "!?"])
def test_an_unknown_section_is_an_error_that_lists_the_headings(name):
    with pytest.raises(LookupError) as error:
        read_section(GUIDE, name)
    assert str(error.value).split("\n")[1:] == outline(GUIDE)


def test_a_repeated_heading_is_refused_until_its_parent_is_named():
    page = "## Setup\n\ntop\n\n## Linux\n\n### Setup\n\nmake\n\n## Windows\n\n### Setup\n\nmsi\n"
    with pytest.raises(ValueError) as error:
        read_section(page, "### Setup")
    names = str(error.value).split("\n")[1:]
    assert names == ["#Setup", "#Linux#Setup", "#Windows#Setup"]
    assert [read_section(page, name).split("\n")[-1] for name in names] == ["top", "make", "msi"]
    assert read_section(page, "windows#setup").endswith("msi")


def test_sections_that_share_their_whole_path_come_back_together():
    page = "# Log\n\n## Fixed\n\none\n\n## Added\n\ntwo\n\n## Fixed\n\nthree\n"
    assert read_section(page, "Fixed") == "## Fixed\n\none\n\n## Fixed\n\nthree"


@pytest.mark.parametrize("opening, closing", [("```", "```"), ("~~~", "~~~"), ("````md\n```", "```\n````"), ("```sh", "")])
def test_a_hash_line_in_fenced_code_is_not_a_heading(opening, closing):
    page = f"## Run\n\n{opening}\n# a comment\n## Stop\n{closing}\n"
    assert outline(page) == ["## Run"]
    assert read_section(page, "Run") == page.rstrip()
    # An unclosed fence runs to the end of the page; a closed one does not.
    assert outline(page + "\n## After\n") == (["## Run", "## After"] if closing else ["## Run"])


def test_what_counts_as_a_heading():
    page = "#tag\n\n   ## Indented ##\n\n    ## Code\n\n####### Seven\n\n> ## Quoted\n\nUnderlined\n---\n\n#\n\n### C#\n"
    assert outline(page) == ["## Indented", "### C#"]
    assert outline("a\u2028## Not a new line\n") == []


def test_a_byte_order_mark_hides_neither_the_frontmatter_nor_the_first_heading():
    assert outline("\ufeff# Title\n\n## A\n") == ["# Title", "## A"]
    assert outline("\ufeff" + GUIDE) == outline(GUIDE)


def test_an_error_lists_at_most_fifty_names():
    page = "".join(f"## Part {n}\n\n### Setup\n" for n in range(51))
    with pytest.raises(LookupError) as missing:
        read_section(page, "Nope")
    assert str(missing.value).split("\n")[1:] == outline(page)[:50] + ["… and 52 more"]
    with pytest.raises(ValueError) as several:
        read_section(page, "Setup")
    names = str(several.value).split("\n")[1:]
    assert names[49:] == ["#Part 49#Setup", "… and 1 more"]
    with pytest.raises(ValueError) as fifty:
        read_section(page.replace("## Part 50\n\n### Setup\n", ""), "Setup")
    assert str(fifty.value).split("\n")[1:] == names[:50]


def test_a_heading_that_starts_with_a_hash_reads_back_by_its_outline_line():
    page = "# T\n\n## #1 fixed by #2\n\none\n\n## 1\n\nplain\n\n## #1\n\nhash\n"
    assert [read_section(page, line).split("\n")[-1] for line in outline(page)[1:]] == ["one", "plain", "hash"]
    # The full names in a "fits several" error still mean a path from the top.
    twins = "## 1\n\ntop\n\n## A\n\n### 1\n\nnested\n\n## #1\n\nhash\n"
    with pytest.raises(ValueError) as error:
        read_section(twins, "1")
    assert [read_section(twins, name).split("\n")[-1] for name in str(error.value).split("\n")[1:]] == ["top", "nested"]
    assert read_section(twins, "## #1").endswith("hash")
    # A heading with nothing left once punctuation goes is not the "#" at the top of a path.
    assert read_section("## 🚀\n\n### Setup\n\nnested\n\n## Setup\n\ntop\n", "#Setup:").endswith("top")


@pytest.mark.parametrize("name", ["C", "C++", "C#", "## C#", "c++"])
def test_punctuation_counts_when_it_is_all_that_differs(name):
    page = "## C\n\nis C\n\n## C++\n\nis C++\n\n## C#\n\nis C#\n"
    assert read_section(page, name).endswith("is " + name.lstrip("# ").upper())


def test_a_loose_name_that_fits_several_headings_or_none_is_refused():
    with pytest.raises(ValueError, match=r"fits 2 sections; ask for one of:\n#C\n#C\+\+$"):
        read_section("## C\n\n## C++\n", "C!")
    with pytest.raises(LookupError):  # nothing left to compare is not a match
        read_section("## 🚀\n", "!?")


@pytest.mark.parametrize("heading, names", [
    ("See [[concepts/tides|Tides]]", ["See [[concepts/tides|Tides]]"]),
    ("See [[tides#Spring]] first", ["See [[tides#Spring]] first"]),
    ("The **bold** `recall` step", ["The bold recall step", "The **bold** `recall` step"]),
    ("데이터베이스 선택", ["데이터베이스 선택"]),
    ("Résumé", ["résumé", "Re\u0301sume\u0301"]),
    ("Re\u0301sume\u0301", ["Résumé"]),  # decomposed, as macOS writes it
    ("🚀", ["🚀"]),
])
def test_headings_with_links_markup_or_other_scripts(heading, names):
    page = f"## Other\n\nno\n\n## {heading}\n\nyes\n"
    for name in names + [outline(page)[1]]:
        assert read_section(page, name).endswith("yes")


@pytest.mark.parametrize("page", ["", "Only text.\n", "---\ntitle: x\n# comment\n---\n"])
def test_a_page_without_headings_says_so(page):
    assert outline(page) == []
    with pytest.raises(LookupError, match="the page has no headings"):
        read_section(page, "Setup")
