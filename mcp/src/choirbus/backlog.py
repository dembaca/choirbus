"""The people's backlog after a restart (RT-6.65): a person's answer to an open ask, given while no process
of the agent ran, read back whole or not at all.

The first login of a process asks the login service to start each people consumer at the backlog's start
(`starts`): one before the oldest open ask under 24 h, or the durable people position the previous process
left, whichever is older; that position alone where no ask is open, after a clean `bye` too. Its hello carries `cuts`, a new random id per login, and the login service
answers in the channel record with `cut`: that id and the channels whose start the stream no longer held.
What the consumers deliver until a delivery says nothing more is pending is held here (`Backlog.add`), all
of it, beyond the 200 events a closed inbox keeps; only once the record for this very id, the attestation and
the presences are read is it evaluated (`Backlog.due`):

- whole (the record names this login's id and not the channel, the start was no 0, the consumer's numbers
  after each login went on by one from 1, the consumer caught up):
  per person and ask only the latest state counts, a withdrawn yes is no answer (`survivors`);
- not whole (a cut, no `cut` at all from an older login service, another login's id, a start of 0, a gap
  in the numbers, nothing that caught up within SETTLE_SEC): every answer of it lapses, and the agent asks anew.
  Where it is certain that events are missing (`Backlog.gap`), the answers the agent had before end too.

The crash rule: after a crash (no clean `bye`) whose last sign of life is under CRASH_SEC old, what came past
the durable position counts as it would have today, every post and reaction; after a clean `bye`, or
later, only answers to open asks count, and a post on no open ask goes on marked as one from while no process ran
(`Backlog.off`, #1645): the port keeps of those what is for the agent (comeback), each `stale`: the agent asks
the person first. A post that counts as today is marked too (TODAY): it goes on whatever its kind, but the port
judges it as the others, so it is no instruction after the process's crash either. What the server stored after the process's first login began (up to
SKEW_SEC before it only past the handled position) is live and goes on whatever the verdict, on an open ask by the latest state per person, but an answer
that is not sure to be the last word (`_doubtful`); SETTLE_SEC runs from the last login that succeeded. What is held is never
handed out before the verdict, and a verdict goes on in stream order; the server judges each released event as
every other, the 24 h by its delivery too (RT-6.11).

A small file per agent (`marks_path`) keeps the durable people position per channel (`Backlog.handled`), the
time of the last sign of life and whether the process ended with a clean `bye`. It is not the bus's in-process
cursor: it moves once an event reached the agent (`Pin`: the inbox handed it over) or its verdict dropped it, and
never past one still on its way, queued or held back, the foreign gate's included (RT-6.63) until its ask is
answered. Beside it per channel: the events past it already handed over or dropped (`done`, at most DONE_CAP, the
next process skips them), the first sequence past it that counts as today after a crash (`today`) and the server
time of the newest event it handled (`stamp`: a delivery at or below the position stored later is a `BUS` made
anew). The next process's first hello sends it, after a clean `bye` too, so the consumer starts after it; what
comes back goes through the evaluation above. The file also names the people's posts handed over to the agent
(`told`: post id -> the time of the hand-over, for TOLD_SEC and at most TOLD_CAP), whichever path brought them, the
people's consumer or the bridge's history: no later process hands one of them over again (#1645).

Where the file holds no position for a channel, the first post of it the process hands over gives one (`Backlog.begin`:
an agent's, its own HELLO included), so a session no person wrote to yet has a start to name at its next login. A
leave (`/choirbus:leave`, RT-6.59) counts as a process's end: the port forgets the marks its first start found, and
the start a `/choirbus:join` makes reads the file as the leave left it (`nats_port.NatsPort._off_the_bus`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

from . import a2a, session_file
from .model import Answer

log = logging.getLogger(__name__)

WINDOW_SEC = 24 * 3600   # an ask older than this is answered too late (asks.APPROVAL_SEC)
CRASH_SEC = 3600.0       # after a crash the consumer would still run so long (RT-6.35 step 7)
CLOCK_BACK_SEC = 60.0    # a crash whose last sign of life lies up to this far ahead is fresh still: a clock set back
SETTLE_SEC = 30.0        # the backlog is whole within this, or its answers lapse (15 s of it the pause)
NAME_LATE_SEC = 30.0     # a wait for the session's name is logged and named in bus_info from then on
SKEW_SEC = 5.0           # stored up to this long before the login is new still: a local clock ahead delivers
DONE_CAP = 256           # the events past the durable position the file names as handled; past it the position moves
TOLD_SEC = 14 * 86400.0  # a person's post handed over is named so long (`Marks.told`): the stream's and the history's 14 days
TOLD_CAP = 1024          # and at most so many of them, the newest
AHEAD_CAP = 256          # and so many of the agents' (`Marks.ahead`), which push out no person's: past it one comes twice
# A post that is not live, on no open ask (`Backlog.off`): from while no process ran, of a whole backlog (OFF) or
# of one that is not (CUT); or one that counts as today after a crash (TODAY). The port judges each (comeback). And a
# reply on an open ask of a backlog that is not whole (REPLY): it goes on, `stale`.
OFF, CUT, TODAY, REPLY = "off", "cut", "today", "reply"
NEVER = 1 << 62          # no sequence: nothing past the position counts as today
POST, REACTION, UNREACTION, ANSWER, OTHER = "post", "reaction", "unreaction", "answer", "other"
UNREAD = "unread"  # an entry that cannot be read: in doubt an earlier yes of its person lapses (`Backlog._in_doubt`)


def new_cuts_id() -> str:
    """A login's own id for the record's `cut`: 32 characters a-z0-9 (the login service takes 16 to 64)."""
    return secrets.token_hex(16)


class AsksKnown(asyncio.Event):
    """Set once the session has its name and can read its asks (RT-6.65 step 4). A start tried again keeps it, so a
    wait counts from its first one: after NAME_LATE_SEC one log line and bus_info (`late`) say so."""

    _since, _said = 0.0, False

    async def wait(self) -> Literal[True]:
        if not self.is_set():
            self._since = self._since or time.time()
            with contextlib.suppress(TimeoutError):
                return await asyncio.wait_for(super().wait(), self._since + NAME_LATE_SEC - time.time())
            if not self._said:
                self._said = True
                log.warning("backlog: what people write to this session waits: it has no name yet")
        return await super().wait()

    def late(self) -> float:
        """Since when it waits (epoch s), once that is NAME_LATE_SEC ago; else 0."""
        waits = self._since > 0 and not self.is_set() and time.time() - self._since >= NAME_LATE_SEC
        return self._since if waits else 0.0


# --- the marks file ---------------------------------------------------------------------------------

@dataclass
class Marks:
    """The durable people position per channel, the last sign of life (epoch s) and a clean `bye`. Per channel
    also: `today` the first sequence that counts as today after this process's crash (the first event it got live,
    or one past a position it moved; none for a position an earlier process left at a clean end or an old crash),
    `done` the sequences past the position already handed over or dropped, `stamp` the server time (epoch s) of
    the newest event handled there. `told`: the ids of the people's posts handed over to the agent, by whichever
    path (the people's consumer or the bridge's history), each with the time of its hand-over (epoch s): the next
    process hands none of them over again (RT-6.65 step 8). `ahead`: the same for an agent's post handed over
    ahead of an older one that waited (RT-6.2 step 1), where the read mark stays before both; a list of its own,
    since a direct message's id does not say whether a person wrote it."""

    seq: dict[str, int] = field(default_factory=dict)
    at: float = 0.0
    clean: bool = True
    today: dict[str, int] = field(default_factory=dict)
    done: dict[str, list[int]] = field(default_factory=dict)
    stamp: dict[str, float] = field(default_factory=dict)
    told: dict[str, int] = field(default_factory=dict)
    ahead: dict[str, int] = field(default_factory=dict)
    began: float = 0.0  # not in the file: the first login of the process that found these marks (`Backlog.live_from`)

    def fresh_crash(self, now: float) -> bool:
        """A crash whose consumer would still run today: what came past `seq` counts as today. A last sign of life
        up to CLOCK_BACK_SEC ahead of `now` counts too (a clock set back a little since)."""
        return not self.clean and -CLOCK_BACK_SEC <= now - self.at < CRASH_SEC


