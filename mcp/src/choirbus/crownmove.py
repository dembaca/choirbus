"""Every move of the crown that is no handover is told (ADR-007 amendment 2 points 2 and 3,
#539; RT-6.6 steps 4 and 11, RT-6.38 steps 4, 5 and 12).

This server's own record of the crown's moves in its home, kept from its own view only: the
claims over NATS (RT-6.38), the statuses in a Mattermost home (RT-6.6). Never from a post: any
agent of the home can write a post with the `crown_moved` props, and no server acts on one or
on its `from`/`to` (told, never believed). lease.py feeds it what its view shows and posts the
line; the server (server.py) sets `sink`, which hands the agent its event through the inbox
like the server's other own events.

- `gained`: this agent became holder. By its own `take` (or a handover naming it, which needs
  that take) it is no move; otherwise the holder seen before is the one it moved from, kept
  for `release` without `to` (point 3: the hand-back), until this agent loses the crown.
- `lost`: the view names another holder after this agent held it. Not told when this agent
  gave the crown up itself (`left`: a `release`, a step aside for a handover); a self-yield
  of its server (not reachable, a missing receipt) is a move; the 23 h claim renewal is none
  (it keeps its place since 0.131.0). The
  agent it moved to is kept: a hand-back recorded by that agent's release is taken (a take
  over NATS, the take of RT-6.6 step 4 on Mattermost), once.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import a2a
from .model import Mark

log = logging.getLogger(__name__)

# Why the crown moved, as the new holder's or the old holder's own view shows it (RT-6.6
# step 11, RT-6.38 step 5): its holder's status or presence ran out (lapsed), it showed no
# sign (silent; on Mattermost also a takeover over a missing receipt), it was 💤 idle (idle),
# it gave it up while reachable (yielded: a release that named nobody, a self-yield over a
# missing receipt as the old holder sees it), or the claims moved it (claim order: the 23 h
# renewal or a re-claim the new holder's view cannot tell from it).
WHYS = ("lapsed", "silent", "idle", "yielded", "claim order")


@dataclass(frozen=True)
class Agent:
    """key: the NATS name over NATS, the bot's user id on Mattermost; name: as the line shows
    it (the NATS name, the bot's username), never a mention."""

    key: str
    name: str


_seen: Agent | None = None  # the holder this server saw last (itself included)
_left = False  # this agent gave the crown up itself since it last held it
_came_from: Agent | None = None  # who held it before this agent got it by a move
_went_to: Agent | None = None  # whom it moved to from this agent (a move, not its own release)
_gained_at: float | None = None  # when (time.monotonic) this agent's view first named it holder
_held_at: float | None = None  # when (time.monotonic) last named holder; None once given up

# Set by server.py: the event for this agent, `(text, fields)`; fields: kind, to_me, from, to, why.
sink: Callable[[str, dict[str, Any]], None] = lambda text, fields: None  # noqa: E731


def reset() -> None:
    """A new process's state (tests)."""
    global _seen, _left, _came_from, _went_to, _gained_at, _held_at
    _seen, _left, _came_from, _went_to, _gained_at, _held_at = None, False, None, None, None, None


def seen() -> Agent | None:
    return _seen


def saw(holder: Agent) -> None:
    """The view names `holder` (not a change this agent takes part in)."""
    global _seen
    _seen = holder


def left() -> None:
    """This agent gave the crown up itself (release, step aside): its loss is no move."""
    global _left, _held_at
    _left, _held_at = True, None


def withdrawn() -> None:
    """This agent withdraws its claim (RT-6.62 step 6): no hold of it is remembered, so no move is told for its
    leaving, and the way back to `coordinator` starts with no holder seen (a loss after it is told again)."""
    global _seen, _left, _came_from, _went_to, _gained_at, _held_at
    _seen, _left, _came_from, _went_to, _gained_at, _held_at = None, False, None, None, None, None


def gained(me: Agent, *, own: bool, fresh: bool = False) -> Agent | None:
    """This agent's view names it as holder. own: by its own take; fresh: a new hold for certain
    (a Mattermost claim), not a view read again. Returns the holder it moved from when this is a
    move to be told, None otherwise (its own take, the first holder seen, a hold that goes on: a
    mirror armed again is none; a release's claim not yet back keeps its mark)."""
    global _seen, _left, _came_from, _went_to, _gained_at, _held_at
    old, _seen = _seen, me
    if old is not None and old.key == me.key:
        if fresh:
            _left = False
        if not _left:  # given up, its claim not yet back: no hold to take back later
            _held_at = time.monotonic()
        return None
    _gained_at = _held_at = time.monotonic()
    _left, _went_to = False, None
    _came_from = None if own or old is None else old
    return _came_from


def lost(me: str, holder: Agent) -> bool:
    """The view names `holder` after this agent (`me`) held the crown: True when the move is
    to be told (not this agent's own release or step aside); the agent is kept for a hand-back."""
    global _seen, _left, _came_from, _went_to, _gained_at
    was = _seen is not None and _seen.key == me
    _seen = holder
    if not was or holder.key == me:
        return False
    _came_from, _gained_at = None, None
    told = not _left
    _left, _went_to = False, holder if told else None
    return told


def held_age() -> float:
    """Seconds since this agent's view first named it holder (monotonic); infinity while it
    does not. Read by the context reminder alone (ctxhandover.py), never by a release."""
    return time.monotonic() - _gained_at if _gained_at is not None else float("inf")


def came_from() -> Agent | None:
    """The agent that held the crown before this one got it by a move (point 3)."""
    return _came_from


def went_to() -> Agent | None:
    """The agent the crown moved to from this one, while a hand-back from it is still welcome."""
    return _went_to


def handed_back() -> None:
    """The hand-back was taken: once."""
    global _went_to
    _went_to = None


def held_within(seconds: float) -> bool:
    """This agent's view named it holder within `seconds` and it has not given the crown up
    itself since: the claims took it, whatever this server saw of where it went (#1589)."""
    return _held_at is not None and time.monotonic() - _held_at <= seconds


def line(old: Agent, new: Agent, why: str) -> str:
    """`👑 moved from <old> to <new>: <why>`: names, no mention."""
    return f"{a2a.symbol(Mark.CROWN)} moved from {old.name} to {new.name}: {why}"


def props(old: Agent, new: Agent, why: str) -> dict[str, Any]:
    return a2a.crown_moved_props(old.name, new.name, why)


def ended(me: str, why: str) -> None:
    """This agent's event: its crown ended and nobody holds one (RT-6.62 step 6, `ad-hoc`). Never raises."""
    fields: dict[str, Any] = {"to_me": False, "from": me, "to": "", "why": why, "intent": a2a.FYI}
    text = (f"Your crown ended: {why}. Nobody coordinates this home now; a person's post or a TASK naming nobody "
            "comes to one agent marked open_call, taken with ACK.")
    try:
        sink(text, fields)
    except Exception as exc:  # noqa: BLE001 — the HANDOVER is out all the same
        log.info("the crown's end not told to the agent: %s", type(exc).__name__)


def tell(*, to_me: bool, old: Agent, new: Agent, why: str) -> None:
    """This agent's event: the crown moved from `old` to `new`, to this agent (to_me) or away
    from it. Never raises."""
    fields: dict[str, Any] = {"to_me": to_me, "from": old.name, "to": new.name, "why": why}
    if to_me:
        text = (f"The crown moved to you from {old.name}: {why}. You coordinate this home now; "
                f'coordinator("release") hands it back to {old.name} while it is reachable.')
    else:
        text = (f"The crown moved from you to {new.name}: {why}. Its release hands it back to "
                'you; coordinator("take") asks for it.')
        fields["intent"] = a2a.FYI
    try:
        sink(text, fields)
    except Exception as exc:  # noqa: BLE001 — the line is out all the same
        log.info("crown move not told to the agent: %s", type(exc).__name__)
