"""RT-6.63 steps 6 and 7: a late write of an ask lands only on its own slot, and an answer counts only for an ask
this process sent whose card shows the post as the entry keeps it. Events set the order of the store's calls."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import dataclasses
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, HOME, OWNER_ID, _setting, gatehost  # noqa: F401
from test_foreigngate_rejudge import _judging
from test_foreigngate_release import Port, _person_post, quick  # noqa: F401
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import (asks, foreignanswer, foreignarrival, foreignentry, foreigngate, foreignhold, foreignopenask,
                      foreignpost, foreignslot, foreignsweep, websocket_inbox)
from choirbus.events import ReactionEvent
from choirbus.foreignslot import Sent, Slots
from choirbus.model import Reaction
from choirbus.websocket_inbox import WebSocketInbox

FIRST, SECOND = (f"n1:{HOME}:{n}" for n in (801, 802))  # the ids the fixture's post_ask gives
NEWEST = 2_000_000_000  # a card's record number no record passes: "Yes, and here" counts as "Once"
WAIT = 10.0  # no order takes that long: a wait that ends so fails the test


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    monkeypatch.setattr(foreignpost, "BUSY_TRIES", 1)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.02)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.02)
    foreignsweep._SWEEPING.clear()


def _seen(event: threading.Event) -> None:
    assert event.wait(WAIT), "the order did not come about"


async def _until(done: Callable[[], bool], sec: float = WAIT) -> bool:
    """`done` came about; False where it did not within `sec`."""
    end = time.monotonic() + sec
    while not done():
        if time.monotonic() >= end:
            assert sec != WAIT, "the order did not come about"
            return False
        await asyncio.sleep(0.002)
    return True


class Case:
    """A post held for the owner's answer (`old`, later edited to `new`), its gate, and the order of the store's calls."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, asked: list[Any]) -> None:
        _setting()
        self.monkeypatch, self.asked = monkeypatch, asked
        self.client, self.event = Port(), _person_post()
        self.old = self.event.post = dataclasses.replace(self.event.post, message="please look at the notes")
        self.new = dataclasses.replace(self.old, message=self.old.message + " (edited)",
                                       edit_at=int(time.time() * 1000) + 1000)
        self.client.memory[self.old.id] = self.old
        self.key = foreignentry.key(AGENT, self.old.id)
        self.g = _judging(self.client)
        self.write = threading.Event()   # the first ask's write goes on ...
        self.landed = threading.Event()  # ... and it ended
        self._order_asked()

    def _order_asked(self) -> None:
        """The first ask's write waits for `write`; any later ask's comes after it."""
        real = foreignopenask.asked

        def asked(entry: str, sent: Sent) -> bool:
            _seen(self.write if sent.ask == FIRST else self.landed)
            try:
                return real(entry, sent)
            finally:
                if sent.ask == FIRST:
                    self.landed.set()
        self.monkeypatch.setattr(foreignopenask, "asked", asked)

    def write_after_slot(self, digest: str) -> None:
        """The first ask's write goes on once the slot of an ask that shows `digest` is taken."""
        real = foreignopenask.reserve_ask

        def reserve(entry: str, *a: Any, **kw: Any) -> int:
            got = real(entry, *a, **kw)
            if got and kw["read"]["digest"] == digest:
                self.write.set()
                _seen(self.landed)  # it lands before the new ask is even sent
            return got
        self.monkeypatch.setattr(foreignopenask, "reserve_ask", reserve)

    def edit(self) -> None:
        self.client.memory[self.old.id] = self.new

    async def once(self, ask: str, emoji: str = "two") -> None:
        await self.g.for_model(ask, OWNER_ID, emoji)

    def sent(self, ask: str) -> None:
        asks.add(AGENT, ask, "dembaca", kind="question",  # as the host records the server's ask
                 typed={"class": "approach", "object": self.old.id, "scope": asks.FOREIGN_SCOPE})

    async def first_out(self) -> None:
        """The first ask went out, its write still open; then the post is edited."""
        self.judged = asyncio.create_task(self.g.inbox._classified(self.event, None))
        await _until(lambda: foreignslot.slots.unwritten(self.key) is not None)
        self.sent(FIRST)
        self.edit()

    def waiting(self) -> None:
        """The post held and waiting for a slot, nothing asked yet."""
        foreignhold.hold(foreignentry.Held(post=self.old.id, root="", channel="c", kind="mention", source="person",
                                           who="s", anchor="s", home=HOME, agent=AGENT, at=int(time.time()),
                                           wants_ask=True))

    def reserve(self, post: Any) -> int:
        return foreignopenask.reserve_ask(self.key, read=foreignentry.as_read(post))

    def held(self) -> foreignentry.Held:
        return foreignhold.held_for(AGENT)[self.old.id]

    def delivered(self) -> list[str]:
        return [ev.post.message for ev in self.g.inbox.queued if not ev.held_back]


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> Case:
    return Case(monkeypatch, gatehost.asked)


