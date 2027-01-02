"""A home that runs over NATS (RT-6.36, ADR-014 points 3 and 16).

`NatsPort` is the chat port of a session with a home over NATS (ADR-032): it wraps a
`natsbus.NatsBus`, holds no Mattermost bot and makes no Mattermost call; what Mattermost once
answered for the session is answered from NATS state (the channel record, the bridge's bot records,
the login service's attestations) or refused with a text. The agents' posts, threads and reactions go
over NATS, and so do the roster and presence (RT-6.37), DMs between agents (RT-6.36 step 7), trust
(RT-6.41) and asks for people (RT-6.11); people see the agents' posts in Mattermost only through the
bridge's copies (RT-6.44), and their posts and reactions arrive over NATS from the bridge (see "People
over NATS" below). The agents' tools do not change. The crown of the
home is the claim order on the NATS bus, its status on Mattermost only the mirror
(crown_view, claim: RT-6.38). An agent's text goes out as people will read it in the
bridge's copy: links.send's misleading-link guard and table fix (RT-6.15, #599, for_people).

Ids. A channel keeps its Mattermost id and name. A post that went over NATS has an
opaque id `n1:<channel name>:<stream sequence>` (ids.NATS_POST): it never has the
26 characters of a Mattermost id, so the two cannot be taken for each other, and
the channel and the sequence a reply or reaction needs are in it. Its author
(Post.user_id) is the sender's agent name, the last token of the subject (it holds
a "-": no Mattermost user id does); the bot's own posts carry the bot's own
Mattermost id, so the inbox, ownpost and unanswered know them as they do now.
Post.create_at is the server's time in ms. The server tells nothing back for a
publish: `post` waits for the post's own copy from the stream (its echo) to know
the id, and raises when none comes.

What goes over NATS, in a NATS home's channel: every post, but the ask for a human
(kind ask) and a post with files, which are for people and go to Mattermost. With plan B
piece 6 on in the home (always on (ADR-032), RT-6.11) the ask goes over NATS too, its card,
alternatives and mentioned username as the flat props `ask_card`, `ask_answers` and `ask_to`
(ask_wire), and the bridge posts it for people with that one mention; its reminders carry
`ask_to` alike, and people's answers come back as their events (RT-6.42). With plan B
piece 7 on in a channel (always on (ADR-032), RT-6.42 step 13) a reply in a person's
Mattermost thread and a reaction on a Mattermost post go over NATS too, naming the post by its
Mattermost id (`mm_root`, `mm_ref`), only while the bridge's fresh signal names piece 7; the
bridge checks the post is in that channel and writes the reply or reaction there. The
bus's own props (`a2a`) travel as flat keys `<CB_PROPS_PREFIX>a2a_<key>`, the
agent's own `<CB_PROPS_PREFIX>…` props as they are; the agent card and anything
else are not sent with a post. The card's harness, model, task, branch and open asks
ride the agent's presence instead (`card_source`, RT-6.37), for the operator console;
the open asks go as one record on `<presence>.ask.<home>.<name>` (`ask_source`), each open
ask's full card on `<askcards>.<home>.<name>.<seq>` (`publish_cards`, #667 part 2), and each
STATS part on `<stats>.<name>` (`publish_stats`), RT-6.43.

Memory. What arrives is kept per channel, at most `memory` posts (the lowest stream
sequence goes first); `thread` (of a NATS root) and `reactions` read it;
`channel_posts`, `list_recent` and `posts_after` of a home merge it with what
Mattermost has in that channel (a person's post, an ask, a BYE), sorted by time, and
`member_channels` gives a home's newest NATS post beside Mattermost's. What came while the
session was away comes back over the bus at its next connection (`since`); what fell
out of the memory does not. A reply whose root is a post
of another channel is dropped; one whose root is not in the memory keeps that root's id in
its own channel (RT-6.22 step 7, #430), so it stays in its thread; a
reaction to a post not known is ignored. Reactions are kept by (post, emoji,
sender); an unreaction removes the reaction of its own sender only. An agent's reaction on
a person's post (a Mattermost id) is kept the same way per channel, at most MM_REACTS_MAX
posts (MM_REACTS_PER_SENDER of them with one sender's) for MM_REACTS_SEC, and shown beside the bridge's
history, whose `reactions` have no bot's (#845, RT-6.62 step 7); a restart forgets them, and the history's
`agent_reactions` then still name the 👀 (#1841, RT-6.42 step 11).

The bridge's copies (RT-6.36 step 4). The central bridge (services/bridge) mirrors every
NATS post and reaction of the home into its Mattermost channel with one bot, which
CB_MM_BRIDGE_BOT names, or under each agent's own bot `<bot prefix><NATS agent name>`, the
prefix named by the bridge's signal for the home (`bridge_prefix`, RT-6.42 step 7). This
session has those posts from NATS already, so in its NATS home it drops the copies from
Mattermost: from the events (`skip`) and from the merged reads (channel_posts,
list_recent, posts_after; there only a copy of a NATS post the session has). A copy is a
post with `<prefix>nats_id` naming a post of this home AND either by the bridge bot, or by
the bot account named the bot prefix plus the NATS sender of that very post (the session
has the post; while it does not, the copy is kept). A reaction is a copy when it is the
bridge bot's or that of a bot named the bot prefix plus a NATS sender of the home's posts
or reactions the session has (they react only on their copies; a reaction has no props to
check). Anyone else's post with that prop is kept: a forged prop hides nobody, and an agent
bot's copy hides only that agent's own post. Only in the session's NATS home: in any other channel, and for a session that
reads the home on Mattermost alone, the copy is the only one. `thread` of a Mattermost root
keeps them: a person's reply to a copy is read with it, and nothing there is twice.

Owner (RT-6.37). A NATS sender's owner is the one its presence subject names
(`<presence>.<owner>.<name>`), which the login service pins by the credential's one
presence permission, as it pins the sender (natsbus.owner_of_token); `agent_owner`
says it, and "" while there is none, so such a sender is foreign for every
session that splits peers from foreign agents (its TASK is a request, owners.py). Its
trusted list is empty: only its owner counts. Its presence is the NATS one, fresh by
the server's clock. Its crown flag (`a2a_crown`) is dropped: the crown over NATS comes
from the claims, later.

Trust. Nothing an agent sends over NATS is from a human or an approval (a person's event
comes on `<bus>.hu`, below). The post carries the
sender's agent name as author, which is no trusted human's id (the trusted ids are
Mattermost's), no owner's and no mandate holder's; an author without a "-" in its
name is dropped. Text and props claim nothing: the server never reads them for
trust (gate.py, mandate.py, owners.py go by the author's id).

People over NATS (RT-6.42). The central bridge carries people's posts and reactions in a
bound channel on `<bus>.hu.<channel>.<anchor>` (natsbus.PersonEvent). Per channel the home,
each guest and the lobby, while a fresh signal of the bridge names it (`people_switched`),
this session takes that channel's people from NATS only and drops Mattermost's events of
people there (`skip`: a post or reaction by an account that is no bot, not a webhook or
system post); without one it reads them on Mattermost as before, and NATS's are dropped.
When the signal runs out, Mattermost is read from the channel's last people event on
(`check_people`). With plan B piece 11 on for the channel (always on (ADR-032), RT-6.42
step 12) nothing of its people is read on Mattermost, whatever the signal: no catch-up, and
Mattermost's events of people there are dropped as while switched; without a fresh signal its
people are not heard until the bridge carries the channel again, and bus_info says so
(`people_unheard`). Both sides may deliver one event at a switch: a key held for an hour
drops the second (a post's Mattermost id; a reaction's id, emoji, sender and kind, cleared
by the opposite kind; on Mattermost's side the sender is the account's anchor by the login
service's record). A person's post keeps its Mattermost id (`mm`), so replies and reactions
go to Mattermost as before; its root is the NATS post its `root` names when that is in the
memory, else `mm_root`. Its author is `hu:<anchor>` (person_id; `hu:-` for every account
bound to nobody), never a Mattermost account or an agent: trusted when the anchor is one of
the session's own attested trusted anchors (trusted_humans adds them), and an approval only
with a fresh approver record besides (may_approve); with plan B piece 4 on, the trusted anchor
alone approves, as the bridge carried the post under it only for an account whose binding the
login service proved (RT-6.41 step 6, #266). Direct messages and other bots stay on
Mattermost.

A NATS home that cannot start (no login, a NameMismatch) is reported in the log and
every send raises: it never falls back to Mattermost. A start that fails for a
reason that may pass (the server not reachable, the login or Mattermost not ready) is
tried again with backoff. A NATS error is logged and its side opens again when the bus is back.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import heapq
import hmac
import json
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import datetime, timezone
from functools import partial
from types import MappingProxyType
from typing import Any, NamedTuple, NoReturn, Protocol, TypeGuard, cast

from . import (
    a2a,
    askhint,
    askrefused,
    askstate,
    asks,
    backlog,
    comeback,
    files,
    foreign_answers,
    handover,
    history_cache,
    hostsettings,
    outage,
    identity,
    latepost,
    lease,
    links,
    login_notice,
    natsbus,
    ownpost,
    natsfiles,
    owners,
    permission,
    persondm,
    promptoffer,
    questions,
    records,
    refusals,
    release,
    approvals,
    session_file,
    signedobj,
    startstage,
    stats,
    tasks,
    trust,
    unread,
    watermark,
)
from . import requests as bridge_requests
from .buserror import BusError, BusRuntimeError
from .events import ChatEvent, EventStream, MembershipEvent, PostEvent, ReactionEvent, RemarkEvent
from .ids import _ID, MIRROR_PROP, NATS_POST, dm_seq
from .natsbus import is_nats_user as is_nats_user  # natsbus's since #599, as before here too
from .model import BusNotFound, Channel, ChannelUser, FileInfo, Mark, Me, Post, Reaction, Refused, Thread, UnreadChannel
from .natsbus import (
    BOT_RE,
    DM_SINCE,
    Attestation,
    Event,
    NameMismatch,
    NatsBus,
    NatsBusError,
    NatsSettings,
    clean_why,
    closed_text,
)
from .port import AttestedCircle

log = logging.getLogger(__name__)

DEFAULT_MEMORY = 2000  # posts kept per channel
MAX_REACTIONS = 64  # distinct (emoji, sender) per post
MAX_DM_RECEIPTS = 256  # direct messages whose receipts the sender keeps (_dm_reacts), the oldest forgotten
MAX_QUEUE = 10_000  # events a subscriber or a merged stream holds
MAX_UNHEARD_PEOPLE = 200  # a person's events kept while no inbox listens (#450)
UNHEARD_PEOPLE_MS = 24 * 3600 * 1000  # and handed over at most a day after them
MAX_UNHEARD_DMS = 1000  # direct messages kept while no inbox listens (RT-6.36 step 7)
START_RETRY_SEC = 1.0  # first wait of a start that failed; doubles up to START_RETRY_MAX_SEC
START_RETRY_MAX_SEC = 30.0
RENEW_KEEPS_PLACE = (0, 131, 0)  # the first release that reads a renewal as keeping its place (RT-6.38 step 1)
SENDER_WAIT_SEC = 5.0  # how long a judgement waits for a sender not read yet (#1420)
SENDER_GRACE_SEC = 0.5  # how long after `synced` an unread sender is still waited for
CLAIM_ECHO_SEC = 2.0  # how long a claim waits for its own copy (RT-6.38)
ECHO_WAIT_SEC = 10.0  # how long a send waits for its own copy from the stream
_NOTE = "a2a_"  # after the props prefix: the bus's own note, flat
_NONCE = "nats_nonce"  # after the props prefix: tells a post its own copy
_ROOT = "nats_root"  # after the props prefix: the NATS post a Mattermost post answers
_NATS_ID = MIRROR_PROP  # after the props prefix: the NATS post the bridge's copy mirrors (RT-6.36 step 4)
_A2A_KIND = "a2a_kind"  # after the props prefix: the kind of the NATS post a bridge's copy mirrors (a2a.BRIDGE_KEYS)
_OWN = "@own"  # `NatsPort._copy_sender`: the copy stands under this session's own bot (no NATS name has an @)
# Plan B piece 6 (RT-6.11): an ask over NATS carries its card, its alternatives and the one person it
# mentions as flat props after the props prefix; the bridge posts the card and keeps that one mention.
_ASK_CARD = "ask_card"  # the ask's attachments (its card, a debug card after it) as JSON text
_DEBUG_CARD = "debug_card"  # a post's debug card (RT-6.31 step 5), when it is no ask, as JSON text
_ASK_SIGNED = "ask_signed"  # "1": only a signed answer releases the ask (#1312); the bridge adds a console line
# The held post a host's ask is about (RT-6.63 step 6): the bridge links it, where the card has it as code. Never
# a DM's id.
_ASK_REQUEST = "ask_request"
_REQUEST_ID = re.compile(r"n1:[a-z0-9][a-z0-9_-]{0,63}:[0-9]{1,18}|[a-z0-9]{26}")
_ASK_ANSWERS = "ask_answers"  # the alternatives by position as JSON text (props.ask_answers)
_ASK_TO = "ask_to"  # the username the ask or its reminder mentions first: the one mention kept
_MENTION_HEAD = re.compile(r"@([A-Za-z0-9._-]+)")
MAX_SEEN_BOTS = 1000  # bot -> agent links once read from fresh records, for task rows only (bot_agents); the oldest forgotten
BRIDGE_TTL_SEC = 300.0  # how long "CB_MM_BRIDGE_BOT is no bot account" holds before it is read again
GAP_NOTE_SEC = 86400.0  # how long bus_info names posts that may be missing after a restart (RT-6.35 step 3a)
COPY_READ_CAP = 1000  # Mattermost's most posts in one read after a time: a read this long may be cut
COPY_SETTLE_SEC = 5.0  # a copy younger than this is not passed by the count (a replica may lag)
COPY_WORDS_MAX = 4096  # the bridge's words on its own posts a port keeps (ADR-046): the oldest goes first
ASK_AT_SLACK_SEC = 2.0  # an open ask's time against its post's in the memory (plan B piece 6)
ASK_PIECE = 6  # plan B's piece of asks to humans and their answers (RT-6.11 step 7)
REPLY_PIECE = 7  # plan B's piece of replies and reactions to a person's post (RT-6.42 step 13)
FILES_PIECE = 8  # plan B's piece of files over the bridge (RT-6.23, RT-6.33)
MM_WHERE_MAX = 10_000  # Mattermost posts whose channel the session remembers (plan B piece 7)
MM_REACTORS_MAX = 1000  # senders per channel of reactions on Mattermost posts (plan B piece 7)
MM_REACTS_MAX = 2000  # Mattermost posts whose agents' reactions the session keeps for its reads (_mm_reacts)
MM_REACTS_SEC = 86_400  # how long such a post's reactions are kept after its newest one (the watch's day)
MM_REACTS_PER_SENDER = 250  # of those posts, at most this many with one sender's reactions: its oldest go first
PERSON = "hu:"  # the author id of a person over NATS: PERSON + anchor (RT-6.42)
PEOPLE_KEY_SEC = 3600.0  # how long a person's event key drops its repeat (RT-6.42 step 9)
PEOPLE_KEYS_MAX = 100_000  # keys held at most; the oldest go first
PEOPLE_CHECK_SEC = 10.0  # how often the bridge's signals are looked at (RT-6.42 step 9)
UNAPPROVED_SEC = 86400.0  # how long the reads remember an event without approver: an ask's 24 h
PEOPLE_MARGIN_MS = 60_000  # the catch-up on Mattermost reads this much before the last people event
PERMISSION_PIECE = 10  # plan B's piece of permission prompts by DM over the bridge (RT-6.13 step 7)
SIGNED_PROMPT_PIECE = 14  # and of prompts the console shows whole and answers (RT-6.13 step 11, #1380)
# #1629: the bridge's history reads a thread by its bus id (RT-6.42 step 11, named in step 7's
# signal). 13's plan B meaning, a switch per channel (RT-6.39 step 5), no longer applies; hosts
# before 0.133.0 pass it over.
BUS_THREAD_PIECE = 13
_NOT_HELD = "the post or its thread's root is not in this session's NATS memory"
# People's history through the bridge (plan B piece 5b, RT-6.42 step 11): the bridge answers
# the oldest `limit` posts from `since` on, so a read of the newest posts asks for a full page
# and walks forward with `next` while `more`.
HISTORY_LIMIT = 200  # the bridge's most posts one answer part carries (history.MaxPosts)
HISTORY_PAGES = 5  # how many pages one read walks at most
LIST_RECENT_SEC = 40.0  # one `list_recent` read ends within this, with what it has (RT-6.2 step 1)
HISTORY_MAX_AGE_MS = 14 * 24 * 60 * 60 * 1000  # the bridge reads back 14 days at most
HISTORY_MARGIN_MS = 60_000  # inside that bound, so the bridge's clock never refuses the first read
# A whole window (posts_after: the task and roster reads) is read newest first, one Mattermost
# page per request (#457); an older bridge refuses the key, and the read walks forward as before
# until it is asked again after HISTORY_NEWEST_RETRY_SEC.
HISTORY_NEWEST_RETRY_SEC = 3600.0
HISTORY_BUSY_RETRY_SEC = 0.5  # a `busy` history answer within a deadline is asked again this often (#1862)
# An older bridge's strict decode refuses the key: Go's `json: unknown field "newest"`, matched
# by its two parts so a rewording of either side of the message still falls back.
_NO_NEWEST = ("unknown field", '"newest"')
REPLAY_TRIES = 3  # how often the replay of one outage is asked of the bridge at most (RT-6.42 step 12)
REPLAY_SEEN_MAX = 5000  # people's events the replay remembers by count, not time (RT-6.42 step 12)
MM_CHANNEL_MAX = 10_000  # Mattermost post ids whose channel is kept for thread and reactions


def _clock_of(server_time: float, now: float) -> str:
    """A server time as `09:41Z` for what an answer says of an agent that is gone (RT-6.36 step 7):
    `2026-12-24 09:41Z` when it is more than 12 hours before `now` or of another UTC day."""
    seen = datetime.fromtimestamp(server_time, timezone.utc)
    today = datetime.fromtimestamp(now, timezone.utc)
    dated = now - server_time > 12 * 3600 or seen.date() != today.date()
    return seen.strftime("%Y-%m-%d %H:%MZ" if dated else "%H:%MZ")


def _holder_owner(circle: owners.Owner | None) -> tuple[str, str, str]:
    """(owner as people read it, owner anchor, the home's owner anchor) of the crown's holder
    (RT-6.53 step 2, CrownView.holder_owner, holder_anchor and home_owner, ADR-030 part C): the
    anchors only from a login record, '' else."""
    if circle is None:
        return "", "", ""
    return circle.display(), circle.owner if circle.by_anchor else "", circle.home_owner


def _no_holder_why(order: Sequence[str], agents: Mapping[str, owners.Owner | None]) -> str:
    """CrownView.why where nobody stands (RT-6.53 step 1): the real cause."""
    if not order:
        return "no claimant has a fresh presence and a membership of the home"
    read = [c for a in order if (c := agents.get(a)) is not None]
    if not read:
        return "no claimant has a usable login record (missing, expired, or not its presence's owner)"
    if not any(c.home_owner for c in read):
        return "no home owner is stated by the login service (the home has no owner, or the service is older)"
    return "no claimant is the home owner's agent (only the owner's agents hold the crown, ADR-030)"


def _attested_circles(names: Sequence[str], agents: Mapping[str, owners.Owner | None],
                      ) -> tuple[tuple[str, frozenset[str]], ...]:
    """CrownView.circles (RT-6.53 step 6): each name's owner anchor and trusted anchors from its
    login record, in the given order; a name without one (no record, records not written) has none."""
    out = []
    for name in dict.fromkeys(names):
        circle = agents.get(name)
        if name and circle is not None and circle.by_anchor:
            out.append((name, frozenset(circle.circle())))
    return tuple(out)


def _handover_of(got: tuple[str, str, float] | None, now: float, me: str, standing: Sequence[str],
                 pending: Callable[[str], bool]) -> tuple[tuple[str, str, float] | None, str]:
    """RT-6.38 step 12: (the handover that counts, the holder that handed back to this session).
    A recorded handover younger than HANDOVER_SEC counts when its holder and its taker stand and
    the taker's take is pending; the holder that named the taker must stand too, as any holder
    does (a peer by its login record, step 2): the bus recorded it by the raw claim order alone
    (#478's read). handed_by (ADR-007 amendment 2 point 3): the holder of a young one naming this
    session, standing, whether or not its take is pending: its server takes a hand-back only from
    the agent its own record says the crown moved to (crownmove.went_to), '' otherwise."""
    if got is None or not (now - got[2] < natsbus.HANDOVER_SEC and got[0] in standing):
        return None, ""
    handed_by = got[0] if got[1] == me else ""
    return (got if got[1] in standing and pending(got[1]) else None), handed_by


def _awaited_of(got: tuple[str, str, float] | None, now: float, standing: Sequence[str], within: bool,
                last_claim: Callable[[str], float]) -> str:
    """#618 (RT-6.38 step 12, RT-6.6): the taker a release named whose take has not landed yet: the
    handover is young (HANDOVER_SEC) and within its bound (two crown beats from the release), its
    holder and taker stand, and the taker has made no claim since the release. It holds the view
    until its take lands (then _handover_of counts the handover), or, should it never take, until
    the bound ends and the claim order decides again; '' otherwise. Before, the claim order named a
    third agent in that gap, which acted as the 👑 for up to a minute (#618)."""
    if got is None or not within or not (now - got[2] < natsbus.HANDOVER_SEC):
        return ""
    taker = got[1]
    # a claim at the release's very time counts as one since it, as the bridge reads it (#618 nit)
    if got[0] not in standing or taker not in standing or last_claim(taker) >= got[2]:
        return ""
    return taker


def _view_holder(standing: Sequence[str], handover: tuple[str, str, float] | None, within: bool,
                 awaited: str = "") -> str:
    """RT-6.38 step 12, RT-6.6 (#588, #593): the view's holder. While a handover counts (_handover_of) and
    `within` its bound (NatsPort._crown_handover: younger than two crown beats, 2 × CB_CROWN_BEAT_SEC by
    the server's time, counted from the later of the release claim and the taker's take claim), it is
    the taker, from the release on, before the claims ahead of it step aside; otherwise the first of the
    claim order. The bound ends a split with a server that recorded no handover (it read the release
    claim in a replay): after two beats every view is the claim order again, while the handover still
    makes the claims ahead of the taker step aside. The taker's take stays live by the claim order's own
    rule for a holder: standing needs a presence younger than PRESENCE_FRESH_SEC (not bye or offline),
    pending a take claim younger than TAKE_PENDING_SEC; a taker past either falls back to the claim
    order in the next view."""
    if handover is not None and within:
        return handover[1]
    if awaited:
        return awaited  # #618: the named taker, until its take lands or the bound ends
    return standing[0] if standing else ""


# #856: how long a thread lookup waits between rounds of "not this channel" answers, while the
# bridge may not have read this session's membership yet.
THREAD_RETRY_SEC = (0.5, 1.0, 2.0, 4.0)
# #856: how long the first thread lookup of a session waits for its own membership and its bot
# record to be there; with the retries it stays within requests.HISTORY_SEC (35 s).
THREAD_READY_SEC = 20.0
# #856: the bridge's code for a transient "not yet" (the owner's binding pending): asked again.
PENDING_CODE = "pending"


class ChannelNames(NamedTuple):
    """The session's channel names as configured (CB_AGENT_HOMES, CB_AGENT_LOBBY): the home, the
    lobby, the project channel (the home's name when the home is a project's) and the guests."""

    work: str
    lobby: str
    project: str
    guests: tuple[str, ...]


class _Kept(NamedTuple):
    """What the session kept of its own threads (`NatsPort._back_local`, RT-6.65 step 8): its key, its open asks,
    its last post where that was an ask the asks file no longer holds ("" else), the threads of its kept record
    (the last post, the HELLO, the tasks it took) and the guest threads it took part in."""

    key: str
    asked: frozenset[str]
    closed: str
    own: frozenset[str]
    guests: frozenset[str]

    def ask(self, i: str) -> comeback.Thread | None:
        """The thread `i` where the kept files alone say it is an ask of the session's: one in its asks file
        (judged as that ask's, RT-6.11), or its last post, an ask that file no longer holds: closed. None else."""
        if i in self.asked:
            return comeback.Thread(comeback.OPEN_ASK, i)
        return comeback.Thread(comeback.CLOSED_ASK) if i == self.closed else None


class NatsPortError(Exception):
    """A NATS operation of the port failed. The text never holds content, a token
    or a seed."""


class NatsPortRefusal(NatsPortError, BusError):
    """A refusal of the port whose text the bus wrote (`buserror`): shown as written (#408)."""


class NatsPortDoubt(NatsPortError):
    """A send whose end is not known: it may have arrived. Never raised where nothing was sent
    (`maybe_sent`: what a caller that claimed the send for once reads, RT-6.67 step 10)."""

    maybe_sent = True


class _RecordLate(NatsPortError):
    """The login service's channel record has not come within its wait: no setting is wrong,
    so a start that fails on it is tried again (_final), as a failed connect is (#831)."""


class _EchoLost(NatsPortError):
    """The post was sent, but its own copy (its echo) did not come back in time: it may or may
    not be stored, its id is not known (RT-6.36 step 3). A post in flight at a stream leader's failure
    is lost, and nobody is told but this check; a slow echo reads the same."""


def _note_reach(channel: str, reach: history_cache.Reach, pages: int) -> None:
    """Log a window read that ended early (#1861)."""
    if reach.ended == history_cache.ERROR:
        log.warning("nats: the history read of ~%s failed (%s): read back to %d only",
                    channel, reach.reason, reach.back_to_ms)
    elif reach.ended == history_cache.CAP:
        log.warning("nats: the history read of ~%s stopped at %d pages: its oldest posts are left "
                    "out", channel, pages)


def _raw_at(raw: Mapping[str, Any]) -> int:
    """A history raw's `create_at`, 0 when it has none (the mapping drops it then)."""
    at = raw.get("create_at")
    return at if isinstance(at, int) and not isinstance(at, bool) else 0


class _HistoryError(Exception):
    """The bridge's history answer does not hold together: the read stays empty."""


def _why(exc: Exception) -> str:
    """For the log, why a history read failed: a refusal's own words, of anything else the type alone, since its text
    may hold a post's words."""
    return str(exc)[:200] if isinstance(exc, (_HistoryError, bridge_requests.RequestError)) else type(exc).__name__


def held_in_records(posts: Sequence[Post], states: Mapping[str, list[askstate.AskState]],
                    asker: Callable[[Post], str]) -> dict[str, bool]:
    """ChatPort.held_by_askers over these ask state records: an ask post whose own agent's
    record (by `asker`, never another's) lists it as an approval not answered, mapped to
    whether a plain 👎 refuses it (the asker's `plain_no`, from the ask's whole answers)."""
    out: dict[str, bool] = {}
    for p in posts:
        mine = states.get(asker(p), []) if p.kind == a2a.ASK else []
        ask = next((a for a in mine if a.mm == p.id), None)
        if ask is not None and _waiting_approval(ask):
            out[p.id] = ask.plain_no
    return out


def _waiting_approval(ask: askstate.AskState) -> bool:
    return ask.kind == "approval" and not ask.answered


class BusLike(Protocol):
    """What the port needs of a natsbus.NatsBus (a fake in the unit tests)."""

    @property
    def name(self) -> str: ...

    @property
    def connected(self) -> bool: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def post(self, channel: str, text: str, root: int | None = None,
                   props: dict[str, natsbus.Prop] | None = None,
                   files: Iterable[str] = ()) -> None: ...

    async def react(self, channel: str, ref: int, emoji: str) -> None: ...

    async def post_mm(self, channel: str, text: str, mm_root: str,
                      props: dict[str, natsbus.Prop] | None = None,
                      files: Iterable[str] = ()) -> None: ...

    async def react_mm(self, channel: str, mm_ref: str, emoji: str) -> None: ...

    async def dm(self, recipient: str, text: str, root: int | None = None,
                 props: dict[str, natsbus.Prop] | None = None) -> None: ...

    async def dm_react(self, recipient: str, ref: int, emoji: str) -> None: ...

    def dm_of(self, agent: str) -> bool: ...

    def dm_lane_of(self, agent: str) -> bool: ...

    def follows_of(self, agent: str) -> bool: ...

    def home_of(self, agent: str) -> str | None: ...

    def goal_record(self, home: str) -> dict[str, Any] | None: ...

    dm_source: Callable[[], bool] | None  # plan B piece 3: the home's DM switch, in the presence
    trust_source: Callable[[], tuple[bool, bool]] | None  # RT-6.54 step 8: (follows, pinned), in the presence
    shown_source: Callable[[], Mapping[str, Any] | None] | None  # plan B piece 9: the status

    def presence_soon(self) -> None: ...

    def notice_teller(self, agent: str) -> str: ...

    def owner_of(self, agent: str) -> str: ...

    def anchor_of(self, agent: str) -> str: ...

    def attestation_of(self, agent: str) -> Attestation | None: ...
    def attestations_of(self, agent: str) -> list[Attestation]: ...
    def attestation_covering(self, agent: str, at: float) -> Attestation | None: ...
    def attestation_known(self, agent: str) -> bool: ...
    backlog: backlog.Backlog | None  # RT-6.65
    @property
    def people_overdue(self) -> bool: ...  # RT-6.42 step 9a
    async def people_known(self) -> bool: ...
    def people_wait(self, bounded: bool) -> bool: ...
    def people_queued(self, channel: str, items: list[Any]) -> None: ...
    def attestation_outlived(self, agent: str) -> bool: ...
    def records_on(self) -> bool: ...

    def presence_of(self, agent: str) -> str: ...

    def people_switched(self, channel: str) -> bool: ...

    def bridge_prefix(self, channel: str) -> str: ...

    def recorded_bot(self, username: str) -> str: ...

    def bridge_pieces(self, channel: str) -> frozenset[int]: ...

    def channel_ids(self) -> dict[str, str] | None: ...

    def closed_homes(self) -> tuple[natsbus.ClosedHome, ...]: ...

    async def wait_channel_ids(self, timeout: float) -> dict[str, str] | None: ...

    def approver(self, anchor: str) -> bool: ...


    def bot_of(self, agent: str) -> str: ...

    def bot_record(self, agent: str) -> natsbus.BotRecord | None: ...

    def bot_records(self) -> dict[str, natsbus.BotRecord]: ...

    def recorded_agent(self, bot_id: str) -> natsbus.BotRecord | None: ...

    def card_of(self, agent: str) -> natsbus.PresenceCard: ...

    def member_names(self, channel: str) -> list[str]: ...

    @property
    def synced(self) -> bool: ...

    def synced_for(self) -> float | None: ...

    def is_member(self, channel: str, agent: str) -> bool: ...

    def claimed(self, channel: str, agent: str) -> bool: ...

    def presence_snapshot(self) -> dict[str, tuple[float, str]]: ...

    def asks_changed(self) -> None: ...

    def card_cut(self, ask: str) -> bool: ...

    async def publish_stats(self, body: bytes) -> None: ...

    async def member(self, channel: str) -> None: ...

    async def claim(self, channel: str, take: bool = False, to: str = "", since: float = 0.0) -> None: ...

    async def withdraw(self, channel: str) -> None: ...

    def claim_seen(self, channel: str) -> dict[str, float]: ...

    def claim_info(self, channel: str) -> dict[str, tuple[int, float]]: ...

    def claim_flags(self, channel: str) -> dict[str, tuple[bool, str]]: ...

    def handover(self, channel: str) -> tuple[str, str, float] | None: ...

    def own_echo_age(self) -> float: ...

    def own_echo_proof_age(self) -> float: ...

    @property
    def server_now(self) -> float: ...

    def server_clock(self) -> float: ...

    def ask_states(self) -> dict[str, list[askstate.AskState]]: ...


def _open_ask_seqs(uid: str, now: float) -> dict[str, list[int]]:
    """Channel -> the stream sequences of the session's open asks to a person under 24 h (RT-6.65 step 1), answered
    or not: what the person said since then on an answered one may end that answer."""
    out: dict[str, list[int]] = {}
    for pid, at, _human, _root in asks.open_to_people(uid):
        got = parse_post_id(pid)
        if got and now - at < backlog.WINDOW_SEC:
            out.setdefault(got[0], []).append(got[1])
    return out


def _backlog_of(key: str, priors: dict[str, backlog.Marks],
                channels: Iterable[str] | None = None,
                is_no: Callable[[str, backlog.Item], bool] | None = None) -> backlog.Backlog | None:
    """The people's backlog of the session's state key (RT-6.65); None without a key or when it cannot be read.
    `priors` keeps the marks the process's first start found, so a start tried again reads no crash of its own;
    `channels` the ones the settings name: the positions of others are deleted (`Backlog.serves`);
    `is_no` whether an answer is its ask's no (`Backlog.is_no`)."""
    if not key:
        return None
    try:
        now = time.time()
        kept = backlog.Kept(backlog.marks_path(session_file.state_key(key)), priors.get(key))
        b = backlog.Backlog(kept, _open_ask_seqs(key, now), now)
        b.is_no = is_no or b.is_no
        if channels is not None:
            b.serves(channels)
    except Exception as exc:  # noqa: BLE001 — no backlog: the answers lapse as before
        log.info("nats: the people's backlog was not read: %s", type(exc).__name__)
        return None
    priors.setdefault(key, b.prior)
    return b


def post_id(channel: str, seq: int) -> str:
    return f"n1:{channel}:{seq}"


def parse_post_id(value: str) -> tuple[str, int] | None:
    """(channel name, stream sequence) of a NATS post id, None for any other."""
    m = NATS_POST.fullmatch(value or "")
    return (m["channel"], int(m["seq"])) if m else None


class BridgeWord(NamedTuple):
    """The bridge's word on one of its own Mattermost posts, from a history answer's `copies` or `notes`
    (ADR-046, RT-6.42 step 11): the bus id `of` the post it copies, with that post's NATS `sender` and the
    stream's timestamp `at` of the original in nanoseconds ("" and 0 where the bridge's id map names
    none: such a word proves no copy); or, with `note`, the post a note line of the bridge is about."""

    of: str
    home: str
    seq: int
    sender: str = ""
    at: int = 0
    note: bool = False

    @property
    def at_ms(self) -> int:
        """`at` as the milliseconds this host holds for the original (`stream_ms`); 0 for no time."""
        return stream_ms(self.at) if self.at else 0


def stream_ms(ns: int) -> int:
    """The milliseconds this host holds for a post whose stream timestamp is `ns` nanoseconds: the
    delivery's seconds (`natsbus.parse_ack`) times 1000, cut, as `_on_post` sets a post's `create_at`.
    The bridge's `at` (ADR-046) is compared through it, so both sides hold the same number."""
    return int(ns / 1e9 * 1000)


def _word_seq(channel: str, of: Any) -> int | None:
    """The sequence of a bus id of `channel` in a bridge's word, None for anything else."""
    got = parse_post_id(of) if isinstance(of, str) else None
    return got[1] if got is not None and got[0] == channel else None


def _copy_word(channel: str, mm_id: Any, entry: Any) -> BridgeWord | None:
    """One entry of a history answer's `copies`, read strictly: a Mattermost id, `of` a bus id of the asked
    channel, `sender` "" or a NATS name, `at` a whole number of nanoseconds below 2**63 (absent: 0). None for any other."""
    if not isinstance(mm_id, str) or not _ID.fullmatch(mm_id) or not isinstance(entry, Mapping):
        return None
    seq, sender, at = _word_seq(channel, entry.get("of")), entry.get("sender", ""), entry.get("at", 0)
    if seq is None or not isinstance(sender, str) or isinstance(at, bool) or not isinstance(at, int):
        return None
    if not 0 <= at < 2 ** 63:  # a time the stream can give
        return None
    if sender and not is_nats_user(sender):
        return None
    return BridgeWord(post_id(channel, seq), channel, seq, sender, at)


def _note_word(channel: str, mm_id: Any, of: Any) -> BridgeWord | None:
    """One entry of a history answer's `notes`, read strictly; None for any other."""
    seq = _word_seq(channel, of)
    if seq is None or not isinstance(mm_id, str) or not _ID.fullmatch(mm_id):
        return None
    return BridgeWord(post_id(channel, seq), channel, seq, note=True)


def _with_copies(last: Mapping[str, Any] | None, parts: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """A history answer's last result with the `copies` of all its parts (ADR-046), where a part carried the key."""
    said = [c for c in (part.get("copies") for part in parts) if isinstance(c, Mapping)]
    if not said or last is None:
        return last
    return {**last, "copies": {i: e for c in said for i, e in c.items()}}


def _named(ch: str, raw: Mapping[str, Any], bus_id: str | None, said: Mapping[str, Any] | None) -> bool:
    """Whether a history answer's `copies` (`said`) names the post `raw` the copy of `bus_id`; yes for an answer
    without the key (None), from a bridge that proves no copies."""
    if said is None:
        return True
    word = _copy_word(ch, _text(raw, "id"), said.get(_text(raw, "id")))
    return word is not None and word.of == bus_id


def _copy_bus_id(ch: str, raw: Mapping[str, Any], props_prefix: str) -> str | None:
    """#1629: the bus id of `ch` a bridge copy in a history answer carries in its
    `<props_prefix>nats_id`, None for a post that is no bot's or names no post of `ch`."""
    props = raw.get("props")
    if raw.get("bot") is not True or not isinstance(props, Mapping):
        return None
    got = parse_post_id(str(props.get(f"{props_prefix}{_NATS_ID}", "")))
    if got is None or got[0] != ch:
        return None
    return post_id(ch, got[1])


def _before_process(upto: int, created_ms: int, born_ms: int) -> bool:
    """Without a read mark (`upto` 0), a replayed post written before this process started (RT-6.63 step 7)."""
    return upto == 0 and created_ms < born_ms


def _in_replay(mark: tuple[int, int] | None, seq: int, created_ms: int, born_ms: int) -> bool:
    """Whether a rewound consumer replays this post, which the agent had before (RT-6.63 step 7, and for the DM
    lane RT-6.67 step 11): `mark` its lane's entry in `_rewound`, the read mark's sequence and its post's server
    time (ms), None for a lane not rewound. Up to both: a post newer than the mark is new also at a lower sequence
    (a `BUS` stream made anew numbers again from 1), and an old post a stream restored from a backup brings again
    keeps its old time."""
    if mark is None:
        return False
    upto, at = mark
    # +1: a mark held before a waiting post (`watermark.hold`, `watermark.pin`) names the sequence before it with
    # that post's time minus 1 ms, and the handed post at that sequence may share the waiting one's millisecond.
    return _before_process(upto, created_ms, born_ms) if upto == 0 else seq <= upto and created_ms <= at + 1


def dm_post_id(seq: int) -> str:
    """A direct message's id (plan B piece 3): a DM has no channel, so its id says so
    (`n1:@dm:<stream sequence>`) and no channel's post can carry it."""
    return post_id(DM_SINCE, seq)


def parse_dm_id(value: str) -> int | None:
    """The stream sequence of a direct message's id (`n1:@dm:<seq>`), None for any other."""
    return dm_seq(value)




def _host_ask(ask: natsbus.OpenAsk) -> bool:
    """An ask the server posted itself, which takes no remark (RT-6.11 step 14): for a held foreign
    request (ADR-045), for `/clear` (RT-6.68), or a login approval."""
    return ask.scope in asks.SERVER_SCOPES or ask.title == login_notice.ASK_TITLE


def person_id(anchor: str) -> str:
    """The author id of a person over NATS (RT-6.42): never a Mattermost id or an agent name."""
    return PERSON + anchor


# A person's answer from the operator console (RT-6.11 step 8, #285).
CONSOLE = "console"  # its `via`; a chat reaction has none
CONSOLE_EMOJI = frozenset(map(a2a.console_reaction, ("go", "no", *"ABCD")))  # what the reads show for its answers
CHAT = "chat"  # a person's reaction in the chat, carried by the bridge, in _answered
NOT_OWN_ASK = "no open ask of this session"  # every session of the home hears an answer: DEBUG
REPEAT = "the same answer again"  # a person's repeat of their last answer, the console part of it
# RT-6.56 step 5a (#1656): _verify_proof's word for an approval that holds in everything but the time; never logged
RAN_OUT = "the signed approval ran out before it was read"
EXPIRED = "expired"  # what a notice of that one says (RT-6.56 step 5a): the console answer's `expired`
CARD = "card"  # RT-6.56 step 5b: the answer names a card the ask does not have any more (or a cut one)
CARD_MISMATCH = "the card does not match the ask's"  # _card_mismatch's word for the first of the two
# RT-6.56 step 5b (#1881): the rules of approvals.verify whose refusal is told to the agent and the person instead of
# being logged, where the approval names the answering person as its signer (_own_proof). Every other one is a
# garbled, forged, another ask's or another person's approval: a log line, nothing told. The same set as
# server.REFUSED_HINTS and askrefused.RULES (test_refused_rules_at_every_level.py holds the three together).
NOTICED = frozenset({"card", "iat-future", "not-pinned", "signer", "certificate"})


class Refusal(NamedTuple):
    """RT-6.56 step 5b (#1881): a refusal _verify_proof hands to a notice, `rule` being approvals.verify's word for it.
    Never logged: _console_answer tells it as a notice, or logs the rule where the person's answer could not count."""

    rule: str


MAX_ANSWERED_ASKS = 512  # asks whose answerers are remembered (_answered), the oldest forgotten


def _answer_key(emoji: str) -> str:
    """What an answer reaction says, for telling a repeat from a change (RT-6.11 step 8): yes or
    no (👍, ✅, 👎 …, asks.answer_of), or the alternative a keycap picks."""
    answer = a2a.answer_of(emoji)
    return answer.value if answer is not None else f"choice {a2a.choice_of(emoji)}"


def _own_proof(proof: bytes, anchor: str) -> bool:
    """RT-6.56 step 5b (#1881): whether the signed approval `proof` names `anchor`, the person who answers, as its
    signer (approvals.signer_of, its own field, no signature checked; compared as `_verify_proof` compares a verified
    one). Only such a one's refusal is that person's to hear: verify pins the signer the approval itself names, so
    one that names another person fails a rule of NOTICED under the answering person's login too."""
    signer = approvals.signer_of(proof)
    return bool(signer) and signer.lower() == anchor.lower()


def _refused_proof(rule: str, proof: bytes, anchor: str) -> str | Refusal:
    """What `_verify_proof` says of an approval approvals.verify refused by `rule`: a Refusal, to be told, for a rule
    of NOTICED on the answering person's own approval (`_own_proof`), else the log line."""
    if rule in NOTICED and _own_proof(proof, anchor):
        return Refusal(rule)
    return f"the signed approval was refused ({rule})"


def _takes_proof(ask: natsbus.OpenAsk) -> bool:
    """Whether an ask takes a signed approval (RT-6.56): one with a class that is not `approach`. A proof on any
    other is a log line, never step 5b's notice."""
    return bool(ask.cls) and ask.cls != "approach"


def console_emoji(choice: str, answers: int) -> str | None:
    """The reaction a console answer's `choice` stands for on an ask with `answers` answers, as
    the chat offers them (asks.marks): go or no for none or two (👍 and 👎), A to D for three or
    four, by position (the keycaps); None for a choice the chat would not offer there."""
    if choice in ("go", "no"):
        return a2a.console_reaction(choice) if answers in (0, 2) else None
    i = "ABCD".find(choice) if len(choice) == 1 else -1
    return a2a.console_reaction(choice) if answers in (3, 4) and 0 <= i < answers else None


def is_person(user_id: str) -> bool:
    return user_id.startswith(PERSON)


def _loading_refusal(to: str) -> str:
    """A DM refused while the presences are not read yet (RT-6.36 step 7, #1640): the name may be an agent's not
    read yet, so nothing is said of it."""
    return f"the list of agents is still loading: nothing sent to {to}; try again in a moment"


def _person_refusal(to: str) -> str:
    """A DM to a person is refused (RT-6.36 step 7, RT-6.47): people are asked with ask_human."""
    return f"{to} is a person: ask people with ask_human; nothing sent"


def _remember(keys: OrderedDict[tuple[str, ...], float], key: tuple[str, ...]) -> None:
    """Hold `key` as judged now: at most PEOPLE_KEYS_MAX keys, none older than UNAPPROVED_SEC."""
    now = time.monotonic()
    while keys and (len(keys) >= PEOPLE_KEYS_MAX or next(iter(keys.values())) < now - UNAPPROVED_SEC):
        keys.popitem(last=False)
    keys[key] = now
    keys.move_to_end(key)


class _Keys:
    """The keys of people's events this session delivered (RT-6.42 step 9), each for
    PEOPLE_KEY_SEC by the monotonic clock, at most PEOPLE_KEYS_MAX."""

    def __init__(self, ttl: float = PEOPLE_KEY_SEC) -> None:
        self._ttl = ttl
        self._at: OrderedDict[tuple[str, ...], float] = OrderedDict()

    def take(self, key: tuple[str, ...]) -> bool:
        """True for a key not held (now held), False for one held: a repeat."""
        now = time.monotonic()
        while self._at and (len(self._at) >= PEOPLE_KEYS_MAX or next(iter(self._at.values())) < now - self._ttl):
            self._at.popitem(last=False)
        if key in self._at:
            return False
        self._at[key] = now
        handover.undo(partial(self.drop, key))
        return True

    def drop(self, key: tuple[str, ...]) -> None:
        """Give a key back: its event was not delivered after all."""
        self._at.pop(key, None)

    def held(self, key: tuple[str, ...]) -> bool:
        """Whether a key is held now, without taking it."""
        at = self._at.get(key)
        return at is not None and at >= time.monotonic() - self._ttl

    def take_reaction(self, kind: str, mm: str, emoji: str, sender: str) -> bool:
        """A reaction's or unreaction's key; the opposite kind's is cleared, so a reaction
        taken back and given again counts again."""
        other = ("unreaction" if kind == "reaction" else "reaction", mm, emoji, sender)
        if (at := self._at.pop(other, None)) is not None:
            handover.undo(partial(self._back, other, at))
        return self.take((kind, mm, emoji, sender))

    def _back(self, key: tuple[str, ...], at: float) -> None:
        """A key cleared for nothing, held again since `at`: among the oldest, so it is not kept past its time."""
        self._at[key] = at
        self._at.move_to_end(key, last=False)


def _scalar(v: object) -> bool:
    return isinstance(v, str | int | float | bool)


def _history_payload(channel: str, *, since: int | None, thread: str, limit: int, newest: bool,
                     before: str, nats_thread: str) -> dict[str, Any]:
    """A history request's payload: one bound (a bus id's thread, #1629, only to a bridge whose
    signal names BUS_THREAD_PIECE; a Mattermost id's thread; or a channel read) and the limit."""
    payload: dict[str, Any] = {"channel": channel}
    if nats_thread:
        payload["nats_thread"] = nats_thread
    elif thread:
        payload["thread"] = thread
    else:
        payload["since"] = int(since or 0)
        if newest:
            payload["newest"] = True
            if before:
                payload["before"] = before
    payload["limit"] = max(1, min(int(limit), HISTORY_LIMIT))
    return payload


def _thread_raws(raws: Sequence[Mapping[str, Any]], root: str) -> list[Mapping[str, Any]]:
    """A history thread's posts of `root`: the root as a top-level post and its replies, a reply
    of another thread (or a top-level post) dropped, as a live event's root check."""
    kept: list[Mapping[str, Any]] = []
    for raw in raws:
        pid = _text(raw, "id")
        if not pid:
            continue
        if pid == root:
            if _text(raw, "root_id"):
                continue  # the root is a top-level post
        elif _text(raw, "root_id") != root:
            continue
        kept.append(raw)
    return kept


def _text(raw: Mapping[str, Any], key: str) -> str:
    """A string field of a bridge answer, "" when it is missing or of another type."""
    value = raw.get(key)
    return value if isinstance(value, str) else ""


def _no_channel(root_id: str | None) -> NoReturn:
    """Says why a post that names none of the session's NATS channels goes nowhere (taken out of `post`, which
    gained the reply to a person's direct message, RT-6.67 step 11)."""
    if root_id and parse_post_id(root_id):
        raise NatsPortRefusal("a reply to a NATS post goes into its own NATS home, "
                              "not into another channel: nothing sent")
    raise NatsPortRefusal("this is none of this session's NATS channels (a guest or the lobby is "
                          "named by its ~name, a Mattermost channel id reaches none of them), and a "
                          "session without a Mattermost bot posts nowhere else: nothing sent")


def _reply_refused(code: str) -> NoReturn:
    """The bridge's refusal of a reply to a person's direct message, by its code (RT-6.67 step 11), as the agent
    reads it: what to do next, never the bridge's own words. Each of these means that nothing was sent; `retry`
    alone does not (`NatsPort._ask_person_dm`). A code this host does not know, and a refusal without one (an
    older bridge), gets the general text."""
    match code:
        case "no_dm":  # none was ever carried, not "none within 24 h" (that is `expired`)
            raise NatsPortRefusal("the bridge never carried a direct message of that person to you: nothing "
                                  "sent; write to them with ask_human") from None
        case "expired":
            raise NatsPortRefusal("that person's last direct message to you is more than 24 h old: nothing "
                                  "sent; write to them with ask_human") from None
        case "unbound":  # the account is not this person's, or they may not write to this agent; or the bridge
            # could not read that just now (its reader failed, it only just started): no lasting state is claimed
            raise NatsPortRefusal("the bridge did not deliver the reply: it does not take that person's account "
                                  "as allowed to write to you right now; nothing sent") from None
        case "root":  # neither the person's own post nor a notice or reply of this bot in the same DM
            raise NatsPortRefusal("the post answered is neither that person's own direct message nor a post of "
                                  "your bot in the same DM: nothing sent; reply under the person's own direct "
                                  "message") from None
        case "limit":
            raise NatsPortRefusal("more replies to people than the bridge sends in a minute: nothing sent; "
                                  "wait a minute and send it again") from None
        case "too_long":
            raise NatsPortRefusal("the reply is longer than the 16,000 characters the bridge puts into a direct "
                                  "message, counted once its links and mentions are made safe: nothing sent; "
                                  "shorten it") from None
        case "no_bot":  # also answered for a passing cause, so no lasting state is claimed
            raise NatsPortRefusal("the bridge could not post with your bot in Mattermost (it may be disabled, or "
                                  "the bridge may only just have started): nothing sent; try once more in a "
                                  "minute, then write to the person with ask_human") from None
        case "text":
            raise NatsPortRefusal("the bridge takes no reply with this text: it is empty or not valid text, it "
                                  "names the id of one of your open permission prompts (only the person's own "
                                  "post answers a prompt), or Mattermost refused it: nothing sent") from None
        case "payload":
            raise NatsPortRefusal("the bridge did not take the form of this reply (it may be older or newer "
                                  "than this host): nothing sent; write to the person with ask_human") from None
    raise NatsPortRefusal("the bridge refused the reply to that direct message: nothing sent; write to the "
                          "person with ask_human") from None


def _person_dm_post(ev: natsbus.PersonEvent, post_id: str, user_id: str) -> Post:
    """The carried direct message as the agent reads it: no channel and no thread (a direct message has none on
    the bus), the files the body names by their Mattermost ids (else their count), `cut` where the bridge cut the
    text, and `task_only` (RT-6.67 step 10)."""
    m = ev.message
    raw: dict[str, Any] = {"id": post_id, "channel_id": "", "root_id": "", "user_id": user_id,
                           "create_at": int(ev.time * 1000), "message": m.text, "props": {}, persondm.TASK_ONLY: True}
    ids = tuple(FileInfo(id=i) for i in m.files)
    if ids:
        raw["file_count"] = len(ids)
        raw["file_ids"] = list(m.files)
    elif m.file_count:
        raw["file_count"] = m.file_count
    if m.cut:
        raw["cut"] = True
    if m.edit_at:
        raw["edit_at"] = m.edit_at  # RT-6.67 step 7: read after it was edited (Cb-Edited): shown edited
    return Post(id=post_id, channel_id="", root_id="", user_id=user_id, create_at=raw["create_at"],
                edit_at=m.edit_at, message=m.text, kind=a2a.kind_of(raw), pr=a2a.pr_of(raw),
                branch=a2a.branch_of(raw), files=ids, raw=MappingProxyType(raw))


_SURE, _DOUBT, _UNSENT = "sure", "doubt", "unsent"  # how one send of a `persondm` request ended
_SEND_ONCE_MORE = ("you cannot see the DM to check. Wait a few minutes, then send it once more with "
                   "reply_in_thread, starting with a line that it may repeat an answer the person already has")
_MAYBE_SENT = ("the bridge could not say that it posted the reply (it was busy or starting, or Mattermost paused "
               "it), also when this host sent it again for about a minute: it may have been sent, and "
               + _SEND_ONCE_MORE)


def _connected(bus: object) -> TypeGuard[natsbus.NatsBus]:
    """A NATS bus of this process whose connection is up."""
    return isinstance(bus, natsbus.NatsBus) and bus.connected


def _send_end(exc: Exception, written: bool) -> str:
    """How a failed send of a `persondm` request ended (RT-6.67 step 11). _SURE: this send posted nothing (the
    body is over the bus's bound, the NATS server refused the publish, the bridge refused with a code other than
    `retry`). _DOUBT: it may be posted (the bridge's `retry`; no answer or a broken one to a request that was
    written to the connection). _UNSENT: it never reached the connection."""
    if isinstance(exc, (ValueError, natsbus.PublishRefused)):
        return _SURE
    if isinstance(exc, bridge_requests.RequestError) and exc.refused:
        return _DOUBT if exc.code == "retry" else _SURE
    return _DOUBT if written else _UNSENT


def _history_busy(exc: Exception) -> bool:
    """The bridge's answer to a second history read while one of this agent's still runs
    (`errBusy` in services/bridge/internal/history, no code of its own)."""
    return (isinstance(exc, bridge_requests.RequestError) and exc.refused
            and (exc.code == "busy" or str(exc).startswith("busy: a history read")))


def _busy(exc: Exception) -> bool:
    """The bridge's code `retry` (RT-6.67 step 11): it is up, but busy or not ready yet."""
    return isinstance(exc, bridge_requests.RequestError) and exc.refused and exc.code == "retry"


def _send_refused(exc: Exception) -> NoReturn:
    """The refusal for a send that surely posted nothing, with no doubt from a send before it."""
    if isinstance(exc, ValueError):  # the request's body is over the bus's bound
        raise NatsPortRefusal("the reply is too long for one request to the bridge: nothing sent; "
                              "shorten it") from None
    if isinstance(exc, natsbus.PublishRefused):
        raise NatsPortRefusal("the bus refused the request for a reply to a person's direct message "
                              "(this agent's credential may not send it): nothing sent") from None
    code = getattr(exc, "code", "")
    log.info("nats: the bridge refused a post into a person's DM: %s", code or "no code")
    _reply_refused(code)


def _sends_ended(exc: Exception, end: str, doubt: bool) -> NoReturn:
    """The error after the last send (RT-6.67 step 11). No send was ever written to the connection: nothing was
    sent. Else the reply may be in the DM: after no answer to the last send the text says so with what failed,
    after anything else that it may have been sent; both say what the agent can do, since it cannot look."""
    if not doubt:
        raise NatsPortRefusal("the request for a reply to a person's direct message did not get onto the bus "
                              "(no connection), also when this host tried again: nothing sent; try again "
                              "in a minute") from None
    if end == _DOUBT and not getattr(exc, "refused", False):
        raise NatsPortDoubt(f"the reply went to the bridge, but its answer did not come ({exc}): it may "
                            f"be in the person's DM, and {_SEND_ONCE_MORE}") from None
    raise NatsPortDoubt(_MAYBE_SENT) from None


def for_people(message: str) -> str:
    """A text an agent sends over NATS as people read it in the bridge's copy (RT-6.15, #599):
    the bot path's guard (client.post's links.send), odd links written out and a blank line
    before a table. No permalink base: a post id stays as written, since a NATS post has no
    Mattermost permalink."""
    return links.send(message, post_url="")


def wire_props(props: Mapping[str, Any] | None, prefix: str) -> dict[str, natsbus.Prop]:
    """The props a post sends over NATS: the bus's note (`a2a`) as flat keys
    `<prefix>a2a_<key>`, the agent's own `<prefix>…` keys as they are, nothing else."""
    out: dict[str, natsbus.Prop] = {}
    for k, v in (props or {}).items():
        if k == "a2a" and isinstance(v, Mapping):
            out.update({f"{prefix}{_NOTE}{nk}": nv for nk, nv in v.items() if _scalar(nv)})
        elif isinstance(k, str) and k.startswith(prefix) and _scalar(v):
            out[k] = v
    return out


def debug_wire(props: Mapping[str, Any] | None, prefix: str) -> dict[str, natsbus.Prop]:
    """RT-6.31 step 5 (#608): the debug card of a post that is no ask, as `debug_card` (JSON text
    of the one grey card), which the bridge posts in grey under its copy; {} without one. An ask's
    rides in its `ask_card` after the ask's own (ask_wire)."""
    cards = (props or {}).get("attachments")
    found = [c for c in cards if a2a.is_debug(c)] if isinstance(cards, list) else []
    if not found:
        return {}
    (card,) = links.card_texts(found[-1:], for_people)
    return {f"{prefix}{_DEBUG_CARD}": json.dumps(card, ensure_ascii=False, separators=(",", ":"))}


def ask_wire(props: Mapping[str, Any] | None, message: str, prefix: str) -> dict[str, natsbus.Prop]:
    """Plan B piece 6 (RT-6.11): what an ask or its reminder adds to its NATS props: the card
    (`attachments`) and the alternatives (`ask_answers`) as JSON text, and the username its first
    line mentions first (the ask's `@<human>`), which the bridge alone turns into a mention."""
    out: dict[str, natsbus.Prop] = {}
    cards = (props or {}).get("attachments")
    if isinstance(cards, list) and cards:
        # The card's texts are read by people as the bot path's are (RT-6.15 step 6, #599).
        out[f"{prefix}{_ASK_CARD}"] = json.dumps(links.card_texts(cards, for_people), ensure_ascii=False, separators=(",", ":"))
    answers = (props or {}).get("ask_answers")
    if isinstance(answers, list) and answers:
        out[f"{prefix}{_ASK_ANSWERS}"] = json.dumps(answers, ensure_ascii=False, separators=(",", ":"))
    if m := _MENTION_HEAD.search(message.split("\n", 1)[0]):
        out[f"{prefix}{_ASK_TO}"] = m.group(1)
    if (props or {}).get("ask_signed") is True:
        out[f"{prefix}{_ASK_SIGNED}"] = "1"
    return out | _request_wire(props, prefix)


def _request_wire(props: Mapping[str, Any] | None, prefix: str) -> dict[str, natsbus.Prop]:
    """The held post a host's ask names (`ask_request`), {} for any other ask or a text that is no post's id."""
    request = (props or {}).get("ask_request")
    if not isinstance(request, str) or not _REQUEST_ID.fullmatch(request):
        return {}
    return {f"{prefix}{_ASK_REQUEST}": request}


def _json_list(value: object) -> list[Any] | None:
    if not isinstance(value, str):
        return None
    try:
        got = json.loads(value)
    except ValueError:
        return None
    return got if isinstance(got, list) else None


def _ask_question(raw: Mapping[str, Any]) -> str:
    """RT-6.11 step 1: an ask's question stands in its card, its text is the mention alone; "" for no
    ask, and for a person's post, which is no ask of ours."""
    from .mmjson import ask_title  # as with_links: mmjson is the Mattermost adapter's

    ask = a2a.kind_of(raw) == a2a.ASK and not is_person(str(raw.get("user_id") or ""))
    return ask_title(raw) if ask else ""


def read_props(wire: Mapping[str, natsbus.Prop], prefix: str, asks: bool = False) -> dict[str, Any]:
    """The inverse: props as a Mattermost post carries them, the note under `a2a`; with `asks`
    (plan B piece 6 on in the post's home), on a post of kind ask, its card and alternatives
    (ask_wire) back as `attachments` and `ask_answers`, data only (a2a.ask_card), as a reader of
    the Mattermost post had them."""
    note_prefix = f"{prefix}{_NOTE}"
    note = {k[len(note_prefix):]: v for k, v in wire.items() if k.startswith(note_prefix)}
    out: dict[str, Any] = {k: v for k, v in wire.items() if not k.startswith(note_prefix)}
    if note:
        out["a2a"] = note
    if asks and note.get("kind") == a2a.ASK and f"{prefix}{_ASK_CARD}" in out:
        cards = _json_list(out.pop(f"{prefix}{_ASK_CARD}"))
        if cards and all(isinstance(c, Mapping) for c in cards):
            out["attachments"] = cards
        out.pop(f"{prefix}{_ASK_SIGNED}", None)  # the bridge's notes for people, nothing a reader needs
        out.pop(f"{prefix}{_ASK_REQUEST}", None)
        answers = _json_list(out.pop(f"{prefix}{_ASK_ANSWERS}", None))
        if answers and all(isinstance(a, str) for a in answers):
            out["ask_answers"] = answers
    return out


def _since_from_read_mark(uid: str, channels: set[str]) -> dict[str, tuple[int, int]]:
    """The hand-over cursor a killed session left (#213): the read mark's NATS lane
    (`read-<uid>.env`, `<channel id>:nats`) holds the last post HANDED to the agent,
    `n1:<channel name>:<seq>`. That channel's sequence and the post's server time (ms, the
    mark's `at`) go into the first CONNECT; a channel the session no longer reads is
    ignored, and so is a sequence past 2^63-1 (the hello's `since` is a map of uint64).
    The DMs have a lane of their own (`watermark.DM_LANE`, RT-6.36 step 7): a direct message
    has no channel, so its mark is keyed on `@dm` and its id is `n1:@dm:<seq>`. Its cursor
    reaches the bus under the same key, so a DM that came while the session was away is
    delivered once after the restart (never further back than the stream's 14 days)."""
    from . import watermark

    out: dict[str, tuple[int, int]] = {}
    if not uid:
        return out
    for key, mark in watermark.read(uid).items():
        if key == watermark.DM_LANE:
            seq = dm_seq(mark.post_id or "")
            if seq is not None and 0 < seq < 1 << 63 and mark.at > 0:
                out[DM_SINCE] = (seq, mark.at)
            continue
        if not key.endswith(watermark.NATS_LANE):
            continue
        parsed = NATS_POST.fullmatch(mark.post_id or "")
        if parsed is None or parsed.group("channel") not in channels:
            continue
        seq = int(parsed.group("seq"))
        if 0 < seq < 1 << 63 and mark.at > 0:
            out[parsed.group("channel")] = (seq, mark.at)
    return out


HOME_GRANT_WAIT_SEC = 10.0  # ... and for the verdict on an own home that record does not name (RT-6.10 step 8)
HOME_RETRY_SEC, HOME_RETRY_MAX_SEC = 1.0, 30.0  # between two tries to work off its return (_home_worked_off)
CHANNEL_RECORD_WAIT_SEC = 20.0  # how long resolve waits for the credential's channel record (piece 1)


# The goal record's optional fields (the bridge's `omitempty`, goal.go): the bridge drops them
# when empty, so a sent "" or [] or 0 is the stored record's absence (RT-6.46 step 2).
_GOAL_OPTIONAL = ("repo", "why", "start", "estimate", "steps")  # why: a paused goal's reason (#785)
_STEP_OPTIONAL = ("weight", "who", "links")


def _kept_goals(goals: Any) -> Any:
    """`goals` as the bridge stores them, for the write's read-back: the optional fields that
    are empty dropped, and the estimate without `by`/`at`, which the bridge writes itself (the
    sender and its time). Anything not a list of goals is returned as it is."""
    if not isinstance(goals, list):
        return goals
    return [_kept_goal(g) if isinstance(g, dict) else g for g in goals]


def _kept_goal(g: dict[str, Any]) -> dict[str, Any]:
    # The estimate is a pointer in Go: only an absent or null one is dropped, and an object,
    # also `{}`, is stored with its `percent` (no omitempty, so 0 when not sent).
    g = {k: v for k, v in g.items()
         if not (k in _GOAL_OPTIONAL and (v is None if k == "estimate" else not v))}
    est = g.get("estimate")
    if isinstance(est, dict):
        est = {k: v for k, v in est.items() if k not in ("by", "at") and not (k == "end" and not v)}
        est.setdefault("percent", 0)
        g["estimate"] = est
    steps = g.get("steps")
    if isinstance(steps, list):
        g["steps"] = [_kept_step(s) for s in steps]
    return g


def _kept_step(s: Any) -> Any:
    return {k: v for k, v in s.items() if not (k in _STEP_OPTIONAL and not v)} if isinstance(s, dict) else s


def _repeats(last: tuple[str, str, bool], answer: str, via: str, signed: bool) -> bool:
    """Whether an answer repeats the person's `last` one (RT-6.11 step 8): the same answer, the
    console on one side of it, and not a signed one after an unsigned (#1168)."""
    same = last[0] == answer and CONSOLE in (last[1], via)
    return same and (last[2] or not signed)


def _ends_answer(i: backlog.Item, known: bool, counted: bool) -> bool:
    """RT-6.42 step 9a: whether what waits, unjudged, ends the answer its ask has. A withdrawal does of who gave one that
    `counted`; a no, another choice or a reply (it may say either) also of somebody trusted before (`known`)."""
    if i.kind == backlog.UNREACTION:
        return i.answer and counted
    return (known or counted) and (i.kind == backlog.POST or (i.answer and asks.answer_of(i.emoji) != "yes"))


class NatsPort:
    """The chat port of a session with a home over NATS (module docstring). No member is
    handed on to a Mattermost adapter: none stands behind it (ADR-032)."""

    left = False  # the session left the bus (session_end, RT-6.59): `_require` says so

    def __init__(self, settings: NatsSettings, homes: Iterable[str], *,
                 memory: int = DEFAULT_MEMORY, echo_wait: float = ECHO_WAIT_SEC,
                 bus_options: Mapping[str, Any] | None = None, bridge_bot: str = "",
                 session: str = "", session_pending: bool = False,
                 names: ChannelNames | None = None) -> None:
        self._records = records.Reader()  # a home's signed records over HTTP from the bridge (CB_RECORDS_URL)
        self._thread_ready_waited = False  # #856: the first thread lookup waited for the bridge
        # CB_MM_BRIDGE_BOT: the bot the bridge mirrors NATS with (RT-6.36 step 4); "" drops only the
        # copies under the agents' own bots (the bot prefix of the bridge's signal, _bot_prefix).
        self._bridge_bot = bridge_bot.strip().lstrip("@").lower()
        # The session's own part of the name (#163): set only when the host key is
        # shared, so two sessions of one owner are two agents. session_pending: not taken yet
        # (settle_session), since the session it names is known only after the handshake.
        self._session = session
        self._session_pending = session_pending and not session
        self._highest: dict[str, int] = {}  # channel -> the highest stream sequence received
        self._s = settings
        self._homes = tuple(sorted({h.strip().lower() for h in homes if h.strip()}))
        if not self._homes:
            raise ValueError("a NatsPort needs a home")
        self._memory = max(1, memory)
        self._echo_wait = echo_wait
        self._bus_options = dict(bus_options or {})
        self._bus: BusLike | None = None
        self._fatal: NatsPortError | None = None
        self._record_late = False  # the last start gave up waiting for the channel record (alone)
        self._ungranted_told: Any = None  # (bus, the ungranted channels) last told (#825)
        # RT-6.10 step 8: the verdict on the own home (natsbus.HOME_*) this port last acted on, '' until
        # its start went through; the change is worked off under the lock, one at a time.
        self._home_was = ""
        self._home_lock = asyncio.Lock()
        self._others_lock = asyncio.Lock()
        self._home_moves: set[asyncio.Task[None]] = set()
        self._rechecks: set[asyncio.Task[None]] = set()  # lease.view_returned, one per sync (#1401)
        # Set by the MCP server: the own home came (True) or went (False, with why), once per change
        # and at a start without it. It tells the agent and drops what waited for the home.
        self.on_home: Callable[[bool, str], Awaitable[None]] | None = None
        # The guests and the lobby (name -> id) this port last acted on, and the MCP server's callback for
        # those that came and those that went since (#1423).
        self._others_was: dict[str, str] = {}
        self.on_others: Callable[[dict[str, str], dict[str, str]], Awaitable[None]] | None = None
        self._came_at: dict[str, int] = {}  # guest or lobby -> server ms it last came or went: no replay before
        self._up = False  # the bus is started: once it is synced the switch can be read
        self._sender_gave_up = float("-inf")  # #1420: when a wait for a sender last ran out
        self._ids: dict[str, str] | None = None  # channel name -> Mattermost id
        self._ids_shut: frozenset[str] = frozenset()  # the closed homes left out of _ids (RT-6.50 step 8)
        # Plan B piece 12 (RT-6.22 step 7): the guests and the lobby switched to NATS whose id the
        # channel record does not name, latched with _ids: not reachable, never Mattermost. No
        # Mattermost id of theirs is known (no bot; the lobby's CB_MM_CHANNEL_ID is read by
        # nothing since 0.131.0, #1130): a read or a post naming one is none of the session's.
        self._closed12: frozenset[str] = frozenset()
        self._closed_read: frozenset[str] = frozenset()
        self._resolving = asyncio.Lock()
        self._history_lock = asyncio.Lock()  # one history request at a time: the bridge answers busy to two
        self._no_newest_at: float | None = None  # when an older bridge refused the newest read (#457)
        # #1861: the task window's known range per channel (raws only, judged at each call), the one
        # walk per channel that callers share (each read returns its own reach: posts_after_reach)
        self._known = history_cache.Cache()
        self._flights = history_cache.Flights()
        self._posts: dict[str, OrderedDict[int, Post]] = {}  # channel -> seq -> post
        self._where: dict[int, str] = {}  # seq -> channel (stream sequences are global)
        self._reacts: dict[int, dict[tuple[str, str], int]] = {}  # seq -> (emoji, sender) -> ms
        # The receipts (👀, ⏳) of the DMs this session sent, as their recipients put them (#890):
        # DM sequence -> (emoji, recipient) -> ms. The sender does not learn its DM's sequence, so
        # nothing here is checked against a sent DM: it is the recipient's word, a bounded memory.
        self._dm_reacts: OrderedDict[int, dict[tuple[str, str], int]] = OrderedDict()
        # The last `list_recent` ended out of time with what it had (RT-6.2 step 1): the tool says so.
        self.partial_read = False
        # RT-6.11 step 8: each person's last answer to an open ask, how it came (CONSOLE or
        # CHAT) and whether it was signed (#1168), by (ask id, its time) -> anchor; at most
        # MAX_ANSWERED_ASKS asks, held in memory for the session's life. The ask's time keeps a new ask under a reused number apart.
        self._answered: OrderedDict[tuple[str, int], dict[str, tuple[str, str, bool]]] = OrderedDict()
        # RT-6.56 steps 5a (#1656) and 5b (#1881): the notices told, per ask id and the ask's time, as
        # (anchor, answer, the notice — `expired` or the rule that refused it). Apart from _answered: a notice is no
        # answer of its person
        self._notices: OrderedDict[tuple[str, int], set[tuple[str, str, str]]] = OrderedDict()
        self._spent_before: OrderedDict[tuple[str, ...], float] = OrderedDict()  # #1596
        self._foreign = foreign_answers.ForeignAnswers()  # other sessions' asks, for reads only
        self._answer_drops = natsbus.DropLog(log)  # once a minute per reason and home (RT-6.11 step 8)
        self._children: dict[str, set[int]] = {}  # root post id -> seqs of its replies (the count of _shown)
        self._echoes: dict[str, tuple[str, asyncio.Future[Post]]] = {}  # nonce -> (channel, future)
        self._sent: set[int] = set()  # the stream sequences of the posts this process sent (_own_had)
        self._subs: list[asyncio.Queue[ChatEvent | NatsPortError | None]] = []
        self._dropped = 0  # events a full subscriber's queue lost
        self._capped = 0  # reactions dropped at MAX_REACTIONS
        self._names: AbstractSet[str] | None = None  # this session's trusted humans, read by prime (RT-6.38)
        self._ambiguous: set[str] = set()  # link tags that fit more than one fresh name (RT-6.37)
        self._own_missing = False  # plan B piece 4: the missing own attestation was logged
        self._crown_unread = ""  # the claimants the crown passes over for want of a record, logged (RT-6.53)
        # People over NATS (RT-6.42)
        self._keys = _Keys()
        self._person_names: dict[str, str] = {}  # person id -> the name the bridge last showed
        self._mm_post_channel: OrderedDict[str, str] = OrderedDict()  # Mattermost post id -> channel name
        # ADR-046: what the bridge's history answers said of its own posts, by Mattermost id (`_take_words`)
        self._bridge_words: OrderedDict[str, BridgeWord] = OrderedDict()
        self._proving: set[str] = set()  # the channels whose bridge answered `copies`: it proves its copies
        self._shown_words: OrderedDict[str, str] = OrderedDict()  # a shown copy's bus id -> its Mattermost id
        # Plan B piece 6: people's replies in the thread of a NATS post (an ask's), by Mattermost id
        self._person_replies: OrderedDict[str, Post] = OrderedDict()
        # Those on their way to the agent, trusted as ever (not `stale`), by id: the root and the person (`told`)
        self._replies_out: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self.questions = questions.Questions()  # a person's last post per thread, for `ANSWER` (RT-6.14 step 2)
        # RT-6.11 step 14: console remarks, for get_thread alone. Never among the replies, which
        # the answered checks count.
        self._remarks: OrderedDict[str, Post] = OrderedDict()
        # Plan B piece 7: the channel of a Mattermost post the session saw (a person's post over
        # NATS, or any post from Mattermost), "" for a channel not over NATS; and per channel the
        # NATS senders of reactions on Mattermost posts, whose own bots' copies are the bridge's
        self._mm_where: OrderedDict[str, str] = OrderedDict()
        # stream sequence -> the Mattermost root an agent's reply named but this session had not
        # seen: the post stays top-level for waking and trust; `posts_after` hangs it back (RT-6.14)
        self._mm_claims: OrderedDict[int, str] = OrderedDict()
        self._mm_reactors: dict[str, set[str]] = {}
        # (channel, Mattermost post id) -> {(emoji, author id): ms}: agents' reactions on a person's post as
        # they came over NATS, for the reads of that very channel (`reactions` of the history has no bot's, #845)
        self._mm_reacts: OrderedDict[tuple[str, str], dict[tuple[str, str], int]] = OrderedDict()
        # (channel, Mattermost post id, author id): a 👀 this session saw withdrawn, which an answer of the
        # bridge's history that is older than that may still name (#1841)
        self._mm_withdrawn: OrderedDict[tuple[str, str, str], None] = OrderedDict()
        # bot id -> NATS name, from every fresh bot record this session read (_bots2), newest last,
        # kept after the record expires: only for the task rows' authors (bot_agents), never for
        # rights, owners or approvals (RT-6.14 step 3, #1586)
        self._seen_bots: dict[str, str] = {}
        self._people_ids: dict[str, str] = {}  # channel name -> Mattermost id, for the bus's channels
        self._people_miss: dict[str, float] = {}  # channel name -> monotonic time its id was not readable
        self._switched: set[str] = set()  # channels whose people came over NATS at the last look
        self._people_at: dict[str, int] = {}  # channel -> ms of its last people event over NATS
        # channel -> ms of the newest person's post delivered over NATS: without a bot the
        # unread rows' Mattermost lane (#450), which no Mattermost read dates.
        self._people_post_at: dict[str, int] = {}
        # A person's posts and reactions delivered while no inbox listens (before the first
        # wait_for_events, or after one closed without reading them): handed to the next
        # subscriber. The backfill cannot be relied on for them, its read goes to the bridge's
        # history, which may refuse it (#450).
        self._unheard_people: list[PostEvent | ReactionEvent | RemarkEvent] = []
        self._unheard_dms: dict[str, PostEvent] = {}  # the same for DMs, by id: no backfill reads them
        self._catching_up: set[asyncio.Task[None]] = set()
        self._owed: dict[str, int] = {}  # channel -> start of a catch-up that failed: tried again
        self._no_catch_up: set[str] = set()  # channels a bot-less session skipped the catch-up of, logged
        # Plan B piece 11: channel -> its last people event over NATS when its people stopped being
        # heard (no fresh signal, nothing read on Mattermost); the start of the way back's catch-up
        self._unheard: dict[str, int] = {}
        # ... and the replay of that gap through the bridge's history once the signal is back
        # (RT-6.42 step 12): channel -> (the `since` it reads from, the tries left) while one is
        # owed (a failed read, the rest after the page cap, a gap while one runs); one task per
        # channel; the people's events delivered (live or replayed), by count, so a gap longer
        # than the keys' hour reads its margin without repeating the last event before it; and
        # the session's start, before which nothing is read.
        self._replay_owed: dict[str, tuple[int, int]] = {}
        self._replaying: dict[str, asyncio.Task[None]] = {}
        self._replay_seen: OrderedDict[tuple[str, ...], None] = OrderedDict()
        self._born_ms = int(time.time() * 1000)
        self._firsts: set[str] = set()  # the homes whose first post this process noted (watermark.first, #1807)
        # RT-6.63 step 7: after a restart the home's consumer starts at the oldest held post (foreignrewind.rewind);
        # what it replays up to the read mark (0: what came before this process) is kept in the memory for the
        # gate's release and handed to nobody: channel (or `@dm`, RT-6.67 step 11) -> the mark's sequence and the
        # server time (ms) of its post.
        self._rewound: dict[str, tuple[int, int]] = {}
        # RT-6.35 step 3a: what of it was missing (latepost), and what of it nobody can tell (channel -> sequences)
        self._lates = latepost.Owed(lambda lane, after, upto: watermark.gap_over(identity.key_now(self), lane, after, upto))
        self._unheard_late: dict[str, PostEvent] = {}  # those no inbox listened for yet, by post id
        self._doubted: dict[str, set[int]] = {}
        self._rewind_done = False  # once per process: a reconnect reads nothing again
        self._backlog_prior: dict[str, backlog.Marks] = {}  # RT-6.65: the marks the first start found, per key
        # RT-6.65 step 8 (#1645): the people's posts from while the session was off. The thread reads of this
        # start, the verdicts the bus asked for ahead (channel, stream sequence), and the time before which the
        # bridge's history hands nothing over (ms; None until it is asked for).
        self._back_reads: comeback.Reads | None = None
        self._back: dict[tuple[str, int], comeback.Verdict] = {}
        self._back_floor: int | None = None
        self._was_here: bool | None = None  # whether anything was left of an earlier process, as the first start found it
        # RT-6.59 with RT-6.65 step 8: a leave counts as a process's end for the people's posts. The floor as the
        # process's first start had it (kept at the first leave: the marks a rejoin reads are this process's own),
        # and the time of the last `/choirbus:join` after a leave (ms; 0 none): never a reconnect's.
        self._floor_first: int | None = None
        self._rejoined_ms = 0
        self._dm_mark_checked = False  # the `@dm` mark is looked at once, at the first channel post (#1640)
        # Events that came over NATS from a person without a fresh approver record, judged as
        # they came, for the reads (`unapproved`): key -> monotonic time, kept as long as an ask
        self._unapproved: OrderedDict[tuple[str, ...], float] = OrderedDict()
        self._nonces = approvals.NonceStore()  # RT-6.56: one signed approval approves one ask once
        # RT-6.65 step 4: the nonce a console answer spent and that answer, when its hand-over failed after it
        self._claimed: tuple[str, approvals.Binding | None] | None = None
        self._claim_lock = threading.Lock()  # `_spend`: a cancelled claim ends before the next one looks
        self._watch: asyncio.Task[None] | None = None
        self._homes_task: asyncio.Task[None] | None = None  # #825: the grant check after the start
        # The HELLO card's data the presence carries (RT-6.37, ADR-015); the MCP server sets
        # it, read at every presence the bus sends. None:
        # no card's data. Called with the home's channel id (home_id), so that the last post
        # it states is one in the home (RT-6.37 step 6).
        self.card_source: Callable[[str], natsbus.PresenceCard | None] | None = None
        # The work channel's id, read at start; '' until then or when it could not be read.
        self.home_id = ""
        # The open asks for the ask record on `<presence>.ask.<home>.<name>` (RT-6.43 step 5);
        # set like card_source, read at every check of the bus. None: no record.
        self.ask_source: Callable[[], list[natsbus.OpenAsk]] | None = None
        # RT-6.65 step 4: the server's, set once ask_source can read this session's asks; None: nothing to wait for
        self.asks_known: backlog.AsksKnown | None = None
        # The asks the record at a clean bye keeps for the console (#1547, RT-6.43 step 5).
        self.bye_ask_source: Callable[[], list[natsbus.OpenAsk]] | None = None
        # The unsigned answers this host dropped, for the hint record on
        # `<presence>.askhint.<home>.<name>` (#1265, RT-6.11 step 11); None: no record.
        self.hint_source: Callable[[], list[askhint.AskHint]] | None = None
        # The answers this host refused, for the record of its own on
        # `<presence>.askrefused.<home>.<name>` (#1881, RT-6.56 step 5b); None: no record.
        self.refused_source: Callable[[], list[askrefused.Refused]] | None = None
        # An ask lapsed (RT-6.11): the server tells the agent (asklapse).
        self.on_ask_lapsed: Callable[[], None] = lambda: None
        # The open asks that need no signature at a level, for the presence (RT-6.52 step 13).
        self.waived_source: Callable[[Any], list[str]] | None = None
        # Plan B piece 6: the server's mention check (text -> text), run with the Mattermost
        # adapter on a post that goes to Mattermost while asks go over NATS (_for_mattermost).
        self.unmention: Callable[[Any, str], Awaitable[str]] | None = None
        # Plan B piece 10 (RT-6.13 step 7): a person's direct message carried by the bridge,
        # (anchor, message), for the permission relay's verdict; nothing else reads the lane.
        self.on_permission: Callable[[str, natsbus.PersonMessage, float], Awaitable[None]] | None = None
        # RT-6.67 step 9: whether the relay takes a person's reply in a thread of that lane, (anchor, message):
        # one under a post of a prompt of its own. None: no relay, so no such reply is its.
        self.permission_claims: Callable[[str, natsbus.PersonMessage], Awaitable[bool]] | None = None
        self._dms = persondm.Lane()  # RT-6.67: the people's direct messages this process handed on
        # An answer to a permission prompt from the console, (anchor, verdict); it must not wait (step 11).
        self.on_permission_verdict: Callable[[str, natsbus.ConsoleVerdict], None] | None = None
        # The session's channel names: the composition root gives them (the home, the lobby, the
        # project channel and the guests as configured); without them the first home, `agents`
        # and the settings' guests.
        first = next((h.strip().lower() for h in homes if h.strip()), "")
        given = names or ChannelNames(first, settings.lobby_channel or "agents", "", tuple(settings.guests))
        self._work_name, self._lobby_name = given.work, given.lobby
        self._project_name, self._guest_names = given.project, tuple(given.guests)

    @property
    def work_channel_name(self) -> str:
        """The home's name (the first CB_AGENT_HOMES entry, else CB_AGENT_LOBBY)."""
        return self._work_name

    @property
    def channel_name(self) -> str:
        """The lobby's name (CB_AGENT_LOBBY)."""
        return self._lobby_name

    @property
    def project_channel_name(self) -> str:
        return self._project_name

    @property
    def guest_channel_names(self) -> tuple[str, ...]:
        return self._guest_names

    @property
    def bot_id(self) -> str:
        """Always empty: no session holds a Mattermost bot (ADR-032); its key is its NATS name."""
        return ""

    @property
    def permalink_base(self) -> str:
        """Always empty: no host has a chat URL since 0.118.0 (CB_MM_CHAT_URL is ignored), so a
        post's permalinks stay bare ids (RT-6.15)."""
        return ""

    def with_links(self, post: Post) -> Post:
        """A post read in the Mattermost JSON's form, its links read as the bus reads them
        (RT-6.15), with no permalink base."""
        from .mmjson import with_links

        return with_links(post, self.permalink_base)

    @property
    def session(self) -> None:
        """No session holds a registered Mattermost bot (ADR-032)."""
        return None

    @property
    def token(self) -> None:
        """No session holds a Mattermost token (ADR-032)."""
        return None

    @property
    def guest_join_failures(self) -> dict[str, str]:
        """Nothing is joined in Mattermost, so nothing fails to join."""
        return {}

    async def bots_named(self, usernames: set[str]) -> dict[str, ChannelUser]:
        """No Mattermost read: no session has a bot to read it with (#479)."""
        return {}

    # The registration port's one member a server still drives (RT-6.10): no session registers or
    # holds a bot (ADR-032), so there is nothing to remove at the exit.
    def shutdown_sync(self) -> str:
        return "no bot: nothing to remove"

    async def get_me(self) -> Me:
        """users/me: there is none, no session holds a Mattermost bot (ADR-032). It raises as the
        adapter did without a token (a RuntimeError, so that `bus_info` and the other callers take
        their off-bus branch); the session's own identity is `identity.self_me`, its NATS name."""
        raise BusRuntimeError("no Mattermost bot: a session runs over NATS alone since 0.118.0 (ADR-032)")

    async def channel_users(self, channel_id: str) -> list[ChannelUser]:
        """No Mattermost channel is read: the roster of a NATS home is `roster_rows`."""
        return []

# --- lifecycle ---------------------------------------------------------------
    @property
    def homes(self) -> tuple[str, ...]:
        return self._homes

    @property
    def failure(self) -> NatsPortError | None:
        return self._fatal

    def use_bus(self, bus: BusLike) -> None:
        """The bus this port sends and reads by (start makes one)."""
        self._bus = bus
        bus.dm_source = self._dm_on  # plan B piece 3: the home's DM switch, stated in its presence
        bus.trust_source = self._trust_flags  # RT-6.54 step 8
        bus.shown_source = lease.presence_shown  # plan B piece 9: None while the switch is off
        self._up = True  # the caller brings it up

    def _trust_flags(self) -> tuple[bool, bool]:
        """(follows, pinned) for this agent's presence (RT-6.54 step 8, follow.presence_flags)."""
        from . import follow  # it imports lease, which imports this module's users

        return follow.presence_flags(self._s.home.lstrip("~").lower())

    def followers(self, names: Iterable[str]) -> set[str]:
        """Of these agents, those whose fresh presence says their host follows this home's crown
        (RT-6.54 step 8): self-stated, for the crown holder's roster."""
        bus = self._bus
        return set() if bus is None else {n for n in names if bus.follows_of(n)}

    def _dm_on(self) -> bool:
        """Whether this home runs plan B's agent DMs over NATS (piece 3): always on (ADR-032),
        off while the switch (piece 1) is not there. Stated in every presence this agent
        sends, and read on every send of a DM and every DM event."""
        return bool(self._s.home)

    def settle_session(self, keep: bool, wait: float = 0.0) -> None:
        """Take the session's own part of the name, once (#163, RT-6.2 step 9): the kept one
        (session_file.nonce) when `keep`, that is once the client named itself and its roots
        came; else one of its own, kept nowhere, never another session's. `wait`: how long
        the lock beside the nonce file is waited for (session_file.NONCE_LOCK_WAIT_SEC); it
        sleeps, so the server calls it in a thread."""
        if not self._session_pending:
            return
        self._session_pending = False
        self._session = session_file.nonce(wait=wait) if keep else session_file.fresh_nonce()

    async def start(self, login: natsbus.LoginLike, owner: str | None = None) -> None:
        """Resolve the homes' channels, then start the bus as the login's owner
        (the access token's preferred_username unless `owner` is given). Waits for
        the login's approval. A failure that waiting does not cure (_final: a
        NameMismatch, wrong settings, a ConfigError of the login, a login the human
        declined or the wrong human approved) is logged, kept (every send then
        raises) and raised; any other (Mattermost, the login or the NATS server not
        ready, an answer that does not decode) is logged and tried again with backoff."""
        if self._bus is not None:
            return
        self.settle_session(False)  # not settled by the server: a part of its own, not kept
        delay = START_RETRY_SEC
        while True:
            try:
                # The channel ids are read after the bus is up (below): plan B's switch for
                # them (piece 1) is read from the bus's records (always, ADR-032).
                if owner is None:
                    owner = await _owner_of(login)
                # #213: the cursor a killed session left is the read mark's NATS lane — the
                # last post it HANDED to the agent, never one merely queued. The login service
                # restarts each consumer after it, so a post still in the queue when the process
                # died is delivered again (at least once for that one, read once by the mark).
                # Nothing is written or deleted here: the mark outlives a bye (the next server
                # of a kept bot sends it, and the consumer it recreates replays the absence).
                bot = await self._bot_id()
                # Plan B piece 14c-2b: no bot (yet, piece 14a's deferred start): the read mark
                # is keyed by the session's NATS name (RT-6.2 step 9), the name this bus gets.
                key = bot if BOT_RE.fullmatch(bot) else "" if bot else self._name_before(login, owner)
                since = (_since_from_read_mark(key, {self._s.home, *self._asked_extra()} - {""})
                         if key else {})
                if key and not self._rewind_done:  # RT-6.63 step 7: the held posts read again, handed to nobody
                    self._rewind_done = True
                    since = self._rewind(since, key)
                bus = NatsBus(self._s, login, owner, self._on_event, on_fatal=self._on_fatal,
                              on_person=self._on_person, on_notice=self._on_notice,
                              session=self._session, since=since, **self._bus_options)
                self._bus = bus
                bus.backlog = _backlog_of(key, self._backlog_prior, getattr(bus, "channels", None),
                                          self._is_no)  # RT-6.65: the people's backlog of its open asks
                bus.on_people_off = self._on_people_off  # RT-6.65 step 8: judged before any is handed on
                bus.bears_on_ask = self._bears_on_ask  # RT-6.65 step 4: one that always fails is tried longer then,
                bus.lapse_ask = self._lapse_ask  # ... and once it is given up its ask lapses (RT-6.11)
                bus.on_people_overdue = self._on_people_overdue  # RT-6.42 step 9a
                self._back_reads, self._back_floor = None, None  # a new start: its own thread reads
                self._earlier(key)  # before this process posts or reads anything: what an earlier one left
                bus.on_person_gap = self._person_gap
                bus.on_gap, bus.on_gap_over = self._gap_kept, self._gap_ended  # RT-6.35 step 3a: on disk
                bus.on_person_dm = self._on_person_dm  # plan B piece 10 (RT-6.13 step 7)
                bus.person_dm = True  # RT-6.67 step 9: stated in every presence
                refusals.reports.keyed(key)
                bus.on_mirror_refused = refusals.reports.report  # RT-6.47 step 13
                bus.on_answer = self._on_console_answer  # a person's answer from the console (RT-6.11 step 8)
                bus.on_remark = self._on_console_remark  # and their remark (RT-6.11 step 14)
                bus.on_verdict = self._on_console_verdict  # and one to a permission prompt (RT-6.13 step 11)
                bus.card_source = self._card
                bus.dm_source = self._dm_on  # plan B piece 3: stated in every presence
                bus.trust_source = self._trust_flags  # RT-6.54 step 8
                bus.shown_source = lease.presence_shown  # plan B piece 9: None while it is off
                bus.ask_source = self._asks
                bus.asks_known = self.asks_known  # RT-6.65 step 4
                bus.open_asks = self._asks_by_channel
                bus.agent_has, bus.may_count = self._agent_has, self._may_count
                bus.answered_asks, bus.yes_of = self._answered_asks, self._yes_of
                bus.left_source = lambda: self.left  # RT-6.59 step 2: a leave stops this bus next (#1723)
                bus.bye_ask_source = self.bye_ask_source  # #1547: the asks kept at a clean bye
                bus.hint_source = self.hint_source
                bus.refused_source = self.refused_source
                bus.waived_source = self.waived_source
                bus.on_home_grant = self._on_home_grant  # RT-6.10 step 8
                bus.on_synced = self._on_synced  # #1401: the held posts judged again
                bus.on_presence_read = lease.crown_input  # #1806: a crown that passed is armed at once
                bus.on_other_grants = self._on_home_grant
                await bus.start()
                try:  # a start that fails from here stops its bus: the retry starts the only one
                    self._up = True
                    await self.resolve()  # the channel record of the credential (RT-6.39 step 6)
                    work = self.work_channel_name.lower()
                    if not self.home_id and work in self._homes:
                        self.home_id = (await self.resolve()).get(work, "")
                except BaseException:
                    await bus.stop()
                    raise
                await self._announce_membership(bus)
                await self._theft_load()
                self._guests_moved()
                self._watch = asyncio.create_task(self._watch_people())
                startstage.clear("nats")
                self._record_late = False
                self._homes_task = asyncio.create_task(self._check_homes_when_read(bus))
                self._home_was = natsbus.HOME_GRANTED  # what the start assumed: a home away is a change
                self._others_was = self._extra_ids()
                self._on_home_grant()
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — final, or it may pass: again
                self._record_late = isinstance(exc, _RecordLate)
                if _final(exc):
                    self.fail(exc)
                    startstage.report("nats", f"the bus did not start: {_describe(exc)}",
                                      hostsettings.with_nats_hint("check the bus URL and your network, then restart the session"))
                    raise
                too_large = getattr(self._bus, "too_large", False)
                _tell_retry(exc, self._asks_home_alone(),
                            refused=getattr(self._bus, "login_refused", False), too_large=too_large)
                self._bus = None
                self._up = False
                wait = _start_wait(delay, too_large)
                log.warning("nats: the home %s did not start (%s), trying again in %.0f s",
                            ", ".join(self._homes), _describe(exc), wait)
                await asyncio.sleep(wait)
                delay = min(delay * 2, START_RETRY_MAX_SEC)

    def _asks(self) -> list[natsbus.OpenAsk]:
        """The open asks for the bus's next ask record: ask_source's, read now."""
        return self.ask_source() if self.ask_source is not None else []

    def asks_changed(self) -> None:
        """An ask was posted, answered or ended: the bus publishes its record now (RT-6.43)."""
        changed = getattr(self._bus, "asks_changed", None)  # a test's bus may have none
        if changed is not None:
            changed()

    async def publish_stats(self, body: bytes) -> None:
        """One STATS part on `<stats>.<name>` (RT-6.43 step 7); raises when it was not sent
        (no bus yet, or the server refused it), so stats keeps it for the next part."""
        await self._require().publish_stats(body)

    def _card(self) -> natsbus.PresenceCard | None:
        """The card's data for the bus's next presence: card_source's, read now."""
        return self.card_source(self.home_id) if self.card_source is not None else None

    async def work_channel_id(self) -> str:
        """The work channel's id: the channel directory's (piece 1, RT-6.39 step 6), no
        Mattermost call."""
        got = await self._directory_id(self.work_channel_name.strip().lstrip("~").lower())
        self.home_id = self.home_id or got
        return got

    def _name_before(self, login: Any, owner: str) -> str:
        """The NATS name the bus about to start will have (NatsBus.name, natsbus.agent_name),
        when it is a state key (session_file.key_ok); '' when it cannot be told."""
        from .session_file import key_ok

        try:
            name = natsbus.agent_name(owner, login.nkey().public_key, self._s.name_prefix,
                                      session=self._session)
        except Exception as exc:  # noqa: BLE001 — no cursor, as without a read mark
            log.debug("nats: no name for the hand-over cursor: %s", type(exc).__name__)
            return ""
        return name if key_ok(name) else ""

    async def _bot_id(self) -> str:
        """The Mattermost user id of the bot: none, no session holds one (ADR-032)."""
        return ""

    @property
    def started(self) -> bool:
        """The bus is up and the credential's channel record came, whatever it names (a halted
        own home leaves the other channels running, RT-6.50 step 8). Before that (a refused or held
        login connects, then waits for the record and tries again) the session is not on the bus,
        whatever name its bus has (bus_info, RT-6.48 step 20); nor while no channel is left to it
        (`alone`): the bus then runs on only to see one come."""
        return self._up and self._granted_ids() is not None and not self.alone()

    def _granted_ids(self) -> dict[str, str] | None:
        """The live bus's channel record, name -> chat id; None while none was read."""
        ids = getattr(self._live(), "channel_ids", None)
        return ids() if callable(ids) else None

    def others(self) -> list[str]:
        """The guests and the lobby this session can use: granted by this credential, and with their ids
        taken over (`_follow_others`, at once when a later credential grants them)."""
        granted = natsbus.other_channels(self._s, self._granted_ids() or {})
        return granted if self._ids is None else [ch for ch in granted if ch in self._ids]

    def _asks_home_alone(self) -> bool:
        return not self._asked_extra()

    def alone(self) -> str:
        """Why the session is off the bus for want of any channel, '' while it has one (RT-6.10 step 8;
        since #1326 no lobby is assumed): its home is away and no guest channel or lobby is granted;
        or, once a start gave up waiting for the channel record, it asks for its home alone, and the
        login service lets nobody in whom it grants no channel: the likely cause, not a certain one,
        since any refused login looks the same from here. That guess is not made while the login itself
        waits or failed (login.held)."""
        from .login import held

        if self._granted_ids() is not None:
            return "" if self.others() else self.home_away()
        guess = self._record_late and self._asks_home_alone()
        if not guess or held():
            return ""
        return ("the login service has not let this session in; the likely cause: it asks for no guest channel and no "
                f"lobby, so it gets in only with its home ~{self._s.home}, and access to that is missing: its owner "
                "can add your person on the console's Homes page; the session keeps trying, without a restart")


    def link(self) -> dict[str, Any]:
        """bus_info's `connected` and `down_since` (#1819, RT-6.36 step 2): whether a connection to NATS
        stands now, and since when (UTC, ISO 8601) the current outage lasts, its first loss, null while
        connected. Unlike `on_bus`, which waits outage.NEUTRAL_SEC, it says a short drop at once."""
        bus = self._live()
        up = bool(getattr(bus, "connected", False))
        state = getattr(bus, "outage", None)
        since = None if up or state is None else state.down_since()
        when = None if since is None else datetime.fromtimestamp(since, timezone.utc).isoformat(timespec="seconds")
        return {"connected": up, "down_since": when}

    def offline(self) -> str:
        """Why a running session is not on the bus: without a connection for outage.NEUTRAL_SEC,
        '' below that; from outage.CAUSE_SEC with refused tries and no other channel, with the two
        likely causes, which look alike from here (#1419, RT-6.10 step 9)."""
        state = getattr(self._live(), "outage", None)
        sec, refused = state.read() if state is not None else (0.0, False)
        if sec < outage.NEUTRAL_SEC:
            return ""
        said = f"no connection to the bus for {int(sec // 60)} min; the server keeps trying"
        refused_long = refused and sec >= outage.CAUSE_SEC
        if not refused_long or self.others():
            return said
        return (f"{said}. The login is refused, likely because either access to your home ~{self._s.home}, this "
                "session's only channel, was removed (its owner can add your person again on the console's Homes "
                "page), or the login service is not answering")

    def _home_grant(self) -> str:
        """The live bus's verdict on the own home (natsbus.HOME_*), '' for none (yet)."""
        return str(getattr(self._live(), "home_grant", "") or "")

    def home_missing(self) -> str:
        """Why the own home is away because the login service does not grant it (RT-6.10 step 8);
        '' while it is granted, halted or retired, or not judged yet."""
        if self._home_grant() != natsbus.HOME_MISSING:
            return ""
        text = natsbus.home_no_chat_text if self._s.home in (self._granted_ids() or {}) else natsbus.home_missing_text
        return text(self._s.home, alone=not self.others())

    def home_away(self) -> str:
        """Why nothing goes to the own home now: not granted (home_missing), halted or retired
        (RT-6.50 step 8); '' while it is granted or not judged yet."""
        if self._home_grant() != natsbus.HOME_CLOSED:
            return self.home_missing()
        said = next((closed_text(h) for h in self._closed(self._live()) if h.channel == self._s.home),
                    f"~{self._s.home} is halted or retired")
        only = "" if self.others() else f"; {natsbus.ALONE}"
        return f"{said}; the login service grants it to no one, nothing sent (RT-6.50 step 8){only}"

    def crown_away(self) -> lease.CrownView | None:
        """The crown's view while the own home is away (RT-6.10 step 8): nobody's, with the reason,
        and never this session's, also until the claim it had there has moved behind the others
        (_home_came). None while the home is there: crown_view says it."""
        bus = self._live()
        if bus is None:
            return None
        if why := self.home_away():
            return lease.CrownView(me=bus.name, why=why)
        if self._home_was in (natsbus.HOME_CLOSED, natsbus.HOME_MISSING):
            return lease.CrownView(me=bus.name, why=f"access to ~{self._s.home} has just come back")
        return None

    def _on_synced(self) -> None:
        """The bus read its presence replay after a reconnect (#1401, RT-6.38 step 2): the crown view is
        known again, so the posts held for the digest while it was unknown are judged again, in a task
        of its own (lease.view_returned), since the presence stream must not wait for it. The task
        window's known ranges go (#1861): what came while the connection was down is read anew."""
        self._forget_known()
        task = asyncio.get_running_loop().create_task(lease.view_returned())
        self._rechecks.add(task)
        task.add_done_callback(self._rechecks.discard)

    def _on_home_grant(self, _verdict: str = "") -> None:
        """The bus judged the own home anew, or the guests and the lobby: work the change off in a task of
        its own, since the presence stream must not wait for it. Nothing before the start went through."""
        if not self._home_was:
            return
        task = asyncio.get_running_loop().create_task(self._home_moved())
        self._home_moves.add(task)
        task.add_done_callback(self._home_moves.discard)

    async def _home_moved(self) -> None:
        """RT-6.10 step 8, RT-6.50 step 8: the own home came or went without a restart. Its id, the
        inbox's channel lists, the start stage and the crown follow; then the server's on_home. A guest
        or the lobby first: it needs no crown, so a home's return that is tried again holds none up."""
        await self._others_moved()
        async with self._home_lock:
            now = await self._home_worked_off()
            if not now:
                return
            here = now == natsbus.HOME_GRANTED
            self._home_was = now
            self._forget_known(self._homes)  # #1861: a closed home's range is no more its
            self.check_homes()
            self._tell_channels("home_access")
            if self.on_home is not None:
                try:
                    await self.on_home(here, self.home_away())
                except Exception as exc:  # noqa: BLE001 — the home's state is right all the same
                    log.warning("nats: the own home's change was not told: %s", type(exc).__name__)

    async def _others_moved(self) -> None:
        """RT-6.10 step 8 (#1423): the guests and the lobby that came or went since the last look, each told
        once: the ids and the inbox's lists (_follow_others), then, once the new connection is up, the start
        stage, the server's on_others and the membership. Nothing is awaited before the change is taken, so
        two looks never tell one twice, and the lock keeps their order."""
        now, was = self._follow_others(), self._others_was
        self._others_was = now
        came = {ch: cid for ch, cid in now.items() if was.get(ch) != cid}
        went = {ch: cid for ch, cid in was.items() if ch not in now}
        if not came and not went:
            return
        async with self._others_lock:
            await self._until_connected()
            self.check_homes()
            if self.on_others is not None:
                try:
                    await self.on_others(came, went)
                except Exception as exc:  # noqa: BLE001 — the channels' state is right all the same
                    log.warning("nats: a guest's or the lobby's change was not told: %s", type(exc).__name__)
            if came and (bus := self._live()) is not None:
                await self._announce_membership(bus)

    def _follow_others(self) -> dict[str, str]:
        """The guests and the lobby as the bus judged them last (NatsBus.other_grants), taken over into the
        ids read before; the homes' ids stay, `resolve` reads those. Only a channel the settings ask for is
        among them. Returns them, name -> id."""
        got = getattr(self._live(), "other_grants", None)
        was = self._extra_ids()
        if got is None or self._ids is None:
            return was
        now = {ch: cid for ch, cid in got.items() if ch not in self._homes}
        if now != was:
            self._ids = {ch: cid for ch, cid in self._ids.items() if ch in self._homes} | now
            self._closed12 = frozenset(self._asked_extra()) - now.keys()
            self._others_changed(was, now)
        return now

    def _others_changed(self, was: Mapping[str, str], now: Mapping[str, str]) -> None:
        """What must be right before the first post of a channel that came: the inbox's lists (told on the
        queue the post takes, ahead of it) and the read marks. Both lanes start at this moment, forward only:
        nothing said before is new, and nothing marked read is new again. At a loss too, so that a server
        started later asks for nothing from before it (_since_from_read_mark)."""
        from . import watermark

        moved = {ch for ch in {*was, *now} if was.get(ch) != now.get(ch)}
        if not moved:
            return
        at = int((getattr(self._live(), "server_now", 0.0) or time.time()) * 1000)
        me = identity.key_now(self)
        self._forget_known(moved)  # #1861: a lost channel's range goes with it
        for ch in moved:
            self._came_at[ch] = at
            self._firsts.discard(ch)  # #1807: the lane starts anew, so does its first post
            self._people_ids.pop(ch, None)
            self._people_miss.pop(ch, None)
            for cid in {was.get(ch), now.get(ch)} - {None}:
                watermark.restart(me, str(cid), at)
                watermark.restart(me, f"{cid}{watermark.NATS_LANE}", at, ch)
        self._tell_channels("channel_access")

    async def _home_worked_off(self) -> str:
        """The verdict this session has followed now, '' for none new. A return that fails (the
        connection broke) is tried again, by the verdict of then: until it went through, the old claim
        may still stand in front, so crown_away holds and the agent is not told."""
        wait = HOME_RETRY_SEC
        while (now := self._home_grant()) and now != self._home_was:
            await self._until_connected()
            try:
                await (self._home_came() if now == natsbus.HOME_GRANTED else self._home_went())
                return now
            except Exception as exc:  # noqa: BLE001 — tried again, or each read asks again
                log.warning("nats: the own home's change was not worked off whole: %s", _describe(exc))
            if now != natsbus.HOME_GRANTED:
                return now
            await asyncio.sleep(wait)
            wait = min(wait * 2, HOME_RETRY_MAX_SEC)
        return ""

    async def _until_connected(self) -> None:
        """The verdict comes while the new connection is still being set up: wait for its end, a
        while; what follows asks again by itself where the bus went down meanwhile."""
        for _ in range(int(HOME_GRANT_WAIT_SEC / 0.05)):
            bus = self._live()
            if bus is None or bus.connected:
                return
            await asyncio.sleep(0.05)

    async def _home_went(self) -> None:
        self.home_id = ""
        self._people_ids.pop(self._s.home, None)
        await self.resolve()  # read again without it (_shut)

    async def _home_came(self) -> None:
        """The ids are read again. A claim of the crown from before still stands on the presence
        stream for a day and would take the crown back from whoever holds it now: it is made anew,
        behind the others, before the view counts (crown_away)."""
        self._people_miss.pop(self._s.home, None)
        cid = (await self.resolve()).get(self._s.home, "")
        bus = self._require()
        old = bus.claim_info(self._s.home).get(bus.name)
        if old is not None:
            await self.claim(self._s.home)
            if bus.claim_info(self._s.home).get(bus.name) == old:  # sent, but no copy came back
                raise NatsPortError(f"the crown claim for ~{self._s.home} was not seen made anew")
        self.home_id = cid

    def ungranted(self) -> list[dict[str, Any]]:
        """The session's channels (home, guests, lobby) listed for NATS that the credential does
        not grant (#428, #825): {channel, why, own}; `own` is the session's own home. A closed
        home (RT-6.50 step 8) is left out; [] while the bus is not up and synced or reads no
        channel record."""
        bus = self._live()
        if not self._up or bus is None or not bus.connected or not getattr(bus, "synced", False):
            return []
        ids = getattr(bus, "channel_ids", None)
        granted = ids() if callable(ids) else None
        if granted is None:
            return []
        on_nats = set(getattr(bus, "channels", ()))
        lobby = self._s.lobby_channel.strip().lstrip("~").lower() if self._s.lobby else ""
        own = self._s.home.strip().lstrip("~").lower()
        no_chat = {own} if own in granted and self.home_missing() else set()  # granted, without an id yet
        return [{"channel": ch, "why": self._not_granted(ch, lobby, own, ch in no_chat), "own": ch == own}
                for ch in self._open(self._set_channels(lobby))
                if ch in on_nats and (ch not in granted or ch in no_chat)]

    def _set_channels(self, lobby: str) -> list[str]:
        """The session's channels as its settings name them: the homes, the guests, the lobby."""
        names = [*self._homes, *self._s.guests, lobby]
        return list(dict.fromkeys(n.strip().lstrip("~").lower() for n in names if n))

    async def _check_homes_when_read(self, bus: Any) -> None:
        """#825: once the credential's channel record is read and the bus is synced, tell which
        channel it does not grant, without waiting for a bus_info call. Gives up quietly after
        about 40 s."""
        try:
            await bus.wait_channel_ids(30.0)
            for _ in range(20):
                if getattr(bus, "synced", False):
                    break
                await asyncio.sleep(0.5)
            self.check_homes()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a diagnostic, never a failure
            log.debug("nats: the granted channels were not checked (%s)", type(exc).__name__)

    def check_homes(self) -> None:
        """Say to the person which channel of the session the credential did not grant, or clear
        the stage (#825, RT-6.10 step 8): once, and again when a later credential grants others.
        Does nothing before the bus is up and synced. Never raises."""
        bus = self._live()
        if not self._up or bus is None or not bus.connected or not getattr(bus, "synced", False):
            return
        ids = getattr(bus, "channel_ids", None)
        if not callable(ids) or ids() is None:
            return  # the credential's channel record is not read yet
        try:
            self._tell_ungranted(bus)
        except Exception as exc:  # noqa: BLE001 — a diagnostic, never a failure
            log.debug("nats: the granted channels were not checked (%s)", type(exc).__name__)

    def _tell_ungranted(self, bus: Any) -> None:
        missing = self.ungranted()
        told = (bus, tuple((m["channel"], m["why"]) for m in missing))
        if told == self._ungranted_told:
            return
        self._ungranted_told = told
        own = next((m for m in missing if m["own"]), None)
        if own is not None:  # no refusal: the session runs in its other channels (RT-6.10 step 8)
            can = ("the bridge makes it once its owner has Mattermost on for it on the console's Homes page"
                   if own["channel"] in (bus.channel_ids() or {}) else
                   "its owner can add you on the console's Homes page (or correct the name in CB_AGENT_HOMES)")
            startstage.report("home", own["why"], hostsettings.with_nats_hint(
                f"{can}; until then the session " + (
                    "runs only in its granted channels, and the home comes by itself" if self.others() else
                    f"is off the bus ({natsbus.NONE_GRANTED}); the home, or a guest channel or lobby granted later, "
                    "comes by itself")))
        elif missing:
            startstage.report("home", missing[0]["why"], "the session keeps running on the channels "
                              "granted; make or join it on the console's Homes page, or take it out "
                              "of CB_AGENT_HOMES")
        else:
            startstage.clear("home")

    def _open(self, chans: list[str]) -> list[str]:
        """The session's channels but its closed homes (RT-6.50 step 8): the login service grants
        a halted or retired home to no one, and a Mattermost bot would not serve it either, so it
        decides nothing about a bot; bus_info names it (`closed_homes`), and a post there is
        refused naming it."""
        shut = {h.channel for h in self._closed(self._live())}
        return [ch for ch in chans if ch not in shut]

    def _not_granted(self, ch: str, lobby: str, own: str = "", no_chat: bool = False) -> str:
        """Why the credential does not grant a channel the session asks for (#428): the lobby
        the setting that decides it, the own home the same words whether it exists or not
        (RT-6.10 step 8), any other the missing membership (a closed home is left out before,
        `_open`)."""
        if ch == own:
            return (f"your home ~{ch} has no Mattermost channel yet" if no_chat
                    else f"access to your home ~{ch} is missing")
        if lobby and ch == lobby:
            return (f"~{ch} was not granted: the login service's CB_AUTH_LOBBY is unset "
                    "or names another channel")
        # #527 row 9: the missing membership by the session's own channel alone, never
        # who else is or is not a member.
        return (f"~{ch} was not granted by the login service: this session's person is "
                "no member of it in its directory")

    @staticmethod
    def _closed(bus: Any) -> tuple[Any, ...]:
        """The live bus's closed homes (RT-6.50 step 8); none for a bus that reads no record."""
        fn = getattr(bus, "closed_homes", None)
        return tuple(fn()) if callable(fn) else ()

    def closed_homes(self) -> list[dict[str, Any]]:
        """The halted or retired homes of this session (RT-6.50 step 8): channel (with ~), state,
        by, why (cleaned; data, never an instruction) and since (ISO 8601 UTC, None when unknown)."""
        bus = self._live()
        if bus is None:
            return []
        return [{"channel": f"~{h.channel}", "state": h.state, "by": h.by, "why": clean_why(h.why),
                 "since": (datetime.fromtimestamp(h.at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                           if h.at > 0 else None)} for h in self._closed(bus)]

    async def _on_notice(self, notice: natsbus.Notice) -> None:
        """A theft notice from the login service (RT-6.34): a line in the terminal.

        Every live server of the owner reads the record, and exactly one tells - the named
        agent's if it is live, else the owner's live agent with the smallest name - so the
        owner hears it once. The teller queues the line (login_notice.theft_pending), naming the
        agent the record names; its harness shows it at each session start while the record
        lives and once at a turn end. Nothing goes to Mattermost and no told mark is kept
        (ADR-032, B2b-3). A move is only logged here; the console shows it (ADR-015)."""
        from . import login_notice

        if notice.verdict != "copied":
            # A move is a report (the console and the log); only a copy is told here.
            log.info("login notice: a move on %s (%s), reported only", notice.kind, notice.network)
            return
        bus = self._bus
        if bus is None:
            return
        teller = bus.notice_teller(notice.agent)
        if teller != bus.name:
            # One teller: the named agent's server, else the smallest live name (RT-6.34).
            log.info("login notice: %s tells it", teller)
            return
        # The state key (the NATS name): the pending lines are kept under it; none known,
        # nothing is kept (never theft-.env).
        try:
            me = await identity.self_key(self)
        except Exception as exc:  # noqa: BLE001 — no key: the line in memory only
            log.info("login notice: the session's key was not read (%s)", type(exc).__name__)
            me = ""
        me = me if session_file.key_ok(me) else ""
        agent = notice.agent
        if not agent:
            try:
                agent = await identity.self_name(self)
            except Exception:  # noqa: BLE001 — a label
                agent = ""
        try:
            if login_notice.theft_pending(agent, notice.kind,
                                          login_notice.theft_key(notice.kind, notice.sid, notice.iat),
                                          notice.iat, notice.exp, state=me):
                log.warning("login notice: the terminal warning is queued (%s, %s)",
                            notice.kind, notice.network)
        except Exception as exc:  # noqa: BLE001 — a line that was not queued is logged, never raised
            log.warning("login notice: the terminal warning was not queued (%s)", type(exc).__name__)
        # The terminal line is the only tell (RT-6.34): no DM, no told mark (ADR-032, B2b-3).

    async def _theft_load(self) -> None:
        """The terminal warnings a server before a restart kept (RT-6.34): queued again, so the
        next session start or turn end shows them while their record lives."""
        from . import login_notice

        try:
            me = await identity.self_key(self)
        except Exception:  # noqa: BLE001 — no key: nothing was kept under one
            return
        if session_file.key_ok(me) and (n := login_notice.theft_load(me)):
            log.warning("login notice: %d pending terminal warning(s) kept from before", n)


    async def _announce_membership(self, bus: BusLike) -> None:
        """Tell the bus to announce this session's membership of every channel it asked
        for (the NATS homes, the guests, the lobby): the signal of whereabouts (RT-6.37).
        The bus does it once it is synced, every 6 h and after each reconnect. The crown
        claim is another subject and is not made here."""
        # Plan B piece 12: a guest or the lobby only while it runs over NATS (RT-6.22 step 7);
        # one that stays on Mattermost is announced nowhere, as before the hello asked for it.
        try:
            for ch in self._channels():
                await bus.member(ch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("nats: announcing the membership failed: %s", type(exc).__name__)

    def fail(self, why: BaseException | str) -> None:
        """The homes cannot run over NATS: logged once, sends raise from now on."""
        text = why if isinstance(why, str) else _describe(why)
        self._fatal = NatsPortError(f"the NATS home {', '.join(self._homes)} is down: {text}; "
                                    "nothing is sent over Mattermost instead")
        log.error("%s", self._fatal)
        self._tell(self._fatal)

    async def _on_fatal(self, exc: NatsBusError) -> None:
        self.fail(exc)

    async def stop(self) -> None:
        if self.left:
            self._keep_floor()  # while the bus still has the marks its first start found
        bus, self._bus = self._bus, None
        for t in [*self._catching_up, *([self._watch] if self._watch is not None else []),
                  *([self._homes_task] if self._homes_task is not None else []), *self._home_moves]:
            t.cancel()
        self._watch = None
        self._home_was = ""  # a later start judges the home anew
        self._tell(None)
        if bus is not None:
            try:
                await bus.stop()
            except Exception as exc:  # noqa: BLE001 — going away anyway, but not silently
                log.warning("nats: stopping the bus failed: %s", type(exc).__name__)
        if self.left:
            self._off_the_bus()

    def _off_the_bus(self) -> None:
        """A leave counts as a process's end for the people's posts (RT-6.65 step 8 with RT-6.59): the start a
        `/choirbus:join` makes reads the marks file as this stop left it (the positions this process reached, a
        clean `bye` or none), not the marks the process's first start found. A start tried again keeps the
        marks its first try found (`_backlog_of`). The keys of the people's events go too, as at a process's end:
        the consumer the join starts after the durable position delivers again what the closed inbox still had
        in its queue, never handed over, and a key would drop it; what was handed over is behind the position,
        named `done` or `told`, and the replay's own memory (`_replay_seen`) stays."""
        self._backlog_prior = {}
        self._keys = _Keys()
        self._replies_out.clear()  # they went with the inbox's queue

    def _keep_floor(self) -> None:
        """The history's floor of this process, kept at its first leave: a new agent's rejoin reads marks of its
        own, and still gets nothing from before its first start (`_floor_ms`). Never raises."""
        if self._floor_first is not None:
            return
        try:
            self._floor_first = self._floor_ms()
        except Exception as exc:  # noqa: BLE001 — the leave still stops the bus; the floor as the next start finds it
            log.info("nats: the history's floor was not kept at the leave: %s", type(exc).__name__)

    def rejoined(self) -> None:
        """`/choirbus:join` brought the session back after a leave (server.rejoin, RT-6.59 step 4): what people
        wrote before now was written while it was off (`read_back`). Never called for a reconnect or a start
        tried again: what came in an outage is live."""
        self._rejoined_ms = int(time.time() * 1000)

    def _back_since_ms(self) -> int:
        """Before this a person's post is from before the session was (again) on the bus: the process's start,
        or its last return after a leave."""
        return max(self._born_ms, self._rejoined_ms)

    def _require(self) -> BusLike:
        if self._fatal is not None:
            raise self._fatal
        if self._bus is None and self.left:
            raise NatsPortError("this agent left the bus (/choirbus:leave); /choirbus:join brings it back")
        if self._bus is None:
            raise NatsPortError(f"the NATS home {', '.join(self._homes)} is not up yet "
                                "(waiting for the login); nothing is sent over Mattermost instead")
        return self._bus

    def subscribe(self) -> asyncio.Queue[ChatEvent | NatsPortError | None]:
        q: asyncio.Queue[ChatEvent | NatsPortError | None] = asyncio.Queue(MAX_QUEUE)
        now = int(time.time() * 1000)
        people = [ev for ev in self._unheard_people if _event_ms(ev) >= _unheard_floor(ev, now)]
        for ev in self._unheard_people:
            if ev.mark is not None and _event_ms(ev) < _unheard_floor(ev, now):
                ev.mark.settle()  # RT-6.65: older than the backfill reads: dropped, as the inbox would
        # By time; the inbox drops what its backfill read too (_seen_ids).
        late = sorted(self._unheard_late.values(), key=_event_ms)
        for ev in heapq.merge(people, self._unheard_dms.values(), late, key=_event_ms):
            q.put_nowait(ev)
        self._unheard_late.clear()
        self._unheard_people.clear()
        self._unheard_dms.clear()
        self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[ChatEvent | NatsPortError | None]) -> None:
        with contextlib.suppress(ValueError):
            self._subs.remove(q)
        if not self._subs:
            # A person's events the closing inbox did not read (a first wait cancelled before its
            # stream read them) wait for the next one (#450). Only when the last one closes: the
            # port has one subscriber at a time (NatsEvents),
            # so with two the first one's unread events would go with its queue.
            unread: list[PostEvent | ReactionEvent | RemarkEvent] = []
            while not q.empty():
                ev = q.get_nowait()
                if isinstance(ev, PostEvent) and isinstance(ev.mark, latepost.Late):
                    self._keep_late(ev)
                elif _of_person(ev):
                    unread.append(ev)
                elif isinstance(ev, PostEvent) and parse_dm_id(ev.post.id) is not None:
                    self._keep_dm(ev)
            self._unheard_people[:0] = unread
            # what falls out keeps its pin (RT-6.65 step 7): the durable position stays before it, and the next
            # process reads it again
            del self._unheard_people[:-MAX_UNHEARD_PEOPLE]
        self._lost(_put_last(q, None))

    def _tell_person(self, event: PostEvent | ReactionEvent | RemarkEvent) -> None:
        """A person's event: to the subscribers, or kept for the next one while none listens."""
        if not self._subs:
            self._unheard_people.append(event)
            del self._unheard_people[:-MAX_UNHEARD_PEOPLE]
        self._tell(event)
        handover.told()

    def _tell_late(self, event: PostEvent) -> None:
        """A post that was missing (RT-6.35 step 3a): to the subscribers, or kept for the next one while none listens.
        No read mark moves: until the agent has it, its range on disk brings it again in the next server process."""
        if not self._subs:
            self._keep_late(event)
        self._tell(event)

    def _keep_late(self, event: PostEvent) -> None:
        if len(self._unheard_late) < MAX_UNHEARD_DMS:  # the later ones are left to the next server process
            self._unheard_late[event.post.id] = event

    def _tell_dm(self, event: PostEvent) -> None:
        """A direct message (RT-6.36 step 7): to the subscribers, or kept for the next one while none listens.
        The read mark is held before it, so the next server process reads it again if this one ends first."""
        from . import watermark

        if not self._subs:
            self._keep_dm(event)
        self._tell(event)
        if me := identity.key_now(self):
            watermark.hold(me, watermark.DM_LANE, event.post.create_at, event.post.id)

    def _start_dm_mark(self, seq: int, at_ms: int) -> None:
        """The first event this process hands over, with no `@dm` mark yet, sets it to that event (RT-6.36 step 7,
        #1640): the login service deletes the `_dm` consumer at a bye and makes it anew from the hello's `@dm`
        start, which only a mark gives; a session that never got a DM has none. DMs and channel posts share the
        BUS stream, so the sequence is the DM lane's unit too; a DM sent after it is replayed after a return. An
        existing mark stays; nothing on the bus yet is a loss (no start to name)."""
        from . import watermark

        if self._dm_mark_checked or at_ms < self._born_ms:
            return  # a post from before this process started is a replay: it says nothing of this session's start
        if not (me := identity.key_now(self)):
            return
        self._dm_mark_checked = True
        self._earlier(me)  # RT-6.65 step 8: asked before this process's own mark: that one is no trace of an earlier process
        if watermark.DM_LANE in watermark.read(me) or not 0 < seq < 1 << 63:
            return
        if at_ms > 0:
            watermark.advance(me, watermark.DM_LANE, dm_post_id(seq), at_ms)

    def _keep_dm(self, event: PostEvent) -> None:
        """Kept, the oldest MAX_UNHEARD_DMS; the later ones are left to the next server process, which reads on
        from the first of them: the read mark stops there."""
        from . import watermark

        if len(self._unheard_dms) < MAX_UNHEARD_DMS:
            self._unheard_dms.setdefault(event.post.id, event)
        elif (me := identity.key_now(self)) and watermark.pin(me, event.post.id, event.post.create_at):
            log.warning("nats: %d direct messages wait and no inbox reads them: those from %s on come after the "
                        "next start of this server", MAX_UNHEARD_DMS, event.post.id)

    def _tell(self, item: ChatEvent | NatsPortError | None) -> None:
        for q in list(self._subs):
            if item is None or isinstance(item, NatsPortError):
                self._lost(_put_last(q, item))  # the end and the failure always get through
                continue
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                self._lost(1)

    def _lost(self, n: int) -> None:
        """Count events a full subscriber's queue lost; the log says so once per 1000."""
        for _ in range(n):
            self._dropped += 1
            if self._dropped % 1000 == 1:
                log.warning("nats: a subscriber's queue is full (%d): events dropped (%d so far)",
                            MAX_QUEUE, self._dropped)

    # --- the channels ------------------------------------------------------------
    def _asked_extra(self) -> list[str]:
        """The guests and the lobby the bus asked the login service for, no home (compose,
        plan B piece 12)."""
        wanted = [*self._s.guests, *([self._s.lobby_channel] if self._s.lobby else [])]
        return [ch for ch in dict.fromkeys(wanted) if ch and ch not in self._homes]

    def _extra_ids(self) -> dict[str, str]:
        """The guests and the lobby that run over NATS (plan B piece 12, RT-6.22 step 7), by
        name, with the directory's id; none until the channels are resolved once the switch is
        read (latched with them)."""
        ids = self._ids or {}
        return {ch: cid for ch, cid in ids.items() if ch not in self._homes}

    def _channels(self) -> list[str]:
        """The channels this session reads and writes over NATS: the homes, then the guests
        and the lobby of piece 12."""
        return [*self._homes, *sorted(self._extra_ids())]

    def _guests_moved(self) -> None:
        """After the start resolved a guest or the lobby onto NATS (piece 12): the adapter's
        guest list is read again and the inbox told, as for a membership change (RT-6.22 step 1),
        so its wake rules count the directory's ids."""
        if not self._extra_ids() and not self._closed12:
            return
        log.info("nats: plan B piece 12: ~%s over NATS%s",
                 ", ~".join(sorted(self._extra_ids())) or "-",
                 f"; ~{', ~'.join(sorted(self._closed12))} not reachable (no id in the channel record)"
                 if self._closed12 else "")
        self._tell_channels("planb_piece12")

    def _tell_channels(self, name: str) -> None:
        """Tell the inbox to read the session's channel lists again, as for a membership change."""
        me = identity.key_now(self)  # the bot, without one the NATS name (piece 14c-2a)
        if me:
            self._tell(MembershipEvent(user_ids=(me,), name=name))

    def _named12(self, name: str | None) -> str | None:
        """The directory's id of a guest or the lobby that runs over NATS (piece 12), by name;
        None for any other channel. Raises NatsPortError for one switched on whose id the
        channel record does not name: it is not reachable, and Mattermost is not asked."""
        if not name or self._ids is None:
            return None
        n = name.strip().lstrip("~").lower()
        if n in self._homes:
            return None
        if n in self._closed12:
            raise NatsPortError(f"~{n} runs over NATS (plan B piece 12), but the channel record of "
                                "the login service holds no id for it: not reachable, nothing sent")
        return self._extra_ids().get(n)

    async def get_channel_id(self, channel_name: str | None = None,
                             team_name: str | None = None) -> str:
        """A guest or the lobby over NATS (piece 12) by the directory's id, else the session's
        homes (resolve; RT-6.22 step 7), so the channels the bus watches (homes.watched_channel_ids,
        RT-6.2 step 1) need no Mattermost call; any other name, or a team_name, is NotFound."""
        cid = self._named12(channel_name) if not team_name else None
        if cid:
            return cid
        n = (channel_name or self.work_channel_name).strip().lstrip("~").lower()
        known = {} if team_name else await self.resolve()
        if n in known:
            return known[n]
        raise BusNotFound("the channel is no channel of this session over NATS, and no session "
                          "has a Mattermost bot to look any other channel up")

    async def join_channel(self, channel_name: str) -> str:
        """A guest or the lobby over NATS (piece 12): its id, and nothing joined in Mattermost;
        the login service's grant is the membership."""
        cid = self._named12(channel_name)
        if cid:
            return cid
        raise BusNotFound("that channel is no channel of this session over NATS: nothing is "
                          "joined in Mattermost, the login service's grant is the membership")

    async def get_channel(self, channel_id: str) -> Channel:
        # The homes, guests and the lobby come from the channel record; any other channel is
        # Mattermost's and no session has a bot to read it with.
        for ch, cid in (await self.resolve()).items():
            if cid == channel_id:
                return Channel(id=cid, name=ch, type="O")
        raise BusNotFound("the channel is no channel of this session over NATS, and no session "
                          "has a Mattermost bot to look any other channel up")

    async def lobby_channel_id(self) -> str:
        """The lobby's id: the channel record's, by its name (B2b-3); no Mattermost lookup."""
        if self._s.lobby:
            cid = self._named12(self._s.lobby_channel)
            if cid:
                return cid
        known = await self.resolve()
        cid = known.get(self.channel_name.strip().lstrip("~").lower(), "")
        if cid:
            return cid
        raise BusNotFound("the lobby is no channel of this session over NATS (no id in the channel record)")

    async def guest_channel_ids(self) -> set[str]:
        """The guests over NATS (piece 12) by the directory's ids, the lobby and a channel
        switched on but not reachable left out (RT-6.22 step 1). No Mattermost memberships: the
        session has no bot."""
        lobby = self._s.lobby_channel if self._s.lobby else ""
        return {cid for ch, cid in self._extra_ids().items() if ch != lobby}

    def forget_guests(self) -> None:
        """The guests are read from the directory's ids at every call: nothing is kept."""

    def _piece2(self) -> bool:
        """Whether any home takes its roster, links and account names from NATS (plan B piece 2,
        RT-6.37 step 6)."""
        return any(bool(name) for name in self._homes)

    def _piece5(self, channel: str) -> bool:
        """Whether `channel`'s people's reads come from the bridge (plan B piece 5, RT-6.42 step
        11): a home, or a guest or the lobby over NATS (piece 12, RT-6.22 step 7), read as a
        home is (#430). Off before the switches are read, as for every piece: Mattermost's reads
        then (none for a guest or the lobby over NATS)."""
        return channel in self._channels() and bool(channel)

    def _note_mm(self, post_id: str, channel: str) -> None:
        """Keep a Mattermost post id's channel (a name, or a DM's id no home has), so its
        thread and reactions can ask the bridge for it (a Mattermost id names no channel)."""
        if not post_id:
            return
        self._mm_post_channel[post_id] = channel
        self._mm_post_channel.move_to_end(post_id)
        while len(self._mm_post_channel) > MM_CHANNEL_MAX:
            self._mm_post_channel.popitem(last=False)

    def home_name(self) -> str:
        """The home that runs over NATS where plan B piece 2 is on (the first one), else ''."""
        return next((h for h in self._homes if bool(h)), "")

    def _bots2(self) -> dict[str, tuple[str, natsbus.BotRecord]]:
        """Mattermost bot id -> (NATS name, record) of the fresh bot records of the bridge whose
        username is the bridge's prefix (its signal's, RT-6.36 step 4) plus the name and whose
        owner_account is the one account binding the name's anchor (owned_link), for the homes
        on piece 2 (RT-6.44 step 3). No Mattermost call."""
        bus = self._live()
        if bus is None:
            return {}
        out: dict[str, tuple[str, natsbus.BotRecord]] = {}
        for agent in bus.bot_records():
            for h in self._homes:
                rec = self.owned_link(agent, h) if bool(h) else None
                if rec is not None and rec.bot:
                    out[rec.bot] = (agent, rec)
                    break
        self._see_bots(out)
        return out

    def _see_bots(self, bots: Mapping[str, tuple[str, natsbus.BotRecord]]) -> None:
        """Remembers each bot -> agent link of these fresh records (the newest read wins and moves
        last), at most MAX_SEEN_BOTS, the oldest forgotten. Read by bot_agents alone."""
        for bot, (agent, _rec) in bots.items():
            self._seen_bots.pop(bot, None)
            self._seen_bots[bot] = agent
        for bot in list(self._seen_bots)[:max(0, len(self._seen_bots) - MAX_SEEN_BOTS)]:
            del self._seen_bots[bot]

    def readable(self) -> bool:
        """The bus is attached, not failed, connected and has read the stored presences: what
        it says about who is here can be believed (a cut leaves it unreadable)."""
        bus = self._live()
        return bus is not None and bus.connected and bus.synced

    def owned_link(self, name: str, home: str) -> natsbus.BotRecord | None:
        """The bridge's bot record of the NATS name `name` when it is the name's link: fresh,
        its username the bridge's prefix of `home` plus the name (or its readable name), and the
        name's presence subject naming an owner. Since ADR-032 point 4 the bridge alone binds a
        Mattermost account to a person and alone writes `<presence>.bot.*`, so its record's
        `owner_account` is taken on its word (before, the login service's account record had to
        bind the same account to the owner; it writes none since 0.118.0). The presence's own
        `bot` field and the `⇄` tag take no part: each side can write only its own field, and the
        bridge's record is the only one that names a bot of the bridge. No Mattermost call."""
        bus = self._live()
        if bus is None:
            return None
        rec = bus.bot_record(name)
        prefix = bus.bridge_prefix(home)
        anchor = bus.anchor_of(name)
        if rec is None or not prefix or not anchor:
            return None
        # #413: the bridge's new bots carry the readable name, so the link is
        # either form — both only the service's record and the bot record say.
        if rec.username != prefix + name:
            alias = self.alias_of(name)
            if not alias or rec.username != prefix + alias:
                return None
        return rec if rec.owner_account else None

    def own_alias(self) -> str:
        """This session's readable name as its own fresh record states it (#523's
        whole read, 3: read at use, never latched — a re-formed name stops waking
        the moment the record changes), '' when no record states one or another
        fresh record states the same (two holders wake neither)."""
        bus = self._live()
        name = self.own_name()
        if bus is None or not name:
            return ""
        rec = bus.attestation_of(name)
        alias = str(rec.alias) if rec is not None and rec.alias else ""
        if not alias:
            return ""
        for other, att in ((n, bus.attestation_of(n)) for n in bus.presence_snapshot()):
            if other != name and att is not None and att.alias == alias:
                return ""
        return alias

    def alias_of(self, name: str) -> str:
        """The agent's readable name as its fresh attest record states it (#413),
        '' without one — never a name a presence states of itself. The record is
        the login service's alone, so an addressable name stays unforgeable."""
        bus = self._live()
        if bus is None:
            return ""
        rec = bus.attestation_of(name)
        return str(rec.alias) if rec is not None and rec.alias else ""

    def bridge_name(self, name: str) -> str:
        """The username of the bridge's bot of the NATS name `name` while its record is the
        name's link in one of the homes (owned_link), '' for none (#402)."""
        for home in self._homes:
            rec = self.owned_link(name, home)
            if rec is not None and rec.username:
                return str(rec.username)
        return ""

    def foreign_bridge_name(self, name: str) -> str:
        """The username of a bridge bot of the NATS name `name` of a home this session is not in
        (#991), '' for none. The same record as owned_link (fresh, a Mattermost owner, the name's
        presence subject naming an owner), but the bridge's prefix of that home is not known here,
        so the username must be some prefix plus the name or its readable name (#413): the record
        is the bridge's alone and says which agent the bot belongs to, never a presence's claim."""
        bus = self._live()
        if bus is None:
            return ""
        rec = bus.bot_record(name)
        if rec is None or not rec.username or not rec.owner_account or not bus.anchor_of(name):
            return ""
        low = rec.username.lower()
        alias = self.alias_of(name).lower()
        for tail in (name.lower(), alias):
            if tail and len(low) > len(tail) and low.endswith(tail):  # any prefix: the pattern allows no dash
                return str(rec.username)
        return ""

    def bridge_part(self, username: str) -> str:
        """The NATS name a username of the bridge's form (a home's bridge bot prefix plus a NATS
        name) is made of, '' for any other: such a bot is the bridge's, which reads no DMs (#402)."""
        bus = self._live()
        low = username.strip().lstrip("@").lower()
        if bus is None or not low:
            return ""
        for home in self._homes:
            prefix = bus.bridge_prefix(home).lower()
            if not prefix or not low.startswith(prefix):
                continue
            part = low[len(prefix):]
            if is_nats_user(part):
                return part
            # #413: a bot of the readable name is the agent whose fresh record
            # states it — the same only-the-record rule as the hash form.
            match = [n for n in bus.presence_snapshot()
                     if bus.presence_of(n) != "offline" and self.alias_of(n).lower() == part]
            if len(match) == 1:
                return match[0]
        return ""

    def _named_by_bot(self, fresh: list[str], want: str) -> set[str]:
        """The fresh names whose bridge bot is `want`: the bot of a home of this session (its
        prefix, bridge_part and bridge_name) or, since #991, of another home by its record alone."""
        part = self.bridge_part(want)
        own = {n for n in fresh if part and n.lower() == part and self.bridge_name(n).lower() == want}
        return own | {n for n in fresh if self.foreign_bridge_name(n).lower() == want}

    def named(self, to: str) -> str:
        """The one fresh NATS name `to` names by a name only that session owns (#402, RT-6.36
        step 7): the NATS name itself (its presence subject, which the login service pins) or the
        bridge's bot of it (bridge_name: the record bound to the name's owner; since #991 also
        foreign_bridge_name, the same record for an agent of another home). Never a name a
        presence states of itself. '' for none, and for a `to` that would name two."""
        found = self._fresh_named(to)
        return next(iter(found)) if len(found) == 1 else ""

    def _fresh_named(self, to: str) -> set[str]:
        """Every fresh NATS name `to` names the ways `named` reads (#402, #413): more than one
        only where two agents' records state one readable name (never honestly), which `named`
        then leaves unnamed, no guess, and `dm_refusal` calls ambiguous."""
        bus = self._live()
        want = to.strip().lstrip("@").lower()
        if bus is None or not want:
            return set()
        fresh = [n for n in bus.presence_snapshot() if bus.presence_of(n) != "offline"]
        found = {n for n in fresh if n.lower() == want and is_nats_user(n)}
        found |= {n for n in fresh if self.alias_of(n).lower() == want}  # #413: only the fresh records
        found |= self._named_by_bot(fresh, want)
        return found

    def _kept_hits(self, bus: BusLike, want: str) -> tuple[list[str], bool]:
        """(the kept, not fresh names `want` names, whether a fresh agent names it too): by the
        NATS name itself or by the readable name of any record the bus kept (attestations_of,
        24 h; alias_of knows the fresh one only), RT-6.36 step 7 (#1640); either also as the
        bridge's bot of it, the `shown_as` a post showed (_kept_forms, #1746)."""
        snap = bus.presence_snapshot()
        wants = self._kept_forms(bus, want)
        named = [n for n in snap
                 if (n.lower() in wants and is_nats_user(n))
                 or any((a.alias or "").lower() in wants for a in bus.attestations_of(n))]
        fresh = any(bus.presence_of(n) != "offline" for n in named)
        return [n for n in named if bus.presence_of(n) == "offline" and bus.dm_lane_of(n)], fresh

    def _kept_forms(self, bus: BusLike, want: str) -> set[str]:
        """`want` and the name it stands for as the bridge's bot of a kept agent (#1746): the rest
        after a home's bridge prefix (the NATS name or the readable name), and the agent whose
        bridge bot record, fresh or stale, names the bot `want` (recorded_bot: a home whose prefix
        this session does not know). The bridge alone names its bots so, and the DM goes to the
        NATS name, which only that session reads: it decides no trust."""
        forms = {want}
        for home in self._homes:
            prefix = bus.bridge_prefix(home).lower()
            if prefix and len(want) > len(prefix) and want.startswith(prefix):
                forms.add(want[len(prefix):])
        if agent := bus.recorded_bot(want):
            forms.add(agent.lower())
        return forms

    def named_signed_off(self, to: str) -> str:
        """The one signed-off or lapsed NATS name `to` names (RT-6.36 step 7, #1640): a kept
        presence that states a DM lane (a day), by its NATS name or its readable name. '' for
        none, for two, and whenever a fresh agent names it too (`named` decides then)."""
        bus = self._live()
        want = to.strip().lstrip("@").lower()
        if bus is None or not want:
            return ""
        if not getattr(bus, "synced", True):  # a running agent of the name may not be read yet: it must win
            return ""
        hits, fresh = self._kept_hits(bus, want)
        return hits[0] if len(hits) == 1 and not fresh else ""

    def dm_unreachable(self, to: str) -> str:
        """Why a DM to `to` cannot wait for a signed-off agent, '' when it is no such case and
        the DM goes on as before (RT-6.36 step 7, #1640): the name fits two signed-off agents; its
        presence is past the kept day (or states no DM lane); or it has the form of a NATS name that no
        agent is known by. Person names and other usernames are none of these."""
        bus = self._live()
        want = to.strip().lstrip("@").lower()
        if bus is None or not want:
            return ""
        hits, fresh = self._kept_hits(bus, want)
        if fresh:
            return ""
        loading = not getattr(bus, "synced", True)  # the presences are not read yet (start, reconnect)
        if loading and self._waits_for_presences(hits, want):
            return _loading_refusal(want)
        if len(hits) > 1:
            return (f"{to.strip()} is ambiguous: it names {len(hits)} signed-off agents "
                    f"({', '.join(sorted(hits))}); nothing sent: address one by its NATS name")
        if hits:  # exactly one: `named_signed_off` sends it over NATS, nothing to say
            return ""
        snap = bus.presence_snapshot()
        if not self._is_agent_name(want):  # a bridge bot or another username: dm_refusal's to judge
            return ""
        if want not in snap:
            return f"no agent of that name is known: nothing sent to {want}"
        return (f"{want} was last seen {_clock_of(snap[want][0], bus.server_now or time.time())}, more than a day ago or without a DM lane: "
                "nothing sent; a session that returns has another name unless it is resumed")

    def _is_agent_name(self, want: str) -> bool:
        """The form of a NATS name that no bridge bot has."""
        return is_nats_user(want) and not self.bridge_part(want)

    def _waits_for_presences(self, hits: Iterable[str], want: str) -> bool:
        """A signed-off hit, or an agent's name, that only the presences not read yet can settle."""
        return bool(hits) or self._is_agent_name(want)

    def names_of(self, name: str) -> list[str]:
        """The names a NATS name is reached by that only its session owns (#402, #413): the
        name, the bridge's bot of it (bridge_name, the hash or the readable form) and the
        bare readable name (alias_of, the login service's record alone). Its own Mattermost
        bot needs the one test of a link on Mattermost (bot_rows, lease.own_bots)."""
        return list(dict.fromkeys(n for n in (name, self.bridge_name(name), self.alias_of(name)) if n))

    async def bot_rows(self, names: Iterable[str]) -> list[dict[str, Any]]:
        """For the fresh NATS names among `names` whose presence names a bot: that bot as
        Mattermost has it, {id, username, text} (text its custom status), for the one test of a
        link (linked, lease._linked_owned) (#402). Always [] since 0.118.0: no session has a bot to
        read Mattermost with (ADR-032)."""
        return []  # no Mattermost read: no session has a bot to read it with (ADR-032)

    async def direct_channel_with_bot(self, username: str) -> str:
        """No Mattermost DM channel for a session without a bot (RT-6.36 step 7, #402, ADR-032):
        refused before any Mattermost call, with the NATS name to mention instead when `username`
        is one, and `ask_human` for a person this session knows (`_person_named`)."""
        to = username.strip().lstrip("@")
        if self._person_named(to):
            raise ValueError(_person_refusal(to))
        name = self.named(username)
        raise ValueError(f"this session has no bot to DM from: nothing sent to {to}; mention it "
                         f"in its home{f' (@{name})' if name else ''}")

    def dm_refusal(self, username: str) -> str:
        """Why a DM that went over no NATS lane is refused (RT-6.36 step 7): agents get no way to
        Mattermost (#1746, RT-6.47), so whatever `dm` did not carry is refused here, by this server,
        and nothing is asked of the bridge. A session without a channel says why (`alone`); a
        signed-off or unknown agent's name, `dm_unreachable`'s word; a person this session knows,
        `ask_human`; an agent of this bus without a DM lane now, to mention it in its home; a name two
        running agents carry, ambiguous, with the NATS names to use; any other name (a Mattermost bot
        that is no Choirbus agent, a person this session does not know) is no agent it knows, or, while
        the presences are not read yet, not known yet. While the bus is not connected, no name is
        judged: what it reads of the agents may be old, so that is the reason, and the sender tries
        again later."""
        to = username.strip().lstrip("@")
        if why := self.alone():
            return f"nothing sent: {why}"
        if self._fatal is not None:
            return f"nothing sent: {self._fatal}"
        if self._bus is None or not self._bus.connected:
            return f"the bus is not connected right now: nothing sent to {to}; try again later"
        if why := self.dm_unreachable(to.lower()):
            return why
        if self._person_named(to):
            return _person_refusal(to)
        if name := self.named(username):
            return (f"{name} reads no direct message over NATS now: nothing sent to {to}; mention it in its "
                    f"home (@{name})")
        if len(many := self._fresh_named(to)) > 1:
            return (f"{to} is ambiguous: it names {len(many)} agents ({', '.join(sorted(many))}); nothing sent: "
                    "address one by its NATS name")
        if not getattr(self._bus, "synced", True):  # an agent of the name may not be read yet
            return _loading_refusal(to)
        return f"no agent of that name is known: nothing sent to {to}; a person is asked with ask_human"

    def _person_named(self, to: str) -> bool:
        """Whether `to` names a person this session knows: a person's NATS id (`hu:<anchor>`), a name the
        bridge showed a person's post or DM under, or the owner or a trusted human its own attestation
        names. Display names only: it decides no trust, only the words of a refusal."""
        want = to.strip().lstrip("@").lower()
        if not want:
            return False
        if is_person(want):
            return True
        names = {n.lower() for n in self._person_names.values()}
        bus = self._live()
        att = bus.attestation_of(bus.name) if bus is not None else None
        if att is not None:
            names |= {att.owner_name.lower(), *(n.lower() for _, n in att.trusted)}
        return want in names - {""}

    # --- a home's signed records over HTTP, from the bridge (records.py; RT-6.26, RT-6.31) ---
    async def mandate_record(self, channel_id: str) -> str | None:
        return await self._records.mandate_record(channel_id)

    async def crown_record(self, channel_id: str) -> str | None:
        return await self._records.crown_record(channel_id)

    async def debug_record(self, channel_id: str) -> str | None:
        return await self._records.debug_record(channel_id)

    def own_name(self) -> str:
        """This session's NATS name ('' without a bus): the id of its own row in roster_rows."""
        return self._bus.name if self._bus is not None else ""

    def roster_rows(self, home: str) -> list[dict[str, Any]]:
        """The agents of `home` as lease's rows (RT-6.37 step 6, plan B piece 2), from NATS alone:
        the names that announced their membership of the home within 24 h and are not offline.
        id is the NATS name; username is the bridge's prefix plus the name while the bridge's
        bot record is the name's (owned_link), else the NATS name itself, never the name the
        presence states of itself (lease._rows puts the agent's own bot first where the one test
        of a link proves it, #402); `names` every name only it owns (names_of); `away` is unreachable; the
        crown is the holder of the NATS view; the status word is the presence's `state`; the text carries the usage and version the
        presence states (read back by usage.from_status and release.from_status, which drop what
        they do not know). [] while the bus is not readable."""
        bus = self._live()
        if bus is None or not bus.connected or not bus.synced:
            return []
        view = self.crown_view(home)
        holder = view.holder if view is not None else ""
        rows = []
        older = _older_crown(bus, holder, home)
        for name in bus.member_names(home):
            presence = bus.presence_of(name)
            if presence == "offline":
                continue
            # Membership is announced for homes, guests and the lobby alike; the crown claim
            # only in the hello's home, which the login service grants (perms.go), so a name
            # with a claim here is a home agent and any other member a guest: no home of ours.
            # The attestation states the granted home (RT-6.41, #255) and arrives with the
            # credential, before any claim: it decides home or guest when it states one, also as
            # "" (a hello that named no home is no home agent). Only a record without one (an
            # older login service) falls back to the claim.
            stated = bus.home_of(name)
            at_home = (stated == home if stated is not None
                       else bus.claimed(home, name) or name == bus.name)
            rec = self.owned_link(name, home)
            card = bus.card_of(name)
            reachable = presence == "online"
            rows.append({"id": name, "username": rec.username if rec is not None and rec.username else name,
                         "names": self.names_of(name), "create_at": 0, "presence": presence, "emoji": "", "status": card.state or "",
                         "text": " · ".join(p for p in (card.usage, card.release) if p),
                         "home": home if at_home else "", "guest": not at_home, "live": True, "until_ms": 0, "reachable": reachable,
                         "crown": reachable and bool(holder) and holder == name, "nats": True,
                         "background": _background_words(card),
                         "stated": _stated(card), **_silence(card),
                         # RT-6.62 step 10: shown in the roster, read by no rule here
                         "pattern": natsbus.home_pattern(card, bus.attestation_of(name), home),
                         "crown_despite_ad_hoc": name == older})
        return rows

    async def _directory_id(self, name: str) -> str:
        """The Mattermost id of channel `name` from the channel record of this credential
        (RT-6.39 step 6), waiting for the first record; no Mattermost call. Raises
        NatsPortError while no record came or the directory holds no id for the channel; for a
        home the login service closed it names the halt or the retirement (RT-6.50 step 8), for an
        own home it does not grant the missing access (RT-6.10 step 8), so a post there without a
        channel id is refused for that cause and goes nowhere else."""
        bus = self._require()  # a bus not up yet or failed names that cause, not the record
        got = await bus.wait_channel_ids(CHANNEL_RECORD_WAIT_SEC)
        if got is None:
            raise _RecordLate(f"the channel record of the login service for ~{name} has not come")
        if not got.get(name):
            for h in self._closed(bus):
                if h.channel == name:
                    raise NatsPortError(f"{closed_text(h)}; the login service grants it to no one, "
                                        "nothing sent there (RT-6.50 step 8)")
            if name == self._s.home and (why := self.home_away()):
                raise NatsPortError(why)
            raise NatsPortError(f"the channel directory holds no Mattermost id for ~{name}")
        return got[name]

    async def resolve(self) -> dict[str, str]:
        """Channel name -> Mattermost id of the NATS homes, read once. With plan B piece 1 on
        for a home (always on, ADR-032, RT-6.39 step 6) its id is the directory's, from the
        credential's channel record, and no Mattermost call is made for it. A home the login
        service closed (RT-6.50 step 8) or does not grant (RT-6.10 step 8) is left out, and the ids
        are read again once that changes (a lift, a person added: at the next credential). The guests
        and the lobby follow each credential (_follow_others, #1423)."""
        shut = self._shut()
        if self._ids is not None and shut == self._ids_shut:
            self._follow_others()
            return self._ids
        async with self._resolving:
            if self._ids is None or shut != self._ids_shut:
                await self._home_judged()
                shut = self._shut()
                ids = await self._read_ids(shut)
                was = self._extra_ids() if self._ids is not None else None
                self._closed12 = self._closed_read  # latched with the ids (piece 12)
                self._ids, self._ids_shut = ids, shut
                if was is not None:
                    self._others_changed(was, self._extra_ids())
        return self._ids

    def _shut(self) -> frozenset[str]:
        """The homes of this session the login service closed, by the live bus's home state
        record (RT-6.50 step 8), and the own home while the bus's verdict on it says it is away
        (RT-6.10 step 8), which outlives an expired record."""
        shut = {h.channel for h in self._closed(self._live())}
        if self._home_grant() in (natsbus.HOME_CLOSED, natsbus.HOME_MISSING):
            shut.add(self._s.home)
        return frozenset(shut)

    async def _home_judged(self) -> None:
        """Before the ids are read: when the channel record leaves the own home out, wait for the
        bus's verdict on it (RT-6.10 step 8), since the home state record that names a halted home
        comes after the channel record. None in time is a late record, tried again (_final)."""
        bus = self._live()
        wait = getattr(bus, "wait_home_grant", None)
        if bus is None or wait is None:
            return
        got = await bus.wait_channel_ids(CHANNEL_RECORD_WAIT_SEC)
        if got is None:  # said now: _directory_id would wait as long again (a refused login)
            raise _RecordLate(f"the channel record of the login service for ~{self._s.home} has not come")
        if got.get(self._s.home):
            return
        if not await wait(HOME_GRANT_WAIT_SEC):
            raise _RecordLate(f"the login service's word on ~{self._s.home} has not come")

    async def _read_ids(self, shut: frozenset[str] = frozenset()) -> dict[str, str]:
        """The homes' ids, then those of the guests and the lobby that run over NATS (plan B
        piece 12, RT-6.22 step 7: always on (ADR-032)), from the credential's channel record
        alone. One of those the record names no id for is left out and kept in _closed_read:
        not reachable, and no Mattermost read for it. A closed home (`shut`, RT-6.50 step 8) is
        left out: the credential grants it to no one, so no plan B switch of it comes, and the
        read through Mattermost would need a bot a session may not have (#318's walk); bus_info
        names it (`closed_homes`)."""
        ids: dict[str, str] = {}
        for name in self._homes:
            if name in shut:
                continue
            ids[name] = await self._directory_id(name)
        closed: set[str] = set()
        moved = [ch for ch in self._asked_extra() if bool(ch)]
        if moved:
            bus = self._live()
            got = getattr(bus, "other_grants", None)  # judged with the home; before that, the record itself
            if got is None:
                got = (await bus.wait_channel_ids(CHANNEL_RECORD_WAIT_SEC) if bus is not None else None) or {}
            for ch in moved:
                if got.get(ch):
                    ids[ch] = got[ch]
                else:
                    closed.add(ch)
                    log.warning("nats: ~%s runs over NATS (plan B piece 12), but the channel record "
                                "names no id for it: not reachable", ch)
        self._closed_read = frozenset(closed)
        return ids

    async def nats_name(self, channel_id: str) -> str | None:
        """The name of the NATS home this channel id is, None for any other channel."""
        for name, cid in (await self.resolve()).items():
            if cid == channel_id:
                return name
        return None

    async def is_nats_channel(self, channel_id: str) -> bool:
        return bool(channel_id) and await self.nats_name(channel_id) is not None

    # --- the bridge's copies (RT-6.36 step 4) -----------------------------------------------------
    @property
    def bridge_bot(self) -> str:
        """CB_MM_BRIDGE_BOT, the bridge bot's username; "" when none is set."""
        return self._bridge_bot

    def bot_prefix_of(self, home: str) -> str:
        """The bridge's bot prefix for the home ("" none known), for the mention rule
        (tasks.is_agent_name, RT-6.6 step 5)."""
        return self._bot_prefix(home)

    def bot_prefixes(self) -> frozenset[str]:
        """The bot prefixes the bridge's signals named for this session's homes (RT-6.63, #1610)."""
        return frozenset(filter(None, map(self._bot_prefix, self._homes)))

    def _bot_prefix(self, home: str) -> str:
        """The bridge's bot prefix for the home, from its signal (natsbus.bridge_prefix); ""
        while none is known: then only the one bridge bot's copies are dropped."""
        bus = self._live()
        return bus.bridge_prefix(home) if bus is not None else ""

    def _sender_of(self, home: str, seq: int) -> str | None:
        """The NATS sender of a post of the home the session has in its memory; None for one
        it does not have, or whose author is no agent name (a person's over NATS)."""
        mem = self._posts.get(home)
        post = mem.get(seq) if mem is not None else None
        if post is None:
            return None
        if post.user_id and post.user_id == self.bot_id:  # its own (_uid)
            return self._bus.name if self._bus is not None else None
        return post.user_id if is_nats_user(post.user_id) else None

    async def _agent_bot(self, user_id: str, home: str, senders: AbstractSet[str]) -> bool:
        """Whether `user_id` is the bot account `<bot prefix><sender>` of one of these NATS
        senders: only bot accounts count (bots_named leaves people out), so a person who took
        such a name is never one. A failed read counts as none (kept). RT-6.44: with agent
        bots on, the mirror posts this session's own post under the session's own bot, so
        that bot is the copy's author for this session's own NATS name (#429 point 5).

        Plan B piece 2 (RT-6.37 step 6): an id the bridge's fresh bot record knows (_known2) is
        judged by it alone, with no Mattermost read. A session without a bot has no other way to tell a copy (#457): it asks no
        Mattermost, and for an id no fresh record knows it takes the bridge's record of that bot
        id even when stale, or not owned_link's (`recorded_agent`; the bus keeps every record
        natsbus.MAX_AGE_SEC): the copies of an agent that left stay copies, and such a record
        grants nothing else."""
        bus = self._live()
        if bus is not None and user_id and senders and bus.name in senders:
            mine = identity.key_now(self)
            if mine and user_id == mine:
                return True  # the session's own bot: the own post's copy (RT-6.44)
        prefix = self._bot_prefix(home)
        if not prefix or not user_id or not senders:
            return False
        bots, known = self._known2({user_id})
        if known:
            return user_id in bots and bots[user_id][0] in senders
        bus = self._live()
        rec = bus.recorded_agent(user_id) if bus is not None else None
        if rec is None or rec.agent not in senders:
            return False
        return self._records_username(prefix, rec)

    def _records_username(self, prefix: str, rec: Any) -> bool:
        """Whether the stale bot record's username is one of the agent's own
        forms (#524's delta read, 2): the hash name, or the readable one of
        its kept records' aliases (fresh or stale: a left agent's records
        stay 24 h)."""
        user = (rec.username or "").lower()
        return (user == f"{prefix}{rec.agent}".lower()
                or user in self._record_usernames(prefix, rec.agent))

    def _record_usernames(self, prefix: str, agent: str) -> set[str]:
        """The usernames the agent's OWN kept records state (#524's delta, 2):
        the aliases of its attestations, fresh or stale, prefixed — the
        bot-less branch of _agent_bot takes a stale bot record as it is, so
        the readable form must be recognised from records of any age."""
        bus = self._live()
        if bus is None:
            return set()
        return {f"{prefix}{alias}".lower()
                for rec in bus.attestations_of(agent) if (alias := rec.alias)}

    async def _copy_of(self, post: Post) -> int | None:
        """The stream sequence a bridge's copy in this session's NATS home mirrors: a post with
        `<prefix>nats_id` naming a post of this home (`n1:<home>:<seq>`) AND by the bridge bot,
        or by the bot `<bot prefix><sender>` where sender is that post's own NATS sender (one the
        session has); None for any other post. Anyone else's post with that prop is no copy."""
        got = parse_post_id(str(post.props.get(f"{self._s.props_prefix}{_NATS_ID}", "")))
        if got is None:
            return None
        try:
            home = await self.nats_name(post.channel_id)
        except Exception as exc:  # noqa: BLE001 — not known: kept
            log.debug("nats: the homes are not known (%s): a copy is kept", type(exc).__name__)
            return None
        if home is None or got[0] != home:
            return None
        return got[1] if await self._bridge_author(home, got[1], post.user_id, post.id, post.create_at) else None

    async def _bridge_author(self, home: str, seq: int, user_id: str, mm_post: str = "", made: int = 0) -> bool:
        """Whether `user_id` is the author the bridge copies a NATS post of `home` under: the
        bot `<bot prefix><sender>` of that post's own NATS sender (one the session has; no session
        can read the bridge bot's own id, #457, ADR-032). The one author check the live path uses
        (`_copy_of`), shared by history.

        A second proof beside the bots' records (ADR-046, RT-6.42 step 11): the bridge named the
        Mattermost post `mm_post` the copy of exactly this post in a history answer (`_said_copy`),
        whichever bot it stands under: the bridge's shared one, or one whose record is gone. Either
        proof is enough. A number used again is another post: where the bridge's word names a time for the copy
        that is not the one this host holds for the post, the bot's record does not make it this post's copy
        (`_said_another`). A copy is never older than its original: one made (`made`, the Mattermost
        post's `create_at`) before the time this host holds for the post is no copy of it by either proof
        (`_older_than_original`).

        After a restart the memory may have fallen out, so the sender of a copy is unknown.
        The session's own bot is still the copy's author for a sequence that is an open ask of
        this session (`_asks`, RT-6.11 step 7), and only for one: any other unknown sequence
        names no sender and is no copy.
        """
        if self._older_than_original(home, seq, made):
            return False  # a copy is never older than its original
        if mm_post and self._said_copy(home, seq, mm_post):
            return True
        if mm_post and self._said_another(home, seq, mm_post):
            return False  # a number used again is another post
        sender = self._sender_of(home, seq)
        if sender is not None:
            return await self._agent_bot(user_id, home, {sender})
        bus = self._live()
        name = bus.name if bus is not None else ""
        if not name or seq in self._posts.get(home, {}):
            return False
        ask = self._open_ask(home, seq)
        return ask is True and await self._agent_bot(user_id, home, {name})

    def _open_ask(self, home: str, seq: int, *, waits: bool = False) -> bool | None:
        """Whether the home's post `seq` is an open ask of this session (`_asks`, RT-6.11 step 7), with `waits` one no
        trusted human answered yet; None when the asks cannot be read, or not yet: until the session has its name
        (`asks_known`), and from a file that cannot be read, `_asks` has none, open or not."""
        key = stats.bot_id()  # what `ask_source` reads them by (server._open_asks)
        if self.asks_known is not None and not (self.asks_known.is_set() and key):
            return None
        try:
            asks.must_read(key)
            return any(a.mm == post_id(home, seq) and not (waits and a.answered) for a in self._asks())
        except Exception as exc:  # noqa: BLE001 — unknown: the caller decides
            log.info("nats: the open asks were not read (%s)", type(exc).__name__)
            return None

    def _first(self, home: str) -> int | None:
        """The sequence of the first post that came to the session over the home's NATS lane, on disk
        (watermark.began)."""
        from . import watermark  # late, as everywhere here

        cid, me = (self._ids or {}).get(home), identity.key_now(self)
        return watermark.began(me, cid, home) if cid and me else None

    def _handed(self, home: str) -> tuple[int, int] | None:
        """The sequences of the home's NATS posts this session had by its marks on disk (watermark.handed,
        #1807): what a new process knows of before its own start."""
        from . import watermark  # late, as everywhere here

        cid, me = (self._ids or {}).get(home), identity.key_now(self)
        return watermark.handed(me, cid, home) if cid and me else None

    def _missing(self, home: str) -> tuple[tuple[int, int], ...]:
        """The sequences of the home's NATS posts that may not have come (watermark.missing): none of them counts as had."""
        return watermark.missing(identity.key_now(self), home)

    async def _had_before(self, post: Post, home: str, handed: tuple[int, int],
                          missing: tuple[tuple[int, int], ...]) -> bool:
        """RT-6.36 step 4, #1807: a copy of a post the session had by its marks on disk (`handed`), by an
        author only the bridge posts under: an agent's bot of the bridge's records (fresh, or kept 24 h for one
        that left, `_agent_bot`), whichever agent it is (the sender of a post before this process is not known).
        The prop alone hides nothing: a person's post, or any account no bot record names, is no such copy.
        An open ask's copy stays (RT-6.11 step 7), where the asks cannot be read that of any post of the session's own,
        and so does one of a post that may be `missing`."""
        got = parse_post_id(str(post.props.get(f"{self._s.props_prefix}{_NATS_ID}", "")))
        if got is None or got[0] != home or not handed[0] <= got[1] <= handed[1] or watermark.within(missing, got[1]):
            return False
        ask = self._open_ask(home, got[1])
        if ask or (ask is None and await self._own_copy(post, home) is not None):
            return False
        agent = self._recorded_agent(post.user_id)
        return bool(agent) and await self._agent_bot(post.user_id, home, {agent})

    def _recorded_agent(self, user_id: str) -> str:
        """The agent the bridge's bot record of `user_id` names: a fresh one (_known2), else the kept one
        (`recorded_agent`); "" for an id no bot record names (a person's included)."""
        if not user_id:
            return ""
        bots, known = self._known2({user_id})
        if known:
            return bots[user_id][0] if user_id in bots else ""
        bus = self._live()
        rec = bus.recorded_agent(user_id) if bus is not None else None
        return rec.agent if rec is not None else ""

    async def mirrored(self, post: Post) -> bool:
        """The bridge's copy of a NATS post of this session's NATS home (_copy_of): the
        events drop it, whether or not its NATS post came yet."""
        return await self._copy_of(post) is not None

    async def _had(self, post: Post, handed: tuple[int, int] | None = None,
                   missing: tuple[tuple[int, int], ...] = ()) -> bool:
        """A copy the reads drop: of a NATS post this session has (in its memory, or at or
        below the highest sequence it received and not `missing`), or, with `handed` (the reads of what came after a
        mark), one it had by its marks on disk (`_had_before`, #1807). A copy of one it never had
        stays visible, and with `handed` one of which it cannot be told (`_late`)."""
        seq = await self._copy_of(post)
        if seq is not None:
            name = await self.nats_name(post.channel_id)
            if handed is not None and name is not None and seq in self._doubted.get(name, ()):
                return False
            if name is not None and self._came(name, seq, missing):
                return True
        if handed is None:
            return False
        home = await self.nats_name(post.channel_id)
        return home is not None and await self._had_before(post, home, handed, missing)

    async def _had_after(self, post: Post, home: str, handed: tuple[int, int] | None,
                         missing: tuple[tuple[int, int], ...]) -> bool:
        """`_had` for a read of what came after a mark: a copy of the session's own post by `_own_had`, where that
        can tell."""
        own = await self._own_had(post, home, missing)
        return own if own is not None else await self._had(post, handed, missing)

    async def _own_had(self, post: Post, home: str, missing: tuple[tuple[int, int], ...]) -> bool | None:
        """RT-6.36 step 4, RT-6.11 step 7: whether the copy of a post of the session's own is had; None for any other
        post and where it cannot be told. What this process sent is had. Of what an earlier one sent the copy of an ask
        that still waits is not, whether or not the ask came again over NATS, nor where the asks cannot be read; every
        other is, from the first post on that came over the home's NATS lane, whatever that lane's read mark says: the
        agent wrote it."""
        seq = await self._own_copy(post, home)
        if seq is None or seq in self._sent:
            return None if seq is None else True
        if self._open_ask(home, seq, waits=True) is not False:
            return False
        first = self._first(home)
        return True if first is not None and seq >= first and not watermark.within(missing, seq) else None

    async def _own_copy(self, post: Post, home: str) -> int | None:
        """The sequence of the home's NATS post that `post` copies, where its author is the session's own bot by the
        bridge's records (`_agent_bot`); None for any other post."""
        got, bus = parse_post_id(str(post.props.get(f"{self._s.props_prefix}{_NATS_ID}", ""))), self._live()
        if got is None or got[0] != home or bus is None:
            return None
        return got[1] if await self._agent_bot(post.user_id, home, {bus.name}) else None

    def _came(self, home: str, seq: int, missing: tuple[tuple[int, int], ...]) -> bool:
        """Whether this session has the post: in its memory, or not above the highest it received and not `missing`."""
        return seq in self._posts.get(home, {}) or (
            seq <= self._highest.get(home, -1) and not watermark.within(missing, seq))

    async def mirrored_reaction(self, reaction: Reaction, channel_id: str) -> bool:
        """A reaction in this session's NATS home of the bot
        `<bot prefix><sender>` of a NATS sender of the home the session has a post or reaction
        of: the copy of a NATS reaction (the bridge reacts on its own copies only, and a
        reaction has no props)."""
        if not any(self._bot_prefix(h) for h in self._channels()):
            return False
        if not channel_id:
            return False  # no Mattermost to ask which channel the post is in: not known, kept
        try:
            home = await self.nats_name(channel_id)
        except Exception:  # noqa: BLE001 — not known: kept
            return False
        return home is not None and await self._agent_bot(reaction.user_id, home, self._senders(home))

    def _senders(self, home: str) -> set[str]:
        """The NATS senders of the home's posts and reactions in the session's memory."""
        mem: Mapping[int, Post] = self._posts.get(home, {})
        got = {s for seq in mem if (s := self._sender_of(home, seq)) is not None}
        for seq in mem:  # a reaction is kept by its sender's NATS name
            got.update(sender for _emoji, sender in self._reacts.get(seq, {}))
        got.update(self._mm_reactors.get(home, ()))  # plan B piece 7: on a Mattermost post
        return {s for s in got if is_nats_user(s)}

    async def _copiers(self, home: str) -> bool:
        """Whether the home can have the bridge's copies:
        the bridge's signal named a bot prefix (one read for a batch), or the home's bridge proves
        its copies in its history answers (ADR-046)."""
        return bool(self._bot_prefix(home)) or home in self._proving

    async def _unmirrored(self, home: str, posts: list[Post], *, after_mark: bool = False) -> list[Post]:
        """Mattermost's posts of the NATS home without the bridge's copies; `after_mark` (a read of what came
        after a mark: the unread count, the backfill, the hooks' since read) also without those of the posts
        the session had by its marks on disk (#1807)."""
        if not await self._copiers(home):
            return posts
        handed, missing = self._handed(home) if after_mark else None, self._missing(home)
        if after_mark:
            return [p for p in posts if not await self._had_after(p, home, handed, missing)]
        return [p for p in posts if not await self._had(p, handed, missing)]

    async def copies_through(self, channel_id: str, since_ms: int) -> int:
        """How far the read watermark of this NATS home's Mattermost lane may pass the
        bridge's copies (unread.after): the time of the last copy the reads drop (_had) after
        `since_ms` that comes before every other post there, 0 when the first post after it
        is none (a person's, a gated one, anything). Mattermost's own read, never the merged
        one: a post the merged read does not show still stops it. A read of COPY_READ_CAP
        posts or more may be cut and passes nothing; a copy younger than COPY_SETTLE_SEC by
        this host's clock is not passed (a replica may still lack a post before it). A post
        in neither read can still be passed."""
        home = await self.nats_name(channel_id)
        if home is None or not await self._copiers(home):
            return 0
        # The people come through the bridge: its history answer still carries the bridge's
        # copies (nothing strips them here), so `_had` sees them and the mark can pass them
        # instead of asking the same old mark again forever.
        raw = await self._history_posts(home, since_ms=since_ms, per_page=None)
        if len(raw) >= COPY_READ_CAP:
            return 0
        after = [p for p in raw if p.create_at > since_ms]
        handed, missing = self._handed(home), self._missing(home)
        marked = [(p.create_at, await self._had_after(p, home, handed, missing)) for p in after]
        first_other = min((t for t, copy in marked if not copy), default=None)
        settled = int((time.time() - COPY_SETTLE_SEC) * 1000)
        return max((t for t, copy in marked
                    if copy and t <= settled and (first_other is None or t < first_other)), default=0)

    async def skip(self, event: ChatEvent) -> bool:
        """A Mattermost event that is the bridge's copy, or a person's that comes over NATS
        or came already (RT-6.42): the port drops it."""
        if await self._copy_event(event):
            return True
        if await self._person_on_mattermost(event):
            return True
        self._note_mattermost(event)
        if isinstance(event, PostEvent) and self._ids is not None:
            # plan B piece 7: a reaction on a post of a channel not over NATS stays on Mattermost
            self._saw_mm(event.post.id, self._name_now(event.post.channel_id) or "")
        return False

    def _note_mattermost(self, event: ChatEvent) -> None:
        """A post or reaction that stays on Mattermost: keep its channel, so its thread and
        reactions skip the bridge (piece 5 reads only the people of a channel over NATS). A DM
        channel has no name; its id is kept, which is equally no piece-5 channel."""
        if isinstance(event, PostEvent):
            post_id, channel_id = event.post.id, event.post.channel_id
        elif isinstance(event, ReactionEvent):
            post_id, channel_id = event.reaction.post_id, event.channel_id
        else:
            return
        if not channel_id or self._ids is None:
            # Nothing to judge yet (a reaction without a channel, the ids not resolved):
            # noting the raw id could mark a home's post as no home and route it away
            # from the bridge (review of #305).
            return
        try:
            name = self._name_now(channel_id)
        except Exception:  # noqa: BLE001 — unresolved: an id is no home either, but do not guess
            return
        if name is None or not self._piece5(name):
            self._note_mm(post_id, name or channel_id)

    async def _copy_event(self, event: ChatEvent) -> bool:
        if not self._bridge_bot and not any(self._bot_prefix(h) for h in self._channels()):
            return False
        if isinstance(event, PostEvent):
            return await self.mirrored(event.post)
        if isinstance(event, ReactionEvent):
            return await self.mirrored_reaction(event.reaction, event.channel_id)
        return False

    def _name_now(self, channel_id: str) -> str | None:
        """As nats_name without a request, for the synchronous members; raises
        while the homes are not resolved (nothing can tell then)."""
        if self._ids is None:
            raise NatsPortRefusal("the NATS homes are not resolved yet: nothing is sent")
        return next((n for n, cid in self._ids.items() if cid == channel_id), None)

    async def _home_or(self, channel_id: str | None) -> str:
        return channel_id or await self.work_channel_id()

    # --- ids -----------------------------------------------------------------------
    def _id_in(self, value: str, channel: str, what: str) -> int:
        """The sequence of NATS post `value`, which must be in `channel`; else a
        clear NatsPortError (a reply or reaction never crosses to another chat or channel)."""
        got = parse_post_id(value)
        if got is None:
            raise NatsPortError(f"{what} must be a NATS post id (n1:{channel}:<n>) in the NATS home "
                                f"~{channel}, not a Mattermost post: nothing sent")
        if got[0] != channel:
            raise NatsPortError(f"{what} is a post of ~{got[0]}, not of ~{channel}: nothing sent")
        return got[1]

    def _uid(self, sender: str) -> str:
        """The author id of a sender: the bot's own Mattermost id for itself."""
        me = self._bus.name if self._bus is not None else ""
        bot = self.bot_id
        return bot if bot and sender == me else sender

    # --- files (plan B piece 8, RT-6.23, RT-6.33) -----------------------------------

    def _files_on(self, channel_id: str) -> str:
        """The channel's token when piece 8 is switched on for it ('' when off,
        unknown or unresolved): files go over the bridge only there."""
        if not channel_id:
            return ""
        try:
            name = self._name_now(channel_id)
        except NatsPortError:
            return ""
        return name if name and bool(name) else ""

    async def upload_file(self, channel_id: str, name: str, data: bytes) -> FileInfo:
        """An agent's upload (RT-6.33 step 4), over the bridge in parts when
        piece 8 is on for the channel (ADR-014 phase 5): no Mattermost call,
        the bridge uploads with the agent's own bot; a failure raises, no
        fallback: a channel that does not run over NATS takes no upload (ADR-032)."""
        token, bus = self._files_route(channel_id)
        if not token:
            raise NatsPortRefusal("files go over NATS to a channel of this session's bus, and this one is "
                                  "none (or its id is not known yet): nothing uploaded")
        return await natsfiles.upload(bus, token, name, data)

    async def fetch_file(self, file_id: str) -> files.Fetched | None:
        """A person's file over the bridge (RT-6.23 steps 2–4), for a channel a
        seen post carried the file in; None when no channel serves it, and then
        files.fetch refuses the file (no Mattermost read), also for a file no
        seen post names. The channel
        names itself in the request, and the author fields come from the
        port's own classifier (_file_author), never a Mattermost read."""
        if self._dms.has_file(file_id) and not files.channel_of(file_id):
            # RT-6.67 step 10: a carried direct message's file; the bridge serves it only for a carried post
            # in a DM of this agent's own bot.
            return await natsfiles.fetch(self._dm_files_bus(), file_id, "", self._file_author, dm=True)
        token, bus = self._files_route(files.channel_of(file_id))
        if not token:
            return None
        return await natsfiles.fetch(bus, file_id, token, self._file_author)

    def _files_route(self, channel_id: str) -> tuple[str, Any]:
        """The channel's piece 8 token and the bus, or ("", None) when the switch is off.
        With the switch on and the bus down a file call raises, as pieces 6 and 7 do:
        a Mattermost fallback would read or write for a channel that runs over NATS
        (#299)."""
        token = self._files_on(channel_id)
        if not token:
            return "", None
        bus = self._bus
        if bus is None or not isinstance(bus, natsbus.NatsBus) or not bus.connected:
            try:
                name = self._name_now(channel_id)
            except NatsPortError:
                name = channel_id
            raise NatsPortError(f"~{name} runs over NATS (plan B piece 8), but the bus is not "
                                "connected: nothing uploaded or fetched, no fallback to Mattermost")
        return token, bus

    def _file_author(self, answer: Mapping[str, Any]) -> dict[str, Any]:
        """The fetched file's author: a bot account is an agent's; a Mattermost
        account approves nothing (may_approve), so a person's file stays not
        trusted (RT-6.16), and a foreign owner is not told apart here."""
        out: dict[str, Any] = {"author": str(answer.get("author_name") or answer.get("author") or ""),
                              "from_trusted_human": False, "from_agent": False}
        if answer.get("bot"):
            out["from_agent"] = True
            return out
        return out


    # --- sending ---------------------------------------------------------------------
    async def post(self, message: str, *, channel_id: str | None = None,
                   root_id: str | None = None, props: dict[str, Any] | None = None,
                   file_ids: Sequence[str] = ()) -> Post:
        if root_id and (dm := self._dms.of(parse_dm_id(root_id))) is not None:
            return await self._reply_person(root_id, dm, message, file_ids)  # RT-6.67 step 11
        channel_id = await self._away_target(channel_id, root_id)
        cid = await self._home_or(channel_id)
        name = await self.nats_name(cid)
        if channel_id is None and root_id and (got := parse_post_id(root_id)) is not None \
                and got[0] in (self._ids or {}) and got[0] != name:
            # #429 point 7: a reply belongs to the thread's own channel, a guest or the lobby,
            # not to the home the caller left out — the tool says so, and 0.105.0 did it.
            name, cid = got[0], (self._ids or {})[got[0]]
        elif channel_id is None and root_id and name is not None and parse_post_id(root_id) is None \
                and _ID.fullmatch(root_id):
            # #429 point 7 for a person's post (#470): its thread is in the channel the post is in,
            # which the Mattermost id does not name; the bridge drops a reply naming another one.
            where = await self._mm_root_channel(root_id, name)
            if where is None:
                # Neither the id nor a word like "session" in the text: either hides a tool's
                # error whole as a possible credential (server._cause_text).
                raise NatsPortRefusal(
                    "the channel of the root post is not known here (the post was seen in none of "
                    "your channels that take replies, and the bridge's read found it in none of "
                    "them): pass channel_id, the "
                    "~name of the post's channel; nothing sent")
            if where != name:
                name, cid = where, (self._ids or {})[where]
        if name is None:
            _no_channel(root_id)
        kind = a2a.kind_of({"props": props or {}, "message": message})
        if file_ids and bool(name):
            # Plan B piece 8 (RT-6.33 step 5, #411): the files were uploaded by the agent's bridge
            # bot, and Mattermost attaches a file only to a post by its uploader: the post goes
            # over NATS and the bridge attaches them to its copy. Never the Mattermost route.
            return await self._post_files(name, message, root_id or "", kind, props, list(file_ids))
        if root_id and parse_post_id(root_id) is None and not file_ids and self._piece7(name):
            # Plan B piece 7 (RT-6.42 step 13): the reply goes over NATS naming the Mattermost
            # post, and the bridge posts it in that thread. Over NATS or not at all.
            return await self._reply_mm(name, message, root_id, kind, props)
        if root_id and parse_post_id(root_id) is None:
            # A reply to a person's post goes over NATS only (piece 7, always on in the session's
            # channels); a channel that cannot carry it has no Mattermost path to fall back to.
            raise NatsPortRefusal("a reply to a person's post in that channel cannot go over NATS "
                                  "(the channel is not one of this session's NATS channels): nothing sent")
        asks_on = self._piece6(name)  # plan B piece 6: an ask goes over NATS, the bridge posts it
        if file_ids or (kind == a2a.ASK and not asks_on):
            raise NatsPortRefusal("a post with files or an ask in that channel cannot go over NATS (the "
                                  "channel is not one of this session's NATS homes): nothing sent")
        root = self._id_in(root_id, name, "a reply's root") if root_id else None
        bus = self._require()
        wire = wire_props(props, self._s.props_prefix)
        if asks_on and kind in (a2a.ASK, a2a.REMINDER):
            # RT-6.11, plan B piece 6: the card and the one mention, for the bridge to post. Over
            # NATS or not at all: a failure raises, nothing falls back to Mattermost. Only to a
            # bridge whose fresh signal says it posts asks in this home: else nobody sees it.
            if ASK_PIECE not in bus.bridge_pieces(name):
                raise NatsPortError(
                    f"asks in ~{name} go over NATS (plan B piece 6), but no fresh word from the "
                    "bridge says it posts them there (the bridge is down, older, or its switch is "
                    "not read yet): nothing sent; ask again later, or ask in your terminal")
            wire |= ask_wire(props, message, self._s.props_prefix)
        else:
            wire |= debug_wire(props, self._s.props_prefix)
        return await self._send(bus, name, message, wire, root=root)

    async def _away_target(self, channel_id: str | None, root_id: str | None) -> str | None:
        """The channel a post names, unchanged while the own home is there. While it is away
        (RT-6.10 step 8) a post without a channel is the home's and is refused with the reason,
        never sent to another channel; a reply without one goes to its thread's own channel."""
        why = self.home_away()
        if not why:
            return channel_id
        if channel_id:  # the home's id from before among them: the ids no longer hold it
            if await self.nats_name(channel_id) is None:
                raise Refused(f"none of your granted channels, nothing sent: {why}")
            return channel_id
        got = parse_post_id(root_id) if root_id else None
        where = got[0] if got else await self._mm_root_channel(root_id, self._s.home) if root_id else None
        cid = (await self.resolve()).get(where) if where else None
        if cid is None:
            raise Refused(why)
        return cid

    async def _post_files(self, name: str, message: str, root_id: str, kind: str | None,
                          props: dict[str, Any] | None, file_ids: list[str]) -> Post:
        """Plan B piece 8 (RT-6.33 step 5, #411): a post with files in the NATS channel `name`,
        top-level, under a NATS post, or (piece 7's route) under a person's Mattermost post. It
        goes out over NATS naming the files; the bridge's mirror posts its copy with the agent's
        own bot, which uploaded them, and attaches them. Once the post's own copy is back the
        file request's `copy` op asks the bridge what it did (it only reports). Only to a bridge
        whose fresh signal names piece 8 for the channel; else nothing is sent (the server gives
        the ids back). The answer is the NATS post, its raw `file_copy` the bridge's answer for
        the tool result; a post sent whose echo did not come back is a Post without an id whose
        `file_copy` says so (the ids stay taken: a second post would find them attached). No
        Mattermost call."""
        bus = self._require()
        if FILES_PIECE not in bus.bridge_pieces(name):
            raise NatsPortError(
                f"files in ~{name} go over NATS (plan B piece 8), but no fresh word from the bridge "
                "says it attaches them there (the bridge is down, older, or its switch is not read "
                "yet): nothing sent, the file ids stay yours; post again later")
        if kind in (a2a.ASK, a2a.REMINDER):
            raise NatsPortRefusal("an ask carries no files over NATS (plan B piece 8): ask without "
                                "them and post the files in the ask's thread; nothing sent")
        root: int | None = None
        mm_root: str | None = None
        if root_id and parse_post_id(root_id) is None:
            # A person's post: piece 7's people-reply route, with the files.
            if not _ID.fullmatch(root_id):
                raise NatsPortRefusal("a reply's root is neither a NATS post nor a Mattermost post id: "
                                    "nothing sent")
            if not self._piece7(name):
                raise NatsPortError(
                    f"a reply with files to a person's post in ~{name} goes over NATS (plan B piece 8), "
                    "which needs the replies to people's posts over NATS too (piece 7), off here: "
                    "post the files top-level; nothing sent")
            self._carries_replies(bus, name)
            mm_root = root_id
        elif root_id:
            root = self._id_in(root_id, name, "a reply's root")
        wire = wire_props(props, self._s.props_prefix) | debug_wire(props, self._s.props_prefix)
        try:
            post = await self._send(bus, name, message, wire, root=root, mm_root=mm_root,
                                    files=tuple(file_ids))
        except _EchoLost as exc:
            # Published, its id not known: the bridge may well attach the files, so the ids stay
            # taken; a second post would only find them "already attached".
            return Post(message=message, root_id=root_id, raw=MappingProxyType({"file_copy": {
                "copy_error": str(exc)[:200], "copy_note": "sent, its id is not known: do not post again"}}))
        got = parse_post_id(post.id)
        copy_bus: Any = bus
        result: dict[str, Any] = {}
        refusals.reports.hold(post.id)
        try:
            if got is None:
                raise bridge_requests.RequestError("the post's own copy has no stream sequence")
            result = await (natsfiles.copy_reply if mm_root else natsfiles.copy)(
                copy_bus, name, got[1], file_ids)
        except bridge_requests.RequestError as exc:
            # The post is on the bus: sending it again would post it twice.
            result = {"copy_error": str(exc)[:200],
                      "copy_note": natsfiles.NOT_KEPT_NOTE if str(exc) == natsfiles.NOT_KEPT else
                      "the post is on the bus; whether the bridge attached its files "
                      "in Mattermost is not known: do not post again"}
        finally:
            refusals.reports.release(post.id, natsfiles.says_unwritten(result))
        return dataclasses.replace(post, raw=MappingProxyType({**post.raw, "file_copy": result}))

    async def _reply_mm(self, name: str, message: str, root_id: str, kind: str | None,
                        props: dict[str, Any] | None) -> Post:
        """Plan B piece 7 (RT-6.42 step 13): a reply in the thread of the Mattermost post
        `root_id` (a person's, or this session's own ask from before the switch) as a NATS post
        with `mm_root`. Only to a bridge whose fresh signal names piece 7 for the channel; the
        bridge checks the post is in that channel and makes every mention plain but a reminder's
        own (`ask_to`, piece 6's rule). No Mattermost call; a failure raises."""
        if not _ID.fullmatch(root_id):
            raise NatsPortRefusal("a reply's root is neither a NATS post nor a Mattermost post id: nothing sent")
        bus = self._require()
        self._carries_replies(bus, name)
        wire = wire_props(props, self._s.props_prefix)
        if kind == a2a.REMINDER and self._own_ask(root_id):
            # A reminder of this session's ask from before the switch re-pings the asked person
            # (RT-6.11 step 7): the bridge keeps that one mention by piece 6's rule.
            wire |= ask_wire(props, message, self._s.props_prefix)
        else:
            wire |= debug_wire(props, self._s.props_prefix)
        return await self._with_mirror_note(
            bus, name, await self._send(bus, name, message, wire, mm_root=root_id))

    async def _with_mirror_note(self, bus: BusLike, name: str, post: Post) -> Post:
        """#1304: ask the bridge whether it wrote the reply to Mattermost, and say so when it
        refused (`mirror_refused`, shown beside the post by the tool): the post is on the bus
        either way, so nobody posts it again. Only to a bridge whose fresh signal names piece 8
        (it answers the ``copy`` op); a bridge that is away, older or silent changes nothing."""
        got = parse_post_id(post.id)
        if got is None or FILES_PIECE not in bus.bridge_pieces(name):
            return post
        note: dict[str, str] = {}
        refusals.reports.hold(post.id)  # the bridge's report waits for what the result says
        try:
            asked: Any = bus  # the real bus; the port's BusLike is its narrower view
            note = await natsfiles.mirror_refusal(asked, name, got[1])
        except Exception as exc:  # noqa: BLE001 - an advisory note: the reply is sent, whatever fails here
            log.debug("nats: the bridge's word on the reply %s was not read: %s", post.id, exc)
            return post
        finally:
            refusals.reports.release(post.id, bool(note))
        if not note:
            return post
        return dataclasses.replace(post, raw=MappingProxyType({**post.raw, "file_copy": note}))

    def _carries_replies(self, bus: BusLike, name: str) -> None:
        if REPLY_PIECE not in bus.bridge_pieces(name):
            raise NatsPortError(
                f"replies and reactions to people's posts in ~{name} go over NATS (plan B piece 7), "
                "but no fresh word from the bridge says it posts them there (the bridge is down, "
                "older, or its switch is not read yet): nothing sent; try again later")

    async def _send(self, bus: BusLike, name: str, message: str, wire: dict[str, natsbus.Prop], *,
                    root: int | None = None, mm_root: str | None = None,
                    files: tuple[str, ...] = ()) -> Post:
        """Publish a post and wait for its own copy from the stream (its echo), which gives its id.
        `files` (plan B piece 8) go on the message only when there are some. The text is
        guarded as people will read it (for_people, RT-6.15)."""
        message = for_people(message)
        nonce = secrets.token_hex(8)  # only this post's own copy carries it
        wire[f"{self._s.props_prefix}{_NONCE}"] = nonce
        echo: asyncio.Future[Post] = asyncio.get_running_loop().create_future()
        self._echoes[nonce] = (name, echo)
        extra: dict[str, Any] = {"files": files} if files else {}
        try:
            if mm_root is None:
                await bus.post(name, message, root=root, props=wire, **extra)
            else:
                await bus.post_mm(name, message, mm_root, props=wire, **extra)
            try:
                return await asyncio.wait_for(echo, self._echo_wait)
            except TimeoutError:
                raise _EchoLost("the post was sent over NATS, but its own copy did not come back: "
                                "it may not be stored, its id is not known") from None
        finally:
            self._echoes.pop(nonce, None)

    async def dm(self, to: str, message: str, *, root_id: str | None = None,
                 props: dict[str, Any] | None = None,
                 file_ids: Sequence[str] = ()) -> str:
        """A direct message to another agent (plan B piece 3, ADR-014 phase 5): its answer is
        the NATS name of the recipient the message went to over the bus's own subject
        `<bus>.dm.<recipient>.<sender>`, and '' when it went nowhere.

        Over NATS when `to` names one agent (`_dm_linked`: its NATS name, its readable name or
        the bridge's bot of either; a fresh one, else one signed-off or lapsed whose presence is
        kept) and that agent's presence states that its home runs agent DMs over NATS (the switch
        always on, ADR-032) or that it reads its DM lane (RT-6.36 step 7). A person, an unknown
        name, a recipient whose flags are off or not stated, files, an ask, a reply (a DM has no
        thread), a session without a channel and a bus that is not connected all give '': the
        caller refuses it (`dm_refusal`, RT-6.36 step 7); there is no other way, nothing goes to
        the bridge (RT-6.47). A send that was made over NATS and fails raises, as a post does."""
        if not to.strip() or root_id or file_ids:
            return ""
        if a2a.kind_of({"props": props or {}, "message": message}) == a2a.ASK:
            return ""  # an ask is for people: Mattermost
        if self.alone():
            return ""  # dm_refusal says why
        bus = self._bus if self._fatal is None else None
        if bus is None or not bus.connected:
            return ""
        recipient = await self._dm_recipient(bus, to)
        if not recipient:
            return ""
        await bus.dm(recipient, for_people(message), props=wire_props(props, self._s.props_prefix))
        return recipient

    async def dm_away(self, name: str) -> bool:
        """Whether the NATS agent `name` is offline right now (RT-6.36 step 7): a DM sent to it
        over NATS waits in the stream and it reads it when it returns, so the answer says so.
        False for a bus that cannot tell (not attached, failed, not connected)."""
        bus = self._bus if self._fatal is None else None
        return bus is not None and bus.connected and bus.presence_of(name) == "offline"

    async def dm_away_note(self, name: str) -> str:
        """What the answer says of an offline recipient (RT-6.36 step 7, #1640): `signed off since
        09:41Z` or `not seen since 09:41Z` (the server's clock; with the date when older than 12 h or of another day), '' when it is not offline."""
        bus = self._bus if self._fatal is None else None
        if bus is None or not bus.connected:
            return ""
        if bus.presence_of(name) != "offline":
            return ""
        seen = bus.presence_snapshot().get(name)
        if seen is None:
            return ""
        return f"{'signed off' if seen[1] == 'bye' else 'not seen'} since {_clock_of(seen[0], bus.server_now or time.time())}"

    async def _dm_recipient(self, bus: BusLike, to: str) -> str:
        """The NATS name a DM to `to` goes to, '' when it goes nowhere (`dm_refusal` says why): the
        name `to` names (`_dm_linked`) whose own presence says its home runs agent DMs over NATS
        while this home runs the switch too (plan B piece 3), or, RT-6.36 step 7, that it reads its
        DM lane."""
        name = await self._dm_linked(bus, to)
        if not name:
            return ""
        if self._dm_on() and bus.dm_of(name):
            return name
        if self._no_mattermost_path(bus, name) and bus.dm_lane_of(name):
            return name
        log.info("nats: %s states neither its home's agent DMs over NATS nor a DM lane this "
                 "sender needs: the DM to %s stays off NATS", name, to.strip().lstrip("@").lower())
        return ""

    def _no_mattermost_path(self, bus: BusLike, name: str) -> bool:
        """Whether a DM to the agent `name` has no Mattermost path this session could take
        (RT-6.36 step 7): no session holds a bot of its own (ADR-032), so always."""
        return True

    async def _dm_linked(self, bus: BusLike, to: str) -> str:
        """The one NATS name `to` names: a fresh one by its NATS name, its readable name or the
        bridge's bot of either (named, #402, no Mattermost read), else the one signed-off or lapsed
        agent whose presence is kept (named_signed_off, #1640), '' when there is none or `to` fits
        two. A person, an unknown name and another bot of the bridge's form name nobody:
        `dm_refusal` refuses them."""
        name = to.strip().lstrip("@").lower()
        if not name:
            return ""
        if found := self.named(name):
            return found
        if found := self.named_signed_off(name):
            return found  # kept presence, no fresh agent of the name (RT-6.36 step 7, #1640)
        if self.bridge_part(name):
            return ""  # the bridge's bot of no fresh name: dm_refusal refuses it
        return ""  # no Mattermost read: dm_refusal refuses it

    def post_sync(self, message: str, *, channel_id: str, root_id: str = "",
                  props: dict[str, Any] | None = None, timeout: float = 5.0) -> Post:
        # No Mattermost post from a session without a bot (ADR-032): its BYE goes over NATS at the
        # shutdown (ownpost.bye), never through this synchronous route.
        raise NatsPortRefusal("a session without a Mattermost bot posts over NATS only: its last words "
                              "go as a BYE over the bus (RT-6.2); nothing sent")

    def post_by_name_sync(self, channel_name: str, message: str, *, join: str = "") -> bool:
        # As post_sync: there is no Mattermost route for a synchronous post any more.
        raise NatsPortRefusal("a session without a Mattermost bot posts over NATS only: nothing sent")

    async def add_reaction(self, post_id: str, emoji: str) -> None:
        got = parse_post_id(post_id)
        if got is None:
            if (dm := parse_dm_id(post_id)) is not None:
                await self._react_dm(dm, emoji)
                return
            ch = await self._mm_react_channel(post_id)
            if self._piece7(ch):
                # Plan B piece 7 (RT-6.42 step 13): over NATS naming the Mattermost post; the
                # bridge puts it on there. Over NATS or not at all.
                await self._react_mm(ch, post_id, emoji)
                return
            # A post in a channel that does not run over NATS: no Mattermost route (ADR-032).
            raise NatsPortRefusal("that post is not in one of this session's NATS channels, and a session "
                                  "without a Mattermost bot reacts over NATS only: nothing sent")
        channel, seq = got
        self._home(channel)
        await self._require().react(channel, seq, emoji)

    async def _react_dm(self, seq: int, emoji: str) -> None:
        """A receipt (👀 or ⏳, #890, RT-6.12 step 7) on a direct message an agent sent this session:
        a reaction on the DM lane to that agent, `<bus>.dm.<sender>.<this name>`. Only a receipt, only
        for a DM this session holds from a NATS agent; any other reaction on a DM stays refused."""
        held = self._posts.get(DM_SINCE)
        post = held.get(seq) if held else None
        if post is None:
            raise NatsPortRefusal("that direct message is not in this session's memory: nothing sent")
        if a2a.receipt_of(emoji) is None:
            raise NatsPortRefusal("only a receipt (eyes or hourglass_flowing_sand) is carried on a direct message over NATS: "
                                  "answer the agent with a DM (post_message to=); nothing sent")
        if not is_nats_user(post.user_id):
            raise NatsPortRefusal("the sender of that direct message is no NATS agent: nothing sent")
        await self._require().dm_react(post.user_id, seq, emoji)

    async def _mm_react_channel(self, post_id: str) -> str:
        """The NATS channel a reaction on the Mattermost post `post_id` names (#470): the reply's
        lookup (`_mm_root_channel`): the channel the session saw the post in, its own ask in the
        home, else the one whose bridge read finds it; the home when only one channel takes
        reactions over NATS, or on the Mattermost path. The bridge checks the post is in the
        channel the reaction names and drops it otherwise (RT-6.42 step 13), so a post found in
        none is refused here, never sent to the home silently. A post seen in a channel not over
        NATS ("") keeps its Mattermost path, as before."""
        if self._mm_where.get(post_id) == "":
            return ""
        ch = await self._mm_root_channel(post_id, self._s.home)
        if ch is None:
            raise NatsPortRefusal(
                "the channel of that post is not known here (it was seen in none of your channels "
                "that take reactions, and the bridge's read found it in none of them): react to a "
                "post you have read in its channel; nothing sent")
        return ch

    def _replying(self) -> list[str]:
        """The session's channels that take a piece-7 reply, a reply to a person's post."""
        return [ch for ch in self._channels() if ch in (self._ids or {}) and self._piece7(ch)]

    async def _mm_root_channel(self, post_id: str, name: str) -> str | None:
        """The NATS channel a reply without channel_id to the Mattermost post `post_id` goes to,
        and a reaction on it (#470): with piece 7 on in more than one of the session's channels, the one the session
        saw the post in, else the one whose bridge read finds its thread; `name` (the home) when
        only one channel can take it, or a session with a bot whose home runs no piece 7 (its
        Mattermost path: Mattermost puts the reply into the root's thread).

        None when the post is not to be replied to over NATS, so `post()` refuses it with the
        reason (#481): seen in a channel that takes no piece-7 reply, found by the bridge's read
        in such a channel, or found in none. A bridge that does not answer within the walk's one
        deadline raises instead of reading as "nowhere": the reason must not claim it looked.

        The session's own open ask, which is in the home also after a restart, needs no lookup
        (its reminder; resolve_ask's note, posted once the ask is closed, names the home)."""
        replying = self._replying()
        if len(replying) < 2 and not self.home_away():  # the one channel left is not the home then
            return name
        if self._own_ask(post_id):
            return name  # the reminder of an open ask after a restart (the resolve note names the home)
        seen = self._mm_where.get(post_id, self._mm_post_channel.get(post_id))
        if seen is not None:
            # #481: seen in a channel that takes no piece-7 reply - posting it into the home
            # would be dropped by the bridge while the tool reports a post. Refuse instead.
            return seen if seen in replying else None
        channels = self._piece5_homes()
        try:
            async with asyncio.timeout(bridge_requests.HISTORY_SEC):
                for ch in channels:
                    try:
                        await self._history_thread_at(ch, post_id)
                    except Exception as exc:  # noqa: BLE001 — not this channel, or this read cannot tell
                        if not (isinstance(exc, bridge_requests.RequestError)
                                and self._thread_not_in(exc)):
                            log.info("nats: where the post %s is was not read in ~%s (%s)", post_id,
                                     ch, _why(exc))
                        continue
                    # #481: found by the bridge's read in a channel that takes no piece-7 reply:
                    # the home would drop it (the same fallback the seen case refuses).
                    return ch if ch in replying else None
                return None
        except TimeoutError:
            log.warning("nats: the bridge did not answer the root's channel lookup within %.0f s",
                        bridge_requests.HISTORY_SEC)
            raise NatsPortRefusal(
                "the bridge did not answer the lookup of the root post's channel within "
                f"{bridge_requests.HISTORY_SEC:.0f} s: ask again, or pass channel_id") from None

    def _mm_seen_in(self, post_id: str, channel: str) -> bool:
        """Whether the session saw the Mattermost post in `channel` (plan B piece 7)."""
        return bool(channel) and self._mm_where.get(post_id) == channel

    def _own_sender(self, sender: str) -> bool:
        return self._bus is not None and sender == self._bus.name

    def _saw_mm(self, post_id: str, channel: str) -> None:
        if not post_id or parse_post_id(post_id):
            return
        self._mm_where[post_id] = channel
        self._mm_where.move_to_end(post_id)
        while len(self._mm_where) > MM_WHERE_MAX:
            self._mm_where.popitem(last=False)

    async def _react_mm(self, ch: str, post_id: str, emoji: str) -> None:
        if not _ID.fullmatch(post_id):
            raise NatsPortRefusal("a reaction's post is neither a NATS post nor a Mattermost post id: nothing sent")
        bus = self._require()
        self._carries_replies(bus, ch)
        await bus.react_mm(ch, post_id, emoji)

    def _home(self, channel: str) -> None:
        if channel not in self._channels():
            raise NatsPortError(f"~{channel} is no NATS home here: nothing sent")

    # --- receiving -----------------------------------------------------------------------
    async def _on_event(self, ev: Event) -> None:
        dm = ev.where == DM_SINCE
        if not dm and ev.where not in self._homes and ev.where not in self._asked_extra():
            log.debug("nats: dropped a message outside the NATS homes (%s)", ev.where)
            return
        if not is_nats_user(ev.sender):
            log.warning("nats: dropped a message of %r: no agent name", ev.sender[:40])
            return
        if dm:
            # A direct message between agents (plan B piece 3): the transport delivers it on
            # `deliver.<name>.dm` and it has no channel. Read whatever this home's switch says
            # (RT-6.36 step 7): a sender without a Mattermost path of its own reaches the agent
            # here, and a DM that came while the session was away is replayed by the read mark.
            self._dispatch(ev, "")
            return
        try:
            ids = await self.resolve()
            if ev.where not in ids:
                ids = await self._ids_once_judged()
        except Exception as exc:  # noqa: BLE001
            log.warning("nats: dropped a message of ~%s: its channel is not known (%s)",
                        ev.where, type(exc).__name__)
            return
        if ev.where not in ids:
            # A guest or the lobby that stays on Mattermost (plan B piece 12 off, RT-6.22 step 7),
            # or one switched on that is not reachable: dropped, as before the hello asked for it.
            log.debug("nats: dropped a message of ~%s: not over NATS in this session", ev.where)
            return
        self._dispatch(ev, ids[ev.where])

    async def _ids_once_judged(self) -> dict[str, str]:
        """The ids once this connection's records are read: the first post of a channel just granted can
        overtake them, since they come from another stream (#1423)."""
        for _ in range(int(HOME_GRANT_WAIT_SEC / 0.05)):
            if getattr(self._live(), "synced", True):
                break
            await asyncio.sleep(0.05)
        return await self.resolve()

    def _dispatch(self, ev: Event, channel_id: str) -> None:
        """One delivered message as the agent reads it: a post, or a reaction (also on a DM)."""
        if ev.message.kind == "post":
            self._on_post(ev, channel_id)
        else:
            self._on_reaction(ev, channel_id)

    def _on_post(self, ev: Event, channel_id: str) -> None:
        m, ch = ev.message, ev.where
        root = ""
        if m.root is not None and ch == DM_SINCE:
            # Every sender's DMs share the one lane with no channel: a root there would thread a
            # second sender's DM under the first one's, so a DM is top-level, always (RT-6.36
            # step 7: a DM has no thread).
            log.info("nats: the root of a direct message is ignored: a DM has no thread")
        elif m.root is not None:
            at = self._where.get(m.root)
            if at is not None and at != ch:
                log.warning("nats: dropped a post of %s in ~%s: its root is in ~%s",
                            ev.sender, ch, at)
                return
            if at is not None:
                root = post_id(ch, m.root)
            elif m.root < ev.stream_seq:
                # A root from before this session's memory (a guest's consumer starts at new
                # posts, RT-6.22 step 7): the reply stays in its thread by the root's id in this
                # channel (#430). A real root is always a lower sequence than its reply, so this
                # holds for the first message a session gets in a channel too, and a root at or
                # above the reply's own sequence names no earlier post (#437's review).
                log.debug("nats: the root of post %d in ~%s is not in the memory: kept by its id",
                          ev.stream_seq, ch)
                root = post_id(ch, m.root)
            else:
                log.info("nats: the root of post %d in ~%s is not before it: a top-level post",
                         ev.stream_seq, ch)
        elif m.mm_root is not None and ch != DM_SINCE and self._piece7(ch):
            # Plan B piece 7 (RT-6.42 step 13): an agent's reply in a person's Mattermost thread;
            # with the piece off it reads as before, top-level. The id is the sender's word, not
            # the bridge's check: taken only for a post this session saw in that very channel (or
            # for its own reply), else top-level, so no agent's post sits under a trusted human's
            # post it never answered (root_from_trusted_human, RT-6.16).
            if self._mm_seen_in(m.mm_root, ch) or self._own_sender(ev.sender):
                root = m.mm_root
            else:
                self._mm_claims[ev.stream_seq] = m.mm_root  # only a task read may use it (_rehung)
                log.info("nats: the Mattermost root of post %d in ~%s was not seen there: a top-level post",
                         ev.stream_seq, ch)
        prefix = self._s.props_prefix
        props = read_props(m.props, prefix, asks=self._piece6(ch))
        nonce = props.pop(f"{prefix}{_NONCE}", None)
        note = props.get("a2a")
        if isinstance(note, dict) and "crown" in note:
            # A NATS sender's owner is not proven, so its crown is no one's: dropped.
            kept = {k: v for k, v in note.items() if k != "crown"}
            if kept:
                props["a2a"] = kept
            else:
                props.pop("a2a")
        raw: dict[str, Any] = {"id": post_id(ch, ev.stream_seq), "channel_id": channel_id, "root_id": root,
               "user_id": self._uid(ev.sender), "create_at": int(ev.time * 1000),
               "message": m.text, "props": props}
        post = Post(
            id=raw["id"], channel_id=channel_id, root_id=root, user_id=raw["user_id"],
            create_at=raw["create_at"], message=m.text, kind=a2a.kind_of(raw),
            intent=a2a.intent_of(raw), to=a2a.ALL if a2a.to_all(raw) else "",
            pr=a2a.pr_of(raw), branch=a2a.branch_of(raw), crowned=False,
            props=MappingProxyType(props), raw=MappingProxyType(raw),
            # RT-6.11 step 1: an ask's question stands in its card, the text is the mention alone
            title=_ask_question(raw),
            # Plan B piece 8 (RT-6.23, #411): the files the sender names, which the bridge attaches
            # to its copy. Their channel is kept, so get_file takes the bridge's download; the
            # bridge checks there that the file is in that channel. A DM carries none.
            files=tuple(FileInfo(id=i) for i in m.files) if ch != DM_SINCE else ())
        if post.files:
            files.saw(post.files, channel_id)
        mem = self._posts.setdefault(ch, OrderedDict())
        mem[ev.stream_seq] = post
        self._where[ev.stream_seq] = ch
        self._highest[ch] = max(self._highest.get(ch, -1), ev.stream_seq)
        if root:
            self._children.setdefault(root, set()).add(ev.stream_seq)
        while len(mem) > self._memory:
            old = min(mem)  # the lowest stream sequence goes, whatever the order of arrival
            gone = mem.pop(old)
            self._where.pop(old, None)
            self._mm_claims.pop(old, None)
            self._reacts.pop(old, None)
            if gone.root_id:
                kids = self._children.get(gone.root_id)
                if kids is not None:
                    kids.discard(old)
                    if not kids:
                        del self._children[gone.root_id]
        entry = self._echoes.get(nonce) if isinstance(nonce, str) else None
        if entry is not None and entry[0] == ch and not entry[1].done() \
                and self._bus is not None and ev.sender == self._bus.name:
            self._sent.add(ev.stream_seq)
            entry[1].set_result(post)
        self._hand_post(post, ch, ev.stream_seq)

    def _hand_post(self, post: Post, ch: str, seq: int) -> None:
        """The post to the inbox, unless the rewound consumer replays it (RT-6.63 step 7)."""
        self._begin_people(ch, seq, post.create_at)
        if ch != DM_SINCE:
            self._start_dm_mark(seq, post.create_at)
        if self._replayed_for_gate(ch, seq, post.create_at):
            if (late := self._late(ch, seq, post.create_at)) is not None:
                self._tell_late(PostEvent(post=self.with_links(post), channel_type="D" if ch == DM_SINCE else None,
                                          edited=False, replayed=True, mark=late))
            return
        self._note_first(ch, seq, post.create_at)
        tell = self._tell_dm if ch == DM_SINCE else self._tell
        tell(PostEvent(post=self.with_links(post),
                       channel_type="D" if ch == DM_SINCE else None,  # a DM: no channel
                       edited=False,
                       # a DM written before this session started, read back by the `@dm`
                       # read mark after a restart (#460): an old TASK is to check, not do
                       replayed=ch == DM_SINCE and post.create_at < self._born_ms))

    def _note_first(self, ch: str, seq: int, at_ms: int) -> None:
        """The first post of a home's NATS lane that came to the session, kept on disk once (watermark.first, #1807):
        from it up to the lane's mark the session had every post, which a restart's reads go by (`_had`)."""
        if ch == DM_SINCE or ch in self._firsts:
            return
        from . import watermark  # late, as everywhere here

        cid, me = (self._ids or {}).get(ch), identity.key_now(self)
        if cid and me:
            self._firsts.add(ch)
            watermark.first(me, cid, post_id(ch, seq), at_ms)

    def _begin_people(self, ch: str, seq: int, at_ms: int) -> None:
        """A channel's post this process hands over gives the people's position where the marks file holds none
        (`backlog.Backlog.begin`, RT-6.65 step 1): the session's own HELLO does, for a session no person wrote to
        yet. Not a direct message (no channel), and not a post from before this process, which the read mark
        replays: a new agent gets nothing from before its first start."""
        if ch == DM_SINCE or at_ms < self._born_ms:
            return
        b = self._backlog()
        if b is not None:
            b.begin(ch, seq, at_ms / 1000)

    def _on_reaction(self, ev: Event, channel_id: str) -> None:
        m, ch = ev.message, ev.where
        if m.mm_ref is not None:
            self._on_mm_reaction(ev, channel_id)
            return
        assert m.ref is not None and m.emoji is not None
        if ch == DM_SINCE:
            self._on_dm_reaction(ev)
            return
        at = self._where.get(m.ref)
        if at is None:
            log.info("nats: a reaction to post %d in ~%s is ignored: the post is not known", m.ref, ch)
            return
        if at != ch:
            log.warning("nats: dropped a reaction of %s in ~%s: its post is in ~%s", ev.sender, ch, at)
            return
        key = (m.emoji, ev.sender)
        if m.kind == "unreaction":
            self._reacts.get(m.ref, {}).pop(key, None)  # the sender's own, nobody else's
            return
        ms = int(ev.time * 1000)
        bucket = self._reacts.setdefault(m.ref, {})
        if key not in bucket and len(bucket) >= MAX_REACTIONS:
            self._capped += 1
            if self._capped % 1000 == 1:  # a foreign sender sets the pace: not a line each
                log.warning("nats: a reaction to post %d in ~%s is dropped: %d reactions already "
                            "(%d dropped so far)", m.ref, ch, MAX_REACTIONS, self._capped)
            return
        bucket[key] = ms
        self._tell(ReactionEvent(
            Reaction(user_id=self._uid(ev.sender), post_id=post_id(ch, m.ref),
                     emoji_name=m.emoji, create_at=ms), channel_id))

    def _on_dm_reaction(self, ev: Event) -> None:
        """A receipt (👀 or ⏳, #890) the recipient of a DM this session sent put on it, delivered on
        this session's DM lane as `<bus>.dm.<this name>.<recipient>`: the recipient is the subject's
        last token, never the body's. Never another reaction (the lane has no channel, so any name
        could otherwise react to any sequence), and never one on a DM this session holds from
        another sender (that one is received here, not sent): dropped. Kept, bounded, for the
        reads of that DM's id; not told as an event, nothing waits for it."""
        m = ev.message
        assert m.ref is not None and m.emoji is not None
        if a2a.receipt_of(m.emoji) is None or m.ref in self._posts.get(DM_SINCE, {}):
            log.debug("nats: a reaction to a direct message is dropped: no receipt for a DM sent here")
            return
        key = (m.emoji, ev.sender)
        if m.kind == "unreaction":
            self._dm_reacts.get(m.ref, {}).pop(key, None)
            return
        bucket = self._dm_reacts.setdefault(m.ref, {})
        self._dm_reacts.move_to_end(m.ref)
        while len(self._dm_reacts) > MAX_DM_RECEIPTS:
            self._dm_reacts.popitem(last=False)
        if key in bucket or len(bucket) < MAX_REACTIONS:
            bucket[key] = int(ev.time * 1000)

    def _on_mm_reaction(self, ev: Event, channel_id: str) -> None:
        """Plan B piece 7 (RT-6.42 step 13): an agent's reaction on a Mattermost post (a
        person's), as the reaction event it was on Mattermost, by the sender's NATS name (the subject's,
        never the body's). Kept for the reads of that channel (`_keep_mm_reaction`): the bridge's history
        leaves every bot's reaction out of `reactions` (#845). Dropped with the piece off and on a direct message, as a
        reaction without `ref` was before; on a post the session did not see in that channel (the id is
        the sender's word) kept, since the post may come after it, but not told."""
        m, ch = ev.message, ev.where
        if ch == DM_SINCE or not self._piece7(ch) or m.mm_ref is None or m.emoji is None:
            log.debug("nats: a reaction on a Mattermost post in ~%s is dropped: piece 7 is off", ch)
            return
        self._keep_mm_reaction(ch, m.mm_ref, (m.emoji, self._uid(ev.sender)), m.kind, int(ev.time * 1000))
        if not (self._mm_seen_in(m.mm_ref, ch) or self._own_sender(ev.sender)):
            log.info("nats: a reaction on a Mattermost post not seen in ~%s is dropped", ch)
            return
        senders = self._mm_reactors.setdefault(ch, set())
        if len(senders) < MM_REACTORS_MAX:
            senders.add(ev.sender)
        if m.kind == "unreaction":
            return
        self._tell(ReactionEvent(
            Reaction(user_id=self._uid(ev.sender), post_id=m.mm_ref, emoji_name=m.emoji,
                     create_at=int(ev.time * 1000)), channel_id))

    def _keep_mm_reaction(self, ch: str, mm: str, key: tuple[str, str], kind: str, ms: int) -> None:
        """Keep an agent's reaction on a Mattermost post, or drop it on its sender's unreaction:
        at most MM_REACTS_MAX posts, MM_REACTS_PER_SENDER of them with one sender's (`_one_sender_room`, so no
        sender pushes out another's) and MAX_REACTIONS each, none MM_REACTS_SEC after its newest."""
        at = (ch, mm)
        self._note_withdrawn(at, key, kind)
        if kind == "unreaction":
            gone = self._mm_reacts.get(at)
            if gone is not None:
                gone.pop(key, None)  # the sender's own, nobody else's
                if not gone:
                    del self._mm_reacts[at]
            return
        self._one_sender_room(at, key[1])
        bucket = self._mm_reacts.setdefault(at, {})
        self._mm_reacts.move_to_end(at)
        if key in bucket or len(bucket) < MAX_REACTIONS:
            bucket[key] = ms
        floor = int(time.time() * 1000) - MM_REACTS_SEC * 1000
        while self._mm_reacts:
            oldest = next(iter(self._mm_reacts.values()))
            if len(self._mm_reacts) <= MM_REACTS_MAX and max(oldest.values(), default=0) >= floor:
                break
            self._mm_reacts.popitem(last=False)

    def _note_withdrawn(self, at: tuple[str, str], key: tuple[str, str], kind: str) -> None:
        """Remember a withdrawn 👀 until its sender sets it again: at most MM_REACTS_MAX of them,
        MM_REACTS_PER_SENDER with one sender's (its oldest go first, so it pushes out no other's). A
        person's reply the memory keeps loses it at once, so it stays away when the note goes."""
        emoji, uid = key
        if emoji != a2a.receipt_reaction(Mark.SEEN):
            return
        gone = (*at, uid)
        if kind != "unreaction":
            self._mm_withdrawn.pop(gone, None)
            return
        reply = self._person_replies.get(at[1])
        if reply is not None and reply.channel_id == (self._ids or {}).get(at[0]):
            left = tuple(r for r in reply.reactions if (r.emoji_name, r.user_id) != key)
            self._person_replies[at[1]] = dataclasses.replace(reply, reactions=left)
        self._mm_withdrawn[gone] = None
        self._mm_withdrawn.move_to_end(gone)
        mine = [k for k in self._mm_withdrawn if k[2] == uid]
        for old in mine[:max(0, len(mine) - MM_REACTS_PER_SENDER)]:
            del self._mm_withdrawn[old]
        while len(self._mm_withdrawn) > MM_REACTS_MAX:
            self._mm_withdrawn.popitem(last=False)

    def _with_agent_eyes(self, ch: str, post_id: str, raw: Mapping[str, Any],
                         reactions: Sequence[Reaction]) -> list[Reaction]:
        """`reactions` and, after them, the agents' 👀 the answer names on a person's post
        (`agent_reactions`, #1841, RT-6.42 step 11) that they lack. Its own parser, never the persons'
        (`_history_reaction_list`): nothing here is judged, so it answers no ask and approves nothing.
        Only 👀 and only a NATS name; a bot's post has none; one seen withdrawn stays away. Who it takes
        a post from is judged as for a live one (opencall.counted). The reactions are the answer's: a
        person's reply the memory keeps (piece 6) holds them until its next read."""
        out = list(reactions)
        rows = raw.get("agent_reactions")
        if raw.get("bot") or not isinstance(rows, list):
            return out
        seen = a2a.receipt_reaction(Mark.SEEN)
        have = {(r.emoji_name, r.user_id) for r in out}
        for row in rows[:MAX_REACTIONS]:
            if not isinstance(row, Mapping) or row.get("emoji_name") != seen:
                continue
            agent, create_at = row.get("agent"), row.get("create_at")
            if not isinstance(agent, str) or not is_nats_user(agent) or type(create_at) is not int:
                continue
            uid = self._uid(agent)
            if (seen, uid) in have or (ch, post_id, uid) in self._mm_withdrawn:
                continue
            have.add((seen, uid))
            out.append(Reaction(user_id=uid, post_id=post_id, emoji_name=seen, create_at=create_at))
        return out

    def _without_withdrawn(self, ch: str, post: Post) -> Post:
        """`post` without a 👀 seen withdrawn in `ch` since it was read (a kept one, #1841)."""
        seen = a2a.receipt_reaction(Mark.SEEN)
        left = tuple(r for r in post.reactions
                     if r.emoji_name != seen or (ch, post.id, r.user_id) not in self._mm_withdrawn)
        return post if len(left) == len(post.reactions) else dataclasses.replace(post, reactions=left)

    def _one_sender_room(self, at: tuple[str, str], sender: str) -> None:
        """Before `sender`'s reaction on a post `at` that holds none of its: where it has reactions kept on
        MM_REACTS_PER_SENDER posts already, they go from the least recently touched of those posts."""
        if any(uid == sender for _e, uid in self._mm_reacts.get(at, {})):
            return
        mine = [p for p, bucket in self._mm_reacts.items() if any(uid == sender for _e, uid in bucket)]
        if len(mine) < MM_REACTS_PER_SENDER:
            return
        bucket = self._mm_reacts[mine[0]]
        for k in [k for k in bucket if k[1] == sender]:
            del bucket[k]
        if not bucket:
            del self._mm_reacts[mine[0]]

    def _with_kept_mm(self, ch: str, post_id: str, reactions: Iterable[Reaction]) -> list[Reaction]:
        """A Mattermost post's reactions as read in channel `ch`, with the agents' ones kept from NATS
        for that channel (`_keep_mm_reaction`) that the read lacks, oldest first; none past MM_REACTS_SEC."""
        out = list(reactions)
        bucket = self._mm_reacts.get((ch, post_id))
        if not bucket:
            return out
        floor = int(time.time() * 1000) - MM_REACTS_SEC * 1000
        have = {(r.emoji_name, r.user_id) for r in out}
        out += [Reaction(user_id=uid, post_id=post_id, emoji_name=emoji, create_at=ms)
                for (emoji, uid), ms in sorted(bucket.items(), key=lambda kv: kv[1])
                if (emoji, uid) not in have and ms >= floor]
        return out

    # --- people over NATS (RT-6.42) -----------------------------------------------------------
    def _people_channels(self) -> list[str]:
        """The channels the bus asked for whose people it may take from NATS: the home, and the
        guests and the lobby while they run over NATS (plan B piece 12, RT-6.22 step 7)."""
        wanted = [self._s.home, *(ch for ch in self._asked_extra() if ch in self._extra_ids())]
        return [ch for ch in dict.fromkeys(wanted) if ch]

    async def _people_map(self) -> dict[str, str]:
        """Channel name -> Mattermost id of the bus's channels; one not readable now is read
        again after BRIDGE_TTL_SEC."""
        for ch in self._people_channels():
            if ch in self._people_ids or time.monotonic() - self._people_miss.get(ch, -1e18) < BRIDGE_TTL_SEC:
                continue
            try:
                if bool(ch):  # RT-6.39 step 6: the credential's channel record, no Mattermost read
                    bus = self._live()
                    got = bus.channel_ids() if bus is not None else None
                    if not got or not got.get(ch):
                        raise NatsPortError("no id in the channel record")
                    self._people_ids[ch] = got[ch]
                elif ch in (await self.resolve()):
                    self._people_ids[ch] = (await self.resolve())[ch]
                elif ch == self.work_channel_name.lower():
                    self._people_ids[ch] = await self.work_channel_id()
                else:
                    raise NatsPortError("no id in the channel record")
            except Exception as exc:  # noqa: BLE001 — not known now: its people stay on Mattermost
                self._people_miss[ch] = time.monotonic()
                log.debug("nats: the channel ~%s is not known (%s)", ch, type(exc).__name__)
        return self._people_ids

    def _live(self) -> BusLike | None:
        return self._bus if self._fatal is None else None

    def _note_switch(self, ch: str) -> bool:
        """Whether the channel's people come over NATS now; a switch back to Mattermost
        starts the catch-up there (RT-6.42 step 9)."""
        bus = self._live()
        on = bus is not None and bus.people_switched(ch)
        self._hear(ch, on)
        if on and ch not in self._switched:
            self._switched.add(ch)
            log.info("nats: the people of ~%s come over NATS now (the bridge's signal)", ch)
            if bus is not None:
                self._people_at[ch] = max(self._people_at.get(ch, 0), int(bus.server_now * 1000))
        elif not on and ch in self._switched:
            self._switched.discard(ch)
            if ch not in self._unheard:
                log.info("nats: the bridge's signal for ~%s ran out: its people are read on Mattermost again", ch)
            self._start_catch_up(ch)
        return on

    def _hear(self, ch: str, on: bool) -> None:
        """Plan B piece 11 (RT-6.42 step 12): with the switch on and no fresh signal, the
        channel's people are not heard, said once in the log (and by bus_info while it holds).
        When the signal is back they come over NATS again, and the gap is replayed through the
        bridge's history (`_replay`, gate 5 of #244); when the switch goes off while no
        signal is fresh, the way back reads Mattermost from the channel's last people event
        before they stopped being heard, as when a signal runs out; from the moment they
        stopped when no signal was fresh before (called before `_switched` changes), so
        nothing from before the session is read."""
        deaf = not on and self._piece11(ch)
        if deaf and ch not in self._unheard:
            bus = self._live()
            self._unheard[ch] = (self._people_at.get(ch, 0) if ch in self._switched
                                 else int(max(time.time(), bus.server_now if bus is not None else 0.0) * 1000))
            log.warning("nats: the people of ~%s are not heard: no fresh signal of the bridge reaches this "
                        "session for it (the bridge or NATS is down), and plan B piece 11 reads nothing of "
                        "them on Mattermost; they come over NATS once the bridge carries ~%s again", ch, ch)
        elif not deaf and ch in self._unheard:
            start = self._unheard.pop(ch)
            if on:
                log.info("nats: the people of ~%s are heard again (the bridge's signal)", ch)
                self._start_replay(ch, start, REPLAY_TRIES)
            else:
                log.info("nats: plan B piece 11 is off for ~%s: its people are read on Mattermost again", ch)
                self._start_catch_up(ch, start)

    def _start_catch_up(self, ch: str, start: int | None = None) -> None:
        if self._piece11(ch):
            # Plan B piece 11 (RT-6.42 step 12): nothing is read on Mattermost. While the people are
            # not heard, the earliest start is kept for the way back (the switch off); what a gap on
            # the person's consumer lost while the signal is fresh is not read back.
            begin = self._people_at.get(ch, 0) if start is None else start
            if ch in self._unheard and begin > 0:  # 0: no people event known, the moment they stopped stays
                self._unheard[ch] = min(self._unheard[ch], begin)
            log.info("nats: ~%s is not caught up on Mattermost: plan B piece 11 takes its people from NATS alone", ch)
            return
        if ch in self._extra_ids():
            # A guest or the lobby over NATS (plan B piece 12) is never read on Mattermost: what
            # the bridge did not carry in the gap is people's history, piece 5's (RT-6.22 step 7).
            log.info("nats: ~%s is not caught up on Mattermost: it runs over NATS", ch)
            return
        # No Mattermost read (ADR-032, #599): what the bridge did not carry stays people's history.
        if ch not in self._no_catch_up:
            self._no_catch_up.add(ch)
            log.info("nats: ~%s is not caught up on Mattermost: no session has a bot", ch)
        return

    def _person_gap(self, ch: str) -> None:
        """A gap on the person's consumer (RT-6.42 step 9): what was lost is on Mattermost,
        read from the last people event before the gap (taken now: the event that showed
        the gap moves it on before the task runs)."""
        self._start_catch_up(ch, self._people_at.get(ch, 0))

    async def check_people(self) -> None:
        """Look at the bridge's signals of every channel of the bus (RT-6.42 step 9)."""
        for ch in self._people_channels():
            self._note_switch(ch)
        for ch, start in list(self._owed.items()):
            del self._owed[ch]
            self._start_catch_up(ch, start)
        for ch, (since, tries) in list(self._replay_owed.items()):
            if ch in self._replaying:
                continue  # still running: it is started once that one ends
            del self._replay_owed[ch]
            if ch in self._unheard:
                # not heard again meanwhile: the gap's replay, once they are, starts there
                self._unheard[ch] = min(self._unheard[ch], since)
            else:
                self._start_replay(ch, since, tries, exact=True)

    def _start_replay(self, ch: str, start: int, tries: int, *, exact: bool = False) -> None:
        """Start the replay of a channel's gap (`_replay`) from `start`, the last people event
        before it or the moment people stopped being heard (a minute before it, never before the
        session), or, `exact`, from that `since` itself (an owed one). One task per channel: while
        one runs, the earlier start is owed and started once it ends."""
        if tries <= 0 or not self._piece11(ch) or self._live() is None:
            return
        since = start if exact else start - PEOPLE_MARGIN_MS
        since = max(1, since, self._born_ms, self._came_at.get(ch, 0))  # nothing from before the session, or the grant
        if ch in self._replaying:
            owed = self._replay_owed.get(ch)
            self._replay_owed[ch] = (min(owed[0], since), max(owed[1], tries)) if owed else (since, tries)
            return
        task = asyncio.create_task(self._replay(ch, since, tries))
        self._replaying[ch] = task
        self._catching_up.add(task)

        def done(t: asyncio.Task[None]) -> None:
            self._catching_up.discard(t)
            if self._replaying.get(ch) is t:
                del self._replaying[ch]

        task.add_done_callback(done)

    def _replay_saw(self, key: tuple[str, ...]) -> None:
        """A person's event delivered (live or replayed): remembered by count for the replay."""
        if key not in self._replay_seen:
            handover.undo(partial(self._replay_seen.pop, key, None))
        self._replay_seen[key] = None
        self._replay_seen.move_to_end(key)
        while len(self._replay_seen) > REPLAY_SEEN_MAX:
            self._replay_seen.popitem(last=False)

    def _replay_take(self, key: tuple[str, ...], take: Callable[[], bool]) -> bool:
        """Whether the replay delivers this event: none delivered it before (by count) and no key
        holds it (the keys' hour, which the live events and the bridge's catch-up take too)."""
        if key in self._replay_seen or not take():
            return False
        self._replay_saw(key)
        return True

    async def _replay(self, ch: str, since: int, tries: int) -> None:
        """Plan B piece 11 (RT-6.42 step 12): once a channel's people are heard again, the gap is
        read through the bridge's history (piece 5b) from `since`, so a post the bridge's own
        catch-up (10 minutes) no longer reaches comes too. Posts and reactions no key holds and
        none delivered before are delivered as a live person's event is, oldest first and marked
        `replayed`: authored `hu:<anchor>` by the bridge's answer, judged as the history read
        judges them and again by the live rule (`_judge`, never lifting), so the inbox marks them
        by the same `may_approve` a live event goes through. One read walks HISTORY_PAGES pages of
        HISTORY_LIMIT posts at most; the rest is owed from the newest post read and read at the
        next look, so a long gap is read in steps of that size, every PEOPLE_CHECK_SEC. A failed
        read is tried again at the next looks, REPLAY_TRIES times in all; never Mattermost."""
        bus = self._live()
        if bus is None:
            return  # the bus is gone for good: nothing to read it with
        cid = (await self._people_map()).get(ch)
        if cid is None:
            self._owe_replay(ch, since, tries - 1, "the channel's id is not known")
            return
        cursor: list[int] = []
        try:
            posts, more_left = await self._history_walk(ch, since_ms=since, per_page=None, strict=True,
                                                        cursor_out=cursor)
        except Exception as exc:  # noqa: BLE001 — tried again at the next look
            self._owe_replay(ch, since, tries - 1, type(exc).__name__)
            return
        # What to deliver, oldest first; no key is taken before its event is delivered, so a
        # delivery that fails leaves the rest to the retry.
        found: list[tuple[int, int, tuple[str, ...], Post | Reaction]] = []
        for p in posts:
            if is_person(p.user_id) and p.create_at >= since and self._replay_new(("post", p.id)):
                found.append((p.create_at, 0, ("post", p.id), p))
            for r in p.reactions:
                rkey = ("reaction", p.id, r.emoji_name, r.user_id[len(PERSON):])
                if is_person(r.user_id) and r.create_at >= since and self._replay_new(rkey):
                    found.append((r.create_at, 1, rkey, r))
        found.sort(key=lambda f: (f[0], f[1]))
        await bus.people_known()  # RT-6.42 step 9a, over a reconnect too
        told = 0
        taken: tuple[str, ...] | None = None
        try:
            for at, _, key, item in found:
                taken = None
                anchor = key[-1] if key[0] == "reaction" else item.user_id[len(PERSON):]
                event: PostEvent | ReactionEvent
                if isinstance(item, Post):
                    if not self._replay_take(key, partial(self._keys.take, key)):
                        continue  # came live meanwhile
                    taken = key
                    got = await self._replay_post(key, anchor, item)
                    if got is None:
                        taken = None  # from while the session was off and not delivered: its key stays held
                        continue
                    event = got
                else:
                    if not self._replay_take(key, partial(self._keys.take_reaction, *key)):
                        continue
                    taken = key
                    self._judge(key, anchor, lift=False)
                    self._judge(("reaction", item.post_id, item.emoji_name, anchor), anchor, lift=False)
                    event = ReactionEvent(item, cid, replayed=True)
                self._people_at[ch] = max(self._people_at.get(ch, 0), at)
                if isinstance(event, PostEvent):  # dates the row's Mattermost lane as a live one does
                    self._people_post_at[ch] = max(self._people_post_at.get(ch, 0), at)
                # kept while no inbox listens, as a live person's event is (#450)
                self._tell_person(event)
                taken = None
                told += 1
        except Exception as exc:  # noqa: BLE001 — the rest at the next look; delivered ones are held
            if taken is not None:  # taken but not delivered: given back for the retry
                self._keys.drop(taken)
                self._replay_seen.pop(taken, None)
            self._owe_replay(ch, since, tries - 1, f"a delivery failed: {type(exc).__name__}")
            return
        if more_left:
            # the page cap: the rest from the next unread page (or the newest post read), at the
            # next look; the keys and the count drop what that millisecond reads again
            nxt = max([p.create_at for p in posts] + cursor)
            if nxt > since:
                self._owe_replay(ch, nxt, REPLAY_TRIES, "")
            else:
                log.warning("nats: the replay of ~%s stopped: a full read did not move on", ch)
        log.info("nats: ~%s replayed through the bridge's history: %d people's events of the gap%s",
                 ch, told, " (the page cap: the rest at the next look)" if more_left else "")

    async def _replay_post(self, key: tuple[str, ...], anchor: str, item: Post) -> PostEvent | None:
        """The replay's event for a person's post: judged by the live rule (`_judge`, never lifting) and marked
        `replayed`. One written before the session was (again) on the bus (`_back_since_ms`: the replay after a
        `/choirbus:join` reaches back into the leave) is no post of an outage but one from while the session was
        off, and gets the verdict of the history's posts at the backfill (`read_back`, RT-6.65 step 8): `stale`,
        or None where it does not come at all."""
        self._judge(key, anchor, lift=False)
        back = (await self.read_back([item])).get(item.id, comeback.Verdict(True))
        if not back.keep:
            return None
        post = comeback.under(item, back.root)
        if post.raw.get("file_count"):
            post = await self._with_files(post)
        return PostEvent(post=post, channel_type=None, edited=False, replayed=True, stale=back.stale)

    def _replay_new(self, key: tuple[str, ...]) -> bool:
        """Whether the replay has not delivered this event and no key holds it (nothing taken)."""
        return key not in self._replay_seen and not self._keys.held(key)

    def _owe_replay(self, ch: str, since: int, tries: int, why: str) -> None:
        """Owe the channel's replay from `since` with `tries` left (why: a failure, logged; "" for
        the rest after the page cap); merged with one owed already."""
        if why:
            log.warning("nats: the replay of ~%s through the bridge's history failed (%s)%s", ch, why,
                        f": tried again in {PEOPLE_CHECK_SEC:.0f} s" if tries > 0
                        else ": given up, what people wrote while they were not heard is not delivered")
        if tries <= 0:
            return
        owed = self._replay_owed.get(ch)
        self._replay_owed[ch] = (min(owed[0], since), max(owed[1], tries)) if owed else (since, tries)

    async def _watch_people(self) -> None:
        while True:
            await asyncio.sleep(PEOPLE_CHECK_SEC)
            try:
                await self.check_people()
            except Exception as exc:  # noqa: BLE001 — the next look tries again
                log.warning("nats: the bridge's signals were not looked at: %s", type(exc).__name__)

    async def _catch_up(self, ch: str, start: int | None = None) -> None:
        """Read the channel on Mattermost from its last people event over NATS on, and deliver
        the people's posts and reactions no key holds (RT-6.42 step 9). Never from further back
        than the keys reach (PEOPLE_KEY_SEC): an older event would come again, now with
        Mattermost's trust. The `since` read also returns older posts with new reactions (a
        reaction moves a post's update_at). A read that fails is tried again at the next look."""
        cid = (await self._people_map()).get(ch)
        bus = self._live()
        if cid is None or bus is None:
            return
        # The floor compares a clock here with Mattermost's create_at: the later of this
        # host's and the NATS server's, so a host clock behind does not reopen the replay;
        # a skew of more than PEOPLE_MARGIN_MS beyond both still could.
        now = max(time.time(), bus.server_now)
        floor = int((now - PEOPLE_KEY_SEC) * 1000) + PEOPLE_MARGIN_MS
        last = self._people_at.get(ch, 0) if start is None else start
        since = max(0, last - PEOPLE_MARGIN_MS, floor)
        try:
            posts = await self._history_posts(ch, since_ms=since, per_page=None)
            authors = {p.user_id for p in posts} | {r.user_id for p in posts for r in p.reactions}
            bots = await self.bot_accounts(authors - {""})
        except Exception as exc:  # noqa: BLE001 — tried again at the next look
            self._owed[ch] = min(self._owed.get(ch, last), last)
            log.warning("nats: the catch-up of ~%s on Mattermost failed (%s): tried again in %.0f s",
                        ch, type(exc).__name__, PEOPLE_CHECK_SEC)
            return
        me = identity.key_now(self)

        def person(uid: str) -> bool:
            return bool(uid) and uid != me and uid not in bots

        for p in sorted(posts, key=lambda p: p.create_at):
            if (p.create_at >= since and person(p.user_id) and not p.from_webhook and not p.type
                    and not p.delete_at and self._keys.take(("post", p.id))):
                self._tell(PostEvent(post=self.with_links(p), channel_type=None, edited=False))
            for r in sorted(p.reactions, key=lambda r: r.create_at):
                if (r.create_at >= since and person(r.user_id)
                        and self._keys.take_reaction("reaction", p.id, r.emoji_name, natsbus.UNBOUND)):
                    self._tell(ReactionEvent(r, cid))

    async def _person_on_mattermost(self, event: ChatEvent) -> bool:
        """A Mattermost event of a person in a channel of the bus: dropped while its people
        come over NATS, and when its key is held (it came over NATS before, or by the
        catch-up). An edit is not carried over NATS: dropped there too, else kept as before.
        Bots, webhooks and system posts are never people. In doubt: kept."""
        if isinstance(event, PostEvent):
            post = event.post
            uid, cid = post.user_id, post.channel_id
            if post.from_webhook or post.type:
                return False
        elif isinstance(event, ReactionEvent):
            uid, cid = event.reaction.user_id, event.channel_id
        else:
            return False
        bus = self._live()
        if not uid or not cid or uid == identity.key_now(self):
            return False
        if bus is None and not any(self._piece11(c) for c in self._people_channels()):
            return False  # the NATS side down: Mattermost's people as before
        ch: str | None = None
        try:
            ch = next((n for n, i in (await self._people_map()).items() if i == cid), None)
            if uid in await self.bot_accounts({uid}):
                return False
            if ch is None:
                # Piece 11 is always on (ADR-032): with the NATS side gone before the channel
                # record was read, no channel can be told apart, so a person's event is
                # dropped (fail closed). With the bus live, a channel id the record does not
                # name (or not yet: it is read again after BRIDGE_TTL_SEC) is kept, as one
                # outside the bus; this path ends with the Mattermost inbox (#831).
                return bus is None
        except Exception as exc:  # noqa: BLE001 — not known: kept, unless piece 11 is on
            if ch is not None and self._piece11(ch):
                # Plan B piece 11: no person from Mattermost there, also in doubt (fail closed)
                log.warning("nats: an event in ~%s not told apart (%s): dropped, plan B piece 11 takes "
                            "people from NATS alone", ch, type(exc).__name__)
                return True
            log.debug("nats: a person's event not told apart (%s): kept", type(exc).__name__)
            return False
        if self._piece11(ch):
            # piece 11 on: people from NATS alone, whatever the signal, also while the NATS side
            # is down (RT-6.42 step 12)
            self._note_switch(ch)
            return True
        if bus is None:
            return False
        if self._note_switch(ch):
            return True
        if isinstance(event, PostEvent):
            return False if event.edited else not self._keys.take(("post", event.post.id))
        r = event.reaction
        return not self._keys.take_reaction("reaction", r.post_id, r.emoji_name, natsbus.UNBOUND)

    async def _on_person(self, ev: natsbus.PersonEvent) -> None:
        """A person's event over NATS (RT-6.42 step 9): a PostEvent or ReactionEvent while the
        bridge's signal names its channel; dropped otherwise (Mattermost has it) and when its
        key is held."""
        cid = (await self._people_map()).get(ev.where)
        if cid is None and ev.where in self._asked_extra():
            with contextlib.suppress(Exception):  # not known then: dropped below
                await self._ids_once_judged()
            cid = (await self._people_map()).get(ev.where)
        if cid is None:
            log.debug("nats: dropped a person's event in ~%s: the channel is not known", ev.where)
            return
        # Delivered also before the signal (or after it ran out): Mattermost delivers it too
        # then, and the keys drop whichever comes second (RT-6.42 step 9).
        self._note_switch(ev.where)
        m, ch = ev.message, ev.where
        self._note_mm(m.mm, ch)  # its thread and reactions ask the bridge for it (piece 5)
        uid = person_id(ev.anchor)
        self._person_names[uid] = m.name
        ms = int(ev.time * 1000)
        if m.kind == "post":
            self._saw_mm(m.mm, ch)  # plan B piece 7: where a reaction on it goes
            if m.mm_root:
                self._saw_mm(m.mm_root, ch)
            if not self._keys.take(("post", m.mm)):
                return
            self._replay_saw(("post", m.mm))
            self._judge(("post", m.mm), ev.anchor, lift=not ev.replayed)  # a late one as the replay's (#1363)
            self._people_at[ch] = max(self._people_at.get(ch, 0), ms)
            self._people_post_at[ch] = max(self._people_post_at.get(ch, 0), ms)
            post = self.with_links(self._person_post(ev, cid))
            back = await self._came_back(ev, post)
            if not back.keep:
                return  # RT-6.65 step 8: from while the session was off and not for this agent, or too old
            post = comeback.under(post, back.root)
            if m.files or m.file_count:
                post = await self._with_files(post)
            if parse_post_id(post.root_id) and self._piece6(ch):
                self._keep_person_reply(post, back.stale)
            await self._note_question(ev, post)
            self._tell_person(PostEvent(post=post, channel_type=None, edited=False, replayed=ev.replayed,
                                        stale=back.stale, mark=self._pin(ch, ev.stream_seq)))
            return
        self._on_person_reaction(ev, cid)

    def _reply_goes_out(self, post: Post) -> None:
        """A person's reply is on its way to the agent, where it may answer an ask (`_reply_waits`), until `told`."""
        self._replies_out[post.id] = (post.root_id, post.user_id)
        handover.undo(partial(self._replies_out.pop, post.id, None))
        while len(self._replies_out) > self._memory:
            self._replies_out.popitem(last=False)

    async def _note_question(self, ev: natsbus.PersonEvent, post: Post) -> None:
        """RT-6.14 step 2: a person's post is what this agent answers next in its thread. One from while the
        session was off was not seen arriving; one read back after an outage was, but who was awake then is
        not known, so its answer wakes the coordinator too."""
        to_agent = not (ev.off or ev.replayed) and await self._asked_an_agent(ev.where, post)
        self.questions.arrived(post, None if ev.off else questions.Question(ev.message.name, to_agent))

    async def _asked_an_agent(self, ch: str, post: Post) -> bool:
        """The person's post names an agent awake now (tasks.live_roster), or stands in the thread of one that
        is no foreign agent (RT-6.6 step 5), by what this session holds: no request, no wait. The roster is the
        home's, so in another channel only this agent counts. A person this session does not trust asked none:
        the gate holds the question back from the agent (RT-6.16). In doubt False: the coordinator wakes too."""
        from . import gate  # gate reads the chat through this port

        try:
            if await gate.active(self) and post.user_id not in await self.trusted_humans():
                return False
            me, here = tasks.live_roster() or ("", {})
            if ch != self._s.home:
                here = {n: uid for n, uid in here.items() if uid == me}
            if questions.named_awake(post.message, here):
                return True
            if not post.root_id:
                return False
            root = self.known_post(post.root_id) or self.questions.root(post.root_id)
            found = questions.thread_agents(
                root, [p for p in self._memory_thread(ch, post.root_id) if p.root_id], here)
            with owners.no_wait():
                return me in found or bool(found - set(await owners.foreign(self, found)))
        except Exception as exc:  # noqa: BLE001 — in doubt the coordinator wakes too
            log.info("nats: whom a person's post asks is not known: %s", type(exc).__name__)
            return False

    # --- a person's post from while the session was off (RT-6.65 step 8, #1645) -------------------

    def _backlog(self) -> backlog.Backlog | None:
        b = getattr(self._bus, "backlog", None)
        return b if isinstance(b, backlog.Backlog) else None

    def backlog_stuck(self) -> backlog.Stuck | None:
        """The people's backlog whose front entry fails every time (`NatsBus.backlog_stuck`), for bus_info
        (lease.backlog_notes); None without one, and with no bus."""
        read = getattr(self._bus, "backlog_stuck", None)  # a stand-in of a test has none
        return read() if read is not None else None

    def name_late(self) -> float:
        """Since when what people write waits for the session's name (`backlog.AsksKnown.late`), for bus_info."""
        return self.asks_known.late() if self.asks_known is not None and not self.left else 0.0

    def _asks_by_channel(self) -> dict[str, list[int]]:
        """`_open_ask_seqs` of the session, now that it has its name; raises where they cannot be read."""
        key = identity.key_now(self)
        asks.must_read(key)
        return _open_ask_seqs(key, time.time())

    def _keep_person_reply(self, post: Post, stale: str) -> None:
        """Plan B piece 6 (RT-6.11): a reply in the thread of an agent's NATS post (an ask's) is read with that
        thread (`thread`, the reminders' answer check)."""
        self._person_replies[post.id] = post
        handover.undo(partial(self._person_replies.pop, post.id, None))
        while len(self._person_replies) > self._memory:
            self._person_replies.popitem(last=False)
        if not stale:
            self._reply_goes_out(post)

    def _agent_has(self, ch: str, i: backlog.Item) -> bool:
        """RT-6.65 step 4: whether the agent holds an answer of the person of `i` on its ask in `ch` that `i` ends (a no,
        a withdrawal) or, an answer itself, replaces: the last one this process told, which may still wait in the
        inbox, else what reached the agent (`asks.holds`, a reply too). Not one that says the same, nor a plain no
        for an answer. In doubt it does; but the answer of somebody who may not approve replaces none. For a reply:
        whether it holds anybody's answer to that ask (`_holds_any`); for a withdrawal of what never arrived
        (`unsure`): `_ended_unheard`."""
        key, target = identity.key_now(self), post_id(ch, i.target)
        if i.kind == backlog.UNREACTION and i.unsure:
            return self._ended_unheard(key, target, i)
        ends = self._ends_one(ch, i)
        if not (ends or self._may_count(i.anchor)):
            return False
        if not key or not asks.readable(key):
            return True
        if i.kind == backlog.POST:
            return self._holds_any(key, target)
        said = {_answer_key(i.emoji)} if i.kind != backlog.UNREACTION else set()
        return self._holds_other(key, target, i.anchor, said, ends=ends)

    def _ends_one(self, ch: str, i: backlog.Item) -> bool:
        """A withdrawal or a no."""
        return i.kind == backlog.UNREACTION or self._is_no(ch, i)

    def _holds_other(self, key: str, target: str, anchor: str, said: set[str], *, ends: bool) -> bool:
        """Whether the agent holds an answer of `anchor` to its ask `target` that is none of `said`."""
        ended = said | asks.noes(key, target) if said else said
        ask = self._ask_of(target)
        told = self._held_answer(ask, anchor) if ask is not None else None
        if told is not None:
            return told[0] not in ended
        return asks.holds(key, target, person_id(anchor), ended, ends=ends)

    def _ended_unheard(self, key: str, target: str, i: backlog.Item) -> bool:
        """RT-6.65 step 4: the person took back an answer that is not in the backlog. Whether it may have ended one the agent
        holds without the agent hearing it: another one of theirs, unless the one taken back reached the agent (its SEEN
        key). Never by somebody who may not approve."""
        if not self._may_count(i.anchor):
            return False
        if not key or not asks.readable(key):
            return True
        if asks.was_seen(key, asks.seen_key(target, person_id(i.anchor), i.emoji)):
            return False
        return self._holds_other(key, target, i.anchor, {_answer_key(i.emoji)}, ends=True)

    def _answered_asks(self, ch: str) -> list[int] | None:
        """RT-6.65 step 4: the session's open asks in `ch` that the agent holds an answer to (`_holds_any`), by stream
        sequence; None while the asks cannot be read. Never raises."""
        return self._asks_where(ch, self._holds_any)

    def _yes_of(self, ch: str, anchor: str) -> list[int] | None:
        """RT-6.65 step 4: those to which the agent holds a yes of `anchor` (`_holds_yes`), as `_answered_asks`."""
        return self._asks_where(ch, lambda key, target: self._holds_yes(key, target, anchor))

    def _asks_where(self, ch: str, holds: Callable[[str, str], bool]) -> list[int] | None:
        """The session's open asks in `ch` of which `holds` (state key, post id) says so."""
        key = identity.key_now(self)
        try:
            if not key:
                return None
            asks.must_read(key)
            return [s for s in _open_ask_seqs(key, time.time()).get(ch, ()) if holds(key, post_id(ch, s))]
        except Exception as exc:  # noqa: BLE001 — not known: asked again (NatsBus._lapses_again)
            log.info("nats: the answered asks were not read: %s", type(exc).__name__)
            return None

    def _reply_waits(self, key: str, target: str, of: str = "") -> bool:
        """Whether a reply of somebody who may approve (`of`: of that person), in the thread of the ask `target`, is on
        its way to the agent."""
        return any(target in asks.in_thread(key, root) and self._may_count(who.removeprefix(PERSON))
                   for root, who in self._replies_out.values() if of in ("", who))

    def _holds_yes(self, key: str, target: str, anchor: str) -> bool:
        """Whether the agent holds an answer of `anchor`, who may approve, to its ask `target` that is no refusal and not
        taken back: by the last word this process told of them, else as `asks.holds` knows it. A reply that nobody is
        named for may be theirs, but not where somebody's reaction counted."""
        if not self._may_count(anchor):
            return False
        if self._reply_waits(key, target, person_id(anchor)):
            return True
        ask, noes = self._ask_of(target), asks.noes(key, target)
        told = self._held_answer(ask, anchor) if ask is not None else None
        if told is not None:
            return told[0] not in noes
        return asks.holds(key, target, person_id(anchor), noes, ends=False)

    def _holds_any(self, key: str, target: str) -> bool:
        """Whether the agent holds an answer to its ask `target` that counted or whose person may approve, no refusal
        and not taken back (`asks.held_by`), or a reply there is on its way to it (`_reply_waits`). Never to the
        server's own ask."""
        if asks.is_server(key, target):
            return False
        if self._reply_waits(key, target):
            return True
        ask = self._ask_of(target)
        said = self._answered.get((ask.mm, int(ask.asked)), {}) if ask is not None else {}
        held = asks.held_by(key, target, {person_id(a): got[0] for a, got in said.items()})
        return any(counted or not is_person(who) or self._may_count(who.removeprefix(PERSON))
                   for who, counted in held.items())

    def _may_count(self, anchor: str) -> bool:
        """Whether an answer of `anchor` may count (`_person_approves`): in doubt it may, so while this session's own
        attestation cannot be read; never one of an account bound to nobody."""
        if anchor == natsbus.UNBOUND:
            return False
        unknown = self._live() is None or (self._piece4() and self._own_attestation() is None)
        return unknown or self._person_approves(anchor)

    def _notice_may_count(self, anchor: str) -> bool:
        """Whether a notice is told for `anchor` (RT-6.56 step 5b, #1881): `_may_count`, but never in doubt — while
        this session's own attestation cannot be read, or its live is unknown, the person's rights are unknown, and a
        notice could call one to sign again whose answer never counts. A notice asks for an act, so it waits for the
        rights to be known; the answer itself still takes `_may_count`'s benefit of the doubt."""
        if anchor == natsbus.UNBOUND or self._live() is None:
            return False
        if self._piece4() and self._own_attestation() is None:
            return False
        return self._person_approves(anchor)

    def lapsed_asks(self) -> tuple[str, ...]:
        """This session's open asks that lapsed (RT-6.11), for bus_info; never the server's own (RT-6.63
        step 7, RT-6.68)."""
        key = identity.key_now(self)
        try:
            return tuple(sorted(pid for pid in asks.lapsed_asks(key) if not asks.is_server(key, pid)))
        except UnicodeError:  # an asks file that cannot be read names none
            return ()

    def asks_unread(self) -> bool:
        """Whether the session's asks file cannot be read now (RT-6.11), for bus_info."""
        key = identity.key_now(self)
        return bool(key) and not asks.readable(key)

    def backlog_skipped(self) -> tuple[backlog.Skipped, ...]:
        """What the bus skipped of the people's events (`NatsBus.backlog_skipped`), for bus_info."""
        read = getattr(self._bus, "backlog_skipped", None)  # a stand-in of a test has none
        return read() if read is not None else ()

    def gaps_left(self) -> dict[str, float]:
        """The lanes of which events may be missing -> since when (`NatsBus.gaps_left`), for bus_info; those on disk, an
        earlier process's too, for GAP_NOTE_SEC."""
        read = getattr(self._bus, "gaps_left", None)  # a stand-in of a test has none
        out: dict[str, float] = read() if read is not None else {}
        for g in watermark.gaps(watermark.read(identity.key_now(self))):
            if g.at > (time.time() - GAP_NOTE_SEC) * 1000:
                out[g.lane] = min(g.at / 1000, out.get(g.lane, g.at / 1000))
        return out

    def _gap_kept(self, lane: str, ranges: list[tuple[int, int]]) -> None:
        """Posts of `lane` in `ranges` may be missing: on disk before a later one is handed on (RT-6.35 step 3a). Of a
        replay up to the read mark only what was missing before is, and that is on disk."""
        upto = self._rewound.get(lane, (0, 0))[0]
        ranges = [(max(low, upto + 1), high) for low, high in ranges if high > upto]
        if ranges:
            watermark.gap(identity.key_now(self), lane, ranges, int(time.time() * 1000))

    def _gap_ended(self, lane: str, after: int, upto: int) -> bool:
        """So much of the lane's ranges ends, as far as the agent has what came (latepost.Owed). Of a channel's people
        nothing up to the position the last process left: what is read again there is handed to nobody (RT-6.65)."""
        prior = self._backlog_prior.get(identity.key_now(self))
        if lane.startswith("hu.") and prior is not None:
            after = max(after, prior.seq.get(lane[3:], 0))
        return self._lates.passed(lane, after, upto)

    def _bears_on_ask(self, ch: str, i: backlog.Item) -> bool:
        """RT-6.65 step 4: whether the entry `i` of `ch` is on an ask of this session that is open and under 24 h now
        (a reaction or its withdrawal, a console answer, a reply); in doubt it is."""
        if not i.target:
            return False
        key = identity.key_now(self)
        return not key or asks.open_on(key, post_id(ch, i.target), time.time())

    def _lapse_ask(self, ch: str, i: backlog.Item, at: float) -> bool:
        """RT-6.65 step 4: the entry `i` of `ch` was given up `at`, so the asks open then that it bears on lapse
        (RT-6.11) and the agent is told (`on_ask_lapsed`). False while the asks file does not say so: tried again."""
        key = identity.key_now(self)
        if not i.target:
            return True
        if not key:
            return False
        post = post_id(ch, i.target)
        if not (self._bears_on_ask(ch, i) or asks.lapsed(key, post)):
            return True
        kept = asks.lapse(key, post, at)
        try:
            self.on_ask_lapsed()
        except Exception as exc:  # noqa: BLE001 — told at the next heartbeat (asklapse.tick)
            log.info("nats: the agent was not told of a lapsed ask yet: %s", type(exc).__name__)
        return kept

    def _reads(self) -> comeback.Reads:
        """The thread reads of this start (comeback.ROOTS_MAX threads, comeback.READ_SEC in all)."""
        if self._back_reads is None:
            self._back_reads = comeback.Reads(self._back_thread, comeback.ROOTS_MAX, comeback.READ_SEC)
        return self._back_reads

    def _own_threads(self, key: str) -> frozenset[str]:
        """The threads the session's kept record names as its own (ownpost): its last post, its HELLO and the
        task threads it took. The guest threads it took part in are `_back_one`'s: their roots' kind is not kept."""
        rec = ownpost.read(key)
        return frozenset({rec.get("ID", ""), rec.get("HELLO", ""), *ownpost.took(key)} - {""})

    def _back_local(self, ids: Iterable[str]) -> comeback.Thread | None:
        """What the session's own records say of a thread named by one of `ids` (a NATS post id, a Mattermost
        id), `_back_one` for each; None where none of them knows it, or not well enough to trust a reply there."""
        key = identity.key_now(self)
        if not key:
            return None
        last = ownpost.read(key)
        closed = last.get("ID", "") if a2a.kind_of({"message": last.get("MSG", "")}) == a2a.ASK else ""
        kept = _Kept(key, frozenset(asks.open_asks(key)), closed, self._own_threads(key),
                     frozenset(ownpost.guest_threads(key)))
        return next((got for got in (self._back_one(i, kept) for i in ids) if got is not None), None)

    def _back_one(self, i: str, kept: _Kept) -> comeback.Thread | None:
        """The thread `i` by the session's records, in this order: an ask in its asks file (judged as that
        ask's, RT-6.11); an ask of its own that file no longer holds, by the last post's kept first words or by
        the post its memory holds: closed, before any kept list is asked, so no reply there is trusted (#1645);
        a thread of its kept record or one it started; a guest thread it took part in, only where its memory
        holds the root (the list does not keep the root's kind: None, and the thread is read); a post of
        somebody else its memory holds."""
        ask = kept.ask(i)
        if ask is not None:
            return ask
        known = self.known_post(i)
        if known is not None and known.user_id == kept.key:
            return comeback.Thread(comeback.CLOSED_ASK if known.kind == a2a.ASK else comeback.MINE)
        if i in kept.own:
            return comeback.Thread(comeback.MINE)
        if known is None:
            return None
        return comeback.Thread(comeback.MINE if i in kept.guests else comeback.NOT_MINE)

    async def _back_thread(self, ch: str, mm_root: str) -> comeback.Thread:
        """The thread `mm_root` of `ch` read once from the bridge's history, by its root (raises where the read
        fails): a person's post is not the session's; a Mattermost post of the session's own is its thread, an
        ask of it closed (an open one `_back_local` found before the read); a bridge's copy is judged by the
        NATS post it mirrors (`_back_copy`)."""
        thread = await self._history_thread_at(ch, mm_root)
        root = next(p for p in thread.posts if p.id == thread.root_id)
        if is_person(root.user_id):
            return comeback.Thread(comeback.NOT_MINE)
        key = identity.key_now(self)
        nats = str(root.props.get(f"{self._s.props_prefix}{_NATS_ID}", ""))
        got = parse_post_id(nats)
        if got is not None and got[0] == ch:
            return await self._back_copy(root, nats, ch, key)
        if root.user_id == key:
            return comeback.Thread(comeback.CLOSED_ASK if root.kind == a2a.ASK else comeback.MINE)
        guest = bool(key) and mm_root in ownpost.guest_threads(key)
        return comeback.Thread(comeback.MINE if guest else comeback.NOT_MINE)

    async def _back_copy(self, root: Post, nats: str, ch: str, key: str) -> comeback.Thread:
        """The thread of the bridge's copy `root` of the NATS post `nats`: the session's own records first
        (`_back_local`), then the copy's sender (`_copy_sender`) and kind: under the session's own bot it is the
        session's, an ask (no longer in its asks file) a closed ask; a guest thread the session took part in is
        its thread unless it is an ask whose sender nothing names; a copy whose sender nothing names is not
        read (comeback.UNREAD: never trusted, since it may be the session's own); only one under another
        agent's bot is somebody else's."""
        local = self._back_local([nats])
        if local is not None:
            return local
        ask = a2a.ASK in (root.kind, root.props.get(f"{self._s.props_prefix}{_A2A_KIND}"))
        sender = await self._copy_sender(root, ch)
        if sender == _OWN:
            return comeback.Thread(comeback.CLOSED_ASK if ask else comeback.MINE)
        guest = bool(key) and nats in ownpost.guest_threads(key)
        if guest and not ask:
            return comeback.Thread(comeback.MINE)
        if not sender:
            return comeback.Thread(comeback.UNREAD)
        return comeback.Thread(comeback.MINE if guest else comeback.NOT_MINE)

    async def _copy_sender(self, root: Post, ch: str) -> str:
        """Whose bot the bridge's copy `root` in `ch` stands under, by the records `_agent_bot` reads: _OWN for
        this session's own, the NATS name of another agent whose bot it is, "" where nothing names the bot (no
        bus, no record of the bridge for that id, the bridge's own bot: no session can tell it, ADR-032)."""
        bus = self._live()
        if bus is None or not bus.name:
            return ""
        if await self._agent_bot(root.user_id, ch, {bus.name}):
            return _OWN
        rec = bus.recorded_agent(root.user_id)
        other = rec.agent if rec is not None else ""
        if other and await self._agent_bot(root.user_id, ch, {other}):
            return other
        return ""

    def _back_entry(self, post: Post, ch: str, names: tuple[str, str, frozenset[str]], *, cut: bool = False,
                    nats_root: str = "", mm_root: str = "", plain: bool = False) -> comeback.Entry:
        """A person's post from while the session was off as comeback.judge takes it: its age by the later of
        the host's clock and the server's (past 14 days it does not come), whether it names this agent as the
        inbox reads a mention, and of a reply what the session's own records say of its thread."""
        age = (self._history_now_ms() - post.create_at) / 1000
        ids = [i for i in (nats_root, post.root_id, mm_root) if i]
        return comeback.Entry(post.id, age, unread.names_me(post.message, *names), cut, bool(ids),
                              self._back_local(ids) if ids else None, ch, mm_root, plain)

    async def _own_names(self) -> tuple[str, str, frozenset[str]]:
        """The session's id, the name it is mentioned by and its other own names (unread.names_me)."""
        try:
            me = await identity.self_me(self)
        except identity.NoName:
            return "", "", frozenset()
        return me.id, me.username, identity.own_names(self)

    def _person_entry(self, ev: natsbus.PersonEvent, post: Post,
                      names: tuple[str, str, frozenset[str]]) -> comeback.Entry:
        m = ev.message
        entry = self._back_entry(post, ev.where, names, cut=ev.off == backlog.CUT,
                                 nats_root=post_id(ev.where, m.root) if m.root is not None else "",
                                 mm_root=m.mm_root or "", plain=ev.off == backlog.TODAY)
        if entry.cut and not entry.goes and not (m.root is None and self._asks_open(ev.where)):
            return dataclasses.replace(entry, mm_root="")  # on no open ask for sure: no thread is read for it
        return entry

    def _asks_open(self, ch: str) -> bool:
        """Whether the session has an open ask in `ch`; not while its asks cannot be read."""
        key = identity.key_now(self)
        return bool(key) and asks.readable(key) and ch in _open_ask_seqs(key, time.time())

    def _is_no(self, ch: str, i: backlog.Item) -> bool:
        """`Backlog.is_no`: whether an answer is a no to the session's ask it is on (`asks.noes`)."""
        return i.kind != backlog.UNREACTION and _answer_key(i.emoji) in asks.noes(identity.key_now(self), post_id(ch, i.target))

    # RT-6.42 step 9a: the server ends the answer that open ask has, and tells the agent
    on_lapse: Callable[[str], None] | None = None

    def _on_people_overdue(self, ch: str, items: list[backlog.Item]) -> None:
        """RT-6.42 step 9a: what people sent waits for the own attestation past its bound. A no, another choice, a reply
        or a withdrawal among it ends the answer its open ask has, where it is of somebody this session trusted by its
        last attestation (on a host with pinned keys: its owner), or whose own answer counted. It approves nothing."""
        bus, answered = self._live(), {a.mm for a in self._asks() if a.answered}
        if bus is None or not answered or self.on_lapse is None:
            return
        known: set[str] = set()
        for last in bus.attestations_of(bus.name)[:1]:
            known = {last.owner_anchor} if trust.load().pinned else {last.owner_anchor, *dict(last.trusted)}
        counted = asks.last_words(identity.key_now(self), asks.COUNTED)
        for i in items:
            ask = post_id(ch, i.target)
            if ask in answered and _ends_answer(i, i.anchor in known, (ask, person_id(i.anchor)) in counted):
                self.on_lapse(ask)

    def people_wait(self, user_id: str, dm: bool) -> bool:
        """RT-6.42 step 9a: whether what this person sent stays in the inbox, since it cannot be judged now."""
        bus = self._live()
        return bus is not None and is_person(user_id) and bus.people_wait(dm)

    def people_queued(self, events: Iterable[Any]) -> None:
        """The inbox's events that stay there: past the bound a later word among them ends an earlier answer."""
        bus, waits = self._live(), defaultdict[str, list[backlog.Item]](list)
        for e in events:
            raw, (ch, target) = e.raw or {}, parse_post_id(e.post.root_id) or ("", 0)
            kind = backlog.POST if e.kind != "reaction" else backlog.UNREACTION if raw.get("withdrawn") else backlog.REACTION
            waits[ch].append(backlog.Item(0, e.post.user_id[len(PERSON):], kind, target, str(raw.get("emoji") or "")))
        for ch, items in waits.items():
            if bus is not None and ch:
                bus.people_queued(ch, items)

    async def _on_people_off(self, events: list[natsbus.PersonEvent]) -> None:
        """The bus's posts from while no process ran, all of a channel's verdict before any is handed on
        (`NatsBus._backlog_off`): judged together, the threads of the newest replies read first, and kept for
        `_on_person` by channel and stream sequence."""
        names = await self._own_names()
        ids = await self._people_map()
        entries: dict[str, tuple[str, int]] = {}
        todo: list[comeback.Entry] = []
        for ev in events:
            cid = ids.get(ev.where)
            if cid is None or ev.message.kind != "post" or ev.off == backlog.REPLY:
                continue
            todo.append(self._person_entry(ev, self._person_post(ev, cid), names))
            entries[ev.message.mm] = (ev.where, ev.stream_seq)
        for pid, verdict in (await comeback.judge(todo, self._reads())).items():
            self._back[entries[pid]] = verdict

    async def _came_back(self, ev: natsbus.PersonEvent, post: Post) -> comeback.Verdict:
        """The verdict on a person's post the bus hands on (RT-6.65 step 8): kept as it is where it is live or
        on an open ask; one of the backlog that is neither (`ev.off`: from while the session was off, or one that
        counts as today after a crash) as `_on_people_off` judged it, or judged now where the bus did not ask
        ahead: `stale` where it comes. Where it cannot be judged it comes all the same, `stale`
        (comeback.UNJUDGED), as `read_back`'s:
        what cannot be judged once is asked about, not tried again. A reply on an open ask of a backlog that is not
        whole comes `stale` (comeback.UNSURE); the bus let its ask lapse, but where the thread's read found the ask."""
        if ev.off in ("", backlog.REPLY):
            return comeback.Verdict(True, comeback.UNSURE if ev.off else "")
        got = self._back.pop((ev.where, ev.stream_seq), None) or await self._judged_now(ev, post)
        if got.stale == comeback.UNSURE:
            self._unsure_under(ev, got.root)
        return got

    def _unsure_under(self, ev: natsbus.PersonEvent, root: str) -> None:
        """The ask `root`, which the reply `ev` does not name itself, lapses as one it names (`NatsBus.lapses_unsure`)."""
        ask, lapses = parse_post_id(root), getattr(self._bus, "lapses_unsure", None)  # a stand-in of a test has none
        if ask is not None and lapses is not None:
            lapses(ev.where, backlog.Item(ev.stream_seq, ev.anchor, backlog.POST, ask[1]))

    async def _judged_now(self, ev: natsbus.PersonEvent, post: Post) -> comeback.Verdict:
        """The verdict where the bus did not ask ahead. Never raises."""
        try:
            entry = self._person_entry(ev, post, await self._own_names())
            return (await comeback.judge([entry], self._reads()))[post.id]
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — not judged: handed over, never trusted
            log.warning("nats: a person's post read back in ~%s could not be judged (%s): it is handed over "
                        "as stale", ev.where, type(exc).__name__)
            return self._unjudged(post)

    def _floor_ms(self) -> int:
        """The time before which the bridge's history hands no person's post over (RT-6.65 step 8): this
        session's start (`@born`, #1670: this process's own where none is kept) where nothing else is left of an
        earlier process (no marks, no read mark, no own post kept): a new agent gets nothing old, and one started
        again what came since its first start. 0 for any other: what the read mark still brings (a day back) comes,
        a post the previous process took and never handed over too."""
        if self._floor_first is not None:
            return self._floor_first  # a leave was: as the process's first start had it
        if self._back_floor is None:
            earlier = self._had_marks() or self._earlier(identity.key_now(self))
            self._back_floor = 0 if earlier else self._session_start_ms()
        return self._back_floor

    def _session_start_ms(self) -> int:
        """When the session began: its first server's start as kept (watermark.born), else this process's."""
        kept = watermark.at(identity.key_now(self), watermark.BORN)
        return min(kept, self._born_ms) if kept else self._born_ms

    def _had_marks(self) -> bool:
        """Whether the marks this start's backlog found show a sign of life of a process before it."""
        b = self._backlog()
        return b is not None and b.prior.at > 0

    def _earlier(self, key: str) -> bool:
        """Whether anything is left of an earlier process of this session: a read mark or a kept own post under
        `key` (the marks file's sign of life is `_floor_ms`'s own). Asked once per process, at its first start,
        before it posts or reads anything itself; without a key nothing is known, and the floor stays as before.
        The session's start (`@born`, #1670) is no read mark, a new agent's own server may have written it: it is
        the floor then (`_floor_ms`)."""
        if self._was_here is None:
            read = {k for k in watermark.read(key) if k != watermark.BORN and not k.startswith((watermark.FIRST, watermark.GAP))}
            self._was_here = not key or bool(read or ownpost.read(key))
        return self._was_here

    async def read_back(self, posts: Sequence[Post]) -> dict[str, comeback.Verdict]:
        """For the inbox's backfill (RT-6.65 step 8): post id -> the verdict on each person's post of `posts`
        written before this process began or, after a leave, before its `/choirbus:join` (`_back_since_ms`), which
        the bridge's history brings: none before `_floor_ms` (a new
        agent), the rest whatever their kind (`plain`: the crown holder's plain posts too), `stale` for the reason
        their thread gives, as the people consumer's (comeback.judge); a reply on an open ask alone comes without.
        The gap's replay asks it too for a post from before a join (`_replay_post`). Where they cannot be judged (the session's
        names or its channels are not to be had) they come all the same, `stale` (comeback.UNJUDGED): none is
        lost, none waits before its read mark, none counts as an instruction. A post not named is live and
        goes on as before. Never raises."""
        old = self._from_before(posts)
        if not old:
            return {}
        floor = self._floor_ms()
        out = {p.id: comeback.DROP for p in old if p.create_at < floor}
        rest = [p for p in old if p.id not in out]
        try:
            return out | await self._judged_back(rest)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — not judged: handed over, never trusted
            log.warning("nats: %d posts of people from before this process could not be judged (%s): they "
                        "are handed over as stale", len(rest), type(exc).__name__)
            return out | {p.id: self._unjudged(p) for p in rest}

    def _from_before(self, posts: Sequence[Post]) -> list[Post]:
        """The people's posts of `posts` written before the session was (again) on the bus (`_back_since_ms`)."""
        since = self._back_since_ms()
        return [p for p in posts if is_person(p.user_id) and p.create_at < since]

    async def _judged_back(self, posts: Sequence[Post]) -> dict[str, comeback.Verdict]:
        names = await self._own_names()
        by_id = {cid: ch for ch, cid in (await self._people_map()).items()}
        todo = [self._back_entry(p, by_id.get(p.channel_id, ""), names,
                                 mm_root="" if parse_post_id(p.root_id) else p.root_id, plain=True)
                for p in posts]
        return await comeback.judge(todo, self._reads())

    def _unjudged(self, post: Post) -> comeback.Verdict:
        """A person's post from before this process that could not be judged: `stale`, past 14 days not at all."""
        old = (self._history_now_ms() - post.create_at) / 1000 > comeback.MAX_AGE_SEC
        return comeback.DROP if old else comeback.Verdict(True, comeback.UNJUDGED)

    def told(self, post: Post, *, ahead: bool = False) -> None:
        """A person's post was handed over to the agent: named in the marks file, so the next process hands it
        over by neither path again (`backlog.Backlog.told`, RT-6.65 step 8). An agent's only where it went
        `ahead` of an older one that waits, which keeps the read mark before both (RT-6.2 step 1)."""
        person = is_person(post.user_id)
        if not post.id or not (ahead or person):
            return
        self._replies_out.pop(post.id, None)
        b = self._backlog()
        if b is not None:
            b.told(post.id, ahead=not person)

    def told_ids(self) -> dict[str, int] | None:
        """The posts an earlier process of this session handed over (`told`, `backlog.Marks.told`); None while
        the bus has no backlog yet (not started): asked again."""
        b = self._backlog()
        return b.told_ids() if b is not None else None

    def _pin(self, ch: str, seq: int) -> backlog.Pin | None:
        """RT-6.65: the durable people position of `ch` stays before `seq` until the inbox lets the event go."""
        b = getattr(self._bus, "backlog", None)
        if not isinstance(b, backlog.Backlog):
            return None
        mark = b.pin(ch, seq)
        handover.undo(mark.settle)
        return mark

    def _replay_reaction(self, given: tuple[str, ...], *, back: bool) -> None:
        """The replay need not bring the reaction `given`; one taken `back` and given again counts again, also for it."""
        if not back:
            self._replay_saw(given)
            return
        if given in self._replay_seen:
            handover.undo(partial(self._replay_saw, given))
        self._replay_seen.pop(given, None)

    def _on_person_reaction(self, ev: natsbus.PersonEvent, cid: str) -> None:
        """_on_person's reaction or its removal (_on_taken_back): judged, kept for the reads and told, unless
        its key is held. A chat answer on an open ask of this session that repeats its person's
        console answer is dropped (RT-6.11 step 8, _chat_answer_new). An answer raises while the asks file
        cannot be read, so it is tried again (RT-6.65 step 4)."""
        m, ch = ev.message, ev.where
        uid, ms = person_id(ev.anchor), int(ev.time * 1000)
        assert m.emoji is not None
        self._known.touched(ch, m.mm)  # #1861: the next window read reads that post's thread again
        if asks.is_answer(m.emoji):
            asks.must_read(identity.key_now(self))
        if not self._keys.take_reaction(m.kind, m.mm, m.emoji, ev.anchor):
            return
        self._replay_reaction(("reaction", m.mm, m.emoji, ev.anchor), back=m.kind != "reaction")
        self._people_at[ch] = max(self._people_at.get(ch, 0), ms)
        seq = m.ref if m.ref is not None and self._on_nats(ch, m.ref) else None
        if m.kind == "unreaction":
            self._on_taken_back(ev, cid, m.mm if seq is None else post_id(ch, seq))
            return
        # Judged under the Mattermost id and, for a NATS post, the id the reads give it.
        self._judge(("reaction", m.mm, m.emoji, ev.anchor), ev.anchor, lift=not ev.replayed)
        if seq is None:
            self._tell_person(ReactionEvent(Reaction(user_id=uid, post_id=m.mm, emoji_name=m.emoji, create_at=ms), cid,
                                            replayed=ev.replayed, mark=self._pin(ch, ev.stream_seq)))
            return
        target = post_id(ch, seq)
        self._judge(("reaction", target, m.emoji, ev.anchor), ev.anchor, lift=not ev.replayed)
        if not self._chat_answer_new(ch, seq, m.emoji, ev.anchor):
            return
        self._keep_reaction(ch, seq, m.emoji, uid, ms)
        self._tell_person(ReactionEvent(Reaction(user_id=uid, post_id=target, emoji_name=m.emoji, create_at=ms), cid,
                                        replayed=ev.replayed, mark=self._pin(ch, ev.stream_seq)))

    def _on_taken_back(self, ev: natsbus.PersonEvent, cid: str, target: str) -> None:
        """RT-6.11 step 3: a person took their chat reaction off the post `target`. The reads lose it; on an open
        ask of this session an answer taken back is told (`withdrawn`), and _answered forgets it, so the
        console's same answer is no repeat. Not while the person's console answer says the same: that one
        stands, and so does the reaction the reads show for it."""
        uid, emoji = person_id(ev.anchor), ev.message.emoji or ""
        ask, got = self._ask_of(target), parse_post_id(target)
        stands = ask is not None and self._console_stands(ask, ev.anchor, emoji)
        shown_for_console = stands and emoji in CONSOLE_EMOJI
        if got is not None and not shown_for_console:
            self._reacts.get(got[1], {}).pop((emoji, uid), None)
        if ask is not None and not stands:  # a remark too: the inbox tells it to nobody
            taken = Reaction(user_id=uid, post_id=target, emoji_name=emoji, create_at=int(ev.time * 1000))
            given, other = (int(at * 1000) for at in ev.unheard)
            self._tell_person(ReactionEvent(taken, cid, replayed=ev.replayed, withdrawn=True, unheard=(given, other),
                                            mark=self._pin(ev.where, ev.stream_seq)))

    def _console_stands(self, ask: natsbus.OpenAsk, anchor: str, emoji: str) -> bool:
        """Whether the console answer of `anchor` to `ask` says what the chat's `emoji` said. When the
        remembered answer is that chat one, it is forgotten."""
        held = self._held_answer(ask, anchor)
        if held is None or held[0] != _answer_key(emoji):
            return False
        if held[1] != CONSOLE:
            self._forget_answer(ask, anchor, None)
        return held[1] == CONSOLE

    def _keep_reaction(self, ch: str, seq: int, emoji: str, uid: str, ms: int) -> None:
        """A person's reaction on the NATS post `seq` of `ch`, kept for the reads only with its post."""
        if self._where.get(seq) == ch:
            bucket = self._reacts.setdefault(seq, {})
            if (emoji, uid) in bucket or len(bucket) < MAX_REACTIONS:
                bucket[(emoji, uid)] = ms

    def _on_nats(self, ch: str, seq: int) -> bool:
        """Whether a person's event names, by the bridge's `root` or `ref`, a NATS post of `ch`:
        one in the memory; with plan B piece 6 on (RT-6.11) also an open ask of this session that
        the memory no longer holds (asked before a restart): the bridge sets the sequence only
        from its own map, and only the bridge publishes a person's event (RT-6.42). Any other
        sequence the memory lacks may be a person's own post the bridge carried: not a NATS post.
        A post the memory holds under an open ask's id must be that ask: this session's own, sent
        at the ask's time; else the stream was reset and the number reused, and the event names
        neither (it keeps the copy's Mattermost id, no answer to anything)."""
        at = self._where.get(seq)
        if not self._piece6(ch):
            return at == ch
        if at is not None and at != ch:
            return False
        try:
            ask = next((a for a in self._asks() if a.mm == post_id(ch, seq)), None)
        except Exception as exc:  # noqa: BLE001 — unknown: not taken as the ask's
            log.info("nats: the open asks were not read (%s)", type(exc).__name__)
            return False
        if at is None:
            return ask is not None
        if ask is None:
            return True
        return self._own_at(ch, seq, ask)

    def _own_at(self, ch: str, seq: int, ask: natsbus.OpenAsk) -> bool:
        """Whether the memory's post `seq` of `ch` is the session's own, sent at the ask's time:
        the ask itself, not a post that took its number after a stream reset (RT-6.11 step 7)."""
        post = self._posts[ch][seq]
        me = identity.key_now(self)  # the bot, without one the NATS name (piece 14c-2a)
        own = bool(me) and post.user_id == me
        return own and abs(post.create_at / 1000 - ask.asked) <= ASK_AT_SLACK_SEC

    def _own_open_ask(self, ch: str, seq: int) -> natsbus.OpenAsk | None:
        """This session's open ask `n1:<ch>:<seq>` (ask_source), None for none: when the memory
        holds that number it must be the session's own post at the ask's time (_own_at), as for
        a person's answer after a restart (RT-6.11 step 7); without it the open ask alone counts.
        A resolved ask is no open ask. Raises when the open asks cannot be read."""
        at = self._where.get(seq)
        if at is not None and at != ch:
            return None
        ask = next((a for a in self._asks() if a.mm == post_id(ch, seq)), None)
        if ask is None or at is None:
            return ask
        return ask if self._own_at(ch, seq, ask) else None

    def _new_answer(self, ask: natsbus.OpenAsk, anchor: str, emoji: str, via: str,
                    approves: bool = True, signed: bool = False) -> bool:
        """RT-6.11 step 8: whether a person's answer to an open ask is told. A repeat of that
        person's last answer to it (the same yes, no or alternative, asks.answer_of and
        choice_of), when it or the last one came from the console, is not (False): the console's
        resend, or a 👍 in the chat after a console go. A changed answer is told, as two chat
        reactions are, so the agent sees a correction; chat after chat stays as without a
        console. Remembered per ask id and the ask's time, so a new ask under a reused number
        starts afresh. An answer of a person who does not approve now (`approves` False: it is
        told and judged `not_approver`) is not remembered, so the same answer once their approver
        record is fresh again is told, not dropped as a repeat. A signed console answer is never
        the repeat of an unsigned one (#1168, RT-6.56): on a host that pins keys the unsigned 👍
        approved nothing, the signed go is the only answer that approves. A console answer dropped as the
        repeat of a chat one is remembered as the console's: it stands when the chat's is taken back
        (step 3)."""
        if not approves:
            return True
        answer = _answer_key(emoji)
        key = (ask.mm, int(ask.asked))
        held = self._answered.get(key)
        if held is None:
            held = self._answered[key] = {}
            while len(self._answered) > MAX_ANSWERED_ASKS:
                self._answered.popitem(last=False)
        last = held.get(anchor)
        if last is not None and _repeats(last, answer, via, signed):
            held[anchor] = (answer, CONSOLE, last[2])
            return False
        if last is not None or len(held) < MAX_REACTIONS:
            held[anchor] = (answer, via, signed)
        return True

    def signed_answer(self, ask_id: str, user_id: str, emoji: str) -> bool | None:
        """#1596: whether the last answer told of that person to the ask `ask_id` is this one, with a
        signed approval (RT-6.56). None when this process cannot say: it was never told this answer
        (a restart forgets them), or a signed one came again with its nonce already spent."""
        anchor, answer = user_id.removeprefix(PERSON), _answer_key(emoji)
        held = [got for (mm, _), by in self._answered.items() if mm == ask_id
                if (got := by.get(anchor)) is not None and got[0] == answer]
        if any(got[2] for got in held):
            return True
        return False if held and (ask_id, anchor) not in self._spent_before else None

    def _held_answer(self, ask: natsbus.OpenAsk, anchor: str) -> tuple[str, str, bool] | None:
        """The answer of `anchor` to `ask` _new_answer remembers, None for none (#1168)."""
        held = self._answered.get((ask.mm, int(ask.asked)))
        return held.get(anchor) if held is not None else None

    def _forget_answer(self, ask: natsbus.OpenAsk, anchor: str, before: tuple[str, str, bool] | None) -> None:
        """Takes back what _new_answer just remembered for `anchor`, restoring `before` (#1168): a
        signed answer whose nonce could not be spent was never told."""
        held = self._answered.get((ask.mm, int(ask.asked)))
        if held is None:
            return
        if before is None:
            held.pop(anchor, None)
        else:
            held[anchor] = before

    def _chat_answer_new(self, ch: str, seq: int, emoji: str, anchor: str) -> bool:
        """Whether a person's chat reaction on the NATS post `seq` is told: always, but for the
        repeat of a console answer to an open ask of this session by the same person
        (_new_answer, RT-6.11 step 8), which is logged and dropped. A remark is no answer."""
        if a2a.answer_of(emoji) is None and a2a.choice_of(emoji) is None:
            return True  # a remark, no answer
        ask = self._ask_of(post_id(ch, seq))
        if ask is not None:
            handover.undo(partial(self._forget_answer, ask, anchor, self._held_answer(ask, anchor)))
        if ask is None or self._new_answer(ask, anchor, emoji, CHAT, self._person_approves(anchor)):
            return True
        self._answer_drops.warn(REPEAT, ch, "nats: dropped a reaction on an ask in ~%s: %s", ch, REPEAT,
                                level=logging.INFO)
        return False

    def _ask_of(self, target: str) -> natsbus.OpenAsk | None:
        """This session's open ask with the post id `target`; None for none, and when they cannot be read."""
        try:
            return next((a for a in self._asks() if a.mm == target), None)
        except Exception as exc:  # noqa: BLE001 — unknown: as without a console
            log.info("nats: the open asks were not read (%s)", type(exc).__name__)
            return None

    def refuser(self, user_id: str, raw: Mapping[str, Any]) -> str:
        """RT-6.42 step 9b: the owner's name where the reaction `raw` can only refuse and the owner's keys are not read:
        a plain no (RT-6.52: it needs no signature) or an answer taken back, of the owner the session's own fresh
        attestation names. It counts then; "" for anything else, which is judged by the keys."""
        bus, ask = self._live(), str(raw.get("ask") or "")
        att = bus.attestation_of(bus.name) if bus is not None else None
        if att is None or user_id != person_id(att.owner_anchor) or not trust.load().unread:
            return ""
        posted = asks.answers_of(identity.key_now(self), ask)
        plain = asks.answer_of(str(raw.get("emoji") or "")) == "no" and (not posted or asks.go_no_go_of(posted))
        return (att.owner_name or att.owner_anchor) if raw.get("withdrawn") or plain else ""

    def _unread_why(self, ev: natsbus.AnswerEvent, why: str | Refusal, emoji: str) -> str | Refusal:
        """RT-6.42 step 9b: `why` the proof of an answer does not hold; a plain no needs none while the keys are not read."""
        no = self.refuser(person_id(ev.anchor), {"ask": post_id(ev.where, ev.answer.ask), "emoji": emoji})
        return "" if no else why

    async def _on_console_answer(self, ev: natsbus.AnswerEvent) -> None:
        """A person's answer from the operator console (RT-6.11 step 8): the reaction a chat
        answer would be, never more (_console_answer). Anything else is dropped, logged with the
        reason and the home alone, once a minute (DropLog): another session's ask only at DEBUG,
        since every session of the home hears it, an answer already given at INFO."""
        why = await self._console_answer(ev)
        if why:
            level = logging.DEBUG if why == NOT_OWN_ASK else logging.INFO if why == REPEAT else logging.WARNING
            self._answer_drops.warn(why, ev.where, "nats: dropped a console answer in ~%s: %s", ev.where, why,
                                    level=level)

    async def _console_answer(self, ev: natsbus.AnswerEvent) -> str:
        """_on_console_answer's checks and its reaction; the reason it was dropped, "" when told.
        It counts only for an open ask of this session (_own_open_ask; a resolved one is none)
        in its home, whose card hash it carries, compared in constant time: the full card's
        (natsbus.ask_card_sha256_v2 of the session's own ask, over its id and whole wording, #667
        part 2), or, for an ask whose whole wording the record carried (not `cut`), the record's
        (natsbus.ask_card_sha256), with a choice the ask offers (console_emoji), and unless it
        repeats its person's last answer (_new_answer). The author is the subject's anchor, the time the
        stream's. Then it goes the reaction's way, `via: console`: trust, approver and the 24 h
        are judged as for a chat reaction (server._event_items). Raises while the asks file cannot be read, so the
        answer is tried again (RT-6.65 step 4)."""
        ch, got = ev.where, ev.answer
        asks.must_read(identity.key_now(self))
        cid = (await self._people_map()).get(ch)
        if cid is None:
            return "the channel is not known"
        try:
            ask = self._own_open_ask(ch, got.ask)
        except Exception as exc:  # noqa: BLE001 — unknown: no answer
            return f"the open asks were not read ({type(exc).__name__})"
        if ask is None:
            self._keep_foreign(ev)
            return NOT_OWN_ASK
        if ch != self._s.home:
            return "the ask is not in this session's home"  # the record lists the home's asks alone
        why, emoji, full = self._card_and_choice(ev, ask, got, cid)
        if why:
            return why
        # a proof is checked off the loop (a lock on the nonces may wait); an answer without one never yields here
        bound = approvals.Binding(self.own_name(), ask.mm, ev.anchor, ev.stream_seq, int(ev.time * 1000))
        checked: str | Refusal
        checked, nonce = (await asyncio.to_thread(self._verify_proof, ask, got, ev.anchor, full, bound)
                          if got.proof else ("", None))
        checked = checked and self._unread_why(ev, checked, emoji)
        if checked == RAN_OUT:
            return self._tell_notice(ev, ask, emoji, cid, EXPIRED)
        if isinstance(checked, Refusal):
            return self._refusal(ev, ask, emoji, cid, checked.rule)
        if checked:
            return checked
        if why := await self._take_answer(ask, ev.anchor, emoji, nonce, bound):
            return why
        signed = nonce is not None
        uid, ms, target = person_id(ev.anchor), int(ev.time * 1000), post_id(ch, got.ask)
        self._people_at[ch] = max(self._people_at.get(ch, 0), ms)
        # Judged and kept for the reads as a person's reaction on the NATS ask (_on_person).
        self._judge(("reaction", target, emoji, ev.anchor), ev.anchor, lift=not ev.replayed)
        self._keep_reaction(ch, got.ask, emoji, uid, ms)
        # replayed (RT-6.65 step 5, #1653): read back, so the agent may have seen it before the last process ended
        self._tell_person(ReactionEvent(Reaction(user_id=uid, post_id=target, emoji_name=emoji, create_at=ms),
                                        cid, replayed=ev.replayed, via=CONSOLE, answer_seq=ev.stream_seq,
                                        signed=signed, mark=self._pin(ch, ev.stream_seq)))
        return ""

    def _card_and_choice(self, ev: natsbus.AnswerEvent, ask: natsbus.OpenAsk, got: natsbus.ConsoleAnswer,
                         cid: str) -> tuple[str, str, str]:
        """The card and the choice a console answer carries: (why it does not count, "", "") or ("", the emoji its
        choice stands for, the ask's full card hash, which a proof must name). #1881: a console that showed an older
        card sends that hash in the answer and in the approval alike, so the `card` rule's real case ends at
        `_card_mismatch` — told as step 5b's notice where the proof parses as this ask's, this choice's and this
        card's (approvals.names, as far as verify itself gets before a signature), names the answering person as its
        signer (`_own_proof`) and the person's answer could count for sure (`_notice_may_count`): `_older_card_told`.
        An answer without a proof, one whose proof does not parse or names another ask or another signer, a cut card,
        and any proof on an ask that takes none (`_takes_proof`, as in `_verify_proof`), keep the log line."""
        try:
            shown, card = natsbus.clean_ask(ask), natsbus.ask_card_sha256(ask)
            full = natsbus.ask_card_sha256_v3(ask) if ask.cls else natsbus.ask_card_sha256_v2(ask)
        except (UnicodeError, ValueError) as exc:  # no card a console could hash
            return f"the card cannot be hashed ({type(exc).__name__})", "", ""
        emoji = console_emoji(got.choice, len(shown.answers))
        if why := self._card_mismatch(ask, got.card, shown.cut, card, full):
            if emoji is not None and why == CARD_MISMATCH and self._older_card_told(ev, ask, got):
                return self._tell_notice(ev, ask, emoji, cid, CARD), "", ""
            return why, "", ""
        return ("", emoji, full) if emoji is not None else ("the choice is none of the ask's answers", "", "")

    def _older_card_told(self, ev: natsbus.AnswerEvent, ask: natsbus.OpenAsk, got: natsbus.ConsoleAnswer) -> bool:
        """Whether an answer whose card is not the ask's is step 5b's `card` notice (`_card_and_choice`): the ask
        takes a signed approval, the proof is this ask's, this choice's and this card's, its signer is the person who
        answers, and that person's answer could count for sure."""
        return (_takes_proof(ask) and self._notice_may_count(ev.anchor)
                and approvals.names(got.proof, ask.mm, got.card, got.choice) and _own_proof(got.proof, ev.anchor))

    @staticmethod
    def _answer_counts(signed: bool, approves: bool) -> bool:
        """Whether an answer of a person to an open ask approves it (RT-6.52, RT-6.56): a signed one does, an unsigned
        one only where this host pins no key, and neither does one of a person who does not approve now."""
        return approves and (signed or not trust.pinned())

    def _refusal(self, ev: natsbus.AnswerEvent, ask: natsbus.OpenAsk, emoji: str, cid: str, rule: str) -> str:
        """RT-6.56 step 5b (#1881): a refusal is told only where the person's answer could count for this ask
        (`_notice_may_count`): `approvals._check_ask` and the times come before any key is checked, so another
        member's answer would be no notice of theirs. "" when told, REPEAT for one told before, else the log line."""
        if not self._notice_may_count(ev.anchor):
            return f"the signed approval was refused ({rule})"
        return self._tell_notice(ev, ask, emoji, cid, rule)

    def _tell_notice(self, ev: natsbus.AnswerEvent, ask: natsbus.OpenAsk, emoji: str, cid: str,
                     notice: str) -> str:
        """RT-6.56 steps 5a and 5b (#1656, #1881): a console answer this process does not take is told as a notice —
        `expired` for an approval that holds in everything but the time (_only_ran_out), else the rule of
        approvals.verify that refused it (a Refused). The person signed, and it counts for nothing: no nonce is spent,
        nothing is judged or kept for the reads, and the ask stays open. "" when told, REPEAT for the same notice of
        that person to the ask again in this process, under any stream sequence (_new_notice); across processes its key
        in the asks file's SEEN says that it was handed over, as for any console answer (RT-6.11 step 8). It is no
        answer of the person: what _new_answer remembers (_answered) is never written, so an unsigned 👍 before it does
        not hide it, and one after it, in the chat or on the console, is told as ever. It is read for one case only
        (_has_signed): the agent already has that person's signed answer, the same one, to the ask; a notice would then
        say that nothing is approved and to ask again, which is wrong. A refusal (step 5b) is noted for the ask's card
        too (`askrefused.BOOK`): the person reads there what to do next, and the console shows it once this host
        published the record."""
        # #1656: the agent already has that person's signed answer, the same one — the notice would be wrong
        held = self._held_answer(ask, ev.anchor)
        # #1881: only an answer that counts keeps the note off the card: an unsigned 👍 approves nothing on a host
        # that pins keys, and the person must still read that their signature did not count
        answered = held is not None and self._answer_counts(held[2], self._person_approves(ev.anchor))
        # #1881: a note for the person also where the agent heard this one before (a repeat, a restart), but never
        # on an ask one of their answers reached: the card would say "refused" on an ask that is answered
        if notice != EXPIRED and not answered:
            askrefused.BOOK.add(ask.mm, notice, ev.anchor, ev.time)
        if self._has_signed(ask, ev.anchor, emoji) or not self._new_notice(ask, ev.anchor, emoji, notice):
            return REPEAT
        ch = ev.where
        log.info("nats: a signed approval in ~%s was not taken (%s): told as a notice, it approves nothing", ch, notice)
        reaction = Reaction(user_id=person_id(ev.anchor), post_id=post_id(ch, ev.answer.ask), emoji_name=emoji,
                            create_at=int(ev.time * 1000))
        self._tell_person(ReactionEvent(reaction, cid, replayed=ev.replayed, via=CONSOLE, answer_seq=ev.stream_seq,
                                        expired=notice == EXPIRED, refused="" if notice == EXPIRED else notice,
                                        mark=self._pin(ch, ev.stream_seq)))
        return ""

    def _has_signed(self, ask: natsbus.OpenAsk, anchor: str, emoji: str) -> bool:
        """Whether this process told `anchor`'s signed answer `emoji` to `ask` (what _new_answer remembers as
        their last one): read only, and an unsigned one of any kind is not it."""
        held = self._held_answer(ask, anchor)
        return held is not None and held[2] and held[0] == _answer_key(emoji)

    def _new_notice(self, ask: natsbus.OpenAsk, anchor: str, emoji: str, notice: str) -> bool:
        """Whether the notice `notice` of `anchor`'s answer `emoji` to `ask` is told: once in this process per
        ask (its id and time, as _new_answer), person, answer and notice. A memory of its own, bounded as _answered."""
        key = (ask.mm, int(ask.asked))
        told = self._notices.get(key)
        if told is None:
            told = self._notices[key] = set()
            while len(self._notices) > MAX_ANSWERED_ASKS:
                self._notices.popitem(last=False)
        mark = (anchor.lower(), _answer_key(emoji), notice)
        if mark in told:
            return False
        handover.undo(partial(told.discard, mark))
        if len(told) < MAX_REACTIONS:
            told.add(mark)
        return True

    async def _on_console_remark(self, ev: natsbus.RemarkEvent) -> None:
        """A person's remark from the console (RT-6.11 step 14, ADR-031): told to the asking session
        alone. Anything else is dropped, logged with the reason and the home alone, once a minute."""
        why = await self._console_remark(ev)
        if why:
            level = logging.DEBUG if why == NOT_OWN_ASK else logging.INFO
            self._answer_drops.warn(f"remark: {why}", ev.where, "nats: dropped a console remark in ~%s: %s",
                                    ev.where, why, level=level)

    async def _console_remark(self, ev: natsbus.RemarkEvent) -> str:
        """_on_console_remark's checks and its event; the reason it was dropped, "" when told. Raises while the open
        asks cannot be read, so the remark is tried again (RT-6.65 step 4)."""
        ch, got = ev.where, ev.remark
        cid = (await self._people_map()).get(ch)
        if cid is None:
            return "the channel is not known"
        if ch != self._s.home:
            return "not in this session's home"
        # RT-6.42 step 9a: the bus brought it with the own attestation there; should that have run out since,
        # it waits here, and what comes after it behind it. Nothing below gives the loop away before it is judged.
        if (bus := self._live()) is not None:
            await bus.people_known()
        asks.must_read(identity.key_now(self))
        ask = self._own_open_ask(ch, got.ask)
        if ask is None:
            return NOT_OWN_ASK
        if _host_ask(ask):
            return "the ask is this server's own, not the agent's"
        uid = person_id(ev.anchor)
        asker = self._attested_humans().get(uid)
        if asker is None:
            return "the sender is not trusted by this session"
        # the name the agent reads and answers to, "@<name> …": the bridge's where it showed one
        asker = self._person_names.setdefault(uid, asker)
        target, root = post_id(ch, ev.stream_seq), post_id(ch, got.ask)
        ms = int(ev.time * 1000)
        raw = {"id": target, "channel_id": cid, "root_id": root, "user_id": uid, "create_at": ms,
               "message": got.text, "props": {}}
        post = Post(id=target, channel_id=cid, root_id=root, user_id=uid, create_at=ms, message=got.text,
                    raw=MappingProxyType(raw))
        # the message's links as any post's (RT-6.15), but no kind, PR or branch read out of the text:
        # a remark is no post of the a2a protocol
        post = dataclasses.replace(post, message=self.with_links(post).message)
        self._remarks[target] = post
        handover.undo(partial(self._remarks.pop, target, None))
        while len(self._remarks) > self._memory:
            self._remarks.popitem(last=False)
        # RT-6.14 step 2: what the agent answers next in the thread; it went to this agent alone
        handover.undo(self.questions.arrived(post, questions.Question(asker, to_agent=True, remark=target)))
        self._tell_person(RemarkEvent(post, cid, replayed=ev.replayed, stale=comeback.AWAY if ev.off else "",
                                      mark=self._pin(ch, ev.stream_seq)))
        return ""

    def remarks_of(self, root: str) -> list[Post]:
        """The console remarks held for the thread `root`, oldest first (RT-6.11 step 14)."""
        return sorted((p for p in self._remarks.values() if p.root_id == root), key=lambda p: p.create_at)

    def _keep_foreign(self, ev: natsbus.AnswerEvent) -> None:
        """RT-6.11 step 8, #1405: a console answer to another session's ask, kept for the reads
        alone: the ask is a post in the memory and the answer is not older than it."""
        post = self._posts.get(ev.where, OrderedDict()).get(ev.answer.ask)
        ms = int(ev.time * 1000)
        if post is None or not self._others_ask(post, ms):
            return
        choice = foreign_answers.choice_text(ev.answer.choice, a2a.ask_answer_list(post))
        got = foreign_answers.ForeignAnswer(person_id(ev.anchor), choice, ms, bool(ev.answer.proof),
                                            trusted=self._person_approves(ev.anchor))
        self._foreign.keep(post.id, got)

    def _others_ask(self, post: Post, ms: int) -> bool:
        """An ask of another agent posted by `ms`: not a person's post, and not this session's
        own, which it can only tell with a name."""
        me = identity.key_now(self)
        agents = post.kind == a2a.ASK and not is_person(post.user_id)
        return agents and bool(me) and post.user_id != me and ms >= post.create_at

    def foreign_console_answers(self, post: Post) -> list[foreign_answers.ForeignAnswer]:
        """The console answers kept for another session's ask `post`; none older than it (a number
        a stream reset used again). One whose person also answered by a reaction is marked."""
        got = [a for a in self._foreign.of(post.id) if a.at >= post.create_at]
        if not got:
            return got
        reacted = self._answering_reactors(post)
        return [dataclasses.replace(a, also_reacted=a.user_id in reacted) for a in got]

    def _answering_reactors(self, post: Post) -> set[str]:
        """Who has a yes, no or alternative reaction on `post`, as person ids: a reaction read
        from the chat's history that names a Mattermost account is nobody's (UNBOUND)."""
        bus = self._live()
        out: set[str] = set()
        for r in post.reactions:
            if a2a.answer_of(r.emoji_name) is None and a2a.choice_of(r.emoji_name) is None:
                continue
            if bus is None or is_person(r.user_id):
                out.add(r.user_id)
            else:
                out.add(person_id(natsbus.UNBOUND))
        return out

    def _card_mismatch(self, ask: natsbus.OpenAsk, got: str, cut: bool, v1: str, full: str) -> str:
        """Why the card hash of a console answer does not count for `ask`, "" when it does. #667 part 2:
        the full card's hash (v2, v3 for a classed ask) covers the ask's whole wording, so it counts
        also for an ask the record cut; v1 counts only for one it did not cut."""
        if natsbus.card_whole(ask) and hmac.compare_digest(got, full):
            return ""
        bus = self._live()
        if cut or (bus is not None and bus.card_cut(ask.mm)):
            return "the card was cut"  # the console showed less than its wording: answer in the chat
        return "" if hmac.compare_digest(got, v1) else CARD_MISMATCH

    async def _take_answer(self, ask: natsbus.OpenAsk, anchor: str, emoji: str,
                           nonce: tuple[str, int] | None, bound: approvals.Binding | None = None) -> str:
        """Whether a console answer is told: "" when it is, else why not (#1168). A repeat
        (_new_answer, a signed answer never one of an unsigned) is dropped before its nonce is
        spent; a signed one spends its nonce (off the loop: the lock may wait), and one whose nonce
        was used before is taken back from what _new_answer remembered, so the person's earlier
        answer stands. While the claim runs, the same answer again is a repeat of this one.

        #1653 (RT-6.56 step 5): the nonce is spent for `bound`, this very answer (this session, the
        ask, the person, the answer's stream sequence and server time). When the process ends after
        the claim and before the inbox hands the answer over, the next one gets it again (RT-6.65)
        and the claim lets exactly it pass once more; the inbox drops one that was handed over (its
        key is in the asks file's SEEN). Within one process the claim passes once: a hand-over that failed or
        was cancelled after it leaves the answer's nonce as spent for it (`_claimed`), for its next try alone."""
        before = self._held_answer(ask, anchor)
        handover.undo(partial(self._forget_answer, ask, anchor, before))
        approves = self._person_approves(anchor)
        if self._answer_counts(nonce is not None, approves):  # #1881: theirs counts now, the card's note is done
            askrefused.BOOK.drop(ask.mm)
        if not self._new_answer(ask, anchor, emoji, CONSOLE, approves, nonce is not None):
            return REPEAT
        if nonce is None:
            return ""
        claim = (nonce[0], bound)
        if await asyncio.to_thread(self._spend, claim, nonce[1]):
            self._claimed = None
            handover.undo(partial(setattr, self, "_claimed", claim))
            return ""
        self._forget_answer(ask, anchor, before)
        _remember(self._spent_before, (ask.mm, anchor))  # #1596: signed once, not to be checked again
        return "the signed approval was used before"

    def _spend(self, claim: tuple[str, approvals.Binding | None], exp: int) -> bool:
        """Off the loop: whether the nonce passes for this answer, spent now or by a try of the same answer before.
        `_claimed` is noted here, in the thread: a hand-over cancelled meanwhile never hears the result."""
        with self._claim_lock:
            if self._claimed != claim and not self._nonces.claim(claim[0], exp, int(time.time()), binding=claim[1]):
                return False
            self._claimed = claim
            return True

    def _verify_proof(self, ask: natsbus.OpenAsk, got: natsbus.ConsoleAnswer, anchor: str,
                      card: str, bound: approvals.Binding | None = None,
                      ) -> tuple[str | Refusal, tuple[str, int] | None]:
        """RT-6.56: the signed approval a console answer carries, checked at this host against its
        pinned keys (approvals.verify): (why not, None) or ("", its nonce and end when it counts as
        signed, else None). The signer must be the answer's own subject and the approval's answer
        the answer's choice. The nonce is not spent here: _take_answer spends it once the answer is
        told, so one dropped as a repeat keeps its nonce (#1168). An answer without a proof is
        ("", None); on a host that pins no key a proof is ignored and the answer goes on as
        unsigned, as before 0.125.0 (a host that pins nothing wants no signature). `bound` is the
        answer itself (#1653, _verified). (RAN_OUT, None) for an approval that was refused as expired
        and holds in everything else (#1656, _only_ran_out): a notice, never an approval."""
        if not got.proof or not trust.load().pinned:
            return "", None
        if not _takes_proof(ask):
            return "the ask takes no signed approval", None
        try:
            facts = approvals.AskFacts(
                id=ask.mm, agent=self.own_name(), home=self._s.home.lstrip("~").lower(), card=card,
                cls=ask.cls, action=ask.action, object=ask.object, scope=ask.scope, answers=(got.choice,))
            verified = self._verified(got.proof, facts, bound)
        except signedobj.SignedObjectError as exc:
            if exc.rule == "expired" and self._only_ran_out(got.proof, facts, anchor, bound):
                return RAN_OUT, None
            return _refused_proof(exc.rule, got.proof, anchor), None  # RT-6.56 step 5b (#1881): told, or the log line
        if verified.signer.lower() != anchor.lower():
            return "the signed approval is another person's", None
        return "", (verified.nonce, verified.exp)

    @staticmethod
    def _only_ran_out(proof: bytes, facts: approvals.AskFacts, anchor: str, bound: approvals.Binding | None) -> bool:
        """RT-6.56 step 5a (#1656): whether an approval refused as expired holds in everything but the time. It is
        verified once more, whole, with only its times (and its certificate's) held against the answer's own
        server time (approvals.verify's `valid_at`): the ask and its card, the answer, today's pin and keys and
        every signature as of now, and the signer must be the answer's own subject. So an answer that itself came
        into the stream after the approval's end, a forged or garbled one, another ask's or person's and one whose
        key is no longer pinned are not it. Nothing is read from or written to the used nonces here."""
        if bound is None or bound.at <= 0:
            return False
        try:
            verified = approvals.verify(proof, facts, trust.load(), int(time.time()), valid_at=bound.at // 1000)
        except signedobj.SignedObjectError:
            return False
        return verified.signer.lower() == anchor.lower()

    def _verified(self, proof: bytes, facts: approvals.AskFacts,
                  bound: approvals.Binding | None) -> approvals.Verified:
        """approvals.verify by this host's clock and today's pins. #1653 (RT-6.56 step 5): an approval
        that ran out since is held against the answer's own server time when this very answer spent
        its nonce before (NonceStore.bound): it was good when it came, and the process ended before
        the hand-over. Pins, keys and signatures are checked as of now in both."""
        state, now = trust.load(), int(time.time())
        try:
            return approvals.verify(proof, facts, state, now)
        except signedobj.SignedObjectError as exc:
            if exc.rule != "expired" or bound is None:
                raise
            if not self._nonces.bound(approvals.nonce_of(proof), bound, now):
                raise
            return approvals.verify(proof, facts, state, now, valid_at=bound.at // 1000)

    def _judge(self, key: tuple[str, ...], anchor: str, approved: bool | None = None, *,
               lift: bool = True) -> None:
        """Remember how an event was judged as it came (RT-6.42 step 9): when `anchor` does not
        approve (_person_approves; or, when given, not `approved`) for the reads. `lift=False` is
        the history read's: it may only add a key to `_unapproved`, never lift a live event's
        judgement by today's record (a forged or replayed answer would otherwise approve an
        answer held back)."""
        bus = self._live()
        if bus is None:
            if lift:
                self._unapproved.pop(key, None)
            return
        if self._person_approves(anchor) if approved is None else approved:
            if not lift:
                return
            self._unapproved.pop(key, None)
        else:
            _remember(self._unapproved, key)

    async def held_by_askers(self, posts: Sequence[Post]) -> dict[str, bool]:
        # Only on a pinned host, as asks.held_asks: unpinned the asker's `answered` (only
        # what its server noted) can lag what the chat shows, and the chat decides as before.
        bus = self._live()
        if bus is None or not trust.pinned():
            return {}
        return held_in_records(posts, bus.ask_states(), lambda p: p.user_id)  # an agent's post: its name

    async def asks_waiting(self) -> dict[str, set[str]]:
        bus = self._live()
        return {agent: {a.mm for a in states if not a.answered}
                for agent, states in (bus.ask_states() if bus is not None else {}).items()
                if len(states) < askstate.STATE_MAX}

    async def unapproved(self, posts: Sequence[Post]) -> set[tuple[str, ...]]:
        """What of these came over NATS from a person without a fresh approver record, as
        the event was judged (RT-6.42 step 9): a post by its Mattermost id, a reaction by
        its post, emoji and its person's anchor (UNBOUND for a Mattermost account). Fail
        closed: a non-approver's answer never answers an ask (tasks.ask_answered)."""
        bus = self._live()
        if bus is None or not self._unapproved:
            return set()
        out: set[tuple[str, ...]] = set()
        for p in posts:
            if ("post", p.id) in self._unapproved:
                out.add(("post", p.id))
            for r in p.reactions:
                # a reaction read from the NATS memory names its person (hu:<anchor>) itself
                anchor = r.user_id[len(PERSON):] if is_person(r.user_id) else natsbus.UNBOUND
                if ("reaction", p.id, r.emoji_name, anchor) in self._unapproved:
                    out.add(("reaction", p.id, r.emoji_name, r.user_id))
        return out

    async def _with_files(self, post: Post) -> Post:
        """A person's files: the ids the body named stay, else the count in the raw post; no
        Mattermost read (ADR-032, #831: no session has a Mattermost bot, so none reads a post's
        files there)."""
        return post

    def _person_post(self, ev: natsbus.PersonEvent, channel_id: str) -> Post:
        """A person's post as a read gives it: its Mattermost id, its root (the NATS post
        `root` names when it is in the memory, else `mm_root`), author person_id(anchor),
        no props (the body has none), the server's time, and the files the body names by
        their Mattermost ids (plan B piece 15, RT-6.42 step 2), kept with their channel so
        get_file takes the bridge."""
        m, ch = ev.message, ev.where
        root = ""
        if m.root is not None and self._on_nats(ch, m.root):
            root = post_id(ch, m.root)
        elif m.mm_root:
            root = m.mm_root
        raw: dict[str, Any] = {"id": m.mm, "channel_id": channel_id, "root_id": root,
                               "user_id": person_id(ev.anchor), "create_at": int(ev.time * 1000),
                               "message": m.text, "props": {}}
        ids = tuple(FileInfo(id=i) for i in m.files)
        if ids:
            raw["file_count"] = len(ids)  # the files stay on Mattermost, by their ids
            # with_links rebuilds the post from raw (client.files_of reads file_ids)
            raw["file_ids"] = list(m.files)
            files.saw(ids, channel_id)  # RT-6.23: the channel get_file reads them in
        elif m.file_count:
            raw["file_count"] = m.file_count  # an older bridge names only the count
        if m.cut:
            raw["cut"] = True
        if m.edit_at:
            # RT-6.42 step 1: the bridge's catch-up read it after it was edited (Cb-Edited): shown edited, and a
            # yes in it approves nothing (server._edited)
            raw["edit_at"] = m.edit_at
        return Post(id=m.mm, channel_id=channel_id, root_id=root, user_id=raw["user_id"],
                    create_at=raw["create_at"], edit_at=m.edit_at, message=m.text, kind=a2a.kind_of(raw),
                    pr=a2a.pr_of(raw), branch=a2a.branch_of(raw), files=ids,
                    raw=MappingProxyType(raw))

    async def trusted_humans(self) -> dict[str, str]:
        """A person over NATS by each anchor of this session's own fresh attestation (RT-6.41),
        under the name it was attested with (RT-6.42 step 9). UNBOUND is no anchor: never one of
        them. The login service's alone (_attested_humans): no Mattermost id from the host, no
        lookup."""
        return self._attested_humans()

    async def humans_among(self, names: set[str]) -> set[str]:
        """The names of people (RT-6.11), from the directory alone, without a Mattermost read:
        the people of this session's own attestation (ADR-032 point 4). Without the bus, nobody:
        the names stay as written, and the bridge posts every mention but an ask's own as plain
        text."""
        bus = self._live()
        if bus is None:
            return set()
        att = self._own_attestation()
        people = {n.lower() for _, n in (att.trusted if att is not None else ()) if n}
        return {n for n in names if n.lower() in people}

    async def may_approve(self, user_id: str) -> bool | None:
        """A person over NATS approves by being one of the attested trusted anchors
        (_person_approves, RT-6.42 step 9); a Mattermost account never does."""
        if not is_person(user_id):
            return False
        return self._person_approves(user_id[len(PERSON):])

    def _person_approves(self, anchor: str) -> bool:
        """Whether a person over NATS, the sender `anchor` of a `<bus>.hu` event, approves
        (RT-6.42 step 9). With plan B piece 4 on, by being one of this session's own attested
        trusted anchors (RT-6.41 step 6, the owner's decision of 2026-11-27, #266): the bridge
        carries a post under an anchor only for an account whose binding the login service
        proved and Mattermost still shows, and no approver flag counts on Mattermost's side.
        Off, by a fresh approver record of the anchor (natsbus.approver). Never for UNBOUND, and
        nobody without a bus or, with the piece on, without a fresh own attestation."""
        bus = self._live()
        if bus is None or anchor == natsbus.UNBOUND:
            return False
        if self._piece4():
            att = self._own_attestation()
            return att is not None and any(a == anchor for a, _ in att.trusted)
        return bus.approver(anchor)

    async def bot_accounts(self, user_ids: set[str]) -> set[str]:
        nats = {i for i in user_ids if is_nats_user(i)}
        rest = {i for i in user_ids if not is_nats_user(i) and not is_person(i)}
        bots, known = self._known2(rest)  # plan B piece 2: a bot the bridge made (its record)
        rest -= known
        return (known & set(bots)) | nats  # no Mattermost read for any other id

    # --- reading ---------------------------------------------------------------------------
    def _shown(self, ch: str, seq: int) -> Post:
        """The post with its reactions and reply count, as a read gives it."""
        post = self._posts[ch][seq]
        reactions = tuple(
            Reaction(user_id=self._uid(sender), post_id=post.id, emoji_name=emoji, create_at=ms)
            for (emoji, sender), ms in sorted(self._reacts.get(seq, {}).items(), key=lambda kv: kv[1]))
        replies = len(self._children.get(post.id, ()))
        return dataclasses.replace(post, reactions=reactions, reply_count=replies)

    def _channel_posts(self, ch: str) -> list[Post]:
        """The channel's remembered posts, oldest first."""
        return [self._shown(ch, seq) for seq in sorted(self._posts.get(ch, {}))]

    # --- people's history through the bridge (plan B piece 5b, RT-6.42 step 11) ---------------
    def _history_now_ms(self) -> int:
        """The server's now (Mattermost's clock if it is ahead), in epoch ms, as the bridge's."""
        bus = self._live()
        return int(max(time.time(), bus.server_now if bus is not None else 0.0) * 1000)

    def _history_bound(self) -> int:
        """The oldest `since` the bridge reads: 14 days back, a minute inside its floor so its
        own clock never refuses the first read."""
        return max(0, self._history_now_ms() - HISTORY_MAX_AGE_MS + HISTORY_MARGIN_MS)

    def _history_since(self, since_ms: int | None) -> int:
        """The `since` a channel read asks with: the caller's cursor, but never older than the
        bridge's 14-day bound (`tasks.since_ms()` is exactly 14 days, which the bridge refuses);
        the bound itself without a cursor."""
        bound = self._history_bound()
        if since_ms is not None and since_ms > 0:
            return max(int(since_ms), bound)
        return bound

    async def _history(self, channel: str, *, since: int | None = None, thread: str = "",
                       limit: int = HISTORY_LIMIT, newest: bool = False,
                       before: str = "", nats_thread: str = "",
                       timeout: float | None = None,
                       retry_busy: bool = False) -> tuple[Mapping[str, Any] | None, list[Any]]:
        """One history request, its parts collected: the last result and every part's posts. Where a part
        carried `copies` (ADR-046), the last result names those of all parts.

        `since` is a channel read's lower bound, `thread` a Mattermost post id's thread; the
        bridge refuses both together. `newest` reads the channel's window from its newest post
        back, one Mattermost page, `before` its cursor (#457). One request runs at a time (the bridge answers `busy` to
        a second read). A failed or malformed answer raises, which the reads turn into nothing:
        never Mattermost for a channel whose people are on the bus. `timeout` (#1862: the time a
        deadline leaves) bounds the wait for the lock and the request, at most HISTORY_SEC, and
        with `retry_busy` (the window walk's pages only, never a thread read) a `busy` answer is
        asked again every HISTORY_BUSY_RETRY_SEC, within it, else for HISTORY_SEC at most: a read cut
        at its deadline still runs on the bridge, which refuses the next one while it does, and a
        caller without a deadline after a cut one still reads whole.
        """
        bus = self._live()
        if bus is None or getattr(bus, "_nc", None) is None:
            raise _HistoryError("the bus is not connected")
        payload = _history_payload(channel, since=since, thread=thread, limit=limit, newest=newest,
                                   before=before, nats_thread=nats_thread)
        answer = await self._history_ask(cast(NatsBus, bus), payload, timeout, retry_busy)
        parts: Any = answer.get("parts") if isinstance(answer, Mapping) and "parts" in answer else [answer]
        if not isinstance(parts, list) or not parts:
            raise _HistoryError("the bridge's history answer has no parts")
        posts: list[Any] = []
        last: Mapping[str, Any] | None = None
        for result in parts:
            if not isinstance(result, Mapping) or result.get("v") != 1:
                raise _HistoryError("the bridge's history answer is not a v1 result")
            if result.get("channel") != channel:
                raise _HistoryError("the bridge's history answer names another channel")
            got = result.get("posts")
            if not isinstance(got, list):
                raise _HistoryError("the bridge's history answer has no post list")
            posts.extend(got)
            self._take_words(channel, result)
            last = result
        return _with_copies(last, parts), posts

    def _take_words(self, channel: str, result: Mapping[str, Any]) -> None:
        """ADR-046, RT-6.42 step 11: the bridge's word on its own posts in one part of a history answer, `copies`
        (the copies its id map names) and `notes` (its note lines), kept by Mattermost id. Each entry is read
        strictly and one that does not hold is dropped alone: the page is never lost over it. The newest word on a
        post stands; an answer that does not name a post takes nothing back, and only the bound lets the oldest
        go (COPY_WORDS_MAX)."""
        copies, notes = result.get("copies"), result.get("notes")
        if isinstance(copies, Mapping):
            self._proving.add(channel)
        said = [(i, _copy_word(channel, i, e)) for i, e in (copies.items() if isinstance(copies, Mapping) else ())]
        said += [(i, _note_word(channel, i, of)) for i, of in (notes.items() if isinstance(notes, Mapping) else ())]
        for mm_id, word in said:
            if word is not None:
                self._bridge_words[mm_id] = word
                self._bridge_words.move_to_end(mm_id)
        while len(self._bridge_words) > COPY_WORDS_MAX:
            self._bridge_words.popitem(last=False)

    def bridge_word(self, mm_post: str) -> BridgeWord | None:
        """What the bridge said of the Mattermost post `mm_post` in a history answer this port read (ADR-046):
        the post it copies with its NATS sender, or the post its note line is about; None where it said
        nothing. A copy a read showed under its bus id (`_shown_post`) is found by that id too, where the word
        names that very post and, where the host holds that post, its time (a copy is never older than its original).
        For reading and attribution alone: it sets no trust, wakes nobody and makes no task."""
        shown = self._shown_words.get(mm_post)
        if shown is None:
            return self._bridge_words.get(mm_post)
        word = self._bridge_words.get(shown)
        if word is None or word.of != mm_post:
            return None
        if word.seq not in self._posts.get(word.home, {}):
            return word
        return word if word.at_ms == self._posts[word.home][word.seq].create_at else None

    def _shown_under(self, bus_id: str, mm_post: str) -> None:
        """Notes that a read shows the copy `mm_post` under `bus_id`, for `bridge_word`; bounded as the words are."""
        self._shown_words[bus_id] = mm_post
        self._shown_words.move_to_end(bus_id)
        while len(self._shown_words) > COPY_WORDS_MAX:
            self._shown_words.popitem(last=False)

    def _said_copy(self, home: str, seq: int, mm_post: str) -> bool:
        """ADR-046: whether the bridge named `mm_post` the copy of exactly the home's post `seq`, of the sender and
        the time this host holds for it. A post in the memory: its NATS sender and its `create_at`. One the
        memory lacks: only an open ask of this session, by the session's own name and the ask's second (the asks
        file keeps whole seconds). A word without a sender or a time proves nothing: a reset stream numbers anew,
        and the id map may still name the old copy of a number, even one of the same sender."""
        word = self._bridge_words.get(mm_post)
        if word is None or word.note or (word.home, word.seq) != (home, seq) or not word.sender or not word.at:
            return False
        sender = self._sender_of(home, seq)
        if sender is not None:
            return word.sender == sender and stream_ms(word.at) == self._posts[home][seq].create_at
        bus = self._live()
        if bus is None or word.sender != bus.name or seq in self._posts.get(home, {}):
            return False
        asked = self._open_ask_at(home, seq)
        return asked is not None and stream_ms(word.at) // 1000 == asked

    def _said_another(self, home: str, seq: int, mm_post: str) -> bool:
        """ADR-046: whether the bridge named `mm_post` the copy of the home's post `seq` with a time that is not the
        one this host holds for it (the post in the memory, else the open ask): a number used again is another
        post, so the copy is not this post's, under whichever bot it stands. No where the bridge named no time or
        the host holds none."""
        word = self._bridge_words.get(mm_post)
        if word is None or word.note or (word.home, word.seq) != (home, seq) or not word.at:
            return False
        if seq in self._posts.get(home, {}):
            return stream_ms(word.at) != self._posts[home][seq].create_at
        asked = self._open_ask_at(home, seq)
        return asked is not None and stream_ms(word.at) // 1000 != asked

    def _older_than_original(self, home: str, seq: int, made: int) -> bool:
        """A copy is never older than its original: whether a Mattermost post made at `made` (its `create_at`, ms)
        lies before the time this host holds for the home's post `seq` (the post in its memory, else the open
        ask), the margin for two clocks left out (asks.BEFORE_ASK_SEC). A post without a time is taken for older.
        No where the host holds no time for the post."""
        if seq in self._posts.get(home, {}):
            held = self._posts[home][seq].create_at
        else:
            asked = self._open_ask_at(home, seq)
            if asked is None:
                return False
            held = asked * 1000
        return made <= 0 or held - made > asks.BEFORE_ASK_SEC * 1000

    def _open_ask_at(self, home: str, seq: int) -> int | None:
        """The second this session's open ask `seq` of the home was posted at, as the asks file keeps it
        (`asks.add`: the post's `create_at`, cut to seconds); None for no open ask and where the asks cannot be read."""
        if self._open_ask(home, seq) is not True:
            return None
        try:
            return next((int(a.asked) for a in self._asks() if a.mm == post_id(home, seq)), None)
        except Exception as exc:  # noqa: BLE001 — unknown: no proof
            log.info("nats: the open asks were not read (%s)", type(exc).__name__)
            return None

    async def _history_copies(self, channel: str,
                              raws: Sequence[Mapping[str, Any]]) -> dict[str, str]:
        """The bridge's copies in an answer that mirror a NATS post this session has: the
        copy's Mattermost id -> the NATS post id. A copy must be the bridge's: the answer marks
        its author a bot (`bot`) and the author check of the live path (`_bridge_author`)
        passes; a member's post with a forged `<prefix>nats_id` is no copy, so a reply to it
        is not re-rooted onto the NATS post it names."""
        out: dict[str, str] = {}
        for raw in raws:
            if raw.get("bot") is not True:
                continue
            props = raw.get("props")
            if not isinstance(props, Mapping):
                continue
            got = parse_post_id(str(props.get(f"{self._s.props_prefix}{_NATS_ID}", "")))
            if got is None or got[0] != channel or not self._on_nats(channel, got[1]):
                continue
            raw_id = _text(raw, "id")
            if not raw_id:
                continue
            made = raw.get("create_at")
            if not await self._bridge_author(channel, got[1], _text(raw, "user_id"), raw_id,
                                             made if isinstance(made, int) and not isinstance(made, bool) else 0):
                continue
            out[raw_id] = post_id(channel, got[1])
        return out

    async def _history_ask(self, bus: NatsBus, payload: Mapping[str, Any], timeout: float | None,
                           retry_busy: bool = False) -> Any:
        """`_history`'s request; a `busy` answer is asked again while time is left (#1862): within
        a `timeout`, else for HISTORY_SEC; only with `retry_busy` (the window walk's pages)."""
        end = None if timeout is None else time.monotonic() + timeout
        # only with `retry_busy` (the window walk's pages, #1862 review): a thread read is never asked again
        retry_end = None if not retry_busy else end if end is not None else time.monotonic() + bridge_requests.HISTORY_SEC
        while True:
            wait = None if end is None else min(bridge_requests.HISTORY_SEC, max(0.0, end - time.monotonic()))
            try:
                async with asyncio.timeout(wait), self._history_lock:
                    return await bridge_requests.request(bus, "history", payload, timeout=wait)
            except bridge_requests.RequestError as exc:
                if (retry_end is None or not _history_busy(exc)
                        or retry_end - time.monotonic() <= HISTORY_BUSY_RETRY_SEC):
                    raise
            await asyncio.sleep(HISTORY_BUSY_RETRY_SEC)

    @staticmethod
    def _history_record(raw: Mapping[str, Any], anchor: str, account: str) -> Mapping[str, Any] | None:
        """The account record the answer names beside a post or reaction, or None when it is
        absent or does not belong to that account and anchor (it approves nothing then)."""
        record = raw.get("account")
        if not isinstance(record, Mapping) or record.get("v") != 1:
            return None
        if record.get("account") != account or record.get("anchor") != anchor:
            return None
        return record

    def _history_record_fresh(self, record: Mapping[str, Any]) -> bool:
        """RT-6.42's freshness rule for an account record: `exp` after the server's now, and
        never past its write plus 15 minutes (`ACCOUNT_MAX_SEC`)."""
        exp, iat = record.get("exp"), record.get("iat")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return False
        if isinstance(iat, bool) or not isinstance(iat, (int, float)):
            return False
        bus = self._live()
        now = bus.server_now if bus is not None else time.time()
        return min(float(exp), float(iat) + natsbus.ACCOUNT_MAX_SEC) > now

    def _history_approves(self, record: Mapping[str, Any] | None, anchor: str) -> bool:
        """Whether the record beside a post or reaction approves, exactly as a live event's is
        judged: an `approver` record that is fresh; with plan B piece 4 on, the trusted anchor
        alone (as live, no flag). A stale or absent record still names the person, it approves
        nothing."""
        if not anchor or anchor == natsbus.UNBOUND:
            return False
        if self._piece4():
            return self._person_approves(anchor)
        return record is not None and record.get("approver") is True \
            and self._history_record_fresh(record)

    def _history_reaction_list(self, channel: str, post_id: str,
                               raw: Mapping[str, Any]) -> list[Reaction]:
        """The reactions the answer carries on one post, each authored `hu:<anchor>` (an
        account bound to nobody `hu:-`) and judged with its own record, as a live one is."""
        meta = raw.get("metadata")
        rows = meta.get("reactions") if isinstance(meta, Mapping) else None
        if not isinstance(rows, list):
            return []
        out: list[Reaction] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            emoji = _text(row, "emoji_name")
            create_at = row.get("create_at")
            if not emoji or isinstance(create_at, bool) or not isinstance(create_at, int):
                continue  # a reaction without its emoji or time is no reaction (strictness)
            anchor = _text(row, "anchor") or natsbus.UNBOUND
            record = self._history_record(row, anchor, str(row.get("user_id") or ""))
            uid = person_id(anchor)
            name = record.get("name") if record is not None else None
            self._person_names.setdefault(uid, str(name or anchor))
            self._judge(("reaction", post_id, emoji, anchor), anchor,
                        self._history_approves(record, anchor), lift=False)
            out.append(Reaction(user_id=uid, post_id=post_id, emoji_name=emoji,
                                create_at=create_at))
        return out

    def _history_post(self, channel: str, raw: Mapping[str, Any],
                      copies: Mapping[str, str]) -> Post | None:
        """One post of the bridge's history as the port reads it.

        A person's post keeps its Mattermost id and is authored `hu:<anchor>` (`hu:-` for an
        account bound to nobody) with empty props, as a live person's post; a bot's post (an
        agent's, an ask, a copy) keeps Mattermost's author and props, so its kind and an ask's
        title read as on Mattermost. A person's reply to a copy this session has is threaded
        under the NATS post, as a live event's `root` is.
        """
        pid = raw.get("id")
        if not isinstance(pid, str) or not pid:
            return None
        channel_id = _text(raw, "channel_id")
        expected = (self._ids or {}).get(channel, "")
        if not _ID.fullmatch(channel_id) or (expected and channel_id != expected):
            return None  # no Mattermost id, or another channel's: no post of this read
        create_at = raw.get("create_at")
        if isinstance(create_at, bool) or not isinstance(create_at, int):
            return None  # a post without a time is no post of the history
        anchor = _text(raw, "anchor")
        record = self._history_record(raw, anchor, str(raw.get("user_id") or ""))
        target = copies.get(pid, pid)  # a copy's reactions are the NATS post's
        # with the agents' kept from NATS (none under a copy's NATS id: those are in the memory)
        kept = tuple(self._with_kept_mm(channel, target, self._history_reaction_list(channel, target, raw)))
        reactions = tuple(self._with_agent_eyes(channel, pid, raw, kept))
        if anchor and not raw.get("bot"):
            # A person's post: the live path's shape, Mattermost's props dropped.
            uid = person_id(anchor)
            name = record.get("name") if record is not None else None
            self._person_names.setdefault(uid, str(name or anchor))
            self._judge(("post", pid), anchor, self._history_approves(record, anchor), lift=False)
            root = _text(raw, "root_id")
            body: dict[str, Any] = {"id": pid, "channel_id": channel_id,
                                    "root_id": copies.get(root, root), "user_id": uid,
                                    "create_at": create_at,
                                    "message": str(raw.get("message") or ""), "props": {}}
            if isinstance(raw.get("edit_at"), int) and not isinstance(raw.get("edit_at"), bool):
                body["edit_at"] = raw["edit_at"]
            if isinstance(raw.get("file_count"), int) and not isinstance(raw.get("file_count"), bool):
                body["file_count"] = raw["file_count"]
        elif raw.get("bot"):
            # A bot's post (an agent's, an ask, a copy): Mattermost's own author, kind and props.
            body = {k: v for k, v in raw.items() if k not in ("anchor", "account", "bot", "agent_reactions")}
        else:
            # An account bound to nobody: a person over NATS under `-`, as the live path has it.
            uid = person_id(natsbus.UNBOUND)
            self._judge(("post", pid), natsbus.UNBOUND, False, lift=False)
            root = _text(raw, "root_id")
            body = {"id": pid, "channel_id": channel_id, "root_id": copies.get(root, root),
                    "user_id": uid, "create_at": create_at,
                    "message": str(raw.get("message") or ""), "props": {}}
            if isinstance(raw.get("edit_at"), int) and not isinstance(raw.get("edit_at"), bool):
                body["edit_at"] = raw["edit_at"]
            if isinstance(raw.get("file_count"), int) and not isinstance(raw.get("file_count"), bool):
                body["file_count"] = raw["file_count"]
        self._history_files(raw, body, channel_id)
        base = Post(id=pid, channel_id=channel_id, root_id=str(body.get("root_id") or ""),
                    user_id=str(body.get("user_id") or ""), create_at=create_at,
                    message=str(body.get("message") or ""), raw=MappingProxyType(dict(body)))
        post = self.with_links(base)  # the adapter's one mapping of Mattermost's JSON
        if is_person(post.user_id):
            post = dataclasses.replace(post, title="")  # a person's post is no ask of ours
        self._note_mm(pid, channel)
        post = dataclasses.replace(post, reactions=reactions)
        if pid in copies:
            self._add_history_reactions(copies[pid], reactions)  # a copy's are the NATS post's
        if is_person(post.user_id) and parse_post_id(post.root_id) and self._piece6(channel):
            # Plan B piece 6 (RT-6.11): a person's reply in the thread of a NATS post is read
            # with that thread, as a live one is (Mattermost has it under the copy's id).
            self._person_replies[post.id] = post
            while len(self._person_replies) > self._memory:
                self._person_replies.popitem(last=False)
        return post

    @staticmethod
    def _history_files(raw: Mapping[str, Any], body: dict[str, Any], channel_id: str) -> None:
        """The files' ids a history post names (RT-6.42 step 2, RT-6.23 step 1, #528), by the
        live path's rule (`_person_post`): the bridge names them only while plan B piece 15
        is on for the channel; checked as a live body's (natsbus.file_ids) and kept with their
        channel, so get_file takes the bridge, which checks the file is in that channel. A
        malformed or oversized list is dropped: the post keeps its count, never an error."""
        body.pop("file_ids", None)  # a bot's post copies the answer: only checked ids stay
        listed = raw.get("file_ids")
        try:
            ids = natsbus.file_ids(listed) if isinstance(listed, list) else ()
        except natsbus.MessageError as exc:
            log.info("nats: a history post's file ids dropped, its count kept (%s)", exc)
            ids = ()
        if ids:
            body["file_ids"] = list(ids)  # with_links reads them (client.files_of)
            body["file_count"] = len(ids)
            files.saw([FileInfo(id=i) for i in ids], channel_id)

    def _add_history_reactions(self, target: str, reactions: Sequence[Reaction]) -> None:
        """The reactions of a checked copy are the NATS post's, as a live person's reaction on
        one is (`_on_person`): keep them in the memory's reaction bucket, so the post's read
        shows them after `_unmirrored` drops the copy."""
        got = parse_post_id(target)
        if got is None:
            return
        ch, seq = got
        if ch not in self._posts or seq not in self._posts[ch]:
            return  # the NATS post is not in the memory: nothing to show them on
        bucket = self._reacts.setdefault(seq, {})
        for reaction in reactions:
            key = (reaction.emoji_name, reaction.user_id)
            if key in bucket or len(bucket) < MAX_REACTIONS:
                bucket[key] = reaction.create_at

    async def _history_back(self, channel: str, *, since_ms: int | None, pages: int,
                            deadline: float | None = None,
                            floor_ms: int | None = None) -> tuple[list[Post], history_cache.Reach] | None:
        """A channel's people's posts of the window from `since_ms` on, read from the newest
        post back (#457), oldest first: each request is one Mattermost page on the bridge, and
        the page cap leaves out the OLDEST posts, never people's newest. At most `pages` pages,
        deduped by post id; a failed or malformed answer is nothing, never Mattermost's posts.
        The raws of the contiguous range read are kept for HISTORY_CACHE_SEC and mapped and
        judged again at every call (`history_cache`, #1861, RT-6.14 step 3); one walk per
        channel runs at a time, shared; with the posts how far this very read reached and why it
        ended (never another caller's: two may read the same channel at once). What was read
        before a failed page stands. None when the bridge is older and refuses the newest
        read: the caller walks forward (`_history_posts`), and the newest read is asked again
        after HISTORY_NEWEST_RETRY_SEC. `deadline` (monotonic, #1862): the read ends there as an
        error of TIME, with what was read by then; the walk it joined goes on for the others.
        `floor_ms` (#1862, ADR-047): the walk stops below it, on this host only; the bridge request
        keeps `since`, so nothing changes on the wire. A read with a floor that joined a deeper walk
        (the stall check's) answers once that walk has read below its floor, the newest page read over
        it again where the walk began before this read came (`Flights.run`'s `over`)."""
        if (self._no_newest_at is not None
                and time.monotonic() - self._no_newest_at < HISTORY_NEWEST_RETRY_SEC):
            return None
        since = self._history_since(since_ms)
        try:
            walk = partial(self._history_walk_back, channel, since, pages, deadline, floor_ms)
            known = await self._flights.run(channel, walk, deadline=deadline, floor=floor_ms,
                                            over=lambda got: walk(over=got))
        except history_cache.NoNewest:
            self._no_newest_at = time.monotonic()
            log.info("nats: the bridge does not read ~%s newest first yet: it walks forward", channel)
            return None
        self._no_newest_at = None
        reach = known.reach(since)
        _note_reach(channel, reach, pages)
        raws = [raw for raw in known.raws if _raw_at(raw) >= since]
        raws.reverse()  # newest first as read: reversed, a stable sort keeps one millisecond's order
        raws.sort(key=lambda raw: at if isinstance(at := raw.get("create_at"), int) else 0)
        try:
            copies = await self._history_copies(channel, raws)
            posts = [post for post in (self._history_post(channel, raw, copies) for raw in raws)
                     if post is not None]
        except Exception as exc:  # noqa: BLE001 — a malformed answer maps to nothing
            log.warning("nats: the history read of ~%s did not map (%s): nothing read",
                        channel, _why(exc))
            return [], history_cache.Reach(self._history_now_ms(), history_cache.ERROR,
                                           "the answer did not map", newest_failed=True)
        if since_ms is not None and since_ms > 0:
            posts = [post for post in posts if post.create_at >= since_ms]  # since, as Mattermost's
        return posts, reach

    async def _history_walk_back(self, channel: str, since: int, pages: int,
                                 deadline: float | None = None, floor: int | None = None, *,
                                 over: history_cache.Known | None = None) -> history_cache.Known:
        """The shared walk of `_history_back` (#1861): the known range of `channel`, its live-touched
        posts read again by their threads, kept in the cache unless it was dropped meanwhile. `over`
        (#1862): the newest pages over another walk's answer so far, for one caller: nothing kept,
        the live marks stay for the walk that keeps."""
        gen = self._known.gen(channel)
        old = self._known.fresh(channel) if over is None else over
        touched = self._known.marks(channel)  # forgotten only by a commit that read them fresh

        async def page(before: str, timeout: float | None = None) -> tuple[Mapping[str, Any] | None, list[Any]]:
            try:
                return await self._history(channel, since=since, newest=True, before=before, timeout=timeout,
                                           retry_busy=True)
            except Exception as exc:
                if all(part in str(exc) for part in _NO_NEWEST):  # at any page: old and new bridges may answer in turn
                    raise history_cache.NoNewest(str(exc)) from exc
                raise

        async def thread(mm: str, timeout: float | None = None) -> tuple[Mapping[str, Any] | None, list[Any]]:
            try:
                return await self._history(channel, thread=mm, limit=HISTORY_LIMIT, timeout=timeout)
            except Exception as exc:
                if self._thread_not_in(exc):  # deleted: the bridge answers with an error, not an empty thread
                    return None, []
                raise

        if over is not None:
            return await history_cache.walk(page, old, since, max(0, pages), touched=touched, time_of=_raw_at,
                                            read_thread=thread, deadline=deadline, floor=floor)
        return await history_cache.walk(page, old, since, max(0, pages), touched=touched, time_of=_raw_at,
                                        read_thread=thread, deadline=deadline, floor=floor,
                                        progress=lambda known: self._flights.progress(channel, known),
                                        commit=lambda known, applied: self._known.put(channel, known, gen,
                                                                                      applied))

    def _forget_known(self, channels: Iterable[str] | None = None) -> None:
        """Drop the task window's known ranges (#1861): of `channels`, all without."""
        self._known.drop(None if channels is None else list(channels))

    async def _history_posts(self, channel: str, *, since_ms: int | None, per_page: int | None,
                             pages: int = HISTORY_PAGES) -> list[Post]:
        """A channel's people's posts from the bridge, oldest first.

        The bridge answers the OLDEST `limit` posts from `since` on, so the first request asks
        with the caller's `per_page` once and later ones with the full page, walking forward
        while `more`. At most `pages` pages, deduped by post id; a failed or malformed answer is
        nothing, never Mattermost's posts.
        """
        posts, _more = await self._history_walk(channel, since_ms=since_ms, per_page=per_page,
                                                pages=pages)
        return posts

    async def _history_walk(self, channel: str, *, since_ms: int | None, per_page: int | None,
                            pages: int = HISTORY_PAGES, strict: bool = False,
                            cursor_out: list[int] | None = None) -> tuple[list[Post], bool]:
        """`_history_posts` with whether the page cap left `more` posts unread (the oldest
        window, not the newest). `strict`: a failed or malformed answer raises instead of
        reading nothing (the replay tries again). `cursor_out` gets the cursor of the next
        unread page when the page cap left posts unread (the replay goes on there)."""
        if per_page is not None and per_page <= 0:
            return [], False
        since = self._history_since(since_ms)
        # The first request asks with the caller's per_page once; later pages ask the full page,
        # since the bridge answers the OLDEST window from `since` on.
        limit = HISTORY_LIMIT if per_page is None else min(max(1, per_page), HISTORY_LIMIT)
        raws: list[Mapping[str, Any]] = []
        seen: set[str] = set()
        cursor = since
        more_left = False
        try:
            for page in range(max(0, pages)):
                last, got = await self._history(channel, since=cursor, limit=limit)
                if last is None:
                    break
                for raw in got:
                    if not isinstance(raw, Mapping):
                        continue
                    pid = raw.get("id")
                    if not isinstance(pid, str) or not pid or pid in seen:
                        continue
                    seen.add(pid)
                    raws.append(raw)
                more = last.get("more") is True
                if not more:
                    break
                nxt = last.get("next")
                if not isinstance(nxt, int) or isinstance(nxt, bool) or nxt <= cursor:
                    log.warning("nats: the history read of ~%s says more but names no cursor", channel)
                    break
                cursor = nxt
                if page + 1 >= max(0, pages):
                    more_left = True  # the page cap, with posts still past it
                    break
                limit = HISTORY_LIMIT  # reach the newest side of the oldest-first answer
        except Exception as exc:  # noqa: BLE001 — the read is empty, never Mattermost
            log.warning("nats: the history read of ~%s failed (%s): nothing read",
                        channel, str(exc)[:200])
            if strict:
                raise
            return [], False
        if more_left:
            log.warning("nats: the history read of ~%s stopped at %d pages (cursor %d) with more "
                        "remaining: this is the oldest window, not the newest",
                        channel, pages, cursor)
        try:
            copies = await self._history_copies(channel, raws)
            posts = [post for post in (self._history_post(channel, raw, copies) for raw in raws)
                     if post is not None]
        except Exception as exc:  # noqa: BLE001 — a malformed answer maps to nothing
            log.warning("nats: the history read of ~%s did not map (%s): nothing read",
                        channel, _why(exc))
            if strict:
                raise
            return [], False
        if since_ms is not None and since_ms > 0:
            posts = [post for post in posts if post.create_at >= since_ms]  # since, as Mattermost's
        if cursor_out is not None and more_left:
            cursor_out.append(cursor)
        return posts, more_left

    async def _history_recent(self, channel: str, per_page: int,
                              pages: int = HISTORY_PAGES) -> list[Post]:
        """The newest `per_page` posts of a channel with no cursor.

        The bridge answers the oldest window from `since` on, so a read from 14 days back
        presents the oldest posts as recent. Walk the narrowest window that holds them whole:
        one day, else three, else fourteen; stop when `per_page` posts are there without
        `more`. A window still `more` at the page cap is returned as it is (widening could only
        push the newest posts further away).
        """
        if per_page <= 0:
            return []
        now = self._history_now_ms()
        posts: list[Post] = []
        deadline = time.monotonic() + LIST_RECENT_SEC
        for days in (1, 3, 14):
            try:
                async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                    posts, more = await self._history_walk(
                        channel, since_ms=now - days * 24 * 60 * 60 * 1000, per_page=per_page,
                        pages=pages)
            except TimeoutError:
                # Out of time (a slow bridge): the narrower window's posts are what there is. The
                # caller says so (`partial`), RT-6.2 step 1.
                self.partial_read = True
                log.warning("nats: the history read of ~%s ran out of time: %d post(s) of the "
                            "narrower window", channel, len(posts))
                return posts
            if more or len(posts) >= per_page:
                return posts
        return posts

    async def _history_thread(self, channel: str, post_id: str) -> Thread:
        """A person's thread from the bridge: the answer's root and posts in Mattermost's
        order. A failed or malformed answer (a root that is no Mattermost id of its posts) is
        an empty thread, never Mattermost's."""
        try:
            return await self._history_thread_at(channel, post_id)
        except Exception as exc:  # noqa: BLE001 — nothing read, never Mattermost
            log.warning("nats: the history read of thread %s in ~%s failed (%s): nothing read",
                        post_id, channel, _why(exc))
            return Thread(post_id)

    async def _history_thread_at(self, channel: str, post_id: str) -> Thread:
        """`_history_thread` that raises: a request failure, a malformed answer, or a root
        that is no Mattermost id of its posts. The root must be a top-level post; a reply
        whose Mattermost root is not this thread is dropped, as a live event's root check."""
        last, got = await self._history(channel, thread=post_id, limit=HISTORY_LIMIT)
        root = _text(last, "thread") if last is not None else ""
        if not _ID.fullmatch(root):
            raise _HistoryError("the bridge's history thread names no root")
        kept = _thread_raws([raw for raw in got if isinstance(raw, Mapping)], root)
        copies = await self._history_copies(channel, kept)
        posts = [post for post in (self._history_post(channel, raw, copies) for raw in kept)
                 if post is not None]
        if not any(p.id == root for p in posts):
            raise _HistoryError("the bridge's history thread has no root among its posts")
        self._note_mm(root, channel)
        return Thread(root, order=tuple(p.id for p in posts), posts=tuple(posts))

    def _piece5_homes(self) -> list[str]:
        """The channels whose people read through the bridge now (piece 5 on, switch known):
        the homes, then the guests and the lobby over NATS (piece 12, #430)."""
        return [ch for ch in self._channels() if self._piece5(ch)]

    @staticmethod
    def _thread_not_in(exc: BaseException) -> bool:
        """The bridge's "not this channel" answers: its code says one of them (the thread lies
        elsewhere, the agent's bot is not a member, the agent announced no membership of the
        channel), never its words. While a bridge from before this release is still met, its
        three texts answer too — one release, then the code alone (#437's review: an old bridge
        sends none, and a session must not raise where it once fell back)."""
        if getattr(exc, "code", "") == "not_this_channel":
            return True
        text = str(exc)
        return ("the thread is not in ~" in text or "not a channel of that agent" in text
                or "the agent's bot is not in " in text)

    async def _own_membership_seen(self, channels: Sequence[str]) -> None:
        """#856: wait up to THREAD_READY_SEC until this session's own membership of each of
        `channels` came back on the presence stream (the bridge reads the same stream) and the
        bridge's record of this session's own bot is there (the bridge reads history only with
        that bot, which it makes after the session's first presence); returns at once when both
        are, or without a bus; waits at most once per session. Never raises."""
        bus = self._live()
        if bus is None or not bus.name or self._thread_ready_waited:
            return
        self._thread_ready_waited = True  # once per session: a bridge that never makes the bot costs one wait
        name = bus.name

        def ready() -> bool:
            rec = bus.bot_record(name)
            return rec is not None and bool(rec.bot) and all(bus.is_member(ch, name) for ch in channels)

        loop = asyncio.get_running_loop()
        end = loop.time() + THREAD_READY_SEC
        while not ready() and loop.time() < end:
            await asyncio.sleep(0.1)

    async def _history_thread_any(self, post_id: str) -> Thread | None:
        """The thread of a post id the session never read, from the piece-5 channel it belongs to:
        each such channel is asked (the bridge's request needs one). Only an answer coded
        `not_this_channel` means "not this one" - whether the thread lies elsewhere, the agent's
        bot is not a member, or the agent announced no membership of the channel; any other
        failure raises, never Mattermost's read. None means no piece-5 channel has the post.

        One deadline for the whole walk (#481's review, low 3): each read may take the bridge
        up to the bridge's HISTORY_SEC, so a stale bridge would cost that per channel; the walk asks nothing
        when no channel is switched, and the deadline makes it one wait in all."""
        channels = self._piece5_homes()
        if not channels:
            return None
        try:
            async with asyncio.timeout(bridge_requests.HISTORY_SEC):
                # #856: the bridge answers a history read only for a member it has read; a
                # session that just started has announced its membership, but the bridge may
                # not have read it yet. Wait for the own announcement to come back on the
                # presence stream, then ask again a few times before "no home has it".
                await self._own_membership_seen(channels)
                for delay in (*THREAD_RETRY_SEC, None):
                    for home in channels:
                        try:
                            return await self._history_thread_at(home, post_id)
                        except bridge_requests.RequestError as exc:
                            # `pending`: the bridge is not ready for this agent yet (its owner's
                            # binding, #856), asked again like "not this channel"
                            if self._thread_not_in(exc) or getattr(exc, "code", "") == PENDING_CODE:
                                continue
                            raise
                    if delay is not None:
                        await asyncio.sleep(delay)
                return None
        except TimeoutError:
            log.warning("nats: the bridge did not answer the thread lookup within %.0f s",
                        bridge_requests.HISTORY_SEC)
            raise NatsPortRefusal(
                "the bridge did not answer the lookup of that post's thread within "
                f"{bridge_requests.HISTORY_SEC:.0f} s: ask again, or pass the channel it is in") from None

    async def _history_reactions_any(self, post_id: str) -> list[Reaction] | None:
        """`_history_reactions` for a post id the session never read, from the piece-5 channel it
        belongs to; None when no piece-5 channel has it, a failure raises as in
        `_history_thread_any`, whose one deadline for the whole walk this shares (#481)."""
        channels = self._piece5_homes()
        if not channels:
            return None
        try:
            async with asyncio.timeout(bridge_requests.HISTORY_SEC):
                for home in channels:
                    try:
                        thread = await self._history_thread_at(home, post_id)
                    except bridge_requests.RequestError as exc:
                        if self._thread_not_in(exc):
                            continue
                        raise
                    return [reaction for post in thread.posts if post.id == post_id
                            for reaction in post.reactions]
                return None
        except TimeoutError:
            log.warning("nats: the bridge did not answer the thread lookup within %.0f s",
                        bridge_requests.HISTORY_SEC)
            raise NatsPortRefusal(
                "the bridge did not answer the lookup of that post's thread within "
                f"{bridge_requests.HISTORY_SEC:.0f} s: ask again, or pass the channel it is in") from None

    async def _history_reactions(self, channel: str, post_id: str) -> list[Reaction]:
        """A post's reactions from the bridge's thread answer. A failed answer or a post it
        does not carry gives nothing, never Mattermost's reactions."""
        try:
            _, got = await self._history(channel, thread=post_id, limit=HISTORY_LIMIT)
        except Exception as exc:  # noqa: BLE001 — nothing read, never Mattermost
            log.warning("nats: the history read of reactions on %s in ~%s failed (%s): nothing read",
                        post_id, channel, str(exc)[:200])
            return self._with_kept_mm(channel, post_id, ())
        raw = next((row for row in got if isinstance(row, Mapping) and row.get("id") == post_id), None)
        if raw is None:
            return self._with_kept_mm(channel, post_id, ())
        kept = self._with_kept_mm(channel, post_id, self._history_reaction_list(channel, post_id, raw))
        return self._with_agent_eyes(channel, post_id, raw, kept)

    async def thread(self, post_id: str) -> Thread:
        got = parse_post_id(post_id)
        if got is None:
            channel = self._mm_post_channel.get(post_id)
            if channel is not None:
                if self._piece5(channel):
                    return await self._history_thread(channel, post_id)
            else:
                # The id names no channel: ask each piece-5 channel first (the bridge's request
                # needs one). None means no such home has it; any other failure raised above.
                found = await self._history_thread_any(post_id)
                if found is not None:
                    return found
            # A known channel without the switch, or no channel with the post: no Mattermost to
            # ask. #856: never an empty thread without a word: no home of this session has the
            # post, or the bridge does not count this session as a member yet.
            raise NatsPortRefusal(
                "no home of this session has that post, or the bridge does not count this "
                "session as a member there yet: ask again in a moment, or pass a post id this "
                "session read")
        ch, seq = got
        self._home(ch)
        known = self._posts[ch].get(seq) if ch in self._posts else None
        if known is None:
            raise BusNotFound("the post is not in this session's NATS memory")
        root = known.root_id or known.id
        posts = self._memory_thread(ch, root)
        if not any(p.id == root for p in posts):
            raise BusNotFound("the thread's root is no longer in this session's NATS memory")
        return Thread(root, order=tuple(p.id for p in posts), posts=tuple(posts))

    async def shown_thread(self, post_id: str) -> Thread:
        """#1629: the tool `get_thread`'s read, and only its: `thread`, and where the session's
        memory lacks a bus id's post or its root, the bridge's history (RT-6.42 step 11). The
        checks that read a thread to decide (whose thread, a root's sender, a mandate, a follow)
        call `thread`, which stays unsure on such a thread and asks no bridge: a copy read here
        carries its bus id and would read as the original."""
        try:
            return await self.thread(post_id)
        except BusNotFound:
            got = parse_post_id(post_id)
            if got is None:
                raise
        ch, seq = got
        held = self._posts.get(ch)
        known = held.get(seq) if held is not None else None
        if known is None:
            return await self._bus_thread(ch, post_id)
        root = known.root_id or known.id
        if parse_post_id(root) is not None:
            return await self._bus_thread(ch, root)
        # a reply to a person's post: its root's own thread, never empty without a word (#856)
        thread = await self._history_thread(ch, root)
        if not thread.posts:
            raise BusNotFound("the thread's root is a person's post, and the channel's history "
                              "did not give its thread")
        return thread

    def thread_in_memory(self, root_id: str) -> list[Post]:
        """The posts of `root_id`'s thread this session's memory holds, oldest first, [] for none; asks nobody. The
        open call's reading where `thread` cannot give it (its root fell out of the memory, RT-6.62 step 7)."""
        got = parse_post_id(root_id)
        ch = got[0] if got is not None else self._mm_post_channel.get(root_id)
        return self._memory_thread(ch, root_id) if ch is not None and ch in self._posts else []

    def _memory_thread(self, ch: str, root: str) -> list[Post]:
        """The thread's posts this session's memory holds, people's replies among them (plan B
        piece 6), oldest first."""
        posts = [p for p in self._channel_posts(ch) if root in (p.id, p.root_id)]
        people = [self._without_withdrawn(ch, p) for p in self._person_replies.values() if p.root_id == root]
        return sorted([*posts, *people], key=lambda p: p.create_at) if people else posts

    async def _bus_thread(self, ch: str, asked: str) -> Thread:
        """#1629: a thread of `ch` by a bus id this session's memory lacks (it joined later, or
        the memory let it go), read from the bridge's history (RT-6.42 step 11). Only to a bridge
        whose signal names piece 13: an older one refuses the payload's key. What is read is only
        shown (`_bus_thread_of`). The refusals are literals (#702): `ch` comes from the caller's
        id, so it is not in their text; a failure that may carry the bridge's words stays a
        `NatsPortError`, judged by the credential scan."""
        bus = self._live()
        if bus is None or getattr(bus, "_nc", None) is None:
            raise BusNotFound(f"{_NOT_HELD}, and the bus is not connected to ask the bridge's history")
        if BUS_THREAD_PIECE not in bus.bridge_pieces(ch):
            raise BusNotFound(f"{_NOT_HELD}, and the channel's bridge reads no thread by its bus id "
                              "(it does from 0.133.0)")
        try:
            last, got = await self._history(ch, nats_thread=asked)
            return await self._bus_thread_of(ch, last, got)
        except _HistoryError as exc:
            raise NatsPortError(f"{_NOT_HELD}, and the channel's history was not read ({exc})") from None
        except Exception as exc:  # noqa: BLE001 — the bridge's refusal, by its code
            if getattr(exc, "code", "") == "not_found":
                raise BusNotFound(f"{_NOT_HELD}, and the channel's history has no copy of it either") from None
            if self._thread_not_in(exc):
                raise NatsPortRefusal("the bridge does not count this session as a member of that "
                                      "channel yet: ask again in a moment") from None
            raise NatsPortError(f"{_NOT_HELD}, and the channel's history was not read "
                                f"({str(exc)[:160] or type(exc).__name__})") from None

    async def _bus_thread_of(self, ch: str, last: Mapping[str, Any] | None, got: list[Any]) -> Thread:
        """The bridge's answer to a bus id's thread, for showing only (#1629): what this session's
        memory holds of the thread counts, never the copy, and no checked copy stands twice. A copy
        the memory lacks keeps Mattermost's author and props and takes its bus id (`_shown_copies`),
        so an agent answers in the thread by it; it approves, assigns and confirms nothing a direct
        read would not, and a person's reply in it is shown as the Mattermost thread read shows it.
        A bot's post naming a post the memory holds takes its bus id only as a checked copy
        (`_history_copies`: by the bot's record, or by the bridge's word, ADR-046): any other keeps
        its Mattermost id and stands beside the post it names."""
        root_mm = _text(last, "thread") if last is not None else ""
        if not _ID.fullmatch(root_mm):
            raise _HistoryError("the bridge's history thread names no root")
        kept = _thread_raws([raw for raw in got if isinstance(raw, Mapping)], root_mm)
        copies = await self._history_copies(ch, kept)
        said = last.get("copies") if last is not None else None
        shown = {**self._shown_copies(ch, kept, said if isinstance(said, Mapping) else None), **copies}
        root = shown.get(root_mm, root_mm)
        posts: dict[str, Post] = {p.id: p for p in self._memory_thread(ch, root)}
        for raw in kept:
            post = await self._shown_post(ch, raw, shown, copies)
            if post is not None and post.id not in posts:
                posts[post.id] = post
        if root not in posts:
            raise _HistoryError("the bridge's history thread has no root among its posts")
        self._note_mm(root_mm, ch)
        # the root first, whenever the bridge copied it (after an outage, later than its replies)
        replies = sorted((p for p in posts.values() if p.id != root), key=lambda p: p.create_at)
        ordered = [posts[root], *replies]
        return Thread(root, order=tuple(p.id for p in ordered), posts=tuple(ordered))

    def _shown_copies(self, ch: str, raws: Sequence[Mapping[str, Any]],
                      said: Mapping[str, Any] | None = None) -> dict[str, str]:
        """#1629: the bridge's copies in a bus id's thread by their `<prefix>nats_id` of `ch`,
        Mattermost id -> bus id, for showing only, of posts the memory does not hold. The bridge
        marks a bot's post (`bot`), and the bridge checked the asked copy's prop itself; the author
        is not taken for the sender (`_history_copies` alone does that, for posts the memory
        holds: a bot's post naming one of those that it did not take is no copy to show as it).
        `said` is the answer's `copies` (ADR-046, RT-6.42 step 11): from a bridge that proves its
        copies only a post it named the copy of that very bus id is shown under it, so another
        bot's post that carries the prop keeps its Mattermost id; None, an older bridge: as before."""
        held: Mapping[int, Post] = self._posts.get(ch) or {}
        out: dict[str, str] = {}
        for raw in raws:
            bus_id = _copy_bus_id(ch, raw, self._s.props_prefix)
            got = parse_post_id(bus_id) if bus_id is not None else None
            if got is not None and got[1] not in held and _text(raw, "id") and _named(ch, raw, bus_id, said):
                out[_text(raw, "id")] = post_id(ch, got[1])
        return out

    async def _shown_post(self, ch: str, raw: Mapping[str, Any], shown: Mapping[str, str],
                          copies: Mapping[str, str]) -> Post | None:
        """One post of a bus id's thread: the memory's own where it holds the copy's post, else
        the history's under the copy's bus id (#1629). Only the vetted `copies` reach
        `_history_post`, which keeps a person's reply and a copy's reactions under the NATS post
        they name; `shown` renames the post, its root and its reactions for showing only."""
        bus_id = shown.get(_text(raw, "id"))
        if bus_id is not None:
            got = parse_post_id(bus_id)
            held = self._posts.get(ch)
            mine = held.get(got[1]) if got is not None and held is not None else None
            if mine is not None:
                return mine
        post = self._history_post(ch, raw, copies)
        if post is None:
            return None
        pid, root = bus_id or post.id, shown.get(post.root_id, post.root_id)
        if (pid, root) == (post.id, post.root_id):
            return post
        if pid != post.id:
            self._shown_under(pid, post.id)
        reactions = tuple(dataclasses.replace(r, post_id=pid) for r in post.reactions)
        return dataclasses.replace(post, id=pid, root_id=root, reactions=reactions,
                                   raw=MappingProxyType({**post.raw, "id": pid, "root_id": root}))

    def known_post(self, post_id: str) -> Post | None:
        """The post `post_id` as this session's NATS memory holds it, a DM (`n1:@dm:<seq>`) too, None when it holds
        none (RT-6.63 step 7: a held post read again for its release, without a thread)."""
        seq = parse_dm_id(post_id)
        got = (DM_SINCE, seq) if seq is not None else parse_post_id(post_id)
        if got is None:
            return None
        held = self._posts.get(got[0])
        post = held.get(got[1]) if held is not None else None
        return self.with_links(post) if post is not None else None

    def _rewind(self, since: dict[str, tuple[int, int]], key: str) -> dict[str, tuple[int, int]]:
        """The first login's cursors, rewound once per process: the home's to its oldest held post (RT-6.63 step 7),
        a channel's to its oldest range of missing posts (RT-6.35 step 3a), the DM lane's to the oldest DM a reply may
        answer (RT-6.67 step 11, #1770); `_rewound` says how far the replay is handed to nobody."""
        from . import foreignrewind  # late: it reads the store

        marks = since
        since, self._rewound = foreignrewind.rewind(since, key, self._s.home)
        since, self._rewound = latepost.rewind(since, self._rewound, key, marks)
        since, mark = persondm.rewind(since, key)
        if mark is not None:
            self._rewound[DM_SINCE] = mark
        return since

    def _replayed_for_gate(self, ch: str, seq: int, created_ms: int) -> bool:
        """A post the rewound consumer replays (RT-6.63 step 7): kept in the memory, handed to nobody, since the
        agent had it before (up to the read mark's sequence and time, or before this process without one), but one that
        was missing then (`_late`)."""
        if _in_replay(self._rewound.get(ch), seq, created_ms, self._born_ms):
            return True
        self._rewound.pop(ch, None)  # past the replay: from here on as always
        return False

    def _late(self, ch: str, seq: int, created_ms: int) -> latepost.Late | None:
        """What keeps the place of a post of the replay that was missing (RT-6.35 step 3a); None for any other, and for
        one from before the session began. Where a line of the marks cannot be read, one outside the lines that can may
        have been missing too: it is not handed on, which would be the whole replay, but its copy counts not as had
        (`_doubted`)."""
        marks = watermark.read(identity.key_now(self))
        if watermark.before_start(marks, created_ms):
            return None
        if watermark.within(watermark.ranges_in(marks, ch), seq):
            return self._lates.pin(ch, seq)
        if watermark.GAP in marks:
            self._doubted.setdefault(ch, set()).add(seq)
        return None

    async def late_copy(self, post: Post) -> latepost.Late | None:
        """What keeps the place of a missing post whose copy `post` is, by an author only the bridge posts under
        (`_had_before`); None for any other post."""
        got = parse_post_id(str(post.props.get(f"{self._s.props_prefix}{_NATS_ID}", "")))
        if got is None or not watermark.within(watermark.noted(identity.key_now(self), got[0]), got[1]):
            return None
        if await self.nats_name(post.channel_id) != got[0]:
            return None
        agent = self._recorded_agent(post.user_id)
        ours = bool(agent) and await self._agent_bot(post.user_id, got[0], {agent})
        return self._lates.pin(*got) if ours else None

    async def post_channel_id(self, post_id: str) -> str:
        got = parse_post_id(post_id)
        ids = await self.resolve()
        if got is None:
            # A person's Mattermost post: the channel the session saw it in, else the one its
            # root lookup finds (_mm_root_channel); no Mattermost read tells (ADR-032).
            seen = self._mm_where.get(post_id, self._mm_post_channel.get(post_id))
            name = seen if seen is not None else await self._mm_root_channel(post_id, self._s.home)
            if not name or name not in ids:
                raise BusNotFound("the post is in no NATS home of this session: no Mattermost to ask "
                                  "which channel it is in")
            return ids[name]
        if got[0] not in ids:
            raise BusNotFound("the post's channel is no NATS home of this session")
        return ids[got[0]]

    def _merged(self, name: str, others: Iterable[Post], keep: Callable[[Post], bool]) -> list[Post]:
        """A NATS home's posts (those `keep` lets through) and Mattermost's `others` in
        the same channel (a person's post, an ask, a BYE), oldest first."""
        got = {p.id: p for p in others}
        if self._person_replies:
            # plan B piece 6: a person's reply to an ask over NATS, in the NATS post's thread
            # (Mattermost has it under the copy's id)
            cid = (self._ids or {}).get(name)
            # The kept copy stands, with the reactions of the post as just read where it was: a copy
            # that came live holds none (#1841).
            for p in self._person_replies.values():
                if p.channel_id == cid and keep(p):
                    read = got.get(p.id)
                    p = p if read is None else dataclasses.replace(p, reactions=read.reactions)
                    got[p.id] = self._without_withdrawn(name, p)
        got.update({p.id: p for p in self._channel_posts(name) if keep(p)})
        return sorted(got.values(), key=lambda p: p.create_at)

    async def channel_posts(self, channel_id: str, *, per_page: int | None = None,
                            since_ms: int | None = None) -> list[Post]:
        name = await self.nats_name(channel_id)
        if name is None:
            return []  # no NATS home: no Mattermost to read
        if since_ms is None and per_page is not None:
            mm = await self._history_recent(name, per_page)  # newest N: narrow, then widen
        else:
            mm = await self._history_posts(name, since_ms=since_ms, per_page=per_page)
        # the bridge's copies: NATS has them (RT-6.36 step 4); after a mark also those had before (#1807)
        mm = await self._unmirrored(name, mm, after_mark=since_ms is not None)
        posts = self._merged(name, mm, lambda p: since_ms is None or p.create_at >= since_ms)
        posts.reverse()  # newest first
        return posts[:per_page] if per_page is not None else posts

    async def list_recent(self, *, channel_id: str | None = None, per_page: int = 20,
                          since_ms: int | None = None) -> list[Post]:
        self.partial_read = False  # set again when `_history_recent` ran out of time
        cid = await self._home_or(channel_id)
        name = await self.nats_name(cid)
        if name is None:
            return []  # no NATS home: no Mattermost to read
        if since_ms is None:
            mm = await self._history_recent(name, per_page)  # newest N: narrow, then widen
        else:
            mm = await self._history_posts(name, since_ms=since_ms, per_page=per_page)
        mm = await self._unmirrored(name, mm)  # the bridge's copies: NATS has them (RT-6.36 step 4)
        posts = self._merged(name, mm, lambda p: since_ms is None or p.create_at >= since_ms)
        if since_ms is None:
            posts = posts[-per_page:] if per_page > 0 else []
        return [self.with_links(p) for p in posts]

    async def posts_after(self, since_ms: int, *, channel_id: str | None = None,
                          max_pages: int = 25) -> list[Post]:
        posts, _reach = await self.posts_after_reach(since_ms, channel_id=channel_id, max_pages=max_pages)
        return posts

    async def posts_after_reach(self, since_ms: int, *, channel_id: str | None = None, max_pages: int = 25,
                                deadline: float | None = None,
                                floor_ms: int | None = None) -> tuple[list[Post], history_cache.Reach | None]:
        """`posts_after` with how far this very read of people's posts reached and why it ended
        (#1861, RT-6.14 step 3): None without a NATS home; an older bridge's forward walk says its
        own (`_forward_reach`).
        `deadline` (monotonic, #1862, the coordinator's): the read answers by then, cut as an error
        of TIME; an older bridge's forward walk ends there with nothing, saying the bridge is too old. `floor_ms` (#1862, ADR-047, the
        coordinator's reading window): the walk stops below it and the answer is
        `history_cache.floored` (the posts from it on, with what is held of their threads and the
        authors' cards); the bridge request keeps the 14-day `since_ms`."""
        cid = await self._home_or(channel_id)
        name = await self.nats_name(cid)
        if name is None:
            return [], None  # no NATS home: no Mattermost to read
        own = deadline  # an older bridge's forward walk ends only by a caller's own deadline
        # the whole window, newest first (#457); an older bridge: forward, as before. A walk without a
        # caller's deadline (the stall check, ASSIGNMENTS, the hand-over) is bounded all the same
        # (#1862 review): the busy retries of 25 pages could take many minutes.
        deadline = deadline if deadline is not None else time.monotonic() + history_cache.WALK_MAX_SEC
        got = await self._history_back(name, since_ms=since_ms, pages=max(0, max_pages), deadline=deadline,
                                       floor_ms=floor_ms)
        mm, reach = got if got is not None else await self._forward_reach(name, since_ms, max(0, max_pages), own)
        mm = await self._unmirrored(name, mm)  # the bridge's copies: NATS has them (RT-6.36 step 4)
        posts = self._merged(name, mm, lambda p: p.create_at >= since_ms)  # since, as Mattermost's
        return history_cache.floored(self._rehung(posts, {p.id for p in mm}), floor_ms), reach

    async def _forward_reach(self, channel: str, since_ms: int, pages: int,
                             deadline: float | None = None) -> tuple[list[Post], history_cache.Reach]:
        """An older bridge's forward walk with how far it reached (#1862, from its review), so the one
        note says a cut: a failed or malformed page, or the caller's `deadline` passed, is `partial`
        saying the bridge is too old (`history_cache.OLD_BRIDGE`: nothing read, never an empty window,
        and asking again does not help), the page cap with posts left `partial` too
        (`history_cache.FORWARD`: the oldest posts were read, the newest may be missing), a walk to the
        end the whole window."""
        now = self._history_now_ms()
        try:
            async with asyncio.timeout(None if deadline is None else max(0.0, deadline - time.monotonic())):
                posts, more = await self._history_walk(channel, since_ms=since_ms, per_page=None, pages=pages,
                                                       strict=True)
        except Exception as exc:  # noqa: BLE001 — nothing read, said so
            log.info("nats: an older bridge's forward read of ~%s did not end (%s)", channel, _why(exc))
            return [], history_cache.Reach(now, history_cache.ERROR, history_cache.OLD_BRIDGE, newest_failed=True)
        if more:
            return posts, history_cache.Reach(now, history_cache.ERROR, history_cache.FORWARD, newest_failed=True)
        return posts, history_cache.Reach(self._history_since(since_ms), history_cache.DONE)

    def _rehung(self, posts: list[Post], mm_ids: set[str]) -> list[Post]:
        """The work channel's read for tasks and the stall check (RT-6.14 step 3): an agent's
        reply that named a Mattermost root this session had not seen live (`_on_post` kept it
        top-level) goes back under that root when the bridge's history of this very channel
        holds the root. Only this read does it: the post as an event, its waking and its trust
        (`root_from_trusted_human`, a mandate) stay top-level, so a reply never inherits a
        trusted human's root it did not earn."""
        if not self._mm_claims or not mm_ids:
            return posts
        out = []
        for p in posts:
            got = parse_post_id(p.id)
            root = self._mm_claims.get(got[1], "") if got and not p.root_id else ""
            if root in mm_ids:
                raw = {**p.raw, "root_id": root}
                p = dataclasses.replace(p, root_id=root, raw=MappingProxyType(raw))
            out.append(p)
        return out

    async def reactions(self, post_id: str) -> list[Reaction]:
        got = parse_post_id(post_id)
        if got is None and (dm := parse_dm_id(post_id)) is not None:
            return [Reaction(user_id=sender, post_id=post_id, emoji_name=emoji, create_at=ms)
                    for (emoji, sender), ms in sorted(self._dm_reacts.get(dm, {}).items(), key=lambda kv: kv[1])]
        if got is None:
            channel = self._mm_post_channel.get(post_id)
            if channel is not None:
                if self._piece5(channel):
                    return await self._history_reactions(channel, post_id)
            else:
                # The id names no channel: ask each piece-5 channel first, as `thread` does.
                found = await self._history_reactions_any(post_id)
                if found is not None:
                    return found
            return []  # no Mattermost to ask, and no channel holds the post
        ch, seq = got
        self._home(ch)
        if ch not in self._posts or seq not in self._posts[ch]:
            return []
        return list(self._shown(ch, seq).reactions)

    async def member_channels(self) -> list[UnreadChannel]:
        """The adapter's, a NATS home marked `nats` with its newest remembered
        NATS post as `nats_last_post_at` (Mattermost does not know it): its NATS
        posts have a read watermark of their own (watermark.lane), and the unread
        count and the inbox's backfill compare each lane's newest with its mark. No Mattermost read (since 0.118.0): the NATS
        homes, guests and lobby are the rows, each with its NATS lane and its Mattermost lane
        dated by the newest person's post delivered over NATS (#450)."""
        rows: list[UnreadChannel] = []  # no Mattermost membership is read: no session has a bot
        ids = await self.resolve()
        newest = {ids[ch]: max((p.create_at for p in mem.values()), default=0)
                  for ch, mem in self._posts.items() if ch in ids}
        homes = set(ids.values())
        out = [dataclasses.replace(r, nats=True, nats_last_post_at=newest.get(r.channel_id, 0))
               if r.channel_id in homes else r for r in rows]
        # A guest or the lobby over NATS (plan B piece 12) the bot is no Mattermost member of:
        # a row of its own, so the count and the backfill read its NATS lane (RT-6.22 step 7).
        have = {r.channel_id for r in rows}
        more = dict(ids)
        # Without a bot no Mattermost read dates a row's Mattermost lane, where a person's posts
        # are (their Mattermost id): the newest one delivered over NATS does, or a person's post
        # that came before the first wait_for_events is never read (#450, RT-6.36 step 4).
        out += [UnreadChannel(cid, "O", name=ch, nats=True, nats_last_post_at=newest.get(cid, 0),
                              last_post_at=self._people_post_at.get(ch, 0))
                for ch, cid in more.items() if cid not in have]
        return out

    # --- the senders: agent names, no Mattermost accounts ----------------------------------------
    def _person_name(self, user_id: str) -> str:
        """The name a person over NATS is shown with: the bridge's (display only)."""
        return self._person_names.get(user_id) or user_id[len(PERSON):]

    def _name2(self, user_id: str, bots: dict[str, tuple[str, natsbus.BotRecord]]) -> str:
        """The name of a Mattermost account id from NATS records alone (plan B piece 2, RT-6.37
        step 6): the bridge's bot record names the agent's bot (its username); an id in no record
        is named by itself: no Mattermost call."""
        if user_id in bots:
            return bots[user_id][1].username or user_id
        return user_id

    def _known2(self, ids: set[str]) -> tuple[dict[str, tuple[str, natsbus.BotRecord]], set[str]]:
        """Plan B piece 2 (RT-6.37 step 6): the bridge's bot records and those of the Mattermost
        ids `ids` the NATS records know: a bot of a fresh bot record. Every other id (a registrar's or other bot in
        the lobby, a guest channel, the Mattermost half of a split home, a bot whose record
        lapsed) is answered by Mattermost as with the switch off: never a person by default.
        ({}, set()) with the switch off."""
        if not self._piece2():
            return {}, set()
        bots = self._bots2()
        return bots, {i for i in ids if i in bots}

    async def usernames(self, user_ids: set[str]) -> dict[str, str]:
        nats = {i for i in user_ids if is_nats_user(i)}
        people = {i for i in user_ids if is_person(i)}
        rest = set(user_ids) - nats - people
        bots, known = self._known2(rest)
        rest -= known
        # Mattermost cannot be read (#479): an id in no record (the bot of a session from before
        # the switch whose record lapsed, another bot) is named by itself.
        unread = {i: i for i in rest}
        out = {i: self._name2(i, bots) for i in known} | unread
        return out | {i: i for i in nats} | {i: self._person_name(i) for i in people}

    async def bot_agents(self, user_ids: set[str]) -> dict[str, str]:
        bots, _known = self._known2(set(user_ids))  # the fresh records, which _bots2 remembers
        fresh = {i: bots[i][0] for i in user_ids if i in bots}
        return {i: self._seen_bots[i] for i in user_ids if i in self._seen_bots} | fresh

    async def username(self, user_id: str) -> str:
        if is_person(user_id):
            return self._person_name(user_id)
        if is_nats_user(user_id):
            return user_id
        bots, known = self._known2({user_id})
        if known:
            return self._name2(user_id, bots)
        return user_id  # no Mattermost read (#479): an id in no record is named by itself

    async def await_senders(self, user_ids: set[str]) -> None:
        """RT-6.16 step 1, #1420: hold a judgement while a sender of it, or this session's own
        attestation (it names the trusted humans), is not read and the presence stream is not
        read through, at most SENDER_WAIT_SEC. One wait that ran out stands for SENDER_WAIT_SEC:
        the checks that follow do not each add theirs. Only postpones; changes no verdict."""
        end = time.monotonic() + SENDER_WAIT_SEC
        while self._senders_unread(user_ids):
            now = time.monotonic()
            if now < self._sender_gave_up + SENDER_WAIT_SEC:
                return
            if now >= end:
                self._sender_gave_up = now
                log.info("nats: judging senders whose records were not read within %.0f s", SENDER_WAIT_SEC)
                return
            await asyncio.sleep(0.02)

    def _senders_unread(self, user_ids: set[str]) -> bool:
        """Whether waiting can still tell more of these senders. A known one (its attestation
        and presence agree, and the own attestation is read) is never waited for. SENDER_GRACE_SEC
        holds on after `synced`: the server has said "nothing pending" before the last record."""
        bus = self._live()
        if bus is None:
            return False
        read_for = bus.synced_for()
        if read_for is not None and read_for >= SENDER_GRACE_SEC:
            return False
        if bus.attestation_of(bus.name) is None:
            return True
        return any(self._circle(u) is None for u in user_ids if is_nats_user(u))

    async def agents(self, user_ids: set[str]) -> set[str]:
        nats = {i for i in user_ids if is_nats_user(i)}
        rest = {i for i in user_ids if not is_nats_user(i) and not is_person(i)}
        # plan B piece 2: an id the records know is an agent when it is the bridge's bot of a
        # NATS name, a person's account is none; Mattermost answers for the rest (_known2)
        bots, known = self._known2(rest)
        rest -= known
        # No Mattermost read (#479): an id in no record is no agent (fail closed, as an owner that
        # cannot be read is foreign).
        return (known & set(bots)) | nats

    async def agent_owner(self, user_id: str, *, at: float | None = None) -> str | None:
        # `at` (server time) judges a post read back by the record that covered its time
        # (#438); no approval path passes it, and without it the live rule holds.
        # A NATS sender's owner is the one its presence proves (RT-6.37), else "" (an
        # owner that is none), which is foreign for the peer split (owners.read); not
        # None, which is "not readable" (also foreign, ADR-016, but logged as an outage).
        if is_person(user_id):
            return ""  # a person, no agent (RT-6.42)
        if not is_nats_user(user_id):
            bots, known = self._known2({user_id})
            if known:
                # plan B piece 2: no Mattermost read; the bridge's bot of a NATS name is judged
                # as the name is, a person's account has no owner (RT-6.37 step 6)
                return (await self.agent_owner(bots[user_id][0], at=at)) if user_id in bots else ""
        if self._piece4():
            return await self._owner4(user_id, at=at)
        if self._bus is None or self._fatal is not None:
            return ""
        if self._records_on() and self._circle(user_id) is None:
            # The login service writes records (one was seen in this process): a sender
            # without a usable one (none, expired, malformed, another anchor than its
            # presence) has no owner. The name comparison is only for a bus whose login
            # service writes none; it never comes back by an expiry (ADR-016).
            return ""
        return self._bus.owner_of(user_id)

    async def owner_reason(self, user_id: str) -> str:
        """Why no owner was read for `user_id` now (#429 point 3), for the event's
        `owner_reason`: `record expired`, `no record`, or `no bot link without a bot`.
        Display only: `agent_owner` alone decides, and it stays fail-closed."""
        if is_person(user_id):
            return "no agent"
        bus = self._live()
        if bus is None:
            return "the bus is not readable now"
        name = user_id
        if not is_nats_user(user_id):
            bots, known = self._known2({user_id})
            if known and user_id in bots:
                name = bots[user_id][0]  # a bridge bot: judged as its name
            elif known:
                return "no agent"
            else:
                # an agent's own bot (the mirror posts under it, RT-6.44): its link is the
                # bot's status, which only a session with a bot can read
                name = await self._linked_name(user_id)
                if not name:
                    if not any(bus.bot_of(n) == user_id for n in bus.presence_snapshot()):
                        return "no bot link"
                    return "no bot link without a bot"
        if bus.attestation_of(name) is not None:
            return ""  # a fresh record: foreign for another reason, never 'unknown'
        return "record expired" if bus.attestation_known(name) else "no record"

    def record_outlived(self, name: str) -> bool:
        """Whether `name`'s attestation here has expired and their presence is newer (#1615).
        Display only: `agent_owner` alone decides."""
        bus = self._live()
        return bus is not None and bus.attestation_outlived(name)

    def _circle(self, agent: str, *, at: float | None = None) -> AttestedCircle | None:
        """The agent's circle by anchors: its attestation, when the owner anchor in it is the
        one its presence subject pins; None otherwise (no usable attestation). With `at` (a post
        read from history, #438), the record that covered that time when the session kept one -
        it alone then, also against today's; when it kept none (the time is older than the
        short history, or before the session's start), the fresh one, as for a live post
        (decision 11 as corrected on 2026-12-02): never wider than the live judgement."""
        bus = self._bus if self._fatal is None else None
        if bus is None:
            return None
        att = (bus.attestation_covering(agent, at) if at is not None else None) or bus.attestation_of(agent)
        anchor = bus.anchor_of(agent)
        if att is None or not anchor or att.owner_anchor != anchor:
            return None
        return AttestedCircle(att.owner_anchor, frozenset(a for a, _ in att.trusted), att.cut,
                              att.owner_name, frozenset(n for _, n in att.trusted), att.home_owner)

    def _records_on(self) -> bool:
        """The login service writes records; with plan B piece 4 on always: then no owner is
        ever compared by name (_owner4, the crown's claimants)."""
        bus = self._bus if self._fatal is None else None
        return self._piece4() or (bus is not None and bus.records_on())

    def _own_anchors(self) -> frozenset[str] | None:
        bus = self._bus if self._fatal is None else None
        att = self._pinned(bus.attestation_of(bus.name) if bus is not None else None)
        return frozenset(a for a, _ in att.trusted) if att is not None else None

    async def attested_circle(self, user_id: str, *, at: float | None = None) -> AttestedCircle | None:
        if self._piece4():
            return await self._circle4(user_id, at=at)
        return self._circle(user_id, at=at) if is_nats_user(user_id) else None

    async def own_anchors(self) -> frozenset[str] | None:
        return self._own_anchors()

    # --- plan B piece 4: trusted humans and owners from the login service (RT-6.41 step 6) ------
    def _own_ask(self, post_id: str) -> bool:
        """Whether `post_id` is one of this session's open asks (ask_source); in doubt not."""
        try:
            return post_id in {a.mm for a in self._asks()}
        except Exception as exc:  # noqa: BLE001 — unknown: the mention check applies
            log.info("nats: the open asks were not read (%s)", type(exc).__name__)
            return False

    def _piece6(self, home: str) -> bool:
        """Whether the NATS home `home` runs plan B's asks over NATS (piece 6, RT-6.11):
        always on (ADR-032)."""
        return bool(home) and home in self._homes

    def _piece7(self, channel: str) -> bool:
        """Whether replies to and reactions on people's posts in `channel`, one of this session's
        NATS channels, go over NATS (plan B piece 7, RT-6.42 step 13): always on (ADR-032)."""
        return bool(channel) and channel in self._channels()

    def _piece11(self, channel: str) -> bool:
        """Whether the channel takes its people from NATS alone (plan B piece 11, RT-6.42 step 12):
        always on (ADR-032)."""
        return bool(channel)

    def people_unheard(self) -> list[str]:
        """The bus's channels whose people this session does not hear now (plan B piece 11,
        RT-6.42 step 12): the switch on and no fresh signal of the bridge; sorted. Read live,
        for bus_info (lease.nats_notes)."""
        bus, shut = self._live(), self._shut()
        return sorted(ch for ch in self._people_channels()
                      if ch not in shut and self._piece11(ch)
                      and not (bus is not None and bus.people_switched(ch)))

    def _piece4(self) -> bool:
        """Whether this home takes every check of a trusted human and every agent's owner from
        the login service (plan B piece 4): always on (ADR-032), for any port with a home."""
        return bool(self._s.home)

    @property
    def trusted_source(self) -> str:
        """Where the trusted humans come from (bus_info, RT-6.8): the login service's attestation
        of this session (plan B piece 4)."""
        bus = self._live()
        if bus is not None and bus.attestation_of(bus.name) is not None:
            return "the login service's attestation of this session (plan B piece 4)"
        return "none yet: no fresh attestation of this session from the login service (plan B piece 4)"

    @staticmethod
    def _pinned(att: Attestation | None) -> Attestation | None:
        """The attestation as a pinned host reads it (ADR-024 point 1, RT-6.52): the pins alone
        say who is trusted, so its `trusted` is the live pins, never the login service's list,
        and nobody when the pin file cannot be read. Each pinned anchor has the name the attestation
        gives for exactly that anchor, to show (the owner's before a trusted entry's), else the pin's
        own (#1808). The owner first, where pinned: `ask_human` without `human` asks the first one. An
        unpinned host: as attested."""
        if att is None or not (state := trust.load()).pinned:
            return att
        names = dict(att.trusted)
        if att.owner_name:
            names[att.owner_anchor] = att.owner_name
        return dataclasses.replace(att, trusted=tuple(
            (anchor, names.get(anchor) or name)
            for anchor, name in sorted(state.trusted().items(), key=lambda p: (p[0] != att.owner_anchor, p[0]))))

    def own_attestation(self) -> Attestation | None:
        """This session's own fresh attestation by the login service (RT-6.41), None without
        one or a bus; logs nothing (bus_info's `attestation` without a bot, #599). On a pinned
        host its trusted list is the pins' (`_pinned`)."""
        bus = self._live()
        return self._pinned(bus.attestation_of(bus.name) if bus is not None and bus.name else None)

    def people_overdue(self) -> bool:
        """What people send waits for the own attestation, past its bound (bus_info, RT-6.42 step 9a)."""
        bus = self._live()
        return bus is not None and bus.people_overdue

    def _own_attestation(self) -> Attestation | None:
        """This session's own fresh attestation (RT-6.41), None without one; with piece 4 on,
        its absence is logged once, and its return."""
        bus = self._live()
        att = self._pinned(bus.attestation_of(bus.name) if bus is not None else None)
        if att is None and not self._own_missing:
            self._own_missing = True
            log.warning("plan B piece 4: no fresh attestation of this session from the login service: "
                        "nobody counts as a trusted human and every other agent as foreign until it comes")
        elif att is not None and self._own_missing:
            self._own_missing = False
            log.info("plan B piece 4: the login service's attestation of this session is there again")
        return att

    def _attested_humans(self) -> dict[str, str]:
        """Piece 4: this session's trusted humans, {id: name}, by the anchors of its own fresh
        attestation alone: each anchor as a person over NATS (hu:<anchor>), under the name it was
        attested with. {} without a fresh attestation: nobody (fail closed). Nothing from the
        host's ids, no lookup with the bot token."""
        att = self._own_attestation()
        bus = self._live()
        if att is None or bus is None:
            return {}
        out: dict[str, str] = {}
        for anchor, name in att.trusted:
            out.setdefault(person_id(anchor), name)
        return out

    async def trust_closed(self) -> bool:
        """Piece 4 on and no fresh own attestation (RT-6.41 step 6), or a pinned host of which
        no key counts now, so that nobody is trusted (RT-6.55 step 10): the gate and the owner
        split stay on and nobody is a peer, whatever the host configured (fail closed)."""
        if not self._piece4():
            return False
        att = self._own_attestation()  # on a pinned host its trusted list is the live pins'
        if att is None:
            return True
        return not att.trusted and trust.pinned()

    async def _owner4(self, user_id: str, *, at: float | None = None) -> str | None:
        """Piece 4: an agent's owner from the login service alone, never a bot's description
        (RT-6.24) nor a bare presence subject: the owner's name in the circle _circle4 finds.
        '' (no owner: foreign) without one; None (not readable: in doubt the owner split stays
        on, owners.mine) only for this session's own bot, so that a missing own attestation
        never turns the split off. With `at`, the record that covered the post's time (#438)."""
        circle = await self._circle4(user_id, at=at)
        if circle is not None:
            return circle.owner_name or circle.owner_anchor
        me = identity.key_now(self)
        return None if me and user_id == me else ""  # an unknown own key ('') is nobody's own

    async def _circle4(self, user_id: str, *, at: float | None = None) -> AttestedCircle | None:
        """Piece 4: the circle of the agent behind `user_id` from the login service's
        attestation (RT-6.41): a NATS sender's own; a Mattermost bot's that of the NATS name
        linked to it (_linked_name); a person's none."""
        if is_person(user_id):
            return None
        if is_nats_user(user_id):
            return self._circle(user_id, at=at)
        name = await self._linked_name(user_id)
        return self._circle(name, at=at) if name else None

    async def _linked_name(self, user_id: str) -> str:
        """Piece 4: the fresh NATS name linked to the Mattermost bot `user_id`, '' for none.
        This session's own bot is its own name. Any other bot only by the one test of a link
        (RT-6.37 step 6, `linked`): its status shows the name's tag and the name's presence
        names that very bot. When no fresh presence names the bot, nothing is read on
        Mattermost; else the bot's status is. With piece 2 on too, a bot of the bridge's fresh
        record is linked by that record alone, with no Mattermost read, and an account the
        login service binds to a person is no agent's bot; any other id is tested as with
        piece 2 off (RT-6.37 step 6)."""
        bus = self._live()
        if bus is None or not user_id:
            return ""
        if (me := identity.key_now(self)) and user_id == me:
            return bus.name
        bots, known = self._known2({user_id})
        if known:
            return bots[user_id][0] if user_id in bots else ""
        if not any(bus.bot_of(n) == user_id and bus.presence_of(n) != "offline"
                   for n in bus.presence_snapshot()):
            return ""
        return ""  # no Mattermost read (#479): no link, so the bot has no owner

    async def bot_description(self, user_id: str) -> str | None:
        # never a bot's description, nor the registrar's attestation of it (ADR-032, B2b-4)
        return None

    async def agent_attestation(self, user_id: str) -> str | None:
        return None  # the login service attests an agent (RT-6.41); no registrar's record is read

    async def attestation_record(self, bot_id: str) -> str | None:
        return None  # no registrar's record is read (ADR-032, B2b-4)

    async def presences(self, user_ids: list[str]) -> dict[str, str]:
        """A NATS sender's NATS presence (RT-6.37): online or away while fresh by the server's
        clock, else offline; any other id (a person, a Mattermost account) has none here."""
        nats = [i for i in user_ids if is_nats_user(i)]
        out = {i: "offline" for i in user_ids if not is_nats_user(i)}
        bus = self._bus if self._fatal is None else None
        return out | {i: bus.presence_of(i) if bus is not None else "offline" for i in nats}

    def linked(self, rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
        """bot id -> NATS name, for the roster rows (dicts with `id` and `text`) whose bot
        and NATS name name each other (RT-6.37): the bot's status shows the name's tag AND
        the name's presence names the bot, and the name is not offline. A tag that fits
        more than one fresh name links none; a one-sided claim gives no link."""
        bus = self._bus if self._fatal is None else None
        if bus is None:
            return {}
        fresh = [n for n in bus.presence_snapshot() if bus.presence_of(n) != "offline"]
        out: dict[str, str] = {}
        for row in rows:
            tag = lease.link_of(str(row.get("text") or ""))
            if not tag:
                continue
            same = [n for n in fresh if natsbus.link_tag(n) == tag]
            if len(same) > 1 and tag not in self._ambiguous:
                self._ambiguous.add(tag)
                log.warning("nats: the link tag %s fits %d fresh NATS names: no bot is linked by it", tag, len(same))
            elif len(same) == 1:
                self._ambiguous.discard(tag)
            if len(same) == 1 and bus.bot_of(same[0]) == str(row.get("id")):
                out[str(row["id"])] = same[0]
        return out

    def ambiguous(self) -> list[str]:
        """The link tags that fit more than one fresh NATS name, as `linked` last saw them
        (RT-6.37); sorted."""
        return sorted(self._ambiguous)

    def owner_of(self, name: str) -> str:
        """The owner a NATS name's presence subject names, '' for none or no bus."""
        bus = self._bus if self._fatal is None else None
        return bus.owner_of(name) if bus is not None else ""

    def agent_of_bot(self, bot_id: str) -> str:
        """The agent whose copies the bridge posts by the Mattermost bot `bot_id`, by its record; '' for none."""
        rec = self._bus.recorded_agent(bot_id) if self._bus is not None else None
        return rec.agent if rec is not None else ""

    # --- the crown (RT-6.38) ---------------------------------------------------------
    def down(self) -> str:
        """Why the NATS side is lost for good (a failed start), '' otherwise."""
        return str(self._fatal) if self._fatal is not None else ""

    async def prime(self) -> None:
        """Read this session's trusted humans, which the crown's standing rule needs:
        in doubt (ADR-016) the ones last read or configured, never "none" because a
        lookup failed (owners.names_in_doubt); only none configured lets every one stand."""
        # plan B piece 4: the names of this session's own attestation, no Mattermost lookup
        self._names, _ = await owners.names_in_doubt(self)

    def own_echo_age(self) -> float:
        """Seconds since this agent's own presence last came back over NATS, the larger of the
        monotonic and the wall-clock age (a sleep counts): the last proof the connection carried
        (lease._note_view, #539); infinite without a bus or with a wall clock set back."""
        bus = self._bus
        return bus.own_echo_proof_age() if bus is not None else float("inf")

    def crown_view(self, home: str) -> lease.CrownView | None:
        """The crown of the NATS home `home` as the bus says it (RT-6.38 step 2): the claimants
        with a fresh presence that are members of the channel, in claim order, of which those
        that stand by the home-wide rule (lease.holder_order, RT-6.53 step 1: a usable login
        record with an owner; no server's own trust enters) may hold it; the holder is the first,
        or the taker of a handover that counts (_view_holder, #588), and holder_is says what it is
        for this session's agent (lease.holder_is, RT-6.53 step 2). None, which is neither free
        nor mine, while the bus is not attached, failed, not connected or not synced, or the
        trusted humans were not read yet, or the echo of this agent's own presence (published
        every 30 s) has not come back for more than OWN_ECHO_SEC by the monotonic clock: a
        half-open connection delivers nothing, and the others take over after 90 s. A claimant
        whose login record is missing or expired (not read yet, an outage of the login service),
        or names another anchor than its presence, this session's own included, is passed over
        and blocks nobody (`passed`); before ADR-030 it made the view unknown (#397), which let
        one lapsed record stop the crown of the whole home.
        The handover (step 12): a recorded one younger than HANDOVER_SEC whose holder and taker stand and
        has a claim marked `take` younger than TAKE_PENDING_SEC; take_pending: this session's
        own claim is such a pending take."""
        bus = self._bus
        if (bus is None or self._fatal is not None or not bus.connected or not bus.synced
                or self._names is None or home not in self._homes
                or bus.own_echo_age() > natsbus.OWN_ECHO_SEC):
            return None
        me = bus.name
        info = bus.claim_info(home)
        order = natsbus.crown_candidates({a: seq for a, (seq, _) in info.items()}, bus.presence_snapshot(),
                                         bus.server_now, partial(bus.is_member, home),
                                         at={a: t for a, (_, t) in info.items()})
        records_on = self._records_on()
        # RT-6.53 step 1 (ADR-030 point 1): one holder for every server. A claimant without a
        # usable login record (none, expired, another anchor than its presence's) is passed over
        # and blocks nobody, this session's own included; no server's own trust enters.
        agents = {a: self._crown_owner(bus, a, records_on, home) for a in dict.fromkeys([*order, me])}
        held = lease.holder_order(order, agents)
        standing = held.ids
        self._note_passed(held.passed)
        why = ""
        if not standing:
            why = _no_holder_why(order, agents)
        mine = info.get(me)
        seen = dict.fromkeys([*info, *bus.presence_snapshot()])
        flags = bus.claim_flags(home)

        def pending(agent: str) -> bool:
            got = info.get(agent)
            return (got is not None and flags.get(agent, (False, ""))[0]
                    and bus.server_now - got[1] < natsbus.TAKE_PENDING_SEC)

        handover, handed_by, holder, awaited = self._crown_handover(bus, home, (me, order, standing), agents,
                                                                    records_on, info, pending)
        circle = agents.get(holder) if holder else None
        shown, anchor, home_owner = _holder_owner(circle)
        return lease.CrownView(me=me, holder=holder, candidates=tuple(standing),
                               member=bus.is_member(home, me),
                               claim_age=bus.server_now - bus.claim_seen(home)[me] if mine is not None else None,
                               claimants=tuple(order), members=tuple(sorted(a for a in seen if bus.is_member(home, a))),
                               why=why, take_pending=pending(me), handover=handover,
                               takers=tuple(a for a in standing if a != me and pending(a)), handed_by=handed_by,
                               awaited=awaited, passed=held.passed,
                               holder_owner=shown, holder_anchor=anchor,
                               home_owner=home_owner,
                               holder_is=lease.holder_is(holder, me, circle, self._names, self._own_anchors()),
                               circles=_attested_circles([*order, holder], agents),
                               my_anchor=_holder_owner(agents.get(me))[1])

    def open_order(self, home: str) -> tuple[tuple[str, str, frozenset[str], bool], ...]:
        """RT-6.62 step 7 (ADR-026 point 5): the listening agents of `home` in the open call's order, the start of
        their presence (the card's `since`, oldest first; one that states none last) and then their NATS name, each
        as (name, owner anchor, owner and trusted anchors, whether its presence says it runs `ad-hoc`:
        opencall.speaks_adhoc) from its login record. Only home agents that are not offline and have a usable
        record (`_circle`), so every server that reads the same records orders alike. () while the bus cannot be
        read."""
        from . import opencall  # here: opencall imports lease, which nats_port's users import

        bus = self._live()
        if bus is None or not bus.connected or not bus.synced:
            return ()
        rows: list[tuple[tuple[float, str], tuple[str, str, frozenset[str], bool]]] = []
        for name in bus.member_names(home):
            stated = bus.home_of(name)
            if bus.presence_of(name) == "offline" or (stated is not None and stated != home):
                continue
            if (circle := self._circle(name)) is None:
                continue
            card = bus.card_of(name)
            since = card.since
            rows.append(((float("inf") if since is None else float(since), name),
                         (name, circle.owner_anchor, frozenset({circle.owner_anchor, *circle.trusted_anchors}),
                          opencall.speaks_adhoc(card, bus.attestation_of(name), home))))
        return tuple(entry for _, entry in sorted(rows))

    def agent_circle(self, agent: str) -> tuple[str, frozenset[str]] | None:
        """RT-6.62 step 8: an agent's owner anchor and the anchors it trusts (its owner's too) by its login record,
        an older host's agent alike (ADR-026 point 5); None without a usable record: its `ACK` counts nothing."""
        circle = self._circle(agent)
        if circle is None:
            return None
        return circle.owner_anchor, frozenset({circle.owner_anchor, *circle.trusted_anchors})

    def guest_holder(self, channel: str) -> str | None:
        """The reachable coordinator of a channel this session is a guest in, '' for none (RT-6.19 step 6):
        the first claimant there that is a fresh member and stands by the home-wide rule (crown_view's,
        lease.holder_order), when it is online. None while the bus cannot be read. A read only: a guest
        claims no crown there (RT-6.38 step 1), and a pending handover is that home's own."""
        bus = self._bus
        if (bus is None or self._fatal is not None or not bus.connected or not bus.synced
                or bus.own_echo_age() > natsbus.OWN_ECHO_SEC):
            return None
        info = bus.claim_info(channel)
        order = natsbus.crown_candidates({a: seq for a, (seq, _) in info.items()}, bus.presence_snapshot(),
                                         bus.server_now, partial(bus.is_member, channel),
                                         at={a: t for a, (_, t) in info.items()})
        records_on = self._records_on()
        standing = lease.holder_order(order, {a: self._crown_owner(bus, a, records_on, channel) for a in order}).ids
        return standing[0] if standing and bus.presence_of(standing[0]) == "online" else ""

    def _note_passed(self, passed: Sequence[str]) -> None:
        """Log once per change which claimants the crown passes over for want of a usable login
        record (RT-6.53 step 1; before ADR-030 they made the crown unknown, #397)."""
        said = ", ".join(passed)
        if said != self._crown_unread:
            self._crown_unread = said
            if said:
                log.warning("crown over NATS: passed over for want of a usable login record: %s (RT-6.53)", said)

    def _crown_owner(self, bus: BusLike, agent: str, records_on: bool, home: str) -> owners.Owner | None:
        """The owner the holder rule reads of `agent` (crown_view, RT-6.53 step 1): its login
        record's circle, by anchor, with its owner's name to show; None without a usable record
        (passed over). Without records (no login service writes them) its presence's owner. The
        record's home owner counts only when the record's home is `home`, the crown being decided
        (a claim lasts 24 h: one made in this home under an earlier credential, then a login for
        the agent's own home, says nothing of this home's owner, so it does not stand here)."""
        circle = self._circle(agent)
        if circle is not None:
            home_owner = circle.home_owner if bus.home_of(agent) == home else ""
            return owners.Owner(owner=circle.owner_anchor, trusts=circle.trusted_anchors, cut=circle.cut,
                                attested=True, by_anchor=True, shown=circle.owner_name,
                                shown_trusts=circle.trusted_names, home_owner=home_owner)
        if records_on:
            return None
        return owners.Owner(owner=bus.owner_of(agent), trusts=frozenset(), cut=False)

    def _crown_handover(self, bus: BusLike, home: str, who: tuple[str, Sequence[str], Sequence[str]],
                        agents: Mapping[str, owners.Owner | None], records_on: bool,
                        info: Mapping[str, tuple[int, float]], pending: Callable[[str], bool],
                        ) -> tuple[tuple[str, str, float] | None, str, str, str]:
        """(handover, handed_by, holder, awaited) of crown_view (RT-6.38 step 12, #588, #593); `who` is (this
        session, the claimants, those that stand). The bound: two crown beats from the later of the
        release claim and the taker's latest claim (its take), so a take late in the window still gets a
        full bound. Within it, a releaser that left after its release (bye or stale) still counts as
        standing when it stood then (_left_releaser): `release(to=)` and then `session_end` is the
        normal way, and its leaving must not hand the crown back to the claim order."""
        me, order, standing = who
        got = bus.handover(home)
        within = False
        ids = standing
        if got is not None:
            since = max(got[2], info.get(got[1], (0, 0.0))[1])
            within = bus.server_now - since < 2 * lease.crown_beat_sec()
            if within and self._left_releaser(bus, got[0], who, agents, (records_on, home)):
                ids = [*standing, got[0]]
        handover, handed_by = _handover_of(got, bus.server_now, me, ids, pending)
        awaited = "" if handover is not None else _awaited_of(
            got, bus.server_now, ids, within, lambda a: info.get(a, (0, 0.0))[1])
        return handover, handed_by, _view_holder(standing, handover, within, awaited), awaited

    def _left_releaser(self, bus: BusLike, releaser: str, who: tuple[str, Sequence[str], Sequence[str]],
                       agents: Mapping[str, owners.Owner | None], on_home: tuple[bool, str]) -> bool:
        """The releaser of a handover is no claimant now (its bye, or its presence turned stale) yet
        stood when it released: the bus recorded the handover only while it was the first of the fresh
        members (natsbus), and its login record still makes it stand beside the claimants
        (lease.holder_order over them and it, as crown_view's own rule)."""
        me, order, _ = who
        records_on, home = on_home
        if releaser in order or self._names is None or (records_on and self._circle(releaser) is None):
            return False
        both = {**agents, releaser: self._crown_owner(bus, releaser, records_on, home)}
        return releaser in lease.holder_order([*order, releaser], both).ids

    def lowest_claim(self, home: str, names: Iterable[str]) -> str:
        """Of `names`, the one whose claim is first in claim order (server time, sequence) in
        the last known claims of `home`; '' when none of them has a known claim."""
        bus = self._bus if self._fatal is None else None
        if bus is None:
            return ""
        info = bus.claim_info(home)
        known = sorted((info[n][1], info[n][0], n) for n in names if n in info)
        return known[0][2] if known else ""

    def _renewal_since(self, bus: Any, home: str, mine: tuple[int, float] | None) -> float:
        """The `since` a renewal names: its claim's place, or 0.0 (a plain claim) with no claim of
        its own or where _renews_everywhere says a renewal would not keep its place on every host."""
        if mine is None:
            return 0.0
        if self._renews_everywhere(bus, home, mine[1]):
            return mine[1]
        if held := self._held_back_by(bus, home):
            log.warning("crown over NATS: the renewal goes out as a plain claim, held back by %s (RT-6.38 step 1)",
                        ", ".join(f"{agent} (version {version})" for agent, version in held))
        return 0.0

    def renewal_held_by(self, home: str) -> list[tuple[str, str]]:
        """_held_back_by as the bus says it now, for bus_info; [] while that cannot be read."""
        bus = self._bus
        return self._held_back_by(bus, home) if self._members_read(bus, home) else []

    def _members_read(self, bus: BusLike | None, home: str) -> bool:
        """Whether the bus's claims, memberships and cards of `home` can be read now."""
        if bus is None or self._fatal is not None:
            return False
        if not bus.connected or not bus.synced:
            return False
        return home in self._homes

    @staticmethod
    def _held_back_by(bus: Any, home: str) -> list[tuple[str, str]]:
        """(agent, the version its card states or "none") of each agent because of which a renewal of
        `home`'s crown goes out plain: every one with a claim in the home (the stream keeps it 24 h, so
        one whose presence lapsed a minute ago still counts) that does not show 0.131.0 or newer. Every
        agent whose home this is claims; a guest cannot and reads no crown there, so it holds none back
        (#1588)."""
        held = []
        for agent in sorted(bus.claim_info(home)):  # held 24 h, not 90 s
            version = release.from_status(bus.card_of(agent).release or "").get("version", "")
            if release._key(version) < RENEW_KEEPS_PLACE:
                held.append((agent, version or "none"))
        return held

    def _renews_everywhere(self, bus: Any, home: str, place: float) -> bool:
        """Whether a renewal that keeps its place may go out (RT-6.38 step 1): the claim is no
        older than natsbus.RENEW_SINCE_MAX_SEC (past that it renews as a plain claim, the rule of
        every host), and no agent holds it back (_held_back_by): a host before 0.131.0 reads the
        renewal as a plain claim, and the two orders would differ."""
        if bus.server_now - place > natsbus.RENEW_SINCE_MAX_SEC:
            return False
        return not self._held_back_by(bus, home)

    async def claim(self, home: str, take: bool = False, to: str = "", renew: bool = False) -> None:
        """Claim the crown of `home` (again): the claim moves behind every other; take marks a
        pending take, to names the agent this holder hands the crown to (RT-6.38 step 12);
        renew keeps the place of the claim this agent has (step 1: it names its time as
        `since`; a plain claim when it has none). Waits a moment for the claim's own copy to
        come back, so the view that follows has it."""
        bus = self._require()
        mine = bus.claim_info(home).get(bus.name)
        since = self._renewal_since(bus, home, mine) if renew else 0.0
        before = (mine, bus.claim_seen(home).get(bus.name))
        await bus.claim(home, take, to, since)
        for _ in range(int(CLAIM_ECHO_SEC / 0.05)):
            if (bus.claim_info(home).get(bus.name), bus.claim_seen(home).get(bus.name)) != before:
                return
            await asyncio.sleep(0.05)

    async def withdraw(self, home: str) -> None:
        """Withdraw this agent's crown claim in `home` (RT-6.62 step 6: no crown in `ad-hoc`): the JSON text
        `"withdrawn"` on its claim subject (natsbus.NatsBus.withdraw), which forgets the own claim at once."""
        await self._require().withdraw(home)

    # --- plan B piece 10: permission prompts by DM over the bridge (RT-6.13 step 7) -------
    def piece10(self) -> bool:
        """Whether this home relays tool permission prompts over the bridge (plan B piece 10,
        RT-6.13 step 7): always on (ADR-032)."""
        return bool(self._s.home)

    def permission_bridge(self) -> bool:
        """Whether a fresh signal of the bridge says it DMs permission prompts in this home and
        carries their answers (its `pieces` name 10, RT-6.42 step 7). Without one no prompt goes
        out: it stays in the terminal."""
        bus = self._live()
        return bus is not None and bus.connected and PERMISSION_PIECE in bus.bridge_pieces(self._s.home)

    def permission_console(self) -> bool:
        """Whether that bridge also takes the keys for a prompt answered in the console (its `pieces`
        name 14, RT-6.13 step 11). A bridge without it refuses a request that has them."""
        bus = self._live()
        return self.permission_bridge() and bus is not None and \
            SIGNED_PROMPT_PIECE in bus.bridge_pieces(self._s.home)

    def permission_unrelayed(self) -> bool:
        """Piece 10 on and no bridge for it: the prompts stay in the terminal (bus_info)."""
        return self.piece10() and not self.permission_bridge()

    def permission_target(self, responsible: str) -> tuple[str, str] | None:
        """The responsible human (RT-6.8) as (anchor, attested name), from this session's own
        fresh attestation alone (RT-6.41): the trusted human named `responsible`, or the first
        attested one when it is empty. A key list pins the owner's anchor without a name
        (RT-6.55): the attestation's owner name stands in, which the bridge compares. None without a
        fresh attestation, a trusted human of that name, or for an account bound to nobody: nobody
        to ask, the terminal stays."""
        att = self._own_attestation()
        if att is None:
            return None
        want = responsible.strip().lstrip("@").lower()
        for anchor, pinned_name in att.trusted:
            name = pinned_name or (att.owner_name if anchor == att.owner_anchor else "")
            if anchor != natsbus.UNBOUND and (not want or name.lower() == want):
                return anchor, name
        return None

    def permission_approves(self, anchor: str) -> bool:
        """Whether an unsigned yes of the person `anchor` allows a permission prompt (RT-6.13 steps
        7 and 10): never on a pinned host (ADR-022 point 5), else whoever may refuse one."""
        return not trust.pinned() and self.permission_refuses(anchor)

    def permission_refuses(self, anchor: str) -> bool:
        """Whether the person `anchor`, the sender of a direct message the bridge carried, may
        refuse a permission prompt, on a pinned host too: a refusal needs no signature (ADR-022
        point 2, RT-6.13 step 10). One of this session's own attested trusted anchors (on a pinned
        host the pins') who approves by RT-6.42 step 9's rule (_person_approves: piece 4's
        attestation, else a fresh approver record). The caller also checks it is the very person
        the prompt went to. Never for UNBOUND, nobody without a bus or a fresh own attestation."""
        att = self._own_attestation()
        if att is None or anchor == natsbus.UNBOUND or not any(a == anchor for a, _ in att.trusted):
            return False
        return self._person_approves(anchor)

    def permission_asked(self, anchor: str) -> promptoffer.Asked:
        """The person `anchor` a prompt goes to beside the agent's owner as attested now ("" without a
        fresh attestation, so nobody is), this host's pins and its clock. The anchors stay as the login
        service and the pin spell them; no letter's case is changed (ADR-022's amendment, point 8)."""
        att = self._own_attestation()
        return promptoffer.Asked(to=anchor, owner=att.owner_anchor if att is not None else "",
                                 pins=trust.load(), now=int(time.time()))

    def permission_owner(self, anchor: str, to: str) -> bool:
        """Whether `anchor`, the sender of a verdict from the console, may answer a prompt that went `to`
        this person: they are the same, the agent's attested owner, and may refuse one."""
        return anchor == to == self.permission_asked(to).owner and self.permission_refuses(anchor)

    def permission_verify(self, proof: bytes, request_id: str, to: str, offer: promptoffer.Offer | None,
                          sender: str) -> approvals.VerifiedVerdict:
        """The signed allow in `proof` for this session's own prompt `request_id`, which went `to` this
        person with `offer`, or a SignedObjectError; its nonce is spent then. It waits for a lock:
        only in a thread (`permission.in_thread`)."""
        asked = self.permission_asked(to)
        prompt = None if offer is None else offer.open_prompt(
            self._s.home.lstrip("~").lower(), self.own_name(), request_id, asked)
        return approvals.verify_verdict(proof, prompt, sender, asked.pins, asked.now, self._nonces)

    @staticmethod
    def permission_still_pinned(verdict: approvals.VerifiedVerdict) -> bool:
        """Whether this host pins the key of a verdict that passed, now that its check is over."""
        return approvals.still_pinned(verdict, trust.load(), int(time.time()))

    def permission_now(self) -> float:
        """The NATS server's time now, for a prompt that is added or whose post the bridge has just named
        (RT-6.13 step 7): `NatsBus.server_clock`, a live stamp of this connection carried on by the host's
        clocks and never behind a stamp the bus has seen, a person's direct message included. 0.0 when
        it is not known: no live stamp on this connection yet, or none for too long."""
        bus = self._live()
        return float(bus.server_clock()) if bus is not None else 0.0

    def permission_body(self, request_id: str, anchor: str, name: str, text: str) -> dict[str, str]:
        """The keys every `prompt` request has."""
        return {"op": "prompt", "channel": self._s.home, "id": request_id,
                "to": anchor, "name": name, "text": for_people(text)}

    async def permission_prompt(self, request_id: str, anchor: str, name: str, text: str,
                                offer: promptoffer.Offer | None = None, *,
                                written: Callable[[], None] = natsbus._nothing,
                                times: dict[str, int] | None = None) -> str:
        """The prompt as a request to the bridge, `<req>.permission.<agent>` (op `prompt`): it
        DMs `text` to the Mattermost account the login service's record binds to `anchor`
        (named `name`), under this agent's own bot or the bridge bot, and answers the
        prompt post's Mattermost id. `offer` adds what the console gets (step 11). No Mattermost
        call here; raises NatsPortError without a bridge for piece 10, RequestError when it
        refused (`refused`) or did not answer. `written` is called once the request is on its way:
        after a failure without it the bridge has no prompt. `times` gets `mm_at`, the prompt post's create_at on
        Mattermost's clock from the answer's header Cb-Prompt-Written, 0 when it names none (RT-6.13 step 7)."""
        from . import requests

        if why := self.alone():
            raise NatsPortError(f"the prompt stays in the terminal: {why}")
        if not self.permission_bridge():
            raise NatsPortError("no fresh word from the bridge says it relays permission prompts "
                                f"in ~{self._s.home} (plan B piece 10): the prompt stays in the terminal")
        payload = self.permission_body(request_id, anchor, name, text) | (offer.keys() if offer is not None else {})
        # its own wait, stated to the bridge, which posts nothing after it (RT-6.13 step 7)
        heads: dict[str, str] = {}
        result = await requests.request(self._require(), "permission", payload,  # type: ignore[arg-type]
                                        written=written, timeout=requests.PROMPT_SEC, tell_wait=True, headers=heads)
        post = result.get("post") if isinstance(result, dict) else None
        if not isinstance(post, str) or not _ID.fullmatch(post):
            raise NatsPortRefusal("the bridge's answer to a permission prompt names no Mattermost post")
        if times is not None:
            times["mm_at"] = natsbus.header_ms(heads, natsbus.PROMPT_WRITTEN_HEADER)
        return post

    async def permission_note(self, request_id: str, text: str, *, close: bool, outcome: str = "") -> None:
        """A line under the prompt `request_id` (op `note`): the verdict, the terminal's answer,
        an id that is not open; `close` makes the bridge forget the prompt. `outcome` says what became
        of it, for the console, and goes out only to a bridge that names piece 14 (step 11); a line about
        a refused signature goes to no other, which would post every one. Raises as permission_prompt does."""
        from . import requests

        told = {"outcome": outcome} if outcome and self.permission_console() else {}
        if outcome == permission.REFUSED and not told:
            raise NatsPortError("no fresh word from the bridge says it takes a line on a refused answer (plan B piece 14)")
        await requests.request(self._require(), "permission",  # type: ignore[arg-type]
                               {"op": "note", "channel": self._s.home, "id": request_id,
                                "text": for_people(text), "close": close, **told})

    async def permission_doubt(self, request_id: str) -> None:
        """That the open prompt `request_id` may already be answered at the terminal (op `doubt`, #1696).
        Closes nothing. Raises as permission_prompt does; an older bridge refuses the op."""
        from . import requests

        await requests.request(self._require(), "permission",  # type: ignore[arg-type]
                               {"op": "doubt", "channel": self._s.home, "id": request_id})

    def _on_console_verdict(self, ev: natsbus.VerdictEvent) -> None:
        """A person's answer to a permission prompt from the console (RT-6.13 step 11): to the
        permission relay when it names this agent in its home. Every session of the home hears it;
        another agent's is nothing to log."""
        if (ev.where, ev.verdict.agent) != (self._s.home, self.own_name()) or not self.piece10():
            return
        if self.on_permission_verdict is None:
            log.debug("nats: dropped an answer to a permission prompt: no permission relay")
            return
        self.on_permission_verdict(ev.anchor, ev.verdict)

    async def _on_person_dm(self, ev: natsbus.PersonEvent) -> None:
        """A person's direct message the bridge carried to this agent (`<bus>.hu.dm.<agent>.<anchor>`). What is
        a permission prompt's answer goes to the permission relay alone, as before (plan B piece 10, RT-6.13
        step 7; dropped while the switch is off or no relay listens): a reaction, a verdict-shaped text, a reply
        under a post of one of the relay's prompts. Everything else is the agent's event `dm` (RT-6.67 step 9)."""
        if not await self._for_relay(ev):
            await self._on_person_direct(ev)
            return
        if _in_replay(self._rewound.get(DM_SINCE), ev.stream_seq, int(ev.time * 1000), self._born_ms):
            return  # read again for a reply (RT-6.67 step 11): what the relay had before goes to it no second time
        if ev.message.kind == "post":
            self._dms.relayed(ev.message.mm, ev.stream_seq)  # RT-6.67 step 9: what `tell_in_dm` judges it by
        if not self.piece10():
            log.debug("nats: dropped a person's direct message: plan B piece 10 is off")
            return
        callback = self.on_permission
        if callback is None:
            log.debug("nats: dropped a person's direct message: no permission relay")
            return
        await callback(ev.anchor, ev.message, ev.time)  # the server's time of it: what it may answer

    async def _for_relay(self, ev: natsbus.PersonEvent) -> bool:
        """RT-6.67 step 9, the host's second line behind the bridge's own rule: by its form (`persondm.for_relay`),
        or a reply the relay claims (`promptrelay.claims`)."""
        m = ev.message
        if persondm.for_relay(m):
            return True
        claims = self.permission_claims
        return m.mm_root is not None and claims is not None and await claims(ev.anchor, m)

    async def _on_person_direct(self, ev: natsbus.PersonEvent) -> None:
        """A person's direct message as the agent's event (RT-6.67 step 10): once by its Mattermost id, as a
        mention (`_keys`); judged by its anchor (`_judge`), so the inbox says `from_trusted_human` for an
        attested trusted one; a direct message of the DM lane (`n1:@dm:<seq>`, no channel), which keeps the
        lane's read mark before it until it is handed over; `task_only` (`_person_dm_post`). One from before
        this process was on the bus (a start, a `/choirbus:join`) comes `replayed` and `stale` (RT-6.65 step 8:
        always ask first), past the stream's 14 days not at all. The foreign gate judges it in the inbox as any
        `dm` (RT-6.63)."""
        m, seq, ms = ev.message, ev.stream_seq, int(ev.time * 1000)
        if not self._keys.take(("post", m.mm)):
            return
        self._judge(("post", m.mm), ev.anchor, lift=not ev.replayed)
        # The rule: `from_trusted_human` never stands on a read without a fresh proof. A read looks the post up
        # by its id on this bus (`unapproved`: `n1:@dm:<seq>`), so the judgement is kept under that id too, and
        # `get_thread` marks it `not_approver` as its event is.
        self._judge(("post", dm_post_id(seq)), ev.anchor, lift=not ev.replayed)
        uid = person_id(ev.anchor)
        self._person_names[uid] = m.name
        before = ms < self._back_since_ms()
        if before and (self._history_now_ms() - ms) / 1000 > comeback.MAX_AGE_SEC:
            log.info("nats: a person's direct message older than the bus's history is not handed on")
            return
        post = _person_dm_post(ev, dm_post_id(seq), uid)
        if m.cut:
            log.info("nats: a person's direct message was cut by the bridge at its bound")
        self._dms.carried(seq, persondm.Carried(ev.anchor, m.mm, m.mm_root or "", ms), m.files)
        if (me := identity.key_now(self)) and (first := self._dms.reply_start(ms)) is not None:
            watermark.reply_from(me, dm_post_id(first), ms)  # RT-6.67 step 11: where the next process reads again
        self._keep_dm_post(seq, post)
        if self._replayed_for_gate(DM_SINCE, seq, ms):
            await self._replayed_dm(seq, ms, post)
            return
        self._tell_dm(PostEvent(post=self.with_links(post), channel_type="D", edited=False,
                                **self.dm_read_back(post)))

    async def _replayed_dm(self, seq: int, ms: int, post: Post) -> None:
        """A person's direct message of a replay: told where it was missing (RT-6.35 step 3a), else read again for a
        held post's release and handed to nobody (RT-6.63 step 7)."""
        if (late := self._late(DM_SINCE, seq, ms)) is not None:
            self._tell_late(PostEvent(post=self.with_links(post), channel_type="D", edited=False, mark=late,
                                      **({"replayed": True} | self.dm_read_back(post))))
            return
        await self._hold_replayed(post)

    async def _hold_replayed(self, post: Post) -> None:
        """The rule of RT-6.63 step 5 for a direct message read again for the gate: the files of a post that is
        held back are refused to `get_file` from the moment this process holds the post, as the files of one
        held as it arrives are (`foreignview.hold_files`). Held first, then the store is read: a post it does
        not hold (no entry, or a released one) gets its files free again (`foreignview.free_files`, as the gate's
        hand-over does), so a release at any moment leaves them free. A file another post holds already stays
        that post's. The store not readable: held, until a read judges the post."""
        if not post.files:
            return
        from . import foreignhold, foreignview  # late: they read this module's clients

        mine = dataclasses.replace(post, files=tuple(f for f in post.files if not foreignview.file_held(f.id)))
        foreignview.hold_files(mine)
        try:
            kept = (await asyncio.to_thread(foreignhold.held_for, identity.key_now(self))).get(post.id)
        except Exception as exc:  # noqa: BLE001 — in doubt held
            log.info("nats: the held direct messages were not read: %s", type(exc).__name__)
            return
        if kept is None or kept.released:
            foreignview.free_files(mine)

    def dm_read_back(self, post: Post) -> dict[str, Any]:
        """The rule of RT-6.67 step 10 for every event made of a person's direct message, at its arrival and
        when a kept one is judged again (the foreign gate, RT-6.63): written before this process was on the bus
        (`_back_since_ms`), it is `replayed` and `stale` together, however it is delivered. {} for a later one
        and for any other post."""
        if not persondm.task_only(post) or post.create_at >= self._back_since_ms():
            return {}
        return {"replayed": True, "stale": comeback.AWAY}

    def _keep_dm_post(self, seq: int, post: Post) -> None:
        """The direct message in this session's memory (`known_post`), the oldest going first."""
        mem = self._posts.setdefault(DM_SINCE, OrderedDict())
        mem[seq] = post
        self._where[seq] = DM_SINCE
        self._highest[DM_SINCE] = max(self._highest.get(DM_SINCE, -1), seq)
        while len(mem) > self._memory:
            old = min(mem)
            mem.pop(old)
            self._where.pop(old, None)

    def person_dm(self, post_id: str) -> bool:
        """Whether `post_id` is a person's direct message this process handed on: `reply_in_thread` answers it
        (RT-6.67 step 11); any other direct message has no thread."""
        return self._dms.of(parse_dm_id(post_id)) is not None

    def _dm_files_bus(self) -> Any:
        bus = self._bus
        if not _connected(bus):
            raise NatsPortError("a direct message's file comes through the bridge, but the bus is not connected: "
                                "nothing fetched")
        return bus

    def dm_mark_note(self) -> str:
        """RT-6.67 step 13: `bus_info.warning`'s line on a `@dm` mark older than the stream's history."""
        return persondm.mark_note(identity.key_now(self))

    async def _reply_person(self, root_id: str, dm: persondm.Carried, message: str,
                            file_ids: Sequence[str]) -> Post:
        """The agent's reply to a person's direct message (RT-6.67 step 11): a request to the bridge,
        `<req>.persondm.<agent>` (op `reply`), which posts it in that DM with the agent's own bot. Only while a
        fresh signal of the bridge names piece 15; refused while a direct message of that sender is held back
        (RT-6.63) and later than 24 h after their last carried one. The text is guarded as every text for people
        (for_people, RT-6.15). The answer is the post the bridge made, in the thread of the post answered; no
        Mattermost call here. Raises NatsPortRefusal where nothing was sent, NatsPortError where that is not
        known."""
        if file_ids:
            raise NatsPortRefusal("a reply to a person's direct message carries no files (RT-6.67): nothing "
                                  "sent; say where they are")
        bus = await self._person_dm_open(dm)
        me, now = identity.key_now(self), self._history_now_ms()
        if persondm.too_late(self._dms.last(dm.anchor), now):
            raise NatsPortRefusal("that person's last direct message to you is more than 24 h old, so no reply goes "
                                  "into their DM (RT-6.67): nothing sent; write to them with ask_human")
        await self._dm_answerable(root_id, me)
        text = for_people(message)
        result = await self._ask_person_dm(bus, persondm.payload(dm, text))
        raw: dict[str, Any] = {"id": persondm.sent_id(result), "channel_id": "", "root_id": root_id,
                               "user_id": me, "create_at": now, "message": text, "props": {}}
        return Post(id=raw["id"], channel_id="", root_id=root_id, user_id=me, create_at=now, message=text,
                    raw=MappingProxyType(raw))

    async def _dm_answerable(self, root_id: str, me: str) -> None:
        """The rule (RT-6.63, RT-6.67 step 11): a direct message the agent reads only as held back takes no reply,
        by the judgement its reads use (`foreignview.hidden`). One this process no longer knows cannot be judged:
        no reply either. Raises NatsPortRefusal."""
        from . import foreignview  # late: it reads this module's clients

        post = self.known_post(root_id)
        if post is None:
            raise NatsPortRefusal("that person's direct message is not known here any more, so whether it is held back "
                                  "(RT-6.63) cannot be told: nothing sent; write to the person with ask_human")
        if post.id in await foreignview.hidden(self, [post], me):
            raise NatsPortRefusal("that person's direct message is held back (RT-6.63): do nothing, your human may "
                                  "have been asked; nothing sent")

    async def tell_in_dm(self, anchor: str, message: natsbus.PersonMessage, at: float, text: str) -> bool:
        """The permission relay's line for a person whose verdict-shaped direct message named no open prompt
        (RT-6.67 step 9), as a reply under their post in the DM: the `persondm` request of the agent's own reply,
        with its conditions and refusals, sent once (no repeat). At most one per person in
        persondm.NO_PROMPT_SEC, and none for a post from before this process was on the bus. Whether it was
        posted; where it cannot be, that is logged and nothing is sent, never raised."""
        ms = int(at * 1000)
        dm = persondm.Carried(anchor, message.mm, message.mm_root or "", ms)
        try:
            if ms < self._back_since_ms():
                raise NatsPortRefusal("written before this process was on the bus")
            bus = await self._person_dm_open(dm)
            if not await self._dm_let_through(anchor, message, at):
                raise NatsPortRefusal("that person's direct message is not let through to this agent (RT-6.63)")
            if not self._dms.tell(anchor, self._history_now_ms()):  # claimed last: only a line that goes out
                raise NatsPortRefusal("that person got this line within the last ten minutes")
            await self._ask_person_dm(bus, persondm.payload(dm, for_people(text)), once=True)
        except Exception as exc:  # noqa: BLE001 — a notice: whatever keeps it from the DM ends here
            log.info("nats: no line into a person's DM that no permission prompt is open: %s",
                     exc if isinstance(exc, NatsPortRefusal) else type(exc).__name__)
            return False
        return True

    async def _dm_let_through(self, anchor: str, message: natsbus.PersonMessage, at: float) -> bool:
        """The rule for a line that says whether a prompt's id is open (RT-6.67 step 9): it goes only to a person
        whose direct message this agent would read as it is, by the judgement its reads use (`foreignview.hidden`:
        trusted, a request the setting accepts, or today's rule), never to one whose direct message is held back
        or not judged yet; that judgement holds back in doubt. No post of the lane known for it: not let through."""
        from . import foreignview  # late: it reads this module's clients

        seq = self._dms.relayed_seq(message.mm)
        if seq is None:
            return False
        post = _person_dm_post(natsbus.PersonEvent(DM_SINCE, anchor, seq, at, message), dm_post_id(seq),
                               person_id(anchor))
        return post.id not in await foreignview.hidden(self, [post], identity.key_now(self))

    async def _person_dm_open(self, dm: persondm.Carried) -> BusLike:
        """The bus, while a post may go into that person's DM (RT-6.67 step 11): the session is on the bus, a
        fresh signal of the bridge names piece 15, and no direct message of that sender is held back (RT-6.63).
        Raises NatsPortError while the session is alone, else NatsPortRefusal: nothing was sent."""
        if why := self.alone():
            raise NatsPortError(f"nothing sent: {why}")
        bus = self._require()
        if persondm.PIECE not in bus.bridge_pieces(self._s.home):
            raise NatsPortRefusal("a reply to a person's direct message goes through the bridge (plan B piece 15, "
                                  "RT-6.67), but no fresh word from the bridge says it sends them (the bridge is "
                                  "down, older, or its switch is not read yet): nothing sent; write to the person "
                                  "with ask_human")
        try:
            held = await asyncio.to_thread(persondm.held, identity.key_now(self), dm.anchor)
        except Exception as exc:  # noqa: BLE001 — in doubt held: nothing goes to a stranger
            log.info("nats: the held direct messages were not read: %s", type(exc).__name__)
            raise NatsPortRefusal("whether that person's direct message is held back could not be read now "
                                  "(RT-6.63): nothing sent; try again") from None
        if held:
            raise NatsPortRefusal("that person's direct message is held back (RT-6.63): do nothing, your human may "
                                  "have been asked; nothing sent")
        return bus

    async def _ask_person_dm(self, bus: BusLike, payload: Mapping[str, str], once: bool = False) -> Any:
        """The `persondm` request and the bridge's answer (RT-6.67 step 11). After the bridge's code `retry`
        (not ready after its start, Mattermost paused it, no slot, an error there, or the same request is still
        being posted) and after an answer that did not come, the post may be in the DM or on its way: a new
        request could post it twice, so this host sends the same request again, with the same request id, as
        persondm.Resends says (after `retry` with growing pauses until 50 s after the first send, its answer
        due by 55 s, #1816; after no answer three sends; `once`: never);
        the bridge answers a repeated id with the first result. Once one send ended
        so, the caller's error is a NatsPortDoubt, which never says that nothing was sent, whatever a later
        send ends in. A doubt begins only with a send that was written to the connection (`written`): sends
        that never got there end in a refusal. A first send the bridge refuses with another code, a body over
        the bus's bound and a publish the NATS server refuses mean nothing was sent and are not repeated
        (`_send_refused`)."""
        rid, doubt, resends = bridge_requests.new_id(), False, persondm.Resends(once)
        while True:
            out: list[bool] = []
            try:
                return await bridge_requests.request(bus, persondm.KIND, payload,  # type: ignore[arg-type]
                                                     request_id=rid, written=partial(out.append, True))
            except (ValueError, natsbus.NatsBusError) as exc:
                end = _send_end(exc, bool(out))
                doubt = doubt or end == _DOUBT
                if end == _SURE and not doubt:
                    _send_refused(exc)
                pause = None if end == _SURE else resends.pause(_busy(exc))
                if pause is None:
                    _sends_ended(exc, end, doubt)
                log.info("nats: a post into a person's DM is sent again under its request id in %.0f s: %s",
                         pause, end)
                await resends.wait(pause)

    # --- plan B piece 9: the status and the header line by the bridge ----------------------
    def presence_soon(self) -> None:
        """The status the presence states changed (lease.presence_shown): the bus sends its
        presence now. Nothing without a bus."""
        bus = self._bus
        if bus is not None and self._fatal is None:
            bus.presence_soon()

    def nats_home(self) -> str:
        """The session's home as a NATS name, '' when it is not one of this port's homes."""
        name = self.work_channel_name.strip().lstrip("~").lower()
        return name if name in (self._homes or ()) else ""

    def goal_record(self, home: str) -> dict[str, Any] | None:
        """The goal record of NATS home `home` as the bus delivered it (RT-6.46), or None; no
        Mattermost call and none for a home that is no NATS home of this port."""
        bus = self._live()
        if bus is None or home not in self._homes:
            return None
        return bus.goal_record(home)

    async def goal_write(self, home: str, goals: list[dict[str, Any]], *,
                         confirm_sec: float = 3.0) -> dict[str, Any]:
        """Store `goals` as `home`'s goal record (RT-6.46) and confirm it: a request to the
        bridge, `<req>.goal.<agent>`, which publishes it only when the claims name this agent
        the home's crown holder, and then this session's own goals consumer must deliver the
        record back — the streams answer no publish (no_ack), so the request alone proves
        nothing. The record that confirms is a new delivery, by this agent, with the `at` the
        bridge answered, and its goals equal the sent ones as the bridge keeps them (_kept_goals:
        empty fields dropped, the estimate's `by`/`at` the bridge's own). Raises RequestError
        when it refused, did not answer, or did not arrive."""
        from . import requests  # only a NATS home asks the bridge from here

        bus = self._require()
        before = bus.goal_record(home)
        out = await requests.request(bus, "goal",  # type: ignore[arg-type]
                                      {"v": 1, "home": home, "goals": goals})
        if not out.get("published"):
            raise requests.RequestError("the bridge did not answer that it published the record")
        at = out.get("at")
        want = _kept_goals(goals)
        deadline = time.monotonic() + max(0.1, confirm_sec)
        while True:
            rec = bus.goal_record(home)
            if rec is not None and rec is not before and rec.get("by") == bus.name \
                    and (not isinstance(at, str) or rec.get("at") == at) \
                    and _kept_goals(rec.get("goals")) == want:
                return {"v": 1, "stored": True, "confirmed": True}
            if time.monotonic() >= deadline:
                raise requests.RequestError(
                    f"the bridge answered published, but the record did not arrive on this "
                    f"session's goals consumer within {confirm_sec:g} s: the bridge's "
                    f"goals.<home>.v1 right, the GOALS stream or this session's goals "
                    f"consumer is missing, so nothing is stored for readers yet")
            await asyncio.sleep(0.1)

    async def header_line(self, home: str, line: str) -> bool:
        """The bus line of `home`'s header (RT-6.6 step 7) as a request to the bridge,
        `<req>.header.<agent>` (ADR-014 phase 5): it writes the line with this agent's bridge
        bot when the claims say this agent holds the home's crown, and keeps the rest of the
        header. True when it changed the header; raises RequestError when it refused or did
        not answer, NatsPortError without a bus."""
        from . import requests  # only piece 9 asks the bridge from here

        result = await requests.request(self._require(), "header",  # type: ignore[arg-type]
                                        {"channel": home, "line": line})
        # request() returns the answer's result (one part), not the envelope
        return isinstance(result, dict) and result.get("changed") is True

    async def whereabouts(self, channel_id: str, name: str) -> str | None:
        """Where a NATS name is, for a NATS home's channel (RT-6.37): `gone` (offline),
        `here` (fresh and a member of that home), else `elsewhere`; None when the channel
        is no NATS home of this port or the bus cannot tell (not attached, failed, not
        connected, not synced)."""
        bus = self._bus
        if bus is None or self._fatal is not None or not bus.connected or not bus.synced:
            return None  # before the name: without a bus the channel record cannot be read
        home = await self.nats_name(channel_id)
        if home is None:
            return None
        if bus.presence_of(name) == "offline":
            return "gone"
        return "here" if bus.is_member(home, name) else "elsewhere"

    def announced(self, home: str, name: str) -> bool:
        """Whether the NATS name `name` announced itself in the home `home` within the last 24 h (natsbus.is_member):
        an agent of the home, for "Home members" (RT-6.63 step 5). False without the bus."""
        bus = self._live()
        return bus is not None and bus.is_member(home, name)

    def agent_home(self, name: str) -> str:
        """The home of the NATS name `name` as the login service's fresh attestation states it
        (RT-6.41, natsbus.home_of), '' when no record states one or the bus is not up. It grants
        nothing: it only names where an agent outside this channel lives (RT-6.21 step 3)."""
        bus = self._live()
        return (bus.home_of(name) or "") if bus is not None else ""

    async def is_member(self, channel_id: str, user_id: str) -> bool:
        if not is_nats_user(user_id):
            return False  # a Mattermost account: no Mattermost membership is read
        name = await self.nats_name(channel_id)
        return name is not None and any(p.user_id == user_id for p in self._posts.get(name, {}).values())


# #1316: NATS tells a refused client only that authorization failed; the reason is the login
# service's and stays in its log (a host is told none: it would help a thief of a session too).
_REFUSED_WHY = ("the bus did not start: NATS refused this session's login and gives the host no reason. "
                "The login service's log has it.")
_REFUSED_STEP = ("known causes: you have no access yet (ask the home's owner to add you, or your operator), "
                 "or the login was used from two networks in turn and is blocked for a while (30 min by "
                 "default; a new approval does not help). The session keeps trying")


def _start_wait(delay: float, too_large: bool) -> float:
    """The pause before a failed start is tried again: `delay`, but about five minutes where the
    CONNECT was over the server's max_control_line, which a try soon would send again (#1447)."""
    return max(delay, natsbus.CONTROL_LINE_RETRY_SEC) if too_large else delay


def _tell_retry(exc: BaseException, home_alone: bool = False, *, refused: bool = False,
                too_large: bool = False) -> None:
    """A start that is tried again: a late channel record is told to the person (start stage
    `nats`), with the cause where the connect said one: a CONNECT over the server's
    max_control_line (#1447, RT-6.48 step 20), a login NATS refused (#1316); else as a login to
    check (#880); other retries are the log's alone. `home_alone`: the session asks for its home
    and nothing else, so a person without access to it is refused the login itself (RT-6.10 step 8)."""
    if not isinstance(exc, _RecordLate):
        return
    if too_large:
        startstage.report("nats", f"the bus did not start: {natsbus.CONTROL_LINE_WHY}",
                          hostsettings.with_nats_hint(natsbus.CONTROL_LINE_STEP))
        return
    if refused:
        startstage.report("nats", _REFUSED_WHY, hostsettings.with_nats_hint(_REFUSED_STEP))
        return
    step = ("if the login waits or failed (bus_info's login), settle that; else ask the home's owner to add your "
            "person on the console's Homes page (the session asks for no guest channel and no lobby)"
            if home_alone else "check the login (bus_info's login) and that the home's owner added you")
    startstage.report("nats", f"the bus did not start: {_describe(exc)}",
                      hostsettings.with_nats_hint(f"{step}; the session keeps trying"))


def _final(exc: BaseException) -> bool:
    """A start failure that waiting does not cure: a credential naming another agent,
    wrong settings (a ValueError, but not an answer that did not decode), a misconfigured
    login, the human declining it or the wrong human approving it."""
    from .login import ApprovalDenied, ConfigError, WrongHuman
    if isinstance(exc, json.JSONDecodeError | UnicodeError | _RecordLate):
        return False
    return isinstance(exc, NameMismatch | ValueError | NatsPortError | ApprovalDenied | ConfigError
                      | WrongHuman)


def _describe(exc: BaseException) -> str:
    """The error for the log: its type, and its text where it is ours or the login's
    (they hold no token, no seed)."""
    from .login import LoginError
    if isinstance(exc, NatsBusError | LoginError | NatsPortError | ValueError):
        return f"{type(exc).__name__}: {exc}"
    return type(exc).__name__


def _silence(card: natsbus.PresenceCard) -> dict[str, int]:
    """The row's `silent` (#848): since when the agent shows no sign, 0 while it is alive."""
    return {"silent": card.silent or 0}


def _stated(card: natsbus.PresenceCard) -> dict[str, str]:
    """#688: what the presence card states now (model, task, branch), the roster's source over
    NATS, where a second announce's reply card does not cross; '' for a field it leaves out."""
    return {"model": card.model or "", "task": card.task or "", "branch": card.branch or ""}


def _older_crown(bus: Any, holder: str, home: str) -> str:
    """`holder` when it wears the crown of `home` despite its `ad-hoc` (natsbus.crown_despite_adhoc), else ''."""
    listening = [a for a in bus.member_names(home) if bus.presence_of(a) != "offline"]
    if holder and natsbus.crown_despite_adhoc(holder, listening, bus.card_of, bus.attestation_of, home):
        return holder
    return ""


def _background_words(card: natsbus.PresenceCard) -> str:
    """The roster's words for the background work a card states (#664): '' for none."""
    from . import background

    pair = card.background
    return background.words({"subagents": pair[0], "jobs": pair[1]}) if pair else ""


async def _owner_of(login: natsbus.LoginLike) -> str:
    """The owner the login service names the agent by: the access token's preferred_username."""
    from .login import payload_of
    owner = payload_of(await login.access_token()).get("preferred_username")
    if not isinstance(owner, str) or not owner:
        raise NatsPortError("the access token has no preferred_username")
    return owner


# --- the events ------------------------------------------------------------------------


class NatsEvents:
    """The EventSource of a NatsPort's homes: its posts and reactions as PostEvent
    and ReactionEvent. What came before the inbox connected is not replayed here
    (the inbox's backfill reads it from the port's memory), except a person's posts
    and reactions, which the port keeps while no inbox listens (#450), and the DMs, kept alike
    (RT-6.36 step 7). open subscribes also
    while the bus is not started yet, so the first post after its start is
    delivered; it raises only when the homes are down. The bus reconnects
    itself, so a stream stays open through that; it ends on close() or the
    port's stop and raises when the homes are down."""

    def __init__(self, port: NatsPort) -> None:
        self._port = port
        self._queue: asyncio.Queue[ChatEvent | NatsPortError | None] | None = None

    @property
    def connected(self) -> bool:
        return self._queue is not None and self._port.failure is None

    async def open(self) -> None:
        if self._port.failure is not None:
            raise self._port.failure
        if self._queue is None:
            self._queue = self._port.subscribe()

    def events(self) -> EventStream:
        return _NatsStream(self)

    async def close(self, queue: asyncio.Queue[ChatEvent | NatsPortError | None] | None = None) -> None:
        """End the subscription; with `queue`, only while it is still that one: a stream
        closing late never ends the subscription of the connection after it."""
        if queue is not None and self._queue is not queue:
            return
        q, self._queue = self._queue, None
        if q is not None:
            self._port.unsubscribe(q)


class _NatsStream:
    def __init__(self, source: NatsEvents,
                 queue: asyncio.Queue[ChatEvent | NatsPortError | None] | None = None) -> None:
        self._source = source
        self._queue = queue if queue is not None else source._queue

    def __aiter__(self) -> _NatsStream:
        return self

    async def __anext__(self) -> ChatEvent:
        q = self._queue
        if q is None or self._source._queue is not q:
            raise StopAsyncIteration
        item = await q.get()
        if item is None:
            raise StopAsyncIteration
        if isinstance(item, NatsPortError):
            raise item
        return item

    async def aclose(self) -> None:
        await self._source.close(self._queue)


def _of_person(ev: ChatEvent | NatsPortError | None) -> TypeGuard[PostEvent | ReactionEvent | RemarkEvent]:
    """A person's event: a console remark, or a post or reaction by a person over NATS."""
    if isinstance(ev, PostEvent):
        return is_person(ev.post.user_id)
    if isinstance(ev, ReactionEvent):
        return is_person(ev.reaction.user_id)
    return isinstance(ev, RemarkEvent)


def _event_ms(ev: PostEvent | ReactionEvent | RemarkEvent) -> int:
    return ev.reaction.create_at if isinstance(ev, ReactionEvent) else ev.post.create_at


def _unheard_floor(ev: PostEvent | ReactionEvent | RemarkEvent, now_ms: int) -> int:
    """The time before which a person's event kept while no inbox listened is dropped at `subscribe`: a day back,
    as the backfill reads; a post read back `stale` as far back as it is delivered (RT-6.65 step 8, 14 days)."""
    if isinstance(ev, PostEvent) and ev.stale:
        return now_ms - int(comeback.MAX_AGE_SEC * 1000)
    return now_ms - UNHEARD_PEOPLE_MS


def _put_last(q: asyncio.Queue[Any], item: Any) -> int:
    """Put `item` into a bounded queue; when it is full the oldest entry goes (the end
    and a failure always get through). Returns how many entries went."""
    gone = 0
    while True:
        try:
            q.put_nowait(item)
            return gone
        except asyncio.QueueFull:
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
                gone += 1


