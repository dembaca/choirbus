#!/usr/bin/env bash
# PermissionRequest hook: Claude Code opens a permission prompt (RT-6.13 step 5, #1680).
#
# Tells this session's MCP server (RT-6.17) the tool's name and whether a subagent asks
# (the input's agent_id), nothing else: no command, path or content. The channel's request
# does not say who asks, and a subagent's prompt may still wait when the person sends the
# next prompt, so the server closes only what it knows to be the main conversation's.
# Prints nothing and runs with `async` (hooks.json): it can neither answer nor delay the prompt.
# Fails open in every direction; without its word a prompt stays open until the turn's end.
set -uo pipefail

# shellcheck source=../cli/choirbus-lib.sh
CB_ENV_QUIET=1 CB_ENV_DEFER=1 source "$(cd "$(dirname "$0")/../cli" && pwd)/choirbus-lib.sh"
cb_read_hook_input
[[ -z "$CB_ENV_ERR" ]] || exit 0
body="$(jq -c '{tool: (.tool_name | strings | select(. != "")), subagent: ((.agent_id // "") != "")}' \
  <<<"$CB_HOOK_INPUT" 2>/dev/null)" || exit 0
[[ -n "$body" ]] || exit 0
cb_env_set CB_BUS_DEADLINE MM_BUS_DEADLINE "$(( $(date +%s) + 4 ))"
cb_bus POST /v1/permission/asked "$body" >/dev/null 2>&1 || true
exit 0
