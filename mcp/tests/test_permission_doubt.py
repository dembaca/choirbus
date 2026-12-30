"""RT-6.13 step 5 (#1696): a prompt that stays open because it may still wait is in doubt, and the bridge is
told so once, for the console's card. The word closes nothing. All of it over the hook API's routes."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from prompt_host import HOME, ID, once, signed
from prompt_turns import Turns, session

from choirbus import background, server


@pytest.fixture
async def turns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Turns]:
    async with session(monkeypatch, tmp_path) as made:
        yield made


DOUBT = {"op": "doubt", "channel": HOME, "id": ID, "ok": True}


async def turn_ends_with(turns: Turns, running: int) -> None:
    background.record((running, 0))
    await server.permissions_obsolete(turns.host.port)
    await once(lambda: not server._background)


async def test_the_persons_next_prompt_says_it_once(turns: Turns) -> None:
    host = turns.host
    await turns.asked(subagent=True)
    assert host.bridge.doubts == []
    for _ in range(3):
        await turns.person_prompts()
    await turn_ends_with(turns, 1)
    assert host.bridge.doubts == [DOUBT]
    assert host.is_open() and host.bridge.notes == [] and host.claude == []


async def test_a_turn_end_with_a_subagent_running_says_it_once(turns: Turns) -> None:
    host = turns.host
    await turns.asked(subagent=True)
    await turn_ends_with(turns, 1)
    await turn_ends_with(turns, 1)
    assert host.bridge.doubts == [DOUBT] and host.is_open() and host.bridge.notes == []


async def test_a_turn_end_that_closes_everything_says_nothing(turns: Turns) -> None:
    await turns.asked(subagent=True)
    await turn_ends_with(turns, 0)
    assert turns.host.bridge.doubts == [] and not turns.host.is_open()


async def test_a_prompt_that_the_next_prompt_closes_is_not_in_doubt(turns: Turns) -> None:
    await turns.asked()
    await turns.person_prompts()
    assert turns.host.bridge.doubts == [] and not turns.host.is_open()


async def test_a_request_still_out_is_followed_by_the_word(turns: Turns) -> None:
    host = turns.host
    release, reached = asyncio.Event(), asyncio.Event()

    async def wait() -> None:
        reached.set()
        await release.wait()

    host.bridge.after = wait
    asking = asyncio.create_task(host.asks())
    await reached.wait()
    await turns.reported("Bash", subagent=True)
    await turns.person_prompts()
    assert host.bridge.doubts == []
    release.set()
    await asking
    assert host.bridge.doubts == [DOUBT] and host.is_open()


async def test_a_bridge_without_the_console_piece_is_told_nothing(turns: Turns) -> None:
    host = turns.host
    host.fake.pieces = host.fake.pieces - {14}
    await turns.asked(subagent=True)
    await turns.person_prompts()
    await turn_ends_with(turns, 1)
    assert host.bridge.doubts == [] and host.is_open()


async def test_an_older_bridge_refuses_and_a_later_yes_counts(turns: Turns) -> None:
    host = turns.host
    host.bridge.older = True
    made = await turns.asked(subagent=True)
    await turns.person_prompts()
    await turns.person_prompts()
    assert [d["ok"] for d in host.bridge.doubts] == [False] and host.is_open() and host.bridge.notes == []
    await host.answered(signed(made))
    assert host.claude == ["allow"] and not host.is_open()
