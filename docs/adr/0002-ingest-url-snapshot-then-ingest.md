---
status: accepted
---

# `/ingest-url` should snapshot to `_raw/` then ingest as a file

Live URLs change and disappear, so a page whose only distill provenance is `url:` in `sources:` is not lastingly verifiable. A later change should fetch the page, write markdown under `_raw/` (then `_raw/_archived/` as today), and run normal file ingest so **`snapshots:`** can point at that file. `sources:` may still record `url:` as origin. Out of scope for ADR 0001 (optional `snapshots:`, do not rewrite `sources:`).

**Landed as `obsidian-wiki sources save`.** The skill fetches and writes the page as before, then hands the fetched text to the command, which writes `_raw/_archived/web-<slug>-<date>.md`, sets `snapshots:` on the pages, and records the copy on the `url:` manifest entry. The copy goes straight to `_raw/_archived/` rather than through `_raw/` and a second ingest, because the page is already written when it is saved. The saved copy is also the baseline `sources compare` diffs a later fetch against. The command never goes online.
