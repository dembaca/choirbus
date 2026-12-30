"""RT-6.65 step 4: a no or a withdrawal read back in a backlog that is not whole goes on where the agent holds an answer
of that person which it ends (RT-6.11 step 3); where the agent holds none, a no alone, as its person's last word."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_backlog_tried_again import YES, _heard, _tick, _words
from test_console_answer import SEQ, World
from test_nats_port import ME
from test_two_people_marks import _reaction_body
from test_withdrawn_marks import _back_body, _comes, _console, _go

from choirbus import asks, backlog
from choirbus.natsbus import NatsBus


async def _off(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, given: list[str]) -> tuple[World, NatsBus]:
    """The next process of a session whose first one heard `given`; no record says that its backlog is whole."""
    w, bus = await _heard(monkeypatch, tmp_path / "m.json", given)
    b = bus.backlog
    assert b is not None
    b.next_cuts(time.time() - backlog.SETTLE_SEC - 5)
    b.logged_in(time.time() - backlog.SETTLE_SEC - 5)
    b.cut, b.offset = None, 0.0
    bus.agent_has = getattr(w.port, "_agent_has", None)
    return w, bus


async def _away(w: World, bus: NatsBus, said: list[str]) -> None:
    """What the person did meanwhile, from 70 on: a reaction, `back` its withdrawal, or the console's no."""
    for n, what in enumerate(said):
        left = len(said) - n - 1
        if what == "console no":
            body = json.dumps(json.loads(_go(w)) | {"choice": "no"}).encode()
            await _console(w, bus, 70 + n, 1 + n, body, minutes=9 - n, pending=left)
        else:
            body = _back_body if what.startswith("back ") else _reaction_body
            await _comes(w, bus, 70 + n, 1 + n, body(SEQ, what.removeprefix("back ")), 9 - n, left)


async def _told(w: World) -> list[Any]:
    await asyncio.sleep(0.05)
    got = await w.items(timeout=0.2)
    await w.inbox.ack([e for e, _i in got])
    return ["withdrawn" if i.get("withdrawn") else i.get("answer") for _e, i in got]


@pytest.mark.parametrize(("heard", "away", "told", "last"), [
    (["+1"], ["back +1"], ["withdrawn"], asks.WITHDRAWN),
    (["+1"], ["-1"], ["no"], "no"),
    (["+1"], ["console no"], ["no"], "no"),
    (["+1"], ["-1", "back -1"], ["no", "withdrawn"], asks.WITHDRAWN),  # the yes does not come back
    (["+1"], ["back +1", "+1"], ["withdrawn"], asks.WITHDRAWN),  # a yes read back never counts here
    (["+1"], ["one", "back one"], ["withdrawn"], asks.WITHDRAWN),  # the yes ended with the choice
    (["+1"], ["back one"], [], YES),  # another one than the answer it holds
    (["+1"], ["back eyes"], [], YES),
    ([], ["back +1"], [], None),
    ([], ["-1"], ["no"], "no"),
    ([], ["console no"], ["no"], "no"),
    ([], ["-1", "back -1"], [], None),
])
async def test_what_ends_an_answer_the_agent_holds_goes_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                           heard: list[str], away: list[str], told: list[str],
                                                           last: str | None) -> None:
    w, bus = await _off(monkeypatch, tmp_path, heard)
    try:
        await _away(w, bus, away)
        assert await _tick(bus)
        assert await _told(w) == told
        assert _words() == ({"dembaca": last} if last else {})
        assert bus.backlog is not None and not bus.backlog.whole
        assert backlog.load_marks(bus.backlog.path).seq == {"home": 69 + len(away)}
    finally:
        await w.inbox.close()


def test_what_the_process_before_handled_does_not_go_on_again(tmp_path: Path) -> None:
    """Up to its position, or named as done past it."""
    path = tmp_path / "m.json"
    backlog.save_marks(path, backlog.Marks({"home": 61}, 900.0, True, done={"home": [63]}))
    b = backlog.Backlog(path, {"home": [SEQ]}, now=1000.0)
    b.agent_has = lambda _ch, _i: True
    b.logged_in(1000.0)
    for seq, pending in ((61, 3), (62, 2), (63, 1), (64, 0)):
        b.add("home", backlog.Item(seq, f"p{seq}", backlog.REACTION, SEQ, "-1", at=800.0), pending)
    [(_ch, keep, _dropped)] = b.due(1000.0 + backlog.SETTLE_SEC, ready=True)
    assert [i.seq for i in keep] == [62, 64]


def test_a_no_the_agent_has_or_that_goes_on_anyway_is_no_part_of_it() -> None:
    """RT-6.65 step 4: one up to the position, and a live one, which goes on without this rule."""
    noes = [backlog.Item(seq, f"p{seq}", backlog.REACTION, SEQ, "-1", at=800.0, live=seq == 62, no=True)
            for seq in (61, 62, 63)]
    assert [i.seq for i in backlog._ending(noes, 61)] == [63]


@pytest.mark.parametrize(("last", "kind", "holds"), [
    (YES, backlog.REACTION, True), (YES, backlog.UNREACTION, True),
    ("no", backlog.REACTION, False), ("no", backlog.UNREACTION, True),
    (asks.WITHDRAWN, backlog.REACTION, False), (asks.WITHDRAWN, backlog.UNREACTION, False),
])
async def test_which_last_word_a_no_or_a_withdrawal_may_end(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, last: str,
                                                            kind: str, holds: bool) -> None:
    w, _bus = await _off(monkeypatch, tmp_path, ["+1"])
    try:
        [who] = asks.last_words(ME)
        monkeypatch.setattr(asks, "last_words", lambda _uid: {who: asks.Word(last, 1)})
        if last == asks.WITHDRAWN:  # the ask is open again (takenback.reopened)
            monkeypatch.setattr(asks, "_read_answered", lambda _uid: set())
        assert w.port._agent_has("home", backlog.Item(70, "dembaca", kind, SEQ, "-1")) is holds
    finally:
        await w.inbox.close()


def test_a_choice_does_not_come_after_a_no_that_ended_the_one_before(tmp_path: Path) -> None:
    """RT-6.65 step 4: a live choice from before a loss goes on only where the agent still holds an answer."""
    path = tmp_path / "m.json"
    backlog.save_marks(path, backlog.Marks({"home": 80}, 900.0, True))
    b = backlog.Backlog(path, {"home": [SEQ]}, now=1000.0)
    b.agent_has = lambda _ch, _i: True
    b.logged_in(1000.0)
    b.offset = 0.0
    for seq, emoji, at in ((80, "one", 700.0), (81, "-1", 800.0), (82, "two", 1001.0)):
        b.add("home", backlog.Item(seq, "dembaca", backlog.REACTION, SEQ, emoji, at=at), 82 - seq)
    b.lost()
    b.logged_in(1010.0)
    [(_ch, keep, _dropped)] = b.due(1010.0 + backlog.SETTLE_SEC, ready=True)
    assert [i.seq for i in keep] == [81]


async def test_in_doubt_whether_the_agent_holds_one_it_goes_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """While the asks file cannot be read."""
    w, _bus = await _off(monkeypatch, tmp_path, [])
    try:
        no = backlog.Item(70, "dembaca", backlog.REACTION, SEQ, "-1")
        assert w.port._agent_has("home", no) is False
        monkeypatch.setattr(asks, "readable", lambda _uid: False)
        assert w.port._agent_has("home", no) is True
    finally:
        await w.inbox.close()
