"""The console's reads of a home's posts (#796, ADR-015's amendment of 2026-12-11): the
strict decode, the three reads' bounds, the session's book, and the routes that ask the
login service as the person and answer what the page shows — the lock (403) and the
"again later" (429) as the login service says them, a Mattermost id the empty page."""
from __future__ import annotations

import json
import time
from typing import Any

import pytest

from console_server import threads
from test_everyone import HTTPS, homes_login, person_login, started
from test_http import get

LOGIN = "u" + "a" * 55                    # a person login's form: u and 55 of base32
READ = "0123456789abcdef"
DELIVER = f"deliver.person.{LOGIN}.thread.{READ}"


def post(seq: int, root: int | None = None, text: str = "a post", pending: int = 0,
         author: str = "agent-a", home: str = "dev", at: float = 1765000000.0
         ) -> tuple[str, bytes, str]:
    """One delivery of a post: its subject, its body, its ack reply (stream sequence,
    time and how many wait after it)."""
    body: dict[str, Any] = {"v": 1, "kind": "post", "text": text}
    if root is not None:
        body["root"] = root
    return (f"bus.ch.{home}.{author}", json.dumps(body).encode(),
            f"$JS.ACK.BUS.read.1.{seq}.{seq}.{int(at * 1e9)}.{pending}")


def take_all(collect: threads._Collect, deliveries: list[tuple[str, bytes, str]]) -> None:
    for subject, data, reply in deliveries:
        collect.take(subject, data, reply)


def test_the_decode_is_strict_and_keeps_the_subjects_word() -> None:
    """The author is the subject's last token (an agent's name, a person's post as the bus
    names her), never a body field; a delivery of another home, a direct message, a body
    the decoder refuses and a non-post kind are dropped."""
    p = threads.decode_post("bus", "dev", *post(3, text="`HELLO` · here")[:2])
    assert p.author == "agent-a" and p.text == "`HELLO` · here"
    human = ("bus.hu.dev.ann~k", json.dumps({"v": 1, "kind": "post", "text": "hi"}).encode(),
             "$JS.ACK.BUS.read.1.4.4.1765000000000000000.0")
    assert threads.decode_post("bus", "dev", *human[:2]).author == "hu:ann~k"
    dm = ("bus.dm.agent-a.ann~k", json.dumps({"v": 1, "kind": "post", "text": "x"}).encode(),
          "$JS.ACK.BUS.read.1.5.5.1765000000000000000.0")
    other = ("bus.ch.other.agent-a", json.dumps({"v": 1, "kind": "post", "text": "x"}).encode(),
             "$JS.ACK.BUS.read.1.6.6.1765000000000000000.0")
    junk = ("bus.ch.dev.agent-a", b"{not json", "$JS.ACK.BUS.read.1.7.7.1765000000000000000.0")
    kind = ("bus.ch.dev.agent-a", json.dumps({"v": 1, "kind": "nope", "text": "x"}).encode(),
            "$JS.ACK.BUS.read.1.8.8.1765000000000000000.0")
    for bad in (dm, other, junk, kind):
        with pytest.raises(threads.Refused):
            threads.decode_post("bus", "dev", *bad[:2])


def test_a_thread_page_keeps_the_root_and_its_replies_alone() -> None:
    """A thread's page keeps the root and its replies; a delivery of another thread is
    scanned, not kept, and the page ends at the stream's end, its cursor after the last
    scanned message."""
    collect = threads.ThreadCollect("bus", "dev", 3, check_root=True)
    take_all(collect, [post(3, text="the root", pending=2),
                       post(4, root=3, pending=1), post(5, text="another thread", pending=1),
                       post(6, root=3, pending=0)])
    assert [(p.seq, p.root) for p in collect.posts] == [(3, None), (4, 3), (6, 3)]
    assert collect.done and collect.pending_end and collect.last_seq == 6
    assert collect.scanned == 4 and collect.refused == 0
    # a first delivery that is not the root: the stream no longer holds it
    gone = threads.ThreadCollect("bus", "dev", 3, check_root=True)
    take_all(gone, [post(4, root=3)])
    assert gone.gone and gone.done and gone.posts == []


