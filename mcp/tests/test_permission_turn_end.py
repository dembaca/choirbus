"""RT-6.13 step 5 (#1680): what the turn's end does with open permission prompts. The Stop hook also runs
while a background subagent waits at its dialog, so every prompt closes only when the hook's report of the
background work names no subagent; else only those that are surely the main conversation's. A prompt that
stays open is judged as before. All of it over the hook API's routes."""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from prompt_host import BASH, ID, KEY, OTHER_KEY, deny, pinned_state, signed
from prompt_turns import Turns, session
from test_planb_piece7 import ALL_PIECES

from choirbus import background, permission

MAIN, DOUBT = "fghij", "kmnop"


@pytest.fixture
async def turns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Turns]:
    async with session(monkeypatch, tmp_path) as made:
        yield made


async def _reports(turns: Turns, subagents: int, jobs: int = 0) -> None:
    assert await turns.post("/v1/background", {"subagents": subagents, "jobs": jobs}) == 200


async def _ends(turns: Turns, subagents: int | None = None, *, jobs: int = 0, state: str = "idle") -> None:
    """The Stop hook: its report, unless that is lost, then the status."""
    if subagents is not None:
        await _reports(turns, subagents, jobs)
    until = {"until": int(turns.now) + 600} if state == "listening" else {}
    assert await turns.post("/v1/presence", {"state": state, **until}) == 200


async def _three(turns: Turns) -> None:
    """A subagent's prompt, the main conversation's, and one nobody reported, far enough apart."""
    await turns.asked(subagent=True)
    turns.later(30)
    await turns.asked(params=BASH | {"request_id": MAIN})
    turns.later(30)
    await turns.host.asks(BASH | {"request_id": DOUBT})
    turns.later(30)


@pytest.mark.parametrize("state", ["idle", "listening"])
@pytest.mark.parametrize("jobs", [0, 3])
async def test_with_no_subagent_left_every_prompt_closes(turns: Turns, state: str, jobs: int) -> None:
    """As before; a background shell job asks nothing and keeps nothing open."""
    await _three(turns)
    await _ends(turns, 0, jobs=jobs, state=state)
    assert turns.open() == set() and turns.host.bridge.told() == [(True, "terminal")] * 3
    assert turns.host.claude == []


@pytest.mark.parametrize("state", ["idle", "listening"])
@pytest.mark.parametrize("subagents", [1, 4, None])
async def test_with_a_subagent_or_no_report_only_the_main_conversations_closes(
        turns: Turns, state: str, subagents: int | None) -> None:
    await _three(turns)
    await _ends(turns, subagents, state=state)
    assert turns.open() == {ID, DOUBT} and turns.host.bridge.told() == [(True, "terminal")]
    assert ("closed at turn end", "answered in the terminal") in turns.host.log


IDS = ["aaaaa", "bbbbb", "ccccc", "ddddd", "eeeee"]


async def _five_wait(turns: Turns) -> list[dict[str, Any]]:
    """One more prompt of subagents than may stay open, the oldest first."""
    made = []
    for rid in IDS:
        made.append(await turns.asked(subagent=True, params=BASH | {"request_id": rid}))
        turns.later(30)
    return made


async def test_the_fifth_that_may_wait_closes_the_oldest(turns: Turns) -> None:
    assert permission.MAYBE_WAITING_MAX == len(IDS) - 1
    await _five_wait(turns)
    assert turns.open() == set(IDS)  # only a turn's end or the person's next prompt closes
    await _ends(turns, 5)
    assert turns.open() == set(IDS[1:]) and turns.host.bridge.told() == [(True, "lapsed")]
    line = turns.host.bridge.notes[0]["text"]
    assert f"`{IDS[0]}`" in line and "Answered" not in line and "If it still waits, answer in the terminal" in line
    assert ("closed at turn end", "too many that may wait") in turns.host.log
    await _ends(turns, 5)
    assert turns.open() == set(IDS[1:])


async def test_the_persons_next_prompt_keeps_as_many(turns: Turns) -> None:
    await _five_wait(turns)
    await turns.person_prompts()
    assert turns.open() == set(IDS[1:])
    assert ("closed at next prompt", "too many that may wait") in turns.host.log
    assert turns.host.bridge.told() == [(True, "lapsed")]


