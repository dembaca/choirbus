"""RT-6.65 step 4: the connection is lost while a verdict is handed on. Nothing more of it goes on without a connection:
what is left goes back to its channel and is judged anew after the next login, with what came meanwhile, once and in
stream order; the durable position stays before it."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from test_backlog_tried_again import _breaks, _heard, _post, _tick
from test_backlog_new_connection import LATE, ONE, START, TWO, UNREACTION, Bus, _item
from test_console_answer import SEQ, World
from test_two_people_marks import _reaction_body
from test_withdrawn_marks import _back_body, _comes

from choirbus import backlog
from choirbus.natsbus import NatsBus

POST, YES, LATER = 62, 63, 64
Loss = Callable[["Back"], None]


class Back:
    """The next process of a session whose first one heard nothing on its ask: a post and a yes wait, whole."""

    def __init__(self, w: World, bus: NatsBus, path: Path) -> None:
        self.w, self.bus, self.path, self.person = w, bus, path, bus._on_person
        bus.agent_has, bus._stood, bus._connected = w.port._agent_has, True, True

    async def comes(self, seq: int, cseq: int, pending: int, body: bytes | None = None) -> None:
        body = body or (_post(mm="p") if seq == POST else _reaction_body(SEQ))
        await _comes(self.w, self.bus, seq, cseq, body, 9, pending)

    def login(self, whole: bool = True) -> None:
        b = self.bus.backlog
        assert b is not None
        cuts = b.next_cuts(time.time())
        b.logged_in(time.time() - (0 if whole else backlog.SETTLE_SEC + 5))
        b.cut = (cuts, frozenset()) if whole else None
        self.bus._connected = True

    async def told(self) -> list[str]:
        await asyncio.sleep(0.05)
        got = await self.w.items(timeout=0.2)
        await self.w.inbox.ack([e for e, _i in got])
        return ["withdrawn" if i.get("withdrawn") else str(i.get("answer") or i["kind"]) for _e, i in got]

    def notes(self) -> list[int]:
        """The stream sequences handed to the port from now on."""
        seen: list[int] = []

        async def noted(ev: Any) -> None:
            seen.append(ev.stream_seq)
            await self.person(ev)
        self.bus._on_person = noted
        return seen

    def position(self) -> dict[str, int]:
        return backlog.load_marks(self.path).seq


@pytest.fixture
async def back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Back]:
    path = tmp_path / "m.json"
    w, bus = await _heard(monkeypatch, path, [])
    b = Back(w, bus, path)
    await b.comes(POST, 1, 1)
    await b.comes(YES, 2, 0)
    yield b
    await w.inbox.close()


def _closed(b: Back) -> None:
    b.bus._connected = False
    b.bus._backlog_waits()


def _dropped(b: Back) -> None:
    b.bus._connected = False  # as nats-py says it; the supervisor closes it later


LOSS = pytest.mark.parametrize("loss", [_closed, _dropped])


async def _fails_and_is_lost(b: Back, loss: Loss) -> None:
    _breaks(b.bus, POST)
    assert not await _tick(b.bus)
    loss(b)
    b.bus._on_person = b.person
    assert await _tick(b.bus)
    assert await b.told() == [] and b.position() == {"home": 59}
    if loss is _dropped:
        b.bus._backlog_waits()


@LOSS
async def test_what_is_left_waits_for_the_next_login_and_a_yes_taken_back_never_goes_on(back: Back, loss: Loss) -> None:
    await _fails_and_is_lost(back, loss)
    back.login()
    await back.comes(POST, 1, 2)
    await back.comes(YES, 2, 1)
    assert await _tick(back.bus) and await back.told() == []  # more is to come
    await back.comes(LATER, 3, 0, _back_body(SEQ))
    assert await _tick(back.bus)
    assert await back.told() == ["mention"] and back.position() == {"home": LATER}
    assert back.bus.backlog is not None and back.bus.backlog.settled.is_set()


@LOSS
async def test_what_still_stands_goes_on_once_and_in_order(back: Back, loss: Loss) -> None:
    await _fails_and_is_lost(back, loss)
    back.login()
    for seq, cseq, pending in ((POST, 1, 1), (YES, 2, 0)):
        await back.comes(seq, cseq, pending)
    seen = back.notes()
    assert await _tick(back.bus)
    assert seen == [POST, YES] and sorted(await back.told()) == ["mention", "yes"]
    assert back.position() == {"home": YES} and await back.told() == []


async def test_so_does_what_is_left_where_the_next_login_is_there_before_the_next_try(back: Back) -> None:
    _breaks(back.bus, POST)
    assert not await _tick(back.bus)
    _closed(back)
    back.login()
    back.bus._on_person = back.person
    await back.comes(POST, 1, 2)
    await back.comes(YES, 2, 1)
    await back.comes(LATER, 3, 0, _back_body(SEQ))
    assert await _tick(back.bus)
    assert await back.told() == ["mention"] and back.position() == {"home": LATER}


async def test_after_a_login_whose_backlog_is_not_whole_the_yes_does_not_go_on(back: Back) -> None:
    await _fails_and_is_lost(back, _closed)
    back.login(whole=False)
    await back.comes(LATER, 3, 0, _post(mm="s"))
    assert await _tick(back.bus)
    assert "yes" not in await back.told()


@pytest.mark.parametrize("fails", [False, True])
@LOSS
async def test_the_entry_on_its_way_at_the_loss_goes_on_once(back: Back, loss: Loss, fails: bool) -> None:
    """What was behind it waits; it itself is no part of the next verdict, but where its hand-over failed."""
    on_its_way, go = asyncio.Event(), asyncio.Event()

    async def slow(ev: Any) -> None:
        on_its_way.set()
        await go.wait()
        if fails:
            raise KeyError("no")
        await back.person(ev)

    back.bus._on_person = slow
    tick = asyncio.ensure_future(_tick(back.bus))
    await asyncio.wait_for(on_its_way.wait(), 5)
    loss(back)
    go.set()
    assert await tick is not fails
    back.bus._on_person = back.person
    assert await back.told() == ([] if fails else ["mention"])
    assert back.position() == {"home": 59 if fails else POST}
    if loss is _dropped:
        back.bus._backlog_waits()
    back.login()
    await back.comes(POST, 1, 2)  # the consumer starts where it did
    await back.comes(YES, 2, 1)
    await back.comes(LATER, 3, 0, _back_body(SEQ))
    seen = back.notes()
    assert await _tick(back.bus)
    assert seen == ([POST, LATER] if fails else [LATER])
    assert await back.told() == (["mention"] if fails else []) and back.position() == {"home": LATER}


# --- the rule alone: what goes back is judged as if it had never been ------------------------------------------------

@pytest.fixture
def bus(tmp_path: Path) -> Bus:
    b = Bus(tmp_path)
    b.login(START)
    return b


def _verdict(bus: Bus, at: float) -> tuple[list[int], list[int]]:
    """The sequences it keeps, and of what it drops those that may lapse their ask; all of it goes back."""
    [(ch, keep, dropped)] = bus.b.due(at, ready=True)
    bus.b.again(ch, [*keep, *dropped])
    return [i.seq for i in keep], [i.seq for i in dropped if i.unsure]


def test_an_answer_that_was_taken_back_does_not_stand_afterwards(bus: Bus) -> None:
    """The verdict names what it keeps first, its channel holds it in stream order."""
    bus.comes(_item(41, ONE))
    bus.comes(_item(42, ONE, UNREACTION))
    first, _ = _verdict(bus, START + 1)
    bus.login(START + 100)
    for item in (_item(41, ONE), _item(42, ONE, UNREACTION)):
        bus.comes(item)
    assert 41 not in first and _verdict(bus, START + 101) == (first, [])


def test_an_answer_that_was_not_sure_is_no_matter_once_the_backlog_is_whole(bus: Bus) -> None:
    bus.comes(_item(41, ONE), pending=1)
    assert _verdict(bus, START + backlog.SETTLE_SEC) == ([], [41])
    bus.login(START + 100)
    bus.comes(_item(41, ONE))
    bus.comes(_item(42, TWO))
    assert _verdict(bus, START + 101) == ([42], [])


def test_an_answer_that_was_sure_is_not_where_the_backlog_is_not_whole(bus: Bus) -> None:
    bus.comes(_item(41, ONE))
    assert _verdict(bus, START + 1) == ([41], [])
    bus.login(START + 100, first=2)
    assert _verdict(bus, LATE) == ([], [41])
