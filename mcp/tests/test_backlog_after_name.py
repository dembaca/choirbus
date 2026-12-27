"""RT-6.65 step 4 against a real nats-server (CB_TEST_NATS=1): what a person did about the session's asks is judged
only once the session has its name and can read its asks, whether it was read back or came live meanwhile.

Real: server._nats_start with the port, the bus, its backlog, its durable consumers and marks file, the asks file, the
inbox and wait_for_events. Stood in: the login and its service, the bridge (test_leave_rejoin_live). The start is held
where it reads the channel directory, after the login and before the session has its name, until `named` is set.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from test_leave_rejoin_live import HOME, World, world  # noqa: F401 — the live session, a fixture
from test_lost_posts import _person
from test_natsbus import until

from choirbus import asks, backlog, compose, identity, nats_port, natsbus, server, stats
from choirbus.nats_port import NatsPort

TICKS = 4 * natsbus.BACKLOG_TICK_SEC  # in which a verdict that waits for nothing has been given


async def stored(w: World, after: int, count: int = 1) -> int:
    """The stream's last place once it holds `count` messages past `after`: a publish returns before it is stored."""
    end = time.monotonic() + 5
    while (last := await w.auth._last()) < after + count:
        assert time.monotonic() < end, f"the stream holds {last}, not {after + count}"
        await asyncio.sleep(0.01)
    return last


class Off:
    """alice's session is off with one open ask; its next start is held before it has its name."""

    def __init__(self, w: World, monkeypatch: pytest.MonkeyPatch) -> None:
        self.w, self.named, self.ask = w, asyncio.Event(), 0
        real: Callable[[NatsPort], Awaitable[dict[str, str]]] = NatsPort.resolve

        async def resolve(port: NatsPort) -> dict[str, str]:
            await self.named.wait()
            return await real(port)

        monkeypatch.setattr(NatsPort, "resolve", resolve)

    async def asks(self) -> None:
        before = await self.w.auth._last()
        for _ in range(2):  # a start of 0, before the stream's first message, is never whole
            await self.w.rig.admin.publish(f"bus.ch.{HOME}.{self.w.me}", b"{}")
        await self.w.rig.admin.flush()
        self.ask = await stored(self.w, before, 2)
        pid = nats_port.post_id(HOME, self.ask)
        asks.add(self.w.me, pid, "dembaca", pid, title="Merge?", answers=["yes", "no"], kind="approval",
                 at=time.time() - 60)

    async def says(self, how: str) -> int:
        """A person answers the ask `how`: the answer's place in the stream."""
        before = await self.w.auth._last()
        if how == "console":
            (ask,) = _asks_of(self.w.me)
            body = {"v": 1, "kind": "answer", "ask": self.ask, "choice": "go",
                    "card": natsbus.ask_card_sha256(ask), "name": "dembaca"}
            await self.w.rig.admin.publish(f"bus.ans.{HOME}.dembaca", json.dumps(body).encode())
            await self.w.rig.admin.flush()
        else:
            await _person(self.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": "+1", "ref": self.ask})
        return await stored(self.w, before)

    async def logged_in(self) -> None:
        """The start as far as it goes without the name, and longer than a verdict takes."""
        server._start_nats()
        port = self.w.port
        await until(lambda: port._bus is not None and port._bus._connected, timeout=20, what="the login")  # type: ignore[attr-defined]
        assert not stats.bot_id()
        await asyncio.sleep(TICKS)

    async def answers(self, seconds: float = 3.0) -> list[dict[str, Any]]:
        """The answers to the ask that reach the agent once the session has its name."""
        self.named.set()
        await self.w.up()
        got: list[dict[str, Any]] = []
        end = time.monotonic() + seconds
        while not got and (left := end - time.monotonic()) > 0:
            items = json.loads(await server.wait_for_events(timeout_sec=left))
            got += [i for i in items if i.get("ask") == nats_port.post_id(HOME, self.ask)]
        return got


def _asks_of(me: str) -> list[natsbus.OpenAsk]:
    """The record of the open asks as the process that asked published it, for the console's card."""
    stats.set_user(me)
    try:
        return server._open_asks()
    finally:
        stats.set_user("")


@pytest.fixture
async def off(world: World, monkeypatch: pytest.MonkeyPatch) -> Off:  # noqa: F811 — the fixture
    identity.reset()
    stats.set_user("")
    o = Off(world, monkeypatch)
    await o.asks()
    return o


@pytest.mark.parametrize("how", ["chat", "console"])
async def test_the_backlog_is_handed_on_only_once_the_session_knows_its_own_asks(off: Off, how: str) -> None:
    """RT-6.65 step 4: the verdict is sure before the session has its name; it waits for the name."""
    await off.says(how)
    await off.logged_in()
    held = off.w.port._bus.backlog  # type: ignore[union-attr]
    assert held is not None and not held.settled.is_set()
    (got,) = await off.answers()
    assert (got["answer"], got["from_trusted_human"]) == ("yes", True)
    await until(held.settled.is_set, what="the verdict")
    assert held.whole


@pytest.mark.parametrize("how", ["chat", "console"])
@pytest.mark.parametrize("start", ["with", "without"])
async def test_an_answer_given_before_the_name_waits_too(off: Off, monkeypatch: pytest.MonkeyPatch, how: str,
                                                          start: str) -> None:
    """RT-6.65 step 4: a live answer between the login and the name, in a channel the first hello asked a backlog for
    and in one it had no start for (the ask was then a predecessor's, copied only with the name)."""
    if start == "without":
        monkeypatch.setattr(nats_port, "_open_ask_seqs", lambda _uid, _now: {})
    await off.logged_in()
    await off.says(how)
    await asyncio.sleep(TICKS)
    (got,) = await off.answers()
    assert (got["answer"], got["from_trusted_human"], got.get("replayed")) == ("yes", True, None)


async def test_without_a_name_the_durable_position_stays_before_the_answer(off: Off) -> None:
    """RT-6.65 steps 4 and 7: a process that ends before it has its name judged nothing; the next one reads it."""
    seq = await off.says("chat")
    marks = backlog.marks_path(off.w.me)
    await off.logged_in()
    await server._stop_nats_start()
    await compose.stop_nats(server._client)
    left = backlog.load_marks(marks)
    assert left.seq.get(HOME, 0) < seq and seq not in left.done.get(HOME, [])
    server._start_nats()
    assert len(await off.answers()) == 1
    await until(lambda: backlog.load_marks(marks).seq.get(HOME, 0) >= seq, what="the durable position")


@pytest.mark.parametrize("name", ["", "a" * 25])
async def test_the_asks_are_known_only_with_a_name(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """RT-6.65 step 4: a start that ends without a name lets nothing be judged."""
    monkeypatch.setattr(identity, "settle", lambda _client: stats.set_user(name))
    port = SimpleNamespace(asks_known=asyncio.Event())
    server._settle_name(object(), port)
    assert port.asks_known.is_set() is bool(name)
