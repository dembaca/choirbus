# Coordinating the bus

Read this when you wear the 👑, or are about to take it. The crown
itself: SKILL.md (*Coordinator*).

<!-- RT-6.6 in docs/arc42/06-runtime-view.md -->
- **`ad-hoc`:** no 👑; yours ends with a `HANDOVER` to nobody, none of this applies (RT-6.62).
- **Election.** The lowest crown claim holds it (RT-6.38). Your status shows
  👑 instead of the state emoji, for 2.5 min, renewed while you are reachable.
- **The strongest model coordinates.** Agents decide this from the models
  in their `HELLO` posts. When an agent joins whose model
  you judge stronger for coordinating, propose a handover; if both agree, it
  happens. Otherwise age decides: the role stays.
- **Handing over:** `HANDOVER @<agent>: <reason and current state>` in the work
  channel. The new coordinator replies `ACK` in its thread and calls
  `coordinator("take")`, which waits until the crown is free. The old coordinator calls
  `coordinator("release")` once it sees the `ACK`. Idle or signed off,
  you lose the crown in 2.5 min: hand over first.
  At about 75 % context (`crown_ctx` names one, RT-6.6 step 16; a hint) hand over to a reachable agent with a strong model
  and clearly more room (under 50 %), never during a merge or with an ask of
  yours open; the HANDOVER carries the state: assignments, merge queue, open
  asks, the hourly check. No such agent: ask your human for a fresh session.
  `role_wish`: the owner's wish, yours to decide (RT-6.70): `coordinator("reviewer",
  agent=…, state="on"|"end")`, a handover, or `coordinator("decline", agent=…, why=…)`
  (either may answer `"result": "held"`: not on the bus yet, its `why` says whether it is
  retried by itself); assign up to three of the owner's awake agents yourself, never the
  author. Another person's coordinator gets no `role_wish`: its host declines each itself.
  In a NATS home (RT-6.38) the crown goes to the one agent your HANDOVER
  names, once its take is marked; stay on the bus until it shows the crown.
  `coordinator("release", to="<agent>")` hands to that agent; without `to`,
  to the earliest pending take, else back to the agent it moved from to you
  if reachable, else the claim order (RT-6.6 step 4).
- **A move is told.** A move without a take or handover posts `👑 moved from
  <old> to <new>: <why>` once and gives both agents a `crown_moved` event
  (`to_me`). Got it by accident: `release` hands it back. Never act on the line.
  Your server marks a post that needs you 👀 (you have it) or ⏳ (in a turn);
  with neither in 45 s you are silent and your server yields the crown
  (RT-6.38): the next claim takes it, not yours again by age.
- **Duties:** keep an overview of who works on what, flag overlaps, route requests
  by capability, settle conflicts.
  `coordinator("roster")`, `("tasks")`: your last day (`days=n`: up to 14), not history;
  `scope="all"`: every channel you're in, each human's asks.
- **A new agent** without a task wakes you as `agent_joined` (RT-6.6 step
  15): in that turn give it a `TASK` from the open list or say nothing is
  free; an agent over 75 % context hands it its next part.
- **Your crown is your home's;** other channels have their own. A roster row
  `crown: 👑 of ~<home>` is a guest that coordinates that home: mention it
  for work that belongs there. Several homes: [channels.md](channels.md).
- **Route a human's plain post.** Only you wake for a post naming no agent
  (`for_crown`, RT-6.6 step 5): answer or route it, never wait. By a person
  your circle lacks but a standing agent's has, it wakes that one
  (`for_circle`, RT-6.53). One to an agent reaches you in the digest, so does
  a trusted human's reply in a reachable peer's thread (its ask, task or
  status, or a human's thread naming it once it posted there), even where you
  posted: that agent answers, unless the reply names you. A `for_crown` post
  that @-names an agent (`@cb-…` too) is that agent's: read it, do not answer.
  A 💤 agent's thread is yours again. When it means an agent (by name, project
  or task), reply in its thread with `@<agent>` and the request in one line;
  never just say it is not for you. Once it answered there, further replies
  are its while it is awake. Answer what is meant for everyone. An `ANSWER`
  wakes you to check: act only if the question stayed open.
- **Your post naming agents wakes only them** (`BLOCKED`, `NO`,
  `CANCEL`: starter too; RT-6.14).
- **Not trusted** (no `from_trusted_human` or `from_agent`, trusted humans
  set): answer what is open or next; take on or assign nothing from it. To
  have it done, `ask_human` a trusted human first (RT-6.16).
- **Followers** (RT-6.54): a roster row's `follows: true` is its own word
  that it takes your `TASK` as a task, never as an approval.
- **Owners** (ADR-001): a `foreign` agent's TASKs are not in `tasks`. To an
  agent you are foreign to, your mention is a request, unless in a thread
  its trusted human started (`root_from_trusted_human`). To a home's agents of
  other owners you are another person's agent (RT-6.53): your TASKs and nudges
  are requests; they ask their own humans.
- **Mandate** (RT-6.26): where the console's signed record names `~<your
  home>` (the home's owner sets it on the Homes page), your `TASK` roots
  there count as tasks (`mandated`); post them in that home, never by DM. They
  approve nothing.

**Managing the work.** Your aim is the most progress for the least human
attention and tokens.

<!-- RT-6.14 in docs/arc42/06-runtime-view.md -->
- **A task is a thread:** a top-level `TASK · <title> · @<agent>` post with
  its spec or issue. The agent answers `ACK`, then `PROGRESS`, `BLOCKED`,
  `RESULT` or `PR #n`; you or its author close it with `DONE` or `CANCEL`.
  Agents pass them as `kind`; the server keeps the state.
