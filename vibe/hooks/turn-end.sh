#!/bin/sh
# post_agent: before the main agent's turn ends, asks the session's bus server whether
# something waits for the agent (turn_end.py, RT-6.68), as Claude Code's Stop hook and the
# OpenCode and pi plugins do. If so the turn goes on: Vibe gives the server's words to the
# model as a message. Without a server, an answer or Python the turn ends as it would.
# The log notes that the turn ended and what came of it, never the agent's answer.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload post_agent "$payload"
printf '%s' "$payload" | probe_python turn_end.py 2>/dev/null || :
