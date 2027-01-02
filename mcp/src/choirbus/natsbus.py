"""NATS transport of the agent bus (ADR-014, point 16). Not wired into the server yet.

The permission model, from the host's side:

* The sender of a message is the last token of its subject
  (`<bus>.ch.<channel>.<sender>`, `<bus>.dm.<recipient>.<sender>`,
  `<presence>.<owner>.<sender>`, `<presence>.crown.<channel>.<sender>`), never a header or
  the body. No `Nats-Msg-Id` header is ever set (the stream's message-id window is
  the side channel of condition 1). The one header the bus sets is `Cb-Send` on its own
  presence, a random id of that sending which only the sending connection reads (RT-6.13 step 7).
* The host never talks to JetStream. It reads only through the push consumers the
  login service makes for its agent (ack none), subscribed by their literal deliver
  subject `deliver.<name>.ch.<channel>`, `.hu.<channel>` (people, RT-6.42), `.dm` and
  `.presence`.
* The login service gets everything in the CONNECT `auth_token` (Keycloak access
  token, channels, `since`) and the host's nkey signature over the server's nonce.
  The credential lives 15 minutes; the server closes the connection at expiry. The
  bus reconnects itself with a fresh access token each time and sends `since`, the
  last stream sequence seen per channel.

Nothing here logs, stores or puts into an exception the access token or the seed:
the seed stays in the login, whose `nkey()` gives only a `sign` function (#154).
"""

from __future__ import annotations

import asyncio
import contextlib
import base64
import dataclasses
import hashlib
import inspect
import ipaddress
import json
import logging
import math
import os
import random
import re
import secrets
import ssl
import time
import unicodedata
from urllib.parse import urlsplit
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from functools import partial
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, AbstractSet, Any, NamedTuple, Protocol, cast

from nats.aio.client import Client as NatsClient
from nats.errors import AuthorizationError, InvalidUserCredentialsError
from nats.errors import Error as NatsError, SlowConsumerError

from . import (a2a, askhint, askrefused, askstate, backlog, foreignmark, handover, ids, machine as machine_mod, outage,
               reconnect, refusals, secret_scan)
from .backlog import Backlog, Item as BacklogItem, Pin, Skipped, Stuck
from .login import LoginError, NKey
from .model import StatusMark
from .session_file import NONCE_RE

if TYPE_CHECKING:
    from . import roles

log = logging.getLogger(__name__)

# How long closing a superseded connection may take: it runs under the send
# lock, and a close that never answers must not block the next post.
CLOSE_SEC = 5.0
# A planned renewal first stops the delivery and lets the handlers of what already came finish, at
# most this long: the consumers ask for no ack, so a message pushed to a connection that closes
# with its handler still queued is gone (RT-6.36 step 2, #1348).
DRAIN_SEC = 5.0

MAX_BODY = 65536  # the BUS stream's max_msg_size
HEARTBEAT_SEC = 30.0
PRESENCE_SOON_SEC = 2.0  # plan B piece 9: the least time after an early presence (presence_soon) ...
PRESENCE_SOON_AGENTS = 20  # ... with up to this many agents on the bus; with more it grows (presence_gap)
PRESENCE_RETRY_SEC = 1.0  # #699: how often an early presence not yet sent (no connection) is tried
PRESENCE_FRESH_SEC = 90.0  # a holder's last presence must be younger than this
# The crown's handover (RT-6.38 step 12, #454): a claim marked `take` is a pending take for this
# long; a handover a holder's re-claim named (`to`) makes the claims ahead of its taker step
# aside for this long.
TAKE_PENDING_SEC = 900.0
HANDOVER_SEC = 300.0
# RT-6.36 step 7: an agent's presence is kept a day, so a sender may DM one that is offline
# (the DM waits in the stream and the agent reads it when it returns).
PRESENCE_KEPT_SEC = 86400.0
CLOCK_STALE_SEC = 90.0  # RT-6.13 step 7: without an own echo for longer (wall clock) the server's time is not known
# RT-6.13 step 7: the header of this agent's own presence, a random id of that one sending, by which the
# connection that sent it knows its echo. Nobody else reads it. Never `Nats-Msg-Id` (see the module's head).
SEND_HEADER = "Cb-Send"
SENDINGS_MAX = 8  # the sendings a connection remembers until their echo comes; the oldest goes first
ECHO_MAX_SEC = 10.0  # an echo that took longer since its sending says nothing: the clock is that far ahead at most
OWN_ECHO_SEC = 75.0  # the echo of this agent's own presence must be younger than this (monotonic), else the view is unknown
GAP_RECONNECT_SEC = 30.0  # at most one reconnect for a gap within this time
# A jump in the presence consumer's delivery number (#1401, RT-6.38 step 2) reconnects as lost, at
# most once within this time; one within it reconnects when the time is over (#1690).
PRESENCE_GAP_SEC = 120.0
# RT-6.35 step 3a: of what a lane drops while it is read again, the newest so many are kept, as many as a closed inbox
# keeps. The newest: what is missing then stays one range, and the last word is among them.
GAP_HELD_MAX = 200
# RT-6.35 step 3a: how long a first delivery that is not number 1 waits, at the first login of a process, for the
# channel record, which tells whether the login service makes the consumers anew.
RECORD_WAIT_SEC = 3.0
# The waits while the server is away are reconnect.Schedule's: fast for 90 s, then slower to 2 min
# (#222, #1819). A login failure is not the server being away: the login service may need longer (a
# human, a restarted service), so that path keeps its own growth to 30 s.
LOGIN_RECONNECT_MAX_SEC = 30.0
# A flush that does not hear its PONG within this fails the send instead of holding the
# send lock for nats-py's 10 s default: a post in flight under a fault blocked every
# later post for 8 s, which is the floor the rig measured (#222). Above the rig's 2 s
# fault window, so a PONG delayed by a short outage does not turn a delivered post into
# a failed one.
SYNC_SEC = 5
# The opening handshake keeps nats-py's own bound: a slow line there is not a fault yet.
OPEN_SYNC_SEC = 10
# At most one reconnect per flush timeout within this interval: a server that answers
# every agent slowly must not make every agent reconnect at once.
FLUSH_RECONNECT_SEC = 30.0
# stop(): how long a send in flight may end on its own before the tasks are cancelled, and how long the flush after
# the bye waits when it did; the exit gives the bus 2.0 s (NATS_BYE_SEC in server.py) after STATS and the BYE post,
# which may take 1.4 s of it (RT-6.37)
STOP_SEND_WAIT_SEC = 0.3
STOP_BYE_FLUSH_SEC = 0.5
# How long a connection given up during a leave is kept for the bye of the stop that comes next (RT-6.59 step 2,
# #1723): longer than what the leave does before it (GUEST_LEFT_SEC in server.py); then the reconnect comes after all.
LEAVE_KEEP_SEC = 5.0
RENEW_SINCE_MAX_SEC = 7 * 86400.0  # how long a claim may keep its place by renewals: one rotation a week (RT-6.38 step 1)
RENEW_MIN_AGE_SEC = 22 * 3600.0  # an honest renewal is older than this (23 h less a slack): a younger one is plain
MAX_AGE_SEC = 86400.0  # the PRESENCE stream's max_age: older claims and presence are gone
MEMBER_RENEW_SEC = 6 * 3600.0  # a membership is announced again this often (the stream keeps 24 h)
# How long an announcement waits for the bus to be synced: past the presence consumer's pause after a
# lost connection (10 s, #1401) and its replay.
MEMBER_SYNC_WAIT_SEC = 20.0
PRESENCE_FRESH_KEY = "@presence"  # key of the hello's `since`: this session has not read the presence stream
# key of the hello's `since` (value 1): every lane of the credential it names no start for has handed
# nothing in this session (#1446, consumers.SinceUnhandled); sent only at a later login of a process
UNHANDLED_KEY = "@unhandled"
RENEW_SEC = 14 * 60.0  # the login service's credential lives 15 minutes: renew a minute before
# #1363 (RT-6.35 step 3a): at a scheduled renewal the old connection must answer a round trip
# within this, else it was already dead (a WLAN change not noticed yet) and the hello says lost
RENEW_CHECK_SEC = 2.0
# #1363 (RT-6.35 step 3a): a person's event whose server time lies more than this before the
# connection's setup (by the wall clock, which runs on through a sleep) is a late one: marked
# `replayed`, as the bridge's replay of the outage marked it; a short drop marks nothing
PEOPLE_LATE_SEC = 60.0
BACKLOG_TICK_SEC = 0.5  # how often the backlog's verdict is tried while it waits (RT-6.65 step 3)
# RT-6.65 step 4: failed ticks in a row at the same front entry until bus_info says so, and tries of an entry whose
# callback fails until it is skipped
BACKLOG_STUCK_AFTER = 5
ASK_LAPSES_SEC = 30.0  # how long an event on an open ask is tried, before the ask lapses and the event is skipped
ASKS_READ_SEC = 30.0  # how long the backlog waits for an asks file that cannot be read (RT-6.65 step 4)
PEOPLE_POLL_SEC = 0.05  # how often a person's event looks for the own attestation it waits for (RT-6.42 step 9a)
PEOPLE_GRACE_SEC = 0.5  # after the stored presences are read: no attestation of anybody, the login service writes none
# While the own home is not granted (HOME_MISSING), a session renews sooner for a while, to see that
# the person was let in (RT-6.10 step 8): spread, so sessions started together do not log in together.
HOME_LOOK_SEC = 120.0
HOME_LOOK_JITTER = 0.25  # of HOME_LOOK_SEC, to either side
HOME_LOOK_WINDOW_SEC = 3600.0  # so long after the home was found missing; then RENEW_SEC again
SEND_WAIT_SEC = 10.0  # a send waits this long for a planned reconnect
KEYS_STREAM = "KEYS"  # the owner's key list record's own stream (RT-6.55), consumer `<name>_keys`
TRUST_STREAM = "TRUST"  # consumers.TrustStream: the carrier of the follow records (RT-6.54)
TRUST_MAX_BYTES = 8192  # the carrier's message size (the stream's max_msg_size)
BUS_STREAM = "BUS"
PRESENCE_STREAM = "PRESENCE"
GOALS_STREAM = "GOALS"  # consumers.GoalsStream: the homes' goal records (RT-6.46)
DELIVER = "deliver"  # consumers.DeliverPrefix / callout.DeliverPrefix

CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")  # Go checkToken
AGENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")  # Go consumers.agentRE
# plan B's highest piece (1 to 15): a bridge signal's `pieces` and an older login service's plan B
# record name pieces up to it (ADR-032). 14 is the signed answer to a permission prompt
# (nats_port.SIGNED_PROMPT_PIECE, #1380), which a bridge names since 0.132.0.
MAX_PIECE = 15
# #274: an agent's name is its hash alone (no prefix by default), 25 characters: never 26,
# the length of a Mattermost id, so a NATS name and a Mattermost id never read alike
# (is_nats_user). Go callout.NameHashLen and the bridge's presence.LinkTag.
NAME_HASH_LEN = 25
# The subject tokens that stand where an agent's name stands in some subject, or beside it;
# a name equal to one (in any case) is no agent's (#274). Go callout.reservedNames.
RESERVED_NAMES = frozenset((
    "account", "accounts", "anchor", "ask", "askhint", "askrefused", "askstate", "attest", "bot", "bridge", "bus", "ch",
    "console-metrics",
    "copied", "crown", "deliver", "directory", "dm", "hu", "identity", "import", "machine", "mattermost", "member",
    "metrics", "moved", "notice", "person", "planb", "presence", "req", "stats", "v1", "x",
))
# The login service refuses a name that starts with its person prefix while the console is on
# (CB_AUTH_PERSON_PREFIX, default "person-"); the session does not know that setting, so it
# refuses the default one always (a hash never starts with it, "-" is no base32 character).
PERSON_NAME_PREFIX = "person-"


def steady() -> float:
    """Seconds on a clock that goes on while the machine sleeps and that nobody sets: CLOCK_BOOTTIME on Linux, on macOS
    CLOCK_MONOTONIC (time.monotonic() stands still there in a sleep, as on Linux)."""
    clock = getattr(time, "CLOCK_BOOTTIME", getattr(time, "CLOCK_MONOTONIC", None))
    return time.monotonic() if clock is None else time.clock_gettime(clock)


def agent_ok(name: str, reserved: AbstractSet[str] = frozenset()) -> bool:
    """Whether `name` is an agent's name as a subject token (#274): AGENT_RE's form (no ".",
    "*", ">", whitespace, no "_", "$" or "-" first) and none of RESERVED_NAMES or `reserved`
    (the configured prefixes, lower case), and none that starts with the default person prefix."""
    if not isinstance(name, str) or not AGENT_RE.fullmatch(name):
        return False
    low = name.lower()
    return low not in RESERVED_NAMES and low not in reserved and not low.startswith(PERSON_NAME_PREFIX)


_HASH_PART = re.compile(rf"[a-z2-7]{{{NAME_HASH_LEN}}}")  # an agent name's end (#274)


def is_nats_user(user_id: str) -> bool:
    """The author id of a post that came over NATS: an agent name (agent_ok) that ends
    in its hash part, NAME_HASH_LEN (25) characters of base32, so that no name, with or
    without a prefix (none since #274), is a Mattermost user id (26 characters of [a-z0-9])
    or a name that the login service never issues. It lives here, not in nats_port, since
    #599: gate needs it, and nats_port imports files, which imports gate."""
    return (agent_ok(user_id) and _HASH_PART.fullmatch(user_id[-NAME_HASH_LEN:]) is not None
            and not ids._ID.fullmatch(user_id))


SESSION_RE = NONCE_RE  # #163: the one pattern of the session part (session_file)
PREFIX_RE = re.compile(r"^[A-Za-z0-9_-]+$")
NAME_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # Go callout.Config.check, #274
# An owner counts only in this form (RT-6.37): a Mattermost username's characters in lower
# case, the same string the bus compares with CB_TRUSTED_HUMANS and the owners of Mattermost
# bots. Nothing is normalised: an owner in any other form is no owner.
OWNER_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
NO_OWNER = "-"  # the owner token of an owner not in OWNER_RE's form
USERNAME_RE = re.compile(r"[a-z][a-z0-9._-]{0,63}")  # a human's name as the login service reads it
NOTICE_KINDS = ("session", "host_key")  # RT-6.34: what the login service watched
NOTICE_VERDICTS = ("moved", "copied")  # a report, or a copy (the DM)
NOTICE_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,200}")  # a Keycloak session id or a host key
NETWORK_RE = re.compile(r"[A-Za-z0-9._:/-]{1,64}")  # a prefix (203.0.113.0/24), never a host address
NOTICE_SEEN_MAX = 64  # notices told or dropped, remembered against a replay
MAX_TRUSTED = 32  # the hello's `trusted` and an attestation's trusted list: at most this many


def owner_token(owner: str) -> str:
    """The owner as the token of a presence subject (`<presence>.<owner>.<name>`, RT-6.37),
    as Go's ownerToken (services/auth/internal/callout/perms.go) makes it: "." as "~" (a
    subject token holds no "."; no username holds "~"), NO_OWNER for any other form."""
    return owner.replace(".", "~") if OWNER_RE.fullmatch(owner) else NO_OWNER


def owner_of_token(token: str) -> str:
    """The owner a presence subject's owner token names, '' for none."""
    owner = token.replace("~", ".")
    return owner if token != NO_OWNER and "." not in token and OWNER_RE.fullmatch(owner) else ""


def _jumped(last: int, seq: int) -> bool:
    """Whether delivery seq skips one after last, a delivery before it (0: none yet)."""
    return bool(last) and seq > last + 1


def _anchor_record(p: str, t: list[str]) -> str:
    """The anchor of `<presence>.anchor.<token>.v1` (ADR-032 point 4), "" for any other subject."""
    if len(t) == 4 and t[0] == p and t[1] == "anchor" and t[3] == "v1":
        return owner_of_token(t[2])
    return ""


def _person_record(p: str, t: list[str]) -> tuple[str, str] | None:
    """("anchor", anchor) for `<presence>.anchor.<token>.v1` (`_anchor_record`), ("wish",
    "<home>.<agent>.<role>.<anchor token>") for the owner's wish (RT-6.70 step 3), None for any other subject."""
    if anchor := _anchor_record(p, t):
        return "anchor", anchor
    return ("wish", ".".join(t[2:])) if _wish_subject(p, t) else None


def _wish_subject(p: str, t: list[str]) -> bool:
    """RT-6.70 step 3: the owner's wish, `<presence>.wish.<home>.<agent>.<role>.<anchor token>`."""
    return (len(t) == 6 and t[0] == p and t[1] == "wish" and bool(CHANNEL_RE.fullmatch(t[2]))
            and bool(AGENT_RE.fullmatch(t[3])) and t[4] in ("crown", "reviewer") and bool(owner_of_token(t[5])))

_PUBLISH_DENIED_RE = re.compile(r'permissions violation for publish to "([^"]*)"', re.IGNORECASE)
_SUBSCRIBE_DENIED_RE = re.compile(r'permissions violation for subscription to "([^"]*)"', re.IGNORECASE)

# The deliver subjects a login service denies to the agent's own name, and what the session lacks then.
_HOME_FEEDS = {"goals": "goal record", "trust": "trust object"}


def _trust_home(subject: str) -> str:
    """The home a trust carrier subject names (`<trust>.<home>.<anchor>`, a member's
    `<trust>.in.<home>.<anchor>`): the second-last token — the prefix is a setting, the last
    token is the publisher's anchor — '' where the subject names no home: a mandate record is
    refused then (mandate.offer, #1383)."""
    t = subject.split(".")
    return t[-2] if len(t) > 2 else ""


def _take_trust_object(data: bytes, sender: str, home: str = "", written: float = 0.0) -> bool:
    """A record of the trust carrier to the module of its kind; False when neither takes it.
    `home`: the home the subject names, for the mandate's own check (#1383); `written`: the server's time of its
    message (pattern.switched_off)."""
    from . import approvallevel, follow, foreignrecord, mandate, pattern, removedkeys, unsigned  # as in NatsBus._on_trust_msg

    removedkeys.saw(data, sender=sender)  # for bus_info alone; every kind goes on to its module
    return (follow.offer(data, sender=sender) or pattern.offer(data, sender=sender, written=written)
            or approvallevel.offer(data, sender=sender)
            or foreignrecord.offer(data, sender=sender)
            or mandate.offer(data, sender=sender, home=home)
            or unsigned.offer(data, sender=sender))


def feed_refused(text: str, name: str) -> str:
    """"goals" or "trust" when a server error is the refused subscription on exactly
    `deliver.<name>.goals` or `deliver.<name>.trust`, else "": the login service denies
    each when that login did not make or check the agent's consumer of it for its home,
    so also when its home is not granted (a halted one; RT-6.46 step 4, RT-6.52 step
    10a). The session then reads none of it on that connection; any other
    refused deliver subject still means a name mismatch."""
    m = _SUBSCRIBE_DENIED_RE.search(text)
    return next((f for f in _HOME_FEEDS if m and m.group(1) == f"{DELIVER}.{name}.{f}"), "")


_KINDS = ("post", "reaction", "unreaction")
# Plan B piece 8 (RT-6.33 step 5, #411): a post names at most this many Mattermost files, the
# same bound as attach.POST_MAX; the bridge attaches them to its copy of the post.
MAX_FILES = 10
_STATUSES = ("online", "away", "bye")


_REFUSED_CREDENTIAL = re.compile(r"authorization violation|invalid user credentials", re.I)


def login_failure(exc: Exception) -> bool:
    """Whether a reconnect failure is the login's, not the server being away: the bus's
    own login errors, the authorization errors nats-py raises after a connect, and - a
    refused CONNECT during the handshake - its plain `Error` with the server's text
    (`_process_err` names the parent, the handshake path does not, nats-py 2.x)."""
    if isinstance(exc, ConnectBoth):  # both addresses refused the login: the login's cadence, not a retry at once
        return login_failure(exc.first) and login_failure(exc.second)
    return (isinstance(exc, (LoginError, AuthorizationError, InvalidUserCredentialsError))
            or bool(_REFUSED_CREDENTIAL.search(str(exc))))


# #1447: nats-server refuses a CONNECT longer than its max_control_line (4096 bytes by default)
# before any login; the CONNECT carries the access token, which a person's many groups or app
# roles make that long. Tried again soon it is the same CONNECT, so it is tried again rarely: a
# session comes back without a restart once the limit is raised or the token is smaller.
_CONTROL_LINE = re.compile(r"maximum control line exceeded", re.I)
CONTROL_LINE_RETRY_SEC = 300.0
CONTROL_LINE_WHY = ("the login is too large for the bus server (its CONNECT is longer than the "
                    "server's max_control_line)")
CONTROL_LINE_STEP = ("ask the operator to raise max_control_line (docs/guides/upgrading-guide.md, 0.132.0, "
                     "says what else helps and what to do first); the session tries again every 5 minutes")


def control_line_exceeded(exc: BaseException) -> bool:
    """Whether the server refused the CONNECT as longer than its max_control_line (#1447): nats-py's
    plain `Error` with the server's text, raised during the handshake."""
    if isinstance(exc, ConnectBoth):
        return control_line_exceeded(exc.first) or control_line_exceeded(exc.second)
    return isinstance(exc, NatsError) and bool(_CONTROL_LINE.search(str(exc)))


def _control_line_wait() -> float:
    """The pause before a CONNECT over the server's max_control_line is tried again (#1447): about
    CONTROL_LINE_RETRY_SEC, stretched so a home's agents do not knock in step."""
    return CONTROL_LINE_RETRY_SEC * random.uniform(0.9, 1.1)


def _news(failures: int) -> bool:
    """Whether a reconnect failure is logged at warning: the first three, then every tenth."""
    return failures <= 3 or failures % 10 == 0


def nats_refused(exc: Exception) -> bool:
    """Whether NATS itself refused the CONNECT's credential (#1316), not one of the host's own
    login errors, which say their reason themselves. NATS gives no further reason."""
    if isinstance(exc, ConnectBoth):
        return nats_refused(exc.first) and nats_refused(exc.second)
    return not isinstance(exc, LoginError) and login_failure(exc)


def reconnect_waits(jitter: Callable[[], float] | None = None, *,
                    cap: float = LOGIN_RECONNECT_MAX_SEC) -> Iterator[float]:
    """The wait before each reconnect attempt after a failed login (RT-6.36 step 2): one
    second, doubling to `cap`, each stretched by 0.5 to 1.0 so a home's agents do not retry
    in step (#222). A server that is away takes reconnect.Schedule's waits (#1819)."""
    jitter = jitter or (lambda: random.uniform(0.5, 1.0))
    delay = 1.0
    while True:
        yield delay * jitter()
        delay = min(delay * 2, cap)


class NatsBusError(Exception):
    """A bus operation failed. The text never holds a token or a seed."""


def _reads(nc: NatsClient) -> bool:
    """Whether nats-py's read loop of `nc` still runs: a PONG that finds its flush cancelled ends it."""
    task = getattr(nc, "_reading_task", None)
    return task is None or not task.done()


def _nothing() -> None:
    """Nobody asks when a publish was written."""


class PublishRefused(NatsBusError):
    """The server refused a publish: the credential holds no right on the subject (a login
    service of an older release, RT-6.37). Not a timeout and not a lost connection."""


class RedirectRefused(NatsBusError):
    """The WebSocket server answered the upgrade with a redirect: refused, because the
    CONNECT carries the access token (Fable's review of #51). Its text is ours and fixed,
    so the log may name it (RT-6.36, #85)."""


class NameMismatch(NatsBusError):
    """The server refused the host's subscription to its own deliver subjects:
    the name the login service wrote into the credential is not the one the
    host computed. The host sends nothing under the computed name."""


class MessageError(ValueError):
    """A message body is not format v1. The text never holds content."""


# --- the agent's name --------------------------------------------------------

def agent_name(owner: str, host_nkey_public: str, prefix: str = "", session: str = "") -> str:
    """Same as Go `name()` (services/auth/internal/callout/service.go) plus the
    prefix (none by default, #274): SHA-256 over owner, a NUL byte, the host nkey and,
    when the host key is shared, a NUL byte and the session nonce, the first 16 bytes as
    lower-case base32 without padding, of which the first NAME_HASH_LEN (25) characters.
    The owner is used as the login service gets it (the token's `preferred_username`),
    not changed."""
    raw = owner.encode() + b"\x00" + host_nkey_public.encode()
    if session:
        raw += b"\x00" + session.encode()
    digest = hashlib.sha256(raw).digest()[:16]
    return prefix + base64.b32encode(digest).decode().lower().rstrip("=")[:NAME_HASH_LEN]


# --- message format v1 -----------------------------------------------------------

Prop = str | int | float | bool


@dataclass(frozen=True)
class Message:
    """One bus message. The sender is not part of it: it is the subject's last token."""

    kind: str  # "post" | "reaction" | "unreaction"
    text: str = ""
    root: int | None = None  # post: stream sequence of the thread's root post
    ref: int | None = None  # reaction: stream sequence of the post
    emoji: str | None = None
    props: dict[str, Prop] = field(default_factory=dict)
    # Plan B piece 7 (RT-6.42 step 13): a Mattermost post named by its id instead of a sequence,
    # a person's or the sender's own from before the switch. Sent only while the piece is on,
    # never beside `root` or `ref`; absent from the body otherwise.
    mm_root: str | None = None  # post: the Mattermost id of the post it replies to
    mm_ref: str | None = None  # reaction: the Mattermost id of the post it reacts to
    # Plan B piece 8 (RT-6.33 step 5, #411): the Mattermost files the agent's bridge bot uploaded
    # for this post, 1 to MAX_FILES distinct ids; the bridge's mirror attaches them to its copy,
    # and the file request's `copy` op only reports what it did. Absent from the body without files.
    files: tuple[str, ...] = ()


_MM_POST = re.compile(r"[a-z0-9]{26}")  # a Mattermost post id


def _mm_post(v: object) -> bool:
    return isinstance(v, str) and bool(_MM_POST.fullmatch(v))


def _seq(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def _roles_soon() -> None:
    """A wish or role record of the session's home came: the roles' part of the tick runs early (lease.role_soon)."""
    from . import lease  # here: lease imports natsbus

    lease.role_soon()


def _login_came(agent: str) -> None:
    """A login record came: a holder looking for that agent's record may know its writer now (roleholder)."""
    from . import roleholder

    roleholder.offer_login(agent)


def _wellformed(s: str) -> bool:
    """False for a string with a lone surrogate: it has no UTF-8 form."""
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _check(m: Message, props_prefix: str = a2a.DEFAULT_PREFIX) -> None:
    """One message's form, refused whole with the first fault's text; the order of the checks
    below is the wire's order, and a message with two faults fails with the first one's text."""
    _check_head(m)
    _check_props(m, props_prefix)
    _check_mm(m)
    _check_files(m)
    _check_shape(m)


def _check_head(m: Message) -> None:
    """Kind, text and root: the message's own fields, in the wire's order."""
    if m.kind not in _KINDS:
        raise MessageError("unknown kind")
    if not isinstance(m.text, str):
        raise MessageError("text is not a string")
    if m.root is not None and not _seq(m.root):
        raise MessageError("root is not a sequence")
    if not _wellformed(m.text):
        raise MessageError("text is not valid Unicode")


def _check_props(m: Message, props_prefix: str) -> None:
    """The props: simple values only, keys under the bus's prefix, all valid Unicode."""
    for k, v in m.props.items():
        if not isinstance(k, str) or not isinstance(v, str | int | float | bool):
            raise MessageError("props hold only strings and simple values")
        if not k.startswith(props_prefix):
            raise MessageError("props keys start with the bus's props prefix (CB_PROPS_PREFIX)")
        if not _wellformed(k) or (isinstance(v, str) and not _wellformed(v)):
            raise MessageError("props are not valid Unicode")


def _check_mm(m: Message) -> None:
    """The Mattermost ids: mm_root on a post without root, mm_ref on a reaction without ref."""
    if m.mm_root is not None and (m.kind != "post" or m.root is not None or not _mm_post(m.mm_root)):
        raise MessageError("mm_root is a Mattermost post id, on a post without root")
    if m.mm_ref is not None and (m.kind == "post" or m.ref is not None or not _mm_post(m.mm_ref)):
        raise MessageError("mm_ref is a Mattermost post id, on a reaction without ref")


def _check_files(m: Message) -> None:
    """The files: a tuple, on a post only, at most MAX_FILES distinct Mattermost ids."""
    if not isinstance(m.files, tuple):
        raise MessageError("files is not a list")
    if m.files:
        if m.kind != "post":
            raise MessageError("only a post carries files")
        if len(m.files) > MAX_FILES:
            raise MessageError(f"a post carries at most {MAX_FILES} files")
        if not all(_mm_post(i) for i in m.files):
            raise MessageError("files holds Mattermost file ids")
        if len(set(m.files)) != len(m.files):
            raise MessageError("files names a file twice")


def _check_shape(m: Message) -> None:
    """What a post may not carry, and what a reaction needs."""
    if m.kind == "post":
        if m.ref is not None or m.emoji is not None:
            raise MessageError("a post has no ref or emoji")
    else:
        _check_reaction_shape(m)


def _check_reaction_shape(m: Message) -> None:
    """A reaction needs its ref and its emoji, and carries no text or root."""
    if not _seq(m.ref) and m.mm_ref is None:
        raise MessageError("a reaction needs ref")
    _check_emoji(m)
    if m.text != "" or m.root is not None:
        raise MessageError("a reaction has no text or root")


def _check_emoji(m: Message) -> None:
    """The emoji: present, one line of at most 64 characters, valid Unicode."""
    if not isinstance(m.emoji, str) or not m.emoji:
        raise MessageError("a reaction needs an emoji")
    if len(m.emoji) > 64 or m.emoji.splitlines() != [m.emoji]:
        raise MessageError("an emoji is one line of at most 64 characters")
    if not _wellformed(m.emoji):
        raise MessageError("emoji is not valid Unicode")


def _dumps(obj: object, ensure_ascii: bool = True) -> str:
    """JSON for the wire: never NaN or Infinity (not JSON, other readers refuse them)."""
    try:
        return json.dumps(obj, ensure_ascii=ensure_ascii, separators=(",", ":"), allow_nan=False)
    except ValueError:
        raise MessageError("a number is not representable in JSON") from None


def encode(m: Message, props_prefix: str = a2a.DEFAULT_PREFIX) -> bytes:
    _check(m, props_prefix)
    obj: dict[str, Any] = {"v": 1, "kind": m.kind, "text": m.text, "root": m.root, "ref": m.ref,
                           "emoji": m.emoji, "props": m.props}
    if m.mm_root is not None:  # plan B piece 7 only: without it the body is as before
        obj["mm_root"] = m.mm_root
    if m.mm_ref is not None:
        obj["mm_ref"] = m.mm_ref
    if m.files:  # plan B piece 8 only: a post without files has the body it had
        obj["files"] = list(m.files)
    body = _dumps(obj, ensure_ascii=False).encode()
    if len(body) > MAX_BODY:
        raise MessageError(f"message is {len(body)} bytes, more than {MAX_BODY}")
    return body


def _constant(name: str) -> Any:
    raise MessageError("NaN and Infinity are not JSON")


def _float(text: str) -> float:
    f = float(text)
    if not math.isfinite(f):
        raise MessageError("a number is out of range")
    return f


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise MessageError("duplicate key")
        out[k] = v
    return out


def _obj(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_BODY:
        raise MessageError("body too big")
    try:
        text = data.decode("utf-8")  # strict: no replacement characters, no other encoding
    except UnicodeDecodeError:
        raise MessageError("body is not UTF-8") from None
    try:
        obj = json.loads(text, parse_constant=_constant, parse_float=_float, object_pairs_hook=_pairs)
    except MessageError:
        raise
    except (ValueError, RecursionError):
        raise MessageError("body is not JSON") from None
    if not isinstance(obj, dict):
        raise MessageError("body is not an object")
    v = obj.get("v")
    if isinstance(v, bool) or v != 1 or not isinstance(v, int):
        raise MessageError("unknown version")
    return obj


def decode(data: bytes, props_prefix: str = a2a.DEFAULT_PREFIX) -> Message:
    """Strict: anything that is not a well-formed v1 message raises MessageError.
    Unknown keys (a forged `sender`, say) are ignored, never read. `files` (plan B piece 8)
    is a list of at most MAX_FILES distinct file ids on a post (an empty one names none, as the
    bridge reads it); a malformed one raises."""
    obj = _obj(data)
    props = obj.get("props", {})
    if not isinstance(props, dict):
        raise MessageError("props is not an object")
    raw_files = obj.get("files")
    if raw_files is not None and not isinstance(raw_files, list):
        raise MessageError("files is not a list of file ids")
    m = Message(kind=obj.get("kind"), text=obj.get("text", ""), root=obj.get("root"),  # type: ignore[arg-type]
                ref=obj.get("ref"), emoji=obj.get("emoji"), props=props,
                mm_root=obj.get("mm_root"), mm_ref=obj.get("mm_ref"),
                files=tuple(raw_files or ()))
    _check(m, props_prefix)
    return m


BOT_RE = re.compile(r"[a-z0-9]{26}")  # a Mattermost user id


# The agent card's data in the presence (RT-6.37, ADR-015): what the HELLO states, for the
# operator console. Self-stated like the name: shown as text, never trusted. Each field is
# bounded on both sides, and the encoder sheds the card's text fields where the escaped body would
# still pass PRESENCE_BODY_MAX (encode_presence), so a presence stays below the PRESENCE stream's
# max_msg_size (4096 bytes) whatever an agent announces (#352: astral characters escape to 12 bytes).
HARNESSES = ("claude-code", "opencode", "cursor", "codex", "pi", "vibe", "other")
CARD_MODEL_MAX = 64  # characters
CARD_TASK_MAX = 120  # characters, one line
CARD_BRANCH_MAX = 100  # characters, a git ref name
CARD_PROJECT_MAX = 100  # characters, `owner/repo` (`dembaca/ai-agent-bus`)
CARD_ASKS_MAX = 999
# The agent's last post as epoch seconds: an int from 2020 to 2100, else left out. The
# console also drops a time after the presence that states it (clock skew aside).
CARD_EPOCH_MIN = 1_577_836_800  # 2020-01-01T00:00:00Z
CARD_EPOCH_MAX = 4_102_444_800  # 2100-01-01T00:00:00Z
# A branch as git allows it, narrowed: ASCII letters, digits and ._/+#-, starting with a
# letter, a digit or # (a HELLO may name a PR as "#118"); no "..", "//", "/.", no ".lock",
# "/" or "." at the end (git check-ref-format). Anything else is dropped, never repaired.
BRANCH_RE = re.compile(r"[A-Za-z0-9#][A-Za-z0-9._/+#-]{0,99}")
# Control and format characters (C0, DEL, C1, soft hyphen, Arabic letter mark, Mongolian
# vowel separator, zero-width, bidi overrides, line separators, BOM, interlinear
# annotations, tag characters) and lone surrogates, which no UTF-8 carries: a card line is
# plain text on one line.
_CARD_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\xad\u061c\u180e\u200b-\u200f\u2028-\u202e"
                           "\u2060-\u2069\ufeff\ufff9-\ufffb\ud800-\udfff\U000e0000-\U000e007f]")
# The same inside a code block of a card, but for the tab, which stays there (#1692); and the
# spaces other than U+0020, each a plain space in the full card (card_block).
_BLOCK_CONTROL = re.compile(_CARD_CONTROL.pattern.replace("\x00-\x1f", "\x00-\x08\x0a-\x1f"))
_ODD_SPACE = re.compile("[\xa0\u1680\u2000-\u200a\u202f\u205f\u3000]")


@dataclass(frozen=True)
class PresenceCard:
    """The card's data a presence carries; None: not stated (an older MCP server, or not
    announced yet). harness: one of HARNESSES; asks: this session's own asks to a human
    still waiting (asks.waiting); last_post: when the agent last posted in its home, epoch
    seconds (ownpost.py's AT: a time only, never the post's text); since: when this MCP
    server's bus started, epoch seconds (the console's HELLO time, #367)."""

    harness: str | None = None
    model: str | None = None
    task: str | None = None
    branch: str | None = None
    asks: int | None = None
    last_post: int | None = None
    # The roster's numbers and version as the status text states them (RT-6.37 step 6,
    # plan B piece 2): `usage` the usage segments (`ctx 62% · 5h 40%`), `release` the
    # version segment (`v0.104.0 unchecked`), each read back by usage.from_status and
    # release.from_status, which drop what they do not know.
    usage: str | None = None
    release: str | None = None
    # The state word of the status text (`working`, `listening`, `idle`, `bus`), which the
    # coordinator routes by (RT-6.37 step 6); the key is `state`, since `status` is the
    # presence's own. None for an older server, which states none.
    state: str | None = None
    # The repository the agent's HELLO named (a bare name or `owner/repo`), for the console's
    # grouping (#473): the agent's own statement like `task` and `branch`, bounded, as text.
    project: str | None = None
    # When this MCP server's NATS bus started (wire_nats), epoch seconds: the console's HELLO
    # time and "on the bus for" (#367, RT-6.37 step 6), bounded as last_post; None for an
    # older server, which states none (the console then shows n/a, never the presence's time).
    since: int | None = None
    # Background work that outlives a turn (#664): (subagents, jobs), each 0 to
    # CARD_BACKGROUND_MAX, sent as `{"subagents": n, "jobs": m}`; None when none runs, for an
    # older server, or once the report is a lease old (background.py). Numbers only.
    background: tuple[int, int] | None = None
    # The agent's HELLO post in its home (`n1:<home>:<n>`, ids.NATS_POST), for the console's
    # HELLO thread (#352); None for an older server, before the first HELLO, or a post of
    # another home. A pointer only: the console reads no post through it (#796).
    hello: str | None = None
    # The capabilities the last announce named (names only, the HELLO's `can:`), bounded as
    # text (#352): the agent's own word, like `task`.
    capabilities: str | None = None
    # Since when the agent shows no sign of life (the silence rule, RT-6.6 step 1), epoch seconds
    # of its last sign; None while it is alive and for an older server (#848). Over NATS no
    # status text carries the 💤 `silent`, so a peer reads it here, for the reason of a move.
    silent: int | None = None
    # The agent's own posts in its home of the last 24 hours, and those of the last hour as twelve
    # base-36 digits of five minutes each, oldest first, `z` for 35 or more (postcount.py, #1644);
    # posts without a curve: none in the last hour.
    # None for an older server and while the number is not known for sure; 0 is a number.
    posts: int | None = None
    post_curve: str | None = None
    # The pull request the last announce named (#201), its number only, and the `owner/repo` of
    # the workspace's GitHub remote at that announce: the console builds the one link it shows
    # from these two, never from a URL an agent sends. `pr_repo` None: the number is text only.
    pr: int | None = None
    pr_repo: str | None = None
    # Since when the oldest push waits that no turn or tool call took up (#201, life.untaken_since),
    # epoch seconds, stated only once it has waited UNTAKEN_SHOWN_SEC (the console's "no
    # response"). Beside `silent`, which also holds with nothing waiting and stays the roster's
    # and the crown's. None for an older server.
    untaken: int | None = None
    # "ad-hoc" while the home's pattern `ad-hoc` counts at the agent's host (RT-6.62 step 10), else None.
    pattern: str | None = None
    # "designated" while the home's pattern record in force designates reviewers at the agent's host, "none"
    # while its host is sure there are none, None in doubt or from an older host (RT-6.70 step 8).
    reviewers: str | None = None
    # The reviewer's role its host echoes (RT-6.70 step 6), `review`, as roles.decode_review takes it at the presence
    # message's server time; None without one, for a value refused, an older host, or a decoder given no time (the
    # console's). An `ending` one is over at its `until`: a reader checks that against its clock.
    review: roles.Review | None = None


CARD_PR_MAX = 9_999_999
# owner/repo as GitHub names them: an owner of letters, digits and inner hyphens, 39 at most; a
# repository of letters, digits and `._-`, 100 at most, not `.` or `..`.
PR_REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/(?!\.\.?$)[A-Za-z0-9._-]{1,100}")
CARD_POSTS_MAX = 9999
CARD_CURVE_RE = re.compile(r"[0-9a-z]{12}")
CARD_USAGE_MAX = 80
CARD_CAPABILITIES_MAX = 120  # characters, one line, as the task
CARD_BACKGROUND_MAX = 99
CARD_RELEASE_MAX = 40


def card_text(v: object, limit: int) -> str | None:
    """A card line: control characters out, whitespace collapsed, at most `limit` characters;
    None for no string."""
    if not isinstance(v, str):
        return None
    return " ".join(_CARD_CONTROL.sub(" ", v).split())[:limit].rstrip()


def card_flat(v: object, limit: int) -> str | None:
    """A card text of several lines as the ask's record carries it (and as the record's readers
    check it, _card_field): line breaks kept, control characters out, the spaces of each line
    collapsed, a run of blank lines made one, the ends trimmed, at most `limit` characters;
    None for no string. A console before #1692 drops a record whose text is otherwise."""
    if not isinstance(v, str):
        return None
    lines = (" ".join(_CARD_CONTROL.sub(" ", line).split())
             for line in v.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text[:limit].rstrip()


def card_block(v: object, limit: int) -> str | None:
    """A card text of several lines (an ask's context, recommendation or decision) as its full
    card carries it, and so as it is signed: card_flat's, but the lines of a fenced code block
    stay character for character, tabs, spaces and blank lines included (#1692). In a block a
    control or direction character is still a space, and so is every other space character, one
    for one. A block never closed runs to the end. The ends of the whole text are trimmed; None
    for no string. Applied twice it gives the same (a console encodes what it decoded)."""
    if not isinstance(v, str):
        return None
    text = _keep_blocks(v)
    cut = text[:limit].rstrip()
    # a cut can end a line in the middle and so change what it is: normalised again
    return cut if cut == text else _keep_blocks(cut)


def _fence_of(line: str) -> str:
    """The marker of the code fence `line` opens, '' for none: the console's fenceOf
    (console/web/src/ui/markdown.tsx), which draws what is signed."""
    body = line.lstrip(" ")
    ch = body[:1]
    if len(line) - len(body) > 3 or ch not in ("`", "~"):
        return ""
    info = body.lstrip(ch)
    n = len(body) - len(info)
    return "" if n < 3 or (ch == "`" and "`" in info) else ch * n


def _closes_fence(line: str, fence: str) -> bool:
    """The console's closesFence: the same mark, at least as long, nothing after it."""
    own = _fence_of(line)
    return own.startswith(fence) and not line.lstrip(" ")[len(own):].strip()


def _outside_line(line: str) -> str:
    """A line outside a block: its spaces collapsed. One indented too far to open a block keeps
    four spaces, so that collapsing does not make it open one."""
    flat = " ".join(line.split())
    return "    " + flat if _fence_of(flat) else flat


def _keep_blocks(v: str) -> str:
    out: list[str] = []
    fence = ""
    blank = False  # the line written last is a blank one outside a block
    for raw in v.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _ODD_SPACE.sub(" ", _BLOCK_CONTROL.sub(" ", raw))  # before any fence is looked for
        if fence:
            fence = "" if _closes_fence(line, fence) else fence
        elif not (fence := _fence_of(line)):
            line = _outside_line(line)
            if blank and not line:
                continue
            blank = not line
        else:
            blank = False
        out.append(line)
    text = "\n".join(out).lstrip("\n")
    if _fence_of(text.partition("\n")[0]):
        text = text.lstrip(" ")
    return text.rstrip()


# A repository as an agent names it: a bare name (`bus`) or one owner and one repository
# (`dembaca/ai-agent-bus`), letters, digits and `._-`, at most 64 characters each part and
# 100 in all. No scheme, no host, no path beyond one slash: the field is shown as text,
# never used as a link (#473).
PROJECT_RE = re.compile(r"[A-Za-z0-9._-]{1,64}(?:/[A-Za-z0-9._-]{1,64})?")


def card_project(v: object) -> str | None:
    """A project when it is a bare name or `owner/repo` as PROJECT_RE allows, '' for none
    stated; None for anything else (dropped, never repaired). The agent's own statement,
    like its branch: a session may name a repository without an owner (`bus`), and the
    console groups by what it says."""
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v:
        return ""
    return v if PROJECT_RE.fullmatch(v) and len(v) <= CARD_PROJECT_MAX else None


def card_branch(v: object) -> str | None:
    """A branch name when it is a safe git ref name (BRANCH_RE and git's rules), '' for none
    stated; None for anything else (dropped, never repaired)."""
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v:
        return ""
    if (not BRANCH_RE.fullmatch(v) or ".." in v or "//" in v or "/." in v
            or v.endswith((".lock", "/", "."))):
        return None
    return v


def card_harness(v: object) -> str | None:
    """One of HARNESSES; any other name is "other" (a harness a newer server knows); None for
    no string."""
    if not isinstance(v, str) or not v:
        return None
    return v if v in HARNESSES else "other"


def card_asks(v: object) -> int | None:
    """A non-negative int, capped at CARD_ASKS_MAX; None for anything else."""
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        return None
    return min(v, CARD_ASKS_MAX)


def card_posts(v: object) -> int | None:
    """A non-negative int, capped at CARD_POSTS_MAX; None for anything else."""
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        return None
    return min(v, CARD_POSTS_MAX)


def card_pr(v: object) -> int | None:
    """An int from 1 to CARD_PR_MAX; None for anything else (dropped, never repaired)."""
    if isinstance(v, bool) or not isinstance(v, int):
        return None
    return v if 1 <= v <= CARD_PR_MAX else None


def card_pr_repo(v: object) -> str | None:
    """An `owner/repo` as PR_REPO_RE allows; None for anything else (a URL included)."""
    return v if isinstance(v, str) and PR_REPO_RE.fullmatch(v) else None


def card_curve(v: object) -> str | None:
    """Twelve base-36 digits; None for anything else (dropped, never repaired)."""
    return v if isinstance(v, str) and CARD_CURVE_RE.fullmatch(v) else None


def card_background(v: object) -> tuple[int, int] | None:
    """`{"subagents": n, "jobs": m}` (or the pair) as two ints, each 0 to
    CARD_BACKGROUND_MAX (capped); None for anything else, or when both are 0 (#664)."""
    if isinstance(v, Mapping):
        v = (v.get("subagents"), v.get("jobs"))
    if not isinstance(v, tuple) or len(v) != 2:
        return None
    out = []
    for n in v:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            return None
        out.append(min(n, CARD_BACKGROUND_MAX))
    return None if out == [0, 0] else (out[0], out[1])


def card_epoch(v: object) -> int | None:
    """Epoch seconds as an int from CARD_EPOCH_MIN to CARD_EPOCH_MAX; None for anything else
    (a float, a bool, a string, a time out of that range: dropped, never repaired)."""
    if isinstance(v, bool) or not isinstance(v, int) or not CARD_EPOCH_MIN <= v <= CARD_EPOCH_MAX:
        return None
    return v


def card_hello(v: object) -> str | None:
    """A NATS post id `n1:<channel>:<n>` (ids.NATS_POST); None for anything else (#352)."""
    return v if isinstance(v, str) and ids.NATS_POST.fullmatch(v) else None


CARD_STATES = ("working", "listening", "idle", "bus")


def card_state(v: object) -> str | None:
    """One of CARD_STATES; None for anything else (a word a newer server knows, a non-string)."""
    return v if isinstance(v, str) and v in CARD_STATES else None


# RT-6.62 step 10: the one value a presence's `pattern` takes, stated while the home's pattern `ad-hoc`
# counts at the agent's host (pattern.no_crown), else absent. Never shed: routing reads it.
PATTERN_AD_HOC = "ad-hoc"
# RT-6.70 step 8: the two values a presence's `reviewers` takes (pattern.reviewers_state): "designated" while the
# pattern record in force at the agent's host designates reviewers, "none" while that host is sure there are none;
# absent in doubt (the trust carrier not read to its end, a lost connection) and from an older host, which a reader
# takes as not known, never as none. Never shed, as `pattern`.
REVIEWERS_DESIGNATED = "designated"
REVIEWERS_NONE = "none"
REVIEWERS_STATES = (REVIEWERS_DESIGNATED, REVIEWERS_NONE)


def clean_card(card: PresenceCard) -> PresenceCard:
    """The card with every field bounded (the encoder's and the decoder's rule)."""
    return PresenceCard(harness=card_harness(card.harness), model=card_text(card.model, CARD_MODEL_MAX),
                        task=card_text(card.task, CARD_TASK_MAX), branch=card_branch(card.branch),
                        project=card_project(card.project),
                        asks=card_asks(card.asks), last_post=card_epoch(card.last_post),
                        since=card_epoch(card.since),
                        usage=card_text(card.usage, CARD_USAGE_MAX) or None,
                        release=card_text(card.release, CARD_RELEASE_MAX) or None,
                        state=card_state(card.state), background=card_background(card.background),
                        hello=card_hello(card.hello),
                        capabilities=card_text(card.capabilities, CARD_CAPABILITIES_MAX) or None,
                        silent=card_epoch(card.silent) or None,
                        posts=card_posts(card.posts), post_curve=card_curve(card.post_curve),
                        pr=card_pr(card.pr),
                        pr_repo=card_pr_repo(card.pr_repo) if card_pr(card.pr) else None,
                        untaken=card_epoch(card.untaken) or None,
                        pattern=PATTERN_AD_HOC if card.pattern == PATTERN_AD_HOC else None,
                        reviewers=card.reviewers if card.reviewers in REVIEWERS_STATES else None,
                        review=card.review)


_CARD_KEYS = ("harness", "model", "task", "branch", "asks", "last_post", "usage", "release",
              "state", "project", "since", "background", "hello", "capabilities", "silent", "posts", "post_curve",
              "pr", "pr_repo", "untaken", "pattern", "reviewers")
# What the encoder makes at most, as ASK_BODY_MAX: the stream's 4096 with a margin for headers a
# client library may add. Past it the card's text fields go, least needed first (#352); the
# status, the names, the switches, the counts and the times always stay.
PRESENCE_BODY_MAX = 3840
_CARD_SHED = ("posts", "post_curve", "pr_repo", "pr", "capabilities", "usage", "release", "project", "task", "model", "branch")


async def _adhoc_counts() -> bool:
    """pattern.no_crown for the presence (RT-6.62 step 10), in a thread; in doubt False, never raises."""
    from . import pattern  # here: pattern imports follow, which imports lease and this module

    try:
        return await asyncio.to_thread(pattern.no_crown)
    except Exception as exc:  # noqa: BLE001 — in doubt `coordinator`, never a reason to look offline
        log.info("nats bus: the home's pattern was not read (%s): not stated", type(exc).__name__)
        return False


async def _reviewers_counts() -> str | None:
    """pattern.reviewers_state for the presence (RT-6.70 step 8), in a thread: "designated", "none" when sure, None
    in doubt; never raises."""
    from . import pattern  # here, as in _adhoc_counts

    try:
        return await asyncio.to_thread(pattern.reviewers_state)
    except Exception as exc:  # noqa: BLE001 — in doubt not stated, never a reason to look offline
        log.info("nats bus: the home's reviewers were not read (%s): not stated", type(exc).__name__)
        return None


def _review_stated() -> Mapping[str, Any] | None:
    """reviewhost.stated for the presence (RT-6.70 step 6); None when it fails, never raises."""
    from . import reviewhost  # here: reviewhost imports roles, which imports this module

    try:
        return reviewhost.stated()
    except Exception as exc:  # noqa: BLE001 — a display, never a reason to look offline
        log.info("nats bus: the review role was not read (%s): not stated", type(exc).__name__)
        return None


def home_pattern(card: PresenceCard, att: Attestation | None, home: str) -> str:
    """The pattern an agent's presence states, as a roster or the console shows it for `home` (RT-6.62 step
    10): only where the agent's login record names that home and the home's owner as its own owner, the only
    agents at which a pattern record counts. "" otherwise."""
    if card.pattern is None or att is None or att.home != home or att.home_owner != att.owner_anchor:
        return ""
    return card.pattern if att.home_owner else ""


def crown_despite_adhoc(holder: str, agents: Iterable[str], card_of: Callable[[str], PresenceCard],
                        attestation_of: Callable[[str], Attestation | None], home: str) -> bool:
    """RT-6.62 step 10: `holder`, the crown holder of `home`, is an agent of the home's owner and states no
    pattern while another of `agents` (the home's listening ones) shows `ad-hoc`: an older host's claim."""
    att = attestation_of(holder)
    if att is None or card_of(holder).pattern or att.home != home or att.owner_anchor != att.home_owner:
        return False
    return bool(att.home_owner) and any(home_pattern(card_of(a), attestation_of(a), home) for a in agents)


def presence_gap(agents: int) -> float:
    """The least time between two early presences of one agent (RT-6.37 step 1, #1644), growing with the
    agents on the bus, since each reads every presence: 2 s up to 20 agents, a tenth of a second an agent
    above (10 s with 100), at most the heartbeat's 30 s. So all the agents together send at most ten a second
    from 20 agents up to 300, and beyond that no more than their heartbeats would."""
    return min(HEARTBEAT_SEC, PRESENCE_SOON_SEC * max(1.0, agents / PRESENCE_SOON_AGENTS))


def _pattern_keys(adhoc: bool, reviewers: str | None) -> dict[str, str]:
    """The presence's keys of the pattern record in force (RT-6.62 step 10, RT-6.70 step 8): `pattern` only when
    on, `reviewers` only with one of its two values."""
    keys = {"pattern": PATTERN_AD_HOC} if adhoc else {}
    if reviewers in REVIEWERS_STATES:
        keys["reviewers"] = str(reviewers)
    return keys


def encode_presence(status: str, bot: str = "", bot_name: str = "",
                    card: PresenceCard | None = None, dm: bool = False,
                    shown: Mapping[str, Any] | None = None,
                    dm_lane: bool = False, follows: bool = False, pinned: bool = False,
                    approvals: Mapping[str, Any] | None = None,
                    foreign_requests: Mapping[str, Any] | None = None, person_dm: bool = False,
                    adhoc: bool = False, reviewers: str | None = None,
                    review: Mapping[str, Any] | None = None) -> bytes:
    """The presence body; `bot` is the agent's Mattermost bot id (RT-6.37) and `name` that
    bot's username, the name people and coordinator("who") know the agent by (the operator
    console shows it, ADR-015); each left out when ''. `card`: the HELLO card's data
    (harness, model, task, branch, open asks), the last post's time and the bus's start
    (`since`), bounded by clean_card;
    a field it does not state (None) is left out. `dm`: this session's home runs plan B's
    agent DMs over NATS (piece 3), so a DM addressed to the agent goes over NATS; left out when
    False, which every sender reads as "stay on Mattermost". `shown`: the status the bridge
    shows under the agent's bridge bot (plan B piece 9), bounded by clean_shown; left out when
    None or out of bounds, which the bridge reads as "not mine to show". `dm_lane` (RT-6.36
    step 7): this session reads its DM lane whatever its home's switch says, so a sender that
    has no Mattermost path may DM it over NATS; stated by every MCP server whose NATS bus runs,
    left out when False, which every sender reads as "no lane". `follows` (RT-6.54 step 8):
    this host's follow record counts for the home's crown holder now; `pinned`: this host holds
    a live pin of its owner's key. Booleans only, no key material and nothing of the record;
    each left out when False, which an older reader and the console read as "no". `approvals`
    (RT-6.52 step 13): what approvallevel.stated says, left out on a host without pins; its
    `asks` go first when the body would pass PRESENCE_BODY_MAX, the rest of it never.
    `foreign_requests` (RT-6.52 step 13, RT-6.63): `{"iat": n}` of the record in force, as
    foreignrecord.stated says; left out without one. `person_dm` (RT-6.67 step 9): this host hands a person's
    direct message to its agent as the event `dm`; the bridge carries one only to an agent whose last presence
    says so. Left out when False, and an older bridge ignores the key.
    `adhoc` (RT-6.62 step 10): the home's pattern `ad-hoc` counts at this host, stated as `pattern`
    `"ad-hoc"`; left out otherwise. The agent's own word, and older readers ignore the key.
    `reviewers` (RT-6.70 step 8): what pattern.reviewers_state says at this host, `"designated"` or `"none"`
    when sure; left out in doubt (None), which a reader takes as not known. Older readers ignore the key.
    `review` (RT-6.70 step 6): this agent's review role as reviewhost.stated says it, `{"state": "active"}` or
    `{"state": "ending", "until": …}` (roles.decode_review reads it); left out without a role. Never shed.
    """
    if status not in _STATUSES:
        raise MessageError("unknown status")
    body: dict[str, Any] = {"v": 1, "status": status}
    if bot:
        body["bot"] = bot
    if bot_name:
        body["name"] = bot_name
    body.update({key: True for key, on in (("dm", dm), ("dm_lane", dm_lane), ("follows", follows),
                                           ("pinned", pinned), ("person_dm", person_dm)) if on})
    body.update(_pattern_keys(adhoc, reviewers))
    if review is not None:
        body["review"] = dict(review)
    if approvals is not None:
        body["approvals"] = dict(approvals)
    if foreign_requests is not None:
        body["foreign_requests"] = dict(foreign_requests)
    if card is not None:
        clean = clean_card(card)
        for key in _CARD_KEYS:
            value = getattr(clean, key)
            if value is not None:
                body[key] = ({"subagents": value[0], "jobs": value[1]} if key == "background"
                             else value)
    if shown is not None:
        clean_status = clean_shown(shown)
        if clean_status is not None:
            body["shown"] = clean_status
    return _shed_presence(body)


def _shed_presence(body: dict[str, Any]) -> bytes:
    out = _dumps(body).encode()
    if len(out) > PRESENCE_BODY_MAX and "approvals" in body:  # RT-6.52 step 13: a hint, before any of the card
        body["approvals"] = {k: v for k, v in body["approvals"].items() if k != "asks"}
        out = _dumps(body).encode()
    for key in _CARD_SHED:  # #352: never past the stream's limit, whatever the card holds
        if len(out) <= PRESENCE_BODY_MAX:
            break
        if body.pop(key, None) is not None:
            out = _dumps(body).encode()
    return out


# Plan B piece 9: the emoji a `shown` status may carry, the states' own; never the crown's,
# which the bridge sets by the claims (RT-6.38).
SHOWN_EMOJIS = frozenset(a2a.status_emoji(m) for m in (StatusMark.WORKING, StatusMark.LISTENING,
                                                        StatusMark.IDLE, StatusMark.BUS))
SHOWN_TEXT_MAX = 100  # Mattermost's custom status text


def clean_shown(shown: Mapping[str, Any]) -> dict[str, Any] | None:
    """A `shown` status bounded as the bridge reads it (plan B piece 9): `home` the channel it
    is shown for (the session's home; the bridge shows it only there), `emoji` one of
    SHOWN_EMOJIS, `text` a card line of at most SHOWN_TEXT_MAX characters, `until` its end in
    epoch seconds, `crown` only when True (this session's mirror holds its home's crown).
    None when a field is out of bounds: dropped, never repaired."""
    home, emoji, until = shown.get("home"), shown.get("emoji"), card_epoch(shown.get("until"))
    text = card_text(shown.get("text"), SHOWN_TEXT_MAX)
    if (not isinstance(home, str) or not CHANNEL_RE.fullmatch(home) or emoji not in SHOWN_EMOJIS
            or not text or until is None):
        return None
    out: dict[str, Any] = {"home": home, "emoji": emoji, "text": text, "until": until}
    if shown.get("crown") is True:
        out["crown"] = True
    return out


def decode_presence_card(data: bytes, written: float | None = None) -> PresenceCard:
    """The card's data a presence body states, each field bounded as the encoder bounds it;
    a missing or bad field is None and never drops the message (an older MCP server sends
    none). Self-stated: for display, never for a decision. With `written`, the message's
    server time, also the echo `review` (RT-6.70 step 6, roles.decode_review)."""
    try:
        obj = _obj(data)
    except MessageError:
        return PresenceCard()
    card = clean_card(PresenceCard(**{k: obj.get(k) for k in _CARD_KEYS}))
    if written is None or "review" not in obj:
        return card
    from . import roles  # here: roles imports this module

    got = roles.decode_review(obj["review"], int(written), int(written))
    return card if isinstance(got, roles.Refused) else dataclasses.replace(card, review=got)


def decode_presence(data: bytes) -> str:
    status = _obj(data).get("status")
    if status not in _STATUSES:
        raise MessageError("unknown status")
    return str(status)


def decode_presence_bot(data: bytes) -> str:
    """The bot id of a presence body when it is a Mattermost user id, else ''. A bad
    bot field never drops the message."""
    try:
        bot = _obj(data).get("bot")
    except MessageError:
        return ""
    return bot if isinstance(bot, str) and BOT_RE.fullmatch(bot) else ""


def decode_presence_name(data: bytes) -> str:
    """The bot's username a presence body states when it is a valid username, else ''. The
    agent states it of itself: a label for people, never an identity (the subject's name is).
    A bad name field never drops the message."""
    try:
        name = _obj(data).get("name")
    except MessageError:
        return ""
    return name if isinstance(name, str) and USERNAME_RE.fullmatch(name) else ""


# The machine record's subject token (#1623), where a home's other records carry theirs
# (crown, member, ask); Go consumers.MachineToken.
MACHINE_TOKEN = "machine"


def machine_subject(presence: str, owner: str, name: str) -> str:
    """`<presence>.machine.<owner token>.<agent>`: the record that states on which machine an
    agent runs (#1623). The owner token is pinned as in the presence subject, and the agent
    states the value itself: no right, filter or decision ever follows from it."""
    return f"{presence}.{MACHINE_TOKEN}.{owner_token(owner)}.{name}"


def encode_machine(machine: str | None) -> bytes:
    """The machine record's body (#1623): `{"v":1,"machine":…}`, `null` for an agent that
    states no machine, which removes an earlier one of the same agent. Bounded like every PRESENCE
    body; a name that does not fit is never sent (machine.name_of already bounds it, and a
    name that cannot be shown whole is never cut into another one)."""
    body = _dumps({"v": 1, "machine": machine}).encode()
    if len(body) > PRESENCE_BODY_MAX:
        raise MessageError("a machine name that does not fit the stream")
    return body


def decode_machine(data: bytes) -> str | None:
    """The machine name a machine record states (#1623), "" for the record that states none
    (`null`: the reader drops an earlier one), None when the body is malformed (the view says
    unknown). The agent states it
    of itself: a label for the console, never an identity."""
    try:
        obj = _obj(data)
    except MessageError:
        return None
    if obj.get("v") != 1:
        return None
    if "machine" in obj and obj["machine"] is None:
        return ""
    machine = obj.get("machine")
    return machine_mod.whole(machine) if isinstance(machine, str) else None


def decode_presence_dm(data: bytes) -> bool:
    """Whether a presence body states that the agent's home runs agent DMs over NATS (plan B
    piece 3), True only for a literal `true`: an older MCP server states nothing and a
    malformed body states nothing, and both count as off (a DM to that agent stays on
    Mattermost). Self-stated by the agent's own server, and it decides only DMs to itself
    (ADR-014 phase 5, piece 3: a recipient that states it wrongly misroutes only DMs to it)."""
    try:
        return _obj(data).get("dm") is True
    except MessageError:
        return False


def decode_presence_trust(data: bytes) -> tuple[bool, bool]:
    """(follows, pinned) of a presence body (RT-6.54 step 8), each True only for a literal `true`:
    an older MCP server states neither, and a malformed body states nothing. Self-stated by the
    agent's own server: what a roster and a page show, never a reason to trust or to follow."""
    try:
        obj = _obj(data)
    except MessageError:
        return False, False
    return obj.get("follows") is True, obj.get("pinned") is True


def decode_presence_dm_lane(data: bytes) -> bool:
    """Whether a presence body states that the agent reads its DM lane whatever its home's
    switch says (RT-6.36 step 7), True only for a literal `true`: an older MCP server states
    nothing, and so does a malformed body, and both count as no lane. Self-stated by the
    agent's own server, and it decides only DMs to itself: a sender takes this path only when
    it has no Mattermost path of its own."""
    try:
        return _obj(data).get("dm_lane") is True
    except MessageError:
        return False



def decode_refusal(data: bytes) -> refusals.Refusal:
    """What the relay subject carries since the DM relay went (0.134.0, #1746): the bridge's report of a
    refused post (`v` 2, RT-6.47 step 13). Anything else raises MessageError, whose text never holds the
    content: a forwarded DM of a bridge up to 0.133.0 (`v` 1) is dropped, as any malformed body is."""
    report = _report(data)
    if report is None:
        raise MessageError("not a report of a refused post")
    try:
        return refusals.parse(report)
    except ValueError as exc:
        raise MessageError(str(exc)) from None


def _older_relay(data: bytes) -> bool:
    """Whether the body is a DM a bridge up to 0.133.0 relayed (`v` 1 on the relay subject): no DM goes through the
    bridge since 0.134.0 (#1746), so the log names it as such, not as malformed."""
    try:
        obj = json.loads(data.decode("utf-8")) if len(data) <= MAX_BODY else None
    except (ValueError, RecursionError):
        return False
    return isinstance(obj, dict) and type(obj.get("v")) is int and obj["v"] == 1


def _report(data: bytes) -> dict[str, Any] | None:
    """The body as a `v` 2 object, None for anything else (`_obj` reads `v` 1 only)."""
    if len(data) > MAX_BODY:
        return None
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs)
    except (MessageError, ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) and type(obj.get("v")) is int and obj["v"] == 2 else None


def project_word() -> str:
    """The host's project word of its readable name (#413): `CB_AGENT_PROJECT`
    when the human or the host set it — another word, or empty for none
    (fcae45's decision, n1:ai-agent-bus-dev:6773: a directory named after a
    customer must not show, and the word is readable by every reader of the
    records) — else the workspace's directory name, lower-cased, one word of
    at most 24 characters, "" when nothing usable is left. Names a
    repository, proves nothing."""
    from . import config

    if config.env("CB_AGENT_PROJECT").strip() or "CB_AGENT_PROJECT" in os.environ:
        base = config.env("CB_AGENT_PROJECT").strip().lower()
        if not base:
            return ""
    else:
        from . import session_file

        base = Path(session_file.workspace()[0]).name.lower()
    word = "".join(ch if ch.isalnum() or ch == "-" else "-" for ch in base).strip("-")
    word = re.sub(r"-{2,}", "-", word)[:24].strip("-")
    return word if re.fullmatch(r"[a-z][a-z0-9-]*", word or "?") and word else ""


def link_tag(name: str) -> str:
    """The 16 characters of the hash part of an agent name that the roster status shows
    (RT-6.37); '' for a name shorter than the hash part (NAME_HASH_LEN characters)."""
    return name[-NAME_HASH_LEN:][:16] if len(name) >= NAME_HASH_LEN else ""


@dataclass(frozen=True)
class Attestation:
    """The login service's record of an agent's circle, as it wrote it at the agent's
    credential (`<presence>.attest.<agent>.v1`): anchors are what the service pinned
    (stable), names what they were called at that time. `exp` is server time."""

    owner_anchor: str
    owner_name: str
    trusted: tuple[tuple[str, str], ...]  # (anchor, name)
    cut: bool
    exp: float
    # The hello's home as the login service granted it (RT-6.41, #255): a channel token, or ''
    # when the hello named none or the human is no member of it. None when the record states
    # none at all (an older login service): no word, which a reader must not read as ''.
    home: str | None = None
    # The agent's readable name as the service issued it (#413): counts only from this
    # record, never as a presence states it about itself. None when the record states none
    # (an older service, or nothing fit); a malformed one is ignored, the record stands —
    # it decides nothing of trust, and dropping a whole record over it would un-peer an agent.
    alias: str | None = None
    # The anchor of the granted home's owner (ADR-030 part C, RT-6.41): the login service's word,
    # '' when the record states none (an older service, an ownerless home, a malformed value).
    home_owner: str = ""
    # Whether the granted home is public (RT-6.63 step 4, ADR-045 point 6): the login service's word; True when
    # the record states none or a malformed one, so "Home members" reads as "People I approve" there.
    home_public: bool = True
    # Whether the login service ever kept a key list for the owner (RT-6.41 step 3, #1494): "never" or
    # "listed", '' when the record says neither (an older service, a doubt, any other value).
    owner_key_list: str = ""
    # Whether the agent's people consumers carry people's remarks (#770, RT-6.42 step 8): the login service's word
    # on this login; False when the record states none (an older service, a host that reads none).
    remarks: bool = False


def _person(obj: Any, what: str) -> tuple[str, str]:
    if not isinstance(obj, dict):
        raise MessageError(f"{what} is not an object")
    anchor, name = obj.get("anchor"), obj.get("name")
    if not isinstance(anchor, str) or not OWNER_RE.fullmatch(anchor):
        raise MessageError(f"{what} has a bad anchor")
    if not isinstance(name, str) or not USERNAME_RE.fullmatch(name):
        raise MessageError(f"{what} has a bad name")
    return anchor, name


def _int(obj: dict[str, Any], key: str) -> int:
    v = obj.get(key)
    if isinstance(v, bool) or not isinstance(v, int):
        raise MessageError(f"{key} is not an integer")
    return v


def _attested_alias(obj: dict[str, Any]) -> str | None:
    """#413: the alias counts only in the service's form, and a malformed one is ignored — never
    a reason to drop the record (it decides nothing of trust)."""
    raw = obj.get("alias")
    if isinstance(raw, str) and _ALIAS_RE.fullmatch(raw) and "-" in raw:  # #523's read, 6: no bare reserved or name form
        return raw
    return None


def _attested_home_owner(obj: dict[str, Any]) -> str:
    """ADR-030 part C: the anchor of the home's owner, '' when absent or malformed (like the alias,
    it decides no trust of the record's own)."""
    raw = obj.get("home_owner")
    return raw if isinstance(raw, str) and OWNER_RE.fullmatch(raw) else ""


def _attested_home_public(obj: dict[str, Any]) -> bool:
    """RT-6.63 step 4: `home_public`, public unless the record says false (absent or malformed: public)."""
    return obj.get("home_public") is not False


def _attested_key_list(obj: dict[str, Any]) -> str:
    """#1494: `owner_key_list`, only its two known words; anything else says nothing."""
    raw = obj.get("owner_key_list")
    return raw if isinstance(raw, str) and raw in ("never", "listed") else ""


def _utc(at: float) -> str:
    return f"{datetime.fromtimestamp(at, timezone.utc):%Y-%m-%d %H:%M:%S} UTC"


def decode_attestation(data: bytes, agent: str) -> Attestation:
    """Strict: anything that is not a well-formed v1 attestation of `agent` raises MessageError."""
    obj = _obj(data)  # refuses any `v` but 1, as for every message
    if obj.get("agent") != agent:
        raise MessageError("attestation of another agent")
    owner = _person(obj.get("owner"), "owner")
    trusted = obj.get("trusted")
    if not isinstance(trusted, list) or len(trusted) > MAX_TRUSTED:
        raise MessageError("trusted is not a list of at most 32")
    cut = obj.get("cut")
    if not isinstance(cut, bool):
        raise MessageError("cut is not a boolean")
    home: str | None = None
    if "home" in obj:  # absent: an older login service states none, which is not "no home"
        home = obj["home"]
        if not isinstance(home, str) or (home and not CHANNEL_RE.fullmatch(home)):
            raise MessageError("home is no channel name")
    _int(obj, "iat")
    return Attestation(owner_anchor=owner[0], owner_name=owner[1],
                       trusted=tuple(_person(t, "a trusted entry") for t in trusted),
                       cut=cut, exp=float(_int(obj, "exp")), home=home, alias=_attested_alias(obj),
                       home_owner=_attested_home_owner(obj), home_public=_attested_home_public(obj),
                       owner_key_list=_attested_key_list(obj), remarks=obj.get("remarks") is True)


# An agent's readable name as the service issues it (#413): lower-case, a
# letter first, at most 32 characters — always with a hyphen (the owner and
# the short part), so it can never read as a 25-character NATS name.
_ALIAS_RE = re.compile(r"[a-z][a-z0-9._-]{1,31}")


def decode_notice(data: bytes) -> Notice:
    """Strict: anything that is not a well-formed v1 notice raises MessageError."""
    obj = _obj(data)
    if _int(obj, "v") != 1:
        raise MessageError("v is not 1")
    kind = obj.get("kind")
    if kind not in NOTICE_KINDS:
        raise MessageError("kind is not session or host_key")
    verdict = obj.get("verdict")
    if verdict not in NOTICE_VERDICTS:
        raise MessageError("verdict is not moved or copied")
    sid = obj.get("sid")
    if not isinstance(sid, str) or not NOTICE_ID_RE.fullmatch(sid):
        raise MessageError("sid is not a session id or host key")
    network = obj.get("network")
    if not isinstance(network, str) or not NETWORK_RE.fullmatch(network):
        raise MessageError("network is not a network prefix")
    agent = obj.get("agent", "")
    if not isinstance(agent, str) or (agent and not agent_ok(agent)):
        raise MessageError("agent is not an agent name")
    iat, exp = _int(obj, "iat"), _int(obj, "exp")
    if exp <= iat:
        raise MessageError("exp is not after iat")
    return Notice(kind=kind, verdict=verdict, sid=sid, network=network, agent=agent,
                  iat=float(iat), exp=float(exp))


def normalise_trusted(names: Iterable[str]) -> tuple[tuple[str, ...], bool]:
    """The hello's trusted names and whether the list was cut: a leading "@" dropped, lower
    case, only valid usernames, each once, at most MAX_TRUSTED. cut: an invalid name was
    dropped or the list truncated (a repeat or a blank is no loss)."""
    out: dict[str, None] = {}
    cut = False
    for n in names:
        n = n.strip().lstrip("@").lower()
        if USERNAME_RE.fullmatch(n):
            out.setdefault(n)
        elif n:
            cut = True
    return tuple(out)[:MAX_TRUSTED], cut or len(out) > MAX_TRUSTED


# --- the open asks, one record per agent (RT-6.43 step 5, ADR-015 addition of 2026-11-25) -----
# `<presence>.ask.<home>.<name>` in PRESENCE: the asking agent's open asks, for the operator
# console (the agents of its channels read the ask state record beside it, askstate.py, #1295). A title, and since the owner's decision of 2026-11-28 (ask 9s1x3af91fnp9bzbgwefpeer5c)
# optionally the ask's card; bounded so that no agent can stretch it. The console server
# hands the card only to the asked human and the people the asking agent trusts.
ASK_MAX = 20  # asks in one record; the rest is counted in `more`
ASK_TITLE_MAX = 200  # characters
ASK_RECORD_MAX = 4096  # bytes, the whole record: what a reader accepts (protocol.md)
# What the encoder makes at most: the PRESENCE stream's max_msg_size (4096) counts headers
# too; this bus sends none, the margin keeps a record valid if a client library adds one.
ASK_BODY_MAX = 3840
ASK_VALID_SEC = 1800  # `exp` - `iat`: a record not renewed runs out after 30 min
ASK_RENEW_SEC = 600.0  # renewed this often, an empty record too: it states the home (#367)
ASK_KINDS = ("approval", "question")
# The ask's card, each part optional and sent only when the ask has it (protocol.md).
# Bounded so that one ask with a full card fits a record (about 3.5 KB in ASCII); a record
# that would not fit drops the newest ask's largest text, one at a time, then its answers, then
# the newest asks (encode_ask_record).
ASK_CONTEXT_MAX = 900  # characters, line breaks kept
ASK_RECOMMENDATION_MAX = 900  # characters, line breaks kept
ASK_DECISION_MAX = 400  # characters, line breaks kept: what a yes approves
ASK_WHERE_MAX = 200  # characters, one line
ASK_ANSWER_MAX = 120  # characters of one answer, one line; an ask offers two to four
ASK_TEXTS = (("context", ASK_CONTEXT_MAX), ("recommendation", ASK_RECOMMENDATION_MAX),
             ("decision", ASK_DECISION_MAX))
# The asked human's anchor in subject form (owner_token's encoding: "." as "~"); "-": none.
HUMAN_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9~_-]{0,63}")
_ASK_RECORD_KEYS = frozenset({"v", "asks", "more", "iat", "exp"})
_ASK_KEYS = frozenset({"mm", "kind", "human", "title", "asked", "answered"})
# Optional, sent only when the ask has them (a reader before this change refuses a record
# with an unknown key, so an ask without a card keeps the old shape).
_ASK_CARD_KEYS = frozenset({"context", "recommendation", "decision", "where", "answers", "chosen", "cut"})


@dataclass(frozen=True)
class OpenAsk:
    """One open ask as the record carries it: `mm` the ask's post id (its Mattermost id, or for
    an ask over NATS, plan B piece 6, its NATS id `n1:<home>:<n>`, #380), `human` the
    asked human's anchor in subject form or NO_OWNER (in what the MCP server hands the bus:
    the asked human's username, which the bus maps through its attestation), `asked` server
    time in Unix seconds, `answered` a trusted human's first answer was seen. The card, ""
    or () for none: `context`, `recommendation` and `decision` (the wording a yes approves)
    as plain text with line breaks, `where` one line, `answers` the ask's own answers in the
    order it was posted with (two to four), `chosen` the one a trusted human's reaction
    picked ("" for a reply or none yet). `cut`: the record does not carry the ask's whole
    wording (a part over its bound, or shed to fit): no answer from the operator console
    counts for it (RT-6.11 step 8), the console points to the chat."""

    mm: str
    kind: str
    human: str
    title: str
    asked: int
    answered: bool = False
    context: str = ""
    recommendation: str = ""
    decision: str = ""
    where: str = ""
    answers: tuple[str, ...] = ()
    chosen: str = ""
    # #667 part 2: the session's own ask holds its whole wording (written by 0.113.0 or later);
    # only then is there a full card to publish and a v2 hash to take. Never in a record.
    full: bool = True
    cut: bool = False
    # ADR-021, #1108 (RT-6.11): the class and typed action the asking server set; "" for an ask
    # of a server before 0.125.0 (unclassed: its card stays v2). Never in the ask record.
    cls: str = ""
    action: str = ""
    object: str = ""
    scope: str = ""
    lapsed: bool = False  # RT-6.11: no answer to it counts, so the ask record leaves it out; never in a record


@dataclass(frozen=True)
class AskRecord:
    asks: tuple[OpenAsk, ...]
    more: int
    iat: int
    exp: int


def _ask_obj(a: OpenAsk) -> dict[str, Any]:
    obj: dict[str, Any] = {"mm": a.mm, "kind": a.kind, "human": a.human, "title": a.title,
                           "asked": a.asked, "answered": a.answered}
    for key, _limit in ASK_TEXTS:
        if getattr(a, key):
            obj[key] = getattr(a, key)
    if a.where:
        obj["where"] = a.where
    if a.answers:
        obj["answers"] = list(a.answers)
        if a.chosen:
            obj["chosen"] = a.chosen
    if a.cut:
        obj["cut"] = True
    return obj


def _clean_answers(answers: Iterable[str], chosen: str) -> tuple[tuple[str, ...], str]:
    """The answers a record may carry: two to four non-empty one-line texts, each cut to
    ASK_ANSWER_MAX; otherwise none (and then no chosen). `chosen` must be one of them."""
    cut = tuple(card_text(a, ASK_ANSWER_MAX) or "" for a in answers)
    if not 2 <= len(cut) <= 4 or not all(cut):
        return (), ""
    pick = card_text(chosen, ASK_ANSWER_MAX) or ""
    return cut, pick if pick in cut else ""


def _shed_card(kept: list[OpenAsk]) -> bool:
    """One step of making a record fit: the newest ask with a text loses its largest one as it
    is encoded (non-ASCII escapes to up to six bytes a character, so the biggest in characters
    is not always the biggest on the wire), marked `cut`; else the newest ask's answers go.
    False when no ask carries a card any more (#308: one text at a time, not all four)."""
    for i in reversed(range(len(kept))):
        a = kept[i]
        texts = {k: v for k in ("context", "recommendation", "decision", "where") if (v := getattr(a, k))}
        if texts:
            biggest = max(texts, key=lambda k: len(_dumps(texts[k])))
            kept[i] = replace(a, cut=True, **cast(Any, {biggest: ""}))
            return True
    for i in reversed(range(len(kept))):
        if kept[i].answers:
            kept[i] = replace(kept[i], answers=(), chosen="", cut=True)
            return True
    return False


_UNBOUNDED = 10**9  # a bound no text reaches: normalised, never cut


def card_cut(a: OpenAsk) -> bool:
    """Whether the record's bounds cut the ask's wording (RT-6.11 step 8): a title, context,
    recommendation, decision, where or answer longer than its bound once normalised the same
    way (spaces collapsed, ends trimmed: that changes no word), a code block whose spacing the
    record does not keep (#1692), or answers the record cannot carry at all. A console showing such an ask showed less than the chat. The ask for a held foreign request is
    always one: its mark, with the request's text, stands only in the full card (RT-6.63 step 6)."""
    if foreignmark.shown_context(a.context, a.scope) != a.context:
        return True
    texts = ((a.title, ASK_TITLE_MAX, card_text), (a.context, ASK_CONTEXT_MAX, card_flat),
             (a.recommendation, ASK_RECOMMENDATION_MAX, card_flat),
             (a.decision, ASK_DECISION_MAX, card_flat), (a.where, ASK_WHERE_MAX, card_text),
             *((x, ASK_ANSWER_MAX, card_text) for x in a.answers))
    if any(norm(v, _UNBOUNDED) != norm(v, limit) for v, limit, norm in texts):
        return True
    # a code block the record collapsed stands as written only in the full card (#1692)
    if any(card_block(v, _UNBOUNDED) != card_flat(v, _UNBOUNDED)
           for v in (a.context, a.recommendation, a.decision)):
        return True
    return bool(a.answers) and not _clean_answers(a.answers, a.chosen)[0]


def clean_ask(a: OpenAsk) -> OpenAsk:
    """One ask as the record carries it: every part cut to its bound and normalised (the
    encoder's, and the card hash's, so both read the same card), `cut` set when that cut its
    wording (card_cut)."""
    answers, chosen = _clean_answers(a.answers, a.chosen)
    return OpenAsk(
        mm=a.mm, kind=a.kind if a.kind in ASK_KINDS else "approval",
        human=a.human if a.human == NO_OWNER or HUMAN_TOKEN_RE.fullmatch(a.human or "") else NO_OWNER,
        title=card_text(a.title, ASK_TITLE_MAX) or "",
        asked=max(0, int(a.asked)), answered=bool(a.answered),
        # the mark's line of a held foreign request (ADR-045) only in the full card, never in the record
        context=card_flat(foreignmark.shown_context(a.context, a.scope), ASK_CONTEXT_MAX) or "",
        recommendation=card_flat(a.recommendation, ASK_RECOMMENDATION_MAX) or "",
        decision=card_flat(a.decision, ASK_DECISION_MAX) or "",
        where=card_text(a.where, ASK_WHERE_MAX) or "", answers=answers, chosen=chosen,
        cut=bool(a.cut) or card_cut(a))


def ask_card_bytes(a: OpenAsk) -> bytes:
    """The canonical bytes of an ask's card (RT-6.11 step 8, protocol.md), which a console
    answer's `card` hashes: the ask's id and its whole wording as the record carries them
    (clean_ask), as JSON with sorted keys, no spaces, UTF-8 (no \\u escapes but those JSON
    needs), exactly these keys, an absent part as "" or []: `v` (1), `mm` (the ask's id),
    `kind`, `title`, `asked`, `context`, `recommendation`, `decision`, `where`, `answers`.
    Left out: `human` (its form differs between the session and the record), `answered` and
    `chosen` (the ask's state, not its wording) and `cut` (no answer counts for a cut ask).
    The id binds the answer to this ask: the same wording under another id, a new ask after
    resolve_ask among them, hashes otherwise."""
    c = clean_ask(a)
    obj = {"v": 1, "mm": c.mm, "kind": c.kind, "title": c.title, "asked": c.asked,
           "context": c.context, "recommendation": c.recommendation, "decision": c.decision,
           "where": c.where, "answers": list(c.answers)}
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def ask_card_sha256(a: OpenAsk) -> str:
    """The hash a console answer carries in `card`: SHA-256 of ask_card_bytes, 64 lower-case
    hex characters. The console hashes the ask it decoded from the record, the asking session
    its own ask, with this one function (RT-6.11 step 8)."""
    return hashlib.sha256(ask_card_bytes(a)).hexdigest()


# #667 part 2: an ask's whole wording, beside its record's cut one. The texts together hold at
# most ASK_CARD_TEXT_MAX characters (the bridge's MaxCard), the encoded card at most
# ASK_CARD_MAX_BYTES (the ASKCARDS stream's message bound, services/auth).
ASK_CARD_TEXT_MAX = 16_000
ASK_CARD_MAX_BYTES = 20_480
CARD_RETRY_SEC = 600  # a refused card publish is tried again after ten minutes
MACHINE_RENEW_SEC = 3600.0  # the machine record is sent again once an hour (#1623): the name never changes
CARD_AGAIN_SEC = 60.0  # each card goes out once more this long after its first send (#1767)
_SEQ_RE = re.compile(r"[0-9]{1,18}")  # a NATS ask's sequence: ASCII digits (isdigit takes ²)


def ask_card_v2(a: OpenAsk) -> dict[str, Any]:
    """The full card of an ask (#667 part 2, RT-6.11 step 8): ask_card_bytes' ten keys with
    `v` 2, every text normalised as the record normalises it (card_text) but never cut, context,
    recommendation and decision with their code blocks as written (card_block, #1692), the answers by the record's own rule (two to four, each at most ASK_ANSWER_MAX)."""
    answers, _chosen = _clean_answers(a.answers, "")
    return {"v": 2, "mm": a.mm, "kind": a.kind if a.kind in ASK_KINDS else "approval",
            "title": card_text(a.title, _UNBOUNDED) or "", "asked": max(0, int(a.asked)),
            "context": card_block(a.context, _UNBOUNDED) or "",
            "recommendation": card_block(a.recommendation, _UNBOUNDED) or "",
            "decision": card_block(a.decision, _UNBOUNDED) or "",
            "where": card_text(a.where, _UNBOUNDED) or "", "answers": list(answers)}


def ask_card_v3(a: OpenAsk) -> dict[str, Any]:
    """The card of a classed ask (ADR-021 point 3, ADR-022 point 3; #1108): ask_card_v2's ten keys
    with `v` 3 and four more: `class`, `action` (a word of the class's list, "" for `approach`),
    `object` and `scope` (one line each, at most askclass.TEXT_MAX characters, normalised as
    `where`). The class stands here once; a console reads it from nowhere else. A NatsBusError for
    a class or an action that is none of ADR-021's, so no card is made for it."""
    from . import askclass

    try:
        askclass.check(a.cls, a.action)
    except askclass.ClassError as exc:
        raise NatsBusError(f"an ask's class: {exc}") from None
    card = ask_card_v2(a)
    card["v"] = 3
    card.update({"class": a.cls, "action": a.action,
                 "object": card_text(a.object, askclass.TEXT_MAX) or "",
                 "scope": card_text(a.scope, askclass.TEXT_MAX) or ""})
    return card


def ask_card_bytes_v3(a: OpenAsk) -> bytes:
    """The canonical bytes of a classed ask's card (ask_card_v3), as ask_card_bytes_v2's."""
    return json.dumps(ask_card_v3(a), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def ask_card_sha256_v3(a: OpenAsk) -> str:
    """The hash a signed approval carries in `card` (ADR-022 point 3): SHA-256 of ask_card_bytes_v3,
    64 lower-case hex characters."""
    return hashlib.sha256(ask_card_bytes_v3(a)).hexdigest()


def card_whole(a: OpenAsk) -> bool:
    """Whether an ask's full card holds its whole wording (#667 part 2's reread): written by a
    release that keeps it (OpenAsk.full), and every answer kept whole by the record's rule (an
    ask asked before 0.113.0 could carry a longer answer, which the card would cut)."""
    kept = list(_clean_answers(a.answers, "")[0])
    return a.full and kept == [card_text(x, _UNBOUNDED) or "" for x in a.answers]


def ask_card_bytes_v2(a: OpenAsk) -> bytes:
    """The canonical bytes of an ask's full card: ask_card_v2 as JSON with sorted keys, no
    spaces, UTF-8, exactly as ask_card_bytes. They are also the body published on ASKCARDS
    (encode_ask_card), so a console hashes what it decoded the same way."""
    return json.dumps(ask_card_v2(a), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def ask_card_sha256_v2(a: OpenAsk) -> str:
    """The hash a console answer carries in `card` for an ask whose full card it showed (#667
    part 2): SHA-256 of ask_card_bytes_v2, 64 lower-case hex characters. Unlike v1 it covers
    the whole wording, so a `cut` ask is answerable by it: a yes approves exactly what the
    asking session asked."""
    return hashlib.sha256(ask_card_bytes_v2(a)).hexdigest()


def ask_card_text_len(a: OpenAsk) -> int:
    """The characters of an ask's full card's texts together (the bound ASK_CARD_TEXT_MAX)."""
    c = ask_card_v2(a)
    return sum(len(c[k]) for k in ("title", "context", "recommendation", "decision", "where")) + \
        sum(len(x) for x in c["answers"])


def encode_ask_card(a: OpenAsk) -> bytes:
    """The body an asking session publishes on `<askcards>.<home>.<agent>.<seq>` (#667 part 2):
    ask_card_bytes_v2. A NatsBusError when it is longer than ASK_CARD_MAX_BYTES."""
    body = ask_card_bytes_v3(a) if a.cls else ask_card_bytes_v2(a)  # a classed ask has the card v3
    if len(body) > ASK_CARD_MAX_BYTES:
        raise NatsBusError(f"an ask's card is {len(body)} bytes, over {ASK_CARD_MAX_BYTES}")
    return body


def record_cuts(body: bytes) -> frozenset[str]:
    """The ids of the asks an ask record the encoder made marks `cut`; none for anything else."""
    try:
        return frozenset(a["mm"] for a in json.loads(body)["asks"] if a.get("cut") is True)
    except (ValueError, KeyError, TypeError, AttributeError):
        return frozenset()


def ask_id_ok(value: object, home: str | None = None) -> bool:
    """An ask's id as the record carries it (RT-6.43 step 5): its Mattermost post id (26 of
    [a-z0-9]), or for an ask over NATS (plan B piece 6, RT-6.11 step 7) its NATS post id
    `n1:<channel>:<n>` (ids.NATS_POST, never a direct message's), whose channel must be
    `home`, the record's own home, when that is given (#380)."""
    if not isinstance(value, str):
        return False
    if BOT_RE.fullmatch(value):
        return True
    m = ids.NATS_POST.fullmatch(value)
    return m is not None and (home is None or m["channel"] == home)


def encode_ask_record(asks: Iterable[OpenAsk], iat: int, more: int = 0, *,
                      home: str | None = None) -> bytes:
    """The ask record (protocol.md): the open asks oldest first, at most ASK_MAX, each title
    cut to one line of ASK_TITLE_MAX characters, the whole within ASK_BODY_MAX bytes; the
    newest that do not fit are counted in `more`, as is an ask with a malformed id (neither a
    Mattermost id nor a NATS post id of `home`, ask_id_ok) or a repeated one. A `human` off HUMAN_TOKEN_RE goes as NO_OWNER, an unknown kind as approval.
    The card is cut to its bounds (ASK_TEXTS, ASK_WHERE_MAX, _clean_answers); when the record
    would be too big, the newest ask loses its largest text as encoded, then the next, until it
    fits (each marked `cut`), then answers, and only then the newest asks themselves: every ask
    keeps its title before any keeps its card."""
    seen: set[str] = set()
    clean: list[OpenAsk] = []
    for a in asks:
        if not ask_id_ok(a.mm, home) or a.mm in seen:
            more += 1
            continue
        seen.add(a.mm)
        clean.append(clean_ask(a))
    clean.sort(key=lambda a: a.asked)
    kept, more = clean[:ASK_MAX], more + max(0, len(clean) - ASK_MAX)
    iat = int(iat)
    while True:
        body = _dumps({"v": 1, "asks": [_ask_obj(a) for a in kept], "more": more,
                       "iat": iat, "exp": iat + ASK_VALID_SEC}).encode()
        if len(body) <= ASK_BODY_MAX or not kept:
            return body
        if not _shed_card(kept):
            kept.pop()  # the newest goes first
            more += 1


def _nonneg(v: object, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise MessageError(f"{what} is not a non-negative integer")
    return v


def decode_ask_record(data: bytes, *, home: str | None = None) -> AskRecord:
    """Strict: a record that is not format v1 within ASK_RECORD_MAX bytes, with an unknown,
    missing or duplicate key, more than ASK_MAX asks, a title over ASK_TITLE_MAX characters,
    a `human` that is neither NO_OWNER nor an anchor in subject form, or a malformed or
    repeated `mm` (a Mattermost id, or a NATS post id of `home`, the record's subject's
    home, ask_id_ok; without a `home` it fails closed and takes no NATS id), a card part off its type or bound or with a control or direction character
    (the line break only in the texts), a `chosen` that is none of the two to four `answers`,
    a `cut` that is not `true`, or an `exp` not after `iat` or more than ASK_VALID_SEC after it raises
    MessageError (dropped whole; the text carries none of it)."""
    if len(data) > ASK_RECORD_MAX:
        raise MessageError("ask record too big")
    obj = _obj(data)
    if set(obj) != _ASK_RECORD_KEYS:
        raise MessageError("ask record keys")
    raw = obj["asks"]
    if not isinstance(raw, list) or len(raw) > ASK_MAX:
        raise MessageError("ask record list")
    iat, exp = _nonneg(obj["iat"], "iat"), _nonneg(obj["exp"], "exp")
    if not iat < exp <= iat + ASK_VALID_SEC:
        raise MessageError("ask record validity")
    out: list[OpenAsk] = []
    seen: set[str] = set()
    for a in raw:
        if not isinstance(a, dict) or not _ASK_KEYS <= set(a) <= _ASK_KEYS | _ASK_CARD_KEYS:
            raise MessageError("ask keys")
        mm, kind, human, title, answered = a["mm"], a["kind"], a["human"], a["title"], a["answered"]
        if not (ask_id_ok(mm, home) if home is not None else isinstance(mm, str) and BOT_RE.fullmatch(mm)) \
                or mm in seen:
            raise MessageError("ask id")
        seen.add(mm)
        if kind not in ASK_KINDS:
            raise MessageError("ask kind")
        if not isinstance(human, str) or not (human == NO_OWNER or HUMAN_TOKEN_RE.fullmatch(human)):
            raise MessageError("ask human")
        if not isinstance(title, str) or len(title) > ASK_TITLE_MAX:
            raise MessageError("ask title")
        if not isinstance(answered, bool):
            raise MessageError("ask answered")
        context, recommendation, decision = (_card_field(a, key, limit, lines=True)
                                             for key, limit in ASK_TEXTS)
        where = _card_field(a, "where", ASK_WHERE_MAX, lines=False)
        answers, chosen, cut = _ask_answers(a)
        out.append(OpenAsk(mm=mm, kind=kind, human=human, title=title,
                           asked=_nonneg(a["asked"], "asked"), answered=answered,
                           context=context, recommendation=recommendation, decision=decision,
                           where=where, answers=tuple(answers), chosen=chosen, cut=cut))
    return AskRecord(asks=tuple(out), more=_nonneg(obj["more"], "more"), iat=iat, exp=exp)


def _ask_answers(a: dict[str, Any]) -> tuple[list[str], str, bool]:
    """An ask's `answers`, `chosen` and `cut` as decode_ask_record takes them: two to four
    one-line answers as the encoder leaves them, `chosen` one of them, `cut` only `true`;
    anything else raises MessageError."""
    answers = a.get("answers", [])
    if "answers" in a and (not isinstance(answers, list) or not 2 <= len(answers) <= 4
                           or not all(_card_line(x, ASK_ANSWER_MAX) and x == card_text(x, ASK_ANSWER_MAX)
                                      for x in answers)):
        raise MessageError("ask answers")
    chosen = a.get("chosen", "")
    if "chosen" in a and (not isinstance(chosen, str) or chosen not in answers):
        raise MessageError("ask chosen")
    if "cut" in a and a["cut"] is not True:
        raise MessageError("ask cut")
    return answers, chosen, "cut" in a


def _card_line(v: object, limit: int) -> bool:
    return isinstance(v, str) and 0 < len(v) <= limit and not _CARD_CONTROL.search(v)


def _card_field(a: dict[str, Any], key: str, limit: int, *, lines: bool) -> str:
    """An optional card text of an ask: absent is "", present must be a non-empty string
    within `limit` characters with no control or direction character (`lines`: but the line
    break) and as the encoder's normalising leaves it; anything else drops the record."""
    if key not in a:
        return ""
    v = a[key]
    if not _card_line(v.replace("\n", " ") if lines and isinstance(v, str) else v, limit):
        raise MessageError(f"ask {key}")
    if v != (card_flat if lines else card_text)(v, limit):
        raise MessageError(f"ask {key}")
    return str(v)


def encode_claim(take: bool = False, to: str = "", since: float = 0.0) -> bytes:
    """A crown claim or membership (RT-6.38): `{"v":1}`, with `"take": true` for a pending take,
    `"to"` for the agent a holder's re-claim hands the crown to (step 12) and `"since"` (the
    server time of the claim whose place it keeps) for a renewal, which keeps its place in the
    claim order (step 1). Older agents read any object and ignore all three."""
    body: dict[str, Any] = {"v": 1}
    if since > 0.0:
        body["since"] = round(since, 3)
    if take:
        body["take"] = True
    if to:
        if not agent_ok(to):
            raise ValueError("invalid agent name")
        body["to"] = to
    return _dumps(body).encode()


WITHDRAWN = "withdrawn"  # a crown claim's withdrawal: this JSON text, a string, no object (RT-6.38 step 1, #1573)


def encode_withdrawal() -> bytes:
    """The withdrawal of a crown claim (RT-6.38 step 1, #1573): the JSON text `"withdrawn"` on the
    claim's own subject. A reader before 0.133.0 takes no JSON object for a claim and drops it
    (`_obj`: "body is not an object"), so there the old claim counts on until it ages out."""
    return _dumps(WITHDRAWN).encode()


def is_withdrawal(data: bytes) -> bool:
    """Whether a crown subject's body is a withdrawal (RT-6.38 step 1, #1573). An empty body or any
    other text is none: decode_claim then raises, so an empty body (a stray JetStream status reply)
    stays an error, as the strict decoders demand (RT-6.42 step 10)."""
    if not data or len(data) > 64:
        return False
    try:
        return bool(json.loads(data.decode("utf-8")) == WITHDRAWN)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False


def withdrawn_before(mark: tuple[float, int] | None, at: float, seq: int, since: float) -> bool:
    """Whether a claim at server time `at`, stream sequence `seq`, renewing `since` (0.0: a plain
    claim), counts for nothing after a withdrawal of the same agent seen at `mark` (server time,
    sequence; None: none in view): it is not newer than the withdrawal, or it is a renewal of a claim
    from before it (RT-6.38 step 1, #1573: the one rule of NatsBus, the console and the bridge)."""
    if mark is None:
        return False
    return (at, seq) <= mark or 0.0 < since <= mark[0]


def decode_claim(data: bytes) -> tuple[bool, str]:
    """(take, to) of a claim (RT-6.38 step 12). A body that is no JSON object raises; a `take`
    that is not `true` or a `to` that is no agent's name reads as absent, never as an error:
    the claim still counts, or the claim order would differ from an older agent's."""
    obj = _obj(data)
    to = obj.get("to")
    return obj.get("take") is True, to if isinstance(to, str) and agent_ok(to) else ""


def renewal_place(since: float, at: float, kept: float | None) -> float | None:
    """The place a renewal claim keeps in the claim order (RT-6.38 step 1, #1416: the one rule of
    NatsBus._on_renewal, the console's fleet view and the bridge's presence.Claims): `since` is the
    renewal's (0.0: a plain claim), `at` its server time, `kept` the place of the agent's claim in
    view (None: none). The place is `kept`, else `since`; None (a plain claim) when it is more than
    RENEW_SINCE_MAX_SEC before `at` or after it, or, with no claim in view, when `since` is younger
    than RENEW_MIN_AGE_SEC."""
    if since <= 0.0:
        return None
    place = since if kept is None else kept
    if at - place > RENEW_SINCE_MAX_SEC or place > at:
        return None
    if kept is None and at - since < RENEW_MIN_AGE_SEC:
        return None
    return place


def decode_claim_since(data: bytes) -> float:
    """The `since` of a renewal claim (RT-6.38 step 1): 0.0 for a plain claim, and for a value
    that is no finite positive number, which counts as absent like a bad `take` or `to`."""
    since = _obj(data).get("since")
    if isinstance(since, bool) or not isinstance(since, (int, float)):
        return 0.0
    return float(since) if 0.0 < since < 1e12 else 0.0


# --- people over NATS (RT-6.42) ------------------------------------------------------
# The central bridge publishes a person's post or reaction in a bound Mattermost channel
# on `<bus>.hu.<channel>.<anchor>`; the anchor (the subject's last token, "." as "~") is
# the person, UNBOUND an account bound to nobody. The login service writes one record per
# person (`<presence>.anchor.<anchor>.v1`, ADR-032 point 4), the bridge its signal per
# channel (`<presence>.bridge.<channel>.v1`). Every decoder here is strict:
# format v1 with exactly its fields, no unknown or duplicate key; an empty message is no
# JSON and refused (a JetStream answer routed onto one of these subjects, ADR-016 step 2).

UNBOUND = "-"  # the sender token of an account bound to nobody: never an anchor (OWNER_RE)
PEOPLE_TEXT_MAX = 16000  # the bridge cuts a person's text there (characters)
SIGNAL_MAX_SEC = 180.0  # a bridge signal counts at most this long after it was published
ACCOUNT_MAX_SEC = 900.0  # a person's record's approver flag at most this long after its write
_PEOPLE_KEYS = {
    "post": ({"v", "kind", "text", "name", "mm"}, {"mm_root", "root", "files", "cut"}),
    "reaction": ({"v", "kind", "emoji", "name", "mm"}, {"ref"}),
    "unreaction": ({"v", "kind", "emoji", "name", "mm"}, {"ref"}),
}
# ADR-032 point 4 (#842): the login service's record of a person for the hosts, without `sub`,
# LDAP id or any Mattermost id (`<presence>.anchor.<anchor token>.v1`).
_ANCHOR_KEYS = {"v", "anchor", "approver", "token_iat", "iat", "exp"}
_BRIDGE_KEYS = {"v", "home", "people", "iat", "exp"}
# The bridge's bot prefix (RT-6.36 step 4): set while it posts each agent's copies under the
# agent's own bot, `<bot_prefix><NATS agent name>`; a Mattermost username's first part.
BOT_PREFIX_RE = re.compile(r"[a-z][a-z0-9._-]{0,31}")


@dataclass(frozen=True)
class PersonMessage:
    """A person's post, reaction or unreaction as the bridge carried it (format v1). The
    person is not part of it: it is the subject's last token. `name` is for display only."""

    kind: str  # "post" | "reaction" | "unreaction"
    mm: str  # the Mattermost post id: the person's post, or the post reacted to
    name: str
    text: str = ""
    mm_root: str | None = None  # post: the Mattermost id of the thread's root
    root: int | None = None  # post: the root's stream sequence, when it is on NATS
    # post: the Mattermost ids of its files (plan B piece 15, at most MAX_FILES distinct
    # ones) while the bridge carries them; empty with the count below.
    files: tuple[str, ...] = ()
    file_count: int = 0  # post: how many files it holds, from a body that names only the count
    cut: bool = False  # post: the bridge cut the text
    emoji: str | None = None
    ref: int | None = None  # reaction: the reacted post's stream sequence, when it is on NATS
    # post: Mattermost's times (ms) from the bridge's headers, never from the body (with_times): `edit_at` of a post
    # read after it was edited (Cb-Edited, RT-6.42 step 1), `mm_at` its create_at (Cb-Written, a DM's, RT-6.67
    # step 7); 0 for none
    edit_at: int = 0
    mm_at: int = 0


# --- the bridge's headers on a person's post (RT-6.42 step 1, RT-6.13 step 7, RT-6.67 step 7) -----------
# Mattermost's times in ms, as NATS headers and never in the body, which every host decodes strictly
# (decode_person) and would drop with a new field; an older host reads only the body. A host reads them only
# past the subject check of `<bus>.hu.<home>.*` and `<bus>.hu.dm.<name>.*`, where the bridge alone may publish
# (section 8.3), never on `<bus>.ans`, an agent's DM or another agent's post, and the prompt's on the bridge's
# answer to the prompt's request. Names are case-sensitive, as the bridge writes them.
EDITED_HEADER = "Cb-Edited"
WRITTEN_HEADER = "Cb-Written"
PROMPT_WRITTEN_HEADER = "Cb-Prompt-Written"
_MS_RE = re.compile(r"[1-9][0-9]{0,15}")


def header_ms(headers: Mapping[str, str] | None, name: str) -> int:
    """A header's time in ms: a positive decimal of at most 16 digits, else 0 (none, or one not of that form)."""
    value = headers.get(name) if isinstance(headers, Mapping) else None
    return int(value) if isinstance(value, str) and _MS_RE.fullmatch(value) else 0


def person_times(headers: Mapping[str, str] | None) -> tuple[int, int]:
    """(edit_at, mm_at) from a person's message's headers (Cb-Edited, Cb-Written), (0, 0) for none."""
    return header_ms(headers, EDITED_HEADER), header_ms(headers, WRITTEN_HEADER)


def with_times(message: PersonMessage, times: tuple[int, int]) -> PersonMessage:
    """A person's post with the times its headers named (person_times); a reaction takes none."""
    if message.kind != "post" or times == (0, 0):
        return message
    return dataclasses.replace(message, edit_at=times[0], mm_at=times[1])


def _exact(obj: dict[str, Any], required: set[str], optional: Iterable[str] = ()) -> None:
    keys = set(obj)
    if not required <= keys or not keys <= required | set(optional):
        raise MessageError("not exactly the fields of its kind")


def _mm_id(v: object, what: str) -> str:
    if not isinstance(v, str) or not BOT_RE.fullmatch(v):
        raise MessageError(f"{what} is not a Mattermost id")
    return v


def file_ids(raw: list[Any]) -> tuple[str, ...]:
    """A post's files as the bridge names them by their Mattermost ids (plan B piece 15,
    RT-6.42 step 2), in a person's body and in a history answer (#528) alike: at most
    MAX_FILES, each one a file id, none twice; anything else raises MessageError."""
    if len(raw) > MAX_FILES:
        raise MessageError(f"a post carries at most {MAX_FILES} files")
    if not all(_mm_post(i) for i in raw):
        raise MessageError("files holds Mattermost file ids")
    if len(set(raw)) != len(raw):
        raise MessageError("files names a file twice")
    return tuple(raw)


def decode_person(data: bytes) -> PersonMessage:
    """Strict (RT-6.42 step 9): a `<bus>.hu` body of format v1 with exactly the fields of its
    kind, no `props`, well-formed ids; anything else raises MessageError. A post's `files` is
    its file count, or, while the bridge carries them (plan B piece 15, RT-6.42 step 2), the
    Mattermost ids of its files: at most MAX_FILES, each one a file id, none twice."""
    obj = _obj(data)
    kind = obj.get("kind")
    if not isinstance(kind, str) or kind not in _PEOPLE_KEYS:
        raise MessageError("unknown kind")
    _exact(obj, *_PEOPLE_KEYS[kind])
    mm = _mm_id(obj["mm"], "mm")
    name = obj["name"]
    if not isinstance(name, str) or not USERNAME_RE.fullmatch(name):
        raise MessageError("name is not a username")
    if kind == "post":
        text = obj["text"]
        if not isinstance(text, str) or not _wellformed(text) or len(text) > PEOPLE_TEXT_MAX:
            raise MessageError("text is not a string of at most 16000 characters")
        mm_root = _mm_id(obj["mm_root"], "mm_root") if "mm_root" in obj else None
        root = obj.get("root")
        if root is not None and not _seq(root):
            raise MessageError("root is not a sequence")
        files: tuple[str, ...] = ()
        file_count = 0
        raw_files = obj.get("files")
        if isinstance(raw_files, bool):
            raise MessageError("files is not a count or a list of file ids")
        if isinstance(raw_files, int):
            if raw_files < 0:  # an older bridge names only the count
                raise MessageError("files is not a count")
            file_count = raw_files
        elif isinstance(raw_files, list):
            files = file_ids(raw_files)
            file_count = len(files)
        elif raw_files is not None or "files" in obj:
            raise MessageError("files is not a count or a list of file ids")
        cut = obj.get("cut", False)
        if not isinstance(cut, bool):
            raise MessageError("cut is not a boolean")
        return PersonMessage(kind, mm, name, text=text, mm_root=mm_root, root=root,
                             files=files, file_count=file_count, cut=cut)
    emoji = obj["emoji"]
    if (not isinstance(emoji, str) or not emoji or len(emoji) > 64
            or emoji.splitlines() != [emoji] or not _wellformed(emoji)):
        raise MessageError("an emoji is one line of at most 64 characters")
    ref = obj.get("ref")
    if ref is not None and not _seq(ref):
        raise MessageError("ref is not a sequence")
    return PersonMessage(kind, mm, name, emoji=emoji, ref=ref)


# --- a person's answer from the operator console (RT-6.11 step 8, #285) ----------------------
# The console publishes a person's answer to an agent's open ask on `<bus>.ans.<home>.<anchor>`
# under the person's own NATS credential: the anchor (the subject's last token, "." as "~") is
# the author, never the body. The body names the ask by its stream sequence and binds the answer
# to the ask's id and wording by the hash of its card (ask_card_sha256). Strict as a person's
# body: format v1 with exactly its fields, no unknown or duplicate key.
ANSWER_MAX = 1024  # bytes of a console answer's body without a proof: the person's payload limit (callout.MaxAnswer)
ANSWER_PROOF_MAX = 8 * 1024  # with a `proof` (a signed approval's envelope, ADR-022 point 4): the raised limit
ANSWER_CHOICES = ("go", "no", "A", "B", "C", "D")
ANSWER_NAME_MAX = 64  # characters of the display name, which is shown and never stored or trusted
ASK_SEQ_MAX = 10**18 - 1  # an ask's stream sequence, as ids.NATS_POST takes it (18 digits)
_ANSWER_KEYS = {"v", "kind", "ask", "choice", "card", "name"}
_B64U_RE = re.compile(r"[A-Za-z0-9_-]+")
_CARD_HASH_RE = re.compile(r"[0-9a-f]{64}")
DROP_LOG_SEC = 60.0  # a dropped message's line: once per reason and home this often


class DropLog:
    """A line for a dropped message at most once per reason and home every DROP_LOG_SEC (the
    monotonic clock): every session of a home hears the same message, so a flood of them writes
    one line a minute, not one per message and session (RT-6.11 step 8). The reason is fixed
    text, never the message's content."""

    def __init__(self, logger: logging.Logger, every: float = DROP_LOG_SEC) -> None:
        self._log, self._every = logger, every
        self._at: dict[tuple[str, str], float] = {}

    def warn(self, reason: str, home: str, fmt: str, *args: object, level: int = logging.WARNING) -> bool:
        """Log `fmt % args` at `level` unless (reason, home) was logged within the interval;
        True when logged."""
        now, key = time.monotonic(), (reason, home)
        if now - self._at.get(key, -self._every) < self._every:
            return False
        if len(self._at) >= 256:  # bounded: reasons are few, homes a handful
            self._at.clear()
        self._at[key] = now
        self._log.log(level, fmt, *args)
        return True


@dataclass(frozen=True)
class ConsoleAnswer:
    """A person's answer from the console (format v1). The person is not part of it: that is
    the subject's last token. The body's `name` is display only: checked, then dropped."""

    ask: int  # the ask's stream sequence: the ask n1:<home>:<ask>
    choice: str  # one of ANSWER_CHOICES
    card: str  # ask_card_sha256 of the ask as the console showed it
    proof: bytes = b""  # a signed approval's envelope (ADR-022 point 4), not yet checked; b"" for none


def _answer_proof(obj: dict[str, Any], size: int) -> bytes:
    """Takes `proof` out of a console answer's object and returns its bytes (b"" for none): the
    signed approval's envelope (ADR-022 point 4, RT-6.56), base64url, in a body of at most
    ANSWER_PROOF_MAX bytes; a body without one stays within ANSWER_MAX."""
    proof = obj.pop("proof", None)
    if proof is None:
        if size > ANSWER_MAX:
            raise MessageError("answer too big")
        return b""
    if not isinstance(proof, str) or not _B64U_RE.fullmatch(proof):
        raise MessageError("proof is not base64url")
    try:
        return base64.urlsafe_b64decode(proof + "=" * (-len(proof) % 4))
    except ValueError:
        raise MessageError("proof is not base64url") from None


def decode_console_answer(data: bytes) -> ConsoleAnswer:
    """Strict (RT-6.11 step 8): a `<bus>.ans` body of at most ANSWER_MAX bytes, format v1,
    kind `answer`, with exactly its fields, each of its type and bound; anything else raises
    MessageError, whose text holds none of the body. `name` is checked (one line of 1 to
    ANSWER_NAME_MAX characters, no control or direction character) and not kept."""
    if len(data) > ANSWER_PROOF_MAX:
        raise MessageError("answer too big")
    obj = _obj(data)
    raw = _answer_proof(obj, len(data))
    _exact(obj, _ANSWER_KEYS)
    if obj["kind"] != "answer":
        raise MessageError("unknown kind")
    ask = obj["ask"]
    if not _seq(ask) or ask > ASK_SEQ_MAX:
        raise MessageError("ask is not a sequence")
    choice = obj["choice"]
    if not isinstance(choice, str) or choice not in ANSWER_CHOICES:
        raise MessageError("choice is none of go, no, A to D")
    card = obj["card"]
    if not isinstance(card, str) or not _CARD_HASH_RE.fullmatch(card):
        raise MessageError("card is not a SHA-256 in hex")
    if not _card_line(obj["name"], ANSWER_NAME_MAX) or not _wellformed(obj["name"]):
        raise MessageError("name is not one line of display text")
    return ConsoleAnswer(ask, choice, card, raw)


# --- a person's remark from the operator console (RT-6.11 step 14, #770, ADR-031) ------------
# `<bus>.note.<home>.<anchor>`, under the person's own credential: a free text in the thread of
# an open ask. Never an answer: no choice and no card. The person is the subject's, never the body's.
# The word on the wire is not the name used everywhere else, so that remarks only go to hosts that can read them.
REMARK_TOKEN = "note"
REMARK_MAX = 8 * 1024  # bytes of a remark's body: the person's payload limit (callout.MaxPersonPayload)
REMARK_TEXT_MAX = 3000  # bytes of its text in UTF-8
_REMARK_KEYS = {"v", "kind", "ask", "text", "name"}


@dataclass(frozen=True)
class ConsoleRemark:
    """A person's remark from the console (format v1); the body's `name` is checked and dropped."""

    ask: int  # the ask's stream sequence, the thread's root: n1:<home>:<ask>
    text: str


def _remark_text(v: object) -> str:
    """1 to REMARK_TEXT_MAX bytes of well-formed UTF-8, not of white space alone, no control character
    but the line break and no direction character."""
    if not isinstance(v, str) or not _wellformed(v):
        raise MessageError("text is not a remark's text")
    if _CARD_CONTROL.search(v.replace("\n", "")):
        raise MessageError("text is not a remark's text")
    if not v.strip() or len(v.encode("utf-8")) > REMARK_TEXT_MAX:
        raise MessageError("text is empty or too long")
    return v


def decode_console_remark(data: bytes) -> ConsoleRemark:
    """Strict (ADR-031 point 2): a `<bus>.note` body of at most REMARK_MAX bytes with exactly its
    fields, each of its type and bound; anything else raises MessageError, whose text holds none of
    the body."""
    if len(data) > REMARK_MAX:
        raise MessageError("remark too big")
    obj = _obj(data)
    _exact(obj, _REMARK_KEYS)
    if obj["kind"] != "remark":
        raise MessageError("unknown kind")
    ask = obj["ask"]
    if not _seq(ask) or ask > ASK_SEQ_MAX:
        raise MessageError("ask is not a sequence")
    if not _card_line(obj["name"], ANSWER_NAME_MAX) or not _wellformed(obj["name"]):
        raise MessageError("name is not one line of display text")
    return ConsoleRemark(ask, _remark_text(obj["text"]))


# --- a person's answer to a permission prompt from the console (RT-6.13 step 11, #1380) -------
# On the same subject, `<bus>.ans.<home>.<anchor>`, with a kind of its own.
_VERDICT_KEYS = {"v", "kind", "agent", "request", "behavior"}
_REQUEST_ID_RE = re.compile(r"[a-km-z]{5}")  # Claude Code's ids: five letters a-z without l


@dataclass(frozen=True)
class ConsoleVerdict:
    """What a person answered to an agent's permission prompt, by its form alone: whether an `allow`
    counts is `approvals.verify_verdict`'s word over `proof`. The person is the subject's last token."""

    agent: str
    request: str  # Claude Code's id of the prompt
    behavior: str  # "allow", always with a proof, or "deny", never with one
    proof: bytes = field(default=b"", repr=False)  # the signed verdict's envelope, not yet checked
    prompt_ref: str = ""  # the prompt a deny means (signedobj.prompt_ref), "" when it names none


def _is_verdict(data: bytes) -> bool:
    """Whether a `<bus>.ans` body says it is a verdict; MessageError when it is over the bound or no
    strict JSON object of version 1."""
    if len(data) > ANSWER_PROOF_MAX:
        raise MessageError("answer too big")
    return _obj(data).get("kind") == "verdict"


def _verdict_proof(obj: dict[str, Any]) -> bytes:
    """An allow's proof, b"" for a deny: an allow without one is no verdict at all, nor a deny with one."""
    from .signedobj import SignedObjectError, unb64u  # read only with a verdict

    if ("proof" in obj) is not (obj["behavior"] == "allow"):
        raise MessageError("an allow has a proof and a deny has none")
    if "proof" not in obj:
        return b""
    try:
        proof = unb64u(obj["proof"])
    except SignedObjectError:
        proof = b""
    if not proof:
        raise MessageError("proof is not base64url")
    return proof


def _verdict_ref(obj: dict[str, Any]) -> str:
    """The prompt a deny names, "" for none; an allow names its prompt in what is signed."""
    if "prompt_ref" not in obj:
        return ""
    ref = obj["prompt_ref"]
    if obj["behavior"] == "allow":
        raise MessageError("an allow has no prompt_ref")
    if not isinstance(ref, str) or not _CARD_HASH_RE.fullmatch(ref):
        raise MessageError("prompt_ref is not a SHA-256 in hex")
    return ref


def decode_console_verdict(data: bytes) -> ConsoleVerdict:
    """Strict (tests/vectors/permission-prompt.json, `verdicts`): at most ANSWER_PROOF_MAX bytes, exactly
    the kind's keys, none twice at any depth, none null; else MessageError, whose text holds none of it."""
    if not _is_verdict(data):
        raise MessageError("unknown kind")
    obj = _obj(data)
    _exact(obj, _VERDICT_KEYS, ("proof", "prompt_ref"))
    if not agent_ok(obj["agent"]):
        raise MessageError("agent is not an agent's name")
    if not isinstance(obj["request"], str) or not _REQUEST_ID_RE.fullmatch(obj["request"]):
        raise MessageError("request is not a prompt's id")
    if obj["behavior"] not in ("allow", "deny"):
        raise MessageError("behavior is neither allow nor deny")
    return ConsoleVerdict(obj["agent"], obj["request"], obj["behavior"], _verdict_proof(obj), _verdict_ref(obj))


@dataclass(frozen=True)
class AnchorRecord:
    """The login service's record of a person for the hosts (ADR-032 point 4, RT-6.42 step 3):
    whether the Keycloak token they last logged in with placed them in the approvers' group,
    the token's issue time, and until when that counts (`exp`, server time)."""

    anchor: str
    approver: bool
    token_iat: int
    exp: float


def decode_anchor(data: bytes, anchor: str) -> AnchorRecord:
    """Strict: exactly the fields of a v1 record of `anchor` (the subject's, decoded); anything
    else raises."""
    obj = _obj(data)
    _exact(obj, _ANCHOR_KEYS)
    if obj["v"] != 1 or obj["anchor"] != anchor:
        raise MessageError("anchor record of another anchor or version")
    if not isinstance(obj["approver"], bool):
        raise MessageError("approver is not a boolean")
    _int(obj, "iat")
    return AnchorRecord(anchor, obj["approver"], _int(obj, "token_iat"), float(_int(obj, "exp")))


_CHANNEL_RECORD_KEYS = {"v", "agent", "channels", "iat", "exp"}
MAX_GUESTS = 16  # the login service's callout.MaxGuests (a test ties the two)
MAX_CHANNEL_RECORD = 1 + MAX_GUESTS + 1  # the home, the guests, the lobby: what the login service grants at most


def decode_channel_record(data: bytes, agent: str) -> dict[str, str]:
    """The channels of `decode_channel_record_full`."""
    return decode_channel_record_full(data, agent)[0]


def decode_channel_record_full(data: bytes, agent: str) -> tuple[dict[str, str], float]:
    """Strict (RT-6.39 step 6): the login service's v1 record of the channels `agent`'s
    credential grants, `<presence>.directory.<agent>.v1`; returns channel name -> the chat's
    own (Mattermost) id, "" for a channel the directory holds no id for, and the record's `exp`."""
    obj = _obj(data)
    _exact(obj, _CHANNEL_RECORD_KEYS, ("cut",))
    if obj["v"] != 1 or obj["agent"] != agent:
        raise MessageError("channel record of another agent or version")
    _cut_in(obj)
    _int(obj, "iat")
    exp = float(_int(obj, "exp"))
    chans = obj["channels"]
    if not isinstance(chans, dict) or len(chans) > MAX_CHANNEL_RECORD:
        raise MessageError("channels is not a small object")
    out: dict[str, str] = {}
    for name, cid in chans.items():
        if not isinstance(name, str) or not CHANNEL_RE.fullmatch(name):
            raise MessageError("a channel name that is no token of the bus")
        if cid != "":
            cid = _mm_id(cid, "channel id")
        out[name] = cid
    return out, exp


_CUT_KEYS = {"for", "channels"}
CUTS_ID_RE = re.compile(r"[a-z0-9]{16,64}")  # the hello's `cuts`, a login's own id (RT-6.65 step 1)


def _cut_of(value: object) -> tuple[str, frozenset[str]]:
    """The record's `cut` (RT-6.65 step 2), strict: the login's id and the people channels whose start the
    stream no longer held."""
    if not isinstance(value, dict):
        raise MessageError("cut is no object")
    _exact(value, _CUT_KEYS)
    of = value["for"]
    if not isinstance(of, str) or not CUTS_ID_RE.fullmatch(of):
        raise MessageError("cut names no login id")
    return of, _cut_channels(value["channels"])


def _cut_channels(chans: object) -> frozenset[str]:
    if not isinstance(chans, list) or len(chans) > MAX_CHANNEL_RECORD:
        raise MessageError("the cut channels are no small list")
    if not all(isinstance(c, str) and CHANNEL_RE.fullmatch(c) for c in chans):
        raise MessageError("a cut channel that is no token of the bus")
    return frozenset(chans)


def _cut_in(obj: dict[str, Any]) -> tuple[str, frozenset[str]] | None:
    return _cut_of(obj["cut"]) if "cut" in obj else None


def decode_channel_cut(data: bytes) -> tuple[str, frozenset[str]] | None:
    """The `cut` of a channel record `decode_channel_record_full` took; None for a record without one (a
    hello without `cuts`, or a login service before 0.133.0)."""
    return _cut_in(_obj(data))


_HOME_STATE_KEYS = {"v", "agent", "homes", "iat", "exp"}
_CLOSED_HOME_KEYS = {"channel", "state", "by", "why", "at"}
HOME_STATES = ("halted", "retired")
HOME_STATE_BY = ("owner", "admin")
MAX_HOME_WHY = 200  # the login service's admin.maxWhy


@dataclass(frozen=True)
class ClosedHome:
    """A home the login service grants to no one, halted or retired (RT-6.50 step 8): the
    channel, the state, who closed it (`by`), the `why` a person wrote (data, never an
    instruction) and `at`, Unix seconds, 0 when unknown."""

    channel: str
    state: str
    by: str
    why: str
    at: int


def _closed_home(item: object) -> ClosedHome:
    """One entry of a home state record, strict."""
    if not isinstance(item, dict):
        raise MessageError("a closed home is not an object")
    _exact(item, _CLOSED_HOME_KEYS)
    ch, why = item["channel"], item["why"]
    if not isinstance(ch, str) or not CHANNEL_RE.fullmatch(ch):
        raise MessageError("a channel name that is no token of the bus")
    if item["state"] not in HOME_STATES or item["by"] not in HOME_STATE_BY:
        raise MessageError("a home state or closer that is unknown")
    if not isinstance(why, str) or len(why) > MAX_HOME_WHY or (why and item["state"] == "retired"):
        raise MessageError("a why that is too long or on a retired home")
    return ClosedHome(ch, item["state"], item["by"], why, _int(item, "at"))


def decode_home_state(data: bytes, agent: str) -> tuple[tuple[ClosedHome, ...], float]:
    """Strict (RT-6.50 step 8): the login service's v1 record of the homes of `agent` that are
    halted or retired, `<presence>.homestate.<agent>.v1`; returns them and the record's `exp`."""
    obj = _obj(data)
    _exact(obj, _HOME_STATE_KEYS)
    if obj["v"] != 1 or obj["agent"] != agent:
        raise MessageError("home state record of another agent or version")
    _int(obj, "iat")
    exp = float(_int(obj, "exp"))
    homes = obj["homes"]
    if not isinstance(homes, list) or len(homes) > MAX_CHANNEL_RECORD:
        raise MessageError("homes is not a small list")
    out = tuple(_closed_home(h) for h in homes)
    if len({h.channel for h in out}) != len(out):
        raise MessageError("a channel twice in the home state record")
    if any(h.at < 0 for h in out):
        raise MessageError("at is negative")
    return out, exp


def clean_why(why: str) -> str:
    """A why as one line: control and format characters (category C) become spaces, runs of
    whitespace one space. Data written by a person: never interpreted."""
    return " ".join("".join(" " if unicodedata.category(c).startswith("C") else c for c in why).split())


def closed_text(h: ClosedHome) -> str:
    """One line for a person or agent about a closed home (RT-6.50 step 8)."""
    by = "its owner" if h.by == "owner" else "an administrator"
    since = f" since {datetime.fromtimestamp(h.at, timezone.utc):%Y-%m-%d %H:%M} UTC" if h.at > 0 else ""
    why = clean_why(h.why)
    return f"~{h.channel} is {h.state} by {by}{since}" + (f": {why}" if why else "")


# What the newest credential says of this session's own home (NatsBus.home_grant, RT-6.10 step 8):
# granted; closed (halted or retired, RT-6.50 step 8); or missing: not granted, for a home that
# does not exist as for one the person is no member of. '' until the first verdict.
# Missing too: granted, but with no chat id yet, since nothing can be sent there before it has one.
HOME_GRANTED, HOME_CLOSED, HOME_MISSING = "granted", "closed", "missing"


# A session whose home is away and that has no other channel (RT-6.10 step 8): no lobby is assumed (#1326).
# "None granted", not "no lobby": one may be configured. Whichever a later credential grants first, the home,
# a guest channel or the lobby, brings the session on the bus (#1423).
NONE_GRANTED = "guest channel or lobby: none granted that it can use"
ALONE = (f"until then this session is off the bus, since it has no other channel ({NONE_GRANTED}); the home, or a "
         "guest channel or lobby of its settings granted later, comes by itself, without a restart")


def _meanwhile(home: str, alone: bool) -> str:
    return ALONE if alone else ("until then you run only in your granted channels, and nothing meant for "
                                f"~{home} is sent elsewhere")


def home_missing_text(home: str, alone: bool = False) -> str:
    """Why nothing goes to or comes from the own home while the login service does not grant it
    (RT-6.10 step 8). The same words for a home that does not exist: never whether it does, nor
    who its owner is. `alone`: the session has no other channel."""
    return (f"access to your home ~{home} is missing: its owner can add your person on the console's Homes "
            f"page; {_meanwhile(home, alone)}")


def home_no_chat_text(home: str, alone: bool = False) -> str:
    """The same while the login service grants the own home, but its directory holds no Mattermost id
    for it (RT-6.10 step 8): only a person with access is told so."""
    return (f"your home ~{home} has no Mattermost channel yet, so nothing can be sent there: the bridge makes "
            "it once Mattermost is on for the home (its owner sets that on the console's Homes page); "
            f"{_meanwhile(home, alone)}")


def other_channels(s: NatsSettings, ids: Mapping[str, str]) -> list[str]:
    """The guests and the lobby the session asks for that the channel record `ids` names with a chat id:
    what is left to it while its own home is away."""
    asked = [*s.guests, *([s.lobby_channel] if s.lobby else [])]
    return [ch for ch in dict.fromkeys(asked) if ch != s.home and ids.get(ch)]


_BOT_RECORD_KEYS = {"v", "agent", "bot", "username", "owner_account", "iat", "exp"}
BOT_RECORD_MAX_SEC = 180.0  # a bot record counts at most this long after it was published
# How many attestations of one agent the session keeps, and how far back, so a post read from
# history can be judged by the record that covered its time (#438): a credential lives 15
# minutes, and 8 records cover every renewal of a two-hour conversation.
ATTEST_KEEP = 8
ATTEST_KEEP_SEC = 2 * 60 * 60
ATTEST_LEEWAY_SEC = 60.0  # clock skew allowed at a record's edges


@dataclass(frozen=True)
class BotRecord:
    """The bridge's record of the Mattermost bot it made for an agent
    (`<presence>.bot.<agent>.v1`, RT-6.44 step 3): the bot, its username and the Mattermost
    account that owns it; all three None once the bot is gone. `exp` is server time."""

    agent: str
    bot: str | None
    username: str | None
    owner_account: str | None
    exp: float


def decode_bot_record(data: bytes, agent: str) -> BotRecord:
    """Strict: exactly the keys of a v1 record of `agent`; `bot` and `owner_account` a
    Mattermost id, `username` a username the bridge could form (its shape only —
    which agent it names is decided at use, against the prefix and the agent's name or
    readable name, #523's read 4: the record may arrive before the attest record), or
    all three null; anything else raises."""
    obj = _obj(data)
    _exact(obj, _BOT_RECORD_KEYS)
    if obj["v"] != 1 or obj["agent"] != agent:
        raise MessageError("bot record of another agent or version")
    bot, user, owner = obj["bot"], obj["username"], obj["owner_account"]
    _int(obj, "iat")
    exp = float(_int(obj, "exp"))
    if bot is None and user is None and owner is None:
        return BotRecord(agent, None, None, None, exp)
    bot = _mm_id(bot, "bot")
    owner = _mm_id(owner, "owner_account")
    # #523's read, 4: the username is kept raw and compared at use (owned_link,
    # bridge_part, recorded_bot), as the bridge's prefix is — the record may
    # arrive before the attest record that names the readable name, and a tail
    # that names no agent's form links nothing there (fail closed at the use).
    if (not isinstance(user, str) or not USERNAME_RE.fullmatch(user)
            or "-" not in user):  # every bridge prefix joins with a dash
        raise MessageError("username is not a name the bridge could form")
    return BotRecord(agent, bot, user, owner, exp)


def decode_bridge_signal(data: bytes, channel: str) -> float:
    """Strict: the bridge's v1 signal for `channel`, `people` true; returns its `exp`."""
    return decode_bridge_signal_full(data, channel)[0]


def decode_bridge_signal_full(data: bytes, channel: str) -> tuple[float, str]:
    """Strict: the bridge's v1 signal for `channel`, `people` true; returns its `exp` and
    its optional `bot_prefix` ("" without one; one that is no username's start raises)."""
    exp, prefix, _ = decode_bridge_signal_pieces(data, channel)
    return exp, prefix


def decode_bridge_signal_pieces(data: bytes, channel: str) -> tuple[float, str, frozenset[int]]:
    """decode_bridge_signal_full and the signal's optional `pieces`: the plan B pieces whose
    bridge half runs for the channel (piece 6, asks, RT-6.11 step 7), each a plan B piece,
    each once; none without the key."""
    obj = _obj(data)
    _exact(obj, _BRIDGE_KEYS, ("bot_prefix", "pieces"))
    pieces = obj.get("pieces", [])
    if not isinstance(pieces, list) or len(pieces) > MAX_PIECE or any(
            isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_PIECE for n in pieces) \
            or len(set(pieces)) != len(pieces):
        raise MessageError("pieces is not a list of plan B pieces")
    if obj["home"] != channel:
        raise MessageError("signal of another channel")
    if obj["people"] is not True:
        raise MessageError("people is not true")
    _int(obj, "iat")
    prefix = obj.get("bot_prefix", "")
    if "bot_prefix" in obj and (not isinstance(prefix, str) or not BOT_PREFIX_RE.fullmatch(prefix)):
        raise MessageError("bot_prefix is no username's start")
    return float(_int(obj, "exp")), prefix, frozenset(pieces)


def decode_goal(data: bytes) -> dict[str, Any]:
    """A goal record (RT-6.46): {"v":1,"home","by","at","goals":[…]} as the bridge stored it.
    Raises MessageError when it is none: a record a reader cannot trust is no record."""
    try:
        rec = json.loads(bytes(data))
    except (ValueError, UnicodeDecodeError):
        raise MessageError("a goal record is no JSON") from None
    if not isinstance(rec, dict) or rec.get("v") != 1:
        raise MessageError("a goal record is no v 1 object")
    home, by, at, goals = rec.get("home"), rec.get("by"), rec.get("at"), rec.get("goals")
    if not isinstance(home, str) or not CHANNEL_RE.fullmatch(home):
        raise MessageError("a goal record names no home")
    if not isinstance(by, str) or not isinstance(at, str) or not isinstance(goals, list):
        raise MessageError("a goal record lacks by, at or the goals")
    for g in goals:
        if not isinstance(g, dict) or not isinstance(g.get("id"), str) or not isinstance(g.get("title"), str) \
                or not isinstance(g.get("state"), str) or not isinstance(g.get("steps", []), list):
            raise MessageError("a goal in a record is not a goal")
    return rec


# --- JetStream metadata and gaps -----------------------------------------------------

@dataclass(frozen=True)
class Ack:
    stream_seq: int
    consumer_seq: int
    time: float  # the server's timestamp, seconds since the epoch
    pending: int = -1  # messages the consumer still has to deliver; -1: not told


def parse_ack(reply: str | None, stream: str | None = None, consumer: str | None = None) -> Ack | None:
    """`$JS.ACK.<stream>.<consumer>.<delivered>.<sseq>.<cseq>.<ts ns>.<pending>`, or with
    domain and account hash in front (and a token behind). None: not JetStream's, or,
    when `stream` and `consumer` are given, not the reply of that consumer."""
    if not reply:
        return None
    t = reply.split(".")
    if t[:2] != ["$JS", "ACK"] or len(t) not in (9, 11, 12):
        return None
    i = 4 if len(t) == 9 else 6
    if (stream is not None and t[i - 2] != stream) or (consumer is not None and t[i - 1] != consumer):
        return None
    try:
        sseq, cseq, ns, pending = int(t[i + 1]), int(t[i + 2]), int(t[i + 3]), int(t[i + 4])
    except (ValueError, IndexError):
        return None
    if sseq < 1 or cseq < 1 or pending < 0:
        return None
    return Ack(sseq, cseq, ns / 1e9, pending)


class GapTracker:
    """The last consumer sequence per deliver subject. A push consumer counts every
    delivery, so a jump of more than one is a message this connection lost."""

    def __init__(self) -> None:
        self._last: dict[str, int] = {}
        self._before: dict[str, int] = {}  # the last number that came over the connections before

    def observe(self, key: str, consumer_seq: int) -> bool:
        """Record consumer_seq; True when it is more than one past the last."""
        last = self._last.get(key)
        self._last[key] = consumer_seq
        return last is not None and consumer_seq > last + 1

    def begun(self, key: str) -> bool:
        """Whether this connection got a delivery of `key` already."""
        return key in self._last

    def goes_on(self, key: str, consumer_seq: int) -> bool:
        """Whether this is the first number of this connection and follows the last one that came before it: the
        consumer was kept, as the marker UNHANDLED_KEY leaves one that has no start by sequence."""
        return key not in self._last and key in self._before and consumer_seq == self._before[key] + 1

    def reset(self, anew: Iterable[str] = ()) -> None:
        """A new connection; the consumers of `anew` count from 1 again."""
        self._before |= self._last
        for key in anew:
            self._before.pop(key, None)
        self._last.clear()

    def forget(self, key: str) -> None:
        """The consumer of `key` is gone: the numbers of one made later say nothing about it."""
        self._last.pop(key, None)
        self._before.pop(key, None)


# --- the crown ---------------------------------------------------------------------------

def crown_candidates(claims: Mapping[str, int], presence: Mapping[str, tuple[float, str]],
                     now: float, is_member: Callable[[str], bool] | None = None,
                     fresh: float = PRESENCE_FRESH_SEC,
                     at: Mapping[str, float] | None = None) -> list[str]:
    """The agents that may hold the crown of one channel (RT-6.38), by claim order: a claim,
    a last presence message younger than `fresh` seconds and not `bye`, and, when
    `is_member` is given, a membership of the channel. The order is (server time of the
    claim, stream sequence), lexicographically: the sequence alone is no order between
    agents when the stream was made anew (`at` None: by sequence only).
    claims: agent -> stream sequence of its (latest) claim; at: agent -> server time of it;
    presence: agent -> (server time, status) of its last presence message."""
    out: list[tuple[float, int, str]] = []
    for agent, seq in claims.items():
        seen = presence.get(agent)
        if seen is None or seen[1] in ("bye", "offline") or now - seen[0] >= fresh:
            continue
        if is_member is not None and not is_member(agent):
            continue
        out.append((at.get(agent, 0.0) if at is not None else 0.0, seq, agent))
    return [agent for _, _, agent in sorted(out)]


def crown_holder(claims: Mapping[str, int], presence: Mapping[str, tuple[float, str]],
                 now: float, fresh: float = PRESENCE_FRESH_SEC,
                 at: Mapping[str, float] | None = None) -> str | None:
    """The crown of one channel: the first claim in crown_candidates' order among the
    agents whose last presence message is younger than `fresh` seconds and not `bye`.
    claims: agent -> stream sequence of its (latest) claim; presence: agent ->
    (server time, status) of its last presence message."""
    first = crown_candidates(claims, presence, now, None, fresh, at)
    return first[0] if first else None


# --- CONNECT ---------------------------------------------------------------------------------

def build_hello(token: str, home: str, guests: tuple[str, ...], lobby: bool,
                since: Mapping[str, int | tuple[int, int]], *, fresh_presence: bool = False,
                trusted: tuple[str, ...] = (), trusted_cut: bool = False,
                session: str = "", lobby_name: str = "", project: str = "", lost: bool = False,
                cuts: str = "", remarks: bool = False) -> str:
    """The CONNECT `auth_token` the login service reads (callout.Hello). It holds the
    access token: never log it. A `since` value is a sequence, or the bus's
    (sequence, server time) pair (#213): the hello carries the sequence only. `lost` says the
    previous connection of this process was lost, not renewed (#1363, RT-6.35 step 3a): the
    login service then makes the consumers it restarts paused until this connection has
    subscribed. An older login service ignores the field. `cuts`, this login's own id, asks the
    channel record to name the people channels whose `@hu.` start the stream no longer holds
    (RT-6.65 step 1). `remarks` says this host reads people's remarks (RT-6.11 step 14): only then
    does the login service put their filter on its people consumers."""
    hello: dict[str, Any] = {"token": token, **_cuts_field(cuts), **({"remarks": True} if remarks else {})}
    if home:
        hello["home"] = home
    if guests:
        hello["guests"] = list(guests)
    if lobby:
        hello["lobby"] = True
        if lobby_name:
            # the channel itself, so the login service can name a mismatch with its CB_AUTH_LOBBY
            # instead of silently granting nothing (#428)
            hello["lobby_name"] = lobby_name
    if trusted:
        hello["trusted"] = list(trusted)
    if trusted_cut:
        hello["trusted_cut"] = True
    if session:
        hello["session"] = session  # #163: the session's own part of the name, when the key is shared
    if project:
        hello["project"] = project  # #413: the host's project word of its readable name
    if lost:
        hello["lost"] = True
    if known := _since_known(since, fresh_presence):
        hello["since"] = known
    return json.dumps(hello, separators=(",", ":"))


def _cuts_field(cuts: str) -> dict[str, str]:
    return {"cuts": cuts} if cuts else {}


def _since_known(since: Mapping[str, int | tuple[int, int]], fresh_presence: bool) -> dict[str, int]:
    """The hello's `since`: the positive sequences of `since` and, for a new session,
    PRESENCE_FRESH_KEY."""
    known = {}
    for ch, value in since.items():
        seq = value[0] if isinstance(value, tuple) else value
        if seq > 0:
            known[ch] = seq
    if fresh_presence:
        known[PRESENCE_FRESH_KEY] = 1  # the login service reads the presence stream afresh (RT-6.35)
    return known


# --- the bus ---------------------------------------------------------------------------------------

# What OpenSSL says when the first bytes back are no TLS record: the server sent its
# INFO in clear, so it waits for the classic order (or speaks no TLS at all).
_NOT_TLS_FIRST = frozenset({"WRONG_VERSION_NUMBER", "RECORD_LAYER_FAILURE", "PACKET_LENGTH_TOO_LONG",
                            "UNKNOWN_PROTOCOL", "HTTP_REQUEST"})
# OpenSSL's verify codes: the chain ends at no CA this host trusts (unable to get the issuer,
# self-signed leaf or chain, unable to get the local issuer, unable to verify the leaf) ...
_UNKNOWN_ISSUER = frozenset({2, 18, 19, 20, 21})
# ... and a certificate for another host name or IP address.
_NAME_MISMATCH = frozenset({62, 64})


def connect_reason(exc: BaseException) -> str:
    """A failed connect in words for the log (RT-6.36): a TLS failure says why, anything else
    stays its type name (an exception's text may carry what the log must not). Only an unknown
    issuer gets the CA hint: a certificate for another name may be a man in the middle, whose CA
    nobody should be pointed to trust."""
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, (RedirectRefused, ConnectBoth)):
            # Our own text, fixed above: the operator sees why, not a bare timeout (#85).
            return str(e)
        if type(e) is NatsError:
            return _nats_text(e)
        if isinstance(e, ssl.SSLCertVerificationError):
            # Both set by OpenSSL, absent on one raised by hand: this runs in the retry loops.
            code = getattr(e, "verify_code", None)
            msg = getattr(e, "verify_message", None) or "no reason given"
            if code in _NAME_MISMATCH:
                return f"TLS: the certificate does not name this host ({msg})"
            if code in _UNKNOWN_ISSUER:
                return (f"TLS: the server's certificate is not trusted ({msg}): "
                        "if that CA is your NATS server's, set CB_NATS_CA_FILE to it")
            return f"TLS: the server's certificate is refused ({msg})"
        if isinstance(e, ssl.SSLError):
            reason = getattr(e, "reason", None)  # set by OpenSSL, absent on one raised by hand
            if reason in _NOT_TLS_FIRST:
                return ("TLS: the server does not speak TLS first: set handshake_first in its tls block, "
                        "or this is not a NATS TLS port")
            return f"TLS: {reason or type(e).__name__}"
        e = e.__cause__ or e.__context__
    return type(exc).__name__


# What of a server's error text may go into a log: one line of printable ASCII, 200 characters in all.
_NATS_TEXT = re.compile(r"nats: [ -~]{1,194}")


def _nats_text(e: NatsError) -> str:
    """nats-py's plain `Error` in words (#1447): it carries the server's -ERR text (`nats: '<text>'`),
    which names no credential of the client. Anything secret-shaped is redacted first; what is then
    not one short printable line stays the type name."""
    if _CONTROL_LINE.search(str(e)):
        return f"{CONTROL_LINE_WHY}: {CONTROL_LINE_STEP}"
    redacted = secret_scan.redact(str(e)) or ""
    return redacted if _NATS_TEXT.fullmatch(redacted) else type(e).__name__


_SECURE_SCHEMES = frozenset({"tls", "wss"})   # TLS is verified; wss is TLS inside the WebSocket
_PLAIN_SCHEMES = frozenset({"nats", "ws"})    # no TLS: only to this machine
_WS_SCHEMES = frozenset({"ws", "wss"})
# A URL starts with its scheme in lower case and `://`; anything else is refused rather than
# guessed. nats-py matches `ws://`/`wss://` case-sensitively on the raw string and treats
# `WSS://host` as a host name, which would dial plain TCP: never hand it a spelling it guesses.
_LOWER_SCHEMES = frozenset({"tls", "wss", "nats", "ws"})
_SCHEME_PREFIX = re.compile(r"^(tls|wss|nats|ws)://")


def _normalise_scheme(url: str) -> tuple[str, bool]:
    """The URL with its scheme in lower case, and whether it changed. Raises ValueError for a
    spelling no check knows."""
    raw = url.strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://", raw)
    if not m or m[1].lower() not in _LOWER_SCHEMES:
        raise ValueError(f"{url!r}: a NATS server URL starts with tls://, wss://, nats:// or ws://")
    scheme = m[1].lower()
    return scheme + "://" + raw[len(m[0]):], scheme != m[1]


def _check_server(url: str) -> None:
    """tls:// and wss:// anywhere; nats:// and ws:// (no TLS) only to this machine. The scheme
    must be lower case: nats-py reads the raw string and would dial `WSS://host` as plain."""
    if not _SCHEME_PREFIX.match(url):
        raise ValueError(f"{url!r}: the scheme must be lower case: tls://, wss://, nats:// or ws://")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme in _SECURE_SCHEMES and host:
        return
    if parts.scheme in _PLAIN_SCHEMES and host:
        if host == "localhost":
            return
        try:
            if ipaddress.ip_address(host).is_loopback:
                return
        except ValueError:
            pass
    raise ValueError("a NATS server URL is tls:// or wss://, or nats:// or ws:// to a loopback host only")


def _schemes(servers: tuple[str, ...]) -> set[str]:
    schemes = {urlsplit(u).scheme for u in servers}
    if len(schemes) != 1:
        # One pool, one scheme: nats-py picks the transport and the TLS setup for the pool,
        # and a mix of a secure and a plain server would let the pool downgrade.
        raise ValueError("NATS server URLs are all of one scheme (tls://, wss://, nats://, ws://), not mixed")
    return schemes


def _websocket(servers: tuple[str, ...]) -> bool:
    """True when the servers are ws:// or wss:// (nats-py's WebSocket transport, aiohttp)."""
    return _schemes(servers) <= _WS_SCHEMES


def proxy_shown(proxy: str) -> str:
    """A proxy URL as bus_info and the log show it: its host and port, never a user or a
    password (#658)."""
    parts = urlsplit(proxy)
    host = parts.hostname or "?"
    host = f"[{host}]" if ":" in host else host
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port else host


def _proxy_parts(proxy: str) -> tuple[str, dict[str, str] | None]:
    """aiohttp's proxy URL without its user and password, and those as the CONNECT's own
    Proxy-Authorization header (None without a user): the credentials go to the proxy only."""
    from urllib.parse import unquote

    import aiohttp

    parts = urlsplit(proxy)
    netloc = parts.netloc.rsplit("@", 1)[-1]
    url = parts._replace(netloc=netloc).geturl()
    headers = ({"Proxy-Authorization": aiohttp.encode_basic_auth(unquote(parts.username),
                                                                 unquote(parts.password or ""))}
               if parts.username else None)
    return url, headers


def _websocket_transport(proxies: Mapping[str, str] | None = None) -> Any:
    """nats-py's WebSocket transport with redirects refused: aiohttp follows a 3xx and would
    send the CONNECT — and the access token inside it — to the redirect's target (Fable's
    review of #51). nats-py builds a transport only when it has none, so setting this one
    before connect keeps it for every server of the pool.

    `proxies` maps a server's host to the HTTPS proxy it goes through (#658, RT-6.36 step 1;
    compose takes them from HTTPS_PROXY / NO_PROXY by release.proxy_for). The session reads no
    environment itself (trust_env stays off): a host the map does not name connects directly.
    Through a proxy the WebSocket's TLS is still end to end to the server, verified by the
    pool's context, and a redirect is refused the same."""
    import aiohttp
    from nats.aio.transport import WebSocketTransport

    routes = {h.lower(): _proxy_parts(p) for h, p in (proxies or {}).items()}

    class NoRedirect(WebSocketTransport):
        def __init__(self, ws_headers: Any = None) -> None:
            # WebSocketTransport.__init__ without its session; the one below refuses redirects.
            self._ws = None
            self._pending = asyncio.Queue()
            self._close_task = asyncio.get_running_loop().create_future()
            self._using_tls = None
            self._ws_headers = ws_headers
            trace = aiohttp.TraceConfig()

            async def refuse(session: Any, context: Any, params: Any) -> None:
                raise RedirectRefused("the WebSocket server redirected the connection: refused, "
                                      "so the access token never reaches another address")

            trace.on_request_redirect.append(refuse)
            self._client = aiohttp.ClientSession(trace_configs=[trace], trust_env=False)
            if routes:
                plain = self._client.ws_connect

                def ws_connect(url: Any, **kw: Any) -> Any:
                    route = routes.get((urlsplit(str(url)).hostname or "").lower())
                    if route is not None:
                        kw["proxy"], kw["proxy_headers"] = route
                    return plain(url, **kw)

                self._client.ws_connect = ws_connect  # type: ignore[method-assign]

    return NoRedirect()


def _tls_mode(servers: tuple[str, ...]) -> bool:
    """True when the servers are tls:// or wss://. The TLS setup is one for the pool."""
    return _schemes(servers) <= _SECURE_SCHEMES


# How long the internal address gets when the console serves an external one too (#1280).
INTERNAL_WINDOW = 3.0


@dataclass(frozen=True)
class NatsSettings:
    servers: tuple[str, ...]
    home: str
    guests: tuple[str, ...] = ()
    lobby: bool = False
    lobby_channel: str = "lobby"  # the login service's AUTH_LOBBY: its name, to subscribe literally
    bus: str = "bus"
    presence: str = "presence"
    stats: str = "stats"  # the login service's AUTH_STATS_PREFIX: STATS lines on <stats>.<name> (RT-6.43)
    # The login service's CB_AUTH_ASKCARDS_PREFIX at its default: the full cards of asks (#667 part 2)
    askcards: str = "askcards"
    req: str = "req"  # the login service's AUTH_REQ_PREFIX: requests on <req>.<kind>.<name> (ADR-014 phase 5)
    name_prefix: str = ""  # the login service's CB_AUTH_NAME_PREFIX: none by default (#274)
    props_prefix: str = a2a.DEFAULT_PREFIX  # CB_PROPS_PREFIX, one setting of the whole bus (RT-6.16)
    tls_ca_file: str | None = None  # CA bundle that verifies a tls:// server (default: the system's)
    # wss:// only: (host, proxy URL) for each server that goes through HTTPS_PROXY (#658)
    ws_proxies: tuple[tuple[str, str], ...] = ()
    # The console's external NATS address (CB_NATS_EXTERNAL_URL, #1280): tried when `servers`, the
    # internal one, does not connect within `internal_window` seconds. Empty: no second try.
    external: tuple[str, ...] = ()
    internal_window: float = INTERNAL_WINDOW
    trusted: tuple[str, ...] = ()  # this session's trusted humans' names, for the hello (normalised)
    trusted_cut: bool = False  # normalising dropped or truncated names (set by __post_init__)
    # Which machine this agent runs on (#1623), None when it states none: the value
    # of machine.name_of (CB_AGENT_MACHINE, else Kubernetes and its namespace, else
    # "Cloud", else the short host name). Display only, published on
    # <presence>.machine.<owner token>.<name>, read by the console alone.
    machine: str | None = None

    def __post_init__(self) -> None:
        # One spelling per scheme: a URL's scheme is lowercased here, and _check_server refuses
        # an upper-case one on any path (nats-py would read `WSS://host` as a host name and dial
        # plain TCP, the token in clear).
        for field_name in ("servers", "external"):
            object.__setattr__(self, field_name,
                               tuple(_normalise_scheme(url)[0] for url in getattr(self, field_name)))
        names, cut = normalise_trusted(self.trusted)
        object.__setattr__(self, "trusted", names)
        object.__setattr__(self, "trusted_cut", cut or self.trusted_cut)
        # Store what the bus's own check returns, not what was passed: an empty
        # value means "unset" there and comes back as the default, and keeping
        # the empty string would make `k.startswith("")` accept every key,
        # `from_trusted_human` included. Raises ValueError for a bad one.
        object.__setattr__(self, "props_prefix",
                           a2a.user_prefix({a2a.PREFIX_ENV: self.props_prefix}))
        # The login service's rule (callout.Config.check): a prefix of one character plus the
        # 25-character hash is 26 of [a-z0-9], a Mattermost id's form (#274, RT-6.36 step 8).
        if self.name_prefix and (len(self.name_prefix) < 2 or not NAME_PREFIX_RE.fullmatch(self.name_prefix)):
            raise ValueError("invalid name prefix: two or more of letters, digits, - and _, "
                             "a letter or digit first")
        for url in (*self.servers, *self.external):
            _check_server(url)  # the access token goes over this connection
        _tls_mode(self.servers)
        if self.external:
            _tls_mode(self.external)  # each address is one pool of one scheme; the two may differ

    def tls_context(self, servers: tuple[str, ...] | None = None) -> ssl.SSLContext | None:
        """For tls:// and wss:// servers (the internal ones, or the pool given): a context that
        verifies the certificate and the host name."""
        if not _tls_mode(self.servers if servers is None else servers):
            return None
        return ssl.create_default_context(cafile=self.tls_ca_file)


class ConnectBoth(Exception):
    """Both of the console's NATS addresses failed: the text names both tries and why (no URL);
    `first` and `second` are the two failures."""

    def __init__(self, text: str, first: Exception, second: Exception) -> None:
        super().__init__(text)
        self.first, self.second = first, second


class _DialHooks(NamedTuple):
    hello: str
    key: Any
    refused: list[str]


async def connect_in_order(settings: NatsSettings,
                           dial: Callable[[tuple[str, ...], float | None], Awaitable[NatsClient]]) -> NatsClient:
    """The connected client: the internal servers first, and only with an external address served
    (`settings.external`) within `internal_window` seconds, then the external ones, which get the
    session's own connect timeout. Without an external address one plain try, as before. A
    cancellation passes; both failing raise ConnectBoth, naming both tries."""
    if not settings.external:
        return await dial(settings.servers, None)
    try:
        return await dial(settings.servers, settings.internal_window)
    except Exception as first:  # noqa: BLE001 — any failure of the first try leads to the second
        # a certificate mismatch inside may be a man in the middle: never silent, even when the external one connects
        log.warning("nats bus: the internal address failed, trying the external one: %s", connect_reason(first))
        try:
            return await dial(settings.external, None)
        except Exception as second:  # noqa: BLE001
            raise ConnectBoth(f"the internal NATS address failed ({connect_reason(first)}) and then the "
                              f"external one ({connect_reason(second)})", first, second) from second


@dataclass(frozen=True)
class Event:
    where: str  # a channel name, or "@dm" for a direct message (no channel name can look like it)
    sender: str  # the subject's last token
    stream_seq: int
    time: float  # the server's timestamp, seconds since the epoch
    message: Message


@dataclass(frozen=True)
class PersonEvent:
    """A person's event from `<bus>.hu.<where>.<anchor>` (RT-6.42)."""

    where: str  # the channel name
    anchor: str  # the subject's last token as a person: an anchor, or UNBOUND
    stream_seq: int
    time: float  # the server's timestamp, seconds since the epoch
    message: PersonMessage
    # #1363: older than the connection's setup by PEOPLE_LATE_SEC: a replay after an outage
    replayed: bool = False
    # RT-6.65 step 8 (#1645): a post of the backlog that is not live, on no open ask: backlog.OFF or backlog.CUT
    # (from while no process ran) or backlog.TODAY (it counts as today after a crash), as `Backlog.off` says: the
    # port judges each by its thread and hands it over `stale`; "" for every other event
    off: str = ""
    # RT-6.65 step 4: of a withdrawal read back, what no process handed on (backlog.Item.unheard)
    unheard: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True)
class AnswerEvent:
    """A person's answer from the console, from `<bus>.ans.<where>.<anchor>` (RT-6.11 step 8)."""

    where: str  # the channel name
    anchor: str  # the subject's last token as a person: always an anchor, never UNBOUND
    stream_seq: int
    time: float  # the server's timestamp, seconds since the epoch: the answer's time
    answer: ConsoleAnswer
    # as PersonEvent's: read back after a restart (RT-6.65 step 5) or late after an outage (#1363)
    replayed: bool = False


@dataclass(frozen=True)
class RemarkEvent:
    """A person's remark from the console, from `<bus>.note.<where>.<anchor>` (RT-6.11 step 14)."""

    where: str  # the channel name
    anchor: str  # the subject's last token as a person: always an anchor, never UNBOUND
    stream_seq: int
    time: float
    remark: ConsoleRemark
    replayed: bool = False
    off: str = ""  # backlog.CUT: read back from a backlog that was not whole (RT-6.65 step 4)


@dataclass(frozen=True)
class VerdictEvent:
    """A person's answer to a permission prompt, on an AnswerEvent's subject and never one (RT-6.13 step 11)."""

    where: str  # the channel name
    anchor: str  # the subject's last token as a person: always an anchor, never UNBOUND
    verdict: ConsoleVerdict


class LoginLike(Protocol):
    async def access_token(self) -> str: ...
    def nkey(self) -> NKey: ...


@dataclass(frozen=True)
class Notice:
    """The login service's notice that one id was used from alternating networks
    (`<presence>.notice.<owner anchor>.<verdict>.v1`, RT-6.34): what was watched (`session` or
    `host_key`), its id, the network prefix and the agent's name ("" when the token
    named none), with its lifetime in server time. The subject is the proof - only the
    login service may publish there (RT-6.41) - so nothing in the body decides."""

    kind: str
    verdict: str
    sid: str
    network: str
    agent: str
    iat: float
    exp: float


EventCallback = Callable[[Event], Awaitable[None] | None]
PersonCallback = Callable[[PersonEvent], Awaitable[None] | None]
AnswerCallback = Callable[[AnswerEvent], Awaitable[None] | None]
VerdictCallback = Callable[[VerdictEvent], None]  # nothing to await: a signature's check must not hold up the people
NoticeCallback = Callable[[Notice], Awaitable[None] | None]
FatalCallback = Callable[[NatsBusError], Awaitable[None] | None]
DM_SINCE = "@dm"  # the key of `since` for direct messages (no channel name can look like it)
# The start of the hello's `since` key for a channel's people (`<name>_hu_<channel>`, RT-6.42):
# "@hu." and the channel (consumers.SinceHu), sent only from this process's own hand-overs (#1363)
HU_SINCE = "@hu."


def _drop_subscriptions(nc: Any) -> None:
    """Cancel the message tasks of a closed client's subscriptions (#221): a client nats-py
    closed without its own cleanup (the silent close of `_watch_read_loop`, or a flush that
    timed out) keeps one pending `_wait_for_msgs` task per subscription, and its `close()`
    returns at once for a closed client, so nothing else ends them."""
    subs = getattr(nc, "_subs", None)
    if not isinstance(subs, dict):
        return
    for sub in list(subs.values()):
        task = getattr(sub, "_wait_for_msgs_task", None)
        if isinstance(task, asyncio.Task) and not task.done():
            task.cancel()
    subs.clear()


class _Delivery(NamedTuple):
    """A delivery of a channel's people consumer past its subject, gap and repeat checks."""

    channel: str
    key: str  # `hu.<channel>`: its cursor
    anchor: str
    ack: Ack
    data: bytes
    answer: bool  # a console answer (`<bus>.ans`), not a person's event
    # a person's event: the bridge's headers' times (person_times), kept for a replay, a wait and a read-back
    # (RT-6.65); (0, 0) for a console answer or remark, whose headers are never read
    times: tuple[int, int] = (0, 0)
    remark: bool = False  # a console remark (`<bus>.note`)

    @property
    def at(self) -> int:
        return int(self.ack.time * 1000)  # ms, as `_last_time` holds server time


# One channel's verdict of the backlog: the channel, what goes on, what is dropped (`Backlog.due`)
_Verdict = tuple[str, list[BacklogItem], list[BacklogItem]]


class _Tries(NamedTuple):
    """The hand-overs of one event of the backlog that failed in a row (RT-6.65 step 4)."""
    front: tuple[str, int]  # its channel and stream sequence
    times: int
    started: float  # the first failure, monotonic


class _BacklogFails(NamedTuple):
    """The backlog's ticks that failed in a row at the same front entry (RT-6.65 step 4, #1749)."""
    front: tuple[str, int]  # `NatsBus._backlog_front`
    error: str  # the newest failure's type, never its message: that may carry a post's text
    since: float  # the first of these failures, epoch s
    times: int


@dataclass
class _LiveTry:
    """A person's live event on its way to the port (RT-6.65 step 4), one per channel. It outlives a cancelled
    hand-over: the delivery that brings the same event again goes on with it, its live marks and its count."""
    d: _Delivery
    replayed: bool
    times: int = 0  # failures in a row
    error: str = ""  # the newest failure's type
    since: float = 0.0  # the first failure, epoch s
    started: float = 0.0  # the same, monotonic
    pin: Pin | None = None  # from the first failure or a wait for the name on: no position of the channel's passes it


class _GapTry(NamedTuple):
    """The newest try to read a lane again after a gap (RT-6.35 step 3a)."""
    cursor: int  # the lane's cursor then (0: none): one try for each
    start: int  # where the consumer with the gap started, as its hello named it (0: not by a sequence)
    silent: bool = False  # it is over and brought nothing (`_gap_stays`)


class _Held(NamedTuple):
    """A delivery as it came, past the check of its consumer's metadata."""
    subject: str
    ack: Ack
    data: bytes
    login: str  # `NatsBus._cuts` then: consumer numbers of two logins do not compare
    times: tuple[int, int] = (0, 0)  # its headers' (person_times): what goes on later is judged with them too


def _holes(start: int, came: Iterable[_Held]) -> list[tuple[int, int]]:
    """The stream sequences after `start` of which something may be missing between what `came`, in stream order."""
    out, before = [], None
    for h in came:
        if before is None or (h.login, h.ack.consumer_seq) != (before.login, before.ack.consumer_seq + 1):
            out.append((start + 1, h.ack.stream_seq - 1))
        start, before = h.ack.stream_seq, h
    return [(low, high) for low, high in out if low <= high]


def _lane(key: str) -> str:
    """The lane of a key of the hello's `since`, as `_last_seq` and `_stale` name it."""
    return f"hu.{key.removeprefix(HU_SINCE)}" if key.startswith(HU_SINCE) else key


def _person_of(d: _Delivery) -> PersonMessage:
    """A person's event of a delivery, decoded strictly, with its headers' times (with_times)."""
    return with_times(decode_person(d.data), d.times)


def _backlog_item(d: _Delivery) -> backlog.Item:
    """The backlog's view of a delivery (RT-6.65): kind, the ask it bears on, the emoji or choice; `UNREAD` for
    one that does not decode, `OTHER` for a remark that does not: it is discarded, the others count (step 4)."""
    seq = d.ack.stream_seq
    try:
        if d.answer:
            return _answer_item(d)
        if d.remark:  # judged as a thread reply to its ask (RT-6.65)
            return backlog.Item(seq, d.anchor, backlog.POST, decode_console_remark(d.data).ask, payload=d,
                                at=d.ack.time, remark=True)
        m = _person_of(d)
    except MessageError:
        if d.remark:  # a remark that does not decode approves nothing: it is read, and dropped when it is handed on
            return backlog.Item(seq, d.anchor, backlog.OTHER, payload=d, at=d.ack.time)
        # it may have ended an answer of its person, never anybody else's: the others need not wait for it
        return backlog.Item(seq, d.anchor, backlog.UNREAD, payload=d, at=d.ack.time)
    target = m.root if m.kind == "post" else m.ref
    return backlog.Item(seq, d.anchor, m.kind, target or 0, m.emoji or "", payload=d, at=d.ack.time)


def _off_event(d: _Delivery, off: str) -> PersonEvent | None:
    """A held post from while no process ran as the port is handed it (RT-6.65 step 8); None for one that does
    not decode, which the hand-over drops."""
    try:
        return PersonEvent(d.channel, d.anchor, d.ack.stream_seq, d.ack.time, _person_of(d), True, off)
    except MessageError:
        return None


def _answer_item(d: _Delivery) -> backlog.Item:
    """A console answer's item: its choice as the reaction it stands for (RT-6.11 step 8)."""
    if _is_verdict(d.data):
        return backlog.Item(d.ack.stream_seq, d.anchor, backlog.OTHER, payload=d, at=d.ack.time)
    got = decode_console_answer(d.data)
    return backlog.Item(d.ack.stream_seq, d.anchor, backlog.ANSWER, got.ask, a2a.console_reaction(got.choice),
                        payload=d, at=d.ack.time, signed=bool(got.proof))


class NatsBus:
    def __init__(self, settings: NatsSettings, login: LoginLike, owner: str, on_event: EventCallback,
                 *, heartbeat_sec: float = HEARTBEAT_SEC, gap_reconnect_sec: float = GAP_RECONNECT_SEC,
                 connect_timeout: float = 5.0, renew_sec: float = RENEW_SEC,
                 send_wait_sec: float = SEND_WAIT_SEC, member_renew_sec: float = MEMBER_RENEW_SEC,
                 on_fatal: FatalCallback | None = None, on_person: PersonCallback | None = None,
                 on_notice: NoticeCallback | None = None, session: str = "",
                 since: Mapping[str, tuple[int, int]] | None = None) -> None:
        """`since` (#213, RT-6.35 step 3) is the hand-over cursor the host derives from its
        read mark: channel -> (last stream sequence it HANDED to the agent, that post's
        server time in ms). It goes into the first CONNECT beside `@presence`, so the login
        service restarts that consumer one message later and a post still queued when the
        process was killed is delivered again rather than lost. The time is the stream-reset's
        second sign: a recreated BUS stream delivers newer messages, a start by time replays
        older ones. This class keeps no file; the read mark is the host's record."""
        for what, v in (("bus", settings.bus), ("presence", settings.presence),
                        ("stats", settings.stats), ("request", settings.req)):
            if not PREFIX_RE.fullmatch(v) or v == DELIVER:
                raise ValueError(f"invalid {what} prefix")
        if len({settings.bus, settings.presence, settings.stats, settings.req}) != 4:
            raise ValueError("the bus, presence, stats and request prefixes must differ")
        for url in settings.servers:
            _check_server(url)
        _schemes(settings.servers)  # one scheme per pool, also for settings built around the check
        self._s = settings
        self._login = login
        self._owner = owner
        self._on_event = on_event
        self._on_fatal = on_fatal
        self._on_person = on_person
        if session and not SESSION_RE.fullmatch(session):
            raise ValueError("the session part is not 26 lower-case base32 characters")
        self._session = session  # #163: the session's own part of the name, when the key is shared
        self._on_notice = on_notice
        # Notices already told (replay, redelivery): (anchor, kind, sid, iat) -> monotonic.
        self._notice_seen: dict[tuple[str, str, str, float], float] = {}
        self.on_person_gap: Callable[[str], None] | None = None  # a gap on a person's consumer (RT-6.42)
        # RT-6.35 step 3a: posts of a lane may be missing in these stream sequences; and those after the first number up to
        # the second one came (whether any such range after the first is left)
        self.on_gap: Callable[[str, list[tuple[int, int]]], None] | None = None
        self.on_gap_over: Callable[[str, int, int], bool] | None = None
        self.on_synced: Callable[[], None] | None = None  # the presence replay read again (#1401)
        # A presence or claim message was read: the crown view may have changed (#1806).
        self.on_presence_read: Callable[[], None] = _nothing
        # A person's direct message to this agent (plan B piece 10, RT-6.13): `where` is DM_SINCE.
        self.on_person_dm: PersonCallback | None = None
        # RT-6.67 step 9: whoever reads that lane makes a person's direct message the agent's event `dm`; the
        # presence says so (`person_dm`). The port sets it; a bus without one states nothing.
        self.person_dm = False
        # RT-6.47 step 13: the bridge says it did not write a post of this agent to Mattermost.
        self.on_mirror_refused: Callable[[refusals.Refusal], None] | None = None
        # A person's answer from the console on the people consumer (RT-6.11 step 8).
        self.on_answer: AnswerCallback | None = None
        self.on_remark: Callable[[RemarkEvent], Awaitable[None]] | None = None  # RT-6.11 step 14
        # A person's answer to a permission prompt, on the same subject (RT-6.13 step 11).
        self.on_verdict: VerdictCallback | None = None
        self._drops = DropLog(log)  # console answers' drops: once a minute per reason and home
        self._heartbeat_sec = heartbeat_sec
        self._gap_sec = gap_reconnect_sec
        self._connect_timeout = connect_timeout
        self._renew_sec = renew_sec
        self._send_wait = send_wait_sec
        self._member_renew_sec = member_renew_sec
        self._name: str | None = None
        self._nc: NatsClient | None = None
        self._connected = False
        self._stopping = False
        self._fatal: NatsBusError | None = None
        self.login_refused = False  # NATS refused the last connect's credential (#1316)
        self.too_large = False  # the last connect's CONNECT was over the server's max_control_line (#1447)
        self.outage = outage.Outage()  # #1419: since when this running bus has no connection
        self._wake = asyncio.Event()
        self._login_comes = False  # the supervisor took the wake, and the new connection is not there yet
        self._ready = asyncio.Event()  # cleared during a planned reconnect: sends wait for it
        self._ready.set()
        self._planned = False
        # #1363 (RT-6.35 step 3a): the previous connection of this process was lost, not renewed
        # on schedule; the hello says so until a connection has logged in and subscribed, and only
        # once one has stood in this process (`_stood`): a first connect that failed lost nothing
        self._lost = False
        self._stood = False
        # #1615: agent -> `exp` of the attestation said to be outlived (_note_stale_records)
        self._stale_noted: dict[str, float] = {}
        # #1350 (RT-6.54 step 3): this connection's login is a later one of the process and no new
        # session, so a trust delivery with consumer sequence 1 proves a login service that makes
        # the trust consumer anew at every login (follow.replayed)
        self._later_login = False
        # the newest BUS stream sequence handed to the agent in this process, on any consumer
        self._bus_handed = 0
        self._tasks: list[asyncio.Task[None]] = []
        self._renew_task: asyncio.Task[None] | None = None
        self._gap_task: asyncio.Task[None] | None = None
        self._presence_gap_timer: asyncio.TimerHandle | None = None  # for the window's end
        self._send_lock = asyncio.Lock()
        self._denied: list[str] = []  # subjects the server refused a publish on
        self._gaps = GapTracker()
        self._last_gap_reconnect = -1e18
        self._last_presence_gap = -1e18  # the last reconnect for a presence gap (PRESENCE_GAP_SEC)
        self._close_chosen = False  # the bus closes the connection itself (a presence gap): no quick abort
        self._last_flush_reconnect = -1e18  # storm control for flush-triggered reconnects
        self._flush_task: asyncio.Task[None] | None = None
        self._given_up = False  # `_nc` was given up by _give_up: open, maybe, but its flushes prove nothing
        # RT-6.59 step 2: whether the session is leaving, so that stop() comes next; None: never known
        self.left_source: Callable[[], bool] | None = None
        self._last_echo_reconnect = -1e18
        self._echo_backoff = 0.0  # the wait after an echo reconnect that brought no echo back; 0: none yet
        self._feeds_denied: set[str] = set()  # of _HOME_FEEDS, what this connection's credential denies
        self._stale: set[str] = set()  # channels with a gap, dropped until the reconnect
        # RT-6.35 step 3a: the lanes whose consumers this login makes anew -> the start its hello named (0: the marker's)
        self._named: dict[str, int] = {}
        self._gap_tries: dict[str, _GapTry] = {}
        self._cuts = ""  # this login's id, which its channel record echoes from 0.133.0 on
        self._cut_for: str | None = None  # that id, once a record echoed it; "" the newest has none, None not known yet
        self._cut_known = asyncio.Event()  # `_cut_for` is known
        self._no_record = False  # no record came within RECORD_WAIT_SEC: nothing waits for one again
        # lanes whose gap stayed before this login's record came -> its ranges
        self._gaps_owed: dict[str, list[tuple[int, int]]] = {}
        self._gap_held: dict[str, dict[int, _Held]] = {}  # lane -> what was dropped for its try, by stream sequence
        self._gap_shown: set[str] = set()  # lanes whose gap stays, seen at the delivery `_gap_skips` looks at
        self._gap_rereads: dict[str, int] = {}  # lane -> the start it is read again whole from, while a range is left there
        self._gaps_left: dict[str, float] = {}  # lane -> since when (epoch s) events of it may be missing for good
        # channel (or "@dm") -> last stream sequence handed to the agent: the host's read mark
        # at the start (#213), and this process's own hand-overs since (a reconnect)
        self._last_seq: dict[str, int] = {}
        self._lapses: list[tuple[str, BacklogItem, float, Pin | None]] = []  # the lapses the asks file does not hold yet
        self._gap_asks: dict[str, list[int] | None] = {}  # `answered_asks` at a channel's verdict (`_late_gaps`)
        self._lanes: dict[str, asyncio.Lock] = {}  # `hu.<channel>` -> held while one of its live events is handed on
        self._live_tries: dict[str, _LiveTry] = {}  # `hu.<channel>` -> its live event not handed on yet
        # channel (or `@dm`) -> the server time of the message whose sequence is in
        # `_last_seq`, in integer milliseconds (as the read mark and a post's create_at hold
        # it): the stream-reset's second sign (#213)
        self._last_time: dict[str, int] = {}
        for key, pair in (since or {}).items():
            # Only a channel name or the DMs can be a `since` key: anything else (a person's
            # `hu.<channel>`, `@presence`, junk) is never sent. The port's cursor names channels
            # only (it drops DMs, `_on_event`); `@dm` reaches this from a reconnect within the
            # process, where the bus has seen the DMs itself.
            if not (isinstance(pair, tuple) and len(pair) == 2):
                continue
            seq, at = pair
            if ((key == DM_SINCE or CHANNEL_RE.fullmatch(key))
                    and isinstance(seq, int) and 0 < seq < 1 << 63
                    and isinstance(at, int) and at > 0):
                self._last_seq[key] = seq
                self._last_time[key] = at
        self._own_attested = False  # this process saw an own attestation, fresh or not (RT-6.42 step 9a)
        self._unjudged_since = 0.0  # since when people's events lack it on this connection, monotonic; 0.0: they do not
        self._overdue_at: dict[str, float] = {}  # channel -> when `_overdue` last looked, monotonic
        self._server_now = 0.0  # the newest server timestamp seen: the host's "now"
        self._server_now_mono = 0.0  # the monotonic clock when it was seen (for _iat)
        self._newest_stamp = (0.0, 0.0)  # RT-6.42 step 9a: the stamp that says best how late it is, and `steady()` with it
        # RT-6.13 step 7: the own presences this connection sent and whose echo is not here yet: the id in
        # their header -> the host's monotonic, wall and steady (`steady`) clock just before the sending
        self._sendings: OrderedDict[str, tuple[float, float, float]] = OrderedDict()
        # ... and the last echo of one: the server's stamp, those two clocks of its sending, and the wall
        # clock when it came; a stamp of 0.0: none on this connection
        self._echo = (0.0, 0.0, 0.0, 0.0)
        self._last_prune = 0.0
        self._presence: dict[str, tuple[float, str]] = {}
        self._owners: dict[str, str] = {}  # agent -> owner its presence subject names (RT-6.37)
        self._presence_seq: dict[str, tuple[int, float]] = {}  # agent -> (stream sequence, server time)
        self._bots: dict[str, str] = {}  # agent -> Mattermost bot its presence names (RT-6.37)
        # agent -> (stream sequence, server time, record): the newest bot record of the bridge
        self._bot_records: dict[str, tuple[int, float, BotRecord]] = {}
        # agent -> the card its newest presence states (the roster's usage and version)
        self._cards: dict[str, PresenceCard] = {}
        # agent -> (stream sequence, server time, record): the newest attestation of the login service
        self._attest: dict[str, deque[tuple[int, float, Attestation]]] = {}
        # A valid attestation was seen in this process: the login service writes them, and
        # from then on no NATS sender is judged by name again until a restart (ADR-016).
        self._records_on = False
        self._bot = ""
        self._bot_name = ""  # the bot's username, stated in the presence for people (ADR-015)
        # the HELLO card's data for the presence (RT-6.37, ADR-015); None sends none
        self.card_source: Callable[[], PresenceCard | None] | None = None
        # Plan B piece 3 (#244): whether this session's home runs agent DMs over NATS, stated
        # in every presence the bus sends; the MCP server sets it. None or a failing source
        # states nothing, which every sender reads as "stay on Mattermost".
        self.dm_source: Callable[[], bool] | None = None
        # RT-6.54 step 8: (follows, pinned) of this host for its home, stated in every presence
        self.trust_source: Callable[[], tuple[bool, bool]] | None = None
        self._adhoc_stated = False  # RT-6.62 step 10: what _watch_level read last
        self._reviewers_stated: str | None = None  # RT-6.70 step 8: what _watch_level read last
        self._trust_flags: dict[str, tuple[bool, bool]] = {}
        from . import everpinned, ownerkeys  # RT-6.55: which owner's key list record counts at this host

        ownerkeys.bind(self._own_owner_anchor, self._own_login)
        everpinned.bind(self._key_list_word)
        from . import approvallevel  # RT-6.52 step 12: the home whose level of signed approvals holds

        approvallevel.bind(self._level_home)
        from . import pattern  # ADR-026 point 3: the session's own attestation, by which a pattern record counts

        pattern.bind(self._pattern_attestation)
        from . import roleholder  # RT-6.70: the wishes and role records of the home, and the holder's writes

        roleholder.bind(self)
        from . import reviewhost  # RT-6.70 step 6: this agent's review role, echoed in its presence

        reviewhost.bind(self)
        # Plan B piece 9: the status the bridge shows for this agent, stated in every presence
        # (`shown`); None or a failing source states none, and the bridge shows nothing of it.
        self.shown_source: Callable[[], Mapping[str, Any] | None] | None = None
        # RT-6.52 step 13: the open asks that need no signature at a level, stated in every presence
        # beside that level, read in a thread; the MCP server sets it, None states none.
        self.waived_source: Callable[[Any], list[str]] | None = None
        self._presence_soon = asyncio.Event()  # presence_soon: the heartbeat sends now
        self._open_presences = 0  # the presences _open has set out to send: each covers the asks before it
        self._dm: dict[str, bool] = {}  # agent -> its newest presence states DMs over NATS
        # agent -> its newest presence states that it reads its DM lane (RT-6.36 step 7): a
        # sender without a Mattermost path of its own may DM it over NATS
        self._dm_lane: dict[str, bool] = {}
        # The open asks for the ask record (RT-6.43 step 5): the MCP server sets it; `human` is the asked human's username, mapped here through
        # the own attestation. None publishes no record.
        self.ask_source: Callable[[], Iterable[OpenAsk]] | None = None
        # The asks the record at a clean bye keeps for the console (#1547, RT-6.43 step 5): the MCP
        # server's own open asks under 24 h; None sends the empty list of before.
        self.bye_ask_source: Callable[[], Iterable[OpenAsk]] | None = None
        # #1265: the unsigned answers this host dropped, for the hint record; None: no record.
        self.hint_source: Callable[[], list[askhint.AskHint]] | None = None
        self._hint_sent: tuple[askhint.AskHint, ...] | None = None  # the hints of the last record
        self._hint_sent_at = 0.0  # monotonic
        # #1881: the answers this host refused, for the refused record of its own; None: no record.
        self.refused_source: Callable[[], list[askrefused.Refused]] | None = None
        self._refused_sent: tuple[askrefused.Refused, ...] | None = None  # the notes of the last record
        self._refused_sent_at = 0.0  # monotonic
        self._ask_now = asyncio.Event()
        self._ask_sent: tuple[OpenAsk, ...] | None = None  # the asks of the last record published
        self._ask_sent_at = 0.0  # monotonic
        self._ask_failed: tuple[tuple[OpenAsk, ...], float] | None = None  # (asks, retry after)
        self._ask_cut: frozenset[str] = frozenset()  # the asks the last record published marks cut
        # The asks whose full card went out (#667 part 2): when last (monotonic), and whether the
        # second copy did (#1767).
        self._cards_sent: dict[str, tuple[float, bool]] = {}
        self._card_again_at = 0.0  # no card is sent again before this (monotonic)
        self._cards_refused_until = 0.0  # no card publish before this (monotonic) after a refusal
        self._cards_refused_logged = False
        self._states_refused_until = 0.0  # #1295: no ask state publish before this after a refusal
        self._machine_refused_until = 0.0  # #1623: no machine record before this after a refusal
        self._machine_sent_at: float | None = None  # #1623: when the machine record last went out
        self._machine_task: asyncio.Task[None] | None = None  # #1623: its publish once a connection stands
        self._loop: asyncio.AbstractEventLoop | None = None  # the bus's loop, for asks_changed
        self._synced = False
        self._synced_at = 0.0  # time.monotonic() when it last turned True (#1420)
        self._presence_read = False  # True once the stored presence stream was read (a new session says so in its hello)
        self._memberships: list[str] = []  # channels this bus announces its membership of
        self._member_task: asyncio.Task[None] | None = None
        self._member_now = asyncio.Event()  # set at each (re)connect: announce again
        self._members: dict[str, dict[str, tuple[int, float]]] = {}  # channel -> agent -> (stream sequence, server time)
        self._claims: dict[str, dict[str, int]] = {}
        self._claim_at: dict[tuple[str, str], float] = {}  # (channel, agent) -> server time of the claim
        self._claim_flags: dict[tuple[str, str], tuple[bool, str]] = {}  # (channel, agent) -> (take, to) of it
        # (channel, agent) -> server time of its newest claim or renewal: a renewal keeps the
        # claim's place (`_claim_at`) and moves only this (RT-6.38 step 1)
        self._claim_seen: dict[tuple[str, str], float] = {}
        # channel -> (holder, taker, server time): the last handover a holder's re-claim named
        # (RT-6.38 step 12), recorded only when its sender held the crown just before it.
        self._handovers: dict[str, tuple[str, str, float]] = {}
        # #618: the channels whose handover's taker took after it: a plain claim of that taker
        # afterwards (its own release) ends the handover, so a later take does not count it again
        self._handover_taken: set[str] = set()
        # #1573 (RT-6.38 step 1): (channel, agent) -> (server time, stream sequence) of its crown claim's
        # withdrawal, kept MAX_AGE_SEC, so a late claim from before it does not count again
        self._withdrawn: dict[tuple[str, str], tuple[float, int]] = {}
        self._presence_cseq = 0  # the presence consumer's last delivery number: a lower one is a consumer made anew
        # that delivery's (delivery number, stream sequence, server time): the same again is a duplicate
        self._presence_last: tuple[int, int, float] = (0, 0, 0.0)
        # The login said lost: its first presence delivery is no jump (_presence_order, #1401)
        self._presence_after_loss = False
        self._own_echo = time.monotonic()  # when this agent's own presence last came back (monotonic, never server time)
        self._own_echo_wall = time.time()  # the same moment by the wall clock, which runs on through a sleep (#539)
        self._open_wall = self._own_echo_wall  # when the current connection was set up (#1363)
        # ADR-032 point 4: anchor -> (stream sequence, server time, record); None: a message there
        # that does not decode: no approver, fail closed.
        self._anchors: dict[str, tuple[int, float, AnchorRecord | None]] = {}
        # channel -> (stream sequence, server time, exp) of the bridge's signal; exp 0: none
        self._bridge_signal: dict[str, tuple[int, float, float]] = {}
        # #1295: the ask state records of the agents of this agent's granted channels, by agent:
        # (stream seq, server time, exp, asks); the newest by the server's order counts
        self._ask_states: dict[str, tuple[int, float, float, list[askstate.AskState]]] = {}
        # channel -> the bot prefix its newest signal that had one named (RT-6.36 step 4); kept
        # when a later signal has none or the signal runs out: the copies made stay in the channel
        self._bridge_prefix: dict[str, str] = {}
        self._bridge_pieces: dict[str, frozenset[int]] = {}  # channel -> plan B pieces its signal names
        # home -> (stream sequence, server time, record) of the goal records (RT-6.46), as the
        # goals consumer delivers them: last per subject, so a new session reads the current one
        self._goal: dict[str, tuple[int, float, dict[str, Any]]] = {}
        # RT-6.39 step 6: the channel record of this credential (stream sequence, server time,
        # channel -> Mattermost id); None until one was read.
        self._chan_record: tuple[int, float, dict[str, str]] | None = None
        # RT-6.50 step 8: (stream seq, server time, closed homes, exp) of the newest home state record
        self._home_state: tuple[int, float, tuple[ClosedHome, ...], float] | None = None
        self._chan_event = asyncio.Event()
        # RT-6.10 step 8: the verdict on the own home (HOME_*), kept over a reconnect until the next
        # credential's records are read, and the records (stream sequences) it was made from.
        self._home_grant = ""
        self._home_judged: tuple[int, int] | None = None
        self._home_known = asyncio.Event()
        self._opened_at = 0.0  # when the connection was made (monotonic): its credential's age
        self._reconnect = reconnect.Schedule()  # the waits of this outage (#1819, RT-6.36 step 2)
        self._up_at = 0.0  # when the standing connection was logged in and subscribed (monotonic); 0: none
        self._dial_at = 0.0  # when the latest dial began (monotonic): a close soon after is a fast one
        self._looks_until = 0.0  # till when a missing home is looked for sooner; 0: not (any more)
        self._client_ip = ""  # this host as the server's INFO last named it; never logged
        self.on_home_grant: Callable[[str], None] | None = None  # the verdict changed (the port)
        # The guests and the lobby of the settings the last judged channel record names, with their chat
        # ids; None before the first. Judged with the home, so the port never sees one without the other.
        self.other_grants: dict[str, str] | None = None
        self.on_other_grants: Callable[[], None] | None = None  # they changed (the port)

    def __repr__(self) -> str:
        return f"NatsBus(name={self._name!r}, connected={self._connected})"

    def agent_ok(self, name: str) -> bool:
        """Whether `name` is an agent's name on this bus (#274): agent_ok with the
        configured prefixes reserved too."""
        s = self._s
        return agent_ok(name, frozenset(x.lower() for x in (s.bus, s.presence, s.stats, s.req)))

    @property
    def name(self) -> str:
        if self._name is None:
            self._name = agent_name(self._owner, self._login.nkey().public_key, self._s.name_prefix,
                                    session=self._session)
        return self._name

    @property
    def connected(self) -> bool:
        """Whether a connection is open now (False while a reconnect is under way)."""
        return self._connected and self._nc is not None

    @property
    def fatal(self) -> NatsBusError | None:
        """The error that stopped the bus for good (a NameMismatch), else None."""
        return self._fatal

    @property
    def channels(self) -> list[str]:
        out: list[str] = []
        wanted = [self._s.home, *self._s.guests]
        if self._s.lobby:
            wanted.append(self._s.lobby_channel)
        for ch in wanted:
            if ch and ch not in out:
                out.append(ch)
        return out

    def since(self) -> dict[str, tuple[int, int]]:
        """The hand-over cursor: channel (and `@dm`) -> (last stream sequence handed to the
        agent, that message's server time in ms). The first CONNECT sends the sequences so the
        login service restarts each consumer one message later; the time stays here for the
        stream-reset check (RT-6.35 step 3, #213)."""
        out: dict[str, tuple[int, int]] = {}
        for ch in [*self.channels, DM_SINCE]:
            if self._last_seq.get(ch):
                out[ch] = (self._last_seq[ch], self._last_time.get(ch, 0))
        return out

    backlog: Backlog | None = None  # RT-6.65: set by the port before `start`
    # RT-6.65 step 4: set once the session knows its own asks; None (no server behind the port): nothing to wait for
    asks_known: asyncio.Event | None = None
    agent_has: Callable[[str, BacklogItem], bool] | None = None  # RT-6.65 step 4: `Backlog.agent_has`
    may_count: Callable[[str], bool] | None = None  # RT-6.65 step 4: `Backlog.may_count`
    open_asks: Callable[[], dict[str, list[int]]] | None = None  # channel -> the sequences of its open asks, from then on
    _backlog_task: asyncio.Future[None] | None = None
    _backlog_busy = False  # a tick hands a verdict on: another one waits for it, a delivery is held meanwhile
    _backlog_kick: asyncio.Event | None = None  # a held delivery wakes `_backlog_wait` (RT-6.65 step 4)
    # RT-6.65 step 4: the verdicts `due` gave and not yet handed on, the current channel's rest first; a tick that
    # broke off with an error leaves them here, and the next tick goes on with them before it asks `due` again. After
    # a `stop` this bus ticks no more (the port builds a new one): the durable position stays before the rest, and
    # the next bus or process reads it again
    _backlog_left: list[_Verdict] | None = None
    _backlog_fails: _BacklogFails | None = None  # None: the last tick succeeded, or none ran yet
    _backlog_tries: _Tries | None = None  # the entry whose callback failed last
    _backlog_skips: tuple[Skipped, ...] = ()  # one per channel, for as long as this bus lives
    _dm_failed: frozenset[int] = frozenset()  # people's direct messages whose hand-over failed, by stream sequence
    # RT-6.65 step 4: whether an event bears on an open ask of the session's now, asked of the port at each such try
    bears_on_ask: Callable[[str, BacklogItem], bool] | None = None
    # RT-6.65 step 4: an event was given up at that time (epoch s): the asks open then that it bears on lapse; False
    # while the asks file does not say so
    lapse_ask: Callable[[str, BacklogItem, float], bool] | None = None
    # RT-6.65 step 4: the open asks of the session in a channel, by stream sequence, that the agent holds an answer to;
    # None while nobody can tell
    answered_asks: Callable[[str], list[int] | None] | None = None
    # RT-6.65 step 4: those of them to which it holds a yes of that person; None while nobody can tell
    yes_of: Callable[[str, str], list[int] | None] | None = None

    def _backlog_cuts(self) -> str:
        """The hello's `cuts`: a new id for each login, a reconnect's too, while the backlog waits for its
        verdict (RT-6.65 step 1): a record of an earlier login never matches again."""
        b = self.backlog
        if b is None:
            return ""
        b.alive()
        cuts = b.next_cuts(getattr(self, "_open_wall", 0.0) or time.time())
        if cuts and self._backlog_task is None:
            self._backlog_kick = asyncio.Event()
            self._backlog_task = asyncio.ensure_future(self._backlog_wait())
            self._tasks.append(self._backlog_task)
        return cuts

    def _backlog_since(self) -> dict[str, tuple[int, int]]:
        """The backlog's people starts, in each hello while it waits for its verdict (RT-6.65 step 1)."""
        b = self.backlog
        if b is None or not b.cuts_id:
            return {}
        return {HU_SINCE + ch: (seq, 0) for ch, seq in b.starts().items() if b.holds(ch) and ch in self.channels}

    async def _backlog_wait(self) -> None:
        """Evaluates the backlog as soon as it can be, at the latest at backlog.SETTLE_SEC: every BACKLOG_TICK_SEC
        and at once for a held delivery (`_backlog_kick`). Only this task hands a verdict on, never the
        subscription's callback, which nats-py cancels at a connection's close (RT-6.65 step 4). An unexpected
        error in a tick ends no hand-over: it is logged by its type only, once until a tick succeeds, and the next
        tick goes on; a cancellation (`stop`) is no `Exception` and ends the task. No verdict before the session
        knows its own asks (`_knows_asks`), not at SETTLE_SEC either."""
        await self._knows_asks()
        b, kick = self.backlog, self._backlog_kick
        if b is not None:
            await self._reads_asks(b)
        failed: type[Exception] | None = None
        while b is not None and not b.settled.is_set():
            if kick is None:
                await asyncio.sleep(BACKLOG_TICK_SEC)
            else:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(BACKLOG_TICK_SEC):  # as the heartbeat's wait
                        await kick.wait()
                kick.clear()
            try:
                await self._backlog_tick()
            except Exception as e:  # the type only: a message may carry a post's text
                if type(e) is not failed:
                    log.warning("backlog: a hand-over tick failed (%s), the next one goes on", type(e).__name__)
                failed = type(e)
                self._backlog_failed(failed.__name__)
            else:
                failed = self._backlog_fails = None

    def _backlog_front(self) -> tuple[str, int]:
        """The channel handed on now and the stream sequence of its first entry not handed on yet: 0 with none
        left, ("", 0) while no verdict waits (a tick that fails before `due` gave one)."""
        if not self._backlog_left:
            return "", 0
        ch, keep, dropped = self._backlog_left[0]
        return ch, min((i.seq for i in (*keep, *dropped)), default=0)

    def _backlog_failed(self, error: str) -> None:
        """Counts a failed tick; another front entry than the last failure's starts the count anew."""
        was, front = self._backlog_fails, self._backlog_front()
        if was is None or was.front != front:
            was = _BacklogFails(front, error, time.time(), 0)
        self._backlog_fails = was._replace(error=error, times=was.times + 1)

    def backlog_stuck(self) -> Stuck | None:
        """For bus_info (RT-6.65 step 4, #1749), once the same front entry failed BACKLOG_STUCK_AFTER times in a
        row; None before that and as soon as the entry is handed on, also while the tick that did it still runs."""
        fails = self._backlog_fails
        if fails is None or fails.times < BACKLOG_STUCK_AFTER or fails.front != self._backlog_front():
            return None
        return Stuck(fails.front[0], fails.error, fails.since)

    def backlog_skipped(self) -> tuple[Skipped, ...]:
        """For bus_info (RT-6.65 step 4): what this bus skipped, live events too, per channel."""
        return self._backlog_skips

    def gaps_left(self) -> dict[str, float]:
        """For bus_info (RT-6.35 step 3a): the lanes of which events may be missing -> since when, epoch s."""
        return dict(self._gaps_left)

    async def _knows_asks(self) -> None:
        """Waits until the session has its name and can read its asks (RT-6.65 step 4). Until then nothing a person
        sent is judged or counts as handed; a `stop` before it leaves the durable position before it."""
        if self.asks_known is not None:
            await self.asks_known.wait()

    async def _reads_asks(self, b: Backlog) -> None:
        """The session's open asks, for the verdict. While they cannot be read there is none, and they are read again
        every tick, up to ASKS_READ_SEC: then any post may be an open ask (`Backlog.asks_unread`)."""
        until, said = time.monotonic() + ASKS_READ_SEC, False
        while self.open_asks is not None:
            try:
                return b.knows(self.open_asks())
            except (OSError, UnicodeError) as e:
                if not said:
                    log.warning("backlog: the session's asks cannot be read (%s): what people wrote waits", type(e).__name__)
                said = True
            if time.monotonic() >= until:
                b.asks_unread = True
                return None
            await asyncio.sleep(BACKLOG_TICK_SEC)

    # RT-6.42 step 9a: a channel's people's events that wait past backlog.SETTLE_SEC; an earlier yes may lapse
    on_people_overdue: Callable[[str, list[BacklogItem]], None] | None = None

    def _unjudged(self) -> bool:
        """RT-6.42 step 9a: whether nobody can be judged now: the session's own attestation, which names whom it trusts,
        is not there. A login service that writes none is waited for only until the stored presences are read."""
        waits = self.attestation_of(self.name) is None and (
            self._own_attested or self._records_on or (self.synced_for() or 0.0) < PEOPLE_GRACE_SEC)
        self._unjudged_since = (self._unjudged_since or time.monotonic()) if waits else 0.0
        return waits

    def _unjudged_long(self) -> bool:
        return 0.0 < self._unjudged_since <= time.monotonic() - backlog.SETTLE_SEC

    @property
    def people_overdue(self) -> bool:
        """What people send waits, and has for backlog.SETTLE_SEC (bus_info, RT-6.42 step 9a)."""
        return self._unjudged() and self._unjudged_long()

    def people_wait(self, bounded: bool) -> bool:
        """RT-6.42 step 9a in the inbox: what people sent stays queued, but for a `bounded` one past the bound."""
        return self._unjudged() and not (bounded and self._unjudged_long())

    def people_queued(self, channel: str, items: list[BacklogItem]) -> None:
        """What stays queued in the inbox: past the bound an earlier yes lapses, as `people_known` has it."""
        if self.people_overdue:
            self._overdue(channel, lambda: items, "queued")

    async def people_known(self, d: _Delivery | None = None, *, bounded: bool = False) -> bool:
        """RT-6.42 step 9a: people's answers wait for the session's own attestation (`_unjudged`): the event `d`, and in
        order what its consumer brings after it. Past backlog.SETTLE_SEC an earlier yes may lapse (`on_people_overdue`),
        and only a `bounded` one (a direct message) goes on without.
        False: the connection `d` came on is gone; its cursor stays before it, and the next one brings it again."""
        nc = self._nc
        if d is not None and self._unjudged():
            self._last_seq.setdefault(d.key, d.ack.stream_seq - 1)  # the next hello starts at it, whatever other lanes got
            if self.backlog is not None and not bounded:
                self.backlog.begin(d.channel, d.ack.stream_seq - 1, d.at / 1000)  # and so does the next process
        while self._unjudged():
            if self._unjudged_long():
                if d is not None and not bounded:
                    self._overdue(d.channel, lambda: [_backlog_item(d), *self._queued_behind(d)])
                if bounded:
                    return True
            await asyncio.sleep(PEOPLE_POLL_SEC)
            if d is not None and self._nc is not nc:
                return False
        return True

    def _overdue(self, channel: str, items: Callable[[], Iterable[BacklogItem]], where: str = "") -> None:
        """Tells `on_people_overdue` what waits, every BACKLOG_TICK_SEC. An error there never ends the wait: it is logged,
        and the next look tries again."""
        now = time.monotonic()
        if self.on_people_overdue is None or now < self._overdue_at.get(channel + where, 0.0) + BACKLOG_TICK_SEC:
            return
        self._overdue_at[channel + where] = now
        try:
            held = list(items())
            for i in held:
                if i.kind == backlog.UNREAD:  # it may be a no (RT-6.65 step 4)
                    self._unread_lapses(channel, i)
            self.on_people_overdue(channel, held)
        except Exception as exc:  # noqa: BLE001
            self._drops.warn("overdue", channel, "nats bus: an earlier answer on %s did not lapse yet: %s", channel,
                             type(exc).__name__)

    def _queued_behind(self, d: _Delivery) -> list[BacklogItem]:
        """What nats-py holds of the people of `d`'s channel while `d` waits, only looked at: checked at its turn."""
        out = []
        for msg in [m for s in self._feeds() if s.subject == f"{DELIVER}.{self.name}.{d.key}"
                    for m in getattr(getattr(s, "_pending_queue", None), "_queue", ())]:
            ack, tokens = parse_ack(msg.reply, BUS_STREAM, f"{self.name}_hu_{d.channel}"), msg.subject.split(".")
            if ack is not None:
                out.append(_backlog_item(_Delivery(d.channel, d.key, owner_of_token(tokens[-1]), ack, msg.data,
                                                   tokens[1] == "ans", remark=tokens[1] == REMARK_TOKEN)))
        return out

    def _backlog_unjudged(self, b: Backlog) -> bool:
        """RT-6.42 step 9a for the backlog: no verdict, not at SETTLE_SEC either, while the own attestation is not there
        and the login service writes some."""
        if not (self._connected and self._unjudged()):
            return False
        if self._unjudged_long():
            for ch, items in b.held().items():
                self._overdue(ch, partial(list, items))
        return self._own_attested or self._records_on

    def _backlog_due(self, b: Backlog, ready: bool) -> list[tuple[str, list[BacklogItem], list[BacklogItem]]]:
        """The channels due now, each with what it keeps and what it drops; `_gap_at_verdict` before anything of it is
        handed on."""
        between = self._stood and not self._connected  # none between two logins
        due = [] if between or self._backlog_unjudged(b) else b.due(time.time(), ready, self._stale)
        for ch, _keep, _dropped in due:
            self._gap_at_verdict(b, ch)
        return due

    async def _backlog_tick(self) -> None:
        """Hands on what the evaluation keeps of each channel now due, and moves the cursor past the rest
        (RT-6.65 step 3): only once the record, the attestation and the presences are read."""
        b = self.backlog
        if b is None or b.settled.is_set():
            return
        if self._backlog_busy:
            return  # a running tick hands on what a delivery adds meanwhile (`_backlog_hand`)
        self._backlog_busy = True
        try:
            ready = self.attestation_of(self.name) is not None and self._presence_read
            b.agent_has, b.may_count = self.agent_has, self.may_count
            if (clock := self.server_clock()) > 0:  # RT-6.65 step 3: live by the server's clock, not the host's
                b.offset = clock - time.time()
            left = self._backlog_left = [*(self._backlog_left or ()), *self._backlog_due(b, ready)]
            while left:
                await self._backlog_hand(b, left)
            b.finish()
        finally:
            self._backlog_busy = False

    async def _backlog_hand(self, b: Backlog, left: list[_Verdict]) -> None:
        """The first channel's verdict in stream order, then what came meanwhile, until nothing more (`more` asked
        at least once, an empty verdict too): no new event overtakes the backlog, and the cursor never goes back.
        What is not handed on yet stays in `left[0]` (RT-6.65 step 4): a cancelled hand-over loses none of it."""
        ch, keep, dropped = left[0]
        await self._backlog_in_order(b, left)
        if self._backlog_back(left):
            return
        left[0] = (ch, *b.more(ch))
        if not (left[0][1] or left[0][2]):
            b.close(ch)
            left.pop(0)

    async def _backlog_in_order(self, b: Backlog, left: list[_Verdict]) -> None:
        """Hands on what the first verdict keeps and drops the rest in stream order, each taken out of its list once
        it is done; nothing more once the connection is lost (`_backlog_back`)."""
        ch, keep, dropped = left[0]
        kept = {id(i) for i in keep}
        off = await self._backlog_off(keep)
        for i in sorted([*keep, *dropped], key=lambda i: i.seq):
            if self._backlog_back(left):
                return
            if id(i) not in kept:
                self._backlog_drop(ch, i)
                dropped.remove(i)
                continue
            if b.no_more(ch, i):
                self._backlog_drop(ch, replace(i, unsure=True))
                keep.remove(i)
                continue
            if i.unsure:  # a reply on an open ask, or a withdrawal of what never arrived (`Backlog._lapsed`)
                self.lapses_unsure(ch, i)
            try:
                with handover.trying():
                    await self._hand_person(i.payload, replayed=not i.live, off=off.get(i.seq, ""), unheard=i.unheard)
            except handover.Failed as exc:
                self._backlog_skip(ch, i, exc.error)
            keep.remove(i)
            if not left:  # lost meanwhile
                b.passed(ch, i.seq)

    def _backlog_back(self, left: list[_Verdict], lost: bool = False) -> bool:
        """Without a connection (`lost`: it is gone now) what is `left` of the verdicts goes back to its channels, to be
        judged anew after the next login (RT-6.65 step 4): a person may have taken it back meanwhile. Whether nothing is
        left."""
        while left and (lost or (self._stood and not self._connected)):
            ch, keep, dropped = left.pop()
            if self.backlog is not None:
                self.backlog.again(ch, [*keep, *dropped])
        return not left

    def _backlog_drop(self, ch: str, i: BacklogItem) -> None:
        """The cursor passes `i`, which counts not."""
        if i.unsure:
            self.lapses_unsure(ch, i)
        self._handed(i.payload.key, i.payload.ack.stream_seq, i.payload.at)

    def lapses_unsure(self, ch: str, i: BacklogItem) -> None:
        """`i` may be its person's last word, an answer or a reply. Its ask lapses where the agent holds an earlier answer
        by now: neither holds for sure (RT-6.65 step 4, RT-6.11). An entry that cannot be read names no ask: `_unread_lapses`."""
        if i.kind == backlog.UNREAD:
            if not self._unread_lapses(ch, i):
                self._lapse_waits(ch, i, time.time())
        elif self.agent_has is not None and self.agent_has(ch, i):
            log.info("backlog: what a person wrote on an ask in ~%s may not be their last word: the ask lapses", ch)
            self._lapses_now(ch, i)

    def _unread_lapses(self, ch: str, i: BacklogItem) -> bool:
        """The entry `i` cannot be read, so it may have ended any yes its person gave in `ch` before it: in doubt the yes
        lapses, and with it each ask to which the agent holds one of theirs by now (RT-6.65 step 4, RT-6.11). False while
        nobody can tell which asks these are: looked for again (`_lapses_again`)."""
        held = self.yes_of(ch, i.anchor) if self.yes_of is not None else []
        for ask in held or ():
            if ask not in i.spared:
                log.info("backlog: something a person wrote in ~%s cannot be read: the ask they said yes to lapses", ch)
                self._lapses_now(ch, replace(i, target=ask))
        return held is not None

    def _backlog_skip(self, ch: str, i: BacklogItem, error: Exception) -> None:
        """The callback failed at `i`: raises its `error`, so the next tick tries `i` again, until it is given up
        (`_tried_enough`): then `i` is skipped and the cursor passes it (RT-6.65 step 4)."""
        front, was = (ch, i.seq), self._backlog_tries
        if was is None or was.front != front:
            was = _Tries(front, 0, time.monotonic())
        self._backlog_tries = now = was._replace(times=was.times + 1)
        if not self._tried_enough(ch, i, now.times, now.started):
            raise error
        fails = self._backlog_fails
        since = fails.since if fails is not None and fails.front == self._backlog_front() else time.time()
        self._skip(i.payload, type(error).__name__, since, now.times)

    def _tried_enough(self, ch: str, i: BacklogItem, times: int, started: float) -> bool:
        """Whether the event `i` of `ch`, which failed `times` times in a row since `started`, is tried no more: after
        BACKLOG_STUCK_AFTER, but one that bears on an open ask (`bears_on_ask`, asked anew at each try) only once
        ASK_LAPSES_SEC are over: it may end or change an answer, so its ask lapses (RT-6.11) before it is skipped. A
        console remark is never an answer. An ask lapses through it only when the agent does not get to read it: while
        it waits over 30 s (RT-6.42 step 9a), or when its handover is given up, as here."""
        if times < BACKLOG_STUCK_AFTER:
            return False
        on_ask = self.bears_on_ask is not None and self.bears_on_ask(ch, i)
        if on_ask and time.monotonic() - started < ASK_LAPSES_SEC:
            return False
        self._lapses_now(ch, i)
        return True

    def _lapses_now(self, ch: str, i: BacklogItem) -> None:
        """The ask `i` bears on lapses (RT-6.11); while the asks file does not say so it is tried again (`_lapses_again`)."""
        at = time.time()
        if any((where, was.seq, was.target) == (ch, i.seq, i.target) for where, was, _at, _pin in self._lapses):
            return  # waits already: its hand-over is tried again
        if self.lapse_ask is not None and not self.lapse_ask(ch, i, at):
            self._lapse_waits(ch, i, at)

    def _lapse_waits(self, ch: str, i: BacklogItem, at: float) -> None:
        """The durable position stays before `i` meanwhile, or where it is for one of no event (`_gap_lapses`)."""
        b = self.backlog
        self._lapses.append((ch, i, at, None if b is None else b.pin(ch, i.seq) if i.seq else b.hold(ch)))

    def _gap_at_verdict(self, b: Backlog, ch: str) -> None:
        """RT-6.65 step 4: where it is certain that people's events of `ch` are missing (`Backlog.gap`), a no or a
        withdrawal may be among them: the asks the agent holds an answer to lapse. Else they are noted, for a gap that
        is certain only later (`_late_gaps`)."""
        held = self._answered(ch)
        if b.gap(ch):
            self._gap_lapses(ch, held)
        else:
            self._gap_asks[ch] = held

    def _late_gaps(self) -> None:
        """The gaps that are certain only after the verdict, or after the lane went on (`_gap_stays`): the asks lapse
        whose answers the agent held then and holds still."""
        late = self.backlog.late_gaps() if self.backlog is not None else []
        if self._cut_for in ("", self._cuts):  # the record is there: this login's, or an older login service's
            late += self._gaps_told()
        for ch in dict.fromkeys(late):
            then, now = self._gap_asks.pop(ch, None), self._answered(ch)
            self._gap_lapses(ch, now if then is None or now is None else [a for a in now if a in then])

    def _gaps_told(self) -> list[str]:
        """What the record says of the gaps that stayed before it came: the channels whose people's gap is certain now."""
        owed, self._gaps_owed = self._gaps_owed, {}
        if not self._cut_for:  # it kept its numbers: nothing is missing
            self._gaps_were_none(owed)
            return []
        return [lane[3:] for lane in owed if lane.startswith("hu.") and not self._backlog_has(lane[3:])]

    def _gaps_were_none(self, owed: Mapping[str, list[tuple[int, int]]]) -> None:
        for lane, ranges in owed.items():
            self._gaps_left.pop(lane, None)
            self._gap_asks.pop(lane.removeprefix("hu."), None)
            for low, high in ranges:
                self._gap_ended(lane, low - 1, high)

    def _answered(self, ch: str) -> list[int] | None:
        return self.answered_asks(ch) if self.answered_asks is not None else []

    def _backlog_has(self, ch: str) -> bool:
        return self.backlog is not None and self.backlog.holds(ch)

    def _gap_lapses(self, ch: str, held: list[int] | None) -> None:
        """The asks `held` lapse; while nobody can tell which they are (None) they are looked for again (`_lapses_again`)."""
        if held is None:
            return self._lapse_waits(ch, BacklogItem(0, "", backlog.OTHER), time.time())
        if held:
            log.info("backlog: events of people in ~%s are missing: the asks answered there lapse", ch)
        for ask in held:
            self._lapses_now(ch, BacklogItem(0, "", backlog.POST, ask))

    def _gap_again(self, ch: str, i: BacklogItem) -> bool:
        """Whether it is known now which asks lapse by a gap in `ch`, or by the entry `i` that cannot be read; then they do."""
        if i.kind == backlog.UNREAD:
            return self._unread_lapses(ch, i)
        held = self._answered(ch)
        if held is None:
            return False
        self._gap_lapses(ch, held)
        return True

    def _lapses_again(self) -> None:
        """The lapses the asks file does not hold yet, tried again; once it does, the durable position may pass the
        event: until then the next process reads it again."""
        for entry in list(self._lapses):
            ch, i, at, pin = entry
            if self._gap_again(ch, i) if not i.target else self.lapse_ask is not None and self.lapse_ask(ch, i, at):
                self._lapses.remove(entry)
                backlog.let_go(pin)

    def _skip(self, d: _Delivery, error: str, since: float, times: int) -> None:
        """The cursor passes an event whose hand-over failed at every try; counted for bus_info."""
        ch = d.channel
        self._handed(d.key, d.ack.stream_seq, d.at)
        log.warning("nats bus: a person's event of ~%s is skipped, its hand-over failed %d times (%s)", ch,
                    times, error)
        self._count_skip(ch, error, since)

    def _count_skip(self, ch: str, error: str, since: float) -> None:
        was = next((s for s in self._backlog_skips if s.channel == ch), Skipped(ch, 0, error, since))
        now = was._replace(number=was.number + 1, error=error)
        self._backlog_skips = (*(s for s in self._backlog_skips if s.channel != ch), now)

    async def _hand_held(self, d: _Delivery) -> None:
        """A person's event dropped for a try that did not bring it. Its person may have said more since that is missing:
        an answer to an open ask counts not and its ask lapses, a reply on one goes on marked REPLY, as in a backlog that
        is not whole (RT-6.65 step 4). A console remark goes on marked CUT, as there. A remark is
        never an answer. An ask lapses through it only when the agent does not get to read it: while it waits over 30 s
        (RT-6.42 step 9a), or when its handover is given up. A no and a withdrawal only end an answer: they go on, as
        everything else does."""
        if d.remark:
            await self._hand_live(d, off=backlog.CUT)
            return
        await self._live_known(d)
        i = _backlog_item(d)
        if not self._answers_ask(d.channel, i):
            await self._hand_live(d)
            return
        self._lapses_now(d.channel, i)
        if i.kind == backlog.POST:
            await self._hand_live(d, off=backlog.REPLY)
            return
        self._handed(d.key, d.ack.stream_seq, d.at)
        self._live_over(d.key)

    def _answers_ask(self, ch: str, i: BacklogItem) -> bool:
        """Whether `i` is a reply on an open ask (`bears_on_ask`) or an answer to one that is no no and no withdrawal."""
        ends = i.kind == backlog.UNREACTION or (self.backlog is not None and self.backlog.is_no(ch, i))
        if not i.target or not (i.kind == backlog.POST or (i.answer and not ends)):
            return False
        return self.bears_on_ask is None or self.bears_on_ask(ch, i)

    async def _hand_live(self, d: _Delivery, off: str = "") -> None:
        """A live delivery, tried until the port took it or it is skipped, as an entry of the backlog (RT-6.65 step 4).
        It waits in the subscription's callback: nats-py runs a channel's one after the other, so what came later
        waits, and the cursor stays before it. The connection's close cancels it, and the next one brings it again.
        One that comes before the session has its name waits here for it first, kept as one that failed is."""
        t = await self._live_known(d)
        while True:
            try:
                with handover.trying():
                    await self._hand_person(d, replayed=t.replayed or bool(off), off=off)
                break
            except handover.Failed as exc:
                if self._live_failed(t, type(exc.error).__name__):
                    break
            await asyncio.sleep(BACKLOG_TICK_SEC)
        self._live_over(d.key)

    async def _live_known(self, d: _Delivery) -> _LiveTry:
        """The tries of `d`, once the session has its name."""
        t = self._live_try(d)
        if self.asks_known is not None and not self.asks_known.is_set():
            self._live_pin(t)
            await self._knows_asks()
        return t

    def _live_try(self, d: _Delivery) -> _LiveTry:
        """The tries of `d`: those a cancelled hand-over of the same event left, else new ones."""
        was = self._live_tries.get(d.key)
        if was is not None and (was.d.ack.stream_seq, was.d.at) == (d.ack.stream_seq, d.at):
            return was
        self._live_over(d.key)
        self._live_tries[d.key] = t = _LiveTry(d, self._late(d.ack.time))
        return t

    def _live_pin(self, t: _LiveTry) -> None:
        """No durable position passes the event from now on, and a channel without one gets the one before it."""
        ch, seq = t.d.channel, t.d.ack.stream_seq
        if self.backlog is not None and t.pin is None:
            self.backlog.begin(ch, seq - 1, t.d.at / 1000)
            t.pin = self.backlog.pin(ch, seq)

    def _live_over(self, key: str) -> None:
        if (t := self._live_tries.pop(key, None)) is not None and t.pin is not None:
            t.pin.settle()

    def _live_failed(self, t: _LiveTry, error: str) -> bool:
        """Counts a failed try; whether the event is skipped now (`_tried_enough`)."""
        ch = t.d.channel
        if error != t.error:
            log.warning("nats bus: person callback failed: %s", error)
        if t.times == 0:
            t.since, t.started = time.time(), time.monotonic()
            self._live_pin(t)
        t.times, t.error = t.times + 1, error
        if not self._tried_enough(ch, _backlog_item(t.d), t.times, t.started):
            return False
        self._skip(t.d, error, t.since, t.times)
        return True

    # RT-6.65 step 8 (#1645): the port judges the posts from while no process ran before any is handed on
    on_people_off: Callable[[list[PersonEvent]], Awaitable[None]] | None = None

    async def _backlog_off(self, keep: list[BacklogItem]) -> dict[int, str]:
        """Stream sequence -> backlog.OFF, backlog.CUT, backlog.TODAY or backlog.REPLY for the kept posts the port judges
        before they go on (`Backlog.off`). The port gets them all at once first (`on_people_off`), so it reads the
        threads of the newest replies first (comeback.judge); a failure there leaves each to its own hand-over."""
        b = self.backlog
        if b is None:
            return {}
        off = {i.seq: how for i in keep if (how := b.off(i.payload.channel, i.seq))}
        events = [ev for i in keep if i.seq in off and (ev := _off_event(i.payload, off[i.seq])) is not None]
        if events and self.on_people_off is not None:
            try:
                await self.on_people_off(events)
            except Exception as exc:  # noqa: BLE001 — judged one by one at the hand-over instead
                log.info("nats bus: the posts from while no process ran were not judged ahead: %s",
                         type(exc).__name__)
        return off

    def _backlog_holds(self, d: _Delivery, held: bool = False) -> bool:
        """Whether the delivery is held for the backlog of its channel (RT-6.65). `held`: it was dropped for a try, on a
        consumer before this one."""
        b = self.backlog
        if b is None:
            return False
        b.renewed(d.channel, d.ack.stream_seq, d.at / 1000)  # a BUS made anew while no process ran (RT-6.65 step 1);
        # whole ms, as `stamp` holds them (`_handed`): the last handed event again is no newer stream
        if not b.holds(d.channel):
            return False
        if not held:
            b.delivered(d.channel, d.ack.consumer_seq)  # a consumer begun past number 1 is no whole backlog
        item = _backlog_item(d)
        b.add(d.channel, item, -1 if held else d.ack.pending)
        if held:
            b.broken(d.channel, item.seq)
        return True

    def _backlog_waits(self) -> None:
        """The connection is gone, a renewal's too: no verdict before the next login (RT-6.65 step 4), and nothing more
        of one."""
        self._backlog_back(self._backlog_left or [], lost=True)
        if self.backlog is not None:
            self.backlog.lost()

    def _backlog_bye(self) -> None:
        if self.backlog is not None:
            self.backlog.bye()

    def _start_after_loss(self, out: dict[str, tuple[int, int]], lanes: Iterable[str]) -> None:
        """The start of each of the `lanes` that `out` names none for, after a lost connection (`_hello_since`)."""
        again = self._still_to_read()
        for key in lanes:
            tried = self._gap_tries.get(_lane(key))
            last = self._named.get(_lane(key), 0) if again else self._bus_handed
            if start := last if tried is None else tried.start:
                out.setdefault(key, (start, 0))

    def _hello_since(self) -> dict[str, tuple[int, int]]:
        """The hello's `since` (RT-6.35 step 3): `since()` and the people's cursors of this
        process under HU_SINCE + channel (#1363; never from a read mark, so a new session starts
        its people with new messages). After a lost connection (`_lost`) every consumer whose
        key has no cursor yet starts after the newest BUS sequence this process handed over
        (`_bus_handed`): a post the host never got on such a channel came after the last one it
        got anywhere, and without a start its kept consumer would have sent the gap's posts to
        the dead socket alone. Nothing is filled before the first hand-over, nor for a guest or the
        lobby the last credential did not grant: what stood there before it comes is not new (#1423).

        When a granted lane is still without a start after that, in a session that has read its
        presence (a later login of this process, never a new session's first), the hello carries
        UNHANDLED_KEY (#1446, RT-6.36 step 2): every lane of the credential it names no start for
        has handed nothing in this session, so the login service makes each such consumer anew at
        the start of its own configuration, and a post it pushed to a connection that dropped it at
        a renewal's unsubscribe comes again. One marker, not a key per lane: the hello stays small
        (#1447). A lane granted only now has no consumer yet and starts at the stream's next
        message. An older login service ignores the key. While a gap is read again (step 3a) no lane without a
        cursor starts after `_bus_handed`: that one starts where its consumer with the gap did, any other where the
        last hello started it, by the marker where that named no sequence."""
        out = self.since()
        people = {HU_SINCE + ch: f"hu.{ch}" for ch in self.channels}
        for key, mark in people.items():
            if self._last_seq.get(mark):
                out[key] = (self._last_seq[mark], self._last_time.get(mark, 0))
            elif (t := self._live_tries.get(mark)) is not None:
                out[key] = (t.d.ack.stream_seq - 1, 0)  # its first event is not handed on yet (RT-6.65 step 4)
        lanes = self._since_keys()
        if self._lost and self._bus_handed:
            self._start_after_loss(out, lanes)
        if self._presence_read and any(key not in out for key in lanes):
            out[UNHANDLED_KEY] = (1, 0)
        out.update(self._backlog_since())
        return out

    def _since_keys(self) -> list[str]:
        """The hello's `since` keys of the lanes granted: each channel, its people, the direct messages."""
        fed = [ch for ch in self.channels if not self._not_granted(ch)]
        return [*fed, *(HU_SINCE + ch for ch in fed), DM_SINCE]

    def _starts_named(self, since: Mapping[str, tuple[int, int]]) -> dict[str, int]:
        """The lanes whose consumers a login with `since` makes anew -> the start it names; 0 for those of
        UNHANDLED_KEY, which start where they did before."""
        out = {_lane(key): seq for key, (seq, _at) in since.items() if seq > 0 and key != UNHANDLED_KEY}
        if UNHANDLED_KEY in since:
            for key in self._since_keys():
                out.setdefault(_lane(key), 0)
        return out

    def _handed(self, where: str, stream_seq: int, at: int) -> None:
        """The message at `stream_seq` (server time `at`, ms) was handed over: the cursor
        follows it (#213). Called only once the delivered event's callback returned, so a
        message still in the callback, a failed one, or a cancelled one leaves the cursor
        before it: a reconnect or the host's read mark brings it again. It never goes back
        (RT-6.65: a dropped backlog event before a kept one); only a stream made anew resets it."""
        if stream_seq < self._last_seq.get(where, 0):
            return
        self._gap_passed(where, stream_seq)
        self._last_seq[where] = stream_seq
        self._last_time[where] = at
        self._bus_handed = max(self._bus_handed, stream_seq)
        if where.startswith("hu.") and self.backlog is not None:
            self.backlog.handled(where[3:], stream_seq, at / 1000)  # RT-6.65: the durable mark, up to what is still pinned

    def _stream_reset(self, where: str, consumer_seq: int, stream_seq: int, at: int) -> None:
        """A BUS stream made anew restarts its sequences, as a presence consumer made anew does
        (RT-6.38 step 1): its first delivery (number 1) at or below the remembered cursor says
        the cursor is from before the reset, and its server time is NEWER than the cursor's
        message (a start by time instead replays older messages and is no reset, #213). Forget
        the cursor then, so the new stream's low sequences are not dropped."""
        if (consumer_seq == 1 and stream_seq <= self._last_seq.get(where, 0)
                and at > self._last_time.get(where, 0)):
            self._forget_cursor(where)

    def _gap_passed(self, lane: str, seq: int) -> None:
        """The cursor of `lane` comes to `seq`: what was missing up to there came, after the start the lane is read again
        whole from."""
        if (start := self._gap_rereads.get(lane)) is not None and not self._gap_ended(lane, start, seq):
            del self._gap_rereads[lane]

    def _gap_ended(self, lane: str, after: int, upto: int) -> bool:
        return self.on_gap_over is not None and self.on_gap_over(lane, after, upto)

    def _gap_forgets(self, lane: str) -> None:
        """The cursor of `lane` is gone, and with it what was dropped after it."""
        for kept in (self._gap_tries, self._named, self._gap_held, self._gap_rereads):
            kept.pop(lane, None)

    def _numbers_anew(self, since: Mapping[str, tuple[int, int]], cuts: str) -> None:
        """The login with the hello `since` succeeded: its consumers' numbers are judged from here (RT-6.35 step 3a)."""
        self._named, self._cuts = self._starts_named(since), cuts
        self._gaps.reset(lane for lane, start in self._named.items() if start)
        self._stale.clear()
        self._gap_rereads.clear()
        self._login_comes = False

    def _forget_cursor(self, where: str) -> None:
        """The cursor of `where` is another stream's (`BUS` made anew), and so the people's mark (RT-6.65)."""
        self._last_seq.pop(where, None)
        self._last_time.pop(where, None)
        self._gap_forgets(where)
        if where.startswith("hu.") and self.backlog is not None:
            self.backlog.reset(where[3:])

    # --- lifecycle ---------------------------------------------------------------
    async def start(self) -> None:
        for ch in self.channels:
            if not CHANNEL_RE.fullmatch(ch):
                raise ValueError("invalid channel name")
        _ = self.name
        retry = False
        try:
            await self._open()
        except (NameMismatch, ValueError):
            raise  # final: another credential, or settings that are wrong
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A first connect that fails is no end: the supervisor connects again with backoff
            # (a send raises "not connected" until it has).
            self.login_refused = nats_refused(exc)
            self.too_large = control_line_exceeded(exc)
            log.warning("nats bus: first connect failed, retrying: %s", connect_reason(exc))
            retry = True
        self._loop = asyncio.get_running_loop()
        self._tasks += [asyncio.create_task(self._supervise()), asyncio.create_task(self._heartbeat()),
                        asyncio.create_task(self._announce_asks())]  # beside `_open`'s backlog task
        if self._memberships:
            self._start_member_task()
        if retry:
            self._wake.set()

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        self._ready.set()
        self._cancel_timers()
        self.outage.connected()
        if self._member_task is not None:
            self._member_task.cancel()
            self._tasks.append(self._member_task)
            self._member_task = None
        if self._machine_task is not None:
            self._machine_task.cancel()
            self._tasks.append(self._machine_task)
            self._machine_task = None
        send_ended = await self._let_the_send_end()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        self._gap_held.clear()  # the read mark is before it: the next process reads it again
        nc = self._nc
        if nc is not None:
            if self._connected or (self._given_up and not nc.is_closed):
                await self._say_bye(nc, send_ended and not self._given_up)
            try:  # a connection given up may not answer: its close is bounded as the flush after a bye is (#1723)
                await asyncio.wait_for(nc.close(), STOP_BYE_FLUSH_SEC if self._given_up else None)
            except Exception:
                pass
            _drop_subscriptions(nc)  # a close cut short leaves them, and one that tries an event again never ends
        self._connected = False
        self._nc = None
        if self.backlog is not None:
            self.backlog.alive()  # RT-6.65: the durable people positions written at every end, a bye or not

    async def _say_bye(self, nc: NatsClient, flush: bool) -> None:
        """The last words on `nc`: the ask record (`_bye_ask_body`), the empty ask state record, then the presence's bye. `flush`: the
        connection still matches its PONGs, so a bounded flush may prove the bye a clean end."""
        if self.ask_source is not None and not self._home_away():
            try:  # at the bye the asks kept for the console, or an empty list (RT-6.43 step 5, #1547)
                await nc.publish(self._ask_subject, self._bye_ask_body())
            except Exception as exc:  # noqa: BLE001 — the record runs out by its exp anyway
                log.info("nats bus: stop: the ask record: %s", type(exc).__name__)
            try:  # and its state record (#1295): the other sessions stop holding its asks at once
                if time.monotonic() >= self._states_refused_until:
                    await nc.publish(self._state_subject, askstate.encode([], self._iat()))
            except Exception as exc:  # noqa: BLE001 — the record runs out by its exp anyway
                log.info("nats bus: stop: the empty ask state record: %s", type(exc).__name__)
        try:
            await nc.publish(self._presence_subject, self._presence_body("bye"))
            # no drain: it waits for PONGs that a send cancelled in its flush leaves unanswered, 5 s and
            # more. A send that did not end, or a connection given up: no flush either (its PONG cannot come
            # before the missing one), close() writes the pending bye; otherwise a bounded flush puts it on the wire
            if flush:
                await asyncio.wait_for(nc.flush(), STOP_BYE_FLUSH_SEC)
                if _reads(nc):  # without its read loop nats-py's flush returns with no round trip (#1723)
                    self._backlog_bye()  # RT-6.65: a clean end only once the bye is on the wire
        except Exception as exc:  # the bus is going away anyway
            log.warning("nats bus: stop: %s", type(exc).__name__)

    async def _let_the_send_end(self) -> bool:
        """A send in flight ends on its own, if it does so in STOP_SEND_WAIT_SEC: cancelled in its flush it leaves a
        cancelled PONG future in nats-py's queue, and the PONG's arrival ends the read loop (RT-6.37). True when it
        ended (or none was in flight)."""
        try:
            await asyncio.wait_for(self._send_lock.acquire(), STOP_SEND_WAIT_SEC)
        except TimeoutError:
            return False
        self._send_lock.release()
        return True

    def _cancel_timers(self) -> None:
        for t in (self._renew_task, self._gap_task, self._flush_task):
            if t is not None and t is not asyncio.current_task():
                t.cancel()
        self._renew_task = self._gap_task = self._flush_task = None
        self._cancel_presence_gap_timer()

    # --- connection ----------------------------------------------------------------
    def _backlog_asks(self) -> tuple[str, list[str]]:
        """What this login's hello asks of the people's lanes: the id of its cuts, always one, since the record tells what
        the login service does, and the channels whose start it names."""
        cuts = self._backlog_cuts() or backlog.new_cuts_id()
        return cuts, [key.removeprefix(HU_SINCE) for key in self._backlog_since()]

    async def _open(self) -> None:
        """One connection with a fresh access token, `since` and the literal subscriptions."""
        self._synced = False  # the stored presences are read again from this connection
        self._dial_at = 0.0  # a failure before the dial (the login) closed no accepted connection
        self._sendings.clear()  # RT-6.13 step 7: an echo of the old connection's presence says nothing here
        self._echo = (0.0, 0.0, 0.0, 0.0)
        self._own_echo = time.monotonic()  # a new connection gets the window to see its own presence
        self._own_echo_wall = time.time()
        self._open_wall = self._own_echo_wall  # a person's event older than this is late (#1363)
        self._lost |= self._still_to_read()
        self._before_login()
        token = await self._login.access_token()
        key = self._login.nkey()
        self._cancel_gap_timer()  # this connection starts from `since`: the held-back gap is covered
        cuts, asked = self._backlog_asks()
        since = self._hello_since()
        hello = build_hello(token, self._s.home, self._s.guests, self._s.lobby, since,
                            fresh_presence=not self._presence_read, trusted=self._s.trusted,
                            trusted_cut=self._s.trusted_cut, session=self._session,
                            lobby_name=self._s.lobby_channel if self._s.lobby else "",
                            project=project_word(), lost=self._lost & self._stood, cuts=cuts, remarks=True)
        del token
        refused: list[str] = []
        self._feeds_denied.clear()
        hooks = _DialHooks(hello, key, refused)
        nc = await connect_in_order(self._s, lambda servers, window: self._dial(servers, window, hooks))
        del hello
        self._nc = nc
        if self.backlog is not None:
            self.backlog.logged_in(time.time(), asked)  # RT-6.65: its 30 s run from here
        self._opened_at = time.monotonic()  # not before: the login may have waited for its approval
        self._unjudged_since = 0.0  # RT-6.42 step 9a: counted anew from this login
        self._watch_read_loop(nc)
        self._note_address(nc.client_ip)
        self._numbers_anew(since, cuts)
        self._cancel_flush_timer()  # a held-back flush reconnect was for the old connection
        self._cancel_presence_gap_timer()  # this login said lost, if the old connection had a gap
        name = self.name
        try:
            for ch in self.channels:
                await nc.subscribe(f"{DELIVER}.{name}.ch.{ch}", cb=self._handler(ch))
            for ch in self.channels:
                # People's posts (RT-6.42): `<name>_hu_<channel>`; nothing comes before the
                # login service makes the consumer, and the subscription is the agent's own.
                await nc.subscribe(f"{DELIVER}.{name}.hu.{ch}", cb=self._person_handler(ch))
            await nc.subscribe(f"{DELIVER}.{name}.dm", cb=self._handler(DM_SINCE))
            await nc.subscribe(f"{DELIVER}.{name}.presence", cb=self._on_presence)
            await nc.subscribe(f"{DELIVER}.{name}.goals", cb=self._on_goal_msg)
            # The trust objects of this home (ADR-024, RT-6.52 step 10b): the login service makes the
            # consumer only for an agent with a home; an older one makes none and this stays quiet.
            await nc.subscribe(f"{DELIVER}.{name}.trust", cb=self._on_trust_msg)
            from . import pattern  # ADR-026 point 3: the wait for the carrier (pattern.opened says when anew)

            pattern.opened()
            # The owner's key list record (RT-6.55): the login service's own stream KEYS and this agent's
            # consumer `<name>_keys`; one that is not made (an older login service) leaves this quiet.
            await nc.subscribe(f"{DELIVER}.{name}.keys", cb=self._on_keys_msg)
            # The server answers a refused SUB with -ERR before the PONG of a flush: a
            # refusal of the own deliver subjects means the credential carries another name
            # than the computed one (the credential is the authority). Nothing has been
            # published yet.
            await self._sync(nc, timeout=OPEN_SYNC_SEC)
            if refused:
                raise NameMismatch("the credential's agent name is not the computed one; nothing sent")
            # Before the presence, which states whether this host follows (RT-6.54 step 8)
            self._tell_carrier()
            approvals = await self._watch_level()
            # #699: this presence states the status now, so an early one still kept from the
            # outage is sent by it; a change after it is asked for anew
            self._presence_soon.clear()
            self._open_presences += 1
            await nc.publish(self._presence_subject, self._presence_body("online", approvals),
                             headers=self._sending())
            await self._sync(nc, timeout=OPEN_SYNC_SEC)
            if self._presence_subject in self._denied:
                # A host and a login service of different releases (RT-6.37): the presence
                # subject changed, so this agent looks offline and foreign, and its bye
                # removes nothing. Said once, in words, not only as an exception's type.
                log.warning("nats bus: the login service refused this agent's presence subject "
                            "(<presence>.<owner>.<name>): update the login service and the hosts "
                            "together; until then this agent looks offline and foreign to the others")
        except BaseException:
            await nc.close()
            self._nc = None
            self._backlog_waits()
            raise
        self._connected = True
        self.login_refused = False
        self.too_large = False
        self._lost = False  # logged in and subscribed: the next hello says lost only after a new loss
        self._stood = True
        pattern.stood()  # only an opening that stood lets the next one keep the pattern's wait
        self._member_now.set()  # announce the memberships again on this connection
        if nc.is_closed:  # lost while subscribing
            self._connected = False
            self._wake.set()
        else:
            self.outage.up()  # the outage ends once this connection lived reconnect.STEADY_SEC (#1819)
            self._up_at = time.monotonic()
            self._schedule_renew()
            # #1623: the machine record goes out beside the presence of this connection, but
            # only once the connection stands: its send waits on the server, and no send of it
            # may prolong the opening. The hour starts here, so every connection states it.
            self._machine_sent_at = None
            self._start_machine_task()

    def _before_login(self) -> None:
        """#1350 (RT-6.54 step 3): whether this login can prove a replaying login service, and after
        a lost connection no kept follow record counts until the trust carrier's replay is through
        (follow.lost, which waits for that proof). The old connection is closed by now: nothing it
        still held can mark the carrier read. A login that says lost remakes the presence consumer
        (#1401): its first delivery is no jump (_presence_order)."""
        from . import follow  # as in _on_trust_msg

        self._later_login = self._stood and self._presence_read
        self._presence_after_loss = self._lost and self._stood
        if self._lost and self._stood:
            follow.lost()

    async def _dial(self, servers: tuple[str, ...], window: float | None, hooks: _DialHooks) -> NatsClient:
        """One NATS client connected to `servers` (one scheme), within `window` seconds (None: the
        session's connect timeout); closed again when it fails."""
        self._dial_at = time.monotonic()
        timeout = self._connect_timeout if window is None else window
        hello, key, refused = hooks.hello, hooks.key, hooks.refused
        nc = NatsClient()
        # nats-py has no argument for the public key with a signature callback; this is the
        # attribute its own seed path sets. The seed itself stays in login.
        nc._public_nkey = key.public_key

        def sign(nonce: str) -> bytes:
            return base64.b64encode(key.sign(nonce.encode()))

        async def lost() -> None:
            if self._nc is nc and not self._stopping:
                self._connected = False
                self._wake.set()

        async def error(exc: Exception) -> None:
            text = str(exc)
            if isinstance(exc, SlowConsumerError) and self._unjudged_since:
                self._wake.set()  # RT-6.42 step 9a: more waits than nats-py holds: the next connection reads it again
            if feed := feed_refused(text, self.name):
                # RT-6.46 step 4, RT-6.52 step 10a: this login did not make or check the
                # agent's consumer for its home, so the credential denies its subject. None
                # of it on this connection; not a name mismatch.
                self._feeds_denied.add(feed)
                if feed == "trust":
                    self._tell_carrier()
                log.info("nats bus: no %s on this connection (the login service denies "
                         "deliver.<name>.%s until it has made the %s consumer for a home)",
                         _HOME_FEEDS[feed], feed, feed)
                return
            if "permissions violation" in text.lower():
                refused.append("permissions violation")
                m = _PUBLISH_DENIED_RE.search(text)
                if m:
                    self._denied = [*self._denied[-63:], m.group(1)]
                    if m.group(1) == self._machine_subject:
                        return  # #1623: a login service before 0.134.0, said by _publish_machine
            if not control_line_exceeded(exc):  # the caller says that one, once (#1447)
                log.warning("nats bus: %s", connect_reason(exc))

        # tls://: the TLS handshake comes first, before any NATS protocol, with the certificate
        # verified. nats-py otherwise upgrades only when the server's INFO says tls_required,
        # which a man in the middle simply leaves out (the CONNECT with the token would go in clear).
        # wss:// is TLS inside the WebSocket handshake: the same verified context, and no
        # handshake-first (the WebSocket handshake is the first thing on the wire anyway).
        if _websocket(servers):
            # No redirects: the CONNECT carries the access token. (nats-py turns a server the
            # NATS server announces — connect_urls — into nats:// unless the current one is
            # tls://, and never resets the transport: with reconnect enabled a wss pool would
            # ws_connect("nats://…") and fail. No downgrade, just no failover into a cluster.)
            nc._transport = _websocket_transport(dict(self._s.ws_proxies))
        tls = self._s.tls_context(servers)
        tls_kw: dict[str, Any] = {}
        if tls is not None:
            tls_kw["tls"] = tls
            if not _websocket(servers):
                tls_kw["tls_handshake_first"] = True
        try:
            # nats-py bounds the TCP connect and the INFO, not a TLS handshake that never ends
            # (a plaintext peer behind tls:// leaves the client waiting for a TLS record).
            await asyncio.wait_for(
                nc.connect(list(servers), token=hello, signature_cb=sign, allow_reconnect=False,
                           connect_timeout=int(timeout), error_cb=error,
                           disconnected_cb=lost, closed_cb=lost, **tls_kw),
                timeout * 2 if window is None else timeout)
        except BaseException:  # also a cancellation: no half-open client is left behind
            try:  # bounded: a TLS peer that never answers the shutdown must not hold this up
                await asyncio.wait_for(asyncio.shield(nc.close()), 2)
            except Exception:
                pass
            raise
        return nc

    def _watch_read_loop(self, nc: NatsClient) -> None:
        """Wake the supervisor when `nc`'s read loop ends with the client closed, also
        when nats-py skipped its callbacks (RT-6.36 step 2, #221): nats-py 2.16 writes a
        publish still pending at a reset to the dead socket inside `_close`, and that
        write's error ends `_close` before `disconnected_cb`/`closed_cb`. The client is
        closed all the same; without this the bus stayed on it until a flush timed out
        or the credential was renewed. A loop that ends while the client lives (a
        reconnect of nats-py's own, which this bus turns off) wakes nobody."""
        task = getattr(nc, "_reading_task", None)
        if not isinstance(task, asyncio.Task):
            return

        def ended(done: asyncio.Task[Any]) -> None:
            if not done.cancelled() and done.exception() is not None:
                # That write's error, which the loop let escape: retrieved here, so
                # asyncio does not print it as "never retrieved"; the reconnect is the answer.
                log.debug("nats bus: the read loop ended: %s", type(done.exception()).__name__)
            if self._nc is nc and not self._stopping and nc.is_closed:
                self._connected = False
                self._wake.set()

        task.add_done_callback(ended)

    @staticmethod
    async def _sync(nc: NatsClient, timeout: int = SYNC_SEC) -> None:
        """Two round trips, so that every -ERR the server sent for what came before has
        been handled when this returns. One flush is not enough: its PING is queued behind
        the client's own buffered writes, and the PONG that resolves it may answer a PING
        that was already on the wire before them (nats-py matches PONGs to flushes in
        order), so an -ERR for the writes may still be on its way. The second PING is
        sent only after the first PONG, and the server answers in order."""
        await nc.flush(timeout=timeout)
        await nc.flush(timeout=timeout)

    def _schedule_renew(self) -> None:
        if self._renew_task is not None:
            self._renew_task.cancel()
        self._renew_task = asyncio.create_task(self._renew_after())

    def _renew_wait(self) -> float:
        """How old this connection's credential gets: RENEW_SEC, or less while the own home is
        missing and looked for (RT-6.10 step 8)."""
        if time.monotonic() >= self._looks_until:
            return self._renew_sec
        spread = random.uniform(1 - HOME_LOOK_JITTER, 1 + HOME_LOOK_JITTER)
        return min(self._renew_sec, HOME_LOOK_SEC * spread)

    def _end_looks(self, why: str) -> None:
        """RENEW_SEC again, for as long as the home stays missing."""
        if self._looks_until:
            log.info("nats bus: the missing home is not looked for sooner any more: %s", why)
        self._looks_until = 0.0

    def _note_address(self, ip: str | None) -> None:
        """This host's address as the server sees it. Another one than before ends the looks: a host
        that changes networks would else log in from both within minutes, which the login service's
        theft watch may take for a copied login (RT-6.34). One the server does not name is no change."""
        if not ip:
            return
        if self._client_ip and ip != self._client_ip:
            self._end_looks("this host's network changed")
        self._client_ip = ip

    async def _renew_after(self) -> None:
        wait = self._renew_wait()
        await asyncio.sleep(max(0.0, self._opened_at + wait - time.monotonic()))
        if not self._stopping:
            log.info("nats bus: renewing the connection %s", "to see whether the home is granted"
                     if wait < self._renew_sec else "before its credential expires")
            self._planned = True
            self._wake.set()

    def _cancel_renew_timer(self) -> None:
        if self._renew_task is not None and self._renew_task is not asyncio.current_task():
            self._renew_task.cancel()
        self._renew_task = None
        self._planned = False

    def _cancel_gap_timer(self) -> None:
        if self._gap_task is not None and self._gap_task is not asyncio.current_task():
            self._gap_task.cancel()
        self._gap_task = None

    def _cancel_presence_gap_timer(self) -> None:
        if self._presence_gap_timer is not None:
            self._presence_gap_timer.cancel()
        self._presence_gap_timer = None

    def _cancel_flush_timer(self) -> None:
        if self._flush_task is not None and self._flush_task is not asyncio.current_task():
            self._flush_task.cancel()
        self._flush_task = None

    async def _supervise(self) -> None:
        while not self._stopping:
            await self._wake.wait()
            self._wake.clear()
            if self._stopping:
                return
            self._login_comes = True
            self._cancel_gap_timer()  # the login that comes now covers it
            planned = self._planned
            self._lost |= not planned  # a lost connection (a gap, an echo, a flush, a dead socket)
            self._note_close(planned or self._close_chosen)  # a presence gap's close is the bus's own
            self._close_chosen = False
            if planned:
                await self._close_for_renewal()
            else:
                self._cancel_renew_timer()  # the lost connection's: with the longer waits it came during them (#1819)
                await self._close_old()
                if self._stood:
                    self.outage.lost()
            # The server being away takes reconnect.Schedule's waits; a login failure, which may
            # need a human or a restarted login service, keeps growing to 30 s (#222 review).
            login_waits = reconnect_waits(cap=LOGIN_RECONNECT_MAX_SEC)
            failures = 0
            if not planned:
                # A jittered moment before the first attempt: a home whose agents lost
                # the same server must not knock in step (#222 review); a CONNECT over the
                # server's limit waits its long pause (#1447).
                await asyncio.sleep(_control_line_wait() if self.too_large
                                    else self._reconnect.wait(time.monotonic()))
            try:
                while not self._stopping:
                    try:
                        await self._open()
                        log.info("nats bus: reconnected")
                        break
                    except asyncio.CancelledError:
                        raise
                    except NameMismatch as exc:
                        log.error("nats bus: the credential's agent name is not the computed one; stopped")
                        self._fatal = exc
                        self._stopping = True
                        self._cancel_timers()
                        await self._notify_fatal(exc)
                        return
                    except Exception as exc:
                        failures += 1
                        await asyncio.sleep(self._reconnect_failed(exc, failures, login_waits))
            finally:
                self._ready.set()

    def _note_close(self, planned: bool) -> None:
        """The standing connection ends (#1819, RT-6.36 step 2): one that lived reconnect.STEADY_SEC
        ends the outage and its waits; a lost one closed within REJECTED_FAST_SEC of its login counts
        as closed at once (a limiter in front of NATS), a longer one ends such a run. A brief one
        resets neither the waits nor the outage clock."""
        if not self._up_at:
            return
        now = time.monotonic()
        lived, self._up_at = now - self._up_at, 0.0
        if lived >= reconnect.STEADY_SEC:
            self._reconnect.reset()
            self.outage.connected()
        elif not planned:
            self._reconnect.closed(now, fast=lived < reconnect.REJECTED_FAST_SEC)

    def _reconnect_failed(self, exc: Exception, failures: int, login_waits: Iterator[float]) -> float:
        """A reconnect that failed: what the bus keeps of it, its log line, and the wait before the
        next. A CONNECT over the server's max_control_line waits about five minutes and is logged
        once until its reason changes (#1447)."""
        was_large = self.too_large
        self.login_refused = nats_refused(exc)
        self.too_large = control_line_exceeded(exc)
        if self._stood:  # a start that never connected says its own reason (RT-6.10 step 8)
            self.outage.tried(self.login_refused)
        self._end_looks("a login or a connection failed")
        if self.too_large:
            wait = _control_line_wait()
            (log.debug if was_large else log.warning)(
                "nats bus: reconnect failed, next in %.0f s: %s", wait, connect_reason(exc))
            return wait
        login_failed = login_failure(exc)
        now = time.monotonic()
        self._reconnect.closed(now, fast=not login_failed and reconnect.accepted_then_closed(exc)
                               and now - self._dial_at < reconnect.REJECTED_FAST_SEC)
        wait = next(login_waits) if login_failed else self._reconnect.wait(now)
        # The first tries are news; a long outage is not a warning a turn; a changed reason is.
        if was_large or _news(failures):
            log.warning("nats bus: reconnect failed (%s), next in %.1f s: %s",
                        "login" if login_failed else "server", wait, connect_reason(exc))
        else:
            log.debug("nats bus: reconnect failed (%s), next in %.1f s",
                      "login" if login_failed else "server", wait)
        return wait

    async def _close_for_renewal(self) -> None:
        """The scheduled renewal's close: sends wait for the new connection, and a send under way is
        not cut off (the old connection closes when it is done). The old connection must answer a
        round trip within RENEW_CHECK_SEC first: a dead one the host has not noticed yet (a WLAN
        change) makes this a lost connection (#1363), so the hello says `lost`, and it closes at
        once. From a living one what came already is handed over before the close (#1348), and it is
        asked again then: one that died meanwhile is lost too."""
        self._planned = False
        self._ready.clear()  # a send now waits for the new connection
        async with self._send_lock:  # queued before any send that comes after the renewal began
            await self._judge_old()
            if self._lost or not self._feeds():
                await self._close_renewed()
                return
        left = await self._drain_feeds()  # without the lock: a handler may send
        async with self._send_lock:
            await self._judge_old()
            await self._close_renewed()
        for t in left:
            t.cancel()

    async def _close_renewed(self) -> None:
        """The close, then the wakes that came since the renewal began: each is a loss (a gap, a missing
        echo, a failed flush, a drop), answered by the connection the supervisor makes next, so its hello
        says `lost`. None is a renewal's: the timer of this one has ended (_renew_after), and the next is
        only started by _open. A stop's wake is no loss."""
        await self._close_old()
        self._lost |= self._wake.is_set() and not self._stopping
        self._wake.clear()

    async def _judge_old(self) -> None:
        """A connection that does not answer before its renewal's close is a lost one; a handler still
        busy with what came says nothing about the connection."""
        if not await self._answers(self._nc):
            log.info("nats bus: the connection did not answer before its renewal: taken as lost")
            self._lost = True

    @staticmethod
    async def _answers(nc: NatsClient | None) -> bool:
        """Whether `nc` answers a round trip within RENEW_CHECK_SEC."""
        if nc is None or getattr(nc, "is_closed", False):
            return False
        try:
            await asyncio.wait_for(nc.flush(timeout=int(RENEW_CHECK_SEC) + 1), RENEW_CHECK_SEC)
        except Exception:  # noqa: BLE001 — a timeout, a closed or broken connection: no answer
            return False
        return True

    def _feeds(self) -> list[Any]:
        """The subscriptions of the open connection but those of a request's answer."""
        subs = getattr(self._nc, "_subs", None) if self._connected else None
        answers = f"{DELIVER}.{self.name}.req."
        return [s for s in list(subs.values()) if not str(getattr(s, "subject", "")).startswith(answers)] \
            if isinstance(subs, dict) else []

    async def _drain_feeds(self) -> list[asyncio.Task[None]]:
        """Before a planned renewal closes the connection (#1348): end the delivery (the server
        keeps what comes from here on for the next connection, the durable consumers keep their
        position while nobody listens) and let the handlers of what came already finish, at most
        DRAIN_SEC. Without the send lock, since a handler may send. The drains still under way are
        returned: they are cancelled only once the connection is closed, as a cancelled flush
        ends its read loop. The answer to a request still under way (requests.request) is no feed:
        nobody keeps it for the next connection."""
        feeds = self._feeds()
        if not feeds:
            return []

        async def drain(sub: Any) -> None:
            try:
                await sub.drain()
            except Exception as exc:  # noqa: BLE001 — the connection closes anyway
                log.debug("nats bus: a feed was not drained: %s", type(exc).__name__)

        _done, left = await asyncio.wait([asyncio.create_task(drain(s)) for s in feeds], timeout=DRAIN_SEC)
        if left:
            log.warning("nats bus: %d feeds still busy after %.0f s: the renewal goes on without them",
                        len(left), DRAIN_SEC)
        return list(left)

    async def _close_old(self) -> None:
        old, self._nc, self._connected, self._given_up = self._nc, None, False, False
        self._backlog_waits()
        if old is not None:
            try:
                # Bounded: this runs under _send_lock, so a close that never
                # returns would block every post that follows.
                await asyncio.wait_for(old.close(), timeout=CLOSE_SEC)
            except (asyncio.TimeoutError, Exception):
                pass
            if getattr(old, "is_closed", False):
                _drop_subscriptions(old)

    async def _notify_fatal(self, exc: NatsBusError) -> None:
        if self._on_fatal is None:
            return
        try:
            res = self._on_fatal(exc)
            if inspect.isawaitable(res):
                await res
        except Exception as err:
            log.warning("nats bus: on_fatal callback failed: %s", type(err).__name__)

    async def _heartbeat(self) -> None:
        slept = 0.0
        while True:
            try:  # the gap after an early presence is part of the heartbeat's wait, never on top of it
                # asyncio.timeout, not wait_for: a cancel stays a cancel on 3.11 too
                async with asyncio.timeout(max(0.0, self._heartbeat_sec - slept)):
                    await self._presence_soon.wait()
            except TimeoutError:
                pass
            slept = 0.0
            soon = self._presence_soon.is_set()
            self._presence_soon.clear()
            opened = self._open_presences
            approvals = await self._watch_level()  # before the presence, which states what holds now
            nc = self._nc
            # an ask taken before a reconnect's own presence went out is sent by that one
            sent = soon and opened != self._open_presences
            if not sent and nc is not None and self._connected:
                try:
                    await nc.publish(self._presence_subject, self._presence_body("online", approvals),
                                     headers=self._sending())
                    sent = True
                except Exception as exc:
                    log.warning("nats bus: heartbeat: %s", type(exc).__name__)
            if nc is not None and self._connected:
                await self._publish_machine()  # #1623: due once an hour, a failed try at the next heartbeat
            self._check_own_echo()
            self._note_stale_records()
            if soon and not sent and not (self._stopping or self._fatal):
                # #699: an early presence asked for while the bus is not connected is kept, not
                # consumed: asked again, the next pass sends it once the bus is back, within
                # PRESENCE_RETRY_SEC of the reconnect, not at the next heartbeat
                self._presence_soon.set()
                await asyncio.sleep(PRESENCE_RETRY_SEC)
                continue
            if soon:
                slept = presence_gap(self._agents_here())
                await asyncio.sleep(slept)  # a burst of changes sends one a while

    async def _watch_level(self) -> dict[str, Any] | None:
        """RT-6.52 step 12: a new host's entry of the signed approvals starts once the owner's keys are
        known, not when somebody first asks, so a setting signed after that counts at once; and a
        record whose entry was locked as it came is stored now. Returns what the next presence states of
        it (step 13), None on a host without pins. In a thread, never raises."""
        from . import approvallevel, follow, foreignrecord  # as in _on_trust_msg

        await follow.before_presence()  # RT-6.64: whether an unsigned follow counts, for the presence's flags
        self._adhoc_stated = await _adhoc_counts()  # RT-6.62 step 10: the presence states `ad-hoc`
        self._reviewers_stated = await _reviewers_counts()  # RT-6.70 step 8: and `reviewers`
        try:  # RT-6.63: the number of the foreign-requests record in force, stated beside
            self._foreign_stated = await foreignrecord.stated()
        except Exception as exc:  # noqa: BLE001 — a display, never a reason to look offline
            log.info("nats bus: the foreign-requests record was not read (%s): not stated", type(exc).__name__)
            self._foreign_stated = None
        try:
            return await approvallevel.stated(open_asks=self.waived_source)
        except Exception as exc:  # noqa: BLE001 — a display, never a reason to look offline
            log.info("nats bus: the level of signed approvals was not read (%s): not stated", type(exc).__name__)
            return None

    def presence_soon(self) -> None:
        """Plan B piece 9: the status this presence states changed, so the next presence goes
        out now (presence_gap after the last early one at most), not at the next
        heartbeat. Safe from any thread: the event is set in the bus's own loop."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return  # not started: the first presence states it
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._presence_soon.set()
        else:
            loop.call_soon_threadsafe(self._presence_soon.set)

    def _check_own_echo(self) -> None:
        """The echo of the own presence missing past OWN_ECHO_SEC while connected (a stream
        made anew, the consumer gone): a reconnect makes the consumer again (RT-6.38 step 2).
        None when the server refused the presence subject (host and login service of
        different releases: a reconnect cures nothing). A reconnect that brings no echo back
        doubles the wait before the next, from OWN_ECHO_SEC up to RENEW_SEC; a real echo
        resets it. So an outage a reconnect does not cure is no reconnect storm."""
        if self._stopping or not self._connected or self.own_echo_age() <= OWN_ECHO_SEC:
            return
        if self._presence_subject in self._denied:
            return
        now = time.monotonic()
        if now - self._last_echo_reconnect < max(self._gap_sec, self._echo_backoff):
            return
        log.warning("nats bus: no echo of the own presence for %.0f s, reconnecting", self.own_echo_age())
        self._echo_backoff = min(max(self._echo_backoff * 2, OWN_ECHO_SEC), RENEW_SEC)
        self._last_echo_reconnect = now
        self._wake.set()

    def _note_stale_records(self) -> None:
        """#1615 (RT-6.35 step 3b): one log line per agent and record that did not arrive here, and
        one when a valid attestation of that agent is there again. Display only: the record alone
        decides, and until it comes the agent stays foreign."""
        if not (self._connected and self._synced):
            return  # the replay is not read yet: an older record may still be the newest one seen
        for agent in list(self._attest):
            if self.attestation_outlived(agent):
                self._note_lost(agent)
            elif agent in self._stale_noted and self.attestation_of(agent) is not None:
                del self._stale_noted[agent]
                log.warning("nats bus: a valid attestation of %s is there again", agent)

    def _note_lost(self, agent: str) -> None:
        exp = self._attest[agent][-1][2].exp
        if self._stale_noted.get(agent) == exp:
            return
        self._stale_noted[agent] = exp
        log.warning("nats bus: the attestation of %s expired at %s and their presence of %s is newer: "
                    "a newer record did not arrive, they stay foreign until their next login",
                    agent, _utc(exp), _utc(self._presence[agent][0]))

    def attestation_outlived(self, agent: str) -> bool:
        """The agent's presence was stored after its newest kept attestation had expired: an agent's
        credential and attestation end together, so a newer record exists and did not arrive."""
        kept, seen = self._attest.get(agent), self._presence.get(agent)
        if agent == self.name or not kept:
            return False
        if seen is None or seen[1] == "bye":
            return False
        return seen[0] > kept[-1][2].exp + ATTEST_LEEWAY_SEC

    # --- sending ---------------------------------------------------------------------
    async def _publish(self, subject: str, body: bytes, written: Callable[[], None] = _nothing) -> None:
        """Publish and wait until the server has handled it: a publish the server refuses
        (no right on the subject) is an error here, not a silent success. `written` is called once the
        body is on the connection: before it nobody can have it, after it somebody may."""
        if self._fatal is not None:
            raise self._fatal
        waited = False
        while True:
            if (self._nc is None or not self._connected) and not self._ready.is_set():
                try:  # a planned reconnect is under way
                    await asyncio.wait_for(self._ready.wait(), self._send_wait)
                except TimeoutError:
                    pass
                waited = True
                if self._fatal is not None:
                    raise self._fatal
            async with self._send_lock:
                nc = self._nc  # read under the lock: a planned renewal swaps it holding the lock
                if nc is None or not self._connected:
                    if not waited and not self._ready.is_set():
                        continue  # the renewal took the lock first: wait for it, outside the lock
                    raise NatsBusError("not connected")
                await self._publish_locked(nc, subject, body, written)
                return

    async def _publish_locked(self, nc: NatsClient, subject: str, body: bytes,
                              written: Callable[[], None] = _nothing) -> None:
        self._denied = [d for d in self._denied if d != subject]
        try:
            with self.gives_up(nc):
                await nc.publish(subject, body)  # never a Nats-Msg-Id header
                written()
                await self._sync(nc)
        except TimeoutError:
            # The publish was written before the PONG went missing: it may have arrived.
            raise NatsBusError("the connection stopped answering; the post may have arrived") from None
        except Exception as exc:
            raise NatsBusError(f"publish failed: {type(exc).__name__}") from None
        if subject in self._denied:
            self._denied = [d for d in self._denied if d != subject]
            raise PublishRefused("publish refused by the server: no permission for it")

    @contextlib.contextmanager
    def gives_up(self, nc: NatsClient) -> Iterator[None]:
        """Around every flush on a connection that stays in use, a send's and a request's (#1726): one that runs
        out or is cancelled gives `nc` up, then raises on."""
        try:
            yield
        except TimeoutError:
            # The line stopped answering: nats-py matches PONGs to flushes in order, so a
            # timed-out flush would misfit every later one. Give the connection up and
            # let the supervisor make a new one (RT-6.36 step 2) - at most once per
            # interval, so a server that answers everybody slowly is not stampeded.
            self._give_up(nc)
            raise
        except asyncio.CancelledError:
            # #667 part 2 (the session that went deaf): a cancel from outside during the flush
            # leaves its PONG future cancelled in nats-py's queue, and the PONG's arrival then
            # raises InvalidStateError in the read loop, which dies while the connection looks
            # up. Give it up as a timed-out flush, then let the cancel through.
            self._give_up(nc)
            raise

    def _give_up(self, nc: NatsClient) -> None:
        """A flush that cannot be matched any more (timed out or cancelled): the connection is
        given up and the supervisor makes a new one, at most once per FLUSH_RECONNECT_SEC. During a
        leave that waits LEAVE_KEEP_SEC at least: the stop comes first and says bye over it (#1723)."""
        if self._nc is not nc:
            return
        self._given_up = True
        if self._stopping:
            # a cancel of the bus's own stop: no new connection (review of #667 part 2), and `_connected`
            # stays as it was: stop() reads it next to decide whether the bye goes out (RT-6.37)
            return
        self._connected = False
        now = time.monotonic()
        wait = FLUSH_RECONNECT_SEC - (now - self._last_flush_reconnect)
        if self.left_source is not None and self.left_source():
            wait = max(wait, LEAVE_KEEP_SEC)
        if wait <= 0:
            self._last_flush_reconnect = now
            self._wake.set()
        elif self._flush_task is None or self._flush_task.done():
            # Held back: arm the reconnect for the gate's end. Without it every send
            # would raise "not connected" until the next credential renewal (#228).
            self._flush_task = asyncio.create_task(self._flush_reconnect_after(wait, nc))

    @staticmethod
    def _channel(ch: str) -> str:
        if not CHANNEL_RE.fullmatch(ch):
            raise ValueError("invalid channel name")
        return ch

    def _asked(self, ch: str) -> str:
        """A channel this bus asked the login service for (home, guests, the lobby)."""
        self._channel(ch)
        if ch not in self.channels:
            raise NatsBusError("not a channel this bus asked for; nothing sent")
        return ch

    def _sendable(self, ch: str) -> str:
        """`_asked`, and not a home the login service closed (RT-6.50 step 8) or does not grant
        (RT-6.10 step 8): a send or a crown claim there is refused with the reason before it goes
        out, instead of the server's bare permission refusal; it never goes to another channel."""
        self._asked(ch)
        if ch == self._s.home and self._home_grant == HOME_MISSING:
            raise NatsBusError(self.home_missing_why())
        for h in self.closed_homes():
            if h.channel == ch:
                raise NatsBusError(f"{closed_text(h)}; the login service grants it to no one, "
                                   "nothing sent (RT-6.50 step 8)")
        return ch

    def _on_own_record(self, kind: str, data: bytes, ack: Any) -> None:
        """The login service's two records of this credential: `directory`, its channels with the
        chat's ids (RT-6.39 step 6), and `homestate`, its halted or retired homes (RT-6.50 step 8).
        The newest of each by server time counts; a record that does not decode raises
        MessageError, which the caller logs and drops."""
        if kind == "homestate":
            self._on_home_state(data, ack)
        else:
            self._on_channel_record(data, ack)

    def _on_home_state(self, data: bytes, ack: Any) -> None:
        hseq, hat = (self._home_state[0], self._home_state[1]) if self._home_state else (0, 0.0)
        if (ack.time, ack.stream_seq) > (hat, hseq):
            homes, hexp = decode_home_state(data, self.name)
            self._home_state = (ack.stream_seq, ack.time, homes, hexp)

    def _on_channel_record(self, data: bytes, ack: Any) -> None:
        seq0, at0 = (self._chan_record[0], self._chan_record[1]) if self._chan_record else (0, 0.0)
        if (ack.time, ack.stream_seq) > (at0, seq0):
            chans, exp = decode_channel_record_full(data, self.name)
            if exp <= max(self._server_now, ack.time):  # past its time: as if it never came
                log.warning("nats bus: ignored an expired channel record (seq %d)", ack.stream_seq)
            else:
                self._keep_ids(chans)
                self._chan_record = (ack.stream_seq, ack.time, chans)
                cut = decode_channel_cut(data)  # RT-6.65 step 2
                if cut is None or cut[0] == self._cuts:  # not one an earlier process's login left
                    self._cut_for = "" if cut is None else cut[0]
                    self._cut_known.set()
                if self.backlog is not None:
                    self.backlog.cut = cut
                self._late_gaps()
                self._forget_cursors()
                self._chan_event.set()

    def _keep_ids(self, chans: dict[str, str]) -> None:
        """A channel in use stays when its chat id goes (its owner turned Mattermost off for it): still
        granted, it keeps the id of the record before, by which the session knows it (RT-6.10 step 8)."""
        before = self._chan_record[2] if self._chan_record is not None else {}
        for ch, cid in chans.items():
            chans[ch] = cid or before.get(ch, "")

    def _not_granted(self, ch: str) -> bool:
        """Whether the channel record read last leaves out this guest or the lobby; the own home has a
        verdict of its own (home_grant)."""
        return ch != self._s.home and self._chan_record is not None and ch not in self._chan_record[2]

    def _forget_cursors(self) -> None:
        """RT-6.10 step 8 (#1423): a guest or the lobby that is not granted loses its hand-over cursors, so
        that at its return the hello names no start and nothing said meanwhile is replayed."""
        for ch in self.channels:
            if self._not_granted(ch):
                for key in (ch, f"hu.{ch}"):
                    self._last_seq.pop(key, None)
                    self._last_time.pop(key, None)
                    self._gap_forgets(key)
                    self._gaps.forget(key)

    def closed_homes(self) -> tuple[ClosedHome, ...]:
        """The homes of this agent the login service closed (RT-6.50 step 8), from its newest
        home state record: none when it is expired, or when a channel record is kept that is
        newer (each credential's channel record is written before its home state record, so
        the older home state record belongs to an earlier credential)."""
        hs = self._home_state
        if hs is None or hs[3] <= self._server_now:
            return ()
        if self._chan_record is not None and (self._chan_record[1], self._chan_record[0]) > (hs[1], hs[0]):
            return ()
        return hs[2]

    async def post(self, channel: str, text: str, root: int | None = None,
                   props: dict[str, Prop] | None = None, files: Iterable[str] = ()) -> None:
        body = encode(Message("post", text, root=root, props=props or {}, files=tuple(files)),
                      self._s.props_prefix)
        await self._publish(f"{self._s.bus}.ch.{self._sendable(channel)}.{self.name}", body)

    async def react(self, channel: str, ref: int, emoji: str) -> None:
        body = encode(Message("reaction", ref=ref, emoji=emoji), self._s.props_prefix)
        await self._publish(f"{self._s.bus}.ch.{self._sendable(channel)}.{self.name}", body)

    async def post_mm(self, channel: str, text: str, mm_root: str,
                      props: dict[str, Prop] | None = None, files: Iterable[str] = ()) -> None:
        """Plan B piece 7 (RT-6.42 step 13): a reply in the thread of the Mattermost post
        `mm_root` (a person's), which the bridge posts there once it checked the post is in
        `channel`; with `files` (piece 8) the bridge attaches them to that copy (the `copy` op
        only reports it)."""
        body = encode(Message("post", text, props=props or {}, mm_root=mm_root, files=tuple(files)),
                      self._s.props_prefix)
        await self._publish(f"{self._s.bus}.ch.{self._sendable(channel)}.{self.name}", body)

    async def react_mm(self, channel: str, mm_ref: str, emoji: str) -> None:
        """Plan B piece 7: a reaction on the Mattermost post `mm_ref`."""
        body = encode(Message("reaction", emoji=emoji, mm_ref=mm_ref), self._s.props_prefix)
        await self._publish(f"{self._s.bus}.ch.{self._sendable(channel)}.{self.name}", body)

    def _dm_subject(self, recipient: str) -> str:
        if not self.agent_ok(recipient):
            raise ValueError("invalid recipient name")
        return f"{self._s.bus}.dm.{recipient}.{self.name}"

    async def dm(self, recipient: str, text: str, root: int | None = None,
                 props: dict[str, Prop] | None = None) -> None:
        subject = self._dm_subject(recipient)
        await self._publish(subject, encode(Message("post", text, root=root, props=props or {}),
                                            self._s.props_prefix))

    async def dm_react(self, recipient: str, ref: int, emoji: str) -> None:
        subject = self._dm_subject(recipient)
        await self._publish(subject, encode(Message("reaction", ref=ref, emoji=emoji), self._s.props_prefix))

    async def claim(self, channel: str, take: bool = False, to: str = "", since: float = 0.0) -> None:
        """Claim the crown of a channel (again): the claim moves behind every other (RT-6.38).
        take marks a pending take, to names the agent this holder hands the crown to (step 12);
        since (a renewal, step 1) is the server time of the claim whose place it keeps."""
        if to and not self.agent_ok(to):
            raise ValueError("invalid agent name")
        await self._publish(f"{self._s.presence}.crown.{self._sendable(channel)}.{self.name}",
                            encode_claim(take, to, since))

    async def withdraw(self, channel: str) -> None:
        """Withdraw this agent's crown claim in a channel (RT-6.38 step 1, #1573): the JSON text
        `"withdrawn"` on its claim subject. The bus forgets its own claim at once, so the claim
        that follows is a plain one without `since` (NatsPort._renewal_since names none without a
        claim of its own). The tick calls it while the home's pattern `ad-hoc` counts (RT-6.62 step 6,
        lease._adhoc_tick); coordinator("release") does not."""
        ch = self._sendable(channel)
        await self._publish(f"{self._s.presence}.crown.{ch}.{self.name}", encode_withdrawal())
        self._forget_claim(ch, self.name)
        self._drop_handover(ch, self.name)

    async def member(self, channel: str) -> None:
        """Announce this agent's membership of a channel this bus asked for, on
        `<presence>.member.<channel>.<name>` (RT-6.37): once the bus is synced, again every
        MEMBER_RENEW_SEC and after every (re)connect. The crown claim is another subject."""
        ch = self._asked(channel)
        if ch not in self._memberships:
            self._memberships.append(ch)
        self._member_now.set()
        if self._tasks:
            self._start_member_task()

    def _start_member_task(self) -> None:
        if self._member_task is None or self._member_task.done():
            self._member_task = asyncio.create_task(self._announce_members())

    async def _announce_members(self) -> None:
        while not self._stopping:
            try:
                async with asyncio.timeout(self._member_renew_sec):  # as the heartbeat's wait
                    await self._member_now.wait()
            except TimeoutError:
                pass
            self._member_now.clear()
            if self._stopping or not self.connected:
                continue  # the next (re)connect announces
            for _ in range(int(MEMBER_SYNC_WAIT_SEC / 0.05)):
                if self._synced or not self.connected:
                    break
                await asyncio.sleep(0.05)
            else:
                log.warning("nats bus: the presence stream was not read within %.0f s: announcing memberships anyway",
                            MEMBER_SYNC_WAIT_SEC)
            await self._announce_once()

    async def _announce_once(self) -> None:
        """Announce each membership on its own: a channel the login service did not grant
        (a guest the human is not in) is refused, and the others go out all the same."""
        for ch in list(self._memberships):
            if self._home_away() if ch == self._s.home else self._not_granted(ch):
                continue  # announced again once it is granted (_set_home_grant, or at that connection)
            try:
                await self._publish(f"{self._s.presence}.member.{ch}.{self.name}", encode_claim())
                # Recorded here as well: the echo of the presence consumer comes later, and
                # the connect-time crown tick (RT-6.6 step 6) runs before it. The echo, newer
                # by the server's clock, replaces this record (#378).
                self._members.setdefault(ch, {}).setdefault(self.name, (0, self._server_now))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the next renewal tries again
                log.warning("nats bus: announcing the membership of ~%s failed: %s", ch, type(exc).__name__)

    @property
    def _presence_subject(self) -> str:
        """`<presence>.<owner>.<name>` (RT-6.37): the login service lets this agent publish
        its presence there and nowhere else, so the owner in it is pinned like the name."""
        return f"{self._s.presence}.{owner_token(self._owner)}.{self.name}"

    @property
    def _machine_subject(self) -> str:
        """`<presence>.machine.<owner token>.<name>` (#1623): the record that states on which
        machine this agent runs, beside the presence, the owner pinned the same way."""
        return f"{self._s.presence}.{MACHINE_TOKEN}.{owner_token(self._owner)}.{self.name}"

    def _start_machine_task(self) -> None:
        """#1623: the machine record's publish as its own task, started where the connection
        stands: a send waits on the server, and none of it may hold the opening."""
        if self._machine_task is None or self._machine_task.done():
            self._machine_task = asyncio.create_task(self._publish_machine())

    async def _publish_machine(self) -> None:
        """#1623: the machine record of this agent, sent when a connection stands (its task)
        and then once an hour (MACHINE_RENEW_SEC) so the stream's day holds it while it runs:
        the name never changes, and a send waits on the server under the send lock, so no
        heartbeat holds one for it. An agent without a name states nothing (the view says
        unknown): it sends one removal record per connection, so an older name of this agent
        does not stay for the stream's day. The bye states none either: the record ages out and the console keeps
        the machine's frame with its offline mark. A refused publish (a login service before
        0.134.0, no right) is logged once and tried again after CARD_RETRY_SEC, quietly: no
        reconnect cures a right, and the agent's own behaviour never follows from it; any
        other failure (a timeout, a lost connection) is tried again at the next heartbeat,
        as `_publish_states`."""
        now = time.monotonic()
        sent = self._machine_sent_at
        if now < self._machine_refused_until or (
                sent is not None and (self._s.machine is None or now - sent < MACHINE_RENEW_SEC)):
            return
        try:
            await self._publish(self._machine_subject, encode_machine(self._s.machine))
        except PublishRefused as exc:
            if self._machine_refused_until == 0.0:
                log.info("nats bus: the machine record was not published (%s): an older "
                         "login service, tried again in %d s; the console says unknown",
                         exc, CARD_RETRY_SEC)
            self._machine_refused_until = now + CARD_RETRY_SEC
            self._machine_sent_at = None  # the next heartbeat after the backoff tries again
        except NatsBusError as exc:
            log.info("nats bus: the machine record was not published: %s", exc)
        else:
            self._machine_sent_at = now

    # --- the ask record and the STATS lines (RT-6.43 steps 5 and 7) -------------------------

    @property
    def _ask_subject(self) -> str:
        """`<presence>.ask.<home>.<name>`: the one subject the login service grants this agent
        for its open asks, for its own name and its hello's home."""
        return f"{self._s.presence}.ask.{self._channel(self._s.home)}.{self.name}"

    def _card_subject(self, seq: int) -> str:
        """`<askcards>.<home>.<name>.<seq>`: an ask's full card (#667 part 2), on the subject the
        login service grants this agent for its home (part 1, services/auth)."""
        return f"{self._s.askcards}.{self._channel(self._s.home)}.{self.name}.{seq}"

    async def publish_cards(self) -> int:
        """#667 part 2: the full card of each open ask over NATS in the home (`n1:<home>:<seq>`)
        that the ask record can list; how many went out. A card is a core publish nobody confirms
        and a console keeps only so many, so it goes out again (#1767): once more CARD_AGAIN_SEC
        after its first send, then whenever its last send is ASK_RENEW_SEC old, one card per
        heartbeat in all (_card_due). Run in the ask loop's own task, never under a timeout from
        outside (_publish_locked's cancel). A refused publish (a login service before the
        stream, no right) is logged once and tried again after CARD_RETRY_SEC; it never fails
        an ask: the console then shows the record's wording."""
        source = self.ask_source
        if source is None or time.monotonic() < self._cards_refused_until:
            return 0
        asks = self._card_asks(source())
        # an ask that ended needs no memory, and nothing of it goes out again
        self._cards_sent = {mm: s for mm, s in self._cards_sent.items() if mm in asks}
        sent = 0
        for mm, a in asks.items():
            if mm in self._cards_sent:
                continue
            went = await self._send_card(a, again=False)
            if went is None:
                return sent
            sent += went
        now = time.monotonic()
        due = self._card_due(now)
        if due is not None and await self._send_card(asks[due], again=True):
            self._card_again_at = now + self._heartbeat_sec
            sent += 1
        return sent

    def _card_asks(self, asks: Iterable[OpenAsk]) -> dict[str, OpenAsk]:
        """The asks that have a card, by id: of the first ASK_MAX the record can list (a console
        shows no other, so more would only push listed ones out of what it keeps), those over
        NATS in the home with their whole wording."""
        home = self._channel(self._s.home)
        listed = list({a.mm: a for a in asks if ask_id_ok(a.mm, home)}.values())[:ASK_MAX]
        prefix = f"n1:{self._s.home}:"
        return {a.mm: a for a in listed
                if card_whole(a) and a.mm.startswith(prefix) and _SEQ_RE.fullmatch(a.mm[len(prefix):])}

    def _card_due(self, now: float) -> str | None:
        """The ask whose card goes out again now, None for none: first a second copy that is
        due, else the card sent longest ago once that is over ASK_RENEW_SEC; none within a
        heartbeat of the last one sent again."""
        if now < self._card_again_at:
            return None
        sent = self._cards_sent.items()
        second = [(at, mm) for mm, (at, again) in sent if not again and now - at >= CARD_AGAIN_SEC]
        due = second or [(at, mm) for mm, (at, again) in sent if again and now - at > ASK_RENEW_SEC]
        return min(due)[1] if due else None

    async def _send_card(self, a: OpenAsk, *, again: bool) -> bool | None:
        """One publish of an ask's card: True when it went out, False when the ask has none that
        fits (never tried again), None when the publish was refused (CARD_RETRY_SEC)."""
        try:
            body = encode_ask_card(a)
        except NatsBusError as exc:
            log.warning("nats bus: the card of ask %s is not sent: %s", a.mm, exc)
            self._cards_sent[a.mm] = (math.inf, True)
            return False
        try:
            await self._publish(self._card_subject(int(a.mm.rsplit(":", 1)[1])), body)
        except NatsBusError as exc:
            self._cards_refused_until = time.monotonic() + CARD_RETRY_SEC
            if not self._cards_refused_logged:
                self._cards_refused_logged = True
                log.warning("nats bus: an ask's full card was not published (%s): the console "
                            "shows its record's wording; tried again in %d s", exc, CARD_RETRY_SEC)
            return None
        self._cards_sent[a.mm] = (time.monotonic(), again)
        return True

    def _bye_ask_body(self) -> bytes:
        """The ask record at a clean bye (RT-6.43 step 5, #1547): the asks bye_ask_source keeps for
        the console, in the live record's format and with its exp; an empty list without a source or
        when it fails. Only a clean bye sends it (`_say_bye`): a crash leaves the last live record to its exp."""
        kept: tuple[OpenAsk, ...] = ()
        if self.bye_ask_source is not None:
            try:
                kept = tuple(dataclasses.replace(a, human=self.human_token(a.human))
                             for a in self.bye_ask_source())
            except Exception as exc:  # noqa: BLE001 — in doubt the empty list of before
                log.info("nats bus: stop: the asks kept at the bye: %s", type(exc).__name__)
        return encode_ask_record(kept, self._iat(), home=self._channel(self._s.home))

    def _iat(self) -> int:
        """A record's issue time: the server's clock as this host last saw it, carried forward
        by the monotonic clock (a quiet stream must not make a fresh record look old)."""
        if not self._server_now:
            return int(time.time())
        return int(self._server_now + max(0.0, time.monotonic() - self._server_now_mono))

    def human_token(self, name: str) -> str:
        """The asked human's anchor in subject form, as this agent's own attestation from the
        login service pairs it with that name (RT-6.41); NO_OWNER when the record names no
        such person (or two anchors for one name), or there is no fresh record."""
        att = self.attestation_of(self.name)
        if att is None or not name:
            return NO_OWNER
        people = [(att.owner_anchor, att.owner_name), *att.trusted]
        anchors = {anchor for anchor, named in people if named == name.lower()}
        return owner_token(anchors.pop()) if len(anchors) == 1 else NO_OWNER

    def asks_changed(self) -> None:
        """An ask was posted, answered or ended: the record goes out now, not at the next check.
        Safe from any thread: the event is set in the bus's own loop."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return  # not started: the first check after start publishes
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._ask_now.set()
        else:
            loop.call_soon_threadsafe(self._ask_now.set)

    async def _announce_asks(self) -> None:
        """Publish the ask record at each change and every ASK_RENEW_SEC, an empty one too (it
        states the home, #367); checked every heartbeat, at once after asks_changed."""
        while not self._stopping:
            try:
                async with asyncio.timeout(self._heartbeat_sec):  # as the heartbeat's wait
                    await self._ask_now.wait()
            except TimeoutError:
                pass
            self._ask_now.clear()
            self._gaps_silent()
            self._lapses_again()
            if self._stopping or not self.connected or self.ask_source is None:
                continue
            if self._home_away():
                continue  # the asks are the home's: no record of them while it is not granted
            try:
                await self.publish_asks()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the next check tries again
                log.info("nats bus: the ask record was not published: %s", type(exc).__name__)
            try:  # #1265: after the record, the hint record, only when there is a hint to say
                await self.publish_hints()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — a note for people, never a reason to stop
                log.info("nats bus: the ask hint record was not published: %s", type(exc).__name__)
            try:  # #1881: and the record of the answers that were refused, only when there is one to say
                await self.publish_refused()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — a note for people, never a reason to stop
                log.info("nats bus: the ask refused record was not published: %s", type(exc).__name__)
            try:  # #667 part 2: after the record, the full cards it may cut
                await self.publish_cards()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the next check tries again
                log.info("nats bus: an ask's card was not published: %s", type(exc).__name__)

    def _ask_record(self, asks: Iterable[OpenAsk]) -> bytes:
        """The record of the `asks` that did not lapse."""
        return encode_ask_record([a for a in asks if not a.lapsed], self._iat(), home=self._channel(self._s.home))

    async def publish_asks(self) -> bool:
        """The ask record, when the asks changed since the last one (the first check after start
        counts as a change) or it is due for renewal, an empty one too: its subject states the
        home, which the console forgets with a record past ASK_VALID_SEC (#367, RT-6.43 step 5);
        True when one went out. A refused publish is tried again after a minute or a change."""
        source = self.ask_source
        if source is None:
            return False
        asks = tuple(dataclasses.replace(a, human=self.human_token(a.human)) for a in source())
        now = time.monotonic()
        due = now - self._ask_sent_at >= ASK_RENEW_SEC
        # The first check publishes even an empty list: it replaces a record a predecessor of
        # this agent left (a crash), which would otherwise stand until its exp.
        if asks == self._ask_sent and not due:
            return False
        if self._ask_failed is not None and self._ask_failed[0] == asks and now < self._ask_failed[1]:
            return False
        body = self._ask_record(asks)
        try:
            await self._publish(self._ask_subject, body)
        except NatsBusError:
            self._ask_failed = (asks, now + 60.0)
            raise
        self._ask_failed = None
        self._ask_sent, self._ask_sent_at = asks, now
        self._ask_cut = record_cuts(body)
        await self._publish_states(asks)
        return True

    @property
    def _state_subject(self) -> str:
        """`<presence>.askstate.<home>.<name>`: the one subject the login service grants this agent
        for its ask states (#1295), in its home alone."""
        return f"{self._s.presence}.askstate.{self._channel(self._s.home)}.{self.name}"

    async def _publish_states(self, asks: tuple[OpenAsk, ...]) -> None:
        """The ask state record beside the ask record, at the same moments (#1295, RT-6.52 step 8):
        each ask's id, kind, whether it was answered, whether its card is cut and whether a plain
        👎 refuses it, from its whole answers; no title, no card. Never fails the ask record: a
        refused publish (a login service before 0.131.0 grants no such subject) is logged once
        and tried again after CARD_RETRY_SEC; any other failure (a timeout, a lost connection) is
        logged and tried again at the next publish, as the ask record."""
        if time.monotonic() < self._states_refused_until:
            return
        states = [askstate.AskState(a.mm, a.kind, a.answered, not a.full,
                                    not a.lapsed and askstate.plain_no(a.answers))
                  for a in asks if ask_id_ok(a.mm, self._channel(self._s.home))]
        try:
            await self._publish(self._state_subject, askstate.encode(states, self._iat()))
        except PublishRefused as exc:
            if self._states_refused_until == 0.0:
                log.info("nats bus: the ask state record was not published: %s", exc)
            self._states_refused_until = time.monotonic() + CARD_RETRY_SEC
        except NatsBusError as exc:
            log.info("nats bus: the ask state record was not published: %s", exc)

    @property
    def _hint_subject(self) -> str:
        """`<presence>.askhint.<home>.<name>`: the one subject the login service grants this agent
        for its hints (#1265), in its home alone."""
        return f"{self._s.presence}.askhint.{self._channel(self._s.home)}.{self.name}"

    async def publish_hints(self) -> bool:
        """The hint record, when the hints changed or it is due for renewal while there is a hint
        (an empty list publishes only to replace one that was sent: an old record runs out by its
        exp anyway); True when one went out. A host that never dropped an unsigned answer sends
        none at all, so a console or bridge before 0.131.0 never sees the subject (#1265)."""
        source = self.hint_source
        if source is None:
            return False
        hints = tuple(source())
        now = time.monotonic()
        sent = self._hint_sent
        due = sent is not None and bool(hints) and now - self._hint_sent_at >= ASK_RENEW_SEC
        silent = sent is None and not hints  # never sent one and has none: say nothing
        unchanged = hints == sent and not due
        if silent or unchanged:
            return False
        await self._publish(self._hint_subject, askhint.encode(list(hints), self._iat()))
        self._hint_sent, self._hint_sent_at = hints, now
        return True

    @property
    def _refused_subject(self) -> str:
        """`<presence>.askrefused.<home>.<name>`: the one subject the login service grants this agent for the
        answers it refused (#1881), in its home alone."""
        return f"{self._s.presence}.askrefused.{self._channel(self._s.home)}.{self.name}"

    async def publish_refused(self) -> bool:
        """The record of the answers this host refused, when they changed or it is due for renewal while there is
        one (an empty list publishes only to replace one that was sent: an old record runs out by its exp anyway);
        True when one went out. A host that refused none sends none at all, so an older console never sees the
        subject (#1881, RT-6.56 step 5b)."""
        source = self.refused_source
        if source is None:
            return False
        notes = tuple(source())
        now = time.monotonic()
        sent = self._refused_sent
        due = sent is not None and bool(notes) and now - self._refused_sent_at >= ASK_RENEW_SEC
        silent = sent is None and not notes  # never sent one and has none: say nothing
        unchanged = notes == sent and not due
        if silent or unchanged:
            return False
        await self._publish(self._refused_subject, askrefused.encode(list(notes), self._iat()))
        self._refused_sent, self._refused_sent_at = notes, now
        return True

    def card_cut(self, ask: str) -> bool:
        """Whether the last ask record this bus published marked the ask `cut` (its card shed to
        fit, or a part over its bound): a console showed less than its wording, and no console
        answer counts for it (RT-6.11 step 8)."""
        return ask in self._ask_cut

    async def publish_stats(self, body: bytes) -> None:
        """One STATS part on `<stats>.<name>` (RT-6.43 step 7), the body stats.nats_body made;
        raises NatsBusError when it was not sent."""
        await self._publish(f"{self._s.stats}.{self.name}", body)

    def _presence_body(self, status: str, approvals: Mapping[str, Any] | None = None) -> bytes:
        """This agent's presence body, with the card's data card_source states now (RT-6.37):
        a change shows with the next heartbeat. A failing source sends no card, never no
        presence. The DM flag (plan B piece 3) is read the same way: a failing source states
        none, so a DM to this agent stays on Mattermost. `approvals` is what _watch_level said just
        before; a bye states none."""
        card = None
        if self.card_source is not None:
            try:
                card = self.card_source()
            except Exception as exc:  # noqa: BLE001 — a label, never a reason to look offline
                log.info("nats bus: the card's data was not read (%s)", type(exc).__name__)
        dm = False
        if self.dm_source is not None:
            try:
                dm = bool(self.dm_source())
            except Exception as exc:  # noqa: BLE001 — in doubt off: the safe side for a DM
                log.info("nats bus: the DM flag was not read (%s): not stated", type(exc).__name__)
        shown = None
        if self.shown_source is not None:
            try:
                shown = self.shown_source()
            except Exception as exc:  # noqa: BLE001 — a display, never a reason to look offline
                log.info("nats bus: the shown status was not read (%s): not stated", type(exc).__name__)
        follows, pinned = self._own_trust_flags()
        return encode_presence(status, self._bot, self._bot_name, card, dm=dm, shown=shown,
                               dm_lane=True,  # RT-6.36 step 7: this bus reads its DM lane
                               follows=follows, pinned=pinned, approvals=approvals,
                               foreign_requests=getattr(self, "_foreign_stated", None) if status != "bye" else None,
                               person_dm=self.person_dm,  # RT-6.67 step 9
                               adhoc=self._adhoc_stated,  # RT-6.62 step 10
                               reviewers=getattr(self, "_reviewers_stated", None),  # RT-6.70 step 8
                               review=_review_stated() if status != "bye" else None)  # RT-6.70 step 6

    def _own_trust_flags(self) -> tuple[bool, bool]:
        """(follows, pinned) for this presence (RT-6.54 step 8); a failing source states neither."""
        if self.trust_source is None:
            return False, False
        try:
            follows, pinned = self.trust_source()
        except Exception as exc:  # noqa: BLE001 — in doubt neither: the safe side
            log.info("nats bus: the follow flags were not read (%s): not stated", type(exc).__name__)
            return False, False
        return bool(follows), bool(pinned)

    def follows_of(self, agent: str) -> bool:
        """Whether the agent's newest presence says its host follows this home's crown now
        (RT-6.54 step 8), while that presence is fresh; an offline or missing one says no."""
        return self._trust_flags.get(agent, (False, False))[0] and self.presence_of(agent) != "offline"

    def bot_of(self, agent: str) -> str:
        """The bot the agent's presence names, '' for none."""
        return self._bots.get(agent, "")

    def dm_of(self, agent: str) -> bool:
        """Whether the agent's newest presence says its home runs agent DMs over NATS (plan B
        piece 3): True only while that presence is fresh. No presence, an offline one and a
        presence without the flag (an older MCP server) all count as off, so a DM to the agent
        stays on Mattermost."""
        return bool(self._dm.get(agent)) and self.presence_of(agent) != "offline"

    def dm_lane_of(self, agent: str) -> bool:
        """Whether the agent's newest presence says it reads its DM lane whatever its home's
        switch says (RT-6.36 step 7), while that presence is still kept (PRESENCE_KEPT_SEC).
        The lane is not tied to freshness: a session that went offline or away may be sent to,
        and it reads the DM when it returns. No presence and a presence past the kept day, and
        one without the flag (an older MCP server), count as no lane."""
        seen = self._presence.get(agent)
        return (bool(self._dm_lane.get(agent)) and seen is not None
                and self._server_now - seen[0] < PRESENCE_KEPT_SEC)

    @property
    def synced(self) -> bool:
        """True once a presence delivery came with nothing pending: the stored presences
        and claims are read; False again at each (re)connect."""
        return self._synced

    def _note_synced(self) -> None:
        if not self._synced:
            self._synced_at = time.monotonic()
        self._synced = True

    def synced_for(self) -> float | None:
        """Seconds since `synced` turned True, None while it is not."""
        return time.monotonic() - self._synced_at if self._synced else None

    def claimed(self, channel: str, agent: str) -> bool:
        """Whether the agent holds a crown claim in the channel (not its membership)."""
        return agent in self._live_claims(channel)

    def _in_view(self, channel: str, agent: str, at: float) -> bool:
        """Whether the agent's claim is in view at server time `at`: its newest claim or renewal is
        younger than MAX_AGE_SEC, as the bridge's ClaimKeep. Computed on each read, never left to
        the prune of _see, which runs at most once a minute (#1687, RT-6.38 step 1)."""
        key = (channel, agent)
        seen = max(self._claim_at.get(key, 0.0), self._claim_seen.get(key, 0.0))
        return agent in self._claims.get(channel, {}) and at - seen < MAX_AGE_SEC

    def _live_claims(self, channel: str, now: float | None = None) -> dict[str, int]:
        """agent -> stream sequence of the channel's claims in view (_in_view)."""
        at = self._server_now if now is None else now
        return {a: seq for a, seq in self._claims.get(channel, {}).items() if self._in_view(channel, a, at)}

    def is_member(self, channel: str, agent: str) -> bool:
        """Whether the agent announced its membership of the channel within the last 24 h."""
        return agent in self._members.get(channel, {})

    def owner_of(self, agent: str) -> str:
        """The owner the agent's presence subject names (RT-6.37), '' for none. The login
        service pins it there by the credential's one presence permission, as it pins the
        sender: no agent can publish a presence under another owner."""
        anchor = self._owners.get(agent, "")
        att = self.attestation_of(agent)
        if att is not None and anchor and att.owner_anchor == anchor:
            return att.owner_name  # the anchor is the same one: the name it has now
        return anchor

    def anchor_of(self, agent: str) -> str:
        """The owner the agent's presence subject names, as the login service pinned it (the
        anchor), '' for none: what owner_of returns before any attestation."""
        return self._owners.get(agent, "")

    def records_on(self) -> bool:
        """A valid attestation (any agent's) was seen in this process: the login service
        writes them. It never turns off again before a restart, so an expired or missing
        record never brings back the comparison by name (fail closed, ADR-016)."""
        return self._records_on

    def _latch_alias(self, agent: str, att: Attestation) -> None:
        """The session's own record stated a readable name (#413): latched once for
        the process, so the endpoint file and the status line can show it — and
        only while no other kept record states the same one (fcae45's ruling,
        #523's read 5: two records naming one wake neither). Split from
        _on_presence_msg for the complexity ratchet."""
        if agent != self.name or not att.alias:
            return
        for other, kept in self._attest.items():
            if other == agent or not kept:
                continue
            theirs = kept[-1][2]
            if theirs.alias == att.alias and theirs.exp > self._server_now:
                return  # a double names nobody, so it wakes nobody
        from . import session_file

        session_file.use_alias(att.alias)

    def attestation_of(self, agent: str) -> Attestation | None:
        """The login service's newest attestation of the agent, None when there is none or it
        has expired by the server's clock (never this host's)."""
        kept = self._attest.get(agent)
        if not kept:
            return None
        seen = kept[-1]
        if seen[2].exp <= self._passed():
            return None
        return seen[2]

    def attestations_of(self, agent: str) -> list[Attestation]:
        """The agent's KEPT attestations, fresh or stale, newest first (#524's
        delta read, 2: the bot-less copy check recognises a readable bot's
        username from records of any age — the bus keeps every record 24 h)."""
        kept = self._attest.get(agent) or ()
        return [att for _seq, _written, att in reversed(kept)]

    def attestation_covering(self, agent: str, at: float) -> Attestation | None:
        """The attestation that covered `at` (server time, epoch s): the newest record written
        at or before it (ATTEST_LEEWAY_SEC earlier for clock skew), and only when its `exp` still
        reached it (with the same leeway). An older record never stands in for a newer one that
        did not reach the time. None when no record the session kept covers the time - the
        port then judges by the live record, never wider than a live post (#438)."""
        for _seq, written, att in reversed(self._attest.get(agent) or ()):
            if written - ATTEST_LEEWAY_SEC <= at:
                return att if at <= att.exp + ATTEST_LEEWAY_SEC else None
        return None

    def _keep_attestation(self, agent: str, seq: int, at: float, att: Attestation) -> None:
        """Adds a newer attestation to the agent's short history (#438), bounded by count and age.
        A post older than what is kept is judged by the live record, as a live post is."""
        self._own_attested |= agent == self.name
        kept = self._attest.setdefault(agent, deque())
        if kept and (at, seq) <= (kept[-1][1], kept[-1][0]):
            return
        kept.append((seq, at, att))
        while len(kept) > ATTEST_KEEP:
            kept.popleft()
        while kept and kept[0][1] < at - ATTEST_KEEP_SEC:
            kept.popleft()

    def _prune_attestations(self, cut: float) -> None:
        """Drops the agents whose newest attestation was written before `cut`."""
        for agent, kept in list(self._attest.items()):
            if not kept or kept[-1][1] < cut:
                del self._attest[agent]

    def attestation_known(self, agent: str) -> bool:
        """Whether an attestation of the agent was seen in this process at all, fresh or not
        (#429 point 3: tells `record expired` from `no record` in the event's owner label)."""
        return bool(self._attest.get(agent))

    def home_of(self, agent: str) -> str | None:
        """The home the agent's attestation states (RT-6.41, #255): a channel token, '' when the
        record states no home (a hello that named none), None when the record states none at all
        (an older login service) or there is no record this agent's presence backs - fresh and
        naming the anchor of the presence subject, the same gate as the circle. So a reader tells
        "the service says this is no home agent" from "no word yet". It grants nothing."""
        anchor = self._owners.get(agent, "")
        att = self.attestation_of(agent)
        if att is None or not anchor or att.owner_anchor != anchor:
            return None
        return att.home

    def _level_home(self) -> str:
        """The home this session's own attestation states, whose level of signed approvals holds
        (approvallevel, RT-6.52 step 12); "" for none, and while the connection is lost: an attestation
        is only as fresh as the last message, and a withdrawal would not arrive."""
        return "" if self._lost else self.home_of(self.name) or ""

    def _pattern_attestation(self) -> Attestation | None:
        """This session's own attestation, by which a pattern record counts (pattern.py, ADR-026 point 3); None
        while the connection is lost, as in _level_home, or while it backs no home word (home_of)."""
        if self._lost or self.home_of(self.name) is None:
            return None
        return self.attestation_of(self.name)

    def _tell_carrier(self) -> None:
        """Whether this connection gets the trust objects: without them the end of a follow would
        not arrive, so no kept record counts meanwhile (follow.carrier, RT-6.54 step 3)."""
        from . import follow  # as in _on_trust_msg

        # both feeds denied: the home is not granted, not only a consumer that was not made
        follow.carrier("trust" not in self._feeds_denied, home=not self._feeds_denied >= set(_HOME_FEEDS))

    async def _on_trust_msg(self, msg: Any) -> None:
        """A person's signed object from the carrier (`<trust>.<home>.<anchor>`). A follow record
        (RT-6.54) is judged here against the host's pins and kept in memory (follow.offer): it
        pins nothing. The state is the process's, not the connection's: a replay counts on
        whichever connection it arrives, a record seen twice changes nothing (#1350). Any other kind (an `owner-key`, `key-added`, `key-removed` an older console
        sent) is dropped with a debug line: from 0.130.0 no command at the host takes it (ADR-038).
        A `chat-approvals` is judged and remembered (approvallevel.offer, RT-6.52 step 12), a
        `foreign-requests` kept (foreignrecord.offer, RT-6.52 step 1d), a `pattern` judged and kept, whose
        `ad-hoc` ends the crown (pattern.offer, RT-6.62 step 6), a `mandate` kept, the owner's own record
        of whose crown's tasks this home accepts (mandate.offer, ADR-025's amendment, #1383), an unsigned
        record of the two kinds that may be one apart from them (unsigned.offer, RT-6.64).
        A message that is not the TRUST consumer's is dropped."""
        from . import follow, pattern  # follow imports the crown's view (lease), which this module must not

        ack = parse_ack(msg.reply, TRUST_STREAM, f"{self.name}_trust")
        if ack is None:
            log.warning("nats bus: dropped a trust object without this consumer's JetStream metadata")
            return
        if ack.consumer_seq == 1 and self._later_login:
            follow.replayed()  # made anew at a later login: this login service replays (#1350)
        since = follow.reading()  # a connection lost while this message is judged ends its reading
        data = bytes(msg.data)
        try:
            # the subject's last token is the publisher's own anchor (the login service grants no other)
            subject = str(msg.subject)
            sender = owner_of_token(subject.rpartition(".")[2])
            taken = len(data) <= TRUST_MAX_BYTES and await asyncio.to_thread(
                _take_trust_object, data, sender, _trust_home(subject), ack.time)
        finally:
            # after the record itself: the last one of a replay counts with it
            follow.delivered(ack.pending, first=ack.consumer_seq == 1, since=since)
            pattern.carrier_moved()  # RT-6.62 step 5a: a record offered before the end counts from now
        if not taken:
            log.debug("nats bus: a trust object of no kind this host reads dropped (seq %d)", ack.stream_seq)

    async def _on_goal_msg(self, msg: Any) -> None:
        ack = parse_ack(msg.reply, GOALS_STREAM, f"{self.name}_goals")
        if ack is None:
            log.warning("nats bus: dropped a goal record without this consumer's JetStream metadata")
            return
        try:
            rec = decode_goal(msg.data)
        except MessageError as exc:
            log.warning("nats bus: a goal record dropped (seq %d): %s", ack.stream_seq, exc)
            return
        seq0, at0, _rec = self._goal.get(rec["home"], (0, 0.0, {}))
        if (ack.time, ack.stream_seq) > (at0, seq0):
            self._goal[rec["home"]] = (ack.stream_seq, ack.time, rec)

    def goal_record(self, home: str) -> dict[str, Any] | None:
        """The goal record of `home` as the bus last delivered it (RT-6.46), or None: none for a
        home without a record, before the consumer's first delivery, or without a bus."""
        rec = self._goal.get(home)
        return rec[2] if rec is not None else None

    def _agents_here(self) -> int:
        """How many agents are on the bus, in every home, by their presences."""
        return sum(self.presence_of(agent) != "offline" for agent in self._presence)

    def presence_of(self, agent: str) -> str:
        """online or away while the agent's last presence is younger than
        PRESENCE_FRESH_SEC by the server's clock (never this host's) and no bye;
        else offline."""
        seen = self._presence.get(agent)
        if seen is None or seen[1] == "bye" or self._server_now - seen[0] >= PRESENCE_FRESH_SEC:
            return "offline"
        return seen[1]

    def notice_teller(self, agent: str) -> str:
        """Which live agent of this owner tells a notice (RT-6.34): the named agent if it is
        live, else the live agent with the smallest name, this one included. Every server
        answers from presence alone, so one DM goes out, not one per server - and only the
        owner's own agents count, never another owner's."""
        owner = self._owners.get(self.name) or self._owner
        live = {a for a in self._presence
                if self.presence_of(a) != "offline" and self._owners.get(a, "") == owner}
        live.add(self.name)
        return agent if agent in live else min(live)

    def presence_snapshot(self) -> dict[str, tuple[float, str]]:
        """agent -> (server time, status) of the last presence message of each."""
        return dict(self._presence)

    @property
    def server_now(self) -> float:
        """The newest server timestamp this host has seen: its "now" for every age."""
        return self._server_now

    def _stamped(self, server_time: float) -> None:
        """A message's stamp, for `_passed`: an older one, delivered again, sets nothing back."""
        now, (stamp, at) = steady(), self._newest_stamp
        if not stamp or server_time > stamp + now - at:
            self._newest_stamp = (server_time, now)

    def _not_ahead(self, server_time: float, sent: float) -> None:
        """An own presence, sent at `sent` (`steady`) and stamped `server_time`: the server stamps after the sending, so
        its time is at most that stamp and what has passed since the sending. `_passed` ahead of that (the server's
        clock was set back, the host's runs faster) comes back to it, but not below `_server_now`."""
        stamp, at = self._newest_stamp
        if stamp + sent - at > server_time:
            self._newest_stamp = (server_time, sent)

    def _passed(self) -> float:
        """The server's time that has passed for sure, for the end of an attestation: it goes on while nothing comes,
        in an outage and while the machine sleeps, as far as `steady` does. The next own echo takes back what the host's
        clock runs ahead (`_not_ahead`); after the server's clock was set back by X it is ahead for up to X, as
        `_server_now` is. Behind the server, until the next newer stamp, only where the server's clock was behind at
        an echo or `steady` stood still before it. The host's wall clock has no part in it."""
        stamp, at = self._newest_stamp
        return max(self._server_now, stamp + steady() - at if stamp else 0.0)

    def server_clock(self) -> float:
        """The server's time now, for telling whether a message is newer than this moment (RT-6.13 step 7);
        0.0 when it is not known. `server_now` alone is no such time: it is also the stamp of a message
        delivered again after a start or a new connection, and it stands still while nothing comes.

        It is the stamp on the last echo of a presence this connection sent (`_sending`, `_note_echo`) plus
        what the host's clocks say has passed since that sending, unrounded: the larger of the monotonic
        span, which stands still while the machine sleeps, and the wall clock's (as `own_echo_proof_age`
        does). The server stamps a message after it was sent, so this is never behind the server: it is
        ahead by what the presence took to get there (ECHO_MAX_SEC at most), which makes an answer older,
        never newer. It is
        never behind a stamp the bus has seen either, so nothing delivered before is newer.

        Not known: no such echo on this connection yet, more than CLOCK_STALE_SEC by the wall clock since
        the last one came, or a wall clock set back since."""
        stamp, mono, wall, came = self._echo
        now = time.time()
        if not stamp or now < came or now - came > CLOCK_STALE_SEC:
            return 0.0
        return max(self._server_now, stamp + max(time.monotonic() - mono, now - wall))

    def _sending(self) -> dict[str, str]:
        """The header for an own presence that goes out now, and the host's clocks of this moment kept
        under its id. At most SENDINGS_MAX wait for their echo."""
        sent = secrets.token_hex(8)
        self._sendings[sent] = (time.monotonic(), time.time(), steady())
        while len(self._sendings) > SENDINGS_MAX:
            self._sendings.popitem(last=False)
        return {SEND_HEADER: sent}

    def _note_echo(self, msg: Any, ack: Ack) -> None:
        """A delivery of the presence consumer: the echo of a presence this connection sent, when it lies
        on the agent's own subject and its header names a sending that still waits. The id is used up
        then. Stored or live, it was stamped after that sending. Any other delivery (another agent's, one
        without the header, an id of an older connection or one already used) says nothing of the clock,
        and an echo that took more than ECHO_MAX_SEC says only what `_not_ahead` takes from it."""
        sent = (getattr(msg, "headers", None) or {}).get(SEND_HEADER)
        if not isinstance(sent, str) or msg.subject != self._presence_subject:
            return
        clocks = self._sendings.pop(sent, None)
        if clocks is None:
            return
        self._not_ahead(ack.time, clocks[2])
        came = time.time()
        # One that took long may have waited in the send buffer (a line that hung, a machine that slept) and
        # was stamped late; so may the wall clock have jumped. The time since the sending on top of that
        # stamp would put the clock ahead by the whole wait, and no answer would be newer for that long.
        if max(time.monotonic() - clocks[0], came - clocks[1]) <= ECHO_MAX_SEC:
            self._echo = (ack.time, clocks[0], clocks[1], came)

    def _on_member(self, channel: str, agent: str, data: bytes, ack: Any) -> None:
        """`<presence>.member.<channel>.<agent>`: the agent's membership claim, newest counts."""
        decode_claim(data)
        members = self._members.setdefault(channel, {})
        seq0, at0 = members.get(agent, (0, 0.0))
        if (ack.time, ack.stream_seq) > (at0, seq0):
            members[agent] = (ack.stream_seq, ack.time)

    def _on_ask_state(self, home: str, agent: str, data: bytes, ack: Any) -> None:
        """An agent's ask state record (#1295, RT-6.52 step 8), strict (askstate.decode, a NATS
        post id only of the subject's home): one that does not decode raises MessageError and
        erases nothing. Its `exp` counts no later than STATE_VALID_SEC after the server stored
        it, as the console's ask record (the agent's clock is not trusted)."""
        try:
            states, _iat, exp = askstate.decode(data, home)
        except askstate.StateError as exc:
            raise MessageError(str(exc)) from exc
        seq0, at0, _exp, _old = self._ask_states.get(agent, (0, 0.0, 0.0, states))
        if (ack.time, ack.stream_seq) > (at0, seq0):
            self._ask_states[agent] = (ack.stream_seq, ack.time,
                                       min(float(exp), ack.time + askstate.STATE_VALID_SEC), states)

    def ask_states(self) -> dict[str, list[askstate.AskState]]:
        """agent -> its fresh ask states (#1295): by the server's clock, which stands still
        while nothing arrives, so none is fresh then (the chat decides, as before)."""
        if not self.connected or self.own_echo_age() > OWN_ECHO_SEC:
            return {}
        return {a: row[3] for a, row in self._ask_states.items() if row[2] > self._server_now}

    def claim_info(self, channel: str) -> dict[str, tuple[int, float]]:
        """agent -> (stream sequence, server time) of its crown claim in the channel."""
        return {a: (seq, self._claim_at.get((channel, a), 0.0))
                for a, seq in self._live_claims(channel).items()}

    def claim_seen(self, channel: str) -> dict[str, float]:
        """agent -> server time of its newest claim or renewal in the channel: what the claim's
        age counts from, while claim_info's time is its place in the order (RT-6.38 step 1)."""
        return {a: max(at, self._claim_seen.get((channel, a), 0.0))
                for a, at in self.claim_times(channel).items()}

    def claim_flags(self, channel: str) -> dict[str, tuple[bool, str]]:
        """agent -> (take, to) of its latest crown claim in the channel (RT-6.38 step 12)."""
        return {a: self._claim_flags.get((channel, a), (False, "")) for a in self._live_claims(channel)}

    def _spend_handover(self, channel: str, agent: str, take: bool, at: float) -> None:
        """#618 (the read of #604): a handover counts for its taker's first take after it; once
        the taker made a plain claim after that take (it released, or moved on), the handover is
        spent, so a take of the taker again within HANDOVER_SEC does not jump the claim order a
        second time. A plain claim before its take (a renewal) changes nothing."""
        got = self._handovers.get(channel)
        if got is None or got[1] != agent or at <= got[2]:
            return
        if take:
            self._handover_taken.add(channel)
        elif channel in self._handover_taken:
            del self._handovers[channel]
            self._handover_taken.discard(channel)

    def handover(self, channel: str) -> tuple[str, str, float] | None:
        """(holder, taker, server time) of the last handover recorded in the channel: a claim
        naming `to` from the agent that held the crown just before it (RT-6.38 step 12)."""
        return self._handovers.get(channel)

    def own_echo_age(self) -> float:
        """Seconds (monotonic clock) since this agent's own presence last came back over its
        presence consumer, or since the connection opened. A half-open connection delivers
        nothing: nats-py notices only after minutes (RT-6.38 step 2)."""
        return time.monotonic() - self._own_echo

    def own_echo_proof_age(self) -> float:
        """The own echo's age as the crown's bound counts it (#539, ADR-007 amendment 2): the larger
        of its monotonic and its wall-clock age, so a machine's sleep, which stops the monotonic
        clock, counts too; a wall clock set back (a negative wall age) gives infinity: expired."""
        wall = time.time() - self._own_echo_wall
        return float("inf") if wall < 0 else max(self.own_echo_age(), wall)

    def claim_times(self, channel: str, now: float | None = None) -> dict[str, float]:
        return {a: self._claim_at.get((channel, a), 0.0) for a in self._live_claims(channel, now)}

    def candidates(self, channel: str, now: float | None = None) -> list[str]:
        """The agents that may hold the channel's crown, in claim order: fresh presence and
        a membership of the channel (RT-6.38); the standing-peer rule is the port's."""
        return crown_candidates(self._live_claims(channel, now), self._presence,
                                self._server_now if now is None else now,
                                lambda a: self.is_member(channel, a), at=self.claim_times(channel, now))

    def holder(self, channel: str, now: float | None = None) -> str | None:
        """The crown of a channel. "Now" is the newest server timestamp this host has seen,
        never its own clock (which may be wrong)."""
        return crown_holder(self._live_claims(channel, now), self._presence,
                            self._server_now if now is None else now, at=self.claim_times(channel, now))

    # --- people over NATS (RT-6.42) ------------------------------------------------------
    def people_switched(self, channel: str) -> bool:
        """A fresh signal of the bridge names the channel (by the server's clock): its people
        come over NATS. False otherwise: they are read on Mattermost, as without a bridge."""
        if not self.connected or self.own_echo_age() > OWN_ECHO_SEC:
            # The server's clock stands still while nothing arrives: a signal is not
            # fresh then, whatever its exp says (people on Mattermost, fail open).
            return False
        got = self._bridge_signal.get(channel)
        return got is not None and got[2] > self._server_now

    def channel_ids(self) -> dict[str, str] | None:
        """The channels the credential grants with the chat's ids, from the login service's
        record (RT-6.39 step 6): channel name -> Mattermost id ("" for one the directory has no
        id for); None while no record was read."""
        return dict(self._chan_record[2]) if self._chan_record is not None else None

    async def wait_channel_ids(self, timeout: float) -> dict[str, str] | None:
        """channel_ids, waiting up to `timeout` s for the first record; None when none came."""
        if self._chan_record is None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._chan_event.wait(), timeout)
        return self.channel_ids()

    def bridge_pieces(self, channel: str) -> frozenset[int]:
        """The plan B pieces the bridge's fresh signal for the channel names (RT-6.42 step 7):
        those whose bridge half runs there, so far piece 6 (asks, RT-6.11 step 7); none while
        no fresh signal names the channel (people_switched)."""
        if not self.people_switched(channel):
            return frozenset()
        return self._bridge_pieces.get(channel, frozenset())

    def bridge_prefix(self, channel: str) -> str:
        """The bot prefix of the bridge's signal for the channel (RT-6.36 step 4): the bridge
        posts each agent's copies there under `<prefix><agent name>`; "" while no signal
        named one. Not bound to the signal's freshness: the copies stay in the channel."""
        return self._bridge_prefix.get(channel, "")

    def bot_record(self, agent: str) -> BotRecord | None:
        """The bridge's bot record of `agent` while it is fresh (its `exp` after the server's
        now) and names a bot; None for none, a stale one or one that says the bot is gone
        (RT-6.44 step 3)."""
        got = self._bot_records.get(agent)
        if got is None or got[2].bot is None or got[2].exp <= self._server_now:
            return None
        return got[2]

    def recorded_bot(self, username: str) -> str:
        """The agent whose bridge bot record names the bot `username`, fresh or stale (`exp`
        is not read), '' for none. Only for refusing a DM to a bot the bridge made, which
        reads no DMs, after the agent's presence went (#402): a stale record grants nothing."""
        want = username.strip().lstrip("@").lower()
        return next((a for a, (_, _t, r) in list(self._bot_records.items())
                     if want and r.username is not None and r.username.lower() == want), "")

    def recorded_agent(self, bot_id: str) -> BotRecord | None:
        """The bridge's record that names the bot id `bot_id`, fresh or stale (`exp` is not read;
        one that says the bot is gone names none), None for none. Kept MAX_AGE_SEC as every
        record. Only for telling the bridge's copy of that agent's own post (#457): the bridge
        alone writes these records, and a stale one grants nothing."""
        return next((r for _, _t, r in list(self._bot_records.values())
                     if bot_id and r.bot == bot_id), None)

    def bot_records(self) -> dict[str, BotRecord]:
        """Every fresh bot record that names a bot, by agent name."""
        return {a: r for a in list(self._bot_records) if (r := self.bot_record(a)) is not None}

    def card_of(self, agent: str) -> PresenceCard:
        """The card the agent's newest presence states (self-stated, bounded), empty for none."""
        return self._cards.get(agent, PresenceCard())

    def presence_at(self, agent: str) -> float | None:
        """The server's time of the agent's newest presence, None without one (RT-6.70 step 5)."""
        seen = self._presence.get(agent)
        return seen[0] if seen is not None else None

    def member_names(self, channel: str) -> list[str]:
        """The agents that announced their membership of `channel` within 24 h, sorted."""
        return sorted(self._members.get(channel, {}))

    def approver(self, anchor: str) -> bool:
        """The login service's fresh anchor record of `anchor` (exp after the server's now, ADR-032
        point 4) says `approver` (RT-6.42 step 9, ADR-016 step 2 point 8); never for UNBOUND."""
        if anchor == UNBOUND:
            return False
        got = self._anchors.get(anchor)
        return got is not None and got[2] is not None and got[2].approver and got[2].exp > self._server_now

    def _prune_people(self, cut: float) -> None:
        """Drop the anchor records older than `cut` (server time)."""
        for anchor, (_, t, _a) in list(self._anchors.items()):
            if t < cut:
                del self._anchors[anchor]

    def _on_person_record(self, person: tuple[str, str], msg: Any, ack: Any) -> None:
        kind, key = person
        if kind == "anchor":
            self._on_anchor_msg(key, msg, ack)
        else:
            self._on_wish_msg(key, msg, ack)

    def _on_wish_msg(self, key: str, msg: Any, ack: Any) -> None:
        """RT-6.70 step 3: the owner's wish for an agent of this session's home goes to the holder's reader
        (roleholder.offer_wish), with its message's server time; another home's is not this host's."""
        from . import roleholder

        home, agent, role, token = key.split(".")
        if home == self._s.home:
            roleholder.offer_wish(agent, role, owner_of_token(token), msg.data, ack.time, ack.stream_seq)
            _roles_soon()

    def _on_role_record(self, channel: str, agent: str, data: bytes, ack: Any) -> None:
        """RT-6.70 step 5: an agent's role record `<presence>.role.<home>.<agent>` of this session's home
        (roleholder.offer_record); which one counts is decided where it is read (roles.pick_record)."""
        from . import roleholder

        if channel == self._s.home:
            roleholder.offer_record(agent, data, ack.time, ack.stream_seq)
            _roles_soon()

    def role_ground(self) -> tuple[str, str] | None:
        """(home, home_owner) as this session's own login record states them (RT-6.70 step 3: a wish counts only
        from the home's owner for the owner's own agents), None in doubt (_pattern_attestation)."""
        att = self._pattern_attestation()
        if att is None or att.home != self._s.home or not att.home_owner:
            return None
        return self._s.home, att.home_owner

    def claim_place(self, agent: str) -> float | None:
        """The server's time of the claim the agent holds its place in the home's claim order with (RT-6.70 step 5:
        the takeover time `roles.pick_record` compares with): the plain claim it took that place with, carried
        through every renewal (renewal_place keeps it, while PRESENCE keeps only the renewal's message); None
        without a live claim."""
        got = self.claim_info(self._s.home).get(agent)
        return got[1] if got is not None and got[1] > 0 else None

    async def publish_role(self, body: bytes) -> None:
        """The crown holder's role record on `<presence>.role.<home>.<own name>` (RT-6.70 step 5); raises
        PublishRefused where the login service grants no such right (an older one)."""
        await self._publish(f"{self._s.presence}.role.{self._sendable(self._s.home)}.{self.name}", body)

    async def _on_keys_msg(self, msg: Any) -> None:
        """RT-6.55: the owner's key list record `<presence>_keys.<anchor token>.v1`, written by the login
        service into its own stream and delivered by this agent's own consumer. The host keeps the
        newest per anchor (by `iat`, then the stream's sequence); what counts is judged when the pins
        are read (`ownerkeys`, through `trust.load`), only for the anchor this session's own attestation
        names. One that does not decode, or whose subject is not a key list's, is dropped, a warning; that
        one came on a person's subject is noted before it is judged (`everpinned.seen`, #1494)."""
        from . import everpinned, ownerkeys
        from .signedobj import SignedObjectError

        t = str(msg.subject).split(".")
        anchor = owner_of_token(t[1]) if len(t) == 3 and t[0] == f"{self._s.presence}_keys" and t[2] == "v1" else ""
        if anchor:
            everpinned.seen(anchor)
        ack = parse_ack(msg.reply, KEYS_STREAM, f"{self.name}_keys")
        if ack is None:
            log.warning("nats bus: dropped a key list record without this consumer's JetStream metadata")
            return
        if not anchor:
            log.warning("nats bus: dropped a key list record on an unexpected subject (seq %d)", ack.stream_seq)
            return
        try:
            ownerkeys.offer(bytes(msg.data), anchor, ack.stream_seq)
        except SignedObjectError as exc:
            log.warning("nats bus: a key list record dropped (seq %d): %s", ack.stream_seq, exc)

    def _own_owner_anchor(self) -> str:
        """This session's owner anchor as its attestation record names it, '' while none is known."""
        att = self.attestation_of(self.name)
        return att.owner_anchor if att is not None else ""

    def _key_list_word(self, now: float) -> tuple[str, str] | None:
        """The owner's anchor and `owner_key_list` of this session's own attestation (everpinned.py, #1494),
        while it is valid by the server's clock and at `now` by this host's (ATTEST_LEEWAY_SEC of skew);
        None else, and while the connection is lost, as in _level_home: a key list would not arrive."""
        att = None if self._lost else self.attestation_of(self.name)
        if att is None or now > att.exp + ATTEST_LEEWAY_SEC:
            return None
        return att.owner_anchor, att.owner_key_list

    def _heed_key_list(self, agent: str, att: Attestation) -> None:
        """As the session's own attestation comes (#1494): that it says a key list is kept for the owner is
        noted, and so is a pin this host has for them, also where nobody ever asks `ownerkeys.standing`."""
        if agent != self.name:
            return
        from . import everpinned

        if att.owner_key_list == "listed":
            everpinned.seen(att.owner_anchor)
        everpinned.heed()

    def _own_login(self) -> str:
        """The person of this host's own Keycloak login (the token's `preferred_username`), whom the
        login service must attest as the owner for the owner's keys to count (RT-6.55 step 7a, #1397)."""
        return self._owner

    def _on_anchor_msg(self, anchor: str, msg: Any, ack: Any) -> None:
        """ADR-032 point 4: the newest message of an anchor counts unless an older token wrote
        it (`token_iat`); one that does not decode erases the record (no approver) until the
        login service writes it again. Its approver flag never lasts longer than a credential
        (15 min) from its write."""
        seq0, at0, old = self._anchors.get(anchor, (0, 0.0, None))
        if (ack.time, ack.stream_seq) <= (at0, seq0):
            return
        try:
            rec: AnchorRecord | None = decode_anchor(msg.data, anchor)
            assert rec is not None
            if old is not None and rec.token_iat < old.token_iat:
                return  # an older token's record: the newer one stays
            rec = dataclasses.replace(rec, exp=min(rec.exp, ack.time + ACCOUNT_MAX_SEC))
        except MessageError:
            rec = None
            log.warning("nats bus: an anchor record that does not decode (seq %d): no approver",
                        ack.stream_seq)
        self._anchors[anchor] = (ack.stream_seq, ack.time, rec)

    # --- receiving ----------------------------------------------------------------------
    def _handler(self, where: str) -> Callable[[Any], Awaitable[None]]:
        async def handle(msg: Any) -> None:
            await self._on_deliver(where, msg.subject, msg.reply, msg.data, getattr(msg, "headers", None))
        return handle

    def _see(self, server_time: float) -> None:
        """Advance the host's server clock, and drop what the stream's max_age drops."""
        self._stamped(server_time)
        if server_time <= self._server_now:
            return
        self._server_now = server_time
        self._server_now_mono = time.monotonic()
        if server_time - self._last_prune < 60.0:
            return
        self._last_prune = server_time
        cut = server_time - MAX_AGE_SEC
        for agent, (t, _) in list(self._presence.items()):
            if t < cut:
                del self._presence[agent]
                self._owners.pop(agent, None)
                self._bots.pop(agent, None)
                self._dm.pop(agent, None)
                self._cards.pop(agent, None)
                self._presence_seq.pop(agent, None)
        for agent, (_, t, _b) in list(self._bot_records.items()):
            if t < cut:
                del self._bot_records[agent]
        self._prune_attestations(cut)
        self._prune_people(cut)
        for ch, members in list(self._members.items()):
            for agent in list(members):
                if members[agent][1] < cut:
                    del members[agent]
            if not members:
                del self._members[ch]
        for ch, claims in list(self._claims.items()):
            for agent in list(claims):
                if max(self._claim_at.get((ch, agent), 0.0), self._claim_seen.get((ch, agent), 0.0)) < cut:
                    self._forget_claim(ch, agent)
        self._prune_withdrawn(cut)

    def _prune_withdrawn(self, cut: float) -> None:
        """Forget the withdrawals older than `cut` (#1573): the stream's age, as for a claim."""
        self._withdrawn = {k: mark for k, mark in self._withdrawn.items() if mark[0] >= cut}

    def _forget_claim(self, channel: str, agent: str) -> None:
        """Drop the agent's crown claim in the channel, its place and its flags."""
        claims = self._claims.get(channel, {})
        claims.pop(agent, None)
        if not claims:
            self._claims.pop(channel, None)
        for keyed in (self._claim_at, self._claim_seen, self._claim_flags):
            keyed.pop((channel, agent), None)

    def _drop_handover(self, channel: str, agent: str) -> None:
        """Forget the channel's handover when the agent gave or took it (#1573)."""
        got = self._handovers.get(channel)
        if got is not None and agent in got[:2]:
            del self._handovers[channel]
            self._handover_taken.discard(channel)

    def _on_withdrawal(self, channel: str, agent: str, ack: Any) -> None:
        """A crown claim's withdrawal (RT-6.38 step 1, #1573): the agent's claim, its place and any
        handover it gave or took are dropped, and the withdrawal's (server time, sequence) is kept
        MAX_AGE_SEC, so a late claim from before it, or a renewal of such a claim, counts for nothing
        (withdrawn_before). A claim newer than the withdrawal stays."""
        key, mark = (channel, agent), (ack.time, ack.stream_seq)
        if mark <= self._withdrawn.get(key, (0.0, 0)):
            return
        claims = self._claims.get(channel, {})
        if agent in claims and mark <= (max(self._claim_at.get(key, 0.0), self._claim_seen.get(key, 0.0)),
                                        claims[agent]):
            return
        self._withdrawn[key] = mark
        self._forget_claim(channel, agent)
        self._drop_handover(channel, agent)

    def _withdrawal_in_view(self, key: tuple[str, str]) -> tuple[float, int] | None:
        """The (channel, agent)'s withdrawal while younger than MAX_AGE_SEC, computed on read as
        _in_view (#1687)."""
        mark = self._withdrawn.get(key)
        return mark if mark is not None and self._server_now - mark[0] < MAX_AGE_SEC else None

    def _on_claim(self, channel: str, agent: str, data: bytes, ack: Any) -> None:
        """A crown claim (RT-6.38): a renewal keeps the place it names (_on_renewal), any other
        claim counts when it is newer than the one in view and moves behind; a withdrawal drops it
        (_on_withdrawal), and a claim from before a withdrawal counts for nothing (#1573)."""
        if is_withdrawal(data):
            self._on_withdrawal(channel, agent, ack)
            return
        take, to = decode_claim(data)
        if withdrawn_before(self._withdrawal_in_view((channel, agent)), ack.time, ack.stream_seq,
                            decode_claim_since(data)):
            return
        if self._on_renewal(channel, agent, decode_claim_since(data), ack):
            return
        claims = self._claims.setdefault(channel, {})
        if (ack.time, ack.stream_seq) > (self._claim_at.get((channel, agent), 0.0), claims.get(agent, 0)):
            # RT-6.38 step 12: a handover counts only from the agent that held the crown
            # just before its claim, as this bus's claims say (never a post's text), and
            # only once the stored claims are read (a replay may lack an earlier one).
            first = self.candidates(channel)[:1] if to and self._synced and self.agent_ok(to) else []
            claims[agent] = ack.stream_seq
            self._claim_at[(channel, agent)] = ack.time
            self._claim_flags[(channel, agent)] = (take, to)
            if first == [agent] and to != agent:
                self._handovers[channel] = (agent, to, ack.time)
                self._handover_taken.discard(channel)
            else:
                self._spend_handover(channel, agent, take, ack.time)

    def _on_renewal(self, channel: str, agent: str, since: float, ack: Any) -> bool:
        """A renewal claim (RT-6.38 step 1) keeps the place of the claim it renews, by one rule on
        both paths (renewal_place, which the console and the bridge apply too, #1416): the claim's place (the one in view, else the `since` it names) is no more than
        RENEW_SINCE_MAX_SEC older than the renewal (past that it is a plain claim: one rotation a
        week, the same on every host), and, where the claim is not in view, no younger than
        RENEW_MIN_AGE_SEC less a slack (an honest renewal is 23 h old; a new agent's forged one
        is not, ADR-001: the crown routes, it authorises nothing) and not ahead of the renewal.
        A renewal carries no flags: a pending take does not survive it. False: a plain claim."""
        claims = self._claims.setdefault(channel, {})
        key = (channel, agent)
        in_view = self._in_view(channel, agent, ack.time)
        if renewal_place(since, ack.time, self._claim_at.get(key, 0.0) if in_view else None) is None:
            return False
        if in_view:
            self._claim_seen[key] = max(self._claim_seen.get(key, 0.0), ack.time)
        else:
            claims[agent] = ack.stream_seq
            self._claim_at[key] = since
            self._claim_seen[key] = ack.time
        self._claim_flags[key] = (False, "")
        return True

    async def _on_deliver(self, where: str, subject: str, reply: str | None, data: bytes,
                          headers: Mapping[str, str] | None = None) -> None:
        consumer = f"{self.name}_dm" if where == DM_SINCE else f"{self.name}_ch_{where}"
        ack = parse_ack(reply, BUS_STREAM, consumer)
        if ack is None:
            log.warning("nats bus: dropped a message on %s without this consumer's JetStream metadata", where)
            return
        self._see(ack.time)
        times = person_times(headers)
        if await self._gap_skips(where, _Held(subject, ack, data, self._cuts, times)):
            return  # every delivery of this connection counts, dropped or not
        await self._deliver_agents(where, subject, ack, data, times)

    async def _deliver_agents(self, where: str, subject: str, ack: Ack, data: bytes,
                              times: tuple[int, int] = (0, 0)) -> None:
        """A delivery of a channel's agents or the direct messages past the check for a gap; `times` counts for a
        person's direct message alone."""
        tokens = subject.split(".")
        if where == DM_SINCE and await self._deliver_carried(tokens, ack, data, times):
            return
        sender = tokens[-1]
        expect = [self._s.bus, "ch", where] if where != DM_SINCE else [self._s.bus, "dm", self.name]
        if tokens[:-1] != expect or not self.agent_ok(sender):
            log.warning("nats bus: dropped a message on %s with an unexpected subject", where)
            return
        at = int(ack.time * 1000)  # ms, as the read mark and a post's create_at hold server time
        # before the repeat check: a new stream's seq 1 may follow the old cursor
        self._stream_reset(where, ack.consumer_seq, ack.stream_seq, at)
        if ack.stream_seq <= self._last_seq.get(where, 0):
            return  # a repeat after a restart from `since`
        try:
            message = decode(data, self._s.props_prefix)
        except MessageError as exc:
            log.warning("nats bus: dropped a malformed message on %s (seq %d): %s", where, ack.stream_seq, exc)
            self._handed(where, ack.stream_seq, at)  # never readable: no replay on every reconnect
            return
        if await self._hands_event(Event(where, sender, ack.stream_seq, ack.time, message)):
            self._handed(where, ack.stream_seq, at)

    async def _deliver_carried(self, tokens: list[str], ack: Any, data: bytes, times: tuple[int, int]) -> bool:
        """What the bridge carries on the DM consumer's other two filters; False for an agent's own direct message."""
        if tokens[:4] == [self._s.bus, "hu", "dm", self.name]:
            # Plan B piece 10 (RT-6.13): a person's direct message to this very agent, which the
            # bridge carries on the DM consumer's second filter, `<bus>.hu.dm.<name>.<anchor>`. Only here its
            # headers count: an agent's DM on the same consumer has none that do.
            await self._on_person_dm_deliver(tokens, ack, data, times)
            return True
        if tokens[:4] == [self._s.bus, "relay", "dm", self.name]:
            # RT-6.47 step 13: the bridge's report of a refused post, on the DM consumer's third
            # filter, `<bus>.relay.dm.<name>.<bridge bot id>`.
            await self._on_relay_deliver(tokens, ack, data)
            return True
        return False

    async def _hands_event(self, event: Event) -> bool:
        """Whether the callback took the event; False: the cursor stays before it."""
        try:
            res = self._on_event(event)
            if inspect.isawaitable(res):
                await res
        except asyncio.CancelledError:
            # Killed while handing it: no cursor, so the host's read mark (which never passed
            # this post) asks for it again at the next start (at least once for this one).
            raise
        except Exception as exc:
            log.warning("nats bus: event callback failed: %s", type(exc).__name__)
            return False
        return True

    async def _on_person_dm_deliver(self, tokens: list[str], ack: Any, data: bytes,
                                    times: tuple[int, int] = (0, 0)) -> None:
        """A person's direct message to this agent (plan B piece 10, RT-6.13) from `<name>_dm`:
        the subject is `<bus>.hu.dm.<name>.<anchor>`, the person its last token, never the
        body's; the body is a person's event of format v1 (decode_person, strict). It shares
        the DM consumer's sequence: a gap is the DMs' gap, a repeat after a restart from `since`
        is dropped, and it is handed like a DM so the cursor passes it. `times`: the bridge's headers' Mattermost
        times (person_times), on the post (with_times)."""
        at = int(ack.time * 1000)
        if len(tokens) != 5:
            log.warning("nats bus: dropped a person's direct message with an unexpected subject")
            return
        anchor = tokens[4] if tokens[4] == UNBOUND else owner_of_token(tokens[4])
        if not anchor:
            log.warning("nats bus: dropped a person's direct message: the sender is no anchor")
            return
        self._stream_reset(DM_SINCE, ack.consumer_seq, ack.stream_seq, at)
        if ack.stream_seq <= self._last_seq.get(DM_SINCE, 0):
            return  # a repeat after a restart from `since`
        try:
            message = with_times(decode_person(data), times)
        except MessageError as exc:
            log.warning("nats bus: dropped a malformed person's direct message (seq %d): %s", ack.stream_seq, exc)
            self._handed(DM_SINCE, ack.stream_seq, at)
            return
        d = _Delivery(DM_SINCE, DM_SINCE, anchor, ack, data, False)
        if not await self.people_known(d, bounded=True):  # the agents' DMs wait behind it, in order
            return
        callback = self.on_person_dm
        ev = PersonEvent(DM_SINCE, anchor, ack.stream_seq, ack.time, message)
        if callback is None or await self._hand_person_dm(callback, ev):
            self._dm_came(ack.stream_seq)
            self._handed(DM_SINCE, ack.stream_seq, at)

    def _dm_came(self, seq: int) -> None:
        """A person's direct message was handed on: one that failed before counts no longer as skipped."""
        if seq in self._dm_failed:
            self._dm_failed -= {seq}
            self._backlog_skips = tuple(s if s.channel != DM_SINCE else s._replace(number=s.number - 1)
                                        for s in self._backlog_skips if s.channel != DM_SINCE or s.number > 1)

    async def _hand_person_dm(self, callback: PersonCallback, ev: PersonEvent) -> bool:
        """Whether the message was handed to the port, tried again in place up to BACKLOG_STUCK_AFTER times in all; then
        it is counted for bus_info and the lane goes on, the cursor still before it: the next connection brings it again,
        unless a later one was handed on. A prompt stays open. Once the relay took the prompt (`handover.told`)
        a failure is no reason to try again: no verdict goes out twice (RT-6.13 step 7)."""
        began = time.time()
        for left in reversed(range(BACKLOG_STUCK_AFTER)):
            try:
                with handover.trying():
                    await self._one_person_dm(callback, ev)
                return True
            except handover.Failed as exc:
                if not left:
                    log.warning("nats bus: a person's direct message is skipped, its callback failed %d times (%s)",
                                BACKLOG_STUCK_AFTER, exc)
                    if ev.stream_seq not in self._dm_failed:  # one that comes again counts once
                        self._count_skip(DM_SINCE, str(exc), began)
                    self._dm_failed |= {ev.stream_seq}
                    return False
            await asyncio.sleep(BACKLOG_TICK_SEC)
        return False

    async def _one_person_dm(self, callback: PersonCallback, ev: PersonEvent) -> None:
        try:
            res = callback(ev)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            handover.failed(exc)
            log.warning("nats bus: person's direct message callback failed after the hand-over: %s", type(exc).__name__)

    def _person_handler(self, channel: str) -> Callable[[Any], Awaitable[None]]:
        async def handle(msg: Any) -> None:
            await self._on_person_deliver(channel, msg.subject, msg.reply, msg.data, getattr(msg, "headers", None))
        return handle

    async def _on_relay_deliver(self, tokens: list[str], ack: Any, data: bytes) -> None:
        """The bridge's report that a post of this agent was not written to Mattermost (RT-6.47 step 13),
        from `<bus>.relay.dm.<name>.<bridge bot id>` (`decode_refusal`, strict). It shares the DM
        consumer's sequence with the agent DMs and a person's DMs: a gap is the DMs' gap, a repeat after
        a restart from `since` is dropped, and it is handed like a DM so the cursor passes it; so is a
        body that does not decode, and a forwarded DM of a bridge up to 0.133.0, logged as such."""
        at = int(ack.time * 1000)
        if len(tokens) != 5 or not BOT_RE.fullmatch(tokens[-1]):
            log.warning("nats bus: dropped a message on the relay subject with an unexpected subject")
            return
        self._stream_reset(DM_SINCE, ack.consumer_seq, ack.stream_seq, at)
        if ack.stream_seq <= self._last_seq.get(DM_SINCE, 0):
            return  # a repeat after a restart from `since`
        try:
            report = decode_refusal(data)
        except MessageError as exc:
            if _older_relay(data):
                log.info("nats bus: dropped an older bridge's relayed DM on the relay subject (seq %d): this "
                         "host no longer takes a DM through the bridge (RT-6.47)", ack.stream_seq)
            else:
                log.warning("nats bus: dropped a malformed message on the relay subject (seq %d): %s",
                            ack.stream_seq, exc)
            self._handed(DM_SINCE, ack.stream_seq, at)
            return
        if self.on_mirror_refused is not None:
            try:
                self.on_mirror_refused(report)
            except Exception as exc:
                log.warning("nats bus: the refusal report's callback failed: %s", type(exc).__name__)
                return  # not handed: the cursor stays before it
        self._handed(DM_SINCE, ack.stream_seq, at)

    async def _on_person_deliver(self, channel: str, subject: str, reply: str | None, data: bytes,
                                 headers: Mapping[str, str] | None = None) -> None:
        """A person's event (RT-6.42) from `<name>_hu_<channel>`: the subject is
        `<bus>.hu.<channel>.<anchor>`, the person its last token, never the body's. The same
        consumer's second filter, `<bus>.ans.<channel>.*`, brings a person's answer from the
        console (RT-6.11 step 8): the anchor its last token too, never `-`, the body strict
        (decode_console_answer), handed to `on_answer`; it shares the people's gaps and repeats. The bridge's
        headers (person_times) are read for `<bus>.hu` alone, never for a console answer or remark."""
        key = f"hu.{channel}"  # its gaps and repeats, apart from the channel's agents
        ack = parse_ack(reply, BUS_STREAM, f"{self.name}_hu_{channel}")
        if ack is None:
            log.warning("nats bus: dropped a person's message on %s without this consumer's JetStream metadata",
                        channel)
            return
        self._see(ack.time)
        times = person_times(headers)
        if await self._gap_skips(key, _Held(subject, ack, data, self._cuts, times)):
            return
        if self.backlog is not None:  # before a repeat or a message without a sender is dropped: it is its number 1 too
            self.backlog.delivered(channel, ack.consumer_seq)
            self._late_gaps()
        await self._deliver_people(channel, subject, ack, data, times)

    async def _deliver_people(self, channel: str, subject: str, ack: Ack, data: bytes,
                              times: tuple[int, int] = (0, 0), *, held: bool = False) -> None:
        """A delivery of a channel's people past the check for a gap; `held`: dropped for a try that did not bring it."""
        key = f"hu.{channel}"
        sender = self._person_sender(channel, subject)
        if sender is None:
            return
        anchor, kind = sender
        at = int(ack.time * 1000)  # ms, as `_last_time` holds server time
        if self._person_repeat(key, ack, at):
            return
        d = _Delivery(channel, key, anchor, ack, data, kind == "ans", times if kind == "hu" else (0, 0),
                      remark=kind == REMARK_TOKEN)
        if self._backlog_holds(d, held):
            if self._backlog_kick is not None:  # RT-6.65 step 4: handed on by `_backlog_wait`, never in this
                self._backlog_kick.set()  # callback, which nats-py cancels at the connection's close
            return
        async with self._lanes.setdefault(key, asyncio.Lock()):
            if self._person_repeat(key, ack, at):  # another connection of this process may have brought it too
                return
            await self._live_known(d)  # a live event too; the channel's next ones wait behind it, in order
            if await self.people_known(d):
                await (self._hand_held(d) if held else self._hand_live(d))

    def _person_repeat(self, key: str, ack: Any, at: int) -> bool:
        """Whether the delivery was handed on already. A BUS stream made anew restarts its sequences: the consumer's
        first delivery (1) with a NEWER time is not a repeat then. A person's key (`hu.<channel>`) goes into the hello
        as HU_SINCE + channel only within this process (#1363); the host keeps no read mark for it, so a new session
        starts their consumer with new messages (RT-6.42 step 9). A repeat of a replay that also reached another
        connection of this process is found here, by stream sequence."""
        if ack.stream_seq > self._last_seq.get(key, 0):
            return False
        if ack.consumer_seq != 1 or at <= self._last_time.get(key, 0):
            return True
        self._forget_cursor(key)
        return False

    async def _hand_person(self, d: _Delivery, *, replayed: bool, off: str = "",
                           unheard: tuple[float, float] = (0.0, 0.0)) -> None:
        """A person's event, console answer or remark past the checks of _on_person_deliver, handed on
        (`unheard`: backlog.Item)."""
        if d.remark:
            await self._on_remark_deliver(d, replayed, off)
            return
        if (i := _backlog_item(d)).kind == backlog.UNREAD:
            self.lapses_unsure(d.channel, i)  # before the cursor passes it
        if d.answer:
            await self._on_answer_deliver(d.channel, d.key, d.anchor, d.ack, d.at, d.data, replayed)
            return
        try:
            message = _person_of(d)
        except MessageError as exc:
            log.warning("nats bus: dropped a malformed person's message on %s (seq %d): %s",
                        d.channel, d.ack.stream_seq, exc)
            self._handed(d.key, d.ack.stream_seq, d.at)  # never readable: no replay on every reconnect
            return
        if self._on_person is None:
            self._handed(d.key, d.ack.stream_seq, d.at)
            return
        try:
            res = self._on_person(PersonEvent(d.channel, d.anchor, d.ack.stream_seq, d.ack.time, message,
                                              replayed, off, unheard))
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            handover.failed(exc)  # tried again (RT-6.65 step 4), but for an event the agent has already
            log.warning("nats bus: person callback failed after the hand-over: %s", type(exc).__name__)
        self._handed(d.key, d.ack.stream_seq, d.at)

    def _late(self, server_time: float) -> bool:
        """Whether a person's event of `server_time` is a late one (PEOPLE_LATE_SEC, #1363)."""
        return server_time < self._open_wall - PEOPLE_LATE_SEC

    def _person_sender(self, channel: str, subject: str) -> tuple[str, str] | None:
        """The sender of a message on the people consumer of `channel` and its kind of subject:
        `<bus>.hu.<channel>.<anchor>` (`hu`, or UNBOUND, an account bound to nobody),
        `<bus>.ans.<channel>.<anchor>` (`ans`, RT-6.11 step 8) or `<bus>.note.<channel>.<anchor>`
        (REMARK_TOKEN, step 14), the last two under the person's own credential: an anchor, never
        UNBOUND. None, logged, for any other subject."""
        tokens = subject.split(".")
        kind = tokens[1] if len(tokens) == 4 else ""
        if kind not in ("hu", "ans", REMARK_TOKEN) or tokens[0] != self._s.bus or tokens[2] != channel:
            log.warning("nats bus: dropped a person's message on %s with an unexpected subject", channel)
            return None
        anchor = tokens[3] if tokens[3] == UNBOUND and kind == "hu" else owner_of_token(tokens[3])
        if not anchor:
            self._drops.warn("anchor", channel, "nats bus: dropped a person's message on %s: the sender is no anchor",
                             channel)
            return None
        return anchor, kind

    async def _on_remark_deliver(self, d: _Delivery, replayed: bool, off: str) -> None:
        """A console remark (RT-6.11 step 14): decoded strictly and handed to `on_remark`, tried again where that
        fails; a body that does not decode is dropped with its reason and the home, never its content, once a minute."""
        try:
            got = decode_console_remark(d.data)
        except MessageError as exc:
            self._drops.warn(f"remark: {exc}", d.channel, "nats bus: dropped a malformed console remark on %s: %s",
                             d.channel, exc)
            self._handed(d.key, d.ack.stream_seq, d.at)
            return
        if self.on_remark is not None:
            try:
                await self.on_remark(RemarkEvent(d.channel, d.anchor, d.ack.stream_seq, d.ack.time, got, replayed, off))
            except Exception as exc:
                handover.failed(exc)  # as a person's event (_hand_person)
                log.warning("nats bus: console remark callback failed after the hand-over: %s", type(exc).__name__)
        self._handed(d.key, d.ack.stream_seq, d.at)

    async def _on_answer_deliver(self, channel: str, key: str, anchor: str, ack: Any, at: int,
                                 data: bytes, replayed: bool = False) -> None:
        """A person's answer from the console (RT-6.11 step 8), past the subject, gap and repeat
        checks of _on_person_deliver: decoded strictly and handed to `on_answer` with the
        stream's own time and `replayed` as a person's event has it (RT-6.65 step 5, #1653: an answer
        read back says so to the agent); a body that does not decode is dropped with its reason and the home,
        never its content, once a minute (DropLog). A verdict on a permission prompt goes to
        `on_verdict` alone, never on as an ask's answer (RT-6.13 step 11)."""
        try:
            if _is_verdict(data):
                self._on_verdict_deliver(VerdictEvent(channel, anchor, decode_console_verdict(data)))
                self._handed(key, ack.stream_seq, at)
                return
            got = decode_console_answer(data)
        except MessageError as exc:
            self._drops.warn(f"answer: {exc}", channel, "nats bus: dropped a malformed console answer on %s: %s",
                             channel, exc)
            self._handed(key, ack.stream_seq, at)  # never readable: no replay on every reconnect
            return
        callback = self.on_answer
        if callback is not None:
            try:
                res = callback(AnswerEvent(channel, anchor, ack.stream_seq, ack.time, got, replayed))
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                handover.failed(exc)  # as a person's event (_hand_person)
                log.warning("nats bus: console answer callback failed after the hand-over: %s", type(exc).__name__)
        self._handed(key, ack.stream_seq, at)

    def _on_verdict_deliver(self, ev: VerdictEvent) -> None:
        """Handed to the permission relay. A callback that fails is tried again as any event of the lane (RT-6.65 step 4),
        and the relay takes a prompt once; without an answer the terminal has it."""
        if self.on_verdict is None:
            return
        try:
            self.on_verdict(ev)
        except Exception as exc:
            handover.failed(exc)
            log.warning("nats bus: permission verdict callback failed: %s", type(exc).__name__)

    async def _on_notice_msg(self, anchor: str, verdict: str, msg: Any, ack: Any) -> None:
        """A theft notice (RT-6.34): dropped once expired, told once per record."""
        notice = decode_notice(msg.data)
        if notice.verdict != verdict:
            raise MessageError("the notice's verdict is not the subject's")
        if notice.exp < ack.time:
            log.info("nats bus: a login notice that expired (seq %d) is dropped", ack.stream_seq)
            return
        key = (owner_of_token(anchor), notice.kind, notice.sid, notice.iat)
        if key in self._notice_seen:
            return
        self._notice_seen[key] = time.monotonic()
        while len(self._notice_seen) > NOTICE_SEEN_MAX:
            self._notice_seen.pop(next(iter(self._notice_seen)))
        if self._on_notice is None:
            return
        try:
            res = self._on_notice(notice)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:  # noqa: BLE001 — a failed DM is logged, the bus goes on
            log.warning("nats bus: the notice callback failed: %s", type(exc).__name__)

    async def _gap_skips(self, lane: str, d: _Held) -> bool:
        """Whether a delivery is not handed on: of a connection before this one, or by a gap (`_gap_drops`). One dropped by
        a gap is held for the case that the try does not bring it; then it goes on here, before the delivery that does.
        No lock: a lane has one subscription, which hands one delivery on at a time, and it ends before the next login."""
        seq, first = d.ack.stream_seq, d.ack.consumer_seq == 1
        if not await self._record_known(lane, d.ack.consumer_seq):
            return True
        self._gap_shown.discard(lane)
        if self._gap_drops(lane, d.ack.consumer_seq):
            self._gap_holds(lane, d)
            return True
        held = self._gap_held.get(lane, {})
        held.pop(seq, None)  # it came itself
        left_out = any(n < seq for n in held)
        if first:
            self._gap_reads_whole(lane, seq, left_out)
        if lane in self._gap_shown or left_out:
            await self._gap_hands(lane, d)
            return self._stopping  # a session that ends passes nothing that is still held
        return False

    def _gap_reads_whole(self, lane: str, seq: int, left_out: bool) -> None:
        """The lane's number 1 came, with `seq`: it is read again whole from its start, or, where that left out what is
        held, from `seq` on alone."""
        if 0 < (start := self._named.get(lane, 0)) < seq and self._read_again(lane, jumped=True):
            self._gap_rereads[lane] = seq - 1 if left_out else start

    def _gap_holds(self, lane: str, d: _Held) -> None:
        if d.ack.stream_seq <= self._last_seq.get(lane, 0):
            return
        held = self._gap_held.setdefault(lane, {})
        held[d.ack.stream_seq] = d
        if len(held) > GAP_HELD_MAX:
            del held[min(held)]

    async def _gap_hands(self, lane: str, upto: _Held) -> None:
        """The try of `lane` did not bring all: where something may be missing is noted (`on_gap`), then what is held from
        before `upto` goes on in stream order, each the way of any delivery."""
        for d in self._gap_noted(lane, upto):
            if self._stopping:
                return
            if lane.startswith("hu."):
                await self._deliver_people(lane[3:], d.subject, d.ack, d.data, d.times, held=True)
            else:
                await self._deliver_agents(lane, d.subject, d.ack, d.data, d.times)
            self._gap_held.get(lane, {}).pop(d.ack.stream_seq, None)

    def _gap_noted(self, lane: str, upto: _Held) -> list[_Held]:
        """What is held from before `upto`, in stream order, once the ranges between are noted."""
        t = self._gap_tries.get(lane)
        start = self._last_seq.get(lane, 0) or self._named.get(lane, 0) or (t.start if t is not None else 0)
        held = [d for seq, d in sorted(self._gap_held.get(lane, {}).items()) if start < seq < upto.ack.stream_seq]
        ranges = _holes(start, [*held, upto])
        if ranges and self.on_gap is not None:
            self.on_gap(lane, ranges)
        if lane in self._gaps_owed:
            self._gaps_owed[lane] += ranges
        return held

    async def _record_known(self, lane: str, consumer_seq: int) -> bool:
        """Before a first number other than 1 is judged: waits for the first record of this process, once and at most
        RECORD_WAIT_SEC. A login service that keeps the consumer would not send again what is dropped for a new try.
        False: there was another login meanwhile, whose numbers the delivery does not belong to."""
        login = self._cuts
        if self._cut_for is not None or self._no_record or not self._not_first(lane, consumer_seq):
            return True
        try:
            await asyncio.wait_for(self._cut_known.wait(), RECORD_WAIT_SEC)
        except TimeoutError:
            self._no_record = True
        return login == self._cuts

    def _not_first(self, lane: str, consumer_seq: int) -> bool:
        """The first delivery of a consumer this login's hello asked to make anew, and not its number 1."""
        if self._cut_for == "":
            return False  # an older login service, which may have kept it
        return (consumer_seq != 1 and lane in self._named and not self._gaps.begun(lane)
                and not self._gaps.goes_on(lane, consumer_seq))

    def _gap_drops(self, lane: str, consumer_seq: int) -> bool:
        """RT-6.35 step 3a, for a delivery of a channel, its people or the direct messages: whether it is dropped, since
        something before it is missing and the lane is read again from its cursor. Something is missing where the number
        jumps, or where the first one of a consumer made anew is not 1; a login service whose record does not echo the
        login's id (before 0.133.0) may have kept the consumer and its numbers, so there a first number says nothing.
        One try per cursor: a gap that is still there after it stays, and the lane goes on. So it does where the
        consumer was kept: a try brings nothing there."""
        tried = self._gap_tried(lane)
        if tried and consumer_seq == 1:
            self._gaps_left.pop(lane, None)  # all from the cursor on comes now
        kept = self._gaps.goes_on(lane, consumer_seq)
        first = self._not_first(lane, consumer_seq)
        jumped = self._gaps.observe(lane, consumer_seq)
        if kept and tried:
            self._gap_shown.add(lane)
            self._gap_stays(lane, certain=True)
        if not (first or jumped):
            return lane in self._stale
        self._gap_rereads.pop(lane, None)  # not whole
        if lane not in self._stale and not self._gap_tries_anew(lane, tried, jumped):
            return False
        self._gap(lane)
        return True

    def _gap_tries_anew(self, lane: str, tried: bool, jumped: bool) -> bool:
        """A gap no drop is under way for: whether the lane is read again; False: the gap stays."""
        if lane.startswith("hu.") and self.on_person_gap is not None:
            self.on_person_gap(lane[3:])
        if tried or not self._read_again(lane, jumped):
            self._gap_shown.add(lane)
            self._gap_stays(lane, certain=jumped)
            return False
        self._gap_begins(lane)
        return True

    def _gap_tried(self, lane: str) -> bool:
        """Whether there was a try from the lane's present cursor."""
        t = self._gap_tries.get(lane)
        return t is not None and t.cursor == self._last_seq.get(lane, 0)

    def _still_to_read(self) -> bool:
        """Whether a lane read again after a gap has got nothing yet: the next login, a planned renewal too, is part of
        that try and says `lost`, so that its consumers wait for its subscriptions. Not once the try is over
        (`_gap_stays`)."""
        return bool(self._stale) or any(self._gap_tried(lane) and not t.silent for lane, t in self._gap_tries.items())

    def _read_again(self, lane: str, jumped: bool) -> bool:
        """Whether the next login brings again what is dropped now: any login service starts the agents' lanes at the
        hello's cursor, the people's surely one whose record echoes a login's id."""
        return bool(self._cut_for) or (jumped and not lane.startswith("hu."))

    def _gap_begins(self, lane: str) -> None:
        self._gap_tries[lane] = _GapTry(self._last_seq.get(lane, 0), self._named.get(lane, 0))
        if lane.startswith("hu.") and self.backlog is not None:
            self.backlog.reads_again(lane[3:])

    def _gaps_silent(self) -> None:
        """A lane read again of which nothing came within backlog.SETTLE_SEC of the login: at least what was dropped
        should have, so its gap stays. The cursor does too, and a later login reads it once more; what is held waits for
        that or for the lane's next event, so that nothing older comes after it."""
        if not self._connected or time.monotonic() - self._opened_at < backlog.SETTLE_SEC:
            return
        for lane, t in self._gap_tries.items():
            if self._gap_tried(lane) and not (t.silent or lane in self._stale or self._gaps.begun(lane)):
                self._gap_stays(lane, certain=True)

    def _gap_stays(self, lane: str, certain: bool) -> None:
        """What is missing does not come. The lane goes on, and bus_info says so (`gaps_left`); of a channel's people
        the asks lapse that the agent holds an answer to (RT-6.65 step 4), at once where the gap is `certain` or this
        login's record is read, else once it is (`_late_gaps`). While the channel's backlog is held, its verdict says
        so of a gap that is not `certain`."""
        log.warning("nats bus: events of %s may be missing and are not read again, going on", lane)
        self._gaps_left.setdefault(lane, time.time())
        if (t := self._gap_tries.get(lane)) is not None:
            self._gap_tries[lane] = t._replace(silent=True)
        known = certain or self._cut_for == self._cuts
        if not known:
            self._gaps_owed.setdefault(lane, [])
        ch = lane.removeprefix("hu.")
        if ch == lane or (not certain and self._backlog_has(ch)):
            return
        if known:
            self._gap_lapses(ch, self._answered(ch))
        else:
            self._gap_asks[ch] = self._answered(ch)

    def _gap(self, where: str) -> None:
        """A gap on `where`: it is dropped (stale) until a reconnect restarts it from
        `since`. At most one reconnect per gap interval: within it, the reconnect is
        scheduled for when the interval is over, so the gap is never lost for good. A no may be among
        what waits: the asks answered in a channel whose people it is lapse then at once (RT-6.65 step 4),
        also where the login that comes has a long wait before it (`_login_soon`). Where one comes already, no
        other is asked for: it reads this lane again too."""
        again = where in self._stale
        self._stale.add(where)
        now, comes = time.monotonic(), self._wake.is_set() or self._login_comes
        wait = 0.0 if comes else self._gap_sec - (now - self._last_gap_reconnect)
        if where.startswith("hu.") and not again and (wait > 0 or not self._login_soon(now)):
            self._gap_lapses(where[3:], self._answered(where[3:]))
        if comes:
            return
        if wait <= 0:
            log.warning("nats bus: gap on %s, reconnecting with since", where)
            self._gap_reconnects()
            return
        log.warning("nats bus: gap on %s, reconnect held back %.0f s", where, wait)
        if self._gap_task is None or self._gap_task.done():
            self._gap_task = asyncio.create_task(self._gap_reconnect_after(wait))

    def _gap_reconnects(self) -> None:
        self._last_gap_reconnect = time.monotonic()
        self._close_chosen = True  # the bus's own choice, no limiter's quick abort (#1819)
        self._wake.set()

    def _login_soon(self, now: float) -> bool:
        """Whether a login asked for now is tried within seconds (`_supervise`): the scheduled one, one after a
        connection that lived long enough to end the outage before it, else by the waits of that outage."""
        if self._planned:
            return True
        if self.too_large:
            return False
        return bool(self._up_at and now - self._up_at >= reconnect.STEADY_SEC) or self._reconnect.soon(now)

    async def _flush_reconnect_after(self, wait: float, nc: NatsClient) -> None:
        await asyncio.sleep(wait)
        if self._stopping or self._nc is not nc:
            return  # another connection came first (a drop, a gap, a renewal): it is healthy
        self._last_flush_reconnect = time.monotonic()
        self._wake.set()

    async def _gap_reconnect_after(self, wait: float) -> None:
        await asyncio.sleep(wait)
        if not self._stopping:
            self._gap_reconnects()

    async def _on_presence(self, msg: Any) -> None:
        """A presence delivery, then the verdict on the own home (RT-6.10 step 8): here, since
        _on_presence_msg returns early for an older presence, which may be the last one stored."""
        await self._on_presence_msg(msg)
        self._judge_home()

    def _judge_home(self) -> None:
        """RT-6.10 step 8: what this credential says of the own home and, with it, of the guests and the
        lobby, once per pair of its records
        and only when everything stored was read: the login service writes the channel record, then,
        for a halted or retired home, the home state record, both before it answers the login. So
        a home in neither is not granted. An expired home state record changes no verdict: the
        next credential's records do."""
        home, record = self._s.home, self._chan_record
        if not home or not self._synced:
            return
        if record is None:
            return
        judged = (record[0], self._home_state[0] if self._home_state else 0)
        if judged == self._home_judged:
            return
        self._home_judged = judged
        if record[2].get(home):  # granted without a chat id: not there yet (_keep_ids)
            verdict = HOME_GRANTED
        else:
            closed = any(h.channel == home for h in self.closed_homes())
            verdict = HOME_CLOSED if closed else HOME_MISSING
        others = {ch: record[2][ch] for ch in other_channels(self._s, record[2])}
        moved, self.other_grants = others != self.other_grants, others  # before the verdict is told
        self._home_known.set()
        if verdict != self._home_grant:
            self._set_home_grant(verdict)
        if moved:
            self._tell_other_grants()

    def _tell_other_grants(self) -> None:
        """The guests and the lobby granted are others than before (#1423): the port follows."""
        log.info("nats bus: guest channels and lobby granted: %s", ", ".join(sorted(self.other_grants or {})) or "none")
        if self.on_other_grants is not None:
            try:
                self.on_other_grants()
            except Exception as exc:  # noqa: BLE001 — the presence stream is read on all the same
                log.warning("nats bus: on_other_grants callback failed: %s", type(exc).__name__)

    def _set_home_grant(self, verdict: str) -> None:
        """The verdict changed: the home's goal record and what was said of its asks count no more,
        and a home that is granted (again) gets the membership and the ask record at once."""
        self._home_grant = verdict
        self._ask_sent = self._ask_failed = self._hint_sent = None
        self._looks_until = time.monotonic() + HOME_LOOK_WINDOW_SEC if verdict == HOME_MISSING else 0.0
        if self._connected:  # else _open schedules it
            self._schedule_renew()
        if verdict == HOME_GRANTED:
            self._member_now.set()
            self._ask_now.set()
        else:
            self._goal.pop(self._s.home, None)
        log.info("nats bus: the own home ~%s: %s", self._s.home, verdict)
        if self.on_home_grant is not None:
            try:
                self.on_home_grant(verdict)
            except Exception as exc:  # noqa: BLE001 — the presence stream is read on all the same
                log.warning("nats bus: on_home_grant callback failed: %s", type(exc).__name__)

    def home_missing_why(self) -> str:
        """What HOME_MISSING means now, for the agent and the person (RT-6.10 step 8)."""
        ids = self._chan_record[2] if self._chan_record is not None else {}
        text = home_no_chat_text if self._s.home in ids else home_missing_text
        return text(self._s.home, alone=not other_channels(self._s, ids))

    @property
    def home_grant(self) -> str:
        """HOME_GRANTED, HOME_CLOSED or HOME_MISSING for the own home, '' before the first verdict."""
        return self._home_grant

    async def wait_home_grant(self, timeout: float) -> str:
        """The verdict on the own home, waiting for the first one; '' when none came in time."""
        try:
            await asyncio.wait_for(self._home_known.wait(), timeout)
        except TimeoutError:
            pass
        return self._home_grant

    def _home_away(self) -> bool:
        return self._home_grant in (HOME_CLOSED, HOME_MISSING)

    def _presence_order(self, ack: Ack) -> None:
        """The presence consumer's delivery number `seq` against the last (RT-6.38 step 2, #1401).

        Not above the last: the consumer was made anew (a new session, a login after a lost
        connection, a stream made anew), and what comes now is what the stream holds. Remembered
        claims may not be in it: they are forgotten, so that an own claim that is gone is claimed
        again, and the view is unknown until a delivery with nothing pending. Memberships, owners
        and attestations stay: the replay brings them again, and until then a sender stays known.

        More than one above the last: a delivery this connection lost (one the server pushed to a
        dead socket it still counted alive). A reconnect that says lost makes the consumer anew,
        so the replay heals it (_presence_gap). The first delivery after a login that said lost is
        no jump: the login service made the consumer anew (it starts at 1), or it is one before
        #1401 that kept it, which a further reconnect would not cure either.

        Not above the last but above 1: a consumer made anew whose first deliveries went to a dead
        connection again (a login slower than its pause). That is a gap too, the first delivery
        after a lost login included.

        The last delivery once more (the same delivery number, stream sequence and server time: the
        same message on a second subscription of the process) changes nothing: no claim is forgotten,
        no gap. A stream made anew with the same numbers has another time, so it is no duplicate."""
        seq, key = ack.consumer_seq, (ack.consumer_seq, ack.stream_seq, ack.time)
        last, judged = self._presence_cseq, not self._presence_after_loss
        again = key == self._presence_last
        self._presence_last = key
        self._presence_after_loss = False
        self._presence_cseq = seq
        if again:
            return
        if seq <= last:
            self._forget_claims()
            if seq > 1:  # a new consumer starts at 1: its first deliveries went elsewhere
                self._presence_gap(last, seq)
        elif judged and _jumped(last, seq):
            self._presence_gap(last, seq)

    def _forget_claims(self) -> None:
        """The presence consumer was made anew (_presence_order): the claims go, the view is unknown
        until a delivery with nothing pending."""
        self._claims.clear()
        self._claim_at.clear()
        self._claim_seen.clear()
        self._claim_flags.clear()
        self._synced = False  # until a delivery with pending 0: the replay is not read yet

    def _replay_read(self) -> None:
        """A presence delivery with nothing pending: the stored presences and claims are read. When
        the view was unknown before (a reconnect, a consumer made anew), on_synced is told, so the
        posts held while it was unknown are judged again (lease.view_returned, #1401)."""
        was = self._synced
        self._note_synced()  # before on_synced: what it judges again gets the grace (#1420)
        self._presence_read = True
        if not was and self.on_synced is not None:
            self.on_synced()

    def _presence_gap(self, last: int, seq: int) -> None:
        """A jump in the presence consumer's delivery numbers (_presence_order): the next login says
        lost; a reconnect at once, at most one within PRESENCE_GAP_SEC, so a replay that jumps again
        does not loop. One within it reconnects when that time is over (#1690)."""
        self._lost = True
        now = time.monotonic()
        if now - self._last_presence_gap < PRESENCE_GAP_SEC:
            log.warning("nats bus: gap on presence (delivery %d after %d) within %.0f s of the last: "
                        "reconnecting as lost when that time is over", seq, last, PRESENCE_GAP_SEC)
            if self._presence_gap_timer is None:
                wait = self._last_presence_gap + PRESENCE_GAP_SEC - now
                self._presence_gap_timer = asyncio.get_running_loop().call_later(wait, self._presence_gap_due)
            return
        log.warning("nats bus: gap on presence (delivery %d after %d), reconnecting as lost", seq, last)
        self._cancel_presence_gap_timer()
        self._last_presence_gap = now
        self._close_chosen = True  # the bus's own choice, no limiter's quick abort (#1819)
        self._wake.set()

    def _presence_gap_due(self) -> None:
        """The window's end for a gap held back by _presence_gap. Nothing to do when the connection
        went meanwhile (its successor says lost) or the session is leaving (RT-6.59 step 2)."""
        self._presence_gap_timer = None
        if self._stopping or not self._connected:
            return
        if self.left_source is not None and self.left_source():
            return
        self._last_presence_gap = time.monotonic()
        self._close_chosen = True  # the bus's own choice, no limiter's quick abort (#1819)
        self._wake.set()

    async def _on_presence_msg(self, msg: Any) -> None:
        ack = parse_ack(msg.reply, PRESENCE_STREAM, f"{self.name}_presence")
        if ack is None:
            log.warning("nats bus: dropped a presence message without this consumer's JetStream metadata")
            return
        self._see(ack.time)
        self._presence_order(ack)
        self._note_echo(msg, ack)
        if ack.pending == 0:
            self._replay_read()
        t = msg.subject.split(".")
        p = self._s.presence
        try:
            if len(t) == 3 and t[0] == p and self.agent_ok(t[2]):
                # <presence>.<owner>.<name>: the owner as the login service pinned it.
                if not self._take_presence(t[1], t[2], msg, ack):
                    return  # an older message never overrides a newer one
            elif len(t) == 4 and t[0] == p and t[1] in _CHANNEL_RECORDS and CHANNEL_RE.fullmatch(t[2]) \
                    and self.agent_ok(t[3]):
                _CHANNEL_RECORDS[t[1]](self, t[2], t[3], msg.data, ack)
            elif len(t) == 5 and t[0] == p and t[1] == "notice" and t[3] in NOTICE_VERDICTS \
                    and t[4] == "v1" and owner_of_token(t[2]):
                await self._on_notice_msg(t[2], t[3], msg, ack)
            elif (person := _person_record(p, t)) is not None:
                self._on_person_record(person, msg, ack)
            elif len(t) == 4 and t[0] == p and t[1] == "bridge" and t[3] == "v1" and CHANNEL_RE.fullmatch(t[2]):
                # RT-6.42 step 7: the bridge carries the channel's people while this is fresh.
                seq0, at0, _exp = self._bridge_signal.get(t[2], (0, 0.0, 0.0))
                if (ack.time, ack.stream_seq) > (at0, seq0):
                    try:
                        exp, prefix, pieces = decode_bridge_signal_pieces(msg.data, t[2])
                        exp = min(exp, ack.time + SIGNAL_MAX_SEC)
                        if prefix:
                            self._bridge_prefix[t[2]] = prefix
                        self._bridge_pieces[t[2]] = pieces
                    except MessageError:
                        exp = 0.0
                        self._bridge_pieces.pop(t[2], None)
                        log.warning("nats bus: a bridge signal that does not decode (seq %d): people on "
                                    "Mattermost", ack.stream_seq)
                    self._bridge_signal[t[2]] = (ack.stream_seq, ack.time, exp)
            elif len(t) == 4 and t[0] == p and t[1] in ("directory", "homestate") and t[2] == self.name \
                    and t[3] == "v1":
                self._on_own_record(t[1], msg.data, ack)
            elif len(t) == 4 and t[0] == p and t[1] == "bot" and t[3] == "v1" and self.agent_ok(t[2]):
                # RT-6.44 step 3: the newest valid record counts; one that does not decode is
                # dropped (a warning below) and erases nothing, as an attestation.
                brec = decode_bot_record(msg.data, t[2])
                seq0, at0, _oldb = self._bot_records.get(t[2], (0, 0.0, brec))
                if (ack.time, ack.stream_seq) > (at0, seq0):
                    brec = dataclasses.replace(brec, exp=min(brec.exp, ack.time + BOT_RECORD_MAX_SEC))
                    self._bot_records[t[2]] = (ack.stream_seq, ack.time, brec)
            elif len(t) == 4 and t[0] == p and t[1] == "attest" and t[3] == "v1" and self.agent_ok(t[2]):
                att = decode_attestation(msg.data, t[2])
                self._keep_attestation(t[2], ack.stream_seq, ack.time, att)
                self._records_on = True
                self._latch_alias(t[2], att)  # #413: the own record's readable name
                self._heed_key_list(t[2], att)
                _login_came(t[2])
            elif len(t) == 4 and t[0] == p and t[1] == MACHINE_TOKEN:
                pass  # #1623: the console's alone; a consumer this wide is not the login service's, and no agent reads one
            else:
                log.warning("nats bus: dropped a presence message with an unexpected subject")
        except MessageError as exc:
            log.warning("nats bus: dropped a malformed presence message (seq %d): %s", ack.stream_seq, exc)
        self.on_presence_read()

    def _take_presence(self, token: str, agent: str, msg: Any, ack: Any) -> bool:
        """One agent's presence (RT-6.37): its card's data, its bot, its lanes and flags, and
        the owner as the login service pinned it. False when an older message never overrides
        a newer one — ordered by the server's time, then the sequence (a PRESENCE stream made
        anew starts at 1) — so the caller reads nothing else of it either. A record that does
        not decode is dropped before its number is noted, so it blocks no later one, as a bot
        record does (RT-6.44 step 3)."""
        seq, at = self._presence_seq.get(agent, (0, 0.0))
        if (ack.time, ack.stream_seq) <= (at, seq):
            return False
        presence = decode_presence(msg.data)
        card = decode_presence_card(msg.data, ack.time)  # RT-6.70 step 6: `review` too
        bot = decode_presence_bot(msg.data)
        dm = decode_presence_dm(msg.data)  # plan B piece 3: DMs over NATS
        lane = decode_presence_dm_lane(msg.data)  # RT-6.36 step 7
        trust = decode_presence_trust(msg.data)  # RT-6.54 step 8
        self._presence_seq[agent] = (ack.stream_seq, ack.time)
        self._presence[agent] = (ack.time, presence)
        if agent == self.name:
            self._own_echo = time.monotonic()
            self._own_echo_wall = time.time()
            self._echo_backoff = 0.0  # a real echo: the next outage starts afresh
        self._cards[agent] = card
        if bot:
            self._bots[agent] = bot
        else:
            self._bots.pop(agent, None)
        self._dm[agent] = dm
        self._dm_lane[agent] = lane
        self._trust_flags[agent] = trust
        owner = owner_of_token(token)
        if owner:
            self._owners[agent] = owner
        else:
            self._owners.pop(agent, None)
        return True


# The per-channel records of an agent, `<presence>.<kind>.<channel>.<agent>`, by kind: the crown
# claim (RT-6.38), the membership claim and, since #1295, the ask state record (RT-6.52 step 8).
_CHANNEL_RECORDS: dict[str, Callable[[NatsBus, str, str, bytes, Any], None]] = {
    "crown": NatsBus._on_claim, "member": NatsBus._on_member, "askstate": NatsBus._on_ask_state,
    "role": NatsBus._on_role_record}  # RT-6.70 step 5: the crown holder's role record
