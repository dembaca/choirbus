#!/bin/sh
# post_agent probe: logs that a turn ended, never its answer. When the marker file
# $PLUGIN_DATA/probe/drain exists, it takes the marker away and denies the turn's end,
# so once per marker (one it cannot remove denies nothing): Vibe
# injects the reason as a retry user message, the mechanism the OpenCode and
# pi plugins use for the turn-end drain and the IDLE sign-off request.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload post_agent "$payload"
if rm "${PLUGIN_DATA:-${TMPDIR:-/tmp}}/probe/drain" 2>/dev/null; then
  printf '{"decision":"deny","reason":"choirbus-vibe probe drain: the post_agent hook denied this turn end, so this line reached you as a retry message. Reply with one short line confirming it works, nothing else."}\n'
fi
