"""RT-6.2 step 1, RT-6.35 step 3a, RT-6.65 step 7: a post keeps its place - the lane's read mark, its range, the durable
people position - until it waits in the agent's queue. One whose way there broke off comes in this process or the next."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fakes import WORK
from test_backlog_tried_again import _post
from test_console_answer import ASK_ID, SEQ
from test_copy_after_restart import SIBLINGS_BOT, Host, asked, copy, mm, restarted, start  # noqa: F401 — the fixtures
from test_foreign_unattested import SIBLING, _settled
from test_leave_rejoin_live import HOME
from test_missing_post_handed import _brings, _held, _ids, _key, _marked, _next, _opened
from test_nats_port import ME
from test_natsbus import FakeMsg, _reply, until
from test_two_people_marks import _hu, _post_body, _wired

from choirbus import (asks, backlog, comeback, foreignentry, foreigngate, foreignjudge, foreignopenask, foreignrequests, foreignsweep,
                      watermark)
from choirbus.natsbus import Message, encode
from choirbus.websocket_inbox import WebSocketInbox

STEPS = ["_for_named", "_departed", "_receipt"]  # between the gate's verdict and the queue
BEFORE = ["judge", "_stands_for"]  # not judged yet, or not known yet whose place it keeps
ALL = [*BEFORE, *STEPS]
steps = pytest.mark.parametrize("step", ALL)
hows = pytest.mark.parametrize("how", ["an error", "a cancel"])


@pytest.fixture
def breaks(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """The way of the post `pid` breaks off once at `step`, as the inbox's reader is there."""
    async def run(inbox: WebSocketInbox, pid: str, step: str, how: str, comes: Any) -> None:
        where = foreigngate.Gate if step == "judge" else WebSocketInbox
        real, there = getattr(where, step), asyncio.Event()

        async def stuck(self: Any, event: Any, *a: Any) -> Any:
            if event.post.id != pid or there.is_set():
                return await real(self, event, *a)
            there.set()
            if how == "an error":
                raise RuntimeError("broke off")
            await asyncio.Event().wait()
        monkeypatch.setattr(where, step, stuck)
        reader = inbox._reader
        assert reader is not None
        await comes
        await until(there.is_set, what="the post on its way")
        if how == "a cancel":
            reader.cancel()
        await until(reader.done, what="the reader's end")
    return run


async def _says(h: Host, n: int, *seqs: int) -> None:
    """The home's consumer, whose numbers are at `n`, brings these posts of now."""
    for i, seq in enumerate(seqs, n):
        await h.p.bus._handler(HOME)(FakeMsg(f"bus.ch.home.{SIBLING}", _reply(h.p.bus, HOME, seq, i, time.time() + i / 100),
                                             encode(Message("post", f"post {seq}"))))
    await _settled()


@steps
@hows
@pytest.mark.parametrize("ends", [True, False], ids=["the process ends", "the process goes on"])
async def test_an_agents_post(restarted: Any, breaks: Any, step: str, how: str, ends: bool) -> None:  # noqa: F811
    me = await _marked(restarted)
    h = await restarted(opens=False)
    await _opened(h)
    await breaks(h.p.inbox, "n1:home:9", step, how, _says(h, 1, 9))
    if not ends:
        await _opened(h)
        await _says(h, 2, 10)
        got = await h.p.inbox.take(timeout_sec=0.01)
        assert [e.post.id for e in got] == _ids(HOME, 9, 10)
        await h.p.inbox.ack(got[1:])
        assert watermark.at(me, _key(HOME)) < got[0].post.create_at
        await h.p.inbox.ack(got[:1])
    await h.p.end()
    assert watermark.read(me)[_key(HOME)].post_id == f"n1:home:{8 if ends else 10}"
    after = await restarted(opens=False)
    await _says(after, 1, *([9, 10] if ends else [11]))
    assert [e.post.id for e in await _opened(after)] == (_ids(HOME, 9, 10) if ends else _ids(HOME, 11))


