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

from obsidian_wiki.memory import parse_frontmatter
from obsidian_wiki.vault import split_frontmatter

# File systems cap a name at 255 bytes, and one Hangul or Han letter takes 3.
# 180 leaves room for `.md` and the temp-file and conflict-copy affixes.
MAX_STEM_BYTES = 180

# Invisible marks that pick a glyph for the Mongolian, Han or other letter before
# them. The word is the same without them, so they are dropped, not turned into `-`.
_GLYPH_SELECTORS = re.compile("[\u180b-\u180d\u180f\ufe00-\ufe0d\U000e0100-\U000e01ef]")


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
    text = unicodedata.normalize("NFC", _GLYPH_SELECTORS.sub("", title.lower()))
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
    """
    path, old = f"{folder}/{page_stem(title, ascii_stem)}.md", f"{folder}/{ascii_stem}.md"
    if path != old and not (vault / path).exists() and _has_title(vault / old, title):
        return old
    return path


def _has_title(page: Path, title: str) -> bool:
    try:
        text = page.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    found = str(parse_frontmatter(split_frontmatter(text)[0]).get("title") or "")
    return _one_line(found) == _one_line(title)


def _one_line(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())