def marks_path(key: str) -> Path:
    return session_file.state_dir() / f"people-{key}.json"


def load_marks(path: Path) -> Marks:
    """The kept marks; a missing or broken file is a clean end with no positions. A file of before `today`
    (`carried` or none) counts as today past each position not `carried`."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        seq = {str(k): int(v) for k, v in raw["seq"].items() if int(v) > 0}
        done = {str(k): sorted({int(s) for s in v if int(s) > seq.get(str(k), 0)})
                for k, v in raw.get("done", {}).items()}
        stamp = {str(k): float(v) for k, v in raw.get("stamp", {}).items()}
        return Marks(seq, float(raw["at"]), raw["clean"] is True, _today_of(raw, seq),
                     {k: v[-DONE_CAP:] for k, v in done.items() if v}, stamp, _told_of(raw, "told"), _told_of(raw, "ahead"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return Marks()


def _today_of(raw: dict[str, Any], seq: dict[str, int]) -> dict[str, int]:
    if "today" in raw:
        return {str(k): int(v) for k, v in raw["today"].items()}
    carried = {str(c) for c in raw.get("carried", [])}
    return {ch: s + 1 for ch, s in seq.items() if ch not in carried}


def _told_of(raw: dict[str, Any], name: str) -> dict[str, int]:
    """The file's `told` or `ahead` (none in a file of before it): post id -> the time of its hand-over."""
    return {str(k): int(v) for k, v in raw.get(name, {}).items()}


def _told_kept(told: dict[str, int], now: float, cap: int) -> dict[str, int]:
    """`told` without what is older than TOLD_SEC, the newest `cap` of the rest: one that falls out may come
    twice, never not at all."""
    fresh = sorted((at, pid) for pid, at in told.items() if now - at < TOLD_SEC)
    return {pid: at for at, pid in fresh[-cap:]}


def save_marks(path: Path, marks: Marks) -> None:
    """Written whole (a temporary file renamed); a failure is logged, the bus goes on. `carried` for a host of
    before `today`: the positions past which nothing counts as today. `at` in whole ms, rounded down, so it never
    lies ahead of the time it stands for."""
    carried = sorted(ch for ch, s in marks.seq.items() if marks.today.get(ch, NEVER) > s + 1)
    body = json.dumps({"seq": marks.seq, "at": math.floor(marks.at * 1000) / 1000, "clean": marks.clean, "carried": carried,
                       "today": marks.today, "done": marks.done, "stamp": marks.stamp, "told": marks.told,
                       "ahead": marks.ahead})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log.info("backlog: the people marks were not written: %s", type(exc).__name__)


def starts(open_asks: Mapping[str, Iterable[int]], marks: Marks, now: float) -> dict[str, int]:
    """Channel -> the people position the first hello sends (`@hu.<channel>`): one before the oldest open
    ask, or the durable position, the older; the durable position alone where no ask is open, after a clean
    `bye` too, so a consumer made anew starts after it. `now` is unused: the crash rule judges what comes back
    (`Backlog._processed`), not where it starts."""
    del now
    out = {ch: s for ch, seqs in open_asks.items() if (s := _first_start(seqs, marks.seq.get(ch))) is not None}
    out.update({ch: seq for ch, seq in marks.seq.items() if ch not in out})
    return out


def _first_start(seqs: Iterable[int], handled: int | None) -> int | None:
    """One before the oldest open ask, or the handled position, the older; None without an open ask."""
    firsts = [s - 1 for s in seqs]
    if not firsts:
        return None
    return min([*firsts, firsts[0] if handled is None else handled])


# --- the evaluation ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Item:
    """One held delivery: its stream sequence, the person, its kind, the ask's sequence it bears on
    (`target`: the reacted post, the reply's root, the console answer's ask; 0 none), the emoji or choice,
    whether it arrived after the backlog was in (`live`), what the bus hands on (`payload`), the server's
    time it was stored at (`at`, epoch s), whether it is a console answer with a signed approval's proof
    (`signed`, not yet checked) and whether the previous process handed it over or dropped it already (`done`: it
    counts for the last word, never goes on)."""

    seq: int
    anchor: str
    kind: str
    target: int = 0
    emoji: str = ""
    live: bool = False
    payload: Any = None
    at: float = 0.0
    signed: bool = False
    done: bool = False
    remark: bool = False  # a console remark (RT-6.11 step 14), a POST that no other path brings
    no: bool = False  # the no of its ask (`Backlog.is_no`), set at the verdict of a backlog that is not whole
    # Dropped, though it may be its person's last word (`_unsure`), or a reply that goes on (`_reply_in_doubt`), or a
    # withdrawal of an answer that is missing (`_takes_nothing`): where the agent holds an earlier answer, the ask lapses.
    unsure: bool = False
    # Of a withdrawal (_undone): when the unheard answer it takes back was given, and the person's latest unheard
    # one that said something else (0: none).
    unheard: tuple[float, float] = (0.0, 0.0)
    # Of an UNREAD entry that is `unsure`: the asks on which no earlier yes of its person stands any more (`_spared`).
    spared: frozenset[int] = frozenset()

    @property
    def answer(self) -> bool:
        """An answer: a console answer, or a reaction (or its withdrawal) with an answer's emoji."""
        return self.kind == ANSWER or (self.kind in (REACTION, UNREACTION) and _answer_emoji(self.emoji))


class Stuck(NamedTuple):
    """For bus_info (RT-6.65 step 4, #1749): the entry at the front failed at every tick."""

    channel: str  # "" where no entry was reached
    error: str    # the newest failure's type
    since: float  # the first failure, epoch s


class Skipped(NamedTuple):
    """For bus_info (RT-6.65 step 4): the entries of a channel whose hand-over failed at every try."""

    channel: str
    number: int
    error: str    # the newest one's type
    since: float  # the first one's first failure, epoch s


def _answer_emoji(emoji: str) -> bool:
    return a2a.answer_of(emoji) is not None or a2a.choice_of(emoji) is not None


def survivors(items: list[Item], asks: frozenset[int], processed: int, today: int) -> list[Item]:
    """What a whole backlog hands on, in stream order: per person and ask its latest state (`_settled`), a
    `live` event on an open ask included, what else came at `today` or later (a fresh crash; NEVER: none) but a
    verdict or other event of no answer (`OTHER`), every other `live` one, and a post on no open ask from while
    no process ran (`_while_off`, #1645: the port keeps of them what is for the agent)."""
    on_ask = [i for i in items if i.target in asks and i.kind != OTHER]
    out = [i for i in _others(items, on_ask) if _goes_on(i, today) or _while_off(i, processed)]
    for group in _groups(on_ask):
        out.extend(_settled(group, processed))
    return sorted(out, key=lambda i: i.seq)


