"""RT-6.17 step 1 (#1702): a thread is read once at a time, in a task of its own. A caller that leaves ends only its
own waiting; what the read brought is there for the next one, and a read that failed leaves nothing. At most
MAX_READS at once, each at most READ_SEC; leaving the bus and the server's end cancel them."""

from __future__ import annotations

import asyncio
import gc
from typing import Any

import pytest
from fakes import FakeChat

from choirbus import compose, gate, identity, server, threadread
from choirbus.model import Post, Thread

ROOT, UID, OTHER = "r" * 26, "u" * 26, "o" * 26


class Slow(FakeChat):
    """thread() waits for `go`, then answers with a thread this session posted in, or raises `fail`."""

    def __init__(self) -> None:
        super().__init__(uid=UID)
        self.go = asyncio.Event()
        self.asked: list[str] = []
        self.running = self.peak = 0
        self.fail: Exception | None = None

    async def thread(self, post_id: str) -> Thread:
        self.asked.append(post_id)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await self.go.wait()
        finally:
            self.running -= 1
        if self.fail is not None:
            raise self.fail
        return Thread(post_id, posts=(Post(id=post_id, user_id=OTHER, message="x"),
                                Post(id="m" * 26, root_id=post_id, user_id=UID, message="on it")))


@pytest.fixture
async def unhandled() -> Any:
    """What the event loop reports as nobody's: an exception never retrieved, a task destroyed."""
    said: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: said.append(context))
    return said


@pytest.fixture
async def chat() -> Any:
    yield Slow()
    threadread.stop()


async def begun(chat: Slow, reads: int = 1) -> None:
    async with asyncio.timeout(3):
        while len(chat.asked) < reads:
            await asyncio.sleep(0)


async def left(*tasks: asyncio.Task[Any]) -> None:
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_one_of_two_waiters_leaves_and_the_other_gets_the_thread(chat: Slow) -> None:
    one, two = (asyncio.create_task(threadread.read(chat, ROOT)) for _ in range(2))
    await begun(chat)
    await left(one)
    chat.go.set()
    got = await asyncio.wait_for(two, 3)
    assert got.root_id == ROOT and chat.asked == [ROOT]
    assert not threadread._reads


async def test_what_nobody_waited_for_is_kept_for_the_next_and_then_read_afresh(chat: Slow, monkeypatch: Any) -> None:
    monkeypatch.setattr(threadread, "KEEP_SEC", 0.2)
    one = asyncio.create_task(threadread.read(chat, ROOT))
    await begun(chat)
    await left(one)
    chat.go.set()
    await asyncio.sleep(0.05)
    assert (await threadread.read(chat, ROOT)).root_id == ROOT and chat.asked == [ROOT]
    await threadread.read(chat, ROOT)  # taken once: this one reads
    assert chat.asked == [ROOT] * 2
    one = asyncio.create_task(threadread.read(chat, ROOT))
    await begun(chat, 3)
    await left(one)
    await asyncio.sleep(0.4)
    assert not threadread._reads  # not kept longer than KEEP_SEC


async def test_a_failed_read_leaves_nothing_and_says_nothing(chat: Slow, unhandled: Any) -> None:
    chat.fail = ConnectionError("down")
    chat.go.set()
    with pytest.raises(ConnectionError):
        await threadread.read(chat, ROOT)
    chat.go.clear()
    one = asyncio.create_task(threadread.read(chat, ROOT))
    await begun(chat, 2)
    await left(one)
    chat.go.set()  # it fails with nobody waiting
    await asyncio.sleep(0.05)
    assert not threadread._reads
    gc.collect()
    await asyncio.sleep(0)
    assert unhandled == []
    chat.fail = None
    assert (await threadread.read(chat, ROOT)).root_id == ROOT and len(chat.asked) == 3


async def test_a_read_ends_after_its_time(chat: Slow, monkeypatch: Any) -> None:
    assert threadread.READ_SEC == 90.0
    monkeypatch.setattr(threadread, "READ_SEC", 0.05)
    one = asyncio.create_task(threadread.read(chat, ROOT))
    await asyncio.wait({one}, timeout=3)
    with pytest.raises(TimeoutError):
        one.result()
    assert not threadread._reads and chat.running == 0


async def test_a_few_reads_at_once_and_one_more_waits_for_its_place(chat: Slow) -> None:
    roots = [f"{n:026}" for n in range(threadread.MAX_READS + 2)]
    all_ = [asyncio.create_task(threadread.read(chat, r)) for r in roots]
    await begun(chat, threadread.MAX_READS)
    await asyncio.sleep(0.05)
    assert chat.asked == roots[:threadread.MAX_READS]  # nobody was displaced
    chat.go.set()
    got = await asyncio.wait_for(asyncio.gather(*all_), 3)
    assert [t.root_id for t in got] == roots and chat.peak == threadread.MAX_READS == 4


async def test_leaving_the_bus_and_the_servers_end_cancel_the_reads(chat: Slow, unhandled: Any) -> None:
    waits = asyncio.create_task(threadread.read(chat, ROOT))
    gone = asyncio.create_task(threadread.read(chat, OTHER))
    await begun(chat, 2)
    await left(gone)
    await compose.stop_nats(chat)  # what _leave_bus, the lifespan's end and a signal's exit call
    with pytest.raises(threadread.Ended):  # an error of the read, not the caller's own cancellation
        await asyncio.wait_for(waits, 3)
    await asyncio.sleep(0)
    assert chat.running == 0 and not threadread._reads
    gc.collect()
    await asyncio.sleep(0)
    assert unhandled == []


async def test_another_client_or_a_new_name_reads_for_itself(chat: Slow, monkeypatch: Any) -> None:
    name = ["a" * 25]
    monkeypatch.setattr(identity, "nats_name", lambda _client: name[0])
    other = Slow()
    first = asyncio.create_task(threadread.read(chat, ROOT))
    await begun(chat)
    second = asyncio.create_task(threadread.read(other, ROOT))
    await begun(other)
    name[0] = "b" * 25
    third = asyncio.create_task(threadread.read(chat, ROOT))
    await begun(chat, 2)
    await left(first, second, third)


@pytest.mark.parametrize("who", ["the gate", "the push"])
async def test_a_caller_cut_short_finds_the_thread_the_next_time(chat: Slow, monkeypatch: Any, who: str) -> None:
    """Both judges of a reply read through here: gate.in_thread (the posts of a session without an inbox) and
    server._in_my_thread (what waits in the inbox)."""
    monkeypatch.setattr(gate, "_roots", {})
    monkeypatch.setattr(gate, "_failed", {})
    monkeypatch.setattr(server, "_my_threads", set())
    monkeypatch.setattr(server, "_my_roots", set())
    monkeypatch.setattr(server, "_get_client", lambda: chat)

    async def mine() -> bool:
        if who == "the push":
            return bool(await server._in_my_thread({"post": {"id": "x", "root_id": ROOT}}, UID))
        return bool((await gate.in_thread(chat, ROOT, UID) or (False,))[0])

    cut = asyncio.create_task(mine())
    await begun(chat)
    await left(cut)
    assert not gate._failed
    chat.go.set()
    await asyncio.sleep(0.05)
    assert await mine() and chat.asked == [ROOT]
