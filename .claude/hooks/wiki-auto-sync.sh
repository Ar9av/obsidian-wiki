#!/usr/bin/env bash
# Stop hook: commit, pull and push the vault after every turn, in the
# background, so what the turn and its hooks wrote (captures in _raw/, memory
# updates) goes out and what others pushed comes in. The pull at session start
# runs inside wiki-session-recap.sh, before the recap reads memory.
#
# Notes merge by the wiki's rules (obsidian_wiki/merge.py); edits that still
# collide are kept as <note>.sync-conflict-<host>-<time>.md. Runs on one vault
# at a time (a lock), so turns that end together queue instead of racing.
#
# Does nothing unless the vault has a git remote (`obsidian-wiki sync-setup`)
# and OBSIDIAN_AUTO_SYNC is not 0/false/off/no. Never fails the session:
# details go to <vault>/.git/obsidian-wiki-sync.log.

if command -v obsidian-wiki >/dev/null 2>&1; then
  runner=(obsidian-wiki)
elif command -v python3 >/dev/null 2>&1 && python3 -c "import obsidian_wiki" >/dev/null 2>&1; then
  runner=(python3 -m obsidian_wiki.cli)
else
  exit 0
fi

nohup "${runner[@]}" sync --hook >/dev/null 2>&1 &
exit 0
