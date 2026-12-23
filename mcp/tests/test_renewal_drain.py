"""A planned renewal hands over what the old connection already received (RT-6.36 step 2, #1348).

The consumers push without acks and move on as they send, so a message whose handler was still
queued at the close was gone. A renewal ends the delivery first and lets the handlers finish; the
durable consumers keep their position while nobody listens."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest
from test_natsbus import Rig, _api, _login_service, rig, until  # noqa: F401 — the live fixture

from choirbus import natsbus
from choirbus.natsbus import Event, NatsBus, NatsSettings, PersonEvent

ANCHOR = "a~b"


def _person_post(n: int) -> bytes:
    return json.dumps({"v": 1, "kind": "post", "mm": f"{n:026d}", "name": "anna", "text": f"p{n}"}).encode()


async def _people_consumer(r: Rig, name: str) -> None:
    """`<name>_hu_home` as the login service makes it (consumers/manager.go): new posts, no ack."""
    cfg = {"durable_name": f"{name}_hu_home", "deliver_subject": f"deliver.{name}.hu.home", "ack_policy": "none",
           "deliver_policy": "new", "filter_subjects": ["bus.ans.home.*", "bus.hu.home.*"],
           "inactive_threshold": 3_600_000_000_000, "metadata": {"agent": name}}
    await _api(r.admin, f"$JS.API.CONSUMER.CREATE.BUS.{name}_hu_home", {"stream_name": "BUS", "config": cfg})


async def _slow_bob(r: Rig, wait: float, got: list[str]) -> NatsBus:
    """bob's bus with handlers that take `wait` seconds for each post, an agent's or a person's."""
    login, name = r.logins["bob"], r.names["bob"]

    async def on_event(ev: Event) -> None:
        await asyncio.sleep(wait)
        got.append(ev.message.text)

    async def on_person(ev: PersonEvent) -> None:
        await asyncio.sleep(wait)
        got.append(ev.message.text)

    ref: list[NatsBus] = []

    async def at_login(call: int) -> None:  # what the login service does at each login
        since = ref[0].since() if ref else {}
        await _login_service(r.admin, name, ["home"], since)
        await _people_consumer(r, name)

    login.hook = at_login
    bus = NatsBus(NatsSettings(servers=(r.url,), home="home"), login, "bob", on_event, on_person=on_person,
                  heartbeat_sec=0.2)
    ref.append(bus)
    await bus.start()
    r.buses.append(bus)
    return bus


async def test_the_answer_of_a_request_under_way_is_not_drained(rig: Rig) -> None:  # noqa: F811
    """A request to the bridge waits on a subscription of its own (requests.request): the drain ends
    the feeds and leaves it, so an answer that comes before the close still arrives."""
    bus = await _slow_bob(rig, 0, [])
    got: list[bytes] = []

    async def on_answer(msg: Any) -> None:
        got.append(msg.data)

    nc: Any = bus._nc
    await nc.subscribe(f"deliver.{bus.name}.req.r1", cb=on_answer)
    assert await bus._drain_feeds() == []
    assert [s.subject for s in nc._subs.values()] == [f"deliver.{bus.name}.req.r1"]
    await rig.admin.publish(f"deliver.{bus.name}.req.r1", b"answer")
    await until(lambda: got == [b"answer"], what="the answer")


def _renew(bus: NatsBus) -> None:
    """What _renew_after does when the credential is about to expire."""
    bus._planned = True
    bus._wake.set()


async def _position(r: Rig, consumer: str) -> int:
    info: dict[str, Any] = await _api(r.admin, f"$JS.API.CONSUMER.INFO.BUS.{consumer}")
    return int(info["delivered"]["stream_seq"])


