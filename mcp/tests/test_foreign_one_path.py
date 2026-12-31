"""RT-6.63 step 7: one path at a time judges and writes a post, and each post ends in one state. Two paths come upon
the same waiting post (its own timer, the sweep, a second arrival); the overlap is forced by holding one step of a
path back with an event, never by load or a fixed wait. The process, its inbox and the store are the real ones."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import gc
import threading
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import pytest
import test_foreign_unattested as unattested
from test_foreign_unattested import BOB, ME, STRANGER, TEXT, Process, _set
from test_natsbus import until

from choirbus import (a2a, asks, backlog, foreignanswer, foreignarrival, foreignentry, foreigngate, foreignhandover,
                      foreignhold, foreignjudge, foreignnames, foreignrecord, foreignrequests as fr, foreignsweep, foreignview, gate)
from choirbus.foreignarrival import LATER, _Verdict
from choirbus.foreignpost import UNREAD
from choirbus.model import FileInfo, Post
from choirbus.events import PostEvent
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

start, asked = unattested.start, unattested.asked  # the fixtures
FILE = "f" * 26
PATHS = [("timer", "sweep"), ("sweep", "timer"), ("live", "live")]
LANES = ["mention", "dm"]


class Stop:
    """The `nth` call of a step waits at `at` until `go`; then it runs, or raises `error` in its place."""

    def __init__(self, name: str, nth: int, error: BaseException | None) -> None:
        self.name, self.nth, self.error = name, nth, error
        self.at, self.go = asyncio.Event(), asyncio.Event()


class Steps:
    """The store's writes and the verdict, each counted by its name; some held back."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count: dict[str, int] = {}
        self.stops: list[Stop] = []
        self.verdicts: list[str] = []  # forced, in order; "" and past the end: the real one
        self.waiting = 0               # paths that wait for the one before them
        for module, name in ((foreigngate, "_off_loop"), (foreignsweep, "off_loop"), (foreignanswer, "off_loop")):
            monkeypatch.setattr(module, name, self._off(getattr(module, name)))
        real_verdict, real_turn = foreignjudge.verdict, getattr(foreignsweep, "turn", None)
        real_named = WebSocketInbox._for_named

        async def for_named(inbox: Any, event: Any) -> bool:
            await self._step("for_named")  # judged and written, not queued yet
            return await real_named(inbox, event)
        monkeypatch.setattr(WebSocketInbox, "_for_named", for_named)

        async def verdict(a: Any) -> _Verdict:
            n = self.count.get("verdict", 0)
            await self._step("verdict")
            v = await real_verdict(a)
            forced = self.verdicts[n] if n < len(self.verdicts) else ""
            return dataclasses.replace(v, got=forced) if forced else v

        async def turn(g: Any, event: Any) -> bool:
            assert real_turn is not None
            own = event.rejudged or g.flying(foreignentry.key(g.me, event.post.id), event)
            waits = event.post.id in g._acting and own  # one from the inbox's reader goes to its timer
            self.waiting += waits
            try:
                return bool(await real_turn(g, event))
            finally:
                self.waiting -= waits
        real_copy = foreignnames.copy_verdict

        async def copy_verdict(a: Any) -> _Verdict:
            await self._step("copy_verdict")
            return await real_copy(a)
        monkeypatch.setattr(foreignnames, "copy_verdict", copy_verdict)
        monkeypatch.setattr(foreignjudge, "verdict", verdict)
        if real_turn is not None:
            monkeypatch.setattr(foreignsweep, "turn", turn)

    def stop(self, name: str, nth: int = 1, error: BaseException | None = None) -> Stop:
        """The `nth` call from now on."""
        self.stops.append(Stop(name, self.count.get(name, 0) + nth, error))
        return self.stops[-1]

    async def _step(self, name: str) -> None:
        n = self.count[name] = self.count.get(name, 0) + 1
        for s in self.stops:
            if (s.name, s.nth) == (name, n):
                s.at.set()
                await s.go.wait()
                if s.error is not None:
                    raise s.error

    def _off(self, real: Any) -> Any:
        async def off(fn: Any, *a: Any, **k: Any) -> Any:
            await self._step(getattr(fn, "__name__", ""))
            return await real(fn, *a, **k)
        return off


class One:
    """One process and one post that waits to be judged; the setting is read only once `read` is called."""

    def __init__(self, p: Process, steps: Steps, asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
        self.p, self.steps, self.asked, self.mp = p, steps, asked, monkeypatch
        self.unread, self.post = True, ""
        self.queued: list[Any] = []
        self.memory: dict[str, Post] = {}
        self.tasks: list[asyncio.Task[Any]] = []
        real_current, real_put, real_known = foreignarrival.current, WebSocketInbox._queue_now, p.port.known_post

        async def current(*a: Any, **k: Any) -> foreignrecord.Setting:
            if self.unread:
                return foreignrecord.Setting(why="carrier unread", wait=True, home="home")
            return await real_current(*a, **k)

        def put(inbox: Any, event: Any) -> None:
            self.queued.append(event)
            real_put(inbox, event)
        monkeypatch.setattr(foreignarrival, "current", current)
        monkeypatch.setattr(WebSocketInbox, "_queue_now", put)
        monkeypatch.setattr(p.port, "known_post", lambda pid: self.memory.get(pid) or real_known(pid))

    @property
    def g(self) -> foreigngate.Gate:
        return self.p.inbox._foreign

    async def waits(self, lane: str) -> None:
        """A stranger's post with a file, kept as not judged yet; then the setting can be read."""
        self.post = await (self.p.dm if lane == "dm" else self.p.mention)(5, time.time())
        await until(lambda: self.entry() and self.entry().later, 10, "the post waits")
        await until(lambda: not self.g._acting, 10, "its first judgement is over")
        known = self.p.port.known_post(self.post)
        assert known is not None
        self.memory[self.post] = dataclasses.replace(known, files=(FileInfo(id=FILE),))
        foreignhold.update(self.key, **foreignentry.as_read(self.memory[self.post]))
        self.unread = False

    @property
    def key(self) -> str:
        return foreignentry.key(self.p.me, self.post)

    def entry(self) -> Any:
        return self.p.kept(self.post)

    def event(self, **kw: Any) -> ClassifiedEvent:
        return ClassifiedEvent(**({"kind": "dm" if "@dm" in self.post else "mention", "post": self.memory[self.post]} | kw))

    def path(self, name: str) -> Coroutine[Any, Any, Any]:
        if name == "sweep":
            return foreignsweep.sweep_once(self.g, False)
        if name == "timer":
            return self.g.safely(self.post, event=self.event(), channel_type=None)
        return self.p.inbox._classified(self.event(), None)

    def begin(self, name: str) -> asyncio.Task[Any]:
        self.tasks.append(asyncio.ensure_future(self.path(name)))
        return self.tasks[-1]

    def forget(self) -> None:
        """The post as one that never came before: two arrivals, neither of which finds it waiting."""
        foreignhold.drop(self.key)
        self.g._waiting.clear()
        self.cancel_timer()

    def cancel_timer(self) -> None:
        if (timer := self.g._timers.pop(self.post, None)) is not None:
            timer[1].cancel()

    async def overlap(self, first: str, second: str, at: Stop, *late: Stop) -> tuple[asyncio.Task[Any], asyncio.Task[Any]]:
        """`first` stands at `at` when `second` comes as far as it gets: it waits for the first, or stands at `late`."""
        if first == "live":
            self.forget()
        one = self.begin(first)
        await until(at.at.is_set, 10, f"the first path at {at.name}")
        two = self.begin(second)
        await until(lambda: two.done() or self.steps.waiting or any(s.at.is_set() for s in late), 10, "the second path")
        return one, two

    async def over(self, *, fire: bool = True) -> None:
        for stop in self.steps.stops:
            stop.go.set()
        await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 10)
        if fire:
            await self.fire()

    async def fire(self) -> None:
        """The timers of the post, and of the posts with no entry, run out now."""
        for key in (self.post, foreigngate._UNKEPT):
            if (timer := self.g._timers.get(key)) is not None:
                before, run = set(self.g._tasks), timer[1]._callback
                timer[1].cancel()
                run()
                await asyncio.wait_for(asyncio.gather(*(self.g._tasks - before), return_exceptions=True), 10)

    async def answer(self, emoji: str) -> None:
        assert self.asked
        await self.g.for_model(self.asked[-1], f"hu:{ME}", emoji)

    def states(self) -> list[str]:
        """What was put in the agent's queue for the post, in order."""
        return [_state(e) for e in self.queued if e.post.id == self.post]

    async def gets(self) -> list[str]:
        """What the agent collects."""
        got = []
        while events := await self.p.inbox.claim(timeout_sec=0.05):
            got += [_state(e) for e in events if e.post.id == self.post]
            await self.p.inbox.ack(events)
        await until(lambda: not any(not t.done() for t in self.g._tasks), 10, "the collection is written")
        return got

    def free(self) -> bool:
        """`get_file` gives the post's file and the listener wakes for it."""
        return not foreignview.file_held(FILE) and self.post not in gate.gated(self.p.me)


def _state(e: Any) -> str:
    assert not (e.held_back and TEXT in e.post.message)
    return "held back" if e.held_back else "request ok" if e.request_ok else "as today"


@pytest.fixture
async def one(start: Callable[[], Process], asked: list[str],  # noqa: F811
              monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[One]:
    p = start()
    await p.replayed(time.time())
    await _set()
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 1000.0)  # the test runs each path itself
    foreignview.reset()
    o = One(p, Steps(monkeypatch), asked, monkeypatch)
    await p.inbox.ensure_connected()
    await until(lambda: p.me in foreignsweep._SWEPT and p.me not in foreignsweep._SWEEPING, 10, "the first sweep")
    yield o
    for t in o.tasks:
        t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.gather(*o.tasks, return_exceptions=True)
    foreignview.reset()


@pytest.mark.parametrize("answer", ["", "two", "three"], ids=["unanswered", "once", "no"])
@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize(("first", "second"), PATHS)
async def test_two_paths_hold_a_post_once(one: One, first: str, second: str, lane: str, answer: str) -> None:
    await one.waits(lane)
    at, late = one.steps.stop("hold"), one.steps.stop("hold", 2)
    late.go.set()
    await one.overlap(first, second, at, late)
    await one.over()
    assert one.states() == ["held back"] and len(one.asked) == 1 and foreignview.file_held(FILE)
    if answer:
        await one.answer(answer)
    assert one.states() == ["held back"] + ["request ok"] * (answer == "two") and len(one.asked) == 1
    assert await one.gets() == ["request ok" if answer == "two" else "held back"]
    assert one.free() is (answer == "two")


@pytest.mark.parametrize("answer", ["two", "three"], ids=["once", "no"])
@pytest.mark.parametrize(("first", "second"), PATHS)
async def test_a_path_that_comes_after_the_answer_changes_nothing(one: One, first: str, second: str, answer: str) -> None:
    """The second path began before the first wrote, and gets on only once the owner's answer is carried out."""
    await one.waits("mention")
    at, late = one.steps.stop("hold"), one.steps.stop("hold", 2)
    done, second_one = await one.overlap(first, second, at, late)
    at.go.set()
    await asyncio.wait_for(done, 10)
    await one.answer(answer)
    before = await one.gets()
    await one.over()
    assert second_one.done() and before == ["request ok" if answer == "two" else "held back"]
    assert await one.gets() == [] and len(one.asked) == 1 and one.free() is (answer == "two")
    assert one.entry().answer == ("once" if answer == "two" else "no")


@pytest.mark.parametrize(("first", "second"), PATHS)
async def test_a_path_whose_verdict_came_before_the_other_s_end_acts_on_nothing(one: One, first: str, second: str) -> None:
    """Both began before either took the post; the second gets its verdict once the first is through."""
    await one.waits("mention")
    at, late = one.steps.stop("verdict"), one.steps.stop("verdict", 2)
    done, _ = await one.overlap(first, second, at, late)
    at.go.set()
    await asyncio.wait_for(done, 10)
    await one.over()
    assert one.states() == ["held back"] and len(one.asked) == 1


