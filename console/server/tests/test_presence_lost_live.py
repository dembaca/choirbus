"""#1401 for the console (RT-6.43, RT-6.38 step 2): a crown claim that the person's presence consumer
pushed to a dead connection, which the server still counted alive, is gone for good.

The login's presence consumer is kept across reconnects (consumers.EnsurePerson keeps it while the
channels are the same), and it is ack none: what went to the dead socket counts as delivered. So
after the reconnect the console names the old holder until the claim is published again (at the
latest at its 23 h renewal). The rig is test_nats_live.py's, with a proxy in front of the server
whose connection can be frozen (nothing passes either way, both sockets stay open), as the mcp
tests' Freezer.
"""
from __future__ import annotations

import asyncio
import dataclasses

import pytest
from nats.aio.client import Client as NatsClient
from test_nats_live import _stream_holder, make_consumers, publish_record, rig, until  # noqa: F401

from choirbus import natsbus
from choirbus.natsbus import encode_presence
from console_server.nats_read import PersonReader


class Freezer:
    """A TCP proxy whose connections can be frozen; one made after the freeze passes again."""

    def __init__(self, url: str) -> None:
        host, port = url.removeprefix("nats://").split(":")
        self._to = (host, int(port))
        self._frozen: list[list[bool]] = []
        self._server: asyncio.Server | None = None

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._conn, "127.0.0.1", 0)
        return f"nats://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    def freeze(self) -> None:
        for flag in self._frozen:
            flag[0] = True

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_r, up_w = await asyncio.open_connection(*self._to)
        flag = [False]
        self._frozen.append(flag)

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65536):
                    if not flag[0]:
                        dst.write(data)
                        await dst.drain()
            except (ConnectionError, OSError):
                pass
            if not flag[0]:
                dst.close()

        await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))


@pytest.mark.xfail(strict=True, reason="#1401: the console's presence consumer is kept across a lost "
                                       "connection; its fix needs the login service (see the PR)")
async def test_a_claim_sent_to_a_dead_connection_reaches_the_console_after_the_reconnect(rig) -> None:  # noqa: F811
    """agent-one holds the crown; while the console's connection is dead but counted alive,
    agent-one releases (claims anew, behind agent-two). After the console reconnected it must name
    agent-two; today it names agent-one."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    proxy = Freezer(rig["url"])
    r.settings = dataclasses.replace(r.settings, nats_url=await proxy.start())
    agents = ["agent-one", "agent-two"]
    try:
        for agent in agents:
            await admin.publish(f"presence.dion.{agent}", encode_presence("online"))
            await admin.publish(f"presence.member.dev.{agent}", b'{"v": 1}')
        await admin.publish("presence.crown.dev.agent-one", natsbus.encode_claim())
        await asyncio.sleep(0.01)
        await admin.publish("presence.crown.dev.agent-two", natsbus.encode_claim())
        await admin.flush()
        await make_consumers(admin, r)
        await publish_record(admin, r)
        r.renew_sec = 600.0
        r.start()
        await until(lambda: r.view.fleet.synced and r.view.fleet.holder_of("dev") == "agent-one",
                    what="agent-one's crown")
        connects = r.connects
        proxy.freeze()  # the WLAN went away: the server still counts the connection alive
        await admin.publish("presence.crown.dev.agent-one", natsbus.encode_claim())  # the release
        await admin.flush()
        await asyncio.sleep(0.5)  # pushed to the frozen socket: counted as delivered
        assert r._nc is not None
        r._nc._transport.close()  # the console notices the loss and connects again
        await until(lambda: r.connects > connects and r.state == "reading", timeout=15, what="the reconnect")
        for agent in agents:  # heartbeats go on: the console sees deliveries again
            await admin.publish(f"presence.dion.{agent}", encode_presence("online"))
        await admin.flush()
        assert await _stream_holder(admin, agents) == "agent-two"
        await asyncio.sleep(2.0)
        assert r.view.fleet.holder_of("dev") == "agent-two"
    finally:
        await proxy.close()
