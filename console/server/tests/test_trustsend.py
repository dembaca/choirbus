"""A person's signed object over the trust carrier (RT-6.52 step 6, ADR-024, #817 slice 5):
the request's decoder, the carrier subject, the per-person bound and the route
`POST /v1/trust/send` with its checks. A signed envelope is never read here; one without a signature
is (RT-6.64)."""
from __future__ import annotations

import asyncio
import json
import time
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from choirbus import signedobj
from console_server import answers, auth, config, homes, trustsend
from console_server.app import Console
from console_server.nats_read import View

SITE = "http://127.0.0.1:8747"
ENVELOPE = '{"exp":1800000600,"iat":1800000000,"kind":"owner-key"}'


def body(**over: Any) -> dict[str, Any]:
    return {"home": "dev", "envelope": ENVELOPE, **over}


def decode(doc: Any) -> trustsend.Request:
    return trustsend.decode_request(doc if isinstance(doc, bytes) else json.dumps(doc).encode())


# --- the request ----------------------------------------------------------------------------

def test_the_request_is_strict() -> None:
    r = decode(body())
    assert (r.home, r.envelope) == ("dev", ENVELOPE.encode())
    assert not hasattr(r, "side")
    for bad in (b"[]", b"{", b'{"home":"dev","home":"x","envelope":"x"}',
                json.dumps({"home": "dev"}).encode(),
                json.dumps({**body(), "extra": 1}).encode(),
                # the side of 0.120.0 to 0.122.0 (an invited person's `in`, the owner's `owner`) is no key
                json.dumps(body(side="in")).encode(), json.dumps(body(side="owner")).encode(),
                json.dumps(body(home="Dev")).encode(), json.dumps(body(home="a.b")).encode(),
                json.dumps(body(home="")).encode(), json.dumps(body(home=1)).encode(),
                json.dumps(body(envelope="")).encode(),
                json.dumps(body(envelope=1)).encode(), b'{"home":"dev","envelope":"\\ud800"}'):
        with pytest.raises(trustsend.BadRequest):
            trustsend.decode_request(bad)


def test_the_envelope_is_at_most_8_kib_of_utf_8() -> None:
    assert len(decode(body(envelope="x" * 8192)).envelope) == 8192
    with pytest.raises(trustsend.TooLarge):
        decode(body(envelope="x" * 8193))
    # two bytes a character: the limit is on the bytes, not the characters
    with pytest.raises(trustsend.TooLarge):
        decode(body(envelope="é" * 4097))
    with pytest.raises(trustsend.TooLarge):
        trustsend.decode_request(b" " * (trustsend.REQUEST_MAX + 1))


def test_the_subject_is_the_trust_prefix_the_home_and_the_logins_anchor() -> None:
    assert trustsend.subject("trust", decode(body()), "hu-dion") == "trust.dev.hu-dion"
    # a home may be called `in`: its subject has three tokens, never an invited person's four of old
    assert trustsend.subject("trust", decode(body(home="in")), "hu-dion") == "trust.in.hu-dion"
    assert trustsend.subject("lab", decode(body()), "x") == "lab.dev.x"


def test_sixty_sends_a_minute_per_person() -> None:
    b = trustsend.Bounds()
    assert all(b.take("a", now=i / 10) for i in range(60))
    assert not b.take("a", now=12.0)
    assert b.take("b", now=12.0)                      # another person
    assert b.take("a", now=61.0)                      # the window moved on
    for i in range(trustsend.PEOPLE_MAX + 5):         # a flood of people clears, never grows
        b.take(f"p{i}", now=100.0)
    assert len(b._times) <= trustsend.PEOPLE_MAX


def test_the_trust_prefix_is_a_plain_token_of_its_own() -> None:
    assert config.Settings(public_url=SITE, login_off=True).trust_subject == "trust"
    for bad in ("a.b", "", "bus", "presence", "stats", "deliver", "notice"):
        with pytest.raises(config.ConfigError, match="CB_CONSOLE_TRUST_SUBJECT"):
            config._check_subjects(config.Settings(public_url=SITE, login_off=True, trust_subject=bad))


# --- the route ------------------------------------------------------------------------------

class Reader:
    def __init__(self) -> None:
        self.sent: list[trustsend.Request] = []
        self.out = "sent"
        self.anchor = "hu-dion"

    async def trust_send(self, r: trustsend.Request) -> str:
        if self.out == "sent":
            self.sent.append(r)
        return self.out


@pytest.fixture
async def console() -> Console:
    c = Console(config.Settings(public_url=SITE, login_off=True, nats_url=""))
    await c.start()
    try:
        yield c
    finally:
        await c.stop()


