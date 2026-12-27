"""The held foreign requests and the kept "No"s (ADR-045 point 3, RT-6.63 step 5): what the host remembers of a
stranger's request it held back from one of its agents.

One entry of the login store per installation (`entry_name`), which every session of the owner on this host shares, so
a restart keeps it and the next session of an agent hands over what an answer released before its own ended; an answer
to an ask counts only in the process that sent it (`answer_once`). It holds no secret and no text of a request: per
held post its id, its thread, how it reached the agent, the
requester (an agent's name or a person's anchor, and the anchor the setting judges), the home, the agent, the time,
the ask and its answer; per person and home a "No" with the number of the record in force as it was given; per agent
and recipient the time of its own last DM to them (an answer to it passes, ADR-045 point 6). The ask of an entry
lapses after HELD_SEC, the entry itself after ENTRY_SEC, a "No" after NO_SEC. The entry is bounded (BYTES_MAX, below
what HostFile.load reads; PER_PERSON unanswered entries a person); when full, entries with no ask go first, then
answered ones, an open ask and a "No" last (`_fit`). What drops out stays hidden: while a record is in force the read
paths judge every stranger's post anew (foreignview), the store only says what was released. A "No" that falls out
for want of room leaves the mark that "No"s are lost (LOST). Fields this release
does not know are kept as they are, a broken entry alone is skipped, and a file that cannot be decoded is set aside
and started anew. Where the store cannot be used, the entry is held for this session only (`stored` False) and no
ask goes out (RT-6.63, error handling of step 5).
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import MISSING, dataclass, field, fields, replace
from types import MappingProxyType
from typing import Any

from . import a2a, keystore, ownerkeys
from .foreignslot import Sent, Slots
from .model import Post

log = logging.getLogger(__name__)

FORM = 1
HELD_SEC = 24 * 3600     # the ask of a held post lapses (ADR-045 point 3); the post stays held
NO_SEC = 30 * 86400      # a "No" holds for that person and home (ADR-045 point 4)
ENTRY_SEC = NO_SEC       # a held entry is kept at most so long; past it the read paths judge the post anew
HELD_MAX = 256           # entries kept; see _fit for which go first
NOS_MAX = 256
BYTES_MAX = 48 * 1024    # the whole entry, below the 65,536 characters HostFile.load reads
PER_PERSON = 16          # unanswered entries of one person; beyond, a post is held with no entry and no ask
ASKS_MAX = 3             # the server's asks open per agent (ADR-045 point 4)
LOCK_SEC = 2.0
LATER_MAX = 64           # posts not judged yet kept per agent across a restart (RT-6.63 step 5)
RESERVED = "-"           # an ask's slot taken under the lock, its post not out yet (`reserve_ask`)
TEXT_MAX = 16_000        # the bridge cuts a person's live post here (inbound MaxText, runes); its history does not
# What an answer did to the held post: ONCE and YES_HERE released it, NO keeps it held.
ONCE, YES_HERE, NO = "once", "yes_here", "no"
RELEASED = (ONCE, YES_HERE)
ANSWERED = "another answer came first"  # why a later one counts for nothing (`uncounted`)


@dataclass(frozen=True)
class Held:
    """A held post: `post` its id, `root` its thread's root ("" for a root), `channel` and `kind` (mention, dm,
    watched_channel) as the inbox classified it, `source` agent or person, `who` the requester as shown (an agent's
    name or a person's anchor), `anchor` the anchor the setting judges, `home` and `agent` (this session's bot id),
    `at` epoch s; `ask` the server's ask ("" for none), `iat` the record's number on its card, `answer` ""
    until one came (ONCE, YES_HERE, NO)."""

    post: str
    root: str
    channel: str
    kind: str
    source: str
    who: str
    anchor: str
    home: str
    agent: str
    at: int
    ask: str = ""
    iat: int = 0
    answer: str = ""
    # What release, the asks and the timers keep (RT-6.63 steps 5 to 7); an older entry reads each as its default.
    digest: str = ""         # the post as it was held or asked about last (`as_read`): one changed since is not released
    edit_at: int = 0         # ... and its edit time then, ms
    post_at: int = 0         # the post's create_at, ms: where the home's consumer starts after a restart
    fyi: bool = False        # the post's kind was an fyi one, for judging it again after a restart
    wants_ask: bool = False  # the server asks about it once a slot is free (`reserve_ask`)
    pending: bool = False    # answered "Once" or "Yes, and here", not handed to the agent yet
    by: str = ""             # the process that asked (this_process): only an earlier process's ask is asked anew
    told: bool = False       # the requester got the system reply that the agent asked its person
    later: bool = False      # not judged yet (the carrier or a follow not settled): judged again
    gone: bool = False       # the post could not be read again: the requester was asked to write anew
    out: bool = False        # judged again and handed on the inbox's way, not collected yet: a new process hands
                             # it on again (at least once across restarts, exactly once within one process)
    # The fields a later release wrote that this one does not know, kept as they are when it writes the entry.
    extra: tuple[tuple[str, Any], ...] = field(default=(), compare=False, repr=False)

    @property
    def released(self) -> bool:
        return self.answer in RELEASED

    def lapsed(self, now: float) -> bool:
        """Its ask lapsed unanswered (HELD_SEC): an answer releases nothing now; the post stays held."""
        return not self.answer and now - self.at >= HELD_SEC

    def asking(self, now: float) -> bool:
        """The server's ask for it is open (or its slot reserved, RESERVED): asked, not answered, not lapsed, its
        post still readable."""
        return bool(self.ask) and not self.answer and not self.gone and not self.lapsed(now)

    @property
    def reserved_here(self) -> bool:
        """This process holds the slot of its ask, which is not out yet (`reserve_ask`)."""
        return self.ask == RESERVED and self.by == _process

    def person(self) -> str:
        return self.anchor or self.who

    def askable(self, now: float) -> bool:
        """No ask out or reserved, no answer, readable, judged, not lapsed: the server may ask about it."""
        return not (self.ask or self.answer or self.gone or self.later) and not self.lapsed(now)

    @property
    def unsettled(self) -> bool:
        """Still to be handed over or decided: not judged yet, released and not handed over, or not answered; its
        post readable."""
        return not self.gone and (self.later or self.pending or not self.answer)

    @property
    def key(self) -> str:
        """Its key in the store: one entry per agent and post, so two agents of one owner named in one post each
        keep their own (`key`)."""
        return key(self.agent, self.post)

    @property
    def waits_for_slot(self) -> bool:
        """Held, judged, unanswered and readable, and waiting for an ask's slot (`reserve_ask`)."""
        return self.wants_ask and not (self.ask or self.answer or self.gone or self.later)

    def waits_for(self, ask: str) -> bool:
        """`ask` is its ask, and no answer is set yet."""
        return self.ask == ask and not self.answer

    @property
    def closed(self) -> bool:
        """Nothing is left to do for it: its post gone, or answered and handed over (a "No" too)."""
        return self.gone or (bool(self.answer) and not self.pending)

    @property
    def asked_about(self) -> bool:
        """The server asked about it, or told the requester so."""
        return self.told or self.ask not in ("", RESERVED)

    def reaskable(self, now: float) -> bool:
        """Its ask is open, an earlier process sent it (`by`), and this one never asked about it: only the process
        that asked knows the text on the card, so an answer to it counts there alone (RT-6.63 step 7). Of two
        processes alive at once each takes an ask over at most once, never back."""
        return self.asking(now) and self.by != _process and self.key not in _asked_here

    def waits_as(self, later: bool) -> bool:
        """Still held unanswered (`later` False) or not judged yet (`later` True), its post readable."""
        return self.later == later and not self.answer and not self.gone and not self.out

    def takeable(self, digest_now: str) -> bool:
        """Released, not handed over, readable and unchanged (`digest_now` its digest as read now)."""
        if self.gone or not self.pending:
            return False
        if not self.released:
            return False
        return not self.digest or self.digest == digest_now

    def releasable(self, now: float) -> bool:
        """It may still come through: released and not handed over, or not answered (or not judged yet) within
        HELD_SEC of the hold; an older one is never released (`rewind` starts at no other)."""
        if self.gone:
            return False
        return self.pending or ((self.later or not self.answer) and now - self.at < HELD_SEC)


