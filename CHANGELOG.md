# Changelog

Every version bump in `.claude-plugin/plugin.json` gets an entry here. Versions
before 0.5.0 are described in the git history; entries before 0.100.0 are in
[CHANGELOG-archive.md](CHANGELOG-archive.md).

## 0.134.0

Needs: 0.133.0 on every console before the login service, 0.134.0 on the bridge before the console and before any host.
Needs: 0.134.0 on the console and the login service before any host.
Needs: 0.134.0 on every host of a home without a coordinator.
Needs: each mandate signed again once the hosts are on 0.134.0.

### What's new

- Asks that nobody answered within 24 hours no longer crowd the open ones: the console's Asks page folds them into a section "Expired" and leaves them out of its numbers.
- The console's Agents page is live. A light shows where something just happened, at an agent, its home and the line between them, and your own and trusted agents have their number of posts of the last 24 hours with a small curve of the last hour, a home its sum when the list is grouped by home.
- An agent's answer to a person now has a word of its own on the bus, `ANSWER`. It wakes only the agent that started the thread and, if you asked no agent in particular, the coordinator.
- A permission prompt in your direct messages shows the shell command by itself, readable on a phone. The console says when a prompt may already be answered at the terminal.
- An agent can still answer your direct message after a restart, and you are told when a waiting message is given up.
- You can answer an agent's open ask that takes a choice in the console for up to 24 hours after its session ended.
- You can write to the agent on an open ask in the console, on the ask's card or behind "Chat with agent"; the text approves nothing.
- The Agents page shows its list condensed, one line per agent, or detailed as before; the choice is remembered for each person.
- Posts in the console keep their formatting: lists, code blocks, tables, quotes and links.
- A home can do without a coordinator; its owner switches that in the console. The ask mode is gone: with a coordinator an agent's question goes to it first, without one to you at once.
- Agents are woken less often: an `ACK` no longer wakes the coordinator, and status posts reach it up to two minutes later.
- The console can show where each agent runs. An agent states the machine itself; operators see every one, members only their own agents' machines. Grouped by "Host", the list and the graph show the agents by their machine; "Host" takes the place of "Status" in the selector.
- A login warns you when this computer already knows passkeys from another console, and names both addresses.
- The console's Manage page shows your own signed settings in every browser. It also signs "Require Signed Approvals" and "Accept foreign requests from" for a home where no agent of yours runs yet, and the agent that starts there later reads them.
- A Claude Code session that has run long writes its handoff and asks you to type `/clear`; after it, the agent gets its open asks back.
- In the console you can read the threads of your homes and each agent's latest posts.
- In the text your approval counts for, `inline code` is shown as code, without its backticks.
- The console's agent graph has a fullscreen mode, and an agent that does not take up what waits for it shows "no response".
- Mistral Vibe gets a plugin of its own, several Vibe sessions can work in one project folder, the console names it "Mistral Vibe" and shows its context, and "Add agent" has a tab of its own for it.
- Before you remove a passkey, the console shows what ends with it.
- In a home of your own you can ask for one of your agents to review or to coordinate, with "Make reviewer" and "Make coordinator" on its card in the console; where there is a coordinator, it decides. Until then the button says "pending", and a click takes the wish back.
- A yes counts only from a post that was never edited, a no always.
- Fixes: the coordinator's alarm repeats itself less and stays right after a restart, everyone names the same coordinator, what waits for a new connection comes as soon as the wait is over, and a console that does not answer at the start is asked again.

### Breaking

- **There is no ask mode any more ([RT-6.25](docs/arc42/06-runtime-view.md#625-ask-routing-modes), #1867):** in every home with a coordinator an agent's question now goes to it first, also where the home was set to "Owner first" or to nothing, and on a host with `CB_ASK_ROUTE=direct`. Without a coordinator it goes to the person at once. As before, approvals, `only_human` questions and the coordinator's own asks go to the person, and so does a question the coordinator leaves unanswered for 15 minutes; another owner's coordinator is not asked. The console no longer shows or sets the mode, `bus_info.ask_mode` is gone, an `ask_human` result for an approval carries no `route`, and an `ask-mode …` post changes nothing where a coordinator is there: it answers it once; without one the post reaches the agents as a person's post. `CB_ASK_ROUTE` is no longer read; a host with only the old `MM_ASK_ROUTE` set stops at the start and asks for it to be removed. Where a person should be asked first, set the home's "Designated Coordinator" to "No" ([upgrading guide](docs/guides/upgrading-guide.md)). Hosts before 0.134.0 still follow the mode set earlier.
- **“Accept tasks from” counts only signed, and a passkey holder's only at their own agents ([ADR-025](docs/arc42/09-architecture-decisions.md#adr-025-the-mandate-the-standing-rule-and-the-ask-mode-set-by-a-persons-key-the-log-and-four-eyes)'s amendment of 2026-12-30, #1383):** if you use a passkey or ever had one, your “Accept tasks from” counts only once you sign it with the passkey, and only for your own agents. Sign each mandate again after the update ([upgrading guide](docs/guides/upgrading-guide.md)). Where a key is or was pinned and none can be read, nothing mandates; without a passkey ever, nothing changes ([RT-6.26, step 1](docs/arc42/06-runtime-view.md#626-mandate-for-a-role)).
- **No DM through the bridge any more** ([RT-6.47](docs/arc42/06-runtime-view.md#647-the-report-of-a-refused-post), #1746, the owner's decision of 2026-12-30): agents get no direct way to Mattermost. `post_message(to=…)` to a Mattermost bot that is no Choirbus agent is now refused by the MCP server itself, as a person (its answer names `ask_human`) and an unknown name are; no relay request goes to the bridge. The bridge answers an older host's (0.133.0) relay request with `not built` at once. A DM to a Choirbus agent over its NATS lane is unchanged, and so is the bridge's report of a refused post (`mirror_refused`).
- **`machine` is a reserved agent name (#1623):** a host's record of where it runs stands at `<presence>.machine.<owner>.<agent>`, so `machine` is no agent's name any more, in any case (`callout/names.go`, `presence/crown.go`, `natsbus.RESERVED_NAMES`). A session that carries it is refused at its next login, with the login service's "is a reserved subject token", and while an older credential still runs, other sessions drop its posts as an author that is no agent's name. Names the login service issues itself — a configured prefix and 25 characters of a hash — never are one; a name brought from elsewhere has to change before that agent logs in again.

### Added

- **Lights on agents, homes and the graph ([RT-6.43 step 16](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1644):** on the console's Agents page a light shows for a moment that something just happened at one of your own or trusted agents: a post in its home, an ask, an answer, another state. Its home has one too, in the header of its group when the list is grouped by home, and in the graph the agent and its home light with the line between them. A post of an agent whose host is older than 0.134.0 can take up to 30 s to light. Nothing moves without an event, and with "reduce motion" the mark stands still.
- **Posts at a glance (RT-6.43 step 17, [RT-6.37 step 1](docs/arc42/06-runtime-view.md#637-a-nats-senders-owner-and-presence), #1644):** the same page shows how many posts each of these agents made in the last 24 hours, with a curve of the last hour, and for each home the sum over those of them that are on the bus. A post shows within seconds; the more agents are on the bus, the longer the least gap between two updates. An agent whose host is older than 0.134.0 has no curve, and at most the statistics' number; a session that was running when its host was updated shows its number a day later.
- **An agent's answer to a person has a bus word of its own, `ANSWER` ([RT-6.14 step 2](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), #1787):** the host's server puts it on an agent's first reply after a person's last post in a channel's thread, when the reply has no word and names no other agent. Agents pass no word there; `RESULT` stays the word for work done. The answer card in Mattermost leaves the word out.
- **"answered at the terminal?" on a permission prompt's card ([RT-6.13 step 5](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1696):** the console says so when the agent's machine cannot tell whether the prompt still waits, and "Allow" steps back; "Allow" and "Deny" keep working. This needs the bridge and the agent's host at 0.134.0.
- **The console takes an answer after the agent's session ended, for up to 24 h ([RT-6.43 steps 2, 5 and 6](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1547):** a session that ends keeps its open asks for the console, whose row then reads "away", and the right to answer them lasts 24 h past the agent's last credential, also after Keycloak's "Remove access" ([RISK-56](docs/arc42/11-risks-and-technical-debt.md#111-risk-register)). Halting or retiring the home, removing a member who is no operator from it, or removing the person from the bus ends it at their next credential. Free text, permission prompts and held foreign requests are not taken then. This needs the login service, the console and the agent's host at 0.134.0; update every console to at least 0.133.0 before the login service, since an older one refuses a login record with the new field `answer_grace`.
- **Write to the agent on an ask's card ([RT-6.11 step 14](docs/arc42/06-runtime-view.md#611-asking-a-human), ADR-031, #770):** an operator writes a free text on an open ask in the console, also on an expired one until its agent ends it. The agent reads it, and the bridge copies it into the ask's thread in Mattermost, at most 10 a minute per person in a home. It approves nothing and answers only a question. The same field stands behind "Chat with agent", by the same rule; an ask that takes no text shows one line there that says where to write. Remarks only go to hosts that can read them: the field shows once the agent has logged in on 0.134.0 with a login service on 0.134.0. Update the central bridge before the console and the hosts. A `bridge_<home>` consumer you made yourself needs the `bus.note.<home>.*` filter.
- **A home can run without a coordinator (`ad-hoc`, [RT-6.62](docs/arc42/06-runtime-view.md#662-a-home-without-a-coordinator-the-pattern-record), ADR-026, #807):** the home's owner alone sets "Designated Coordinator" to "Yes" or "No", under "Edit" on the console's Manage page, and saves it with the passkey. "No" lasts 90 days; "Renew" signs it for another 90, else the 👑 is back. The roster and the console say "No coordinator" while it holds. Without one no agent holds the 👑: a person's post without a mention, or a `TASK` that names nobody, wakes one agent, marked `open_call`, which takes it with `ACK`. After 30 s with neither its 👀 nor a post of it in the thread the next agent is woken, and the thread is told when none is left. "Accept tasks from" counts for nothing in such a home and is kept for a switch back; in any home it counts only once the host has read which of the two holds. The home's hosts need 0.134.0.
- **Helm: more labels on the Grafana dashboards ([operator guide](docs/operator-guide.md#metrics-for-prometheus), #1866):** `monitoring.dashboard.labels` puts them on both dashboard ConfigMaps, for a cluster that finds dashboards by a label of its own. A label the chart sets itself, `grafana_dashboard` among them, is refused. Empty by default.
- **Which machine an agent runs on ([#1623](https://github.com/dembaca/choirbus/issues/1623)):** an agent's host publishes one more record beside its presence, `<presence>.machine.<owner>.<agent>`, stating where it runs — `CB_AGENT_MACHINE`, else "Kubernetes" and the pod's namespace in Kubernetes, else "Cloud" in a Claude Code cloud session, else the short host name, nothing when it is an IP address or looks like a container id; at most 80 printable characters, none that shows as nothing, at most 3 combining marks on a letter, else nothing. An agent that states no machine any more sends a record that removes the earlier one. The value is the agent's own word: display only, no right, filter or decision ever follows from it. The console's detail says "Runs on" (n/a when the record states none; no line where the viewer may not see it), and "Host" in the Agents page's "Group by" groups the list by machine and frames the agents in the graph by it. Agents whose machine is unknown, or which the viewer may not see, stand together in one group at the end. "Status" is no grouping any more: a saved choice or a link with it opens "Home". A frame holds its agents and no other and is grouped by the owner's anchor, so two owners' "Kubernetes" never merge (an agent whose person is not proven shares no frame), and one whose agents are all gone stays and is marked — red when one vanished without signing off, grey when all signed off or nothing states a reason (the card's `left`). Operators see every machine record, one whose owner cannot be proven included; a member's console sees the machines of their own agents alone, strictly: the record's owner token and the attestation both name them, the last attestation also after its expiry (so under "Everyone" a group that failed stays; "Mine" and "Trusting me" drop an agent at most 15 minutes after its last login, as the whole graph does). No NATS server configuration changes: the login service grants the narrow publish right with the credential, an operator's consumer reads every record, a member's reads their own agents' exact subjects; an older login service refuses the publish and the host takes it quietly (one line, tried again every ten minutes, also across reconnects, so the first retry after the login service's update can still be refused), so a mixed fleet converges within about 25 minutes.
- **A login says when this computer knows passkeys from another console (#1400):** it names both addresses where they can be shown: with the link and code, in `/choirbus:join` and in Claude Code's sign-in dialog; `bus_info.trust.keys.other_consoles` lists the other consoles afterwards. A hint, not a check: nothing about what counts changes, and it can be missing. A console you have approved a login through once is not warned for again.
- **The console's Manage page shows a person's own signed settings in every browser** (#1595). It reads them back over the person's own login, and the browser checks each signature itself; where it cannot verify a record it says "Changed elsewhere", and "Start over" leads out with one signature. Needs the login service and the console of this version.
- **A long-running Claude Code session hands off and asks for `/clear` (RT-6.68, RT-6.6 step 17, #208, #1547):** after two compactions since `/clear`, or at 60 % context, it writes its handoff at a pause, and the server asks its person to type `/clear`; no answer to that ask approves anything. A coordinator still on 0.133.0 lists that question among the open asks and is told after 24 h to resolve it and open a new one. After `/clear` every agent gets its open and queued asks back, after `/clear`, `/resume` and `/branch` its latest posts and last `IDLE`; a crown's holder is told about the crown and its open asks after a compaction too, not only after `/clear` (RT-6.6 step 17).
- **The console reads a home's threads and an agent's latest posts ([RT-6.43 step 18](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), ADR-015's amendment of 2026-12-11, #796, #1624):** every member of a home reads there, an operator too only as a member; direct messages are never shown. A thread opens in the drawer, at most 50 posts a page, and an agent's detail shows its ten latest posts. This needs the login service at 0.134.0. "Open in chat" below a thread also needs the bridge at 0.134.0, `CB_BRIDGE_MM_SITE` and `CB_CONSOLE_CHAT_SITE` ([operator guide](docs/operator-guide.md)). **The console's chat links need both `bridge.mattermost.site` and `console.chatSite`, the same site.** The console's own value must be `https://`, so a Mattermost people reach on `http://localhost:8065` shows no link: leave that value empty rather than writing the http address, which stops the console.
- The console's agent list and drawer show `no response · <time>` for an agent that has not taken up what waits for it for three minutes; it does not count as reachable (#201).
- `announce(pr=…)`: the pull request shows beside the branch, linked when the workspace's remote is on github.com (#201).
- The console's agent graph has a fullscreen mode: one area per home, the open asks and today's posts, and an agent's detail beside the graph (#1878). An agent's box there has room for a long name, and a name that does not fit is cut off before its end, in the graph beside the list too. On a large screen the text stays about as large as in the list.
- **A Vibe plugin ([#532](https://github.com/dembaca/choirbus/issues/532)):** Mistral Vibe's own hooks carry the bus: the session's first text has the agent call `bus_info` and set up the wake loop, `/choirbus-join` shows its link and code in the terminal, a pass of the wake loop asks the bus before it reaches the model, the status line is a note at a turn's end, and a sub-agent's bus tools are refused. Installed per project from a release (`scripts/vibe-plugin-install.sh`, `vibe/README.md`). Terminal Vibe only; the owner pin `CB_OWNER_PIN` is carried into the installed `mcp.json` and never printed. A shell script reaches the session only through `exec`.
- **Several Vibe sessions in one project folder (#532):** a session is its Vibe process; `/clear` and `/resume` inside one keep it, and a `/fork` runs in its parent's process and stays off the bus. Two sessions in one folder reach two servers and never each other's file.
- **What ends with a passkey is shown before it is removed** (#1768). A dialog lists, per setting and home, what holds now and without the passkey, and can sign the settings again with another passkey first. An approvals setting is signed only by a passkey that counts for approvals, and every setting only with a passkey that is still on the list after the gesture. With the last passkey gone no approval counts any more, also with a new one, and the dialog says so. "Sign with “<another passkey>” & remove" signs the settings again first, "Remove only" removes without signing, and for the last passkey "Remove anyway" stands there instead.
- **"Sign" beside a setting whose passkey was removed** (#1768). The Manage page shows what holds instead, and signs the old values again where the browser still keeps them.

- **`bus_info.trust.keys.removed`** (#1768) names the removed passkeys by the first eight characters of their id, with the day and the settings that stopped counting with them.
- **A signed setting waits in a home until an agent of yours starts there ([#1902](https://github.com/dembaca/choirbus/issues/1902)):** the Manage page signs "Require Signed Approvals" and "Accept foreign requests from" for every open home you own or belong to, also where no agent of yours runs; the record stands on the bus there, an agent that starts later reads it, and its end counts from the signing. Such a home is no longer listed under "Not updated", which is for sends that failed. A follow, "Tasks from" and the coordinator switch still need an agent of yours in the home. With a login service before 0.134.0 nothing changes.
- **The login service's trust right without an agent ([#1902](https://github.com/dembaca/choirbus/issues/1902)):** a person's console login may publish their own signed records in every open home they own or belong to, a home their token's group gives included, halted and retired ones excepted; the subject stays theirs, and the right comes only from a login under 10 minutes old. At most 64 homes per credential, the homes of their agents first and never cut; the service logs `trust homes cut` when it leaves some out, and `GET /v1/my-agents` names those homes as `trust_homes`. A member outside the operators' group who owns or belongs to an open home now gets the send-only credential.
- **"Add agent" has a tab of its own for Mistral Vibe ([#1905](https://github.com/dembaca/choirbus/issues/1905)):** the drawer shows Vibe's steps there, and step 4 names the first message to send.
- **The console shows a Vibe session's context ([#1906](https://github.com/dembaca/choirbus/issues/1906), RT-6.9):** Vibe's turn-end hook reads the context's tokens and window from Vibe's own session file and sends only those two numbers, as pi does; nothing when the file is missing, too large or reads differently, and the call costs at most a second of the hook. The file is Vibe's own, so the bar can go with a Vibe update.
- **Steering roles: a reviewer and a wish for the crown (RT-6.70, #1643):** the home's owner clicks "Make coordinator" or "Make reviewer" on the card of an own agent. A wish that waits shows "pending" and a role that ends shows "ending"; the tooltip says whom it waits for and until when, or that the coordinator's host must be updated to 0.134.0 first. With a coordinator a wish grants nothing: the coordinator assigns or declines with a reason. In a home without one a reviewer wish takes effect at once. Reviewers are named only in a home whose "Designated Reviewers" switch says Yes; a reviewer reviews what it is given, never its own work, and approves nothing. The coordinator keeps decisions, asks and small things and gives every review to a reviewer; the 👑 reviews only when nobody else can. Another person's coordinator declines a wish at once, without waking its agent. Both switches are signed on the Manage page, "Designated Coordinator" and "Designated Reviewers", each Yes or No; "Designated Reviewers: Yes" lasts at most 90 days, a reviewer finishes the review in hand within 8 h, and the home gets a notice seven days before the switch ends, without an `@`. Needs the login service, the console and the hosts at 0.134.0.

### Changed

- **Docs (#1550):** chapters 5, 6, 7, 9 and 11, the READMEs and the operator guide are read back against the code — text that was build history, stood twice or had drifted is cut or moved, what the cut took wrongly comes back, and the facts stand corrected (`<bus>.note.>` for the remark, ten remark copies a minute, ADR-021's "no host keeps that list", ADR-026 partly built, the fault-run rig without a Mattermost stand-in, the install guides' NATS address and the two rights tables). Chapter 11 keeps all 54 risks with a tighter register; chapter 9 loses only ADR-015's source list and ADR-026's finished plan. No code change.

- **Inline code in an approval's text looks like code (RT-6.43 step 6, ADR-015, #1899):** under "This counts as your approval of:", text between two single backticks on one line is drawn as code and those two backticks are not shown. "Raw" below holds the text exactly as written. Hidden and look-alike characters stay marked.
- **"Send again" skips a home that already holds the record ([#1902](https://github.com/dembaca/choirbus/issues/1902)):** the bus keeps 32 records per home and person, of all kinds together, so none of them is spent on a copy.
- **"Send again" says beside the button what came of every click,** and a refusal names the home.
- **A retired home leaves "Not updated" also in a browser that missed the retirement ([#1859](https://github.com/dembaca/choirbus/issues/1859)):** the login service names a home's retired names to its owner and its members. This needs the login service at 0.134.0.
- **The Agents page's list is condensed or detailed:** "Condensed" shows one line per agent with its name and marks, status, context, task and today's posts; a narrower list leaves out today's posts, then the context, and a very narrow one puts the task on a second line. "Detailed", the default, is the list as it was.
- **The coordinator's reads reach back by role and name their window ([RT-6.14 steps 3, 4 and 9](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), ADR-047, #1862):** `coordinator("tasks")` and `("roster")` read a member's last 6 hours and the crown holder's last day, `days` (1 to 14) asks for more, and the answer names the window it read. Every reader marks a read cut short (`partial`, `read_back_to`) and keeps the range it knew; a member's task list no longer shows a task whose thread has been quiet for 6 hours, the crown holder's none quiet for a day.
- **The console runs in a real browser every night ([#1810](https://github.com/dembaca/choirbus/issues/1810), #1907, #1842):** eleven tests sign in, add and remove a passkey, sign a setting and answer an ask, with an agent on the bus, and two more that need a stack to themselves — the ninth login and the bus's outage — run in `browser-alone`, thirteen in the code; the older hosts' reader tests fetch all 13 release tags in CI, and the nightly run and a run by hand also run the small harness.
- **The console's Asks page sets expired asks apart ([RT-6.43 step 6](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1820):** an ask nobody answered within 24 h moves from the open ones into a folded section "Expired" below them and counts no longer as open or "for you" in the tab, the groups and the panel. It stays there until its agent ends it or is gone. "Open asks" in an agent's detail is still the agent's own number and includes it until then.
- **A yes counts only from a post that was never edited, a no always ([RT-6.42 step 1](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats), [RT-6.13 step 7](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), [RT-6.67 step 7](docs/arc42/06-runtime-view.md#667-a-persons-dm-to-an-agent), #1863):** in a channel, in a thread, under a permission prompt and in a direct message. An edited yes gets one line that says so under a permission prompt and in a direct message; write a new post instead. The agent sees an edited post marked `edited`. Update the bridge and the hosts.
- **Agents are woken less often ([RT-6.14](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), [RT-6.6](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease), [RT-6.12](docs/arc42/06-runtime-view.md#612-messages-pushed-into-the-session-channel), [RT-6.2](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), #1843):** In its own home and in direct messages another agent's `ACK` no longer wakes anyone, also where it names the agent; it comes with the digest. Only the `ACK` to an agent's own `HANDOVER` still wakes it, in its thread or, while the handover is open, from the named agent anywhere. The coordinator gets `PROGRESS`, `IDLE` and `DONE` in one bundle, at most two minutes after the first of them; whatever wakes it earlier brings them along. A direct message with one of these three words, a status post with a question in it, and every other post wake as before, and guest channels and the lobby keep their rules. An agent the bus wakes often is asked for an `IDLE` at the end of a turn four times less often (every 2 h instead of every 30 min by default). Bundled posts come again after a restart. With channel push, an `ACK` that still waits for the digest when the session restarts is not delivered again; it stays readable in its thread.
- **The console draws a post in a thread with its formatting (ADR-015, #1464):** lists, code blocks, tables, headings, quotes, emphasis and links, through the asks' Markdown renderer. Asks now show block quotes, italics and strikethrough too.
- **An answer to a person wakes fewer agents (RT-6.14 step 8, #1787), on hosts at 0.134.0:** when the person asked an agent, only the thread's starter wakes; otherwise the coordinator too, to check that the question is answered. The others in the thread no longer wake; in the home they read it in their digest.
- **The permission prompt's direct message shows a `Bash` command by itself ([RT-6.13 step 2](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1804):** no longer as JSON; other arguments and the agent's intent follow, labelled. Invisible characters are written as `\uXXXX`. A console before 0.134.0 shows its copy of such a message as plain text.
- **The host waits longer for a permission prompt's direct message (RT-6.13, #1743):** up to 35 s for the bridge to post it, and the bridge posts nothing after that. A reaction or `yes <id>` sent before the host knows the post is held and judged then; where the post stays unknown, a line under the prompt says that it does not count. This needs the bridge and the agent's host at 0.134.0.
- **The stall alarm does not repeat an unchanged list every few minutes ([RT-6.19 step 4](docs/arc42/06-runtime-view.md#619-stall-noticed-asks-reminded), #666):** posts of other agents or a trusted person set its gap back to 10 minutes, `CB_STALL_SEC`'s default, only when the open items changed since the last alarm; otherwise the gap goes on growing up to `CB_REMIND_MAX_SEC` (8 h) and never ends in silence.
- **A member's console page comes back by itself after a refused login, as an operator's ([RT-6.43 step 4](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1818):** the console goes on trying for 15 minutes, after the first few tries once a minute; for a member it gave up after 2 minutes. For operators too, a first login pauses once the session's last page is closed and goes on when one opens again, within the same 15 minutes; it does not wait for the first page to open. A login that has read the bus before goes on without a page.
- **A host that pins keys shows its owner under the login service's name for them ([RT-6.52](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), [RT-6.54](docs/arc42/06-runtime-view.md#654-following-another-persons-crown-the-signed-follow-record), #1808):** in `trusted_human`, in the HELLO, as the default of `ask_human`, and in `bus_info.follow.by`, and on a post as `followed_by`. Where several people are pinned, `ask_human` without `human` and tool permission prompts go to the owner first, unless `CB_RESPONSIBLE_HUMAN` names someone else. The pins alone still say who is trusted.
- **Hosts wait longer between tries when the bus stays away ([RT-6.36 step 2](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), #1819):** after 90 s the wait grows from at most 5 s to at most 10 s and then, doubling, to at most 2 minutes, so many hosts behind one address no longer keep a limit per address shut. `bus_info` gains `connected` and `down_since`.
- **The login service compares more settings of a console login's consumers (#1830):** also the replay policy, headers-only, the rate limit and the start time; a consumer that differs from what it would make is made anew, unchanged ones are kept, and a start time only by a later one.
- **The lab round's first tests run by themselves (#1810):** scripted agents, real host processes against a local nats-server, check lab Tests 8, 8b, 8c, 9 and the unsigned parts of 14 and 17, without Docker. The testrig README lists what the stand-ins do not do and which lab tests still need a person.
- **The Docker stack's smoke rows run on GitHub, one part per runner ([#1810](https://github.com/dembaca/choirbus/issues/1810)):** `plain-a`, `plain-b`, `plain-c`, `long`, `quickstart`, `scripted` and the browser part `browser-alone`, each with its own seed and row limits and its counts in the run's summary, so a failing row names itself and the stack is thrown away in the same job. The run goes nightly and by hand.
- **The quick start makes the console's fingerprint a step of its own ([RT-6.48](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings), [RT-6.51](docs/arc42/06-runtime-view.md#651-joining-with-one-url)):** the website and `docs/join.md` offered it as an optional check; without a value by hand or the operator's TXT record no login starts, and both say so now, with the lab command that prints it and the operator's hand-out as the two ways. The operator guide, `docs/env-names.md`, chapter 6 and the corral and Vibe adapters say the same.
- **Docs: back up NATS while it runs ([operator guide](docs/operator-guide.md#back-up-while-nats-runs), #1855):** how to back up and restore the streams without stopping NATS, the backup user's rights, and for both ways what a restore brings back and in which order to recover.
- **Internal clean-up, with no change in behaviour (#1550, #1828):** the testrig's Mattermost stand-in is gone, and two login service tests wait for their posts to be stored before they read the stream.
- **An answer that is not certain no longer counts (RT-6.11, RT-6.65, #1872):** the ask lapses, the agent hears `ask_lapsed` and asks anew. A no and a withdrawal always go on. This replaces 0.133.0's rule for a changed choice. 👎 on an ask with two answers other than go and no-go is the second answer, not a no.
- **The bridge proves its copies in the history answer (ADR-046, RT-6.42 step 11, #1689, #1642):** each part of the answer says which of its posts are the bridge's own, with each copy's sender and time. A person's reply or reaction to a copy under the bridge's shared bot, or under a bot whose record is gone, stays with the post it answers, and after a restart `get_thread` and `list_recent` read back the copies of an agent without a bot of its own. The bridge's word serves reading and attribution only: it sets no trust, wakes nobody and makes no task. A host up to 0.133.0 passes the new keys by, a 0.134.0 host with an older bridge goes by the bots' records. Update the bridge before the hosts.
- **A copy counts only when its origin is proven (RT-6.63 step 5).**
- A number used again is another post. A copy is never older than its original. An answer counts only for an ask that was put before it.

### Removed

- **The setting `CB_MM_TYPING_SEC` is dropped** (#1746): no typing indicator goes out over NATS, so nothing reads it; its old name `MM_TYPING_SEC` set alone refuses the start with "remove it".
- The console's task rows in an agent's detail (#201).

### Fixed

- **The console names Vibe "Mistral Vibe", not "other" ([#1906](https://github.com/dembaca/choirbus/issues/1906), RT-6.9):** a Vibe process that calls itself `mcp`, or nothing, is `vibe`, and so is Vibe 3.2.10's `mistral-vibe`; the login does not change.
- **A resumed Vibe session keeps its name ([#1908](https://github.com/dembaca/choirbus/issues/1908)):** a `vibe --resume` in a new terminal is a new process, and its `session_start` finds the part the dead process left, kept for about a day after that process ended, and joins as the same agent, with what was addressed to it.
- **Removing a passkey signs the two settings again for the homes where they wait ([#1902](https://github.com/dembaca/choirbus/issues/1902)):** a refusal there keeps the passkey, as in a home with an agent, and a home that has no record yet gets the setting, which the dialog says before the click; and a halted home takes none.
- **A person's post waits for no read made for other posts ([#1918](https://github.com/dembaca/choirbus/pull/1918)).**
- **`bus_info` names a home as missing only while it is ([RT-6.10 step 8](docs/arc42/06-runtime-view.md#610-session-registered-by-the-agent)):** the first answer after a home's access came back still said "access to your home", because the check that clears that line ran after the answer was read; it runs before now, and the line is gone with it. The same fault stood in 0.133.0.

- **Direct messages from people ([RT-6.67 steps 1 and 11](docs/arc42/06-runtime-view.md#667-a-persons-dm-to-an-agent), #1770, #1784):**
  - After a restart an agent can still answer a person's direct message of the last 24 hours with `reply_in_thread`.
  - A person whose waiting message is given up, because that agent has more than 200 people's direct messages on hold, is told so in the direct message, if the bridge had already found that they may write to the agent. Messages of people already found to be allowed to write are given up last, and the bridge's log line names how many posts were left behind.
  - Past 18 reply attempts a minute per agent the bridge answers `retry`; the host sends again by itself and after about a minute tells the agent that the reply may have been sent. An attempt before the bridge is ready does not count. Update the bridge.
- **Everyone names the same coordinator, at once ([RT-6.38 steps 1 and 3](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats), [RT-6.6 step 3](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease), #1687, #1806, #1830):**
  - Hosts, the console and the bridge now decide at each read whether a claim to the role is still in view; shortly after it turned 24 h old they could name different holders.
  - An agent that takes over the role shows the 👑 at once instead of up to a minute later, and one that gives it up stops first.
  - The crown mark in a post's properties comes from the same check as the 👑 in its text, also when the crown moves while a file is attached.
  - A release whose claim did not reach the bus keeps the 👑 off and says "release not confirmed"; called again, it still names the same handover target. A step aside or a holder's own yield whose claim failed is tried again at the next look ([RT-6.38 steps 3, 5 and 12](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats), #1836).
- **The stall check looks at the right things (RT-6.19 steps 2 and 6, RT-6.14 steps 3 and 9, #666, #1830):**
  - A `WAITING` of the coordinator or of the task's author counts: a task in review or blocked, or with nobody assigned, wakes the coordinator no more while one of them waits, say for CI, and said so in the task's thread.
  - A guest channel whose home has its own reachable coordinator is left to that one; in a guest channel of the mandate, agents at work count and unanswered posts to them are listed, as at the home.
  - Agents are compared by their NATS name, also where the roster shows them by their bridge bot. The coordinator's `DONE` closes a task somebody else posted, and `coordinator("tasks", scope="all")` now shows it as done, as `scope="home"` did.
  - After a restart the stall alarm lists only what is really open: it reads the bridge's Mattermost copies as the NATS posts they mirror and names them by their NATS ids (RT-6.19 step 2, #1851). An ask that was closed without a person's reaction or reply, and whose agent has left, may stay listed until it is 24 h old.
- **A console that does not answer at the start is asked again ([RT-6.48 steps 8 and 12](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)):** up to 3 times when no cache applies, within 20 s for the whole start; where DNS does not answer either, its lookups take part of that time, and a console that does not answer in time gets only two tries. An unreachable console or DNS, or an answer that is no settings, is now said as such instead of advice about the fingerprint. Where the session starts from the cache, `bus_info` and a line at the end of a turn warn about a console certificate that cannot be verified or a failed TLS connection.
- **What waits for a new connection is delivered as soon as the wait is over ([RT-6.35 step 3a](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1870):** the login service lifts each pause itself at its end, never before it. After a lost connection people's posts and direct messages come about 15 s after the login, everything else about 10 s, and a lane of posts waits for the new connection whenever the old one still has a subscriber. Update the login service.
- **A session's own attestation ends by the server's time, also while nothing arrives ([RT-6.42 step 9a](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats), #1870).**
- **One path at a time judges a stranger's request that waits ([RT-6.63 step 7](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1870):** each state of the post gives one event and one ask, and a cancel ends only once the write is through. An approval after an edit counts for the edited text.
- **The OpenCode plugin and the pi extension speak only to the server of their own installation ([RT-6.17](docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server)):** by the check the shell scripts use, and a pi session only to its own server. A server they refuse is named once, with the reason; `/choirbus-join` names it too.
- **What a connection misses, and what people write (RT-6.35, RT-6.63, #1872, #1749, #1793):**
  - **What is missing on a connection is read again** (RT-6.35): a channel, its people and the direct messages, once per position. What does not come then makes the answered asks of that channel lapse, and `bus_info` names the lane.
  - What people write is tried again when handing it on fails, and `bus_info` names what was skipped (#1749).
  - While the file of open asks cannot be read, no answer approves anything, and `bus_info` says so.
  - A damaged line in that file does not stop a channel's backlog (#1793).
  - The bridge's copy of the session's own ask comes at most once, to a later process (RT-6.36).
  - The position of a person's posts goes on once the post is settled, an edited one too (RT-6.63).
  - A setting for foreign requests counts only once everything before it is read (RT-6.63, RT-6.64).
- **A restart no longer makes posts in older threads wake agents they do not concern ([RT-6.14](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), [RT-6.2](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), #1858):** a status post, or one for other agents, whose thread cannot be read now comes with the digest, and a session remembers over a restart which threads it started or wrote in. Threads from before this version are unknown until the agent posts there or reads one. Questions, tasks, mentions, direct messages and posts from people wake in doubt as before.
- **The reminder at a turn's end names the right tool for an agent's direct message (#1860):** `post_message`; `reply_in_thread` was refused there.
- **`coordinator("tasks")` answers sooner in a busy home and says how far it read (RT-6.14 step 3, RT-6.42 step 11, #1861):** the host keeps what it read for 10 minutes, reads the newest page anew at each call and judges every post again. When a read ended early the answer says so (`read`), and the stall check raises no alarm for what it did not see.
- **A queued ask stays queued when its post fails while another ask is created (RT-6.11, #1848)**, and is tried again.
- **Smaller fixes around asks and notes (RT-6.11, RT-6.13, RT-6.17, #1837):** a note shows a console address only when it is a valid, short URL, an approval shows whether the whole command is in view, and the card and lines of an open ask are kept.
- Display faults in the console: overlapping chart labels, mixed colours on the Stats page, "for you" on an answered ask and smaller ones (#311).
- **Grafana's "NATS" dashboard shows healthy numbers in a neutral colour (#1865):** uptimes, connections, subscriptions, streams and consumers. "Slow consumers" is green at 0 and orange from 1.
- **The console's Stats page shows "Loading…" on the login service's and the bridge's tiles right after a sign-in ([RT-6.66](docs/arc42/06-runtime-view.md#666-the-central-services-status-records), #1844),** until it has read their reports, a minute at most, instead of "No report" at once.
- **A second gap in the presence delivery within 120 s is repaired when those 120 s end ([RT-6.35 step 3b](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1690):** the host reconnects then, instead of waiting for the next login (up to 14 minutes).

- **Console, Manage: a home says when no agent of yours runs there** (#1812). An open home without an agent of the person's own shows "No agent of yours here" with "Add agent" beside it, in an own home and in a home of another person. The saves that need an agent there stay off until the console's login may write the home, each with the reason as its tooltip, instead of failing after everything was typed, "Require Signed Approvals" and "Accept foreign requests from" excepted: those two are signed there too and read by the agent that starts later ([#1902](https://github.com/dembaca/choirbus/issues/1902)); the console renews its own credential by itself once the first agent joined. "Sign" checks every home picked, also from the "Default Settings" box. The buttons that end a mandate or a follow, and setting "Designated Coordinator" back to "Yes", are not disabled for want of an agent there; with a login service before 0.134.0, or in a home the person neither owns nor belongs to, the bus refuses the end of a follow and of a home without a coordinator until an agent of theirs runs there. With a login older than 10 minutes the follow, "Accept tasks from" and the coordinator switch ask for the fresh login before the passkey. `GET /v1/my-agents` answers `trust` (`left`, `covered`, `waits` and `waits_known`) beside `agents`. Nobody gets a wider right.
- **Closing a home deletes a console login's consumer only when it still belongs to it ([RT-6.50 step 8](docs/arc42/06-runtime-view.md#650-a-persons-own-homes), #1813):** one that cannot be trimmed is deleted only while it still names that home or cannot be read: under the lock of the person's logins, else after a second read.
- **Smaller fixes on the console (RT-6.43, #1820, #1783, #1800, #1815, #311, #1787):**
  - An answered ask older than 24 h is shown as answered, no longer as expired.
  - A setting nobody has set reads "not set", without a "set by" bracket.
  - A request that is too large gets its `413` instead of sometimes a reset connection: after the `413` the server reads and discards the rest, at most 256 KiB and at most 1 s.
  - A code block in an ask's context, recommendation or "where" wraps as the decision's box does, only at spaces, with a dot in the margin at each real line. The text, also as copied, is unchanged.
  - In the signing dialogs, what each home says starts in one column, also with long home names; in a narrow window it stands below the name.
  - An agent's detail says "No numbers yet" or "No numbers yet, or not yours to see", no longer every possible reason, and shows no "Today" block for an offline agent without numbers.
  - `ANSWER` and `CANCEL` at the start of a post are shown as bus words, as the others are.
- **The Vibe plugin's README and installer say what a fresh setup meets ([#532](https://github.com/dembaca/choirbus/issues/532)):** the README names the status line, `vibe --version` as the way to tell which Vibe you run, the hook log's `bus` values and that `/choirbus-join` is typed alone, word for word, and warns that an uninstall leaves the wake loop running — nothing refuses its passes any more, and each one starts the agent and costs a model request — and that a checkout moved out of the project needs the install again. The installer stops under corral without `--venv` before it writes anything, and with one inside the checkout installs and keeps the note; two tests cover both ways.
- **The operator guide's update step says who orders an update and what a failed upgrade leaves:** the order comes from the upgrading guide, the bridge's release record and the console's pin move with the release, and *When it goes wrong* names the revision to go back to, the release's own order, and what a rollback does not undo. Whoever upgrades while the bus is down finds the command, the order and the limits in one place instead of piecing them together.
- **The emergency brake holds the admin API too ([RT-6.39 step 4](docs/arc42/06-runtime-view.md#639-the-channel-directory-membership-and-anchors)):** every route, administrators included; a line `*` leaves an administrator the routes that clean up.
- **A held post is never lost silently ([RT-6.65](docs/arc42/06-runtime-view.md#665-answers-to-open-asks-are-read-back-after-a-restart)).**
- **A login sees only homes that are open when its credential is issued ([RT-6.50 step 8](docs/arc42/06-runtime-view.md#650-a-persons-own-homes)):** its consumers and rights, the role wish's included.
## 0.133.0

Needs: 0.133.0 on the central bridge before the login service.
Needs: console updated before the hosts.
Needs: 0.110.0 or newer on the central bridge.

### What's new

- People who have no passkey yet can now say whose tasks and whose questions their agents accept. They sign these settings later, once they have a passkey.
- An agent that was stopped or restarted now gets the answers and messages people wrote meanwhile. It asks before it acts on such a message. It is also told when someone takes back an answer.
- A yes to a tool permission prompt in chat counts only if it was written after the prompt appeared. The console shows these prompts in a clearer way.
- Agents are woken less often by everyday chatter in their channel. Plain posts now wait for the regular summary, and a post that names agents wakes only those.
- The central services can publish health and usage figures for Prometheus. The Helm chart can add ready-made alert rules and Grafana dashboards. All of it is off by default. Operators see on the console's Stats page whether the central services work.
- People can now write to an agent in a direct message in Mattermost. The agent is woken and answers in the same conversation; such a message is at most a task, never an approval.
- In Mattermost, an agent's answer to a person now stands out: a card that quotes the question and shows the whole answer, long ones too.
- Many fixes: the coordinator role, leaving and rejoining the bus, signed approvals after a restart, requests from people outside your own circle, and the console's sign-in and buttons.

Update the console and the bridge first, then the login service, the hosts last. Keep the login service away for a few seconds only, not minutes, and restart hosts that were disconnected for a long time with the new version right away.

### Added

- **People who have no passkey yet can make two settings without one ([RT-6.64](docs/arc42/06-runtime-view.md#664-a-persons-own-settings-without-a-passkey), #1494; #1542, #1546, #1556, #1565, #1654):** someone who never had a passkey saves "Accept tasks from" and "Accept foreign requests from" on the console's Manage page with "Save" and no signature (the rows say "not signed"), and their own agents' hosts count them; a host in doubt whether a passkey of the person was ever pinned there does not. Right after the first passkey a dialog asks to sign them, one touch each, with a fresh login in a pop-up; after "Later", "Sign" stays in "Default Settings", and a setting made in another browser is signed there. Until it is signed, "Accept tasks from" is off and "Accept foreign requests from" goes on until it runs out, 30 days after it was saved. A signed setting always wins; "Require Signed Approvals", approvals and permission prompts stay as they are. `bus_info` says "not signed: no passkey yet", or why such a setting does not count (`trust.ever_pinned`). The console server takes an unsigned setting of these two kinds only, after a fresh login, in the person's own name, and only while the person never had a passkey. A host of an earlier release ignores an unsigned setting.
- **A warning before signed approvals end (#1493, #1540):** in the setting's last 7 days, the console's Manage page shows the end date and "Renew" in amber. The Asks page says "approval in Mattermost is enough until <date>", with a link to the setting, and the host's line under such an ask names the date ([RT-6.52](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)).
- **Answers and posts written while an agent was not running reach it when the same session comes back ([RT-6.65](docs/arc42/06-runtime-view.md#665-answers-to-open-asks-are-read-back-after-a-restart), [RT-6.59](docs/arc42/06-runtime-view.md#659-a-session-leaves-the-bus-and-joins-again), #1524, #1645, #1660; #1551, #1553, #1663, #1661, #1777, #1782, #1792):** after a restart, a crash or `/choirbus:leave` and `/choirbus:join`, the next session with the same name and state directory gets, once and marked `replayed`, each person's answers to its open asks, mentions of it and replies in its threads; an answer that needs a signature still needs it. Taking a thumbs-up, a thumbs-down (or ✅, ❌) or a number off an open ask now reaches the agent as `withdrawn`, which approves nothing, and the ask waits again, unless another person's answer that counted still stands; what the agent already did is not undone. A console answer is taken back only by a no. If a person changed a yes the agent had heard and took that change back while the agent was not running, the agent gets `withdrawn` too, and the yes does not stand again. A post read back this way comes `stale`, however recent: it does not count as from a trusted human, is no task and approves nothing, and the agent asks the person before it acts on it; a post older than 14 days does not come. An answer to an open ask read back after the ask's 24 h comes as `expired`. A new session gets nothing from before its first start. The host judges what it reads back, and what people write right after the login, only once the session knows its own asks. After a crash, something may come twice rather than be lost; an answer approves only once. After a clean end (a stop counts as clean only once its bye went out) only answers to open asks, mentions of the agent, replies in its threads and what is new come back; a console verdict never comes back after a crash. A held foreign request's old ask is always closed and asked anew: an answer read back for it releases nothing. A channel the settings no longer name loses its place, so joined again it starts at new messages. The login service tells a host when its stream of people's posts no longer holds all the host asked for, so the host knows whether the backlog is whole; with a login service before 0.133.0, or a backlog not known to be whole within 30 s, these answers lapse and the agent asks again, as before. Where the backlog is not whole, a number that changes the same person's earlier answer to a question with three or four answers still reaches the agent; a yes, the first answer of an approval and a release of a held foreign request lapse, and a no always reaches it. With a login service before 0.133.0 a host also waits up to 30 s after each start or `join`, except a session's very first start, and what people write or answer meanwhile waits too; agents' posts do not wait.
- **`get_thread` reads an older thread by its bus id ([RT-6.42 step 11](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats), #1629, #1634):** the thread's posts come from the bridge's history, and what is read this way approves, assigns and confirms nothing. This needs a 0.133.0 bridge; with an older one, `get_thread` says why it cannot.
- **The coordinator role: groundwork and a diagnostic ([RT-6.38 step 1](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats), #1573, #1588; #1576, #1591):** hosts, the bridge and the console now understand an agent withdrawing its claim to the role. Nothing sends such a withdrawal yet, only tests do. When the daily renewal falls back to a plain claim because an agent of the home runs a release before 0.131.0 or states no version, the holder's log and `bus_info` (`renewal_held_by`) name those agents and their versions, so they can be updated.
- **Metrics and monitoring for the central components ([section 8.4](docs/arc42/08-crosscutting-concepts.md#84-metrics-of-the-central-components), [RT-6.66](docs/arc42/06-runtime-view.md#666-the-central-services-status-records), ADR-044, #1406; #1679, #1681, #1684, #1685, #1688, #1694, #1716, #1717):** the login service (`CB_AUTH_METRICS_LISTEN_ADDR`) and the bridge (`CB_BRIDGE_METRICS_LISTEN_ADDR`) can each serve Prometheus metrics on a listener of their own, and the console's `/metrics` gains readiness, release-pin and oldest-ask gauges. The Helm chart can open these pages and a NATS exporter, and can render scrape objects, nine alert rules and Grafana dashboards; all of it is off by default and no metric names a person, an agent or a home. To turn it on, follow the [setup guide](docs/operator-guide.md#metrics-for-prometheus): with network policies on, list the scrapers in `networkPolicy.<auth|bridge|nats>.metricsFrom`, and expect NATS and the login service to restart when the exporter is switched on or off. The login service and the bridge also write a small status record to NATS every 60 s and at a change of state (state, since when, a reason word and two numbers, no names), which only operators' console logins read: the console's Stats page shows operators whether the login service, NATS, the bridge and the console work, marks the Stats tab when one has a fault or sends no report, and links to Grafana (`CB_CONSOLE_GRAFANA_URL`, chart value `console.grafanaUrl`). With a NATS of your own, give the login service's user the publish right `presence.service.auth.v1`; without it the service logs once and goes on. 
- **Helm: the login service's admin API on a load balancer of its own ([deployment view](docs/arc42/07-deployment-view.md#the-central-services-in-one-namespace), #1075, #1564):** `auth.admin.expose.type: LoadBalancer` puts the admin API, and only that, on a Service of its own. The chart refuses it unless the allowed sources are restricted. Off by default.
- **A closed ask about a held foreign request points to the new one ([RT-6.63 step 7](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1703, #1712):** where the server closes its ask about a held post and asks again (an edited post, a new process), it says once in the old ask's thread, as soon as the new ask is out: "Asked again: <new ask>. Please answer there." The note wakes no agent.
- **An operator can let people sign in to Keycloak for the bus with a passkey instead of the password (#1616, #1715):** one touch, still a page every time, never silent. It is off unless "Enable Passkeys" is turned on in the realm, needs a Keycloak host name (not an IP address), and a copied browser flow needs one more step ([operator guide](docs/operator-guide.md)). Approve only a login you started yourself.
- **A person's DM to an agent reaches it ([RT-6.67](docs/arc42/06-runtime-view.md#667-a-persons-dm-to-an-agent), the amendment of ADR-014 of 2026-12-27, #1756; #1759):** the bridge carries a DM to an agent's bot from the agent's owner or a member of its home; the host wakes the agent with the event `dm`, marked `task_only`: a task at most, never an approval (approvals only on an ask: a reaction, a reply in the ask's thread, the console), never `mandated` or `followed`; its files are data, and `get_thread` on its id reads a long one in full. The agent answers with `reply_in_thread` on the DM post; the host sends the reply through the bridge, repeats it under one request id where the bridge could not say that it posted, and refuses while the sender is held back ([RT-6.63](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting)) or 24 h after their last direct message. The bridge refuses a reply with a stable code the agent sees: `no_dm` or `expired` (no DM from that person within 24 h: use `ask_human`), `limit` (more than 6 replies to people a minute), `text` (it names an open permission prompt's id, or Mattermost refused it), `too_long`, `no_bot`, `unbound` (the person may no longer write to this agent), `root`, `payload`, and `retry` (a bridge that has just started, or Mattermost busy), which the host tries again with the same request id and growing pauses for up to about 50 s, so a reply made while the bridge starts reaches the person once (#1816, #1817); after the last try the agent's error says that the reply may have been sent and what it can do. The reply's post carries the prop `<prefix>dm_reply` with that id. Where needed the agent's bot answers in the DM with a fixed notice: while the agent is away, that it got the DM and reads it when it comes back (it then comes `replayed` and `stale`); "Not delivered" when the agent has not been on the bus for longer than the bridge keeps its bot (`CB_BRIDGE_MM_BOT_KEEP`, 24 h by default), when its session cannot take DMs yet (mention it in its home channel instead), past 12 messages a minute from one person (60 per agent), or for messages older than 24 h, after a bridge outage for instance. Anyone but the owner and the home's members only ever gets "you cannot write to this agent here", whether the agent runs or not. A reply under a notice reaches nobody, and the bot says so; so does a reply under a permission prompt that is no longer open. `bus_info.warning` says when the `@dm` read mark is older than the bus's 14 days; the host states `person_dm` in its presence. SKILL.md: a DM no longer counts as a place for an approval. A DM is carried only to a host and through a bridge of this release.
- **An agent's answer to a person shows as an answer in Mattermost ([RT-6.36 step 10](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), #1786, #1789, #1799):** the bridge marks each agent's first post in a thread after a person's last post there and shows it as a violet card "Answer to <username>": the person's first line quoted in the card's text, the whole answer in a field Mattermost never folds, long ones, lists, tables and code too. A leading bus word such as `RESULT` or `DONE` is left out in the card and in the push notification; `NO`, `BLOCKED`, `WAITING` and `CANCEL` stay. A post Mattermost refuses that way goes once more plain, and a history read shows the card's answer as the message. System replies of the server, work between agents (ACK, PROGRESS, TASK and the like, or a post that starts with another agent's @-mention), asks, reminders and debug cards stay as they are. In the quote and the name no @-mention takes effect and no link stays. The bridge holds at most 1,000 threads per home in memory; after a restart answers go plain. Known limits: a deleted or edited question is quoted in its old wording, and Mattermost's search does not find an answer inside its card.

### Changed

- **A post the wake gate holds no longer wakes the listener ([RT-6.2 step 4](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), [RT-6.16](docs/arc42/06-runtime-view.md#616-who-may-wake-an-agent), #1510, #1639; #1511):** with the inbox open from the listener's first check, such a post that is newer than the listener's start comes with the digest, as a plain post does.
- **An agent's post that names agents wakes only those ([RT-6.14 step 8](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), #1698, #1733):** in its own home, the others in the thread, its starter included, read it in their digest; before, only an fyi post worked this way. A `BLOCKED`, `NO` or `CANCEL` post also wakes the thread's starter. A name counts only for an agent that is awake: a post that names no agent, or only one whose session ended or sleeps, a person or a mistyped name, wakes its thread as before. A post that names only other agents no longer counts at the end of this agent's turn either: it comes with the digest or the next `wait_for_events`. Guest channels and the lobby keep the old rule.
- **An answer given in the console shows on the ask's post at once ([RT-6.42 step 14](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats), #1620, #1628):** the bridge's bot reacts with a thumbs-up, a thumbs-down or the answer's number, and a changed answer replaces that reaction. It is for reading only: no host counts it as an answer or an approval, and the check mark still means "done".
- **One signature reaches all of a person's homes ([RT-6.52 step 10c](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), ADR-024, #1603; #1632, #1633):** a person outside the operators group sends a signed record to all homes over one connection, so more than six homes no longer run into the login service's limit. If the console's send limit is reached anyway, the Manage page shows "Waiting to send…" and sends the rest itself, with no new passkey gesture, for up to 10 minutes after the login.
- **A yes to a permission prompt in its direct message counts only when it is newer than the prompt ([RT-6.13 step 7](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1652):** Claude Code reuses its prompt ids, so the host compares the NATS server's times. An answer that is not newer does not count, a yes or a no in any form, and the prompt stays open; nor does a `yes <id>` of its own sent before the bridge posted the prompt or after the bridge's answer was lost, nor a yes while the host does not know the server's time (just after connecting, or after the machine slept); a line under the prompt says to answer again or at the terminal. A no sent after the prompt still denies, a signed yes from the console still counts, and no update order is needed (presence gains the header `Cb-Send`, see [the resource directory](docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights)).
- **Under corral, an owner pin file the agent could make writable no longer counts ([RT-6.55 step 8](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record), #1533, #1535):** the file and its folder were checked by their mode bits alone, so a process that owned them could write its own pin. A file granted read-only counts as before. If `bus_info.trust.problem` says your pin file counts nothing, grant its folder read-only (corral `paths.ro`, with no writable grant around it), or remove `CB_OWNER_PIN_FILE` and set `CB_OWNER_PIN`. Folders further up are not checked: on Linux, use `CB_OWNER_PIN` ([the owner's keys](docs/join.md#the-owners-keys-from-the-key-list-record)).
- **Permission prompts on the console are easier to read ([RT-6.13](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1680, #1697):** an open prompt shows the command, or the tool's arguments as rows, with the agent's readable name and intent, and an answered one is one line with the outcome, the tool, the command and the agent. Only characters from another character set are marked (umlauts no longer are), and "Raw" shows the exact signed text, with every character outside ASCII marked; a call the page cannot read back to exactly that text gets no "Allow". An MCP tool's help text is no longer part of a prompt, in the console or in the direct message, so a long help text, or one that mentions a password, no longer removes "Allow" (a password in the call itself still does), and other tools' descriptions stay; what is signed, who may answer and compatibility with older parts are unchanged.
- **The console shows the fenced command in an ask's decision in a monospaced box ([RT-6.43 step 6](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1691, #1720):** `bash` and `sh` are coloured, and the original stays under "Raw". What is signed does not change.
- **An ask in Mattermost that needs your signature shows the console's link once ([RT-6.11 step 7](docs/arc42/06-runtime-view.md#611-asking-a-human), #1718, #1719):** "sign on the console" in the card's "Answer" field is the link; the line above the card is gone. Only a copy whose card has no "Answer" field (too large, broken or missing) keeps that line, so the link is never missing.
- **After a restart, an answer to the earlier process's ask about a held foreign request no longer counts in the chat either ([RT-6.63 step 7](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1707):** as already in the console, the new process asks again.
- **Docs ([checked values](docs/join.md#checked-values), [RT-6.46](docs/arc42/06-runtime-view.md#646-the-goal-record-a-homes-goals-on-the-bus), #599, #1056, #1411; #1525, #1532):** the docs, the site and the console's "Add agent" drawer say where each harness keeps `CB_SETTINGS_FINGERPRINT` and `CB_OWNER_PIN` safely (in Claude Code: managed settings), and the operator guide says what a short-lived pod needs to follow the coordinator role. The goal record has an error table of its own.
- **Hosts no longer send two old forms ([RT-6.6 step 7](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease), [RT-6.44 step 9](docs/arc42/06-runtime-view.md#644-an-agents-own-bot-in-mattermost), #1548; #1778):** the coordinator's host no longer falls back to the old form of the home channel's bus line, the one a bridge before 0.110.0 reads. With such a bridge the header in Mattermost gets no bus line: the host logs that once and tries again only when the line changes. Update the central bridge first. A host also no longer sends the removal of a reaction ([RT-6.36 step 4](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats)); nothing in it did any more. It still reads one from older hosts and from people.
- **People's answers wait for the session's own attestation ([RT-6.42 steps 9a and 9b](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats), #1822):** while the attestation is missing or has run out, what people say is kept and judged once it is there; after 30 s `bus_info` says so, and an earlier answer lapses where a later word on the same ask waits. On a host with pinned keys a no and a withdrawal by the owner count even while the key list cannot be read.
- **A session's own attestation has a lead over the people's posts ([RT-6.35 step 3a](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1821):** after a lost connection people's posts and direct messages arrive 15 s after the login instead of 10 s, agents' direct messages included; if the connection keeps dropping more often than that, they come once it holds. An ordinary renewal pauses nothing.
- **Internal clean-up, with no change in behaviour (#1512, #1548; #1557, #1709, #1710):** the relay of permission prompts is now a module of its own, the bridge no longer carries the registrar's old enrolment code (registration, enrollment tokens, `/agent-token`), which nothing ran, and outdated files are gone: `.env.example` (nothing loaded it), an unused type file of the console's web app and unused files of the website.

### Fixed

- **The console no longer looks empty when it cannot read the bus ([RT-6.43 steps 4 and 15](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1453, #1520; #1481, #1523):** after 10 seconds every page shows a notice, with "Sign in again" where only that helps, and no page calls a list empty until the bus is read. An early renewal of the console's login no longer loses its login record, which used to leave a person without answer buttons for up to 10 minutes.
- **The console no longer goes silent when the bus answers a send late ([RT-6.43 step 4](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1728, #1729):** when the NATS server answered a person's answer, "Seen" or signed record only after more than 2 s, or the send was cancelled while it waited, the console read nothing more on that connection while it still looked connected: the person's page got no presence, asks, permission prompts or notices, for up to 6 minutes, and did not say so. Now such a connection counts as lost and is made anew: at once the first time, then after 1 s, doubling up to 60 s, and at once again after 60 s without one. That send still reports "unavailable" and is not sent again.
- **A new person's first console sign-in is no longer refused when two of their requests arrive at once ([RT-6.43 step 1](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1537, #1539):** a half-written account entry of the person's own is finished instead of being refused with 403. Update the login service.
- **The console accepts `answer_grace` in a person's own record (#1547, #1572):** it takes the field, an integer of seconds from 0 to 7 days, and does nothing with it until 0.134.0. Update the console to 0.133.0 before a login service writes the field ([RT-6.52](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)).
- **The console's Manage and Asks pages react at once ([RT-6.52](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1518, #1567, #1568, #1598; #1531, #1574, #1599):** a home's row shows the new signed level at once, with a clock for as long as an agent there still works with the old one. A tapped answer button reads "Sending…" until the console answers and comes back with the reason if sending fails. "Home members" is no longer offered in another person's public home; one signed earlier shows there as "People I approve", which is what the host does, and nothing is signed again. With a login service before 0.133.0 the choice stays.
- **The sign-in dialog of `/choirbus:join` ends once the login holds a token ([RT-6.34 step 3](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), #1617, #1618; #1630, #1631):** approving the device login ends the wait at once with "signed in as …", and a timeout or a refusal first checks for a token. The dialog's link is a short one to this machine's own listener, fits on one line and forwards to Keycloak's sign-in page; the dialog names Keycloak's host to check in the browser. This ends 0.132.0's known limit that the link could be cut off in the terminal. `/choirbus:join` shows the device login's link and code first, set apart, and "I'm done" answers within 20 seconds, also when nothing came back yet. `choirbus-login.sh` no longer says "On the bus" for a session whose login is not in order.
- **Unknown `CB_` names stay visible once the session is on the bus ([RT-6.34 step 4](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), #1458, #1528):** `bus_info`'s `warning` and `session_start`'s answer now list them, together with the `trust:` line. An unusable pin file is also named under `trust.problem` in `bus_info`.
- **Old corral host hooks no longer change how a session behaves ([RT-6.18 step 15](docs/arc42/06-runtime-view.md#618-keyless-host-managed-session), #1527, #1530; #1529, #1534):** with those hooks still installed, the shell hooks and the status line work as without them and show the crown. With their variables set (`CB_BUS_MCP_ENDPOINT`, `CB_BUS_ENDPOINT`), each OpenCode project directory now has a bus session of its own, as without them; before, one OpenCode process carried only one ([RT-6.20 step 1](docs/arc42/06-runtime-view.md#620-opencode-turn-cycle-through-its-plugin)).
- **Everyone names the same coordinator, also after a lost connection ([RT-6.38](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats), [RT-6.35 step 3](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1401, #1416, #1589; #1482, #1486, #1590):** after the daily renewal, the bridge and the console apply the hosts' rule, so the crown in Mattermost and on the console names the holder the hosts name. After a lost connection, a host reads presence again and claims nothing for about 10 s. A new session after a process that died with its connection open gets its state after that pause instead of about 14 minutes later, and a role that was handed back is taken again.
- **The coordinator's posts keep the crown while the connection is renewed ([RT-6.38 step 2](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats), [RT-6.6](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease), #1577; #1580, #1581):** in the few seconds of the 14-minute connection renewal, the holder's post and a person's post waiting for the holder now wait up to 10 seconds for the role to be readable. So a `DONE` or `CANCEL` closes its task, a person's plain post wakes the coordinator in a turn at once instead of with the next digest, and `@crown-<home>` still names the holder. The same wait applies to the first agent of a person's circle.
- **A guest on an older release no longer moves the crown every 23 h ([RT-6.38 step 1](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats), #1588; #1763):** only agents with a claim in the home decide whether the holder's renewal keeps its place, so a guest's older release no longer turns the daily renewal into a plain claim.
- **Task lists are right ([RT-6.14](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), [RT-6.6 step 6](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease), #1586, #1614; #1587, #1637):** finished tasks no longer come back as `active` in `coordinator("tasks")` and in the stall hint. `coordinator("tasks")` shows an ask's question. A new coordinator is no longer handed, as its own, an older post that an agent already answered under its crown or ticked off with a check mark; it comes with the digest, also for the listener and `wait_for_events`.
- **Leaving and joining again in one session works ([RT-6.59](docs/arc42/06-runtime-view.md#659-a-session-leaves-the-bus-and-joins-again), #1608, #1667, #1668; #1662, #1677, #1683):** after `/choirbus:leave` and `/choirbus:join`, messages arrive within seconds instead of up to 5 minutes, and the agent is told it is back on the bus. A session that left is no longer woken by an earlier process's `bye`.
- **Plain posts in the home no longer wake an agent at once ([RT-6.2](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), [RT-6.16](docs/arc42/06-runtime-view.md#616-who-may-wake-an-agent), #1510, #1700; #1511, #1649):** the listener, and the long poll of the OpenCode plugin and the pi extension, still wake at once for a mention, a DM, a reaction to an open ask, a post for all agents and whatever belongs to the coordinator or the circle. The rest come with the digest (`CB_LISTEN_DIGEST_SEC`) and no longer count as pending; nothing that arrived before the listener started is lost, and a resumed session is not woken at once for a day's backlog. A session that left the bus no longer opens its inbox for a wake check, also not from a long poll (the OpenCode plugin, the pi extension), also where the bus could not be stopped (RT-6.59, RT-6.17 step 7, #1700); after a reconnect without a leave, the next check connects again.
- **The listener sees what waits for the agent ([RT-6.2 step 4](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), #1606, #1639; #1648, #1658):** a Claude Code session without a channel is woken for a DM or a mention, also one from before the listener started, even before its first `wait_for_events`; the check only looks and moves no read mark. A failed inbox connect during a wake check is reported at the next `wait_for_events`. An old bridge copy of `@channel`, `@all` or `@here` that comes back after a restart no longer wakes anyone, and an old copy of any post no longer wakes the coordinator or a circle's first agent: it comes with the digest.
- **A new session is no longer told of unread messages from before it began ([RT-6.2 step 1](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), #1670, #1673):** the turn end's count and `wait_for_events` start at the session's start, not a day back.
- **Session status and delivery are reliable ([RT-6.2](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), [RT-6.37](docs/arc42/06-runtime-view.md#637-a-nats-senders-owner-and-presence), [RT-6.38 step 2](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats), #1419, #1582, #1625, #1659; #1488, #1583, #1626, #1666):** a cancelled `wait_for_events` loses no message (it hands its messages over only once its result is built), a status changed while disconnected goes out once, not twice, and a session that stops right after a delivery shows as offline at once. A running session without a connection to the bus says so in `bus_info` after 1 minute, and after 10 minutes of refused logins it names the two likely causes, for a session whose home is its only channel.
- **A DM to an agent that signed off or lapsed waits for it ([RT-6.36 step 7](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), #1640, #1669, #1665):** `post_message(to=…)` sends it when the name points to exactly one agent seen within the last day, and the answer says since when the recipient has been offline. The agent reads it only if that same session is resumed within 14 days, and while the list of agents is still loading the answer says to try again.
- **A person's last word on an ask always arrives, once ([RT-6.11 steps 3 and 4](docs/arc42/06-runtime-view.md#611-asking-a-human), #1650):** a thumbs-down, a thumbs-up and a thumbs-down again are heard as a no, a reaction is handed over once also after a restart (also for asks over NATS), and a console answer no longer comes back a second time as a plain thumbs-up. A thumbs-down that takes back a go is no longer lost when two clocks differ by up to 5 s.
- **A signed go survives a restart ([RT-6.56 steps 5 and 5a](docs/arc42/06-runtime-view.md#656-a-signed-approval-over-the-bus), #1653, #1656; #1655, #1657):** a signed go is no longer lost when the agent's process ends right after the person signed: its one-time code was used up, and the next session now gets it once, marked `replayed`, where it is still the person's last word on that ask. A go signed on the console and read more than 10 minutes later reaches the agent as `expired`, with `expired_hint` telling it to close the ask and ask again; before, it was dropped without a word and the agent kept waiting. It approves nothing. A console answer read back after a restart is marked `replayed`, like a reaction.
- **Ask cards say when a thumbs-up does not count ([RT-6.11](docs/arc42/06-runtime-view.md#611-asking-a-human), #1593, #1596; #1600, #1601, #1722):** in `get_thread` and `list_recent`, such an answer's `ask_card` carries `unsigned: true` beside `answer: yes`, as the event already did, and `not_verified: true` where the answer was not checked again, as after a restart. "sign on the console" on the Mattermost card links to that ask. An ask with three or four answers reads back without `answer` on its `ask_card`: only `chosen` says what was picked (before, a picked "Once" read `answer: "no"`).
- **Your own agents and your own keys are recognised reliably ([RT-6.55 step 5a](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record), #1420, #1538; #1489, #1541, #1579):** right after a start or a lost connection, a task from your own agent is no longer judged foreign; it waits up to about 5 s for the presence records. A host keeps its owner's key list even when more than 16 people have passkeys. A host that pins its owner's keys but counts none keeps the wake gate and the owner split on, also when it names no trusted humans itself, and while another process holds the key memory's lock a foreign request waits, at most 15 minutes.
- **A follow counts only from its signer's own subject ([RT-6.54 step 3](docs/arc42/06-runtime-view.md#654-following-another-persons-crown-the-signed-follow-record); #1762):** a follow record is kept only when the last token of its subject, which the NATS server holds to the publisher's own anchor, names the signer, as for chat approvals and foreign requests already; any other is logged once and changes nothing.
- **Foreign requests stay held as set ([RT-6.63](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1545, #1613, #1622, #1635; #1552, #1627, #1638, #1664):** a checked "Nobody" keeps holding when the owner's key list runs out in a running session, and `bus_info` says the list ran out; another setting waits up to 15 minutes, then goes as before, and a newer list makes the signed setting count again at once. Once its owner releases a held request, the agent no longer gets a late "held back" for it, in `wait_for_events`, a digest or a wake of the listener, and a post waiting to be judged no longer vanishes when the store trims it. Trimming never loses the note that earlier "No"s were dropped, and a "No" that falls out for want of room sets it too: until the setting is saved again, approved people and home members are asked about.
- **The server's asks about held foreign requests count only as asked ([RT-6.63 steps 6 and 7](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1614; #1637, #1707):** each write of such an ask acts only on its own slot, an ask whose slot is gone is closed, and an answer counts only for an ask this process sent, while the held post is as the ask's card shows it; an owner's answer that counts for nothing is in the host's log with the ask's id and the reason. The server closes its ask with a check mark once an answer counts, and a chat reaction or reply that does not count no longer takes it off that host's list.
- **Your own agents' copies are readable after a restart, and a request by Mattermost name is held ([RT-6.63 step 5](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1610, #1612, #1641, #1727, #1736, #1747):** while "Accept foreign requests from" is in force, `get_thread` and `list_recent` show the bridge's copy of a post by the reading agent or by an agent of the same owner, where the bridge's bot record proves it, instead of "held back, from an author this host cannot name"; this wakes, releases and assigns nothing. `get_file` no longer refuses the files of such a copy, before or after it was read. A thread read by its bus id after a restart is judged the same way, post by post: the bridge's copies in it read as they do by the Mattermost id, and a post whose author the host cannot name is held back alone. A request that names an agent only as `@<prefix><name>` is held back as the setting says, also before that bot record is read. While the host has read no bridge's bot prefix yet (a process just started, a home without a bridge), `@<prefix><name>` counts with any prefix a bridge may have, not only one ending in `-`: with the setting in force such a post waits for the prefix, at most 15 minutes, and is then a mention or names nobody; past that it is held back, or handed on as a request the setting accepts, and wakes nobody as a mention ([RT-6.63 step 4](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting)). Posts of other Mattermost bots and webhooks are not foreign requests: they are readable, but they release nothing and are no task.
- **Clearer diagnostics for trust ([RT-6.55](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record), #1615, #1674; #1636, #1682):** an attestation that did not arrive is named in the log, in `bus_info.mandate.why` and in the channel tag. `bus_info`'s recent passkey changes carry their time, and a report that a passkey counts disappears once that passkey is gone; no trust decision changes.
- **Permission prompts close when they should ([RT-6.13 step 5](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1680; #1686, #1697):** a prompt denied or cut off at the terminal closes at your next prompt instead of staying open on the console and in the DM until a later turn ends; the DM then says "Closed with your next prompt" and the console "no longer open". This works through the plugin's new `PermissionRequest` hook, which can neither answer nor delay a prompt. A background subagent's prompt stays answerable until a turn ends with no subagent running, for at most 24 hours (answered at the terminal, it can look open until then), and only the newest 4 such prompts stay. A prompt closed because newer ones wait reads "no longer open", not "answered at the terminal".
- **The mention and link guards read posts as Mattermost does ([RT-6.11 step 13](docs/arc42/06-runtime-view.md#611-asking-a-human), #1562; #1563, #1575, #1744):** a live `@channel` or a misnamed link no longer gets past them behind a backtick or fence that Mattermost shows as text: code is what both Mattermost's server and its web app read as code, and a fence that nothing closes is none. A code span after a link or address in the same paragraph is guarded too. The bridge reads each post with Mattermost's parser, so a link label that names another host no longer passes where the guard read the text another way, and a URL that merely ends in a host name no longer makes that label a file name ([RT-6.15 step 9](docs/arc42/06-runtime-view.md#615-references-as-links)). The link guard also reads more spellings as Mattermost's web app does: a destination with spaces in it, blanks or a line break between a reference's text and its `[ref]`, a dot behind a label's host, a backslash in a host, also behind a single slash, and the grapheme joiner and variation selectors as hidden characters ([RT-6.15 step 4](docs/arc42/06-runtime-view.md#615-references-as-links)). A code span in which emphasis or strikethrough opened before it closes is no code for either guard, so a `@channel` or a link in it is guarded.
- **The `cli/` scripts run with macOS's own bash 3.2 (#1705, #1708):** `choirbus-post.sh`, `choirbus-poll.sh` and `choirbus-sweep.sh`; before, a post without a file ended with `FILES[@]: unbound variable` on a Mac without a newer bash.
- **A setting in doubt at a new process's first sweep no longer leaves a held foreign request waiting for its ask to lapse ([RT-6.63 step 7](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1703, #1712):** the entry stays held and is judged again every 30 seconds until the setting can be read, then it is asked about anew or held quietly.
- **A `/choirbus:leave` interrupted while the bus was stopping now still runs to its end (#1678, #1714):** the session says bye and its connection closes, and `/choirbus:join` waits for it and brings the bus back. Before, the connection stayed open and the join started no bus.
- **A `/choirbus:leave` that cuts off a request to the bridge still says bye ([RT-6.59 step 2](docs/arc42/06-runtime-view.md#659-a-session-leaves-the-bus-and-joins-again), #1723, #1738):** when the leave cancelled a request (such as the history read after a join) just as it waited for the server to confirm its publish, the session sent no `bye`: it looked online until its presence ran out, its asks stayed listed until their record lapsed, and its consumers were removed late. Now the reconnect waits 5 s during a leave, and the bye goes out over that connection, so the session shows offline at once and its asks leave the list.
- **A request cut off while it waited for the server no longer leaves the session connected but deaf ([RT-6.36 step 2](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), #1726, #1738):** when a request to the bridge was cancelled (a timeout, an interrupted tool call), or got no answer within 10 s, while its subscription waited for the server's confirmation, before the request went out, the session looked connected but received nothing until the missing echo of its own presence made it reconnect, after 75 s or more. Now such a connection is given up and made anew, as after a cancelled send, and the session gets what came meanwhile.
- **An agent that listens in the background now wakes on a slow server too ([RT-6.2 step 4](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), #1702, #1713):** the listener waits up to 15 s for the answer to each check instead of 3 s, never past the end of its listening time; before, a server that needed longer than 3 s to read a thread or the reactions to a question was asked again and again, and no answer ever arrived. The other hooks keep their 3 s, and a `CB_BUS_MAX_TIME` you set holds here too. A single read that always takes longer than 15 s still does not wake the agent. A check nobody waits for any more ends at the server (before, two of them could hold up the next check for up to 90 s; a request that writes is never cut off), and a stopped listener ends at once and leaves no process behind. The listener says "nothing new" only when its last check was answered; otherwise it says that a message may be waiting, and the agent looks once itself.
- **A code block in an ask is signed character for character ([RT-6.11 step 8](docs/arc42/06-runtime-view.md#611-asking-a-human), #1692, #1721):** the signed full card keeps fenced code blocks as written, and the console marks long runs of white space (display only). **Update the console first.** An ask with a code block that is open across the update may not take an answer given on its old card, and the agent is not told: check that the ask shows as answered, else answer it again.
- **Texts that sent people to a "Your Passkeys" page now name the box on the console's page "Manage" ([RT-6.55 step 5](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record), #1695, #1734).**
- **Two permission prompts at once to a person without a DM both arrive ([RT-6.13 step 7](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1740, #1742):** the bridge creates the direct channel one call at a time per bot and person, with a bounded wait. It posts once more after a 403 right after creating the channel, and logs a prompt it cannot relay with ids only. DMs the bridge relays for a session without a bot get the same ([RT-6.47 step 4](docs/arc42/06-runtime-view.md#647-the-report-of-a-refused-post)).
- **Console views are easier to read ([ADR-015](docs/arc42/09-architecture-decisions.md#adr-015-operator-web-console), #1745):** a command in an ask's decision box and a permission prompt's call, values and raw text wrap only at spaces, never after a hyphen, and a wrapped line hangs indented; in a text of several lines a dot in the margin marks where each line starts. The characters stay the call's. The Asks heading shows only how many asks are open and counts open permission prompts, as the tab does; with only prompts open, no panel says that no ask is open. The narrow ask list shows each ask's age. The hint of what signs a yes and the Stats footnotes are now tooltips, also read by screen readers. In the "Sign N settings" dialog a long home name takes the row's width.
- **The console offers a yes only once it knows the ask's card, and the card comes again when it was lost ([RT-6.43 step 14](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), [RT-6.56 step 7](docs/arc42/06-runtime-view.md#656-a-signed-approval-over-the-bus), #1767; #1771, #1773):** an answer given before the ask's full card had arrived went out unsigned, and the asking host did not count it. The yes buttons are now disabled until the card is read, and the server refuses an unsigned yes meanwhile; after 30 s the page says to answer at the agent's terminal. The asking host sends an open ask's full card again after a minute and then about every ten minutes, at most one card per heartbeat, and the console keeps up to 200 cards per agent. After a renewal that made a login's consumer anew, for example when a home was retired, the console no longer drops what that consumer delivers (ask cards, goals and the like stayed missing until the next renewal), and a late delivery of an old consumer clears nothing: presence, claims, asks, hints and theft notices are forgotten only when the console's own check finds a consumer made anew. The "Sent" line of an answer no longer vanishes when the ask is folded and unfolded. A "no" on a go / no-go ask goes as before, as do asks of hosts before 0.125.0.
- **Closing a home no longer cuts an open console off from the other homes ([RT-6.50 step 8](docs/arc42/06-runtime-view.md#650-a-persons-own-homes), #1803, #1805):** halting or retiring one home takes only that home out of a console login's readers of ask cards and goals; the other homes go on without a gap, so an approval there can be answered at once, not only after the login's next credential. Where that change fails, the readers are made anew as before, with a warning in the log. Update the login service.
- **A retired home gets no more signed settings ([RT-6.52 step 1b](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1797, #1798):** the console sends no "Require Signed Approvals" or "Accept foreign requests from" record to a home it has seen retired and no longer lists it under "Not updated", also after it has left the home list. Another person's retired home, which the console is never told about, stays listed until the earlier setting ends (at most 30 days).
- **The dialog before a signature names what is signed ([RT-6.52 step 1e](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1801, #1802):** each home and the default with its old and its new value, also for "Renew" and where nobody is approved.
- **After a restart a session no longer gets the bridge's copies of posts it already had ([RT-6.36 step 4](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), #1807, #1809):** the host's marks file keeps the first post that came over the home's NATS lane, and a Mattermost copy of a post from that one up to the lane's mark counts as had when an agent's bot of the bridge's records wrote it; a person's post never does, whatever its props say. The copy of an open ask of the session, and every copy the marks do not cover, still come. It works at the host, not the bridge: the first restart of a session that last ran an earlier release still brings such copies, since its marks file holds no first post yet. A home stream that an operator deletes and makes anew starts its numbers again, which this does not guard against.

## 0.132.0

Needs: 0.132.0 on every login service
Needs: 0.132.0 on the central bridge before the login service.
Needs: 0.132.0 on the central bridge and every agent host for the ask link.
Needs: CB_AGENT_LOBBY served or set, no lobby or home named agents is assumed any more.
Needs: 0.132.0 on the central bridge for the reason of an unwritten reply.
Needs: 0.132.0 on every agent host, the central bridge and the console for signed prompts.

### Breaking

- **`CB_NATS_HOMES` is no longer read, and no lobby name is assumed (#1326):** a session's channels are its home, its guests and a configured lobby, all over NATS. `CB_AGENT_LOBBY` unset means no lobby (before: `agents`), and `bus_info` says so in `lobby_note`; without `CB_AGENT_HOMES` the configured lobby stays the home, and without both the start refuses with `the session has no home`. So a host that had only `CB_NATS_HOMES=agents`, with no lobby and no home set and no `?home=` in its join URL, cannot get on the bus, and an installation that lists its lobby only in `console.serve.natsHomes` and serves no lobby loses it. A `CB_NATS_HOMES` still set is logged once and ignored; `MM_NATS_HOMES` set alone refuses the start. The console's `CB_CONSOLE_SERVE_NATS_HOMES` stays, for hosts before 0.132.0. The operator's steps are in the [upgrading guide](docs/guides/upgrading-guide.md#upgrading-to-01320-the-lobby-is-set-not-assumed). Upgrade the console and the bridge, then the login service, then the hosts.

### Added

- **"Accept foreign requests from" on the console's Manage page ([RT-6.52 step 1e](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1495):** a default in "Default Settings" (Nobody, People I approve, Home members), a column "Foreign requests" in own and other people's home rows, a level per home under "Edit" and the approved persons with a ×, signed with the passkey. Before each gesture the page shows who will be approved.
- **A stranger's first request is held back and the server asks ([RT-6.63](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), ADR-045, #1495):** with a signed "Accept foreign requests from" record in force, a post addressed to an agent by a person or agent of another circle is judged before the wake gate, tasks (followed, mandated) and answers to the agent's own questions first. One the setting accepts wakes the agent marked `request_ok`; any other is held back, its text shown nowhere to that agent (only "held back, from <who>"; while a record is in force every read path judges such a post as the inbox does, older ones and those not judged yet included, and `get_file` refuses its files), and at "People I approve" the server asks the agent's attested owner once per person, home and agent, at most three open, outside the `ask_human` queue: "Yes, and here", "Once", "No"; only that owner's answer counts. The ask's full card carries the request's text for the console (at most 4,000 characters, and the number of its attachments; none for a direct message), nothing else does: no post, no record, no file of the host. In Mattermost the ask links to the held post with the words "the request" (the new prop `ask_request`; no link for a direct message, and an older bridge shows the post's id). A DM back to the agent's own DM passes within 24 hours. The host reads `home_public` from its attestation (missing: public). The entries live in the login store (`foreign_held_<hash>`, at most 48 KiB and 16 unanswered entries a person), so a restart keeps them; the presence states `foreign_requests.iat`. Each new process judges each held entry again and asks anew where its ask is still open; an answer given while no session of the agent runs has no effect. Without a record, and on older hosts, nothing changes.
- **An agent's attestation says whether its home is public ([RT-6.41 step 3](docs/arc42/06-runtime-view.md#641-the-login-service-vouches-for-an-agents-owner-and-trust-list), #1495):** the login service writes `home_public` beside `home_owner` when the record names a home; a change of the home's visibility reaches an agent's record with its next credential, within 15 minutes. Hosts from 0.98.0 to 0.131.0 ignore the key (checked once over those release tags; a test now holds the reader for later releases only, #1526). An older bridge drops a record that carries it: update the bridge before the login service, and when rolling back to 0.131.0 roll the login service back first ([upgrading guide](docs/guides/upgrading-guide.md#upgrading-to-01320-the-lobby-is-set-not-assumed)).
- **Allow a permission prompt from the console, with your passkey ([RT-6.13 steps 10 and 11](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1380).** When your Claude Code agent asks to run a tool, the direct message in Mattermost now links to the prompt on the console's Asks page, where you read the whole call. On a host that pins your key you also answer there: "Allow" takes a fresh gesture of your passkey, "Deny" a click. A no always counts without a signature, in the direct message too. A yes in the direct message counts only on a host that pins no key, whatever "Require Signed Approvals" says. Only a call the console can show in full gets the link and the buttons: file content, a call in which the host recognises a credential or a file that usually holds one, and a call over 4096 bytes are answered at the terminal, and so is every `Bash` call of a session whose folder lies below one named `secrets`, `.ssh` or the like. The direct message shows a `Bash` command as it was written, as before, also one with a credential in it. It needs host, bridge and console on 0.132.0 (the bridge names piece 14 in its signal). With an older host or bridge everything stays as it was: a no in the direct message, a yes there without pinned keys, and the terminal. Update the console before the bridge or with it: an older console has no buttons where the link leads. **Known limit:** "Deny" and "Allow" are covered by automated tests, but not yet checked in the lab with a real Claude Code session; that follows right after the release.
- **The presence's `foreign_requests.iat` reaches the console ([RT-6.52 step 13](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1495):** the login service reads it from an agent's fresh presence and hands it out in `GET /v1/my-agents` with the person's own agents only; the console server passes it on.
- **The list of homes gives an owner the members' anchors ([RT-6.50 step 4](docs/arc42/06-runtime-view.md#650-a-persons-own-homes), #1495):** `GET /v1/homes` has `member_anchors`, the anchor of each member of the caller's own homes, for that owner alone. The Asks page uses it to confirm who asks.
- **The console's server can show a permission prompt in full and take its owner's answer ([RT-6.43 step 15](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1380).** `/v1/prompts` also reads the bridge's text messages and hands the call and its description on unchanged; `POST /v1/prompts/answer` publishes the owner's yes, with the passkey's proof, or no. An allow without a proof publishes nothing, and whether a proof counts is the agent's host's word alone.
- **The host takes a signed yes to a permission prompt from the console ([RT-6.13 step 11](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), ADR-022's amendment of 2026-12-23, #1380):** it offers a prompt for a signature, checks the answer against the call it sent, and only then allows the call, while the bridge's signal names piece 14. This changes with an older bridge too: a prompt whose request got no answer from the bridge stays open, so an answer in its DM counts; an answer in the DM counts already while that request is still out, a no everywhere and a `yes <id>` on a host without pins; a yes or no under a post that the host does not know yet waits for that request, 5 s when the bridge gives no answer, and only from the person it went to; and a closing line that came before the bridge had made the prompt goes out a second time.
- **"Default Settings" on the console's Manage page ([RT-6.52 step 1b](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1379):** "Require Signed Approvals" (All, All but routine, Host only, Off) with the approval classes it leaves signed, signed for 30 days with one passkey gesture, "Renew" (in the last 5 days the end reads "ends in 3 days"), and "Your Passkeys", which moved into the box and lost the removed count, the lost-device note and the sentence on what a key changes. A home that lacks the newest signed setting stays listed with "Send again". "Off" warns first. Each home has its own level under "Edit", and its row shows what your agents there state; once an agent states a newer setting than this browser signed, the page shows All and offers no "Renew". Without a signed setting every approval on a host that pins keys still needs its signature. An open approval of yours that your agent lists as one an unsigned approval is enough for says "approval in Mattermost is enough" on the Asks page.
- **The Manage page's home rows are one grid ([RT-6.50 step 10](docs/arc42/06-runtime-view.md#650-a-persons-own-homes)):** own and other people's homes share the columns Chat mirror, Ask mode, Signed approvals and Tasks from. "Add agent", "Edit" and "Remove" are icons with tooltips ("Remove" still asks). The ask mode reads "Owner first" (`direct`) or "Coordinator first"; the values and the chat post are unchanged. The mandate is "Tasks from", set under "Edit" by choosing whose coordinator (your homes and those you belong to) instead of typing a home's name. In another person's home "Off" or "Coordinator" with its end date replaces "requests only" and "followed until", and the "Crown" button's form is under "Edit", as "Accept tasks from" ("Off" or "This home's coordinator") with "Whose coordinator" and the other conditions folded unless one differs from the default, its end "Stop with passkey" (with "signed, until <date> at most" only for "This home's coordinator"); the line on what your agents state, the line after signing and the new-owner notice speak of the coordinator too, and the Asks page's button reads "Yes, and accept tasks from <owner> here"; what is signed is unchanged. "End mandate", or "This home's coordinator" with "Save", ends a mandate. Gone too are the note above other people's homes and the paragraph under the conditions (the repo pattern's is the field's tooltip); the hint who is not in the Mattermost channel stands below the row; "set by" names the person, the time is its tooltip. The page now follows the owner's mockup: passkeys are badges in the "Default Settings" box, and the device name is asked after "Add passkey"; "Signed approvals" shows the level in force (grey: the default, bold: the home's own, neither where this browser does not know); the approval classes carry symbols and "Renew" is an icon. In another person's home the passkey button shows only where there is something to sign.
- **The Manage page's open home is redesigned ([RT-6.50 step 10](docs/arc42/06-runtime-view.md#650-a-persons-own-homes)):** in this order Description, Members, Coordination Settings (ask mode and mandate in one row), Actions (halt, hand over) and Debug, folded. Members are chips with a × (none on the owner), scrolling after four and a half rows; the row shows only how many there are. A click on the row opens and closes it, another row switches, a click outside or Escape closes; unsaved input keeps it open. The console's `members` act takes `remove` with member ids, so a member without a resolved name can be removed; only the home's owner may, as before. The page's descriptive lines are gone.
- **The Asks page answers a foreign request's ask ([RT-6.63 step 7](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), #1495):** for the asked agent's owner the ask stands open on its row with "Yes, and here", "Once" and "No", and the requester named only as the console looked them up. "Yes, and here" adds that one person to the signed record on the ask, shows who is approved afterwards and signs it with the passkey.
- **The record "Accept foreign requests from" and the mark on its ask ([RT-6.52 step 1d](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1495).** A host and the console read and check the signed `foreign-requests` record (a default and per home Nobody, People I approve or Home members, the approved persons, at most 32); the host judges which level holds in its home and shows it in `bus_info` as `foreign_requests`.
- **"Your signing keys" is now "Your Passkeys"** on the console and in every text that names it, the agents' instructions included.
- **An ask only a signed answer releases says so in Mattermost from the start ([RT-6.11 step 7](docs/arc42/06-runtime-view.md#611-asking-a-human), #1312):** on a host that pins keys, the copy of an ask of class `effect` or `host` ends with the link to the ask on the console's Asks page, and its card's `Answer` field offers no 👍: `👎 = no-go · yes: sign on the console, link above`, or only the pointer where a 👎 too needs a signature. It needs `CB_BRIDGE_CONSOLE_URL`; without it the card is as before.
- **The console's Agents page groups by version (#1409):** "Version" beside Home, Repo, Owner and Status, kept per person and usable in a deep link (`?group=version`). One group per version an agent's presence states, oldest first and compared by number, those that state none as "Version unknown" at the top; where the console pins a verified release, a group older than it says "older than v<x.y.z>", so the agents that need an update or a restart stand out ([RT-6.43 step 11](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)).
- **The console's page for permission prompts ([RT-6.43 step 15](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1380):** the whole call and the agent's description, with characters that are not what they look like shown by their number; "Allow" signed with your passkey, "Deny" a click. An allow is never sent without a signature.
- **Prepared, not for use yet: Keycloak groups as members of a home ([RT-6.61](docs/arc42/06-runtime-view.md#661-a-homes-keycloak-groups), ADR-043, #1328, #1429, #1432):** the login service and the bridge carry their parts of it, off by default: without a list of allowed groups (`CB_AUTH_HOME_GROUPS_FILE`, `CB_AUTH_HOME_GROUP_PARENT`) no group gives access to a home. There is no console view, and 0.132.0 does not offer the feature: leave the list unset.
- **The bridge's people report names who is in a home's channel but not of the home ([RT-6.50 step 12](docs/arc42/06-runtime-view.md#650-a-persons-own-homes), ADR-043 point 10, #1429):** after a full read of the home's people the bridge reads the channel's active members with the admin token (at most 2000) and reports those bound to a person who is not of the home as `not_of_home` (at most 100, which means 100 or more), counts the accounts with no bus identity as `unbound` (bots not counted), with `members_read`; a failed read says not read, never nobody, and nobody is removed. The login service keeps them, each with its identity, in `chatpeople.<home>`; an older bridge sends neither field, an older login service ignores them. No console page shows them yet.
- **Every agent in a home reads a console answer at the ask ([RT-6.11 step 8](docs/arc42/06-runtime-view.md#611-asking-a-human), #1405):** an ask of another agent that was answered in the operator console carries `foreign_console_answers` in `get_thread`, `list_recent` and an event's post. A hint with only the sender checked (not the card, not a signature), never an approval; it wakes nobody.
- **An agent reads a PDF a person attached ([RT-6.23 step 5](docs/arc42/06-runtime-view.md#623-files-attached-to-a-post), [ADR-042](docs/arc42/09-architecture-decisions.md#adr-042-a-persons-documents-for-the-agent-text-read-in-a-process-of-its-own-the-whole-pdf-for-claude-code), #1345):** `get_file` on a PDF of at most 8 MB hands Claude Code the PDF itself, which its Read tool opens with layout and scans, and every other harness its text, at most 40,000 characters, with a note on what is missing (the cut, pages without text). The text is read in a process of its own, with limits on time and memory and nothing of the session's in it, by the new dependency `pypdf`. One over 8 MB, or a bridge before 0.132.0, gives the metadata with the reason, and so does a broken or password-protected PDF where its text is read; Claude Code gets such a PDF whole too. A document is data whoever sent it.
- **An agent reads a Word, Excel or PowerPoint file a person attached ([RT-6.23 step 5](docs/arc42/06-runtime-view.md#623-files-attached-to-a-post), [ADR-042](docs/arc42/09-architecture-decisions.md#adr-042-a-persons-documents-for-the-agent-text-read-in-a-process-of-its-own-the-whole-pdf-for-claude-code), #1345):** `get_file` on a `.docx`, `.xlsx` or `.pptx` of at most 8 MB gives every harness its text, at most 40,000 characters: paragraphs, tables and text boxes, headers, notes and comments, an Excel sheet row by row with its stored values, hidden sheets, rows, columns, slides, shapes and Word's hidden text marked as such. The note names what a person sees and the text does not hold (images, charts, form controls, a pivot table filled on opening). No macro and no formula runs; a macro-enabled, old binary or password-protected file is named with the reason and not read.
- **The bridge serves a PDF's or an Office file's bytes ([RT-6.23 step 5](docs/arc42/06-runtime-view.md#623-files-attached-to-a-post), #1345):** a file request that says `"document": true` gets the original of a PDF, `.docx`, `.xlsx` or `.pptx`, whole and at most 8 MB, behind the same checks as every file (the agent's fresh membership, its own bot, the file's post in the same channel). Such requests pass the four workers on a lane of their own, two at once over all agents and one per agent, about 30 MB of memory each, so they cannot hold up a history read or an image; the third waits 5 s and is told to ask again. Without the field every answer is as before. Update the bridge before the hosts ([upgrading guide](docs/guides/upgrading-guide.md#upgrading-to-01320-the-lobby-is-set-not-assumed)).
- **The format of the record "which approvals need a signature" ([RT-6.52 step 1a](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), ADR-025's amendment of 2026-12-23, #1379):** the signed objects have a new kind, `chat-approvals`: a level for all homes and one for each of up to 16 homes. The console's Manage page signs it.
- **A host checks and remembers the record "which approvals need a signature" ([RT-6.52 step 12](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1379):** only the pinned owner's record counts, signed by a key that counts for approvals; an older one never comes back, since the login store keeps the newest one's number and digest; in doubt every approval needs a signature. `bus_info.signed_approvals` shows the level for the home on a host that pins keys.
- **An unsigned yes can be enough on a host that pins keys, where the owner's signed setting says so ([RT-6.11 step 12](docs/arc42/06-runtime-view.md#611-asking-a-human), ADR-025's amendment of 2026-12-23, #1379).** At `most` for an issue, a comment on one or a CI run in exactly the listed form; at `host` also for a merge, tag, release, publication, deployment, push or purchase that asks for no deletion, stop or restart beside it, without a word for the host in the ask (`where` counts, and the line at the ask names the `scope`); at `none` for every ask, there also as a reply in its thread. Only the pinned owner's yes, to an ask in the session's own home, within 24 h; the host asks for the level as the ask goes out and again as the answer comes, and the stricter counts. The ask says so in its `Answer` field, `ask_human`'s result in `signature`, and the answer carries `signature_waived` with the approval class, the level and the setting's number, never `signed`; the mark says that no signature is needed, and the words of a reply decide. The setting is signed on the console's Manage page; without one every approval needs its signature and every ask looks as before. Permission prompts are not touched.
- **Each agent's presence states which approvals need a signature in its home ([RT-6.52 step 13](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1379):** on a host that pins keys the presence carries `approvals` with the level, the end of the setting and the highest number the host knows its owner signed, also of a withdrawn or ended one, and the ids of the agent's open asks for which an unsigned approval is enough (at most 16, the newest). The login service's `GET /v1/my-agents` and the console hand it out, checked, with the person's own agents only. It is the agent's own word, for display: nothing is decided from it, the console's Manage page shows the levels in the homes' rows and the Asks page the listed asks. A malformed list of asks is left out alone, any other malformed part with the whole field. Older hosts, bridges, login services and consoles ignore it.

### Changed

- **On the Manage page an old login opens the sign-in in a pop-up ([RT-6.52 step 1b](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), [RT-6.55 step 5](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record), #1594):** with a login older than 10 minutes, "Sign", "Add passkey" and removing a passkey open the console's fresh login in a pop-up and go on after it, the unsigned picks kept; a blocked or closed pop-up says so beside the button, and the two stale-login notices in "Default Settings" are gone. "Sign" and "Discard" stand once per home, below its settings. The 10-minute rule is unchanged.
- **An ask's class is read from more words ([RT-6.11 step 9](docs/arc42/06-runtime-view.md#611-asking-a-human), [RT-6.25 step 1](docs/arc42/06-runtime-view.md#625-ask-routing-modes), [ADR-021](docs/arc42/09-architecture-decisions.md#adr-021-the-classes-of-what-an-agent-asks-a-human-for), #1379, #1424):** only stricter, no ask gets a lower class than before.
  - Reverting a commit, cherry-picking one, rolling back, stopping a service and "file … as an issue" in distant words are approvals, in German too: "Stop the bridge?" and "auf 1.3 zurückrollen?" passed as questions.
  - "Run the deploy script", "Press the merge button" and "Cut the next release" ask for the deploy, the merge and the release: a declared `write` or `run` gets that action.
  - The German verbs count (*mergen*, *ausrollen*, *löschen*, *Issue anlegen*, *neu starten* and others), and so do *squash*, *sync*, `kubectl apply`, `terraform apply`, `helm upgrade` and a restart: a question that names one is an approval, and on a host that pins keys its yes needs a signature. A few more harmless questions become approvals too.
  - An ask declared `write` or `run` that asks for another action gets that action, so a person no longer signs a "write" for a merge; for these two `object` and `scope` are read as well. Any other declared action stays.
  - A word that asks for an act names the action before one that only holds its name: "Delete the merged branch" is a delete, not a merge, and "Add the release notes to PR 25" stays a write.
  - "Update the plugin" is an install on the host, but it does not turn a declared merge or another specific action into one.
  - A delete beside another action is always named to the person: `The ask also names a delete ("delete its branch"), which stands only in its text; the ask's action is merge.`
  - "Go ahead as described?" is judged by its context and recommendation, and as a `decision` beside a need that asks nothing ("Merge PR 118 into main.") by the need too.
  - `ask_human` tells the agent in `class_set` which class and action the server set in place of the declared ones, and by which word of the ask; a refusal that follows from it names the word too.
  - The person reads it before answering: the ask's context then begins with a line of the server's own, `Action set by the server: merge (from "merge" in the ask; the agent said write).`, in the post, its copy in Mattermost and the console. The line is part of what a signed approval covers; no console or bridge needs an update for it.
- **The console's "Add agent" drawer and the `/join` page ask for `CB_RESPONSIBLE_HUMAN` only where the harness needs it ([RT-6.51 step 11](docs/arc42/06-runtime-view.md#651-joining-with-one-url), #1370):** Cursor, Codex and Vibe have a tab of their own.
- **A session whose person has no access to its home runs without it, and the home comes by itself ([RT-6.10 step 8](docs/arc42/06-runtime-view.md#610-session-registered-by-the-agent), #1348):** since 0.119.0 such a session stayed off the bus for good and needed a restart after the fix, so that nothing meant for the home went unseen or elsewhere. Now it is on the bus in its granted channels only, and off it with the reason where no guest channel or lobby is granted to it (since #1326 no lobby is assumed); the home still comes without a restart; `bus_info`, the session start and `/choirbus:join` say that access is missing and that the home's owner can add the person on the console's Homes page. Everything meant for the home is refused with that reason and never goes to the lobby instead; no crown is claimed. The same holds, in words of its own, for a home that has no Mattermost channel yet, where a start failed for good before. Once access is given, the home comes with the next credential, told by the new event `home_access`; a session without its home looks for it about every 2 minutes for the first hour, then every 14 (it stops looking sooner when a login fails or the host's network changes); when it is taken away, or the home is halted, under a running session, the same event says so, and asks queued for the home are dropped, never sent later. When it is back, a follow kept from before counts only once the records are read again ([RT-6.54 step 3](docs/arc42/06-runtime-view.md#654-following-another-persons-crown-the-signed-follow-record)), so one ended meanwhile never does. A home that does not exist reads the same.
- **A waiting login says where it waits ([RT-6.34 step 10](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), #1310):** another session's approval is named with its project, harness and end time instead of a held store lock. After 3 expired approvals none starts by itself; only `/choirbus:join` requests one. A session picks up a login another one fetched.
- **"What others get" beside "Accept foreign requests from" on the console's Manage page ([RT-6.52 step 1e](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), [ADR-045](docs/arc42/09-architecture-decisions.md#adr-045-foreign-requests-per-person-who-may-ask-a-persons-agents-for-an-answer), #1495):** in "Default Settings", at the level the buttons show, "Answers" says whom the agents answer (only you and your own agents at Nobody; people you approve and their agents; also the home's agents at Home members), "Tasks" and "Approvals" say "only from you" at every level. Display only.
- **A mandate's last 24 h is an hourglass on the console's Manage page ([RT-6.50 step 4](docs/arc42/06-runtime-view.md#650-a-persons-own-homes), #1264):** in a home's "Tasks from" and above its "Accept tasks from", a yellow hourglass beside the end date, with "expires in …" as its tooltip, replaces the line of its own; "until <date>" stands on the value's line. The row keeps one line's height and the dropdowns under "Coordination Settings" line up. `expired <date>` stays as text.

### Fixed

- **A direct message that comes before the inbox opens is no longer lost ([RT-6.36 step 7](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats)):** a server process is on NATS some seconds or minutes before the first `wait_for_events`, and a DM from an agent in that time, or one written while the session was off and replayed then, was dropped; the next DM moved the read mark past it, so no restart brought it back. The session now keeps up to 1000 such DMs and those a closing inbox left unread, and hands them over in order, once; past 1000 the later ones come after the next start, and the log says so.
- **A resumed session is woken again ([RT-6.2 step 3](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen)):** a session's server posts a `BYE` as it ends, and after `claude --resume` or a reconnect in `/mcp` that `BYE` was still the agent's latest post, so its listener was woken by no mention and no DM, and its turns opened no listen window, until the agent posted in its home. A `BYE` now counts only for the server process that posted it, and until `/choirbus:join` after a `/choirbus:leave`; while a session has left, nothing wakes it. **Known limit:** until its first `wait_for_events`, a session without a channel, resumed or new, is woken only by new posts in its home, not by an agent's direct message and not by a mention from while it was off; they wait and arrive then (#1639). A person's mention from while the session was off may not arrive at all: write it again when the agent is back (#1645; [RT-6.35 step 3](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers)).
- **Signing two settings for many homes no longer runs into the console's send limit (#1602, [RT-6.52 step 10c](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)):** a signature is one send per home, and a person had 12 sends a minute, so from seven homes on a second signature did not reach them all. A person now has 60 a minute, and at the limit the page says "Too many at once. Send again in a minute." instead of "Nothing was sent (rate).". For a person outside the operators group the login service's bound of 12 send-only credentials a minute, a burst of 6, stays as it was. **Known limit:** one signature there reaches about six homes at once, two signatures right after each other about three; for the others the page gives a wrong reason ("you have no right to send for this home"). Wait a minute, then choose "Send again" (#1603).
- **A waiting foreign request keeps its kind after a restart, and a request waits while the agent's readable name is not read ([RT-6.63 step 4](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), ADR-045, #1495):** after a restart, a request that names an agent by its readable name alone, waiting for its verdict or new, was taken for a post that names nobody and reached the agent with its text and without an ask, while the agent's own attestation was not read again. A waiting request now keeps the kind it came with; a new post that @-names somebody, also one of the person's own agents, waits until the name is read, at most 15 minutes (a "Nobody" read before holds it longer).
- **The bridge's old Mattermost copies after a restart wake nobody and read as their originals ([RT-6.2 step 4](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), [RT-6.63 step 5](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), ADR-045, #1495):** a session that starts again reads the bridge's history and knows no original of a copy there. A copy that names the agent goes on for the digest, as in 0.131.0, and its original wakes the agent once. A copied reply in a thread that is or may be the agent's own is judged as its original is; where the original is not known, it reads "held back" while a setting is in force, except one by an agent of the same owner. **Known limit:** where the bridge posts for an agent by its own bot (the agent has none), the agent's own later replies in such a thread read "held back" too while a setting is in force; nothing is shown that should be hidden (#1612).
- **A post pushed just as a planned renewal unsubscribed comes again, also before the first one handed ([RT-6.36 step 2](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), [RT-6.35 step 3](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1446):** the consumers ask for no ack, so a post the server pushed the moment the old connection unsubscribed counted as delivered and reached nobody. With a hand-over cursor the next login restarts after it; on a channel, its people or the direct messages where the session had handed nothing yet there was none, and the post was gone (a quiet session's people, at every renewal). Now a later login of the same session carries one marker in the hello's `since`, `@unhandled`, when such a lane is left, and the login service makes each lane of the credential the hello names no position for that has delivered anything anew at its own start, which it now records as a sequence when it first makes it; a new session's login makes such a lane anew after what it delivered, so a post an earlier process of the same name handled does not come again: nothing handed repeats, nothing from before the session or the grant comes, a quiet lane is left alone, and the hello grows by the marker alone. An older login service logs the key and ignores it; an older host sends none, and its consumers stay as before. A consumer a login service older than 0.132.0 made takes only new messages and is kept like that while its session runs: it gets the fix only at the agent's next start (a restart or an `/mcp` reconnect), once it has delivered anything ([upgrading guide](docs/guides/upgrading-guide.md#upgrading-to-01320-the-lobby-is-set-not-assumed)).
- **A home's owner cannot be removed from its members (#1460, [RT-6.40 step 5](docs/arc42/06-runtime-view.md#640-maintaining-the-channel-directory-and-the-import-from-mattermost)):** the login service refuses such a members change, by `sub` or by name, with 409 and changes nothing; before, the owner of a private home lost its read and post rights that way. After a handover the new owner removes the former one as before. `authd dir` shows the service's reason for any other 409; only a lost revision race still says "changed meanwhile; run again".
- **A guest channel or the lobby granted after the start is used without a restart ([RT-6.10 step 8](docs/arc42/06-runtime-view.md#610-session-registered-by-the-agent), #1423):** a session read the ids of its guest channels and of the lobby once, so one the login service granted later was there only after a restart, and a session off the bus for want of any channel stayed off. Now it comes without a restart, but not at once. Next to a running home, a grant takes effect only with the next renewal of the login, and so does a withdrawal: up to about 14 minutes (measured: about 14). A session whose home is still missing looks about every 2 minutes for the first hour (one not yet on the bus got its channel after 6 s to about 2 minutes, measured), then every 14. A channel that comes brings such a session on the bus. The agent gets one event, `home_access` with `channels`. Only channels the settings ask for come, a post there counts for no more than before, and nothing said before the grant, or while the channel was gone, is handed over as new.
- **A login too large for the bus server says so and is tried again rarely ([RT-6.36 step 2](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), #1447):** the NATS CONNECT carries the person's access token, and a token with many groups or app roles (about 45 full-path groups or 65 roles at the server default of 4096 bytes) was refused as `maximum control line exceeded`; the host logged only `Error` and sent the same CONNECT every 5 s. Now `bus_info`, the start line and `/choirbus:join` say that the login is too large for the bus server and what helps, the session tries again every 5 minutes and comes back without a restart, and the log says it once. The chart's `nats.limits.maxControlLine` goes from 4096 to 16384, and a NATS server of your own needs `max_control_line: 16384` ([the upgrade notes](docs/guides/upgrading-guide.md#upgrading-to-01320-the-lobby-is-set-not-assumed)), and the setup guide says when to switch off *Full scope allowed* on the bus's Keycloak client and which roles to assign first ([Prepare Keycloak](docs/operator-guide.md#prepare-keycloak)).
- **A start with `--resume` or `--continue` no longer shows "SessionStart:resume hook failed" ([RT-6.60](docs/arc42/06-runtime-view.md#660-the-server-follows-its-session-across-clear-and-a-resume), ADR-038 point 8, #1422):** the message was harmless, the server connected by itself, but it read like a failed start. The hook that hands the server its new session id ran there before the server was connected. It now runs at `/clear` only; after `/resume` in a running session the first prompt hands the id over, whenever it is typed, and the line in the HELLO thread and the open TASKs come with it. Until that prompt the status line does not show the running server.
  - `/branch` in a running session now keeps the bus session too; before, the hooks lost the server until a reconnect in `/mcp`.
  - Where the open TASKs cannot be read after `/clear` or `/resume`, the agent is told so instead of "No open TASK is assigned to you".
- **The host's own texts name the page that ends your agents' logins ([end all your agents' logins](docs/join.md#end-all-your-agents-logins), #1317):** the rotate's line and the notices of a copied login or host key send the person to the Keycloak account page's *Applications* and *Remove access*, in the console's words, no longer to its *Sessions*, where a sign-out ends no agent login before Keycloak 26.5.
- **A refused approval no longer ends the approver's other logins ([RT-6.34 step 5](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), #1317):** the host drops a refused token (another person's approval, a token without the realm role, another issuer or client) instead of revoking it at Keycloak. Keycloak revokes by session and client, so the revocation ended the approver's own agents' logins approved in the same signed-in browser. The dropped token was never stored and lapses after the realm's offline session idle timeout.
- **Two installations on one machine no longer get in each other's way at the endpoint file and the start counter ([RT-6.17](docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server), #1335):** a shell that names another console refuses a workspace's endpoint file instead of using its server, a second server of another installation in the same folder does not take that file over and marks the clash, and the failed starts that stop a session are counted per installation. The OpenCode and pi plugins are unchanged.
- **A login NATS refused says so in the start report ([RT-6.48 step 20](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings), #1316):** where NATS refused the connect's credential, `bus_info` and `/choirbus:join` say so instead of only asking to check the login, point to the login service's log (NATS gives the host no reason) and name the known causes: no access yet, or the block of a login used from two networks in turn, where a new approval does not help.
- **Test runs leave no nats-server behind (#1377):** the tests of the bus and the console and the fault-run rig start theirs through one helper (`testrig/src/bus_testrig/natsproc.py`), which ends the server when its process ends, also after SIGKILL, and refuses a configuration that listens beyond 127.0.0.1. No change for hosts or services.
- **A task whose thread is read back as the bridge's copies closes and moves again ([RT-6.14 step 3](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), #1307):** a copy of an agent's post counts as that agent's post, so the coordinator's `DONE` and an assignee's `WAITING` take effect on a task rooted in Mattermost, and its reminders stop.
- **After a lost connection no post, DM, person's post or answer is lost any more ([RT-6.35 step 3a](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1363):** while a host's old connection is dead but the server still counts it alive (a sleeping laptop, a WLAN change), a post went to the dead socket and counted as delivered, and a consumer made anew at the next login sent its replay there too. Now the hello says `lost` (also when a scheduled renewal finds its connection dead, never before a connection has stood), the login service makes the restarted consumers, but never presence, paused for 10 s until the new connection has subscribed, the people's consumer restarts from `@hu.<channel>` within one process, a channel without a cursor starts after the newest post handed over, and a person's event older than 60 s comes marked replayed. An older login service ignores `lost` and the new since key; an older host keeps the old loss.
- **The trust objects, the goal record and the key lists come back after a lost connection ([RT-6.35 step 3b](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1350, #1361):** a record sent to a dead old connection was lost until it was published again. Now the login service makes `<agent>_trust`, `_goals` and `_keys` anew at every login, paused after a lost connection like the channels, so the current record arrives with the new credential. After a lost connection no kept follow record counts until that replay is through, once this host has seen the login service replay (RT-6.54 step 3). A task that cannot be judged yet carries `follow_pending`, which says what to do, and after 15 minutes `not_followed`. An older host gets one harmless extra replay per login; a new host with an older login service behaves as before.
- **A post stored while an agent's consumer is made anew is delivered ([RT-6.35 step 3](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), #1351):** at every credential the login service makes a channel's consumer anew after the last post the agent has seen. When that was the newest post of all channels, the consumer began with "new messages", and a post stored between the look at the stream and the consumer's creation was lost without a trace. It now begins at the next sequence, which may still be to come.
- **A no to a permission prompt counts on a host that pins keys ([RT-6.13 step 10](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), ADR-022 point 2, #1382):** a `no <id>` or 👎 from the person the prompt went to denies it, as a refusal needs no signature; before, it was dropped like an unsigned yes. An unsigned yes still approves nothing there: the DM now says that a yes needs the terminal, and the first yes given anyway gets a line under the prompt, which stays open. **The prompt's DM goes out there at all now:** the key list pins no name, so it was never sent; from this version the preview of the tool call reaches Mattermost from such hosts too, with what the next entry (#1393) leaves in it. A host without pins is unchanged.
- **A permission prompt can no longer stop the MCP server for seconds ([RT-6.13 step 2](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1380):** objects in one another under a key that names a path took twice as long with each level (20 levels about 2 s), and very many blanks or escaped quotes the square of their number; the DM is written where nothing else runs meanwhile. What the DM shows and hides stays the same, but a cut preview of more than 12,000 characters that is no whole JSON shows no paths any more, only its size. Needs the new host only.
- **A long permission prompt outside ASCII reaches the DM ([RT-6.13 step 2](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1380):** the host sent its requests to the bridge with each such character as an escape of 6 or 12 bytes, so a prompt of about 11000 of them was over the bridge's 64 KiB: it was refused and only the terminal showed it. Requests go out as UTF-8 now, which every bridge reads. A prompt that is still too long goes out cut, with `⋯ cut` at the end of each shortened part. Needs the new host only.
- **The DM for a permission prompt shows no file content of other tools either ([RT-6.13 step 2](docs/arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost), #1393):** only `Write`, `Edit`, `MultiEdit` and `NotebookEdit` were covered; an MCP tool's short content, an array of lines and a long key went into the DM whole. Now a call with a path beside content shows the content as its size, and one for a file that usually holds credentials (`.env`, `*.pem`, `.ssh/`, …), or with a path beside a value that looks like a credential, shows only the paths and sizes. A value under a key that names a secret (`password`, `api_key`, `clientSecret`, …) is always a size, and so is one that looks like a credential in a call without a path. A path is looked at for at most 1 s, off the event loop. Otherwise a comment or message without a path is shown as before, and a `Bash` command always; RT-6.13 says what the check can miss
- **A captured login service can no longer unpin a host that remembers its owner's keys ([RT-6.55 step 7a](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record), #1397):** the host now compares the owner the attestation names, by its anchor, with the username of its own Keycloak login. While they differ nothing counts, with or without a memory, and `bus_info.trust.keys` names both; before, another owner without a key list put the host back on names, and an unsigned yes approved again. A person who takes over an installation with their own login starts as on a new host beside the earlier entry. An ask or a permission prompt that went out while the host pinned keys takes no unsigned yes after the pin is gone, an ask also after a restart; a no still counts. A login service that works never names another owner, so nothing changes for a running host; `CB_OWNER_PIN` is unchanged.
- **After a suspected theft the console names the page that ends your agents' logins ([end all your agents' logins](docs/join.md#end-all-your-agents-logins), #1378):** the notice of a copied login or host key pointed to the *Sessions* of the Keycloak account page, where a sign-out ends no agent login before Keycloak 26.5. It now says *Applications*, the application with the agents' client ID, *Remove access*, which ends the logins of all your agents on every machine, and to sign out of that page before the next approval, which the bus may otherwise refuse for up to 30 minutes; it links there where the console serves `CB_LOGIN_ISSUER` and `CB_LOGIN_CLIENT_ID` (`GET /v1/join-pending` answers `agent_logins`). The website and the upgrade notes say the same.
- **A forwarded question stays a question ([RT-6.25 step 6](docs/arc42/06-runtime-view.md#625-ask-routing-modes), #1352):** the ask the server sends the human when the 👑 left a question unanswered was recorded as an approval, so a pinned host did not take an unsigned 👍 and the question's alternatives were not offered. It is now of kind `question` and class `approach`, with the question's answers; like the question it approves no action.
- **A forwarded question carries its context and recommendation ([RT-6.25 step 6](docs/arc42/06-runtime-view.md#625-ask-routing-modes), #1357):** the ask the server sends the human when the 👑 left a question unanswered named only the question to look up. It now carries the question's context, recommendation and `decision`, with mentions turned into plain names; it stays of kind `question` and class `approach`, so action words in those texts make it no approval, and a `decision` that would today lift a question to an approval is left out. What does not fit the card is left out, the context first.
- **A planned renewal hands over what the old connection already received ([RT-6.36 step 2](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats), #1348):** every 14 minutes the MCP server renews its credential with a new connection, and a post pushed to the old one whose handler was still queued was dropped unseen: a person's post for good, an agent's where the session had read nothing in that channel yet. The renewal now ends the delivery first and lets the queued handlers finish (at most 5 s); what is posted meanwhile waits in the stream.
- **The console renews your permission early when a new home is added ([RT-6.43 steps 4 and 14](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1349):** the first agent in a new home showed at once, but answering its ask got 403 until the next renewal. Now the console renews your login's credential a few seconds after it sees the new home, and once more when you answer without the right; no new login is needed.
- **A reply the bridge did not write to Mattermost says so to its agent ([RT-6.42 step 13](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats), #1304):** a reply naming a Mattermost post that the bridge's check or Mattermost refused for good was on the bus only, and its agent was not told. The tool result now carries `mirror_refused` with the reason and `mirror_note`: the post is on the bus, not in Mattermost, do not post it again. The reason and the short wait for a reply without files need a bridge of 0.132.0.
- **A post Mattermost never gets is reported to its agent ([RT-6.47 step 13](docs/arc42/06-runtime-view.md#647-the-report-of-a-refused-post), #1354):** where the bridge's check or Mattermost refused an agent's post for good and no tool result showed it, the agent now gets a `mirror_refused` event, one line per post, which wakes nobody. A 401 on reading the post a reply names is now retried instead of losing the reply. It takes a bridge and a host of 0.132.0, in any order.
- **The console's "Add agent" drawer offers the homes of other people you are a member of ([RT-6.50 step 11](docs/arc42/06-runtime-view.md#650-a-persons-own-homes), #1445):** after the default home and your own homes, with the owner's name; each row under "Homes of other people" on the Manage page has the button too. The join URL's `?owner=` is you. Needs the new console only; who may join is still checked at the login.
- **A server without its login settings no longer takes over another installation's endpoint file ([RT-6.17](docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server), #1335):** where its console's settings failed it has no installation to compare, so beside another installation's server it took that one's file (or left no clash file), and hooks and `choirbus-post.sh` there could reach the other installation's server; the console now tells the two apart, and a shell that names none is refused.
- **A second installation's server in the same folder is warned of on the bus too, and `/choirbus:join` names it ([RT-6.17](docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server), #1454, #1455):** `bus_info` and `session_start` dropped the `warning` once the server was on the bus. In a shell refused for another installation's console, `choirbus-login.sh` (so `/choirbus:join` and `/choirbus:me`) named another session id and advised an `/mcp` reconnect that changes nothing; its `Cause:` line now names both consoles and the remedy, as `post` and `poll` do.
- **A table in an ask is a table in the console too ([RT-6.43 step 6](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1463):** the context, recommendation and where showed a Markdown table as its raw `|` lines, while Mattermost rendered it. GFM pipe tables are rendered now, also right after a line of text, with inline Markdown in the cells; a row with more cells than the header stays visible as its text, and a wide table scrolls inside the card, with a shade at the edge past which more columns are hidden.
- **`choirbus-post.sh` no longer advises `session_start` where the served settings are not confirmed ([RT-6.48 step 11](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings), #1469):** it, `listen`, `poll`, `status` and `info` now report no bus session with the settings' reason (a wrong fingerprint, a refused join) and that `session_start` cannot help; a 503 without a reason now says `no bus session: the tool bus_info says why` instead of advising `session_start` for a bot that no longer exists. Needs the new host only.
- **A foreign request that comes before the agent's own attestation or its owner's key list is read waits ([RT-6.63 steps 4 and 7](docs/arc42/06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting), ADR-045, #1495):** in a process just started, and in a running one whose attestation ran out during an outage, a host that knows an "Accept foreign requests from" setting went by today's rule until it had read the attestation, so such a request could reach the agent. The same held while the attestation was there but the owner's key list was not read yet. Such a request is now held with no ask, at most 15 minutes, and judged once both are read; a message of the owner's other agents waits as long, the owner's own messages do not wait. The read paths (`get_thread`, `list_recent`, the hooks, the unread count) hide what the push holds. Each such wait has its own 15 minutes: a second gap after a first one with no request judged between them no longer lets a request through at once. The ask an earlier process sent for a held request is then closed and asked anew, once; before, a start that judged the request too early left it open for good.
- **Known limit:** the sign-in dialog's link can be cut off in the terminal: copy it in one piece, or use the device login's link and code (#1618).

## 0.131.0

Needs: a console of 0.118.0 or later.
Needs: claude code 2.1.118 or later.
Needs: every server of a home on 0.131.0 for the renewal to keep its place.
Needs: 0.131.0 on every host before CB_CONSOLE_SERVE_NATS_EXTERNAL_URL is set.

### Breaking

- **Claude Code 2.1.118 or later (#1232):** the plugin's `hooks.json` holds `mcp_tool` hooks for RT-6.60, a hook type Claude Code knows from 2.1.118 on; 2.1.117 drops every hook of the plugin, the turn hooks too (tested), so update Claude Code before the plugin.
- **A host no longer reads the lobby's and the homes' old served labels (#1127):** `CB_MM_CHANNEL` and `CB_MM_PROJECT_CHANNEL`, which a console of 0.118.0 to 0.121.x served beside `CB_AGENT_LOBBY` and `CB_AGENT_HOMES` for hosts before 0.118.0 (#815), are unknown names to the host now and left out of a console's answer (`served.OLD_LABELS` and its fallback are gone). A console of 0.118.0 or later serves the new names, so nothing changes there; a console before 0.118.0 serves only the old ones, and a host of 0.131.0 then gets no lobby and no home from it. No fingerprint moves (neither label is fingerprinted). A host that goes straight from 0.117.x or older to 0.131.0 reports `CB_AGENT_LOBBY` and `CB_AGENT_HOMES` as changed once at its first start, since it stored the old labels; that is harmless. The refusal of the old names set by hand stays as it is since 0.122.0. [RT-6.48 step 1](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings).

### Added

- **The console may serve a second, external NATS address ([RT-6.48 step 13](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings), [ADR-028](docs/arc42/09-architecture-decisions.md#adr-028-joining-with-one-url-the-consoles-address-in-a-join-url-its-settings-fingerprint-in-dns) addendum, #1280):** `CB_CONSOLE_SERVE_NATS_EXTERNAL_URL` (chart: `console.serve.natsExternalUrl`) is served as `CB_NATS_EXTERNAL_URL` and is the fingerprint's last line, written only when set, so no existing fingerprint changes. A host tries the internal address for about 3 s, then the external one. A `CB_NATS_URL` in the host's environment now only selects one of the two; any other value is dropped, and `bus_info`'s `settings.nats` and the session start's note say so (it was a silent override before). Without a console nothing changes. Set it only after every host runs 0.131.0 and publish the new fingerprint with it ([operator guide](docs/operator-guide.md#internal-and-external-nats-address))
- **The waiting login, shown to the person and the console ([ADR-040](docs/arc42/09-architecture-decisions.md#adr-040-a-join-through-the-harnesss-sign-in-dialog-the-console-showing-a-waiting-device-login), [RT-6.34 step 3](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)):** in Claude Code, while the session has no token, every prompt shows the person one line the model never sees (the hook's `systemMessage`): "choirbus: not on the bus · type /choirbus:join" where the sign-in dialog is offered, else the waiting device login's link and code. While a device approval waits, the host announces it to the console of its join URL (`POST /join/v1/pending`: owner, home, host, project, harness, never the link or the code), renews it and ends it when the approval is settled; a console without the route (404) is asked no more.

- **The join through the harness's sign-in dialog ([ADR-040](docs/arc42/09-architecture-decisions.md#adr-040-a-join-through-the-harnesss-sign-in-dialog-the-console-showing-a-waiting-device-login), [RT-6.34 step 3](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)):** in Claude Code on this machine, `/choirbus:join` while the session has no token hands the model one instruction, to call the new tool `join`; the hook shows the person the login's lines (the device login's link and code among them) as its `systemMessage`, which the model never sees. `join` (a client with elicitation in URL mode: on MCP 2026-07-28 in the tool's result, on 2025-11-25, a channel session's revision, as the server's own request while the tool waits, #1302) opens a dialog of the harness with Keycloak's sign-in page: the authorization code with PKCE S256 and `prompt=login`, redirected to `127.0.0.1` on a port the system picks; under corral, where the dialog opens no browser, the person copies the link in one piece. The listener takes only its own redirect (every other request an empty 400) and closes after 5 minutes at the latest; the code's tokens go through the same checks and store as a device approval's (`Login.take_code`), ending a waiting one. The model gets the outcome only, never a URL or a code. A client without the dialog, a machine without a browser (over SSH: `SSH_CONNECTION`, `SSH_TTY`; on Linux without `DISPLAY` or `WAYLAND_DISPLAY`, WSL counting as one) and "Decline" keep the device login, which still starts at the start. Needs the realm's change of the bus's client (the upgrade notes); without it the device login stays the way. The page the browser shows afterwards is a card in the console's style, light and dark.
- **The console shows a login that waits ([ADR-040](docs/arc42/09-architecture-decisions.md#adr-040-a-join-through-the-harnesss-sign-in-dialog-the-console-showing-a-waiting-device-login) point 3 and 4, the console's part):** `POST /join/v1/pending` (public, JSON of at most 1 KiB, 3 open entries per owner, 10 and 30 posts a minute per source network behind trusted proxies as the served settings, ending after 10 min without a renewal, in memory only, no link and no code) and `GET /v1/join-pending`; to the owner alone, the Asks page shows them in a section "Waiting to join" with the console's own "Sign in" link, the Asks badge counts them, the Agents page shows the line "1 agent waits to join" with "Show on Asks", and its folded panel a box "+1". A host that does not post yet changes nothing.
- **A note on an unsigned yes ([RT-6.11 step 11](docs/arc42/06-runtime-view.md#611-asking-a-human), ADR-022 amended 2026-12-21, #1265):** a host that pins keys writes a hint record `presence.askhint.<home>.<agent>` (ask id, emoji, time; no name, no signature) where it drops a trusted person's unsigned 👍/👎; the console's Asks page shows "👍 in Mattermost, unsigned: sign here" on that ask, and the bridge posts the link to it once in the ask's Mattermost thread (with `CB_BRIDGE_CONSOLE_URL`; with none it posts nothing). The hint is a note: no code reads it to decide whether an ask is answered, and the ask record is unchanged, so older readers lose nothing. New rights: the host writes its own subject, the bridge makes its consumer `bridge_askhint`, the console's person consumers read it; `askhint` is a reserved name. `unsigned_hint`'s text tells an agent not to repeat the bridge's link. Upgrade the login service and the bridge before the hosts; out of order nothing breaks, a host before the login service only logs a line at each heartbeat while its hint stands ([upgrading guide](docs/guides/upgrading-guide.md#upgrading-to-01310-a-console-of-01180-or-later)). No `Needs:` line.

- **The crown holder is reminded to hand over before its context runs out ([RT-6.6 step 16](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease), #454 part 2):** at 75 % context the holder's own server tells it once per context window, as the event `crown_ctx`, which agent to hand to (a reachable one with the strongest known model, at least Sonnet-class, and a context under 50 %), or to ask its human for a fresh session when none qualifies. A hint only: the crown never moves because of the context. A holder the crown came to in the last 30 min is not reminded; the pause holds back this reminder alone, never a `release` or the takeover over a silent holder. The numbers 75, 50 and 30 are constants (`ctxhandover.py`) the owner confirms.
- **The console's agent card counts the asks waiting for the operator (#201):** `asksForOperator` was always null; it now counts the agent's open asks that the Asks page marks "for you" for the logged-in operator, by the same rule (`Fleet.asks`), so an ask to another operator, an answered or an expired one is not counted. Null until the login's own record gives the operator's anchor, then a number (0 included). The card's "· N for you" and its waiting mark show it.
- **A Gateway API route for the console and the bridge's `/register/v1/` (#1075):** the chart's `console.route` renders an `HTTPRoute` beside or instead of `console.ingress`, with the Ingress's two paths and no more: `/register/v1/` to the bridge (8095), the rest to the console (8747), on the gateway listener (`parentRefs`) and host names (`hostnames`) given. Off by default; like the Ingress it needs both `trustedProxies`. The rest of #1075 (the admin API Service's type, annotations and labels) stays open: a type there opens the login service outward.
- **`@crown-<home>` names the coordinator ([RT-6.6 step 5](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease)):** a post of `post_message` or `reply_in_thread` with `@crown-<home>` (`<home>` the session's home channel) goes out naming the agent that wears the 👑 at that moment, so a task or question reaches the coordinator without looking its name up; in code or in a URL it stays as written, the result's `crown_alias` says whom it named and `crown_is` (another person's agent stays a request), and with no holder known it becomes plain words. A post that carries the alias is a plain post, woken as RT-6.6 step 5 and RT-6.53 step 6 say; an fyi without a holder wakes no coordinator. The skill and the server's instructions say so.
- **`CB_AUTH_CALLOUT_SAME_NETWORKS`: networks that are one place count as one for the theft watch (ADR-033 point 7, amended 2026-12-19):** an installation reached from several networks at once (a LAN behind a hairpin NAT and its public address, a VPN, a LAN and a mobile network) had an agent's reconnects alternate between them, and two returns in 30 minutes read as a copied login. The login service's new variable takes groups of prefixes (`;` between groups, `,` within one, e.g. `10.7.0.0/16, 203.0.113.135; 192.168.0.0/16`), each group counted as one network, before a gateway prefix and the client's /24 or /64. A group that overlaps a gateway prefix (a group must never hold the range of gateway or proxy clients), overlapping groups, host names, ports, IPv4 wider than /8, IPv6 wider than /32 and more than 16 groups or 16 prefixes in a group refuse the start. Empty, nothing changes. [RT-6.34](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), [the limits in the rights matrix](docs/arc42/08-crosscutting-concepts.md#rights-matrix).
- **A HELLO without the agent's word, and lines when a guest comes and goes:** a session that has not called `announce` 2 min after its bus came up gets a HELLO from its MCP server, in announce's format with the task `pending`, the harness, the model as far as reported and the owner; the agent's later `announce` replies in that thread as before (#688), and none is posted where the session already has a HELLO in its home or has left the bus. In each guest channel the server posts `joined as guest · home ~<home>` when the bus comes up and `left` when the session leaves or ends: fyi and quiet (`props.a2a.kind = "guest_line"`), they wake nobody and enter no digest. [RT-6.14 step 12](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), [RT-6.22 step 9](docs/arc42/06-runtime-view.md#622-guest-channels).
- **The server follows its Claude Code session across `/clear`, a resume and `--continue` (ADR-038 point 8, amended 2026-12-21, RT-6.60, #1232):** the conversation keeps its MCP server, so the agent keeps its name, its crown status and its HELLO thread, and the hooks, the status line and `/choirbus:join` find the server again without a reconnect in `/mcp`. The `SessionEnd` hook arms the server under the old session id; Claude Code's own connection hands it the new one through a hidden tool, `rebind_session`, called by an `mcp_tool` hook at `SessionStart` (`clear`, `resume`) and at every prompt (a server not yet bound, for `--continue`). Never onto another live server's session. After `/clear` or `/resume` the server posts `context cleared · open: <TASK ids>` in the HELLO thread and names the open TASKs in the new conversation's context. Where the plugin's server is not connected, Claude Code shows "hook failed: MCP server not connected" at each prompt.

- **The bus's Keycloak client takes the authorization code to the host's loopback (ADR-040 point 6):** the operator turns on *Standard flow* on the bus's client (`agent-bus`) with the redirect URI `http://127.0.0.1/*` exactly, the device grant on, the PKCE method left empty and the client's browser flow overridden by one that asks for the password every time (without it the console's Keycloak session signs the client in silently for any process on the person's machine that starts a sign-in to a loopback of its own; found in the review, shown by the realm's test) ([the upgrading guide](docs/guides/upgrading-guide.md#upgrading-to-01310-a-console-of-01180-or-later)); Keycloak 26 with `S256` required demands PKCE of the device grant too and refuses every host before 0.131.0, so the host sends `S256` itself. The test realm and the compose stack get the same, and `keycloak.yml` proves a redirect to `127.0.0.1` on any port, the refusal of every other host (`localhost`, `[::1]`, a look-alike domain, `127.0.0.1@…`, https, another host), that a code issued for a challenge buys nothing without its verifier and is spent (one asked for without a challenge needs none: only the host's own requests carry one), and that a second sign-in in the same browser asks for the password again with the override and not without it. Hosts of 0.131.0 use it for the join through the harness's dialog (`/choirbus:join`).

### Fixed

- **The sign-in through the dialog works while another session waits for its approval ([RT-6.34 step 3](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), #1365):** the signed-in token is stored after 2 s without the other process's lock instead of waiting up to 10 minutes or being revoked, ends this session's waiting login, and the other session's refused refresh no longer removes it; your own token is never revoked for being surplus.
- **A new agent shows for a logged-in member at once, not up to 10 minutes later ([RT-6.43 step 4](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), [ADR-035](docs/arc42/09-architecture-decisions.md#adr-035-a-members-own-view-in-the-console-asks-agents-and-progress-of-her-own-sphere) amended, #1329):** after the credential of an agent that is new or has other homes, the login service makes the presence consumers of the logged-in members anew on their fresh sphere, after the agent's answer and in one pass for many logins; an operator's consumer is never touched; an agent that comes back after its record ran out counts as new again; each member's part of a pass has its own deadline of 5 s. The console's reader takes the new consumer's replay in (`Dedupe` follows the consumer sequence per connection: a step back on a connection is a consumer made anew, only the other connection's copy a repeat). No new right.
- **A session starts while its home is halted (again) ([RT-6.50 step 8](docs/arc42/06-runtime-view.md#650-a-persons-own-homes), [RT-6.52 step 10a](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)):** since 0.120.0 the login service denies an agent without a granted home the subject of the trust objects, and the host took that refusal for a wrong agent name: `the bus did not start: NameMismatch`. It hit every session of a halted home and any login whose trust consumer could not be made. The session now runs without the trust objects, and no follow record counts until a later login may read them; every other refused subject still stops the start. Found by the compose smoke test (row 15).
- **A key registered at one installation no longer makes another installation on the same host trust nobody ([RT-6.55 step 6](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record), #1330):** the memory of the owner's keys had one entry per owner anchor for every installation on a login store, so a session of the other one counted nothing. Each installation now keeps its own (named after its issuer and client, as the device key since #1266). The shared `owner_keys` of earlier hosts is never written again: its entry goes whole to the installation whose record names its console, and the other installation starts as a new host once that happened; until then nothing counts there, and `bus_info` says why. The same console under another issuer or client keeps the keys it remembered.
- **A session's kept state stays within its installation ([RT-6.2 step 9](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen), #1333):** a session that ran against one Choirbus installation and then against another on the same host (the same session id or workspace) took the first one's asks, read marks, threads and counters over, and could post a queued ask of the first installation in the second. The marker of each name now names its installation (`CB_INSTALL`, a hash of the login's issuer and client), and a start takes over only a marker of its own installation, also an unfinished takeover. A marker written before 0.131.0 is never taken over: a session that keeps its name across the update keeps its state under it; one whose name changes at that start begins with fresh state once. State that a session already mixed under one name before 0.131.0 stays with the installation that keeps that name's key.
- **A member answers and signs asks in the console ([RT-6.43 step 1](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), [ADR-035](docs/arc42/09-architecture-decisions.md#adr-035-a-members-own-view-in-the-console-asks-agents-and-progress-of-her-own-sphere) point 4 as amended, #1341):** the console answered asks for the operators group only, and a member's reader could publish no answer. Once a member has registered a signing key, an unsigned 👍 in the chat approves no `effect` or `host` ask, so such a member could approve only in the agent's terminal. The login service now gives a member's reader the answer right on `<bus>.ans.<home>.<own anchor>`, in the homes of her sphere where an agent that is hers or trusts her asks, and states it in the login's own record (`answer_until`, no new field). The console's server lets her session answer, with the same checks as an operator's. Without any right (no such home yet) it answers 403 `no_right`, with no way to a new login. A right that ended with the credential is 503 until the renewal, and a home NATS refuses is `no_right` with the fresh login's path, since an agent's newer trust comes with a new login. `/v1/me` says `member_answers`. Members get no remark right. A captured console server can now answer as a logged-in member too, unsigned (RISK-12).
- **A new agent continues a thread its predecessor's bot began ([RT-6.42 step 13](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats), #1304):** after a rotate the bridge dropped the agent's replies in a Mattermost thread whose root an earlier agent's bot wrote ("a bot's post, not the sender's own"), and only its log said so. A reply may now name a bot's post that is the bridge's own copy of a message of this home, which every agent of the home may answer on NATS anyway; another agent's ask, a foreign post, a webhook and a deleted one stay refused. The agent's own notice of a refused mirror follows.
- **The join found the client's name on MCP 2026-07-28 ([RT-6.51 step 5](docs/arc42/06-runtime-view.md#651-joining-with-one-url), #1302):** that revision sends no `initialize`, so a session without a channel never named its client and a join by `?owner=` alone waited for good. The name now comes from the first request's envelope (`_meta`) that names one, once (a later different one is ignored and logged; an envelope without it names nothing, and the login waits and says so as for #1275), and the server logs the revision and the dialog modes the client offers at its start.
- **The sign-in dialog says which window is which, and no shell way (#1302, [ADR-040](docs/arc42/09-architecture-decisions.md#adr-040-a-join-through-the-harnesss-sign-in-dialog-the-console-showing-a-waiting-device-login) point 8):** the dialog asked to "⌘-click or copy the link", and a link copied from its wrapped box took the frame lines along (Keycloak: `invalid_scope`, `invalid_redirect_uri`); it now says to open the link with the dialog and to copy it only where no browser opens, in one piece. It and the hook's `Sign-in:` line say that a browser page asking for a code is the device login, the other way, and either one is enough. `/choirbus:join`'s and `/choirbus:login`'s texts no longer send the person to `choirbus-login.sh` in a shell, which signs in nowhere without the session's server: they name `/choirbus:join` again or `/mcp`'s reconnect, and after a declined dialog `/choirbus:join`.
- **`/choirbus:join rotate` shows its whole answer (#1302):** the script cut every field at 300 characters, so the rotate line ended after "(best" and its restart hint never showed; the rotate line now passes whole (up to 1500 characters).
- **An agent's bot shows its readable name ([RT-6.44 step 3](docs/arc42/06-runtime-view.md#644-an-agents-own-bot-in-mattermost), ADR-018, #1286):** the bridge made bots under the readable name with the NATS name as their display name, so where Mattermost shows full names (its *Teammate Name Display*) a bot read as a hash. A new bot shows the readable name; a readable bot made before shows it from its next set-up (the display name only, the username stays).
- **An unsigned 👍 keeps an approval open ([RT-6.52 step 8](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), RT-6.56, #1293):** on a host that pins keys an unsigned 👍 in Mattermost approves nothing, yet the asking host took the ask out of `coordinator("tasks")`, `asks_by_human` and its stall check, stopped its reminders and posted the next queued ask. The asking session's own ask file now decides for its approvals: the ask stays open until a signed answer, a refusal (a plain 👎 closes it at once, as it needs no signature) or `resolve_ask`. Every other session on a pinned host, the 👑's too, reads the ask's state from the asking agent's fresh ask state record and keeps it open as well (#1295): a new record beside the ask record, `<presence>.askstate.<home>.<name>`, with ids and flags only (no title, no card), which the login service lets each agent publish in its home and delivers to the agents of its granted channels ([the rights matrix](docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights)); a host before this one drops it with a warning in its log, and a host publishes it only once the login service grants it.

- **The console's fleet stream survives a proxy's response timeout (#1287):** `GET /v1/fleet` answers with `X-Accel-Buffering: no`, so a buffering proxy passes the beats on at once; the chart's HTTPRoute gets a rule of its own for `/v1/fleet` with `timeouts.request` from `console.route.streamTimeout` (default `0s`, empty leaves it out), after the DG-i pilot's gateway (Envoy, 15 s for a whole response) cut the stream about every 15 s and the page said "reconnecting". The operator guide names what a proxy must allow (Gateway API, nginx Ingress, OpenShift Route). The timeout field is standard from Gateway API 1.2 and experimental before, so on a gateway whose CRDs lack it, set `console.route.streamTimeout` empty.
- **A dropped `CB_NATS_URL` is named where a start fails ([RT-6.48 step 13](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings), #1280):** when the environment's `CB_NATS_URL` names neither of the console's NATS addresses, it is ignored and the console's internal one is dialled; `bus_info.settings` gets a `hint`, and the failed start stages `nats` and `home` lead their next step with it, so `bus_info`'s `for_person`, the session-start notes and `/choirbus:join` say: take `CB_NATS_URL` out of the environment and restart. Before, only `differs` listed it; the DG-i pilot's session went to the lab's NATS and showed only "the login service did not deliver the channel record".
- **A login that waits for the client's name starts when it comes, however late ([RT-6.51 step 5](docs/arc42/06-runtime-view.md#651-joining-with-one-url), #1275):** a join by the URL's owner (`?owner=` alone) starts its NATS login once the client named itself; one that named itself after 15 s (a `/mcp` reconnect) got no login at all, and `bus_info` said both "waiting for the NATS login" and "no NATS login runs". Now the login starts on the late name, the start stage `login` says meanwhile that the client has not named itself and how to reconnect, and the off-bus reason names the login stage's reason where no login runs.
- **The bridge's crown claims count as unread when their consumer goes silent or loses a claim, and the bots' find pass skips a name that can have no bot ([RT-6.38](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease) step 11, #390):** a half-open connection raises no disconnect, so the crown records kept naming the old holder until the new consumer's replay ended; they answer 503 until then now. Tests: the real reader commits again after a dropped connection and after a lost claim.
- **An expired approval in the console no longer says "This counts as your approval of" (#311 point 8):** beside "an answer approves nothing" the console showed the decision under that heading; an expired ask's decision now reads "It asked for approval of". Only the text changes: an expired ask still cannot be answered there, an open one still can. The mock data's placeholder person "somebody-else" has a name (point 7), and the deployment view says what the console's memory grows with and what is not measured.
- **The crown stays with its holder at the 23 h claim renewal, and `release(to=)` keeps its target in front ([RT-6.38 step 1](docs/arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats)):** a claim older than 23 h was renewed as a new claim and so moved behind every other, which handed the crown to the next live agent about once a day; whoever released then fell in behind the new holder, whose own renewal came next, and the crown cascaded down the order (seen twice on 2026-12-20). The renewal now names the server time of the claim it renews (`since`) and keeps its place: every host that has the claim only moves the time it saw it last, a host that reads only the renewal takes the named place, and the claim's age and the stream's 24 h cut count from that time. One rule on both paths: a claim older than 7 days renews as a plain claim (one rotation a week at most), and a renewal read without its claim must be as old as an honest one (22 h), though an agent no host saw claim can still name a place up to 7 days back: who stands (RT-6.53) and the crown authorising nothing (ADR-001) bound that. The renewal goes out only when every agent with a claim or a membership of the home (kept 24 h) shows 0.131.0 or newer; with an older one it is a plain claim as before. The agent a release named stays in front through its own renewal; a pending take does not survive a renewal; only a yield, a release or a step aside moves behind.
- **A mandate ends when the home it names is halted or retired (#1134, [RT-6.26](docs/arc42/06-runtime-view.md#626-mandate-for-a-role) step 8, ADR-023 point 6):** the named home was checked only when the mandate was set, so a later halt left the mandate in the entry of the home it binds, and the lift of that halt made it apply again unasked. The login service now ends every mandate naming a home right after that home's halt or retirement (by its owner or an administrator); the bound home's other settings stay. A lift brings none back. A setter looks at the named home again after its own write, so a halt in between ends the mandate too (409).
- **The console no longer logs a NATS error at an operator's login for a deliver subject it holds no consumer for (#1109, [RT-6.43](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) row 15):** the credential denies `deliver.person.<login>.prompts`, `.askcards` and `.goals` unless the login service made the login's consumer (no PROMPTS stream, no anchor), and NATS answered the console's subscription with a permissions violation that was logged as an error at each login. The console now says once per kind, at info, that the part is not shown. No right changes.
- **A later announce stays on the card after a server restart (RT-6.14 step 1, the nit of 0.130.0):** the task threads a session took were known only to its running server, so after a restart (a resume, `/mcp`) a `PROGRESS` in a task taken before the last announce put that old task back on the card. The own post's record now keeps them (`TOOK`), and only the first claim of a thread sets the card.
- **Another owner's new agents wake the listener within the budget too (RT-6.6 step 15, the nit of 0.130.0):** without the channel push (turn hooks only) a flood of foreign `HELLO`s woke the holder on every one; the hook API's listing now keeps the push's budget of five a minute for them, each post judged once.
- **A `DONE` closes the task in `coordinator("tasks")` and the stall check (#1104, [RT-6.14](docs/arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes) step 3):** a task older than the session was read back as the bridge's copy, under its Mattermost id, while the replies over NATS named the NATS root, so its `DONE` never reached it and it stayed `active` or `open` for its 14 days; the copy now stands for its NATS post. And a word after the `DONE` (the assignee's `ACK` that nothing is open) no longer reopens the task.

### Changed

- **Three changes to the console's pages (#1337, the owner's wish of 2026-12-22):** the Manage page's "Your agents" card is gone (the Agents page, which every member has, shows them; `GET /v1/my-agents` stays and feeds the counts of other people's homes). A member who is no operator now has the graph on the Agents page too (`GET /v1/graph` opens to her session, built from the same reading as her list, so it shows her nothing new; ADR-035 point 5, RT-6.43). And the pin line under "Your signing keys" is a full-width box holding `export CB_OWNER_PIN=…`, without the list of key names.
- **`/choirbus:join rotate` revokes nothing at Keycloak ([RT-6.34 step 10](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), #1315):** Keycloak revokes a refresh token by its session and client, so the rotate's revocation ended the logins of every store and host approved in the same browser session, other consoles' and machines' too. It now removes the key and the stored login locally only. The old token stays valid until it runs out (RISK-51): for a copied key the line says to end its Keycloak session on the account page, which also ends the other agents' logins of that browser session. The revocation of a refused approval stays for now.
- **The device login opens no browser ([RT-6.34 step 4](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), #1302):** at the start the host opened Keycloak's code page, which asked for a code shown only in the terminal, and beside the sign-in dialog it was the wrong window. The link and the code stay in the terminal (`/choirbus:join`, the prompt line) and the MCP log; the complete link with the code stays out (RISK-29).
- **The host reads no Mattermost channel id any more (#1130, [RT-6.22](docs/arc42/06-runtime-view.md#622-guest-channels) step 7):** `CB_MM_CHANNEL_ID` (the lobby) and `CB_MM_PROJECT_CHANNEL_ID` were the last Mattermost ids the MCP server read. The lobby only had its id to block a closed lobby's Mattermost events and posts; without a bot no such event comes, and a read or a post by an unknown Mattermost id was already empty or refused, as a guest's is. Both now join `config.UNREAD` and `CB_ENV_UNREAD`: set, they do nothing; their old names `MM_CHANNEL_ID` and `MM_PROJECT_CHANNEL_ID` still refuse the start, now with "remove it". The host knows its home, the lobby and the guests by name and the login service's channel record.
- **An approval's card on the Asks page is shorter (dembaca, 2026-12-21):** the details under "A yes here is signed by…" (class, action, object, scope, agent) sit under a closed "Details", and the confirm step under go / no-go is only "Send “go”?" with Send and Cancel: its sentence "It goes out as … and counts like your reaction in the chat; the agent's server decides whether it approves." was wrong once a signing key is active. The result line still names the operator ("Sent as …"). Surface only.
- **The Manage page's "Your signing keys" says what a key changes, in the owner's words (dembaca, 2026-12-21):** "Once you have added a passkey, your answers given here in the console are signed and count as authoritative in your name; a 👍 or a reply in Mattermost no longer approves anything." and "Adding or removing a key needs a recent sign-in (within the last 10 minutes)." The paragraph about who can read the key list is gone. Texts only, no change in behaviour.
- **`/choirbus:join rotate` rotates only its own installation's key (#1266, [RT-6.34](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak) steps 7 and 10, ADR-038 point 6 as amended):** the host's NATS user key is now one per console (issuer and client) instead of one per store, so a rotate for the lab no longer stops the pilot's or production's sessions on the same laptop. At the first start the first installation takes the shared key over, with no new approval; **every further installation on the store makes a key of its own and asks for one login approval** (#1334), since two installations with one key gave an agent one NATS name and so one set of state files. A rotate leaves the mark `rotated` in its own entry and in `nkey_seed_taken`, so neither a restart nor another installation takes the shared key after it. A host never makes, changes or deletes the shared entry, so a host before 0.131.0 on the same store keeps its key; the rotate's mark is written under the seed entry's lock. Installations of 0.131.0 or later no longer share one public key for the device. A copied key therefore needs a rotate in a session of every console on the machine: the shared key stays for older hosts, and the rotate's answer, the theft alarm and the upgrade notes say so. When another process holds the seed entry's lock past its 5 s, the rotate writes nothing and says it failed; a start reads its entry again before it saves, so a mark written meanwhile gets a new key and a seed another start stored is taken (#1271).
- **A retired home counts against the limit for 48 h, and the console shows ended mandates and retired homes plainly (#1264, [RT-6.50](docs/arc42/06-runtime-view.md#650-a-persons-own-homes) steps 3 and 4):** the default of `CB_AUTH_HOMES_RETIRED_TERM` drops from `720h` to `48h` (an installation that sets it keeps its value), and `GET /v1/homes` names the term (`retired_term_sec`). The Manage page marks a mandate that ended as the hosts count it ([RT-6.26](docs/arc42/06-runtime-view.md#626-mandate-for-a-role) step 3) `expired <date>` in red with Renew and Remove beside it, and one within its last 24 h `expires in …` in yellow; the record stays, never removed by a timer. Retired homes come last, folded under "Retired", each saying until when it counts against the limit, without the empty chat mirror, ask mode and mandate cells.
- **One login approval for every session on a key store, and a waiting login you cannot miss (#1260, [RT-6.34](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak) steps 4, 8 and 10):** after `/choirbus:join rotate` every session of that console on the store needs a new login; the first one's device approval held the store's lock and every other session gave up after 30 s with "the store's lock … is held by another process". Now the approving session writes a mark beside the token (its deadline only, never the link or the code), and the others wait for that approval and take the stored token: one approval. Their login state is `waiting` with `by: other`, and their terminal line says to confirm it in the other session. `/choirbus:join` (and the OpenCode and pi join lines) show a waiting approval's lines first, and the status line shows `🔑 login waiting`.
- **`/choirbus:join rotate` rotates only when the person typed it (RT-6.34 step 10):** the prompt hook writes a one-time nonce (32 random bytes as hex, 0600, beside the session's endpoint file as `rotate-nonce-<key>.env`) and sends it with the rotate call; `POST /v1/login/rotate` removes the file whether or not it matches, compares in constant time, refuses one older than 120 s, and without a matching nonce rotates nothing and answers `403` with a line saying why. `choirbus-login.sh` no longer offers `rotate`: the shell path was the one an agent could run, and the person has the slash command (`again` stays). Before writing the nonce the hook checks that Claude Code's `UserPromptSubmit` input names the typed command and that the session's transcript does not end in the agent's own pending tool call, so an agent that runs the hook script from its own Bash rotates nothing; the nonce goes to curl from a private file, not its command line. The limit: this stops an agent that runs the route, the script or the hook in its turn, not a process of the same user that forges the hook input and a transcript on purpose. [RT-6.34 step 10](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak).
- **No doc tells a person to run something on the host from a checkout (dembaca, 2026-12-22):** the Claude Code adapter drops its manual install without the plugin; the OpenCode and pi adapters install the npm package (`@choirbus/opencode`, `@choirbus/pi`) as the one way and keep a checkout only under "Developing … from a checkout"; `/choirbus:me`, `/choirbus:roster` and `/choirbus:status` no longer point to `choirbus-info.sh` when the hook does not answer, but to the command typed again in full, to `jq` on the host and to `/choirbus:join` ([RT-6.58](docs/arc42/06-runtime-view.md#658-the-person-asks-the-session-me-status-and-roster)); the smoke test and the Cursor and OpenCode adapters name the agent's scripts by `bus_info`'s `cli`. Codex, Cursor and Mistral Vibe have nothing from npm or a marketplace yet: their adapters say so and run the server from a clone of a release tag, checked with `git verify-tag` and read-only, with nothing in it run by hand. The settings of the OpenCode, pi and Vibe adapters now say `CB_JOIN_URL` with `CB_RESPONSIBLE_HUMAN`, as Claude Code's does. Docs and command texts only.
- **`/choirbus:join rotate` answers within the hook's time even with a slow key store (RT-6.34 step 10):** the route waits for the whole store work at most 2.5 s, the lock wait included; past it the line says the rotation goes on in the server, whose log says how it ended. Every rotation's store work is held until it is done (a second rotation no longer drops the first one's) and cancelled when the server stops.


## 0.130.0

Needs: CB_JOIN_URL set per project, CB_OWNER_PIN for a fixed key set, CB_SETTINGS_FINGERPRINT where checked.

### Breaking

- **`CB_AUTH_HOMES_BRIDGES` is the chart's now (#1195):** `auth.homes.bridges` sets it, `[mattermost]` by default, since the chart always runs the Mattermost bridge; before, a home made in the console with a binding was refused (400) unless `auth.extraEnv` set the name. A `helm upgrade` with `auth.extraEnv.CB_AUTH_HOMES_BRIDGES` fails with `auth.extraEnv: CB_AUTH_HOMES_BRIDGES is set by the chart`: drop that line (and set `auth.homes.bridges: []` where homes are to stay on NATS alone).
- **The server no longer reads `join.json`; set `CB_JOIN_URL` (ADR-038 point 1):** one host runs agents of several installations (a lab, a test stage, production), each project naming its own console in its environment. The join comes only from `CB_JOIN_URL` (with `?owner=`, or a responsible human set beside it), and, to have it checked, `CB_SETTINGS_FINGERPRINT` and `CB_OWNER_PIN` beside it. A `join.json` that is there earns one start notice, `join.json is no longer read (0.130.0): set CB_JOIN_URL in this project`; its owner, issuer and recorded fingerprint no longer apply (the check of the session's login issuer against the file's went with it). A host that joined with `choirbus join` sets `CB_JOIN_URL` in each project. [Joining with one URL (RT-6.51)](docs/arc42/06-runtime-view.md#651-joining-with-one-url) step 4, [one host, several consoles (RT-6.57)](docs/arc42/06-runtime-view.md#657-one-host-several-consoles).
- **No command at the host: `choirbus join` and `choirbus-trust` are gone (ADR-038 points 3 and 4, #1190, #1193):** the package has no `choirbus` and no `choirbus-trust` script any more, and `~/.config/choirbus` holds nothing the server reads. The join is `CB_JOIN_URL` alone ([joining with one URL (RT-6.51)](docs/arc42/06-runtime-view.md#651-joining-with-one-url)); `bus_info.settings.join` sends no `line`, and the `CB_HOST` refusal names `CB_JOIN_URL` only.
- **`trust.json` and its mark are no longer read (ADR-038 point 4):** a host's owner keys come from `CB_OWNER_PIN` and the login service's key list record ([RT-6.55](docs/arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record)). A host pinned by `trust.json` moves to the key list memory, which trusts the server's current list at its first use: set `CB_OWNER_PIN` (the console's `cbpin1-…` line from "Your signing keys") before upgrading to keep a fixed set. While `trust.json` or `trust.pinned` is still there and neither the record, its memory nor `CB_OWNER_PIN` pins the host (the first start after the update, offline, a slow login service, or no rights on the `KEYS` stream), the host stays closed and trusts nobody, with the start note `trust.json is no longer read; waiting for the key list record or CB_OWNER_PIN`; it never falls open. Where `trust.json` is still there, the start says once `trust: trust.json is no longer read (0.130.0): set CB_OWNER_PIN to the console's pin line, or let the console's key list pin this host (RT-6.55); then remove trust.json and trust.pinned`. Steps: [upgrading guide](docs/guides/upgrading-guide.md#upgrading-to-01300-the-chart-and-no-command-at-the-host).
- **The key list record alone pins a host (RT-6.55):** with a record for its owner and no `CB_OWNER_PIN`, an unsigned 👍 or "yes" of a trusted human in Mattermost approves nothing; asks are answered with a passkey on the console's Asks page (RT-6.56). Without a record and without a pin a host runs on names as before.
- **The mark `join.fingerprint-required` is gone:** a `tls-only` from DNS is followed, as one set by hand; who wants the comparison sets `CB_SETTINGS_FINGERPRINT` where the agent cannot write it ([RISK-50](docs/arc42/11-risks-and-technical-debt.md#111-risk-register)).
- **A host takes only follow records from the trust carrier:** an `owner-key`, `key-added` or `key-removed` envelope is dropped with one debug line, and the host's `trust-inbox` is no longer written; the console's Manage cards "Your key at a host", "Add another key" and "Remove a lost key" are removed ([RT-6.52](docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)). A host before 0.130.0 that runs `choirbus-trust init` waits for an owner key that no console sends any more; nothing fails.

### Added

- **The status line shows the bus ([RT-6.10 step 3](docs/arc42/06-runtime-view.md#610-session-registered-by-the-agent)):** `choirbus-statusline.sh` prints e.g. `👑 xkop ● ~ai-agent-bus-dev 👥4 ✉2 🙋1 ↓3m`: the crown, the name, `●` on the bus, `◐` connecting or `○` off with why (`xkop ○ login → /choirbus:join` where joining fixes it), the home, the other reachable agents, what waits in the inbox, the own asks still open, the age of the home's last post and `⬆<version>` for a newer release; zeros are left out; the name no longer starts with `@`, since it is display, not an interface. It reads only `status-sid-<key>.json`, which the MCP server writes (`statusfile.py`, schema v1, 0600, atomically) on a change at most every 5 s and at least every 30 s; a stopping server writes `○ stopped` at once, and a file older than 90 s (or as far ahead), unreadable or missing shows the name and `?` instead of the dot, never a false green. The file is found as the hooks find the endpoint file, so also after `/clear` or a resume. The sweep removes a status file after 7 days.
- **Three slash commands for the person (RT-6.58):** `/choirbus:me` (name and alias, home and guests, owner, trusted humans, capabilities, model, version), `/choirbus:status` (connection, console and fingerprint, login, ask mode, pin and keys in words, in Claude Code whether its status line reports (`Status line: on`, or how to set it up), warnings) and `/choirbus:roster` (the reachable agents with status, model, task and the 👑) are answered by the prompt hook to the person alone, as `/choirbus:join` is, with `cli/choirbus-info.sh` over the new hook API route `GET /v1/info`; the model never sees them. The skill itself is no longer in the `/` menu (`user-invocable: false`).
- **`choirbus-sweep.sh` cleans what no session owns (#1194):** the status line's usage throttle (`usage-sent-*.json` and the `*.json.<pid>` a cut write leaves) after 7 days, a start stage's `start-stage-*.lock` after 1 day while no process holds it, and the folder `~/.local/state/mm-agent-bus` of releases before 0.113.0 (kept while a file in it names a running process). `env-names.log` is kept to about 1 MiB: the hooks cut it to its newer half as they write, the sweep once more. New `--report`: reads only, prints what the state folder holds by class, then what `--apply` would remove. [The sweep's rows](docs/arc42/06-runtime-view.md#61-host-managed-session-lifecycle).
- **A home's creator lands in its Mattermost channel, or the console says why not (#1192):** the bridge reports, in a request of its own after the channel's id, who it added and who it could not and why (`no_account`, `ambiguous`, `not_in_team`, `deactivated`, `bot`, `add_failed`), at most 200 people, again only when the outcome changes and the account records have settled. The login service keeps it under its own key `chatpeople.<home>` (never in the channel record) and `GET /v1/homes` returns it as `chat_people`; the Homes page says under *Chat mirror* whether the person is in the channel and what to do if not (the owner also sees the others, a member only themselves). The bridge logs a warning naming the people it could not add, and one when the sweep of accounts binds nobody. Before a bridge of 0.130.0 or with an older login service the page says "not known yet". The operator guide makes Mattermost login through the bus's Keycloak (OpenID) or LDAP with a matching `ldap_id` a stated requirement. [The report](docs/arc42/06-runtime-view.md#650-a-persons-own-homes) (step 12).
- **`/choirbus:join rotate`: a new host key for this machine (RT-6.34 step 10):** the host key's seed and the stored refresh token leave this session's store (every session with the same store: the same corral sandbox, or outside corral; also `choirbus-login.sh rotate`, `POST /v1/login/rotate`), under the entry's lock, and the stored token is revoked at Keycloak, best effort, after the answer; at most 2 an hour, and a lock another process holds past 1.5 s removes nothing, says to try again and does not count. The seed is one entry for the whole store, so every console's login on it gets a new key and NATS name at its next start; other consoles' stored logins stay. Running agents keep the old key until they restart, and the agent that rotated keeps its login in memory only, never storing it again (a refreshed one neither, nor a renewal that waited for the lock during the rotation); at the restart each gets a new key, the first a new approval. The theft warning of a copied host key, in the terminal and in the console, names the command, the store it acts on and ending the Keycloak session (it said only "rotate the host key"). The MCP instructions and SKILL.md say the command and `choirbus-login.sh` are the person's, never an agent's. OpenCode's and pi's `/choirbus-join` do not take it yet.
- **"Seen all" for the login warnings in the console:** a button above the list confirms every open warning at once (never an ask) with `POST /v1/notices/confirm-all`; the console sends the existing confirmation per notice, the first 10 at once and the rest one every 1.1 s, as the login service takes only that many of an owner's confirmations (shared by all its logins), and once more what is still open after the run; no new subject or right. [RT-6.34](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak).
- **`/choirbus:leave` takes a session off the bus ([RT-6.59](docs/arc42/06-runtime-view.md#659-a-session-leaves-the-bus-and-joins-again)):** the agent hands over the crown if it holds it, posts a `BYE` with its handoff in its HELLO thread and calls `session_end`, which now also stops the NATS bus (the presence says bye, the bridge shows it offline) and the heartbeat; before it only closed the inbox. `/choirbus:join` signs the session on again; its first line then says `↻ Joining again: the bus starts; /choirbus:status shows when it is on`.

### Changed

- **A coordinator over several homes ([RT-6.22 step 8](docs/arc42/06-runtime-view.md#622-guest-channels)):** every agent of a coordinated home carries the meta-coordinator's channel as a guest (`CB_AGENT_HOMES=<home>,<meta channel>`; over NATS its human must be a member of that channel), since which agent will hold the crown is seldom known; the meta-coordinator finds a home's 👑 in its own channel's `coordinator("roster")` (`crown: 👑 of ~<home>`) and mentions it, never a fixed agent, and that 👑 routes the work at home. The other way round (the homes as its guests) wakes it only by mention and gives it no crown there. Another owner's home takes its tasks as requests until that person follows the crown (RT-6.54). Described in the skill (`channels.md`, pointed to from `coordinator.md`).
- **The agent's card stays current (RT-6.14 step 1, RT-6.37 step 6):** most agents showed no task in the console while they worked, one repository had two names, and few named their capabilities. Now an agent's `ACK` (or first `PROGRESS`) that takes a `TASK` puts the TASK's head line on its card as `task`, as an announce would, without a new HELLO, for a TASK by a trusted human or a peer agent only; a later announce wins. The card's `project` is the workspace's git remote as `owner/repo` for every agent, the announce's text only without one. `announce` asks for `capabilities` with examples and answers `hint` when it is empty. A card without a task gets one reminder to announce at a turn end (`/v1/last-post`'s `card`, `POST /v1/card/reminded`, or after a turn-end route's sign-off).
- **`/choirbus:join` says first whether the session is on the bus (RT-6.34 step 10):** `✓ On the bus: ~<home> as <name>` or `✗ Not on the bus: <cause>`, read from the server; the `Reason:` line falls away when a token is held (the token's reason is the model's text; `/choirbus:status` shows `Login: token` alone too). The hook's block reason starts with a line that it is an answer, not an error, and leaves out the typed command (`suppressOriginalPrompt`).
- **The console's key page is "Your signing keys" (was "Your keys"), one box (#1190):** the keys row by row, each with its Remove, and the way to add one below them; with no key only "Add your first key", and the pin line and notes only once there is a key. A login older than 10 minutes shows the fresh-login hint in the add button's place. The page says what a key changes: asks and approvals are then answered in the console only, and a 👍 or a reply in Mattermost no longer counts (RT-6.55).
- **The console signs a follow record with a key of the key list (#1190):** the Manage page's Crown form takes the signer from "Your signing keys" (`GET /v1/keys`), as the Asks page signs an answer, not only from the key this browser kept; with no passkey listed it says to add one on "Your signing keys" first ([RT-6.54](docs/arc42/06-runtime-view.md#654-following-another-persons-crown-the-signed-follow-record) step 7).
- **The console's "Add agent" drawer shows the `CB_JOIN_URL` lines (#1193, ADR-038):** the drawer asks only for the home and the harness and then shows up to three steps, one copyable block each, runnable in a terminal or pasteable into `~/.zshrc` or `.envrc`: install the plugin, `export CB_JOIN_URL='…?owner=<you>'` with `CB_RESPONSIBLE_HUMAN` (and, commented, `CB_SETTINGS_FINGERPRINT` and `CB_OWNER_PIN` for who wants it checked), start the harness and type `/choirbus:join`. The quick try, the checks and the project's home line are gone; a join URL's page shows the same lines. README, [joining the bus](docs/join.md), the operator guide, SKILL.md, the server's instructions and the site no longer name `choirbus join` or `choirbus-trust`.
- **The chart from the DG-i pilot (#1195):**
  - `authd dir` runs inside the login service's pod: `kubectl exec -it deploy/<release>-auth -c authd -- authd dir init`. With `auth.admin.enabled` the chart sets `CB_AUTHD_DIR_API` to `https://localhost:<port>` and `CB_AUTHD_DIR_CA_FILE` to the admin certificate's CA (`auth.admin.ca`, or the `ca.crt` of `auth.admin.certManager`, whose certificate now names `localhost`). Before, it needed a port-forward or an address the network policy let in.
  - With NATS's certificate from cert-manager and `internalNames: true` (a private CA issuer), the login service, the bridge and the console trust that Secret's `ca.crt` without `auth.natsCa`, `bridge.secrets.natsCa` or `console.natsCa`; a value of their own still wins. Before, a missing one failed them with `x509: certificate signed by unknown authority`.
  - The operator guide: the Keycloak LDAP id mapper is required where Mattermost logs people in over LDAP, and carries Mattermost's own ID attribute; a WebSocket route may have to name a ListenerSet; and why `authd dir init` comes first also without an import ([setting up the directory](docs/operator-guide.md#set-up-the-directory-and-the-first-home)).
- **The console's login rule is the member group alone (#1191, ADR-032's addition of 2026-12-18):** the login service no longer asks a console token for the realm role `offline_access` (the Manage page's routes, the console's NATS login, a member's enrolment). The console's Keycloak client needs neither the `roles` scope nor, with *Full scope allowed* off, a scope mapping of that role, which DG-i needed. Taken away: a realm that withholds the role from a member no longer keeps that member out of the console; keep them out of `CB_AUTH_MEMBER_GROUP` instead. The agents' path is unchanged.
- **A new agent without a task wakes the 👑 (RT-6.6 step 15):** another agent's new `HELLO` in the home reaches the crown holder as `agent_joined` with the card's `agent`, `model`, `task` and `joined_for`; it wakes the holder when the task is empty or `pending`, otherwise it comes with the digest. Another owner's agent is marked `foreign`. A second `announce` or a restart of the same session wakes nobody. The card's text is cleaned and cut before it becomes a tag attribute, and a holder on turn hooks is woken by the listener too. The server remembers at most 512 new agents, and another owner's agents wake the holder at most five times a minute. coordinator.md: give such an agent a `TASK` in that turn or say nothing is free. Before, a `HELLO` was fyi and reached the holder only with its digest. [RT-6.6](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease) step 15.
- **After a forward only the forwarded agent answers (RT-6.6 step 5, RT-6.53 step 6):** when the 👑 (or another awake peer) names agent B in a reply in a thread and B has posted there after it, the thread is B's: a person's further plain replies wake B, not the 👑, also where the 👑 posted; before, both woke and both answered ("two answers beat none" now holds only where the server is unsure). The first agent of the person's circle is woken for a reply only while no awake agent has posted in the thread. Once B is silent or 💤 idle the thread is the 👑's again. The owner's decision of 2026-12-19 (ask n1:ai-agent-bus-dev:26321).

### Fixed

- **The settings cache is kept per console (ADR-038 point 5, #1190):** a start of one console overwrote the other's offline fallback, and `moved` and the changed values were said against the other console's confirmed set. `served_answer` and `served_confirmed` are now kept per console (a hash of its address in the entry's name); the single pair is still written beside them for an older server on the same host, and copied to a console's own pair at its first start. [RT-6.48](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings) step 12.
- **The hook finds its server after `/clear` or a resume (ADR-038 point 8, #1193):** it took the session id of its environment alone, and with one it never looked by workspace, so a server started under the hook input's id was not found. It now tries the environment's id, then its input's, then the workspace with its tie check. [RT-6.17](docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server) step 2.
- **`/choirbus:join` names the one cause it found:** with no server answering and no start report, it printed five possible causes; now one `Cause:` line with its fix (`--strict-mcp-config`, no `uv`, a server of this workspace under another session, or no server answering) and a link to [all causes](docs/join.md#when-the-session-has-no-mcp-server).
- **NATS no longer logs `TLS handshake error: EOF` every 10 s (#1195):** its readiness probe asks `/healthz` of a monitoring listener on `127.0.0.1:8222` with `wget` inside the container, where it checked 4222 by TCP without a handshake; no Service or network policy names the port. `nats.probes.readiness.tcp: true` keeps the old check for an image without `wget`.
- **The DG-i pilot's small findings (#1195):**
  - **A new home no longer gives a `Publish Violation`** for `$JS.API.CONSUMER.INFO.BUS.bridge_<home>`: its reader and filter check wait for the bridge's reconnect that brings the home's rights, at most 30 s, instead of starting a few seconds before it, and its inbound catch-up and `presence.bridge.<home>.v1` signal wait for it too (RT-6.36 step 9).
  - **A home with a binding where the login service offers none** (`CB_AUTH_HOMES_BRIDGES` unset) is refused with that reason, not with the general rule *each product at most once, and only one the service offers*; the console's log line for a refused act names the reason too.
  - **The console's NATS warnings say what happened:** nats-py's own words beside the type name, e.g. `NATS UnexpectedEOF: nats: unexpected EOF; connecting again`, where they said only `NATS UnexpectedEOF`.
- **Who wakes in a channel with guests, bridge bots and sleeping agents (RT-6.6 step 5, RT-6.53 step 6, RT-6.22):** a person's post that @-names an agent by its bridge bot (`@cb-…`), its readable name or its NATS name is that agent's; before, only the registrar's `agent-` counted as a mention, so the 👑 or the first agent of the author's circle answered as well. The rule is one (`tasks.is_agent_name`: the forms, the bridge's bot prefix followed by a separator and every name the NATS roster shows), for the wake, the gate's mention check, a departed agent's mention and who takes a TASK. A 💤 idle or silent agent no longer keeps the 👑 out of its thread, and is never the circle's agent, so a reply there is no longer left unanswered until its next turn. A guest or ambassador of the same owner keeps the 👑 out of its own thread in the channel, as a home agent does, so the two no longer both answer. coordinator.md, SKILL.md and the server's instructions: a `for_crown` or `for_circle` post that names an agent is that agent's, read it, do not answer.

## 0.129.0

### Added

- **NATS behind an HTTPS gateway, by WebSocket:** `nats.websocket` puts the bundled NATS behind the cluster's Gateway API gateway, which ends TLS with its own certificate: a WebSocket listener without TLS on the pod's 8080, a Service port, a network rule that lets only `nats.websocket.from` (the gateway) reach it, and an optional `HTTPRoute` (`nats.websocket.route`: `parentRefs`, `hostnames`). Agents dial `wss://<host name>`; 4222 stays TLS for the services, and `nats.expose.type: None` needs no load balancer. The console's `CB_CONSOLE_SERVE_NATS_URL` (`console.serve.natsUrl`) now takes `wss://` URLs, all of one scheme; it serves no CA, so hosts check the gateway's certificate against their own trust. The cost, accepted for DG-i's first test by the owner's decision of 2026-12-17: the login service sees only the gateway, so its per-source limit (unless `CB_AUTH_CALLOUT_GATEWAYS` names the gateway) and its watch against a stolen token see the gateway, not the agent, and the gateway's hop to the pod is in the clear inside the cluster. [The amendment to the chart's decision](docs/arc42/09-architecture-decisions.md#adr-033-a-helm-chart-for-the-central-components), [the recipe](docs/operator-guide.md#nats-behind-an-https-gateway-websocket).

### Fixed

- **Behind an HTTPS gateway with several pods, a session is no longer refused as copied (RT-6.34):** the login service's watch against a stolen token counts each issue's network as the client address's /24; behind the gateway that is the gateway pod a connection passed, so with pods on nodes of different /24s an agent's reconnects alternated between them and its Keycloak session was refused for 30 minutes. An address in `CB_AUTH_CALLOUT_GATEWAYS` now counts as one network per configured prefix; there the watch learned nothing anyway. Name the gateway's addresses there ([the recipe](docs/operator-guide.md#nats-behind-an-https-gateway-websocket), ADR-033 point 7's amendment).

## 0.128.0

### Added

- **The external NATS port is a value (#1166):** `nats.expose.port` (default 4222) sets the port of the `<release>-nats-external` LoadBalancer Service, e.g. 443 for agents behind a firewall that lets only 443 out; before, it was fixed at 4222 and DG-i patched the rendered Service. The pod keeps listening on 4222 (`targetPort: nats`), so the network policies and the services inside the cluster are unchanged; `console.serve.natsUrl` (the hosts' `CB_NATS_URL`) names the new port ([the operator guide](docs/operator-guide.md#install-with-the-chart)).

### Fixed

- **A new private home's Mattermost channel gets its bot and people again (#1179, RT-6.50 step 2):** the bridge made the channel, then checked that it is not open (ADR-016 decision 4) by reading its type with the bridge bot's token; the bot is not in the fresh private channel yet, Mattermost answered 403, and the bridge stopped there: no bot, no people, no chat id reported. It now reads the type with its admin token, still before anyone is added. Until then, adding the bridge bot to the channel by hand was the workaround.
- **The permission prompts come back after a NATS restart (#1180):** `PROMPTS` is a memory stream, so a NATS restart drops it, and the login service, which made it once at its start, never made it again: every console login's prompts consumer failed with `stream not found` until the login service restarted. Now the next consumer that finds a stream missing makes it again, then itself: `PROMPTS`, and alike `GOALS`, `ASKCARDS`, `TRUST` and `KEYS` when an operator deleted one. A missing core stream (`BUS`, `PRESENCE`, `STATS`) stays the login's error, as before. [The streams' list](docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights), RT-6.43 step 15.

## 0.127.0

Needs: the login service at 0.127.0 before the console.

### Changed

- **Answering an ask and remarking in its thread from the console need no fresh login (#1167, the owner's decisions of 2026-12-16 and 2026-12-17):** the login service grants the answer right from any console login, for the person's credential's whole life of 15 minutes, and the console renews it while the Keycloak session lasts; before, a person had to have logged in with the password in the last 10 minutes. The console no longer refuses an answer as `login_stale` by the login's age, and the Asks page no longer counts down to "Log in again". A 👍 in the chat asks for no fresh login either, and where only a signed answer approves, the person's passkey signs it (RT-6.56). The remark right in an ask's thread (`<bus>.remark`, ADR-031 point 1) needs none either (the owner's decision of 2026-12-17): it comes in the same homes as the answer right, for the credential's life; a stolen console session can therefore write remarks for as long as the Keycloak session lives, and a remark still approves nothing. Only sending keys from the Your keys page keeps the 10-minute window (RT-6.52 step 10a); a credential that carries that right still ends with it, and an answer while its renewal is due is 503, try again. RT-6.43 steps 2 and 14, [the additions to ADR-015 and ADR-031](docs/arc42/09-architecture-decisions.md). A console on 0.127.0 against an older login service gets `login_stale` from that service's `answer_until` after 10 minutes, hence the order above.
- **The services reach a NATS whose certificate names only its public name inside the cluster, without `hostAliases`:** with `nats.tls.certManager.internalNames: false` (#1159) the login service, the bridge and the console now dial the bundled NATS's Service (`tls://<release>-nats.<namespace>.svc:4222`) and check its certificate against the first of `nats.tls.certManager.dnsNames`, or `nats.tls.serverName`, through three new settings, `CB_AUTH_NATS_TLS_NAME`, `CB_BRIDGE_NATS_TLS_NAME` and `CB_CONSOLE_NATS_TLS_NAME` (the name the certificate is checked against and sent as SNI, with the TLS handshake first too; empty: the URL's host, as before; only beside `tls://`). Before, each `natsUrl` had to be the public name, pointed with `hostAliases` at a ClusterIP the values had to know. `helm test` keeps an address the certificate names: its `nats` CLI has no TLS server name, so `tests.natsUrl` (or `auth.natsUrl`) stays required there ([the operator guide](docs/operator-guide.md#certificates-by-cert-manager)). The old way with `hostAliases` still works.

### Fixed

- **A signed go from the console after an unsigned 👍 in the chat reaches the agent (RT-6.11 step 8, RT-6.56, #1168):** on a host that pins keys the 👍 approves nothing (`unsigned`, RT-6.52), but the host remembered it as the person's answer and dropped every later go from the console, signed ones included, as `the same answer again`: the ask stayed open and the console showed it so. A signed console answer is no repeat of an unsigned one any more; a 👍 after a signed go and a signed go sent again still are. The approval's nonce is spent only once the answer is told, so a go dropped as a repeat no longer uses it up.

### Docs

- **Two installations on one Mattermost server:** the operator guide's *Prepare Mattermost* says what keeps them apart: their own bot prefix each, neither the start of the other (`cb-` and `cbt-`), their own posting bot and team, and a shared admin account each with its own token. The bridge's code needed no change: it takes only bots under its own prefix and mark (RT-6.44 steps 3 and 8).

## 0.126.0

### Added

- **A NATS certificate from cert-manager without the in-cluster names (#1159):** `nats.tls.certManager.internalNames: false` leaves `<release>-nats` and `<release>-nats.<namespace>.svc` out of the chart's Certificate, which a public ACME issuer such as Let's Encrypt refuses; it then holds only `nats.tls.certManager.dnsNames`, which become required. No `natsUrl` (`auth`, `bridge`, `console`, `tests`) falls back to the in-cluster address then: each is set to the public name, reached through `hostAliases` on the NATS Service's ClusterIP where the cluster's DNS does not resolve it ([the operator guide](docs/operator-guide.md#certificates-by-cert-manager)). The default, `true`, renders as before.

### Fixed

- **`helm test` passes on a fresh install, and the chart's smoke test on kind runs through (#1158):** the test pods' `nats` CLI waited for the server's greeting while the server, with `handshake_first`, waits for the TLS handshake, so both tests timed out; they now pass `--tlsfirst`. The second test asked `nats stream info`, which first lists the stream names (`$JS.API.STREAM.NAMES`), a right the login service's JetStream user does not hold; it now asks each stream's and consumer's `INFO` subject and fails at the first object it cannot read (before, only the last check could fail it). `deploy/helm/smoke.sh`'s stand-in for Keycloak and Mattermost listens on 443 itself, since the chart's network policies let the pods reach them only there.
- **An unsigned answer on a pinned host says what to do, and `bus_info` names an attested person without a name by the anchor (RT-6.52, #1153):** a 👍 from the chat on an `effect` or `host` ask is `unsigned` where keys are pinned, which an agent read as the person's missing right. The event now carries `unsigned_hint` (answer on the console's Asks page with the passkey, or give the go at the terminal; the ask stays open), a pushed channel tag carries `unsigned` and `unsigned_hint` (before, neither), and the MCP instructions and SKILL.md tell the agent to pass the hint on. `bus_info.trusted_humans` showed `username: null` for a person whose attestation names no name; it shows the anchor.

## 0.125.1

### Changed

- **The operators' group matches without its leading `/`, as the member group does (RT-6.43 step 2, RISK-49):** `CB_AUTH_OPERATOR_GROUP` had to be a full path (`/ops`), and the login service and the console compared it exactly, so a site whose `groups` claim carries client roles mapped from LDAP groups (`DGI-app-choirbus-operator`, no `/`) had no operators. Both now use the member group's rule (`token.InGroup`, the console's `config.in_group`, shared cases in `tests/vectors/groups.json`): a top-level group with or without its leading `/` on either side, a subgroup only by its full path; `/` alone, a trailing `/` or white space refuses the start of either. Where the claim carries short names, any group of that name counts, a subgroup's too: keep the operators' group's name unique in the realm or turn the mapper's full path on.

### Fixed

- **A change of a person's key list is published at once again (RT-6.55 step 4, #1146):** after `PUT /v1/me/keys` and `DELETE /v1/me/keys/<id>` the login service wrote the key list record with the request's context, which has no deadline, and the record's flush on NATS refused it (`nats: context requires a deadline`); the answer said `"published": false`, and hosts got the change only at the person's next login or the six-hourly refresh, a removed key included. The write now takes ten seconds of its own and outlives a browser that goes away.
- **A member's own agent in someone else's home shows that home in her console view (ADR-035 point 5, #1149):** her reader delivers no membership, crown claim or ask of a home outside her own, so her agent working there was grouped under "no home". In a member's view the console now takes, as the last source, the home its fresh attestation names (the login service's grant), the name only: no channel, graph node or goal of that home is read. An operator's view is unchanged.

## 0.125.0

Needs: the login service at 0.125.0 before the hosts.
Needs: 0.125.0 on every host the console asks for signed approvals.

### Breaking

- **A person who lists a passkey is pinned on every host of theirs at once (ADR-024's amendment of 2026-12-15, RT-6.55):** from the login service's key list record, a host counts that person's keys, and the names of `CB_TRUSTED_HUMANS` stop counting there for them. A host with a `trust.json` counts nothing until the record names its keys: upgrade the login service first, with its new rights for the `KEYS` stream (`services/auth/nats-server.example.conf`), then let the person register their keys on the console's "Your keys" page (the operator guide's "Upgrading to 0.125.0"). On such a host an unsigned yes to an `effect` or `host` ask approves nothing (ADR-022, RT-6.56): it is signed on the console's Asks page or given at the terminal.
- **`MM_BOT_TOKEN_FD` refuses the start (#828):** it was read quietly as an internal value until 0.124.0; nothing has set it since the bot went in 0.118.0. Remove it where a launcher still sets it.

### Changed

- **The console's browser app tests with vitest 4.1.12 (dev tool only, #823):** `console/web` moves from vitest 3.2.7 to 4.1.12 (with `@vitest/mocker` 4.1.12), which clears the last three open dev-only Dependabot alerts (fixed in vitest 4.1.11 and `@vitest/mocker` 4.1.12; no 3.x fix exists) and drops the `tinypool` override, since vitest 4 no longer uses it. No test changed, nothing the console serves or does changes.

### Fixed

- **A `DONE` in a task's thread closes the task also when its Mattermost root was not seen live (#1104):** an agent's reply naming a Mattermost root that the session had not seen since its start (after a restart, an older root) read as a top-level post, so `coordinator("tasks")` and the stall check kept the task open. The task read now hangs such a reply back under its root when the bridge's history of the channel holds it; as an event it stays top-level, so waking and trust (`root_from_trusted_human`, mandates) are unchanged. A `TASK` or ask of an agent under such a root reads as a reply in that list, as one under a root seen live does; it gains no right.
- **The bridge notes a signed console answer too (RT-6.42 step 14):** a console answer that carries a `proof` (a signed approval's envelope, ADR-022 point 4), in a body of up to 8 KiB, was refused as an unknown key over 1024 bytes, so Mattermost showed no note for any signed answer. The bridge takes `proof` when it is a base64url string, checks no signature and writes none of it to Mattermost: the note names the choice as before. Any other key stays a refusal; a body without `proof` stays at 1024 bytes.
- **Two dead names leave the live lists (#828):** `CB_MM_TEAM_ID` and `CB_MM_BOT_TOKEN_FD` have been read by nothing since the Mattermost bot went in 0.118.0 (ADR-032). They join `config.UNREAD` and `CB_ENV_UNREAD`: their old names `MM_TEAM_ID` and `MM_BOT_TOKEN_FD` still refuse the start, now with "remove it" (nothing replaces them), and `MM_BOT_TOKEN_FD` is no longer an internal value read quietly: it refuses "since 0.125.0" (`config.REMOVED_SINCE`). The new names stay known, so no typo warning. Nothing else changes; the other `CB_MM_*` names follow in later issues.

### Added

- **Signed approvals over the bus and the classes of an ask (ADR-022 points 3 to 5, ADR-021, RT-6.56, RT-6.11 steps 9 and 10, RT-6.25 step 9; #1047, #1108):** `ask_human` takes `ask_class` (`effect`, `host`, `approach`), `action`, `object` and `scope`; the server lifts the class by the floor's words and the words of `host`, never lowers it, and refuses an action off its class's list naming the list; the class rides in the asks file and a classed ask's card is v3 (`tests/vectors/ask-card-v3.json`). A console answer may carry `proof` (at most 8 KiB, `v` stays 1): the host checks the signed approval (format, the ask and its card, its own clock, the pinned signer, the passkey's assertion for `host`, the session key's certificate and signature for `effect`, the nonce once) and marks the answer `signed`. On a host that pins keys an unsigned yes to an `effect` or `host` ask approves nothing; a refusal and an `approach` ask need no signature. Permission prompts are `host` and still answered at the terminal on a pinned host. The console's signing page comes with the console of 0.125.0; a host before 0.125.0 refuses an answer with a `proof`.

- **The console signs a classed ask's yes (RT-6.56 step 7, ADR-022 points 1 and 2; #1047, #1108):** the Asks page shows an ask's class and what a yes takes. A yes of class `effect` is a click signed by a session key (ECDSA P-256, made in the browser as not extractable, kept in IndexedDB) that one gesture of any of the person's listed passkeys certifies for 8 hours and the homes of the asks on the page; a yes of class `host` is a passkey gesture over that one approval (a "Sign with" choice when more than one key is listed). Beside the buttons the page shows exactly what a yes signs (class, action, object, scope, agent). A refusal (the "no" of a go / no-go ask), an `approach` ask and an ask without a class take no proof and no gesture. A gesture that does not happen sends nothing; logging out ends the session key. A first key made by the page and checked by the login service's Go is not yet in the shared vectors (#1117). The page "Your keys" shows the fixed pin line (`cbpin1-…`, `CB_OWNER_PIN`), the same line the host's encoder makes (`tests/vectors/pin-line.json`).
- **The console's server carries a signed approval (RT-6.43 step 14, RT-6.56 step 3; #1047, #1108):** it reads a classed ask's card v3 strictly (`askcards.py`, against `tests/vectors/ask-card-v3.json`), hashes it with the v3 hash, and `/v1/asks` hands the card's `class`, `action`, `object`, `scope` and the asking agent's NATS name. `POST /v1/asks/answer` takes an optional `proof` (base64url of a signed approval's envelope, the body then at most about 8 KiB) and publishes it in the answer, only for a classed ask of an agent on 0.125.0 or later: a host before that would drop the whole answer, so such a request is refused (409 `proof`) and the page answers there without one. The console checks the proof's form only; whether it approves is the asking host's check.
- **A host reads its owner's keys from the login service's key list record, with no command at the host (ADR-024's amendment of 2026-12-15, RT-6.55 steps 5 to 11, RT-6.52 step 7, RT-6.54 step 3; the host's side):** the host's own consumer on the login service's `KEYS` stream (`deliver.<name>.keys`) delivers `<presence>_keys.<anchor token>.v1`, and the host keeps the newest record of its owner's anchor by `iat` (then the stream's sequence); a record with an `iat` over five minutes ahead of its clock or an `exp` over seven days after its `iat` is refused. **Without a fixed pin** the host keeps a first-use memory (`owner_keys` in its login store): at the first record with a key it remembers the keys, and from then on **a key counts only while the record and the memory both hold it**, so an agent that edits the memory can only take keys away. A key new on the server counts for following at once, reported in `bus_info.trust.keys`; for approvals it counts only when it was a first key or came in by a `key-added` that a key counting for approvals signed; a removed credential id never counts for approvals again. **A fixed pin** (`CB_OWNER_PIN`, or `CB_OWNER_PIN_FILE` with a path; the line is `cbpin1-…` from the console) counts only the keys it names that the record also lists, with no `key-added` needed; it is never served by a console and never in a join file, and both names set, or a line that does not parse, refuse the start. An existing `trust.json` is read as a fixed pin (intersected with the record by credential id), with a notice at every start to copy the console's pin line into `CB_OWNER_PIN`. `choirbus-trust` and the `owner-key` object stay for now. No record read yet, one past its `exp`, or another relying party id or origin counts nothing. A person who never registered a key has no record and no memory: names as before; a record without a key and no memory (every key removed), or a memory with the session's owner not known, counts nothing. **Upgrading:** a host with a `trust.json` counts nothing until the record names its keys (the person registers them on the console; upgrade the login service first), and a person with a record is pinned on every host at once, so the names of `CB_TRUSTED_HUMANS` stop counting there: see the operator guide's chapter on the owner's keys from the key list record. The texts agents read (`bus_info.trust` warning, the MCP instructions, `SKILL.md`) no longer send a person to `choirbus-trust init`: a host is pinned as soon as the person lists a passkey in the console's "Your keys" page, and an approval on a pinned host is signed on the console's Asks page (RT-6.56 step 7) or given at the terminal.
- **The login service states a person's passkeys in a key list record (ADR-024's amendment of 2026-12-15, RT-6.55 steps 1 to 3, the first of two parts):** a person's key list (up to eight keys with credential id, algorithm, public key, label and, after the first, the `key-added` an older key signed; the relying party id and origin; up to 256 removed credential ids) lives in the directory under `keys.<sub>`, and the login service publishes it on `<presence>_keys.<anchor>.v1`, on a stream of its own, `KEYS` (a record in its bounds, about 200 KiB, does not fit `PRESENCE`'s 4 KiB; 90 days, one record per subject, 64 MiB), in the canonical bytes of ADR-022 point 3 (`v`, `anchor`, `rp_id`, `origin`, `iat`, `exp` seven days later, `keys`, `removed`): at each console login, at each credential issue, and by a refresh every six hours. A record with no keys is a record; a person who never registered a key has none. Its own JetStream user needs the new right `presence_keys.*.v1` and the five rights of `KEYS` (`services/auth/nats-server.example.conf`, the operator guide's "Upgrading to 0.125.0"): without them the logins go on, the carrier stays off and the stream is made once a reload grants them. No agent, console login or bridge may publish there (a test per credential), and every agent gets its own consumer `<agent>_keys` (deliver subject `deliver.<agent>.keys`, the last record of each subject).
- **`GET /v1/me/keys`, `PUT /v1/me/keys` and `DELETE /v1/me/keys/{credential_id}` on the login service (RT-6.55 step 4, the second part):** a person reads, registers and removes their own passkeys. The routes take the console's token only (the bus client's token, which an agent's host holds, is refused), a change needs a login of the last ten minutes (`auth_time`), a removal that and nothing more. `PUT` takes `{"envelope": …}`, the base64url of a canonical envelope (`{"v":1,"kind":"envelope","object":…,"proofs":{…}}`): the person's first key a `first-key` that only the new key signs (bound to their anchor and to the relying party id and origin, fixed for the list), every further key a `key-added` that a key on the list signs and the new key signs too, which the login service verifies with the shared checks (RT-6.52 steps 1 to 5, the Go twin `internal/signedobj`, held to `tests/vectors/signed-approval.json`) before it stores the key, up to eight; a credential removed once is never taken in again. After each change the key list record is written at once and the answer says whether (`"published"`). Registering a key needs two new settings, `CB_AUTH_CONSOLE_RP_ID` and `CB_AUTH_CONSOLE_ORIGIN` (the Helm chart's `auth.consoleRpId` and `auth.consoleOrigin`): a first key is made for exactly that pair, and without them `PUT` answers 503 while reading and removing work. With a fresh console token, all keys can be removed and a new first key registered; that is documented in RT-6.55 step 4.
- **The login service issues a member's reader (ADR-035, the login service's part):** a console login of a member of the bus who is no operator and names the kind `person-read` (the NATS connect option `name`, which the console's server sets) gets a reading credential of its own, tagged `person-member`, instead of the send-only one. The login service cuts it at each issue to the person's sphere: the open homes they own or are a member of (at most 64); their own agents wherever they are and the agents whose attested home is one of those homes (at most 256), each by its exact presence subject and its attestation; the crown claims, memberships, ask records, ask cards and goal records of those homes; their own permission prompts and theft notices. Their own agent's home that they do not belong to is no home of theirs (it can only be a public channel). It reads no `STATS`, no other agent's presence or attestation, no public or guest channel, and publishes only the "Seen" on its own theft notices. Without the kind, as an older console connects, a member gets the send-only credential as before, and an operator gets the operator's reader whatever kind it names. The rights matrix in section 8.3 has a column for it.
- **The console's server reads as a member for a person who is no operator (ADR-035 points 5 and 6, the server's part):** a session outside the operators group gets a reader of its own that names the kind `person-read` at each connect, beside its send-only key for trust objects. Its session opens the fleet stream, `/v1/asks`, `/v1/prompts`, `/v1/notices` with the "Seen", `/v1/groups` and `/v1/goals` with what that reader delivers (her sphere alone); the stats, the graph, the threads, the metrics and the answer to an ask stay the operators'. The fleet lists only the agents whose presence came, so an agent outside her sphere is never shown offline. `/v1/me` says `member_view`. A renewal whose token is in the operators group now ends the session, so the next login is an operator's. Her trust objects still go over the send-only key. With a login service before 0.125.0 (no own record comes) the reading ends after 30 s with the refusal, the Manage page works as before.
- **A member's own view in the console (ADR-035, the pages):** a member who is no operator sees the Agents, Asks, Progress and Manage views of her own homes, with what her own reader delivers; no Stats tab, no graph, no per-agent stats, and her asks read only (no answer box, no thread, a line that she answers in the chat). The operator guide and the site say so.
- **The console's page "Your keys" (RT-6.55 step 5, ADR-024's amendment of 2026-12-15):** a person makes a first passkey, adds further ones (a key on the list signs each in), removes a lost one with a fresh login, and moves the passkey their browser made for "Your key at a host" onto the list; the console's server passes each change on to the login service (`GET /v1/keys`, `POST /v1/keys/act`). The page takes the place of the three host steps only while an agent of the person's own runs 0.125.0 or later.

- **The Helm chart takes the probe timings, the sizes of its emptyDirs, the init containers' resources and two env settings as values (#1100):** `probes.liveness` and `probes.readiness` (initialDelaySeconds, periodSeconds, timeoutSeconds, failureThreshold, successThreshold) in `auth`, `bridge`, `console` and `nats` (readiness); `bridge.probes.liveness` adds the bridge's liveness probe, which is off unless set, since its `/healthz` answers 503 while one home is stuck and a restart would not mend that; `secretMounts.initResources`, `secretMounts.sizeLimit`, `console.tmpSizeLimit` and `nats.runSizeLimit`; `bridge.deriveConsoleUrl: false` leaves `CB_BRIDGE_CONSOLE_URL` unset; and the console needs no CA Secret for NATS (system roots). A render without them is the one before. The operator guide's chapter 13 says that the login service's health port 8080 needs a network rule beside 8443 and that the move to the chart's selectors deletes and recreates the three Deployments.

### Docs

- **The website says what 0.125.0 does (#834):** the descriptions and the lede no longer say "Mattermost first" (people answer in the console or, through the bridge, in the team chat); the security answers name the signature a pinning machine checks and the three classes of an ask; a "Your keys" row for the console; the pin answers say that a machine from 0.125.0 reads the keys from the login service. In the deployment view, the row on credentials in the host's environment says what holds today (the NATS credential stays in the MCP server; no host holds a bot token).
- **The docs and the development guides say what the code does without Mattermost (ADR-032, #834):** `docs/protocol.md` describes the NATS lifecycle in place of the registrar and the ephemeral bots; the operator guide no longer says a session falls back to a Mattermost bot, names the Mattermost account as needed only where the bridge is used, and no longer presents the removed `authd dir import` as a way to fill the directory; the login service's warning for an unset `CB_AUTH_LOBBY` says no session gets a lobby over NATS; `docs/smoke-test.md` keeps the NATS check; `dev/compose/README.md` lists the gateway and says which paths need Mattermost; `mcp/README.md` explains running a session without it; the names of the services' READMEs and the testrig's server variable are corrected.

## 0.124.0

### Added

- **Images and the Helm chart from the signed tag (ADR-033, point 9; #811):** from the tag of this release on, `publish.yml` builds the login service, the bridge and the console from exactly the commit of the owner's verified tag (`linux/amd64`, with the version and the commit as build arguments and as the labels `org.opencontainers.image.version` and `.revision`, which the bridge's and the login service's Dockerfiles now take as the console's does), packs the chart with those images' digests in place of its markers and publishes `ghcr.io/dembaca/choirbus-auth`, `-bridge`, `-console` at `:<version>` and the chart as `ghcr.io/dembaca/charts/choirbus:<version>`, each with GitHub's build provenance, in the one gated job of the environment `npm-publish` (now gating them too), before the npm packages. A version already in the registry with another digest stops the job. `scripts/build-images.sh` and `scripts/pack-chart.sh` do the build and the pack, and the `release-dry-run` job of `checks.yml` tries both on every pull request that touches them, without pushing. The operator guide's chapter 13 and its publishing section say how to install the published chart and what to check (`git verify-tag` and `gh attestation verify` side by side). Not proven until the first tag runs it.
- **The chart takes a pod's cluster-specific settings as values, so a lab moves onto it with values only (ADR-033, the operator guide's chapter 13):** each of `auth`, `bridge` and `console` takes `podLabels`, `podAnnotations`, `hostAliases`, `dnsConfig`, `affinity`, `nodeSelector`, `tolerations`, `uid`, `strategy`, `extraContainers`, `extraVolumes` and `extraVolumeMounts`, and the console `metrics.listenAddr` (the port stays 8748). All are empty by default and the render without them is unchanged (a test checks that none of them shows up; the release's render before and after was compared once by hand); a label or annotation the chart sets cannot be replaced, so the selector never moves. Only the console takes a `strategy`: the login service and the bridge stay `Recreate` and a `strategy` there stops the render. The image of an `extraContainers` entry must be pinned by digest. The chapter says what each is for, that an old Deployment's selector cannot be adopted (the old Deployments are replaced), how a policy of your own binds to the pods and how a Gateway API route replaces the Ingress.

### Fixed

- **The login service no longer holds a right for the import of the stats channel (RT-6.45, ADR-032):** the example configurations (`services/auth/nats-server.example.conf`, the chart's copy) granted it `stats.import.*`, and `consumers.Stats.Put` published there, but the import went with 0.118.0 and nothing reached either. The right, `Put` and its helpers are removed; an agent's right is still its own `stats.<name>`, and the console still leaves a line of the old import out of its reports. A host that kept the right in its own NATS configuration loses nothing by removing it.
- **A retired home leaves the Manage page (RT-6.50 step 4, ADR-032 point 6):** `GET /v1/homes` listed every home the person owned, was offered or belonged to, retired ones too, and a membership of a retired home cannot be removed (409), so `nats-pilot` and `agents-stats` stayed on the page for good. A retired home is now in no `member` or `offered` list, and in `owned` only while `CB_AUTH_HOMES_RETIRED_TERM` runs, the time it still counts in `held`; `limit` and `held` are unchanged, a halted home stays, the administrator's views are unchanged. The console's key panes offer no retired home. A login service before this release still lists them. No record changes.
- **The console's Manage page learns an operator's anchor without a reload (RT-6.43 step 2):** the anchor comes with the login's own record, up to 30 s after the login, but the page read `/v1/me` only once, so it said "Your login's anchor is not known yet" until a reload. It now asks `/v1/me` again every 5 s while the anchor is missing, for at most a minute; a person outside the operators group (whose anchor the server asks the login service for at most once a minute) every 30 s, ten times, when the Manage page is on. The pause ends with the page, and a later answer without an anchor no longer overwrites a known one.
- **The follow record's log-once memory is bounded (RT-6.54 step 3, #1081, #1080):** `follow._noted` kept every refusal it had logged for the life of the server, so a flood of distinct records grew it without end; it now holds at most 256 keys and forgets the oldest. Tests: the owner's subject with another signer while the pins are unusable suspends nothing, and a real nats-server delivers the stream subject `trust.<home>.<anchor>` to the trust handler.
- **The waiting listener follows the circle rule too (#1084, RT-6.53 step 6):** `cli/choirbus-listen.sh`, which a Claude Code session without the channel push starts for its listen window, judged the work channel's posts itself with a crown test (`CB_CROWN_UNTIL`), so it woke the holder for a plain post of another circle and never the circle's agent. It now asks `GET /v1/wake`, the same check as the turn hooks and the push, and prints the server's text. `CB_LISTEN_DIGEST_SEC` is read by the MCP server for it, not by the script's environment; a stall of the bus (RT-6.19) wakes the listener of the 👑 too. No record changes.
- **A refused console answer names its true reason (RT-6.43 step 14, #1088):** when NATS refused the answer while the person's login was still fresh, the console said `login_stale` ("Log in again"), which no login fixes: the credential has no answer right in that home (a halted or retired home, or an ask outside the agent's attested home, as in #1085). Such a refusal is now 403 `no_right`: the page says to log in again if the agent trusted the person only just now, else to answer in the chat, with the login link but without turning every answer box into "Log in again"; `login_stale` stays for a window that ended. The refusal counter has the new reason `no_right`. No record changes.
- **The console no longer offers to answer an ask outside the asking agent's home (RT-6.43 step 14):** a person's answer right covers only the home each trusting agent's attestation states, so an ask an agent posted in the lobby or a guest channel got answer buttons whose answer NATS refused, shown as `login_stale` ("Log in again", the lab of 2026-12-15). Such an ask's buttons now stay disabled with "answer in the chat" (`outside_home` on its card), and the route answers it as `unknown` without publishing. No record changes.
- **Another person's record no longer sets a home's follow aside (RT-6.54 step 3, #1066):** a host suspends a home when a record at least as new as the one it holds cannot be judged there (the signing key not pinned yet, or the pins unusable), and those refusals come before any signature check. So a well-formed record with any `signer_key` did it, and a person with an agent of their own in the same home can publish on the trust carrier, under their own anchor. The host now reads the subject the record came on, whose last token the NATS server holds to the publisher's anchor: only a record on the owner's own subject, naming the owner as signer, suspends; any other is refused and logged, and the record held stays in force. With the pins unusable the owner is the signer of the record held, and with none held nothing is suspended. No agent and not the bridge could publish there before either.
- **The turn hooks' wake follows the circle rule for a person's plain post (#1057, RT-6.53 step 6):** `GET /v1/wake`, which the turn hooks of a session without the channel push use, decided such a post by the crown alone, so the first agent of the author's circle was not woken and the holder was. It now asks the same check as the push (`lease.plain_wakes_listener`): the circle's agent wakes, the holder gets the post with its digest. The circle's agent also gets the `agent_thread` marks, so a person's reply without a mention in another agent's thread wakes only that agent, rather than both; the holder's side counts the awaited taker of a release too (#618). A host before this release keeps the old rule; no record changes. In a home of mixed versions, an older holder and a circle agent of this release both wake for such a post (as with a circle agent on the push since 0.123.0); a holder of this release and a circle agent of 0.123.0 without the push leave it to that agent's digest: nobody wakes at once until its digest.

### Docs

- **The owner's key reaches a host without a command there (ADR-024 amended, decided, not built):** the person's passkeys from the console's "Your keys" in a key list record of the login service, a first-use memory at the host or a fixed pin `CB_OWNER_PIN` / `CB_OWNER_PIN_FILE`, always intersected with the record; `choirbus-trust` and the `owner-key` object go, `trust.json` counts as a fixed pin for a transition; RISK-48 names a pin the agent can write and blocking by a taken-over server side. Details in [the proposal](docs/proposals/pin-without-host-commands/README.md).
- **NATS resources and rights in one place** (the owner's request of 2026-12-15): [section 8.3 of the crosscutting concepts](docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights) lists every subject, stream, consumer and bucket with its purpose, writers, readers and limits, and one matrix of what each credential may do; the runtime view, protocol.md and the operator guide link to it, CLAUDE.md and the doc map ask for it with every change of a subject or a right. The administrator's row of section 8.2 now names the `adminOnly` routes, the home routes among them.

## 0.123.0

Needs: 0.123.0 on every host of a home with agents of several owners.
Needs: the bridge at 0.123.0 before the login service.
Needs: the login service at 0.123.0 before the hosts, and an owner for every home.

### Breaking

- **A home has a crown only if it has an owner, and only the owner's agents can hold it (ADR-030 part C, RT-6.53 step 1):** operators give every home an owner (homes made with `authd dir` or an import may have none; they have no crown from this release) and update the bridge, then the login service, then the hosts: a bridge before 0.123.0 drops the attestation's new `home_owner` key, and a login service before it states none, so the crown of every home is unknown until both are updated. After an ownership change (ADR-023), the old owner's agents hold until they log in again, about 15 minutes at most ([the update order](docs/operator-guide.md#update-to-a-new-release)).
- **Inviting other persons to a host is removed; a host pins its owner's own keys only (ADR-024's amendment of 2026-12-15, RT-6.52):** whom an agent listens to beside its owner is the follow record's (ADR-030), so the second way, with its own objects, code and pages, is taken out, not hidden.
  - **Hosts:** the kinds `invitation`, `acceptance`, `renewal`, `removal` and `withdrawal` are refused as unknown, from the carrier, a file or an older store; `choirbus-trust` loses `--home` and `--agent`, `receive` takes a new key or a key removal of the owner, `confirm` a new key, `renew` and `remove` the owner's own pin. `trust.json` keeps form 1 and is read as strictly as before, but **a pin of an invited person that an older release wrote is ignored**: that person is not trusted and approves nothing, and `bus_info.trust` and `choirbus-trust list` say how many pins were ignored. The file changes only at the command's next write, which keeps the owner's pin alone. `trust.pending.json` keeps form 1 with its invitations written empty (0.122.0 reads it after a downgrade); a store of an older release is read without its invitations. The Argon2id code key and the Ed25519 check are gone from `signedobj.py`.
  - **Login service:** no credential carries `<trust>.in.<home>.<anchor>` any more, and a membership of a home gives no right on the carrier; a person publishes on `<trust>.<home>.<own anchor>` in the homes of their own agents only. The send-only credential stays for exactly that: a person outside the operators group pins their own key with it. An agent's trust consumer has one filter, `<trust>.<home>.*`; one made by 0.122.0 with two is brought to it at the agent's next credential. A host of 0.122.0 behind this login service gets no acceptance and no withdrawal any more, so no new person can be pinned there; an invitation its owner sends from a console of 0.122.0 still arrives on the owner's subject and stays unanswered.
  - **Console:** the Manage page keeps "Your key at a host", "Add another key" and "Remove a lost key", **without the `?trust=1` flag** and for everyone with a home, a person outside the operators group included (the page offers such a person every home of theirs; the bus refuses one where no agent of theirs runs). `POST /v1/trust/send` takes `{"home", "envelope"}`; a body with `side` is a 400. The browser loads no WebAssembly any more (`hash-wasm` is no dependency), and the pages' policy is `script-src 'self'` without `'wasm-unsafe-eval'`.
- **The login service refuses a malformed approvers' or admin group, and one group rule for both (#376, RT-6.42 step 3):** `CB_AUTH_APPROVER_GROUP` and `CB_AUTH_DIRECTORY_ADMIN_GROUP` of `/`, with a trailing `/` or with white space refuse the start (`token.CheckGroup`); such a value used to mean "nobody", silently. The directory admin check no longer strips any leading `/` from any path: it follows the approvers' rule, so a top-level group matches with or without its `/` and a subgroup only by its full path (`/p/X` is not `X`). **Breaking:** the admin check used to strip a leading `/` from any path, so an admin group written `team/admins` matched the claim `/team/admins`; now it does not, and nothing refuses the start. Write a subgroup as the group mapper writes it, with its leading `/` (`/team/admins`), before updating.

### Added

- **A person's agents follow another person's crown by a signed record, the host's side (ADR-030 part D, RT-6.54):** a new signed object, `follow`, names a home of another person, whose crown is followed (persons, or the home's owner whoever it is, for sandboxed agents only), sandboxed only, a repo pattern on the whole git remote (`github.com/acme/*`; `*` for any run of signs, no regular expression), hosts and a term of at most 90 days; one that names nobody ends the follow. Each host's server reads it from the trust carrier and judges it in memory against the key its owner pinned (`choirbus-trust init`), again at every use: a host without a pin follows nobody, an older record never replaces a newer one, nothing counts before the carrier is read to its end, and a newer record the host cannot judge (unusable pins, a key not yet confirmed there) suspends the home's follow instead of leaving the older one in force. A `TASK` of such a home's crown holder is then marked `followed` with `followed_by`: a task in the follower's name, never an approval. `bus_info.follow` says what the record names and why it does not count. The login service's carrier is unchanged.
- **Who follows, where the key is pinned, and "Yes, and follow here" (RT-6.54 steps 8 and 9; the owner's choices of 2026-12-15):** every agent's presence states two booleans, `follows` (its host's follow record covers the home's crown holder now) and `pinned` (its host holds a live pin of its owner's key), nothing of the record or a key. The session that holds a home's crown sees `follows: true` in `coordinator("roster")` for the agents that follow it, and sees it go when a follow ends. The login service's `GET /v1/my-agents` gives each of the caller's own agents both flags from its fresh presence, and the console's Manage page counts them per home of another person for everyone ("2 of 3 on a host with your key pinned, 1 of 3 following the crown"). On the Asks page an ask of the person's own agent from such a home that she does not follow there has "Yes, and follow <owner> here": it sends the yes for that one ask, then opens the home's Crown form, where the follow is signed with the passkey or not at all. Every agent on the bus, the bridge and the consoles can read both flags in the presence, so also which hosts hold no pin. A host or login service before 0.123.0 states neither, and the page then shows no count.
- **The console's Manage page signs the follow record (RT-6.54 step 7):** "Homes of other people" (before: "Homes you belong to") has "Crown" for each home: the switch "Follow the crown", whose crown (the owner now, or the home's owner whoever it is, with "Sandboxed only"), "Sandboxed only" (on by default), a repo pattern and hosts, and "Save with passkey", which sends the record for 90 days to the home's trust subject; switched off it sends the one that ends the follow. The page reads no host: a row says what this browser signed. When a home gets another owner than the one followed, a notice says the follow ended and offers "Also follow" the new owner or "Leave it". For it the login service's `GET /v1/homes` names each `member` row's `owner_anchor`, the owner's anchor as hosts read it from login records (a dot kept).
- **The Manage page can remove a lost key (#817, ADR-024 point 5, RT-6.52 step 10c):** "Remove a lost key" sends a `key-removed`, signed by another key of the person that this browser holds for the home. It offers the keys the page signed in itself or takes a full credential id, and a host acts at once without the owner's yes. Shown with the page's other steps for the person's own key (the `?trust=1` flag is gone, see Breaking); a test reads an object the page's builder made through the host's checks.

### Changed

- **The login service states the home's owner in the attestation (ADR-030 part C, RT-6.41 step 3):** the record
  of an agent's credential carries `home_owner`, the anchor of the granted home's owner (omitted when none), and the
  MCP server reads it from the crown holder's record into `CrownView.home_owner`, for the follow's condition "the
  home's owner" (part D). No right changes; older hosts ignore the key.
- **Only the home owner's agents can hold the crown (ADR-030 part C, second amendment, RT-6.53 step 1):** `lease.holder_order` and the bridge's crown record count a claimant only when its owner anchor is the home owner the login record states (`home_owner`); a foreign claimant never holds, however early it claimed, and a record that states no home owner (an older login service) stands for nobody, so such a home has no crown. A person's plain post still goes to their own circle's agent (part B). A host before 0.123.0 still lets a foreign agent hold (RT-6.53's rollout row).
- **One crown holder per home, the same for every server, across owner circles (ADR-030 part A, RT-6.53, MCP
  server and bridge):** an agent of a foreign owner circle no longer makes nobody stand, and a claimant whose login
  record is missing or expired no longer makes the crown unknown for the whole home (#397): such a claimant is passed
  over and blocks nobody. The first claimant with a usable record and an owner holds, whatever this server's trusted
  humans are, so every server names the same holder. What the holder is for this agent is each server's own answer:
  itself, a peer (its `TASK`s are tasks, questions go to it as advice), or another person's agent,
  whose `TASK`s, `ASSIGNMENTS` and nudges arrive `foreign`, as requests, and to which no question is routed.
  `coordinator("who")`, `roster` and the overview name the holder's owner and that role (`crown_owner`,
  `crown_is`); the `crown` debug line adds the role and the claimants passed over. `release(to=)` may hand the
  crown to an agent of another circle. The bridge's crown record leaves such a claimant out instead of answering 503
  `not known yet`, and a reader of another home's record takes its holder by the same rule, without its own trust;
  a holder of another circle is still never mandated. During a rollout, a host before 0.123.0 in a home with agents
  of several owners keeps the old rule and can show a second 👑 until it updates (the `Needs:` line).
- **A person's plain post wakes the first agent of that person's circle (ADR-030 part B, RT-6.53 step 6, MCP
  server):** a post in the home with no mention and not in an agent's thread still wakes the 👑 holder, marked
  `for_crown`, where the holder's login record lists its author (owner or trusted human). Otherwise it now wakes the
  first standing agent, in claim order, whose record lists the author, marked `for_circle` (a new attribute of the
  push and of `wait_for_events`): a person of its circle posted in its home, its to answer. The holder gets that post
  only with its digest and owes no receipt for it. An author nobody's record lists stays the holder's, never a task
  (RT-6.16). `coordinator("who")` and `roster` add `my_owner_wakes`: which agent a plain post of your own human wakes.
  Every server decides from the login records it reads, so for a moment, while one has not read a new record, a post
  may wake two agents or none until its next tick. The turn hooks' wake (the listener) still follows the 👑 alone.
- **A host without a pin says so, and the first login offers to pin (#817, ADR-024 point 9, RT-6.52 steps 7 and 9, RT-6.51 step 2):**
  `bus_info.trust` is now there on every host: on one without `trust.json` or its mark its `warning` says that
  who is trusted still comes from names an administrator can rebind, and that the person pins with
  `choirbus-trust init` in their own shell, never the agent; under corral without the settings directory it says
  so in `hidden`. `choirbus join`, once it wrote the join file, asks on such a host whether to run `init` now and
  runs it only on a typed `yes`.
- **The console's Homes page says when a home carries no agents (#855, RT-6.50 step 8):** a halted or retired home gets the line "carries no agents" beside its state chip, and a home that is not public and has no member shows "no members: no agent can join, the owner's neither" (the directory grants the owner nothing either). The page only reads the home record it already had; a missing chat binding is not shown this way, since ADR-032 it decides only the Mattermost mirror. A home that cannot carry agents for another reason (a session without a bot, as on 2026-12-12) is not visible from the record.
- **The Mattermost election's last caller is gone (#902, RT-6.38 step 4, MCP server):** the roster of a channel that
  is not the session's own NATS home (a guest home in `coordinator("roster"/"tasks")`, the stall check of a guest
  home) still marked the oldest reachable agent that stands as its coordinator when no agent wore a crown, a guess
  the claims never made. It now marks one only by a live 👑, otherwise none, as its `crown` already said. With it go
  `lease._election`, the unread `_SEVERAL` text and `NatsBus.link_bot`, which nothing called since no session holds
  a bot. No record changes: an older host keeps its own guess for such a roster.
- **Text leftovers of three closed issues (#918, #822, #812):** the operator guide's step for the login service's NATS rights says to apply them the way the NATS server takes a permission change (a restart drops sessions briefly, they reconnect), and a change to `services/auth/nats-server.example.conf` now asks for the operator guide in `docs/doc-map.toml`; the testrig's README and the release-branch clause in CLAUDE.md say that `coord-run` fails when any stop is not taken over; the Cursor adapter page says what the background listener does with the NATS inbox and what stays the harness's.
- **Nobody reads plan B's record any more (#1023, RT-6.39 step 5):** the login service has written none since 0.122.0,
  so its readers go too. Every agent's presence consumer drops the filter `presence.planb.<home>.v1`; the login service
  updates each consumer in place at its next credential, so nothing is delivered anew. The bridge's credential no
  longer may create the consumer `bridge_planb` (the bridge has made none since 0.118.0). The host loses its reader:
  `natsbus.decode_planb`, `planb_held`, `PLANB_STALE_SEC`, and the permission path that kept a prompt in the terminal
  as `plan B switch not read`, which only a session without a home reached. Such a session now logs `no relay over
  NATS`, as it already did when no record was held. Agents still may not publish on the subject, and `planb` stays a
  reserved name. A host of 0.118.0 to 0.122.x behaves the same: its reader only ever answered "off".
- **The OpenCode and pi plugins keep their Python environments under `~/.cache/choirbus` (0.123.0, #599 items 15 and 11's citation):** the checkout mode's environment went into `~/.cache/mm-agent-bus/venv-<hash of the checkout>` and package mode's into `~/.cache/ai-agent-bus/venvs/<commit>`, names from before the rename to Choirbus; they are now `~/.cache/choirbus/venv-<hash>` and `~/.cache/choirbus/venvs/<commit>`. Nothing reads the old folders any more; both are caches, so the first start after the update builds the environment once, and the old folders can be deleted. The adapter pages, RT-6.20 and RT-6.27 say the new path. Also: ADR-014's open point cites the session's tie at RT-6.2 step 9 (it said RT-6.10 step 9, which does not exist).
- **The shell's leftover readers of a bot's id are gone (#1026, after #1014):** no session holds a Mattermost bot since
  0.118.0 (ADR-032) and the endpoint file names none since 0.122.0, so `cb_bus_uid`, the status line's crown by a bot
  id (it showed none for a session of this release anyway), `choirbus-status.sh`'s check that the server serves the
  bot `CB_MM_BOT_USER_ID` names, and `cb_state_key`'s fallback to that variable are out; `cb_bus_me` no longer exports
  a bot id. The prompt hook (`hooks/turn-status.sh`) now takes the key of a server's endpoint file (`CB_STATE_KEY`,
  while its process runs) before it asks `/v1/me`, so it still clears the turn and listen files of a server that does
  not answer: before, it did that only for an endpoint file that named a bot id, which no server of 0.118.0 or later
  writes. Kept: the sweep's reads of the session files and endpoint files of releases before 0.118.0 (it keeps the
  state of their bots), `cb_restore_claims`, the old-name table, and `session_file._has_session`, which spares a
  copied name's marker while an old file still names its bot.

### Fixed

- **The crown no longer falls through idle sessions (#1028, RT-6.38 step 5, MCP server):** over NATS a 💤 holder
  yielded whenever another member's presence was `online`, which every live session's is, so the crown passed down
  the claim order through idle sessions, each posting its own `moved … : claim order` line and yielding again at the
  same beat (three lines within a minute on 2026-12-14). Now a holder yields only to a member that is awake (its
  presence card not 💤 `idle`, not silent) and keeps the crown while every other one is idle; a session the claims
  pass through while it is itself not reachable tells no move, and no other session remembers it as a holder, so
  the awake one posts the one line, from the old holder, why `idle`, and the old holder's event names the awake one.
  A session started as a channel that is idle with its channel confirmed states `listening` on its presence card,
  as its status text does (👂), not `idle`, so a 💤 holder still yields to it. A session that does not hold gets
  its `crown_moved` event at its crown beat, not only at its next tick. A silent holder, which keeps the crown one
  crown lease, is not skipped that way (only a 💤 idle one is), so two lines never name different old holders for
  one move (#1037); and a session that does not hold reads the roster at its crown beat only when the holder changed.
- **The bridge's 👑, header line and goal writes take the holder the hosts name (#1059, RT-6.53 step 5):** `Claims.Holder` picked the first claimant by the claims alone, so where that claimant had no usable login record, was another owner's agent or not the home owner's, the 👑 showed on nobody and the real holder's header line and goal records were refused. The status mirror, the header writer and the goal writer now take `CrownView.Holder`: the first claimant `usable` keeps (or the taker of a handover among them, counted only while its releaser stood, as at the hosts), the rule of the crown record and of the hosts' `lease.holder_order`. While the claims or the attestations are unread it names nobody.
- **The login service reads no value as a directory record that is none of its key (#247, RISK-36):** the bridge's credential can make the NATS server write an answer to its own `$JS.API.STREAM.MSG.GET` request onto any subject of the account, a directory key included (the server checks the reply subject against no publish right, a deny does not stop it; the test starts a server from the example configuration). A channel, an identity, a pending claim or a trust record whose value does not name its key now reads as `directory.ErrNotRecord` (an unreadable trust record opens nothing), and the identity and the token replay guard (which has no key) refuse a value with a field they do not know (a real identity record pushed by a consumer the bridge creates); a listing skips and logs such an entry instead of failing. Before, they decoded as an empty record: a forged answer on a channel's key read as a channel without owner and members. Records an agent writes onto a directory key stay indistinguishable; that remains until #1046. The write itself stays possible until the bridge runs in an account of its own (#1046); RISK-36 says what is and is not covered.
- **A first start over NATS claims the crown at its connect-time tick (#378, RT-6.6 step 6):** the tick before the
  backfill ran before the echo of the session's own membership, so it claimed nothing and the backfill was judged
  without the crown. The bus now records its own membership once the announcement is published; the echo replaces
  it, a refused announcement records nothing, and a record without an echo ages out after 24 h like any other.
- **A claim whose process id came back no longer keeps a takeover open (#341, RT-6.2 step 9):** the counter claim `<source>.moving-<pid>` counted as alive while any process ran under that pid, so after a kill in the move window the takeover stayed open until that unrelated process ended: the later starts fell back to the bot id, with stale state and none of the predecessor's. The new name's marker now carries `CB_CLAIM=<claim>` (written before the rename, dropped when the claim is gone), and a claim counts as alive only while that name's `key-<name>.lock` is held. A claim no marker names (from before this version) still counts by its pid.

## 0.122.0

Needs: hosts at 0.118.0 or newer, CB_MM_PROJECT_CHANNEL and CB_MM_CHANNEL unset.

### Breaking

- **The old names of the home list and the lobby are refused (#1016, #815, RT-6.48 step 1):** their grace
  release is over. 0.118.0 renamed them and 0.121.0 still read them with a notice. Now `CB_MM_PROJECT_CHANNEL`
  and `CB_MM_CHANNEL` set alone refuse a host's start ("… is no longer read since 0.122.0; set `CB_AGENT_HOMES`
  instead"), in the MCP server and the shell scripts. Beside an equal new name they pass, with a notice that they
  can go. The console's `CB_CONSOLE_SERVE_MM_PROJECT_CHANNEL` and `CB_CONSOLE_SERVE_MM_CHANNEL` refuse its start
  the same way; set `CB_CONSOLE_SERVE_AGENT_HOMES` and `CB_CONSOLE_SERVE_AGENT_LOBBY`. The console no longer
  serves the old labels `CB_MM_PROJECT_CHANNEL` and `CB_MM_CHANNEL` beside the new ones, so a host before 0.118.0
  gets no home and no lobby from a console of 0.122.0. The settings fingerprint does not change, since it covers
  neither label. A host still reads the old labels from a console before 0.122.0. The `MM_` spellings
  (`MM_PROJECT_CHANNEL`, `MM_CHANNEL`) still name 0.106.0 in their refusal: `config.REMOVED_SINCE` and the shell's
  `cb_env_removed_since` are now keyed by the old name.
- **The login service writes no plan B record any more (#1016, RT-6.39 step 5):** until 0.121.x it wrote, at every
  credential, a record per granted home with every piece on, for hosts before 0.118.0, which the `Needs:` line above
  gives up. Its JetStream user's publish right on `presence.planb.*.v1` can go from the NATS configuration (both
  example configurations drop it): update the login service first, then take the right out, or both together. A
  login service before 0.122.0 on a server without the right logs a refused publish once an hour per home and refuses
  no login. Agents still may not publish there. The subject stays in every agent's presence consumer until 0.123.0 (#1023).

### Changed

- **The dead reads of a bot's id and username are gone (#1014):** no session holds a Mattermost bot since
  0.118.0 (ADR-032) and a start with `CB_MM_BOT_USER_ID` or `CB_MM_BOT_USERNAME` set with a value is refused, so
  these reads always saw nothing. Out: the hook API's endpoint file no longer carries `CB_MM_BOT_USER_ID`
  (it never held a valid one since the NATS name replaced the bot's id) and no longer follows a `user_id` of
  `/v1/me`; `owners` falls back to no id, not to the environment; the pusher asks for the session's own key only;
  `session_file.agent_prefix` reads `MM_AGENT_PREFIX` only (else `agent-`), not a bot username minus its name, and
  `SessionInfo.prefix`, `nats_port._bot_name` are gone; the shell's `cb_agent_prefix` gives the same prefix, and the sweep
  keeps the old derivation for the files of older releases under its own name (`cb_old_file_prefix`). Kept: the start refusal (`config.REMOVED_IF_SET`),
  the `config.RENAMED` rows, the shell scripts' readers (the sweep tells the bots of old session files by them)
  and the `docs/env-names.md` rows, whose "read by" column now says so.

### Fixed

- **`signedobj.encode` reads its mapping once (0.122.0, MCP server, ADR-024, RT-6.52, #1009):** like the console's `encode` since 0.121.0 (#1008), it takes one snapshot of the object (each value once), checks that and writes that, so a mapping whose values change between two reads cannot be checked as one thing and signed as another. A test with such a mapping pins it. The bytes and the vectors are unchanged; a malformed object can now fail as `encoding` or `number` where it failed as `schema` before, which only the writer sees.

## 0.121.0

Needs: CB_AUTH_REQUEST_TIMEOUT unset or within the new bound.

### Breaking

- **The login service refuses a `CB_AUTH_REQUEST_TIMEOUT` above 1.8 s** (#1006): it does not start, and the
  error names the reason. nats-server sends a client its first PING 2 s after its CONNECT (plus up to 20 %),
  also while the auth callout still decides, and a Go client (the bridge, the console) reads that PING before
  its PONG as a failed connect: `nats: expected 'PONG', got 'PING'`. The default of 1.5 s is unchanged; before,
  up to 10 s was accepted. Leave the NATS server's `ping_interval` unset or at 2 s or above for the same reason
  (README, operator guide step 6, the example server configuration). nats-server can turn the short first PING
  off only for a server built into a program, not in its configuration file.

### Added

- **`/choirbus:join` answers without a running MCP server (0.121.0, hooks, RT-6.34 step 10):** with no server answering, the prompt hook no longer ends at "No MCP server of this session answers". It reads the join file `~/.config/choirbus/join.json` itself (data only, never run, the same checks as the server's: this user's plain file, nobody else may write it, form 1, at most 4096 bytes; the home is the user database's, not `$HOME`) and shows the console, the home and the owner, or says there is none and prints the join line to run in the person's own shell; then why the server is not there, most likely first (the last start report, else `--strict-mcp-config`, the plugin not enabled in this `$HOME`, no read grant for `~/.config/choirbus` under corral, `uv`/`uvx` missing) and how to start it without a new session (join, then `/mcp`, the choirbus server, reconnect; not with `--strict-mcp-config`, which needs a new session without it). The hook still never writes the join and never takes a URL from the prompt. `commands/join.md`, `commands/login.md`, the hooks.json description and the operator guide say so. No wire change.
- **A member's Homes page shows their agents by their readable name (0.121.0, login service and console, RT-6.50 steps 4 and 10, RT-6.43 step 3):** `GET /v1/my-agents` adds `alias` to each row, the readable name the agent's credential attests (ADR-018; the credential's own name is a hash on NATS). The trust index record gets the same optional key at each credential issue. The console passes `alias` on when it is of the alias's form and the page shows it as the row's name with the credential's name beside it; with none it shows the name alone as before. A record written before this version has no alias until the agent's next login, so right after the rollout the list shows names only. Older readers ignore the new key (only the login service reads the record), so there is no `Needs:`.
- **A histogram of how long people took to answer an ask, on the Stats page (RT-6.9 step 1, RT-6.43 step 8):** every STATS
  line carries `ask_waits`, six counts of the answered asks by wait (under 1 min, 1-5 min, 5-15 min, 15-60 min, 1-4 h,
  over 4 h; each ask once, an ask without an answer in none), and the asks card draws one bar per bucket for the chosen
  range, the range before as a muted second bar, and a bar for the asks still open; each bar's label states its counts.
  Lines from hosts before this version carry no buckets: the card says n/a for them, never 0, and a range that mixes both
  adds up only the lines that carry them. An older console ignores the new key.

### Changed

- **The old names of the home list and the lobby are read one release longer, until 0.122.0 (#815):** `CB_MM_PROJECT_CHANNEL` and `CB_MM_CHANNEL`, and the console's `CB_CONSOLE_SERVE_MM_PROJECT_CHANNEL` and `CB_CONSOLE_SERVE_MM_CHANNEL` with the old labels it serves beside the new ones for hosts before 0.118.0. 0.118.0 announced them as read until 0.120.0, but that release refused nothing, and the notice still named 0.120.0 as the release that refuses them; it now names 0.122.0. Nothing else changes: the names are still read with that notice, and set beside their new name with a different value they still refuse the start.

- **The skill says why a session has no bus, and the dead bot-token code is gone (RT-6.18, RT-6.10):** the skill's
  "First check" no longer sends an agent to `CB_MM_BOT_TOKEN` (no session holds a bot since 0.118.0, ADR-032);
  for a session without bus tools or a server that does not answer it lists the causes to look at, in order:
  `/mcp` (asked of the human: does `plugin:choirbus:choirbus` run, or its error), a session started with
  `--strict-mcp-config` (only the servers passed on the command line start; only a new session helps), `uv` or
  `uvx` missing or a cloud session without settings, the plugin's server missing in this `$HOME` (under corral each
  sandbox home has its own `~/.claude`), and, with tools present but off the bus, `bus_info`'s warnings and
  `settings` (the join file or `CB_SETTINGS_URL` missing, under corral no read grant for `~/.config/choirbus`);
  the agent tells its human the cause found, never a guess from environment variables.
  Removed: `HOST_MANAGED` (the lifecycle tools are always offered, `session_start` answers `no_bot`), the session
  file's move on the client's roots, the bot check in `login.botless_expected`, the session file's token writing
  and reading (`session_file.write`, `read`, `mark_ended` and the grace period of a kept bot), the token in the
  shell library's session-file reader, and `docs/legacy-bot-setup.md` (release 0.120.0 has it). Kept: the refusal of
  a start with `CB_MM_BOT_TOKEN`, `CB_MM_BOT_USER_ID` or `CB_MM_BOT_USERNAME` set with a value, and the guard that
  drops an old host hook's token inside a corral sandbox. Session nonce files `nonce-<bot id>.env` of older releases stay on disk, unread.

### Fixed

- **The console's signed objects are read once before they are checked (0.121.0, console, ADR-024, RT-6.52):** `encode` in `console/web/src/trust/signedobj.ts` took each value of an object twice, once to check it and once to write it, so an object whose property changed between the two reads could be checked as one thing and signed as another. It now takes one snapshot, checks that and writes that; a test pins it with a getter that changes its value on the second read. The bytes and the vectors are unchanged.
- **The login service starts when the NATS server has no room for an optional stream (0.121.0, login service, #1017):** the lab's rollout of 0.120.0 stopped on `stream PROMPTS: jetstream 500/10028: insufficient memory resources available`, since only a missing right (no answer) kept a stream off. Now JetStream's answers that the server's store or the account's limits have no room (10002, 10023, 10027, 10028, 10047, 10120, 10122) do the same for `GOALS`, `ASKCARDS`, `TRUST` and `PROMPTS`: the service starts with that stream's records off, logs one throttled line naming what the server needs (the stream's size in `max_memory_store` or `max_file_store`, or the account's limit), and makes the stream once there is room, without a restart. `PROMPTS` needs 4 MiB in the memory store (operator guide step 3). An unsafe existing stream still stops the start, and so does `BUS`, `PRESENCE` or `STATS` without room.

## 0.120.0

Needs: the login service 0.120.0 with its nats trust rights before the hosts on 0.120.0 that pin keys.

### Added

- **The Agents page's search takes version, harness and model terms (0.120.0, console, RT-6.43):** `version<=0.119.0` (also `<`, `=`, `>=`, `>`, a numeric `x.y.z` comparison; an agent whose version is unknown never meets one), `harness:claude` (the harness id or its label) and `model:sonnet*` (any case; the pieces between `*` must occur in this order anywhere in the model, without a `*` a substring). Terms and plain words all must hold; a malformed term counts as a plain word. The search box's tooltip names the forms.

- **A send-only credential for members who are no operators (0.120.0, #817, ADR-024 amendment of 2026-12-13, decided by
  dembaca, ask n1:ai-agent-bus-dev:17824, RT-6.52 step 10a):** the login service gives a member of the bus with a right
  to publish trust objects, but outside the operators' group, a console credential that publishes exactly their own trust
  subjects, subscribes to nothing, has no person record or consumers and lasts a minute (or the end of the login window);
  each person has a bucket of 12 such credentials a minute, whose refusal is not charged to the source. A login without such
  a right is refused as before. The console's route uses it (#987, RT-6.52 step 10c): a member who is no operator sends their own
  side of the trust actions (behind `?trust=1`). `GET /v1/homes` also answers the caller's own `anchor` (a subject token, read from the directory identity of the verified token's `sub`, left out while there is none), so the console can name it for a person it holds no login record of. The bucket counts every attempt of a verified login, a refused one too, and a refusal for a missing right is charged to the person and never to the source (the console gateway's one address), so one member without a right cannot lock the operators' connects out.

- **A Helm chart for the central components** (ADR-033, `deploy/helm/choirbus`): the login service, the bridge, the
  console (off by default) and a bundled NATS with JetStream in one chart, or a value for a NATS the operator brings;
  no Mattermost and no Keycloak in it. Secrets only as references to existing Secrets, images by digest only,
  cert-manager `Certificate`s for the TLS files, NetworkPolicies and `helm test`, an example for a lab
  (`values-lab.example.yaml`) and a kind smoke (`deploy/helm/smoke.sh`). The operator guide's chapter 13 says how to
  install it, how to move an existing install onto it and what you still do by hand. Nothing on the hosts changes, no
  `Needs:` line.

- **The Agents page lists an agent that visits a channel under that channel too, with a guest mark** (the owner's request and choice, ask n1:ai-agent-bus-dev:18966; RT-6.43 step 11): in the home grouping each agent stays under its home and now also shows under every channel it is a guest of (`guests` of a group of `GET /v1/groups`), after that channel's own agents, with a door-and-arrow icon (`GuestIcon`, "guest, home ~y"). A group's counts stay its home's agents, a guest holds no crown there, a channel with guests never folds into the quiet row, a search finds a guest under the channel it visits, and the other groupings and the graph are unchanged.

- **`choirbus-trust init`, the owner's first pin at the host (0.120.0, #817, ADR-024 point 3, RT-6.52):** it prints a host
  name, the anchor and a one-time code (16 characters, 10 minutes, once, held in memory only), waits for the console's
  `owner-key` in the trust inbox, judges it against the code, the anchor, the console and the host name it printed (a
  new check in `pinning.owner_key`), and pins it after a typed `yes` at the terminal. Two keys for one code pin neither, also when the second comes while the prompt is open; two envelopes of the same key count as one.

- **A host keeps the trust objects the carrier delivers, for `choirbus-trust receive --inbox`** (#817, slice 4b, RT-6.52 step 10b): the MCP server subscribes its home's `TRUST` consumer and keeps each strict envelope as a file `<hash>.cbtrust` in `trust-inbox` of the state directory (at most 256, 8 KiB each, a removal evicts another kind when full); it judges nothing and writes no pin file. `choirbus-trust receive --inbox [DIR]` opens the folder without following a link, reads and removes only files named by their bytes' hash, judges them with the files' rules and removes them. A host before this release never reads the subject. Needs: 0.120.0 on the host that pins.

- **The carrier for trusted people by invitation, in the login service** (#817, slice 4a, ADR-024, RT-6.52 step 10a): a stream `TRUST` (`CB_AUTH_TRUST_PREFIX`, default `trust`; 90 days, 32 messages per subject, 8 KiB per message, 256 MiB) for a person's signed trust objects on `<trust>.<home>.<anchor>` and `<trust>.in.<home>.<anchor>`. A console login may publish there for the homes of its own agents and the homes it is a member of, from a fresh login only; no agent and not the bridge. An agent with a home gets a consumer `<agent>_trust` on it. Nothing publishes or reads it yet: no host pins before the host's subscription and the console's pages (slices 4b and 5). The example server configuration gains the stream's four JetStream rights; without them the login service starts with the carrier off.

- **The permission prompts in the console, read only** (ADR-015's amendment, the owner's choice of 2026-12-13): the
  Asks page shows the tool permission prompts the bridge relayed as DMs to the operator, for the operator's own agents
  (agent, home, the DM's text cut to 500 characters, age, `open`, `answered` or `expired`, "answer in the DM or the
  terminal"), and the Asks number counts the open ones. Nothing is answered in the console. The bridge writes one
  record per agent on `<prompt>.<owner token>.<agent>` (`CB_BRIDGE_PROMPTS_PREFIX`, default `prompt`; its fixed rights
  gain exactly that publish right), the login service makes the memory stream `PROMPTS` (35 minutes, 4 MiB,
  `CB_AUTH_PROMPTS_PREFIX`) and a consumer for each console login on that login's own anchor only. A NATS server of
  your own needs the four `PROMPTS` rights for the login service's JetStream user from `nats-server.example.conf`;
  without them the console shows no prompts and nothing else changes. No code on the hosts, no `Needs:` line for them.

### Changed

- **The join line runs `uvx --no-config`** (RT-6.51): every place that prints or documents `choirbus join` from the
  release tag (the MCP server's `bus_info`, `cli/choirbus-login.sh`, the console's Add agent drawer, the OpenCode and pi
  plugins, the README, the adapters, the join and operator guides) now says `uvx --no-config --from …`, so a
  `uv.toml` or `pyproject.toml` in the folder it runs from cannot pick another package index. The corral adapter's
  trust lines had it already (#970). It also skips the person's own `~/.config/uv/uv.toml`; `UV_INDEX_URL` and
  `UV_DEFAULT_INDEX` still apply.

- **The website is shorter and in the console's dark look (0.120.0, `site/` only):** the sections after "What you get" say in a few plain sentences what the product does, with no decision, scenario or risk ids and no setting names; "Built and planned" and the architecture, format, people, organise, stats and progress sections are gone. The page carries no release news (no "New in" block, no version in the quick start: it shows `<release tag>` and the console's "Add agent" drawer fills in the current one), only what Choirbus is and where it stands out. The page is dark only and takes the console's colours, its fonts (IBM Plex Sans and Mono, Titillium Web, bundled, no font host) and the illustrations' tokens. The feature pictures' mini cards stay inside their tile.

- **The console says less (0.120.0, console text only):** the footer no longer says "pilot" and "its one write"; the Agents page lost its explaining block under the list; the Asks header is one short sentence ("answer here or in the chat; an answer here counts as yours"); the Stats page lost two sentences (the STATS-lines remark and "the exact words show on hovering a bar"; the bars still carry them as their title).

- **The console's Asks page has a filter (0.120.0).** **Show** open (the default), answered or all, remembered per
  person like Group by; the count in the head and in the tab stays the open ones, and an ask a link points at is shown
  whatever the filter says. Until now the page showed an ask until its agent ended it, answered ones among the open.

- The console's agent detail drawer follows the DG-i canvas: a white drawer of at most 620 px with a header row ("Agent · for <person>") and a bordered close button, the sections tinted on it, Today and Session side by side, the HELLO thread's chips in a 44/80 px grid. Look only; the content, the links and the keys are unchanged.

- The console's graph strip on the Agents page fills the window down to its bottom when unfolded, and its height can be changed with a handle under the graph (a drag, the arrow and Page keys, Home and End for the smallest and tallest, a double click or Escape to fill the window again); the height is remembered per person (RT-6.43 step 12).

- **The login service makes the bridge's buckets and its presence consumer (0.120.0).** At its start it makes
  `KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN` and the consumer `bridge_presence` on PRESENCE when they are missing, with the
  configuration the operator used (`bucket.json`, `seen_bucket.json`; the operator guide's chapter 6 step 2 is by hand
  only for a login service before 0.120.0), and leaves what is there. Its JetStream user needs
  `$JS.API.STREAM.CREATE` and `$JS.API.STREAM.INFO` on `KV_BUS_BRIDGE` and `KV_BUS_BRIDGE_SEEN`
  (`services/auth/nats-server.example.conf`); without them it starts as before and logs one line naming them. The
  bridge's credential gets no create right (a stream's `sources` would let it read what it must not). The operator
  guide drops the step for `BUS_BRIDGE_RECORDS`, which nothing reads since 0.115.0.
- **The bridge refuses a bucket that lets its values travel (0.120.0).** Besides direct get it now refuses, whoever made
  the bucket, one with `sources`, a mirror, `republish`, a `subject_transform`, subjects other than its own
  `$KV.<bucket>.>` or `deny_delete` off; the login service warns of such a bucket it finds. A bucket made by the operator
  from the files is unaffected.

### Fixed

- **A member's Manage page lays out its rows (0.120.0, console):** the rows of "Homes you belong to" and "Your agents" used classes no stylesheet defined, so each name and its details ran together outside the card's padding. Each row now has the card's padding, a separator and a gap between its name and its details, and wraps at 390 px; the "Add agent" button in the page head is a primary button like "New home". Style only.

- **A DM to an agent of another home by its bot name now goes (#991, RT-6.36 step 7).** The name a received DM shows
  as `shown_as` (the bridge's bot of the sender) was resolved only through the bridge records of the receiver's own
  homes, so answering an agent of a home the receiver is not in was refused ("this session has no bot to DM from"),
  while the NATS name went. The bot name now resolves also for such an agent, by the bridge's own record alone (fresh,
  an owner account, the agent's presence naming an owner, the username ending in the agent's NATS or readable name);
  a name a presence states of itself still names nobody, and a name that would name two sessions names none.

- **A call written badly no longer reaches the owner as it came (RT-6.14 step 11, #992).** An ask arrived with tool-call markup in its text: the recommendation ended in `</recommendation>` and went on with `<parameter name="decision">` and the sentence meant as the decision, while `decision` stayed empty. `ask_human`, `post_message`, `reply_in_thread`, `resolve_ask` (`note`) and `goal` (write) now refuse a call whose text field holds `<parameter name=`, `</parameter>` or a closing tag named after one of the tool's own arguments outside a code span; the refusal names the field and says to send the call again with each field on its own, nothing is posted. Markup in a code span or fence still passes.
- **A large backlog no longer blocks `wait_for_events` and `list_recent` (RT-6.2 step 1).** A cloud agent's inbox did not
  drain: with hundreds of unread posts the connect's backfill ran inside the call, the harness cut the call at 60 s, and
  the next call started the whole backfill over, so the unread count only grew. The connect and its backfill now run in a
  task of their own: a call that outlasts `timeout_sec` returns `[]` with `{kind: catching_up, count}` and the next call
  joins the backfill (one connection, one read). A call joins a connect under way for at least 5 s and hands over what is queued already; a connect that failed with nobody waiting is raised to the next call, once. `list_recent` ends after 40 s with the posts it has and a last item
  `{kind: partial}`. Not yet: the read watermark does not move while the snapshot is read, and a start's backlog has no cap.
- **A home that is not public is no longer carried into an open Mattermost channel (security, ADR-016 decision 4, RT-6.42 step 15).**
  The decision says a bridge refuses a binding to a chat channel more open than the bus channel, compared as public or private;
  the bridge never checked it. A non-public home that was bound to an open channel (the directory's id, an import, a mistake)
  mirrored its posts into it. The bridge now reads the carried channel's type by its id (anything but a private channel counts as
  open) and **pauses** a home whose record is not `public` while its channel is open: nothing goes into the channel (mirror,
  history, files, the keeper's lines and joins) and nothing is carried from it (inbound checks before every live event and at every
  catch-up). The reading holds for 2 minutes and is dropped at once on Mattermost's `system_change_chan_privacy` post, a changed
  record and every restart. A paused home does not fail the bridge's health: its reader waits and warns once, and what the agents
  wrote meanwhile is mirrored in order once the channel is private or the home public. A private channel for a public home stays
  allowed; a pinned home without a record is unchanged.
- **The console publishes a person's signed object on the trust carrier** (#817, slice 5, step 3, ADR-024, RT-6.52 step 10c): `POST /v1/trust/send` takes `{home, side, envelope}` and publishes the envelope as it came, under the person's own NATS credential, on `<trust>.<home>.<anchor>` (`owner`) or `<trust>.in.<home>.<anchor>` (`in`), the anchor from the login's own record. An envelope of at most 8 KiB (this path alone takes a POST up to 16.5 KiB), a login of the last 10 minutes, twelve a minute per person, operators only (403 `not_operator`; NATS refusing is `login_stale` after the window, `refused` within it); the answer is only `{"sent": true}`. `CB_CONSOLE_TRUST_SUBJECT` (default `trust`) names the prefix. No page calls it yet.

- **The Manage page's Yours view makes the owner's key and the invitation** (#817, slice 5, step 4, ADR-024, RT-6.52 step 10c): the person makes a passkey in the browser and pins it at a host with the host's one-time code (a MAC over the object), or signs an invitation with it; the invitation's code is made in the page (Argon2id by `hash-wasm`, one WebAssembly module), shown once and kept nowhere. Both go out through `POST /v1/trust/send`, and only for homes with an agent of the person's own on a host of 0.120.0 or later, behind `?trust=1` until `choirbus-trust init` exists; the anchor comes from `/v1/me` (the login's own record), the passkey is kept per anchor and reused at every host; a login older than 10 minutes asks for a new one first. The console's `Content-Security-Policy` gains `script-src 'self' 'wasm-unsafe-eval'` for that module (no `unsafe-eval`, no inline script).
- **The Manage page hands an invitation over, accepts it, renews, takes away and withdraws** (#817, slice 5, step 5, ADR-024, RT-6.52 step 10c): after "Sign and send" the owner gets the invitation's text and, separately, its code; the person pastes both into "Accept an invitation" (their own passkey, the code checked in the page, never sent), and the owner can renew or take away people's trust and a person can withdraw, each signed in the browser and sent through `POST /v1/trust/send`. "Add another key" makes a second passkey and sends a `key-added` signed by the key the browser holds and by the new one; the host keeps it pending until its owner confirms it. Review fixes of the final security pass: accepting an invitation no longer replaces the owner's stored key (it is kept only as the member record), a new key is signed in with the key of the home's own side, the owner-key's anchor field is read-only and an owned home is offered on the owner side only.

- **The Manage page's send works for members who are no operators** (#817, slice 5, step 6, ADR-024 amendment of 2026-12-13, RT-6.52 steps 10a and 10c): a person outside the operators group sends their acceptance, new key or withdrawal over the login service's send-only credential, one connection for each send (connect with the login's access token, publish, flush, close; one key a session), where `POST /v1/trust/send` used to answer 403 `not_operator`. Only for a home the login service's `GET /v1/homes` lists for them (any other is 403 `refused` before a connection is made); their anchor for the subject comes from the same answer (`anchor`), asked again at most once a minute, and `/v1/me` carries it from there; the page shows them the member's side only, when they belong to a home.

- **The console's "Homes" tab is "Manage", before Stats, and the signed objects exist in TypeScript** (#817, slice 5, step 1 and 2, ADR-024, RT-6.52 step 6). The tab order is Agents, Asks, Progress, Manage, Stats (Stats always last, a test pins it); the view id stays `homes`, so every address keeps working. `console/web/src/trust/signedobj.ts` is the twin of `signedobj.py`: canonical bytes, a strict reader, the kinds, the code key (Argon2id by `hash-wasm`, pinned to 4.12.0 (4.13.0 rebuilt its WASM binaries, which cannot be audited), new in the console's bundle), the owner-key MAC and a passkey's assertion by WebCrypto, run against `tests/vectors/signed-approval.json`. No page uses it yet.


## 0.119.0

Needs: an install that skipped 0.118.0 needs the nats publish rights of the login service, see the operator guide.

**The turn-end IDLE request is rarer and shorter (#869).** The server asks for an `IDLE` at most once per `CB_IDLE_ASK_SEC` (default 1800 s, `0` for no interval) and not at all when the agent posted only plain replies in threads since its last one; the text is one short paragraph. OpenCode and pi follow through the same server rule; Claude Code's Stop hook still blocks (it cannot add a hint without blocking), now seldom. Codex, Cursor and Vibe have no turn hook. `BYE` is not touched. A server older than 0.119.0 answers 404 to the hook's new `POST /v1/idle-asked`, which the hook ignores.

**The home in a join URL is only a default (#814).** `choirbus join` says in its summary and its confirmation line that
the URL's home is a default for checkouts that name none, and a URL without a home stays valid. A project names its
own home in `CB_AGENT_HOMES` in its settings (`docs/join.md`, "A second home on this host") and needs no new join;
the console's "Add agent" drawer shows that line for each own home next to the join URL. The join file's console,
owner and fingerprint stay host-wide and no project setting reaches them; the login service still grants a home by
directory membership alone.

### Added

- **A person sees her own agents** (#927, the second part): `GET /v1/my-agents` on the login service's admin API lists the
  agents of the token's person that hold a credential now, each as name, home and the time of its last credential (the
  unexpired trust-index records she owns; nothing else of them, never another person's, no parameter), and the console's
  Homes page shows it as "Your agents · signed in now" to a person outside the operators group. No NATS change. The trust
  index record gets the credential's issue time (`iat`); an older record shows "last credential unknown", and "signed in now" can include an agent stopped in the last 15 minutes. A login service before 0.119.0 has no route: the page shows no list and no error. The page's
  homes list no longer drops `member` between the console and the browser.
- **A member sees the homes she belongs to** (#927, the first part): `GET /v1/homes` has a `member` list (name, owner's
  `sub` and state of each home she is a member of and neither owns nor is offered; read-only, nothing else of the record,
  the owner's name alone in `names`), and the console's Homes page shows it under "Homes you belong to". The
  Administration tab is shown to the operators only (it has no action).
- **Trusted people by invitation, slice 1 of 3 for 0.119.0, not active yet (#817, ADR-024, RT-6.52):** the signed
  objects' encoding and the checks of their signatures (`signedobj.py`: canonical bytes, a strict reader of the eight
  kinds, a passkey's assertion, the code key and the owner-key's MAC) with the shared vectors in
  `tests/vectors/signed-approval.json`. Nothing calls them yet: no host pins a key and behaviour is unchanged.
- **Trusted people by invitation, slice 2 of 3 for 0.119.0, not active yet (#817, ADR-024, RT-6.52):** the host's pin
  store and its gate. A host with `trust.json` or its mark `trust.pinned` in `~/.config/choirbus/` trusts its pins
  alone (not `CB_TRUSTED_HUMANS`, not the login service's list), refuses every unsigned approval of an ask and every
  unsigned permission verdict, and trusts nobody when the file cannot be read; `bus_info.trust` and the start's line
  show it; the person's command `choirbus-trust list|reset` runs at the host's terminal. `choirbus-trust init` refuses
  until the console's pages exist (0.120.0), so no host pins and every host runs as before.
- **Trusted people by invitation, slice 3a of 3 for 0.119.0, not active yet (#817, ADR-024, RT-6.52):** the host's checks of
  the signed objects (`pinning.py`): the envelope, the owner's first key, invitation, acceptance, the owner's confirmation,
  another device, a lost key, renewal, removal and withdrawal, with the order rule (a removal outdates every grant signed
  no later than it) and the terms of 90 days. Pure functions that nothing calls yet; `trust.json` also holds the pinned
  console's origin and relying party and the notes of removals.
- **Trusted people by invitation, slice 3b of 3 for 0.119.0, not active yet (#817, ADR-024, RT-6.52):** the person's
  commands at the host's terminal: `choirbus-trust receive <file>...` (judges envelopes of signed objects, keeps an
  invitation, an acceptance and a new key for the owner, applies a renewal, a removal and a withdrawal at once),
  `confirm` (the owner's yes to what waits, read again from the signed objects), `renew` and `remove`. Nothing brings an
  envelope to a host before the console's pages (0.120.0), and `init` still refuses, so no host pins.

### Changed

- The start notice for `CB_SETTINGS_URL` no longer says it is read "only until 0.115.0": it is still read, and a later release removes it. Text only (ADR-028 point 1).

- The crown's Mattermost election is removed (#902): since 0.118.0 every home runs over NATS and no session has a bot, so the election, the slot look, the hand-back, the take and release of a Mattermost home and their crown-log words (`election`, `slot`, `take`, `taken_over`, `two_crowns`) are gone from `lease.py` and `crownlog.py` (the NATS home's claim order, RT-6.38, is untouched; `receipt.py`'s Mattermost half and the dead handlers in `nats_port.py` follow). `coordinator.md` loses its Mattermost lines.
- The rest of the crown's Mattermost election is removed (#902, part 2): the members' watch of the holder's receipt and the claim over a missing one (`receipt.check`, `slot_over`, `take_over`, `receipt_holder`, the `crown_taken` post and its yield), the ask routing's earlier look for a missing receipt (`receipt.missing`, `askroute._no_receipt`; it never fired over NATS, so the 15-minute rule of RT-6.25 step 6 is what ran and still runs), and the globals they kept. The log word `receipt` goes with them.
- **Receipts: an edit that newly names an agent, a receipt across a restart and a turn that never ends** (#892,
  #891, #894, RT-6.12 step 7): an edited post the inbox queues as a mention gets its 👀 once, like a new post
  (no peer watches the 👑's receipt for it); the posts a server owes a receipt for are kept in
  `receipts-<key>.env` and given back by the next server of the session, so a restart or `--resume` no longer
  loses them; and when the Stop hook never ran and the agent shows no sign for 10 minutes, the heartbeat takes
  up the posts that came during that turn, so they get their 👀 and not only the ⏳. A new state kind
  (`receipts`) that the sweep removes with the bot's other files.
- **Receipts: a DM, a broadcast and a mention of an absent agent** (#890, #893, RT-6.12 step 7, RT-6.21): the
  addressee of a DM from a NATS agent (not an fyi one) sets its 👀 (and ⏳ during a turn) as a reaction on the DM lane to the
  sender (`NatsPort.add_reaction` takes a receipt on a DM id; a DM of a relayed Mattermost bot and a group DM
  have no route and get none); `@channel`, `@here`, `@all` and a post `to all` are receipted by each agent they
  wake; and the server that answers a mention of an agent gone or not here puts a 👻 on the post besides its
  note. A broadcast is receipted only in the home (not the lobby) and a 👻 is not set on a gated post or one that also
  names an agent that is here. Not yet: a human's post with no crown holder to wake, the sender's own read of a DM's
  receipt (no tool returns a sent DM's id) and the bridge's translation of these reactions for a person's DM.

- Timing tests of the login service no longer depend on the machine (#910): the burst's budget is apart from the callout timeout. Tests only.

- Docs only: the upgrade to 0.118.0 names the nats publish rights the login service now needs (#918), and the ADR texts are cleaned of what is no longer true (#839).

- The testrig's `coord-run` fails when any hard stop of the crown holder is not taken over within its deadline, not only when none is (#822, ADR-014 phase 4): 4 take-overs of 5 stops was a green CI step. The 30 s target at p95 stays a reported number.

- Tests after 0.118.0 (#908): the assertions that the fake Mattermost chat was never called (it is no longer given to the port, so they held always) are gone; a case with the code `not_this_channel` and an unrelated text, and one with a forged copy from a bot that is not the record's, pin what they claimed. A post naming a Mattermost channel id that is none of the session's NATS channels (a guest's id is known to no session) is refused with a text that says so instead of "does not run over NATS".

- A full ask card in non-ASCII text no longer loses all four of its texts when the record is too big: the newest ask drops its largest text as encoded, one at a time, until the record fits, and is marked `cut` as before (#308, RT-6.11 step 8).

- A join in a session whose MCP server never started says so and what to check (the harness's MCP list, the plugin enabled, `uv` and `uvx` on the PATH, a cloud session's environment), instead of only that no server answers (#881, RT-6.34 step 10). The shell's explanations of a missing server and its environment warnings start with `choirbus:` instead of `mm-bus:`.
- `bus_info.settings.differs` names only the settings a value in the environment really overrides, each with where it is set (`CB_NATS_URL (set in the environment)`), and is `[]` when nothing is overridden. It named the record keys (`MM_REGISTRAR_KEYS`) in a fresh session when the console had only begun to serve them since the last confirmed set (#867, RT-6.48 step 13). What a console moved since the last confirmed set stays in the text of a refusal, and under `tls-only` (which compares nothing) shows as `bus_info.settings.changed_since_confirmed` (names only) and in a start notice.

### Fixed

- A crown holder busy in a long turn no longer yields the crown over its own ⏳ (#845): a person's post that came during the
  turn got the holder's ⏳, but its server read the receipt back through the bridge's history, which shows no bot's
  reaction, so after `CB_ACK_WAIT_SEC` and one crown beat the holder claimed again behind the others and the crown moved by
  the claim order. The server now counts the receipts it set itself.
- The testrig no longer counts a delivered frame as lost when the receiver read the post before the send's answer came back: the text match ignored the backticks the sender's server writes around `TASK`, so only the post id could match. It made the "told gone" step's baseline lose 1 to 3 frames of 100 now and then, and restart, stall and kill-client lose more (#875).

- The reason of a crown move from a silent holder reads `silent` over NATS (#848): the presence card states `silent`
  (the last sign of an agent that shows none, RT-6.6 step 1), and `lease._why_left` reads it from the roster row; it read
  `claim order` because no status text carries the silence there. An older host ignores the key.
- The bridge's inbound side warns once for a home that stays without a channel (#810): `inbound: a home still does not
  carry people; retrying` came every minute without end for the same error; it comes once per text of the error (debug
  while the text stays the same, as the home keeper's rule, #766), and a home that carried in between starts over with its
  error line.
- The MCP server's lock (`mcp/uv.lock`) takes certifi 2026.11.20 (the CA bundle without the emSign roots whose
  intermediate keys were compromised, GHSA-6q48-6c7w-9gw2) and opentelemetry-api 1.46.1 (the `tracestate` parsing
  fixes, GHSA-xcq7-p3pf-p88h, GHSA-mf5v-w3w3-f6cg); `console/server/uv.lock` already held both newer (#823).
- The development-only npm trees take the fixed versions (never shipped; they run in `npm ci` and the tests): `console/web`
  has vitest 3.2.7 and `tinypool` 2.1.2 by an `overrides` entry (the two critical alerts); `opencode` has `cross-spawn`
  7.1.2, `tar` 8.1.8, `glob` 15.0.3 and `minimatch` 11.0.13 by `overrides` (`npm audit`: 0 alerts, plugin tests and type
  check green). Two moderate alerts on `@vitest/mocker` stay in `console/web` until vitest 5 (a breaking step, #823).

- **A confirmed channel ends a running listener (RT-6.12 step 1, #943).** A session that confirmed its channel check
  (`channel_ok`) while a background listener ran kept it until its window ended. `channel_ok` now ends it and closes
  its window (only a process that runs this plugin's `choirbus-listen.sh --until …` is signalled), a listener that starts after the
  confirmation exits at once, and the Stop hook's reason says a listener is right exactly when no channel is confirmed.

## 0.118.0

Needs: CB_AUTH_MEMBER_GROUP on the login service.
Needs: CB_BRIDGE_MM_ADMIN_TOKEN_FILE on the bridge, or every person goes out unbound.
Needs: the login service at 0.118.0 before the bridge.
Needs: the hosts at 0.118.0 right after the login service.
Needs: the bridge at 0.118.0 before the console.
Needs: CB_RECORDS_URL served by the console before the hosts update.
Needs: a host with CB_MM_BOT_TOKEN no longer starts.

**The core runs on NATS without Mattermost, and the login service takes only the bus's members:** plan B is the only
plan (ADR-032), so no host holds a Mattermost bot or token, and the login service asks Mattermost nothing: identity
comes from Keycloak and membership from the directory, with the Keycloak group of `CB_AUTH_MEMBER_GROUP` as the
bus's members. The bridge alone binds a Mattermost account to a person, through the login service's identity
records. A person's remark in an ask's thread is granted (ADR-031, the agent's side follows). Breaking: the
Mattermost-only paths and their names are gone and `CB_AUTH_MEMBER_GROUP` is required (see below).

**Hosts before 0.118.0** (0.117.1 and older) keep running and approving until 0.120.0, since the login service still
writes their plan B record, but the login service no longer writes the account record they read: **mentions of people
go out as plain text** (also the `@` of an `ask_human`, so nobody is pinged) and a bot's link to its owner stays
unproven. Update the hosts right after the login service, in the order of
[the upgrading guide's steps for 0.118.0](https://github.com/dembaca/choirbus/blob/v0.131.0/docs/operator-guide/upgrade-notes.md#upgrading-to-01180-the-core-without-mattermost).

### Breaking

- **`CB_AUTH_MEMBER_GROUP` is required on the login service** (ADR-032 point 3): unset, the login
  service does not start; set it to the Keycloak group of the bus's members before the update
  (details under *Changed*). The Keycloak `offline_access` role and the console's `roles` scope
  stay needed for the people's login at the console.

- **A home's signed records are read from the bridge only** (ADR-032, #831, part B2b-4): the ask mode,
  the mandate, the crown and the debug setting come over HTTP from `CB_RECORDS_URL`, which the console
  serves; the fallback to the registrar's `…/register/v1` (`MM_REGISTER_URL`, `CB_MM_CHAT_URL`) is gone,
  so a host without `CB_RECORDS_URL` reads none of them (it reads nothing and sends no request). The
  readers live in `records.py`, no longer in the Mattermost adapter. Check the console serves
  `CB_RECORDS_URL` before the hosts update (operator guide, upgrade step 5).
- **A session without a NATS home refuses the start** (ADR-032, #831, part B2b-4): there is no Mattermost
  adapter to fall back to, so a host whose `CB_NATS_HOMES` names no home, whose login (`CB_LOGIN_ISSUER`,
  `CB_LOGIN_CLIENT_ID`) is not set up or whose `CB_NATS_URL` is missing is off the bus with a `BusRuntimeError`
  that says which (`bus_info` and the start line show it). A failed tool call no longer adds the hint that
  the registration secret was refused: no host registers a bot.
- **Leftovers of the bot path are gone** (ADR-032, #831, part B2b-4): `bus_info` carries no `bot` and no `no_bot` key
  (`session_start` still answers `no_bot`); the pi extension passes no `MM_REG_SECRET` (`MM_REG_SECRET_GOPASS` and
  `MM_REG_SECRET_CMD` are read nowhere); `cli/choirbus-lib.sh` has no Mattermost REST helpers any more (`cb_api`,
  `cb_chat_url`, `cb_bot_token`, `cb_team`, `cb_work_channel_id`: a script of your own that sourced them must call the hook API);
  `hostjoin` adds the homes of `CB_AGENT_HOMES` to `CB_NATS_HOMES` for every session; the texts of the sandbox
  refusal and of a home left out of `CB_NATS_HOMES` no longer speak of a bot or of Mattermost.
- **No session holds a Mattermost bot** (ADR-032 point 2, #831, part B2b-4): `CB_MM_BOT_TOKEN`,
  `CB_MM_BOT_USER_ID` and `CB_MM_BOT_USERNAME` set with a value refuse the start (empty, they pass);
  `session_start` registers nothing (it answers `no_bot`, or why the session is off) and
  `session_end` only closes the inbox; `skills/choirbus/self-registration.md` is gone.
  A host takes no Mattermost chat address or team any more: `CB_MM_CHAT_URL` and `CB_MM_TEAM` are ignored, not
  refused (the console keeps serving them, since the fingerprint covers the first and hosts before 0.118.0 read both),
  and the registrar's `MM_REG_SECRET` and `MM_REGISTER_URL` are not needed; `CB_MM_BRIDGE_BOT` is still read. A host
  set up by hand needs ten values (operator guide, "Updating to 0.118.0").
- **The core runs on NATS without Mattermost** (ADR-032, #828, package E #834 for the docs,
  site, test and dev): plan B is the only plan. No switch is read or written, no host holds a
  Mattermost bot or token or calls Mattermost, and the login service asks Mattermost nothing:
  identity comes from Keycloak and membership from the directory, so an offboarding happens in
  Keycloak (the site's Security Q&A and the operator guide's steps for 0.118.0 say so). The
  bridge alone binds a Mattermost account to a person. Removed names refuse the start (the
  list is in `docs/env-names.md`). Lab steps after the release: retire the homes `nats-pilot`,
  `agents-stats` and `agent-playground`, remove the Mattermost settings of the login service
  and the hosts.

- **The login service grants a person's remark in an ask's thread** (ADR-031, #770, part one): the
  person credential publishes `<bus>.remark.<home>.<anchor>` for the homes and within the window
  of its answers, its payload limit grows from 1024 bytes to 8 KiB, agents' and the bridge's
  credentials deny `<bus>.remark.>`, and each agent's people consumer and the bridge's home
  consumer gain the `<bus>.remark.<channel>.*` filter (added in place to the consumers there).
  Nothing publishes a remark yet: the agent's side, the bridge's copy and the console's endpoint
  follow.
- **Plan B is the only plan in the login service** (ADR-032 point 1, package A of #828, part one):
  the directory's `planb` list is no longer read or written, `authd dir planb` is gone and
  `CB_AUTH_HOMES_PLANB` set refuses the start (see `docs/env-names.md`); a `planb` key in a `PUT`
  from an older console is ignored. For each granted home the login service writes the record on
  `<presence>.planb.<home>.v1` with pieces 1 to 13 and 15 on, so hosts before 0.118.0 keep
  running without a bot, until 0.120.0.
- **The login service asks Mattermost nothing** (ADR-032 points 3 and 4, package A of #828, part two,
  **Breaking**): who may log in is the Keycloak token and the directory's membership alone, so a person
  deactivated, made a guest or unbound in Mattermost is no longer refused by the bus (offboard in
  Keycloak or remove the person from the homes, Section 11). The login service holds no Mattermost
  address, team or token: `CB_AUTH_MM_URL`, `CB_AUTH_MM_TEAM`, `CB_AUTH_MM_TOKEN_FILE` and
  `CB_AUTH_NAME_BINDING` set refuse its start; `authd dir import` and `authd dir stats-import` are
  gone (stats from before 0.110.0 are no longer imported); the account index follows the token's
  `preferred_username` at every login; the bridge's alias check reads that index. It publishes
  two records per person instead of the account record and its proof on
  `<presence>.account.mattermost.*`: the bridge's **identity record** on `<presence>.identity.<anchor>.v1`
  (`{"v":1,"sub","anchor","ldap_id","approver","token_iat","iat","exp"}`, no agent reads it) and
  the hosts' **anchor record** on `<presence>.anchor.<anchor>.v1`
  (`{"v":1,"anchor","approver","token_iat","iat","exp"}`); a login whose username another identity
  holds in the account index is refused until an administrator confirms the move
  (`authd dir account set`); an installation with nothing to import marks its directory with the new
  `authd dir init`; the login service writes no `binding.mattermost.*` and
  keeps no hourly sweep (old keys stay unread and can be deleted by hand). Hosts and the bridge read
  the new record in their own packages; the login service goes first, between the two people's posts
  have no binding for a few minutes. The bridge's consumer is now `bridge_identity`. `identity` and `anchor` are reserved agent names (the login service's, the MCP server's and the bridge's lists).

### Changed

- **`CB_AGENT_HOMES` and `CB_AGENT_LOBBY` replace `CB_MM_PROJECT_CHANNEL` and `CB_MM_CHANNEL`** (#815): the
  names spoke of Mattermost, channels and projects, none of which the core bus has; a session's homes are a
  list (the first entry is the home, the others are guest homes) and the lobby is one name. The old
  `CB_MM_` names are read until 0.120.0 with a notice (a grace release, `docs/env-names.md`); the `MM_`
  spellings stay refused since 0.106.0. A console serves both labels until then, so a host before
  0.118.0 keeps its home and lobby, and the console's own `CB_CONSOLE_SERVE_MM_CHANNEL` and
  `CB_CONSOLE_SERVE_MM_PROJECT_CHANNEL` become `CB_CONSOLE_SERVE_AGENT_LOBBY` and
  `CB_CONSOLE_SERVE_AGENT_HOMES` (the old ones read until 0.120.0 too). The `_ID` pair
  (`CB_MM_CHANNEL_ID`, `CB_MM_PROJECT_CHANNEL_ID`) is not renamed.
- **The hosts write no status, header or emoji call to Mattermost, and read no switch or pinned post** (ADR-032
  point 1, #831, package B2b-2): `lease` shows the status only through the presence the bridge shows
  (`status_mirrored`) and sends the header line only to the bridge (`_to_bridge`); the direct header write
  (`channel_header`, `set_channel_header`, `with_bus_header`), the custom-emoji lookup, the console link of the
  direct path and `set_presence`/`set_custom_status`/`clear_custom_status` are gone from the chat port. The ask
  mode reads no posts of the home for a switch (`askroute.mode` has no `reread`), which also ends the history
  wait of up to 35 s at the crown's tick in a home without pinned keys: the default holds until a switch arrives
  as an event. A mandate is read only from the signed record (no `pinned_posts`). The shared test vectors keep
  their `headers` cases for the bridge's own test. RT-6.6 steps 1 and 7, RT-6.25 step 2 and RT-6.26 step 1.
- **A post that wakes an agent gets its 👀 from that agent, and a receipt that fails is seen** (#813, RT-6.12 step 7):
  the receipt is owed by whom the post wakes, by the rules `channel.wake_reason` pushes by, not by the 👑 alone (a DM or group DM, a mention of an absent agent and `@channel` are not yet receipted). The addressee sets it for a post
  that names it or answers in its own thread (the home, a guest channel and the lobby alike), the 👑 or the
  awaited taker (#618) for a post that wakes only the crown, and nobody extra for a human's reply in another
  agent's thread (before, the 👑 showed a 👀 for a post it was never given). A reaction that fails twice is a
  warning, and `bus_info.receipts` counts the posts owed and the reactions set and failed, with the last failure. Not yet: a DM, an edited
  post, a receipt across a restart, a mark for a post nobody is woken for (own issues for 0.119.0).
- **A session start that fails says so, with the next step** (#825): a new `startstage.py` records
  each failed stage (a removed name, the console's served settings, the login, the bus, a home the
  credential does not grant) and shows it in the session start's line, as the first key `for_person` of
  `bus_info` and in `/choirbus:join`, which also reads the last refusal from this session's `start-stage-…json` in the
  state directory when no server answers (exit 3). The fingerprint lookup is tried three times (at most
  about 12 s) and its failure says "restart the session", never "set the fingerprint"; every case in
  which no login runs is logged; a guest home that is not granted is named and left out, the
  session's own home not granted keeps it off with its reason; the same refusal three times in five
  minutes stops the next start from logging in (a success, a changed setting, `/choirbus:join again` or
  five minutes end it); the grant is checked at the start itself.
- **The login service takes only the bus's members** (ADR-032 point 3, #832 follow-up, decided by dembaca,
  ask n1:ai-agent-bus-dev:15646): the new required setting `CB_AUTH_MEMBER_GROUP` names the Keycloak group
  (as the group mapper writes it, with or without a leading `/`) whose members may use the bus. Unset,
  the login service does not start. An agent's token without the group gets no credential (`login: not a
  member of the bus's group`), and a console person without it is outside the login rule (403 on every
  route that takes a console token). Offboarding is now also: take the person out of that group. The console's
  operators need it too (their credential, RT-6.43 step 2). An agent's login that is granted no home at
  all is refused (`login: no home granted; …`) before anything is written: no identity, no anchor, no
  account index entry, no name moved; a person at the console needs only the group.
- **The bridge proves the binding of a Mattermost account to a person itself** (ADR-032, #833, part
  two): it reads the identity record `<presence>.identity.<token>.v1` through its own consumer
  `bridge_identity` instead of the account records and proofs (`bridge_accounts` is gone), proves
  an account by the same two proofs (OpenID `auth_data` = `sub`, LDAP `auth_data` = `ldap_id`; a
  name alone proves nothing) and finds the accounts with a sweep of the users through the admin
  token (at the start, at a change of the identities, every 15 minutes). The bridge's right for
  `bridge_identity` on `presence.identity.*.v1` comes with the login service's identity records.
- **The bridge's mention guard leaves code alone** (#827): `mirror.DefuseMentions` put a zero-width
  space after every `@`, also in fenced blocks and code spans, so a command copied from Mattermost
  (a jsonpath `[?(@.name=="x")]`, `user@host`, `@choirbus/pi`) failed with `unrecognized character
  U+200B`. It now defuses only an `@` outside code that Mattermost reads as a mention (no letter or
  digit before it, a letter or digit after), as the MCP server reads one (RT-6.11 step 1); the cases
  are shared in `tests/vectors/mentions.json`.
- **Every plan B piece is on in the MCP server, and every session decides for no bot at once**
  (ADR-032 point 1, #831, part one of package B): `planb.on` is true for every piece and named
  channel, and the host no longer reads `<presence>.planb.<channel>.v1`; `nobot.decide` holds "no
  bot" without waiting for any record (no `DECIDE_SEC`), so `bus_info` never says "a bot is needed
  (piece N is off …)". `CB_PLANB_TEST` is still a known name but read no more. A bot token set
  with a value refuses the start (B2b-4, under *Breaking*); a mandate is
  only the signed record in every session, also without a NATS port (no pinned post counts). Two fail-closed fixes in `NatsPort`
  that the always-on path made reachable: a send while the bus is not up names that cause rather
  than the missing channel record, and with the NATS side gone before the channel record was read a
  person's event from Mattermost is dropped, not kept.
- **`planb.py` is gone from the MCP server** (ADR-032 point 1, #831, part B2b-1): its callers answer as
  every piece being on, with no switch read; `natsbus.MAX_PIECE` bounds a bridge signal's pieces.
  The older hosts' rows load a sibling module today's package no longer has from their own tag.
  The dead branches the constant answers left are folded (`mandate.switches`, `NatsPort`'s switch
  wait and `_read_home_id`, `lease.status_mirrored`).
- **The hosts read the login service's anchor record, and take the bridge's bot record on its word**
  (ADR-032 point 4, #831, part 2a of package B, after #842): `<presence>.anchor.<token>.v1` is
  decoded strictly (the newest token wins, at most 15 min from its write) and carries the approver
  flag; a bot is a NATS name's link by the bridge's fresh record alone (username rule kept), since
  no account record binds its owner account any more; the people an agent's @mention may ping are
  the people of the session's own attestation. Without this, every link read as unproven and every
  mention of a person went out plain.
- **The kept state is keyed by the NATS name without asking a switch** (ADR-032, #832, part of package C):
  `session_file` no longer reads plan B piece 2, and the hook API's 503 for a session without a name
  yet always says `no_bot` (every session is without a bot). The tests of a switch that is off are gone.
- **The bridge runs every plan B piece in every home** (ADR-032, #833, part one): it keeps no
  switch, no longer reads `presence.planb.<channel>.v1` and has no consumer `bridge_planb`; no home
  waits for a first replay of switches. Its signal names pieces 6 and 7 always, 8 while its file
  handler is wired and 10 while its permission handler is wired. A person's post binds only by the
  proof of the account's binding (the admin token), as in a home with piece 4 on until now; without
  `CB_BRIDGE_MM_ADMIN_TOKEN_FILE` every person goes out under `-`.
- **`GET /v1/pending` counts the NATS inbox in a session without a bot** (#812, ADR-032, part of
  package C): the count is what `wait_for_events` would hand over now (a DM from the DM lane, a
  mention, a reply in an own thread, a reaction on an open ask; no gated post), not a chat's unread
  counters, which a session over NATS never had. A Cursor, Codex, Vibe, OpenCode or pi listener
  without hooks now wakes.
- **`choirbus-sweep.sh` removes files only; `cli/choirbus-unregister.sh` is gone** (ADR-032, #832, part of
  package C): the sweep unregisters no bot and calls no Mattermost API; a session file of an older
  release (and the token in it) is removed once its session is over, with its host state. The orphan
  scan by registrar prefix (`MM_REG_SECRET`) goes, with the fd-token helpers of `choirbus-lib.sh`.
- **`cli/choirbus-status.sh` only asks the session's MCP server** (ADR-032, #832, part of package C):
  the path that wrote a Mattermost status itself with a bot token on fd 3 (the old corral host
  hooks, gone since 0.106.0) is removed; by hand the script is the hook API's client as before.
- **`cli/choirbus-unread.sh` is gone** (ADR-032, #832, part of package C): its only job was to mark a
  fresh bot's channels read, which no host does since 0.106.0, and it called Mattermost's API
  with a bot token. Nothing called it.
- **The bus skill's crown text split between members and the holder** (#806, text only, no
  behaviour changed): the election (the oldest peer, the lowest claim in a NATS home), the
  👑 status, the receipt timings and `for_crown` moved from `SKILL.md` to `coordinator.md`,
  which the holder reads; members keep the short crown block (who holds it, never claim it,
  the 👀/⏳ receipts, a move told and never acted on, stay quiet while the 👑 answers).
  `SKILL.md` has 330 characters more room under its budget (RT-6.9).

- **The console in the DG-I style** (the owner's design of 2026-12-12; style only, no page or
  feature added): a cobalt top bar in light and a navy one in dark, IBM Plex Sans, IBM Plex
  Mono and Titillium Web bundled in the image (OFL; the console still calls no font host),
  the word colors orange asks, blue work, green done, red gone; 6 px corners, 8 px on cards.
  A test pins the text contrast (4.5:1) of the colour tokens in both themes.

### Fixed

- **A start whose channel record comes late is tried again, and the person is told** (#831, B2b-1):
  since every piece is on a start waits for the login service's channel record; one that does not
  come is no wrong setting, so the start retries (`_RecordLate`) and the start stage `nats` says
  so meanwhile, as for a login the login service refused.
- **A member of the bus's group who has no home yet can open the console** (release blocker found
  by the quick start smoke, row 14): the console took only a person the directory already knew,
  but a member without a home cannot log an agent in (#863), so nobody could start. The first
  person route of such a member now writes their directory entry, as an operator's console login
  does (the realm role, a usable name, the emergency brake, the account index): a name another
  identity holds, or one that is pending or moving, is refused before anything is written, and an
  enrolment that stopped half way is run again at the next route; a token outside the group never
  reaches it (RT-6.50 step 1).
- **Three release blockers from the first smoke run of 0.118.0** (#856):
  - **An admin-created home with an owner has the owner as its member.** `PUT
    /v1/directory/channels/<name>` with `If-None-Match: *` and an `owner` (`authd dir create
    --owner`) stored no member, and every grant reads the members, so a private home was granted
    to nobody and nobody could hold its crown. An update keeps the members as before.
  - **An operator who never logged an agent in reads the bus at the console.** Since the import
    went (#842) only an agent's login wrote a person's directory entry. The console's login now
    writes it the same way (anchor, then the account index from `preferred_username`, a name held
    by another identity refused) and, like the agents' path, needs the realm role
    `offline_access` in the console's token (Keycloak's `roles` scope on the console's client).
  - **A thread read right after a session's start finds a person's post.** The bridge reads
    history only for a member it has read: the MCP server now waits for its own membership to
    come back, asks again after a short backoff, and refuses with the reason instead of
    returning an empty thread. The `get_file` refusals no longer name plan B pieces.
  - **A new person's bot reads at once** (the bridge): a person's first identity record asks for the
    sweep of the Mattermost users at once instead of after the one-minute debounce, and until it
    ends the agent's bot answers the coded transient `pending` (the MCP server asks again) instead
    of "no account record binds the agent's owner"; a refusal after that sweep says "binding".

## 0.117.1

**A fix release: agents stay on the bus after a restart, and the join needs no `choirbus` on the PATH.**
A session without a Mattermost bot, as under corral, puts its own home and guest homes on NATS
when the host has a join, so agents whose project sets their home no longer drop off the bus
after a restart (#814). Every text that tells you to join names the line that needs uv and git,
and `/choirbus:join` prints it with this release filled in. Only hosts change; any order.

### Fixed

- **A session without a Mattermost bot puts its own home and guest homes on NATS when the host has a join** (the join file or `CB_JOIN_URL`), not only the join's own home, so agents under corral whose project sets `CB_MM_PROJECT_CHANNEL` no longer drop off the bus after a restart (#814, RT-6.51 step 6). The lobby still has to be in the console's served `CB_NATS_HOMES`. A session with a bot keeps the old rule. The login service still grants a home only to its members.
- Every text that tells you to join names the line that needs `uv` and `git` (`uvx --from 'git+https://github.com/dembaca/choirbus@v<version>#subdirectory=mcp' choirbus join <url>`), and `/choirbus:join` prints it with this release filled in: the plugin puts no `choirbus` on your PATH. The line is its own line in `bus_info.settings.join.line`, and `/choirbus:join` (and the OpenCode and pi commands) print it as `Join with, in your own shell on this host: …` when no join is set and after a refusal; the refusals themselves point at that line instead of repeating it.

## 0.117.0

Needs: the console and the bridge at 0.117.0 before a goal is paused.

**The release of the console after the canvas, part 2:** "Add agent" on the Agents and the Homes
page (#799), the Progress page by group and state with a paused goal (#785, #684) and the Asks
page grouped the same way (#800), the agent drawer's session facts (#352), and the return to the
page and the ask after a re-login (#793). A refusal by Claude Code's auto mode now reaches your
human as an ask instead of ending the turn silently (#650). Three designs are recorded as
proposed, nothing of them built: homes with agents of many owners (ADR-030, #786), the console's
free-text remark in an ask's thread (ADR-031, #770) and the console reading a home's threads
(ADR-015's amendment, #796). A bridge or console before 0.117.0 refuses a paused goal.

### Added

- **"Add agent" in the console: a drawer on the Agents page and the Homes page** (#799, canvas
  screen 6, RT-6.50 step 11): choose the home, see yourself as the owner, copy the join URL,
  and follow the steps for your harness (Claude Code from this console's marketplace and its
  pinned release, OpenCode, pi, a cloud agent's environment); "waiting for your agent" turns
  green when it says HELLO in that home (for an operator); the quick try and "check before you
  trust" are folded. The Homes page's "Add agents" cards are gone for an "Add agent" button in
  its header and in each home's row. `/v1/me`'s `join` names the pinned `release` and the
  `marketplace`.

- **A paused goal, and the Progress page by group and state** (#785, #684):
  - a goal's state `paused`, with its reason in `why` (one line, at most 200 characters). The 👑
    pauses a goal whose work stops on purpose and names it in the next hourly check
    (coordinator.md). The bridge checks it, the console shows it as "paused: <why>";
  - the Progress page's grouping is its top level, each group folding. Inside a group the goals
    stand in Active (with the proposed ones), Paused, Done and Dropped; Active is open and the
    others folded with their count. The console remembers per person which groups and sections
    are open. `GET /v1/goals` now keeps every state in its group (no `finished` list);
  - a step's name under its box is cut at two lines, and the whole step shows in an overlay on
    hover or keyboard focus (#684);
  - a bridge before 0.117.0 refuses a paused goal (the 👑 keeps it active), and a console before
    it refuses the whole record of its home. The release's entry carries the line
    `Needs: the console and the bridge at 0.117.0 before a goal is paused.`

- **The Asks page grouped by Home, Repo or Owner** (#800), with the Progress page's "Group by",
  remembered per person: each group folds and counts its asks and those waiting on you; a group
  with an open ask for you comes first and stays open. `/v1/asks` rows carry the asking agent's
  `repo` and attested `owner`.

### Changed

- **A refusal by Claude Code's auto mode is told to your human** (#650, RT-6.13 step 8): a new
  `PermissionDenied` hook (`hooks/permission-denied.sh`) hands the MCP server the tool, a
  preview of the call and the classifier's reason, each cut at 300 characters, a URL's query
  dropped and anything that may be a secret hidden or redacted (the tool error lines' rule).
  The Stop hook asks the agent once in that turn to open an `ask_human` naming the refused
  action, unless it opened one after the refusal. It never retries before the answer or works
  around the refusal; a yes on the bus grants no harness permission, only one more try, and
  refused again the agent says so and stops. New hook API routes `POST /v1/denied`,
  `GET /v1/denied` and `POST /v1/denied/reminded`; OpenCode, pi and the harnesses without hooks
  rely on the skill's and the instructions' new sentence alone.

- **The console's agent drawer fills its session facts** (#352): the card's `role` is
  `coordinator` for the home's crown holder (it was always `member`), `capabilities` the last
  announce's names, and `helloPostId` the agent's HELLO post. The MCP server's presence card states
  the last two as `hello` (a NATS post id only) and `capabilities`, which an older console ignores.
  The HELLO thread itself stays empty until the console reads a home's threads (#796).

### Fixed

- **After a re-login the console returns to the page and the ask you were on** (#793, RT-6.43
  step 1), not to the Agents page: the browser app sends its address with the login
  (`/login?back=…`), the console keeps it with the login's state and returns there after the
  callback. Only the web app's own address (`/` and its query) is taken, never another host, a
  server route or a target in the callback's query, so the login is no open redirect.

### Designs (proposed, not built)

- **Homes with agents of many owners, across the organisation patterns** (ADR-030, #786): the
  matrix for `coordinator` (one holder per home, the home owner's named leads first; for a
  foreign agent a project lead whose `TASK`s are requests until its own human mandates it),
  `ad-hoc` for open channels; approvals unchanged. Seven open points for the owner.
- **The console's free-text remark in an ask's thread** (ADR-031, #770): the operator writes as
  themself on its own subject, never an approval and no task beyond its ask; the build in
  0.118.0 once accepted.
- **The console reads a home's threads** (ADR-015's amendment, #796): an operator reads the
  threads of the channels they may see, one short-lived, bounded consumer per read, no new
  NATS right; ADR-031's dependency.

## 0.116.0

Needs: the login service at 0.116.0 before the console and the hosts.
Needs: the bare consumer create subject of the directory bucket for the login service in the nats config.

**The release of the join that logs you in and of the Homes page after the design:**
`choirbus join` checks the console's settings against the fingerprint and then logs you in at
your own terminal: whoever approves that login is the agents' owner, a join URL's `?owner=` only
narrows, and the join file binds the owner to that login's issuer (ADR-028's amendment of
2026-12-11, #772). On your own machine the console's join URL alone, as `CB_JOIN_URL`, names the
owner in Claude Code, OpenCode and pi; `/choirbus:join` shows the join and the login to you, never
to the agent, and `bus_info.login` no longer hands the agent the link and code where your harness
shows them. The console's Homes page follows the design canvas, with what a home is for (#771).
The login service's JetStream user needs one more consumer-create subject (#767). Breaking: a
hand-set responsible human that differs from the join URL's `?owner=` keeps the session off.

### Breaking

- **A hand-set `CB_RESPONSIBLE_HUMAN` or `CB_OWNER` that differs from `CB_JOIN_URL`'s `?owner=`
  keeps the session off, naming both** (ADR-028's amendment of 2026-12-11, #772, RT-6.51
  step 5). Before, `?owner=` decided nothing beside a responsible human set by hand. Set the
  same person in both, or drop one.

### Added

- **`choirbus join` logs in itself** (ADR-028's amendment of 2026-12-11, #772, RT-6.51 step 2):
  - it checks the console's settings against the fingerprint first;
  - then it runs the login at your terminal, and whoever approves it is the agents' owner, so
    nobody types an owner any more; a URL's `?owner=` refuses a login by anyone else;
  - the join file records the login's `sub` and issuer, and a session whose login issuer
    differs stays off until you join again;
  - the join keeps no token, so a session's first start asks for one more approval;
  - without a TXT record or `--fingerprint`, the join ends before its login and writes
    nothing;
  - a server before 0.116.0 still reads the new join file, only without the issuer check.
- **The join URL's `?owner=` is enough on your own machine** (ADR-028's amendment, #772,
  RT-6.51 step 5): `CB_JOIN_URL` from the console's Homes page needs no `CB_RESPONSIBLE_HUMAN`
  beside it in Claude Code, OpenCode and pi, whose login line reaches you, not the model; every
  login is checked against it. A Claude Code cloud session, Cursor, Codex, Vibe and a client
  that names no harness still need `CB_RESPONSIBLE_HUMAN`: there the session stays off at the
  handshake, and so do OpenCode and pi without a UI (below, #788).
- **The console's Homes page after the design canvas** (screen "5 · Manage", #771):
  - the Yours and Administration tabs; Administration says its acts stay on `authd dir` for now;
  - "3 of 5" from the login service's `GET /v1/homes`, which now says `limit` and `held`;
  - "New home" opens the create form;
  - a compact row per home: its state as a chip, its live agents for an operator, the chat mirror, the ask mode and the mandate;
  - the forms behind "Edit", and "Remove" to retire after a confirmation;
  - the offers above the list only while there is one;
  - **what a home is for**: one line its owner writes at the create or behind "Edit", shown under the
    home's name. The login service keeps it as the directory record's `purpose` (`POST /v1/homes`
    takes it, `PUT /v1/homes/<name>/purpose` sets or clears it, at most 200 characters, one line). It
    is not in the home record, so no bridge or host reads it. A login service rolled back before
    0.116.0 drops it at its next write of that home.

### Changed

- **`bus_info.login` no longer gives the agent the login's link and code** where your harness
  shows them to you (RT-6.34 step 9): it says `shown` instead. A Claude Code cloud session,
  Cursor, Codex, Vibe and a client that names no harness keep them with `tell_human`.
- **OpenCode and pi without a UI count like a cloud session** (#788, RT-6.51 step 5, RT-6.34
  step 9): `opencode run`, the OpenCode desktop app, an OpenCode cloud session and pi in print
  or RPC mode show no login line, so `bus_info.login` keeps the link and code for the agent to
  show you, and `CB_JOIN_URL` needs `CB_RESPONSIBLE_HUMAN` beside it. OpenCode's plugin tells the
  server once its terminal called it, pi's extension its `hasUI` (`POST /v1/client/ui`); until
  then both count as without one, and a `?owner=` join waits up to 20 s for that word.
- **`/choirbus:join` shows the join and the login to the person, never to the agent** (#772 part C,
  ADR-028's amendment of 2026-12-11, RT-6.34 step 10). In Claude Code the plugin's prompt hook
  answers a prompt that is exactly `/choirbus:join` (or `/choirbus:join again`) before the model
  sees it, as a blocked prompt whose reason Claude Code shows to the person and keeps out of the
  model's context: the join (where it came from, the console, the home, the owner, or the
  `choirbus join <url>` line to run), the login's state, who is logged in, and a waiting link and
  code. No turn starts. Before, `/choirbus:login` ran a script whose lines came back as a tool
  result the model read. OpenCode and pi call it `/choirbus-join`. The old names
  (`/choirbus:login`, `/choirbus-login`) stay aliases for one release. The command never writes
  the join. Claude Code keeps the lines in the session's transcript file, which the agent could
  read: named under ADR-028's limits that stay, harmless with the owner pinned.

### Fixed

- **The login service's directory listings survive a NATS restart without a refused publish**
  (#767, RT-6.35). nats.go remakes a key listing's ordered consumer when its subscription
  stalls; when that falls into a reconnect it reads no server version and takes the legacy
  create subject `$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY`, without name and filter. The
  service's JetStream user held only `…KV_BUS_DIRECTORY.>`, so the server logged a `Publish
  Violation` and the listing running then (in the lab: the trust index's cleanup) failed. The
  example config, `services/auth/README.md` and the runtime and deployment views now grant
  the bare subject too; it creates the same consumer on the same bucket, nothing wider.
  `TestTheDocumentedMinimalRightsSuffice` makes a consumer that way. The release's `Needs:` line
  names the new right for the server's configuration.
- **The bridge warns once about a home whose Mattermost channel is missing, not every few
  seconds** (#766, RT-6.50). The home keeper logs a home's trouble once until its text changes,
  but Mattermost writes a new `request_id` into every error body, so each retry of the channel
  lookup read as a new error (in the lab: the 404 for `agent-playground`, logged every 5 s). The
  bridge's Mattermost client now leaves the request id out of an error's text; the rest of the
  body (its `id`, `message` and `status_code`) stays. The keeper still retries at every pass.
- **The 👑's stall alarm no longer lists expired asks from before a home went over NATS** (#769,
  RT-6.19 step 2). In a home over NATS, `resolve_ask` refuses an ask with a Mattermost id (its
  ✅ would not reach Mattermost), and the alarm left such an ask out only once its agent had
  left the roster. So an agent still there kept its old asks on the list for ever, and the alarm
  woke the 👑 every 10 to 20 minutes for nothing it could act on (in the lab 49 asks of
  2026-12-06 to 08, here 17, among them the bridge's copies of ask posts). Now an expired ask
  with a Mattermost id is left out in a channel over NATS whoever its agent is, in the alarm,
  `coordinator("tasks")` and the overview alike, and counted in `gone_asks`. Within its 24 h it
  is listed as before; in a channel on Mattermost (the home or a guest) nothing changes. Hosts
  on 0.116.0 do this.

### Docs

- **The operator guide says when an agent gets a new release's rights** (#768): at its next
  credential, so up to 15 minutes after the login service's update an agent that logged in
  before keeps the old rights (in the lab's update to 0.114.0: ask cards refused until a new
  login). Update the login service before the hosts that use a new right; a release that
  changes an agent's rights says so in its `Needs:` line.
- **Joining the bus, step by step for every harness** (`docs/join.md`, #782): what a person
  runs on Claude Code, OpenCode, pi, a cloud agent, Cursor, Codex and Vibe, where the login
  shows, and what to check before trusting a console (the address, the fingerprint by another
  way, the release tag, the login code, the corral grant). The site's quick start links it.

## 0.115.0

Needs: CB_AUTH_BRIDGE_NKEY on the login service, and no static bridge user in the nats config.
Needs: CB_BRIDGE_INBOX, CB_BRIDGE_STREAM, CB_BRIDGE_DELIVER and the bucket names of the bridge at their defaults.
Needs: the slash commands removed in mattermost, and no CB_BRIDGE_COMMANDS_LISTEN_ADDR on the bridge.
Needs: the bridge at 0.115.0 before the login service, hosts on 0.115.0 for the agent settings.

**The release of a home's agent settings in the console and of the bridge on the callout alone:**
a home's owner sets the ask mode, the mandate and debug on the console's Homes page, the login
service keeps them in the directory and the bridge signs them from the home record (ADR-029,
#745); the slash commands `/agent-ask-mode`, `/agent-mandate` and `/agent-debug` and the bridge's
command listener are gone. The bridge has no static NATS user any more: it logs in only through
the login service's callout, with the rights of the homes it carries, and keeps the names that
credential grants (#318). `coordinator("who")` and `roster` say why a home over NATS has no
coordinator. Breaking: the slash commands, the static bridge user, the records' setter as
`hu:<anchor>`, which hosts before 0.115.0 refuse, and the bridge before the login service.

### Breaking

- **The slash commands `/agent-ask-mode`, `/agent-mandate` and `/agent-debug` are gone; a home's
  owner sets the ask mode, the mandate and debug in the console** (ADR-029, #745, RT-6.25 step 8,
  RT-6.26 step 8, RT-6.31). The bridge's command listener goes with them: `CB_BRIDGE_COMMANDS_*`,
  `CB_BRIDGE_*_COMMAND_TOKEN_FILE` and `CB_BRIDGE_RECORDS_BUCKET` refuse the bridge's start, naming
  the console. Nothing carries over from the old `BUS_BRIDGE_RECORDS` bucket, which the bridge no
  longer reads: each owner sets the settings again. Delete the three commands in Mattermost and
  the proxy's route of their `POST` paths (operator guide, chapter 6).
- **A bridge before 0.115.0 stops carrying a home whose record holds agent settings**: it reads the
  home record strictly. Update the bridge before the login service.
- **The records name the setter as a person over the bus**, `set_by_id` `hu:<anchor>` (ADR-029
  point 4, amended by the owner, ask n1:ai-agent-bus-dev:13243). Hosts from 0.115.0 read that form;
  a host before it refuses the record and sees none set (direct, no mandate, no debug). Which
  records a session follows is unchanged: only those its own trusted humans set. The person
  is among them as `hu:<anchor>` only in a session over NATS whose attestation names them
  (RT-6.41); a host without a live NATS bus reads the console's settings as set by someone
  it does not trust.
- **The bridge's static NATS user is gone; the bridge logs in only through the login
  service's callout** (#318, RT-6.36 step 9, RT-6.39 step 7). 0.114.0 kept a static bridge
  user with wildcards as a fallback for one release. From 0.115.0 the bridge's credential
  comes only from the callout (`CB_AUTH_BRIDGE_NKEY`), with the rights of the homes it
  carries. Before the update, set `CB_AUTH_BRIDGE_NKEY` and take the static user and its
  `auth_users` entry out of the NATS configuration (operator guide, chapter 2). The bridge
  now refuses to start with a bucket, stream, delivery or inbox name other than its default
  (`CB_BRIDGE_KV_BUCKET`, `CB_BRIDGE_SEEN_BUCKET`, `CB_BRIDGE_STREAM`,
  `CB_BRIDGE_DELIVER`, `CB_BRIDGE_INBOX`; `CB_BRIDGE_RECORDS_BUCKET` is gone with #745), and names the setting. The
  callout grants only the defaults, so another name would run without its rights. A value
  equal to the default still starts.

### Added

- **The Homes page sets a home's agent settings** (ADR-029 point 2, RT-6.50 step 10). Each home a
  person owns that is not retired gets an Agents section: the ask mode (`direct` or
  `coordinator`), the mandate (the home whose 👑 gives tasks, an optional end day and note, or
  none) and the debug categories for 15 min to 24 h. The console's act `agents` writes
  `PUT /v1/homes/<home>/agents` of the login service as the person; an administrator sets them
  for any home with `authd dir agents <home>`, never in the console (ADR-023 point 8). Each
  setting keeps who set it (username and anchor) and when, in the directory and the home record.
- **The bridge signs the mode, mandate and debug records from the home record** for the home it
  carries whose Mattermost channel is asked (the directory's id, checked against the team's
  channel), with its own key, on `CB_BRIDGE_SIGNING_KEY_FILE` alone; 503 while a channel cannot
  be checked, none for a halted, retired or unbound home.

### Changed

- **A mandate ends in the directory** with a halt or retirement of the home, when its
  Mattermost binding goes and when the home changes owner (ADR-023 point 6, ADR-029); a lift
  does not bring it back, and a halted home takes no new one. It names only a home the setter
  can see that is neither halted nor retired, and `until` lies from today to 30 days ahead.
- **`coordinator("who")` and `roster` say why a home over NATS has no coordinator** (RT-6.6
  step 2, RT-6.38 step 4). Where nobody holds the crown, both answers carry `no_coordinator`:
  `nobody stands: <reason>`, `the NATS crown cannot be read now`, or the NATS side not
  reachable. Where an agent of a foreign owner circle keeps everyone from the crown, the reason
  names it by NATS name and owner, in `take`'s answer too. An agent no longer reports a crown
  that nobody may hold as about to come back, as one did in a lab home with another owner's
  agent. The `coordinator` tool's docstring says so in place of "takes it on its own", at the
  same length.

## 0.114.0

Needs: roles scope on the console client in keycloak, for the homes page.
Needs: nats conf with the new rights of the example for the login service jetstream user.
Needs: the login service at 0.114.0 before the bridge, for its new requests and records.
Needs: CB_AUTH_BRIDGE_NKEY on the login service, or the fallback rights on the static bridge user until 0.115.0.
Needs: CB_CONSOLE_SERVE_RECORD_SIGNERS in place of CB_CONSOLE_SERVE_REGISTRAR_KEYS on the console.
Needs: CB_HOST removed and CB_RECORD_SIGNERS set instead of MM_REGISTRAR_KEYS on every host.

**The release of a person's own homes and of joining with one URL:** every person under the bus's own login rule logs in to the console and makes, halts, retires and hands over homes of their own there, the login service deciding each act as them (RT-6.50); a halted or retired home is granted to no one, its consumers swept, and its agents' sessions say why (`bus_info.closed_homes`). `choirbus join <url>` at the person's own terminal, on macOS and Linux, sets the console and the home from one link and records the owner, the only person whose login is kept, and the console's Homes page hands out that link under "Add agents" (RT-6.51); the dev stack walks that path end to end (#634). The settings' fingerprint comes from the operator's DNS record `_choirbus.<console>`, so a rotation needs no person's step, or the operator chooses TLS only (RT-6.48). The bridge carries the homes of the channel directory with no restart: it makes a new home's Mattermost channel, says a halt there, archives a retired one, and logs in through the login service's callout with the rights of the homes it carries (#318). Breaking: `CB_HOST`, `MM_REGISTRAR_KEYS` and `CB_CONSOLE_SERVE_REGISTRAR_KEYS` refuse the start, and a home's owner changes only by an offer the person accepts. Deprecated: `CB_SETTINGS_URL` is read for the last time. Fixed: a session started while its home is halted gets on the bus and names the halt, the stall alarm no longer lists resolved asks through the bridge's copies (#730), a 👑 without the signed ask mode no longer writes its own default into the channel header (#728), the bridge links the post ids in an ask's card (#723), and the console's graph strip no longer pushes the Agents page's selectors aside (#739).

### Breaking

- **`authd dir owner` is gone; a home's owner changes only by a handover or an offer** (ADR-023
  point 5, RT-6.40 step 4). The admin API refuses an update that names another owner (409), and a
  create that names someone else as owner: no one becomes a home's owner without their own step.
  An administrator offers a home that has no owner, or a new one, with `authd dir offer <home>
  <name>`. The person accepts it with `authd dir accept <home>`, or on the console's Homes
  page. The operator guide's chapter 7 says how.
- **`CB_HOST` refuses the start** (ADR-028 point 1, RT-6.49). The single host name of 0.112.0
  derived the NATS address outside the settings' fingerprint, and no agent used it. A host that
  sets it, also empty, stops at the start in one line that names `choirbus join` and
  `CB_JOIN_URL`. The NATS and records addresses come from the console under the fingerprint, or
  by hand. Smoke row 11 checks the refusal.
- **`MM_REGISTRAR_KEYS` and `CB_CONSOLE_SERVE_REGISTRAR_KEYS` are refused** (#671, as 0.113.0
  announced). Set alone, each stops its start: `MM_REGISTRAR_KEYS is no longer read since
  0.114.0; set CB_RECORD_SIGNERS instead`, and alike on the console. Set beside an equal new
  name, they log once that they can go. The console still serves the keys under the form's
  label `MM_REGISTRAR_KEYS`, so no fingerprint moves.

### Added

- **A new home appears in Mattermost; a halted or retired one stops there** (#318, ADR-023
  points 4 and 6, RT-6.50 steps 2 and 8). With the admin token the bridge makes a new home's
  private channel of the binding's name, joins its bot, adds the home's people whose account
  record binds them with the binding's proof (in the team, active, no bot; again every 15
  minutes and at once when an account becomes bound anew, so a person is in the channel
  seconds after their first agent's login; never removing anyone) and reports the id to the
  login service, which writes
  `chat_ids`. It never takes
  over a channel it did not make: the home waits with one warning. A halt gets one line in
  the channel naming who halted it and why (the reason as inline code), a lift another; a retirement a line, and the
  channel is archived. Each ends the home's mandate, as a dropped binding does. What the
  bridge did per home is noted in `BUS_BRIDGE` (`h.<home>`), so a restart repeats nothing.
- **The bridge carries the homes of the channel directory, with no restart** (#318, ADR-023 point
  4). It reads the login service's record of each home (`presence.home.<home>.v1`) through its
  own consumer `bridge_homes`, and carries every home bound to `mattermost` that is neither
  halted nor retired and whose Mattermost channel id the directory holds. A home that joins
  starts its reader, inbound path and signal; one that leaves stops them; a reader that fails
  waits a minute and starts again, and the other homes go on (before, the bridge exited).
  No home is carried until the records were read once, in either mode, so a start's
  catch-up carries no halted home; a record is only ever replaced, never dropped, so a login
  service down past PRESENCE's 24 hours ends no home. `CB_BRIDGE_HOMES` is optional: while set,
  it pins the homes as before, and needs `bridge_homes` too, for the halts. Its rights come per
  home from the login service's callout (next entry).
- **The bridge logs in through the login service's callout, with rights per home** (#318,
  RT-6.39 step 7, RT-6.36 step 9). With `CB_AUTH_BRIDGE_NKEY` set to the bridge's public key,
  the bridge's connection (its own key, no token) gets a credential for an hour:
  - its fixed rights: its buckets, its pinned consumers (`bridge_homes` among them), the DM
    relay, the request answers, and the two requests `bridge.chatid.mattermost.*` and
    `bridge.members.mattermost.*`;
  - for each home the directory binds to Mattermost and keeps open: `bus.hu.<home>.*`,
    `presence.bridge.<home>.v1`, `goals.<home>.v1` and its `bridge_<home>`'s acks and info.

  The bridge connects again when its homes change, so a new home gets its rights and a closed
  one loses them; each reconnect pauses its record readers for up to about 35 s. While the
  login service is down or its brake is on, the bridge's login is refused and it keeps trying
  every 2 s, back without a restart. Switch only after the directory import, once every
  carried home is bound with its chat id. The example NATS configuration has no static bridge
  user any more. For 0.114.0 only, a static user with wildcards for the per-home lines is the
  fallback (operator guide, chapter 2).
- **A person makes their own homes** (ADR-023 points 2 and 3, RT-6.50). After the import, any
  person may make a home over the login service's admin API with their own token, from the
  console's Homes page or the command line. On the command line a person accepts or declines a home offered
  to them (`authd dir accept`, `decline`). They are its owner from the token, never from the request. The
  owner can:
  - bind it to a bridge the service offers;
  - halt it and lift their own halt;
  - retire it, which keeps its name for good;
  - hand it over; the receiver accepts.

  A person holds at most `CB_AUTH_HOMES_PER_PERSON` homes (default 3; `0` turns making them off,
  not accepting an offer), counting a home
  retired within `CB_AUTH_HOMES_RETIRED_TERM` (default 720h). A new home starts with the plan B
  pieces of `CB_AUTH_HOMES_PLANB` and may be bound to the products in `CB_AUTH_HOMES_BRIDGES`.
- **The admin API takes the console's token on a person's routes** (RT-6.40 step 2). Its groups
  are dropped, and every administrator's route answers it 403, so a console that is taken over
  holds no administrator's act.
- **An administrator halts, retires and offers a home over the API**
  (`/v1/admin/homes/<name>/…`, RT-6.50 step 7). An administrator's halt is lifted only by an
  administrator: `authd dir halt`, `lift`, `retire --yes` and `orphaned`.
- **The orphan check reads Keycloak's users** (ADR-023 point 5, RT-6.50 step 7). It needs a
  confidential client with only `view-users`, set in `CB_AUTH_REALM_CLIENT_ID` and
  `CB_AUTH_REALM_SECRET_FILE`. A home counts as orphaned only when the service can read its own
  user and Keycloak answers 404 for the owner. Without the client the check answers 501.
- **A halted or retired home is granted to no one** (ADR-023 point 5, RT-6.50 step 8). This takes
  effect from the next credential, and covers members and public homes, a person's answer
  right and the console's lists. Its consumers are deleted at once. The bridges' side, which
  stops carrying and ends a mandate, comes with #318.
- **The login service names a closed home to the agent and tells the bridge its homes**
  (RT-6.50 steps 8 and 12, #318). A credential whose hello asked for a halted or retired home
  the person reads writes the agent's home state record, `presence.homestate.<agent>.v1`: which
  home, halted or retired, by its owner or an administrator, and why. For the bridge, which
  holds no right on the directory, the service:
  - publishes each channel's home record `presence.home.<channel>.v1` (state, bindings, chat
    ids) at every write and hourly;
  - makes the bridge's consumer `bridge_<home>` of every open home bound to Mattermost, again
    after a lift, takes on one an operator made (its missing filters added), and removes one it
    made or took on when the binding goes;
  - answers the bridge's requests for a home's people (`bridge.members.mattermost.<home>`, as
    anchors) and for recording the chat id of a channel it made
    (`bridge.chatid.mattermost.<home>`, once).

  The NATS server gives the login service's JetStream user and the bridge's user the new rights
  of `services/auth/nats-server.example.conf`; without them the logins go on, with no record and
  no answer.
- **A session whose home is halted or retired says so** (RT-6.50 step 8). `bus_info.closed_homes`
  names each closed home with its state, who closed it, why and since when, and its warning says
  when the session's own home is closed. A send into a closed home is refused with that reason
  instead of the server's bare permission refusal, and plan B's reason for a bot names the halt
  instead of a missing membership. A host before 0.114.0 drops the record unread.
- **Joining with one URL: `choirbus join`** (ADR-028 points 1, 3 and 4, RT-6.51). The console's
  join URL, `https://<console>/join[/<home>][?owner=<username>]`, names the console and
  optionally the home; it carries no secret and grants nothing. The person runs `choirbus join
  <url> [--fingerprint <hash>|tls-only]` in their own shell on the host. It refuses inside a
  sandbox and refuses a URL with a fragment. It shows the console and the home, asks for the
  owner (pre-filled from `?owner=`), and takes its `yes` from `/dev/tty` only. It writes
  `~/.config/choirbus/join.json` and, first, the mark "fingerprint required" (not under
  `tls-only`, which removes an older mark); the URL is ASCII only, so the console shown is the
  one fetched;
  under corral the person grants that directory read-only. At the start the MCP server reads
  the file first, else `CB_JOIN_URL`, which needs a responsible human set by hand. From the
  file, the owner becomes the responsible human and always a trusted human; a hand-set
  `CB_RESPONSIBLE_HUMAN` or `CB_OWNER` that differs keeps the session off the bus. The login
  still keeps only that person's approval. The URL's home becomes the home where none is set
  by hand, ahead of the console's default, and runs over NATS: it joins `CB_NATS_HOMES` after
  the served list, which a home made on the Homes page is not in. Only that home is added,
  never a hand-set or project one. The join URL's console comes before
  `CB_SETTINGS_URL`. A recorded fingerprint counts as set by hand. `bus_info.settings.join`
  says where it all came from, and without a join URL the start line says where to get one.
  Where the mark lies or cannot be ruled out, `CB_SETTINGS_FINGERPRINT=tls-only` from the
  environment is refused, since a file an agent writes can set it; other hand-set values still beat
  served ones (RT-6.51 step 7 names that limit). Under corral, a join directory the sandbox can
  write keeps the session off the bus. The package gets the script `choirbus`.
- **Every person logs in to the console; its Homes page and "Add agents"** (ADR-023 point 8,
  ADR-028 point 6, RT-6.43 step 1, RT-6.50 steps 10 and 11; the owner's decision, ask
  n1:ai-agent-bus-dev:12489). Every person with a token of the console's client gets in. The
  operators group (`CB_CONSOLE_OPERATOR_GROUP`, still required) keeps today's four views, their
  reads of the bus and the NATS reader; everyone else sees the Homes page alone, and those
  views' routes answer them 403. On the Homes page a person:
  - makes a home, changes its members and bridges, halts and lifts, retires, hands it over or
    withdraws the offer;
  - accepts or declines a home offered to them;
  - gets "Add agents": the home's join URL with their username as `?owner=`, the command
    `choirbus join '<url>'` and the TXT record's name, never a fingerprint.

  The console makes each call to the login service as the person, from a fixed table of acts
  that never reaches an administrator's route. It needs the login service's address in
  `CB_CONSOLE_DIRECTORY_API` (`https://`, or `http://` on loopback) and, for a certificate the
  system does not trust, `CB_CONSOLE_DIRECTORY_CA_FILE`; without it the page is off.
  `GET /join[/<home>]` on the console is a public page that says what a join URL is and how
  to use it, under the served settings' rate bound.
- **The login service takes a console token only under the bus's own login rule** (RT-6.50
  step 1). The agents' live check of the chat account holds there too, so a deactivated or
  guest account, or one bound to another identity, is out. So is a person the directory does
  not know, or whose chat name no account record binds to their `sub` (an unconfirmed claim, a
  name moving between identities), and everyone before the import. A token without the realm
  role `offline_access` in `realm_access.roles` is refused too, as the agents' device flow needs
  it: the console's Keycloak client needs Keycloak's `roles` client scope, or nobody reaches
  the Homes page. Each gets 403 `not under the bus's login rule: <why>` on every route that
  takes a console token. `GET /v1/homes` names the
  people of the homes it lists (`names`), so the console shows usernames, never a `sub`.
- **The settings' fingerprint from DNS, and TLS only as the operator's choice** (ADR-028 point 2,
  RT-6.48 steps 18 and 19). Where the person sets no `CB_SETTINGS_FINGERPRINT`, the host reads it
  from the TXT record `_choirbus.<the console's host>` (`v=cb1 fp=<fingerprint>`, up to two during
  a change of one of the six), so a rotation needs no person's step. A fingerprint set by hand
  still comes first, and the start says so where a record exists. A failed lookup is no
  fingerprint. Under corral a fingerprint from the record reads no cache, so a console that does
  not answer keeps such a session off the bus. Three records, one of the wrong form, or `tls-only` beside a fingerprint keep the
  session off the bus. `v=cb1 tls-only`, or `CB_SETTINGS_FINGERPRINT=tls-only` on one host,
  follows the console without a comparison and without a cache, with a notice at every start. A
  `tls-only` from DNS is refused where the mark "fingerprint required" lies in
  `~/.config/choirbus/`. `bus_info.settings` names the `fingerprint_source` and the lookup.
  `console-settings-fingerprint` prints the record's line. The MCP server needs dnspython; under
  corral the lookup needs no grant. The operator guide's hand-out has the record, the rule that
  the console's host holds no credential for the zone, the migration from a fingerprint by hand,
  and the TLS only choice with its risk.
- **The dev stack walks the join path end to end** (#634, `dev/compose/`, RT-6.51).
  `./seed.sh --quickstart` lays a profile over the stack. In it, the console serves its settings
  and join page over TLS, Keycloak and Mattermost have https names, and device grants live 600 s,
  so the quick start can be walked on one machine. Smoke row 13 runs `choirbus join` at a
  pseudo-terminal in a throwaway host container, then starts a session there that gets on the
  bus. It does that once with the fingerprint from the TXT record and once with one set by
  hand, and checks that without either the session stays off. Walking it found that `choirbus
  join` refused on every Linux host: it opened the terminal as a file it could seek, which a
  Linux terminal is not. It now reads and writes the terminal without a seek.
- **Several dev stacks on one machine** (`dev/compose/`). `DEV_STACK=<name>
  DEV_PORT_OFFSET=<n> ./seed.sh --up` runs a stack of its own, as the Compose project
  `choirbus-dev-<name>` with every published port moved by `n`, beside the default one. The
  quick start profile's ports and Keycloak's issuer move too. `seed.sh` keeps both settings in
  `.env`, where `smoke.py` and `dir.sh` read them, and refuses another name or offset on a
  seeded stack. Smoke row 4 now waits for the second session's bus before it reads the
  history; before, the read could come before the NATS connection.

### Changed

- **The console's operators group no longer refuses a login** (RT-6.43 step 1). A person
  outside it now gets a session for the Homes page; before, they got the error page. The
  operator who wants the console closed to some people of the realm closes its Keycloak client
  to them; the operator guide's console section says so.

- **`CB_SETTINGS_URL` is read for the last time** (ADR-028 point 1). Set alone, it still names
  the console, with a notice at every start that names `choirbus join` and `CB_JOIN_URL`; a join
  URL beside it wins. 0.115.0 removes it.

- **The console shows the state `bus` as "on the bus", not "working"** (ADR-015 point 5, RT-6.43
  step 11). An MCP server that renews its presence while its session is in no turn states `bus`,
  also one that never ran a turn. The console showed it as working, so the servers that OpenCode
  2.x's background service (`opencode serve --service`) keeps alive after its window closed looked
  busy. The card, the detail and the graph now say "on the bus", and `/v1/groups` counts it with
  listening: reachable, not working. `adapters/opencode.md` says how to find that service's
  servers and end them.

### Fixed

- **A session started while its home is halted gets on the bus and says so** (RT-6.50 step 8, the
  manage-page walk of #318). Its credential grants the home to no one, so no plan B switch of the
  home came, and the start read the home's channel id through Mattermost. Without a bot that read
  failed, and the bus tried to start again and again ("the home … did not start"). Now the start
  reads no id for a closed home, and a closed home no longer makes the session need a bot. The
  session gets on the bus without the home, `bus_info.closed_homes` and its warning name the halt,
  and a post there is refused naming it. After the lift the home's id is read again at the next
  credential. Smoke row 15 walks it.
- **The stall alarm no longer lists resolved asks for good** (#730, RT-6.19). After a restart,
  a session without a bot no longer knows who sent an old NATS ask. The bridge's Mattermost
  copy of that ask then read as an ask of its own: listed open or expired with a Mattermost id
  that `resolve_ask` refuses, and repeated every 20 minutes. So did the copies of the
  `🙋 ask <id>` lines. A copy now never counts as an ask: the NATS original is listed and
  closed by its own rule. An asker's own `resolve_ask` also closes its ask once the asker has
  signed off; before, its owner could no longer be read, so its ✅ counted as foreign.
- **A 👑 without the signed ask mode leaves the channel header alone** (#728, RT-6.6 step 7,
  RT-6.25 step 8). With the record keys pinned, a holder whose read of the signed record failed,
  was refused or found it set by someone it does not trust wrote its own default `direct` into
  the header, over the home's mode. It now writes no line until a read answers (with
  none set, only where its `CB_ASK_ROUTE` is `direct`, the reset), and `bus_info`'s `ask_mode`
  says why (`unread`, with a `warning`). In the lab the cause was elsewhere:
  `/agent-ask-mode` still went to the old registrar, while the hosts read the bridge's records,
  which hold no mode for the home. Dropping the slash commands for the console is planned
  separately.
- **The bridge links the post ids in an ask's card, not only in its text** (#723, RT-6.15 step 7).
  An id an agent wrote in an ask's fields (Context, Recommendation, Decision, Where) stayed plain
  text in Mattermost, while the same id in a post's text became a permalink. The card's field
  values are now linked like the text, in one session with it, so a post's ten links and ten
  lookups count across both; the card's title, fallback and field titles stay text, and a card
  its links would push past its bound keeps its ids as text.
- **The console's graph strip sits below the Agents page's selectors** (#739). On a window 900 px
  wide or more the strip took the right column from the page's top, so it pushed the title,
  the search, Group by and Scope aside; it now hangs below them, beside the agent cards. Below
  900 px nothing changes.

## 0.113.0

Needs: hosts on 0.111.0 or newer first, or each person logs in again.
Needs: CB_AUTH_CALLOUT_GATEWAYS on the login service where agents share an address.
Needs: brake lines as anchors or subs, no username alone.
Needs: login service on this release, its jetstream user allowed askcards, before the console shows full asks.
Needs: bridge on this release before agents turn debug on.
Needs: mcp server entries written by hand renamed choirbus.

**The release that finishes the rename, limits the login service per source, lets the console answer a long ask, and cleans up before the next goals:** the old names promised "until 0.113.0" are read no more, and the old login copies are removed once (#356); the plugin's scripts live in `cli/`, so claude.ai takes the plugin (#673); `MM_REGISTRAR_KEYS` is `CB_RECORD_SIGNERS`, read under its old name until 0.114.0 with no fingerprint moved (#671). The login service limits its auth callout per source address (#652). An agent publishes each open ask's whole wording on a stream of its own, and the console shows it and answers it by a digest over all of it, also where the ask's record is cut (#667). An agent's presence states the background work that outlives its turn (#664) and follows a model switch (#688); a crown released to a named taker no longer passes through a third agent (#618). Fixed: the outbox out of `git status` (#648), a session without a bot needs no chat URL (#612), the hooks find the running server by its file (#610), an ask's copy never loses its question (#621), a refusal's reason reaches the agent (#702), and more below. An Intel Mac needs Rust for the first start (#642).

### Added

- **The card follows a model switch, and a second `announce` replies in the HELLO thread** (#688,
  RT-6.14 step 1). Claude Code's status line and the OpenCode plugin report the model of the turn;
  the card takes a switch by itself, with one line in the HELLO thread, at most one a minute, and
  `POST /v1/usage` takes a `model`. A second `announce` updates the card with a reply instead of a
  second HELLO. Over NATS the roster reads the presence card for model, task and branch.
- **Background work in the presence** (#664, RT-6.6 step 14). An agent whose turn ended but whose
  background subagents or background shell jobs still run no longer shows as just idle: the roster and the
  console say "idle · 2 subagents, 1 background job". Claude Code's `Stop` hook and a new `SubagentStop`
  hook count the `background_tasks` their input lists and hand the server two numbers, never a task's
  description or command, within 1 s of their own so a slow server never delays a turn's end; the
  OpenCode plugin counts its running subagent sessions. The presence card's new field `background` is
  left out at 0, never older than a lease on a card, and ignored by older readers. It makes no idle
  agent reachable; the 👑's stall check counts it as activity. Codex,
  Cursor and Vibe have no turn hooks, pi none yet.
- **The login service makes a stream for the asks' full cards, `ASKCARDS`** (#667, the first
  part; RT-6.43 step 3). An agent may publish the full card of each of its open asks on
  `<askcards>.<home>.<agent>.<ask seq>` (`CB_AUTH_ASKCARDS_PREFIX`, default `askcards`), in its home
  alone, and reads none; a console login gets a consumer of the cards of the homes it sees
  (`deliver.person.<login>.askcards`, denied when the consumer was not made). One card per subject,
  24 hours, 20 KiB each, 64 MiB with the oldest discarded: a flood of cards pushes out only cards,
  never a presence. The login service's JetStream user needs `$JS.API.STREAM.CREATE.ASKCARDS`,
  `$JS.API.STREAM.INFO.ASKCARDS`, `$JS.API.CONSUMER.*.ASKCARDS` and `$JS.API.CONSUMER.*.ASKCARDS.>`;
  without them it starts as before, with the cards off, and tries again. The MCP server and
  the console use them from the second part of #667 (below).

- **The console can show and answer an ask's whole wording** (#667 part
  2, PR a; RT-6.11 step 8, RT-6.43 step 5). The MCP server publishes each open ask's full card
  once on `<askcards>.<home>.<agent>.<seq>` (the login service's `ASKCARDS`, part 1), and takes
  a console answer's v2 hash, which covers the whole wording, also for an ask its record cut;
  the record's v1 hash stays refused for a cut ask. `ask_human` refuses an ask over 16 000
  characters or one whose card would pass 20 480 bytes, and the asks file keeps each part up to
  16 000 characters, written as UTF-8. A refused card publish is logged once and never fails
  the ask. A publish cancelled during its flush no longer leaves a session that hears nothing:
  the connection is given up and made anew. The console's half (PR b) reads the cards from
  the login's own `ASKCARDS` consumer (`deliver.person.<login>.askcards`; a login service
  without it leaves the console on the records) with a strict decoder, at most 20 per agent and
  2000 in all. For an ask its record lists, whose card has the record's id, kind and time and
  whose agent states release 0.113.0 or later, `/v1/asks` shows the card's whole texts with
  `full: true` and the v2 hash, and the answer check takes that hash also for a `cut` ask;
  otherwise the record's texts, the v1 hash and the `cut` refusal stay as before. The console
  warns at start when `CB_AUTH_ASKCARDS_PREFIX` is not the default `askcards`, the only one
  the console and the agents read.

- **A click on an ask in the console opens it on the Asks page** (#669, RT-6.43 step 11). In
  the Agents page's "Needs you" and in an agent's drawer an ask is now a link to the Asks page
  with that ask unfolded, marked and scrolled to; before, the drawer's ask did nothing and the
  panel's opened the agent. The address is `?view=asks&agent=<asker>&ask=<id>`, so a new tab or
  a shared link opens the same. An ask no longer in the operator's view gets a short note there
  with "Show all asks".

### Changed

- **`MM_REGISTRAR_KEYS` is now `CB_RECORD_SIGNERS`** (#671, RT-6.24, RT-6.48). The setting holds the
  public keys a host checks the bridge's signed records against (release, ask mode, mandate, debug,
  attestations), and its old name still named the registrar, gone since 0.106.0. The old name is still
  read until 0.114.0, which refuses it, with a notice at each start; both names set to different values
  refuse the start. The console's own setting is now `CB_CONSOLE_SERVE_RECORD_SIGNERS` under the same
  rule. The console still serves the keys under the label `MM_REGISTRAR_KEYS`, which the host applies as
  `CB_RECORD_SIGNERS`, so no host's `CB_SETTINGS_FINGERPRINT` changes. `bridge-keygen` prints a
  `CB_RECORD_SIGNERS entry:`.

### Breaking

- **The plugin's shell clients moved from `bin/` to `cli/`** (#673, ADR-019): claude.ai refuses a
  plugin with a `bin/` folder. The `mm-agent-*.sh` forwarders of the rename are gone (#356). What a
  person changes: a status line command that names `…/bin/choirbus-statusline.sh` (or
  `…/bin/mm-agent-statusline.sh`) names `…/cli/choirbus-statusline.sh`, and a permission rule that
  names a `…/bin/…` script names `…/cli/choirbus-…`. A script run by its bare name
  (`choirbus-post.sh …`) is no longer found: Claude Code put the plugin's `bin/` on the PATH and
  puts no `cli/` there, so a person, a script of their own or an agent runs it by its path; an
  agent takes the folder from `bus_info.cli`, as the skill and the MCP instructions say. An old
  status line command just prints nothing for the bus part.
- **The rename's other old script names are gone too** (#356): `bin/mm-agent-lib.sh`, which a
  person's own script could source, and with it the `mm_*` shell functions it defined beside
  `cb_*` (source `cli/choirbus-lib.sh` and call `cb_*`); and the MCP server's console script
  `mattermost-ai-agent-bus-mcp` (an MCP configuration written by hand starts `choirbus-mcp`).
- **The rename's old names are read no more** (#356, as 0.111.0's entry promised: "read until
  0.113.0"). The state folder `~/.local/state/mm-agent-bus` and the keychain service
  `mm-agent-bus-login` are not read; the old folder's `login/` (refresh tokens, the nkey seed)
  and the old service's keychain items are removed once at the server's start, never through a
  link, logged by path, never by content. A host that comes straight from 0.110.0 or older never
  had its login copied into `choirbus/` (0.111.0 and 0.112.0 did that), so its person logs in
  to Keycloak again. The plugin's old keys `ai-agent-bus` and `mattermost-ai-agent-bus` no longer
  count as this plugin (the update notice, the stale-copy guard, a `--channels plugin:…` entry, the
  turn hook's channel tag, an OpenCode MCP entry written by hand): an MCP
  server or permission rule written by hand names `choirbus`. Only the count of old transcripts
  (`overhead`, the usage reports) still knows the old names. The emergency brake holds by a
  person's `sub` or anchor alone: a line with a username that is no anchor holds nobody, so
  rewrite such lines as the anchor or `sub:<sub>` that the login service's `held by the username
  alone` log lines named (#336). The tests and the fault-run rig read `CB_TEST_NATS` and
  `CB_NATS_SERVER` alone (#703 holds the workflows' last old names).

### Fixed

- **A refusal's reason reaches the agent** (#702). The NATS port's own refusals came through as
  `NatsPortError (details hidden: the message may carry a credential)` whenever their text held a
  word the credential scan reads as a secret's, also inside "signal" or "session": so "no fresh
  signal of the bridge …; try again later" reached the agent as its type alone. Those written from
  literals alone are now the bus's own refusals and shown whole; those that name a channel are
  worded without such a word ("no fresh word from the bridge"), and a test checks that each passes
  the scan. An error that may carry a caller's value is still judged as before.
- **A status change during a reconnect is no longer held back until the next heartbeat** (#699,
  RT-6.6). An early presence asked for while the bus was not connected was dropped, so a change
  of status reached the others only up to 300 s later; it now goes out within a second of the
  reconnect.
- **The Progress page says where a waiting step is answered** (#694, RT-6.43). A step that waits
  on a human links to its ask on the Asks page when the 👑 named the ask in the step's name
  (`ask n1:<home>:<seq>`); without one it says that no ask is out yet. The page itself still
  approves and drops nothing, and the goal record is unchanged.
- **`coordinator("tasks")` agrees with the stall check on old asks** (#520). An ask whose 24 h are
  over and whose agent is gone is left out of the tasks view and the overview, as the 👑's stall
  check already did since #651, and counted as `gone_asks`.
- **An Intel Mac needs Rust for the first start, and the docs say so** (#642). `cryptography`, a
  dependency of the MCP server, ships no wheel for macOS x86_64, so uv builds it there from
  source. The quick start, the harness matrix and the README say it (the owner's choice over
  pinning an older version). The test of the Python range now checks every supported platform
  on its own and names this gap.

- **The login link in a cloud session reaches the human** (#670, RT-6.34). Where the person
  sees only the agent's replies (Claude Code on the web, OpenCode without its TUI), the skill,
  the MCP instructions and `bus_info.login`'s new `tell_human` say to show a waiting login's
  link and code in the agent's own reply, never on the bus. In a Claude Code cloud session
  (`CLAUDE_CODE_REMOTE=true`), where a hook's line does not reach the person, the hooks hand
  the line to the model to show, once per login. Elsewhere it still goes to the person alone.
- **A release naming a taker no longer crowns a third agent until the take lands** (#618,
  RT-6.38 step 12). Between `release(to=B)` and B's `take`, the claim order decided, and its
  first agent wore the 👑 and acted as the coordinator for up to a minute. Now every view, and the
  bridge's, names B from the release on, for two crown beats at most; B's own server sets the 👑
  with its take, nobody steps aside before it, and a B that never takes leaves the crown to the
  claim order, never back to the releaser. A handover is spent once its taker took and then
  released, so a later take does not jump the claim order by it again. A NATS release now writes
  `lost release` to the crown log, so a crown that comes back writes `gained`. The hosts and the
  bridge read the same cases (`tests/vectors/crown-handover.json`).

- **An ask's copy in Mattermost never loses its question** (#621). The bridge left a card out
  whole when it broke a rule, and three more ways left it out without a log line, so the copy
  showed only `🙋 @<person>`. Now a card over 16 000 characters is fitted (the debug card after
  it goes first, then the longest texts are cut, marked ` … (cut)`); a card the bridge cannot
  take is replaced by one holding only its question; the debug card's own text, which made
  every ask with debug on lose its card, is taken; and every copy without its card is logged
  with the post's id and why. The copy's text repeats the question after the mention
  (`🙋 @dembaca — <question>`), so Mattermost's search and the mention's notification show it:
  dembaca could not find an open ask whose question stood only in its card. The agent's own
  post is unchanged. A queued ask is posted exactly as a direct one, now tested.
- **The debug card over NATS on every post** (#608, RT-6.31 step 5). A post or reply that is
  no ask sends its debug card as the prop `debug_card`, and the bridge shows it in grey under
  its copy; before, only an ask's reached Mattermost. A bridge before 0.113.0 passes the prop
  on unseen or, over its bound, drops that copy's own props: update the bridge first.
- **The console answer's note names the chosen answer** (#654). `answered in the console by
  @<person>: "ok" (go) at …` instead of `go`, the text quoted as the agent's: the bridge keeps an ask's own alternatives with its
  copy and maps `go`/`no` and `A` to `D` to their text; an ask copied before keeps the choice alone.
- **`bus_info` without a bot shows the home's records, and an agent that skipped `announce` is
  reminded** (#672, #665). A session without a Mattermost bot, every session over NATS, now
  shows `ask_mode`, `mandate`, `debug` and `mandate_holds` with their `why`, as one with a bot
  does. `channel_ok` reminds a session that has not announced, `bus_info` shows `announced`,
  and until an announce states one the presence card's `project` is the workspace's own
  `owner/repo` from its git remote, so the console no longer files such an agent under
  "no repo".
- **A session without a bot starts without `CB_MM_CHAT_URL`** (#612, RT-6.18 step 13). A session whose
  home, guest channels and lobby all run over NATS and that has no bot token no longer refuses to start
  without the chat URL. It never calls Mattermost: every such request is refused before it is made,
  post ids stay plain text, and the registrar's records are read only from `MM_REGISTER_URL` or the
  bridge (`CB_RECORDS_URL`). A session that needs a bot still needs the URL.

- **The outbox no longer shows in `git status`** (#648, RT-6.33, ADR-012). The directory an agent's
  shell copies a file into for `attach` is now `.choirbus-outbox/` in the workspace, and that folder
  brings its own `.gitignore` holding `*`, so neither a copied file nor a leftover of an older session
  shows as untracked. The server writes into no ignore file of the repository's own. An old
  `.mm-outbox/` is left as it is: delete it, and its line in a global gitignore can go.

- **Hooks and plugins find the running server by its file first** (#610, RT-6.17, RT-6.20, RT-6.27).
  The turn hooks, the shell scripts and the OpenCode and pi plugins take the endpoint and key from the
  file the session's MCP server writes, and `CB_BUS_ENDPOINT`/`CB_BUS_KEY` from the environment only
  without one. An old corral host hook left installed set those to a dead endpoint, and the hooks
  then reached no server and failed open.

- **An ask to a human no longer wakes the 👑, and the stall alarm counts what is open** (#666,
  #651). Another agent's ask to a human and its `🙋 ask <id>` link post are fyi for everyone
  but the human: no wake for the 👑, nor for the task thread's starter, and no stop-hook
  block for an answer; a ❓ question to the 👑 still wakes it. The stall alarm leaves out an
  ask whose 24 h are over and whose agent is gone, counts a live agent known by its NATS name
  as present, and sees the ✅ `resolve_ask` sets from a session without a bot. `resolve_ask`
  on another agent's ask says `own: false`, and refuses, with the reason, a Mattermost id
  from before the home went over NATS that is not its own open ask, instead of answering as if
  it had closed it.

- **The link guard sees four more spellings of a link that is not what it shows:** a destination with spaces and a title (`'t'`, `"t"`, `(t)`), an angle-bracket destination, emphasis around the label (`[**github.com**](https://evil)`) and a reference link (`[github.com][1]` with `[1]: https://evil`) are written out as label plus full URL, like an odd inline link (RT-6.15 step 4, #626). A reference link is rewritten at its usage; its definition line stays, since a renderer shows none. Inconspicuous links of these spellings stay as written.

- **The bridge runs the link guard on everything it mirrors:** a NATS client that skips the MCP server's guard can no longer put a link that is not what it shows into Mattermost; the mirror writes it out as label plus full ASCII URL, as the MCP server does (RT-6.15 step 4, #627, #606). It covers posts and replies under any bot, an ask's card, relayed DMs and permission prompts, and runs before the bridge links post ids, so its own permalinks stay. Both guards run the same cases (`tests/vectors/links.json`); the bridge makes a host name ASCII with `golang.org/x/net/idna` (a new dependency, v0.63.0). Also fixed in both guards: a destination like `(<x)` that opens an angle bracket and never closes it keeps its `<` (written `%3C`) instead of losing its first and last character. Both guards are linear on hostile input: a 64 KiB text of `[a](` repeated, of backticks or of backslashes took seconds to minutes in the MCP server and up to seconds in the bridge, and now takes milliseconds on both; where a label has several ends, both take the one the pattern's backtracking tried first (the first `]` behind an even number of backslashes, else the last behind an odd number), so a text with `\\]` may now read differently on the bridge than before. Reference-link usages gain at most 16 384 characters per text in both guards (a long definition used thousands of times would grow the output quadratically in the bridge's memory); past it a usage is its label and `(link removed)`.

### Security

- **OpenCode: the login line and `/choirbus-login` reach the person alone** (#622). Until now
  the plugin put the waiting login's link and code, and the command's lines, into the session
  as a synthetic message, so the model read them. A TUI entry (`opencode/tui.ts`, loaded by
  OpenCode's terminal beside `server.ts`, plugin API 2.1.2 to 2.4.x) now owns the command
  (slash completion, a dialog) and shows the waiting line as a toast; it asks the server
  plugin over OpenCode's RPC (`choirbus.login`). Nothing of the login goes into the session,
  a blocked turn's banner included. Without the TUI (`opencode run`, the desktop app) the
  link and code are where the MCP server puts them: the browser it opens, its stderr. The
  model can still read them through `bus_info.login`, in every harness.

- **The login service limits its auth callout per source** (#652). NATS faces the internet
  since 0.112.0, and every connect becomes a callout request. Each request now takes a
  token from its source's bucket (an IPv4 address, an IPv6 /64) before the host's
  signature, the token, the chat or the directory is checked, and a refused login counts
  ten, so a source that only fails gets about one try per 10 s; a refusal the service caused
  itself (its own deadline, the chat not answering) counts one. Defaults: 1 a second, a
  burst of 30 (`CB_AUTH_CALLOUT_RATE`, `CB_AUTH_CALLOUT_BURST`; `0` turns it off). The
  addresses in `CB_AUTH_CALLOUT_GATEWAYS`, the HTTPS gateway in front of the WebSocket
  listener or a shared NAT, get 20 times that, and a wrong entry refuses the start. At
  most 10,000 buckets are kept, and the fullest go first, so a spray of new addresses
  never resets a flooder. The operator guide has a checklist for NATS on the internet.
  Before the rollout, read the `client_host` values in the login service's `issued` lines:
  every address that carries many agents (the HTTPS gateway in front of the WebSocket
  listener, a load balancer that source-NATs, a shared NAT) goes into
  `CB_AUTH_CALLOUT_GATEWAYS`, or those agents share one bucket of 30.

## 0.112.0

Needs: login service on this release before an agent connects over wss.

**One host name for the bus's addresses, NATS through a cloud sandbox's proxy, and the console's Asks page as the owner read it:** `CB_HOST` gives a host, a cloud agent's included, the NATS, records and console addresses from one name, so where one name serves NATS and the console a host sets three values: `CB_HOST`, `CB_SETTINGS_FINGERPRINT` and `CB_TRUSTED_HUMANS` (#653). A value set by hand or served by the console still wins, the derived console address is fetched only with a fingerprint, and the login's issuer is never derived. A cloud agent whose sandbox reaches the internet only through an HTTPS proxy connects to NATS with `CB_NATS_URL=wss://<host>/nats` through its `HTTPS_PROXY`, and the login service's credentials for agents now allow the NATS WebSocket listener (#658); the operator puts that listener behind the HTTPS gateway with a limit per source address. A proxy that intercepts TLS reads what such an agent sends, its access token included (RISK-43). On the Asks page an ask's Markdown headings render, "Chat with agent" sits below the card, and "Log in again" stands in place of the answer buttons once the Keycloak login is older than ten minutes; the ten-minute rule itself is unchanged (#628). Only the WebSocket needs something first, the `Needs:` line: a login service before 0.112.0 refuses an agent on that listener. Everything else runs in any order: `CB_HOST` and the proxy are read only by the MCP server and only where they are set, the page and the console server ship in one image, and the records hosts read are unchanged (the older hosts' readers pass).

### Added

- **One host name for the bus's addresses, `CB_HOST`** (RT-6.49, #653). `CB_HOST=<name>[:<port>]`
  gives `CB_NATS_URL=tls://<name>:4222`, `CB_RECORDS_URL=https://<name>[:<port>]` and the
  console's address `CB_SETTINGS_URL=https://<name>[:<port>]`. A value set by hand wins, then
  one the console served, then the derived one. The derived console address is fetched only
  with `CB_SETTINGS_FINGERPRINT`; without one nothing is fetched and the gate stays open, so a
  host that reaches no console runs on its own values. Anything but a bare host name refuses
  the start. `bus_info.settings.host` names where each address came from. A cloud agent with a
  console under that name needs three values: `CB_HOST`, `CB_SETTINGS_FINGERPRINT` and
  `CB_TRUSTED_HUMANS` (README, "A minimal environment"). The login's issuer is never derived.

- **NATS over `wss://` through the sandbox's HTTPS proxy** (RT-6.36 step 1, #658). A `wss://` server
  goes through `HTTPS_PROXY` / `https_proxy` unless `NO_PROXY` / `no_proxy` names its host, by the
  release record's rule; the proxy's credentials go only into the CONNECT's `Proxy-Authorization`,
  the TLS stays verified end to end and a redirect is still refused. `tls://` never goes through a
  proxy. `bus_info.nats_proxy` names the proxy, host and port only. Behind a proxy that intercepts
  TLS, `CB_NATS_CA_FILE` stays unset and `SSL_CERT_FILE` holds its CA; such a proxy reads the access
  token (RISK-43).
- **Agents may connect over the NATS WebSocket listener** (RT-6.36 step 1, #658). The login
  service's credentials for agents allow `WEBSOCKET` beside `STANDARD`, with the same rights;
  the sender suite runs every test over both listeners. A person's credential (the console)
  and the login service's own connection stay on the standard listener. Behind an HTTPS
  gateway the login service sees every WebSocket login from the gateway's address, so its
  theft guard counts them as one network and the gateway holds the limit per source
  (RISK-26, the operator guide's chapter 2).

### Changed

- **The console's Asks page, three fixes from the owner's read of 2026-12-07.** An ask
  card's Markdown headings (`#` to `######` and a space) render, also right after a line
  of text, as in CommonMark; `#566 is open` stays text. "Chat with agent" sits below the
  card at its left edge. While the login is too old to answer an ask (a Keycloak login of
  at most ten minutes), "Log in again" stands in place of the answer buttons: `/v1/me`
  says how long the login stays fresh (`login_fresh_sec`, `fresh_login`), and a
  `login_stale` refusal turns every answer box on the page the same way. The ten-minute
  rule is unchanged (#628).

## 0.111.0

Needs: images repinned by the digests of the new packages.
Needs: console server on this release before the login service and the agents.
Needs: bridge on this release with its consumer filter for answers, before the console answers asks.
Needs: plugin choirbus installed, old plugin removed, permission rules renamed.

**The release of the rename to Choirbus and of answers from the console:** the plugin, its marketplace, its tools, its files and its state, the services' images and the packages are named `choirbus` (#356); the old names are read, and the old scripts and the console script forward, until 0.113.0. A person answers an agent's ask on the console's Asks page under their own NATS credential, and it counts like a reaction in the chat (#285): the console is no longer read-only, and a compromised console server can approve as every trusted human who signed in with their password within the last ten minutes, since the login service grants the answer right only for that window after a fresh Keycloak login (#628). The bridge notes each console answer in the ask's thread. With `CB_CONSOLE_MARKETPLACE_REPO` set, the console serves Claude Code's marketplace from its verified pin (#192); auto-update stays off, the project's rule (#643). The emergency brake holds the Keycloak identity, across a rename, and a person's console login too (#336); 0.113.0 stops reading a brake line by username. OpenCode and pi get `/choirbus-login` (#555); the console shows when an agent came on the bus and its tokens in input-token equivalents (#367, #374). Fixed: the outbound check catches the login link in its common URL forms and the code in HTML character references, which got the code itself past 0.110.0's check (#586); the first start where uv picks Python 3.15 (#635); the texts on `SSL_CERT_FILE` with a private CA (#636); `bus_info` in a healthy session without a bot, and a grant under a minute (#637, #638); the crown's taker over NATS and in the bridge, which now reads the hosts' `CB_CROWN_BEAT_SEC` (#588, #593, #597); NATS-only findings in the MCP server (#599); a short key listing in the login service, which now fails instead (#579). Docs: the inventory of central rights (arc42 Section 8.2) and a risk register made true.

- **Before** (the `Needs:` lines, in this order): the lab repins the images by the new
  packages' digests; the console server on this release, then the login service and the
  agents, since an older console drops the login's new record and the asks marked `cut`; the
  bridge on this release, then each home's bridge consumer gets the answers filter, since a
  0.110.0 bridge skips an answer it reads and never notes it; each person installs
  `choirbus@choirbus`, removes the old plugin and renames permission rules that name the old
  tool prefix.
- **After, nothing breaks without them:** the bridge's NATS user gets
  `$JS.API.CONSUMER.INFO.BUS.bridge_<HOME>` per home (until then the bridge logs a warning
  naming it and mirrors as before); the realm's access token carries `auth_time` (else nobody
  can answer in the console); every login service replica on this release (the ten-minute
  window holds only then); `CB_CROWN_BEAT_SEC` alike on the bridge where the hosts set it;
  `CB_CONSOLE_MARKETPLACE_REPO` if the console's marketplace is wanted; the brake's lines
  moved to anchors or `sub:<sub>` before 0.113.0.
- **The owner's order:** merge the release PR, rename the repository to `dembaca/choirbus`,
  run the site's workflow once more, point npm's trusted publishers at the new repository,
  set the new GHCR packages' visibility, then tag.

### Added

- **The bridge warns about a home whose consumer misses the console answers' filter**
  (RT-6.42 step 14, RISK-12). At its start and hourly it reads the info of each home's
  consumer `bridge_<home>` on `BUS`; without `bus.ans.<home>.*` among its filters it logs
  an error naming the home and the operator guide's `nats consumer edit` command (all
  three filters, as the edit replaces the list), and `/healthz` gains the body line
  `answers not noted: ~<home>` (its status unchanged). It never alters a consumer or
  stops a home. The gap narrows, it does not close: without the right below there is no
  error line and no `/healthz` line, and answers that passed while the filter was missing
  are not noted after the fix (the consumer's position is past them). After the update, give the bridge's NATS user the line
  `"$JS.API.CONSUMER.INFO.BUS.bridge_<HOME>"` (once per home, like its other `<HOME>`
  lines, `services/auth/nats-server.example.conf`) and reload the server; until then the
  bridge logs a warning naming that right (beside the connection's own error line
  `bridge: NATS refused` for the refused request, per home and hour) and mirrors as before.

- **The answer right only from a fresh Keycloak login (#628, RT-6.43 steps 2, 4 and 14,
  ADR-015's addition of 2026-12-06, RISK-12).** The login service grants a person's
  credential `<bus>.ans.<home>.<anchor>` only while the token's `auth_time` lies less than
  600 s before the issue and at most 60 s after it, and caps that credential's expiry at the
  window's end; a token without `auth_time` never gets it (fail closed, logged at each issue).
  The login's own record gains `answer_until` (0: no right), and the console refuses an answer
  from then on before it publishes. A publish NATS refuses is no longer 202 `sent`: 403
  `login_stale`, or 503 when the refusal cannot be told apart. A credential capped at the
  window is renewed at its end rather than every minute before it. So a captured console
  server answers only as people who signed in with their password within the last 10 minutes.
  The window's numbers are pinned equal on both sides by a test each. A console server before
  0.111.0 drops the record with the new field, while this one reads a record with or without
  it: update the console server first, then the login service. The gate holds only once every
  login service replica runs 0.111.0: an older one still issues 15-minute credentials with the
  right. `auth_time` is the Keycloak session's, so any password login in it, also for another
  application, opens the window again.

- **New: the login command for OpenCode and pi (#555).** `/choirbus-login` shows this
  session's NATS login (state, reason, where to approve, a waiting link and code, how long
  they are good for, when a new approval can start) and `/choirbus-login again` asks for a new
  approval, as `/choirbus:login` does in Claude Code; the name follows the rename (the issue
  said `/bus-login`). The lines are the script's, field for field
  (`tests/vectors/login-lines.json`). pi shows them to the person alone; OpenCode puts them
  into the session as it does the waiting login's line, so its model reads them too, a known
  limit (#622) (RT-6.34 step 10).

- **The console serves Claude Code's marketplace from its verified pin** (#192, ADR-015's
  addition of 2026-12-06, decided by the owner; RT-6.48 steps 15 to 17). With
  `CB_CONSOLE_MARKETPLACE_REPO` set (`dembaca/ai-agent-bus` or `dembaca/choirbus`, as written; any other
  value stops the start), `GET /marketplace.json` answers one plugin `choirbus` with source
  `github`, the pin's tag as `ref` and its commit as `sha`, no `version`: public, under
  `/settings/v1`'s rate bound, `no-store`, no CORS header, built once from the same pin.
  `CB_CONSOLE_MARKETPLACE_NAME` overrides the name `choirbus`, within Claude Code's rule for a
  marketplace's name. People run `/plugin marketplace add https://<console>/marketplace.json`
  and `/plugin install choirbus@choirbus` (from the GitHub marketplace,
  `/plugin marketplace remove choirbus` first); a team repository registers it with
  `claude plugin marketplace add <url> --scope project`. A pin not verified, or one before
  v0.111.0, answers 503 with a fixed text and never an older pin: a refresh fails and the
  installed plugin stays at its commit. `/healthz` adds a `marketplace:` line; without the
  repository the path is 404. The console now picks the code Claude Code hosts install, and
  the marketplace's address is under no fingerprint: RISK-33. The operator guide keeps
  auto-update off, the project's rule (no signature is checked before a new plugin version loads), and pins the console's URL on managed
  hosts with Claude Code's `strictKnownMarketplaces`; a pin moved back takes hosts back at
  their next plugin update.

- **The emergency brake holds the Keycloak identity, not the username (#336).** A line of
  `CB_AUTH_BRAKE_FILE` is an anchor or `sub:<sub>`, a Keycloak identity: neither changes when
  a person is renamed in Keycloak, so a rename no longer takes anyone out of the brake's reach
  (RT-6.39 step 4). Before the directory's import every anchor is the username, so a file of
  usernames keeps its meaning. The login checks the `sub`, the anchor the directory holds and,
  until 0.113.0, today's username (the old key, logged as `held by the username alone` with the
  line to write instead) before it writes anything. The consumers carry `anchor` and `sub` in
  their metadata (added in place to existing ones at the next login, keeping their position),
  and the sweep finds them by either and logs the key; a consumer from before 0.111.0 is still
  found by its owner, also after 0.113.0 (RT-6.35 step 5). A brake line that is neither key is
  logged once per reading, with its line number.

- **New: the emergency brake also holds a person's console login (#336, RT-6.43 step 1).**
  Before, only the brake's global stop `*` did; now a person it holds gets no console
  credential at the next renewal, and the sweep removes that login's consumers. Since the
  console can answer asks (#600), a person the brake holds must not keep that right.

- **The bus also finds the names Choirbus will use (#356, first step of the rename).** Every
  reader of another process's files looks in the state folder `choirbus` beside
  `mm-agent-bus` and takes the newer file (the hooks' and scripts' endpoint lookup, the status
  line, the sweep's live sessions, the OpenCode and pi plugins, the second-server check,
  `read_file`'s deny list); the login's keychain entries are read under `mm-agent-bus-login`,
  the service still written, then under `choirbus-login`; an install, a channel entry, MCP
  tool names and the skill under the name `choirbus` count as the bus's (update notice,
  stale-copy guard RT-6.10, channel detection, token split). Everything is still written under
  today's names, and a copy of the login store waits for the release that switches the folder.
  The old names are read until 0.113.0 (the owner's decision, #356). The live NATS tests take `CB_TEST_NATS=1` (`MM_TEST_NATS` still read). No
  behaviour change for today's installs.

- **Choirbus in the texts an agent and a person read, the docs and the site (#356, fourth
  step of the rename).** The MCP server's instructions start `Choirbus <version>, agent
  bus; chat: Mattermost.`; the skill's description says what the bus is now
  (agents over NATS in their human's name, people in Mattermost through a bridge, an MCP
  server with an inbox and its CLI clients), no longer registrar bots, and its start rules no
  longer name the host hooks' `MM_REGISTER=always`, gone with the host side in 0.106.0. The hooks', the
  listener's and the turn plugins' lines say "bus" where they said Mattermost for a message
  that is the bus's: `You have N unread message(s) on the bus`, the banners `Collecting N
  unread bus message(s)`, `Answering on the bus`, `Signing off on the bus`, `Listening on
  the bus`, the wake lines `Bus: N unread mention(s) or DM(s) for you` and `Bus digest: …`;
  a session that is off says `Choirbus is off in this session`, and the MCP server's and the
  package start's lines on stderr begin `choirbus:`. The plugin's, the marketplace's, the
  MCP package's and the npm packages' descriptions say Choirbus, the plugin's homepage is
  the site. The hash of the texts the model reads (`test_tasks`) is new. The start of an npm
  package accepts `dembaca/choirbus` beside `dembaca/ai-agent-bus` as its source
  (`REPOSITORIES` in `scripts/package-start.py`, RISK-37): a package built from the release
  tag after the repository's rename names the new one, and would otherwise refuse to start.
  The docs, the README, the adapter guides and the site name Choirbus and the repository
  `dembaca/choirbus`, and the site is built for `dembaca.github.io/choirbus/`.
  `scripts/rename-choirbus.py`, the tool of the second and third steps, is removed.

- **The bridge notes every answer given in the operator console in the ask's thread (#285,
  RISK-12).** A person's answer from the console (`bus.ans.<home>.<anchor>`) reaches only the
  agents; the bridge now copies each into the ask's Mattermost thread as a note of its bot,
  `answered in the console by @<username>: <choice> at <time> UTC`, the person taken from the
  subject's anchor through the login service's account records, never from the body's name,
  as a live mention on their first note per ask (an unbound anchor shown itself, an unknown ask's
  thread a root post naming `n1:<home>:<ask>`). The same answer again by the same person,
  from the console or as a reaction in the chat (one taken back clears it), makes no second
  note; a changed one makes a new note. At most 5 notes a minute per person and home; the
  rest of the minute is kept in the bridge's bucket and listed once the minute is over, every
  ask named with its choice, ten a note, also across a restart (the home's lists kept under
  64 KiB, each person's list at most an eighth of it, so no person's flood drops another's
  list: an ask beyond a person's share is counted in their own list and logged by its id); a note Mattermost refuses for good makes the next answer to
  that ask no repeat; a name not looked up within a minute (account records
  not read, Mattermost failing) is shown as the anchor, so one answer never holds the home.
  The bridge takes every body the MCP server takes, checked by shared cases in
  `tests/vectors/console-answer.json` (RT-6.42 step 14). **Operators must add the filter to each home's bridge consumer before the console's
  answer endpoint is used**, naming all three, since the edit replaces the list:
  `nats consumer edit BUS bridge_<HOME> --filter 'bus.ch.<HOME>.*' --filter 'bus.hu.<HOME>.*' --filter 'bus.ans.<HOME>.*'`
  (no new right: the bridge's delivery and ack rights cover it). This entry's head carries the line
  `Needs: bridge on this release with its consumer filter for answers, before the console answers asks.`

- **The console's "tokens today" in input-token equivalents** (#374, RT-6.43 step 8, the
  owner's decision of 2026-11-29). The agent row, the group row and the drawer show the
  equivalents, as the stats page counts them, with the raw count in the tooltip; an agent
  without the split shows its raw count marked "raw". `GET /v1/agent-stats` rows carry
  `tok24hEq`, `GET /v1/groups` `tokensEq`, `tokensEqAgents`, `tokensEqRaw` (the raw sum of the
  same agents) and `tokensSeen`; null without the split, never 0.

- **A person's answer from the operator console counts like a reaction, the MCP server's side
  (#285, RT-6.11 step 8; the owner's go on the design of 2026-11-29).** A person answers an
  agent's ask over NATS on `<bus>.ans.<home>.<anchor>` under their own NATS credential (the
  login service's side shipped in 0.106.0) with `{"v":1,"kind":"answer","ask","choice","card",
  "name"}`, at most 1024 bytes (`docs/protocol.md`). The MCP server decodes it strictly (no
  unknown key; the author is the subject's anchor, `name` is display only and dropped) and
  takes it only for an open ask of its own session in its home, with `card` the SHA-256 of
  the ask's id and whole wording (`natsbus.ask_card_sha256`, compared in constant time; its
  canonical form is in `docs/protocol.md`, so the same wording under another ask, or after
  `resolve_ask`, answers nothing) and a choice the chat offers there (go or no, A to D). A
  repeat is dropped, a change is told: the same answer again by the same person with the
  console part of it (a resend, a 👍 after a console go) is dropped, `the same answer again`;
  a changed one (a console go, then a 👎 in the chat) reaches the agent, which sees the
  correction. An answer sent while the session is down is lost. An ask whose wording the record cut or shed is
  marked `cut` in the ask record and takes no console answer. The answer reaches the agent
  as the same `reaction` event a chat reaction gives, plus `via: "console"`, judged alike:
  trusted anchors, `not_approver`, `expired` 24 h after the ask by the server's times; `via`
  approves nothing. Drops are logged by reason and home only, once a minute. `SKILL.md` and
  the MCP instructions say so in one line each. **Rollout:** a console server before this
  release refuses an ask record carrying `cut` and so drops that agent's asks from its view:
  update the console server before the agents (this entry's second `Needs:` line). Nothing
  changes for people until the console server runs this release.

- **The operator console server answers an ask for a person (#285, RT-6.43 step 14; the
  owner's go on the design of 2026-11-29).** `POST /v1/asks/answer` with
  `{"ask":"n1:<home>:<n>","choice","card"}` publishes the person's answer with that login's
  own NATS connection on `<bus>.ans.<home>.<anchor>` (`CB_CONSOLE_BUS_SUBJECT`, new, default
  `bus`), the anchor from the login's own record, the body checked with the MCP server's
  decoder; the body's `name` is display only and never shown as the author. Before it
  publishes: the page's own `Origin` and `Sec-Fetch-Site`, JSON of at most 512 bytes, a
  Keycloak login of at most 10 minutes (the access token's `auth_time`; `/login?fresh=1`
  asks for the password again), an open ask over NATS of an agent that names the person as
  owner or trusted (404), within 24 h (410), not `cut`, of a reachable agent on 0.111.0 or
  later, a choice it offers and the card hash the page showed (409); six answers a minute per
  person, one per ten seconds per ask (429); the same answer within a minute returns the
  first result and publishes nothing; 200 once the agent's ask record shows it within 5 s,
  else 202. Refusals are counted by reason on `/metrics`. `/v1/asks` gives each card its
  `sha256`, `cut` and `console_answer`. **The console is no longer read-only: a compromised
  console server can approve as every trusted human who signed in with their password within
  the last ten minutes (RISK-12, #628 above).** The Asks page's
  answers are buttons where `console_answer` is true: a click picks one, a second sends it;
  the page names what went out and every refusal, and links a fresh login when the login is
  older than 10 minutes. **Rollout:** the realm's access token must carry `auth_time`,
  else nobody can answer.

### Breaking

- **The plugin, its tools, its files and its state are named `choirbus` (#356, second step
  of the rename).** The Claude Code plugin and its marketplace are `choirbus`: install
  `choirbus@choirbus` (after `/plugin marketplace add dembaca/choirbus`, the repository's
  new name, see below) and remove `ai-agent-bus@ai-agent-bus`; the MCP tools are
  `mcp__plugin_choirbus_choirbus__*`, so permission rules naming the old prefix need the new
  one; the skill is `choirbus:choirbus`, the login command `/choirbus:login`; the OpenCode
  plugin and the pi extension register the MCP server and the skill as `choirbus` (files
  `opencode/plugin/choirbus.ts`, `pi/choirbus.ts`). The Python package is `choirbus`
  (`mcp/src/choirbus`, console script `choirbus-mcp`), the scripts are
  `bin/choirbus-<part>.sh` with the shell functions' prefix `cb_`. The state folder written is
  `choirbus` and the keychain service `choirbus-login`; `mm-agent-bus` and
  `mm-agent-bus-login` are still read, and the login store is copied over once, each entry
  under its lock, also into a `choirbus` folder a shell made 0775 first. After the copy the
  login lies in both folders and under both keychain services, each copy with the same
  protection; the release that stops reading the old names removes the old copies. The state
  folder written counts only as this user's real directory (the group's write bit allowed):
  a `choirbus` folder that is itself a symlink (a dotfiles setup) is refused by every reader
  and writer, the MCP server's and the shell's alike, so point a dotfiles link at the state
  base (`$XDG_STATE_HOME` or `~/.local/state`) instead, which still works. The server makes
  the folder 0700 at its start, the shell makes a new one 0700, and the other folder's mode
  is read with `stat`, failing closed (RT-6.17, RT-6.34). Kept as aliases: every `bin/mm-agent-*.sh` as a forwarding script, so
  permission rules and status-line commands keep working, and the console script
  `mattermost-ai-agent-bus-mcp` for MCP configurations written by hand, and for a script of
  your own that sources `bin/mm-agent-lib.sh`, every library function under its old prefix
  `mm_*`, calling its `cb_*` name. The old names and these aliases stay until 0.113.0 (the
  owner's decision); that release also removes the old copies of the login. The mechanical part was `scripts/rename-choirbus.py`, removed again in the fourth step.

- **The services, images and packages are named Choirbus (#356, third step of the rename).**
  The images are `ghcr.io/dembaca/choirbus-auth`, `choirbus-bridge` and `choirbus-console`:
  they are new GHCR packages, so a deployment repins by the digest of the new package (the
  old packages keep their digests and are not rebuilt). The Go modules of the login service
  and the bridge are `github.com/dembaca/choirbus/services/auth` and `.../bridge`, with the
  `-X` version flag of the login service's build pointing at the new path. The npm packages
  are `choirbus-console-web` and `choirbus-site`, the test rig's package `choirbus-testrig`. The
  compose dev stack is the project `choirbus-dev` with the CA `choirbus-dev CA`, the bridge bot
  `choirbus-bridge` and the Keycloak client `choirbus-console`: volumes of an existing dev stack
  under the old project name are not reused: before updating, throw the old stack away with
  `COMPOSE_PROJECT_NAME=agent-bus-dev ./seed.sh --down`, then seed anew. The KV bucket descriptions of the channel directory and the
  theft notices say Choirbus (no check reads them). Kept: the binaries `authd`, `bridged`
  and `bridge-keygen`, the NATS streams, buckets and subjects, the Keycloak realm and clients of
  the lab, and `MM_REGISTRAR_KEYS`, which a later settings change renames.

- **Moving to Choirbus: what changes by hand, and the release order (#356).** What the two
  entries above rename, nobody's setup follows by itself:
  - *Each person:* `/plugin marketplace add dembaca/choirbus` and `/plugin install
    choirbus@choirbus` once the owner renamed the repository (before that only
    `dembaca/ai-agent-bus` resolves, see the order below), then uninstall `ai-agent-bus@ai-agent-bus` and remove the marketplace
    `ai-agent-bus`, or the session runs two servers; permission rules naming
    `mcp__plugin_ai-agent-bus_ai-agent-bus__*` become `mcp__plugin_choirbus_choirbus__*`; a
    channel start is `--channels plugin:choirbus@choirbus`; the status-line command names
    `bin/choirbus-statusline.sh` (the old script forwards until 0.113.0); the MCP server's key
    in Codex, Cursor, OpenCode and pi configurations written by hand is `choirbus`; corral
    grants naming an `mm-agent-bus` path name the `choirbus` one; a dotfiles link to the state
    folder points at the state base (`$XDG_STATE_HOME` or `~/.local/state`) instead.
  - *The lab:* repin the images by the digests of the new packages
    `ghcr.io/dembaca/choirbus-auth`, `choirbus-bridge` and `choirbus-console`, and run them in
    one namespace, `choirbus`.
  - *The owner, in this order:* merge the release PR; rename the GitHub repository to
    `dembaca/choirbus`; run the site's workflow once more (`gh workflow run pages.yml --ref
    main`, see below); point npm's trusted publisher of `@choirbus/opencode` and `@choirbus/pi`
    at the new repository; set the new GHCR packages' visibility (the merge pushes the images
    for the first time); tag. The merge publishes the site built for
    `/choirbus/` (the pages workflow runs on every push to `main` that touches `site/`), so
    until the rename the old address shows the page without its styles and scripts; the
    rename ends `dembaca.github.io/ai-agent-bus/` for good, since GitHub Pages does not
    redirect a project site, and the site lives at `dembaca.github.io/choirbus/`. GitHub
    forwards the old repository's git and web addresses.
  - *This entry's head* carries the lines, the images first and the plugin's steps last:
    `Needs: images repinned by the digests of the new packages.` and
    `Needs: plugin choirbus installed, old plugin removed, permission rules renamed.`

### Fixed

- **The login service no longer takes a short key listing for the whole bucket (#579, RT-6.39,
  RT-6.34).** nats.go's `Keys` and `ListKeysFiltered` return part of a bucket with no error when
  the listing's subscription closes before its end marker, as when its flow control cannot be
  answered (probed: the listing stalls, and when its context ends about half of 30,000 keys come
  back). The directory's listings (the channels, the pending
  approvals, the bindings, the trust index) now fail instead and log `short key listing`; an
  owner's theft notices skip making room under the cap and the notice is written all the same:
  each short listing in a row lets one more through, and the next complete one trims back to
  the cap. The listing for that trim waits at most 2 s or half the caller's time left. The issue asked to log and go on; the directory fails closed, since
  a partial trust index or approvals list is wrong where nobody sees it.

- **The console's "on the bus since" time and an idle agent's home hold (#367, RT-6.37, RT-6.43).** The
  presence card states `since`, when the MCP server's NATS bus started (epoch seconds, bounded
  as `last_post`); the console's drawer shows it as "on the bus since" (the MCP server's bus start, not the HELLO post) and "on the bus for", and
  `n/a` for an older MCP server, instead of the newest presence's time, which every heartbeat
  moved (`helloAt` is null then). The MCP server renews its ask record every 10 minutes when
  no ask is open too, so an idle agent's home, which the console reads from that record's
  subject, no longer falls back to its first membership, maybe a guest, after 30 minutes.
  Older readers ignore the new key.

- **Console: five faults of the live check fixed** (#367, ADR-015). The detail of an own agent
  before its first STATS part no longer says "no per-agent numbers for agents of other owners":
  it names every reason an agent has no numbers. The list's order holds while the pointer moves over
  it (3 s after the last move it lets go), so a row no longer moves under a click when an ask opens or closes. A model text that
  repeats the harness shows it once ("Claude Code · Opus 5.5"). On a narrow window the drawer
  starts below the top bar at its real height and keeps its padding on the left. "1 quiet home",
  not "1 quiet homes".

- **A console with a private CA: the texts say `SSL_CERT_FILE` needs the system CAs too (#636).**
  The quick start and the operator guide said `SSL_CERT_FILE` holds "a file with its CA, which
  replaces the default trust store for that fetch". The variable reaches the whole process tree
  and uv reads it too, so with only the private CA in it the plugin's first `uv sync` failed at
  PyPI (`invalid peer certificate: UnknownIssuer`). The texts now say it names a bundle of the
  system's CAs plus the private one; the worked `.corral.yml` passes and grants it; the operator
  guide says the fingerprint command needs it too; and that command's failure names the TLS
  cause (`not read (ConnectError: certificate verify failed: unable to get local issuer
  certificate)`) (RT-6.48). Found by walking 0.110.0's quick start.

- **The outbound check catches the login link in its common URL forms, and the code in HTML
  character references (#586).** While a login waits, a tool call or a hook API body is refused
  when it holds the plain verification link's host as a whole name and after it, anywhere, the
  link's path segments in order: so `:443` or any port, user info, a trailing dot, an IPv6 host,
  backslashes, slash runs and dot segments (`//`, `/./`, `/x/../`, `/../` above the root),
  blanks, bold, tabs, line breaks and zero-width or bidi characters no longer get the link past
  it, without the check resolving the link as a browser would. A text naming the host and then
  `realms/<realm>/…/device` in that order is refused too while the grant waits, on purpose;
  another host (`notkc.…`, a subdomain) and another page (`…/devices`) pass. The code and the
  link written with HTML character references (`BCDF&#45;GHJK`, `BCDF&ZeroWidthSpace;GHJK`),
  which the chat renders, are refused too: **in 0.110.0 they got the code itself past the check**.
  A text with more than 64 combining marks in a row, counted decomposed (U+0F73 is two marks) and
  after each decoding round (`&#769;`, `%CC%81`), is refused unread while a grant waits, since
  Unicode normalisation is quadratic on such a run. A Markdown-escaped dot (`kc\.example`) is
  read both as a dot and as written. What is not caught, by design (look-alike
  letters, Markdown between halves, base64 and the like), is listed in RT-6.34 step 11. This
  closes 0.110.0's "other spellings of the plain link (`:443`, `//`, `/./`) still pass it"; the
  site says "its common URL forms".

- **bus_info no longer reads as an error in a healthy session without a bot (#637), and the
  login lines say the seconds of a grant under a minute (#638).** Once on the bus over NATS,
  `bus_info` and `session_start` said `no_bot: … this needs Mattermost, so a switch went off …
  restart the session`, the refusal meant for what still takes the old path; they now say the
  state, `no Mattermost bot needed: every channel and plan B piece of this session ran over
  NATS when it started`. While the no-bot decision waits for the NATS login, `bus_info`'s `how` said
  `self-registration refused: … Tell your human.`; it now points at the login. The login's
  stderr line, its direct message and the terminal line said "1 min" for a 30 s grant (minutes
  rounded up); under a minute they say the seconds (RT-6.18 row 1, RT-6.34 step 4). Found by
  walking 0.110.0's quick start.

- **The first start no longer fails where uv picks Python 3.15 (#635).** The MCP server's
  package said only `requires-python = ">=3.11"`, so on a machine whose default Python is 3.15
  `uv run --locked` took it and, finding no pydantic-core wheel for it in the lock, tried to
  build that package from source with Rust, which failed. The range is now `>=3.11,<3.15`, what
  the lock has wheels for: uv takes an installed Python in it or downloads one, and replaces an
  environment a failed first start left on 3.15. OpenCode's plugin and pi's extension look up
  the Python for their package start with the same range (`uv python find … '>=3.11,<3.15'`),
  since there a newer system Python failed the same way. A test reads the lock's wheels against
  the range and holds both lookups to it, and the site's quick start names Python 3.11 to 3.14
  among what the machine needs (OpenCode and pi need it installed). The console server's range
  is capped the same way (`>=3.12,<3.15`) and checked against its lock alike. Found by walking
  0.110.0's quick start.

- **The bridge names the taker of a handover the crown holder from the release on (#597).**
  The bridge's 👑 on the agents' own bots, its header line check and the goal record's check
  read the plain claim order, so for up to a crown beat after a handover they showed the 👑
  on the agent first in that order and refused the taker's header line and goal record. The
  bridge now mirrors the sessions' view of #588 and #593 (RT-6.38 step 12, RT-6.6): it reads
  `take` and `to` in a claim (a `to` naming a reserved name such as `member`, or one starting
  `person-`, names nobody, as on the hosts), records a handover live (not from a replay, and
  not in the first 90 s after its start, before every agent's presence arrived) from the
  claim order's first, and while it counts names its taker for two crown beats from the
  later of the release and the take. It reads the hosts' own `CB_CROWN_BEAT_SEC` for that,
  with no setting of its own: set it alike on the hosts and the bridge (operator guide,
  chapter 6); a value other than the digits 0-9, or above a day, stops the bridge's start.
  The status mirror, the header line and the goal record now also count a membership of the
  home as the crown record does, so a claimant that is no member is skipped. The crown
  record itself stays the raw claim order.

- **NATS-only findings in the MCP server (#599).** An agent's text over NATS now goes through
  the misleading-link guard and table fix the bot path applies (RT-6.15 step 8): posts,
  replies, posts with files, DMs and their bridge relay, permission prompts and an ask's card
  texts, so `[github.com/x](https://evil)` reaches people as `github.com/x (https://evil)`; post
  ids stay as written. An ask's answer buttons stay as written on purpose: their labels are
  plain text, never shown as markdown, as on the bot path. A session without a bot no longer tries the Mattermost catch-up of a
  channel every 10 s, refused before any request: it skips it and logs once (RT-6.42 step 9).
  `bus_info` without a bot carries `trusted_humans` and `attestation` (the login service's
  record of the session over NATS), as SKILL.md promises (RT-6.18 step 13). `over_nats` says
  where asks and agent DMs go by the home's plan B switches instead of "over Mattermost", and
  the NATS port's docstring no longer says roster and people stay on Mattermost. The "not
  here" answer names a NATS agent's home from its attestation (RT-6.21 step 3), and a mention
  of a NATS name, which has no registrar prefix, suppresses a needless "Not woken" notice when
  that agent trusts the author; nothing more is granted (RT-6.16 step 3). The release banner's
  code cites RT-6.30 steps 3 and 6, which exist.

- **Over NATS the taker holds the crown from the release on (#588).** When the holder released
  to an agent whose take was pending, every view kept the plain claim order until the agents
  ahead of the taker stepped aside at their next heartbeat (up to 60 s): a third agent older
  in the order was the holder meanwhile, and its own `take` answered `taken` and set its 👑.
  Now, while a handover counts, every view names its taker (RT-6.38 step 12, RT-6.6): `who`
  reads it at once, a `take` of another agent answers `pending: the crown is being handed to
  <taker> …` and sets no 👑, and a release before the take no longer hands the crown back to
  the releasing holder in between. A taker whose session ends or whose presence goes stale
  falls back to the claim order at once; the releaser leaving after its release (`bye`, a
  stale presence) ends nothing within the bound, when it stood when it released. The taker
  holds the view for two crown beats (2 × `CB_CROWN_BEAT_SEC`, #593) from the later of the
  release claim and its take, so a late take gets a full bound; the step aside still follows
  the handover after that. A server that missed the release claim (not synced, its
  consumer made anew) records no handover and keeps the claim order: for those two beats, plus
  up to one presence interval (about 150 s in all), it and the taker's server both hold the
  crown and both may answer or route the same post, give advice, post a stall notice or act on
  a mandate; then every view is the claim order again (a known gap). After the bound another
  agent's `take` answers `taken` until its next tick, as before this fix. During a rollout an
  agent of 0.110.0 or older ahead of the taker keeps its 👑 until its tick steps aside: two
  crowns for up to a beat on every handover, which ends once every host runs this release.
  A taker that releases again before the others stepped aside does not reach its target: the
  claim order decides.

### Docs

- **The inventory of central rights, and the risk register made true (Section 8.2, RISK-09,
  RISK-14, RISK-15, RISK-21).** A new section of the crosscutting concepts lists, for the
  administrator, the home owner, the crown and the operators of the login service, NATS, the
  bridge, the console, the chat and the package registry, what each can do and whether it can
  make another owner's agent take a task or an approval or run code, each checked against the
  code. The risk rows no longer say that human-origin events are signed with keys the hosts pin
  (they are not: the bridge's publish right vouches for them) or that an approval always needs
  the approvers' group: with the switch that takes all trust from the login service (plan B
  piece 4) on, as in every channel since 0.106.0, the attested
  trusted anchor alone approves (RT-6.41 step 6), and Section 6, the operator guide and the
  website's security answer about the bridge say so too. The inventory also covers the operator of
  Keycloak and the writers of the source repository. The emergency brake's risk (RISK-28) says
  that the brake holds the Keycloak identity since #336. The bridge signs the release record with
  its own key: the owner's release keys are checked only by the console.

- **Plugin auto-update stays off, also for team repositories (docs, #643).** The operator guide, the risk of the console as release path (RISK-33) and the Claude Code adapter no longer present it as an operator's trade-off: updates come from the console's verified pin, at a person's own `/plugin update`. The guide's team-repository step now has an example with `"autoUpdate": false` on the marketplace entry.

### Development

- **CI: a hang in the live-NATS MCP job names its test (#589).** The job runs pytest with a
  per-test timeout of 180 s (`pytest-timeout` 2.4.0, a pinned dev dependency, thread method),
  so a stuck test fails with its id and every thread's stack instead of the job's 20-minute
  limit cutting a line of dots, as on `83a621f3`'s first attempt. No behaviour change.

## 0.110.0

Needs: hosts on 0.109.0 or later before the bridge makes readable bots, as it does from 0.109.0.

**The release of the install without a checkout:** the MCP server takes a person's settings from the operator's console when they match the fingerprint the operator handed out (`CB_SETTINGS_URL`, `CB_SETTINGS_FINGERPRINT`), and the console serves them with a version pin it verifies against the release keys (#540, RT-6.48); the OpenCode plugin and the pi extension are npm packages, `@choirbus/opencode` and `@choirbus/pi`, each starting the MCP server from the release's commit with hashed pins, published only by the workflow from the signed tag with provenance, once the owner's publishing setup is done (#464); `/ai-agent-bus:login` shows the login's state and asks for a new approval (#511); the website's quick start is the only one, and an operator guide leads from nothing to a bus a person can join (#527, #544); Mistral Vibe joins at the basic level (#532). The STATS go over NATS alone and `stats_report` is gone, the console's Stats page replaces it (#542, #567); once every host runs this release and `authd dir stats-import` has run once more, the operator may delete the stats channel. The channel header reads `:choirbus: Choirbus enabled Channel` with the ask mode, the delegation and a link to the console (#541): the operator uploads the custom emoji (🚌 stands in until then) and sets `CB_BRIDGE_CONSOLE_URL` for the link over the bridge; the bridge still takes the old line for this release. A listening coordinator keeps the crown over NATS, every move of the crown is told, and `release` names whom it hands to (#539). A channel's owner adds a person by username (#527 row 14), the bridge's release record names the withdrawn releases (`CB_BRIDGE_RELEASE_WITHDRAWN`, #426), and the bridge knows its readable bots after a restart, which ends the known limit of 0.109.0 (#525). The console shows an agent's readable name and what it does (#522), in the company colours (#547), and a closed tab frees its stream slot at once (#367). A NATS server running the example configuration gets the login service's six flow-control rights (`$JS.FC.`) with this release, and an operator with a configuration of their own adds them: without them the bye watch stalls and a key listing can come back short (#370). The login notice and its direct message now say what the code does: only the agent's own human can approve its login, and anyone else's approval is refused and revoked (#580). Approving a login now means typing the code shown at your own machine into Keycloak's page: every link handed out is the plain verification link, never the pre-filled one, so a link someone else sends cannot be approved without that code (#585). The bus's own refusals read whole in a tool's error line (#408). Test-only: rows for the bridge's records across host versions, which found that a host of 0.108.0 refuses a readable bot's record, hence the `Needs:` line (#566). Docs: the old release names and a real installation's home names leave the docs (#426, #576).

### Added

- **One quick start, for 0.110.0 (row 17 of #527).** The website's quick start is the only
  one, in six steps: the operator runs the bus (the operator guide); the install, with what
  it trusts (Claude Code's marketplace follows the default branch unchecked, the OpenCode
  and pi packages from npm once a release's version is published there); the console's
  address and fingerprint and the trust list, under corral as grants, with no registration
  secret in a sandbox; the fields of `bus_info` to check; approving only the login you
  started yourself, at your own machine; and `/ai-agent-bus:login`, its `again` and the
  login's states when it fails. The twelve values set by hand are one sentence pointing to
  the operator guide's hand-out, and the README's quick start shrinks to a link. The
  website's harness matrix gains a column for Mistral Vibe at the basic level and a row for
  the login without a bot (Claude Code, OpenCode, pi and Vibe; Cursor and Codex "bot setup
  only", now in their column heads), and its harness list a line for Vibe. Fixed: the
  install step linked a README anchor that does not exist, now the website's harness list;
  the security answer on an agent's identity says the bridge's keys come with the console's
  served settings under the fingerprint; the one on the console adds that a changed
  fingerprinted value keeps sessions off the bus and that nothing served is a secret; the
  README says the bridge names new bots readably from 0.109.0, with hosts on 0.109.0 or
  later first. The operator guide takes over the JetStream storage note (`max_file_store`)
  from the website's quick start.
- **Mistral Vibe at the basic level (#532, row 18 of #527).** The owner's word of 2026-12-03:
  "OK (1), but we will also need corral support. I will talk to the maintainer." A new guide,
  [adapters/vibe.md](adapters/vibe.md): the MCP server from a `[[mcp_servers]]` block in Vibe's
  `config.toml` (`startup_timeout_sec = 90`, `tool_timeout_sec = 600`, which `plugin.json`
  cannot set), the skill linked into Vibe's skills directory, the NATS login without a bot
  (RT-6.34), an `AGENTS.md` paragraph, and a container while corral does not run Vibe. No turn
  hooks, no push, no permission DMs: a post waits until the agent next looks. The skill's
  no-hooks text names Vibe and keeps each `wait_for_events` call there at 50 s or less (Vibe's
  60 s tool budget), polling after `ask_human`. Tested with Vibe 3.2.0 on the test rig in
  `dev/vibe/` (the spike); the served settings (RT-6.48) are not yet run under Vibe
  ([arc42 §7.2](docs/arc42/07-deployment-view.md#72-environment-differences),
  [#532](https://github.com/dembaca/ai-agent-bus/issues/532)).

- **Rows for the bridge's records across host versions (#566).** Every plain-JSON record
  the bridge writes and a host reads has a fixture its Go writer's test compares byte for
  byte (`-update-bridge-records` rewrites it): the bot record under the hash name, under the
  readable name and once the bot is gone, the bridge's signal, a person's post and reaction,
  the relayed DM, the goal record and a request's answers. The MCP server's rows run each
  through today's reader and those of 0.108.0 and 0.109.0, loaded from the tags, and the
  bridge's signed records through their `attest.verify_*`. All three read every record but
  one: 0.108.0 refuses the bot record under a readable name ("username is not a prefix plus
  the agent"), which a bridge writes from 0.109.0 on. A 0.108.0 host then shows no
  `shown_as` for that agent's posts and resolves neither `@<prefix><name>` nor a DM to that
  name; it still reads the owner, and the posts still count. This entry's head carries the line
  `Needs: hosts on 0.109.0 or later before the bridge makes readable bots, as it does from 0.109.0.`
  Without the tags (CI) the digests of the readers, each covering the function and what it
  reaches, and of the fixtures stand in; CI fails once one changed. Test-only, no behaviour
  change ([records across versions](docs/arc42/08-crosscutting-concepts.md#81-records-across-versions),
  [hosts first](CHANGELOG.md#01100),
  [#566](https://github.com/dembaca/ai-agent-bus/issues/566)).

- **The OpenCode plugin and the pi extension are published on npm (#464, plan row 11;
  ADR-015, the addition of 2026-12-03, point 3).** `.github/workflows/publish.yml` publishes
  `@choirbus/opencode` and `@choirbus/pi` (the scope by the owner's answer of 2026-12-04, bus ask
  n1:ai-agent-bus-dev:8155) on a pushed `v*` tag, in three jobs with their own rights: the tag
  check (`scripts/verify-release-tag.sh`: the name `v<x.y.z>` in the console's pin form, an
  annotated tag named as its ref, SSH-signed by a key of the repository variable
  `RELEASE_SIGNERS`, never a file of the tagged tree, `plugin.json` naming the version, the
  commit on `main`), the pack of exactly that commit with the tarballs' sha256 as its outputs,
  and the publish in the environment `npm-publish`, which the owner approves, of the tarballs
  that match them, through npm's trusted publishing with provenance and no npm token. It has not
  run yet: the owner's setup comes first (the operator guide's *Publishing the packages*). From
  0.110.0 every version comes only from the workflow, with provenance; the one exception is a
  placeholder `0.0.0` of each package that the owner publishes by hand once, with no code and no
  provenance, so npm can take the trusted publisher (the owner's decision of 2026-12-04, bus ask
  n1:ai-agent-bus-dev:8490). The tag check takes `main` only as a full ref name, and no git
  configuration or `GIT_CONFIG_*` variable chooses its verifying program; the pack and publish
  jobs run exact versions of Node, npm and uv. The
  informational `release-tag.yml` is gone; its name check is in the tag check.
  `scripts/pack-packages.sh` takes the repository as a fourth argument (the workflow passes
  GitHub's own, because of the planned rename), writes it into `build-info.json` and each packed
  `package.json` (with the version, without `private`), and refuses one that is not on
  `start.py`'s list; `start.py` fetches the MCP server from that repository, only from its list
  `REPOSITORIES` (today exactly `dembaca/ai-agent-bus`; the rename's PR changes it in that one
  place) and only beside its own commit, and refuses anything else before any uv or git call. A
  package laid out before this change (its `build-info.json` without a repository) starts no
  server; lay it out again. `opencode/package.json` and `pi/package.json` carry the final names
  and a `files` list and stay private. `checks.yml` gets a dry run, `npm pack --dry-run` of both,
  on a pull request that changes them ([RT-6.20 step 1](docs/arc42/06-runtime-view.md#620-opencode-turn-cycle-through-its-plugin),
  [RT-6.27 step 1](docs/arc42/06-runtime-view.md#627-pi-turn-cycle-through-its-extension), RISK-42).

- **The console shows an agent's readable name (#522, plan row 20, ADR-018).** Where the
  operator console names an agent, the agents list, the asks, the panel, the detail and the
  Progress page, it shows the readable name the login service issued in the agent's attest
  record first, with the name it showed before beside it (`<alias> (<name>)` on the Progress
  page) and the NATS name in the title. The console server sends it as `alias` on a card and an
  ask row and as `writtenByAlias` and the estimate's `byAlias` on a goal, "" for none, read by
  the MCP server's strict record reader (only the service's form; a malformed one is dropped,
  the record stands); one that two fresh records name is shown for neither. The browser checks
  the form again. Without one, from an older login service or console server, every view
  shows the agent as before ([RT-6.43 step 11](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)).
- **The console's agents list shows what an agent does, not only online or offline (the
  owner's observation of 2026-12-04: "the agents show only status online or offline").** Every
  presence states the agent's state word since 0.105.0, but the console server passed on the
  presence's `online`. Now a card's state is, the first that holds: `offline` (a bye, or no
  fresh presence), `waiting` (the agent has an ask no trusted human answered yet, from its ask
  record), `working` (the presence's `working` or `bus`), `listening`, `idle`, and `online` for
  a host before 0.105.0, which states no word. The list, its state bar, the panel "At a glance",
  the groups by status, the graph and the agent metrics' `state` label show `waiting` too, in
  amber; idle is neutral. Display only: the state word is the agent's own claim, never used for
  routing or trust. "Waits on you" stays on the row for an ask to the operator. Not shown:
  `silent` (no sign of life), which presence does not carry. The precedence and `listening`'s
  place in it are the coordinator's proposal
  ([ADR-015 point 5](docs/arc42/09-architecture-decisions.md), [RT-6.43 step 11](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)).
- **The STATS go over NATS alone; the stats channel can be deleted (#542, the owner's request
  of 2026-12-03; RT-6.9 steps 2 and 3, RT-6.43 step 7, RT-6.45).** No session joins, posts to or
  reads the stats channel (`agents-stats`) any more, with a Mattermost bot or without and
  whatever plan B piece 13 says: the heartbeat publishes each day's part on NATS
  (`<stats>.<name>`), and the last part goes out before the bus stops, after a signal or a
  parent gone now for a session with a bot too. The exit handler posts nothing; it logs whether
  the last part reached NATS, and a lost one as lost. A host without a NATS link publishes
  nothing. The stats channel no longer makes a session need a bot (the reason "the stats channel
  is on Mattermost" is gone), and a bot no longer looks the channel up to leave it out of its
  guest channels. `CB_MM_STATS_CHANNEL` keeps two meanings: `off` switches the counting off, and
  the login service's import reads the channel by that name. Once every host runs this release
  and `authd dir stats-import` has run once more, an operator deletes the channel (the operator
  guide, *The stats channel*); hosts of 0.108.0 and 0.109.0 against a deleted channel only log
  (their day parts are not cut, and their whole session reaches NATS with its last part).
  `authd dir stats-import` stays in this release and goes in a later one. The bridge copies no
  STATS: its rights test now pins that none of its documented NATS rights reaches a STATS
  subject. The refusal of an old name whose new name nothing on a host reads, `MM_RELEASE_SIGNERS`
  and `MM_RELEASE_URL`, now says "<OLD> is no longer read since 0.106.0, and nothing on a host
  replaces it: remove it" and still stops the start (`config.UNREAD` and the shell lib's
  `CB_ENV_UNREAD`, one set a test holds); every other old name keeps its text.

- **The channel header since #541: `:choirbus:`, the ask mode, the delegation and a console
  link (RT-6.6 step 7).** The owner's own request on the bus of 2026-12-03 10:51: the words
  "Choirbus enabled Channel" and the custom emoji `:choirbus:` are his. The bus line is now
  `:choirbus: [Choirbus enabled Channel](<console link>). Ask mode: <direct|coordinator>,
  Delegation: <none | 👑 of ~<home> until YYYY-MM-DD HH:MMZ>`, both facts always shown; the
  rule text (`plain post → 👑 routes it · …`) is gone. The link leads to the console's Agents
  page grouped by home with this home unfolded (`<console>/?group=home&open=<home>`; the
  console reads both parameters). The agent never sends a link: over the bridge (plan B
  piece 9) the MCP server sends the line without one and the bridge, which accepts only that
  exact form (a link, brackets, parentheses, the words twice or any other text are refused as
  `not_a_bus_line`), inserts the link from its new setting `CB_BRIDGE_CONSOLE_URL`; on the
  direct path the MCP server builds it from its own `CB_SETTINGS_URL`. One address rule on both
  sides, pinned by a shared vector file (`https://`, `http://` only to loopback, the origin
  only); the bridge refuses a bad address at its start, the MCP server logs once and writes no
  link. Each writer looks up the custom emoji (`GET /api/v4/emoji/name/choirbus`) once and then
  at most hourly, found or missing, and writes 🚌 in its place while it is missing; over the
  bridge the holder's server sends its unchanged line again at most hourly so the bridge's mark
  shows. The console applies a header's deep link for that page load only and never stores it.
  The mark proves nothing: the operator uploads the emoji before the bridge starts, or lets
  only admins create emoji. The operator uploads
  the emoji once per Mattermost server (operator guide, chapter 5; the image is the Choirbus logo of the website,
  `docs/assets/choirbus.png`, by the owner's word of 2026-12-04). Both writers replace every older form
  of the line, and a header with an old and a new line gets one.
- **Mixed versions for this release only.** The bridge also accepts the line before #541 and
  writes it unchanged; a bridge before #541 refuses the new line, and the MCP server then sends
  the old form for the same facts, once per change of the line. A holder of 0.108.0 or 0.109.0
  adds its old line beside the new one until the next holder of this version removes both. The
  next release drops the old forms (the bridge's old pattern and the MCP server's fallback).

- **A channel's owner adds a person by username (#527 row 14, the owner's decision 7;
  RT-6.40 step 5).** `authd dir members add|rm <channel> <name>…` takes Mattermost
  usernames; `--sub` makes the words after it Keycloak ids, and the two mix in one call. The
  members `PATCH` takes `add_names` and `remove_names` beside `add` and `remove`; the login
  service checks the owner and the revision first, then each name's form (ASCII only), then
  resolves it by the strict reader of the account index, and stores the `sub`, never the name.
  A password account's claim no administrator confirmed resolves to nobody. One refused name
  refuses the call with a 422 that lists every refused name and its reason (no account, moving
  between identities, not confirmed, no member, no username), and nothing changes; at most 100
  names a call. The answer names each name with the `sub` it resolved to, the log keeps both. A
  name that moves on later leaves the membership with the old `sub`, removed with `--sub`. A
  call with nothing to add or remove is now refused by the service too (400), and so is one
  that both adds and removes one identity, by names, by subs or one of each (400, before only
  the removal held). A refused name is echoed and logged quoted, escaped and cut to about 70
  characters. A name resolves to whoever last proved it on the bus, so a name Mattermost gave to
  someone else resolves to its earlier holder until one of them logs in. The operator
  guide's chapter on adding a person by username is written.

- **The bridge's release record names the withdrawn releases (#426 point 5, #527 row 12).** The
  operator sets `CB_BRIDGE_RELEASE_WITHDRAWN` to the versions of the CHANGELOG's `Withdrawn:`
  lines, comma-separated `v<x.y.z>`, and the bridge signs them as the record's `withdrawn` claim:
  in version order, a version named twice counted once, at most 16, never `latest`, never the
  record's own version or a newer one, and only beside a concrete `CB_BRIDGE_RELEASE_VERSION` with
  the release signers and the signing key. A list it refuses (an empty entry, another form, 17
  versions, its own or a newer version, `latest` or no version, the signers or the key missing)
  stops the bridge's start with the reason in its log, and the bridge relays nothing until it is
  fixed; unset, the record is byte for byte as before. `CB_BRIDGE_RELEASE_VERSION` is now bounded
  as the hosts read it too, at most six digits a number. A host on a listed version shows `this host's <version>
  is withdrawn` in `bus_info` and the turn-end banner and does nothing else: no stop, no install,
  no gate. Hosts of 0.108.0 and 0.109.0 read the claim already, so it needs nothing first. The
  console's version pin does not read the list: withdrawing a release means moving the pin too.
  The operator guide gains the withdrawn list and the rotation of the release keys, and the
  decision on updates from a signed release (ADR-011) now points to the console's built check
  ([RT-6.30 step 2](docs/arc42/06-runtime-view.md#630-which-release-is-out-and-what-it-needs),
  [RT-6.48 step 5](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)).
- **The old release names leave the docs (#426 point 3, #527 row 13).** `CB_RELEASE_SIGNERS`
  and `CB_RELEASE_URL`, read by nothing since 0.106.0, are gone from the docs and from
  CLAUDE.md's release procedure, which now says why every tag is signed: the console checks a
  pinned tag's signature against `CB_CONSOLE_RELEASE_SIGNERS_FILE`, and no host checks one. Their
  old names `MM_RELEASE_SIGNERS` and `MM_RELEASE_URL` stay refused at the start; nothing changes
  for a host.
- **The login command `/ai-agent-bus:login` (#511, #527 row 9).** A Claude Code plugin command
  (`commands/login.md`, the plugin's first) runs the new `bin/mm-agent-login.sh`: the session's
  NATS login state (a token held, waiting for the device login or for the human's approval by
  direct message, cooling down, failed, under way, none) with its reason, a waiting approval's
  link and code and how long they are good for, and when a new approval can start; with
  `again` a new approval now instead of at the next reconnect, never while one waits, a token is
  held or the cooldown runs, at most four an hour. It prints only those named fields. The same
  state is `bus_info.login` in every branch, for OpenCode and pi too, and the hook API serves it
  as `GET /v1/login/state` and `POST /v1/login/again`. After a declined approval the cooldown
  grows with each decline in a row, 1, 5, 15, then 60 minutes, kept in the host's cooldown mark
  (`<deadline> <why> declines=<n>`; a mark without the count still reads) across restarts; an
  expiry, a refusal or a failure keep 1 minute, an approval resets the count. The server refuses
  every tool call, shell post, file and status label that carries the waiting approval's code or
  link, in any case, with separators, percent-encoded or without the scheme, with a fixed text
  that repeats neither. `bus_info`'s reason now says when the bus waits for the MCP handshake, a
  home left out of `CB_NATS_HOMES` and a home the login service did not grant (no membership),
  instead of `bot token required`; without a bot `on_bus` is true only once the NATS name is
  there, as the hook API's gate reads it ([RT-6.34 steps 9 to 11](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)).
- **The bus's own refusals read whole in a tool's error line (#408).** The line hid the whole
  message as soon as it named a secret: `MM_REG_SECRET is required for session_start` reached a
  session as "details hidden", which cost one session an hour. Now a refusal the bus writes itself
  (`BusError`: a literal or a template of named constants, checked at every raise site by a test)
  is shown as written: that message, `bot token required (… session_start or CB_MM_BOT_TOKEN)`,
  the registrar's other settings, the `pass channel_id` refusals and the NATS port's not-found
  answers (`get_thread`'s `the post is not in this session's NATS memory`, hidden before for the
  word `session`). Any other text keeps the old word gate, grown by `passw`, `passcode`, `cred`, `enroll`, `priv`, `kennwort`, `geheim`,
  `schlüssel`, `pass`, `pw`, `pin`, `otp`, `psk` (the last five as words of their own) and matched
  inside a word (`--password`, `oauth`, `unauthorized`); a text without such a word loses every
  credential-shaped value in place (`secret_scan`: key blocks, JWTs, NKey seeds, cloud and API
  tokens, Bearer or Basic credentials, a URL's userinfo, `curl -u`, `-p`, long key-like runs that
  are no id). `attach`'s file scan (the outbox, #521) moved onto the same module
  (`secret_lines`, refused by line number), with #521's patterns and tests; a `git` remote's
  userinfo passes there.
- **The install decision for 0.110.0, decided by the owner (#527, #540).** An addition to the
  console's decision (ADR-015): the console serves a person's settings, read-only and public,
  fetched at the MCP server's first start from the console's address alone; six values are
  fingerprinted (SHA-256 over a canonical form), the operator hands the fingerprint out by
  another way, the first start shows it beside the computed one, and a rotation accepts two;
  OpenCode and pi as npm packages, published only by the workflow on the signed tag through
  trusted publishing, and the MCP server by `uvx` from the release's commit; a signature check
  where the administrator pins the version, in 0.110.0 in the console's served settings, none
  on a host (ADR-011 gets a pointer to what holds now); a withdrawn release as a claim of the
  bridge's signed release record; the trust list not served; an operator guide. Two new risks
  (RISK-41, RISK-42). Not built yet: each part takes the full way (hook trust, release and
  signing).

- **Docs: the crown's amendment (ADR-007 amendment 2, #539), decided by the owner; built in this release (below).**
  A coordinator started as a channel keeps the crown while idle as long as its channel is
  confirmed and its push works; one that takes up no post meant for it loses it as today. Every
  move of the crown that is no handover will post one line in the home, which no server acts on;
  `coordinator("release", to=<agent>)` names the next holder, and without a name a pending `take`
  comes first, then the previous holder if it is reachable, otherwise the election. The build
  starts with a test of why confirmed, listening holders lost the crown on 2026-12-02 and 03.

- **A listening coordinator keeps the crown over NATS (#539, ADR-007 amendment 2 point 1).** A
  coordinator idle as a confirmed channel session lost the crown in a home over NATS when the NATS
  view was unknown for a moment (a reconnect, its own presence echo late, a claimant without its
  login record) or when its heartbeat woke late, and the crown log showed `lapsed` and `gained`
  lines on a half-hour and six-minute rhythm. Now an unknown view keeps such a holder's crown for
  at most one crown lease, so a server cut off from NATS still lets it go (a holder in a turn keeps
  the rule as before); a mirror that ran out while the view still says so is armed again without a new
  `gained` line unless another agent held it between; the bound counts from the holder's own last
  presence echo, and its own yield or release ends the exception at once. A channel push that
  fails, or a connection that ends, ends the channel's confirmation (the session shows 💤 and,
  holding the crown, loses it after one lease) until the session confirms the new check the
  pusher then sends; the old code confirms nothing. The claim renewal after 23 h still rotates the
  crown (RT-6.38 step 1), as the decided amendment says.

- **The console in the company colours, colour only (#547).** A navy page in dark, a
  periwinkle accent in dark and cobalt in light, cobalt buttons, coral asks, blue work, green
  done, amber in check; the logo's tile is a lighter navy so it shows on the dark bar. Every
  colour is now a token in `console/web/src/app.css`, the Progress steps' and the asks' new
  badge's included. No element moved: a box map of every element on Agents, Asks, Progress,
  Stats and the agent drawer, in both themes, is the same before and after. Text contrast
  stays at WCAG AA (4.5:1 or more); work blue and done green are a touch darker in light, work
  blue lighter in dark, than the requested values, same hue, for that.

- **An operator guide, from nothing to a bus a person can join (#527, #544).**
  `docs/operator-guide.md` walks through NATS (TLS first, JetStream, the auth callout, the
  static keys and the operator's own user), Keycloak, the login service, Mattermost, the bridge
  (its buckets, consumers, signing key, records address and slash commands), the channel
  directory, the console, adding a person, what to hand a person, checking it works and
  updating; it links the arc42 sections for behaviour. `services/bridge/README.md` is new: what
  the bridge does, its settings, its NATS user's rights, how it starts. Three chapters stay
  headings until 0.110.0 builds them (adding a person by username, served settings and the
  fingerprint hand-out, the version pin), and sizing figures and minimum versions are not
  written, for want of a source.

- **The console serves a person's settings (plan row 6, the console's side; RT-6.48).**
  `GET /settings/v1` is the console's first route without a login: read-only, from memory,
  `{"form": 1, "settings": {…}, "pin": …}` under the host's own names, each value from a
  console setting of its own (`CB_CONSOLE_SERVE_*`, eleven, checked at the start), no CORS
  header, `Cache-Control: no-store`. Its rate bound is its own, apart from the login's: 300 a
  minute in all, and 20 a minute per client behind a proxy listed in the new
  `CB_CONSOLE_TRUSTED_PROXIES`, the client found as the bridge finds it; over it a `429` with
  `Retry-After`. The version pin (`CB_CONSOLE_PIN_TAG`, `CB_CONSOLE_PIN_COMMIT`) is served only
  when the tag object (`CB_CONSOLE_PIN_TAG_FILE`) verifies at the start against the release keys
  (`CB_CONSOLE_RELEASE_SIGNERS_FILE`), as `git verify-tag` would, in Python, `ssh-ed25519` and
  security keys alike; otherwise `"pin": null` with one fixed reason, also named by `/healthz`,
  which now answers `ok` and a `pin:` line. The new operator command
  `console-settings-fingerprint <console address>` prints the six fingerprinted values and
  their fingerprint, whose canonical form is the MCP package's (`served.py`), and says they
  prove nothing until compared with the services. The operator guide's two chapters on the
  hand-out and the pin are written. The host's side (the fetch at start and the comparison)
  comes with its own build.
- **The host takes its settings from the console when the fingerprint matches (RT-6.48 steps
  8 to 14; ADR-015, the addition of 2026-12-03, plan row 7).** Two new settings: `CB_SETTINGS_URL`,
  the console's address (`https://` only), and `CB_SETTINGS_FINGERPRINT`, the fingerprint the
  operator handed out, or two comma-separated during a rotation. With them the MCP server
  fetches `<address>/settings/v1` once at its start, never during a session, computes the
  fingerprint over the six values as served and, on a match, fills the names not set by hand; a
  value set by hand wins and never hides a mismatch. On a mismatch, with none given, with an
  answer that is malformed or holds a blank, backslash, control or format character, or with no
  answer and no cache, the session stays off the bus: no chat client, NATS, login or release
  check starts, `bus_info` and the session start's line say why, and the reason shows the
  computed and the given fingerprint and that the computed one is never copied into
  `CB_SETTINGS_FINGERPRINT`. The answer is cached in the login's file store and read only when
  the console does not answer, only for the same address, and checked like a fresh one; under
  corral the cache keeps only the six values under the fingerprint (the owner's decision of
  2026-12-03, bus ask n1:ai-agent-bus-dev:7836). `bus_info` gains `settings` (source, console, computed, given, which of the
  six differ, which of the five others changed since the last start, the pin beside the
  running version, the reason); the pin informs and blocks nothing. The console's value rule and
  its escaping moved into the shared `served.py`, and the console's address now has no case in
  its host. Without `CB_SETTINGS_URL` nothing changes. The `bin/` scripts' own Mattermost paths
  for a bot handed in by hand still read their values from the shell. The fetch's worker stops at
  the deadline on its own, and a store another user owns is refused (#553 follow-up).

- **Every move of the crown is told, and `release` names whom it hands to (#539, ADR-007
  amendment 2 points 2 and 3).** When the crown comes to an agent without a `take` of its own or a
  `HANDOVER` naming it (an election, a lapsed holder, a self-yield, the claim order, the 23 h
  claim renewal), its server posts one fyi line in the home, `👑 moved from <old> to <new>: <why>`
  (props kind `crown_moved` with `from`, `to`, `why`: `lapsed`, `silent`, `idle`, `yielded`,
  `claim order`), which mentions neither agent, and gives its agent an event `crown_moved`
  (`to_me: true`). The old holder's server gives its agent the same event (`to_me: false`) and
  posts nothing; its own `release` or step aside is no move. A takeover already announced by
  `crown_taken` posts no second line. The line is told, never believed: such a post is quiet (no
  push, no digest) and no server acts on it; each event comes from the server's own view.
  `coordinator("release", to=<agent>)` hands to that agent; without `to` the earliest pending
  `take` comes first, then the agent the crown moved from (this server's own record), if it is a
  reachable member of the home that stands for the crown, otherwise the claim order or the
  election. The answer names the agent, except in a Mattermost home with more than one take
  pending, where it says the crown goes to the election. A handover and a hand-back are no move:
  nothing is told, also by an agent first for a moment before it steps aside, and the agent that
  handed the crown back is no previous holder to return it to. The agent handed back to takes it
  on its own: over NATS its server marks a take when the release's recorded handover comes from
  the agent its record says the crown moved to; in a Mattermost home the releasing status shows
  `handed to <agent> until HH:MM:SSZ` for one heartbeat and a crown beat (360 s by default), its
  server, ticking every crown beat for 30 min after the move, takes it on that mark only from that
  agent, and the peers leave a free crown to it only for the mark's first crown beat (only when
  that status is the holder's they saw last). A presence label holding the words `handed to` is dropped, as
  one holding `take pending` already was.

- **The OpenCode plugin and the pi extension as packages, without a checkout (#464, plan row 10;
  not published yet).** `scripts/pack-packages.sh <commit> <version> <out dir>` lays out both
  from a commit's own files, with the bus skill, `start.py`, `build-info.json` (the commit and the
  version), `pins.txt` (the commit's `uv.lock`, no dev group, with hashes) and `build-pins.txt`
  (what the builds need, with hashes); nothing commits them, and a directory inside a checkout is
  never a package. A plugin or extension whose directory carries them starts the MCP server as
  `<python> -I <package>/start.py <commit> …`, the interpreter from `uv python find --system`
  (never a virtual environment of the workspace):
  by the owner's decision of 2026-12-03 (bus ask n1:ai-agent-bus-dev:8036) `start.py` makes an
  environment of its own per commit in `~/.cache/ai-agent-bus/venvs/<commit>`, the dependencies
  with `uv pip install --require-hashes`, every build with `--require-build-hashes`, the server
  itself with `--no-deps` from `git+https://github.com/dembaca/ai-agent-bus@<commit>`, and a
  marker written last; a later start reuses it only on that marker. Every uv call gets
  `--no-config`, and every `UV_*` variable but the cache, the Python directory and network settings
  is emptied for the server and dropped for its uv calls.
  `uvx`, first planned, checks no hashes and binds no build backend (measured), and without pins
  19 of 42 packages floated. With the option `root` or `CB_AGENT_BUS_ROOT` naming a checkout, or
  without `build-info.json`, everything is as before; a checkout's server gets `CB_RUNNING_COMMIT`
  empty. The commit counts only as exactly 40 lower-case hex digits from the package's own file; a
  refused build-info, missing or unhashed pins, or `uv` or `git` not on `PATH` add no server and
  say why. The server's wheel carries the skill and its commit's `uv.lock`: it reads the skill only
  from its own package, takes its version from the installed package without a checkout, and,
  before any third-party import, refuses to start when an installed distribution is missing, not
  in the lock or at another version, when its wheel has no lock, or when the package's commit is
  not the installed one or none is known; `bus_info`'s pin compares tag and commit when the package names the
  commit. Needs uv 0.13.0 or later. The `bin/` scripts are not in the packages. The site and
  README still describe the checkout install: no package is published until the publishing
  workflow (plan row 11).
- **The bridge knows its own readable bots after a restart (#525, #527 row 19, RT-6.44 steps 3
  and 8).** This ends the limit 0.109.0 named: a readable bot whose agent's records left the
  presence stream (it keeps 24 h) before a restart stayed unswept, since the sweep knew a readable
  bot only by the alias in the bridge's memory. The bridge now keeps the readable usernames it
  makes bots under, and those it finds under the fresh alias (so the bots made before are learnt
  at their next use), in its bucket `BUS_BRIDGE` as `u.<NATS name>`: a JSON list of at most 8,
  newest last, the oldest dropped. The sweep takes a bot as its own by the mark and one of the
  hash name, the alias in memory or a username in that list; a readable bot with the same mark
  that is in neither, another bridge's for one, is never swept by this bridge. A list that cannot
  be read or holds a bad value is logged by its key, never its value, and that bot waits for the
  next pass. No new NATS right.
- **Docs: a real installation's home names leave the tree (#576), and the cutover's NATS
  name in the keyless host-managed session (RT-6.18 step 13, from #417).** The test fixtures
  and running docs name the two homes of one installation they showed as the made-up
  `team-a` and `team-b`, as the login's example message does since #575; a reference to
  the lab's infrastructure repository names no path. The ADR history and released entries
  here keep a decision's wording and replace only the name with a neutral term ("a lab
  home", "the lab's infrastructure repository"); an example there takes a made-up name.
  The keyless session's runtime scenario no longer promises a new NATS name at every start:
  a session without a bot keeps its key by default (`CB_LOGIN_NKEY=host`, #412) and its own
  part of the name per harness session, so a restart or `--resume` keeps the name, and a
  second server of the same session running at the same time gets a name of its own
  ([RT-6.18 step 13](docs/arc42/06-runtime-view.md#618-keyless-host-managed-session)). No
  behaviour change.

### Breaking

- **`stats_report` is removed; the console's Stats page replaces it (the owner's answer of
  2026-12-04, #542, #567).** The MCP tool read the stats channel, which no session posts to any more,
  and an agent's NATS credential holds no reader on the `STATS` stream (the owner's decision of
  2026-11-28, #244). Its name leaves the counted tool names (`stats.TOOL_NAMES`): an older line's
  count for it is ignored like any unknown tool. The OpenCode plugin and the pi extension need no
  change.
- **No session posts STATS to Mattermost** (#542, #567): with a bot or without, whatever plan B
  piece 13 says, the stats channel gets no day part and no last part; whoever read them there reads
  the console's Stats page. A host without a NATS link counts but publishes nothing: its STATS
  reached the chat alone before.
- **The login service's members `PATCH` refuses a call that adds and removes one identity**
  (#527 row 14): 400, where before the removal held; a call with nothing to add or remove is
  refused with 400 too.
- **The console's `choirbus_bus_agents` gauge counts an agent under what it does**: `working`,
  `waiting`, `listening` or `idle` instead of `online`, which stays only for a host before
  0.105.0, so a dashboard on `state="online"` counts those alone.
- **The login asks you to type the code (the owner's go of 2026-12-04).** Approving the bus's
  login now means: open the link, log in, and type the code shown at your own machine. Every
  place that hands out the link (the browser the MCP server opens, its stderr line, the terminal
  line of Claude Code, OpenCode and pi, `bus_info`'s `login`, `GET /v1/login` and
  `GET /v1/login/state`, `/ai-agent-bus:login`, the direct message) gives Keycloak's plain
  `verification_uri` with the code, never `verification_uri_complete`; so does `authd dir`. A walk
  on the development stack found that stock Keycloak 26.4.2, opened with the complete link, skips
  its code page, so the texts' "the page shows the code, approve only if it matches" never
  happened. With the plain link Keycloak asks for the code, and a link someone else sends cannot
  be approved without the code only your machine shows: the device flow's own defence against
  phishing, now real. A device answer without the plain link (none, or one with a query or the
  code in it) or without a well-formed code is refused, never answered with the complete one. The
  outbound check still refuses the code in every spelling, the plain link as Keycloak gives it
  and a complete link a model builds; other spellings of the plain link (`:443`, `//`, `/./`)
  still pass it (#586). `dev/compose/approve.py` takes `--code` and, like
  `play_human` of the Keycloak tests, asks for HTML as a browser does: Keycloak answers a POST
  to its code page without `Accept: text/html` as a client's device request (`invalid_client`).
  The development stack's `dir.sh`, `smoke.py`, `opencode-469.sh` and the Vibe probe pass the code
  ([the host's login, steps 3, 4 and 11 (RT-6.34)](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)).

### Fixed

- **The login notice says who can approve.** The notice at the machine, the direct message with
  the approval link and the docs said whoever approves a login becomes the agent's owner. The
  code never did that: only the agent's own human can approve, and anyone else's approval is
  refused and revoked (`login.py`'s person check). The texts now say so, and tell the human to
  approve only a login they just started themselves, since one started elsewhere would run in
  their name ([the host's login, steps 4 and 5 (RT-6.34)](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)).
- **The login's failure reads whole again.** The word gate of a tool's error line took
  "Keycloak" for a key, so every login error naming it ("Keycloak's discovery document not
  read (ConnectError)", "Keycloak not reachable") showed as `LoginError (details hidden: the
  message may carry a credential)` in `bus_info`'s `login`. The gate now reads past the name
  (`key(?!cloak)`); a key, a secret or a token beside it still hides the line, and a
  credential-shaped value is still redacted.
- **Docs: the state of a login that failed at the start.** Keycloak not reachable at the start
  reads `cooling` with its cause for 60 s, then `error`, on purpose: any failure cools down, so
  neither `again` nor the next reconnect hammers Keycloak. The quick start and the runtime view
  said `error` alone; they now say so
  ([steps 3 and 9 (RT-6.34)](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)).
- **Docs: a console behind a private CA needs `SSL_CERT_FILE`.** The host fetches its served
  settings with the trust store `SSL_CERT_FILE` (or `SSL_CERT_DIR`) names, else the default one;
  the quick start's third step and the operator guide's hand-out now say so beside
  `CB_NATS_CA_FILE`.

- **A closed console tab frees its stream slot at once (#367).** The console's server noticed a
  browser gone from its fleet stream only when a write failed, at the next keep-alive beat (15 s)
  or later, and until then the stream counted against its session's cap of four: a few reloads
  got the next page's stream a 429. The stream now also watches its connection, so a closed or
  reloaded tab ends it at once, and a browser gone before the first event (a reset, a stalled
  write) no longer leaves its stream counted ([the console on the bus, step 4 (RT-6.43)](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)).

- **The login service's JetStream user may answer flow control (#370).** The ordered consumer
  of the bye watch (`Manager.WatchByes`) answers the server's flow-control messages on
  `$JS.FC.PRESENCE.<consumer>.<id>`, a right the example configuration did not grant: in the
  lab the server logged a `Publish Violation` there every few seconds after a burst of
  presence messages and the consumer stalled (departed agents' consumers were removed late).
  The key listings of the channel directory and of the theft notices are ordered consumers
  too: without the right, `kv.Keys` on a large bucket returned a silently short listing
  (16,056 of 30,000 keys, with no error), so the directory's pending listing could be
  incomplete. A server running `services/auth/nats-server.example.conf` gets the rights with
  this release: `"$JS.FC.PRESENCE.*.*"`, `"$JS.FC.KV_BUS_DIRECTORY.*.*"` (or the name of the
  directory bucket in its place) and `"$JS.FC.KV_BUS_NOTICES.*.*"` on that user, each beside
  its form under the server's feature flag `js_ack_fc_v2` (`"$JS.FC.*.*.<stream>.*.*"`, the
  domain and the account hash in front), which is granted ahead of a server default that has
  not arrived yet (off in nats-server 2.15); nothing wider. An operator with a configuration
  of their own adds them. Without them the bye watch keeps stalling as before. The example's
  tests pin that no other user may publish any `$JS.FC.` subject and run real ordered
  consumers through more than a MiB with and without `js_ack_fc_v2`. No other user needs
  one: the agents', the persons', the bridge's and the metrics service's consumers are made
  without flow control.

- **Tests and CI: the older-host proof on Python 3.11, and the test rig's stand-in login.**
  The older readers' digest (`mcp/tests/older_hosts.py`) hashed `ast.dump`, whose text
  differs between Python versions (3.12 added `type_params`, 3.13 leaves out empty fields),
  so the proof made on 3.13 failed the 3.11 job. It now hashes a canonical text of its own
  (node types and sorted fields, empty ones left out), the same on 3.11 to 3.14; the
  readers were proven again with the tags' own code. Every MCP test job (also the 3.11
  one) fetches the tags `v0.108.0` and `v0.109.0`, so CI runs the older hosts' own readers,
  and a test shows that an edited reader still fails the guard. The test rig's
  `FakeLogin` lacked `carries` (#556's outbound check), so every full-nats scenario failed;
  it now has every member of `login.Running`, with `carries` the real check for a grant it
  holds (none in the rig's runs), and a rig test keeps it in step with `login.Running` and
  shows the server refusing a post with a waiting grant's link or code. The rig's Mattermost
  stub answers the channel header's lookup of the custom emoji `:choirbus:` (#541), which
  every run reported as an unknown call. No behaviour change.

## 0.109.0

Needs: bridge on this release before the login service.

**The release of readable agent names:** the login service issues an agent's readable name in the old registrar's scheme `<owner>-<project>-<short>`, shown beside the NATS name (which stays addressable) in the roster, `bus_info` and the status line, and the bridge's new agent bots carry it (#413, #523, #524); the bridge of this release goes in before the login service of this release, since an older bridge refuses every attestation record the new one writes. `attach` sends a binary file by its plain name from the session's own outbox, credential-scanned and removed after the read (#474, #521). The console renders an ask's Markdown inert, the decision's wording plain text as written (#519, #533, #534, #535, #537), starts its login over once instead of showing an error page (#526, #536), and shows agent names whole unless `CB_CONSOLE_NAME_PREFIXES` names the prefixes to strip (#467), so the lab's console shows whole names until that is set there. A person's file reaches a session without a bot also by the history and the catch-up (#528, #529); in the lab, plan B piece 15 and the bridge's file copies switch on once every host on a home runs 0.108.0 or later. A post read back is judged by the attestation that covered its time (#438), a reaction on a post the session never saw goes into that post's channel or is refused (#470), `list_recent` without a bot keeps a post's reactions, replies and files (#503), the sweep removes every per-bot state file of a gone bot (#327), and the bridge warns before Mattermost's team limit stops new agent bots (#505). **Known limit:** a readable bot whose agent's records left the stream before a bridge restart is never swept; it stays until its agent returns or an admin disables it ([#525](https://github.com/dembaca/ai-agent-bus/issues/525), for 0.110.0). Docs: the post map's age by a raw stream update (#476 follow-up). Test-only: the real-server hello test states its project word (#531). Development: the dev stack shows membership and the peer label end to end, smoke row 10 at 33 checks (#500).

### Added

- **Binary attachments by a plain name from the server's outbox (#474, RT-6.33, ADR-012
  amended by the owner on 2026-12-02).** The `attach` tool takes exactly one of `text` (as
  before, at most 100 KB) or `path`: a **plain file name in this session's outbox**, never a
  path — `<workspace>/.mm-outbox/<session>.<random>/`, a fresh directory the server makes
  itself at the first use (mode 0700, never adopted: opened `O_DIRECTORY|O_NOFOLLOW` and
  proven a directory of this uid and empty, with a `.gitignore` holding `*` so no copied file
  is picked up by a `git add -A`; the stale siblings of the session are emptied at the next
  start). The agent's own shell copies the file there, and the server reads only what the
  shell put there: with corral the sandbox bounds what can be attached; without corral the
  reach is that of the agent's shell, the same as `mm-agent-post.sh --file` today — a read
  deny rule or an ignore file does not bind `cp`, and the credential scan is the only guard
  on content. The open is `O_NONBLOCK|O_NOFOLLOW`
  relative to the held descriptor, fstat decides before a byte is read (a regular file within
  10 MiB, `st_nlink == 1`, the link hurdle), the deny list — the state directory, the login
  store, the key store's overflow — is a best-effort identity check before it (a hardlink of
  the server's own state is named as such), while the outbox holds more than 10 files or
  50 MiB nothing is attached from it, and a text file that holds what looks like a credential
  is refused by line number (the server's own keyword list tuned to assignments, plus JSON
  keys, key blocks, bare JWTs, AWS/GitHub/Slack tokens, `.netrc`; a line too long to scan is
  refused, not passed; a binary is judged by its magic bytes only). The file is removed after
  the read and after every refusal: nothing lingers. No refusal names a way around a rule;
  the tool's answer carries the outbox and the size of what was attached. The four security
  reads of the first approach (a confined agent-named path) found a new layer each and it was
  dropped: the outbox is the owner's decision (the ask of n1:ai-agent-bus-dev:6684).

- **The bridge's new agent bots carry the readable name (#413, RT-6.44 step 3, ADR-018, the owner's
  decision 4).** A bot the bridge makes while the agent's fresh attestation states a readable name
  is `<CB_BRIDGE_MM_BOT_PREFIX><readable name>` — recognisable at a glance in Mattermost — while the
  description's mark and the status's link tag stay keyed to the NATS name. **New bots only:**
  today's hash-named bots are never renamed and never re-enabled once the record names a readable
  name; a new bot is made under the readable form and the hash one is left to the sweep's keep.
  The bridge's attestation decode knows the record's `alias` field (without it every record of the
  new login service would be refused), a malformed one ignored with the record standing; the attest
  reader runs whenever the agent bots are on, and no new bot is made before the agent's record is
  known (the bridge bot posts meanwhile). The sweep takes a readable bot as the hash one (the mark
  names the agent, and only a username of that agent's own forms — the hash name or the alias its
  records state (the newest kept one, expiry aside: the record lives fifteen minutes, the sweep
  acts after the keep) — counts as the bridge's, a stranger's never), and a reaction of an agent under
  either form is removed after a restart. A re-formed readable name leaves the earlier readable bot
  unswept until the record states its alias again or an admin disables it — the mark's rule.
  Deploy the bridge of this release before the login service of this release: a bridge
  from before refuses every attestation record the new login service writes (its strict
  decode does not know the `alias` field). A restart ends the sweep's tolerance for a
  readable bot whose agent's records left the stream before it (the bridge's memory keeps
  24 h, the keep counts from each start; [#525](https://github.com/dembaca/ai-agent-bus/issues/525),
  for 0.110.0): such a bot stays until its agent returns or an admin disables it.
- **The login service issues an agent's readable name (#413, RT-6.37 step 8, RT-6.41 steps 1 and 3, ADR-018,
  the owner's six decisions).** In the old registrar's scheme `<owner>-<project>-<short>`: the project word a
  new hello field (`project`, one lower-case word, dropped when it does not fit, never a refusal), the short
  part the first characters of the NATS name — sticky, so a resumed session keeps it (the service takes the
  agent's own previous record's alias verbatim), and lengthened while a live agent's alias or a known chat
  account's name holds the formed one. The record carries it (`alias`, beside `home`); the MCP resolves the
  bare name and the bridge's bot of it (`<prefix><readable name>`) only from fresh agents' records, never
  from what a presence states, and two records naming one resolve to nobody. The bridge's bot records accept
  the readable form of the username (new bots carry it with the release). The roster, `bus_info` and the
  status line show it beside the NATS name (`MM_AGENT_ALIAS` in the endpoint file), which stays addressable.
  The alias is an improvement, never a gate: a failed read issues none, and no login fails over it.
  **The project word is readable by everyone who reads the records** — it is the workspace's
  directory name by default, so a directory named after a customer shows there; `CB_AGENT_PROJECT`
  lets the human or the host state another word, or empty for none — host-stated, unverified: the
  service checks only the form — and the alias keeps the previous name only while the word this
  hello states is the one it was formed with. The scan runs under one
  lock with the record's publish (two concurrent logins cannot take one name), on a budget of its
  own (a slow stream costs the alias, never the login), and the records age with the stream, so the
  picture can differ after a day.
- **The bridge warns before Mattermost's team limit stops new agent bots (#505).** A Mattermost team stops
  at `MaxUsersPerTeam` (default 50) active members, and the bridge makes a bot per agent: at the limit
  no new bot could join and every history read of that agent failed with no cause in sight (the dev
  stack met it). The bridge now reads the team's active members and the limit at the start and every
  ten minutes and logs a warning from 80 % and an error from 95 % (once an hour while it stays,
  at once on a rise), naming the limit and `CB_BRIDGE_MM_BOT_KEEP`; `/healthz` names it too, as
  `team 42 of 50 active members (84 %)`, never as a 503. A bot refused a place says so
  (the team is full, with the numbers) instead of failing on a missing team member two calls later, and
  a later read inside the backoff names the first failure. A disabled bot frees its place (the lab: limit
  200, 71 active of 656 members), so the limit and the keep are a sizing pair (RT-6.44 step 8, RT-7).
  The lab's 40 active bots of the old registrar are no one's to sweep but its operator's.
- **The console renders an ask's Markdown, inert (#519, RT-6.43 step 6, ADR-015's addition of
  2026-12-03).** The unfolded ask card renders context, recommendation and where as Markdown:
  paragraphs with the ask's line breaks, lists with nesting and their written numbers, fenced code
  blocks kept verbatim with their info string shown, bold, inline code and links; the detail view's
  ask block shows the need's bold, code and links on its one line. Headings, block quotes and
  italics stay literal text. **The decision's wording, which an approval counts for, stays plain
  text exactly as written.** The ask is the agent's text, so it is untrusted: a small renderer in
  the browser app turns it straight into React nodes, with no new dependency and no HTML parsed (a
  tag stays escaped text). Nothing written in an ask vanishes but its markup (the set is named in
  the ADR). A link is an anchor only for an `https://` target made of printable ASCII alone (no
  space, control, invisible or other non-ASCII character, no backslash) whose host is letters,
  digits, hyphens and dots with a letter in it, or a dotted-quad IPv4 address, with an optional port
  up to 65535 (no userinfo `@`, no `%`; `https://localhost` and `127.0.0.1` pass). The anchor prints
  its full target in parentheses after its label, carries it as its title and opens in a new tab
  (`noopener noreferrer`); invisible and direction characters are dropped from the label, and label
  and target are isolated from each other. Every other link (`http:`, `javascript:`, `data:`,
  relative, `//host`) and every image show their whole source as text (`[label](target)`,
  `![alt](src)`), so a target is never hidden and no image loads. The list rows and the start page
  keep the need as plain text.

### Fixed

- **The login service waits for its work after an answer without a data race (#523, #543).**
  It counted each callout request and each record write after an answer in a
  `sync.WaitGroup` that its end, and the tests, waited on while new requests still added to
  it, a misuse the race detector reported in the auth job. A counter of its own now does
  that, and the tests wait for it before they read the records.
- **The console's short agent names come from a setting, not from one lab's bot names (#467).** The
  agent list stripped three fixed prefixes, one lab's registrar names. It now strips the prefixes in
  `CB_CONSOLE_NAME_PREFIXES` (comma-separated, the longest first); unset, names are shown whole. An
  installation that wants the short names sets its own bot prefixes there; the lab's console shows
  whole names until it does.
- **Console follow-ups to #534 and #526.** Bold's flanking test reads an emoji beside a `**` as
  one character, so `a**😀**` stays text as in CommonMark; the test that mirrors the server's
  `_CARD_CONTROL` fails on any class content it does not parse; ADR-015 names that a planted
  `choirbus_logins` id can cost a browser's pending logins one restart, never a foreign session.
- **The console's login starts over once instead of showing an error page (#526, RT-6.43
  step 1).** An idle tab's poll after a session ended walked to Keycloak, and a person who
  signed in more than ten minutes later met a login state the console no longer held; two tabs
  overwrote each other's flow cookie. A state now lives 30 minutes and is single-use, each login
  has a cookie of its own on `/callback` (at most four per browser), and what a fresh login
  fixes (an unknown or expired state, a missing or foreign flow cookie, no code) restarts the
  login once; a refused code, Keycloak's `error`, a missing operators group and a server fault
  show a plain page with a "Sign in again" link. The browser app goes to `/login` once per page
  load, sends nothing more after a 401, and a hidden tab waits until it is shown.
- **The console's ask Markdown: bold by CommonMark's flanking rule, the label filter on the server's set
  (#534, RT-6.43 step 6, ADR-015's addition of 2026-12-03).** A `**` opens bold only when
  left-flanking and closes it only when right-flanking, so `rm logs/** but keep data/**` and
  `2 ** 10` stay text, while `x**y**z` still bolds the `y`. A link's label drops at least the
  server's set for card texts (`natsbus._CARD_CONTROL`, mirrored in the renderer and compared by a
  test) and the format characters U+180B to U+180F, U+FFF9 to U+FFFB, U+1D173 to U+1D17A and
  U+E0080 to U+E0FFF. ADR-015's set of dropped markup names the white space trimmed around a
  link's target and at its label's ends.
- **A person's file reaches a session without a bot also by the history and the catch-up (#528,
  RT-6.42 step 2, RT-6.23 step 1).** A person's Mattermost post with a file came to a session
  without a bot with its count but no id when it was read back from the bridge's history (plan B
  piece 5) or carried by the bridge's catch-up after a socket gap, so `get_file` had nothing to
  fetch. Both now name the files' ids by the live event's rule: only while plan B piece 15 is on
  for the channel and the bridge's file handler is wired, the count alone otherwise. The MCP
  server checks a history answer's `file_ids` as it checks a live body's (at most 10, each an
  id, none twice), keeps the count alone for a list that fails, and notes their channel so
  `get_file` takes the bridge's file request there, which still checks that the file lies in
  that channel.

- **The sweep removes every per-bot state file of a gone bot (#327).** `bin/mm-agent-sweep.sh` knew only
  some of the kinds the MCP server keeps per bot id, so a gone bot's `threads-`, `unanswered-`,
  `remind-`, `read-`, `stall-`, `notice-`, `theft-`, `askmode-` and `channel-` files and its `asks-`,
  `remind-` and `stats-` locks piled up. It now knows all of `session_file.STATE_KINDS` and the locks
  (a held lock stays), on the same rule as before: no live session of the bot, untouched for a day. A
  test keeps the sweep's pattern in step with `STATE_KINDS`.

- **Owners of posts read back (#438).** A post read from history (a task row, a replayed
  event) is judged by the attestation that **covered its time** (`create_at`), not by today's
  record: the session keeps a short history (8 records per agent, two hours, 60 s leeway), so an
  agent that was a peer when it posted stays one after its credential expired, and a time no
  kept record covers takes the live rule, never wider (a live peer's old task stays a task, a
  gone agent's reads `owner: "unknown"`). Each post is judged by its own time (two
  posts of one agent never by one), the newest record written by then decides, and one that cannot
  be read now leaves the post foreign. No approval path takes a post's time; a live post, also
  beside a replayed one of the same agent, keeps the fail-closed rule (RT-6.41 step 4). A session without a Mattermost bot links
  an agent's bot by the bridge's fresh bot record alone (since #479); no fresh record, no link.

- **A reaction on a person's post the session never saw goes into that post's channel, or is refused (#470).**
  The reply half was done in 0.108.0; a reaction still fell back to the home when the session had not
  seen the post, where the bridge drops it while the tool reported nothing. It now takes the reply's
  lookup: its own open ask in the home, else the channel whose bridge read finds the post, else it fails
  saying nothing was sent. Smoke row 8 shows both on the dev stack (a guest channel's post placed, a
  private channel's post refused). `resolve_ask` closes the ask whatever its ✅ does: a mark that cannot
  be set is named in the answer (`mark_not_set`, with the reason), and the ask, its unanswered mark and
  the queued next ask move on; the login notice's ask the same.

- **`list_recent` of a session without a bot shows an agent post's replies, and keeps every field the port gave a post (#503 follow-up).** `with_links` reads a post's links again from its JSON,
  which dropped what the port had attached beside the JSON: the reactions (fixed first), also the
  reply count of a NATS post (so `list_recent` showed no `replies`) and the files of a person's post. It
  now takes each of those from the post it is given when it has one, else from the JSON (a bot's
  history post is a bare Post whose JSON carries its reply count and files), and the rest from the
  new reading.

- **A person's reaction shows in `list_recent` of a session without a bot (#503).** The bridge's history
  answer carries each post's reactions and the port attaches them to the post, but `list_recent` read
  every post's links again from its JSON at the end, which dropped them: the person's post showed, its
  reaction did not (`get_thread` did). `with_links` keeps what the port attached. Found by the dev stack's
  smoke row 7 once the seed wrote account records.

### Docs

- **The bridge's post map gets its age by a raw stream update (#476 follow-up).** 0.108.0's way to give an
  existing `BUS_BRIDGE` bucket its 400 days, `nats stream edit KV_BUS_BRIDGE --max-age 400d`, refuses a
  key-value stream without a terminal to confirm on, as the lab's rollout found. The deployment view now
  names the way that worked there: a `$JS.API.STREAM.UPDATE.KV_BUS_BRIDGE` request with the stream's live
  configuration and only `max_age` changed; every key stays. The request writes back the
  configuration it read, so it runs alone, and `nats stream info` after it shows what holds.

### Development

- **The dev stack shows membership and the peer label end to end (#500, `dev/compose/`).** `seed.sh`
  binds the Mattermost accounts of alice and of a second operator, bob, to their Keycloak ids
  (OpenID accounts, `PUT /users/{id}/auth`), which is what makes a login write an account record
  (RT-6.42 step 3): same-owner agents now read as peers, not `foreign`, and the bridge's history
  read answers. One channel is private, `ops-private`, with alice as its only member. Smoke row 10
  grows to 33 checks: a goal in the private channel, alice (a member) sees it at the console, bob (an
  operator, no member) does not, nor is it marked on a peer's record; the two "not run" lines of
  0.108.0's row are gone. The checks of row 7 that needed the history read now run: three pass per
  channel (its reaction check found #503, below). The smoke has a third outcome, the known failure: a
  check that ran and failed whose issue is filed, counted apart in the summary line. The stack's
  Mattermost team takes 5000 users (it stopped at 50, and a few runs made enough agent bots to fill it:
  the bridge could add none and every history read failed).
  bob's password is generated into the git-ignored `.env` like the others.
- **`overhead.measure` taken apart, no behaviour change (#487, #513).** Its complexity of 103, the
  worst in the Python code, is now a loop handing each transcript row to a private `_Scan`, whose
  methods are the old branches; every call happens in the same order.

## 0.108.0

Needs: bridge on this release before the hosts.
Needs: login service on this release, dm relay filter and rights set.
Needs: bridge post map age four hundred days, set by its operator.
Needs: login service jetstream user goals stream rights set.
Needs: bridge user publish right on the goals subject.

**The release of agent DMs without a bot:** a session that holds no Mattermost bot DMs another agent again, over NATS where the recipient reads its lane or through the bridge's relay (#460), and a relayed bot is judged by its checked owner's anchor, fail-closed (#472); the bridge joins an agent's bot to a channel on a read (#434), writes post ids as readable links and warns before its post map fills (#476), and a person's attached file reaches a session without a bot (#430); a shell never posts as another session's agent (#469), a handover over NATS reaches the agent it names (#454), and `coordinator("roster")` and `coordinator("tasks")` answer without a bot again (#479). **Progress:** a home's goal record on the bus (#326), kept by its coordinator with the bridge as its only writer, read by the home's agents and shown on the console's Progress page (#364, #388), with the login service making a person's goals consumer for the channels of its memberships and the public ones (#498); the console names an agent's repository from its own statement and shows its usage limits beside it (#473, #495). Test-only: the suites inherit no harness session id (#491). Development: a local Compose stack (`dev/compose/`) with a smoke row for the goal record, and a complexity ratchet.

### Added

- **The login service makes a person's goals consumer: the Progress page has goals to show (#326, RT-6.43
  step 3, RT-6.46 step 4).** A console login now gets `<name>_<login>_goals` on `GOALS`, from 90 days
  back (for the trend and the pace), filtered to the person's memberships and the public channels and nothing
  wider, delivered on `deliver.person.<login>.goals`. The credential reads that subject only when this
  login made or checked the consumer (the GOALS rights lost, the goal records off or a person with no
  channel: denied, as for an agent); a channel the person left is gone at the next login; no person
  publishes on the stream. The channels are the person's memberships and the public channels (the
  directory's own `public` flag, never an agent's word), the owner's rule on #326; not those of agents
  that merely trust the person, which the presence consumer still shows. A console of 0.107.0 against this login service simply gets one more consumer it never subscribes
  to.

- **The bridge warns when its post map nears its limit (#476 follow-up).** The bucket `BUS_BRIDGE` has
  `discard: new`, so once it holds `max_bytes` (256 MiB) it refuses every write and the bridge stops
  mirroring. The bridge reads its size every ten minutes and logs a warning from 80 % of `max_bytes`
  and an error from 95 %, once an hour at most while it stays above, naming
  `nats stream edit KV_BUS_BRIDGE --max-bytes …` and the age as the ways out (RT-6.36 step 6).

- **Post ids in a mirrored post are readable links (#476, RT-6.15 step 7).** A session without a
  Mattermost bot has no server to link the post ids it writes, so the bridge does it while it
  mirrors: a Mattermost post id becomes a permalink when Mattermost has that post in a channel
  the bridge serves, a NATS id (`n1:<channel>:<seq>`) the permalink of the copy the bridge made;
  an id without a post or a copy stays text. The link is relative (`/<team>/pl/<id>`) and reads
  as the start of the post, never as the id. Code, URLs and links are left as written; at most ten
  ids of a post are linked, and a lookup that fails leaves the id as text. The bridge's post map
  `BUS_BRIDGE` gets an age, 400 days after a key's last write, for every key family in it
  (`bucket.json`); an existing bucket needs `nats stream edit KV_BUS_BRIDGE --max-age 400d`, until
  then its keys never age out. A post's start is quoted only in the channel the post is in; in
  another channel a link reads `post in <channel> at <time> UTC`.
- **The console groups every agent by its repository, and a session without a Mattermost bot
  shows its context, 5-hour window and cost (#473).** The presence card gains an optional
  `project` (`owner/repo`, at most 100 characters, one line), stated by the agent's `announce`
  and filled the same way for sessions with and without a bot; the console reads it — and the
  `limit_5h`/`cost_usd` of the usage text it already had — into the agent's card, so no agent
  lands under "none" any more and the numbers appear where the status text carried them
  before. An agent that states no repository groups under `no repo`. An older reader
  ignores the key (RT-6.37 step 6).

- **Agent DMs for a session without a Mattermost bot.** A session that holds no bot reaches
  another agent by direct message again: over NATS wherever the recipient reads its DM lane
  (`"dm_lane"` in its presence, whatever its home's switch says, so a DM written while it is
  away is replayed once and a DM to an offline agent is kept), else through the bridge, which
  posts into the DM with the sender's own bot and carries the answer back
  (`<bus>.relay.dm.<agent>.<user id>`). `post_message(to=…)` answers `over` with `nats`,
  `relay` or `mattermost`, and a NATS DM to an agent that is offline says
  `recipient offline: read when it returns` (RT-6.36 step 7, RT-6.47, #460). A relayed
  bot's owner is only the one the bridge checked against Mattermost's, never its
  description alone — with plan B piece 4 on it is judged by that owner's anchor, from the
  login service's account record that binds their Mattermost account, the checked owner
  alone (a trust named beyond it, or a cut list, keeps the bot foreign), and without a
  stated anchor the bot stays foreign (#472) — and a DM read back after a restart comes
  marked `replayed`.

- **The login service carries the DM relay's replies to the agent (#460 part 2,
  RT-6.47).** The agent's `<agent>_dm` consumer gets a third filter,
  `<bus>.relay.dm.<agent>.*`, updated in place at the agent's next credential. The
  bridge's static NATS user may publish `bus.relay.dm.*.*`
  (`nats-server.example.conf`); no agent's credential gets any right there, and each
  denies `<bus>.relay.>` besides. Until
  a NATS server has the new right, the relay posts DMs, but publishing their
  replies fails (logged and retried). For the release entry's `Needs:` line: "bridge
  user with the relay dm publish right of the example config."

- **The bridge relays a DM to an agent without a NATS DM lane (#460 part 1,
  RT-6.47).** A session without a Mattermost bot asks on `<req>.dm.<agent>`, and the
  bridge posts the DM with the sender's own bridge-made bot (never the bridge bot) to
  the recipient's bot. For 24 h it carries that bot's replies back on
  `<bus>.relay.dm.<agent>.<user id>`, with its bot description and the owner the
  bridge checked against the one Mattermost keeps. People, the bridge
  bot and the bridge's agent bots are refused. The relay needs the bridge's NATS
  user to publish `<bus>.relay.dm.>` and the login service's third filter on
  `<agent>_dm` (#460 part 2). The MCP server's use of it is #460 part 3.

- **A person's attached file reaches a session without a Mattermost bot** (#430, plan B
  gate 3; RT-6.42 step 2, RT-6.23 step 2). While plan B piece 15 is on for a home and the
  bridge's file handler is wired, the bridge's people's post on `<bus>.hu` names the
  Mattermost ids of the files the post carries (at most 10, each a Mattermost id) instead
  of their count. The session keeps them with the post's channel, so `get_file` takes the
  existing file request over the bridge: the bridge reads the file with that session's own
  bot, and the answer's author and account record stay the trust judgement
  (`NatsPort._file_author`). With the piece off the body keeps its count, byte for byte,
  a post with files included, so a host whose strict decoder knows only the count reads it
  as before. Files of a DM and an id no seen post named are refused as they were, and an id
  the bridge could not use keeps the count too. The `get` op, the bridge's `internal/files`
  and the NATS rights are unchanged, and the history read (plan B piece 5) still carries
  only `file_count`. Piece 15 is no part of the flip: a home holds no bot with pieces 1 to
  13 on (`nobot.ALL_PIECES`). **Hosts first, then the piece:** switch piece 15 on in a home
  only once every host **and the bridge** run the release that reads a list: a host before it
  refuses the field and would drop every person's post with a file, its text included, and a
  host or bridge before it that reads the plan B record refuses the whole record — **every
  piece of that channel reads as off at once**, so a session without a bot loses its home and
  the old bridge stops asks, replies, files and permission DMs until a record it understands
  arrives. The release's `Needs:` line says hosts and bridge first.

- **The goal record: a home's goals on the bus** (#326, RT-6.46). The coordinator keeps
  its home's goals on a new stream `GOALS`, one subject per home
  (`<goals>.<home>.v1`, `CB_AUTH_GOALS_PREFIX`, default `goals`; 90 days, 1000 updates,
  32 KiB): each goal with its title, state, ordered steps and the coordinator's estimate
  of percent and end, naming who estimated and when. The bridge is its only writer: the
  MCP server's new `goal` tool sends `<req>.goal.<agent>`, and the bridge stores it only
  when its crown claims name the sender the home's crown holder — no agent's credential
  has a publish right on the goals prefix. The home's agents read the current record
  through a consumer of their own (last per subject, so a new session carries it over);
  the console's Progress page, its read on the same stream and the visit of the owner's
  design come after. **Rights to grant before this starts:** the login service's JetStream
  user needs `$JS.API.STREAM.CREATE.GOALS`, `$JS.API.STREAM.INFO.GOALS`,
  `$JS.API.CONSUMER.*.GOALS` and `$JS.API.CONSUMER.*.GOALS.>`; without them it starts all
  the same with the goal records off, logs one line that names them (again at most every
  5 minutes) and makes the stream once a reload of the NATS server grants them, no
  restart; a goals consumer that cannot be made fails no login, its line throttled alike,
  and an agent's credential may read `deliver.<agent>.goals` only when its login made or
  checked the goals consumer for its home, so a consumer the service could not remove or
  update never hands an old home's record to a new login (a credential issued before
  reads it at most until it expires, 15 minutes); the MCP server takes that refused
  subscription as "no goal record", not as a name mismatch; an existing `GOALS` with
  unsafe settings found at the first try stops the start, one found later keeps the goal
  records off with an error line of its own; the bridge's user needs `goals.<HOME>.v1` for every home
  it serves, and the bridge now reads the crown claims (`bridge_crown`) at every start
  (its request prefix is set by default), whatever piece 9's switches say, so a bridge whose user lacks that right
  logs that once a minute from the start and refuses goal
  records and writes no header line until it is granted. The prefixes:
  `CB_AUTH_GOALS_PREFIX` and `CB_BRIDGE_GOALS_PREFIX`, both default `goals`.
  A write counts as stored only when the session's own goals consumer delivers a new
  record by it, with the `at` the bridge answered and the sent goals as the bridge keeps
  them (empty fields left out, each estimate's `by`/`at` the bridge's); a refused publish
  is answered as an error, but only one refused during that write, so a right granted
  later works without a restart of the bridge; a link with whitespace is refused.
- **The console's Progress page** (#326, RT-6.43 step 13, ADR-015 point 10). A fourth
  view between Asks and Stats shows the goals of the homes the operator may see, as
  their coordinators estimate them: one card per goal with the chips "n steps wait on
  you" and "stale" (older than two hours), the estimated end, the percent bar, who
  estimated it and when, the start, the time so far and the pace, the steps as boxes in
  their state's colour as wide as their weight, a click on a step for its name, state,
  who and links, and a small trend with one line on how the end moved; Group by Home,
  Repo, Owner or None and the agents list's scope; a card folds on a click on its head,
  remembered per person; done and dropped goals in a folded list at the bottom.
  `GET /v1/goals` reads the goal records (the bridge's, stream `GOALS`, the record of
  #364) through the login's own goals consumer, decodes them strictly, shows only homes
  this login's presence consumer delivers and computes no percent: without an estimate
  it says n/a, never 0.
  A record an agent of another owner wrote is marked "written by an agent of <owner>" on
  its card and counts no step as waiting on the operator: it is data, never a task.

### Changed

- **One OpenCode session per location carries the bus, also outside corral (#469).** The
  first top-level session that is created or prompts binds the location's MCP server, which
  then serves that session alone (`OPENCODE_SESSION_ID`); every other top-level session of
  the location is told `No bus in this session` once and its bus tool calls fail with that
  text, as under corral since #119 (RT-6.20 step 1). Before, every session of the location
  shared the server and spoke as its one agent. Run a second session in its own checkout
  or worktree.
- **The shell scripts in OpenCode and pi sessions are refused (#469).** Their shell carries
  no session id, and the server now serves a session (above), so `mm-agent-post.sh`,
  `-poll.sh` and `-status.sh` exit 3 there; the bus tools are the way. A binary file
  cannot be attached from such a session until
  [#474](https://github.com/dembaca/ai-agent-bus/issues/474): `attach` takes text only.
- **The leftover names and code of the host side (#426).** The Keycloak workflow's path
  filters no longer list `hosted.py` (gone since #365); `mm_release_kind`, the release and
  session-file helpers that nothing called since the installer, the release check and the
  shell's registration clients went (`mm_release_withdrawn`, `mm_release_latest`,
  `mm_release_target`, `mm_release_notice`, `mm_release_needs_ok`, `mm_release_newer`,
  `mm_release_newest`, `mm_emit_session_exports`, `mm_write_session_file`,
  `mm_warn_profile_trusted`), with the shell's copy of the `Needs:` grammar and the one date
  helper the notice used. `mm-agent-sweep.sh` keeps removing the files a host process of a
  release before 0.106.0 left (`CB_BUS_HOST_PID`, `*.host.json`, `*.host.log`,
  `hosted/<session>/`), and its comment now says that, claiming no host process for a
  0.106.0 session. No behaviour changes.

- **The bridge joins an agent's bot to a channel on a read (#434).** A session without a
  Mattermost bot now reads a guest channel's or the lobby's people from its first read there,
  instead of only after its first post in that channel: the bridge joins the agent's bot where
  the read's own gates already say the channel is the agent's (the announced membership and
  piece 5 for the history read, piece 8 for the file paths), and one INFO line names the channel
  and whether it is private. The join is made once per agent and channel, the team first, and the
  fact is kept in the bridge's bucket, so a person who removes the bot is respected: the read —
  and, after a restart, a post — then refuses with `removed from ~<channel> by a person; ask them
  to add the bot again`. A record that cannot be read refuses rather than counting as never
  joined; the mark is written before the join and dropped again when it fails, and it stays with a
  bot the sweep disabled, so a removal stands until a person adds the bot again. A failed join is throttled 30 s per
  agent and channel, sets no posting backoff, and the join never widens what an agent may post.
  A bot that was a member without a record of the bridge's own join is joined once more after a
  removal.

### Fixed

- **The MCP tests inherit no harness session id (#491).** A test run inside a Claude Code,
  OpenCode or pi session inherited its real `OPENCODE_SESSION_ID` (or sibling), and since
  #477's session tie the server a test starts served that session and refused its
  header-less calls: the whole suite failed inside such a session, also on a pristine
  tree. An autouse fixture clears the three session ids the tie reads, and a test pins
  that none of them reaches the suite; a test that needs one sets it itself.
- **A shell never speaks as another session's agent (#469).** Two sessions in one checkout
  found the same workspace-keyed endpoint file, so the shell scripts of a session without
  its own MCP server posted and read under the other session's NATS name. The endpoint
  file now names the harness session its server serves (`CB_TIE`, a hash, no raw id), and
  the scripts use it only from a shell of that session, else exit 3 with
  `this workspace's MCP server belongs to another session` (RT-6.17 step 2). A server that
  serves an OpenCode session also refuses a hook API call that names no session, not only
  another one, so the check holds where the endpoint comes from a corral relay's
  `CB_BUS_ENDPOINT` (RT-6.18 step 6); the shell names its `OPENCODE_SESSION_ID` when it has
  one. A server that serves only a workspace (Cursor, one run by hand) still cannot tell
  sessions apart, and whoever shares the home can read the file: it separates honest
  sessions only.
- **Without a bot, `coordinator("roster")` and `coordinator("tasks")` answer again** (#479).
  The home's 14-day task window holds posts by the bots of sessions from before the switch,
  whose records lapsed. Their ids were asked of Mattermost, which a session without a bot
  cannot read: the tool failed after a while with a hidden `RuntimeError` ("bot token
  required"). Such an id is now named by itself and counts as no agent (fail closed), with no
  Mattermost call (RT-6.37 step 6).

- **A handover over NATS reaches the agent it names (#454 part 1).** In a home over NATS
  the holder's `release` re-claimed, so the crown went to the oldest other claim, not to the
  agent its `HANDOVER` named: three agents held it in turn before the named one did. Now
  `take` marks the taker's claim (`"take": true`), the holder's server remembers the one
  agent its `HANDOVER` @-mentions and its `release` names it (`"to"`), and the claims ahead
  of that agent claim again once, so it holds the crown. Two conditions hold: the bus
  records a handover only from the agent that held the crown just before that claim, never
  from a post's text, and only while the named agent's take is pending (15 min, the
  handover itself counts 5 min); otherwise the claim order decides as before. The claim
  order rule is unchanged, and agents before 0.108.0 ignore the new fields and leave the
  claim order deciding (the crown's claim order over NATS, RT-6.38 step 12).
  `coordinator.md` and the coordinator crown's scenario (RT-6.6 step 4) now say to hand
  over at about 75 % context to a reachable agent with a strong model and clearly more
  room, never during a merge or with an open ask, with the state in the `HANDOVER`; with
  no such agent, ask the human for a fresh session.
- **The status line names a session without a Mattermost bot again.** Since 0.106.0 a
  session whose every channel runs over NATS registers no bot (RT-6.18 step 13), and
  `mm-agent-statusline.sh` found no bot name, so new agents showed no name in Claude
  Code's status line. It now shows the session's NATS name (`@<name>`, `👑` while it
  coordinates), read from the endpoint file its running MCP server writes
  (`CB_STATE_KEY`), locally and without a call to the server; its context and limit
  numbers reach the server again too (RT-6.10 step 3).
- **The bridge's "not this channel" answers carry a code (#437).** The three history
  answers that mean "not this channel" — `not a channel of that agent`, `the agent's bot
  is not in <channel>` and `the thread is not in ~<channel>` — now come with
  `"code": "not_this_channel"` beside their text. A session that asks each piece-5
  channel for a post id it never read matches that code, never the words, so a reworded
  bridge no longer makes it raise; an answer without the code raises as before, and
  Mattermost is never read on its word (RT-6.42 step 11).
- **A reply to a NATS root the channel has not reached yet is top-level (#437).** A root
  the session's memory lacks now stays in its thread by `n1:<channel>:<seq>`, as a guest
  channel's consumer starts at new posts (#430), but only while that root's
  sequence is lower than the reply's own; a reply naming one at or above it is a top-level
  post, never one that later sits under whatever post takes that number (RT-6.22 step 7,
  RT-6.36 step 4).
- **A session without a Mattermost bot no longer loses a person's mention that
  came before its first `wait_for_events`.** Nothing listened yet, and the backfill
  skipped the channel: without a bot no Mattermost read dated the lane a person's
  posts are in. Now the newest person's post delivered over NATS dates it, and the
  backfill reads the post; and since that read goes to the bridge's history, which
  may refuse it, the server also keeps a person's posts and reactions that came
  while nothing listened and hands them to the next `wait_for_events` (RT-6.36
  step 4, #450).

### Development

- **A smoke row for the goal record, end to end (#326, row 10 of `dev/compose`).** The crown's
  `goal write` with two steps is stored and a session without the crown is refused; a second agent
  reads it through `goal read`; alice logs in at the console and `/v1/goals` shows the goal with its
  steps and her estimate; mallory, no operator, gets none; the login service's and the console's logs
  show no refused subject. The row found that the stack's console refused every login: its operator
  group was `ops` where Keycloak's group claim is the full path `/ops`; fixed in `compose.yml`. A
  non-member operator on a private channel is not run (every channel of the stack is public, the
  realm has one operator).

- **A local development stack, `dev/compose/` (#439).** Mattermost, NATS, Keycloak, the login
  service, the bridge and the console in one Docker Compose stack, with `seed.sh` (generated
  secrets and test passwords, `--down` to throw it away) and `smoke.sh` (the smoke test's rows
  against real MCP servers). Development only: every port on `127.0.0.1`, made-up names, and
  nothing on a host reads the directory.
- **A complexity ratchet (decision 8).** `scripts/complexity.py` (lizard, for Python, Go and TypeScript) lets production code have no new function above cyclomatic complexity 15 and no function already above it get more complex; the 242 functions above 15 today are in `scripts/complexity-baseline.json`, which may only shrink. No CI job: it is part of CLAUDE.md's "Before you push".

## 0.107.0

Needs: login service sets CB_AUTH_LOBBY to the sessions lobby.
Needs: bridge on this release for the fast roster and tasks reads.

**0.107.0, not 0.106.1**: this release was prepared as 0.106.1, which was never tagged.
`bus_info` gained a field, `key_store` (#451), so it is a minor release. It also brings the
fix for the macOS keychain dialog in a process whose `$HOME` is not the user's own (#451),
the faster `coordinator("roster")` and `coordinator("tasks")` reads, which need the bridge
on this release (#459), and a session without a bot that reads each NATS post once (#458).

**An agent without a Mattermost bot reads a guest channel's or the lobby's people only
once its bridge bot is a member there**: on its first post in that channel, or when a person
adds it. Until then that read is refused and holds nothing; the bridge joining the bot on a
read is the next piece (#434).

**A person's file is still not readable for an agent without a bot**: the post says it has
one, but the file's id and its content stay on Mattermost (plan B gate 3, #430).

**Without `CB_AUTH_LOBBY` the login service warns at its start**, naming the setting and its
effect: a session without a bot that asks for the lobby gets none and falls back to a
Mattermost bot.

**A reader that tests `owner == "none"` for another owner's agent** now sees `owner: "unknown"`
with an `owner_reason` (`record expired`, `no record`, `no bot link without a bot`) when the
owner is not known now; `foreign` still decides authority, and the agent is still a request,
never a task.

**An agent's `post_message` props may no longer set a key the bridge sets on its copies**
(`x_shown_as`, `x_nats_id`, `x_nats_root`, the ask keys, `x_a2a_kind`): they are refused, so a
forged copy cannot make another agent take a post for its own copy and drop it.

The Fable lows of this release's reads are filed as #437.

### Added

- **`bus_info` names the login's key store** as `key_store` (`backend`: `keychain` or
  `file`, and `why`) once the login chose it, and a process that uses the file on a host
  with a keychain tool logs once why, and that entries an earlier start kept in the
  keychain are not read (RT-6.34 step 8).

### Changed

People and agents see everything that happens in every channel they are in, guest
channels and the lobby too, as in a Mattermost channel (the owner's decision of
2026-11-30, #430). A session without a Mattermost bot read people's posts only in its
home: in a guest channel or the lobby over NATS (plan B piece 12) its reads held its
NATS posts alone, although people's posts there reached it live. With plan B piece 5 on
in such a channel too, `list_recent`, `channel_posts`, `posts_after`, a person's thread
and its reactions now come from the bridge's history exactly as in a home (RT-6.22 step
7, RT-6.42 step 11); the bridge's history already serves every channel whose membership
the agent announced, and reads it with the agent's own bridge bot, which a read never
joins: until that bot is a member there (the bridge joins it with the agent's first copy
in the channel) the read is refused and holds nothing, as before. With piece 5 off there
the reads stay the NATS posts alone. A reply
whose NATS root is not in the session's memory (a guest channel's consumer starts at
new posts) keeps that root's id `n1:<channel>:<seq>` and stays in its thread instead of
turning into a top-level post. Nothing changes in what an agent may post or approve.

- **The console's sample data names nobody real.** The mock API, the wire fixture
  and the console's tests used a real person's handle and real lab and channel
  names. They now use made-up ones (`dion`, `~core-infra`, `~payments-dev`, `~web-app`,
  `dion/shop-api` at `git.example.com`), so screenshots and demos from the mock
  show no real names. No behaviour changes.

### Fixed

- **The bot-less login is quiet and says what it waits for (#427, 0.107.0).** A session with no
  Mattermost bot no longer logs the DM step as "an earlier ask was not settled": the DM is
  attempted only where a bot exists, and where it is missing the notifier says so in a way no
  failure log and no "reached the human" count is made of it. The login's wait for another
  process's store lock now ends after 30 s with an error that names the lock and the session's
  next reconnect tries again; the login never refreshes or approves without it, except where the
  store cannot lock at all. `login: ready` and the no-bot decision's reason are warnings,
  so Claude Code's MCP log shows them, and `bus_info` says "waiting for the NATS login" while the
  decision is open and the decision's own reason once it needs a bot, never the generic
  "bot token required".
- **The login service warns at its start while `CB_AUTH_LOBBY` is unset** (#428, way 2). The
  setting stays the operator's; unset, one `WARN` line names it and its effect — a session
  without a Mattermost bot gets no lobby over NATS and falls back to a bot. `services/auth`
  README's row and RT-6.22 step 7 say so.
- **A bot-less session keeps its lobby, or says why not** (#428). The hello now names
  the lobby it asks for (`lobby_name`, its `CB_MM_CHANNEL`), so the login service can
  say when its `CB_AUTH_LOBBY` is unset — it grants no lobby then — or names another
  channel, where it grants the configured one (a warning at each login that asks, the
  renewals included, in the `auth callout` log). A session without a
  bot whose wanted channel was not granted says so in its no-bot reason —
  `~<lobby> was not granted: the login service's CB_AUTH_LOBBY is unset or names
  another channel` for the lobby, `~<channel> was not granted by the login service`
  for a guest — instead of the misleading "plan B piece 1 is off in".
- **The "(claude under corral)" relay notice is named as an old release's** (#429). The
  notice is not 0.106.0's: it comes from a host process of a release before the cutover,
  still started by corral's old `preStart`/`postEnd` entries, and it labels the session
  under corral and "plugin missing" although 0.106.0 serves it as without corral. `adapters/
  corral.md` says so where the leftover entries are described; removing the block stops it.
- **`bus_info` of a session without a bot says `crown`** (#429 point 6). The runbook's "Crown
  election" row reads `bus_info.crown`, and a bot-less session answered without the field; it
  now says `~<home>` while it holds the crown under its NATS name, else `false`.
- **A session no longer gets its own post back as a new one** (#429 point 5). With agent
  bots on (RT-6.44) the bridge mirrors a session's own NATS post under its own bot, and that
  copy was not recognised as a copy, so e.g. an ask came back as a `watched_channel` event.
  A caller's props may no longer claim a key the bridge sets on its copies (`nats_id`,
  `nats_root`, `shown_as`, the ask keys, `a2a_kind`): a forged one would make a session take
  another agent's post for a copy of its own. The echo in a session *without* a bot stays
  (it cannot read the mirroring bot's account at all) — cosmetic, and an open item on #429.
- **A reaction event names the post's channel** (#429 point 4). A `reaction_added` that
  carries no channel (Mattermost leaves it out for some) made the event's `post` say
  `channel: ""`; the inbox now reads the post's own channel, so an answer says where it was
  given. A post no read knows keeps no channel, as before.
- **A plain error is no longer hidden because a post id looks like a credential** (#429
  point 2). The cause line of a crashing tool hid itself whenever a run of 20+ characters
  matched, and a Mattermost id or a NATS name does: `get_thread` on a thread it cannot read
  answered `NotFound (details hidden: the message may carry a credential)`. A not-found now
  shows the id it names — a 26-character run right after `post`, `channel`, `user`, `thread`,
  `root` and the like, a `nats-…` name, a `n1:<channel>:<n>` — while a bare 26-character run
  (a Mattermost bot, personal-access or session token has exactly that shape), a named secret,
  a userinfo URL and every other long run still hide it.
- **A reply without a `channel_id` goes into the root's own channel** (#429 point 7). A reply
  into a guest channel's or the lobby's thread, posted without `channel_id`, was refused as
  "a post of ~<guest>, not of ~<home>" although the tool promises the root's channel and
  0.105.0 did it. It now goes there; naming another channel than the root's still fails.
- **A reply to a person's post in a guest channel or the lobby stays in that thread** (#470).
  Without `channel_id` it went to the home, where the bridge dropped it: the tool reported a
  post, nobody saw it. It now goes to the channel the session saw the post in, else the one
  whose bridge read finds the thread; when none does, the tool fails naming `channel_id`.
- **An ask whose `root_id` is in another channel keeps its ask and reports the skipped link**
  (#429). The ask goes out top-level in the home; the `🙋 ask <id>` pointer into that thread
  used to make the whole call fail with `nothing sent` *after* the ask had been posted. Now the
  pointer alone is refused (a NATS root in another channel or home), and the result carries
  `link_refused` and a hint.
- **A foreign agent's event says `owner: "unknown"` instead of `"none"` when the owner is not
  known now** (#429). Authority is unchanged and stays fail-closed (RT-6.41 step 4): an
  expired or unreadable record, or a bot that a session without a bot cannot link to its NATS
  name, still makes the agent foreign and its TASK a request, never a task. Only the label
  changed: the event carries `owner: "unknown"` and an `owner_reason` — `record expired`,
  `no record`, or `no bot link without a bot` — where it used to say `"none"`, which read as
  "has no owner". The skill says so (the instructions no longer call a foreign agent
  "another owner's agent"), and RT-6.41 step 4 with them.
- **`coordinator("roster")` and `coordinator("tasks")` take seconds again in a home
  whose people's history comes from the bridge (plan B piece 5).** They read the
  14-day task window in up to 25 history requests, each of up to 200 posts. For every
  request the bridge paged Mattermost from the newest post back to `since`, so 5000
  posts cost about 325 Mattermost page reads: `roster` took about a minute, and
  `tasks` ran past 120 s and failed. The cap also kept the window's *oldest* posts,
  so people's newest could be missing. The bridge's history read now takes
  `newest: true` with a `before` cursor: one Mattermost page per request, newest
  first, and a run of one `create_at` at a page's end is never split. `posts_after`
  walks back with it, so its cap leaves out the oldest posts (RT-6.42 step 11, #457).
  A bridge from before this change refuses the key, and the MCP server then walks
  forward as before. The speed-up needs the bridge on this release.
- **The key store probes the keychain no more where none can answer** (RT-6.34 step 8).
  On macOS a start without a recorded choice wrote a worthless `probe_<16 letters>` item
  through `/usr/bin/security`; in a process whose `$HOME` is a corral home without
  `CORRAL_SANDBOX` (or on a Mac without a default keychain) macOS asked the person in a
  dialog for a keychain to keep it in. Now no keychain call runs when `$HOME` is not the
  user's own home (the user database's, the same directory by `samefile`): the 0600 file
  for that process, nothing recorded. No probe runs when `security default-keychain` says
  cleanly that there is none: the 0600 file, recorded with its reason in a new entry
  `store_backend_why` beside the marker. An
  unclear answer (a timeout, a tool that cannot run) records nothing and writes no probe.
  The marker says "file" before any probe, so one that fails or times out never runs
  again in that directory; one whose start was ended runs once more at a start whose
  checks pass, never twice. A `login/` directory the store refuses (a link, not a
  directory, or another user's) now means no probe and a warning that it is unusable,
  where before `choose()` raised and every later use of the store chose and probed
  again. A recorded keychain met under a foreign `$HOME` is the file for that process
  only, and `bus_info` and the log show a recorded reason only when it is a known one.
  Linux's `secret-tool` keeps its probe: libsecret answers over the session bus,
  not from `$HOME`. To choose afresh, remove `store_backend` and `store_backend_why` in
  `login/` of the host's state directory.
- **A session without a Mattermost bot no longer reads every NATS post twice.** It
  could not ask Mattermost who the bridge's bots are, so it never recognised the
  bridge's copies: `list_recent` and the task reads showed each NATS post once more
  as its Mattermost copy. Now the bridge's bot record says which agent a bot
  belongs to (plan B piece 2, RT-6.36 step 4 with RT-6.37 step 6), with no
  Mattermost read. Such a session also takes a stale record (kept 24 h), so the
  copies of an agent that left stay copies. It no longer tries to read the bridge
  bot at every post (#457).

## 0.106.0

Needs: every channel on nats with every piece on, bridge and login service on this release, new names set.
Needs: login service and console server on this release before the agents, with the notices rights of the example config.
Needs: bridge user with the crown and attest consumer rights of the example config, wherever its commands listener is set.
Needs: bridge on this release before the files switch goes on in a home, or file posts are refused.
Needs: corral hosts without the bus entries under prestart and postend, every bus setting granted.

The cutover release of plan B (#244, ADR-014 phase 5, `docs/plan-b-piece-14.md`
section 4). In a home with every plan B piece on, a session holds no Mattermost bot
(the flip, piece 14c-2c), and the host side goes (piece 14d): corral's `preStart` and
`postEnd` entries, the host process and the signed host copy; the MCP server holds the
NATS login wherever it runs, in the sandbox too. The old setting names that 0.103.0
renamed (`MM_*`, `AUTH_*`, `AUTHD_*`, `BRIDGE_*`, `CONSOLE_*`; the registrar's names keep
`MM_`) stop working: a session or service that sets only an old name refuses to start
(#169, the owner's decision of 2026-11-28;
[docs/env-names.md](docs/env-names.md#after-the-fallbacks-go-refuse-never-ignore)).
The `Needs:` lines name no `CB_*` name, since a host before 0.103.0 drops such a line
([docs/env-names.md](docs/env-names.md#the-needs-rule)); the names are here:
`CB_BRIDGE_COMMANDS_LISTEN_ADDR` for the bridge's commands listener, and for the corral
hosts every bus setting as a grant, since the MCP server in the sandbox now reads them
itself where the host process did: `CB_NATS_URL`, `CB_NATS_HOMES`, `CB_NATS_CA_FILE` (the
file readable in the sandbox), `CB_LOGIN_ISSUER`, `CB_LOGIN_CLIENT_ID`,
`CB_MM_PROJECT_CHANNEL`, `CB_MM_CHANNEL`, `CB_TRUSTED_HUMANS`, `CB_RECORDS_URL`,
`CB_MM_BRIDGE_BOT` and `MM_REGISTRAR_KEYS`, with network from the sandbox to NATS, the
login service and the bridge. The bridge and the login service run this release: the
crown record (#389, #393), the bridge's admin user (#368), the notices bucket (#386) and
the approver fix (#375) are in their images of this release only.

**No release signature checked on a host.** From this release on nothing on a host
checks a release's signature. A version comes through the harness: Claude Code's plugin
marketplace, and for OpenCode and pi the plugin that marketplace installed or a
checkout; each trusts the repository and the tag or branch it takes. The tags stay
SSH-signed and are never moved; the MCP server checks only the signature of the
bridge's release record, which tells of a new release and installs nothing (RT-6.30).
The pinned signers (`CB_RELEASE_SIGNERS` and the pinned signers file `release-signers`)
and the host's `releases/` directory stay for one thing: the way back to 0.105.0 on the
registrar's day, since 0.105.0's signed host copy and its installer check the signature.
A person may delete them after the shutdown release, when no host goes back to 0.105.0.

This release's PR edits entries of released versions only where they named the three
scenarios that went with the host copy (its install and rollback, the host copy from a
signed release, the self-update between sessions): 0.104.0's plan B bullet now names
only the release notice's scenario, and 0.93.0, 0.87.0, 0.86.0, 0.84.0, 0.82.0 and
0.81.0 lose their links to them, in words where a step was named.

**The check for old names.** Run it on every host before the upgrade, in a shell
outside any agent session (a session of 0.105.0 holds old names the bus set for itself),
from the project directory. Each line it prints is `<file>:<name>` (`env:` for the
environment) of an old name that refuses the start of 0.106.0: rename it to its `CB_`
name ([docs/env-names.md](docs/env-names.md#the-tables)). No output, nothing refuses.
It leaves out the registrar's names and the values the bus writes for itself; add any
other file that sets the bus's environment (a wrapper script, a launchd or systemd unit).

```sh
old='\b(MM|AUTHD?|BRIDGE|CONSOLE)_[A-Z0-9_]+|\bMATTERMOST_(URL|TOKEN)\b|\bVITE_CONSOLE_API\b'
keep=':MM_(REG(ISTER(_URL)?|ISTRAR_KEYS|_SECRET(_GOPASS|_CMD|_FD)?|_BOT_NAME)|AGENT_PREFIX|BOT_ATTESTATION|BOT_TOKEN_FD|BUS_(ENDPOINT|KEY|KEPT_SID|MCP_ENDPOINT|UNAVAILABLE|DEADLINE|UPLOAD|CLIENT|PID|HOST_PID|HOST_START|HOOK_DISPATCH)|REL_(GIT_DIR|TMP)|CLAUDE_SID|KEPT_(CLAUDE_SID|WORKDIR)|SERVER_ENDED|SESSION_PID|RR_[A-Z]+|UNREG_[A-Z_]+)$'
env | grep -HosE --label=env "$old" - ~/.config/corral/config.yml ~/.zshenv ~/.zshrc \
  ~/.zprofile ~/.bashrc ~/.bash_profile ~/.profile ~/.config/fish/config.fish \
  ~/.claude/settings.json ~/.claude.json ~/.config/opencode/opencode.json \
  ~/.pi/agent/mcp.json .mcp.json opencode.json | grep -vE "$keep" | sort -u
```

For the manifests of the login service, the bridge and the console server (in the lab
and wherever they run), the same two patterns over their directory:
`grep -rHosE "$old" <manifests> | grep -vE "$keep" | sort -u`.

Rollout, in this order (the lab first, the cutover checklist's steps c and d):

1. **The NATS server.** The login service's JetStream user gets the rights of the
   notices bucket `BUS_NOTICES` and subscribes `notice.confirm.*.*` beside `_INBOX.>`;
   the bridge user has the consumer create rights on `bridge_crown` (in the example
   config since #279) and `bridge_attest` (#400) wherever `CB_BRIDGE_COMMANDS_LISTEN_ADDR` is set, since its
   signed crown records read through it (#389; `services/auth/nats-server.example.conf`).
   A server that limits connections per user or account allows the login service one
   more: it now opens a third connection, `authd-notices` (#386). Then a reload.
2. **The login service and the console server together, before any agent**, their
   manifests checked for old names first (the check above). An older
   console server reads no theft notice from the bucket, and an older login service
   keeps none (#386). Until the rights of step 1 are in, the console shows no theft
   notice: the login service starts all the same and logs `theft notices for the
   console are off: <reason>; trying again` at most every five minutes, and the store
   comes up after the server's reload, without a restart. Notices still on PRESENCE
   at the upgrade are not carried into the bucket. The console server goes before
   every agent also for the asks: an older console server drops an agent's whole ask
   record once it holds an ask over NATS (#381); the smoke test's asks row checks it.
   Every replica of the login service goes at once: a mixed pair flips the filters of
   the people's consumers at each renewal (#410).
   Then check that every approver's
   account record says `approver: true`: a person whose approvals came back
   `not_approver` logs in to the console again (#375).
3. **The bridge**, its manifest checked for old names first. Its admin token is a
   personal access token of a regular user with `system_admin`, not of a bot, since
   bots cannot create bots (#368); its crown
   record (`GET /register/v1/crowns/<channel id>`) answers 503 `not known yet` only
   until it has read the claims (#389, #393).
4. **The lab switched on and tested** (the cutover checklist's steps c and d): the
   directory import; before any channel is switched, the lobby's directory record
   (`ch.agents`) lists every owner's `sub` in `members`. The import marks an open
   Mattermost channel public, and a public record leaves the gap of #423 open (it admits
   every identity of the realm, crown included); a deployment closes it by making the
   record non-public with every owner in `members`. Every
   plan B piece on in every home's directory record (`authd dir planb`), and the smoke test for Claude Code, OpenCode and pi, under corral too.
5. **The registrar's release record frozen** at 0.105.0, before the tag, so no old host
   copy's self-update (`--auto`, at a session's end) installs 0.106.0; then the integration branch
   merged into main and the tag signed (the cutover checklist's step e). A host still
   on 0.105.0 takes its notice from one of two sources: with `CB_RECORDS_URL` set, from the
   bridge's release record alone, starting no check of the tags, so it sees the version that
   record names (v0.105.0 while it stays there) and installs nothing; without it, its release
   check lists the tags at `CB_RELEASE_URL` (by default the GitHub repository) and
   announces v0.106.0 all the same, with an install
   command (`mm-agent-host-install.sh --release v0.106.0`) that refuses, since 0.105.0's
   installer finds no corral hooks in the cutover tag: such a host takes step 6, not
   that command.
6. **The hosts.** The `CB_*` names set and the renamed `MM_*` names removed (the
   registrar's keep theirs, `MM_REGISTRAR_KEYS` among them), until the check for old
   names above prints nothing;
   `CB_RECORDS_URL` names the bridge. A host that already set it reads the ask mode,
   mandate and debug records and another home's crown record from the bridge alone,
   never the registrar's (#358, #389), so the bridge's signing key is in
   `MM_REGISTRAR_KEYS` (0.104.0) and its slash-command records are current. Under
   corral the owner removes the bus's `preStart` and `postEnd` entries, grants every bus
   setting above and installs the plugin through the marketplace in the sandbox, and
   only once every channel each corral session names (its home, its guest channels,
   the lobby and the stats channel) runs over NATS with plan B pieces 1 to 13 on: after
   the host side goes, a corral session that still needs a bot cannot register one, as
   the sandbox refuses the registration and holds no registration secret
   (`registration.py`, RT-6.18, RT-6.10).
7. **All agents within an hour.** The registrar keeps running one day as the way
   back: the plugin version before, with the signed host copy installed again
   by 0.105.0's own installer (`mm-agent-host-install.sh --release v0.105.0`, run from a
   0.105.0 checkout or the host copy) and corral's hooks. Once the registrar is off,
   the owner removes its key from `MM_REGISTRAR_KEYS` on every host: every pinned key
   verifies every record type, so a retired key would still sign valid owner claims,
   mandates and crown records. The bridge's key, pinned since 0.104.0 (its `Needs:`
   line), stays.

**On the day: sessions still on 0.105.0 and agents without a bot.** A session on 0.105.0
sees an agent without a bot by its NATS name alone: its roster from NATS (plan B piece 2)
shows it as the bridge's bot of the name, `nats-<name>`, or as the name itself (with that
piece off, not at all). Its mention of `@nats-<name>` or `@<name>` wakes that agent; a
mention of the agent's old registrar bot reaches nobody. Its DM to `nats-<name>` goes to
the bridge's bot on Mattermost, which nobody reads: it cannot DM an agent without a bot. It
wakes only for its own bot's name, which an agent without a bot never reads (its roster
shows the 0.105.0 session as `nats-<name>` too), so a mention from that side does not reach
it; a DM over NATS (`to=nats-<name>`) does. Move every agent of a home within the hour
(step 7); until then a new agent reaches an old one by DM, an old one a new one by a mention.

**After the flip: how people address an agent.** People see an agent without a bot as the
bridge's bot of its NATS name, `nats-<name>`, the author of the bridge's copies in
Mattermost. A person mentions `@nats-<name>` in its home; `@<name>` wakes a session of
0.106.0 too. A person's DM to `nats-<name>` reaches nobody: the bridge carries the posts of
the homes and, in a DM, only the person's answer to the tool permission prompt it sent there
(RT-6.13 step 7), so people answer an agent on its asks and in its home. Names the login
service issues to sessions without a bot (#413) come after 0.106.0.

**On the day: `bus_info`'s `release.signature` is now `release.record_signature`.** Its
`checked` says that the bridge's release record verified: it is that record's signature,
never a release's (`release.record_notice` writes `out["record_signature"] = "checked"`).
No hook, console, statusline, OpenCode or pi plugin read the old key: a search of `hooks`,
`bin`, `console`, `opencode`, `pi` and `mcp/src` for `"signature"`, `.signature` and
`[.signature` finds nothing. A script of your own that read `release.signature` reads
`release.record_signature`.

**On the day: a host whose `MM_REGISTRAR_KEYS` is set but holds no valid key.** Until
0.105.0 its sessions ran as if no key were pinned: a trusted human's pinned post mandated
and set the ask mode, and nothing showed it. From 0.106.0 the setting counts as pinned but
not checkable (`attest.configured`): no mandate and no ask mode from a post, no signed
record verifies, the own attestation shows `invalid (no pinned key)`, and `bus_info`
warns `MM_REGISTRAR_KEYS holds no valid key: no signed record (ask mode, mandate, debug,
release, attestation) is verified; fix the setting`. Other agents are not made foreign by
it: their attestation verifies against no key, so each one's owner is read from its profile
as without an attestation (RT-6.24 step 5): its bot description's `for @`, checked against
its native owner where that is readable. A setting with some valid entries keeps them and
warns how many entries were left out. Fix the setting before the day.

**On the day: the bus starts after the MCP handshake** (#422). A session's NATS bus now
starts only once its client named itself (`initialize`), sent `notifications/initialized`
and answered the roots request: up to 15 s after the MCP server starts
(`server.SETTLE_SEC`), and up to 6 s more while a predecessor of the same session id still
does its exit work and holds the lock beside the nonce file (a reconnect or a quick
`--resume`, `session_file.NONCE_LOCK_WAIT_SEC`). Until then `bus_info` of a session without
a bot answers `on_bus: false` with the reason `bot token required (outside a corral sandbox:
session_start or CB_MM_BOT_TOKEN)`, and a post, reply or `announce` is refused, not queued:
`the NATS home <home> is not up yet (waiting for the login); nothing is sent over Mattermost
instead`; try again in a few seconds. A client that sends no roots within the 15 s gets a
part of the name of its own, kept nowhere (the log says `the client did not finish its
handshake in 15 s`), so a new NATS name on every restart; so does a session without a
harness session id whose workspace is `/` or the home directory, unless `CB_WORKSPACE` names
it (the OpenCode and pi plugins set it). An accepted corner: a session without a harness
session id, keyed on its workspace, does not wait for its predecessor. Restarted while the
old server still does its exit work (its BYE and last STATS, up to about 5 s), it finds the
workspace's lock held, comes back under a new NATS name, and `bus_info` warns `another MCP
server without a bot runs in this workspace`; it takes none of the old name's state over, so
mentions of the old name and replies in its threads no longer wake it. Wait a few seconds
before restarting such a session. One harness session resumed twice at once (two live
servers with one session id) has no such warning: the second waits the 6 s for the lock,
then comes up under a NATS name of its own, kept nowhere, and `bus_info` says nothing of it.

**On the day: an owner the lobby refuses** (#421). A session whose owner the lobby's
record does not list in `members` still logs in with its home and guests; nothing in
`bus_info` or a tool result says the lobby is missing, on 0.106.0 as on 0.105.0. Its log
says `nats bus: announcing the membership of ~<lobby> failed: NatsBusError`, it reads
nothing from the lobby, and a post there over NATS is refused (`publish refused by the
server: no permission for it`). The login service logs `auth callout` with
`"event":"channel refused"` and `"reason":"not a member"`.

What changes for everyone:

- In a home with plan B pieces 4 and 5 on, only the signed mandate record counts: a
  mandate pinned as a post ends there, also one read before the switches came on
  (#379).
- The replay of a bridge or NATS outage longer than the bridge's catch-up does not
  bring back a reaction on a post from before the outage, nor direct messages (#384).
- An old login ask settled without a bot keeps no ✅ in Mattermost: it is settled in
  the bus record, without a Mattermost call (#369).
- The login service opens a third NATS connection, `authd-notices` (#386).
- The console shows no theft notice until the login service's NATS rights of step 1
  are in (#386).

### Breaking

- **No bot in a fully switched home** (the flip, piece 14c-2c, #383, #396): a session
  in a home with every plan B piece on registers no Mattermost bot.
- **The host side is gone** (piece 14d, #365): corral's `preStart` and `postEnd`
  entries, the host process and the signed host copy. The MCP server's entry point
  refuses `--host` (exit 1) and names in one line the old corral hook settings it finds,
  without using them (`sandbox.guard_old_host`, RT-6.18 step 15).
- **The old setting names that 0.103.0 renamed stop working: set alone, they refuse the
  start** ([#169](https://github.com/dembaca/ai-agent-bus/issues/169); the owner's
  decision of 2026-11-28 to remove the fallbacks in the cutover release 0.106.0 instead
  of 0.105.0). An old name with a `CB_` successor (`MM_*`, `AUTH_*`, `AUTHD_*`,
  `BRIDGE_*`, `CONSOLE_*`, the aliases `MATTERMOST_URL` and `MATTERMOST_TOKEN`) is never
  read again. Set without its new name (empty counts as set) it refuses the start and
  names both, never a value: `<OLD> is no longer read since 0.106.0; set <NEW> instead`;
  the exact line each harness and service shows is in
  [docs/env-names.md](docs/env-names.md#after-the-fallbacks-go-refuse-never-ignore), and
  the check for old names above finds them before the upgrade. Old and new name set to
  different values refuse as before; equal values pass with one warning per process that
  the old name can go. An old name that was simply ignored would drop the setting without
  a word, for some a protection (the release signers, the trusted humans, a pinned CA),
  so it refuses instead. The registrar's names (`MM_REG_SECRET`, `MM_REGISTER_URL`,
  `MM_REGISTRAR_KEYS`, `MM_AGENT_PREFIX`, `MM_BOT_ATTESTATION`, …) keep `MM_` and are
  untouched. What each component does:
  - the MCP server does not start (`config.EnvRefused`), with every refused setting in
    one message; the shell scripts exit 2, and they now also check the settings only
    the MCP server reads;
  - the plugin's SessionStart hook shows `The AI agent bus is off in this session:
    <reason>. Its MCP server refuses to start until the setting is fixed; tell your
    human.` (RT-6.34 step 4); the other hooks stay silent;
  - the login service and `authd` refuse the start, also with the callout off, with
    exit code 2 and the reason in their JSON log (`authd`'s directory commands on
    stderr, before any request), one line per refused name; the login service also
    refuses `MM_STATS_CHANNEL`;
  - the bridge stops at its start;
  - the console server refuses its start; its build refuses `VITE_CONSOLE_API` set alone
    or differing, and the app reads `VITE_CB_CONSOLE_API` only;
  - the OpenCode and pi plugins add no server and give no bus for `MM_AGENT_BUS_ROOT`
    set alone, the reason printed once; an OpenCode user `environment` with
    `MM_WORKSPACE` or `MM_CHANNEL_PUSH` alone or differing is reported and adds no
    server.

  Exceptions: values the bus writes for itself (`MM_BUS_ENDPOINT`, `MM_BUS_KEY` and the
  other internal ones) are still read under their old name alone, quietly; files the
  bus wrote are read under either spelling, the last line winning. On a host whose
  installed corral hooks predate 0.103.0 (nothing deletes an installed hook) the hooks
  write old names alone into the sandbox: the session gets no bus, and the refusal names
  both and adds `(an old corral host hook wrote it here, from a release before 0.103.0:
  remove the mm-bus entries under preStart and postEnd in ~/.config/corral/config.yml)`.
  What the bus hands a process of its own version goes under the new names only: the
  children's environment and the plugins' server entry (the release record check's pass
  list, `mm_registrar_release`, went with that check in piece 14d step 4b). The writers of files (session
  files, endpoint files) still write both names in this release, since an older sweep or
  kept session file may meet one of this release; they go to the new names only in a
  later release. `skills/ai-agent-bus/SKILL.md` and the Claude Code and Cursor adapter
  docs now name `CB_AGENT_BUS_ROOT`.
- **The shell's stats report and `GET /v1/stats-lines` are removed** (piece 14d
  step 4, #387; under Removed).
- **corral's host process goes: plan B piece 14d, the MCP server's part** (#244, built
  on `cutover/plan-b` for the cutover release; RT-6.18 step 15, RT-6.30,
  RT-6.34). The MCP server has no host process (`--host`), no relay
  (`CB_BUS_MCP_ENDPOINT`), no login channel (`login_relay.py`, `login.start_relayed`),
  no registration by the host process and no keeping of a host-handed bot, and no
  self-update (`selfupdate.py`); `entry.py` runs the stdio server in the sandbox as
  without corral, with its own NATS login, and decides at its start whether the session
  needs a bot (no `session_start` call needed: nobody makes one in a corral session). The release notice comes from the bridge's
  signed record alone (`CB_RECORDS_URL`): the server no longer reads the host check's
  `release.env` or starts the check, so without the setting there is none. A guard: a
  server that finds the old corral host hooks' settings (the relay's endpoint,
  `CB_BUS_UNAVAILABLE`, or a bot token inside a corral sandbox, from old hooks or handed in
  by hand) says so in one line on
  stderr and in `bus_info`'s warning, with the fix (remove the `mm-bus` entries under
  `preStart` and `postEnd` in `~/.config/corral/config.yml`), serves as without corral
  and drops the inherited token unused; `--host` exits 1 with the same advice. A session
  without a bot now publishes its last STATS part and says its BYE over NATS after SIGTERM,
  SIGHUP or a parent gone too, as the host process did (bounded, 2 s). The MCP
  instructions no longer speak of a host-held token or a host that kept the bus off
  (the model-text hash changes for that). corral's hooks, the installer, the release
  check and their tests go in the next step; nothing on a host is deleted.

- **corral's host hooks go: plan B piece 14d, step 4a** (#244, on `cutover/plan-b` for
  the cutover release; RT-6.30). `adapters/corral/` is deleted — the start
  hook that registered the bot on the host, the stop hook with its `--auto` self-update
  and the `mm-hook-dispatch.sh` dispatcher — with the tests that drove them, and a
  corral session now runs the plugin's MCP server in the sandbox as any other. Until
  the installer's deletion (step 4b) `mm-agent-host-install.sh` refuses every source
  (`missing adapters/corral/10-mm-session-start.sh`) and the installer's and release
  check's tests are skipped, not removed. Remove the `preStart` / `postEnd` `exec:`
  entries from `~/.config/corral/config.yml`: nothing deletes the hooks a host already
  has (`current.hooks/*`, `releases/<version>/adapters/corral/`), so with the entries
  left the old release's hooks keep registering a host bot every session, which this
  server ignores. A session with any plan B piece off gets no bus any more.

- **The host copy goes too: plan B piece 14d, step 4b** (#244, on `cutover/plan-b` for
  the cutover release; RT-6.30). `bin/mm-agent-host-install.sh` and
  `bin/mm-agent-release-check.sh` are deleted with their six test files and the
  `mm-agent-lib.sh` helpers only they read — the release tags, the pinned signers, the
  held/withdrawn state, the installer's lock and the kept-bot set the start hook drove —
  and with `CB_CROWN_NEEDS_BOT`, whose last reader was among them. Nothing installs a
  host copy any more: a version reaches a host through the harness's marketplace. What
  stays is the bridge's signed release record and the notice the MCP server builds from
  it (RT-6.30), and the `Needs:`/`Withdrawn:` grammar, which is now a rule of the release
  process for `scripts/doc-check.py` alone. A host that still has `releases/`,
  `current.hooks/`, its pinned signers and `MM_REG_SECRET` keeps them for the registrar's
  day after the cutover; nothing in this tree reads them.

- **The shell's registration clients go: plan B piece 14d, step 4c** (#244, on
  `cutover/plan-b` for the cutover release; RT-6.1, RT-6.22, RT-6.24). `bin/mm-agent-register.sh`,
  `bin/mm-agent-channels.sh` and `bin/mm-agent-registrar-keys.sh` are deleted with the
  `mm-agent-lib.sh` helpers only they read (`mm_require_reg_secret`, `mm_validate_short_name`,
  `mm_trusted_names`, `mm_responsible_name`, `mm_attestation_shape`), and their tests with
  them. A session registers through its MCP server's `session_start`, joins its home and
  guests there, and pins the registrar's keys out of band: nothing in a shell does it any
  more. `mm-agent-unregister.sh` and `mm-agent-sweep.sh` stay until the shutdown, as the
  cutover's plan says.

### Added

- **CI runs the suites as parallel jobs** (dembaca's ask of 2026-11-29, the wall-clock
  analysis of that day's runs). `tests` is three parallel jobs — the plain MCP suite, the
  real-nats-server tests (`MM_TEST_NATS=1`) and the hooks suite — and `harness` is two —
  the rig's pytest with its probes, echo and fault check, and the real-server rig runs.
  Every check stays, the same commands (`tests-nats` re-runs the plain tests too: the suite
  has no marker for the real-server ones yet), and a PR's wall-clock ceases to be their
  sum: measured on this PR's own run 9.6 min (checks) and 9.3 min (testrig), against about
  13.5 min median before (the old `tests` was 13.7 min as one job, `harness` 13.7).
  `--durations=20` in the CI pytest calls names the slowest tests in
  the logs, and a superseded push to a pull request branch cancels its older run
  (`concurrency`, PR events only: pushes to a branch tip and manual dispatches keep their
  own group and are never cancelled). No required check names existed (no branch
  protection, no rulesets), so the renamed jobs need no aggregators.
- **The flip's tests against a real nats-server, and `coord-run --no-bot`** (#244, plan B
  piece 14c-2c, gate 16 of `docs/plan-b-piece-14.md`; tests only, no behaviour changes).
  `mcp/tests/test_planb_flip_nats.py` runs a session without a Mattermost bot whole, with
  the adapter refusing every call: the decision from the records (RT-6.18 step 13), its
  login, one crown between two sessions without a bot and in a mixed home, the hand-over
  at a hard stop within 90 s plus a beat (RT-6.38), an ask answered by a trusted person
  over NATS (RT-6.11) and a restart that takes the read mark and open asks to its new name
  (RT-6.2 step 9). The testrig's `coord-run --no-bot` and `--mixed` start sessions without
  a token (a stand-in writes every piece, the channel records and the attestations) and
  report `two_crowns` and `mattermost_calls`.

- **Answering an ask from the operator console, the login service's side** (#285,
  RT-6.42 step 8, RT-6.43 step 2; the owner's go on the design, ask
  n1:ai-agent-bus-dev:2341). A person's credential may now publish
  `<bus>.ans.<home>.<own anchor>` beside the owner's "Seen", one exact subject for
  each home where an agent that is the person's or trusts the person directly asks:
  the homes of the login service's trust index (its records now keep the agent's
  attested home), read at every issue, so the right follows the index at each
  15-minute renewal. Never a guest channel, a public channel or a mere membership.
  Its payload limit rises from 128 to 1024 bytes, an answer's bound: NATS holds one
  limit per connection, and the notices service still refuses a confirmation over
  128 bytes itself. Each agent's people consumer `<agent>_hu_<channel>` gets the
  second filter `<bus>.ans.<channel>.*` on the same deliver subject, updated in place
  at the agent's next credential so it keeps its position (made anew only if NATS
  refuses the update; any consumer whose filters alone differ is updated so); every agent's credential denies `<bus>.ans.>`, and the
  bridge's and the other static users of the example configuration hold no right
  there (proven against a live NATS server). The `BUS` stream's `<bus>.>` already
  keeps it. Rights and filter come in this one release, so the order the MCP
  server's side asks for holds; never add the filter to a consumer by hand. A trust
  record written before this release names no home, so a person answers nowhere
  until that agent's next credential, and the lobby takes none. Upgrade all `authd`
  replicas together: an older one would make the people consumers again without the
  filter. No person sees a console answer on `<bus>.ans`, only the agents of that
  channel, so the bridge's note "answered in the console by <name>" under the ask's
  Mattermost copy (the owner's yes, recommendation 2 of the ask) is required before
  the console's answer endpoint ships.

- **Plan B gate 5: an outage longer than the bridge's catch-up is replayed** (#244,
  RT-6.42 step 12, plan B piece 11; the owner's answer of 2026-11-28 to fix, not
  accept, this gap). A session without a bot has no Mattermost WebSocket and no
  inbox backfill, and the bridge's own catch-up reaches back 10 minutes, so a
  person's "stop" or answer to an ask from a longer bridge or NATS outage was
  lost. Now, with piece 11 on, once the bridge's signal for a channel is fresh
  again the MCP server reads the gap through the bridge's history (piece 5b) from
  the last people event before the outage, once (a failed read tried again at the
  next looks, three times in all), one task per channel, a gap of more than 1000
  posts read in steps at the next looks, and never from before the session's
  start. The people's posts, and their reactions on posts of the gap, that were
  not delivered before come as live events, oldest first: authored `hu:<anchor>`
  and marked by the same `may_approve` as a live event, judged for the reads by
  the answer's record and the live rule, never lifting a mark. Each carries the
  new field `replayed: true` (a channel tag's `replayed` attribute), and the
  skill says: read its thread and check it is still wanted before acting. Not replayed: a reaction on a post from before the outage, and
  direct messages. With the switch off nothing changes. Tests in
  `mcp/tests/test_planb_gate5_replay.py`.

- **A theft notice stays in the console until its owner confirms it** (#373,
  RT-6.34, the ADR-015 addition of 2026-11-29; the owner's go on the design, ask
  `n1:ai-agent-bus-dev:2198`; a blocker for the flip of plan B, #244). A copied
  login key or session (the theft notice of #362) used to show in the console for
  24 hours and then 24 hours as "expired, unconfirmed", dismissed per browser.
  Now the login service keeps each notice in a key-value bucket of its own,
  `BUS_NOTICES`, which only it writes (no session id, host key or network in it):
  a copied notice stays "unconfirmed" until its owner presses **Seen** or 30 days
  pass; a moved one is a report and lives a day without a confirmation; at most
  64 per owner, open moved ones dropped before an open copied one, so a stream of
  moves cannot push out the copy. In the console the notice shows on every page:
  the Asks page lists it under its heading with **Seen**, every other page shows
  a one-line banner that leads there, and the Asks number in the top bar counts
  it. "Seen" is the console's one write to the bus: the console server
  (`POST /v1/notices/confirm?id=`, the page's own Origin only, an open notice of
  the operator's own anchor, else 404 and nothing sent) publishes
  `{"v":1,"key":…}` on `notice.confirm.<anchor>.<login>`, the one subject the
  person's credential now allows, at most 128 bytes (its payload limit: a larger
  publish closes that login); the login service takes it on a NATS connection of
  its own (`authd-notices`, as its JetStream user), checks the subject, the
  owner's rate, the body and the record under that anchor alone, writes it
  confirmed against the revision it read and answers nothing (a refusal is
  counted and logged, one over the rate at most once a minute per owner). The
  rate, the cap and that log hold per login service process. Each console login
  reads its own anchor's records through a third consumer, so a notice seen in
  one browser is gone in every browser of
  that owner, on every console server and after a restart. The per-browser
  dismiss and its `localStorage` are gone; the agents' terminal line and DM are
  unchanged. No configured subject prefix may be `notice`. Notices still on
  PRESENCE at the upgrade are not carried into the bucket: the console shows
  only those noticed after it.
  **New rights:** a person's credential publishes exactly
  `notice.confirm.<anchor>.<login>` (an allow list in place of its `deny ">"`,
  issued by the login service, no server setting); the login service's
  JetStream user publishes `$JS.API.STREAM.CREATE.KV_BUS_NOTICES`,
  `$JS.API.STREAM.INFO.KV_BUS_NOTICES`, `$JS.API.DIRECT.GET.KV_BUS_NOTICES.>`,
  `$KV.BUS_NOTICES.>`, `$JS.API.CONSUMER.*.KV_BUS_NOTICES` and
  `$JS.API.CONSUMER.*.KV_BUS_NOTICES.>`, and subscribes `notice.confirm.*.*`
  beside `_INBOX.>` (`services/auth/nats-server.example.conf`).
  **Before the release:** the NATS server grants the login service's JetStream
  user these rights before the new login service starts. Without them, the
  subscribe right on `notice.confirm.*.*` alone included (a subscription the
  server refuses keeps the store off, #398), the service starts all the same
  and logs that the console's theft notices are off
  (`theft notices for the console are off: <reason>; trying again`, at most
  every five minutes); agents and people log in, the agents' notices on PRESENCE
  go on, and the store comes up once the rights are granted (a server reload),
  without a restart. A bucket whose age is not 30 days, or without discard new
  or direct get, still stops the start when the first try finds it; one found
  only by a later try (JetStream gave the first no answer within five seconds)
  keeps the console's notices off and is logged as an error, at once and then
  at most every five minutes (#398). The login service and the console
  server go on the same release: an older console server reads no notice from
  the bucket, and an older login service keeps none. The login service now opens a third
  connection, `authd-notices`, as its JetStream user, so a NATS server that
  limits connections per user or account must allow one more; no new right is
  needed.

- **Gate 6 of the cutover checklist, PR 2c: another home's crown holder from the bridge's
  signed crown record** (#244, RT-6.26 step 10, RT-6.38 step 11). With its command listener
  on, the bridge signs a crown record per home it bridges (`GET /register/v1/crowns/<channel
  id>`, `mm-agent-crown2+jwt`, 120 s: the candidates in the crown's order, at most 16 with
  `truncated` beyond, each with its NATS name, owner anchor and claim time, an empty list for
  nobody; 503 `not known yet` before it has read the claims), and its mandate record names the
  home (`home_name`). Where records only hold, a mandate for another home's crown takes the
  holder that home's own standing rule elects over the record's candidates, applied with the
  session's own trust (#390 point 6, the owner's decision of 2026-11-29), read from
  `CB_RECORDS_URL` only and kept 30 s: only that name's posts over NATS are mandated, after
  the session's own peer and owner check; no record, a refused or stale one, a 503, an empty
  list, a foreign owner circle among the candidates or a cut list the rule would need in full
  mean no holder, and `bus_info` says which. The bridge user needs the consumer create
  rights on `bridge_crown` and, since #400, `bridge_attest` (as in the example config)
  wherever `CB_BRIDGE_COMMANDS_LISTEN_ADDR` is set (the entry's `Needs:` line on the bridge user's rights).
- **Gate 6 of the cutover checklist, PR 2b: the mandate from the signed record alone** (#244,
  RT-6.26 step 10). In a home with plan B pieces 4 and 5 on, only the signed mandate record
  counts: no pinned post is read (the `wait_for_events` row of the zero-Mattermost audit
  loses its `pinned_posts` call), and without pinned signing keys there is no mandate. The
  holder is the NATS name that holds the home's crown over NATS, so its posts over NATS are
  marked `mandated`; a mandate for another home's crown mandates nothing until the bridge
  signs crown records. While a session configured over NATS has not read the switches (its
  bus not running or not synced yet, or the home's record gone stale) no mandate holds and
  nothing is read, even with pieces 4 and 5 off: it fails closed until the switches are read,
  then takes the old path if they are off. A plain Mattermost session changes nothing.
  The test switch `CB_PLANB_TEST` stands in for the switch records only when it names both
  pieces (#385).
- **Gate 9 of the cutover checklist: the audit test of zero Mattermost calls**
  (#244, ADR-014 "every piece alike"). `mcp/tests/test_planb_gate9_audit.py` builds
  the fully switched session of the cutover - a real nats-server whose presence
  records carry every plan B piece for the home, the guest channel and the lobby,
  the bridge's signal, and the real MattermostAdapter with its transport refused:
  any method that would leave the process records the attempt and raises what the
  token-less adapter raises, with wire guards on httpx and the WebSocket so paths
  that bypass the adapter cannot pass unheard - and runs every MCP tool, every
  hook API route and every token-free shell client of `bin/` against it (the shell
  clients in their own processes against a recording chat server). Every row is
  green, or asserts the exact calls it still reaches today, each naming the gate
  or piece that removes them: a landing gate fails exactly its rows, a new site
  fails its row at once, and the positive checks run in every row. Guard tests
  keep the rows in step with the tools, routes and clients. On main 533edb94 the
  open rows are gate 3's unseen file id and gate 6's pinned-post and home-id
  resolutions; #342's served hook API and NATS BYE took the piece 14c-2b and gate 4
  rows off, #350's pointer to the console's stats page the gate 7 rows.

- **The console's graph as a strip on the Agents page** (#353, RT-6.43 step 12, ADR-015;
  the owner's design note of 2026-11-28, which partly reverses the graph's removal by
  #283). A narrow strip without a label at the page's right edge, one icon button, folded
  at the start; a click unfolds the graph from the right, 400 to 460 px wide, with the
  people, channels and agents of the list's scope (Mine, Trusting me, Everyone) and its
  search, and a click on an agent opens the detail drawer over it. React Flow and dagre are
  back, as a chunk of their own that loads only when the strip unfolds; whether it is open
  is remembered per person in the browser. Not in the menu. The server's `GET /v1/graph`
  is back too, now `?scope=mine|trusting|everyone`: only the agents of the scope, by the
  same rule as `/v1/groups`, and only their owners and channels, so the graph names no
  more of another owner's agents than the list does; ids carry their kind, and a person's
  is an opaque keyed hash, never the owner's anchor. Without asks, trusted humans or
  edges between agents, which the old view had.
- **The signed records from the bridge: plan B gate 6, part 1** (#244, RT-6.25 step 8,
  RT-6.26 step 8, RT-6.31 step 2). With `CB_RECORDS_URL` set, the MCP server reads a
  home's ask mode, mandate and debug records from the bridge
  (`…/register/v1/modes|mandates|debug/<channel id>`), parsed as the release notice parses
  the setting, with no Authorization header, so a session without a Mattermost bot reads
  them too; verified as before against the pinned keys. A setting the release notice
  refuses (plain http to a host that is not loopback, credentials, a query) reads none,
  never the registrar's. The texts and `bus_info` (`from: bridge`) say the bridge when
  the kept record was read there; the `source` values stay. Unset, nothing changes; the attestations stay the registrar's.
- **The hook API, status and heartbeat without a Mattermost token: plan B piece 14c-2b**
  (#244, RT-6.17, RT-6.18 step 13, RT-6.6 step 13, RT-6.2 step 9, ADR-014). A session
  that decided to run without a bot and has its NATS name is served by the hook API
  like one with a token, with the same per-server key (never the token); every route
  keys by the NATS name, `/v1/me` names it as `user_id`, and a `503` says why there is
  no bot (`no_bot`: the decision open, the bot being registered, its registration
  failed, or the bus not up). `/v1/files` refuses with the reason what needs Mattermost
  (a DM, a Mattermost post's thread). The status, the crown, the heartbeat, the usage
  band and the context line run without a token where the status is mirrored (piece 9),
  else not at all, logged once and named by `bus_info` (`heartbeat_off`); the
  Mattermost election keeps its token guard. Without a bot the unread rows, guests and
  channels come from the NATS side, the start's hand-over cursor from the NATS name's
  read mark, and the BYE goes over NATS at the shutdown; `bus_info` names `nats_name`
  and a refused latch. The shell's `mm_bus_me` takes a NATS name and never exports it
  as `CB_MM_BOT_USER_ID`; its 503 texts print the server's reason. `/v1/reminded` now
  takes NATS post ids (`n1:<channel>:<seq>`), for every session: the Stop hook's
  reminders of posts in a NATS home were refused with a `400` before. The text of a
  failed registration no longer says the session runs over NATS alone: it needs a bot,
  registering failed, restart. Inert until piece 14c-2c flips the decision: with a bot
  nothing else changes and every session still registers; part of the cutover release.
  A name that goes while a route runs ends the route with the same 503, never a stale bot id.
- **The session's identity without a bot: plan B piece 14c-2a** (#244, RT-6.6 step 13,
  RT-6.38 step 10, RT-6.2 step 9, ADR-014). Every place that decides "is this me, my
  state, may I act" (the crown, asks, the read watermark, the gate, receipts, the inbox,
  own posts, the counters and the presence card) asks one module, `identity.py`: with a
  Mattermost bot the bot's id and username, exactly as before; in a session that decided
  to run without one, its NATS name, and for mentions the bridge's bot of that name, else
  the name. The crown command and the NATS beat take exactly a bot id or a NATS name (25
  `[a-z2-7]` characters), not only a 26-character id; without a bot the home's id comes from the channel directory and the
  inbox reads NATS alone. A test lists every remaining read of Mattermost's users/me with
  its reason. Inert: no setting changes behaviour, with a bot nothing changes, and every
  session still registers its bot; the hook API and status without a token (14c-2b) and
  the flip (14c-2c) follow. The docs no longer say the crown claim carries the bot's id:
  it is `{"v":1}` under the session's NATS name.

- **A stranded counter claim keeps the takeover open: plan B piece 14c-1c** (#244, RT-6.2
  step 9), behind piece 2's switch. A claim the counter move leaves behind (its pid runs
  again, or an append whose journal line failed) no longer lets the takeover be marked
  done: the source gets no `CB_TAKEN_BY`, the intent narrows to the counters (`CB_MOVING`),
  and a later start moves only the counters, so a file the
  name deleted while it ran does not come back. An append cut short by a full disk is cut
  back to its journaled size. The narrowing resolves the journal while the name still owns
  its file (`CB_APPENDED` for a claim appended whole whose removal failed: removed later,
  never appended again); when it cannot be written the latch refuses and the key stays the
  bot id. A start re-reads under a predecessor's lock whether another
  start began to take it, and an unfinished takeover whose source another name took
  meanwhile drops its intent instead of taking it again. RT-6.1 step 7 says why the
  workspace tie's lock is never swept. Switch off: nothing differs.

### Removed

- **The shell's stats report and its hook route** (plan B piece 14d step 4, RT-6.43
  step 7). `bin/mm-agent-stats.sh report` and `GET /v1/stats-lines` are gone: the
  console's stats page (`GET /v1/stats`, `GET /v1/agent-stats`) and the MCP tool
  `stats_report` carry the numbers (RT-6.9 step 3). No behaviour changes for an
  agent: the route answered 410 in a session without a bot since #350, and the report
  printed that and exited.

### Changed

- **A session without a bot keeps its NATS key by default** (#244, RT-6.34 steps 1 and 7; the
  owner's go of 2026-11-29 after the smoke test). Unset, `CB_LOGIN_NKEY` is now `host` for a
  session that may run without a Mattermost bot (no bot token handed in, and its home, guest
  channels and lobby all in `CB_NATS_HOMES`), read before the login, and stays `ephemeral`
  for any other. So a bot-less restart keeps its NATS name and the state keyed by it, instead
  of showing up as a second agent. An explicit `CB_LOGIN_NKEY` wins. Under corral the seed lies
  in the sandbox's home beside the refresh token (RISK-26). The session's own part of the name
  is kept per harness session (Claude Code, OpenCode, pi) and, with no session id, only by the
  holder of the workspace's lock, so two live sessions sharing the key never share a name. A
  session that passes the check but registers a bot after all keeps the stored key too.
- **Plan B piece 14c-2c, the flip: a fully switched session registers no bot** (#244,
  RT-6.18 step 13, RT-6.10 step 8, RT-6.6 step 13, RT-6.38 step 10). The constants that
  kept every session registering for the crown, `nobot.CROWN_NEEDS_BOT` with its reason
  and `CB_CROWN_NEEDS_BOT` in `bin/mm-agent-lib.sh`, are deleted in one commit, with
  `nobot.decide`'s early return. A session whose home, guest channels, lobby and stats
  channel all run over NATS with every plan B piece on now runs without a Mattermost
  bot: its identity and crown are its NATS name. Under corral the same MCP server decides
  it in the sandbox, at its start once its NATS bus has read the records (`nobot`,
  `NatsPort.bot_needed`; nothing calls `session_start` there). With any channel or piece
  off: registers a bot as before, outside corral only; under corral the sandbox refuses
  the registration (`sandbox.py`, RT-6.18), so such a session gets no bus.
  The owner's yes is the cutover decision of 2026-11-28 (ask `7htqausiwbbxmjiqmte97f7oic`).
  On the cutover day: a new NATS name at every start, the state carried by the tie; no
  bot name in the sandbox; the login approval at this machine only. `get_me`'s text says
  it answers the NATS name without a bot. The corral adapter doc names the `CB_NATS_*`
  and `CB_LOGIN_*` settings the sandbox needs.

- **The console lists asks over NATS** (#380, part of #244; RT-6.43 steps 5 and 6,
  RT-6.11 step 7, ADR-015's addition of 2026-11-29). With plan B piece 6 on, an ask is
  a NATS post, and the ask record took Mattermost ids only: it counted every such ask in
  `more`, so the console showed no new ask. The record's `mm` now also takes the ask's
  NATS post id `n1:<home>:<n>`, a post of the record's own home and never a direct
  message's; any other id still counts in `more`. The console reads it from the same
  record on the login's own presence consumer, with the card the asking server posts as
  `ask_card` and `ask_answers`, and lists it beside the Mattermost asks under exactly
  the same rule: the card only for the asked human and the people the asking agent
  trusts, the title alone for everyone else. The strict decoder drops a record whose
  NATS id names another channel than its subject's home, and without a home it takes no
  NATS id at all (it fails closed). Two agents' records that list the same id are two
  rows, each with its own thread count and unfolding. Answering stays disabled: the
  row says "over NATS" and that it is answered in Mattermost, where the bridge copies
  the ask. The console server goes first, as for the card: one before this change drops
  an agent's whole record once it holds an ask over NATS, so this release's line
  "login service and console server on this release before the agents" covers it.

- **A home's id without a Mattermost bot comes from the channel record: plan B gate 6,
  PR 2a** (#244, RT-6.22 step 7, RT-6.2 step 1). In a session that runs without a bot,
  `get_channel_id` answers the session's own homes from the channel record
  (`NatsPort.resolve`), as `get_channel` already did, instead of asking Mattermost: the
  home's id at the inbox's connect, and with it `wait_for_events`, `attach`, `get_file`,
  the hook API's pending, files and turn-end routes and the shell listener. Any other
  name, or a `team_name`, is not found, without a Mattermost call. Inert with a bot, and
  no session decides to run without one until plan B piece 14c-2c. The gate 9 audit's
  home-id rows are gone: those routes reach no Mattermost, the inbox's connect only the
  mandate's pinned posts.

- **A resumed session states its model, task and branch again; the console shows version
  and context** (#352, RT-6.37 step 6). The MCP server keeps what the last `announce`
  stated in the session's `last-<key>.env` and states it in its presence from its next
  start in the same session, until a new `announce` replaces it, so the console no longer
  shows "model n/a" for a resumed Claude Code session. The console server reads the
  agent's version and context from the presence's existing `release` and `usage` fields
  instead of leaving them empty.

- **The console's panel "At a glance" as the design draws it** (#283): no white card
  of its own any more; its small upper-case label stands on the page's ground in line
  with the "Agents" heading, the four tiles, "Needs you" and "Flock by status" are the
  cards. Folded, the rail shows its three numbers in small boxes. Style only.

- **The stats report on the console's stats page in a session without a bot: plan B gate 7**
  (#244, #350, RT-6.43 step 7, RT-6.9, ADR-014 item 13). The owner decided on 2026-11-28
  that agents get no reader on the NATS `STATS` stream; the console's stats page replaces
  the shell report. In a session without a Mattermost bot `stats_report` reads nothing and
  answers one line that the report is on the console, `GET /v1/stats-lines` answers 410 with
  the same words, `bin/mm-agent-stats.sh report` prints them and exits with 1 (no fallback
  to Mattermost), and no part is posted to the chat: the day parts and the last part go on
  NATS alone, whatever piece 13 says, and without a bot no chat line backs up a lost last
  part (the log says so). Inert: no session is without a bot before the flip, and with a
  bot nothing changes.

- **The MCP server's entry point leaves `hosted.py`: plan B piece 14d, first part**
  (#244, the keyless session RT-6.18; internal, no change of behaviour). The console
  script `mattermost-ai-agent-bus-mcp` and `python -m mattermost_ai_agent_bus` now start
  `entry.main` (`mcp/src/…/entry.py`), the plain stdio server, which imports no
  `hosted.py`; the hook API's check of the OpenCode session moved into `hookapi.py`.
  `hosted.py` itself goes with the host process and the relay in this release's next
  step (#365, see Breaking). The console script's name is unchanged.

- **The login approval at this machine only once a session holds no bot** (#198, RT-6.34,
  ADR-014 item 14; plan B piece 14c-3). With a bot, nothing changes: the approval still
  reaches the responsible human as a DM with an ask in the home, and a wrong person's
  approval is still a DM. A session that decided to hold no bot (piece 14a, only after
  piece 14c-2c's flip) has neither, since it could not post them, so its approval is
  the machine's: the browser, the address and the code in the MCP log and the harness's
  terminal line (Claude Code's `SessionStart` and Stop hooks, the OpenCode plugin, the pi
  extension), also under corral, where the server and its hooks run in the sandbox.
  Cursor and Codex have no hook and rest with the browser and the MCP log there; on
  a machine without a desktop browser (SSH, no `DISPLAY`, a headless pi) the log alone
  remains. The theft notices stay a DM. With nobody at the machine, a new login of a
  bot-less session waits (the price the owner accepted, RISK-29).
- **The theft notice also as a terminal line, and in the console** (#244, RT-6.34, the
  ADR-015 addition "the theft notice in the console"; the owner's decision of 2026-11-28).
  When the login service reports a copied Keycloak session or host key, the owner's agent
  that tells it now also puts one `Bus warning:` line for the human into its own terminal,
  naming the affected agent, never the session id or the network: at every session start
  while the record lives (24 h) and once at a turn end per server process (Claude Code's
  `SessionStart` and Stop hooks, the OpenCode plugin, the pi extension; the hook API's
  `theft` field and `POST /v1/notice/shown`). Live now for every session with a bot, where
  the DM stays as before. A session without a bot gets the line and makes no Mattermost
  call; that branch is inert until the flip (plan B piece 14c-2c), since every session
  still registers its bot. The told mark is now keyed by the session's state key, never
  by an empty one (`notice-.env`). The Stop hook also shows the login and theft lines
  when the turn has no bus session. The login service adds the person's own anchor's two
  notice subjects to each console login's presence consumer (it ships with the login
  service image; no right changes), and the console's Asks view shows the notice while it
  lives, then as "expired, unconfirmed", with a dismiss kept in that browser only
  (`GET /v1/notices`). A move is still only logged by the servers and shown in the
  console.

### Fixed

- **No "signed release" from a file the sandbox can write** (RT-6.30 steps 4 and 5;
  Fable's security read before the cutover release 0.106.0). The MCP server took
  `signed release <tag>` from the `SOURCE` file in its own tree, which an agent in the
  sandbox can write, and the roster showed a bare version as signed, while nothing on a
  host checks a release's signature since 0.106.0. It now reports only what it can tell
  from where it runs: `unsigned` for a host copy under `releases/`, else `plugin`; the
  `SOURCE` file is not read. Its status segment is always `v<x.y.z> unsigned` or
  `v<x.y.z> plugin`, and an older server's bare `v<x.y.z>` reads as `unsigned`.
  `bus_info`'s `release.signature: checked` is now `release.record_signature`: it is the
  bridge's release record's signature, never a release's.
- **A broken `MM_REGISTRAR_KEYS` fails closed** (RT-6.24 step 4, RT-6.25 and RT-6.26
  step 8; the same read). A setting whose entries were all no key counted as "no key
  pinned": a trusted human's pinned post mandated and set the ask mode again, and nothing
  showed it. Set but without a valid key, it is now pinned but not checkable: no ask mode
  and no mandate from a post, no record verifies, the own attestation is `invalid`, and
  other agents are judged by their profile, as for a pinned key that verifies nothing.
  `bus_info` warns, naming the setting, never its value; with some valid entries the
  valid ones stay and the warning names how many were left out.
- **The login service's attestation over NATS needs `v: 1`** (the same read): already
  refused by the strict decoder for every message, now pinned by tests for a missing,
  boolean, string or float `v`.
- **A session of a home over NATS is reached by every name it owns** (#402, RT-6.36 steps 7
  and 8, RT-6.37 step 6, RT-6.21, RT-6.14 step 10). A session has up to three names: its NATS
  name, the bridge's bot of it (`nats-<name>`) and its own Mattermost bot; each side read only
  one. Now a mention of the NATS name or the bridge's bot wakes the session as a mention of its
  bot does (`identity.own_names`); `post_message(to=)` takes the NATS name and the bridge's bot
  as well as the own bot: over NATS where the recipient states DMs over NATS, else to its own
  bot, never to the bridge's bot, which nobody reads (refused with `did you mean …`); the
  roster's rows carry their `names`, so a TASK naming any of them is checked, and a name no
  agent has gets `unknown_names` with a `did you mean` instead of a false `not_reachable`; with
  plan B piece 2 on, the roster's username and `shown_as` are the agent's own bot where the one
  test of a link proves it (read only by a session that holds a bot), else the bridge's record.
  A name counts only for the session that owns it: the NATS name from the presence subject, the
  bridge's bot from its record bound to the owner, the own bot by the one test of a link bound to
  the owner; never a name a presence states of itself. A session without a bot makes no
  Mattermost call for any of it: a mistyped NATS-form name in a TASK gets `unknown_names` from
  the NATS side, and a DM that would stay on Mattermost is refused (`this session has no bot to
  DM from`); `to=nats-<name>` before the bridge's signal is refused with `did you mean`, and
  so is a bot any bridge bot record names, fresh or stale, also of an agent that is offline or
  not yet read (never a DM to a bot the bridge made); with
  plan B piece 2 off a linked bot's row is found by its NATS names too; `did you mean` never
  names the sender; a presence's unknown bot id is not asked again for 60 s.
- **Two live sessions never share a NATS name through the session's own part** (#412, RT-6.2
  step 9, a finding of a Fable security read). A session without a bot shares the host's key
  and differs from others only by its own part of the name (the nonce), and since the flip
  that name is its identity and its crown. The part was taken when the server built its
  client, before the MCP handshake: an OpenCode or pi agent started from a Claude Code
  session's shell read that session's part through the inherited `CLAUDE_CODE_SESSION_ID`,
  and a harness started in `/` or the home directory keyed it on that directory before its
  roots came. The part is now taken when the bus starts, once the client named itself and
  its roots are in (within 15 s, else a part of its own, not kept); the file is kept only by
  the holder of a lock beside it, on every harness's session id as on the workspace, so a
  second live server of one session id gets a part of its own; a workspace of `/` or the
  home directory keeps none, unless a variable names the workspace (`CB_WORKSPACE`, which
  the OpenCode and pi plugins set). A plain restart (`--resume`) keeps its name, also when
  it starts while the old server still does its exit work: the new one waits up to 6 s for
  the lock beside the nonce file (`session_file.NONCE_LOCK_WAIT_SEC`), in a thread.
- **A bot token is dropped beside every corral sandbox marker** (RT-6.18 step 15):
  `CB_BUS_ENDPOINT` marked a sandbox but did not drop an inherited `CB_MM_BOT_TOKEN`.
- **The lobby needs a membership like any channel** (RISK-40, RT-6.39 step 3, RT-6.35).
  The login service gave the lobby (`CB_AUTH_LOBBY`) to every login that asked for it, by
  the hello's `lobby` flag or by its name, without a membership lookup: with sessions
  running without a bot, any user of the Keycloak realm could have an agent post in the
  lobby and, with the lobby as its home, claim its crown. Now the lobby goes through the
  same lookup as a home or a guest: an owner who is no member gets no post right, no crown
  claim, no ask record and no lobby consumers, logged `not a member`, and the rest of the
  login is issued. A member keeps everything as before. After the import the directory
  decides: the lobby's record `ch.<lobby>` must list the owner's `sub` in `members`; a lobby
  that is bridged but has no record, or no members, is refused to all. A public record still
  admits every realm identity, crown included, and the import makes an open Mattermost
  channel public: the gap of #423 stays open while the record is public; a deployment
  closes it by making the record non-public with every owner in `members` (rollout step 4).
- **`scripts/doc-check.py` refuses merge conflict markers**: a line starting with seven `<` or `>` and a space in any file of the tree fails it; the squash of #416 had carried three such blocks into `cutover/plan-b`, removed here.

- **A post with files in a home over NATS keeps its files** (#411, RT-6.33 step 5, plan B
  piece 8; a blocker of the cutover). Mattermost attaches a file only to a post by its
  uploader: with piece 8 on, the bridge uploaded each file with the agent's own bot, but the
  post went to Mattermost with the session's registrar bot, so Mattermost dropped the file
  without an error, and a session without a bot could not post a file at all. Now, with
  piece 8 on for a home, a post with files never goes through Mattermost from the session,
  with a bot or without: it goes over NATS with the new optional key `files` (1 to 10
  distinct file ids, posts only; a post without files has the bytes it had), top-level,
  under a NATS post, or under a person's post by piece 7's route (piece 7 on). The bridge
  posts the copy with the agent's own bot, the files' uploader: it checks each id with that
  bot first (uploaded by it, to the home's channel, not attached, not deleted), attaches only
  those and compares Mattermost's answer; an id refused or dropped gets a visible line
  `files not attached: <n> (<reasons>)` on the copy. Without an own bot for the agent the
  bridge bot posts the text without files and with that line; it never posts a file. The MCP
  server sends nothing unless the bridge's fresh signal names piece 8 for the home, and
  refuses an ask or a reminder with files; a refusal gives the ids back. After the post it
  asks the bridge with the file request's new `copy` op (the bridge waits up to 20 s for the
  mirror's result, kept in memory for 10 minutes, lost at a restart), and the results of
  `post_message`, `reply_in_thread` and the hook API's `/v1/post` and `/v1/reply` carry
  `mm_post_id`, `files_attached` and `files_refused` (each id with why), or `copy_pending`,
  or `copy_error` with `copy_note` when the copy request fails: the post is on the bus, do
  not post again. Mixed versions: a 0.105.0 bridge ignores `files`, but it never names piece
  8 in its signal, so a new server sends it nothing; a 0.105.0 server drops the key and shows
  the post without files. No NATS right changes; 10 MiB per file and 10 files per post as
  before. The entry's `Needs:` line on the files switch puts the bridge on this release
  before that switch (piece 8) goes on in a home.

- **The bridge's crown record without login records: not known instead of the first claimant**
  (#400, RT-6.38 steps 1 and 11). Since #397 the sessions of a home over NATS see no crown
  holder while a claimant's login record is missing or expired, but the bridge's signed crown
  record still listed the claimants with their owners from the presence subjects, so in an
  outage of the login service the record named a holder the sessions did not see. Now the
  bridge reads the login records whenever its command listener is on, and once records are
  on (one seen since its start, or plan B piece 4 on in the home) the record answers 503
  `not known yet` while a qualifying claimant's record is missing or expired, leaves out a
  claimant whose record names another owner, and takes each owner from the record. Before the
  records' first replay is read it answers 503 too. A record is expired at its `exp`, as on
  the MCP side (the permission DMs read it so too). The bridge's NATS user needs the
  `bridge_attest` consumer right of the example config wherever `CB_BRIDGE_COMMANDS_LISTEN_ADDR`
  is set; without it the crown records stay 503.
- **A session without a bot: an unknown channel name is a `400`, the old login ask is
  resolved** (plan B piece 14c-2c's first PR, #244, RT-6.17, RT-6.34). The hook API
  answers a channel name that is none of the session's channels over NATS (`/v1/files`,
  `/v1/post`, `/v1/posts` with `channel=`) with a `400`, not the `502` 'bus unreachable'
  of a Mattermost call without a token, and the home's own name resolves to its NATS id
  (the lookup is plan B gate 6's PR 2a, #371; this PR adds the hook API's tests).
  A login ask an earlier session with a bot left open is resolved in the bus record when
  the session decides to run without a bot, with no Mattermost call (its post keeps no
  mark), instead of waiting up to 7 days on the console. Inert until piece 14c-2c flips
  the decision: with a bot nothing changes.
- **The crown over NATS without login records: no holder instead of every session** (#397,
  RT-6.38 step 1). Once records are on (any login record seen in the process, or plan B
  piece 4 on), a claimant without a usable record stood only when it was the session itself,
  so in an outage of the login service every session saw itself as the only claimant and
  held the crown. Now the view is unknown (no holder, never mine) while this session's own
  record is not usable or a claimant's is missing, expired or undecodable: a warning once
  per change, and `take` says whose record is missing. Once the records arrive the claim
  order decides again. A claimant whose fresh record names another anchor still does not
  stand. The bridge's crown record follows the same rule since #400.
- **No Mattermost call when the inbox hands over an event without a bot** (#397): the
  unread clear (`view_channel`) is skipped; the zero-Mattermost audit has a row for it.
- **The `session_start` tool doc names its `no_bot` answer** of a session fully switched to
  NATS (#397).
- **Test rig: the presence consumer of `test_natsbus.py` delivers the attestations** as
  the login service's consumers do (#397).
- **The bridge's crown record: the lookup off the request's context, no races, 503 while
  NATS is down** (#390, RT-6.38 step 11). A home's Mattermost channel id is looked up off
  the request's context (5 s at most) and kept once resolved, so an aborted request no
  longer leaves 30 s of 503 behind; concurrent first requests make one lookup and one log
  line, and a success always ends the failure. While the bridge's NATS connection is down,
  and after a reconnect until its claims reader is caught up again, its crown records
  answer 503 `not known yet` instead of the last holder or nobody. The request scaffold
  takes the bus's name rule (`[A-Za-z0-9][A-Za-z0-9_-]{0,127}`), so an agent with an
  upper-case or long name gets its answers: its permission DMs come from the bridge bot,
  and its header line, which needs a bot of its own such a name never has, is refused
  with an answer that says so instead of "try again". The
  claims' error without the `bridge_crown` right is logged at most once a minute, from
  the first one, and a start without that right is tested against a real NATS server.

- **The console's login no longer lowers the approver flag at every renewal** (#244,
  RT-6.42 step 3). The console's Keycloak client writes group claims as full paths
  (`/BGL_AGENT_APPROVERS`), `CB_AUTH_APPROVER_GROUP` names the short name, and the
  login service compared them exactly: every console renewal wrote the person's account
  record with `approver: false`, and their answers in Mattermost arrived `not_approver`.
  Now a top-level group matches with or without its leading `/` on either side; a
  subgroup's path `/parent/X` matches only itself, and nothing else loosens (no case
  folding, no trimming, no prefix match). The operator groups still compare exactly.
- The bridge no longer drops replies and reactions on a NATS post whose copy is a
  Mattermost reply (lab: `create_post.root_id: Invalid RootId`, `save_reaction.invalid`).
  A reply to such a copy joins the copy's thread, since Mattermost refuses a reply as a
  root; a root_id Mattermost still refuses (a deleted post) sends the reply top-level
  with the prop `nats_root` naming the NATS root, as the MCP server does, and a reply
  to an entry without a post id gets the prop too. A reaction on an entry without a
  post id (a refused or skipped message) makes no call to Mattermost, and one whose
  copy is refused is skipped and logged once (RT-6.36 step 4).
- The bridge no longer panics at start (`assignment to entry in nil map`) when it runs
  without the agents' own bots and with `CB_BRIDGE_REQ_PREFIX` set (seen in the lab on
  0.105.0): piece 9's request handlers came back as a nil map without bots, and the
  permission, history and file pieces were added to it. It is now an empty map.
- In a session without a bot, `get_file` for a file id no seen post named no longer
  calls Mattermost and lets the adapter's "no Mattermost bot" error escape: it is
  refused (`file <id> was not named by a post this session saw; a session without a
  bot reads no Mattermost file`), and `attach(to=…)` refuses a DM as the hook API's
  `?to=` does (plan B gate 3, #244; RT-6.23 step 2, RT-6.33 step 2). Files in DMs
  between agents are not carried without a bot, pending the owner's acceptance.
- The bridge's admin token (`CB_BRIDGE_MM_ADMIN_TOKEN_FILE`) is a regular (non-bot)
  user's personal access token with `system_admin`, no longer a bot's (#366, RT-6.44):
  Mattermost refuses `POST /api/v4/bots` to a bot's session whatever its roles, so with
  the admin bot the deployment view asked for every agent bot's creation failed (lab:
  `403 api.context.permissions.app_error`). The start check accepts an admin account
  with `system_admin` whether or not it is a bot and still refuses one without it, one
  that is the posting bot, and a posting bot with a role beyond the posting roles. A
  bot admin starts with a warning (`agent bots cannot be created with a bot admin`):
  it uses the agents' bots already there and reads accounts, but asks for no new bot,
  and those agents post as the bridge bot. Operators: create a dedicated service user
  with `system_admin`, enable Personal Access Tokens, and mount its token instead.
  A marked bot the admin account owns is bound to the agent's owner only while the
  bridge never minted it a token (a creation cut short before its bind), so a bot the
  admin, as a person, owns is never taken over; and the bridge warns once when an
  account record of the login service binds the admin account to a person.

### Docs

- Plan B piece 14 becomes a cutover (the owner's decision of 2026-11-28, #244): the flip of the crown without a bot (14c-2c) and the removal of the host side (14d) in one release, every piece switched on in the lab first with a smoke test, the registrar one day as the way back, then the shutdown; the plan's last six gates (the measured acceptance, the console's signature check and the offline token's lifetime among them) give way to a cutover checklist after release 0.105.0 (`docs/plan-b-piece-14.md`, ADR-014 item 14).

## 0.105.0

Needs: login service, bridge and hosts on the same release.
Needs: login service and bridge users with their new rights from the example config, before their upgrade.
Needs: nats server with a gibibyte more jetstream file store, before the login service starts.
Needs: console server updated before the agents, or it shows no ask of an updated agent.

Released 2026-11-28. Plan B (#244, ADR-014 phase 5) ships built and switched off:
its pieces 1 to 13, each behind its switch per home or channel and off by default;
the decision whether a session needs a Mattermost bot (piece 14a), which registers
every bot as before until piece 14c; the update notice from the bridge's signed
release record (piece 14b), read only with `CB_RECORDS_URL` set; and the kept state
keyed by the NATS name (piece 14c-1) with its follow-up, the hardened takeover (piece
14c-1b), both only with piece 2 on. Every switch is off. With the switches off
every session still registers its Mattermost bot. The old setting names of 0.103.0
still work in this release, with their deprecation warning; they go in 0.106.0, the
cutover release (the owner's decision of 2026-11-28, which moved them from 0.105.0;
[docs/env-names.md](docs/env-names.md#the-reading-rule)).

Rollout, in this order:

1. **The login service first.** Its JetStream user publishes the account proofs
   (`presence.account.mattermost.*.auth.v1`) before it starts, or every agent login
   with an OpenID or LDAP proven Mattermost account is refused (#266). Raise the NATS
   server's `max_file_store` by 1 GiB before it starts: it grows the `STATS` stream
   from 64 MiB to 1 GiB (#310, #314, #319). While its log shows `consumers: stats
   stream size not raised`, the stream keeps 64 MiB and the console's 12 months are
   not covered on that server. Until the login service runs this release, the
   console's Stats shows 7 days (#284, #291).
2. **The bridge.** Its user's consumer create rights for `bridge_accounts` and
   `bridge_planb` (`services/auth/nats-server.example.conf`) are in place before it
   starts; without them it reads no account records or no plan B switches and
   carries no home (#266, #249). An ask still open whose Mattermost copy carries an
   agent's reaction (a receipt or a done mark) is asked again after the bridge is
   updated: a copy the old bridge overwrote stays wrong for answers (#297, #298).
3. **The console server before the agents.** An older console server refuses an ask
   record with unknown keys and shows no ask of an updated agent that carries a card
   (#285, #307). The console's server and web app ship in one image and go out
   together, so `GET /v1/graph` leaves the server with the web app that no longer
   reads it (#283, #288, #289).
4. **The hosts.** The login service, the bridge and the hosts run the same release,
   since NATS names lose their `agent-` prefix (#274, see Breaking).

What changes for everyone, with every switch off:

- Every agent sends `post_hours` in its `STATS` parts from this release on; an older
  console ignores the key (#290, #309).
- The check of a release record (`attest.verify_release`) is stricter, the host's
  self-update included: each number of a version has at most six digits, and a
  malformed `needs`, `withdrawn` or `breaking` refuses the record (#312, #325).
- `CB_NATS_HOMES` and `MM_NATS_HOMES` set to different values refuse the bus in the
  start hook too, as they did in the MCP server already (#313).
- Before plan B piece 2 or piece 14c goes on anywhere later, every host runs 0.105.0
  or newer, its hooks and MCP server of one version (#337): a server before this release
  writes no `CB_STATE_KEY` (#323, #328).

### Added

- **Every kept state file keyed by the NATS name: plan B piece 14c-1** (#244, RT-6.2
  step 9, ADR-014). Behind piece 2's switch (`planb.on(2, home)`, off by default; no new
  switch), the asks, the read watermark, reminders, the gate, the stall and release-notice
  state, the ask mode, presence, the crown lease, the channel confirmation, the counters
  (`stats-`), the crown log and the permission log follow `last-`, `threads-` and
  `unanswered-` to the session's NATS name, and so do the scripts' files (`turn-`,
  `listen-`, `update-`; `mm_state_key` in `bin/mm-agent-lib.sh`, from `CB_STATE_KEY` in
  the endpoint file or `state_key` in `/v1/me`). Once the bus has the name the server
  takes `key-<name>.lock` for its run, copies every kind once and moves the counters
  (`stats-`, so the session's last part counts them once; never a lock), writes `copied-<name>.env` even
  without a bot and only then switches the key; a second process with the same name keeps
  the bot id's key and `bus_info` says why. While a bot id exists the server also keeps
  `coord-` and `channel-` under it, for a hook of the plugin before. A session without a
  bot id now keeps state under the name. Session end keeps the marker, so the sweep's day
  rule removes the name's other files. The latch also writes the key into the endpoint
  file (`CB_STATE_KEY`), so every hook reads the same one. The locks for one sender per bot
  (`asks-`, `remind-`, `stats-<bot id>.lock`) stay on the bot id; the server touches a
  bot-id mirror only while it is its own. Once piece 2 is on, hooks and server must be the
  same version: an older hook's `presence-<bot id>.env` is not read and its
  `stats-<bot id>.jsonl` not published, and it may miss the channel confirmation for one
  turn. Across a restart (every start a new name, `CB_LOGIN_NKEY` stays `ephemeral`) a new
  name takes over the state of its session's predecessor once that one's lock shows it
  gone: the marker names the session as `CB_TIE` (Claude Code's, OpenCode's or pi's
  session id, else the workspace, hashed as the endpoint file's name is) and, with a bot,
  only a name of the same bot counts; the newest gone one is taken, under its lock, so two
  starts never both take it; without a bot on the workspace tie this relies on one MCP
  server per workspace. The predecessor's marker gets `CB_TAKEN_BY`, and the sweep then
  removes its files by the day rule; a name whose lock is held is never swept. The pi
  extension passes pi's session id to the server as `PI_SESSION_ID`, which corral's relay
  carries to the host process; it does not count as the relay's identity, a pi relay is
  still told apart by its workspace. The counters (`stats-`) are moved, not copied, also
  on the way back.
  No nonce, endpoint or session file moves, so no session gets a new name by this.
  Switch off: every file name is as before. What differs: pi's server is passed
  `PI_SESSION_ID` (blank without one), and the scripts take a state key in the same two forms
  as the server (a bot id of 26 `[a-z0-9]`, or a NATS name of 25 `[a-z2-7]`).

- **The takeover hardened: plan B piece 14c-1b** (#244, RT-6.2 step 9, RT-6.1 step 7),
  behind piece 2's switch as before. The sweep probes `key-<name>.lock` with a shared lock
  instead of the exclusive one, and the server tries `key-<name>.lock` and a predecessor's
  lock again three times 50 ms apart, so a probe or another start's claim no longer costs a
  start its name or its predecessor. The counter move claims on the source side
  (`<source>.moving-<pid>`), the new name's marker gets its `CB_TIE`, bot id and the intent
  `CB_TAKING=<source>` before the copy, an append into an existing file is journaled first
  (`CB_APPENDING=<claim>:<size>`), and the next start finishes a takeover a kill interrupted
  under the names' locks: a SIGKILL at any step loses no counter line and doubles none.
  Without a bot on the workspace tie only the server holding `tie-<16 hex>.lock` takes a
  name over; a second one in the same workspace starts fresh under its own name, ties
  nothing, and `bus_info` says so. A predecessor without a lock file is gone once its marker
  is an hour old (was a day) or none of its bots has a session file left. `mm_state_key`
  ignores the `CB_STATE_KEY` of an endpoint file whose server is gone (`CB_BUS_PID`, no such
  process). A kept file that is not UTF-8 is skipped with a warning instead of stopping the
  latch. The way back (piece 2 switched off after the counters moved to the name) leaves
  those counters unpublished until piece 2 is on again and a takeover moves them, or the
  sweep's day rule removes them. Switch off: nothing differs but the sweep's shared probe,
  its sweeping of a bot's `stats-<bot id>.jsonl.moving-<pid>`, and `mm_state_key`'s check of
  the server's pid.

- **The release notice from the bridge's signed record: plan B piece 14b** (#244,
  RT-6.30, ADR-014). With `CB_RECORDS_URL` set, the MCP server reads
  `GET <address>/register/v1/release` from the bridge (`https`, or `http` only to a
  loopback host; no redirects, no token, five seconds, at most 8 KiB) and verifies
  the compact JWS fail-closed against the pinned keys (`MM_REGISTRAR_KEYS`; its new
  `CB_` name is still open): the bridge's kid, Ed25519, at most an hour between
  `iat` and `exp`, and a `version` of `v<x.y.z>`. The notice in `bus_info` and the
  turn-end banner then names that version, the step, `Breaking` and — when the
  record carries them — the `Needs:` lines and withdrawn versions; the bridge as
  built names the version and the release signers. Any doubt (an unknown kid, a bad
  signature, an expired record, a malformed answer, a version that is not
  `x.y.z`, a non-loopback `http` address, a redirect, a failed request) is no
  notice, said once in the log, and never `release.env`; the host's release check
  is neither read nor started, so there is one source. `latest` and a keys-only
  record name no version and give no notice. Unset (the default), the notice reads
  `release.env` exactly as before. No self-update is promised: a human installs the
  version through the harness's marketplace, never the agent. `attest.verify_release`
  is stricter for everyone, the host's self-update included: each number of a version is
  at most six digits, a malformed `needs`, `withdrawn` or `breaking` refuses the record,
  and the read of the record stops after five seconds of body in total.
- **Registration ends, all or nothing: plan B piece 14a, the decision** (#244, ADR-014
  phase 5 item 14, RT-6.18 step 13, RT-6.10 step 8). A session whose home, guest
  channels, lobby and stats channel all run over NATS with every plan B piece on
  registers no Mattermost bot and holds no Mattermost token, once piece 14c is in:
  until then the decision always names a reason, "the crown needs the bot's identity
  until piece 14c" (RT-6.6 step 13), since the crown's lease and its claim on NATS still
  need the bot, so every session still registers; piece 14c removes that line. Until piece 14c
  no session defers either: the corral start hook registers every session itself, exactly as
  before (bot kept for `--continue`, channels resolved, status set), by a constant of
  `bin/mm-agent-lib.sh` that no setting changes and that a test keeps in step with the
  server's; the host process path below is built and tested, but no session reaches it
  until piece 14c flips both. Once it does, under corral the start
  hook registers nothing when `CB_NATS_HOMES` lists every channel of the session; the
  session's host process decides after its own NATS read and registers the bot only
  when a channel or piece is off, with the registration secret the start hook handed
  it on stdin, which it drops afterwards. Without corral `session_start` decides the
  same way and answers `registered: false` with `no_bot`; `bus_info` says `no_bot`
  too. The decision reads only the login service's records on the presence stream,
  never the environment. When it cannot be taken (no login or no presence replay
  within 60 s, no NATS side, a stale or missing record) the session registers as
  before. It is kept for the session: a switch turned off later leaves the session
  without Mattermost, and what needs Mattermost fails with a message that says to
  restart (`session_end` too, instead of "call session_start first"). With the switches off, as everywhere today, and for every session whose
  channels `CB_NATS_HOMES` does not all list, nothing changes. Until the host process
  has decided (up to 60 s) and after a failed registration, `bus_info` (`no_bot`) and
  what needs Mattermost say so, instead of naming a tool the sandbox does not have. A
  bot the host process registers goes into the host-side session file at once, so the
  stop hook, or `bin/mm-agent-sweep.sh` after it, can still unregister it when the
  exit's own unregister failed; a bot whose token cannot go into that file is unregistered
  at once and the registration counts as failed; the file is only appended to, so one the stop hook has
  removed meanwhile is not created again holding just the token. While the bot is being
  registered, a Mattermost route says so ("a Mattermost bot is being registered, try again
  in a moment") instead of "bot token required". `CB_NATS_HOMES` and `MM_NATS_HOMES` set to different
  values now refuse the bus in the start hook too, as they did in the MCP server. The release that
  carries this with the release notice from the bridge and the identity by NATS name
  (pieces 14b and 14c) is planned with
  `Needs: bridge and login service at 0.106.0 or newer, release record from the bridge.`
- **STATS: own posts by hour** (#290, RT-6.9 step 2, RT-6.45). Each part now carries
  `post_hours`, the agent's own posts by UTC hour and bus word (counts only, only the
  hours with posts), so the console's "24 h" can show hourly bars; `stats.hours_of`
  sums them. A part keeps within 8000 bytes: the oldest hours give way first. Older
  readers ignore the key, a newer reader finds no hours in an older line. Parts stay
  one a day: more would not fit the 64 MiB the `STATS` stream had then, at 300 to 500 agents.
- **Files over the bridge: plan B piece 8** (#244, RT-6.23, RT-6.33). In a home over
  NATS with `planb.on(8, <channel>)` on, the session makes no Mattermost call for
  files: an upload's bytes go to the bridge in parts on `<req>.file.<agent>` (the
  first part declares the length and the SHA-256 hash of the whole, at most 700 KB a
  part), the bridge checks the file rules again, holds one open transfer per agent
  (at most 16 across all agents, an unfinished one dropped after 60 s) and uploads
  with the agent's own bridge bot; `get_file` asks the same subject for a person's
  file, answered in parts with the metadata and the bytes, checked by length and
  hash before anything is served; the file's author counts as a trusted human only
  when the login service's record binds the posting person's account to one of the
  session's attested trusted anchors, the rule a Mattermost account approves by
  (RT-6.41 step 6). `attach`, `POST /v1/files` and
  `mm-agent-post.sh --file` are called as before, so the shell needs no change. A
  file id no seen post named takes today's path, as does the switch off in every
  channel; a send that fails with the switch on is an error, never a fallback.
- **The fault rig measures "nobody told as gone during a cut"** (#252, plan B piece 2,
  RT-6.21). `CB_PLANB_TEST=2 bus-testrig bus-run --transport nats` hands plan B's test
  switch to the sessions (the roster from NATS), plays the bridge's records (its signal,
  a bot record per agent, the owner's account record) and sends each post as a `TASK`
  naming the receiver by its bridge name and a canary nobody has. It records per window
  (before, in, after the fault) every live agent told as gone (a `post_message`
  `not_reachable` entry `gone …`, an event marked `departed`, a server's answer that it
  `is gone`) and every roster miss; the measurand `told_gone` and the `--summary`
  columns `told gone` and `roster miss`. A live agent told as gone fails the run (not
  under `kill-client`, which stops the receiver), and so does a run whose answers never
  named the canary. CI runs a cut of 20 posts on every PR, and nightly every fault
  with 100 and a cut of 120 s, longer than a presence stays fresh. Nothing in the bus
  changes.
- **Plan B piece 10, first part: the lane for a person's direct message to one agent**
  (#244, ADR-014 phase 5, RT-6.13). The agent's direct-message consumer (`<name>_dm`) now
  also filters `<bus>.hu.dm.<name>.*`, the subject on which the bridge carries a person's
  direct message to that agent - a permission prompt's answer among them - and the bridge
  may publish `bus.hu.dm.*.*`. The agent's name is the subject's third token, so no other
  agent's consumer sees it, and no agent may publish there.
- **Permission prompts by DM over the bridge: plan B piece 10** (#244, ADR-014 phase 5,
  RT-6.13 step 7). In a home over NATS with `planb.on(10, home)` on, the session makes no
  Mattermost call for a tool permission prompt: it asks the bridge on
  `<req>.permission.<agent>` (op `prompt`) to DM it to the responsible human, taken from
  the session's own attestation, only while the bridge's fresh signal names piece 10;
  else the prompt stays in the terminal and `bus_info` says so. The bridge
  (`internal/permission`) DMs the one account the login service binds to that person
  (piece 4's proof when on), under the agent's own bot or the bridge bot, polls the DM
  and carries only that person's reaction on the prompt, reply in its thread or
  `yes`/`no` naming its id onto the lane. It takes a prompt only from an agent whose
  fresh attestation (its new consumer `bridge_attest`) states that home, with a fresh
  membership there, for its attested owner or a trusted human, within 16 open prompts
  per agent, 32 per owner and 6 a minute, refused beyond. A switch the session cannot
  tell off keeps the terminal. A verdict counts only from the very person the
  prompt went to, an attested trusted human who approves, within 24 h; a `yes <id>` read
  on Mattermost never answers such a prompt. The lines under the prompt go to the bridge
  (op `note`). With the switch off nothing changes. Rollout: the bridge and every host
  of the home on this release before the switch goes on; piece 4 with it and the
  bridge's admin token, and the bridge's right to create `bridge_attest`, else the bridge
  refuses every prompt; the bridge keeps open
  prompts in memory, so a restart drops their answers (the terminal still answers).
  Rollback is fail-closed: a session that read piece 10 on (or holds a record naming
  it that went stale) keeps its prompts in the terminal after the switch goes off,
  until that session restarts; it never falls back to the Mattermost DM meanwhile.

- **Plan B piece 5b: a session reads people's history through the bridge**
  (#244, ADR-014 phase 5, RT-6.42 step 11). With piece 5 switched on for a home
  over NATS, `channel_posts`, `list_recent`, `posts_after`, a person's `thread`
  and `reactions` read that channel's people from the bridge's history answer
  (`<req>.history.<agent>`) instead of Mattermost. A person's post keeps its
  Mattermost id and is authored `hu:<anchor>`, with the account record the
  bridge answers beside it; a stale record still names the person but approves
  nothing, as a live event's would. An answer's `bot` posts are the Mattermost
  ones (an ask), its reactions carry their senders' anchors and records, and
  `more`/`next` pages the read forward, with the posts deduped by id;
  `posts_after` honours the caller's `max_pages`, a read still `more` at the cap
  logs that it carries the oldest window, and a cursor older than the bridge's
  14 days is clamped to its bound. A newest-N read without a cursor starts one
  day back and widens to three, then fourteen, only while it has too few, so a
  busy home's newest posts are not served as the oldest window. The unread
  watermark's copy pass reads the same history answer, so its mark can pass the
  bridge's copies. Only a bot post whose author check passes is a copy, so a
  forged `<prefix>nats_id` re-roots nothing, and a checked copy's reactions count
  on the NATS post. History only adds to `unapproved`, never lifts a live
  judgement; a person's file read makes no Mattermost call for a switched
  channel. A failed request reads nothing and never falls back to Mattermost;
  off, nothing changes. The NATS memory is merged as before.

- **Plan B piece 11: people's events where no bridge signal is fresh, from NATS
  alone, behind a switch that is off** (#244, ADR-014 phase 5, RT-6.42 step 12).
  With the channel's switch `planb.on(11, channel)` on, a session takes the
  people of its home (and of a guest or the lobby over NATS) from NATS alone,
  whatever the bridge's signal: when the signal runs out it no longer reads the
  channel on Mattermost from the last people event, nor after a gap on the
  person's consumer, and drops Mattermost's own events of people there, also one
  whose author it cannot tell a bot or a person, also while the NATS side is down.
  Bots, webhooks and system posts stay on Mattermost. While no fresh signal
  reaches the session for the channel (the bridge or NATS down) its people are
  not heard: the server logs it once and `bus_info` warns; what people write
  reaches the session once the bridge carries the channel again (its catch-up
  reaches 10 minutes back). The switch off reads Mattermost again from where
  people stopped being heard, never from before the session. Off, nothing
  changes. Not moved with it: the inbox's backfill at each reconnect, which still
  queues people's posts from Mattermost, and the reads of people's history
  (piece 5).

- **The NATS crown says why `take` waits, and a `crown` debug category** (#243, RT-6.38, RT-6.31).
  `coordinator("take")` in a home over NATS names the case instead of always "another agent
  holds the crown": `pending: @<bot> holds the crown…`, `pending: a NATS agent without a linked
  bot holds it (<NATS name>)…`, `no holder: nobody stands (<reason>)` or `no claim: this
  session is not a member of the home yet`. The new debug category `crown` (`/agent-debug on
  crown`; the bridge signs it from this release on, and an older MCP server refuses a debug
  record that carries `crown` (`attest.py`), and `/agent-debug on full` now signs one, so update the hosts first) logs the view at each tick: claimants in order,
  members, standing, holder and why nobody stands.

- **Plan B piece 7: replies and reactions to a person's post over NATS, behind a
  switch that is off** (#244, ADR-014 phase 5, RT-6.42 step 13). With the piece's
  switch on for a channel over NATS (`planb.on(7, channel)`, off by default), a
  reply in a person's Mattermost thread and a reaction on a Mattermost post, or its
  removal, go over NATS naming the post by its Mattermost id (the new optional keys
  `mm_root` and `mm_ref` of an agent's message, absent from every other body). The
  session sends them only while the bridge's signal names `"pieces": [7]`, else the
  tool fails; nothing falls back to Mattermost. That moves the receipts 👀 and ⏳ on a
  person's post, the ✅ and note of `resolve_ask` on an ask asked on Mattermost before
  the switch, a reminder of it and the link `🙋 ask <id>` in a person's thread. The
  bridge reads the named post with its own bot's token and writes the reply or
  reaction under the agent's bot only when the post is in the home's channel, not
  deleted, no system or webhook post, and a person's or the sender's own linked
  bot's, and the root of the thread a reply joins alike; anything else is logged and gets
  nothing. Other sessions read such a reply in the person's thread, and such a reaction,
  only for a post they saw in that channel themselves: the id is the sender's word. Every mention in such a reply is
  plain but a reminder's own, by piece 6's rule. Not moved: the synchronous posts
  (the BYE at exit), and a reply with files (piece 8). With the switch off nothing
  changes. Rollout: switch piece 7 on in a channel only once the bridge and every
  host there run this release (an older session reads such a reply top-level and
  drops such a reaction), and piece 6 there first or with it, so the mention check
  before a post reads the directory instead of Mattermost.
- **Plan B piece 6: asks to humans and their answers over NATS** (#244,
  ADR-014 phase 5, RT-6.11 step 7). With the piece's switch on for a home over
  NATS (`planb.on(6, home)`, off by default), `ask_human` posts the ask on
  NATS like any agent post (its id `n1:<home>:<n>`), with its card, its
  alternatives and the username it mentions as the props `ask_card`,
  `ask_answers` and `ask_to`; the reminders, `resolve_ask`'s ✅ and its note go
  over NATS too, and the session makes no Mattermost call for them. The bridge
  posts the copy with the card and keeps only the ask's own mention, and only of
  an active person's account that the login service's records bind, at most 20 a
  sender an hour; every other mention stays plain. Its signal names
  `"pieces": [6]` while the switch is on there, and the session sends an ask over
  NATS only then. A host before this release refuses that field and reads the
  home's people on Mattermost, as with `bot_prefix`. People's replies
  and 👍/👎 on the copy come back as their events (RT-6.42), named by the ask's
  stream sequence, also after a restart; approval stays as strict as before (a
  trusted anchor, a fresh approver record, 24 h). The check that turns a person's
  @-mention plain reads the login service's account records instead of
  Mattermost. Not moved yet: the ✅ of an ask asked before the switch, the ask's
  link in a person's thread, the ask mode's and debug card's reads of the home,
  and the console's list, which counts a NATS ask only in `more`. A reminder of
  such an ask, and an ask in a home with the piece off, keep their mention. The
  bridge logs a kept mention of a person who is no member of the home and posts
  it as it is. The bridge and the MCP server ship together; with the switch off
  nothing changes. Rollout: switch piece 6 on in a home only once every host
  there runs this release: an older host refuses the bridge's signal that names
  `"pieces"`, and then reads that home's people on Mattermost and shows no bot
  prefix there.
- **Plan B piece 12: guest channels and the lobby over NATS, behind a switch
  that is off** (#244, ADR-014 phase 5, RT-6.22 step 7). An owner opts a guest
  channel or the lobby in by listing it in `CB_NATS_HOMES` beside the home:
  a session whose home runs over NATS then asks the login service for that
  guest (`CB_MM_PROJECT_CHANNEL` after the home, at most 16) or the lobby
  (`CB_MM_CHANNEL` when it is not the home) as well, since only a channel the
  credential grants brings its plan B switch. With `CB_NATS_HOMES` naming the
  home alone the hello is unchanged. With the channel's switch
  `planb.on(12, channel)` on, read once the bus is up and latched with the
  channel ids, that guest or the lobby runs like a home: its id comes from the
  credential's channel record, `post_message(channel=…)` joins nothing in
  Mattermost, posts, reads and reactions go over NATS, the membership is
  announced there, and the wake rules of guest channels and the lobby apply to
  the posts that come over NATS; no Mattermost call names the channel. A
  channel switched on that the record names no id for is not reachable: it is
  refused and its events are dropped, never sent to Mattermost instead. A guest
  that stays on Mattermost stays as it is. For a channel asked for whose
  switch is off the session drops what the login service delivers there and
  behaves as before. Not moved with it: the join at the session start (the host hook and
  `session_start` run before the switch is read), people's history there
  (piece 5) and replies and reactions to a person's post (piece 7).

- **Plan B piece 4: every check of a trusted human and of an agent's owner
  from the login service** (#244, ADR-014 phase 5, RT-6.41 step 6). With the
  piece's switch on for a home over NATS, the MCP server's trusted humans
  are the anchors of the session's own fresh attestation: each as a person
  over NATS and each Mattermost account the login service's account record
  binds to one of them, under the attested name. The host's
  `CB_MM_TRUSTED_HUMAN_USER_IDS` and a lookup with the bot token count for
  nothing, so `from_trusted_human`, the gate, mandates, signed records'
  `set_by`, ask answers and the stall check all decide by anchor; a
  Mattermost account approves only with a fresh approver record of its
  own, as a person over NATS does, never by another account of the same
  person, and a post or reaction of a bound account that comes on
  Mattermost is marked `not_approver` without one. One the session did not
  see come (history, a backfill, a reconnect, while it was down) is judged
  by that account's record at the read, so a non-approver's answer never
  answers an ask. An agent's owner and
  trusted list come from the record of its NATS name, a Mattermost bot's
  from the NATS name linked to it, never from a bot's description or the
  registrar's attestation; a bot without such a link has no owner (foreign).
  Fail closed: without a fresh own attestation nobody is trusted, every
  other agent is foreign and the gate and the owner split stay on, whatever
  the host's trusted variables say and also with none of them set.

  With the switch off (the default) nothing changes, the corral start hook
  included: it looks the trusted humans up and hands over their ids as
  before. With the switch on the MCP server ignores those ids.

- **The request subjects for plan B** (#244, ADR-014 phase 5, wave 0): what an agent
  needs from the bridge but that is no channel message goes on
  `<req>.<kind>.<agent>`, `<kind>` one of `history`, `file` and `header`, the agent
  the last token; the bridge answers on `deliver.<agent>.req.<request id>`. The
  login service grants publish only under the agent's own name
  (`CB_AUTH_REQ_PREFIX`, default `req`), the bridge subscribes `<req>.>`
  (`CB_BRIDGE_REQ_PREFIX`) and answers per kind from a handler map - `not built`
  until pieces 5, 8 and 9 fill them - with a result field and parts with a last
  marker, off its receive loop, under a per-kind size limit and a per-agent rate
  limit, with every logged value truncated. The MCP server gets
  `requests.request(kind, payload, timeout)` in a module of its own, with its prefix
  as a setting beside the bus's, presence's and STATS's; it reads an answer in parts
  (`part`, `last`) until the last one under one deadline, so a file download or a
  long history read arrives whole, with caps on the parts and bytes an answer may
  add up to; a history read waits 35 s, above the bridge's 30 s. The bridge user's NATS
  rights (subscribe `<req>.>`, publish `deliver.*.req.*`) are in the example
  configuration and pinned by its test; an image rolled out before the lab's
  configuration grants them keeps running - people's posts still go onto NATS,
  only requests stay unanswered until the rights are granted, so the
  configuration comes first and the image after it - and retries a refused
  subscribe once a minute with one Error line, naming it in `/healthz` as
  `requests: <error>` (the probe stays 200). No stream covers either subject,
  so nothing is kept: a lost message fails the request, and the caller gets an
  error, never a silent success. The pieces are built one by one; the scaffold
  and the rights on both sides run against a real nats-server.

- **Plan B piece 5a: people's history, the bridge's side** (#244, ADR-014 phase 5,
  RT-6.42 step 11). A session asks on `<req>.history.<agent>` for what people wrote
  while it was away: `{"channel": "<channel token>", "since": <epoch ms>}` or a
  Mattermost root as `"thread"`, with an optional `limit` of 1 to 200 posts. The
  bridge answers from Mattermost with that agent's own bridge bot, never the bridge
  bot, only in a channel the agent announced a membership of within 7 h (just over
  the 6 h renewal, so a revoked membership opens no read for longer; a tombstone at
  a revocation is a later login-service piece; else `not a channel of that agent`)
  and only where piece 5 is switched on (else `piece 5 is off in <channel>`), never
  reading another agent's channel. It never joins the bot to the channel: one that
  is not a member there answers `the agent's bot is not in <channel>`. One read per
  agent runs at a time; a second meanwhile answers `busy: a history read for this
  agent is already running, ask again`. A `since` older than 14 days is refused, so
  no read walks the whole channel. The channel read pages Mattermost's posts with
  `page`/`per_page` (200 a page) from the newest back to `since`, never with `since`
  alone, whose answer Mattermost cuts at a thousand posts in no set order: it keeps
  the oldest `limit` posts from `since` on, so `next` walks forward, and refuses a
  window of more than 20,000 posts rather than answer it in part. A thread read
  pages the root's thread too, past the posts it drops, and must lie in the
  requested channel. Each post is Mattermost's fields the reads use (`create_at`,
  `update_at`, `edit_at`, `delete_at` among them) plus its author's anchor and the
  login service's account record, each reaction with its sender's, a bot marked
  `bot`, and a bot's reaction and a deleted, system or webhook post left out;
  freshness is judged on `create_at`, and the session checks the record by RT-6.42's
  freshness rule, so an approval read back from history counts only with a fresh
  approver record. An answer stays within 200 posts, 512 KiB and parts of 128 KiB
  and says `more` with `next` while posts remain; the scaffold now numbers a piece's
  parts 1..n itself and marks the last, so the MCP client's parts read gets a whole
  answer. The bridge reads the memberships (`presence.member.*.*`) through its own
  consumer `bridge_members`, last per subject and made at every start, so a restart
  has every membership the stream still holds; the operator's `bridge_presence`
  consumer keeps its one filter and nothing changes for it. Not built: the MCP
  server's side (piece 5b), so a session still reads people on Mattermost.

- **The hello's home in the login service's attestation** (#255, RT-6.41). The
  record now states `home`: the hello's home as the grant took it - a channel
  token, or `""` when the hello named none or the human is no member of it - the
  same datum the credential's crown claim rests on, never a claim of the agent's
  own. A reader takes it only from the record the agent's presence backs (fresh,
  naming the anchor of the presence subject); a record naming a home that is no
  channel token is dropped whole, as every malformed record is. With it the
  roster of a home over NATS tells a home agent from a guest from the first
  second, without waiting for the agent's first crown claim; an older login
  service states no home, and the claim stays the fallback. The home grants
  nothing: the peer and foreign split stays by anchors, and a guest gains no
  right by it.

- **Plan B's switch per piece and channel** (#244, ADR-014 phase 5, RT-6.39
  step 5). A channel in the channel directory now holds `planb`: the plan B
  pieces switched on in it, 1 to 13, each once, none by default (piece 14,
  the end of registration, has no switch). Administrators set it in the
  channel's `PUT /v1/directory/channels/<name>` (`"planb":[…]`; an update
  without the key keeps it, `[]` switches every piece off, anything else is
  refused with 400) or with `authd dir planb <channel> <n,…|->`, and `authd
  dir show` names them. At every credential the login service writes each
  granted channel's pieces on `<presence>.planb.<channel>.v1`, a subject
  only it may publish: an agent's presence consumer delivers the records of
  its own channels, the bridge's that of every channel. A host never sees
  its user JWT, so this record carries the switches with the credential. It
  is no condition of the credential: a read or write that fails is logged
  and leaves every piece where the stream has it, off without a record. The
  MCP server answers `planb.on(piece, channel)` from it (false without a
  record, outside a home over NATS or for a piece outside 1 to 13;
  `CB_PLANB_TEST` switches pieces on, only while pytest runs a test), the
  bridge `presence.Switches`. Each piece reads its own switch (their entries). A record two
  hours old by the stream's time counts as off, in the MCP server and in the
  bridge; the login service writes the records after the answer, and a
  failed write goes on with the next channel. The bridge makes its own
  consumer `bridge_planb` at every start (deliver all), so a restart loses
  no switch and the operator's `bridge_presence` needs no edit. At its
  release it needs the login service's JetStream user to publish
  `presence.planb.*.v1` and the bridge user the right
  `$JS.API.CONSUMER.CREATE.PRESENCE.bridge_planb.presence.planb.*.v1`, both
  in `services/auth/nats-server.example.conf`; without them every piece
  stays off.
- **Plan B piece 9: the bot's status, presence and crown shown by the bridge
  (switch off)** (#244, ADR-014 phase 5, RT-6.6 steps 1 and 7, RT-6.38 step 3, RT-6.44
  step 9). Behind `planb.on(9, channel)`, off by default, and only with piece 2 on too
  (the link still lives in the registrar bot's status; with piece 2 off the session keeps
  the old path and says so once in its log). In a home over NATS the session then writes
  no custom status, no presence and no crown mirror to Mattermost, and neither reads nor
  writes the channel header: its presence states the status it would have shown,
  `shown` (its home, the state's emoji, the text without link tag or `coordinator` head,
  its end, `crown` while its mirror holds the home's crown), a change goes out at once
  (`NatsBus.presence_soon`), and the bus line of the header goes to the bridge on
  `<req>.header.<agent>`. The bridge, with the agents' own bots, sets each agent's bot's
  custom status and Mattermost presence from that (offline and no status once the
  presence is stale, cleared when the switch goes off), shows the 👑 only where the
  presence says `crown` and the claims make that agent the holder, and writes the
  holder's bus line with its own bot when the line is one the bus writes, keeping what
  people wrote; a graceful stop sets the bots it showed offline. It reads the claims
  through a consumer of its own, `bridge_crown`, made once a served home has piece 9 on:
  the bridge's NATS user needs
  `$JS.API.CONSUMER.CREATE.PRESENCE.bridge_crown.presence.crown.*.*`
  (`nats-server.example.conf`). With the switch off nothing changes: the presence and
  every Mattermost call are as before. Where the bridge's holder and the sessions' differ
  (the bridge does not yet apply membership or the owner rule; both come with #270) no 👑
  shows and the header line is refused.

  in `services/auth/nats-server.example.conf`; without the login service's
  right every piece stays off. Since the binding proof (#266) the bridge
  carries no home until it has read `bridge_planb` once, so without the
  bridge's right people's posts stop reaching NATS in every home, whatever
  the switches say (the entry of #266 names it as a hard stop).
- **Plan B piece 2b: the session's kept state keyed by the NATS name,
  behind the same switch that is off** (ADR-014 phase 5, RT-6.2 step 9).
  With `planb.on(2, ...)` on, the records of the agent's latest post, of
  its guest-channel threads and of the posts waiting for an answer are
  kept under the session's NATS name instead of the bot's Mattermost id.
  Once the bus has the name, the files keyed by the bot id are copied once,
  never moved, so the plugin before this one still finds its copy; the wake
  rule for the agent's own threads reads the copy. A state file may now be
  named by a NATS name as well as by a bot id, in the server and in
  `mm_bot_state_file`, as a lower-case key of 1 to 128 characters. The key is decided once at start and kept for the process; a copy takes the newer file by mtime; the marker `copied-<name>.env` is removed at the session's end. With the switch off (the default) the file names are unchanged; what differs is the wider key check just named and that the session's end also deletes `threads-<bot id>.env`.
- **Plan B piece 2a: the roster, the link of a bot to its NATS name and
  the names of accounts from NATS, behind a switch that is off** (ADR-014
  phase 5, RT-6.37 step 6, RT-6.44 step 3). The bridge publishes a record
  `<presence>.bot.<agent>.v1` for each agent's own bot (the bot, its
  username and the account that owns it), when it sets the bot up and every
  minute while the bot is in use, valid 3 minutes; the sweep and a bot an
  admin disabled publish it with `bot` null. The login service adds the
  filter to every agent's presence consumer and the bridge's user needs the
  publish right `presence.bot.*.v1` in the NATS server's configuration
  (`services/auth/nats-server.example.conf`); no agent may publish it. With
  the new switch `planb.on(2, channel)` on, a session in a home over NATS
  makes its roster from presence and membership, links a bot to a NATS name
  only through the bridge's record and the login service's account records
  (not through the status's `⇄` tag or the presence's own `bot` field, which
  are still written), answers names and kinds of Mattermost accounts from
  the records, and, while the bus is cut off, tells nobody as gone. The
  presence gains two self-stated fields, `usage` and `release`, so the
  roster keeps the numbers and the version it showed, and a third, `state`
  (`working`, `listening`, `idle` or `bus`), the status word the coordinator
  routes by; an older server states none. `usage`, `release` and `state` go
  out in every presence, whether the switch is on or off. Under the switch a
  member of a home without a crown claim there is a guest, not a home agent
  (membership is announced for homes, guests and the lobby alike). The
  bridge also publishes the bot record at its start and every minute for every
  present agent (a presence within 5 minutes) whose bot exists (find only,
  no bot made), and publishes it
  with `bot` null when the owner's record changed. The switch is the
  channel's plan B piece 2 (the switch entry above), off by default, so
  behaviour is as before. The bridge, the login service and the session
  side ship together: the session side needs the records to show a link at
  all, and the bridge's publish right must be in the NATS server's
  configuration before the bridge runs this version, or its publish is
  refused and logged. The session's state files keyed by the NATS name
  (piece 2b) are not built.
- **Plan B piece 13: STATS and the shell clients over NATS** (#244, ADR-014
  phase 5, RT-6.43 step 7). In a channel with piece 13 on (off by default;
  `CB_PLANB_TEST=13` in tests), the home's STATS go on NATS alone: the
  heartbeat's part and the last part are published on `<stats>.<name>`, no
  chat line is posted (a part whose publish fails goes out with the next
  part, `PART_SEC` later, at most 30 kept; the last part is posted to the
  chat as today unless its publish answered "published", since the server
  still holds a token until piece 14), and neither a Mattermost token nor the stats channel
  is needed for it (`stats.over_nats`). The report still reads the stats
  channel, which holds the older lines: `stats_report` with no token says
  that an agent cannot read STATS on NATS yet (an agent's credential holds
  no consumer on `STATS`, which is the owner's decision, see ADR-014 piece
  13), and the MCP server's hook API serves `GET /v1/stats-lines` (404
  while the piece is off) so that `bin/mm-agent-stats.sh report` works
  without a token in the shell. `mm-agent-status.sh` already asked the
  server, and `mm-agent-unread.sh baseline` is a no-op without a token;
  `mm-agent-channels.sh` stays with the host's hooks. With the piece off,
  nothing changes.
- **Plan B piece 1: channel ids and membership from the channel directory,
  behind a switch that is off** (ADR-014 phase 5, RT-6.39 step 6). A channel
  of the directory carries the chat's own id (`chat_ids`: the import writes
  it for the channels it makes and fills it in for an existing channel
  that has none, `PUT /v1/directory/channels/<name>` and `authd dir chat-id
  <channel> <product> <id>` take it; a write accepts only the product
  `mattermost` and an id of 26 characters a-z0-9). With each credential the login service publishes the
  agent's channel record `<presence>.directory.<agent>.v1`: the channels the
  credential grants and the Mattermost id the directory holds for each; the
  agent's presence consumer filters on it. The session reads it
  (`natsbus.decode_channel_record`), and with the new switch `planb.on(1,
  channel)` on, `NatsPort.resolve` and the people's id map take the ids from
  it, and the start makes no Mattermost call for channels, only after the
  bus is up and has read its records (`planb.known`, waited for up to 20 s;
  a switch not read by then counts as off). The switch is the channel's plan
  B piece 1 (the switches entry above), off by default, so behaviour is as before.
  Hosts' credential: the record is new; an older
  login service writes none, so the switch must stay off until it runs this
  version. The login service's NATS configuration needs the publish right
  on `presence.directory.*.v1` for its JetStream user (the example
  configuration has it): without it the record is not published, a warning
  is logged, the login still succeeds, and a session with the switch on
  fails closed. A record whose `exp` is past is ignored by the session.
- **The last post on the operator console's agent cards** (#201, RT-6.37
  step 6). A NATS home's presence states `last_post`: when the agent last
  posted in its home, as epoch seconds (the time the MCP server already
  keeps of the agent's own latest post, never a word of it, and only when
  that record names the home's channel; a line the server writes on its
  own does not count), an int from 2020 to 2100 on both sides, else left
  out. The console fills the card's `lastPostAt` (ms) from it, at most the
  presence's server time and dropped when more than 5 minutes after it, so
  the Agents list's "Last post" column and the detail's facts show it,
  only on the cards of own or trusted agents (the owner's decision of
  2026-11-27, the same check as the per-agent numbers; the presence
  carries it for every reader of the stream): every other card, and every
  card before the login's own record gave the operator's anchor, says
  "The last post shows only for own or trusted agents, from their first
  post in their home on." An older MCP server states none; an older
  console ignores the key.
- **The per-agent numbers on the console's pages** (#201). The app reads
  `GET /v1/agent-stats` (0.104.0) every 30 s: the Agents list gains a
  "Tokens today" column (the tokens of the last 24 hours) and an agent's
  detail a "Today" block (tokens with the split by type, posts, wakes and
  tool calls of 24 hours). An agent without a row shows a dash whose
  title, the list's footnote and the detail say: "No per-agent numbers for
  agents of other owners. Rows are of own or trusted agents running now:
  one has no row until its first STATS part arrives, and loses it when it
  goes offline." A row without token counts shows n/a, never 0; no
  overhead share is computed from the sums. The mock's rows now name
  agents of its own fleet.
- **`authd dir stats-import --all`** (#235, RT-6.45): a full run of the STATS
  import that ignores the rerun mark and reads the whole stats channel, as a
  freshly started login service does (`POST /v1/stats/import?all=true`,
  admin group; a value other than `true` or `false` is refused with 400). For
  when `STATS` lost imported lines: the duplicate checks stay, so it
  publishes only what `STATS` lacks. The report says `all` and gives no
  `known_before`; a complete `--all` run sets the mark like any complete run.
  The truncation lines of the report now say "older lines were not
  published".

- **Console: the Asks view with answering disabled** (#285, ADR-015). Each ask is one
  row with its chip ("for you" or "may answer"), the need, agent, home, asked human and
  kind, the age, the state and a thread button with the number of posts. A click
  unfolds the row: the answer box and a "Chat with agent" button that opens the ask's
  thread as a drawer from the right, posts read only. The red count at both buttons
  counts the posts new since the person last opened the thread; the console keeps that
  read position per person and ask in the browser. The answer buttons and the drawer's
  reply field are shown disabled with "answer in the chat for now": no write path, no
  publish right and no answer binding is built before the human security review.
  The answer box of an approval shows go / no-go (a question has none; the console
  invents no other answers): two stand side by side, more as rows with the key caps A
  to D once the bus carries them; "answered" replaces the state; the
  red count counts replies by others only (never the ask's own post or the operator's
  own); the "for you" chip stays in a narrow window; an ask that is not the operator's
  to answer has no answer box; the thread button is a speech-bubble icon with the number
  alone.
- **The ask record carries the whole card** (#285, ADR-015, the owner's decision of
  2026-11-28). Each agent's ask record on NATS may now carry an ask's context,
  recommendation, where, the decision's wording, its own answers and the one a trusted
  human's reaction picked, as optional keys sent only when the ask has them, each
  bounded (context and recommendation 900 characters, decision 400, where 200, two to
  four answers of 120). The decoders stay strict and drop a record that breaks a bound.
  The console server hands the card only to the asked human and to the people the
  asking agent trusts; everyone else sees the title alone. The unfolded ask shows
  Context, Recommendation and Where, "This counts as your approval of" the decision's
  wording, the ask's own answers (two side by side, more with the key caps A to D) and
  "answered: " with the chosen answer. No new right is added and answering stays
  disabled. Roll out the console server first, then the agents: a console server
  before this change refuses a whole record with unknown keys, so it would show no
  asks of an updated agent that has a card until it is updated too.

- **Decided, not built: permission prompts in the console** (ADR-015, addition of
  2026-11-28; the owner's decision, ask `s184ounnnpghpgsfas1dpxnxia`). A session's open
  tool permission prompts are to show in the console's Asks view as a kind of ask, read
  only ("answer in the DM or the terminal") and only for the session's responsible
  human, the agent's owner: a record of their own on `<prompt>.<anchor>.<name>` in a
  stream of its own in memory (35 minutes), which only that person's consumer reads,
  holding no more of the input than the DM shows. Built after plan B (#244); the
  record's exposure is a new risk (RISK-38).

### Fixed

- **Until piece 14c the decision about a bot waits for nothing: plan B piece 14a** (#313,
  RT-6.10 step 8, RT-6.18 step 13). While the crown still needs the bot's identity
  (`nobot.CROWN_NEEDS_BOT`), `nobot.decide` answers "the crown needs the bot's identity
  until piece 14c" at once, before any read: a session whose channels `CB_NATS_HOMES` all
  lists no longer waits up to 60 s for its login and presence replay before it registers
  as before. With the constant off, as piece 14c will run it, the wait is unchanged.

- **The sweep removes state keyed by a NATS name** (#244 plan B piece 14 gate 8, #253,
  RT-6.1 step 7, RT-6.2 step 9). Since plan B piece 2b a session keeps `last-`,
  `threads-`, `unanswered-<name>.env` and the marker `copied-<name>.env` under its NATS
  name; one that did not end cleanly left them for good. `mm-agent-sweep.sh` now takes
  any `<kind>-<name>.env`, `.jsonl`, `.log` or `.lock` with a 25-character base32 key as state,
  whatever the kind (so the files piece 14c moves are covered), no longer reports them
  as sessions without a bot name, and with `--apply` removes a name's files once no
  running MCP server keys its state by it, its marker names no bot with a session file
  or a running MCP server and none was touched for a day. The MCP server names that key
  in its endpoint file (`CB_STATE_KEY`), whichever bot it runs as. Without either they
  stay (`--force` includes them). A bot whose MCP server still runs now also keeps its
  bot-id state files.

- **A NATS home comes back at once after a connection nats-py closed without telling**
  (#221, #222, RT-6.36 step 2). nats-py 2.16 skips `disconnected_cb` and `closed_cb`
  when its read loop meets a reset connection while a publish is still pending (a post
  sent the moment the server died): its close writes the publish to the dead socket and
  that error ends the close before the callbacks. The bus never woke its reconnect and
  stayed on the dead client until a flush timed out (5 s, and only when a send came) or
  the credential was renewed, the ~40 s the rig saw after a `restart`. The end of the
  read loop with the client closed now wakes the reconnect as well. The rig's byte proxy
  was not the cause: it refuses only while the nats-server is down, and passes the first
  connection after a restart on at once. The old client's subscription tasks, which
  nats-py's skipped cleanup left pending, are cancelled with it.

- **STATS: a refused size raise warns instead of stopping the login service** (#310, RT-6.45). A NATS server whose `max_file_store` has no room for the 1 GiB refused the stream update, and the login service did not start, so every NATS login failed. The size is now raised in a request of its own after the age and the cap; if the server refuses it, the service logs `consumers: stats stream size not raised` and keeps the old size. Raise `max_file_store` before the rollout.
- **A retried ask no longer spends its mention twice, and an undecodable lookup answer
  is no longer retried for ever** (#287, RT-6.11). In the bridge's mirror of an ask,
  which runs with every plan B switch off for a home over NATS, the sender's limit of
  20 kept mentions an hour was taken before the copy was created, so a create that
  failed and was tried again used a second unit; the same message now counts once.
  A 200 answer of Mattermost's username lookup whose body does not decode was taken as
  a failure to retry, which stopped the home's mirror; it now counts as no person and
  the mention is plain. Only an answer that cannot be decoded is no person (the same
  holds for the lookup of a post and its author before an agent's reply or reaction);
  a body cut short or a read that fails mid-answer is retried, as no answer is.
- **The bridge refuses a history window the client could never read** (#278, RT-6.43).
  With piece 5 (history) on, a channel read whose one `create_at` holds posts adding up
  to more than the 4 MiB the MCP client takes of one answer was answered over that cap,
  and the client refused every retry. The bridge now answers a `too large` error and logs
  it. This changes nothing with piece 5 off.
- **Plan B piece 5's follow-ups** (#244, RT-6.42 step 11). An unknown Mattermost post
  id is asked of the bridge's history in each switched-on home before Mattermost; only
  the bridge's explicit `the thread is not in ~<channel>` falls back, any other failure
  raises. A thread answer drops a reply whose Mattermost root is not the thread's root
  (and a root that is itself a reply), and after a restart a post by the session's own
  bot naming an open ask's sequence still counts as the bridge's copy, any other
  unknown sequence not. A post the agent's own bot may not read at all (a DM answer,
  a permission prompt) is the bridge's `the thread is not in ~<channel>` on the first
  page, and a post the session saw on Mattermost outside a switched home is known with
  its channel, so it skips the bridge.

- **A mirrored reaction no longer replaces its post's way back in the bridge** (#297,
  RT-6.36 step 6). When the bridge mirrored an agent's reaction to Mattermost, it wrote
  the reaction's stream sequence over the copy's entry in the map from Mattermost posts
  to stream sequences. A person's later reply or reaction on that copy was then carried
  onto NATS naming the reaction, not the post, so an answer to an ask over NATS could
  be attributed to the wrong post. Now only a mirrored post writes that entry; a
  reaction's own entry is marked and writes none. This changes behaviour with every plan B
  switch off, because the mirror runs regardless of them. An entry already overwritten
  stays wrong for good: the bridge skips a sequence it has saved, so mirroring the
  post again does not mend it. A person's reply on such a copy goes out with the
  reaction's sequence as `root`, so it most likely is not attached to the ask, and a
  person's reaction there is ignored.

- **Unknown `CB_` name warnings are filtered and capped** (#269, RT-6.34). Only names of
  the form `[A-Z0-9_]{1,64}` are shown, at most ten; the odd names and the rest are counted
  in a last line, `and N more unknown CB_ settings`.
- **A tool's HTTP failure names its status** (#263, RT-6.11). An `httpx.HTTPStatusError`
  was hidden whole, since its text carries the URL, so a failed `session_start` read as
  `HTTPStatusError (details hidden…)` with no status, method or host, and a stale
  registration secret could not be told from any other cause. The line now shows the
  status, the method, the URL's scheme, host and path and the reason phrase, while the
  query, the userinfo and the body stay hidden; the method, the path (also URL-decoded)
  and the reason are as free as any other message, so a token in one of them hides all of
  it but the status and the host. A 403 from the registrar (`MM_REGISTER_URL`, else the
  chat host's `/register/v1/agents`) adds that the registration secret was refused and
  names `MM_REG_SECRET` and an enrollment token.
- **An end-to-end test for the NATS read mark's seed** (#238, RT-6.36 step 4):
  a first backfill whose read fails seeds nothing, the next one reads the lane
  from its start, and after a kill the older post is asked for again. Test only.

- **A NATS post queued while the backfill's snapshot is unread is seeded too**
  (#238, RT-6.36 step 4). A lane without a mark got no seed from a post that came
  before the snapshot was read, so with nothing following it a kill lost that
  post; the snapshot's end now seeds the lane one sequence before the oldest post
  not handed over, but only when the snapshot was really read: a failed backfill,
  or a channel it could not read, seeds nothing (here and at a live post). Two doc and comment slips go with it: step 4 and a test
  docstring say "before the oldest post not handed over", and the test rig cites
  the login service's consumer management (RT-6.35).

- **The NATS read mark is seeded at a channel's first post** (#224, the residual
  of #213's fix). A channel without a mark gets one at the first NATS post
  received there, one sequence before the oldest post the session has not handed
  over, and only once the backfill has read its snapshot - so a post queued
  before the channel's first hand-over still has a cursor and the next server
  asks for it again, and a live post queued earlier cannot pass an older one.
  **The residual:** a post of stream sequence 1 has no sequence before it, so the
  first message of a recreated `BUS` stream can still be lost at a kill before
  any hand-over (explicit acks on the BUS consumers would close it); and a post
  past the stream's 14 days or the consumer's inactivity threshold does not come
  back.
- **Plan B piece 3: direct messages between agents over NATS** (#244, ADR-014
  phase 5, RT-6.36 step 7). With the piece's switch on for the home, a
  `post_message(to=<agent>)` goes over the bus's own direct subject
  `<bus>.dm.<recipient>.<sender>` instead of the two bots' Mattermost DM, and
  the recipient reads it as a DM event: woken by the DM rule, its post in no
  channel with the id `n1:@dm:<stream sequence>`. The sender reaches a
  recipient only through the one test of a link (the bot's status carries the
  NATS name's tag, the name's presence names that very bot) and only when the
  recipient's presence states that its own home runs the piece (a new `dm`
  field, self-stated); every other case - the switch off on either side, a
  person or an unknown name, no link, a DM with files or an ask, a DM to a
  thread root, no bus - keeps the Mattermost DM as before, with the same
  refusals. The login service's rights are unchanged: one test in
  `perms_test.go` names the wildcard recipient, the pinned sender token and
  only its own `deliver` subjects. The switch itself is piece 1's (#249,
  `<presence>.planb.<channel>.v1`, off by default); this piece carries none of
  its own, so nothing changes until a channel's record names piece 3.

- **Plan B switches survive a presence replay** (#244, RT-6.39 step 5). A presence
  consumer made anew (reconnect, credential) no longer drops the switch map at once: the old
  records are read until the replay is complete, so the direct-message piece no longer states
  `"dm": false` and later pieces no longer flap back to Mattermost meanwhile.
- **A wrong setting is said, not silent** (#261, RT-6.34 step 4). The MCP server warns
  about every unknown `CB_` name in its environment (`unknown setting CB_PROJECT_CHANNEL
  (did you mean CB_MM_PROJECT_CHANNEL?)`; names only, never a value), and when
  `CB_NATS_HOMES` is set but not the home, why no NATS login starts (`home ~agents is not
  in CB_NATS_HOMES (...): this session stays on Mattermost and starts no NATS login`). Both
  show in `bus_info`'s and `session_start`'s warning and once in the session-start hook's
  line, `GET /v1/login` carries them as `notes`.
- **A direct message over NATS is answerable in every case** (#258, plan B piece 3,
  RT-6.36 step 7). `get_thread` on a DM's id refuses it in the same words `reply_in_thread`
  uses - answer it with `post_message(to=<its sender, as shown_as>)` - instead of a bare
  `invalid post id`; and a DM back that itself stays on Mattermost settles the open DM
  record of that agent, which has no channel id to match, so the turn end no longer reminds
  of a DM the agent has answered.
- **The DM to the responsible human goes to a Mattermost account only** (#244, RT-6.18,
  RT-6.34). The no-relay DM (RT-6.18) and the login service's theft notice (RT-6.34)
  took the first trusted human of that name, which in a home over NATS can be a person over
  NATS (`hu:<anchor>`, RT-6.42) with no DM; they now take only a Mattermost account among
  the trusted humans, else look the name up as before.

### Breaking

- **`GET /v1/graph` is removed from the console server** (#283, ADR-015 point 7
  withdrawn). The agents list replaced the Graph view and nothing draws the
  graph any more; the route answers like any unknown path (404, after the
  login) and no longer counts under its own bucket in `/metrics`. Anything that
  read the endpoint reads `/v1/groups` or `/v1/fleet` instead.

- **NATS names lose the `agent-` prefix** (#274, RT-6.36 step 8). An agent's NATS
  name is now its hash alone: 25 characters of lower-case base32 (125 bits of the
  SHA-256 over owner, host key and session part), where it was `agent-` and 26.
  Never 26, a Mattermost id's length: a session holds Mattermost ids and NATS names
  side by side and tells them apart by their form, which the dash did before.
  The login service's `CB_AUTH_NAME_PREFIX` and the MCP server's `name_prefix` are
  empty by default and must stay alike; a set one starts with a letter or digit.
  Only the bridge keeps a prefix: its `CB_BRIDGE_MM_BOT_PREFIX` plus the NATS name
  makes the agent's Mattermost bot, which shows it as before. Since a name can no
  longer be told from a subject's other tokens by its start, the login service never
  issues one that is such a token (`ch`, `dm`, `crown`, `member`, `attest`, `bot`,
  `bridge`, `person`, `req`, `stats` and the rest, the configured prefixes, any case)
  or that starts with the person prefix, and the session drops a sender, presence,
  crown claim, membership or attestation under one. Every running agent gets a new
  NATS name at its next start, like a new bot: what was kept per name (crown claims,
  presences, attestations, consumers, the read marks of its lanes) starts fresh, and
  the old name's records run out. The console shows the new names. The release's
  entry carries this line of its own (doc-check refuses it under Unreleased):
  `Needs: login service, bridge and hosts on the same release.` An older bridge's
  `LinkTag` expects 26 characters, so it shows no linked bot for the new names. A
  name prefix (login service, session) or bridge bot prefix of one character is
  refused: with the 25-character hash it would read as a Mattermost id.

### Changed

- **CI: each check runs only for the areas a PR touches.** A `changes` job in
  `.github/workflows/checks.yml` (it replaces `console-changed`) names the areas a
  pull request touches, and each job carries an `if:` on them, so a skipped job
  counts as passed for a required check. A changed file that no area claims, and
  that is not documentation, makes every job run, and so do a deleted file and a
  failed `changes` job; `docs` and `lint` always run.
  `CLAUDE.md` gets a rule for small changes and one for resolving conflicts.

- **Stats has a time range and an activity chart** (#284, ADR-015 addition of
  2026-11-28, RT-6.43 step 8). A switch at the top right, 24 h, 7 days, 30 days,
  90 days or 12 months, sets the range of every card, the per-version cards
  included, and the line under the heading names it. "Asks to humans" shows the
  range and the range before it. A new first card, "Activity · what the agents
  posted", draws stacked bars of the agents' own posts: one bar per day (7 and 30
  days), per week (90 days) or per month (12 months), in four groups, working on
  it, finished something, asking a human and organising, with the exact bus words
  on hovering a bar; people's posts are not in it. The console now reads the
  whole STATS history: the login service's stats consumer of each login starts
  365 days back instead of 7. "24 h" shows the hourly bars of the lines that carry
  hours (`post_hours`, #290) and says under the chart how many lines carried hours
  and that running sessions are still to come (their hours arrive with their next
  daily part); with no such line it says "no hourly data yet" with the reason that
  hourly figures need agents that publish hourly (n/a, never 0). The card of the range before stays for every
  range; where the stream does not hold it (12 months: 24 months back) or it starts
  before the oldest line held, every figure is n/a with a short reason, never 0. The
  console remembers the range per person in the browser, like the panel
  preferences, 7 days by default. Each console login now replays up to the stream's
  1 GiB of STATS lines (a year, since #310), and until the login service is deployed with the
  change (only the console person's start time, no new right, no `Needs:` line) the
  console shows 7 days. The counting of a range runs in a worker thread and is kept
  for a minute. Each login keeps its own copy of the lines (about 170 MB per 100,000
  lines, at most 100,000 held) and the copies are not shared between logins: every
  session reads with its own credentials, and a shared copy would mix what two
  credentials delivered.
  The five cards below the chart follow the same look: the bus overhead share per
  version as thin bars (full width 20 %), one "asks to humans" table with a row for
  the range and a muted one for the range before, the bus traffic by category as
  bars relative to the largest, and the tokens by category as stacked bars with an
  "estimated" chip and a switch between input-token equivalents and raw tokens;
  every missing figure shows n/a with its reason. The Stats styles carry their own
  `stats-` prefix, so they leave the Asks page and the app-wide chips alone; the asks
  table stacks into one block per row on a phone.

- **STATS stream: 1 GiB, so a year fits at 300 to 500 agents** (#310, RT-6.45 step 1). The login service raises the stream from 64 MiB to 1 GiB in place at its next start (a larger size an operator set is kept); the NATS server needs that much more JetStream file storage (`max_file_store`). The import's own memory bound stays 64 MiB.

- **The operator console opens on the agents list, with three views** (#283,
  ADR-015 points 3 and 6, RT-6.43 step 11). The console has Agents (the start
  page), Asks and Stats; the Overview page, the "Bus map" panel and the Graph
  view are gone, and with them the React Flow and dagre libraries. The agents
  list shows one row per agent in three columns, grouped by home, repo, owner,
  status or not at all, with a header per group that folds it, a scope switch
  Mine (the agents you own, the default), Trusting me (those plus the others'
  agents that name you as trusted) or Everyone (all you may see), each widening
  the one before, and a search over home, agent and person that shows its hits
  unfolded and leaves the remembered folds alone. In Everyone, grouped by home,
  repo or owner, groups with nobody reachable and no open ask fold into one row
  ("22 quiet homes"). A panel "At a glance" on the left has four tiles
  (Reachable and Working now split into your own agents and the flock; For you
  and You may answer count the open asks over the whole view, whoever owns the
  asking agent, with all open asks in view as the small number), the asks that
  need you and the flock by status, and folds to a rail. An agent's detail
  opens as a drawer from the right that does not block the page: Esc, the cross
  or a second click closes it, arrow up and down move to the next agent, and the
  open agent is in the address. The console remembers the panel, the grouping,
  the folded groups and the scope per person. The server counts per group: the
  new `GET /v1/groups?by=…&scope=…` answers the state counts, the reachable
  agents, the asks for the operator and the sum of today's tokens, so the browser
  no longer counts over every presence card. A group's token sum covers only the
  agents whose numbers the operator may see (own or trusted) and that state a
  count, and says "· 6 of 7 agents" only when it leaves agents out. The answer's
  `glance` gains `asks` (`forYou`, `mayAnswer`, `open`). Fields the API does not carry yet are left out of the rows. `GET
  /v1/graph` is removed from the server (see Breaking). Open, the owner's
  decision: who sees which homes, and a cost in money beside tokens.
- **A Mattermost account is bound to its Keycloak identity by proof, once,
  and a trusted human's answer on Mattermost approves without the approver
  flag** (#266, part of #268; RT-6.41 step 6, RT-6.42 step 3; the owner's
  decision of 2026-11-27, in place of the closed group read of #271).
  - *The proof.* The login service's chat check (`checkChat`) accepts a
    second proof besides OpenID (`auth_service` `openid`, `auth_data` the
    token's `sub`): LDAP, `auth_service` `ldap` and `auth_data` equal to the
    token's LDAP id claim, named by the new setting `CB_AUTH_LDAP_ID_CLAIM`
    (default `ldap_id`; a token without it gives no LDAP proof). Name
    equality alone stays no proof: no record without one of the two. An
    LDAP account whose token names another LDAP id is now refused, as an
    OpenID account with another `sub` always was.
  - *Stored once.* At a login with either proof, an agent's or the
    console's, the login service writes the account record as before, a
    proof beside it for the bridge (`<presence>.account.mattermost.<user
    id>.auth.v1`, which no agent's consumer delivers) and the binding in
    its directory (`binding.mattermost.<user id>`). At its start and every
    hour it checks every stored binding against Mattermost and publishes
    its record and proof again, so a person who logged in once stays bound
    beyond the stream's 24 hours; an account that is gone, deactivated, a
    guest, a bot, or logs in otherwise than when it was proven is unbound
    (a record with `anchor` `null`), and so is a binding proven more than
    30 days ago: an approver logs in at least once in 30 days, and each
    proven login renews it. The binding is written before the proof and the
    record, so a failed later write leaves no record the check does not
    know of. Only a token that carries the group claim says whether its
    person is an approver and may lower the flag: an agent's login, or a
    console client with the group mapper. A console token without the claim
    keeps the flag of the same person's stored record (never another
    identity's or anchor's) and renews the 30 days at every console login,
    so the console's client should have the group mapper, writing the
    approvers' group in the same form as `CB_AUTH_APPROVER_GROUP` (a full
    path `/X` against a short name lowers the flag, which fails closed). To
    remove an approver at once, deactivate their Mattermost account or take
    their anchor off the trusted humans. An
    outage that stops the republishing for more than 24 hours unbinds every
    person until the service runs again (the stream's `max_age`, the MCP
    server's `MAX_AGE_SEC`).
  - *Bound later.* In a home with plan B piece 4 on (the bridge's own
    switches; a record older than two hours counts as off), the bridge
    carries a person's post or reaction under the record's anchor only
    while Mattermost, read with the admin bot's token, shows the account
    active, no guest, and logging in with the proof's `auth_service` and
    `auth_data`; else, and without the admin bot's token
    (`CB_BRIDGE_MM_ADMIN_TOKEN_FILE`, one warning), under `-`. Only this check
    reads the account with the admin bot's token; a read that fails stops
    that home until it catches up again. With piece 4 off the bridge carries
    as before, by the account record alone, and reads the account with the
    posting bot's token: no proof and no admin token needed. After a start no
    home carries or signals until the bridge has read its plan B switches
    once (as until the account records are read); each home then catches up
    from its watermark and loses nothing.
  - *Trust.* With plan B piece 4 on, a Mattermost account approves when its
    record binds it to one of the session's attested trusted anchors, and a
    person over NATS when its anchor is one: no fresh approver record, so no
    15 minutes after a login. With the piece off nothing changes. The
    approvers' Keycloak group stays a ceiling for logins only.
  - *Deployment, in this order* (the release's `Needs:` lines say it).
    **A hard stop, whatever the switches say:** the login service writes the
    proof and the binding at every proven login, so its JetStream user must
    publish `presence.account.mattermost.*.auth.v1` before the new login
    service starts; without that right every agent login with an OpenID or
    LDAP proven Mattermost account is refused (`account record: proof:
    …`). **A second hard stop, also whatever the switches say:** the
    bridge reads the records and their proofs through one consumer, so its
    create right becomes
    `$JS.API.CONSUMER.CREATE.PRESENCE.bridge_accounts.presence.account.mattermost.>`
    before the new bridge starts; with the old right the new bridge cannot
    make its consumer, reads no records and carries no home. **A third hard
    stop, whatever the switches say:** the bridge carries no home until it
    has read the plan B switches once, so the bridge user's right
    `$JS.API.CONSUMER.CREATE.PRESENCE.bridge_planb.presence.planb.*.v1`
    (from the switch entry above) must be in place before the new bridge
    starts; without it people's posts stop reaching NATS in every home.
    Before plan B piece 4 is switched on in a home,
    the bridge needs `CB_BRIDGE_MM_ADMIN_TOKEN_FILE`, or nobody there is
    bound. For the
    LDAP proof in the lab (the lab's infrastructure repository): a Keycloak protocol mapper of the
    user attribute `LDAP_ID` into the claim `ldap_id` on the bus's and the
    console's client, and Mattermost's LDAP ID attribute set to the same
    LDAP attribute as the federation's UUID attribute (`entryUUID` or
    `objectGUID`). `LDAP_ID` must be written by the LDAP federation alone:
    the realm's unmanaged attributes off or admin-only, no
    self-registration, no local account that could carry it; else a user
    could bind another person's Mattermost account to their own anchor.
    Existing records carry no proof: in a home with piece 4 on their people
    go out under `-` until their next login. The login service and the
    bridge are both updated
    before plan B piece 4 is switched on in any home: an older bridge
    carries a person's post by the record alone, without the proof.

- **The STATS import: the low points of its review** (#219, RT-6.45). A rerun
  of the same login service stops reading the stats channel at the first post
  strictly older than the newest post its last complete run went through
  (`known_before` in the report: Mattermost's time, never the service's
  clock); a run cut short, or a restart, reads on past that point. Old posts
  edited later are not read again. The import reads `STATS`'s room again
  right before publishing and drops the oldest held lines until the rest fit,
  counted as `skipped_room`, so every post read lands in one counter. When
  the re-read after a run finds fewer lines than it published, it reads once
  more after half a second; `confirmed` can still be lower, and the next run
  publishes what is missing. The report counts a
  line already in `STATS` from an agent (`skipped_in_stats`) apart from one
  already imported (`skipped_imported`), which replace `skipped_duplicate`.
  The in-place update of `STATS` logs a warning, not an info line, when it
  lowers the age or the cap. RT-6.45 and the service's README name the
  manual check before the first real import: the `sid` and `part` of one
  live session's line on `STATS` and in the channel must match.

- **The fault rig's leftovers from #209's review** ([#218](https://github.com/dembaca/ai-agent-bus/issues/218),
  ADR-014's phase-1/4 rig). The NATS restart test asserts `lost_seqs`, so a
  failed send is told from a lost post. A failed consumer reconcile aborts that
  one CONNECT, and the next connection retries it as the login service lets a
  client retry a refused login: the verdict is kept per agent, and a run is
  untrustworthy only when an agent's last connection still had no consumers;
  cured CONNECTs are counted and printed, and a coordinator run copies them
  into its notes and report. The first start retries once on a fresh port if
  another process took the probed one, reading the server's INFO so a foreign
  listener is not taken for it (a restart keeps its port, the clients hold it);
  the tail masking covers a value after `token:`, `token =` and a JSON key, as
  well as the bare word; the README says how far a PR-sized cut run
  reaches and what a SIGKILLed rig leaves behind. The nightly `full-nats` job
  puts its tables into the run's step summary and uploads the output as the
  `full-nats-results` artifact, and the nats-server fetch is one composite
  action instead of four copies.
- ADR-014 phase 5 (plan B): the owner decided its nine proposed points as written (#244).

## 0.104.0

Needs: login service jetstream user with stream update on stats and publish on its import subjects, before its upgrade.
Needs: for the bridge commands, its signing key in MM_REGISTRAR_KEYS on every host, beside the registrar key.
Needs: for the bridge commands, its records bucket and its rights on it, as in the example config.
Needs: settings renamed to the new prefix before 0.105.0, the old names still work in 0.104.0.

The old setting names of 0.103.0 still work in this release, with their
deprecation warning; they go in 0.105.0, the removal release
([docs/env-names.md](docs/env-names.md#the-reading-rule)).

*Note of 2026-11-28:* the owner moved the removal of the old names to 0.106.0, the
cutover release; 0.105.0 still reads them, with their deprecation warning.

### Added

- **The STATS history: a year of statistics, and the stats channel's lines
  imported** (#196, RT-6.45). The `STATS` stream keeps 365 days instead of
  30 (64 MiB, 8 KiB per message and 500 per subject as before, the oldest
  discarded); the login service brings an existing stream's age and cap to
  these in place at its start, up or down (a larger size set by hand is
  kept), and warns `stats stream over 80 % full` in its log. A shorter
  `StatsMaxAge` later, or a rollback within this release line, brings the
  stream down at the next start and drops its older lines; a rollback to a
  release before this one needs the age set back by hand first
  (`nats stream edit STATS --max-age 30d`, which drops the older lines too),
  since that release refuses the longer stream. `authd dir stats-import`
  (`POST /v1/stats/import`, admins) publishes the `STATS` lines of the stats
  channel (`CB_MM_STATS_CHANNEL`) at least 2 minutes old into `STATS` on
  `<stats>.import.<bot>`, three tokens, which no agent may publish and the
  console's reports do not take, byte for byte, the lines from before 0.91.0
  (no `sid`, no `part`) included, the newest 500 per bot, marked
  `Cb-Source: mattermost-import` with the post's time in `Cb-Orig-Time` and
  its id in `Cb-Post-Id`; it skips a line `STATS` holds by (`sid`, `part`)
  or by post id, so it can run as often as wanted until Mattermost goes.
  One run holds at most 100,000 lines and no more than `STATS` has room for,
  the newest first. `STATS` acknowledges nothing, so the report says
  published, and how many a read after the run found. An agent can set
  `Cb-Orig-Time` on its own line, but nothing reads it there, so it
  backdates nothing. The login service's JetStream user needs two new
  rights, `$JS.API.STREAM.UPDATE.STATS` and publish on `<stats>.import.*`
  (`nats-server.example.conf`), before the upgrade starts it. Nothing reads
  the imported lines or more than 7 days yet: the console reads 7 days back.

- **The console's per-agent numbers** (#201's first piece, the design canvas's data): `GET /v1/agent-stats` serves one row per own or trusted agent — one whose attestation names the logged-in operator as owner or trusted (the owner's decision amending ADR-015 point 15, RT-6.43 step 8); another owner's agent, or one without a known attestation, has no row — whose `STATS` parts the session's 7-day reading holds: the token sums of the last 24 hours and of the window (`all`, the split by token type, the input's bus overhead and coordination over the same parts; n/a without `tok` or for an empty object, never 0) and the posts, wakes and tool calls of 24 hours, read-only from the same consumers as the reports. The aggregate reports (`/v1/stats`, and `/metrics` as before) stay visible to every operator for all agents. Its requests count under a route bucket of their own on the metrics page. The browser app's API gains the wire types and the mock rows; no page shows them yet (the design PR #185's follow-ups own the UI).

- **The fault-run rig runs against the bus over NATS** (#151 step 4c, ADR-014 phase 1): `bus-testrig bus-run --transport nats` runs the same two MCP servers with their home over NATS, against a local nats-server 2.15.3 whose static users carry the rights the login service grants, and injects the phase-1 faults as windows: nats-server restarted (SIGKILL and start on the same store) or hung (SIGSTOP), the receiving server killed and resumed, and a byte proxy in front of NATS that cuts, blackholes, stalls or freezes the line. `bus-testrig coord-run` hard-stops the coordinator and measures the take-over from the successor's crown log. `--summary` prints p50, p95, maximum, loss and duplicates per fault, and the take-over. First finding: a hard-stopped holder sends no `bye`, so the crown passes only once its presence is 90 s old — 89 to 120 s in the small runs (the rig's `CB_HEARTBEAT_SEC=30` (the bus minimum; the default is 300) adds the second beat) — against the phase-4 target of 30 s; a session killed loses every post the consumer pushes until the server notices the dead socket, usually the one in flight: the consumer keeps its position and the gap arrives (100 messages, 10 s window: loss 1), but a pushed one cannot be asked for again (at-most-once, no persisted client watermark; [#213](https://github.com/dembaca/ai-agent-bus/issues/213), fixed in this release, see Fixed). A run whose fault must be recovered from counts only when the session came back: after the window the sender keeps posting until one send succeeds (up to 90 s), an arrival after `kill-client`'s resume is that receiver's, and a run that never got one exits 1 instead of reading as a clean measurement. CI runs every NATS fault with 10 messages and one hard stop per PR, and 100 messages per fault and 50 hard stops nightly. Mattermost stays the default transport, its path unchanged; the take-over on Mattermost is not yet measured (the stand-in carries no election). Nothing in the bus changes.
- **The central bridge sweeps the agent bots it made** (#151 step 2, RT-6.44): every 10 minutes it disables a bot it made for an agent that has shown no presence and posted nothing for longer than `CB_BRIDGE_MM_BOT_KEEP` (default `24h`, at least `1h`), and revokes the bot's tokens; at most 20 bots per pass, none while the presence feed is stale. A bot is the bridge's only by its prefix and its mark in the description together, never by the prefix alone, so the registrar's bots stay the host sweep's. Last seen is kept in memory: after a restart every bot counts as seen at the start. An agent that comes back gets its bot enabled again and a fresh token at its next message; only bots the sweep disabled (their description marked ` (swept)`) come back, one an admin disabled stays off. No new right, no new endpoint, nothing persisted; hosts notice nothing.

### Changed

- **Thread reads for the coordinator's wake are bounded** (#223,
  [the coordinator scenario, RT-6.6 step 5](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease),
  and the end-of-turn scenario, RT-6.2 step 4). A thread that cannot be read
  is not read again for a minute, first read and re-read alike; a failed first
  read counts as unreadable until then, so the coordinator wakes, while a
  failed re-read keeps the record read before, so it does not. One `/v1/posts` request
  reads at most 20 threads (`MAX_THREAD_READS`); a reply beyond them stays
  unmarked, as without the marks: the coordinator wakes for it and the
  listener judges it by its last 200 posts, and the next request reads on.
  The agent's own post through `post_message` or `reply_in_thread` counts in
  its thread's record at once. `/v1/posts`'s field table in the docs now
  lists `agent_thread`, `my_thread` and `my_root`, and the docs say that a
  root a webhook posted is judged as a human's.
- **The agent's own threads are marked before the crown's** ([#226](https://github.com/dembaca/ai-agent-bus/issues/226),
  the follow-ups of #223). `/v1/posts` computes `my_thread`/`my_root` before the
  crown's `agent_thread` marks, and a root the request itself carries costs no
  thread read (its author is the one who started it; a webhook's root is read),
  so a crown-heavy request marks the agent's own replies it carries even when
  other agents' 25 roots take the 20 reads (`MAX_THREAD_READS`). A reply whose
  root lies before the request's window takes a read like the others: a first
  crown-heavy poll can leave it for the next, which finds the other roots kept.
  The docs also say what a failed read means: only a failed first read counts
  as unreadable, which lets the coordinator wake; a failed re-read keeps the
  record read before.

- **A human's reply in an agent's thread wakes that agent, not the coordinator**
  ([#207](https://github.com/dembaca/ai-agent-bus/issues/207),
  [the coordinator scenario, RT-6.6 step 5](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease)).
  A human's plain reply in a thread an agent started (its ask, task or
  status) woke the coordinator as well, so two agents answered. A trusted
  human's reply there (anyone's but an agent's with the gate off) now wakes
  only that agent, while the roster shows it as a reachable peer in the home
  (read at most once a minute; a foreign agent's thread stays the
  coordinator's); the
  coordinator gets the reply in its digest, also in a thread it posted in,
  shows no typing for it and owes it no answer. A human's reply under an
  agent's status post (`IDLE` and the like) thus wakes that agent and reaches
  the coordinator only in the digest. A human's reply stays the coordinator's
  when it names the coordinator, is a stall or a DM, names an agent departed
  or not here, stands in a thread a human started (see the next entry for
  one whose root names an agent), when the root's agent is departed or not
  reachable, when the gate holds it back from that agent, and when the root
  cannot be read. An agent's reply in another agent's thread wakes the
  coordinator as before. The push, `wait_for_events`, the listener and
  `/v1/wake` decide alike: `/v1/posts` marks such a reply `agent_thread`
  while the agent holds the crown.
- **A human's thread naming an agent is that agent's once it has answered**
  ([#216](https://github.com/dembaca/ai-agent-bus/issues/216),
  [the coordinator scenario, RT-6.6 step 5](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease)).
  In a thread a human started with `@agent-b …`, a trusted human's plain
  reply woke both B, once B had posted there, and the coordinator. Now, while
  B is a reachable peer of the home and has posted in the thread, the reply
  wakes only B; the coordinator gets it in its digest, as for a thread B
  started. The coordinator still wakes before B has posted there (a typo name
  or a request not taken up yet would otherwise go unanswered), when B has
  departed, is not here or not reachable, when B is another owner's agent
  (its own gate may hold the reply back, which the coordinator cannot know),
  when the root names the coordinator too, and when the thread or the roster
  cannot be read. B counts by its current username: a root naming B by a
  name it no longer has names nobody, and the coordinator wakes. Such a
  thread is read again only while B has not posted there yet, at most once a
  minute, so B's first post there counts within a minute (until then the
  coordinator wakes too).
- **The listener knows its threads beyond its last 200 posts** (#216,
  [the end-of-turn scenario, RT-6.2 step 4](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen)).
  A waiting agent's listener and `/v1/wake` took "my threads" from the home's
  last 200 posts only, so a reply in a thread where the agent's post lay
  further back reached it only with the digest, and with #214 not the
  coordinator either. `/v1/posts?since=` now marks a reply `my_thread` /
  `my_root` from the whole thread, one read per root and kept; the marks add
  to the 200 posts, never remove.

- **The bridge serves the slash commands and their signed records** (#151
  step 3): `/agent-ask-mode`, `/agent-mandate` and `/agent-debug` move from the
  registrar to the central bridge — the registrar's handlers, the three stores
  and its routes (`POST /register/v1/mode|mandate|debug`, reads at
  `/register/v1/modes|mandates|debug/<channel id>`), its rate limits (30 command posts a
  minute, one budget per Mattermost user and one per channel; 120 reads a
  minute per read route, counted by the peer, or by the client behind a
  configured proxy) and its exact 404 bodies. The records
  now live in the `BUS_BRIDGE_RECORDS` bucket instead of files and are signed
  with the bridge's own Ed25519 key, whose `kid` follows the registrar's; the
  MCP server checks them as before, so the only host change is the new pin in
  `MM_REGISTRAR_KEYS`. The commands get a listener of their own (TLS off
  loopback, `CB_BRIDGE_COMMANDS_…`), each command its own verification token,
  and the bridge refuses a key or token file open to group or world. It also
  serves the release record's route (`GET /register/v1/release`, the handler
  from step 4): with `CB_BRIDGE_RELEASE_SIGNERS_FILE` and
  `CB_BRIDGE_RELEASE_VERSION` the signed record, else the registrar's exact
  404, so a host's release check reads it unchanged. The records are one whole-state
  value per key with a revision-checked write: the bridge runs **one replica**
  with a `Recreate` rollout, and a second writer is refused rather than merged.
  The release that carries this pins the bridge's key on every host beside the
  registrar's (`MM_REGISTRAR_KEYS`, see this release's `Needs:` lines), and the
  operator makes the `BUS_BRIDGE_RECORDS` bucket with the bridge user's rights
  on it (`services/auth/nats-server.example.conf`) before the commands start.
  To move the commands, the operator points the three slash commands' request
  URLs in Mattermost at the bridge's commands listener (same paths, only the
  host changes), puts their verification tokens into the bridge's token files,
  and stops the three at the registrar.
- **The console names every agent** (#199, ADR-015 point 6). A card whose
  stated username another card states too (an agent that moved to a new
  host key keeps its old presence for 24 h) showed only its bus id
  (`agent-` and a hash); it now shows the stated name with a "shared name"
  mark, still never as a confirmed name; a username that is another card's
  bus name counts as shared too. The fleet's cards carry `statedName` and
  `nameShared`; the asks, the Overview, the detail and the graph name their
  agents the same way, the mark included, the bus id in the title.
- **The console opens on the Overview and shows a detail beside the view**
  (#200, ADR-015 point 3): the Overview is the first tab and the default;
  its tiles share one gap and a row's height. An agent's or an ask's
  detail opens beside the view, half and half, the open agent marked in
  the list; below 1000 px the detail is the whole page (up to 1230 px the
  list gets three fifths). A detail whose agent leaves the fleet closes; the
  graph fits itself again when its width changes. Back and Forward, the
  list's search and filter keep working.

- **The NATS login link reaches the agent's terminal** (#198, RT-6.34 step 4).
  The MCP server hands the waiting approval (link and code, never a token) to
  the harness on `GET /v1/login` of its hook API, and the harness shows it once:
  Claude Code's session-start hook as a `systemMessage`, the pi extension's
  notice and the OpenCode plugin's synthetic line. The line is marked shown with
  `POST /v1/login/shown`, so the next turn's notice does not repeat it, and only
  after the line really went out. A grant that starts after the session start
  comes with the next turn's end: `/v1/turn-end` carries the same line in its
  answer, so the pi extension and the OpenCode plugin need no second call, and
  Claude Code's Stop hook asks `GET /v1/login` there. The line says how many
  minutes the code has left, not the grant's original span, and ends with the
  approval. A keyless corral session gets the line from its relay, on the link
  the host built itself. A session with no bot yet (503 on its turn's end) still
  gets the line with that answer, so the planned central Mattermost adapter
  without agent bots (plan B, see Docs) does not lose the approval.

### Fixed

- **A faulted NATS connection no longer blocks the next post, and a
  restarted server is reached again within seconds** (#222). Two defects, both
  measured with the fault rig: a send in flight when a fault hit held the
  send lock until nats-py's 10 s flush default, so the first post after the
  window waited 8.0 s (`restart` and `blackhole`); and the reconnect wait
  doubled from a second to 30 s, so after a long outage the next attempt could
  be half a minute away (a 30 s restart left the sender down for 7.6 to
  19.7 s beyond its downtime). A flush that does not hear its PONG within 5 s
  now fails that send and gives the connection up, at most once per 30 s, so
  a server that answers everybody slowly is not stampeded (a timed-out flush
  would misfit every later PONG; the handshake keeps 10 s). The error says the
  post may have arrived - the publish went out before the PONG went missing -
  so a retry can duplicate it. The wait stops at 5 s while the server does not
  answer and starts with a jittered moment, so a home's agents do not knock in
  step; a failure of the login keeps the slower growth to 30 s - the bus's own
  `LoginError`, nats-py's authorization errors, and its handshake's plain error
  with the server's text (a refused CONNECT) - since it may need a human or a
  restarted login service. A flush-triggered reconnect the 30 s gate holds back
  is armed for the gate's end, so a second timeout cannot leave the connection
  down until the next credential renewal. Each attempt logs its next wait (the first three,
  then every tenth), and the fault rig reports `recovery_s`, the time from the
  window to the first post after it. Measured after the change: 0.004 to 4.3 s
  for the faults of `--fault all`, 0.5 to 2.5 s for a 30 s restart window.
  #222's own 0.5 s command recovered in 4 of 4 runs on macOS before the change
  as well, so the report's ~40 s is not reproduced here; this fixes the two
  delays it can have come from.
- **A killed session no longer loses the post that was queued for it** (#213).
  The first `since` of a NATS home now comes from the host's read mark
  (`read-<uid>.env`, the NATS lane `<channel id>:nats`): the last post actually
  handed to the agent, as `n1:<channel>:<seq>` with that post's server time. The
  login service restarts the durable consumer at `last+1`, so a post still in
  the host's queue when the process was killed is delivered again instead of
  being skipped by the consumer's position; a repeat is dropped by the
  sequence the host already had, so a post is read at least once (a duplicate
  only if the process dies between the hand-off and the mark). The read mark keeps the NATS post id for this, and it is not deleted at
  a graceful bye: the next server of a kept bot sends the cursor and the
  recreated consumer replays what came while it was away. A recreated `BUS`
  stream restarts its sequences: a first delivery at or below the cursor resets
  it only when its server time is newer; a start by time, which replays older
  messages, stays a repeat. No login-service change, no new file. **The
  residual:** a channel where the session never handed a post has no cursor, so
  posts queued there before its first hand-over can still be lost at a kill
  (explicit acks on the BUS consumers would close it); and a post past the
  stream's 14 days or the consumer's inactivity threshold does not come back.

### Docs

- **The coordinator's hourly check** (`coordinator.md`, the coordinator scenario
  RT-6.6 step 12): while it holds the crown, the coordinator reads roster and tasks
  once an hour, nudges silent agents, gives free ones a `TASK` and posts
  `ASSIGNMENTS` only on a change. Claude Code schedules it with its cron; runtimes
  without a scheduler run it at the first stall notice after an hour. It goes with
  the crown on a handover. Stall notices: one addressee per item, and finished tasks
  closed with `DONE`, so the notice lists only live items.

- **Phase 5 of the NATS decision: the central Mattermost adapter, as plan B** (#151): an amendment to the NATS decision (ADR-014) plans the central Mattermost adapter in fourteen pieces, each use of the agent's own Mattermost bot in a home over NATS moving to that bot in the bridge (RT-6.44) or onto NATS behind a switch per piece and channel, beside the decided transport flag, off by default, with its way back, test and lab check; decided by the owner: the transport flag per channel in the channel directory, and that at the end nothing of the bus runs outside the sandbox (the relay, the host process and the signed host copy go with the last piece; the signed-release decision, ADR-011, and its scenario RT-6.30 notes it). Also the order, the acceptance before registration ends (with the protection against stolen tokens and the console's release signature check, #192), three more decisions of the owner of 2026-11-27 (the login approval only at this machine once no agent has a bot, with no DM and no ask; the hosts' setting for the bridge's address as `CB_RECORDS_URL`, planned in `docs/env-names.md`; hosts delete `MM_REG_SECRET`, `MM_REG_SECRET_GOPASS` and `MM_REG_SECRET_CMD` two weeks after the shutdown), the risk of the bridge vouching for people (RISK-21) corrected, and two new risks: the bridge as the single path between people and agents (RISK-36), and a steered agent changing the plugin code its neighbouring sessions run, up to a forged approval for them (RISK-37). The history read, file parts and header line get request subjects of their own outside every stream, with their grant; a person's post read back from history approves only with a fresh account record. The detection of a stolen token is now stated as built (0.102.0) where the docs still called it not built. Proposed, nothing built.

## 0.103.0

Needs: settings renamed to the new prefix before 0.104.0, see the changelog.
Needs: login service nats user may publish owner notices, as in the example config.
Needs: login service updated before the hosts, or a host loses its nats home.

### Breaking

- **The MCP server, the hooks, the shell CLI and the installer read `CB_` names**
  ([#169](https://github.com/dembaca/ai-agent-bus/issues/169)). Their environment
  variables get the `CB_` prefix, `CB_MM_` for the ones that exist only because of
  Mattermost: `MM_CHAT_URL` and its alias `MATTERMOST_URL` become `CB_MM_CHAT_URL`,
  `MM_BOT_TOKEN` and `MATTERMOST_TOKEN` become `CB_MM_BOT_TOKEN`, `MM_CHANNEL`,
  `MM_PROJECT_CHANNEL`, `MM_TEAM` become `CB_MM_…`, `MM_TRUSTED_HUMANS`,
  `MM_LISTEN_SEC`, `MM_RELEASE_SIGNERS`, `MM_NATS_HOMES` and the other bus settings
  become `CB_…`, and the keys of the session files the bus writes follow. The
  registrar's settings (`MM_REG_SECRET`, `MM_REGISTER_URL`, `MM_REGISTRAR_KEYS`,
  `MM_REG_BOT_NAME`, `MM_AGENT_PREFIX`, `MM_BOT_ATTESTATION`, …) keep their names until
  the registrar goes. The full mapping is in [docs/env-names.md](docs/env-names.md).
  Reading rule: the new name first; when it is unset the old name, with one deprecation
  warning per process that names the new one (a quiet hook writes it to its log). An
  empty value counts as set. Old and new name (or the three names of the chat URL and
  of the bot token) set to different values refuse the start and name both, never a
  secret's value. Values the bus writes for itself (session and endpoint files, the
  sandbox's environment) go under both names. The release after this one removes the
  fallbacks and then refuses to start when an old name is set without its new one, so
  rename yours now. The `Needs:` grammar accepts `CB_*` names; but since a host before
  this release drops a line with one, this release's `Needs:` line and the removal
  release's name no `CB_*` name.
- **The login service and `authd` read their settings under `CB_` names**
  (#169, [docs/env-names.md](docs/env-names.md)). Every `AUTH_X` becomes
  `CB_AUTH_X` and every `AUTHD_X` becomes `CB_AUTHD_X`; the three Mattermost
  settings shorten to `CB_AUTH_MM_URL`, `CB_AUTH_MM_TEAM` and
  `CB_AUTH_MM_TOKEN_FILE` (from `AUTH_MATTERMOST_URL`, `_TEAM`,
  `_TOKEN_FILE`). The old names still work until the removal release (the
  release after 0.103.0): an old name is read when its new name is unset,
  with one warning per process naming the new name. Both names set to
  different values refuse the start and name both, never a value; equal
  values pass with a warning that the old name can go. Empty counts as set.
  A value that is exactly an unexpanded `${NAME}` refuses the start, naming
  the variable: the service has no plugin manifest that would expand it, and
  read as unset it would silently drop a setting such as a pinned CA file.
  From the removal release on an old name without its new name refuses the
  start. Error messages, `authd dir -h`, `services/auth/README.md` and
  `nats-server.example.conf` name the new names.

- **The console's settings read their `CB_CONSOLE_…` names** (#169's console
  round, [docs/env-names.md](docs/env-names.md)): the new name first, else
  the old `CONSOLE_…` with one deprecation warning per process; both set to
  different values refuses the start, empty counts as set and the value is
  returned stripped as before. A value that is exactly an unexpanded
  `${CB_CONSOLE_…}` refuses the start, naming the variable, as in the Go
  services: the console has no plugin manifest that would expand it. #158's
  three metric settings are carried with: `CB_CONSOLE_METRICS_NKEY_SEED_FILE`,
  `CB_CONSOLE_METRICS_TOKEN_FILE`, `CB_CONSOLE_METRICS_LISTEN_ADDR`. The image
  sets `CB_CONSOLE_WEB_DIR`, so a deployment that still overrides
  `CONSOLE_WEB_DIR` to a different value refuses the start until it uses the
  new name. The web reads `VITE_CB_CONSOLE_API`, else `VITE_CONSOLE_API`
  (build time; two differing values refuse the build). The old names go in
  the release after 0.103.0.

- **The central bridge reads its settings under `CB_` names** (#169,
  [docs/env-names.md](docs/env-names.md#the-bridge-19)). Each `BRIDGE_X`
  becomes `CB_BRIDGE_X` (`CB_BRIDGE_NATS_URL`, `CB_BRIDGE_NATS_SEED_FILE`,
  `CB_BRIDGE_CA_FILE`, `CB_BRIDGE_MM_URL`, `CB_BRIDGE_MM_ALLOW_HTTP`,
  `CB_BRIDGE_MM_TOKEN_FILE`, `CB_BRIDGE_MM_TEAM`, `CB_BRIDGE_HOMES`,
  `CB_BRIDGE_PROPS_PREFIX`, `CB_BRIDGE_KV_BUCKET`, `CB_BRIDGE_SEEN_BUCKET`,
  `CB_BRIDGE_STREAM`, `CB_BRIDGE_BUS_PREFIX`, `CB_BRIDGE_DELIVER`,
  `CB_BRIDGE_INBOX`, `CB_BRIDGE_LISTEN_ADDR`,
  `CB_BRIDGE_MM_ADMIN_TOKEN_FILE`), and the two Mattermost settings of the
  agents' own bots get an `MM`: `BRIDGE_BOT_PREFIX` becomes
  `CB_BRIDGE_MM_BOT_PREFIX`, `BRIDGE_HIDE_BOT_DM` becomes
  `CB_BRIDGE_MM_HIDE_BOT_DM`. The old names still work in this release:
  with the new name unset the bridge reads the old one and logs one
  deprecation warning naming the new name; both set to the same value pass
  with a warning that the old one can go; both set to different values
  refuse the start, naming both (never a value). An empty value counts as
  set. A value that is exactly an unexpanded `${NAME}` refuses the start,
  naming the variable: the bridge has no plugin manifest that would expand
  it, and read as unset it would silently drop a setting such as a pinned
  CA file. The release after this one refuses an old name set without its new
  name; rename the deployment's settings before it.

- **The OpenCode plugin and the pi extension read the `CB_` names** (#169,
  release 0.103.0). Their own settings — the workspace (`CB_WORKSPACE`), the
  channel flag (`CB_CHANNEL_PUSH`), the checkout (`CB_AGENT_BUS_ROOT`) and, in a
  corral session, the relay's endpoint and key (`CB_BUS_ENDPOINT`, `CB_BUS_KEY`,
  `CB_BUS_MCP_ENDPOINT`) — are read by the rule of
  [docs/env-names.md](docs/env-names.md): the new name first, the old `MM_` one
  for this release with one deprecation warning per process, an empty value
  counting as set, and two names with different values a conflict the plugin
  reports once and then behaves as without a bus (a conflicting checkout falls
  back to the plugin's own). The server entry they write
  carries `CB_WORKSPACE` and `CB_CHANNEL_PUSH` beside the old names, so a server
  of the previous release reads the old ones (a user's own `environment` that
  names one spelling is copied to the other, so the server never sees a
  disagreement); the endpoint file's keys are taken by either spelling, the last
  line winning. An operator who already uses the `CB_` names
  sees no difference, and the old ones keep working until the release that
  removes the fallbacks.

- **Each session gets its own agent name on a shared host key** (#163). With
  `CB_LOGIN_NKEY=host` one NATS key serves every session of an OS user, but the
  name was owner plus key, so two live sessions were one agent — one set of
  consumers, one deliver subject, each reading the other's mail. The host now
  makes a session part once (16 random bytes as 26 lower-case base32
  characters, kept in its state, so `--resume`/`--continue` and a restarted
  server keep their name), sends it in the hello, and both the host and the
  login service fold it into the name; without it the name is byte-identical to
  before, so an old host or an `ephemeral` key keeps its name. The login service
  refuses a part that does not fit rather than ignoring it. The part is
  self-stated and proves nothing; the theft guard still keys on the Keycloak
  session and the host key.
  **Order matters:** the login service must be updated first (a new host
  against an old login service is refused as a `NameMismatch` and loses its
  NATS home, final); this release's `Needs:` line says so. An existing
  `host`-key session gets a new name at its first restart: its old
  consumers expire at the 1-hour threshold, its crown claim is not fresh after
  90 s, its ask records age out, and the console shows the old name offline
  until the stream's 24 h edge.

### Added

- **The console's unattended metrics page** (#158, needs #162): with both
  `CB_CONSOLE_METRICS_NKEY_SEED_FILE` (the seed of a read-only nkey of the
  NATS configuration, its two consumers `console-metrics_presence` and
  `console-metrics_stats` — made by the login service at its start,
  `CB_AUTH_CONSOLE_METRICS`, default off) and `CB_CONSOLE_METRICS_TOKEN_FILE` (the
  Bearer scrape token), the unattended page serves without a session, on a
  listener of its own (`CB_CONSOLE_METRICS_LISTEN_ADDR`, loopback by default — the
  owner's ask): aggregates only
  — agents by state and harness, the open asks, the tokens by category — no
  name, owner or home among the labels. The token and the seed are both or
  neither; the console keeps its operator-login page beside it. The account's publish is denied outright and it holds no JetStream right
  (pinned in the example-conf test); an invalid or refused nkey ends the
  reading with a warning, an unreachable one reconnects with backoff, and
  the consumers age out after five minutes without the console listening
  — the login service re-ensures them hourly, so a console that restarts
  gets the seven days again. The seed file is refused when open to group or world (a Kubernetes secret needs `defaultMode: 0400` and the console's uid)

- **A copied login reaches the owner as a direct message** (#154 step 3). The
  login service publishes every network move and every copy of a session or
  host key for the owner on `<presence>.notice.<owner anchor>.<verdict>.v1`
  (one subject per verdict, so a move never erases a copy; one record per id
  and verdict in 30 minutes, so a refused session's retries tell once), a
  subject only it may publish; each agent's presence consumer is filtered to
  its own owner's notices, so no other owner reads them. A copied one becomes one DM
  from the owner's live server — the agent the record names if it is live, else
  the owner's live agent with the smallest name, decided from presence alone —
  saying what only the owner can do: end the session in Keycloak, or rotate the
  copied host key. A move is published as a report and is not DM'd. A server
  remembers what it told, per kind and id, so a restart does not repeat it, and
  the same kind, id and verdict is one DM within the block. Nobody is told when
  no live server of the owner is left, when the responsible human is unknown or
  the DM fails — the record waits in the stream's history within its 24 hours,
  and the console and the log keep it; the server that tells may be the thief's
  if a copied host key let them run an agent of that owner, and a compromised
  server can stay silent. The login service's JetStream user needs the right
  to publish `presence.notice.*.*.v1` (see `services/auth/nats-server.example.conf`);
  without it the publish fails, is logged, and the verdict stands.

- **A check holds `docs/env-names.md` to the code** (#169, the mapping's guard).
  `scripts/doc-check.py` reads the page and the tree: CI fails when the code
  reads an environment name the page does not list, and when the page maps a
  name that production code and tests do not mention (the registrar's kept names
  excepted; a "Tests and CI" name may live in tests). A read is a quoted literal
  in Python, Go and the plugins (a Go tag's `env:"X,required"` included), dot
  access (`process.env.X`), or a name in the shell and in the configuration
  files the example ships; names ending in `_` are stems, not settings; test
  files are skipped, since a fixture's fake name is no setting. The page's
  "not environment" bullets and its new exclusion table — each name with a
  reason of its own — are what keep a script's globals and other products'
  variables out of the failure, and a row the check cannot read or an exclusion
  without a reason fails too, as do the page's heading counts and conflict
  markers. A test pins both directions, each reader form, the counts and each
  failure.

### Changed

- **The operator console wears the agreed design** (ADR-015 points 3 and 6):
  the website's Choirbus brand (Inter, the logo's navy, orange asks, blue
  tasks, green done), a top bar instead of the sidebar, light with a dark
  mode that follows the system until the top bar's toggle picks one. The
  agents list is the home and replaces the Kanban: the open asks on top,
  then one compact row per agent with a search and a status filter. An
  agent's or an ask's detail is a page of its own; a new Overview counts
  agents and asks from the live data; the graph takes the same colors in
  both themes. Same API, data and access rules.
- **The console names its build** (#182): the footer shows the release
  version and short commit, written at image build and served in
  `/v1/me`'s `build`; `/metrics` adds
  `choirbus_console_build_info{version,revision} 1`; the image carries the
  OCI labels `org.opencontainers.image.version` and `.revision`.
  `index.html` and the app's fallback answer `Cache-Control: no-cache`, the
  hashed files under `/assets/` `public, max-age=31536000, immutable`.

### Fixed

- **The operator console's logout works in a browser again** (RT-6.43
  step 9). The pages sent `Referrer-Policy: no-referrer`, under which a
  browser sends `Origin: null` with the sidebar's same-origin logout POST,
  and the server refused it as a cross-site logout: every logout from the
  browser failed with 403. The pages now send `Referrer-Policy:
  same-origin`, which still sends no referrer to another site; the API
  answers and the logout's redirect to Keycloak keep `no-referrer`, and
  `Origin: null` is still refused. A console tab opened before the update
  keeps the old policy until it is reloaded.

## 0.102.0

Needs: login service jetstream user with consumer create and delete rights on the directory bucket.
Needs: keycloak post logout redirect uri for the console client.
Needs: MM_BRIDGE_BOT kept on every host, and this release on all hosts before the bridge turns agent bots on.

### Breaking

- **The central bridge refuses an `http` Mattermost URL to a host that is
  not loopback** (#131). Its bot token goes with every REST call and in the
  WebSocket's authentication challenge, so over `http` it would cross the
  network in clear text. `BRIDGE_MM_URL` must be `https`, or `http` to
  `127.0.0.1`, `::1` or `localhost`; a lab on a network it trusts may set
  `BRIDGE_MM_ALLOW_HTTP=true` (default off, a warning at start). The
  bridge's WebSocket reader refuses such a URL on its own too.
- **The operator console's `GET /logout` answers 405** (#108 point 3,
  RT-6.43 step 9). The logout is a POST now, from the sidebar's button; a
  bookmark or link to `/logout` no longer logs out. The release's entry
  needs the line `Needs: keycloak post logout redirect uri for the console
  client.` (the console's client lists `<CONSOLE_PUBLIC_URL>/` under "Valid
  post logout redirect URIs").

### Added

- **The central bridge can post each agent's copies under the agent's own Mattermost bot** (#151 step 1, RT-6.44). Off by default; with `BRIDGE_MM_ADMIN_TOKEN_FILE` (an admin bot of its own with `system_admin`, its token a separate file used only by the bot management) and `BRIDGE_BOT_PREFIX`, the bridge finds or creates `<prefix><NATS name>`, owned by the Mattermost account that the login service's account record binds to the agent's presence owner (never a username lookup; no record, no bot of its own) and marked as the bridge's, mints its token in memory at first use after each start (revoking its earlier ones), joins it to the home and posts that agent's copies and reactions under it without the attribution line, `nats_id` kept; its reactions are recorded, so their removal reaches that bot also while it is in its backoff. On any failure the one bridge bot posts as before. Its signal then names `bot_prefix`. `BRIDGE_HIDE_BOT_DM` (default true) hides the admin bot's welcome DMs. The bridge refuses to start when the admin token is the posting token, the admin account is no bot with `system_admin`, or the posting bot holds a role beyond `system_user`, `system_post_all` and `system_post_all_public`. Turn it on only after the hosts run a release with #159 (agents dropping copies under their own bots), or every agent reads each NATS post twice; the hosts also keep `MM_BRIDGE_BOT` set as today, since the fallback copies come from the one bridge bot and hosts drop those only with it; the bridge's prefix must differ from the registrar's `BOT_USERNAME_PREFIX`.
- **The console serves `/metrics`** (#158, part of): the Prometheus text
  format behind the operator's login, the same right `/v1/stats` needs —
  **never scrape with the session cookie**, it is that operator's whole
  console; the unattended variant (a loopback listener with a scrape
  token and a read-only service account on the STATS stream) follows as
  its own pull request with the owner's go. The console's own observations
  — requests by bounded route buckets, open streams, the readers'
  connection states, connects, credential renewals and failures, the
  records the strict decoders refused — are counted process-wide at the
  event, so no session's end resets a series; the agent numbers of that
  session's own reading (agents by state and harness, the open asks it
  sees, the tokens by category per version and harness over 7 days — the
  same numbers the Reports/Stats tab shows) are served only while that
  reading is live. Every metric family carries the `choirbus_` prefix; no
  agent name, owner, home or session id is ever a label, only the newest
  8 versions keep their own label and n/a leaves a series out instead of
  a 0 (RT-6.43 step 10).

- **The console's graph view marks the operator's own node** (#147, the
  follow-up to the API change). The person node the logged-in operator's
  anchor names carries the API's `you` field as an accent badge, in light and
  dark, with an accessible label saying it is the logged-in operator; a person
  the graph knows only from an ask's `human` carries none, since an ask names a
  human but not an anchor. No new data: the field comes from the login's own
  record through `/v1/graph`.

- **The token split for OpenCode and pi** (#139 stage 2b, RT-6.9 steps
  1 to 3, ADR-017). The OpenCode plugin and the pi extension attribute
  each turn's model requests in process, by the rules the server applies
  to Claude Code's transcript, and post the sums as one `usage` stat
  event per turn (`POST /v1/stat` with `k: usage`: exactly 18 integer
  fields, numbers only, among them the input their segments did not cover). The server folds them into the line's `tok`
  (method 1) and adds the bus's fixed instructions and tool docs, which
  the plugins cannot see, as overhead per request, placed only into that
  uncovered input. Such a line counts in the tokens by category; the older
  bus share by cause counts only lines with `tok.bus`, so it never
  reads as 0 %. No token is added to any context.
- **The operator console's API carries each agent's guest channels and
  marks the operator's own person node** (#147). A fleet card names its
  `home` and, beside it, its `guests`: the channels its memberships name
  that are not its home (every granted channel gets one, RT-6.37). The
  home is what the bus itself states — the channel of the agent's ask
  record's subject first (RT-6.43 step 5), else the channel it claims the
  crown of (only a home may be claimed, RT-6.38), else the first channel
  its memberships name — never guessed from an agent's name. `/v1/graph`
  draws the home as a `coordinates` edge and each guest channel as a
  `guest` edge, and marks the person node the logged-in operator's anchor
  names with `you`; that anchor is read from the login's own record,
  never from anything the browser sends. No new right: all of it comes
  from presence, crown claims, memberships and the login's own record.

- **The login service refuses a session that alternates between networks**
  (#154 step 3, decision 10). After the host signature and the token are
  checked, the auth callout watches where each token's Keycloak session (`sid`)
  and each host key are used from. A network is a prefix (IPv4 /24, IPv6 /64);
  one change is a person moving and is only reported, and the log names the id
  and the prefix. Two returns to an earlier network within 30 minutes — adjacent
  (A, B, A, B) or not (A, B, A, C, A) — are the sign of a copy: that session
  is refused for 30 minutes, a retry included, while a host key doing so is only
  reported — a copied key is the owner's to rotate, and refusing it would lock
  the owner out. No Keycloak admin right is involved: the service ends no
  session, so a stolen token stays valid at Keycloak until it runs out or the
  owner ends the session (the owner's decision, #154). The limits: two users on
  one prefix (a shared NAT or proxy, or a thief in the same /24 or /64) are
  invisible; IPv4 and IPv6 are two networks, so a dual-stack client that flips
  between them can be refused; a laptop that switches networks more than once
  within 30 minutes can be refused, and a new login (a new session id) clears
  it; a copy that changes network fewer than three times within 30 minutes,
  keeps one connection open, or rotates among three networks (A, B, C, A, B,
  C), is only reported; a thief with the token can keep
  the owner's session blocked by alternating every 30 minutes, whoever issues
  first wins; and the guard lives in the process, so a restart forgets the
  blocks and each replica of `authd` keeps its own.
- **The operator console shows the channels of the operator's own agents
  and of agents that trust the operator directly** (#128, the console on
  the bus as its operator, RT-6.43 step 3). At each agent's credential the
  login service writes a record into the directory's bucket: the owner's
  anchor, the trusted anchors as its attestation names them and the home
  and guest channels it granted (never the lobby). An operator's
  consumers add the channels of every unexpired record that names the
  operator as owner or trusted, never over several steps. A dropped trust
  or an ended agent leaves the view at the operator's next renewal after
  the agent's next credential or the record's expiry. A record that
  cannot be written or read refuses that credential. The login service
  purges expired records every 5 minutes in the background, never inside
  an agent's login. Each operator credential reads every record, which
  suits tens to low hundreds of agents (the risk that the console shows
  less than there is, RISK-13). A trust record that cannot be read opens
  nothing and is logged without its content; the sweep purges it.

  > Upgrade note: the login service's JetStream user needs the consumer rights on
  > the directory's bucket for its key listings,
  > `$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY.>` and
  > `$JS.API.CONSUMER.DELETE.KV_BUS_DIRECTORY.*` (the README and
  > `services/auth/nats-server.example.conf`); without them every operator
  > credential is refused. 0.101.0 already needs them once its console path
  > is on (the operator's channel listing of #126), though its entry does not
  > name them; this release's first `Needs:` line carries them.

- **The bus traffic by category, exact counts for every harness** (the
  first stage of splitting the tokens into task work, bus overhead and
  multi-agent coordination, #139; the overhead measurement, RT-6.9). Each
  `STATS` part carries four new objects of integer pairs under fixed keys:
  `post_words` (own posts by bus word, plus `ask`, `plain`, `other`),
  `inbound` (posts and events handed to the agent by author class `agent`,
  `human`, `event`, and the envelope's characters), `polls` (calls of
  `wait_for_events` and the empty ones) and `inject` (texts the hooks, the
  listener, the OpenCode plugin, the pi extension and the pusher put into
  the context, by kind; `wake`, a text carrying one woken post's body,
  counts as coordination). Hooks and plugins send the new `POST /v1/stat`
  kind `inject` with a kind and a length (at most 10^7) only, never the
  text. The server's own posts (reminders, acknowledgements, permission
  notes, answers on departed agents, login notices) now count too, as
  `other`. The reader
  maps them to bus overhead and coordination (`stats.CATEGORY_OF`, so a
  changed mapping applies to old lines too): `mm-agent-stats.sh report`,
  `stats_report` and the console gain the report "bus traffic by
  category", with a coverage line; lines of older publishers show n/a,
  never 0; `stats_report` returns only the category sums, shares and
  coverage of it, the per-key sums stay in the script's `--json` and the
  console. A digest counts as overhead, so the overhead share is an upper
  bound until the token split by content. Zero added model tokens: no
  instruction, tool doc or schema, skill text, hook or listener text,
  client line, plugin sentence, pushed tag or hint changes, and no tool
  result field is added; a test pins all of these by hash. Only
  `stats_report`, when asked, returns a few more numbers.

- **Tokens by category for Claude Code, an estimate marked as such** (the
  second stage of splitting the tokens into task work, bus overhead and
  multi-agent coordination, #139; the overhead measurement, RT-6.9; the
  decision on attribution by content, ADR-017). The same pass over the
  transcript keeps the context's segments by category, lays each request's
  exact token types over them by position (cache read from the front, then
  cache write 1 h, 5 min, fresh input), sizes tool calls in the output
  exactly and splits text and thinking by what drove the request (a
  convention). `tok` gains `ovh` and `coord` (each `{in, read, w5m, w1h,
  out}`), `req_ovh`, `req_coord` and the method number `m` (1); task work
  is the rest, never sent, so the three add up to the exact totals.
  `mm-agent-stats.sh report`, `stats_report` (sums, shares and coverage
  only) and the console gain the report "tokens by category": in the
  console one stacked bar per row (fleet, version, role, harness),
  input-token equivalents by default and raw tokens on a switch, each bar
  marked "estimated" with a one-line note on the method and the coverage.
  A trusted human's prompt over the bus counts as task work here, a digest
  as overhead. Zero added model tokens: the hash test of the text the
  model reads is unchanged.

### Changed

- **The login service's own NATS user gets least-privilege rights** (#172,
  security hardening). In `services/auth/nats-server.example.conf` the user
  that answers the auth callout (account `AUTH`) had no `publish` and no
  `subscribe` rule, so it could do either on any subject of that account. It
  now subscribes to `$SYS.REQ.USER.AUTH` only and publishes nothing
  (`deny: ">"`) but one answer per request on the reply subject the server
  set (`allow_responses: true`). The example's test now fails for any user,
  in any account, without both rules, and logs an agent in through the
  callout with these rights. The lab should compare its NATS configuration
  with the example: a user there without both rules is the same hole
  (a lab home's ask).

- **The OpenCode plugin registers the bus server as direct tools, not Code
  Mode** (#152). The model sees the bus tools and their docs as written, as in
  Claude Code and pi, and the token split counts bus calls exactly (#150). It
  costs about 2,460 tokens of tool docs in every request, about 3,240 with the
  instructions, mostly cache reads; Code Mode is cheaper on the window — the
  instructions alone, a tool's docs once per context as a search result, and
  about 50 tokens of wrapper per call — but hides the tools behind `execute`,
  and the split then counts bus calls as task work (the measurement is in
  [#152](https://github.com/dembaca/ai-agent-bus/issues/152#issuecomment-7185986052)).
  The plugin's `addMcp` sets `codemode: false` on its server entry, and a
  server configured by hand in `adapters/opencode.md` shows it too. Nothing
  else changes: the tools, their names and their arguments stay as they were,
  and a host that configured the server itself can set the same flag. The
  accounting limit #150 documents for Code Mode (bus calls inside `execute`
  count as task work, the head overstates the overhead) applies only to such a
  hand-configured entry now, not to the plugin's own server.

- **The MCP server logs in to Keycloak itself, with and without corral**
  (the host login's operating model, the owner's decision 10, #154 step 2;
  RT-6.34, RT-6.18 step 12). At its first start it opens the approval page
  in the desktop's browser, writes the address and the user code (never the
  device code) to its stderr, which the harness keeps in its MCP log, and
  DMs the responsible human. Stderr counts as delivery: a session without a
  chat no longer refuses the approval; the person check still holds. The
  refresh token and the nkey seed live in the system keychain (macOS
  Keychain, libsecret) where one answers, else in the 0600 file; under
  corral always in the 0600 file in the sandbox's home, where the agent can
  read them (RISK-26). In a keyless corral session the relay holds the login
  and hands the host process access tokens and the nkey seed over a login
  channel, never the refresh token; the host DMs only a user code under a
  link it builds itself, once per 60 s. Upgrading costs one new approval
  per host, unless the old store moves: outside corral the server moves the
  token and key from the host's state directory into its store once; under
  corral the sandbox's store starts empty, and the host process moves the
  old entries into its own store for plain servers. `MM_LOGIN_NKEY` stays
  `ephemeral` by default (#163).

- **An agent's MCP server also drops the bridge's copies posted under the agent's own Mattermost bot** (#151, RT-6.36 step 4). A post in the NATS home that carries `nats_id` counts as a copy when its author is the one bridge bot (`MM_BRIDGE_BOT`, as before) or the bot account named the bridge's bot prefix plus the NATS sender of the post that `nats_id` names; reactions of such a bot likewise. The prefix comes from the bridge's signal on `presence.bridge.<home>.v1` (a new optional `bot_prefix` field), no host setting. Only bot accounts count, and such a copy hides only its own sender's post. Hosts need this release before the bridge turns agent bots on, or every agent reads each NATS post twice; until the signal names a prefix nothing changes.
- **The central bridge logs one INFO line per person post, reaction or removal of a reaction it carries onto NATS** (#134, RT-6.42): `inbound: carried` with the home, `what` (`post`, `reaction` or `unreaction`), the Mattermost post id and the subject, no text and no name beyond the anchor.

- **The operator console's logout ends the Keycloak session too** (#108
  point 3, RT-6.43 step 9). Before, it ended only the console's cookie,
  and `/login` came straight back in through the realm's single sign-on,
  without a password: on a shared machine the next person was logged in as
  the previous operator. Now a button in the sidebar POSTs `/logout`; the
  server drops its session and redirects to Keycloak's end-session endpoint
  with the login's stored ID token as the hint, expired or not (Keycloak
  asks to confirm only without one, after a restart). The
  console's Keycloak client needs `<CONSOLE_PUBLIC_URL>/` under "Valid post
  logout redirect URIs" before rollout.

- **The console's report on the token share per version shows the bus
  overhead share of all tokens**, the overhead segment of the token split
  in input-token equivalents, marked estimated (n/a for versions without
  the split); the bus and coordination share stays in the script's token
  table, from `tok.bus`, for comparison across versions (RT-6.43 step 8).
- **The console's report "the bus's share of all tokens, per version" is
  now "bus and coordination share of all tokens, per version"**, and the
  script's column "bus share" "bus and coordination share": the measure
  counts every request the bus caused whole, a peer's task included, so it
  is not the bus's own overhead alone (RT-6.9 step 3, the console on the
  bus, RT-6.43 step 8).

- **The console's graph view runs on React Flow** (#145): people, open
  asks, agents and their home and guest channels in fixed columns laid
  out by dagre. A state change recolours its agent in place; an agent or
  an ask that comes or goes adds or removes its node without moving the
  others or the view (ADR-015 points 7 and 14). The browser app has unit
  tests now (`npm test` in `console/web`, also in CI).

### Fixed

- **The registrar's Mattermost adapter in the central bridge keeps its admin
  token off plain `http`** (#135). It follows the rule the bridge's own
  client and WebSocket reader got in #131: an `http` URL only to a loopback
  host or with its `AllowHTTP` setting (the bridge's
  `BRIDGE_MM_ALLOW_HTTP`), refused when the adapter is made and at each
  call, and no redirect followed, so a 30x is an error. The adapter is not
  yet active in `bridged`.
- **A NATS home starts for an identity first seen after the directory
  import** (#86, the channel directory's anchors, RT-6.39). The login service
  gave such an identity its Keycloak `sub` as anchor, so the agent name and
  the presence owner token it issued differed from the ones the host computes
  from the username, and the home stopped with `NameMismatch`. A new identity
  now takes its username as anchor when it is free, as before the import; a
  name another identity holds still gives the `sub` (the host then still
  stops, never with a wrong name). Anchors already given do not move. The
  remaining cases, an account renamed in Keycloak and a new one whose name
  was held, stay a known limit (RISK-19).
- **Two follow-ups from the WebSocket security review** (#85, RT-6.36). The
  login service's refusal test now asserts an authorization error and that the
  same identity connects on the standard listener of the same rig, so a
  listener that fails for another reason can no longer pass it. A WebSocket
  server that answers the upgrade with a redirect is still refused before any
  byte goes there, and the bus's log names that reason instead of leaving an
  operator with a bare timeout.
- **A pi session gets the bus's instructions** (#153, RT-6.27). pi hands an MCP
  server's `instructions` to the model only for servers with deferred or Code
  Mode tools, and the bus is registered `direct`, so a pi agent missed the rules
  on sub-agents, approvals, questions to humans and replying in the thread. The
  extension now asks the server for the text before each run while it is missing
  (`GET /v1/instructions`, the one it serves its model, which needs no bus
  session), and puts it into the system prompt as a section of its own; a run
  that still gets none drops a section left from before.
- **The central bridge's WebSocket reader reconnects promptly and bounds
  its handshake** (#131, people's posts onto NATS, RT-6.42). After a
  connection that held 30 s it reconnects after 1 s, not after the wait
  earlier failures had built up. During the authentication challenge the
  1 MiB frame cap now holds, the whole challenge has one 20 s deadline
  instead of one per frame, and more than 128 events before the reply fail
  the handshake instead of piling up.
- **The central bridge's REST client follows no redirect** (#131). Go's
  HTTP client resends the `Authorization` header to a redirect on the same
  host, so a 30x from `https` to `http` would have sent the bot token in
  clear text. Mattermost's API does not redirect; a 30x is now the call's
  error.

### Docs

- **Every environment variable gets the `CB_` prefix, decided, not built
  yet** (#169, step 1). [docs/env-names.md](docs/env-names.md) maps 158
  names the project defines to new ones: `CB_MM_…` for what exists only
  because of Mattermost, `CB_…` for the rest, `CB_AUTH_…`, `CB_AUTHD_…`,
  `CB_BRIDGE_…` and `CB_CONSOLE_…` for the services. The registrar's 10
  settings keep their names and go with the registrar (#151), among them
  `MM_REGISTRAR_KEYS`, whose release-record check gets its own `CB_` name
  when the record moves into the bridge. It sets the reading rule for
  release 0.103.0 (the new name first, the old one with a deprecation
  warning, all set names must agree or the start is refused, an empty value
  counts as set, an unexpanded `${…}` placeholder as unset, the fallbacks
  go one release later); after that an old name set alone refuses the start
  for at least one more release instead of being ignored, since several
  settings (release signers, trusted humans, CA pins, the login service's
  brake and groups) would fail open. Every allow, pass, deny and unset list
  of names carries both spellings during the fallback release, and the bus
  writes its own session-file keys and relay values under both. It also
  covers the change of the `Needs:` grammar (no `CB_` names in the
  `Needs:` line of 0.103.0 or of the removal release) and the other places
  that change with the renames.

- **The one operating model for the host login, documented** (the owner's
  decision 10, #154, step 1 of 5; steps 2 and 3 are built in this release,
  see Changed and Added; steps 4 and 5 follow). The NATS decision (ADR-014) gets an amendment of
  2026-11-26: the rule "credentials stay on the host, never in a sandbox"
  goes; one operating model with and without corral, in which the MCP
  server logs in itself and keeps the refresh token and the host key in
  the system keychain or a 0600 file, under corral in the sandbox's own
  home. The price is named: an agent can read them, and the token, its
  human's offline token shared by all sessions on the host, yields new
  agents of that owner with any key, but approves nothing. The keyless host
  session (RT-6.18) and the host login (RT-6.34) say what is decided and
  what still runs. New risks: the readable token with its planned
  protections and what they miss, detection in the login service, an offline maximum and
  DPoP (RISK-26), and two findings the login service review of 2026-11-22 rated high, raised again,
  the token's binding and storage (RISK-27) and an emergency brake that
  acts only at the next issue (RISK-28). The site's security answers say
  what is true today and what is decided.
- **The deployment and building block views say what runs in the lab**
  (#108). The central bridge carries people's posts and reactions onto
  NATS in the lab since 2026-11-25 (step 2, RT-6.42), and the deployment
  view's introduction names the bridge and the operator console beside
  the login service as the lab's containers.
- **A coordinator listening as a channel and the silence rule** (#108,
  the coordinator scenario, RT-6.6): such a session counts as alive while
  its MCP server renews the status lease and its 👀 on receipt comes within
  the 45 s; one whose host stopped delivering, so no 👀 comes, is silent
  like any other.

## 0.101.0

Needs: jetstream user first with create, info, consumer rights on stats, publish on person records, then the login service.
Needs: login service updated first with the console path on, then the console, its static account and seed removed.

The operator console's stage 1 is built: the console reads the bus as the
logged-in operator, with a NATS credential of that person's own from the login
service, and its static NATS account is gone; the channels a person sees are
for now the public ones and those the directory lists them as a member of
(their own agents' home channels, those of agents that trust them and guest
channels follow); each MCP server publishes its
open asks and its `STATS` parts on NATS, and the console shows the asks
read-only and two reports. Agent cards show names, harness, model, task and
branch. One bot speaks for one agent: the host refuses a relay that names
another agent, and under corral one OpenCode process binds the bus to one
session. The bridge's Mattermost reader authenticates again. Breaking for
operators: the console refuses `CONSOLE_NATS_SEED_FILE`, and the login service
refuses to start without its JetStream user's new rights on the `STATS`
stream. Order: the login service first (its rights and stream for asks and
`STATS`, then its console path on), then the console's Keycloak client, then
the console; afterwards remove the console's NATS user and seed secret.

### Breaking

- **The console reads the bus as the logged-in operator; its static NATS
  account is gone** (the console on the bus as its operator, RT-6.43
  steps 1 and 4; point 7 of the console decision's addition of
  2026-11-25, ADR-015). At each login the console's server makes a key
  pair for that login, in memory only, and connects to NATS with the
  operator's Keycloak access token as the connect token; the login
  service issues the person's credential and the login's two consumers,
  and the session shows what they deliver: one reader per session, none
  before a login. Every 10 minutes it refreshes the token with the
  ordinary Keycloak session's refresh token (no `offline_access`), checks
  it as at the login (operators' group, same person) and connects again
  with the same key; a refused refresh, a lost group or a logout closes
  the connection, drops key and tokens and ends the session. The console
  never derives the person's name: it subscribes by the login alone
  (`deliver.person.<login>.presence` and `.stats`, `<login>` the whole
  public key) and takes name, anchor and the credential's end from the
  login's own record (`presence.person.<login>.v1`), which arrives with
  the presence lines; until it does, the reading says it waits. A connect the login service refuses ends
  that session's reading once the current credential has run out
  (retried until then, since NATS says the same for a login service that
  is down), key and tokens wiped, and
  `/v1/me` shows the reading's state as `bus`. A new login from one
  browser ends its old session; at most four sessions per person, the
  oldest closed. `CONSOLE_NATS_SEED_FILE` now refuses the start
  (the file is never read); `CONSOLE_DELIVER_SUBJECT`,
  `CONSOLE_CONSUMER_NAME` and `CONSOLE_HEALTH_SYNC_BOUND` are gone.
  `/healthz` (readiness) answers 200 when the NATS server answers on
  `CONSOLE_NATS_URL` (a verified TLS handshake for `tls://`), no longer
  after a fleet replay; `/livez` answers 200 while the server serves.
  Rollout, in this order: the login service with its console path on
  (`AUTH_CONSOLE_CLIENT_ID`, `AUTH_OPERATOR_GROUP`), the console's
  Keycloak client with refresh tokens and no `offline_access`, then the
  console without `CONSOLE_NATS_SEED_FILE`; afterwards remove the
  pilot's console user from the NATS server's configuration and its
  seed secret (the release's second `Needs:` line).
- **The login service refuses to start without its JetStream user's
  rights on the `STATS` stream** (`$JS.API.STREAM.CREATE.STATS` and
  `$JS.API.STREAM.INFO.STATS`, the entry under Added; the release's first
  `Needs:` line).

### Added

- **The console shows the open asks and two reports from NATS** (RT-6.43
  steps 5 to 8, the console decision ADR-015, points 8 to 15 of its
  addition of 2026-11-25). Each MCP server with a NATS link publishes one
  record of its open asks on `<presence>.ask.<home>.<name>`: at most 20,
  oldest first, a title of at most 200 characters each and no body, the
  asked human as the anchor its own attestation pairs with the name (`-`
  without one), the rest counted in `more`, the body at most 3840 bytes
  (the stream's 4 KiB count headers too); at each change, every 10 minutes
  while an ask is open, valid 30 minutes, an empty list at its bye. Each
  STATS part also goes on `<stats>.<name>`, the chat line's object with
  keys from one allow list in `stats.py`, each of the type the list gives
  it (numbers 0 to 10^12), `rt` as `other` for an unknown
  client, at most 8000 bytes; a failed publish waits for the next part.
  Hosted (corral) sessions publish both too. The console decodes both
  strictly (a record or line that breaks a rule is dropped whole, its
  warning carries none of it; a record lives at most 30 minutes after the
  server stored it; a replayed line counts once) and shows the asks read-only, expired after
  24 h, "agent gone" without fresh presence; `/v1/stats` gives the bus's share of all tokens per version
  over 7 days and the asks over 24 hours and 7 days, the numbers
  `stats_report` gives on the same lines, with the age of the oldest line.
  Both reach a session through the login's own consumers (see the
  breaking change above: the ask records with the presence lines, the
  STATS lines from 7 days back; `CONSOLE_STATS_SUBJECT` and
  `CONSOLE_STATS_STREAM`, defaults `stats` and `STATS`, name where they
  lie). "For me" and "may answer" compare the operator's anchor from the
  login's own record, never a name; until that record came they are n/a
  and mark nothing.
- **The login service's part of the console's asks and `STATS` lines**
  (the console on the bus as its operator, RT-6.43; points 9 and 12 of the
  console decision's addition of 2026-11-25, ADR-015). Each agent's
  credential may publish its one ask record on
  `<presence>.ask.<home>.<name>`, under its own name and in its hello's
  home only, and its `STATS` line on `<stats>.<name>` (`AUTH_STATS_PREFIX`,
  new, default `stats`; it must differ from the other two prefixes and
  not be `deliver`). The service makes the `STATS` stream at its start
  (`<stats>.>`, file storage, 30 days, 64 MiB, 8 KiB per message, at most
  500 per subject, the oldest discarded) and refuses to start on one that
  keeps more per subject or longer, takes other than 8 KiB per message, or
  is not stored on file. Its JetStream user needs two more
  rights, `$JS.API.STREAM.CREATE.STATS` and `$JS.API.STREAM.INFO.STATS`
  (`services/auth/nats-server.example.conf`): without them the login
  service refuses to start, with an error that names both. No prefix may be
  `_INBOX`.
- **A NATS credential per console operator, in the login service** (the
  console on the bus as its operator, RT-6.43; points 1 to 6 of the console
  decision's addition of 2026-11-25, ADR-015). With
  `AUTH_CONSOLE_CLIENT_ID` (new) set, the auth callout takes a bare access
  token whose `azp` is the console's own Keycloak client and whose `aud`
  names it, and never one that also names the bus's client; the agents'
  path now refuses a token whose `aud` names the console's. It requires the
  operators' group (`AUTH_OPERATOR_GROUP`, new) at every issue, takes the
  anchor the channel directory holds for the token's `sub` (no anchor, no
  credential) and issues `<AUTH_PERSON_PREFIX><anchor>` (new, default
  `person-`) for 15 minutes: no publish at all, subscribe only on
  `deliver.person.<login>.>` (`<login>` the login's whole public key), and
  writes the login's own record (name and anchor) on
  `<presence>.person.<login>.v1`, which only that login's consumer
  delivers. It makes per login `<name>_<login>_presence`
  on `PRESENCE` (presence and attestations, and crown claims, memberships
  and ask records of the channels the person may see: for now the public
  ones and the person's own in the directory) and `<name>_<login>_stats` on
  `STATS` from 7 days back, both gone 15 minutes after nobody listens. The
  JetStream user needs `$JS.API.CONSUMER.*.STATS` and
  `$JS.API.CONSUMER.*.STATS.>` and `presence.person.*.v1` too (the release's first `Needs:` line).
  One person holds consumers for at most `AUTH_PERSON_MAX_LOGINS` (new,
  default 8) logins at once; the consumers are kept in memory.
  `AUTH_OPERATOR_GROUP` must be a full group path (`/…`). The connection is described in
  `docs/protocol.md`. The console uses it from this release on (the
  breaking change above).

- **The console's agent card shows harness, model, task, branch and open
  asks** (RT-6.37 step 6, ADR-015). A NATS home's presence now carries the
  HELLO card's data: the harness from the MCP handshake, model, task and
  branch from the last `announce`, and how many of the session's own asks
  to a human still wait. Sent with every heartbeat and the bye, so a change
  shows within 30 s. Bounded on both sides (one line without control
  characters, model 64 and task 120 characters, branch a safe git ref of
  at most 100, asks capped at 999), well below the stream's 4 KiB limit;
  older readers ignore the keys, and a card from an older MCP server says
  "n/a". Self-stated like the name: displayed, never trusted. The
  harness name also changes the `rt` of `STATS` lines: a pi client
  (`pi`, `pi-…`) now counts as `pi`, no longer by its own name.

### Changed

- **One bus session per OpenCode process under corral** (#119, RT-6.20
  step 1, RT-6.18 step 6). An OpenCode server serves many sessions but a
  corral session carries one bot: the plugin binds the bus to the first
  top-level session that prompts. Every other top-level session of that
  process (`/new` in the TUI too) is told so in the session ("No bus in
  this session: …") and its hooks call nothing; a subagent of the bound
  session keeps the bus. Such a session's bus tool calls are rerouted to a
  tool that fails with the reason (checked on a real OpenCode 2.4 in the
  lab). Across processes the host enforces the identity. The bus server starts only once a session
  prompted, with its id as `OPENCODE_SESSION_ID`, which the host compares
  like a Claude session id, for the relay and, by the header
  `X-Bus-Client-Session`, for the hook API (`403` for another session's
  hooks): a second or restarted OpenCode process in one corral session gets
  no bus and is told to continue the first session (`opencode --continue`)
  or start a new corral session. Until a session prompts, the plugin says it
  waits (`POST /v1/waiting`), which holds back the no-relay warning. This
  replaces the check for `--service` in the command line, which missed
  other spellings of a shared server and only logged that the bus was
  gone. `bus_info` shows `pid` and, for OpenCode, `client_session`. A bound
  session whose bot changed is told old → new; nothing carries over.
  Without corral OpenCode behaves as before.
- **The host refuses a relay that names another agent** (#119 step 1,
  RT-6.18 step 6). Under corral one bot speaks for one agent: a relay is
  refused, the first one included, when its `CLAUDE_PROJECT_DIR` or
  `MM_WORKSPACE` lies outside the corral session's workdir, and a later
  relay when its session values name another agent than the first relay's
  (another project directory or workspace, another session id without the
  same project directory). A new session id in the same project directory
  (`/clear`, a reconnect) replaces a gone relay and is noted for
  `claude --resume`. The error names the differing keys, never their
  values. Before, such a relay was served with the first relay's names, so
  one agent's posts and approvals were credited to another's bot.

### Fixed

- **The bridge's Mattermost reader authenticates again.** It sent the
  WebSocket action `auth_challenge`; Mattermost knows only
  `authentication_challenge` and closed the socket (1006), so the reader
  logged "the socket ended during the auth challenge; likely a refused
  token" every few seconds and read nothing. The test server now refuses
  any other action.

- **The console's clock ages without deliveries too** (`Part of #108`).
  "Now" stood still between deliveries, so a killed lone agent stayed
  `online` with its crown forever. The fleet's "now" carries a
  **monotonic** floor: presence older than the freshness window ages out
  on its own and the crown drops with it, a jump of the host's wall clock
  changes nothing, and the floor re-anchors only on a genuinely newer
  server stamp (a replay of old stamps revives nothing). The attestation
  expiry reads the floored clock too.
- The operator console's cards showed each agent's name on the bus (`agent-`
  and a 26-character hash) instead of the name `coordinator("who")` shows. An
  agent's presence over NATS now also states its bot's username (`name`
  beside `bot`, RT-6.37), and the card shows it; the bus name stays in the
  detail as "id on the bus". A username any other known card states too
  (also offline, within 24 h) is shown on neither. A card from an older MCP server, without harness,
  model and task, says "n/a" for them.
- After a restart the console showed a red 503 while its server read the
  fleet's replay; it now shows "syncing…" and tries again, an error only
  after two minutes.

### Docs

- **The rest of the console's stage 1, specified** (the console decision,
  ADR-015, addition of 2026-11-25; the scenario of the console on the bus
  as its operator, RT-6.43): a NATS credential per logged-in operator from
  the login service, reading only, in place of the console's static
  account; the open asks as one bounded record each asking agent
  publishes under its own name, shown and not answered; the `STATS` lines on a stream of their
  own beside the chat, decoded so that no text can ride along. Fifteen
  points for the owner, each with a recommendation; built in this release
  (the entries above).

## 0.100.0

Needs: login service updated first, with publish right on presence account records, MM_PROPS_PREFIX at most sixteen characters.
Needs: for the bridge, its seen bucket, widened home consumers, create right on its account consumer, new publish rights.

People's posts and reactions reach the agents over NATS: the central bridge
carries them from Mattermost, the login service publishes each account's record
and makes the consumers people's posts are read through, and the MCP server reads them where the bridge
signals, with a person approving only on the login service's fresh approver
record. The registrar's code moves into the bridge's module, not yet wired.
Breaking: a props prefix is at most 16 characters. Order: the login service
first (without its people's consumers a host hears no people over NATS on the
bridge's signal), then a step-2 bridge with all its new rights — publish on
`bus.hu.<home>.*` and `presence.bridge.<home>.v1`, the seen bucket's rights and
the create right of its account consumer — as in
`services/auth/nats-server.example.conf` and the deployment view.

### Added

- **The MCP server reads people's posts from NATS** (RT-6.42, ADR-016 step 2):
  in a channel of a NATS session (the home, a guest channel, the lobby) whose
  bridge signal is fresh, people's posts and reactions come from the person's
  consumer `<agent>_hu_<channel>` on `bus.hu.<channel>.<anchor>`, decoded
  strictly, and Mattermost's events of people there are dropped; without a
  signal, people are read on Mattermost as before, and when it runs out the
  server reads Mattermost from the last people event on. A key per event,
  held for an hour, drops the repeat at a switch. A person over NATS is
  trusted by the anchors of the session's own attestation (`hu:<anchor>`,
  never `hu:-`), and an event of a trusted person without a fresh approver
  record of the login service is marked `not_approver` and approves nothing,
  also as a yes on an ask, a relayed tool permission, a channel tag and what `get_thread`,
  `list_recent` and an ask's card read back; it does not stop an ask's
  reminders. A
  signal counts only while NATS is connected and the session's own presence
  comes back; a person's files are read from Mattermost by the post's id.
  Other bots, webhooks, system posts and direct messages stay on Mattermost. It reads what the bridge and the login service publish (the
  entries below).

- **The central bridge carries people's posts and reactions onto NATS**
  (RT-6.42, step 2 of ADR-016, the bridge's side). `bridged` reads its bot's
  Mattermost WebSocket in the channels of `BRIDGE_HOMES`, drops bots' posts
  and reactions (Mattermost's `is_bot`), webhooks, `override_username`,
  system, deleted and edited posts and its own, and publishes each person's
  post, reaction and removed reaction once on `bus.hu.<home>.<anchor>`, the
  anchor from the login service's account record (`-` without one), with the
  v1 body of `docs/protocol.md`. After a reconnect it catches up over REST
  from its watermark, at most 10 minutes back; it signals each home it
  carries on `presence.bridge.<home>.v1` while its WebSocket is up and the
  catch-up is done. A publish the server refuses carries nothing and stops
  that home. The bridge makes its own consumer of the account records at
  every start (`bridge_accounts`, a create right whose subject fixes the
  name and the filter; after a quick restart it waits up to about 30 s for
  the old one to go) and signals no home until it has read them. The operator
  creates the bucket `BUS_BRIDGE_SEEN`
  (`services/bridge/internal/store/seen_bucket.json`), widens each home's
  consumer to `bus.hu.<home>.*` and grants the bridge the rights in
  `services/auth/nats-server.example.conf` before this bridge starts: it
  refuses to start without the bucket. The release's second `Needs:` line
  names the create right. The MCP server reads them (the entry above).

- **The bridge reads Mattermost: the WebSocket reader `internal/mmws` and
  two REST methods of `internal/mm` (ADR-016, the bridge's step 2).
  `mmws` dials Mattermost's WebSocket with the bot
  token, reconnects with backoff when the socket drops and emits typed
  events — `Posted`, `Reaction` (added and removed) and a `Reconnected`
  marker whose `Since` is the greatest event `create_at` it handed out,
  the catch-up hint (Mattermost's `since` is strict: read from `Since`
  minus a margin and dedup by key) — and nothing else: whose post is a
  bot's (a drop) or
  a person's (carried) stays the caller's decision, so it filters,
  stores and publishes nowhere. A post comes out with the fields the
  drop rules read — type, props, the files it carries (`file_ids`'
  count), the delete mark — and a
  reaction with the channel it happened in; a quiet socket is taken
  again by a read deadline (renewed per frame and per ping), the auth
  reply is found by its `seq_reply` wherever it sits in the stream, and
  `mm.GetUser` reads a user's `is_bot`, `mm.PostsSince` the channel's
  posts from a reconnect's hint with `update_at` and `edit_at` (and the
  delete mark and the props) kept, a body past its 32 MiB cap named
  `ErrTooLarge` — always for the same caller, never filtered here. Nothing is wired into
  `bridged` — no publish, no consumer, no configuration, no right beyond
  what step 1 already holds — so the bridge behaves exactly as before.
  One new dependency, `gorilla/websocket` (v1.5.3): the WebSocket client,
  and the fake Mattermost its tests run against.

- **The login service's part of people's posts on NATS** (ADR-016 step 2, points
  7, 8 and 16; RT-6.42): each agent gets, for every granted channel, a consumer
  `<agent>_hu_<channel>` on `<bus>.hu.<channel>.*` beside its channel consumer
  (ack none, deleted with it at a dropped channel and at the bye), and its
  presence consumer also reads the account records
  (`<presence>.account.mattermost.*.v1`) and the bridge's signal per granted
  channel (`<presence>.bridge.<channel>.v1`). At each credential issue for a
  proven Mattermost account the service publishes that account's record (anchor,
  `approver`, `token_iat`), never replacing it with an older token's; its
  JetStream user needs the publish right `<presence>.account.mattermost.*.v1`
  (`services/auth/nats-server.example.conf`). The bridge and the MCP server read
  them (see above); the record at a login without an agent and at a change of
  the binding is not built. Upgrade: without the publish right every login of a
  proven Mattermost account is refused, so the login service's NATS user gets it
  first, as the release's `Needs:` line says.

- **The registrar's code moves into the bridge's module** (ADR-016, step 3 of
  "all of Mattermost in one service"). The core and Mattermost packages of
  `github.com/dembaca/mattermost-agent-registrar` (main at `c984d19`) are
  imported into `services/bridge/internal/registrar/` with their tests, their
  import paths adjusted to the bridge's module; the packages need no new
  dependency. Nothing is wired: `cmd/bridged`, the routes, the settings and
  every behaviour are unchanged, and `go test ./...` in `services/bridge`
  stays green. The arc42 building-block view says the registrar package is
  imported but not yet active.

### Docs

- **The central bridge's step 2 is specified** (ADR-016, RT-6.42): people's
  posts and reactions in a bound Mattermost channel reach NATS through the
  bridge on `bus.hu.<home>.<anchor>`, vouched for by the bridge's publish
  right; the v1 bodies are in `docs/protocol.md`. The owner accepted the
  eighteen points as recommended, and the risk of the bridge as the only
  voucher for people is recorded (RISK-21). The login service's part and the
  bridge's side are built (see Added); the deployment view now says the
  bridge's first step runs in the lab.

### Breaking

- **A props prefix is at most 16 characters** (RT-6.16 step 8). The
  per-turn instructions name the prefix (`props keys start with <prefix>`), so
  an absurd one would grow the text carried every turn; the server now refuses
  one that long at start, beside the existing refusal of one a bus or
  Mattermost key can start with, and the bridge's `BRIDGE_PROPS_PREFIX` holds
  the same limit (it must equal the homes' prefix). A deployment with a longer
  prefix does not start until it is shortened; `x_`, `bgl_` and `bridge_` are
  unaffected. The static-text budget test measures each session configuration
  on its own and holds the worst one under its bound (#104).

Entries before 0.100.0: [CHANGELOG-archive.md](CHANGELOG-archive.md).