@pytest.mark.parametrize("got", [fr.OUTSIDE, fr.REQUEST_OK], ids=["a task", "a request ok"])
@pytest.mark.parametrize(("first", "second"), PATHS[:2])
async def test_a_post_let_through_comes_once(one: One, first: str, second: str, got: str) -> None:
    """A task by a mandate or a follow, or a person approved: once, and nobody is asked."""
    await one.waits("mention")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [got] * 4
    at, late = one.steps.stop("settle"), one.steps.stop("settle", 2)
    late.go.set()
    await one.overlap(first, second, at, late)
    await one.over()
    want = ["request ok" if got == fr.REQUEST_OK else "as today"]
    assert one.states() == want and await one.gets() == want and one.asked == [] and one.free()
    assert one.key not in foreignhold.load().held


@pytest.mark.parametrize("order", ["passes, then held", "held, then passes"])
@pytest.mark.parametrize(("first", "second"), PATHS[:2])
async def test_the_setting_changes_between_two_verdicts(one: One, first: str, second: str, order: str) -> None:
    """The post keeps the state the first path gave it."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: one of the two is it
    passes = order.startswith("passes")
    verdicts = [fr.REQUEST_OK, ""] if passes else ["", fr.REQUEST_OK]
    one.steps.verdicts = [""] * one.steps.count["verdict"] + verdicts
    names = ("settle", "hold") if passes else ("hold", "settle")
    at, late = one.steps.stop(names[0]), one.steps.stop(names[1])
    done, _ = await one.overlap(first, second, at, late)
    at.go.set()
    await asyncio.wait_for(done, 10)
    await one.over()
    assert one.states() == ["request ok" if passes else "held back"] and len(one.asked) == (not passes)
    if passes:
        assert await one.gets() == ["request ok"] and one.free() and one.entry() is None
        return
    await one.answer("two")
    assert await one.gets() == ["request ok"] and one.free()


@pytest.mark.parametrize("step", ["verdict", "hold"])
@pytest.mark.parametrize("ends", ["cancelled", "store locked", "an error"])
@pytest.mark.parametrize(("first", "second"), PATHS)
async def test_the_first_path_fails_and_the_second_judges_the_post(one: One, first: str, second: str, ends: str,
                                                                   step: str) -> None:
    await one.waits("mention")
    error = {"store locked": foreignhold.Busy("locked"), "an error": RuntimeError("no")}.get(ends)
    at = one.steps.stop(step, 1, error)
    done, _ = await one.overlap(first, second, at)
    if ends == "cancelled":
        done.cancel()
    await one.over()
    assert one.states() == ["held back"] and len(one.asked) == 1 and not one.entry().later
    await one.answer("two")
    assert await one.gets() == ["request ok"] and one.free()


@pytest.mark.parametrize("kept", [True, False], ids=["in the store", "displaced"])
@pytest.mark.parametrize("step", ["verdict", "hold"])
@pytest.mark.parametrize("ends", ["cancelled", "store locked", "an error"])
@pytest.mark.parametrize("path", ["timer", "sweep"])
async def test_a_path_that_fails_alone_leaves_the_post_to_the_timer(one: One, path: str, ends: str, step: str,
                                                                    kept: bool) -> None:
    """No other path is there: the post is looked at again by itself, also one the store's bound displaced."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: this path is all there is
    error = {"store locked": foreignhold.Busy("locked"), "an error": RuntimeError("no")}.get(ends)
    at = one.steps.stop(step, 1, error)
    done = one.begin(path)
    await until(at.at.is_set, 10, "the path at its step")
    if not kept:
        foreignhold.drop(one.key)
    one.mp.setattr(foreignsweep, "RETRY_SEC", 0.05)
    if ends == "cancelled":
        done.cancel()
    await one.over()
    await until(lambda: one.states() and one.asked, 10, "the post judged again")
    await until(lambda: not one.g._acting, 10, "it is through")
    assert one.states() == ["held back"] and len(one.asked) == 1


async def test_a_post_from_before_this_process_is_looked_at_again_too(one: One) -> None:
    """Only the store knows that it waits: a new process's consumer brings it, and its way is cut short."""
    await one.waits("mention")
    one.cancel_timer()
    one.g._waiting.clear()
    at = one.steps.stop("verdict")
    done = one.begin("live")
    await until(at.at.is_set, 10, "the path at its verdict")
    one.mp.setattr(foreignsweep, "RETRY_SEC", 0.05)
    done.cancel()
    await one.over()
    await until(lambda: one.states() and one.asked, 10, "the post judged again")
    assert one.states() == ["held back"] and len(one.asked) == 1


async def test_a_path_that_gives_up_waiting_ends_no_other_s_turn(one: One) -> None:
    """Two tries with one kept event: the turn is the first one's until it is through."""
    await one.waits("mention")
    at = one.steps.stop("hold")
    e = one.event()
    one.tasks += [asyncio.ensure_future(one.g.safely(one.post, event=e, channel_type=None)) for _ in range(2)]
    await until(lambda: at.at.is_set() and one.steps.waiting, 10, "one at its write, one waiting")
    one.tasks[1].cancel()
    await asyncio.wait([one.tasks[1]], timeout=10)
    assert one.post in one.g._acting and not one.tasks[0].done()
    await one.over()
    assert one.states() == ["held back"] and len(one.asked) == 1


async def test_both_paths_find_the_store_locked(one: One) -> None:
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it
    at, late = one.steps.stop("hold", 1, foreignhold.Busy("locked")), one.steps.stop("hold", 2, foreignhold.Busy("locked"))
    late.go.set()
    one.mp.setattr(foreignsweep, "RETRY_SEC", 1.0)
    await one.overlap("timer", "sweep", at, late)
    one.mp.setattr(foreignsweep, "RETRY_SEC", 0.05)
    await one.over()
    await until(lambda: one.states() and one.asked, 10, "the post judged again")
    assert one.states() == ["held back"] and len(one.asked) == 1


async def test_a_path_waits_for_the_other_no_longer_than_the_timer(one: One) -> None:
    """One that hangs keeps no other waiting; the post still ends in one state once it gets on."""
    await one.waits("mention")
    at = one.steps.stop("hold")
    done = one.begin("timer")
    await until(at.at.is_set, 10, "the first path at its write")
    one.mp.setattr(foreignsweep, "RETRY_SEC", 0.05)
    await asyncio.wait_for(foreignsweep.sweep_once(one.g, False), 10)
    assert not done.done() and one.states() == [] and one.post in one.g._timers
    await one.over()
    await until(lambda: one.asked and not one.g._acting, 10, "the first path is through")
    assert one.states() == ["held back"] and len(one.asked) == 1


# --- an edit is a post of its own -----------------------------------------------------------------------------------

async def _channel_post(one: One) -> None:
    """The waiting post as one that names nobody, its kind a channel post's."""
    await one.waits("mention")
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], message="nobody is named")
    foreignhold.update(one.key, kind="watched_channel", **foreignentry.as_read(one.memory[one.post]))
    one.p.inbox._addressed.discard(one.post)
    one.cancel_timer()


def _edit(one: One) -> Coroutine[Any, Any, None]:
    now = dataclasses.replace(one.memory[one.post], message=f"@{one.p.me} {TEXT} today", edit_at=int(time.time() * 1000) + 5)
    one.memory[one.post] = now
    return one.p.inbox._on_post(PostEvent(post=now, channel_type=None, edited=True))


@pytest.mark.parametrize("allowed", [True, False], ids=["a request ok", "a stranger"])
async def test_an_edit_while_the_post_is_let_through_is_judged_after_it(one: One, allowed: bool) -> None:
    """The edit names the agent. Held back, it is so once the agent has the post it was: the entry of a post handed
    on is replaced by no other path."""
    await _channel_post(one)
    old = one.event(kind="watched_channel")
    at = one.steps.stop("settle")
    one.steps.verdicts = [""] * (one.steps.count["verdict"] + 1) + [fr.REQUEST_OK] * allowed
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post, event=old, channel_type=None)))
    await until(at.at.is_set, 10, "the first path at its write")
    one.tasks.append(asyncio.ensure_future(_edit(one)))
    await until(lambda: one.tasks[-1].done() or one.steps.waiting, 10, "the edit")
    await one.over()
    if allowed:
        assert one.states() == ["as today", "request ok"] and one.queued[-1].kind == "mention"
        return
    assert one.states() == ["as today"] and one.asked == []
    assert [h.post for h in foreignhandover.out_for(one.p.me)] == [one.post]
    assert await one.gets() == ["as today"]
    await one.fire()
    assert await one.gets() == ["held back"] and len(one.asked) == 1 and one.entry().ask


async def test_an_edit_while_the_post_waits_on_is_what_is_judged_next(one: One) -> None:
    await _channel_post(one)
    old = one.event(kind="watched_channel")
    at = one.steps.stop("verdict")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER, LATER]
    one.mp.setattr(foreignsweep, "RETRY_SEC", 1.0)
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post, event=old, channel_type=None)))
    await until(at.at.is_set, 10, "the first path at its verdict")
    one.tasks.append(asyncio.ensure_future(_edit(one)))
    await until(lambda: one.tasks[-1].done() or one.steps.waiting, 10, "the edit")
    one.mp.setattr(foreignsweep, "RETRY_SEC", 0.05)
    await one.over()
    await until(lambda: one.states() and one.asked, 10, "the edit judged")
    assert one.states() == ["held back"] and one.queued[-1].kind == "mention" and len(one.asked) == 1


async def test_an_edit_that_waits_takes_the_place_of_the_text_before_it(one: One) -> None:
    """The edit had its turn and waits for a setting that is read: the older text's timer judges the post as it is."""
    await _channel_post(one)
    old = one.event(kind="watched_channel")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER] + [fr.REQUEST_OK] * 2
    await _edit(one)
    edit = one.event(edited=True)
    await one.g.safely(one.post, event=old, channel_type=None)
    await one.g.safely(one.post, event=edit, channel_type=None)  # its timer
    assert one.states() == ["request ok"] and one.queued[-1].post.message == one.memory[one.post].message


def _edited(one: One, **kw: Any) -> ClassifiedEvent:
    """The post edited; its edit's event."""
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], message=f"@{one.p.me} {TEXT} today", edit_at=5)
    return one.event(edited=True, **kw)


async def _idle(g: foreigngate.Gate) -> None:
    await until(lambda: all(t.done() for t in g._tasks), 10, "the gate's tasks are through")


def _texts(one: One) -> list[str]:
    return [e.post.message for e in one.queued if e.post.id == one.post and not e.held_back]


async def test_an_older_text_is_not_handed_on_once_its_edit_is_held(one: One) -> None:
    """The person is let through before the older text's timer runs out: the post comes as it is now, once."""
    await one.waits("mention")
    old = one.event()
    await one.p.inbox._classified(_edited(one), None)
    assert one.states() == ["held back"]
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    await one.g.safely(one.post, event=old, channel_type=None)  # its timer
    await one.over()
    assert _texts(one) == [one.memory[one.post].message] and await one.gets() == ["request ok"]


@pytest.mark.parametrize("way", ["its timer", "behind the edit"])
@pytest.mark.parametrize("got", [fr.REQUEST_OK, ""], ids=["let through", "held"])
async def test_an_older_text_with_no_entry_never_comes_after_its_edit(one: One, got: str, way: str) -> None:
    await one.waits("mention")
    foreignhold.drop(one.key)
    one.cancel_timer()
    position, mark = _pinned(one)
    old = one.event(mark=mark)
    one.g._pin(old)
    one.g._wait_unkept(old, None)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [got] + [fr.REQUEST_OK] * 3
    at = one.steps.stop("for_named")
    edit = asyncio.ensure_future(one.p.inbox._classified(_edited(one), None))
    one.tasks.append(edit)
    await until(at.at.is_set, 10, "the edit before the queue")
    if way == "behind the edit":  # its timer ran out while the edit had the turn
        await one.fire()
    await one.over()
    await one.fire()
    assert _texts(one) == [one.memory[one.post].message] * bool(got) and len(one.states()) == 1
    assert (position.passed == [mark]) is False and one.g._unkept == {}
    await one.gets()
    if not got:
        assert position.passed == [] and mark.held  # its ask is open
        await one.answer("three")
    assert position.passed == [mark] and one.g._pins == {}


