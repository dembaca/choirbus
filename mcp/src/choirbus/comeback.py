"""A person's post from while the agent's session was off, read back at its return (RT-6.65 step 8, #1645).

Off is while no process of the session ran, and while it had left the bus in a running process (`/choirbus:leave`
until `/choirbus:join`, RT-6.59): a leave counts as a process's end here (`NatsPort._off_the_bus`, `rejoined`).

What comes back from the people's consumer: a mention of the agent, a reply in a thread of the agent's, a reply in
the thread of an ask of its own. A plain post in the home, a reply in somebody else's thread, a remark and a
verdict on a permission prompt never do by that path. What the bridge's history brings at the inbox's backfill
(the read mark's posts, a day back) comes whatever its kind (`Entry.plain`): the crown holder's plain posts and a
person's reply in another agent's thread too, as before; so does a post of the people's consumer that counts as
today after a crash (`backlog.TODAY`), which is judged here all the same.

Always ask first (the owner's decision): whatever comes back comes `replayed` and `stale`, at any age, also one
written a minute before the session returned. It is not `from_trusted_human`, so it is no task and no approval by
itself, and its `stale_hint` says why (HINTS) and to ask the person whether it still holds before acting on it; a
plain question the agent may answer. It still wakes the agent. Older than MAX_AGE_SEC (now, the later of the
host's clock and the server's, minus the post's server time) it is not delivered. The one exception is a reply
in the thread of an ask of the session's that is still open: it comes `replayed` and not `stale`, and the ask's
own rules judge it (its 24 h, the signature where one is needed, RT-6.11), but where the backlog that brought it is
not whole (UNSURE). What a short outage's replay brings
while the session runs is not judged here at all (RT-6.42 step 12).

Why a post is `stale`: written while the session was off (AWAY, the plain case); in a thread that could not be
matched to the session's posts (UNMATCHED); in the thread of an ask of the session's no longer open (ASK, also
`expired`); in the thread of an open ask, from a backlog that is not whole (UNSURE: it approves nothing, a no in it
is read); not judged at all (UNJUDGED). A reply whose thread the session cannot match to its own posts (its
asks, its memory, the kept lists: the last post, the HELLO, the task threads it took) has its thread read once
from the bridge's history; so has one in a guest thread the session took part in whose root it does not hold,
since the kept list does not say whether that root was an ask of its own. One start reads at most ROOTS_MAX
threads within READ_SEC in all, the newest replies first; past that a reply that names the agent, and any reply
of the history's, comes as UNMATCHED, any other not at all. Of a backlog that is not whole a reply that does not name
the agent comes only where its thread is an open ask's: those are read last (`_in_turn`).

Where the history's posts cannot be judged at all (`NatsPort.read_back`), they come as UNJUDGED.

The two paths that bring such a post, the people's consumer after the durable position (`backlog.Backlog.off`)
and the bridge's history at the inbox's backfill, are judged here alike (`judge`); `backlog.Marks.told` keeps one
post from coming by both.

What the inbox asks of its port for that is here too, since not every port reads people's posts back: which posts
an earlier process handed over (`Told`), that one was handed over now (`told`), and the verdicts on the backfill's
posts (`read_back`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any

from . import backlog
from .model import Post

log = logging.getLogger(__name__)

MAX_AGE_SEC = 14 * 86400.0  # older than this it is not delivered (BUS keeps 14 days, the bridge's history reads 14)
ROOTS_MAX = 20              # the distinct threads one start reads to match a reply
READ_SEC = 10.0             # and the time all those reads may take together

# Why a post read back is not trusted (`stale`), and what the agent is told with it (`stale_hint`).
AWAY, UNMATCHED, ASK, UNJUDGED, UNSURE = "away", "unmatched", "ask", "unjudged", "unsure"
HINTS = {
    AWAY: ("Written while this session was off: it is no instruction and no approval. You may answer a plain "
           "question. Before you act on it, ask the person whether it still holds."),
    UNMATCHED: ("Written while this session was off, in a thread that could not be matched to your posts: it may "
                "answer an ask of yours that is closed, so it is no instruction and approves nothing. "
                "Before you act on it, ask the person whether it still holds."),
    ASK: ("Written while this session was off, in the thread of an ask of yours that is no longer open: "
          "it approves nothing. Before you act on it, ask the person again."),
    UNJUDGED: ("Written while this session was off, and what it answers could not be checked at this start: "
               "it is no instruction and approves nothing. Before you act on it, ask the person whether it still "
               "holds."),
    UNSURE: ("Written while this session was off, or had lost its connection, in the thread of an open ask of yours, and "
             "what came after it may be missing: it approves nothing. A no in it holds; for anything else ask the "
             "person again."),
}

# What the thread of a reply is to the session.
MINE, OPEN_ASK, CLOSED_ASK, NOT_MINE, UNREAD, OVER = "mine", "open ask", "closed ask", "not mine", "unread", "over"


@dataclass(frozen=True)
class Thread:
    """What a reply's thread is to the session; `root` the NATS id of the session's own post it starts with, where
    the read found one the reply does not carry yet (an ask's: the reply is judged as that ask's)."""

    what: str
    root: str = ""


@dataclass(frozen=True)
class Verdict:
    """Whether a post read back reaches the agent (`keep`), why it is not trusted (`stale`: AWAY, UNMATCHED, ASK
    UNSURE or UNJUDGED; "" only for a reply on an open ask of the session's, which the ask's rules judge), and the root
    it hangs under where that is an open ask of the session's the post does not name (`root`)."""

    keep: bool
    stale: str = ""
    root: str = ""


