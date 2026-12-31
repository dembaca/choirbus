"""RT-6.63 step 7: the hand-over of a released post and judging a kept post again, where the store, the process
or the loop gets in the way (the smoke run and the reviews of #1521 on e67f7bc39): a lock not free or a write that
failed, a restart before the agent collected a release, a cancel, two connects, more posts waiting than the store
keeps, a reply found not addressed, a lapsed entry, an edit past the digest, and doubt about the setting."""

# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name
from __future__ import annotations

import asyncio
import dataclasses
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_foreigngate import AGENT, HOME, OWNER_ID, STRANGER, TEXT, _setting, gatehost, proven  # noqa: F401
from test_foreigngate_rejudge import MM_SECOND, _judging, _two_held, _wait_setting
from test_foreigngate_release import (MM_POST, FullInbox, Port, _gate, _held, _person_post, _react,  # noqa: F401
                                      _restart, quick)
from test_follow import world  # noqa: F401 — the pinned host
from test_foreignrequests_judge import NOW, _offer, _record, host  # noqa: F401

from choirbus import (foreignanswer, approvallevel, asks, foreignarrival, foreignentry, foreigngate, foreignhandover,
                      foreignhold, foreignjudge, foreignopenask, foreignpost, foreignrecord, foreignsweep, foreignview, gate,
                      keystore, natsbus)
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent


def _locked() -> tuple[Any, Any]:
    store = foreignhold._store()
    handle = store.try_lock(foreignhold._name())
    assert handle is not None
    return store, handle


def _fail_saves(monkeypatch: pytest.MonkeyPatch, times: int) -> list[int]:
    """The store's next `times` writes fail (a full disk)."""
    real, failed = keystore.HostFile.save, [0]

    def save(self: Any, name: str, value: str) -> None:
        if failed[0] < times:
            failed[0] += 1
            raise OSError(28, "No space left on device")
        real(self, name, value)
    monkeypatch.setattr(keystore.HostFile, "save", save)
    return failed


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0, raising=False)
    getattr(foreignsweep, "_SWEEPING", set()).clear()


# --- the smoke run: a post just held is asked about once -----------------------------------------------------

def test_a_post_held_in_this_process_is_not_asked_about_again_at_its_start(gatehost: SimpleNamespace) -> None:
    """The ask went out in the same second as the start's sweep; the sweep asked again at once."""
    client = Port()
    original, held = _held(client)
    assert len(gatehost.asked) == 1
    foreignsweep._SWEPT.clear()                                              # the start's sweep is still to run
    asyncio.run(_gate(client).connected())
    kept = foreignhold.held_for(AGENT)[original.id]
    assert len(gatehost.asked) == 1 and kept.ask == held.ask
    _restart()                                                              # a new process: asked anew, once
    asyncio.run(_gate(client).connected())
    assert len(gatehost.asked) == 2
    assert foreignhold.held_for(AGENT)[original.id].by == foreignentry.this_process()
    foreignsweep._SWEPT.clear()
    asyncio.run(_gate(client).connected())
    assert len(gatehost.asked) == 2


def test_a_reconnect_asks_nothing_anew_after_a_start_in_doubt(monkeypatch: pytest.MonkeyPatch,
                                                              gatehost: SimpleNamespace) -> None:
    """The carrier unread at the first connect leaves the sweep open; a later connect asked this process's own
    asks again."""
    client = Port()
    first, _h = _held(client)
    _restart()
    real = foreignarrival.current

    async def unread(now: float | None = None) -> foreignrecord.Setting:
        return _wait_setting()
    monkeypatch.setattr(foreignarrival, "current", unread)
    g = _gate(client)
    asyncio.run(g.connected())
    monkeypatch.setattr(foreignarrival, "current", real)
    asyncio.run(g.rejudge(first.id, start=True))                            # its timer: asked anew once
    e = _person_post(MM_SECOND)
    e.post = dataclasses.replace(e.post, user_id="hu:zoe")
    client.memory[e.post.id] = e.post
    assert asyncio.run(foreigngate.arrive(foreignarrival._Arrival(g, e, False, None))) == foreignarrival.DECIDED
    n = len(gatehost.asked)
    asyncio.run(g.connected())                                              # a plain reconnect
    assert len(gatehost.asked) == n


def test_two_connects_at_once_ask_anew_once(gatehost: SimpleNamespace) -> None:
    client = Port()
    original, _ = _held(client)
    _restart()
    g = _gate(client)

    async def both() -> None:
        await asyncio.gather(g.connected(), g.connected())
    asyncio.run(both())
    assert len(gatehost.asked) == 2
    assert foreignhold.held_for(AGENT)[original.id].by == foreignentry.this_process()


