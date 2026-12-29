#!/bin/sh
# pre_agent probe: logs that a turn began, never the prompt. Answers /choirbus-join in the terminal
# alone, before the model sees it: pre_agent deny blocks the message, and
# the system_message shows in the transcript — the mechanism Claude Code's
# prompt hook uses for /choirbus:join.
# Later: the line comes from the session's MCP server (join state, waiting
# login link and code), not this placeholder.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload pre_agent "$payload"
prompt="$(json_field "$payload" prompt)"
case "$prompt" in
  /choirbus-join*)
    printf '{"decision":"deny","system_message":"choirbus-vibe probe: /choirbus-join answered here, the model never sees it. Server API wiring comes next."}\n'
    ;;
esac