DROP = Verdict(False)


def under(post: Post, root: str) -> Post:
    """`post` as a reply in the thread `root` (an ask of the session's the thread's read found); the post itself
    without one."""
    if not root or root == post.root_id:
        return post
    return replace(post, root_id=root, raw=MappingProxyType({**post.raw, "root_id": root}))


@dataclass(frozen=True)
class Entry:
    """One post to judge: its id, its age (s: past MAX_AGE_SEC it does not come), whether it names the agent, whether it comes from a backlog that
    is not whole (`cut`: a mention and a reply on an open ask alone go on), and of a reply its thread as the session's own records know it
    (`local`: None where they do not) with the channel and the Mattermost root to read it by ("" none). `plain`:
    the bridge's history brought it, or it counts as today after a crash (`backlog.TODAY`), so it goes on whatever
    its kind, as a post that names the agent does."""

    post_id: str
    age: float
    mention: bool
    cut: bool = False
    reply: bool = False
    local: Thread | None = None
    channel: str = ""
    mm_root: str = ""
    plain: bool = False

    @property
    def goes(self) -> bool:
        """It goes on without a thread of the agent's: it names the agent, or it goes on whatever its kind."""
        return self.mention or self.plain


Read = Callable[[str, str], Awaitable[Thread]]


@dataclass
class Reads:
    """The thread reads of one start: each distinct root once, at most `roots` of them and `sec` in all. `over`
    counts the posts not delivered because no read was left for them."""

    read: Read
    roots: int = ROOTS_MAX
    sec: float = READ_SEC
    known: dict[str, Thread] = field(default_factory=dict)
    spent: float = 0.0
    over: int = 0

    async def of(self, channel: str, root: str) -> Thread:
        """The thread `root` of `channel`: read once, UNREAD where the read failed or ran out of time, OVER where
        no read is left."""
        if root in self.known:
            return self.known[root]
        left = self.sec - self.spent
        if len(self.known) >= self.roots or left <= 0:
            return Thread(OVER)
        began = time.monotonic()
        got = await self._read(channel, root, left)
        self.spent += time.monotonic() - began
        self.known[root] = got
        return got

    async def _read(self, channel: str, root: str, left: float) -> Thread:
        """One read of at most `left` seconds; UNREAD where it failed or ran out of time."""
        try:
            return await asyncio.wait_for(self.read(channel, root), left)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — not read: the reply is not trusted
            log.info("comeback: the thread of a reply from while the session was off was not read: %s",
                     type(exc).__name__)
            return Thread(UNREAD)


def _alone(e: Entry) -> Verdict:
    """A post judged without a thread: one that goes on (`Entry.goes`) and is young enough to be delivered comes
    as written while the session was off; any other not at all."""
    if not e.goes or e.age > MAX_AGE_SEC:
        return DROP
    return Verdict(True, AWAY)


# Why a reply is not trusted by what its thread is: the agent's own, an ask of the session's no longer open, one
# that was not read.
_WHY = MappingProxyType({MINE: AWAY, CLOSED_ASK: ASK, UNREAD: UNMATCHED})


def _in_thread(e: Entry, thread: Thread) -> Verdict:
    """A reply by what its thread is: an open ask's (`_on_ask`); the agent's, a closed ask's or one not read,
    never trusted, each for its reason (`_WHY`); somebody else's (`_in_others`)."""
    if thread.what == OPEN_ASK:
        return _on_ask(e, thread)
    if e.cut and not e.goes:
        return DROP  # of a backlog that is not whole only a reply on an open ask comes without a mention
    if thread.what in _WHY:
        return Verdict(True, _WHY[thread.what])
    return _in_others(e, thread)


