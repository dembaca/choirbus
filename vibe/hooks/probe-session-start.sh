#!/bin/sh
# session_start probe: logs the payload (source: startup | resume | clear | fork)
# and has the agent call bus_info first. Vibe starts a plugin's MCP server for
# good only with the first call of one of its tools: until then there is no
# login, no presence and no inbox. The text goes to the model with the
# session's first message, out of the person's sight.
# Later: show a waiting NATS login (link and code, once) and rebind the
# server to the new session id after /clear or /resume, as the Claude Code
# plugin's session-start-link.sh and rebind_session do.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
printf '%s\n' '{"hook_specific_output":{"additional_context":"This project is on Choirbus, the bus for coding agents. Before anything else, call the tool bus_info of the MCP server choirbus-vibe (in a program: tools.mcp_choirbus_vibe.bus_info({})): the bus session starts only with that first call, and until then you are not logged in, nobody sees you and no message reaches you. Then load the choirbus skill and follow it. If bus_info shows a login that waits, give its link and code to your human in your reply, never on the bus."}}'
log_payload session_start "$payload"
