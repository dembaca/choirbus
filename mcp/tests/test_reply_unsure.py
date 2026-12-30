"""RT-6.65 step 4, RT-6.11: a reply on an open ask from a backlog that is not whole. It reaches the agent `stale`, so it
approves nothing and a no in it is read; where the agent holds an answer to that ask, the ask lapses as by an unsure
answer. From a backlog that is whole a reply goes on as ever."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from test_answer_unsure import CHOICES, NOW, OLD, ONE, THREE, Session, _position
from test_backlog_tried_again import _breaks, _post, _tick
from test_console_answer import ASK_ID, SEQ
from test_nats_port import ME

from choirbus import asks, backlog, comeback, nats_port

SECOND_REPLY = "second reply"  # another post than `reply`
READ_BACK = 9.0  # minutes ago: past the position of the process before, before the login
SECOND = nats_port.post_id("home", SEQ + 1)
Begin = Callable[..., Any]
Items = list[dict[str, Any]]


class Replies(Session):
    async def comes(self, seq: int, what: str, minutes: float = NOW, pending: int = 0, who: str = "dembaca") -> None:
        if what != SECOND_REPLY:
            return await super().comes(seq, what, minutes, pending, who)
        self.number += 1
        ns = int((time.time() - minutes * 60) * 1e9)
        reply = f"$JS.ACK.BUS.{self.bus.name}_hu_home.1.{seq}.{self.number}.{ns}.{pending}"
        await self.bus._on_person_deliver("home", f"bus.hu.home.{who}", reply, _post(SEQ, "t"))
        await asyncio.sleep(0.05)


@pytest.fixture
async def begin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Begin]:
    s = Replies(monkeypatch, tmp_path / "m.json")

    async def go(given: list[str], answers: list[str] | None = None) -> Session:
        await s.begins(given, answers)
        await s.restarts()
        return s
    yield go
    await s.w.inbox.close()


async def _items(s: Session) -> Items:
    out: Items = []
    while got := await s.w.items(timeout=0.15):
        await s.w.inbox.ack([e for e, _i in got])
        out += [i for _e, i in got]
    return out


def _lapsed_and_stale(items: Items) -> bool:
    """The agent is told that its ask lapsed and gets the reply, which approves nothing."""
    by_kind = {i["kind"]: i for i in items}
    return len(items) == 2 and by_kind.keys() == {"ask_lapsed", "mention"} and _stale(by_kind["mention"])


def _stale(item: dict[str, Any]) -> bool:
    return (item["stale"], item["stale_hint"], item["from_trusted_human"]) == (True, comeback.HINTS[comeback.UNSURE], False)


def _gap(s: Session, how: str) -> int:
    """Why the backlog is not whole; how many more the consumer has to deliver."""
    if how == "missed":
        s.logs_in(whole=True)
        s.number = 1
    elif how == "cut":
        s.logs_in(whole=True)
        s.backlog.cut = (s.backlog.cuts_id, frozenset({"home"}))
    return int(how == "more to come")


@pytest.mark.parametrize("how", ["missed", "cut", "more to come", "no record"])
@pytest.mark.parametrize(("given", "answers"), [
    ("+1", None), ("reply", None), ("+1", ["go", "no-go"]), ("-1", ["keep it", "delete it"]), (THREE, CHOICES),
    ("four", [*CHOICES, "ask"]),
], ids=["yes", "yes as a reply", "go", "the second of two", "three", "four"])
async def test_where_the_agent_holds_an_answer_the_ask_lapses_and_the_reply_arrives(
        begin: Begin, given: str, answers: list[str] | None, how: str) -> None:
    s = await begin([given], answers)
    pending = _gap(s, how)
    await s.comes(61, SECOND_REPLY, READ_BACK, pending=pending)
    s.backlog.login_at -= backlog.SETTLE_SEC + 5
    assert await _tick(s.bus)
    assert _lapsed_and_stale(await _items(s))
    assert asks.lapsed(ME, ASK_ID) and ASK_ID not in asks._read_answered(ME) and _position(s) == {"home": 61}


async def test_so_does_one_that_came_after_the_login_while_more_is_to_come(begin: Begin) -> None:
    s = await begin(["+1"])
    await s.comes(61, "reply", NOW, pending=1)
    assert await _tick(s.bus)
    assert _lapsed_and_stale(await _items(s)) and asks.lapsed(ME, ASK_ID)


async def test_so_does_one_from_before_a_lost_connection(begin: Begin) -> None:
    s = await begin(["+1"])
    await s.comes(61, "reply")
    s.bus._backlog_waits()
    s.logs_in()
    await s.comes(62, "eyes")
    assert await _tick(s.bus)
    assert _lapsed_and_stale(await _items(s)) and asks.lapsed(ME, ASK_ID)


async def test_so_does_one_that_comes_while_the_verdict_is_handed_on(begin: Begin) -> None:
    s = await begin(["+1"])
    assert s.backlog.due(time.time(), ready=True) == [("home", [], [])]
    s.bus._backlog_left = [("home", [], [])]
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    assert _lapsed_and_stale(await _items(s)) and asks.lapsed(ME, ASK_ID)


async def test_another_persons_answer_is_one_the_agent_holds(begin: Begin) -> None:
    """Which answer a reply speaks of nobody can tell."""
    s = await begin([])
    at = int(time.time() * 1000) - 60000
    asks.handed(ME, asks.seen_key(ASK_ID, "hu:bob", "+1"), ASK_ID, "hu:bob", asks.Word("yes", at))
    asks.answered(ME, ASK_ID, chosen="yes")
    counted = {(ASK_ID, "hu:bob"): asks.Word("yes", at)}
    asks._write(ME, *asks._read(ME), counted=counted)
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    assert _lapsed_and_stale(await _items(s)) and asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize("given", [[], ["eyes"], ["-1"], ["+1", "-1"], ["+1", "back +1"]],
                         ids=["none", "a remark", "a no", "a no since", "taken back"])
async def test_where_it_holds_none_the_ask_waits_on_and_the_reply_arrives(begin: Begin, given: list[str]) -> None:
    s = await begin(given)
    seq = 60 + len(given)
    await s.comes(seq, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    (item,) = await _items(s)
    assert _stale(item) and not asks.lapsed(ME, ASK_ID) and asks.is_open(ME, ASK_ID)
    assert ASK_ID not in asks.chosen_answers(ME) and _position(s) == {"home": seq}


async def test_an_answer_heard_before_the_words_were_kept_is_known_by_its_seen_key(begin: Begin) -> None:
    s = await begin([])
    asks.handed(ME, asks.seen_key(ASK_ID, "hu:dembaca", "+1"), ASK_ID, "hu:dembaca", None)
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    assert _lapsed_and_stale(await _items(s))


async def test_the_reply_of_somebody_who_may_not_approve_lapses_nothing(begin: Begin) -> None:
    s = await begin(["+1"])
    await s.comes(61, "reply", READ_BACK, pending=1, who="mallory")
    assert await _tick(s.bus)
    (item,) = await _items(s)
    assert _stale(item) and not asks.lapsed(ME, ASK_ID) and ASK_ID in asks._read_answered(ME)


async def test_nor_does_a_reply_where_only_somebody_who_may_not_approve_answered(begin: Begin) -> None:
    s = await begin([])
    asks.handed(ME, asks.seen_key(ASK_ID, "hu:mallory", "+1"), ASK_ID, "hu:mallory",
                asks.Word("yes", int(time.time() * 1000) - 60000))
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    (item,) = await _items(s)
    assert _stale(item) and not asks.lapsed(ME, ASK_ID)


async def test_nobody_is_ruled_out_while_the_attestation_cannot_be_read(begin: Begin) -> None:
    s = await begin(["+1"])
    del s.w.fake.attestations[ME]
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    assert _lapsed_and_stale(await _items(s)) and asks.lapsed(ME, ASK_ID)


async def test_only_the_ask_it_stands_under_lapses(begin: Begin) -> None:
    s = await begin(["+1"])
    asks.add(ME, SECOND, "dembaca", SECOND, title="And that?", at=time.time() - 3600)
    asks.answered(ME, SECOND, chosen="yes")
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    assert asks.lapsed_asks(ME) == {ASK_ID} and SECOND in asks._read_answered(ME)


@pytest.mark.parametrize("comes", [NOW, READ_BACK], ids=["live", "read back"])
@pytest.mark.parametrize("lost", [False, True])
async def test_from_a_whole_backlog_it_goes_on_as_ever(begin: Begin, comes: float, lost: bool) -> None:
    """Also where a verdict before the last login had found it not whole."""
    s = await begin(["+1"])
    if lost:
        await s.comes(61, "reply", comes, pending=1)
        _breaks(s.bus, 61)
        assert not await _tick(s.bus)
        s.bus._backlog_waits()
        s.bus._on_person = s.w.port._on_person
        asks._lapsing.clear()
        file = asks._path(ME)
        file.write_text("".join(x for x in file.read_text().splitlines(True) if not x.endswith(":lapsed\n")))
    s.logs_in(whole=True)
    await s.comes(61, "reply", comes)
    assert await _tick(s.bus)
    (item,) = [i for i in await _items(s) if i["kind"] != "ask_lapsed"]
    assert "stale" not in item and item["from_trusted_human"] and not asks.lapsed(ME, ASK_ID)
    assert s.backlog.whole is not lost


# --- never twice ------------------------------------------------------------------------------------

async def test_what_the_process_before_had_done_is_not_handed_on_again(begin: Begin) -> None:
    """At or below its position, or named as done past it."""
    s = await begin(["+1", "reply", SECOND_REPLY])
    marks = backlog.load_marks(s.path)
    marks.seq, marks.done, marks.clean = {"home": 61}, {"home": [62]}, True
    backlog.save_marks(s.path, marks)
    await s.restarts()
    for n, seq in enumerate((60, 61, 62)):
        await s.comes(seq, ("+1", "reply", SECOND_REPLY)[n], OLD + 1, pending=3 - n)
    assert await _tick(s.bus)
    assert await _items(s) == [] and not asks.lapsed(ME, ASK_ID)


async def test_while_the_lapse_is_not_written_the_next_process_tries_it_again_and_tells_the_reply_once(
        begin: Begin) -> None:
    s = await begin(["+1"])
    await s.comes(61, "reply", READ_BACK, pending=1)
    s.bus.lapse_ask = lambda *_a: False
    assert await _tick(s.bus)
    (item,) = await _items(s)
    assert _stale(item) and _position(s) == {"home": 60}
    await s.restarts()
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert await _tick(s.bus)
    assert [i["kind"] for i in await _items(s)] == ["ask_lapsed"]
    assert asks.lapsed(ME, ASK_ID) and _position(s) == {"home": 61}


async def test_a_hand_over_tried_again_keeps_one_lapse_waiting(begin: Begin) -> None:
    s = await begin(["+1"])
    _breaks(s.bus, 61, 2)
    s.bus.lapse_ask = lambda *_a: False
    await s.comes(61, "reply", READ_BACK, pending=1)
    assert [await _tick(s.bus) for _ in range(3)] == [False, False, True]
    assert len(s.bus._lapses) == 1 and [_stale(i) for i in await _items(s)] == [True]


# --- a thread the event names by its Mattermost root, or an ask past its 24 h ------------------------

def _entry(**how: Any) -> comeback.Entry:
    return comeback.Entry("p", 300.0, reply=True, cut=True, **how)


async def _unread(_ch: str, _root: str) -> comeback.Thread:
    raise AssertionError("nothing to read")


async def _under_the_ask(_ch: str, _root: str) -> comeback.Thread:
    return comeback.Thread(comeback.OPEN_ASK, ASK_ID)


@pytest.mark.parametrize("mention", [True, False])
async def test_a_reply_the_sessions_records_know_as_an_open_asks_goes_on_stale(mention: bool) -> None:
    known = _entry(mention=mention, local=comeback.Thread(comeback.OPEN_ASK, ASK_ID))
    got = await comeback.judge([known], comeback.Reads(_unread))
    assert got == {"p": comeback.Verdict(True, comeback.UNSURE, ASK_ID)}


async def test_one_found_under_an_open_ask_by_the_threads_read_lapses_it_too(begin: Begin,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    s = await begin(["+1"])
    port = s.w.port
    monkeypatch.setattr(port, "_back_thread", _under_the_ask)
    s.w.fake.lapses_unsure = s.bus.lapses_unsure
    ev = nats_port.natsbus.PersonEvent("home", "dembaca", 61, time.time() - 540, nats_port.natsbus.PersonMessage(
        "post", "s" * 26, "dembaca", text=f"@{ME} stop", mm_root="r" * 26), True, backlog.CUT)
    await port._on_person(ev)
    await asyncio.sleep(0.05)
    assert _lapsed_and_stale(await _items(s)) and asks.lapsed(ME, ASK_ID)


async def test_the_servers_own_ask_for_a_held_request_does_not_lapse(begin: Begin, monkeypatch: pytest.MonkeyPatch) -> None:
    s = await begin(["+1"])
    monkeypatch.setattr(asks, "is_foreign", lambda _uid, pid: pid == ASK_ID)
    assert not s.w.port._agent_has("home", backlog.Item(61, "dembaca", backlog.POST, SEQ))


async def test_an_unsure_choice_still_lapses_as_before(begin: Begin) -> None:
    s = await begin([THREE], CHOICES)
    await s.comes(61, ONE, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"]