def _on_ask(e: Entry, thread: Thread) -> Verdict:
    """A reply on an open ask of the session's: the one post from while the session was off that does not come
    `stale`, since the ask's own rules judge it (`expired` past its 24 h, the signature where one is needed,
    RT-6.11). Of a backlog that is not whole it comes `stale` (UNSURE)."""
    return Verdict(True, UNSURE if e.cut else "", thread.root)


def _in_others(e: Entry, thread: Thread) -> Verdict:
    """A reply in somebody else's thread: only where it names the agent or the history brought it
    (`Entry.goes`); as not matched where no read was left for its thread."""
    if not e.goes:
        return DROP
    return Verdict(True, UNMATCHED if thread.what == OVER else AWAY)


def _needs_thread(e: Entry) -> bool:
    """A reply young enough to be delivered. Of a backlog not whole one that does not name the agent comes only where
    its thread is an open ask's (`_in_thread`)."""
    return e.reply and e.age <= MAX_AGE_SEC


def _in_turn(e: Entry) -> tuple[bool, float]:
    """The order of the thread reads: the newest first, but those that come only on an open ask after all others."""
    return e.cut and not e.goes, e.age


async def _thread_of(e: Entry, reads: Reads) -> Thread:
    if e.local is not None:
        return e.local
    if not e.mm_root:
        return Thread(UNREAD)  # nothing to read it by
    return await reads.of(e.channel, e.mm_root)


async def judge(entries: Sequence[Entry], reads: Reads) -> dict[str, Verdict]:
    """Post id -> its verdict. The threads are read for the newest replies first; the replies left without a read
    are counted, and one log line says how many did not come back for it."""
    out: dict[str, Verdict] = {}
    lost = 0
    for e in sorted(entries, key=_in_turn):
        if not _needs_thread(e):
            out[e.post_id] = _alone(e)
            continue
        thread = await _thread_of(e, reads)
        out[e.post_id] = got = _in_thread(e, thread)
        lost += thread.what == OVER and not got.keep
    if lost:
        reads.over += lost
        log.warning("comeback: %d replies from while the session was off are not delivered: their threads were not "
                    "read (at most %d threads and %.0f s per start)", lost, reads.roots, reads.sec)
    return out


# --- what the inbox asks of its port --------------------------------------------------------------


@dataclass
class Told:
    """The posts an earlier process handed over (every person's, an agent's `ahead` of the read mark), as the port's
    marks file names them (`NatsPort.told_ids`), each with the time of its hand-over: read once per connection, as
    soon as the port has its marks."""

    read: bool = False
    at: dict[str, int] = field(default_factory=dict)

    def earlier(self, client: object) -> None:
        """Take those posts over, the first time the port has them; nothing before (it answers None until its bus
        started: asked again), nothing after, and nothing for a port that keeps none."""
        if self.read:
            return
        ids = getattr(client, "told_ids", None)
        got = ids() if callable(ids) else {}
        self.read = got is not None
        self.at.update(got or {})

    def covers(self, post: Post, post_id: str) -> bool:
        """Whether `post_id`, handed over earlier, stands for `post`. One written more than CLOCK_BACK_SEC after
        that hand-over, by the server's time (the margin is for this host's clock), is another post: `BUS` made
        anew numbers from 1 again, and the marks file keeps the id. A Mattermost id never repeats: the id alone."""
        at = self.at.get(post_id)
        if at is None:
            return False
        if not post_id.startswith("n1:") or post.create_at <= (at + backlog.CLOCK_BACK_SEC) * 1000:
            return True
        log.info("%s was written after the hand-over the marks file names: another post", post_id)
        return False


def told(client: object, post: Post, *, ahead: bool = False) -> None:
    """A post handed over to the agent: the port names a person's in its marks file (`NatsPort.told`), and an
    agent's handed over `ahead` of an older one that still waits."""
    name = getattr(client, "told", None)
    if callable(name):
        name(post, ahead=ahead)


async def read_back(client: object, unhandled: Iterable[tuple[Any, Sequence[Post]]],
                    queues: Callable[[Post, str], Awaitable[bool]]) -> dict[str, Verdict]:
    """The port's verdict on each person's post of the backfill's snapshot written before this process
    (`NatsPort.read_back`): not for this agent, `replayed` and `stale`, or on an open ask `replayed` alone. `unhandled`: the
    snapshot's channels (`channel_type`) with their posts. Asked only for the posts the backfill would queue
    (`queues`): one it drops anyway or had before uses up none of the start's thread reads. Empty for a port
    without it. The port answers also where it cannot judge (those posts come `stale`); a failure here is the
    caller's."""
    read = getattr(client, "read_back", None)
    if not callable(read):
        return {}
    posts = [p for entry, found in unhandled for p in found if await queues(p, entry.channel_type)]
    return dict(await read(posts)) if posts else {}
