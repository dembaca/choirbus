"""RT-6.63 steps 4 and 7, the second review of #1521: two agents of one owner named in one post keep an entry each,
a doubt while an earlier process's ask is closed loses nothing, an agent whose own attestation is not read holds a
stranger's text under "Nobody", and an entry handed on stays until the agent collected the post (the sweep hands
it on again in a new process)."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import dataclasses
import time
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, OWNER_ID, TEXT, _setting, gatehost  # noqa: F401
from test_foreigngate_rejudge import _judging, _wait_setting
from test_foreigngate_release import Port, _gate, _held, _person_post, _restart
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401

from choirbus import approvallevel, asks, foreigngate, foreignhold, foreignpost


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.02)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    monkeypatch.setattr(foreigngate, "RETRY_SEC", 0.05)
    foreigngate._SWEEPING.clear()


def _flagged(monkeypatch: pytest.MonkeyPatch, on: bool = True) -> list[bool]:
    """The setting in doubt (the carrier not read) while flag[0] is set."""
    flag = [on]
    real = foreigngate.current

    async def cur(now: float | None = None) -> Any:
        return _wait_setting() if flag[0] else await real(now)
    monkeypatch.setattr(foreigngate, "current", cur)
    return flag


def test_two_agents_of_one_owner_named_in_one_post_each_keep_their_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The store keys an entry by agent and post: the second agent's entry does not hide behind the first's."""
    _setting("approved", ("alice", "stranger"))
    flag = _flagged(monkeypatch)
    c = Port()
    e1 = _person_post()
    c.memory[e1.post.id] = e1.post
    e2 = dataclasses.replace(e1, post=dataclasses.replace(e1.post))
    g1, g2 = _judging(c), _judging(c)
    g2.inbox._bot_user_id = "nats-second"

    async def run() -> None:
        await g1.inbox._classified(e1, None)
        await g2.inbox._classified(e2, None)
        flag[0] = False
        await asyncio.sleep(0.5)
        await g2.connected()
    asyncio.run(run())
    assert (len(g1.inbox.queued), len(g2.inbox.queued)) == (1, 1)


@pytest.mark.xfail(reason="#1536 keeps the post's edit time as it was held (Held.edit_at); passes once merged")
def test_an_edited_post_is_released_by_the_next_once(monkeypatch: pytest.MonkeyPatch, gatehost: Any) -> None:
    """Asked anew after an edit, the next "Once" releases the post as it is now, not a new ask after each."""
    c = Port()
    p, _h = _held(c)
    g = _gate(c)
    c.memory[p.id] = dataclasses.replace(p, message=p.message + " edited", edit_at=int(time.time() * 1000) + 1500)
    for _ in range(3):
        cur = foreignhold.held_for(AGENT)[p.id]
        asks.add(AGENT, cur.ask, "dembaca", kind="question")
        asyncio.run(g.for_model(cur.ask, OWNER_ID, "two"))
    assert len(g.inbox.queued) == 1, len(gatehost.asked)


def test_a_doubt_while_the_old_ask_is_closed_loses_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new process frees a held post (the person now approved), and its hand-on is judged in doubt: it waits again
    and comes through once the carrier is read, instead of being lost between the two."""
    c = Port()
    _held(c)
    _offer(_record("approved", at=30, people=("alice", "stranger")))
    _restart()
    flag = _flagged(monkeypatch, on=False)
    g = _judging(c)

    async def react(*_a: Any, **_k: Any) -> None:
        flag[0] = True
    c.add_reaction = react  # type: ignore[method-assign]

    async def run() -> None:
        await g.connected()
        await asyncio.sleep(0.2)
        flag[0] = False
        await asyncio.sleep(0.5)
        await g.connected()
    asyncio.run(run())
    assert len(g.inbox.queued) == 1 or foreignhold.held_for(AGENT)


def test_no_attestation_under_nobody_holds_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """The record is checked in this process; then neither home nor attestation (a disconnect past its term): the
    stranger's post waits, its text reaches nobody (RT-6.63 step 4)."""
    _setting("nobody", ())
    assert asyncio.run(foreigngate.current()).level == "nobody"
    monkeypatch.setattr(approvallevel, "_home", lambda: "")
    c = Port()
    c.attestation = None
    e = _person_post()
    c.memory[e.post.id] = e.post
    g = _judging(c)

    async def run() -> None:
        assert (await foreigngate.current()).level == "nobody"
        await g.inbox._classified(e, None)
    asyncio.run(run())
    assert all(TEXT not in q.post.message for q in g.inbox.queued)


def test_an_entry_handed_on_stays_until_collected_and_a_new_process_hands_it_on_again(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """A held post freed by a new record is handed on the inbox's way; its entry stays (`out`) until the agent
    collected it, so a process that ends before hands it on again in the next one, once."""
    c = Port()
    p, _h = _held(c)
    _offer(_record("approved", at=30, people=("alice", "stranger")))
    _restart()
    g = _judging(c)
    asyncio.run(g.connected())
    assert len(g.inbox.queued) == 1 and foreignhold.out_for(AGENT)
    _restart()                                                     # ends before the agent collected it
    g = _judging(c)
    asyncio.run(g.connected())
    asyncio.run(g.connected())
    assert [e.post.id for e in g.inbox.queued] == [p.id]           # handed on again, once

    async def collect() -> None:
        g.collected(g.inbox.queued[0].post)
        await asyncio.sleep(0.05)
    asyncio.run(collect())
    assert not foreignhold.out_for(AGENT) and p.id not in foreignhold.held_for(AGENT)
