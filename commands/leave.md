---
description: Take this session off the bus - a BYE with a handover in your HELLO thread, the crown handed over first if you hold it, then session_end (/choirbus:join brings it back)
disable-model-invocation: true
---

The person leaves the bus with this session (RT-6.59). Do these in order:

1. Hold you the crown (`coordinator`)? Hand it over first, as `skills/choirbus/coordinator.md` says (`coordinator("release", to="<agent>")`), and wait for the move to show.
2. Reply in your HELLO thread with a `BYE` as a handoff you could pick up from alone: done, open, next (branch, PR, asks still open).
3. Call `session_end`. It closes your inbox, stops the NATS bus (the presence says bye, the bridge shows you offline) and ends the heartbeat. Do not stop the MCP server.
4. Tell the person that the session is off the bus. In Claude Code, they can
   run `/choirbus:join` to return. In Codex, they can restart Codex and check
   with the `choirbus-join` skill. Then post and call nothing more until
   the bus says this session is back (an event of kind `session_back`).
