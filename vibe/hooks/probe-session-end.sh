#!/bin/sh
# session_end probe: logs the reason (exit | clear | other).
# Later: arm the server under the old session id, as session-end-arm.sh does.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload session_end "$payload"