async def test_an_older_text_does_not_end_the_wait_of_its_edit(one: One) -> None:
    """The edit waits with its entry displaced, and the older text arrives again."""
    await one.waits("mention")
    old = one.event()
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER] + [fr.REQUEST_OK] * 3
    await one.p.inbox._classified(_edited(one), None)
    foreignhold.drop(one.key)
    await one.p.inbox._classified(old, None)
    assert one.states() == [] and one.post in one.g._waiting
    await one.fire()
    await one.over()
    assert _texts(one) == [one.memory[one.post].message]


async def test_an_edit_whose_way_broke_off_is_judged_though_the_older_text_is_not(one: One) -> None:
    await one.waits("mention")
    old, (position, mark) = one.event(), _pinned(one)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    at = one.steps.stop("for_named", 1, RuntimeError("no"))
    task = asyncio.ensure_future(one.p.inbox._classified(_edited(one, mark=mark), None))
    one.tasks.append(task)
    await until(at.at.is_set, 10, "the edit before the queue")
    at.go.set()
    await asyncio.wait([task], timeout=10)
    await one.p.inbox._classified(old, None)
    assert one.states() == [] and mark.held and position.passed == []
    await one.fire()
    assert _texts(one) == [one.memory[one.post].message] and await one.gets() == ["request ok"]
    assert position.passed == [mark]


async def test_an_edit_while_the_held_text_is_judged_again_is_what_goes_on(one: One) -> None:
    """The person is let through by a verdict that began before the edit had its turn: the post comes as it is now."""
    await one.waits("mention")
    await one.path("timer")
    one.cancel_timer()
    position, mark = _pinned(one)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 3
    at = one.steps.stop("verdict")
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post)))
    await until(at.at.is_set, 10, "the held text at its verdict")
    await one.p.inbox._classified(_edited(one, mark=mark), None)
    await one.over(fire=False)
    assert _texts(one) == [] and mark.held and one.post in one.g._timers
    await one.fire()
    assert _texts(one) == [one.memory[one.post].message] and await one.gets() == ["request ok"]
    assert position.passed == [mark] and one.g._pins == {}


async def test_an_older_text_is_not_asked_about_once_its_edit_had_its_turn(one: One) -> None:
    """The held post waits for its ask, and the edit comes while the text before it is at its verdict."""
    await one.waits("mention")
    one.steps.stop("reserve_ask", 1, foreignhold.Busy("locked")).go.set()
    await one.path("timer")
    one.cancel_timer()
    assert one.asked == [] and one.entry().wants_ask
    at = one.steps.stop("verdict")
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post)))
    await until(at.at.is_set, 10, "the held text at its verdict")
    await one.p.inbox._classified(_edited(one), None)
    await one.over(fire=False)
    assert one.asked == []
    await one.fire()
    assert len(one.asked) == 1 and one.entry().digest == foreignentry.digest(one.memory[one.post])


@pytest.mark.parametrize("got", [fr.REQUEST_OK, ""], ids=["let through", "held"])
async def test_an_edit_while_the_held_text_goes_on_is_judged_after_it(one: One, got: str) -> None:
    await one.waits("mention")
    await one.path("timer")
    one.cancel_timer()
    before, (position, mark) = one.memory[one.post].message, _pinned(one)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 2 + [got] * 3
    at = one.steps.stop("settle")
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post)))
    await until(at.at.is_set, 10, "the held text at its mark")
    await one.p.inbox._classified(_edited(one, mark=mark), None)
    await one.over(fire=False)
    await _idle(one.g)
    assert _texts(one) == [before] + [one.memory[one.post].message] * bool(got) and position.passed == []
    if got:
        assert await one.gets() == ["request ok"] * 2
    else:
        assert mark.held and await one.gets() == ["request ok"]
        await until(lambda: one.entry() is None or one.entry().later, 10, "collected")
        await one.fire()
        assert await one.gets() == ["held back"]
        assert mark.held and one.entry().ask == one.asked[-1] and len(one.asked) == 2
        await one.answer("three")
    assert position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("ends", ["handed over", "store locked"])
async def test_an_edit_while_the_released_text_is_handed_over_is_held_after_it(one: One, ends: str) -> None:
    await one.waits("mention")
    await one.path("timer")
    one.cancel_timer()
    before, (position, mark) = one.memory[one.post].message, _pinned(one)
    at = one.steps.stop("take", 1, foreignhold.Busy("locked") if ends == "store locked" else None)
    one.tasks.append(asyncio.ensure_future(one.answer("two")))
    await until(at.at.is_set, 10, "the release at its write")
    await one.p.inbox._classified(_edited(one, mark=mark), None)
    await one.over(fire=False)
    handed = ends == "handed over"
    await until(lambda: len(one.asked) == 2 and one.entry().ask == one.asked[-1], 10, "asked about the text of now")
    await _idle(one.g)
    assert _texts(one) == [before] * handed and position.passed == []
    assert await one.gets() == ["request ok" if handed else "held back", "held back"] and foreignview.file_held(FILE) and mark.held
    await one.answer("two")
    assert await one.gets() == ["request ok"]
    assert _texts(one) == [before] * handed + [one.memory[one.post].message]
    assert position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("ends", ["once", "no", "let through"])
async def test_the_position_passes_an_edit_that_came_while_its_post_was_first_judged(one: One, ends: str) -> None:
    """RT-6.65: the edit waited behind the first judgement, which held the post: judged from its timer, its pin goes
    with the post, however that ends."""
    await one.waits("mention")
    position, mark = _pinned(one)
    at = one.steps.stop("hold")
    one.begin("timer")
    await until(at.at.is_set, 10, "the first judgement at its write")
    one.cancel_timer()
    await one.p.inbox._classified(_edited(one, mark=mark), None)
    await one.over(fire=False)
    await _idle(one.g)
    assert one.states() == ["held back"] and mark.held
    if ends == "let through":
        one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    await one.fire()  # the edit's timer
    await _idle(one.g)
    if ends != "let through":  # else the entry marked `out` brings the post back until the agent has it
        assert mark.held and position.passed == []
        await one.answer("two" if ends == "once" else "three")
        await _idle(one.g)
    if ends == "once":  # the text changed since the ask: asked about as it is now
        assert len(one.asked) == 2 and _texts(one) == []
        await one.answer("two")
    await one.gets()
    assert _texts(one) == [one.memory[one.post].message] * (ends != "no")
    assert position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("answered", ["before its timer", "after its timer"])
@pytest.mark.parametrize("answer", ["three", "two"])
async def test_an_answer_and_a_waiting_edit_end_the_position_in_either_order(one: One, answer: str, answered: str) -> None:
    """RT-6.65: "No" ends the wait of the post and of its edit; "Once" on the text before the edit asks about the edit,
    and the position waits for that answer."""
    await one.waits("mention")
    position, mark = _pinned(one)
    at = one.steps.stop("hold")
    one.begin("timer")
    await until(at.at.is_set, 10, "the first judgement at its write")
    one.cancel_timer()
    await one.p.inbox._classified(_edited(one, mark=mark), None)
    await one.over(fire=False)
    await _idle(one.g)
    if answered == "after its timer":
        await one.fire()
        await _idle(one.g)
    await one.answer(answer)
    await _idle(one.g)
    if answered == "before its timer":
        await one.fire()
        await _idle(one.g)
    if answer == "two":
        await one.gets()
        assert _texts(one) == [] and position.passed == [] and not one.entry().answer  # asked about as it is now
        await one.answer("three")
        await _idle(one.g)
    await one.gets()
    assert _texts(one) == [] and position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("ends", ["not read", "locked", "not there"])
async def test_a_released_post_keeps_the_position_until_it_is_queued(one: One, ends: str) -> None:
    """RT-6.65: an answer that releases the post hands it over only once it is read and taken from the store."""
    await one.waits("mention")
    await one.path("timer")
    await one.gets()
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))
    real, tries = foreigngate.original, []

    async def original(client: Any, held: Any) -> Any:
        tries.append(held.post)
        first = len(tries) == 1 and ends != "locked"
        return {"not read": UNREAD, "not there": None}[ends] if first else await real(client, held)
    one.mp.setattr(foreigngate, "original", original)
    if ends == "locked":
        one.steps.stop("take", 1, foreignhold.Busy("locked")).go.set()
    await one.answer("two")
    await _idle(one.g)
    assert _texts(one) == [] and position.passed == ([mark] if ends == "not there" else [])
    await one.fire()
    await one.path("sweep")
    await _idle(one.g)
    assert await one.gets() == ["request ok"] and position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("read", ["after the release", "before the release", "put back"])
async def test_the_position_waits_for_the_release_whenever_the_held_back_is_read(one: One, read: str) -> None:
    """RT-6.65: the post's `held_back` event and its `request_ok` share one pin: it goes with the later of the two."""
    await one.waits("mention")
    position, mark = _pinned(one)
    one.cancel_timer()
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post, event=one.event(mark=mark), channel_type=None)))
    await one.over(fire=False)
    await _idle(one.g)
    told = [e for e in one.queued if e.held_back]
    assert [e.mark is mark for e in told] == [True]
    taken = [] if read == "before the release" else await one.p.inbox.claim(timeout_sec=0.05)
    if read == "before the release":
        assert await one.gets() == ["held back"]
    await one.answer("two")
    await _idle(one.g)
    if read == "put back":
        one.p.inbox.nack(taken)
    elif taken:
        await one.p.inbox.ack(taken)
    assert position.passed == []
    assert await one.gets() == ["request ok"] and position.passed == [mark] and one.g._pins == {}


async def test_an_answer_goes_on_where_the_store_cannot_be_read_after_it(one: One) -> None:
    """RT-6.65: the "No" is written, then the store cannot be read: its ask is closed, the position goes a little later."""
    await one.waits("mention")
    await one.path("timer")
    await one.gets()
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))
    real, closed = foreigngate.Gate._let_go_answered, []

    def locked(_g: Any, _pid: str) -> None:
        raise foreignhold.Busy("locked")

    async def close(_client: Any, ask: str) -> None:
        closed.append(ask)
    one.mp.setattr(foreigngate.Gate, "_let_go_answered", locked)
    one.mp.setattr(foreignanswer, "_close", close)
    await one.answer("three")
    await _idle(one.g)
    assert len(closed) == 1 and mark.held and position.passed == []
    one.mp.setattr(foreigngate.Gate, "_let_go_answered", real)
    timer = one.g._timers[foreigngate._ANSWERED + one.post][1]
    timer._callback()
    timer.cancel()
    await _idle(one.g)
    assert position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("old", [False, True])
async def test_a_released_post_that_cannot_be_read_keeps_the_position_for_a_day(one: One, old: bool) -> None:
    await one.waits("mention")
    await one.path("timer")
    await one.gets()
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))

    async def unread(*_a: Any) -> Any:
        return UNREAD
    one.mp.setattr(foreigngate, "original", unread)
    await one.answer("two")
    await _idle(one.g)
    held = foreigngate._open_entry(one.g.me, one.post)
    assert held is not None and held.pending and mark.held
    if old:
        held = dataclasses.replace(held, at=held.at - int(foreignentry.HELD_SEC))
    await one.g.release(held)
    assert position.passed == ([mark] if old else []) and (one.g._pins == {}) == old
    now = foreigngate._open_entry(one.g.me, one.post)
    assert now is not None and now.pending  # it still comes, by its entry


async def test_what_this_process_handed_over_already_lets_the_position_go(one: One) -> None:
    await one.waits("mention")
    await one.path("timer")
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))
    held = foreigngate._open_entry(one.g.me, one.post)
    assert held is not None
    one.mp.setattr(foreignhandover, "handed_here", lambda _key: True)
    assert not await one.g.release(held) and position.passed == [mark]


