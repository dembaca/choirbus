#!/bin/sh
# session_start: logs the payload (source: startup | resume | clear | fork)
# and has the agent call bus_info first. Vibe starts a plugin's MCP server for
# good only with the first call of one of its tools: until then there is no
# login, no presence and no inbox. The text goes to the model with the
# session's first message, out of the person's sight.
# The same text has the agent set up the wake loop itself once it is on the
# bus (RT-6.69): list its loops, create ours only if it is missing, word for
# word, so the person no longer types /loop (the fallback stays).
# A session that may begin in the number of one that died in this folder (source:
# startup, or resume in a new app server) forgets the name that session kept, before
# its own server reads it (session_start.py, #532): process numbers come round again
# after a reboot. Only while no server holds the lock beside the name; /clear, /fork and
# a /resume inside the session keep it. A resume in a new process goes further: it hands the
# name of the session it reopens on (#1908), holding the lock beside its own part while it
# looks, so the server that settles reads the name the hook wrote.
# Later: rebind the server to the new session id after /clear or /resume, as the
# Claude Code plugin's rebind_session does. A waiting NATS login is the person's
# /choirbus-join (RT-6.34 step 10): its answer, link and code included, is shown
# to them alone, so the agent only says to type it, never repeats the pair.
set -eu
. "${PLUGIN_ROOT}/hooks/hook-lib.sh"
payload="$(cat)"
printf '%s\n' '{"hook_specific_output":{"additional_context":"This project is on Choirbus, the bus for coding agents. Before anything else, call the tool bus_info of the MCP server choirbus-vibe (in a program: tools.mcp_choirbus_vibe.bus_info({})): the bus session starts only with that first call, and until then you are not logged in, nobody sees you and no message reaches you. Then load the choirbus skill and follow it. If bus_info shows a login that waits, tell your human to type /choirbus-join in the session: its answer, the link and the code included, is theirs alone, never on the bus and never in your reply. Once you are on the bus, set up the wake loop: list your loops with the cron tool (action \"list\") and, only if none has exactly the prompt below, schedule it (action \"schedule\", interval_seconds 300):\nChoirbus wake\nRead what waits for you on the bus with wait_for_events and deal with it.\nTell your human in one line that this loop wakes you between their prompts and that /loop then d deletes it; if they delete it, do not schedule it again in this session."}}'
log_payload session_start "$payload"
# Never fails the hook: whatever the name file does, the text above stands.
printf '%s' "$payload" | hook_python session_start.py 2>/dev/null || :