async def post(console: Console, doc: bytes | dict[str, Any], *, origin: str | None = SITE,
               site: str | None = "same-origin", ctype: str = "application/json",
               method: str = "POST") -> tuple[int, dict[str, Any]]:
    raw = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    reader, writer = await asyncio.open_connection("127.0.0.1", console._http.bound_port)
    head = f"{method} /v1/trust/send HTTP/1.1\r\nHost: x\r\nContent-Type: {ctype}\r\n"
    head += f"Content-Length: {len(raw)}\r\n" if method == "POST" else ""
    head += f"Origin: {origin}\r\n" if origin else ""
    head += f"Sec-Fetch-Site: {site}\r\n" if site else ""
    writer.write(head.encode() + b"\r\n" + (raw if method == "POST" else b""))
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    top, _sep, rest = data.partition(b"\r\n\r\n")
    try:
        return int(top.split()[1]), (json.loads(rest) if rest else {})
    except ValueError:
        return int(top.split()[1]), {"text": rest.decode()}


def wired(console: Console, monkeypatch: pytest.MonkeyPatch) -> tuple[View, Reader]:
    view = View("presence")
    reader = Reader()
    view.reader = reader  # type: ignore[assignment]
    monkeypatch.setattr(console, "_view", lambda token: view)
    return view, reader


async def test_the_route_refuses_before_it_publishes(console, monkeypatch) -> None:
    """GET 405; no or another Origin or cross-site 403; not JSON 415; too large 413; a body off
    the rules 400; a login older than 10 minutes 403 `login_stale` with the path of a fresh
    one. Nothing is published."""
    _view, reader = wired(console, monkeypatch)
    assert (await post(console, body(), method="GET"))[0] == 405
    assert (await post(console, body(), origin=None))[0] == 403
    assert (await post(console, body(), origin="https://evil.example"))[0] == 403
    assert (await post(console, body(), site="cross-site"))[0] == 403
    assert (await post(console, body(), ctype="text/plain"))[0] == 415
    assert (await post(console, body(envelope="x" * 9000)))[0] == 413
    assert (await post(console, b"x" * (trustsend.REQUEST_MAX + 1)))[0] == 413
    status, doc = await post(console, {"home": "dev"})
    assert status == 400 and doc["state"] == "body"
    stale = auth.Operator(operator=True, username="dion", display="Dion", groups=(), sub="s-1",
                          auth_time=time.time() - 601)
    monkeypatch.setattr(console, "_operator", lambda headers: stale)
    status, doc = await post(console, body())
    assert status == 403 and doc == {"state": "login_stale", "login": "/login?fresh=1"}
    assert reader.sent == []


async def test_the_route_needs_a_session(console, monkeypatch) -> None:
    wired(console, monkeypatch)
    monkeypatch.setattr(console, "_operator", lambda headers: None)
    assert (await post(console, body()))[0] == 401


async def test_the_route_publishes_the_envelope_as_it_came_and_says_only_sent(
        console, monkeypatch, caplog) -> None:
    _view, reader = wired(console, monkeypatch)
    caplog.set_level("INFO")
    status, doc = await post(console, body())
    assert (status, doc) == (200, {"sent": True})
    (req,) = reader.sent
    assert (req.home, req.envelope) == ("dev", ENVELOPE.encode())
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "home dev by hu-dion: sent" in text and "owner-key" not in text


async def test_a_refusal_by_nats_is_refused_or_login_stale_and_no_connection_503_never_sent(
        console, monkeypatch) -> None:
    _view, reader = wired(console, monkeypatch)
    reader.out = "refused"
    # within the login's window: a real missing right, a new login would not help
    assert await post(console, body()) == (403, {"state": "refused"})
    # the window ran out between the check and the refusal: a fresh login settles it
    calls = iter([True, False])
    with monkeypatch.context() as ctx:
        ctx.setattr(answers, "login_fresh", lambda auth_time, now=None: next(calls, False))
        assert await post(console, body()) == (
            403, {"state": "login_stale", "login": "/login?fresh=1"})
    reader.out = "unavailable"
    assert await post(console, body()) == (503, {"state": "unavailable"})
    assert reader.sent == []


async def test_a_home_without_an_agent_of_the_person_is_sent_to_like_any_other(console, monkeypatch) -> None:
    """#1902 (RT-6.52 step 10c): the route asks for no agent in the home. An operator's reader
    publishes for any home, a person outside the operators for a home the login service lists as
    theirs or as one they belong to; NATS decides, and its refusal (a login service before
    0.134.0, a halted home, one beyond the bound) is 403 `refused`, never `sent`."""
    console.directory = None              # no list of the person's agents can be asked for
    _view, reader = wired(console, monkeypatch)
    assert await post(console, body(home="lab")) == (200, {"sent": True})
    assert [r.home for r in reader.sent] == ["lab"]
    reader.out = "refused"
    assert await post(console, body(home="lab")) == (403, {"state": "refused"})
    _view, sender = outsider(console, monkeypatch)
    assert await post(console, body(home="web")) == (200, {"sent": True})   # a member of web, no agent there
    assert [c[1].home for c in sender.calls] == ["web"]
    sender.out = "refused"
    assert await post(console, body(home="web")) == (403, {"state": "refused"})


async def test_two_signatures_to_16_homes_go_through_and_the_61st_send_is_refused(
        console, monkeypatch) -> None:
    """RT-6.52 step 10c, #1602: a signature is one send per home, sixty a minute per person."""
    _view, reader = wired(console, monkeypatch)
    for _signature in range(2):
        for home in range(16):
            assert (await post(console, body(home=f"home-{home}")))[0] == 200
    for _ in range(60 - 2 * 16):
        assert (await post(console, body()))[0] == 200
    assert await post(console, body()) == (429, {"state": "rate"})
    assert len(reader.sent) == 60


