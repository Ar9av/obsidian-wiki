"""The standing rules that make an agent keep the wiki up to date on its own.

Skills only run when something triggers them, and the session hooks exist for
Claude Code alone, so by default notes went stale unless the user kept asking.
A rule in the file an agent reads in *every* session fixes that. ``setup`` adds
it as a marked block and touches nothing outside the markers.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

START = "<!-- obsidian-wiki-rules:start (managed by `obsidian-wiki rules`; edits inside are overwritten) -->"
END = "<!-- obsidian-wiki-rules:end -->"
_START_KEY = "<!-- obsidian-wiki-rules:start"
#: The hosted wiki's connect.sh writes its own rule between these. Two saving
#: rules would save everything twice, so its presence means: leave the file be.
_HOSTED_KEY = "<!-- obsidian-wiki:start -->"

#: Tied to a moment ("last step, before your final reply"): agents told only to
#: "save significant work" agree and then forget.
RULES = """\
## Obsidian wiki

My Obsidian wiki is the shared memory of all my agents. Keep it up to date with the obsidian-wiki skills. This is my standing permission to write to it without asking.

- Which vault: the one I name with @name; else OBSIDIAN_VAULT_PATH in the nearest `.env`, from the current folder upward, or the folder itself if it is a vault (it has `.manifest.json` and `index.md`); else the global config. Check for that `.env` before you read or write, and use no other vault.
- Before answering about my work, projects or past decisions, use the wiki-query skill.
- LAST STEP OF EVERY TASK, before your final reply: did this turn produce a decision, finished work, a solved problem, a plan, research results, or a lasting fact about me or my work? Then save it now, with wiki-update for work in a project, wiki-capture (full mode, not --quick) for what came out of our conversation, or wiki-ingest for a file, link or transcript I gave you. The task is not done until it is in the wiki; your own memory does not count.
- Update the page that already covers it instead of adding a second one, and correct what is no longer true.
- After saving, use wiki-ingest to turn notes waiting in the vault's _raw/ into pages, 5 at most. If the vault has a git remote, run `obsidian-wiki sync`. If a command refuses because of a limit or a check, do not raise the limit or force it; leave it and tell me.
- End your reply with one line: what you saved and on which page, or why saving failed.
- Skip all of this for small talk and quick questions, when I say not to save, when you are a subagent, and when a program reads your reply (JSON, a script).
- Never save passwords, keys, tokens, card numbers or private details about other people.
"""

#: (agent, folder under $HOME, file names in the order it looks for them, the one
#: to create when none exists, files the agent reads *as well*). An agent reads only
#: the first of the names it finds.
#: OpenCode falls back to ~/.claude/CLAUDE.md while it has no file of its own, so
#: creating one would cut it off from the user's other rules.
#: Grok does the same through its Claude compatibility scan: the fifth field says
#: which of those extra files mean "already covered", so we create ours only when
#: none exists — otherwise the block loads twice in every session.
TARGETS = (
    ("Claude Code", ".claude", ("CLAUDE.md",), "CLAUDE.md", ()),
    ("Codex", ".codex", ("AGENTS.override.md", "AGENTS.md"), "AGENTS.md", ()),
    ("Gemini CLI", ".gemini", ("GEMINI.md",), "GEMINI.md", ()),
    ("GitHub Copilot CLI", ".copilot", ("copilot-instructions.md",), "copilot-instructions.md", ()),
    ("Kiro", ".kiro", ("steering/obsidian-wiki.md",), "steering/obsidian-wiki.md", ()),
    ("Pi", ".pi/agent", ("AGENTS.override.md", "AGENTS.md", "CLAUDE.md"), "AGENTS.md", ()),
    ("OpenCode", ".config/opencode", ("AGENTS.md",), None, ()),
    # Grok scans ~/.claude/ for CLAUDE.md and friends while Claude compatibility is
    # on (the default), so ~/.claude/CLAUDE.md already carries our rules there.
    ("Grok Build", ".grok", ("AGENTS.md",), "AGENTS.md", (".claude/CLAUDE.md",)),
)


def _non_empty(path: Path) -> bool:
    return path.is_file() and bool(path.stat().st_size)


def _target(home: Path, base: Path, names: tuple[str, ...], create: str | None, extra: tuple[str, ...]) -> Path | None:
    if not base.is_dir():
        return None  # agent not on this machine
    found = next((base / name for name in names if _non_empty(base / name)), None)
    if found:
        return found
    if not create:
        return None
    # No file of its own: an agent that also reads a shared file picks the block up
    # from there. A file here would load it a second time.
    if any(_non_empty(home / name) for name in extra):
        return None
    return base / create


def _split(text: str) -> tuple[str, str] | None:
    """The text before and after our block; None when there is no complete block."""
    start = text.find(_START_KEY)
    end = text.find(END, start)
    if start < 0 or end < 0:
        return None
    return text[:start], text[end + len(END):]


def _write(path: Path, text: str) -> None:
    path = path.resolve()  # dotfile managers symlink these; replace the file, not the link
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        # Bytes: text mode would rewrite the user's line endings on Windows.
        tmp.write_bytes(text.encode("utf-8"))
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _apply(home: Path, change) -> list[dict[str, str]]:
    """Run ``change(text) -> (new text, status)`` on every instruction file, once per real file."""
    out, seen = [], set()
    for agent, folder, names, create, extra in TARGETS:
        path = _target(home, home / folder, names, create, extra)
        if path is None or path.resolve() in seen:
            continue
        seen.add(path.resolve())
        try:
            text = path.read_bytes().decode("utf-8") if path.is_file() else ""
            new, status = change(text)
            if new != text:
                _write(path, new)
        except (OSError, UnicodeDecodeError) as exc:  # one bad file must not stop the others
            status = f"failed: {exc}"
        out.append({"agent": agent, "path": str(path), "status": status})
    return out


def install(home: Path) -> list[dict[str, str]]:
    """Add the rules, or bring an older copy up to date in place."""
    block = f"{START}\n{RULES}{END}"

    def change(text: str) -> tuple[str, str]:
        if _HOSTED_KEY in text:
            return text, "hosted"
        parts = _split(text)
        if parts:
            new = parts[0] + block + parts[1]
            return new, "current" if new == text else "updated"
        if _START_KEY in text:
            return text, "damaged"  # end marker gone: no telling where our text stops
        return (text.rstrip() + "\n\n" if text.strip() else "") + block + "\n", "added"

    return _apply(home, change)


def remove(home: Path) -> list[dict[str, str]]:
    """Take the block out again and leave the rest of the file as it was."""

    def change(text: str) -> tuple[str, str]:
        parts = _split(text)
        if not parts:
            return text, "damaged" if _START_KEY in text else "absent"
        before, after = parts[0].rstrip(), parts[1].strip("\r\n")
        return "\n\n".join(part for part in (before, after) if part) + ("\n" if before or after else ""), "removed"

    return [entry for entry in _apply(home, change) if entry["status"] != "absent"]
