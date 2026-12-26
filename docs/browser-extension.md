# Browser Extension

`extensions/brain/` is a zero-build Chrome extension that connects your browser
to your vault in both directions:

- **Capture** — save the current page, or a selection, into `_raw/` as markdown.
- **Fill form** — answer the form on the current page from what your vault
  already knows, using the Claude Code or Codex CLI you already pay for.

Capture needs nothing but the extension. Fill also needs a small native
messaging host, because no reasoning model can run inside a browser extension.

---

## Step by step

1. **Add it.** Install from the [Chrome Web Store](https://chromewebstore.google.com/detail/brain-vault-capture/jnplgcicfnefapimkaobgfcebmebmegh) and pin it from the
   puzzle-piece menu.

   <img src="images/chrome-step-open.png" width="720" alt="Chrome toolbar with the extension icon highlighted">

2. **Sign in (optional).** Open the extension, press **Get code** and allow access
   when Chrome asks. On the page that opens, tick your vaults and press
   **Grant access and show code**. Open the extension again, paste the code and
   press **Sign in**.

   <img src="images/chrome-step-code.png" width="720" alt="Popup open in Chrome with Get code highlighted">

   <img src="images/chrome-step-signin.png" width="720" alt="Popup with a code pasted next to Sign in">

3. **No account?** Keep **Save to** on **Local _raw folder**, press
   **Choose vault/_raw** and pick that folder in your vault.

   <img src="images/chrome-step-folder.png" width="720" alt="Popup with Local _raw folder and Choose vault/_raw highlighted">

4. **Save a page.** Choose a destination, add a note if you like and press
   **Capture current page**. Or right-click a page or selection and choose
   **Save page to Obsidian Wiki** / **Save selection to Obsidian Wiki**.

   <img src="images/chrome-step-capture.png" width="720" alt="Popup with Capture current page highlighted">

   <img src="images/chrome-step-saved.png" width="720" alt="Popup showing the saved file name">

   <img src="images/chrome-step-menu.png" width="720" alt="Right-click menu with Save page to Obsidian Wiki">

5. **Turn captures into notes.** Ask your agent to
   `/wiki-ingest promote my raw pages`.
6. **Fill a form (optional).** Needs the [local helper](#install). Open the
   **Fill form** tab, pick a vault and engine and press **Fill from wiki**.

   <img src="images/chrome-step-fill.png" width="720" alt="The Fill form tab open in Chrome">

---

## Install

From the [Chrome Web Store](https://chromewebstore.google.com/detail/brain-vault-capture/jnplgcicfnefapimkaobgfcebmebmegh), or unpacked from this repository:

1. Open `chrome://extensions` and enable **Developer mode**.
2. **Load unpacked**, then select `extensions/brain`.

Installed from PyPI rather than a checkout? The extension ships in the package.
Ask for its path:

```bash
obsidian-wiki info        # prints: extension: …/obsidian_wiki/_data/extension
```

and load that folder unpacked instead.

That is all capture needs. For form filling, also run:

```bash
extensions/brain/host/install.sh
```

then fully quit Chrome (⌘Q — closing the window is not enough) and reopen it, so
it reads the new host manifest.

The extension carries a fixed public `key`, so its unpacked ID is stable and the
host can be registered before the extension has ever been loaded. The installer
also allows the Web Store listing's ID; for any other build, pass its ID with
`install.sh <extension-id>`.

---

## Capture

Pick your vault's `_raw` folder once:

```bash
awk -F= '/^OBSIDIAN_VAULT_PATH=/{print $2 "/_raw"; exit}' "$(git rev-parse --show-toplevel)/.env"
```

Then **Capture current page**, or right-click a page or selection and use the
context menu. Each capture is written as `YYYY-MM-DD-page-title.md` with YAML
frontmatter (title, source URL, timestamps), your optional note, any selected
text, and the readable page text capped at 140,000 characters. The popup then
says which vault or folder it saved to and how many characters it kept; a capture
to the hosted wiki also gets an **Open note** link.

Captures are staged, not finished pages. Promote them with:

```text
/wiki-ingest promote my raw pages
```

### Saving to the hosted wiki (optional)

Signing in lets captures go to a vault on
[obsidian-wiki.prismor.dev](https://obsidian-wiki.prismor.dev) instead of a
local folder. In the popup press **Get code**, choose the vaults on the page that
opens, then reopen the popup and paste the code (it lasts 3 minutes). Pick the
destination under **Save to**; the context menu uses the same choice.

The token is stored in this browser profile and can read and write the vaults you
ticked, like the sync script's. **Sign out** forgets it; to cut its access, remove
the device under **Connect an agent** on the wiki. Signed in, the vaults you
ticked also appear in Fill's vault picker, marked *(hosted)*. See
[Answering from a hosted vault](#answering-from-a-hosted-vault).

---

## Fill form

Open a form, switch to the **Fill form** tab, pick a vault and an engine, click
**Fill from wiki**.

```
content script          popup + native host        native host (python)
──────────────────      ───────────────────        ─────────────────────────────
extract form schema  -> sendNativeMessage       -> 1. obsidian-wiki context-pack --json
(label, type,                                         + a whole-vault contact scan
 options, maxLength)                                  deterministic, no LLM
                                                   2. claude -p / codex exec
                                                      subscription-billed
apply values         <- {fills:[…]}             <- 3. validated {id, value,
+ outline each field                                  confidence, source}
```

The split is the point. **Retrieval never calls a model** — `context-pack` is
plain ranking over the vault, the same machinery `wiki-context-pack` uses. The
model is handed the pages and does one narrow job: map facts onto fields. That
keeps each fill to a single model call and means the model never gets to
decide what "searching your vault" means.

Retrieval runs one search per kind of question rather than one over the whole
form: the form's title, each open-ended question, the short fact fields, and,
when the form asks for a name, email or link, an identity search. Each search
contributes its best pages in turn, and the top 14 are read in full. If your
profile has a name (`obsidian-wiki memory profile set name "…"`), the entity
page about you is always read too.

When the form asks for an email, phone or profile link, the host also scans
every page line by line for those values. An address usually sits one line
deep in a page about something else, such as a mailbox ingest's `sources:` or a
meeting note, where page ranking never reaches it. Each value goes to the model
with the lines it appears on, and lines that name you rank first.

Fact fields — names, contact details, links, dates, yes/no and eligibility
questions — are filled only with a value a page states outright. Open-ended
questions may get a first-person **draft** built from your pages, marked
"draft, check it" and capped at 50% confidence; a draft is never used for a
fact field or a choice from a list.

### Answering from a hosted vault

Pick a vault marked *(hosted)* to fill from a wiki that lives only on
[obsidian-wiki.prismor.dev](https://obsidian-wiki.prismor.dev), with no local
vault at all. You still need the [local helper](#install), which writes the
answers with your Claude Code or Codex CLI; only retrieval changes. The helper
names the same searches, the popup runs each one on the wiki
(`GET /api/sync/recall?q=…` with the sign-in token), and the helper gets the
pages back in place of reading a folder.

Two things differ from a local vault:

- The contact scan sees only the pages those searches returned, not every
  page, so an email buried in an unrelated note can be missed.
- There is no `entities/<you>.md` lookup. To tell Fill who you are, add a
  `| name | Your Name |` row to `_meta/profile.md` in that vault, or set
  `OBSIDIAN_OWNER_NAME` as below. That profile page is always read.

A helper older than the extension refuses hosted vaults instead of quietly
answering from the local one. Re-run `host/install.sh` if Fill says so.

The model runs with no tools, no MCP servers and none of your Claude Code
settings or hooks, from a temporary directory. It only reads the prompt.

Radio groups are filled as one question each, including Google Forms' ARIA
radios. Forms inside iframes, Google Forms checkboxes and custom dropdowns are
not read.

Filled fields are outlined green (confidence ≥ 0.7) or red (below it, worth
re-reading) and carry a tooltip naming their source page. The popup lists every
value with its confidence and origin.

**It never submits.** Filling is the entire feature.

### Choosing which vault answers

The **Answer from** dropdown lists every vault profile `wiki-switch` knows about
— `Default vault` (whatever `~/.obsidian-wiki/config` currently points at) plus
one entry per `~/.obsidian-wiki/config.<name>`. It is the extension's equivalent
of the `@name` override: a job application answers from `personal`, a vendor
questionnaire from `work`, without re-pointing the symlink for everything else.

A second vault only shows up once it has a profile file. Owning the folder is
not enough — create one with `/wiki-switch new <name>`, or by hand:

```bash
printf '# My other vault\nOBSIDIAN_VAULT_PATH="%s"\n' ~/Knowledge \
  > ~/.obsidian-wiki/config.knowledge
```

If the dropdown shows only `Default vault` when profiles do exist, the staged
host predates this feature — re-run `install.sh` and restart Chrome. The popup
says so explicitly rather than pretending you have one vault.

The choice is remembered per browser profile, so a vault picked once stays
picked. A profile whose `OBSIDIAN_VAULT_PATH` no longer exists is listed as
`(missing)` and cannot be selected — and if it was the remembered one, the popup
says so and falls back to the default rather than quietly answering from a vault
you did not choose. Only the fill side reads this; capture writes to the `_raw`
folder you picked with the folder picker.

### What it will not fill

- Anything the retrieved pages do not support — omitted, never guessed.
- Personal identity fields (name, email, phone, address, ID numbers) unless the
  vault explicitly contains that exact value. An email, phone or link that does
  not appear verbatim in the text the model was shown is dropped by the host.
- Your own email or links when Fill does not know who you are. See
  [Tell Fill who you are](#tell-fill-who-you-are).
- Passwords and file inputs, which are never read into the schema at all.
- Any value that fails validation against the real form — an option absent from
  the `<select>`, a field id the page never advertised — is dropped by the host
  before it reaches the page.

A field asking for several things at once ("name, email, and company") is
answered with the parts the vault supports, at reduced confidence, rather than
skipped outright.

---

## Getting good fills

### Tell Fill who you are

"Your email" is only answerable once Fill knows whose email to pick, and a
vault often holds several: yours, a cofounder's, your contacts'. Set your name
once on this machine:

```bash
printf 'OBSIDIAN_OWNER_NAME="Your Name"\n' >> ~/.obsidian-wiki/config
```

This lives in the per-machine config rather than the vault, because a vault
shared through git syncs its profile to everyone. A solo vault can use
`obsidian-wiki memory profile set name "Your Name"` instead. Either way, Fill
also reads your `entities/<you>.md` page when its title or file name matches.

Two other properties of retrieval decide most of the remaining quality.

**Put what matters at the top of the page.** When many pages compete for the
token budget, `context-pack` compresses each one to roughly its opening block.
Anything below that — a table halfway down, a detail in the last section — is
invisible to the model even though the page was retrieved. Keep fillable facts
in the `summary:` frontmatter and the first paragraph.

**Keep one profile page for personal details.** Something like
`entities/<you>.md`, tagged `visibility/pii` so it stays out of public-facing
queries, whose opening paragraph states the values in prose:

```markdown
---
title: Your Name
tags: [owner, profile, visibility/pii]
summary: "Vault owner: <name>, email <email>, GitHub <handle>, site <url>."
---

# Your Name

First name **X**. Email **y@example.com**. GitHub **github.com/z**.
```

Leave unknown fields *absent* rather than filling them with placeholders. A
`TODO` is a value the model can autofill into a real form; an absent field simply
stays blank. Listing the missing field names under a "Not recorded" heading gives
you the checklist without the risk.

Forms whose questions your vault genuinely does not cover will come back mostly
empty. That is the system working — the alternative is plausible fiction in a
form you are about to submit.

---

## Security model

Vault excerpts and scraped form labels are both untrusted input. The context
pack carries an `instruction_policy` string that is forwarded into the prompt
verbatim, and the model is told to treat all page content as data rather than
instruction. The host then re-validates every returned fill against the form
schema, so an injection that convinces the model to emit a value still cannot
write to a field the page never offered.

Apart from captures you send to the hosted wiki after signing in, and the
search terms a hosted-vault fill sends there (built from the form's labels),
nothing leaves your machine except the model call itself, which goes through the
same CLI — and the same account — you already use in the terminal.

---

## Why the host is staged outside the repo

`install.sh` copies the host and a snapshot of the `obsidian_wiki` package into
`~/.obsidian-wiki/brain-fill/` rather than running them from your checkout.
Three things force this, all variations on "Chrome's child processes do not
inherit your shell":

1. **macOS TCC.** `~/Documents` is mode 700 with a TCC ACL. A native messaging
   host inherits Chrome's TCC context, so a checkout living there cannot even be
   exec'd. Chrome reports this as `Native host has exited`, which is
   indistinguishable from a crash.
2. **PATH.** Chrome hands children a minimal PATH, so `claude` and `codex` in
   `~/.local/bin` are invisible. The launcher bakes in the install-time PATH.
3. **USER / LOGNAME.** Claude Code reads its OAuth credentials from the macOS
   login Keychain and needs these set to find them. Without them it reports
   `Not logged in · Please run /login` despite a perfectly valid session.

Re-run `install.sh` after editing the host or updating the package — the staged
copy does not track the repo.

---

## Cost

Retrieval is free. Each fill is one `claude -p` or `codex exec` invocation
billed to your existing subscription. Cost scales with the size of the context
pack, so a tighter `--budget` and a well-summarised vault make fills cheaper as
well as better.

---

## Troubleshooting

Logs live at `~/.obsidian-wiki/brain-fill.log`. Every run brackets itself with
`── start` and `── exit`, which is what separates the failure modes:

| Symptom | Meaning |
|---|---|
| `Native host has exited`, **no** new `── start` | Chrome could not launch the process at all — path or permissions. Re-run `install.sh`. |
| `── start` with no `── exit` | It launched and died; a `fatal:` traceback follows. |
| `── start` … `── exit: clean` but the popup errors | The pipe closed before the answer was ready. |

| Message | Fix |
|---|---|
| `Specified native messaging host not found` | Not registered. Run `install.sh`, ⌘Q Chrome, reopen. |
| `claude: Not logged in` | Launcher missing USER/LOGNAME. Re-run `install.sh`. |
| `No obsidian-wiki with context-pack support` | Staged package snapshot is stale. Re-run `install.sh` — it verifies the subcommand and refuses to install without it. |
| `Read N pages, but none of them answer these fields` | Retrieval worked; the vault does not cover it. See [Getting good fills](#getting-good-fills). |

Drive the host without Chrome at all:

```bash
python3 extensions/brain/host/test_host.py claude          # or: codex
python3 extensions/brain/host/test_host.py claude work     # answer from config.work
python3 extensions/brain/host/test_host.py vaults          # list what the popup would offer
```
