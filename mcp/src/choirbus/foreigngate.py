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
store's calls run in a thread (`_off_loop`): its lock may wait.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from . import a2a, asks, foreignhold, foreignrequests as fr, gate, stats, trust
from .foreignhold import Held
from .foreignask import ASKED_TEXT, WRITE_AGAIN_TEXT, ask_texts, owner, public, requester as _requester, showable
from .foreignmark import Mark, anchor
from .foreignrecord import AS_TODAY, Setting, current
from .ids import dm_seq
from .natsbus import is_nats_user

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

PERSON = "hu:"  # nats_port.PERSON: the author id of a person over NATS
PASS, DECIDED, LATER = "", "decided", "later"  # what `arrive` says
SKIP = "skip"  # a bridge's copy of a NATS post kept or held: never delivered (no second delivery, no text)
RETRY_SEC = 30.0  # a post whose follow (or the carrier) is not settled is judged again this often
RELEASE_TRIES = 10  # a released post not read is tried again this often in a process, then at the next start
SWEEP_TRIES = 3     # ... and at a new process's start, while its consumer replays it (foreignrewind), every
SWEEP_WAIT_SEC = 5.0  # this many seconds
ASKED, WAITS, FAILED = "asked", "waits", "failed"  # what `_ask` did
ADDRESSED = ("mention", "dm")
UNREAD: Any = object()  # what `original` gives when the read failed: tried again, never "write anew"
ANSWER_TRIES = 5        # an owner's answer while the store is locked (foreignhold.Busy) is tried again so often,
ANSWER_RETRY_SEC = 2.0  # this many seconds apart


