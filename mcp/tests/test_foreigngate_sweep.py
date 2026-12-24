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
from test_foreigngate import AGENT, HOME, OWNER_ID, TEXT, _setting, gatehost  # noqa: F401
from test_foreigngate_rejudge import MM_SECOND, _judging, _wait_setting
from test_foreigngate_release import Port, _held, _person_post, _restart
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401

from choirbus import approvallevel, foreignask, foreigngate, foreignhold, foreignpost, foreignrewind, foreignsweep
from choirbus.foreignhold import Held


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


# --- the second read of part 1 (60494111a): in flight, queued, and the sweep after each post judged ---------------

def test_the_sweep_runs_for_an_entry_that_came_after_the_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing open at the connect, a post left waiting later (the carrier not read): its sweep runs every
    RETRY_SEC from then (after each post judged). A post held with its ask out leaves nothing to sweep."""
    _setting("approved", ("alice",))
    c = Port()
    g = _judging(c)
    e, waiting = _person_post(), _person_post(MM_SECOND)
    c.memory.update({e.post.id: e.post, waiting.post.id: waiting.post})
    flag = _flagged(monkeypatch, on=False)

    async def run() -> None:
        await g.connected()                                            # nothing held yet: no next sweep
        await g.inbox._classified(e, None)
        assert foreignhold.held_for(AGENT)[e.post.id].ask             # asked: nothing for the sweep to do
        assert foreigngate._SWEEP not in g._timers, list(g._timers)
        flag[0] = True
        await g.inbox._classified(waiting, None)
        assert foreignhold.held_for(AGENT)[waiting.post.id].later
        assert foreigngate._SWEEP in g._timers, list(g._timers)
    asyncio.run(run())


def test_a_cancel_between_marking_the_entry_and_queueing_its_post_leaves_it_to_the_sweep() -> None:
    """The reader task is cancelled (close, a failed connect) while the old ask is closed, after the entry was
    marked `out`: it counts as handed on only once its post is in the queue, so the next sweep hands it on."""
    c = Port()
    p, _h = _held(c)
    _offer(_record("approved", at=30, people=("alice", "stranger")))
    _restart()
    g = _judging(c)
    task: dict[str, Any] = {}

    async def react(*_a: Any, **_k: Any) -> None:
        if "t" in task:
            task.pop("t").cancel()
            await asyncio.sleep(0)
    c.add_reaction = react  # type: ignore[method-assign]

    async def run() -> None:
        task["t"] = t = asyncio.ensure_future(g.safely(p.id, start=True))
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.sleep(0.2)
        await g.connected()
        await asyncio.sleep(0.3)
    asyncio.run(run())
    assert len(g.inbox.queued) == 1, foreignhold.out_for(AGENT)


def test_a_replay_in_doubt_of_a_post_an_earlier_process_handed_on_comes_through(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Handed on, not collected, a restart; the rewound consumer replays it while the carrier is not read yet: it
    waits, and comes through once the carrier is read, not skipped by its timer and the sweep."""
    c = Port()
    p, _h = _held(c)
    _offer(_record("approved", at=30, people=("alice", "stranger")))
    _restart()
    flag = _flagged(monkeypatch, on=False)
    g = _judging(c)
    asyncio.run(g.connected())
    assert len(g.inbox.queued) == 1 and foreignhold.out_for(AGENT)     # queued, never collected
    _restart()
    flag[0] = True
    g2 = _judging(c)
    e = dataclasses.replace(_person_post(p.id), post=c.memory[p.id])

    async def run() -> None:
        await g2.inbox._classified(e, None)                            # the replay comes first, in doubt
        await asyncio.sleep(0.1)
        flag[0] = False
        await g2.connected()
        await asyncio.sleep(0.4)
    asyncio.run(run())
    assert len(g2.inbox.queued) == 1, foreignhold.out_for(AGENT)


def test_the_home_s_consumer_starts_at_an_entry_handed_on_and_not_collected() -> None:
    """A new process reads the post of an entry marked `out` again (foreignrewind.rewind counts it)."""
    entry = Held(post=f"n1:{HOME}:12", root="", channel="c", kind="mention", source="person", who="x", anchor="x",
                 home=HOME, agent=AGENT, at=int(time.time()), post_at=512, later=True)
    assert foreignhold.wait(entry)
    assert foreignhold.settle(entry.key, later=True) and foreignhold.out_for(AGENT)
    got, upto = foreignrewind.rewind({HOME: (40, 1_000)}, AGENT, HOME)
    assert got == {HOME: (11, 512)} and upto == {HOME: 40}


