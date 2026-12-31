"""RT-6.63 step 7: the sweep, the one pass that moves each open entry of an agent one step on, and what it makes
up of a write that did not land (the ask that went out, the slot of one that did not); and the server's ask itself. foreigngate.Gate runs it
after each connect, every RETRY_SEC while an entry is open, and after each post judged; the gate decides each step
(`Gate.safely`)."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

from . import foreignarrival, foreignentry, foreignhandover, foreignhold, foreignopenask, foreignslot
from . import foreignrequests as fr
from .foreignask import ASKED_TEXT, PERSON, ask_texts, owner, showable
from .foreignentry import Held
from .foreignrecord import Setting
from .foreignslot import Sent
from .foreignpost import UNREAD, again_note, close_ask, close_open, lost, off_loop, original, system_reply
from .ids import dm_seq

log = logging.getLogger(__name__)

RETRY_SEC = 30.0  # a post whose follow (or the carrier) is not settled is judged again this often
UNKEPT_MAX = 256  # posts waiting with no entry in the store (beyond LATER_MAX, or not written) per agent
RELEASE_TRIES = 10  # a released post not read is tried again this often in a process, then at the next start
ASKED, WAITS, FAILED = "asked", "waits", "failed"  # what `foreignsweep.ask` did
_ASKS = " asks"  # the timer of the asks that did not go out (no post id has a space)
_SWEEP = " sweep"  # the timer of the next sweep
_SWEPT: set[str] = set()  # the agents whose held entries this process judged again, none left waiting
_SWEEPING: set[str] = set()  # the agents whose connect judges their entries again now
_LAPSE = " lapse"  # the timer of the oldest open ask's lapse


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


async def ask_waiting(g: Any) -> None:
    """The held posts that wait for an ask's slot, oldest first, judged again (`rejudge`): asked about,
    passed, or held quietly (ADR-045 point 4), by the session that runs now (`Gate.now`)."""
    g = g.now()
    waiting = sorted((h for h in foreignhold.held_for(g.me).values() if h.waits_for_slot),
                     key=lambda h: h.at)
    for held in waiting:
        if await g.safely(held.post) == FAILED:
            g.once_in(_ASKS, RETRY_SEC, g.ask_waiting)  # not out: tried again; the next ones are asked
    if waiting:
        _at_lapse(g)


def _at_lapse(g: Any) -> None:
    """While posts wait for a slot: the waiting ones judged again RETRY_SEC after the oldest open ask lapses
    (HELD_SEC), which frees its slot."""
    opened = foreignopenask.open_asks(g.me)
    if opened:
        lapse = min(h.at for h in opened) + foreignentry.HELD_SEC - time.time()
        g.once_in(_LAPSE, max(lapse, 0.0) + RETRY_SEC, g.ask_waiting)


async def sweep(g: Any) -> None:
    """The one pass over this agent's open entries, after each connect, every RETRY_SEC while one is open and
    after each post judged: each moves one step on. What a write that did not land owes is written (the ask that
    went out, the slot of one that did not), a release not handed over is handed over, a post not judged yet is
    judged, one handed on and not collected is handed on again by a new process; at a new process's first sweep
    every held entry is judged again too, until none of them waits to be judged; then the posts that wait for a
    slot are asked about. One sweep per agent at a time: two connects in a row ask nothing twice. One that fails (the
    store not read) is made again in RETRY_SEC."""
    if g.me in _SWEEPING:
        g.once_in(_SWEEP, RETRY_SEC, g.sweep)  # it may be that of a session that ended: this one's own comes after it
        return
    _SWEEPING.add(g.me)
    try:
        first = g.me not in _SWEPT
        if await sweep_once(g, first) and first and not g.over:
            _SWEPT.add(g.me)
        await g.ask_waiting()
    except Exception as exc:  # noqa: BLE001 — made again: an entry held must not wait for the next connect
        log.info("foreign requests: a sweep failed, made again: %s", type(exc).__name__)
        g.once_in(_SWEEP, RETRY_SEC, g.sweep)
    finally:
        _SWEEPING.discard(g.me)
    keep_sweeping(g)


def keep_sweeping(g: Any) -> None:
    """The next sweep in RETRY_SEC while one of this agent's entries has work left (`_open`); one held with its ask
    out, answered "No" or held quietly waits for nothing the sweep does, so an idle host reads no store."""
    try:
        work = bool(foreignhandover.out_for(g.me)) or any(_open(h) for h in foreignhold.held_for(g.me).values())
    except foreignhold.Busy:
        work = True  # the store not read: looked at again
    if work:
        g.once_in(_SWEEP, RETRY_SEC, g.sweep)


def _open(h: Held) -> bool:
    """Work left for the sweep: not judged yet, released and not handed over, waiting for a slot, a slot taken
    in this process, or an ask whose write did not land."""
    return (h.later or h.pending or h.waits_for_slot or h.ask == foreignentry.RESERVED
            or foreignslot.slots.unwritten(h.key) is not None)


async def sweep_once(g: Any, first: bool) -> bool:
    """Each entry one step on (`_step`); True when none of them waits to be judged."""
    stays = False
    entries = sorted(foreignhold.held_for(g.me).values(), key=lambda h: h.at)
    g._waiting.update({h.post: h for h in entries if h.later})  # one displaced before its step is still judged
    for held in entries:
        stays = await step(g, held, first) == foreignarrival.LATER or stays
    for out in foreignhandover.out_for(g.me):
        await hand_on_again(g, out)
    return not stays


async def step(g: Any, held: Held, first: bool) -> str:
    if first or held.pending or held.later:
        return str(await g.safely(held.post, start=first))
    try:
        await make_up(g, held)
    except Exception as exc:  # noqa: BLE001 — made up at the next sweep
        log.info("foreign request %s: its write not made up yet: %s", held.post, type(exc).__name__)
    return ""


async def make_up(g: Any, held: Held) -> None:
    """What an earlier write that did not land owes: the ask that went out (`foreignslot.slots`), or the
    slot of one that did not go out and was not freed."""
    if (late := foreignslot.slots.unwritten(held.key)) is not None:
        await write_asked(g, held, late)
    elif held.reserved_here and held.key not in g._asking:
        await free_slot(g, held, foreignslot.slots.number(held.key), again=True)


async def hand_on_again(g: Any, out: Held) -> None:
    """An entry handed on and not collected whose post is neither in the agent's queue (`foreignhandover.settled_here`)
    nor on its way there (`Gate.flying`: a hand-on, or a replay that came first): handed on again, once in this
    process. Past HELD_SEC from the hold it lapses; a post not there to read goes after RELEASE_TRIES sweeps, as a
    release does (the requester asked to write anew)."""
    if _gone(g, out):
        return
    try:
        if not out.releasable(time.time()):
            await off_loop(foreignhandover.collected, out.key)  # lapsed: never handed on after 24 hours
            return
        post = await original(g.client, out)
        if post is UNREAD or (post is None and not _given_up(g, out)):
            return  # tried again at the next sweep
        if post is None:
            await off_loop(foreignhandover.collected, out.key)
            await lost(g.client, out)
            return
        g._unfound.pop(out.key, None)
        if not _gone(g, out):  # none came first while it was read
            await g._hand_on(out, post)
    except Exception as exc:  # noqa: BLE001 — at the next sweep
        log.info("foreign request %s not handed on again: %s", out.post, type(exc).__name__)


def _gone(g: Any, out: Held) -> bool:
    """The post is in the agent's queue (`foreignhandover.settled_here`) or on its way there (`Gate.flying`): nothing to
    hand on, or to hand on again."""
    return foreignhandover.settled_here(out.key) or g.flying(out.key)


def _given_up(g: Any, out: Held) -> bool:
    """Not there to read for the RELEASE_TRIES-th sweep (the rewound consumer may still bring it)."""
    misses = g._unfound[out.key] = g._unfound.get(out.key, 0) + 1
    return bool(misses >= RELEASE_TRIES)


async def write_asked(g: Any, held: Held, sent: Sent) -> bool:
    """The ask that went out written on its entry, on the slot it was sent for (`foreignopenask.asked`); it counts as
    asked in this process from the moment it went out (`Slots.went_out`) until then. Not written (Busy): written
    again in RETRY_SEC. False where its slot is gone: then this ask is closed."""
    try:
        if await off_loop(foreignopenask.asked, held.key, sent):
            return True
    except foreignhold.Busy:
        g.once_in(f" asked {held.post} {sent.slot}", RETRY_SEC, lambda: write_asked(g, held, sent),
                  closed=True)
        return True
    if closed := await close_open(g.client, replace(held, ask=sent.ask)):
        _tell_of_the_next(g, held.key, closed)
    return False


async def close_to_ask_anew(g: Any, held: Held) -> None:
    """The ask for `held`, taken off its entry to ask about the post anew, closed; its thread is told of the next."""
    _tell_of_the_next(g, held.key, await close_ask(g.client, held))


def _tell_of_the_next(g: Any, entry: str, closed: str = "") -> None:
    """The threads of the closed asks of `entry`, `closed` among them, told once where the post was asked about anew
    (`Slots.due_notes`): from here once the next ask is out, whichever comes later. In a task: no ask waits for it."""
    if closed:
        foreignslot.slots.replaced(entry, closed)
    ask, olds = foreignslot.slots.due_notes(entry)
    for old in olds:
        g.shielded(again_note(g.client, old, ask))


async def free_slot(g: Any, held: Held, slot: int, again: bool = False) -> None:
    """The slot of an ask that did not go out freed; not written (Busy): tried again in RETRY_SEC, and once it
    is free the waiting posts are judged again (no slot stays taken for HELD_SEC). A retry (`again`) frees that very
    slot, never the one a later try for the entry holds (`foreignopenask.unreserve`)."""
    try:
        await off_loop(foreignopenask.unreserve, held.key, slot)
    except foreignhold.Busy:
        g.once_in(f" free {held.post} {slot}", RETRY_SEC, lambda: free_slot(g, held, slot, again=True),
                  closed=True)
        return
    if again:
        await g.ask_waiting()


async def write_later(g: Any, post: str, fn: Callable[..., Any], **fields: Any) -> None:
    """A note on the entry that may wait: not written (Busy), tried once more in RETRY_SEC."""
    try:
        await off_loop(fn, post, **fields)
    except foreignhold.Busy:
        g.once_in(" note " + post, RETRY_SEC, lambda: off_loop(fn, post, **fields), closed=True)


@dataclass(frozen=True)
class _Asking:
    """One ask about to go out: `post` is the held post as read now, `send` posts the ask to the username `to`."""

    held: Held
    post: Any
    setting: Setting
    send: Any
    to: str


async def ask(g: Any, held: Held, post: Any, setting: Setting) -> str:
    """The server's ask, to the attested owner only (ADR-045 point 4), and once one system reply to the requester.
    One per person, home and agent, at most three open: the slot is taken under the store's lock before the ask
    goes out (WAITS without one, FAILED when it did not go out: tried again). A write after it that does not land
    (Busy) is made up later in this process (`write_asked`, `free_slot`). `post` is the held post as read now: the
    text on the ask's full card and what the entry compares at a release come from this one read, so a yes releases
    what the card showed."""
    to, send = owner(g.client)[1], post_ask
    if send is None or not to:
        return WAITS
    g._asking.append(held.key)
    try:
        return await _send_ask(g, _Asking(held, post, setting, send, to))
    finally:
        g._asking.remove(held.key)  # this try alone: another one may still be sending


async def _name_of(client: Any, held: Held) -> str:
    """A person's name as the host's records show it (the bridge's, display only), "" for an agent or none."""
    if held.source == fr.AGENT or not held.who:
        return ""
    uid = PERSON + held.who
    try:
        return str((await client.usernames({uid})).get(uid, ""))
    except Exception:  # noqa: BLE001 — the id alone
        return ""


async def _send_ask(g: Any, a: _Asking) -> str:
    client, held = g.client, a.held
    read = foreignentry.as_read(a.post)
    slot = await off_loop(foreignopenask.reserve_ask, held.key, read=read)
    if not slot:
        return WAITS
    try:
        shown = showable(held, a.post, getattr(g.inbox, "watched_channel_ids", ()))
        texts = ask_texts(held, a.setting, shown, await _name_of(client, held))
        ask = await a.send(client, Ask(held, *texts, to=a.to, link=held.post if shown is not None else ""))
    except Exception as exc:  # noqa: BLE001 — the post stays held; the ask is tried again
        log.info("foreign requests: no ask for post %s: %s", held.post, type(exc).__name__)
        await free_slot(g, held, slot)
        return FAILED
    sent = Sent(ask, a.setting.iat if a.setting.record else 0, slot, **read)
    foreignslot.slots.went_out(held.key, sent)
    if not await write_asked(g, held, sent):
        return WAITS
    _tell_of_the_next(g, held.key)
    if not foreignhold.held_for(held.agent).get(held.post, held).told:
        await system_reply(client, held, ASKED_TEXT)
        await write_later(g, held.key, foreignhold.update, told=True)
    return ASKED


# --- the hand-on of an entry marked `out`, in flight until its post is queued -----------------------------------

def _handed_on(a: Any) -> Held | None:
    entry = foreignentry.key(a.me, a.event.post.id)
    return next((h for h in foreignhandover.out_for(a.me) if h.key == entry), None)


def handed_on_here(a: Any) -> str:
    """An entry handed on and not collected (`out`): this very hand-on judges it as today ("" here); one whose post
    is in the agent's queue already, or that another path hands on now, is not handed on twice (SKIP); else this
    arrival (a replay) hands it on, in flight until the end of its way (`Gate.done`), and the sweep leaves it alone
    meanwhile. An edit the agent does not have (`newer`) is judged by itself, after that hand-on (LATER)."""
    out = _handed_on(a)
    if out is None or a.gate.flying(out.key, a.event):
        return ""
    flying = a.gate.flying(out.key)
    if not (flying or foreignhandover.settled_here(out.key)):
        a.gate.fly(out.key, a.event)
        return ""
    if not newer(a.gate, a.event):
        return foreignarrival.SKIP
    if flying:
        return str(a.gate.behind_flight(a.event, a.channel_type))
    return ""


def anothers(a: Any) -> bool:
    """The entry is handed on (`out`) by another path than this arrival, and the agent has not collected it."""
    out = _handed_on(a)
    return out is not None and not a.gate.flying(out.key, a.event)


def newer(g: Any, event: Any) -> bool:
    """An edit of a post this process handed on that is not the text it handed on: it may name the agent anew."""
    return event is not None and event.edited and not g.was_queued(event, held=False)


# --- one path at a time judges and writes a post ----------------------------------------------------------------

@dataclass(frozen=True)
class Turn:
    """The one path that judges and writes a post now, `text` the digest of what it judges; `over` once it is at the
    end of its way."""

    event: Any
    text: str
    over: asyncio.Event = field(default_factory=asyncio.Event)


async def turn(g: Any, event: Any) -> bool:
    """The post is this arrival's alone from here to the end of its way (`give_back`), before it reads the store: a
    path of the gate's own (judged again, or a hand-on) waits for the one that has it, however that one ends, then
    judges by what that one left. False after RETRY_SEC, and at once for one from the inbox's reader, which holds up
    no other event: judged again by its timer. Whoever has a turn waits for no other."""
    pid = event.post.id
    waits = event.rejudged or g.flying(foreignentry.key(g.me, pid), event)
    end = time.monotonic() + (RETRY_SEC if waits else 0.0)
    while (other := g._acting.get(pid)) is not None:
        try:
            await asyncio.wait_for(other.over.wait(), max(end - time.monotonic(), 0.0))
        except TimeoutError:
            return False
    g._acting[pid] = Turn(event, foreignentry.digest(event.post))
    return True


def give_back(g: Any, event: Any) -> None:
    mine = g._acting.get(event.post.id)
    if mine is not None and mine.event is event:
        del g._acting[event.post.id]
        mine.over.set()


def due(g: Any, held: Held) -> bool:
    """The entry may still come through; one that may not is waited for no more."""
    if held.releasable(time.time()):
        return True
    g._waiting.pop(held.post, None)
    g.let_go(held.post, edits=True)
    return False


async def recall(g: Any, pid: str, event: Any, channel_type: str | None, came: Any = None) -> Held | None:
    """No open entry of `pid`, and none in the store: its waiting one may be displaced. With its event it is
    judged from the timer; without one, the entry this process waits for stands in, unless it handed the post on
    (an edit since is judged all the same, `newer`). A held post is never lost silently (RT-6.65 step 7): without
    an event nothing of it is let go, but the pins up to an older edit (`came`) whose newer one had its turn."""
    settled = foreignhandover.settled_here(foreignentry.key(g.me, pid)) or pid in foreignhold.held_for(g.me)
    if settled and not newer(g, event):
        g._waiting.pop(pid, None)
        _let_go(g, pid, event, came)
        return None
    if event is None:
        waiting: Held | None = g._waiting.get(pid)
        if waiting is None:
            _let_go(g, pid, event, came)
        return waiting
    await g._judge_again(event, channel_type)
    return None


def _let_go(g: Any, pid: str, event: Any, came: Any) -> None:
    """With its event the post's pins go, an edit's with a timer of its own (`behind`) too; without one only those
    up to an older edit (`came`) whose newer one had its turn: the newer edit's pin stays, that edit still comes."""
    if event is not None:
        g.let_go(pid, edits=True)
    elif came is not None and came.mark is not None:
        g.let_go_upto(pid, came.mark.seq)


def _displaced(me: str, kept: Held) -> bool:
    """The store's bound dropped the waiting entry: it is in no path's hands."""
    there = kept.post in foreignhold.held_for(me) or any(o.post == kept.post for o in foreignhandover.out_for(me))
    return not (there or foreignhandover.settled_here(kept.key))


async def taken_first(a: Any, kept: Held | None, v: Any, passes: bool) -> bool:
    """A post not judged yet that passes now, whose entry another process took first (`foreignhandover.settle`); this
    arrival hands it on otherwise, in flight from before the mark (`Gate.fly`) to the end of its way. One whose
    entry was only displaced meanwhile is this arrival's too."""
    if kept is None or not passes:
        return False
    a.gate.fly(kept.key, a.event)
    took = False
    try:
        took = await off_loop(foreignhandover.settle, kept.key, later=True)
    finally:
        if not took:
            land(a.gate, a.event)  # not marked (another process's, displaced, or not written): not in flight
    return not (took or _displaced(a.me, kept))


# --- what is in flight to the agent's queue (Gate.fly, flying, queued, done) ---------------------------------------

def fly(g: Any, entry: str, event: Any) -> None:
    """`event` hands on the entry (marked `out`, or about to be): in flight until the end of its way (`done`)."""
    g._handing.setdefault(entry, []).append(event)


def flying(g: Any, entry: str, event: Any = None) -> bool:
    """An event hands the entry on now (`event`: this one)."""
    events = g._handing.get(entry, [])
    return any(e is event for e in events) if event is not None else bool(events)


def queued(g: Any, event: Any) -> bool:
    """The inbox puts `event` in the agent's queue: the post waits no more. Where it hands on an entry marked `out`,
    that entry counts as handed on in this process from now (`foreignhandover.queued`), never before; one held back
    is told to the agent from now (`Gate.told`). False: not handed on, the session ended meanwhile and its queue
    reaches nobody; the next one judges the post, or this inbox opened again (`broken_off`)."""
    pid = event.post.id
    entry = foreignentry.key(g.me, pid)
    if g.over and not event.held_back:  # "held back" hands nothing on, and is told where this inbox opens again
        g.now().keep_sweeping()  # the next session judges the post
        return not its_own(g, event)
    flying, mine = g.flying(entry, event), g._acting.get(pid)
    if (g._waiting.pop(pid, None) is not None or flying) and mine is not None and not g.superseded(event):
        g.note_queued(pid, mine.text, event.held_back)
    if not event.held_back:
        _goes_on(g, event, entry if flying else "")
    return True


def _goes_on(g: Any, event: Any, entry: str) -> None:
    """`event`, not held back, is queued: its pins go with it, and the `entry` it hands on counts as handed on."""
    g.pins_queued(event)
    if entry:
        event.owed = entry_owes(entry, event.post)
        foreignhandover.queued(entry)


def entry_owes(entry: str, post: Any) -> bool:
    """The entry of a post handed over brings it back to a new process until the agent collected it: the home's consumer
    starts at it (foreignrewind), a person's is read from the history. Not a direct message, whose lane is read
    again from its read mark alone, and no entry of this session alone: there that mark passes none that waits."""
    return dm_seq(post.id) is None and not foreignhold.only_here(entry)


def its_own(g: Any, event: Any) -> bool:
    """The gate waits for the post, or `event` hands its entry on: either brings it back by itself."""
    return event.post.id in g._waiting or g.flying(foreignentry.key(g.me, event.post.id), event)


def broken_off(g: Any, event: Any, channel_type: str | None) -> None:
    """An error or a cancel ended `event`'s way: a post that still waits, or that it was handing on, is looked at
    again, from its timer and by the sweep, with nothing of the verdict it had; the people position waits for it."""
    if its_own(g, event):
        g._pin(event)
        again = None if event.held_back else replace(event, request_ok=False, gated="", unaddressed=False)
        g.look_again(again, channel_type, event.post.id)
        keep_sweeping(g)


def done(g: Any, event: Any) -> None:
    """`event` went the inbox's way to its end, or was cancelled: no longer in flight, its turn over."""
    give_back(g, event)
    land(g, event)


def land(g: Any, event: Any) -> None:
    """`event` hands on no entry any more; its turn goes on."""
    entry = foreignentry.key(g.me, event.post.id)
    events = [e for e in g._handing.get(entry, []) if e is not event]
    if events:
        g._handing[entry] = events
    else:
        g._handing.pop(entry, None)
        g.landed(event.post.id)
