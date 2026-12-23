"""#1401 reproduction (uncommitted): a fresh session, a same-owner peer's TASK already waiting in
its consumer, the peer's presence and attestation in PRESENCE. Judged by server.wait_for_events."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import pytest

import test_planb_gate9_audit as gate9
from test_natsbus import _api, _consumer_specs
from test_planb_gate9_audit import HOME, HOME_ID

from choirbus import compose, natsbus, server
from choirbus.nats_port import NatsEvents, NatsPort
from choirbus.natsbus import Message, NatsSettings
from choirbus.websocket_inbox import WebSocketInbox

OWNERS = {"alice": "dembaca", "bob": "dembaca"}
pytestmark = pytest.mark.parametrize("rig", [OWNERS], indirect=True, ids=["rig"])
rig = gate9.rig
TEXT = "TASK: do the thing"
RUNS = int(os.environ.get("RUNS", "1"))


async def _slow_link(url: str, bytes_per_sec: float) -> tuple[asyncio.Server, str]:
    """A loopback TCP proxy that paces what the server sends (a slow WAN link), 1400 bytes a step."""
    host, port = url.removeprefix("nats://").split(":")

    async def serve(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        sr, sw = await asyncio.open_connection(host, int(port))

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter, rate: float) -> None:
            try:
                while data := await src.read(1400):
                    dst.write(data)
                    await dst.drain()
                    if rate:
                        await asyncio.sleep(len(data) / rate)
            finally:
                dst.close()

        await asyncio.gather(pipe(r, sw, 0), pipe(sr, w, bytes_per_sec), return_exceptions=True)

    server_ = await asyncio.start_server(serve, "127.0.0.1", 0)
    return server_, f"nats://127.0.0.1:{server_.sockets[0].getsockname()[1]}"


async def _identity(rig: Any, name: str) -> None:
    """The peer's attestation (written at its login, so before it can post) and its presence."""
    now = int(time.time())
    await rig.admin.publish(f"presence.attest.{name}.v1", json.dumps({
        "v": 1, "agent": name, "home": HOME, "home_owner": "dembaca",
        "owner": {"anchor": "dembaca", "name": "dembaca"},
        "trusted": [{"anchor": "dembaca", "name": "dembaca"}], "cut": False, "iat": now, "exp": now + 3600}).encode())
    await rig.admin.publish(f"presence.dembaca.{name}", json.dumps({"v": 1, "status": "online"}).encode())


CASES = [("ch", 0, 0), ("ch", 2000, 0), ("ch", 0, 1.0), ("ch", 2000, 1.0),
         ("dm", 0, 0), ("dm", 2000, 0), ("dm", 0, 1.0)]
if os.environ.get("SWEEP"):
    CASES = [(lane, int(n), 0) for lane in ("ch", "dm") for n in os.environ["SWEEP"].split(",")]


