"""A stranger's request held back at the host, the server's ask and its three answers (ADR-045 points 3 to 6,
RT-6.63 steps 2 to 7).

The inbox hands every post to its `Gate` before the wake gate of RT-6.16: without a record in force (or on an
older host) nothing changes. Tasks come first: a followed or mandated post passes, one whose follow is not settled
yet waits (no ask) and is judged again. Then `foreignrequests.judge` decides: as today, request ok (the post wakes
the agent marked `request_ok`), held back, or held back with the server's ask. A held post is kept in
`foreignhold` and read by the agent only as "held back, from <who>". The ask is posted by the server from a fixed
template (`post_ask`, set by the server), never by the model, to the agent's attested owner, the pinned one; only
that person's answer counts, a keycap in the chat or the console's (`Gate.for_model`). The inbox's backfill reads
an open ask's reactions anew at every connect, from this session's memory: a reconnect within one session applies an
answer then. Two places carry the rest. One hand-over: every delivery takes its entry under the store's lock
(`foreignhold.take`, `foreignhold.settle`); taken already, or changed, nothing happens. One way to judge again
(`Gate.rejudge`): a new process's first connect, the RETRY_SEC timer (at most one per post) and an ask's freed
slot judge a kept post, then hand it over, ask, or hold it quietly; only a sure verdict frees a held post, never
one in doubt. The home's consumer starts at the oldest entry that may still come through
(`foreignrewind.rewind`) so the post can be read again, handed to the agent no second time (RT-6.63 step 7). The
store's calls run in a thread (`foreignpost.off_loop`): its lock may wait.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from . import a2a, asks, foreignanswer, foreignask, foreignhold, foreignnames, foreignrecord, foreignrequests as fr, foreignsweep, foreignterm, gate
from .backlog import Retry
from .foreignhold import Held
from .foreignask import PERSON, judged_owner, public
from .foreignmark import anchor
from .foreignpost import UNREAD, close_ask, lost, off_loop as _off_loop, original
from .foreignrecord import AS_TODAY, Setting
from .ids import dm_seq
from .natsbus import is_nats_user

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)
current = foreignrecord.current  # the setting in force; the tests set their own

PASS, DECIDED, LATER = "", "decided", "later"  # what `arrive` says
SKIP = "skip"  # a bridge's copy of a NATS post kept or held: never delivered (no second delivery, no text)
RETRY_SEC = 30.0  # a post whose follow (or the carrier) is not settled is judged again this often
UNKEPT_MAX = 256  # posts waiting with no entry in the store (beyond LATER_MAX, or not written) per agent
RELEASE_TRIES = 10  # a released post not read is tried again this often in a process, then at the next start
SWEEP_TRIES = 3     # ... and at a new process's start, while its consumer replays it (foreignrewind), every
SWEEP_WAIT_SEC = 5.0  # this many seconds
ASKED, WAITS, FAILED = "asked", "waits", "failed"  # what `foreignsweep.ask` did
ADDRESSED = ("mention", "dm")
# RT-6.63, #1613: one order of the holds (`_blank`) and hand-overs (`Gate.handing`) in this process, never wall time.
stamp = itertools.count(1).__next__


def _event(**kw: Any) -> Any:
    from .websocket_inbox import ClassifiedEvent  # late: the inbox imports this module

    return ClassifiedEvent(**kw)


def _again(client: Any, **kw: Any) -> Any:
    """An event made anew of a kept post. The rule of RT-6.67 step 10: a person's direct message written before
    this process was on the bus stays `replayed` and `stale` when it is judged again; the port says which
    (`dm_read_back`), a client without one says nothing."""
    back = getattr(client, "dm_read_back", None)
    return _event(**((back(kw["post"]) if callable(back) else {}) | kw))


@dataclass(frozen=True)
class Ask:
    """The server's ask for `held`: its need and context from the fixed template, to the username `to`; `link` the
    held post's id where the bridge may link it, "" for a direct message (`showable`)."""

    held: Held
    need: str
    context: str
    to: str
    link: str = ""


# The server's own ask (server._post_foreign_ask): (client, ask) -> the ask's post id.
post_ask: Callable[[Any, Ask], Awaitable[str]] | None = None


@dataclass(frozen=True)
class _Author:
    source: str  # fr.AGENT or fr.PERSON
    who: str     # an agent's name, a person's anchor as the subject named it
    anchor: str  # the anchor the setting judges, "" when it cannot be read


def author_of(client: Any, post: Any) -> _Author | None:
    """The author as the host knows it, never from the text; None for one this setting never judges (a Mattermost
    account, a webhook)."""
    uid = str(post.user_id or "")
    if post.from_webhook or not uid:
        return None
    if uid.startswith(PERSON):
        who = uid[len(PERSON):]
        return _Author(fr.PERSON, who, who)
    if is_nats_user(uid):
        owner_of = getattr(client, "owner_of", None)
        return _Author(fr.AGENT, uid, str(owner_of(uid) or "") if callable(owner_of) else "")
    return None


