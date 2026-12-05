"""GitHub sync for an Obsidian vault.

Single implementation of the git-sync flow, shared by `obsidian-wiki setup` /
`obsidian-wiki sync-setup` (pip/uv installs) and `setup.sh` (source/curl
installs) — see issue #153. Both entrypoints call into this module instead of
each maintaining their own copy of the git plumbing.

The vault's own `git remote` is the source of truth for "is sync configured
and where does it push" — nothing here caches the remote URL elsewhere, so
there's nothing to go stale if the user changes it with plain git commands.
"""

from __future__ import annotations

import hashlib
import re
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

GITIGNORE_CONTENT = (
    ".obsidian/workspace.json\n"
    ".obsidian/workspace-mobile.json\n"
    ".obsidian/cache\n"
    ".trash/\n"
    ".graph-cache.json\n"
    ".env\n"
    ".env.*\n"
    ".obsidian/plugins/*/data.json\n"
)

#: Config files that hold keys. Never staged here, whatever the vault's own
#: .gitignore says: pathspecs, so an existing .gitignore stays untouched.
_SECRET_GLOBS = ("**/.env", "**/.env.*", "**/.obsidian/plugins/*/data.json")
_SECRET_PATHS = tuple(f":(glob,icase){g}" for g in _SECRET_GLOBS)
_SECRET_EXCLUDES = tuple(f":(exclude,glob,icase){g}" for g in _SECRET_GLOBS)

#: Derived files that should never be committed — they are regenerable and
#: churn on every graph change. Backfilled into vaults whose .gitignore
#: predates them.
_DERIVED_IGNORES = (".graph-cache.json",)


def _git(vault_path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(vault_path), *args],
        capture_output=True, encoding="utf-8", errors="replace",
    )


def get_remote(vault_path: Path) -> str | None:
    """Return the vault's `origin` remote URL, or None if unset/not a git repo."""
    if not (vault_path / ".git").is_dir():
        return None
    proc = _git(vault_path, "remote", "get-url", "origin")
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def configure_sync(vault_path: Path, remote: str) -> list[str]:
    """Init git in the vault (if needed), write a default .gitignore, and wire
    `origin` at `remote`. Returns human-readable confirmation lines.

    Raises FileNotFoundError if vault_path doesn't exist, ValueError if remote
    is blank.
    """
    if not vault_path.is_dir():
        raise FileNotFoundError(f"vault not found: {vault_path}")
    remote = remote.strip()
    if not remote:
        raise ValueError("remote URL must not be blank")

    messages = []

    if not (vault_path / ".git").is_dir():
        proc = _git(vault_path, "init", "-q")
        if proc.returncode != 0:
            raise RuntimeError(f"git init failed: {proc.stderr.strip()}")
        messages.append("Initialized git repo in vault")

    gitignore = vault_path / ".gitignore"
    if not gitignore.is_file():
        gitignore.write_text(GITIGNORE_CONTENT, encoding="utf-8")
        messages.append("Created .gitignore in vault")
    else:
        # An existing .gitignore is the user's file — never edit it. Just point
        # out regenerable files that would otherwise be committed.
        existing = gitignore.read_text(encoding="utf-8", errors="replace").split()
        missing = [p for p in _DERIVED_IGNORES if p not in existing]
        if missing:
            messages.append(
                "Tip: add "
                + ", ".join(missing)
                + " to .gitignore — regenerable, and it churns on every graph change"
            )

    has_origin = _git(vault_path, "remote", "get-url", "origin").returncode == 0
    verb = "set-url" if has_origin else "add"
    proc = _git(vault_path, "remote", verb, "origin", remote)
    if proc.returncode != 0:
        raise RuntimeError(f"git remote {verb} failed: {proc.stderr.strip()}")
    messages.append(f"Git remote → {remote}")

    return messages


