"""The console's read of a home's posts (#796, #1624, ADR-015's amendment of 2026-12-11,
points 2 to 5): the page asks the login service as the person, the service checks the
member's right and makes one short-lived consumer per read that delivers the home's posts
onto the login's own deliver subject, and this module collects what the page shows: a
thread's root and its replies, an agent's ten latest posts, and the posts behind the ids
an ask names. The decode is the MCP server's, strict: the author is the subject's last
token, never a body field; a post outside the rules is dropped, counted, never logged
with its text. Never a direct message — the login service's filters are the bound — and
nothing to disk: nothing of a read is kept past it, and a log line names the home, the
root, the count and the person, never a post's text.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from choirbus import ids, natsbus
from choirbus.natsbus import parse_ack

from . import homes

log = logging.getLogger(__name__)

# A page's bounds (ADR-015 point 4): at most this many posts of the thread, messages
# scanned or bytes taken; a page that ends early answers a cursor, never an error. The
# latest list reads past them to the stream's end: cut there, its ten would be older
# ones, and its memory holds only ten anyway.
PAGE_POSTS = 50
PAGE_SCANNED = 2000
PAGE_BYTES = 4 << 20

# The read's own wait (the login service deletes the consumer after ten seconds, so a
# read never runs past it; the page answers with what came — a thread may end its page
# early with a cursor, the other reads that ran out of time answer 503, never a result
# that looks complete and is not).
READ_WAIT_SEC = 10.0

# The chat link request's wait: the bridge answers in one part or not at all.
LINK_WAIT_SEC = 5.0

# The ten latest posts the agent's list shows, and how many ids one read may name (the
# login service's and the bridge's own bound).
LATEST_MAX = 10
IDS_MAX = 16

# The posts behind the ids an ask names: the ids of one home, at most this many in all;
# a read that ends before the largest named one is made again for what is missing, from
# one budget of at most this many reads for the whole request, its homes together (ids
# far apart in a busy home); what the budget does not reach stays missing, normal text.
ASK_IDS_MAX = 16
IDS_READS_MAX = 4


class Refused(Exception):
    """A delivery or an answer the strict decoder dropped: counted, never shown."""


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


def _author_of(bus: str, home: str, subject: str) -> str | None:
    """The delivery's author, this home's alone: an agent's `ch` post or a person's
    `hu` one (never a direct message's), None for any other subject."""
    agent = subject.removeprefix(f"{bus}.ch.{home}.")
    if agent != subject and natsbus.AGENT_RE.fullmatch(agent):
        return agent
    human = subject.removeprefix(f"{bus}.hu.{home}.")
    if human != subject and natsbus.HUMAN_TOKEN_RE.fullmatch(human):
        return f"hu:{human}"      # a person's post shows as the bus names them
    return None


def decode_post(bus: str, home: str, subject: str, data: bytes) -> Post:
    """One delivery as a post of `home`, strict: the subject one of the home's two (an
    agent's `ch` post or a person's `hu` one, never a direct message's), the body the
    MCP server's decoder's, a post with text and a root that is a sequence or none.
    `Refused` for anything else."""
    author = _author_of(bus, home, subject)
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
    refuses is counted and dropped, never fails the read. `complete` says the read came
    to its end by itself — everything the consumer had, a bound or all it sought — so a
    read that ran out of time is never mistaken for one. `to_end` lifts a read's bounds:
    the latest list must reach the stream's end, or its ten are older ones."""
    home: str
    to_end = False

    def __init__(self, bus: str, home: str) -> None:
        self.bus = bus
        self.home = home
        self.posts: list[Post] = []
        self.scanned = 0
        self.size = 0
        self.refused = 0
        self.done = False
        self.complete = False      # the read ended by itself, not by its time
        self.nothing = False        # the service named nothing to deliver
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
        if self.pending_end:
            self.done = True
        elif not self.to_end and (self.scanned >= PAGE_SCANNED or self.size >= PAGE_BYTES):
            self.done = True

    def take_post(self, post: Post) -> None:
        raise NotImplementedError

    def nothing_pending(self) -> None:
        """The login service's answer names nothing to deliver: the read is over before
        it ran, complete with whatever it holds — nothing."""
        self.complete = True
        self.nothing = True

    def ran_out(self) -> bool:
        """The read's time is gone without its end: its word is not the page's, except
        a thread's page, which may end early with a cursor (ADR-015 point 4)."""
        return not self.done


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

    def nothing_pending(self) -> None:
        # nothing to deliver from the root's sequence: the stream holds nothing of the
        # thread, its root included
        if self.check_root:
            self.gone = True
        super().nothing_pending()


class LatestCollect(_Collect):
    """An agent's latest posts: the last ten it posted in the home, of all the read
    delivered (its filter is the agent's own subject) — the read ends only at the
    stream's end, never at a bound: cut there, its ten would be older ones."""

    to_end = True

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
        self.past = False    # a delivery passed the largest id: the rest are gone

    def take_post(self, post: Post) -> None:
        if post.seq in self.want:
            self.posts.append(post)
            if len(self.posts) == len(self.want):
                self.done = True

    def take(self, subject: str, data: bytes, reply: str | None) -> None:
        if self.done:
            return          # a delivery that waited past the end sets nothing, not `past`
        ack = parse_ack(reply)
        if ack is not None and ack.stream_seq > self.largest:
            # past the largest id: the named posts are gone from the stream, and
            # nothing older can follow in one that delivers by sequence
            self.done = True
            self.past = True
            return
        super().take(subject, data, reply)


class Reader(Protocol):
    """What the reads need of the session's reader (PersonReader): the login's own name,
    the lock that makes its reads one at a time (the service makes one consumer per
    login: a second read's would delete the first's mid-delivery), and the two paths
    onto its connection — one read's deliveries and one chat link request. A seam for
    the tests."""
    login: str
    read_lock: asyncio.Lock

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


def chat_link_body(rid: str, post_ids: list[str]) -> bytes:
    """The console's chat link request as the bridge's scaffold reads it
    (`services/bridge/internal/requests/requests.go`, `Request`): the envelope with the
    request's id and the kind, the ids in its payload — the console asks as the person's
    login, not as an agent, so what the agent's requests name in their subject stands
    here in the kind."""
    return json.dumps({"v": 1, "request": rid, "kind": "chatlinks",
                       "payload": {"v": 1, "ids": post_ids}}).encode()


def _chat_link_envelope(rid: str, doc: Any) -> Any:
    """The answer's `result`, or None when the envelope is not this request's one last
    part — the request's id, the kind, no error (`requests.go`, `Answer`)."""
    if (not isinstance(doc, dict) or doc.get("v") != 1
            or doc.get("request") != rid or doc.get("kind") != "chatlinks"
            or doc.get("part") != 1 or doc.get("last") is not True
            or doc.get("error")):
        return None
    return doc.get("result")


def chat_link_links(rid: str, body: bytes) -> dict[str, str] | None:
    """The bridge's answer to the console's chat link request (`requests.go`, `Answer`,
    the chat links piece's one part in `result`): the site's absolute https link per
    post id. None for an answer that is not this request's, names an error, is not the
    one last part, or holds a link that is not https — never shown then, never an error."""
    try:
        result = _chat_link_envelope(rid, json.loads(body))
        if (not isinstance(result, dict) or result.get("v") != 1
                or not isinstance(result.get("links"), list)):
            raise ValueError("not the links' form")
        links: dict[str, str] = {}
        for row in result["links"]:
            got = _link_row(row)
            if got is None:
                raise ValueError("not the links' form")
            links[got[0]] = got[1]
        return links
    except (ValueError, KeyError, TypeError):
        return None


def _link_row(row: Any) -> tuple[str, str] | None:
    """One row of the bridge's links: the post's id and its https link, or None when the
    row is not the form — never shown then, never an error."""
    if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
            or not isinstance(row.get("link"), str)
            or not row["link"].startswith("https://")):
        return None
    return row["id"], row["link"]


