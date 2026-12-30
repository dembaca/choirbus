"""The hand-over in the store (RT-6.63 step 7): only the call that takes an entry under the lock acts."""
from __future__ import annotations

from dataclasses import replace

from . import foreignentry, foreignhold
from .foreignentry import Held
from .foreignform import _State


def new_session(agent: str) -> None:
    """A new session of `agent` in this process (session_end, then a join): what the earlier one handed over and
    its agent did not collect is handed over again."""
    prefix = foreignentry.key(agent, "")
    for done in (foreignentry._handed, foreignentry._settled):
        done.difference_update({k for k in done if k.startswith(prefix)})


# --- the hand-over: only the call that takes an entry under the lock acts ---------------------------------------

def take(entry: str, digest_now: str) -> Held | None:
    """A released post handed to the agent: its entry, still `pending` and unchanged (`digest_now` its digest as
    read now), taken under the entry's lock by this process once (`_handed`); None when this process handed it
    over already, it changed, or is no release (RT-6.63 step 7: "Once" delivers once, whichever path comes first).
    The entry stays `pending` until the agent collected the post (`collected`): a new process before that hands it
    over again. Busy where the store was not read under its lock."""
    out: list[Held] = []

    def claim(s: _State) -> None:
        h = s.held.get(entry)
        if out or h is None:
            return
        if _takeable_here(h, digest_now):
            foreignentry._handed.add(entry)
            out.append(h)
    try:
        foreignhold._change(claim, local=True, strict=True)
    except foreignhold.Busy:
        if out:
            foreignentry._handed.discard(entry)
        raise
    return out[0] if out else None


def _takeable_here(h: Held, digest_now: str) -> bool:
    return h.takeable(digest_now) and h.key not in foreignentry._handed


def not_handed(entry: str) -> None:
    """What `take` gave out reached no agent: the session ended meanwhile, and the next one hands it over, or its way to
    the queue broke off. Or its answer is void since the post changed: the next answer releases the post as it is then (`Gate.ask_anew`)."""
    foreignentry._handed.discard(entry)


def handed_here(entry: str) -> bool:
    """This process handed the released post to its agent already (`take`)."""
    return entry in foreignentry._handed


def collected(entry: str, digest_now: str = "") -> None:
    """The agent collected the post this process handed over: a released one's entry is no longer `pending`, one
    handed on the inbox's way (`out`) goes. `digest_now`, the digest of what it collected: an older text ends nothing
    for the one released since (an edit)."""
    def done(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and h.out:
            del s.held[entry]
        elif h is not None and h.pending and (not digest_now or h.takeable(digest_now)):
            s.held[entry] = replace(h, pending=False)
    foreignhold._change(done, local=True, strict=True)


def settle(entry: str, *, later: bool) -> bool:
    """The entry marked `out` under the lock while it is still what the caller judged: not judged yet (`later`),
    or held and not answered; True for the one call that marked it, which then hands the post on. It goes once the
    agent collected the post (`collected`); a new process before that hands it on again."""
    got: list[bool] = []

    def pop(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and h.waits_as(later):
            s.held[entry] = replace(h, out=True, later=False, ask="", wants_ask=False)
            got.append(True)
    foreignhold._change(pop, local=True, strict=True)
    return bool(got)


def settled_here(entry: str) -> bool:
    """The post of an entry marked `out` is in this process's agent's queue (`queued`): never handed on again here,
    never judged again from a timer."""
    return entry in foreignentry._settled


def queued(entry: str) -> None:
    """The post of an entry marked `out` was put in the agent's queue by this process; only then, so a cancel
    before leaves it to the sweep (foreignsweep.hand_on_again)."""
    foreignentry._settled.add(entry)


def out_for(agent: str, now: float | None = None) -> list[Held]:
    """The entries handed on for `agent` and not collected yet (`out`)."""
    return [h for h in foreignhold.load(now).held.values() if h.agent == agent and h.out]