@steps
@hows
async def test_a_post_that_was_missing(restarted: Any, breaks: Any, step: str, how: str) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5))
    h = await restarted(opens=False)
    await _opened(h)
    await breaks(h.p.inbox, "n1:home:5", step, how, _brings(h, 4, 5, 6, 7, 8))
    assert watermark.missing(me, HOME) == ((5, 5),)
    await h.p.end()
    assert await _next(restarted, HOME) == (_ids(HOME, 5), 8)
    assert await _next(restarted, HOME) == ([], 8)


@steps
@hows
@pytest.mark.parametrize("ends", [True, False], ids=["the process ends", "the process goes on"])
async def test_a_persons_post(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, breaks: Any, step: str, how: str, ends: bool) -> None:
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)

    async def says(seq: int, n: int) -> None:
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, seq, n), _post_body(f"{seq}".ljust(26, "p")))
        await _settled()
    try:
        await w.inbox.ensure_connected()
        await says(29, 1)
        await w.inbox.ack(await w.inbox.take(timeout_sec=1))
        assert backlog.load_marks(path).seq == {"home": 29}
        await breaks(w.inbox, "30".ljust(26, "p"), step, how, says(30, 2))
        assert backlog.load_marks(path).seq == {"home": 29} and backlog.load_marks(path).done == {}
        if not ends:
            await w.inbox.ensure_connected()
            await says(31, 3)
            got = await w.inbox.take(timeout_sec=1)
            assert [e.post.id[:2] for e in got] == ["30", "31"][step in BEFORE:]
            await w.inbox.ack(got)
            if step in BEFORE:  # not judged
                assert backlog.load_marks(path).seq == {"home": 29}
                await w.inbox._foreign._judge_unkept()
                got = w.inbox.unhanded()
                assert [(e.post.id[:2], e.replayed) for e in got] == ([("30", True)] if how == "an error" else [])
                await w.inbox.ack(await w.inbox.take(timeout_sec=0.01) if got else [])
                ends = not got  # after a cancel it is for the next process
            assert backlog.load_marks(path).seq == {"home": 29 if ends else 31}
    finally:
        await w.inbox.close()
    assert backlog.Backlog(path, {}, now=time.time()).starts() == {"home": 29 if ends else 31}


@pytest.mark.parametrize("when", ["waits", "not begun", "judge", "_stands_for", "_for_named"])
@pytest.mark.parametrize("opens", [True, False], ids=["it opens again", "the process ends"])
async def test_a_closed_inbox_judges_none_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, breaks: Any, when: str,
                                                opens: bool) -> None:
    """Its place stays, and the post comes once: where this inbox opens again, else in the next process."""
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    gate, no = w.inbox._foreign, "30".ljust(26, "p")
    body = json.dumps({"v": 1, "kind": "post", "text": "no", "name": "dembaca", "mm": no}).encode()

    async def says(seq: int, n: int, what: bytes) -> None:
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, seq, n), what)
        await _settled()
    try:
        await w.inbox.ensure_connected()
        await says(29, 1, _post_body("29".ljust(26, "p")))
        await w.inbox.ack(await w.inbox.take(timeout_sec=0.01))
        await breaks(w.inbox, no, "judge", "an error", says(30, 2, body))
        assert w.inbox.unhanded() == []
        timer, goes_on = gate._timers[foreigngate._UNKEPT][1], asyncio.Event()
        if when == "not begun":
            timer._run()  # as the loop runs it: the task is made, and has not had its first step
        elif when != "waits":
            timer._run()
            await _stuck_at(monkeypatch, foreigngate.Gate if when == "judge" else WebSocketInbox, when, goes_on)
        await w.inbox.close()
        queued = [e.post.id for e in w.inbox.unhanded()]
        assert queued == ([no] if when == "_for_named" else []) and foreigngate._UNKEPT not in gate._timers
        goes_on.set()
        await _settled()
        assert [e.post.id for e in w.inbox.unhanded()] == queued and backlog.load_marks(path).seq == {"home": 29}
        if opens:
            await w.inbox.ensure_connected()
            await _settled()
            assert (foreigngate._UNKEPT in gate._timers) == (not queued)
            for _again in range(2):
                await gate._judge_unkept()
                await says(30, 1, body)  # read again from its place
            assert [(e.post.id, e.post.message) for e in w.inbox.unhanded()] == [(no, "no")]
            await w.inbox.ack(await w.inbox.take(timeout_sec=0.01))
            assert backlog.load_marks(path).seq == {"home": 30} and not gate._unkept
    finally:
        await w.inbox.close()
    assert backlog.Backlog(path, {}, now=time.time()).starts() == {"home": 30 if opens else 29}


