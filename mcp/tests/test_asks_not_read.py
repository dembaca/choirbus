"""RT-6.65 step 4: an asks file that cannot be read is not one without asks. What people wrote waits and the file is
read again; after a bound a no and a withdrawal go on, and an answer read back lapses."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from test_backlog_tried_again import YES, _words, fails
from test_console_answer import SEQ, World
from test_ended_while_off import _off
from test_nats_port import ME
from test_two_people_marks import _reaction_body
from test_withdrawn_marks import _back_body, _comes

from choirbus import asks, natsbus
from choirbus.natsbus import NatsBus

TICKS = 0.3


class Off:
    """The next process of a session whose first one heard the yes of 60, its asks known with its name only."""

    def __init__(self, w: World, bus: NatsBus) -> None:
        self.w, self.bus, self.task = w, bus, asyncio.ensure_future(asyncio.sleep(0))

    def runs(self) -> None:
        self.task = asyncio.ensure_future(self.bus._backlog_wait())

    async def judged(self, seconds: float = 5.0) -> None:
        assert self.bus.backlog is not None
        await asyncio.wait_for(self.bus.backlog.settled.wait(), seconds)
        await asyncio.sleep(0.05)

    async def told(self) -> list[str]:
        got = await self.w.items(timeout=0.3)
        await self.w.inbox.ack([e for e, _i in got])
        return ["withdrawn" if i.get("withdrawn") else i.get("answer") or i["kind"] for _e, i in got]


@pytest.fixture
async def off(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Off]:
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.02)
    w, bus = await _off(monkeypatch, tmp_path, ["+1"])
    b = bus.backlog
    assert b is not None
    b.cut = (b.cuts_id, frozenset())  # nothing was cut
    for c in b._chans.values():
        c.asks = frozenset()  # as where the name came after the start
    bus.open_asks = w.port._asks_by_channel
    o = Off(w, bus)
    yield o
    o.task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await o.task
    await w.inbox.close()


def _unread(monkeypatch: pytest.MonkeyPatch, times: int) -> None:
    """The asks file cannot be read `times` times."""
    real, path = asks._path, asks._path(ME)
    gate = fails(lambda: None, times)

    class Shut(type(path)):  # type: ignore[misc]
        def read_text(self, *a: object, **kw: object) -> str:
            try:
                gate()
            except Exception:
                raise PermissionError(13, "SECRET", str(path)) from None
            return path.read_text()

    monkeypatch.setattr(asks, "_path", lambda uid: Shut(real(uid)))


async def test_the_verdict_waits_until_the_asks_are_read(off: Off, monkeypatch: pytest.MonkeyPatch,
                                                         caplog: pytest.LogCaptureFixture) -> None:
    with monkeypatch.context() as m:
        _unread(m, 10 ** 6)
        await _comes(off.w, off.bus, 70, 1, _back_body(SEQ), 9)
        off.runs()
        await asyncio.sleep(TICKS)
        assert off.bus.backlog is not None and not off.bus.backlog.settled.is_set()
        assert await off.told() == []
    await off.judged()
    assert off.bus.backlog.whole
    assert await off.told() == ["withdrawn"] and _words() == {"dembaca": asks.WITHDRAWN}
    said = [r.getMessage() for r in caplog.records if "PermissionError" in r.getMessage()]
    assert len(said) == 1 and "SECRET" not in caplog.text


@pytest.mark.parametrize(("body", "told"), [("back", ["withdrawn"]), ("yes", [])])
async def test_after_the_bound_what_may_end_an_answer_goes_on_and_no_answer_does(
        off: Off, monkeypatch: pytest.MonkeyPatch, body: str, told: list[str]) -> None:
    """The file can be read again by the time the agent hears of it."""
    monkeypatch.setattr(natsbus, "ASKS_READ_SEC", 0.1, raising=False)
    def shut() -> dict[str, list[int]]:
        raise PermissionError(13, "no")

    off.bus.open_asks = shut
    assert off.bus.backlog is not None
    await _comes(off.w, off.bus, 70, 1, _back_body(SEQ) if body == "back" else _reaction_body(SEQ, "one"), 9)
    start = time.monotonic()
    off.runs()
    await off.judged()
    assert time.monotonic() - start >= 0.1
    assert await off.told() == told
    assert _words() == {"dembaca": asks.WITHDRAWN if told else YES}
    assert not off.bus.backlog.whole


def test_asks_that_cannot_be_read_are_not_none(monkeypatch: pytest.MonkeyPatch) -> None:
    asks._path(ME).parent.mkdir(parents=True, exist_ok=True)
    asks.must_read(ME)  # a file that is not there holds no ask
    _unread(monkeypatch, 10 ** 6)
    with pytest.raises(PermissionError):
        asks.must_read(ME)
    assert not asks.readable(ME)