def _two_frees(case: Case) -> tuple[threading.Event, threading.Event]:
    """The first try of the ask does not go out and its slot is not freed at once (Busy): the timer of `free_slot`
    and the sweep both free it later. The sweep's write lands; the timer's waits for the first event given back and
    sets the second once it ended."""
    late, ended, real_free, real_send = threading.Event(), threading.Event(), foreignopenask.unreserve, foreignsweep.post_ask
    calls, tries = [0], [0]

    def unreserve(*a: Any) -> None:
        calls[0] += 1
        n = calls[0]
        if n == 1:
            raise foreignhold.Busy("locked")
        if n == 2:
            _seen(late)
        real_free(*a)
        if n == 2:
            ended.set()

    async def send(client: Any, ask: Any) -> str:
        tries[0] += 1
        if tries[0] == 1:
            raise RuntimeError("no connection")
        assert real_send is not None
        return await real_send(client, ask)
    case.monkeypatch.setattr(foreignopenask, "unreserve", unreserve)
    case.monkeypatch.setattr(foreignsweep, "post_ask", send)
    return late, ended


# --- an answer counts only for what its card shows ---------------------------------------------------------------

@pytest.mark.parametrize("emoji", ["two", "one"])  # "Once"; "Yes, and here", which counts as "Once" without a record
def test_a_late_write_lands_only_on_its_own_slot(case: Case, emoji: str) -> None:
    """The first ask's write lands after the post was edited. An answer counts for what its card shows: the first
    card's releases nothing, the one to the card with the text as it is now releases exactly that."""
    late, ended = _two_frees(case)

    async def run() -> None:
        await case.g.inbox._classified(case.event, None)
        await _until(lambda: len(case.asked) == 1)
        case.sent(FIRST)
        case.edit()
        late.set()
        await _until(ended.is_set)
        await _until(lambda: len(case.asked) == 2, 0.2)
        case.write.set()
        await _until(case.landed.is_set)
        await asyncio.sleep(0.05)
        await case.once(FIRST, emoji)
        await _until(lambda: case.held().ask == SECOND, 2)
        assert case.delivered() == []
        case.sent(SECOND)
        await case.once(SECOND, emoji)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert case.delivered() == [case.new.message]


def _second_waits(case: Case) -> asyncio.Event:
    """Two answers to one ask: the second comes in while the first is being written (the event given back), and is
    written after the first ask's own write."""
    second, now, loop = threading.Event(), asyncio.Event(), asyncio.get_running_loop()
    real, calls = foreignopenask.answer_once, [0]

    def answer_once(*a: Any, still: Any, **kw: Any) -> Any:
        calls[0] += 1
        if calls[0] > 1:
            second.set()
            _seen(case.landed)
            return real(*a, still=still, **kw)

        def under_the_lock() -> bool:
            got = bool(still())
            loop.call_soon_threadsafe(now.set)
            _seen(second)
            return got
        return real(*a, still=under_the_lock, **kw)
    case.monkeypatch.setattr(foreignopenask, "answer_once", answer_once)
    return now


async def _twice(case: Case, once: Callable[[], Any], again: Callable[[], Any]) -> None:
    """The answer to the first ask by `once`, and by `again` while the first is being written."""
    await case.first_out()
    case.write_after_slot(foreignentry.digest(case.new))
    now = _second_waits(case)
    one = asyncio.create_task(once())
    await now.wait()
    await again()
    await asyncio.gather(one, case.judged)
    await asyncio.sleep(0.1)


