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

from choirbus import (approvallevel, foreignarrival, foreignask, foreignentry, foreigngate, foreignhandover,
                      foreignhold, foreignpost, foreignrewind, foreignslot, foreignsweep)
from choirbus.foreignentry import Held


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.02)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.05)
    foreignsweep._SWEEPING.clear()


def _flagged(monkeypatch: pytest.MonkeyPatch, on: bool = True) -> list[bool]:
    """The setting in doubt (the carrier not read) while flag[0] is set."""
    flag = [on]
    real = foreignarrival.current

    async def cur(now: float | None = None) -> Any:
        return _wait_setting() if flag[0] else await real(now)
    monkeypatch.setattr(foreignarrival, "current", cur)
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
    assert asyncio.run(foreignarrival.current()).level == "nobody"
    monkeypatch.setattr(approvallevel, "_home", lambda: "")
    c = Port()
    c.attestation = None
    e = _person_post()
    c.memory[e.post.id] = e.post
    g = _judging(c)

    async def run() -> None:
        assert (await foreignarrival.current()).level == "nobody"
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
    assert len(g.inbox.queued) == 1 and foreignhandover.out_for(AGENT)
    _restart()                                                     # ends before the agent collected it
    g = _judging(c)
    asyncio.run(g.connected())
    asyncio.run(g.connected())
    assert [e.post.id for e in g.inbox.queued] == [p.id]           # handed on again, once

    async def collect() -> None:
        g.collected(g.inbox.queued[0].post)
        await asyncio.sleep(0.05)
    asyncio.run(collect())
    assert not foreignhandover.out_for(AGENT) and p.id not in foreignhold.held_for(AGENT)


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
        assert foreignsweep._SWEEP not in g._timers, list(g._timers)
        flag[0] = True
        await g.inbox._classified(waiting, None)
        assert foreignhold.held_for(AGENT)[waiting.post.id].later
        assert foreignsweep._SWEEP in g._timers, list(g._timers)
    asyncio.run(run())


def test_a_sweep_that_fails_is_made_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.63 step 7: a post in doubt is asked about once the store can be read again, with no connect and no other
    post in between."""
    _setting("approved", ("alice",))
    flag = _flagged(monkeypatch)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post
    real, fails = foreignhold.held_for, []

    def not_read(me: str) -> Any:
        if len(fails) < 3:
            fails.append(me)
            raise foreignhold.Busy("not read")
        return real(me)

    async def run() -> None:
        await g.inbox._classified(e, None)
        for timer in list(g._timers):
            g._timers.pop(timer)[1].cancel()  # only the sweep is left to judge it
        flag[0] = False
        monkeypatch.setattr(foreignhold, "held_for", not_read)
        await g.sweep()
        await asyncio.sleep(0.5)
    asyncio.run(run())
    assert len(fails) == 3
    held = real(g.me)[e.post.id]
    assert held.ask and not held.later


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
    assert len(g.inbox.queued) == 1, foreignhandover.out_for(AGENT)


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
    assert len(g.inbox.queued) == 1 and foreignhandover.out_for(AGENT)     # queued, never collected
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
    assert len(g2.inbox.queued) == 1, foreignhandover.out_for(AGENT)


def test_the_home_s_consumer_starts_at_an_entry_handed_on_and_not_collected() -> None:
    """A new process reads the post of an entry marked `out` again (foreignrewind.rewind counts it)."""
    entry = Held(post=f"n1:{HOME}:12", root="", channel="c", kind="mention", source="person", who="x", anchor="x",
                 home=HOME, agent=AGENT, at=int(time.time()), post_at=512, later=True)
    assert foreignhold.wait(entry)
    assert foreignhandover.settle(entry.key, later=True) and foreignhandover.out_for(AGENT)
    got, upto = foreignrewind.rewind({HOME: (40, 1_000)}, AGENT, HOME)
    assert got == {HOME: (11, 512)} and upto == {HOME: (40, 1_000)}


def test_an_entry_handed_on_whose_post_is_not_there_goes_only_after_the_release_s_tries(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Not there at a sweep (a DM after a restart, the rewound consumer not there yet): kept and tried again; gone
    after RELEASE_TRIES sweeps, the requester asked to write anew, as a release does."""
    monkeypatch.setattr(foreignsweep, "RELEASE_TRIES", 3)
    c = Port()
    p, h = _held(c)
    assert foreignhandover.settle(h.key, later=False)
    del c.memory[p.id]
    _restart()
    g = _judging(c)
    sent = len(c.sent)
    for _ in range(2):
        asyncio.run(g.sweep())
        assert foreignhandover.out_for(AGENT) and len(c.sent) == sent
    asyncio.run(g.sweep())
    assert not foreignhandover.out_for(AGENT) and c.sent[-1][0] == foreignask.WRITE_AGAIN_TEXT


