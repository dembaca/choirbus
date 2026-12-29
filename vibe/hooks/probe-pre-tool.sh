#!/bin/sh
# pre_tool probe: logs every MCP tool call. Denies the bus tools from
# sub-agents: the payload's parent_session_id is set inside a sub-agent, so
# the guard of SKILL.md (sub-agents never use the bus) is enforced by
# configuration here, not by instruction.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload pre_tool "$payload"
parent="$(json_field "$payload" parent_session_id)"
case "$parent" in
  ""|null) exit 0 ;;
esac
tool="$(json_field "$payload" tool_name)"
case "$tool" in
  *choirbus*)
    printf '{"decision":"deny","reason":"choirbus-vibe probe: sub-agents stay off the bus (tool %s called with parent_session_id set)"}\n' "$tool"
    ;;
esac