@dataclass
class _State:
    held: dict[str, Held]
    nos: dict[str, tuple[int, int]]  # "<anchor> <home>" -> (at, the record's number then, never 0)
    dms: dict[str, int] = field(default_factory=dict)  # "<agent> <recipient>" -> its own last DM to them, epoch s
    damaged: bool = False  # read from an entry a "No" of which could not be read: the mark LOST is owed


_lock = threading.Lock()
_local = _State({}, {})  # what this session holds where the store cannot be used
_process = secrets.token_hex(8)  # this process, as an ask's `by` names it
_asked_here: set[str] = set()  # the entries this process asked about (`reserve_ask`)
_handed: set[str] = set()  # the released posts this process handed to its agent (`take`), not collected yet maybe
_settled: set[str] = set()  # the entries marked `out` whose post this process put in its agent's queue (`queued`)
slots = Slots()  # the asks this process sent: their slots, what each card shows, the writes still owed
_memo: tuple[float, _State] | None = None  # the last read of the store, for the read paths (MEMO_SEC)
MEMO_SEC = 1.0


_in_force = 0  # the number of the record in force as this process last checked it (record_checked)


class Busy(OSError):
    """The store's lock was not free within LOCK_SEC."""


def _forget() -> None:
    global _memo
    with _lock:
        _memo = None


