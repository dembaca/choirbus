"""The people's backlog after a restart (RT-6.65): a person's answer to an open ask, given while no process
of the agent ran, read back whole or not at all.

The first login of a process asks the login service to start each people consumer at the backlog's start
(`starts`): one before the oldest open ask under 24 h, or the last people position the previous process
handled, whichever is older. Its hello carries `cuts`, a new random id per login, and the login service
answers in the channel record with `cut`: that id and the channels whose start the stream no longer held.
What the consumers deliver until a delivery says nothing more is pending is held here (`Backlog.add`), all
of it, beyond the 200 events a closed inbox keeps; only once the record for this very id, the attestation and
the presences are read is it evaluated (`Backlog.due`):

- whole (the record names this login's id and not the channel, the start was no 0, the consumer caught up):
  per person and ask only the latest state counts, a withdrawn yes is no answer (`survivors`);
- not whole (a cut, no `cut` at all from an older login service, another login's id, a start of 0, nothing
  that caught up within SETTLE_SEC): every answer of it lapses, and the agent asks anew.

The crash rule: after a crash (no clean `bye`) whose last sign of life is under CRASH_SEC old, what came past
the last handled position counts as it would have today, every post and reaction; after a clean `bye`, or
later, only answers to open asks count. What is held is never handed out before the verdict; the server
judges each released event as every other, the 24 h by its delivery too (RT-6.11).

A small file per agent (`marks_path`) keeps the last handled people position per channel, the time of the
last sign of life and whether the process ended with a clean `bye`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import a2a, session_file

log = logging.getLogger(__name__)

WINDOW_SEC = 24 * 3600   # an ask older than this is answered too late (asks.APPROVAL_SEC)
CRASH_SEC = 3600.0       # after a crash the consumer would still run so long (RT-6.35 step 7)
SETTLE_SEC = 30.0        # the backlog is whole within this, or its answers lapse (10 s of it the pause)
POST, REACTION, UNREACTION, ANSWER, OTHER = "post", "reaction", "unreaction", "answer", "other"


def new_cuts_id() -> str:
    """A login's own id for the record's `cut`: 32 characters a-z0-9 (the login service takes 16 to 64)."""
    return secrets.token_hex(16)


# --- the marks file ---------------------------------------------------------------------------------

@dataclass
class Marks:
    """The last handled people position per channel, the last sign of life (epoch s) and a clean `bye`."""

    seq: dict[str, int] = field(default_factory=dict)
    at: float = 0.0
    clean: bool = True

    def fresh_crash(self, now: float) -> bool:
        """A crash whose consumer would still run today: what came past `seq` counts as today."""
        return not self.clean and 0 < now - self.at < CRASH_SEC


def marks_path(key: str) -> Path:
    return session_file.state_dir() / f"people-{key}.json"


def load_marks(path: Path) -> Marks:
    """The kept marks; a missing or broken file is a clean end with no positions."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        seq = {str(k): int(v) for k, v in raw["seq"].items() if int(v) > 0}
        return Marks(seq, float(raw["at"]), raw["clean"] is True)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return Marks()


def save_marks(path: Path, marks: Marks) -> None:
    """Written whole (a temporary file renamed); a failure is logged, the bus goes on."""
    body = json.dumps({"seq": marks.seq, "at": round(marks.at, 3), "clean": marks.clean})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log.info("backlog: the people marks were not written: %s", type(exc).__name__)


def starts(open_asks: Mapping[str, Iterable[int]], marks: Marks, now: float) -> dict[str, int]:
    """Channel -> the people position the first hello sends (`@hu.<channel>`): one before the oldest open
    ask, or the last handled position, the older; after a fresh crash the handled position alone too."""
    out: dict[str, int] = {}
    for ch, seqs in open_asks.items():
        firsts = [s - 1 for s in seqs]
        if firsts:
            out[ch] = min([*firsts, marks.seq.get(ch, firsts[0])])
    if marks.fresh_crash(now):
        for ch, seq in marks.seq.items():
            out.setdefault(ch, seq)
    return out


