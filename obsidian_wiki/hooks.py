"""Install, remove, and inspect Claude Code session hooks and the optional Pi recap.

Two hooks bracket a session: ``wiki-session-recap.sh`` at SessionStart injects
the vault's memory, ``wiki-stop-capture.sh`` at Stop nudges a capture. An
opt-in third, ``wiki-prompt-recall.sh`` at UserPromptSubmit, adds the few notes
relevant to each prompt. ``wiki-precompact-capture.sh`` at PreCompact asks the
compaction summary to keep capture-worthy findings, so Stop can still save them. They only take effect once registered in
``~/.claude/settings.json``.

Until now that registration was a prose procedure in ``wiki-setup`` — locate
the script, hand-merge JSON, don't clobber other hooks — and only the Stop hook
had one. So a normal pip install got the storage and the CLI but never the
session-start injection, which is the headline feature. This is that procedure
as code, for both hooks, idempotent, and checkable by ``doctor``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

#: (event, script name) — the order they run in a session.
HOOKS = (
    ("SessionStart", "wiki-session-recap.sh"),
    ("UserPromptSubmit", "wiki-prompt-recall.sh"),
    ("PreCompact", "wiki-precompact-capture.sh"),
    ("Stop", "wiki-stop-capture.sh"),
    ("Stop", "wiki-auto-sync.sh"),
)
#: Installed only when asked for by name (``--only``). Per-prompt recall adds
#: context to every turn, so it is the user's call, not a default.
OPT_IN = frozenset({"UserPromptSubmit"})


def _pkg_dir() -> Path:
    return Path(__file__).resolve().parent


def hook_script(name: str) -> Optional[Path]:
    """Where the bundled hook lives: wheel ``_data/hooks`` or checkout ``.claude/hooks``."""
    for candidate in (
        _pkg_dir() / "_data" / "hooks" / name,
        _pkg_dir().parent / ".claude" / "hooks" / name,
    ):
        if candidate.is_file():
            return candidate
    return None


def settings_path(home: Optional[Path] = None) -> Path:
    return (home or Path.home()) / ".claude" / "settings.json"


def _load(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def _bin_dir() -> Optional[Path]:
    """The directory holding the interpreter that is installing the hooks.

    Deliberately *not* resolved: a venv's ``bin/python3`` is a symlink to the
    system interpreter, so resolving it hands back ``/usr/bin`` and pins the
    PATH to an install that does not have the package. The unresolved path is
    the venv, which is the one that does.
    """
    candidate = Path(sys.executable).parent
    return candidate if candidate.is_dir() else None


def _git_bash_path(path: Path) -> str:
    """A path Git Bash can use, since that is the shell Claude Code runs hooks in.

    On Windows ``str(path)`` is ``C:\\Users\\...``; inside the double-quoted
    command string the backslashes are escapes, so the path collapses to
    ``C:Users...`` and the hook exits 127 silently. Git Bash wants the MSYS
    form, ``/c/Users/...``. Elsewhere a path is already POSIX.
    """
    if os.name != "nt":
        return str(path)
    text = path.as_posix()
    drive, colon, rest = text.partition(":")
    if colon and len(drive) == 1 and drive.isalpha():
        return f"/{drive.lower()}{rest}"
    return text


def _command_for(script: Path) -> str:
    """The shell command to register.

    A venv, pipx or `uv tool` install puts ``obsidian-wiki`` somewhere that is
    not on the PATH a hook inherits, and the system ``python3`` cannot import
    the package either. The hook then registers fine and silently does nothing
    — which is the worst outcome, because a hook that fails quietly is
    invisible from inside a session.

    So pin the installing interpreter's bin directory onto the front of PATH.
    The hook's own resolution (console script, then ``python3 -m``) then finds
    the right install without needing to know about venvs.
    """
    bin_dir = _bin_dir()
    prefix = f'PATH="{_git_bash_path(bin_dir)}:$PATH" ' if bin_dir else ""
    return f'{prefix}bash "{_git_bash_path(script)}"'


def _registered_commands(data: dict, event: str) -> list:
    commands = []
    for group in data.get("hooks", {}).get(event, []) or []:
        for entry in (group or {}).get("hooks", []) or []:
            if isinstance(entry, dict) and entry.get("type") == "command":
                commands.append(str(entry.get("command", "")))
    return commands


def is_registered(data: dict, event: str, script_name: str) -> bool:
    """True when some command for *event* runs a script by this name.

    Matched by basename rather than full path, so a checkout registration at a
    relative path and a global one at an absolute path both count. That is
    also why install is idempotent across the two.
    """
    return any(script_name in command for command in _registered_commands(data, event))


@dataclass(frozen=True)
class HookStatus:
    event: str
    script: str
    bundled: Optional[str]      # where the script was found, or None
    registered: bool
    executable: bool


def status(home: Optional[Path] = None) -> list:
    data = _load(settings_path(home))
    out = []
    for event, name in HOOKS:
        script = hook_script(name)
        out.append(HookStatus(
            event=event,
            script=name,
            bundled=str(script) if script else None,
            registered=is_registered(data, event, name),
            executable=bool(script and os.access(script, os.X_OK)),
        ))
    return out


def _drop_backslash_entries(hooks: dict, event: str, name: str) -> bool:
    """Remove our own entries written with backslash paths, so install rewrites them.

    Anyone who ran setup on Windows before the fix has a registration Git Bash
    cannot run. It looks registered, so install would skip it and leave the
    hook dead forever. Returns True when something was dropped.
    """
    dropped = False
    kept = []
    for group in hooks.get(event, []) or []:
        entries = []
        for entry in (group or {}).get("hooks", []) or []:
            command = str(entry.get("command", "")) if isinstance(entry, dict) else ""
            if name in command and "\\" in command:
                dropped = True
                continue
            entries.append(entry)
        if entries:
            kept.append({**group, "hooks": entries})
    if dropped:
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    return dropped


def install(home: Optional[Path] = None, *, only: Optional[str] = None) -> dict:
    """Register the hooks, appending to whatever is already there.

    Never replaces an existing entry: a user's other hooks for the same event
    stay, and a hook already registered under any path is left alone.
    """
    path = settings_path(home)
    data = _load(path)
    hooks = data.setdefault("hooks", {})
    added, skipped, missing = [], [], []

    for event, name in HOOKS:
        if (only and event != only) or (not only and event in OPT_IN):
            continue
        script = hook_script(name)
        if script is None:
            missing.append(name)
            continue
        repaired = _drop_backslash_entries(hooks, event, name)
        if not repaired and is_registered(data, event, name):
            skipped.append(name)
            continue
        groups = hooks.setdefault(event, [])
        groups.append({
            "matcher": "",
            "hooks": [{"type": "command", "command": _command_for(script)}],
        })
        added.append(name)

    if added:
        _write(path, data)
    return {"settings": str(path), "added": added, "already": skipped, "missing": missing}


def uninstall(home: Optional[Path] = None, *, only: Optional[str] = None) -> dict:
    """Remove our entries and nothing else."""
    path = settings_path(home)
    data = _load(path)
    removed = []
    hooks = data.get("hooks", {})
    for event, name in HOOKS:
        if only and event != only:
            continue
        kept = []
        for group in hooks.get(event, []) or []:
            entries = [
                entry for entry in (group or {}).get("hooks", []) or []
                if not (isinstance(entry, dict) and name in str(entry.get("command", "")))
            ]
            if len(entries) != len((group or {}).get("hooks", []) or []):
                removed.append(name)
            if entries:
                kept.append({**group, "hooks": entries})
        if event in hooks:
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
    if removed:
        _write(path, data)
    return {"settings": str(path), "removed": sorted(set(removed))}


def reachability() -> dict:
    """Can the recap hook actually run the package from a hook's environment?

    The hook prefers ``obsidian-wiki`` on PATH and falls back to
    ``python3 -m obsidian_wiki.cli``. If neither works it exits silently by
    design — safe, but invisible — so this is the one place that says so.
    """
    # Look where the registered command will look: the installing
    # interpreter's bin directory first, then the ambient PATH.
    bin_dir = _bin_dir()
    search = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}" if bin_dir else os.environ.get("PATH", "")
    on_path = shutil.which("obsidian-wiki", path=search)
    python3 = shutil.which("python3", path=search)
    importable = False
    if python3:
        try:
            probe = subprocess.run(
                [python3, "-c", "import obsidian_wiki"],
                capture_output=True, text=True, timeout=15,
            )
            importable = probe.returncode == 0
        except (OSError, subprocess.SubprocessError):
            importable = False
    return {
        "console_script": on_path,
        "python3": python3,
        "python3_can_import": importable,
        "reachable": bool(on_path or importable),
        "hint": (
            "" if (on_path or importable) else
            f"install into the interpreter hooks use, or put `obsidian-wiki` on PATH "
            f"(this session's interpreter is {sys.executable})"
        ),
    }


def _pi_extension(source: bytes) -> bytes:
    """Identify unedited installs across upgrades without trusting a marker alone."""
    digest = hashlib.sha256(source).hexdigest()
    return f"// Managed by obsidian-wiki, sha256={digest}\n".encode() + source


def pi_hook(action: str) -> dict:
    """Manage the opt-in Pi extension without touching skills or Claude settings."""
    from .memory_transaction import atomic_bytes

    agent_dir = os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent"
    path = Path(agent_dir).expanduser() / "extensions" / "obsidian-wiki.js"
    bundled = _pi_extension(Path(__file__).with_name("pi_recap.js").read_bytes())
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Refusing to manage a link or non-file at {path}")
    installed = path.read_bytes() if path.exists() else None
    if installed is not None and installed != _pi_extension(installed.partition(b"\n")[2]):
        raise ValueError(f"{path} is modified or belongs to another extension. Preserving it.")

    change = "unchanged"
    if action == "install" and installed != bundled:
        if installed is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as extension:
                extension.write(bundled)
            change = "installed"
        else:
            atomic_bytes(path, bundled)
            change = "updated"
        installed = bundled
    elif action == "uninstall" and installed is not None:
        path.unlink()
        change, installed = "removed", None

    return {"extension": str(path), "registered": installed is not None,
            "outdated": installed is not None and installed != bundled, "action": change}
