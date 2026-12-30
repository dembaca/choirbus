"""RT-6.13 steps 7 and 11: an answer to a permission prompt whose callback fails, a person's direct message or a
console's, is tried again in place, 5 times in all, then logged and passed: nothing is allowed, the prompt stays open.
No answer reaches Claude Code twice: once the relay took the prompt, a failure is no reason to try again."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from prompt_host import ANSWER, HOME, ID, OWNER, Host, deny, once, ref_of, signed
from test_natsbus import attested

from choirbus import lease, natsbus, promptrelay, trust

DM = natsbus.DM_SINCE


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Host:
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.01)
    h = Host(monkeypatch, tmp_path)
    h.bus.on_person_dm = h.port._on_person_dm
    return h


class Fails:
    """A callback that raises at the first `times` calls: before it does its work, or (`after`) once it is done."""

    def __init__(self, real: Callable[[Any], Any], times: int, after: bool = False) -> None:
        self.real, self.times, self.after, self.calls = real, times, after, 0

    def __call__(self, ev: Any) -> Any:
        self.calls += 1
        if self.calls > self.times:
            return self.real(ev)
        if self.after:
            self.real(ev)
        raise KeyError("x")


async def _dm(host: Host, seq: int, text: str) -> None:
    """The owner's direct message on the agent's DM consumer, 5 s after the newest time the bus has seen."""
    host.fake.server_now += 5
    attested(host.bus, host.fake.server_now)
    body = {"v": 1, "kind": "post", "text": text, "name": "ann", "mm": ANSWER, "files": 0}
    reply = f"$JS.ACK.BUS.{host.bus.name}_dm.1.{seq}.{seq}.{int(host.fake.server_now * 1e9)}.0"
    await asyncio.wait_for(host.bus._on_deliver(
        DM, f"bus.hu.dm.{host.bus.name}.{OWNER.replace('.', '~')}", reply, json.dumps(body).encode()), 5)


def _lines(host: Host) -> list[str]:
    return [str(r["text"]) for r in host.bridge.notes]


# --- the console's answer ---------------------------------------------------------------------------

@pytest.mark.parametrize("behavior", ["allow", "deny"])
@pytest.mark.parametrize("after", [False, True], ids=["before the relay", "after the relay took it"])
async def test_a_consoles_answer_that_fails_once_reaches_claude_code_once(
        host: Host, behavior: str, after: bool) -> None:
    asked = await host.asks()
    host.from_here()
    fails = Fails(host.port._on_console_verdict, 1, after)
    host.bus.on_verdict = fails
    await host.answered(signed(asked) if behavior == "allow" else deny(ref_of(asked)))
    assert host.claude == [behavior] and not host.is_open()
    assert host.spent() == (1 if behavior == "allow" else 0)
    assert fails.calls == 2 and host.bus._last_seq[f"hu.{HOME}"] == 1


async def test_a_consoles_answer_that_always_fails_allows_nothing_and_is_passed(host: Host) -> None:
    """Five tries, then the lane goes on: the prompt is open, and the next answer counts."""
    asked = await host.asks()
    host.from_here()
    fails = Fails(host.port._on_console_verdict, natsbus.BACKLOG_STUCK_AFTER)
    host.bus.on_verdict = fails
    await host.answered(signed(asked))
    assert fails.calls == natsbus.BACKLOG_STUCK_AFTER
    assert host.claude == [] and host.is_open() and host.spent() == 0
    assert host.bus._last_seq[f"hu.{HOME}"] == 1
    assert [(s.channel, s.number) for s in host.bus.backlog_skipped()] == [(HOME, 1)]  # bus_info names it
    await host.answered(deny(ref_of(asked)))
    assert host.claude == ["deny"] and not host.is_open()


# --- the direct message -----------------------------------------------------------------------------

@pytest.mark.parametrize("text", [f"yes {ID}", f"no {ID}"])
async def test_a_direct_message_that_fails_once_reaches_claude_code_once(host: Host, text: str) -> None:
    host.pins = trust.UNPINNED
    await host.asks()
    fails = Fails(host.port._on_person_dm, 1)
    host.bus.on_person_dm = fails
    await _dm(host, 1, text)
    assert host.claude == ["allow" if text.startswith("yes") else "deny"] and not host.is_open()
    assert fails.calls == 2 and host.bus._last_seq[DM] == 1
    assert len(_lines(host)) == 1 and "No open permission prompt" not in _lines(host)[0]


async def test_a_direct_message_the_relay_took_is_not_tried_again(host: Host) -> None:
    """Claude Code's word fails after the prompt was taken: a second try would call the prompt unknown."""
    await host.asks()
    calls: list[str] = []

    async def verdict(rid: str, behavior: str) -> None:
        calls.append(behavior)
        raise KeyError("x")

    host.patch.setattr(promptrelay._pusher, "verdict", verdict)
    await _dm(host, 1, f"no {ID}")
    assert calls == ["deny"] and not host.is_open()
    assert _lines(host) == [] and host.bus._last_seq[DM] == 1


