"""RT-6.65 step 5 with RT-6.11 step 3 (#1660): an answer that leaves the session's hands because its person took it
back, and the withdrawal itself, hold the durable people position no longer than any event handed over or dropped."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_console_answer import SEQ, World
from test_nats_port import ME
from test_two_people_marks import _answer_body, _reaction_body, _wired

from choirbus import asks, backlog, server
from choirbus.backlog import REACTION, UNREACTION, Item, survivors
from choirbus.model import Reaction
from choirbus.natsbus import NatsBus


def _back_body(ref: int, emoji: str = "+1") -> bytes:
    return json.dumps(json.loads(_reaction_body(ref, emoji)) | {"kind": "unreaction"}).encode()


async def _comes(w: World, bus: NatsBus, sseq: int, cseq: int, body: bytes, minutes: int,
                 pending: int = 0) -> None:
    """A person's event of home at the stream's time `minutes` ago, `pending` more behind it, read by the inbox."""
    ns = int((time.time() - minutes * 60) * 1e9)
    reply = f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{ns}.{pending}"
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", reply, body)
    await asyncio.sleep(0.05)


def _off(monkeypatch: pytest.MonkeyPatch, path: Path) -> tuple[World, NatsBus, backlog.Backlog]:
    """The next process of a session that was off, its ask open: what comes is judged as backlog."""
    w, bus, b = _wired(monkeypatch, path, {"home": [SEQ]}, ask=False)
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    return w, bus, b


async def test_an_answer_that_goes_with_its_withdrawal_holds_no_position(monkeypatch: pytest.MonkeyPatch,
                                                                         tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ), 9)
        assert backlog.load_marks(path).seq.get("home", 0) < 60  # it waits in the queue
        await _comes(w, bus, 61, 2, _back_body(SEQ), 8)
        assert await w.inbox.take(timeout_sec=0.2) == []
        assert backlog.load_marks(path).seq == {"home": 61}
    finally:
        await w.inbox.close()


async def test_a_withdrawal_holds_the_position_until_it_is_handed_over(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ), 9)
        await w.inbox.ack(await w.inbox.take(timeout_sec=1))
        assert backlog.load_marks(path).seq == {"home": 60}
        await _comes(w, bus, 61, 2, _back_body(SEQ), 8)
        assert backlog.load_marks(path).seq == {"home": 60}
        events = await w.inbox.take(timeout_sec=1)
        assert [(e.raw or {}).get("withdrawn") for e in events] == [True]
        await w.inbox.ack(events)
        assert backlog.load_marks(path).seq == {"home": 61}
    finally:
        await w.inbox.close()


async def test_an_answer_given_back_after_its_withdrawal_holds_no_position(monkeypatch: pytest.MonkeyPatch,
                                                                           tmp_path: Path) -> None:
    """The push of the 👍 fails after the agent heard the withdrawal: dropped in `nack`, and the position moves on."""
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ), 9)
        yes = await w.inbox.take(timeout_sec=1)
        await _comes(w, bus, 61, 2, _back_body(SEQ), 8)
        back = await w.inbox.take(timeout_sec=1)
        assert len(yes) == len(back) == 1
        await w.inbox.ack(back)
        assert backlog.load_marks(path).seq.get("home", 0) < 60
        w.inbox.nack(yes)
        assert await w.inbox.take(timeout_sec=0.2) == []
        assert backlog.load_marks(path).seq == {"home": 61}
        assert {x.answer for x in asks.last_words(ME).values()} == {asks.WITHDRAWN}
    finally:
        await w.inbox.close()


@pytest.mark.parametrize("before, taken, told, last", [
    ("+1", "-1", True, asks.WITHDRAWN),   # the yes ended with the no
    ("one", "two", True, asks.WITHDRAWN),  # and one choice with the other, which is never told
    ("+1", "+1", True, asks.WITHDRAWN),   # the yes it heard is the one taken back
    ("-1", "+1", False, "no"),            # a no stands: a yes that came and went approves nothing
    ("", "-1", False, None),              # only a remark heard before: as if never given
    ("", "+1", False, None),
])
async def test_an_answer_given_and_taken_back_while_the_agent_was_off_ends_the_one_it_heard(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, before: str, taken: str, told: bool, last: str | None) -> None:
    """RT-6.65 step 4: the agent heard `before` at 60 and stopped; `taken` at 61 and its withdrawal at 62 are read
    back. Only the withdrawal is ever told, never the answer it took back."""
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ, before or "eyes"), 10)
        events = await w.inbox.take(timeout_sec=1)
        assert len(events) == 1
        await w.inbox.ack(events)
    finally:
        await w.inbox.close()
    w2, bus2, _b2 = _off(monkeypatch, path)
    try:
        await w2.inbox.ensure_connected()
        await _comes(w2, bus2, 61, 1, _reaction_body(SEQ, taken), 9, pending=1)
        await _comes(w2, bus2, 62, 2, _back_body(SEQ, taken), 8)
        await bus2._backlog_tick()
        await asyncio.sleep(0.05)
        events = await w2.inbox.take(timeout_sec=0.3)
        assert [(e.raw["emoji"], e.raw.get("withdrawn")) for e in events] == ([(taken, True)] if told else [])
        await w2.inbox.ack(events)
        assert [x.answer for x in asks.last_words(ME).values()] == ([last] if last else [])
        assert backlog.load_marks(path).seq == {"home": 62}
    finally:
        await w2.inbox.close()


async def test_a_withdrawal_while_the_agent_was_off_is_told_once_by_the_next_processes(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.11 step 3 over a restart: 👍 60 heard, taken back at 61 with no process running."""
    path = tmp_path / "m.json"
    told: list[list[Any]] = []
    for n in range(3):
        w, bus, b = _wired(monkeypatch, path, {"home": [SEQ]} if n else None, ask=n == 0)
        bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
        bus._presence_read = True
        b.cuts_id = "a" * 32
        b.cut = (b.cuts_id, frozenset())
        try:
            await w.inbox.ensure_connected()
            seq, body = (61, _back_body(SEQ)) if n else (60, _reaction_body(SEQ))
            await _comes(w, bus, seq, 1, body, 10 if n == 0 else 8)
            if n:
                await bus._backlog_tick()
                await asyncio.sleep(0.05)
            events = await w.inbox.take(timeout_sec=0.3)
            told.append([(e.raw or {}).get("withdrawn", False) for e in events])
            await w.inbox.ack(events)
        finally:
            await w.inbox.close()
    assert told == [[False], [True], []]


