"""One section of a page, for a reader that does not need the rest of it.

A section runs from its heading to the next heading of the same or a higher level,
so it holds its subsections. As in the rest of the package, a heading is a `#` line
outside fenced code; underlined (setext) headings are not recognised.
"""

from __future__ import annotations

import re
from typing import Callable, NamedTuple
from unicodedata import normalize

from obsidian_wiki.links import _FENCE_RE
from obsidian_wiki.lint import _norm_anchor
from obsidian_wiki.vault import split_frontmatter

_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(\S.*)$", re.MULTILINE)
MAX_NAMES = 50  # in an error message


class Section(NamedTuple):
    path: tuple[str, ...]  # the headings it sits under, then its own
    level: int
    markdown: str


def _title(raw: str) -> str:
    """Heading text without its closing hashes, which need a space before them: `## C#` is "C#"."""
    title = raw.rstrip()
    bare = title.rstrip("#")
    return bare.rstrip() if bare.endswith((" ", "\t")) else title


def _sections(text: str) -> list[Section]:
    body = split_frontmatter(text.removeprefix("\ufeff"))[1]
    # Blank fenced code rather than remove it, so the positions still fit `body`.
    masked = _FENCE_RE.sub(lambda fence: " " * len(fence[0]), body)
    heads = [(m.start(), len(m[1]), _title(m[2])) for m in _HEADING_RE.finditer(masked)]
    ends = [len(body)] * len(heads)
    paths: list[tuple[str, ...]] = []
    under: list[int] = []  # the headings still open at this point, outermost first
    for i, (start, level, _) in enumerate(heads):
        while under and heads[under[-1]][1] >= level:
            ends[under.pop()] = start
        under.append(i)
        paths.append(tuple(heads[j][2] for j in under))
    return [
        Section(path, level, body[start:end].rstrip())
        for path, (start, level, _), end in zip(paths, heads, ends)
    ]


def outline(text: str) -> list[str]:
    """The heading lines of a page, in order. `read_section` takes any of them as a name."""
    return ["#" * section.level + " " + section.path[-1] for section in _sections(text)]


def _fold(heading: str) -> str:
    return " ".join(normalize("NFC", heading).casefold().split())


def _loose(heading: str) -> str:
    return _norm_anchor(_fold(heading))


def _named(found: list[Section], wanted: str, key: Callable[[str], str], line: bool) -> list[Section]:
    """The sections `wanted` names: `#A#B` is a path from the top of the page, `B` or `A#B` the end of one.

    A heading may itself start with "#". `line` says the name came as `outline` writes it
    (`## #1`), so its "#" belongs to the heading and is never read as "from the top".
    """
    paths = [[key(heading) for heading in section.path] for section in found]
    from_top = [] if line else [s for s, path in zip(found, paths) if "#" + "#".join(path) == wanted]
    if from_top:
        return from_top
    own_hash = [
        s for s, path in zip(found, paths)
        if any(heading.startswith("#") and "#".join(path[k:]) == wanted for k, heading in enumerate(path))
    ]
    end = wanted.lstrip("#")
    if own_hash or not end:
        return own_hash
    return [s for s, path in zip(found, paths) if any("#".join(path[k:]) == end for k in range(len(path)))]


def _listed(names: list[str]) -> str:
    rest = len(names) - MAX_NAMES
    return "\n".join(names[:MAX_NAMES] + ([f"… and {rest} more"] if rest > 0 else []))


def read_section(text: str, name: str) -> str:
    """The section of a page called `name`, heading included.

    `name` is the heading as written, or as a `[[page#Heading]]` link may spell it
    (case, spacing and punctuation aside). `Parent#Heading` tells repeated headings
    apart. Sections with the same name under the same parents come back together.
    Raises LookupError if there is no such section, ValueError if the name fits several.
    """
    found = _sections(text)
    asked = re.sub(r"^\s*#{1,6}\s+", "", name)  # `## Setup`, as `outline` writes it
    # As written first: without its punctuation `C++` is also `C` and `C#`.
    line = asked != name
    hits = _named(found, _fold(asked), _fold, line)
    if not hits and not asked.split("#")[-1].lstrip().startswith("^"):  # a block id is not a heading
        hits = _named(found, "#".join(map(_loose, asked.split("#"))), _loose, line)
    if not hits:
        listed = "the headings are:\n" + _listed(outline(text)) if found else "the page has no headings"
        raise LookupError(f'no section "{name}"; {listed}')
    paths = {_fold(path): path for path in ("#" + "#".join(section.path) for section in hits)}
    if len(paths) > 1:
        raise ValueError(f'"{name}" fits {len(paths)} sections; ask for one of:\n' + _listed(list(paths.values())))
    return "\n\n".join(section.markdown for section in hits)
