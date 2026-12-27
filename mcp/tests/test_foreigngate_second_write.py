"""RT-6.63 steps 6 and 7: the first write of a step lands, the next one does not (the store's lock held past
foreignpost.BUSY_TRIES, or a full disk), and the process makes it up: an ask that went out keeps its id for the
owner's answer, a slot that was not used is freed, a "No" lands with its answer, an edited post is asked anew."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import dataclasses
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, HOME, OWNER_ID, _setting, gatehost  # noqa: F401
from test_foreigngate_rejudge import _judging
from test_foreigngate_release import Port, _gate, _held, _person_post
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import asks, foreignanswer, foreignentry, foreignhold, foreignopenask, foreignpost, foreignslot, foreignsweep
from choirbus.foreignslot import Sent


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.02)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.05)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.05)
    foreignsweep._SWEEPING.clear()


class Lock:
    """The store's lock, taken by another process from the moment `take` is called until `free`."""

    def __init__(self) -> None:
        self.store: Any = None
        self.handle: Any = None

    def take(self) -> None:
        if self.handle is None:
            self.store = foreignhold._store()
            self.handle = self.store.try_lock(foreignhold._name())
            assert self.handle is not None

    def free(self) -> None:
        if self.handle is not None:
            self.store.unlock(self.handle)
            self.handle = None


async def _then_free(lock: Lock, job: Any) -> None:
    await job
    lock.free()
    await asyncio.sleep(0.6)  # the timers make up what did not land


def _asked_with_the_lock_taken(monkeypatch: pytest.MonkeyPatch, lock: Lock, *, fails: bool) -> None:
    real = foreignsweep.post_ask

    async def send(client: Any, ask: Any) -> str:
        first = lock.handle is None and not getattr(send, "done", False)
        if first:
            send.done = True  # type: ignore[attr-defined]
            lock.take()
            if fails:
                raise RuntimeError("no connection")
        return await real(client, ask)
    monkeypatch.setattr(foreignsweep, "post_ask", send)


def test_an_ask_that_went_out_while_its_write_waits_takes_the_owners_answer(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    """The ask is in the chat, `asked` does not land: the entry is not left at RESERVED, and an answer given at
    once, before the write, finds it."""
    _setting("approved", ("alice",))
    client, e, lock = Port(), _person_post(), Lock()
    client.memory[e.post.id] = e.post
    g = _judging(client)
    _asked_with_the_lock_taken(monkeypatch, lock, fails=False)

    async def run() -> None:
        await g.inbox._classified(e, None)
        assert gatehost.asked
        sent = f"n1:{HOME}:{800 + len(gatehost.asked)}"  # the id the fixture's post_ask gave it
        found = foreignopenask.entry_of_ask(AGENT, sent)
        assert found is not None and found.post == e.post.id  # known in the process at once
        await _then_free(lock, asyncio.sleep(0))
    asyncio.run(run())
    held = foreignhold.held_for(AGENT)[e.post.id]
    assert len(gatehost.asked) == 1
    assert held.ask not in ("", foreignentry.RESERVED), held


def test_an_answer_while_the_asks_write_is_still_tried_again_counts(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    """The ask is in the chat and its write is still being tried (foreignpost.off_loop's tries, the lock taken):
    the owner's "Once" given then finds the entry, and the post comes through once the lock is free."""
    _setting("approved", ("alice",))
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.2)  # the tries of `asked` last a while
    client, e, lock = Port(), _person_post(), Lock()
    client.memory[e.post.id] = e.post
    g = _judging(client)
    _asked_with_the_lock_taken(monkeypatch, lock, fails=False)

    async def run() -> None:
        judged = asyncio.create_task(g.inbox._classified(e, None))
        while not gatehost.asked:
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.05)  # the first try of `asked` met the lock; the next ones wait
        sent = f"n1:{HOME}:{800 + len(gatehost.asked)}"
        asks.add(AGENT, sent, "dembaca", kind="question")
        assert not judged.done()
        await g.for_model(sent, OWNER_ID, "two")
        await _then_free(lock, judged)
    asyncio.run(run())
    held = foreignhold.held_for(AGENT)[e.post.id]
    assert held.answer == foreignentry.ONCE, held
    assert [ev.post.id for ev in g.inbox.queued if not ev.held_back] == [e.post.id]  # once, the text in


