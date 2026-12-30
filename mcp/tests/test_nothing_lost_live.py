"""RT-6.65 step 4 against a real nats-server (CB_TEST_NATS=1): where nothing was lost no ask lapses. A session whose ask
is answered goes off, its person writes on that ask, and it comes back; its connection may be lost or renewed before the
verdict, while it is handed on or right after it, once or twice in a row. The reply arrives as from any whole backlog, not
`stale`. Where a delivery went to another connection, the ask lapses."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
import test_leave_rejoin_live
from test_backlog_after_name import TICKS, Off, off  # noqa: F401 — the fixture
from test_leave_rejoin_live import HOME, world  # noqa: F401 — its fixture
from test_lost_posts import _drop, _person
from test_natsbus import until
from test_renewal_drain import _renew

from choirbus import asks, backlog, nats_port, server


async def _stays(_bus: Any) -> None:
    return None


async def _renewed(bus: Any) -> None:
    _renew(bus)


async def _goes(bus: Any, goes: Callable[[Any], Awaitable[None]], times: int) -> None:
    """The connection goes `times` in a row, and each time the next one is there."""
    for _ in range(times):
        was = bus._nc
        await goes(bus)
        await until(lambda was=was: bus._nc not in (None, was) and bus._connected, timeout=20,  # type: ignore[misc]
                    what="a new connection")


async def _mentions(count: int) -> list[tuple[bool, bool]]:
    """Of the `count` posts of the person, once they are there: `stale`, `from_trusted_human`. No ask lapsed."""
    got: list[dict[str, Any]] = []
    end = time.monotonic() + 45  # past backlog.SETTLE_SEC
    while len([i for i in got if i["kind"] == "mention"]) < count and time.monotonic() < end:
        got += json.loads(await server.wait_for_events(timeout_sec=1))
    assert not [i for i in got if i["kind"] == "ask_lapsed"]
    return [("stale" in i, i["from_trusted_human"]) for i in got if i["kind"] == "mention"]


TWICE = pytest.mark.parametrize("times", [1, 2], ids=["once", "twice"])


@pytest.mark.parametrize(("goes", "times"), [(_stays, 0), (_drop, 1), (_drop, 2), (_renewed, 1), (_renewed, 2)],
                         ids=["a restart", "then a lost connection", "lost twice", "then a renewal", "renewed twice"])
async def test_no_ask_lapses_and_the_reply_is_as_ever(off: Off, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                      goes: Callable[[Any], Awaitable[None]], times: int) -> None:
    await off.logged_in()
    await off.says("chat")
    (yes,) = await off.answers(10)
    assert yes["answer"] == "yes"
    await off.w.leave()
    await _person(off.w.rig, HOME, {"kind": "post", "mm": "r" * 26, "root": off.ask, "text": f"@{off.w.me} thanks"})
    port = off.w.port
    known, held = port.asks_known, asyncio.Event()  # the verdict waits until the connection went and came
    assert known is not None
    real = nats_port.natsbus.NatsBus._knows_asks

    async def knows(bus: Any) -> None:
        await held.wait()
        await real(bus)

    monkeypatch.setattr(nats_port.natsbus.NatsBus, "_knows_asks", knows)
    await off.w.back()
    bus = port._bus
    assert bus is not None and bus.backlog is not None
    await asyncio.sleep(TICKS)
    await _goes(bus, goes, times)
    held.set()
    assert await _mentions(1) == [(False, True)]
    await until(bus.backlog.settled.is_set, what="the verdict")
    assert bus.backlog.whole and not asks.lapsed(off.w.me, nats_port.post_id(HOME, off.ask))


@TWICE
@pytest.mark.parametrize("goes", [_drop, _renewed], ids=["lost", "renewed"])
async def test_nor_does_one_where_the_connection_goes_while_the_verdict_is_handed_on(
        off: Off, monkeypatch: pytest.MonkeyPatch, goes: Callable[[Any], Awaitable[None]], times: int) -> None:  # noqa: F811
    """The next login's consumer begins with what was handed on before: a repeat, and its number 1 all the same."""
    await off.logged_in()
    await off.says("chat")
    assert len(await off.answers(10)) == 1
    await off.w.leave()
    await _person(off.w.rig, HOME, {"kind": "post", "mm": "q" * 26, "text": f"@{off.w.me} hello"})
    await _person(off.w.rig, HOME, {"kind": "post", "mm": "r" * 26, "root": off.ask, "text": f"@{off.w.me} thanks"})
    port, on_its_way = off.w.port, asyncio.Event()
    real = type(port)._on_person

    async def slow(self: Any, ev: Any) -> None:
        if not on_its_way.is_set():
            on_its_way.set()
            await asyncio.sleep(1.5)
        await real(self, ev)

    monkeypatch.setattr(type(port), "_on_person", slow)
    await off.w.back()
    await asyncio.wait_for(on_its_way.wait(), 20)
    bus = port._bus
    assert bus is not None and bus.backlog is not None
    await _goes(bus, goes, times)
    assert await _mentions(2) == [(False, True), (False, True)]  # back within seconds: written as if it had been there
    await until(bus.backlog.settled.is_set, what="the verdict")
    assert bus.backlog.whole and not asks.lapsed(off.w.me, nats_port.post_id(HOME, off.ask))


