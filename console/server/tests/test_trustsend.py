"""A person's signed object over the trust carrier (RT-6.52 step 6, ADR-024, #817 slice 5):
the request's decoder, the carrier subject, the per-person bound and the route
`POST /v1/trust/send` with its checks. The envelope is never read here."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from console_server import answers, auth, config, trustsend
from console_server.app import Console
from console_server.nats_read import View

SITE = "http://127.0.0.1:8747"
ENVELOPE = '{"exp":1800000600,"iat":1800000000,"kind":"owner-key"}'


def body(**over: Any) -> dict[str, Any]:
    return {"home": "dev", "side": "owner", "envelope": ENVELOPE, **over}


def decode(doc: Any) -> trustsend.Request:
    return trustsend.decode_request(doc if isinstance(doc, bytes) else json.dumps(doc).encode())


# --- the request ----------------------------------------------------------------------------

def test_the_request_is_strict() -> None:
    r = decode(body())
    assert (r.home, r.side, r.envelope) == ("dev", "owner", ENVELOPE.encode())
    assert decode(body(side="in")).side == "in"
    for bad in (b"[]", b"{", b'{"home":"dev","home":"x","side":"in","envelope":"x"}',
                json.dumps({"home": "dev", "side": "owner"}).encode(),
                json.dumps({**body(), "extra": 1}).encode(),
                json.dumps(body(home="Dev")).encode(), json.dumps(body(home="a.b")).encode(),
                json.dumps(body(home="")).encode(), json.dumps(body(home=1)).encode(),
                json.dumps(body(side="both")).encode(), json.dumps(body(envelope="")).encode(),
                json.dumps(body(envelope=1)).encode(), b'{"home":"dev","side":"in","envelope":"\\ud800"}'):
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


def test_the_subject_is_the_trust_prefix_the_side_the_home_and_the_logins_anchor() -> None:
    assert trustsend.subject("trust", decode(body()), "hu-dion") == "trust.dev.hu-dion"
    assert trustsend.subject("trust", decode(body(side="in")), "hu-dion") == "trust.in.dev.hu-dion"
    assert trustsend.subject("lab", decode(body()), "x") == "lab.dev.x"


def test_twelve_sends_a_minute_per_person() -> None:
    b = trustsend.Bounds()
    assert all(b.take("a", now=float(i)) for i in range(12))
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
    status, doc = await post(console, body(side="in"))
    assert (status, doc) == (200, {"sent": True})
    (req,) = reader.sent
    assert (req.home, req.side, req.envelope) == ("dev", "in", ENVELOPE.encode())
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "home dev side in by hu-dion: sent" in text and "owner-key" not in text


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


async def test_a_person_may_send_twelve_a_minute(console, monkeypatch) -> None:
    _view, reader = wired(console, monkeypatch)
    for _ in range(12):
        assert (await post(console, body()))[0] == 200
    assert (await post(console, body()))[0] == 429
    assert len(reader.sent) == 12


async def test_a_person_outside_the_operators_is_not_operator_before_any_other_check(
        console, monkeypatch) -> None:
    """403 `not_operator`, not 503: before the content type, the body and the rate bound, so
    the twelve sends are not spent and nothing is published."""
    _view, reader = wired(console, monkeypatch)
    other = auth.Operator(operator=False, username="dion", display="Dion", groups=(), sub="s-1",
                          auth_time=time.time())
    monkeypatch.setattr(console, "_operator", lambda headers: other)
    for _ in range(14):
        assert await post(console, body(), ctype="text/plain") == (403, {"state": "not_operator"})
    assert reader.sent == []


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
