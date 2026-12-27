"""RT-6.65 step 4 with RT-6.11 step 3: a choice that replaces one the agent holds by its asks file reaches it whatever
became of the backlog, and so does its withdrawal."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ME
from test_two_people_marks import _reaction_body, _wired
from test_withdrawn_marks import _back_body, _off

from choirbus import asks, backlog, server
from choirbus.natsbus import NatsBus

ANSWERS = ["wait", "stop", "delete it"]


class Next:
    """The agent has the third answer (60) from the process before; this one has its login and its connection was
    lost once. The backlog never becomes whole."""

    def __init__(self, w: World, bus: NatsBus, b: backlog.Backlog, now: float) -> None:
        self.w, self.bus, self.b, self.now = w, bus, b, now

    async def comes(self, seq: int, body: bytes, pending: int = 0) -> None:
        await _comes(self.bus, seq, body, self.now - 30, pending)

    async def lost(self) -> None:
        self.b.lost()
        self.b.logged_in(time.time() - backlog.SETTLE_SEC - 5)

    async def told(self) -> list[Any]:
        await self.bus._backlog_tick()
        await asyncio.sleep(0.05)
        events = await self.w.inbox.take(timeout_sec=0.3)
        items = await server._event_items(events)
        await self.w.inbox.ack(events)
        return ["taken back" if i.get("withdrawn") else i.get("chosen") for i in items]


async def _comes(bus: NatsBus, seq: int, body: bytes, at: float, pending: int = 0) -> None:
    reply = f"$JS.ACK.BUS.{bus.name}_hu_home.1.{seq}.{seq - 59}.{int(at * 1e9)}.{pending}"
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", reply, body)
    await asyncio.sleep(0.05)


@pytest.fixture
async def after(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Next]:
    path, now = tmp_path / "m.json", time.time()
    w, bus, _ = _wired(monkeypatch, path)
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Which?", answers=ANSWERS, at=now - 900)
    await w.inbox.ensure_connected()
    await _comes(bus, 60, _reaction_body(SEQ, "three"), now - 600)
    events = await w.inbox.take(timeout_sec=1)
    assert [i["chosen"] for i in await server._event_items(events)] == ["delete it"]
    await w.inbox.ack(events)
    await w.inbox.close()
    w, bus, b = _off(monkeypatch, path)
    b.offset, b.heard = 0.0, w.port._heard
    await w.inbox.ensure_connected()
    b.logged_in(now - 100)
    yield Next(w, bus, b, now)
    await w.inbox.close()


@pytest.mark.parametrize("lost", ["before it", "after it"])
async def test_a_choice_that_replaces_one_the_agent_holds_reaches_it(after: Next, lost: str) -> None:
    if lost == "after it":
        await after.comes(61, _reaction_body(SEQ, "one"))
    await after.lost()
    await after.comes(61, _reaction_body(SEQ, "one"), pending=1)
    assert await after.told() == ["wait"]
    assert asks.chosen_answers(ME)[ASK_ID] == "wait"


@pytest.mark.parametrize("heard", [True, False], ids=["heard", "still in the inbox"])
async def test_the_withdrawal_of_that_choice_leaves_none(after: Next, heard: bool) -> None:
    await after.lost()
    await after.comes(61, _reaction_body(SEQ, "one"), pending=1)
    first = await after.told() if heard else await after.bus._backlog_tick() or []
    await after.comes(62, _back_body(SEQ, "one"))
    assert (first + await after.told())[-1:] == ["taken back"]
    assert ASK_ID not in asks.chosen_answers(ME) and ASK_ID not in asks._read_answered(ME)


async def test_the_choice_goes_on_nowhere_where_the_file_cannot_be_read(after: Next,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    await after.lost()
    await after.comes(61, _reaction_body(SEQ, "one"), pending=1)
    with monkeypatch.context() as m:
        m.setattr(asks, "_path", lambda _uid: Path("/dev/null/none"))
        assert asks.heard_answer(ME, ASK_ID, "hu:dembaca") == ""
        assert await after.told() == []


GO = ["go", "no-go"]
YES_THEN_NO = ["+1", "-1"]


@pytest.mark.parametrize("last", [True, False], ids=["last word", "seen before 0.133.0"])
@pytest.mark.parametrize(("answers", "before", "emoji", "told"), [
    *((GO, before, emoji, []) for before in ([], ["-1"], ["+1"], ["two"], YES_THEN_NO)
      for emoji in ("one", "+1", "white_check_mark")),
    (GO, ["+1"], "two", ["no-go"]), (GO, [], "two", ["no-go"]), (GO, ["+1"], "-1", ["no-go"]),
    ([], ["+1"], "one", []), ([], ["two"], "one", []), ([], ["+1"], "two", [None]),
    (ANSWERS, [], "one", []), (ANSWERS, [], "two", []), (ANSWERS, ["three"], "+1", []),
    (ANSWERS, ["three"], "two", ["stop"]),
])
async def test_what_goes_on_of_an_answer_that_is_not_sure(  # noqa: PLR0913
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, last: bool, answers: list[str], before: list[str],
        emoji: str, told: list[str | None]) -> None:
    """On an ask not known to offer three or four answers a keycap is judged as the thumb of its place."""
    now, person = time.time(), "hu:dembaca"
    w, bus, _ = _wired(monkeypatch, tmp_path / "m.json")
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Merge?", answers=answers, at=now - 900)
    for n, was in enumerate(before):
        asks.handed(ME, asks.seen_key(ASK_ID, person, was), ASK_ID, person,
                    asks.word_of(was, int(now - 600 + n) * 1000) if last else None)
    await w.inbox.close()
    w, bus, b = _off(monkeypatch, tmp_path / "m.json")
    b.offset, b.heard = 0.0, w.port._heard
    await w.inbox.ensure_connected()
    try:
        b.logged_in(now - 100)
        n = Next(w, bus, b, now)
        await n.lost()
        await n.comes(61, _reaction_body(SEQ, emoji), pending=1)
        assert await n.told() == told
        assert (ASK_ID in asks.chosen_answers(ME)) is any(told)
    finally:
        await w.inbox.close()


def test_the_servers_ask_for_a_held_request_offers_three(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Also where the file does not say so: no answer to it goes on for its place."""
    w, _, b = _wired(monkeypatch, tmp_path / "m.json", ask=False)
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, kind="question",
             typed={"class": "approach", "object": "n1:home:1", "scope": asks.FOREIGN_SCOPE})
    assert w.port._heard("home", backlog.Item(61, "dembaca", backlog.REACTION, SEQ, "two")) == backlog.Heard("", True)


@pytest.mark.parametrize(("said", "heard"), [
    (["three"], "three"), (["+1"], "+1"), (["white_check_mark"], "+1"), (["-1"], ""), (["three", "-1"], ""),
    (["eyes"], ""), ([], ""),
])
@pytest.mark.parametrize("last", [True, False], ids=["last word", "seen before 0.133.0"])
def test_what_the_agent_has_of_a_person(said: list[str], heard: str, last: bool) -> None:
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Which?", answers=ANSWERS)
    for n, emoji in enumerate(said):
        asks.handed(ME, asks.seen_key(ASK_ID, "hu:dembaca", emoji), ASK_ID, "hu:dembaca",
                    asks.word_of(emoji, 1000 + n) if last else None)
    got = asks.heard_answer(ME, ASK_ID, "hu:dembaca")
    if last:
        assert got == heard
    else:  # the keys tell no order: an answer that was seen may stand
        assert got == next((e for e in said if e not in ("-1", "eyes")), "")
    assert asks.heard_answer(ME, ASK_ID, "hu:mallory") == ""
