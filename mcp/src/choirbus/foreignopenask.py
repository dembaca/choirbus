"""The server's ask in the store (RT-6.63 steps 6 and 7): its slot, sent, answered, counted."""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from . import foreignentry, foreignhold, foreignslot
from .foreignentry import RELEASED, RESERVED, Held
from .foreignform import _State
from .foreignslot import Sent

ASKS_MAX = 3             # the server's asks open per agent (ADR-045 point 4)
ANSWERED = "another answer came first"  # why a later one counts for nothing (`uncounted`)


def clear_ask(entry: str, ask: str, **fields: Any) -> bool:
    """The ask `ask` taken off the entry of `post` (with `fields`), only while it is still the one the caller saw: a
    second path that asked anew meanwhile keeps its own ask; True when this call took it."""
    got: list[bool] = []

    def clear(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and h.ask == ask:
            s.held[entry] = replace(h, ask="", **fields)
            got.append(True)
    foreignhold._change(clear, local=True, strict=True)
    return bool(got)


def entry_of_ask(agent: str, ask: str) -> Held | None:
    """The entry whose ask is `ask`, also one whose ask went out while its write waits (`slots`)."""
    return next((got for h in foreignhold.held_for(agent).values() if (got := _as_asked(h)).ask == ask), None)


def asked(entry: str, sent: Sent) -> bool:
    """The server's ask for the held post went out; written only on the slot it was sent for. False where that slot
    is gone (another process or a later ask of the post took it, or the entry is gone): the caller closes its ask."""
    got: list[bool] = []

    def write(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and h.reserved_here and foreignslot.slots.number(entry) == sent.slot:
            s.held[entry] = replace(h, ask=sent.ask, iat=sent.iat, wants_ask=False)
        got.append(entry in s.held and s.held[entry].ask == sent.ask)  # an answer may have written it already
    foreignhold._change(write, strict=True)
    foreignslot.slots.settled(entry, sent.ask)
    return got[-1]


def _as_asked(h: Held) -> Held:
    """`h` with the ask this process sent and could not write yet for the slot it holds now, else as it is."""
    late = foreignslot.slots.waiting(h.key)
    if late is None or not h.reserved_here:
        return h
    return replace(h, ask=late.ask, iat=late.iat, wants_ask=False)


def reserve_ask(entry: str, now: float | None = None, *, read: Mapping[str, Any] | None = None) -> int:
    """Take the slot of the server's ask for `post` under the entry's lock, before the ask goes out (ADR-045
    point 4: one per person, home and agent, at most ASKS_MAX open): the slot's number (`slots`) when it got one;
    else 0, and it waits (`wants_ask`) for a free slot. `read`: the post as the ask shows it (`as_read`), kept with
    the slot."""
    got: list[int] = []

    at = time.time() if now is None else now

    def take(s: _State) -> None:
        h = s.held.get(entry)
        if h is None or not h.askable(at):
            got.append(0)
            return
        free = _slot_free(s, h, at)
        s.held[entry] = replace(h, ask=RESERVED if free else "", wants_ask=True, by=foreignentry._process if free else h.by,
                               **((read or {}) if free else {}))
        got.append(foreignslot.slots.take(entry) if free else 0)
    foreignhold._change(take, now, strict=True)
    if not (got and got[-1]) or entry not in foreignhold.load(now).held:  # _fit may have dropped it at once: no ask
        return 0
    foreignentry._asked_here.add(entry)
    return got[-1]


def _slot_free(s: _State, h: Held, at: float) -> bool:
    """Fewer than ASKS_MAX asks open for its agent, none of them for that person and home."""
    mine = [e for e in s.held.values() if e.agent == h.agent and e.asking(at)]
    return len(mine) < ASKS_MAX and not any(e.anchor == h.anchor and e.home == h.home for e in mine)


def unreserve(entry: str, slot: int) -> None:
    """The ask for `post` did not go out: its slot, the one of that number while this process still holds it, is
    free again, and it waits for the next try; never the slot of an ask that went out. Busy when it was not
    written."""
    def free(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and _as_asked(h).reserved_here and foreignslot.slots.number(entry) == slot:
            s.held[entry] = replace(h, ask="", wants_ask=True)
    foreignhold._change(free, strict=True)


def answer(entry: str, got: str, now: float | None = None) -> None:
    foreignhold._change(lambda s: foreignhold._set(s, entry, answer=got), now)


def answer_once(entry: str, ask: str, got: str, now: float | None = None, *,
                no: tuple[str, str, int] | None = None, still: Callable[[], bool] | None = None) -> Held | None:
    """The answer `got` to the ask `ask` of `post`, set under the entry's lock only while none is set: the entry
    as it is now when this call set it, None when another answer came first (a release happens once). A release
    stays `pending` until the post is handed to the agent. `no` (anchor, home, the record's number): the "No" for
    that person and home, in the same write. `still`, asked under the lock: whether the answer is still the one to
    write (a newer one took its place meanwhile: nothing is written). It counts only for an ask this process sent,
    whose card shows the post as the entry keeps it (`Slots.showed`). Busy when the lock is not free: tried
    again."""
    out: list[Held] = []
    at = int(time.time() if now is None else now)

    def take(s: _State) -> None:
        if still is not None and not still():
            return
        h = s.held.get(entry)
        if h is None or not _answers(h := _as_asked(h), ask):
            return
        s.held[entry] = replace(h, answer=got, pending=got in RELEASED)
        if no is not None:
            s.nos[foreignhold._no_key(no[0], no[1])] = (at, max(1, int(no[2])))
        out.append(s.held[entry])
    foreignhold._change(take, now, local=True, strict=True)
    if out:
        foreignslot.slots.settled(entry, ask)
    return out[0] if out else None


def _answers(h: Held, ask: str) -> bool:
    """An answer to `ask` may count: it is the entry's open ask, this process sent it, and its card shows the post
    as the entry keeps it. Only the process that asked knows the text on the card."""
    return h.waits_for(ask) and foreignslot.slots.showed(h.key, ask, (h.digest, h.edit_at))


def uncounted(entry: str, ask: str) -> str:
    """Why an answer to `ask` set nothing (`answer_once`), as the store reads now: for the log alone."""
    try:
        h = foreignhold.load().held.get(entry)
    except foreignhold.Busy:
        return "the store is not read"
    if h is None or (h := _as_asked(h)).ask != ask:
        return "it is not the entry's open ask"
    if h.answer:
        return ANSWERED
    return "its card shows the post in another state" if h.by == foreignentry._process else "another process sent it"


def open_asks(agent: str, now: float | None = None) -> list[Held]:
    """The server's asks open for `agent`: asked (or its slot reserved), not answered, not lapsed."""
    at = time.time() if now is None else now
    return [h for h in foreignhold.held_for(agent, now).values() if h.asking(at)]


def may_ask(agent: str, anchor: str, home: str, now: float | None = None) -> bool:
    """One ask per person, home and agent, at most ASKS_MAX open per agent (ADR-045 point 4)."""
    open_now = open_asks(agent, now)
    return len(open_now) < ASKS_MAX and not any(h.anchor == anchor and h.home == home for h in open_now)