@pytest.mark.parametrize("processed, done", [(0, False), (0, True), (60, False)])
def test_the_backlog_hands_on_the_withdrawal_alone_whatever_became_of_the_yes_before(processed: int,
                                                                                     done: bool) -> None:
    """RT-6.65 step 4: 👍 60, 👎 61, taken back at 62. A 👍 still waiting goes first, and the withdrawal ends it."""
    group = [Item(60, "dembaca", REACTION, SEQ, "+1", at=1.0, done=done),
             Item(61, "dembaca", REACTION, SEQ, "-1", at=2.0), Item(62, "dembaca", UNREACTION, SEQ, "-1", at=3.0)]
    got = survivors(group, frozenset({SEQ}), processed, backlog.NEVER)
    assert [(i.seq, i.unheard) for i in got] == (
        [(62, (2.0, 0.0))] if done or processed else [(60, (0.0, 0.0)), (62, (2.0, 1.0))])


def test_an_answer_after_the_withdrawn_one_is_the_word() -> None:
    group = [Item(61, "dembaca", REACTION, SEQ, "-1"), Item(62, "dembaca", UNREACTION, SEQ, "-1"),
             Item(63, "dembaca", REACTION, SEQ, "+1")]
    assert [i.seq for i in survivors(group, frozenset({SEQ}), 0, backlog.NEVER)] == [63]


def _go(w: World) -> bytes:
    """dembaca's console answer `go` to the open ask, with the hash of the card shown."""
    return json.dumps(json.loads(_answer_body()) | {"ask": SEQ, "card": w.card()}).encode()


