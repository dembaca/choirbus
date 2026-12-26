"""RT-6.13 step 5 (#1680): what the turn's end does with open permission prompts. The Stop hook also runs
while a background subagent waits at its dialog, so every prompt closes only when the hook's report of the
background work names no subagent; else only those that are surely the main conversation's. A prompt that
stays open is judged as before. All of it over the hook API's routes."""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from prompt_host import BASH, ID, KEY, OTHER_KEY, deny, pinned_state, signed
from prompt_turns import Turns, session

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
