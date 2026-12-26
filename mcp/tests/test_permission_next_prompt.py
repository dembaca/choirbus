"""RT-6.13 step 5 (#1680): the person's next prompt closes the permission prompts the turn before left
open, since a turn they interrupt runs no Stop hook. One that may still wait stays open: a subagent's,
one in doubt, one asked later. Closing allows nothing."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from prompt_host import BASH, ID, WRITE, Host, deny, once, pinned_state, signed

from choirbus import hookapi, lease, promptorigin, server


class Clock:
    """The time the prompts, the reports and the hook API see."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = float(int(time.time()))
        monkeypatch.setattr(time, "time", lambda: self.now)

    def later(self, sec: float) -> None:
        self.now += sec


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, clock: Clock) -> Host:
    async def no_status(*_a: Any) -> None:
        return None

    promptorigin.forget()
    monkeypatch.setattr(lease, "set_status", no_status)
    return Host(monkeypatch, tmp_path)


async def _reported(host: Host, tool: str = "Bash", *, subagent: bool = False) -> None:
    """The PermissionRequest hook's word."""
    body = {"tool": tool, "subagent": subagent}
    assert await hookapi.permission_asked(host.port, {}, body) == (200, {})


async def _asked(host: Host, *, subagent: bool = False, params: dict[str, Any] = BASH) -> dict[str, Any]:
    """Claude Code opens a prompt: the channel's request and the hook's report."""
    asked = await host.asks(params)
    await _reported(host, params["tool_name"], subagent=subagent)
    return asked


async def _works(host: Host, **more: Any) -> None:
    """The prompt hook's `working`, and the lines it leaves to the background."""
    assert (await hookapi.presence(host.port, {}, {"state": "working", "label": "x", **more}))[0] == 200
    await once(lambda: not server._background)


async def _prompts(host: Host, clock: Clock) -> None:
    """The person sends the next prompt, a minute later."""
    clock.later(60)
    await _works(host, prompt_at=int(clock.now))


async def test_the_next_prompt_closes_what_the_turn_before_left(host: Host, clock: Clock) -> None:
    await _asked(host)
    await _prompts(host, clock)
    assert not host.is_open() and host.bridge.told() == [(True, "terminal")]
    assert "Answered in the terminal" in host.bridge.notes[0]["text"]
    assert ("closed at next prompt", "answered in the terminal") in host.log
    assert host.claude == []  # nothing goes to Claude Code: nothing allowed, no dialog touched


async def test_a_later_answer_over_the_bus_is_refused(host: Host, clock: Clock) -> None:
    host.pins = pinned_state()
    asked = await _asked(host)
    await _prompts(host, clock)
    host.bridge.notes.clear()
    await host.answered(signed(asked))
    await host.answered(deny())
    await host.dm(f"yes {ID}")
    assert host.claude == [] and not host.is_open()
    assert [why for step, why in host.log if step == "unknown id"] and "verdict sent" not in dict(host.log)


async def test_a_prompt_of_the_running_turn_stays(host: Host, clock: Clock) -> None:
    """`working` without the person's prompt, as the Stop hook's block or a pushed message sends it."""
    await _asked(host)
    clock.later(60)
    await _works(host)
    assert host.is_open() and host.bridge.notes == []


@pytest.mark.parametrize("late", [0, 0.4, 5])
async def test_a_prompt_asked_after_the_hook_started_stays(host: Host, clock: Clock, late: float) -> None:
    """The hook knows whole seconds only: one of the same second stays too."""
    began = int(clock.now)
    clock.later(late)
    await _asked(host)
    clock.later(3)
    await _works(host, prompt_at=began)
    assert host.is_open()


async def test_a_clock_ahead_of_the_servers_closes_nothing_of_the_future(host: Host, clock: Clock) -> None:
    """The server's own time is the limit, so nothing asked in the very moment of the call closes."""
    await _asked(host)
    await _works(host, prompt_at=int(clock.now) + 3600)
    assert host.is_open()


async def test_a_subagents_prompt_stays_until_the_turn_ends(host: Host, clock: Clock) -> None:
    """A background subagent waits at its dialog across the person's prompts."""
    await _asked(host, subagent=True)
    await _prompts(host, clock)
    assert host.is_open() and host.bridge.notes == []
    await host.answered(deny())
    assert host.claude == ["deny"]


async def test_a_prompt_nobody_reported_stays(host: Host, clock: Clock) -> None:
    await host.asks()
    await _reported(host, "Write")  # another tool's report says nothing about it
    await _prompts(host, clock)
    assert host.is_open()


@pytest.mark.parametrize("subagents", [[False, True], [True, False], [False]])
async def test_two_prompts_for_one_tool_close_only_when_both_are_the_main_conversations(
        host: Host, clock: Clock, subagents: list[bool]) -> None:
    """The hook names no request: with a subagent's report beside it, or one too few, which is whose is open."""
    await host.asks()
    await host.asks(BASH | {"request_id": "fghij"})
    for subagent in subagents:
        await _reported(host, subagent=subagent)
    await _prompts(host, clock)
    assert set(server._relay.pending) == {ID, "fghij"}


async def test_a_subagents_prompt_for_another_tool_or_time_keeps_nothing_open(host: Host, clock: Clock) -> None:
    await _asked(host, subagent=True)
    clock.later(promptorigin.NEAR_SEC + 1)
    await _asked(host, params=BASH | {"request_id": "fghij"})
    await _asked(host, params=WRITE | {"request_id": "kmnop"})
    await _prompts(host, clock)
    assert set(server._relay.pending) == {ID}


@pytest.mark.parametrize("bad", ["1", 1.5, True, 0, -1])
async def test_a_prompt_at_that_is_no_time_is_refused(host: Host, clock: Clock, bad: object) -> None:
    await _asked(host)
    clock.later(60)
    with pytest.raises(hookapi.BadRequest):
        await hookapi.presence(host.port, {}, {"state": "working", "prompt_at": bad})
    assert host.is_open()


@pytest.mark.parametrize("bad", [{}, {"tool": "", "subagent": True}, {"tool": "Bash"}, {"tool": "Bash", "subagent": 1}])
async def test_a_report_out_of_form_is_refused(host: Host, bad: dict[str, Any]) -> None:
    with pytest.raises(hookapi.BadRequest):
        await hookapi.permission_asked(host.port, {}, bad)