@TWICE
@pytest.mark.parametrize("goes", [_drop, _renewed], ids=["lost", "renewed"])
async def test_nor_right_after_the_verdict(off: Off, goes: Callable[[Any], Awaitable[None]], times: int) -> None:  # noqa: F811
    """The next login's hello goes by the bus's cursor; what comes then is live."""
    await off.logged_in()
    await off.says("chat")
    assert len(await off.answers(10)) == 1
    await off.w.leave()
    await _person(off.w.rig, HOME, {"kind": "post", "mm": "r" * 26, "root": off.ask, "text": f"@{off.w.me} thanks"})
    await off.w.back()
    bus = off.w.port._bus
    assert bus is not None and bus.backlog is not None
    await until(bus.backlog.settled.is_set, timeout=20, what="the verdict")
    await _goes(bus, goes, times)
    await _person(off.w.rig, HOME, {"kind": "post", "mm": "q" * 26, "root": off.ask, "text": f"@{off.w.me} and more"})
    assert await _mentions(2) == [(False, True), (False, True)]
    assert bus.backlog.whole and not asks.lapsed(off.w.me, nats_port.post_id(HOME, off.ask))


# --- something was lost, and nobody knows -----------------------------------------------------------------

async def _lapses(off: Off, seconds: float) -> bool:  # noqa: F811
    end, got = time.monotonic() + seconds, []
    while not got and time.monotonic() < end:
        got = [i for i in json.loads(await server.wait_for_events(timeout_sec=0.5)) if i["kind"] == "ask_lapsed"]
    assert bool(got) == asks.lapsed(off.w.me, nats_port.post_id(HOME, off.ask))
    return bool(got)