def _groups(items: Iterable[Item]) -> list[list[Item]]:
    """`items` by person and ask."""
    groups: dict[tuple[str, int], list[Item]] = {}
    for i in items:
        groups.setdefault((i.anchor, i.target), []).append(i)
    return list(groups.values())


def _answers_by_ask(items: list[Item]) -> list[list[Item]]:
    """The answers among `items`, by person and ask (`_groups`)."""
    return _groups(i for i in items if i.answer)


def _new_read_back(i: Item, processed: int) -> bool:
    """An event past `processed` that was read back and is not `done`."""
    return i.seq > processed and not (i.live or i.done)


def _last_noes(items: list[Item], processed: int) -> list[Item]:
    """Of a backlog that is not whole the noes read back that are their person's last word on the ask that stands, as in
    one that is whole (`_latest`)."""
    last = [i for group in _answers_by_ask(items) for i in _latest(_standing(group))]
    return [i for i in last if i.no and _new_read_back(i, processed)]


def _ending(items: list[Item], processed: int) -> list[Item]:
    """Of a backlog that is not whole the noes and the withdrawals read back (a live one goes on anyway), each a
    withdrawal as in one that is whole (`_told_back`, `_undone`): either may end an answer the agent holds."""
    out: list[Item] = []
    for group in _answers_by_ask(items):
        out += [i for i in group if _told_back(i, group, processed) or (i.kind != UNREACTION and _ends(i))]
        out += _undone(group, processed)
    return [i for i in out if _new_read_back(i, processed)]


def _goes_on(i: Item, today: int) -> bool:
    """An event on no open ask goes on when it is `live`, or at `today` or later unless it is an `OTHER`."""
    return not i.done and (i.live or (i.seq >= today and i.kind != OTHER))


def _while_off(i: Item, processed: int) -> bool:
    """A person's post past the previous process's position that is not live: written while no process ran, or
    never handed over by the one before (#1645); never one that process handed over or dropped past a held
    event (`done`), in a whole backlog and in one that is not."""
    return i.kind == POST and not i.live and not i.done and i.seq > processed


def _how_off(i: Item, asks: frozenset[int], today: int) -> str:
    """How a kept event goes on where the port must judge it first (`Backlog.off`): a post that is not live, on
    no open ask. TODAY where it counts as today (a fresh crash: at `today` or later), else OFF; "" for every
    other event."""
    if i.kind != POST or i.live:
        return ""
    if i.target in asks:
        return ""
    return TODAY if i.seq >= today else OFF


def lapsed(items: Iterable[Item], today: int) -> list[Item]:
    """What a backlog that is not whole hands on: no answer and no `OTHER`, the rest as `survivors`; the posts from
    while no process ran are not in it (`Backlog._lapsed`)."""
    return [i for i in items
            if not i.done and (i.live or (i.seq >= today and not i.answer and i.kind not in (POST, OTHER)))]


def _standing(group: list[Item]) -> list[Item]:
    """The person's events on one ask that still stand: a reaction not taken back (of an answer's emoji every one
    since its last withdrawal, so a repeat handed over keeps the one still waiting; of a remark the newest), every
    answer and reply."""
    reacted: dict[str, list[Item]] = {}
    rest: list[Item] = []
    for i in sorted(group, key=lambda i: i.seq):
        if i.kind == REACTION:
            reacted[i.emoji] = [*(reacted.get(i.emoji, []) if i.answer else []), i]
        elif i.kind == UNREACTION:
            reacted.pop(i.emoji, None)
        else:
            rest.append(i)
    return sorted([*(i for r in reacted.values() for i in r), *rest], key=lambda i: i.seq)


def _told_back(i: Item, group: list[Item], processed: int) -> bool:
    """A withdrawal past `processed`, not `done`, of a reaction that was handed on before it: one of the reactions
    it takes back (`_taken_back`) is `done` or at most `processed`, or it takes back none (before the backlog)."""
    if i.kind != UNREACTION or i.done:
        return False
    if i.seq <= processed:
        return False
    taken = _taken_back(i, group)
    return not taken or any(g.done or g.seq <= processed for g in taken)


def _taken_back(i: Item, group: list[Item]) -> list[Item]:
    """The reactions of `i`'s emoji a withdrawal at `i` takes back: every one since the withdrawal before it
    (`_standing`)."""
    same = [g for g in group if g.emoji == i.emoji and g.seq < i.seq and g.kind in (REACTION, UNREACTION)]
    since = max((g.seq for g in same if g.kind == UNREACTION), default=0)
    return [g for g in same if g.seq > since]


def _takes_nothing(i: Item, items: list[Item], processed: int) -> bool:
    """A withdrawal of an answer that is not among the `items` of a backlog that is not whole: the answer may never have
    arrived, and would have ended the one before it (`NatsPort._ended_unheard`)."""
    if i.kind != UNREACTION or not i.answer or i.seq <= processed:
        return False
    return not _taken_back(i, [g for g in items if (g.anchor, g.target) == (i.anchor, i.target)])


def _backs_marked(keep: list[Item], items: list[Item], processed: int) -> list[Item]:
    """`keep`, each withdrawal marked `unsure` that finds nothing to take back."""
    return [replace(i, unsure=True) if _takes_nothing(i, items, processed) else i for i in keep]


def _settled(group: list[Item], processed: int) -> list[Item]:
    """The latest answer alone, the remarks and replies that stand, a withdrawal of what was handed on, and one of
    an answer nobody heard where the person gave none since (_undone); nothing `done`."""
    kept = _latest(_standing(group))
    told = [i for i in group if _told_back(i, group, processed)]
    return [i for i in kept if i.seq > processed and not i.done] + told + _undone(group, processed)


def _undone(group: list[Item], processed: int) -> list[Item]:
    """The withdrawal of an answer the agent has not heard, where the person gave none since (RT-6.11 step 3): the
    answer before it ended with the one taken back and does not count again. It goes on alone, with the times of
    the answers never handed on (`unheard`); what it ends the inbox decides (`takenback.stands`)."""
    answers = sorted((i for i in group if i.answer), key=lambda i: i.seq)
    if not answers or answers[-1].kind != UNREACTION:
        return []
    back, taken = answers[-1], _taken_back(answers[-1], answers)
    if not taken or any(i.done or i.seq <= processed for i in (*taken, back)):
        return []
    other = max((i.at for i in answers if _unheard_other(i, taken[-1], processed)), default=0.0)
    return [replace(back, unheard=(taken[-1].at, other))]


def _unheard_other(i: Item, taken: Item, processed: int) -> bool:
    """Whether `i` is an answer no process handed on that says something else than `taken`."""
    return i.kind != UNREACTION and i.seq > processed and not i.done and _word(i) != _word(taken)


def _latest(standing: list[Item]) -> list[Item]:
    """Of the answers that stand the last word (`_last_word`), with every remark and reply."""
    answers = [i for i in standing if i.answer]
    return [*_last_word(answers), *(i for i in standing if not i.answer)]


def _word(i: Item) -> tuple[Any, Any]:
    return a2a.answer_of(i.emoji), a2a.choice_of(i.emoji)


def _same_run(answers: list[Item]) -> list[Item]:
    """The latest answer that stands and, newest first, those before it that say the same, up to the first other
    word that stands (a withdrawn one is no longer among `answers`)."""
    if not answers:
        return []
    last = answers[-1]
    run = [last]
    for i in reversed(answers[:-1]):
        if _word(i) != _word(last):
            break
        run.append(i)
    return run