async def test_a_direct_message_that_always_fails_allows_nothing_and_the_lane_goes_on(host: Host) -> None:
    """Five tries: the prompt is open, the cursor stays before it, bus_info counts it once, the next answer counts."""
    await host.asks()
    fails = Fails(host.port._on_person_dm, natsbus.BACKLOG_STUCK_AFTER)
    host.bus.on_person_dm = fails
    await _dm(host, 1, f"no {ID}")
    assert fails.calls == natsbus.BACKLOG_STUCK_AFTER
    assert host.claude == [] and host.is_open() and host.bus._last_seq.get(DM, 0) == 0
    fails.calls = 0
    await _dm(host, 1, f"no {ID}")  # the next connection brings it again
    assert [(s.channel, s.number) for s in host.bus.backlog_skipped()] == [(DM, 1)]
    for seq in (2, 1, 2):  # and with it another one that fails
        fails.calls = 0
        await _dm(host, seq, f"no {ID}")
    assert [(s.channel, s.number) for s in host.bus.backlog_skipped()] == [(DM, 2)]
    host.patch.setattr(lease, "_nats_source", host.bus)
    assert any(n.startswith("2 of the posts and answers people wrote to this agent in direct messages ")
               for n in lease.backlog_notes())
    await _dm(host, 3, f"no {ID}")
    assert host.claude == ["deny"] and host.bus._last_seq[DM] == 3


async def test_a_direct_message_that_comes_again_and_is_handed_on_was_not_skipped(host: Host) -> None:
    await host.asks()
    fails = Fails(host.port._on_person_dm, 2 * natsbus.BACKLOG_STUCK_AFTER)
    host.bus.on_person_dm = fails
    for seq in (1, 2):
        await _dm(host, seq, f"no {ID}")
    assert [s.number for s in host.bus.backlog_skipped()] == [2]
    await _dm(host, 1, f"no {ID}")  # the next connection brings both again
    assert host.claude == ["deny"] and [s.number for s in host.bus.backlog_skipped()] == [1]
    await _dm(host, 2, f"no {ID}")
    assert host.bus.backlog_skipped() == ()


async def test_a_close_between_two_tries_leaves_the_cursor_before_the_direct_message(host: Host) -> None:
    """The next connection brings it again."""
    host.patch.setattr(natsbus, "BACKLOG_TICK_SEC", 60)
    await host.asks()
    fails = Fails(host.port._on_person_dm, 1)
    host.bus.on_person_dm = fails
    trying = asyncio.create_task(_dm(host, 1, f"no {ID}"))
    await once(lambda: fails.calls == 1)
    await asyncio.sleep(0)
    trying.cancel()
    await asyncio.gather(trying, return_exceptions=True)
    assert host.claude == [] and host.bus._last_seq.get(DM, 0) == 0
    await _dm(host, 1, f"no {ID}")
    assert host.claude == ["deny"] and host.bus._last_seq[DM] == 1

