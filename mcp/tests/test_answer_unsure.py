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
from test_console_answer import ASK_ID, SEQ, World, _trust
from test_nats_port import ME
from test_natsbus import attested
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
        bus.answered_asks, bus.may_count, bus.yes_of = port._answered_asks, port._may_count, port._yes_of
        attested(bus)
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
        """A reaction, `back <emoji>` its withdrawal, a `reply` or `reply again`, or what cannot be read: `unread`, `unread console`."""
        self.number += 1
        body = _post(SEQ, "s" if what == "reply" else "t") if what.startswith("reply") else (
            _back_body(SEQ, what[5:]) if what.startswith("back ") else _reaction_body(SEQ, what))
        body = b"no event" if what.startswith("unread") else body
        word = "ans" if what == "unread console" else "hu"
        ns = int((time.time() - minutes * 60) * 1e9)
        reply = f"$JS.ACK.BUS.{self.bus.name}_hu_home.1.{seq}.{self.number}.{ns}.{pending}"
        await self.bus._on_person_deliver("home", f"bus.{word}.home.{who}", reply, body)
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


def test_a_notice_and_a_read_are_no_answer_the_agent_holds() -> None:
    """RT-6.56 steps 5a and 5b with RT-6.65 step 4 (#1881): a notice's `@notice<seq>` and a read's `@t<ms>` SEEN keys
    say that a notice or a thumb was handed over, never that the agent holds an answer of the person. A refused
    signature is no answer, so a later no ends nothing and the ask does not lapse."""
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Merge?")
    path = asks._path(ME)
    path.write_text(path.read_text() + "".join(
        f"SEEN={key}\n" for key in (asks.notice_key(ASK_ID, "u", "+1", 900),
                                    asks.read_key(ASK_ID, "u", "+1", 1798677625000))))
    assert asks._heard(ME, ASK_ID, "u") == set()
    assert not asks.holds(ME, ASK_ID, "u", {"no"}, ends=True)
    path.write_text(path.read_text() + f"SEEN={asks.seen_key(ASK_ID, 'u', '+1')}@900\n")  # a console answer's own key
    assert asks._heard(ME, ASK_ID, "u") == {"yes"}
    assert asks.holds(ME, ASK_ID, "u", {"no"}, ends=True)


# --- an entry that cannot be read: in doubt the yes lapses ------------------------------------------------

unread = pytest.mark.parametrize("what", ["unread", "unread console"])


@unread
@pytest.mark.parametrize("heard", [True, False], ids=["heard", "still in the inbox"])
@pytest.mark.parametrize("yes", ["+1", THREE, "reply"])
async def test_in_doubt_a_live_yes_lapses(begin: Begin, what: str, heard: bool, yes: str) -> None:
    """The agent is told that the ask lapsed, never that its person took something back."""
    s = await _open_channel(begin)
    await s.comes(61, yes)
    if heard:
        assert len(await s.told()) == 1
    await s.comes(62, what)
    got = await s.told()
    assert "ask_lapsed" in got and "withdrawn" not in got and "yes" not in got and "choice 3" not in got
    assert asks.lapsed(ME, ASK_ID) and s.bus._last_seq["hu.home"] == 62


async def _open_channel(begin: Begin, given: list[str] | None = None) -> Session:
    """Its backlog has its verdict: what comes now is handed on as it comes."""
    s = await begin(given or [])
    s.logs_in(whole=True)
    await s.comes(60 + len(given or []), "eyes")
    assert await _tick(s.bus) and not s.backlog.holds("home")
    await s.told()
    return s


@unread
async def test_a_live_yes_after_it_counts(begin: Begin, what: str) -> None:
    s = await _open_channel(begin)
    await s.comes(61, what)
    await s.comes(62, "+1")
    assert await s.told() == ["yes"] and not asks.lapsed(ME, ASK_ID)


@unread
@pytest.mark.parametrize(("who", "said"), [("bob", ["+1"]), ("dembaca", ["-1"]), ("dembaca", ["+1", "back +1"])],
                         ids=["the yes of another", "a no", "a yes taken back"])
async def test_what_else_the_agent_heard_stands(begin: Begin, what: str, who: str, said: list[str]) -> None:
    s = await _open_channel(begin)
    for n, one in enumerate(said, start=61):
        await s.comes(n, one)
        assert len(await s.told()) == 1
    await s.comes(70, what, who=who)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)


@unread
@pytest.mark.parametrize("whole", [True, False])
async def test_in_doubt_a_yes_the_process_before_handed_over_lapses(begin: Begin, what: str, whole: bool) -> None:
    s = await begin(["+1"])
    s.logs_in(whole=whole)
    await s.comes(61, what, 9.0)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID) and _position(s) == {"home": 61}


@unread
@pytest.mark.parametrize(("then", "told"), [("+1", []), ("white_check_mark", ["yes"]), ("-1", ["no"]), ("back +1", ["withdrawn"])],
                         ids=["the same yes", "a yes", "a no", "taken back"])
async def test_not_where_the_person_said_more_after_it(begin: Begin, what: str, then: str, told: list[str]) -> None:
    s = await _read_from_the_ask(begin, ["+1"], [what, then], None)
    assert await s.told() == told and not asks.lapsed(ME, ASK_ID)