def _last_word(answers: list[Item]) -> list[Item]:
    """The latest answer, but never one `done` (handed over by the previous process): where it is, the newest one
    of the same word before it, with no other word that stands between, goes on in its place; none where there is
    none, so a no handed over after a yes keeps the yes from coming back. Where the one that goes on is unsigned,
    the newest signed console answer of that run before it goes on too, first, so a host with pinned keys still gets
    its proof (RT-6.65 step 4)."""
    waiting = [i for i in _same_run(answers) if not i.done]
    if not waiting:
        return []
    word = waiting[0]
    signed = [] if word.signed else [i for i in waiting[1:] if i.signed][:1]
    return [*signed, word]


def _others(items: list[Item], keep: list[Item]) -> list[Item]:
    seqs = {i.seq for i in keep}
    return [i for i in items if i.seq not in seqs]


def _read_back(c: _Channel, i: Item) -> Item:
    """`i`, but a reply from before a lost connection (`broke`) as one read back."""
    return replace(i, live=False) if i.kind == POST and i.target and i.seq in c.broke else i


def _survives(c: _Channel, processed: int, today: int) -> list[Item]:
    """The `survivors` of a whole backlog, each noted with how it goes on (`_how_off`)."""
    keep = survivors(c.items, c.asks, processed, today)
    c.off.update({i.seq: how for i in keep if (how := _how_off(i, c.asks, today))})
    return keep


def _made_anew(c: _Channel, named: bool) -> None:
    """A login succeeded, whose hello `named` the channel's start or not (`Backlog.logged_in`)."""
    c.last, c.noted = 0, False  # its hello asked for the start again: the consumer is made anew
    c.asked = named and c.start > 0 and not c.judged
    c.missed = c.missed and (c.owed or not c.asked)


def _replies_in_doubt(c: _Channel, processed: int) -> list[Item]:
    """The replies of a backlog that is not whole that go on marked REPLY (`_reply_in_doubt`)."""
    return [replace(i, live=False, unsure=True) for i in c.items if _reply_in_doubt(c, i, processed)]


def _cut(c: _Channel, keep: list[Item], processed: int) -> list[Item]:
    """The posts of a backlog that is not whole that go on marked CUT beside `keep`."""
    return [i for i in _others(c.items, keep) if _while_off(i, processed) and (i.remark or i.target not in c.asks)]


def _doubtful(c: _Channel, i: Item) -> bool:
    """An answer of a backlog that is not whole which is not sure to be its person's last word: the connection was
    lost since it came, or its consumer has more to deliver. Never a no nor a withdrawal."""
    return i.answer and not _ends(i) and not (c.whole and i.seq not in c.broke)


def _reply_in_doubt(c: _Channel, i: Item, processed: int) -> bool:
    """A reply on an open ask of a backlog that is not whole after which its person may have written more: read back, or
    as an answer that is `_doubtful`. Never one the process before handed on, nor a console remark, which goes on
    `stale` as every one from while no process ran. A remark is never an answer. An ask lapses through it only when the
    agent does not get to read it: while it waits over 30 s, or when its handover is given up (RT-6.11 step 14)."""
    if i.kind != POST or i.remark or i.target not in c.asks:
        return False
    if i.live:
        return not i.done and not (c.whole and i.seq not in c.broke)
    return _while_off(i, processed)


def _unread(dropped: list[Item], items: list[Item], keep: list[Item], processed: int, after: int) -> list[Item]:
    """`dropped`, each entry marked `unsure` that cannot be read: a yes of its person that the agent holds lapses, but on
    the asks it has `spared` (RT-6.65 step 4). Never one the process before handed on."""
    return [replace(i, unsure=i.seq > processed and not i.done, spared=_spared(i, items, keep, after))
            if i.kind == UNREAD else i for i in dropped]


def _before_unread(c: _Channel, keep: list[Item]) -> list[Item]:
    """Of `keep` what a person said on an open ask before something of theirs that cannot be read."""
    last = {i.anchor: i.seq for i in sorted(c.items, key=lambda i: i.seq) if i.kind == UNREAD}
    return [i for i in keep if i.target in c.asks and i.seq < last.get(i.anchor, 0)]


def _spared(u: Item, items: list[Item], keep: list[Item], after: int) -> frozenset[int]:
    """The asks which the person of `u`, an entry that cannot be read, answered anew after it, or on which every answer of
    theirs from before it was taken back, where the backlog has them all: it is whole `after` a sequence (NEVER: it is
    not) and the ask is no older, as one learned of only later may be (`Backlog.knows`). A reply there stands: no
    withdrawal takes it back."""
    on = {i.seq for i in keep}
    mine = _groups(i for i in items if i.anchor == u.anchor and _says(i))
    return frozenset(group[0].target for group in mine
                     if _anew(u.seq, group, on) or (group[0].target >= after and _all_back(u.seq, group)))


def _says(i: Item) -> bool:
    """An answer, its withdrawal or a reply; no remark (RT-6.11 step 14): it is no word of its person on the ask."""
    return (i.answer or i.kind == POST) and not i.remark


def _anew(seq: int, group: list[Item], on: set[int]) -> bool:
    """An answer after `seq` that goes `on`, or that the process before handed on."""
    return any(i.answer and i.kind != UNREACTION and i.seq > seq and (i.done or i.seq in on) for i in group)


def _all_back(seq: int, group: list[Item]) -> bool:
    """There are answers before `seq`, and none of them stands."""
    before = [i for i in group if i.seq < seq or i.kind == UNREACTION]
    return any(i.kind != UNREACTION for i in before) and not _standing(before)


def _ends(g: Item) -> bool:
    """A withdrawal or a no: neither is ever `_doubtful`."""
    return g.kind == UNREACTION or g.no


def _unsure(dropped: list[Item], keep: list[Item], processed: int) -> list[Item]:
    """`dropped` of a backlog that is not whole, each answer marked that may be its person's last word: it counts not,
    and an earlier one of theirs does not hold for sure any more (RT-6.65 step 4). Never one the process before
    handed on, nor one with a later answer or no of theirs in `keep`."""
    said: dict[tuple[str, int], int] = {}
    for i in keep:
        if i.answer and i.kind != UNREACTION:
            said[i.anchor, i.target] = max(i.seq, said.get((i.anchor, i.target), 0))
    return [replace(i, unsure=i.answer and not _ends(i) and not i.done
                    and i.seq > max(processed, said.get((i.anchor, i.target), 0))) for i in dropped]


@dataclass(frozen=True)
class Kept:
    """The marks file, and the marks the process's first backlog found there (`Backlog.prior`)."""

    path: Path
    prior: Marks | None = None


def _marks_of(path: Path, prior: Marks | None, now: float) -> tuple[Marks, Marks]:
    """(the previous process's marks, this process's own, written as running). The own keep the durable
    positions, which this process reads on from, and what was done past them; past a clean end or an old crash
    nothing counts as today until this process gets an event live or moves the position (`today`), so a crash of
    its own reads back what lies before that as answers alone."""
    if prior is not None:
        return prior, replace(load_marks(path), at=now, clean=False)
    found = load_marks(path)
    today = dict(found.today) if found.fresh_crash(now) else {}
    done = {ch: list(v) for ch, v in found.done.items()}
    return found, Marks(dict(found.seq), now, False, today, done, dict(found.stamp),
                        _told_kept(found.told, now, TOLD_CAP), _told_kept(found.ahead, now, AHEAD_CAP))


def _forget_all_but(marks: Marks, named: set[str]) -> bool:
    """Drops what `marks` keep for every channel not `named`; whether there was any."""
    kept: tuple[dict[str, Any], ...] = (marks.seq, marks.today, marks.done, marks.stamp)
    gone = {ch for m in kept for ch in m if ch not in named}
    for m in kept:
        for ch in gone:
            m.pop(ch, None)
    return bool(gone)


