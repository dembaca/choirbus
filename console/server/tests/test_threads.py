"""The console's reads of a home's posts (#796, ADR-015's amendment of 2026-12-11): the
strict decode, the three reads' bounds and ends, the per-reader lock, the chat link
request's and answer's form, and the routes that ask the login service as the person
and answer what the page shows — the lock (403) and the "again later" (429) as the login
service says them, a Mattermost id the thread's own 404. Against a real nats-server
(``CB_TEST_NATS=1``), the reads run on true JetStream deliveries: nothing pending ends
at once, a read that runs out of time never looks complete, the latest list reaches the
stream's end, and ids far apart are re-read."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import secrets
import time
from types import SimpleNamespace
from typing import Any

import pytest

from console_server import auth, threads
from console_server.homes import Answer
from console_server.nats_read import PersonReader, View
from test_everyone import HTTPS, homes_login, person_login, started
from test_http import get
from test_person import SETTINGS

LOGIN = "u" + "a" * 55                    # a person login's form: u and 55 of base32
READ = "0123456789abcdef"
DELIVER = f"deliver.person.{LOGIN}.thread.{READ}"
BUS = "bus"                              # the settings' stream subject, as the rig's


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


def test_the_latest_list_reads_to_the_streams_end() -> None:
    """An agent's latest posts: the last ten it posted — the read ends only at the
    stream's end, never at a bound, for cut there its ten would be older ones."""
    collect = threads.LatestCollect("bus", "dev", "agent-a")
    take_all(collect, [post(i, pending=1) for i in range(1, 16)] + [post(16, pending=0)])
    collect.finish()
    assert collect.scanned == 16
    assert [p.seq for p in collect.posts] == list(range(7, 17))
    assert collect.done and collect.pending_end
    # past the page's bounds: the bounds do not end the latest read
    many = threads.LatestCollect("bus", "dev", "agent-a")
    take_all(many, [post(i, pending=1) for i in range(1, threads.PAGE_SCANNED + 4)]
             + [post(threads.PAGE_SCANNED + 4, pending=0)])
    many.finish()
    assert many.scanned > threads.PAGE_SCANNED and many.done and many.pending_end
    assert [p.seq for p in many.posts] == list(range(threads.PAGE_SCANNED - 5,
                                                     threads.PAGE_SCANNED + 5))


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
    # a delivery that waited past the read's end sets nothing: the ids it found stand
    late = threads.IdsCollect("bus", "dev", {3})
    take_all(late, [post(3, pending=0)])
    assert late.done and [p.seq for p in late.posts] == [3]
    late.take(*post(late.largest + 1))       # past the largest, but the read is over
    assert late.done and not late.past and [p.seq for p in late.posts] == [3]


def test_the_chat_link_request_and_answer_are_the_bridges_forms() -> None:
    """The console asks in the bridge's envelope (`services/bridge/internal/requests/
    requests.go`, `Request`: the request's id, the kind, the ids in the payload) and reads
    its answer (`Answer`: one part, the last, the links in `result`); anything else is no
    link — another request's answer, an error, a part that is not the last, a link that
    is not https, no form at all."""
    rid = "0123456789abcdef"
    body = threads.chat_link_body(rid, ["n1:dev:3", "n1:dev:4"])
    assert json.loads(body) == {"v": 1, "request": rid, "kind": "chatlinks",
                                "payload": {"v": 1, "ids": ["n1:dev:3", "n1:dev:4"]}}
    good = json.dumps({"v": 1, "request": rid, "kind": "chatlinks", "part": 1, "last": True,
                       "result": {"v": 1, "links": [
                           {"id": "n1:dev:3", "link": "https://chat.example/team/pl/abc"},
                           {"id": "n1:dev:4", "link": "https://chat.example/team/pl/def"}]}}).encode()
    assert threads.chat_link_links(rid, good) == {
        "n1:dev:3": "https://chat.example/team/pl/abc",
        "n1:dev:4": "https://chat.example/team/pl/def"}
    link = {"id": "n1:dev:3", "link": "https://chat.example/team/pl/abc"}
    others = [
        b"not json",
        json.dumps({"v": 1, "request": "another", "kind": "chatlinks", "part": 1,
                    "last": True, "result": {"v": 1, "links": [link]}}).encode(),
        json.dumps({"v": 1, "request": rid, "kind": "chatlinks", "part": 1, "last": True,
                    "error": "no people"}).encode(),
        json.dumps({"v": 1, "request": rid, "kind": "chatlinks", "part": 1, "last": False,
                    "result": {"v": 1, "links": [link]}}).encode(),
        json.dumps({"v": 1, "request": rid, "kind": "chatlinks", "part": 1, "last": True,
                    "result": {"v": 1, "links": [
                        {"id": "n1:dev:3", "link": "http://chat.example/team/pl/abc"}]}}).encode(),
        json.dumps({"v": 1, "request": rid, "kind": "chatlinks", "part": 1, "last": True,
                    "result": {"v": 1, "links": [
                        {"id": "n1:dev:3", "link": "chat.example/team/pl/abc"}]}}).encode(),
    ]
    for bad in others:
        assert threads.chat_link_links(rid, bad) is None


