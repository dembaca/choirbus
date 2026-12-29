#!/bin/sh
# pre_agent probe: logs that a turn began, never the prompt. Answers the person's
# /choirbus-join (RT-6.34 step 10, #532): join.py builds the lines — the session's bus
# line, the NATS login state, a waiting login's link and code — and this turns them into
# the deny's system_message, so the transcript shows them to the person alone; the model
# never sees the prompt, not later either, also after a resume (tests/vibe/test_vibe_join.py).
# Whatever fails, the prompt is refused: the login is the person's, no model answers it.
# The probe log keeps none of the lines.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
log_payload pre_agent "$payload"
prompt="$(json_field "$payload" prompt)"
case "$prompt" in
  /choirbus-join|'/choirbus-join again')
    if out="$(printf '%s' "$payload" | probe_python join.py 2>/dev/null)" \
      && [ -n "$out" ] \
      && answer="$(json_say decision deny system_message "$out")"; then
      printf '%s\n' "$answer"
    else
      printf '%s\n' '{"decision":"deny","system_message":"Choirbus: /choirbus-join could not read the login state; try it again."}'
    fi
    ;;
esac
