"""RT-6.65 step 4 (#1749): an entry of the people's backlog that fails before the port gets it, time after time, holds
everything behind it: it is never skipped. After 5 failures in a row `bus_info` says so: the channel, the newest
error's type and since when, never the post's text, its author or the error's message; once it is handed on, the
line is gone. The session is `test_person_mention_while_off`'s: a person wrote while it was off, and now it is back."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from test_nats_port import ME
from test_person_mention_while_off import Proc, away, back, post_body

from choirbus import lease, natsbus, server

LINE = "what people wrote"
SECRET, MESSAGE = "the quarterly figures", "could not read the figures"  # a post's text, an exception's message
FIRST, SECOND, THIRD = "b" * 26, "c" * 26, "d" * 26  # the posts 41, 42 and 43


class Stuck:
    """The session back on the bus, three posts of a person waiting. Its real wait task runs one tick at a time
    (`ticks`); the hand-over of the posts in `bad` (stream sequence -> the error's type) fails."""

    def __init__(self, p: Proc) -> None:
        self.p, self.bad = p, dict[int, type[Exception]]()
        self._go, self._waits = asyncio.Semaphore(0), asyncio.Event()
        self._tick, self._hand = p.bus._backlog_tick, p.bus._hand_person
        p.bus._backlog_tick = self._one  # type: ignore[method-assign]
        p.bus._hand_person = self._hands  # type: ignore[method-assign]
        self.task = asyncio.ensure_future(p.bus._backlog_wait())

    async def _one(self) -> None:
        self._waits.set()
        await self._go.acquire()
        await self._tick()

    async def _hands(self, d: Any, **kw: Any) -> None:
        if error := self.bad.get(d.ack.stream_seq):
            raise error(f"{MESSAGE}: {d.data!r}")
        await self._hand(d, **kw)

    async def ticks(self, n: int) -> None:
        """`n` ticks run, and what the wait task makes of the last one is done."""
        for _ in range(n):
            await asyncio.wait_for(self._waits.wait(), 5)
            self._waits.clear()
            self._go.release()
            again = asyncio.ensure_future(self._waits.wait())
            await asyncio.wait({again, self.task}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
            assert again.done() or self.task.done()
            again.cancel()

    async def arrived(self) -> list[str]:
        return [i["post"]["id"] for i in await self.p.items(0.1)]


@pytest.fixture
async def stuck(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Stuck]:
    path = tmp_path / "people.json"
    await away(monkeypatch, path, "bye")
    p = await back(monkeypatch, path)
    p.bus.bears_on_ask = p.port._bears_on_ask
    p.fake.backlog_stuck = lambda: p.bus.backlog_stuck()  # the port's bus is a stand-in, the backlog's the real one
    lease.use_nats("home", p.port)
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.001)
    for seq, mm, pending in ((41, FIRST, 2), (42, SECOND, 1), (43, THIRD, 0)):
        await p.deliver(seq, post_body(mm, f"@{ME} {SECRET}"), pending=pending)
    p.backlog.cut = (p.backlog.cuts_id, frozenset())
    p.bus._see(time.time())
    s = Stuck(p)
    yield s
    s.task.cancel()
    await asyncio.gather(s.task, return_exceptions=True)
    await p.inbox.close()
    lease.use_nats("", None)


async def line() -> str:
    """The backlog's line in the real `bus_info`, "" without one; nothing of the post or the error's message in any
    of its fields."""
    out = await server.bus_info()
    assert SECRET not in out and MESSAGE not in out and FIRST not in out, out
    info = json.loads(out)
    assert info["on_bus"] is True, info
    lines = [part for part in info.get("warning", "").split("; ") if part.startswith(LINE)]
    assert len(lines) <= 1, info
    return info["warning"][info["warning"].index(LINE):] if lines else ""


async def test_an_entry_that_always_fails_is_named_after_five_failures(stuck: Stuck) -> None:
    """RT-6.65 step 4: no line after 4 failures, the line after 5, and nothing is skipped."""
    before = int(time.time())
    stuck.bad = {41: KeyError}
    await stuck.ticks(4)
    assert await line() == ""
    after = int(time.time())
    await stuck.ticks(1)
    said = await line()
    assert "~home" in said and "(KeyError)" in said and "tell your human" in said and "dembaca" not in said, said
    at = re.search(r"since (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)", said)
    assert at is not None, said
    times = [time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) for t in (before, after)]
    assert times[0] <= at[1] <= times[1], "the first failure's time"
    await stuck.ticks(5)
    assert await line() == said, "the first failure's time stays"
    assert await stuck.arrived() == [] and not stuck.p.backlog.settled.is_set()
    assert stuck.p.backlog.marks.seq == {"home": 40}, "the durable position stays before it"