class Sender:
    """The send-only side of a session (`SendOnly`): what the route handed it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, trustsend.Request, str]] = []
        self.out = "sent"

    async def send(self, access: str, req: trustsend.Request, anchor: str) -> str:
        self.calls.append((access, req, anchor))
        return self.out


def outsider(console: Console, monkeypatch: pytest.MonkeyPatch, anchor: str | None = "hu-dion"
             ) -> tuple[View, Sender]:
    """A person outside the operators group: no reader, a sender, and the anchor the login service
    answered (RT-6.52 step 10a)."""
    view = View("presence")
    sender = Sender()
    view.sender = sender  # type: ignore[assignment]
    view.sender_anchor = anchor
    view.sender_homes = (frozenset({"dev"}), frozenset({"dev", "web"}))     # owns dev, member of dev and web
    view.directory_read_at = time.monotonic()
    person = auth.Operator(operator=False, username="dion", display="Dion", groups=(), sub="s-1",
                           auth_time=time.time())
    monkeypatch.setattr(console, "_operator", lambda headers: person)
    monkeypatch.setattr(console, "_view", lambda token: view)

    async def as_person(headers: dict[str, str]) -> tuple[auth.Operator, str]:
        return person, "access-1"

    monkeypatch.setattr(console, "_as_person", as_person)
    return view, sender


async def test_a_person_outside_the_operators_sends_with_their_own_connection_and_anchor(
        console, monkeypatch) -> None:
    """RT-6.52 step 10a: no 403 `not_operator` any more; the login's access token and the anchor of
    the login service's own answer go to the sender, never the browser's."""
    _view, sender = outsider(console, monkeypatch)
    assert await post(console, body()) == (200, {"sent": True})
    ((access, req, anchor),) = sender.calls
    assert (access, req.home, anchor) == ("access-1", "dev", "hu-dion")
    assert (await post(console, body(side="in")))[0] == 400     # an invited person's side: no such body
    assert len(sender.calls) == 1
    sender.out = "refused"
    assert await post(console, body()) == (403, {"state": "refused"})
    sender.out = "unavailable"
    assert await post(console, body()) == (503, {"state": "unavailable"})


async def test_a_person_outside_the_operators_without_an_anchor_sends_nothing(
        console, monkeypatch) -> None:
    _view, sender = outsider(console, monkeypatch, anchor=None)

    async def none(view: View, access: str) -> None:
        return None

    monkeypatch.setattr(console, "_read_directory", none)
    assert await post(console, body()) == (503, {"state": "unavailable"})
    assert sender.calls == []


async def test_the_other_checks_come_before_a_send_for_a_person_outside_the_operators(
        console, monkeypatch) -> None:
    _view, sender = outsider(console, monkeypatch)
    assert (await post(console, body(), ctype="text/plain"))[0] == 415
    assert (await post(console, body(), origin="https://evil.example"))[0] == 403
    assert (await post(console, body(envelope="x" * 9000)))[0] == 413
    for _ in range(60):
        assert (await post(console, body()))[0] == 200
    assert (await post(console, body()))[0] == 429
    assert len(sender.calls) == 60


def test_only_the_login_services_anchor_and_homes_are_kept_and_never_a_readers() -> None:
    from console_server.homes import Answer

    def kept(doc: Any, status: int = 200, reader: bool = False) -> View:
        view = View("presence")
        if reader:
            view.reader = object()  # type: ignore[assignment]
        Console._keep_directory(view, Answer(status, doc))
        return view

    ok = kept({"anchor": "first~last", "owned": [{"name": "dev"}], "member": [{"name": "web"}, {"x": 1}]})
    assert ok.sender_anchor == "first~last" and ok.sender_homes == (frozenset({"dev"}), frozenset({"web"}))
    for bad in ({}, {"anchor": ""}, {"anchor": "-"}, {"anchor": "A"}, {"anchor": "a.b"},
                {"anchor": 1}, {"anchor": "x" * 65}):
        assert kept(bad).sender_anchor is None
    assert kept([]).sender_homes is None
    # a refusal clears what an earlier 200 listed: the homes are the login service's current word only
    view = kept({"anchor": "hu-dion", "owned": [{"name": "dev"}]})
    Console._keep_directory(view, Answer(403, {"error": "no"}))
    assert view.sender_homes is None and view.sender_anchor == "hu-dion"
    assert kept({"anchor": "hu-dion"}, status=403).sender_anchor is None
    assert kept({"anchor": "hu-dion"}, reader=True).sender_anchor is None


async def test_a_send_for_a_home_not_listed_is_refused_before_any_connection(console, monkeypatch) -> None:
    """The review of #985 and #987: a person with no right must not make the login service refuse (and charge)
    the console's address: nothing is sent for a home the login service did not list, and the list is read
    again at most once a minute before a home is called unknown."""
    from console_server.homes import Answer
    view, sender = outsider(console, monkeypatch)
    asked: list[str] = []

    class Directory:
        async def list(self, access: str) -> Answer:
            asked.append(access)
            return Answer(200, {"anchor": "hu-dion", "owned": [{"name": "dev"}], "member": [{"name": "web"}, {"name": "new"}]})

    console.directory = Directory()
    assert await post(console, body(home="other")) == (403, {"state": "refused"})
    assert sender.calls == [] and asked == []                                  # read a moment ago: not again
    # a home they belong to: their agents may run there, and the login service grants the subject
    # only if one does (this list is the console's coarse filter, not the right)
    assert (await post(console, body(home="web")))[0] == 200
    assert (await post(console, body(home="dev")))[0] == 200
    view.directory_read_at = time.monotonic() - 61
    assert (await post(console, body(home="new")))[0] == 200                   # joined since: read again
    assert asked == ["access-1"] and len(sender.calls) == 3
    assert await post(console, body(home="other")) == (403, {"state": "refused"})
    assert asked == ["access-1"]                                               # once a minute, not on each try
    # the login service stops answering (or refuses): the homes it listed are gone, nothing is sent
    class Down:
        async def list(self, access: str) -> Answer:
            from console_server import homes as h
            raise h.Unreachable("down")

    console.directory = Down()
    view.directory_read_at = time.monotonic() - 61
    assert await post(console, body(home="dev")) == (503, {"state": "unavailable"})  # silence, not "no right"
    assert view.sender_homes is None and len(sender.calls) == 3


# --- SendOnly: one connection a signature -----------------------------------------------------------

class Conn:
    def __init__(self, deny: bool = False) -> None:
        self.published: list[tuple[str, bytes]] = []
        self.is_closed = False
        self.pending_data_size = 0
        self.deny = deny
        self.on_error: Any = None

    async def publish(self, subject: str, payload: bytes = b"") -> None:
        self.published.append((subject, payload))
        if self.deny and self.on_error is not None:
            self.on_error(f'nats: permissions violation for publish to "{subject}"')

    async def flush(self, *a: Any, **k: Any) -> None:
        return None

    async def close(self) -> None:
        self.is_closed = True


def sender_with(outcomes: list[Any]) -> tuple[Any, list[Conn], list[str]]:
    from console_server.nats_read import SendOnly
    s = SendOnly(config.Settings(public_url=SITE, login_off=True, nats_url="nats://x:4"))
    conns: list[Conn] = []
    tokens: list[str] = []

    async def dial(access: str, lost: Any) -> Conn:
        tokens.append(access)
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        out.on_error = s._note_error
        conns.append(out)
        return out

    s.dial = dial  # type: ignore[method-assign]
    return s, conns, tokens


async def closed(conn: Conn) -> None:
    for _ in range(100):
        if conn.is_closed:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the connection stayed open")


async def test_the_homes_of_one_signature_share_one_connection_of_the_logins_token() -> None:
    s, conns, tokens = sender_with([Conn()])
    homes = [f"home{i}" for i in range(9)]
    for i, home in enumerate(homes):
        assert await s.send(f"tok-{i}", decode(body(home=home)), "hu-dion") == "sent"
    assert tokens == ["tok-0"]
    assert [subject for subject, _ in conns[0].published] == [f"trust.{h}.hu-dion" for h in homes]
    assert not conns[0].is_closed
    s.wipe()                                                  # logout and session end
    await closed(conns[0])


@pytest.mark.parametrize("limit", ["SEND_IDLE_SEC", "SEND_CONN_MAX_SEC"])
async def test_the_connection_closes_when_idle_and_is_never_used_past_its_age(monkeypatch, limit) -> None:
    from console_server import nats_read
    monkeypatch.setattr(nats_read, limit, 0.05)
    s, conns, tokens = sender_with([Conn(), Conn()])
    assert await s.send("tok-a", decode(body()), "hu-dion") == "sent"
    await closed(conns[0])                                    # by itself, no further send
    assert await s.send("tok-b", decode(body()), "hu-dion") == "sent"
    assert tokens == ["tok-a", "tok-b"] and len(conns[0].published) == 1


async def test_a_kept_connection_that_is_gone_is_replaced_once() -> None:
    s, conns, tokens = sender_with([Conn(), Conn()])
    assert await s.send("t", decode(body()), "hu-dion") == "sent"
    conns[0].is_closed = True
    assert await s.send("t", decode(body()), "hu-dion") == "sent"
    assert len(tokens) == 2 and len(conns[1].published) == 1


async def test_a_publish_that_fails_on_a_kept_connection_goes_out_again_on_a_new_one_once() -> None:
    class Dead(Conn):
        fail = False

        async def flush(self, *a: Any, **k: Any) -> None:
            if self.fail:
                raise OSError("gone")

    first, second = Dead(), Dead()
    second.fail = True
    s, conns, tokens = sender_with([first, second])
    assert await s.send("t", decode(body()), "hu-dion") == "sent"
    first.fail = True
    assert await s.send("t", decode(body()), "hu-dion") == "unavailable"     # the new one failed too
    assert len(tokens) == 2 and len(second.published) == 1
    await closed(first)
    await closed(second)


async def send_home(sender: Any, home: str) -> str:
    return await sender.send("t", decode(body(home=home)), "hu-dion")


class Some(Conn):
    """Refuses the publishes to `homes` alone."""

    def __init__(self, *homes: str) -> None:
        super().__init__()
        self.homes = homes

    async def publish(self, subject: str, payload: bytes = b"") -> None:
        self.deny = subject.split(".")[1] in self.homes
        await super().publish(subject, payload)


async def test_a_home_refused_on_a_kept_connection_gets_one_new_connect_and_the_rest_none() -> None:
    s, conns, tokens = sender_with([Some("new", "x", "y"), Some("x", "y")])
    send = partial(send_home, s)
    assert await send("dev") == "sent"
    assert await send("new") == "sent"                        # joined after the first connect
    await closed(conns[0])
    assert [await send(h) for h in ("x", "y", "dev")] == ["refused", "refused", "sent"]
    assert len(tokens) == 2 and not conns[1].is_closed        # no credential for each home without a right
    s.wipe()


async def test_a_refusal_on_a_fresh_connection_stays_and_one_after_it_reconnects_once() -> None:
    s, conns, tokens = sender_with([Some("x"), Some("x")])
    send = partial(send_home, s)
    assert await send("x") == "refused" and len(tokens) == 1
    assert await send("x") == "refused" and len(tokens) == 2
    assert await send("x") == "refused" and len(tokens) == 2
    s.wipe()


async def test_a_new_connect_that_is_refused_keeps_the_connection_that_works() -> None:
    s, conns, tokens = sender_with([Some("x"), Exception("nats: 'Authorization Violation'")])
    send = partial(send_home, s)
    assert [await send(h) for h in ("dev", "x", "dev")] == ["sent", "refused", "sent"]
    assert len(tokens) == 2 and not conns[0].is_closed
    s.wipe()


async def test_a_late_refusal_of_an_earlier_send_is_not_the_next_ones() -> None:
    s, conns, _t = sender_with([Conn()])
    assert await s.send("t", decode(body(home="a")), "hu-dion") == "sent"
    s._note_error('nats: permissions violation for publish to "trust.a.hu-dion"', conns[0])
    assert await s.send("t", decode(body(home="b")), "hu-dion") == "sent"
    s.wipe()


async def test_a_refusal_that_names_no_subject_ends_the_connection() -> None:
    class Unclear(Conn):
        async def publish(self, subject: str, payload: bytes = b"") -> None:
            self.published.append((subject, payload))
            self.on_error("nats: permissions violation for publish")

    s, conns, tokens = sender_with([Unclear(), Conn()])
    assert await s.send("t", decode(body()), "hu-dion") == "unavailable"
    await closed(conns[0])
    assert await s.send("t", decode(body()), "hu-dion") == "sent" and len(tokens) == 2
    s.wipe()


async def test_a_refused_connect_or_publish_is_refused_and_a_dead_bus_unavailable() -> None:
    req = decode(body())
    s, _c, _t = sender_with([Exception("nats: 'Authorization Violation'")])
    assert await s.send("t", req, "hu-dion") == "refused"        # the login service said no
    s, conns, _t = sender_with([Conn(deny=True)])
    assert await s.send("t", req, "hu-dion") == "refused" and len(conns) == 1
    s.wipe()
    s, _c, _t = sender_with([OSError("connection refused")])
    assert await s.send("t", req, "hu-dion") == "unavailable"


async def test_a_session_has_one_key_which_the_wipe_takes_away() -> None:
    s, _c, _t = sender_with([Conn()])
    other, _c2, _t2 = sender_with([])
    assert s.public_key != other.public_key
    s.wipe()
    assert await s.send("t", decode(body()), "hu-dion") == "unavailable"


def test_a_close_outside_the_loop_still_erases_key_and_tokens(monkeypatch) -> None:
    from console_server import nats_read
    monkeypatch.setattr(nats_read, "SEND_IDLE_SEC", 0.05)
    s, conns, _t = sender_with([Conn()])
    dropped: list[bool] = []

    class Keys:
        def drop(self) -> None:
            dropped.append(True)

    view = View("presence")
    view.sender, view.keys = s, Keys()
    with asyncio.Runner() as runner:
        assert runner.run(s.send("t", decode(body()), "hu-dion")) == "sent"
        view.close()                                          # no running loop
        assert s._key is None and dropped == [True] and view.keys is None
        runner.run(closed(conns[0]))                          # the idle timer still closes it


async def test_a_full_8_kib_envelope_passes_the_real_server_and_one_above_is_413(
        console, monkeypatch) -> None:
    """The listener's own 4 KiB cap for a POST gives way to this path's (httpd.post_limits):
    the biggest legal request, the envelope's escapes included, reaches the handler."""
    _view, reader = wired(console, monkeypatch)
    big = "\n" * 4096 + "x" * 4096      # 8192 bytes, 4096 of them escaped to two in the JSON
    status, doc = await post(console, body(envelope=big))
    assert (status, doc) == (200, {"sent": True}) and len(reader.sent[0].envelope) == 8192
    assert (await post(console, body(envelope="x" * 8193)))[0] == 413
    assert (await post(console, b" " * (trustsend.REQUEST_MAX + 1)))[0] == 413


