#!/usr/bin/env bash
set -euo pipefail

# Sweep expired `_raw/` drafts — meant for cron / launchd / a systemd timer.
# Moves unpromoted notes whose frontmatter `expires:` date has passed into
# `_raw/_expired/`. Set RAW_EXPIRE_DELETE=1 to delete them instead.
# The vault is resolved like any CLI call (CWD .env, then the global config);
# set OBSIDIAN_VAULT_PATH to override.
#
#   0 3 * * * /bin/bash /path/to/obsidian-wiki/scripts/raw-expire.sh >> /tmp/obsidian-wiki-raw-expire.log 2>&1

args=(raw-expire --apply)
[[ "${RAW_EXPIRE_DELETE:-0}" == "1" ]] && args+=(--delete)
[[ -n "${OBSIDIAN_VAULT_PATH:-}" ]] && args+=(--vault "$OBSIDIAN_VAULT_PATH")
exec obsidian-wiki "${args[@]}"
