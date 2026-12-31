"""Three-way merge for wiki notes, used by ``obsidian-wiki sync`` as a git merge driver.

Git's own line merge turns every concurrent edit to a note into a conflict:
two machines bumping ``updated:`` collide on the same line, and two agents
adding a bullet under the same heading collide at the same spot. These are the
same rules the hosted hub uses, so a vault merges the same way wherever it
syncs:

- frontmatter merges key by key: ``updated`` / ``lifecycle_changed`` take the
  later value, ``created`` the earlier, ``tags`` / ``sources`` / ``aliases``
  take the union;
- the body merges line by line (``git merge-file``); where both sides only
  added lines at the same spot, both are kept;
- append-only notes (``log.md``, ``journal/``) keep both sides everywhere
  (git's ``merge=union``);
- ``_meta/todos.md`` merges thread by thread (see ``_merge_todos``);
- generated notes (``index.md``, ``hot.md``, ``_insights.md``) take the
  incoming side; they are rebuilt anyway. The one hand-kept part,
  ``## Key Takeaways`` in ``hot.md``, merges line by line.

What still collides (the same line changed both ways) is left to the caller,
which keeps one side and saves the other as a conflict copy.

Run by git as ``python -m obsidian_wiki.merge %O %A %B %P``: exit 0 with the
result written over %A, or exit 1 for a conflict.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

TODOS = "_meta/todos.md"
UNION = ("log.md", TODOS)
DERIVED = ("index.md", "hot.md", "_insights.md")
LATER = {"updated", "lifecycle_changed"}
SETS = {"tags", "sources", "aliases"}


def is_union(path: str) -> bool:
    return path in UNION or path.startswith("journal/")


def _split(text: str) -> Tuple[Optional[Dict[str, str]], str]:
    """Frontmatter as ordered top-level key blocks (continuation lines stay with their key), and the body."""
    match = re.match(r"---\n([\s\S]*?)\n---(\n|$)", text)
    if not match:
        return None, text
    front: Dict[str, str] = {}
    key = None
    for line in match.group(1).split("\n"):
        top = re.match(r"([A-Za-z0-9_][\w.-]*):", line)
        if top:
            key = top.group(1)
            front[key] = line
        elif key:
            front[key] += "\n" + line
        else:
            return None, text  # text before the first key: not frontmatter we understand
    return front, text[match.end():]


def _items(block: Optional[str]) -> List[str]:
    if block is None:
        return []
    scalar = _value(block.split("\n")[0])
    if scalar and not scalar.startswith("["):
        return [scalar.strip("\"'")]  # `sources: one.md` is a one-item list
    inline = re.match(r"[^:]+:\s*\[(.*)\]\s*$", block)
    if inline:
        return [s.strip() for s in inline.group(1).split(",") if s.strip()]
    found = (re.match(r"\s*-\s+(.*)$", line) for line in block.split("\n")[1:])
    return [m.group(1).strip() for m in found if m]


def _value(block: str) -> str:
    return re.sub(r"^[^:]+:\s*", "", block).strip()


def _merge_key(key: str, o: Optional[str], a: Optional[str], b: Optional[str]) -> Tuple[bool, Optional[str]]:
    """(ok, merged block or None for "drop the key")."""
    if a == b:
        return True, a
    if a == o:
        return True, b
    if b == o:
        return True, a
    if key in LATER and a is not None and b is not None:
        return True, a if _value(a) >= _value(b) else b
    if key == "created" and a is not None and b is not None:
        return True, a if _value(a) <= _value(b) else b
    if key in SETS:
        base, mine, theirs = set(_items(o)), _items(a), _items(b)
        removed = {x for x in base if x not in mine or x not in theirs}
        merged = [x for x in dict.fromkeys(mine + theirs) if x not in removed]
        if not merged or "[" in (a if a is not None else b or ""):
            return True, f"{key}: [{', '.join(merged)}]"
        return True, "\n".join([f"{key}:"] + [f"  - {x}" for x in merged])
    return False, None


def _merge_lines(base: str, current: str, incoming: str, union: bool, inserts: bool = True) -> Optional[str]:
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for name, text in (("current", current), ("base", base), ("incoming", incoming)):
            path = Path(tmp) / name
            path.write_bytes(text.encode("utf-8"))
            files.append(str(path))
        flags = ["--union"] if union else ["--diff3"]
        result = subprocess.run(["git", "merge-file", "-p", *flags, *files], capture_output=True)
    if result.returncode < 0 or result.returncode > 127:
        raise RuntimeError(f"git merge-file failed: {result.stderr.decode('utf-8', 'replace').strip()}")
    text = result.stdout.decode("utf-8")
    if result.returncode == 0:
        return text
    # Conflicts: fine only where both sides purely added lines (empty base section); keep both, current first.
    # Not without a base (two writers creating the same note): there every line looks added.
    out: List[str] = []
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        if not lines[i].startswith("<<<<<<< "):
            out.append(lines[i])
            i += 1
            continue
        sections: List[List[str]] = [[], [], []]
        part = 0
        i += 1
        while i < len(lines) and not lines[i].startswith(">>>>>>> "):
            if lines[i].startswith("||||||| ") and part == 0:
                part = 1
            elif lines[i].rstrip("\r\n") == "=======" and part == 1:
                part = 2
            else:
                sections[part].append(lines[i])
            i += 1
        i += 1
        mine, original, theirs = sections
        if original or not inserts:
            return None
        if mine and theirs and not mine[-1].endswith("\n"):
            mine[-1] += "\n"
        out.extend(mine + theirs)
    return "".join(out)


TODO_ROW = re.compile(r"\| *(t(\d+)) *\|")


def _todo_rows(text: str) -> Tuple[Dict[str, str], str, str]:
    """Todo rows by id (a repeated id gets a ``#2`` key), and the text before and after them."""
    rows: Dict[str, str] = {}
    before: List[str] = []
    after: List[str] = []
    for line in text.split("\n"):
        found = TODO_ROW.match(line)
        if not found:
            (after if rows else before).append(line)
            continue
        line = line.rstrip()
        key, n = found.group(1), 1
        while key in rows and rows[key] != line:
            n += 1
            key = f"{found.group(1)}#{n}"
        rows[key] = line
    return rows, "\n".join(before), "\n".join(after)


def _merge_todos(base: str, current: str, incoming: str) -> Optional[str]:
    """The todo table, one thread at a time, so an edited row is not kept twice.

    A thread changed on one side takes that change; changed on both, the later
    Touched wins. On the same day a closed row beats an open one with the same
    text, and two different texts are both kept. Two machines can hand out the
    same id to different threads: both stay, the incoming one renumbered.
    None when the text around the table collides.
    """
    (o, o_top, o_end), (a, a_top, a_end), (b, b_top, b_end) = map(_todo_rows, (base, current, incoming))
    top = _merge_lines(o_top, a_top, b_top, False, bool(o_top.strip()))
    end = _merge_lines(o_end, a_end, b_end, False, bool(o_end.strip()))
    if top is None or end is None:
        return None
    cells = lambda row: [c.strip() for c in re.split(r"(?<!\\)\|", row)[1:-1]]
    words = lambda row: cells(row)[2:3]
    # ISO dates sort as text; on a tie the closed row, then the current side.
    newest = lambda x, y: max(x, y, key=lambda row: (cells(row)[-1], cells(row)[1:2] != ["open"]))
    out: List[str] = []
    extra: List[str] = []
    for key in dict.fromkeys([*a, *b]):
        old, mine, theirs = o.get(key), a.get(key), b.get(key)
        if mine is None or theirs is None:
            row = mine or theirs
            if row != old:  # new here, or edited here and removed there; unchanged means the other side removed it
                out.append(row)
        elif mine == theirs or theirs == old:
            out.append(mine)
        elif mine == old:
            out.append(theirs)
        elif words(mine) == words(theirs) or (old is not None and cells(mine)[-1] != cells(theirs)[-1]):
            out.append(newest(mine, theirs))
        else:
            out.append(mine)
            extra.append(theirs)
    taken = max((int(TODO_ROW.match(row).group(2)) for row in [*o.values(), *a.values(), *b.values()]), default=0)
    for row in extra:
        if any(words(kept) == words(row) for kept in out):
            continue
        taken += 1
        out.append(TODO_ROW.sub(f"| t{taken} |", row, count=1))
    return "\n".join(part for part in (top.rstrip("\n"), "\n".join(out), end.strip("\n")) if part) + "\n"


TAKEAWAYS = re.compile(r"^## Key Takeaways[^\n]*\n(?:(?!## ).*(?:\n|$))*", re.M)


def _takeaways(text: str) -> str:
    found = TAKEAWAYS.search(text)
    return found.group(0) if found else ""


def _merge_hot(base: str, current: str, incoming: str) -> Optional[str]:
    """hot.md: the incoming snapshot, with both sides' Key Takeaways kept."""
    o, a, b = _takeaways(base), _takeaways(current), _takeaways(incoming)
    if a in (b, o):
        return incoming
    merged = a if b == o else _merge_lines(o, a, b, False, bool(o.strip()))
    if merged is None:
        return None
    if b:
        return incoming.replace(b, merged, 1)
    return incoming.rstrip("\n") + "\n\n" + merged


def _merge_lf(path: str, base: str, current: str, incoming: str) -> Optional[str]:
    if current == incoming:
        return current
    if path == "hot.md":
        return _merge_hot(base, current, incoming)
    if path in DERIVED:
        return incoming
    union = is_union(path)
    (o_front, o_body), (a_front, a_body), (b_front, b_body) = _split(base), _split(current), _split(incoming)
    if a_front is None or b_front is None:
        return _merge_lines(base, current, incoming, union, base.strip() != "")
    # With no shared body (both sides created the note, or filled in a stub) every line looks added.
    body_base = o_body if o_front is not None else base
    inserts = body_base.strip() != ""
    front = {}
    for key in dict.fromkeys(list(a_front) + list(b_front)):
        ok, block = _merge_key(key, (o_front or {}).get(key), a_front.get(key), b_front.get(key))
        if not ok:
            return None
        if block is not None:
            front[key] = block
    if path == TODOS:
        body = _merge_todos(body_base, a_body, b_body)
    else:
        body = _merge_lines(body_base, a_body, b_body, union, inserts)
    if body is None:
        return None
    return "---\n" + "\n".join(front.values()) + "\n---\n" + body


def merge(path: str, base: str, current: str, incoming: str) -> Optional[str]:
    """Merged text, or None when the same lines changed both ways."""
    if current == incoming:
        return current
    if path != "hot.md" and path in DERIVED:
        return incoming
    crlf = current.count("\r\n") * 2 > current.count("\n") or ("\n" not in current and "\r\n" in incoming)
    merged = _merge_lf(
        path,
        base.replace("\r\n", "\n"),
        current.replace("\r\n", "\n"),
        incoming.replace("\r\n", "\n"),
    )
    if merged is None:
        return None
    return merged.replace("\n", "\r\n") if crlf else merged


def main(argv: List[str]) -> int:
    base_file, current_file, incoming_file, path = argv
    read = lambda f: Path(f).read_bytes().decode("utf-8")
    try:
        merged = merge(path.replace("\\", "/"), read(base_file), read(current_file), read(incoming_file))
    except UnicodeDecodeError:
        return 1  # not text: let the caller keep both as a conflict copy
    if merged is None:
        return 1
    Path(current_file).write_bytes(merged.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