async def _answer(doc: Any) -> Any:
    from console_server.homes import Answer
    _asked.append(1)
    return Answer(200, doc)


_asked: list[int] = []


async def test_me_learns_the_anchor_of_a_person_outside_the_operators_once(console) -> None:
    """`/v1/me` for such a person asks the login service once per session; an operator's anchor is the
    reader's, so nothing is asked for them."""
    from console_server.homes import Answer
    asked: list[str] = []

    class Directory:
        async def list(self, access: str) -> Answer:
            asked.append(access)
            return Answer(200, {"anchor": "first~last", "owned": []})

    class Keys:
        async def access(self) -> str:
            return "access-1"

    console.directory = Directory()
    view = View("presence")
    view.keys = Keys()
    person = auth.Operator(operator=False, username="dion", display="Dion", groups=(), sub="s-1")
    await console._learn_anchor_of(person, view)
    await console._learn_anchor_of(person, view)
    assert view.anchor() == "first~last" and asked == ["access-1"]
    # a miss (no anchor yet) is asked again after a minute, not on every `/v1/me`
    silent = View("presence")
    silent.keys = Keys()
    console.directory = type("D", (), {"list": staticmethod(lambda access: _answer({}))})()
    await console._learn_anchor_of(person, silent)
    await console._learn_anchor_of(person, silent)
    assert silent.anchor() is None and len(_asked) == 1
    other = View("presence")
    other.keys = Keys()
    await console._learn_anchor_of(auth.Operator(operator=True, username="a", display="A", groups=(), sub="s-2"), other)
    assert other.anchor() is None and asked == ["access-1"]


