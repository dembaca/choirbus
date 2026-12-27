"""RT-6.65 step 4 against a real nats-server (CB_TEST_NATS=1): where nothing was lost no ask lapses. A session whose ask
is answered goes off, its person writes on that ask, and it comes back; its connection may be lost or renewed before the
verdict. The reply arrives as from any whole backlog, not `stale`."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from test_backlog_after_name import TICKS, Off, off  # noqa: F401 — the fixture
from test_leave_rejoin_live import HOME, world  # noqa: F401 — its fixture
from test_lost_posts import _drop, _person
from test_natsbus import until
from test_renewal_drain import _renew

from choirbus import asks, nats_port, server


async def _stays(_bus: Any) -> None:
    return None


async def _renewed(bus: Any) -> None:
    _renew(bus)


async def _mentions(count: int) -> list[tuple[bool, bool]]:
    """Of the `count` posts of the person, once they are there: `stale`, `from_trusted_human`. No ask lapsed."""
    got: list[dict[str, Any]] = []
    end = time.monotonic() + 45  # past backlog.SETTLE_SEC
    while len([i for i in got if i["kind"] == "mention"]) < count and time.monotonic() < end:
        got += json.loads(await server.wait_for_events(timeout_sec=1))
    assert not [i for i in got if i["kind"] == "ask_lapsed"]
    return [("stale" in i, i["from_trusted_human"]) for i in got if i["kind"] == "mention"]


@pytest.mark.parametrize("goes", [_stays, _drop, _renewed], ids=["a restart", "then a lost connection", "then a renewal"])
async def test_no_ask_lapses_and_the_reply_is_as_ever(off: Off, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                      goes: Callable[[Any], Awaitable[None]]) -> None:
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
    first = bus._nc
    await goes(bus)
    if goes is not _stays:
        await until(lambda: bus._nc not in (None, first) and bus._connected, timeout=20, what="a new connection")
    held.set()
    assert await _mentions(1) == [(False, True)]
    await until(bus.backlog.settled.is_set, what="the verdict")
    assert bus.backlog.whole and not asks.lapsed(off.w.me, nats_port.post_id(HOME, off.ask))


@pytest.mark.parametrize("goes", [_drop, _renewed], ids=["lost", "renewed"])
async def test_nor_does_one_where_the_connection_goes_while_the_verdict_is_handed_on(
        off: Off, monkeypatch: pytest.MonkeyPatch, goes: Callable[[Any], Awaitable[None]]) -> None:  # noqa: F811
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
    first = bus._nc
    await goes(bus)
    await until(lambda: bus._nc not in (None, first) and bus._connected, timeout=20, what="a new connection")
    assert await _mentions(2) == [(False, True), (False, True)]  # back within seconds: written as if it had been there
    await until(bus.backlog.settled.is_set, what="the verdict")
    assert bus.backlog.whole and not asks.lapsed(off.w.me, nats_port.post_id(HOME, off.ask))
