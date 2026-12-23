"""A post a consumer pushed while a planned renewal unsubscribed comes again, also before the first
handed post (RT-6.36 step 2, #1446).

The consumers push without acks: one the server sent the moment the old connection unsubscribed
counts as delivered and reaches nobody. With a cursor the login service restarts after it; a lane
the host has handled nothing in has none, so the hello carries the marker `@unhandled` and the login
service makes that consumer anew at its own start (consumers/manager.go restartOf). The drop is made exactly: between
the old connection's close and the new login, the admin takes the consumer's push itself."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from test_natsbus import FakeLogin, Rig, _api, _login_service, rig, until  # noqa: F401 — the live fixture

from choirbus import natsbus
from choirbus.natsbus import Event, NatsBus, NatsSettings, PersonEvent

ANCHOR = "a~b"


def _person_post(text: str) -> bytes:
    return json.dumps({"v": 1, "kind": "post", "mm": "0" * 26, "name": "anna", "text": text}).encode()


def _lanes(name: str) -> dict[str, tuple[str, str]]:
    """since key -> (consumer, deliver subject) of bob's three lanes in his home."""
    return {"home": (f"{name}_ch_home", f"deliver.{name}.ch.home"),
            natsbus.HU_SINCE + "home": (f"{name}_hu_home", f"deliver.{name}.hu.home"),
            natsbus.DM_SINCE: (f"{name}_dm", f"deliver.{name}.dm")}


async def _remake(r: Rig, consumer: str, cfg: dict[str, Any]) -> None:
    resp = await r.admin.request(f"$JS.API.CONSUMER.DELETE.BUS.{consumer}", b"", timeout=5)
    assert json.loads(resp.data).get("error", {}).get("err_code") in (None, 10014), resp.data
    await _api(r.admin, f"$JS.API.CONSUMER.CREATE.BUS.{consumer}", {"stream_name": "BUS", "config": cfg})


async def _config(r: Rig, consumer: str) -> dict[str, Any]:
    info = await _api(r.admin, f"$JS.API.CONSUMER.INFO.BUS.{consumer}")
    cfg: dict[str, Any] = info["config"]
    return cfg


async def _first_login(r: Rig, name: str) -> None:
    """What the login service does at a session's first login: every lane's consumer by sequence at
    the stream's next message (startOf)."""
    await _login_service(r.admin, name, ["home"], {})
    people = {"durable_name": f"{name}_hu_home", "deliver_subject": f"deliver.{name}.hu.home",
              "ack_policy": "none", "deliver_policy": "new", "filter_subjects": ["bus.ans.home.*", "bus.hu.home.*"],
              "inactive_threshold": 3_600_000_000_000, "metadata": {"agent": name}}
    await _api(r.admin, f"$JS.API.CONSUMER.CREATE.BUS.{name}_hu_home", {"stream_name": "BUS", "config": people})
    last = int((await _api(r.admin, "$JS.API.STREAM.INFO.BUS"))["state"]["last_seq"])
    for consumer, _ in _lanes(name).values():
        cfg = await _config(r, consumer)
        cfg["deliver_policy"], cfg["opt_start_seq"] = "by_start_sequence", last + 1
        await _remake(r, consumer, cfg)


async def _later_login(r: Rig, name: str, since: dict[str, tuple[int, int]], fresh: bool = False) -> None:
    """A later login (restartOf): a cursor restarts one after it; a lane without one that has
    delivered nothing is kept; one that has, at a new session's login after what it delivered, and
    with the marker at the consumer's own start; else the consumer is kept."""
    marker = since.get(natsbus.UNHANDLED_KEY, (0, 0))[0] > 0
    for key, (consumer, _) in _lanes(name).items():
        info = await _api(r.admin, f"$JS.API.CONSUMER.INFO.BUS.{consumer}")
        cfg: dict[str, Any] = info["config"]
        if key in since:
            start = since[key][0] + 1
        elif int(info["delivered"]["consumer_seq"]) == 0:
            continue
        elif fresh:
            start = int(info["delivered"]["stream_seq"]) + 1
        elif marker and cfg.get("deliver_policy") == "by_start_sequence":
            start = int(cfg["opt_start_seq"])
        else:
            continue
        cfg["deliver_policy"], cfg["opt_start_seq"] = "by_start_sequence", start
        await _remake(r, consumer, cfg)


async def _steal(r: Rig, deliver: str, text: str) -> None:
    """The consumer pushes the post to a subscription that is not the host's and drops it: what the
    server does when the old connection's unsubscribe comes first."""
    got = asyncio.get_running_loop().create_future()

    async def take(msg: Any) -> None:
        if text.encode() in msg.data and not got.done():
            got.set_result(True)

    sub = await r.admin.subscribe(deliver, cb=take)
    try:
        await asyncio.wait_for(got, 5)
    finally:
        await sub.unsubscribe()
        await r.admin.flush()


def _renew(bus: NatsBus) -> None:
    bus._planned = True
    bus._wake.set()


async def _quiet_bob(r: Rig, got: list[str], between: list[Callable[[], Awaitable[None]]]) -> NatsBus:
    """bob, whose later logins first run `between` (the old connection closed, the new not yet
    logged in), then the login service."""
    login, name = r.logins["bob"], r.names["bob"]
    ref: list[NatsBus] = []

    async def at_login(call: int) -> None:
        if call == 1:
            await _first_login(r, name)
            return
        while between:
            await between.pop(0)()
        await _later_login(r, name, ref[0]._hello_since())

    def on_event(ev: Event) -> None:
        got.append(ev.message.text)

    def on_person(ev: PersonEvent) -> None:
        got.append(ev.message.text)

    login.hook = at_login
    bus = NatsBus(NatsSettings(servers=(r.url,), home="home"), login, "bob", on_event, on_person=on_person,
                  heartbeat_sec=0.2)
    ref.append(bus)
    await bus.start()
    r.buses.append(bus)
    await until(lambda: bus._presence_read, timeout=10, what="bob read the presences")
    return bus