def new_session(agent: str) -> None:
    """A new session of `agent` in this process (session_end, then a join): what the earlier one handed over and
    its agent did not collect is handed over again."""
    prefix = key(agent, "")
    for done in (_handed, _settled):
        done.difference_update({k for k in done if k.startswith(prefix)})


def reset() -> None:
    """Forget this session's own entries and the memo, as a new process (tests)."""
    global _memo, _process, _in_force
    with _lock:
        _in_force = 0
        _local.held.clear()
        _local.nos.clear()
        _local.dms.clear()
        _asked_here.clear()
        _handed.clear()
        _settled.clear()
        slots.clear()
        _memo = None
        _process = secrets.token_hex(8)


def key(agent: str, post: str) -> str:
    """The store's key of the entry of `post` for `agent` (no agent name or post id has a space)."""
    return f"{agent} {post}"


def this_process() -> str:
    return _process


def entry_name(issuer: str, client_id: str) -> str:
    """The login store's entry of one installation, named as keystore.owner_keys_entry's with its own prefix."""
    digest = hashlib.sha256("\0".join((issuer.rstrip("/"), client_id)).encode("utf-8")).hexdigest()[:20]
    return "foreign_held_" + "".join(chr(ord("a") + int(c, 16)) for c in digest)


def _name() -> str:
    got = ownerkeys.installation()
    return entry_name(*got) if got else ""


def _store() -> keystore.HostFile:
    return keystore.HostFile(keystore.store_directory())


class Undecodable(ValueError):
    """The entry is no JSON object of this form: it is set aside and started anew (_change_stored)."""


def _decode(text: str | None) -> _State:
    """The entry as it was written: a broken held entry, "No" or DM time is skipped alone, an unknown field kept."""
    if not text:
        return _State({}, {})
    try:
        doc = json.loads(text)
    except ValueError:
        raise Undecodable("no JSON") from None
    if not isinstance(doc, dict) or doc.get("form") != FORM:
        raise Undecodable("another form")
    raw = doc.get("nos")
    nos = _pairs(raw, _no_of)
    damaged = raw is not None and (not isinstance(raw, dict) or len(nos) < len(raw))  # a "No" not read: lost
    return _State(_held_of(doc.get("held")), nos, _pairs(doc.get("dms"), _time_of), damaged)


_FIELDS = {f.name: f.type for f in fields(Held) if f.name != "extra"}
_REQUIRED = {f.name for f in fields(Held) if f.default is MISSING and f.default_factory is MISSING}


def _held_of(items: Any) -> dict[str, Held]:
    got = (_held_one(h) for h in (items if isinstance(items, list) else ()))
    return {h.key: h for h in got if h is not None}


def _held_one(raw: Any) -> Held | None:
    """One held entry, None when it is broken: not an object, a field this release needs missing or of another
    type, no post id."""
    if not isinstance(raw, dict) or not _REQUIRED <= raw.keys():
        return None
    known = {k: v for k, v in raw.items() if k in _FIELDS}
    if not all(_typed(v, _FIELDS[k]) for k, v in known.items()) or not known["post"]:
        return None
    return Held(**known, extra=tuple(sorted((str(k), v) for k, v in raw.items() if k not in _FIELDS)))


def _typed(value: Any, kind: Any) -> bool:
    if kind in ("bool", bool):
        return type(value) is bool
    return type(value) is int if kind in ("int", int) else isinstance(value, str)


def _pairs(items: Any, one: Any) -> dict[str, Any]:
    """The items of a mapping that read well (`one` returns None for one that does not)."""
    if not isinstance(items, dict):
        return {}
    return {k: v for k, v in ((str(k), one(raw)) for k, raw in items.items()) if v is not None}


def _no_of(raw: Any) -> tuple[int, int] | None:
    ok = isinstance(raw, list) and len(raw) == 2 and all(type(v) is int for v in raw)
    return (raw[0], raw[1]) if ok else None


def _time_of(raw: Any) -> int | None:
    return raw if type(raw) is int else None


# The fields release, the asks and the timers keep: written only where they differ from their default, so an entry
# that needs none takes no more room than before (BYTES_MAX).
_SPARSE = ("digest", "edit_at", "post_at", "fyi", "wants_ask", "pending", "told", "later", "gone", "by", "out")


