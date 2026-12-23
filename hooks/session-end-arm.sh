#!/usr/bin/env bash
# SessionEnd hook (RT-6.60): before `/clear`, an in-session `/resume` or `/branch` (which ends with
# the reason `resume` too) gives the conversation a new session id, this one still finds its MCP
# server under the old id (cb_bus_file) and arms it (POST /v1/rebind/arm, with the reason): one
# `mcp_tool` hook may then hand the server the new id, once. After `clear` that is the SessionStart
# hook that follows, within 30 s; after `resume` the next prompt's, whenever it comes. Without that
# arming the hidden tool `rebind_session` moves no server a hook has found before, so nothing but
# this session's own hooks can move it. Any other reason (exit, logout) arms nothing.
# Fails open: no server, no jq, no answer: exit 0.
set -uo pipefail

# shellcheck source=../cli/choirbus-lib.sh
CB_ENV_QUIET=1 CB_ENV_DEFER=1 source "$(cd "$(dirname "$0")/../cli" && pwd)/choirbus-lib.sh"
cb_read_hook_input
command -v jq >/dev/null 2>&1 || exit 0
reason="$(jq -r '.reason // empty | strings' <<<"$CB_HOOK_INPUT" 2>/dev/null || true)"
case "$reason" in
  clear|resume) ;;
  *) exit 0 ;;
esac
# SessionEnd has 1.5 s by default; one call, at most 1 s.
CB_BUS_MAX_TIME=1 cb_bus POST /v1/rebind/arm "{\"reason\":\"${reason}\"}" >/dev/null 2>&1 || true
exit 0