def test_an_entry_handed_on_whose_post_is_not_there_goes_only_after_the_release_s_tries(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Not there at a sweep (a DM after a restart, the rewound consumer not there yet): kept and tried again; gone
    after RELEASE_TRIES sweeps, the requester asked to write anew, as a release does."""
    monkeypatch.setattr(foreigngate, "RELEASE_TRIES", 3)
    c = Port()
    p, h = _held(c)
    assert foreignhold.settle(h.key, later=False)
    del c.memory[p.id]
    _restart()
    g = _judging(c)
    sent = len(c.sent)
    for _ in range(2):
        asyncio.run(g.sweep())
        assert foreignhold.out_for(AGENT) and len(c.sent) == sent
    asyncio.run(g.sweep())
    assert not foreignhold.out_for(AGENT) and c.sent[-1][0] == foreignask.WRITE_AGAIN_TEXT


def test_an_entry_handed_on_lapses_after_24_hours() -> None:
    """An entry marked `out` past HELD_SEC from its hold is never handed on again."""
    c = Port()
    p, h = _held(c)
    assert foreignhold.settle(h.key, later=False)
    old = dataclasses.replace(foreignhold.out_for(AGENT)[0], at=int(time.time()) - foreignhold.HELD_SEC - 10)
    foreignhold._change(lambda s: s.held.__setitem__(old.key, old))
    _restart()
    g = _judging(c)
    asyncio.run(g.sweep())
    assert not g.inbox.queued and not foreignhold.out_for(AGENT), p.id


# --- the read of part 2 (3acd3740d) --------------------------------------------------------------------------------

def test_a_waiting_entry_displaced_after_its_second_doubt_is_held_and_asked_about(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """In doubt twice (its timer's event is `rejudged` by then), its entry displaced by the store's bound, then
    the carrier is readable: held and asked about, never dropped without a word."""
    _setting("approved", ("alice",))
    flag = _flagged(monkeypatch)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post
    key = foreignhold.key(AGENT, e.post.id)
    seen: list[tuple[str, bool]] = []
    real = foreigngate.arrive

    async def arrive(a: Any) -> str:
        got = await real(a)
        seen.append((got, a.event.rejudged))
        return got
    monkeypatch.setattr(foreigngate, "arrive", arrive)

    async def run() -> None:
        await g.inbox._classified(e, None)
        while not any(r for _, r in seen):                 # judged again once by its timer, still in doubt
            await asyncio.sleep(0.01)
        foreignhold._change(lambda s: s.held.pop(key, None))   # what `_fit` does for room
        flag[0] = False
        await asyncio.sleep(0.5)
    asyncio.run(run())
    held = foreignhold.held_for(AGENT).get(e.post.id)
    assert held is not None and held.ask, seen


def test_the_late_retry_of_a_failed_ask_never_frees_the_slot_of_the_next_try(
        monkeypatch: pytest.MonkeyPatch, gatehost: Any) -> None:
    """Try 1 did not go out and its slot was not freed (Busy): a timer. Try 2 is being sent when that timer fires:
    it must not free try 2's slot, or a second post of the person is asked about at the same time."""
    _setting("approved", ("alice",))
    c = Port()
    g = _judging(c)
    real = foreigngate.post_ask
    box: dict[str, Any] = {}
    most: list[str] = []
    e, e2 = _person_post(), _person_post(MM_SECOND)
    for x in (e, e2):
        c.memory[x.post.id] = x.post

    async def send(cl: Any, a: Any) -> str:
        box["n"] = box.get("n", 0) + 1
        if box["n"] == 2:                                   # try 2 of the first post is on its way
            box["sending"].set()
            await box["go"].wait()
        assert real is not None
        return await real(cl, a)
    monkeypatch.setattr(foreigngate, "post_ask", send)

    async def run() -> None:
        box["sending"], box["go"] = asyncio.Event(), asyncio.Event()
        box["n"] = 1
        t = asyncio.ensure_future(g.inbox._classified(e, None))
        await box["sending"].wait()
        held = foreignhold.held_for(AGENT)[e.post.id]
        await foreignsweep.free_slot(g, held, again=True)             # the timer of try 1 (" free " + post)
        most.append(foreignhold.held_for(AGENT)[e.post.id].ask)
        await g.inbox._classified(e2, None)                 # the same person writes again
        box["go"].set()
        await t
    asyncio.run(run())
    assert most == [foreignhold.RESERVED] and len(gatehost.asked) == 1, (most, len(gatehost.asked))
