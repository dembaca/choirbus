"""The console's read of a home's posts (#796, #1624, ADR-015's amendment of 2026-12-11,
points 2 to 5): the page asks the login service as the person, the service checks the
member's right and makes one short-lived consumer per read that delivers the home's posts
onto the login's own deliver subject, and this module collects what the page shows: a
thread's root and its replies, an agent's ten latest posts, and the posts behind the ids
an ask names. The decode is the MCP server's, strict: the author is the subject's last
token, never a body field; a post outside the rules is dropped, counted, never logged
with its text. Never a direct message — the login service's filters are the bound — and
nothing to disk: the session's book holds what was read, bounded, and a log line names
the home, the root, the count and the person, never a post's text.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Protocol

from choirbus import ids, natsbus
from choirbus.natsbus import parse_ack

from . import homes

log = logging.getLogger(__name__)

# A page's bounds (ADR-015 point 4): at most this many posts of the thread, messages
# scanned or bytes taken; a page that ends early answers a cursor, never an error.
PAGE_POSTS = 50
PAGE_SCANNED = 2000
PAGE_BYTES = 4 << 20

# The read's own wait (the login service deletes the consumer after ten seconds, so a
# read never runs past it; the page answers with what came).
READ_WAIT_SEC = 10.0

# The chat link request's wait: the bridge answers in one part or not at all.
LINK_WAIT_SEC = 5.0

# What the session holds of the threads it read (ADR-015 point 5): at most this many
# threads of this many posts, each kept this long after its last read.
THREADS_MAX = 16
THREAD_POSTS_MAX = 1000
THREAD_KEEP_SEC = 300.0

# The ten latest posts the agent's list shows, and how many ids one read may name (the
# login service's and the bridge's own bound).
LATEST_MAX = 10
IDS_MAX = 16

# The posts behind the ids an ask names: the ids of one home, at most this many in all.
ASK_IDS_MAX = 16


class Refused(Exception):
    """A delivery the strict decoder dropped: counted, never shown."""


@dataclass(slots=True)
class Post:
    """One post of a home, as the page shows it (ADR-015 point 3): its id, the thread's
    root, the author (the subject's last token), the time, the text with the bus word.
    Never raw props, a file id or a Mattermost id."""
    home: str
    seq: int
    root: int | None
    author: str
    at: float
    text: str

    @property
    def id(self) -> str:
        return f"n1:{self.home}:{self.seq}"


def parse_post_id(post_id: str) -> tuple[str, int] | None:
    """A bus post's id (`n1:<home>:<seq>`, ids.NATS_POST), or None for any other form —
    a Mattermost id, a direct message's, anything else."""
    m = ids.NATS_POST.fullmatch(post_id)
    return (m["channel"], int(m["seq"])) if m else None


def decode_post(bus: str, home: str, subject: str, data: bytes) -> Post:
    """One delivery as a post of `home`, strict: the subject one of the home's two (an
    agent's `ch` post or a person's `hu` one, never a direct message's), the body the
    MCP server's decoder's, a post with text and a root that is a sequence or none.
    `Refused` for anything else."""
    agent = subject.removeprefix(f"{bus}.ch.{home}.")
    human = subject.removeprefix(f"{bus}.hu.{home}.")
    if agent != subject and natsbus.AGENT_RE.fullmatch(agent):
        author: str | None = agent
    elif human != subject and natsbus.HUMAN_TOKEN_RE.fullmatch(human):
        author = f"hu:{human}"      # a person's post shows as the bus names them
    else:
        author = None
    if author is None:
        raise Refused("not a post of this home")
    try:
        message = natsbus.decode(data)
    except natsbus.MessageError as exc:
        raise Refused(str(exc)) from None
    if message.kind != "post":
        raise Refused(f"a {message.kind} is no post")
    return Post(home=home, seq=0, root=message.root, author=author, at=0.0, text=message.text)


class _Collect:
    """One read's deliveries: what the page keeps, the bounds it counts, and whether the
    read is done. `take` is the reader's word for one delivery; a delivery the decoder
    refuses is counted and dropped, never fails the read."""
    home: str

    def __init__(self, bus: str, home: str) -> None:
        self.bus = bus
        self.home = home
        self.posts: list[Post] = []
        self.scanned = 0
        self.size = 0
        self.refused = 0
        self.done = False
        self.gone = False          # the thread's root did not come first: a 404
        self.last_seq = 0          # the highest sequence the read saw, the next page's cursor
        self.pending_end = False    # the read saw the stream's end: no next page

    def take(self, subject: str, data: bytes, reply: str | None) -> None:
        if self.done:
            return
        ack = parse_ack(reply)
        if ack is None:
            self.refused += 1          # not a JetStream delivery: counted, never fails the read
            return
        self.scanned += 1
        self.size += len(data)
        self.last_seq = max(self.last_seq, ack.stream_seq)
        self.pending_end = ack.pending == 0
        try:
            post = decode_post(self.bus, self.home, subject, data)
        except Refused:
            self.refused += 1
        else:
            post.seq, post.at = ack.stream_seq, ack.time
            self.take_post(post)
        if self.pending_end or self.scanned >= PAGE_SCANNED or self.size >= PAGE_BYTES:
            self.done = True

    def take_post(self, post: Post) -> None:
        raise NotImplementedError


class ThreadCollect(_Collect):
    """A thread's page: the root and its replies alone — a delivery of another thread is
    scanned, not kept. On a page from the root the first delivery must be the root
    itself: one that is not says the root is gone from the stream, and the page answers
    404; a page from a cursor keeps whatever it finds."""

    def __init__(self, bus: str, home: str, root: int, check_root: bool) -> None:
        super().__init__(bus, home)
        self.root = root
        self.check_root = check_root
        self.first = True

    def take(self, subject: str, data: bytes, reply: str | None) -> None:
        if self.done:
            return
        if self.check_root and self.first:
            ack = parse_ack(reply)
            if ack is not None:
                self.first = False
                if ack.stream_seq != self.root:
                    # the service delivers from the root's sequence: another post there
                    # means the stream no longer holds the root (ADR-015 point 2)
                    self.gone = self.done = True
                    return
        super().take(subject, data, reply)

    def take_post(self, post: Post) -> None:
        if post.seq == self.root or post.root == self.root:
            self.posts.append(post)
            if len(self.posts) >= PAGE_POSTS:
                self.done = True


class LatestCollect(_Collect):
    """An agent's latest posts: the last ten it posted in the home, of all the read
    delivered (its filter is the agent's own subject)."""

    def __init__(self, bus: str, home: str, agent: str) -> None:
        super().__init__(bus, home)
        self.agent = agent
        self._kept: deque[Post] = deque(maxlen=LATEST_MAX)

    def take_post(self, post: Post) -> None:
        if post.author != self.agent:
            self.refused += 1
            return
        self._kept.append(post)

    def finish(self) -> None:
        self.posts = list(self._kept)


class IdsCollect(_Collect):
    """The posts behind the ids an ask names: each named one, and no more — the read ends
    once all are found or a delivery passed the largest of them (nothing older can
    follow in a stream that delivers by sequence)."""

    def __init__(self, bus: str, home: str, want: set[int]) -> None:
        super().__init__(bus, home)
        self.want = want
        self.largest = max(want)

    def take_post(self, post: Post) -> None:
        if post.seq in self.want:
            self.posts.append(post)
            if len(self.posts) == len(self.want):
                self.done = True

    def take(self, subject: str, data: bytes, reply: str | None) -> None:
        ack = parse_ack(reply)
        if ack is not None and ack.stream_seq > self.largest:
            # past the largest id: the named posts are gone from the stream, and
            # nothing older can follow in one that delivers by sequence
            self.done = True
            return
        super().take(subject, data, reply)


@dataclass(slots=True)
class _Held:
    """One thread the session holds: its posts by sequence, the time of its last read."""
    posts: dict[int, Post] = field(default_factory=dict)
    last: float = 0.0

    def trim(self) -> None:
        if len(self.posts) > THREAD_POSTS_MAX:
            for seq in sorted(self.posts)[:len(self.posts) - THREAD_POSTS_MAX]:
                del self.posts[seq]


class ThreadBook:
    """What the session holds of the threads it read (ADR-015 point 5): at most
    THREADS_MAX threads of THREAD_POSTS_MAX posts, each THREAD_KEEP_SEC after its last
    read; a read merges into it, the sweep drops what ran out, and the session's end
    drops all of it. Nothing to disk, and no page is served from it alone: a read is the
    page's word, the book is what the session still knows."""

    def __init__(self) -> None:
        self._threads: dict[str, _Held] = {}

    def merge(self, root_id: str, posts: list[Post], now: float | None = None) -> None:
        held = self._threads.get(root_id)
        if held is None:
            if len(self._threads) >= THREADS_MAX:
                oldest = min(self._threads, key=lambda k: self._threads[k].last)
                del self._threads[oldest]
            held = self._threads[root_id] = _Held()
        held.last = time.time() if now is None else now
        for post in posts:
            held.posts[post.seq] = post
        held.trim()

    def get(self, root_id: str) -> _Held | None:
        return self._threads.get(root_id)

    def drop(self, root_id: str) -> None:
        self._threads.pop(root_id, None)

    def sweep(self, now: float | None = None) -> None:
        at = time.time() if now is None else now
        for root_id in [k for k, held in self._threads.items() if at - held.last > THREAD_KEEP_SEC]:
            del self._threads[root_id]


class Reader(Protocol):
    """What the reads need of the session's reader (PersonReader): the login's own name
    and the two paths onto its connection — one read's deliveries and one chat link
    request. A seam for the tests."""
    login: str

    async def run_read(self, deliver: str, collect: _Collect, wait: float) -> None: ...

    async def chat_links(self, post_ids: list[str]) -> dict[str, str] | None: ...


def _deliver_of(login: str, doc: Any) -> str:
    """The read's deliver subject as the login service answered it, checked: the login's
    own, this read's token — anything else is no answer to follow."""
    read = doc.get("read") if isinstance(doc, dict) else None
    deliver = doc.get("deliver") if isinstance(doc, dict) else None
    if not isinstance(read, str) or len(read) != 16 or not all(c in "0123456789abcdef" for c in read):
        raise Refused("the answer's read token is not the service's form")
    if deliver != f"deliver.person.{login}.thread.{read}":
        raise Refused("the answer's deliver subject is not the login's own")
    return deliver


@dataclass(slots=True)
class Reads:
    """One session's reads of a home's posts: it asks the login service as the person
    (the session's own access token), runs the read the service made on the session's
    own reader and answers what the page shows. The login service's refusal comes
    through as it is — the page's lock (403), a home that is not (404), a 31st read a
    minute (429) — and so do its 501 and 503; a reader without a connection answers
    503."""
    settings: Any
    directory: homes.Directory
    reader: Reader
    book: ThreadBook
    person: str                    # the reading person's `sub`, for the log line

    async def _run(self, access: str, body: dict[str, Any], collect: _Collect) -> homes.Answer:
        answer = await self.directory.post_read(access, body)
        if answer.status != 200:
            return answer
        deliver = _deliver_of(self.reader.login, answer.doc)
        await self.reader.run_read(deliver, collect, READ_WAIT_SEC)
        return answer

    async def thread(self, access: str, root_id: str, cursor: str | None) -> homes.Answer:
        """One page of a thread: the root and its replies from the root, or from the
        cursor the last page ended with. 404 for a root the stream no longer holds or a
        home that is not; the page's `next` is the cursor, None on the last page."""
        parsed = parse_post_id(root_id)
        if parsed is None:
            # a Mattermost id is no bus post: the page shows nothing, no error
            return homes.Answer(200, {"posts": [], "next": None})
        home, root = parsed
        start: int = 0
        if cursor is not None and (not cursor.isdecimal() or int(cursor) < 1):
            return homes.Answer(400, {"error": "the cursor is not a page's"})
        if cursor is not None:
            start = int(cursor)
        self.book.sweep()
        collect = ThreadCollect(self.settings.bus_subject, home, root, start == 0)
        answer = await self._run(access, {"login": self.reader.login, "home": home,
                                          "thread": root_id, "start": start}, collect)
        if answer.status == 403:
            self.book.drop(root_id)   # a refused read drops the thread (ADR-015 point 5)
        if answer.status != 200:
            return answer
        if collect.gone:
            return homes.Answer(404, {"error": "the thread's root is not in the stream"})
        self.book.merge(root_id, collect.posts)
        nxt = None if collect.pending_end else (str(collect.last_seq + 1) if collect.last_seq else None)
        log_read("thread", home, root, len(collect.posts), self.person, collect.refused)
        return homes.Answer(200, {"posts": [row(p) for p in collect.posts], "next": nxt})

    async def latest(self, access: str, home: str, agent: str) -> homes.Answer:
        """An agent's ten latest posts in its home: one read, the service's own search."""
        if not natsbus.AGENT_RE.fullmatch(agent):
            return homes.Answer(400, {"error": "the agent is not a name"})
        collect = LatestCollect(self.settings.bus_subject, home, agent)
        answer = await self._run(access, {"login": self.reader.login, "home": home,
                                          "agent": agent}, collect)
        if answer.status != 200:
            return answer
        collect.finish()
        log_read("latest", home, 0, len(collect.posts), self.person, collect.refused)
        return homes.Answer(200, {"posts": [row(p) for p in collect.posts]})

    async def ask_ids(self, access: str, post_ids: list[str]) -> homes.Answer:
        """The posts behind the ids an ask names: their author and time alone, in one
        read per home. Ids of more than one home are grouped; at most ASK_IDS_MAX in
        all, or the page asks for less than it shows."""
        if not post_ids or len(post_ids) > ASK_IDS_MAX:
            return homes.Answer(400, {"error": "name at most 16 post ids"})
        homes_of: dict[str, list[int]] = {}
        for post_id in post_ids:
            parsed = parse_post_id(post_id)
            if parsed is None:
                return homes.Answer(400, {"error": f"{post_id[:24]} is no post id"})
            homes_of.setdefault(parsed[0], []).append(parsed[1])
        found: dict[str, Post] = {}
        for home, seqs in homes_of.items():
            collect = IdsCollect(self.settings.bus_subject, home, set(seqs))
            answer = await self._run(access, {"login": self.reader.login, "home": home,
                                              "ids": [f"n1:{home}:{s}" for s in seqs]}, collect)
            if answer.status != 200:
                return answer
            for post in collect.posts:
                found[post.id] = post
            log_read("ids", home, 0, len(collect.posts), self.person, collect.refused)
        return homes.Answer(200, {"posts": [
            {"id": post_id, "author": post.author, "at": int(post.at * 1000)}
            for post_id, post in sorted(found.items())]})

    async def chat_link(self, post_id: str) -> dict[str, str] | None:
        """The chat's link of one post (the thread's root, for the page's button): the
        bridge's alone to give. None without one — no bridge, no copy, no answer."""
        if parse_post_id(post_id) is None:
            return None
        return await self.reader.chat_links([post_id])


def row(post: Post) -> dict[str, Any]:
    """One post as the page's wire shows it: id, the root's id on a reply, the author,
    the time, the text with the bus word. Never truncated (ADR-015 point 4: texts shown
    whole), never props, a file id or a Mattermost id."""
    # the page's clock takes milliseconds
    return {"id": post.id, "rootId": f"n1:{post.home}:{post.root}" if post.root else None,
            "author": post.author, "at": int(post.at * 1000), "message": post.text}


def log_read(kind: str, home: str, root: int, posts: int, person: str, refused: int) -> None:
    """One INFO line of a read: the home, the kind, the count and the person; never a
    post's text (ADR-015 point 5)."""
    log.info("console read: %s of %s root %s: %d posts (%d refused) for %s",
             kind, home, root, posts, refused, person)
