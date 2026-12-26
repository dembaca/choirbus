"""#1420 (RT-6.16 step 1): a post that arrives before the sender's records are read is judged
once they are; a known sender at once. The wait postpones the verdict and decides nothing."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

import test_planb_gate9_audit as gate9
from test_natsbus import _api, _consumer_specs
from test_planb_gate9_audit import HOME, HOME_ID

from choirbus import compose, gate, natsbus, nats_port, owners, server
from choirbus.model import Post
from choirbus.nats_port import NatsEvents, NatsPort
from choirbus.natsbus import Message, NatsSettings
from choirbus.websocket_inbox import WebSocketInbox

OWNERS = {"alice": "dembaca", "bob": "dembaca"}
rig = gate9.rig
RIG = pytest.mark.parametrize("rig", [OWNERS], indirect=True, ids=["rig"])
TEXT = "TASK: do the thing"
SELF, PEER, PERSON = "n1:alice", "n1:bob", "p:dembaca"


class _Bus:
    name = SELF

    def __init__(self) -> None:
        self.read_for: float | None = None
        self.attested = {SELF}

    def synced_for(self) -> float | None:
        return self.read_for

    def attestation_of(self, agent: str) -> object:
        return object() if agent in self.attested else None


def _port(monkeypatch: pytest.MonkeyPatch, wait: float = 5.0) -> tuple[Any, _Bus]:
    bus = _Bus()
    port = object.__new__(NatsPort)
    port._sender_gave_up = float("-inf")
    monkeypatch.setattr(port, "_live", lambda: bus)
    monkeypatch.setattr(port, "_circle", lambda u: object() if u in bus.attested else None)
    monkeypatch.setattr(nats_port, "is_nats_user", lambda u: u.startswith("n1:"))
    monkeypatch.setattr(nats_port, "SENDER_WAIT_SEC", wait)
    return port, bus


async def _took(port: Any, *ids: str) -> float:
    start = time.monotonic()
    await owners.settle(port, ids)
    return time.monotonic() - start


async def test_a_known_sender_is_judged_at_once_while_presence_is_unread(monkeypatch: pytest.MonkeyPatch) -> None:
    port, bus = _port(monkeypatch)
    bus.attested.add(PEER)
    assert await _took(port, PEER) < 0.05
    assert await _took(port, PERSON) < 0.05  # trusted humans are in the own attestation


async def test_an_unknown_sender_is_waited_for_until_its_record_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    port, bus = _port(monkeypatch)
    asyncio.get_running_loop().call_later(0.2, bus.attested.add, PEER)
    assert 0.15 < await _took(port, PEER) < 2


async def test_without_an_own_attestation_a_person_waits_too(monkeypatch: pytest.MonkeyPatch) -> None:
    port, bus = _port(monkeypatch)
    bus.attested.clear()
    asyncio.get_running_loop().call_later(0.2, bus.attested.add, SELF)
    assert 0.15 < await _took(port, PERSON) < 2


async def test_a_wait_that_ran_out_is_not_added_again_by_the_next_check(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _ = _port(monkeypatch, wait=0.3)
    assert 0.25 < await _took(port, PEER) < 2
    assert await _took(port, PEER) < 0.05
    await asyncio.sleep(0.35)
    assert await _took(port, PEER) > 0.25  # a later post waits again


async def test_an_unknown_sender_just_after_synced_gets_the_grace_and_no_more(monkeypatch: pytest.MonkeyPatch) -> None:
    port, bus = _port(monkeypatch)
    bus.read_for = nats_port.SENDER_GRACE_SEC
    assert await _took(port, PEER) < 0.05
    bus.read_for = 0.0
    asyncio.get_running_loop().call_later(0.2, setattr, bus, "read_for", 1.0)
    assert 0.15 < await _took(port, PEER) < 2


async def test_a_hurried_request_does_not_wait_and_leaves_no_mark_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _ = _port(monkeypatch, wait=0.3)
    go = asyncio.Event()

    async def left_behind() -> float:
        await go.wait()
        return await _took(port, PEER)

    with owners.no_wait():
        task = asyncio.create_task(left_behind())
        assert await _took(port, PEER) < 0.05
    go.set()
    assert await task > 0.25


def test_synced_for_counts_from_the_turn_to_synced() -> None:
    bus = object.__new__(natsbus.NatsBus)
    bus._synced, bus._synced_at = False, 0.0
    assert bus.synced_for() is None
    bus._note_synced()
    first = bus._synced_at
    bus._note_synced()
    assert bus._synced_at == first and bus.synced_for() < 1


def test_the_sync_time_is_noted_before_on_synced_judges_again() -> None:
    """#1401 and #1420: what on_synced judges again must see a fresh sync, so it gets the grace."""
    bus = object.__new__(natsbus.NatsBus)
    bus._synced, bus._synced_at, bus._presence_read = False, 0.0, False
    seen: list[float | None] = []
    bus.on_synced = lambda: seen.append(bus.synced_for())
    bus._replay_read()
    assert len(seen) == 1 and seen[0] is not None and seen[0] < 1


# --- with a real nats-server -------------------------------------------------------------------


async def _identity(rig: Any, name: str) -> None:
    now = int(time.time())
    await rig.admin.publish(f"presence.attest.{name}.v1", json.dumps({
        "v": 1, "agent": name, "home": HOME, "home_owner": "dembaca",
        "owner": {"anchor": "dembaca", "name": "dembaca"},
        "trusted": [{"anchor": "dembaca", "name": "dembaca"}], "cut": False, "iat": now, "exp": now + 3600}).encode())
    await rig.admin.publish(f"presence.dembaca.{name}", json.dumps({"v": 1, "status": "online"}).encode())


