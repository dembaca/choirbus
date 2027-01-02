"""RT-6.63 step 7, RT-6.12 step 3: what a person's post waits for reads made for other posts is bounded in one sum,
from the inbox to the agent, by the push, `/v1/wake` and `wait_for_events` alike. The inbox, the pusher and the hook
API's judgement are the real ones; a thread is read when a test says so."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import WORK
from test_fewer_wakes import _pushed, _pushing, _until, fresh  # noqa: F401
from test_listener_opens_inbox import HUMAN, UID

from choirbus import a2a, channel, follow, gate, lease, mandate, server, threadread
from choirbus.events import PostEvent
from choirbus.mmjson import post_of
from choirbus.model import Post, Thread

OWN, FOREIGN, STOP = "o" * 26, "f" * 26, "s" * 26
WAIT = 0.4  # threadread.INBOX_SEC here
ONE_SUM = 1.2 * WAIT  # of the time granted, not of the clock: a slow machine adds nothing to it


def _root(n: int) -> str:
    return f"r{n:02d}" + "r" * 23


class Bridge:
    """The chat behind the inbox: a thread is read once `go` is set, `sec` after it was asked for."""

    def __init__(self, fresh: Any) -> None:  # noqa: F811
        self.fresh, self.go, self.sec, self.mine = fresh, asyncio.Event(), 0.0, False
        self.asked: list[str] = []
        self.granted: list[tuple[float, float]] = []

    async def thread(self, root: str) -> Thread:
        self.asked.append(root)
        await self.go.wait()
        await asyncio.sleep(self.sec)
        own = (Post(id="p" * 26, channel_id=WORK, root_id=root, user_id=UID, message="mine"),) if self.mine else ()
        return Thread(root, posts=(Post(id=root, channel_id=WORK, user_id=HUMAN, message="hello"), *own))

    def says(self, pid: str, user: str, text: str, root: str = "") -> None:
        post = post_of({"id": pid, "user_id": user, "channel_id": WORK, "message": text, "root_id": root,
                        "props": {"a2a": a2a.annotate(text)} if user != HUMAN else {}, "create_at": self.fresh.now + 1})
        self.fresh.source.push(PostEvent(post=post, channel_type="O", edited=False))

    def replies(self, user: str, n: int, text: str = "the build is through", *, rooted: bool = True) -> None:
        for i in range(n):
            self.says(f"a{i:02d}" + "a" * 23, user, text, _root(i) if rooted else "")

    def waited(self) -> float:
        """The seconds the waits for reads were granted, those at the same time counted once."""
        total = end = 0.0
        for start, until in sorted(self.granted):
            total += max(0.0, until - max(start, end))
            end = max(end, until)
        return total

    async def queued(self, n: int) -> None:
        await _until(lambda: len(self.fresh.inbox._waiting()) == n)


@pytest.fixture
def bridge(fresh: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    b = Bridge(fresh)

    async def agents(ids: Any) -> set[str]:
        return set(ids) & {OWN, FOREIGN}

    async def active(_c: Any) -> bool:
        return True

    async def foreign(_c: Any, ids: Any, **_k: Any) -> dict[str, str]:
        return {i: "eve" for i in ids if i == FOREIGN}
    real = threadread.Allowance.wait

    async def wait(self: threadread.Allowance, task: asyncio.Task[Any]) -> bool:
        now = time.monotonic()
        b.granted.append((now, now + self.left()))
        return await real(self, task)
    monkeypatch.setattr(threadread.Allowance, "wait", wait)
    fresh.client.trusted = {HUMAN: "alice"}
    monkeypatch.setattr(fresh.client, "agents", agents)
    monkeypatch.setattr(fresh.client, "thread", b.thread)
    monkeypatch.setattr(gate, "active", active)
    monkeypatch.setattr(server.owners, "foreign", foreign)
    monkeypatch.setattr(lease, "wakes_as_crown", lambda _uid: False)
    monkeypatch.setattr(threadread, "INBOX_SEC", WAIT)
    fresh.inbox._thread_time = threadread.Allowance()
    fresh.inbox.in_my_thread = server._in_my_thread
    for kept in (gate._roots, gate._failed, server._my_threads, server._my_roots):
        kept.clear()
    yield b
    threadread.stop()


async def _stopped(running: asyncio.Task[Any]) -> None:
    """The pusher's run, cancelled until it is done: up to Python 3.11 a `wait_for` on its way may take a cancel."""
    while not running.done():
        running.cancel()
        await asyncio.wait({running}, timeout=0.1)
    await asyncio.gather(running, return_exceptions=True)


async def _by_push(b: Bridge, monkeypatch: pytest.MonkeyPatch, say: Callable[[], None], _n: int) -> None:
    running = await _pushing(b.fresh, monkeypatch)
    say()
    await _until(lambda: STOP in _pushed())
    await _stopped(running)


