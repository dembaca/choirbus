"""A reader whose flush ran out or was cancelled (RT-6.43 step 4). The reproduction runs against a real
nats-server (``CB_TEST_NATS=1``; the rig of test_nats_live.py), the rest on stand-ins.

nats-py matches PONGs to flushes in order and keeps the cancelled one in its queue: the late PONG then ends the
connection's read loop, while the connection looks up. The console went on using it: the person's page got nothing more.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from typing import Any

import pytest
from choirbus.natsbus import encode_presence
from test_nats_live import card, make_consumers, publish_record, rig, until  # noqa: F401 - rig: the fixture

from console_server import answers, auth, config, reading, trustsend
from console_server.nats_read import PersonReader, SendOnly, View

live = pytest.mark.skipif(
    os.environ.get("CB_TEST_NATS") != "1" or not (
        os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")),
    reason="needs CB_TEST_NATS=1 and a nats-server binary")

KEY = "k3x9q2m4n5p6r7s8"


async def reads(rig: dict[str, Any]) -> PersonReader:  # noqa: F811
    """The rig's login, reading, one agent on its page."""
    r: PersonReader = rig["good"]
    await rig["admin"].publish("presence.dion.agent-one", encode_presence("away"))
    await make_consumers(rig["admin"], r)
    await publish_record(rig["admin"], r)
    r.renew_sec = 600.0
    r.start()
    await until(lambda: r.state == "reading" and card(r, "agent-one").get("state") == "away", what="the reader")
    return r


def hold_pongs(nc: Any) -> asyncio.Event:
    """The line holds the server's PONGs back until the event is set."""
    gate, answer = asyncio.Event(), nc._process_pong

    async def held() -> None:
        await gate.wait()
        await answer()

    nc._process_pong = held
    return gate


def answering(r: PersonReader) -> Any:
    req = answers.decode_request(json.dumps({"ask": "n1:dev:7", "choice": "go", "card": "c" * 64}).encode())
    return r.answer(req, "Dion")


@live
@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("send", ["seen", "answer"])
async def test_a_reader_whose_flush_got_no_pong_reads_on(rig, send: str, cancelled: bool) -> None:  # noqa: F811
    """The PONG comes after the flush ran out (2 s) or its caller went: the send says unavailable, and what an agent
    publishes afterwards reaches the page over a new connection."""
    r = await reads(rig)
    nc: Any = r._nc
    gate = hold_pongs(nc)
    sending = asyncio.create_task(r.confirm(KEY) if send == "seen" else answering(r))
    if cancelled:
        await until(lambda: bool(nc._pongs), what="the flush")
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
    else:
        assert await asyncio.wait_for(sending, 5) == (False if send == "seen" else "unavailable")
    gate.set()
    await until(nc._reading_task.done, what="the old read loop's end")
    await rig["admin"].publish("presence.dion.agent-one", encode_presence("online"))
    await until(lambda: card(r, "agent-one").get("state") == "online", what="the agent's change")
    assert r._nc is not nc and nc.is_closed and r.connects == 2


# --- on stand-ins -------------------------------------------------------------------------------

SETTINGS = config.Settings(public_url="http://127.0.0.1:8747", login_off=True, nats_url="nats://127.0.0.1:1")


class Line:
    """A connection; while `silent`, a send's flush (the one with a timeout) hears no PONG: it waits for `out`, then
    runs out."""

    pending_data_size = 0

    def __init__(self, silent: bool = True) -> None:
        self.silent, self.is_closed = silent, False
        self.flushing, self.out = asyncio.Event(), asyncio.Event()

    async def subscribe(self, subject: str, cb: Any = None) -> None:
        pass

    async def publish(self, subject: str, payload: bytes = b"") -> None:
        pass

    async def flush(self, timeout: float = 0) -> None:
        if self.silent and timeout:
            self.flushing.set()
            await self.out.wait()
            raise asyncio.TimeoutError

    async def drain(self) -> None:
        pass

    async def close(self) -> None:
        self.is_closed = True


