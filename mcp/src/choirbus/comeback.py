"""A person's post from while the agent's session was off, read back at its return (RT-6.65 step 8, #1645).

What comes back from the people's consumer: a mention of the agent, a reply in a thread of the agent's, a reply in
the thread of an ask of its own. A plain post in the home, a reply in somebody else's thread, a remark and a
verdict on a permission prompt never do by that path. What the bridge's history brings at the inbox's backfill
(the read mark's posts, a day back) comes whatever its kind (`Entry.plain`): the crown holder's plain posts and a
person's reply in another agent's thread too, as before. By the post's age, now (the later of the host's clock
and the server's) minus its server time:

- up to TRUST_SEC: as a live post, marked `replayed`;
- up to MAX_AGE_SEC: `replayed` and `stale`: not `from_trusted_human`, with `stale_hint` saying to ask again;
- older: not delivered.

A reply whose thread the session cannot match to its own posts (its asks, its memory, the kept lists: the last
post, the HELLO, the task threads it took) has its thread read once from the bridge's history; so has one in a
guest thread the session took part in whose root it does not hold, since the kept list does not say whether that
root was an ask of its own. A read that fails, or a thread that is an ask of the session's no longer open, makes
it `stale` too (UNMATCHED, ASK): an answer to an old ask never approves, wherever the session kept the thread.
One start reads at most ROOTS_MAX threads within READ_SEC in all, the newest replies first; past that a reply
that names the agent, and any reply of the history's, comes `stale`, any other not at all.

Where the history's posts cannot be judged at all (`NatsPort.read_back`), they come `stale` (UNJUDGED).

The two paths that bring such a post, the people's consumer after the durable position (`backlog.Backlog.off`)
and the bridge's history at the inbox's backfill, are judged here alike (`judge`); `backlog.Marks.told` keeps one
post from coming by both.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from .model import Post

log = logging.getLogger(__name__)

TRUST_SEC = 24 * 3600.0     # older than this a post read back is no instruction (the approval's 24 h, RT-6.11 step 5)
MAX_AGE_SEC = 14 * 86400.0  # older than this it is not delivered (BUS keeps 14 days, the bridge's history reads 14)
ROOTS_MAX = 20              # the distinct threads one start reads to match a reply
READ_SEC = 10.0             # and the time all those reads may take together

# Why a post read back is not trusted (`stale`), and what the agent is told with it (`stale_hint`).
OLD, UNMATCHED, ASK, UNJUDGED = "old", "unmatched", "ask", "unjudged"
HINTS = {
    OLD: ("Written more than 24 h ago, while this session was off: not trusted as an instruction. "
          "Ask the person again before you act on it."),
    UNMATCHED: ("Written while this session was off, in a thread that could not be matched to your posts: it may "
                "answer an ask of yours that is closed, so it is not trusted and approves nothing. "
                "Ask the person again before you act on it."),
    ASK: ("Written while this session was off, in the thread of an ask of yours that is no longer open: "
          "it approves nothing. Ask the person again before you act on it."),
    UNJUDGED: ("Written while this session was off, and what it answers could not be checked at this start: "
               "not trusted as an instruction, it approves nothing. Ask the person again before you act on it."),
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
    """Whether a post read back reaches the agent (`keep`), why it is not trusted (`stale`: OLD, UNMATCHED, ASK,
    UNJUDGED or ""), and the root it hangs under where that is an open ask of the session's the post does not name (`root`)."""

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
    """One post to judge: its id, its age (s), whether it names the agent, whether it comes from a backlog that
    is not whole (`cut`: a mention alone goes on), and of a reply its thread as the session's own records know it
    (`local`: None where they do not) with the channel and the Mattermost root to read it by ("" none). `plain`:
    the bridge's history brought it, so it goes on whatever its kind, as a post that names the agent does."""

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
        """It goes on without a thread of the agent's: it names the agent, or the history brought it."""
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
        try:
            got = await asyncio.wait_for(self.read(channel, root), left)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — not read: the reply is not trusted
            log.info("comeback: the thread of a reply from while the session was off was not read: %s",
                     type(exc).__name__)
            got = Thread(UNREAD)
        self.spent += time.monotonic() - began
        self.known[root] = got
        return got


def _aged(age: float) -> str:
    return OLD if age > TRUST_SEC else ""


def _in_thread(e: Entry, thread: Thread) -> Verdict:
    """A reply by what its thread is: the agent's (or an open ask's, which the usual rules judge, `expired`
    past its 24 h) by its age; a closed ask's or one not read never trusted; somebody else's only where it names
    the agent or the history brought it (`Entry.goes`), and not trusted where no read was left for its thread.
    Of a backlog that is not whole nothing on an open ask goes on (`backlog.lapsed`)."""
    if e.cut and thread.what == OPEN_ASK:
        return DROP
    if thread.what in (MINE, OPEN_ASK):
        return Verdict(True, _aged(e.age), thread.root)
    if thread.what == CLOSED_ASK:
        return Verdict(True, ASK)
    if thread.what == UNREAD:
        return Verdict(True, UNMATCHED)
    if not e.goes:
        return DROP
    return Verdict(True, UNMATCHED if thread.what == OVER else _aged(e.age))


def _needs_thread(e: Entry) -> bool:
    """A reply young enough to be delivered; of a backlog not whole only one that names the agent."""
    return e.reply and e.age <= MAX_AGE_SEC and (e.mention or not e.cut)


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
    for e in sorted(entries, key=lambda e: e.age):
        if not _needs_thread(e):
            out[e.post_id] = Verdict(True, _aged(e.age)) if e.goes and e.age <= MAX_AGE_SEC else DROP
            continue
        thread = await _thread_of(e, reads)
        out[e.post_id] = got = _in_thread(e, thread)
        lost += thread.what == OVER and not got.keep
    if lost:
        reads.over += lost
        log.warning("comeback: %d replies from while the session was off are not delivered: their threads were not "
                    "read (at most %d threads and %.0f s per start)", lost, reads.roots, reads.sec)
    return out
