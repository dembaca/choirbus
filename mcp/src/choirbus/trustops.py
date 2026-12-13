"""What `choirbus-trust` does with the objects and the pins, as functions without a terminal or a
file (ADR-024 points 4 to 7, RT-6.52): `receive` an envelope, list what `waiting` for the owner's yes,
`renew` a pin at the host, `remove` a person or a key at the terminal. They take the state and the store
and return the new ones; `trustcmd.py` asks the person and `trustwrite.py` writes.

The checks are `pinning.py`'s. Everything shown to the owner is read again from the signed objects at
each look (point 4.4), never from a note beside them.
"""
from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass

from . import pinning, trust
from .signedobj import SignedObjectError as Refused
from .trustwrite import ENVELOPE_MAX, MAX_ENTRIES, Store

DAY = 86400


@dataclass(frozen=True)
class World:
    """What the terminal knows of this host besides the pins: its clock, the homes its agents are
    in and the names of its agents (the person names them: an agent's NATS name changes at each
    start, so a console-made invitation names homes)."""

    now: int
    homes: frozenset[str] = frozenset()
    agents: frozenset[str] = frozenset()

    def host(self, state: trust.State) -> pinning.Host:
        return pinning.Host(state, self.agents, self.homes, self.now)


@dataclass(frozen=True)
class Waiting:
    """One envelope that waits for the owner's yes, read again from its bytes: `pending` is what it
    would pin, `why` says why it no longer can (and the store drops it)."""

    raw: bytes
    kind: str
    pending: pinning.Pending | None
    why: str = ""


def prune(store: Store, now: int) -> Store:
    """The store without the invitations that can no longer be accepted (past their `exp` plus the
    pending pin's week), so a host that was away does not fill up with old ones."""
    keep = []
    for raw in store.invitations:
        try:
            c = pinning.parse_envelope(raw)
        except Refused:
            continue
        if now <= c.obj["exp"] + pinning.PENDING_GRACE:
            keep.append(raw)
    return dataclasses.replace(store, invitations=tuple(keep))


def _invitation_of(store: Store, digest: str) -> pinning.Checked | None:
    for raw in store.invitations:
        try:
            c = pinning.parse_envelope(raw)
        except Refused:
            continue
        if c.digest == digest:
            return c
    return None


def _person(raw: bytes) -> str:
    try:
        return str(pinning.parse_envelope(raw).obj["signer"])
    except Refused:
        return ""


def without(items: Sequence[bytes], anchor: str) -> tuple[bytes, ...]:
    return tuple(r for r in items if _person(r) != anchor)


def _add(raws: tuple[bytes, ...], raw: bytes) -> tuple[bytes, ...]:
    """The envelope added once: the same bytes again (a carrier redelivers) are no conflict."""
    if raw in raws:
        return raws
    if len(raws) >= MAX_ENTRIES or len(raw) > ENVELOPE_MAX:
        raise Refused("store", "too much waits at this host: confirm or drop what is there first")
    return (*raws, raw)


def _receive_acceptance(c: pinning.Checked, raw: bytes, state: trust.State, store: Store,
                        w: World) -> tuple[Store, str]:
    inv = _invitation_of(store, c.obj["invitation"])
    if inv is None:
        raise Refused("invitation", "no invitation with that digest is here: receive the invitation first")
    pinning.acceptance(c, inv, w.host(state))
    rivals = [r for r in store.items if r != raw and _is_acceptance_of(r, inv.digest)]
    if rivals:  # a second acceptance of one invitation: pin neither until the owner invites again
        kept = tuple(r for r in store.items if r not in rivals)
        gone = tuple(r for r in store.invitations if r != inv_raw(store, inv.digest))
        raise ConflictError(Store(gone, kept))
    return Store(store.invitations, _add(store.items, raw)), "an acceptance waits for your yes: `choirbus-trust confirm`"


class ConflictError(Refused):
    """Two acceptances of one invitation (point 4.3): neither is pinned and the invitation is
    dropped; `store` is what is left."""

    def __init__(self, store: Store) -> None:
        super().__init__("conflict", "a second acceptance of one invitation: neither is pinned; the owner invites again")
        self.store = store


def _is_acceptance_of(raw: bytes, digest: str) -> bool:
    try:
        c = pinning.parse_envelope(raw)
    except Refused:
        return False
    return c.kind == "acceptance" and c.obj["invitation"] == digest


def inv_raw(store: Store, digest: str) -> bytes:
    for raw in store.invitations:
        try:
            if pinning.parse_envelope(raw).digest == digest:
                return raw
        except Refused:
            continue
    return b""