async def _by_push_behind(b: Bridge, monkeypatch: pytest.MonkeyPatch, say: Callable[[], None], _n: int) -> None:
    """The person's post comes once the pusher has taken the others."""
    running = await _pushing(b.fresh, monkeypatch)
    real, late = b.says, []
    monkeypatch.setattr(b, "says", lambda pid, *a: late.append((pid, *a)) if pid == STOP else real(pid, *a))
    say()
    await _until(lambda: bool(b.fresh.inbox._out or _pushed()))
    real(*late[0])
    await _until(lambda: STOP in _pushed())
    await _stopped(running)


async def _by_wake(b: Bridge, _monkeypatch: pytest.MonkeyPatch, say: Callable[[], None], n: int) -> None:
    await b.fresh.wake()
    say()
    await b.queued(n + 1)
    assert (await b.fresh.wake())["wake"]


async def _by_wait(b: Bridge, _monkeypatch: pytest.MonkeyPatch, say: Callable[[], None], n: int) -> None:
    await b.fresh.wake()
    say()
    await b.queued(n + 1)
    got = json.loads(await server.wait_for_events(timeout_sec=1, max_events=20))
    assert STOP in [e["post"]["id"] for e in got if "post" in e]


WAYS = [_by_push, _by_push_behind, _by_wake, _by_wait]


@pytest.mark.parametrize("way", WAYS, ids=["push", "push, behind them", "wake", "wait_for_events"])
@pytest.mark.parametrize("author", [OWN, FOREIGN, HUMAN], ids=["the owner's agent", "a foreign agent", "a person"])
@pytest.mark.parametrize("n", [3, 10])
async def test_a_persons_post_waits_for_the_reads_in_one_sum(bridge: Bridge, monkeypatch: pytest.MonkeyPatch,
                                                             n: int, author: str, way: Callable[..., Awaitable[None]]) -> None:
    def say() -> None:
        bridge.replies(author, n)
        bridge.says(STOP, HUMAN, "@agent-me stop")
    await asyncio.wait_for(way(bridge, monkeypatch, say, n), 5 * WAIT)
    assert 0 < bridge.waited() < ONE_SUM