def test_a_slot_whose_ask_did_not_go_out_is_freed_once_the_store_writes(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    """The ask failed and `unreserve` does not land: the slot is freed later and the post asked about, not after
    HELD_SEC."""
    _setting("approved", ("alice",))
    client, e, lock = Port(), _person_post(), Lock()
    client.memory[e.post.id] = e.post
    g = _judging(client)
    _asked_with_the_lock_taken(monkeypatch, lock, fails=True)
    asyncio.run(_then_free(lock, g.inbox._classified(e, None)))
    assert len(gatehost.asked) == 1, foreignhold.held_for(AGENT)[e.post.id]


def _answer_then_lock(monkeypatch: pytest.MonkeyPatch, lock: Lock) -> None:
    real = foreignopenask.answer_once

    def then_lock(*a: Any, **k: Any) -> Any:
        got = real(*a, **k)
        lock.take()
        return got
    monkeypatch.setattr(foreignopenask, "answer_once", then_lock)


def test_a_no_lands_with_its_answer_in_one_write(monkeypatch: pytest.MonkeyPatch,
                                                  gatehost: SimpleNamespace) -> None:
    """No write after the answer: the "No" of 30 days is in, and the ask is closed for the agent."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question")
    _answer_then_lock(monkeypatch, lock)
    asyncio.run(_then_free(lock, g.for_model(held.ask, OWNER_ID, "three")))
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert not asks.is_open(AGENT, held.ask)
    assert foreignhold.refused_iat(held.anchor, held.home) > 0


def test_an_answered_post_edited_since_is_asked_anew_once_the_store_writes(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    """"Once" on a post edited since, `clear_ask` does not land: judged again, and asked anew without a reconnect."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    client.memory[original.id] = dataclasses.replace(original, message=original.message + " more",
                                                     edit_at=int(time.time() * 1000) + 1000)
    g = _gate(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question")
    n = len(gatehost.asked)
    _answer_then_lock(monkeypatch, lock)
    asyncio.run(_then_free(lock, g.for_model(held.ask, OWNER_ID, "two")))
    assert len(gatehost.asked) == n + 1


def _reserved() -> tuple[Port, Any, foreignentry.Held]:
    """A held post whose ask this process is about to send: its slot taken."""
    client = Port()
    original, _ = _held(client)
    entry = foreignentry.key(AGENT, original.id)
    foreignhold.update(entry, ask="", wants_ask=True)
    assert foreignopenask.reserve_ask(entry)
    return client, _gate(client), foreignhold.held_for(AGENT)[original.id]


def _went_out(held: foreignentry.Held, ask: str = "n1:x:mine") -> Sent:
    """This process's ask for `held` went out for the slot it holds, its write still owed."""
    asks.add(AGENT, ask, "dembaca", kind="question")
    sent = Sent(ask, 7, foreignslot.slots.number(held.key), held.digest, held.edit_at)
    foreignslot.slots.went_out(held.key, sent)
    return sent


def test_a_made_up_write_of_an_ask_whose_slot_another_process_took_closes_that_ask(gatehost: SimpleNamespace) -> None:
    """Both rules of `write_asked` at once: the write did not land, and meanwhile another process asked about the
    post: its ask stays on the entry, this process's is closed, once, and no answer to it counts."""
    client, g, held = _reserved()
    sent = _went_out(held)
    assert foreignopenask.entry_of_ask(AGENT, "n1:x:mine") is not None                # counted as asked meanwhile
    foreignhold.update(held.key, ask=foreignentry.RESERVED, by="other")             # the other takes the slot ...
    assert foreignopenask.entry_of_ask(AGENT, "n1:x:mine") is None
    foreignhold.update(held.key, ask="n1:x:theirs")                                # ... and its ask is out
    asyncio.run(foreignsweep.write_asked(g, held, sent))
    kept = foreignhold.held_for(AGENT)[held.post]
    assert (kept.ask, kept.by) == ("n1:x:theirs", "other") and foreignslot.slots.unwritten(held.key) is None
    assert client.marked == [("n1:x:mine", "white_check_mark")]


def test_a_made_up_write_after_the_owners_answer_closes_nothing(gatehost: SimpleNamespace) -> None:
    client, g, held = _reserved()
    sent = _went_out(held)
    assert foreignopenask.answer_once(held.key, "n1:x:mine", foreignentry.ONCE) is not None
    assert asyncio.run(foreignsweep.write_asked(g, held, sent))
    assert foreignhold.held_for(AGENT)[held.post].answer == foreignentry.ONCE and not client.marked


def test_a_slot_another_process_took_is_not_freed_here(gatehost: SimpleNamespace) -> None:
    _client, _g, held = _reserved()
    foreignhold.update(held.key, by="other")
    foreignopenask.unreserve(held.key, foreignslot.slots.number(held.key))
    assert foreignhold.held_for(AGENT)[held.post].ask == foreignentry.RESERVED
