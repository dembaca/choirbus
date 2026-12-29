#!/bin/sh
# pre_tool probe: logs every MCP tool call's name. Denies the bus tools from
# sub-agents: the payload's parent_session_id is set inside a sub-agent, so
# the guard of SKILL.md (sub-agents never use the bus) is enforced by
# configuration here, not by instruction. Both names are the payload's own
# fields, never ones inside the tool's arguments; a payload that cannot be
# read is refused. The answer comes before the log.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
if ! parent="$(json_field "$payload" parent_session_id)" \
  || ! tool="$(json_field "$payload" tool_name)"; then
  printf '{"decision":"deny","reason":"choirbus-vibe probe: the sub-agent guard could not read this call (no Python?); tell your human to run the plugin install again"}\n'
  exit 0
fi
if [ -n "$parent" ]; then
  case "$tool" in
    *choirbus*)
      json_say decision deny reason "choirbus-vibe probe: sub-agents stay off the bus (tool $tool called with parent_session_id set)"
      ;;
  esac
fi
log_payload pre_tool "$payload"