def _member_lock(answer: homes.Answer) -> bool:
    """Whether a refusal is the member's lock in the service's own words (its 403
    "you are not a member of this home"), which the page shows as its lock; any other
    refusal — a closed home, a home that is not, a login gone — is not."""
    return (isinstance(answer.doc, dict)
            and answer.doc.get("error") == "you are not a member of this home")


def _ids_rows(found: dict[str, Post]) -> list[dict[str, Any]]:
    """The posts the ids' reads found, as the page's wire shows them: the root's id on a
    reply, the author and the time alone, in the order of the ids asked."""
    return [{"id": post_id, "rootId": f"n1:{post.home}:{post.root}" if post.root else None,
             "author": post.author, "at": int(post.at * 1000)}
            for post_id, post in sorted(found.items())]


def _thread_page(home: str, root: int, collect: ThreadCollect, person: str) -> homes.Answer:
    """The thread's page of a read that came back: 404 when the stream no longer holds
    the root, 503 when the read ran out of time with no post to show, and the page with
    the next one's cursor — the log line names the home, the root, the count and the
    person, never a post's text."""
    if collect.gone:
        return homes.Answer(404, {"error": "the thread's root is not in the stream"})
    if not collect.complete and not collect.posts:
        return homes.Answer(503, {"error": "the read did not finish"})
    nxt = None if collect.pending_end else (str(collect.last_seq + 1) if collect.last_seq else None)
    log_read("thread", home, root, len(collect.posts), person, collect.refused)
    return homes.Answer(200, {"posts": [row(p) for p in collect.posts], "next": nxt})