async def test_a_members_objects_go_over_the_send_only_key_not_her_reader(console, monkeypatch) -> None:
    """ADR-035: a member's session holds a reader too, which publishes her "Seen" alone; her trust
    objects still go over the send-only key, with the directory's homes checked first."""
    view, sender = outsider(console, monkeypatch)

    class MemberReader:
        member = True
        anchor = None

        async def trust_send(self, req: Any) -> str:
            raise AssertionError("a member's reader sends no trust object")
    view.reader = MemberReader()  # type: ignore[assignment]
    assert await post(console, body()) == (200, {"sent": True})
    assert len(sender.calls) == 1 and sender.calls[0][2] == "hu-dion"
    assert view.anchor() == "hu-dion"          # her record not there yet: the directory's word


# --- without a signature (RT-6.64 step 1a) -----------------------------------------------------------

NO_KEYS: dict[str, Any] = {"rp_id": "", "origin": "", "keys": [], "removed": []}
A_KEY = {"credential_id": "b2xk", "alg": "ES256", "public_key": "cHVi", "label": "laptop", "added": 1}
PROOFS = {"assertion": {"authenticator_data": "AA", "client_data_json": "AA", "signature": "AA"}}
OBJECTS: dict[str, dict[str, Any]] = {
    "follow": {"home": "dev", "persons": ["bob"], "owner": "named", "sandboxed": "yes", "repo": "", "hosts": []},
    "foreign-requests": {"default": "approved", "homes": []},
    "chat-approvals": {"default": "none", "homes": []},
}


