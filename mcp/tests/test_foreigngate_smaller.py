"""RT-6.63 steps 5 to 7, the medium and small findings of the second review of #1521: a hold that waits for the
store's lock, an ask whose slot was not taken, an entry the store displaced, a new session in one process, the
17th open post of one person, a release retried outside `safely`, a broadcast in a bridge's copy (wakes nobody since #1606), and a sweep that
runs only while an entry has work left."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, _setting, gatehost  # noqa: F401
from test_foreigngate_handover import _locked
from test_foreigngate_rejudge import _judging, _wait_setting
from test_foreigngate_release import Port, _gate, _held, _person_post, _react
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import channel, foreignarrival, foreignentry, foreignhold, foreignopenask, foreignpost, foreignslot, foreignsweep
from choirbus.foreignslot import Sent


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.02)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.05)
    foreignsweep._SWEEPING.clear()


def test_a_hold_while_the_store_s_lock_is_taken_waits_and_is_asked_about_once_it_is_free() -> None:
    """`hold` is strict: under a lock held elsewhere the post is not kept for this session only (which would hide
    it unasked); it waits, and its ask goes out once the lock is free."""
    _setting("approved", ("alice",))
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post

    async def run() -> None:
        store, handle = _locked()
        await g.inbox._classified(e, None)
        assert not g.inbox.queued                                    # held back, its text with nobody
        store.unlock(handle)
        await asyncio.sleep(0.4)
    asyncio.run(run())
    held = foreignhold.held_for(AGENT)[e.post.id]
    assert held.ask and held.ask != foreignentry.RESERVED


def test_an_ask_whose_slot_cannot_be_taken_goes_out_later(monkeypatch: pytest.MonkeyPatch) -> None:
    """`reserve_ask` meets a lock that is not free: the post stays held and its ask goes out in RETRY_SEC."""
    _setting("approved", ("alice",))
    real, calls = foreignopenask.reserve_ask, [0]

    def busy_once(*a: Any, **k: Any) -> bool:
        calls[0] += 1
        if calls[0] <= foreignpost.BUSY_TRIES:                         # every try of the first ask
            raise foreignhold.Busy
        return real(*a, **k)
    monkeypatch.setattr(foreignopenask, "reserve_ask", busy_once)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post

    async def run() -> None:
        await g.inbox._classified(e, None)
        await asyncio.sleep(0.4)
    asyncio.run(run())
    held = foreignhold.held_for(AGENT)[e.post.id]
    assert held.ask and held.ask != foreignentry.RESERVED and all(q.held_back for q in g.inbox.queued)


def test_a_waiting_entry_the_store_displaced_is_judged_from_its_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The store drops a waiting entry to fit (`_fit`): its timer judges the post itself, it is not lost."""
    _setting("approved", ("alice", "stranger"))
    flag = [True]
    real = foreignarrival.current

    async def cur(now: float | None = None) -> Any:
        return _wait_setting() if flag[0] else await real(now)
    monkeypatch.setattr(foreignarrival, "current", cur)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post

    async def run() -> None:
        await g.inbox._classified(e, None)
        assert foreignhold.held_for(AGENT)[e.post.id].later
        foreignhold.drop(foreignentry.key(AGENT, e.post.id))            # displaced
        flag[0] = False
        await asyncio.sleep(0.3)
    asyncio.run(run())
    assert [q.post.id for q in g.inbox.queued] == [e.post.id]


def test_a_new_session_in_the_same_process_gets_what_the_ended_one_did_not_collect() -> None:
    """session_end, then a join, in one process: the release the earlier session handed over and its agent did not
    collect is handed over again, once."""
    c = Port()
    _, held = _held(c)
    g = _gate(c)
    assert _react(g, held, "two") is False and len(g.inbox.queued) == 1
    asyncio.run(g.connected())
    g.ended()                                                           # the inbox closes (session_end)
    g2 = _gate(c)
    for _ in range(2):                                                  # the join, then a plain reconnect: nothing more
        g2.begins()                                                     # as the inbox does before the first event
        asyncio.run(g2.connected())
    assert len(g2.inbox.queued) == 1


