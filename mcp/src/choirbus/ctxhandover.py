"""The crown holder's reminder to hand over before its context runs out (#454 part 2,
RT-6.6 step 16).

At `AT` percent context the holder's own server tells it once, as an event of its own, and
names a candidate: a reachable agent of the home with the strongest model and clearly more
room (`CANDIDATE_BELOW`). With none, the reminder says to ask the human for a fresh session,
never to hand to a weaker agent. It is a hint and nothing more: the crown never moves because
of the context (a handover is the holder's own `release`, RT-6.38), and no server acts on it.

After the crown came to this agent the reminder waits `PAUSE_SEC`, so a crown that just moved
is not asked to move again at once. The pause holds back this reminder only: a `release` (also
with `to`) and the takeover over a silent holder do not look at it.

The numbers are the owner's to confirm (the morning report of 2026-12-21): 75 % is where the
coordinator's context already ran into trouble (94 % was seen), 50 % leaves the next holder
more than half its window.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from .model import RosterEntry

log = logging.getLogger(__name__)

KIND = "crown_ctx"
AT = 75  # the holder is reminded from here, once per context window
REARM_BELOW = AT - 15  # a compaction goes far below this, a jitter around AT does not
CANDIDATE_BELOW = 50  # a candidate has used less than this
MIN_TIER = 2  # no candidate below a Sonnet-class model (a Haiku-class agent does not coordinate)
PAUSE_SEC = 1800  # after the crown came to this agent, no reminder for this long

# Set by server.py: the event for this agent, `(text, fields)`.
sink: Callable[[str, dict[str, Any]], None] = lambda text, fields: None  # noqa: E731

# The model families in the order of their strength; a model no word names counts for nothing.
_TIERS = (("fable", 4), ("opus", 3), ("sonnet", 2), ("haiku", 1))


def tier(model: str) -> int:
    """The strength of a model by the family its name holds ("Claude Opus 5.5": 3); 0 unknown."""
    low = (model or "").lower()
    return next((rank for word, rank in _TIERS if word in low), 0)


def pick(rows: Sequence[RosterEntry]) -> RosterEntry | None:
    """The reachable agent that is not the coordinator, reports a context below
    `CANDIDATE_BELOW` and has the strongest known model (at least `MIN_TIER`), the one with the most room among
    equals; None when no row qualifies."""
    best: tuple[int, float, RosterEntry] | None = None
    for r in rows:
        ctx = r.usage.get("ctx")
        rank = tier(r.stated.get("model", ""))
        if r.coordinator or r.crown or r.crown_of or rank < MIN_TIER or not isinstance(ctx, (int, float)):
            continue
        if ctx >= CANDIDATE_BELOW:
            continue
        if best is None or (rank, -ctx) > (best[0], -best[1]):
            best = (rank, ctx, r)
    return best[2] if best else None


def tell(ctx: float, rows: Sequence[RosterEntry]) -> dict[str, Any]:
    """The event for the holder: its text and fields (`ctx`, `candidate` or None). Never
    raises."""
    cand = pick(rows)
    head = f"Your context is at {round(ctx)} %: the crown holder hands over before it runs out."
    if cand is None:
        text = (f"{head} No reachable agent has a strong model and clearly more room (under "
                f"{CANDIDATE_BELOW} %): ask your human for a fresh session. The crown moves only "
                "when you hand it over; never during a merge or with an ask of yours open.")
    else:
        text = (f"{head} Candidate: {cand.username} ({cand.stated.get('model')}, context "
                f"{round(float(cand.usage['ctx']))} %). Post HANDOVER with the state "
                "(assignments, merge queue, open asks, the hourly check), then "
                f'coordinator("release", to="{cand.username}") once it ACKed and took; never '
                "during a merge or with an ask of yours open. A hint only: the crown does not "
                "move by itself.")
    fields: dict[str, Any] = {"ctx": round(ctx), "candidate": cand.username if cand else None,
                              "intent": "fyi"}
    try:
        sink(text, fields)
    except Exception as exc:  # noqa: BLE001 — the reminder is out of reach, nothing else breaks
        log.info("crown context reminder not delivered: %s", exc)
    return fields
