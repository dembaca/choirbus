# 8. Crosscutting Concepts

## Overview

Concepts that hold across several building blocks. Kept to what a change in one
of them must keep in mind.

---

## 8.1 Records across versions

The central bridge and the hosts it serves are updated apart, so a record the
bridge writes is also read by hosts of older releases, each with the strict reader
of its own release. Each plain-JSON record has a fixture in
`mcp/tests/testdata/bridge_records/` that its Go writer's test compares byte for
byte (`go test ./internal/agentbots ./internal/inbound ./internal/mirror
./internal/goal ./internal/requests ./internal/history -run 'HostFixture|FixtureTheHostReads' -update-bridge-records`
rewrites them). The MCP server's rows
([`test_bridge_records_older_hosts.py`](../../mcp/tests/test_bridge_records_older_hosts.py),
[#566](https://github.com/dembaca/choirbus/issues/566)) run every fixture
through today's reader and through the readers of 0.108.0 and 0.109.0, loaded
from the release tags. A checkout without the tags (CI's shallow one) relies on
the last run that had them: that run recorded a digest of each reader, covering
the function and every module-level name it reaches in the package, and of each
fixture; once one of them changes, CI fails until the rows run again with the
tags (`mcp/tests/older_hosts.py`).

| Record | Writer (in the bridge unless named) | Format | Host reader | Older readers its row runs | Expected outcome |
|--------|-------------------------------------|--------|-------------|----------------------------|------------------|
| Bot record, hash name `<prefix><NATS name>` | `agentbots`, `announce` | JSON on `presence.bot.<agent>.v1` | `natsbus.decode_bot_record` | 0.108.0, 0.109.0 | read by all |
| Bot record, readable name `<prefix><owner>-<short>` (#413), from the 0.109.0 bridge on | `agentbots`, `announce` | JSON on `presence.bot.<agent>.v1` | `natsbus.decode_bot_record` | 0.108.0, 0.109.0 | **0.108.0 refuses it** ("username is not a prefix plus the agent"), 0.109.0 and later read it; the 0.110.0 entry's `Needs:` line |
| Bot record of a bot that is gone (`bot`, `username`, `owner_account` null) | `agentbots`, `announce` | JSON on `presence.bot.<agent>.v1` | `natsbus.decode_bot_record` | 0.108.0, 0.109.0 | read by all |
| The bridge's signal, without and with `bot_prefix` and `pieces` | `inbound`, `signal` | JSON on `presence.bridge.<home>.v1` | `natsbus.decode_bridge_signal_pieces` | 0.108.0, 0.109.0 | read by all |
| A person's post and reaction; a permission prompt's answer from the DM, which is the same body | `inbound.EncodePost`, `inbound.EncodeReaction` (`permission` uses both) | JSON on `<bus>.hu.<home>.<sender>` | `natsbus.decode_person` | 0.108.0, 0.109.0 | read by all |
| The report of a refused post (#1354), from 0.132.0 | `mirror`, `report` | JSON on `<bus>.relay.dm.<agent>.<bridge bot id>`, `v` 2 | `natsbus.decode_refusal` (0.133.0's `decode_relay_or_refusal`) | 0.108.0, 0.109.0, their own `decode_relay` and `_on_relay_dm_deliver` | read by today's host; **dropped by the older ones** as an unknown version, their DM cursor passes it; no `Needs:` line, since only the report goes unshown |
| The goal record | `goal`, `record` | JSON on `<goals>.<home>…` | `natsbus.decode_goal` | 0.108.0, 0.109.0 | read by all |
| A request's answer, with a result and with a coded error | `requests`, `sendAnswer` | JSON on `deliver.<agent>.req.<request id>` | `requests._decode_answer` | 0.108.0, 0.109.0 | read by all |
| The mode, mandate, debug and crown records | `records`, signed | JWS from the bridge's `/register/v1/…` routes | `attest.verify_mode`, `verify_mandate`, `verify_debug`, `verify_crown` | 0.108.0, 0.109.0 | verified by all |
| The release record, with `withdrawn` | `release`, signed | JWS from `/register/v1/release` | `attest.verify_release`, `release.record_state` | 0.108.0, 0.109.0 | verified by all, the withdrawn line shown ([`test_release_record.py`](../../mcp/tests/test_release_record.py)) |
| The agent's home state record (RT-6.50 step 8), from 0.114.0 | the login service: `callout`, `homeStateRecord` (fixture `login_records/home_state.json`, `-update-login-records`) | JSON on `presence.homestate.<agent>.v1` | `natsbus.decode_home_state` | 0.108.0, 0.109.0, 0.111.0, 0.112.0, each host's own `_on_presence_msg` | read by today's host; **dropped by the older ones** as a subject they do not know, nothing else changed ([`test_homestate_older_hosts.py`](../../mcp/tests/test_homestate_older_hosts.py)); no `Needs:` line, since only the reason goes unshown |
| The agent's attestation (RT-6.41 step 3) with `owner_key_list` (#1494), from 0.133.0 | the login service: `callout`, `attest` (fixture `login_records/attestation.json`, `-update-login-records`) | JSON on `presence.attest.<agent>.v1` | `natsbus.decode_attestation` | 0.108.0, 0.109.0, 0.111.0, 0.112.0, 0.130.0, 0.131.0 | read by all, the new key ignored ([`test_attest_older_hosts.py`](../../mcp/tests/test_attest_older_hosts.py)). **A bridge before 0.133.0 drops it** (`presence.DecodeAttestation` refuses an unknown key); the 0.133.0 entry's `Needs:` line. `remarks` (#770, 0.134.0) the same: hosts up to 0.133.0 ignore it, a bridge before 0.134.0 drops the record of an agent on 0.134.0 |
| A person's own setting without a signature (RT-6.64, #1494), from 0.133.0 | the console (`trust/build.ts`, `trustsend.py`); the form is the host's `unsigned.parse` | an envelope with empty `proofs` on `<trust>.<home>.<anchor>` | `follow.offer`, `approvallevel.offer`, `foreignrecord.offer`, `pinning.parse_envelope` | 0.120.0, 0.123.0, 0.125.0, 0.131.0, `dev` before 0.133.0 | **dropped by all** as no envelope they know, the signed records they hold stay in force ([`test_unsigned_older_hosts.py`](../../mcp/tests/test_unsigned_older_hosts.py)); hosts before 0.120.0 read no trust carrier; no `Needs:` line |
| The bridge's signal naming piece 15 (RT-6.67), from 0.133.0 | `inbound`, `signal` (fixture `bridge_records/bridge_signal_prefix_pieces.json`, `-update-bridge-records`) | JSON on `presence.bridge.<home>.v1` | `natsbus.decode_bridge_signal_pieces` | the readers of the other rows | read by all (hosts take any piece up to `MAX_PIECE`, 15 from 0.108.0; 0.105.0 to 0.107.0 already refuse piece 14) |
| The NATS headers `Cb-Edited`, `Cb-Written` and `Cb-Prompt-Written` (RT-6.42 step 1, RT-6.13 step 7, RT-6.67 step 7), from 0.134.0 | `inbound` (`Header`, `DMHeader`; `permission`, `persondm` and `requests` set them) | headers on `<bus>.hu.<home>.<sender>`, `<bus>.hu.dm.<agent>.<anchor>` and `deliver.<agent>.req.<id>`, the bodies unchanged | `natsbus.person_times`, `requests.request` (`headers`) | the readers of the other rows, which read only the body | read by all: today's host reads the headers past the subject check, the older ones the body alone (no new field, which their strict `decode_person` would drop) |
| A person's DM that is no prompt's answer (RT-6.67), from 0.133.0 (#1756) | `inbound.EncodePost` (`persondm`) | JSON on `<bus>.hu.dm.<agent>.<anchor>` | `natsbus.decode_person` | the readers of the other rows | read by all; a host before 0.133.0 drops it as no answer, and the bridge carries none to it (no `person_dm`) |
| The presence with `person_dm` (RT-6.67), from 0.133.0; built, the host's PR (#1756) | the host: `natsbus`, `encode_presence` (read by the bridge and by other hosts) | JSON on the agent's presence subject | `natsbus.decode_presence_card` | the readers of the other rows | read by all (unknown keys pass) |
| The presence with `review` (RT-6.70 step 6, #1643), from 0.134.0 | the reviewer's host: `reviewhost.stated`, `natsbus`, `encode_presence` (read by hosts, bridge and console) | JSON on the agent's presence subject, the key `review`, `{"state": "active"` or `"ending", "until": …}` with `until` only while `ending`, or absent (not `role`, which names coordinator or member in the console's fleet) | `roles.decode_review` (the shared cases in `tests/vectors/roles.json`); on a host `natsbus.decode_presence_card` decodes it at the presence message's server time (`PresenceCard.review`, for the holder's takeover of an `ending`, RT-6.70 step 5); the console does not read it yet | the readers of the other rows | read by all, the keys ignored by older readers (unknown keys pass) |
| The presence with `pattern` (RT-6.62 step 10, #807) and `reviewers` (RT-6.70 step 8, #1643), from 0.134.0 | the host: `natsbus`, `encode_presence` (read by hosts, bridge, login service and console) | JSON on the agent's presence subject, the key `pattern`, `"ad-hoc"` or absent, and the key `reviewers`, `"designated"`, `"none"` or absent | `natsbus.decode_presence_card`; the bridge's and the login service's own decoders take the keys they know | 0.108.0, 0.109.0, 0.111.0, 0.112.0, 0.132.0, 0.133.0, each host's own `_on_presence_msg` | read by all as before, the keys unused ([`test_presence_pattern_older_hosts.py`](../../mcp/tests/test_presence_pattern_older_hosts.py)); no `Needs:` line |
| A home owner's organisation pattern (kind `pattern`, ADR-026 point 3, #807), from 0.134.0 | the console's Manage page (the switch of an own home, `trust/build.ts` `patternEnvelope`); the form is the host's `signedobj.SCHEMAS["pattern"]` with its optional key `reviewers` in `signedobj.OPTIONAL` (vectors in `tests/vectors/signed-approval.json`) | a signed envelope (`proofs`: `assertion`) on `<trust>.<home>.<anchor>` | today's host from 0.134.0: `pattern.offer` judges and keeps it, `pattern.current` checks it against the session's own attestation, `bus_info.pattern` shows it, and while `ad-hoc` counts the host claims no crown and withdraws its claim (ADR-026 point 3, RT-6.62 step 6); `follow.offer`, `approvallevel.offer`, `foreignrecord.offer` and `unsigned.offer` take no `pattern` | 0.131.0, 0.132.0, `dev` before 0.134.0, each host's own `pinning.parse_envelope`, `follow.offer` and `_on_trust_msg`; from 0.132.0 also `approvallevel.offer`, `foreignrecord.offer` | **dropped by all** as an unknown kind, the follow they hold stays in force whether it came before the record or after it, and nothing is suspended ([`test_pattern_older_hosts.py`](../../mcp/tests/test_pattern_older_hosts.py)); such an older host of the owner keeps claiming the crown and may hold it (RT-6.62 step 6's error row), so the switch's release names the host version in its `Needs:` line |
| A home owner's mandate, their own record of whose home's crown gives their agents tasks and priorities (kind `mandate`, ADR-025's amendment of 2026-12-30, #1383), from 0.134.0 | the console's Manage page ("Accept tasks from" under "Edit", `trust/build.ts` `mandateEnvelope`; the save is two steps: the signed record to the home's trust subject first, then the same choice over the login service, which the hosts without the key, older hosts and the mandate holder's side read); the form is the host's `signedobj.SCHEMAS["mandate"]` (vectors in `tests/vectors/signed-approval.json`) | a signed envelope (`proofs`: `assertion`) on `<trust>.<home>.<anchor>`, the record only on its own home's subject | today's host from 0.134.0: `mandate.offer` judges and keeps it, `mandate._person` reads it at every use and `bus_info.mandate` shows it; where this host pins the owner's key, or one of theirs was ever pinned, only this record counts and the bridge's never, not even where none of the person's can be read; `follow.offer`, `approvallevel.offer`, `foreignrecord.offer` and `unsigned.offer` take no `mandate` | 0.133.0, `dev` before 0.134.0, each host's own `pinning.parse_envelope`, `follow.offer`, `approvallevel.offer`, `foreignrecord.offer` and `unsigned.offer` (`_on_trust_msg`) | **dropped by all** as an unknown kind, the bridge's record they hold stays in force and nothing is suspended ([`test_mandate_older_hosts.py`](../../mcp/tests/test_mandate_older_hosts.py)); a host of 0.133.0 keeps the mandate of the bridge's record, so the release names the host version in its `Needs:` line |
| The history answer's result with `copies` and `notes` (RT-6.42 step 11, ADR-046), from 0.134.0 | `history`, `parts` (fixture `bridge_records/history_answer_copies.json`, `-update-bridge-records`) | JSON, the `result` of a request's answer on `deliver.<agent>.req.<request id>` | `NatsPort._history`, `_take_words` | 0.108.0, 0.109.0, 0.111.0, 0.112.0, 0.132.0, 0.133.0, each host's own `NatsPort._history` | read by all: today's host keeps the bridge's words, the older ones pass the two keys by and read the posts as before; the release's `Needs:` line is for a 0.134.0 host at an older bridge (ADR-046 point 8) |

What a 0.108.0 host loses with the refused bot record: it links the bot to no
agent, so that agent's posts carry no `shown_as`, and neither `@<prefix><name>`
nor a DM to that name resolves. It keeps the rest: the owner is still read from
the login service's record, and the agent's posts still count. A post marked
`owner: unknown` is not this: it comes from a dropped NATS link or an owner
record that cannot be read. The upgrade order that avoids it is in the
[0.110.0 entry of the CHANGELOG](../../CHANGELOG.md#01100).

How today's host reads the organisation pattern (ADR-026 point 3): a record counts
only on its signer's own subject `<trust>.<home>.<anchor>`; on any other it is
dropped without a word. Of two records of the same second every host keeps the
same one, whatever came first: `coordinator` before `ad-hoc`, then `partners`
`none` before `allowed`, then no `reviewers` before `designated`, then the lower
digest. The bounded wait runs 30 seconds
from the trust subscribe of a connection, or less once the carrier is read to its
end or refused to that connection; it starts anew after a lost connection, a
refusal, or an opening whose connection never stood, and a planned renewal
keeps it.

**The table is not complete.** No row yet for:

- **The other direction:** records an older host writes that a newer bridge or
  console reads: a presence body, an ask record (`presence.ask.<home>.<agent>`), an ask hint (`presence.askhint.<home>.<agent>`),
  the answers it refused (`presence.askrefused.<home>.<agent>`),
  an ask state (`presence.askstate.<home>.<agent>`, #1295), a crown claim, an agent's post, a request and a goal payload.
- **The login service's other records that hosts read** (the home state record has its row):
  the channel record
  (`presence.directory.<agent>.v1`, `decode_channel_record_full`), the anchor
  record (`presence.anchor.<anchor>.v1`, `decode_anchor`) and the notices
  (`presence.notice.<owner anchor>.<verdict>.v1`, `decode_notice`). The login
  service writes them, not the bridge.
- **A request answer's result per kind** (a file, a goal): the answer's envelope
  has its row, and so has the history read's result; the readers of the other
  kinds' results do not.

Out of scope: the keys of the bridge's own bucket (`BUS_BRIDGE`: the `j.` join
keys, the post map, the watermarks, the `u.` usernames), which only the bridge
reads; and the central services' status records (`presence.service.auth.v1`,
`presence.service.bridge.v1`, [RT-6.66](06-runtime-view.md#666-the-central-services-status-records)),
which no host ever gets: only an operator's console login reads them, so they have
no row here and none in `mcp/tests/older_hosts.py`. Their fixtures are shared vectors
(`tests/vectors/status-records/`), each compared byte for byte by its
Go writer's test.

---

## 8.2 Central rights

Which central role can make an agent of **another owner** take a task or an
approval, or decide which code runs on that owner's host. It is the start of a
threat model and the record for the owner's goal that no service in an
operator's hand may decide whose word another owner's agent takes as a task or
an approval, or which code runs on another owner's host. It says where that
holds today and where it does not; it designs no remedy. The eight central roles below
are checked against the code of 0.134.0. The rule itself, what it forbids and
allows and how a deviation is kept, is
[ADR-020](09-architecture-decisions.md#adr-020-no-central-role-remote-controls-another-owners-agent)
(accepted); this section is its record. What a home's owner and an
administrator may do to a home once Design 4a is built is
[ADR-023](09-architecture-decisions.md#adr-023-a-persons-own-homes-and-what-an-administrator-may-do-to-a-home)
(accepted). How a person becomes trusted on a host by a key pinned there, and
what that closes, is
[ADR-024](09-architecture-decisions.md#adr-024-trusted-people-by-invitation-pinned-at-the-agents-host)
(accepted); how mandates, standing rules and the ask mode are set by a
person's key, and the log and four eyes, is
[ADR-025](09-architecture-decisions.md#adr-025-the-mandate-the-standing-rule-and-the-ask-mode-set-by-a-persons-key-the-log-and-four-eyes)
(accepted).

**What a host that pins keys closes and leaves (RT-6.52, RT-6.55, ADR-024, built for 0.120.0; since 0.130.0 without a command at the host, ADR-038).** On such a host the login service, NATS, Keycloak, the directory and an administrator add nobody to the trusted people: the owner's keys are the ones `CB_OWNER_PIN` names and the login service's key list record lists too, or, without that pin, the record's keys as the host's first-use memory took them in; a key added later counts for approvals only when a key that counted signed it in. The key list record alone pins the host: with one for its owner, an unsigned answer approves nothing there. The pin protects only where the agent cannot write it (RISK-48, RISK-50; under corral its global configuration's fixed environment); before 0.130.0 a pin file only a command at the person's terminal wrote did that job, and it is no longer read. Since 0.123.0 a host pins its owner and nobody else: inviting another person is removed (ADR-024's amendment of 2026-12-15), a pin of an invited person an older release wrote is ignored, and no object makes a second person trusted there. The console's server publishes a person's signed follow records with the person's own credential on the carrier below (since 0.130.0 nothing else; the objects for the person's own key went with the host command); it cannot sign for a person, and on the carrier that credential is narrowed to the person's own subjects (an operator's has other rights, as for answers). A member who is no operator gets a **send-only credential** for it, in the homes where an agent of their own runs, with a bucket per person for these credentials (RT-6.52 step 10a; what it may publish and read is [the rights matrix (section 8.3)](#rights-matrix)). That opens the stream's shared total (RT-6.52 step 10a, ADR-024 point 8) to every member with such a right, not only to operators: together they can push out an owner's follow record that an absent host has not read yet; the stream's size and the 75 % warning are the bound. An unsigned approval over the bus approves nothing on a pinned host: there an ask is answered with the person's passkey on the console's Asks page (RT-6.56) or in the host's terminal. What stays open, named: a taken-over server side, which can take keys out of the record and, at a host's first use without `CB_OWNER_PIN`, decides which keys count (RISK-48); a sandbox that can write its own server code (RISK-37, since corral 0.26.0 cannot mount the host's read-only copy); the words of class `approach` (tasks, answers to questions, the wake), which still go by the account the directory maps; and a host without a pin, which runs as before.

**That a key of the owner was pinned once (RT-6.55 step 7b, #1494, from 0.133.0).** The login store holds one file per owner and installation, `ever_pinned_<hash>_<hash>`, with no secret; its name alone speaks. It notes a key list record, a `"listed"`, and a fixed pin or an old `trust.json` of the host's own login. Deleting it is the person's to do, never the agent's; an agent that does it hides it only until the record, a `"listed"` or the pin is seen again.

**Which unsigned setting for foreign requests a host goes by (RT-6.64 step 6, #1494, from 0.133.0).** The login store holds one file per installation and owner, `unsigned_requests_<hash>`: the digest, `iat` and `until` of the unsigned `foreign-requests` record that counted last while no key of the owner was ever pinned. It holds no secret. After the first passkey it is only read: the record with that digest holds on until a signed one comes, which deletes the file, or until its end. Missing, no unsigned record counts there after the first passkey; locked or unreadable, foreign requests are held as in doubt, at most 15 minutes (a "Nobody" the process found in force before holds on until its end). The file of the signed settings, `foreign_requests_<hash>`, is another one and is never written for an unsigned record.

**What a host remembers of which approvals need a signature (RT-6.52 step 12, #1379, from 0.132.0).** Beside the login's own entries and the memory of the owner's keys (RT-6.55 step 6) the host's login store holds one file per installation and owner, `chat_approvals_<hash>`: the highest running number of a signed setting this host saw, and that record's digest. It holds no secret. It keeps an older, looser setting from coming back when the carrier withholds the newest; missing, unreadable, locked or changed by an agent it leaves every approval with its signature. An ask's approval in the chat goes by the setting ([RT-6.11 step 12](06-runtime-view.md#611-asking-a-human)); a permission prompt never does (RT-6.13 step 10).

**What a host remembers of held foreign requests (RT-6.63, ADR-045 point 3, #1495, from 0.132.0).** Beside them the login store holds one file per installation, `foreign_held_<hash>`, which every session of the owner on the host shares: per post held back from one of its agents the post's id, thread and channel, the requester (an agent's name or a person's anchor) and the anchor the setting judges, the home, the agent, the time, the server's ask and its answer; per person and home a kept "No" with the number of the record in force then (never 0). It holds no secret and no text of a request; the ask of an entry lapses after 24 hours, the entry and a "No" after 30 days. It is bounded: at most 48 KiB (below the 65,536 characters the store reads) and 16 unanswered entries a person; when full, entries with no ask go first, then answered ones, an open ask and a "No" last; fields a later release added are kept, a broken entry alone is skipped, a file that cannot be decoded is set aside as `<name>_broken` and started anew. It only says what was released: while a record is in force the read paths judge a stranger's post anew, so what drops out stays hidden. Missing or unusable, a held post is held for that session only and no ask goes out. It is a file of the host, no NATS resource: [the rights matrix](#83-nats-resources-and-rights) does not change.

**The trust objects' carrier (RT-6.52 step 10a, ADR-024; since 0.130.0 for follow records, RT-6.54, and from 0.132.0 a host also reads the setting which approvals need a signature, RT-6.52 step 12, which the console's Manage page sends, step 1b).** The login service gives a console login the right to publish on its own subject in the homes of its own agents and, from 0.134.0, in the open homes the person owns or belongs to, with no agent of theirs there, 64 homes at most, the homes of their agents never cut ([ADR-024's amendment of 2026-12-31](09-architecture-decisions.md#adr-024-trusted-people-by-invitation-pinned-at-the-agents-host); the subject `<trust>.in.<home>.<anchor>` of a person sent in to another owner's hosts is gone since 0.123.0, with the invitation); who holds which right on the carrier, and on what condition, is [the rights matrix (section 8.3)](#rights-matrix). It is a coarse filter and decides nothing: what a person may do is publish bytes on their own subject that no host's pins verify, bounded by 32 messages per subject, which displaces no other sender's messages on their subject (each sender has a subject of their own, the owner's subject only the owner's login). The stream's total (256 MiB, the oldest of the whole stream discarded when full) is shared, though: the senders together (about a thousand sender-and-home subjects) could fill it and push out another owner's follow record that an absent host has not read yet, which the sizing and a log line at 75 % (an agent's login says it) bound, not a right. The carrier, the login service and an administrator can drop an object (a follow record that never arrives leaves the one held in force until its term), not change or forge one.

A task or an approval is an event the agent's MCP server marks
`from_trusted_human` (with an ask of its own open, within 24 h, an approval) or
`mandated` (RT-6.16, RT-6.26). Code runs on a host when a permission prompt's
verdict lets a tool call through (RT-6.13) or when the host installs and starts
a commit.

**What the hosts believe, and why.** Since 0.106.0 all trust comes
from the login service (plan B piece 4, RT-6.41
step 6): a session's trusted humans are the anchors of its own
attestation by the login service alone (`NatsPort._attested_humans`), and one of
them approves an ask, an answer read back from history and a permission prompt
by being trusted: no approver flag is read (`NatsPort._person_approves`,
`_history_approves`, `permission_approves`); on a host that pins keys a permission prompt takes a yes only with
the owner's signature, checked against those keys (RT-6.13 step 11). Neither the attestation
nor a person's event is signed: the attestation is plain JSON on
`presence.attest.<agent>.v1` (`services/auth/internal/callout/attest.go`,
`natsbus.decode_attestation`), a person's post or reaction plain JSON on
`<bus>.hu.<home>.<anchor>` (`services/bridge/internal/inbound/inbound.go`,
`natsbus.decode_person`), a console answer plain JSON on
`<bus>.ans.<home>.<anchor>` (`natsbus.decode_console_answer`; for a permission prompt
`decode_console_verdict`, since 0.132.0), and from 0.134.0 a
console remark on `<bus>.note.<home>.<anchor>` (#770, ADR-031), which approves
nothing. What vouches for each is who may publish on its subject. An ask's full card on the stream
`ASKCARDS` (`<askcards>.<home>.<agent>.<ask seq>`, since 0.113.0, #667) is
plain JSON too, published by the asking agent alone in its home and read by a
person's console login for the homes it sees; it only shows the wording: what a
console answer approves is the asking server's digest over its own ask, so a
card that someone with a publish right on that subject forged shows text but
approves nothing. Signed with a key a host pins are only
the bridge's records: mode, mandate, debug, crown, the release record and the
bots' attestations (the bridge's own key in `CB_RECORD_SIGNERS`,
`release.record_state`). The owner's release keys sign the release tags, which
only the console checks (`console_server/pin.py`); no host checks them. A
release record installs nothing.

| Role | What it can do | Task or approval for another owner's agent | Code on another owner's host |
|------|----------------|--------------------------------------------|------------------------------|
| Administrator (the Keycloak group `CB_AUTH_DIRECTORY_ADMIN_GROUP` names, so whoever manages that group in Keycloak) | Through the login service's admin API, the routes marked `adminOnly` (the bus client's token and that group, never the console's token; `authd dir` is its command line). In `services/auth/internal/admin/admin.go`: create and change a channel, its owner, bindings and chat ids (`putChannel`); set, move and remove which Keycloak identity a Mattermost username stands for, the account index (`accounts.go`, `putAccount` → `directory.Store.PutAccount`, the identity must exist: a login made it); write the directory's mark once (`POST /v1/directory/init`; the import from Mattermost and the stats import are removed since 0.118.0); list, confirm or drop pending entries. In `admin_homes.go` (ADR-023 point 5, RT-6.50 step 7): halt a home and lift the halt, retire it, list the orphaned homes, offer a home without a living owner to a new one. No route deletes a channel, and none stops or starts an agent. No NATS credential of its own ([the rights matrix (section 8.3)](#rights-matrix)). | **Yes.** After the import the login service resolves each name of a host's trust list through that index (`directory.Store.ResolveTrusted` → `ByAccount`, from `callout.Service.attest`). An administrator who points a trusted name at another identity has that identity attested as the host's trusted human at the agent's next credential, within 15 minutes; that person's posts are `from_trusted_human` and approve, and the console lets that person answer the agent's asks, since its right follows the trust index the attestation feeds (RISK-14). There is no switch that turns this off: since 0.118.0 a channel has no plan B switch, and `putChannel` ignores a `planb` an older caller sends (ADR-032). | **Yes**, by the same rebinding: a permission prompt goes to the attested anchor of the responsible human's name and takes that anchor's verdict (`NatsPort.permission_target`, `permission_approves`), where a bridge carries prompts (`NatsPort.permission_bridge`). |
| Home owner (a channel's `owner` in the directory) | Change the channel's members (`PATCH /v1/directory/channels/{name}/members`, the owner only, `admin/members.go`, RT-6.40 step 5), which grants agents and people the home's read and post rights at their next credential. | No. Membership makes no one trusted: trust is each host's own list as the login service attests it, another owner's agent posting in the home is `foreign` and its TASK a request (`gate.author_class`, RT-6.16) unless that host itself trusts the poster's owner and everyone the poster trusts (then a peer, its TASK binds, `owners.py`): the host's own choice, not a central right; and a person's console answer right follows the trust index, not membership. | No. |
| Crown (the coordinator, 👑 of a home) | Gets a person's post without a mention (`for_crown`) and routes it; gives tasks and priorities while a trusted human's mandate names its role (RT-6.26). | No. Its posts are an agent's: to another owner's agent `foreign`, a request (`server.py`, `foreign`), unless that host itself trusts the crown's owner and everyone the crown trusts (then a peer, its TASK binds, `owners.py`): the host's own choice, not a central right; a mandate counts only when a trusted human of the reading session set it (`mandate.py`, `set_by_id` among the trusted) and marks only a peer's posts (`_nats_peer`); a mandated post approves nothing. A request routed in a thread a trusted human of the receiver started carries `root_from_trusted_human`: that human's word, which the crown passes on. | No. |
| Reviewer (an agent the crown holder lists as a reviewer of its home, at most eight, ADR-026's amendment of 2026-12-30; proposed, #1643) | Reviews what the coordinator gives it, never its own work. | No. It approves, mandates and trusts nothing for anyone; its word is an agent's post. | No. |
| Operator of the login service (its issuer key, its JetStream user, its configuration, the brake file) | Issues every agent's and person's NATS credential with its rights (`callout/perms.go`, [the rights matrix (section 8.3)](#rights-matrix)); writes the attestations, the identity and anchor records with their `approver` flag (`callout/identity.go`) and the channel records; names the administrators' and the approvers' groups (`CB_AUTH_DIRECTORY_ADMIN_GROUP`, `CB_AUTH_APPROVER_GROUP`, `internal/app/callout.go`); holds the emergency brake, a file (`CB_AUTH_BRAKE_FILE`, `callout/brake.go`) that refuses a held identity's next credential and removes its consumers, a person's console consumer included (`consumers.Manager.SweepBrake`); it ends no connection and starts nothing (RISK-28). | **Yes.** The attestation is unsigned and only this service publishes it: whoever runs it names any anchor as a host's trusted human, or issues a person credential under any anchor (RISK-09, RISK-15). | **Yes**, through a trusted human's verdict on a permission prompt it made up. |
| Operator of NATS (the operator and system accounts, the server's configuration with the auth callout) | Can make a user with any right in the tenant account, or hand the auth callout to another service, so publish on every subject the hosts read: attestations, identity and anchor records, people's events, console answers. Cannot sign the bridge's records or the release record. | **Yes**, as the login service and the bridge together. | **Yes** on a host that pins no key, by a forged verdict on a permission prompt; on one that pins, a yes there needs the owner's signature (RT-6.13 step 11). |
| Operator of the bridge (its NATS seed, its Ed25519 signing key, its Mattermost system-admin token) | Publishes people's posts and reactions under an anchor of its choice in every home it serves (a home that is not public is not carried into an open Mattermost channel: ADR-016 decision 4, RT-6.42 step 15, since 0.120.0) (`inbound.go`, `<bus>.hu.<home>.<anchor>`, its right per home); writes the ask's copy people see and carries permission verdicts (RISK-36); signs the mode, mandate (with its setter), debug and crown records (`services/bridge/internal/records`), and the release record too, so it tells every host which version is out or withdrawn (RT-6.30, `services/bridge/internal/release`); the notice installs nothing; administers Mattermost (RISK-31). | **Yes.** Its post under a trusted anchor approves with no approver flag (RISK-21). A mandate record that names a trusted human as its setter makes the crown's posts mandated, for the crown's peers only, on a host that pins no key of the owner's; on a host that pins its owner's keys such a post approves nothing (RT-6.52 step 8) and the mandate counts only the owner's own signed record there, never the bridge's (ADR-025's amendment of 2026-12-30, #1383), while the mode and debug records still count (RISK-21). | **Yes** on a host that pins no key, by a forged verdict on a permission prompt; on one that pins, only a no (RISK-36). Not a release: the release record installs nothing. |
| Operator of the console (its configuration: the release signers file `CB_CONSOLE_RELEASE_SIGNERS_FILE`, the pin, the served settings, `CB_CONSOLE_MARKETPLACE_REPO`; or whoever takes over its process, its DNS name or its TLS certificate) | Serves each person's settings and the version pin it verified against the keys it was given (`console_server/pin.py`), and Claude Code's marketplace from that pin (`marketplace.py`); holds the NATS credential and the Keycloak token of every person logged in (RISK-12) and publishes their answers to asks with it (`answers.py`). | **Yes** for whoever runs or takes over the process (the operator who deploys it included): it answers an open ask, with the card hash the ask record lets it compute, as any person logged in there, for every agent that trusts that person, while it holds that login. Through the served settings: no for a host that keeps its fingerprint, since the values outside it move where a host posts and listens, not whom it believes; a person who accepts a new address or fingerprint from the operator (a first setup, a key rotation) follows the login service and bridge keys it names (RISK-41, `hostsettings._compare`). | **Yes** for Claude Code hosts that install from its marketplace: whoever holds the configuration sets the pin and the keys that check it, the host takes the pin's tag and commit as served (`served._pin`) and no host checks a signature (RISK-33). A permission prompt it can deny; to allow one it needs the person's passkey gesture, which its page could take for another call than the one shown (RISK-12). |
| Operator of Keycloak (whoever manages the realm, its users, groups and signing keys) | Makes, renames and impersonates identities, resets their logins, and fills the administrators', approvers' and operators' groups. Every identity the login service and the console believe is a token of this realm, and the groups are claims in it (`admin/admin.go` `isAdmin`; `CB_AUTH_APPROVER_GROUP`, `CB_AUTH_DIRECTORY_ADMIN_GROUP` in `internal/app/callout.go`). | **Yes.** A login as a trusted person answers asks in the console as them and, where the chat logs people in through this realm, posts there as them; an agent logged in under an owner's identity is a peer of that owner's agents, so its TASK binds (`owners.py`); and it can make itself an administrator. | **Yes**, as an administrator can, and by a permission verdict as that person. |
| Operator of the chat (a Mattermost system administrator) | Acts as any account: resets its password or makes a token for it, so posts, reacts and answers direct messages as that person. | **Yes.** In a home over NATS the bridge carries a post of a person's account under the anchor the login service's record binds that account to (`inbound.go`), and that anchor alone approves (`NatsPort._account_approves`). | **Yes** on a host that pins no key, by answering a permission prompt's direct message as the responsible human's account; on one that pins, only a no (RT-6.13 step 10). |
| Operator of the package registry (the npm scope `@choirbus`, and the registry itself) | Publishes the OpenCode plugin and the pi extension every such host installs; the package's `build-info.json` names the repository (one of `REPOSITORIES`) and the commit `scripts/package-start.py` fetches and starts. | **Yes**, indirectly: the code it ships is what marks events trusted. | **Yes**: no host checks a signature or the registry's provenance (RISK-42). |
| Writers of the source repository (the GitHub account, collaborators and tokens with push or merge rights, its settings, and GitHub itself) | Decide the default branch, the publish workflow (`.github/workflows/publish.yml`, run on a `v*` tag in the `npm-publish` environment), that environment and the release keys in the repository's settings (`RELEASE_SIGNERS`). Agents hold push and merge rights in this repository, a standing permission of the owner's. | **Yes**, indirectly, as the package registry: the code is what marks events trusted. | **Yes**: Claude Code hosts that added the repository as marketplace (`.claude-plugin/marketplace.json`, `"source": "./"`) follow its default branch unchecked (RISK-42), and the publish workflow ships the OpenCode and pi packages. |

**Where the goal holds today:** a home owner and the crown cannot make another
owner's agent take a task or an approval, and the console's served settings
cannot for a host that keeps its fingerprint. **Where it does not:** every
service that decides who a person is (Keycloak, the login service, NATS, the
bridge, the chat and the administrators of the account index) decides it for
every owner's agents, since the attestation and people's events carry no
signature a host checks; a console process answers asks as the people logged in
there; and the console, the package registry and the source repository each
pick code that hosts run.

## 8.3 NATS resources and rights

Every subject, stream, consumer and key-value bucket the bus uses on NATS, and who
may publish, subscribe or read each. This is the one list: runtime scenarios,
[protocol.md](../protocol.md) and the setup guide say why a right is there and
link here for the full set. It is updated in the same change as any subject,
stream, consumer, bucket or credential right (CLAUDE.md, *Docs move with the
code*). Checked against the code of the 0.125.0 release branch: the agent's
credential `callout/perms.go` (`Subjects.permissions`, `denyGoals`, `denyTrust`),
a person's `callout/person.go` (`personPermissions`, `senderPermissions`,
`memberPermissions`, `personConsumers`, `memberConsumers`, `authorizePerson`,
`authorizeSender`, `authorizeMember`; between two renewals `callout/memberrefresh.go` makes a logged-in member's presence consumer anew after an agent's credential, #1329, with the calls of the renewal and no new right), the bridge's
`callout/bridge.go` (`bridgePermissions`), the limits in `callout/limit.go` and
`callout/service.go`, the streams and consumers in `internal/consumers/`
(`streams.go`, `replicas.go`, `manager.go` `desired`, `person.go`, `bridgehome.go`,
`bridgeres.go`, `metrics.go`), the notices bucket in `internal/notices/notices.go`,
and the static users in `services/auth/nats-server.example.conf`.

**Placeholders.**

| Placeholder | Means | Setting (default) |
|-------------|-------|-------------------|
| `<bus>` | the bus's subject prefix | `CB_AUTH_SUBJECT_PREFIX` (`bus`); the bridge's `CB_BRIDGE_BUS_PREFIX`, the console's `CB_CONSOLE_BUS_SUBJECT` name the same |
| `<presence>` | presence and record prefix | `CB_AUTH_PRESENCE_PREFIX` (`presence`); the example configuration writes the login service's rights with the default |
| `<stats>` | STATS lines | `CB_AUTH_STATS_PREFIX` (`stats`) |
| `<goals>` | goal records | `CB_AUTH_GOALS_PREFIX` (`goals`), the bridge's `CB_BRIDGE_GOALS_PREFIX` |
| `<askcards>` | ask cards | `CB_AUTH_ASKCARDS_PREFIX` (`askcards`) |
| `<presence>_keys` | key list records | the presence prefix with `_keys` after it: no setting of its own, and no overlap with `<presence>.>` ([RT-6.55](06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record)) |
| `<trust>` | follow records (trust objects) | `CB_AUTH_TRUST_PREFIX` (`trust`), the console's `CB_CONSOLE_TRUST_SUBJECT` |
| `<prompt>` | permission prompt records | `CB_AUTH_PROMPTS_PREFIX` (`prompt`), the bridge's `CB_BRIDGE_PROMPTS_PREFIX` |
| `<req>` | requests to the bridge | `CB_AUTH_REQ_PREFIX` (`req`), the bridge's `CB_BRIDGE_REQ_PREFIX` |
| `<agent>` | an agent's NATS name, the last token of what it sends | made by the login service |
| `<ch>`, `<home>` | a channel token the credential granted; `<home>` the hello's home, when granted | the channel directory |
| `<anchor>`, `<owner>` | a person's anchor in token form: `.` written as `~`, `-` for an anchor that is no lower-case username (`ownerToken`); `<owner>` the agent's owner's | the directory's name index |
| `<login>` | a console login's whole NATS user public key in lower case (`u` and 55 base32 characters), so no login can grind another's token | the console's key per login |

Fixed names, no setting: `deliver`, `notice.confirm`, `bridge.members.mattermost`,
`bridge.chatid.mattermost`, `_INBOX_bridge`, the stream and bucket names. Every
stream `streams.go` defines is made by the login service alone, with `no_ack`, retention by limits,
the oldest discarded, `deny_delete` and `deny_purge`, every `allow_*` off, on
file except `PROMPTS` (memory); it refuses to run against one that differs
(`streams.go`, ADR-014). `GOALS`, `ASKCARDS`, `TRUST`, `KEYS` and `PROMPTS`, which the logins go on
without, are made again when gone (a NATS restart drops `PROMPTS`, an operator may delete any): the next
consumer that finds its stream missing makes it, then itself (#1180); a missing core stream stays a
login's error. The bridge's two buckets have their own configuration
(`bridge_bucket.json`, `bridge_seen_bucket.json`): roll-up headers allowed, and
`KV_BUS_BRIDGE` discards new messages when full.

### Resource directory

| Resource | Kept in | Purpose | Written by | Read by | Limits | Behaviour |
|----------|---------|---------|------------|---------|--------|-----------|
| `<bus>.ch.<ch>.<agent>` | `BUS` | an agent's post in a channel | the agent | the channel's agents (`<agent>_ch_<ch>`), the bridge for a carried home (`bridge_<home>`) | `BUS`: 14 days, 1 GiB, 64 KiB a message | [RT-6.36](06-runtime-view.md#636-a-home-runs-over-nats) |
| `<bus>.dm.<recipient>.<sender>` | `BUS` | a DM between agents | the sending agent | the recipient (`<agent>_dm`) | as `BUS` | [RT-6.36](06-runtime-view.md#636-a-home-runs-over-nats) |
| `<bus>.hu.<home>.<anchor>` | `BUS` | a person's post or reaction from the chat; a post the catch-up read after it was edited carries the NATS header `Cb-Edited` (its `edit_at`, ms on Mattermost's clock), never a body field: a host reads it past this subject alone and shows the post edited, approving nothing (RT-6.42 steps 1 and 9) | the bridge, per carried home | the channel's agents (`<agent>_hu_<ch>`), the bridge | as `BUS` | [RT-6.42](06-runtime-view.md#642-peoples-posts-onto-nats) |
| `<bus>.hu.dm.<agent>.<anchor>` | `BUS` | a person's DM to one agent: a prompt's answer or a message to it; a post carries the NATS header `Cb-Written` (its `create_at`) and, edited before the bridge read it, `Cb-Edited` (its `edit_at`), ms on Mattermost's clock, never body fields: a host reads them past this subject alone (RT-6.13 step 7, RT-6.67 step 7) | the bridge | that agent (`<agent>_dm`) | as `BUS` | [RT-6.13](06-runtime-view.md#613-permission-prompts-answered-from-mattermost), [RT-6.67](06-runtime-view.md#667-a-persons-dm-to-an-agent) |
| `<bus>.relay.dm.<agent>.<user id>` | `BUS` | the bridge's report that a post of the agent was not written to Mattermost (`v` 2 `mirror_refused`, under the bridge bot's id, RT-6.47 step 13); until 0.133.0 also a Mattermost bot's reply the DM through the bridge carried (`v` 1) | the bridge | that agent (`<agent>_dm`) | as `BUS` | [RT-6.47](06-runtime-view.md#647-the-report-of-a-refused-post) |
| `<bus>.ans.<home>.<anchor>` | `BUS` | a person's answer from the console: to an ask, and since 0.132.0 to a permission prompt (`kind` `verdict`), which only the prompt's own host reads as one and the bridge skips | a person's console login | every agent the channel is granted to, guests included (`<agent>_hu_<ch>`), the bridge for a carried home | as `BUS`; 8 KiB by the person's payload | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) steps 14 and 15 |
| `<bus>.note.<home>.<anchor>` | `BUS` | a person's remark in an ask's thread (ADR-031) | an operator's console login | the channel's agents whose host's hello says `"remarks": true` (`<agent>_hu_<ch>`), the bridge for a carried home (an existing `bridge_<home>` consumer keeps the old filter `<bus>.remark.<home>.*`, which is harmless, since nobody may publish on the old word) | as the answer | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) |
| `<presence>.<owner>.<agent>` | `PRESENCE` | an agent's presence; on a host with pins also the level of signed approvals in its home, until when, the setting's number and the ids of the agent's open asks for which an unsigned approval is enough (RT-6.52 step 13); `foreign_requests.iat`, the number of the owner's `foreign-requests` record in force at the host (#1495, from 0.132.0): the agent's own word, read by no decision; from 0.134.0 also how many posts it made in its home in the last 24 hours and the last hour's curve, numbers only (`posts`, `post_curve`, #1644, RT-6.37 step 6); from 0.134.0 since when a push waits untaken, once three minutes (`untaken`, #201, RT-6.6 step 1); from 0.134.0 the pull request the last announce named, a number and the `owner/repo` of the workspace's GitHub remote (`pr`, `pr_repo`, #201): the agent's own word, read by no decision; from 0.134.0 `pattern`, the literal `"ad-hoc"` while the home's pattern counts at the agent's host, else absent (#807, RT-6.62 step 10): the agent's own word, for the roster, the console and the watch of an `ad-hoc` home; from 0.134.0 `reviewers`, the literal `"designated"` while the pattern record in force at the agent's host designates reviewers, `"none"` while that host is sure there are none, absent in doubt and from an older host (#1643, RT-6.70 step 8, `pattern.reviewers_state`): the agent's own word; from 0.133.0 the message carries the NATS header `Cb-Send`, a random id of that one sending, by which the connection that sent it knows its echo (RT-6.13 step 7): no body key, read by nobody else, never `Nats-Msg-Id` | the agent | every agent, every operator, a member's reader for its sphere's agents, the bridge (`bridge_presence`), the console's metrics | `PRESENCE`: last per subject, 24 h, 16 MiB, 4 KiB a message | [RT-6.37](06-runtime-view.md#637-a-nats-senders-owner-and-presence) |
| `<presence>.machine.<owner>.<agent>` | `PRESENCE` | which machine an agent runs on (`{"v":1,"machine":…}`, #1623): the agent's own word, display only, read by no decision; the name from `CB_AGENT_MACHINE`, else "Kubernetes" and the pod's namespace in Kubernetes, else "Cloud" in a Claude Code cloud session, else the short host name, nothing when it is an IP address or looks like a container id; at most 80 printable characters, none that shows as nothing, at most 3 combining marks on a letter; `"machine":null` states none and removes an earlier name. `machine` is a reserved agent name since 0.134.0: an agent configured with that name is refused at its login and needs another | the agent, beside the presence of each connection, renewed once an hour (the record ages with the stream's day) | operators (every machine record, one whose owner cannot be proven included), a member's reader for their own agents alone (the record's owner token and the attestation both name them); no agent's, the bridge's or the metrics consumer reads one (their presence filters have three tokens) | as `PRESENCE` | [#1623](https://github.com/dembaca/choirbus/issues/1623) |
| `<presence>.crown.<home>.<agent>` | `PRESENCE` | a crown claim, or its withdrawal: the JSON text `"withdrawn"` | the agent, in its home | the channel's agents, operators who see the channel, members' readers whose homes hold it, the bridge (`bridge_crown`) | as `PRESENCE` | [RT-6.38](06-runtime-view.md#638-the-crown-of-a-home-over-nats) |
| `<presence>.wish.<home>.<agent>.<role>.<anchor>` (proposed, #1643) | `PRESENCE` | the home owner's unsigned wish that one of the owner's own agents coordinate or review, with `until` (ADR-026's amendment of 2026-12-30); `<role>` is `crown` or `reviewer`, equal to the body's `role`; grants nothing; a reader drops a wish for another person's agent | the owner's console login (Operator credential or Member reader), own anchor, homes it owns, only its own agents there: two fixed subjects per own agent (`crown`, `reviewer`), at any time in the login | the home's agents, operators who see the home, members' readers whose homes hold it | as `PRESENCE` | [RT-6.70](06-runtime-view.md#670-steering-roles-the-owners-wish-the-reviewer-and-the-crown) |
| `<presence>.role.<home>.<agent>` (proposed, #1643) | `PRESENCE` | the crown holder's list of the home's reviewers (at most eight) and the outcomes of wishes (at most sixteen), a body of at most 3840 bytes below the stream's 4096-byte message limit, measured by the holder before it writes | the agent, in its home | the home's agents, operators who see the home, members' readers whose homes hold it | as `PRESENCE` | [RT-6.70](06-runtime-view.md#670-steering-roles-the-owners-wish-the-reviewer-and-the-crown) |
| `<presence>.member.<ch>.<agent>` | `PRESENCE` | an agent's membership in a channel | the agent | the channel's agents, operators who see it, members' readers whose homes hold it, the bridge (`bridge_members`) | as `PRESENCE` | [RT-6.38](06-runtime-view.md#638-the-crown-of-a-home-over-nats) |
| `<presence>.ask.<home>.<agent>` | `PRESENCE` | an agent's one record of its open asks | the agent, in its home | operators who see the home, members' readers whose homes hold it, the console's metrics | as `PRESENCE` | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) step 5 |
| `<presence>.askhint.<home>.<agent>` | `PRESENCE` | an agent's note of the unsigned 👍/👎 its host dropped on an ask: ask id, emoji, time, no name; a hint for people, read by no decision (RT-6.11 step 11) | the agent, in its home | operators who see the home, a member reader for the homes of its sphere, the bridge (`bridge_askhint`), the console | as `PRESENCE` | [RT-6.11](06-runtime-view.md#611-asking-a-human) step 11 |
| `<presence>.askrefused.<home>.<agent>` | `PRESENCE` | an agent host's note of the signed answers it refused on an ask: ask id, the rule of `approvals.verify`, time, and the person's anchor — the note is theirs, shown to them alone; a note for people, read by no decision (RT-6.56 step 5b, #1881) | the agent, in its home | operators who see the home, the person's consumers: the operator's and a member reader for the homes of its sphere | as `PRESENCE` | [RT-6.56](06-runtime-view.md#656-a-signed-approval-over-the-bus) step 5b |
| `<presence>.askstate.<home>.<agent>` | `PRESENCE` | an agent's state of its open asks: per ask its post id, kind and whether it was answered, its card cut and a plain 👎 refuses it; no title, no card, no answers (#1295) | the agent, in its home | every agent the channel is granted to, guests included (its `<agent>_presence` consumer) | as `PRESENCE` | [RT-6.52](06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects) step 8 |
| `<presence>.attest.<agent>.v1` | `PRESENCE` | the attestation of an agent's owner and trusted people, of its home's owner and whether that home is public, and of whether a key list was ever kept for the agent's owner (`owner_key_list`: `never`, `listed` or absent for unsure; operators, members' readers and the bridge learn from it whether that owner ever had a passkey, agents get the key lists themselves on `KEYS`), and of whether the agent gets people's remarks (`remarks`, from 0.134.0) | the login service | every agent, every operator, a member's reader for its sphere's agents, the bridge (`bridge_attest`), the login service itself (message get) | as `PRESENCE` | [RT-6.41](06-runtime-view.md#641-the-login-service-vouches-for-an-agents-owner-and-trust-list) |
| `<presence>.anchor.<anchor>.v1` | `PRESENCE` | whether an anchor's person approves | the login service | every agent | as `PRESENCE` | [RT-6.42](06-runtime-view.md#642-peoples-posts-onto-nats) step 3 |
| `<presence>_keys.<anchor>.v1` | `KEYS` | a person's passkeys as the login service states them (keys, removed ids, `iat`, `exp`) | the login service | every agent (`<agent>_keys`, the last message per subject, made anew at every login) | 90 days, 1 a subject, 64 MiB, 256 KiB a message (a record is at most about 200 KiB: eight keys with their `key-added` envelopes and 256 removed ids; `PRESENCE` takes 4 KiB) | [RT-6.55](06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record) steps 2 and 3 |
| `<presence>.identity.<anchor>.v1` | `PRESENCE` | an anchor's identity record (`sub`, chat account) | the login service | the bridge (`bridge_identity`) | as `PRESENCE` | [RT-6.42](06-runtime-view.md#642-peoples-posts-onto-nats) step 3 |
| `<presence>.notice.<anchor>.copied.v1`, `….moved.v1` | `PRESENCE` | a notice about the owner's sessions and host keys | the login service | the owner's agents | as `PRESENCE` | [RT-6.34](06-runtime-view.md#634-a-host-logs-in-to-keycloak) |
| `<presence>.directory.<agent>.v1`, `<presence>.homestate.<agent>.v1` | `PRESENCE` | an agent's chat ids of its channels and, for a hello with a `cuts` id (from 0.133.0), for that id, the people channels whose asked start the stream no longer holds (`cut`, [RT-6.65](06-runtime-view.md#665-answers-to-open-asks-are-read-back-after-a-restart)); why a home was not granted | the login service | that agent | as `PRESENCE` | [RT-6.39](06-runtime-view.md#639-the-channel-directory-membership-and-anchors) step 6, [RT-6.50](06-runtime-view.md#650-a-persons-own-homes) step 8 |
| `<presence>.home.<home>.v1` | `PRESENCE` | a home's record for the bridge | the login service | the bridge (`bridge_homes`) | as `PRESENCE` | [RT-6.50](06-runtime-view.md#650-a-persons-own-homes) |
| `<presence>.person.<login>.v1` | `PRESENCE` | a console login's own record (name, anchor, answer end, answer grace) | the login service | that login alone | as `PRESENCE` | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) step 2 |
| `<presence>.bridge.<home>.v1` | `PRESENCE` | whether the bridge carries a home's people | the bridge, per carried home | the home's agents | as `PRESENCE` | [RT-6.42](06-runtime-view.md#642-peoples-posts-onto-nats) |
| `<presence>.bot.<agent>.v1` | `PRESENCE` | the bot the bridge made for an agent | the bridge | every agent | as `PRESENCE` | [RT-6.44](06-runtime-view.md#644-an-agents-own-bot-in-mattermost) step 3 |
| `<presence>.service.auth.v1` | `PRESENCE` | the login service's status record: state, since when, one reason word, the logins and refusals of the last hour; no name of a home, agent, person or host | the login service, every 60 s and at a change of state | operators (their `…_presence` consumer, filter `<presence>.service.*.v1`); for the console's Stats page | as `PRESENCE`; under 512 bytes | [RT-6.66](06-runtime-view.md#666-the-central-services-status-records) |
| `<presence>.service.bridge.v1` | `PRESENCE` | the bridge's status record: state, since when, one reason word, the age of the oldest undelivered post and the stuck homes; no name | the bridge, every 60 s and at a change of state | as the row above | as the row above | [RT-6.66](06-runtime-view.md#666-the-central-services-status-records) |
| `<stats>.<agent>` | `STATS` | the parts of an agent's STATS line | the agent | operators (`…_stats`, 365 days back), the console's metrics (7 days back) | 365 days, 500 a subject, 1 GiB, 8 KiB a message | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) step 7, [RT-6.45](06-runtime-view.md#645-the-stats-history-a-year-of-stats-and-the-import-from-the-stats-channel) |
| `<stats>.import.<bot>` | `STATS` | lines imported from the stats channel until 0.118.0 (none since; the console leaves them out of its reports) | nobody: the login service's right for it left with 0.124.0 | as `<stats>.<agent>` | as `STATS` | [RT-6.45](06-runtime-view.md#645-the-stats-history-a-year-of-stats-and-the-import-from-the-stats-channel) |
| `<goals>.<home>.v1` | `GOALS` | a home's goal record | the bridge, per carried home | the home's agents (`<agent>_goals`, made anew at every login), operators for their member and public channels, members' readers for the homes they own or belong to | 90 days, 1000 a subject, 1 GiB, 32 KiB a message | [RT-6.46](06-runtime-view.md#646-the-goal-record-a-homes-goals-on-the-bus) |
| `<askcards>.<home>.<agent>.<ask seq>` | `ASKCARDS` | an open ask's full card, sent again while the ask is open (#1767) | the agent, in its home | operators who see the home, members' readers whose homes hold it (`…_askcards`) | 1 a subject, 24 h, 64 MiB, 20 KiB a message | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) |
| `<trust>.<home>.<anchor>` | `TRUST` | a person's signed follow record (since 0.130.0; before, also the objects for their own key); a host from 0.132.0 also reads their signed setting which approvals need a signature (`chat-approvals`), by which an unsigned approval may count ([RT-6.11 step 12](06-runtime-view.md#611-asking-a-human)); the console's Manage page sends it, RT-6.52 step 1b; from 0.132.0 also their signed setting who may ask their agents for an answer (`foreign-requests`, [ADR-045](09-architecture-decisions.md#adr-045-foreign-requests-per-person-who-may-ask-a-persons-agents-for-an-answer)), which the console's Manage page signs (RT-6.52 step 1e) and a host reads, checks and shows ([RT-6.52 step 1d](06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)) and acts on ([RT-6.63](06-runtime-view.md#663-a-foreign-request-judged-by-the-persons-setting)); from 0.133.0 a host also takes the person's own two settings unsigned, with empty `proofs`, while they never had a passkey, which the console's Manage page sends and its server checks first ([RT-6.64](06-runtime-view.md#664-a-persons-own-settings-without-a-passkey)); from 0.134.0 also a home owner's signed organisation pattern for that home (`pattern`, [ADR-026](09-architecture-decisions.md#adr-026-organisation-patterns-per-home-and-what-a-pattern-may-not-change) point 3), only ever signed, which a host from 0.134.0 reads, judges as a follow against its owner's pins, lets count only where the session's own attestation names the signer as the home's owner (`home_owner`) and shows in `bus_info.pattern`, with no effect on the crown, waking or asks yet (ADR-026 point 3); from 0.134.0 also a home owner's signed mandate for that home (`mandate`, [ADR-025](09-architecture-decisions.md#adr-025-the-mandate-the-standing-rule-and-the-ask-mode-set-by-a-persons-key-the-log-and-four-eyes)'s amendment of 2026-12-30, #1383), only ever signed, one per home and person, the newest by `iat` and an end remembered, which a host from 0.134.0 keeps only on its home's own subject and, where it pins the owner's key or one of theirs was ever pinned, counts alone, the bridge's record never ([RT-6.26](06-runtime-view.md#626-mandate-for-a-role)); no new NATS right | a console login of the home's agents' owner | the home's agents (`<agent>_trust`, from the start, made anew at every login); from 0.134.0 also the person's own console logins (`…_trust`, filter `<trust>.*.<own anchor>`, their own records of every home and no one else's, #1595) | 90 days, 32 a subject, 256 MiB, 8 KiB a message | [RT-6.52](06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects) step 10a |
| `<prompt>.<owner>.<agent>` | `PROMPTS` | an agent's pending permission prompts, and those closed in the last 30 min | the bridge | the owner's console logins (`…_prompts`) | memory, 1 a subject, 35 min, 4 MiB, 4 KiB a message | [RT-6.13](06-runtime-view.md#613-permission-prompts-answered-from-mattermost) step 9 |
| `<prompt>.<owner>.<agent>~<request id>~<part>` | `PROMPTS` | since 0.132.0: an open permission prompt's call and description, in 1 or 2 parts, overwritten when it closes | the bridge | the owner's console logins (`…_prompts`) | as the row above, one stream | [RT-6.13](06-runtime-view.md#613-permission-prompts-answered-from-mattermost) step 10 |
| `<prompt>.<owner>.<agent>~<request id>~doubt` | `PROMPTS` | that an open prompt may already be answered at the terminal, a hint for the console's card (#1696); written when the host says so ([RT-6.13](06-runtime-view.md#613-permission-prompts-answered-from-mattermost) step 5) | the bridge | the owner's console logins (`…_prompts`) | as the rows above, one stream | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) step 15 |
| `<req>.<kind>.<agent>` | none | an agent's request (history, file, header; `persondm`: the reply to a person's DM) | the agent | the bridge | not kept | [RT-6.23](06-runtime-view.md#623-files-attached-to-a-post), ADR-014 phase 5, [RT-6.67](06-runtime-view.md#667-a-persons-dm-to-an-agent) |
| `deliver.<agent>.req.<id>` | none | the bridge's answer to a request; the one to a permission prompt's request carries the NATS header `Cb-Prompt-Written`, the prompt post's `create_at` on Mattermost's clock, when the bridge read it (RT-6.13 step 7) | the bridge | that agent | not kept | [RT-6.23](06-runtime-view.md#623-files-attached-to-a-post) |
| `deliver.person.<login>.req.<id>` | none | the bridge's answer to the console's chat link request, the one subject that login's credential subscribes beside its consumers' (#796) | the bridge | that login | not kept | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) step 18 |
| `notice.confirm.<anchor>.<login>` | none | the owner's "Seen" on a theft notice | an operator's or a member reader's console login, for its own anchor and login | the login service | 128 bytes, checked by the service | [RT-6.34](06-runtime-view.md#634-a-host-logs-in-to-keycloak) |
| `bridge.members.mattermost.*`, `bridge.chatid.mattermost.*` | none | the bridge asks the login service a home's members and chat id (a second request of that subject carries the report of who the bridge added to the channel and who it could not, up to 200 people, 32 KiB at most); the answer goes to `_INBOX_bridge.…`; from 0.132.0 its members hold the people of the home's Keycloak groups after the direct members, and `groups_unread` says they could not be read; `too_large` names a group past its bound of 1000, which drops out alone, with `groups_unread` beside it and `groups_unread_other` when another group was unread too ([RT-6.61](06-runtime-view.md#661-a-homes-keycloak-groups)) | the bridge | the login service | not kept | [RT-6.50](06-runtime-view.md#650-a-persons-own-homes) |
| `deliver.<agent>.…` | consumers | an agent's reading: `ch.<ch>`, `hu.<ch>`, `dm`, `presence`, `goals`, `trust`, `keys` | the login service's push consumers `<agent>_ch_<ch>`, `<agent>_hu_<ch>`, `<agent>_dm`, `<agent>_presence`, `<agent>_goals`, `<agent>_trust`, `<agent>_keys`; ack none; a channel's starts right after the last post the agent has seen, also while none is stored yet (#1351); a channel's, its people's (`@hu.<ch>`, within one process, and at a new process's first logins from the start of its backlog, RT-6.65) and the DMs' start from the hello's `since` (a people start the stream no longer holds is moved up and named in the channel record's `cut`, RT-6.65), and are made by sequence at the stream's next message, so a later login of the session whose hello carries the marker `@unhandled` makes those it names no position for and that delivered anything anew at that start, and a new session's login (`@presence`) makes such a one anew after what it delivered (#1446); made anew at a login after a lost connection (the hello's `lost`), each is created with `pause_until` 10 s ahead (#1363), a channel's people's and the DMs' 15 s, which gives a session's own attestation a lead over the people's posts, and so at a new session's login (`@presence`) each made anew whose old one is still push bound, a dead process's connection (#1401), from 0.134.0 at any other login too for the channel's, its people's and the DMs' alone; the login service lifts each pause explicitly at its end, RT-6.35 step 3a; `<agent>_goals`, `<agent>_trust` and `<agent>_keys` are made anew at every login, paused so after a lost connection (#1350, #1361); `<agent>_presence` is made anew paused at a login after a lost connection too, kept at a renewal (#1401) | that agent | removed at sign-off, with a dropped channel and by the brake | [RT-6.35](06-runtime-view.md#635-the-login-service-manages-an-agents-consumers) |
| `deliver.person.<login>.…` | consumers | a console login's reading: `presence` (an operator's also carries the central services' status records, RT-6.66), `stats` (an operator's only), `notices`, `goals`, `askcards`, `prompts`, from 0.134.0 `trust` (the person's own signed settings), and `thread` — one consumer per read of a home's posts (#796, RT-6.43 step 18), on `BUS`, for a member of the home, deleted 10 s later and swept once it outlives that (15 s), never standing | the login service's consumers `<person>_<login>_<what>`, at most one of each a login; ack none, in memory; `trust` alone has an idle heartbeat, 5 s, whose `Nats-Last-Consumer` says how many records came (0: none), starts at the stream's first message and is kept at a renewal, so its records do not come again to a new connection of the same login | that login | gone 15 min after nobody listens (`thread` after 30 s), or by the brake; when a home is closed, `goals` and `askcards` lose its filter alone and stay for the other homes, or are deleted where that fails, under the person's lock or after a second read without it (#1813) ([RT-6.50](06-runtime-view.md#650-a-persons-own-homes) step 8), and `trust` stays as it is, since it names no home and brings only the person's own records; at most `CB_AUTH_PERSON_MAX_LOGINS` (8) logins a person | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) step 3 |
| `deliver.bridge.…` | consumers | the bridge's reading: `<home>` (`bridge_<home>`, explicit ack), `presence` (`bridge_presence`), and the consumers it makes itself on `PRESENCE` (`bridge_crown`, `bridge_identity`, `bridge_members`, `bridge_attest`, `bridge_homes`, `bridge_askhint`) | the login service, the bridge for its six | the bridge | | [RT-6.39](06-runtime-view.md#639-the-channel-directory-membership-and-anchors) step 7 |
| `deliver.metrics.presence`, `deliver.metrics.stats` | consumers | the console's metrics page | the login service (`console-metrics_presence`, `console-metrics_stats`) | the console's metrics user | gone 5 min after nobody listens | [RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) step 10 |
| `KV_BUS_DIRECTORY` | bucket | the channel directory, name index (an account's entry `account.<product>.<name>` is written before the identity record that lists the name; between the two it counts as held only for the `sub` it names, whose own sign-in finishes it, and for no one else, [RT-6.43 step 1](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)), trust index (an agent's record is kept until 24 h after its credential's `exp`, `directory.AnswerGrace`, and counts past the `exp` only for the answer right (and so an operator's remark right) and a member's sphere, never for reading channels or sending trust objects, #1547); the bridge's report on who is in a home's Mattermost channel, key `chatpeople.<home>` (#1192); since 0.132.0 ([ADR-043](09-architecture-decisions.md#adr-043-keycloak-groups-as-members-of-a-home), [RT-6.61](06-runtime-view.md#661-a-homes-keycloak-groups)) key `homegroups.<home>`, the Keycloak groups a home names, each with the owner it was set under, whose members the login service reads through its realm client (`CB_AUTH_REALM_CLIENT_ID`, the `realm-management` role `view-users`, the right the orphan check already uses), no NATS right of its own: the login service's `$KV.BUS_DIRECTORY.>` covers it, and an older login service never reads or writes the key | the login service | the login service | | [RT-6.39](06-runtime-view.md#639-the-channel-directory-membership-and-anchors) |
| `KV_BUS_NOTICES` | bucket | theft notices and their "Seen" | the login service | the owner's console logins (`…_notices`, keys of their own anchor) | 1 a key | [RT-6.34](06-runtime-view.md#634-a-host-logs-in-to-keycloak) |
| `KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN` | buckets | the bridge's state (with `pdm.w.<agent>`, a bot's DM watermark and the marks of its resting DMs, `pdm.s`, the DM reader's first start, `pdm.n.<agent>.<account>`, the last notice to a person, `pdm.l.<agent>.<anchor hash>`, the person's last DM carried to the agent, which a reply needs within 24 h, `pdm.c.<post>`, a carried DM with files, 14 days, and `pdm.ci`, their index for the sweep) and the people's events it carried (with `pdm.<post>`, a DM judged: `c <agent> <channel>` carried, `n` only answered, also by a prompt's poll for an answer it carried, and `e.<post>.<edit_at>`, the line on a yes from that edit of a post sent, RT-6.13 step 7) | the bridge (the login service makes them when missing) | the bridge | | [RT-6.42](06-runtime-view.md#642-peoples-posts-onto-nats), [RT-6.67](06-runtime-view.md#667-a-persons-dm-to-an-agent) |
| `$SYS.REQ.USER.AUTH` | none | the auth callout's requests | the NATS server | the login service's callout user (account `AUTH`), which answers each once | | [RT-6.34](06-runtime-view.md#634-a-host-logs-in-to-keycloak) |

**Built in 0.134.0 (#807):** a home's pattern record, kind `pattern`, signed by the home's owner, on the follow
record's subject `<trust>.<home>.<anchor>` in `TRUST`, and a withdrawn crown claim, the JSON text `"withdrawn"`, on
`<presence>.crown.<home>.<agent>` (read from 0.133.0, #1573; sent from 0.134.0 by an agent that holds the crown of an
`ad-hoc` home). Neither needs a new subject,
stream, right or limit: [the pattern record
(ADR-026)](09-architecture-decisions.md#adr-026-organisation-patterns-per-home-and-what-a-pattern-may-not-change),
[RT-6.62](06-runtime-view.md#662-a-home-without-a-coordinator-the-pattern-record).

**From 0.134.0 (#1643):** the owner's wish `<presence>.wish.<home>.<agent>.<role>.<anchor>` and the crown
holder's role record `<presence>.role.<home>.<agent>` in `PRESENCE`, with the rights in the rows above: the steering
roles of [ADR-026's amendment of 2026-12-30](09-architecture-decisions.md#adr-026-organisation-patterns-per-home-and-what-a-pattern-may-not-change),
[RT-6.70](06-runtime-view.md#670-steering-roles-the-owners-wish-the-reviewer-and-the-crown). A person has exactly two wish subjects per own agent
(its running agents by the trust index, in the open homes the person owns: none in a halted or retired home), for at most 256 agents
(`directory.WishTargetsMax`): those with the newest credentials by the trust index's issue time, the rest get no wish right and the login
service logs the number cut, so no login fails for the number of agents (512 subjects with every name at its longest are about 310 KB
of the callout's answer under the server's 1 MiB `max_payload`),
so wishes cannot push attestations, crown claims and anchor records out of `PRESENCE` (16 MiB, old messages discarded); no deny on
`<presence>.wish.>`, since an owner named "wish" keeps its presence. The agents' presence consumer gets the filters
`<presence>.wish.<home>.>` and `<presence>.role.<home>.*`, the console's `personFilters` and `memberFilters` both: two filters more per
home, no new subscription; a running host gets them with its next credential, in place.

### Rights matrix

Rows as in the directory. **pub**: may publish; **sub**: may subscribe; **reads**:
gets it through a consumer the login service made, on its own deliver subject;
**—**: no right. No credential the login service issues holds a JetStream API,
`$KV`, `$SYS` or `_INBOX` right except where a cell names one: NATS checks the
subject of a publish, never its reply subject (`perms.go`). A deny wins over every
allow.

Columns: **Send-only** is a member who is no operator (tag `person-send`, RT-6.52
step 10a); **Operator** a console login in the operators' group (matched as the member group, with or
without the leading `/`, RT-6.43 step 2, RISK-49; tag `person`,
the console's reader; every console column is issued only to a token in the member group, which since 0.130.0 is the whole rule: no realm role is asked, #1191); **Member reader** a console login of a member who is no
operator that names the kind `person-read` (tag `person-member`, ADR-035): its
sphere is the open homes the person owns or is a member of (at most 64); its
agents are the person's own and those whose attested home is one of those homes
(at most 256), by the trust index at each issue, then, in the room left of the 256 and never in
place of a running one, the agents whose last credential ended less than 24 h ago, for their last
presence and attestation (#1547); **Administrator** has no NATS credential of its own: it acts
through the login service's admin API (the `adminOnly` routes) and `authd dir`, its
console login holds the send-only or the operator credential like anyone's (its acts
in the console are planned, ADR-023 point 8, with four eyes, ADR-025 point 7);
**Agent** an MCP server's credential; **Bridge** tag `service:bridge`; **Login
service** its JetStream user (its callout user only answers `$SYS.REQ.USER.AUTH`);
**Metrics** the console's static metrics user. A *member* of a home, wherever a cell or a
column says so, is a direct member or, from 0.132.0, a person whose presented token carries
the full path of one of the home's Keycloak groups, while that group counts
([RT-6.61](06-runtime-view.md#661-a-homes-keycloak-groups)): it widens an agent's granted
channels, an operator's visible channels and a member reader's sphere alike, never trust. The
group alone never gives the answer right either, but for a **member reader** membership is what a
person an agent of the home trusts (or whose agent it is) needs to answer there, so a group can
open it for them (`inSphere`); an operator's answer right is not cut to a sphere: it comes from the
trust index alone ([RT-6.43 step 2](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator),
ADR-031), with no membership and so no group.

| Resource | Send-only | Operator | Member reader | Administrator | Agent | Bridge | Login service | Metrics |
|----------|-----------|----------|---------------|---------------|-------|--------|---------------|---------|
| `<bus>.ch.<ch>.<agent>` | — | reads, homes the person is a member of, per read (the login service's one consumer per read, #796) | reads, homes the person is a member of, per read (the login service's one consumer per read, #796) | — | pub own name, each granted channel; reads each granted channel | reads, carried homes | — | — |
| `<bus>.dm.<recipient>.<sender>` | — | — | — | — | pub `<bus>.dm.*.<agent>`; reads its own | — | — | — |
| `<bus>.hu.<home>.<anchor>` | — | reads, homes the person is a member of, per read (the login service's one consumer per read, #796) | reads, homes the person is a member of, per read (the login service's one consumer per read, #796) | — | reads, each granted channel | pub `<bus>.hu.<home>.*`, carried homes; reads, carried homes | — | — |
| `<bus>.hu.dm.<agent>.<anchor>` | — | — | — | — | reads its own | pub `<bus>.hu.dm.*.*` | — | — |
| `<bus>.relay.dm.<agent>.<user id>` | — | — | — | — | **denied** pub; reads its own | pub `<bus>.relay.dm.*.*` | — | — |
| `<bus>.ans.<home>.<anchor>` | — | pub own anchor, homes with the answer right (its agents' and those that trust it directly, by the agent's trust record until 24 h after its last credential's `exp`, so an agent that went offline can still be answered, #1547); no fresh login since 0.127.0 (#1167), it ends with the credential. **The limit (#1547, RISK-56):** whoever could answer keeps this publish right, and an operator the remark right below, in the home until 24 h after the agent's last credential, also after Keycloak's "Remove access" or after the host withdrew its trust; a halted or retired home ends it at the next credential, and leaving the bus's member group refuses that credential | pub own anchor, the operator's answer homes cut to its sphere's homes (since 0.131.0, #1341, ADR-035 point 4), the 24 h of #1547 included; a halted home and leaving the home end it at the next credential; it ends with the credential | — | **denied** pub; reads, each granted channel | **denied** pub; reads, carried homes | — | — |
| `<bus>.note.<home>.<anchor>` | — | as the answer (ADR-031 point 1; only from a login under 10 min before 0.127.0), the 24 h past the agent's last credential and their limit included (#1547, RISK-56) | — (no remark field for members in the console yet, #1341) | — | **denied** pub; reads, as the answer, only when its hello says `"remarks": true` | **denied** pub; reads, carried homes | — | — |
| `<presence>.<owner>.<agent>` | — | reads all | reads its sphere's agents: its own and those of its homes, each by its exact subject, at most 256 | — | pub own owner and name; reads all | reads all | — | reads all |
| `<presence>.machine.<owner>.<agent>` | — | reads all | reads the machines of their own agents alone, each by its exact subject | — | pub own owner and name (the value decides nothing, #1623) | — | — | — |
| `<presence>.crown.<home>.<agent>` | — | reads, channels it sees | reads, its homes | — | pub own name, its home only; reads, granted channels | reads all | — | — |
| `<presence>.wish.<home>.<agent>.<role>.<anchor>` (proposed, #1643) | — | pub `….<agent>.crown.<own anchor>` and `….<agent>.reviewer.<own anchor>` for each own agent in each home it owns, no `*`, not bound to the 10-min login window (`personPermissions`); reads, homes it sees | the same pub (`memberPermissions`); reads, its homes | — | **denied** pub; reads its home | — | — | — |
| `<presence>.role.<home>.<agent>` (proposed, #1643) | — | reads, homes it sees | reads, its homes | — | pub own name, its home only; reads its home | — | — | — |
| `<presence>.member.<ch>.<agent>` | — | reads, channels it sees | reads, its homes | — | pub own name, each granted channel; reads, granted channels | reads all | — | — |
| `<presence>.ask.<home>.<agent>` | — | reads, channels it sees | reads, its homes | — | pub own name, its home only | — | — | reads all |
| `<presence>.askhint.<home>.<agent>` | — | reads, channels it sees | reads, its homes | — | pub own name, its home only | reads all (`bridge_askhint`) | — | — |
| `<presence>.askrefused.<home>.<agent>` | — | reads, channels it sees | reads, its homes | — | pub own name, its home only | — | — | — |
| `<presence>.askstate.<home>.<agent>` | — | — | — | — | pub own name, its home only; reads, granted channels | — | — | — |
| `<presence>.attest.<agent>.v1` | — | reads all | reads, its sphere's agents | — | reads all | reads all | pub; reads (message get) | — |
| `<presence>.anchor.<anchor>.v1` | — | — | — | — | reads all | — | pub | — |
| `<presence>_keys.<anchor>.v1` | — | — | — | — | reads all (its `<agent>_keys` consumer) | — | pub | — |
| `<presence>.identity.<anchor>.v1` | — | — | — | — | — | reads all | pub | — |
| `<presence>.notice.<anchor>.*.v1` | — | — | — | — | reads its owner's | — | pub | — |
| `<presence>.directory.<agent>.v1`, `….homestate.…` | — | — | — | — | reads its own | — | pub | — |
| `<presence>.home.<home>.v1` | — | — | — | — | — | reads all | pub | — |
| `<presence>.person.<login>.v1` | — | reads its own login's | reads its own login's | — | — | — | pub | — |
| `<presence>.bridge.<home>.v1` | — | — | — | — | reads, granted channels | pub, carried homes | — | — |
| `<presence>.bot.<agent>.v1` | — | — | — | — | reads all | pub `<presence>.bot.*.v1` | — | — |
| `<presence>.service.auth.v1` | — | reads | — | — | — | — | pub | — |
| `<presence>.service.bridge.v1` | — | reads | — | — | — | pub | — | — |
| `<stats>.<agent>` | — | reads all | — | — | pub own name | — | — | reads all |
| `<goals>.<home>.v1` | — | reads, member and public channels | reads, the homes it owns or is a member of | — | reads its home, only when this login made or checked the consumer | pub, carried homes | — | — |
| `<askcards>.<home>.<agent>.<ask seq>` | — | reads, channels it sees | reads, its homes | — | pub own name, its home only | — | — | — |
| `<trust>.<home>.<anchor>` | pub own anchor, homes of its own agents and from 0.134.0 the open homes the person owns or belongs to, a group's by the token's claim (not halted or retired; 64 at most, the agents' homes first and never cut), login under 10 min, stream there | pub as send-only; from 0.134.0 reads, its own anchor's in every home, only when this login made or checked the consumer | from 0.134.0 reads, its own anchor's in every home, only when this login made or checked the consumer | — | reads its home, only when this login made or checked the consumer | — | — | — |
| `<prompt>.<owner>.<agent>`, `<prompt>.<owner>.<agent>~<request id>~<part>`, `…~<request id>~doubt` | — | reads, its own anchor's | reads, its own anchor's | — | — | pub `<prompt>.*.*` | — | — |
| `<req>.<kind>.<agent>` | — | — | — | — | pub own name | sub `<req>.>` | — | — |
| `deliver.<agent>.req.<id>` | — | — | — | — | sub (its deliver subjects) | pub `deliver.*.req.*` | — | — |
| `<req>.chatlinks.<anchor>.<login>` | — | pub its own, the console's chat link request (#796) | pub its own, the console's chat link request (#796) | — | — | sub (the scaffold's `<req>.>`) | — | — |
| `deliver.person.<login>.req.<id>` | — | sub (its deliver subjects) | sub (its deliver subjects) | — | — | pub `deliver.person.*.req.*` (#796) | — | — |
| `notice.confirm.<anchor>.<login>` | — | pub its own | pub its own | — | — | — | sub | — |
| `bridge.members.…`, `bridge.chatid.…` | — | — | — | — | — | pub; sub `_INBOX_bridge.>` | sub; pub `_INBOX_bridge.>` | — |
| deliver subjects | **no subscription at all** (`>` denied) | sub `deliver.person.<login>.>`; `prompts`, `goals`, `askcards`, `trust` denied unless this login made the consumer | sub `deliver.person.<login>.>`; `stats` denied; `prompts`, `goals`, `askcards`, `trust` denied unless this login made the consumer | — | sub `deliver.<agent>.>` (its `keys` consumer's included); `goals`, `trust` denied unless this login made or checked the consumer | sub `deliver.bridge.>` | — | sub `deliver.metrics.presence`, `deliver.metrics.stats` |
| JetStream API and buckets | — | — | — | — | — | `$JS.API.INFO`; create its six consumers on `PRESENCE`, info and acks of `bridge_<home>`, acks of `bridge_presence`; `$KV.BUS_BRIDGE.>`, `$KV.BUS_BRIDGE_SEEN.>` with info and get | streams and consumers (create, info, update `STATS`; since 0.135.0 also update of each of its other streams and buckets, `BUS`, `PRESENCE`, `GOALS`, `ASKCARDS`, `TRUST`, `KEYS`, `PROMPTS`, `KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN`, `KV_BUS_DIRECTORY` and `KV_BUS_NOTICES`, **granted only while `CB_AUTH_JS_REPLICAS` changes a stream's replica count**, since `$JS.API.STREAM.UPDATE.<name>` can change a stream's whole configuration: the example configurations carry them commented out; without the right the service logs a warning that names the stream and the right and starts, RT-6.45; on the consumers of each stream every request, `$JS.API.CONSUMER.*.<stream>`, the list and the pause request that lifts a pause among them, RT-6.35 step 3a); message get on `PRESENCE` and on `KEYS` (`alias.go`, `attest.go`; the key list records, RT-6.55); create and info of the stream `KEYS` and its consumers (each agent's `<agent>_keys`), five rights in all with the message get; `$KV.BUS_DIRECTORY.>`, `$KV.BUS_NOTICES.>` with direct get; flow-control replies `$JS.FC…` on `PRESENCE` and both buckets; sub `_INBOX.>` | — |
| **Limits** | payload 8 KiB; one subscription slot, all denied; the sooner of 60 s and the login window's end; 12 credentials a minute a person, a burst of 6 | payload 8 KiB; 10 subscriptions (it needs nine); 15 min, or the login window's end (`auth_time` + 600 s) when it carries the trust right (any answer or remark right too before 0.127.0, #1167); standard connections | payload 8 KiB; 10 subscriptions (it needs eight); 15 min; standard connections; 12 credentials a minute a person, a burst of 6, a bucket of its own beside the send-only one | — | payload 1 MiB; 64 subscriptions; 15 min; standard and WebSocket connections | no payload or subscription limit of its own; 1 h; standard connections | static user | static user, publishes nothing |

**The answer right only allows sending (#1547).** Whether a yes counts is decided by the host, which judges the answer when it reads it, by its own attestation and, where it pins keys, by the signature; so an operator's answer right hangs on the agent's trust in that person, not on their membership of the home.

**The cluster routes (#1253, chart preview).** With `nats.replicas` above 1 the chart's NATS listens on 6222 for the other nodes: no subject, stream, bucket or credential of this table, no right of any account. The route is its own, a TLS client certificate checked against the cluster's CA (`nats.cluster.tls.secretName`, `verify: true`), reachable only by the NATS pods (network policy, headless Service); with `networkPolicy.enabled=false` only that mutual TLS protects the port; every node reads the same accounts and auth callout configuration, so the rights above hold on every node.

**Consumers and the replica count (#1253, 0.135.0).** The login service asks for **no** `num_replicas` on any consumer, memory or file: its consumers are all durable, and nats-server places a durable consumer made without a count on its stream's nodes ([RT-6.45 step 12](06-runtime-view.md#645-the-stats-history-a-year-of-stats-and-the-import-from-the-stats-channel), `TestAPlainDurableConsumerFollowsItsStreamAndSurvivesItsLeader`); the count therefore adds no right to the consumer rights the service has (`$JS.API.CONSUMER.*.<S>` and `.>`). A consumer made while its stream had one copy takes the new nodes a little later when the stream is raised, so wait until its replicas are current before taking a node down (`TestAPlainDurableConsumerFollowsAStreamsCountChange`). A creation or info the cluster answers 10008 is tried again for 2 minutes with the rights unchanged (RT-6.45 step 12).

**Temporary backup and restore users (the move from one NATS node to three, #1253).** Not part of any release's configuration: an operator adds each by hand to the `<release>-nats` ConfigMap (a user block in the `BUS` account and its key in `auth_users`; [the guide's steps 4 and 6](../operator-guide.md#scale-nats-from-one-node-to-three)) and removes it when the backup or the restore is done. Both are nkey users of the `BUS` account that skip the login service, each with its own key. Rights over all streams by wildcard, since the move touches eleven of the login service's twelve (`BUS`, `PRESENCE`, `STATS`, `GOALS`, `ASKCARDS`, `TRUST`, `KEYS`, `KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN`, `KV_BUS_DIRECTORY`, `KV_BUS_NOTICES`; `PROMPTS` is a memory stream that the old NATS's restart drops and the new release's login service makes):

| User (where) | publish | subscribe |
|---|---|---|
| backup (old release) | `$JS.API.STREAM.INFO.*`, `$JS.API.STREAM.SNAPSHOT.*`, `$JS.SNAPSHOT.ACK.>` | `_INBOX.>` |
| restore (new release) | `$JS.API.STREAM.INFO.*`, `$JS.API.STREAM.RESTORE.*`, `$JS.SNAPSHOT.RESTORE.>` | `_INBOX.>` |

`STREAM.INFO` is needed by both: `nats stream backup` loads the stream before it snapshots it, and `nats stream restore` asks whether the stream exists before it sends anything and stops on every answer but "not found" (natscli `cli/backup_command.go`, read, not run); a refused request is a timeout, not an error. The subscribe right is `_INBOX.>`, which lets the user read **every reply to an `_INBOX` request in the account** (any other client's reply inbox too, while its block stands); an own inbox prefix would narrow it: natscli has a global `--inbox-prefix` (so a user could be limited to `_CBBACKUP.>`), but whether the snapshot and restore code of its library (jsm.go) takes its inboxes from that prefix was **not verified**, so the list keeps `_INBOX.>`. The backup user may snapshot, and the restore user may restore over, any stream of the account while its block stands: remove both blocks and their `auth_users` entries when done. Rights measured with nats-server 2.15.4 by tracing each client; the wildcard form is the same subjects as the per-stream lists the guide had before, not run separately.

**Why an agent reads the ask states of its granted channels (#1295, 0.131.0).** On a host that pins keys an unsigned 👍 approves nothing, and only the asking session knows that it counted none ([RT-6.52 step 8](06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)); every other session on a pinned host, the 👑 too, takes an ask's state from its agent's fresh ask state record. The read right is the one the channel's crown and member claims have: every granted channel, a guest's included. That is why the state has a record of its own: the ask record (`<presence>.ask.…`) carries the ask's title and card (context, recommendation, decision, where, answers), which the console hands only to the asked human and the people the asking agent trusts, and stays out of every agent's reach. The state record carries none of it, only the ask's post id, its kind and three flags (`answered`, `cut`, `plain_no`), and a reader takes an ask's state only from the record of the agent that posted it, never from another agent's record that names it.

**Who may fake a service's health: nobody (RT-6.66, 0.133.0).** The status records have four
tokens, `<presence>.service.<service>.v1`, and each has exactly one writer: the login service's
JetStream user for its own (a static right in `nats-server.example.conf`), the bridge's credential
for its own (`bridgePermissions`), neither for the other's. No agent's publish right reaches them:
an agent's four-token presence rights start `<presence>.crown.`, `.member.`, `.ask.`, `.askhint.`, `.askrefused.`,
`.askstate.` or `.role.`, and its own presence `<presence>.<owner>.<agent>` has three tokens, whatever the owner,
the agent or a channel is named. They are read through one filter, `<presence>.service.*.v1` on an
operator's presence consumer, which overlaps none of that consumer's other filters (three tokens, or
another second token); a member's reader, a send-only login, an agent, the bridge and the metrics
user get none (`callout/status_rights_test.go`, `consumers/status_test.go`).

Every login through the callout (agents, people, the bridge) is first counted
against its source address: 1 a second, a burst of 30, a refusal costing 10, a
gateway in `CB_AUTH_CALLOUT_GATEWAYS` 20 times that (`CB_AUTH_CALLOUT_RATE`,
`CB_AUTH_CALLOUT_BURST`, `limit.go`); the groups of `CB_AUTH_CALLOUT_SAME_NETWORKS` change
only the watch against a stolen token, never this limit. A halted or retired home is granted to no
agent (`<presence>.homestate.<agent>.v1` says why), carried by no bridge
(`bridgeHomes`) and in no person's trust homes (`Persons.ownedHomes`).

#### The backup user

Optional, made by whoever runs the NATS, for a backup taken while it runs
([back up while NATS runs](../operator-guide.md#back-up-while-nats-runs)): a static nkey user of
the bus's account, listed in `auth_users`. Neither the login service issues it nor does the example
configuration or the chart hold it, so it has no column above.

| Right | Subjects |
|-------|----------|
| publish | `$JS.API.STREAM.NAMES`; per backed-up stream `$JS.API.STREAM.INFO.<stream>`, `$JS.API.STREAM.SNAPSHOT.<stream>`, `$JS.SNAPSHOT.ACK.<stream>.>` |
| subscribe | `_INBOX_backup.>` |

It can read every post and direct message the backed-up streams hold, and a snapshot request names
the subject the server sends the data to.

### Console functions by role

What a person can do in the console, by who they are (ADR-015, ADR-035; since 0.131.0, #1341).
A **member** is a signed-in person of the member group, an **operator** one of the operators'
group as well. An **administrator** (`CB_AUTH_DIRECTORY_ADMIN_GROUP`) has no function of their
own in the console: their acts run on the command line (`authd dir`), and in the console they are
a member or an operator like anyone. A PR that adds, removes or gates a console function or
route updates this table.

| Function (route) | Member | Operator | Administrator |
| --- | --- | --- | --- |
| Manage: own homes, the homes of other people, offers, adding an agent to an own home or to another person's home one is a member of (`/v1/homes`, `/v1/homes/act`, `/v1/my-agents`); an own home's members are added by name and removed by name or, since 0.132.0, by id (the `members` act's `remove`), by its owner only, which the login service checks; from 0.132.0 the owner alone also gets each member's anchor (`member_anchors`, RT-6.50 step 4, ADR-045 point 5); from 0.135.0 the owner and the members on a retired home's record also get its name, after the term too (`retired_names`, RT-6.50 step 4), which nobody else does; an own home's "Accept tasks from" (the mandate) under "Edit", saved through `/v1/homes/act`, an end whose signed record did not arrive staying to be signed again in the browser that tried it, for 30 days, hidden while the home's newest record is by a passkey removed since and no newer one is kept there; since 0.134.0 an own home's switch "Designated Coordinator", Yes or No, signed with the owner's passkey and sent through `/v1/trust/send`, by the home's owner only, which the console's server checks: a member, and an administrator who is not the owner, are refused (403 `owner`, [RT-6.62](06-runtime-view.md#662-a-home-without-a-coordinator-the-pattern-record) step 2); from 0.134.0 an own home's "Accept tasks from" beside it, signed with the owner's passkey and sent through `/v1/trust/send`, then the same choice over `/v1/homes/act`: the page offers it in an own home only, and the console's server does not check who owns the home the signed record names, since a host that pins its owner's key counts that person's own record alone (ADR-025's amendment of 2026-12-30, #1383) | yes | yes | no more than their group |
| Manage: a home's Keycloak groups, entered and removed by its owner from the operator's allowed list, and who belongs through which (the login service's `GET` and `PATCH /v1/homes/<home>/groups` since 0.132.0, [RT-6.61](06-runtime-view.md#661-a-homes-keycloak-groups); the console has no route and no page of its own for them yet, [ADR-043](09-architecture-decisions.md#adr-043-keycloak-groups-as-members-of-a-home)); the homes a person belongs to through a group are in their list of homes | own homes | own homes | no more than their group; `authd dir group` on the command line (`/v1/admin/homes/<home>/groups`, the bus client's token only), allowed groups only, set under the home's owner |
| Manage: own passkeys, from 0.134.0 with what ends when one is removed, the mandate of a home among it, and signing it again with another one first ([RT-6.55 step 5](06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record)), the pin line (`/v1/keys`, `/v1/keys/act`), follow records, the "Require Signed Approvals" setting and, from 0.132.0, "Accept foreign requests from" with its approved persons, own and other people's homes (`/v1/trust/send`, RT-6.52 step 1e); from 0.133.0 follow records and "Accept foreign requests from" without a signature while the person never had a passkey, and "Sign" for all of them after the first one ([RT-6.64](06-runtime-view.md#664-a-persons-own-settings-without-a-passkey)) | yes | yes | no more than their group |
| Manage: the person's own signed settings read back from the bus, shown with "ended", "Changed elsewhere" or "Could not be read" where they do not hold or are not known, and "Try again" where reading failed (`/v1/trust/own`, `/v1/trust/own/retry`, from 0.134.0; [RT-6.52 step 10d](06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)) | own, with a reader of their own | own | no more than their group |
| Manage: "No agent of yours here" with "Add agent" in an open home where no agent of the person's own runs, and the saves of the signed settings kept off there until the login's credential may write the home; the end of a mandate, of "No coordinator" and of a follow excepted. "Signed approvals" and "Accept foreign requests from" need no agent there: with a login service from 0.134.0 they are signed for an open home without one too, where the record waits for an agent, and their "Sign" stays off only while the login's credential may not write the home, also for a pick that takes something back ([RT-6.52 step 1b](06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects), #1902) (`/v1/my-agents` with its `trust`, from 0.134.0; [RT-6.50 step 10](06-runtime-view.md#650-a-persons-own-homes), #1812). A notice and a gate of the page: no right is granted or taken | own homes and the homes they are a member of | own homes and the homes they are a member of | no more than their group |
| Logins waiting for the person, and where they end their own agents' logins (`/v1/join-pending`) | own | own | no more than their group |
| Stats page: the four service tiles (login service, NATS, bridge, console) with the link to Grafana, and the mark on the Stats tab (`/v1/services`, [ADR-044](09-architecture-decisions.md#adr-044-monitoring-of-the-central-components-with-prometheus-and-grafana-then-service-health-in-the-console) part 2, [RT-6.66](06-runtime-view.md#666-the-central-services-status-records)) | no | yes | no more than their group |
| Agents and its graph (also in fullscreen, #1878), with the lights and the post counts of own and trusted agents ([RT-6.43](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) steps 16 and 17), and, from 0.134.0, which machine an agent runs on — on the card, and in the graph's frames behind the "Runs on" switch: every record for an operator, own agents alone for a member (#1623) (`/v1/fleet`, `/v1/groups`, `/v1/graph`) | own sphere, the machines of own agents alone | all the login may read | no more than their group |
| Agents: a role wish on the card of an own agent in an own home, unsigned and at any time in the login; an `on` is refused only while the hosts' presence says "No" for its role (👑: a host whose statement counts states no coordinator; the reviewer symbol: the running hosts that state it say "Designated Reviewers: No", none Yes), so it passes where no host states the switch; a wish's end at any time; none without `CB_CONSOLE_DIRECTORY_API` (`POST /v1/fleet/wish`, from 0.134.0, [RT-6.70](06-runtime-view.md#670-steering-roles-the-owners-wish-the-reviewer-and-the-crown) step 1); the symbols themselves show to whoever reads the card | own agents in own homes | own agents in own homes | no more than their group |
| Manage: the switches "Designated Coordinator" and "Designated Reviewers" of an own home, signed with a passkey (the `pattern` record, from 0.134.0, [RT-6.70](06-runtime-view.md#670-steering-roles-the-owners-wish-the-reviewer-and-the-crown) step 8) | own homes | own homes | no more than their group |
| Asks and Progress (`/v1/asks`, `/v1/goals`, `/v1/prompts`) | own sphere | all the login may read | no more than their group |
| Asks: "Allow" a permission prompt, signed with a passkey, or "Deny" it, unsigned (`/v1/prompts/answer`, since 0.132.0) | prompts of their own agents, where their login has the right | prompts of their own agents, where their login has the right | no more than their group |
| Theft notices and their "Seen" (`/v1/notices`) | own | own | no more than their group |
| Answer an ask, signed with a passkey where one is registered (`/v1/asks/answer`; since 0.134.0 also an ask with a choice of an agent whose session ended, by its last attestation, for the `answer_grace` the login's own record names past the agent's credential (none or 0: not at all), [RT-6.43 step 6](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), #1547)) | asks they may answer, in homes of their sphere where their login has the right | asks they may answer | no more than their group |
| The ask about a foreign request on the Asks page: "Once", "No", and "Yes, and here", which signs the person's `foreign-requests` record with their passkey and is not offered without one (`/v1/asks`, `/v1/asks/answer`, `/v1/trust/send`; 0.132.0, ADR-045, RT-6.63 step 7) | own agents' asks | own agents' asks | no more than their group |
| Write a free text on an open ask's card, an expired one's too until its agent ends it, which approves nothing (`/v1/asks/remark`; 0.134.0, ADR-031) | none | asks they may answer | no more than their group |
| Threads, an agent's latest posts, the posts behind the ids an ask names and "Chat with agent" (`/v1/threads/…`, `/v1/latest/…`, `/v1/posts`, `/v1/chat-link/…`; #796, [RT-6.43 step 18](06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)), never a direct message, never anything kept | homes they are a member of | homes they are a member of | no more than their group |
| Stats (`/v1/stats`, `/v1/agent-stats`) | no | yes | no more than their group |
| Metrics (`/metrics`) | no | yes | no more than their group |
| Administration tab | no | shown, without functions yet | no more than their group |

A member reads the bus only where the login service gives their session a reader of its own
(0.125.0 or later, and a console connected to the bus); without one they have the Manage page alone.

## 8.4 Metrics of the central components

The central components' metrics pages, decided in
[ADR-044](09-architecture-decisions.md#adr-044-monitoring-of-the-central-components-with-prometheus-and-grafana-then-service-health-in-the-console).
Built so far: the login service's page and the bridge's (0.133.0, #1406 parts 1 and 2), and the two services' status records with the console's tiles that read them (parts 6 and 7, RT-6.66). The console's own page, behind a
scrape token, is RT-6.43's and stays as it is.

**The rules for every page.** No label names a person, an agent or a home: every label value comes
from a fixed list in the code. Each Go service writes the page with a small writer of its own
(`internal/metrics`: Prometheus's text format 0.0.4, `# HELP` and `# TYPE` per family, label values
escaped, a histogram's buckets cumulative with `le="+Inf"` last), not the Prometheus client library;
tests pin the exact text. The page lies on a **listener of its own**, off unless its address is set,
and answers `GET` and `HEAD /metrics` only (any other method 405, any other path 404) with
`Content-Type: text/plain; version=0.0.4; charset=utf-8`, **without a token**: it holds counts only,
and who reaches the listener is the network's decision. An address that cannot be bound fails the
start. No NATS subject, stream or right changes for a page. The two status records for the
console's Stats page ([RT-6.66](06-runtime-view.md#666-the-central-services-status-records),
ADR-044 part 2) are not part of a page and are written whether or not it is on: they carry the same
values as the metrics named there, and their two subjects and rights are in
[section 8.3](#83-nats-resources-and-rights).

**In the chart** (all off by default): `auth.metrics.enabled` opens the login service's page on
8081, `bridge.metrics.enabled` sets the bridge's address to 8096, and `nats.exporter.enabled` puts
`prometheus-nats-exporter` (pinned by digest, `-varz` and `-jsz=streams` only) beside NATS on 7777,
reading its monitoring listener on loopback. Each port is admitted only from its `metricsFrom`
peers ([the setup guide](../operator-guide.md#metrics-for-prometheus)). The pinned exporter (0.20.3)
writes no size limit per stream with `-jsz=streams`: a stream's bytes and limit come with the login
service's metrics page, as `choirbus_auth_stream_bytes{stream}` and
`choirbus_auth_stream_limit_bytes{stream}`.

**Scrape objects, alert rules, dashboard** (`monitoring.*`, `templates/monitoring.yaml`, all off by
default): the kinds `monitoring.kind` names, the nine rules of ADR-044 point 2 (thresholds in
`monitoring.rules.thresholds`) and the dashboard (`files/dashboard.json`), each only for the pages
that are on ([the setup guide](../operator-guide.md#scrape-objects-alert-rules-and-the-dashboard)).
The NATS rule asks for `jetstream_server_total_streams`, which the pinned exporter writes only
while NATS answers it; its `-varz` numbers (`gnatsd_varz_*`, on the dashboard) keep their last
value when NATS stops answering, so no rule reads them. With the dashboard switch and the exporter
on, a second ConfigMap holds the dashboard "NATS" (`files/dashboard-nats.json`), which reads only
what the exporter writes with `-varz` and `-jsz=streams`.

**The login service** (`CB_AUTH_METRICS_LISTEN_ADDR`, checked like `CB_AUTH_LISTEN_ADDR`, with the
main listener's timeouts; `cmd/authd/main.go`):

| Metric | Type, labels | Counted or read in |
| --- | --- | --- |
| `choirbus_auth_logins_total` | counter; `result` = `issued`, `refused`, `unanswered`; `reason` = `none` (issued), `token`, `not_member`, `no_home`, `copied_session`, `brake`, `rate_limited`, `directory`, `other` (refused), `other` (unanswered) | `internal/callout/service.go`: `Service.handle`, each request the callout takes from its queue |
| `choirbus_auth_login_duration_seconds` | histogram, bounds 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 1.5, 2.5, 5, 10 s | the same, from reading the request to its answer |
| `choirbus_auth_credentials_live` | gauge: agents whose last credential has not expired (15 minutes each); the bridge's and a person's credentials do not count | `Service.reply`'s issuing branch (`loginmetrics.go`); the names stay in the process's memory, never on the page |
| `choirbus_auth_blocked_sessions` | gauge: Keycloak sessions the theft watch refuses now | `internal/theft/guard.go`: `Guard.Blocked` |
| `choirbus_auth_keycloak_up` | gauge: 1 when Keycloak answered the last probe, else 0 (also before the first) | `internal/token/probe.go`: `Probe`, a `GET` of the signing keys' address (`CB_AUTH_KEYCLOAK_JWKS_URL`) once a minute with the keys' own client (no redirect, at most 1 MiB, 10 s); an answer 200 with at least one key is up. It runs beside the hourly refresh of the keys and changes none; since the status record (RT-6.66) it runs whether or not the page is on, since that record's state is this probe's result, and the log says each change of state |
| `choirbus_auth_stream_bytes`, `choirbus_auth_stream_limit_bytes` | gauges; `stream` = the fixed list of the streams and key-value buckets the service makes: `BUS`, `PRESENCE`, `STATS`, `GOALS`, `ASKCARDS`, `TRUST`, `KEYS`, `PROMPTS`, `KV_<CB_AUTH_DIRECTORY_BUCKET>` (`KV_BUS_DIRECTORY` by default), `KV_BUS_NOTICES`, `KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN` | `internal/app/streamsizes.go`: `STREAM.INFO` of each, at once and once a minute, on the service's JetStream connection, only while the page is on: a right it holds already for each, since it makes them ([section 8.3](#83-nats-resources-and-rights); no new right). The bytes are the stream's state, the limit its `max_bytes`. A stream that could not be read at the last read has **no** series, never its old value; one without a byte limit (`max_bytes` 0 or less) has no limit series. The alert on a full stream reads these two (ADR-044 point 2), so it needs neither the NATS exporter nor the chart's own NATS |

Every combination of `result` and `reason` that can occur is written from the start, at 0, ten
series, so a rate over them works at once. A request is `unanswered` where `handle` returns without
an answer and the server times it out: the request unreadable (not decryptable, not signed by the
server it names, for another audience, expired), the answer not signed or not encrypted, or the
request dropped before `handle` because no slot (`MaxPending`) freed within its timeout
(`Service.serveOne`; the log says it too). Such a drop gets no duration in the histogram, which times
only requests `handle` read. A request not answered because the service is stopping is no drop and is
not counted, also when its timeout runs out in the same instant. The
`reason` comes from the refusal by `errors.Is`: `token` from `token.ErrRefused`, which each of the
token check's six reasons matches; `directory` from `token.ErrDirectory` (the callout's mark of a
directory read or write that failed) or `directory.ErrFailed` (the account record's guard, which
reaches the callout without that mark); `not_member`, `no_home`, `copied_session`, `brake` and
`rate_limited` from `callout.ErrNotMember`, `ErrNoHome`, `ErrCopiedUse`, `ErrStopped` and
`ErrTooMany`; anything else `other`. A restart starts every count at 0 and forgets the live agents and
the blocks, as the service itself does. Without `CB_AUTH_NATS_URL` (no callout) the page is empty.

**The bridge** (`CB_BRIDGE_METRICS_LISTEN_ADDR`, with the main listener's timeouts;
`cmd/bridged/metrics.go`). Every metric is a gauge, read at each scrape:

| Metric | Type, labels | Read in |
| --- | --- | --- |
| `choirbus_bridge_connected` | gauge; `to` = `nats`, `mattermost`: 1 while that connection is up, else 0 | the NATS connection's state; the Mattermost websocket's (`ws.Up`) |
| `choirbus_bridge_homes_stuck` | gauge: homes that have been retrying for too long or whose reader stopped; a paused home does not count | `cmd/bridged/health.go`: the count `/healthz` answers from |
| `choirbus_bridge_failed` | gauge: 1 once a part the bridge cannot run without has stopped | the same, `health.failed` |
| `choirbus_bridge_oldest_undelivered_seconds` | gauge: age of the oldest bus post not yet in Mattermost, 0 with none | `cmd/bridged/carrier.go`: `carrier.oldestUndelivered`, over the carried homes |

A post's age runs from its first attempt once that attempt failed or found its home paused. A reader
that starts again keeps it (the same unacked post comes back), and a home no longer carried takes its
age with it. A refused post whose skip cannot be stored counts too.