async def _console(w: World, bus: NatsBus, sseq: int, cseq: int, body: bytes, *, minutes: int, pending: int = 0) -> None:
    ns = int((time.time() - minutes * 60) * 1e9)
    await bus._on_person_deliver("home", "bus.ans.home.dembaca",
                                 f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{ns}.{pending}", body)
    await asyncio.sleep(0.05)


CONSOLE = "console go"


@pytest.mark.parametrize("heard, away, told", [
    (CONSOLE, ["+1", "back +1"], []),                              # nothing in the chat takes the console's go back
    ("+1", ["white_check_mark", "back white_check_mark"], []),     # the 👍 still stands in the chat and says the same
    (CONSOLE, ["-1", "back -1", "+1", "back +1"], ["+1"]),         # a no since ended the go: it does not come back
    ("+1", ["-1", "back -1", "white_check_mark", "back white_check_mark"], ["white_check_mark"]),
])
async def test_the_same_answer_given_and_taken_back_while_off_leaves_the_one_heard(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, heard: str, away: list[str], told: list[str]) -> None:
    """RT-6.65 step 4, RT-6.11 step 3: as live, an answer heard outlives the withdrawal of another one that says the
    same, when it came from the console or still stands in the chat; not when the person said something else since."""
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        if heard == CONSOLE:
            await _console(w, bus, 60, 1, _go(w), minutes=20)
        else:
            await _comes(w, bus, 60, 1, _reaction_body(SEQ, heard), 20)
        events = await w.inbox.take(timeout_sec=1)
        assert len(events) == 1
        await w.inbox.ack(events)
    finally:
        await w.inbox.close()
    before = asks.last_words(ME)
    assert [x.answer for x in before.values()] == ["yes"]
    w2, bus2, b2 = _off(monkeypatch, path)

    async def shown(ask: str) -> list[Reaction]:
        (who,) = {person for _ask, person in before}
        return [] if heard == CONSOLE else [Reaction(who, ask, heard, next(iter(before.values())).at)]

    monkeypatch.setattr(w2.port, "reactions", shown)
    try:
        await w2.inbox.ensure_connected()
        for n, what in enumerate(away):
            body = _back_body if what.startswith("back ") else _reaction_body
            await _comes(w2, bus2, 61 + n, 1 + n, body(SEQ, what.removeprefix("back ")), 15 - n, len(away) - 1 - n)
        await bus2._backlog_tick()
        await asyncio.sleep(0.05)
        events = await w2.inbox.take(timeout_sec=0.3)
        assert [(e.raw["emoji"], e.raw.get("withdrawn")) for e in events] == [(x, True) for x in told]
        await w2.inbox.ack(events)
        if told:
            assert [x.answer for x in asks.last_words(ME).values()] == [asks.WITHDRAWN]
        else:
            assert asks.last_words(ME) == before
        assert backlog.load_marks(path).seq == {"home": 60 + len(away)}
    finally:
        await w2.inbox.close()


async def test_a_console_go_still_in_the_backlog_outlives_a_thumb_taken_back(monkeypatch: pytest.MonkeyPatch,
                                                                             tmp_path: Path) -> None:
    """RT-6.65 step 4: go 60 in the console, 👍 61, taken back at 62, all while off: the go arrives and stands."""
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 59}, "at": time.time() - 900, "clean": True}))  # the one before
    World(monkeypatch)  # its ask
    w, bus, _b = _off(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _console(w, bus, 60, 1, _go(w), minutes=10, pending=2)
        await _comes(w, bus, 61, 2, _reaction_body(SEQ), 9, 1)
        await _comes(w, bus, 62, 3, _back_body(SEQ), 8)
        await bus._backlog_tick()
        await asyncio.sleep(0.05)
        events = await w.inbox.take(timeout_sec=0.3)
        (item,) = await server._event_items(events)
        assert item["answer"] == "yes" and item["via"] == "console" and "withdrawn" not in item
        await w.inbox.ack(events)
        assert [(x.answer, x.via) for x in asks.last_words(ME).values()] == [("yes", True)]
        assert backlog.load_marks(path).seq == {"home": 62}
    finally:
        await w.inbox.close()
