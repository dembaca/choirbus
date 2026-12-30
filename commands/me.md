---
description: This session's name, home, owner, trusted humans, capabilities, model and version, shown to you only
disable-model-invocation: true
---

In Codex, call `bus_info` and report this session's name, home, owner, and
permissions when those fields are available. If it is off the bus, report
the reason. Keep login links and codes out of this status reply.
The rest of this command applies to Claude Code.

This command is answered by the bus's prompt hook before it reaches you: the person sees the
answer in their terminal, and you never see it (RT-6.58, as `/choirbus:join`, RT-6.34 step 10).
If you read this, the hook did not answer: no `jq` on the host, its settings refused, the hook ran
out of time, or the command was typed without the plugin's name (`/me`), which the hook does not
take: it answers only `/choirbus:me` typed in full.

Run nothing: no tool, no script. Tell the person in one sentence that `/choirbus:me` got no answer
from the bus here (typed as `/me`, it should be typed in full), and that they can type `/choirbus:me`
again in full. If it stays unanswered, the bus's commands need `jq` on the host (no command
answers without it); with `jq` there, `/choirbus:join` says why the bus does not answer, or
they reconnect the server in `/mcp` (the choirbus server, then reconnect). Never point them to
a script or a shell.