def test_an_ask_anew_takes_off_only_the_ask_it_saw(gatehost: SimpleNamespace) -> None:
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    asyncio.run(g.ask_anew(held))
    new = foreignhold.held_for(AGENT)[original.id].ask
    assert new and new != held.ask and len(gatehost.asked) == 2
    asyncio.run(g.ask_anew(held))                                  # a second path, with the old entry
    assert foreignhold.held_for(AGENT)[original.id].ask == new and len(gatehost.asked) == 2


# --- the store: a lock not free or a write that failed counts nothing ----------------------------------------

def test_a_lock_busy_at_the_hand_over_delays_but_does_not_lose(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    _, held = _held(client)
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.05)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.05)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.05)
    g = _gate(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question")
    real, box = foreignopenask.answer_once, {}

    def then_lock(*a: Any, **kw: Any) -> Any:
        got = real(*a, **kw)
        box["lock"] = _locked()
        return got
    monkeypatch.setattr(foreignopenask, "answer_once", then_lock)

    async def run() -> None:
        await g.for_model(held.ask, OWNER_ID, "two")                        # Once, the store locked meanwhile
        assert not g.inbox.queued
        box["lock"][0].unlock(box["lock"][1])
        await asyncio.sleep(0.6)
    asyncio.run(run())
    assert len(g.inbox.queued) == 1


def test_a_lock_busy_when_a_waiting_post_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    e = _person_post()
    client.memory[e.post.id] = e.post
    _setting("approved", ("alice", "stranger"))
    real, waits = foreignarrival.current, [True]

    async def setting(now: float | None = None) -> foreignrecord.Setting:
        return _wait_setting() if waits[0] else await real(now)
    monkeypatch.setattr(foreignarrival, "current", setting)
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.05)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.1)
    g = _judging(client)

    async def run() -> None:
        await g.inbox._classified(e, None)
        waits[0] = False
        lock = _locked()
        await asyncio.sleep(0.3)
        lock[0].unlock(lock[1])
        await asyncio.sleep(0.8)
    asyncio.run(run())
    assert len(g.inbox.queued) == 1


