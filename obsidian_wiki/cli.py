"""obsidian-wiki installer CLI.

Python port of ``setup.sh`` for the pip-installed package. The skill content
lives inside the installed package (``obsidian_wiki/_data/skills``) instead of a
cloned repo, so this wires the bundled skills into every supported AI agent's
skills directory and writes the global config (XDG-style, under
``$XDG_CONFIG_HOME/obsidian-wiki`` by default) so the skills resolve the vault
from any project.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import json
import os
import re
import shutil
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict

from obsidian_wiki import __version__
from obsidian_wiki.vault import is_vault_root

HOME = Path.home()


def _resolve_global_config_dir() -> Path:
    """Resolve the global config directory, XDG-first with legacy fallback.

    New installs land under ``$XDG_CONFIG_HOME/obsidian-wiki`` (default
    ``~/.config/obsidian-wiki``, per the XDG Base Directory spec). Installs that
    already have a ``~/.obsidian-wiki`` directory keep using it, so upgrading
    doesn't strand a working config.
    """
    xdg_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    xdg_dir = (Path(xdg_home).expanduser() if xdg_home else HOME / ".config") / "obsidian-wiki"
    legacy_dir = HOME / ".obsidian-wiki"
    if legacy_dir.is_dir() and not xdg_dir.exists():
        return legacy_dir
    return xdg_dir


GLOBAL_CONFIG_DIR = _resolve_global_config_dir()
GLOBAL_CONFIG = GLOBAL_CONFIG_DIR / "config"

# Skills usable from any project (no vault context needed beyond the global
# config). These are also installed globally for agents that only scope skills
# per-project, so cross-project sync/query/context work everywhere.
PORTABLE_SKILLS = ("wiki-update", "wiki-query", "wiki-context-pack")


class SchemaOptions(TypedDict):
    allowed_lifecycles: frozenset[str]
    allowed_relationship_types: frozenset[str]
    required_trust_fields: tuple[str, ...]
    schema_source: str


# ── Data resolution ──────────────────────────────────────────────────────────
# Works for both a built wheel (data under <pkg>/_data) and an editable/source
# checkout (data at the repo root next to the package).
def _pkg_dir() -> Path:
    return Path(__file__).resolve().parent


def skills_dir() -> Path:
    """Return the directory holding the bundled skill folders."""
    for cand in (_pkg_dir() / "_data" / "skills", _pkg_dir().parent / "skills"):
        if cand.is_dir():
            return _as_configured(cand)
    raise FileNotFoundError(
        "Could not locate bundled skills. Reinstall obsidian-wiki "
        "(`pip install --force-reinstall obsidian-wiki`)."
    )


def _as_configured(skills: Path) -> Path:
    """Spell *skills* through ``OBSIDIAN_WIKI_REPO`` when that is the same folder.

    A version manager can keep a stable alias (mise: ``latest``) beside each
    versioned install, while ``__file__`` always resolves to the versioned one.
    A user who points the config at the alias keeps it, in the config and in the
    skill links. A path that leads anywhere else is stale and gets replaced.
    """
    configured = _read_config_value("OBSIDIAN_WIKI_REPO")
    if configured:
        alias = Path(configured).expanduser() / skills.name
        try:
            if alias.is_absolute() and alias.samefile(skills):
                return alias
        except OSError:
            pass
    return skills


def extension_dir() -> Path | None:
    """Return the browser extension folder to load unpacked, if bundled.

    Wheel installs get it at ``_data/extension``; a source checkout keeps it at
    ``extensions/brain``.
    """
    for cand in (_pkg_dir() / "_data" / "extension", _pkg_dir().parent / "extensions" / "brain"):
        if (cand / "manifest.json").is_file():
            return cand
    return None


def bootstrap_dir() -> Path | None:
    """Return the directory containing agent bootstrap context files.

    For a wheel this is ``_data/bootstrap``; for a source checkout the files are
    spread across the repo root, so we return the repo root and resolve each
    file via the repo-relative layout in ``_bootstrap_files``.
    """
    built = _pkg_dir() / "_data" / "bootstrap"
    if built.is_dir():
        return built
    repo = _pkg_dir().parent
    if (repo / "AGENTS.md").is_file():
        return repo
    return None


def list_skills() -> list[str]:
    """Names of the bundled skills: folders holding a SKILL.md, not tool leftovers such as `.prismor/`."""
    return sorted(p.name for p in skills_dir().iterdir() if (p / "SKILL.md").is_file())


# ── Skill installation ───────────────────────────────────────────────────────
def _is_link_or_junction(path: Path) -> bool:
    """Return whether *path* is a link, including a Windows directory junction."""
    if path.is_symlink():
        return True

    is_junction = getattr(path, "is_junction", None)
    if is_junction is not None:
        return bool(is_junction())

    if os.name != "nt":
        return False
    try:
        file_info = path.lstat()
    except OSError:
        return False

    reparse_tag = getattr(file_info, "st_reparse_tag", None)
    if reparse_tag is not None:
        return reparse_tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)

    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(getattr(file_info, "st_file_attributes", 0) & reparse_flag)


def _is_symlink_privilege_error(error: OSError) -> bool:
    """Return whether Windows rejected link creation for missing privilege."""
    return os.name == "nt" and getattr(error, "winerror", None) == 1314


# Set when a symlink install falls back to copying, so the warning prints once
# and the setup summary can report the mode that actually happened.
_SYMLINK_FALLBACK = False


def install_skills(
    target_dir: Path,
    label: str,
    *,
    subset: tuple[str, ...] | None = None,
    mode: str = "symlink",
    quiet: bool = False,
) -> int:
    """Install bundled skills into *target_dir*. Returns the count installed."""
    src_root = skills_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    global _SYMLINK_FALLBACK
    installed = 0
    install_mode = "copy" if _SYMLINK_FALLBACK else mode
    for name in list_skills():
        skill = src_root / name
        if subset is not None and name not in subset:
            continue
        link_path = target_dir / name

        if _is_link_or_junction(link_path) or link_path.is_file():
            link_path.unlink()
        elif link_path.is_dir():
            # A real directory we previously copied here is safe to replace;
            # anything else is the user's and we leave it alone.
            if (link_path / "SKILL.md").exists():
                shutil.rmtree(link_path)
            else:
                print(f"   ⚠️  {link_path} is not a managed skill, skipping")
                continue

        if install_mode == "symlink":
            try:
                link_path.symlink_to(skill, target_is_directory=True)
            except OSError as error:
                if not _is_symlink_privilege_error(error):
                    raise
                install_mode = "copy"
                if not _SYMLINK_FALLBACK:
                    print(
                        "Warning: symbolic links are unavailable; "
                        "copying skills instead. Use Developer Mode or "
                        "--copy to choose this explicitly."
                    )
                _SYMLINK_FALLBACK = True
                shutil.copytree(skill, link_path)
        else:  # copy
            shutil.copytree(skill, link_path)

        if not (link_path / "SKILL.md").exists():
            raise RuntimeError(f"broken skill install: {link_path} -> {skill}")
        installed += 1

    if not quiet:
        print(f"✅  Installed {installed} skills → {label}")
    return installed


# Agents whose skills directory lives under $HOME. (path-under-home, label,
# subset). All get every skill — pip users have no cloned repo to host
# project-scoped skills, so everything must be globally discoverable.
GLOBAL_AGENT_DIRS: list[tuple[str, str, tuple[str, ...] | None]] = [
    (".claude/skills", "~/.claude/skills/ (Claude Code)", None),
    (".gemini/skills", "~/.gemini/skills/ (Gemini CLI)", None),
    (".gemini/antigravity/skills", "~/.gemini/antigravity/skills/ (Antigravity, legacy)", None),
    (".codex/skills", "~/.codex/skills/ (Codex)", None),
    (".hermes/skills", "~/.hermes/skills/ (Hermes default)", None),
    (".openclaw/skills", "~/.openclaw/skills/ (OpenClaw)", None),
    (".copilot/skills", "~/.copilot/skills/ (GitHub Copilot CLI)", None),
    (".trae/skills", "~/.trae/skills/ (Trae)", None),
    (".trae-cn/skills", "~/.trae-cn/skills/ (Trae CN)", None),
    (".kiro/skills", "~/.kiro/skills/ (Kiro CLI)", None),
    # Grok Build (the `grok` CLI) and Grok Bot, its desktop front end, both scan
    # ~/.grok/skills, and Grok also falls back to ~/.claude/skills.
    (".grok/skills", "~/.grok/skills/ (Grok Build CLI, Grok Bot)", None),
    # Pi also scans ~/.agents/skills, so it gets no tree of its own: a second
    # copy of each skill makes Pi report a name collision (#62).
    (".agents/skills", "~/.agents/skills/ (OpenCode, Aider, Droid, Pi, generic)", None),
]

# Skill dirs older releases populated that now duplicate ~/.agents/skills
# (or .agents/skills) for an agent that scans both.
REDUNDANT_SKILL_DIRS = (".pi/agent/skills",)
REDUNDANT_PROJECT_SKILL_DIRS = (".pi/skills",)


def remove_redundant_skills(target_dir: Path) -> int:
    """Remove skills an older setup installed into *target_dir*.

    Only entries that are provably ours go: a link resolving to the bundled
    skill, or a directory whose SKILL.md is byte-identical to the bundled one.
    Anything the user wrote or edited is left alone. Returns the count removed.
    """
    if not target_dir.is_dir():
        return 0
    src_root = skills_dir()
    removed = 0
    for skill in sorted(p for p in src_root.iterdir() if p.is_dir()):
        path = target_dir / skill.name
        bundled_md = skill / "SKILL.md"
        try:
            if _is_link_or_junction(path):
                if path.resolve() != skill.resolve():
                    continue
                path.unlink() if path.is_symlink() else path.rmdir()
            elif path.is_dir() and (path / "SKILL.md").is_file():
                if (path / "SKILL.md").read_bytes() != bundled_md.read_bytes():
                    continue
                shutil.rmtree(path)
            else:
                continue
        except OSError:
            continue
        removed += 1
    if removed:
        print(f"🧹  Removed {removed} duplicate skills from {target_dir} (now served from .agents/skills)")
    return removed


def install_global_skills(mode: str) -> None:
    for rel, label, subset in GLOBAL_AGENT_DIRS:
        install_skills(HOME / rel, label, subset=subset, mode=mode)
    for rel in REDUNDANT_SKILL_DIRS:
        remove_redundant_skills(HOME / rel)
    _install_hermes_profiles(mode)


def _install_hermes_profiles(mode: str) -> None:
    """Mirror setup.sh: install into the active and all named Hermes profiles."""
    hermes_home = os.environ.get("HERMES_HOME")
    handled: set[Path] = set()
    if hermes_home:
        hp = Path(hermes_home).expanduser()
        if hp != HOME / ".hermes":
            install_skills(hp / "skills", f"{hp}/skills/ (Hermes active profile)", mode=mode)
            handled.add(hp)
    profiles = HOME / ".hermes" / "profiles"
    if profiles.is_dir():
        for prof in sorted(p for p in profiles.iterdir() if p.is_dir()):
            if prof in handled:
                continue
            install_skills(
                prof / "skills",
                f"~/.hermes/profiles/{prof.name}/skills/ (Hermes profile: {prof.name})",
                mode=mode,
            )


# ── Project-local install (opt-in) ───────────────────────────────────────────
PROJECT_AGENT_DIRS = [
    (".claude/skills", "Claude Code"),
    (".cursor/skills", "Cursor"),
    (".windsurf/skills", "Windsurf"),
    (".agents/skills", "OpenCode / Pi / generic"),
    (".kiro/skills", "Kiro"),
    (".grok/skills", "Grok Build"),
]

# (bootstrap-relative source path, destination relative to project dir).
# The source path is resolved against bootstrap_dir() for a wheel, or mapped to
# the repo layout for a source checkout (see _resolve_bootstrap_src).
BOOTSTRAP_FILES = [
    ("AGENTS.md", "AGENTS.md"),
    ("cursor/rules/obsidian-wiki.mdc", ".cursor/rules/obsidian-wiki.mdc"),
    ("windsurf/rules/obsidian-wiki.md", ".windsurf/rules/obsidian-wiki.md"),
    ("kiro/steering/obsidian-wiki.md", ".kiro/steering/obsidian-wiki.md"),
    ("agent/rules/obsidian-wiki.md", ".agent/rules/obsidian-wiki.md"),
    ("agent/workflows/obsidian-wiki.md", ".agent/workflows/obsidian-wiki.md"),
    ("github/copilot-instructions.md", ".github/copilot-instructions.md"),
]

# AGENTS.md aliases created as symlinks within the project (single source).
AGENTS_ALIASES = ("CLAUDE.md", "GEMINI.md", ".hermes.md")


def _resolve_bootstrap_src(boot_root: Path, rel: str) -> Path | None:
    """Resolve a bootstrap source path under a wheel layout or repo layout."""
    built = boot_root / rel
    if built.exists():
        return built
    # Source checkout: boot_root is the repo root; files use the repo layout.
    repo_rel = {
        "AGENTS.md": "AGENTS.md",
        "cursor/rules/obsidian-wiki.mdc": ".cursor/rules/obsidian-wiki.mdc",
        "windsurf/rules/obsidian-wiki.md": ".windsurf/rules/obsidian-wiki.md",
        "kiro/steering/obsidian-wiki.md": ".kiro/steering/obsidian-wiki.md",
        "agent/rules/obsidian-wiki.md": ".agent/rules/obsidian-wiki.md",
        "agent/workflows/obsidian-wiki.md": ".agent/workflows/obsidian-wiki.md",
        "github/copilot-instructions.md": ".github/copilot-instructions.md",
    }.get(rel)
    if repo_rel and (boot_root / repo_rel).exists():
        return boot_root / repo_rel
    return None


def install_project(project_dir: Path, mode: str) -> None:
    project_dir.mkdir(parents=True, exist_ok=True)
    print(f"\n📁  Installing project-local files → {project_dir}")
    for rel, _label in PROJECT_AGENT_DIRS:
        install_skills(project_dir / rel, f"{rel}/", mode=mode)
    for rel in REDUNDANT_PROJECT_SKILL_DIRS:
        remove_redundant_skills(project_dir / rel)

    boot_root = bootstrap_dir()
    if boot_root is None:
        print("   ⚠️  Bootstrap files not found in package; skipping context files")
        return

    for rel, dest in BOOTSTRAP_FILES:
        src = _resolve_bootstrap_src(boot_root, rel)
        if src is None:
            continue
        dst = project_dir / dest
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.exists():
            if dst.is_dir() and not dst.is_symlink():
                continue
            dst.unlink()
        shutil.copyfile(src, dst)
    print("✅  Installed bootstrap context files (AGENTS.md, rules, workflows)")

    # AGENTS.md aliases as relative symlinks (copy fallback for symlink-hostile FS).
    for alias in AGENTS_ALIASES:
        link = project_dir / alias
        if link.is_symlink() or link.exists():
            link.unlink()
        try:
            link.symlink_to("AGENTS.md")
        except OSError:
            shutil.copyfile(project_dir / "AGENTS.md", link)
    print(f"✅  Linked AGENTS.md aliases ({', '.join(AGENTS_ALIASES)})")


# ── Config ───────────────────────────────────────────────────────────────────
def _read_config_value(key: str) -> str:
    if not GLOBAL_CONFIG.is_file():
        return ""
    for line in GLOBAL_CONFIG.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def _read_config() -> dict[str, str]:
    if not GLOBAL_CONFIG.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in GLOBAL_CONFIG.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"')
    return values


def resolve_vault_path(cli_vault: str | None) -> str:
    if cli_vault:
        return os.path.expanduser(cli_vault)
    existing = _read_config_value("OBSIDIAN_VAULT_PATH")
    if existing and existing != "/path/to/your/vault":
        return existing
    if sys.stdin.isatty():
        try:
            entered = input("  Where is your Obsidian vault? (absolute path): ").strip()
        except EOFError:
            entered = ""
        if entered:
            return os.path.expanduser(entered)
    return existing


def write_config(vault_path: str, *, quiet: bool = False) -> None:
    """Write the setup-managed keys, preserving everything else in the file.

    Only ``OBSIDIAN_VAULT_PATH``, ``OBSIDIAN_WIKI_REPO`` and
    ``OBSIDIAN_WIKI_VERSION`` are owned by setup. Any other key the user added
    (``OBSIDIAN_LINK_FORMAT``, ``QMD_WIKI_COLLECTION``, sync settings, …) is
    carried over untouched, along with comments and ordering, so re-running
    setup on an existing install is non-destructive.
    """
    GLOBAL_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    # OBSIDIAN_WIKI_REPO points at the bundled data root so skills that reference
    # framework assets (templates, references) can find them post-install.
    repo_root = skills_dir().parent
    managed = {
        "OBSIDIAN_VAULT_PATH": vault_path,
        "OBSIDIAN_WIKI_REPO": str(repo_root),
        "OBSIDIAN_WIKI_VERSION": __version__,
    }

    existing: list[str] = []
    if GLOBAL_CONFIG.is_file():
        existing = GLOBAL_CONFIG.read_text(encoding="utf-8").splitlines()

    out: list[str] = []
    seen: set[str] = set()
    for raw in existing:
        stripped = raw.strip()
        key = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
        if key in managed and not stripped.startswith("#"):
            if key not in seen:
                out.append(f'{key}="{managed[key]}"')
                seen.add(key)
            # Drop duplicate definitions of a managed key.
            continue
        out.append(raw)
    for key, value in managed.items():
        if key not in seen:
            out.append(f'{key}="{value}"')

    GLOBAL_CONFIG.write_text("\n".join(out) + "\n", encoding="utf-8")
    if not quiet:
        print(f"✅  Global config written to {GLOBAL_CONFIG}")


def ensure_global_writing_profile() -> Path:
    target = GLOBAL_CONFIG_DIR / "WRITING.md"
    if target.exists():
        return target
    template = skills_dir() / "llm-wiki" / "references" / "WRITING.md"
    target.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    return target


VAULT_SUBDIRS = (
    "concepts",
    "entities",
    "skills",
    "references",
    "synthesis",
    "journal",
    "projects",
    "_archives",
    "_raw",
    "_staging",
    "_meta",
    ".obsidian",
)


#: One color per category, shared by the graph view and the file explorer so a
#: new vault looks organised the first time it is opened in Obsidian.
CATEGORY_COLORS = {
    "concepts": "#4f8ef7",
    "entities": "#f2a541",
    "skills": "#3cc48a",
    "references": "#9b8cf2",
    "synthesis": "#ef5d7a",
    "journal": "#7fb8c9",
    "projects": "#c9a227",
}
FOLDER_COLORS_SNIPPET = "obsidian-wiki-folders"


def _folder_colors_css() -> str:
    rules = "\n".join(
        f'.nav-folder-title[data-path^="{name}"] {{ color: {color}; }}'
        for name, color in CATEGORY_COLORS.items()
    )
    return (
        "/* Written by obsidian-wiki setup: one color per wiki category, matching the graph view. */\n"
        f"{rules}\n"
        ".nav-folder-title[data-path^=\"_\"] { opacity: 0.55; }\n"
    )


def _graph_settings() -> dict:
    return {
        # Bookkeeping and staging folders are not knowledge; keep them out of the graph.
        "search": "-path:_raw -path:_archives -path:_staging -path:_meta -path:_readouts "
                  "-file:index -file:log -file:hot",
        "showTags": False,
        "showOrphans": True,
        "showArrow": True,
        "hideUnresolved": True,
        "colorGroups": [
            {"query": f"path:{name}", "color": {"a": 1, "rgb": int(color[1:], 16)}}
            for name, color in CATEGORY_COLORS.items()
        ],
    }


def scaffold_vault(vault_path: Path, *, timezone_name: str = "") -> bool:
    """Create the vault directory structure and special files if they don't exist yet.

    Idempotent: existing files/dirs are left untouched. Returns True if the vault
    directory itself had to be created (i.e. this is a brand new vault).
    *timezone_name* (an IANA zone) goes into a new ``index.md``'s frontmatter as
    ``timezone:``; an existing ``index.md`` is not edited here.
    """
    from obsidian_wiki import clock

    created = not vault_path.is_dir()
    for name in VAULT_SUBDIRS:
        (vault_path / name).mkdir(parents=True, exist_ok=True)

    tz = clock.parse_timezone(timezone_name)
    timestamp = clock.stamp(tz)
    timezone_line = f"timezone: {timezone_name.strip()}\n" if timezone_name.strip() else ""

    index_md = vault_path / "index.md"
    if not index_md.exists():
        index_md.write_text(
            "---\n"
            "title: Wiki Index\n"
            f"{timezone_line}"
            "generated_by: obsidian-wiki memory index\n"
            "---\n\n"
            "# Wiki Index\n\n"
            f"*This index is automatically maintained. Last updated: {timestamp}*\n\n"
            "## Concepts\n\n"
            "*No pages yet. Use `wiki-ingest` to add your first source.*\n\n"
            "## Entities\n\n"
            "## Skills\n\n"
            "## References\n\n"
            "## Synthesis\n\n"
            "## Journal\n",
            encoding="utf-8",
        )

    log_md = vault_path / "log.md"
    if not log_md.exists():
        log_md.write_text(
            "---\n"
            "title: Wiki Log\n"
            "---\n\n"
            "# Wiki Log\n\n"
            f'- [{timestamp}] INIT vault_path="{vault_path}" '
            "categories=concepts,entities,skills,references,synthesis,journal\n",
            encoding="utf-8",
        )

    hot_md = vault_path / "hot.md"
    if not hot_md.exists():
        hot_md.write_text(
            "---\n"
            "title: Hot Cache\n"
            f"updated: {timestamp}\n"
            "generated_by: obsidian-wiki memory hot\n"
            "---\n\n"
            "# Hot Cache\n\n"
            "*A ~500-word semantic snapshot of recent activity. Updated after every major write operation.*\n\n"
            "## Recent Activity\n\n"
            f"- [{timestamp}] INIT — vault created at {vault_path}\n\n"
            "## Active Threads\n\n"
            "*None yet — start ingesting sources to populate.*\n\n"
            "## Key Takeaways\n\n"
            "*None yet.*\n\n"
            "## Flagged Contradictions\n\n"
            "*None yet.*\n",
            encoding="utf-8",
        )

    # The owner profile, todo index and approved facts are part of the memory
    # surface: seed them empty so they are discoverable in Obsidian before the first write.
    from obsidian_wiki.facts import FACTS_REL, render_facts
    from obsidian_wiki.memory import (
        PROFILE_REL,
        TODOS_REL,
        render_profile,
        render_todos,
    )

    for relative, render in (
        (PROFILE_REL, render_profile), (TODOS_REL, render_todos), (FACTS_REL, render_facts),
    ):
        target = vault_path / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(render([]), encoding="utf-8")
    # The voice file is the owner's to write: seed the template once, never touch it again.
    from obsidian_wiki.voice import TEMPLATE as VOICE_TEMPLATE, VOICE_REL

    voice_file = vault_path / VOICE_REL
    if not voice_file.exists():
        voice_file.parent.mkdir(parents=True, exist_ok=True)
        voice_file.write_text(VOICE_TEMPLATE.format(created=timestamp[:10]), encoding="utf-8")

    from obsidian_wiki.memory import is_adopted, mark_adopted

    if not is_adopted(vault_path):
        mark_adopted(vault_path)

    manifest_json = vault_path / ".manifest.json"
    if not manifest_json.exists():
        manifest_json.write_text("{}\n", encoding="utf-8")

    app_json = vault_path / ".obsidian" / "app.json"
    if not app_json.exists():
        app_json.write_text(
            json.dumps(
                {
                    "strictLineBreaks": False,
                    "showFrontmatter": False,
                    "defaultViewMode": "preview",
                    "livePreview": True,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    appearance_json = vault_path / ".obsidian" / "appearance.json"
    if not appearance_json.exists():
        appearance_json.write_text(
            json.dumps(
                {"baseFontSize": 16, "enabledCssSnippets": [FOLDER_COLORS_SNIPPET]}, indent=2
            )
            + "\n",
            encoding="utf-8",
        )

    snippet = vault_path / ".obsidian" / "snippets" / f"{FOLDER_COLORS_SNIPPET}.css"
    if not snippet.exists():
        snippet.parent.mkdir(parents=True, exist_ok=True)
        snippet.write_text(_folder_colors_css(), encoding="utf-8")

    graph_json = vault_path / ".obsidian" / "graph.json"
    if not graph_json.exists():
        graph_json.write_text(json.dumps(_graph_settings(), indent=2) + "\n", encoding="utf-8")

    return created


UPDATE_CHECK_CACHE = GLOBAL_CONFIG_DIR / "update-check.json"


def _update_notice() -> str:
    from obsidian_wiki import update_check

    return update_check.notice(__version__, UPDATE_CHECK_CACHE)


def cmd_update_check(args: argparse.Namespace) -> int:
    line = _update_notice()
    if line:
        print(line)
    return 0


def _refresh_installed_skills() -> int:
    """Re-install skills into every agent dir that setup already populated.

    Only directories that already hold at least one of our managed skills are
    touched, in the mode (symlink or copy) they were installed with, so an
    upgrade picks up new skills without spreading into agents the user never
    set up. Returns the number of agent dirs refreshed.
    """
    bundled = set(list_skills())
    refreshed = 0
    for rel, label, subset in GLOBAL_AGENT_DIRS:
        target = HOME / rel
        if not target.is_dir():
            continue
        ours = [p for p in target.iterdir() if p.name in bundled and (p / "SKILL.md").exists()]
        if not ours:
            continue
        mode = "symlink" if any(_is_link_or_junction(p) for p in ours) else "copy"
        install_skills(target, label, subset=subset, mode=mode, quiet=True)
        refreshed += 1
    for rel in REDUNDANT_SKILL_DIRS:
        remove_redundant_skills(HOME / rel)
    return refreshed


def _other_install() -> str:
    """The copy of obsidian-wiki that set up the skills, when it isn't the running one.

    Empty when the running copy may refresh them: it is the same install (an
    in-place upgrade), or the recorded one is unset or gone, so there is nothing
    left to take over. A PR checkout, a scratch copy or a second install must not
    repoint the user's skill links just because its version differs.
    """
    configured = _read_config_value("OBSIDIAN_WIKI_REPO")
    recorded = Path(configured).expanduser() / "skills"
    if not configured or not recorded.is_absolute():
        return ""
    try:
        return "" if not recorded.is_dir() or recorded.samefile(skills_dir()) else configured
    except OSError:  # there but unreadable: not ours to replace
        return configured


def _check_stale() -> None:
    """Refresh the skills after an upgrade; warn if they are missing or belong to another copy."""
    if not GLOBAL_CONFIG.is_file():
        print(
            f"⚠️  obsidian-wiki {__version__} is installed but setup has never been run.\n"
            f"   Run: obsidian-wiki setup --vault /path/to/your/vault",
            file=sys.stderr,
        )
        return

    setup_version = _read_config_value("OBSIDIAN_WIKI_VERSION")
    if setup_version and setup_version != __version__:
        if other := _other_install():
            print(
                f"⚠️  your skills come from another copy of obsidian-wiki ({setup_version} in {other}).\n"
                f"   This copy ({__version__}) left them alone. To switch to it, run `setup` with this copy.",
                file=sys.stderr,
            )
            return
        try:
            # Everything here goes to stderr: the command that triggered the
            # check may be printing JSON on stdout.
            with contextlib.redirect_stdout(sys.stderr):
                refreshed = _refresh_installed_skills()
                write_config(_read_config_value("OBSIDIAN_VAULT_PATH"), quiet=True)
        except Exception as exc:  # never fail the user's command over this
            print(
                f"⚠️  obsidian-wiki upgraded {setup_version} → {__version__} but the skills "
                f"could not be refreshed ({exc}).\n   Run: obsidian-wiki setup",
                file=sys.stderr,
            )
            return
        if refreshed:
            print(
                f"✅  obsidian-wiki upgraded {setup_version} → {__version__}: "
                f"refreshed skills in {refreshed} agent dir(s).",
                file=sys.stderr,
            )
        return

    # Even if the version matches, check that ~/.claude/skills has the full set.
    claude_skills_dir = HOME / ".claude" / "skills"
    if claude_skills_dir.is_dir():
        bundled = set(list_skills())
        installed = {p.name for p in claude_skills_dir.iterdir() if p.is_dir()}
        missing = bundled - installed
        if missing:
            print(
                f"⚠️  {len(missing)} skill(s) missing from ~/.claude/skills/ "
                f"(e.g. {', '.join(sorted(missing)[:3])}{', ...' if len(missing) > 3 else ''}).\n"
                f"   Run: obsidian-wiki setup",
                file=sys.stderr,
            )


def _doctor_add(
    checks: list[dict[str, str]],
    *,
    name: str,
    status: str,
    detail: str,
    hint: str = "",
) -> None:
    checks.append({
        "name": name,
        "status": status,
        "detail": detail,
        "hint": hint,
    })


def _doctor_status(checks: list[dict[str, str]]) -> str:
    statuses = {check["status"] for check in checks}
    if "fail" in statuses:
        return "fail"
    if "warn" in statuses:
        return "warn"
    return "pass"


def _required_vault_paths(vault: Path) -> list[Path]:
    return [
        vault / "index.md",
        vault / "log.md",
        vault / "hot.md",
        vault / ".manifest.json",
    ]


def _doctor_project_check(project_dir: Path) -> dict[str, str]:
    required = [project_dir / "AGENTS.md", *[project_dir / dest for _src, dest in BOOTSTRAP_FILES[1:]]]
    missing = [path.relative_to(project_dir).as_posix() for path in required if not path.exists()]
    if missing:
        return {
            "status": "warn",
            "detail": f"missing {len(missing)} bootstrap file(s)",
            "hint": f"run: obsidian-wiki setup --project {project_dir}",
        }
    aliases_missing = [alias for alias in AGENTS_ALIASES if not (project_dir / alias).exists()]
    if aliases_missing:
        return {
            "status": "warn",
            "detail": f"missing AGENTS aliases: {', '.join(aliases_missing)}",
            "hint": f"run: obsidian-wiki setup --project {project_dir}",
        }
    return {"status": "pass", "detail": "bootstrap files and aliases present", "hint": ""}


def _doctor_code_understanding_checks(
    project_dir: Path, backend_setting: str, bin_path: str | None
) -> list[dict[str, str]]:
    """Code-understanding readiness checks for a project (issue #167)."""
    checks: list[dict[str, str]] = []

    from obsidian_wiki.ast_extractor import extract

    try:
        data = extract(project_dir)
        if data.get("nodes"):
            checks.append({
                "name": "code-understanding.builtin",
                "status": "pass",
                "detail": f"found {len(data['nodes'])} AST node(s)",
                "hint": "",
            })
        else:
            checks.append({
                "name": "code-understanding.builtin",
                "status": "warn",
                "detail": "no code files found",
                "hint": "code-understand will produce an empty focus map",
            })
    except (OSError, ValueError) as exc:
        checks.append({
            "name": "code-understanding.builtin",
            "status": "warn",
            "detail": f"AST extraction failed: {exc}",
            "hint": "code-understand may not find any symbols",
        })

    rg_path = shutil.which("rg")
    checks.append({
        "name": "code-understanding.rg",
        "status": "pass" if rg_path else "warn",
        "detail": rg_path or "ripgrep (rg) not found on PATH",
        "hint": "" if rg_path else "install ripgrep for cross-file reference evidence",
    })

    from obsidian_wiki.code_understanding import index_state

    codegraph_path = bin_path or shutil.which("codegraph")
    if codegraph_path:
        checks.append({
            "name": "code-understanding.codegraph",
            "status": "pass",
            "detail": str(codegraph_path),
            "hint": "",
        })
    elif backend_setting == "codegraph":
        checks.append({
            "name": "code-understanding.codegraph",
            "status": "fail",
            "detail": "codegraph backend requested but binary not found",
            "hint": "set CODE_UNDERSTANDING_CODEGRAPH_BIN or install codegraph",
        })
    else:
        # info (not warn): optional backend absent must not fail doctor --strict.
        checks.append({
            "name": "code-understanding.codegraph",
            "status": "info",
            "detail": "codegraph binary not found (builtin backend will be used)",
            "hint": "set CODE_UNDERSTANDING_CODEGRAPH_BIN or install codegraph",
        })

    if codegraph_path:
        initialized, fresh, detail = index_state(project_dir)
        checks.append({
            "name": "code-understanding.codegraph-index",
            "status": "pass" if initialized else "warn",
            "detail": detail,
            "hint": "" if initialized else "run: obsidian-wiki code-understand --project <project>",
        })
        if initialized:
            if not (project_dir / ".git").exists():
                # index_state's freshness heuristic needs git-tracked files;
                # without git it cannot see a stale index — compare mtimes directly.
                db = project_dir / ".codegraph" / "codegraph.db"
                codegraph_prefix = str((project_dir / ".codegraph").resolve())
                try:
                    newest = max(
                        p.stat().st_mtime
                        for p in project_dir.rglob("*")
                        if p.is_file()
                        and not str(p.resolve()).startswith(codegraph_prefix)
                    )
                except OSError:
                    newest = 0.0
                if db.stat().st_mtime < newest:
                    fresh = False
                    detail = "stale (codegraph.db older than sources)"
            checks.append({
                "name": "code-understanding.codegraph-fresh",
                "status": "pass" if fresh else "warn",
                "detail": detail,
                "hint": "" if fresh else "re-run: obsidian-wiki code-understand --project <project>",
            })
        gitignore = project_dir / ".gitignore"
        ignored = False
        if gitignore.is_file():
            for line in gitignore.read_text(encoding="utf-8").splitlines():
                pattern = line.strip()
                if not pattern or pattern.startswith("#"):
                    continue
                if pattern in (".codegraph", ".codegraph/"):
                    ignored = True
                    break
        checks.append({
            "name": "code-understanding.codegraph-gitignore",
            "status": "pass" if ignored else "warn",
            "detail": ".codegraph/ is ignored" if ignored else ".codegraph/ is not ignored",
            "hint": "" if ignored else "add .codegraph/ to .gitignore",
        })
    return checks


def run_doctor(*, vault_override: str | None = None, project_dir: str | None = None) -> dict[str, object]:
    checks: list[dict[str, str]] = []

    try:
        bundled = list_skills()
        _doctor_add(
            checks,
            name="bundled-skills",
            status="pass" if bundled else "fail",
            detail=f"{len(bundled)} bundled skill(s) available",
            hint="" if bundled else "reinstall obsidian-wiki",
        )
    except FileNotFoundError as exc:
        _doctor_add(checks, name="bundled-skills", status="fail", detail=str(exc), hint="reinstall obsidian-wiki")
        bundled = []

    boot = bootstrap_dir()
    _doctor_add(
        checks,
        name="bootstrap-assets",
        status="pass" if boot else "fail",
        detail=str(boot) if boot else "bootstrap files not found",
        hint="" if boot else "reinstall obsidian-wiki",
    )

    config = _read_config()
    config_present = GLOBAL_CONFIG.is_file()
    _doctor_add(
        checks,
        name="global-config",
        status="pass" if config_present else "fail",
        detail=str(GLOBAL_CONFIG) if config_present else "global config not written",
        hint="" if config_present else "run: obsidian-wiki setup --vault /path/to/your/vault",
    )

    vault_path = ""
    if vault_override:
        vault_path = os.path.expanduser(vault_override)
    elif config_present:
        vault_path = config.get("OBSIDIAN_VAULT_PATH", "")

    if not vault_path:
        _doctor_add(
            checks,
            name="vault-config",
            status="fail",
            detail="OBSIDIAN_VAULT_PATH is not set",
            hint="run: obsidian-wiki setup --vault /path/to/your/vault",
        )
        vault = None
    else:
        vault = Path(vault_path).expanduser().resolve()
        _doctor_add(
            checks,
            name="vault-config",
            status="pass",
            detail=str(vault),
            hint="",
        )

    setup_version = config.get("OBSIDIAN_WIKI_VERSION", "") if config_present else ""
    if setup_version and setup_version != __version__:
        _doctor_add(
            checks,
            name="setup-version",
            status="warn",
            detail=f"setup ran with {setup_version}; installed package is {__version__}",
            hint="run: obsidian-wiki setup",
        )
    elif config_present:
        _doctor_add(
            checks,
            name="setup-version",
            status="pass",
            detail=f"setup version matches installed package ({__version__})" if setup_version else "setup version not recorded",
            hint="" if setup_version else "re-run setup to record install metadata",
        )

    if vault is not None:
        if vault.is_dir():
            _doctor_add(checks, name="vault-path", status="pass", detail="vault directory exists", hint="")
            missing_core = [path.relative_to(vault).as_posix() for path in _required_vault_paths(vault) if not path.exists()]
            if missing_core:
                _doctor_add(
                    checks,
                    name="vault-core-files",
                    status="warn",
                    detail=f"missing {len(missing_core)} core file(s): {', '.join(missing_core)}",
                    hint="run the wiki setup skill or create the missing files",
                )
            else:
                _doctor_add(checks, name="vault-core-files", status="pass", detail="core vault files present", hint="")

            # Memory surface: an unmigrated vault silently skips index/hot
            # writes on every sync, so it needs to be visible here.
            try:
                from obsidian_wiki import memory as _mem

                mem_status = _mem.memory_status(vault)
                if not mem_status["migrated"]:
                    _doctor_add(
                        checks,
                        name="memory-surface",
                        status="warn",
                        detail="index.md/hot.md predate the memory writer; sync skips them",
                        hint="run: obsidian-wiki memory migrate   (preview first, then --apply)",
                    )
                # Only real drift is worth a warning. `changed` also flips on a
                # cosmetic difference (spacing, ordering), and "index drift
                # +0/-0" tells a reader nothing actionable.
                elif (
                    mem_status["index_drift"]["added"]
                    or mem_status["index_drift"]["removed"]
                    or mem_status["hot"]["over_budget"]
                ):
                    drift = mem_status["index_drift"]
                    reasons = []
                    if drift["added"] or drift["removed"]:
                        reasons.append(f"index drift +{len(drift['added'])}/-{len(drift['removed'])}")
                    if mem_status["hot"]["over_budget"]:
                        reasons.append(f"hot.md {mem_status['hot']['words']}w over cap")
                    _doctor_add(
                        checks,
                        name="memory-surface",
                        status="warn",
                        detail="; ".join(reasons),
                        hint="run: obsidian-wiki memory sync",
                    )
                else:
                    _doctor_add(
                        checks,
                        name="memory-surface",
                        status="pass",
                        detail=f"current — {mem_status['pages']} page(s), "
                               f"{mem_status['hot']['words']}/{mem_status['hot']['max_words']} hot words, "
                               f"{mem_status['todos']['open']} open thread(s)",
                        hint="",
                    )
            except Exception as exc:  # doctor must never crash on one bad check
                _doctor_add(
                    checks,
                    name="memory-surface",
                    status="warn",
                    detail=f"could not read the memory surface: {exc}",
                    hint="run: obsidian-wiki memory status",
                )

            # Session hooks: unregistered means the headline feature — memory
            # injected at session start — silently never happens.
            try:
                from obsidian_wiki import hooks as _hk

                entries = _hk.status()
                reach = _hk.reachability()
                unregistered = [
                    e.script for e in entries if not e.registered and e.event not in _hk.OPT_IN
                ]
                if unregistered:
                    # The hooks are optional, so an install that never asked
                    # for them is not misconfigured — but it also has no
                    # session-start memory, and that is worth one visible line.
                    _doctor_add(
                        checks, name="session-hooks", status="info",
                        detail="not registered (optional): " + ", ".join(unregistered)
                               + " — no memory is injected at session start",
                        hint="run: obsidian-wiki hooks install",
                    )
                elif not reach["reachable"]:
                    _doctor_add(
                        checks, name="session-hooks", status="warn",
                        detail="registered, but hooks cannot reach the package and will exit silently",
                        hint=reach["hint"],
                    )
                else:
                    _doctor_add(
                        checks, name="session-hooks", status="pass",
                        detail="session hooks registered and reachable", hint="",
                    )
            except Exception as exc:
                _doctor_add(
                    checks, name="session-hooks", status="warn",
                    detail=f"could not inspect hooks: {exc}", hint="run: obsidian-wiki hooks status",
                )

            # What the SessionStart hook costs every session, so a growing
            # profile or thread list shows up before it crowds the context.
            try:
                recap_words = int(os.environ.get("WIKI_RECAP_MAX_WORDS") or 350)
                recap = _mem.build_recap(vault, max_words=recap_words)
                # ponytail: chars/4 token estimate, no tokenizer dependency.
                tokens = len(recap) // 4
                _doctor_add(
                    checks, name="session-context", status="info",
                    detail=f"SessionStart injects ~{tokens} tokens "
                           f"({len(recap.split())}/{recap_words} words) of vault memory",
                    hint="trim with: obsidian-wiki memory profile forget / memory todo prune"
                         if len(recap.split()) >= recap_words * 0.9 else "",
                )
            except Exception as exc:
                _doctor_add(
                    checks, name="session-context", status="warn",
                    detail=f"could not render the session recap: {exc}",
                    hint="run: obsidian-wiki memory recap",
                )

            manifest_path = vault / ".manifest.json"
            if manifest_path.exists():
                try:
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    sources = data.get("sources", {})
                    _doctor_add(
                        checks,
                        name="manifest-json",
                        status="pass",
                        detail=f"valid JSON with {len(sources)} tracked source(s)",
                        hint="",
                    )
                except (json.JSONDecodeError, OSError) as exc:
                    _doctor_add(
                        checks,
                        name="manifest-json",
                        status="fail",
                        detail=f"invalid manifest: {exc}",
                        hint="repair or regenerate .manifest.json",
                    )
        else:
            _doctor_add(
                checks,
                name="vault-path",
                status="fail",
                detail=f"vault directory not found: {vault}",
                hint="fix OBSIDIAN_VAULT_PATH or re-run setup",
            )

    agent_summaries: list[str] = []
    partial_agents: list[str] = []
    full_agents = 0
    bundled_set = set(bundled)
    for rel, label, _subset in GLOBAL_AGENT_DIRS:
        agent_dir = HOME / rel
        if not agent_dir.is_dir():
            continue
        installed = {p.name for p in agent_dir.iterdir() if (p.is_dir() or p.is_symlink())}
        missing = bundled_set - installed
        count = len(installed & bundled_set)
        agent_summaries.append(f"{label}: {count}/{len(bundled_set)}")
        if missing:
            partial_agents.append(label)
        else:
            full_agents += 1

    if not agent_summaries:
        _doctor_add(
            checks,
            name="agent-installs",
            status="warn",
            detail="no global agent skill installs found",
            hint="run: obsidian-wiki setup",
        )
    elif partial_agents:
        _doctor_add(
            checks,
            name="agent-installs",
            status="warn",
            detail="; ".join(agent_summaries),
            hint="re-run obsidian-wiki setup to fill missing skills",
        )
    else:
        _doctor_add(
            checks,
            name="agent-installs",
            status="pass",
            detail=f"{full_agents} agent install(s) fully provisioned",
            hint="",
        )

    if project_dir:
        project = Path(project_dir).expanduser().resolve()
        if project.is_dir():
            project_check = _doctor_project_check(project)
            _doctor_add(
                checks,
                name="project-bootstrap",
                status=project_check["status"],
                detail=project_check["detail"],
                hint=project_check["hint"],
            )
            backend_setting, bin_path = _resolve_code_understanding_settings(project)
            for check in _doctor_code_understanding_checks(project, backend_setting, bin_path):
                _doctor_add(
                    checks,
                    name=check["name"],
                    status=check["status"],
                    detail=check["detail"],
                    hint=check.get("hint", ""),
                )
        else:
            _doctor_add(
                checks,
                name="project-bootstrap",
                status="fail",
                detail=f"project directory not found: {project}",
                hint="pass an existing directory",
            )

    return {
        "status": _doctor_status(checks),
        "checks": checks,
        "meta": {
            "package_version": __version__,
            "setup_version": setup_version or None,
        },
    }


def _print_doctor(report: dict[str, object]) -> None:
    icon = {"pass": "✅", "info": "ℹ️", "warn": "⚠️ ", "fail": "❌"}
    print(f"obsidian-wiki doctor: {report['status']}")
    for check in report["checks"]:
        name = check["name"]
        status = check["status"]
        detail = check["detail"]
        hint = check["hint"]
        print(f"{icon.get(status, '•')} {name}: {detail}")
        if hint:
            print(f"   hint: {hint}")


# ── Commands ─────────────────────────────────────────────────────────────────
def _maybe_configure_sync(vault_path: Path, remote_arg: str | None) -> bool:
    """Offer (or apply) GitHub sync setup for the vault.

    Non-interactive (`--remote` passed, or no TTY and no remote given): only
    acts when a remote was explicitly supplied. Interactive: prompts, mirroring
    setup.sh's flow, so pip/uv installs get the same offer shell/curl installs
    always had (see #153).
    """
    from obsidian_wiki.sync import configure_sync, get_remote

    if get_remote(vault_path):
        return True  # already configured — nothing to do

    remote = remote_arg
    if not remote:
        if not sys.stdin.isatty():
            return False
        print()
        try:
            answer = input("  Set up GitHub sync for your vault? [y/N]: ").strip()
        except EOFError:
            answer = ""
        if answer.lower() != "y":
            return False
        try:
            remote = input("  GitHub repo URL (e.g. https://github.com/you/my-wiki.git): ").strip()
        except EOFError:
            remote = ""
        if not remote:
            return False

    try:
        messages = configure_sync(vault_path, remote)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"⚠️  GitHub sync setup skipped: {exc}", file=sys.stderr)
        return False
    for m in messages:
        print(f"✅  {m}")
    print("✅  Run `obsidian-wiki sync` any time to commit and push vault changes.")
    return True


