#!/bin/sh
# notification probe: logs approval_requested, question_asked, turn_completed
# and turn_failed. Later: approval_requested tells the session's MCP server
# that a permission prompt waits, as the Claude Code PermissionRequest hook
# does (the human can then be asked on the bus).
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload notification "$payload"