async def test_an_edit_judged_with_its_post_takes_its_own_pin_along(one: One) -> None:
    await one.waits("mention")
    await one.path("timer")
    position, mark = _pinned(one)
    edit = _edited(one, mark=mark)
    one.g.behind(edit, None)
    one.cancel_timer()
    one.mp.setattr(foreignsweep, "newer", lambda *_a: False)
    assert await foreignsweep.recall(one.g, one.post, None, None) is None and position.passed == []
    assert await foreignsweep.recall(one.g, one.post, edit, None) is None and position.passed == [mark]


async def test_whether_it_is_answered_is_read_again_a_few_times_only(one: One) -> None:
    def locked(_g: Any, _pid: str) -> None:
        raise foreignhold.Busy("locked")
    one.mp.setattr(foreigngate.Gate, "_let_go_answered", locked)
    one.g.answered(one.post)
    key, runs = foreigngate._ANSWERED + one.post, 0
    while key in one.g._timers and runs < 9:
        timer, runs = one.g._timers[key][1], runs + 1
        timer._callback()
        timer.cancel()
        await _idle(one.g)
    assert runs == foreigngate.SWEEP_TRIES - 1


async def test_an_older_edit_takes_no_newer_ones_place_after_the_flight(one: One) -> None:
    await one.waits("mention")
    older = _edited(one)
    now = one.memory[one.post]
    one.memory[one.post] = dataclasses.replace(now, message=f"{now.message} at noon", edit_at=9)
    newer = one.event(edited=True)
    one.g.behind_flight(newer, None)
    one.g.behind_flight(older, None)
    assert one.g._behind[one.post][0] is newer


async def test_a_released_post_the_queue_did_not_take_keeps_the_position(one: One) -> None:
    await one.waits("mention")
    await one.path("timer")
    await one.gets()
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))
    real, tries = WebSocketInbox._put, []

    async def put(inbox: Any, event: Any) -> None:
        tries.append(event)
        if len(tries) == 1:
            raise RuntimeError("no")
        await real(inbox, event)
    one.mp.setattr(WebSocketInbox, "_put", put)
    with contextlib.suppress(RuntimeError):
        await one.answer("two")
    await _idle(one.g)
    assert _texts(one) == [] and mark.held and position.passed == []
    await one.path("sweep")
    await _idle(one.g)
    assert await one.gets() == ["request ok"] and position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("before", ["not judged", "answered no"])
async def test_an_edit_the_store_could_not_be_read_for_is_judged_by_itself_later(one: One, before: str) -> None:
    """Its timer runs while the store cannot be read: the next try still has the edit, its text and its pin."""
    await one.waits("mention")
    if before == "answered no":
        await one.path("timer")
        await one.answer("three")
        await one.gets()
    position, mark = _pinned(one)
    one.g.behind(_edited(one, mark=mark), None)
    real, tries = foreignhold.held_for, []

    def held_for(*a: Any) -> Any:
        tries.append(1)
        if len(tries) == 1:
            raise foreignhold.Busy("locked")
        return real(*a)
    one.mp.setattr(foreignhold, "held_for", held_for)
    await one.fire()
    assert mark.held and one.post in one.g._timers
    await one.fire()
    await _idle(one.g)
    if before == "answered no":
        await one.gets()
        assert _texts(one) == [] and position.passed == [mark] and one.g._pins == {}
        return
    assert one.states() == ["held back"] and one.entry().digest == foreignentry.digest(one.memory[one.post])
    await one.answer("three")
    await one.gets()
    assert position.passed == [mark] and one.g._pins == {}


async def test_the_newest_edit_is_judged_after_the_flight(one: One) -> None:
    """An edit waits for a text on its way to the agent, a newer one comes while another path has the post: the end of
    that way takes the newer one's timer, so it judges the newer one."""
    await one.waits("mention")
    one.g.behind_flight(_edited(one), None)
    now = one.memory[one.post]
    one.memory[one.post] = dataclasses.replace(now, message=f"{now.message} at noon", edit_at=9)
    one.g.behind(one.event(edited=True), None)
    one.g.landed(one.post)
    await _idle(one.g)
    assert one.states() == ["held back"] and one.entry().digest == foreignentry.digest(one.memory[one.post])


async def test_an_older_edit_leaves_the_pin_of_one_that_still_waits(one: One) -> None:
    await one.waits("mention")
    position, mark = _pinned(one)
    newer = backlog.Pin(position, "home", 6)  # type: ignore[arg-type]
    older = _edited(one, mark=mark)
    one.g.behind(older, None)
    one.g.behind(one.event(edited=True, mark=newer), None)
    one.g._edits_turn(older)
    one.g.let_go(one.post)
    assert position.passed == [mark] and newer.held


@pytest.mark.parametrize("ends", ["held", "a task", "a task at once"])
async def test_the_pin_of_an_older_edit_goes_with_the_newer_one(one: One, ends: str) -> None:
    """RT-6.65: the older edit arrives while the newer one has the turn: it is judged no more, and its pin follows
    the post as it is now."""
    await one.waits("mention")
    one.cancel_timer()
    position, mark = _pinned(one)
    older = _edited(one, mark=mark)
    now = one.memory[one.post]
    one.memory[one.post] = dataclasses.replace(now, message=f"{now.message} at noon", edit_at=9)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + ["" if ends == "held" else fr.OUTSIDE] * 4
    if ends == "a task at once":
        one.forget()  # no entry was ever kept of it
    at = one.steps.stop("for_named")
    one.tasks.append(asyncio.ensure_future(one.p.inbox._classified(one.event(edited=True), None)))
    await until(at.at.is_set, 10, "the newer edit before the queue")
    await one.p.inbox._classified(older, None)
    await one.over()
    await _idle(one.g)
    if ends == "held":
        assert mark.held and position.passed == []
        await one.answer("three")
    await one.gets()
    assert len(one.states()) == 1 and position.passed == [mark] and one.g._pins == {}


@pytest.mark.parametrize("entry", ["gone", "answered no"])
async def test_an_edit_that_still_waits_keeps_the_position(one: One, entry: str) -> None:
    """RT-6.65: a sweep comes to the post without its event and finds nothing to do: the edit is judged from a timer
    of its own, so its pin stays."""
    await one.waits("mention")
    position, mark = _pinned(one)
    one.g.behind(_edited(one, mark=mark), None)
    if entry == "gone":
        foreignhold.drop(one.key)
    else:
        foreignhold.update(one.key, later=False, answer="no")
    one.g._waiting.clear()
    await asyncio.wait_for(one.g.safely(one.post), 10)
    assert mark.held and position.passed == [] and one.post in one.g._timers


async def test_a_held_post_is_never_lost_silently_when_its_entry_is_gone_and_its_timer_has_no_event(one: One) -> None:
    """RT-6.65 step 7: the store drops the entry of a held post (its bound), and a timer judges the post again
    without its event: nothing waits for it here, yet its pin stays, so a restart reads it back."""
    await one.waits("mention")
    one.cancel_timer()
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))
    foreignhold.drop(one.key)  # as the store's bound does
    one.g._waiting.clear()
    await asyncio.wait_for(one.g.safely(one.post), 10)
    assert mark.held and position.passed == []


async def test_a_held_post_is_never_lost_silently_when_an_older_edit_comes_after_the_newer_one(one: One) -> None:
    """RT-6.65 step 7: a newer edit is held and its entry dropped; the older edit's timer finds it had its turn:
    the pins up to the older edit go, the newer edit's stays."""
    await one.waits("mention")
    one.cancel_timer()
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))
    older = _edited(one, mark=backlog.Pin(position, "home", 6))  # type: ignore[arg-type]
    one.g.behind(older, None)
    one.cancel_timer()
    now = one.memory[one.post]
    one.memory[one.post] = dataclasses.replace(now, message=f"{now.message} at noon", edit_at=9)
    newer = one.event(edited=True, mark=backlog.Pin(position, "home", 7))  # type: ignore[arg-type]
    one.steps.verdicts = [""] * (one.steps.count["verdict"] + 4)
    await one.p.inbox._classified(newer, None)
    await _idle(one.g)
    one.cancel_timer()
    assert newer.mark.held and position.passed == []
    foreignhold.drop(one.key)  # as the store's bound does
    one.g._waiting.clear()
    await asyncio.wait_for(one.g.safely(one.post, event=older, channel_type=None), 10)
    assert newer.mark.held and newer.mark not in position.passed and {mark, older.mark} <= set(position.passed)


async def _a_newer_edit_held_after_the_hand_on(one: One) -> tuple[Any, Any, Any]:
    """The post is handed on as a task and collected; a newer edit is held with a pin of its own; the store's bound
    drops its entry."""
    await one.waits("mention")
    one.cancel_timer()
    position, _ = _pinned(one)
    n = one.steps.count.get("verdict", 0)
    one.steps.verdicts = [""] * n + [fr.OUTSIDE]
    await one.path("timer")
    await _idle(one.g)
    assert await one.gets() == ["as today"], one.states()
    assert foreignhandover.settled_here(one.key) and one.entry() is None
    older = _edited(one, mark=backlog.Pin(position, "home", 6))  # type: ignore[arg-type]
    now = one.memory[one.post]
    one.memory[one.post] = dataclasses.replace(now, message=f"{now.message} at noon", edit_at=9)
    newer = one.event(edited=True, mark=backlog.Pin(position, "home", 7))  # type: ignore[arg-type]
    one.steps.verdicts = [""] * (one.steps.count["verdict"] + 9)
    await one.p.inbox._classified(newer, None)
    await _idle(one.g)
    one.cancel_timer()
    assert newer.mark.held and newer.mark not in position.passed and one.entry() is not None
    foreignhold.drop(one.key)  # as the store's bound does
    one.g._waiting.clear()
    return position, older, newer


@pytest.mark.parametrize("timer", ["without its event", "of an older edit"])
async def test_a_held_post_is_never_lost_silently_when_it_was_handed_on_before(one: One, timer: str) -> None:
    """RT-6.65 step 7: the post was handed on before; a newer edit is held, and the store's bound drops its entry. A
    timer without its event, or that of an older edit, lets the newer edit's pin stay."""
    position, older, newer = await _a_newer_edit_held_after_the_hand_on(one)
    kw = {"event": older, "channel_type": None} if timer == "of an older edit" else {}
    await asyncio.wait_for(one.g.safely(one.post, **kw), 10)
    assert newer.mark.held and newer.mark not in position.passed


async def test_a_new_process_tells_once_that_a_post_is_held_back(one: One) -> None:
    """The kept entry says that the post is held; a replay in the same process tells the agent no second time."""
    await one.waits("mention")
    await one.path("timer")
    one.cancel_timer()
    assert await one.gets() == ["held back"]
    one.g._last.clear()  # as a new process, which has told nothing yet
    for _ in range(3):
        await one.path("live")
    assert await one.gets() == ["held back"] and len(one.asked) == 1


async def test_an_edit_the_agent_has_already_comes_no_second_time(one: One) -> None:
    """The sweep read the post after the edit and handed it on; then the edit's own event arrives."""
    await _channel_post(one)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    edit = _edit(one)  # the post reads so from now
    await one.path("sweep")
    await edit
    assert one.states() == ["request ok"] and one.queued[-1].kind == "mention"


async def test_an_edit_lets_the_hand_on_under_way_go_first(one: One) -> None:
    await _channel_post(one)
    held, other = _out(one), one.event(kind="watched_channel")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    one.g.fly(held.key, other)
    await _edit(one)
    assert one.states() == [] and one.post in one.g._timers
    await one.p.inbox._classified(other, None)
    await one.g.safely(one.post, event=one.event(edited=True), channel_type=None)  # its timer
    assert one.states() == ["request ok"] * 2 and [e.post.message == one.memory[one.post].message for e in one.queued
                                                   if e.post.id == one.post] == [False, True]


async def test_the_text_before_an_edit_takes_no_place_of_it_among_the_posts_not_kept(one: One) -> None:
    await _channel_post(one)
    old, edit = one.event(), one.event(edited=True)
    one.g._wait_unkept(edit, None)
    one.g._wait_unkept(old, None)
    assert one.g._unkept[one.post][0] is edit


