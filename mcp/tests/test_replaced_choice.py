"""RT-6.65 step 4: what becomes of an answer that is not sure, by what its ask offers: a keycap that is the ask's no
goes on as every no, any other lapses, with the ask where the agent holds an earlier answer of that person."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from test_answer_unsure import CHOICES, ONE, THREE, TWO, Begin, _position, begin  # noqa: F401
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
    (["go"], [], TWO, []), (["go"], ["+1"], TWO, LAPSED), ([], [], ONE, []), ([], ["+1"], TWO, ["choice 2"]),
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


@pytest.mark.parametrize(("answers", "comes", "told"), [
    (GO, ["-1"], ["no"]), (GO, [TWO], ["choice 2"]), ([], ["-1"], ["no"]), (CHOICES, ["-1"], ["no"]),
    (GO, ["+1", "-1"], ["no"]), (GO, ["-1", "+1"], []), (GO, ["-1", "back -1"], []),
    (GO, ["+1", "-1", "back +1"], ["no"]), (GO, ["-1", "+1", "back +1"], ["no"]), (GO, ["-1", ONE, "back one"], ["no"]),
    (GO, [ONE, TWO, "back one"], ["choice 2"]), (GO, ["-1", "back +1"], ["no"]),
    (GO, ["+1"], []), (PICK, ["-1"], []), (PICK, [TWO], []), (["go"], [TWO], []),
])
async def test_a_no_read_back_goes_on_where_the_agent_holds_no_answer(begin: Begin, answers: list[str],  # noqa: F811
                                                                      comes: list[str], told: list[str]) -> None:
    """As the last word of its person that stands; no ask lapses."""
    s = await begin([], answers)
    for n, what in enumerate(comes):
        await s.comes(60 + n, what, 9.0, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == told and not asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize(("who", "may", "told"), [("bob", True, ["no"]), ("bob", False, [])])
async def test_so_does_anothers_who_may_approve(begin: Begin, monkeypatch: pytest.MonkeyPatch, who: str,  # noqa: F811
                                                may: bool, told: list[str]) -> None:
    s = await begin([], GO)
    s.bus.may_count = lambda anchor: anchor == "dembaca" or may
    await s.comes(60, "-1", 9.0, pending=1, who=who)
    assert await _tick(s.bus)
    assert await s.told() == told


async def test_and_not_again_once_it_was_handed_on(begin: Begin) -> None:  # noqa: F811
    s = await begin([], GO)
    await s.comes(60, "-1", 9.0, pending=1)
    assert await _tick(s.bus) and await s.told() == ["no"]
    await s.restarts()
    await s.comes(60, "-1", 9.0, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == []


@pytest.mark.parametrize("minutes", [0.0, 9.0], ids=["live", "read back"])
async def test_a_second_answer_of_somebody_who_may_not_approve_leaves_the_ask(begin: Begin,  # noqa: F811
                                                                              minutes: float) -> None:
    s = await begin(["+1"], PICK)
    await s.comes(61, "-1", minutes, pending=1, who="bob")
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize("minutes", [0.0, 9.0], ids=["live", "read back"])
@pytest.mark.parametrize(("answers", "given", "emoji", "told"), [
    (PICK, [], "-1", []), (PICK, [], TWO, []), (PICK, ["+1"], TWO, LAPSED), (CHOICES, [], TWO, []),
    (GO, [], TWO, ["choice 2"]), (GO, ["+1"], "-1", ["no"]), (CHOICES, [], "-1", ["no"]),
])
async def test_what_the_file_says_at_the_hand_over_counts(  # noqa: PLR0913
        begin: Begin, minutes: float, answers: list[str], given: list[str], emoji: str,  # noqa: F811
        told: list[str]) -> None:
    """The asks file cannot be read at the verdict, and can be again at the hand-over."""
    s = await begin(given, answers)
    await s.comes(60 + len(given), emoji, minutes, pending=1)
    path = asks._path(ME)
    path.chmod(0)
    try:
        assert not await _tick(s.bus)
    finally:
        path.chmod(0o600)
    assert await _tick(s.bus)
    assert await s.told() == told and asks.lapsed(ME, ASK_ID) is (told == LAPSED)


@pytest.mark.parametrize("word", ["", "choice 0", "choice 5", "maybe"])
async def test_a_word_the_file_should_not_hold_is_no_earlier_answer(begin: Begin, word: str) -> None:  # noqa: F811
    """#1793: a damaged line, or a later version's, and the backlog gets its verdict. That an answer was given is still
    known by its SEEN key, so the choice that is not sure lapses the ask, and a no goes on."""
    s = await begin(["+1"], CHOICES)
    path = asks._path(ME)
    path.write_text(re.sub(r"(?m)^((?:LAST|COUNTED)=.* \d+ )yes$", rf"\g<1>{word}", path.read_text()))
    assert asks.last_words(ME) == asks.last_words(ME, asks.COUNTED) == {}
    await s.comes(61, TWO, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == LAPSED and asks.lapsed(ME, ASK_ID)
    await s.comes(62, "-1", pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["no expired"] and _position(s) == {"home": 62}


async def test_so_does_one_while_nobody_can_tell_who_may_approve(begin: Begin,  # noqa: F811
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """The session's own attestation cannot be read."""
    s = await begin([], GO)
    monkeypatch.setattr(s.w.port, "_piece4", lambda: True)
    monkeypatch.setattr(s.w.port, "_own_attestation", lambda: None)
    assert s.w.port._may_count("bob")
    await s.comes(60, "-1", 9.0, pending=1, who="bob")
    assert await _tick(s.bus)
    assert await s.told() == ["no"]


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
