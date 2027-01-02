"""RT-6.63 step 7, #1495: the owner's answer to the server's ask while the store's lock is not free
(foreignhold.Busy). It waits as long as its ask is open, the newest answer to a post counts while none is written
(another ask of the post, a "No" after a "Once"), and one whose ask lapsed meanwhile releases nothing."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, OTHER_TRUSTED, OWNER_ID, gatehost  # noqa: F401
from test_foreigngate_release import Port, _gate, _held
from test_foreigngate_second_write import Lock
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import (asks, backlog, foreignanswer, foreignarrival, foreignentry, foreigngate, foreignhold, foreignopenask,
                      foreignpost, foreignslot, foreignsweep)
from choirbus.foreignslot import Sent

RETRY = 0.1  # longer than an answer meeting the lock: no retry runs while the next answer comes in
LONGER = 1.5  # far past the five tries of the first build (each about RETRY + LOCK_SEC)


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.01)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    monkeypatch.setattr(foreignpost, "BUSY_TRIES", 1)  # an answer meets the lock at once
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.05)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", RETRY)
    foreignsweep._SWEEPING.clear()


def _released(g: foreigngate.Gate) -> list[str]:
    return [ev.post.id for ev in g.inbox.queued if not ev.held_back]


def _asked(held: foreignentry.Held, ask: str = "") -> str:
    ask = ask or held.ask
    asks.add(AGENT, ask, "dembaca", kind="question",  # as the host records the server's ask
             typed={"class": "approach", "object": held.post, "scope": asks.FOREIGN_SCOPE})
    return ask


def _asked_anew(held: foreignentry.Held, ask: str) -> None:
    """This process's new ask for the post is out and written."""
    foreignhold.update(held.key, ask="", wants_ask=True)
    sent = Sent(ask, 0, foreignopenask.reserve_ask(held.key), held.digest, held.edit_at)
    foreignslot.slots.went_out(held.key, sent)
    assert foreignopenask.asked(held.key, sent)


async def _held_then_free(lock: Lock, sec: float) -> None:
    await asyncio.sleep(sec)
    lock.free()
    await asyncio.sleep(RETRY * 5)  # the waiting answer lands


@pytest.mark.parametrize(("emoji", "got"), [("two", foreignentry.ONCE), ("three", foreignentry.NO)])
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
    assert _released(g) == ([original.id] if got == foreignentry.ONCE else [])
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
        _asked_anew(held, new)  # (an edit), the old ask closed
        asks.resolve(AGENT, held.ask)
        lock.take()
        await g.for_model(_asked(held, new), OWNER_ID, "two")
        await _held_then_free(lock, RETRY * 3)
    asyncio.run(run())
    now = foreignhold.held_for(AGENT)[original.id]
    assert (now.ask, now.answer) == (new, foreignentry.ONCE)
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
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert _released(g) == []
    assert foreignhold.refused_iat(held.anchor, held.home) > 0