class StubReader:
    """The session's reader for the route tests: a read delivers what it is handed — one
    list per read when the test names them in order — a chat link answers what it was
    told to; a read's deliveries can wait, for the lock's order (the reader's own paths
    are the person tests')."""
    member = True

    def __init__(self, deliveries: list[tuple[str, bytes, str]] | None = None,
                 links: dict[str, str] | None = None,
                 per_read: list[list[tuple[str, bytes, str]]] | None = None,
                 delay: float = 0.0) -> None:
        self.login = LOGIN
        self.read_lock = asyncio.Lock()
        self.deliveries = deliveries or []
        self._per_read = per_read
        self.links = links
        self.delay = delay
        self.reads: list[tuple[str, float]] = []

    def stop(self) -> None:
        pass

    async def aclose(self) -> None:
        pass

    async def run_read(self, deliver: str, collect: Any, wait: float) -> None:
        self.reads.append((deliver, wait))
        if self.delay:
            await asyncio.sleep(self.delay)
        batch = self._per_read.pop(0) if self._per_read else self.deliveries
        for subject, data, reply in batch:
            collect.take(subject, data, reply)

    async def chat_links(self, post_ids: list[str]) -> dict[str, str] | None:
        return self.links


class AskDirectory:
    """The login service's read route as a stub: it answers what it is told, in order,
    and names the bodies it was asked; a seam for the tests of Reads itself."""
    def __init__(self, answers: list[Answer]) -> None:
        self.answers = list(answers)
        self.bodies: list[dict[str, Any]] = []

    async def post_read(self, access: str, body: dict[str, Any]) -> Answer:
        self.bodies.append(body)
        return self.answers.pop(0)


def read_answer(pending: int = 3, beginning: bool | None = None) -> dict[str, Any]:
    answer: dict[str, Any] = {"v": 1, "read": READ, "deliver": DELIVER, "pending": pending}
    if beginning is not None:      # the latest read alone: whether the window began at
        answer["beginning"] = beginning   # the stream's own first message, nothing older exists
    return answer


def the_reads(reader: StubReader, directory: AskDirectory) -> threads.Reads:
    """Reads on a stub reader and directory: the settings' bus subject alone matters."""
    return threads.Reads(SimpleNamespace(bus_subject="bus"), directory, reader, "sub-x")


@pytest.fixture
async def secure():
    c = await started(dataclasses.replace(HTTPS, chat_site="https://chat.example"))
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
    message — a thread may end its page early (ADR-015 point 4); a page from the cursor
    passes it as the read's start; a root the stream no longer holds answers 404."""
    reader = StubReader([post(3, pending=2), post(4, root=3, pending=1)])  # ends without its end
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
    # a Mattermost id is no bus post: the thread's own 404, no read made
    status, _h, body = await get(secure, "/v1/threads/abcdefghijklmnopqrstuvwxyz234567",
                                 cookie=cookie)
    assert status == 404
    assert len(authd.calls) == 3


async def test_a_plain_404_of_the_service_is_no_thread_that_looked_gone() -> None:
    """Only the thread's own 404 — the root no longer in the stream — says gone. An
    older login service knows no /v1/post-read and answers a plain 404 (the console
    ships before it, so that really happens), and so does a home that is not: the
    console makes it a 503, a read that may work again, never a thread that looks
    gone."""
    directory = AskDirectory([Answer(404, {"error": "no such home"})])
    answer = await the_reads(StubReader(), directory).thread("t", "n1:dev:3", None)
    assert answer.status == 503


async def test_a_mattermost_id_answers_the_threads_own_404_and_reads_nothing() -> None:
    """A Mattermost id is no bus post, so it is no thread of the page's: the thread's
    own 404, and no read asked of the login service — never an empty page that looks
    like the root's, and no count of it."""
    directory = AskDirectory([])
    answer = await the_reads(StubReader(), directory).thread(
        "t", "abcdefghijklmnopqrstuvwxyz234567", None)
    assert answer.status == 404
    assert directory.bodies == []


async def test_a_cursor_of_another_scripts_digits_is_refused(secure) -> None:
    """The cursor is ASCII digits alone: isdecimal takes other scripts' digits too, and
    one of those is not a page's cursor."""
    cookie, _authd = await a_reader(secure, StubReader())
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3?next=%D9%A3", cookie=cookie)
    assert status == 400 and json.loads(body) == {"error": "the cursor is not a page's"}


async def test_nothing_pending_answers_at_once(secure) -> None:
    """The login service names nothing to deliver (its answer's `pending` is 0): the read
    is over before it ran — no wait on a consumer that holds nothing. A thread from its
    root is gone (404), a page from its cursor the empty last page, and the reader ran
    no read at all."""
    cookie, authd = await a_reader(secure, StubReader())
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(pending=0), {})
    before = time.monotonic()
    status, _h, _b = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 404 and time.monotonic() - before < 5.0
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3?next=5", cookie=cookie)
    assert status == 200 and json.loads(body) == {"posts": [], "next": None}
    reader = secure.sessions.view(cookie.split("=", 1)[1]).reader
    assert reader.reads == [] and len(authd.calls) == 2


