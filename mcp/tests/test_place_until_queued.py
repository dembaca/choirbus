"""RT-6.2 step 1, RT-6.35 step 3a, RT-6.65 step 7: a post keeps its place - the lane's read mark, its range, the durable
people position - until it waits in the agent's queue. One whose way there broke off comes in this process or the next."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_copy_after_restart import Host, asked, restarted, start  # noqa: F401 — the fixtures of `restarted`
from test_foreign_unattested import SIBLING, _settled
from test_leave_rejoin_live import HOME
from test_missing_post_handed import _brings, _ids, _key, _marked, _next, _opened
from test_natsbus import FakeMsg, _reply, until
from test_two_people_marks import _hu, _post_body, _wired

from choirbus import backlog, foreignentry, foreigngate, watermark
from choirbus.natsbus import Message, encode
from choirbus.websocket_inbox import WebSocketInbox

STEPS = ["_for_named", "_departed", "_receipt", "_stands_for"]  # between the gate's verdict and the queue
ALL = ["judge", *STEPS]  # and before it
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
            assert [e.post.id[:2] for e in got] == ["30", "31"][step == "judge":]
            await w.inbox.ack(got)
            ends = step == "judge"  # not judged: it is for the next process
            assert backlog.load_marks(path).seq == {"home": 29 if ends else 31}
    finally:
        await w.inbox.close()
    assert backlog.Backlog(path, {}, now=time.time()).starts() == {"home": 29 if ends else 31}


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
    inbox._broken_off(event, judged=True)
    assert [e.post.id for e in h.events()] == ([] if kept else _ids(HOME, 9))


@pytest.mark.parametrize("edited", [True, False])
async def test_an_edit_not_judged_does_not_bring_its_post_again(restarted: Any, edited: bool) -> None:  # noqa: F811
    h = await restarted(opens=False)
    await _opened(h)
    await _says(h, 1, 9)
    (event,) = await h.p.inbox.take(timeout_sec=0.01)
    event.edited = edited
    h.p.inbox._broken_off(event, judged=False)
    assert (event.post.id in h.p.inbox._seen_ids) == edited