def _maybe_set_timezone(vault_dir: Path, timezone_arg: str | None, vault_created: bool) -> str:
    """Record the wiki's timezone in index.md: from --timezone, else by asking
    once for a brand-new vault on a terminal. Returns the zone in effect."""
    from obsidian_wiki import clock

    name = (timezone_arg or "").strip()
    if not name and vault_created and sys.stdin.isatty():
        print()
        try:
            name = input("  Timezone for the wiki's timestamps (IANA name like America/Detroit; Enter for UTC): ").strip()
        except EOFError:
            name = ""
    if name:
        clock.set_timezone(vault_dir, name)
        print(f"✅  Timezone: {name} (timezone: in index.md; `obsidian-wiki memory now` prints stamps in it)")
        return name
    current = clock.timezone_name(vault_dir)
    if current:
        print(f"✅  Timezone: {current} (index.md)")
    else:
        print("    Timezone: UTC — add `timezone: <IANA name>` to index.md's frontmatter, or re-run with --timezone")
    return current


def _rules_off_reason(args: argparse.Namespace) -> str:
    """Why setup leaves the agents' instruction files alone; empty when it adds the rules."""
    for flag in ("vault_only", "project_only", "no_rules"):
        if getattr(args, flag, False):
            return "--" + flag.replace("_", "-")
    setting = os.environ.get("OBSIDIAN_AGENT_RULES") or _read_config_value("OBSIDIAN_AGENT_RULES")
    return f"OBSIDIAN_AGENT_RULES={setting}" if setting.strip().lower() in {"off", "false", "0", "no"} else ""