async def test_a_read_that_ran_out_of_time_never_looks_complete() -> None:
    """A read whose time ran out without its end is never a result: a thread that came
    up empty answers 503 (the page shows "no longer available"), and the latest list
    answers 503 too, for ten older posts would look like the latest and be wrong."""
    reads = the_reads(StubReader(), AskDirectory([Answer(200, read_answer(pending=3))]))
    answer = await reads.thread("t", "n1:dev:3", None)
    assert answer.status == 503
    reads = the_reads(StubReader([post(1, pending=2)]),
                      AskDirectory([Answer(200, read_answer(pending=2))]))
    answer = await reads.latest("t", "dev", "agent-a")
    assert answer.status == 503


async def test_two_reads_of_one_login_run_one_after_the_other() -> None:
    """The reader's lock holds request and read together: the login service makes one
    consumer per login, so a second read's would delete the first's mid-delivery — its
    ask waits until the first's read is done."""
    order: list[str] = []

    class Locked(StubReader):
        async def run_read(self, deliver: str, collect: Any, wait: float) -> None:
            order.append("read")
            await asyncio.sleep(0.05)

    class Asked(AskDirectory):
        async def post_read(self, access: str, body: dict[str, Any]) -> Answer:
            order.append("ask")
            return await super().post_read(access, body)

    reader = Locked()
    directory = Asked([Answer(200, read_answer()), Answer(200, read_answer())])
    reads = the_reads(reader, directory)
    first = asyncio.create_task(reads.thread("t", "n1:dev:3", None))
    second = asyncio.create_task(reads.thread("t", "n1:dev:4", None))
    await asyncio.gather(first, second)
    assert order == ["ask", "read", "ask", "read"]


async def test_a_second_read_waits_for_the_firsts_whole_read() -> None:
    """The lock holds the ask and the read together, and this stub's read gives nothing
    up until the test lets it: a second read that did not wait under the lock would ask
    while the first still holds the login's one consumer (the mutation this order pins)."""
    order: list[str] = []
    gate = asyncio.Event()

    class Holding(StubReader):
        async def run_read(self, deliver: str, collect: Any, wait: float) -> None:
            order.append("read")
            await gate.wait()               # the read never ends until the test lets it

    class Asked(AskDirectory):
        async def post_read(self, access: str, body: dict[str, Any]) -> Answer:
            order.append("ask")
            return await super().post_read(access, body)

    reader = Holding()
    directory = Asked([Answer(200, read_answer()), Answer(200, read_answer())])
    reads = the_reads(reader, directory)
    first = asyncio.create_task(reads.thread("t", "n1:dev:3", None))
    for _ in range(200):
        if order == ["ask", "read"]:
            break
        await asyncio.sleep(0.005)
    assert order == ["ask", "read"]
    second = asyncio.create_task(reads.thread("t", "n1:dev:4", None))
    for _ in range(20):
        assert len(order) == 2, "the second read asked while the first still held the login"
        await asyncio.sleep(0.005)
    gate.set()
    await asyncio.gather(first, second)
    assert order == ["ask", "read", "ask", "read"]


async def test_a_reads_subscription_leaves_with_the_read() -> None:
    """The read's subscription on the login's deliver subject leaves when the read ends,
    whatever end it came to: without the unsubscribe the connection would go on taking
    a later read's deliveries (the mutation the gone list pins)."""
    gone: list[str] = []

    class Sub:
        def __init__(self, subject: str) -> None:
            self.subject = subject

        async def unsubscribe(self) -> None:
            gone.append(self.subject)

    class Line:
        is_closed = False

        async def subscribe(self, subject: str, cb: Any = None) -> Sub:
            return Sub(subject)

        async def flush(self, timeout: float = 0) -> None:
            pass

    r = PersonReader(SETTINGS, auth.Tokens("a", "r"), lambda _r: None, View("presence"),
                     until=time.time() + 3600, on_end=lambda: None)
    deliver = f"deliver.person.{r.login}.thread.{READ}"
    r._nc = Line()
    collect = threads.ThreadCollect("bus", "dev", 3, True)
    await r.run_read(deliver, collect, 0.01)
    assert gone == [deliver]


