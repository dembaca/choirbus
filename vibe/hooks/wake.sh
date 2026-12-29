#!/bin/sh
# pre_agent: a pass of the wake loop the person set up with Vibe's /loop (vibe/README.md). Asks the
# session's bus server whether something waits (wake.py, RT-6.69); if nothing does, the prompt is
# refused before the model sees it, so an empty pass costs no request.
#
# Only that loop's prompt, word for word, is ever refused; every other prompt goes through unasked.
# Vibe hands over what json.dumps wrote: a quote inside a value is escaped, so a prompt that only
# holds these words, even as JSON, does not match.
# In doubt (no server, no answer, no Python, any failure) the loop's prompt is refused too, and
# the next pass asks again.
payload="$(cat)"
case "$payload" in
  *'"prompt": "Choirbus wake\nRead what waits for you on the bus with wait_for_events and deal with it."'*) ;;
  *) exit 0 ;;
esac
came="$({ . "${PLUGIN_ROOT}/hooks/probe-lib.sh" && printf '%s' "$payload" | probe_python wake.py; } 2>/dev/null)"
[ "$came" = wake ] && exit 0
printf '{"decision":"deny","reason":"Choirbus: no reason to wake the agent; the next pass of the loop asks again."}\n'