# --- the evaluation ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Item:
    """One held delivery: its stream sequence, the person, its kind, the ask's sequence it bears on
    (`target`: the reacted post, the reply's root, the console answer's ask; 0 none), the emoji or choice,
    whether it arrived after the backlog was in (`live`) and what the bus hands on (`payload`)."""

    seq: int
    anchor: str
    kind: str
    target: int = 0
    emoji: str = ""
    live: bool = False
    payload: Any = None

    @property
    def answer(self) -> bool:
        """An answer: a console answer, or a reaction (or its withdrawal) with an answer's emoji."""
        return self.kind == ANSWER or (self.kind in (REACTION, UNREACTION) and _answer_emoji(self.emoji))


def _answer_emoji(emoji: str) -> bool:
    return a2a.answer_of(emoji) is not None or a2a.choice_of(emoji) is not None


def survivors(items: Iterable[Item], asks: frozenset[int], processed: int, fresh: bool) -> list[Item]:
    """What a whole backlog hands on, in stream order: per person and ask its latest state (`_settled`),
    what else came past `processed` only after a fresh crash, everything `live`."""
    groups: dict[tuple[str, int], list[Item]] = {}
    out: list[Item] = []
    for i in items:
        if i.live:
            out.append(i)
        elif i.target in asks and i.kind != OTHER:
            groups.setdefault((i.anchor, i.target), []).append(i)
        elif fresh and i.seq > processed:
            out.append(i)
    for group in groups.values():
        out.extend(_settled(group, processed))
    return sorted(out, key=lambda i: i.seq)


def lapsed(items: Iterable[Item], processed: int, fresh: bool) -> list[Item]:
    """What a backlog that is not whole hands on: no answer and nothing on an ask, the rest as `survivors`."""
    return [i for i in items if i.live or (fresh and i.seq > processed and not i.answer and i.kind != POST)]


def _standing(group: list[Item]) -> list[Item]:
    """The person's events on one ask that still stand: a reaction not taken back, every answer and reply."""
    reacted: dict[str, Item] = {}
    rest: list[Item] = []
    for i in sorted(group, key=lambda i: i.seq):
        if i.kind == REACTION:
            reacted[i.emoji] = i
        elif i.kind == UNREACTION:
            reacted.pop(i.emoji, None)
        else:
            rest.append(i)
    return sorted([*reacted.values(), *rest], key=lambda i: i.seq)


def _told_back(i: Item, group: list[Item], processed: int) -> bool:
    """A withdrawal past `processed` of a reaction that was handed on before it (or before the backlog)."""
    if i.kind != UNREACTION or i.seq <= processed:
        return False
    before = [g.seq for g in group if g.kind == REACTION and g.emoji == i.emoji and g.seq < i.seq]
    return not before or max(before) <= processed


def _settled(group: list[Item], processed: int) -> list[Item]:
    """The latest answer alone, the remarks and replies that stand, and a withdrawal of what was handed on."""
    kept = _latest(_standing(group))
    told = [i for i in group if _told_back(i, group, processed)]
    return [i for i in kept if i.seq > processed] + told


def _latest(standing: list[Item]) -> list[Item]:
    """Of the answers that stand the latest alone, with every remark and reply."""
    answers = [i for i in standing if i.answer]
    return [*answers[-1:], *(i for i in standing if not i.answer)]


@dataclass
class _Channel:
    start: int
    asks: frozenset[int]
    items: list[Item] = field(default_factory=list)
    seen: set[int] = field(default_factory=set)
    whole: bool = False   # a delivery said nothing more was pending
    done: bool = False


