"""What `choirbus-trust` does with the objects and the pin, as functions without a terminal or a
file (ADR-024 points 5 to 7, RT-6.52): `receive` an envelope, list what is `waiting` for the owner's
yes, `renew` the pin at the host, `remove` it or one of its keys at the terminal. They take the state
and the store and return the new ones; `trustcmd.py` asks the person and `trustwrite.py` writes.

The checks are `pinning.py`'s. Everything shown to the owner is read again from the signed objects at
each look (point 5), never from a note beside them.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from . import pinning, trust
from .signedobj import SignedObjectError as Refused
from .trustwrite import ENVELOPE_MAX, MAX_ENTRIES, Store

DAY = 86400


@dataclass(frozen=True)
class Waiting:
    """One envelope that waits for the owner's yes, read again from its bytes: `pending` is the key it
    would pin, `why` says why it no longer can (and the store drops it)."""

    raw: bytes
    kind: str
    pending: pinning.Pending | None
    why: str = ""


def _add(raws: tuple[bytes, ...], raw: bytes) -> tuple[bytes, ...]:
    """The envelope added once: the same bytes again (a carrier redelivers) are no conflict."""
    if raw in raws:
        return raws
    if len(raws) >= MAX_ENTRIES or len(raw) > ENVELOPE_MAX:
        raise Refused("store", "too much waits at this host: confirm or drop what is there first")
    return (*raws, raw)


def receive(raw: bytes, state: trust.State, store: Store, now: int) -> tuple[trust.State, Store, str]:
    """An envelope from the console or the carrier, judged by `pinning`: a new key of the owner is
    kept for their yes; a key removal acts at once (it only takes away). The owner's first key is
    `choirbus-trust init`'s. An object of any other kind (those that invited other persons, to
    0.122.0) does not parse and is refused. Returns the new state, the new store and a line for the
    person; a Refused when the object is no good (nothing changes)."""
    if len(raw) > ENVELOPE_MAX:
        raise Refused("size", "an envelope is far smaller than that")
    c = pinning.parse_envelope(raw)
    host = pinning.Host(state, now)
    if c.kind == "owner-key":
        raise Refused("owner-key", "the owner's first key is made with `choirbus-trust init`")
    if c.kind == "follow":
        raise Refused("follow", "a follow record pins nothing: this host's servers read it from the bus themselves")
    if c.kind == "key-added":
        pinning.key_added(c, host)
        return state, Store(_add(store.items, raw)), "a new key waits for your yes: `choirbus-trust confirm`"
    return pinning.key_removed(c, host), store, f"{c.kind} applied"


def waiting(store: Store, state: trust.State, now: int) -> tuple[list[Waiting], Store]:
    """What waits for the owner's yes, read again from the envelopes now, and the store without what
    can no longer be pinned (a run-out key, one older than a removal, an acceptance a form 1 store
    still held): those come back with `why`."""
    host = pinning.Host(state, now)
    out: list[Waiting] = []
    keep: list[bytes] = []
    for raw in store.items:
        try:
            c = pinning.parse_envelope(raw)
            p = pinning.key_added(c, host)
            if now > p.expires:
                raise Refused("expired", "it ran out before it was confirmed")
        except Refused as exc:
            out.append(Waiting(raw, "", None, str(exc)))
            continue
        out.append(Waiting(raw, c.kind, p))
        keep.append(raw)
    return out, Store(tuple(keep))


def confirmed(item: Waiting, state: trust.State, store: Store, now: int) -> tuple[trust.State, Store]:
    """The owner said yes to this key: `pinning.confirm_key` checks again and pins; the item leaves
    the store."""
    if item.pending is None:
        raise Refused("pending", item.why or "nothing to confirm")
    new = pinning.confirm_key(item.pending, pinning.Host(state, now))
    return new, Store(tuple(r for r in store.items if r != item.raw))


def renew(state: trust.State, anchor: str, days: int, now: int) -> trust.State:
    """The owner's renewal at the host (point 6): `choirbus-trust renew`, a confirmation of its own,
    also of an ended pin: a term of `days` (1 to 90) from now, and the pin counts as looked at now."""
    if not 1 <= days <= 90:
        raise Refused("term", "a term is 1 to 90 days")
    pin = next((p for p in state.pins if p.anchor == anchor), None)
    if pin is None:
        raise Refused("person", "no such pin")
    new = dataclasses.replace(pin, until=now + days * DAY, confirmed=now)
    return dataclasses.replace(state, pins=tuple(new if p.anchor == anchor else p for p in state.pins))


def remove(state: trust.State, anchor: str, cred_prefix: str, now: int) -> trust.State:
    """The owner at the terminal removes their pin, or one of its keys by the start of its credential
    id, with no console at all (point 7). The removal's time is noted for the anchor, so no older
    `key-added` pins a key again."""
    pin = next((p for p in state.pins if p.anchor == anchor), None)
    if pin is None:
        raise Refused("person", "no such pin")
    pins = tuple(p for p in state.pins if p.anchor != anchor)
    if cred_prefix:
        hits = [k for k in pin.keys if k["cred"].startswith(cred_prefix)]
        if len(hits) != 1:
            raise Refused("target", "the key id names no key or more than one")
        rest = tuple(k for k in pin.keys if k is not hits[0])
        if rest:
            pins = tuple(dataclasses.replace(p, keys=rest) if p.anchor == anchor else p for p in state.pins)
    removed = pinning.noted(state.removed, anchor, now, now)
    return dataclasses.replace(state, pins=pins, removed=removed)
