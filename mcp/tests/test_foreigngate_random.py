"""RT-6.63 steps 5 to 7 as a whole, by a seeded random walk over what can happen to held foreign requests: a post
arrives (a stranger's, or an approved person's), the carrier goes unread and comes back, the owner answers "Once" or
"No", the agent collects what it was handed, the host reconnects, restarts, the store's lock is taken (before a
step, or after its n-th write until the step ends), its writes fail, a connect is cancelled, a held post is
edited. After each walk, once everything settled:

- a post the owner released is delivered exactly once, an approved person's post exactly once;
- no stranger's text reaches the agent unless the owner released exactly that text;
- at no point is more than one ask open per person, home and agent, and per process at most one ask goes out per
  entry (a new process may close the earlier one's ask and ask once anew; an edited post is asked about anew);
- no entry is left with its ask's slot reserved (RESERVED), before the last restart nor after it;
- an ask still open at the end is one the process that runs sent (RT-6.63 step 7);
- no owner's answer is lost while its process runs: an answered ask keeps its answer, unless the post was edited
  after it (one still waiting for the store's lock when the process ends is asked anew).

The agent's collecting is never faulted: a collection whose write cannot land before its process ends is handed
over again by the next one (at least once, never lost). CB_FOREIGN_SEEDS sets how many walks (CI: the default); a failing seed is named in the test's id, and
CB_FOREIGN_SEED runs that one alone.
"""

# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name
from __future__ import annotations

from collections.abc import Iterator

import asyncio
import contextlib
import logging
import dataclasses
import functools
import os
import random
import time
from collections import Counter
from types import SimpleNamespace
from typing import Any

import pytest
from test_foreigngate import AGENT, HOME, OWNER_ID, TEXT, _setting, gatehost  # noqa: F401
from test_foreigngate_rejudge import _judging, _wait_setting
from test_foreigngate_release import Port, _restart, quick  # noqa: F401
from test_follow import world  # noqa: F401 — the pinned host
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import foreignanswer, asks, foreigngate, foreignhold, foreignpost, foreignrecord, keystore
from choirbus.foreignhold import Held
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent

_ONE = os.environ.get("CB_FOREIGN_SEED")
SEEDS = [int(_ONE)] if _ONE else range(int(os.environ.get("CB_FOREIGN_SEEDS", "150")))
STEPS = 24
PEOPLE = ("hu:s1", "hu:s2", "hu:alice")  # two strangers and an approved person
OPS = ("post", "post", "post", "answer", "answer", "collect", "reconnect", "restart", "unread", "lock", "fail",
       "cancel", "edit", "midlock")