@pytest.mark.parametrize("run", range(RUNS))
@pytest.mark.parametrize("lane,others,pause", CASES)
async def test_a_peers_waiting_task_is_no_request(
        rig: Any, monkeypatch: pytest.MonkeyPatch, run: int, lane: str, others: int, pause: float) -> None:
    async def before(name: str) -> None:
        bob = rig.names["bob"]
        subject = f"bus.ch.{HOME}.{bob}" if lane == "ch" else f"bus.dm.{name}.{bob}"
        await rig.admin.publish(subject, natsbus.encode(Message("post", f"{TEXT} @{name}")))
        await rig.admin.flush()
        if pause:  # ARTIFICIAL: the server holds the presence consumer back; BUS delivers at once
            cname = f"{name}_presence"
            cfg = (await _api(rig.admin, f"$JS.API.CONSUMER.INFO.PRESENCE.{cname}"))["config"]
            until_ = time.time() + pause
            cfg["pause_until"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(until_)) + f".{int(until_ % 1 * 1e6):06d}Z"
            await _api(rig.admin, f"$JS.API.CONSUMER.DELETE.PRESENCE.{cname}")
            await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.PRESENCE.{cname}", {"stream_name": "PRESENCE", "config": cfg})

    # the session as test_planb_gate9_audit.switched sets it up, but WITHOUT its `until(bus.synced)`:
    # the server waits for no presence replay, it judges when the event is taken
    name = rig.names["alice"]
    bob = rig.names["bob"]
    make_first = os.environ.get("CONSUMERS") == "first"
    dir_first = os.environ.get("DIR") == "first"

    async def consumers() -> None:  # this login
        for stream, cname, cfg in _consumer_specs(name, [HOME], {}):
            await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{cname}", {"stream_name": stream, "config": cfg})

    async def directory() -> None:  # written at this login
        await rig.admin.publish(f"presence.directory.{name}.v1", json.dumps(
            {"v": 1, "agent": name, "channels": {HOME: HOME_ID}, "iat": 1, "exp": 2**40}).encode())

    if make_first:
        await consumers()
    if dir_first:  # the sender's records newer than this session's channel record
        await directory()
        await _identity(rig, name)
    for i in range(others):  # the rest of the home, older in the stream than the sender
        await _identity(rig, f"x{i:024d}")
    await _identity(rig, bob)  # written at the sender's login and by its heartbeat
    if not dir_first:
        await directory()
        await _identity(rig, name)
    await rig.admin.flush()
    if not make_first:
        await consumers()
    await before(name)
    for key, value in (("CB_NATS_HOMES", HOME), ("CB_TRUSTED_HUMANS", "dembaca"),
                       ("CB_RESPONSIBLE_HUMAN", "dembaca"), ("CB_MM_TEAM", "agents")):
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    for key, value in (("STALE", ""), ("_client", None), ("_inbox", None), ("_client_named", True)):
        monkeypatch.setattr(server, key, value)
    url, proxy = rig.url, None
    if kbit := int(os.environ.get("KBIT", "0")):
        proxy, url = await _slow_link(rig.url, kbit * 125)
    port = NatsPort(NatsSettings(servers=(url,), home=HOME), (HOME,), bus_options={"heartbeat_sec": 0.2})
    client = compose.Remembered(port)
    monkeypatch.setattr(server, "_get_client", lambda: client)
    inbox = WebSocketInbox(client=client, watched_channel_ids={HOME_ID}, source=NatsEvents(port))
    monkeypatch.setattr(server, "_get_inbox", lambda: inbox)
    queue = port.subscribe()  # only to see that the port heard the TASK at all

    async def listener() -> tuple[Any, ...]:  # as the channel listener: judges as events arrive
        while True:  # the server's next call tries again while the bus has no name yet
            try:
                await inbox.ensure_connected()
                break
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.001)
        events = await inbox.take(timeout_sec=15, max_events=10)
        bus = port._bus
        if os.environ.get("WAITSYNC"):  # the proposed fix, tried in the test: judge only once read
            end = time.monotonic() + 5
            while not bus.synced and time.monotonic() < end:
                await asyncio.sleep(0.005)
        had = bus.attestation_of(rig.names["bob"]) is not None
        return events, bus, bus.synced, had, queue.qsize(), await server._event_items(events)

    heard_task = asyncio.create_task(listener())
    start = asyncio.create_task(port.start(rig.logins["alice"], owner="dembaca"))  # as the lifespan does
    try:
        events, bus, synced, had, heard, judged = await asyncio.wait_for(heard_task, 30)
        await asyncio.wait_for(start, 20)
        items = [i for i in judged if TEXT in json.dumps(i)]
        assert items, f"the TASK never came (port heard {heard} events)"
        got = {k: items[0].get(k) for k in ("kind", "from_agent", "foreign", "owner", "owner_reason")}
        print("RESULT", lane, others, pause, "foreign" if got["foreign"] else "peer", got, "synced_at_take", synced, "peer_attest_at_take", had)
        t0 = time.monotonic()
        synced_first = bus.synced
        while bus.attestation_of(rig.names["bob"]) is None and time.monotonic() - t0 < 3:
            await asyncio.sleep(0.001)
        print("LATE_MS", round((time.monotonic() - t0) * 1000))
        print("LATER", lane, others, pause, "attest", bus.attestation_of(rig.names["bob"]) is not None,
              "records_seen", len(bus._presence), "foreign", bool((await server._event_items(events))[0].get("foreign")))
        assert not got["foreign"], got
    finally:
        for t in (start, heard_task):
            t.cancel()
        await inbox.close()
        await port.stop()
        if proxy is not None:
            proxy.close()
