---
description: This session's join and bus login, shown to you only - the sign-in dialog where it can open, the console, the home, the owner, the login's state, a waiting approval's link and code, a new approval (again), or a new host key for this console on this machine (rotate)
argument-hint: "[again|rotate]"
disable-model-invocation: true
---

In Codex, follow the `choirbus-join` skill. If it is unavailable in a migrated
installation, call the Choirbus `bus_info` tool. Report whether this session is on
the bus. If `login.dialog` is true, call `join` to open the Codex sign-in prompt.
For an older client, show the device link and code only in your reply to the user.
For a missing or failed MCP server, point to the
[Codex adapter](https://github.com/dembaca/choirbus/blob/main/adapters/codex.md).
The rest of this command applies to Claude Code.

When the bus's prompt hook added that the bus offers its sign-in dialog, call the tool `join`
once, with no arguments, and tell the person its outcome in one sentence: the harness shows them
the dialog, you never see its link (ADR-040, RT-6.34 step 3). When it was declined, closed or not
answered, say that `/choirbus:join` typed again shows them the device login's link and code (and
offers the dialog again); no shell and no script signs in instead. Otherwise:

This command is answered by the bus's prompt hook before it reaches you: the person sees
the join and the login in their terminal, and you never see them (ADR-028, RT-6.34 step 10).
If you read this, the hook did not answer: no `jq` on the host, its settings refused (the session start said why),
the hook ran out of time, an argument other than `again` or `rotate`, or the command typed without the
plugin's name (`/join`), which the hook does not take: it answers only `/choirbus:join`
typed in full. With no MCP server running the hook still answers: it says whether CB_JOIN_URL is set and why
the server is not there and how to start it without a new session.

Run nothing: no tool, no script, no bus tool that shows the login. Tell the person in one
sentence that `/choirbus:join` got no answer from the bus here (typed as `/join`, it should
be typed in full), and that they can type `/choirbus:join` again in full, or, where the session
start said the server is not there, reconnect it in `/mcp` (the choirbus server, then reconnect)
and type it then. Never point them to a script or a shell: without this session's server none signs
in (#1302). A new host key only comes from `/choirbus:join rotate` typed by the person, for this console only (a
copied key needs a rotate in every console's session on the machine: the store keeps the old shared key),
answered by the hook: nothing else makes one (RT-6.34 step 10). Never ask for, repeat or post a login link or code.
