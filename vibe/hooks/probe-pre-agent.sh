#!/bin/sh
# pre_agent probe: logs that a turn began, never the prompt. Answers the person's
# /choirbus-join (RT-6.34 step 10, #532): join.py runs cli/choirbus-login.sh — a waiting
# login's link and code first, the bus line, the NATS login state, and without a server the
# script's own causes with the last start's failure — and this turns its lines into the
# deny's system_message, so the transcript shows them to the person alone; the model never
# sees the prompt, not later either, also after a resume (tests/vibe/test_vibe_join.py).
# `rotate` is refused in one line: Vibe's payload does not say that a person typed the
# prompt, so no nonce proves it and no new host key is asked for. Whatever fails, the
# prompt is refused: the login is the person's, no model answers it. The probe log keeps
# none of the lines.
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
  '/choirbus-join rotate')
    printf '%s\n' '{"decision":"deny","system_message":"Choirbus: Vibe cannot rotate the host key: no proof exists that you typed this. A new host key is /choirbus:join rotate, typed in Claude Code."}'
    ;;
esac