def test_an_answer_whose_ask_lapses_while_it_waits_releases_nothing(monkeypatch: pytest.MonkeyPatch,
                                                                     gatehost: SimpleNamespace) -> None:
    """The ask lapses (HELD_SEC) while the "Once" waits for the lock: freed then, nothing is released."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    monkeypatch.setattr(foreignentry, "HELD_SEC", time.time() - held.at + RETRY * 2)  # it lapses in 2 retries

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
    real, busy = foreignopenask.entry_of_ask, [True]

    def entry(*a: Any) -> Any:
        if busy[0]:
            raise foreignhold.Busy("not read")
        return real(*a)
    monkeypatch.setattr(foreignopenask, "entry_of_ask", entry)
    return busy


async def _react(g: foreigngate.Gate, ask: str, user: str, emoji: str) -> None:
    async def again() -> None:  # as the inbox takes a reaction anew
        await g.for_model(ask, user, emoji, again)
    await again()


def _all_unread(monkeypatch: pytest.MonkeyPatch, reactions: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """The reactions, in turn, to a store that cannot be read, then readable: the answer written, and what came
    through."""
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    busy = _unreadable(monkeypatch)
    ask = _asked(held)

    async def run() -> None:
        for user, emoji in reactions:
            await _react(g, ask, user, emoji)
            await asyncio.sleep(0.01)
        busy[0] = False
        await asyncio.sleep(foreignsweep.RETRY_SEC * 6)
    asyncio.run(run())
    return foreignhold.held_for(AGENT)[original.id].answer, _released(g)


def test_a_no_after_a_once_both_unread_counts_the_no(monkeypatch: pytest.MonkeyPatch,
                                                     gatehost: SimpleNamespace) -> None:
    """Both reactions meet a store that cannot be read: taken anew, the newer "No" counts, not the older "Once"."""
    assert _all_unread(monkeypatch, [(OWNER_ID, "two"), (OWNER_ID, "three")]) == (foreignentry.NO, [])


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
        await _held_then_free(lock, foreignsweep.RETRY_SEC * 3)  # the "Once" is due meanwhile
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert _released(g) == []


def test_another_person_or_another_emoji_displaces_no_once(monkeypatch: pytest.MonkeyPatch,
                                                           gatehost: SimpleNamespace) -> None:
    """The owner's "Once", then a "No" by someone else and the owner's thumbs-up, all unread: the "Once" counts."""
    got, released = _all_unread(monkeypatch, [(OWNER_ID, "two"), (OTHER_TRUSTED, "three"), (OWNER_ID, "+1")])
    assert got == foreignentry.ONCE and len(released) == 1


# --- the server's ask without its card: the entry says whose ask it is -----------------------------------------------

def _asked_without_card(held: foreignentry.Held) -> str:
    """The server's ask with no CARD line in the asks file."""
    asks.add(AGENT, held.ask, "dembaca", kind="question")
    assert asks.is_open(AGENT, held.ask) and not asks.is_foreign(AGENT, held.ask)
    return held.ask


def _in_turn(monkeypatch: pytest.MonkeyPatch, reactions: list[tuple[str, str]], readable_after: int,
             ) -> tuple[str, list[str], list[backlog.Pin]]:
    """The reactions, in turn, to an ask without its card; the store can be read from the `readable_after`-th on;
    where that is before the last one, it is not written until all are in. The answer written, what came through, and the pins still kept."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    busy = _unreadable(monkeypatch)
    ask = _asked_without_card(held)
    owner = SimpleNamespace(_unpin=lambda pin: kept.remove(pin))
    kept = [backlog.Pin(owner, "x", n) for n, _ in enumerate(reactions)]

    async def react(user: str, emoji: str, pin: backlog.Pin) -> None:  # as the inbox does (_queue_reaction)
        backlog.judging(pin)
        assert not await g.for_model(ask, user, emoji, backlog.Retry(lambda: react(user, emoji, pin), pin))

    async def run() -> None:
        if readable_after < len(reactions):
            lock.take()
        for n, ((user, emoji), pin) in enumerate(zip(reactions, list(kept), strict=True)):
            busy[0] = n < readable_after
            await react(user, emoji, pin)
            backlog.let_go(pin)
            await asyncio.sleep(0.01)
        await asyncio.sleep(foreignsweep.RETRY_SEC * 2)  # taken anew while the store cannot be read, too
        busy[0] = False
        await asyncio.sleep(foreignsweep.RETRY_SEC * 3)
        if readable_after < len(reactions):
            lock.free()
        await asyncio.sleep(RETRY * 5)
    asyncio.run(run())
    return foreignhold.held_for(AGENT)[original.id].answer, _released(g), kept


@pytest.mark.parametrize("readable_after", [0, 1, 2])
def test_without_the_card_the_newest_answer_to_the_servers_ask_counts(readable_after: int,
                                                                      monkeypatch: pytest.MonkeyPatch,
                                                                      gatehost: SimpleNamespace) -> None:
    """An answer to the server's ask stays one without the ask's card: the owner's newest counts."""
    got = _in_turn(monkeypatch, [(OWNER_ID, "two"), (OWNER_ID, "three")], readable_after)
    assert got == (foreignentry.NO, [], [])