def _stage(vault_path: Path) -> subprocess.CompletedProcess:
    """`git add -A` minus the secret files, including ones the user staged by hand."""
    add = _git(vault_path, "add", "-A", "--", ".", *_SECRET_EXCLUDES)
    if add.returncode != 0:
        return add
    # --diff-filter=d: a staged removal (`git rm --cached .env`) must still go through.
    staged = _git(
        vault_path, "diff", "--cached", "--name-only", "--no-renames", "--diff-filter=d", "-z",
        "--", *_SECRET_PATHS,
    ).stdout.split("\0")
    paths = [f":(literal){p}" for p in staged if p]
    return _git(vault_path, "reset", "-q", "--", *paths) if paths else add


def run_sync(vault_path: Path, wait: float = 300) -> tuple[int, str]:
    """Commit and push any pending vault changes. Returns (exit_code, message).

    `wait` caps how long to queue behind another sync of the same vault."""
    if not vault_path.is_dir():
        return 1, f"wiki-sync: vault not found at '{vault_path}'"
    if not (vault_path / ".git").is_dir():
        return 1, "wiki-sync: vault is not a git repo — run `obsidian-wiki sync-setup <remote>` first"
    if get_remote(vault_path) is not None:
        # Commit, bring in what other machines and agents pushed (merged by the wiki rules), push.
        from obsidian_wiki.memory import memory_lock

        return pull_and_push(vault_path, lock=lambda: memory_lock(vault_path, timeout=60), label=None, wait=wait)

    add = _stage(vault_path)
    if add.returncode != 0:
        return 1, f"wiki-sync: git add failed: {add.stderr.strip()}"

    diff = _git(vault_path, "diff", "--cached", "--quiet")
    if diff.returncode == 0:
        return 0, "wiki-sync: nothing to commit"

    commit_msg = f"sync {datetime.now():%Y-%m-%d %H:%M}"
    commit = _git(vault_path, "commit", "-m", commit_msg)
    if commit.returncode != 0:
        return 1, f"wiki-sync: git commit failed: {commit.stderr.strip()}"

    has_upstream = _git(vault_path, "rev-parse", "--abbrev-ref", "@{u}").returncode == 0
    push_args = ("push",) if has_upstream else ("push", "-u", "origin", "HEAD")
    push = _git(vault_path, *push_args)
    if push.returncode != 0:
        return 1, f"wiki-sync: git push failed: {push.stderr.strip()}"

    remote = get_remote(vault_path) or "origin"
    return 0, f"wiki-sync: pushed to {remote}"


# --- two-way sync, for a vault served from a container ----------------------
# `run_sync` above is one-way: a laptop pushing its vault. A self-hosted server
# shares the vault with a laptop, so both sides write and it has to pull too.

#: Lock files, journals and caches the vault writers create. Kept out of git via
#: `.git/info/exclude` — local to this clone, so the user's .gitignore is untouched.
SERVER_EXCLUDES = (
    ".memory.lock",
    ".manifest.lock",
    ".memory-transaction.json",
    ".graph-cache.json",
    ".*.tmp",
)


def redact_remote(text: str) -> str:
    """Hide credentials in an https remote (`https://user:token@host/...`).

    A container is usually given a token-bearing URL, and sync messages end up
    in /v1/status and the server log.
    """
    return re.sub(r"(https?://)[^/@\s]+@", r"\1***@", text)


def _ensure_excludes(vault_path: Path) -> None:
    exclude = vault_path / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    have = exclude.read_text(encoding="utf-8").split() if exclude.is_file() else []
    missing = [p for p in SERVER_EXCLUDES if p not in have]
    if missing:
        with exclude.open("a", encoding="utf-8") as fh:
            fh.write("\n# obsidian-wiki server: transient vault files\n")
            fh.write("".join(f"{p}\n" for p in missing))


