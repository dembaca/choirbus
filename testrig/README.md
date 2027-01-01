# testrig — fault runs for the agent bus

The harness that measures the bus under injected faults, so that the acceptance
of phase 4 can compare against **today's** bus rather than memory.

**What it measures:** the bus itself. `bus-run` starts two real
`choirbus` MCP servers — one posts with `post_message`, one
receives with `wait_for_events` — with their home over NATS, against a real
nats-server behind a byte proxy (ADR-014 phase 1), and `coord-run` hard-stops
the coordinator and measures the take-over. Every number it prints is about that
path: frames the sender handed to the server, frames the receiver's tool
returned, the time between, and what the relay saw. It is the same
bookkeeping (`runner.Run`) and the same formulas the echo run uses, so the two
runs' numbers compare directly. See [The NATS transport](#the-nats-transport)
below.

**NATS only.** Since 0.118.0 the server has no Mattermost path (ADR-032): a session
without a NATS side (`CB_NATS_URL` and a login) refuses every tool. `--transport` takes
`nats` alone, the default, and `--transport mattermost` exits 2. The rig's stand-in for
Mattermost, and the proxy that passed HTTP through to it, are gone too (#1550): no host
has a chat URL.

**What it does not measure:** the 100 human posts under fault of the coordinator
row, and whether an event was handled twice or not at all across a take-over:
they stay `not_yet_measurable` in `measurands.toml`, each with the reason. A
`bus-run` posts bot to bot in one home channel; it does not read with a human's
account and does not run long enough for a 14-day retention check.

`echo-run` remains: it starts a loopback echo endpoint and measures the
harness's own round trip, which proves the harness works where the bus does not.
`bus-run` needs `mcp/` synced (`uv sync --directory mcp`); without it the
command says so instead of pretending.

Not part of the bus: nothing here is imported by `mcp/`, and the bus does not
know this directory exists.

## Where the faults are injected, and why there

Two kinds of fault, deliberately in two different places:

| Fault | Where | Why there |
|---|---|---|
| Server killed (`SIGKILL`) | the operating system, on a process the harness started (`proc.kill_child`) | a fake kill leaves the victim running; the point is that the process is **gone** |
| Network cut | the proxy aborts the transport with no close frame (`--fault cut`) | a socket the harness merely stops reading still accepts writes, and a clean close is not a cut; the peer must see the connection drop |
| Frame dropped, duplicated, reordered, stalled, blackholed, half-open, cut (`echo-run`) | a WebSocket proxy in front of the endpoint (`proxy.FrameProxy`) | a real endpoint cannot be made to duplicate or reorder a frame on demand. The proxy relays **the server's own bytes** and only decides whether, when and how often the client sees them: the message stays real, its delivery does not |
| NATS line cut, blackholed, stalled, half-open; server restarted or hung; client killed (`bus-run`) | a byte proxy in front of nats-server (`proxy.ByteProxy`), the operating system for the rest | NATS has no frames to count, so each fault is a window in time; see [The NATS transport](#the-nats-transport) |

`stall` delays **application** frames. Control frames (ping/pong) are handled
inside each `websockets` connection and are not delayed, so a heartbeat does not
see a stall — use `cut` for "the peer notices the connection is gone".

`blackhole` silences the server-to-client direction only and keeps the
connection open; pings are still answered, so a client does not notice on its
own.

`halfopen` silences **both** directions and keeps the connection open: the
proxy calls `pause_reading()` on the socket in each direction, so it no longer
reads — and no longer answers pings — while a write still succeeds. A frozen
line is not a close: nothing gets an error, the client only notices when its
own heartbeat gives up. Accepted by a test that dials through the proxy with
`ping_interval=0.5, ping_timeout=0.5` and sees the connection fail.

The proxy is why "duplicated" and "reordered" are measurable at all. `FrameProxy`
serves a bare WebSocket endpoint; its faults are one implementation
(`proxy.FaultRelay`). The frame faults run in `echo-run` alone.

Invariant: a frame goes out **at most once** unless the fault is `duplicate`.
Drop, reorder and stall change whether or when, never how often, which is what
keeps loss and duplication separate numbers.

## Measurands

Named in one file, [`measurands.toml`](measurands.toml), and nowhere else. Each
one cites the acceptance row of ADR-014 it belongs to, so the harness never
invents a number: it measures what the acceptance will compare.

Some measurands are `not_yet_measurable` — device approvals and forgery
refusals exist only once the login service and the NATS permission model do.
They are still reported, with `null` and the reason, so the report has the same
shape before and after the switch. Matching a different measurement plan is a
rename in that file, not a rebuild.

The run plan's own values are in that file too, under `[plan]`: 100 messages per
run, at least 10 runs per fault, 50 hard stops, 100 human posts, 30 s as the
take-over target, from ADR-014 phases 1 and 4
(`docs/arc42/09-architecture-decisions.md`). Where the plan
defines nothing — the tolerance, where a wait starts and ends — the value is
`"open"`, not a number: an invented one would appear in a report as if the plan
had asked for it.

## Running it

```
uv run --directory testrig bus-testrig measurands
uv run --directory testrig bus-testrig echo-run
uv run --directory testrig bus-testrig echo-run --fault duplicate
uv run --directory testrig bus-testrig echo-run --fault reorder --after 1
uv run --directory testrig bus-testrig echo-run --fault stall --stall-sec 0.2
uv run --directory testrig bus-testrig echo-run --fault halfopen

uv run --directory testrig bus-testrig bus-run --count 10
uv run --directory testrig bus-testrig bus-run --fault cut --summary
```

`echo-run` needs no Lab, no test channel and no test bots: it starts a loopback
echo endpoint, puts the proxy in front of it and measures the harness's own
round trip. `bus-run` needs `uv sync --directory mcp` and a nats-server: it runs
the real server as a subprocess, found by asking each candidate interpreter
whether it imports the package (this project's own venv does not, by design).

`bus-run`'s exit code says whether its numbers can be compared: 0 for a run
whose baseline lost nothing, 1 when the receiver's inbox never opened, when the run
sent no frame at all, when a baseline lost a frame, when a fault run whose
session must come back never did (a send after the window under `restart`,
`hang`, `cut` and `blackhole`; a post after the resume under `kill-client`: the
run measured a session that stayed down, not the fault), or when **frames were
sent and none arrived** and no fault explains it: `stall` passes every frame on,
so silence under it is the path, and so is silence under `none` — a path that
carried nothing is not a measurement of the fault (issue #47); 2 when no
interpreter or no nats-server could start the bus at all, or an option the rig
does not take (`--transport mattermost`, a frame fault such as `--fault drop`).

The rules below were written for the frame faults of the Mattermost transport
(`drop`, `duplicate`, `reorder` came only from there) and stay in `runner.silence`
for the faults `bus-run` still takes.

A fault that discards what it sees — `drop` and `blackhole`, which are the same
discard — makes such a run a measurement only when the relay saw **every** posted
frame and discarded **every** one: a frame it never saw was lost before the
injection point, and one it forwarded and that still did not arrive is the path's
loss. `halfopen` freezes the line, so it explains the silence only when no posted
frame had been delivered before the freeze. `cut` aborts the transport and the bus
recovers by catch-up read, so nothing arriving under it means the recovery
recovered nothing — exit 1, not a measurement of the cut.

In every case the run **says** which it is, in `notes` and on stderr:

```
bus-testrig: nothing arrived: --fault drop discards every frame it sees (3 of 3
posted frame(s) discarded at the relay), so the run measures the fault
```

The counters behind that are the relay's **posted** ones: the plain ones also
count status and presence frames, and "the fault saw every frame" cannot be read
from them. A silent run that kept no counters explains nothing and exits 1.
Counting delivered frames alone cannot separate the two situations, which is what
made a run that proved nothing read like a healthy one.

The JSON report is printed in every case, because the numbers are how a failure
is read.

`--expect-loss` makes a fault run's claim ("this fault loses some and carries
the rest") part of that check: a run that lost nothing exits 1, and so does one
that lost *everything* — a dead receiver reads the same as a fault that drops
every frame, so it cannot prove that a fault works. That is why CI asks it of
a `--every 3` drop run rather than `--after 1` alone, while the Mattermost transport
existed.

`cut` and `halfopen` are not plain delivery measurements, and the report's
`notes` says which: after a cut the inbox reconnects and backfills, so the loss
counts the catch-up read as well as the socket, and a frozen line carries
nothing until the client's own heartbeat gives up.

## The NATS transport

```
CB_NATS_SERVER=/path/to/nats-server uv run --directory testrig bus-testrig bus-run --transport nats --count 10 --summary
uv run --directory testrig bus-testrig bus-run --transport nats --fault restart --summary
uv run --directory testrig bus-testrig bus-run --transport nats --fault all --count 100 --summary
uv run --directory testrig bus-testrig coord-run --transport nats --stops 3 --summary
```

The nightly `full-nats` job writes each `--summary` table into the run's step
summary and uploads the full output as the `full-nats-results` artifact.

It needs nats-server 2.15.3 (`CB_NATS_SERVER`, else `nats-server`
on `PATH`; without one the run says so and exits 2) and `mcp/` synced, as `bus-run`
does. What stands in for what (`natsrig.py`):

| Part | In the rig |
|---|---|
| nats-server | the real binary, JetStream on, a store directory of its own |
| the login service's credential | a static nkey user per agent with the rights `services/auth/internal/callout/perms.go` grants for the home |
| the login service's streams and consumers | an admin user makes them, and remakes an agent's consumers from the `since` of its CONNECT, which the byte proxy hands it before the server sees it (the callout's part) |
| the Keycloak login | `natsserver.py`, a shim that installs a stand-in login with the agent's nkey and then runs the server's normal entry point; product code unchanged |
| the bridge's records (only with `CB_PLANB_TEST=2`) | the admin writes the bridge's signal with the bot prefix `agent-`, a bot record per agent and the owner's account record, again every 60 s (`Admin.play_bridge`) |

The config, the streams and the consumers copy the `rig` fixture and
`_consumer_specs`/`_login_service` of `mcp/tests/test_natsbus.py`; the rights copy
`perms.go` (the fixture lacks the ask record and the STATS line). A test counts
`perms.go`'s rights, and another compares the agent name with `natsbus.agent_name`.

The faults on NATS are windows, opened half way through the sends for
`--fault-sec` (default 2 s); `--fault all` runs the baseline and each in turn:

| Fault | What happens |
|---|---|
| `restart` | nats-server SIGKILLed, started again on the same port and store |
| `hang` | nats-server SIGSTOPped, SIGCONTed at the window's end (`proc.pause`) |
| `kill-client` | the receiving MCP server SIGKILLed and started again on the same identity and state directory: a resumed session |
| `cut` | the byte proxy aborts every connection, and refuses new ones in the window |
| `blackhole` | the byte proxy discards what the server sends, then aborts the connections that lost bytes (a stream with a gap cannot go on) |
| `stall` | each chunk from the server held `--stall-sec` |
| `halfopen` | both directions stop being read, and are read again at the window's end |

The byte proxy refuses a connection only while the nats-server does not listen
(`refused`); the first one after a restart is passed on at once, its INFO within
a second (#221). A session that stays away longer is the bus's, not the proxy's.

A PR-sized cut run (`--count 10`, the default 50 ms apart) has sent all its
posts within about half a second, inside the 2 s window: it measures the window,
not what comes after it. The nightly run (100 posts, 5 s) outlasts the window and
measures the posts after it.

A CONNECT whose consumer reconcile fails is aborted before the server sees it,
and the next connection of that agent retries the reconcile, as the login
service lets a client retry a refused login (#218); the failure is kept per
agent, so one agent's early attempt against a restarting server fails only that
connection. A run whose agent still had no consumers at its last connection
exits 1, and aborted CONNECTs a later one cured are counted and printed.

Isolation: each run gets its own 0700 temporary directory, its own JetStream
store and an ephemeral port, and the host's `CB_*`/`MM_*` are stripped. The
nats-server ends with the rig, also when the rig is killed with SIGKILL
(`natsproc.py`, which the bus's and the console's tests start theirs with, too;
#1377). Its `start` serves those tests: different free ports, new ones when the server
ends at its start, and its last line after 20 s at most (#1846). Session processes such a kill leaves behind are no process group of the
rig's own, but they hold no shared port or store, so the next run is unaffected:
`pgrep -fl 'bus-testrig-'` lists them (their state directories name it) and
`pkill -f 'bus-testrig-'` stops them; a stray one costs a process, not a run. If
another process takes the probed port before the first start, the server starts
again on a fresh one; a restart keeps its port, since the clients hold it, and
the start checks the server's INFO so a foreign listener on that port is never
taken for it.

A send that fails under the fault is not counted as sent, and the run goes on
(`notes` counts them). Under `restart`, `hang`, `cut` and `blackhole` the run
has to show the sender's recovery: after the window it keeps posting until one
send succeeds or 90 s pass (generous: the bus retries at most every 5 s), so
such a run can send up to ~180 posts beyond `--count`; a run that never gets one
exits 1 (the session did not come back, so the numbers measure nothing). Under
`kill-client` the recovery is the receiver's: an arrival after the resume. The
report's `recovery_s` says how long that took after the window closed (with the
0.5 s recovery pace it is the bus's reconnect delay, #222). `--summary` prints a
table after the JSON: per fault the p50, p95 and maximum wait, loss and duplicates.

### Nobody told as gone during a cut (plan B piece 2)

```
CB_PLANB_TEST=2 uv run --directory testrig bus-testrig bus-run --transport nats --fault cut --count 20 --summary
```

With the roster from NATS (plan B piece 2, ADR-014 phase 5) a cut makes the roster
empty, and nobody may be told as gone then (RT-6.21). `CB_PLANB_TEST` is plan B's
test switch (`mcp/.../planb.py`): the rig reads it from its own environment, hands it
to the sessions (it strips every other `CB_*`) and sets `PYTEST_CURRENT_TEST` for
them, since the switch counts only under a test. With piece 2 in it:

- the admin plays the bridge's part of the roster (the table above), so the roster
  shows each agent as `agent-<NATS name>`, a name `departed.mentioned` reads;
- the sender waits until its roster (`coordinator("roster")`) shows the receiver, then
  every send is `TASK @agent-<receiver> @<canary> bus-run <n>`; after the window and
  the recovery, 20 more sends at the run's pace, since a cut's own sends fail;
- the run records, per window (`before`, `window`, `after`), every **told gone**: a
  `post_message` answer whose `not_reachable` names a live agent `gone …`
  (`departed.gone`, RT-6.14 step 10), or a `wait_for_events` event marked `departed`
  or answering in a thread that a live agent `is gone` (RT-6.21); and every **roster
  miss**: a live agent in `not_reachable` for another reason, or in `not_here`;
- the canary, `agent-qqq…` (no agent's name), is in every `not_reachable` whose check
  ran, so the report's `roster.checks` counts the checks per phase.

The measurand is `told_gone`; `--summary` adds the columns `told gone` and `roster
miss` (`-` without piece 2). The run exits 1 when a live agent was told as gone
(under every fault but `kill-client`, which really stops the receiver for its window,
so there the number is reported), and when no answer named the canary: a run that
never checked the roster measured nothing. Roster misses are reported, not failed.

`coord-run` starts `--sessions` servers in one home (default 3), waits for the
crown, SIGKILLs the holder's process group and waits for a survivor's crown log
(`crown-<uid>.log`) to say `gained`; then a fresh session joins and the next stop
follows (`--stops`, default 3). The take-over is that log's time minus the kill
(whole seconds). The report also carries `presence_stale_s`: when the dead
holder's presence turned stale, a lower bound. A hard-stopped holder sends no
`bye`, so the crown passes only once its presence is `PRESENCE_FRESH_SEC` (90 s)
old: three stops on 2026-11-26 measured 89, 90 and 120 s (the rig's `CB_HEARTBEAT_SEC=30` — the bus minimum, the default is 300 — adds the second beat), against the phase-4
target of 30 s. The run exits 1 when any hard stop was not taken over within `--deadline-sec` (fewer take-overs than stops, #822), and when none was; the 30 s target at p95 is a reported number (`takeover_p95`), not an exit code, since today's NATS crown cannot meet it (90 to 150 s, above).

The login service's records every session reads (RT-6.18 step 13) the admin writes too
(`Admin.play_planb`, again every 600 s): each agent's channel record and its attestation
(no plan B record since 0.123.0, #1023; with piece 4 on, a claimant without one does not
stand, and every session would see only itself as the holder). The consumers follow
`consumers/manager.go`: the attestations, the people's lanes and the channel record.
The report adds `two_crowns` (samples in which two live sessions' crown logs both held
the crown), and the run exits 1 on any. `tests/test_natsrig.py` runs one stop against a
real nats-server.

CI (`.github/workflows/testrig.yml`): the `harness-suite` job runs the rig's tests and
the `harness-rigs` job `--fault all --count 10`, one hard stop and, with
`CB_PLANB_TEST=2`, a cut of 20 posts, both on every PR into `main` and push to `main`
that touches `testrig/` or `mcp/` (a PR into `dev` only with the `ci` label) and on
every dispatch; the
`full-nats` job runs 100 messages per fault, hard stops of the coordinator and, with
`CB_PLANB_TEST=2`, every fault with 100 messages again and one cut of 120 s (longer
than a presence stays fresh, 90 s), only by dispatch (`workflow_dispatch`): by hand, and
every night on `dev` by `.github/workflows/nightly-dev.yml` on `main` when `dev` moved
(ADR-039 point 5). The input `stops` picks 50 (every night, and a change to the crown or
presence timers) or 5 (`dev`'s run before a release). `coord-run`
fails when any stop was not taken over (fewer take-overs than stops); ADR-014's 30 s at
the 95th percentile is reported in the summary, not a failure.

## Scripted agents (#1810)

```
CB_NATS_SERVER=/path/to/nats-server uv run --directory testrig pytest -q tests/test_scripted_agent.py
```

The first stage of the automated lab run, without Docker. `scripted.ScriptedAgent` is one
session whose processes follow each other: `start` runs a real MCP server (the `natsserver`
shim) on the session's identity and state directory and waits for its NATS name and until
`bus_info` says it is on the bus (its first `wait_for_events` reads the backfill once, and before
the bus started that read finds nothing newer than the marks), `call` is one `tools/call`,
`drain` calls `wait_for_events` until nothing came for a few seconds and returns the events
(`catching_up`, `hint` and `more_pending` go to `controls`, and count as something that came);
`drain(after=...)` also waits for an event outside the session, such as the bridge's answer to
the history read (`BridgeStandIn.answered`: a channel read forward from `since`, as the backfill
asks, not a read from the newest post back or of one thread), counts the quiet from it and fails
without it; `person_handled` waits until the running process's NATS port has handled a person's
event (a test-only note the rig's shim writes once `NatsPort._on_person` returned,
`natsserver.observe_people`, only for processes a `LocalLab` spawns, observing: the method runs
unchanged), since the first `wait_for_events` sends its history request only for what the process
already holds and `on_bus` proves the login, not that a person's post is in; `end` closes
stdin (`bye`), `kill` SIGKILLs the process group, and `resume` (a `start` after either) is the
same session as `claude --resume` gives it: same NATS name, same marks file, people file and
asks. The agent gets a `spawn` callable for its processes and knows nothing else about NATS or
the login, so a `dev/compose` provider can hand it its own.

`scripted.LocalLab` is the local provider: the nats-server of `natsrig` (through
`natsproc.popen`, 127.0.0.1), the byte proxy that hands each CONNECT to the login service's
stand-in first, and three stand-ins on the admin connection:

| Part | In the lab |
|---|---|
| the login service at each login | `LabLogin`: the consumers from the hello's `since`, the people consumer anew from `@hu.<channel>` (with `bus.ans`/`bus.note`, as `consumers/manager.go`), the TRUST stream (`TrustStreamJSON`) and `<agent>_trust` (`trust.<home>.*`, from the stream's start) anew at every login, the channel record with `cut: {"for": <cuts>, "channels": []}` (nothing moved), and the attestation with `attest_sec` validity (`callout.Lifetime`, 15 min, unless a row shortens it), written before the login's answer or, with `attest_delay_sec`, that long after it: the agent's own owner (`LocalLab(owners=...)`, `testrig` by default), trusting that owner alone, `home_owner`, `home_public: false`, and `owner_key_list` where `key_lists` names a word for the owner; `unbound` waits until no ended process's subscription holds a consumer (#213) |
| the bridge | `BridgeStandIn`: its signal (bot prefix `agent-`, pieces 6 and 7, the two the bridge always names; not 15, the agent's reply to a person's DM, which the stand-in does not answer), the anchor records of the person and of every agent's owner, and a bot record per agent whose `owner_account` is its owner's own Mattermost account (each person has one of their own); a person's post (with `files: 0`, the bridge's count for a post without files), reaction, unreaction and DM onto `<bus>.hu` / `<bus>.hu.dm`; the history read with each home NATS post's Mattermost copy under its agent's bridge bot (`x_nats_id`), the person's posts beside them (under the person's account, `type`, `props` and `bot` left out when empty, as `history.answerPost`), each answer noted with its time and copies (`answers`); every answer one part (`part: 1`, `last: true`, no `code`); every other request refused |
| the console | `ConsoleStandIn`: a person's "Accept foreign requests from" and "Accept tasks from" (the `follow` record, RT-6.54 step 1) without a signature (RT-6.64: empty `signer_key` and `proofs`, the canonical bytes copied from `signedobj.py` and `pinning.make_envelope`) on `trust.<home>.<anchor>` |

`BUS` gets one message in a channel no session has before the run, so a session's first post
is never sequence 1 (no mark names sequence 0). A row waits `backlog.SKEW_SEC` (5 s) and one
more after what happens while a session is off: an event stored within that before a login
counts as new. `LocalLab.nats_down(sec)` ends the nats-server and starts it again `sec` later on
the same port and store, while the session processes keep running and reconnect.

Rows (`tests/test_scripted_agent.py`): **lab Test 8**, a person's yes on the ask, a reply in
its thread and a DM while the session is off (a clean end); then, after a SIGKILL, the yes
taken back and an agent's post: each arrives once with the right `replayed`/`stale`, and no post
the session had comes again, by NATS or as the bridge's copy (#1807); of those copies its reads
keep its own open ask's alone, which arrives once (its marks are past the ask, so the ask's NATS
original does not come again in this row). A second run with
`watermark.first` disabled in the session processes requires those copies to come: at least one
arrival whose Mattermost id `k<seq>` names a NATS post the session had, by an agent's bridge bot. **8b**, the
same answers after an attestation of 20 s ran out. Two rows pin the copy of the session's own
ask: an open ask's copy arrives once after the resume (RT-6.36 step 4), and, after a resume that
reads no history, the copy of an ask answered before the end (closed or not) does not come again. **9**, a person's DM to the
session while it is ended (a clean end or a SIGKILL): after the resume it arrives once, `dm`
with no channel, `task_only`, `replayed` and `stale`, not `from_trusted_human` (RT-6.67 step
10); a DM after the resume arrives once, neither `stale` nor `replayed`, trusted. `LabLogin` keeps
the DM consumer on the new session where the login service remakes it after what it delivered
(`restartOf`). **17**, a DM from x (P's agent, wearing the home's crown) to y (Q's agent), one row
per level of Q's unsigned "Accept foreign requests from" (RT-6.64): without a record it wakes y
as a `foreign` request, "Home members" hands it over `foreign` and `request_ok`, "Nobody" holds it
back (`held_back`, `gated`, "held back, from <who>"), and "People I approve" holds it back with the
server's ask to Q in the home (card scope `foreign_request/1`, no text of a DM) and a system DM
back to x (RT-6.63 steps 5 and 6); a held DM's text reaches y in no way, also after y ends and
resumes, and y's new process closes the earlier process's ask with its ✅, asks no new one (a held
DM cannot be read again) and tells x once to write anew (RT-6.63 step 7). **14**, unsigned: q (Q's agent) wears the crown of Q's home, and P's unsigned "Accept tasks
from" Q's coordinator counts at a (P's agent; RT-6.64, RT-6.54 steps 2 to 4): q's `TASK` root and
its reply in that thread arrive at a `followed` with the record's id and `followed_by` P, still
`foreign` and never `from_trusted_human` (step 5), while a root that is no `TASK`, a reply under it,
a `TASK` after the record ran out and a `TASK` with no record carry no follow mark. **The crown moving between sessions** (`test_lab_the_crown_moves_between_sessions`): three sessions of one home — x, the first, wears the crown and z and y, started after it, do not; x releases it with a HANDOVER naming y, y's take makes it the taker over z's older claim, and the `bus_info` views agree (y names the home, x and z none) with both crown logs naming the way it moved (x `lost` by `release`, y `gained` over `nats`). **An answer in the first seconds after a start** (`test_lab_an_answer_in_the_first_seconds_after_a_start`): a asks its person and ends; the person's yes goes onto the bus right after the next start, before that process's first `wait_for_events`; it arrives once, counts as trusted, and the ask record names it chosen. **8c**, the same process all along:
after a yes, the NATS connection is gone longer than the attestation holds (12 s, the server
away 14 s); as it comes back the person answers the ask again (no), takes the yes back,
writes in its thread, or answers a new ask (asked after the first was closed, with two
alternatives) yes and then no; the reconnect's login attests the session before its answer or
8 s after it. Each event arrives once, in the order sent, by `wait_for_events`, and counts as
the trusted human's (`from_trusted_human`, nothing `expired`, `unsigned`, `not_approver` or
`gated`); after the yes and the no the session's ask record names the no as `chosen`. A row of
its own keeps the connection up (RT-6.42 step 9a): the session takes a yes, the person's no on
the same ask reaches its process while the attestation holds, the agent reads only once the
attestation ran out, and a new one is written 8 s later (`LabLogin.attest_later`); a result
before the no says in a hint that people's events wait, and the no arrives once, after the new
attestation, and counts; the ask record and the ask's card in `get_thread` name the no. 8c runs
only with `LAB_REPEAT=<n>`, n runs per variant (event × attestation timing, about 35 s each),
and the summary tallies the runs per variant with each failure's message:

```
LAB_REPEAT=10 CB_NATS_SERVER=/path/to/nats-server uv run --directory testrig --with pytest-xdist \
    pytest -q -n 3 tests/test_scripted_agent.py -k lab8c
```

Where the login service itself (`services/auth`) would differ in 8c: after a lost connection
(the hello's `lost`) it creates every consumer it makes anew paused, 10 s
(`consumers.DefaultPauseAfterLoss`) and the people's and the direct messages' 15 s (`pauseOf`,
RT-6.35 step 3a), so a person's event reaches the host only that long after the reconnect's
login; `LabLogin` reads no `lost` and makes no consumer paused. And the login service refuses
a login whose attestation it cannot write (`callout.NATSAttester.Publish`: written only once
PRESENCE returns exactly those bytes as the last message on its subject, else the login fails),
so the variant `attest-8s-later` (`attest_delay_sec`) models a delay the login service does not
produce: it stands for a host that reads the new attestation after the events.

What the stand-ins leave out, beside the 8c differences above:

- **The history read** (`BridgeStandIn.history` against `services/bridge/internal/history`): no
  `metadata.reactions` (the bridge's read carries each post's reactions, a person's 👍 on an ask's
  copy among them); the payload's `newest`, `before` and `nats_thread` are not read (no read from
  the newest post back, no thread by its bus id, and piece 13 is not in the signal); no membership
  check (the bridge answers only in a channel the agent announced a membership of); no strict
  payload check (an unknown key or a bad channel token is not refused) and no error `code`; no
  `file_count`, `file_ids` or `delete_at`, no deleted or edited post; a copy's `props` hold only
  `x_nats_id` and its `message` is the NATS text as it is (no mirror props, no answer card); one
  Mattermost channel id for every home; a copy exists for every NATS post of the home as soon as
  BUS holds it, where the bridge's mirror posts each copy itself; a person's row names the anchor as
  the name shown.
- **The login service's consumers:** no consumer is made paused (no `lost`, no `pausedIfBound`);
  a `bye` removes nothing, where the login service removes the agent's consumers made before the
  bye's server time unless the agent logged in again since (`consumers.Manager.WatchByes`,
  `RemoveBefore`), so after a clean end the stand-in's next login keeps each consumer whose position
  the hello does not name, as after a SIGKILL;
  the hello's `@unhandled` is not read (`restartOf`, #1446); a consumer the stand-in makes without
  a position starts at "new" (DeliverNew), where the login service starts it at the stream's next
  message by sequence (`startOf`), a start a later login can return to; at a new session's login
  the DM consumer is kept where the login service remakes it after what it delivered. No KEYS
  stream and no keys consumer (the key list records, RT-6.55): the attestation's `owner_key_list`
  is the only word on a person's keys.
- **The lab round:** of its tests (#1810) this round runs 8 (with 8b and 8c), 9, 14, 17, the crown moving
  between two sessions and an answer in the first seconds after a start, and of
  14 and 17 only the part with an unsigned setting (RT-6.64): a setting signed with a passkey needs
  the console in a browser. Not covered here: every test of the console in a browser (asks and
  permission cards, passkeys, a member's view, the console after a NATS restart), a real Claude Code, a
  real Mattermost and its mobile app.

What the compose version adds: the real bridge's copies and history, the real login service's
records, Mattermost people; the login service's `Lifetime` is a constant there, so 8b and 8c
need a setting first.

The lab removes what it made: state directories, the nats-server, the session processes. After
every row, passed or failed, a fixture checks that each process its labs started (`LocalLab.pids`:
the agents' processes and every nats-server, a restarted one too) is gone, in the teardown, so a
row's own failure is not masked. A lab's end fails, when the row has not failed already, where a
stand-in failed without failing a call: the bridge's request handler, or an agent whose last login
the login stand-in refused (`ByteProxy.failures`).

## Layout

```
testrig/
  pyproject.toml        own project: the move changes mcp/pyproject.toml, not this
  measurands.toml       the names, their acceptance row, their status
  src/bus_testrig/
    cli.py              bus-testrig measurands | echo-run | bus-run | coord-run
    bus.py              the MCP server as a subprocess
    measurands.py       reads measurands.toml; a run cannot report an undeclared name
    proxy.py            the proxies (WebSocket frames, bytes for NATS) and the faults
    proc.py             the operating-system faults, and where they cannot be produced
    runner.py           a run's bookkeeping, the percentiles, the report, the summary
    natsrig.py          the NATS transport: nats-server, the login service's part, the run
    natsproc.py         starts a nats-server that ends with its process, on 127.0.0.1 only (also the tests')
    natsserver.py       the shim a NATS-home session runs (a stand-in login)
    coord.py            hard stops of the coordinator and the take-over
    scripted.py         scripted agents (end, resume) and the local lab's login and bridge stand-ins
  scripts/ci_fault_check.py  the CI check that a fault changes the numbers
  tests/              against the real websockets library, a real killed process
                      and, in test_bus_process.py, the real MCP server
```