class Backlog:
    """The backlog of one process (RT-6.65): the marks, the starts its first hello sends and the held items."""

    def __init__(self, path: Path, open_asks: Mapping[str, Iterable[int]], now: float | None = None) -> None:
        self.now = now if now is not None else time.time()
        self.path = path
        self.marks = load_marks(path)
        self.fresh = self.marks.fresh_crash(self.now)
        asks = {ch: frozenset(s) for ch, s in open_asks.items()}
        self._chans = {ch: _Channel(start, asks.get(ch, frozenset()))
                       for ch, start in starts(asks, self.marks, self.now).items()}
        self.cuts_id = ""  # the id of the login the record must name; "" once no hello asks any more
        self.cut: tuple[str, frozenset[str]] | None = None  # the record's `cut` as read last
        self.answered: set[tuple[str, int]] = set()
        self.settled = asyncio.Event()
        self.whole = True  # every channel's backlog was whole (`due`)
        if not self._chans:
            self.settled.set()
        self.marks.clean = False
        self.marks.at = self.now
        save_marks(path, self.marks)

    def starts(self) -> dict[str, int]:
        return {ch: c.start for ch, c in self._chans.items()}

    def next_cuts(self) -> str:
        """The id for this login's hello: a new one for every login, "" when no backlog waits."""
        self.cuts_id = new_cuts_id() if self._open() else ""
        return self.cuts_id

    def _open(self) -> list[str]:
        return [ch for ch, c in self._chans.items() if not c.done]

    def holds(self, ch: str) -> bool:
        c = self._chans.get(ch)
        return c is not None and not c.done

    def add(self, ch: str, item: Item, pending: int) -> None:
        """A delivery of the people of `ch`; one at or before the start (a start by time) is no part of it."""
        c = self._chans[ch]
        if item.seq <= c.start or item.seq in c.seen:
            return  # a start by time, or a reconnect's repeat
        c.seen.add(item.seq)
        if c.whole:
            item = Item(item.seq, item.anchor, item.kind, item.target, item.emoji, True, item.payload)
        c.items.append(item)
        c.whole = c.whole or pending == 0

    def due(self, now: float, ready: bool) -> list[tuple[str, list[Item], list[Item]]]:
        """The channels to hand on now: (channel, what goes on, what is dropped). Before SETTLE_SEC only
        those whose verdict is sure; at it every one, the unsure ones lapsed."""
        late = now - self.now >= SETTLE_SEC
        out = []
        for ch in self._open():
            whole = ready and self._whole(ch)
            if whole or late:
                out.append((ch, *self._verdict(ch, whole)))
        return out

    def _whole(self, ch: str) -> bool:
        """Caught up from a start the login service took (a 0 it ignores), and the record of this very
        login says the stream still held it."""
        c = self._chans[ch]
        return c.whole and c.start > 0 and self._not_cut(ch)

    def _not_cut(self, ch: str) -> bool:
        if self.cut is None or not self.cuts_id:
            return False
        of, channels = self.cut
        return of == self.cuts_id and ch not in channels

    def _verdict(self, ch: str, whole: bool) -> tuple[list[Item], list[Item]]:
        c = self._chans[ch]
        processed = self.marks.seq.get(ch, 0)
        keep = survivors(c.items, c.asks, processed, self.fresh) if whole else lapsed(c.items, processed, self.fresh)
        self._note(ch, keep, whole)
        ids = {id(i) for i in keep}
        dropped = [i for i in c.items if id(i) not in ids]
        c.items, c.done = [], True
        self.whole = self.whole and whole
        return keep, dropped

    def _note(self, ch: str, keep: list[Item], whole: bool) -> None:
        """The asks a whole backlog answered (`take_answered`); a lapse is logged."""
        if whole:
            self.answered |= {(ch, i.target) for i in keep if i.answer and i.kind != UNREACTION}
        else:
            log.info("backlog: the answers read back in %s lapse: the backlog is not known to be whole", ch)

    def finish(self) -> None:
        """Called once the channels `due` named were handed on."""
        if not self._open():
            self.cuts_id = ""
            self.settled.set()

    def take_answered(self, ch: str, seq: int) -> bool:
        """Whether the whole backlog held an answer to that ask (once: a second call says no)."""
        if (ch, seq) in self.answered:
            self.answered.discard((ch, seq))
            return True
        return False

    def handled(self, ch: str, seq: int) -> None:
        """A person's event of `ch` was handled: the mark follows it."""
        if seq > self.marks.seq.get(ch, 0):
            self.marks.seq[ch] = seq
            self.alive()

    def alive(self, now: float | None = None) -> None:
        self.marks.at = now if now is not None else time.time()
        save_marks(self.path, self.marks)

    def bye(self) -> None:
        """A clean end: the next process counts only answers to open asks."""
        self.marks.clean = True
        self.alive()