def test_without_the_card_another_person_or_emoji_displaces_nothing(monkeypatch: pytest.MonkeyPatch,
                                                                    gatehost: SimpleNamespace) -> None:
    got, released, kept = _in_turn(monkeypatch, [(OWNER_ID, "two"), (OTHER_TRUSTED, "three"), (OWNER_ID, "+1")], 3)
    assert got == foreignentry.ONCE and len(released) == 1 and not kept


def test_an_answer_that_comes_to_wait_during_the_choice_counts(monkeypatch: pytest.MonkeyPatch,
                                                               gatehost: SimpleNamespace) -> None:
    """The waiting "Once" is being looked at when the store is busy again and the "No" comes to wait: the "No" counts."""
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    busy, ask, real, looks = _unreadable(monkeypatch), _asked_without_card(held), foreignanswer.counts, []

    async def counts(*a: Any) -> bool:
        looks.append(a)
        if len(looks) == 1:
            busy[0] = True
            await _react(g, ask, OWNER_ID, "three")
            busy[0] = False
        return await real(*a)
    monkeypatch.setattr(foreignanswer, "counts", counts)

    async def run() -> None:
        await _react(g, ask, OWNER_ID, "two")
        busy[0] = False
        await asyncio.sleep(foreignsweep.RETRY_SEC * 6)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert _released(g) == []


def test_an_answer_that_waits_after_another_was_judged_during_the_choice_counts(monkeypatch: pytest.MonkeyPatch,
                                                                                gatehost: SimpleNamespace) -> None:
    """While two waiting reactions are looked at, a "Once" is judged and both drop out; then the store is busy again
    and a "No" comes to wait: fewer wait than before, and the "No" counts all the same."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    busy, ask, real, looks = _unreadable(monkeypatch), _asked_without_card(held), foreignanswer.counts, []

    async def counts(*a: Any) -> bool:
        looks.append(a)
        if len(looks) == 1:
            await _react(g, ask, OWNER_ID, "two")  # judged, its write waits for the lock
            busy[0] = True
            await _react(g, ask, OWNER_ID, "three")
            busy[0] = False
        return await real(*a)
    monkeypatch.setattr(foreignanswer, "counts", counts)

    async def run() -> None:
        lock.take()
        await _react(g, ask, OWNER_ID, "+1")
        await _react(g, ask, OWNER_ID, "two")
        busy[0] = False
        await _held_then_free(lock, foreignsweep.RETRY_SEC * 4)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert _released(g) == []


@pytest.mark.parametrize("card", [True, False])
def test_each_answer_to_the_agents_own_ask_arrives_once_the_store_is_read(card: bool, monkeypatch: pytest.MonkeyPatch,
                                                                          gatehost: SimpleNamespace) -> None:
    """The agent's own ask while the store cannot be read: a yes and the no after it both go on, in that order."""
    g = _gate(Port())
    busy, came = _unreadable(monkeypatch), []
    asks.add(AGENT, "own", "dembaca", typed={"class": "effect", "action": "merge"} if card else None)

    async def react(emoji: str) -> None:
        if await g.for_model("own", OWNER_ID, emoji, lambda: react(emoji)):
            came.append(emoji)

    async def run() -> None:
        await react("+1")
        await react("-1")
        await asyncio.sleep(foreignsweep.RETRY_SEC * 2)
        assert came == []
        busy[0] = False
        await asyncio.sleep(foreignsweep.RETRY_SEC * 3)
    asyncio.run(run())
    assert came == ["+1", "-1"]


# --- a newer answer while an older one's attempt is under way: decided under the lock -------------------------------

FREE_AFTER = [round(0.15 + n * 0.01, 2) for n in range(20)]


