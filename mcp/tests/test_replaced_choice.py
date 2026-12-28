"""RT-6.65 step 4: what becomes of an answer that is not sure, by what its ask offers: a keycap that is the ask's no
goes on as every no, any other lapses, with the ask where the agent holds an earlier answer of that person."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_answer_unsure import CHOICES, ONE, THREE, TWO, Begin, begin  # noqa: F401
from test_backlog_tried_again import _tick
from test_console_answer import ASK_ID, SEQ
from test_nats_port import ME
from test_two_people_marks import _wired

from choirbus import asks, backlog

GO, PICK, LAPSED = ["go", "no-go"], ["keep it", "delete it"], ["ask_lapsed"]


@pytest.mark.parametrize(("answers", "given", "emoji", "told"), [
    *((GO, [], e, []) for e in (ONE, "+1", "white_check_mark")),
    *((GO, ["+1"], e, []) for e in ("+1", "white_check_mark")),
    (GO, ["+1"], TWO, ["choice 2"]), (GO, [], TWO, ["choice 2"]), (GO, ["+1"], "-1", ["no"]),
    ([], [], ONE, []), ([], ["+1"], TWO, ["choice 2"]),
    *((PICK, [], e, []) for e in (TWO, "-1", "+1")), *((PICK, ["+1"], e, LAPSED) for e in (TWO, "-1")),
    (PICK, ["-1"], "-1", []), (PICK, ["reply"], "-1", LAPSED),
    (CHOICES, [], TWO, []), (CHOICES, [THREE], TWO, LAPSED), (CHOICES, [THREE], ONE, LAPSED),
    (CHOICES, [THREE], "+1", LAPSED), (CHOICES, [THREE], "-1", ["no"]),
])
async def test_what_goes_on_of_an_answer_that_is_not_sure(begin: Begin, answers: list[str],  # noqa: F811
                                                          given: list[str], emoji: str, told: list[str]) -> None:
    s = await begin(given, answers)
    await s.comes(60 + len(given), emoji, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == told and asks.lapsed(ME, ASK_ID) is (told == LAPSED)


@pytest.mark.parametrize(("answers", "emoji", "told"), [
    (GO, "-1", ["no"]), (GO, TWO, ["choice 2"]), (PICK, "-1", LAPSED), (PICK, TWO, LAPSED),
])
async def test_so_does_one_read_back_after_a_yes(begin: Begin, answers: list[str], emoji: str,  # noqa: F811
                                                 told: list[str]) -> None:
    s = await begin(["+1"], answers)
    await s.comes(61, emoji, 9.0)
    assert await _tick(s.bus)
    assert await s.told() == told and asks.lapsed(ME, ASK_ID) is (told == LAPSED)


@pytest.mark.parametrize("minutes", [0.0, 9.0], ids=["live", "read back"])
async def test_a_second_answer_of_somebody_who_may_not_approve_leaves_the_ask(begin: Begin,  # noqa: F811
                                                                              minutes: float) -> None:
    s = await begin(["+1"], PICK)
    await s.comes(61, "-1", minutes, pending=1, who="bob")
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize(("emoji", "goes"), [(ONE, False), (TWO, False), (THREE, True), ("+1", False)])
def test_only_the_no_to_a_held_request_goes_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, emoji: str,
                                               goes: bool) -> None:
    """The server's ask, whose answers its file does not name."""
    w, _, b = _wired(monkeypatch, tmp_path / "m.json", {"home": [SEQ]}, ask=False)
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, kind="question",
             typed={"class": "approach", "object": "n1:home:1", "scope": asks.FOREIGN_SCOPE})
    b.offset, b.is_no = 0.0, w.port._is_no
    b.logged_in(time.time() - backlog.SETTLE_SEC - 5)
    b.add("home", backlog.Item(61, "dembaca", backlog.REACTION, SEQ, emoji, at=time.time()), pending=1)
    ((_, keep, _),) = b.due(time.time(), ready=False)
    assert [i.seq for i in keep] == ([61] if goes else [])