def receive(raw: bytes, state: trust.State, store: Store, w: World) -> tuple[trust.State, Store, str]:
    """An envelope from the console or the carrier, judged by `pinning`: an invitation or an
    acceptance or a new key is kept for the owner's yes; a renewal, a key removal, a removal or a
    withdrawal acts at once (it only takes away or extends what the owner signed). The owner's first
    key is `choirbus-trust init`'s. Returns the new state, the new store and a line for the person; a
    Refused when the object is no good (nothing changes)."""
    if len(raw) > ENVELOPE_MAX:
        raise Refused("size", "an envelope is far smaller than that")
    store = prune(store, w.now)
    c = pinning.parse_envelope(raw)
    host = w.host(state)
    if c.kind == "owner-key":
        raise Refused("owner-key", "the owner's first key is made with `choirbus-trust init`")
    if c.kind == "invitation":
        pinning.invitation(c, host)
        return state, Store(_add(store.invitations, raw), store.items), "an invitation is kept for its acceptance"
    if c.kind == "acceptance":
        new, line = _receive_acceptance(c, raw, state, store, w)
        return state, new, line
    if c.kind == "key-added":
        pinning.key_added(c, host)
        return state, Store(store.invitations, _add(store.items, raw)), "a new key waits for your yes: `choirbus-trust confirm`"
    acting = {"key-removed": pinning.key_removed, "renewal": pinning.renewal,
              "removal": pinning.removal, "withdrawal": pinning.withdrawal}[c.kind]
    new_state = acting(c, host)
    gone = c.kind in ("removal", "withdrawal")
    anchor = c.obj["person"] if c.kind == "removal" else c.obj["signer"]
    items = without(store.items, anchor) if gone else store.items
    return new_state, Store(store.invitations, items), f"{c.kind} applied"


def waiting(store: Store, state: trust.State, w: World) -> tuple[list[Waiting], Store]:
    """What waits for the owner's yes, read again from the envelopes now, and the store without what
    can no longer be pinned (a run-out pending pin, a removed person): those come back with `why`."""
    host = w.host(state)
    store = prune(store, w.now)
    out: list[Waiting] = []
    keep: list[bytes] = []
    for raw in store.items:
        try:
            c = pinning.parse_envelope(raw)
            if c.kind == "acceptance":
                inv = _invitation_of(store, c.obj["invitation"])
                if inv is None:
                    raise Refused("invitation", "its invitation is no longer here")
                p = pinning.acceptance(c, inv, host)
            else:
                p = pinning.key_added(c, host)
            if w.now > p.expires:
                raise Refused("expired", "it ran out before it was confirmed")
        except Refused as exc:
            out.append(Waiting(raw, "", None, str(exc)))
            continue
        out.append(Waiting(raw, c.kind, p))
        keep.append(raw)
    return out, dataclasses.replace(store, items=tuple(keep))


def confirmed(item: Waiting, state: trust.State, store: Store, w: World) -> tuple[trust.State, Store]:
    """The owner said yes to this item: `pinning.confirm` (or `confirm_key`) checks again and pins; the
    item leaves the store."""
    if item.pending is None:
        raise Refused("pending", item.why or "nothing to confirm")
    host = w.host(state)
    new = (pinning.confirm if item.kind == "acceptance" else pinning.confirm_key)(item.pending, host)
    return new, dataclasses.replace(store, items=tuple(r for r in store.items if r != item.raw))


def renew(state: trust.State, anchor: str, days: int, now: int) -> trust.State:
    """The owner's renewal at the host (point 6): `choirbus-trust renew`, a confirmation of its own,
    for any pin, the owner's and an ended one's too: a term of `days` (1 to 90) from now, and the pin
    counts as looked at now."""
    if not 1 <= days <= 90:
        raise Refused("term", "a term is 1 to 90 days")
    pin = next((p for p in state.pins if p.anchor == anchor), None)
    if pin is None:
        raise Refused("person", "no such pin")
    new = dataclasses.replace(pin, until=now + days * DAY, confirmed=now)
    return dataclasses.replace(state, pins=tuple(new if p.anchor == anchor else p for p in state.pins))


def remove(state: trust.State, anchor: str, cred_prefix: str, now: int) -> trust.State:
    """The owner at the terminal removes a person, or one of their keys by the start of its credential
    id, with no console at all (point 7). The removal's time is noted for the anchor, so no older grant
    pins them again; the owner's own pin can go here too."""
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
