"""RT-6.13 step 5 (#1680): the person's next prompt closes the permission prompts the turn before left
open, since a turn they interrupt runs no Stop hook. One that may still wait stays open: a subagent's,
one in doubt, one asked later. Closing allows nothing. All of it over the hook API's routes."""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from prompt_host import BASH, ID, WRITE, deny, pinned_state, signed
from prompt_turns import Turns, session

from choirbus import promptorigin

SECOND, THIRD = "fghij", "kmnop"


@pytest.fixture
async def turns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Turns]:
    async with session(monkeypatch, tmp_path) as made:
        yield made


async def test_the_next_prompt_closes_what_the_turn_before_left(turns: Turns) -> None:
    host = turns.host
    await turns.asked()
    await turns.person_prompts()
    assert not host.is_open() and host.bridge.told() == [(True, "lapsed")]
    text = host.bridge.notes[0]["text"]
    assert "Closed with your next prompt" in text and "Answered in the terminal" not in text
    assert ("closed at next prompt", "the person sent the next prompt") in host.log
    assert host.claude == []  # nothing goes to Claude Code: nothing allowed, no dialog touched


async def test_a_later_answer_over_the_bus_is_refused(turns: Turns) -> None:
    host = turns.host
    host.pins = pinned_state()
    made = await turns.asked()
    await turns.person_prompts()
    await host.answered(signed(made))
    await host.answered(deny())
    await host.dm(f"yes {ID}")
    assert host.claude == [] and not host.is_open()
    assert [why for step, why in host.log if step == "unknown id"] and "verdict sent" not in dict(host.log)


# --- the three cases in which a prompt must stay open


async def test_case_a_a_subagent_waits_and_the_person_writes_on(turns: Turns) -> None:
    """A background subagent waits at its dialog across the person's prompts; it still takes an answer."""
    await turns.asked(subagent=True)
    for _ in range(2):
        await turns.person_prompts()
    assert turns.host.is_open() and turns.host.bridge.notes == []
    await turns.host.answered(deny())
    assert turns.host.claude == ["deny"]


async def test_case_b_the_report_is_missing(turns: Turns) -> None:
    await turns.host.asks()
    await turns.reported("Write")  # another tool's report says nothing about it
    await turns.person_prompts()
    assert turns.host.is_open() and turns.host.bridge.notes == []


@pytest.mark.parametrize("subagent", [False, True])
async def test_case_c_the_report_comes_after_the_persons_prompt(turns: Turns, subagent: bool) -> None:
    """Nobody can say yet whose prompt it is. A report closes nothing by itself, whoever asks."""
    await turns.host.asks()
    turns.later(2)
    await turns.works(prompt_at=int(turns.now))
    await turns.reported(subagent=subagent)
    assert turns.host.is_open() and turns.host.bridge.notes == []


# --- which prompts, and since when


async def test_a_prompt_of_the_running_turn_stays(turns: Turns) -> None:
    """`working` without the person's prompt, as a pushed message or a subagent's report sends it."""
    await turns.asked()
    turns.later(60)
    await turns.works()
    assert turns.host.is_open() and turns.host.bridge.notes == []


@pytest.mark.parametrize("late", [0, 0.4, 5])
async def test_a_prompt_asked_after_the_hook_started_stays(turns: Turns, late: float) -> None:
    """The hook knows whole seconds only: one of the same second stays too."""
    began = int(turns.now)
    turns.later(late)
    await turns.asked()
    turns.later(3)
    await turns.works(prompt_at=began)
    assert turns.host.is_open()


async def test_a_clock_ahead_of_the_servers_closes_nothing_of_the_future(turns: Turns) -> None:
    """The server's own time is the limit, so nothing asked in the very moment of the call closes."""
    await turns.asked()
    await turns.works(prompt_at=int(turns.now) + 3600)
    assert turns.host.is_open()


@pytest.mark.parametrize("subagents", [[False, True], [True, False], [False]])
async def test_two_prompts_for_one_tool_close_only_when_both_are_the_main_conversations(
        turns: Turns, subagents: list[bool]) -> None:
    """The hook names no request: with a subagent's report beside it, or one too few, whose is whose is open."""
    await turns.host.asks()
    await turns.host.asks(BASH | {"request_id": SECOND})
    for subagent in subagents:
        await turns.reported(subagent=subagent)
    await turns.person_prompts()
    assert turns.open() == {ID, SECOND}


async def test_a_subagents_prompt_for_another_tool_or_time_keeps_nothing_open(turns: Turns) -> None:
    await turns.asked(subagent=True)
    turns.later(promptorigin.NEAR_SEC + 1)
    await turns.asked(params=BASH | {"request_id": SECOND})
    await turns.asked(params=WRITE | {"request_id": THIRD})
    await turns.person_prompts()
    assert turns.open() == {ID}


@pytest.mark.parametrize("bad", ["1", 1.5, True, 0, -1])
async def test_a_prompt_at_that_is_no_time_is_refused(turns: Turns, bad: object) -> None:
    await turns.asked()
    turns.later(60)
    assert await turns.post("/v1/presence", {"state": "working", "prompt_at": bad}) == 400
    assert turns.host.is_open()


@pytest.mark.parametrize("bad", [{}, {"tool": "", "subagent": True}, {"tool": "Bash"}, {"tool": "Bash", "subagent": 1}])
async def test_a_report_out_of_form_is_refused(turns: Turns, bad: dict[str, Any]) -> None:
    assert await turns.post("/v1/permission/asked", bad) == 400