def test_an_entry_handed_on_lapses_after_24_hours() -> None:
    """An entry marked `out` past HELD_SEC from its hold is never handed on again."""
    c = Port()
    p, h = _held(c)
    assert foreignhandover.settle(h.key, later=False)
    old = dataclasses.replace(foreignhandover.out_for(AGENT)[0], at=int(time.time()) - foreignentry.HELD_SEC - 10)
    foreignhold._change(lambda s: s.held.__setitem__(old.key, old))
    _restart()
    g = _judging(c)
    asyncio.run(g.sweep())
    assert not g.inbox.queued and not foreignhandover.out_for(AGENT), p.id


# --- the read of part 2 (3acd3740d) --------------------------------------------------------------------------------

@pytest.mark.parametrize("moment", ["before the timer reads", "after the timer read", "during the verdict",
                                    "with no room to wait again", "before a sweep's step"])
def test_a_waiting_entry_displaced_after_its_second_doubt_is_held_and_asked_about(
        monkeypatch: pytest.MonkeyPatch, moment: str) -> None:
    """In doubt twice (its timer's event is `rejudged` by then), its entry displaced by the store's bound at any
    moment of the third judgement: held and asked about once, never dropped without a word. The timer is run by
    hand, so nothing hangs on the clock."""
    _setting("approved", ("alice",))
    flag = _flagged(monkeypatch)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 1000.0)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post

    async def run() -> None:
        events = [e, *await _twice_in_doubt(g, monkeypatch, e)]
        flag[0] = False
        _displace_at(monkeypatch, moment, e.post.id)
        if moment == "before a sweep's step":
            await g.sweep()
        else:
            await g.safely(e.post.id, event=events[-1], channel_type=None)
        if moment == "with no room to wait again":
            await g._judge_unkept()
        await g.safely(e.post.id, event=events[-1], channel_type=None)  # a later timer: nothing more
    asyncio.run(run())
    held = foreignhold.held_for(AGENT).get(e.post.id)
    assert held is not None and held.ask
    assert [q.held_back for q in g.inbox.queued] == [True]


async def _twice_in_doubt(g: Any, monkeypatch: pytest.MonkeyPatch, e: Any) -> list[Any]:
    """`e` judged as it came and once more as its timer does, both in doubt; the rejudged event."""
    seen: list[Any] = []
    real = foreigngate.arrive

    async def arrive(a: Any) -> str:
        seen.append(a.event)
        return await real(a)
    monkeypatch.setattr(foreigngate, "arrive", arrive)
    await g.inbox._classified(e, None)
    await g.safely(e.post.id, event=e, channel_type=None)
    monkeypatch.setattr(foreigngate, "arrive", real)
    assert seen[-1].rejudged and foreignhold.held_for(AGENT)[e.post.id].later
    return seen[-1:]


def _displace_at(monkeypatch: pytest.MonkeyPatch, moment: str, pid: str) -> None:
    """The entry of `pid` displaced (what `_fit` does for room) at `moment` of its next judgement."""
    def pop() -> None:
        foreignhold._change(lambda s: s.held.pop(foreignentry.key(AGENT, pid), None))

    real_arrive, real_current, real_step = foreigngate.arrive, foreignarrival.current, foreignsweep.step

    async def arrive(a: Any) -> str:
        pop()
        monkeypatch.setattr(foreigngate, "arrive", real_arrive)
        return await real_arrive(a)

    async def current(now: float | None = None) -> Any:
        pop()
        monkeypatch.setattr(foreignarrival, "current", real_current)
        return await real_current(now)

    async def step(g: Any, held: Any, first: bool) -> str:
        pop()
        return await real_step(g, held, first)

    if moment == "before the timer reads":
        pop()
    elif moment == "after the timer read":
        monkeypatch.setattr(foreigngate, "arrive", arrive)
    elif moment == "during the verdict":
        monkeypatch.setattr(foreignarrival, "current", current)
    elif moment == "before a sweep's step":
        monkeypatch.setattr(foreignsweep, "step", step)
    else:
        monkeypatch.setattr(foreignhold, "LATER_MAX", 0)
        pop()


@pytest.mark.parametrize("moment", ["after the timer read", "during the verdict"])
def test_a_waiting_entry_displaced_while_it_passes_is_delivered_once(
        monkeypatch: pytest.MonkeyPatch, moment: str) -> None:
    """As above, but the post may pass by then: it reaches the agent, once."""
    _setting("approved", ("alice",))
    flag = _flagged(monkeypatch)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 1000.0)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post

    async def run() -> None:
        events = await _twice_in_doubt(g, monkeypatch, e)
        flag[0] = False
        _offer(_record("approved", at=30, people=("stranger",)))
        _displace_at(monkeypatch, moment, e.post.id)
        await g.safely(e.post.id, event=events[-1], channel_type=None)
        await g.safely(e.post.id, event=events[-1], channel_type=None)
    asyncio.run(run())
    assert [(q.post.id, q.held_back) for q in g.inbox.queued] == [(e.post.id, False)]


