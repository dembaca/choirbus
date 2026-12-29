"""One read per thread at a time, shared by everyone who judges a post by it (RT-6.17 step 1).

A thread is read through the bridge, which may take half a minute, while a wake check waits
15 s at most and is given up when its caller leaves. So the read is a task of its own: a caller
that is cancelled ends only its waiting, the others still get the thread, and one that ended
with nobody waiting is kept KEEP_SEC for the next to ask. Nothing is kept of a read that fails
or runs out of time: the next call reads again (gate.py keeps its own short memory of it).

The inbox judges its posts one at a time, and so does the hand-over to the agent, so a person's post
waits for no read made for an agent's (RT-6.63 step 7): what both wait for reads is bounded in one sum
(`Allowance`, `bounded`)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

from . import identity
from .ids import NATS_POST

if TYPE_CHECKING:
    from .model import Thread
    from .port import ChatPort

# Reads at once; one more waits for its place.
MAX_READS = 4
# One read, from getting its place: as long as a hook API route may take (hookapi.ROUTE_TIMEOUT_SEC).
READ_SEC = 90.0
KEEP_SEC = 60.0
# What the inbox waits for reads in sum, the wait for a place included; used up, it is whole again after AGAIN_SEC.
INBOX_SEC = 2.0
AGAIN_SEC = 30.0

# By client, its NATS name and the root: another client, or a new name, reads for itself.
_Key = tuple[Any, str, str]
_reads: dict[_Key, asyncio.Task[Thread]] = {}
_places = asyncio.Semaphore(MAX_READS)


class Ended(ConnectionError):
    """The bus stopped while the thread was read."""


class Unread(TimeoutError):
    """The inbox waits no longer for this thread; a read under way goes on, for the others and for KEEP_SEC."""


_UNREAD = "the inbox waits no longer for the thread"


@dataclass
class Allowance:
    """The time one session's inbox and hand-over may still wait for thread reads. It comes back evenly, INBOX_SEC in
    AGAIN_SEC; once a read ran out of it there is none until it is whole again. So posts in a row wait for little more
    than INBOX_SEC in all, however many they are. Who waits at the same time spends the same seconds."""

    _left: float = field(default_factory=lambda: INBOX_SEC)
    _at: float = field(default_factory=time.monotonic)
    _out: bool = False
    _waiting: int = 0

    def left(self) -> float:
        now = time.monotonic()
        rate = -1.0 if self._waiting else INBOX_SEC / AGAIN_SEC
        self._left = max(0.0, min(INBOX_SEC, self._left + (now - self._at) * rate))
        self._at = now
        self._out = self._out and self._left < INBOX_SEC
        return 0.0 if self._out else self._left

    async def wait(self, task: asyncio.Task[Any]) -> bool:
        """Whether the task ended in what is left."""
        sec = self.left()
        self._waiting += 1
        try:
            await asyncio.wait({task}, timeout=sec)
        finally:
            self.left()
            self._waiting -= 1
        if sec and not task.done():
            self._left, self._out = 0.0, True
        return task.done()


@dataclass
class _Bound:
    """One post on its way through the inbox: `task` alone is bound, no task or timer started on the way."""

    allowance: Allowance
    task: asyncio.Task[Any] | None
    unread: bool = False


_bound: ContextVar[_Bound | None] = ContextVar("thread_read_bound", default=None)


@contextmanager
def bounded(allowance: Allowance) -> Iterator[None]:
    """The reads this task waits for inside, one post's, wait for `allowance` at most; then they raise Unread."""
    token = _bound.set(_Bound(allowance, asyncio.current_task()))
    try:
        yield
    finally:
        _bound.reset(token)


def _here() -> _Bound | None:
    bound = _bound.get()
    return bound if bound is not None and bound.task is asyncio.current_task() else None


def unread() -> bool:
    """A thread of the post this task judges was not read within the allowance: what was said without it is unsure."""
    bound = _here()
    return bound is not None and bound.unread


async def read(client: ChatPort, root_id: str) -> Thread:
    """client.thread(root_id), joined when it is under way. Raises what the read raises, and Unread in the inbox's
    way (`bounded`), where one already read does for the post's whole way (`news`)."""
    key = (client, identity.nats_name(client), root_id)
    bound = _here()
    if bound is None:
        task = _reads.get(key) or _start(key)
        await asyncio.wait({task})  # cancelled here, the task goes on
    else:
        task = await _within(bound, key)
    if bound is None or NATS_POST.fullmatch(root_id):
        _drop(key, task)  # taken, or in memory anyway: the next call reads afresh
    if task.cancelled():
        raise Ended("the bus stopped")
    return task.result()


def news(root_id: str) -> None:
    """A post of the thread came: no thread read before it is kept. One under way still serves who waits for it."""
    for key, task in list(_reads.items()):
        if key[2] == root_id and task.done():
            _drop(key, task)
        elif key[2] == root_id:
            task.add_done_callback(partial(_drop, key))


async def told(judged: Awaitable[bool]) -> bool:
    """A judgement by a thread, no where that was not read in time: the other posts of a batch keep theirs."""
    with suppress(Unread):
        return await judged
    return False


async def _within(bound: _Bound, key: _Key) -> asyncio.Task[Thread]:
    """The read, ended within what the allowance has left. With nothing left no read of the bridge begins: only one
    under way that has ended, or a bus post's thread, which is in memory, is taken."""
    task = _reads.get(key)
    if task is None and (bound.allowance.left() or NATS_POST.fullmatch(key[2])):
        task = _start(key)
    if task is not None and await bound.allowance.wait(task):
        return task
    bound.unread = True
    raise Unread(_UNREAD)


def stop() -> None:
    """The session left the bus, or the server ends: so do the reads."""
    global _places
    for task in _reads.values():
        task.cancel()
    _reads.clear()
    _places = asyncio.Semaphore(MAX_READS)


def _start(key: _Key) -> asyncio.Task[Thread]:
    task = _reads[key] = asyncio.create_task(_read(key[0], key[2]))
    task.add_done_callback(partial(_done, key))
    return task


async def _read(client: ChatPort, root_id: str) -> Thread:
    if NATS_POST.fullmatch(root_id):
        return await client.thread(root_id)  # in memory: it waits for no place
    async with _places, asyncio.timeout(READ_SEC):
        return await client.thread(root_id)


def _done(key: _Key, task: asyncio.Task[Thread]) -> None:
    if task.cancelled() or task.exception() is not None:  # retrieved, also with nobody waiting
        _drop(key, task)
    else:
        task.get_loop().call_later(KEEP_SEC, _drop, key, task)


def _drop(key: _Key, task: asyncio.Task[Thread]) -> None:
    if _reads.get(key) is task:
        del _reads[key]