async def test_only_the_one_the_limit_closes_is_lapsed(turns: Turns) -> None:
    """The main conversation's prompt that closes beside it was answered at the terminal."""
    await _five_wait(turns)
    await turns.asked(params=BASH | {"request_id": MAIN})
    await _ends(turns, 5)
    told = {n["id"]: (n["close"], n["outcome"]) for n in turns.host.bridge.notes if n["ok"]}
    assert told == {IDS[0]: (True, "lapsed"), MAIN: (True, "terminal")}


async def test_a_bridge_before_0_132_0_gets_the_line_without_an_outcome(turns: Turns) -> None:
    """It names no piece 14 and refuses a key it does not know."""
    turns.host.fake.pieces = ALL_PIECES
    await _five_wait(turns)
    await _ends(turns, 5)
    [note] = turns.host.bridge.notes
    assert set(note) == {"op", "channel", "id", "text", "close", "ok"} and (note["close"], note["ok"]) == (True, True)


async def test_the_main_conversations_take_no_place_of_those_that_may_wait(turns: Turns) -> None:
    for rid in IDS[:4]:
        await turns.asked(subagent=True, params=BASH | {"request_id": rid})
        turns.later(30)
    await turns.asked(params=BASH | {"request_id": MAIN})
    await _ends(turns, 4)
    assert turns.open() == set(IDS[:4])


async def test_an_answer_to_a_prompt_closed_by_the_limit_does_nothing(turns: Turns) -> None:
    host = turns.host
    host.pins = pinned_state(KEY)
    made = await _five_wait(turns)
    await _ends(turns, 5)
    await host.answered(signed(made[0]))
    await host.answered(deny(request=IDS[0]))
    await host.dm(f"yes {IDS[0]}")
    await host.dm(f"no {IDS[0]}")
    assert host.claude == [] and turns.open() == set(IDS[1:])


async def test_an_old_report_says_nothing_about_this_turn(turns: Turns) -> None:
    await turns.asked(subagent=True)
    await _reports(turns, 0)
    turns.later(background.TURN_END_SEC + 1)
    await _ends(turns)
    assert turns.open() == {ID}


async def test_the_report_of_the_turn_before_says_nothing_about_this_one(turns: Turns) -> None:
    await _ends(turns, 0)
    await turns.works()
    await turns.asked(subagent=True)
    await _ends(turns)
    assert turns.open() == {ID}


async def test_the_prompts_close_with_the_turn_the_last_subagent_starts(turns: Turns) -> None:
    """Each subagent that ends starts a turn of the main conversation (`working` without the person)."""
    await turns.asked(subagent=True)
    await _ends(turns, 2)
    for left, still in ((1, {ID}), (0, set())):
        turns.later(600)
        await turns.works()
        assert turns.open() == {ID}
        await _ends(turns, left)
        assert turns.open() == still
    assert turns.host.bridge.told() == [(True, "terminal")]


async def test_a_kept_prompt_takes_a_signed_yes_after_the_turns_end(turns: Turns) -> None:
    host = turns.host
    made = await turns.asked(subagent=True)
    await _ends(turns, 1)
    turns.later(60)
    await host.answered(signed(made))
    assert host.claude == ["allow"] and turns.open() == set()


async def test_a_kept_prompt_is_judged_as_before(turns: Turns) -> None:
    """No unsigned yes on a host that pins keys, no stranger, no other key, call or prompt; a no counts."""
    host = turns.host
    made = await turns.asked(subagent=True)
    await _ends(turns, 1)
    turns.later(60)
    await host.dm(f"yes {ID}")
    await host.dm(f"yes {ID}", sender="mallory")
    await host.dm(f"no {ID}", sender="mallory")
    await host.answered(signed(made), sender="mallory")
    await host.answered(signed(made, OTHER_KEY))
    await host.answered(signed(made, digest="A" * 43))
    await host.answered(deny(ref="A" * 43))
    assert host.claude == [] and turns.open() == {ID}
    await host.answered(deny())
    assert host.claude == ["deny"] and turns.open() == set()


async def test_a_kept_prompt_takes_no_yes_after_24_hours(turns: Turns) -> None:
    host = turns.host
    made = await turns.asked(subagent=True)
    await _ends(turns, 1)
    turns.later(permission.MAX_AGE_SEC + 1)
    host.pins = pinned_state(KEY)
    await host.answered(signed(made))
    assert host.claude == [] and turns.open() == set()