@pytest.mark.parametrize("free_after", FREE_AFTER)
def test_a_no_while_the_once_s_attempt_waits_for_the_lock_counts(free_after: float, monkeypatch: pytest.MonkeyPatch,
                                                                 gatehost: SimpleNamespace) -> None:
    """The "Once" waits for the lock, its next attempt under way; the "No" comes 0.3 s later, the lock is freed
    after `free_after`: whichever attempt gets the lock first, the "No" counts."""
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.2)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.02)
    monkeypatch.setattr(foreignpost, "BUSY_TRIES", 3)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.2)
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    ask = _asked(held)

    async def run() -> None:
        lock.take()
        once = asyncio.create_task(g.for_model(ask, OWNER_ID, "two"))
        await asyncio.sleep(0.3)
        no = asyncio.create_task(g.for_model(ask, OWNER_ID, "three"))
        await asyncio.sleep(free_after)
        lock.free()
        await asyncio.gather(once, no)
        for _ in range(150):  # the first answer written is final (answer_once sets one only)
            if foreignhold.held_for(AGENT)[original.id].answer:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)  # a release, if any, is handed over
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert _released(g) == []


def test_an_older_once_whose_write_is_under_way_writes_nothing(monkeypatch: pytest.MonkeyPatch,
                                                              gatehost: SimpleNamespace) -> None:
    """In this order: the "Once" is in `answer_once`, before its write; the "No" comes and waits behind it; the
    "Once" writes first. Asked under the lock, it is no longer the answer to write: the "No" counts."""
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    ask = _asked(held)
    real = foreignopenask.answer_once
    in_flight, go, once_done, no_in = (threading.Event() for _ in range(4))

    def ordered(*a: Any, **k: Any) -> Any:
        if a[2] == foreignentry.ONCE:
            in_flight.set()
            go.wait(5)
            try:
                return real(*a, **k)
            finally:
                once_done.set()
        no_in.set()
        once_done.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(foreignopenask, "answer_once", ordered)

    async def run() -> None:
        once = asyncio.create_task(g.for_model(ask, OWNER_ID, "two"))
        await asyncio.to_thread(in_flight.wait, 5)
        no = asyncio.create_task(g.for_model(ask, OWNER_ID, "three"))
        await asyncio.to_thread(no_in.wait, 5)
        go.set()
        await asyncio.gather(once, no)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert _released(g) == []


def test_an_older_once_waiting_for_the_setting_replaces_no_newer_no(monkeypatch: pytest.MonkeyPatch,
                                                                   gatehost: SimpleNamespace) -> None:
    """In this order: the "Once" waits for the setting in force (`current`); the "No" comes, is judged and waits
    for the lock; then the "Once" goes on. It is not the newest any more and replaces nothing: the "No" counts."""
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 60.0)  # no timer: the test makes the attempt itself
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)
    ask = _asked(held)
    real = foreignarrival.current
    in_current, go = asyncio.Event(), asyncio.Event()

    async def held_up() -> Any:
        if not in_current.is_set():
            in_current.set()
            await go.wait()
        return await real()
    monkeypatch.setattr(foreignarrival, "current", held_up)

    async def run() -> None:
        once = asyncio.create_task(g.for_model(ask, OWNER_ID, "two"))
        await in_current.wait()
        lock.take()
        await g.for_model(ask, OWNER_ID, "three")  # judged, it waits for the lock
        go.set()
        await once
        lock.free()
        await foreignanswer._attempt(g, held.post)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.NO
    assert _released(g) == []


# --- a notice (RT-6.56 steps 5a, 5b) answers no question of the server ---------------------------------------------

def test_a_notice_displaces_no_answer_that_waits_for_the_store(gatehost: SimpleNamespace) -> None:
    """The owner's "Once" waits while the store is held; a notice under another choice comes meanwhile. It is not
    the newest answer (`_newest`): the "Once" lands once the store is free."""
    client, lock = Port(), Lock()
    original, held = _held(client)
    g = _gate(client)

    async def run() -> None:
        lock.take()
        ask = _asked(held)
        assert await g.for_model(ask, OWNER_ID, "two") is False
        assert await g.for_model(ask, OWNER_ID, "three", notice=True) is False
        await _held_then_free(lock, 0.05)
    asyncio.run(run())
    assert foreignhold.held_for(AGENT)[original.id].answer == foreignentry.ONCE
    assert _released(g) == [original.id]