def _without(d: dict[str, Any], ch: str) -> dict[str, Any]:
    return {k: v for k, v in d.items() if k != ch}


class _Owner(Protocol):
    def _unpin(self, p: Pin) -> None: ...


class Pin:
    """A person's event of `ch` at `seq` on its way to the agent (RT-6.65): the durable position stays before it
    while the inbox's queue (`queued`: how many events of it wait there, a held post's own and its release's share one)
    or the foreign gate (`held`, RT-6.63) keeps it. `settle` after every step lets it go once neither does: handed over,
    or dropped by a verdict."""

    __slots__ = ("_owner", "ch", "held", "queued", "seq")
    by_entry = False  # whether the foreign gate's entry stands for the event, once it is held there (latepost.Late)

    def __init__(self, owner: _Owner, ch: str, seq: int) -> None:
        self._owner, self.ch, self.seq = owner, ch, seq
        self.queued, self.held = 0, False

    def settle(self) -> None:
        if not (self.queued or self.held):
            self._owner._unpin(self)


def judging(mark: Pin | None) -> None:
    """An event judged (anew): the foreign gate holds it again only by a new verdict."""
    if mark is not None:
        mark.held = False


def keep(mark: Pin | None) -> None:
    """Not judged, and not in the queue: its place stays until the event comes again (`judging`)."""
    if mark is not None:
        mark.held = True


def let_go(mark: Pin | None) -> None:
    """A step with the event is over: its pin goes unless the queue or the gate keeps it."""
    if mark is not None:
        mark.settle()


def queued(mark: Pin | None) -> None:
    """In the inbox's queue: pinned until it is handed over (`handed`)."""
    if mark is not None:
        mark.queued += 1


def handed(mark: Pin | None) -> None:
    """Handed over to the agent: let go, unless the foreign gate still holds it."""
    if mark is not None:
        mark.queued = max(mark.queued - 1, 0)
        mark.settle()


class Retry:
    """A reaction taken anew later (`foreigngate.Gate.for_model`, the store busy): its pin is held while it waits
    (`wait`) and let go once the try anew is over, queued or dropped."""

    def __init__(self, job: Callable[[], Awaitable[Any]], mark: Pin | None) -> None:
        self.job, self.mark = job, mark

    def wait(self) -> None:
        if self.mark is not None:
            self.mark.held = True

    def drop(self) -> None:
        """Not taken anew: a newer one counts."""
        judging(self.mark)
        let_go(self.mark)

    async def __call__(self) -> None:
        try:
            await self.job()
        finally:
            let_go(self.mark)


@dataclass
class _Channel:
    start: int
    asks: frozenset[int]
    items: list[Item] = field(default_factory=list)
    seen: set[int] = field(default_factory=set)
    skip: set[int] = field(default_factory=set)  # handed over or dropped by the previous process: skipped
    handled: int = 0      # the previous process's handled position: SKEW_SEC applies only past it
    whole: bool = False   # a delivery of this connection said nothing more was pending
    broke: set[int] = field(default_factory=set)  # held as a connection was lost (`_doubtful`)
    last: int = 0         # the number of the last delivery of this login's consumer (`delivered`)
    missed: bool = False  # a consumer's numbers did not go on by one from 1: something of it is missing
    asked: bool = False   # this login's hello named the start: the login service makes the consumer anew there
    again: bool = False   # what was dropped for a new login has yet to come (`reads_again`)
    owed: bool = False    # a verdict was given while `missed` was set and no gap was certain: a later login keeps it
    noted: bool = False   # the gap of this login is dealt with (`late_gaps`)
    sure: bool = False    # its verdict was whole, and no connection was lost since: a withdrawal misses nothing
    judged: bool = False  # its verdict is out: what comes now goes on after the verdict's events (`more`)
    off: dict[int, str] = field(default_factory=dict)  # a kept post the port judges or marks -> how (`Backlog.off`)
    done: bool = False    # handed on: its deliveries go the usual way