def _event(**kw: Any) -> Any:
    from .websocket_inbox import ClassifiedEvent  # late: the inbox imports this module

    return ClassifiedEvent(**kw)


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
        if got == SKIP:
            self.inbox.handled(event.post)  # its NATS post is the one delivered, or held; or hidden
            return False
        if got == LATER:
            return False
        if got != DECIDED:
            await self.inbox._gate(event, channel_type)
        elif event.held_back:
            self.inbox.handled(event.post)  # held: it wakes nobody and holds no mark
        return True

    async def _foreign(self, event: Any, channel_type: str | None) -> str:
        if await self._hushed(event):
            return SKIP
        if not judged_here(event, self.me):
            return PASS
        try:
            mine = await self.inbox._in_own_thread(event.post, event.kind)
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
        if not trust.pinned() or await _no_record():
            return False
        return await _stranger(self.client, event.post)

    async def wait(self, event: Any, channel_type: str | None) -> None:
        """Judged again in RETRY_SEC; kept in the store as not judged yet, so a restart judges it again too."""
        post = event.post
        who = str(post.user_id or "").removeprefix(PERSON)
        h = Held(post=post.id, root=post.root_id, channel=post.channel_id, kind=event.kind, source="", who=who,
                 anchor="", home="", agent=self.me, at=int(time.time()), post_at=int(post.create_at or 0),
                 **foreignhold.as_read(post))
        try:
            kept = await _off_loop(foreignhold.wait, h)
        except foreignhold.Busy:
            kept = False  # not written: judged straight from its timer
        if time.time() * 1000 - (post.create_at or 0) >= foreignhold.HELD_SEC * 1000:
            return  # past 24 h: never released
        if kept:
            self.once_in(post.id, RETRY_SEC, lambda: self.safely(post.id, event=event, channel_type=channel_type))
        else:  # beyond LATER_MAX, or not written: no entry, so the timer judges the post itself, as the inbox does
            self.once_in(post.id, RETRY_SEC, lambda: self._judge_again(event, channel_type))

    async def _judge_again(self, event: Any, channel_type: str | None) -> None:
        """A waiting post the store did not keep, judged from its timer: by its entry where one was written since,
        never again where this process handed it on already (`foreignhold.settled_here`), else as the inbox does."""
        pid = event.post.id
        if foreignhold.settled_here(pid):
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
        held = _open_entry(self.me, pid)
        if held is None or not held.releasable(time.time()):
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
            held = _open_entry(self.me, pid)
            if held is not None and held.releasable(time.time()):
                self.once_in(pid, RETRY_SEC, lambda: self.safely(pid, start=kw.get("start", False)))
            return LATER

    async def _not_read(self, held: Held, post: Any, start: bool) -> str:
        if post is None:
            await lost(self.client, held)  # read, and not there: the requester writes anew (where asked)
            return ""
        if held.releasable(time.time()):  # the read failed: tried again
            self.once_in(held.post, RETRY_SEC, lambda: self.safely(held.post, start=start))
        return LATER

    async def _later_again(self, held: Held, event: Any, post: Any, channel_type: str | None) -> str:
        """A post not judged yet goes the inbox's way again (`arrive`), marked `rejudged`: it acts only while
        its entry still waits, so another path that judged it first delivers it alone."""
        again = replace(event, rejudged=True) if event is not None else _event(kind=held.kind, post=post,
                                                                               rejudged=True)
        await self.inbox._classified(again, channel_type or _lane_type(held.post))
        kept = foreignhold.held_for(self.me).get(held.post)
        return LATER if kept is not None and kept.later else ""

    async def _held_again(self, held: Held, post: Any, start: bool) -> str:
        """A held post judged again: released only by a sure verdict (`_frees`), asked about where it waits for
        a slot (anew at a new process's start), else held quietly: after a "No" no new ask."""
        event = _event(kind=held.kind, post=post)
        mine = await self.inbox._in_own_thread(post, held.kind)
        v = await verdict(_Arrival(self, event, mine is not False, _lane_type(held.post)))
        if _undecided(v):
            self.once_in(held.post, RETRY_SEC, lambda: self.safely(held.post, start=start))
            return LATER
        if not _frees(v):
            return await self._hold_again(held, post, v)
        if await _off_loop(foreignhold.settle, held.post, later=False):
            await close_ask(self.client, held)
            await self.handed(post, held)  # no longer held: its gated mark and its files free
            await self.inbox._classified(event, _lane_type(held.post))  # judged anew: a request ok, or as today
        return ""

    async def _hold_again(self, held: Held, post: Any, v: _Verdict) -> str:
        if v.got == fr.HOLD_ASK and v.setting is not None:
            return await self._ask_again(held, post, v.setting)
        if held.wants_ask and v.got in (fr.HOLD, fr.REFUSE):
            await _off_loop(foreignhold.update, held.post, wants_ask=False)  # held quietly, asked no more
        return ""

    async def _ask_again(self, held: Held, post: Any, setting: Setting) -> str:
        """Asked about where it waits for a slot; an ask an earlier process sent (`Held.reaskable`, never this
        process's own: not at a start, not at a reconnect) closed and asked anew by this one, once, by the one path
        that takes it off the entry (`foreignhold.clear_ask`)."""
        now = time.time()
        if held.reaskable(now) and await _off_loop(foreignhold.clear_ask, held.post, held.ask, wants_ask=True):
            await close_ask(self.client, held)
            held = replace(held, ask="", wants_ask=True)
        if held.wants_ask and held.askable(now):
            return await _ask(self, held, post, setting)
        return ""

    async def release(self, held: Held, tries: int = RELEASE_TRIES, *, last: bool = False) -> bool:
        """"Once" (or "Yes, and here") releases exactly the held post, read again unchanged, marked request_ok;
        True when this call handed it over (`foreignhold.take`: once, whichever path comes first). Not read:
        tried again (`tries` times, then at a new process's start, where the `last` try asks the requester to
        write anew when the post is not there); changed since it was held: not released, asked anew."""
        if foreignhold.handed_here(held.post):
            return False  # this process handed it over already: once
        post = await original(self.client, held)
        if post is None or post is UNREAD:
            await self._release_later(held, post, tries, last)
            return False
        if foreignhold.changed(held, post):
            await self.ask_anew(held, post)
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
            taken = await _off_loop(foreignhold.take, held.post, foreignhold.digest(post))
        except foreignhold.Busy:
            log.info("foreign request %s waits for the store to hand it over", held.post)
            self.once_in(held.post, RETRY_SEC, lambda: self.safely(held.post))
            return False
        if taken is None:
            return False  # handed over already, or changed
        await self.inbox._put(_event(kind=held.kind, post=post, request_ok=True))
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
        if held is not None and held.pending:
            await self.release(held, tries, last=last)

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

    def collected(self, post: Any) -> None:
        """The agent collected a released post this process handed over: its entry is no longer `pending`, so a
        new process hands it over no second time."""
        if foreignhold.handed_here(post.id):
            task = asyncio.ensure_future(self._collected(post.id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _collected(self, pid: str) -> None:
        try:
            await _off_loop(foreignhold.collected, pid)
        except foreignhold.Busy:  # not written: tried again, so a new process hands it over no second time
            self.once_in(" collected " + pid, RETRY_SEC, lambda: self._collected(pid))

    async def ask_anew(self, held: Held, post: Any) -> None:
        """The post changed since it was held: the old ask closed, the answer void, asked again about it as it
        is now; by the one path that takes the ask the caller saw off the entry (`foreignhold.clear_ask`)."""
        if not await _off_loop(foreignhold.clear_ask, held.post, held.ask, answer="", pending=False,
                               wants_ask=True, **foreignhold.as_read(post)):
            return
        await close_ask(self.client, held)
        await self.ask_waiting()

    async def ask_waiting(self) -> None:
        """The held posts that wait for an ask's slot, oldest first, judged again (`rejudge`): asked about,
        passed, or held quietly (ADR-045 point 4)."""
        waiting = sorted((h for h in foreignhold.held_for(self.me).values()
                          if h.wants_ask and not h.ask and not h.answer and not h.gone and not h.later),
                         key=lambda h: h.at)
        for held in waiting:
            if await self.safely(held.post) == FAILED:
                self.once_in(_ASKS, RETRY_SEC, self.ask_waiting)  # not out: tried again
                return
        if waiting:
            self._at_lapse()

    def _at_lapse(self) -> None:
        """While posts wait for a slot: the waiting ones judged again RETRY_SEC after the oldest open ask lapses
        (HELD_SEC), which frees its slot."""
        opened = foreignhold.open_asks(self.me)
        if opened:
            lapse = min(h.at for h in opened) + foreignhold.HELD_SEC - time.time()
            self.once_in(_LAPSE, max(lapse, 0.0) + RETRY_SEC, self.ask_waiting)

    def after_connect(self) -> None:
        """`connected` in a task of its own: a connect never waits for it."""
        task = asyncio.ensure_future(self.connected())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def connected(self) -> None:
        """After each connect: a release not handed over yet is handed now; at a new process's first connect every
        held entry is judged again too (RT-6.63 step 7, `rejudge`), until none of them waits to be judged."""
        if self.me in _SWEEPING:
            return  # one sweep per agent at a time: two connects in a row ask nothing twice
        _SWEEPING.add(self.me)
        try:
            first = self.me not in _SWEPT
            if await self._sweep(first) and first:
                _SWEPT.add(self.me)
            await self.ask_waiting()
        finally:
            _SWEEPING.discard(self.me)

    async def _sweep(self, first: bool) -> bool:
        """Each entry released and not handed over, and at a first connect each held one, judged again; True when
        none of them waits to be judged."""
        stays = False
        for held in sorted(foreignhold.held_for(self.me).values(), key=lambda h: h.at):
            if held.pending or first:
                stays = await self.safely(held.post, start=first) == LATER or stays
        return not stays

    async def for_model(self, ask: str, user: str, emoji: str) -> bool:
        """Whether a reaction goes on to the model: one to an open ask of the agent, never to the server's ask
        for a held post, which this takes (RT-6.63 step 7), also where no entry names that ask."""
        if not asks.is_open(self.me, ask):
            return False
        if not asks.is_foreign(self.me, ask) and foreignhold.entry_of_ask(self.me, ask) is None:
            return True
        try:
            await answer(self, ask, user, emoji)
        except Exception as exc:  # noqa: BLE001 — the server's ask all the same: never the model's
            log.info("answer to the held request's ask %s not judged: %s", ask, type(exc).__name__)
        return False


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
        if not await gate.active(client):
            return False
        return (await gate.author_classes(client, [post]))[0] in (gate.OTHER, gate.FOREIGN)
    except Exception as exc:  # noqa: BLE001 — a record is in force: in doubt hidden
        log.info("foreign requests: a system reply's author not read: %s", type(exc).__name__)
        return True


def _lane_type(post: str) -> str | None:
    """The channel type the inbox judges a kept post by: "D" for a DM."""
    return "D" if dm_seq(post) is not None else None


def _undecided(v: Any) -> bool:
    """Judged again later: a follow not settled, or a hold while the carrier is not read."""
    if v.got == LATER:
        return True
    return v.setting is not None and _waits(v.got, v.setting)


_ASKS = " asks"  # the timer of the asks that did not go out (no post id has a space)
_SWEPT: set[str] = set()  # the agents whose held entries this process judged again, none left waiting
_SWEEPING: set[str] = set()  # the agents whose connect judges their entries again now
_LAPSE = " lapse"  # the timer of the oldest open ask's lapse
BUSY_TRIES = 3  # a store call whose lock was not free, or whose write failed (foreignhold.Busy), so often in all,
BUSY_RETRY_SEC = 0.2  # this many seconds apart (the lock itself waits foreignhold.LOCK_SEC)


async def _off_loop(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    """A call into the store, whose lock may wait up to foreignhold.LOCK_SEC: in a thread, never in the loop. A
    write whose lock was not free or that failed (foreignhold.Busy: nothing counted) is tried again, BUSY_TRIES in
    all; then Busy goes to the caller, which keeps the post to be judged again."""
    for n in range(BUSY_TRIES):
        try:
            return await asyncio.to_thread(fn, *args, **kw)
        except foreignhold.Busy as exc:
            if n + 1 >= BUSY_TRIES:
                raise
            log.info("foreign requests: the store waits (%s): tried again", exc)
            await asyncio.sleep(BUSY_RETRY_SEC)
    raise foreignhold.Busy("not tried")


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
    if copy := _copy_of(a):
        return await _copy(a, copy)
    kept = foreignhold.held_for(a.me).get(a.event.post.id)
    if kept is not None and not kept.later:  # judged before (a restart, a backfill, an edit): as it was decided
        return await _as_kept(a, kept)
    if kept is None and a.event.rejudged:
        return SKIP  # judged again, and another path judged it first: it acted alone
    v = await verdict(a)
    if await _taken_first(kept, v):
        return SKIP  # no longer waiting: the path that took its entry hands it on, once
    got = await _act(a, v)
    if got == LATER:
        await a.gate.wait(a.event, a.channel_type)
    return got


async def _taken_first(kept: Held | None, v: _Verdict) -> bool:
    """A post not judged yet that passes now, whose entry another path took first (`foreignhold.settle`)."""
    if kept is None or not _passes(v):
        return False
    return not await _off_loop(foreignhold.settle, kept.post, later=True)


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
    if a.event.kind not in ADDRESSED and not a.mine:
        return _Verdict(PASS, author)  # not addressed (its thread read now): sure, it frees a held reply
    if not await _in_scope(a):
        return _Verdict(PASS)
    setting = await current()
    if setting.level == AS_TODAY and not setting.wait:
        return _Verdict(PASS, author, setting)  # without a record, and in doubt: today's rule, with no wait
    item = Item(a.event.post, author, dm=a.event.kind == "dm")
    got = (await verdicts(judging(a.client, a.me, setting), [item]))[item.post.id]
    log.info("foreign requests: post %s judged %s", a.event.post.id, got)
    return _Verdict(got, author, setting)


def _copy_of(a: _Arrival) -> str:
    from . import foreignview  # late: it reads this module

    return foreignview.mirrored(a.client, a.event.post)


async def _copy(a: _Arrival, nats_post: str) -> str:
    """A bridge's copy whose author the setting cannot map (foreignview.mirrored): SKIP where its NATS post is
    kept (released: delivered once, by the release; held: held), and while a record is in force for one addressed
    to the agent; else as today."""
    if nats_post in foreignhold.held_for(a.me):
        return SKIP
    if a.event.kind not in ADDRESSED and not a.mine:
        return PASS
    setting = await current()
    return PASS if setting.level == AS_TODAY and not setting.wait else SKIP


async def _in_scope(a: _Arrival) -> bool:
    """Addressed to the agent, on a host with pins (a record counts only from the pinned owner), the gate on, and
    by someone of another circle."""
    if a.event.kind not in ADDRESSED and not a.mine:
        return False
    if not trust.pinned() or not await gate.active(a.client):
        return False
    return (await gate.author_classes(a.client, [a.event.post]))[0] in (gate.OTHER, gate.FOREIGN)


async def _as_kept(a: _Arrival, kept: Held) -> str:
    """As it was decided: released and not handed over yet, handed over now marked request_ok, by the one path
    that takes it (`foreignhold.take`); handed over already: SKIP; else blanked. A post released and changed since
    (an edit) is held again and asked about anew (RT-6.63 step 7)."""
    post = a.event.post
    if not kept.released or kept.gone:
        _blank(a.event, kept)
        return DECIDED
    if foreignhold.changed(kept, post):
        _blank(a.event, kept)
        await a.gate.ask_anew(kept, post)
        return DECIDED
    if kept.pending and not foreignhold.handed_here(kept.post):
        await a.gate.shielded(a.gate._hand(kept, post))  # queued there, marked request_ok, once
    return SKIP


# --- the judgement the inbox and the read paths share (foreignview) -----------------------------------------------

SHOWN = (AS_TODAY, fr.OUTSIDE, fr.REQUEST_OK)  # the verdicts whose post the agent reads as it is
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
    _senders: dict[tuple[str, str, str], tuple[bool, int]] = field(default_factory=dict)

    def sender(self, author: _Author, post: Any, outside: str) -> fr.Sender:
        key = (author.source, author.who, author.anchor)
        if key not in self._senders:
            self._senders[key] = (_member(self.client, self.setting.home, author),
                                  foreignhold.refused_iat(anchor(author.anchor), self.setting.home))
        member, refused = self._senders[key]
        who = author.anchor or ("" if author.source == fr.AGENT else author.who)
        return fr.Sender(author.source, who, member=member, fyi=post.intent == a2a.FYI, refused_iat=refused,
                         outside=outside)


async def in_force() -> Setting:
    """The setting in force now (foreignrecord.current), for the read paths."""
    return await current()


def judging(client: Any, me: str, setting: Setting) -> Judging:
    return Judging(client, me, setting, owner(client)[0], public(client))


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
    got = fr.judge(j.setting, j.sender(i.author, i.post, outside), j.owner, public=j.public).verdict
    return LATER if j.setting.wait and got == fr.HOLD else got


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
    names = {n.lower() for n in facts.named}
    who = (await gate.author_name(client, post)).lower().lstrip("@")
    return bool(names & {who, post.user_id.lower(), post.user_id.removeprefix(PERSON).lower()})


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
    if await _ask(g, held, post, setting) == FAILED:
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
    gate.mark_gated(held.agent, held.post)


# --- the ask -------------------------------------------------------------------------------------------------

async def _ask(g: Gate, held: Held, post: Any, setting: Setting) -> str:
    """The server's ask, to the attested owner only (ADR-045 point 4), and once one system reply to the requester.
    One per person, home and agent, at most three open: the slot is taken under the store's lock before the ask
    goes out (WAITS without one, FAILED when it did not go out: tried again). `post` is the held post as read now:
    the text on the ask's full card and what the entry compares at a release come from this one read, so a yes
    releases what the card showed."""
    client = g.client
    to, send = owner(client)[1], post_ask
    if send is None or not to:
        return WAITS
    if not await _off_loop(foreignhold.reserve_ask, held.post, read=foreignhold.as_read(post)):
        return WAITS
    try:
        shown = showable(held, post, getattr(g.inbox, "watched_channel_ids", ()))
        ask = await send(client, Ask(held, *ask_texts(held, setting, shown), to=to,
                                      link=held.post if shown is not None else ""))
    except Exception as exc:  # noqa: BLE001 — the post stays held; the ask is tried again
        log.info("foreign requests: no ask for post %s: %s", held.post, type(exc).__name__)
        await _off_loop(foreignhold.unreserve, held.post)
        return FAILED
    if not await _off_loop(foreignhold.asked, held.post, ask, setting.iat if setting.record else 0):
        await close_ask(client, replace(held, ask=ask))  # another process asked meanwhile, or it is held no longer
        return WAITS
    if not foreignhold.held_for(held.agent).get(held.post, held).told:
        await system_reply(client, held, ASKED_TEXT)
        await _off_loop(foreignhold.update, held.post, told=True)
    return ASKED




async def system_reply(client: ChatPort, held: Held, text: str) -> None:
    """The server's own reply to the requester: in their thread, or for a DM (`n1:@dm:…`, no thread) a DM back."""
    stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
    props = {a2a.system_key(): True}
    try:
        if dm_seq(held.post) is not None:
            send = getattr(client, "dm", None)
            if send is None or not await send(held.who, text, props=props):
                log.info("foreign requests: no DM back to %s: not over NATS", held.who)
            return
        await client.post(text, channel_id=held.channel or None, root_id=held.root or held.post, props=props)
    except Exception as exc:  # noqa: BLE001 — the ask is out all the same
        log.info("foreign requests: no system reply for %s: %s", held.post, type(exc).__name__)


async def close_ask(client: ChatPort, held: Held) -> None:
    """The server's ask for `held` closed: no longer open for the agent, marked done for the person."""
    if not held.ask or held.ask == foreignhold.RESERVED:
        return
    asks.resolve(held.agent, held.ask)
    try:
        await client.add_reaction(held.ask, a2a.done_reaction())
    except Exception as exc:  # noqa: BLE001 — closed here all the same
        log.info("foreign requests: the old ask %s not marked: %s", held.ask, type(exc).__name__)


async def lost(client: ChatPort, held: Held) -> None:
    """The held post is not there to read again (a restart, RT-6.63 step 7): its ask closed, the requester,
    where it was asked about, asked to write anew; the entry stays, its text hidden."""
    await close_ask(client, held)
    if not held.gone and held.asked_about:
        await system_reply(client, held, WRITE_AGAIN_TEXT)
    await _off_loop(foreignhold.update, held.post, gone=True, pending=False, wants_ask=False)


# --- the answers -----------------------------------------------------------------------------------------------

async def answer(g: Gate, ask: str, user: str, emoji: str) -> bool:
    """A reaction to an ask: True when it is the server's ask for a held post (it never reaches the model). Only
    the attested owner's keycap answers it (Yes, and here, Once, No, by position), in the chat or the console."""
    held = foreignhold.entry_of_ask(g.me, ask)
    if held is None:
        return False
    if not _answerable(held) or not await _from_owner(g.client, user):
        return True
    in_force = await current()
    index = (asks.choice_of(emoji) or 0) - 1
    got = fr.answered(index, Mark(held.source, _requester(held), held.home, held.post, held.iat), in_force,
                      held.anchor)
    if got:
        await _apply(g, _Answer(held, got, in_force))
    return True


@dataclass(frozen=True)
class _Answer:
    held: Held
    got: str
    in_force: Setting


def _answerable(held: Held) -> bool:
    """Not answered yet, its post still readable, and its ask not lapsed (HELD_SEC): a later answer releases
    nothing."""
    return not held.answer and not held.gone and not held.lapsed(time.time())


async def _from_owner(client: ChatPort, user: str) -> bool:
    """The answerer is the attested owner: a person's id over NATS (`hu:<anchor>`, the console's too) by its
    anchor, any other account by its username."""
    mine, name = owner(client)
    if not mine:
        return False
    if user.startswith(PERSON):
        return anchor(user[len(PERSON):]) == mine
    if not name:
        return False  # without the owner's name only the anchor counts: "" never matches
    try:
        return (await client.usernames({user})).get(user, "").lower() == name.lower()
    except Exception as exc:  # noqa: BLE001 — unsure: no answer
        log.info("foreign requests: the answerer was not read: %s", type(exc).__name__)
        return False


async def _apply(g: Gate, a: _Answer, tries: int = ANSWER_TRIES) -> None:
    """The answer set under the store's lock; only the call that set it acts (two answers at once release once).
    A lock not free (foreignhold.Busy) loses no answer: it is tried again."""
    held, got, in_force = a.held, a.got, a.in_force
    try:
        claimed = await _off_loop(foreignhold.answer_once, held.post, held.ask, got)
    except foreignhold.Busy:
        log.info("foreign requests: the answer to %s waits for the store's lock", held.ask)
        if tries > 1:
            g.once_in(" answer " + held.post, ANSWER_RETRY_SEC, lambda: _apply(g, a, tries - 1))
        return
    if claimed is None:
        return
    if got == foreignhold.NO:
        await _off_loop(foreignhold.refuse, held.anchor, held.home, max(held.iat, in_force.iat, 1))
    asks.resolve(held.agent, held.ask)
    if got in foreignhold.RELEASED:
        await g.release(claimed)
    await g.ask_waiting()  # a slot is free


async def original(client: ChatPort, held: Held) -> Any:
    """The held post as it is now, read again for its release: from the session's memory (a DM too, which has no
    thread), else from its thread; None when it is not there, UNREAD when the read failed."""
    known = getattr(client, "known_post", None)
    if callable(known) and (post := known(held.post)) is not None:
        return post
    if dm_seq(held.post) is not None:
        return None
    try:
        thread = await client.thread(held.root or held.post)
    except Exception as exc:  # noqa: BLE001 — not read: tried again
        log.info("foreign requests: post %s not read again: %s", held.post, type(exc).__name__)
        return UNREAD
    return next((p for p in thread.posts if p.id == held.post), None)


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
