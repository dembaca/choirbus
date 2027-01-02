"""The bridge's records across host versions (#566): what a bridge writes, read by
today's host and by the hosts of 0.108.0 and 0.109.0 with their own readers.

The plain-JSON fixtures in ``testdata/bridge_records/`` are what the Go writers
emit (each writer's package compares them, ``-update-bridge-records`` rewrites
them); the signed records ``testdata/bridge-*.jws`` are #151's
(``services/bridge/internal/records``). Each row runs one record through one
host's reader: today's code, and the tags' own code loaded from git
(older_hosts.py; without the tags PROVEN stands in, and CI fails once a reader
or a fixture changed since the last proof). Every record is read by every host,
with one documented exception: the bot record under the readable name.
"""

from __future__ import annotations

import json
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from older_hosts import (
    OLDER_HOSTS,
    SRC,
    TESTDATA,
    check_proven,
    file_digest,
    load,
    older,
    reader_digest,
    tag_source,
)

from choirbus import attest, backlog, natsbus, permission
from choirbus import requests as bus_requests

RECORDS = TESTDATA / "bridge_records"
HOSTS = ("today", *OLDER_HOSTS, "v0.133.0")
TODAY = {"natsbus": natsbus, "requests": bus_requests, "attest": attest}
# The readers a host runs on the records; each one's digest covers it and every
# module-level name it reaches (older_hosts.reader_digest).
READERS = {
    "natsbus": ("decode_bot_record", "decode_bridge_signal_pieces", "decode_person", "decode_refusal",
                "decode_goal", "decode_presence_card", "decode_console_answer"),
    "requests": ("_decode_answer",),
    "attest": ("pinned", "verify_mode", "verify_mandate", "verify_debug", "verify_crown"),
}
JWS = ("bridge-crown.jws", "bridge-debug.jws", "bridge-mandate.jws", "bridge-mode.jws")
PROVEN = {
    # #201 merged with fix/1623-runs-on (d51f7d574): both sides above, recomputed: the tags pass
    # #201 (0.134.0): the presence card gained `pr`, `pr_repo` and `untaken`, keys an older reader ignores: the tags pass again
    # RT-6.62 step 10 (#807): the card gained `pattern`, a key an older reader ignores: the tags pass again
    # RT-6.67 (#1756): `decode_presence_card` joined the readers (the presence that states `person_dm`); the
    # tags pass with it, v0.131.0 and v0.132.0 too. RT-6.37 step 6 (#1644): the card gained `posts` and
    # `post_curve`, keys an older reader ignores: the tags pass again. RT-6.42 step 1, RT-6.13 step 7: PersonMessage
    # gained `edit_at` and `mm_at`, filled from the bridge's headers outside `decode_person`; the body is unchanged
    # and the tags pass again. RT-6.65 step 4: `decode_console_answer` joined them, likewise (both sides, recomputed)
    # merged with chain/0134-ad-hoc (#807, #1867): both sides, recomputed. RT-6.70 step 8 (#1643): the card gained
    # `reviewers`, a key an older reader ignores: the tags pass again. #1643: the card's `reviewers` takes "none"
    # too (clean_card); no reader of a bridge record changed: the tags pass again. RT-6.70 step 6 (#1643): the card
    # decodes `review` at the presence's server time (a key an older reader ignores): the tags pass again
    # card_pr split its condition for CodeScene, the same values pass: the tags pass, only the digest moves
    # #1746 (0.134.0, RT-6.47): the DM relay went; `decode_refusal` (the report of a refused post) takes
    # `decode_relay`'s place among the readers, and the bridge writes no `dm_relay.json` any more
    # merged dev 0197136ad into #1643: both sides above, recomputed
    # #1906 (0.134.0): the card's harness list gained `vibe` (`HARNESSES`), which `decode_presence_card`
    # reaches through `card_harness`; no reader of a bridge record changed: the tags pass again
    # merged fix/1906-vibe-harness into #1643: both sides above, recomputed
    ("natsbus.py decode_bot_record+decode_bridge_signal_pieces+decode_person+decode_refusal+decode_goal"
     "+decode_presence_card+decode_console_answer"):
        "b1a64162573a4071947b769598c0fb1dcc30c46c37eae0cb3edbb1673adb556e",
    # #1687 (0.134.0): NatsBus computes a crown claim's and a withdrawal's 24 h at each read (`_in_view`),
    # which this walk reaches; no reader of a bridge record changed: the tags pass again
    # #1400 (0.134.0): `ownerkeys.info`, which the walk reaches from here, names the other consoles
    # (`knownconsoles`); no reader of a bridge record changed: the tags pass again
    "requests.py _decode_answer":
        # #352: natsbus's presence card gained `hello` and `capabilities`, which the walk reaches
        # from here; the older readers pass with the tags, so only the digest moves. #831: planb.py
        # (reached the same way) has every piece on (ADR-032 point 1), and natsbus gained the reserved
        # names `identity` and `anchor` (#842) and reads the anchor record (#831, B2a); #848: the card gained
        # `silent`, a key an older reader ignores; #308: `_shed_card` changed; #902: natsbus lost
        # `link_bot` and `planb_pieces` (no caller); the tags pass again; #817 slice 4b: natsbus gained the
        # trust consumer's handler (`_on_trust_msg`, RT-6.52 step 10b), which no older reader reaches by
        # name: the tags pass, only the digest moves; #1013 (0.121.0): the dead bot-token code left the
        # modules this walk reaches (attest.py's message too), no reader's behaviour: the tags pass again;
        # #1009 (0.122.0): `signedobj.encode` reads its mapping once (`_dump` split out of `canonical`),
        # which this walk reaches through natsbus (`_plain` too reads a mapping's pairs once), no reader's behaviour: the tags pass again;
        # #1016 (0.122.0): config's #815 grace ended (REMOVED_SINCE keyed by the old name), which this
        # walk reaches; no reader's behaviour: the tags pass again; #1023 (0.123.0): natsbus lost
        # plan B's reader (decode_planb, planb_held), which this walk reaches; no reader's behaviour;
        # #902 (0.123.0): NatsBus.link_bot went (no caller since no session holds a bot), which this
        # walk reaches; no reader's behaviour: the tags pass again; #378 (0.123.0): `_announce_once`
        # records the own membership once published, which this walk reaches; no reader's behaviour;
        # ADR-030 part C (0.123.0): `decode_attestation` reads the optional `home_owner` (`_attested_alias`
        # split out), which this walk reaches; an older reader ignores the key: the tags pass again
        # ADR-024's amendment of 2026-12-15 (0.123.0): inviting other persons left signedobj, trust and
        # the trust handler's text, which this walk reaches through natsbus; no reader of a bridge
        # record changed: the tags pass again; ADR-030 part D (0.123.0): signedobj gained the `follow`
        # kind and the trust handler hands such a record to follow.py, which this walk reaches through
        # natsbus; no reader of a bridge record changed: the tags pass again; RT-6.54 step 8 (0.123.0):
        # the presence body gained `follows` and `pinned` (encode_presence, the bus's own flags), which
        # this walk reaches; an older reader ignores the keys: the tags pass again; #1066 (0.124.0):
        # the trust handler hands follow.py the anchor of the subject a record came on, which this
        # walk reaches; no reader of a bridge record changed: the tags pass again; #1081 (0.124.0): the
        # follow module's log-once memory is bounded (follow.py, reached through natsbus's trust handler),
        # no reader of a bridge record changed: the tags pass again; 0.125.0 (RT-6.55): natsbus reads the
        # owner's key list record (`_on_keys_msg`) and the walk reaches trust.py's new overlay; no reader
        # of a bridge record changed: the tags pass again
        # 0.125.0 (RT-6.56, #1047, #1108): natsbus gained the card v3 and the console answer's `proof`, which
        # the walk reaches; no reader of a bridge record changed: the tags pass again
        # #828 (0.125.0): config's `UNREAD` gained two dead names (CB_MM_TEAM_ID, CB_MM_BOT_TOKEN_FD) and
        # `INTERNAL` lost one, which this walk reaches; no reader's behaviour: the tags pass again
        # #1200 (0.130.0, RT-6.57): config knows CB_HOOK_SESSION_ID and CB_WORKSPACE_KEY, which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # #1190/#1193 (0.130.0, ADR-038; again for the closed state of an old trust.json): trust.py, ownerkeys, pinning, joinfile, config and natsbus's trust
        # handler lost the host's commands, trust.json and the mark, which this walk reaches; no reader of a
        # bridge record changed: the tags pass again; #1242 (0.131.0): natsbus's crown claim gained the
        # renewal's `since` (`encode_claim`, `decode_claim_since`, `_on_claim`, `_on_renewal`; again after the review: one rule on both paths), which this walk reaches
        # and no older reader needs (an older host reads any claim object and ignores the key): the tags pass again
        # #1130 (0.131.0): config's `UNREAD` gained CB_MM_CHANNEL_ID and CB_MM_PROJECT_CHANNEL_ID, which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # #1265 (0.131.0, RT-6.11 step 11): natsbus gained the hint record's publisher (`publish_hints`,
        # `_hint_subject`) and the walk reaches askhint.py; the bus writes it, no host reads it, and
        # no reader of a bridge record changed: the tags pass again; #1295 (0.131.0, RT-6.52 step 8):
        # natsbus publishes an ask state record beside the ask record (askstate.py) and reads other
        # agents' (`_on_ask_state`, `ask_states`), an agent's record, no bridge's, and dispatches
        # crown, member and ask state records by one table; PublishRefused names a refused publish: the tags pass again;
        # #1280 (0.131.0): natsbus connects to the console's internal address, then its external one
        # (`_dial` split out of `_open`, `connect_in_order`), which this walk reaches; no reader of a bridge record changed: the tags pass again;
        # #1330 (0.131.0): ownerkeys keeps one memory per installation (`_start`, `ownertakeover`), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again;
        # 0.131.0 (RT-6.50 step 8): natsbus takes a denied trust subject as it takes a denied goals one
        # (`feed_refused`, `_tell_carrier`) and follow.py knows the denial (`carrier`), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again; #1326 (0.132.0): no
        # CB_NATS_HOMES (`nats_homes_from_env` went, `configured_lobby` came, `botless_expected` changed),
        # which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1326 (0.132.0, review): config's `UNREAD` gained CB_NATS_HOMES and compose's lobby is checked as
        # a channel name (`lobby_problem`), as far as this walk reaches them; no reader of a bridge record
        # changed: the tags pass again
        # #1363 (0.132.0, RT-6.35 step 3a): natsbus's hello says `lost` and sends the people's since
        # (`_hello_since`, `_since_known`), which this walk reaches; no reader of a bridge record
        # changed: the tags pass again; its review: the renewal's round trip (`_close_for_renewal`) and
        # a late person's event marked `replayed` (PersonEvent's new last field, default False), which
        # this walk reaches; no reader of a bridge record changed: the tags pass again; #1350 (0.132.0,
        # RT-6.54 step 3): natsbus's trust handler and `_before_login` tell follow.py of a replay and a
        # lost connection (`follow.replayed`, `follow.lost`), which this walk reaches; no reader of a
        # bridge record changed: the tags pass again
        # #1397 (0.132.0): ownerkeys compares the attested owner with the host's own login, which natsbus
        # binds (`_own_login`) and this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1350 with #1397 (0.132.0): both changes above together in this walk; the tags pass again
        # #1348 (0.132.0): natsbus drains its feeds before a planned renewal, judges the own home
        # (`home_grant`), renews sooner while it is missing and says so; no reader of a bridge record changed: the
        # tags pass again
        # #1316 (0.132.0): natsbus marks a login NATS refused (`nats_refused`, `login_refused`), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # #1354: natsbus reads the bridge's refusal report beside the relayed DM, which this walk
        # reaches through NatsBus; `decode_relay` and every older reader are unchanged: the tags pass
        # #1310 (0.132.0): login's `LoginState` gained `note` and the `Running` protocol's methods
        # changed, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1345 (0.132.0): `request` takes `most`, the bytes a document's answer may have, which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # #1423 (0.132.0): NatsBus judges the guests and the lobby with the home and forgets the cursors of
        # one not granted, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1447 (0.132.0): natsbus names a CONNECT over max_control_line and waits long after it
        # (`control_line_exceeded`, `_reconnect_failed`, `too_large`) and imports secret_scan, which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # #1447 (0.132.0): `_nats_text` passes on one short printable line only; no reader of a bridge
        # record changed: the tags pass again
        # #1379 (0.132.0): signedobj gained the kind `chat-approvals`, its levels and one table of the kinds' own
        # rules, pinning its proofs, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1446 (0.132.0): the hello's `since` carries the marker `@unhandled` at a later login
        # (`_hello_since`, `_since_known`), which this walk reaches; no reader of a bridge record
        # changed: the tags pass again
        # #1379 (0.132.0): NatsBus hands a `chat-approvals` to approvallevel, names the attested home to it and
        # asks it at the heartbeat, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1379 (0.132.0): the presence states what approvallevel says (`encode_presence`, `_watch_level`), which
        # this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1379 (0.132.0, RT-6.11 step 12): follow counts the lost readings (`reading`), which the trust handler takes
        # at its start, and approvallevel's note names what holds; no reader of a bridge record changed: the tags pass again
        # #1379 (0.132.0, RT-6.52 step 13): the presence states the open asks that need no signature (`waived_source`,
        # `_shed_presence`), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1379 (0.132.0, RT-6.52 step 12): approvallevel remembers a setting that came while the pins could not be
        # read (`_missed`), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1495 (0.132.0): signedobj gained the `foreign-requests` kind and the trust handler hands such a
        # record to foreignrecord.py, which this walk reaches through natsbus; no reader of a bridge record
        # changed: the tags pass again; #1495: `clean_ask` drops the line of a held foreign request's mark
        # (foreignmark.py), which no ask before it carries: the tags pass again;
        # #1380: a request goes out as UTF-8 (_encoded), which the walk reaches from here; the reader is as it was.
        # #1380 (0.132.0, RT-6.13 step 11): natsbus reads a `verdict` on `<bus>.ans` apart from an answer
        # (`decode_console_verdict`, `on_verdict`) and `RequestError` says whether the bridge refused, which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # #1380 (0.132.0, RT-6.13 step 11, review): natsbus's `_publish` says when a body is on the connection
        # (`written`), which this walk reaches; no reader of a bridge record changed: the tags pass again;
        # merged with #1495's foreignrecord and foreignmark above: the tags pass again
        # #1495 (0.132.0): signedobj gained the `foreign-requests` kind and the trust handler hands such a
        # record to foreignrecord.py, which this walk reaches through natsbus; no reader of a bridge record
        # changed: the tags pass again; #1495: `clean_ask` drops the line of a held foreign request's mark
        # (foreignmark.py), which no ask before it carries: the tags pass again;
        # #1380: a request goes out as UTF-8 (_encoded), which the walk reaches from here; the reader is as it was.
        # the merge of the Manage page's branch (#1515) into the Asks page (#1495): the tags pass again
        # #1495 part 2 (RT-6.63):
        # the presence body gained `foreign_requests` (encode_presence) and foreignmark.shown_context reads the
        # card's scope, which this walk reaches; an older reader ignores the key: the tags pass again; the same
        # (RT-6.63 step 4): decode_attestation reads the optional `home_public` (absent: public), which this walk
        # reaches; an older reader ignores the key: the tags pass again; #1495 (review of #1521): keystore's
        # HostFile.set_aside and the inverted read paths, the foreign gate's release and the mark's Mattermost ids,
        # which this walk reaches; no reader of a bridge record changed: the tags pass again; #1521's smoke run
        # and reviews: a2a.visible, the hand-over's process marks and the setting in doubt (foreignhold,
        # foreignrecord), which this walk reaches; no reader of a bridge record changed: the tags pass again;
        # the mark carries the held post's text (foreignmark, #1495), which this walk reaches; no reader of a
        # bridge record changed: the tags pass again;
        # CodeScene's read of #1521: the gate's calls out and the owner's answer moved to foreignpost and
        # foreignanswer, no reader's behaviour: the tags pass again; the reads of #1521 by 57wv (the store
        # that cannot be read, the lost "No"s, the owner's anchor alone, the Manage note), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again; the read of bc277002a (the lost-No
        # mark on every way, one timer for the posts waiting unkept, a Busy answer taken anew), the same: again
        # #1495 (0.132.0, RT-6.63 step 4): trust.State says that the login service's word is only not read yet
        # (`unread`), ownerkeys sets it and foreignrecord counts its wait by foreignterm's clock, which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # #1538 (0.133.0): ownerkeys never drops the owner's key list record and remembers whose it dropped, which
        # this walk reaches through natsbus; no reader of a bridge record changed: the tags pass again;
        # #1494 (0.133.0): decode_attestation reads the optional `owner_key_list` (absent or unknown: says nothing)
        # and everpinned.py judges it, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # the merge of #1521 with #1494 and #1538 (0.133.0): the walk reaches both, no reader changed: again
        # merged with #1495's `unread` above, which a dropped list of the own login now carries too: the tags pass again
        # #1615: natsbus says an outlived attestation at the heartbeat (`_note_stale_records`), which
        # this walk reaches; no reader of a bridge record changed: the tags pass again
        # the merge of #1615 with #1494 and #1538 (0.133.0): the walk reaches all three, no reader changed: again
        # #1659 (0.133.0): natsbus gained STOP_SEND_WAIT_SEC and STOP_BYE_FLUSH_SEC (NatsBus.stop's bye),
        # module names this walk reaches; no reader of a bridge record changed: the tags pass again
        # the merge of #1659 with #1494 (0.133.0): the walk reaches both, no reader changed: the tags pass again
        # #1416 (0.133.0): natsbus's renewal rule became the function `renewal_place`, which the console and
        # the bridge apply too; the rule is unchanged and no reader of a bridge record changed: the tags pass again;
        # merged with #1615 above (dev at 639c9a72b), the digest recomputed: the tags pass again
        # merged with #1659 and #1538 above (PR #1541 at 2a135b53e), the digest recomputed: the tags pass again
        # #1420 (0.133.0): NatsBus notes when `synced` turned True (`synced_for`), which this walk reaches;
        # no reader of a bridge record changed: the tags pass again
        # #1419: NatsBus gained `outage` (reached the same way), no reader's behaviour: the tags pass.
        # #1401 (0.133.0, RT-6.38 step 2): natsbus judges the presence consumer's delivery numbers
        # (`_presence_order`, `_presence_gap`, PRESENCE_GAP_SEC) and waits longer for the sync before
        # it announces (MEMBER_SYNC_WAIT_SEC), which this walk reaches; no reader of a bridge record
        # changed: the tags pass again
        # merged with #1482 (fix/1416-crown-since at bdb46a83e) above, the digest recomputed: the tags pass again
        # merged with #1626 (fix/early-presence-twice at 42c9358f8) above, the digest recomputed: the tags pass again
        # #1692: card_block's former body is card_flat (the record's); card_block, which keeps code blocks, is new
        # beside it, both reached through natsbus; no reader of a bridge record changed: the tags pass
        # merged with a00c3a8b9 (#1697, through #1691) above, the digest recomputed: the tags pass again
        # 0.133.0 (RT-6.13 step 7): NatsBus sends its own presence with the header `Cb-Send`, keeps the stamp
        # of its echo and says the server's time from it (`server_clock`, `_sending`, `_note_echo`; an echo that took
        # more than ECHO_MAX_SEC says nothing), which this walk reaches; no body and no reader of a bridge record changed: the tags pass again
        # merged with #1600 (at 46adfd6c2, dev 30ca3a4a9 in it) above, the digest recomputed: the tags pass again
        # merged with #1697 (283160c09, through #1691) above, the digest recomputed: the tags pass again
        # merged with #1494 above (#1665 at 5f5d3ab14 into #1546), the digest recomputed: the tags pass again
        # #1674 (0.133.0): ownerkeys dates its reports for `bus_info` and drops one whose key is gone, which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # merged with #1494 above (#1546 at 621737276), the digest recomputed: the tags pass again
        # #1533 (0.133.0): ownerpin judges the opened pin file and folder (`_can_write`), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # merged with #1494 and #1674 above (#1682 at 46399a3ff), the digest recomputed: the tags pass again
        # #1579 (0.132.0, RT-6.55 step 6): a held lock of the memory of the owner's keys is `unread` too, and closed pins
        # keep the gate on, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1494 part 2 (0.133.0): the trust handler hands an unsigned setting to unsigned.py, and follow.py and
        # foreignrecord.py ask what it stands on, which this walk reaches; no reader of a bridge record changed: again
        # the merge of #1494 part 2 with dev's step 4 of RT-6.63 (`unread`, foreignterm): the walk reaches both, no
        # reader changed: again; the unsigned setting's doubt goes by foreignterm's clock too, the same: again
        # merged with the follow-up of #1538 for a dropped list above: the walk reaches both, no reader changed: again
        # #1635 (0.133.0, RT-6.63 step 4): ownerkeys closes a run-out key list of the owner with `RAN_OUT`,
        # which this walk reaches; no reader of a bridge record changed: the tags pass again
        # merged with #1556 (feat/1494-count at 6cd5911ea) above, the digest recomputed: the tags pass again
        # #1545 (0.133.0, RT-6.63): foreignrecord tells foreignhold the number of the record in force
        # (`_checked_now`, `record_checked`), which this walk reaches through the presence; no reader of a bridge
        # record changed: the tags pass again
        # merged with #1531 (at 1472c127d) and dev 5479b2cd9 above, the digest recomputed: the tags pass again
        # #1573 (0.133.0): natsbus reads a crown claim's withdrawal (`_on_withdrawal`), no reader of a bridge record changed: the tags pass again
        # merged with #1641 (0ae8f37b4) above, the digest recomputed: the tags pass again
        # #1419: NatsBus gained `outage` (reached the same way), no reader's behaviour: the tags pass.
        # merged with #1576 (7d3b87dd6) above, the digest recomputed: the tags pass again
        # merged with #1420 (#1489) on #1488 at 466c45eb4, the digest recomputed: the tags pass again
        # #1524 (0.133.0): natsbus's hello asks for `cuts` and reads the record's `cut`, the people backlog is
        # held until it is whole; an older reader ignores both, no reader of a bridge record changed: again;
        # the review of #1553 (the backlog in stream order, live after the login, the mark reset): the same, again;
        # its second round (`more` asked once, live events on an ask by the latest state, 5 s skew): again;
        # its third round (the 5 s only past the handled position): again; CodeScene's six findings (no behaviour): again
        # merged with the crown chain (#1539 at 036069782) and dev (356d8e4e7) into #1553, the rule of #1707 taken
        # over (no answer read back for a held foreign request's ask; no reader of a bridge record changed), the
        # digest recomputed: the tags pass again
        # kg43's review of #1553 (a held post handed on lets the people mark pass; Backlog.answered gone), which
        # this walk reaches; no reader of a bridge record changed: the tags pass again
        # its next round (a bye is a clean end only once it is on the wire; foreigngate._anew's docstring), the
        # same: the tags pass again
        # merged dev-to-be (#1552 at 22ebda8ad) into #1539 above, the digest recomputed: the tags pass again
        # the prompts chain merged with dev-to-be (1ce999b80) above, the digest recomputed: the tags pass again
        # merged with #1673 (bf459cb71: Wecken on Permission Prompts, with dev 1372ab9db) into #1553, the digest recomputed: the tags pass again
        # #1723: natsbus's stop() says bye over a connection given up too (`_say_bye`, `_give_up`), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # #1726: a request's first flush gives the connection up too (`NatsBus.gives_up`), which this walk reaches;
        # no reader of a bridge record changed: the tags pass again
        # #1653 on that head (61970b488): natsbus's AnswerEvent gained `replayed` and `_on_answer_deliver` passes
        # it on; no reader of a bridge record changed: the tags pass again
        # #1645 on #1656's head (98a7c870a): the people's posts from while the session was off (the port's `rejoined`, its
        # floor, `Backlog.off`), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1660: a withdrawal read back says what no process handed on (`PersonEvent.unheard`, `backlog._undone`), which
        # this walk reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.65 step 4: the backlog's hand-over runs in its wait task alone and goes on after a cancel
        # (`NatsBus._backlog_left`), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.65 step 3: what is new goes by the server's clock (`Backlog.offset`), which this walk reaches; no reader
        # of a bridge record changed: the tags pass again
        # RT-6.65 step 4: a tick that fails ends no hand-over (`NatsBus._backlog_wait` logs its type once and goes
        # on), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # a follow counts only from its signer's own subject (0.133.0, RT-6.54 step 3): follow.py, which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.67 (#1756): the request kind `persondm` and the presence's `person_dm`, which this walk reaches; no
        # reader of a bridge record changed: the tags pass again
        # RT-6.67 step 11 (#1756): `request` takes a caller's `request_id` for a repeat (`_ID_FORM`), which this
        # walk reaches; `_decode_answer` and every other reader of a bridge record are unchanged: the tags pass again
        # RT-6.67 step 11 (#1756): `request` says "not sent" when the connection closes at its subscription or
        # flush (`_subscribed`, `_flushed`) and draws its id in `_id_for`, which this walk reaches; `_decode_answer`
        # and every other reader of a bridge record are unchanged: the tags pass again
        # #1767: natsbus sends an ask's card again (`publish_cards`, `_card_due`), which this walk reaches; the
        # bus writes it, no host reads it, and no reader of a bridge record changed: the tags pass again
        # RT-6.65 step 4: the backlog is handed on only once the session knows its own asks (`NatsBus._knows_asks`),
        # which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1749 (RT-6.65 step 4): natsbus counts the failed ticks at one backlog entry for bus_info
        # (`NatsBus._backlog_fails`), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.65 step 4: natsbus tries a backlog entry whose callback fails again, then skips it (`_backlog_skip`,
        # handover.py), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.65 step 4 and dev's changes of 0.133.0 together: no reader of an answer changed; the tags pass again
        # RT-6.65 step 4: natsbus tries a live event whose callback fails again (`_hand_live`, handover.py), which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.11, RT-6.65: an ask lapses, a permission answer is tried again; no wire form moves, the tags pass
        # RT-6.65 step 4: a person's live event waits for the session's name and keeps its place; the tags pass
        # RT-6.65 step 4: a lost connection before the verdict (`Backlog.lost`, `backlog._doubtful`), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # #1548 PR 3 (0.133.0): natsbus lost the outgoing `unreact` and `remove=` (no caller since
        # #1775), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # the digest is drawn on the tree that merges #1548 PR 3 with dev (#1767, #1777) and #1782: the tags pass
        # the digest is drawn on the tree that merges the #1756 chain with dev f6ef5e9d7: the tags pass
        # RT-6.11, RT-6.65: the ask that lapses and dev together; no wire form moves, the tags pass
        # RT-6.65 step 4 (0.134.0): what NatsBus does with a verdict of the backlog as the connection is lost, which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.65 step 4: `NatsBus` lets an ask lapse by an unsure reply too and counts a repeat as a consumer's first
        # delivery; no older reader reaches either and no record changes: the tags pass, only the digest moves
        # RT-6.65 step 4: `NatsBus` lets the answered asks of a channel lapse where people's events are missing for certain;
        # no older reader reaches it and no record changes: the tags pass, only the digest moves
        # the digest is drawn on the tree that merges the lapse of asks with dev 3b05c498f: the tags pass
        # RT-6.35 step 3a: `NatsBus` holds what a lane drops for a new try and hands it on where the try does not bring it;
        # no older reader reaches it and no record changes: the tags pass, only the digest moves
        # ... and ends a range of what may be missing only as far as the lane was read again whole: the same
        # RT-6.65 step 4: `_backlog_item` counts an entry that cannot be read as read; the tags pass again
        # an entry that cannot be read is told from a verdict (`_backlog_item`), which this walk reaches: the tags pass again
        # RT-6.65 step 4: a choice also replaces an answer that only the asks file names (`Backlog.heard`,
        # `asks.heard_answer`), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.42 steps 9a, 9b: what people send waits for the own attestation (`NatsBus.people_known`), which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # #1690: a gap within PRESENCE_GAP_SEC reconnects at its end (`_presence_gap`, `_presence_gap_due`),
        # which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1819 (RT-6.36 step 2): natsbus's reconnect waits (`reconnect.py`, `outage.up`), which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # RT-6.37 (#1644): the presence states the agent's posts (postcount.py) and the gap after an early presence
        # grows with the agents, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # the digest is drawn on chain/0134-host, the tree that merges #1687, #1690, #1819, #1806, #666, #1787,
        # #1644 and #311 on dev 01c840808: the tags pass
        # CodeScene (#1819): `_presence_gap_due` checks its two reasons to stay quiet one by one, which this
        # walk reaches; no reader's behaviour: the tags pass again
        # RT-6.42 step 1, RT-6.13 step 7: natsbus reads the bridge's headers on a person's post (`person_times`,
        # `with_times`) and `request` takes the answer's (`headers`), which this walk reaches; no reader of a
        # bridge record changed: the tags pass again
        # test/edited-catchup on chain/0134-dm: both sides above, recomputed
        # ... and an entry that cannot be read and waits so lets its person's yes lapse; the tags pass again
        # Helpers split out of asks, backlog and `NatsBus`, no behaviour: the tags pass again
        # #1743 (0.134.0, RT-6.13 step 7): requests.py gained `Unanswered`, PROMPT_SEC and the envelope's
        # `wait_ms`, which this walk reaches; no reader of a bridge record changed: the tags pass again
        # merged with the 0.134.0 permission-prompt chain (14ccf9ee2), the digest recomputed: the tags pass again
        # both chains in one tree: requests.py takes `headers` and `tell_wait`; recomputed, the tags pass
        # with #1872's fix in backlog.py, which this walk reaches: recomputed, the tags pass
        # The setting for foreign requests asks first whether the carrier is read (RT-6.63 step 4): the tags pass again
        # merged with dev (#1873) into the permission-prompt chain, recomputed: the tags pass
        # #770: natsbus reads a console remark beside the answer (`_on_remark_deliver`), which no older
        # reader reaches: the tags pass, only the digest moves
        # #1547 merged into that: the bus's record at the bye keeps the open asks (`_bye_ask_body`), which this
        # walk reaches; no reader of a bridge record changed: the tags pass again, v0.133.0 too
        # merged with dev (#1838) into the remarks chain, recomputed: the tags pass
        # a console remark is tried again as a person's event (RT-6.65 step 4), no reader of a record: the tags pass again
        # RT-6.13 step 7: requests.py gained LATE_MARGIN_SEC, which this walk reaches: the tags pass again
        # the answers chain merged on dev d34b1528e: recomputed, the tags pass
        # #807 (0.134.0, ADR-026 point 3): signedobj gained the kind `pattern` and pinning its proofs, which this walk
        # reaches; no reader of a bridge record changed: the tags pass again
        # #807 (0.134.0, ADR-026 point 3): the trust handler hands a pattern record to pattern.py, which this walk
        # reaches through natsbus; no reader of a bridge record changed: the tags pass again
        # #807 review: pattern.py's wait restarts at each connection's trust subscribe (`opened`), which this walk
        # reaches through natsbus; no reader of a bridge record changed: the tags pass again
        # #807 second review: the wait starts anew only after an interrupted reading, a pattern counts only on its
        # signer's subject, a tie of one second keeps the held record; no reader of a bridge record changed: the
        # tags pass again
        # #807 third review: the wait is kept only after an opening that stood (`pattern.stood`), a refusal counts
        # only once the connection stood, a tie of one second is a total order; no reader of a bridge record
        # changed: the tags pass again
        # the digest is drawn on chain/0134-ad-hoc, the tree that merges #807's ADR texts and its pattern
        # record on dev f952bc6e6: the tags pass
        # #807 (RT-6.62 steps 7, 8): the open call and its pass-on (opencall.py, `pattern.on_change`), which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # #807 review: the open call's bounded reads, its hand-over and the carrier's end (`pattern.carrier_moved`,
        # the trust handler), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # the digest is drawn on chain/0134-ad-hoc, the tree that merges feat/807-display (the presence's
        # `pattern`, RT-6.62 step 10) with the open call's review fixes: the tags pass
        # #807 round 5: `pattern.offer` tells no change, the carrier's end does on the loop: the tags pass again
        # #1843 (0.134.0): backlog's marks file names agents' posts in a list of their own (`Marks`, `load_marks`,
        # `save_marks`, `AHEAD_CAP`), which this walk reaches; no reader of a bridge record changed: the tags pass again
        # #1867 (0.134.0): no ask mode on the host (askroute, config's `UNREAD`, the records' readers), as far
        # as this walk reaches them; no reader of a bridge record changed: the tags pass again
        # merged dev 8bb0626e3 (#1837 and the 0.134.0 chain) into chain/0134-ad-hoc: both sides above, recomputed: the tags pass
        # RT-6.70 step 8 (#1643): the walk reaches the presence card's `reviewers` and the pattern record's optional
        # key; no reader of a bridge record changed: the tags pass again
        # #1643: the walk reaches pattern.reviewers_state (a sure "none", else not known); no reader of a bridge
        # record changed: the tags pass again
        # RT-6.70 (#1643, the holder): natsbus routes the owner's wish and the role record to roleholder
        # (`_person_record`, `_CHANNEL_RECORDS`), and reviewers_state is not known on another owner's host; the
        # walk reaches both, no reader of a bridge record changed: the tags pass again
        # RT-6.70 (#1643, the reviewer's host): the presence states the key `review` (reviewhost.stated), and natsbus
        # binds the reviewer's host; the walk reaches both, no reader of a bridge record changed: the tags pass again
        # RT-6.70 (#1643, review): reviewhost's hour, cut and wish edges and roleholder.written_of, which the walk
        # reaches; no reader of a bridge record changed: the tags pass again; #1643 (RT-6.70 steps 5 to 7): the
        # card decodes `review`, NatsBus.presence_at, the state file's `listed` and `wish_want`, which this walk
        # reaches: the tags pass again; #1643 (RT-6.70 steps 5, 7 and 8, the second review round): the trust
        # carrier hands a record's server time to pattern.offer, the switch off per role, server_clock for an
        # `until`, an end's rule at the reviewer's host, which this walk reaches: the tags pass again; #1643 (RT-6.70
        # steps 5 and 8, the third review round): an `ending` until lowered once the server's time is known
        # (roles.held_down) and the switch off known in doubt, which this walk reaches: the tags pass again; #1643
        # (the fourth review round): natsbus pulls the roles' tick forward on a new wish or record (lease.role_soon)
        # and roles reads an unreadable record as none, which this walk reaches: the tags pass again; #1643 (the
        # fifth round): the holder counts an entry gone only after GONE_SEC on the bus and looks again after a
        # re-read (roleholder), which this walk reaches: the tags pass again; #1643 (the sixth round): while the
        # holder looks the roles' tick comes every 15 s, and a login record pulls it forward (lease, roleholder,
        # natsbus `_login_came`), which this walk reaches: the tags pass again
        # #1383 (0.134.0): the trust handler names the subject's home to the mandate's reader
        # (`_trust_home`, mandate.offer's `home`), which this walk reaches; no reader of a
        # bridge record changed: the tags pass again; merged dev 1c2b88f27, recomputed;
        # #1383's second round: everpinned's `standing` gained the mandate's checks, and
        # `_trust_home` takes the second-last token, recomputed; a record before the key
        # list is kept and judged once the keys are read, recomputed; the third round keeps
        # them per home and signer, recomputed; the fourth drops another member's records
        # once the list is read, recomputed; the fifth splits `_person` (its ground, the
        # sweep and the kept record's judgement) out of mandate.py, no reader's behaviour:
        # recomputed; its review remembers the reading of the carrier an entry fell in
        # (`_person_evicted`, follow.reading) instead of clearing on the unread-to-read
        # change, no reader's behaviour: recomputed
        # #1768 (0.134.0): the trust handler hands every record to removedkeys.py too, for bus_info alone; merged with
        # #1383: both sides, recomputed: the tags pass
        # #1768 (0.134.0): removedkeys.py names the mandate too: the tags pass again
        # #1768 merged with #1383's sixth round: both sides, recomputed: the tags pass
        # #1623 (0.134.0): natsbus states the machine record (`decode_machine`'s bound is
        # machine.whole now, and the module gained MACHINE_RENEW_SEC), which this walk reaches;
        # no reader of a bridge record changed: the tags pass again; its review (MAX 80, the invisible
        # characters, the removal record) moved the digest once more: the tags pass
        # merged dev 1c2b88f27 (#807's chain) into #1623: both sides above, recomputed: the tags pass
        # #1843 (0.134.0) merged with chain/0134-ad-hoc: both sides above, recomputed: the tags pass
        # #1843 (0.134.0): the marks file's ids with their hand-over time (`told_ids`), which this walk reaches; no
        # reader of a bridge record changed: the tags pass again
        # merged dev 17e94f200 (#1595, #1877) into #1623: both sides above, recomputed: the tags pass
        # #201 merged with dev 28ee6ab3c: both sides above, recomputed: the tags pass
        # merged PR #1884's head 05f6921c9 (dev 17e94f200) into #1400: both sides above, recomputed: the tags pass
        # #1400 review: `knownconsoles.address` split into helpers, the same outputs, which this walk reaches; no
        # reader of a bridge record changed: the tags pass again
        # merged dev 105998124 into feat/1878-graph-fullscreen: both sides above, recomputed: the tags pass
        # #1746 (0.134.0): config's `UNREAD` gained CB_MM_TYPING_SEC, the request kinds lost `dm` and natsbus its
        # relayed DM (RT-6.47), as far as this walk reaches them; no reader of a bridge record changed: the tags pass again
        # #1746: the relay subject's handler logs an older bridge's relayed DM as such (`_older_relay`), which this
        # walk reaches; no reader of a bridge record changed: the tags pass again
        # merged PR #1894's head 67aff9820 (dev f1c410c90, #1753, #1746) into #1383 and #1812: both sides above,
        # recomputed: the tags pass
        # #1768 merged with PR #1890's head d7b0756cb (dev, #1894): both sides above, recomputed: the tags pass
        # merged dev 0197136ad into #1643 (#1643's wish routing beside dev's `_anchor_record`): both sides above,
        # recomputed: the tags pass
        # #1906 (0.134.0): natsbus's card harness list gained `vibe`, which this walk reaches from
        # `decode_presence_card`; no reader of a bridge record changed: the tags pass again
        # merged fix/1906-vibe-harness into #1643: both sides above, recomputed: the tags pass
        # #1862 (ADR-047) merged with #1643: history_cache's reading window and the steering roles together
        # in the modules this walk reaches, and mandate's docstrings name no agent; no reader of a bridge
        # record changed: the tags pass again
        # A person's post waits for no read made for other posts: the walk reaches what that changed; no reader
        # of a bridge record changed: the tags pass again
        # 0.135.0 (#1908's neighbour, presence decode order): `_take_presence` decodes the body before it
        # notes the number, which this walk reaches through natsbus; no reader of a bridge record changed:
        # the tags pass, only the digest moves (from 8cde9b18…)
        # #1892 (the mandate splits A1-A3): `_judge`, `_signed` and `held`, which this walk reaches, moved into
        # their stage helpers; no reader of a bridge record changed: the tags pass again, only the digest moves
        # the `_check` split (moves only, the same guards in the same order): this walk reaches
        # `_check` through `requests.request`, `NatsBus` and `encode`, whose callees moved into
        # helpers, so only the digest moves; no reader of a bridge record changed: the tags pass again
        # #1892 (0.135.0): the history cache split into its helpers and the cold range that ended
        # as an error without a cursor is not kept, both in the modules this walk reaches through
        # history_cache; no reader of a bridge record changed: the tags pass again
        # #1892 (0.135.0): _set_status split into its helpers, which this walk reaches through
        # lease.py; no reader of a bridge record changed: the tags pass again
        # the 0.135.0 splits above together with those of _event_items and departed: recomputed with
        # the release tags fetched: the tags pass
        # the bus loops' waits with asyncio.timeout, which this walk reaches; no reader of a bridge
        # record changed: the tags pass again
        # #1881 (0.135.0): the walk reaches approvals, whose `_check_ask` gained the rule `other-ask`; the records
        # are unchanged and the tags read them as before, recomputed here: the tags pass
        # merged #1881 into chain/0135-console (dev b34bdfed2): both sides above, recomputed: the tags pass
        # #1881: `approvals.signer_of` (an approval's own signer, read without a check), which the walk reaches
        # from here; no reader of a bridge record changed: the tags pass again
        # merged chain/0135-answers into trial/0135-all: both sides above, recomputed: the tags pass
        # #1841 and #1335 on dev: host code the walk reaches changed; no reader of a bridge record did: the tags pass
        # merged chain/0135-jm53 into trial/0135-all: both sides above, recomputed: the tags pass
        "0f7afd9ffdd4e0b125323502a93cfca358299a016ed6b6ad3c1caf55ce4fd6ae",
    "attest.py pinned+verify_mode+verify_mandate+verify_debug+verify_crown":
        # #1016 (0.122.0): the walk reaches config, whose #815 grace ended; the tags pass again;
        # 0.125.0 (RT-6.55): config.check also checks the owner's fixed pin (`CB_OWNER_PIN*`), no reader of
        # a bridge record changed: the tags pass again; #828 (0.125.0): config's `UNREAD` and `INTERNAL`
        # changed (two dead names), no reader of a bridge record: the tags pass again; #1200 (0.130.0,
        # RT-6.57): config knows CB_HOOK_SESSION_ID and CB_WORKSPACE_KEY, no reader of a bridge record
        # changed: the tags pass again; #1130 (0.131.0): config's `UNREAD` gained CB_MM_CHANNEL_ID and
        # CB_MM_PROJECT_CHANNEL_ID, no reader of a bridge record changed: the tags pass again
        # #1326 (0.132.0, review): config's `UNREAD` gained CB_NATS_HOMES and compose's lobby is checked as
        # a channel name (`lobby_problem`), as far as this walk reaches them; no reader of a bridge record
        # changed: the tags pass again
        # #1867 (0.134.0): config's `UNREAD` gained CB_ASK_ROUTE (no ask mode); `verify_mode` stays for the
        # older hosts' rows, no reader of a bridge record changed: the tags pass again
        # #1746 (0.134.0): config's `UNREAD` gained CB_MM_TYPING_SEC, which this walk reaches; no reader of a
        # bridge record changed: the tags pass again
        "f5b04e1a5cb3a5ccdcf2540fd91880fede2f2c7011b5127a4203deabfaade4c1",
    "bridge_records/bot_record_gone.json":
        "6bd11c86d76fec0752f3ebad5def8b15e1291237492596c6f61bf4bcef234694",
    "bridge_records/bot_record_hash.json":
        "e4af3c086a3720450083068ddd3703dc939f167923245a6da71ec0772c7d7330",
    "bridge_records/bot_record_readable.json":
        "bb9d1fa75eac33310067b987f8036017f58bc4d9a8863157101f60c6ccec5f3c",
    "bridge_records/bridge_signal.json":
        "bbe4ca75d32e3e6e467e839738dcdc9584cf23c22acc4e82991253d282427924",
    "bridge_records/bridge_signal_prefix_pieces.json":
        "ed89d29e46945e2887eecb521a3b86cb94e7de8241ebaa574a7858be656a7b78",
    # #1841: a history answer with `agent_reactions`; its older readers' rows are
    # test_history_agent_reactions_older_hosts.py
    "bridge_records/history_agent_reactions.json":
        "a28e52506205ea8efa27ea4a13c16e8722a6a46e7338fd60f1134697e3f1c437",
    "bridge_records/goal_record.json":
        "b13bcd08329ad449dbb7589c88bfaeec94a92012b26b7069ca8c66d844fed368",
    # ADR-046: the history answer's result with `copies` and `notes`; its rows are test_history_answer_older_hosts.py's
    "bridge_records/history_answer_copies.json":
        "ee2694668796bd60988a76f97029207f10d220f6ee142fe33e00db0d4fad731a",
    "bridge_records/mirror_refused.json":
        "ff8360c67bd76aec5d7e5eeece5bc964cb81564537e1a4776ae4c43c9192581f",
    "bridge_records/person_post.json":
        "6059db395e977061ebca4dc40cfc0289b0ecbf554c0d447a9f5eb7d445f14acb",
    "bridge_records/person_reaction.json":
        "d3cf4ca7ab59ed4a843b9538a595ee4f07378dd9c7f985f3fadb10d6b6b032af",
    "bridge_records/request_answer.json":
        "6be097053ee55454ef0ad8c9463d4bf7cda5c346017395541bf7fd3abdec51d6",
    "bridge_records/request_answer_error.json":
        "1cfe70f09fa52ad862e7276d36e4a26e8de88fa5f26c8b356c8fd2e8777f5f15",
    "bridge-crown.jws":
        "54a076e9e67102d7e9231845d282e0be6205f22e1d80827c1263eeb82e4cab05",
    "bridge-debug.jws":
        "b397bbb449ad0afd791e5f1948926c9a369358f916ec0fcbf8b488db142a8f92",
    "bridge-mandate.jws":
        "146b49c19ce2189911515d6b787655cd37a7f53e25911510988e8871f5367af1",
    "bridge-mode.jws":
        "a86f2b401edbc9dc97c0858b9672304ee54d5b95253857728f3ff7a5e2676369",
}
TEST = "tests/test_bridge_records_older_hosts.py"

