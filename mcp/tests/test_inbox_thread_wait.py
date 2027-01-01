"""RT-6.63 step 7: a person's post waits for no read made for an agent's. The inbox judges its posts one at a time;
what it waits for thread reads is bounded in sum, and a post whose thread was not read in that time is judged beside
it. The process, its inbox, the gate and the store are the real ones; a thread is read when a test says so."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import test_foreign_unattested as unattested
from fakes import WORK
from test_foreign_unattested import BOB, ME, SIBLING, STRANGER, TEXT, Process, _set
from test_natsbus import until

from choirbus import asks, comeback, follow, foreignsweep, gate, mandate, receipt, server, threadread, unread
from choirbus.events import PostEvent, ReactionEvent
from choirbus.model import Post, Reaction, Thread, UnreadChannel

start, asked = unattested.start, unattested.asked  # the fixtures
ASK, MATTERMOST = "n1:home:500", "z" * 26  # an open ask of the agent's; an account that is nobody the host trusts
WAIT = 0.4  # threadread.INBOX_SEC here
LONG = 20 * WAIT  # what no test comes near while the bound holds


def _root(n: int) -> str:
    return f"{n:02d}" + "r" * 24


class World:
    """One process, whose threads by a Mattermost id are read once `go` is set; `mine`: the agent wrote in them."""

    def __init__(self, p: Process, monkeypatch: pytest.MonkeyPatch) -> None:
        self.p, self.go, self.mine = p, asyncio.Event(), False
        self.asked: list[str] = []
        self.record = b""
        self.at = int(time.time() * 1000)
        self.queued: list[Any] = []
        self.memory: dict[str, Post] = {}
        real, real_put = p.port.thread, p.inbox._queue.put_nowait

        async def thread(root: str) -> Thread:
            self.asked.append(root)
            if root.startswith("n1:"):
                return await real(root)
            await self.go.wait()
            own = (Post(id="n1:home:1", channel_id=WORK, root_id=root, user_id=p.me, message="mine"),) if self.mine else ()
            return Thread(root, posts=(Post(id=root, channel_id=WORK, user_id=f"hu:{ME}", message="hello"), *own))

        def put(event: Any) -> None:
            self.queued.append(event)
            real_put(event)
        monkeypatch.setattr(p.port, "thread", thread)
        monkeypatch.setattr(p.port, "known_post", self.memory.get)
        monkeypatch.setattr(p.inbox._queue, "put_nowait", put)
        monkeypatch.setattr(server, "_get_client", lambda: p.inbox.client)
        p.inbox.in_my_thread = server._in_my_thread

    def comes(self, n: int, uid: str, text: str = TEXT, *, lane: str = "O", **kw: Any) -> str:
        post = Post(**({"id": f"n1:home:{n}", "channel_id": WORK, "user_id": uid, "message": text,
                        "create_at": self.at + n} | kw))
        self.memory[post.id] = post
        self.p.port._tell(PostEvent(post, lane, False))
        return post.id

    def states(self, post: str) -> list[str]:
        """What was put in the agent's queue for the post, in order."""
        return ["held back" if e.held_back else "gated" if e.gated else "as today" for e in self.queued if e.post.id == post]

    async def there(self, post: str, sec: float = 10) -> None:
        await until(lambda: bool(self.states(post)), sec, f"{post} in the queue", lambda: self.queued)