@pytest.mark.parametrize("emoji", ["two", "one"])
def test_an_answer_counts_only_for_the_card_it_was_given_on(case: Case, emoji: str) -> None:
    asyncio.run(_twice(case, lambda: case.once(FIRST, emoji), lambda: case.once(FIRST, emoji)))
    assert case.delivered() == [] and case.held().ask == SECOND


def test_a_reaction_read_live_and_by_the_backfill_counts_only_for_its_own_card(case: Case) -> None:
    """One reaction, read live and as a reconnect reads the reactions of the open asks."""
    inbox = WebSocketInbox(case.client, watched_channel_ids={"c"})  # type: ignore[arg-type]
    inbox._bot_user_id, inbox._foreign = AGENT, case.g
    once = Reaction(user_id=OWNER_ID, post_id=FIRST, emoji_name="two", create_at=1)

    async def reactions(ask: str) -> list[Reaction]:
        return [once] if ask == FIRST else []

    async def nothing(*_a: Any) -> list[Any]:
        return []
    case.client.reactions = reactions  # type: ignore[attr-defined]
    case.monkeypatch.setattr(websocket_inbox.unread, "after", nothing)
    asyncio.run(_twice(case, lambda: inbox._queue_reaction(ReactionEvent(once, "c")), inbox._backfill))
    assert case.delivered() == [] and case.held().ask == SECOND and inbox._queue.empty()


def test_an_ask_not_written_yet_is_the_entrys_only_on_its_own_slot(case: Case) -> None:
    """The slot is another ask's by now: an answer to the first one finds no entry and sets none."""
    case.waiting()
    sent = Sent(FIRST, 0, case.reserve(case.old), **foreignentry.as_read(case.old))
    foreignslot.slots.went_out(case.key, sent)
    foreignhold.update(case.key, ask="", wants_ask=True)
    assert case.reserve(case.new)
    assert foreignopenask.entry_of_ask(AGENT, FIRST) is None
    assert foreignopenask.answer_once(case.key, FIRST, foreignentry.ONCE) is None
    assert foreignslot.slots.unwritten(case.key) == sent                         # still owed: closed by the sweep


def _in_another_process(case: Case, job: Callable[[], None]) -> None:
    """`job` as another process of the same agent, the store shared."""
    with case.monkeypatch.context() as m:
        m.setattr(foreignentry, "_process", "other")
        m.setattr(foreignentry, "_asked_here", set())
        m.setattr(foreignslot, "slots", Slots())
        foreignhold._forget()
        job()
    foreignhold._forget()


def test_with_two_processes_a_late_write_lands_only_on_its_own_slot(case: Case) -> None:
    """The slot went to another process and back: this one's newer ask keeps the entry, the first one is closed."""
    def takes_over() -> None:
        assert case.held().reaskable(time.time())
        assert foreignopenask.clear_ask(case.key, foreignentry.RESERVED, wants_ask=True)
        foreignopenask.unreserve(case.key, case.reserve(case.new))

    async def run() -> None:
        await case.first_out()
        _in_another_process(case, takes_over)
        case.write_after_slot(foreignentry.digest(case.new))
        await case.g.ask_waiting()
        await case.judged
        await case.once(FIRST)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert case.delivered() == [] and case.held().ask == SECOND
    assert not asks.is_open(AGENT, FIRST) and case.client.marked == [(FIRST, "white_check_mark")]


# --- an answer counts only for an ask this process sent, whose card shows the entry's post -------------------------

