---
description: This session's join and bus login, shown to you only - the sign-in dialog where it can open, the console, the home, the owner, the login's state, a waiting approval's link and code, a new approval (again), or a new host key for this console on this machine (rotate)
argument-hint: "[again|rotate]"
disable-model-invocation: true
---

When the bus's prompt hook added that the bus offers its sign-in dialog, call the tool `join`
once, with no arguments, and tell the person its outcome in one sentence: the harness shows them
the dialog, you never see its link (ADR-040, RT-6.34 step 3). Otherwise:

This command is answered by the bus's prompt hook before it reaches you: the person sees
the join and the login in their terminal, and you never see them (ADR-028, RT-6.34 step 10).
If you read this, the hook did not answer: no `jq` on the host, its settings refused (the session start said why),
the hook ran out of time, an argument other than `again` or `rotate`, or the command typed without the
plugin's name (`/join`), which the hook does not take: it answers only `/choirbus:join`
typed in full. With no MCP server running the hook still answers: it says whether CB_JOIN_URL is set and why
the server is not there and how to start it without a new session.

Run nothing: no tool, no script, no bus tool that shows the login. Tell the person in one
sentence that `/choirbus:join` got no answer from the bus here (typed as `/join`, it should
be typed in full), and that they can run
`choirbus-login.sh` (with `again` for a new approval) in their own shell, from the folder
`cli/` beside this plugin. A new host key only comes from `/choirbus:join rotate` typed by the person, for this console only (a
copied key needs a rotate in every console's session on the machine: the store keeps the old shared key),
answered by the hook: the script makes none (RT-6.34 step 10). Never ask for, repeat or post a login link or code.
