"""WebSocket inbox: classify posts and wait for relevant events.

The live events come from an events.EventSource (nats_port.NatsEvents, unless the
inbox is handed another); the inbox reads no wire format and talks to the chat
through the port.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection, Iterator
from dataclasses import InitVar, dataclass, field, replace
from types import MappingProxyType
from typing import Any

from . import (a2a, asklapse, askroute, asks, backlog, comeback, compose, ctxhandover, departed, foreigngate, gate, identity, lease, mandate, opencall, ownpost, persondm,
               latepost, receipt, remind, stats, statuspost, takenback, unread, watermark, refusals)
from .buserror import BusRuntimeError
from .channel import RemarkWakes, answers_person, broadcast, names_others
from .compose import BusClient
from .events import ChatEvent, EventSource, MembershipEvent, PostEvent, ReactionEvent, RemarkEvent
from .homes import guest_ids, lobby_ids, watched_channel_ids
from .model import Channel, Post, Reaction, UnreadChannel

log = logging.getLogger(__name__)


# RT-6.11 step 14: a console remark. Like a reaction no post of the channel: it moves no read mark.
REMARK = "remark"
NOT_POSTS = ("reaction", REMARK)
# Events the server raises itself, with no post behind them: a stall (RT-6.19),
# a question passed on to the human (RT-6.25 step 6), a queued ask posted (RT-6.11), the
# crown moved to or from this agent by its server's own view (ADR-007 amendment 2 point 2,
# crownmove.py; never a post's: a crown_moved post is QUIET).
OWN_EVENTS = ("stall", askroute.KIND, askroute.POSTED, a2a.CROWN_MOVED, ctxhandover.KIND,
              refusals.KIND,
              a2a.HOME_ACCESS,  # ... the own home, a guest or the lobby came or went (RT-6.10 step 8)
              a2a.ASK_LAPSED,  # ... an open ask of the agent's lapsed (RT-6.11)
              a2a.SESSION_BACK)  # ... the session is back after a leave (RT-6.59 step 4)
# Of these, the ones that only inform (RT-6.14 step 8): a stall wakes the 👑, they do not.
FYI_EVENTS = (askroute.KIND, askroute.POSTED, ctxhandover.KIND, refusals.KIND, a2a.SESSION_BACK)


def _answer_marks(signed: bool, expired: bool, refused: str = "") -> dict[str, Any]:
    """What the port's own check found of a console answer's signed approval: `signed` (RT-6.56), or `expired`
    for one that ran out before it was read (step 5a, #1656), or the rule that refused it (step 5b, #1881) — never
    two of them."""
    if expired:
        return {"expired": True}
    if refused:
        return {"refused": refused}
    return {"signed": True} if signed else {}


@dataclass
class ClassifiedEvent:
    kind: str  # mention | dm | watched_channel | reaction (to an open ask) | remark (REMARK) | OWN_EVENTS
    post: Post
    channel: Channel | None = None
    # A reaction's emoji and ask (RT-6.11); None for a post.
    raw: dict[str, Any] | None = None
    # D, G, O or P as the live event named it (PostEvent.channel_type); None
    # when it named none or the post came from the backfill.
    channel_type: str | None = None
    # RT-6.16: why the post wakes nobody here; "" when it is not gated.
    gated: str = ""
    # RT-6.16 step 4: the gate judged it and it addresses nobody here, or it is an ANSWER in a thread this agent
    # did not start (RT-6.14 step 8); whether it counts is asked at each count.
    unaddressed: bool = False
    # RT-6.14 step 8: the post named an agent that was awake when it arrived here (channel.names_others), so it wakes
    # only those: kept for every later judging of this event, whatever that agent does since. None: not yet told.
    named_awake: bool | None = None
    # RT-6.14 step 8: another agent's post for the agents it names: here only for the digest.
    for_named: bool = False
    # RT-6.14 step 8, #1843: another agent's pure status post in the home (statuspost.of), "" for any other.
    status: str = ""
    # ... and its `ACK` may answer the own HANDOVER by its thread, which the inbox does not read (server._settle_ack).
    # `ack_asked`: its thread is being read; `ack_open` ends with the answer in `status`.
    ack_open: bool = False
    ack_asked: bool = False
    # RT-6.21: the departed agents it mentions, for the agent that answers.
    departed: str = ""
    # RT-6.21: the live agents it mentions that are not in its channel,
    # `<agent> (~<home>)`, for the agent that answers; its task (RT-6.5).
    not_here: str = ""
    # RT-6.22: the post is in a guest channel (not the home, not the lobby).
    guest: bool = False
    # RT-6.22 step 3: the post is in the lobby (CB_AGENT_LOBBY), which is not the home.
    lobby: bool = False
    # RT-6.12 step 3: a post_edited that made the post name this bot. Its post
    # is behind the read watermark: it neither holds the mark nor waits by it;
    # the hooks' count adds it (edits()).
    edited: bool = False
    # RT-6.42 step 12: a person's post or reaction read back through the bridge's history
    # after an outage, late: the agent reads its thread before acting on it.
    replayed: bool = False
    # RT-6.65 step 8: a person's post from while the session was off, never trusted as an instruction: why
    # (comeback.AWAY, UNMATCHED, ASK, UNSURE or UNJUDGED). The item drops from_trusted_human and says `stale` with its
    # `stale_hint`. "" for every other post, a reply on an open ask from a whole backlog included.
    stale: str = ""
    # RT-6.47 step 13: the lines of a mirror_refused event, by post id.
    lines: dict[str, str] = field(default_factory=dict)
    # RT-6.63: a foreign request the person's setting accepts (an answer, information only) ...
    request_ok: bool = False
    # ... or one held back: its post is blanked to "held back, from <who>", and it is gated.
    held_back: bool = False
    # ... its number among this process's holds (Gate.blanked), and whether the post was handed over since: then
    # the event is dropped where it would reach the agent (Gate.superseded; #1613).
    held_stamp: int = 0
    handed_since: bool = False
    # RT-6.63 step 7: the foreign gate's entry brings the post back until it is collected (foreignsweep.entry_owes), so the
    # lane's read mark, which may be past it, neither waits for it nor goes back.
    owed: bool = False
    # RT-6.63: judged again (foreigngate.Gate.rejudge): it acts only while its entry still waits.
    rejudged: bool = False
    # RT-6.65: a person's event over NATS (backlog.Pin): the durable people position stays before it while the
    # queue or the foreign gate keeps it, and passes it once it is handed over or dropped.
    mark: Any = field(default=None, repr=False, compare=False)
    # When this inbox got the event (epoch s): a listener's digest counts from here (RT-6.2 step 4).
    queued_at: float = field(default_factory=time.time, compare=False)


# RT-6.12 step 3: an edited post (PostEvent.edited) wakes the bot only when
# the edit made it a mention or DM to it, once per post, and only within a
# day of the post.
ADDRESSED = ("mention", "dm")
PERSON_DM = "dm"  # RT-6.67 step 10: the kind of a person's direct message, whatever its text names


def _dm_kind(post: Post, kind: str) -> str:
    """RT-6.67 step 10: a person's direct message (persondm.task_only) is a `dm` also where it names the agent,
    and never an `ask-mode` or mandate post (RT-6.25, RT-6.26: those are a trusted human's in the home)."""
    return PERSON_DM if persondm.task_only(post) else kind


def _reply_key(post: Post, root: str) -> str:
    """What the gate's one answer is claimed by (RT-6.16 step 3): the thread; for a person's direct message,
    which has none, the person (RT-6.67 step 10)."""
    return gate.dm_claim(post.user_id) if persondm.task_only(post) else root


def _first_reply(me: str, event: ClassifiedEvent, root: str) -> bool:
    """Claims the gate's answer: once per thread, and in a person's DM once per person in gate.DM_REPLY_SEC,
    since each such line counts against the replies the bridge sends into DMs in a minute (RT-6.67 step 10).
    False for a person's direct message from before this process was on the bus (`stale`): it is read back late,
    and an answer now would be to a message of another time."""
    post = event.post
    if not persondm.task_only(post):
        return gate.first_reply(me, root)
    if event.stale:
        return False
    return gate.first_reply(me, _reply_key(post, root), every=gate.DM_REPLY_SEC)


def _forgets(exc: Exception) -> bool:
    """Whether a failed answer of the gate gives its claim back (RT-6.16 step 3): not where the send ended in
    doubt (`maybe_sent`, RT-6.67 step 11), since the line may stand there and the next post would bring a second."""
    return not getattr(exc, "maybe_sent", False)


# A call joins a connect under way for at least this long (RT-6.2 step 1): a one-second check on a
# reconnect gets through a short backfill instead of always answering "catching up".
CONNECT_JOIN_MIN_SEC = 5.0
TRIES, TRY_AGAIN_SEC = 5, 0.5  # an answer, a withdrawal or a console remark whose hand-over fails (RT-6.65 step 4), as natsbus.BACKLOG_STUCK_AFTER and _TICK_SEC
PEOPLE_POLL_SEC = 0.1  # how often a read looks whether what people sent can be judged now (RT-6.42 step 9a)

# An older ask's question, `🙋 @<human> — **<need>**`, as client.ask_title
# reads it from a post without props (RT-6.11 step 1).
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)


def _made_up(raw: dict[str, Any], *, id: str, message: str, create_at: int, root_id: str = "",
             channel_id: str = "", user_id: str = "") -> Post:
    """A post the server makes up (a reaction to an ask, RT-6.11; an event of
    its own, RT-6.19), as client.post_of reads `raw`, which holds these
    values and no props: its kind, PR and branch come from its text."""
    kind = a2a.kind_of(raw)
    bold = _BOLD.search(message) if kind == a2a.ASK else None
    return Post(id=id, channel_id=channel_id, root_id=root_id, user_id=user_id,
                create_at=create_at, message=message, kind=kind, intent=a2a.intent_of(raw),
                to=a2a.ALL if a2a.to_all(raw) else "", pr=a2a.pr_of(raw),
                branch=a2a.branch_of(raw), crowned=a2a.crowned(raw),
                title=" ".join(bold[1].split()) if bold else "",
                props=MappingProxyType({}), raw=MappingProxyType(dict(raw)))


def classify_post(
    post: Post | None,
    *,
    bot_user_id: str,
    bot_username: str,
    channel_type: str | None = None,
    watched_channel_ids: set[str] | frozenset[str] | None = None,
    own_names: Collection[str] = (),
) -> str | None:
    """Return event kind if the post is relevant for this bot, else None.

    Relevance (first match wins):
      - mention: message contains <@bot_user_id>, @bot_username or @ one of
        own_names (identity.own_names: the session's NATS name and the
        bridge's bot of it, #402, RT-6.36 step 8)
      - dm: channel type is D
      - watched_channel: post.channel_id is in watched_channel_ids
    Own posts are ignored.
    """
    if not post:
        return None
    if post.user_id == bot_user_id:
        return None
    if unread.names_me(post.message, bot_user_id or "", bot_username or "", own_names):
        return "mention"
    ctype = (channel_type or "").upper()
    if ctype == "D":
        return "dm"
    watched = watched_channel_ids or set()
    cid = post.channel_id
    if cid and cid in watched:
        return "watched_channel"
    return None


def channel_type(event: ClassifiedEvent) -> str:
    """D, G, O or P, as the channel read or the live event named it; O for neither."""
    return (event.channel.type if event.channel else "") or event.channel_type or "O"


def _lane(post: Post) -> str:
    """The read watermark this post moves (watermark.lane): its channel's, or in a
    home over NATS, for a NATS post, the channel's NATS lane (RT-6.36)."""
    return watermark.lane(post.channel_id, post.id)


def _named_only(event: ClassifiedEvent) -> bool:
    """RT-6.14 step 8: counted nowhere here; the server that answers for a gone or absent named
    agent (RT-6.21) counts it."""
    return event.for_named and not (event.departed or event.not_here)


@dataclass
class WebSocketInbox:
    client: BusClient
    watched_channel_ids: set[str] = field(default_factory=set)
    # The guest channels among them (RT-6.22): only a mention or a reply in a
    # thread this agent took part in there is queued.
    guest_channel_ids: set[str] = field(default_factory=set)
    # The lobby among them while it is not the home (RT-6.22 step 3): only a
    # mention, a broadcast or a reply in a thread this agent posted in is queued.
    lobby_channel_ids: set[str] = field(default_factory=set)
    # The lists were read here (not handed in): they follow membership changes.
    _derived: bool = field(default=False, repr=False, init=False)
    # Events the channel pusher took and has not acknowledged (take / ack / nack):
    # still unhandled, so they count as waiting for the watermark and the counters.
    _out: list[ClassifiedEvent] = field(default_factory=list, repr=False, init=False)
    # Per channel, the posts handled while an older one there still waited (post
    # id -> create_at): the read watermark passes them once that one is handled.
    _behind: dict[str, dict[str, int]] = field(default_factory=dict, repr=False, init=False)
    # Per channel, the posts of the backfill's snapshot it has not queued or
    # passed yet (post id -> create_at): they hold the read watermark as a
    # queued post does. None while a backfill has not read its snapshot yet:
    # then no mark moves, for the snapshot is read from it.
    _unqueued: dict[str, dict[str, int]] | None = field(default_factory=dict, repr=False,
                                                        init=False)
    # Whether the last backfill read its snapshot, and the channels it could not
    # read: a NATS lane is seeded only from a snapshot really read (#238).
    _snapshot_ok: bool = field(default=False, repr=False, init=False)
    _unread: set[str] = field(default_factory=set, repr=False, init=False)
    # Per channel, the posts handled while the source was down (post id ->
    # create_at): posts may have come meanwhile that nothing saw, so they join
    # _behind only once a backfill has read what came after the mark. Like
    # _behind, it grows only by what is handled, and only after a first connect.
    _down: dict[str, dict[str, int]] = field(default_factory=dict, repr=False, init=False)
    _queue: asyncio.Queue[ClassifiedEvent] = field(
        default_factory=asyncio.Queue, repr=False, init=False
    )
    _reader: asyncio.Task[None] | None = field(default=None, repr=False, init=False)
    # One connect at a time: wait_for_events, the channel push and the wake
    # long poll (ADR-009 phase 2) may all ask for the socket at once.
    _connecting: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, init=False)
    # The connect and its backfill run in a task of their own, never in the call that asked
    # (RT-6.2 step 1): a call the harness cuts leaves it running, the next call joins it.
    _connect_task: asyncio.Task[None] | None = field(default=None, repr=False, init=False)
    # How often close() ran: whoever waited for the connect meanwhile is told, not left on a closed inbox.
    _closes: int = field(default=0, repr=False, init=False)
    # Why the last background connect failed, until a call has been told: nobody may be waiting
    # when it fails, and the next call must not take the failure for a clean start.
    _connect_error: BaseException | None = field(default=None, repr=False, init=False)
    # Posts of the backfill's snapshot not queued yet; 0 once it is through or before it is read.
    _catch_left: int = field(default=0, repr=False, init=False)
    # The last `wait_for_events` ended because the connect was still catching up (RT-6.2 step 1).
    catching_up: bool = field(default=False, repr=False, init=False)
    _channel_cache: dict[str, Channel] = field(
        default_factory=dict, repr=False, init=False
    )
    _bot_user_id: str = field(default="", repr=False, init=False)
    _bot_username: str = field(default="", repr=False, init=False)
    # Events still queued after the last wait_for_events returned max_events.
    pending: int = field(default=0, repr=False, init=False)
    # Post ids already queued. Backfill and the live stream overlap around the
    # moment the socket opens, so without this a message can be delivered twice.
    _seen_ids: set[str] = field(default_factory=set, repr=False, init=False)
    # RT-6.65 step 8: the port's verdicts on the people's posts of the backfill's snapshot from before this process
    _back: dict[str, comeback.Verdict] = field(default_factory=dict, repr=False, init=False)
    # RT-6.65 step 8: the people's posts an earlier process handed over, as the port's marks file names them
    # (`told`), count as seen: kept here, read once per connection, as soon as the port has its marks
    _told: comeback.Told = field(default_factory=comeback.Told, repr=False, init=False)
    # RT-6.11 step 3: (ask, person) -> that person's last word queued by this process; what
    # reached the agent is in the asks file (asks.last_words). A reaction is told by it.
    _words: dict[tuple[str, str], asks.Word] = field(default_factory=dict, repr=False, init=False)
    # RT-6.11 step 3: a reaction's key -> when its person took it back (ms): an older copy of it is not told.
    _taken_back: dict[str, int] = field(default_factory=dict, repr=False, init=False)
    # RT-6.11 step 14: (person, channel) -> when their remarks woke (REMARK_WAKES).
    _remark_wakes: RemarkWakes = field(default_factory=RemarkWakes, repr=False, init=False)
    # Epoch s of the newest post seen in the home, for the status line (RT-6.10 step 3); None: none.
    last_home_at: int | None = field(default=None, repr=False, init=False)
    # Post ids queued as a mention or DM (RT-6.12 step 3): an edit of one wakes
    # nobody again, a typo fix included. In memory: a new server knows none,
    # so an edit wakes only for a post less than a day old (unread.DAY_MS).
    _addressed: set[str] = field(default_factory=set, repr=False, init=False)
    # The queue read of the wait_for_events call in progress. A runtime that
    # moved an earlier call to the background (Claude Code does after ~120 s)
    # leaves it pending; the newest call takes over, so a forgotten listener
    # cannot swallow events the agent is waiting for in the foreground.
    _getter: asyncio.Future[ClassifiedEvent] | None = field(
        default=None, repr=False, init=False
    )
    # Typing indicator (RT-6.5): after a mention or DM is delivered, show the bot
    # as typing in that thread until it answers, waits again, or typing_sec ends.
    # Mattermost drops the indicator after a few seconds, so it is re-sent.
    typing_sec: float = 60.0
    typing_interval: float = 4.0
    _typing: asyncio.Task[None] | None = field(default=None, repr=False, init=False)
    # The wake gate (RT-6.16) asks the server whether a reply is in a thread
    # this bot posted in, so pusher and gate share one cache; None: never.
    in_my_thread: Callable[..., Awaitable[bool | None]] | None = None  # (item, uid, *, copies_unsure=False)
    # Run at every (re)connect before the missed posts are judged: the server
    # renews the crown there (RT-6.6 step 6), so a sleep longer than the lease
    # does not leave them gated or held as if it had none; None: nothing.
    before_backfill: Callable[[], Awaitable[None]] | None = None
    # Called whenever an event is queued, gated or not: the hook API's long
    # poll checks again at once (hookapi.ring, ADR-009 phase 1); None: nothing.
    on_queue: Callable[[], None] | None = None
    _gate_tasks: set[asyncio.Task[None]] = field(default_factory=set, repr=False, init=False)
    # RT-6.63: the person's setting for foreign requests, judged before the wake gate (foreigngate.Gate).
    _foreign: foreigngate.Gate = field(init=False, repr=False)
    # Where the live events come from (events.py); None: the chat's own,
    # compose.event_source(client), built at the first connect.
    source: InitVar[EventSource | None] = None
    _source: EventSource | None = field(default=None, init=False, repr=False)

    def __post_init__(self, source: EventSource | None) -> None:
        self._source = source
        self._foreign = foreigngate.Gate(self)

    def _events(self) -> EventSource:
        """The event source: the one handed in, else the chat's own, built
        once (compose.event_source)."""
        if self._source is None:
            self._source = compose.event_source(self.client)
        return self._source

    def _live(self) -> bool:
        """Whether the event source is connected; one not built yet is not."""
        return self._source is not None and self._source.connected

    async def ensure_identity(self) -> None:
        # The bot, without one the NATS name and the name it is mentioned by (piece 14c-2a).
        me = await identity.self_me(self.client)
        self._bot_user_id = me.id
        self._bot_username = me.username
        if not self.watched_channel_ids or self._derived:
            # The work, project and default channel (where the agent works and
            # stays addressable) and the guest channels: the same list the
            # hook API counts from. Read again at every connect.
            await self.refresh_channels()

    async def refresh_channels(self) -> None:
        """Read the watched and guest channels again (RT-6.2 step 1, RT-6.22):
        at connect, and when a WebSocket event says the bot joined or left a
        channel. Unreadable memberships leave the guests out, the rest stays."""
        self.client.forget_guests()
        self.guest_channel_ids = await guest_ids(self.client)
        self.lobby_channel_ids = await lobby_ids(self.client)
        self.watched_channel_ids = await watched_channel_ids(self.client)
        self._derived = True

    async def _on_membership(self, event: MembershipEvent) -> None:
        """A membership change naming this bot: someone added it to a
        channel (a guest channel now) or removed it (RT-6.22)."""
        me = self._bot_user_id
        if not self._derived or not me or me not in event.user_ids:
            return
        try:
            await self.refresh_channels()
        except Exception as exc:  # noqa: BLE001 — the old lists stay
            log.warning("channels not read again after %s: %s", event.name, exc)

    def _guest_drop(self, post: Post, kind: str) -> bool:
        """RT-6.22: a post in a guest channel that neither names this agent nor
        answers in a thread it took part in there (threads-<uid>.env, the list
        the count reads): no event, no digest (`_drop` moves its mark on)."""
        if kind != "watched_channel" or post.channel_id not in self.guest_channel_ids:
            return False
        return not (post.root_id and post.root_id in ownpost.guest_threads(self._bot_user_id))

    async def _lobby_drop(self, post: Post, kind: str) -> bool:
        """RT-6.22 step 3: a post in the lobby (CB_AGENT_LOBBY, not the home) that
        neither names this agent, nor names everyone (@channel, @all, @here, or
        to all agents), nor answers in a thread it posted in: no event, no
        digest (`_drop` moves its mark on). Unsure about the thread: kept."""
        if kind != "watched_channel" or post.channel_id not in self.lobby_channel_ids:
            return False
        if post.to == a2a.ALL or unread.everyone(post.message):
            return False
        if post.root_id and (self.in_my_thread is None or await self.in_my_thread(
                {"post": {"root_id": post.root_id}}, self._bot_user_id) is not False):
            return False
        return True

    async def _drop(self, post: Post, kind: str, *, mark: bool = True) -> bool:
        """Not for this agent where it is a guest or in the lobby (RT-6.22): its mark moves on, unless the
        caller only asks (`mark` False)."""
        if not (self._guest_drop(post, kind) or await self._lobby_drop(post, kind)):
            return False
        if mark:
            self.handled(post)
        return True

    async def _ask_mode(self, post: Post, stale: str = "") -> bool:
        """RT-6.25 step 8: a trusted human's `ask-mode …` post in the home is
        the server's (the 👑's says there is no ask mode any more, #1867), for no
        agent's model: handled here; so is a mandate post (RT-6.26 step 8). Anyone else's is a post like any other, and so is
        one read back `stale` (RT-6.65 step 8): it switches and mandates nothing. Nor does a person's direct
        message (RT-6.67 step 10), which is never handed to those readers."""
        if stale or persondm.task_only(post):
            return False
        if not (await askroute.observe(self.client, post, self._bot_user_id)
                or await mandate.observe(self.client, post, self._bot_user_id)):
            return False
        if post.id:
            self._seen_ids.add(post.id)
        self.handled(post)
        return True

    @property
    def connected(self) -> bool:
        """Whether the event source is connected, so a post now reaches this inbox."""
        return self._live()

    async def _channel(self, channel_id: str) -> Channel:
        if channel_id not in self._channel_cache:
            self._channel_cache[channel_id] = await self.client.get_channel(channel_id)
        return self._channel_cache[channel_id]

    async def ensure_connected(self, wait: float | None = None, *, quiet: bool = False) -> bool:
        """The event source, opened if it is not (one connect at a time), in a task of its own so
        that a call the harness cuts does not cut the backfill: it goes on and the next call joins
        it (RT-6.2 step 1). Waits at most `wait` seconds (None: until it is through); True when it
        is, False while it still catches up. A failed connect raises to whoever waits for it, and
        to the next caller when nobody did (once). When close() ends the connect, whoever waits for it
        gets an ordinary error, never the connect's CancelledError: that one would end the channel's
        pusher for good (RT-6.59 step 2). quiet: for a caller that hands the agent nothing (a wake
        check, RT-6.2 step 4): it starts or joins the connect alike, but a failure is not raised to
        it and stays kept for the next caller that is not quiet, and a close is not either (False)."""
        if not quiet and (failed := self._connect_error) is not None:
            self._connect_error = None
            raise failed
        if (task := self._connect_under_way()) is None:
            return True
        closes = self._closes
        done, _ = await asyncio.wait({task}, timeout=wait)
        if self._closes != closes or task.cancelled():
            if quiet:
                return False
            raise BusRuntimeError("the inbox was closed: this session left the bus, /choirbus:join brings it back")
        if not done:
            return False
        if quiet:
            return not task.cancelled() and task.exception() is None
        self._connect_error = None  # this caller gets it: result() raises it
        task.result()
        return True

    def _connect_under_way(self) -> asyncio.Task[None] | None:
        """The connect that runs, started when none does; None while the event source is open."""
        task = self._connect_task
        if task is None or task.done():
            if self._live():
                return None
            task = self._connect_task = asyncio.ensure_future(self._connect_once())
            task.add_done_callback(self._connect_done)
        return task

    def _connect_done(self, task: asyncio.Task[None]) -> None:
        """The background connect ended: a failure is logged and kept for the next caller, and a
        connect that got through drops the failure of an earlier one nobody was told of."""
        self._catch_left = 0
        if task.cancelled():
            return
        if (exc := task.exception()) is None:
            self._connect_error = None
            return
        log.warning("the connect and its backfill failed: %s", type(exc).__name__)
        self._connect_error = exc

    async def _connect_once(self) -> None:
        async with self._connecting:
            if not self._live():
                await self.connect()

    @property
    def catch_up_count(self) -> int:
        """The posts of the backfill's snapshot that are not queued yet (0 while it is read)."""
        return self._catch_left

    async def connect(self) -> None:
        await self.ensure_identity()
        try:
            await self._events().open()  # connected (and authenticated) as the bot
            await self._open()
        except BaseException:
            # Cancelled (a long poll's deadline) or failed half way: nothing is
            # left half open that reads as connected, the next call connects
            # afresh and its backfill runs whole (_seen_ids drops the doubles).
            if self._reader is not None:
                self._reader.cancel()
                self._reader = None
            try:
                await self._events().close()
            except Exception:  # noqa: BLE001 — already gone
                pass
            raise

    async def _open(self) -> None:
        """The source is open: the reader starts before the backfill, so a
        post arriving while the backfill reads is not missed (_seen_ids drops
        the doubles)."""
        self._unqueued = None   # no mark moves until the snapshot is read (_settle)
        self._snapshot_ok = False
        self._unread = set()
        self._catch_left = 0
        self._told.read = False
        self._told.earlier(self.client)  # RT-6.65 step 8: handed over before, by either path
        self._foreign.begins()  # RT-6.63 step 7: before the first event, so nothing this session hands on comes twice
        await self._before_backfill()
        self._reader = asyncio.create_task(self._read_loop())
        await self._backfill()
        self._foreign.after_connect()  # RT-6.63 step 7: releases owed, and a new process judges its held posts again

    async def _before_backfill(self) -> None:
        """RT-6.6 step 6: the crown brought up to date before the backfill and
        the first live post are judged. Failing, they are judged as before."""
        if self.before_backfill is None:
            return
        try:
            await self.before_backfill()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — fail open: the crown as the coord file has it
            log.info("crown not renewed before the backfill: %s", exc)

    async def _backfill(self) -> None:
        """Queue anything that arrived before the socket existed.

        The WebSocket is connected lazily (the first wait_for_events or wake check) and only
        streams from that moment, so a message sent earlier in the session was
        never seen by the reader — permanently invisible to the queue, while
        the pending count still reported it. That mismatch is what made the Stop
        hook block on a message nothing could deliver. Reads what unread.after
        finds past the read watermark, the same posts the count comes from.

        RT-6.2 step 1: the live reader runs meanwhile, and what it or a side
        path hands over moves no mark until the snapshot is read; then each
        snapshot post holds its channel's mark until it is queued or passed
        here, so a restart in between reads it again (#245). Hand-overs while
        the source was down move the mark here, once the snapshot is through;
        a backfill that cannot read keeps them for the next one (#244).
        """
        try:
            failed: set[str] = set()
            unhandled = await unread.after(self.client, failed)
            self._told.earlier(self.client)
            self._back = await comeback.read_back(self.client, unhandled, self._queues)  # RT-6.65 step 8
            self._unread = failed
            self._snapshot_ok = True
        except Exception as exc:  # noqa: BLE001
            log.warning("could not look for missed messages: %s", type(exc).__name__)
            self._snapshot_through()
            return
        self._unqueued = {}
        self._catch_left = sum(len(posts) for _, posts in unhandled)
        for _, posts in unhandled:
            for p in posts:
                self._unqueued.setdefault(_lane(p), {})[p.id] = p.create_at
        # What came while the source was down is in the snapshot now: the
        # posts handled meanwhile may pass the mark as far as it is queued.
        for cid, handled in self._down.items():
            self._behind.setdefault(cid, {}).update(handled)
        self._down = {}
        # Every channel whose newest post is past the read watermark (RT-6.2),
        # read from the mark: never before the session began, at most a day back.
        for entry, posts in unhandled:
            for unlinked in posts:
                post = self.client.with_links(unlinked)
                await self._backfill_one(post, entry.channel_type)
                self._unqueue(post)
                self._catch_left = max(0, self._catch_left - 1)
        self._catch_left = 0
        self._snapshot_through()
        # Reactions to open asks given while nothing was listening.
        for pid in asks.open_asks(self._bot_user_id):
            try:
                found = await self.client.reactions(pid)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not read reactions to ask %s: %s", pid, type(exc).__name__)
                continue
            for reaction in found:
                await self._on_reaction(ReactionEvent(reaction, ""))

    async def _queues(self, post: Post, channel_type: str) -> bool:
        """Whether the backfill would queue `post` (`_backfill_one`): it classifies, was not seen before, and is
        not one a guest channel or the lobby drops (RT-6.22); asked without moving a mark. The port's verdicts
        on the snapshot's people's posts from before this process are asked only for these (`comeback.read_back`,
        RT-6.65 step 8); a failure there ends the backfill as an unread snapshot does, and the next one reads
        it again."""
        kind = classify_post(post, bot_user_id=self._bot_user_id, bot_username=self._bot_username,
                             channel_type=channel_type, watched_channel_ids=self.watched_channel_ids,
                             own_names=identity.own_names(self.client))
        if not kind or self._seen(post, post.id):
            return False
        return not await self._drop(post, kind, mark=False)

    async def _backfill_one(self, post: Post, channel_type: str) -> None:
        """One post of the backfill's snapshot: classified, dropped (RT-6.22),
        or gated (RT-6.16) and queued, unless it was queued before. A person's post from before this process
        by its verdict (`comeback.read_back`, RT-6.65 step 8): dropped, or queued `replayed` and `stale` (on an
        open ask `replayed` alone)."""
        back = self._back.get(post.id)
        kind = classify_post(
            post,
            bot_user_id=self._bot_user_id,
            bot_username=self._bot_username,
            channel_type=channel_type,
            watched_channel_ids=self.watched_channel_ids,
            own_names=identity.own_names(self.client),
        )
        if not kind or await self._drop(post, kind):
            return
        if self._seen(post, post.id):
            return
        if back is not None and not back.keep:
            self.handled(post)  # not for this agent, or too old: its mark moves on
            return
        if await self._ask_mode(post, back.stale if back is not None else ""):
            return
        self._seen_ids.add(post.id)
        if kind in ADDRESSED:
            self._addressed.add(post.id)
        event = ClassifiedEvent(kind=kind, post=post if back is None else comeback.under(post, back.root),
                                guest=post.channel_id in self.guest_channel_ids,
                                lobby=post.channel_id in self.lobby_channel_ids,
                                replayed=back is not None, stale=back.stale if back is not None else "")
        await self._classified(event, channel_type)

    def _seedable(self, lane: str) -> bool:
        """The lane's snapshot was really read: a backfill that raised, or that
        could not read its channel, knows nothing of older posts in the port's
        memory, so no seed may pass them (#238)."""
        return self._snapshot_ok and lane.removesuffix(watermark.NATS_LANE) not in self._unread

    def _snapshot_through(self) -> None:
        """The backfill's snapshot is queued or passed (or could not be read):
        the posts handled meanwhile move the marks as far as no older post
        waits (_settle); those handled while the source was down join them
        only after a snapshot was read (_down)."""
        self._unqueued = {}
        # A NATS lane without a mark whose posts were queued while the snapshot
        # was unread got no seed from _put: seed it now from the oldest post not
        # handed over, or a kill before anything follows loses it (#238).
        seeded: set[str] = set()
        for e in list(self._waiting()):
            if e.edited or not e.post.channel_id or not _holds_mark(e):
                continue
            lane = _lane(e.post)
            if (lane in seeded or not lane.endswith(watermark.NATS_LANE)
                    or not self._seedable(lane)):
                continue
            seeded.add(lane)
            try:
                if lane not in watermark.read(self._bot_user_id):
                    pid, at = self._oldest_unhanded(lane, e.post)
                    watermark.hold(self._bot_user_id, lane, at, pid)
            except Exception as exc:  # noqa: BLE001
                log.warning("read watermark not held: %s", exc)
        for cid in list(self._behind):
            self._settle(cid)

    def _unqueue(self, post: Post) -> None:
        """The backfill is past this snapshot post (queued, dropped, or queued
        before): it holds the mark no longer, the posts handled behind it may
        pass (_settle)."""
        key = _lane(post)
        snapshot = (self._unqueued or {}).get(key)
        if snapshot is not None and snapshot.pop(post.id, None) is not None:
            self._settle(key)

    def start_typing(self, channel_id: str, parent_id: str = "") -> None:
        """Show the bot as typing in channel_id (thread parent_id) for a while."""
        self.stop_typing()
        if self.typing_sec <= 0 or not channel_id or not self._live():
            return
        self._typing = asyncio.create_task(self._typing_loop(channel_id, parent_id))

    def stop_typing(self) -> None:
        if self._typing is not None and not self._typing.done():
            self._typing.cancel()
        self._typing = None

    async def _typing_loop(self, channel_id: str, parent_id: str) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.typing_sec
        # The webapp keys the indicator by channel + thread: the channel view
        # shows only parent "" and the thread view only its own root. Send both,
        # so the sender sees it wherever they are looking.
        parents = [parent_id, ""] if parent_id else [""]
        while loop.time() < deadline:
            if not self._live():
                return
            try:
                for parent in parents:
                    await self._events().typing(channel_id, parent)
            except Exception as exc:  # noqa: BLE001
                # Cosmetic: never let the indicator disturb delivery.
                log.debug("typing indicator stopped: %s", exc)
                return
            await asyncio.sleep(self.typing_interval)

    async def close(self) -> None:
        self._closes += 1
        self._foreign.ended()  # RT-6.63 step 7: the next session hands over again what this one did not collect
        self.stop_typing()
        if self._connect_task is not None and not self._connect_task.done():
            self._connect_task.cancel()
        # The read under way, the pusher's or a wait_for_events, returns [], as one a newer call supersedes:
        # nothing feeds the queue from here. An event its getter already took is still handed over.
        if self._getter is not None and not self._getter.done():
            self._getter.cancel()
        if self._reader:
            self._reader.cancel()
            try:
                await self._reader
            except asyncio.CancelledError:
                pass
            self._reader = None
        await self._foreign.rests()
        if self._source is not None:
            await self._source.close()

    async def _read_loop(self) -> None:
        stream = self._events().events()
        try:
            async for event in stream:
                # RT-6.65 step 8: before the first event of a bus that started after this inbox
                self._told.earlier(self.client)
                await self._on_event(event)
                backlog.let_go(getattr(event, "mark", None))  # RT-6.65: dropped unless queued or held
        except asyncio.CancelledError:
            # close() or a connect cut short cancels us and owns the connection
            # from here on; the stream is closed all the same (finally).
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("websocket reader stopped: %s", type(exc).__name__)
        finally:
            # Reached on a dropped connection, a clean server-side close, an
            # event that failed here, or a cancel. The stream ends, so the
            # source reads as not connected and the next wait_for_events
            # reconnects: otherwise nothing feeds the queue and every later
            # call times out silently — the agent goes deaf with no error
            # anywhere. Closed on a cancel too: a stream left open keeps its
            # own tasks reading (a merged NATS side, RT-6.36) beside the next
            # connection's. The handle goes first, and only while it is this
            # task's: a close that takes a while lets the next read connect
            # meanwhile, and that connection's reader stays.
            if self._reader is asyncio.current_task():
                self._reader = None
            with contextlib.suppress(Exception):
                await stream.aclose()

    async def _on_event(self, event: ChatEvent) -> None:
        if isinstance(event, ReactionEvent):
            await self._on_reaction(event)
        elif isinstance(event, RemarkEvent):
            await self._on_remark(event)
        elif isinstance(event, MembershipEvent):
            await self._on_membership(event)
        else:
            await self._on_post(event)

    async def _on_post(self, event: PostEvent) -> None:
        """A post from the stream, new or edited (RT-6.12 step 3):
        classified, dropped (RT-6.22), gated (RT-6.16) and queued alike."""
        post, edited = event.post, event.edited
        self._saw(event)
        if edited and not self._edit_may_wake(post):
            return
        channel_type = event.channel_type
        channel = None
        cid = post.channel_id
        if cid and not channel_type:
            try:
                channel = await self._channel(cid)
                channel_type = channel.type or None
            except Exception:  # noqa: BLE001
                channel = None
        kind = classify_post(
            post,
            bot_user_id=self._bot_user_id,
            bot_username=self._bot_username,
            channel_type=channel_type,
            watched_channel_ids=self.watched_channel_ids,
            own_names=identity.own_names(self.client),
        )
        if not kind or await self._drop(post, kind):
            return
        kind = _dm_kind(post, kind)
        pid = post.id
        if not edited and await self._ask_mode(post, event.stale):
            return
        if edited:
            # RT-6.12 step 3: an edit that leaves the post a channel post wakes
            # nobody; one queued as a channel post before may still wake.
            if kind not in ADDRESSED:
                return
        elif pid and self._seen(post, pid):
            return
        if pid:
            self._seen_ids.add(pid)
            if kind in ADDRESSED:
                self._addressed.add(pid)
        queued = ClassifiedEvent(kind=kind, post=post, channel=channel,
                                 channel_type=event.channel_type, edited=edited,
                                 guest=cid in self.guest_channel_ids,
                                 lobby=cid in self.lobby_channel_ids, replayed=event.replayed, stale=event.stale,
                                 mark=event.mark)
        await self._classified(queued, channel_type, kind)

    async def _classified(self, event: ClassifiedEvent, channel_type: str | None, kind: str = "") -> None:
        """A classified post judged (RT-6.63, RT-6.16), its departed agents told (RT-6.21) and queued; a live one
        (`kind`) also receipted. Not now when its follow is not settled (foreigngate.Gate.judge). One from while
        the session was off (`stale`, RT-6.65 step 8) is not checked for departed agents: the server acts on no
        such post by itself."""
        if event.named_awake is None:  # before the gate, which may blank a held post's text
            event.named_awake = names_others(event.post)
        backlog.judging(event.mark)
        judged = False
        try:
            if not await self._foreign.judge(event, channel_type):
                return
            await self._stands_for(event)  # before it counts as judged: a copy without the post's place would come beside it
            judged = True
            event.for_named = await self._for_named(event)
            event.unaddressed = event.unaddressed or await self._for_crown(event)
            event.status = await self._status(event)
            event.ack_open = event.status == statuspost.ACK and statuspost.by_thread(event.post)
            if not (event.stale or event.edited):
                await self._open_call(event)  # RT-6.62 step 7: live, backfilled or read back alike
            if not event.stale:
                await self._departed(event)
            if kind:
                # ADR-007 step 3, amendment step 2: the receipt this agent owes (RT-6.12 step 7). An edit
                # that newly wakes this agent (it passed `_edit_may_wake`, once per post) is receipted
                # like a new post (#892).
                await self._receipt(event, event.kind, channel_type)
            if self._foreign.queued(event):  # RT-6.63 step 7: a post handed on counts once it is in the queue
                self._queue_now(event)
            else:
                self._foreign.broken_off(event, channel_type)  # the session ended meanwhile
        except BaseException as exc:
            self._foreign.broken_off(event, channel_type)  # RT-6.63 step 7: a cancel too, the post is looked at again
            self._broken_off(event, channel_type, judged, error=isinstance(exc, Exception))
            raise
        finally:
            self._foreign.done(event)
            backlog.let_go(event.mark)

    async def _open_call(self, event: ClassifiedEvent) -> None:
        """RT-6.62 step 7 while `ad-hoc` counts: a question an agent routes to this one as its 👑 is answered and
        gated (decision b of #807); a post of the home is noted as an open call before it is queued, so its wake is
        judged by it, and followed (opencall.judge)."""
        post = event.post
        if event.kind == "mention" and not event.gated and opencall.coordinator_question(post) \
                and lease._no_crown_now():
            event.gated = "a question for a coordinator: this home has none (ad-hoc), the server answered (RT-6.62)"
            gate.mark_gated(self._bot_user_id, post.id)
            self._spawn(opencall.no_coordinator(self.client, post))
            return
        if event.kind == "watched_channel" and self._home_channel(post.channel_id):
            await opencall.judge(self.client, post, self.watched_channel_ids)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._gate_tasks.add(task)
        task.add_done_callback(self._gate_tasks.discard)

    def _broken_off(self, event: ClassifiedEvent, channel_type: str | None, judged: bool, *, error: bool) -> None:
        """An `error` or a cancel ended the event's way to the queue: one the gate has judged waits there all the same, so
        it keeps its place until the agent has it; one it has not is read again by the next connection or process, but one
        whose place no connection brings again (`mark`) is judged again here after an error. Not one the gate's entry
        brings back."""
        if self._foreign.keeps(event):
            return
        if judged:
            self._foreign.queued(event)  # what the gate held for the post goes with it
            self._queue_now(event)
            return
        if error and event.mark is not None:
            self._foreign.judge_anew(event, channel_type)
            return
        backlog.keep(event.mark)
        if not event.edited:
            self._seen_ids.discard(event.post.id)

    def _saw(self, event: PostEvent) -> None:
        """A new post in the home (a watched channel, not a guest channel or the lobby) moves
        last_home_at, whoever it is for (RT-6.10 step 3)."""
        if event.edited or not self._home_channel(event.post.channel_id):
            return
        at = int(event.post.create_at) // 1000
        self.last_home_at = max(self.last_home_at or 0, at) or None

    def _home_channel(self, cid: str) -> bool:
        """A watched channel that is neither a guest channel nor the lobby."""
        others = self.guest_channel_ids | self.lobby_channel_ids
        return cid in self.watched_channel_ids and cid not in others

    async def _receipt(self, queued: ClassifiedEvent, kind: str, channel_type: str | None) -> None:
        """The receipt this agent owes for a live post, or the watch of the holder's (#813). None for an `ACK`
        that waits for the digest, so its thread is not read."""
        if statuspost.later(queued.status, holder=False):
            return
        mine = bool(await self._in_own_thread(queued.post, kind))
        if kind not in ("mention", "dm") and not queued.guest and (
                broadcast(queued.post.message) or queued.post.to == a2a.ALL):
            kind = receipt.BROADCAST  # wakes every agent of the home and the lobby (RT-6.2 step 4), #893
        await receipt.arrived(self.client, queued.post, self._bot_user_id, bool(queued.gated), mine, kind,
                              (channel_type or "").upper() in ("D", "G"), queued.status)

    async def _in_own_thread(self, post: Post, kind: str, *, copies_unsure: bool = False) -> bool | None:
        """A reply in a thread this agent posted in (not a mention or DM, which name it): its
        receipt is owed by this agent too (#813, RT-6.12 step 7). None: unsure (the thread was not
        read); the foreign-request gate holds such a reply while a record is in force (RT-6.63)."""
        if not (post.root_id and kind not in ("mention", "dm") and self.in_my_thread and self._bot_user_id):
            return False
        item = {"post": {"root_id": post.root_id}}
        if copies_unsure:  # the foreign-request gate: a copy whose NATS post is not known is unsure
            return await self.in_my_thread(item, self._bot_user_id, copies_unsure=True)
        return await self.in_my_thread(item, self._bot_user_id)

    def _edit_may_wake(self, post: Post) -> bool:
        """RT-6.12 step 3: an edit wakes at most once per post, never for one
        already queued as a mention or DM, and only within a day of the post:
        a new server remembers none of them."""
        return bool(post.id and post.edit_at and post.id not in self._addressed
                    and post.create_at > time.time() * 1000 - unread.DAY_MS)

    async def _on_remark(self, event: RemarkEvent) -> None:
        """Queue a console remark (RT-6.11 step 14): none of a post's rules apply to it (no command,
        gate, receipt or departed check). Its sender the port checked. One that fails on its way to the queue
        is tried again, and what comes later waits; after TRIES in a row it is given up and its ask lapses, since the
        agent does not get to read it."""
        post = event.post
        if self._seen(post, post.id):
            return
        backlog.judging(event.mark)
        held = {"held": not self._remark_wakes.take((post.user_id, post.channel_id))}
        remark = ClassifiedEvent(kind=REMARK, post=post, raw=held, replayed=event.replayed, stale=event.stale,
                                 mark=event.mark)
        if error := await self._tried(lambda: self._put_once(remark), TRIES):
            log.warning("a console remark was not handed on, tried %d times (%s): its ask lapses", TRIES, error)
            self._lapse(post.root_id, event.mark)

    def _seen(self, post: Post, post_id: str) -> bool:
        """Whether `post`, under `post_id`, came already: queued by this process, or handed over by an earlier one
        (`comeback.Told.covers`)."""
        return post_id in self._seen_ids or self._told.covers(post, post_id)

    async def _put_once(self, event: ClassifiedEvent) -> None:
        """Queue `event` unless its post is seen. Seen from the start, so the same post coming meanwhile is no second
        one; where it does not get into the queue it is not, and a cancel keeps its place for the next connection or
        process."""
        pid = event.post.id
        if self._seen(event.post, pid):
            return
        self._seen_ids.add(pid)
        try:
            await self._put(event)
        except BaseException as exc:
            self._seen_ids.discard(pid)
            if not isinstance(exc, Exception):
                backlog.keep(event.mark)
            raise

    @staticmethod
    async def _tried(call: Callable[[], Awaitable[None]], times: int) -> str:
        """`call`, tried again when it fails, `times` in all: "" once it went through, else the last error's type (the
        type only: a message may carry a post's text)."""
        error = ""
        for n in range(times):
            if n:
                await asyncio.sleep(TRY_AGAIN_SEC)
            try:
                await call()
                return ""
            except Exception as exc:  # noqa: BLE001
                error = type(exc).__name__
        return error

    async def _on_reaction(self, event: ReactionEvent) -> None:
        """A person's reaction, or its withdrawal, whose hand-over fails is tried again, and what comes later waits;
        after TRIES in a row it is given up and its ask lapses (RT-6.11), since an answer the agent holds may have
        ended with it. A remark ends none: one that fails is dropped."""
        r = event.reaction
        answer = asks.is_answer(r.emoji_name)
        error = await self._tried(lambda: self._on_withdrawal(event) if event.withdrawn else self._queue_reaction(event),
                                  TRIES if answer else 1)
        if not error:
            return
        if answer:
            log.warning("%s was not handed on, tried %d times (%s): its ask lapses",
                        "a withdrawal" if event.withdrawn else "an answer", TRIES, error)
            self._lapse(r.post_id, event.mark)
        else:
            log.info("a remark was not handed on (%s): dropped", error)

    def _lapse(self, ask: str, mark: Any) -> None:
        """The ask `ask` lapses and the agent is told; where that cannot be written, `mark` holds the durable position."""
        if not asks.lapse(self._bot_user_id, ask, time.time()) and mark is not None:
            mark.held = True  # the next process reads the event again
        try:
            asklapse.tell(self._bot_user_id)
        except Exception as exc:  # noqa: BLE001 — told at the next heartbeat (asklapse.tick)
            log.info("the agent was not told of a lapsed ask yet: %s", type(exc).__name__)

    async def _queue_reaction(self, event: ReactionEvent) -> None:
        """Queue a reaction to one of this bot's open asks (RT-6.11). `expired` (RT-6.56 step 5a): a console
        answer whose signed approval ran out before it was read, a notice that goes the same way and approves nothing.
        Raises while the asks file cannot be read: that is not "no open ask".

        Mattermost raises no unread counter for a reaction, and nothing but an
        ask makes one meaningful: a 👍 on any other post stays a remark.
        """
        r = event.reaction
        if not r.post_id or not r.emoji_name or r.user_id == self._bot_user_id:
            return
        backlog.judging(event.mark)
        asks.must_read(self._bot_user_id)
        again = backlog.Retry(lambda: self._on_reaction(event), event.mark)  # RT-6.65: its pin waits with it
        if not await self._foreign.for_model(r.post_id, r.user_id, r.emoji_name, again):
            return  # not an open ask of the agent's; RT-6.63 step 7: the server's own ask takes its answers
        key = asks.seen_key(r.post_id, r.user_id, r.emoji_name)
        if event.refused and event.answer_seq:  # #1881: a refused answer's notice, under a key of its own
            key = asks.notice_key(r.post_id, r.user_id, r.emoji_name, event.answer_seq)
        elif event.via and event.answer_seq:
            # a console answer is one message of its own (RT-6.11 step 8): keyed by its stream
            # sequence, so the same person's change back to an earlier answer is told
            key = f"{key}@{event.answer_seq}"
        with self._unsaid_if_failed((r.post_id, r.user_id), key):
            if not self._reaction_news(r, key, event.via, event.signed, event.expired, event.refused):
                return
            self._seen_ids.add(key)  # before the await: a second copy in the meantime is no second ask
            post = _reaction_post(r, key, event.channel_id or await self._channel_of(r.post_id), f":{r.emoji_name}:")
            # via: an answer from the operator console (RT-6.11 step 8), the same reaction otherwise
            raw = ({"emoji": r.emoji_name, "ask": r.post_id} | ({"via": event.via} if event.via else {})
                   | _answer_marks(event.signed, event.expired, event.refused))
            await self._put_reaction(ClassifiedEvent(kind="reaction", post=post, raw=raw, replayed=event.replayed,
                                                     mark=event.mark))

    async def _channel_of(self, pid: str) -> str:
        """#429 point 4: a reaction_added that names no channel (Mattermost leaves it out for some, and so can a
        bridge event) takes the post's own, so its event says where it is; a post no read knows stays without one."""
        try:
            return await self.client.post_channel_id(pid)
        except Exception as exc:  # noqa: BLE001 — unknown: the post stays without one
            log.info("the channel of a reaction's post %s was not read: %s", pid, type(exc).__name__)
            return ""

    @contextlib.contextmanager
    def _unsaid_if_failed(self, who: tuple[str, str], key: str = "") -> Iterator[None]:
        """A try that fails here leaves neither the last word of `who` (ask, person) nor `key`: the next is no repeat."""
        said, seen = self._words.get(who), key in self._seen_ids
        try:
            yield
        except Exception:
            self._say(who, said)
            if not seen:
                self._seen_ids.discard(key)
            raise

    async def _put_reaction(self, event: ClassifiedEvent) -> None:
        """Gate a reaction or its withdrawal (RT-6.16) and queue it, but for one taken back meanwhile."""
        await self._gate_reaction(event)
        if self._is_back(event.post.id, event.post.create_at):
            return  # its pin goes with the step (backlog.let_go)
        backlog.queued(event.mark)  # RT-6.65: until it is handed over
        self._announce(event)

    def _is_back(self, key: str, at: int) -> bool:
        """Whether the reaction `key` given at `at` was taken back since (RT-6.11 step 3)."""
        return at <= self._taken_back.get(key, -1)  # one without a time (0) has no order: told by its key

    async def _on_withdrawal(self, event: ReactionEvent) -> None:
        """RT-6.11 step 3 (#1660): a person took back their answer to an open ask of the agent. Told when it
        reached the agent and nothing says the same any more (takenback.stands); an answer that still waits in
        the queue goes with it (_drop_unheard). Never for a remark, nor on the server's own ask for a held
        request (RT-6.63 step 7), whose answers are the server's."""
        r = event.reaction
        word = asks.word_of(r.emoji_name, r.create_at)
        if word is None:
            return
        asks.must_read(self._bot_user_id)
        if not self._own_open_ask(r.post_id):
            return
        key = asks.seen_key(r.post_id, r.user_id, r.emoji_name)
        self._note_back(key, word.at)
        others = await self._other_reactions(r)
        last = self._last_word((r.post_id, r.user_id)) or self._seen_word(key, word)
        if takenback.stands(last, word, others, event.unheard) or self._drop_unheard(r, word):
            return
        who = (r.post_id, r.user_id)
        post = _reaction_post(r, f"{key}!{word.at}", event.channel_id, f"took back :{r.emoji_name}:")
        with self._unsaid_if_failed(who):
            self._say(who, asks.after(last, asks.Word(asks.WITHDRAWN, word.at)))
            await self._put_reaction(ClassifiedEvent(
                kind="reaction", post=post, replayed=event.replayed, mark=event.mark,
                raw={"emoji": r.emoji_name, "ask": r.post_id, "withdrawn": True}))

    def _note_back(self, key: str, at: int) -> None:
        """The reaction `key` was taken back at `at` (_is_back); what was noted of asks settled since goes."""
        open_ = tuple(f"{ask}:" for ask in asks.open_asks(self._bot_user_id))
        self._taken_back = {k: t for k, t in self._taken_back.items() if k.startswith(open_)}
        self._taken_back[key] = max(at, self._taken_back.get(key, 0))

    def _seen_word(self, key: str, word: asks.Word) -> asks.Word | None:
        """The answer of the reaction `key` as heard when no last word is known, as on an ask open since before
        0.133.0: its SEEN key says that it reached the agent."""
        return asks.Word(word.answer, 0) if asks.was_seen(self._bot_user_id, key) else None

    def _own_open_ask(self, ask: str) -> bool:
        """An open ask of the agent, not the server's own for a held request (RT-6.63 step 7)."""
        return asks.is_open(self._bot_user_id, ask) and not asks.is_server(self._bot_user_id, ask)

    async def _other_reactions(self, r: Reaction) -> list[Reaction]:
        """The reactions with another emoji the reads show of `r`'s person on its ask, without that of a signed
        go that ran out (_read_of_a_notice); none when they cannot be read: then the withdrawal is told."""
        try:
            found = await self.client.reactions(r.post_id)
        except Exception as exc:  # noqa: BLE001 — unsure: the approval is gone
            log.info("the reactions on ask %s were not read: %s", r.post_id, type(exc).__name__)
            return []
        mine = [x for x in found if x.user_id == r.user_id and x.emoji_name != r.emoji_name]
        return [x for x in mine if not self._read_of_a_notice(x)]

    def _drop_unheard(self, r: Reaction, word: asks.Word) -> bool:
        """RT-6.11 step 3: the person's answer `word` that only waits in the queue goes, as if never given: its
        keys and the memory of it too, so the same one given again is told, and the reminders the chat's
        reaction stopped go on. False, and nothing goes, when what the person said before would then
        approve again, or the answer reached the agent (takenback.may_go_unheard)."""
        who, queue = (r.post_id, r.user_id), self._queue._queue  # type: ignore[attr-defined]  # see waits()
        mine = [e for e in queue if _says(e, who, word.answer)]
        before = self._said_without(who, mine) or self._seen_word(asks.seen_key(*who, r.emoji_name), word)
        if not takenback.may_go_unheard(self._bot_user_id, r.post_id, before, word):
            return False
        for e in mine:
            queue.remove(e)
            backlog.handed(e.mark)  # RT-6.65: out of the queue, nobody will hand it over
            self._seen_ids.discard(e.post.id)
        self._seen_ids.discard(asks.seen_key(*who, r.emoji_name))
        self._say(who, before)
        remind.resume(self._bot_user_id, r.post_id)
        return True

    def _say(self, who: tuple[str, str], word: asks.Word | None) -> None:
        """`word` is the last one of `who` (ask, person) here; None: they have none."""
        if word is None:
            self._words.pop(who, None)
        else:
            self._words[who] = word

    def _said_without(self, who: tuple[str, str], gone: list[ClassifiedEvent]) -> asks.Word | None:
        """The (ask, person)'s last word had the queued events `gone` never been: what reached the agent,
        then what is on its way or waits."""
        ids, last = {id(e) for e in gone}, asks.last_words(self._bot_user_id).get(who)
        left = [e for e in [*self._in_hand(), *self._queue._queue] if id(e) not in ids]  # type: ignore[attr-defined]
        for word in (_event_word(e) for e in left if _who(e) == who):
            last = last if word is None else asks.after(last, word)
        return last

    def _in_hand(self) -> list[ClassifiedEvent]:
        """The events on their way to the agent: taken by the pusher (`_out`), or by a wait_for_events
        whose read has one but did not go on yet."""
        got = self._getter
        arrived = got is not None and got.done() and not got.cancelled()
        return [*self._out, *([got.result()] if got and arrived else [])]  # Queue.get raises nothing but its cancel

    def _last_word(self, who: tuple[str, str]) -> asks.Word | None:
        """The (ask, person)'s last word: the one this process queued or, when later, the one that reached
        the agent (the asks file)."""
        return _later(self._words.get(who), asks.last_words(self._bot_user_id).get(who))

    def _reaction_news(self, reaction: Reaction, key: str, via: str, signed: bool, expired: bool = False,
                       refused: str = "") -> bool:
        """Whether a reaction to an open ask is told (RT-6.11 step 3, asks.is_news): by its
        person's last word, the one this process queued or, when later, the one that reached the
        agent (the asks file: what only waited in a queue of an earlier process counts for
        nothing). A remark and a reaction without a time go by their key, as before. A console
        answer of the time and answer of a reaction that still waits in the queue is that
        reaction (the reads show a console answer as one, and the backfill may read it before
        the reader has the answer): it gets the answer's `via` and signature there. A no not
        told because it is too old to take back the person's last other answer is logged
        (asks.no_behind): clocks further apart than asks.NO_SLACK_MS lose a withdrawal. `expired`
        (RT-6.56 step 5a) and `refused` (step 5b, #1881): the notice of a signed approval that ran
        out or that the host refused is no answer of the person, so it never becomes their last
        word here (asks.notice_news)."""
        who = (reaction.post_id, reaction.user_id)
        word = asks.word_of(reaction.emoji_name, reaction.create_at, signed, bool(via))
        last = self._last_word(who)
        if expired or refused:
            told = asks.notice_news(last, word, key in self._seen_ids or asks.was_seen(self._bot_user_id, key))
            if told:
                self._notice_for_its_read(reaction)
            return told
        if not via and self._read_of_a_notice(reaction):
            return False
        if self._is_back(key, reaction.create_at):
            return False
        if via and word is not None and self._mark_console(key, reaction, via, signed):
            self._words[who] = asks.after(last, word)  # of one time: the answer's, with its signature
            return False
        seen = key in self._seen_ids or asks.was_seen(self._bot_user_id, key)
        if not asks.is_news(last, word, seen):
            if behind := asks.no_behind(last, word, seen):
                log.warning("a no on ask %s not told: %d ms older than its person's last other answer, "
                            "more than the %d ms a no may be", reaction.post_id, behind, asks.NO_SLACK_MS)
            return False
        if word is not None:
            self._words[who] = asks.after(last, word)
        return True

    def _mark_console(self, key: str, reaction: Reaction, via: str, signed: bool) -> bool:
        """Give the reaction of `reaction`'s ask, person, emoji and time that still waits in the
        queue its console answer's `via` and signature; False when none waits there."""
        queue = self._queue._queue  # type: ignore[attr-defined]  # see waits()
        for e in queue:
            if e.kind == "reaction" and _same_reaction(e, reaction):
                e.raw.update({"via": via} | ({"signed": True} if signed else {}))
                self._seen_ids.add(key)
                return True
        return False

    def _notice_for_its_read(self, reaction: Reaction) -> None:
        """RT-6.56 step 5a with RT-6.11 step 8: the reaction of the notice's ask, person, emoji and time
        is that console answer as the reads show it, a plain 👍 the backfill may read before the reader
        has the answer. One that still waits leaves the queue, so the notice alone reaches the agent
        and not an unsigned approval beside it; its plain key is free again, for a later 👍 of that
        person, and the person's last word here is counted anew without it (_words_anew). One read
        later is known by its key with the time (asks.read_key, _read_of_a_notice)."""
        who = (reaction.post_id, reaction.user_id)
        self._seen_ids.add(asks.read_key(*who, reaction.emoji_name, reaction.create_at))
        queue = self._queue._queue  # type: ignore[attr-defined]  # see waits()
        gone = [e for e in queue if e.kind == "reaction" and _same_reaction(e, reaction)]
        for e in gone:
            queue.remove(e)
            backlog.handed(e.mark)  # out of the queue: its pin goes as at a hand-over
            self._seen_ids.discard(e.post.id)
        if gone:
            self._words_anew(who)

    def _words_anew(self, who: tuple[str, str]) -> None:
        """The last word of the person `who` (ask, person) here, counted anew: from the one that
        reached the agent (the asks file) over their reactions that have not (asks.after), never a
        notice. So a 👎 that still waits stays their last word when a 👍 after it left the queue
        for its notice, and an older yes that comes late is not told after it."""
        self._say(who, self._said_without(who, []))

    def _read_of_a_notice(self, reaction: Reaction) -> bool:
        """RT-6.56 step 5a: whether a chat reaction is the one the reads show for a console answer
        whose notice this process queued or an earlier one handed over (asks.read_key): the same
        person, emoji and time. It is that answer, which approved nothing and was told as the
        notice; a 👍 of another time is the person's own and goes its way."""
        if reaction.create_at <= 0:
            return False
        key = asks.read_key(reaction.post_id, reaction.user_id, reaction.emoji_name, reaction.create_at)
        return key in self._seen_ids or asks.was_seen(self._bot_user_id, key)

    def _handed_reaction(self, event: ClassifiedEvent) -> None:
        """A reaction reached the agent (RT-6.11 step 3): its key is SEEN and its word is the
        person's last one on that ask (asks.handed). The notice of a signed approval that ran out
        (RT-6.56 step 5a, `expired`) is no word of theirs: its key alone, so it comes once. Where the asks file does not
        take the word of an answer or a withdrawal, it still says what was before it: the ask lapses."""
        post, raw = event.post, event.raw or {}
        key = "" if raw.get("withdrawn") else post.id
        also = (asks.read_key(post.root_id, post.user_id, str(raw.get("emoji") or ""), post.create_at)
                if raw.get("expired") is True or raw.get("refused") else "")
        word = _event_word(event)
        try:
            asks.handed(self._bot_user_id, key, post.root_id, post.user_id, word, also)
        except OSError as exc:
            log.warning("what a person said to an ask is not kept (%s)", type(exc).__name__)
            if word is not None:
                self._lapse(post.root_id, event.mark)

    async def _gate_reaction(self, event: ClassifiedEvent) -> None:
        """RT-6.16 step 7: with trusted humans configured, a reaction by anyone
        else wakes no worker, as their post would not: it approves nothing
        (RT-6.11). Queued as data and marked GATED for the listener; no answer,
        a reaction asks nothing. The coordinator is never gated; errors fail open."""
        me = self._bot_user_id
        try:
            if (not me or await lease.coordinates_in(self.client, me, event.post.channel_id)
                    or not await gate.active(self.client) or gate.refuser(self.client, event)):
                return
            if (await gate.author_classes(self.client, [event.post]))[0] != gate.OTHER:
                return
            who = await gate.author_name(self.client, event.post)
            gate.mark_gated(me, event.post.id)
        except Exception as exc:  # noqa: BLE001 — fail open
            log.info("wake gate open for reaction %s: %s", event.post.id, type(exc).__name__)
            return
        event.gated = f"from {who}, not trusted by me: approves nothing"

    async def as_written(self, event: ClassifiedEvent, channel_type: str | None) -> bool:
        """RT-6.2 step 4: a name behind a zero-width mark (a bridge's copy, mirror.go `defuse`) makes a mention for the
        foreign-request gate alone (RT-6.63). A post that gate let through is classified again by its text as it
        stands, so an old copy wakes nobody. False: then it is not for this agent (RT-6.22)."""
        post, me = event.post, self._bot_user_id
        names = identity.own_names(self.client)
        if event.kind != "mention" or not unread.marked_name_alone(post.message, me, self._bot_username, names):
            return True
        kind = classify_post(replace(post, message=""), bot_user_id=me, bot_username="", channel_type=channel_type,
                             watched_channel_ids=self.watched_channel_ids)
        self._addressed.discard(post.id)
        if not kind or await self._drop(post, kind):
            return False
        event.kind = kind
        return True

    async def _gate(self, event: ClassifiedEvent, channel_type: str | None) -> None:
        """RT-6.16: with trusted humans configured, a post by anyone else that
        would wake this worker is gated: queued as data only, and answered in
        its thread once (_after_gate). The coordinator is never gated. Any
        error leaves the post as it was: it wakes as before."""
        post, me = event.post, self._bot_user_id
        root = post.thread
        try:
            if a2a.system(post) and me and (
                    await gate.author_classes(self.client, [post]))[0] in gate.AGENTS:
                # RT-6.16 step 9: a bus agent's system reply is for no bot, the
                # coordinator's included: data only, no answer.
                gate.mark_gated(me, post.id)
                event.gated = "a bus system reply: for no bot"
                task = asyncio.create_task(self._after_gate(
                    event, "", "", dm=False))
                self._gate_tasks.add(task)
                task.add_done_callback(self._gate_tasks.discard)
                return
            # The coordinator is never gated where it routes (RT-6.16 step 2).
            if not me or await lease.coordinates_in(self.client, me, post.channel_id):
                return
            if not await gate.active(self.client):
                return
            cls = (await gate.author_classes(self.client, [post]))[0]
            if cls not in (gate.OTHER, gate.FOREIGN):
                return
            mine: bool | None = False
            if event.kind not in ("mention", "dm") and post.root_id and self.in_my_thread:
                mine = await self.in_my_thread({"post": {"root_id": post.root_id}}, me)
                if mine is None:
                    return  # unsure: as before, the push wakes rather than holds
            why = gate.wake_reason(event.kind, post, bool(mine))
            event.unaddressed = not why
            # A foreign agent (ADR-001) wakes the worker as a request when it
            # names it or answers in its thread; only its broadcasts are gated.
            if not why or (cls == gate.FOREIGN and why != "broadcast"):
                return
            who = await gate.author_name(self.client, post)
            gate.mark_gated(me, post.id)
            # One @channel would get an answer from every worker: none for that.
            # Nor for a post that already names the coordinator (not in a DM,
            # which it cannot see): it was told; nor for one that names another
            # agent that trusts its author: that one answers.
            dm = (channel_type or "").upper() in ("D", "G")
            # RT-6.22: in a guest channel or the lobby, that channel's own coordinator.
            guest = post.channel_id if event.guest or event.lobby else ""
            answer = why != "broadcast" and not (
                not dm and await gate.names_coordinator(self.client, post, guest)
            ) and not await gate.mentioned_agent_trusts(
                self.client, post, who, me) and _first_reply(me, event, root)
        except Exception as exc:  # noqa: BLE001 — fail open
            log.info("wake gate open for post %s: %s", post.id or None, type(exc).__name__)
            return
        event.gated = (f"from {who}, an agent of another owner: its broadcast is no task"
                       if cls == gate.FOREIGN else
                       f"from {who}, not trusted by me: the coordinator answers")
        task = asyncio.create_task(self._after_gate(
            event, who, root if answer else "", dm=dm, guest=guest))
        self._gate_tasks.add(task)
        task.add_done_callback(self._gate_tasks.discard)

    async def _after_gate(self, event: ClassifiedEvent, who: str, root: str, *, dm: bool,
                          guest: str = "") -> None:
        """Answer a gated post in thread `root` ('' for no answer), without the
        model. The gated post and the answer are handled (RT-6.2): the read
        watermark passes them, unless a post before them there still waits."""
        cid = event.post.channel_id
        if root:
            try:
                text = await gate.reply_text(self.client, who, dm=dm, guest=guest)
                stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
                self.handled(await self.client.post(
                    text, channel_id=cid or None, root_id=root, props={a2a.system_key(): True}))
            except Exception as exc:  # noqa: BLE001 — the post is gated all the same
                log.info("no answer to the gated post in thread %s: %s", root, type(exc).__name__)
                if _forgets(exc):
                    with contextlib.suppress(OSError):
                        gate.forget_reply(self._bot_user_id, _reply_key(event.post, root))
        if event.kind not in NOT_POSTS:  # a reaction or remark is no post: it moves no mark
            self.handled(event.post)

    async def _receipted_here(self, event: ClassifiedEvent) -> bool:
        """This server owes the post a receipt anyway (#893): it names this agent, is a broadcast of
        the home, or replies in a thread this agent posted in; then no 👻 says nobody will."""
        post = event.post
        home = not (event.guest or event.lobby)  # a broadcast is receipted in the home only (#893)
        if event.kind == "mention" or (home and (broadcast(post.message) or post.to == a2a.ALL)):
            return True
        if event.for_named or event.unaddressed:
            return False
        return bool(await self._in_own_thread(post, event.kind))

    async def _for_named(self, event: ClassifiedEvent) -> bool:
        """RT-6.14 step 8: another agent's post for the agents it names, not this one
        (gate.left_to_named). Unsure about its author: not."""
        named = names_others(event.post) if event.named_awake is None else event.named_awake
        if event.kind in (*ADDRESSED, "reaction") or not named:
            return False
        try:
            if not await self.client.agents({event.post.user_id}):
                return False
            return await gate.left_to_named(self.client, event.post, self._bot_user_id, named=True)
        except Exception as exc:  # noqa: BLE001 — unsure: it counts as before
            log.info("named agents of post %s not judged: %s", event.post.id or None, type(exc).__name__)
            return False

    async def _for_crown(self, event: ClassifiedEvent) -> bool:
        """RT-6.14 step 8 (#1787): another agent's `ANSWER` that wakes the coordinator and the thread's
        starter, not this agent for its thread (gate.left_to_crown). Unsure: not."""
        if event.kind in (*ADDRESSED, "reaction") or not answers_person(event.post):
            return False
        try:
            return bool(await self.client.agents({event.post.user_id})) and await gate.left_to_crown(
                self.client, event.post, self._bot_user_id)
        except Exception as exc:  # noqa: BLE001 — unsure: it counts as before
            log.info("the thread of the answer %s not judged: %s", event.post.id or None, type(exc).__name__)
            return False

    async def _status(self, event: ClassifiedEvent) -> str:
        """RT-6.14 step 8 (#1843): statuspost.known for another agent's post, "" in a guest channel and the lobby,
        which have no digest. Unsure about its author: "", it wakes as any post. Reads no thread: the next
        event, a person's perhaps, waits for this one."""
        if event.gated or event.guest or event.lobby or not statuspost.word(event.post):
            return ""
        try:
            if not await self.client.agents({event.post.user_id}):
                return ""
            return statuspost.known(event.post)
        except Exception as exc:  # noqa: BLE001 — unsure: it wakes as before
            log.info("the status post %s not judged: %s", event.post.id or None, exc)
            return ""

    async def _departed(self, event: ClassifiedEvent) -> None:
        """RT-6.21: a mention of an agent that is gone or not in the channel.
        The one server that answers (the coordinator's) marks the event, which
        wakes its agent, and answers in the thread. Any error leaves the post
        as it was."""
        me, post = self._bot_user_id, event.post
        try:
            found, tell = await departed.check(self.client, post, me, self._bot_username,
                                               identity.own_names(self.client))
        except Exception as exc:  # noqa: BLE001 — fail open
            log.info("departed agents in post %s not checked: %s", post.id or None, type(exc).__name__)
            return
        if not found:
            return
        if lease._no_crown_now():
            # RT-6.62 step 7: in `ad-hoc` the open call wakes one agent for it; the answering server only tells
            if tell:
                self._spawn(departed.tell(self.client, post, me, tell))
            return
        event.departed = ", ".join(d.username for d in found if isinstance(d, departed.Departure))
        event.not_here = departed.not_here(found)
        with contextlib.suppress(OSError):
            gate.mark_absent(me, post.id)  # the listener wakes for it (RT-6.2 step 4)
        coros = [departed.tell(self.client, post, me, tell)] if tell else []
        if not event.gated and not await self._receipted_here(event) and not await departed.names_present(
                self.client, post, self._bot_username, identity.own_names(self.client)):
            coros.append(departed.mark(self.client, post))  # #893: nobody receipts it
        for coro in coros:
            task = asyncio.create_task(coro)
            self._gate_tasks.add(task)
            task.add_done_callback(self._gate_tasks.discard)

    def notify(self, kind: str, message: str, fields: dict[str, Any] | None = None) -> None:
        """Queue an event the server raises itself, with no post behind it
        (RT-6.19: a stall); delivered like any other. fields: what the event
        carries beside its text (crown_moved: to_me, from, to, why)."""
        now = int(time.time() * 1000)
        self._queue.put_nowait(ClassifiedEvent(kind=kind, post=_made_up(
            {"id": "", "message": message, "create_at": now}, id="", message=message, create_at=now),
            raw=dict(fields) if fields else None))
        self._queued()

    def foreign_ask_lapsed(self, ask: str) -> None:
        """The server's own ask for a held foreign request lapsed (asklapse): its owner is asked anew."""
        self._foreign.ask_lapsed(ask)

    def refused(self, post_id: str, text: str) -> None:
        """A refused post's line (RT-6.47 step 13) joins the report that still waits, or
        starts one."""
        queue = self._queue._queue  # type: ignore[attr-defined]  # see waits()
        event = next((e for e in queue if e.kind == refusals.KIND), None)
        if event is None:
            self.notify(refusals.KIND, "")
            event = queue[-1]
        event.lines[post_id] = text
        event.post = refusals.reworded(event.post, event.lines.values())
        self._queued()

    def drop_refused(self, post_id: str) -> None:
        """A tool result said it: the line leaves the waiting report, an empty one the queue."""
        queue = self._queue._queue  # type: ignore[attr-defined]  # see waits()
        for event in [e for e in queue if post_id in e.lines]:
            del event.lines[post_id]
            event.post = refusals.reworded(event.post, event.lines.values())
            if not event.lines:
                queue.remove(event)

    def _queued(self) -> None:
        """An event was queued: tell whoever waits for one without taking it
        (the hook API's long poll, ADR-009 phase 1). The queue is left alone."""
        if self.on_queue is not None:
            self.on_queue()

    def waits(self, kind: str) -> bool:
        """Whether an event of that kind waits in the queue."""
        # asyncio.Queue keeps its items in a private deque that typeshed omits.
        return any(e.kind == kind for e in self._waiting())

    def holds(self, channel_id: str) -> bool | None:
        """Whether events of this channel wait in the queue; None while the
        event source is not connected, so nothing is known about what arrived.
        A gated post (RT-6.16) does not count: it keeps no counter up."""
        if not self._live():
            return None
        return any(e.post.channel_id == channel_id and not e.gated for e in self._waiting())

    def unhanded(self) -> list[ClassifiedEvent]:
        """What has not reached the agent yet, for who only looks (the listener's wake, RT-6.2
        step 4): nothing is taken. A held_back event a release superseded is left out, as
        delivery drops it (RT-6.63, #1613)."""
        return [e for e in self._waiting() if not self.superseded(e)]

    def edits(self) -> list[unread.Pending]:
        """The queued edits that made a post name this bot (RT-6.12 step 3),
        not gated, per channel. Their posts are behind the read watermark the
        count reads from (RT-6.2 step 1), so the hooks' count adds them
        (hookapi.counted): the Stop hook drains them, the listener wakes. Not
        an agent's pure status post that waits, as in `queued`."""
        found: dict[str, list[ClassifiedEvent]] = {}
        me = self._bot_user_id or ""
        for e in self._waiting():
            if e.edited and not e.gated and not self._rests(me, e):
                found.setdefault(e.post.channel_id, []).append(e)
        return [unread.Pending(UnreadChannel(cid, channel_type(events[0])), len(events),
                               [e.post for e in events]) for cid, events in found.items()]

    def queued(self) -> list[unread.Pending]:
        """What waits in the queue for the agent, per channel: the events wait_for_events would
        hand over now (RT-6.2 step 1), not gated (RT-6.16) and none the server raises itself
        (OWN_EVENTS: a stall has its own count). A session over NATS is counted from here, not
        from a chat's unread counters (#812): the DM lane's DMs, mentions, replies in own
        threads and reactions to an open ask are all queued events. An agent's pure status post
        that waits for the digest or the holder's bundle is not counted: it holds no turn open."""
        found: dict[str, list[ClassifiedEvent]] = {}
        me = self._bot_user_id or ""
        for e in self._waiting():
            if e.gated or gate.digest_only(me, e) or _named_only(e) or self._rests(me, e):
                continue
            if unread.counts_waiting(e, OWN_EVENTS):
                found.setdefault(e.post.channel_id, []).append(e)
        return [unread.Pending(UnreadChannel(cid, channel_type(events[0])), len(events),
                               [e.post for e in events]) for cid, events in found.items()]

    def _rests(self, me: str, event: ClassifiedEvent) -> bool:
        """statuspost.later for a queued event; one the pusher took (`_out`) stays in its bundle also once this
        agent holds no crown."""
        if not event.status:
            return False
        holder = lease.wakes_as_crown(me) or any(e is event for e in self._out)
        return bool(statuspost.later(event.status, holder=holder, dm=event.kind == "dm"))

    def _oldest_unhanded(self, lane: str, post: Post) -> tuple[str, int]:
        """The oldest unhanded NATS post of the lane as (id, create_at): this one, a
        queued one, or one the backfill's snapshot still holds (#224)."""
        best = (post.create_at, post.id)
        for e in self._waiting():
            other = e.post
            if _lane(other) != lane or not _holds_mark(e):
                continue
            if other.create_at < best[0]:
                best = (other.create_at, other.id)
        for pid, at in ((self._unqueued or {}).get(lane) or {}).items():
            if at < best[0]:
                best = (at, pid)
        return best[1], best[0]

    def _first_waiting(self, key: str) -> int | None:
        """create_at of the oldest post of the mark's lane (a channel, or its
        NATS lane: watermark.lane) not handed over yet, None for none: one that
        waits in the queue unhandled (not gated), one of the backfill's
        snapshot not queued yet, and a queued edit whose post was not handed
        over (neither behind the mark nor remembered in _behind): its post
        reached the inbox only as that edit (#245)."""
        ats = list(((self._unqueued or {}).get(key) or {}).values())
        behind = self._behind.get(key, {})
        mark: int | None = None
        for e in self._waiting():
            post = e.post
            if _lane(post) != key or not _holds_mark(e):
                continue
            if e.edited:
                if post.id in behind:
                    continue
                if mark is None:
                    mark = watermark.at(self._bot_user_id, key)
                if post.create_at <= mark:
                    continue
            ats.append(post.create_at)
        return min(ats) if ats else None

    def handled(self, post: Post) -> None:
        """RT-6.2: the post is handled (handed over, gated, or the bot's own):
        the channel's read watermark passes it, unless an older post there
        still waits in the queue. Then it is remembered, and the mark passes it
        once that older post is handled: a mention handed over before an older
        channel post (the pusher acks its batch mentions first, wait_for_events
        returns them first) never counts as pending again. The newest post the
        mark passed stays remembered too: an older post that arrives later
        pulls the mark back (_put, watermark.hold), and its hand-over moves it
        to that newest one again, not just to itself. Unconnected, or before
        the backfill read its snapshot, nothing moves: the backfill still has
        to read from the mark. The post is remembered all the same, and the
        mark passes it once a backfill has read what came meanwhile (#244).
        In a home over NATS its NATS posts have a mark of their own (RT-6.36,
        watermark.lane): each lane's mark compares its own server's times."""
        cid, pid, created = _lane(post), post.id, post.create_at
        if not (self._bot_user_id and cid and pid and created):
            return
        if self._source is None:
            return  # never connected: the first backfill reads from the mark
        if not self._live():
            self._down.setdefault(cid, {})[pid] = created
            return
        if self._unqueued:
            self._unqueued.get(cid, {}).pop(pid, None)
        self._behind.setdefault(cid, {})[pid] = created
        self._settle(cid)

    def _settle(self, cid: str) -> None:
        """The channel's mark passes the posts handled there that no older
        post waits before (_first_waiting), up to the newest of them; only
        while connected and once the backfill read its snapshot."""
        behind = self._behind.get(cid)
        if not behind or not self._live() or self._unqueued is None:
            return
        first = self._first_waiting(cid)
        ready = [(at, p) for p, at in behind.items() if first is None or at < first]
        if not ready:
            return
        created, pid = max(ready)
        try:
            watermark.advance(self._bot_user_id, cid, pid, created)
        except Exception as exc:  # noqa: BLE001 — never fail delivery over bookkeeping
            log.warning("read watermark of %s not moved: %s", cid, exc)
            return  # all of them stay remembered: the next hand-over tries again
        for _, p in ready:
            if p != pid:
                del behind[p]

    def _hold(self, lane: str, post: Post) -> None:
        """The lane's mark stays before `post`, which waits."""
        if lane.endswith(watermark.NATS_LANE) and lane not in watermark.read(self._bot_user_id):
            # A lane without a mark is seeded from the OLDEST unhanded post
            # of the lane, and only once the backfill has read its snapshot:
            # a live post queued before it would put the mark past an older
            # one the snapshot still brings, and after a kill that one would
            # never be asked for again (#224, #233 review).
            if self._unqueued is not None and self._seedable(lane):
                pid, at = self._oldest_unhanded(lane, post)
                watermark.hold(self._bot_user_id, lane, at, pid)
            return
        watermark.hold(self._bot_user_id, lane, post.create_at, post.id)

    async def _stands_for(self, event: ClassifiedEvent) -> None:
        """The bridge's copy of a post that was missing (`NatsPort.late_copy`) gets its place: the range ends once the
        agent has the copy."""
        late = getattr(self.client, "late_copy", None) if event.mark is None and event.kind != "reaction" else None
        if late is not None and (mark := await late(event.post)) is not None:
            event.mark, event.replayed = mark, True

    def _came_before(self, event: ClassifiedEvent) -> bool:
        """Whether the post that `event`, its copy, stands for (`_stands_for`) came by now; else it is dropped as seen
        where it still comes."""
        if not isinstance(event.mark, latepost.Late):
            return False
        original = f"n1:{event.mark.ch}:{event.mark.seq}"
        if original != event.post.id and self._seen(event.post, original):
            event.mark = None  # the place is the post's
            return True
        self._seen_ids.add(original)
        return False

    async def _put(self, event: ClassifiedEvent) -> None:
        """Queue an event. A post queued behind the read watermark (it was on
        its way while the bot posted there) holds the mark back: it counts as
        pending until it is handed over (RT-6.2). An edit (RT-6.12 step 3)
        holds nothing: its post is behind the mark, and pulling the mark back
        would count again what was handed over after it. Nor does a post that was missing
        (latepost.under_mark): its range on disk brings it again; nor one the foreign gate hands over (`owed`): its
        entry does."""
        await self._stands_for(event)
        self._queue_now(event)

    def _queue_now(self, event: ClassifiedEvent) -> None:
        if self._came_before(event):
            self.handled(event.post)
            return
        if _holds_mark(event) and not event.edited and event.post.channel_id:
            try:
                self._hold(_lane(event.post), event.post)
            except Exception as exc:  # noqa: BLE001
                log.warning("read watermark not held: %s", exc)
        backlog.queued(event.mark)  # RT-6.65: until it is handed over
        self._announce(event)

    def _announce(self, event: ClassifiedEvent) -> None:
        """Puts `event` into the queue, and says so."""
        self._queue.put_nowait(event)
        try:
            self._queued()
        except Exception as exc:  # noqa: BLE001 — it is queued: no failed hand-over, or it would come twice
            log.info("a queued event was not announced: %s", type(exc).__name__)

    async def wait_for_events(
        self,
        *,
        timeout_sec: float = 60.0,
        max_events: int = 10,
        agent: bool = True,
    ) -> list[ClassifiedEvent]:
        """Block until at least one classified event or timeout, and hand what
        comes to the agent (`deliver`).

        A newer call supersedes one still waiting: the older returns [].
        A delivered mention or DM starts the typing indicator in its thread.
        agent=False is the channel pusher's way of reading (RT-6.12): its next
        read says nothing about whether the agent has answered yet; the pusher
        itself uses `take`, `ack` and `nack`.
        """
        events = await self._take(timeout_sec, max_events, agent)
        await self.deliver(events)
        return events

    async def claim(self, *, timeout_sec: float = 60.0, max_events: int = 10) -> list[ClassifiedEvent]:
        """wait_for_events' read without the hand-over (RT-6.2, #1582): taken out of the queue and
        counted as waiting until the caller has its result and says `ack`, or `nack` on a cancel."""
        events = await self._take(timeout_sec, max_events, True)
        self._out.extend(events)
        return events

    async def take(self, *, timeout_sec: float = 60.0, max_events: int = 10) -> list[ClassifiedEvent]:
        """The channel pusher's read (RT-6.12 step 3): the events wait_for_events
        would return, taken out of the queue but not handed over. They stay
        in `_out`, unhandled and counted as waiting, until the pusher says
        what became of them: `ack` (pushed or dealt with: handed over now) or
        `nack` (not pushed: back into the queue, in front)."""
        events = await self._take(timeout_sec, max_events, False)
        self._out.extend(events)
        return events

    async def ack(self, events: list[ClassifiedEvent], *, typing: bool = True) -> None:
        """Taken events that were dealt with: handed over now."""
        self._release(events)
        try:
            await self.deliver(events, typing=typing)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — out of `_out`: a failure here is bookkeeping, never a loss
            log.warning("hand-over of %d event(s) failed: %s", len(events), type(exc).__name__)

    def nack(self, events: list[ClassifiedEvent]) -> None:
        """Taken events that did not go out: back to the front of the queue, still
        unhandled, for the next connection's pusher or wait_for_events; but for an answer whose
        withdrawal the agent has heard meanwhile (RT-6.11 step 3)."""
        self._release(events)
        gone = [e for e in events if self._overtaken(e)]
        for e in gone:
            backlog.handed(e.mark)  # RT-6.65: nobody will hand it over
        self._put_front([e for e in events if e not in gone])

    def _overtaken(self, event: ClassifiedEvent) -> bool:
        """A person's reaction older than their withdrawal that reached the agent: it never comes after it."""
        last = asks.last_words(self._bot_user_id).get(_who(event)) if event.kind == "reaction" else None
        return last is not None and last.answer == asks.WITHDRAWN and event.post.create_at < last.at

    def _put_front(self, events: list[ClassifiedEvent]) -> None:
        for e in events:
            self._queue.put_nowait(e)  # wakes a waiting getter
        self._queue._queue.rotate(len(events))  # type: ignore[attr-defined]  # see waits()
        self.pending = self._queue.qsize()

    def _release(self, events: list[ClassifiedEvent]) -> None:
        ids = {id(e) for e in events}
        self._out = [e for e in self._out if id(e) not in ids]

    def _waiting(self) -> list[ClassifiedEvent]:
        """The events that have not reached the agent: queued, or taken by the pusher
        and not acknowledged."""
        return [*self._queue._queue, *self._out]  # type: ignore[attr-defined]  # see waits()

    async def _join_connect(self, timeout_sec: float) -> float | None:
        """The connect joined (RT-6.2 step 1): for at least CONNECT_JOIN_MIN_SEC, so a one-second
        check on a reconnect still gets through a short backfill, and not at all while events are
        queued already: they go first, whatever the backfill still has. The time left for the wait for
        events, or None while the backfill still runs and nothing is queued (`catching_up` is set)."""
        started = time.monotonic()
        wait = 0.0 if not self._queue.empty() else max(timeout_sec, CONNECT_JOIN_MIN_SEC)
        self.catching_up = not await self.ensure_connected(wait=wait)
        if self.catching_up and self._queue.empty():
            return None
        return max(0.0, timeout_sec - (time.monotonic() - started))

    async def _take(self, timeout_sec: float, max_events: int, agent: bool) -> list[ClassifiedEvent]:
        # Waiting again means the agent is done with what it was given.
        if agent:
            self.stop_typing()
        # A connect that another caller has under way is joined, not skipped (the source reads as
        # connected early). It runs in a task of its own: after `timeout_sec` the call ends with
        # `catching_up` and the connect goes on (RT-6.2 step 1).
        left = await self._join_connect(timeout_sec)
        if left is None:
            return []
        deadline = time.monotonic() + left
        while (events := await self._next(max(0.0, deadline - time.monotonic()), max_events)) is None:
            pass  # RT-6.63, #1613: all it took were held_back events a release superseded: it waits on
        return events

    async def _next(self, timeout_sec: float, max_events: int) -> list[ClassifiedEvent] | None:
        """What is queued now, else what comes within `timeout_sec` ([]: none came, or a newer call superseded this
        one); None when all it took were dropped (`_batch`)."""
        if self._getter is not None and not self._getter.done():
            self._getter.cancel()
        if self._ready():  # what is queued now goes first, also while the backfill goes on
            return self._batch(self._queue.get_nowait(), max_events) or None
        getter = asyncio.ensure_future(self._get())
        self._getter = getter
        try:
            await asyncio.wait({getter}, timeout=timeout_sec)
        except BaseException:
            # Cancelled (the pusher's run ends with its connection) as the getter
            # finished: the event it took goes back to the front, not lost.
            if getter.done() and not getter.cancelled() and getter.exception() is None:
                self._put_front([getter.result()])
            raise
        finally:
            if not getter.done():
                getter.cancel()
            self._let_getter_go(getter)
        if getter.cancelled() or not getter.done():
            # Timed out, or superseded by a newer call. (A getter that finished
            # as the timeout ran out is used: the event is not dropped.)
            return []
        return self._batch(getter.result(), max_events) or None

    def unjudged(self, event: ClassifiedEvent) -> bool:
        """RT-6.42 step 9a: a person's event that cannot be judged now, the session's own attestation being gone. It stays
        in the queue, not handed over: withdrawals, the read watermark and the counts see it there."""
        waits = getattr(self.client, "people_wait", None)
        return waits is not None and event.kind not in OWN_EVENTS and waits(event.post.user_id, event.kind == "dm") is True

    @property
    def people_wait(self) -> bool:
        """Whether a queued event waits for the own attestation, for the result's hint."""
        return any(self.unjudged(e) for e in self._waiting())

    def _ready(self) -> bool:
        """Whether a queued event can go to the agent now; those that cannot may end an earlier answer."""
        queued = list(self._queue._queue)  # type: ignore[attr-defined]  # see waits()
        if held := [e for e in queued if self.unjudged(e)]:
            self.client.people_queued(held)  # type: ignore[attr-defined]  # a client with `people_wait` has it
        return len(held) < len(queued)

    async def _get(self) -> ClassifiedEvent:
        while not self._queue.empty() and not self._ready():
            await asyncio.sleep(PEOPLE_POLL_SEC)
        return await self._queue.get()

    def superseded(self, event: ClassifiedEvent) -> bool:
        """RT-6.63, #1613: a held_back event a later release of its post superseded (foreigngate.Gate.superseded)."""
        return self._foreign.superseded(event)

    def _let_getter_go(self, getter: asyncio.Future[ClassifiedEvent]) -> None:
        """What `getter` got is its call's from here on, no event on its way (`_in_hand`)."""
        if self._getter is getter:
            self._getter = None

    def _batch(self, first: ClassifiedEvent, max_events: int) -> list[ClassifiedEvent]:
        """What the call hands over: `first` and what else is queued, mentions and DMs first, at
        most `max_events`; the rest goes back into the queue. [] when all were superseded."""
        queued: list[ClassifiedEvent] = [first]
        while True:
            try:
                queued.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        # RT-6.63, #1613: a held_back event a release superseded never reaches the agent; it is dropped here with no
        # hand-over (its post was handled at its hold), so it skips no request_ok still queued; RT-6.65, #1638: its
        # mark leaves the queue all the same, so the durable position passes it (the release let the gate's pin go).
        dropped = [e for e in queued if self.superseded(e)]
        for e in dropped:
            backlog.handed(e.mark)
        queued = [e for e in queued if not any(e is d for d in dropped)]
        held = [e for e in queued if self.unjudged(e)]  # RT-6.42 step 9a: back into the queue, in their order
        queued = [e for e in queued if not any(e is h for h in held)]
        # Mentions and DMs first: a backlog of channel posts must never push the
        # one message that wants an answer past max_events. Gated posts, data
        # only, come last (RT-6.16). The note that the session is back goes before all: the
        # agent answers nothing until it has read that note (RT-6.59 step 4).
        queued.sort(key=lambda e: (e.kind != a2a.SESSION_BACK, bool(e.gated),
                                   e.kind not in ("mention", "dm", "reaction", "stall", REMARK)))
        events, rest = queued[:max(1, max_events)], queued[max(1, max_events):]
        for e in [*held, *rest]:
            self._queue.put_nowait(e)
        self.pending = len(rest)
        return events

    def _note_reached(self, e: ClassifiedEvent) -> None:
        """What the agent now knows of besides posts: a reaction, a lapsed ask, lines of a report."""
        if e.kind == "reaction":
            self._handed_reaction(e)
        if e.kind == a2a.ASK_LAPSED:
            asks.lapse_told(self._bot_user_id, (e.raw or {})["ask"])
        if e.lines:
            refusals.reports.handed(e.lines)

    async def deliver(self, events: list[ClassifiedEvent], *, typing: bool = True) -> None:
        """The events reached the agent (or what stands for it): the listener
        must not wake it for them again, the read watermark passes their posts
        (up to the oldest post still queued in that channel, which keeps counting
        as pending), and a mention or DM shows it typing."""
        for e in events:
            self._note_reached(e)
        await self._hand_over(events)
        # Posts from watched channels often need no answer, so only a mention or
        # DM, which does, promises one; a gated one promises nothing (RT-6.16).
        addressed = next((e for e in events if e.kind in ("mention", "dm") and not e.gated), None)
        if typing and addressed is not None:
            post = addressed.post
            self.start_typing(post.channel_id, post.thread)

    async def _hand_over(self, events: list[ClassifiedEvent]) -> None:
        """Handing an event to the agent is what "handled" means (RT-6.2): the
        read watermark passes its post, which the pending count of the Stop
        hook and the listener then leaves out."""
        for event in sorted(events, key=lambda e: e.post.create_at):
            if not event.held_back:  # a held_back event hands nothing over: its release's request_ok is owed (#1613)
                self._foreign.collected(event.post)  # RT-6.63 step 7: a post the gate handed over collected, no longer owed
            backlog.handed(event.mark)  # RT-6.65: a post the gate still holds stays pinned
            if event.kind not in (*NOT_POSTS, *OWN_EVENTS):
                first = self._first_waiting(_lane(event.post))  # RT-6.2 step 1: an older one keeps the mark before it
                ahead = first is not None and first <= event.post.create_at
                comeback.told(self.client, event.post, ahead=ahead)  # RT-6.65 step 8: named in the port's marks file
                if not latepost.under_mark(event):
                    self.handled(event.post)