@pytest.mark.parametrize("emoji", ["two", "one"])
def test_an_answer_counts_only_in_the_process_that_asked(case: Case, emoji: str) -> None:
    """The entry names an ask an earlier process sent: only that one knows its card. An answer read before the first
    sweep counts for nothing; the sweep closes that ask and asks anew, and the answer to the new one counts."""
    case.waiting()
    case.edit()
    foreignhold.update(case.key, ask=FIRST, by="earlier", wants_ask=False, iat=NEWEST, **foreignentry.as_read(case.new))
    case.sent(FIRST)
    case.asked.append(None)  # the first ask took the first id
    case.landed.set()

    async def run() -> None:
        await case.once(FIRST, emoji)
        assert case.delivered() == [] and not case.held().answer
        await case.g.connected()
        assert case.held().ask == SECOND and (FIRST, "white_check_mark") in case.client.marked
        case.sent(SECOND)
        await case.once(SECOND, emoji)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert case.delivered() == [case.new.message]


def test_an_answer_counts_only_for_this_processs_own_ask(case: Case) -> None:
    """Two processes alive, the other took the ask over: an answer to its ask counts there alone, also where both
    cards show the same text."""
    case.waiting()
    sent = Sent(FIRST, 0, case.reserve(case.old), **foreignentry.as_read(case.old))
    foreignslot.slots.went_out(case.key, sent)
    foreignhold.update(case.key, ask=SECOND, by="other", wants_ask=False)
    assert foreignopenask.answer_once(case.key, SECOND, foreignentry.ONCE) is None
    assert not case.held().answer
    assert foreignopenask.uncounted(case.key, SECOND) == "another process sent it"


@pytest.mark.parametrize("change", [{"digest": "another"}, {"edit_at": 5}])
def test_an_answer_counts_only_for_the_post_as_the_card_shows_it(case: Case, change: dict[str, Any]) -> None:
    case.waiting()
    sent = Sent(FIRST, 0, case.reserve(case.old), **foreignentry.as_read(case.old))
    foreignslot.slots.went_out(case.key, sent)
    case.write.set()
    assert foreignopenask.asked(case.key, sent)
    foreignhold.update(case.key, **change)
    assert foreignopenask.answer_once(case.key, FIRST, foreignentry.ONCE) is None
    foreignhold.update(case.key, **foreignentry.as_read(case.old))
    assert foreignopenask.answer_once(case.key, FIRST, foreignentry.ONCE) is not None


# --- each write acts on its own slot ------------------------------------------------------------------------------

def test_a_free_of_an_earlier_try_leaves_the_newer_asks_slot(case: Case) -> None:
    """The newer slot's ask is out and its write still open when the free of an earlier try ends: the owner's "Once"
    counts, and the post comes through once."""
    late, ended = _two_frees(case)

    async def run() -> None:
        await case.g.inbox._classified(case.event, None)
        await _until(lambda: len(case.asked) == 1)
        case.sent(FIRST)
        late.set()
        await _until(ended.is_set)
        await case.once(FIRST)
        case.write.set()
        await _until(case.landed.is_set)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert case.delivered() == [case.old.message] and len(case.asked) == 1


@pytest.mark.parametrize("lands", ["while the ask is sent", "after it went out"])
def test_the_sweep_leaves_the_slot_of_an_ask_being_sent(case: Case, lands: str) -> None:
    """Another try for the post, which got no slot, ended meanwhile: the slot stays the ask's that is being sent, and
    the owner's "Once" counts."""
    real_free, real_send, may_free = foreignopenask.unreserve, foreignsweep.post_ask, threading.Event()

    def unreserve(*a: Any) -> None:
        _seen(may_free)
        real_free(*a)

    async def run() -> None:
        sending, go = asyncio.Event(), asyncio.Event()

        async def send(client: Any, ask: Any) -> str:
            sending.set()
            await go.wait()
            assert real_send is not None
            return await real_send(client, ask)
        case.monkeypatch.setattr(foreignopenask, "unreserve", unreserve)
        case.monkeypatch.setattr(foreignsweep, "post_ask", send)
        judged = asyncio.create_task(case.g.inbox._classified(case.event, None))
        await sending.wait()
        assert await foreignsweep.ask(case.g, case.held(), case.old, await foreignarrival.current()) == foreignsweep.WAITS
        swept = asyncio.create_task(foreignsweep.make_up(case.g, case.held()))
        if lands == "while the ask is sent":
            may_free.set()
        await asyncio.sleep(0.05)
        go.set()
        await _until(lambda: len(case.asked) >= 1)
        await asyncio.sleep(0.02)
        may_free.set()
        await asyncio.sleep(0.05)
        case.sent(FIRST)
        await case.once(FIRST)
        case.write.set()
        await asyncio.gather(judged, swept)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert case.delivered() == [case.old.message] and len(case.asked) == 1


