"""#1603 against a real nats-server (``CB_TEST_NATS=1``): ``SendOnly`` keeps one connection for the homes of
a signature. The person is a static nkey user with the send-only credential's rights
(``callout.senderPermissions``: publish only the own trust subjects, subscribe nothing); the login service's
callout, its credential's minute and its bucket are not here (``services/auth``, ``trust_send_test.go``)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess

import pytest
from bus_testrig import natsproc
from nats.aio.client import Client as NatsClient
from test_nats_live import free_port

from console_server import config, nats_read, trustsend
from console_server.nats_read import SendOnly

pytestmark = pytest.mark.skipif(
    os.environ.get("CB_TEST_NATS") != "1" or not (
        os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")),
    reason="needs CB_TEST_NATS=1 and a nats-server binary")

HOMES = [f"home{i}" for i in range(9)]       # more than the login service's burst of 6
ANCHOR = "hu-dion"


class Rig:
    def __init__(self, tmp_path) -> None:
        self.url = "nats://127.0.0.1:%d" % free_port()
        self.sender = SendOnly(config.Settings(public_url="http://127.0.0.1:8747", login_off=True,
                                               nats_url=self.url))
        self.dials = 0
        self.conns: list = []
        dial = self.sender.dial

        async def counted(access, lost):
            self.dials += 1
            self.conns.append(await dial(access, lost))
            return self.conns[-1]

        self.sender.dial = counted
        self.got: list[tuple[str, bytes]] = []
        self.conf = tmp_path / "nats.conf"
        allow = json.dumps([f"trust.{h}.{ANCHOR}" for h in HOMES])
        self.conf.write_text(
            "listen: %s\n" % self.url.removeprefix("nats://")
            + "authorization { users: [ { user: admin, password: pw },"
            + ' { nkey: "%s", permissions: { publish: { allow: %s }, subscribe: { deny: [">"] } } } ] }\n'
            % (self.sender.public_key, allow))
        self.proc = None
        self.admin = NatsClient()

    async def start(self) -> None:
        binary = os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")
        self.proc = natsproc.popen([binary, "-c", str(self.conf)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.admin = NatsClient()
        for _ in range(100):
            try:
                await self.admin.connect(self.url, user="admin", password="pw", allow_reconnect=False)
                break
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.1)
        else:
            pytest.fail("nats-server did not start")

        async def take(msg) -> None:
            self.got.append((msg.subject, msg.data))

        await self.admin.subscribe("trust.>", cb=take)
        await self.admin.flush()

    async def stop(self) -> None:
        await self.admin.close()
        self.proc.terminate()
        self.proc.wait(10)

    async def send(self, home: str) -> str:
        return await self.sender.send("an-access", trustsend.Request(home, b'{"signed":1}'), ANCHOR)

    async def received(self, n: int) -> list[str]:
        for _ in range(100):
            if len(self.got) >= n:
                break
            await asyncio.sleep(0.02)
        return [s for s, _ in self.got]


@pytest.fixture
async def rig(tmp_path):
    r = Rig(tmp_path)
    await r.start()
    try:
        yield r
    finally:
        r.sender.wipe()
        await asyncio.sleep(0.1)
        await r.stop()


async def closed(conn) -> None:
    for _ in range(100):
        if conn.is_closed:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the connection stayed open")


async def test_nine_homes_go_over_one_connection_which_the_wipe_closes(rig) -> None:
    assert [await rig.send(h) for h in HOMES] == ["sent"] * 9
    assert await rig.received(9) == [f"trust.{h}.{ANCHOR}" for h in HOMES]
    assert rig.dials == 1
    rig.sender.wipe()
    await closed(rig.conns[0])


async def test_a_home_without_a_right_is_refused_and_buys_one_new_connect(rig) -> None:
    assert [await rig.send(h) for h in ("home0", "nope", "other", "home1")] == ["sent", "refused", "refused", "sent"]
    assert rig.dials == 2
    assert await rig.received(2) == [f"trust.home0.{ANCHOR}", f"trust.home1.{ANCHOR}"]


async def test_the_idle_connection_closes_and_the_next_send_connects_again(rig, monkeypatch) -> None:
    monkeypatch.setattr(nats_read, "SEND_IDLE_SEC", 0.1)
    assert await rig.send("home0") == "sent"
    await closed(rig.conns[0])
    assert await rig.send("home1") == "sent" and rig.dials == 2


async def test_a_dropped_connection_is_replaced(rig) -> None:
    assert await rig.send("home0") == "sent"
    await rig.stop()                        # the server goes, and with it the kept connection
    await rig.start()
    assert await rig.send("home1") == "sent" and rig.dials == 2
    assert (await rig.received(2))[-1] == f"trust.home1.{ANCHOR}"