def test_a_notice_alone_leaves_the_held_request_as_it_is(gatehost: SimpleNamespace) -> None:
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    before = foreignhold.held_for(AGENT)[original.id].answer
    assert asyncio.run(g.for_model(_asked(held), OWNER_ID, "two", notice=True)) is False
    assert foreignhold.held_for(AGENT)[original.id].answer == before != foreignentry.ONCE
    assert _released(g) == [] and asks.is_open(AGENT, held.ask)


def test_a_notice_on_an_ask_an_entry_names_without_its_card_is_the_server_s_too(gatehost: SimpleNamespace) -> None:
    """The card is gone from the asks file, the entry still names the ask: the server's all the same."""
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question")
    assert not asks.is_foreign(AGENT, held.ask)
    assert asyncio.run(g.for_model(held.ask, OWNER_ID, "two", notice=True)) is False
    assert _released(g) == [] and foreignhold.held_for(AGENT)[original.id].answer != foreignentry.ONCE


def test_a_notice_is_not_told_while_the_store_cannot_tell_whose_ask_it_is(monkeypatch: pytest.MonkeyPatch,
                                                                          gatehost: SimpleNamespace) -> None:
    """Busy: in doubt it is the server's ask, and nothing of the notice waits as an answer."""
    g = _gate(Port())
    asks.add(AGENT, "own-ask", "dembaca", kind="question")
    _unreadable(monkeypatch)
    assert asyncio.run(g.for_model("own-ask", OWNER_ID, "+1", notice=True)) is False
    assert g._unjudged == {} and g._reacted == {} and g._noticed == {}


def test_a_notice_the_store_could_not_place_is_taken_anew_and_told_for_the_agent_s_own_ask(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    """Busy loses no notice: it is taken anew in RETRY_SEC, still a notice, and nothing of it waits as an answer."""
    g = _gate(Port())
    asks.add(AGENT, "own-ask", "dembaca", kind="question")
    busy, told = _unreadable(monkeypatch), []

    async def again() -> None:
        told.append(await g.for_model("own-ask", OWNER_ID, "+1", again, notice=True))

    async def run() -> None:
        assert await g.for_model("own-ask", OWNER_ID, "+1", again, notice=True) is False
        assert g._unjudged == {} and g._reacted == {}
        await asyncio.sleep(foreignsweep.RETRY_SEC * 2)  # taken anew while the store cannot be read, too
        assert told and not any(told)
        busy[0] = False
        await asyncio.sleep(foreignsweep.RETRY_SEC * 3)
    asyncio.run(run())
    assert told[-1] is True and g._unjudged == {} and g._reacted == {} and g._noticed == {}


def test_a_notice_taken_anew_reaches_no_ask_of_the_server_s(monkeypatch: pytest.MonkeyPatch,
                                                            gatehost: SimpleNamespace) -> None:
    """The store readable again: an entry names the ask, so the notice taken anew is still not told."""
    client = Port()
    _original, held = _held(client)
    g = _gate(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question")  # the card of the server's is gone from the asks file
    busy, told = _unreadable(monkeypatch), []

    async def again() -> None:
        told.append(await g.for_model(held.ask, OWNER_ID, "two", again, notice=True))

    async def run() -> None:
        assert await g.for_model(held.ask, OWNER_ID, "two", again, notice=True) is False
        busy[0] = False
        await asyncio.sleep(foreignsweep.RETRY_SEC * 3)
    asyncio.run(run())
    assert told == [False] and g._unjudged == {} and g._reacted == {}
    assert foreignhold.held_for(AGENT)[_original.id].answer == ""


def test_the_gate_s_default_is_an_answer() -> None:
    assert foreigngate.Gate.for_model.__kwdefaults__ == {"notice": False}