def _rules_lines(entries: list[dict[str, str]]) -> list[str]:
    notes = {
        "current": "already there",
        "hosted": "left alone: it has the hosted wiki's saving rule",
        "damaged": "left alone: our end marker is missing, delete the old block by hand",
    }
    return [f"   {e['agent']}: {notes.get(e['status'], e['status'])} ({e['path']})" for e in entries]


def cmd_rules(args: argparse.Namespace) -> int:
    """Add, remove or print the standing rules in the agents' global instruction files."""
    from obsidian_wiki import agent_rules

    if args.rules_action == "show":
        print(agent_rules.RULES, end="")
        return 0
    entries = (agent_rules.install if args.rules_action == "install" else agent_rules.remove)(HOME)
    for line in _rules_lines(entries) or ["   nothing to do"]:
        print(line)
    if args.rules_action == "remove":
        print("   To keep `setup` from adding them again, put OBSIDIAN_AGENT_RULES=off in " + str(GLOBAL_CONFIG))
    return 1 if any(e["status"].startswith(("failed", "damaged")) for e in entries) else 0


def cmd_setup(args: argparse.Namespace) -> int:
    vault_only = getattr(args, "vault_only", False)
    if vault_only and (args.project is not None or args.project_only or args.remote):
        print("error: --vault-only cannot be combined with --project, --project-only or --remote", file=sys.stderr)
        return 1
    mode = "copy" if args.copy else "symlink"
    if getattr(args, "timezone", None):
        from obsidian_wiki import clock

        try:
            clock.parse_timezone(args.timezone)
        except clock.TimezoneError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print("\n╔══════════════════════════════════════════════════╗")
    print("║         obsidian-wiki — Agent Setup              ║")
    print("╚══════════════════════════════════════════════════╝\n")

    vault_path = resolve_vault_path(args.vault)
    write_config(vault_path)
    writing_profile = ensure_global_writing_profile()
    if not vault_path:
        print("    → Vault path not set yet. Re-run with `--vault /path/to/vault`")
        print(f"      or edit OBSIDIAN_VAULT_PATH in {GLOBAL_CONFIG}.")
    else:
        vault_dir = Path(vault_path).expanduser()
        vault_created = scaffold_vault(vault_dir, timezone_name=(getattr(args, "timezone", None) or ""))
        if vault_created:
            print(f"✅  Vault created at {vault_dir}")
        else:
            print(f"✅  Vault verified at {vault_dir}")
        _maybe_set_timezone(vault_dir, getattr(args, "timezone", None), vault_created)

    if not args.project_only and not vault_only:
        print()
        install_global_skills(mode)

    if args.project is not None:
        project_dir = Path(args.project or os.getcwd()).expanduser().resolve()
        install_project(project_dir, mode)

    sync_configured = False
    if not vault_only and vault_path and Path(vault_path).expanduser().is_dir():
        sync_configured = _maybe_configure_sync(Path(vault_path).expanduser(), args.remote)

    # Register the session hooks here rather than as a separate step someone
    # has to know about. Without them the vault, the CLI and the MCP tools all
    # work, but no memory is injected at session start — which is the whole
    # point. Opt out with --no-hooks.
    hooks_line = "skipped (--vault-only)" if vault_only else "skipped (--no-hooks)"
    if not args.no_hooks and not vault_only:
        try:
            from obsidian_wiki import hooks as _hooks

            outcome = _hooks.install()
            registered = len(outcome["added"]) + len(outcome["already"])
            hooks_line = f"{registered} registered"
            if outcome["missing"]:
                hooks_line += f", {len(outcome['missing'])} missing — reinstall obsidian-wiki"
            elif not _hooks.reachability()["reachable"]:
                hooks_line += " (not reachable — see `obsidian-wiki hooks status`)"
        except Exception as exc:  # never fail setup over an optional extra
            hooks_line = f"could not register ({exc}) — run `obsidian-wiki hooks install`"

    # The hooks cover Claude Code only, and only remind. The rule in each agent's
    # global instruction file is what makes agents save without being asked.
    rules_off = _rules_off_reason(args)
    if not rules_off:
        from obsidian_wiki import agent_rules

        print("\n Agent rules (keep the wiki up to date without being asked):")
        for line in _rules_lines(agent_rules.install(HOME)):
            print(line)
        print("   Undo: obsidian-wiki rules remove")

    print("\n───────────────────────────────────────────────────")
    print(" Setup complete!\n")
    if vault_only:
        print(" Skills installed: skipped (--vault-only)")
    else:
        print(f" Skills installed: {len(list_skills())}  (mode: {'copy' if _SYMLINK_FALLBACK else mode})")
    if vault_path:
        print(f" Vault:            {vault_path}")
    print(f" Writing profile:  {writing_profile.resolve()}")
    print(f" Session hooks:    {hooks_line}")
    if rules_off:
        print(f" Agent rules:      skipped ({rules_off})")
    if sync_configured:
        print(" GitHub sync:      obsidian-wiki sync")
    print("\n Next steps:")
    print("   1. Open a project in your agent")
    print('   2. Say: "set up my wiki"\n')
    print(" From any project:")
    print("   /wiki-update    → sync knowledge into your vault")
    print("   /wiki-query     → ask questions against your wiki")
    print("   /wiki-context-pack → compile bounded context for another agent")
    print("───────────────────────────────────────────────────\n")
    return 0


def cmd_sync_setup(args: argparse.Namespace) -> int:
    from obsidian_wiki.sync import configure_sync

    vault_str = resolve_vault_path(args.vault)
    if not vault_str:
        print("error: no vault configured — pass --vault or run `obsidian-wiki setup` first", file=sys.stderr)
        return 1
    vault_path = Path(vault_str).expanduser()
    try:
        messages = configure_sync(vault_path, args.remote)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for m in messages:
        print(f"✅  {m}")
    print("✅  Run `obsidian-wiki sync` any time to commit and push vault changes.")
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    from obsidian_wiki.sync import run_undo

    vault_str = resolve_vault_path(args.vault)
    if not vault_str:
        print("error: no vault configured — pass --vault or run `obsidian-wiki setup` first", file=sys.stderr)
        return 1
    code, message = run_undo(Path(vault_str).expanduser(), pending=args.pending)
    print(message)
    return code


def _sync_from_hook(vault: Path, wait: float = 300) -> int:
    """`sync --hook`: what the auto-sync hook runs. Quiet, one run per vault at a
    time, and never a failure: the agent's session must not break over sync."""
    from obsidian_wiki.sync import get_remote, run_sync

    setting = os.environ.get("OBSIDIAN_AUTO_SYNC") or _read_config_value("OBSIDIAN_AUTO_SYNC")
    if setting.strip().lower() in ("0", "false", "off", "no") or get_remote(vault) is None:
        return 0
    log = vault / ".git" / "obsidian-wiki-sync.log"
    try:
        if log.is_file() and log.stat().st_size > 1_000_000:
            log.unlink()  # ponytail: drop the log past 1 MB; rotate if older runs ever matter
        code, message = run_sync(vault, wait=wait)
    except Exception as exc:  # a lock timeout or git crash is logged, never raised into the session
        message = f"wiki-sync: {exc}"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    from obsidian_wiki.sync import run_sync

    if getattr(args, "hook", False):
        if args.vault and args.vault.startswith("@"):
            context = _resolve_schema_command_context(args.vault)
            return _sync_from_hook(context[0], args.wait) if context else 0
        vault_str = resolve_vault_path(args.vault)
        return _sync_from_hook(Path(vault_str).expanduser(), args.wait) if vault_str else 0
    if args.vault and args.vault.startswith("@"):
        context = _resolve_schema_command_context(args.vault)
        if context is None:
            return 1
        code, message = run_sync(context[0], wait=30)
        print(message)
        return code
    vault_str = resolve_vault_path(args.vault)
    if not vault_str:
        print("error: no vault configured — pass --vault or run `obsidian-wiki setup` first", file=sys.stderr)
        return 1
    code, message = run_sync(Path(vault_str).expanduser(), wait=30)
    print(message)
    return code


def _add_decision_flags(parser: argparse.ArgumentParser) -> None:
    """The opt-in decision layer's flags (see docs/decisions.md). Off unless asked."""
    group = parser.add_argument_group("decision layer (optional, off by default)")
    toggle = group.add_mutually_exclusive_group()
    toggle.add_argument("--decide", dest="decide", action="store_const", const=True, default=None,
                        help="hand small judgments to the decision backend (needs TYPESAFE_API_KEY); "
                             "also enabled by OBSIDIAN_WIKI_DECISIONS=typesafe")
    toggle.add_argument("--no-decide", dest="decide", action="store_const", const=False,
                        help="force the decision layer off even when the env enables it")
    group.add_argument("--decide-act", type=float, metavar="P",
                       help="confidence at or above which a decision is acted on (default 0.9)")
    group.add_argument("--decide-confirm", type=float, metavar="P",
                       help="confidence at or above which a decision is flagged to confirm (default 0.5)")
    group.add_argument("--decide-timeout", type=float, metavar="S", help="seconds per backend call (default 5)")
    group.add_argument("--decide-model", metavar="ID", help="model id (default jev-1.14.0)")
    group.add_argument("--no-order-check", dest="order_check", action="store_false", default=True,
                       help="ask each choice once instead of twice with the options reversed")


def _decision_config(args: argparse.Namespace):
    from obsidian_wiki.decisions import DecisionConfig

    cfg = DecisionConfig.from_env(
        enabled=getattr(args, "decide", None),
        act=getattr(args, "decide_act", None),
        confirm=getattr(args, "decide_confirm", None),
        timeout=getattr(args, "decide_timeout", None),
        model=getattr(args, "decide_model", None),
        order_check=getattr(args, "order_check", True),
    )
    for warning in cfg.warnings:
        print(f"warning: decision layer: {warning}", file=sys.stderr)
    return cfg