@unread
async def test_but_where_another_answer_was_taken_back_it_lapses(begin: Begin, what: str) -> None:
    s = await _read_from_the_ask(begin, [TWO, THREE], [what, f"back {TWO}"])
    assert "ask_lapsed" in await s.told() and asks.lapsed(ME, ASK_ID)


@unread
@pytest.mark.parametrize("when", ["heard", "still in the inbox", "after the lapse"])
async def test_the_no_of_another_person_reaches_the_agent_though_the_ask_lapses(begin: Begin, what: str, when: str) -> None:
    """The whole ask lapses: a yes of anybody else counts on it no longer either."""
    s, told = await _open_channel(begin), []
    _trust(s.w, "bob", "eve")
    await s.comes(61, "+1")
    if when != "after the lapse":
        await s.comes(62, "-1", who="bob")
    if when == "heard":
        told += await s.told()
    await s.comes(63, what)
    if when == "after the lapse":
        told += await s.told()
        await s.comes(64, "-1", who="bob")
    await s.comes(65, "+1", who="eve")
    told += await s.told()
    assert asks.lapsed(ME, ASK_ID) and sorted(told) == sorted(
        ["yes", "no", "ask_lapsed", "yes expired"] if when == "heard" else ["yes expired", "no expired", "ask_lapsed", "yes expired"])


REPLIED = pytest.mark.parametrize("said", [["reply", "+1", "back +1"], ["+1", "reply", "back +1"]],
                                  ids=["reply first", "reply between"])


@unread
@REPLIED
@pytest.mark.parametrize("heard", [0, 1, 2], ids=["none heard", "one heard", "two heard"])
async def test_a_reply_is_taken_back_by_no_withdrawal(begin: Begin, what: str, said: list[str], heard: int) -> None:
    """The ask lapses though every reaction was taken back; where the agent holds none of it, it waits on."""
    s = await _read_from_the_ask(begin, said[:heard], [*said[heard:], what], None)
    told = await s.told()
    assert ("ask_lapsed" in told) == asks.lapsed(ME, ASK_ID) == (heard > 0), told
    assert ASK_ID not in asks._read_answered(ME)


@unread
@REPLIED
async def test_a_withdrawal_the_agent_heard_opened_the_ask_again(begin: Begin, what: str, said: list[str]) -> None:
    """It says that no earlier answer approves any more (RT-6.11 step 3): nothing is left to lapse."""
    s = await _read_from_the_ask(begin, said, [what], None)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID) and ASK_ID not in asks._read_answered(ME)


@unread
@pytest.mark.parametrize(("then", "told"), [(["+1"], ["yes"]), (["-1"], ["no"]), (["reply again"], ["mention expired"]),
                                            (["+1", "back +1"], [])], ids=["a yes", "a no", "a reply", "a yes taken back"])
async def test_after_a_reply_a_new_answer_alone_keeps_the_ask(begin: Begin, what: str, then: list[str],
                                                              told: list[str]) -> None:
    s = await _read_from_the_ask(begin, ["reply"], [what, *then], None)
    got, keeps = await s.told(), told in (["yes"], ["no"])
    assert asks.lapsed(ME, ASK_ID) != keeps and [t for t in got if t != "ask_lapsed"] == told, got


@unread
async def test_a_reply_this_process_handed_over_is_taken_back_by_none_either(begin: Begin, what: str) -> None:
    s = await _open_channel(begin)
    await s.comes(61, "reply")
    assert await s.told() == ["mention"]
    s.backlog.lost()
    s.logs_in(whole=True)
    for seq, one in enumerate(["reply", "+1", "back +1", what], start=61):
        await s.comes(seq, one, 9.0, pending=64 - seq)
    await _tick(s.bus)
    assert "ask_lapsed" in await s.told() and asks.lapsed(ME, ASK_ID)


async def _read_from_the_ask(begin: Begin, heard: list[str], since: list[str],
                             answers: list[str] | None = CHOICES) -> Session:
    """The agent `heard` this after the ask; the next process reads that and what came `since` back, whole."""
    s = await begin([], answers)
    s.logs_in(whole=True)
    entries = [(SEQ + n, what, OLD - n) for n, what in enumerate([*heard, *since], start=1)]
    for entry in entries[:len(heard)]:
        await s.comes(*entry)
        await _tick(s.bus)
        assert len(await s.told()) == 1
    await s.restarts()
    s.logs_in(whole=True)
    for entry in entries:
        await s.comes(*entry, pending=entries[-1][0] - entry[0])
    assert await _tick(s.bus)
    return s


@unread
@pytest.mark.parametrize("who", ["dembaca", "bob"])
async def test_the_position_stays_before_it_until_the_asks_can_be_read(begin: Begin, what: str, who: str) -> None:
    """Then only the yes of its own person lapses."""
    s = await _open_channel(begin)
    await s.comes(61, "+1")
    assert await s.told() == ["yes"]
    yes_of, s.bus.yes_of = s.bus.yes_of, lambda ch, anchor: None
    await s.comes(62, what, who=who)
    assert _position(s) == {"home": 61} and not asks.lapsed(ME, ASK_ID)
    s.bus.yes_of = yes_of
    s.bus._lapses_again()
    assert asks.lapsed(ME, ASK_ID) == (who == "dembaca") and _position(s) == {"home": 62}