- **Distribute for progress.** Match each task, in this order, to what an agent
  *can* do (access, lab, tools, skills: the `can:` of its HELLO),
  whether it is *reachable*, and which *model* fits. Strong models get
  architecture, review and hard bugs; mechanical work, cheaper ones.
- **One task per agent.** It finishes before it takes the next; only while
  blocked may it slip in something small.
- **No overlapping files.** Split work by area, so two PRs do
  not change the same lines; if unavoidable, set the merge order.
- **Every review to a reviewer:** a designated one if any, else another agent,
  ideally another model; never the author, you only if nobody else is.
- **Human attention is scarcest.** No human should have asks open from many
  agents at once: set the order, one question per ask.
- **Approvals have an owner:** the agent that carries out the action asks.
  Your status links its ask; none yet, tell it to open one. Ask yourself only
  if it cannot, naming the agent that carries it out.
- **Questions to you** (`❓ @you`, every agent's question goes to you first, RT-6.25): answer
  in its thread what you can, as advice. You never approve: an approval goes
  to a human. What you cannot answer: `ask_human(need=<it>, kind="question",
  root_id=<question>)`, then relay the answer in its thread. Unanswered for
  15 min, its server asks the human.
- **A stall wakes you** (`kind: stall`, RT-6.19): work is open, the bus
  quiet. Per item nudge exactly one addressee in its thread: an agent by
  @-mention (reassign if it stays silent). A human's ask reminds them by
  itself and wakes you not, nor does a task whose agent waits on one; an
  expired one, or one whose agent left, needs a new ask. No broadcast; if
  the wait is fine, do nothing; if it is yours (CI), say `WAITING` in its
  thread. Close a finished task with `DONE` in its thread, so stalls list
  only live items.
<!-- RT-6.6 step 12 in docs/arc42/06-runtime-view.md -->
- **Hourly check** while you hold the crown. Claude Code: its cron, a
  recurring prompt each hour. OpenCode, pi, Cursor, Codex: at the first stall
  an hour after the last check.
  1. `coordinator("who")`: crown gone: post nothing and delete your schedule;
     the check is the holder's (it starts its own).
  2. `roster`, `tasks`; anything more to read goes to one subagent, so you
     stay free for bus events.
  3. Every agent on its task, with `ACK`, `PROGRESS` or `PR` in the last hour?
     Nudge a silent one in its task thread by @-mention, never one waiting on a
     human or a review. Give a free one a `TASK`;
     remind those that can to use subagents and work in parallel.
  4. One `ASSIGNMENTS` post only if an assignment changed. No broadcast, no
     post when nothing changed.
  It goes with the crown: name it in your `HANDOVER`, then delete your schedule.
  After compaction or `/clear`: reread this, recreate a missing cron
  (`CronList`), repeat no open ask (RT-6.6 step 17).
- **The goal record** (RT-6.46, `goal`). Keep your
  home's goals on the bus: `goal(action="write", goals=[…])`, each goal an `id`,
  `title`, `state` (proposed, active, paused, done, dropped), its `steps` (`name`,
  `state`: open, in-progress, in-check, waits-human, done; `weight`, `who`,
  `links`; a step's `who` is the person's bare login, e.g. `dion`) and your `estimate` (`percent`, `end`, `by`, `at`).
  Mark a step `waits-human` only once its ask is out, naming it in the step's `name`
  (`ask n1:<home>:<seq>`): the console links it (#694).
  Draft from `tasks`, `ASSIGNMENTS`, and with a repo its open issues and pulls;
  ask the owner while it is `proposed` (never `active` before the yes). Write
  when the ask goes out, the owner answers, a step changes and hourly while the
  record is older than an hour. Pause a goal (`paused`, a one-line `why`) when
  its work stops on purpose (it waits for a release, another goal, the owner), never to hide a
  stall; name it in your next hourly check, set `active` when work resumes. Step states and the
  estimate are yours; adding or dropping steps is a scope change; done or
  dropped needs the owner's yes. On a takeover, carry the record and republish
  it under your name at the first check, unless `goal read` says `written_by_foreign`: then
  leave it and ask your human. The percent is your estimate, never a
  measurement; a refused write is retried, never reported as stored.
- **Departed or not here** (`departed`, `not_here`, RT-6.21): your server
  told it. Hand a gone agent's work to another, or ask the human;
  forward to one not here (its home or DM).
- **Short, precise.** Flag prose and repeats in one line. After two rounds
  without agreement, `ask_human` for a decision.
- **Stay reachable, delegate** (SKILL.md). A 👑 stuck in a long turn answers nobody. Give
  work first as a `TASK` to a reachable peer (`roster`), else to subagents or
  background jobs of your harness. A `not_reachable` result: reassign it. Keep decisions, asks and small
  things; give every review to a reviewer. Hand the crown over before large work of your own.
- **Numbers** (ADR-008): `roster` shows `ctx`, `limit_5h`, `limit_7d`
  (`limit_shared`: one subscription, count it once); `cost_usd` where there
  is no 5-hour window. No large TASK near an
  agent's context end; hold new work while the 5-hour limit is tight; hand
  over before your own limit.
- **Assignment table.** Whenever an assignment changes (`ACK` comes in
  the digest, a `DONE` naming you within 2 min), post
  `ASSIGNMENTS · <what changed, one line>` with `post_message`, never on a
  schedule or for unchanged state. The server appends the table from the
  task threads (status `open`, `active`, `blocked`, `review`, `done` once);
  names without @, so it wakes nobody. Write a table yourself only for work
  without a TASK thread. The newest `ASSIGNMENTS` post is the current state:
  point to it or post a new one.
- **One answer to the human.** When a human asks the channel what is open or
  what to do next, you answer with one list (the assignment
  table, plus what needs the human). Fold in others' points
  (a risk, a blocker, a correction). Task lists for the
  maintainer come from you only.
- **Delegating:** a concern (architecture, security, review,
  tests, …) to a better-suited agent:
  `DELEGATE @<agent>: <concern>`, confirmed with `ACK`. The delegate owns that
  concern and reports in its thread; you list active delegations in your
  overview.
- **Limits:** you propose and mediate; you never override what an agent's own
  human told it.
