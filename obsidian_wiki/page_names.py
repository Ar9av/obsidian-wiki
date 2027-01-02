"""Where a page goes when the API is given a title instead of a path.

Shared by the server and the Python client. A name keeps the letters of every
script, as `links.slug` does, so `[[JWT 만료 정책]]` resolves to the page saved
for that title and two such titles do not end up in one file.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

from obsidian_wiki.links import GLYPH_SELECTORS
from obsidian_wiki.memory import parse_frontmatter
from obsidian_wiki.vault import join_wrapped, split_frontmatter

# File systems cap a name at 255 bytes, and one Hangul or Han letter takes 3.
# 180 leaves room for `.md` and the temp-file and conflict-copy affixes.
MAX_STEM_BYTES = 180

_PLAIN_TITLE_RE = re.compile(r"^title:[ \t]+([^\s\"'>|].*)$", re.MULTILINE)


def _in_name(char: str) -> bool:
    # Combining marks spell vowels in Hindi, Thai and others. U+FE0E and U+FE0F are
    # marks too, but belong to the emoji before them, which isn't kept either.
    return char.isalnum() or (unicodedata.category(char) in ("Mn", "Mc") and char not in "\ufe0e\ufe0f")


def page_stem(title: str, ascii_stem: str) -> str:
    """File name (no `.md`) for `title`; `ascii_stem` is the caller's a-z0-9 slug of it.

    That slug is returned whenever nothing but a-z0-9 is left to keep, so ASCII
    titles keep their names. A digest stands in for what the name can't hold: the
    tail of a long title, or a title with no letter or digit (an emoji).
    """
    text = unicodedata.normalize("NFC", GLYPH_SELECTORS.sub("", title.lower()))
    stem = "-".join("".join(c if _in_name(c) else " " for c in text).split())
    if stem.isascii() and (stem or title.isascii()):
        return ascii_stem
    digest = hashlib.sha256((stem or " ".join(text.split())).encode("utf-8")).hexdigest()[:8]
    if not stem:
        return f"{ascii_stem}-{digest}"
    raw = stem.encode("utf-8")
    if len(raw) <= MAX_STEM_BYTES:
        return stem
    head = raw[:MAX_STEM_BYTES - len(digest) - 1].decode("utf-8", errors="ignore")
    return f"{head.rstrip('-')}-{digest}"


def page_path(vault: Path, folder: str, title: str, ascii_stem: str) -> str:
    """Vault-relative path to write `title` to.

    Pages used to be named by `ascii_stem` alone. One still there under the same
    title stays the page for that title, so an update doesn't fork it.

    Names leave symbols out, so `C++` and `C#` are both `c`. The first page keeps
    that name, and another title gets a digest after it instead of replacing it.
    """
    stem = page_stem(title, ascii_stem)
    path, old = f"{folder}/{stem}.md", f"{folder}/{ascii_stem}.md"
    digest = hashlib.sha256(_title_key(title).encode("utf-8")).hexdigest()
    own = [f"{folder}/{stem}-{digest[:size]}.md" for size in (8, 16)]
    for page in (*own, path, old):
        if _has_title(vault / page, title):
            return page
    # A title can also spell out another one's digest (`C 951a4d36`), hence the longer name.
    return next((page for page in (path, *own) if not (vault / page).exists()), own[-1])


def _has_title(page: Path, title: str) -> bool:
    try:
        text = page.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    front = split_frontmatter(text)[0]
    # An unquoted `title: Issue #5`, which the client used to write, parses as `Issue`.
    # Compare the whole line, or that title forks its page and `Issue` can replace it.
    plain = _PLAIN_TITLE_RE.search(join_wrapped(front))
    found = plain.group(1) if plain else str(parse_frontmatter(front).get("title") or "")
    return _title_key(found or page.stem) == _title_key(title)


def _title_key(title: str) -> str:
    """What makes two titles different pages: letters, digits, and symbols such as `+` and `#`.

    Case, spacing, emoji and the punctuation of a sentence don't, so an update
    that writes `What’s new` for `What's new?` still finds its page.
    """
    text = unicodedata.normalize("NFC", GLYPH_SELECTORS.sub("", title.lower()))
    kept = (c if _in_name(c) or c in "#%&*@" or unicodedata.category(c) in ("Sm", "Sc") else " " for c in text)
    return " ".join("".join(kept).split()) or " ".join(text.split())