async def test_two_chat_link_requests_each_get_their_own_answer() -> None:
    """Two chat link requests of one login run at once, and each answer reaches its own
    waiter by the request's id, whichever answer comes first — never the other's links
    (the mutation the two answers' order pins)."""
    published: list[tuple[str, bytes, str]] = []
    callbacks: dict[str, Any] = {}

    class Line:
        is_closed = False

        async def subscribe(self, subject: str, cb: Any = None) -> None:
            callbacks[subject] = cb

        async def publish(self, subject: str, payload: bytes = b"", reply: str = "") -> None:
            published.append((subject, payload, reply))

        async def flush(self, timeout: float = 0) -> None:
            pass

    r = PersonReader(SETTINGS, auth.Tokens("a", "r"), lambda _r: None, View("presence"),
                     until=time.time() + 3600, on_end=lambda: None)
    r.anchor = "dion"
    r._nc = Line()
    await r._subscribe(r._nc)
    answer_of = callbacks[r.deliver_req]
    first = asyncio.create_task(r.chat_links(["n1:dev:3"]))
    second = asyncio.create_task(r.chat_links(["n1:dev:5"]))
    for _ in range(200):
        if len(published) == 2:
            break
        await asyncio.sleep(0.005)
    assert len(published) == 2
    answers: dict[str, tuple[str, str]] = {}
    for _subject, payload, reply in published:
        doc = json.loads(payload)
        answers[doc["request"]] = (reply, doc["payload"]["ids"][0])
    assert len(answers) == 2                    # two requests, two ids of their own
    for rid in reversed(list(answers)):         # the later request's answer comes first
        reply, post_id = answers[rid]
        body = json.dumps({"v": 1, "request": rid, "kind": "chatlinks", "part": 1,
                           "last": True, "result": {"v": 1, "links": [
                               {"id": post_id, "link": f"https://chat.example/team/{post_id}"}]}}).encode()
        await answer_of(SimpleNamespace(subject=reply, data=body))
    links = await asyncio.gather(first, second)
    assert links == [{"n1:dev:3": "https://chat.example/team/n1:dev:3"},
                     {"n1:dev:5": "https://chat.example/team/n1:dev:5"}]


async def test_the_ask_ids_re_read_what_a_read_left_missing() -> None:
    """Ids far apart in a busy home: the first read ends at its bound with the later one
    missing, and the read is made again for it alone, at most IDS_READS_MAX times."""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(threads, "PAGE_SCANNED", 2)
    try:
        reader = StubReader(per_read=[[post(3, pending=3000), post(4, pending=2999)],
                                      [post(3000, pending=0)]])
        directory = AskDirectory([Answer(200, read_answer(pending=3000)),
                                 Answer(200, read_answer(pending=1))])
        reads = the_reads(reader, directory)
        answer = await reads.ask_ids("t", ["n1:dev:3", "n1:dev:3000"])
    finally:
        monkey.undo()
    assert answer.status == 200 and answer.doc["locked"] == []
    assert [(p["id"], p["author"]) for p in answer.doc["posts"]] == [
        ("n1:dev:3", "agent-a"), ("n1:dev:3000", "agent-a")]
    assert directory.bodies == [
        {"login": LOGIN, "home": "dev", "ids": ["n1:dev:3", "n1:dev:3000"]},
        {"login": LOGIN, "home": "dev", "ids": ["n1:dev:3000"]}]


async def test_a_deleted_id_blocks_no_later_one() -> None:
    """An id the stream no longer holds is done the moment the read passes it: the next
    read starts at what is left, so a far id behind a deleted one is still found."""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(threads, "PAGE_SCANNED", 2)
    try:
        reader = StubReader(per_read=[[post(4, pending=2999), post(5, pending=2998)],
                                      [post(3000, pending=0)]])
        directory = AskDirectory([Answer(200, read_answer(pending=3000)),
                                  Answer(200, read_answer(pending=1))])
        reads = the_reads(reader, directory)
        answer = await reads.ask_ids("t", ["n1:dev:3", "n1:dev:3000"])
    finally:
        monkey.undo()
    assert answer.status == 200 and answer.doc["locked"] == []
    assert [p["id"] for p in answer.doc["posts"]] == ["n1:dev:3000"]
    assert directory.bodies == [
        {"login": LOGIN, "home": "dev", "ids": ["n1:dev:3", "n1:dev:3000"]},
        {"login": LOGIN, "home": "dev", "ids": ["n1:dev:3000"]}]


async def test_one_missing_id_costs_one_read() -> None:
    """A single id the stream no longer holds needs exactly one read: the read passes it,
    and what it passed is done — no re-read of the same id until the budget is gone."""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(threads, "PAGE_SCANNED", 2)
    try:
        reader = StubReader(per_read=[[post(4, pending=2999), post(5, pending=2998)]])
        directory = AskDirectory([Answer(200, read_answer(pending=3000))])
        reads = the_reads(reader, directory)
        answer = await reads.ask_ids("t", ["n1:dev:3"])
    finally:
        monkey.undo()
    assert answer.status == 200
    assert answer.doc == {"locked": [], "posts": []}
    assert len(directory.bodies) == 1


async def test_a_locked_home_is_skipped_and_named() -> None:
    """A home the login is not a member of (the service's 403 in its own words) alone is
    named in `locked`: its ids show the page's lock. Any other refusal — a closed home's
    403, a home that is not (404), a login gone — is skipped, its ids stay missing like a
    post the stream no longer holds, and the rest of the request goes on."""
    reader = StubReader(per_read=[[post(3, pending=0)]])       # dev's read finds its id
    directory = AskDirectory([Answer(403, {"error": "you are not a member of this home"}),
                              Answer(200, read_answer(pending=1)),
                              Answer(403, {"error": "the home is closed"}),
                              Answer(404, {"error": "no such home"})])
    reads = the_reads(reader, directory)
    answer = await reads.ask_ids("t", ["n1:harbor:5", "n1:dev:3", "n1:moor:7", "n1:gone:9"])
    assert answer.status == 200
    assert answer.doc["locked"] == ["harbor"]
    assert [p["id"] for p in answer.doc["posts"]] == ["n1:dev:3"]
    assert [b["home"] for b in directory.bodies] == ["harbor", "dev", "moor", "gone"]