def test_a_person_s_17th_open_post_does_not_wait_forever(monkeypatch: pytest.MonkeyPatch) -> None:
    """PER_PERSON unanswered entries of one person: a further post judged after a wait is held with no entry (no
    ask), never left waiting to be judged again and again."""
    _setting("approved", ("alice",))
    for n in range(foreignhold.PER_PERSON):
        foreignhold.hold(foreignentry.Held(post=f"p{n:024d}xx", root="", channel="c", kind="mention", source="person",
                                           who="stranger", anchor="stranger", home="projekt-x", agent=AGENT,
                                           at=int(time.time()), ask=f"n1:projekt-x:{n + 1}"))
    flag = [True]
    real = foreignarrival.current

    async def cur(now: float | None = None) -> Any:
        return _wait_setting() if flag[0] else await real(now)
    monkeypatch.setattr(foreignarrival, "current", cur)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post

    async def run() -> None:
        await g.inbox._classified(e, None)
        assert foreignhold.held_for(AGENT)[e.post.id].later
        flag[0] = False
        await asyncio.sleep(0.3)
    asyncio.run(run())
    kept = foreignhold.held_for(AGENT).get(e.post.id)
    assert kept is None, kept
    assert all(q.held_back for q in g.inbox.queued)


def test_a_release_retried_that_fails_is_left_to_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    """A release tried again on its timer raises (outside `safely`): logged, and the sweep hands it over."""
    c = Port()
    p, held = _held(c)
    del c.memory[p.id]
    g = _gate(c)
    _react(g, held, "two")                                              # "Once": not read, tried again
    real, raised = g.release, [0]

    async def once_broken(*a: Any, **k: Any) -> bool:
        if not raised[0]:
            raised[0] = 1
            raise RuntimeError("a broken read")
        return await real(*a, **k)
    monkeypatch.setattr(g, "release", once_broken)

    async def run() -> None:
        await g._release_again(p.id, 3, False)                           # raises inside: not out of it
        c.memory[p.id] = p
        await asyncio.sleep(0.3)
    asyncio.run(run())
    assert [q.post.id for q in g.inbox.queued] == [p.id]


def test_a_broadcast_in_a_bridge_s_copy_wakes_nobody() -> None:
    """RT-6.2 step 4: the text as it stands, so the bridge's mark after the `@` leaves no broadcast."""
    assert channel.broadcast("@channel please look") and channel.broadcast("@here!")
    assert not channel.broadcast("@\u200bchannel please look")


def test_the_sweep_stops_while_no_entry_has_work_left() -> None:
    """An entry held with its ask out, answered "No" or held quietly needs no sweep: an idle host reads no store
    every RETRY_SEC."""
    c = Port()
    _, held = _held(c)
    g = _gate(c)
    _react(g, held, "three")                                            # "No"

    async def run() -> None:
        await g.sweep()
        assert foreignsweep._SWEEP not in g._timers, list(g._timers)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[held.post].answer


def test_an_ask_whose_write_did_not_land_is_closed_when_its_post_is_handed_on() -> None:
    """The ask went out, its write met a busy lock (`not_written`); before the sweep makes it up the person is
    approved and the post handed on: that ask is closed too, never left open in the chat."""
    from test_foreignrequests_judge import _offer, _record

    c = Port()
    p, held = _held(c)
    sent = held.ask
    foreignhold.update(held.key, ask="", wants_ask=True)
    slot = foreignopenask.reserve_ask(held.key)
    foreignslot.slots.went_out(held.key, Sent(sent, held.iat, slot, held.digest, held.edit_at))
    _offer(_record("approved", at=30, people=("alice", "stranger")))
    g = _judging(c)
    asyncio.run(g.safely(p.id))
    assert [q.post.id for q in g.inbox.queued] == [p.id]
    assert (sent, "white_check_mark") in c.marked and foreignslot.slots.unwritten(held.key) is None
