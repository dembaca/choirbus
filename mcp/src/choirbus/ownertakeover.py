"""An installation's first look at an owner its own memory of the owner's keys has no entry for
(#1330, ADR-024, RT-6.55 step 6): the entry it takes over instead of a first use, or why nothing
counts yet. Two sources, in this order:

- **another installation's own memory** with the record's relying party id and origin, the newest
  if several: the same console under another issuer or client id (a moved realm) keeps the keys it
  remembered; no record, no such takeover, since a host without one cannot tell a moved issuer from
  a second installation;
- **the memory every installation on a store shared before 0.131.0** (`ownerkeys.ENTRY`): this
  installation's when the record names its relying party id and origin; another's once another
  installation's own memory holds it with those (it took it over); else not clear, and nothing
  counts. That file is only read, under its own lock, never written or deleted: a host before
  0.131.0 on the same store keeps it.

A takeover copies an entry whole (first keys, removals, retired keys), so it is never a first use.
Nothing here writes a memory; `ownerkeys` stores what is taken over under its own lock.
"""
from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import keystore, ownerkeys

if TYPE_CHECKING:
    from .ownerkeys import Record


@dataclass(frozen=True)
class Taken:
    """What the first look found: `entry` to take over (with `said`, the line that reports it), or
    `why` nothing counts (`again`: a lock not taken, tried again at the next look; `held`: another
    process holds it), or neither: none of this installation's, so a first use or names."""
    entry: dict[str, Any] | None = None
    said: str = ""
    why: str | None = None
    again: bool = False
    held: bool = False


def take(name: str, owner: str, rec: Record | None) -> Taken:
    """The first look of the installation whose memory is `name` at `owner`, with record `rec`."""
    found = _sibling(name, owner, rec)
    if found is not None:
        other, entry = found
        return Taken(entry, f"the memory of this owner's keys for console {entry['origin']} is taken over "
                            f"from {other}: the same console under another issuer or client")
    return _legacy(name, owner, rec)


def _legacy(name: str, owner: str, rec: Record | None) -> Taken:
    """The owner's entry in the shared memory of hosts before 0.131.0: this installation's when the
    record names its relying party id and origin; another's once another installation's own memory
    took it over; else not clear (no record yet, or one of another console: the other installation,
    or this one's console moved)."""
    try:
        with ownerkeys._file_lock(ownerkeys.ENTRY):
            old = ownerkeys.load_memory(name=ownerkeys.ENTRY).get(owner)
    except ownerkeys.LockError as exc:
        return Taken(why=f"{exc} (the memory from before 0.131.0): nothing counts", again=True,
                     held=isinstance(exc, ownerkeys.LockHeld))
    except (keystore.KeyStoreError, ValueError, OSError) as exc:
        return Taken(why=f"the memory of the owner's keys from before 0.131.0 is refused: {exc}")
    if old is None:
        return Taken()
    if _names(rec, old):
        return Taken(copy.deepcopy(old), "the memory of this owner's keys from before 0.131.0 (owner_keys) is "
                                         "taken over for this installation")
    if _taken_elsewhere(name, owner, old):
        return Taken()
    seen = "no key list record is read yet" if rec is None else f"this installation's record names console {rec.origin}"
    return Taken(why=(
        f"the memory of the owner's keys from before 0.131.0 (the file owner_keys, shared by every installation "
        f"on this store) names console {old['origin']}, and {seen}: nothing counts until it is clear whose it is. "
        f"If it is another installation's, it counts no more here once a session of that installation has run "
        f"0.131.0 or later; meanwhile set CB_OWNER_PIN in this installation's projects only. If this "
        f"installation's console moved on purpose, delete owner_keys and {name} in the login store"))


def _names(rec: Record | None, entry: Mapping[str, Any]) -> bool:
    """Whether the record names the entry's relying party id and origin."""
    return rec is not None and (rec.rp, rec.origin) == (entry["rp_id"], entry["origin"])


def _sibling(name: str, owner: str, rec: Record | None) -> tuple[str, dict[str, Any]] | None:
    """Another installation's own entry for `owner` with the record's relying party id and origin,
    the newest if several; None without a record."""
    same = [(other, held) for other, held in _held_elsewhere(name, owner) if _names(rec, held)]
    if not same:
        return None
    other, held = max(same, key=lambda oh: (oh[1]["newest_iat"], oh[1]["newest_seq"]))
    return other, copy.deepcopy(held)


def _held_elsewhere(name: str, owner: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """Each other installation's own entry for `owner`, read without that memory's lock: a write
    replaces the file whole; an unreadable one is skipped."""
    for other in ownerkeys.memory_files():
        if other in (name, ownerkeys.ENTRY):
            continue
        try:
            held = ownerkeys.load_memory(name=other).get(owner)
        except (keystore.KeyStoreError, ValueError, OSError):
            continue
        if held is not None:
            yield other, held


def _taken_elsewhere(name: str, owner: str, old: Mapping[str, Any]) -> bool:
    """Whether another installation's own memory holds `owner` with the shared entry's relying party
    id and origin: it took the entry over, so the entry is that installation's."""
    return any((held["rp_id"], held["origin"]) == (old["rp_id"], old["origin"])
               for _, held in _held_elsewhere(name, owner))
