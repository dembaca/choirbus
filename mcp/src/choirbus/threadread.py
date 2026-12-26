"""One read per thread at a time, shared by everyone who judges a post by it (RT-6.17 step 1).

A thread is read through the bridge, which may take half a minute, while a wake check waits
15 s at most and is given up when its caller leaves. So the read is a task of its own: a caller
that is cancelled ends only its waiting, the others still get the thread, and one that ended
with nobody waiting is kept KEEP_SEC for the next to ask. Nothing is kept of a read that fails
or runs out of time: the next call reads again (gate.py keeps its own short memory of it)."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING, Any

from . import identity

if TYPE_CHECKING:
    from .model import Thread
    from .port import ChatPort

# Reads at once; one more waits for its place.
MAX_READS = 4
# One read, from getting its place: as long as a hook API route may take (hookapi.ROUTE_TIMEOUT_SEC).
READ_SEC = 90.0
KEEP_SEC = 60.0

# By client, its NATS name and the root: another client, or a new name, reads for itself.
_Key = tuple[Any, str, str]
_reads: dict[_Key, asyncio.Task[Thread]] = {}
_places = asyncio.Semaphore(MAX_READS)


class Ended(ConnectionError):
    """The bus stopped while the thread was read."""


async def read(client: ChatPort, root_id: str) -> Thread:
    """client.thread(root_id), joined when it is under way. Raises what the read raises."""
    key = (client, identity.nats_name(client), root_id)
    task = _reads.get(key) or _start(key)
    await asyncio.wait({task})  # cancelled here, the task goes on
    _drop(key, task)  # taken: the next call reads afresh
    if task.cancelled():
        raise Ended("the bus stopped")
    return task.result()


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
