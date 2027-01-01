# Configuration

## How config is resolved

Skills resolve the vault path in this order:

0. **Inline vault override (`@name`)** — an `@<name>` token anywhere in a request resolves `<config dir>/config.<name>` directly, overriding everything below, **for that request only**.
1. **Walk up from CWD** — look for a `.env` in the current directory, then each parent, up to `$HOME`. Stop at the first one containing `OBSIDIAN_VAULT_PATH`. A folder that is itself a vault (it has `.manifest.json` and `index.md`) ends the walk too, so an agent started inside a vault uses that vault, not your default. Its other settings come from the `.env` or config that points at it, if there is one.
2. **Global config** — `<config dir>/config`.
3. **Prompt setup** — if neither exists, you'll be told to run setup.

### Where the global config lives

The config directory follows the [XDG Base Directory spec](https://specifications.freedesktop.org/basedir-spec/latest/): `$XDG_CONFIG_HOME/obsidian-wiki`, which defaults to `~/.config/obsidian-wiki`.

Earlier versions used `~/.obsidian-wiki`. That location is still honored: if `~/.obsidian-wiki` exists and the XDG path does not, it is used as-is — upgrading never strands a working config, and no migration is required. New installs use the XDG path. To move an existing install, `mv ~/.obsidian-wiki ~/.config/obsidian-wiki`.

After resolving, skills also read `$OBSIDIAN_VAULT_PATH/AGENTS.md` if it exists. That's where you put owner-specific conventions — domain vocabulary, ingest preferences, writing style, project scoping — which override framework defaults for every skill.

## Global wiki writing profile

Setup creates a global `WRITING.md` profile for preferences that should apply across projects. New installs use `~/.config/obsidian-wiki/WRITING.md`. When the legacy `~/.obsidian-wiki` directory is active, the profile is `~/.obsidian-wiki/WRITING.md` instead.

Start with a small profile and edit it to suit your habits:

```markdown
## Language

Write in English. Keep technical terms in their original form.

## Tone and Voice

Be clear, concise, and practical.

## Avoid

Avoid filler, repetition, and unsupported claims.
```

Writing preferences are applied in this order, from highest to lowest precedence: framework and task requirements, project `AGENTS.md`, vault `AGENTS.md`, then global `WRITING.md`. The global profile guides wiki Markdown prose only. It does not change lint rules or create blocking behavior.

If the profile is missing, empty, or unreadable, skills fall back to the framework defaults and continue without custom global preferences.

Both the global config and `.env` use the same `KEY=value` format. Start from [`.env.example`](../.env.example).

The deterministic `lint`, `trust-record`, and `trust-check` commands use the same vault-scoped resolution: an explicit path uses no unrelated config, `@name` reads only `<config dir>/config.<name>`, otherwise the nearest CWD `.env` or vault folder wins before global config. Schema settings are read from that same resolved config only, so one vault's lifecycle extensions cannot leak into another vault.

## Core

| Variable | What it does | Default |
|---|---|---|
| `OBSIDIAN_VAULT_PATH` | **Required.** Absolute path to your vault | — |
| `OBSIDIAN_WIKI_REPO` | Where this repo is cloned (set by setup; used for skill/asset lookups). If your version manager keeps a stable alias to the install, such as mise's `latest`, set this to the path through the alias and run `obsidian-wiki setup`: skill links then use it, and upgrades keep it while it still leads to the running install | *auto* |
| `OBSIDIAN_SOURCES_DIR` | Comma-separated source directories to ingest documents from | *(empty)* |
| `OBSIDIAN_CATEGORIES` | Wiki page categories (directories created in the vault) | `concepts,entities,skills,references,synthesis,journal` |
| `OBSIDIAN_MAX_PAGES_PER_INGEST` | Max pages created or updated per ingest | `15` |
| `OBSIDIAN_LINK_FORMAT` | `wikilink` gives `[[concepts/foo]]`, `markdown` gives `` [text](path.md) ``. Affects future writes only — existing content is never migrated | `wikilink` |
| `OBSIDIAN_RAW_DIR` | Staging directory inside the vault for unprocessed drafts | `_raw` |
| `LINT_SCHEDULE` | Health-check frequency: `daily` \| `weekly` \| `manual` | `weekly` |
| `OBSIDIAN_HOT_MAX_WORDS` | Enforced word cap for the generated `hot.md` (content only) | `500` |

Local git repo clones work in `OBSIDIAN_SOURCES_DIR` (public or private, any host). Clone locally, then add the path. Repo directories are auto-detected via a `.git` folder and enumerated with `git ls-files`, so whatever the repo's own `.gitignore` excludes — `node_modules`, build output, venvs, secrets — is skipped automatically rather than relying on a hardcoded skip-list.

## Settings that live in the vault

Two keys sit in the frontmatter of the root `index.md` rather than in a config file, so they travel with the vault and apply to every caller — CLI, server, Python API — whichever config that caller resolved. `memory index` preserves them across rebuilds.

| Key | What it does | Default |
|---|---|---|
| `timezone` | IANA zone for every stamp the memory writer produces (`2026-10-10T14:40:37-04:00`); `obsidian-wiki memory now` prints it for skills. `setup --timezone <zone>` writes it, and a new vault on a terminal is asked once | UTC, `Z` spelling |
| `index_folder_hubs` | `true` writes each top-level folder's own `index.md` and lists it once in the root, as a hub, instead of inlining its pages; a folder index past 500 KB splits into `<folder>/_index/` files ([details](memory.md#what-is-generated-and-what-is-yours)) | `false` |

## Session hooks

![Session lifecycle](images/memory-session-lifecycle.png)

Two Claude Code hooks bracket a session. Register them with `obsidian-wiki hooks install`; check them with `hooks status` or `doctor`. `wiki-session-recap.sh` runs at SessionStart and injects the owner profile, open threads, and recent vault activity. `wiki-stop-capture.sh` runs at Stop and nudges a quick capture when the session changed anything. `wiki-precompact-capture.sh` runs at PreCompact and asks the compaction summary to keep capture candidates (`WIKI_PRECOMPACT_CAPTURE=off` disables it). `wiki-auto-sync.sh` runs at Stop and syncs a vault that has a git remote; the recap hook pulls before it reads (see [Syncing your vault to GitHub](#syncing-your-vault-to-github); `OBSIDIAN_AUTO_SYNC=off` disables it). `wiki-prompt-recall.sh` is opt-in (`hooks install --only UserPromptSubmit`): it adds the few notes relevant to each prompt, or nothing.

| Variable | What it does | Default |
|---|---|---|
| `WIKI_SESSION_RECAP` | `false` skips recap injection for this session | *(on)* |
| `WIKI_RECAP_MAX_WORDS` | Word budget for the injected block | `350` |
| `WIKI_RECAP_MIN_CONFIDENCE` | Drop profile facts below this confidence | `0.0` |
| `WIKI_RECAP_TIMEOUT` | Seconds before the recap is abandoned | `10` |
| `WIKI_RECAP_PROJECT` | Override the project the recap is scoped to (default: git repo name) | *(auto)* |
| `WIKI_RECAP_DEBUG` | `1` makes the recap hook explain each silent exit on stderr | *(off)* |
| `OBSIDIAN_AGENT_RULES` | `off` stops `setup` adding the [agent rules](cli.md#agent-rules) to your agents' global instructions | *(on)* |
| `WIKI_STOP_CAPTURE` | `false` skips the end-of-session capture nudge | *(on)* |
| `WIKI_PROMPT_RECALL` | `false` silences the opt-in per-prompt recall hook | *(on once registered)* |
| `WIKI_RECALL_TIMEOUT` | Seconds before a per-prompt recall is abandoned | `5` |
| `WIKI_STOP_REARM_SECONDS` | Elapsed time before the capture nudge can fire again | `21600` |
| `WIKI_STOP_REARM_EDITS` | New edits required before the nudge can fire again | `10` |

`HIVEMIND_CAPTURE=false` is the older spelling of `WIKI_STOP_CAPTURE=false` and is still honoured.

Neither hook can fail a session. Every error path — no vault configured, package not importable, vault directory missing, filesystem slow — exits 0 without output.

See [Memory Surface](memory.md#session-lifecycle) for what the recap contains and how it is framed.

## History ingest

| Variable | What it does | Default |
|---|---|---|
| `CLAUDE_HISTORY_PATH` | Where to find Claude data | *auto-discovers from `~/.claude`* |
| `CODEX_HISTORY_PATH` | Where to find Codex data | `~/.codex` |
| `HERMES_HISTORY_PATH` | Where to find Hermes data | `~/.hermes` |
| `OPENCLAW_HISTORY_PATH` | Where to find OpenClaw data | `~/.openclaw` |
| `COPILOT_HISTORY_PATH` | Where to find Copilot CLI data | `~/.copilot/session-state` |
| `PI_HISTORY_PATH` | Where to find Pi sessions | `~/.pi/agent/sessions` |
| `WIKI_SKIP_PROJECTS` | Comma-separated substrings; project dirs matching any are skipped during scan, delta, and manifest steps. e.g. `archived,scratch,sandbox` | *(empty)* |
| `WIKI_SESSION_BRAIN_DIR` | Where the session-brain sidecar is written | `~/.claude/session-brain` |

## Staged writes & trust

| Variable | What it does | Default |
|---|---|---|
| `WIKI_STAGED_WRITES` | When `true`, LLM-written pages land in `_staging/` for human review instead of the live vault. Promote them with `/wiki-stage-commit`. When `risky`, only pages that need a person wait there (low confidence, a contradiction, lost content, missing frontmatter) and the rest go live | *(unset — direct writes)* |
| `WIKI_REVIEW_MIN_CONFIDENCE` | With `WIKI_STAGED_WRITES=risky`, hold pages whose `base_confidence` is below this number (0 to 1). One forum post or unknown site scores 0.37 and one blog post 0.45, so `0.5` also holds pages built from a single blog post | `0.4` |
| `OBSIDIAN_TRUST_STRICT` | When `1`, `obsidian-wiki lint` treats missing trust fields, ledger errors, stale reviews, and score mismatches as failures rather than warnings. Same as `lint --strict-trust` | *(unset)* |
| `OBSIDIAN_ALLOWED_LIFECYCLES` | Comma-separated lifecycle extensions for this resolved vault | *(framework defaults only)* |
| `OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES` | Comma-separated relationship-type extensions for this resolved vault | *(framework defaults only)* |
| `OBSIDIAN_REQUIRED_TRUST_FIELDS` | Comma-separated effective required trust fields. Allowed values: `base_confidence`, `lifecycle`, `lifecycle_changed`, `updated`; unknown values fail closed | `base_confidence,lifecycle` for lint; also `updated` for standalone trust commands |
| `OBSIDIAN_SCHEMA_SOURCE` | Owner authority locator emitted in machine reports | `config:<resolved-config-path>` when overrides exist |

Schema resolution precedence is CLI flags > resolved environment/config values > framework defaults. Lifecycle and relationship-type extension lists are additive to framework defaults; CLI required-field values replace environment requiredness. CLI-only schema overrides use a `cli:<context>` source label rather than claiming a config-file provenance. If CLI and resolved config both contribute overrides, reports use `cli+config:<resolved-config-path>` unless `--schema-source` or `OBSIDIAN_SCHEMA_SOURCE` supplies the owner authority explicitly.

The four schema variables are `OBSIDIAN_ALLOWED_LIFECYCLES`, `OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES`, `OBSIDIAN_REQUIRED_TRUST_FIELDS`, and `OBSIDIAN_SCHEMA_SOURCE`. When any is present, its value and every comma-separated entry must be non-empty after trimming whitespace. Empty values, repeated commas, and trailing commas fail closed with exit 1; remove the variable entirely to use framework defaults. The distributable `.env.example` documents safe commented examples for all four.

Staged pages aren't visible in Obsidian's graph until promoted. `wiki-status` lists pending staged writes first when this mode is on — the work is done, it just needs your eyes. The `_staging/` directory is created at setup even when the mode is off.

## Vault Skill Factory

`vault-skill-factory` turns mature curated pages into portable Agent Skills. Generated skills land in a **review directory** — never auto-installed, never written into `skills/`.

| Variable | What it does | Default |
|---|---|---|
| `SKILL_FACTORY_OUTPUT_DIR` | Where generated skills are written | `<vault>/_generated-skills` |
| `SKILL_FACTORY_MATURITY` | Which lifecycle states count as mature enough to harvest (pages with `tier: core` also qualify) | `reviewed,verified` |

## PageIndex (optional, long PDFs)

For long PDFs — books, reports — PageIndex builds a table-of-contents tree (section titles, summaries, page ranges) before ingest, so the agent reads only the relevant sections. Without it, `wiki-ingest` reads PDFs directly.

Install: clone [PageIndex](https://github.com/VectifyAI/PageIndex), create a venv, and put an LLM key in its `.env` (LiteLLM). See `skills/wiki-ingest/references/pageindex.md`.

| Variable | What it does | Default |
|---|---|---|
| `PAGEINDEX_REPO` | Path to the PageIndex repo — setting this enables the long-PDF branch | *(empty — disabled)* |
| `PAGEINDEX_MODEL` | LiteLLM model id PageIndex uses | `openai/glm-4.6` |
| `PAGEINDEX_MIN_PAGES` | Only preprocess PDFs with at least this many pages | `30` |
| `PAGEINDEX_WORKSPACE` | Cache dir for `*_structure.json` | `<PAGEINDEX_REPO>/results` |

## URL ingest (optional)

When the `firecrawl` CLI isn't installed, `/ingest-url` falls back to [Jina Reader](https://jina.ai/reader) for PDFs and JavaScript-rendered pages. It works without a key at a low rate limit. See `skills/wiki-ingest/references/url-sources.md`.

| Variable | What it does | Default |
|---|---|---|
| `JINA_API_KEY` | Optional Jina Reader authentication for higher provider rate limits. The bundled stdlib helper reads it only from the process environment and constructs the header internally, never through shell/argv. It does not load vault config files; config-only users must supply the value through their approved environment mechanism rather than silently falling back to keyless. Hosted URL disclosure still requires approval. | *(empty, keyless)* |

## QMD semantic search (optional)

By default, `wiki-ingest` and `wiki-query` use Grep/Glob — fully functional, no extra setup. If your vault grows large or you want concept-level matches across your sources, plug in [QMD](https://github.com/tobi/qmd), either through MCP or by letting the agent call the local `qmd` CLI.

| Variable | What it does | Default |
|---|---|---|
| `QMD_WIKI_COLLECTION` | Collection indexing your compiled wiki pages — used by `wiki-query` | *(empty — disabled)* |
| `QMD_PAPERS_COLLECTION` | Collection indexing your raw source documents — used by `wiki-ingest` | *(empty — disabled)* |
| `QMD_TRANSPORT` | `mcp` (agent-configured MCP server) or `cli` (local `qmd` binary) | `mcp` |
| `QMD_CLI_SEARCH_MODE` | `quality` (rerank, best relevance), `balanced` (`--no-rerank`), or `fast` (semantic only) | `quality` |
| `QMD_CLI` | Override the `qmd` binary path if it isn't on `PATH` | `qmd` |

**Setup:**

```bash
qmd collection add /path/to/vault --name my-wiki
qmd collection add /path/to/sources --name papers
```

```env
QMD_WIKI_COLLECTION=my-wiki
QMD_PAPERS_COLLECTION=papers
QMD_TRANSPORT=mcp
QMD_CLI_SEARCH_MODE=quality
```

> **The two collections must stay disjoint.** `wiki-query` treats them as separate layers — compiled knowledge vs. raw staging — and cites them separately. Since `OBSIDIAN_VAULT_PATH` contains `_raw/`, a plain `qmd collection add <vault>` merges the two layers and makes superseded drafts retrievable and citable as though they were compiled pages.
>
> QMD has no `--ignore` flag, so scope the collection by editing `~/.config/qmd/index.yml`:
>
> ```yaml
> collections:
>   my-wiki:
>     path: /path/to/vault
>     pattern: "**/*.md"
>     ignore:
>       - "_raw/**"
>       - "log.md"
> ```
>
> Then run `qmd update`.

**What changes when it's on:**

- `wiki-query` runs a semantic pass (lex+vec) against your wiki collection before falling back to Grep — finds conceptually related pages even when the exact terms don't match.
- `wiki-ingest` queries your papers collection before writing a new page — surfaces related sources, spots contradictions, and decides whether to create a new page or merge into an existing one.

Both degrade gracefully: with the collection names unset, they skip the QMD step silently and use Grep.

## Code understanding (optional)

`wiki-update` distills a project's structure before it writes knowledge into the vault. When a supported code graph backend is available, `wiki-update` uses it to rank the project's most important modules, trace callers and callees, and expand changed files into their impact area before distilling. Without one, the built-in `ast-extract` + `rg` fallback is used — no extra dependency.

Missing CodeGraph never breaks normal `wiki-update` or `doctor` runs. The graph index lives in the project's `.codegraph/` sidecar and is never written into the vault.

| Variable | What it does | Default |
|---|---|---|
| `CODE_UNDERSTANDING_BACKEND` | How `wiki-update` understands project structure: `auto` (CodeGraph when available, else a Graphify graph when `graphify-out/graph.json` exists, else the built-in `ast-extract` + `rg`), `builtin` (always the built-in, dependency-free), `codegraph` (explicitly require CodeGraph; warn/error if unavailable), or `graphify` (explicitly require a Graphify graph) | `auto` |
| `CODE_UNDERSTANDING_CODEGRAPH_BIN` | Path to the `codegraph` binary if it isn't on `PATH` | *(empty)* |

`CODE_UNDERSTANDING_BACKEND` resolves like `OBSIDIAN_VAULT_PATH`: a real environment variable wins (empty counts as unset), then the nearest `.env` walking up from the project directory (stopping at the first one that sets a `CODE_UNDERSTANDING` key), then the global config ([where the global config lives](#where-the-global-config-lives)), then the default.

`CODE_UNDERSTANDING_CODEGRAPH_BIN` names a program that gets executed, so it is read only from the environment or the global config — never from a project `.env`, which belongs to the repository being analysed and may come from someone else. A relative path is resolved against your current directory, not the project's.

### Setup (optional)

Install the CodeGraph CLI once to enable the enhanced backend:

```bash
npm install -g @colbymchenry/codegraph
```

**MCP configuration is not required for obsidian-wiki; only the CodeGraph CLI is required.**

Verify with `obsidian-wiki doctor --project .` — the `code-understanding.codegraph` check should flip to pass. If the binary isn't on your `PATH`, set `CODE_UNDERSTANDING_CODEGRAPH_BIN` to its location instead.

- The first enhanced `wiki-update` run auto-initializes the project's `.codegraph/` index; later runs sync only what changed.
- Your agent can run the install for you — just ask it to use CodeGraph when running `/wiki-update`.

### Using a Graphify graph

If you already run [Graphify](https://github.com/Graphify-Labs/graphify) on a project, `wiki-update` reads its graph instead of re-parsing the code. Run `graphify .` in the project as usual; with `auto`, a `graphify-out/graph.json` beside the project is picked up when CodeGraph isn't installed. obsidian-wiki only reads that file. It never runs Graphify or spends tokens rebuilding the graph, and warns when `graph.json` is older than the newest committed file.

Each edge keeps Graphify's confidence as the focus-map item's `evidence` (`graphify-extracted`, `graphify-inferred`, `graphify-ambiguous`), with extracted edges ranked first. Graphify maps what the code *is*; the vault keeps what you decided and learned about it.

## `_raw/` staging directory

`_raw/` is a staging area inside your vault for unprocessed captures — rough notes, clipboard pastes, quick voice-memo transcripts. Drop files there and the next `wiki-ingest` run promotes them to proper wiki pages and moves the originals into `_raw/_archived/`, so nothing is processed twice and the draft is never lost.

The fastest way to feed it during a live coding session:

```text
/wiki-capture --quick
```

It scans the current conversation, extracts bugs and gotchas, and writes structured draft files in under 60 seconds — no subagents, no manifest writes.

To promote everything waiting there:

```text
/wiki-ingest promote my raw pages
```

The directory is created automatically by `wiki-setup`. The path is configurable via `OBSIDIAN_RAW_DIR`.

### Task subfolders

Give each task its own folder — `_raw/soc2/`, `_raw/hosted-proxy/` — and let every agent working on it read and write notes there as shared scratch memory. An optional `_index.md` per folder summarises where the task stands; keep it current as you go. `wiki-ingest` reads the folder's notes but never treats `_index.md` as a source, and the expiry sweep never touches it.

### Expiry

A draft can opt in to cleanup with a bare-date `expires: YYYY-MM-DD` key in its frontmatter. Notes without one never expire. `obsidian-wiki raw-expire` lists unpromoted notes whose date has passed (a note expires the day *after* its date); `--apply` moves them to `_raw/_expired/`, keeping their task subfolder, and `--delete` removes them instead. Notes already moved to `_raw/_archived/` or recorded in `.manifest.json` are skipped, so a promoted note is never swept.

To run it on a schedule, add a cron line (set `RAW_EXPIRE_DELETE=1` to delete rather than archive):

```cron
0 3 * * * /bin/bash /path/to/obsidian-wiki/scripts/raw-expire.sh >> /tmp/obsidian-wiki-raw-expire.log 2>&1
```

### Promotion stays manual

Pages you reject in review come back as `_raw/rejected-*.md`. Ingest skips them unless you name the file; rename it to put it back in the queue.

Nothing promotes `_raw/` notes on its own. They reach the wiki only when you ask (`/wiki-ingest promote my raw pages`, or name a task folder). Expiry is the other way out: a note that was never promoted by its date is archived or deleted, not ingested.

### Browser capture extension

This repo includes a zero-build Chrome extension at [`extensions/brain/`](../extensions/brain/) for saving web pages and selected text straight into `_raw/`, and for filling web forms from the vault.

1. Open `chrome://extensions`
2. Enable **Developer mode**
3. Click **Load unpacked**
4. Select `extensions/brain`

To find your configured `_raw` folder from a clone of this repo:

```bash
awk -F= '/^OBSIDIAN_VAULT_PATH=/{print $2 "/_raw"; exit}' "$(git rev-parse --show-toplevel)/.env"
```

Form filling reads `OBSIDIAN_OWNER_NAME` from `~/.obsidian-wiki/config` (or the environment) to know whose email and links are "yours". See [Browser Extension](browser-extension.md#tell-fill-who-you-are).

## Syncing your vault to GitHub

Your vault is a directory of plain markdown files — push it to a private GitHub repo and you get version history, backup, and cross-device sync for free. `obsidian-wiki setup` and `setup.sh` both offer to configure this during install; they share one implementation (`obsidian_wiki/sync.py`), so pip and source installs get an identical flow.

**What setup does:**

1. `git init` your vault if it isn't already a repo
2. Creates a `.gitignore` excluding Obsidian workspace/cache files
3. Sets the remote you supply — the vault's own `git remote`, not a config file, is the source of truth for whether sync is configured, so it can't drift
4. Optionally adds a `wiki-sync` shell alias
5. Optionally installs an hourly cron job

**Run a sync at any time:**

```bash
wiki-sync            # alias added by setup
obsidian-wiki sync   # or call it directly
```

Each run stages all changes, commits as `sync 2026-07-30 14:00`, pulls what other machines pushed, and pushes. A push that loses a race with another machine fetches and tries again.

**Several machines or agents on one vault.** Notes merge by the same rules as the hosted hub (`obsidian_wiki/merge.py`, installed as a git merge driver in the clone's `.git/info/attributes`, so no file of yours changes):

- edits in different paragraphs merge; bullets added at the same spot by different writers are all kept;
- frontmatter merges key by key: `updated` / `lifecycle_changed` take the later value, `tags` / `sources` / `aliases` take the union;
- `log.md`, `_meta/todos.md` and `journal/` keep every append; `index.md`, `hot.md` and `_insights.md` take the side being merged in (they are rebuilt anyway), except `## Key Takeaways` in `hot.md`, which merges like a note;
- the same lines changed two ways: the pushed note stays and this machine's text lands beside it as `note.sync-conflict-<host>-<id>-<time>.md`, committed and pushed like any note. Keep what you want in the note, delete the copy, sync. Sync never stalls on a conflict.

Edits on touching lines count as the same place, as in git; keep paragraphs apart with a blank line.

**Sync from Claude Code hooks.** `obsidian-wiki hooks install` also registers `wiki-auto-sync.sh`. The recap hook syncs at SessionStart before it reads memory (so notes from other machines are there); at Stop, after every turn, it syncs in the background (so captures and memory updates go out). It only acts on a vault with a git remote; turns that end together queue on a lock; it never fails the session and logs to `<vault>/.git/obsidian-wiki-sync.log`. Turn it off with `OBSIDIAN_AUTO_SYNC=off` in the environment or the global config.

**Configure it later, or by hand:**

```bash
obsidian-wiki sync-setup https://github.com/you/my-wiki.git
# or:
cd /path/to/your/vault
git init
git remote add origin https://github.com/you/my-wiki.git
```

**Hourly auto-sync via cron:**

```
0 * * * * obsidian-wiki sync --vault /path/to/your/vault >> ~/.config/obsidian-wiki/sync.log 2>&1
```

> Keep the repo **private** if your vault contains personal notes. Nothing is sent to any third-party service — your vault lives on your machines and in your GitHub account only.

### Syncing with the hosted workspace (optional)

The hosted workspace at [obsidian-wiki.prismor.dev](https://obsidian-wiki.prismor.dev) can be the hub instead of a Git remote: your computers, agents over MCP and the browser all edit one vault. Its sync script (`obsidian-wiki-sync.py`, downloaded from **Connect an agent** in the workspace) syncs a local vault, an `@name` vault or a Git URL with it. A computer gets in one of two ways:

| Way | Use it for | How |
|---|---|---|
| Sign-in code | Your own laptop or desktop | `python3 obsidian-wiki-sync.py --login` opens the workspace; choose what the computer may reach and type the 8-character code. It works once and expires in 3 minutes. |
| Access token (API key) | Servers, CI, scripts | Create it under **Connect an agent**. It is shown once and lasts until you revoke it. |

The script reads these keys from the environment first, then from the global obsidian-wiki config (`~/.config/obsidian-wiki/config`, or `~/.obsidian-wiki/config` on older installs), so an open-source setup can keep them next to `OBSIDIAN_VAULT_PATH`:

| Key | Purpose |
|---|---|
| `OBSIDIAN_WIKI_SYNC_TOKEN` | An access token (`ows_…`). Skips sign-in entirely. |
| `OBSIDIAN_WIKI_ORIGIN` | Workspace address; defaults to `https://obsidian-wiki.prismor.dev`. |

**Letting an agent do it.** **Copy instructions for agents** in the workspace gives a prompt for Claude Code, Codex or Cursor. The agent downloads the script, signs in, previews and syncs after you confirm. Give it a sign-in code in the chat (it is single use and expires in 3 minutes) and it runs `obsidian-wiki-sync.py --code XXXX-XXXX`. Never paste an access token into a chat: put it in the environment or the config file yourself. `--code` refuses tokens so they stay out of shell history.

Each computer can be limited to download-only, or to some notes and folders; change that later under **Connect an agent**. Full guide: [Open your wiki in Obsidian](https://obsidian-wiki.prismor.dev/docs/obsidian).

## Visibility tags (optional)

Pages can carry a `visibility/` tag marking their intended reach. This is **entirely optional** — untagged pages behave exactly as they always have. The system stays single-vault, single source of truth.

| Tag | Meaning |
|---|---|
| *(none)* | Same as `visibility/public` — visible in all modes |
| `visibility/public` | Explicitly public |
| `visibility/internal` | Team-only — excluded in filtered mode |
| `visibility/pii` | Sensitive — excluded in filtered mode |

**Filtered mode** is opt-in, triggered by phrases like "public only", "user-facing answer", "no internal content", or "as a user would see it" in a query. Default mode shows everything.

`visibility/` tags are **system tags** — they don't count toward the 5-tag limit and are listed separately from domain/type tags in the taxonomy.

## Decision layer (optional)

Read by `graph-query --decide` and `obsidian-wiki decide …` from the process environment, so export these in your shell rather than only writing them to `.env`. Everything is off until `OBSIDIAN_WIKI_DECISIONS` is set, or `--decide` is passed. Full guide: [Decision layer](decisions.md).

| Variable | What it does | Default |
|---|---|---|
| `OBSIDIAN_WIKI_DECISIONS` | `typesafe` turns the layer on for every command that supports it | `off` |
| `TYPESAFE_API_KEY` | Bearer key for `api.typesafe.ai`. Read from the environment only, never printed; `decide status` reports only `key_present` | *(unset)* |
| `OBSIDIAN_WIKI_DECISIONS_MODEL` | Model ID, pinned so thresholds stay meaningful | `jev-1.14.0` |
| `OBSIDIAN_WIKI_DECISIONS_ACT` | Confidence at or above which a decision is acted on | `0.9` |
| `OBSIDIAN_WIKI_DECISIONS_CONFIRM` | Confidence at or above which a decision is kept but flagged to confirm | `0.5` |
| `OBSIDIAN_WIKI_DECISIONS_TIMEOUT` | Seconds per backend call; on timeout the command prints its plain result | `5` |
| `OBSIDIAN_WIKI_DECISIONS_URL` | Backend base URL; must be `https` (or `http` to loopback) | `https://api.typesafe.ai` |

## Memory server (optional)

Only read by `obsidian_wiki/server.py`, the HTTP + MCP front end that `obsidian-wiki serve` and the Docker image run. Irrelevant to local
skill use. Full guide: [Deployment](deployment.md).

| Variable | What it does | Default |
|---|---|---|
| `WIKI_API_KEY` | Bearer token required on every `/v1/*` and `/mcp` request | *(none — the server refuses to start without it or `WIKI_READ_KEY`)* |
| `WIKI_READ_KEY` | Second token that can search and read but not write; alone, it makes the server read-only | *(unset)* |
| `WIKI_WRITE_HOOK` | Command run on every page the server writes; it can reject or rewrite the page. See [Write hook](deployment.md#write-hook) | *(unset)* |
| `WIKI_SEARCH_HOOK` | Command that ranks search results, for example with a semantic search tool. See [Search hook](deployment.md#search-hook) | *(unset)* |
| `WIKI_ALLOW_ANONYMOUS` | `1` disables auth entirely. Local development only | *(unset)* |
| `WIKI_PORT` | Port the server listens on | `8080` |
| `WIKI_HOST` | Interface to bind. The Docker image sets `0.0.0.0`; override only to expose the server deliberately | `127.0.0.1` |
| `WIKI_GIT_REMOTE` | Git remote an empty vault is cloned from when the server starts | *(unset)* |
| `WIKI_GIT_SYNC_INTERVAL` | Seconds between two-way git syncs (commit, rebase onto the remote, push); `0` is off | `0` |
| `WIKI_OAUTH` | `1` turns on OAuth 2.1 sign-in for MCP clients (consent page asks for a vault key) | *(unset)* |
| `WIKI_PUBLIC_URL` | The `https://` address clients reach; the OAuth issuer. Required with `WIKI_OAUTH=1` | *(unset)* |
| `WIKI_RATE_LIMIT` | Requests per client per minute; `0` is off | `600` |
| `WIKI_AUTH_LOCKOUT` | Rejected credentials (per client, per window) before a 429 lockout; `0` is off | `10` |
| `WIKI_AUTH_LOCKOUT_SECONDS` | Failure window and lockout length | `300` |
| `WIKI_TRUSTED_PROXIES` | Proxies whose `X-Forwarded-For` names the real client (addresses, CIDRs, `*`) | `127.0.0.1` |
