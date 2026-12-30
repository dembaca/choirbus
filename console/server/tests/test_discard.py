"""A POST over its cap (#1783): the 413 first, then what the client still
sends is read and thrown away, at most ``DISCARD_MAX`` bytes and at most
``DISCARD_SEC``, so the close does not reset the connection and take the
answer with it. The connection keeps its place under ``MAX_CONNECTIONS``
for that long and no longer."""
from __future__ import annotations

import asyncio
import contextlib
from typing import AsyncIterator

import pytest

from console_server import httpd

BODY = 200_000


async def handler(path: str, query: dict[str, str],
                  headers: dict[str, str]) -> httpd.Response:
    return httpd.Response.text("ok")


@pytest.fixture
async def server() -> AsyncIterator[httpd.Httpd]:
    h = httpd.Httpd(handler)
    await h.start()
    yield h
    await h.stop()


async def send_head(h: httpd.Httpd, length: int
                    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", h.bound_port)
    writer.write(f"POST /x HTTP/1.1\r\nContent-Length: {length}\r\n\r\n".encode())
    return reader, writer


async def status_of(reader: asyncio.StreamReader) -> bytes:
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    return head.split()[1]


async def answered(h: httpd.Httpd) -> bool:
    """One GET: whether the server had a slot for it."""
    reader, writer = await asyncio.open_connection("127.0.0.1", h.bound_port)
    try:
        writer.write(b"GET /x HTTP/1.1\r\n\r\n")
        return (await asyncio.wait_for(reader.read(), 5.0)).startswith(b"HTTP/1.1 200")
    except ConnectionError:
        return False
    finally:
        writer.close()


async def test_a_body_sent_at_once_always_gets_the_413(server) -> None:
    for _ in range(50):
        reader, writer = await send_head(server, BODY)
        writer.write(b"x" * BODY)
        assert await status_of(reader) == b"413"
        assert await asyncio.wait_for(reader.read(), 5.0) == b""
        writer.close()


async def test_the_close_waits_for_the_declared_body_and_no_longer(
        server, monkeypatch) -> None:
    monkeypatch.setattr(httpd, "DISCARD_SEC", 30.0)
    reader, writer = await send_head(server, BODY)
    assert await status_of(reader) == b"413"
    with pytest.raises(asyncio.TimeoutError):   # the server still reads
        await asyncio.wait_for(reader.read(), 0.2)
    writer.write(b"x" * BODY)
    assert await asyncio.wait_for(reader.read(), 5.0) == b""
    writer.close()


async def drip(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(ConnectionError):
        while True:
            writer.write(b"x")
            await writer.drain()
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("sends", [False, True], ids=["silent", "endless drip"])
async def test_a_slow_client_holds_its_slot_one_second_longer_at_most(
        server, monkeypatch, sends) -> None:
    monkeypatch.setattr(httpd, "MAX_CONNECTIONS", 1)
    loop = asyncio.get_running_loop()
    start = loop.time()
    reader, writer = await send_head(server, BODY)
    assert await status_of(reader) == b"413"
    dripping = asyncio.create_task(drip(writer)) if sends else None
    try:
        assert not await answered(server)          # the slot is still held
        while not await answered(server):
            assert loop.time() - start < 3.0, "the slot was never freed"
            await asyncio.sleep(0.02)
        assert 0.9 <= loop.time() - start < 1.0 + 0.8   # 1 s, and room for a busy machine
    finally:
        if dripping is not None:
            dripping.cancel()
        writer.close()


async def test_more_than_the_byte_bound_is_not_read(server, monkeypatch) -> None:
    monkeypatch.setattr(httpd, "DISCARD_SEC", 30.0)
    reader, writer = await send_head(server, 10 * 1024 * 1024)
    assert await status_of(reader) == b"413"
    writer.write(b"x" * (256 * 1024 + 64 * 1024))   # past the bound, then nothing
    with contextlib.suppress(ConnectionError):       # a reset is a cut-off too
        assert await asyncio.wait_for(reader.read(), 5.0) == b""
    writer.close()