def test_a_thread_page_ends_bounded_never_in_error() -> None:
    """The page's bounds (ADR-015 point 4): fifty posts of the thread, two thousand
    messages scanned or four MiB taken end it with the last message's cursor."""
    many = threads.ThreadCollect("bus", "dev", 1, check_root=True)
    take_all(many, [post(i, root=1, pending=1) for i in range(1, 53)])   # the root and 51 replies
    assert len(many.posts) == threads.PAGE_POSTS and many.done
    scanned = threads.ThreadCollect("bus", "dev", 1, check_root=True)
    scanned.take(*post(1, pending=1))
    for i in range(2, threads.PAGE_SCANNED + 1):                  # no other reply, 2000 scanned
        scanned.take(*post(i, pending=1))
    assert scanned.scanned == threads.PAGE_SCANNED and scanned.done and len(scanned.posts) == 1


def test_the_latest_list_keeps_the_last_ten() -> None:
    """An agent's latest posts: the last ten of what the read delivered."""
    collect = threads.LatestCollect("bus", "dev", "agent-a")
    take_all(collect, [post(i, pending=1) for i in range(1, 16)] + [post(16, pending=0)])
    collect.finish()
    assert collect.scanned == 16
    assert [p.seq for p in collect.posts] == list(range(7, 17))
    assert collect.done and collect.pending_end


def test_the_ids_read_ends_when_all_are_found_or_the_largest_is_past() -> None:
    """The posts behind ids: each named one; the read ends once all are found or a
    delivery passed the largest, and a post the stream no longer holds is simply missing."""
    found = threads.IdsCollect("bus", "dev", {3, 7})
    take_all(found, [post(2, pending=2), post(3, pending=1), post(4, pending=1),
                     post(7, pending=0)])
    assert [p.seq for p in found.posts] == [3, 7] and found.done
    gone = threads.IdsCollect("bus", "dev", {3})
    take_all(gone, [post(2, pending=1), post(9, pending=0)])       # past the largest id
    assert gone.done and gone.posts == []
    # a delivery with no ack is dropped, counted, never fails the read
    odd = threads.IdsCollect("bus", "dev", {3})
    odd.take("bus.ch.dev.agent-a", b"{}", "not an ack")
    assert odd.scanned == 0


def test_the_book_holds_threads_bounded_and_minutes() -> None:
    """The session's book (ADR-015 point 5): sixteen threads of a thousand posts, five
    minutes after the last read; the oldest read goes first."""
    book = threads.ThreadBook()
    for n in range(threads.THREADS_MAX + 1):
        book.merge(f"n1:dev:{n}", [threads.Post("dev", n, None, "agent-a", 1.0, "x")],
                   now=float(n))
    assert len(book._threads) == threads.THREADS_MAX and book.get("n1:dev:0") is None
    many = [threads.Post("dev", seq, None, "agent-a", 1.0, "x")
            for seq in range(1, threads.THREAD_POSTS_MAX + 2)]
    book.merge("n1:dev:9", many, now=1.0)
    held = book.get("n1:dev:9")
    assert held is not None and len(held.posts) == threads.THREAD_POSTS_MAX
    assert min(held.posts) == 2                                  # the oldest posts go
    book.merge("n1:dev:9", [], now=time.time() - threads.THREAD_KEEP_SEC - 1)
    book.sweep()
    assert book.get("n1:dev:9") is None
    book.drop("n1:dev:5")
    assert book.get("n1:dev:5") is None


