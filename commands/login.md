---
description: The old name of /choirbus:join (one more release) - this session's join and bus login, shown to you only
argument-hint: "[again]"
disable-model-invocation: true
---

In Codex, follow the `choirbus-join` skill. If it is unavailable in a migrated
installation, call the Choirbus `bus_info` tool. Report whether this session is on
the bus. If `login.dialog` is true, call `join` to open the Codex sign-in prompt.
For an older client, show the device link and code only in your reply to the user.
For a missing or failed MCP server, point to the
[Codex adapter](https://github.com/dembaca/choirbus/blob/main/adapters/codex.md).
The rest of this command applies to Claude Code.

`/choirbus:login` is the old name of `/choirbus:join`, kept for one release. Both are answered
by the bus's prompt hook before they reach you: the person sees the join and the login in
their terminal, and you never see them (ADR-028, RT-6.34 step 10). If you read this, the hook
did not answer: no `jq` on the host, its settings refused (the session start said why),
the hook ran out of time, an argument other than `again`, or the command typed without the
plugin's name (`/join`), which the hook does not take: it answers only `/choirbus:join`
typed in full. With no MCP server running the hook still answers: it says whether CB_JOIN_URL is set and why
the server is not there and how to start it without a new session.

Run nothing: no tool, no script, no bus tool that shows the login. Tell the person in one
sentence that the command got no answer from the bus here (typed without the plugin's name,
it should be typed in full as `/choirbus:join`), and that they can type `/choirbus:join` in
full, or, where the session start said the server is not there, reconnect it in `/mcp` (the
choirbus server, then reconnect) and type it then. Never point them to a script or a shell:
without this session's server none signs in (#1302). Never ask for, repeat or post a login link or code.
