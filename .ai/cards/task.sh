#!/usr/bin/env bash
# Open a temporary card for one issue in the rightmost column (see card_slot in lib.sh):
#   .ai/cards/task.sh yazar|testci <issue-number> <opus|sonnet> [short-branch-name]
# Worktree ~/projects/kadem-wt-<issue>, branch <issue>-<short-name> from origin/main (created on first use).
# If ~/.config/kadem/anthropic_api_key exists (owner's key, chmod 600, never in the repo), the card bills that
# API key through apiKeyHelper instead of the subscription; the key itself is never on the command line.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
role=$1 issue=$2 model=$3 short=${4:-task}
source "$SURFACES"
wt=/Users/msgenan/projects/kadem-wt-$issue
git -C "$REPO" fetch -q origin
[ -d "$wt" ] || git -C "$REPO" worktree add -q --no-track -b "$issue-$short" "$wt" origin/main
prompt="Sen Kadem $role kartısın, görev issue #$issue. Önce $REPO/.ai/cards/ortak.md, sonra $REPO/.ai/cards/$role.md oku ve başla. Yöneticin $YONETICI (raporu oraya: cmux agent message $YONETICI --from $role-$issue ...)."
keyfile=$HOME/.config/kadem/anthropic_api_key
extra=""
[ -s "$keyfile" ] && extra="--settings '{\"apiKeyHelper\":\"cat $keyfile\"}'"
read -r slot_dir slot_ref < <(card_slot)
surface=$(open_card "$slot_dir" "$slot_ref" "$wt" "$role-$issue" "$model" - "$prompt" "$extra")
[ -n "$extra" ] && echo "$role-$issue bills the API key in $keyfile"
echo "$role-$issue -> $surface ($wt)"
wait_started "$surface"
