"""RT-6.63 step 7: one path at a time judges and writes a post, and each post ends in one state. Two paths come upon
the same waiting post (its own timer, the sweep, a second arrival); the overlap is forced by holding one step of a
path back with an event, never by load or a fixed wait. The process, its inbox and the store are the real ones."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import pytest
import test_foreign_unattested as unattested
from test_foreign_unattested import BOB, ME, STRANGER, TEXT, Process, _set
from test_natsbus import until

from choirbus import (backlog, foreignarrival, foreignentry, foreigngate, foreignhandover, foreignhold, foreignjudge,
                      foreignrecord, foreignrequests as fr, foreignsweep, foreignview, gate)
from choirbus.foreignarrival import LATER, _Verdict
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
        for module, name in ((foreigngate, "_off_loop"), (foreignsweep, "off_loop")):
            monkeypatch.setattr(module, name, self._off(getattr(module, name)))
        real_verdict, real_turn = foreignjudge.verdict, getattr(foreignsweep, "turn", None)

        async def verdict(a: Any) -> _Verdict:
            n = self.count.get("verdict", 0)
            await self._step("verdict")
            v = await real_verdict(a)
            forced = self.verdicts[n] if n < len(self.verdicts) else ""
            return dataclasses.replace(v, got=forced) if forced else v

        async def turn(g: Any, event: Any) -> bool:
            assert real_turn is not None
            self.waiting += (waits := event.post.id in g._acting)
            try:
                return bool(await real_turn(g, event))
            finally:
                self.waiting -= waits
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
        real_current, real_put, real_known = foreignarrival.current, WebSocketInbox._put, p.port.known_post

        async def current(*a: Any, **k: Any) -> foreignrecord.Setting:
            if self.unread:
                return foreignrecord.Setting(why="carrier unread", wait=True, home="home")
            return await real_current(*a, **k)

        async def put(inbox: Any, event: Any) -> None:
            self.queued.append(event)
            await real_put(inbox, event)
        monkeypatch.setattr(foreignarrival, "current", current)
        monkeypatch.setattr(WebSocketInbox, "_put", put)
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

    async def over(self) -> None:
        for stop in self.steps.stops:
            stop.go.set()
        await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 10)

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
            await self.p.inbox.ack(events, typing=False)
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
    e = one.event()
    one.forget()
    at = one.steps.stop("hold")
    one.tasks += [asyncio.ensure_future(one.g._judge_again(e, None)) for _ in range(2)]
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
    await one.g._judge_unkept()  # its timer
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


async def test_an_edit_that_waits_is_judged_after_the_text_before_it_went_on(one: One) -> None:
    await _channel_post(one)
    old = one.event(kind="watched_channel")
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [LATER, "", fr.REQUEST_OK]
    await _edit(one)
    edit = one.event(edited=True)
    await one.g.safely(one.post, event=old, channel_type=None)
    assert one.states() == ["as today"]
    await one.g.safely(one.post, event=edit, channel_type=None)  # its timer
    assert one.states() == ["as today", "request ok"] and one.queued[-1].kind == "mention"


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
    await one.over()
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