# The fixtures' made-up names and fixed clock (the Go tests' own).
AGENT = "q7k2m9x4p3r5t6v2w3y4z5a6b"
BOT = "bot0000000000000000000000a"
OWNER_ACCOUNT = "acc0000000000000000000000a"
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
EXP = NOW + 180
# test_bridge_records.py's key and ids for the signed records.
PUBLIC = "A6EHv_POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg"
CHANNEL = "c0000000000000000000000000"
HOME = "c1111111111111111111111111"


def _digests() -> dict[str, str]:
    """The readers' scoped digests and each fixture's whole one, as they are now."""
    out = {f"{mod}.py {'+'.join(names)}": reader_digest(SRC, mod, names) for mod, names in READERS.items()}
    out.update({f"bridge_records/{p.name}": file_digest(p) for p in sorted(RECORDS.glob("*.json"))})
    out.update({name: file_digest(TESTDATA / name) for name in JWS})
    return out


def _readers(host: str, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, ModuleType], bool]:
    """The host's modules, and whether they are a tag's own code."""
    if host == "today":
        return dict(TODAY), False
    return older(host, TODAY, PROVEN, _digests, monkeypatch, TEST)


def _raw(name: str) -> bytes:
    return (RECORDS / name).read_bytes().strip()


def _obj(name: str) -> Any:
    return json.loads(_raw(name))


