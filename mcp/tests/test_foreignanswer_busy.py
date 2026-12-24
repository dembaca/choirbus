"""RT-6.63 step 7, #1495: the owner's answer to the server's ask while the store's lock is not free
(foreignhold.Busy). It waits as long as its ask is open, the newest answer to a post counts while none is written
(another ask of the post, a "No" after a "Once"), and one whose ask lapsed meanwhile releases nothing."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, OTHER_TRUSTED, OWNER_ID, gatehost  # noqa: F401
from test_foreigngate_release import Port, _gate, _held
from test_foreigngate_second_write import Lock
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import asks, foreignanswer, foreigngate, foreignhold, foreignpost

RETRY = 0.1  # longer than an answer meeting the lock: no retry runs while the next answer comes in
LONGER = 1.5  # far past the five tries of the first build (each about RETRY + LOCK_SEC)


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.01)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    monkeypatch.setattr(foreignpost, "BUSY_TRIES", 1)  # an answer meets the lock at once
    monkeypatch.setattr(foreigngate, "RETRY_SEC", 0.05)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", RETRY)
    foreigngate._SWEEPING.clear()


def _released(g: foreigngate.Gate) -> list[str]:
    return [ev.post.id for ev in g.inbox.queued if not ev.held_back]


def _asked(held: foreignhold.Held, ask: str = "") -> str:
    ask = ask or held.ask
    asks.add(AGENT, ask, "dembaca", kind="question",  # as the host records the server's ask
             typed={"class": "approach", "object": held.post, "scope": asks.FOREIGN_SCOPE})
    return ask


async def _held_then_free(lock: Lock, sec: float) -> None:
    await asyncio.sleep(sec)
    lock.free()
    await asyncio.sleep(RETRY * 5)  # the waiting answer lands


@pytest.mark.parametrize(("emoji", "got"), [("two", foreignhold.ONCE), ("three", foreignhold.NO)])
def test_an_answer_waits_for_a_lock_held_past_five_tries(emoji: str, got: str,
                                                         gatehost: SimpleNamespace) -> None:
    """The lock is held past dozens of retries: the answer lands once it is free, "Once" releasing the post."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)

    async def run() -> None:
        lock.take()
        await g.for_model(_asked(held), OWNER_ID, emoji)
        await _held_then_free(lock, LONGER)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == got
    assert _released(g) == ([original.id] if got == foreignhold.ONCE else [])
    assert not asks.is_open(AGENT, held.ask)


def test_once_on_the_old_ask_then_on_the_new_one_counts_the_new(gatehost: SimpleNamespace) -> None:
    """A "Once" on the old ask waits; the post is asked anew and the owner says "Once" there too: the newer answer
    replaces the waiting one instead of being dropped, and the post comes through once."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    new = "n1:x:asked-anew"

    async def run() -> None:
        lock.take()
        await g.for_model(_asked(held), OWNER_ID, "two")
        lock.free()
        foreignhold.update(held.key, ask=new)  # asked anew (an edit), the old ask closed
        asks.resolve(AGENT, held.ask)
        lock.take()
        await g.for_model(_asked(held, new), OWNER_ID, "two")
        await _held_then_free(lock, RETRY * 3)
    asyncio.run(run())
    now = foreignhold.held_for(AGENT)[original.id]
    assert (now.ask, now.answer) == (new, foreignhold.ONCE)
    assert _released(g) == [original.id]


def test_a_no_after_a_once_before_the_write_counts(gatehost: SimpleNamespace) -> None:
    """"Once", then "No" while neither is written: the "No" counts, nothing is released."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)

    async def run() -> None:
        lock.take()
        await g.for_model(_asked(held), OWNER_ID, "two")
        await g.for_model(held.ask, OWNER_ID, "three")
        await _held_then_free(lock, RETRY * 3)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignhold.NO
    assert _released(g) == []
    assert foreignhold.refused_iat(held.anchor, held.home) > 0


def test_an_answer_whose_ask_lapses_while_it_waits_releases_nothing(monkeypatch: pytest.MonkeyPatch,
                                                                     gatehost: SimpleNamespace) -> None:
    """The ask lapses (HELD_SEC) while the "Once" waits for the lock: freed then, nothing is released."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    monkeypatch.setattr(foreignhold, "HELD_SEC", time.time() - held.at + RETRY * 2)  # it lapses in 2 retries

    async def run() -> None:
        lock.take()
        await g.for_model(_asked(held), OWNER_ID, "two")
        await _held_then_free(lock, RETRY * 4)  # lapsed, still within the first build's five tries
    asyncio.run(run())
    assert not foreignhold.held_for(AGENT, held.at)[original.id].answer  # read as at its hold: lapsed, not listed
    assert _released(g) == []


# --- the order of the owner's reactions while the store cannot be read (for_model) ----------------------------------

def _unreadable(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The store cannot be read (entry_of_ask raises Busy) while the flag is set."""
    real, busy = foreignhold.entry_of_ask, [True]

    def entry(*a: Any) -> Any:
        if busy[0]:
            raise foreignhold.Busy("not read")
        return real(*a)
    monkeypatch.setattr(foreignhold, "entry_of_ask", entry)
    return busy


async def _react(g: foreigngate.Gate, ask: str, user: str, emoji: str) -> None:
    async def again() -> None:  # as the inbox takes a reaction anew
        await g.for_model(ask, user, emoji, again)
    await again()


def test_a_no_after_a_once_both_unread_counts_the_no(monkeypatch: pytest.MonkeyPatch,
                                                     gatehost: SimpleNamespace) -> None:
    """Both reactions meet a store that cannot be read: taken anew, the newer "No" counts, not the older "Once"."""
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    busy = _unreadable(monkeypatch)
    ask = _asked(held)

    async def run() -> None:
        await _react(g, ask, OWNER_ID, "two")
        await asyncio.sleep(0.02)
        await _react(g, ask, OWNER_ID, "three")
        busy[0] = False
        await asyncio.sleep(foreigngate.RETRY_SEC * 6)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignhold.NO
    assert _released(g) == []


def test_an_unread_once_taken_anew_never_replaces_a_newer_no(monkeypatch: pytest.MonkeyPatch,
                                                            gatehost: SimpleNamespace) -> None:
    """Only the "Once" meets a store that cannot be read; the "No" after it is read and waits for the lock. The
    "Once" taken anew does not replace it."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    busy = _unreadable(monkeypatch)
    ask = _asked(held)

    async def run() -> None:
        await _react(g, ask, OWNER_ID, "two")
        busy[0] = False
        lock.take()
        await _react(g, ask, OWNER_ID, "three")
        await _held_then_free(lock, foreigngate.RETRY_SEC * 3)  # the "Once" is due meanwhile
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignhold.NO
    assert _released(g) == []


def test_another_person_or_another_emoji_displaces_no_once(monkeypatch: pytest.MonkeyPatch,
                                                           gatehost: SimpleNamespace) -> None:
    """The owner's "Once", then a "No" by someone else and the owner's thumbs-up, all unread: the "Once" counts."""
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    busy = _unreadable(monkeypatch)
    ask = _asked(held)

    async def run() -> None:
        await _react(g, ask, OWNER_ID, "two")
        await _react(g, ask, OTHER_TRUSTED, "three")
        await _react(g, ask, OWNER_ID, "+1")
        busy[0] = False
        await asyncio.sleep(foreigngate.RETRY_SEC * 6)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignhold.ONCE
    assert _released(g) == [original.id]