class Backlog:
    """The backlog of one process (RT-6.65): the marks, the starts its first hello sends and the held items."""

    def __init__(self, path: Path | Kept, open_asks: Mapping[str, Iterable[int]], now: float | None = None) -> None:
        """`path` a `Kept` for a later backlog of the same process (a start tried again): what the file holds
        then is this process's own, never a crash."""
        kept = path if isinstance(path, Kept) else Kept(path)
        self.now = now if now is not None else time.time()
        self.path = kept.path
        self.prior, self.marks = _marks_of(kept.path, kept.prior, self.now)
        self.fresh = self.prior.fresh_crash(self.now)
        asks = {ch: frozenset(s) for ch, s in open_asks.items()}
        # `marks.seq`: also what an earlier start of this process placed before the session had its name
        begins = {**self.marks.seq, **starts(asks, self.prior, self.now)}
        self._chans = {ch: _Channel(start, asks.get(ch, frozenset()), skip=set(self.prior.done.get(ch, ())),
                                    handled=self.prior.seq.get(ch, 0))
                       for ch, start in begins.items()}
        # whether an answer is its ask's no (step 4): a 👎 or a keycap, by what the ask offers
        self.is_no: Callable[[str, Item], bool] = lambda _ch, i: a2a.answer_of(i.emoji) == Answer.NO
        self.cuts_id = ""  # the id of the login the record must name; "" once no hello asks any more
        self.cut: tuple[str, frozenset[str]] | None = None  # the record's `cut` as read last
        self._login_id = ""  # `cuts_id`, kept past the last verdict: a record may come after it (`late_gaps`)
        self.settled = asyncio.Event()
        self.whole = True  # every channel's backlog was whole (`due`)
        self.login_at = 0.0   # the last login that succeeded: SETTLE_SEC runs from it
        self.live_from = self.prior.began  # the first login that succeeded began: what the server took since is live
        self._attempt = 0.0
        self._began = 0.0  # this start's own first login: later than `live_from` where the start is tried again
        # the server's clock minus the host's (`NatsBus.server_clock`), None while unknown: `live_from` and
        # `_attempt` are the host's, an item's `at` the server's (RT-6.65 step 3)
        self.offset: float | None = None
        self.asks_unread = False  # the session's asks cannot be read: any post answered may be one, nothing is whole
        # whether the agent holds an answer of its person on its ask which this no or withdrawal of a channel may end,
        # or which this answer replaces
        self.agent_has: Callable[[str, Item], bool] | None = None
        self.may_count: Callable[[str], bool] | None = None  # whether a person may approve, in doubt yes (step 4)
        self._cursor: dict[str, int] = {}  # the bus's cursor per channel (`handled`)
        self._pins: dict[str, list[Pin]] = {}
        self._begun: dict[str, int] = {}  # the positions `begin` gave: they may go back (`_back`)
        if not self._chans:
            self.settled.set()
        save_marks(self.path, self.marks)

    def starts(self) -> dict[str, int]:
        return {ch: c.start for ch, c in self._chans.items()}

    def serves(self, channels: Iterable[str]) -> None:
        """The channels the session's settings name (home, guests, lobby): the marks of one they no longer name
        are deleted from the file at once, so a channel joined again later starts at new messages (RT-6.65 step 1).
        A channel only the credential leaves out is still named and keeps its position."""
        named = set(channels)
        self._chans = {ch: c for ch, c in self._chans.items() if ch in named}
        if not self._open():
            self.settled.set()
        if _forget_all_but(self.marks, named):
            log.info("backlog: the people positions of channels no longer named are deleted")
            save_marks(self.path, self.marks)

    def next_cuts(self, at: float) -> str:
        """The id for the hello of a login begun at `at`: a new one for every login, "" when no backlog waits."""
        self.lost()
        self._attempt = at
        self.cuts_id = self._login_id = new_cuts_id() if self._open() else ""
        return self.cuts_id

    def lost(self) -> None:
        """The connection is gone: no verdict until the next login (`due`), whose consumer reads all of it again.
        The backlog counts as read only once that consumer says so; what is held so far is noted (`_doubtful`)."""
        self.login_at, self.cuts_id, self._login_id = 0.0, "", ""
        for c in self._chans.values():
            c.whole = c.sure = False
            c.broke.update(i.seq for i in c.items)

    def again(self, ch: str, items: Iterable[Item]) -> None:
        """What a verdict had not handed on or dropped yet as the connection was lost: held again for the verdict after
        the next login, to which it is from before the loss (`lost`). The consumer brings it once more, a repeat;
        the rules put it in stream order."""
        if (c := self._chans.get(ch)) is None:
            return
        c.items = [*(replace(i, unsure=False, unheard=(0.0, 0.0)) for i in items), *c.items]
        c.judged = False

    def passed(self, ch: str, seq: int) -> None:
        """The event was on its way as the connection was lost, and is handed on: no later verdict has it (`again`)."""
        if (c := self._chans.get(ch)) is not None:
            c.items = [i for i in c.items if i.seq != seq]

    def logged_in(self, now: float, asked: Iterable[str] | None = None) -> None:
        """A login succeeded: SETTLE_SEC runs from now; the first one's begin divides the backlog from live. `asked`:
        the channels whose start its hello named (None: all that wait), read from there again, so what an earlier
        login's consumer missed there is no gap any more."""
        self.login_at = now
        self._began = self._began or self._attempt or now
        self.live_from = self.prior.began = self.live_from or self._began
        named = frozenset(self._waiting() if asked is None else asked)
        for ch, c in self._chans.items():
            _made_anew(c, ch in named)

    def knows(self, open_asks: Mapping[str, Iterable[int]]) -> None:
        """The session's open asks, read once it has its name: those copied to it only then count too."""
        for ch, c in self._chans.items():
            c.asks |= frozenset(open_asks.get(ch, ()))

    def delivered(self, ch: str, consumer_seq: int) -> None:
        """A delivery of the people consumer of `ch`, by its consumer sequence: the first one after a login must
        be number 1 and each one the next, else something before it is missing and the backlog
        is not whole (`_whole`)."""
        c = self._chans.get(ch)
        if c is None:
            return
        c.missed = c.missed or consumer_seq > c.last + 1
        c.last, c.again = consumer_seq, False

    def broken(self, ch: str, seq: int) -> None:
        """The connection that brought `seq` of `ch` is gone: what its person said after it may be missing (`_doubtful`)."""
        self._chans[ch].broke.add(seq)

    def reads_again(self, ch: str) -> None:
        """A delivery of `ch` is dropped, and the next login reads the channel from its start (RT-6.35 step 3a): a
        verdict before anything of it came misses that delivery."""
        if (c := self._chans.get(ch)) is not None:
            c.again = True

    def gap(self, ch: str) -> bool:
        """Whether it is certain that people's events of `ch` are missing (RT-6.65 step 4): the record of this very login
        names the channel, or it answered this login, so the service makes the consumer anew at the start, and that
        consumer's first delivery was not its number 1 or a later one not the next. Not known (no record of this login yet, a start of 0) is not
        certain."""
        c = self._chans.get(ch)
        if c is None or not c.asked or self.cut is None or self.cut[0] != self._login_id:
            return False
        return c.missed or ch in self.cut[1]

    def late_gaps(self) -> list[str]:
        """The channels whose gap is certain only now, after their verdict; each once per login."""
        out = [ch for ch in self._judged() if self.gap(ch) and not self._chans[ch].noted]
        for ch in out:
            self._chans[ch].noted, self._chans[ch].owed = True, False
        return out

    def _open(self) -> list[str]:
        return [ch for ch, c in self._chans.items() if not c.done]

    def _waiting(self) -> list[str]:
        return [ch for ch, c in self._chans.items() if not c.judged]

    def _judged(self) -> list[str]:
        return [ch for ch, c in self._chans.items() if c.judged]

    def _live(self, c: _Channel, item: Item) -> bool:
        """After the backlog was in, or new by the server's clock (`_new`; not while `offset` is unknown)."""
        return c.whole or (self.offset is not None and self._new(c, item, self.offset))

    def _relive(self, ch: str, c: _Channel) -> None:
        """At the verdict: what is new by the server's clock, now that `offset` may be known, is live."""
        if self.offset is None:
            return
        for k, i in enumerate(c.items):
            if not (i.live or i.done) and self._new(c, i, self.offset):
                c.items[k] = replace(i, live=True)
                self._got_live(ch, i.seq)

    def _new(self, c: _Channel, item: Item, offset: float = 0.0) -> bool:
        """Stored by the server once this process's first login began, or up to SKEW_SEC before it (a local
        clock ahead) and past the previous process's handled position, so what it handled never comes twice
        after a quick restart. By the server's time, so a repeat of an old event is never new; `offset` takes the
        host's begin to the server's clock (RT-6.65 step 3)."""
        since = self.live_from or self._attempt
        if since <= 0:
            return False
        since += offset
        return item.at >= since or (item.at >= since - SKEW_SEC and item.seq > c.handled)

    def _before(self, c: _Channel, item: Item) -> bool:
        """At or before the start (a start by time, a stream made anew) and not new: no part of the backlog."""
        return item.seq <= c.start and not self._new(c, item, self.offset or 0.0)

    def _skipped(self, c: _Channel, item: Item) -> bool:
        """A reconnect's repeat, done by the previous process, or at or before the start (`_before`)."""
        return item.seq in c.seen or item.seq in c.skip or self._before(c, item)

    def held(self) -> dict[str, list[Item]]:
        """What waits for its verdict, per channel."""
        return {ch: list(self._chans[ch].items) for ch in self._waiting()}

    def holds(self, ch: str) -> bool:
        c = self._chans.get(ch)
        return c is not None and not c.done

    def add(self, ch: str, item: Item, pending: int) -> None:
        """A delivery of the people of `ch`; an old one at or before the start (`_before`) is no part of it."""
        c = self._chans[ch]
        if self._was_done(c, item):
            item = replace(item, done=True)  # counts for the last word, never goes on, and the cursor passes it
        elif self._skipped(c, item):
            c.whole = c.whole or pending == 0  # a reconnect's repeat, done by the previous process, a start by time
            return
        elif self._live(c, item):
            item = replace(item, live=True)
            self._got_live(ch, item.seq)
        c.seen.add(item.seq)
        c.items.append(item)
        c.whole = c.whole or pending == 0

    def _was_done(self, c: _Channel, item: Item) -> bool:
        """Handed over or dropped by the previous process (`skip`), met for the first time and past the start."""
        return item.seq in c.skip and item.seq not in c.seen and not self._before(c, item)

    def due(self, now: float, ready: bool, stale: Iterable[str] = ()) -> list[tuple[str, list[Item], list[Item]]]:
        """The channels to hand on now: (channel, what goes on, what is dropped). Before SETTLE_SEC only
        those whose verdict is sure; at it every one, the unsure ones lapsed. None of a channel whose people's lane
        (`hu.<channel>`) is `stale`: the next login reads it again (RT-6.35 step 3a)."""
        late = self.login_at > 0 and now - self.login_at >= SETTLE_SEC
        out = []
        for ch in (ch for ch in self._waiting() if f"hu.{ch}" not in stale):
            whole = ready and self._whole(ch)
            if whole or late:
                out.append((ch, *self._verdict(ch, whole)))
        return out

    def _whole(self, ch: str) -> bool:
        """Caught up from a start the login service took (a 0 it ignores), every consumer's numbers from 1 on
        without a gap, and the record of this very login says the stream still held it."""
        c = self._chans[ch]
        return c.whole and not c.missed and c.start > 0 and self._not_cut(ch) and not self.asks_unread

    def _not_cut(self, ch: str) -> bool:
        if self.cut is None or not self.cuts_id:
            return False
        of, channels = self.cut
        return of == self.cuts_id and ch not in channels

    def _verdict(self, ch: str, whole: bool) -> tuple[list[Item], list[Item]]:
        c = self._chans[ch]
        c.missed = c.missed or c.again
        c.off = {}  # a verdict before the last login may have said it otherwise
        self._relive(ch, c)
        processed, today = self._processed(ch)
        keep = _survives(c, processed, today) if whole else self._lapsed(ch, processed, today)
        keep = self._in_doubt(ch, c, keep)
        self._note(ch, whole)
        items, dropped, c.items = c.items, _others(c.items, keep), []
        c.judged, c.noted, c.sure = True, self.gap(ch), whole
        c.owed = c.missed and not c.noted
        if c.owed:
            log.info("backlog: the first people event of %s after the login was not its consumer's first, and no record of "
                     "this login says that any is missing: the asks answered there stay", ch)
        self.whole = self.whole and whole
        dropped = dropped if whole else _unsure(dropped, keep, processed)
        return keep, _unread(dropped, items, keep, processed, c.start if whole else NEVER)

    def _is_yes(self, ch: str, i: Item) -> bool:
        """An answer that is no refusal, whatever it picks."""
        return i.answer and i.kind != UNREACTION and not self.is_no(ch, i)

    def _in_doubt(self, ch: str, c: _Channel, keep: list[Item]) -> list[Item]:
        """`keep` without the yes on an open ask after which something of its person came that cannot be read, which is
        dropped itself: in doubt the yes lapses. A reply there goes on marked REPLY. A no and a withdrawal stand, and so
        does what the person said after it and what others said (RT-6.65 step 4)."""
        before = _before_unread(c, keep)
        replies = [replace(i, live=False) for i in before if i.kind == POST]
        c.off.update({i.seq: REPLY for i in replies})
        yes = [i for i in before if self._is_yes(ch, i)]
        gone = [*yes, *replies, *(i for i in keep if i.kind == UNREAD)]
        return sorted([*_others(keep, gone), *replies], key=lambda i: i.seq)

    def _processed(self, ch: str) -> tuple[int, int]:
        """The previous process's handled position of `ch`, and the first sequence past it that counts as today:
        after a fresh crash of a process that had handled that channel, from its `today` on (NEVER: none, only
        answers to open asks)."""
        seq = self.prior.seq.get(ch, 0)
        if not (self.fresh and seq > 0):
            return seq, NEVER
        return seq, max(seq + 1, self.prior.today.get(ch, NEVER))

    def more(self, ch: str) -> tuple[list[Item], list[Item]]:
        """What came for a judged channel while its verdict was handed on: live goes on, the rest as a lapse."""
        c = self._chans[ch]
        self._relive(ch, c)
        processed, today = self._processed(ch)
        keep = self._in_doubt(ch, c, self._lapsed(ch, processed, today))
        items, dropped, c.items = c.items, _others(c.items, keep), []
        return keep, _unread(_unsure(dropped, keep, processed), items, keep, processed, NEVER)

    def _from_before(self, i: Item) -> bool:
        """In a start tried again: stored before its first login, so the connection was lost since (`broke`). By the
        server's clock; while that is not known, everything is."""
        if self.live_from >= self._began:
            return False
        return self.offset is None or i.at < self._began + self.offset

    def _note_noes(self, ch: str, c: _Channel) -> None:
        c.items = [replace(i, no=self.is_no(ch, i)) if i.answer else i for i in c.items]

    def no_more(self, ch: str, i: Item) -> bool:
        """Whether `i` went on as its ask's no alone and is none by now: the asks file could not be read at the verdict.
        It is a choice that is not sure."""
        c = self._chans[ch]
        if not i.no or c.sure or self.is_no(ch, i):
            return False
        return not i.live or _doubtful(c, replace(i, no=False))

    def _lapsed(self, ch: str, processed: int, today: int) -> list[Item]:
        """`lapsed`, and in stream order with it the posts on no open ask from while no process ran (`_while_off`):
        marked CUT, of which the port keeps a mention alone (#1645), and so is a console remark on an open ask, which
        approves nothing and is in no history (it goes on `stale`). A live
        answer that is not sure lapses too (`_doubtful`), with its ask where the agent holds an earlier one of that
        person (`_unsure`), and so does the ask of a withdrawal that finds nothing to take back (`_takes_nothing`). A reply on an open ask of which that holds, or read back, goes on marked REPLY, and its
        ask lapses where the agent holds an answer (`_reply_in_doubt`). What ends an answer
        goes on read back too (`_ends_read_back`)."""
        c = self._chans[ch]
        self._note_noes(ch, c)
        c.broke.update(i.seq for i in c.items if self._from_before(i))
        replies = _replies_in_doubt(c, processed)
        keep = [_read_back(c, i) for i in _others(lapsed(c.items, today), replies) if not _doubtful(c, i)] + replies
        keep += self._ends_read_back(ch, c, processed)
        cut = _cut(c, keep, processed)
        c.off.update({i.seq: CUT for i in cut} | {i.seq: REPLY for i in replies})
        if not c.sure:
            keep = _backs_marked(keep, c.items, processed)
        return sorted([*keep, *cut], key=lambda i: i.seq)

    def _ends_read_back(self, ch: str, c: _Channel, processed: int) -> list[Item]:
        """The withdrawals and the noes read back that go on: where the agent holds what they end, and a no that is the
        last word that stands of somebody who may approve (`_last_noes`) also where it holds nothing, on an open ask."""
        has = self.agent_has
        out = [i for i in _ending(c.items, processed) if has is not None and has(ch, i)]
        return out + self._more_noes(c, processed, {i.seq for i in out})

    def _more_noes(self, c: _Channel, processed: int, but: set[int]) -> list[Item]:
        """The `_last_noes` on an open ask of somebody who may approve, without the sequences `but`."""
        may = self.may_count
        noes = [i for i in _last_noes(c.items, processed) if i.target in c.asks and i.seq not in but]
        return [i for i in noes if may is None or may(i.anchor)]

    def off(self, ch: str, seq: int) -> str:
        """How a kept event of `ch` goes on where it is a person's post that is not live, on no open ask (#1645),
        which the port judges by its thread and hands over `stale`: OFF (from while no process ran, a whole backlog: the port
        keeps a mention of the agent and a reply in its thread), CUT (not whole: a mention alone), TODAY (it counts
        as today after a crash: whatever its kind); or a reply on an open ask of a backlog that is not whole (REPLY),
        `stale` too; "" for every other event, which goes the usual way."""
        c = self._chans.get(ch)
        return c.off.get(seq, "") if c is not None else ""

    def told(self, post_id: str, now: float | None = None, *, ahead: bool = False) -> None:
        """A person's post was handed over to the agent, by the people's consumer or the bridge's history: the
        file names it (`Marks.told`), so no later process hands it over again by the other path (#1645). `ahead`:
        an agent's, handed over ahead of an older one, named apart (`Marks.ahead`)."""
        at = now if now is not None else time.time()
        if ahead:
            self.marks.ahead = _told_kept({**self.marks.ahead, post_id: int(at)}, at, AHEAD_CAP)
        else:
            self.marks.told = _told_kept({**self.marks.told, post_id: int(at)}, at, TOLD_CAP)
        save_marks(self.path, self.marks)

    def told_ids(self) -> dict[str, int]:
        """The posts this process or one before it handed over (`told`), each with the time of its hand-over."""
        return {**self.marks.ahead, **self.marks.told}

    def close(self, ch: str) -> None:
        """The channel's verdict and what came meanwhile are handed on: its deliveries go the usual way."""
        self._chans[ch].done = True

    @staticmethod
    def _note(ch: str, whole: bool) -> None:
        """A lapse is logged."""
        if not whole:
            log.info("backlog: the answers read back in %s lapse: the backlog is not known to be whole", ch)

    def finish(self) -> None:
        """Called once the channels `due` named were handed on (`close` each, with what came meanwhile)."""
        for ch in self._judged():
            self.close(ch)
        if not self._open():
            self.cuts_id = ""
            self.settled.set()

    def handled(self, ch: str, seq: int, at: float = 0.0) -> None:
        """The bus's cursor of `ch` passed `seq` (a person's event handed on or dropped; `at` its server time,
        epoch s): the durable position follows it up to the first event still pinned (`pin`); one not pinned is
        done."""
        self._cursor[ch] = seq
        if at > self.marks.stamp.get(ch, 0.0):
            self.marks.stamp[ch] = at
        if not any(p.seq == seq for p in self._pins.get(ch, ())):
            self._done(ch, seq)
        self._advance(ch)

    def begin(self, ch: str, seq: int, at: float) -> None:
        """The first post of `ch` this process handed over (an agent's, its own included; `at` its server time,
        epoch s) gives the people's position where the file holds none (#1645): people's and agents' posts share
        the stream, and without a position the consumer made anew at the next start begins at the stream's next
        message, so a session that got no person's post yet would lose what a person writes while it is off. A
        position the file holds stays: never back, never forward by this."""
        if seq <= 0 or self._placed(ch):
            return
        self.marks.seq[ch] = self._begun[ch] = seq
        self.marks.stamp[ch] = max(at, self.marks.stamp.get(ch, 0.0))
        self.alive()

    def _back(self, ch: str, seq: int) -> None:
        """A person's event that arrives after an agent's later post of the channel (two consumers): the position that
        post gave goes back before it. Never one the file held or the people's events moved."""
        if 1 < seq <= self.marks.seq.get(ch, 0) == self._begun.get(ch):
            self.marks.seq[ch] = self._begun[ch] = seq - 1

    def _placed(self, ch: str) -> bool:
        """`ch` has its position, or gets it from the people's events of this process: a backlog still held, an
        event the cursor passed or one still pinned (`begin` must not put the position past any of them)."""
        if ch in self.marks.seq or self.holds(ch):
            return True
        return ch in self._cursor or bool(self._pins.get(ch))

    def renewed(self, ch: str, seq: int, at: float) -> None:
        """A delivery of `ch` at or below the durable position, stored after the newest event handled there
        (`stamp`; both `at` and it in whole ms, as `NatsBus._handed` gets them): `BUS` was made anew while no process
        ran, and the position falls away (RT-6.65 step 1), the previous process's too, as the bus's cursor does at a
        reset (`NatsBus._stream_reset`)."""
        stamp = self.marks.stamp.get(ch, 0.0)
        if not (0 < stamp < at and seq <= self.marks.seq.get(ch, 0)):
            return
        log.info("backlog: the people position of %s is another stream's: it falls away", ch)
        self.reset(ch)
        self.prior = replace(self.prior, seq=_without(self.prior.seq, ch), done=_without(self.prior.done, ch))
        if (c := self._chans.get(ch)) is not None:
            c.handled, c.skip = 0, set()

    def hold(self, ch: str) -> Pin:
        """The durable position of `ch` stays where it is until this is let go: for what no event of its own stands for."""
        p = Pin(self, ch, self.marks.seq.get(ch, 0))
        self._pins.setdefault(ch, []).append(p)
        return p

    def pin(self, ch: str, seq: int) -> Pin:
        """A person's event goes on to the inbox: the durable position stays before it until it is let go. Past
        the backlog every event is live (`_got_live`)."""
        self._back(ch, seq)
        p = Pin(self, ch, seq)
        self._pins.setdefault(ch, []).append(p)
        if not self.holds(ch):
            self._got_live(ch, seq)
        return p

    def _got_live(self, ch: str, seq: int) -> None:
        """An event this process got live: from it on a crash of its own counts what comes as today."""
        if seq < self.marks.today.get(ch, NEVER):
            self.marks.today[ch] = seq
            save_marks(self.path, self.marks)

    def _unpin(self, p: Pin) -> None:
        pins = self._pins.get(p.ch, [])
        if p in pins:
            pins.remove(p)
            if p.seq <= self._cursor.get(p.ch, 0) and not any(q.seq == p.seq for q in pins):
                self._done(p.ch, p.seq)  # one the cursor has not passed yet is done once it does (`handled`)
            self._advance(p.ch)

    def _done(self, ch: str, seq: int) -> None:
        done = self.marks.done.setdefault(ch, [])
        if seq > self.marks.seq.get(ch, 0) and seq not in done:
            done.append(seq)
            done.sort()

    def _held_back(self, ch: str) -> int:
        """The cursor, never past an event still pinned."""
        to = self._cursor.get(ch, 0)
        if pins := self._pins.get(ch):
            to = min(to, min(p.seq for p in pins) - 1)
        return to

    def _advance(self, ch: str) -> None:
        """The durable position of `ch`: the cursor, never past an event still pinned, never back; past
        DONE_CAP events done beyond it, it moves anyway, to the newest one over the cap."""
        to = max(self._held_back(ch), self.marks.seq.get(ch, 0))
        done = [s for s in self.marks.done.get(ch, ()) if s > to]
        if len(done) > DONE_CAP:
            to, done = done[-DONE_CAP - 1], done[-DONE_CAP:]
            log.info("backlog: more than %d people events of %s done past one still pinned: the position moves",
                     DONE_CAP, ch)
        if to > self.marks.seq.get(ch, 0):
            self.marks.seq[ch] = to
            self.marks.today[ch] = min(self.marks.today.get(ch, NEVER), to + 1)
        if done:
            self.marks.done[ch] = done
        else:
            self.marks.done.pop(ch, None)
        self.alive()

    def reset(self, ch: str) -> None:
        """`BUS` was made anew: the positions of `ch` are another stream's."""
        self._cursor.pop(ch, None)
        self._pins.pop(ch, None)
        self._begun.pop(ch, None)
        for kept in (self.marks.today, self.marks.done, self.marks.stamp):
            kept.pop(ch, None)
        if self.marks.seq.pop(ch, None) is not None:
            self.alive()

    def alive(self, now: float | None = None) -> None:
        self.marks.at = now if now is not None else time.time()
        save_marks(self.path, self.marks)

    def bye(self) -> None:
        """A clean end: the next process starts after the durable positions and counts only answers to open asks
        and what is new."""
        self.marks.clean = True
        self.alive()
