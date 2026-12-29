"""The open call's edges (RT-6.62 step 7, #807): a call judged before the bus is synced, a thread that cannot be
read, the 👀 that comes only with the call, the order without guests, the question to a former 👑, the mark
`answers_ask_of` and RT-6.21's answer in an `ad-hoc` home.

On the worlds of test_pattern_open_call.py (agent-a oldest, this agent, agent-b; all the owner's).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, World
from test_pattern_crown import T0, ad_hoc, alices_host, coordinator, w  # noqa: F401 — the fixtures
from test_pattern_open_call import OWNER_POST, Chat, _as, _reply, call, three  # noqa: F401 — `three` a fixture

from choirbus import lease, opencall


async def _until(what: Any, sec: float = 3.0) -> None:
    deadline = time.monotonic() + sec
    while not what():
        assert time.monotonic() < deadline, "not reached in time"
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("case", ["call", "awake-thread", "untrusted"])
async def test_a_post_judged_before_the_bus_is_synced_is_judged_at_the_first_look_with_the_order(
        three: World, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """RT-6.62 step 7: after a reconnect the order is empty until the bus is synced. A post judged then is noted
    unchecked and wakes nobody yet; the first look with the order judges it: a call goes to the first agent (its
    held posts re-judged), a reply in an awake agent's thread stays that agent's, an untrusted author gets the
    watch's answer."""
    monkeypatch.setattr(opencall, "WAIT_SEC", 0.3)
    rejudged: list[int] = []

    async def rejudge() -> None:
        rejudged.append(1)

    monkeypatch.setattr(opencall, "_on_due", [rejudge])
    root = call(by=NAME_B, message="RESULT: built")
    post = {"call": call(), "awake-thread": _reply(root), "untrusted": call(by="hu:stranger")}[case]
    chat = Chat(posts=(root, post) if case == "awake-thread" else (post,))
    _as(three, NAME_A)
    three.fake.synced = False
    await opencall.judge(chat, post, {"work"})
    assert not opencall.wakes(post) and not chat.sent
    three.fake.synced = True
    await _until(lambda: post.id not in opencall._tasks or opencall.wakes(post))
    await opencall.drain()
    if case == "call":
        assert opencall.wakes(post) and rejudged
        assert lease.plain_wake(NAME_A, post.user_id, post) == lease.WAKE_OPEN
    else:
        assert not opencall.wakes(post) and not rejudged
        assert len(chat.sent) == (1 if case == "untrusted" else 0)
