"""The asks this process sent for held foreign requests (RT-6.63 steps 6 and 7), in memory alone: which slot each was
sent for, what its card shows, and whether its write is still owed. An entry in the store says only that a slot is
taken and by which process (foreignentry.RESERVED, `Held.by`); the number of the slot tells one ask of a post from
the next one, so a late write of an ask lands only on its own slot."""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class Sent:
    """An ask that went out: `ask` its post id, `iat` the record's number on its card, `slot` the number of the slot
    it was sent for, `digest` and `edit_at` the post as its card shows it (foreignentry.as_read)."""

    ask: str
    iat: int
    slot: int
    digest: str = ""
    edit_at: int = 0


class Slots:
    """Per entry (foreignentry.key) this process's newest slot and the ask sent for it."""

    def __init__(self) -> None:
        self._numbers = itertools.count(1)
        self._lock = threading.Lock()  # the loop and the store's threads both come here
        self._slot: dict[str, int] = {}
        self._sent: dict[str, Sent] = {}       # the newest ask that went out for its slot
        self._unwritten: dict[str, Sent] = {}  # one whose write did not land yet
        self._replaced: dict[str, list[str]] = {}  # asks closed to ask anew, their note owed until the new one is out
        self._noted: set[str] = set()  # every ask that was ever among them: one note each

    def take(self, entry: str) -> int:
        """A new slot of `entry`, taken under the store's lock (foreignopenask.reserve_ask): its number, never 0."""
        with self._lock:
            self._slot[entry] = next(self._numbers)
            return self._slot[entry]

    def number(self, entry: str) -> int:
        """The number of this process's newest slot of `entry`, 0 for none."""
        return self._slot.get(entry, 0)

    def went_out(self, entry: str, sent: Sent) -> None:
        """The ask went out and is not written yet: it counts as the entry's meanwhile, so an answer finds it, while
        its slot is the newest; one whose slot is gone changes nothing."""
        with self._lock:
            if self._slot.get(entry) == sent.slot:
                self._sent[entry] = self._unwritten[entry] = sent

    def unwritten(self, entry: str) -> Sent | None:
        """The ask sent for `entry` whose write is owed, also one whose slot is gone (it is closed then)."""
        return self._unwritten.get(entry)

    def waiting(self, entry: str) -> Sent | None:
        """The ask sent for the newest slot of `entry` whose write is owed."""
        late = self._unwritten.get(entry)
        return late if late is not None and late.slot == self._slot.get(entry) else None

    def settled(self, entry: str, ask: str) -> None:
        """The write of `ask` is owed no more; a newer ask's still is."""
        with self._lock:
            late = self._unwritten.get(entry)
            if late is not None and late.ask == ask:
                del self._unwritten[entry]

    def showed(self, entry: str, ask: str, state: tuple[str, int]) -> bool:
        """This process sent `ask` for `entry`, and its card shows the post in that very `state` (digest, edit_at)."""
        sent = self._sent.get(entry)
        return sent is not None and sent.ask == ask and (sent.digest, sent.edit_at) == state

    def replaced(self, entry: str, ask: str) -> None:
        """`ask` was closed and its post is asked about anew: its thread is told once the new ask is out, one time."""
        with self._lock:
            if ask not in self._noted:
                self._noted.add(ask)
                self._replaced.setdefault(entry, []).append(ask)

    def due_notes(self, entry: str) -> tuple[str, list[str]]:
        """The ask that is out for the newest slot of `entry` and the closed ones whose thread is told of it now,
        given to one caller alone; nothing while no newer ask is out."""
        with self._lock:
            sent, closed = self._sent.get(entry), self._replaced.get(entry, [])
            if sent is None or sent.slot != self._slot.get(entry) or sent.ask in closed:
                return "", []
            return sent.ask, self._replaced.pop(entry, [])

    def clear(self) -> None:
        with self._lock:
            self._noted.clear()
            for kept in (self._slot, self._sent, self._unwritten, self._replaced):
                kept.clear()


slots = Slots()  # the asks this process sent: their slots, what each card shows, the writes still owed
