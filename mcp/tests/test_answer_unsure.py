"""RT-6.65 step 4, RT-6.11: an answer that may not be its person's last word never counts. Where the agent holds an
earlier answer of that person on that ask, neither holds for sure: the ask lapses and the agent is told to ask again.
Where it holds none, the answer is dropped and the ask waits on. A backlog that is whole lapses nothing."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from test_backlog_tried_again import _breaks, _post, _tick
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ME
from test_two_people_marks import _reaction_body, _wired
from test_withdrawn_marks import _back_body

from choirbus import asklapse, asks, backlog, takenback
from choirbus.natsbus import NatsBus

ONE, TWO, THREE = "one", "two", "three"
OLD, NOW = 20.0, 0.0  # minutes ago: before the login, after it
CHOICES = ["delete it", "wait", "stop"]


class Session:
    """A session whose agent heard `given` from dembaca, from 60 on; `restarts` is its next process, whose login is
    over for longer than SETTLE_SEC."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
        self.mp, self.path, self.number = monkeypatch, path, 0
        self.w: World
        self.bus: NatsBus

    async def begins(self, given: list[str], answers: list[str] | None) -> None:
        self.w, self.bus, _b = _wired(self.mp, self.path)
        asks.resolve(ME, ASK_ID)
        asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Which?", answers=answers, at=time.time() - 3600)
        await self.w.inbox.ensure_connected()
        for n, what in enumerate(["eyes", *given]):
            await self.comes(59 + n, what, OLD)
            await self.told()

    async def restarts(self) -> None:
        await self.w.inbox.close()
        self.w, self.bus, b = _wired(self.mp, self.path, {"home": [SEQ]}, ask=False)
        self.number = 0
        self.mp.setattr(asklapse, "inbox", lambda: self.w.inbox)
        self.w.port.on_ask_lapsed = lambda: asklapse.tell(ME)
        bus, port = self.bus, self.w.port
        bus.agent_has, bus.lapse_ask, bus.bears_on_ask = port._agent_has, port._lapse_ask, port._bears_on_ask
        bus.answered_asks, bus.may_count = port._answered_asks, port._may_count
        bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
        bus._presence_read = True
        b.offset, b.is_no = 0.0, port._is_no
        self.logs_in()
        await self.w.inbox.ensure_connected()

    def logs_in(self, whole: bool = False) -> None:
        b, at = self.backlog, time.time() - backlog.SETTLE_SEC - 5
        cuts = b.next_cuts(at)
        b.logged_in(at)
        b.cut = (cuts, frozenset()) if whole else None
        self.number = 0
        self.bus._gaps.reset()  # as `NatsBus._open`

    @property
    def backlog(self) -> backlog.Backlog:
        assert self.bus.backlog is not None
        return self.bus.backlog

    async def comes(self, seq: int, what: str, minutes: float = NOW, pending: int = 0, who: str = "dembaca") -> None:
        """A reaction, `back <emoji>` its withdrawal, or a `reply`."""
        self.number += 1
        body = _post(SEQ, "s") if what == "reply" else (
            _back_body(SEQ, what[5:]) if what.startswith("back ") else _reaction_body(SEQ, what))
        ns = int((time.time() - minutes * 60) * 1e9)
        reply = f"$JS.ACK.BUS.{self.bus.name}_hu_home.1.{seq}.{self.number}.{ns}.{pending}"
        await self.bus._on_person_deliver("home", f"bus.hu.home.{who}", reply, body)
        await asyncio.sleep(0.05)

    async def told(self) -> list[str]:
        out: list[str] = []
        while got := await self.w.items(timeout=0.15):
            await self.w.inbox.ack([e for e, _i in got])
            out += [self._word(i) for _e, i in got]
        return out

    @staticmethod
    def _word(i: dict[str, Any]) -> str:
        if i.get("withdrawn"):
            return "withdrawn"
        said = i.get("answer") or (f"choice {i['choice']}" if i.get("choice") else i["kind"])
        return f"{said} expired" if i.get("expired") else said


Begin = Callable[..., Any]


@pytest.fixture
async def begin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Begin]:
    s = Session(monkeypatch, tmp_path / "m.json")

    async def go(given: list[str], answers: list[str] | None = CHOICES) -> Session:
        await s.begins(given, answers)
        await s.restarts()
        return s
    yield go
    await s.w.inbox.close()


