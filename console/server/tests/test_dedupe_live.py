"""#1767: a login's consumer made anew at a renewal, against a real nats-server (``CB_TEST_NATS=1``):
the old connection reads the new consumer's replay after the new connection joined, or after it read, and the ask cards
published after the old one closed are still read (RT-6.43 step 4)."""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import nats
import pytest
from bus_testrig import natsproc
from nats.js import api

from choirbus import natsbus

from console_server import auth
from console_server.nats_read import PersonReader, View

from test_answers import A, go_ask
from test_person import SETTINGS, until

BINARY = os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server") or ""
pytestmark = pytest.mark.skipif(os.environ.get("CB_TEST_NATS") != "1" or not BINARY,
                                reason="needs CB_TEST_NATS=1 and a nats-server binary")
STREAM, CONSUMER = "ASKCARDS", "person_x_askcards"


@pytest.fixture
def server(tmp_path: Path) -> Any:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    conf = tmp_path / "nats.conf"
    conf.write_text(f'listen: 127.0.0.1:{port}\njetstream {{ store_dir: "{tmp_path}/js" }}\n')
    proc = natsproc.popen([BINARY, "-c", str(conf)], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    yield f"nats://127.0.0.1:{port}"
    proc.terminate()
    proc.wait(10)


class Held:
    """The new connection, whose first subscription waits for `first`: `_subscribe` has joined the
    connection by then and subscribed nothing yet."""

    def __init__(self, nc: Any, first: Any) -> None:
        self.nc, self.first = nc, first

    async def subscribe(self, subject: str, cb: Any) -> Any:
        if self.first is not None:
            step, self.first = self.first, None
            await step()
        return await self.nc.subscribe(subject, cb=cb)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.nc, name)


class Gated:
    """The old connection, whose callbacks wait while `open` is unset: it reads late."""

    def __init__(self, nc: Any) -> None:
        self.nc, self.open = nc, asyncio.Event()
        self.open.set()

    async def subscribe(self, subject: str, cb: Any) -> Any:
        async def late(msg: Any) -> None:
            await self.open.wait()
            await cb(msg)
        return await self.nc.subscribe(subject, cb=late)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.nc, name)


@pytest.mark.parametrize("new_reads_first", [False, True])
async def test_cards_still_arrive_after_a_renewal_that_made_the_consumer_anew(
        server: str, new_reads_first: bool) -> None:
    admin = await nats.connect(server, allow_reconnect=False)
    js = admin.jetstream()
    await js.add_stream(name=STREAM, subjects=["askcards.>"], no_ack=True, max_msgs_per_subject=1)
    view = View("presence")
    reader = PersonReader(SETTINGS, auth.Tokens("a", "r"), lambda _r: None, view,  # type: ignore[arg-type]
                          until=time.time() + 3600, on_end=lambda: None)

    async def consumer() -> None:
        await js.add_consumer(STREAM, api.ConsumerConfig(
            durable_name=CONSUMER, deliver_subject=reader.deliver_askcards,
            ack_policy=api.AckPolicy.NONE, filter_subject="askcards.dev.*.*"))

    async def publish(seq: int) -> None:
        card = natsbus.ask_card_bytes_v2(go_ask(mm=f"n1:dev:{seq}"))
        await admin.publish(f"askcards.dev.{A}.{seq}", card)
        await admin.flush()

    async def read(*seqs: int) -> None:
        await until(lambda: all(view.card_book.card("dev", A, n) for n in seqs))

    old = await nats.connect(server, allow_reconnect=False)
    new = await nats.connect(server, allow_reconnect=False)
    try:
        await consumer()
        gated = Gated(old)
        await reader._subscribe(gated)
        await publish(1)
        await publish(2)
        await read(1, 2)
        await js.delete_consumer(STREAM, CONSUMER)    # a home retired (SweepChannel)
        await publish(3)

        async def made_anew() -> None:                # the replay goes to the old connection
            if new_reads_first:
                gated.open.clear()                    # which reads it late
            await consumer()
            if not new_reads_first:
                await read(3)

        await reader._subscribe(Held(new, made_anew))
        await publish(4)
        await read(4)                                 # read on the new one while the old one waits
        gated.open.set()
        await read(1, 2, 3)
        await publish(5)
        await read(5)
        await old.close()
        await publish(6)
        await read(6)
    finally:
        await old.close()
        await new.close()
        await admin.close()