async def test_a_refusal_behind_a_homes_found_ids_keeps_them() -> None:
    """A home's second read refused — the member's 403 or a 404 — names the home and
    keeps what its first read found: the ids it passed are done, found or missing, not
    thrown away."""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(threads, "PAGE_SCANNED", 1)
    try:
        reader = StubReader(per_read=[[post(3, pending=3000)]])   # finds the near id, the far one stays
        directory = AskDirectory([Answer(200, read_answer(pending=3000)),
                                  Answer(403, {"error": "you are not a member of this home"})])
        reads = the_reads(reader, directory)
        answer = await reads.ask_ids("t", ["n1:dev:3", "n1:dev:3000"])
    finally:
        monkey.undo()
    assert answer.status == 200
    assert answer.doc["locked"] == ["dev"]
    assert [p["id"] for p in answer.doc["posts"]] == ["n1:dev:3"]


async def test_an_id_behind_the_streams_end_costs_no_read_more() -> None:
    """The read that sees the stream's end has passed every id behind it: they are done
    with it, none is read for again."""
    reader = StubReader(per_read=[[post(3, pending=0)]])
    directory = AskDirectory([Answer(200, read_answer(pending=1))])
    reads = the_reads(reader, directory)
    answer = await reads.ask_ids("t", ["n1:dev:3", "n1:dev:3000"])
    assert answer.status == 200
    assert [p["id"] for p in answer.doc["posts"]] == ["n1:dev:3"]
    assert len(directory.bodies) == 1


async def test_the_read_budget_is_one_for_all_the_homes() -> None:
    """The IDS_READS_MAX reads are one budget for the whole request, its homes together:
    what it does not reach is simply missing, never an error, and no home starts its
    own count."""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(threads, "IDS_READS_MAX", 2)
    monkey.setattr(threads, "PAGE_SCANNED", 2)
    try:
        reader = StubReader(per_read=[[post(4, pending=2999), post(5, pending=2998)],
                                      [post(6, pending=2997), post(7, pending=2996)]])
        directory = AskDirectory([Answer(200, read_answer(pending=3000)),
                                  Answer(200, read_answer(pending=3000))])
        reads = the_reads(reader, directory)
        answer = await reads.ask_ids("t", ["n1:dev:3000", "n1:harbor:3000"])
    finally:
        monkey.undo()
    assert answer.status == 200
    assert answer.doc == {"locked": [], "posts": []}
    assert [b["home"] for b in directory.bodies] == ["dev", "dev"]


async def test_the_lock_and_the_again_later_come_through(secure) -> None:
    """The login service's 403 is the page's lock, its 429 the page's "again later";
    a deliver subject that is not the login's own is no answer to follow."""
    cookie, authd = await a_reader(secure, StubReader())
    authd.answers[("POST", "/v1/post-read")] = (403, {"error": "you are not a member"}, {})
    status, _h, body = await get(secure, "/v1/threads/n1%3Adev%3A3", cookie=cookie)
    assert status == 403 and json.loads(body) == {"error": "you are not a member"}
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
            f"$JS.ACK.BUS.read.1.{seq}.{seq}.1765000000000000000.{0 if seq == 8 else 2}")
          for seq in (7, 8)]]))
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(beginning=False), {})
    status, _h, body = await get(secure, "/v1/latest/dev/agent-a", cookie=cookie)
    assert status == 200
    doc = json.loads(body)
    assert [p["id"] for p in doc["posts"]] == ["n1:dev:4", "n1:dev:5"]
    # the answer says whether the window began at the stream's first message: a short
    # list without it may be missing older ones, and the page says so
    assert doc["beginning"] is False
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(beginning=True), {})
    status, _h, body = await get(secure, "/v1/latest/dev/agent-a", cookie=cookie)
    assert json.loads(body)["beginning"] is True
    assert json.loads(authd.calls[-1][4]) == {"login": LOGIN, "home": "dev", "agent": "agent-a"}
    # the ids an ask names: their author and time alone
    status, _h, body = await get(secure, "/v1/posts?ids=n1%3Adev%3A4%2Cn1%3Adev%3A7",
                                 cookie=cookie)
    assert status == 200
    assert json.loads(body) == {"locked": [], "posts": [
        {"id": "n1:dev:4", "rootId": None, "author": "agent-a", "at": 1765000000000},
        {"id": "n1:dev:7", "rootId": None, "author": "agent-b", "at": 1765000000000}]}
    status, _h, body = await get(secure, "/v1/posts?ids=n1%3Adev%3A4%2Cjunk", cookie=cookie)
    assert status == 400
    status, _h, body = await get(secure, "/v1/latest/dev/not%20a%20name", cookie=cookie)
    assert status == 400
    # the home's form is checked too: a name the bus never names reaches no read
    status, _h, body = await get(secure, "/v1/latest/not%20a%20home/agent-a", cookie=cookie)
    assert status == 400
    assert json.loads(body) == {"error": "the home is not a name"}


