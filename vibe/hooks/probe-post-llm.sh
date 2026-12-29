#!/bin/sh
# post_llm probe: logs each model response's usage (input, output, cached,
# reasoning), never its text or tool calls — the data the token usage split of arc42 6.9
# (task work, bus overhead, coordination) is built from, as the OpenCode
# plugin's usage.ts and the pi extension do per turn.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload post_llm "$payload"