async def test_an_edit_while_the_post_is_held_is_asked_about_as_it_is_then(one: One) -> None:
    """The first path holds the text it read; a "Once" releases only what its ask showed."""
    await one.waits("mention")
    one.p.inbox._addressed.discard(one.post)
    at = one.steps.stop("hold")
    done = one.begin("timer")
    await until(at.at.is_set, 10, "the first path at its write")
    one.tasks.append(asyncio.ensure_future(_edit(one)))
    await until(lambda: one.tasks[-1].done() or one.steps.waiting, 10, "the edit")
    await one.over()
    assert done.done() and "request ok" not in one.states() and len(one.asked) == 1
    await one.answer("two")
    await until(lambda: len(one.asked) == 2, 10, "asked about the edited post")
    assert "request ok" not in one.states()
    await one.answer("two")
    assert await one.gets() == ["request ok"] and one.free()


async def test_a_released_post_edited_and_let_through_meanwhile_waits_for_nobody(one: One) -> None:
    """Asking anew about the edit judges the post again and hands it on, on the way of the arrival itself."""
    await one.waits("mention")
    await one.path("timer")
    foreignhold.update(one.key, answer=foreignentry.ONCE, pending=True)
    one.p.inbox._addressed.discard(one.post)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    await asyncio.wait_for(_edit(one), 10)
    await until(lambda: all(t.done() for t in one.g._tasks), 10, "asked anew")
    assert await one.gets() == ["request ok"] and one.free()


# --- processes, the store, the people position -----------------------------------------------------------------------

@pytest.mark.parametrize("when", ["before the write", "before the agent collects"])
async def test_a_restart_in_the_middle(one: One, start: Callable[[], Process], when: str) -> None:  # noqa: F811
    """The next process judges the post, or tells of it once more and asks anew, once."""
    await one.waits("mention")
    raw = (await foreignarrival.current()).record
    at = one.steps.stop("hold")
    done, second = await one.overlap("timer", "sweep", at)
    if when == "before the write":
        done.cancel()
        second.cancel()
    await one.over(fire=False)
    asked_before, at_ms = len(one.asked), one.memory[one.post].create_at
    assert asked_before == (when != "before the write") and len(one.states()) == asked_before
    await one.p.end()
    one.queued.clear()
    one.p, one.memory = start(), {}
    await one.p.replayed(time.time(), raw)
    await one.p.inbox.ensure_connected()
    assert await one.p.mention(5, at_ms / 1000) == one.post
    await until(lambda: one.entry() and one.entry().ask not in ("", foreignentry.RESERVED) and
                one.entry().by == foreignentry.this_process(), 10, "asked by the new process")
    await until(lambda: one.states() and not one.g._acting, 10, "the agent is told")
    assert one.states() == ["held back"] and len(one.asked) == asked_before + 1


async def test_a_post_another_process_held_is_told_here_too(one: One) -> None:
    """Only this process's own hold is told already: the other's agent session has an inbox of its own."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: this path is it
    at = one.steps.stop("verdict")
    done = one.begin("timer")
    await until(at.at.is_set, 10, "the path at its verdict")
    other = dataclasses.replace(one.entry(), later=False, source=fr.AGENT, who=STRANGER, anchor=BOB, home="home",
                                ask="n1:home:700", by="another")
    foreignhold._change(lambda s: s.held.__setitem__(one.key, other))
    await one.over()
    assert done.done() and one.states() == ["held back"] and one.asked == [] and one.entry().ask == "n1:home:700"


def _out(one: One) -> Any:
    held = dataclasses.replace(one.entry(), later=False, out=True)
    foreignhold._change(lambda s: s.held.__setitem__(one.key, held))
    return held


async def test_only_its_own_hand_on_holds_a_post_handed_on_again(one: One) -> None:
    await one.waits("mention")
    held = dataclasses.replace(one.entry(), later=False)
    out = _out(one)
    assert foreignhold.hold(held) is False and foreignhold.load().held[one.key] == out
    assert foreignhold.hold(held, handed_on=True) is True and not one.entry().out


async def test_a_hand_on_judged_anew_is_held_again(one: One) -> None:
    """The post was handed on by an ended process and the setting changed since: held, asked about, told once."""
    await one.waits("mention")
    _out(one)
    one.cancel_timer()
    await foreignsweep.sweep_once(one.g, False)
    assert one.states() == ["held back"] and len(one.asked) == 1 and not one.entry().out


class _Position:
    def __init__(self) -> None:
        self.passed: list[Any] = []

    def _unpin(self, pin: Any) -> None:
        if pin not in self.passed:
            self.passed.append(pin)


async def test_the_people_position_waits_for_the_ask_whichever_path_held_the_post(one: One) -> None:
    """RT-6.65: the path that brings the mark comes second; the position passes the post only once it is answered."""
    await one.waits("mention")
    position = _Position()
    mark = backlog.Pin(position, "home", 5)  # type: ignore[arg-type]
    at, late = one.steps.stop("hold"), one.steps.stop("hold", 2)
    late.go.set()
    one.begin("sweep")
    await until(at.at.is_set, 10, "the first path at its write")
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post, event=one.event(mark=mark), channel_type=None)))
    await until(lambda: late.at.is_set() or one.steps.waiting, 10, "the second path")
    await one.over()
    assert mark.held and position.passed == []
    await one.answer("three")
    assert position.passed == [mark]


async def test_a_mark_goes_with_the_post_another_path_let_through(one: One) -> None:
    """RT-6.65: the post waited with its mark, and the sweep, which has none, hands it on: the position passes it
    once the agent has it."""
    await one.waits("mention")
    position = _Position()
    mark = backlog.Pin(position, "home", 5)  # type: ignore[arg-type]
    one.g._pin(one.event(mark=mark))
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK]
    await one.path("sweep")
    assert one.states() == ["request ok"] and position.passed == []
    assert await one.gets() == ["request ok"] and position.passed == [mark]


# --- the turn lasts to the end of the way ---------------------------------------------------------------------------

@pytest.mark.parametrize("then", [fr.REQUEST_OK, fr.OUTSIDE, ""], ids=["a request ok", "a task", "held"])
@pytest.mark.parametrize("got", [fr.REQUEST_OK, fr.OUTSIDE], ids=["request ok first", "a task first"])
@pytest.mark.parametrize(("first", "second"), PATHS[:2])
async def test_a_displaced_post_let_through_is_the_first_path_s_to_the_end(one: One, first: str, second: str, got: str,
                                                                           then: str) -> None:
    """The store's bound drops the entry during the verdict; the second path has it from its own read before."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it, or none
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [got] + [then] * 3
    judged, on_its_way = one.steps.stop("verdict"), one.steps.stop("for_named")
    late = one.steps.stop("for_named", 2)
    late.go.set()
    one.begin(first)
    await until(judged.at.is_set, 10, "the first path at its verdict")
    two = one.begin(second)
    await until(lambda: one.steps.waiting, 10, "the second path waits")
    foreignhold.drop(one.key)
    judged.go.set()
    await until(on_its_way.at.is_set, 10, "the first path before the queue")
    await until(lambda: two.done() or one.steps.waiting or late.at.is_set(), 10, "the second path")
    await one.over()
    want = ["request ok" if got == fr.REQUEST_OK else "as today"]
    assert one.states() == want and await one.gets() == want and one.asked == [] and one.free()


async def test_an_edit_waits_for_the_path_before_it_outside_the_inbox_s_reader(one: One) -> None:
    """The reader brings the next event at once; the edit is judged from its timer."""
    await _channel_post(one)
    at = one.steps.stop("verdict")
    one.begin("sweep")
    await until(at.at.is_set, 10, "the first path at its verdict")
    await asyncio.wait_for(_edit(one), 10)
    assert one.states() == [] and one.post in one.g._timers
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 2
    await one.over()
    assert "request ok" in one.states() and one.queued[-1].kind == "mention"


# --- a post with no entry -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("overlap", [True, False], ids=["at once", "one after the other"])
@pytest.mark.parametrize("got", [fr.REQUEST_OK, fr.OUTSIDE, ""], ids=["a request ok", "a task", "held"])
async def test_a_post_with_no_entry_judged_twice_comes_once(one: One, got: str, overlap: bool) -> None:
    await one.waits("mention")
    foreignhold.drop(one.key)
    one.cancel_timer()
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [got] * 4
    at = one.steps.stop("for_named")
    one.tasks.append(asyncio.ensure_future(one.g._judge_again(one.event(), None)))
    await until(at.at.is_set, 10, "the first before the queue")
    if not overlap:
        at.go.set()
        await one.tasks[0]
        one.g._waiting.pop(one.post, None)
    one.tasks.append(asyncio.ensure_future(one.g._judge_again(one.event(), None)))
    await until(lambda: one.tasks[1].done() or one.steps.waiting or one.post in one.g._acting, 10, "the second")
    await one.over()
    want = {fr.REQUEST_OK: "request ok", fr.OUTSIDE: "as today", "": "held back"}[got]
    assert one.states() == [want] and len(one.asked) == (not got)


@pytest.mark.parametrize("got", [fr.REQUEST_OK, fr.OUTSIDE], ids=["a request ok", "a task"])
async def test_a_path_that_cannot_read_the_thread_puts_no_post_back_that_went_on(one: One, got: str) -> None:
    await one.waits("mention")
    foreignhold.drop(one.key)
    one.cancel_timer()
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [got] * 4
    real, reads = WebSocketInbox._in_own_thread, [0]

    async def in_own_thread(inbox: Any, *a: Any, **k: Any) -> Any:
        if k:  # the gate's read
            reads[0] += 1
            if reads[0] > 1:
                raise RuntimeError("the thread is not read")
        return await real(inbox, *a, **k)
    one.mp.setattr(WebSocketInbox, "_in_own_thread", in_own_thread)
    at = one.steps.stop("for_named")
    one.tasks.append(asyncio.ensure_future(one.g._judge_again(one.event(), None)))
    await until(at.at.is_set, 10, "the first before the queue")
    one.tasks.append(asyncio.ensure_future(one.g._judge_again(one.event(), None)))
    await until(lambda: one.tasks[1].done() or one.steps.waiting or one.post in one.g._acting, 10, "the second")
    await one.over()
    reads[0] = -10
    await one.fire()
    assert one.states() == ["request ok" if got == fr.REQUEST_OK else "as today"]
    assert one.post not in one.g._waiting and one.entry() is None


async def test_a_post_told_before_whose_entry_is_gone_is_told_no_second_time(one: One) -> None:
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it
    await one.path("timer")
    foreignhold.drop(one.key)
    await one.path("live")
    await one.over()
    assert one.states() == ["held back"] and len(one.asked) == 1


async def test_a_released_post_read_anew_with_another_text_is_held_again(one: One) -> None:
    """After a reconnect the backfill reads it, with no edit event: told and released was the text before."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it
    await one.path("timer")
    await one.answer("two")
    assert await one.gets() == ["request ok"]
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], message=f"@{one.p.me} {TEXT} today", edit_at=5)
    await one.path("live")
    await until(lambda: len(one.asked) == 2, 10, "asked about the text of now")
    assert await one.gets() == ["held back"]


async def test_a_text_told_before_and_waiting_anew_is_judged(one: One) -> None:
    """Told once, then its entry waits to be judged again: a verdict is owed."""
    await one.waits("mention")
    await one.path("timer")
    foreignhold._change(lambda s: s.held.__setitem__(one.key, dataclasses.replace(one.entry(), later=True, ask="")))
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 2
    await one.path("sweep")
    assert one.states() == ["held back", "request ok"] and await one.gets() != []


async def test_an_edit_of_a_post_told_before_is_judged_from_its_timer_too(one: One) -> None:
    """The agent was told of the text before; its entry is gone, and the edit waits for a setting that is read."""
    await one.waits("mention")
    await one.path("timer")
    one.cancel_timer()
    foreignhold.drop(one.key)
    one.p.inbox._addressed.discard(one.post)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER, fr.REQUEST_OK]
    await _edit(one)
    assert one.states() == ["held back"] and one.entry().later
    await one.fire()
    assert one.states() == ["held back", "request ok"]


async def test_the_people_position_waits_for_an_edit_while_the_text_before_it_goes_on(one: One) -> None:
    """RT-6.65: the path before the edit is through and the agent has that text; the edit still waits for its timer."""
    await _channel_post(one)
    position, mark = _pinned(one)
    at = one.steps.stop("for_named")
    one.begin("sweep")
    await until(at.at.is_set, 10, "the first path before the queue")
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], message=f"@{one.p.me} {TEXT} today", edit_at=5)
    await asyncio.wait_for(one.p.inbox._classified(one.event(kind="mention", edited=True, mark=mark), None), 10)
    await one.over(fire=False)
    assert await one.gets() == ["as today"] and mark.held and position.passed == []
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 2
    await one.fire()
    assert await one.gets() == ["request ok"] and position.passed == [mark] and one.g._pins == {}


async def test_an_edit_that_waited_while_the_post_was_released_is_asked_about(one: One) -> None:
    """"Once" released the text before; the edit came while the path that asked was still on its way."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it
    one.p.inbox._addressed.discard(one.post)
    at = one.steps.stop("for_named")
    one.begin("timer")
    await until(at.at.is_set, 10, "the first path before the queue")
    await one.answer("two")
    assert await one.gets() == ["request ok"]
    await asyncio.wait_for(_edit(one), 10)
    await one.over()
    await until(lambda: len(one.asked) == 2, 10, "asked about the edit")
    assert await one.gets() == ["held back"]