async def test_once_it_is_handed_on_the_line_is_gone_and_the_rest_arrives_in_order(stuck: Stuck) -> None:
    stuck.bad = {41: ValueError}
    await stuck.ticks(6)
    assert "(ValueError)" in await line()
    stuck.bad = {}
    await stuck.ticks(1)
    assert await line() == ""
    assert await stuck.arrived() == [FIRST, SECOND, THIRD]
    assert stuck.p.backlog.settled.is_set() and stuck.task.done()


async def test_the_next_entrys_failures_count_anew(stuck: Stuck) -> None:
    stuck.bad = {41: ValueError}
    await stuck.ticks(5)
    assert "(ValueError)" in await line()
    stuck.bad = {42: KeyError}
    await stuck.ticks(1)  # the first goes on, the second fails in the same tick
    assert await line() == ""
    assert await stuck.arrived() == [FIRST]
    await stuck.ticks(3)
    assert await line() == ""
    await stuck.ticks(1)
    assert "(KeyError)" in await line()


async def test_another_error_at_the_same_entry_counts_on_and_the_newest_is_named(stuck: Stuck) -> None:
    stuck.bad = {41: ValueError}
    await stuck.ticks(4)
    stuck.bad = {41: KeyError}
    await stuck.ticks(1)
    said = await line()
    assert "(KeyError)" in said and "ValueError" not in said, said


async def test_the_line_is_gone_while_the_tick_that_got_past_the_entry_still_runs(stuck: Stuck) -> None:
    stuck.bad = {41: ValueError}
    await stuck.ticks(5)
    assert await line()
    stuck.bad = {}
    hand, reached, hold = stuck._hand, asyncio.Event(), asyncio.Event()

    async def slow(d: Any, **kw: Any) -> None:
        if d.ack.stream_seq == 42:
            reached.set()
            await hold.wait()
        await hand(d, **kw)

    stuck._hand = slow  # type: ignore[assignment]
    stuck._go.release()
    await asyncio.wait_for(reached.wait(), 5)
    assert await line() == ""
    hold.set()
    await asyncio.wait_for(stuck.task, 5)
    assert await line() == ""


def _raises(error: type[Exception]) -> Callable[..., Any]:
    def fail(*_a: Any, **_kw: Any) -> Any:
        raise error(f"{MESSAGE}: {SECRET}")
    return fail


async def test_ticks_that_fail_before_any_entry_name_no_channel(stuck: Stuck, monkeypatch: pytest.MonkeyPatch) -> None:
    """The verdict itself fails: posts wait all the same, so the line comes, without a channel."""
    with monkeypatch.context() as m:
        m.setattr(stuck.p.backlog, "due", _raises(LookupError))
        await stuck.ticks(4)
        assert await line() == ""
        await stuck.ticks(1)
        said = await line()
        assert "(LookupError)" in said and "~" not in said, said
    await stuck.ticks(1)
    assert await line() == ""
    assert await stuck.arrived() == [FIRST, SECOND, THIRD]


async def test_a_cancelled_hand_over_is_no_failure_and_a_new_bus_starts_anew(stuck: Stuck) -> None:
    """RT-6.65 step 4: a `stop` cancels the wait task; the port's next bus counts from nothing."""
    stuck.bad = {41: ValueError}
    await stuck.ticks(4)
    held = stuck.p.bus._backlog_fails
    assert held is not None and held.times == 4
    stuck.task.cancel()
    await asyncio.gather(stuck.task, return_exceptions=True)
    assert stuck.p.bus._backlog_fails == held and await line() == ""
    assert natsbus.NatsBus._backlog_fails is None  # what each new bus starts with
