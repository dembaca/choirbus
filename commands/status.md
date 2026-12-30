---
description: This session's connection, console and fingerprint, login, ask mode, pin and signing keys and warnings, shown to you only
disable-model-invocation: true
---

In Codex, call `bus_info` and summarize the connection, login state,
settings and relevant warnings for this session. Keep login links and codes
out of this status reply.
The rest of this command applies to Claude Code.

This command is answered by the bus's prompt hook before it reaches you: the person sees the
answer in their terminal, and you never see it (RT-6.58, as `/choirbus:join`, RT-6.34 step 10).
If you read this, the hook did not answer: no `jq` on the host, its settings refused, the hook ran
out of time, or the command was typed without the plugin's name (`/status`), which the hook does
not take: it answers only `/choirbus:status` typed in full.

Run nothing: no tool, no script. Tell the person in one sentence that `/choirbus:status` got no
answer from the bus here (typed as `/status`, it should be typed in full), and that they can type `/choirbus:status`
again in full. If it stays unanswered, the bus's commands need `jq` on the host (no command
answers without it); with `jq` there, `/choirbus:join` says why the bus does not answer, or
they reconnect the server in `/mcp` (the choirbus server, then reconnect). Never point them to
a script or a shell.