@pytest.fixture(autouse=True)
def short(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(threadread, "INBOX_SEC", WAIT)
    monkeypatch.setattr(follow, "PENDING_SEC", 0)  # no crown is known here: a stranger's reply is no task, at once
    for kept in (gate._roots, gate._failed, server._my_threads, server._my_roots, receipt._owed):
        kept.clear()
    yield
    threadread.stop()


@pytest.fixture
async def world(start: Callable[[], Process], asked: list[str],  # noqa: F811
                monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    async def begin(*, setting: bool = True) -> World:
        p, now = start(), time.time()
        await p.replayed(now)
        await p.attested(now, SIBLING, ME)
        record = await _set() if setting else b""
        w = World(p, monkeypatch)
        w.record = record
        await p.inbox.ensure_connected()
        asks.add(p.me, ASK, ME, kind="question")
        return w
    return begin


# --- a person's post behind agents' posts ----------------------------------------------------------------------

@pytest.mark.parametrize("lane", ["the same thread", "another thread", "a mention", "a direct message", "an answer"])
@pytest.mark.parametrize("ahead", [1, 10])
@pytest.mark.parametrize("author", [SIBLING, STRANGER], ids=["the owner's agent", "a stranger's agent"])
@pytest.mark.parametrize("setting", [True, False], ids=["a setting", "no setting"])
async def test_a_persons_post_waits_for_no_read_made_for_an_agents(
        world: Callable[..., Any], setting: bool, author: str, ahead: int, lane: str) -> None:
    w = await world(setting=setting)
    began = time.monotonic()
    for n in range(ahead):
        w.comes(600 + n, author, root_id=_root(n))
    who, key = f"hu:{ME}", "n1:home:700"
    if lane == "an answer":
        w.p.port._tell(ReactionEvent(Reaction(who, ASK, "three", w.at), WORK))
        await until(lambda: any(e.kind == "reaction" for e in w.queued), LONG, "the answer in the queue")
    else:
        w.comes(700, who, f"@{w.p.me} stop" if lane == "a mention" else "stop",
                **{"the same thread": {"root_id": _root(0)}, "another thread": {"root_id": _root(50)},
                   "a direct message": {"lane": "D", "channel_id": "d" * 26}}.get(lane, {}))
        await w.there(key, LONG)
    assert time.monotonic() - began < 4 * WAIT  # in sum, not for each post


async def test_a_persons_post_in_the_backlog_waits_for_the_reads_in_sum(
        world: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> None:
    w = await world(setting=False)
    posts = [Post(id=f"n1:home:{600 + n}", channel_id=WORK, user_id=SIBLING, message=TEXT, root_id=_root(n),
                  create_at=w.at + n) for n in range(10)]
    posts.append(Post(id="n1:home:700", channel_id=WORK, user_id=f"hu:{ME}", message="stop", create_at=w.at + 700))

    async def after(*_a: Any) -> list[Any]:
        return [(UnreadChannel(WORK), posts)]

    async def read_back(*_a: Any) -> dict[str, Any]:
        return {}
    monkeypatch.setattr(unread, "after", after)
    monkeypatch.setattr(comeback, "read_back", read_back)
    monkeypatch.setattr(w.p.port, "with_links", lambda post: post)
    began = time.monotonic()
    await asyncio.wait_for(w.p.inbox._backfill(), LONG)
    assert time.monotonic() - began < 4 * WAIT and [e.post.id for e in w.queued] == [p.id for p in posts]


# --- the agent's post meanwhile ----------------------------------------------------------------------------------

@pytest.mark.parametrize("mine", [True, False], ids=["in the agent's thread", "in another's"])
async def test_a_stranger_s_reply_waits_at_the_gate_until_its_thread_is_read(
        world: Callable[..., Any], asked: list[str], mine: bool) -> None:  # noqa: F811
    w = await world()
    w.mine = mine
    first, second = (w.comes(600 + n, STRANGER, root_id=_root(n)) for n in range(2))
    w.comes(700, f"hu:{ME}", f"@{w.p.me} stop")
    await w.there("n1:home:700", LONG)
    await asyncio.sleep(6 * foreignsweep.RETRY_SEC)  # judged again meanwhile, its thread not read yet
    assert w.states(first) == w.states(second) == [] and not asked
    assert w.p.kept(first).later and w.p.kept(second).later  # a new process judges them too
    w.comes(701, f"hu:{ME}", f"@{w.p.me} stop")
    await w.there("n1:home:701", WAIT)  # nor does the inbox wait for that later judgement
    w.go.set()
    await w.there(first)
    await w.there(second)
    await asyncio.sleep(6 * foreignsweep.RETRY_SEC)
    assert w.states(first) == w.states(second) == (["held back"] if mine else ["as today"])
    assert len(asked) == mine  # one per person


async def test_an_account_nobody_trusts_is_gated_by_its_thread_once_that_is_read(world: Callable[..., Any]) -> None:
    w = await world(setting=False)
    w.mine = True
    post = w.comes(600, MATTERMOST, id="m" * 26, root_id=_root(0))
    w.comes(700, f"hu:{ME}", f"@{w.p.me} stop")
    await w.there("n1:home:700", LONG)
    assert w.states(post) == []
    w.go.set()
    await w.there(post)
    await asyncio.sleep(6 * foreignsweep.RETRY_SEC)
    assert w.states(post) == ["gated"]


@pytest.mark.parametrize("hours", [1, 48])
@pytest.mark.parametrize("mine", [True, False], ids=["in the agent's thread", "in another's"])
@pytest.mark.parametrize(("setting", "author"), [(True, STRANGER), (True, MATTERMOST), (False, MATTERMOST)],
                         ids=["a setting, a stranger's agent", "a setting, an account nobody trusts",
                              "no setting, an account nobody trusts"])
async def test_a_reply_of_any_age_is_judged_once_its_thread_is_read(
        world: Callable[..., Any], setting: bool, author: str, mine: bool, hours: int) -> None:
    w = await world(setting=setting)
    w.mine = mine
    post = w.comes(600, author, root_id=_root(0), create_at=w.at - hours * 3_600_000,
                   **({"id": "m" * 26} if author == MATTERMOST else {}))
    w.comes(700, f"hu:{ME}", f"@{w.p.me} stop")
    await w.there("n1:home:700", LONG)  # the inbox does not wait for the thread
    assert w.states(post) == []
    w.go.set()
    await w.there(post)
    await asyncio.sleep(6 * foreignsweep.RETRY_SEC)
    held = setting and author == STRANGER  # the setting judges the bus's authors
    assert w.states(post) == [("held back" if held else "gated") if mine else "as today"]


@pytest.mark.parametrize("setting", [True, False], ids=["a setting", "no setting"])
async def test_a_new_process_judges_an_old_reply_from_what_the_store_keeps(
        world: Callable[..., Any], start: Callable[[], Process], setting: bool,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch) -> None:
    w = await world(setting=setting)
    old = {"id": "m" * 26, "root_id": _root(0), "create_at": w.at - 48 * 3_600_000}
    post = w.comes(600, MATTERMOST, **old)
    await until(lambda: w.p.kept(post) is not None and w.p.kept(post).later, 10, "it waits at the gate")
    await w.p.end()
    threadread.stop()
    assert w.states(post) == []
    w2 = World(start(), monkeypatch)
    w2.mine = True
    w2.go.set()
    await w2.p.replayed(time.time(), *([w.record] if setting else []))
    await w2.p.inbox.ensure_connected()
    w2.comes(600, MATTERMOST, **old)
    await w2.there(post)
    await asyncio.sleep(6 * foreignsweep.RETRY_SEC)
    assert w2.states(post) == ["gated"]


async def test_a_new_process_judges_a_reply_whose_thread_was_not_read(
        world: Callable[..., Any], start: Callable[[], Process], asked: list[str],  # noqa: F811
        monkeypatch: pytest.MonkeyPatch) -> None:
    w = await world()
    post = w.comes(600, STRANGER, root_id=_root(0))
    await until(lambda: w.p.kept(post) is not None and w.p.kept(post).later, 10, "it waits at the gate")
    await w.p.end()
    threadread.stop()
    assert w.states(post) == []
    w2 = World(start(), monkeypatch)
    w2.mine = True
    w2.go.set()
    await w2.p.replayed(time.time(), w.record)
    await w2.p.inbox.ensure_connected()
    w2.comes(600, STRANGER, root_id=_root(0))
    await w2.there(post)
    await asyncio.sleep(6 * foreignsweep.RETRY_SEC)
    assert w2.states(post) == ["held back"] and len(asked) == 1


async def test_a_connection_that_ends_during_the_read_loses_no_reply(world: Callable[..., Any]) -> None:
    w = await world()
    post = w.comes(600, STRANGER, root_id=_root(0))
    await until(lambda: bool(w.asked), 10, "the read")
    await w.p.inbox.close()
    w.go.set()
    await w.p.inbox.ensure_connected()
    w.comes(600, STRANGER, root_id=_root(0))  # the next connection brings it again
    await w.there(post)
    await asyncio.sleep(6 * foreignsweep.RETRY_SEC)
    assert w.states(post) == ["as today"]


async def test_the_receipt_of_a_reply_is_owed_once_its_thread_is_read(
        world: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> None:
    w = await world(setting=False)
    w.mine = True
    owed: list[tuple[str, bool]] = []

    async def arrived(_client: Any, post: Post, _uid: str, _gated: bool, mine: bool, *_a: Any) -> None:
        owed.append((post.id, mine))
    monkeypatch.setattr(receipt, "arrived", arrived)
    post = w.comes(600, SIBLING, root_id=_root(0))
    await w.there(post, LONG)
    assert owed == []
    w.go.set()
    await until(lambda: bool(owed), 10, "the receipt")
    assert owed == [(post, True)]


# --- the reads --------------------------------------------------------------------------------------------------

async def test_who_else_waits_for_the_thread_gets_it(world: Callable[..., Any]) -> None:
    w = await world()
    other = asyncio.create_task(threadread.read(w.p.inbox.client, _root(0)))
    with threadread.bounded(threadread.Allowance()):
        with pytest.raises(threadread.Unread):
            await threadread.read(w.p.inbox.client, _root(0))
        assert threadread.unread()
    assert not threadread.unread()
    w.go.set()
    assert (await other).root_id == _root(0) and w.asked == [_root(0)]


async def test_the_wait_for_a_place_counts(world: Callable[..., Any]) -> None:
    w = await world()
    others = [asyncio.create_task(threadread.read(w.p.inbox.client, _root(n))) for n in range(threadread.MAX_READS)]
    await until(lambda: len(w.asked) == threadread.MAX_READS, 10, "every place taken")
    with threadread.bounded(threadread.Allowance()), pytest.raises(threadread.Unread):
        async with asyncio.timeout(LONG):  # in this task, whose reads are bounded
            await threadread.read(w.p.inbox.client, _root(50))
    w.go.set()
    await asyncio.gather(*others)


async def test_a_thread_in_memory_waits_for_no_place(world: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> None:
    w = await world()
    client, bus = w.p.inbox.client, Thread("n1:home:9")
    others = [asyncio.create_task(threadread.read(client, _root(n))) for n in range(threadread.MAX_READS)]
    await until(lambda: len(w.asked) == threadread.MAX_READS, 10, "every place taken")

    async def thread(_root_id: str) -> Thread:
        return bus
    monkeypatch.setattr(w.p.port, "thread", thread)
    with threadread.bounded(threadread.Allowance()):
        async with asyncio.timeout(LONG):
            assert await threadread.read(client, "n1:home:9") is bus
    w.go.set()
    await asyncio.gather(*others)


@pytest.mark.parametrize("newer", [True, False], ids=["a newer post", "no newer post"])
async def test_a_read_under_way_is_not_kept_past_a_newer_post(world: Callable[..., Any], newer: bool) -> None:
    """Who waits for it still gets it; the next one reads afresh."""
    w = await world()
    client = w.p.inbox.client

    async def waits() -> Thread:
        with threadread.bounded(threadread.Allowance(_left=LONG)):
            return await threadread.read(client, _root(0))
    waiting = asyncio.create_task(waits())
    await until(lambda: w.asked == [_root(0)], 10, "the read is under way")
    if newer:
        threadread.news(_root(0))
    w.go.set()
    assert (await waiting).root_id == _root(0)
    await waits()
    assert w.asked == [_root(0)] * (2 if newer else 1)


async def test_with_the_time_used_up_only_what_is_there_is_read(world: Callable[..., Any]) -> None:
    w = await world()
    client, allowance = w.p.inbox.client, threadread.Allowance()
    bus = Thread("n1:home:9")

    async def thread(root: str) -> Thread:
        w.asked.append(root)
        return bus
    with threadread.bounded(allowance):
        with pytest.raises(threadread.Unread):
            await threadread.read(client, _root(0))
        w.asked.clear()
        with pytest.raises(threadread.Unread):
            await threadread.read(client, _root(1))
        assert w.asked == []
        w.go.set()
        await until(lambda: all(t.done() for t in threadread._reads.values()), 10, "the first read ends")
        assert (await threadread.read(client, _root(0))).root_id == _root(0) and w.asked == []
        w.p.port.thread = thread
        assert await threadread.read(client, "n1:home:9") is bus


async def test_the_time_comes_back_evenly_and_after_a_read_that_ran_out_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, ended = [100.0], [True]

    class Read:
        def done(self) -> bool:
            return ended[0]
    task: Any = Read()

    async def wait(_tasks: Any, *, timeout: float) -> None:
        clock[0] += min(timeout, WAIT / 2) if ended[0] else timeout
    monkeypatch.setattr(threadread, "asyncio", SimpleNamespace(wait=wait, Semaphore=asyncio.Semaphore))
    monkeypatch.setattr(threadread, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    a = threadread.Allowance(_at=100.0)
    assert await a.wait(task)
    assert a.left() == pytest.approx(WAIT / 2)
    clock[0] += threadread.AGAIN_SEC / 4
    assert a.left() == pytest.approx(0.75 * WAIT)
    ended[0] = False
    assert not await a.wait(task)
    clock[0] += threadread.AGAIN_SEC / 2
    assert not await a.wait(task) and a.left() == 0  # the time comes back all the same
    clock[0] += threadread.AGAIN_SEC * 0.49
    assert a.left() == 0
    clock[0] += threadread.AGAIN_SEC * 0.02
    assert a.left() == WAIT


async def test_a_thread_the_inbox_did_not_wait_for_counts_as_no_failure(world: Callable[..., Any]) -> None:
    w = await world()
    client = w.p.inbox.client
    with threadread.bounded(threadread.Allowance()):
        assert await gate.thread_facts(client, _root(0)) is None
    w.go.set()
    assert (await gate.thread_facts(client, _root(0))) is not None


@pytest.mark.parametrize("judge", ["mandate", "follow"])
async def test_whether_a_reply_is_a_task_waits_for_its_thread_no_longer(world: Callable[..., Any], judge: str) -> None:
    w = await world()
    client = w.p.inbox.client
    post = Post(id="n1:home:600", channel_id=WORK, user_id=BOB, message="x", root_id=_root(0))
    with threadread.bounded(threadread.Allowance()), pytest.raises(threadread.Unread):
        ask = follow._Ask(client, time.time(), await follow._basis(client, time.time()), None)
        async with asyncio.timeout(LONG):  # in this task, whose reads are bounded
            await (mandate._in_task(client, post, WORK) if judge == "mandate" else follow._in_task(ask, post, WORK, BOB))
