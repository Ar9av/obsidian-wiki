"""`_raw/` expiry sweep: archive or delete unpromoted drafts past their `expires:` date.

A draft opts in with a bare-date `expires: YYYY-MM-DD` frontmatter key. Notes
without one never expire. Promotion stays manual (`wiki-ingest`, on request):
a promoted note is moved to `_raw/_archived/` or recorded in `.manifest.json`,
and this sweep skips both. Task subfolders (`_raw/<task>/`) are walked
recursively; a folder's `_index.md` summary is never swept.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from obsidian_wiki.vault import split_frontmatter

RAW_DIR = "_raw"
ARCHIVED = "_archived"  # promoted by wiki-ingest
EXPIRED = "_expired"  # swept by this module
INDEX_NAME = "_index.md"
_EXPIRES_RE = re.compile(r"^expires:\s*[\"']?(\d{4}-\d{2}-\d{2})[\"']?\s*(?:#.*)?$", re.MULTILINE)


@dataclass(frozen=True)
class Expired:
    path: str  # vault-relative
    expires: str
    action: str  # "archive" | "delete"
    dest: str | None = None

    def as_dict(self) -> dict:
        return {"path": self.path, "expires": self.expires, "action": self.action, "dest": self.dest}


def expiry(path: Path) -> str | None:
    """The note's `expires:` date as `YYYY-MM-DD`, or None if absent or invalid."""
    try:
        front, _ = split_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    match = _EXPIRES_RE.search(front)
    if not match:
        return None
    try:
        date.fromisoformat(match.group(1))
    except ValueError:
        return None
    return match.group(1)


def _ingested(vault: Path) -> set[str]:
    from obsidian_wiki.cache import _load_raw

    try:
        return set(_load_raw(vault).get("sources", {}))
    except Exception:  # an unreadable manifest must not make the sweep delete more
        return set()


def _free(dest: Path) -> Path:
    if not dest.exists():
        return dest
    n = 2
    while (dest.with_name(f"{dest.stem}-{n}{dest.suffix}")).exists():
        n += 1
    return dest.with_name(f"{dest.stem}-{n}{dest.suffix}")


def sweep(
    vault: Path,
    today: str,
    *,
    apply: bool = False,
    delete: bool = False,
    raw_dir: str = RAW_DIR,
) -> list[Expired]:
    """Expired, unpromoted notes under `<vault>/<raw_dir>`; acts on them only if *apply*."""
    vault = Path(vault).resolve()
    root = (vault / raw_dir).resolve()
    if not root.is_dir() or (root != vault and vault not in root.parents):
        return []
    ingested = _ingested(vault)
    found: list[Expired] = []
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root)
        if path.is_symlink() or {ARCHIVED, EXPIRED} & set(rel.parts[:-1]) or rel.name == INDEX_NAME:
            continue
        due = expiry(path)
        if due is None or due >= today:
            continue
        vault_rel = path.relative_to(vault).as_posix()
        if vault_rel in ingested:
            continue
        dest = None if delete else _free(root / EXPIRED / rel)
        found.append(
            Expired(vault_rel, due, "delete" if delete else "archive", dest.relative_to(vault).as_posix() if dest else None)
        )
        if apply:
            if dest is None:
                path.unlink()
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(dest))
    return found