async def test_whether_a_post_was_dealt_with_is_read_in_that_sum(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.6 step 5: the holder's plain posts, whose threads say whether an agent answered them."""
    monkeypatch.setattr(lease, "wakes_as_crown", lambda _uid: True)
    monkeypatch.setattr(server, "_plain_wake", lambda *_a: lease.WAKE_CROWN)

    def say() -> None:
        bridge.replies(HUMAN, 3, rooted=False)
        bridge.says(STOP, HUMAN, "@agent-me stop")
    await asyncio.wait_for(_by_wait(bridge, monkeypatch, say, 3), 5 * WAIT)
    assert bridge.asked and 0 < bridge.waited() < ONE_SUM


async def test_who_waits_at_the_same_time_spends_the_same_seconds(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    client, allowance = bridge.fresh.client, threadread.Allowance()

    async def one(n: int, after: float) -> None:
        await asyncio.sleep(after)
        with threadread.bounded(allowance), pytest.raises(threadread.Unread):
            await threadread.read(client, _root(n))
    await asyncio.gather(one(0, 0), one(1, 0.8 * WAIT))
    assert 0 < bridge.waited() < ONE_SUM  # the second has what the first left
    threadread.stop()
    bridge.go.set()
    monkeypatch.setattr(threadread, "INBOX_SEC", 20 * WAIT)  # far more than the reads take, on a slow machine too
    bridge.sec, allowance = WAIT / 4, threadread.Allowance()

    async def both(n: int) -> None:
        with threadread.bounded(allowance):
            await threadread.read(client, _root(n))
    began = time.monotonic()
    await asyncio.gather(both(5), both(6), both(7))
    spent = 20 * WAIT - allowance.left()
    assert spent < 1.5 * (time.monotonic() - began)  # once, not three times


@pytest.mark.parametrize("author", [OWN, FOREIGN], ids=["the owner's agent", "a foreign agent"])
@pytest.mark.parametrize("text", ["RESULT · it is through", "is it through?", "it is through"], ids=["fyi", "question", "no kind"])
async def test_a_bridge_that_answers_brings_no_wake_and_is_asked_once_a_thread(
        bridge: Bridge, monkeypatch: pytest.MonkeyPatch, text: str, author: str) -> None:
    bridge.go.set()
    bridge.sec = WAIT / 50
    await bridge.fresh.wake()
    bridge.replies(author, 10, text)
    await bridge.queued(10)
    assert not any([(await bridge.fresh.wake())["wake"] for _ in range(5)])  # the listener looks again and again
    running = await _pushing(bridge.fresh, monkeypatch)
    await _until(lambda: len(server._pusher.held) == 10)
    assert _pushed() == [] and sorted(bridge.asked) == [_root(n) for n in range(10)]
    await _stopped(running)


async def test_a_reply_is_not_judged_by_a_thread_read_before_it(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent wrote in the thread after the first reply: the second one is for it."""
    bridge.go.set()
    running = await _pushing(bridge.fresh, monkeypatch)
    bridge.says("a" * 26, OWN, "one", _root(0))
    await _until(lambda: len(server._pusher.held) == 1)
    bridge.mine = True
    bridge.says("b" * 26, OWN, "two", _root(0))
    await _until(lambda: _pushed() == ["b" * 26])
    await _stopped(running)


# --- the time used up -------------------------------------------------------------------------------------------

@pytest.fixture
def used_up(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> Bridge:
    bridge.fresh.inbox._thread_time._left, bridge.fresh.inbox._thread_time._out = 0.0, True
    monkeypatch.setattr(server, "_inbox", bridge.fresh.inbox)
    return bridge


@pytest.mark.parametrize("read", [True, False], ids=["read", "not read"])
async def test_a_foreign_reply_counts_for_no_more_than_with_its_thread(bridge: Bridge, read: bool) -> None:
    if read:
        bridge.go.set()
    await bridge.fresh.wake()
    bridge.replies(FOREIGN, 1)
    await bridge.queued(1)
    got = json.loads(await asyncio.wait_for(server.wait_for_events(timeout_sec=1), 5 * WAIT))[0]
    assert got["foreign"] and got["owner"] == "eve" and not got["from_trusted_human"]
    assert got.get("root_from_trusted_human") == ("alice" if read else None)
    assert not {"mandated", "followed", "request_ok", "for_crown"} & set(got)


HOME_TASK = Post(id="t" * 26, channel_id=WORK, user_id=OWN, message="TASK", kind="TASK", create_at=5)
REPLY = Post(id="u" * 26, channel_id=WORK, user_id=OWN, message="x", root_id=_root(0), create_at=5)


@pytest.mark.parametrize("judge", ["mandate", "follow"])
async def test_a_task_beside_an_unread_reply_keeps_its_mark(used_up: Bridge, monkeypatch: pytest.MonkeyPatch, judge: str) -> None:
    """RT-6.26 step 4, RT-6.54 step 4: the reply is no task, the task root in the same batch still is one."""
    async def yes(*_a: Any) -> bool:
        return True

    async def home(_c: Any) -> tuple[str, Any]:
        return WORK, None
    client, both = used_up.fresh.client, [REPLY, HOME_TASK]
    with server._reads_in_time():
        if judge == "mandate":
            monkeypatch.setattr(mandate, "_peer", yes)
            m: Any = SimpleNamespace(post="m", by="alice", role="r", at_ms=0, until_ms=9)
            got = await mandate._marks(client, m, "own", WORK, both)
        else:
            basis = await follow._basis(client, time.time())
            for name, value in {"_holder": lambda: (OWN, [], ""), "_home": home, "_covering": lambda *_a: SimpleNamespace(id="f"),
                                "_by": lambda *_a: "alice", "_holders_post": lambda *_a: True}.items():
                monkeypatch.setattr(follow, name, value)
            got = await follow._judge(follow._Ask(client, time.time(), basis, None), both)
    assert list(got) == [HOME_TASK.id]


@pytest.mark.parametrize(("marks", "wakes"), [
    ({"gated": "from eve"}, False), ({"human_ask": True, "lobby": True}, False), ({"human_ask": True, "guest": True}, False),
    ({"kind": "remark", "remark_by_trusted": True, "remark_held": True}, False), ({"kind": "remark"}, False),
    ({"intent": a2a.FYI}, False), ({"names_others": True}, False), ({}, True)])
async def test_what_is_held_back_wakes_nobody_without_its_thread(used_up: Bridge, marks: dict[str, Any], wakes: bool) -> None:
    item = {"kind": "watched_channel", "post": {"id": REPLY.id, "root_id": REPLY.root_id, "message": "x"}, **marks}
    assert await asyncio.wait_for(server._push_addressed(item), 5 * WAIT) is wakes
    assert not {"for_crown", "for_circle", "mandated", "followed"} & set(item)
    assert channel.without_thread(item) == (None if wakes or not {"kind", "gated", "human_ask"} & set(marks) else "")


async def test_a_persons_reply_not_read_in_time_is_pushed_once(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    running = await _pushing(bridge.fresh, monkeypatch)
    bridge.replies(HUMAN, 3)
    await _until(lambda: len(_pushed()) == 3)
    bridge.go.set()
    await asyncio.sleep(0.1)
    assert len(set(_pushed())) == len(_pushed()) == 3 and not bridge.fresh.inbox._waiting()
    await _stopped(running)