def _position(s: Session) -> dict[str, int]:
    return backlog.load_marks(s.path).seq


@pytest.mark.parametrize("comes", [NOW, 9.0], ids=["live", "read back"])
@pytest.mark.parametrize(("given", "then"), [([THREE], ONE), ([THREE], "+1"), (["+1"], ONE), ([TWO, THREE], ONE),
                                             (["reply"], ONE)])
async def test_an_unsure_answer_after_one_the_agent_heard_lapses_the_ask(begin: Begin, given: list[str], then: str,
                                                                         comes: float) -> None:
    """The process before handed the earlier one over, and the consumer starts behind it."""
    s = await begin(given)
    seq = 60 + len(given)
    await s.comes(seq, then, comes, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"]
    assert asks.lapsed(ME, ASK_ID) and ASK_ID not in asks.chosen_answers(ME) and _position(s) == {"home": seq}


async def test_so_does_one_after_an_answer_the_process_before_handed_over_past_its_position(begin: Begin) -> None:
    """Named as done past an event still waiting: it is read again and skipped."""
    s = await begin([THREE])
    marks = backlog.load_marks(s.path)
    marks.seq, marks.done, marks.clean = {"home": 58}, {"home": [60]}, True
    backlog.save_marks(s.path, marks)
    await s.restarts()
    await s.comes(60, THREE, OLD, pending=2)
    await s.comes(61, ONE, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize("heard", [True, False], ids=["heard", "still in the inbox"])
async def test_so_does_one_after_an_answer_of_this_process(begin: Begin, heard: bool) -> None:
    s = await begin([])
    _breaks(s.bus, 62)
    await s.comes(61, THREE)
    await s.comes(62, "reply")
    assert not await _tick(s.bus)  # 61 went on, 62 waits
    await asyncio.sleep(0.05)
    if heard:
        assert await s.told() == ["choice 3"]
    s.bus._backlog_waits()
    s.logs_in()
    await s.comes(63, ONE, pending=1)
    s.bus._on_person = s.w.port._on_person
    assert await _tick(s.bus)
    got = await s.told()
    assert "ask_lapsed" in got and "choice 3" not in got and "choice 1" not in got
    assert asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize(("given", "then"), [
    ([], [ONE]), ([THREE], [THREE]), (["-1"], ["+1"]), ([THREE, f"back {THREE}"], [ONE]), ([THREE, "-1"], [ONE]),
    ([THREE], ["-1", ONE]),
], ids=["none", "the same", "a no", "taken back", "a no since", "a no before it"])
async def test_an_unsure_answer_where_the_agent_holds_none_is_dropped(begin: Begin, given: list[str],
                                                                      then: list[str]) -> None:
    s = await begin(given, None if given == ["-1"] else CHOICES)
    seq = 60 + len(given)
    for n, what in enumerate(then):
        await s.comes(seq + n, what, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == [{"-1": "no"}[t] for t in then[:-1]]
    assert not asks.lapsed(ME, ASK_ID) and _position(s) == {"home": seq + len(then) - 1}


async def test_a_no_that_picked_an_answer_is_one(begin: Begin) -> None:
    s = await begin(["-1"], ["keep it", "delete it"])
    await s.comes(61, "+1", pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID)


async def test_another_persons_unsure_answer_leaves_the_ask_as_it_is(begin: Begin) -> None:
    s = await begin([THREE])
    await s.comes(61, ONE, pending=1, who="bob")
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)
    assert asks.last_words(ME, asks.COUNTED)


async def test_a_yes_taken_back_that_the_agent_never_heard_lapses_the_ask(begin: Begin) -> None:
    """The answer it replaced does not stand again."""
    s = await begin([TWO])
    await s.comes(61, "+1")
    s.bus._backlog_waits()
    s.logs_in()
    await s.comes(62, "back +1", pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID) and _position(s) == {"home": 62}


@pytest.mark.parametrize("comes", [NOW, 9.0], ids=["live", "read back"])
@pytest.mark.parametrize("lost", [False, True])
async def test_a_whole_backlog_lapses_nothing_and_the_last_word_counts(begin: Begin, comes: float, lost: bool) -> None:
    s = await begin([THREE])
    s.logs_in(whole=True)
    await s.comes(61, TWO, comes, pending=1)
    if lost:
        s.bus._backlog_waits()
        s.logs_in(whole=True)
        await s.comes(61, TWO, comes, pending=1)
    await s.comes(62, ONE, comes)
    assert await _tick(s.bus)
    assert await s.told() == ["choice 1"] and not asks.lapsed(ME, ASK_ID) and s.backlog.whole


async def test_nor_does_an_answer_taken_back_in_it(begin: Begin) -> None:
    s = await begin([THREE])
    s.logs_in(whole=True)
    await s.comes(61, TWO, 9.0, pending=1)
    await s.comes(62, f"back {TWO}", 9.0)
    assert await _tick(s.bus)
    assert "ask_lapsed" not in await s.told() and not asks.lapsed(ME, ASK_ID) and s.backlog.whole


async def test_what_the_process_before_handed_over_past_its_position_lapses_nothing(begin: Begin) -> None:
    """Two answers it named as done: the agent heard both, the last one holds."""
    s = await begin([THREE, TWO])
    marks = backlog.load_marks(s.path)
    marks.seq, marks.done, marks.clean = {"home": 58}, {"home": [60, 61]}, True
    backlog.save_marks(s.path, marks)
    await s.restarts()
    await s.comes(60, THREE, OLD, pending=2)
    await s.comes(61, TWO, OLD, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)


async def test_an_answer_that_was_sure_goes_on_though_the_one_before_it_was_not(begin: Begin) -> None:
    s = await begin([THREE])
    await s.comes(61, TWO)
    s.bus._backlog_waits()
    s.logs_in()
    await s.comes(62, ONE)
    assert await _tick(s.bus)
    assert await s.told() == ["choice 1"] and not asks.lapsed(ME, ASK_ID)


async def test_the_position_stays_before_it_while_the_lapse_is_not_written(begin: Begin) -> None:
    s = await begin([THREE])
    await s.comes(61, ONE, pending=1)
    real, s.bus.lapse_ask = s.bus.lapse_ask, lambda *_a: False
    assert await _tick(s.bus)
    assert _position(s) == {"home": 60}
    s.bus.lapse_ask = real
    s.bus._lapses_again()
    assert _position(s) == {"home": 61} and await s.told() == ["ask_lapsed"]


# --- what ends an answer the asks file knows in another form ---------------------------------------

async def test_a_no_goes_on_after_a_yes_given_as_a_reply(begin: Begin) -> None:
    s = await begin(["reply"], None)
    assert ASK_ID in asks._read_answered(ME) and not [w for w in asks.last_words(ME).values() if w.answer == "yes"]
    await s.comes(61, "-1", 9.0)
    assert await _tick(s.bus)
    assert await s.told() == ["no"] and not asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize(("then", "told"), [("-1", "no"), ("back +1", "withdrawn")])
async def test_so_does_what_ends_a_yes_known_by_its_seen_key_alone(begin: Begin, then: str, told: str) -> None:
    s = await begin(["+1"], None)
    file = asks._path(ME)
    file.write_text(re.sub(r"(?m)^(LAST|COUNTED|ANSWERED)=.*\n", "", file.read_text()))
    assert not asks.last_words(ME) and not asks._read_answered(ME)
    await s.comes(61, then, 9.0)
    assert await _tick(s.bus)
    assert await s.told() == [told]


async def test_a_no_after_an_answer_taken_back_and_a_reply_goes_on(begin: Begin) -> None:
    s = await begin(["+1", "back +1", "reply"], None)
    assert [w.answer for w in asks.last_words(ME).values()] == [asks.WITHDRAWN]
    await s.comes(63, "-1", 9.0)
    assert await _tick(s.bus)
    assert await s.told() == ["no"]


def test_an_ask_answered_by_a_reply_is_held_for_whoever_takes_it_back() -> None:
    """Nobody's name is kept of a reply: a no or a withdrawal goes on in doubt. An answer replaces it only where no
    reaction of anyone's counted, which the file names with its person."""
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Merge?")
    asks.answered(ME, ASK_ID, chosen="yes")
    assert asks.holds(ME, ASK_ID, "u", {"no"}, ends=True) and asks.holds(ME, ASK_ID, "u", {"yes"}, ends=False)
    takenback.counted(ME, (ASK_ID, "bob"), asks.Word("yes", 5), True)
    assert asks.holds(ME, ASK_ID, "u", {"no"}, ends=True) and not asks.holds(ME, ASK_ID, "u", {"yes"}, ends=False)
