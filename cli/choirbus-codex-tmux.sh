#!/usr/bin/env bash
# tmux status job. Only the numeric pane handle enters the shell command.
set -uo pipefail
[[ "${1:-}" =~ ^%[0-9]+$ ]] || exit 0
title="$(tmux display-message -p -t "$1" '#{pane_title}' 2>/dev/null)" || exit 0
uuid='[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-'
if [[ "$title" =~ ^${uuid}[0-9a-f]{12}$ ]]; then
  prefix=$title
elif [[ "$title" =~ ^${uuid}[0-9a-f]{5}\.\.\.$ ]]; then
  prefix=${title%...}
else
  exit 0
fi

dir="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=choirbus-lib.sh
CB_ENV_QUIET=1 CB_ENV_DEFER=1 source "$dir/choirbus-lib.sh"
state="$(cb_state_dir)" || exit 0
shopt -s nullglob
files=("$state/status-codex-$prefix"*.json)
(( ${#files[@]} == 1 )) || exit 0
# shellcheck source=choirbus-render-status.sh
source "$dir/choirbus-render-status.sh"
cb_render_status "${files[0]}" "" "" 'ask Codex to join'