class StubReader:
    """The session's reader for the route tests: a read delivers what it is handed, a
    chat link answers what it was told to (the reader's own paths are the person tests')."""
    member = True

    def __init__(self, deliveries: list[tuple[str, bytes, str]] | None = None,
                 links: dict[str, str] | None = None) -> None:
        self.login = LOGIN
        self.deliveries = deliveries or []
        self.links = links
        self.reads: list[tuple[str, float]] = []

    def stop(self) -> None:
        pass

    async def aclose(self) -> None:
        pass

    async def run_read(self, deliver: str, collect: Any, wait: float) -> None:
        self.reads.append((deliver, wait))
        for subject, data, reply in self.deliveries:
            collect.take(subject, data, reply)

    async def chat_links(self, post_ids: list[str]) -> dict[str, str] | None:
        return self.links


def read_answer() -> dict[str, Any]:
    return {"v": 1, "read": READ, "deliver": DELIVER, "pending": 3}


@pytest.fixture
async def secure():
    c = await started(HTTPS)
    try:
        yield c
    finally:
        await c.stop()


async def a_reader(secure, reader: StubReader) -> tuple[str, Any]:
    """A person's session with the stub reader of its view; its cookie and the Authd."""
    cookie, authd = await homes_login(secure)
    secure.sessions.view(cookie.split("=", 1)[1]).reader = reader
    return cookie, authd


async def test_a_thread_page_serves_the_sessions_own_read(secure) -> None:
    cookie, authd = await a_reader(secure, StubReader([
        post(3, text="`HELLO` · the root", pending=2),
        post(4, root=3, text="a reply", pending=1),
        post(7, root=3, text="last", pending=0)]))
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(), {})
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    doc = json.loads(body)
    assert status == 200
    assert doc == {"posts": [
        {"id": "n1:dev:3", "rootId": None, "author": "agent-a", "at": 1765000000000,
         "message": "`HELLO` · the root"},
        {"id": "n1:dev:4", "rootId": "n1:dev:3", "author": "agent-a", "at": 1765000000000,
         "message": "a reply"},
        {"id": "n1:dev:7", "rootId": "n1:dev:3", "author": "agent-a", "at": 1765000000000,
         "message": "last"}], "next": None}
    method, path, bearer, _m, raw = authd.calls[-1]
    assert (method, path) == ("POST", "/v1/post-read") and bearer.startswith("Bearer ")
    assert json.loads(raw) == {"login": LOGIN, "home": "dev", "thread": "n1:dev:3", "start": 0}


async def test_a_thread_page_answers_the_next_cursor_and_the_404(secure) -> None:
    """A page that ends before the stream does answers the cursor after its last scanned
    message; a page from the cursor passes it as the read's start; a root the stream no
    longer holds answers 404."""
    reader = StubReader([post(3, pending=2), post(4, root=3, pending=1)])  # ends bounded
    cookie, authd = await a_reader(secure, reader)
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(), {})
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 200 and json.loads(body)["next"] == "5"
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3?next=5", cookie=cookie)
    assert status == 200
    assert json.loads(authd.calls[-1][4])["start"] == 5
    # the root is gone: the first delivery is not it
    gone = StubReader([post(4, root=3, pending=0)])
    secure.sessions.view(cookie.split("=", 1)[1]).reader = gone
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(), {})
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 404
    # a Mattermost id is no bus post: the empty page, no read made
    status, _h, body = await get(secure, "/v1/threads/abcdefghijklmnopqrstuvwxyz234567",
                                 cookie=cookie)
    assert status == 200 and json.loads(body) == {"posts": [], "next": None}
    assert len(authd.calls) == 3