async def test_the_ids_answer_names_a_replys_root(secure) -> None:
    """A named post that is a reply names its root: the page opens the root's
    thread, not the post's own (#796 review)."""
    cookie, authd = await a_reader(secure, StubReader([
        post(1, pending=2), post(3, root=1, pending=1), post(4, root=1, pending=0)]))
    authd.answers[("POST", "/v1/post-read")] = (200, read_answer(), {})
    status, _h, body = await get(secure, "/v1/posts?ids=n1%3Adev%3A3", cookie=cookie)
    assert status == 200
    assert json.loads(body) == {"locked": [], "posts": [
        {"id": "n1:dev:3", "rootId": "n1:dev:1", "author": "agent-a", "at": 1765000000000}]}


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


async def test_the_chat_link_is_limited_per_session(secure) -> None:
    """One session's chat-link requests are bounded the confirmations' way: every one
    holds the reader's wait for the bridge's answer, so past the burst of five within
    the window the answer is 429, never another wait."""
    cookie, _authd = await a_reader(secure, StubReader(
        links={"n1:dev:3": "https://chat.example/team/pl/abc"}))
    for _ in range(5):
        status, _h, _b = await get(secure, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie)
        assert status == 200
    status, _h, body = await get(secure, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie)
    assert status == 429 and json.loads(body) == {"error": "too many requests"}


async def test_the_chat_link_is_the_bridges_word_of_the_sites_address(secure) -> None:
    """The chat's link is the bridge's alone to give: the console asks no record of the
    home — the bridge checks the home's owner and members itself, and a closed home
    gets no link, for the bridge knows only the homes that are active and connected to
    the chat; the page asks a link only once the thread's first page came — it takes
    only a link that names the configured chat site. A console without a chat site
    shows no link at all."""
    cookie, authd = await a_reader(secure, StubReader(
        links={"n1:dev:3": "https://chat.example/team/pl/abc",
               "n1:Chat.Example:4": "https://chat.example/team/pl/def",
               "n1:other:7": "https://elsewhere.example/team/pl/x"}))
    for post_id, want in (("n1%3Adev%3A3", "https://chat.example/team/pl/abc"),
                          ("n1%3AChat.Example%3A4", None),   # no such post: the bridge's None
                          ("n1%3Aother%3A7", None)):          # another site: never shown
        status, _h, body = await get(secure, f"/v1/chat-link/{post_id}", cookie=cookie)
        assert status == 200 and json.loads(body) == {"link": want}, post_id
    # no record of any home is asked on the way
    assert not any("channels/" in c[1] for c in authd.calls)
    # a console without a chat site configured shows no link at all
    plain = await started(HTTPS)
    try:
        cookie, _authd = await a_reader(plain, StubReader(
            links={"n1:dev:3": "https://chat.example/team/pl/abc"}))
        status, _h, body = await get(plain, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie)
        assert status == 200 and json.loads(body) == {"link": None}
    finally:
        await plain.stop()


def test_the_sites_own_link_alone_is_taken() -> None:
    """`_same_site` names the configured chat site: the same host, whatever case it is
    written in, and the same port, 443 when none is named — never a host that merely
    begins with the site's, never another port, and never a link that carries a
    backslash, white space, a control character or a user part before its host:
    `https://evil.example\\@chat.example/x` names evil.example, not the chat's host.
    It says nothing of https: the strict parser (`chat_link_links`) refuses a link
    that is not https before it."""
    assert threads._same_site("https://chat.example/team/pl/abc", "https://chat.example")
    assert threads._same_site("https://Chat.Example:443/x", "https://chat.example")
    assert threads._same_site("https://chat.example/x", "https://Chat.Example")
    assert not threads._same_site("https://chat.example.evil.com/x", "https://chat.example")
    assert not threads._same_site("https://chat.example:8443/x", "https://chat.example")
    assert not threads._same_site("https://elsewhere.example/x", "https://chat.example")
    assert not threads._same_site("https://chat.example/x", "")
    assert threads._same_site("http://chat.example/x", "https://chat.example")
    assert not threads._same_site("https://evil.example\\@chat.example/x",
                                  "https://chat.example")
    assert not threads._same_site("https://user@chat.example/x", "https://chat.example")
    assert not threads._same_site("https://chat.example/a b", "https://chat.example")
    assert not threads._same_site("https://chat.example/x\x01", "https://chat.example")


async def test_a_request_without_a_session_hears_the_login_not_the_bound(secure) -> None:
    """The link bound is counted only behind the session's check: a request without a
    login is refused as one, however many came before, and consumes none of the bound —
    a session's five stay whole."""
    for _ in range(6):                     # past the burst, still the login's answer
        status, _h, _b = await get(secure, "/v1/chat-link/n1%3Adev%3A3")
        assert status == 401
    cookie, _authd = await a_reader(secure, StubReader(
        links={"n1:dev:3": "https://chat.example/team/pl/abc"}))
    for _ in range(5):
        status, _h, _b = await get(secure, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie)
        assert status == 200
    status, _h, _b = await get(secure, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie)
    assert status == 429