def record(kind: str, proofs: Any = None, **over: Any) -> str:
    """The envelope of the signer hu-dion's setting, without a signature unless `proofs` or `over` say otherwise."""
    at = int(time.time())
    obj = {"v": 1, "kind": kind, "signer": "hu-dion", "signer_key": "", "iat": at, "exp": at + 600,
           "until": at + 86400, "nonce": "AAECAwQFBgcICQoLDA0ODw", **OBJECTS[kind], **over}
    return signedobj.canonical({"v": 1, "kind": "envelope", "object": signedobj.b64u(signedobj.canonical(obj)),
                                "proofs": proofs or {}}).decode()


class KeyList:
    """The login service's key list of the person: an answer, or none."""

    def __init__(self, doc: Any, status: int = 200) -> None:
        self.doc, self.status, self.asked = doc, status, 0

    async def keys_list(self, access: str) -> homes.Answer:
        assert access == "access-1"
        self.asked += 1
        if self.doc is None:
            raise homes.Unreachable("down")
        return homes.Answer(self.status, self.doc)


def never_had_a_key(console: Console, monkeypatch: pytest.MonkeyPatch, doc: Any = NO_KEYS,
                    status: int = 200) -> tuple[Sender, KeyList]:
    _view, sender = outsider(console, monkeypatch)
    listed = KeyList(doc, status)
    console.directory = listed  # type: ignore[assignment]
    return sender, listed


@pytest.mark.parametrize("kind", ["follow", "foreign-requests"])
async def test_the_two_settings_go_out_unsigned_for_a_person_who_never_had_a_passkey(
        console, monkeypatch, kind: str) -> None:
    sender, listed = never_had_a_key(console, monkeypatch)
    envelope = record(kind)
    assert await post(console, body(envelope=envelope)) == (200, {"sent": True})
    ((_access, req, anchor),) = sender.calls
    assert (req.envelope, anchor) == (envelope.encode(), "hu-dion")       # as it came
    assert (await post(console, body(envelope=envelope)))[0] == 200 and listed.asked == 2  # asked for each send


