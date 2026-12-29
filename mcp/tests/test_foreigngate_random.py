"""RT-6.63 steps 5 to 7 as a whole, by a seeded random walk over what can happen to held foreign requests: a post
arrives (a stranger's, or an approved person's), the carrier goes unread and comes back, the owner answers "Once" or
"No", the agent collects what it was handed, the host reconnects, restarts, the store's lock is taken (before a
step, or after its n-th write until the step ends), its writes fail, a connect is cancelled, a held post is
edited. After each walk, once everything settled:

- a post the owner released is delivered exactly once, an approved person's post exactly once, within one process;
  one the agent collected whose `collected` had not landed when its process ended (its write met the lock or a
  full disk) comes once more per such restart, never more (at least once across restarts);
- no stranger's text reaches the agent unless the owner released exactly that text;
- at no point is more than one ask open per person, home and agent, and per process at most one ask goes out per
  entry (a new process may close the earlier one's ask and ask once anew; an edited post is asked about anew);
- no entry is left with its ask's slot reserved (RESERVED), before the last restart nor after it;
- within one process a held post is told to the agent at most once per state: a second held_back event comes only
  after a hand-over of the post between them (RT-6.63 step 7: one path at a time judges and writes a post);
- an ask still open at the end is one the process that runs sent (RT-6.63 step 7);
- no owner's answer is lost while its process runs: an answered ask keeps its answer, unless the post was edited
  after it (one still waiting for the store's lock when the process ends is asked anew); one to an ask of an
  earlier process releases nothing, the post is asked about anew.

A collection whose write cannot land before its process ends is handed over again by the next one (at least once,
never lost). CB_FOREIGN_SEEDS sets how many walks (CI: the default); a failing seed is named in the test's id, and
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

from choirbus import (foreignanswer, asks, foreignarrival, foreignentry, foreigngate, foreignhandover, foreignhold,
                      foreignopenask, foreignpost, foreignrecord, foreignrequests, foreignsweep, keystore)
from choirbus.foreignentry import Held
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent

_ONE = os.environ.get("CB_FOREIGN_SEED")
SEEDS = [int(_ONE)] if _ONE else range(int(os.environ.get("CB_FOREIGN_SEEDS", "150")))
STEPS = 24
MUTANT_SEEDS = 40  # walks a broken gate gets to show itself
PEOPLE = ("hu:s1", "hu:s2", "hu:alice")  # two strangers and an approved person
SECOND = "nats-second-agent"  # a second agent of the owner, named in some posts too
OPS = ("post", "post", "post", "answer", "answer", "collect", "reconnect", "restart", "unread", "lock", "fail",
       "cancel", "edit", "midlock", "attest", "cancel_judge", "overlap")


class Walk:
    """One seeded walk and what it saw: two agents of the owner, a post naming one or both."""

    def __init__(self, seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rnd = random.Random(seed)
        self.client = Port()
        self.attestation = self.client.attestation
        self.gates = self._gates()
        self.n = 0
        self.unread = False
        self.fails = 0
        self.to: dict[str, tuple[str, ...]] = {}  # post id -> the agents it names
        self.cut: set[str] = set()              # entry keys whose judging was cancelled: read again at the restart
        self.delivered: Counter[str] = Counter()  # entry key (agent and post) -> deliveries
        self.again: Counter[str] = Counter()    # restarts while a delivered post's `collected` had not landed yet
        self.texts: dict[str, str] = {}         # entry key -> the text the owner released ("Once")
        self.told: set[str] = set()             # entry keys whose held_back event the agent got, not handed over since
        self.answered: dict[str, str] = {}      # entry key -> the ask the owner answered
        self.edited: set[str] = set()
        self.lock_at = 0                        # midlock: the lock is taken after this many writes of a step
        self.held_lock: tuple[Any, Any] | None = None
        self.asks_seen: dict[tuple[str, str], set[str]] = {}  # (asking process, entry key) -> its asks seen open
        self.problems: list[str] = []
        self.ops: list[str] = []
        real_current, real_save = foreignarrival.current, keystore.HostFile.save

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
        self.refused: set[str] = set()  # the people the owner said "No" to: their edited posts are held quietly
        self.sent: dict[str, str] = {}          # the asks that went out to the owner's chat -> their entry key
        self.here: set[str] = set()             # those of them the process that runs sent
        real_post_ask = foreignsweep.post_ask

        async def post_ask(client: Any, ask: Any) -> str:
            assert real_post_ask is not None
            got = await real_post_ask(client, ask)
            self.sent[got] = ask.held.key
            self.here.add(got)
            return got
        monkeypatch.setattr(foreignsweep, "post_ask", post_ask)
        monkeypatch.setattr(foreignarrival, "current", current)
        monkeypatch.setattr(keystore.HostFile, "save", save)
        monkeypatch.setattr(asyncio, "to_thread", to_thread)

    def _gates(self) -> dict[str, foreigngate.Gate]:
        gates = {AGENT: _judging(self.client), SECOND: _judging(self.client)}
        gates[SECOND].inbox._bot_user_id = SECOND
        return gates

    @property
    def g(self) -> foreigngate.Gate:
        return self.gates[AGENT]

    # --- the steps ---------------------------------------------------------------------------------------------

    def _new_post(self) -> Post:
        self.n += 1
        pid = f"w{self.n:03d}" + "q" * 22
        p = Post(id=pid, channel_id="c", user_id=self.rnd.choice(PEOPLE), create_at=int(time.time() * 1000),
                 message=f"@{AGENT} {TEXT} #{self.n}")
        self.client.memory[pid] = p
        self.to[pid] = (AGENT, SECOND) if self.rnd.random() < 0.3 else (AGENT,)
        return p

    async def post(self) -> None:
        p = self._new_post()
        for agent in self.to[p.id]:
            await self.gates[agent].inbox._classified(ClassifiedEvent(kind="mention", post=p), None)

    async def cancel_judge(self) -> None:
        """The reader task cancelled while it judges a post (a close, a failed connect): the read mark did not pass
        it, so the next process reads it again."""
        p = self._new_post()
        agent = self.rnd.choice(self.to[p.id])
        task = asyncio.ensure_future(self.gates[agent].inbox._classified(ClassifiedEvent(kind="mention", post=p),
                                                                         None))
        for _ in range(self.rnd.randint(0, 8)):
            await asyncio.sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            self.cut.add(foreignentry.key(agent, p.id))
        for other in self.to[p.id]:
            if other != agent:
                await self.gates[other].inbox._classified(ClassifiedEvent(kind="mention", post=p), None)

    async def attest(self) -> None:
        """This host's own attestation not read for a while (RT-6.63 step 4), then read again."""
        self.client.attestation = None if self.client.attestation is not None else self.attestation

    async def answer(self) -> None:
        """The owner answers an ask as the chat shows it: one that went out and is not marked closed, whatever
        the store holds of it yet."""
        open_now = sorted(self._open_in_chat())
        if not open_now:
            return
        ask, entry = self.rnd.choice(open_now)
        agent = entry.split(" ", 1)[0]
        emoji = self.rnd.choice(("two", "two", "three"))   # Once, Once, No
        asks.add(agent, ask, "dembaca", kind="question")
        logging.getLogger("choirbus.walk").info("answer %s %s for %s", emoji, ask, entry)
        await self.gates[agent].for_model(ask, OWNER_ID, emoji)
        if self.client.attestation is None:
            return  # the owner not read: the answer is not the attested owner's, it counts for nothing
        if ask not in self.here:
            return  # an earlier process's ask: only that one knows its card, so it counts for nothing (asked anew)
        self.answered[entry] = ask
        if emoji == "two":
            self.texts[entry] = self.client.memory[entry.split(" ", 1)[1]].message
        else:
            self.texts.pop(entry, None)  # a "No" to the new ask of an edited post: the earlier "Once" is void
            self.refused.add(self.client.memory[entry.split(" ", 1)[1]].user_id)

    def _open_in_chat(self) -> list[tuple[str, str]]:
        closed = {post for post, _emoji in self.client.marked}
        held = foreignhold.load().held
        return [(ask, entry) for ask, entry in self.sent.items()
                if ask not in closed and entry in held and not held[entry].out and not held[entry].answer
                and ask not in self.answered.values()]

    async def collect(self) -> None:
        for agent, gate in self.gates.items():
            events, gate.inbox.queued[:] = list(gate.inbox.queued), []
            for e in events:
                if e.held_back:
                    self._check_told(gate, foreignentry.key(agent, e.post.id), e)
                    continue
                self.told.discard(foreignentry.key(agent, e.post.id))
                self.delivered[foreignentry.key(agent, e.post.id)] += 1
                self._check_text(agent, e.post)
                gate.collected(e.post)
        await self._settle_tasks()

    def _check_told(self, gate: foreigngate.Gate, key: str, event: ClassifiedEvent) -> None:
        if gate.superseded(event):
            return  # dropped where it would reach the agent (#1613)
        if key in self.told:
            self.problems.append(f"{key} told as held back twice in one state")
        self.told.add(key)

    async def overlap(self) -> None:
        """The sweep, the timer and a second try of it come upon the same waiting posts at once."""
        for agent, gate in self.gates.items():
            waiting = [p for p, h in foreignhold.held_for(agent).items() if h.later]
            self.unread = False
            await asyncio.gather(foreignsweep.sweep_once(gate, False),
                                 *(gate.safely(p) for p in waiting for _ in range(2)))

    async def reconnect(self) -> None:
        for gate in self.gates.values():
            await gate.connected()

    async def restart(self) -> None:
        """The process ends (its tasks, timers and threads with it), a new one starts and connects."""
        await self._end_process()
        self._owed_again()
        kept = foreignhold.load().held  # the consumer reads again from the read mark: what was not collected
        uncollected = [(agent, pid) for pid, agents in self.to.items() for agent in agents
                       if foreignentry.key(agent, pid) not in kept and not self.delivered[foreignentry.key(agent, pid)]]
        # an answer still waiting for the store's lock ends with the process: the new one asks anew (RT-6.63 step 7)
        self.answered = {k: a for k, a in self.answered.items() if k in kept and kept[k].answer}
        self.texts = {k: t for k, t in self.texts.items() if k in self.answered or self.delivered[k]}
        for gate in self.gates.values():
            gate.inbox.queued.clear()                    # what the agent had not collected dies with it
        _restart()
        self.told.clear()
        self.here.clear()
        self.gates = self._gates()
        self.cut.clear()
        await self.reconnect()
        for agent, pid in uncollected:                   # the read mark did not pass them: read again
            p = self.client.memory[pid]
            await self.gates[agent].inbox._classified(ClassifiedEvent(kind="mention", post=p), None)

    def _owed_again(self) -> None:
        """A post the agent collected whose `collected` did not land before the process ended (its write met a
        lock or a full disk, its retry died with the process): the next process hands it over once more. At
        least once across restarts, exactly once within one process (RT-6.63 step 7)."""
        for h in foreignhold.load().held.values():
            if self.delivered[h.key] and (h.pending or h.out):
                self.again[h.key] += 1

    async def _end_process(self) -> None:
        """Its tasks settled, the threads a cancelled caller left running ended, its timers gone."""
        await self._settle_tasks()
        await self._cancel_tasks()
        for gate in self.gates.values():  # last: a task that ends may set one more
            for _loop, handle in gate._timers.values():
                handle.cancel()
        if running := [f for f in self.threads if not f.done()]:
            await asyncio.wait(running)
        self.threads.clear()

    async def _cancel_tasks(self) -> None:
        while left := [t for g in self.gates.values() for t in g._tasks if not t.done()]:
            for t in left:  # a sweep waiting for the attestation runs on: the process ends it
                t.cancel()
            await asyncio.gather(*left, return_exceptions=True)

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
        task = asyncio.ensure_future(self.rnd.choice(list(self.gates.values())).connected())
        for _ in range(self.rnd.randint(0, 6)):
            await asyncio.sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def edit(self) -> None:
        held = sorted({h.post for h in foreignhold.load().held.values() if not h.gone and not h.out})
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
        logging.getLogger("choirbus.walk").info("step %d %s", len(self.ops), op)
        await getattr(self, "unread_toggle" if op == "unread" else op)()
        self._check_asks()

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        for _ in range(STEPS):
            await self._one()
        await self.settle()

    async def settle(self) -> None:
        """Faults gone, the carrier and the attestation read; the timers run, the agents collect; what is owed is
        checked before the last restart, which then hands over what is still owed."""
        self.unread, self.fails, self.client.attestation = False, 0, self.attestation
        seen, still = None, 0
        for _ in range(40):  # until the store holds still for three rounds (a loaded machine is slow)
            await asyncio.sleep(0.15)
            await self.reconnect()
            await self.collect()
            now = foreignhold.load().held
            still = still + 1 if now == seen else 0
            if still >= 2:
                break
            seen = now
        self.problems += [f"{h.key} left with its ask's slot reserved in its process" for h in
                          foreignhold.load().held.values() if h.ask == foreignentry.RESERVED]
        self.problems += self._lost_posts() + self._unasked() + self._once_unkept()
        await self.restart()
        for _ in range(2):
            await asyncio.sleep(0.15)
            await self.collect()

    async def _settle_tasks(self) -> None:
        """The tasks running now and those they start; not the sweeps a timer starts every RETRY_SEC while an entry
        waits (for the carrier, the attestation), which would keep this waiting as long."""
        for _ in range(8):
            if not (pending := [t for g in self.gates.values() for t in g._tasks if not t.done()]):
                return
            await asyncio.gather(*pending, return_exceptions=True)

    def _check_text(self, agent: str, post: Post) -> None:
        if post.user_id == "hu:alice":
            return
        if self.texts.get(foreignentry.key(agent, post.id)) != post.message:
            self.problems.append(f"a stranger's text reached {agent} unreleased: {post.id} {post.message!r}")

    def _check_asks(self) -> None:
        now = time.time()
        held = foreignhold.load().held.values()
        per: Counter[tuple[str, str, str]] = Counter((h.anchor, h.home, h.agent) for h in held if h.asking(now))
        if many := [k for k, n in per.items() if n > 1]:
            self.problems.append(f"more than one open ask for {many}")
        for h in held:
            if h.asking(now):
                self._one_ask_here(h)

    def _one_ask_here(self, h: Held) -> None:
        """Per process at most one ask per entry (`by`: the process that sent it), an edited post aside (`ask_anew`)."""
        if h.ask == foreignentry.RESERVED or h.post in self.edited:
            return
        seen = self.asks_seen.setdefault((h.by, h.key), set())
        seen.add(h.ask)
        if len(seen) == 2:
            self.problems.append(f"{h.key} asked about twice in one process: {sorted(seen)}")

    def _lost_posts(self) -> list[str]:
        """Before the last restart: every post an agent was named in is delivered to it, or its entry is kept
        (held, waiting, released or handed on), or its judging was cancelled (read again at the restart), or its
        person has PER_PERSON unanswered entries (held with no entry)."""
        held = foreignhold.load().held
        full = Counter(h.person() for h in held.values() if not h.answer and not h.later)
        return [f"{k} lost before the last restart" for pid, agents in self.to.items() for a in agents
                if (k := foreignentry.key(a, pid)) not in held and not self.delivered[k] and k not in self.cut
                and full[self.client.memory[pid].user_id.removeprefix("hu:")] < foreignhold.PER_PERSON]

    def _unasked(self) -> list[str]:
        """Before the last restart, the carrier and attestation read: each open foreign post is asked about, or
        waits for a slot behind an open ask (of that person, or ASKS_MAX of the agent), or is held quietly, which
        only a "No" to its person does here; none is left waiting to be judged."""
        now = time.time()
        held = [h for h in foreignhold.load().held.values() if not h.out and not h.answer and not h.gone]
        asking = [h for h in held if h.asking(now)]
        return [f"{h.key} {why}" for h in held
                if (h.later or h not in asking) and (why := self._why_unasked(h, asking))]

    def _why_unasked(self, h: Held, asking: list[Held]) -> str:
        """What is wrong with an open entry not judged yet or without an open ask, "" for nothing."""
        if h.later:
            return "still waits to be judged"
        if not h.wants_ask:
            quiet = self.client.memory[h.post].user_id in self.refused
            return "" if quiet else 'held quietly, and its person got no "No"'
        mine = [o for o in asking if o.agent == h.agent]
        behind = [o for o in mine if (o.person(), o.home) == (h.person(), h.home)]
        return "" if behind or len(mine) >= foreignopenask.ASKS_MAX else "neither asked about nor waiting behind an open ask"

    def _once_unkept(self) -> list[str]:
        """Before the last restart: each "Once" the store kept led to a delivery, or, for a post edited since, to a
        new ask (or a wait for its slot)."""
        held = foreignhold.load().held
        out = []
        for k, ask in self.answered.items():
            h = held.get(k)
            if k not in self.texts or self.delivered[k] or h is None or h.gone or self._refused_since(h):
                continue
            if self._asked_anew(h, ask):
                continue
            out.append(f"the Once for {k} led to neither a delivery nor a new ask")
        return out + [f"the owner's answer to {ask} for {k} is lost before the last restart"
                      for k, ask in self.answered.items() if self._lost(k, held.get(k), ask)]

    def verdict(self) -> list[str]:
        """What broke a promise: a post delivered twice, a released or approved one not exactly once, a lost answer."""
        kept = foreignhold.load().held
        return (self.problems + [f"{k} delivered {n} times" for k, n in self.delivered.items()
                                 if n > 1 + self.again[k]]
                + [f"the ask {ask} was told {n} times that the post was asked about again" for ask, n in Counter(
                    kw.get("root_id") for text, kw in self.client.sent if text.startswith("Asked again")).items() if n > 1]
                + [f"{k} released, delivered {self.delivered[k]} times" for k, h in kept.items()
                   if self._owed(k, h)]
                + [f"{k} of an approved person delivered {self.delivered[k]} times"
                   for pid, p in self.client.memory.items() for a in self.to[pid]
                   if self._approved_owed(k := foreignentry.key(a, pid), p)]
                + [f"the owner's answer to {ask} for {k} is lost" for k, ask in self.answered.items()
                   if self._lost(k, kept.get(k))]
                + [f"the ask {h.ask} for {k} is an ended process's" for k, h in kept.items()
                   if h.asking(time.time()) and h.by != foreignentry.this_process()]
                + [f"{k} left with its ask's slot reserved" for k, h in kept.items()
                   if h.ask == foreignentry.RESERVED])

    def _owed(self, k: str, h: Held) -> bool:
        """Released with its text unchanged: delivered exactly once (once more per restart before it was
        collected)."""
        unchanged = self.texts.get(k) == self.client.memory[h.post].message
        return h.released and unchanged and not 1 <= self.delivered[k] <= 1 + self.again[k]

    def _approved_owed(self, k: str, p: Post) -> bool:
        return p.user_id == "hu:alice" and not 1 <= self.delivered[k] <= 1 + self.again[k]

    def _lost(self, k: str, h: Held | None, ask: str = "") -> bool:
        """An answer to an ask the chat showed open, on an unedited post still held, that the store does not hold,
        and no new ask in its place (an edit, or the one re-ask a new process makes, replaced it while the answer's
        write waited for the lock: the owner is asked again, nothing is lost)."""
        if h is None or h.post in self.edited or (ask and self._asked_anew(h, ask)):
            return False
        return not (h.answer or h.gone)

    def _refused_since(self, h: Held) -> bool:
        """An edited post, asked about anew, meets the owner's "No" to its author: held quietly, rightly so."""
        return h.post in self.edited and self.client.memory[h.post].user_id in self.refused

    @staticmethod
    def _asked_anew(h: Held, ask: str) -> bool:
        return bool(h.ask and h.ask != ask) or h.waits_for_slot