@dataclass(slots=True)
class Reads:
    """One session's reads of a home's posts: it asks the login service as the person
    (the session's own access token), runs the read the service made on the session's
    own reader and answers what the page shows — one read at a time per login, under
    the reader's lock, for the service makes one consumer per login and a second read's
    would delete the first's mid-delivery. The login service's refusal comes through as
    it is — the page's lock (403), a home that is not (404), past the bucket, thirty reads at once then thirty a minute (429)
    — and so do its 501 and 503; a reader without a connection answers 503."""
    settings: Any
    directory: homes.Directory
    reader: Reader
    person: str                    # the reading person's `sub`, for the log line

    async def _run(self, access: str, body: dict[str, Any], collect: _Collect) -> homes.Answer:
        # the reader's lock holds request and read together: the login service makes
        # one consumer per login, so a second read of the same login must wait for the
        # first's, or its consumer is deleted mid-delivery
        async with self.reader.read_lock:
            body = {**body, "login": self.reader.login}   # may have changed while waiting for the turn
            answer = await self.directory.post_read(access, body)
            if answer.status != 200:
                return answer
            deliver = _deliver_of(self.reader.login, answer.doc)
            pending = answer.doc.get("pending")
            if not isinstance(pending, int) or pending < 0:
                raise Refused("the answer's pending count is not the service's form")
            if pending == 0:
                # nothing to deliver: the read is over before it ran, at once, no wait
                collect.nothing_pending()
                return answer
            await self.reader.run_read(deliver, collect, READ_WAIT_SEC)
            if not collect.ran_out():
                collect.complete = True
            return answer

    async def thread(self, access: str, root_id: str, cursor: str | None) -> homes.Answer:
        """One page of a thread: the root and its replies from the root, or from the
        cursor the last page ended with. 404 for a root the stream no longer holds or
        a Mattermost id; the service's own 404 — an older one knows no read, a home
        that is not — answers 503, never a thread that looks gone. The page's `next`
        is the cursor, None on the last page. A page whose read ran out of time ends
        early with its cursor; one that came up empty answers 503, never a page that
        looks complete and is not."""
        parsed = parse_post_id(root_id)
        if parsed is None:
            # a Mattermost id is no bus post: the thread's own 404, never an empty
            # page that looks like the root's, and no read asked of the service
            return homes.Answer(404, {"error": "the thread's root is not in the stream"})
        home, root = parsed
        start: int = 0
        # isdecimal alone takes digits of other scripts; the cursor is ASCII digits only
        if cursor is not None and (not cursor.isascii() or not cursor.isdecimal()
                                   or int(cursor) < 1):
            return homes.Answer(400, {"error": "the cursor is not a page's"})
        if cursor is not None:
            start = int(cursor)
        collect = ThreadCollect(self.settings.bus_subject, home, root, start == 0)
        answer = await self._run(access, {"login": self.reader.login, "home": home,
                                          "thread": root_id, "start": start}, collect)
        if answer.status == 404:
            # only the thread's own 404 — the root no longer in the stream — says gone:
            # an older login service knows no read of posts and answers a plain 404
            # (and so does a home that is not), a read that may work again
            return homes.Answer(503, {"error": "the login service does not know the read"})
        if answer.status != 200:
            return answer
        return _thread_page(home, root, collect, self.person)

    async def latest(self, access: str, home: str, agent: str) -> homes.Answer:
        """An agent's ten latest posts in its home: one read, the service's own search,
        to the stream's end — a read that ran out of time answers 503, never ten older
        posts that look like the latest. The answer's `beginning` says the window began
        at the stream's own first message, so nothing older exists: fewer than ten
        posts without it may be missing older ones, and the page says so."""
        if not homes.HOME_RE.fullmatch(home):
            return homes.Answer(400, {"error": "the home is not a name"})
        if not natsbus.AGENT_RE.fullmatch(agent):
            return homes.Answer(400, {"error": "the agent is not a name"})
        collect = LatestCollect(self.settings.bus_subject, home, agent)
        answer = await self._run(access, {"login": self.reader.login, "home": home,
                                          "agent": agent}, collect)
        if answer.status != 200:
            return answer
        if not collect.complete:
            return homes.Answer(503, {"error": "the read did not finish"})
        collect.finish()
        log_read("latest", home, 0, len(collect.posts), self.person, collect.refused)
        return homes.Answer(200, {"posts": [row(p) for p in collect.posts],
                                  "beginning": answer.doc.get("beginning") is True})

    async def ask_ids(self, access: str, post_ids: list[str]) -> homes.Answer:
        """The posts behind the ids an ask names: their root, author and time alone, in
        one read per home, made again for what a read left missing — ids far apart in a
        busy home — from one budget of IDS_READS_MAX reads for the whole request, its
        homes together; what the budget does not reach is simply missing. After each
        read every id it passed is done, found or no longer in the stream, so the next
        starts at what is left and a deleted id blocks no later one. A home the login is
        not a member of — the service's 403 in its own words — alone is named in
        `locked`: its ids show the page's lock; any other refusal, a closed home, a home
        that is not (404), a login gone, is skipped, its ids stay missing like a post
        the stream no longer holds, without an error; and a read that ran out of time
        answers 503, never ids that look found and are not."""
        if not post_ids or len(post_ids) > ASK_IDS_MAX:
            return homes.Answer(400, {"error": "name at most 16 post ids"})
        homes_of: dict[str, list[int]] = {}
        for post_id in post_ids:
            parsed = parse_post_id(post_id)
            if parsed is None:
                return homes.Answer(400, {"error": f"{post_id[:24]} is no post id"})
            homes_of.setdefault(parsed[0], []).append(parsed[1])
        found: dict[str, Post] = {}
        locked: list[str] = []
        budget = IDS_READS_MAX       # one budget for the request, not one per home
        for home, seqs in homes_of.items():
            got = await self._ids_of_home(access, home, set(seqs), budget)
            if isinstance(got, homes.Answer):
                return got          # a read that ran out of time ends the request
            found_of, is_locked, budget = got
            if is_locked:
                locked.append(home)
            found.update(found_of)
        return homes.Answer(200, {"locked": sorted(locked), "posts": _ids_rows(found)})

    async def _ids_read(self, access: str, home: str,
                        want: set[int]) -> IdsCollect | homes.Answer:
        """One read of the ids still wanted, or the service's refusal whole: a read that
        ran out of time answers 503, never ids that look found and are not."""
        collect = IdsCollect(self.settings.bus_subject, home, want)
        answer = await self._run(access, {"login": self.reader.login, "home": home,
                                          "ids": [f"n1:{home}:{s}" for s in sorted(want)]},
                                 collect)
        if answer.status != 200:
            return answer
        if not collect.complete:
            return homes.Answer(503, {"error": "the read did not finish"})
        return collect

    async def _ids_of_home(self, access: str, home: str, want: set[int],
                           budget: int) -> tuple[dict[str, Post], bool, int] | homes.Answer:
        """One home's part of the ids: read after read from the budget given, until all
        are found, one is behind the stream's end or the budget is gone. Answers the
        posts found, whether the home is the member's lock (the service's own 403) and
        the budget left; an Answer ends the request whole (a read that ran out of time,
        the service's other words). Any other refusal — a closed home, a home that is
        not (404), a login gone — ends the home's reads with its ids missing, like a
        post the stream no longer holds, and the rest of the request goes on."""
        found: dict[str, Post] = {}
        while want and budget > 0:
            budget -= 1
            got = await self._ids_read(access, home, want)
            if isinstance(got, homes.Answer):
                if got.status in (403, 404):
                    # the ids the reads behind the refusal found stay: they are done,
                    # found or missing, not thrown away
                    return found, _member_lock(got), budget
                return got
            collect = got
            for post in collect.posts:
                found[post.id] = post
            # every id the read passed is done — found, or no longer in the stream:
            # the next read starts at what is left, so a deleted id blocks no later
            # one and costs one read, not IDS_READS_MAX
            want = {seq for seq in want if seq > collect.last_seq}
            log_read("ids", home, 0, len(collect.posts), self.person, collect.refused)
            if collect.nothing or collect.past:
                break               # the stream holds nothing more of these ids
            if collect.pending_end:
                break               # the read saw the stream's end: no id is behind it
        return found, False, budget

    async def chat_link(self, post_id: str) -> dict[str, str] | None:
        """The chat's link of one post (the thread's root, for the page's button): the
        bridge's alone to give — it checks the home's owner and members itself, and a
        closed home gets no link, for the bridge knows only the homes that are active
        and connected to the chat — and the page asks only once the thread's first
        page came. None without one — no site configured, no bridge, no copy, no
        answer — and only a link that names the configured chat site: fail closed,
        never a wrong link."""
        if parse_post_id(post_id) is None or not self.settings.chat_site:
            return None
        links = await self.reader.chat_links([post_id])
        if links is None:
            return None
        return {pid: link for pid, link in links.items() if _same_site(link, self.settings.chat_site)} or None


def _same_site(link: str, site: str) -> bool:
    """A link the bridge answered names the configured chat site: the same host, whatever
    case it is written in, and the same port, 443 when none is named — never a host that
    merely begins with the site's, and never a link that carries a backslash, white
    space, a control character or a user part before its host: `https://evil.example\\@…`
    names evil.example, not the chat's host. It says nothing of https: the strict parser
    (`chat_link_links`) refuses a link that is not https before it."""
    if any(c.isspace() or ord(c) < 0x20 or c == "\x7f" or c == "\\" for c in link):
        return False
    try:
        got, want = urlsplit(link), urlsplit(site)
        _ = got.port, want.port
    except ValueError:
        return False
    if got.username is not None or got.password is not None:
        return False
    return (got.hostname or "").lower() == (want.hostname or "").lower() \
        and (got.port or 443) == (want.port or 443)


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
