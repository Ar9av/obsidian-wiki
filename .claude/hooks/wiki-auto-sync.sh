#!/usr/bin/env bash
# Keeps the vault in step with its git remote while Claude Code works in it.
#
# SessionStart: commit, pull and push before the agent reads anything, so
#               notes other machines and agents pushed are already here.
# Stop:         the same after every turn, in the background, so what the turn
#               and its hooks wrote (captures in _raw/, memory updates) goes out.
#
# Notes merge by the wiki's rules (obsidian_wiki/merge.py); edits that still
# collide are kept as <note>.sync-conflict-<host>-<time>.md. Runs on one vault
# at a time (a lock), so turns that end together queue instead of racing.
#
# Does nothing unless the vault has a git remote (`obsidian-wiki sync-setup`)
# and OBSIDIAN_AUTO_SYNC is not 0/false/off/no. Never fails the session:
# details go to <vault>/.git/obsidian-wiki-sync.log.

EVENT=$(python3 -c 'import json, sys; print(json.load(sys.stdin).get("hook_event_name", ""))' 2>/dev/null || true)

if command -v obsidian-wiki >/dev/null 2>&1; then
  runner=(obsidian-wiki)
elif command -v python3 >/dev/null 2>&1 && python3 -c "import obsidian_wiki" >/dev/null 2>&1; then
  runner=(python3 -m obsidian_wiki.cli)
else
  exit 0
fi

if [[ "$EVENT" == "Stop" ]]; then
  nohup "${runner[@]}" sync --hook >/dev/null 2>&1 &
else
  # In the foreground, under Claude Code's hook timeout: if another sync holds the vault, skip after
  # 20 s (the turn's Stop sync catches up). A run killed mid-way is undone by the next one.
  "${runner[@]}" sync --hook --wait 20 >/dev/null 2>&1 || true
fi
exit 0