def test_an_answer_whose_write_failed_is_tried_again_and_releases_once(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    _, held = _held(client)
    _fail_saves(monkeypatch, 1)                                             # the answer's own write
    g = _gate(client)
    assert _react(g, held, "two") is False
    assert len(g.inbox.queued) == 1 and foreignhold.held_for(AGENT)[held.post].answer == foreignentry.ONCE
    asyncio.run(g.connected())
    assert len(g.inbox.queued) == 1


def test_a_take_whose_write_failed_hands_over_once(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    _, held = _held(client)
    g = _gate(client)
    real = foreignhandover.take

    def failing(*a: Any) -> Any:
        _fail_saves(monkeypatch, 1)
        monkeypatch.setattr(foreignhandover, "take", real)
        return real(*a)
    monkeypatch.setattr(foreignhandover, "take", failing)
    _react(g, held, "two")
    asyncio.run(g.connected())
    assert len(g.inbox.queued) == 1 and foreignhandover.handed_here(held.key)


def test_a_wait_whose_write_failed_keeps_no_copy_that_hides_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    e = _person_post()
    client.memory[e.post.id] = e.post
    _setting()
    monkeypatch.setattr(foreignarrival, "current", lambda now=None: asyncio.sleep(0, _wait_setting()))
    _fail_saves(monkeypatch, 10)
    g = _judging(client)
    asyncio.run(g.inbox._classified(e, None))
    assert not foreignhold._local.held and e.post.id not in foreignhold.held_for(AGENT)
    assert e.post.id in g._unkept and foreigngate._UNKEPT in g._timers          # judged again from the shared timer


# --- the hand-over: queued first, owed until collected, never cancelled half ------------------------------------

def test_a_failure_after_the_claim_does_not_lose_the_post(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    _, held = _held(client)
    g = _gate(client)

    def boom(*_a: Any) -> None:
        raise OSError("disk")
    monkeypatch.setattr(gate, "unmark_gated", boom)
    _react(g, held, "two")
    assert len(g.inbox.queued) == 1
    monkeypatch.setattr(gate, "unmark_gated", lambda *_a: None)
    asyncio.run(g.connected())
    assert len(g.inbox.queued) == 1


def test_a_restart_before_the_agent_collected_the_release_hands_it_over_again() -> None:
    client = Port()
    _, held = _held(client)
    g = _gate(client)
    _react(g, held, "two")
    assert len(g.inbox.queued) == 1                                         # queued, not collected
    asyncio.run(g.connected())
    assert len(g.inbox.queued) == 1                                         # this process: once
    _restart()
    g2 = _gate(client)
    asyncio.run(g2.connected())
    assert len(g2.inbox.queued) == 1                                        # a new process: owed still

    async def collect() -> None:
        g2.collected(g2.inbox.queued[0].post)
        await asyncio.gather(*g2._tasks)
    asyncio.run(collect())
    assert not foreignhold.held_for(AGENT)[held.post].pending
    _restart()
    g3 = _gate(client)
    asyncio.run(g3.connected())
    assert not g3.inbox.queued                                              # collected: never again


def test_a_cancel_between_taking_the_post_and_queuing_it_loses_nothing() -> None:
    client = Port()
    _, held = _held(client)
    g = _gate(client)
    started = asyncio.Event()
    queued: list[Any] = []

    async def slow_put(event: Any) -> None:
        started.set()
        await asyncio.sleep(0.05)
        queued.append(event)
    g.inbox._put = slow_put  # type: ignore[method-assign]
    claimed = foreignopenask.answer_once(held.key, held.ask, foreignentry.ONCE)
    assert claimed is not None

    async def run() -> None:
        task = asyncio.ensure_future(g.release(claimed))
        await started.wait()
        task.cancel()                                                       # close(), or a cancelled connect
        await asyncio.sleep(0.2)
    asyncio.run(run())
    assert len(queued) == 1


def test_after_yes_and_here_the_next_post_of_that_person_is_no_longer_marked_held(
        monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    first, second = _two_held(client)
    unmarked: list[str] = []
    monkeypatch.setattr(gate, "unmark_gated", lambda _uid, pid: unmarked.append(pid))
    _offer(_record("approved", at=30, people=("alice", "stranger")))
    _react(_gate(client), first, "one")                                     # Yes, and here
    assert second.post in unmarked                                          # its files and gated mark free


# --- judging again ----------------------------------------------------------------------------------------------

def test_more_than_the_store_keeps_waiting_are_judged_from_their_timers(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    _setting("approved", ("alice", "stranger"))
    real, waits = foreignarrival.current, [True]

    async def setting(now: float | None = None) -> foreignrecord.Setting:
        return _wait_setting() if waits[0] else await real(now)
    monkeypatch.setattr(foreignarrival, "current", setting)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.3)
    monkeypatch.setattr(foreignhold, "LATER_MAX", 4)
    g = _judging(client)

    async def run() -> None:
        for n in range(7):
            e = _person_post(f"mm{n:04d}" + "p" * 20)
            client.memory[e.post.id] = e.post
            await g.inbox._classified(e, None)
        waits[0] = False
        await asyncio.sleep(1.5)
    asyncio.run(run())
    assert len(g.inbox.queued) == 7


def test_past_the_bound_of_posts_waiting_unkept_the_oldest_is_judged_no_more_and_stays_hidden(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.63 step 5: posts that wait with no entry share one timer, at most UNKEPT_MAX per agent; the oldest past
    it has no entry and no timer, is never handed on, and every read path holds it back while its verdict does."""
    from test_foreignview import _read as _view

    client = Port()
    _setting("approved", ("alice", "stranger"))
    real, waits = foreignarrival.current, [True]

    async def setting(now: float | None = None) -> foreignrecord.Setting:
        return _wait_setting() if waits[0] else await real(now)
    monkeypatch.setattr(foreignarrival, "current", setting)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.3)
    monkeypatch.setattr(foreignhold, "LATER_MAX", 0)
    monkeypatch.setattr(foreignsweep, "UNKEPT_MAX", 3)
    g = _judging(client)
    posts = []

    async def run() -> None:
        for n in range(5):
            e = _person_post(f"mm{n:04d}" + "p" * 20)
            e = dataclasses.replace(e, post=dataclasses.replace(e.post, message=f"@{AGENT} {TEXT}"))
            client.memory[e.post.id] = e.post
            posts.append(e.post)
            await g.inbox._classified(e, None)
        assert list(g._unkept) == [p.id for p in posts[2:]]
        assert [k for k in g._timers if k.startswith("mm")] == []             # one timer for all of them
        assert await asyncio.to_thread(_view, posts[:1]) == ["held back, from stranger"]  # judged no more
        waits[0] = False
        await asyncio.sleep(1.0)
    asyncio.run(run())
    assert sorted(e.post.id for e in g.inbox.queued) == [p.id for p in posts[2:]]


def test_an_error_while_judging_again_keeps_the_timer_and_the_next_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    first, second = _two_held(client)
    g = _gate(client)
    real = foreignjudge.verdict

    async def broken(a: Any) -> Any:
        if a.event.post.id == second.post:
            raise RuntimeError("the circles are not read")
        return await real(a)
    monkeypatch.setattr(foreignjudge, "verdict", broken)
    assert asyncio.run(g.safely(second.post)) == foreignarrival.LATER
    assert second.post in g._timers


def test_a_lapsed_entry_acts_no_more_at_a_start(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    original, held = _held(client)
    _offer(_record("approved", at=30, people=("alice", "stranger")))       # now allowed
    old = int(time.time()) - foreignentry.HELD_SEC - 60
    foreignhold.update(foreignentry.key(AGENT, original.id), at=old)
    _restart()
    g = _gate(client)
    asyncio.run(g.connected())
    assert not g.inbox.classified and original.id in foreignhold.held_for(AGENT)


def test_a_reply_held_while_its_thread_was_unread_is_freed_once_it_is_not_addressed(
        monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    root = Post(id="r" * 26, channel_id="c", user_id="hu:carol", create_at=1, message="a root of carol's")
    e = ClassifiedEvent(kind="watched_channel", post=Post(id=MM_POST, channel_id="c", root_id=root.id,
                                                          user_id=STRANGER, create_at=int(time.time() * 1000),
                                                          message="DONE " + TEXT))
    client.memory[e.post.id] = e.post
    _setting()
    g = _gate(client)
    assert asyncio.run(foreigngate.arrive(foreignarrival._Arrival(g, e, True, None))) == foreignarrival.DECIDED
    assert MM_POST in foreignhold.held_for(AGENT)                           # unsure whose thread: held
    assert asyncio.run(g.rejudge(MM_POST)) == ""                            # read now: not the agent's thread
    assert MM_POST not in foreignhold.held_for(AGENT) and MM_POST not in gate.gated(AGENT)
    assert [ev.post.id for ev in g.inbox.classified] == [MM_POST]


def test_a_full_slot_is_judged_again_once_the_oldest_ask_lapses() -> None:
    client = Port()
    _two_held(client)
    g = _gate(client)

    async def run() -> None:
        await g.ask_waiting()
        _loop, handle = g._timers[foreignsweep._LAPSE]
        due = handle.when() - asyncio.get_running_loop().time()
        handle.cancel()
        assert foreignentry.HELD_SEC - 60 < due <= foreignentry.HELD_SEC + foreignsweep.RETRY_SEC
    asyncio.run(run())


def test_a_release_tried_again_reads_its_entry_anew(gatehost: SimpleNamespace) -> None:
    client = Port()
    original, held = _held(client)
    claimed = foreignopenask.answer_once(held.key, held.ask, foreignentry.ONCE)
    assert claimed is not None
    g = _gate(client)
    asyncio.run(g.ask_anew(claimed))
    new = foreignhold.held_for(AGENT)[held.post].ask
    asyncio.run(g._release_again(held.post, 1, False))                     # the old timer: nothing pending now
    assert foreignhold.held_for(AGENT)[held.post].ask == new


# --- what counts as changed ------------------------------------------------------------------------------------

def test_an_agent_s_text_counts_whole_a_person_s_edit_counts_by_its_time() -> None:
    agent = natsbus.agent_name("carl", "U" + "C" * 55)
    long = "x" * foreignentry.TEXT_MAX
    a = Post(id="n1:h:1", channel_id="c", user_id=agent, create_at=1, message=long + "a")
    assert foreignentry.digest(a) != foreignentry.digest(dataclasses.replace(a, message=long + "b"))
    p = Post(id=MM_POST, channel_id="c", user_id=STRANGER, create_at=1, message=long + "a")
    assert foreignentry.digest(p) == foreignentry.digest(dataclasses.replace(p, message=long + "b"))
    at = int(time.time())
    p = dataclasses.replace(p, edit_at=(at - 5) * 1000)                      # edited once before the hold
    h = foreignentry.Held(post=p.id, root="", channel="c", kind="mention", source="person", who="s", anchor="s",
                          home=HOME, agent=AGENT, at=at, **foreignentry.as_read(p))
    assert not foreignentry.changed(h, p)
    assert foreignentry.changed(h, dataclasses.replace(p, message=long + "b", edit_at=(at + 5) * 1000))


def test_a_bridge_copy_edited_after_the_hold_is_held_again_under_the_old_release() -> None:
    from test_foreignview import _copy, _entry

    _setting()
    nats_post = f"n1:{HOME}:12"
    foreignhold.hold(_entry(12, post=nats_post, ask="n1:x:1", answer=foreignentry.ONCE))
    at = foreignhold.held_for(AGENT)[nats_post].at
    copy = _copy(3, nats_post)
    said = proven(Port(), copy)
    assert [p.message for p in asyncio.run(foreignview.shown(said, [copy], AGENT))] == [copy.message]
    edited = dataclasses.replace(copy, message="something else", edit_at=(at + 5) * 1000)
    assert asyncio.run(foreignview.shown(said, [edited], AGENT))[0].message != edited.message


# --- doubt about the setting -----------------------------------------------------------------------------------

def _no_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approvallevel, "_home", lambda: "")


def test_in_doubt_a_known_record_holds_back_with_no_ask_for_at_most_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    _setting()
    assert asyncio.run(foreignrecord.current(NOW + 120)).people             # checked in this process
    _no_home(monkeypatch)                                                    # a disconnect
    got = asyncio.run(foreignrecord.current(NOW + 120))
    assert got.wait and got.home == HOME
    monkeypatch.setattr(foreignrecord._doubt, "waited", lambda: foreignrecord.WAIT_SEC + 1)
    got = asyncio.run(foreignrecord.current(NOW + 120))
    assert not got.wait and got.level == foreignrecord.AS_TODAY


def test_in_doubt_a_record_noted_in_the_store_holds_back_after_a_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    _setting()
    asyncio.run(foreignrecord.current(NOW + 120))
    monkeypatch.setattr(foreignrecord, "_last", None, raising=False)                       # a new process: only the store
    _no_home(monkeypatch)
    assert asyncio.run(foreignrecord.current(NOW + 120)).wait


def test_in_doubt_a_checked_nobody_keeps_counting(monkeypatch: pytest.MonkeyPatch) -> None:
    _setting("nobody", ())
    assert asyncio.run(foreignrecord.current(NOW + 120)).level == "nobody"
    _no_home(monkeypatch)
    monkeypatch.setattr(foreignrecord._doubt, "waited", lambda: foreignrecord.WAIT_SEC + 1)
    got = asyncio.run(foreignrecord.current(NOW + 120))
    assert got.level == "nobody" and got.home == HOME


def test_in_doubt_with_no_record_known_today_s_rule_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_home(monkeypatch)
    got = asyncio.run(foreignrecord.current(NOW + 120))
    assert got.level == foreignrecord.AS_TODAY and not got.wait


# --- a thread whose root is a bridge's copy (the full smoke run, finding 8) ---------------------------------------

def test_a_stranger_s_reply_under_a_copied_root_of_the_agent_is_held_under_nobody(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """After a restart the history gives the agent's root as the bridge's copy, under the bridge's bot: the thread
    counts as the agent's by the NATS post the copy mirrors, or as unsure where that is not known; never as surely
    someone else's, which passed a stranger's reply under "Nobody"."""
    from test_foreignview import _copy

    from choirbus import server

    _setting("nobody", ())
    client = Port()
    nats_root = Post(id=f"n1:{HOME}:20", channel_id="c", user_id=AGENT, create_at=1, message="TASK which port?")
    copy = _copy(4, nats_root.id, message="TASK which port?")
    reply = Post(id=MM_POST, channel_id="c", root_id=copy.id, user_id=STRANGER, create_at=int(time.time() * 1000),
                 message="8080, and " + TEXT)
    client.memory.update({nats_root.id: nats_root, copy.id: copy, reply.id: reply})
    proven(client, copy, of=(nats_root,))
    monkeypatch.setattr(server, "_get_client", lambda: client)
    item = {"post": {"root_id": copy.id}}
    server._my_threads.discard(copy.id)
    assert asyncio.run(server._in_my_thread(item, AGENT)) is True
    server._my_threads.discard(copy.id)
    del client.memory[nats_root.id]                                         # a new process: its post not known
    assert asyncio.run(server._in_my_thread(item, AGENT)) is False         # every other caller: as before
    mine = asyncio.run(server._in_my_thread(item, AGENT, copies_unsure=True))
    assert mine is None                                                     # the gate: unsure
    e = ClassifiedEvent(kind="watched_channel", post=reply)
    g = _gate(client)
    assert asyncio.run(foreigngate.arrive(foreignarrival._Arrival(g, e, mine is not False, None))) == foreignarrival.DECIDED
    assert e.held_back and TEXT not in e.post.message