async def _renewed(bus: NatsBus) -> None:
    old = bus._nc
    _renew(bus)
    await until(lambda: bus._nc not in (None, old) and bus.connected, timeout=10)


@pytest.mark.parametrize("lane", ["home", natsbus.HU_SINCE + "home", natsbus.DM_SINCE])
async def test_a_post_dropped_at_a_renewal_before_the_first_handed_one_comes_again(
        rig: Rig, lane: str) -> None:  # noqa: F811
    """RT-6.36 step 2 (#1446): on each lane bob has handled nothing yet, the consumer's push at the
    unsubscribe is dropped; it comes at the new connection, once, and nothing from before the
    session does, also not at a further renewal."""
    alice, _ = await rig.agent("alice")
    name = rig.names["bob"]

    async def send(text: str) -> None:
        if lane == "home":
            await alice.post("home", text)
        elif lane == natsbus.DM_SINCE:
            await alice.dm(name, text)
        else:
            await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(text))
            await rig.admin.flush()

    # rig.agent's login service made bob's consumers already: from before his session
    await _login_service(rig.admin, name, ["home"], {})
    await send("old")
    await asyncio.sleep(0.2)

    async def drop() -> None:
        steal = asyncio.create_task(_steal(rig, _lanes(name)[lane][1], "dropped"))
        await asyncio.sleep(0.1)
        await send("dropped")
        await steal

    got: list[str] = []
    between: list[Callable[[], Awaitable[None]]] = [drop]
    bob = await _quiet_bob(rig, got, between)
    assert not got
    await _renewed(bob)
    await until(lambda: "dropped" in got, timeout=10, what=f"the dropped post on {lane}: {got}")
    await _renewed(bob)
    await send("after")
    await until(lambda: "after" in got, timeout=10, what=f"the next post on {lane}: {got}")
    await asyncio.sleep(0.3)
    assert got == ["dropped", "after"]


def test_the_marker_comes_only_at_a_later_login_and_costs_only_its_bytes() -> None:
    """#1446: a new session's first hello carries no marker; a later one, with home and ten guest
    channels none of which has handed anything, grows by the marker's bytes alone, not by a key per
    lane (#1447: the CONNECT has a size limit)."""
    guests = tuple(f"guest-channel-{i:02d}" for i in range(10))
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=guests), FakeLogin(), "bob",
                  lambda ev: None)
    first = bus._hello_since()
    assert natsbus.UNHANDLED_KEY not in first
    bus._presence_read = True
    later = bus._hello_since()
    assert later == {natsbus.UNHANDLED_KEY: (1, 0)}
    without = natsbus.build_hello("T", "home", guests, False, first)
    marked = natsbus.build_hello("T", "home", guests, False, later)
    assert len(marked) - len(without) == len(',"since":{"@unhandled":1}')
    # a lane with a cursor stays as it was; the marker covers only what is still missing
    bus._last_seq["home"], bus._last_time["home"] = 7, 1
    assert bus._hello_since() == {"home": (7, 1), natsbus.UNHANDLED_KEY: (1, 0)}


@pytest.mark.parametrize("lane", ["home", natsbus.HU_SINCE + "home", natsbus.DM_SINCE])
async def test_a_post_an_earlier_process_handled_does_not_come_again_at_the_next_ones_renewal(
        rig: Rig, lane: str) -> None:  # noqa: F811
    """#1446: process 1 of bob's session handles a post and ends; process 2 of the same name (an
    `/mcp` reconnect) starts with `@presence`, stays quiet on that lane, and renews with the marker:
    the post does not come again, and the next one comes once."""
    alice, _ = await rig.agent("alice")
    name, login = rig.names["bob"], rig.logins["bob"]
    await _login_service(rig.admin, name, ["home"], {})
    current: list[NatsBus] = []
    got: list[str] = []

    async def at_login(call: int) -> None:
        bus = current[-1]
        if call == 1:
            await _first_login(rig, name)
            return
        await _later_login(rig, name, bus._hello_since(), fresh=not bus._presence_read)

    async def process() -> NatsBus:
        bus = NatsBus(NatsSettings(servers=(rig.url,), home="home"), login, "bob",
                      lambda ev: got.append(ev.message.text),
                      on_person=lambda ev: got.append(ev.message.text), heartbeat_sec=0.2)
        current.append(bus)
        await bus.start()
        await until(lambda: bus._presence_read, timeout=10, what="the presences read")
        return bus

    async def send(text: str) -> None:
        if lane == "home":
            await alice.post("home", text)
        elif lane == natsbus.DM_SINCE:
            await alice.dm(name, text)
        else:
            await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(text))
            await rig.admin.flush()

    login.hook = at_login
    first = await process()
    await send("handled by process 1")
    await until(lambda: got == ["handled by process 1"], timeout=10, what=f"process 1's post: {got}")
    await first.stop()
    got.clear()
    second = await process()
    rig.buses.append(second)
    await asyncio.sleep(0.3)
    await _renewed(second)
    await asyncio.sleep(0.5)
    assert got == [], f"process 1's post came again: {got}"
    await send("next")
    await until(lambda: "next" in got, timeout=10, what=f"the next post: {got}")
    await asyncio.sleep(0.3)
    assert got == ["next"]