async def _hold_presence(rig: Any, name: str, seconds: float) -> None:
    """The server holds the presence consumer back; the posts' consumer delivers at once."""
    cname = f"{name}_presence"
    cfg = (await _api(rig.admin, f"$JS.API.CONSUMER.INFO.PRESENCE.{cname}"))["config"]
    until = time.time() + seconds
    cfg["pause_until"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(until)) + f".{int(until % 1 * 1e6):06d}Z"
    await _api(rig.admin, f"$JS.API.CONSUMER.DELETE.PRESENCE.{cname}")
    await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.PRESENCE.{cname}", {"stream_name": "PRESENCE", "config": cfg})


class _Link:
    """A loopback proxy to the nats-server that can be cut and restored."""

    def __init__(self, url: str) -> None:
        self.host, self.port = url.removeprefix("nats://").split(":")
        self.up = True
        self.writers: list[asyncio.StreamWriter] = []

    async def start(self) -> str:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return f"nats://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    def cut(self) -> None:
        self.up = False
        for w in self.writers:
            w.close()
        self.writers.clear()

    async def _serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        if not self.up:
            w.close()
            return
        sr, sw = await asyncio.open_connection(self.host, int(self.port))
        self.writers += [w, sw]

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(4096):
                    dst.write(data)
                    await dst.drain()
            finally:
                dst.close()

        await asyncio.gather(pipe(r, sw), pipe(sr, w), return_exceptions=True)


async def _session(rig: Any, monkeypatch: pytest.MonkeyPatch, url: str) -> tuple[str, NatsPort, WebSocketInbox]:
    """Alice's session, its own records written, that waits for no presence replay."""
    name = rig.names["alice"]
    await rig.admin.publish(f"presence.directory.{name}.v1", json.dumps(
        {"v": 1, "agent": name, "channels": {HOME: HOME_ID}, "iat": 1, "exp": 2**40}).encode())
    await _identity(rig, name)
    for stream, cname, cfg in _consumer_specs(name, [HOME], {}):
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{cname}", {"stream_name": stream, "config": cfg})
    for key, value in (("CB_NATS_HOMES", HOME), ("CB_TRUSTED_HUMANS", "dembaca"),
                       ("CB_RESPONSIBLE_HUMAN", "dembaca"), ("CB_MM_TEAM", "agents")):
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    for key, value in (("STALE", ""), ("_client", None), ("_inbox", None), ("_client_named", True)):
        monkeypatch.setattr(server, key, value)
    port = NatsPort(NatsSettings(servers=(url,), home=HOME), (HOME,), bus_options={"heartbeat_sec": 0.2})
    client = compose.Remembered(port)
    monkeypatch.setattr(server, "_get_client", lambda: client)
    inbox = WebSocketInbox(client=client, watched_channel_ids={HOME_ID}, source=NatsEvents(port))
    monkeypatch.setattr(server, "_get_inbox", lambda: inbox)
    return name, port, inbox


async def _task_from_bob(rig: Any) -> None:
    await rig.admin.publish(f"bus.ch.{HOME}.{rig.names['bob']}",
                            natsbus.encode(Message("post", f"{TEXT} @{rig.names['alice']}")))
    await rig.admin.flush()


async def _judged(inbox: WebSocketInbox) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            await inbox.ensure_connected()
            break
        except Exception:  # noqa: BLE001 — the bus has no name yet
            await asyncio.sleep(0.01)
    events = await inbox.take(timeout_sec=20, max_events=10)
    items = [i for i in await server._event_items(events) if TEXT in json.dumps(i)]
    assert items, "the TASK never came"
    return items[0]


@RIG
async def test_a_peers_task_judged_before_presence_is_read_waits_for_it(
        rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _identity(rig, rig.names["bob"])
    name, port, inbox = await _session(rig, monkeypatch, rig.url)
    await _hold_presence(rig, name, 1.5)
    start = asyncio.create_task(port.start(rig.logins["alice"], owner="dembaca"))
    try:
        await gate9.until(lambda: port._bus is not None and port._bus.connected)
        assert not port._bus.synced
        post = Post(id="x", user_id=rig.names["bob"], channel_id=HOME_ID, message=TEXT)
        assert await gate.author_classes(server._get_client(), [post]) == [gate.AGENT]
        await asyncio.wait_for(start, 20)
    finally:
        start.cancel()
        await inbox.close()
        await port.stop()


@RIG
async def test_a_peer_that_joined_while_the_connection_was_lost_is_judged_once_read(
        rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    link = _Link(rig.url)
    name, port, inbox = await _session(rig, monkeypatch, await link.start())
    try:
        await asyncio.wait_for(port.start(rig.logins["alice"], owner="dembaca"), 20)
        bus = port._bus
        await gate9.until(lambda: bus.synced)
        await inbox.ensure_connected()
        link.cut()
        await gate9.until(lambda: not bus.connected)
        await _identity(rig, rig.names["bob"])  # bob joins during the gap
        await _task_from_bob(rig)
        await _hold_presence(rig, name, 3)
        link.up = True
        item = await _judged(inbox)
        assert item["from_agent"] and not item.get("foreign"), item
    finally:
        await inbox.close()
        await port.stop()
        link.server.close()
