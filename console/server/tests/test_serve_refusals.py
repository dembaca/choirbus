"""The refusals of the request head and the hang-up in the middle (#1892 follow-up): every
way the head can be outside the rules and the status it answers — the request line too long
or too short, a header line too long, too many headers, a POST without its length, a chunked
one, a body over its cap, a body cut short — and that no connection stays open after any of
them, a client that hangs up in the middle included."""
from __future__ import annotations

import asyncio
from typing import AsyncIterator

import pytest

from console_server import httpd


async def handler(path: str, query: dict[str, str],
                  headers: dict[str, str]) -> httpd.Response:
    return httpd.Response.text("ok")


@pytest.fixture
async def server() -> AsyncIterator[httpd.Httpd]:
    h = httpd.Httpd(handler)
    await h.start()
    yield h
    await h.stop()


async def raw(h: httpd.Httpd, head: bytes, body: bytes = b"") -> tuple[bytes, bytes, bytes]:
    """One raw connection: the head and body, then the client's write side closes (a
    half-close: it can still read). Returns the status, the answer's body and what comes
    after it — must be nothing, the server closes every connection."""
    reader, writer = await asyncio.open_connection("127.0.0.1", h.bound_port)
    writer.write(head + body)
    writer.write_eof()
    head_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    status = head_bytes.split()[1]
    length = int(next((line.split(b":", 1)[1] for line in head_bytes.split(b"\r\n")
                       if line.lower().startswith(b"content-length:")), b"0"))
    answer = await asyncio.wait_for(reader.readexactly(length), 5.0) if length else b""
    rest = await asyncio.wait_for(reader.read(), 5.0)
    writer.close()
    return status, answer, rest


async def drained(h: httpd.Httpd) -> None:
    """No connection of the server stays open."""
    for _ in range(200):
        if not h._tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("a connection task is still open")


async def test_the_request_line_outside_the_rules_is_a_400(server) -> None:
    status, _answer, rest = await raw(server, b"G" * (httpd.MAX_LINE + 1) + b"\r\n\r\n")
    assert status == b"400" and rest == b""                    # the line over MAX_LINE
    status, _answer, rest = await raw(server, b"GET /x\r\n\r\n")
    assert status == b"400" and rest == b""                    # fewer than three parts
    await drained(server)


async def test_the_head_too_big_is_a_400(server) -> None:
    big = b"GET /x HTTP/1.1\r\nH: " + b"v" * (httpd.MAX_LINE + 1) + b"\r\n\r\n"
    status, _answer, rest = await raw(server, big)
    assert status == b"400" and rest == b""                    # a header line over MAX_LINE
    many = b"GET /x HTTP/1.1\r\n" + b"".join(b"H%d: v\r\n" % i for i in range(httpd.MAX_HEADERS))
    status, answer, rest = await raw(server, many + b"\r\n")
    assert status == b"200" and answer == b"ok" and rest == b""   # MAX_HEADERS headers still fit
    status, _answer, rest = await raw(server, many + b"Hx: v\r\n\r\n")
    assert status == b"400" and rest == b""                    # the next one is too many
    await drained(server)


async def test_the_post_refusals_keep_their_status(server) -> None:
    status, _answer, rest = await raw(server, b"POST /x HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n")
    assert status == b"411" and rest == b""                    # no length to bound a chunked body by
    status, _answer, rest = await raw(server, b"POST /x HTTP/1.1\r\nContent-Length: 5000\r\n\r\n")
    assert status == b"413" and rest == b""                    # over the default cap
    status, _answer, rest = await raw(server, b"POST /x HTTP/1.1\r\nContent-Length: ten\r\n\r\n")
    assert status == b"400" and rest == b""                    # no number
    await drained(server)


async def test_a_post_without_its_length_reads_no_body(server) -> None:
    """A POST with neither Content-Length nor Transfer-Encoding reads no body: the default
    is zero, not a refusal."""
    status, answer, rest = await raw(server, b"POST /x HTTP/1.1\r\nHost: x\r\n\r\n")
    assert status == b"200" and answer == b"ok" and rest == b""
    await drained(server)