def test_the_late_retry_of_a_failed_ask_never_frees_the_slot_of_the_next_try(
        monkeypatch: pytest.MonkeyPatch, gatehost: Any) -> None:
    """Try 1 did not go out and its slot was not freed (Busy): a timer. Try 2 is being sent when that timer fires:
    it must not free try 2's slot, or a second post of the person is asked about at the same time."""
    _setting("approved", ("alice",))
    c = Port()
    g = _judging(c)
    real = foreignsweep.post_ask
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
    monkeypatch.setattr(foreignsweep, "post_ask", send)

    async def run() -> None:
        box["sending"], box["go"] = asyncio.Event(), asyncio.Event()
        box["n"] = 1
        t = asyncio.ensure_future(g.inbox._classified(e, None))
        await box["sending"].wait()
        held = foreignhold.held_for(AGENT)[e.post.id]
        await foreignsweep.free_slot(g, held, foreignslot.slots.number(held.key) - 1, again=True)  # the timer of try 1 (" free " + post)
        most.append(foreignhold.held_for(AGENT)[e.post.id].ask)
        await g.inbox._classified(e2, None)                 # the same person writes again
        box["go"].set()
        await t
    asyncio.run(run())
    assert most == [foreignentry.RESERVED] and len(gatehost.asked) == 1, (most, len(gatehost.asked))


@pytest.mark.parametrize("path", ["passes", "held with no entry"])
def test_a_sweep_that_lists_a_post_while_it_is_acted_on_does_not_act_again(
        monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """A timer took the post and writes; a sweep lists the entries just then, still waiting in the store, and
    reaches its step after the agent collected the post: once."""
    _setting("approved", ("alice",))
    flag = _flagged(monkeypatch)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 1000.0)
    c = Port()
    g = _judging(c)
    e = _person_post()
    c.memory[e.post.id] = e.post

    async def run() -> None:
        events = await _twice_in_doubt(g, monkeypatch, e)
        flag[0] = False
        if path == "passes":
            _offer(_record("approved", at=30, people=("stranger",)))
        else:
            monkeypatch.setattr(foreignhold, "PER_PERSON", 0)
        listed, go = asyncio.Event(), asyncio.Event()
        sweeps = _sweep_while_writing(g, monkeypatch, listed, go)
        await g.safely(e.post.id, event=events[-1], channel_type=None)
        await asyncio.to_thread(foreignhandover.collected, foreignentry.key(AGENT, e.post.id))
        go.set()
        await sweeps[0]
    asyncio.run(run())
    assert [q.held_back for q in g.inbox.queued] == [path != "passes"]


def _sweep_while_writing(g: Any, monkeypatch: pytest.MonkeyPatch, listed: Any, go: Any) -> list[Any]:
    """A sweep started when the judged post's write is about to run; its step waits for `go`."""
    sweeps: list[Any] = []
    real_step, real_off = foreignsweep.step, foreignsweep.off_loop

    async def step(gate_: Any, held: Any, first: bool) -> str:
        listed.set()
        await go.wait()
        return await real_step(gate_, held, first)

    async def off(fn: Any, *args: Any, **kw: Any) -> Any:
        if fn in (foreignhandover.settle, foreignhold.hold) and not sweeps:
            sweeps.append(asyncio.ensure_future(foreignsweep.sweep_once(g, False)))
            await listed.wait()
        return await real_off(fn, *args, **kw)
    monkeypatch.setattr(foreignsweep, "step", step)
    monkeypatch.setattr(foreignsweep, "off_loop", off)
    monkeypatch.setattr(foreigngate, "_off_loop", off)
    return sweeps


@pytest.mark.parametrize("path", ["too old to wait", "lapsed", "post gone", "handed on already"])
def test_a_post_that_waits_no_more_is_forgotten(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """The posts the process waits for do not pile up in a long-running one."""
    _setting("approved", ("alice",))
    _flagged(monkeypatch)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 1000.0)
    monkeypatch.setattr(foreigngate, "SWEEP_WAIT_SEC", 0.0)
    c = Port()
    g = _judging(c)
    e = _person_post()
    if path == "too old to wait":
        e.post = dataclasses.replace(e.post, create_at=e.post.create_at - 25 * 3600 * 1000)
    c.memory[e.post.id] = e.post
    key = foreignentry.key(AGENT, e.post.id)

    async def run() -> None:
        await g.inbox._classified(e, None)
        if path == "lapsed":
            foreignhold._change(lambda s: foreignhold._set(s, key, at=int(time.time()) - foreignentry.HELD_SEC - 10))
            await g.safely(e.post.id, event=e, channel_type=None)
        elif path == "post gone":
            del c.memory[e.post.id]
            await g.safely(e.post.id)
        elif path == "handed on already":
            foreignhandover.queued(key)
            await g._judge_again(e, None)
    asyncio.run(run())
    assert not g._waiting