async def _released_and_edited(one: One) -> None:
    """The agent has the released post; then its text changes, and the arrival is to ask about it anew."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it
    await one.path("timer")
    await one.answer("two")
    assert await one.gets() == ["request ok"]
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], message=f"@{one.p.me} {TEXT} today", edit_at=5)


async def _timer(one: One, key: str, g: foreigngate.Gate | None = None) -> None:
    """The timer `key` of the gate (the one that runs) runs out now."""
    g = g or one.g
    before, (_, handle) = set(g._tasks), g._timers[key]
    run = handle._callback
    handle.cancel()
    run()
    await asyncio.wait_for(asyncio.gather(*(g._tasks - before)), 10)


@pytest.mark.parametrize("error", [RuntimeError("no"), foreignhold.Busy("locked")], ids=["error", "locked"])
async def test_asking_anew_is_tried_until_the_old_ask_is_off_the_entry(one: One, error: Exception) -> None:
    """Answered and handed over, the entry has no other work left: nothing else would ask about the text of now."""
    await _released_and_edited(one)
    for nth in (1, 2):
        one.steps.stop("clear_ask", nth, error).go.set()
    await one.path("live")
    await until(lambda: one.steps.count.get("clear_ask") == 1 and not one.g._tasks, 10, "the first try")
    await _timer(one, foreigngate._ANEW + one.post)
    assert len(one.asked) == 1 and await one.gets() == ["held back"]
    await _timer(one, foreigngate._ANEW + one.post)
    assert len(one.asked) == 2 and one.entry().ask == one.asked[-1] and not one.entry().answer
    assert foreigngate._ANEW + one.post not in one.g._timers


async def test_asking_anew_waits_longer_after_each_error_but_a_locked_store(
        one: One, caplog: pytest.LogCaptureFixture) -> None:
    """At most a minute; the first error is a warning, with the text of a store's error only."""
    await _released_and_edited(one)
    one.mp.setattr(foreignsweep, "RETRY_SEC", 30.0)
    errors = [OSError(5, "not unlocked", "/store"), foreignhold.Busy("locked"), KeyError(TEXT), KeyError(TEXT)]
    for nth, error in enumerate(errors, 1):
        one.steps.stop("clear_ask", nth, error).go.set()
    waits: list[float] = []
    real, key = foreigngate.Gate.once_in, foreigngate._ANEW + one.post

    def once_in(g: Any, name: str, sec: float, job: Any, **kw: Any) -> None:
        if name == key:
            waits.append(sec)
        real(g, name, sec, job, **kw)
    one.mp.setattr(foreigngate.Gate, "once_in", once_in)
    with caplog.at_level("INFO", "choirbus"):
        await one.path("live")
        await until(lambda: key in one.g._timers, 10, "the first try")
        for _ in errors:
            await _timer(one, key)
    assert waits == [30.0, 30.0, 60.0, 60.0] and len(one.asked) == 2
    lines = [r for r in caplog.records if "not asked about anew" in r.message]
    assert [r.levelname for r in lines] == ["WARNING", "INFO", "INFO", "INFO"]
    assert "/store" in lines[0].message and TEXT not in caplog.text and "KeyError" in lines[2].message


async def test_an_old_ask_that_cannot_be_closed_keeps_no_new_one_from_going_out(one: One) -> None:
    await _released_and_edited(one)

    async def fails(*a: Any) -> str:
        raise RuntimeError("no")
    one.mp.setattr(foreignsweep, "close_ask", fails)
    await one.path("live")
    await until(lambda: len(one.asked) == 2, 10, "asked about the text of now")
    assert await one.gets() == ["held back"] and one.entry().ask == one.asked[-1]


# --- an approval after an edit counts for the edited text -----------------------------------------------------------

async def _asked_about_the_edit(one: One) -> ClassifiedEvent:
    """The agent has the released text, the owner is asked about the edited one; the arrival of the text before."""
    await _released_and_edited(one)
    (before,) = [e for e in one.queued if e.request_ok]
    await one.path("live")
    await until(lambda: len(one.asked) == 2 and one.entry().ask == one.asked[-1], 10, "asked about the edit")
    assert await one.gets() == ["held back"] and not one.free()
    return ClassifiedEvent(kind="mention", post=before.post)


async def _everything_again(one: One, before: ClassifiedEvent) -> None:
    """The posts read again, the timers, the sweep, and the answer once more."""
    await one.p.inbox._classified(dataclasses.replace(before), None)
    await one.path("live")
    await one.path("sweep")
    await one.path("timer")
    await one.g._release_again(one.post, 1, False)
    await one.answer("two")


async def test_an_approval_after_an_edit_hands_over_the_edited_text_once(one: One) -> None:
    before = await _asked_about_the_edit(one)
    await one.answer("two")
    assert _texts(one) == [before.post.message, one.memory[one.post].message]
    assert await one.gets() == ["request ok"] and one.free() and not one.entry().pending
    await _everything_again(one, before)
    assert await one.gets() == [] and len(_texts(one)) == 2 and len(one.asked) == 2


async def test_a_refusal_after_an_edit_hands_over_nothing(one: One) -> None:
    before = await _asked_about_the_edit(one)
    await one.answer("three")
    await _everything_again(one, before)
    assert "request ok" not in await one.gets() and _texts(one) == [before.post.message]


@pytest.mark.parametrize("error", [RuntimeError("no"), foreignhold.Busy("locked")], ids=["error", "locked"])
async def test_the_text_before_stays_handed_over_until_its_answer_is_void(one: One, error: Exception) -> None:
    await _released_and_edited(one)
    real = foreignhold._change

    def fails(*a: Any, **k: Any) -> bool:
        raise error
    one.mp.setattr(foreignhold, "_change", fails)
    await one.path("live")
    await until(lambda: foreigngate._ANEW + one.post in one.g._timers, 10, "the first try")
    assert foreignhandover.handed_here(one.key)
    one.mp.setattr(foreignhold, "_change", real)
    await _timer(one, foreigngate._ANEW + one.post)
    assert not foreignhandover.handed_here(one.key) and len(one.asked) == 2


@pytest.mark.parametrize("next_one", ["session", "process"])
async def test_the_edited_text_is_owed_until_the_agent_has_it(
        one: One, start: Callable[[], Process], next_one: str) -> None:  # noqa: F811
    """The text before is collected only after the approval of the edited one: that ends nothing for the edited one."""
    await _waits_plain(one)
    await one.path("timer")
    await one.answer("two")
    (before,) = [e.post for e in one.queued if e.request_ok]
    await one.p.inbox._classified(_edited(one), None)
    await until(lambda: len(one.asked) == 2 and one.entry().ask == one.asked[-1], 10, "asked about the edit")
    await one.answer("two")
    one.g.collected(before)
    await asyncio.gather(*one.g._tasks)
    assert one.entry().pending and _texts(one) == [before.message, one.memory[one.post].message]
    one.queued.clear()
    _, old = await _leave(one)
    if next_one == "process":
        foreignhold.reset()
        foreignsweep._SWEPT.clear()
    await _joined(one, old)  # it reads the text before again, too
    assert _texts(one) == [one.memory[one.post].message] and len(one.asked) == 2
    assert await one.gets() == ["request ok"] and not one.entry().pending
    await one.p.inbox._classified(ClassifiedEvent(kind="mention", post=before), None)
    assert await one.gets() == [] and len(one.asked) == 2


@pytest.mark.parametrize("ends", ["after the hand-over", "during the hand-over", "during it, the store locked after"])
async def test_an_edit_that_waited_for_a_hand_over_is_asked_about_by_the_next_session(one: One, ends: str) -> None:
    """The session ends before any timer of the edit runs out."""
    await _waits_plain(one)
    await one.path("timer")
    at = one.steps.stop("take")
    one.tasks.append(asyncio.ensure_future(one.answer("two")))
    await until(at.at.is_set, 10, "the release at its write")
    await one.p.inbox._classified(_edited(one), None)
    if ends == "after the hand-over":
        await one.over(fire=False)
        await _idle(one.g)
        before, old = await _leave(one)
    else:
        before, old = await _leave(one)
        real, busy = foreignhold.held_for, "locked" in ends

        def held_for(*a: Any) -> Any:
            nonlocal busy
            if busy and not before._handing:
                busy = False
                raise foreignhold.Busy("locked")
            return real(*a)
        one.mp.setattr(foreignhold, "held_for", held_for)
        await one.over(fire=False)
        await _idle(before)
        if "locked" in ends:
            await _timer(one, foreigngate._ANEW + one.post, before)
    assert len(one.asked) <= 2 and not one.entry().answer
    await _joined(one, old)
    await until(lambda: len(one.asked) == 2 and one.entry().ask == one.asked[-1], 10, "asked about the edit")
    assert one.entry().digest == foreignentry.digest(one.memory[one.post])
    one.queued.clear()
    await one.answer("two")
    assert _texts(one) == [one.memory[one.post].message]


@pytest.mark.parametrize("where", ["at its mark", "marked"])
async def test_an_edit_that_waited_for_a_hand_on_is_judged_as_soon_as_it_is_through(one: One, where: str) -> None:
    """With no timer."""
    await one.waits("mention")
    await one.path("timer")
    one.cancel_timer()
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 5
    at = one.steps.stop("settle") if where == "at its mark" else Stop("close_ask", 1, None)

    async def closes(*_a: Any) -> str:
        at.at.set()
        await at.go.wait()
        return ""
    if where == "marked":
        one.mp.setattr(foreigngate, "close_ask", closes)
    one.tasks.append(asyncio.ensure_future(one.g.safely(one.post)))
    await until(at.at.is_set, 10, "the held text at its mark")
    await one.p.inbox._classified(_edited(one), None)
    assert list(one.g._behind) == [one.post]
    judged = one.steps.count["verdict"]
    at.go.set()
    await one.over(fire=False)
    await until(lambda: one.steps.count["verdict"] > judged and not one.g._acting and
                all(t.done() for t in one.g._tasks), 10, "the edit judged")
    assert len(_texts(one)) == 2 and _texts(one)[-1] == one.memory[one.post].message and one.g._behind == {}


# --- a way that broke off -------------------------------------------------------------------------------------------

def _pinned(one: One) -> tuple[_Position, Any]:
    position = _Position()
    return position, backlog.Pin(position, "home", 5)  # type: ignore[arg-type]


async def _breaks_off(one: One, step: str, ends: str, mark: Any = None, name: str = "live") -> None:
    """A post that never came before; its way ends at `step`."""
    one.forget()
    error = {"store locked": foreignhold.Busy("locked"), "an error": RuntimeError("no")}.get(ends)
    at = one.steps.stop(step, 1, error)
    task = asyncio.ensure_future(one.p.inbox._classified(one.event(mark=mark), None))
    one.tasks.append(task)
    await until(at.at.is_set, 10, f"the path at {step}")
    if ends == "cancelled":
        task.cancel()
    at.go.set()
    await asyncio.wait([task], timeout=10)