def test_the_newer_ask_keeps_its_entry(case: Case) -> None:
    """The first ask is answered and closed, the post edited and asked about anew: the second ask is the entry's and
    stays open, also after the first one's write, and its "Once" releases what its card shows."""
    async def run() -> None:
        await case.first_out()
        case.write_after_slot(foreignentry.digest(case.new))
        await case.once(FIRST)
        await case.judged
        await asyncio.sleep(0.1)
        await case.once(FIRST)  # closed for the agent
        assert case.delivered() == []
        assert case.held().ask == SECOND
        # twice: the release that asks anew closes it, and the counted answer marks it too (#1614); the write adds none
        assert case.client.marked == [(FIRST, "white_check_mark")] * 2
        case.sent(SECOND)
        await case.once(SECOND)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert case.delivered() == [case.new.message]


def test_a_free_acts_only_on_its_own_slot_and_on_none_whose_ask_went_out(case: Case) -> None:
    case.waiting()
    first = case.reserve(case.old)
    foreignopenask.unreserve(case.key, first)
    second = case.reserve(case.old)
    foreignopenask.unreserve(case.key, first)
    assert second != first and case.held().ask == foreignentry.RESERVED
    foreignslot.slots.went_out(case.key, Sent(FIRST, 0, second, **foreignentry.as_read(case.old)))
    foreignopenask.unreserve(case.key, second)
    assert foreignopenask.entry_of_ask(AGENT, FIRST) is not None


def test_only_the_ask_of_the_newest_slot_is_the_entrys(case: Case) -> None:
    case.waiting()
    first = Sent(FIRST, 0, case.reserve(case.old), **foreignentry.as_read(case.old))
    foreignhold.update(case.key, ask="", wants_ask=True)
    second = Sent(SECOND, 0, case.reserve(case.new), **foreignentry.as_read(case.new))
    foreignslot.slots.went_out(case.key, second)
    foreignslot.slots.went_out(case.key, first)
    assert foreignslot.slots.unwritten(case.key) == second
    case.write.set()
    assert not foreignopenask.asked(case.key, first)
    assert foreignslot.slots.unwritten(case.key) == second                       # its own write is still owed
    assert foreignopenask.asked(case.key, second) and case.held().ask == SECOND


def test_the_retries_of_two_asks_of_a_post_do_not_share_a_timer(case: Case) -> None:
    """Both writes meet the lock: each ask is written, or closed, by a retry of its own."""
    def busy(*_a: Any) -> bool:
        raise foreignhold.Busy("locked")

    async def run() -> None:
        case.monkeypatch.setattr(foreignsweep, "RETRY_SEC", 60)
        case.monkeypatch.setattr(foreignopenask, "asked", busy)
        case.monkeypatch.setattr(foreignopenask, "unreserve", busy)
        for slot in (1, 2):
            await foreignsweep.write_asked(case.g, case.held(), Sent(f"n1:x:{slot}", 0, slot))
            await foreignsweep.free_slot(case.g, case.held(), slot)
        assert len(case.g._timers) == 4
    case.waiting()
    asyncio.run(run())


# --- an answer of the owner that counts for nothing is in the log -------------------------------------------------

def _said(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m.split("counts for nothing: ")[1] for m in caplog.messages if f"{FIRST} counts for nothing: " in m]


def _entry(case: Case, **changes: Any) -> None:
    """The first ask out and written, its entry changed since."""
    case.waiting()
    sent = Sent(FIRST, 0, case.reserve(case.old), **foreignentry.as_read(case.old))
    foreignslot.slots.went_out(case.key, sent)
    case.write.set()
    assert foreignopenask.asked(case.key, sent)
    case.sent(FIRST)
    foreignhold.update(case.key, **changes)