async def test_an_operators_reader_sends_an_unsigned_setting_by_the_same_rules(console, monkeypatch) -> None:
    _view, reader = wired(console, monkeypatch)
    person = auth.Operator(operator=True, username="dion", display="Dion", groups=(), sub="s-1", auth_time=time.time())

    async def as_person(headers: dict[str, str]) -> tuple[auth.Operator, str]:
        return person, "access-1"

    monkeypatch.setattr(console, "_as_person", as_person)
    console.directory = KeyList(NO_KEYS)  # type: ignore[assignment]
    assert (await post(console, body(envelope=record("follow"))))[0] == 200
    console.directory = KeyList({**NO_KEYS, "keys": [A_KEY]})  # type: ignore[assignment]
    assert await post(console, body(envelope=record("follow"))) == (403, {"state": "passkey"})
    assert len(reader.sent) == 1


@pytest.mark.parametrize("what,envelope", [
    ("another kind", record("chat-approvals")),
    ("proofs and the empty key", record("follow", PROOFS)),
    ("an empty assertion and the empty key", record("foreign-requests", {"assertion": {}})),
    ("a key and empty proofs", record("follow", signer_key="b2xk")),
    ("a key and empty proofs, another kind", record("chat-approvals", signer_key="b2xk")),
    ("a field more", record("follow", approves="yes")),
    ("a term over 90 days", record("follow", until=int(time.time()) + 91 * 86400)),
])
async def test_any_other_envelope_that_lacks_a_signature_is_refused_with_the_reason(
        console, monkeypatch, what: str, envelope: str) -> None:
    sender, _listed = never_had_a_key(console, monkeypatch)
    status, doc = await post(console, body(envelope=envelope))
    assert (status, doc["state"]) == (400, "body"), what
    assert doc["why"].startswith("envelope: unsigned, and refused: ")
    assert sender.calls == []


@pytest.mark.parametrize("listed,said", [
    (({**NO_KEYS, "keys": [A_KEY]}, 200), (403, "passkey")),
    (({**NO_KEYS, "removed": [{"credential_id": "b2xk", "at": 1}]}, 200), (403, "passkey")),
    (({"keys": []}, 200), (403, "passkey")),
    ((None, 200), (503, "keys_unread")),
    ((NO_KEYS, 403), (503, "keys_unread")),
], ids=["a key", "a removed key", "no word on removed ones", "no list", "a refusal"])
async def test_an_unsigned_setting_needs_a_list_that_says_never(
        console, monkeypatch, listed: tuple[Any, int], said: tuple[int, str]) -> None:
    sender, _listed = never_had_a_key(console, monkeypatch, *listed)
    for kind in ("follow", "foreign-requests"):
        got = await post(console, body(envelope=record(kind)))
        assert got == (said[0], {"state": said[1]})
    assert sender.calls == []


async def test_an_unsigned_setting_is_the_persons_own_after_a_fresh_login(console, monkeypatch) -> None:
    sender, listed = never_had_a_key(console, monkeypatch)
    for signer in ("bob", "hu.dion", "HU-dion"):
        assert await post(console, body(envelope=record("follow", signer=signer))) == (403, {"state": "signer"})
    stale = auth.Operator(operator=False, username="dion", display="Dion", groups=(), sub="s-1",
                          auth_time=time.time() - 601)
    monkeypatch.setattr(console, "_operator", lambda headers: stale)
    assert await post(console, body(envelope=record("follow"))) == (
        403, {"state": "login_stale", "login": "/login?fresh=1"})
    assert sender.calls == [] and listed.asked == 0


async def test_without_the_manage_page_nothing_goes_out_unsigned(console, monkeypatch) -> None:
    _view, reader = wired(console, monkeypatch)
    assert console.directory is None
    assert await post(console, body(envelope=record("follow"))) == (503, {"state": "keys_unread"})
    assert reader.sent == []


async def test_a_signed_envelope_goes_out_unread_whatever_the_list_says(console, monkeypatch) -> None:
    sender, listed = never_had_a_key(console, monkeypatch, None)
    for kind in OBJECTS:
        envelope = record(kind, PROOFS, signer_key="b2xk", signer="bob")   # the host judges it
        assert (await post(console, body(envelope=envelope)))[0] == 200
    assert len(sender.calls) == 3 and listed.asked == 0


VECTORS = json.loads((Path(__file__).resolve().parents[3] / "tests" / "vectors" / "unsigned-settings.json").read_text())


@pytest.mark.parametrize("case", VECTORS["good"], ids=lambda c: c["why"])
def test_what_the_page_writes_is_read_as_unsigned(case: dict[str, Any]) -> None:
    got = trustsend.unsigned_record(case["envelope"].encode())
    assert got is not None and dict(got.obj) == case["object"]


