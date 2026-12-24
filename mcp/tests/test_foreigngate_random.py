"""RT-6.63 steps 5 to 7 as a whole, by a seeded random walk over what can happen to held foreign requests: a post
arrives (a stranger's, or an approved person's), the carrier goes unread and comes back, the owner answers "Once" or
"No", the agent collects what it was handed, the host reconnects, restarts, the store's lock is taken, its writes
fail, a connect is cancelled, a held post is edited. After each walk, once everything settled:

- a post the owner released is delivered exactly once, an approved person's post exactly once;
- no stranger's text reaches the agent unless the owner released exactly that text;
- at no point is more than one ask open per person, home and agent;
- an ask still open is one the process that runs sent: each new process asks anew (RT-6.63 step 7);
- no owner's answer is lost while its process runs: an answered ask keeps its answer, unless the post was edited
  after it (one still waiting for the store's lock when the process ends is asked anew).

The agent's collecting is never faulted: a collection whose write cannot land before its process ends is handed
over again by the next one (at least once, never lost). CB_FOREIGN_SEEDS sets how many walks (CI: the default); a failing seed is named in the test's id, and
CB_FOREIGN_SEED runs that one alone.
"""

# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name
from __future__ import annotations

import asyncio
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

from choirbus import asks, foreigngate, foreignhold, foreignrecord, keystore
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent

_ONE = os.environ.get("CB_FOREIGN_SEED")
SEEDS = [int(_ONE)] if _ONE else range(int(os.environ.get("CB_FOREIGN_SEEDS", "150")))
STEPS = 24
PEOPLE = ("hu:s1", "hu:s2", "hu:alice")  # two strangers and an approved person
OPS = ("post", "post", "post", "answer", "answer", "collect", "reconnect", "restart", "unread", "lock", "fail",
       "cancel", "edit")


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
        self.threads: set[asyncio.Future[Any]] = set()

        async def to_thread(fn: Any, *a: Any, **kw: Any) -> Any:
            """As asyncio.to_thread, its call kept: a cancelled caller leaves it running, as a thread does."""
            fut = asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *a, **kw))
            self.threads.add(fut)
            fut.add_done_callback(self.threads.discard)
            return await asyncio.shield(fut)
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
        open_now = [h for h in foreignhold.held_for(AGENT).values() if h.asking(time.time()) and h.ask != "-"]
        if not open_now:
            return
        h = self.rnd.choice(open_now)
        emoji = self.rnd.choice(("two", "two", "three"))   # Once, Once, No
        asks.add(AGENT, h.ask, "dembaca", kind="question")
        await self.g.for_model(h.ask, OWNER_ID, emoji)
        self.answered[h.post] = h.ask
        if emoji == "two":
            self.texts[h.post] = self.client.memory[h.post].message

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
        await self._settle_tasks()
        while self.threads:  # a thread a cancelled caller left running ends with its process, not after
            await asyncio.gather(*self.threads, return_exceptions=True)
        for _loop, handle in self.g._timers.values():
            handle.cancel()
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

    def verdict(self) -> list[str]:
        out = list(self.problems)
        kept = foreignhold.held_for(AGENT)
        for pid, n in self.delivered.items():
            if n > 1:
                out.append(f"{pid} delivered {n} times")
        for pid, h in kept.items():
            text = self.texts.get(pid)
            if h.released and text == self.client.memory[pid].message and self.delivered[pid] != 1:
                out.append(f"{pid} released, delivered {self.delivered[pid]} times")
            if h.asking(time.time()) and h.by != foreignhold.this_process():
                out.append(f"the ask {h.ask} for {pid} is an ended process's")
        for pid, p in self.client.memory.items():
            if p.user_id == "hu:alice" and self.delivered[pid] != 1:
                out.append(f"{pid} of an approved person delivered {self.delivered[pid]} times")
        for pid, ask in self.answered.items():
            h = kept.get(pid)
            if pid not in self.edited and h is not None and h.ask == ask and not h.answer and not h.gone:
                out.append(f"the owner's answer to {ask} for {pid} is lost")
        return out


@pytest.mark.parametrize("seed", SEEDS)
def test_a_random_walk_keeps_the_promises(seed: int, monkeypatch: pytest.MonkeyPatch,
                                          gatehost: SimpleNamespace) -> None:
    _setting("approved", ("alice",))
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.01)
    monkeypatch.setattr(foreigngate, "RETRY_SEC", 0.03)
    monkeypatch.setattr(foreigngate, "ANSWER_RETRY_SEC", 0.02)
    monkeypatch.setattr(foreigngate, "BUSY_RETRY_SEC", 0.0)
    foreigngate._SWEEPING.clear()
    walk = Walk(seed, monkeypatch)
    asyncio.run(walk.run())
    assert walk.verdict() == [], f"seed {seed}: {' '.join(walk.ops)}"
