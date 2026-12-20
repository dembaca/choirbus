"""RT-6.6 step 5: `@crown-<home>` in a post becomes `@<the holder>` when the post is sent; a
post that names it only as plain words still wakes the holder, as any post that names no agent."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from choirbus import server, tasks

HOLDER = "cb-holder-q7k2"


def _client(home: str = "team-a") -> Any:
    return SimpleNamespace(work_channel_name=home)


def _who(monkeypatch: pytest.MonkeyPatch, answer: str | Exception) -> list[str]:
    asked: list[str] = []

    async def command(client: Any, action: str, *_a: Any) -> str:
        asked.append(action)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(server.lease, "command", command)
    return asked


async def test_the_alias_names_the_holder_of_this_home(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _who(monkeypatch, HOLDER)
    text, note = await server._crown_alias(_client(), "@crown-team-a please look, and @Crown-Team-A again.")
    assert text == f"@{HOLDER} please look, and @{HOLDER} again."
    assert note == f"@crown-team-a is @{HOLDER}" and asked == ["who"]


async def test_code_other_homes_and_longer_names_are_left_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _who(monkeypatch, HOLDER)
    text = "`@crown-team-a` and @crown-team-b and @crown-team-a-x and a@crown-team-a\n```\n@crown-team-a\n```"
    assert await server._crown_alias(_client(), text) == (text, "") and asked == []


async def test_without_a_holder_the_alias_stays_plain_words(monkeypatch: pytest.MonkeyPatch) -> None:
    _who(monkeypatch, "")
    text, note = await server._crown_alias(_client(), "@crown-team-a question")
    assert text == "crown-team-a question" and "no crown holder" in note
    _who(monkeypatch, RuntimeError("bus down"))
    text, note = await server._crown_alias(_client(), "@crown-team-a question")
    assert text == "crown-team-a question" and "no crown holder" in note


def test_a_post_with_the_alias_names_no_agent_so_it_wakes_the_holder() -> None:
    """The alias is no agent's name: an incoming post that carries it is a plain post, which
    wakes the crown holder (RT-6.6 step 5), where a named agent's post would not."""
    assert tasks.mentions("@crown-team-a what is open?") == []