def person() -> PersonReader:
    async def renew(refresh: str) -> auth.Tokens:
        return auth.Tokens("a", refresh)

    r = PersonReader(SETTINGS, auth.Tokens("a", "r"), renew, View("presence"), until=time.time() + 3600,
                     on_end=lambda: None)
    r.anchor = "dion"
    return r


@pytest.mark.parametrize("cancelled", [False, True])
async def test_a_connection_that_replaced_it_meanwhile_stays(cancelled: bool) -> None:
    """A renewal swaps the connection while a send still waits on the old one: the old one alone closes."""
    r, old, new = person(), Line(), Line(silent=False)
    r._nc, r._ended = old, asyncio.get_running_loop().create_future()
    sending = asyncio.create_task(answering(r))
    await old.flushing.wait()
    r._nc = new
    if cancelled:
        sending.cancel()
        await asyncio.gather(sending, return_exceptions=True)
        assert sending.cancelled()
    else:
        old.out.set()
        assert await sending == "unavailable"
    await asyncio.sleep(0.05)
    assert old.is_closed and r._nc is new and not new.is_closed and not r._ended.done()
    assert await r.confirm(KEY) is True


async def test_the_next_send_never_goes_out_on_a_connection_given_up() -> None:
    """Also one that waited for its turn behind the send that ran out."""
    r, nc = person(), Line()
    r._nc = nc
    first, second = asyncio.create_task(answering(r)), asyncio.create_task(answering(r))
    await nc.flushing.wait()
    nc.flushing.clear()
    nc.out.set()
    assert [await first, await second] == ["unavailable", "unavailable"]
    assert not nc.flushing.is_set() and r._nc is None


async def test_a_slow_server_is_not_connected_to_in_a_tight_loop() -> None:
    """Every send runs out: the first new connection comes at once, the next only after a second."""
    r = person()
    lines: list[Line] = []

    async def dial(access: str, lost: Any) -> Line:
        lines.append(Line())
        lines[-1].out.set()
        return lines[-1]

    r.dial = dial  # type: ignore[method-assign]
    r.start()
    try:
        end = time.monotonic() + 0.8
        while time.monotonic() < end:
            assert await r.confirm(KEY) is False
            await asyncio.sleep(0.005)
        assert len(lines) == 2 and all(nc.is_closed for nc in lines) and r.state == "waiting: reconnecting"
        await until(lambda: len(lines) == 3 and r._nc is lines[2], timeout=3, what="the third connection")
    finally:
        await r.aclose()


def test_the_waits_double_up_to_the_cap_and_end_after_a_calm_time(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(reading.time, "monotonic", lambda: now[0])
    pace = reading.Pace(60.0)
    waits = []
    for _ in range(9):
        pace.given_up()
        waits.append(pace.wait())
        now[0] += waits[-1] + 2.0
    assert waits == [0.0, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]
    assert pace.wait() == 0.0       # a connection that ended by itself
    now[0] += 60.0
    pace.given_up()
    assert pace.wait() == 0.0


async def test_a_cancelled_trust_send_drops_its_connection_too() -> None:
    """``SendOnly`` keeps its connection for the next home, but not one whose flush was cancelled."""
    s = SendOnly(SETTINGS)
    lines: list[Line] = []

    async def dial(access: str, lost: Any) -> Line:
        lines.append(Line(silent=not lines))
        return lines[-1]

    s.dial = dial  # type: ignore[method-assign]
    req = trustsend.Request("dev", b"{}")
    sending = asyncio.create_task(s.send("a", req, "dion"))
    await until(lambda: bool(lines) and lines[0].flushing.is_set(), what="the flush")
    sending.cancel()
    await asyncio.gather(sending, return_exceptions=True)
    assert sending.cancelled()
    lines[0].silent = False         # its read loop ended: nats-py's flush then returns without a round trip
    assert await s.send("a", req, "dion") == "sent"
    assert len(lines) == 2 and lines[0].is_closed
    s.wipe()