def bootstrap_remote(vault_path: Path, remote: str) -> str:
    """Make the vault a checkout of `remote`, once, at server start.

    An empty vault is cloned. An existing checkout is left alone (its own
    `origin` wins, as everywhere else in this module). A non-empty directory
    that is not a repo is initialised and pointed at `remote`; the first sync
    pushes it. Never deletes or overwrites a file.
    """
    remote = remote.strip()
    vault_path.mkdir(parents=True, exist_ok=True)
    if (vault_path / ".git").is_dir():
        _ensure_excludes(vault_path)
        return f"wiki-sync: using existing checkout ({redact_remote(get_remote(vault_path) or 'no origin')})"
    if not any(vault_path.iterdir()):
        clone = subprocess.run(
            ["git", "clone", "-q", remote, str(vault_path)],
            capture_output=True, encoding="utf-8", errors="replace",
        )
        if clone.returncode != 0:
            raise RuntimeError(f"git clone failed: {redact_remote(clone.stderr.strip())}")
        _ensure_excludes(vault_path)
        return "wiki-sync: cloned the vault from its remote"
    configure_sync(vault_path, remote)
    _ensure_excludes(vault_path)
    return "wiki-sync: initialised git in the existing vault; the first sync pushes it"


# --- merging: wiki rules first, conflict copies for the rest -----------------

MERGE_DRIVER = "obsidian-wiki"


def _ensure_merge_rules(vault_path: Path) -> None:
    """Merge notes with the wiki rules (obsidian_wiki.merge) in this clone.

    Lives in `.git/info/attributes` and the repo's local config, so no file of
    the user's changes and other clones of the vault are unaffected.
    """
    attributes = vault_path / ".git" / "info" / "attributes"
    attributes.parent.mkdir(parents=True, exist_ok=True)
    rule = f"*.md merge={MERGE_DRIVER}"
    have = attributes.read_text(encoding="utf-8").splitlines() if attributes.is_file() else []
    if rule not in have:
        with attributes.open("a", encoding="utf-8") as fh:
            fh.write(f"# obsidian-wiki: merge notes by the wiki's rules\n{rule}\n")
    python = Path(sys.executable).as_posix()
    _git(vault_path, "config", f"merge.{MERGE_DRIVER}.name", "obsidian-wiki note merge")
    _git(vault_path, "config", f"merge.{MERGE_DRIVER}.driver", f'"{python}" -m obsidian_wiki.merge %O %A %B %P')


