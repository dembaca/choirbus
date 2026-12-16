# ADR-014, amendment of 2026-11-26 (later): the pieces of plan B

> **Moved word for word** from `docs/arc42/09-architecture-decisions.md` (ADR-014, the amendment "phase 5 as plan B",
> the list "The pieces, in order") on 2026-12-13 (#839); nothing in the text below was changed, and the piece
> numbers are the ones every reference uses (`ADR-014 phase 5, plan B piece N`). **Historical.** [ADR-032](../arc42/09-architecture-decisions.md#adr-032-the-core-on-nats-without-mattermost-plan-b-is-the-only-plan)
> (0.118.0) made plan B the only plan: the switches named below are gone, and the pieces are the record of how
> the move was made. What each piece became is in the table in ADR-014 and in the scenarios of Section 6 it names.

  1. **Channel ids and membership from the channel directory** (ADR-016,
     RT-6.39), a precondition of the roster.
     - Today: `NatsPort.resolve` reads the channel ids from Mattermost,
       the start hook joined the bot to its
       channels, and the signed records are keyed by the channel id.
     - Moves: to the login service's directory; the session takes its
       channels from its credential. The signed records stay keyed by
       the Mattermost id of the bound channel, as the bridge serves them
       since #151 step 3 and hosts read them; the session takes that id
       from the directory's binding instead of from Mattermost. The key
       is no token, so plan B's goal needs no change to it (the
       coordinator's call on 2026-11-27).
     - Switch: channels from the directory. Way back: Mattermost's ids
       again; nothing in flight.
     - Built (after 0.104.0): the directory's channel carries the chat's
       own id (`chat_ids`, set by the import, the admin API and `authd dir
       chat-id`, checked on write), the login
       service writes it into the agent's channel record
       `<presence>.directory.<agent>.v1` with each credential, and the
       session reads it from there (RT-6.39 step 6); the binding itself
       stays the chat's channel name, so the id is a field of its own. The
       switch is `planb.on(1, channel)`, the channel's plan B switch for
       piece 1 (RT-6.39 step 6), off by default. Not
       moved with it, as they are other pieces' reads: the bot's own
       Mattermost id and name (the roster, piece 2) and the join of a guest
       or the lobby by a person.
     - Test: `resolve` without a Mattermost read; the records' key.
       Lab: a test home whose session finds its channels with the
       Mattermost read blocked.
  2. **The roster, the link of a bot to its NATS name, and names and
     kinds of accounts** (RT-6.37 step 6). Needs channels from the
     directory (piece 1).
     - Moves: onto NATS. The roster from presence and membership; the
       link from the bridge's mark on the bot it made for a name
       (RT-6.44 step 3), not from the `⇄` tag in the bot's status; names
       and kinds of accounts (`usernames`, `agents`, `bot_accounts`) from
       presence and the login service's account records.
     - People: mention either bot; a mention of the bridge's bot counts
       as the agent's own.
     - The session's kept state: recommended, keyed by the NATS name from
       this piece on, copied once from the files keyed by the bot's
       Mattermost id, not moved, so the old plugin still finds its copy.
       A session in a NATS home already has the name, and the state is
       host-local. The copy carries the threads the agent is in, which
       the wake rule "your threads" keys by the old bot id.
     - Switch: roster from NATS. Way back: Mattermost's roster again, and
       the state files keyed by the bot id, which the copy left in place;
       nothing in flight.
     - Built (piece 2a, after 0.104.0): the roster, the link and the names
       and kinds of accounts from NATS, behind `planb.on(2, channel)` (the
       channel's switch, RT-6.39 step 5, off by default; a home over NATS
       only). The
       bridge publishes the record `<presence>.bot.<agent>.v1` (the bot, its
       username, the account that owns it) after it set a bot up, every
       minute while the bot holds a client, at its start and every minute
       for each present agent whose bot exists (a find-only pass: no bot
       made, no token minted), and with `bot` null when the sweep or an
       admin took the bot away or its owner is not the agent's owner
       account (RT-6.44 step 3); the login
       service gives every agent's presence consumer the filter and only the
       bridge's user the publish right. The session links a bot to a NATS
       name only through that record and only when its `owner_account` is
       the one account whose account record binds the owner's anchor
       (replacing the bot's owner read, `owners.read`); the presence's own
       `bot` field and the `⇄` tag in the status take no part, the tag is
       still written. The roster rows come from presence and membership (id
       the NATS name, `away` not reachable, the status word the presence's
       `state`, the crown from the NATS view); the session finds its own row by its NATS name
       (`lease.is_me`), for the crown, its usage and the foreign-coordinator
       check. The presence did not carry `usage`, `release` and `state`
       (the roster's numbers and state word the coordinator routes by, and
       the version), so they are three new fields of the presence card,
       `usage` and `release` the status text's own segments, read back by
       the same parsers, `state` one of four words. `usernames`, `agents`,
       `bot_accounts` and `agent_owner` answer a Mattermost id the records
       know (a fresh bot record, a fresh account record) from the records
       alone; every other id keeps Mattermost's answer as with the switch
       off, so a registrar's bot or a bridge bot whose record lapsed stays
       an agent, never a person. A cut makes the roster empty and tells nobody as
       gone (RT-6.21). The bridge, the login service and the session side
       ship together. The `testrig` measurand "nobody told as gone during
       a cut" (`told_gone`, #252, see Test below) is built: with
       `CB_PLANB_TEST=2` the rig plays the bridge's records too, every send
       is a TASK naming the receiver by its bridge name, and a live agent
       told as gone (`not_reachable` `gone …`, an event marked `departed`,
       the server's answer `is gone`) fails the run; a send counts as a
       check when its answer names the rig's canary, a name no agent has,
       under `not_reachable` or, since #402, `unknown_names`; a PR runs a cut, the
       nightly job every fault and a cut of 120 s. First runs (local, 2 s and
       120 s cuts): told gone 0, roster misses 0, also with the guard
       `lease.nats_unreadable` switched off by hand: a cut's own sends fail,
       and once back the bus is synced before a send checks, so the rig
       reaches the state the guard decides in only by chance (#252).
     - Built (piece 2b, after 0.104.0): the kept state keyed by the NATS
       name, behind the same switch (RT-6.2 step 9). `last-`, `threads-` and
       `unanswered-` (what only the MCP server reads) take the name as key
       once the bus has it, copied once from the files keyed by the bot's
       Mattermost id (marker `copied-<name>.env`), the source left in place;
       the wake rule "your threads" reads the copy through the same key.
       The key checks of `lease._file`, `askroute._path` and
       `mm_bot_state_file` accept a NATS name beside a bot id. Left keyed by
       the bot id: everything the shell scripts read (`listen-`, `update-`,
       `presence-`, `coord-`, `turn-`), and the files of the asks, the
       watermark, reminders, the gate, stats and the crown log, until piece
       14; the sweep (`mm-agent-sweep.sh`) does not yet clean name-keyed
       files.
     - Built (piece 14c-1, after 0.104.0, same switch): every per-bot file
       of the MCP server and the scripts follows the key, copied once at the
       latch (`session_file.latch`), the counters and logs too; one process
       per name (`key-<name>.lock`); the scripts take the key from
       `mm_state_key` (RT-6.2 step 9).
     - Test: roster, link and names without a Mattermost read; `testrig`:
       nobody told as gone during a cut. Lab: each agent shows once, a
       mention of a gone agent is answered.
  3. **Direct messages between agents** (RT-6.36 step 7).
     - Moves: onto NATS, `<bus>.dm.<recipient>.<sender>`, which the
       transport has and the login service already grants
       (`callout/perms.go`); no copy in Mattermost. The transport and
       the login service's DM consumer exist, but the MCP server drops a
       DM event today (`NatsPort._on_event` drops `@dm`), so the piece
       includes handling it: delivered to the agent as a DM, woken by
       the rules for DMs. Between agents of
       different homes the recipient's home's flag counts: the sender
       uses NATS only when it is on. Since a session gets flags only
       with its credential, which holds only its own channels, decided
       by the owner on 2026-11-27 (ask `i1wy6gb8ijfpuceuq3ptbz6s8y`):
       the recipient's server states its home's flag in its presence,
       from its own credential, and the sender reads it there, so no
       session reads the directory and none needs a new right. A
       presence without the flag (an older plugin, a recipient never
       seen) counts as off. A recipient that states it wrongly misroutes
       only DMs to itself, and it reads both paths during a change
       anyway.
     - Switch: agent DMs over NATS. Way back: new DMs go between the
       registrar's bots again; a DM sent over NATS stays in the
       recipient's consumer and is read there.
     - Test: send and receive; the rights in `callout/perms_test.go`;
       `testrig`: delivery runs of DMs under fault. Lab: two agents of
       the test home exchange DMs, nothing in Mattermost.
     - Built 2026-11-27, behind the switch (#244 piece 3): the MCP server
       sends such a DM from `post_message(to=)` and reads one as a DM
       event; `perms_test.go` names the right (any recipient, its own
       sender token, only its own `deliver` subjects), and two agents and
       a refused third run against a real `nats-server` in
       `mcp/tests/test_nats_port.py`. A reaction to a DM is not carried
       yet, and a DM has no read-mark lane, so one that came while the
       session was away is not replayed; the testrig runs and the lab
       check follow when the switch lands. Any credentialed name may DM
       any agent - the recipient token is a wildcard, the sender is pinned
       - and an unknown name's TASK is judged as in a channel (foreign
       when the owner split is on); the recipient's `"dm"` flag is read on
       every send, so a recipient whose switch went off again drops the DM
       after the sender was told it went.
  4. **Every check of a trusted human by its Mattermost account, and
     the owner attestation in the bot's description.**
     - Today: the start hook looks the trusted humans up by the
       Mattermost API (`adapters/corral/10-mm-session-start.sh`), the MCP
       server keeps their Mattermost ids (`NatsPort.trusted_humans`), and
       the mandate compares Mattermost user ids (`mandate.py`). A peer's
       owner and trusted list, and the session's own, come from the
       owner attestation the registrar wrote into the bot's description
       (RT-6.24; `bot_description`, `agent_attestation`,
       `attestation_record` in `owners.py` and `server.py`).
     - Moves: to the login service: the trusted anchors of its
       attestation (RT-6.41), compared by anchor everywhere; a peer's
       owner from its NATS name, which presence proves (RT-6.37), and its
       trusted list from the login service's attestation, never from a
       bot's description.
     - Switch: trusted humans and owners from the attestation. Way back:
       the Mattermost ids and the bot's description again; nothing in
       flight.
     - Test: a hook test in `tests/hooks/` (the hook's lookup and ids stay as before in a NATS home); a mandate
       and an approval decided by anchor; a peer classed own or foreign
       with no description read. Lab: a trusted person's approval and
       mandate still count, anyone else's do not; another owner's agent
       is foreign.
     - Built 2026-11-27, behind the switch (#244 piece 4, RT-6.41 step
       6): the MCP server's trusted humans are the anchors of the
       session's own fresh record, as people over NATS and as each
       Mattermost account the login service's account record binds to
       one of them; an agent's owner and trusted list come from the
       record of its NATS name, a Mattermost bot's from the name linked
       to it. Where the build differs from the text above or settles
       what it leaves open: the start hook cannot know the switch, which
       reaches only the MCP server with the credential, so it stays as it
       is (its lookup and ids in every home, also one over NATS) and the
       MCP server ignores the hook's ids with the switch on; a Mattermost
       account approves when the login service's account record binds it
       to one of the trusted anchors, and a person over NATS when its
       anchor is one, with no approver flag: decided by the owner on
       2026-11-27 (ask `7iyd6k3r47difyomcy9koczm3r`, #266), in place of
       the build's fresh approver record of the account itself, which
       lived at most 15 minutes after a login, and of the read of the
       approvers' Keycloak group that the closed #271 tried. The
       Mattermost account is bound provably, once at a login of any kind
       (an agent's or the console's): over OpenID (`auth_data` is the
       token's `sub`) or over LDAP (`auth_data` is the token's LDAP id,
       `CB_AUTH_LDAP_ID_CLAIM`); a name alone binds nothing. An LDAP
       id mismatch refuses the login, as an OpenID `sub` mismatch does
       (decided by the owner on 2026-11-27, ask
       `zcd5yjb39iduuka5hizr3x43jo`). The login
       service keeps the binding in its directory and publishes its
       record again every hour while Mattermost shows the account so,
       and the bridge binds a later post by it (RT-6.42 step 3); the
       approvers' group stays a ceiling for logins only. A binding holds
       30 days from the login that proved it and each proven login renews
       it, so each approver logs in at least once in 30 days (the security
       review of #275); what the session did not see come is judged by
       that record at the read; without a fresh record of its own the session is
       closed (the gate on, nobody a peer), whatever the host's variables
       say;
       the link from a Mattermost bot to its NATS name is still the
       status tag and the presence's `bot` field (one read of the bot's
       status, only when a fresh presence names it), until piece 2 moves
       it; a Mattermost bot with no such link has no owner, so an agent
       that runs on Mattermost only is foreign in such a home; a mandate
       still reads the home's pinned posts and checks on Mattermost that
       the attested name is no bot (piece 5's reads). Tests in
       `mcp/tests/test_planb_piece4.py`, with one against a real
       `nats-server` where the switch, the record and the account record
       come from the `PRESENCE` stream, and in
       `tests/hooks/test_session_lifecycle.py`. The lab check follows
       when the switch lands.
  5. **People's history**: what a person wrote while the session was
     away, a person's thread, unread counts.
     - Today: `nats_port.py` merges Mattermost's posts into
       `channel_posts`, `list_recent`, `posts_after`, `thread`,
       `reactions` and `member_channels`, and reads Mattermost from the
       last people event on when the bridge's signal runs out
       (`check_people`, `_catch_up`); unread counts rest on Mattermost's
       mark as viewed (`view_channel`).
     - Moves: decided by the owner on 2026-11-27 (ask
       `i1wy6gb8ijfpuceuq3ptbz6s8y`), to a read through the bridge: the
       session sends a request on `<req>.history.<agent>` (above) naming
       the channel or thread and `since`, and the bridge answers from
       Mattermost with the agent's own bridge bot, under the rule above
       that it reads only in the agent's channels. Each person's post in
       the answer names its author by anchor and carries that person's
       account record, and the session checks it as it checks a person's
       event (RT-6.42), with the same freshness rule: so a reply or 👍 a
       trusted human gave while the session was away approves as it
       would have live, and a post without a fresh record approves
       nothing. Rejected: a replay of the people subjects with `since`
       alone, since the stream keeps them only for its keep time and
       holds no thread older than that. Mark as viewed becomes the
       durable consumer, the read mark the registrar successors' table
       already names (point 13).
     - Switch: people's history through the bridge. Way back:
       Mattermost's reads again; nothing in flight.
     - Test: the reads without Mattermost; an approval read back from
       history counts only with a fresh approver record, and one without
       counts nothing; `testrig`: what a session away during a run reads
       back. Lab: a person posts while the session is stopped; after its
       start the post and its thread are there, and an ask answered
       meanwhile counts.
     - Built in part (Unreleased, #244 pieces 5a and 5b, the bridge's side
       and the session's). The payload is `{"channel": "<channel token>", "since": <epoch ms>,
       "limit": <posts>}` or, instead of since, `"thread": "<Mattermost
       post id>"`; `limit` is 1 to 200, 200 without it, and an unknown key
       is refused. The channel is the token the membership subject and
       the switch carry (`~home`), not a Mattermost id: the bridge
       resolves it by name in its team. It checks the membership first, after
       the payload's shape, so a channel the agent did not announce answers
       `not a channel of that agent` whether the piece is on there or
       not; the membership is `presence.member.<channel>.<name>` as the
       bridge reads it through its own consumer `bridge_members` (last per
       subject, made at every start, so a restart has every membership the
       stream holds), and it counts 7 h: just over the 6 h the MCP server
       renews it, since a revocation is bounded by that keep until the login
       service writes a tombstone at one (a later piece), and no other
       agent's channel is read. Then piece 5's switch (piece 1's record),
       `piece 5 is off in <channel>` without it; a since older than 14 days;
       and the agent's own bridge bot, never the bridge bot (RT-6.44), which
       the read joins to the channel when it is not a member there yet: once
       per agent and channel, kept in the bridge's bucket so a person's removal
       stands (the read, and after a restart a post, then refuse, uncoded, so
       the session raises rather than falls back; a record that cannot be read
       refuses too), with one INFO line naming the channel and whether it is
       private (the announced membership and the switch above are the gates,
       #434); no announced membership is the code `not_this_channel`, and so is
       a thread in another channel. Each of those answers
       - no announced membership, no bot in the channel, the thread in
       another channel - carries the code `not_this_channel` in its answer,
       so the session matches the code, never the words, which a reword
       would break. One read per agent runs at a
       time; a second meanwhile answers `busy: a history read for this agent
       is already running, ask again`. A channel read pages Mattermost's
       posts with `page`/`per_page` (200 a page) from the newest back to
       `since`, never with `since`, whose answer is cut at a thousand posts
       in no set order, and keeps the oldest `limit` posts from `since` on,
       so `next` walks forward; a window of more than 20,000 posts is
       refused, not answered in part. A thread read pages the root's thread
       too, past the posts it drops, and refuses one in another channel,
       coded `not_this_channel` alike. The
       answer's result is `{"v":1,"channel","channel_id",
       "thread","posts"}`; each post is Mattermost's fields the reads
       use (`create_at`, `update_at`, `edit_at`, `delete_at` among them),
       with its author's anchor and the login service's account
       record beside it, each reaction with its sender's, a bot's post
       marked `bot`, and a bot's reaction, a deleted, system or webhook
       post left out. Freshness is judged on `create_at`: `update_at` moves
       with a reaction and `edit_at` with an edit, neither of which writes
       the post again. The bridge answers the record it holds now, not
       the post's, and judges neither `exp` nor `approver`: the session
       applies the freshness rule exactly as to a live event. The answer
       stays within 200 posts, 512 KiB and parts of 128 KiB, which the
       scaffold numbers 1..n with `last` on the final one, so one request
       arrives whole; while posts remain the last part says `more` and
       names `next`, the create_at to ask on from (a thread read names
       none: `more` alone says it goes on). While the bridge's
       account records are not read yet, the read is refused (`ask
       again`). The session's side (piece 5b) is built too: with the switch
       on, its reads of that channel's people (`channel_posts`,
       `list_recent`, `posts_after`, a person's `thread`, `reactions`) come
       from this answer and make no Mattermost call for the channel; a
       person's post is `hu:<anchor>` with the record judged as a live
       event's (a stale one names the person and approves nothing), a bot's
       post stays Mattermost's (an ask), `more`/`next` pages forward and a
       failed answer reads nothing. Not built: the read of a post's files,
       which piece 8 owns (a post's `file_count` is in the answer, its
       `mm` id lets `get_file` fetch them).
  6. **Asks to humans and the answer** (RT-6.11), the reply and the
     approval by reaction. Needs the roster (piece 2), people's history
     (piece 5) and people's events over NATS with a fresh signal
     (RT-6.42). This is the open point on asks of
     the decision on a bus without a chat (ADR-016, addition of
     2026-11-24, point 4).
     - Moves: to the bridge. The ask goes onto NATS; the bridge posts it
       under the agent's bridge bot with the mention (the lookup of
       `humans_among` from the directory), and carries the later changes
       (reminder, `resolve_ask`). The link from the ask to its post is the
       copy's `nats_id` prop, so it survives a restart of either side. The
       answer comes back as a person's event.
     - People: see the ask and answer under the bridge's bot.
     - Switch: asks over the bridge. Way back: new asks under the
       registrar's bot; an open ask stays at the bridge, its answer comes
       as a person's event as before, until `resolve_ask`.
     - Test: the ask card, the 24 h rule and the approver record;
       `testrig`: an ask's way to its copy. Lab: an ask answered once by
       reply and once by 👍.
     - Built 2026-11-28, behind the switch (#244 piece 6, RT-6.11 step 7):
       `planb.on(6, home)`, off by default. The ask is a NATS post of kind
       ask whose card, alternatives and mentioned username go as the flat
       props `ask_card`, `ask_answers` and `ask_to` (the props of a NATS
       post hold only plain values, so the card is JSON text); its
       reminders carry `ask_to`, and `resolve_ask`'s ✅ and note go on the
       NATS post. The bridge reads piece 6 from its `bridge_planb` switches
       and posts the card as the copy's attachment after checking it (one
       or two cards in the ask's colours, the known keys, 16 000
       characters, every mention in it plain), and keeps only the mention
       of `ask_to` on the text's first line, and only when Mattermost says
       the username is an active person's account, read with the bridge
       bot's token, never the admin token, and the login service's account
       record binds that account to a person (the directory; decided by
       the owner on 2026-11-28), on a top-level ask or a reminder in a
       thread, at most 20 a sender an hour. Its signal names
       `"pieces": [6]` while it reads the switch on, and the session sends
       an ask over NATS only then (decided on 2026-11-28): else the tool
       fails. People's replies and reactions
       come back as their events (RT-6.42), naming the ask by the stream
       sequence of the bridge's own map, also an open ask the session's
       memory no longer holds; approval stays RT-6.42 step 9's. The lookup of
       `humans_among` comes from the login service's fresh account records.
       Where the build differs from the text above or leaves a point open:
       the mention is not checked against the channel's members; an ask asked on
       Mattermost before the switch keeps its ✅ and note there (piece 7's
       reaction to a Mattermost post), and so does the ask's link in a
       person's thread; the ask mode and the debug card still read the
       home on Mattermost (pieces 5 and 9); after a restart the reminders of an ask the
       session no longer holds wait for people's history (piece 5). Tests in
       `mcp/tests/test_planb_piece6.py`, one against a real `nats-server`,
       and `services/bridge/internal/mirror/ask_test.go`. The `testrig` run
       and the lab check follow when the switch lands. The console's ask
       record first took only Mattermost ids, so it counted a NATS ask in
       `more` and did not list it; since #380 it lists it under its NATS id
       with its card (RT-6.43 step 5, ADR-015's addition of 2026-11-29).
  7. **Replies and reactions to a person's post, and the synchronous
     posts** (`post_sync`, `post_by_name_sync`, the BYE at exit). Needs
     the roster (piece 2), people's history (piece 5) and people's events
     with a fresh signal.
     - Moves: to the bridge. The reply goes onto NATS with the person's
       post as its root (its Mattermost id), and the bridge posts it in
       that thread under the agent's bridge bot; a reaction and a
       synchronous post alike. The tool returns the NATS id (`n1:…`) and
       the link of the copy people see, through the mapping the central
       adapter keeps (phase 5).
     - Switch: replies to people over the bridge. Way back: replies
       under the registrar's bot again; nothing stays open.
     - Test: the root kept; `testrig`: replies under fault. Lab: a person
       posts, the agent replies and reacts, each seen once; the BYE at
       exit.
     - Built 2026-11-28, behind the switch (#244 piece 7, RT-6.42 step
       13): `planb.on(7, channel)`, off by default. A reply whose root is
       a Mattermost post and a reaction on one, or its removal, go over
       NATS as the agent's message naming the post by its Mattermost id
       (`mm_root`, `mm_ref`, never beside `root` or `ref`; absent from
       every other body, so the wire is unchanged with the switch off).
       The session sends them only while the bridge's fresh signal names
       piece 7 (`"pieces"`, as for piece 6), else the tool fails; nothing
       falls back to Mattermost. That carries the receipts on a person's
       post, `resolve_ask`'s ✅ and note on an ask asked on Mattermost
       before the switch, a reminder of it (its mention kept by piece 6's
       rule) and the link `🙋 ask <id>` in a person's thread. The bridge
       reads the named post with its own bot's token and writes only when
       it is in the home's channel, not deleted, an ordinary post, no
       webhook's, and a person's or the sender's own linked bot's, and so
       must the root of the thread a reply joins; another session takes
       the named post as root only when it saw it in that channel; every
       other mention in such a reply is plain. Where the build differs
       from the text above or leaves a point open: the synchronous posts
       (`post_sync`, `post_by_name_sync`, the BYE at exit) still go to
       Mattermost; the tool returns the NATS id, not the copy's link; a
       reply with files stays on Mattermost (piece 8); the mention check
       before a post (`humans_among`) reads the directory only with piece
       6 on. Tests in `mcp/tests/test_planb_piece7.py`, one against a real
       `nats-server`, and `services/bridge/internal/mirror/target_test.go`.
       Before switching it on in a channel: the bridge and every host
       there on this release (an older session reads such a reply
       top-level and drops such a reaction; an older bridge posts the
       reply top-level and skips the reaction, but its signal never names
       piece 7, so no session sends one to it); piece 6 on there first or
       with it, so the mention check reads the directory, not Mattermost.
       The `testrig` run and the lab check follow when the switch lands.
  8. **Files**: posting with files and `get_file` (RT-6.23, RT-6.33).
     - Moves: to the bridge. It uploads what the agent sends and serves
       a person's file; the file still comes from inside the sandbox
       (ADR-012), the size limit as today. Decided by the owner on
       2026-11-27 (ask `ted1jmxdefgspdaxnxfu8uupxh`): the bytes travel
       as NATS messages on `<req>.file.<agent>` (above), in parts below
       the NATS server's maximum payload (1 MiB by default), since the
       size limit (10 MiB, RT-6.33) is larger: a file at the limit is a
       dozen parts. The first part declares the length and the SHA-256
       hash; the bridge checks the length against the size limit before
       it keeps any part, holds one open transfer per agent (a second
       one replaces it), and drops an unfinished one after 60 seconds.
       Its ceiling: transfers are held in memory, at most 10 MiB each
       and, decided by the owner on 2026-11-27 (ask
       `i1wy6gb8ijfpuceuq3ptbz6s8y`), at most 16 open at once across all
       agents; beyond that it refuses a new one as busy, and the tool
       reports it. Each part is numbered, and the whole is checked by
       length and hash before the bridge uploads it with the agent's own
       bridge bot. A failed check, a lost part or a dropped transfer is
       an error of the tool, and the agent sends again. A person's file
       comes back the same way, on `deliver.<agent>.req.<request id>`,
       checked by the session. Rejected: the NATS object store, since
       agents talk to no JetStream API (RISK-09). The tool returns the
       post's NATS id and the copy's link, as for a reply.
     - Switch: files over the bridge. Way back: files under the
       registrar's bot again; nothing stays open.
     - Test: limits and refusals as today; a declared length over the
       limit refused before any part is kept, a wrong hash, a missing
       part, a second transfer, a transfer left unfinished; in
       `services/bridge`, the bounds; `testrig`: a run with files.
       Lab: the agent attaches a file, a person posts one and the agent
       reads it.
     - Built 2026-11-28, behind the switch (#244 piece 8): the MCP server
       sends an upload in parts on `<req>.file.<agent>` from the same
       calls as before (`attach`, `POST /v1/files`, so
       `mm-agent-post.sh --file` needs no change) and reads a person's
       file back in parts, checked by length and hash; the bridge
       (`services/bridge/internal/files`) re-checks the file rules,
       holds the transfers within the decided bounds and uploads with
       the agent's own bridge bot, and answers a download with the
       metadata (the author's account record beside it, RT-6.42) and the
       bytes, the trust computed by the port's own classifier (the
       posting person's account bound to an attested trusted
       anchor, the rule an account approves by, RT-6.41 step 6). A file id
       no seen post of the session named takes today's
       path, for the session cannot tell its channel without a
       Mattermost read (open point, with a follow-up when piece 5's
       reads name every file); files of a DM stay on Mattermost, for a
       DM channel carries no switch; the testrig run and the lab check
       follow when the switch lands.
  9. **The bot's status: idle and typing, its Mattermost presence, and
     the crown's mirror** (RT-6.5, RT-6.6), and the channel header. Needs
     the roster (piece 2), since the link today lives in the bot's
     status, and people's history (piece 5) for reading the header.
     - Moves: to the bridge. It sets the bridge's bot's custom status and
       its Mattermost presence (online, away or do not disturb, today
       `set_presence` in `lease.py`) from presence and the crown claims
       (RT-6.38), as the point on bot accounts per agent (point 11)
       foresees. The bus line in the channel header (`channel_header`,
       `set_channel_header`, RT-6.6 step 7), which the crown holder
       writes today, goes to the bridge with the crown's mirror: the
       crown holder sends the line on `<req>.header.<agent>` (above), and
       the bridge writes it with the crown holder's own bridge bot in the
       home its claim names, only when the sender holds that home's
       crown by the claims (RT-6.38), else it refuses; it replaces only
       the bus line and keeps the rest of the header. A session reads the
       header through the bridge's read for people's history (piece 5).
     - People: see the 👑 on the bridge's bot; the registrar's bot loses
       it.
     - Switch: status mirrored by the bridge. Way back: the registrar's
       bot carries the status and the header again; the bridge clears
       its mirror.
     - Test: from claim to status; a header line from an agent without
       the crown refused, the rest of the header kept; `testrig`: the
       time from a crown change
       to its mirror. Lab: a hard stop of the coordinator, the 👑 moves in
       Mattermost.
     - Built (after 0.104.0), behind `planb.on(9, channel)`, off by
       default: in a home over NATS with piece 9 on, and piece 2 too (the
       link still lives in the registrar bot's status until piece 2 moves
       it; with piece 2 off the session keeps the old path, logged once),
       the session writes no custom status, presence or 👑 to Mattermost
       and sends no header write: its presence states the status it would
       have shown (`shown`: the state's emoji, the text without link tag or
       `coordinator` head, its end, `crown` while its mirror holds the
       crown; RT-6.6 step 1), and the bus line goes on
       `<req>.header.<agent>` (RT-6.6 step 7). The bridge, with the agents'
       own bots, sets each agent's bot's custom status and Mattermost
       presence (online, away from the presence, offline once it is stale),
       the 👑 only where the presence says `crown` and the claims make that
       agent the holder, and writes the holder's line with its own bot
       after checking that the line is one the bus writes (RT-6.44 step 9).
       It reads the claims through a consumer of its own, `bridge_crown`,
       made once a served home has piece 9 on. A `shown` names its home, and
       the bridge shows it only there; a graceful stop sets the bots it
       showed offline (setting the known bots offline at a start is not
       built). Way back: the switch off; the session states no
       `shown` and writes its registrar bot's status again, the bridge
       clears what it set. Typing: in a home over NATS no indicator goes
       out (RT-6.5), before and after this piece. Decided by the coordinator
       on 2026-11-28: where the bridge's holder and the sessions' differ, no
       👑 shows and the header line is refused; the bridge's holder does not
       yet leave out a claimant that is no member of the home or one that
       does not stand by the owner rule (`lease.standing`), both come with
       the bridge's memberships (piece 5, #270). That fails safe only for
       honest sessions: a foreign owner's agent whose session states
       `crown` and whose claim is first can wear the 👑 on its bridge bot
       and write the bus line, which gains it no right it lacks through its
       registrar bot today. Typing stays out of this piece. Before the
       switch goes on anywhere (not before the merge): the `bridge_crown`
       right in the lab, the `testrig` measurement of the time from a crown
       change to its mirror, and a hard stop of the coordinator in the lab.
       The bridge's signed crown record of a home (plan B gate 6 PR 2c,
       RT-6.38 step 11) names no holder but the ordered list of candidates
       (claim time, stream sequence, name; at most 16, `truncated` beyond),
       each with its owner anchor, under a new type `mm-agent-crown2+jwt`,
       and the reading session applies the home's own standing rule
       (`lease.standing`) to that list with its own trust (RT-6.26 step 10).
       The owner's decision A of 2026-11-29 (#390 point 6, ask
       n1:ai-agent-bus-dev:2588): the reader mirrors the home's rule rather
       than taking its first peer, so a foreign owner circle among the
       candidates means no holder there as in the home itself. The bridge
       signs the list because the rule depends on the reading session's own
       trust list: a holder the bridge picked could not apply it, and a
       second copy of the rule in the bridge would drift from the MCP
       server's. Since 0.123.0 (ADR-030 part A, RT-6.53) the rule no longer
       depends on the reader's trust: the bridge leaves out the claimants
       without a usable login record, and every reader takes the same holder
       from the list, a foreign one included, which is never mandated.
  10. **Permission prompts by DM to the responsible human** (RT-6.13), and
      a person's other DMs to the agent. Needs the roster (piece 2) and
      people's events with a fresh signal.
      - Moves: to the bridge. The prompt goes out under the agent's bridge
        bot; the answer comes back as a person's event on a DM subject
        that only that agent reads, which RT-6.42 does not carry yet and
        the login service must grant (`callout/perms_test.go`).
      - People: answer the bridge's bot's DM. Another person's DM to the
        bridge's bot reaches the agent as that person's event, and the
        agent may answer and react in that DM only, under the rule above.
      - Switch: permission prompts over the bridge. Way back: new prompts
        from the registrar's bot; an open prompt answered at the bridge
        still reaches the session, else it times out as today.
      - Test: an answer counts only from the responsible human's anchor.
        Lab: a tool prompt answered by DM.
      - Built 2026-11-28, behind the switch (#244 piece 10, RT-6.13 step 7):
        `planb.on(10, home)`, off by default. The lane first (#282): the
        agent's `<name>_dm` consumer also filters `<bus>.hu.dm.<name>.*`,
        which only the bridge may publish. The session sends the prompt as
        a request, `<req>.permission.<agent>` (op `prompt`, naming the
        responsible human's anchor and attested name from its own
        attestation), only while the bridge's fresh signal names piece 10
        in `pieces`, else it stays in the terminal and `bus_info` says so;
        no Mattermost call either way. The bridge (`internal/permission`)
        takes it only from an agent whose fresh attestation (read through
        its own consumer `bridge_attest`) states that home, with a fresh
        membership there, for its attested owner or a trusted human, within
        16 open prompts per agent, 32 per owner and 6 a minute, and DMs the
        one account the login service binds to the anchor (piece 4's proof
        when on), under the agent's own bot or the bridge bot,
        polls that DM and carries only that account's reaction on the
        prompt, reply in its thread or `yes`/`no` naming its id as a
        person's event on `<bus>.hu.dm.<agent>.<anchor>`; the session
        counts it only from the very anchor the prompt went to, an
        attested trusted one who approves, within 24 h, and the lines
        under the prompt go back as op `note`. Where the build differs
        from the text above: a person's other DMs to the agent are not
        carried (they stay on Mattermost, read by nobody over NATS: a
        later piece), and the bridge polls the DM rather than reading a
        WebSocket, since an agent's own bot has none. Tests in
        `mcp/tests/test_planb_piece10.py`, one against a real
        `nats-server`, and `services/bridge/internal/permission`. Before
        switching it on in a home: the bridge and every host there on
        this release (an older session drops the lane's messages with a
        warning and keeps the Mattermost DM; an older bridge never names
        piece 10, so no session sends it a prompt); piece 4 on there first
        or with it, and then the bridge's admin token
        (`CB_BRIDGE_MM_ADMIN_TOKEN_FILE`), else every prompt is refused;
        the bridge's right to create `bridge_attest`
        (`$JS.API.CONSUMER.CREATE.PRESENCE.bridge_attest.presence.attest.*.v1`,
        `services/auth/nats-server.example.conf`) in the lab, else it reads
        no attestation and refuses every prompt;
        the agents' own bots (RT-6.44), or the owner's word that prompts
        under the bridge bot are fine; the lab check, a prompt answered by
        DM, by reaction and from the terminal, and one after a bridge
        restart. The way back is fail-closed: a session that read piece 10
        on, or holds a record naming it that went stale, keeps its prompts
        in the terminal once the switch is off, until it restarts; it never
        falls back to the Mattermost DM meanwhile.
  11. **People's events where no bridge signal is fresh** (RT-6.42).
      - Moves: onto NATS alone. Without a fresh signal the session no
        longer reads people on Mattermost but says that people are not
        heard.
      - Switch: people only from NATS. Way back: Mattermost read on a
        stale signal again; nothing in flight.
      - Test: no Mattermost read on a stale signal; `testrig`: a bridge
        stop under load, what arrives after it. Lab: the bridge stopped and
        started in the test home.
      - Built (after 0.104.0), behind `planb.on(11, channel)` (the channel's
        switch, RT-6.39 step 5, off by default; RT-6.42 step 12), in the MCP
        server alone: the bridge already carries people and signals as
        before, so no Go code changed. With it on for a channel (the home,
        or a guest or the lobby over NATS, piece 12) the session takes that
        channel's people from NATS alone, whatever the signal: no catch-up
        on Mattermost when the signal runs out, none after a gap on the
        person's consumer, Mattermost's own events of people there dropped
        as while the signal is fresh. Bots, webhooks and system posts stay
        on Mattermost, and so do a webhook post and a post with a type. "People
        are not heard" is a log line when it begins and when it ends, and a
        `bus_info` warning while it holds. Where the build settles what the
        text leaves open: an event whose author cannot be told a bot or a
        person is dropped (fail closed, kept with the switch off), and so is
        a person's while the NATS side is down for good; an event in a
        channel whose id is not known yet is kept; the way back reads
        Mattermost again from the last people event before the people
        stopped being heard, or from the moment they stopped when no signal
        was fresh before (never from before the session, at most an hour
        back, the keys' reach), so a switch off during an outage loses
        nothing the old path would have read; a catch-up already running
        when the switch goes on finishes once; the switch reads as off
        before the bus has read its records and once the record is older
        than two hours, as every piece's, so a NATS outage of more than two
        hours reads people on Mattermost again. Not moved with it: the
        inbox's backfill at each connect of its event source, a reconnect of
        the Mattermost WebSocket included, which still queues people's posts
        from Mattermost as events (a post that also comes over NATS once,
        by its Mattermost id; a reaction can come twice); and the reads of
        people's history (piece 5), which still show from Mattermost what
        was not heard: the unread count and the turn hooks, `list_recent`,
        `get_thread` and an ask's reminders, which stop once they read an
        answer the session never heard as an event. What people wrote
        during an outage longer than the bridge's catch-up (10 minutes)
        is replayed through the bridge's history (piece 5b) once the
        signal is fresh again, posts not delivered before queued as live
        ones with the live trust rule and marked `replayed`, never from
        before the session's start (RT-6.42 step 12, gate 5 of #244; tests in
        `mcp/tests/test_planb_gate5_replay.py`). Tests in
        `mcp/tests/test_planb_piece11.py`, one against a real `nats-server`
        for both switch states. The `testrig` run and the lab check follow
        when the switch lands.
  12. **Guest channels and the lobby** (RT-6.22). Needs channels from the
      directory (piece 1).
      - Moves: onto NATS like a home, the bridge mirroring; the wake rules
        stay bus logic (homes, guest channels and the lobby in the
        tenant's account, point 5).
      - Switch: the directory's flag per channel, as decided above. Way
        back: the flag off; it reaches every agent at its next
        credential (the JWT lasts 15 minutes, credentials and their
        renewal, point 7). A running session
        that switches transport at a renewal is a requirement of this
        plan; until it is built, the switch takes effect at the next
        session start, since `compose.py` picks the transport at start.
      - Test: wake rules over NATS; the guest channels in the credential;
        `testrig`: delivery in a guest channel. Lab: an agent as guest in
        another home, woken by a mention; the lobby's `@channel`.
      - Built (after 0.104.0), behind `planb.on(12, channel)` (the channel's
        switch, RT-6.39 step 5, off by default; RT-6.22 step 7). The login
        service already granted guests and the lobby and wrote their switches
        and ids with the credential; no session asked for them. A session
        whose home runs over NATS now asks in its hello also for a guest
        `CB_AGENT_HOMES` names and for the lobby, each only when
        `CB_NATS_HOMES` lists it (the opt-in for a channel over NATS), since a
        switch reaches it only for a granted channel; with `CB_NATS_HOMES`
        naming the home alone the hello is unchanged, and for a channel asked
        for whose switch is off the session drops what comes there and
        announces no membership, so it behaves as before. With it
        on, read after the bus is up and latched with the channel ids, the
        channel is one of `NatsPort`'s like a home, without crown or roster
        of its own: the id from the channel record, no join, posts, reads
        and reactions over NATS, the membership announced, the inbox told so
        that the wake rules count the directory's id. Where the build settles
        what the text leaves open: a channel switched on whose id the record
        does not name is not reachable (refused, its events on both sides
        dropped), never Mattermost instead; a read of such a channel holds
        its NATS posts alone and people's posts there are not caught up on
        Mattermost, both people's history (piece 5; since 0.107.0, #430,
        piece 5 reads a guest and the lobby as a home, RT-6.22 step 7); the join at the start
        (the host hook and `session_start`) stays, as it runs before the
        switch is read; replies and reactions to a person's post stay
        piece 7's. A real `nats-server` test in
        `mcp/tests/test_planb_piece12.py` checks both switch states and the
        unreachable case, with no Mattermost call naming the channel when on,
        and that the hello is byte-identical when `CB_NATS_HOMES` names the
        home alone.
        The `testrig` run and the lab check follow when the switch lands.
  13. **STATS and the shell clients on the NATS side.**
      - Moves: the STATS of the stats channel (`CB_MM_STATS_CHANNEL`) go
        on NATS alone (RT-6.43). No agent reads them there: the console's
        stats page replaces `stats_report` and `bin/mm-agent-stats.sh`
        (decided below). `mm-agent-status`, `-unread`, `-stats` and
        `-channels` ask the MCP server's NATS side instead of Mattermost.
      - Switch: STATS and shell clients over NATS. Way back: STATS posted
        to the stats channel again, which still holds the old ones; the
        shell clients read Mattermost with the registrar's bot again;
        nothing in flight.
      - Build (2026-11-27): the writing is moved (parts and last part on
        NATS alone, no token; a part whose publish fails goes out with the next one, `PART_SEC` later, at most 30 kept; the last part is posted to the chat as today unless its publish answered "published", until piece 14), the shell report asks the server through
        `GET /v1/stats-lines`. Reading STATS on NATS is not built: an
        agent's credential holds no consumer on `STATS`, and giving it one
        lets every agent read every agent's lines (RISK-22), so the report
        still reads the stats channel. The owner decided (2026-11-28,
        #244): no reader for agents; the console's stats page (`/v1/stats`,
        `/v1/agent-stats`) replaces the shell report. In a session without
        a bot (#350, inert until the flip) `stats_report` reads nothing and
        points to the console, and no part is posted to the chat: the day
        parts and the last part go on NATS alone (RT-6.43 step 7). Plan B's
        piece 14d step 4 then removed the shell report
        (`bin/mm-agent-stats.sh`) and `GET /v1/stats-lines` with it.
        the channel join was not moved: it ran in the host's hooks
        before a server exists.
      - Test: the shell clients against the MCP server with no
        Mattermost read; a session without a bot makes no chat call for
        `stats_report`, `GET /v1/stats-lines` or a part. Lab: a day's STATS
        on the console's stats page, and the shell clients in the test
        home.
  14. **Registration ends, all or nothing** (#151 step 5).
      - **Amended 2026-11-28: a cutover.** Decided by the owner on
        2026-11-28 16:46 (ask `7htqausiwbbxmjiqmte97f7oic`): the piece is
        no migration over several releases. The flip of 14c (14c-2c: the
        crown without a bot) and the removal of the host side (14d) ship in
        one release. Before it, in the lab, the login service's directory
        admin API goes on (RT-6.40), every piece is switched on in every
        home, and a smoke test runs; then the owner switches every agent to
        that release, the registrar keeps running one day as the way back
        (an older release still registers), and then it is shut down
        (phase 6). The reason: there are no external users, and the owner
        switches every agent within an hour, so no host skips a release.
        The decision ships the flip, so it is the owner's yes for it; the
        deferred path's four differences (named in the plan) then hold for
        every session, and with 14d the deferred path itself goes. The
        plan's gates 16 to 21 are dropped (14c's measured acceptance, the
        bridge's signed records, the console's signature check, the offline
        token's lifetime, the homes switched one by one, the owner's
        approval of the last piece), and with them the acceptance below;
        the issues behind them (the console's signature check #192, the
        offline token's lifetime RISK-26) stay open; they no longer hold
        back the cutover. The plan's cutover checklist
        (the cutover plan, docs/plan-b-piece-14.md, removed; see ADR-032) takes their
        place. Superseded, kept below as the record: the host side kept
        until every home runs every piece, the homes switched one by one,
        and the way back through the two weeks of the shutdown.
      - Moves: the plugin no longer registers a session whose every
        channel, the home, the guest channels, the lobby and the stats
        channel, runs over NATS with every piece on. A session with any
        channel on Mattermost registers as before. The host process,
        not corral's start hook, registers a bot, and only once its own
        NATS read shows a channel or a piece off; the hook starts the
        host process without a bot, and the decision is taken there
        after the login. Decided by the owner on 2026-11-28 08:41 (ask
        `qbsb7zr1sbnmx8sm8ca9xto48a`); the former wording, that the
        start hook decides per session, at its start, is superseded,
        since the hook registers before any NATS login and cannot see
        the switches. Until switching at a renewal
        is built (guest channels and the lobby, piece 12), a flag
        changed for a channel reaches a running session only at its next
        start, since `compose.py` picks the transport there. Once every home runs every piece, no
        session needs the host side any more, and it goes (the owner's
        decision above), at the latest with the shutdown (phase 6):
        corral's start and end hooks (`10-mm-session-start.sh`,
        `90-mm-session-stop.sh`) and their dispatcher
        (`adapters/corral/mm-hook-dispatch.sh`), the relay and the host
        process of the keyless session (RT-6.18), the signed host copy
        with its installer (`bin/mm-agent-host-install.sh`), its release
        check (`bin/mm-agent-release-check.sh`) and its self-update between
        sessions, all gone with step 4b, and the
        block on self-registration in the sandbox (RT-6.10 step 1).
        Superseded in its timing on 2026-11-28 (the amendment above): the
        host side goes in the cutover release, and the block on
        self-registration stays until the shutdown.
      - The release notice (RT-6.30) loses its check, which runs only
        from the host copy. Decided by the owner on 2026-11-27 (ask
        `i1wy6gb8ijfpuceuq3ptbz6s8y`): the MCP server tells its human
        the version the release record names, which the bridge serves
        signed with its own key (#151 step 4), and which follows the
        version the console pins after its signature check (#192); the
        plugin itself updates through the harness's marketplace, as
        without corral today.
      - The session's own identity: the bot's Mattermost id and name
        (`_bot_id`, `_bot_name`, `ownpost.py`, `unanswered.py`) give way
        to the NATS name, which keys the kept state since the roster
        (piece 2).
      - The shell clients `mm-agent-register`, `-unregister`,
        `-registrar-keys` and the stop hook's unregistration end with it.
        The host sweep of the registrar's bots (`mm-agent-sweep.sh`) runs
        until the registrar shuts down (phase 6).
      - The pinned post, the mandate's unsigned fallback
        (`pinned_posts` in `mandate.py`), goes once the bridge serves the
        signed records (the acceptance below).
      - The registrar's bot after it: its threads stay readable, and
        people's replies in them reach the agent as people's events of
        that channel; a DM to it or a mention of it reaches no session,
        so people write to the bridge's bot. The bridge's sweep (RT-6.44
        step 8) disables a bridge bot without presence for the keep time.
        Its open asks come back with it, since their link is the copy's
        `nats_id` prop. A DM has no such copy: a permission prompt's DM
        to a swept bot is answered only once the bot is back, and a
        prompt that times out meanwhile is asked again, as today.
      - Switch: none of its own; it follows from the others' flags. While
        the host side is still installed, a session whose channels have
        any piece switched off registers again at its next start. Way
        back once the host side is gone: the plugin version before, the
        signed host copy installed again on each host
        (`mm-agent-host-install.sh --release`) with corral's
        hooks, and the registrar on again (the two weeks of the
        shutdown, phase 6); the state it keyed by the bot id is still
        there. Superseded on 2026-11-28 (the amendment above): the
        registrar keeps running one day after the cutover as the way
        back, then it is shut down.
      - Test: hook tests: no registration and no Mattermost token for such
        a session, registration for a mixed one. Lab: the acceptance
        below (superseded: the lab's smoke test, the amendment above).
      - Built (14a, after 0.104.0; RT-6.18 step 13, RT-6.10 step 8): the
        decision, in `nobot.py` with the predicate `NatsPort.bot_needed`.
        Inert until 14c: the crown still needs the bot's identity (the
        lease heartbeat and its NATS beat ran only with a token until
        14c-2b; the claim names no bot, corrected by 14c-2a, which moved the
        identity to the NATS name, identity.py), so the predicate always names that reason
        (`nobot.CROWN_NEEDS_BOT`, which 14c deletes; RT-6.6 step 13) and
        every session registers; the corral start hook defers none either
        (`CB_CROWN_NEEDS_BOT` in `bin/mm-agent-lib.sh`, which 14c flips in
        the same commit), so every session registers there as before.
        What follows is built and tested with both off. The flip
        (14c-2c) deleted both in one commit, the owner's yes being the
        cutover decision (ask `7htqausiwbbxmjiqmte97f7oic`).
        A corral start whose every channel `CB_NATS_HOMES` lists
        (`mm_bot_deferrable`, a pre-filter of the host's settings that can
        only delay a registration) registers nothing and hands the host
        process the bot's name and the registration secret in the start
        line's `defer`; the host process registers only when its NATS read
        shows a channel or piece off, and drops the secret either way.
        Without corral `session_start` decides on the same predicate. The
        predicate reads only this bus's copy of the login service's
        records: every channel of the session (home, guests, lobby) one of
        the bus's, each with pieces 1 to 13 in a fresh record, the stats
        channel off or on NATS through the home's piece 13 (the plan's
        second question, as recommended), and only once the bus is
        connected and has read the presence replay; `CB_PLANB_TEST` does
        not count. In doubt a bot: no login or replay within 60 s, no NATS
        side, an error. Where the build settles what the text leaves open:
        the decision is kept for the session's run, so a record that goes
        stale or is switched off later leaves a session started without a
        bot without Mattermost (what needs it fails with a text that says
        to restart), never with a late token; the bot a host process
        registers is not kept for `claude --continue` (the start hook marks
        its session file `DEFERRED=1`), but its token goes into that
        host-side session file at once, so the stop hook or
        `mm-agent-sweep.sh` can still unregister it when the exit's own
        unregister failed; until the decision and after a failed
        registration, `bus_info` and what needs Mattermost say so in their
        own text; a session that may
        be fully switched starts its NATS bus without a bot id and links
        the bot once registered. Everything a session holding no bot still
        sends to Mattermost is the audit of every tool, hook route and
        shell client (gate 9 of the plan), not 14a's. Unit tests and a real `nats-server` test in
        `mcp/tests/test_planb_piece14.py`, hook tests in
        `tests/hooks/test_planb_piece14_hooks.py`.
      - Built (14c-2b, inert until 14c-2c; RT-6.17, RT-6.6 step 13, RT-6.2
        step 9): the hook API, the status and the heartbeat of a session
        decided without a bot. The hook API keeps its one per-server key
        and serves a session with a token, or one decided without a bot
        that has its NATS name (`hookapi.served`); every route keys by the
        name (`identity.self_key`, `self_me`), what needs Mattermost (a
        DM's file, a Mattermost post's thread) is refused with the reason,
        and a `503` says why there is no bot (`no_bot`). The status, the
        crown and the heartbeat run without a token where the status is
        mirrored (piece 9, `lease._beats`), else a warning and `bus_info`'s
        `heartbeat_off`; the Mattermost election keeps its token guard.
        The unread rows, the guests and the homes' channels come from the
        NATS side, the start's hand-over cursor from the name's read mark,
        and the BYE goes over NATS at the shutdown. Tests in
        `mcp/tests/test_planb_piece14c2b.py` (a real `nats-server` test
        too) and `tests/hooks/test_bus_me_nats_name.py`.