async def test_at_most_two_link_reads_run_at_once_per_session(secure) -> None:
    """A link request holds the reader's wait for the bridge's answer, so a page's own
    burst could run many of them at once: at most two run per session, the next answers
    429, and the place is given back in the end — a later one runs again."""
    gate = asyncio.Event()

    class Waiting(StubReader):
        def __init__(self) -> None:
            super().__init__(links={"n1:dev:3": "https://chat.example/team/pl/abc"})

        async def chat_links(self, post_ids: list[str]) -> dict[str, str] | None:
            await gate.wait()               # the bridge's answer is a while away
            return self.links

    cookie, _authd = await a_reader(secure, Waiting())
    asked = [asyncio.create_task(get(secure, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie))
             for _ in range(3)]
    done, running = await asyncio.wait(asked, timeout=1.0)
    assert len(done) == 1                    # the third never started: refused at once
    assert len(running) == 2                # two run, their answers still out
    status, _h, body = next(iter(done)).result()
    assert status == 429 and json.loads(body) == {"error": "too many requests"}
    gate.set()
    answers = await asyncio.gather(*asked)
    assert sorted(a[0] for a in answers) == [200, 200, 429]
    status, _h, _b = await get(secure, "/v1/chat-link/n1%3Adev%3A3", cookie=cookie)
    assert status == 200                    # the places were given back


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


# --- against a real nats-server --------------------------------------------------------------
#
# The read's consumer, its deliveries and its acks are the real server's; the login
# service is a stub in miniature: it makes the read's consumer on BUS as the body names
# it and answers the deliver subject and the count pending. The membership checks are
# its side and stand tested there; here the console's read runs on true JetStream.

import test_nats_live as live                                   # noqa: E402

# the BUS stream as the login service makes it (consumers.BusStreamJSON, streams.go)
BUS_STREAM = {"name": "BUS", "subjects": ["bus.>"], "retention": "limits", "storage": "file",
              "discard": "old", "max_age": 30 * 24 * 3600 * 1_000_000_000,
              "max_bytes": 1 << 26, "max_msg_size": 65536, "num_replicas": 1, "no_ack": True,
              "duplicate_window": 100 * 1_000_000, "allow_direct": False,
              "mirror_direct": False, "deny_delete": True, "deny_purge": True,
              "allow_rollup_hdrs": False}


class ServiceDirectory:
    """The login service's read route in miniature (``EnsureRead``): one consumer per
    read, on BUS, delivering to the login's own subject with a token fresh per read,
    from the sequence the read names; the answer states the deliver subject and the
    count pending. One simplification: every read's consumer has a name of its own —
    the service's one per login is its side, and the reader's lock stands tested above."""
    def __init__(self, admin: Any, login: str) -> None:
        self.admin = admin
        self.login = login
        self.bodies: list[dict[str, Any]] = []

    async def post_read(self, access: str, body: dict[str, Any]) -> Answer:
        self.bodies.append(body)
        token = secrets.token_hex(8)
        deliver = f"deliver.person.{self.login}.thread.{token}"
        home = body["home"]
        if "thread" in body:
            _h, root = threads.parse_post_id(body["thread"]) or (home, 0)
            start = body.get("start") or root
            filters = [f"bus.ch.{home}.>", f"bus.hu.{home}.>"]
        elif "agent" in body:
            start, filters = 1, [f"bus.ch.{home}.{body['agent']}"]
        else:
            start = min(threads.parse_post_id(i)[1] for i in body["ids"])
            filters = [f"bus.ch.{home}.>", f"bus.hu.{home}.>"]
        config: dict[str, Any] = {
            "name": f"read-{token}", "ack_policy": "none",
            "deliver_policy": "by_start_sequence", "opt_start_seq": start,
            "deliver_subject": deliver, "filter_subjects": filters,
            "inactive_threshold": 30 * 1_000_000_000}
        reply = await self.admin.request(f"$JS.API.CONSUMER.CREATE.BUS.read-{token}",
                                         json.dumps({"stream_name": "BUS",
                                                     "config": config}).encode(), timeout=5.0)
        doc = json.loads(reply.data)
        assert not doc.get("error"), reply.data
        return Answer(200, {"v": 1, "read": token, "deliver": deliver,
                           "pending": doc["num_pending"]})


async def bus_posts(admin: Any, home: str, agent: str, count: int,
                    root_of: Any = None, text: str = "a post") -> None:
    """`count` posts of one agent on BUS, their sequence the stream's own, settled:
    a publish's flush returns before JetStream has stored every message, and a read
    that starts against a half-stored stream would see the stream's end come and go."""
    for seq in range(1, count + 1):
        body: dict[str, Any] = {"v": 1, "kind": "post", "text": f"{text} {seq}"}
        if root_of is not None and seq > root_of:
            body["root"] = root_of
        await admin.publish(f"bus.ch.{home}.{agent}", json.dumps(body).encode())
    await admin.flush()
    for _ in range(200):
        info = json.loads((await admin.request("$JS.API.STREAM.INFO.BUS", b"",
                                                timeout=5.0)).data)
        if info["state"]["messages"] == count:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the stream did not hold the posts")


