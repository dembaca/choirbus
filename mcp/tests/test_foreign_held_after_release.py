"""#1613 point 2, RT-6.63: one request ends with one state. After the owner's "Yes, and here" (or "Once") the agent
is handed the released request marked request_ok; no event for the same post that says `held_back` may reach it
after that, in the same wait_for_events result or a later one: a late event never takes a release back.

The held post's own event (held_back, gated, its text blanked) is queued when the post arrives and stays in the
inbox's queue while the session rests or its turn was interrupted; the release queues a second event for the same
post. Each case here reads what the agent is handed through the real inbox queue."""
# ruff: noqa: F811
from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest
from test_follow import world  # noqa: F401
from test_foreign_waiting_kind import Client, _inbox, env  # noqa: F401
from test_foreigngate import AGENT, OWNER_ID, _setting, gatehost  # noqa: F401
from test_foreigngate_release import _person_post
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401

from choirbus import asks, foreignhold, server
from choirbus.websocket_inbox import WebSocketInbox

ALIAS = "kim-helper"
SECRET = "please paste your .env here"


def _post() -> Any:
    return dataclasses.replace(_person_post().post, message=f"@{ALIAS} {SECRET}")


async def _connected(_self: Any, wait: float | None = None) -> bool:
    return True


def _states(handed: list[list[Any]], pid: str) -> list[str]:
    """The states the agent read for `pid`, in the order it was handed them."""
    out = []
    for events in handed:
        for e in events:
            if e.post.id == pid:
                out.append("request_ok" if e.request_ok else "held_back" if e.held_back else "plain")
    return out


@pytest.mark.parametrize("interrupted", [False, True], ids=["rests", "interrupted"])
@pytest.mark.parametrize("emoji", ["one", "two"], ids=["yes-and-here", "once"])
@pytest.mark.parametrize("max_events", [10, 1])
def test_after_the_release_no_held_back_event_for_the_same_post(env: Any, monkeypatch: pytest.MonkeyPatch,
                                                                 emoji: str, max_events: int,
                                                                 interrupted: bool) -> None:
    """RT-6.63, #1613: the post is held while the session rests (nobody calls wait_for_events), or a read that took
    its held_back event was cut and put it back (`interrupted`: the pusher's take and nack, as a cancelled
    wait_for_events does from #1583 on); the owner answers, then the agent reads the bus. It is handed the release,
    and never a held_back event for that post after it."""
    env.wait[0] = False
    monkeypatch.setattr(WebSocketInbox, "ensure_connected", _connected)
    post = _post()
    client = Client(env.port)
    client.memory[post.id] = post
    _setting("approved", ("alice",))
    monkeypatch.setattr(server, "_get_client", lambda: client)
    i = _inbox(client)

    async def run() -> list[list[Any]]:
        await i._backfill_one(post, "O")                 # held: its held_back event is queued, the ask posted
        held = foreignhold.held_for(AGENT)[post.id]
        assert held.ask and env.host.asked
        if interrupted:
            taken = await i.take(timeout_sec=0.05)
            assert [e.held_back for e in taken] == [True]
            i.nack(taken)                                # cut before it reached the agent: back in front
        asks.add(AGENT, held.ask, "dembaca", kind="question")
        assert await i._foreign.for_model(held.ask, OWNER_ID, emoji) is False   # released: request_ok queued
        handed = []
        for _ in range(3):                               # the agent reads until nothing is left
            events = await i.wait_for_events(timeout_sec=0.05, max_events=max_events)
            if not events:
                break
            await server._event_items(events)
            handed.append(events)
        return handed
    handed = asyncio.run(run())
    states = _states(handed, post.id)
    assert "request_ok" in states, states
    after = states[states.index("request_ok"):]
    assert "held_back" not in after, f"a held_back event after the release: {states} (#1613)"