def cmd_graph_query(args: argparse.Namespace) -> int:
    from obsidian_wiki.graphrag import query
    vault = Path(args.vault).expanduser().resolve()
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1
    try:
        cfg = _decision_config(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        if cfg.enabled:
            from obsidian_wiki.decisions import gated_query

            result = gated_query(
                vault,
                args.question,
                cfg,
                top_n=args.top,
                max_should_read=args.max_read,
                as_of=args.as_of,
                include_historical=args.include_historical,
                path_prefix=args.path_prefix,
            )
        else:
            result = query(
                vault,
                args.question,
                top_n=args.top,
                max_should_read=args.max_read,
                as_of=args.as_of,
                include_historical=args.include_historical,
                path_prefix=args.path_prefix,
            )
    except ValueError as exc:
        print(f"error: --as-of {args.as_of!r} is not a date: {exc}", file=sys.stderr)
        return 1
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def _print_json(result: dict, pretty: bool) -> None:
    # A pipe on Windows uses the ANSI codepage: "é" would come out as a byte that is
    # not valid UTF-8, and other characters as "?" (`errors="replace"`, see
    # `_configure_console_output`). Only a UTF-8 stream gets the text unescaped.
    try:
        utf8 = codecs.lookup(getattr(sys.stdout, "encoding", None) or "utf-8").name == "utf-8"
    except LookupError:
        utf8 = False
    print(json.dumps(result, indent=2 if pretty else None, ensure_ascii=not utf8))


def cmd_decide(args: argparse.Namespace) -> int:
    handler = getattr(args, "decide_func", None)
    if handler is None:
        print("error: use decide status, decide triage or decide contradictions", file=sys.stderr)
        return 2
    try:
        cfg = _decision_config(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return handler(args, cfg)


def cmd_decide_status(args: argparse.Namespace, cfg) -> int:
    from obsidian_wiki.decisions import status

    _print_json(status(cfg), args.pretty)
    return 0


def cmd_decide_triage(args: argparse.Namespace, cfg) -> int:
    from obsidian_wiki.decisions import triage_source

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    source = Path(args.source).expanduser()
    if not source.is_file():
        print(f"error: source not found: {source}", file=sys.stderr)
        return 1
    result = triage_source(vault, source, cfg, top_n=args.top, max_source_chars=args.max_source_chars)
    _print_json(result, args.pretty)
    return 0


def cmd_decide_contradictions(args: argparse.Namespace, cfg) -> int:
    from obsidian_wiki.decisions import contradiction_screen, find_section_pairs

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    found = find_section_pairs(vault, entity=args.entity, max_pairs=args.max_pairs,
                               max_section_chars=args.max_section_chars)
    result = contradiction_screen(found["pairs"], cfg, max_section_chars=args.max_section_chars)
    result["truncated"] = found["truncated"]
    result["entities"] = found["entities"]
    _print_json(result, args.pretty)
    return 0


def cmd_batch_plan(args: argparse.Namespace) -> int:
    from obsidian_wiki.batch import plan_batches
    source_dir = Path(args.source_dir).expanduser().resolve()
    vault = Path(args.vault).expanduser().resolve()
    if not source_dir.is_dir():
        print(f"error: source directory not found: {source_dir}", file=sys.stderr)
        return 1
    result = plan_batches(
        source_dir,
        vault,
        max_batch_mb=args.max_mb,
        max_batch_files=args.max_files,
        skip_unchanged=not args.no_cache,
        include_code=args.include_code,
    )
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def cmd_graph_analyse(args: argparse.Namespace) -> int:
    from obsidian_wiki import graph_analysis as ga
    vault = Path(args.vault).expanduser().resolve()
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1

    if args.links:
        from obsidian_wiki.link_provenance import link_provenance, summarize
        result = summarize(link_provenance(vault), args.links)
    elif args.path or args.around:
        # Query modes: no full analysis, just the graph walk.
        outgoing, _ = ga.parse_vault_graph(vault)
        if args.path:
            src, tgt = args.path
            path = ga.shortest_path(outgoing, src, tgt, directed=args.direction == "out")
            result: dict = {"source": ga._slug(src), "target": ga._slug(tgt), "path": path,
                            "hops": (len(path) - 1) if path else None}
        else:
            hits = ga.neighborhood(outgoing, args.around, depth=args.depth, direction=args.direction)
            result = {"seed": ga._slug(args.around), "depth": args.depth,
                      "direction": args.direction, "pages": hits, "count": len(hits),
                      "note": "pages and count exclude the seed itself"}
    else:
        previous = None
        if args.diff_against:
            previous = ga.load_snapshot(Path(args.diff_against).expanduser())
            if previous is None:
                print(f"warning: no GRAPH_SNAPSHOT found in {args.diff_against}; skipping diff",
                      file=sys.stderr)
        result = ga.analyse_vault(vault, top_n=args.top, previous_snapshot=previous,
                                  include_snapshot=args.snapshot)
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


DEFAULT_CLAUDE_DIR = "~/.claude"
DEFAULT_BRAIN_DIR = "~/.claude/session-brain"


def _brain_dir(args: argparse.Namespace) -> Path:
    return Path(
        args.out or os.environ.get("WIKI_SESSION_BRAIN_DIR") or DEFAULT_BRAIN_DIR
    ).expanduser()


def _skip_list(args: argparse.Namespace) -> list[str]:
    raw = args.skip or os.environ.get("WIKI_SKIP_PROJECTS", "")
    return [s.strip() for s in raw.split(",") if s.strip()]


def cmd_sessions_build(args: argparse.Namespace) -> int:
    from obsidian_wiki.session_graph import build
    claude_dir = Path(args.claude_dir).expanduser()
    bookmarks = Path(args.bookmarks).expanduser() if args.bookmarks else \
        Path("~/.bookmark-agent/bookmarks.json").expanduser()

    def progress(message: str) -> None:
        if args.verbose:
            print(f"… {message}", file=sys.stderr)

    result = build(
        claude_dir,
        _brain_dir(args),
        k=args.k,
        min_sim=args.min_sim,
        mutual=args.mutual,
        half_life_days=args.half_life,
        full=args.full,
        since=args.since,
        skip=_skip_list(args),
        bookmarks_path=bookmarks,
        write_html=not args.no_html,
        progress=progress,
    )
    if args.json:
        print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
        return 0

    stats = result["stats"]
    print(f"{stats['sessions']} sessions ({stats['full']} with transcripts, "
          f"{stats['thin']} history-only) · {stats['edges']} links · "
          f"{stats['clusters']} topics · {stats['unclustered']} unclustered")
    print(f"read {stats['read_this_run']} this run, reused {stats['reused']} cached")
    for cluster in result["clusters"][:15]:
        flag = " [dormant]" if cluster["dormant"] else (" [hot]" if cluster["momentum"] >= 2 else "")
        print(f"  {cluster['size']:4}  {cluster['name'] or cluster['label']}{flag}")
    if result["unnamed"]:
        print(f"{result['unnamed']} unnamed topic(s) — run the session-brain skill to name them")
    print(f"-> {result['out_dir']}")
    return 0


def cmd_sessions_query(args: argparse.Namespace) -> int:
    from obsidian_wiki.session_query import query
    try:
        result = query(
            _brain_dir(args), args.question,
            top_n=args.top, max_load=args.max_load, half_life_days=args.half_life,
            project=args.project, cluster=args.cluster, since=args.since,
            min_score=args.min_score,
        )
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
        return 0
    if not result["candidates"]:
        print("no matching sessions")
        return 0
    for c in result["candidates"]:
        loadable = "" if c["loadable"] else "  (no transcript)"
        print(f"{c['score']:.2f}  {c['end_ts'][:10]}  {c['project'][:18]:18}  "
              f"{(c['title'] or '(untitled)')[:52]:52}{loadable}")
        print(f"      {c['why']}")
    if result["should_load"]:
        print(f"\nload: {result['load_command']}")
    return 0


def cmd_sessions_show(args: argparse.Namespace) -> int:
    from obsidian_wiki.session_query import show
    try:
        result = show(_brain_dir(args), args.session_id, neighbors=args.neighbors)
    except (FileNotFoundError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
    return 0


def cmd_sessions_clusters(args: argparse.Namespace) -> int:
    from obsidian_wiki.session_graph import load_graph
    try:
        _, clusters_doc = load_graph(_brain_dir(args))
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    clusters = clusters_doc.get("clusters", [])
    if args.unnamed:
        clusters = [c for c in clusters if not c.get("name")]
    clusters = clusters[:args.top]
    if args.json:
        payload = {"clusters": clusters}
        print(json.dumps(payload, indent=2) if args.pretty else json.dumps(payload))
        return 0
    for c in clusters:
        flag = " [dormant]" if c.get("dormant") else (" [hot]" if c.get("momentum", 0) >= 2 else "")
        print(f"{c['id']:3}  {c['size']:4}  {c.get('name') or c['label']}{flag}")
        print(f"      terms: {', '.join(t for t, _ in c['top_terms'][:8])}")
    return 0


def cmd_sessions_name(args: argparse.Namespace) -> int:
    from obsidian_wiki.session_graph import set_cluster_names
    raw = sys.stdin.read() if args.from_file == "-" else \
        Path(args.from_file).expanduser().read_text(encoding="utf-8")
    try:
        updates = json.loads(raw)
    except ValueError as exc:
        print(f"error: invalid JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(updates, list):
        print('error: expected a JSON array of {"id": N, "name": "...", "summary": "..."}',
              file=sys.stderr)
        return 1
    try:
        result = set_cluster_names(_brain_dir(args), updates)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


def _source_candidates(vault: Path, raw: str) -> list[Path]:
    """Candidate absolute paths for a source argument, in resolution order.

    Relative arguments resolve against the CWD first (the long-standing
    behavior out-of-vault sources rely on), then against the vault root —
    relative manifest keys are read as vault-relative by
    ``cache.resolve_key``, so a vault-relative argument must resolve the same
    way on the way in. Absolute arguments keep only themselves.
    """
    p = Path(raw).expanduser()
    if p.is_absolute():
        return [p.resolve()]
    candidates = []
    for base in (Path.cwd(), vault):
        resolved = (base / p).resolve()
        if resolved not in candidates:
            candidates.append(resolved)
    return candidates


def _resolve_source_arg(vault: Path, raw: str) -> Path:
    """First *source_candidates* form that exists on disk.

    When no candidate exists, the CWD-relative form is returned so read-only
    callers (cache-check) can classify it as missing; writers must treat a
    missing result as an error rather than hashing a wrong file.
    """
    candidates = _source_candidates(vault, raw)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def _note_source_ambiguity(vault: Path, raw: str, chosen: Path) -> None:
    """Warn when a relative argument exists under both the CWD and the vault.

    The typed string is then byte-for-byte a manifest key, but the vault file
    it names is not the one being hashed. Staying quiet would let the vault
    entry keep a stale hash while a second entry appears under the CWD key.
    """
    candidates = _source_candidates(vault, raw)
    if len(candidates) != 2 or not all(c.exists() for c in candidates):
        return
    cwd_path, vault_path = candidates
    print(f"note: {raw} matched both {cwd_path} and {vault_path}; "
          f"using {chosen}", file=sys.stderr)


def cmd_cache_check(args: argparse.Namespace) -> int:
    from obsidian_wiki.cache import check_sources
    vault = Path(args.vault).expanduser().resolve()
    sources = [_resolve_source_arg(vault, p) for p in args.sources]
    result = check_sources(vault, sources)
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def cmd_transcript(args: argparse.Namespace) -> int:
    """Normalise a meeting or voice-note transcript into condensed markdown or JSON."""
    from obsidian_wiki.transcript import parse_transcript, render_condensed

    if args.file == "-":
        text, name = sys.stdin.read(), ""
    else:
        path = Path(args.file).expanduser()
        if not path.is_file():
            print(f"error: file not found: {args.file}", file=sys.stderr)
            return 1
        text, name = path.read_text(encoding="utf-8", errors="replace"), path.name
    transcript = parse_transcript(text, name=name)
    if not transcript.turns:
        print("error: no transcript text found", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(transcript.as_dict(), indent=2 if args.pretty else None))
    else:
        sys.stdout.write(render_condensed(transcript, fillers=args.keep_fillers))
    return 0


def cmd_ingest_guard(args: argparse.Namespace) -> int:
    from obsidian_wiki.batch import discover_sources
    from obsidian_wiki.ingest_guard import guard_sources
    vault = Path(args.vault).expanduser().resolve()
    sources: list[Path] = []
    for raw in args.sources:
        source = _resolve_source_arg(vault, raw)
        if source.is_dir():
            sources.extend(Path(item["path"]) for item in discover_sources(source, vault=vault))
        else:
            sources.append(source)
    result = guard_sources(vault, sources)
    print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
    # Exit 2 when any source is blocked, so the ingest skill can stop on it.
    return 2 if result["blocked"] else 0


def cmd_projects_check(args: argparse.Namespace) -> int:
    from obsidian_wiki.cache import check_projects
    vault = Path(args.vault).expanduser().resolve()
    result = check_projects(vault)
    print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
    # Exit 2 on a real staleness finding so a scheduled run can branch on it;
    # unavailable/unsynced are absences of evidence, not findings.
    return 2 if (result["behind"] or result["unreachable"]) else 0


def cmd_cache_update(args: argparse.Namespace) -> int:
    from obsidian_wiki.cache import stored_key, update_source
    from obsidian_wiki.provenance import prefer_archive_write_path
    vault = Path(args.vault).expanduser().resolve()
    source = _resolve_source_arg(vault, args.source)
    rel = stored_key(source, vault) or args.source
    preferred = None if args.key else prefer_archive_write_path(vault, rel)
    if not source.exists() and preferred is None:
        tried = " and ".join(str(c) for c in _source_candidates(vault, args.source))
        print(f"error: source {args.source} does not exist (tried {tried})",
              file=sys.stderr)
        return 1
    _note_source_ambiguity(vault, args.source, source)
    pages = args.pages or []
    h = update_source(vault, source, pages_produced=pages, key=args.key)
    stored = args.key or preferred or stored_key(source, vault) or str(source)
    print(json.dumps({
        "path": str(source if source.exists() else vault / (preferred or rel)),
        "key": stored,
        "content_hash": h,
    }))
    return 0


def cmd_cache_hash(args: argparse.Namespace) -> int:
    from obsidian_wiki.cache import hash_file
    path = Path(args.path).expanduser().resolve()
    if not path.exists():
        print(f"error: {path} does not exist", file=sys.stderr)
        return 1
    print(json.dumps({"path": str(path), "sha256": hash_file(path)}))
    return 0


def cmd_ast_extract(args: argparse.Namespace) -> int:
    from pathlib import Path
    from obsidian_wiki.ast_extractor import extract
    path = Path(args.path).expanduser().resolve()
    try:
        result = extract(path)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def cmd_code_understand(args: argparse.Namespace) -> int:
    from obsidian_wiki.code_understanding import ProviderError, code_understand

    project = Path(args.project or os.getcwd())
    backend, bin_path = _resolve_code_understanding_settings(project)
    env = dict(os.environ)
    env["CODE_UNDERSTANDING_BACKEND"] = backend
    env["CODE_UNDERSTANDING_CODEGRAPH_BIN"] = bin_path or ""
    try:
        result = code_understand(
            project,
            # "auto" must pass through as None so the resolved config can win (flag > config > auto).
            backend_flag=None if args.backend == "auto" else args.backend,
            changed=args.changed,
            since=args.since,
            max_symbols=args.max_symbols,
            env=env,
        )
    except ProviderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.pretty:
        print(f"backend: {result['backend']}")
        print(f"project: {result['project']}")
        print(f"focus map: {len(result['focus_map'])} symbol(s)")
        for item in result["focus_map"]:
            lines = item.get("lines") or []
            span = str(lines[0]) if lines else ""
            if len(lines) > 1:
                span += f"-{lines[-1]}"
            print(
                f"  {item.get('rank', '?')}. {item['symbol']} "
                f"({item['kind']}) {item['file']}:{span} [{item.get('evidence', '')}]"
            )
        if result["warnings"]:
            print("warnings:")
            for warning in result["warnings"]:
                print(f"  - {warning}")
        else:
            print("warnings: none")
    else:
        print(json.dumps(result, indent=2))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(vault_override=args.vault, project_dir=args.project)
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        _print_doctor(report)
    statuses = {check["status"] for check in report["checks"]}
    if "fail" in statuses or (args.strict and "warn" in statuses):
        return 1
    return 0


def _print_lint(report: dict[str, object]) -> None:
    print(f"obsidian-wiki lint: {report['status']}")
    stats = report["stats"]
    print(f"pages: {stats['pages']}  links: {stats['link_count']}")
    for name, count in stats["findings"].items():
        print(f"{name}: {count}")


def _schema_csv(config: dict[str, str], key: str) -> list[str]:
    if key not in config:
        return []
    values = [item.strip() for item in config[key].split(",")]
    if any(not item for item in values):
        raise ValueError(f"invalid {key} value: entries must not be empty")
    return values


def _schema_cli_values(values: list[str] | None, flag: str) -> list[str]:
    normalised = [item.strip() for item in values or []]
    if any(not item for item in normalised):
        raise ValueError(f"invalid {flag} value: must not be empty")
    return normalised


def _schema_source_value(
    args: argparse.Namespace,
    config: dict[str, str],
) -> str | None:
    configured_value: str | None = None
    if "OBSIDIAN_SCHEMA_SOURCE" in config:
        configured_value = config["OBSIDIAN_SCHEMA_SOURCE"].strip()
        if not configured_value:
            raise ValueError("invalid OBSIDIAN_SCHEMA_SOURCE value: must not be empty")

    cli_value = getattr(args, "schema_source", None)
    if cli_value is not None:
        value = cli_value.strip()
        if not value:
            raise ValueError("invalid --schema-source value: must not be empty")
        return value
    return configured_value


def _read_config_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def _report_empty_local_vault(env_file: Path | str) -> None:
    # An empty OBSIDIAN_VAULT_PATH= in a project .env deliberately blocks the
    # global vault, but a copied .env.example does the same by accident, so
    # name the file that stopped the walk.
    print(
        f"error: vault not configured; {env_file} sets OBSIDIAN_VAULT_PATH to empty, "
        "which blocks the global config. Set it, delete the line, or pass a path",
        file=sys.stderr,
    )


def _config_for_vault(vault: Path) -> tuple[dict[str, str], str]:
    """The settings of the `.env` above `vault`, or the config, that points at it.

    A vault found from the working directory must not pick up another vault's
    link format or schema, so with no such config it gets the defaults.
    """
    # wiki-switch leaves `config.bak-<date>` backups next to the real ones.
    named = (p for p in sorted(GLOBAL_CONFIG_DIR.glob("config.*")) if not p.name.startswith("config.bak"))
    for path in (*(p / ".env" for p in vault.parents), GLOBAL_CONFIG, *named):
        config = _read_config_file(path)
        configured = config.get("OBSIDIAN_VAULT_PATH", "")
        if configured and Path(configured).expanduser().resolve() == vault:
            return config, str(path)
    # Set outright: callers fall back to the global config when it is missing.
    return {"OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_LINK_FORMAT": "wikilink"}, "current-vault"


def _resolve_schema_command_context(
    vault_arg: str | None,
) -> tuple[Path, dict[str, str], str] | None:
    config: dict[str, str]
    config_source: str
    if vault_arg and vault_arg.startswith("@"):
        name = vault_arg[1:]
        if not name or re.fullmatch(r"[A-Za-z0-9_-]+", name) is None:
            print("error: named vault must use @ followed by letters, digits, _ or -", file=sys.stderr)
            return None
        path = GLOBAL_CONFIG_DIR / f"config.{name}"
        config = _read_config_file(path)
        config_source = str(path)
        resolved = config.get("OBSIDIAN_VAULT_PATH", "")
    elif vault_arg is not None:
        config = {}
        config_source = "explicit-vault"
        resolved = vault_arg
    else:
        current = Path.cwd().resolve()
        config = {}
        config_source = str(GLOBAL_CONFIG)
        while True:
            candidate = current / ".env"
            local = _read_config_file(candidate)
            if "OBSIDIAN_VAULT_PATH" in local:
                config = local
                config_source = str(candidate)
                break
            if is_vault_root(current):
                config, config_source = _config_for_vault(current)
                break
            if current == HOME.resolve() or current.parent == current:
                break
            current = current.parent
        if not config:
            config = _read_config_file(GLOBAL_CONFIG)
        resolved = config.get("OBSIDIAN_VAULT_PATH", "")
    if not resolved:
        if config_source.endswith(".env"):
            _report_empty_local_vault(config_source)
        else:
            print("error: vault not configured; pass a path, @name, or run obsidian-wiki setup", file=sys.stderr)
        return None
    vault = Path(resolved).expanduser().resolve()
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return None
    return vault, config, config_source


def _schema_options(
    args: argparse.Namespace,
    config: dict[str, str],
    config_source: str,
    *,
    default_required_trust_fields: tuple[str, ...] | None = None,
) -> SchemaOptions:
    from obsidian_wiki.lint import (
        ALLOWED_RELATIONSHIP_TYPES,
        TRUST_REQUIRED_FRONTMATTER,
    )
    from obsidian_wiki.trust import (
        ALLOWED_LIFECYCLES,
        TRUST_REQUIRED_FIELD_ALLOWLIST,
    )

    cli_lifecycles = _schema_cli_values(
        getattr(args, "allow_lifecycle", None), "--allow-lifecycle"
    )
    cli_relationships = _schema_cli_values(
        getattr(args, "allow_relationship_type", None), "--allow-relationship-type"
    )
    raw_cli_required = getattr(args, "required_trust_field", None)
    cli_required = (
        _schema_cli_values(raw_cli_required, "--required-trust-field")
        if raw_cli_required is not None
        else None
    )
    configured_lifecycles = _schema_csv(config, "OBSIDIAN_ALLOWED_LIFECYCLES")
    configured_relationships = _schema_csv(config, "OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES")
    configured_required = _schema_csv(config, "OBSIDIAN_REQUIRED_TRUST_FIELDS")
    unknown_required = sorted(
        set(configured_required).union(cli_required or ()) - TRUST_REQUIRED_FIELD_ALLOWLIST
    )
    if unknown_required:
        allowed = ", ".join(sorted(TRUST_REQUIRED_FIELD_ALLOWLIST))
        unknown = ", ".join(unknown_required)
        raise ValueError(
            "invalid OBSIDIAN_REQUIRED_TRUST_FIELDS value(s): "
            f"{unknown}; allowed values: {allowed}"
        )
    required = tuple(
        cli_required
        if cli_required is not None
        else configured_required
        or list(default_required_trust_fields or TRUST_REQUIRED_FRONTMATTER)
    )
    cli_overrides = bool(
        cli_lifecycles
        or cli_relationships
        or cli_required is not None
    )
    configured_overrides = bool(
        configured_lifecycles
        or configured_relationships
        or configured_required
    )
    source = _schema_source_value(args, config)
    if not source:
        if cli_overrides and configured_overrides:
            source = f"cli+config:{config_source}"
        elif cli_overrides:
            source = f"cli:{config_source}"
        elif configured_overrides:
            source = f"config:{config_source}"
        else:
            source = "framework-defaults"
    return {
        "allowed_lifecycles": ALLOWED_LIFECYCLES.union(configured_lifecycles, cli_lifecycles),
        "allowed_relationship_types": ALLOWED_RELATIONSHIP_TYPES.union(
            configured_relationships, cli_relationships
        ),
        "required_trust_fields": required,
        "schema_source": source,
    }


def cmd_staging(args: argparse.Namespace) -> int:
    """List, promote, or discard staged pages.

    Mirrors `/wiki-stage-commit`, which now calls this instead of restating the
    steps. Revision pins are opt-in: pass them for a reviewed decision, omit them
    for an unattended `--all`.
    """
    from obsidian_wiki.staging import (
        StagingConflict,
        StagingError,
        discard,
        REVIEW_MIN_CONFIDENCE,
        list_staged,
        log_decisions,
        promote,
        review_floor,
        risks,
        triage,
    )

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, _ = context

    raw = config.get("WIKI_REVIEW_MIN_CONFIDENCE") or _read_config_value("WIKI_REVIEW_MIN_CONFIDENCE")
    try:
        floor = review_floor(raw)
    except ValueError:
        print(f"error: WIKI_REVIEW_MIN_CONFIDENCE must be a number from 0 to 1, not {raw!r}", file=sys.stderr)
        if args.staging_action == "triage":  # nothing goes live on a guess; reviewing by hand still works
            return 1
        floor = REVIEW_MIN_CONFIDENCE

    if args.staging_action == "list":
        entries = [{**entry.as_dict(), "risks": risks(vault, entry.staged_path, min_confidence=floor)}
                   for entry in list_staged(vault)]
        if args.json:
            print(json.dumps(entries, indent=2) if args.pretty else json.dumps(entries))
        elif not entries:
            print("Nothing staged.")
        else:
            for entry in entries:
                print(f"{entry['kind']:>6}  {entry['live_path']}  ({entry['staged_path']})")
                for risk in entry["risks"]:
                    print(f"        {risk}")
            print(f"\n{len(entries)} staged file(s)")
        return 0

    if not args.path:
        print(f"error: `staging {args.staging_action}` needs a path", file=sys.stderr)
        return 1

    if args.staging_action == "triage":
        try:
            result = triage(vault, args.path, min_confidence=floor)
        except StagingError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        log_decisions(vault, result["promoted"])
        if args.json:
            print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
            return 0
        for item in result["promoted"]:
            print(f"live  {item['live_path']}")
        for item in result["held"]:
            print(f"held  {item['staged_path']}  ({'; '.join(item['why'])})")
        return 0

    if len(args.path) > 1:
        print(f"error: `staging {args.staging_action}` takes one path", file=sys.stderr)
        return 1
    args.path = args.path[0]

    try:
        if args.staging_action == "promote":
            result = promote(
                vault,
                args.path,
                expected_staged_revision=args.expect_staged,
                expected_live_revision=args.expect_live,
                pin_live_absent=args.expect_new,
            )
        else:
            result = discard(vault, args.path)
    except StagingConflict as exc:
        # Distinct exit code: a conflict is "re-read and retry", not "bad input".
        print(f"conflict: {exc}", file=sys.stderr)
        return 9
    except StagingError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    log_decisions(vault, [result])
    if args.json:
        print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
    elif result["action"] == "promote":
        print(f"promoted {result['staged_path']} -> {result['live_path']} ({result['kind']})")
    else:
        print(f"discarded {result['staged_path']} -> {result['raw_path']}")
    return 0


def cmd_raw_expire(args: argparse.Namespace) -> int:
    """Archive (or delete) unpromoted `_raw/` notes whose `expires:` date has passed."""
    from obsidian_wiki import clock
    from obsidian_wiki.raw import sweep

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    today = args.today or clock.today(clock.wiki_timezone(vault))
    results = sweep(vault, today, apply=args.apply, delete=args.delete, raw_dir=args.raw_dir)
    if args.json:
        payload = {"today": today, "applied": args.apply, "expired": [r.as_dict() for r in results]}
        print(json.dumps(payload, indent=2) if args.pretty else json.dumps(payload))
        return 0
    verb = {True: "deleted", False: "archived"}[args.delete] if args.apply else "would " + ("delete" if args.delete else "archive")
    for r in results:
        print(f"{verb}  {r.path}  (expired {r.expires})" + (f" -> {r.dest}" if r.dest else ""))
    print(f"{len(results)} expired note(s)" + ("" if args.apply or not results else " (dry run; pass --apply)"))
    return 0


def cmd_sources(args: argparse.Namespace) -> int:
    """Take a source back out of the wiki, or check an ingested web page for changes."""
    from obsidian_wiki.sources import SourceError, compare_url, list_urls, remove_source, save_url
    from obsidian_wiki.staging import StagingError

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, _ = context
    action = args.sources_action
    try:
        if action == "remove":
            link_format = (config.get("OBSIDIAN_LINK_FORMAT") or _read_config_value("OBSIDIAN_LINK_FORMAT")
                           or "wikilink").strip()
            result = remove_source(vault, args.source, apply=args.apply, link_format=link_format)
        elif action == "urls":
            result = list_urls(vault, older_than=args.older_than)
        else:
            fetched = (sys.stdin.buffer.read() if args.file == "-" else Path(args.file).expanduser().read_bytes())
            text = fetched.decode("utf-8", errors="replace")
            result = (compare_url(vault, args.url, text) if action == "compare"
                      else save_url(vault, args.url, text, args.pages, fetched_with=args.fetched_with))
    except (SourceError, StagingError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
        return 0
    if action == "urls":
        for item in result:
            print(f"{'due' if item['due'] else 'ok':<4} {item['last_seen'] or 'never':<10}  {item['url']}"
                  + ("" if item["snapshot"] else "  (no saved copy)"))
        print(f"{sum(item['due'] for item in result)} of {len(result)} web source(s) due for a check")
        return 0
    if action == "compare":
        print(f"{result['status']}  {result['url']}")
        print("\n".join(result.get("diff", [])))
        if result.get("diff_lines", 0) > len(result.get("diff", [])):
            print(f"... {result['diff_lines'] - len(result['diff'])} more line(s)")
        return 0
    if action == "save":
        print(f"saved {result['snapshot']}")
        return 0
    for item in result["archive"]:
        print(f"archived  {item['page']} -> {item['archived_to']}" if args.apply else f"archive   {item}")
    for item in result["rebuild"]:
        print(f"keep      {item['page']}  ({item['why']}; needs a rebuild without this source)")
    for page in result["missing"]:
        print(f"missing   {page}  (listed, not on disk)")
    for page in result["ignored"]:
        print(f"ignored   {page}  (not a wiki page)")
    if args.apply:
        print(f"Removed {', '.join(result['sources'])} from the manifest. Undo record: {result['record']}")
        print("The source file was not touched. Run `obsidian-wiki lint` to find links to archived pages.")
        if result.get("memory_error"):
            print(f"warning: {result['memory_error']}", file=sys.stderr)
    else:
        print(f"{len(result['archive'])} page(s) to archive, {len(result['rebuild'])} to keep (dry run; pass --apply)")
    return 0


def cmd_lint(args: argparse.Namespace) -> int:
    from obsidian_wiki.lint import lint_vault

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, config_source = context

    strict_trust = args.strict_trust or config.get("OBSIDIAN_TRUST_STRICT", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        schema = _schema_options(args, config, config_source)
        report = lint_vault(
            vault,
            require_trust_ledger=True,
            strict_trust=strict_trust,
            **schema,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        _print_lint(report)
    findings = report["findings"]
    strict_relevant = any(
        items
        for name, items in findings.items()
        if name != "snapshot_mismatch" and items
    )
    if report["status"] == "fail" or (args.strict and strict_relevant):
        return 1
    return 0


def _is_archived_rel(rel: str) -> bool:
    parts = Path(rel).parts
    return len(parts) >= 3 and parts[0] == "_raw" and parts[1] == "_archived"


def cmd_snapshots(args: argparse.Namespace) -> int:
    handler = getattr(args, "snapshots_func", None)
    if handler is None:
        print("error: use snapshots set or snapshots apply", file=sys.stderr)
        return 2
    return handler(args)


def _page_under_vault(vault: Path, rel: str) -> Path | None:
    candidate = Path(rel)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    page = vault / rel
    try:
        page.resolve().relative_to(vault.resolve())
    except ValueError:
        return None
    return page


def cmd_snapshots_set(args: argparse.Namespace) -> int:
    from obsidian_wiki.provenance import prefer_archive_write_path
    from obsidian_wiki.snapshots import read_snapshots, rewrite_page_snapshots, union_snapshot_paths

    context = _resolve_schema_command_context(getattr(args, "vault", None))
    if context is None:
        return 1
    vault, _, _ = context
    page = _page_under_vault(vault, args.page)
    if page is None or not page.is_file():
        print(f"error: page not found: {args.page}", file=sys.stderr)
        return 1
    resolved: list[str] = []
    for raw in args.archive:
        preferred = prefer_archive_write_path(vault, raw)
        if preferred is None or not _is_archived_rel(preferred):
            print(f"error: archive not found: {raw}", file=sys.stderr)
            return 1
        resolved.append(preferred)
    existing = read_snapshots(page)
    rewrite_page_snapshots(page, union_snapshot_paths(existing, resolved))
    return 0


def cmd_snapshots_apply(args: argparse.Namespace) -> int:
    from obsidian_wiki.snapshots import format_snapshots_block, rewrite_page_snapshots

    context = _resolve_schema_command_context(getattr(args, "vault", None))
    if context is None:
        return 1
    vault, _, _ = context
    raw = sys.stdin.read() if args.from_json == "-" else Path(args.from_json).read_text(encoding="utf-8")
    try:
        report = json.loads(raw)
        findings = report["findings"]
        rows = findings["snapshot_mismatch"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        print(f"error: unusable lint JSON: {exc}", file=sys.stderr)
        return 1
    planned: list[tuple[Path, list[str]]] = []
    for row in rows:
        if not isinstance(row, dict):
            print("error: malformed snapshot_mismatch row", file=sys.stderr)
            return 1
        rel = row.get("page")
        expected = row.get("expected") or []
        if not rel or not expected:
            continue
        page = _page_under_vault(vault, rel)
        if page is None or not page.is_file():
            print(f"error: page not found: {rel}", file=sys.stderr)
            return 1
        planned.append((page, list(expected)))
    for page, expected in planned:
        print(page.relative_to(vault).as_posix())
        for line in format_snapshots_block(expected).splitlines()[1:]:
            print(line)
    if not args.apply:
        return 0
    written: list[str] = []
    for page, expected in planned:
        try:
            rewrite_page_snapshots(page, expected)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            if written:
                print("wrote: " + ", ".join(written), file=sys.stderr)
            return 1
        written.append(page.relative_to(vault).as_posix())
    return 0


def _resolve_command_vault(vault_arg: str | None) -> Path | None:
    if vault_arg is None:
        context = _resolve_schema_command_context(None)
        return context[0] if context else None
    if not vault_arg:
        print("error: vault not configured; pass a path or run obsidian-wiki setup", file=sys.stderr)
        return None
    vault = Path(vault_arg).expanduser().resolve()
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return None
    return vault


_CODE_UNDERSTANDING_KEYS = ("CODE_UNDERSTANDING_BACKEND", "CODE_UNDERSTANDING_CODEGRAPH_BIN")


def _resolve_code_understanding_settings(project: Path) -> tuple[str, str | None]:
    """Resolve (backend, bin_path) for code-understanding.

    Backend precedence: os.environ (empty = unset) > nearest walk-up project
    .env (project dir to HOME, stopping at the first .env setting a
    CODE_UNDERSTANDING key) > global config > "auto".

    The codegraph binary is an executable, so it is only taken from places the
    user controls: os.environ or the global config. A project ``.env`` is part
    of the analysed repository and may have been written by someone else, so
    its CODE_UNDERSTANDING_CODEGRAPH_BIN is ignored (GHSA-334c-x34r-49fv).
    A relative bin path is anchored to the caller's working directory, never to
    the analysed project.
    """
    backend = os.environ.get("CODE_UNDERSTANDING_BACKEND") or ""
    bin_path = os.environ.get("CODE_UNDERSTANDING_CODEGRAPH_BIN") or ""
    if not backend or not bin_path:
        global_config = _read_config()
        if not backend:
            current = Path(project).resolve()
            home = HOME.resolve()
            local: dict[str, str] = {}
            while True:
                candidate = _read_config_file(current / ".env")
                if any(key in candidate for key in _CODE_UNDERSTANDING_KEYS):
                    local = candidate
                    break
                if current == home or current.parent == current:
                    break
                current = current.parent
            backend = (
                local.get("CODE_UNDERSTANDING_BACKEND")
                or global_config.get("CODE_UNDERSTANDING_BACKEND")
                or "auto"
            )
        if not bin_path:
            bin_path = global_config.get("CODE_UNDERSTANDING_CODEGRAPH_BIN") or ""
    if bin_path:
        candidate_bin = Path(bin_path).expanduser()
        # A bare command name is looked up on PATH by subprocess; anything with a
        # directory part is pinned to an absolute path so it can't be resolved
        # against the analysed project's directory (the subprocess cwd).
        if not candidate_bin.is_absolute() and (os.sep in bin_path or (os.altsep and os.altsep in bin_path)):
            candidate_bin = Path(os.getcwd()) / candidate_bin
        if candidate_bin.is_absolute():
            bin_path = str(candidate_bin)
    return backend, bin_path or None


def cmd_trust_record(args: argparse.Namespace) -> int:
    from obsidian_wiki.trust import (
        TRUST_LEDGER_RELATIVE_PATH,
        build_trust_ledger,
        check_trust_ledger,
        update_trust_ledger,
        write_trust_ledger,
    )

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, config_source = context
    try:
        schema = _schema_options(
            args,
            config,
            config_source,
            default_required_trust_fields=("base_confidence", "lifecycle", "updated"),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    path = vault / TRUST_LEDGER_RELATIVE_PATH
    try:
        if args.all:
            removed_not_applicable: list[str] = []
            removed_ignored = 0
            if path.is_file():
                previous = check_trust_ledger(
                    vault,
                    path,
                    allowed_lifecycles=schema["allowed_lifecycles"],
                    required_trust_keys=schema["required_trust_fields"],
                    schema_source=schema["schema_source"],
                )
                removed_not_applicable = sorted(
                    item["page"]
                    for item in previous["stale"]
                    if item.get("reason")
                    == "confidence_not_applicable_but_ledger_entry_exists"
                )
                removed_ignored = previous["ignored_entries"]
            ledger = build_trust_ledger(
                vault,
                reviewed_at=args.reviewed_at,
                allowed_lifecycles=schema["allowed_lifecycles"],
                required_trust_keys=schema["required_trust_fields"],
            )
            ledger["removed_not_applicable"] = removed_not_applicable
            ledger["removed_ignored"] = removed_ignored
            recorded_pages = len(ledger["pages"])
        else:
            ledger = update_trust_ledger(
                vault,
                path,
                reviewed_at=args.reviewed_at,
                page_paths=args.page,
                allowed_lifecycles=schema["allowed_lifecycles"],
                required_trust_keys=schema["required_trust_fields"],
            )
            requested = {
                Path(raw).as_posix().removeprefix("./") for raw in args.page
            }
            recorded_pages = len(requested.intersection(ledger["pages"]))
        write_trust_ledger(path, ledger, vault=vault)
    except (RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    result = {
        "status": "recorded",
        "ledger_path": str(path),
        "recorded_pages": recorded_pages,
        "not_applicable_pages": list(ledger.get("not_applicable", [])),
        "removed_not_applicable": list(ledger.get("removed_not_applicable", [])),
        "removed_ignored": ledger["removed_ignored"],
        "reviewed_at": args.reviewed_at,
        "method": ledger["method"],
        "schema": {
            "source": schema["schema_source"],
            "allowed_lifecycles": sorted(schema["allowed_lifecycles"]),
            "required_trust_fields": list(schema["required_trust_fields"]),
        },
    }
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
    else:
        print(f"recorded {result['recorded_pages']} reviewed page(s) in {path}")
        print(
            "not applicable (excluded from trust review): "
            f"{len(result['not_applicable_pages'])} page(s)"
        )
        for page in result["not_applicable_pages"]:
            print(f"  - {page}")
        print(
            "obsolete ledger entries removed: "
            f"{len(result['removed_not_applicable'])} page(s)"
        )
        for page in result["removed_not_applicable"]:
            print(f"  - {page}")
        if result["removed_not_applicable"]:
            removed = ", ".join(result["removed_not_applicable"])
            print(
                "warning: removed obsolete trust ledger entries because "
                f"base_confidence is not applicable: {removed}",
                file=sys.stderr,
            )
        if result["removed_ignored"]:
            print(f"ignored ledger entries removed: {result['removed_ignored']}")
    return 0


def cmd_trust_check(args: argparse.Namespace) -> int:
    from obsidian_wiki.trust import check_trust_ledger

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, config_source = context
    try:
        schema = _schema_options(
            args,
            config,
            config_source,
            default_required_trust_fields=("base_confidence", "lifecycle", "updated"),
        )
        report = check_trust_ledger(
            vault,
            allowed_lifecycles=schema["allowed_lifecycles"],
            required_trust_keys=schema["required_trust_fields"],
            schema_source=schema["schema_source"],
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2 if args.pretty else None))
    else:
        print(f"obsidian-wiki trust-check: {report['status']}")
        for name, count in report["counts"].items():
            print(f"{name}: {count}")
    if report["status"] == "fail" or (args.strict and report["status"] == "warn"):
        return 1
    return 0


def _print_query(result: dict[str, object]) -> None:
    print(f"answer_type: {result['answer_type']}")
    temporal = result.get("temporal") or {}
    if temporal.get("as_of"):
        print(f"as_of: {temporal['as_of']}")
    if temporal.get("excluded_historical"):
        print(
            f"excluded {temporal['excluded_historical']} historical page(s) "
            "— --include-historical or --as-of DATE to see them"
        )
    scope = result.get("scope") or {}
    if scope.get("path_prefix"):
        print(f"scope: {scope['path_prefix']}/ ({scope['searched']} of {scope['indexed']} pages)")
    candidates = result.get("candidates", [])
    if candidates:
        print("candidates:")
        for item in candidates:
            print(f"- {item['title']} ({item['page']}) score={item['score']}")
            if item.get("valid_until"):
                note = f"  valid until {item['valid_until']}"
                if item.get("superseded_by"):
                    note += f", superseded by {item['superseded_by']}"
                print(note)
    path = result.get("path") or []
    if path:
        print("path:")
        print(" -> ".join(path))
    should_read = result.get("should_read") or []
    if should_read:
        print("should_read:")
        for page in should_read:
            print(f"- {page}")


def cmd_query(args: argparse.Namespace) -> int:
    from obsidian_wiki.graphrag import query

    vault = _resolve_command_vault(args.vault or None)
    if vault is None:
        return 1

    try:
        result = query(
            vault,
            args.question,
            top_n=args.top,
            max_should_read=args.max_read,
            as_of=args.as_of,
            include_historical=args.include_historical,
            path_prefix=args.path_prefix,
        )
    except ValueError as exc:
        print(f"error: --as-of {args.as_of!r} is not a date: {exc}", file=sys.stderr)
        return 1
    if args.json:
        if args.pretty:
            print(json.dumps(result, indent=2))
        else:
            print(json.dumps(result))
    else:
        _print_query(result)
    return 0


def cmd_playbooks(args: argparse.Namespace) -> int:
    """Rank playbooks by the evidence written since --since. Read-only."""
    from obsidian_wiki.context_pack import ContextError
    from obsidian_wiki.playbooks import parse_since, playbook_evidence, today_in

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault = context[0]
    try:
        since = parse_since(args.since, today=today_in(vault))
        result = playbook_evidence(vault, since=since, limit=args.limit, playbook=args.playbook or "")
    except (ValueError, ContextError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
        return 0
    print(f"since {result['since']}: {result['recent_pages']} page(s) changed, "
          f"{result['playbooks_total']} playbook(s) in the vault")
    if not result["playbooks"]:
        print("no playbook has new evidence in this window")
    for book in result["playbooks"]:
        flag = "  (playbook itself updated)" if book["updated_in_window"] else ""
        print(f"\n{book['playbook']}  score {book['score']}{flag}")
        for item in book["evidence"]:
            print(f"  + {item['path']}  [{'; '.join(item['reasons'])}]")
        more = book["evidence_total"] - len(book["evidence"])
        if more > 0:
            print(f"  ... {more} more")
        for line in book["log"]:
            print(f"  log: {line.lstrip('- ')}")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from obsidian_wiki.evaluate import (
        GoldError,
        default_goldset_path,
        load_goldset,
        render_text,
        run_eval,
    )

    vault = _resolve_command_vault(args.vault or None)
    if vault is None:
        return 1

    gold = Path(args.gold).expanduser() if args.gold else default_goldset_path(vault)
    if not gold.is_file():
        print(
            f"error: no gold set at {gold}\n"
            "       write one (JSONL: {\"q\": ..., \"expect\": [...]}) or pass --gold",
            file=sys.stderr,
        )
        return 1

    try:
        cases = load_goldset(gold)
        report = run_eval(
            vault,
            cases,
            top_n=args.top,
            max_read=args.max_read,
            thresholds={
                "min_recall": args.min_recall,
                "min_mrr": args.min_mrr,
                "min_intent": args.min_intent,
            },
        )
    except GoldError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    report["gold"] = str(gold)

    if args.json:
        print(json.dumps(report, indent=2 if args.pretty else None))
    else:
        print(render_text(report, verbose=args.verbose), end="")
    return 1 if report["status"] == "fail" else 0


def cmd_eval_answers(args: argparse.Namespace) -> int:
    """Score model answers against _meta/answers.jsonl and rank the runs."""
    from obsidian_wiki import answer_eval as ae

    if args.gold:
        gold = Path(args.gold).expanduser()
    else:
        context = _resolve_schema_command_context(args.vault)
        if context is None:
            return 1
        gold = ae.default_gold_path(context[0])
    if not gold.is_file():
        print(
            f"error: no answer gold set at {gold}\n"
            "       write one (JSONL: {\"q\": ..., \"must_include\": [...], \"cite\": [...]}) or pass --gold",
            file=sys.stderr,
        )
        return 1
    try:
        cases = ae.load_gold(gold)
        if args.questions:
            for question in ae.questions(cases):
                print(json.dumps({"q": question}) if args.json else question)
            return 0
        if not args.answers:
            print("error: pass --answers RUN.jsonl (repeatable), or --questions to list the questions", file=sys.stderr)
            return 1
        runs = []
        for spec in args.answers:
            name, _, raw_path = spec.rpartition("=") if "=" in spec else ("", "", spec)
            path = Path(raw_path).expanduser()
            runs.append(ae.load_answers(path, model=name.strip()))
        report = ae.compare(cases, runs, min_pass=args.min_pass)
    except ae.AnswerEvalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    report["gold"] = str(gold)
    if args.json:
        print(json.dumps(report, indent=2 if args.pretty else None))
    else:
        print(ae.render_text(report, verbose=args.verbose), end="")
    return 1 if report["status"] == "fail" else 0


def _memory_fields(pairs: list) -> dict:
    fields: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ValueError(f"--field expects key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        fields[key.strip()] = value
    return fields


def _verb_and_fields(rest: list, verb_flag: str | None, field_flags: list) -> tuple:
    """Read `VERB key=value ...` positionally, falling back to the flag form.

    `--verb X --field a=1 --field b=2` is precise and unreadable; the six-field
    calls the ingest skills make ran to seven lines. A bare verb and bare
    key=value pairs say the same thing on one line. Both forms still work.
    """
    verb, fields = verb_flag, {}
    for token in rest or []:
        if "=" in token:
            key, value = token.split("=", 1)
            fields[key.strip()] = value
        elif verb is None:
            verb = token
        else:
            raise ValueError(
                f"unexpected argument {token!r} — expected key=value "
                f"(the verb {verb!r} is already set)"
            )
    fields.update(_memory_fields(field_flags))
    return verb, fields


def _memory_takeaways(raw: str | None) -> str | None:
    """`-` reads the takeaway prose from stdin, so a skill can pipe it in."""
    if raw is None:
        return None
    return sys.stdin.read().strip() if raw == "-" else raw


def _timezone_report(plan: dict, *, verbose: bool, applied: bool) -> list:
    """Human form of a timezone migration plan or result."""
    name = plan["timezone"]
    files, count, stamps = plan["files"], plan["file_count"], plan["stamp_count"]
    would = "" if applied else "would "
    lines = []
    if applied:
        key = " (recorded in index.md)" if plan.get("key_set") else ""
        lines.append(f"timezone: {name}{key}")
        if plan.get("backup_dir"):
            lines.append(f"backed up {len(plan['backup'])} file(s) to {plan['backup_dir']}")
    else:
        current = plan.get("key_current", "")
        key = "" if current == name else (" (not yet in index.md; --apply records it)" if not current else f" (index.md says {current}; --apply changes it)")
        lines.append(f"timezone: {name}{key}")
    lines.append(
        f"{count} file(s), {stamps} stamp(s) {would}change; "
        f"{plan['naive_skipped']} naive stamp(s) and {plan['bare_dates']} bare date(s) left alone"
    )
    shown = files if verbose else files[:40]
    for entry in shown:
        lines.append(f"  {entry['path']:<60} {len(entry['stamps'])}")
        samples = entry["stamps"] if verbose else entry["stamps"][:2]
        for change in samples:
            lines.append(f"    {change['line']:>5}: {change['old']}  ->  {change['new']}")
        if not verbose and len(entry["stamps"]) > 2:
            lines.append(f"    … {len(entry['stamps']) - 2} more in this file")
    if len(files) > len(shown):
        lines.append(f"  … {len(files) - len(shown)} more file(s); --verbose lists every file and stamp, --json has them all")
    if applied:
        lines.append(plan["log_line"])
    elif count:
        lines += [
            "",
            "Every file touched is copied to _archives/pre-timezone-migration-<stamp>/ first; --skip GLOB excludes a file.",
            f"Apply with: obsidian-wiki memory timezone{' ' + name if plan.get('key_current') != name else ''} --apply",
        ]
    return lines


def cmd_voice(args: argparse.Namespace) -> int:
    """Show the owner's voice file, or check a draft against its "Never use" list.

    `check` exits 2 when a banned word or phrase appears, so a drafting skill
    can stop and rewrite before the owner sees it.
    """
    from obsidian_wiki import voice as vc

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault = context[0]

    if args.voice_action == "show":
        voice = vc.load_voice(vault)
        if args.json:
            print(json.dumps(voice.as_dict(), indent=2 if args.pretty else None))
            return 0
        if not vc.voice_path(vault).is_file():
            print(f"no voice file at {vc.VOICE_REL}; `obsidian-wiki setup` seeds one")
            return 0
        print(f"never use ({len(voice.banned)}): " + (", ".join(
            b.phrase + (f" -> {b.replacement}" if b.replacement else "") for b in voice.banned
        ) or "-"))
        print(f"posts I love: {len(voice.love)}")
        print(f"posts I hate: {len(voice.hate)}")
        return 0

    if args.target is None:
        print("error: voice check FILE (or - for stdin)", file=sys.stderr)
        return 1
    if args.target == "-":
        text = sys.stdin.read()
    else:
        path = Path(args.target).expanduser()
        if not path.is_file():
            print(f"error: file not found: {args.target}", file=sys.stderr)
            return 1
        text = path.read_text(encoding="utf-8")
    result = vc.check_file(vault, text)
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
    else:
        for finding in result["findings"]:
            hint = f" (try: {finding['replacement']})" if finding.get("replacement") else ""
            print(f"line {finding['line']}:{finding['column']}: {finding['match']!r} is on the never-use list{hint}")
        if not result["banned"]:
            print(f"note: no never-use entries in {vc.VOICE_REL}")
        elif not result["findings"]:
            print("no banned words or phrases")
    return 2 if result["findings"] else 0


def cmd_memory(args: argparse.Namespace) -> int:
    """Maintain the vault memory surface: log, index, hot cache, profile, todos.

    One code path for files that fifteen skills used to each rewrite from prose,
    all of it under a single advisory lock so a parallel writer cannot drop an
    update. `--check` reports drift and exits 2 without writing, for CI.
    """
    from obsidian_wiki import clock
    from obsidian_wiki import memory as mem

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, _source = context
    link_format = (config.get("OBSIDIAN_LINK_FORMAT") or _read_config_value("OBSIDIAN_LINK_FORMAT") or "wikilink").strip()
    rest = list(args.rest or [])

    def emit(payload: dict, lines: list) -> int:
        if args.json:
            print(json.dumps(payload, indent=2 if args.pretty else None))
        else:
            for line in lines:
                print(line)
        return 0

    try:
        action = args.memory_action
        if args.operation_id and action != "sync":
            raise ValueError("--operation-id is supported only by memory sync")
        if args.expect_takeaways_sha256 and action not in ("hot", "sync"):
            raise ValueError("--expect-takeaways-sha256 is supported only by memory hot/sync")

        if action == "status":
            status = mem.memory_status(vault)
            drift = status["index_drift"]
            return emit(status, [
                f"vault:    {status['vault']}",
                f"timezone: {status['timezone']}",
                f"pages:    {status['pages']}",
                f"index:    {'stale' if drift['stale'] else 'current'}"
                + (f" (+{len(drift['added'])} / -{len(drift['removed'])})" if drift["stale"] else ""),
                f"log:      {status['log_entries']} entries",
                ("migrated: yes" if status["migrated"] else
                 "migrated: NO — run `obsidian-wiki memory migrate` before index/hot writes"),
                f"hot:      {status['hot']['words']}/{status['hot']['max_words']} words"
                + ("  OVER BUDGET" if status["hot"]["over_budget"] else "")
                + ("" if status["hot"]["generated"] else "  (hand-written, not yet generated)"),
                f"profile:  {status['profile_facts']} fact(s)",
                f"todos:    {status['todos']['open']} open, {status['todos']['stale']} stale,"
                f" {status['todos']['closed']} closed",
            ])

        if action == "now":
            # The stamp a skill should write into a page: the vault's own zone,
            # so an agent never has to know which .env it resolved.
            tz = clock.wiki_timezone(vault)
            payload = {
                "timestamp": clock.stamp(tz),
                "date": clock.today(tz),
                "timezone": clock.timezone_name(vault) or "UTC",
            }
            return emit(payload, [payload["date"] if args.date else payload["timestamp"]])

        if action == "timezone":
            zone = rest[0] if rest else ""
            skip = list(args.skip or [])
            if args.check or not args.apply:
                plan = mem.timezone_migration_plan(vault, zone, skip=skip)
                lines = _timezone_report(plan, verbose=args.verbose, applied=False)
                emit(plan, lines)
                return 2 if plan["file_count"] else 0
            result = mem.migrate_timezone(vault, zone, skip=skip)
            return emit(result, _timezone_report(result, verbose=args.verbose, applied=True))

        if action == "migrate":
            if args.check or not args.apply:
                preview = mem.migration_status(vault)
                if preview["migrated"]:
                    return emit(preview, ["already migrated — index.md and hot.md are generated"])
                idx, hot = preview["index"], preview["hot"]
                lines = [
                    "This vault predates the memory writer. Migrating would:",
                    "",
                    f"  index.md   {idx['lines_before']} -> {idx['lines_after']} lines,"
                    f" {idx['entries_added']} catalog entries appended",
                ]
                lines += [f"    keep, unchanged, above the generated catalog: {name}"
                          for name in idx["sections_preserved"]]
                lines.append(f"  hot.md     regenerates: {', '.join(hot['sections_regenerated']) or 'nothing'}")
                lines.append(f"    Key Takeaways carried over: {'yes' if hot['takeaways_carried'] else 'no'}")
                if hot["threads_to_seed"]:
                    lines.append(f"    {len(hot['threads_to_seed'])} thread(s) converted to todos:")
                    lines += [f"      - {t[:80]}" for t in hot["threads_to_seed"]]
                lines += ["", "A timestamped backup is written to _archives/ first.",
                          "Apply with: obsidian-wiki memory migrate --apply"]
                emit(preview, lines)
                return 0
            result = mem.migrate(vault, link_format=link_format)
            lines = [f"backed up to {result['backup_dir']}"] if result["backup"] else []
            lines.append(f"index: {result['index']['total']} page(s), +{len(result['index']['added'])}")
            lines.append(f"hot:   {result['hot']['words']} words")
            if result["threads_seeded"]:
                lines.append(f"todos: seeded {len(result['threads_seeded'])} thread(s) from hot.md")
            return emit(result, lines)

        if action == "log":
            verb, fields = _verb_and_fields(rest, args.verb, args.field)
            if not verb:
                print("error: memory log needs a VERB, e.g. `memory log INGEST source=x`", file=sys.stderr)
                return 1
            line = mem.append_log(vault, verb, fields)
            return emit({"line": line}, [line])

        if action == "index":
            result = mem.rebuild_index(vault, link_format=link_format, write=not args.check)
            payload = {
                "total": result.total,
                "added": list(result.added),
                "removed": list(result.removed),
                "changed": result.changed,
                "written": result.changed and not args.check,
            }
            lines = [
                f"{result.total} page(s); "
                + (f"+{len(result.added)} / -{len(result.removed)}" if result.changed else "no drift")
            ]
            lines += [f"  + {path}" for path in result.added]
            lines += [f"  - {path}" for path in result.removed]
            emit(payload, lines)
            return 2 if (args.check and result.changed) else 0

        if action == "hot":
            result = mem.rebuild_hot(
                vault,
                write=not args.check,
                takeaways=_memory_takeaways(args.takeaways),
                expected_takeaways_sha256=args.expect_takeaways_sha256,
                link_format=link_format,
                max_words=args.max_words,
            )
            payload = {
                "words": result.words,
                "max_words": args.max_words or mem.hot_max_words(),
                "trimmed": result.trimmed,
                "activity": result.activity,
                "threads": result.threads,
                "contradictions": result.contradictions,
                "written": not args.check,
            }
            emit(payload, [
                f"hot.md {'would be ' if args.check else ''}rebuilt: {result.words} words"
                + (" (trimmed to fit)" if result.trimmed else ""),
                f"  {result.activity} activity, {result.threads} thread(s),"
                f" {result.contradictions} contradiction(s)",
            ])
            return 0

        if action == "recap":
            print(
                mem.build_recap(
                    vault,
                    max_words=args.max_words or 400,
                    min_confidence=args.min_confidence,
                    project=args.project,
                ),
                end="",
            )
            return 0

        if action == "sync":
            # The post-write call: one lock held across log, index, and hot, so
            # another writer cannot interleave between the three.
            verb, fields = _verb_and_fields(rest, args.verb, args.field)
            index = hot = None
            skipped = ""
            synced = mem.sync_memory(
                vault, verb, fields, takeaways=_memory_takeaways(args.takeaways),
                expected_takeaways_sha256=args.expect_takeaways_sha256,
                link_format=link_format, max_words=args.max_words, operation_id=args.operation_id, check=args.check,
            )
            line, index, hot, skipped = (synced[k] for k in ("line", "index", "hot", "skipped"))
            if skipped:
                print(f"warning: index.md and hot.md not updated — {skipped}", file=sys.stderr)
            payload = {
                "log_line": line,
                "already_applied": synced["already_applied"],
                "skipped": skipped,
                "index": None if index is None else {
                    "total": index.total, "added": list(index.added), "removed": list(index.removed),
                },
                "hot": None if hot is None else {"words": hot.words, "trimmed": hot.trimmed},
            }
            lines = [line] if line else []
            if index is not None and hot is not None:
                lines.append(f"index: {index.total} page(s), +{len(index.added)} / -{len(index.removed)}")
                lines.append(f"hot:   {hot.words} words" + (" (trimmed)" if hot.trimmed else ""))
            elif synced["already_applied"]:
                lines.append("memory operation already applied; no writes")
            else:
                lines.append("index/hot: skipped (run `obsidian-wiki memory migrate`)")
            return emit(payload, lines)

        if action == "profile":
            sub_action = rest[0] if rest else "list"
            if sub_action == "list":
                facts = mem.load_profile(vault)
                return emit(
                    {"facts": [f.__dict__ for f in facts]},
                    [
                        f"{f.key}: {f.value}  ({f.confidence:.2f}, {f.source}, {f.updated}"
                        + (f", until {f.until}{' — expired' if f.is_expired() else ''}" if f.until else "")
                        + ")"
                        for f in facts
                    ]
                    or ["no profile facts recorded"],
                )
            if sub_action == "set":
                if len(rest) < 3:
                    print("error: memory profile set KEY VALUE", file=sys.stderr)
                    return 1
                fact = mem.set_fact(
                    vault, rest[1], " ".join(rest[2:]),
                    confidence=args.confidence, source=args.source, until=args.until or "",
                )
                return emit({"fact": fact.__dict__}, [f"set {fact.key}: {fact.value} ({fact.confidence:.2f})"])
            if sub_action == "forget":
                if len(rest) < 2:
                    print("error: memory profile forget KEY", file=sys.stderr)
                    return 1
                removed = mem.forget_fact(vault, rest[1])
                emit({"removed": removed, "key": rest[1]},
                     [f"forgot {rest[1]}" if removed else f"no such fact: {rest[1]}"])
                return 0 if removed else 1
            print(f"error: memory profile takes list|set|forget, got {sub_action!r}", file=sys.stderr)
            return 1

        if action == "todo":
            sub_action = rest[0] if rest else "list"
            if sub_action == "list":
                todos = mem.load_todos(vault)
                shown = todos if args.all else [t for t in todos if t.status == "open"]
                return emit(
                    {"todos": [dict(t.__dict__, stale=t.is_stale(days=args.stale_days)) for t in shown]},
                    [
                        f"[{t.status:7}] {t.id:4} {t.text}"
                        + (f"  ({t.origin})" if t.origin else "")
                        + ("  STALE" if t.is_stale(days=args.stale_days) else "")
                        for t in shown
                    ] or ["no todos recorded"],
                )
            if sub_action == "add":
                if len(rest) < 2:
                    print("error: memory todo add TEXT", file=sys.stderr)
                    return 1
                todo = mem.add_todo(vault, " ".join(rest[1:]), origin=args.origin or "")
                return emit({"todo": todo.__dict__}, [f"{todo.id}: {todo.text}"])
            if sub_action in ("done", "drop"):
                if len(rest) < 2:
                    print(f"error: memory todo {sub_action} ID", file=sys.stderr)
                    return 1
                status = "done" if sub_action == "done" else "dropped"
                todo = mem.set_todo_status(vault, rest[1], status)
                return emit({"todo": todo.__dict__}, [f"{todo.id} -> {todo.status}"])
            if sub_action == "prune":
                removed = mem.prune_todos(vault)
                return emit({"pruned": removed}, [f"pruned {removed} closed item(s)"])
            print(f"error: memory todo takes list|add|done|drop|prune, got {sub_action!r}", file=sys.stderr)
            return 1

        print(f"error: unknown memory action {action!r}", file=sys.stderr)
        return 1
    except mem.MemoryError_ as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def cmd_facts(args: argparse.Namespace) -> int:
    """Maintain `_meta/facts.md` and check drafts against it.

    `check` exits 2 when a draft has a claim-shaped sentence no approved fact
    backs, so a writing skill (or CI) can stop on it.
    """
    from obsidian_wiki import facts as fx
    from obsidian_wiki.memory import MemoryError_

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault = context[0]

    def emit(payload: dict, lines: list) -> None:
        if args.json:
            print(json.dumps(payload, indent=2 if args.pretty else None))
        else:
            for line in lines:
                print(line)

    try:
        action = args.facts_action
        if action == "list":
            claims = fx.load_facts(vault)
            shown = [c for c in claims if args.all or c.approved]
            emit(
                {"facts": [dict(c.__dict__, stale=c.is_stale(days=args.stale_days)) for c in shown]},
                [
                    f"[{c.status:8}] {c.id:4} {c.text}  ({c.source}, as of {c.as_of or '?'})"
                    + ("  STALE" if c.is_stale(days=args.stale_days) else "")
                    for c in shown
                ] or ["no approved facts recorded"],
            )
            return 0
        if action == "add":
            if not args.args:
                print("error: facts add CLAIM --source WHERE", file=sys.stderr)
                return 1
            claim = fx.add_fact(
                vault, " ".join(args.args), source=args.source or "", as_of=args.as_of or "", note=args.note or ""
            )
            emit({"fact": claim.__dict__}, [f"{claim.id}: {claim.text}"])
            return 0
        if action == "retire":
            if len(args.args) != 1:
                print("error: facts retire ID [--reason WHY]", file=sys.stderr)
                return 1
            claim = fx.retire_fact(vault, args.args[0], reason=args.reason or "")
            emit({"fact": claim.__dict__}, [f"{claim.id} -> retired"])
            return 0
        # check
        if len(args.args) != 1:
            print("error: facts check FILE (or - for stdin)", file=sys.stderr)
            return 1
        target = args.args[0]
        if target == "-":
            text = sys.stdin.read()
        else:
            path = Path(target).expanduser()
            if not path.is_file():
                print(f"error: file not found: {target}", file=sys.stderr)
                return 1
            text = path.read_text(encoding="utf-8")
        result = fx.check_file(vault, text)
        lines = []
        for finding in result["findings"]:
            if finding["status"] == "retired":
                why = f"uses retired fact {finding['fact']} ({finding['fact_text']})"
            else:
                why = "no approved fact backs: " + ", ".join(finding["missing"])
            lines.append(f"line {finding['line']}: {finding['text']}\n    {why}")
        if not result["approved"]:
            lines.append(f"note: no approved facts in {fx.FACTS_REL}; add some with `obsidian-wiki facts add`")
        lines.append(
            f"{result['unsupported']} unsupported, {result['retired']} retired claim(s)"
            if result["findings"] else "every claim-shaped sentence is backed by an approved fact"
        )
        emit(result, lines)
        return 2 if result["findings"] else 0
    except MemoryError_ as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def cmd_mcp(args: argparse.Namespace) -> int:
    """Serve the vault's memory tools over stdio, for agents that launch MCP servers."""
    from obsidian_wiki.client import MemoryError_, resolve_vault

    try:
        vault = resolve_vault(args.vault)
    except MemoryError_ as exc:
        print(f"obsidian-wiki mcp: {exc}", file=sys.stderr)
        return 1
    os.environ["OBSIDIAN_VAULT_PATH"] = str(vault)
    # stdio opens no network listener, so the HTTP server's API key guards nothing here.
    os.environ["WIKI_ALLOW_ANONYMOUS"] = "1"
    try:
        from obsidian_wiki import server
    except ImportError:
        print(f"obsidian-wiki mcp needs the server extra: {_server_extra_hint()}", file=sys.stderr)
        return 1
    server.mcp.run("stdio")
    return 0


def _server_extra_hint() -> str:
    """Install command that targets the interpreter running us, not whatever pip is on PATH."""
    prefix = sys.prefix.replace(os.sep, "/")
    if "/pipx/venvs/" in prefix:
        return "pipx install --force 'obsidian-wiki[server]'"
    if "/uv/tools/" in prefix:
        return "uv tool install --force 'obsidian-wiki[server]'"
    return f"{sys.executable} -m pip install 'obsidian-wiki[server]'"


def cmd_ui(args: argparse.Namespace) -> int:
    """Open the vault viewer in a browser, served on loopback only."""
    from obsidian_wiki.client import MemoryError_, resolve_vault

    try:
        vault = resolve_vault(args.vault)
    except MemoryError_ as exc:
        print(f"obsidian-wiki ui: {exc}", file=sys.stderr)
        return 1
    os.environ["OBSIDIAN_VAULT_PATH"] = str(vault)
    # Loopback is the guard here, so no key is needed unless one is already set.
    if not os.environ.get("WIKI_API_KEY"):
        os.environ["WIKI_ALLOW_ANONYMOUS"] = "1"
    try:
        import uvicorn

        from obsidian_wiki import server
    except ImportError as exc:
        # The extra's mcp dependency only installs on Python >= 3.10, so name what's missing.
        print(f"obsidian-wiki ui needs the server extra on Python >= 3.10 "
              f"(missing {exc.name}): {_server_extra_hint()}", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{args.port}/ui"
    print(f"obsidian-wiki ui: {vault} -> {url}  (Ctrl-C to stop)", file=sys.stderr)
    if not args.no_open:
        import threading
        import webbrowser

        threading.Timer(1.0, webbrowser.open, [url]).start()
    uvicorn.run(server.app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the HTTP + MCP memory server for the resolved vault — the self-hosted mode."""
    from obsidian_wiki.client import MemoryError_, resolve_vault

    try:
        vault = resolve_vault(args.vault)
    except MemoryError_ as exc:
        print(f"obsidian-wiki serve: {exc}", file=sys.stderr)
        return 1
    if not vault.is_dir() and not os.environ.get("WIKI_GIT_REMOTE"):
        print(f"obsidian-wiki serve: vault not found: {vault}", file=sys.stderr)
        return 1
    os.environ["OBSIDIAN_VAULT_PATH"] = str(vault)
    host = args.host or os.environ.get("WIKI_HOST") or "127.0.0.1"
    port = args.port or int(os.environ.get("WIKI_PORT") or os.environ.get("PORT") or 8080)
    # server.py reads WIKI_HOST at import to set MCP's DNS-rebinding guard.
    os.environ["WIKI_HOST"] = host
    if args.sync_interval is not None:
        os.environ["WIKI_GIT_SYNC_INTERVAL"] = str(args.sync_interval)
    try:
        from obsidian_wiki import server
    except ImportError as exc:
        print(f"obsidian-wiki serve needs the server extra on Python >= 3.10 "
              f"(missing {exc.name}): {_server_extra_hint()}", file=sys.stderr)
        return 1
    except RuntimeError as exc:  # no key configured, or a bad key pair
        print(f"obsidian-wiki serve: {exc}", file=sys.stderr)
        return 1
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if server.ANONYMOUS and not loopback:
        print("obsidian-wiki serve: refusing WIKI_ALLOW_ANONYMOUS=1 on a non-loopback "
              f"interface ({host}) — anyone who can reach it could rewrite the vault", file=sys.stderr)
        return 1
    mode = "read-only" if not server.API_KEY and not server.ANONYMOUS else "read-write"
    print(f"obsidian-wiki serve: {vault} -> http://{host}:{port}  "
          f"(MCP at /mcp/, {mode}; Ctrl-C to stop)", file=sys.stderr)
    if not loopback:
        print("obsidian-wiki serve: listening beyond loopback over plain HTTP — "
              "put TLS in front before this leaves your network (docs/deployment.md)", file=sys.stderr)
    server.run(host, port)
    return 0


def cmd_costs(args: argparse.Namespace) -> int:
    """Record what an agent run cost, or report spend and output per job."""
    from obsidian_wiki import costs as cx
    from obsidian_wiki.memory import MemoryError_

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault = context[0]
    try:
        if args.costs_action == "record":
            if not args.job:
                print("error: costs record JOB [key=value ...] [--from-json FILE|-]", file=sys.stderr)
                return 1
            figures: dict = {}
            if args.from_json:
                raw = sys.stdin.read() if args.from_json == "-" else Path(args.from_json).expanduser().read_text(encoding="utf-8")
                figures.update(cx.parse_run_output(raw))
            for key, value in (
                ("cost_usd", args.cost_usd), ("tokens_in", args.tokens_in),
                ("tokens_out", args.tokens_out), ("duration_s", args.duration_s),
            ):
                if value is not None:
                    figures[key] = value
            extra = {}
            for pair in args.fields:
                if "=" not in pair:
                    raise cx.CostError(f"extra fields are key=value, got {pair!r}")
                key, value = pair.split("=", 1)
                extra[key.strip()] = value
            line = cx.record_cost(vault, args.job, figures, extra)
            print(json.dumps({"logged": line}) if args.json else line)
            return 0

        since = cx.parse_window(args.since, today=cx.vault_today(vault))
        report = cx.cost_report(vault, since=since, max_cost_per_output=args.max_cost_per_output)
        if args.json:
            print(json.dumps(report, indent=2 if args.pretty else None))
        else:
            print(cx.render_text(report), end="")
        return 2 if args.fail_on_flagged and report["flagged"] else 0
    except (cx.CostError, MemoryError_, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def cmd_hooks(args: argparse.Namespace) -> int:
    """Register, remove, or inspect session hooks."""
    from obsidian_wiki import hooks as hk

    try:
        if args.agent == "pi":
            if args.only not in (None, "SessionStart"):
                raise ValueError("Pi supports only the SessionStart recap")
            payload = hk.pi_hook(args.hooks_action)
            state = "registered" if payload["registered"] else "not registered"
            if payload["outdated"]:
                state = "outdated, run obsidian-wiki hooks install --agent pi"
            lines = [f"Pi session recap {state} ({payload['extension']})"]
            rc = int(args.hooks_action == "status" and (not payload["registered"] or payload["outdated"]))
        elif args.hooks_action == "install":
            result = hk.install(only=args.only)
            lines = [f"settings: {result['settings']}"]
            lines += [f"  + registered {name}" for name in result["added"]]
            lines += [f"  = already registered {name}" for name in result["already"]]
            lines += [f"  ! not bundled: {name} (reinstall obsidian-wiki)" for name in result["missing"]]
            reach = hk.reachability()
            if not reach["reachable"]:
                lines.append(f"  ! hooks would exit silently: {reach['hint']}")
            payload = {**result, "reachability": reach}
            rc = 1 if result["missing"] else 0
        elif args.hooks_action == "uninstall":
            result = hk.uninstall(only=args.only)
            lines = [f"settings: {result['settings']}"]
            lines += [f"  - removed {name}" for name in result["removed"]] or ["  nothing to remove"]
            payload, rc = result, 0
        else:
            entries = hk.status()
            reach = hk.reachability()
            lines = []
            for entry in entries:
                healthy = entry.registered and entry.bundled and entry.executable
                detail = ("registered" if entry.registered else "NOT registered")
                if not entry.registered and entry.event in hk.OPT_IN:
                    healthy = bool(entry.bundled and entry.executable)
                    detail += " (opt-in)"
                if not entry.bundled:
                    detail += ", script not bundled"
                elif not entry.executable:
                    detail += ", not executable"
                lines.append(f"{'ok ' if healthy else '-- '}{entry.event:16} {entry.script:24} {detail}")
            if reach["reachable"]:
                lines.append("ok  reachable      " + (reach["console_script"] or "python3 -m obsidian_wiki.cli"))
            else:
                lines.append(f"--  NOT reachable  {reach['hint']}")
            payload = {"hooks": [e.__dict__ for e in entries], "reachability": reach}
            required = [e for e in entries if e.event not in hk.OPT_IN]
            rc = 0 if all(e.registered for e in required) and reach["reachable"] else 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, indent=2 if args.pretty else None))
    else:
        for line in lines:
            print(line)
    return rc


def cmd_context_pack(args: argparse.Namespace) -> int:
    from obsidian_wiki.context_pack import ContextError, build_context_pack, render_markdown

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        pack = build_context_pack(
            vault,
            args.topic or "",
            budget=args.budget,
            recent=args.recent,
            public_only=args.public_only,
            metadata_only=args.metadata_only,
        )
    except ContextError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(pack, indent=2 if args.pretty else None))
    else:
        print(render_markdown(pack), end="")
    return 0


def cmd_recall(args: argparse.Namespace) -> int:
    """Print a few notes relevant to a prompt, or nothing; the per-prompt hook's backend."""
    from obsidian_wiki.context_pack import ContextError, recall_brief

    prompt = args.prompt or ""
    if args.hook:
        # Claude Code's UserPromptSubmit payload: {"prompt": "...", ...} on stdin.
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except json.JSONDecodeError:
            return 0
        prompt = str(payload.get("prompt", "")) if isinstance(payload, dict) else ""
    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        brief = recall_brief(vault, prompt, max_notes=args.max_notes, max_chars=args.max_chars)
    except ContextError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if brief:
        print(brief)
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    for name in list_skills():
        print(name)
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    bundled = list_skills()
    print(f"obsidian-wiki {__version__}")
    print(f"skills:    {skills_dir()}")
    boot = bootstrap_dir()
    print(f"bootstrap: {boot if boot else '(not found)'}")
    ext = extension_dir()
    print(f"extension: {ext if ext else '(not bundled)'}")
    print(f"config:    {GLOBAL_CONFIG}{'' if GLOBAL_CONFIG.exists() else ' (not written yet)'}")
    if GLOBAL_CONFIG.exists():
        vp = _read_config_value("OBSIDIAN_VAULT_PATH")
        setup_ver = _read_config_value("OBSIDIAN_WIKI_VERSION")
        print(f"vault:     {vp or '(unset)'}")
        print(f"setup ran: {setup_ver or '(never)'}")
        if vp:
            from obsidian_wiki.sync import get_remote
            remote = get_remote(Path(vp).expanduser())
            print(f"sync:      {remote if remote else '(not configured — run: obsidian-wiki sync-setup <url>)'}")
    print(f"bundled skills: {len(bundled)}")
    print()
    print("Agent skill install status:")
    bundled_set = set(bundled)
    for rel, label, _subset in GLOBAL_AGENT_DIRS:
        agent_dir = HOME / rel
        if not agent_dir.is_dir():
            print(f"  {label}: not installed")
            continue
        installed = {p.name for p in agent_dir.iterdir() if p.is_dir()}
        wiki_installed = installed & bundled_set
        missing = bundled_set - installed
        status = "✅" if not missing else "⚠️ "
        print(f"  {status} {label}: {len(wiki_installed)}/{len(bundled_set)}", end="")
        if missing:
            print(f"  (run: obsidian-wiki setup)", end="")
        print()
    _check_stale()
    return 0


# ── Argument parsing ─────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="obsidian-wiki",
        description="Install the LLM-Wiki agent skills into your AI coding agents.",
    )
    p.add_argument("-V", "--version", action="version", version=f"obsidian-wiki {__version__}")
    sub = p.add_subparsers(dest="command")

    hi = sub.add_parser("install-hermes", help="install skills using the profile-scoped Hermes Skills Hub")
    hi.add_argument("--hermes-home", metavar="PATH", help="existing profile home (default: HERMES_HOME)")
    hi.add_argument("--source", default="Ar9av/obsidian-wiki", help="GitHub owner/repo to track for updates")
    hi.add_argument("--skill", action="append", metavar="NAME", help="install only this skill; repeatable")
    hi.add_argument("--dry-run", action="store_true", help="print target and commands without writes")
    hi.add_argument("--yes", action="store_true", help="skip native confirmation, never security scans")
    from obsidian_wiki.hermes_install import install as install_hermes
    hi.set_defaults(func=lambda args: install_hermes(args, list_skills()))

    sp = sub.add_parser("setup", help="install skills into your agents and write config (default)")
    _add_setup_args(sp)
    sp.set_defaults(func=cmd_setup)

    ssp = sub.add_parser(
        "sync-setup",
        help="configure GitHub sync for your vault (git init, .gitignore, remote)",
    )
    ssp.add_argument("remote", help="GitHub (or any git host) repo URL, e.g. https://github.com/you/my-wiki.git")
    ssp.add_argument("--vault", metavar="PATH", help="absolute path to your Obsidian vault")
    ssp.set_defaults(func=cmd_sync_setup)

    syp = sub.add_parser("sync", help="commit, pull and push vault changes (notes merge; collisions become conflict copies)")
    syp.add_argument("--vault", metavar="PATH", help="vault path or @name (a named vault from config.<name>)")
    syp.add_argument("--hook", action="store_true",
                     help="run from the auto-sync hook: quiet, waits for a running sync, never fails; logs to .git/obsidian-wiki-sync.log")
    syp.add_argument("--wait", type=float, default=300, metavar="SECONDS",
                     help="with --hook: how long to wait for a sync already running on this vault (default 300)")
    syp.set_defaults(func=cmd_sync)

    udp = sub.add_parser("undo", help="revert the vault's last git commit (or --pending changes); never pushes")
    udp.add_argument("--vault", metavar="PATH", help="absolute path to your Obsidian vault")
    udp.add_argument("--pending", action="store_true", help="undo uncommitted changes (checkpointed locally first, so recoverable)")
    udp.set_defaults(func=cmd_undo)

    lp = sub.add_parser("list", help="list bundled skills")
    lp.set_defaults(func=cmd_list)

    ip = sub.add_parser("info", help="show install paths, version, and config")
    ip.set_defaults(func=cmd_info)

    uc = sub.add_parser(
        "update-check",
        help="print one line if a newer obsidian-wiki is on PyPI (checked at most daily)",
    )
    uc.set_defaults(func=cmd_update_check)

    gq = sub.add_parser(
        "graph-query",
        help="answer a question from the vault's wikilink index without reading page bodies",
    )
    gq.add_argument("vault", help="path to the Obsidian vault")
    gq.add_argument("question", help="question to answer")
    gq.add_argument("--top", type=int, default=8, help="number of candidate pages to rank (default: 8)")
    gq.add_argument("--max-read", type=int, default=3, help="max pages to return in should_read (default: 3)")
    gq.add_argument(
        "--as-of",
        metavar="DATE",
        help="retrieve what was true on DATE (YYYY-MM-DD) instead of today",
    )
    gq.add_argument("--path-prefix", default="", metavar="DIR",
                    help="only search pages under this vault folder, e.g. projects/acme")
    gq.add_argument(
        "--include-historical",
        action="store_true",
        help="also rank pages whose valid_until has passed",
    )
    gq.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    _add_decision_flags(gq)
    gq.set_defaults(func=cmd_graph_query)

    dc = sub.add_parser(
        "decide",
        help="optional decision layer: ingest triage and contradiction screening (off by default)",
    )
    dc_sub = dc.add_subparsers(dest="decide_command")
    dc.set_defaults(func=cmd_decide)
    dcs = dc_sub.add_parser("status", help="show the decision layer's config; no network call")
    dcs.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    _add_decision_flags(dcs)
    dcs.set_defaults(decide_func=cmd_decide_status)
    dct = dc_sub.add_parser(
        "triage",
        help="for a source file: which existing pages to update, whether it duplicates one, or a new page",
    )
    dct.add_argument("source", help="the source file to ingest (or a vault page, for dedup)")
    dct.add_argument("--vault", help="vault path (defaults to the configured vault)")
    dct.add_argument("--top", type=int, default=8, help="candidate pages to judge (default: 8)")
    dct.add_argument("--max-source-chars", type=int, default=1500,
                     help="characters of the source sent to the backend (default: 1500)")
    dct.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    _add_decision_flags(dct)
    dct.set_defaults(decide_func=cmd_decide_triage)
    dcc = dc_sub.add_parser(
        "contradictions",
        help="pairs of sections about the same entity, ranked for reading; never decides",
    )
    dcc.add_argument("--vault", help="vault path (defaults to the configured vault)")
    dcc.add_argument("--entity", help="only this entity page (default: every page under entities/)")
    dcc.add_argument("--max-pairs", type=int, default=40, help="cap on section pairs screened (default: 40)")
    dcc.add_argument("--max-section-chars", type=int, default=1200,
                     help="characters per section sent to the backend (default: 1200)")
    dcc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    _add_decision_flags(dcc)
    dcc.set_defaults(decide_func=cmd_decide_contradictions)

    bp = sub.add_parser(
        "batch-plan",
        help="split a source directory into parallel-ingest batches, skipping unchanged files",
    )
    bp.add_argument("vault", help="path to the Obsidian vault")
    bp.add_argument("source_dir", help="directory of source documents to ingest")
    bp.add_argument("--max-mb", type=float, default=2.0, help="max MB per batch (default: 2)")
    bp.add_argument("--max-files", type=int, default=20, help="max files per batch (default: 20)")
    bp.add_argument("--no-cache", action="store_true", help="disable manifest-based skip of unchanged files")
    bp.add_argument("--include-code", action="store_true", help="include code files (default: excluded; use ast-extract instead)")
    bp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    bp.set_defaults(func=cmd_batch_plan)

    ga = sub.add_parser(
        "graph-analyse",
        help="analyse the vault's wikilink graph: god nodes, bridges, communities, "
             "surprising connections, suggested questions; or walk paths/neighbourhoods",
    )
    ga.add_argument("vault", help="path to the Obsidian vault")
    ga.add_argument("--top", type=int, default=20, help="number of top results to return (default: 20)")
    ga.add_argument("--path", nargs=2, metavar=("FROM", "TO"),
                    help="shortest link path between two pages (query mode)")
    ga.add_argument("--around", metavar="PAGE",
                    help="pages within --depth hops of PAGE (query mode; blast radius with --direction in)")
    ga.add_argument("--depth", type=int, default=2, help="hops for --around (default: 2)")
    ga.add_argument("--direction", choices=["both", "in", "out"], default="both",
                    help="link direction for --around / --path (default: both)")
    ga.add_argument("--links", nargs="?", const="all", choices=["all", "extracted", "inferred", "ambiguous"],
                    help="list page links by provenance (from the ^[inferred]/^[ambiguous] markers; query mode)")
    ga.add_argument("--diff-against", metavar="FILE",
                    help="previous _insights.md (GRAPH_SNAPSHOT comment) or snapshot JSON to diff against")
    ga.add_argument("--snapshot", action="store_true",
                    help="include a compact graph snapshot in the output for future --diff-against")
    ga.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ga.set_defaults(func=cmd_graph_analyse)

    sb = sub.add_parser(
        "sessions-build",
        help="build a topic graph over your agent session history (writes a sidecar, not the vault)",
    )
    sb.add_argument("--claude-dir", default=DEFAULT_CLAUDE_DIR,
                    help=f"agent session cache to read (default: {DEFAULT_CLAUDE_DIR})")
    sb.add_argument("--out", default=None,
                    help=f"output directory (default: $WIKI_SESSION_BRAIN_DIR or {DEFAULT_BRAIN_DIR})")
    sb.add_argument("--k", type=int, default=8, help="neighbours per session (default: 8)")
    sb.add_argument("--min-sim", type=float, default=0.08,
                    help="minimum cosine similarity for an edge (default: 0.08)")
    sb.add_argument("--mutual", action="store_true",
                    help="keep only mutual kNN edges — tighter, smaller clusters")
    sb.add_argument("--half-life", type=float, default=90.0,
                    help="recency half-life in days (default: 90)")
    sb.add_argument("--since", help="only read sessions modified on or after this ISO date")
    sb.add_argument("--skip",
                    help="comma-separated substrings of project dirs to skip (or $WIKI_SKIP_PROJECTS). "
                         "Cache dir names begin with '-', which argparse reads as a flag — pass the "
                         "bare name ('game') or use --skip=-w-game")
    sb.add_argument("--full", action="store_true", help="ignore caches and re-read every session")
    sb.add_argument("--no-html", action="store_true", help="skip writing graph.html")
    sb.add_argument("--bookmarks", help="path to bookmarks.json (default: ~/.bookmark-agent/bookmarks.json)")
    sb.add_argument("--json", action="store_true", help="emit JSON instead of a human summary")
    sb.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    sb.add_argument("-v", "--verbose", action="store_true", help="report progress to stderr")
    sb.set_defaults(func=cmd_sessions_build)

    sq = sub.add_parser(
        "sessions-query",
        help="find the sessions most relevant to a topic, ranked by similarity and recency",
    )
    sq.add_argument("question", help="topic or question to search for")
    sq.add_argument("--out", default=None, help="session-brain directory")
    sq.add_argument("--top", type=int, default=10, help="candidates to return (default: 10)")
    sq.add_argument("--max-load", type=int, default=3,
                    help="max sessions to recommend loading (default: 3)")
    sq.add_argument("--half-life", type=float, default=None,
                    help="override the recency half-life used at build time")
    sq.add_argument("--project", help="restrict to one project")
    sq.add_argument("--cluster", type=int, help="restrict to one topic cluster id")
    sq.add_argument("--since", help="only consider sessions ending on or after this ISO date")
    sq.add_argument("--min-score", type=float, default=0.05, help="drop candidates below this score")
    sq.add_argument("--json", action="store_true", help="emit JSON instead of a human summary")
    sq.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    sq.set_defaults(func=cmd_sessions_query)

    ssh = sub.add_parser(
        "sessions-show",
        help="show one session's graph node and its nearest neighbours",
    )
    ssh.add_argument("session_id", help="session id (full or unique prefix)")
    ssh.add_argument("--out", default=None, help="session-brain directory")
    ssh.add_argument("--neighbors", type=int, default=8, help="neighbours to include (default: 8)")
    ssh.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ssh.set_defaults(func=cmd_sessions_show)

    scl = sub.add_parser("sessions-clusters", help="list the discovered topic clusters")
    scl.add_argument("--out", default=None, help="session-brain directory")
    scl.add_argument("--unnamed", action="store_true", help="only clusters that still need a name")
    scl.add_argument("--top", type=int, default=20, help="max clusters to list (default: 20)")
    scl.add_argument("--json", action="store_true", help="emit JSON instead of a human summary")
    scl.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    scl.set_defaults(func=cmd_sessions_clusters)

    snm = sub.add_parser("sessions-name", help="assign names to topic clusters (durable across rebuilds)")
    snm.add_argument("--out", default=None, help="session-brain directory")
    snm.add_argument("--from", dest="from_file", required=True, metavar="FILE",
                     help='JSON array of {"id": N, "name": "...", "summary": "..."}; use - for stdin')
    snm.set_defaults(func=cmd_sessions_name)

    cc = sub.add_parser(
        "cache-check",
        help="check which sources are new/modified/unchanged vs. .manifest.json",
    )
    cc.add_argument("vault", help="path to the Obsidian vault")
    cc.add_argument("sources", nargs="+", help="source file or directory paths to check")
    cc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    cc.set_defaults(func=cmd_cache_check)

    tx = sub.add_parser(
        "transcript",
        help="normalise a meeting/voice-note transcript (VTT, SRT, speaker lines, Otter) for ingest",
        description="Parse a transcript in any common export shape into one record: title, date, "
                    "speakers and turns. Prints condensed markdown (same-speaker turns merged, "
                    "filler words dropped) or JSON. Read-only.",
    )
    tx.add_argument("file", help="transcript file, or - for stdin")
    tx.add_argument("--json", action="store_true", help="emit the parsed record as JSON")
    tx.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tx.add_argument("--keep-fillers", action="store_true", help="keep um/uh/you know in condensed output")
    tx.set_defaults(func=cmd_transcript)

    ig = sub.add_parser(
        "ingest-guard",
        help="before an ingest write: the one page each source should create or update",
    )
    ig.add_argument("vault", help="path to the Obsidian vault")
    ig.add_argument("sources", nargs="+", help="source file or directory paths about to be ingested")
    ig.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ig.set_defaults(func=cmd_ingest_guard)

    pc = sub.add_parser(
        "projects-check",
        help="check how far each project's checkout has moved past last_commit_synced",
    )
    pc.add_argument("vault", help="path to the Obsidian vault")
    pc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pc.set_defaults(func=cmd_projects_check)

    cu = sub.add_parser(
        "cache-update",
        help="record a source's current SHA-256 hash in .manifest.json after ingestion",
    )
    cu.add_argument("vault", help="path to the Obsidian vault")
    cu.add_argument("source", help="source file or directory that was just ingested")
    cu.add_argument("--pages", nargs="*", metavar="PAGE", help="vault-relative paths of pages produced")
    cu.add_argument(
        "--key",
        default=None,
        help="explicit portable key (repo:/url:/agent:) for sources outside the vault and $HOME",
    )
    cu.set_defaults(func=cmd_cache_update)

    ch = sub.add_parser(
        "cache-hash",
        help="compute the SHA-256 hash of a file or directory (no manifest I/O)",
    )
    ch.add_argument("path", help="file or directory to hash")
    ch.set_defaults(func=cmd_cache_hash)

    ap = sub.add_parser(
        "ast-extract",
        help="extract code structure (classes, functions, imports) from a file or directory — no LLM, no API calls",
    )
    ap.add_argument("path", help="file or directory to extract from")
    ap.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ap.set_defaults(func=cmd_ast_extract)

    cdu = sub.add_parser(
        "code-understand",
        help="build a ranked code-understanding focus map for a project — CodeGraph or a Graphify graph when available, builtin AST + rg otherwise",
    )
    cdu.add_argument("--project", default=None, help="project directory (defaults to the current directory)")
    cdu.add_argument(
        "--backend",
        choices=["auto", "builtin", "codegraph", "graphify"],
        default="auto",
        help="code-understanding backend (default: auto)",
    )
    cdu.add_argument(
        "--changed",
        action="append",
        default=None,
        metavar="FILE",
        help="treat FILE as a seed file (repeatable; overrides --since)",
    )
    cdu.add_argument(
        "--since",
        default=None,
        metavar="SHA",
        help="seed files changed since this git ref",
    )
    cdu.add_argument(
        "--max-symbols",
        type=int,
        default=50,
        help="maximum focus-map entries (default: 50)",
    )
    cdu.add_argument("--pretty", action="store_true", help="print a human-readable summary instead of JSON")
    cdu.set_defaults(func=cmd_code_understand)

    st = sub.add_parser(
        "staging",
        help="list, promote, discard, or triage pages waiting in _staging/ (WIKI_STAGED_WRITES)",
    )
    st.add_argument("staging_action", choices=["list", "promote", "discard", "triage"],
                    help="what to do (triage: send the named pages live unless they need a person)")
    st.add_argument("path", nargs="*", help="staged path, as printed by `staging list` (triage takes several)")
    st.add_argument("--vault", dest="vault", help="vault path or @name (defaults via CWD .env, then global config)")
    st.add_argument("--expect-staged", metavar="SHA", help="refuse if the staged file no longer matches this revision")
    st.add_argument("--expect-live", metavar="SHA", help="refuse if the live page no longer matches this revision")
    st.add_argument(
        "--expect-new",
        action="store_true",
        help="refuse if a live page has appeared since review (pairs with kind=new)",
    )
    st.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    st.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    st.set_defaults(func=cmd_staging)

    sc = sub.add_parser("sources", help="take a source back out of the wiki, or check ingested web pages for changes")
    sc_sub = sc.add_subparsers(dest="sources_action", required=True)
    scr = sc_sub.add_parser(
        "remove",
        help="archive the pages only this source supports and drop it from the manifest; dry run unless --apply",
    )
    scr.add_argument("source", help="manifest key, file path, or URL of the ingested source")
    scr.add_argument("--apply", action="store_true", help="make the change (default: only show it)")
    scu = sc_sub.add_parser("urls", help="list ingested web addresses, oldest check first")
    scu.add_argument("--older-than", type=int, default=30, metavar="DAYS", help="days before a page is due again (default 30)")
    scc = sc_sub.add_parser("compare", help="diff a freshly fetched web page against the saved copy; changes no page")
    scv = sc_sub.add_parser("save", help="keep a fetched web page in _raw/_archived/ and record it on its pages")
    for parser_ in (scc, scv):
        parser_.add_argument("url", help="the ingested web address")
        parser_.add_argument("file", help="the fetched text, or - for stdin")
    scv.add_argument("--pages", nargs="+", required=True, metavar="PAGE", help="pages built from it")
    scv.add_argument("--with", dest="fetched_with", default="", metavar="TOOL", help="what fetched it, so the next check uses the same")
    for parser_ in (scr, scu, scc, scv):
        parser_.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
        parser_.add_argument("--json", action="store_true", help="emit machine-readable JSON")
        parser_.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
        parser_.set_defaults(func=cmd_sources)

    rx = sub.add_parser(
        "raw-expire",
        help="archive (or delete) unpromoted _raw/ notes past their `expires:` date; dry run unless --apply",
    )
    rx.add_argument("--vault", dest="vault", help="vault path (defaults via CWD .env, then global config)")
    rx.add_argument("--apply", action="store_true", help="act on expired notes (default: only list them)")
    rx.add_argument("--delete", action="store_true", help="delete instead of moving to _raw/_expired/")
    rx.add_argument("--today", metavar="YYYY-MM-DD", help="override today's date (testing)")
    rx.add_argument("--raw-dir", default="_raw", help="staging directory inside the vault (OBSIDIAN_RAW_DIR)")
    rx.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    rx.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    rx.set_defaults(func=cmd_raw_expire)

    dr = sub.add_parser(
        "doctor",
        help="check config, vault shape, bootstrap assets, installed skills, and code-understanding readiness",
    )
    dr.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH for this health check")
    dr.add_argument("--project", help="also check project-local bootstrap files in this directory")
    dr.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    dr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    dr.add_argument("--strict", action="store_true", help="exit non-zero on warnings as well as failures")
    dr.set_defaults(func=cmd_doctor)

    lt = sub.add_parser(
        "lint",
        help="lint a vault for missing frontmatter, broken links, duplicates, and orphans",
    )
    lt.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    lt.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    lt.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    lt.add_argument("--strict", action="store_true", help="exit non-zero on warnings as well as failures")
    lt.add_argument(
        "--strict-trust",
        action="store_true",
        help=(
            "fail lint on missing trust fields, ledger errors, stale reviews, and "
            "score mismatches (default: legacy mode, these are warnings only). "
            "Also settable per-vault via OBSIDIAN_TRUST_STRICT=1 in the config."
        ),
    )
    lt.add_argument(
        "--allow-lifecycle",
        action="append",
        metavar="VALUE",
        help="extend the framework lifecycle allowlist (repeatable)",
    )
    lt.add_argument(
        "--allow-relationship-type",
        action="append",
        metavar="VALUE",
        help="extend the framework relationship-type allowlist (repeatable)",
    )
    lt.add_argument(
        "--required-trust-field",
        action="append",
        choices=("base_confidence", "lifecycle", "lifecycle_changed", "updated"),
        help="replace default trust-field requiredness (repeatable)",
    )
    lt.add_argument(
        "--schema-source",
        help="authority locator recorded in the lint report (for example, vault/AGENTS.md)",
    )
    lt.set_defaults(func=cmd_lint)

    co = sub.add_parser(
        "costs",
        help="cost per job: record what an agent run spent, report spend vs. output per job",
        description="Record an agent run's spend as a COST line in log.md (from the agent CLI's JSON "
                    "result, or flags), and report spend, tokens, time and pages produced per job.",
        epilog="""examples:
  claude -p --output-format json "/wiki-playbook-review" < /dev/null > run.json
  costs record PLAYBOOK_REVIEW --from-json run.json
  costs record INGEST_MEETING --cost-usd 0.42 --duration-s 95 source=meeting:wispr/abc
  costs report --since 30d
  costs report --since 30d --max-cost-per-output 0.50 --fail-on-flagged""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    co.add_argument("costs_action", choices=["record", "report"], help="what to do")
    co.add_argument("job", nargs="?", help="record: the job's log verb (INGEST, PLAYBOOK_REVIEW, ...)")
    co.add_argument("fields", nargs="*", metavar="KEY=VALUE", help="record: extra fields for the COST line")
    co.add_argument("--from-json", metavar="FILE", help="record: agent CLI JSON result or JSONL events (- for stdin)")
    co.add_argument("--cost-usd", type=float, help="record: dollars spent (overrides --from-json)")
    co.add_argument("--tokens-in", type=float, help="record: input tokens, cache included")
    co.add_argument("--tokens-out", type=float, help="record: output tokens")
    co.add_argument("--duration-s", type=float, help="record: wall-clock seconds")
    co.add_argument("--since", default="30d", help="report: 7d, 4w or YYYY-MM-DD (default: 30d)")
    co.add_argument("--max-cost-per-output", type=float, help="report: flag jobs above this many dollars per page")
    co.add_argument("--fail-on-flagged", action="store_true", help="report: exit 2 when any job is flagged")
    co.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
    co.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    co.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    co.set_defaults(func=cmd_costs)

    sn = sub.add_parser("snapshots", help="write YAML snapshots: (ingest set / lint-json apply)")
    sn_sub = sn.add_subparsers(dest="snapshots_command")
    sn.set_defaults(func=cmd_snapshots)
    sns = sn_sub.add_parser("set", help="union --archive paths into page snapshots:")
    sns.add_argument("page", help="vault-relative wiki page")
    sns.add_argument("--archive", nargs="+", required=True, help="vault-relative archive files")
    sns.add_argument("--vault", default=None, help="vault path or @name (defaults via config)")
    sns.set_defaults(snapshots_func=cmd_snapshots_set)
    sna = sn_sub.add_parser("apply", help="apply snapshot_mismatch from lint JSON (dry-run default)")
    sna.add_argument(
        "--from-json",
        dest="from_json",
        required=True,
        help="lint --json file, or - for stdin",
    )
    sna.add_argument("--apply", action="store_true", help="write pages (default is preview)")
    sna.add_argument("--vault", default=None, help="vault path or @name (defaults via config)")
    sna.set_defaults(snapshots_func=cmd_snapshots_apply)

    tr = sub.add_parser(
        "trust-record",
        help="record explicitly approved manual confidence reviews in the vault trust ledger",
    )
    tr.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    selection = tr.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true", help="record every current trust-schema page")
    selection.add_argument(
        "--page",
        action="append",
        metavar="VAULT_RELATIVE_PATH",
        help="record only this explicitly reviewed page (repeatable)",
    )
    tr.add_argument("--reviewed-at", required=True, help="ISO timestamp for the approved review")
    tr.add_argument(
        "--approved",
        action="store_true",
        required=True,
        help="confirm a human approved every confidence value being recorded",
    )
    tr.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    tr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tr.add_argument(
        "--allow-lifecycle",
        action="append",
        metavar="VALUE",
        help="extend the resolved vault lifecycle allowlist (repeatable)",
    )
    tr.add_argument(
        "--required-trust-field",
        action="append",
        choices=("base_confidence", "lifecycle", "lifecycle_changed", "updated"),
        help="replace resolved vault trust-field requiredness (repeatable)",
    )
    tr.add_argument("--schema-source", help="authority locator recorded in the result")
    tr.set_defaults(func=cmd_trust_record)

    tc = sub.add_parser(
        "trust-check",
        help="validate confidence values and material fingerprints against the manual trust ledger",
    )
    tc.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    tc.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    tc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tc.add_argument("--strict", action="store_true", help="exit non-zero on warnings as well as failures")
    tc.add_argument(
        "--allow-lifecycle",
        action="append",
        metavar="VALUE",
        help="extend the framework lifecycle allowlist (repeatable)",
    )
    tc.add_argument(
        "--required-trust-field",
        action="append",
        choices=("base_confidence", "lifecycle", "lifecycle_changed", "updated"),
        help="replace default trust-field requiredness (repeatable)",
    )
    tc.add_argument(
        "--schema-source",
        help="authority locator recorded in the trust report",
    )
    tc.set_defaults(func=cmd_trust_check)

    qq = sub.add_parser(
        "query",
        help="query the configured vault without passing the raw path each time",
    )
    qq.add_argument("question", help="question to ask against the vault index")
    qq.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH for this query")
    qq.add_argument("--top", type=int, default=8, help="number of candidate pages to rank (default: 8)")
    qq.add_argument("--max-read", type=int, default=3, help="max pages to return in should_read (default: 3)")
    qq.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    qq.add_argument(
        "--as-of",
        metavar="DATE",
        help="retrieve what was true on DATE (YYYY-MM-DD) instead of today",
    )
    qq.add_argument("--path-prefix", default="", metavar="DIR",
                    help="only search pages under this vault folder, e.g. projects/acme")
    qq.add_argument(
        "--include-historical",
        action="store_true",
        help="also rank pages whose valid_until has passed",
    )
    qq.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    qq.set_defaults(func=cmd_query)

    pb = sub.add_parser(
        "playbooks",
        help="which playbooks (skills/ pages) have new evidence since a date, for the weekly review",
        description="Rank playbook pages (anything under a skills/ folder, or tagged playbook) by the "
                    "pages written since --since that link to them, are linked from them, share a "
                    "domain tag, or are named in a log line. Read-only; wiki-playbook-review drafts "
                    "the revisions into _staging/.",
    )
    pb.add_argument("--since", default="7d", help="7d, 2w or YYYY-MM-DD (default: 7d)")
    pb.add_argument("--playbook", help="only this playbook (path, stem or title)")
    pb.add_argument("--limit", type=int, default=10, help="evidence pages listed per playbook (default: 10)")
    pb.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
    pb.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pb.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pb.set_defaults(func=cmd_playbooks)

    ev = sub.add_parser(
        "eval",
        help="score the vault query index against a gold set (recall@k, MRR, intent accuracy)",
    )
    ev.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    ev.add_argument(
        "--gold",
        metavar="FILE",
        help="JSONL gold set (default: <vault>/_meta/eval.jsonl)",
    )
    ev.add_argument("--top", type=int, default=10, help="candidates to rank per case (default: 10)")
    ev.add_argument("--max-read", type=int, default=3, help="should_read cap per case (default: 3)")
    ev.add_argument("--min-recall", type=float, help="fail below this recall@5 (CI gate)")
    ev.add_argument("--min-mrr", type=float, help="fail below this MRR")
    ev.add_argument("--min-intent", type=float, help="fail below this intent accuracy")
    ev.add_argument("--verbose", action="store_true", help="list every missed case")
    ev.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ev.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ev.set_defaults(func=cmd_eval)

    ea = sub.add_parser(
        "eval-answers",
        help="score model answers against a gold set of real questions, and rank the models",
        description="Score one or more answer runs (JSONL: q, answer, model) against _meta/answers.jsonl: "
                    "what each answer must include, must not include, and must cite. Offline; "
                    "run the models yourself and pass each run with --answers.",
        epilog="""examples:
  eval-answers --questions > questions.txt          the questions to put to each model
  eval-answers --answers runs/fable.jsonl --answers runs/sonnet.jsonl
  eval-answers --answers opus=runs/opus.jsonl --min-pass 0.9 --json   CI gate""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ea.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
    ea.add_argument("--gold", help="gold set (default: <vault>/_meta/answers.jsonl)")
    ea.add_argument(
        "--answers", action="append", metavar="[MODEL=]FILE",
        help="an answers run, JSONL rows of {q, answer[, model]}; repeat to compare runs",
    )
    ea.add_argument("--questions", action="store_true", help="print the gold questions and exit")
    ea.add_argument("--min-pass", type=float, help="exit 1 when the best run's pass rate is below this")
    ea.add_argument("--verbose", action="store_true", help="list every failed case and why")
    ea.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ea.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ea.set_defaults(func=cmd_eval_answers)

    hk = sub.add_parser(
        "hooks",
        help="manage Claude Code hooks or the Pi session recap extension",
    )
    hk.add_argument("--agent", choices=["claude", "pi"], default="claude",
                    help="target Claude Code (default) or Pi (session recap only)")
    hk.add_argument("hooks_action", choices=["install", "uninstall", "status"], help="what to do")
    hk.add_argument(
        "--only",
        choices=["SessionStart", "Stop", "UserPromptSubmit", "PreCompact"],
        help="act on one hook only; UserPromptSubmit (per-prompt recall) is opt-in and installs only this way",
    )
    hk.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    hk.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    hk.set_defaults(func=cmd_hooks)

    ru = sub.add_parser("rules", help="the standing rules that make agents keep the wiki up to date on their own")
    ru.add_argument("rules_action", choices=["show", "install", "remove"],
                    help="print them (to paste into an agent without a rules file), or add/remove them in every agent's global instructions")
    ru.set_defaults(func=cmd_rules)

    mc = sub.add_parser("mcp", help="serve the vault's memory tools over stdio (needs the [server] extra)")
    mc.add_argument("--vault", help="vault path (default: resolved from .env or the global config)")
    mc.set_defaults(func=cmd_mcp)

    ui = sub.add_parser("ui", help="browse the vault in a local web viewer (needs the [server] extra)")
    ui.add_argument("--vault", help="vault path (default: resolved from .env or the global config)")
    ui.add_argument("--port", type=int, default=3114, help="port on 127.0.0.1 (default: 3114)")
    ui.add_argument("--no-open", action="store_true", help="don't open a browser tab")
    ui.set_defaults(func=cmd_ui)

    sv = sub.add_parser(
        "serve",
        help="self-host the vault: HTTP API + MCP over the network (needs the [server] extra)",
        description="Run the memory server for the resolved vault: REST under /v1, MCP "
                    "(streamable HTTP) at /mcp/, the viewer at /ui. Needs WIKI_API_KEY "
                    "(or WIKI_READ_KEY alone for a read-only server).",
        epilog="""examples:
  WIKI_API_KEY=$(openssl rand -hex 24) obsidian-wiki serve
  obsidian-wiki serve --host 0.0.0.0 --port 8080        behind your own TLS proxy
  obsidian-wiki serve --sync-interval 300               two-way git sync every 5 minutes""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sv.add_argument("--vault", help="vault path (default: resolved from .env or the global config)")
    sv.add_argument("--host", help="interface to bind (default: $WIKI_HOST or 127.0.0.1)")
    sv.add_argument("--port", type=int, help="port (default: $WIKI_PORT or 8080)")
    sv.add_argument(
        "--sync-interval", type=int, metavar="SECONDS",
        help="commit, pull --rebase and push the vault every SECONDS (default: $WIKI_GIT_SYNC_INTERVAL, off)",
    )
    sv.set_defaults(func=cmd_serve)

    vp = sub.add_parser(
        "voice",
        help="the owner's voice file (_meta/voice.md) and a banned-words check for drafts",
        description="Read _meta/voice.md, or check a draft for words and phrases on its \"Never use\" list.",
        epilog="""examples:
  voice show --json                    banned list and examples, for an agent
  voice check _readouts/post.md        exit 2 when a banned word appears
  cat draft.md | voice check -""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    vp.add_argument("voice_action", choices=["show", "check"], help="what to do")
    vp.add_argument("target", nargs="?", help="check: FILE or - for stdin")
    vp.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
    vp.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    vp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    vp.set_defaults(func=cmd_voice)

    mm = sub.add_parser(
        "memory",
        help="maintain the memory surface: log, index, hot cache, owner profile, todos",
        usage="obsidian-wiki memory <action> [ARGS ...] [options]",
        description="Maintain the vault's memory: index.md, log.md, hot.md, and the _meta/ tables.",
        epilog="""examples:
  memory status                                  is the surface current?
  memory now                                     the timestamp to write into a page
  memory timezone America/Detroit --apply        convert every existing stamp to the zone
  memory sync INGEST source=x.pdf pages=3        log + index + hot, one lock
  memory sync                                    reconcile after writing pages
  memory recap --project myapp                   what a new session should know
  memory profile set stack "Python, FastAPI"     a durable fact about the owner
  memory todo add "Ship the parser"              a thread for the next session
  memory todo done t1                            close it
  memory migrate                                 adopt a vault with curated files
  memory index --check                           CI gate; exit 2 on drift

`sync` and `log` take a VERB then bare key=value pairs. Values with spaces
need quoting: query="how do transformers work".""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mm.add_argument(
        "memory_action",
        choices=["status", "now", "log", "index", "hot", "recap", "sync", "migrate", "timezone", "profile", "todo"],
        help="what to do",
    )
    mm.add_argument(
        "rest",
        nargs="*",
        metavar="ARGS",
        help="sync/log: VERB then key=value pairs. profile: list|set KEY VALUE|forget KEY. "
             "todo: list|add TEXT|done ID|drop ID|prune. timezone: [ZONE]",
    )
    mm.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
    mm.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    mm.add_argument("--pretty", action="store_true", help="pretty-print JSON output")

    mm_write = mm.add_argument_group("sync / hot")
    mm_write.add_argument(
        "--takeaways",
        help="replace Key Takeaways (existing prose requires --expect-takeaways-sha256); `-` reads it from stdin",
    )
    mm_write.add_argument("--expect-takeaways-sha256", help="current hot.takeaways_sha256 from memory status --json")
    mm_write.add_argument("--operation-id", help="sync only: stable retry identity (same request is a no-op)")
    mm_write.add_argument("--max-words", type=int, help="word cap for hot/recap (default: OBSIDIAN_HOT_MAX_WORDS or 500)")
    mm_write.add_argument("--check", action="store_true", help="report drift and exit 2 without writing (CI gate)")

    mm_recap = mm.add_argument_group("recap")
    mm_recap.add_argument("--project", help="scope to one project's threads and activity")
    mm_recap.add_argument("--min-confidence", type=float, default=0.0, help="drop profile facts below this")

    mm_profile = mm.add_argument_group("profile set")
    mm_profile.add_argument("--confidence", type=float, default=0.6, help="how sure you are, 0..1 (default: 0.6)")
    mm_profile.add_argument("--source", default="conversation", help="where the fact came from")
    mm_profile.add_argument("--until", metavar="YYYY-MM-DD", help="time-bound fact: drop it from the recap after this date")

    mm_todo = mm.add_argument_group("todo")
    mm_todo.add_argument("--origin", help="originating page for `todo add`")
    mm_todo.add_argument("--stale-days", type=int, default=30, help="staleness threshold (default: 30)")
    mm_todo.add_argument("--all", action="store_true", help="include closed items in `todo list`")

    mm_now = mm.add_argument_group("now")
    mm_now.add_argument("--date", action="store_true", help="print the bare date (YYYY-MM-DD) instead of the timestamp")

    mm_tz = mm.add_argument_group("timezone")
    mm_tz.add_argument("--skip", action="append", metavar="GLOB", help="leave files matching this vault-relative glob alone; repeatable")
    mm_tz.add_argument("--verbose", action="store_true", help="list every file and every stamp in the preview")

    mm_other = mm.add_argument_group("migrate / compatibility")
    mm_other.add_argument("--apply", action="store_true", help="perform the migration / timezone conversion (default is a preview)")
    mm_other.add_argument("--verb", help="older form of the positional VERB")
    mm_other.add_argument(
        "--field", action="append", metavar="KEY=VALUE",
        help="older form of a positional key=value; repeatable",
    )
    mm.set_defaults(func=cmd_memory)

    fp = sub.add_parser(
        "facts",
        help="the approved claims in _meta/facts.md, and a check that drafts stick to them",
        usage="obsidian-wiki facts {list,add,retire,check} [ARGS ...] [options]",
        description="Maintain _meta/facts.md, the claims agents may make in public writing, "
                    "and check a draft for numbers and absolutes no approved fact backs.",
        epilog="""examples:
  facts add "40 paying customers" --source stripe-dashboard --as-of 2026-11-01
  facts list --stale-days 90                     flag claims older than 90 days
  facts retire f3 --reason 'ARR passed $2M'
  facts check _readouts/launch-post.md           exit 2 on an unbacked claim
  cat draft.md | facts check -""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    fp.add_argument("facts_action", choices=["list", "add", "retire", "check"], help="what to do")
    fp.add_argument("args", nargs="*", metavar="ARGS", help="add: CLAIM. retire: ID. check: FILE or -")
    fp.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
    fp.add_argument("--source", help="add: where the claim can be checked (required)")
    fp.add_argument("--as-of", metavar="YYYY-MM-DD", help="add: the date the claim was true (default: today)")
    fp.add_argument("--note", help="add: free-text note")
    fp.add_argument("--reason", help="retire: why the claim stopped being true")
    fp.add_argument("--all", action="store_true", help="list: include retired claims")
    fp.add_argument(
        "--stale-days", type=int, default=180,
        help="list: flag approved claims whose as-of date is older than this (default: 180)",
    )
    fp.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    fp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    fp.set_defaults(func=cmd_facts)

    cp = sub.add_parser(
        "context-pack",
        aliases=["context"],
        help="compile a token-bounded vault slice for a downstream agent",
    )
    cp.add_argument("topic", nargs="?", help="topic to retrieve; omit only with --recent")
    cp.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    cp.add_argument(
        "--budget",
        type=int,
        default=8_000,
        help="maximum estimated output tokens, 256..100000 (default: 8000)",
    )
    cp.add_argument("--recent", action="store_true", help="select recently updated notes")
    cp.add_argument(
        "--public-only",
        action="store_true",
        help="exclude visibility/internal and visibility/pii notes",
    )
    cp.add_argument(
        "--metadata-only",
        action="store_true",
        help="emit titles, provenance, and summaries without body excerpts",
    )
    cp.add_argument("--json", action="store_true", help="emit structured JSON")
    cp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    cp.set_defaults(func=cmd_context_pack)

    rc = sub.add_parser(
        "recall",
        help="print up to a few vault notes relevant to a prompt, or nothing when none clearly are",
    )
    rc.add_argument("prompt", nargs="?", help="the prompt to match; omit with --hook")
    rc.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    rc.add_argument("--hook", action="store_true", help="read a Claude Code UserPromptSubmit payload from stdin")
    rc.add_argument("--max-notes", type=int, default=4, help="most notes to list (default: 4)")
    rc.add_argument("--max-chars", type=int, default=900, help="character budget for the brief (default: 900)")
    rc.set_defaults(func=cmd_recall)

    return p


def _add_setup_args(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--vault-only", action="store_true",
                    help="initialize vault and shared wiki config only; no agent installs, hooks or sync")
    sp.add_argument("--vault", metavar="PATH", help="absolute path to your Obsidian vault")
    sp.add_argument(
        "--project",
        nargs="?",
        const="",
        default=None,
        metavar="DIR",
        help="also install project-local skills + bootstrap files into DIR "
        "(defaults to the current directory if no DIR given)",
    )
    sp.add_argument(
        "--project-only",
        action="store_true",
        help="skip the global agent install (use with --project)",
    )
    sp.add_argument(
        "--copy",
        action="store_true",
        help="copy skill files instead of symlinking to the installed package",
    )
    sp.add_argument(
        "--no-hooks",
        action="store_true",
        help="skip registering the SessionStart/Stop hooks in ~/.claude/settings.json",
    )
    sp.add_argument(
        "--no-rules",
        action="store_true",
        help="skip adding the keep-the-wiki-up-to-date rules to your agents' global instructions "
        "(~/.claude/CLAUDE.md, ~/.codex/AGENTS.md, …)",
    )
    sp.add_argument(
        "--remote",
        metavar="URL",
        help="GitHub (or any git host) repo URL for vault sync — skips the interactive "
        "prompt and configures it non-interactively (see also: obsidian-wiki sync-setup)",
    )
    sp.add_argument(
        "--timezone",
        metavar="ZONE",
        help="IANA zone for every timestamp the wiki writes, e.g. America/Detroit "
        "(stored as `timezone:` in index.md; default UTC)",
    )


def _configure_console_output() -> None:
    """Keep status output from aborting when a console encoding lacks Unicode."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except (OSError, ValueError):
            continue


def main(argv: list[str] | None = None) -> int:
    _configure_console_output()
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    # No subcommand → default to `setup` (the common case).
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help", "-V", "--version")):
        argv = ["setup", *argv]
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    # Warn about stale installs on every command except `setup` (which fixes it)
    # and `info` (which calls _check_stale itself with richer output).
    # `memory` runs from the SessionStart hook and from every write skill, and
    # `hooks` is what fixes the thing the nag is about; nagging there is noise.
    if getattr(args, "command", None) not in ("setup", "install-hermes", "info", "doctor", "memory", "hooks", "rules", "update-check", None):
        _check_stale()
        line = _update_notice()
        if line:
            print(line, file=sys.stderr)
    try:
        return args.func(args)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