class Walk:
    """One seeded walk and what it saw."""

    def __init__(self, seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rnd = random.Random(seed)
        self.client = Port()
        self.g = _judging(self.client)
        self.n = 0
        self.unread = False
        self.fails = 0
        self.delivered: Counter[str] = Counter()
        self.texts: dict[str, str] = {}         # post id -> the text the owner released ("Once")
        self.answered: dict[str, str] = {}      # post id -> the ask the owner answered
        self.edited: set[str] = set()
        self.lock_at = 0                        # midlock: the lock is taken after this many writes of a step
        self.held_lock: tuple[Any, Any] | None = None
        self.asks_seen: dict[tuple[str, str], set[str]] = {}  # (asking process, post id) -> its asks seen open
        self.problems: list[str] = []
        self.ops: list[str] = []
        real_current, real_save = foreigngate.current, keystore.HostFile.save

        async def current(now: float | None = None) -> foreignrecord.Setting:
            return _wait_setting() if self.unread else await real_current(now)

        def save(store: Any, name: str, value: str) -> None:
            if self.fails > 0:
                self.fails -= 1
                raise OSError(28, "No space left on device")
            real_save(store, name, value)
            self.lock_at -= 1
            if self.lock_at == 0:  # this write landed, the next ones of this step find the lock taken
                self.held_lock = (store, store.try_lock(foreignhold._name()))
        self.threads: set[asyncio.Future[Any]] = set()
        self.loop: asyncio.AbstractEventLoop | None = None

        async def to_thread(fn: Any, *a: Any, **kw: Any) -> Any:
            """As asyncio.to_thread, its call kept: a cancelled caller leaves it running, as a thread does."""
            loop = asyncio.get_running_loop()
            fut = loop.run_in_executor(None, functools.partial(fn, *a, **kw))
            if loop is self.loop:  # a loop of its own (asyncio.run in a thread) ends with its own call
                self.threads.add(fut)
            return await asyncio.shield(fut)
        self.sent: dict[str, str] = {}          # the asks that went out to the owner's chat -> their post
        real_post_ask = foreigngate.post_ask

        async def post_ask(client: Any, ask: Any) -> str:
            assert real_post_ask is not None
            got = await real_post_ask(client, ask)
            self.sent[got] = ask.held.post
            return got
        monkeypatch.setattr(foreigngate, "post_ask", post_ask)
        monkeypatch.setattr(foreigngate, "current", current)
        monkeypatch.setattr(keystore.HostFile, "save", save)
        monkeypatch.setattr(asyncio, "to_thread", to_thread)

    # --- the steps ---------------------------------------------------------------------------------------------

    async def post(self) -> None:
        self.n += 1
        pid = f"w{self.n:03d}" + "q" * 22
        p = Post(id=pid, channel_id="c", user_id=self.rnd.choice(PEOPLE), create_at=int(time.time() * 1000),
                 message=f"@{AGENT} {TEXT} #{self.n}")
        self.client.memory[pid] = p
        await self.g.inbox._classified(ClassifiedEvent(kind="mention", post=p), None)

    async def answer(self) -> None:
        """The owner answers an ask as the chat shows it: one that went out and is not marked closed, whatever
        the store holds of it yet."""
        open_now = sorted(self._open_in_chat())
        if not open_now:
            return
        ask, pid = self.rnd.choice(open_now)
        emoji = self.rnd.choice(("two", "two", "three"))   # Once, Once, No
        asks.add(AGENT, ask, "dembaca", kind="question")
        await self.g.for_model(ask, OWNER_ID, emoji)
        self.answered[pid] = ask
        if emoji == "two":
            self.texts[pid] = self.client.memory[pid].message

    def _open_in_chat(self) -> list[tuple[str, str]]:
        closed = {post for post, _emoji in self.client.marked}
        held = foreignhold.held_for(AGENT)
        return [(ask, pid) for ask, pid in self.sent.items()
                if ask not in closed and pid in held and not held[pid].answer and ask not in self.answered.values()]

    async def collect(self) -> None:
        events, self.g.inbox.queued[:] = list(self.g.inbox.queued), []
        for e in events:
            if e.held_back:
                continue
            self.delivered[e.post.id] += 1
            self._check_text(e.post)
            self.g.collected(e.post)
        await self._settle_tasks()

    async def reconnect(self) -> None:
        await self.g.connected()

    async def restart(self) -> None:
        """The process ends (its tasks, timers and threads with it), a new one starts and connects."""
        await self._end_process()
        kept = foreignhold.held_for(AGENT)  # the consumer reads again from the read mark: what was not collected
        uncollected = [p for p in self.client.memory if p not in kept and not self.delivered[p]]
        # an answer still waiting for the store's lock ends with the process: the new one asks anew (RT-6.63 step 7)
        self.answered = {p: a for p, a in self.answered.items() if p in kept and kept[p].answer}
        self.g.inbox.queued.clear()                          # what the agent had not collected dies with it
        _restart()
        self.g = _judging(self.client)
        await self.g.connected()
        for pid in uncollected:                              # the read mark did not pass them: read again
            p = self.client.memory[pid]
            await self.g.inbox._classified(ClassifiedEvent(kind="mention", post=p), None)

    async def _end_process(self) -> None:
        """Its tasks settled, the threads a cancelled caller left running ended, its timers gone."""
        await self._settle_tasks()
        while running := [f for f in self.threads if not f.done()]:
            await asyncio.wait(running)
        self.threads.clear()
        for _loop, handle in self.g._timers.values():
            handle.cancel()

    async def unread_toggle(self) -> None:
        self.unread = not self.unread

    async def lock(self) -> None:
        store = foreignhold._store()
        handle = store.try_lock(foreignhold._name())
        try:
            await self._one(exclude=("lock", "fail", "restart", "collect"))
        finally:
            if handle is not None:
                store.unlock(handle)

    async def midlock(self) -> None:
        """The lock taken by another process right after the n-th write of a step, until the step ends."""
        self.lock_at = self.rnd.randint(1, 3)
        try:
            await self._one(exclude=("lock", "fail", "restart", "collect", "midlock"))
        finally:
            self.lock_at = 0
            if self.held_lock is not None:
                store, handle = self.held_lock
                if handle is not None:
                    store.unlock(handle)
                self.held_lock = None

    async def fail(self) -> None:
        self.fails = self.rnd.randint(1, 4)
        try:
            await self._one(exclude=("lock", "fail", "restart", "collect"))
        finally:
            self.fails = 0

    async def cancel(self) -> None:
        task = asyncio.ensure_future(self.g.connected())
        for _ in range(self.rnd.randint(0, 6)):
            await asyncio.sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def edit(self) -> None:
        held = [p for p, h in foreignhold.held_for(AGENT).items() if not h.gone]
        if not held:
            return
        pid = self.rnd.choice(held)
        old = self.client.memory[pid]
        self.client.memory[pid] = dataclasses.replace(old, message=old.message + " (edited)",
                                                      edit_at=int(time.time() * 1000) + 1000)
        self.edited.add(pid)

    # --- running and checking ------------------------------------------------------------------------------------

    async def _one(self, exclude: tuple[str, ...] = ()) -> None:
        op = self.rnd.choice([o for o in OPS if o not in exclude])
        self.ops.append(op)
        await getattr(self, "unread_toggle" if op == "unread" else op)()
        self._check_asks()

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        for _ in range(STEPS):
            await self._one()
        await self.settle()

    async def settle(self) -> None:
        """Faults gone, the carrier read; the timers run, the agent collects, and a last restart hands over what is
        still owed."""
        self.unread, self.fails = False, 0
        for _ in range(3):
            await asyncio.sleep(0.15)
            await self.reconnect()
            await self.collect()
        self.problems += [f"{pid} left with its ask's slot reserved in its process" for pid, h in
                          foreignhold.held_for(AGENT).items() if h.ask == foreignhold.RESERVED]
        await self.restart()
        for _ in range(2):
            await asyncio.sleep(0.15)
            await self.collect()

    async def _settle_tasks(self) -> None:
        while pending := [t for t in self.g._tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    def _check_text(self, post: Post) -> None:
        if post.user_id == "hu:alice":
            return
        if self.texts.get(post.id) != post.message:
            self.problems.append(f"a stranger's text reached the agent unreleased: {post.id} {post.message!r}")

    def _check_asks(self) -> None:
        now = time.time()
        per: Counter[tuple[str, str, str]] = Counter(
            (h.anchor, h.home, h.agent) for h in foreignhold.held_for(AGENT).values() if h.asking(now))
        if many := [k for k, n in per.items() if n > 1]:
            self.problems.append(f"more than one open ask for {many}")
        for h in foreignhold.held_for(AGENT).values():
            if h.asking(now):
                self._one_ask_here(h)

    def _one_ask_here(self, h: Held) -> None:
        """Per process at most one ask per entry (`by`: the process that sent it), an edited post aside (`ask_anew`)."""
        if h.ask == foreignhold.RESERVED or h.post in self.edited:
            return
        seen = self.asks_seen.setdefault((h.by, h.post), set())
        seen.add(h.ask)
        if len(seen) == 2:
            self.problems.append(f"{h.post} asked about twice in one process: {sorted(seen)}")

    def verdict(self) -> list[str]:
        """What broke a promise: a post delivered twice, a released or approved one not exactly once, a lost answer."""
        kept = foreignhold.held_for(AGENT)
        return (self.problems + [f"{pid} delivered {n} times" for pid, n in self.delivered.items() if n > 1]
                + [f"{pid} released, delivered {self.delivered[pid]} times" for pid, h in kept.items()
                   if self._owed(pid, h)]
                + [f"{pid} of an approved person delivered {self.delivered[pid]} times"
                   for pid, p in self.client.memory.items() if self._approved_owed(pid, p)]
                + [f"the owner's answer to {ask} for {pid} is lost" for pid, ask in self.answered.items()
                   if self._lost(pid, ask, kept.get(pid))]
                + [f"the ask {h.ask} for {pid} is an ended process's" for pid, h in kept.items()
                   if h.asking(time.time()) and h.by != foreignhold.this_process()]
                + [f"{pid} left with its ask's slot reserved" for pid, h in kept.items()
                   if h.ask == foreignhold.RESERVED])

    def _owed(self, pid: str, h: Held) -> bool:
        """Released with its text unchanged: delivered exactly once."""
        unchanged = self.texts.get(pid) == self.client.memory[pid].message
        return h.released and unchanged and self.delivered[pid] != 1

    def _approved_owed(self, pid: str, p: Post) -> bool:
        return p.user_id == "hu:alice" and self.delivered[pid] != 1

    def _lost(self, pid: str, ask: str, h: Held | None) -> bool:
        """An answer to an ask the chat showed open, on an unedited post still held, that the store does not hold."""
        if pid in self.edited or h is None:
            return False
        return not (h.answer or h.gone)


@pytest.mark.parametrize("seed", SEEDS)
def test_a_random_walk_keeps_the_promises(seed: int, monkeypatch: pytest.MonkeyPatch,
                                          gatehost: SimpleNamespace) -> None:
    _setting("approved", ("alice",))
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.01)
    monkeypatch.setattr(foreigngate, "RETRY_SEC", 0.03)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.02)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    foreigngate._SWEEPING.clear()
    walk = Walk(seed, monkeypatch)
    with _logged() as lines:
        asyncio.run(walk.run())
    assert walk.verdict() == [], _trace(seed, walk, lines)


@contextlib.contextmanager
def _logged() -> Iterator[list[str]]:
    """What the gate logged during the walk, with its time: one failure under load is enough to read its cause."""
    lines: list[str] = []
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda r: lines.append(f"{r.relativeCreated:9.1f} {r.name} {r.getMessage()}")  # type: ignore[method-assign]
    logger = logging.getLogger("choirbus")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


def _trace(seed: int, walk: Walk, lines: list[str]) -> str:
    """The seed, its steps, what was delivered, the store's entries and the log."""
    entries = [f"  {h.key} later={h.later} out={h.out} pending={h.pending} answer={h.answer!r} ask={h.ask!r} "
               f"by={h.by} gone={h.gone}" for h in foreignhold.load().held.values()]
    return "\n".join([f"seed {seed}: {' '.join(walk.ops)}", f"problems: {walk.verdict()}",
                      f"delivered: {dict(walk.delivered)}", "entries:", *entries, "log:", *lines[-200:]])