# --- the bot record (RT-6.44 step 3) --------------------------------------------------

@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_the_bot_record_under_the_hash_name(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bot under `<prefix><NATS name>`, as every bridge before #413 made it."""
    mods, from_tag = _readers(host, monkeypatch)
    rec = mods["natsbus"].decode_bot_record(_raw("bot_record_hash.json"), AGENT)
    assert (rec.agent, rec.bot, rec.username, rec.owner_account, rec.exp) == (
        AGENT, BOT, "ab-" + AGENT, OWNER_ACCOUNT, float(EXP))
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", HOSTS)
def test_the_readable_bot_record_is_refused_by_0_108_and_read_since_0_109(
        host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """#566: the bot under its readable name `<prefix><owner>-<short>` (#413), as a
    bridge makes it from 0.109.0 on. 0.109.0 and today check only the username's
    shape and read it. 0.108.0 requires `username` to be the prefix plus the agent's
    NATS name and refuses the record: "username is not a prefix plus the agent".

    That refusal is the documented, expected outcome (the `Needs:` line of 0.110.0's
    CHANGELOG entry: hosts on 0.109.0 before such a bridge); if 0.108.0's reader ever
    reads it, this row fails. What a 0.108.0 host loses with it: no link from the bot
    to the agent, so the agent's posts carry no `shown_as`, and `@<prefix><name>` and a
    DM to that name do not resolve. What it keeps: the owner is still read from the
    attest record, and the agent's posts still count. An `owner: unknown` post is not
    this: it comes from a dropped NATS link or an unreadable owner record."""
    mods, from_tag = _readers(host, monkeypatch)
    nb = mods["natsbus"]
    if host == "v0.108.0":
        if from_tag:
            with pytest.raises(nb.MessageError, match="^username is not a prefix plus the agent$"):
                nb.decode_bot_record(_raw("bot_record_readable.json"), AGENT)
        # without the tags, PROVEN stands for the last run that showed the refusal:
        # the tag's reader is fixed, and the fixture is unchanged since
    else:
        rec = nb.decode_bot_record(_raw("bot_record_readable.json"), AGENT)
        assert (rec.agent, rec.bot, rec.username, rec.owner_account, rec.exp) == (
            AGENT, BOT, "ab-alice-q7k2", OWNER_ACCOUNT, float(EXP))
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_the_record_of_a_bot_that_is_gone(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    mods, from_tag = _readers(host, monkeypatch)
    rec = mods["natsbus"].decode_bot_record(_raw("bot_record_gone.json"), AGENT)
    assert (rec.agent, rec.bot, rec.username, rec.owner_account, rec.exp) == (AGENT, None, None, None, float(EXP))
    check_proven(from_tag, _digests, PROVEN)


# --- the bridge's signal (RT-6.42 step 7) --------------------------------------------

@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("name, prefix, pieces", [
    ("bridge_signal.json", "", frozenset({6, 7})),
    ("bridge_signal_prefix_pieces.json", "ab-", frozenset({6, 7, 8, 10, 13, 14, 15})),
])
def test_every_host_reads_the_bridge_signal(host: str, name: str, prefix: str, pieces: frozenset[int],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """Without `bot_prefix` and with it (the agents' own bots); `pieces` 6 and 7 are
    always named since ADR-032. The second is what a wired bridge writes since 0.133.0, piece 14
    (#1380, from 0.132.0), 13 (a thread read by its bus id, #1629) and 15 (the agent's reply to a
    person's DM, RT-6.67 step 11) among them: an older host reads the signal whole and has no use
    for those numbers."""
    mods, from_tag = _readers(host, monkeypatch)
    assert mods["natsbus"].decode_bridge_signal_pieces(_raw(name), "home") == (float(EXP), prefix, pieces)
    check_proven(from_tag, _digests, PROVEN)


# --- a person's post and reaction (RT-6.42 step 2) ------------------------------------

@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_a_person_s_post_and_reaction(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A permission prompt's answer is the same body (permission/poll.go writes it
    with EncodePost and EncodeReaction), so these rows cover it too."""
    mods, from_tag = _readers(host, monkeypatch)
    post = mods["natsbus"].decode_person(_raw("person_post.json"))
    assert (post.kind, post.mm, post.name, post.text, post.mm_root, post.root, post.file_count, post.files,
            post.cut) == ("post", "pst0000000000000000000000a", "alice", "Ship it once the rows are green.",
                          "pst0000000000000000000000r", 41, 2, (), False)
    reaction = mods["natsbus"].decode_person(_raw("person_reaction.json"))
    assert (reaction.kind, reaction.mm, reaction.name, reaction.emoji, reaction.ref) == (
        "reaction", "pst0000000000000000000000r", "alice", "white_check_mark", 41)
    check_proven(from_tag, _digests, PROVEN)


PEOPLE = {
    "hu": ("decode_person", {"v": 1, "kind": "reaction", "mm": "pst0000000000000000000000r", "name": "alice", "emoji": "+1", "ref": 41}),
    "ans": ("decode_console_answer", {"v": 1, "kind": "answer", "ask": 41, "choice": "go", "card": "0" * 64, "name": "alice"}),
}


@pytest.mark.parametrize("host", (*HOSTS, "v0.131.0", "v0.132.0"))
@pytest.mark.parametrize("lane", PEOPLE)
def test_a_kind_a_host_does_not_know_ends_a_yes(host: str, lane: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.65 step 4: no host reads a kind of event it does not know, whatever else the body holds, and today's lets an
    earlier yes of its person lapse then. So a new kind goes onto a subject of its own, or `Needs:` names the host."""
    mods, from_tag = _readers(host, monkeypatch)
    nb, (reader, known) = mods["natsbus"], PEOPLE[lane]
    if lane == "ans" and from_tag and host in OLDER_HOSTS:
        assert not hasattr(nb, reader)  # they read no `<bus>.ans`
    else:
        body = json.dumps(known | {"kind": "of a later release"}).encode()
        getattr(nb, reader)(json.dumps(known).encode())
        with pytest.raises(nb.MessageError, match="unknown kind"):
            getattr(nb, reader)(body)
    if host == "today":
        ack = natsbus.parse_ack("$JS.ACK.BUS.a_hu_home.1.62.1.1800000000000000000.0")
        assert ack is not None
        got = natsbus._backlog_item(natsbus._Delivery("home", "hu.home", "alice", ack, body, lane == "ans"))
        assert (got.kind, got.anchor) == (backlog.UNREAD, "alice")
    check_proven(from_tag, _digests, PROVEN)


# --- a person's direct message to an agent (RT-6.67, #1756) ---------------------------
# The hosts released before it: they read the lane for a permission prompt's answers alone.
BEFORE_PERSON_DM = (*HOSTS, "v0.131.0", "v0.132.0")


@pytest.mark.parametrize("host", BEFORE_PERSON_DM)
def test_every_host_reads_a_signal_that_names_piece_15(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.67 step 11: a bridge that sends an agent's reply into a person's DM names piece 15. A released host
    reads that signal whole, people over NATS as before, and has no use for the number."""
    mods, from_tag = _readers(host, monkeypatch)
    body = _raw("bridge_signal_prefix_pieces.json")  # the bridge's own fixture names piece 15 (bridgerecords_test.go)
    assert 15 in json.loads(body)["pieces"]
    assert mods["natsbus"].decode_bridge_signal_pieces(body, "home") == (
        float(EXP), "ab-", frozenset({6, 7, 8, 10, 13, 14, 15}))
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", BEFORE_PERSON_DM)
@pytest.mark.parametrize("text, extra", [
    ("Please look at the build.", {"files": 0}),
    ("See the two files.", {"files": ["fil0000000000000000000000a", "fil0000000000000000000000b"]}),
    ("A long one", {"files": 0, "cut": True}),
    ("and the tests too", {"files": 0, "mm_root": "pst0000000000000000000000r"}),
])
def test_a_released_host_drops_a_persons_dm_that_is_no_prompts_answer(
        host: str, text: str, extra: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.67 step 9: what the bridge now carries on `<bus>.hu.dm.<agent>.<anchor>` is the body a prompt's answer
    has. A released host hands it to its permission relay alone, which takes `yes <id>` and `no <id>`: this text is
    none, so it approves nothing and reaches no agent (or the body is refused whole and the cursor passes it).
    Today's host makes the `dm` event of it (test_person_dm.py)."""
    mods, from_tag = _readers(host, monkeypatch)
    nb = mods["natsbus"]
    body = json.dumps({"v": 1, "kind": "post", "text": text, "name": "alice",
                       "mm": "pst0000000000000000000000a"} | extra).encode()
    try:
        post = nb.decode_person(body)
    except nb.MessageError:
        assert host != "today"  # dropped as malformed
    else:
        assert (post.kind, post.text) == ("post", text)
        source = tag_source(host, "permission") if from_tag else None
        parse = load(host, "permission", source, monkeypatch).parse if source else permission.parse
        assert parse(post.text) is None  # the relay's "not a verdict": nothing more happens
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_a_presence_that_states_the_posts(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1644, RT-6.37 step 6: `posts` and `post_curve` are two more keys of the presence's card; a released host
    reads its status and the rest of the card as before."""
    card = natsbus.PresenceCard(harness="pi", task="t", asks=2, last_post=1763980700, posts=37,
                                post_curve="0000120z0001")
    body = natsbus.encode_presence("online", "", card=card, dm=True)
    assert {"posts", "post_curve"} <= set(json.loads(body))
    mods, from_tag = _readers(host, monkeypatch)
    nb = mods["natsbus"]
    read = nb.decode_presence_card(body)
    assert (nb.decode_presence(body), nb.decode_presence_dm(body)) == ("online", True)
    assert (read.harness, read.task, read.asks, read.last_post) == ("pi", "t", 2, 1763980700)
    if from_tag:
        assert not hasattr(read, "posts")
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", BEFORE_PERSON_DM)
def test_every_host_reads_a_presence_that_states_person_dm(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.67 step 9: `person_dm` is one more key of the presence; a released host reads the card as before."""
    mods, from_tag = _readers(host, monkeypatch)
    nb = mods["natsbus"]
    body = natsbus.encode_presence("online", "", dm=True, dm_lane=True, person_dm=True)
    assert json.loads(body)["person_dm"] is True
    card = nb.decode_presence_card(body)
    assert nb.decode_presence(body) == "online"
    assert card == nb.decode_presence_card(natsbus.encode_presence("online", "", dm=True, dm_lane=True))
    check_proven(from_tag, _digests, PROVEN)


# --- the report of a refused post (RT-6.47 step 13, #1354) ----------------------------

@pytest.mark.parametrize("host", HOSTS)
async def test_an_older_host_drops_the_refusal_report_and_moves_past_it(
        host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The report shares the forwarded DM's subject with `v` 2. An older host drops it as
    malformed and its DM cursor passes it, so no reconnect brings it again; one from 0.133.0 on reads it."""
    mods, from_tag = _readers(host, monkeypatch)
    nb = mods["natsbus"]
    if host == "today":
        got = nb.decode_refusal(_raw("mirror_refused.json"))
        assert (got.post_id, got.why) == ("n1:home:9", "too_large")
    elif from_tag and host == "v0.133.0":
        got = nb.decode_relay_or_refusal(_raw("mirror_refused.json"), BOT, "@dm", 7, float(NOW))
        assert (got.post_id, got.why) == ("n1:home:9", "too_large")
    elif from_tag:
        with pytest.raises(nb.MessageError, match="^unknown version$"):
            nb.decode_relay(_raw("mirror_refused.json"), BOT, "@dm", 7, float(NOW))
        handed: list[int] = []
        read: list[Any] = []
        bus = SimpleNamespace(_stale=set(), _last_seq={}, _gap=lambda *_: None, _stream_reset=lambda *_: None,
                              on_relay_dm=read.append, _handed=lambda _w, seq, _at: handed.append(seq))
        await nb.NatsBus._on_relay_dm_deliver(bus, ["bus", "relay", "dm", AGENT, BOT],
                                              SimpleNamespace(time=float(NOW), stream_seq=7, consumer_seq=1),
                                              _raw("mirror_refused.json"), False)
        assert handed == [7] and read == []
    check_proven(from_tag, _digests, PROVEN)


# --- the goal record (RT-6.46) ----------------------------------------------------------

@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_the_goal_record(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    mods, from_tag = _readers(host, monkeypatch)
    rec = mods["natsbus"].decode_goal(_raw("goal_record.json"))
    assert rec == _obj("goal_record.json")
    assert (rec["home"], rec["by"], rec["at"]) == ("home", AGENT, "2027-01-15T08:00:00Z")
    assert [g["id"] for g in rec["goals"]] == ["release-0-110"]
    check_proven(from_tag, _digests, PROVEN)


# --- a request's answer (RT-6.42 step 11) ---------------------------------------------

@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_the_request_answers(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A result, and an error with its code."""
    mods, from_tag = _readers(host, monkeypatch)
    rq = mods["requests"]
    answer = rq._decode_answer(_raw("request_answer.json"), "abcdef0123456789", "history")
    assert answer == _obj("request_answer.json")
    assert answer["result"] == {"messages": [{"id": "pst0000000000000000000000a", "text": "Ship it."}]}
    with pytest.raises(rq.RequestError) as err:
        rq._decode_answer(_raw("request_answer_error.json"), "abcdef0123456789", "history")
    assert (str(err.value), err.value.code) == ("history: not this channel", "not_this_channel")
    check_proven(from_tag, _digests, PROVEN)


# --- the signed records (#151 step 3) -----------------------------------------------------

def _jws(name: str) -> str:
    return (TESTDATA / name).read_text(encoding="ascii").strip()


@pytest.mark.parametrize("host", HOSTS)
def test_the_signed_settings_are_read_since_0_115_and_the_crown_by_every_host(
        host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mode, mandate, debug and crown records test_bridge_records.py checks in
    full, verified by each host's own `attest.verify_*`.

    Since 0.115.0 the bridge signs the mode, mandate and debug records from the
    settings a home's owner made in the console (ADR-029), naming the setter as a
    person over the bus, `set_by_id` `hu:<anchor>`. Today's host reads them; 0.108.0
    and 0.109.0 take `set_by_id` for a Mattermost id only and refuse them as "bad
    claims". That refusal is the documented, expected outcome (0.115.0's `Needs:`
    line: hosts on 0.115.0 for the console's settings); if an older reader ever reads
    them, this row fails. What such a host loses: the console's settings, so its
    sessions ask directly, follow no mandate and show no debug notes, as with no
    record at all. The crown record names no setter, and every host reads it."""
    mods, from_tag = _readers(host, monkeypatch)
    at = mods["attest"]
    keys = at.pinned(PUBLIC)
    mode = at.verify_mode(_jws("bridge-mode.jws"), keys, channel_id=CHANNEL, now=NOW)
    mandate = at.verify_mandate(_jws("bridge-mandate.jws"), keys, channel_id=CHANNEL, now=NOW)
    debug = at.verify_debug(_jws("bridge-debug.jws"), keys, channel_id=CHANNEL, now=NOW)
    if host in ("today", "v0.133.0"):
        rec, why = mode
        assert why == "" and rec is not None and (rec.mode, rec.set_by_id) == ("coordinator", "hu:dembaca")
        rec, why = mandate
        assert why == "" and rec is not None and (rec.home, rec.until, rec.note) == (HOME, "2027-01-20", "ship it")
        rec, why = debug
        assert why == "" and rec is not None and rec.categories == ("wake", "props")
    elif from_tag:
        assert mode == mandate == debug == (None, "bad claims")
    # without the tags, PROVEN stands for the last run that showed the refusal
    rec, why = at.verify_crown(_jws("bridge-crown.jws"), keys, channel_id=HOME, now=NOW)
    assert why == "" and rec is not None
    assert [c.name for c in rec.candidates][:2] == ["agent-x", "agent-a"] and rec.candidates[0].owner == "carol"
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_a_renewal_claim_as_a_claim_that_moves_behind(
        host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 1 (0.131.0): a renewal keeps its place only where it is read as one. A host
    before 0.131.0 reads the same bytes as a plain claim (no take, no `to`; `since` ignored), which
    moves behind in its own order, so a renewal goes out only when every claimant of the home runs
    0.131.0 or newer (`NatsPort._renews_everywhere`): the two orders then never differ."""
    mods, from_tag = _readers(host, monkeypatch)
    nb = mods["natsbus"]
    assert nb.decode_claim(natsbus.encode_claim(since=1_800_000_000.0)) == (False, "")
    assert nb.decode_claim(natsbus.encode_claim(True, "agent-x", 1_800_000_000.0)) == (True, "agent-x")
    check_proven(from_tag, _digests, PROVEN)