async def _stuck_at(monkeypatch: pytest.MonkeyPatch, where: Any, step: str, goes_on: asyncio.Event) -> None:
    """The next post's way waits at `step` for `goes_on`."""
    real, there = getattr(where, step), asyncio.Event()

    async def slow(self: Any, *a: Any) -> Any:
        there.set()
        await goes_on.wait()
        return await real(self, *a)
    monkeypatch.setattr(where, step, slow)
    await until(there.is_set, what="the post judged again")


async def test_what_waited_behind_the_one_being_judged_still_waits(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    h = await restarted(opens=False)
    await _opened(h)
    await _says(h, 1, 8, 9)
    gate, there = h.p.inbox._foreign, asyncio.Event()

    async def stuck(*_a: Any) -> None:
        there.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(gate, "judge", stuck)
    events = await h.p.inbox.take(timeout_sec=0.01)
    await h.p.inbox.ack(events)
    for event in events:
        gate._wait_unkept(event, "O")
    gate._timers[foreigngate._UNKEPT][1]._run()
    await until(there.is_set, what="the first one judged")
    await h.p.inbox.close()
    assert list(gate._unkept) == _ids(HOME, 8, 9) and foreigngate._UNKEPT not in gate._timers
    assert {*_ids(HOME, 8, 9)} <= h.p.inbox._seen_ids  # read again, neither comes beside itself


async def test_no_timer_is_due_any_more_while_a_closing_inbox_waits_for_the_one_being_judged(
        restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    h = await restarted(opens=False)
    await _opened(h)
    await _says(h, 1, 8, 9)
    gate, there, left = h.p.inbox._foreign, asyncio.Event(), []  # type: ignore[var-annotated]

    async def stuck(*_a: Any) -> None:
        there.set()
        try:
            await asyncio.Event().wait()
        finally:
            left.append(foreigngate._UNKEPT in gate._timers)
    monkeypatch.setattr(gate, "judge", stuck)
    first, second = await h.p.inbox.take(timeout_sec=0.01)
    await h.p.inbox.ack([first, second])
    gate._wait_unkept(first, "O")
    gate._timers[foreigngate._UNKEPT][1]._run()
    await until(there.is_set, what="the first one judged")
    gate._wait_unkept(second, "O")
    assert foreigngate._UNKEPT in gate._timers
    await h.p.inbox.close()
    assert left == [False] and list(gate._unkept) == _ids(HOME, 8, 9)


@pytest.mark.parametrize("kept", ["waits", "handed on", ""], ids=["one that waits for the gate", "one its entry hands on", "any other"])
async def test_what_the_gate_brings_back_itself_does_not_wait_in_the_queue_beside_it(restarted: Any, kept: str) -> None:  # noqa: F811
    h = await restarted(opens=False)
    await _opened(h)
    await _says(h, 1, 9)
    inbox, (event,) = h.p.inbox, await h.p.inbox.take(timeout_sec=0.01)
    await inbox.ack([event])
    if kept == "waits":
        inbox._foreign._waiting[event.post.id] = foreignentry.Held(
            post=event.post.id, root="", channel="home", kind="mention", source="agent", who=SIBLING, anchor="", home="home",
            agent=h.p.me, at=int(time.time()))
    elif kept:
        inbox._foreign.fly(foreignentry.key(h.p.me, event.post.id), event)
    inbox._broken_off(event, "O", judged=True, error=True)
    assert [e.post.id for e in h.events()] == ([] if kept else _ids(HOME, 9))


async def test_what_the_gate_held_for_a_judged_post_goes_into_the_queue_with_it(
        restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The place of a post that waited for the gate before ends once the agent has it."""
    me = await _marked(restarted, (5, 5))
    h = await restarted(opens=False)
    await _opened(h)
    inbox = h.p.inbox

    async def breaks_off(event: Any) -> bool:
        inbox._foreign._pin(event)
        raise RuntimeError("broke off")
    monkeypatch.setattr(inbox, "_for_named", breaks_off)
    await _brings(h, 5)
    assert [e.post.id for e in h.events()] == _ids(HOME, 5) and watermark.missing(me, HOME) == ((5, 5),)
    await inbox.ack(await inbox.take(timeout_sec=0.01))
    assert watermark.missing(me, HOME) == ()


@pytest.mark.parametrize("times", [1, 2])
async def test_a_place_kept_for_a_post_not_judged_ends_once_the_post_came_again(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, times: int) -> None:  # noqa: F811
    """RT-6.35 step 3a: a cancel before the verdict keeps the place, however often; the agent's read ends the range."""
    me = await _marked(restarted, (5, 5))
    h = await restarted(opens=False)
    await _opened(h)
    inbox, came = h.p.inbox, []
    real = inbox._foreign.judge

    async def judge(event: Any, channel_type: str | None) -> Any:
        came.append(event)
        if len(came) <= times:
            raise asyncio.CancelledError
        return await real(event, channel_type)
    monkeypatch.setattr(inbox._foreign, "judge", judge)
    with contextlib.suppress(asyncio.CancelledError):
        await _brings(h, 5)
    for _ in range(times):
        assert h.events() == [] and watermark.missing(me, HOME) == ((5, 5),)
        again = dataclasses.replace(came[0], mark=h.p.port._lates.pin(HOME, 5))  # as the next connection brings it
        assert again.mark is came[0].mark
        with contextlib.suppress(asyncio.CancelledError):
            await inbox._classified(again, "O")
    assert [e.post.id for e in h.events()] == _ids(HOME, 5)
    assert watermark.missing(me, HOME) == ((5, 5),)
    await inbox.ack(await inbox.take(timeout_sec=0.01))
    assert watermark.missing(me, HOME) == ()


@pytest.mark.parametrize("edited", [True, False])
async def test_an_edit_not_judged_does_not_bring_its_post_again(restarted: Any, edited: bool) -> None:  # noqa: F811
    h = await restarted(opens=False)
    await _opened(h)
    await _says(h, 1, 9)
    (event,) = await h.p.inbox.take(timeout_sec=0.01)
    event.edited = edited
    h.p.inbox._broken_off(event, "O", judged=False, error=True)
    assert (event.post.id in h.p.inbox._seen_ids) == edited


# --- once, whatever breaks ----------------------------------------------------------------------------------------------

def _breaks_once(monkeypatch: pytest.MonkeyPatch, where: Any, step: str) -> None:
    real, left = getattr(where, step), [None]

    async def once(*a: Any) -> Any:
        if left:
            left.pop()
            raise RuntimeError("broke off")
        return await real(*a)
    monkeypatch.setattr(where, step, once)


@pytest.mark.parametrize("step", STEPS[:2])
async def test_one_that_waits_in_the_queue_is_not_judged_again(restarted: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                                step: str) -> None:
    h = await restarted(opens=False)
    await _opened(h)
    await _says(h, 1, 9)
    (event,) = await h.p.inbox.take(timeout_sec=0.01)
    await h.p.inbox.ack([event])
    gate = h.p.inbox._foreign
    gate._wait_unkept(event, "O")
    _breaks_once(monkeypatch, h.p.inbox, step)
    for _again in range(2):
        await gate._judge_unkept()
    assert [e.post.id for e in h.events()] == _ids(HOME, 9) and not gate._unkept


@pytest.mark.parametrize("ends", [True, False], ids=["the process ends", "the process goes on"])
@pytest.mark.parametrize("step", ["late_copy", "_for_named", "_departed"])
async def test_a_missing_post_and_its_copy_come_as_one(restarted: Any, monkeypatch: pytest.MonkeyPatch, step: str,  # noqa: F811
                                                       ends: bool) -> None:
    me = await _marked(restarted, (5, 5))
    h = await restarted(copy(5, SIBLINGS_BOT, "post 5"), opens=False)
    (read,) = await h.p.port.channel_posts(WORK, since_ms=1)
    h.history.clear()
    await _opened(h)
    _breaks_once(monkeypatch, h.p.port if step == "late_copy" else h.p.inbox, step)
    with pytest.raises(RuntimeError, match="broke off"):
        await h.p.inbox._backfill_one(read, "O")
    if not ends:
        await _brings(h, 4, 5, 6, 7, 8)
        assert [e.post.id for e in h.events()] == (_ids(HOME, 5) if step == "late_copy" else [mm(5)])
        await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01))
    assert watermark.missing(me, HOME) == (((5, 5),) if ends else ())
    await h.p.end()
    assert await _next(restarted, HOME) == (_ids(HOME, 5) if ends else [], 8)


@pytest.mark.parametrize("way", ["released", "handed on"])
async def test_what_the_gate_hands_over_comes_in_this_process_all_the_same(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, way: str) -> None:  # noqa: F811
    h = await restarted(record=(), opens=False)
    held = await _held(h)
    gate = h.p.inbox._foreign
    _breaks_once(monkeypatch, h.p.port, "late_copy")
    if way == "released":
        claimed = foreignopenask.answer_once(held.key, held.ask, foreignentry.ONCE)
        assert claimed is not None
        with pytest.raises(RuntimeError, match="broke off"):
            await gate.release(claimed)
    else:
        real = foreignjudge.verdict

        async def allowed(a: Any) -> Any:
            return replace(await real(a), got=foreignrequests.REQUEST_OK)
        monkeypatch.setattr(foreignjudge, "verdict", allowed)
        await gate.safely(held.post)
    assert h.events() == []
    for _again in range(2):
        await foreignsweep.sweep_once(gate, False)
        await _settled()
    assert [e.post.id for e in h.events() if not e.held_back] == _ids(HOME, 5)


async def test_one_that_could_not_be_announced_waits_in_the_queue_once(restarted: Any) -> None:  # noqa: F811
    h = await restarted(opens=False)
    await _opened(h)

    def fails() -> None:
        raise RuntimeError("not announced")
    h.p.inbox.on_queue = fails
    await _says(h, 1, 9)
    assert [e.post.id for e in h.events()] == _ids(HOME, 9) and not h.p.inbox._reader.done()


@pytest.mark.parametrize("asks_file", ["read", "not read", "no ask"])
async def test_a_reply_judged_again_after_an_error_approves_nothing(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, asks_file: str) -> None:
    """Its person may have said more meanwhile. Under no open ask it comes as any post does."""
    w, bus, _b = _wired(monkeypatch, tmp_path / "m.json")
    try:
        await w.inbox.ensure_connected()
        _breaks_once(monkeypatch, w.inbox._foreign, "judge")
        await bus._on_person_deliver("home", "bus.hu.home.dembaca",
                                      f"$JS.ACK.BUS.{bus.name}_hu_home.1.80.1.{time.time_ns()}.0", _post(SEQ, "y"))
        await _settled()
        assert w.inbox.unhanded() == []
        waits, _type = next(iter(w.inbox._foreign._unkept.values()))
        assert waits.post.root_id == ASK_ID and waits.stale == comeback.UNSURE
        waits.stale = ""
        if asks_file != "read":
            asks.resolve(ME, ASK_ID)
        if asks_file == "not read":
            monkeypatch.setattr(asks, "readable", lambda uid: False)
        w.inbox._foreign.judge_anew(*w.inbox._foreign._unkept.popitem()[1])
        await w.inbox._foreign._judge_unkept()
        (event,) = w.inbox.unhanded()
        assert event.replayed and event.stale == ("" if asks_file == "no ask" else comeback.UNSURE)
    finally:
        await w.inbox.close()