@pytest.mark.parametrize("logins", [1, 9], ids=["once", "at every login"])
async def test_where_a_delivery_went_to_another_connection_it_is_read_again_or_the_ask_lapses(
        off: Off, monkeypatch: pytest.MonkeyPatch, logins: int) -> None:  # noqa: F811
    """The server counts a connection of the session before still alive as the login makes the consumer anew. The first
    number that comes is not 1, so the channel is read again (RT-6.35 step 3a); where that misses them too, the ask
    lapses."""
    monkeypatch.setattr(backlog, "SETTLE_SEC", 5.0)
    await off.logged_in()
    await off.says("chat")
    assert len(await off.answers(10)) == 1
    await off.w.leave()
    await _person(off.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": "eyes", "ref": off.ask})
    admin, dead, real = off.w.rig.admin, [], off.w.auth.at_login

    async def at_login(call: int) -> None:
        async def took(msg: Any) -> None:
            dead.append(msg.reply)

        before = len(dead)
        if off.w.port._bus is None or before >= 2 * logins:
            return await real(call)
        sub = await admin.subscribe(f"deliver.{off.w.me}.hu.{HOME}", cb=took)
        await admin.flush()
        await real(call)
        await until(lambda: len(dead) == before + (3 if before else 2), what="what the other connection gets")
        await sub.unsubscribe()
        await admin.flush()

    monkeypatch.setattr(off.w.rig.logins["alice"], "hook", at_login)
    await off.w.back()
    assert [int(reply.split(".")[6]) for reply in dead] == [1, 2]
    await _person(off.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": "tada", "ref": off.ask})
    assert await _lapses(off, 15) == (logins > 1)
    assert len(dead) == (2 if logins == 1 else 5)
    assert off.w.port._bus is not None and off.w.port._bus.backlog is not None
    assert off.w.port._bus.backlog.whole == (logins == 1)


@pytest.mark.parametrize("late", [False, True], ids=["in time", "after the verdict"])
async def test_so_it_does_where_the_logins_record_says_the_stream_lost_the_start(
        off: Off, monkeypatch: pytest.MonkeyPatch, late: bool) -> None:  # noqa: F811
    monkeypatch.setattr(backlog, "SETTLE_SEC", 3.0)
    await off.logged_in()
    await off.says("chat")
    assert len(await off.answers(10)) == 1
    await off.w.leave()

    async def answers(held: backlog.Backlog, before: str) -> None:
        await until(lambda: held.cuts_id not in ("", before), timeout=3, what="the hello's cuts")
        body = {"for": held.cuts_id, "channels": [HOME]}
        if late:
            await until(held.settled.is_set, timeout=10, what="the verdict")
            assert not asks.lapsed(off.w.me, nats_port.post_id(HOME, off.ask))
        await test_leave_rejoin_live._channel_record(off.w.rig.admin, off.w.me, body)

    monkeypatch.setattr(off.w.auth, "_cuts_answered", answers)
    await off.w.back()
    assert await _lapses(off, 15)


async def test_by_a_login_service_that_keeps_the_consumer_none_does(off: Off, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """One before 0.132.0 ignores the hello's start and answers with no record: the consumer's numbers go on."""
    monkeypatch.setattr(backlog, "SETTLE_SEC", 3.0)
    monkeypatch.setattr(nats_port.natsbus, "RECORD_WAIT_SEC", 0.2)
    await off.logged_in()
    await off.says("chat")
    assert len(await off.answers(10)) == 1
    await off.w.leave()
    port, auth, held = off.w.port, off.w.auth, asyncio.Event()
    real, delete, api = nats_port.natsbus.NatsBus._knows_asks, auth._delete, test_leave_rejoin_live._api
    made: list[str] = []

    async def knows(bus: Any) -> None:
        await held.wait()
        await real(bus)

    async def kept(stream: str, name: str) -> None:
        if name not in made:
            await delete(stream, name)

    async def makes(admin: Any, subject: str, body: Any = None) -> Any:
        name = subject.rpartition(".")[2]
        if ".CONSUMER.CREATE." in subject and "_hu_" in name:
            if name in made:
                return None
            made.append(name)
        return await api(admin, subject, body)

    async def says_nothing(_held: Any, _before: str) -> None:
        return None

    monkeypatch.setattr(nats_port.natsbus.NatsBus, "_knows_asks", knows)
    monkeypatch.setattr(auth, "_delete", kept)
    monkeypatch.setattr(auth, "_cuts_answered", says_nothing)
    monkeypatch.setattr(test_leave_rejoin_live, "_api", makes)
    await off.w.back()
    bus = port._bus
    assert bus is not None and bus.backlog is not None
    await _person(off.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": "eyes", "ref": off.ask})
    await asyncio.sleep(TICKS)
    await _goes(bus, _renewed, 1)
    await _person(off.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": "tada", "ref": off.ask})
    await until(lambda: bus.backlog._chans[HOME].missed, what="a number that went on")  # type: ignore[union-attr]
    held.set()
    assert not await _lapses(off, 6)
    assert bus.backlog.settled.is_set() and not bus.backlog.whole