def _holds_mark(e: ClassifiedEvent) -> bool:
    """Whether the lane's mark waits for the post: not gated, no reaction or remark, not one the mark is past (latepost),
    nor one the foreign gate's entry brings back (`owed`)."""
    return not (e.gated or e.owed or e.kind in NOT_POSTS or latepost.under_mark(e))


def _later(a: asks.Word | None, b: asks.Word | None) -> asks.Word | None:
    """The later of two words of a person, either one when the other is none."""
    if a is None or b is None:
        return a or b
    return a if a.at >= b.at else b


def _reaction_post(r: Reaction, id: str, channel_id: str, message: str) -> Post:
    """The made-up post of a reaction, or of its withdrawal, under its ask (RT-6.11 step 3)."""
    raw = {"id": id, "root_id": r.post_id, "channel_id": channel_id, "user_id": r.user_id,
           "create_at": r.create_at, "message": message}
    return _made_up(raw, **raw)  # type: ignore[arg-type]


def _who(event: ClassifiedEvent) -> tuple[str, str]:
    """The ask and the person of a queued reaction."""
    return event.post.root_id, event.post.user_id


def _event_word(event: ClassifiedEvent) -> asks.Word | None:
    """What a queued reaction says (asks.word_of), WITHDRAWN for one taken back; None for a remark, a post or
    a notice of a signed approval that ran out (RT-6.56 step 5a) or that the host refused (step 5b, #1881), which
    is no answer of the person."""
    raw, at = event.raw or {}, event.post.create_at
    if raw.get("withdrawn"):
        return asks.Word(asks.WITHDRAWN, at)
    if raw.get("expired") is True or raw.get("refused"):
        return None
    return asks.word_of(str(raw.get("emoji") or ""), at, raw.get("signed") is True, bool(raw.get("via")))


def _says(event: ClassifiedEvent, who: tuple[str, str], answer: str) -> bool:
    """Whether a queued event is the chat reaction of that ask and person that gives that answer."""
    word = _event_word(event) if event.kind == "reaction" and _who(event) == who else None
    return word is not None and word.answer == answer and not word.via


def _same_reaction(event: ClassifiedEvent, r: Reaction) -> bool:
    """Whether a queued chat reaction (no `via`) is that of `r`'s ask, person, emoji and time."""
    post, raw = event.post, event.raw
    return (raw is not None and not raw.get("via") and raw.get("emoji") == r.emoji_name
            and (post.root_id, post.user_id, post.create_at) == (r.post_id, r.user_id, r.create_at))
