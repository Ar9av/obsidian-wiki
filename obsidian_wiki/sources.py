"""What happens to a source after ingest: take it back out, or check it again.

Nothing here deletes. A page moves to ``_archives/forgotten/<date>/`` (which
search, the graph and lint skip, and git keeps), a removed manifest entry is
saved beside it, and the source file itself is never touched.

Nothing here goes online either. The agent fetches a web page with the tools it
already uses to ingest one; this module keeps the saved copy and says what changed.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from obsidian_wiki import clock
from obsidian_wiki.cache import (
    _format_hash, _iter_entries, _load_raw, _same_source, _write_manifest, manifest_lock, resolve_key,
)
from obsidian_wiki.memory import parse_frontmatter
from obsidian_wiki.provenance import parse_snapshots_field, unwrap_snapshot_value
from obsidian_wiki.raw import _free
from obsidian_wiki.snapshots import read_snapshots, rewrite_page_snapshots, union_snapshot_paths
from obsidian_wiki.staging import STAGING_DIR, StagingError, resolve_in_vault
from obsidian_wiki.vault import is_instruction_file, skipped_dir, split_frontmatter

RESERVED_ROOT_FILES = frozenset({"index.md", "log.md", "hot.md"})
PAGE_FIELDS = ("pages_produced", "pages_created", "pages_updated")
#: A person has signed these off, so they are never archived as a side effect.
HUMAN_REVIEWED = frozenset({"reviewed", "verified"})


class SourceError(Exception):
    """A source operation could not be performed."""


def _forgotten_dir(vault: Path) -> Path:
    return vault / "_archives" / "forgotten" / clock.today(clock.wiki_timezone(vault))


def page_rel(vault: Path, path: str) -> str:
    """*path* as a vault-relative page path, or ``StagingError`` if it is not a page.

    Same notion of "a page" as the walkers: not instruction files, nothing under a
    hidden or skipped folder at any depth, and no `_`-prefixed folder (`_meta`, ...).
    """
    rel = resolve_in_vault(vault, path).relative_to(Path(vault).resolve())
    if (rel.suffix != ".md" or rel.as_posix() in RESERVED_ROOT_FILES or is_instruction_file(rel)
            or skipped_dir(rel) or any(part.startswith("_") for part in rel.parts)):
        raise StagingError(f"not a wiki page that can be forgotten: {path}")
    return rel.as_posix()


def archive_page(vault: Path, path: str) -> dict[str, str]:
    """Move a page to ``_archives/forgotten/<date>/<same path>``. The caller logs it."""
    rel = page_rel(vault, path)
    page = vault / rel
    if not page.is_file():
        raise FileNotFoundError(f"no such page: {path}")
    dest = _free(_forgotten_dir(vault) / rel)  # forgotten twice in a day: keep both
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(page, dest)
    return {"page": rel, "archived_to": dest.relative_to(vault).as_posix()}


# --- removing a source -------------------------------------------------------

def _names(key: str | None, entry: dict) -> list[str]:
    """Every spelling a manifest entry is known by."""
    copies = entry.get("snapshots")
    return [str(n) for n in (key, entry.get("source_id"), entry.get("source_url"),
                             *(copies if isinstance(copies, list) else ())) if n]


def _bare(name: str) -> str:
    return unwrap_snapshot_value(name).removeprefix("url:").rstrip("/")


def _is_one_of(name: str, names: list[str], vault: Path) -> bool:
    bare = _bare(name)
    path = resolve_key(bare, vault)
    return any(bare == _bare(n) or (path is not None and _same_source(n, path, vault)) for n in names)


def _entry_pages(vault: Path, entry: dict) -> set[str]:
    pages = set()
    for field in PAGE_FIELDS:
        listed = entry.get(field)
        for raw in listed if isinstance(listed, list) else ():
            page = str(raw).strip().strip("[]").strip()
            if page:
                pages.add(page if page.endswith(".md") else f"{page}.md")
    return pages


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip().strip("'\"") for v in value]
    return [str(value)] if value else []


def _why_kept(vault: Path, page: str, removed: list[str], surviving: list[str]) -> str:
    """Why *page* must stay, or "" when only the removed source stands behind it."""
    front = parse_frontmatter(split_frontmatter((vault / page).read_text(encoding="utf-8", errors="replace"))[0])
    if str(front.get("lifecycle", "")).strip() in HUMAN_REVIEWED:
        return f"marked {front['lifecycle']} by a person"
    snapshots = front.get("snapshots") or []
    block = "\n".join(["", *(f"  - {s}" for s in _as_list(snapshots))])
    if others := [s for s in parse_snapshots_field(block) if not _is_one_of(s, removed, vault)]:
        return f"also built from {others[0]}"
    cited = _as_list(front.get("sources"))
    others = [c for c in cited if not _is_one_of(c, removed, vault)]
    # A page records where the source came from (`agent:…`, a URL), which is often not
    # the manifest key. One unmatched entry is that origin, unless it is another source.
    if len(others) > 1 or (others and (len(cited) > 1 or _is_one_of(others[0], surviving, vault))):
        return f"also cites {others[0]}"
    return ""


def plan_removal(vault: Path, source: str, manifest: dict | None = None) -> dict[str, Any]:
    """What removing *source* would do: which pages only it supports, and which stay."""
    vault = Path(vault).resolve()
    entries = list(_iter_entries((_load_raw(vault) if manifest is None else manifest).get("sources", {})))
    cwd_form = [str(Path(source).expanduser().resolve())] if Path(source).expanduser().exists() else []
    hits = [(k, e) for k, e in entries
            if any(_is_one_of(s, _names(k, e), vault) for s in (source, *cwd_form))]
    if not hits:
        close = sorted({k for k, _ in entries if k and source.lower() in k.lower()})[:5]
        raise SourceError(f"no ingested source matches {source!r}"
                          + (f"; did you mean: {', '.join(close)}" if close else ""))
    gone = {id(e) for _, e in hits}
    rest = [(k, e) for k, e in entries if id(e) not in gone]
    removed = [n for k, e in hits for n in _names(k, e)]
    surviving = [n for k, e in rest for n in _names(k, e)]
    elsewhere: dict[str, str] = {}
    for key, entry in rest:
        for page in _entry_pages(vault, entry):
            elsewhere.setdefault(page, key or "another source")

    plan: dict[str, Any] = {"sources": [k or "" for k, _ in hits], "archive": [], "rebuild": [], "missing": [], "ignored": []}
    for page in sorted(set().union(*(_entry_pages(vault, e) for _, e in hits))):
        try:
            rel = page_rel(vault, page)
        except StagingError:  # the manifest is data: never act on a path that is not a page, or ask anyone to
            plan["ignored"].append(page)
            continue
        if not (vault / rel).is_file():
            plan["missing"].append(rel)
        elif why := (f"also built from {elsewhere[page]}" if page in elsewhere
                     else _why_kept(vault, rel, removed, surviving)):
            plan["rebuild"].append({"page": rel, "why": why})
        else:
            plan["archive"].append(rel)
    plan["_gone"] = gone
    return plan


def remove_source(vault: Path, source: str, *, apply: bool = False, link_format: str = "wikilink") -> dict[str, Any]:
    """Archive the pages only *source* supports and drop it from the manifest."""
    vault = Path(vault).resolve()
    if not apply:
        plan = plan_removal(vault, source)
        del plan["_gone"]
        return {**plan, "applied": False}

    with manifest_lock(vault):
        manifest = _load_raw(vault)
        plan = plan_removal(vault, source, manifest)
        gone = plan.pop("_gone")
        sources = manifest["sources"]
        record = _free(_forgotten_dir(vault) / "removed-source.json")
        record.parent.mkdir(parents=True, exist_ok=True)
        dropped = [{"key": k, "entry": e} for k, e in _iter_entries(sources) if id(e) in gone]
        record.write_text(json.dumps({"removed": dropped, **plan}, indent=2, ensure_ascii=False), encoding="utf-8")
        # Pages first: if this stops halfway the entry is still there, so a rerun finishes.
        plan["archive"] = [archive_page(vault, page) for page in plan["archive"]]
        manifest["sources"] = (
            {k: e for k, e in sources.items() if id(e) not in gone} if isinstance(sources, dict)
            else [e for e in sources if id(e) not in gone])
        _write_manifest(vault, manifest)

    from obsidian_wiki import memory as mem

    name = plan["sources"][0] or source
    result = {**plan, "applied": True, "record": record.relative_to(vault).as_posix()}
    try:
        if plan["rebuild"]:
            pages = ", ".join(item["page"] for item in plan["rebuild"])
            mem.add_todo(vault, f"Rebuild without the removed source {name}: {pages}", origin="sources remove")
        synced = mem.sync_memory(vault, "SOURCE_REMOVE", {
            "source": name, "archived": len(plan["archive"]), "rebuild": len(plan["rebuild"]),
            "record": result["record"]}, link_format=link_format)
        if synced["skipped"]:  # a hand-kept index.md is never rewritten, so it still lists the pages
            result["memory_error"] = f"index.md and hot.md were not updated: {synced['skipped']}"
    except (mem.MemoryError_, OSError) as exc:  # the removal itself is done; say what is left
        result["memory_error"] = f"{exc}; run `obsidian-wiki memory sync`"
    return result


# --- web sources: keep a copy, notice when the page changes ------------------

_URL_RE = re.compile(r"(?:url:)?(https?://\S+)")
#: Obsidian goes blank on a Markdown file of 1-2 MB (lint's `oversized_pages`).
MAX_SNAPSHOT_BYTES = 1_000_000
#: Less text than this share of the saved copy is a login wall or a blank render,
#: not an edit. A failed fetch must never read as "the page changed".
MIN_SHARE = 0.3
MAX_DIFF_LINES = 200


def _url(value: str) -> str:
    match = _URL_RE.fullmatch(value.strip())
    if not match:
        raise SourceError(f"not a web address: {value!r}")
    return match.group(1)


def _entry_url(key: str | None, entry: dict) -> str:
    return next((m.group(1) for n in _names(key, entry) if (m := _URL_RE.fullmatch(n))), "")


def _last_seen(entry: dict) -> str:
    return max(str(entry.get(f) or "")[:10] for f in ("last_checked", "last_ingested", "ingested_at"))


def list_urls(vault: Path, *, older_than: int = 30) -> list[dict[str, Any]]:
    """Every ingested web address, oldest check first; ``due`` once *older_than* days have passed."""
    vault = Path(vault).resolve()
    cutoff = (date.fromisoformat(clock.today(clock.wiki_timezone(vault))) - timedelta(days=older_than)).isoformat()
    found = []
    for key, entry in _iter_entries(_load_raw(vault).get("sources", {})):
        if url := _entry_url(key, entry):
            copies = entry.get("snapshots") or []
            found.append({"url": url, "pages": sorted(_entry_pages(vault, entry)), "last_seen": _last_seen(entry),
                          "due": _last_seen(entry) <= cutoff, "snapshot": copies[-1] if copies else None,
                          "fetched_with": entry.get("fetched_with")})
    return sorted(found, key=lambda item: (item["last_seen"], item["url"]))


def _find_url(vault: Path, manifest: dict, url: str) -> dict | None:
    return next((e for k, e in _iter_entries(manifest.get("sources", {})) if _is_one_of(url, _names(k, e), vault)), None)


def _lines(text: str) -> list[str]:
    return [line for raw in text.splitlines() if (line := " ".join(raw.split()))]


def compare_url(vault: Path, url: str, fetched: str) -> dict[str, Any]:
    """Compare a fresh fetch with the saved copy. Changes no page and no saved copy.

    ``status``: ``unchanged``, ``changed`` (with a diff), ``no_baseline`` (ingested
    before copies were kept), or ``unusable`` (too little text to judge).
    """
    vault, url = Path(vault).resolve(), _url(url)
    with manifest_lock(vault):
        manifest = _load_raw(vault)
        entry = _find_url(vault, manifest, url)
        if entry is None:
            raise SourceError(f"not an ingested web address: {url}")
        copies = entry.get("snapshots") or []
        result: dict[str, Any] = {"url": url, "pages": sorted(_entry_pages(vault, entry)),
                                  "snapshot": copies[-1] if copies else None, "fetched_with": entry.get("fetched_with")}
        new = _lines(fetched)
        saved = resolve_in_vault(vault, copies[-1]) if copies else None
        if saved is None or not saved.is_file():
            return {**result, "status": "no_baseline" if new else "unusable"}
        old = _lines(split_frontmatter(saved.read_text(encoding="utf-8", errors="replace"))[1])
        if len("".join(new)) < MIN_SHARE * len("".join(old)) or not new:
            return {**result, "status": "unusable"}
        diff = list(difflib.unified_diff(old, new, "saved", "now", lineterm="", n=1))
        if not diff:
            # Only now: a change nobody has acted on must stay due, not go quiet for a month.
            entry["last_checked"] = datetime.now(timezone.utc).isoformat()
            _write_manifest(vault, manifest)
            return {**result, "status": "unchanged"}
    return {**result, "status": "changed", "diff": diff[:MAX_DIFF_LINES], "diff_lines": len(diff)}


def save_url(vault: Path, url: str, fetched: str, pages: list[str], *, fetched_with: str = "") -> dict[str, Any]:
    """Keep what was fetched under ``_raw/_archived/`` and record it on the manifest and pages.

    The earlier copy stays: pages may cite its lines.
    """
    vault, url = Path(vault).resolve(), _url(url)
    if not _lines(fetched):
        raise SourceError("nothing to save: the fetched text is empty")
    if len(fetched.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        raise SourceError(f"too large to keep in a vault: over {MAX_SNAPSHOT_BYTES:,} bytes")
    if not re.fullmatch(r"[\w.-]*", fetched_with):
        raise SourceError(f"bad tool name: {fetched_with!r}")
    rels = [page_rel(vault, page) for page in pages]
    # A page still waiting in `_staging/` is the one built from this text, not its live version.
    files = [staged if (staged := vault / STAGING_DIR / rel).is_file() else vault / rel for rel in rels]
    if absent := [rel for rel, file in zip(rels, files) if not file.is_file()]:
        raise SourceError(f"no such page: {', '.join(absent)}")

    day = clock.today(clock.wiki_timezone(vault))
    slug = re.sub(r"[^a-z0-9]+", "-", re.sub(r"^https?://", "", url.lower())).strip("-")[:60].strip("-")
    with manifest_lock(vault):
        dest = _free(vault / "_raw" / "_archived" / f"web-{slug}-{day}.md")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f"---\nsource_url: {json.dumps(url)}\nfetched: {day}\n---\n{fetched.rstrip()}\n", encoding="utf-8")
        copy = dest.relative_to(vault).as_posix()

        manifest = _load_raw(vault)
        entry = _find_url(vault, manifest, url)
        if entry is None:
            entry = {}
            sources = manifest.setdefault("sources", {})
            if isinstance(sources, list):
                sources.append(entry)
                entry["path"] = f"url:{url}"
            else:
                sources[f"url:{url}"] = entry
        now = datetime.now(timezone.utc).isoformat()
        listed = entry.get("pages_produced")  # a bare count in older manifests
        entry.update(
            source_url=url, last_ingested=now, last_checked=now,
            content_hash=_format_hash(entry.get("content_hash"), hashlib.sha256(dest.read_bytes()).hexdigest()),
            snapshots=[*(entry.get("snapshots") or []), copy],
            pages_produced=sorted({*(listed if isinstance(listed, list) else ()), *rels}))
        if fetched_with:
            entry["fetched_with"] = fetched_with
        _write_manifest(vault, manifest)
    for file in files:
        rewrite_page_snapshots(file, union_snapshot_paths(read_snapshots(file), [copy]))
    return {"url": url, "snapshot": copy, "pages": rels}
