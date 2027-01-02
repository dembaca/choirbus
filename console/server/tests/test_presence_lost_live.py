"""RT-6.43 step 4 (#1491): the console also notices a connection that was dead before a renewal, by
a gap in a consumer's delivery numbers, and signs in with a new key, whose consumers deliver the
last record of everything. The rig is test_nats_live.py's, with a proxy in front of the server
whose connection can be frozen (nothing passes either way, both sockets stay open), as the mcp
tests' Freezer.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import subprocess

import pytest
from bus_testrig import natsproc
from nats.aio.client import Client as NatsClient
from test_nats_live import _stream_holder, make_consumers, publish_record, pytestmark, rig, until  # noqa: F401

from choirbus import natsbus
from choirbus.natsbus import encode_presence
from console_server import relogin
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


async def the_new_login_is_made(server: dict, r: PersonReader) -> None:
    """The login service's part at a connect with a new key: its consumers and record."""
    dial = r.dial

    async def made(access, lost, at=None):
        if at is not None:
            await make_consumers(server["admin"], at)
            await publish_record(server["admin"], at)
        return await dial(access, lost, at)

    r.dial = made


@pytest.mark.parametrize("noticed", [True, False])
async def test_the_crown_is_current_again_after_a_dead_connection(rig, noticed: bool) -> None:  # noqa: F811
    """agent-one holds the crown; while the console's connection is dead but counted alive,
    agent-one releases (claims anew, behind agent-two). Once the console has connected again,
    because it `noticed` the loss or at its renewal, it names agent-two."""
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
        await the_new_login_is_made(rig, r)
        login = r.login
        r.start()
        await until(lambda: r.view.fleet.synced and r.view.fleet.holder_of("dev") == "agent-one",
                    what="agent-one's crown")
        connects = r.connects
        proxy.freeze()  # the WLAN went away: the server still counts the connection alive
        await admin.publish("presence.crown.dev.agent-one", natsbus.encode_claim())  # the release
        await admin.flush()
        await asyncio.sleep(0.5)  # pushed to the frozen socket: counted as delivered
        assert r._nc is not None
        if noticed:
            r._nc._transport.close()  # the console notices the loss and connects again
        else:
            r.early.due.set()         # a renewal, over a connection it does not know to be dead
        await until(lambda: r.connects > connects and r.state == "reading", timeout=15, what="the reconnect")
        for agent in agents:  # heartbeats go on: the console sees deliveries again
            await admin.publish(f"presence.dion.{agent}", encode_presence("online"))
        await admin.flush()
        assert await _stream_holder(admin, agents) == "agent-two"
        await until(lambda: r.login != login and r.view.fleet.holder_of("dev") == "agent-two",
                    timeout=20, what="the new login's claims")
        assert r.login == rig["spare"].login
    finally:
        await proxy.close()


async def test_the_delivery_number_rises_with_each_delivery_and_goes_on(rig) -> None:  # noqa: F811
    """What the reader rests on: the server numbers every delivery, and a new subscription of
    the same durable goes on from there."""
    admin: NatsClient = rig["admin"]
    proxy = Freezer(rig["url"])
    url = await proxy.start()
    r: PersonReader = rig["good"]
    got: dict[str, list[int]] = {"dead": [], "new": []}

    async def connect(name: str) -> NatsClient:
        nc = await r.dial("an-access", nothing)
        await nc.subscribe(r.deliver_presence, cb=taking(name))
        await nc.flush()
        return nc

    def taking(name: str):
        async def cb(msg) -> None:
            got[name].append(natsbus.parse_ack(msg.reply).consumer_seq)
        return cb

    async def nothing() -> None:
        return None

    async def beat() -> None:
        await admin.publish("presence.dion.agent-one", encode_presence("online"))
        await admin.flush()

    try:
        await make_consumers(admin, r)
        r.settings = dataclasses.replace(r.settings, nats_url=url)
        first = await connect("dead")
        await beat()
        await until(lambda: got["dead"] == [1], what="the first delivery")
        proxy.freeze()
        await beat()               # to the frozen socket alone
        await asyncio.sleep(0.3)
        first._transport.close()
        second = await connect("new")
        await beat()
        await until(lambda: got["new"] != [], what="a delivery on the new subscription")
        assert got["new"] == [3]
        await second.close()
    finally:
        await proxy.close()