async def test_a_client_that_hangs_up_in_the_middle_of_the_body(server) -> None:
    """A body cut short by the client's hang-up is an incomplete read: a 400, not a hang,
    and no connection stays open."""
    status, _answer, rest = await raw(server, b"POST /x HTTP/1.1\r\nContent-Length: 10\r\n\r\n", b"abcd")
    assert status == b"400" and rest == b""
    await drained(server)
    reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
    writer.write(b"GET /x HTTP/1.1\r\n\r\n")
    assert (await asyncio.wait_for(reader.read(), 5.0)).startswith(b"HTTP/1.1 200")
    writer.close()


async def test_a_client_that_hangs_up_in_the_middle_of_the_head(server) -> None:
    """The client's EOF in the middle of the head ends the head like the blank line would:
    the GET is still answered, and no connection stays open."""
    status, answer, rest = await raw(server, b"GET /x HTTP/1.1\r\nHost: x\r\n")
    assert status == b"200" and answer == b"ok" and rest == b""
    await drained(server)


async def test_a_client_that_goes_silent_is_answered_and_drained(server, monkeypatch) -> None:
    """A client that stops writing — not away, silent — waits only HEAD_DEADLINE: a 400 when
    it stops in the request line, in the headers and in the body, and no connection stays
    open. Without the deadline such a connection would stay open for good."""
    monkeypatch.setattr(httpd, "HEAD_DEADLINE", 0.05)

    async def silent(head: bytes) -> bytes:
        """One connection that writes `head` and then says nothing (no EOF): what the server
        answers before it closes."""
        reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
        writer.write(head)
        try:
            return await asyncio.wait_for(reader.read(), 5.0)
        finally:
            writer.close()

    answer = await silent(b"GET /x HTTP/1.1")                     # stops in the request line
    assert answer.startswith(b"HTTP/1.1 400")
    answer = await silent(b"GET /x HTTP/1.1\r\nHost: x\r\n")       # stops in the headers
    assert answer.startswith(b"HTTP/1.1 400")
    answer = await silent(b"POST /x HTTP/1.1\r\nContent-Length: 10\r\n\r\nab")  # in the body
    assert answer.startswith(b"HTTP/1.1 400")
    await drained(server)


async def test_a_three_part_request_line_over_max_line_is_a_400(server) -> None:
    """A request line over MAX_LINE with all three of its parts is refused for its length:
    the one-part line of the first row would be refused for its parts either way, so it
    holds no length check."""
    line = b"GET /" + b"a" * httpd.MAX_LINE + b" HTTP/1.1\r\n"
    assert len(line) > httpd.MAX_LINE
    status, _answer, rest = await raw(server, line + b"\r\n")
    assert status == b"400" and rest == b""
    await drained(server)


async def test_a_content_length_int_would_take_is_still_a_400(server) -> None:
    """`+4` and `1_0` are numbers to `int()` but not digits: the isdigit refusal is what
    holds them — `ten` would be refused by the int() anyway, so that row holds nothing."""
    for length, body in ((b"+4", b"abcd"), (b"1_0", b"0123456789")):
        status, _answer, rest = await raw(
            server, b"POST /x HTTP/1.1\r\nContent-Length: " + length + b"\r\n\r\n", body)
        assert status == b"400" and rest == b""
    await drained(server)


async def test_a_body_of_exactly_the_cap_is_read(server) -> None:
    """A body of exactly MAX_POST_BODY is within the cap — over it is the 413 of the row
    above — so the boundary holds at the cap, not one byte under it."""
    body = b"x" * httpd.MAX_POST_BODY
    status, answer, rest = await raw(
        server, b"POST /x HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % httpd.MAX_POST_BODY, body)
    assert status == b"200" and answer == b"ok" and rest == b""
    await drained(server)