@pytest.mark.parametrize("case", VECTORS["bad"], ids=lambda c: c["why"])
def test_an_envelope_with_half_a_signature_is_refused(case: dict[str, Any]) -> None:
    with pytest.raises(trustsend.BadRequest, match="envelope: unsigned, and refused"):
        trustsend.unsigned_record(case["envelope"].encode())


def test_a_signed_one_and_what_is_no_envelope_go_on_unread() -> None:
    for text in (VECTORS["signed"], ENVELOPE, "x", "[]", "{}"):
        assert trustsend.unsigned_record(text.encode()) is None


# --- the home's pattern: its owner alone (ADR-026 point 3, #807) ------------------------------------

class Homes:
    """The login service's `GET /v1/homes` of the person: an answer, or none."""

    def __init__(self, owned: Any = (), member: Any = (), status: int = 200, down: bool = False) -> None:
        self.doc = {"owned": [{"name": n} for n in owned] if isinstance(owned, tuple) else owned,
                    "member": [{"name": n} for n in member]}
        self.status, self.down, self.asked = status, down, 0

    async def list(self, access: str) -> homes.Answer:
        assert access == "access-1"
        self.asked += 1
        if self.down:
            raise homes.Unreachable("down")
        return homes.Answer(self.status, self.doc)


def switch(home: str = "dev", signer: str = "hu-dion", pattern: str = "ad-hoc") -> str:
    """A signed `pattern` record's envelope, as the page sends it."""
    at = int(time.time())
    obj = {"v": 1, "kind": "pattern", "signer": signer, "signer_key": "b2xk", "home": home, "pattern": pattern,
           "partners": "none", "iat": at, "exp": at + 600, "until": at + 86400, "nonce": "AAECAwQFBgcICQoLDA0ODw"}
    return signedobj.canonical({"v": 1, "kind": "envelope", "object": signedobj.b64u(signedobj.canonical(obj)),
                                "proofs": PROOFS}).decode()


def as_operator(console: Console, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """An administrator (the operators group), who sends over their reader."""
    _view, reader = wired(console, monkeypatch)
    person = auth.Operator(operator=True, username="dion", display="Dion", groups=(), sub="s-1",
                           auth_time=time.time())

    async def as_person(headers: dict[str, str]) -> tuple[auth.Operator, str]:
        return person, "access-1"

    monkeypatch.setattr(console, "_as_person", as_person)
    return reader


@pytest.mark.parametrize("pattern", ["ad-hoc", "coordinator"])
async def test_the_owner_switches_their_homes_pattern(console, monkeypatch, pattern: str) -> None:
    _view, sender = outsider(console, monkeypatch)
    directory = Homes(owned=("dev",))
    console.directory = directory  # type: ignore[assignment]
    envelope = switch(pattern=pattern)
    assert await post(console, body(envelope=envelope)) == (200, {"sent": True})
    ((_access, req, _anchor),) = sender.calls
    assert req.envelope == envelope.encode()
    assert (await post(console, body(envelope=envelope)))[0] == 200 and directory.asked == 2   # asked for each send


@pytest.mark.parametrize("who,listed", [
    ("a member of the home", Homes(member=("dev",))),
    ("a stranger to it", Homes(owned=("web",))),
    ("the owner of a retired home", Homes(owned=[{"name": "dev", "retired": {"at": 1}}])),
])
async def test_nobody_but_the_owner_switches_the_pattern(console, monkeypatch, who: str, listed: Homes) -> None:
    _view, sender = outsider(console, monkeypatch)
    console.directory = listed  # type: ignore[assignment]
    assert await post(console, body(envelope=switch())) == (403, {"state": "owner"}), who
    assert sender.calls == []


async def test_an_administrator_who_is_not_the_owner_cannot_switch_the_pattern(console, monkeypatch) -> None:
    reader = as_operator(console, monkeypatch)
    console.directory = Homes(owned=("web",), member=("dev",))  # type: ignore[assignment]
    assert await post(console, body(envelope=switch())) == (403, {"state": "owner"})
    assert reader.sent == []
    console.directory = Homes(owned=("dev",))  # type: ignore[assignment]
    assert (await post(console, body(envelope=switch())))[0] == 200 and len(reader.sent) == 1


@pytest.mark.parametrize("envelope", [switch(signer="hu-bob"), switch(home="web")])
async def test_a_pattern_record_names_the_logins_anchor_and_the_home_it_is_sent_to(
        console, monkeypatch, envelope: str) -> None:
    _view, sender = outsider(console, monkeypatch)
    console.directory = Homes(owned=("dev", "web"))  # type: ignore[assignment]
    assert await post(console, body(envelope=envelope)) == (403, {"state": "owner"})
    assert sender.calls == []


@pytest.mark.parametrize("listed", [Homes(down=True), Homes(owned=("dev",), status=403)])
async def test_without_the_login_services_list_no_pattern_is_sent(console, monkeypatch, listed: Homes) -> None:
    _view, sender = outsider(console, monkeypatch)
    console.directory = listed  # type: ignore[assignment]
    assert await post(console, body(envelope=switch())) == (503, {"state": "unavailable"})
    assert sender.calls == []