async def test_a_renewal_lets_the_queued_handlers_finish(rig: Rig) -> None:  # noqa: F811
    """Posts of agents and people pushed to the old connection, their handlers still queued and
    nothing handed yet (so no `since` to restart from), all arrive once and in order."""
    alice, _ = await rig.agent("alice")
    got: list[str] = []
    bob = await _slow_bob(rig, 0.05, got)
    for i in range(8):
        await alice.post("home", f"a{i}")
        await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(i))
    await rig.admin.flush()
    old = bob._nc
    assert old is not None
    assert len(got) < 16, "the handlers are not slow enough to be caught by the renewal"
    _renew(bob)
    await until(lambda: bob._nc is not old and bob.connected, timeout=10)
    await alice.post("home", "a8")
    await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(8))
    await until(lambda: "a8" in got and "p8" in got, timeout=10)
    assert [t for t in got if t[0] == "a"] == [f"a{i}" for i in range(9)]
    assert [t for t in got if t[0] == "p"] == [f"p{i}" for i in range(9)]


async def test_the_durable_consumers_keep_their_position_while_the_renewal_is_away(rig: Rig) -> None:  # noqa: F811
    """What is posted between the end of the delivery and the new connection waits in the stream:
    the consumer's position stays, and the new connection gets it."""
    alice, _ = await rig.agent("alice")
    got: list[str] = []
    bob = await _slow_bob(rig, 0.0, got)
    name = rig.names["bob"]
    before = {c: await _position(rig, f"{name}_{c}") for c in ("ch_home", "hu_home")}
    login, inner = rig.logins["bob"], rig.logins["bob"].hook
    assert inner is not None

    async def at_login(call: int) -> None:
        # the old connection is closed, the new one not open
        await alice.post("home", "a0")
        await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(0))
        await rig.admin.flush()
        await asyncio.sleep(0.2)
        assert {c: await _position(rig, f"{name}_{c}") for c in before} == before
        await inner(call)

    login.hook = at_login
    _renew(bob)
    await until(lambda: "a0" in got and "p0" in got, timeout=10)
    assert sorted(got) == ["a0", "p0"]


async def test_many_renewals_under_load_lose_and_repeat_nothing(rig: Rig) -> None:  # noqa: F811
    alice, _ = await rig.agent("alice")
    got: list[str] = []
    bob = await _slow_bob(rig, 0.004, got)
    sent: list[str] = []
    stop = asyncio.Event()

    async def talk() -> None:
        i = 0
        while not stop.is_set():
            await alice.post("home", f"a{i}")
            await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(i))
            sent.extend((f"a{i}", f"p{i}"))
            i += 1
            await asyncio.sleep(0.005)

    talker = asyncio.create_task(talk())
    for _ in range(6):
        old = bob._nc
        await asyncio.sleep(0.15)
        _renew(bob)
        await until(lambda old=old: bob._nc not in (None, old) and bob.connected, timeout=10)  # type: ignore[misc]
    stop.set()
    await talker
    await rig.admin.flush()
    await until(lambda: len(got) >= len(sent), timeout=20, what=f"{len(got)} of {len(sent)}")
    await asyncio.sleep(0.2)
    for kind in "ap":
        assert [t for t in got if t[0] == kind] == [t for t in sent if t[0] == kind]


async def test_a_handler_that_never_ends_holds_the_renewal_up_only_for_a_while(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    monkeypatch.setattr(natsbus, "DRAIN_SEC", 0.3)
    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    alice, _ = await rig.agent("alice")
    bob = await _slow_bob(rig, 3600, [])
    await alice.post("home", "stuck")
    await asyncio.sleep(0.2)
    old = bob._nc
    _renew(bob)
    await until(lambda: bob._nc not in (None, old) and bob.connected, timeout=5)
    assert "still busy" in caplog.text


async def test_a_handler_that_posts_does_not_block_the_renewal(rig: Rig) -> None:  # noqa: F811
    """The drain holds no send lock: a queued handler that sends itself finishes too."""
    alice, a_ev = await rig.agent("alice")
    got: list[str] = []
    bob = await _slow_bob(rig, 0.0, got)

    async def answer(ev: Event) -> None:
        if ev.sender == alice.name:
            await asyncio.sleep(0.05)
            await bob.post("home", f"re {ev.message.text}")

    bob._on_event = answer
    for i in range(4):
        await alice.post("home", f"a{i}")
    old = bob._nc
    _renew(bob)
    await until(lambda: bob._nc not in (None, old) and bob.connected, timeout=4)
    await until(lambda: len([e for e in a_ev if e.sender == bob.name]) == 4, timeout=5)
