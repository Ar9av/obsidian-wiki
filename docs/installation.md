# Installation

Five ways in. Pick one — they all end at the same place: your vault path in the global config (`~/.config/obsidian-wiki/config`) and the skills discoverable by your agent.

All full setup entry points — `obsidian-wiki setup`, `setup.sh`, and an agent running the `wiki-setup` skill — also create the global writing profile at `~/.config/obsidian-wiki/WRITING.md` (or the active legacy config directory). Rerunning setup never overwrites an existing profile. Edit `WRITING.md` to define your writing habits for every project that uses wiki skills.

> **Upgrading from an older version?** The config directory used to be `~/.obsidian-wiki`. If you already have it, everything keeps working — that path is still honored and nothing needs to move. See [Where the global config lives](configuration.md#where-the-global-config-lives).

| Path | Best for | Writes global config | Installs into all agents |
|---|---|---|---|
| [pip / uv / pipx](#install-via-pip-uv-or-pipx-recommended) | Most people | ✅ | ✅ |
| [Let your agent do it](#let-your-agent-set-it-up) | No terminal required | ✅ | ✅ |
| [git clone + `setup.sh`](#install-via-git-clone) | Contributors, hackers | ✅ | ✅ |
| [Claude Code plugin](#install-as-a-claude-code-plugin) | Claude Code users who skip Python | ✅ (on first "set up my wiki") | ❌ (Claude Code only) |
| [Skills CLI](#install-via-skills-cli-deprecated) | Deprecated — partial install | ❌ | ❌ (current agent only) |

## Install via pip, uv, or pipx (recommended)

```bash
pip install obsidian-wiki
obsidian-wiki setup --vault /path/to/your/digital/brain
```

`uv` and `pipx` work just as well — use whichever you already have:

```bash
uv tool install obsidian-wiki     # or: uv pip install obsidian-wiki
pipx install obsidian-wiki
```

Upgrades are `uv tool upgrade obsidian-wiki` / `pipx upgrade obsidian-wiki`. The next `obsidian-wiki` command refreshes the skills in every agent that setup already installed into, so new skills appear without re-running setup. If you switch to a different install (say, from pip to pipx) and keep the old one, run `obsidian-wiki setup` once from the new one. The CLI and the SessionStart hook print a one-line notice when a newer release is on PyPI (checked at most once a day; set `OBSIDIAN_WIKI_NO_UPDATE_CHECK=1` to turn it off).

> **Don't use `uvx obsidian-wiki setup`.** `uvx` runs from a throwaway environment, and setup symlinks skills *into the installed package*. When the environment is discarded, every skill link in `~/.claude/skills/`, `~/.codex/skills/`, and the rest points at a path that no longer exists. If you must run it that way, use `uvx obsidian-wiki setup --copy`, which copies the skill files instead.

`obsidian-wiki setup` writes the config to `~/.config/obsidian-wiki/config` and installs every wiki skill into all your AI agents (Claude Code, Cursor, Codex, Gemini, Hermes, Pi, and more). Skills are symlinked to the installed package, so `pip install -U obsidian-wiki` upgrades them everywhere, and the next `obsidian-wiki` command links in any new skills.

Then open a project in your agent and say **"set up my wiki"**.

Useful flags:

```bash
obsidian-wiki setup --project .   # also drop project-local skills + AGENTS.md into the current repo
obsidian-wiki setup --copy        # copy skill files instead of symlinking
```

`OBSIDIAN_VAULT_PATH` is just any directory where you want your digital brain to live — a new empty folder or an existing Obsidian vault. Omit `--vault` to be prompted, or set it later in `~/.config/obsidian-wiki/config`.

Run `obsidian-wiki info` to see the resolved paths and `obsidian-wiki doctor` to health-check the result. See the [CLI reference](cli.md) for everything else the package ships.

## Hermes: profile-scoped installation and native updates

Install the Python CLI using pip, uv tool, or pipx as above, but **do not run the
broad setup command** when you only want one Hermes profile. The CLI is still
needed: skill bundles do not contain repository-level scripts and assets.

```bash
# Existing profile directory; HERMES_HOME also works instead of this flag.
obsidian-wiki install-hermes --hermes-home /absolute/path/to/profile --dry-run
obsidian-wiki install-hermes --hermes-home /absolute/path/to/profile

# Initialize vault + shared wiki configuration without installing other agents.
obsidian-wiki setup --vault-only --vault /absolute/path/to/brain
```

On Windows, quote native absolute paths, for example
`--hermes-home "C:/Users/you/AppData/Local/hermes/profiles/research"`.
`install-hermes` requires an existing absolute profile home; it never guesses a
Windows installation root or scans sibling profiles. It invokes
`hermes skills install https://raw.githubusercontent.com/<owner>/<repo>/HEAD/skills/<name>/SKILL.md --name <name>`
for each bundled skill, retaining native security scans, confirmation, provenance
and update handling. Direct URLs avoid a Hermes resolver collision where a
fully qualified GitHub identifier can select an unrelated same-named official
skill. Hermes re-fetches these URLs for native check/update operations. Referenced
support files follow the native URL adapter; repository-level assets and other
shared references remain available via the Python package's configured
`OBSIDIAN_WIKI_REPO`. Add `--yes` to skip confirmations without bypassing scans.
Use repeatable `--skill wiki-query --skill llm-wiki` to select a subset, or
`--source owner/repo` to track a fork's default branch. Local unpushed skill
changes are **not** installed through this path. No dependencies are auto-installed.

A skill that Hermes blocks, cannot fetch, or that you decline does not stop the
batch: the rest are still attempted, and the command ends with a summary and a
`--skill ...` line to retry the failures (exit code 1 if any failed). Existing
destination names are refused before any installation starts, including copied
or symlinked skills.

Not every skill installs cleanly through Hermes today. Its scanner blocks some
community-source skills (for example a `CAUTION`/`DANGEROUS` verdict on skills
that edit agent config), and its URL adapter refuses a skill whose SKILL.md
mentions a `references/`, `scripts/` or `assets/` path that doesn't exist next
to it. Read the Hermes verdict before deciding whether `--force` is warranted
for a specific skill; `install-hermes` never passes it.

For a manual-copy migration, back up your edits and remove only the intended
old copies before installing. Never use `--force`
just to make a collision disappear.

Use Hermes with the **same profile** for maintenance:

```bash
hermes -p research skills check
hermes -p research skills update
hermes -p research skills update wiki-query
```

Alternatively set `HERMES_HOME` to that same absolute directory. Hermes skips
locally modified hub skills by default; review changes before considering its
`--force` option. Do not rerun broad `obsidian-wiki setup` to update hub skills.
The Python CLI/assets have a separate lifecycle: upgrade using your Python
installer. Skills track the selected repository's default branch, not a pinned
Python release, so use compatible versions of both.

`--vault-only` writes the existing **user-wide** wiki config and writing profile,
not a Hermes-private vault configuration. Review your current vault selection
before changing it. It skips agent skills, Claude hooks and sync configuration;
`--project`, `--project-only` and `--remote` cannot be combined with it. No Hermes
lifecycle hooks or automatic memory integration are installed.

### Developing from a checkout

For unpushed edits, add the checkout's absolute `skills` directory to this
profile's Hermes `skills.external_dirs` using Hermes configuration tooling.
This is Git-managed discovery, **not** Skills Hub update tracking. Writable
external skills can be edited in place by Hermes. Local copies take precedence
and must not shadow the external skills. Keep the Python CLI/assets installed
and initialize the vault with `setup --vault-only` as above.

See [Hermes skill sources and update lifecycle](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills).

## Let your agent set it up

The fastest path — no commands required. Give your agent this repo and say:

```text
https://github.com/Ar9av/obsidian-wiki — set up my wiki
```

The agent reads [`skills/wiki-setup/SKILL.md`](../skills/wiki-setup/SKILL.md) from the repo, asks where you want your vault to live, and initializes the full structure: directories, index, log, Obsidian config, and an optional auto-capture hook. The skill *is* the setup guide.

This works in any agent that can read files (Claude Code, Cursor, Windsurf, Codex, Gemini CLI, Kiro, and more). After setup, every wiki skill is available immediately.

## Install via git clone

```bash
git clone https://github.com/Ar9av/obsidian-wiki.git
cd obsidian-wiki
bash setup.sh
```

`setup.sh` asks for your vault path, writes the config to `~/.config/obsidian-wiki/config`, symlinks skills into all your agents, and installs `wiki-update`, `wiki-query`, and `wiki-context-pack` globally so you can use them from any project.

Open the project in your agent and say **"set up my wiki"**.

For local-only config, copy `.env.example` to `.env` and set `OBSIDIAN_VAULT_PATH` — a `.env` in the working directory (or any parent up to `$HOME`) takes precedence over the global config. See [Configuration](configuration.md).

### What `setup.sh` wires up

1. **Global config** at `~/.config/obsidian-wiki/config` with your vault path and the repo location. This is how skills know where to read and write.
2. **Portable skills** — `wiki-update`, `wiki-query`, and `wiki-context-pack` symlinked into `~/.claude/skills/` so they're available from any project in Claude Code.
3. **Global symlinks** for every agent's discovery path:
   - `~/.gemini/skills/` — Gemini CLI (canonical)
   - `~/.gemini/antigravity/skills/` — Google Antigravity (legacy)
   - `~/.codex/skills/` — Codex
   - `~/.hermes/skills/` — Hermes
   - `~/.openclaw/skills/` — OpenClaw (managed)
   - `~/.copilot/skills/` — GitHub Copilot CLI
   - `~/.trae/skills/` + `~/.trae-cn/skills/` — Trae / Trae CN
   - `~/.kiro/skills/` — Kiro CLI
   - `~/.grok/skills/` — Grok Build CLI / Grok Bot
   - `~/.agents/skills/` — OpenCode, Aider, Factory Droid, Pi, and other `AGENTS.md`-aware agents
4. **Project-local symlinks** — `.claude/skills/`, `.cursor/skills/`, `.windsurf/skills/`, `.agents/skills/`, `.kiro/skills/`
5. **Always-on rule files** — `CLAUDE.md`, `GEMINI.md`, `AGENTS.md`, `.hermes.md`, `.cursor/rules/…`, `.windsurf/rules/…`, `.kiro/steering/…`, `.agent/rules/…`, `.agent/workflows/…`, `.github/copilot-instructions.md`
6. **GitHub sync** (optional) — see [Configuration: Syncing your vault to GitHub](configuration.md#syncing-your-vault-to-github)
7. **Timezone** (optional) — `--timezone America/Detroit`, or answer the one-time prompt for a new vault; every stamp the wiki writes then carries that zone. See [Memory Surface: Timestamps](memory.md#timestamps-and-the-vaults-timezone)

`obsidian-wiki setup` and `setup.sh` share one implementation, so pip and source installs produce the identical result.

## Install as a Claude Code plugin

The repo is its own Claude Code plugin marketplace. Inside Claude Code:

```text
/plugin marketplace add Ar9av/obsidian-wiki
/plugin install obsidian-wiki@obsidian-wiki
```

Or from a shell:

```bash
claude plugin marketplace add Ar9av/obsidian-wiki
claude plugin install obsidian-wiki@obsidian-wiki
```

Then say **"set up my wiki"**. The `wiki-setup` skill asks for your vault path and writes the global config, the same as every other path.

What's different:

- **Skills are namespaced.** Slash commands become `/obsidian-wiki:wiki-ingest`, `/obsidian-wiki:wiki-query`, and so on. Plain-language requests ("ingest this folder") route the same way they always do.
- **Skills only.** The plugin doesn't register the session hooks or put the `obsidian-wiki` CLI on your `PATH`. For those, install with pip as well and run `obsidian-wiki setup`.
- **Updates arrive with each release.** The plugin's `version` is bumped with every tagged release, so Claude Code offers an update only when one ships. To get releases without doing anything, turn on auto-update for this marketplace: run `/plugin`, open **Marketplaces**, select `obsidian-wiki`, and choose **Enable auto-update** (it is off by default for third-party marketplaces). Claude Code then updates the plugin at startup. To update by hand: `claude plugin marketplace update obsidian-wiki`, then `claude plugin update obsidian-wiki@obsidian-wiki`, and restart Claude Code.
## Install as a plugin in other agents

The same manifest works as a plugin for agents that read Claude Code marketplaces. Each gets all the skills from `skills/`:

| Agent | Install |
|---|---|
| Codex | `codex plugin marketplace add Ar9av/obsidian-wiki`, then `codex plugin add obsidian-wiki@obsidian-wiki` |
| Qwen Code | `qwen extensions install https://github.com/Ar9av/obsidian-wiki:obsidian-wiki` |
| Cursor | Add `https://github.com/Ar9av/obsidian-wiki` as a plugin marketplace, then install `obsidian-wiki` |

The same caveats apply: skills only, no hooks or CLI. Agents not listed here need one of the paths above.

## Install via Skills CLI (deprecated)

```bash
npx skills add Ar9av/obsidian-wiki
```

This only installs the markdown skills into the current agent. It does **not** write the global config, configure GitHub sync, or wire the global multi-agent bootstrap that `obsidian-wiki setup` / `setup.sh` performs.

Use this path only if you intentionally want a partial, agent-local install and are prepared to manage config yourself. For a complete setup, use pip or git clone instead.

Browse the full skill list at [skills.sh/ar9av/obsidian-wiki](https://skills.sh/ar9av/obsidian-wiki).

## Open in Obsidian

Open your vault directory in Obsidian (File > Open Vault). The wiki pages, wikilinks, and graph view all work natively. Nothing about the vault is proprietary — it's markdown files with YAML frontmatter.

## Multiple vaults

Keep a default vault active in `~/.config/obsidian-wiki/config`, or create named configs like `~/.config/obsidian-wiki/config.work` with `/wiki-switch new work`.

From any directory, route one request to a named vault with `@name`:

```text
@work update wiki
@research save this
wiki-query @personal what do I know about MCP security
```

The `@name` override applies **only to that request** and never changes your default vault. To change the default, use `/wiki-switch <name>` — it re-points the active symlink.

All supported agents can use this syntax after `obsidian-wiki setup` or `setup.sh`, because the shared skills and always-on bootstrap files all point back to the same Config Resolution Protocol. Claude Code, Cursor, Windsurf, Codex, Gemini, Kiro, Hermes, OpenClaw, Copilot CLI, Pi, and the generic `AGENTS.md` agents all pick it up from the same instructions.

The routing token works with write skills (`@work update wiki`, `@research save this`) and read skills (`wiki-query @personal what do I know about X`).

## Verifying the install

```bash
obsidian-wiki doctor
```

`doctor` catches broken setup, stale installs, and malformed vault state. Add `--json` for machine-readable output.

## Next steps

- [Skills Reference](skills.md) — what you can actually ask for
- [Configuration](configuration.md) — every config variable, QMD, GitHub sync
- [Agent Compatibility](agents.md) — per-agent details and manual setup

## Session hooks

`obsidian-wiki setup` registers two Claude Code hooks: memory is injected at session start, and findings are captured at session end. Pass `--no-hooks` to skip them.

```bash
obsidian-wiki hooks status     # confirm, and check the hooks can reach the package
obsidian-wiki hooks install    # wire them up later if you skipped
```

Without the hooks the vault, the CLI, and the MCP tools all still work — but nothing is injected when a session starts. `doctor` reports it either way. See [Memory Surface: Session lifecycle](memory.md#session-lifecycle).

## Agent rules

`obsidian-wiki setup` also adds a marked block of rules to your agents' global instruction files, so every agent looks in the wiki first and saves finished work without being asked. It prints each file it changed. Pass `--no-rules` to skip them, or undo them with `obsidian-wiki rules remove`. Which file each agent gets: [CLI: Agent rules](cli.md#agent-rules).
