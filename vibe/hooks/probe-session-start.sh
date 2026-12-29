#!/bin/sh
# session_start probe: logs the payload (source: startup | resume | clear | fork).
# Later: show a waiting NATS login (link and code, once) and rebind the
# server to the new session id after /clear or /resume, as the Claude Code
# plugin's session-start-link.sh and rebind_session do.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload session_start "$payload"