@pytest.mark.parametrize(("changes", "why"), [
    ({"ask": SECOND}, "no entry names it"),
    ({"answer": foreignentry.NO}, "another answer came first"),
    ({"gone": True}, "its post is gone"),
    ({"at": int(time.time()) - foreignentry.HELD_SEC - 5}, "it lapsed"),
    ({"digest": "another"}, "its card shows the post in another state"),
    ({"by": "earlier", "digest": "another"}, "another process sent it"),
])
def test_an_owners_answer_that_counts_for_nothing_is_in_the_log(
        case: Case, caplog: pytest.LogCaptureFixture, changes: dict[str, Any], why: str) -> None:
    """The ask's id and the reason, nothing of the post's text and no name; another person's reaction says nothing."""
    caplog.set_level("INFO")
    _entry(case, **changes)
    asyncio.run(case.g.for_model(FIRST, "hu:someone", "two"))
    assert _said(caplog) == []
    asyncio.run(case.once(FIRST))
    assert _said(caplog) == [why] and case.delivered() == []
    assert case.old.message not in caplog.text and OWNER_ID not in caplog.text


def test_an_answer_a_newer_one_replaced_is_in_the_log(case: Case, caplog: pytest.LogCaptureFixture) -> None:
    """Each reason of the write itself: a newer answer in its place, an ask that is no longer the entry's."""
    caplog.set_level("INFO")
    _entry(case)

    def replaced(*_a: Any, **_kw: Any) -> None:
        case.g.answers[case.old.id] = None
    case.monkeypatch.setattr(foreignopenask, "answer_once", replaced)
    asyncio.run(case.once(FIRST))
    assert _said(caplog) == ["a newer answer took its place"]
    foreignhold.update(case.key, ask=SECOND)
    assert foreignopenask.uncounted(case.key, FIRST) == "it is not the entry's open ask"
    foreignhold.drop(case.key)
    assert foreignopenask.uncounted(case.key, FIRST) == "it is not the entry's open ask"


def test_a_yes_and_here_whose_newer_record_leaves_the_requester_out_is_in_the_log(
        case: Case, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    _entry(case)
    asyncio.run(case.once(FIRST, "one"))
    assert _said(caplog) == ["the newer record in force does not name the requester"] and not case.held().answer


def test_the_reason_never_waits_for_the_store(case: Case) -> None:
    def busy(*_a: Any) -> Any:
        raise foreignhold.Busy("not read")
    case.monkeypatch.setattr(foreignhold, "load", busy)
    assert foreignopenask.uncounted(case.key, FIRST) == "the store is not read"


# --- RT-6.65 (#1524): an owner's answer read back from the backlog for the ask of a held foreign request ------------

def test_an_answer_read_back_after_a_restart_releases_nothing_and_the_new_process_asks_again(
        case: Case) -> None:
    """RT-6.65 with RT-6.63 step 7 (#1524, the rule of #1707): the owner answered the old ask while no session ran,
    and a whole backlog holds that answer. The new process did not send that ask, so it closes it and asks anew; the
    old answer, read back, releases nothing; the answer to the new ask does."""
    mine = foreigngate.foreignask.owner(case.client)[0]
    assert mine  # the owner's answer would count, if any answer to that ask did

    async def backlog_answered(ask: str, counts: Callable[[str, str], bool]) -> bool:
        return counts(mine, "two")  # FIRST, "Once", in the backlog read back whole
    case.client.backlog_answered = backlog_answered  # type: ignore[attr-defined]  # offered, as #1553 first read it
    case.waiting()
    foreignhold.update(case.key, ask=FIRST, by="an earlier process", wants_ask=False, iat=NEWEST,
                       **foreignentry.as_read(case.old))
    case.sent(FIRST)
    case.asked.append(None)  # the old ask took the first id
    case.landed.set()

    async def run() -> None:
        await case.g.connected()  # the new process's start: the old ask closed, the post asked about anew
        assert case.held().ask == SECOND and (FIRST, "white_check_mark") in case.client.marked
        await case.once(FIRST)  # the old answer, read back
        await asyncio.sleep(0.05)
        assert case.delivered() == [] and not case.held().answer
        case.sent(SECOND)
        await case.once(SECOND)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert case.delivered() == [case.old.message]