def conflict_copy_path(path: str, writer: str, when: datetime | None = None) -> str:
    """`concepts/x.md` → `concepts/x.sync-conflict-<writer>-<UTC time>.md`, the hosted hub's naming."""
    stamp = (when or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    slug = re.sub(r"[^a-z0-9]+", "-", writer.lower()).strip("-")[:40] or "writer"
    stem, dot, suffix = path.rpartition(".")
    if not dot or "/" in suffix:
        stem, suffix = path, ""
    return f"{stem}.sync-conflict-{slug}-{stamp}" + (f".{suffix}" if suffix else "")


def _rebasing(vault_path: Path) -> bool:
    git_dir = vault_path / ".git"
    return (git_dir / "rebase-merge").is_dir() or (git_dir / "rebase-apply").is_dir()


def _settle_rebase(vault_path: Path) -> list[str]:
    """Finish a stopped rebase: where both sides changed a note and the wiki
    merge could not join them, keep the remote's note and save this machine's
    text beside it as a conflict copy. An edit beats a delete. Returns the
    copies made; raises RuntimeError if the rebase still cannot finish.
    """
    copies: list[str] = []
    # Host plus a short id of this checkout: agents on one machine each keep their own clone.
    checkout = hashlib.sha1(str(vault_path.resolve()).encode("utf-8")).hexdigest()[:4]
    writer = f"{socket.gethostname().split('.')[0] or 'machine'}-{checkout}"
    for _ in range(500):
        if not _rebasing(vault_path):
            return copies
        unmerged = _git(vault_path, "ls-files", "-u", "-z").stdout.split("\0")
        stages: dict[str, set[str]] = {}
        for entry in filter(None, unmerged):
            meta, _, path = entry.partition("\t")
            stages.setdefault(path, set()).add(meta.split()[2])
        for path, have in stages.items():
            # Mid-rebase, stage 2 ("ours") is the remote side, stage 3 ("theirs") this machine's commit.
            if "2" in have and "3" in have:
                local = subprocess.run(["git", "-C", str(vault_path), "show", f":3:{path}"], capture_output=True).stdout
                copy = conflict_copy_path(path, writer)
                n = 2
                while (vault_path / copy).exists():
                    copy = conflict_copy_path(path, f"{writer}-{n}")
                    n += 1
                (vault_path / copy).parent.mkdir(parents=True, exist_ok=True)
                (vault_path / copy).write_bytes(local)
                _git(vault_path, "checkout", "--ours", "--", path)
                _git(vault_path, "add", "--", path, copy)
                copies.append(copy)
            else:  # one side deleted it: keep the side that still has it
                _git(vault_path, "checkout", "--ours" if "2" in have else "--theirs", "--", path)
                _git(vault_path, "add", "--", path)
        step = _git(vault_path, "-c", "core.editor=true", "rebase", "--continue")
        if (step.returncode != 0 and _rebasing(vault_path) and not _git(vault_path, "ls-files", "-u").stdout
                and _git(vault_path, "diff", "--cached", "--quiet", "HEAD").returncode == 0):
            _git(vault_path, "rebase", "--skip")  # the commit became empty once resolved
    _git(vault_path, "rebase", "--abort")
    raise RuntimeError("the rebase did not finish")


def pull_and_push(vault_path: Path, lock=None, label: str | None = "server", wait: float = 300) -> tuple[int, str]:
    """Commit local changes, rebase onto the remote, push. Returns (exit_code, message).

    `lock` is a context-manager factory held around the steps that touch the
    working tree (add/commit/rebase), so a server can keep its own writes out
    of a half-applied rebase. Fetch and push run outside it.

    Notes merge by the wiki's rules (obsidian_wiki.merge). Where both sides
    changed the same lines, the remote's note stays and this machine's text is
    saved beside it as `<note>.sync-conflict-<host>-<time>.md`, committed and
    pushed like any note: nothing is lost and sync never stalls. Resolve by
    editing the note and deleting the copy.
    """
    from contextlib import nullcontext

    from obsidian_wiki.cache import AdvisoryLockTimeout, advisory_lock

    if not (vault_path / ".git").is_dir():
        return 1, "wiki-sync: vault is not a git repo"
    if get_remote(vault_path) is None:
        return 1, "wiki-sync: vault has no origin remote"
    # One sync per vault at a time across processes (hooks, CLI, server); `lock` guards the tree within one.
    try:
        with advisory_lock(vault_path / ".git" / "obsidian-wiki-sync.lock", timeout=wait, stale_after=300):
            return _pull_and_push(vault_path, lock or nullcontext, label)
    except AdvisoryLockTimeout:
        return 1, "wiki-sync: another sync of this vault is running; try again shortly"


def _commit_pending(vault_path: Path, label: str | None) -> str | None:
    """Stage and commit what is in the tree; an error message, or None."""
    add = _stage(vault_path)
    if add.returncode != 0:
        return f"wiki-sync: git add failed: {add.stderr.strip()}"
    if _git(vault_path, "diff", "--cached", "--quiet").returncode != 0:
        message = f"sync {datetime.now():%Y-%m-%d %H:%M}" + (f" ({label})" if label else "")
        commit = _git(vault_path, "commit", "-q", "-m", message)
        if commit.returncode != 0:
            return f"wiki-sync: git commit failed: {commit.stderr.strip()}"
    return None


def _pull_and_push(vault_path: Path, guard, label: str | None) -> tuple[int, str]:
    _ensure_excludes(vault_path)
    _ensure_merge_rules(vault_path)
    with guard():
        if _rebasing(vault_path):
            # A run killed mid-rebase (a hook timeout, a closed laptop) left it half done: start over.
            # The abort puts back the local commits, so nothing is lost.
            _git(vault_path, "rebase", "--abort")
        error = _commit_pending(vault_path, label)
        if error:
            return 1, error

    copies: list[str] = []
    # Another machine can push between our fetch and our push; then fetch, merge and try again.
    for attempt in range(5):
        fetch = _git(vault_path, "fetch", "-q", "origin")
        if fetch.returncode != 0:
            return 1, f"wiki-sync: git fetch failed: {redact_remote(fetch.stderr.strip())}"

        branch = _git(vault_path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        upstream = f"origin/{branch}"
        remote_has_branch = _git(vault_path, "rev-parse", "--verify", "-q", upstream).returncode == 0
        has_head = _git(vault_path, "rev-parse", "--verify", "-q", "HEAD").returncode == 0

        if remote_has_branch and has_head:
            with guard():
                # A write can land between the commit above and here: commit it too, so the rebase
                # starts from a clean tree (an autostash that conflicts would be left half applied).
                error = _commit_pending(vault_path, label)
                if error:
                    return 1, error
                rebase = _git(vault_path, "rebase", "-q", upstream)
                if rebase.returncode != 0:
                    try:
                        copies += _settle_rebase(vault_path)
                    except RuntimeError:
                        return 1, (
                            f"wiki-sync: conflict rebasing onto {upstream}; local commits kept, "
                            "nothing pushed — resolve it in a clone and push, the next cycle picks it up"
                        )
        kept = (f"; kept {len(copies)} conflict cop{'y' if len(copies) == 1 else 'ies'} "
                f"({', '.join(copies)}): keep what you want in the note, then delete the copy") if copies else ""

        if not has_head:
            return 0, "wiki-sync: nothing to sync yet"
        ahead = _git(vault_path, "rev-list", "--count", f"{upstream}..HEAD") if remote_has_branch else None
        if ahead is not None and ahead.stdout.strip() == "0":
            return 0, "wiki-sync: up to date"
        push = _git(vault_path, "push", "-q", "-u", "origin", f"HEAD:{branch}")
        if push.returncode == 0:
            return 0, f"wiki-sync: pushed to {redact_remote(get_remote(vault_path) or 'origin')}{kept}"
        if "rejected" not in push.stderr or attempt == 4:
            return 1, f"wiki-sync: git push failed: {redact_remote(push.stderr.strip())}"
    return 1, "wiki-sync: git push failed"  # unreachable


def run_undo(vault_path: Path, pending: bool = False) -> tuple[int, str]:
    """Undo the vault's last change with `git revert`. Returns (exit_code, message).

    Default reverts the latest commit. With `pending`, uncommitted changes are
    first committed locally and that checkpoint is reverted instead — so an
    ingest you have not synced yet can be rolled back. Either way history is
    kept (the undo is itself a commit, revertable) and nothing is pushed.
    """
    if not (vault_path / ".git").is_dir():
        return 1, "wiki-undo: vault is not a git repo — run `obsidian-wiki sync-setup <remote>` first"

    status = _git(vault_path, "status", "--porcelain", "--", ".", *_SECRET_EXCLUDES)
    dirty = bool(status.stdout.strip())
    if dirty and not pending:
        return 1, "wiki-undo: uncommitted changes — pass --pending to undo them, or `obsidian-wiki sync` to keep them"
    if pending and not dirty:
        return 1, "wiki-undo: no pending changes to undo"

    # Check before committing so a refusal never leaves a checkpoint behind.
    if _git(vault_path, "rev-parse", "--verify", "-q", "HEAD" if pending else "HEAD~1").returncode != 0:
        return 1, "wiki-undo: nothing earlier to go back to"

    if pending:
        _stage(vault_path)
        commit = _git(vault_path, "commit", "-m", f"checkpoint before undo {datetime.now():%Y-%m-%d %H:%M}")
        if commit.returncode != 0:
            return 1, f"wiki-undo: git commit failed: {commit.stderr.strip()}"

    subject = _git(vault_path, "log", "-1", "--format=%h %s").stdout.strip()
    revert = _git(vault_path, "revert", "--no-edit", "HEAD")
    if revert.returncode != 0:
        _git(vault_path, "revert", "--abort")
        return 1, f"wiki-undo: git revert failed: {revert.stderr.strip()}"
    return 0, f"wiki-undo: reverted {subject} (run `obsidian-wiki undo` again to go back further)"