async def test_a_server_restart_with_nothing_lost_signs_nobody_in(rig) -> None:  # noqa: F811
    """The login's consumers are in memory: after a restart they are made anew and count from 1,
    which is no gap."""
    r: PersonReader = rig["good"]
    first: NatsClient = rig["admin"]
    admin = first
    gate = asyncio.Event()
    gate.set()
    dial = r.dial
    anew = False

    async def made(access, lost, at=None):
        await gate.wait()
        if anew:
            await make_consumers(admin, r, mem=True)
        return await dial(access, lost, at)

    async def beat() -> None:
        await admin.publish("presence.dion.agent-one", encode_presence("online"))
        await admin.flush()

    r.dial = made  # type: ignore[method-assign]
    r.renew_sec = 600.0
    proc = None
    try:
        await make_consumers(admin, r, mem=True)
        await publish_record(admin, r)
        r.start()
        for _ in range(3):
            await beat()
        await until(lambda: r.state == "reading" and r.view.fleet.synced, what="reading")
        login, connects = r.login, r.connects
        gate.clear()
        rig["proc"].terminate()
        rig["proc"].wait(10)
        proc = natsproc.popen([rig["binary"], "-c", str(rig["conf"])],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        admin = NatsClient()
        for _ in range(100):
            try:
                await admin.connect(rig["url"], user="admin", password=rig["admin_pw"],
                                    allow_reconnect=False)
                break
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.1)
        anew = True
        gate.set()
        await until(lambda: r.connects > connects, timeout=20, what="the reconnect")
        for _ in range(3):
            await beat()
        await asyncio.sleep(relogin.GAP_SETTLE_SEC + 1.0)
        assert r.login == login and not r.relogin.wanted
    finally:
        await r.aclose()
        if proc is not None:
            await admin.close()
            proc.terminate()
            proc.wait(10)


async def test_the_crown_is_current_again_after_a_consumer_was_made_anew_unread(rig) -> None:  # noqa: F811
    """The login service makes a consumer anew at a renewal while the console's connection is dead
    but counted alive: it counts from 1 again, so a first number read above 1 is a gap."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    proxy = Freezer(rig["url"])
    r.settings = dataclasses.replace(r.settings, nats_url=await proxy.start())
    agents = ["agent-one", "agent-two"]
    name = f"person-alex_{r.login}_presence"
    try:
        for agent in agents:
            await admin.publish(f"presence.dion.{agent}", encode_presence("online"))
            await admin.publish(f"presence.member.dev.{agent}", b'{"v": 1}')
        await admin.publish("presence.crown.dev.agent-one", natsbus.encode_claim())
        await asyncio.sleep(0.01)
        await admin.publish("presence.crown.dev.agent-two", natsbus.encode_claim())
        await admin.flush()
        await make_consumers(admin, r, mem=True)
        await publish_record(admin, r)
        r.renew_sec = 600.0
        await the_new_login_is_made(rig, r)
        login = r.login
        r.start()
        await until(lambda: r.view.fleet.synced and r.view.fleet.holder_of("dev") == "agent-one",
                    what="agent-one's crown")
        for _ in range(5):                 # read further than the new consumer's replay is long
            await admin.publish("presence.dion.agent-one", encode_presence("online"))
        await admin.flush()
        await asyncio.sleep(0.3)
        connects = r.connects
        proxy.freeze()
        await admin.publish("presence.crown.dev.agent-one", natsbus.encode_claim())  # the release
        await admin.flush()
        reply = await admin.request(f"$JS.API.CONSUMER.DELETE.PRESENCE.{name}", b"", timeout=5.0)
        assert not json.loads(reply.data).get("error"), reply.data
        await make_consumers(admin, r, mem=True)       # its replay goes to the frozen socket
        await asyncio.sleep(0.5)
        r.early.due.set()
        await until(lambda: r.connects > connects and r.state == "reading", timeout=15, what="the renewal")
        for agent in agents:
            await admin.publish(f"presence.dion.{agent}", encode_presence("online"))
        await admin.flush()
        await until(lambda: r.login != login and r.view.fleet.holder_of("dev") == "agent-two",
                    timeout=20, what="the new login's claims")
    finally:
        await proxy.close()


async def test_a_consumer_made_anew_counts_from_1(rig) -> None:  # noqa: F811
    """What the reader rests on, for a consumer that replays the last record of each subject and
    one that replays from the start."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    got: list[tuple[str, int]] = []

    async def cb(msg) -> None:
        got.append((msg.subject.split(".")[0], natsbus.parse_ack(msg.reply).consumer_seq))

    async def nothing() -> None:
        return None

    await admin.publish("presence.dion.agent-one", encode_presence("online"))
    await admin.publish("stats.agent-one", b"{}")
    await admin.flush()
    await make_consumers(admin, r, mem=True)
    nc = await r.dial("an-access", nothing)
    try:
        for deliver in (r.deliver_presence, r.deliver_stats):
            await nc.subscribe(deliver, cb=cb)
        await until(lambda: len(got) == 2, what="the first replay")
        for stream, kind in (("PRESENCE", "presence"), ("STATS", "stats")):
            reply = await admin.request(
                f"$JS.API.CONSUMER.DELETE.{stream}.person-alex_{r.login}_{kind}", b"", timeout=5.0)
            assert not json.loads(reply.data).get("error"), reply.data
        await make_consumers(admin, r, mem=True)
        await until(lambda: len(got) == 4, what="the replay of the new ones")
        assert sorted(got) == [("presence", 1)] * 2 + [("stats", 1)] * 2
    finally:
        await nc.close()