@pytest.mark.parametrize("ends", ["cancelled", "an error"])
@pytest.mark.parametrize("step", ["verdict", "hold", "for_named"])
async def test_the_next_process_gets_a_post_whose_way_broke_off(one: One, start: Callable[[], Process],  # noqa: F811
                                                                tmp_path: Any, step: str, ends: str) -> None:
    """RT-6.65: the people position waits for the post, so the next process starts before it."""
    await one.waits("mention")
    raw, at_ms = (await foreignarrival.current()).record, one.memory[one.post].create_at
    path = tmp_path / "marks.json"
    marks = backlog.Backlog(path, {})
    marks.begin("home", 4, 100.0)
    await _breaks_off(one, step, ends, marks.pin("home", 5))
    marks.handled("home", 5)
    assert backlog.load_marks(path).seq == {"home": 4}
    assert backlog.Backlog(path, {}).starts() == {"home": 4}
    await one.p.end()  # before the timer
    one.queued.clear()
    one.p, one.memory = start(), {}
    await one.p.replayed(time.time(), raw)
    await one.p.inbox.ensure_connected()
    assert await one.p.mention(5, at_ms / 1000) == one.post
    await until(lambda: one.states() and not one.g._acting, 10, "the agent is told")
    assert one.states() == ["held back"]


@pytest.mark.parametrize("end", ["held", "passes", "skip", "not for it", "too old", "lapsed", "gone"])
async def test_the_people_position_passes_a_post_whose_way_broke_off_once_it_is_settled(one: One, end: str) -> None:
    await one.waits("mention")
    position, mark = _pinned(one)
    await _breaks_off(one, "verdict", "cancelled", mark)
    assert mark.held and position.passed == []
    later = {"passes": fr.REQUEST_OK, "skip": foreignarrival.SKIP, "too old": LATER, "not for it": fr.OUTSIDE}.get(end, "")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [later] * 3
    if end == "not for it":

        async def as_written(*_a: Any) -> bool:
            return False  # by its text as it stands it is not for this agent
        one.mp.setattr(WebSocketInbox, "as_written", as_written)
    if end in ("too old", "lapsed"):
        one.mp.setattr(foreignentry, "HELD_SEC", -1)
    if end in ("lapsed", "gone"):
        one.cancel_timer()

        async def no_post(*_a: Any) -> None:
            return None
        if end == "gone":
            one.mp.setattr(foreigngate, "_post_of", no_post)
        await one.g.safely(one.post)
    await one.fire()
    if end == "held":
        assert one.states() == ["held back"] and position.passed == []
        await one.answer("three")
    await one.gets()
    assert position.passed == [mark] and one.post not in one.g._pins


async def test_the_people_position_passes_a_post_past_the_bounds(one: One) -> None:
    """Beyond LATER_MAX and UNKEPT_MAX a post is judged no more: no pin of it stands for ever."""
    await one.waits("mention")
    position, mark = _pinned(one)
    one.forget()
    one.mp.setattr(foreignhold, "LATER_MAX", 0)
    one.mp.setattr(foreignsweep, "UNKEPT_MAX", 1)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER]
    await one.p.inbox._classified(one.event(mark=mark), None)
    assert mark.held and one.entry() is None and one.post in one.g._unkept
    other = dataclasses.replace(one.memory[one.post], id="n1:home:6")
    one.g._wait_unkept(ClassifiedEvent(kind="mention", post=other), None)
    assert position.passed == [mark] and one.post not in one.g._waiting


async def test_the_people_position_passes_a_post_too_old_to_wait(one: One) -> None:
    await one.waits("mention")
    position, mark = _pinned(one)
    one.forget()
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], create_at=1)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER]
    await one.p.inbox._classified(one.event(mark=mark), None)
    assert position.passed == [mark] and one.states() == []


async def test_an_edit_that_goes_to_its_timer_keeps_the_people_position(one: One) -> None:
    await _channel_post(one)
    position, mark = _pinned(one)
    at = one.steps.stop("verdict")
    one.begin("sweep")
    await until(at.at.is_set, 10, "the first path at its write")
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], message=f"@{one.p.me} {TEXT} today", edit_at=5)
    await asyncio.wait_for(one.p.inbox._classified(one.event(kind="mention", edited=True, mark=mark), None), 10)
    assert mark.held and position.passed == []
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 2
    await one.over()
    await one.gets()
    assert position.passed == [mark]


@pytest.mark.parametrize("ends", ["cancelled", "an error"])
async def test_a_way_that_broke_off_leaves_nothing_of_its_verdict(one: One, ends: str) -> None:
    """Judged a request ok, not queued; then the setting holds it."""
    await one.waits("mention")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK]
    await _breaks_off(one, "for_named", ends)
    await one.fire()
    assert one.states() == ["held back"] and not one.queued[-1].request_ok and len(one.asked) == 1


async def test_a_post_held_whose_ask_fails_is_told_once_and_asked_about_later(one: One) -> None:
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it
    one.steps.stop("reserve_ask", 1, RuntimeError("no")).go.set()
    await one.path("timer")
    assert one.states() == ["held back"] and one.asked == [] and not one.entry().later
    await one.g.ask_waiting()
    await one.over()
    assert one.states() == ["held back"] and len(one.asked) == 1


# --- the inbox closes, and what is remembered -----------------------------------------------------------------------

async def test_a_closed_inbox_s_timer_leaves_the_post_to_the_next_session(one: One) -> None:
    """A leave and a join in one process: the inbox of the join hands the post on, not the one before."""
    await one.waits("mention")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], files=())  # as the join's backfill reads it
    foreignhold.update(one.key, **foreignentry.as_read(one.memory[one.post]))
    before, old = one.g, one.p.inbox
    await old.close()
    assert await before.safely(one.post, event=one.event(), channel_type=None) == LATER and one.states() == []
    one.p.inbox = WebSocketInbox(client=old.client, watched_channel_ids=old.watched_channel_ids, source=old._source)
    await one.p.inbox.ensure_connected()
    await until(one.states, 10, "the next session has it")
    assert await one.gets() == ["request ok"]


@pytest.mark.parametrize("kept", ["in the store", "displaced", "never kept"])
async def test_an_inbox_opened_again_goes_on_with_its_timers(one: One, kept: str) -> None:
    await one.waits("mention")
    if kept != "in the store":
        foreignhold.drop(one.key)
    if kept == "never kept":
        one.cancel_timer()
        one.g._wait_unkept(one.event(), None)
    await one.p.inbox.close()
    await one.fire()
    assert one.states() == [] and one.post not in one.g._timers
    one.mp.setattr(foreignsweep, "RETRY_SEC", 0.05)
    await one.p.inbox.ensure_connected()
    await until(lambda: one.states() and not one.g._acting, 10, "judged")
    assert one.states() == ["held back"]


async def _waits_plain(one: One) -> None:
    """The waiting post as the join's backfill reads it too."""
    await one.waits("mention")
    one.cancel_timer()  # it fired: the first path is it
    one.memory[one.post] = dataclasses.replace(one.memory[one.post], files=())
    foreignhold.update(one.key, **foreignentry.as_read(one.memory[one.post]))


async def _leave(one: One) -> tuple[foreigngate.Gate, WebSocketInbox]:
    """The session ends; its gate and inbox."""
    before, old = one.g, one.p.inbox
    await old.close()
    return before, old


async def _joined(one: One, old: WebSocketInbox) -> None:
    one.p.inbox = WebSocketInbox(client=old.client, watched_channel_ids=old.watched_channel_ids, source=old._source)
    await one.p.inbox.ensure_connected()
    await until(lambda: one.p.me in foreignsweep._SWEPT and one.p.me not in foreignsweep._SWEEPING and
                all(t.done() for t in one.g._tasks), 10, "the join's sweep")


async def test_an_answer_that_waited_for_the_lock_releases_into_the_session_that_runs(one: One) -> None:
    """The session that took the owner's answer ended before the store's lock was free."""
    await _waits_plain(one)
    await one.path("timer")
    one.steps.stop("answer_once", 1, foreignhold.Busy("locked")).go.set()
    one.mp.setattr(foreignanswer, "ANSWER_RETRY_SEC", 1000.0)
    await one.answer("two")
    before, old = await _leave(one)
    await _joined(one, old)
    await one.gets()
    position, mark = _pinned(one)
    one.g._pin(one.event(mark=mark))  # read again by the join
    await _timer(one, " answer " + one.post, before)
    assert await one.gets() == ["request ok"] and one.free() and position.passed == [mark]