@dataclass
class Gate:
    """RT-6.63 for one inbox (websocket_inbox.WebSocketInbox): it judges each post before the wake gate, releases
    a held one, takes the answers to the server's asks and judges a kept post again (`rejudge`): at a new
    process's first connect, on its RETRY_SEC timer (at most one per post) and when an ask's slot is free."""

    inbox: Any
    _tasks: set[asyncio.Future[Any]] = field(default_factory=set, repr=False)
    _timers: dict[str, tuple[Any, Any]] = field(default_factory=dict, repr=False)  # key -> (loop, its handle)
    _asking: list[str] = field(default_factory=list, repr=False)  # entries whose ask is being sent, once per try
    _handing: dict[str, list[Any]] = field(default_factory=dict, repr=False)  # entry -> the events handing it on now
    _unfound: dict[str, int] = field(default_factory=dict, repr=False)  # entry marked `out` -> sweeps that missed it
    _unkept: dict[str, tuple[Any, str | None]] = field(default_factory=dict, repr=False)  # waits, no entry (wait)
    _pins: dict[str, Any] = field(default_factory=dict, repr=False)  # post id -> its backlog.Pin held here (RT-6.65)
    _waiting: dict[str, Held] = field(default_factory=dict, repr=False)  # not judged, nobody acted (foreignsweep.claim)
    _acting: dict[str, Any] = field(default_factory=dict, repr=False)  # post -> the event that took it, until done
    answers: dict[str, Any] = field(default_factory=dict, repr=False)  # post -> the owner's answer waiting for the lock
    _reacted: dict[str, Any] = field(default_factory=dict, repr=False)  # server's ask -> its newest answer not read yet
    _handed_at: dict[str, int] = field(default_factory=dict, repr=False)  # post -> the stamp of its last hand-over here

    @property
    def client(self) -> Any:
        return self.inbox.client

    @property
    def me(self) -> str:
        return str(self.inbox._bot_user_id or "")

    async def judge(self, event: Any, channel_type: str | None) -> bool:
        """The setting first, then, where it left the post as today, RT-6.16's gate. False: not queued now (its
        follow, or the carrier, is not settled; judged again later)."""
        got = await self._foreign(event, channel_type)
        if got in (DECIDED, LATER):
            self.keep_sweeping()  # after each post judged: an entry may be open now (RT-6.63 step 7)
        if got == SKIP:
            self.inbox.handled(event.post)  # its NATS post is the one delivered, or held; or hidden
            return False
        if got == LATER:
            self._pin(event)  # RT-6.65: judged again later
            return False
        if got != DECIDED:
            if not await self.inbox.as_written(event, channel_type):
                return False
            await self.inbox._gate(event, channel_type)
        elif event.held_back:
            self.inbox.handled(event.post)  # held: it wakes nobody and holds no mark
            self._pin(event)  # RT-6.65: a person's durable position waits for its ask's answer
        return True

    def _pin(self, event: Any) -> None:
        """RT-6.65: a person's post held here keeps the durable people position before it until `let_go`."""
        mark = getattr(event, "mark", None)
        if mark is not None:
            mark.held = True
            self._pins[event.post.id] = mark

    def let_go(self, pid: str) -> None:
        """RT-6.65: the held post `pid` is settled (its ask answered, or handed on before): its pin may go."""
        mark = self._pins.pop(pid, None)
        if mark is not None:
            mark.held = False
            mark.settle()

    async def _foreign(self, event: Any, channel_type: str | None) -> str:
        if await self._hushed(event):
            return SKIP
        if not judged_here(event, self.me):
            return PASS
        try:
            mine = await self.inbox._in_own_thread(event.post, event.kind, copies_unsure=True)
            return await arrive(_Arrival(self, event, mine is not False, channel_type))  # None, unsure: held
        except foreignhold.Busy:  # the store: judged again, never passed as today (its entry may be a release)
            await self.wait(event, channel_type)
            return LATER
        except Exception as exc:  # noqa: BLE001 — with a record in force: held, judged again; never passed
            log.info("foreign request %s not judged: %s", event.post.id or None, type(exc).__name__)
            if await _no_record():
                return PASS
            await self.wait(event, channel_type)
            return LATER

    async def _hushed(self, event: Any) -> bool:
        """A system reply (the prop `<prefix>system`, which anyone's client can set) by someone of another circle
        while a record is in force: hidden, it wakes nobody, raises no ask and gets no system reply, so two hosts
        never answer each other (RT-6.63 step 2)."""
        if not _system_here(event, self.me) or author_of(self.client, event.post) is None:
            return False
        if await _no_record():
            return False
        return await _stranger(self.client, event.post)

    async def wait(self, event: Any, channel_type: str | None) -> None:
        """Judged again in RETRY_SEC; kept in the store as not judged yet, so a restart judges it again too."""
        post = event.post
        who = str(post.user_id or "").removeprefix(PERSON)
        h = Held(post=post.id, root=post.root_id, channel=post.channel_id, kind=event.kind, source="", who=who,
                 anchor="", home="", agent=self.me, at=int(time.time()), post_at=int(post.create_at or 0),
                 **foreignhold.as_read(post))
        self._waiting[post.id] = replace(h, later=True)  # before the write: an entry displaced is still waited for
        try:
            kept = await _off_loop(foreignhold.wait, h, handed_on=self.flying(h.key, event))
        except foreignhold.Busy:
            kept = False  # not written: judged straight from its timer
        if time.time() * 1000 - (post.create_at or 0) >= foreignhold.HELD_SEC * 1000:
            self._waiting.pop(post.id, None)
            return  # past 24 h: never released
        if kept:
            self.once_in(post.id, RETRY_SEC, lambda: self.safely(post.id, event=event, channel_type=channel_type))
        else:  # beyond LATER_MAX, or not written: no entry, so one timer judges these posts, as the inbox does
            self._wait_unkept(event, channel_type)

    def _wait_unkept(self, event: Any, channel_type: str | None) -> None:
        """At most UNKEPT_MAX such posts per agent, judged again by one timer; past it the oldest is judged no more:
        no entry, no timer, never handed on, and held back on every read path while its verdict holds it."""
        self._unkept.pop(event.post.id, None)
        self._unkept[event.post.id] = (event, channel_type)
        while len(self._unkept) > UNKEPT_MAX:
            gone = next(iter(self._unkept))
            del self._unkept[gone]
            self._waiting.pop(gone, None)
            log.info("foreign requests: post %s is judged no more: more than %d wait unkept", gone, UNKEPT_MAX)
        self.once_in(_UNKEPT, RETRY_SEC, self._judge_unkept)

    async def _judge_unkept(self) -> None:
        waiting, self._unkept = self._unkept, {}
        for event, channel_type in waiting.values():
            try:
                await self._judge_again(event, channel_type)
            except Exception as exc:  # noqa: BLE001 — the next ones are judged; this one waits again
                log.info("foreign requests: post %s not judged again: %s", event.post.id, type(exc).__name__)
                self._wait_unkept(event, channel_type)

    async def _judge_again(self, event: Any, channel_type: str | None) -> None:
        """A waiting post the store did not keep, judged from its timer: by its entry where one was written since,
        never again where this process handed it on already (`foreignhold.settled_here`), else as the inbox does."""
        pid = event.post.id
        if foreignhold.settled_here(foreignhold.key(self.me, pid)):
            self._waiting.pop(pid, None)
            self.let_go(pid)
            return
        if pid in foreignhold.held_for(self.me):
            await self.safely(pid, event=event, channel_type=channel_type)
            return
        await self.inbox._classified(event, channel_type)

    def once_in(self, key: str, sec: float, job: Callable[[], Awaitable[Any]]) -> None:
        """`job` in `sec` seconds, unless one runs for `key` already: at most one timer per post."""
        loop = asyncio.get_running_loop()
        if _runs(self._timers.get(key), loop):
            return

        def start() -> None:
            self._timers.pop(key, None)
            task = asyncio.ensure_future(job())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        self._timers[key] = (loop, loop.call_later(sec, start))

    # --- one way to judge a kept post again --------------------------------------------------------------------

    async def rejudge(self, pid: str, *, start: bool = False, event: Any = None,
                      channel_type: str | None = None) -> str:
        """The kept post `pid` judged again, the same way at a new process's start (`start`), on its RETRY_SEC
        timer and when an ask's slot is free (RT-6.63 steps 5 to 7): then handed over, asked about, or kept held
        quietly. LATER: it stays to be judged, its timer runs; FAILED: its ask did not go out."""
        held = _open_entry(self.me, pid) or await foreignsweep.recall(self, pid, event, channel_type)
        if held is None or not foreignsweep.due(self, held):
            return ""  # lapsed: an older one never comes through, nor asks
        tries = SWEEP_TRIES if start else 1
        if held.pending:
            await self.release(held, tries=tries, last=start)
            return ""
        post = await _post_of(self, held, event, tries)
        if post is None or post is UNREAD:
            return await self._not_read(held, post, start)
        if held.later:
            return await self._later_again(held, event, post, channel_type)
        return await self._held_again(held, post, start)

    async def safely(self, pid: str, **kw: Any) -> str:
        """`rejudge` on a timer or for a freed slot: an error judges it again in RETRY_SEC while it may still come
        through, and never ends the timer or blocks the next entry."""
        try:
            return await self.rejudge(pid, **kw)
        except Exception as exc:  # noqa: BLE001 — judged again
            log.info("foreign request %s not judged again: %s", pid, type(exc).__name__)
            held = _open_entry(self.me, pid) or self._waiting.get(pid)
            if held is not None and foreignsweep.due(self, held):
                self.once_in(pid, RETRY_SEC, lambda: self.safely(pid, start=kw.get("start", False)))
            return LATER

    async def _not_read(self, held: Held, post: Any, start: bool) -> str:
        if post is None:
            self._waiting.pop(held.post, None)
            await lost(self.client, held)  # read, and not there: the requester writes anew (where asked)
            return ""
        if held.releasable(time.time()):  # the read failed: tried again
            self.once_in(held.post, RETRY_SEC, lambda: self.safely(held.post, start=start))
        return LATER

    async def _later_again(self, held: Held, event: Any, post: Any, channel_type: str | None) -> str:
        """A post not judged yet goes the inbox's way again (`arrive`), marked `rejudged`: it acts only while
        its entry still waits, so another path that judged it first delivers it alone."""
        again = replace(event, rejudged=True) if event is not None else _again(self.client, kind=held.kind, post=post,
                                                                               rejudged=True)
        await self.inbox._classified(again, channel_type or _lane_type(held.post))
        kept = foreignhold.held_for(self.me).get(held.post)
        return LATER if kept is not None and kept.later else ""

    async def _held_again(self, held: Held, post: Any, start: bool) -> str:
        """A held post judged again: released only by a sure verdict (`_frees`), asked about where it waits for
        a slot (anew at a new process's start), else held quietly: after a "No" no new ask."""
        event = _again(self.client, kind=held.kind, post=post)
        mine = await self.inbox._in_own_thread(post, held.kind, copies_unsure=True)
        unread = foreignask.owner_unread(self.client)  # before the verdict: what comes meanwhile is no gap
        v = await verdict(_Arrival(self, event, mine is not False, _lane_type(held.post)))
        too_early = unread and not _frees(v)
        if _undecided(v) or too_early:  # not judged: a first sweep is not done with it
            self.once_in(held.post, RETRY_SEC, lambda: self.safely(held.post, start=start))
            return LATER
        if not _frees(v):
            return await self._hold_again(held, post, v)
        event = _again(self.client, kind=held.kind, post=post)
        self.fly(held.key, event)  # before the mark, so no sweep hands it on meanwhile
        try:
            if await _off_loop(foreignhold.settle, held.key, later=False):
                await close_ask(self.client, held)
                await self._hand_on(held, post, event)  # judged anew: a request ok, or as today
        finally:
            self.done(event)
        return ""

    async def _hand_on(self, held: Held, post: Any, event: Any = None) -> None:
        """A post whose entry is marked `out` (`foreignhold.settle`) handed on the inbox's way, judged anew; its
        entry goes once the agent collected it (`collected`)."""
        event = event or _again(self.client, kind=held.kind, post=post)
        self.handing(held.post)
        self.fly(held.key, event)
        self.let_go(held.post)  # RT-6.65: marked `out`, the entry brings it back until it is taken
        try:
            await self.handed(post, held)  # no longer held: its gated mark and its files free
            await self.inbox._classified(event, _lane_type(held.post))
        finally:
            self.done(event)

    async def _hold_again(self, held: Held, post: Any, v: _Verdict) -> str:
        if v.got == fr.HOLD_ASK and v.setting is not None:
            return await self._ask_again(held, post, v.setting)
        if v.got in (fr.HOLD, fr.REFUSE):
            await self._hold_quietly(held)
        return ""

    async def _hold_quietly(self, held: Held) -> None:
        """Asked about no more; an ask an earlier process sent, which no console answer reaches now, is closed."""
        if held.wants_ask:
            await _off_loop(foreignhold.update, held.key, wants_ask=False)
        if held.reaskable(time.time()) and await _off_loop(foreignhold.clear_ask, held.key, held.ask):
            await close_ask(self.client, held)

    async def _ask_again(self, held: Held, post: Any, setting: Setting) -> str:
        """Asked about where it waits for a slot; an ask an earlier process sent (`Held.reaskable`, never this
        process's own: not at a start, not at a reconnect) closed and asked anew by this one, once, by the one path
        that takes it off the entry (`foreignhold.clear_ask`)."""
        now = time.time()
        if held.reaskable(now) and await _off_loop(foreignhold.clear_ask, held.key, held.ask, wants_ask=True):
            await foreignsweep.close_to_ask_anew(self, held)
            held = replace(held, ask="", wants_ask=True)
        if held.wants_ask and held.askable(now):
            return await foreignsweep.ask(self, held, post, setting)
        return ""

    async def release(self, held: Held, tries: int = RELEASE_TRIES, *, last: bool = False) -> bool:
        """"Once" (or "Yes, and here") releases exactly the held post, read again unchanged, marked request_ok;
        True when this call handed it over (`foreignhold.take`: once, whichever path comes first). Not read:
        tried again (`tries` times, then at a new process's start, where the `last` try asks the requester to
        write anew when the post is not there); changed since it was held: not released, asked anew."""
        if foreignhold.handed_here(held.key):
            return False  # this process handed it over already: once
        post = await original(self.client, held)
        if post is None or post is UNREAD:
            await self._release_later(held, post, tries, last)
            return False
        if foreignhold.changed(held, post):
            await self.ask_anew(held)
            return False
        return bool(await self.shielded(self._hand(held, post)))

    def shielded(self, job: Awaitable[Any]) -> Awaitable[Any]:
        """`job` in a task of its own that a cancel of the caller (`close`, a cancelled connect) does not stop."""
        task = asyncio.ensure_future(job)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return asyncio.shield(task)

    async def _hand(self, held: Held, post: Any) -> bool:
        """Taken under the store's lock (`foreignhold.take`) and queued for the agent, marked request_ok, before
        anything else; then its files and gated mark free. The store not read under its lock: tried again."""
        try:
            taken = await _off_loop(foreignhold.take, held.key, foreignhold.digest(post))
        except foreignhold.Busy:
            log.info("foreign request %s waits for the store to hand it over", held.post)
            self.once_in(held.post, RETRY_SEC, lambda: self.safely(held.post))
            return False
        if taken is None:
            return False  # handed over already, or changed
        self.handing(held.post)
        kind = foreignnames.kind_now(self.client, self.me, held.kind, post.message)  # by the names read now
        await self.inbox._put(_again(self.client, kind=kind, post=post, request_ok=True))
        await self.handed(post, held)
        return True

    async def _release_later(self, held: Held, post: Any, tries: int, last: bool) -> None:
        log.info("released foreign request %s not read yet", held.post)
        if tries > 1:
            self.once_in(held.post, SWEEP_WAIT_SEC if last else RETRY_SEC,
                         lambda: self._release_again(held.post, tries - 1, last))
        elif last and post is None:
            await lost(self.client, held)

    async def _release_again(self, pid: str, tries: int, last: bool) -> None:
        """The release tried again with its entry as it is now: an ask that `ask_anew` sent meanwhile stays."""
        held = _open_entry(self.me, pid)
        try:
            if held is not None and held.pending:
                await self.release(held, tries, last=last)
        except Exception as exc:  # noqa: BLE001 — the sweep hands it over
            log.info("released foreign request %s not handed over yet: %s", pid, type(exc).__name__)
            self.keep_sweeping()

    async def handed(self, post: Any, held: Held) -> None:
        """The post no longer held: its files free again, its gated mark gone, so the listener wakes for it. In the
        loop, as `gate.mark_gated` writes the same file; an error here never undoes the hand-over."""
        from . import foreignview  # late: it reads this module

        try:
            foreignview.free_files(post)
            gate.unmark_gated(held.agent, held.post)
        except Exception as exc:  # noqa: BLE001 — handed over all the same
            log.warning("foreign request %s handed over, its gated mark not taken away: %s", held.post,
                        type(exc).__name__)

    def handing(self, pid: str) -> None:
        """RT-6.63, #1613: this process hands the post over now (a release, or a hand-on): a held_back event of it
        from before supersedes this, one held after it (an edit held again) does not (`superseded`)."""
        self._handed_at[pid] = stamp()

    def superseded(self, event: Any) -> bool:
        """RT-6.63, #1613: a held_back event whose post this process handed over after it was held: one request
        ends with one state. Checked where an event would reach the agent (the inbox's take, the channel's digest),
        so one put back (`nack`) is checked again; dropped there, it wakes nobody and moves no mark."""
        return bool(event.held_back) and self._handed_at.get(event.post.id, 0) > event.held_stamp

    fly, flying, queued, done = foreignsweep.fly, foreignsweep.flying, foreignsweep.queued, foreignsweep.done

    def collected(self, post: Any) -> None:
        """The agent collected a post this process handed over (released, or handed on the inbox's way): its entry
        is no longer `pending`, or goes, so a new process hands it over no second time."""
        entry = foreignhold.key(self.me, post.id)
        if foreignhold.handed_here(entry) or foreignhold.settled_here(entry):
            task = asyncio.ensure_future(self._collected(post.id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _collected(self, pid: str) -> None:
        try:
            await _off_loop(foreignhold.collected, foreignhold.key(self.me, pid))
        except foreignhold.Busy:  # not written: tried again, so a new process hands it over no second time
            self.once_in(" collected " + pid, RETRY_SEC, lambda: self._collected(pid))

    async def ask_anew(self, held: Held) -> None:
        """The post changed since it was held: the old ask closed, the answer void, asked again about it as it
        is now (`foreignsweep.ask` keeps that read with the slot); by the one path that takes the ask the caller saw
        off the entry (`foreignhold.clear_ask`)."""
        try:
            if not await _off_loop(foreignhold.clear_ask, held.key, held.ask, answer="", pending=False,
                                   wants_ask=True):
                return
        except foreignhold.Busy:  # not written: judged again, which comes back here
            self.once_in(held.post, RETRY_SEC, lambda: self.safely(held.post))
            return
        await foreignsweep.close_to_ask_anew(self, held)
        await self.ask_waiting()

    ask_waiting = foreignsweep.ask_waiting  # the posts that wait for a slot asked about
    sweep = foreignsweep.sweep  # the one pass over this agent's open entries (RT-6.63 step 7)
    keep_sweeping = foreignsweep.keep_sweeping  # the next sweep while an entry is open

    def after_connect(self) -> None:
        """`connected` in a task of its own: a connect never waits for it."""
        task = asyncio.ensure_future(self.connected())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def connected(self) -> None:
        """After each connect: the sweep (RT-6.63 step 7). A new session of the agent in this process hands over
        again what the earlier one handed over and its agent did not collect, and judges its entries again."""
        if self.me in _ENDED:
            _ENDED.discard(self.me)  # an earlier session of the agent ended in this process: this one is new
            foreignhold.new_session(self.me)
            _SWEPT.discard(self.me)
        await self.sweep()

    def ended(self) -> None:
        """The session ended (session_end): the agent's next session in this process starts anew (`connected`)."""
        if self.me:
            _ENDED.add(self.me)

    async def for_model(self, ask: str, user: str, emoji: str,
                        again: Callable[[], Awaitable[Any]] | None = None) -> bool:
        """Whether a reaction goes on to the model: one to an open ask of the agent, never to the server's ask
        for a held post, which this takes (RT-6.63 step 7), also where no entry names that ask. Where the store
        cannot tell (Busy), `again` takes the reaction anew in RETRY_SEC, so no answer is lost, to the agent's own
        ask or to the server's; on the server's ask only the owner's newest answer is taken anew (`_newest`)."""
        if not asks.is_open(self.me, ask):
            return False
        r = foreignanswer.Reaction(ask, user, emoji, again, own=not asks.is_foreign(self.me, ask))
        if not r.own:
            await self._newest(r)
        try:
            return await self._judged(r)
        except foreignhold.Busy:
            self._anew(r)
        except Exception as exc:  # noqa: BLE001 — the server's ask all the same: never the model's
            log.info("answer to the held request's ask %s not judged: %s", ask, type(exc).__name__)
        return False

    async def _judged(self, r: foreignanswer.Reaction) -> bool:
        """True: the agent's own ask, no entry names it. Busy where the store cannot tell."""
        if r.own and foreignhold.entry_of_ask(self.me, r.ask) is None:
            return True
        await foreignanswer.answer(self, r)
        if self._reacted.get(r.ask) is r:
            del self._reacted[r.ask]  # judged: nothing of it is left to take anew
        return False

    def newest(self, r: foreignanswer.Reaction) -> bool:
        """The reaction may still answer: the agent's own ask, or on the server's ask no newer answer came since."""
        return r.own or self._reacted.get(r.ask) is r

    async def _newest(self, r: foreignanswer.Reaction) -> None:
        """The owner's answer to the server's ask (one of its three) is the newest: an older one waiting for the
        store, to be read or written, drops out. Another person's reaction or another emoji displaces nothing."""
        if not await foreignanswer.counts(self.client, r.user, r.emoji):
            return
        self._reacted[r.ask] = r
        for post in [p for p, a in self.answers.items() if a.held.ask == r.ask]:
            del self.answers[post]

    def _anew(self, r: foreignanswer.Reaction) -> None:
        """A reaction the store could not judge, taken anew in RETRY_SEC: on the agent's own ask each one, on the
        server's ask only the newest answer, under the ask's one timer. Only the own ask's reaction holds the durable
        people position while it waits (`_retry_waits`): since #1707 an answer to the server's ask counts only in the
        process that sent that ask, so after a restart it releases nothing and the request is asked anew."""
        if r.own and r.again is not None:
            _retry_waits(r.again)
            self.once_in(f"{_AGAIN}{r.ask} {r.user} {r.emoji}", RETRY_SEC, r.again)
        elif self._reacted.get(r.ask) is r:
            self.once_in(_AGAIN + r.ask, RETRY_SEC, lambda: self._retake(r.ask))
        log.info("answer to ask %s not judged: the store is busy; taken anew in %ss", r.ask, RETRY_SEC)

    async def _retake(self, ask: str) -> None:
        r = self._reacted.pop(ask, None)
        if r is None:
            return
        await (r.again() if r.again is not None else self.for_model(ask, r.user, r.emoji))


def _retry_waits(again: Any) -> None:
    """RT-6.65: a reaction taken anew later holds the durable people position while it waits."""
    if isinstance(again, Retry):
        again.wait()


def _open_entry(me: str, pid: str) -> Held | None:
    """The entry of `pid` while something is left to do for it."""
    held = foreignhold.held_for(me).get(pid)
    return None if held is None or held.closed else held


async def _post_of(g: Gate, held: Held, event: Any, tries: int) -> Any:
    """The kept post: the event's where the timer kept it, else read again (`_read_again`)."""
    return event.post if event is not None else await _read_again(g, held, tries)


def _runs(kept: tuple[Any, Any] | None, loop: Any) -> bool:
    """A timer kept for this loop that is not cancelled."""
    if kept is None or kept[0] is not loop:
        return False
    return not kept[1].cancelled()


def _system_here(event: Any, me: str) -> bool:
    """A system reply (the prop) in the home, to an agent."""
    if not a2a.system(event.post):
        return False
    return not any((event.guest, event.lobby, not me, event.kind == "reaction"))


async def _stranger(client: Any, post: Any) -> bool:
    """By someone of another circle, the gate on; in doubt (a record is in force) yes."""
    try:
        return await gate.active(client) and (await foreignask.strangers(client, [post]))[0]
    except Exception as exc:  # noqa: BLE001 — a record is in force: in doubt hidden
        log.info("foreign requests: a system reply's author not read: %s", type(exc).__name__)
        return True


def _lane_type(post: str) -> str | None:
    """The channel type the inbox judges a kept post by: "D" for a DM."""
    return "D" if dm_seq(post) is not None else None


def _undecided(v: Any) -> bool:
    """Judged again later: a follow not settled, a hold while the carrier is not read, or a setting in doubt, which
    frees nothing (`_frees`): the ask or slot of an earlier process is looked at once it can be read again."""
    if v.got == LATER:
        return True
    return v.setting is not None and (_waits(v.got, v.setting) or (v.got == PASS and not v.setting.sure))


_ASKS = " asks"  # the timer of the asks that did not go out (no post id has a space)
_UNKEPT = " unkept"  # the timer of the posts that wait with no entry (Gate._wait_unkept)
_SWEEP = " sweep"  # the timer of the next sweep
_SWEPT: set[str] = set()  # the agents whose held entries this process judged again, none left waiting
_ENDED: set[str] = set()  # the agents whose session ended in this process, before their next one connected
_SWEEPING: set[str] = set()  # the agents whose connect judges their entries again now
_LAPSE = " lapse"  # the timer of the oldest open ask's lapse


async def _no_record() -> bool:
    """Whether no record is in force (today's rule); in doubt (it cannot be read), one is."""
    try:
        setting = await current()
    except Exception:  # noqa: BLE001 — in doubt: held
        return False
    return setting.level == AS_TODAY and not setting.wait


def judged_here(event: Any, me: str) -> bool:
    """A post the setting may judge: in the home (no guest channel, no lobby), not a system reply."""
    return not any((event.guest, event.lobby, not me, event.kind == "reaction", a2a.system(event.post)))


@dataclass(frozen=True)
class _Arrival:
    gate: Gate
    event: Any
    mine: bool  # a reply in the agent's own thread
    channel_type: str | None

    @property
    def client(self) -> Any:
        return self.gate.client

    @property
    def me(self) -> str:
        return self.gate.me


async def arrive(a: _Arrival) -> str:
    """RT-6.63 for one post: PASS (the gate of RT-6.16 judges it as today), DECIDED (held back: event.gated, the
    post blanked; or a request ok: event.request_ok), LATER (judged again in RETRY_SEC, kept as not judged yet),
    SKIP (a bridge's copy of a kept NATS post)."""
    copy = foreignnames.copy_of(a)
    if _taken_elsewhere(a, copy):
        return SKIP
    kept = foreignhold.held_for(a.me).get(a.event.post.id)
    if kept is not None and not kept.later:  # judged before (a restart, a backfill, an edit): as it was decided
        return await _as_kept(a, kept)
    if kept is None and a.event.rejudged and a.event.post.id not in a.gate._waiting:
        return SKIP  # judged again, and another path judged it first: it acted alone
    return await _judged_now(a, kept, copy)


def _taken_elsewhere(a: _Arrival, copy: str) -> bool:
    """A bridge's copy of a kept NATS post (released: delivered once, by the release; held: held), or a post this
    process handed on already and the agent has not collected yet: once."""
    if copy and copy in foreignhold.held_for(a.me):
        return True
    return foreignsweep.handed_on_here(a)


async def _judged_now(a: _Arrival, kept: Held | None, copy: str) -> str:
    """`arrive` for a post not decided yet: judged now, then acted on."""
    if kept is not None and kept.kind in ADDRESSED:
        a.event.kind = kept.kind  # it addressed the agent when it came; a name not read now does not undo that
    waited = a.event.post.id in a.gate._waiting
    v = await (foreignnames.copy_verdict(a) if copy else verdict(a))
    if not foreignsweep.claim(a, waited):
        return SKIP  # another path acted on it meanwhile: once
    if v.got == SKIP:
        if kept is not None:
            await _off_loop(foreignhold.drop, kept.key)  # a copy that waited for the names, and names the agent
        return SKIP
    if await foreignsweep.taken_first(a, kept, v, _passes(v)):
        return SKIP  # no longer waiting: the path that took its entry hands it on, once
    foreignnames.note_today(kept, v)
    got = await _act(a, v)
    if got == LATER:
        await a.gate.wait(a.event, a.channel_type)
    return got


def _passes(v: _Verdict) -> bool:
    return v.got in (PASS, AS_TODAY, fr.OUTSIDE, fr.REQUEST_OK)


def _frees(v: _Verdict) -> bool:
    """A verdict sure enough to free a held post (RT-6.63 step 7): a request ok now, outside the setting, or
    today's rule by a setting that is sure (no record, or one that lapsed); never in doubt."""
    if v.got in (fr.REQUEST_OK, fr.OUTSIDE):
        return True
    if v.got == PASS and v.setting is None:
        return v.author is not None  # not addressed to the agent (`verdict`)
    return v.got == PASS and v.setting is not None and v.setting.sure


@dataclass(frozen=True)
class _Verdict:
    got: str  # PASS, LATER or a verdict of foreignrequests.judge
    author: _Author | None = None
    setting: Setting | None = None


async def verdict(a: _Arrival) -> _Verdict:
    """What the setting says of the post now, nothing done yet."""
    author = author_of(a.client, a.event.post)
    if author is None:
        return _Verdict(PASS)
    unsure = False
    if not foreignnames.addressed(a):
        if not foreignnames.may_name_it(a.client, a.me, a.event.post.message):
            return _Verdict(PASS, author)  # not addressed (its thread read now): sure, it frees a held reply
        unsure = True
    if not await _in_scope(a):
        return _Verdict(PASS)
    setting = await current()
    if setting.level == AS_TODAY and not setting.wait:
        return _Verdict(PASS, author, setting)  # without a record, and in doubt: today's rule, with no wait
    item = Item(a.event.post, author, dm=a.event.kind == "dm")
    got = (await verdicts(judging(a.client, a.me, setting), [item]))[item.post.id]
    log.info("foreign requests: post %s judged %s", a.event.post.id, got)
    if unsure:
        return foreignnames.unsure(a, _Verdict(got, author, setting))
    return foreignnames.tail(a, _Verdict(got, author, setting))


async def _in_scope(a: _Arrival) -> bool:
    """The gate on, and by someone of another circle; the caller saw that it is addressed to the agent, or may be.
    Not whether the host pins: `current` says as today where no record counts, and an unsigned one counts on a host
    without a pin (RT-6.64)."""
    return await gate.active(a.client) and (await foreignask.strangers(a.client, [a.event.post]))[0]


async def _as_kept(a: _Arrival, kept: Held) -> str:
    """As it was decided: released and not handed over yet, handed over now marked request_ok, by the one path
    that takes it (`foreignhold.take`); handed over already: SKIP; else blanked. A post released and changed since
    (an edit) is held again and asked about anew (RT-6.63 step 7)."""
    post = a.event.post
    a.gate._waiting.pop(post.id, None)
    if not kept.released or kept.gone:
        _blank(a.event, kept)
        return DECIDED
    if foreignhold.changed(kept, post):
        _blank(a.event, kept)
        await a.gate.ask_anew(kept)
        return DECIDED
    if kept.pending and not foreignhold.handed_here(kept.key):
        await a.gate.shielded(a.gate._hand(kept, post))  # queued there, marked request_ok, once
    return SKIP


# --- the judgement the inbox and the read paths share (foreignview) -----------------------------------------------

SHOWN = (AS_TODAY, fr.OUTSIDE, fr.REQUEST_OK)  # the verdicts whose post the agent reads as it is
_AGAIN = "again "  # once_in's key of a reaction taken anew (for_model)
_READ = object()  # answers_own_question: read the thread's facts (gate.thread_facts)


@dataclass(frozen=True)
class Item:
    """A post the setting judges: in scope (addressed to the agent, by someone of another circle, in the home), no
    kept entry. `facts`: the thread's facts the read already has (foreignview), None for none known; _READ: read
    them."""

    post: Any
    author: _Author
    dm: bool
    facts: Any = _READ


@dataclass
class Judging:
    """One judging pass: the setting in force, this host's owner, whether the home is public, and per author what
    the setting reads of them (`_senders`), so a page of posts costs one look-up per author."""

    client: Any
    me: str
    setting: Setting
    owner: str
    public: bool
    owner_waits: bool = False
    nos_lost: int = 0  # foreignhold.nos_lost, read once per judgement
    _senders: dict[tuple[str, str, str], tuple[bool, int]] = field(default_factory=dict)

    def sender(self, author: _Author, post: Any, outside: str) -> fr.Sender:
        key = (author.source, author.who, author.anchor)
        if key not in self._senders:
            self._senders[key] = (_member(self.client, self.setting.home, author),
                                  foreignhold.refused_iat(anchor(author.anchor), self.setting.home))
        member, refused = self._senders[key]
        who = author.anchor or ("" if author.source == fr.AGENT else author.who)
        return fr.Sender(author.source, who, member=member, fyi=post.intent == a2a.FYI, refused_iat=refused,
                         outside=outside, nos_lost=self.nos_lost)


async def in_force() -> Setting:
    """The setting in force now (foreignrecord.current), for the read paths."""
    return await current()


def judging(client: Any, me: str, setting: Setting) -> Judging:
    return Judging(client, me, setting, judged_owner(client, setting), public(client), _owner_waits(client, me, setting),
                   foreignhold.nos_lost())


_OWNER_UNREAD: dict[str, foreignterm.Term] = {}  # agent -> how long its own owner is not read, this process


def _owner_waits(client: Any, me: str, setting: Setting) -> bool:
    """This agent's own owner is not read while a record is known: its posts wait (no ask) and are judged again
    once the attestation and the owner's key list are read, for at most foreignrecord.WAIT_SEC, under "Nobody"
    without end (RT-6.63 step 4)."""
    if not foreignask.owner_unread(client) or (setting.level == foreignrecord.AS_TODAY and not setting.wait):
        _OWNER_UNREAD.pop(me, None)
        return False
    waited = _OWNER_UNREAD.setdefault(me, foreignterm.Term()).waited()
    return setting.level == foreignrecord.NOBODY or waited < foreignrecord.WAIT_SEC


async def verdicts(j: Judging, items: list[Item]) -> dict[str, str]:
    """Post id -> verdict for each item, the inbox's and the read paths' alike (RT-6.63 steps 2 to 5): tasks first
    (a followed or mandated post of an agent; LATER for a follow not settled), then an answer to the agent's own
    question, then the setting; a hold while the carrier is not read is LATER."""
    tasks = await tasks_of(j.client, [i.post for i in items if i.author.source == fr.AGENT])
    out: dict[str, str] = {}
    for i in items:
        outside = tasks.get(i.post.id) or await _answer_why(j, i)
        out[i.post.id] = LATER if outside == LATER else _verdict(j, i, outside)
    return out


def _verdict(j: Judging, i: Item, outside: str) -> str:
    got = fr.judge(j.setting, j.sender(i.author, i.post, outside), j.owner, public=j.public,
                   owner_waits=j.owner_waits).verdict
    return LATER if (j.setting.wait and got == fr.HOLD) or got == fr.WAIT else got


async def _answer_why(j: Judging, i: Item) -> str:
    if await answers_own_question(j.client, j.me, i):
        return "an answer to the agent's own question"
    return ""


async def tasks_of(client: ChatPort, posts: list[Any]) -> dict[str, str]:
    """Post id -> why it is a task (the home's mandate, a followed crown), LATER for one whose follow is not
    settled; one batch for all `posts` (agents' posts)."""
    if not posts:
        return {}
    from . import follow, mandate  # late: they import the crown's view

    out = dict.fromkeys(await mandate.judge(client, posts), "a task by the home's mandate")
    rest = [p for p in posts if p.id not in out]
    unsure: dict[str, dict[str, str]] = {}
    out.update(dict.fromkeys(await follow.judge(client, rest, unsure=unsure) if rest else {},
                             "a task of a followed crown"))
    out.update({p.id: LATER for p in rest if p.id not in out and "follow_pending" in unsure.get(p.id, {})})
    return out


async def answers_own_question(client: ChatPort, me: str, i: Item) -> bool:
    """ADR-045 point 6: a DM from the one the agent's own last DM went to, within HELD_SEC of it; or a reply in a
    thread the agent started that named its author, within HELD_SEC of the agent's own last post there. The
    thread's facts: the item's, where the caller has them (None: unknown, no answer)."""
    post, facts = i.post, i.facts
    if i.dm:
        return foreignhold.dm_answered(me, post.user_id, post.create_at / 1000)
    if not post.root_id:
        return False
    if facts is _READ:
        facts = await gate.thread_facts(client, post.root_id, (me,))
    if facts is None or facts.author != me:
        return False
    if post.create_at - facts.last.get(me, 0) > foreignhold.HELD_SEC * 1000:
        return False
    if post.user_id.startswith(PERSON):
        # a person by the root's person mentions alone, by the id (`hu:<anchor>`), never by a name shown: `hu:alice`
        # is never the agent `alice` the root named, so no person's reply passes a "Nobody" or a kept "No" so
        return post.user_id[len(PERSON):].lower() in {n.lower() for n in facts.people}
    names = {n.lower() for n in facts.named}
    who = (await gate.author_name(client, post)).lower().lstrip("@")
    return bool(names & {who, post.user_id.lower()})


async def _act(a: _Arrival, v: _Verdict) -> str:
    if v.got in (PASS, AS_TODAY, fr.OUTSIDE):
        return PASS
    if v.got == fr.REQUEST_OK:
        a.event.request_ok = True
        return DECIDED
    if v.author is None or v.setting is None:
        return LATER  # not judged: judged again
    if _waits(v.got, v.setting):
        return LATER  # the carrier not read yet: judged again once it is, no ask
    asking = v.got == fr.HOLD_ASK
    post = a.event.post  # before it is blanked: what the ask's card shows
    held = _entry(a, v.author, v.setting.home, wants_ask=asking)
    stored = await _off_loop(foreignhold.hold, held)  # an entry kept only for this session: no ask
    _blank(a.event, held)
    if stored and asking:
        await _ask_or_later(a.gate, held, post, v.setting)
    return DECIDED


def _waits(got: str, setting: Setting) -> bool:
    """Judged again later: a follow not settled, or a hold while the carrier is not read."""
    return got == LATER or (setting.wait and got == fr.HOLD)


async def _ask_or_later(g: Gate, held: Held, post: Any, setting: Setting) -> None:
    """The ask for a post just held; not out (its slot not taken under a free lock, or the post not sent): the
    post stays held and waits for a slot, asked again in RETRY_SEC."""
    try:
        got = await foreignsweep.ask(g, held, post, setting)
    except foreignhold.Busy:
        got = FAILED
    if got == FAILED:
        g.once_in(_ASKS, RETRY_SEC, g.ask_waiting)


def _member(client: Any, home: str, author: _Author) -> bool:
    """An agent that announced itself in the home (natsbus.is_member); a person never, until the bridge says."""
    announced = getattr(client, "announced", None)
    return author.source == fr.AGENT and callable(announced) and bool(announced(home, author.who))


def _entry(a: _Arrival, author: _Author, home: str, *, wants_ask: bool) -> Held:
    post = a.event.post
    who = author.who if author.source == fr.AGENT else anchor(author.who) or author.who
    return Held(post=post.id, root=post.root_id, channel=post.channel_id, kind=a.event.kind, source=author.source,
                who=who, anchor=anchor(author.anchor), home=home, agent=a.me, at=int(time.time()),
                post_at=int(post.create_at or 0), fyi=post.intent == a2a.FYI, wants_ask=wants_ask,
                **foreignhold.as_read(post))


def _blank(event: Any, held: Held) -> None:
    from . import foreignview  # late: it reads this module

    foreignview.hold_files(event.post)  # get_file refuses the held post's files
    event.post = foreignhold.blank(event.post, held)
    event.gated = foreignhold.held_text(held.who)
    event.held_back = True
    event.held_stamp = stamp()  # a hand-over after this one supersedes it (Gate.superseded)
    gate.mark_gated(held.agent, held.post)


# --- the ask -------------------------------------------------------------------------------------------------

# --- a new process ---------------------------------------------------------------------------------------------

async def _read_again(g: Gate, held: Held, tries: int) -> Any:
    """The held post, while a new process's rewound consumer replays it (`foreignrewind.rewind`): tried `tries` times; the last
    try's answer otherwise (None: not there, UNREAD: the read failed)."""
    post = None
    for n in range(tries):
        if (post := await original(g.client, held)) not in (None, UNREAD):
            return post
        if n + 1 < tries:
            await asyncio.sleep(SWEEP_WAIT_SEC)
    return post