def _walk_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    _setting("approved", ("alice",))
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.01)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.03)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.02)
    monkeypatch.setattr(foreignpost, "BUSY_RETRY_SEC", 0.0)
    foreignsweep._SWEEPING.clear()


@pytest.mark.parametrize("seed", SEEDS)
def test_a_random_walk_keeps_the_promises(seed: int, monkeypatch: pytest.MonkeyPatch,
                                          gatehost: SimpleNamespace) -> None:
    _walk_setup(monkeypatch)
    walk = Walk(seed, monkeypatch)
    with _logged(monkeypatch) as lines:
        asyncio.run(walk.run())
    assert walk.verdict() == [], _trace(seed, walk, lines)


async def _no_wait(*_a: Any, **_k: Any) -> None:
    return None  # a post in doubt is dropped instead of waiting


async def _no_ask(*_a: Any, **_k: Any) -> str:
    return foreignsweep.WAITS  # no ask ever goes out


async def _no_answer(*_a: Any, **_k: Any) -> bool:
    return True  # every owner's answer taken and ignored


_act = foreigngate._act


async def _quiet(a: Any, v: Any) -> str:
    """A post the owner is to be asked about, held as if a "No" were kept for its person."""
    return await _act(a, dataclasses.replace(v, got=foreignrequests.HOLD) if v.got == foreignrequests.HOLD_ASK else v)