@live.pytestmark
async def test_nothing_pending_is_over_before_it_ran(rig: Any) -> None:
    """The consumer holds nothing at or after the root (its answer's `pending` is 0): the
    read is over before it ran — the thread answers 404 at once, no delivery waited for."""
    admin, r = rig["admin"], rig["good"]
    await live.make_consumers(admin, r)
    await live.publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await live.until(lambda: r.anchor == "dion", what="the own record")
    reply = await admin.request("$JS.API.STREAM.CREATE.BUS", json.dumps(BUS_STREAM).encode(),
                               timeout=5.0)
    assert not json.loads(reply.data).get("error"), reply.data
    await bus_posts(admin, "dev", "agent-a", 3)                  # sequences 1 to 3
    reads = threads.Reads(SimpleNamespace(bus_subject="bus"),
                         ServiceDirectory(admin, r.login), r, "sub-x")
    before = time.monotonic()
    answer = await reads.thread("t", "n1:dev:5", None)            # past the stream's end
    assert answer.status == 404 and time.monotonic() - before < 5.0


@live.pytestmark
async def test_a_read_that_runs_out_of_time_answers_no_complete_page(
        monkeypatch: Any, rig: Any) -> None:
    """A read whose time runs out without its end (a stream of twenty thousand posts
    against a wait of fifty milliseconds): a thread that holds posts answers its page
    early with a cursor (ADR-015 point 4), never 503; the latest list answers 503, for
    ten older posts would look like the latest and be wrong."""
    admin, r = rig["admin"], rig["good"]
    await live.make_consumers(admin, r)
    await live.publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await live.until(lambda: r.anchor == "dion", what="the own record")
    reply = await admin.request("$JS.API.STREAM.CREATE.BUS", json.dumps(BUS_STREAM).encode(),
                               timeout=5.0)
    assert not json.loads(reply.data).get("error"), reply.data
    await bus_posts(admin, "dev", "agent-a", 20000, root_of=1)
    monkeypatch.setattr(threads, "READ_WAIT_SEC", 0.05)
    reads = threads.Reads(SimpleNamespace(bus_subject="bus"),
                          ServiceDirectory(admin, r.login), r, "sub-x")
    answer = await reads.thread("t", "n1:dev:1", None)
    assert answer.status == 200 and answer.doc["posts"] and len(answer.doc["posts"]) < 20000
    answer = await reads.latest("t", "dev", "agent-a")
    assert answer.status == 503


@live.pytestmark
async def test_the_latest_list_reaches_the_streams_end(rig: Any) -> None:
    """The latest read ends only at the stream's end: an agent with more posts than a
    page's bound still shows its true last ten, not the ones the bound stopped at."""
    admin, r = rig["admin"], rig["good"]
    await live.make_consumers(admin, r)
    await live.publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await live.until(lambda: r.anchor == "dion", what="the own record")
    reply = await admin.request("$JS.API.STREAM.CREATE.BUS", json.dumps(BUS_STREAM).encode(),
                               timeout=5.0)
    assert not json.loads(reply.data).get("error"), reply.data
    await bus_posts(admin, "dev", "agent-a", threads.PAGE_SCANNED + 500)
    reads = threads.Reads(SimpleNamespace(bus_subject="bus"),
                          ServiceDirectory(admin, r.login), r, "sub-x")
    answer = await reads.latest("t", "dev", "agent-a")
    assert answer.status == 200
    last = threads.PAGE_SCANNED + 500
    assert [p["id"] for p in answer.doc["posts"]] == [f"n1:dev:{s}" for s in
                                                      range(last - 9, last + 1)]


@live.pytestmark
async def test_the_ids_are_re_read_across_a_busy_home(rig: Any) -> None:
    """Ids far apart in a busy home: the first read ends at its bound with the later id
    missing, and the read is made again for it alone — both ids found, two reads."""
    admin, r = rig["admin"], rig["good"]
    await live.make_consumers(admin, r)
    await live.publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await live.until(lambda: r.anchor == "dion", what="the own record")
    reply = await admin.request("$JS.API.STREAM.CREATE.BUS", json.dumps(BUS_STREAM).encode(),
                               timeout=5.0)
    assert not json.loads(reply.data).get("error"), reply.data
    await bus_posts(admin, "dev", "agent-a", 3000)
    directory = ServiceDirectory(admin, r.login)
    reads = threads.Reads(SimpleNamespace(bus_subject="bus"), directory, r, "sub-x")
    answer = await reads.ask_ids("t", ["n1:dev:3", "n1:dev:3000"])
    assert answer.status == 200 and answer.doc["locked"] == []
    assert [p["id"] for p in answer.doc["posts"]] == ["n1:dev:3", "n1:dev:3000"]
    assert [body["ids"] for body in directory.bodies] == [
        ["n1:dev:3", "n1:dev:3000"], ["n1:dev:3000"]]


rig = live.rig