async def test_a_release_whose_session_ends_midway_goes_to_the_next_one(one: One) -> None:
    """The ended session's write gets the store's lock before the next session's: that one hands the post over."""
    await _waits_plain(one)
    await one.path("timer")
    real, calls = foreignhandover.take, 0
    runs, go, through = threading.Event(), threading.Event(), threading.Event()

    def take(*a: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            runs.set()
            assert go.wait(10)
            try:
                return real(*a)
            finally:
                through.set()
        go.set()
        assert through.wait(10)
        return real(*a)
    one.mp.setattr(foreignhandover, "take", take)
    one.tasks.append(asyncio.ensure_future(one.answer("two")))
    await until(runs.is_set, 10, "the release at its write")
    _, old = await _leave(one)
    await _joined(one, old)
    await one.over()
    assert await one.gets() == ["request ok"]


async def test_a_release_tried_again_by_an_ended_session_takes_nothing(one: One) -> None:
    """Neither session could read the post; then it is there, and the ended one's timer runs out first."""
    await _waits_plain(one)
    await one.path("timer")
    real = foreigngate.original

    async def unread(*_a: Any) -> Any:
        return foreigngate.UNREAD
    one.mp.setattr(foreigngate, "original", unread)
    await one.answer("two")
    before, old = await _leave(one)
    await _joined(one, old)
    one.mp.setattr(foreigngate, "original", real)
    assert one.entry().pending
    await _timer(one, one.post, before)
    await _timer(one, one.post)
    assert await one.gets() == ["request ok"]


async def test_a_post_asked_about_anew_by_an_ended_session_is_asked_by_the_one_that_runs(one: One) -> None:
    """The ended session's timer takes the old ask off the entry; the session that runs has nothing else to do."""
    await _released_and_edited(one)
    one.steps.stop("clear_ask", 1, foreignhold.Busy("locked")).go.set()
    await one.path("live")
    await until(lambda: foreigngate._ANEW + one.post in one.g._timers, 10, "the first try")
    held = one.entry()
    before, old = await _leave(one)
    foreignhold._change(lambda s: s.held.__setitem__(one.key, held))
    await _joined(one, old)
    await _timer(one, foreigngate._ANEW + one.post, before)
    assert len(one.asked) == 2 and one.entry().ask == one.asked[-1]


async def test_a_post_held_by_a_name_s_tail_is_watched_by_the_next_session(one: One) -> None:
    await _waits_plain(one)
    await one.path("timer")
    foreignnames._watch(one.g, one.post)
    before, old = await _leave(one)
    key = foreignnames._PREFIX_READ
    one.mp.setattr(foreignnames, "_prefixes", lambda _c: True)
    await _timer(one, key, before)
    assert list(foreignnames._HELD_BY_TAIL[one.p.me]) == [one.post]
    await _joined(one, old)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    await _timer(one, key)
    assert one.p.me not in foreignnames._HELD_BY_TAIL and await one.gets() == ["request ok"]


async def test_an_ended_session_s_sweep_keeps_no_later_one_from_its_own(one: One) -> None:
    await one.waits("mention")
    if (timer := one.g._timers.pop(foreignsweep._SWEEP, None)) is not None:
        timer[1].cancel()
    foreignsweep._SWEEPING.add(one.p.me)  # the ended one's, still under way
    try:
        await one.g.connected()
        assert foreignsweep._SWEEP in one.g._timers
    finally:
        foreignsweep._SWEEPING.discard(one.p.me)


async def test_a_first_sweep_whose_session_ends_midway_is_not_the_process_s_first(one: One) -> None:
    """The next session judges every held entry once more."""
    await one.waits("mention")
    await one.path("timer")
    foreignsweep._SWEPT.discard(one.p.me)
    at = one.steps.stop("verdict")
    one.tasks.append(asyncio.ensure_future(foreignsweep.sweep(one.g)))
    await until(at.at.is_set, 10, "the sweep at a verdict")
    await _leave(one)
    await one.over()
    assert one.p.me not in foreignsweep._SWEPT


@pytest.mark.parametrize("kept", ["in the store", "never kept"])
@pytest.mark.parametrize("got", [fr.REQUEST_OK, ""], ids=["let through", "held"])
async def test_an_ended_session_hands_no_request_on_into_its_queue(one: One, got: str, kept: str) -> None:
    """The same inbox opened again judges the post, and the agent gets it once."""
    await _waits_plain(one)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [got] * 4
    at = one.steps.stop("for_named")
    if kept == "in the store":
        one.begin("timer")
    else:
        foreignhold.drop(one.key)
        one.tasks.append(asyncio.ensure_future(one.g._judge_again(one.event(), None)))
    await until(at.at.is_set, 10, "before the queue")
    await one.p.inbox.close()
    await one.over()
    assert "request ok" not in one.states()
    one.mp.setattr(foreignsweep, "RETRY_SEC", 0.05)
    await one.p.inbox.ensure_connected()
    await until(lambda: one.states() and not one.g._acting, 10, "judged")
    assert await one.gets() == ["request ok" if got else "held back"] and len(one.asked) == (not got)


async def test_a_session_that_ends_before_its_first_sweep_stays_ended(one: One) -> None:
    """The next session hands the released post over."""
    await _waits_plain(one)
    await one.path("timer")
    real = foreigngate.original

    async def unread(*_a: Any) -> Any:
        return foreigngate.UNREAD
    one.mp.setattr(foreigngate, "original", unread)
    await one.answer("two")
    one.mp.setattr(foreigngate, "original", real)
    one.g.after_connect()  # its task has not begun
    before, old = await _leave(one)
    await _joined(one, old)
    assert before.over and foreigngate._LIVE[one.p.me] is one.g
    assert await one.gets() == ["request ok"]


async def test_what_an_ended_session_could_not_ask_is_asked_by_the_one_that_runs(one: One) -> None:
    """The ended session takes the old ask off the entry, and the store is locked for the next one."""
    await _released_and_edited(one)
    one.steps.stop("clear_ask", 1, foreignhold.Busy("locked")).go.set()
    await one.path("live")
    await until(lambda: foreigngate._ANEW + one.post in one.g._timers, 10, "the first try")
    held = one.entry()
    before, old = await _leave(one)
    foreignhold._change(lambda s: s.held.__setitem__(one.key, held))
    await _joined(one, old)
    real, calls = foreignsweep.ask_waiting, 0

    async def locked(g: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise foreignhold.Busy("locked")
        await real(g)
    one.mp.setattr(foreigngate.Gate, "ask_waiting", locked)
    await _timer(one, foreigngate._ANEW + one.post, before)
    await until(lambda: calls and foreignsweep._ASKS in one.g._timers, 10, "tried again")
    assert foreignsweep._SWEEP in one.g._timers and before._parked == {}
    await _timer(one, foreignsweep._ASKS)
    assert len(one.asked) == 2 and one.entry().ask == one.asked[-1]


async def test_a_post_an_ended_session_could_not_queue_is_looked_at_by_the_one_that_runs(one: One) -> None:
    """Whatever the running session's own sweep saw before."""
    await _waits_plain(one)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    at = one.steps.stop("for_named")
    one.begin("timer")
    await until(at.at.is_set, 10, "before the queue")
    _, old = await _leave(one)
    one.p.inbox = WebSocketInbox(client=old.client, watched_channel_ids=old.watched_channel_ids, source=old._source)
    one.p.inbox._bot_user_id = old._bot_user_id
    one.g.begins()  # connected, its own sweep not begun
    assert foreignsweep._SWEEP not in one.g._timers
    await one.over()
    await _timer(one, foreignsweep._SWEEP)
    assert await one.gets() == ["request ok"]


async def test_a_reaction_to_the_agent_s_own_ask_is_not_taken_anew_by_an_ended_session(one: One) -> None:
    """RT-6.65: the people position waits for it, so the join reads it again."""
    position, mark = _pinned(one)
    taken: list[int] = []

    async def again() -> None:
        backlog.judging(mark)
        taken.append(1)
    r = foreignanswer.Reaction("n1:home:900", f"hu:{ME}", "two", backlog.Retry(again, mark), own=True)
    one.g._anew(r)
    (key,) = [k for k in one.g._timers if k.startswith(foreigngate._AGAIN)]
    await one.p.inbox.close()
    await _timer(one, key)
    assert taken == [] and mark.held and position.passed == []
    await one.p.inbox.ensure_connected()  # the same inbox opened again
    await _timer(one, key)
    assert taken == [1] and position.passed == [mark]


async def test_what_was_queued_is_remembered_up_to_a_bound(one: One) -> None:
    one.mp.setattr(foreigngate, "_LAST_MAX", 2)
    for n in range(4):
        one.g.note_queued(str(n), "digest", True)
    assert list(one.g._last) == ["2", "3"]


# --- paths that have no turn ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("answer", ["two", "three"], ids=["once", "no"])
@pytest.mark.parametrize(("first", "second"), PATHS[:2])
async def test_an_answer_while_the_path_that_asked_is_still_on_its_way(one: One, first: str, second: str,
                                                                       answer: str) -> None:
    """The ask is out, the held_back event not queued yet: the answer decides, and nothing empty follows it."""
    await one.waits("mention")
    at = one.steps.stop("for_named")
    await one.overlap(first, second, at)
    await one.answer(answer)
    await one.over()
    assert await one.gets() == ["request ok" if answer == "two" else "held back"]
    assert len(one.asked) == 1 and one.free() is (answer == "two")


@pytest.mark.parametrize("step", ["asked", "for_named"])
async def test_a_held_post_judged_again_while_the_path_that_holds_it_asks(one: One, step: str) -> None:
    """The setting lets it through meanwhile: handed on once, and no ask stays open."""
    await one.waits("mention")
    at = one.steps.stop(step)
    one.begin("timer")
    await until(at.at.is_set, 10, "the first path")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    one.tasks.append(asyncio.ensure_future(one.g.rejudge(one.post)))
    await until(lambda: one.tasks[-1].done() or one.steps.waiting, 10, "judged again")
    await one.over()
    await until(lambda: all(t.done() for t in one.g._tasks), 10, "through")
    assert await one.gets() == ["request ok"] and one.free()
    assert len(one.asked) == 1 and one.asked[0] not in asks.open_asks(one.p.me)


@pytest.mark.parametrize("first", ["the post", "the copy"])
async def test_a_bridge_s_copy_and_its_post_give_one_event_and_one_ask(one: One, first: str) -> None:
    """Each has an id, and a turn, of its own; a copy is never held or asked about itself. The first stands at its
    verdict while the second goes its whole way."""
    await one.waits("mention")
    post = one.memory[one.post]
    copy = dataclasses.replace(post, id="m" * 26, user_id="b" * 26, files=(),
                               props={f"{a2a.user_prefix()}nats_id": one.post})
    assert foreignview.claimed(one.g.client, copy) == one.post
    at = one.steps.stop("verdict" if first == "the post" else "copy_verdict")
    paths = [one.path("timer"), one.p.inbox._classified(ClassifiedEvent(kind="mention", post=copy), None)]
    if first == "the copy":
        foreignhold.drop(one.key)
        paths.reverse()
    one.tasks.append(asyncio.ensure_future(paths[0]))
    await until(at.at.is_set, 10, "the first at its verdict")
    one.tasks.append(asyncio.ensure_future(paths[1]))
    await asyncio.wait_for(one.tasks[1], 10)
    assert not one.tasks[0].done()
    await one.over()
    assert [_state(e) for e in one.queued] == ["held back"] and len(one.asked) == 1


# --- the inbox's reader, a cancelled write, and what is kept ---------------------------------------------------------

async def _another(one: One) -> str:
    """A second post of the stranger, held and waiting for an ask's slot."""
    first, one.unread = one.post, False
    second = await one.p.mention(6, time.time())
    await until(lambda: one.p.kept(second) and one.p.kept(second).waits_for_slot, 10, "the second post waits")
    assert one.post == first
    return second


@pytest.mark.parametrize("busy", ["another path has it", "its ask is on its way"])
async def test_an_answer_does_not_hold_up_the_reader_for_the_next_ask(one: One, busy: str) -> None:
    """The next post is asked about all the same."""
    await one.waits("mention")
    one.cancel_timer()
    await one.path("timer")
    second = await _another(one)
    if busy == "another path has it":
        one.g._acting[second] = foreignsweep.Turn(one.event(), "")
        one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 3
    else:
        at = one.steps.stop("reserve_ask")
    await asyncio.wait_for(one.answer("two"), 5)
    if busy == "another path has it":
        await until(lambda: one.steps.waiting, 10, "it waits for its turn")
        one.g._acting.pop(second).over.set()
        await until(lambda: any(e.post.id == second and not e.held_back for e in one.queued), 10, "it goes on")
        return
    await until(at.at.is_set, 10, "the next ask")
    at.go.set()
    await until(lambda: len(one.asked) == 2 and one.p.kept(second).ask == one.asked[-1], 10, "asked")


async def test_an_answer_to_a_changed_post_does_not_hold_up_the_reader_for_the_new_ask(one: One) -> None:
    await one.waits("mention")
    await one.path("timer")
    _edited(one)
    at = one.steps.stop("clear_ask")
    await asyncio.wait_for(one.answer("two"), 5)
    await until(at.at.is_set, 10, "the old ask on its way off the entry")
    assert len(one.asked) == 1
    at.go.set()
    await until(lambda: len(one.asked) == 2 and one.entry().ask == one.asked[-1], 10, "asked anew")
    assert _texts(one) == []


async def test_the_next_asks_are_tried_again_after_an_error(one: One) -> None:
    await one.waits("mention")

    async def fails() -> None:
        raise RuntimeError("no")
    one.mp.setattr(one.g, "ask_waiting", fails, raising=False)
    one.g.ask_next()
    await until(lambda: foreignsweep._ASKS in one.g._timers, 10, "tried again")


@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_cancelled_path_s_write_lands_before_the_next_path_reads(one: One, cancels: int) -> None:
    """The write runs in a thread, which a cancel does not end; the turn is the path's until it is through."""
    await one.waits("mention")
    one.forget()
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER] + [fr.REQUEST_OK] * 4
    real, runs, go = foreignhold.wait, threading.Event(), threading.Event()

    def wait(*a: Any, **k: Any) -> bool:
        runs.set()
        assert go.wait(10)
        return real(*a, **k)
    one.mp.setattr(foreignhold, "wait", wait)
    first = one.begin("live")
    await until(runs.is_set, 10, "the write under way")
    for _ in range(cancels):
        first.cancel()
        await asyncio.sleep(0)
    second = asyncio.ensure_future(one.g.safely(one.post, event=one.event(), channel_type=None))
    one.tasks.append(second)
    await until(lambda: second.done() or one.steps.waiting, 10, "the second path")
    go.set()
    await one.over()
    assert first.cancelled() and one.states() == ["request ok"] and await one.gets() == ["request ok"]
    await foreignsweep.sweep_once(one.g, False)
    assert one.entry() is None and one.states() == ["request ok"]


async def test_a_hand_over_supersedes_only_what_was_held_before_it(one: One) -> None:
    """However many posts were handed over since: what still may reach the agent knows it itself."""
    await one.waits("mention")
    await one.path("timer")
    (before,) = one.queued
    one.g.handing("another")
    assert not one.g.superseded(before)
    one.g.handing(one.post)
    for n in range(foreigngate._LAST_MAX + 10):
        one.g.handing(str(n))
    after = one.event(edited=True)
    foreigngate._blank(foreignarrival._Arrival(one.g, after, False, None), one.entry())
    assert one.g.superseded(before) and not one.g.superseded(after)
    one.queued.clear()
    await one.gets()
    del before, after
    gc.collect()
    assert not one.g._blanked