async def test_the_lock_and_the_again_later_come_through(secure) -> None:
    """The login service's 403 is the page's lock (the thread is dropped from the book),
    its 429 the page's "again later" (the thread stays); a deliver subject that is not
    the login's own is no answer to follow."""
    cookie, authd = await a_reader(secure, StubReader())
    authd.answers[("POST", "/v1/post-read")] = (403, {"error": "you are not a member"}, {})
    secure.sessions.view(cookie.split("=", 1)[1]).thread_book.merge(
        "n1:dev:3", [threads.Post("dev", 3, None, "agent-a", 1.0, "x")])
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 403 and json.loads(body) == {"error": "you are not a member"}
    assert secure.sessions.view(cookie.split("=", 1)[1]).thread_book.get("n1:dev:3") is None
    authd.answers[("POST", "/v1/post-read")] = (429, {"error": "too many reads"}, {})
    status, _h, _b = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 429
    authd.answers[("POST", "/v1/post-read")] = (200, {"v": 1, "read": READ,
                                                      "deliver": "deliver.person.other.thread." + READ,
                                                      "pending": 0}, {})
    status, _h, _b = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 503                                 # not the login's own subject


async def test_the_latest_list_and_the_ask_ids_serve_their_reads(secure) -> None:
    cookie, authd = await a_reader(secure, StubReader([
        post(4, text="one", pending=3), post(5, text="two", pending=2),
        *[("bus.ch.dev.agent-b", json.dumps({"v": 1, "kind": "post", "text": "x"}).encode(),
            f"$JS.ACK.BUS.read.1.{seq}.{seq}.1765000000000000000.{2 - (seq - 7)}")
          for seq in (7, 8)]]))
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(), {})
    status, _h, body = await get(secure, "/v1/latest/dev/agent-a", cookie=cookie)
    assert status == 200
    doc = json.loads(body)
    assert [p["id"] for p in doc["posts"]] == ["n1:dev:4", "n1:dev:5"]
    assert json.loads(authd.calls[-1][4]) == {"login": LOGIN, "home": "dev", "agent": "agent-a"}
    # the ids an ask names: their author and time alone
    status, _h, body = await get(secure, "/v1/posts?ids=n1%3Adev%3A4%2Cn1%3Adev%3A7",
                                 cookie=cookie)
    assert status == 200
    assert json.loads(body) == {"posts": [
        {"id": "n1:dev:4", "author": "agent-a", "at": 1765000000000},
        {"id": "n1:dev:7", "author": "agent-b", "at": 1765000000000}]}
    assert json.loads(authd.calls[-1][4]) == {"login": LOGIN, "home": "dev",
                                             "ids": ["n1:dev:4", "n1:dev:7"]}
    status, _h, body = await get(secure, "/v1/posts?ids=n1%3Adev%3A4%2Cjunk", cookie=cookie)
    assert status == 400
    status, _h, body = await get(secure, "/v1/latest/dev/not%20a%20name", cookie=cookie)
    assert status == 400


async def test_the_chat_link_is_the_bridges_answer(secure) -> None:
    """The chat's link of a post: the bridge's answer to the session's own request; null
    without one — no bridge, no copy — and a Mattermost id is no post to ask of."""
    cookie, _authd = await a_reader(secure, StubReader(
        links={"n1:dev:3": "https://chat.example/team/pl/abc"}))
    status, _h, body = await get(secure, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie)
    assert status == 200 and json.loads(body) == {"link": "https://chat.example/team/pl/abc"}
    status, _h, body = await get(secure, "/v1/chat-link/n1%3Adev%3A9", cookie=cookie)
    assert status == 200 and json.loads(body) == {"link": None}
    status, _h, body = await get(secure, "/v1/chat-link/abcdefghijklmnopqrstuvwxyz234567",
                                 cookie=cookie)
    assert status == 200 and json.loads(body) == {"link": None}


async def test_the_reads_need_a_session_and_the_login_service(secure) -> None:
    """Without a session 401; with the Manage page off (no login service's address) the
    read is off: 501, never an empty page."""
    status, _h, _b = await get(secure, "/v1/threads/n1%3Adev%3A3")
    assert status == 401
    cookie = await person_login(secure)
    secure.directory = None                       # the Manage page off: the read is off too
    status, _h, _b = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 501
    status, _h, _b = await get(secure, "/v1/latest/dev/agent-a", cookie=cookie)
    assert status == 501