def _entry_json(h: Held) -> dict[str, Any]:
    return {**dict(h.extra), **{k: getattr(h, k) for k in _FIELDS if k not in _SPARSE or getattr(h, k)}}


def _dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _encode(state: _State) -> str:
    return _dumps({"form": FORM, "held": [_entry_json(h) for h in state.held.values()],
                   "nos": {k: list(v) for k, v in state.nos.items()}, "dms": state.dms})


def _tier(h: Held, now: float) -> int:
    """Which go first when the entry is full: 0 an entry with no ask, 1 one answered (or its ask lapsed), 2 one
    with an open ask or a "No"."""
    if h.answer == NO or h.asking(now):
        return 2
    return 1 if h.ask or h.answer or h.out else 0


def _held_order(held: Mapping[str, Held], now: float) -> list[Held]:
    """The order in which held entries go: by tier, the oldest first."""
    return sorted(held.values(), key=lambda h: (_tier(h, now), h.at))


def _later(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """Of two marks LOST the later time and the higher number, each by itself."""
    return max(a[0], b[0]), max(a[1], b[1])


def _mark_lost(nos: dict[str, tuple[int, int]], at: int, iat: int) -> None:
    """The mark LOST for a "No" of `at`, given under the record's number `iat`: it lapses by `at`, and a record
    with a number above both ends it. Of a mark there already the later time and the higher number stay."""
    nos[LOST] = _later(nos.get(LOST, (0, 0)), (at, max(at, iat)))


def record_checked(iat: int) -> None:
    """The number of the record in force as this process last checked it (foreignrecord), 0 for none: the mark for
    "No"s that cannot be read is ended by a higher one alone."""
    global _in_force
    _in_force = iat


def _mark_dropped(nos: dict[str, tuple[int, int]], dropped: list[tuple[int, int]], now: float) -> None:
    """The mark for the "No"s dropped for want of room that had not lapsed: a record signed after them counts, and
    the mark lapses when the newest of them would have."""
    for at, iat in dropped:
        if now - at < NO_SEC:
            _mark_lost(nos, at, iat)


def _pruned_nos(kept: Mapping[str, tuple[int, int]], now: float) -> dict[str, tuple[int, int]]:
    """The "No"s that did not lapse, the newest NOS_MAX of them beside the mark LOST, which stands for the others."""
    nos = {k: v for k, v in kept.items() if now - v[0] < NO_SEC}
    lost = {LOST: nos.pop(LOST)} if LOST in nos else {}
    by_age = sorted(nos.items(), key=lambda kv: kv[1][0])
    nos = lost | dict(by_age[-NOS_MAX:])
    _mark_dropped(nos, [no for _k, no in by_age[:-NOS_MAX]], now)
    return nos


def _pruned(state: _State, now: float) -> _State:
    """Without what lapsed, and within the bounds."""
    kept = {p: h for p, h in state.held.items() if now - h.at < ENTRY_SEC}
    held = {h.key: h for h in sorted(_held_order(kept, now)[-HELD_MAX:], key=lambda h: h.at)}
    dms = dict(sorted(((k, v) for k, v in state.dms.items() if now - v < HELD_SEC), key=lambda kv: kv[1])[-NOS_MAX:])
    return _State(held, _pruned_nos(state.nos, now), dms)


def _drops(state: _State, now: float) -> Iterator[tuple[dict[str, Any], str, int]]:
    """What may go when the entry is full, in order, each with about the bytes it takes: held entries with no ask,
    answered ones, the DM times, held entries with an open ask or a "No", the "No"s; never the mark LOST."""
    order = _held_order(state.held, now)
    for h in (h for h in order if _tier(h, now) < 2):
        yield state.held, h.key, len(_dumps(_entry_json(h))) + 1
    for k, v in sorted(state.dms.items(), key=lambda kv: kv[1]):
        yield state.dms, k, len(_dumps(k)) + len(_dumps(v)) + 2
    for h in (h for h in order if _tier(h, now) == 2):
        yield state.held, h.key, len(_dumps(_entry_json(h))) + 1
    for k in sorted(state.nos.keys() - {LOST}, key=lambda k: (state.nos[k][0], k)):
        yield state.nos, k, len(_dumps(k)) + len(_dumps(list(state.nos[k]))) + 2


def _fit(state: _State, now: float) -> None:
    """Within BYTES_MAX (ASCII: characters are bytes), the mark for a dropped "No" included, dropping in _drops'
    order."""
    while (over := len(_encode(state)) - BYTES_MAX) > 0:
        gone, nos = 0, []
        for bucket, key, size in list(_drops(state, now)):
            if gone >= over:
                break
            value = bucket.pop(key)
            if bucket is state.nos:
                nos.append(value)
            gone += size
        if not gone:
            return
        _mark_dropped(state.nos, nos, now)


def _merged(stored: _State) -> _State:
    nos = {**stored.nos, **_local.nos}
    if LOST in stored.nos and LOST in _local.nos:
        nos[LOST] = _later(stored.nos[LOST], _local.nos[LOST])
    return _State({**stored.held, **_local.held}, nos, {**stored.dms, **_local.dms})


def _read_store() -> _State:
    name = _name()
    if not name:
        return _State({}, {})
    try:
        got = _decode(_store().load(name))
    except Undecodable:
        return _started_anew(name)
    except (OSError, ValueError, keystore.KeyStoreError) as exc:
        log.info("foreign requests: the held entries were not read: %s", type(exc).__name__)
        raise Busy("not read") from None  # never as empty: a held text shown, a kept "No" forgotten
    return _started_anew(name) if got.damaged else got


def _started_anew(name: str) -> _State:
    """An entry that cannot be decoded, or a "No" of which cannot be read, met on a read: written anew at once
    (`_loaded` sets the broken one aside and marks it), with the mark that the "No"s kept in it are lost (LOST,
    `nos_lost`). Where it cannot be written (its lock not free, a write that fails) the mark goes into this
    session's own entries, and what the store still reads comes back beside it (empty for one set aside or not
    decoded): never Busy."""
    at = int(time.time())

    def mark(s: _State) -> None:
        # stable in this session's own entries: a signature after it ends it
        s.nos.setdefault(LOST, (at, max(at, _in_force)))
    _change(mark, at)
    try:
        return _decode(_store().load(name))
    except (OSError, ValueError, keystore.KeyStoreError):
        return _State({}, {})  # the mark is in this session's own entries (`_merged`)


def load(now: float | None = None) -> _State:
    """What is held now: the store's entries and this session's own, without what lapsed. Busy where the store
    cannot be read: never read as empty."""
    global _memo
    at = time.time() if now is None else now
    if now is None and (fresh := _fresh()) is not None:
        return fresh
    with _lock:
        _tidy_local(at)
    got = _pruned(_merged(_read_store()), at)
    with _lock:
        _memo = (time.monotonic(), got)
    return got


def _fresh() -> _State | None:
    """The last read, when it is younger than MEMO_SEC."""
    with _lock:
        memo = _memo
    return memo[1] if memo is not None and time.monotonic() - memo[0] < MEMO_SEC else None


def _change(update: Any, now: float | None = None, *, local: bool = False, strict: bool = False) -> bool:
    """`update(state)` applied under the entry's lock and written; True when the store took it. Where it cannot,
    the change goes into this session's own entries (False). `local`: into those too, still under the store's
    lock (an entry kept there while the store could not be used). `strict`: where there is a store, a lock not
    free or a write that failed raises Busy and nothing goes into this session's own entries: a result counts
    only once it is saved, and the caller tries again. The memo is forgotten before and after: a read in between
    kept the old state."""
    at = time.time() if now is None else now
    name = _name()
    _forget()
    try:
        if name:
            try:
                return _change_stored(name, update, at, local)
            except Busy:
                if strict:
                    raise
                log.info("foreign requests: the held entries were not written: locked")
            except (OSError, ValueError, keystore.KeyStoreError) as exc:
                if strict:
                    raise Busy(f"not written: {type(exc).__name__}") from exc
                log.info("foreign requests: the held entries were not written: %s", type(exc).__name__)
        _change_local(update, at)
        return False
    finally:
        _forget()


def _change_local(update: Any, at: float) -> None:
    with _lock:
        update(_local)
        _tidy_local(at)


def _tidy_local(at: float) -> None:
    """This session's own entries within the same bounds as the store's, so they never grow (under _lock)."""
    kept = _pruned(_local, at)
    _local.held, _local.nos, _local.dms = kept.held, kept.nos, kept.dms


def _change_stored(name: str, update: Any, at: float, local: bool = False) -> bool:
    store = _store()
    end = time.monotonic() + LOCK_SEC
    while (handle := store.try_lock(name)) is None:
        if time.monotonic() >= end:
            raise Busy("locked")
        time.sleep(0.02)
    try:
        state = _pruned(_loaded(store, name, int(at)), at)
        update(state)
        _fit(state, at)
        store.save(name, _encode(state))
        if local:
            _change_local(update, at)
    finally:
        store.unlock(handle)
    return True


def _loaded(store: keystore.HostFile, name: str, at: int) -> _State:
    """The stored entry; one that cannot be decoded is set aside (`<name>_broken`, the last such kept) and the
    entry starts anew: what it held stays hidden, judged anew by the read paths. Either, and an entry a "No" of
    which cannot be read, gets the mark that its "No"s are lost (LOST, at `at`), on a write's way as on a read's."""
    try:
        state = _decode(store.load(name))
    except Undecodable as exc:
        log.warning("foreign requests: the held entries could not be decoded (%s): set aside, started anew", exc)
        store.set_aside(name, name + "_broken")
        state = _State({}, {}, damaged=True)
    if state.damaged:
        _mark_lost(state.nos, at, _in_force)  # a "No" lost now: the mark from now
    return state


def _full(s: _State, person: str) -> bool:
    """That person has PER_PERSON unanswered entries."""
    return sum(1 for o in s.held.values() if not o.answer and not o.later and o.person() == person) >= PER_PERSON


def hold(h: Held, now: float | None = None) -> bool:
    """Keep `h`, unless that post is held already (a post that waited to be judged, `later`, is replaced); True when
    the store keeps it (an ask may go out). False also for a person with PER_PERSON unanswered entries: the post is
    held all the same, with no entry and no ask."""
    took: list[bool] = []

    def put(s: _State) -> None:
        kept = s.held.get(h.key)
        if kept is not None and not kept.later and not kept.out:  # one handed on and held again: replaced
            took.append(True)
            return
        if _full(s, h.person()):
            if kept is not None and kept.later:
                del s.held[h.key]  # judged: held with no entry, never left waiting to be judged
            return
        s.held[h.key] = h
        took.append(True)
    return _change(put, now, strict=True) and bool(took) and h.key in load(now).held  # _fit may drop it at once


def wait(h: Held, now: float | None = None, *, handed_on: bool = False) -> bool:
    """Keep `h` as not judged yet (`later`), at most LATER_MAX per agent; True when it is kept. Busy where it was not
    written: never a copy of this session's own, which would hide the store's entry later."""
    got: list[bool] = []

    def put(s: _State) -> None:
        kept = s.held.get(h.key)
        if kept is not None and kept.out and handed_on:  # its own hand-on judged it in doubt: it waits again
            s.held[h.key] = replace(h, later=True)
            _settled.discard(h.key)
            got.append(True)
            return
        if kept is not None:
            got.append(kept.later and not kept.out)
            return
        if h.key in _settled:
            got.append(False)  # this process handed it on already: never waits again
            return
        waiting = sum(1 for e in s.held.values() if e.agent == h.agent and e.later)
        got.append(waiting < LATER_MAX)
        if got[-1]:
            s.held[h.key] = replace(h, later=True)
    _change(put, now, strict=True)
    return bool(got and got[-1])


def drop(entry: str) -> None:
    """Forget the entry of `post` (judged again, it is no longer held), this session's own too."""
    _change(lambda s: s.held.pop(entry, None), local=True)


def update(entry: str, **fields: Any) -> None:
    """Set `fields` on the entry of `post`, if there is one, this session's own too. Busy where it was not written."""
    _change(lambda s: _set(s, entry, **fields), local=True, strict=True)


def clear_ask(entry: str, ask: str, **fields: Any) -> bool:
    """The ask `ask` taken off the entry of `post` (with `fields`), only while it is still the one the caller saw: a
    second path that asked anew meanwhile keeps its own ask; True when this call took it."""
    got: list[bool] = []

    def clear(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and h.ask == ask:
            s.held[entry] = replace(h, ask="", **fields)
            got.append(True)
    _change(clear, local=True, strict=True)
    return bool(got)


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
            _handed.add(entry)
            out.append(h)
    try:
        _change(claim, local=True, strict=True)
    except Busy:
        if out:
            _handed.discard(entry)
        raise
    return out[0] if out else None


def _takeable_here(h: Held, digest_now: str) -> bool:
    return h.takeable(digest_now) and h.key not in _handed


def handed_here(entry: str) -> bool:
    """This process handed the released post to its agent already (`take`)."""
    return entry in _handed


def collected(entry: str) -> None:
    """The agent collected the post this process handed over: a released one's entry is no longer `pending`, one
    handed on the inbox's way (`out`) goes."""
    def done(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and h.out:
            del s.held[entry]
        elif h is not None and h.pending:
            s.held[entry] = replace(h, pending=False)
    _change(done, local=True, strict=True)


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
    _change(pop, local=True, strict=True)
    return bool(got)


def settled_here(entry: str) -> bool:
    """The post of an entry marked `out` is in this process's agent's queue (`queued`): never handed on again here,
    never judged again from a timer."""
    return entry in _settled


def queued(entry: str) -> None:
    """The post of an entry marked `out` was put in the agent's queue by this process; only then, so a cancel
    before leaves it to the sweep (foreignsweep.hand_on_again)."""
    _settled.add(entry)


def out_for(agent: str, now: float | None = None) -> list[Held]:
    """The entries handed on for `agent` and not collected yet (`out`)."""
    return [h for h in load(now).held.values() if h.agent == agent and h.out]


def held_for(agent: str, now: float | None = None) -> dict[str, Held]:
    """The posts held for `agent` and those released to it, by post id (the store keys them by `key`)."""
    return {h.post: h for h in load(now).held.values() if h.agent == agent and not h.out}


def entry_of_ask(agent: str, ask: str) -> Held | None:
    """The entry whose ask is `ask`, also one whose ask went out while its write waits (`slots`)."""
    return next((got for h in held_for(agent).values() if (got := _as_asked(h)).ask == ask), None)


def asked(entry: str, sent: Sent) -> bool:
    """The server's ask for the held post went out; written only on the slot it was sent for. False where that slot
    is gone (another process or a later ask of the post took it, or the entry is gone): the caller closes its ask."""
    got: list[bool] = []

    def write(s: _State) -> None:
        h = s.held.get(entry)
        if h is not None and h.reserved_here and slots.number(entry) == sent.slot:
            s.held[entry] = replace(h, ask=sent.ask, iat=sent.iat, wants_ask=False)
        got.append(entry in s.held and s.held[entry].ask == sent.ask)  # an answer may have written it already
    _change(write, strict=True)
    slots.settled(entry, sent.ask)
    return got[-1]


def _as_asked(h: Held) -> Held:
    """`h` with the ask this process sent and could not write yet for the slot it holds now, else as it is."""
    late = slots.waiting(h.key)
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
        s.held[entry] = replace(h, ask=RESERVED if free else "", wants_ask=True, by=_process if free else h.by,
                               **((read or {}) if free else {}))
        got.append(slots.take(entry) if free else 0)
    _change(take, now, strict=True)
    if not (got and got[-1]) or entry not in load(now).held:  # _fit may have dropped it at once: no ask
        return 0
    _asked_here.add(entry)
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
        if h is not None and _as_asked(h).reserved_here and slots.number(entry) == slot:
            s.held[entry] = replace(h, ask="", wants_ask=True)
    _change(free, strict=True)


def answer(entry: str, got: str, now: float | None = None) -> None:
    _change(lambda s: _set(s, entry, answer=got), now)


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
            s.nos[_no_key(no[0], no[1])] = (at, max(1, int(no[2])))
        out.append(s.held[entry])
    _change(take, now, local=True, strict=True)
    if out:
        slots.settled(entry, ask)
    return out[0] if out else None


def _answers(h: Held, ask: str) -> bool:
    """An answer to `ask` may count: it is the entry's open ask, this process sent it, and its card shows the post
    as the entry keeps it. Only the process that asked knows the text on the card."""
    return h.waits_for(ask) and slots.showed(h.key, ask, (h.digest, h.edit_at))


def uncounted(entry: str, ask: str) -> str:
    """Why an answer to `ask` set nothing (`answer_once`), as the store reads now: for the log alone."""
    try:
        h = load().held.get(entry)
    except Busy:
        return "the store is not read"
    if h is None or (h := _as_asked(h)).ask != ask:
        return "it is not the entry's open ask"
    if h.answer:
        return ANSWERED
    return "its card shows the post in another state" if h.by == _process else "another process sent it"


def _set(state: _State, entry: str, **fields: Any) -> None:
    if entry in state.held:
        state.held[entry] = replace(state.held[entry], **fields)


def open_asks(agent: str, now: float | None = None) -> list[Held]:
    """The server's asks open for `agent`: asked (or its slot reserved), not answered, not lapsed."""
    at = time.time() if now is None else now
    return [h for h in held_for(agent, now).values() if h.asking(at)]


def may_ask(agent: str, anchor: str, home: str, now: float | None = None) -> bool:
    """One ask per person, home and agent, at most ASKS_MAX open per agent (ADR-045 point 4)."""
    open_now = open_asks(agent, now)
    return len(open_now) < ASKS_MAX and not any(h.anchor == anchor and h.home == home for h in open_now)


def dm_sent(agent: str, recipient: str, now: float | None = None) -> None:
    """The agent's own DM to `recipient` went out: a DM back from them within HELD_SEC answers it."""
    at = int(time.time() if now is None else now)
    _change(lambda s: s.dms.__setitem__(f"{agent} {recipient}", at), now)


def dm_answered(agent: str, sender: str, at: float) -> bool:
    """A DM from `sender` is an answer to the agent's own: its own last DM went to them, within HELD_SEC."""
    sent = load().dms.get(f"{agent} {sender}")
    return sent is not None and -DM_SKEW_SEC <= at - sent <= HELD_SEC  # never a DM from before its own


DM_SKEW_SEC = 60  # a DM back this much before the agent's own, by two clocks, still answers it
LOST = "*"  # the key in `nos` of the mark that the "No"s kept were lost (`nos_lost`); no "<anchor> <home>"


def _no_key(anchor: str, home: str) -> str:
    return f"{anchor} {home}"


def refuse(anchor: str, home: str, iat: int, now: float | None = None) -> None:
    """A "No" for that person and home, for every agent of the owner on this host. `iat` is the number of the
    record in force as it was given, at least 1: 0 would mean "no No" to the judgement (Sender.refused_iat)."""
    at = int(time.time() if now is None else now)
    _change(lambda s: s.nos.__setitem__(_no_key(anchor, home), (at, max(1, int(iat)))), now, strict=True)


def nos_lost(now: float | None = None) -> int:
    """The number a record must be above to end the mark LOST, epoch s, 0 for no mark: the later of the time the
    "No"s kept were lost (an entry that could not be read, `_started_anew`; those that fell out for want of room,
    `_mark_dropped`) and the number of the record in force then. Until such a record is in force, nobody is let
    through on the record's word alone (foreignrequests.Sender.nos_lost): a lost "No" leads to an ask, never to a
    release."""
    got = load(now).nos.get(LOST)
    return got[1] if got else 0


def refused_iat(anchor: str, home: str, now: float | None = None) -> int:
    """The number kept with a "No" for that person and home, 0 for none."""
    got = load(now).nos.get(_no_key(anchor, home))
    return got[1] if got else 0


def digest(post: Post) -> str:
    """What a release compares: the post's thread, text and files as it was held (RT-6.63 step 7: "Once"
    releases exactly that post). An agent's text whole; a person's up to TEXT_MAX: the live copy of a person's
    longer post is cut there, the bridge's history gives it whole, and both read alike (`changed` reads its edit
    time too)."""
    text = post.message or ""
    parts = (post.root_id or "", text if _by_agent(post) else text[:TEXT_MAX], *sorted(f.id for f in post.files))
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]


def as_read(post: Post) -> dict[str, Any]:
    """What an entry keeps of the post as it is read now, for `changed`."""
    return {"digest": digest(post), "edit_at": int(post.edit_at or 0)}


def changed(h: Held, post: Post) -> bool:
    """The post is no longer the one held or asked about last: its digest differs, or a person's post was edited
    since (an edit past TEXT_MAX changes no digest), by the chat's own times alone, never against the host's clock.
    An entry without a digest (an older one) compares nothing."""
    if not h.digest:
        return False
    if digest(post) != h.digest:
        return True
    return not _by_agent(post) and (post.edit_at or 0) > h.edit_at


def _by_agent(post: Post) -> bool:
    from .natsbus import is_nats_user  # late: natsbus is heavy, and a host reads the store without it

    return is_nats_user(str(post.user_id or ""))


# --- what the agent reads instead (foreignview decides when) -----------------------------------------------------------------------------

def held_text(who: str, word: str = "") -> str:
    return f"{word} · held back, from {who}" if word else f"held back, from {who}"


class WordKept(str):
    """Who, for a post blanked with its fixed status word kept (an fyi one: ACK, DONE…), never its text: a reply
    perhaps not addressed to the agent at all (foreignview; the crown's task rows read the word)."""


def status_word(kind: str | None, who: str) -> str:
    """The post's fyi bus word where `who` keeps it (WordKept), else ""."""
    return kind if isinstance(who, WordKept) and kind and a2a.intent(kind) == a2a.FYI else ""


def blank(post: Post, who: Held | str) -> Post:
    """The post as the addressed agent reads it while it is held: who sent it, no text, no files, nothing else (its
    fyi status word where `who` keeps it)."""
    name = who.who if isinstance(who, Held) else who
    word = status_word(post.kind, name)
    text = held_text(name, word)
    raw = blank_raw({k: getattr(post, k) for k in _RAW_KEPT}, text)
    return Post(id=post.id, channel_id=post.channel_id, root_id=post.root_id, user_id=post.user_id,
                create_at=post.create_at, edit_at=post.edit_at, message=text, kind=word or None,
                raw=MappingProxyType(raw))


_RAW_KEPT = ("id", "channel_id", "root_id", "user_id", "create_at")


def blank_raw(item: Mapping[str, Any], text: str) -> dict[str, Any]:
    """A raw post (JSON) as the addressed agent reads it while it is held: `text` is held_text's."""
    return {k: item.get(k) for k in _RAW_KEPT} | {"message": text, "held_back": True}