def _cleared(s: Any) -> None:
    s.held.clear()
    s.nos.clear()
    s.dms.clear()


MUTANTS = {"waiting posts dropped": (foreigngate.Gate, "wait", _no_wait),
           "no ask ever sent": (foreignsweep, "ask", _no_ask),
           "every answer ignored": (foreignanswer, "answer", _no_answer),
           "held quietly, nobody asked": (foreigngate, "_act", _quiet)}


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_the_walk_sees_a_broken_gate(mutant: str, monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    """The checks bite: each of the broken gates fails some of the first MUTANT_SEEDS walks."""
    owner, name, broken = MUTANTS[mutant]
    failed = []
    for seed in range(MUTANT_SEEDS):
        with pytest.MonkeyPatch.context() as mp:
            _walk_setup(mp)
            mp.setattr(owner, name, broken)
            walk = Walk(seed, mp)
            asyncio.run(walk.run())
            if walk.verdict():
                failed.append(seed)
        foreignhold._change(_cleared)
        _restart()
        if failed:
            break
    assert failed, f"no walk of {MUTANT_SEEDS} saw {mutant}"


@contextlib.contextmanager
def _logged(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """What the gate logged during the walk, and each store call that moves an ask, its slot or a hand-over, with
    its time: one failure under load is enough to read its cause."""
    lines: list[str] = []
    start = time.monotonic()
    for name in _TRACED:
        owner = next(m for m in (foreignhold, foreignopenask, foreignhandover) if name in vars(m))
        monkeypatch.setattr(owner, name, _traced(getattr(owner, name), name, lines, start))
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda r: lines.append(f"{(r.created - time.time() + time.monotonic() - start) * 1000:9.1f} "
                                          f"{r.name} {r.getMessage()}")  # type: ignore[method-assign]
    logger = logging.getLogger("choirbus")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


_TRACED = ("hold", "wait", "reserve_ask", "unreserve", "asked", "clear_ask", "answer_once",
           "settle", "take", "collected", "drop")


def _traced(real: Any, name: str, lines: list[str], start: float) -> Any:
    def call(*a: Any, **k: Any) -> Any:
        args = " ".join(str(x.key if isinstance(x, Held) else x)[-40:] for x in a)
        try:
            got = real(*a, **k)
        except BaseException as exc:
            lines.append(f"{(time.monotonic() - start) * 1000:9.1f} store {name} {args} {k or ''} raised "
                         f"{type(exc).__name__}")
            raise
        lines.append(f"{(time.monotonic() - start) * 1000:9.1f} store {name} {args} {k or ''} -> {got!r}"[:300])
        return got
    return call


def _trace(seed: int, walk: Walk, lines: list[str]) -> str:
    """The seed, its steps, what was delivered, the store's entries and the log."""
    entries = [f"  {h.key} later={h.later} out={h.out} pending={h.pending} answer={h.answer!r} ask={h.ask!r} "
               f"by={h.by} gone={h.gone} wants_ask={h.wants_ask} told={h.told} edit_at={h.edit_at}"
               for h in foreignhold.load().held.values()]
    return "\n".join([f"seed {seed}: {' '.join(walk.ops)}", f"problems: {walk.verdict()}",
                      f"delivered: {dict(walk.delivered)}", f"again: {dict(walk.again)}", "entries:", *entries, "log:", *lines[-600:]])
