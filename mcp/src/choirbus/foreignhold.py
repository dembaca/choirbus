"""The held foreign requests and the kept "No"s (ADR-045 point 3, RT-6.63 step 5): what the host remembers of a
stranger's request it held back from one of its agents.

One entry of the login store per installation (`entry_name`), which every session of the owner on
this host shares, so a restart keeps it and the next session of an agent applies an answer that came after its own
ended. It holds no secret and no text of a request: per held post its id, its thread, how it reached the agent, the
requester (an agent's name or a person's anchor, and the anchor the setting judges), the home, the agent, the time,
the ask and its answer; per person and home a "No" with the number of the record in force as it was given; per agent
and recipient the time of its own last DM to them (an answer to it passes, ADR-045 point 6). The ask of an entry
lapses after HELD_SEC, the entry itself after ENTRY_SEC, a "No" after NO_SEC. The entry is bounded (BYTES_MAX, below
what HostFile.load reads; PER_PERSON unanswered entries a person); when full, entries with no ask go first, then
answered ones, an open ask and a "No" last (`_fit`). What drops out stays hidden: while a record is in force the read
paths judge every stranger's post anew (foreignview), the store only says what was released. Fields this release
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
from collections.abc import Iterator, Mapping
from dataclasses import MISSING, dataclass, field, fields, replace
from types import MappingProxyType
from typing import Any

from . import a2a, keystore, ownerkeys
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
        return self.asking(now) and self.by != _process and self.post not in _asked_here

    def waits_as(self, later: bool) -> bool:
        """Still held unanswered (`later` False) or not judged yet (`later` True), its post readable."""
        return self.later == later and not self.answer and not self.gone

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


_lock = threading.Lock()
_local = _State({}, {})  # what this session holds where the store cannot be used
_process = secrets.token_hex(8)  # this process, as an ask's `by` names it
_asked_here: set[str] = set()  # the held posts this process asked about (`reserve_ask`)
_handed: set[str] = set()  # the released posts this process handed to its agent (`take`), not collected yet maybe
_settled: set[str] = set()  # the posts whose entry this process dropped to hand them on (`settle`)
_memo: tuple[float, _State] | None = None  # the last read of the store, for the read paths (MEMO_SEC)
MEMO_SEC = 1.0


class Busy(OSError):
    """The store's lock was not free within LOCK_SEC."""


def _forget() -> None:
    global _memo
    with _lock:
        _memo = None


def reset() -> None:
    """Forget this session's own entries and the memo, as a new process (tests)."""
    global _memo, _process
    with _lock:
        _local.held.clear()
        _local.nos.clear()
        _local.dms.clear()
        _asked_here.clear()
        _handed.clear()
        _settled.clear()
        _memo = None
        _process = secrets.token_hex(8)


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
    return _State(_held_of(doc.get("held")), _pairs(doc.get("nos"), _no_of), _pairs(doc.get("dms"), _time_of))


_FIELDS = {f.name: f.type for f in fields(Held) if f.name != "extra"}
_REQUIRED = {f.name for f in fields(Held) if f.default is MISSING and f.default_factory is MISSING}


def _held_of(items: Any) -> dict[str, Held]:
    got = (_held_one(h) for h in (items if isinstance(items, list) else ()))
    return {h.post: h for h in got if h is not None}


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
_SPARSE = ("digest", "edit_at", "post_at", "fyi", "wants_ask", "pending", "told", "later", "gone", "by")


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
    return 1 if h.ask or h.answer else 0


def _held_order(held: Mapping[str, Held], now: float) -> list[Held]:
    """The order in which held entries go: by tier, the oldest first."""
    return sorted(held.values(), key=lambda h: (_tier(h, now), h.at))


def _pruned(state: _State, now: float) -> _State:
    """Without what lapsed, and within the bounds."""
    kept = {p: h for p, h in state.held.items() if now - h.at < ENTRY_SEC}
    held = {h.post: h for h in sorted(_held_order(kept, now)[-HELD_MAX:], key=lambda h: h.at)}
    nos = {k: v for k, v in state.nos.items() if now - v[0] < NO_SEC}
    nos = dict(sorted(nos.items(), key=lambda kv: kv[1][0])[-NOS_MAX:])
    dms = dict(sorted(((k, v) for k, v in state.dms.items() if now - v < HELD_SEC), key=lambda kv: kv[1])[-NOS_MAX:])
    return _State(held, nos, dms)


def _drops(state: _State, now: float) -> Iterator[tuple[dict[str, Any], str, int]]:
    """What may go when the entry is full, in order, each with about the bytes it takes: held entries with no ask,
    answered ones, the DM times, held entries with an open ask or a "No", the "No"s."""
    order = _held_order(state.held, now)
    for h in (h for h in order if _tier(h, now) < 2):
        yield state.held, h.post, len(_dumps(_entry_json(h))) + 1
    for k, v in sorted(state.dms.items(), key=lambda kv: kv[1]):
        yield state.dms, k, len(_dumps(k)) + len(_dumps(v)) + 2
    for h in (h for h in order if _tier(h, now) == 2):
        yield state.held, h.post, len(_dumps(_entry_json(h))) + 1
    for k, n in sorted(state.nos.items(), key=lambda kv: kv[1][0]):
        yield state.nos, k, len(_dumps(k)) + len(_dumps(list(n))) + 2


def _fit(state: _State, now: float) -> None:
    """Within BYTES_MAX (ASCII: characters are bytes), dropping in _drops' order."""
    while (over := len(_encode(state)) - BYTES_MAX) > 0:
        gone = 0
        for bucket, key, size in list(_drops(state, now)):
            if gone >= over:
                break
            del bucket[key]
            gone += size
        if not gone:
            return


def _merged(stored: _State) -> _State:
    return _State({**stored.held, **_local.held}, {**stored.nos, **_local.nos}, {**stored.dms, **_local.dms})


def _read_store() -> _State:
    name = _name()
    if not name:
        return _State({}, {})
    try:
        return _decode(_store().load(name))
    except (OSError, ValueError, keystore.KeyStoreError) as exc:  # Undecodable too: set aside at the next write
        log.info("foreign requests: the held entries were not read: %s", type(exc).__name__)
        return _State({}, {})


def load(now: float | None = None) -> _State:
    """What is held now: the store's entries and this session's own, without what lapsed."""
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
        state = _pruned(_loaded(store, name), at)
        update(state)
        _fit(state, at)
        store.save(name, _encode(state))
        if local:
            _change_local(update, at)
    finally:
        store.unlock(handle)
    return True


def _loaded(store: keystore.HostFile, name: str) -> _State:
    """The stored entry; one that cannot be decoded is set aside (`<name>_broken`, the last such kept) and the
    entry starts anew: what it held stays hidden, judged anew by the read paths."""
    try:
        return _decode(store.load(name))
    except Undecodable as exc:
        log.warning("foreign requests: the held entries could not be decoded (%s): set aside, started anew", exc)
        store.set_aside(name, name + "_broken")
        return _State({}, {})


def _full(s: _State, person: str) -> bool:
    """That person has PER_PERSON unanswered entries."""
    return sum(1 for o in s.held.values() if not o.answer and not o.later and o.person() == person) >= PER_PERSON


def hold(h: Held, now: float | None = None) -> bool:
    """Keep `h`, unless that post is held already (a post that waited to be judged, `later`, is replaced); True when
    the store keeps it (an ask may go out). False also for a person with PER_PERSON unanswered entries: the post is
    held all the same, with no entry and no ask."""
    took: list[bool] = []

    def put(s: _State) -> None:
        kept = s.held.get(h.post)
        if kept is not None and not kept.later:
            took.append(True)
            return
        if _full(s, h.person()):
            return
        s.held[h.post] = h
        took.append(True)
    return _change(put, now) and bool(took) and h.post in load(now).held  # _fit may have dropped it at once


def wait(h: Held, now: float | None = None) -> bool:
    """Keep `h` as not judged yet (`later`), at most LATER_MAX per agent; True when it is kept. Busy where it was not
    written: never a copy of this session's own, which would hide the store's entry later."""
    got: list[bool] = []

    def put(s: _State) -> None:
        if h.post in s.held:
            got.append(s.held[h.post].later)
            return
        if h.post in _settled:
            got.append(False)  # this process handed it on already: never waits again
            return
        waiting = sum(1 for e in s.held.values() if e.agent == h.agent and e.later)
        got.append(waiting < LATER_MAX)
        if got[-1]:
            s.held[h.post] = replace(h, later=True)
    _change(put, now, strict=True)
    return bool(got and got[-1])


def drop(post: str) -> None:
    """Forget the entry of `post` (judged again, it is no longer held), this session's own too."""
    _change(lambda s: s.held.pop(post, None), local=True)


def update(post: str, **fields: Any) -> None:
    """Set `fields` on the entry of `post`, if there is one, this session's own too. Busy where it was not written."""
    _change(lambda s: _set(s, post, **fields), local=True, strict=True)


def clear_ask(post: str, ask: str, **fields: Any) -> bool:
    """The ask `ask` taken off the entry of `post` (with `fields`), only while it is still the one the caller saw: a
    second path that asked anew meanwhile keeps its own ask; True when this call took it."""
    got: list[bool] = []

    def clear(s: _State) -> None:
        h = s.held.get(post)
        if h is not None and h.ask == ask:
            s.held[post] = replace(h, ask="", **fields)
            got.append(True)
    _change(clear, local=True, strict=True)
    return bool(got)


# --- the hand-over: only the call that takes an entry under the lock acts ---------------------------------------

def take(post: str, digest_now: str) -> Held | None:
    """A released post handed to the agent: its entry, still `pending` and unchanged (`digest_now` its digest as
    read now), taken under the entry's lock by this process once (`_handed`); None when this process handed it
    over already, it changed, or is no release (RT-6.63 step 7: "Once" delivers once, whichever path comes first).
    The entry stays `pending` until the agent collected the post (`collected`): a new process before that hands it
    over again. Busy where the store was not read under its lock."""
    out: list[Held] = []

    def claim(s: _State) -> None:
        h = s.held.get(post)
        if out or h is None:
            return
        if _takeable_here(h, digest_now):
            _handed.add(post)
            out.append(h)
    try:
        _change(claim, local=True, strict=True)
    except Busy:
        if out:
            _handed.discard(post)
        raise
    return out[0] if out else None


def _takeable_here(h: Held, digest_now: str) -> bool:
    return h.takeable(digest_now) and h.post not in _handed


def handed_here(post: str) -> bool:
    """This process handed the released post to its agent already (`take`)."""
    return post in _handed


def collected(post: str) -> None:
    """The agent collected the released post this process handed over: its entry is no longer `pending`."""
    def done(s: _State) -> None:
        h = s.held.get(post)
        if h is not None and h.pending:
            s.held[post] = replace(h, pending=False)
    _change(done, local=True, strict=True)


def settle(post: str, *, later: bool) -> bool:
    """The entry of `post` dropped under the lock while it is still what the caller judged: not judged yet
    (`later`), or held and not answered; True for the one call that dropped it, which then hands the post on."""
    got: list[bool] = []

    def pop(s: _State) -> None:
        h = s.held.get(post)
        if h is not None and h.waits_as(later):
            del s.held[post]
            got.append(True)
    _change(pop, local=True, strict=True)
    if got:
        _settled.add(post)
    return bool(got)


def settled_here(post: str) -> bool:
    """This process dropped the entry of `post` to hand it on (`settle`): judged, never again from a timer."""
    return post in _settled


def held_for(agent: str, now: float | None = None) -> dict[str, Held]:
    """The posts held from `agent` and those released to it, by post id."""
    return {p: h for p, h in load(now).held.items() if h.agent == agent}


def entry_of_ask(agent: str, ask: str) -> Held | None:
    return next((h for h in held_for(agent).values() if h.ask == ask), None)


def asked(post: str, ask: str, iat: int) -> bool:
    """The server's ask for the held post went out; False where the slot is no longer this process's (another
    process took it over meanwhile, or the entry is gone): the caller closes its ask."""
    got: list[bool] = []

    def sent(s: _State) -> None:
        h = s.held.get(post)
        if h is not None and h.reserved_here:
            s.held[post] = replace(h, ask=ask, iat=iat, wants_ask=False)
            got.append(True)
    _change(sent, strict=True)
    return bool(got)


def reserve_ask(post: str, now: float | None = None, *, read: Mapping[str, Any] | None = None) -> bool:
    """Take the slot of the server's ask for `post` under the entry's lock, before the ask goes out (ADR-045
    point 4: one per person, home and agent, at most ASKS_MAX open): True when it got one; else it waits
    (`wants_ask`) for a free slot. `read`: the post as the ask shows it (`as_read`), kept with the slot."""
    got: list[bool] = []

    at = time.time() if now is None else now

    def take(s: _State) -> None:
        h = s.held.get(post)
        if h is None or not h.askable(at):
            got.append(False)
            return
        free = _slot_free(s, h, at)
        s.held[post] = replace(h, ask=RESERVED if free else "", wants_ask=True, by=_process if free else h.by,
                               **((read or {}) if free else {}))
        got.append(free)
    _change(take, now, strict=True)
    taken = bool(got and got[-1]) and post in load(now).held  # _fit may have dropped it at once: no ask
    if taken:
        _asked_here.add(post)
    return taken


def _slot_free(s: _State, h: Held, at: float) -> bool:
    """Fewer than ASKS_MAX asks open for its agent, none of them for that person and home."""
    mine = [e for e in s.held.values() if e.agent == h.agent and e.asking(at)]
    return len(mine) < ASKS_MAX and not any(e.anchor == h.anchor and e.home == h.home for e in mine)


def unreserve(post: str) -> None:
    """The ask for `post` did not go out: its slot is free again, and it waits for the next try."""
    def free(s: _State) -> None:
        if (h := s.held.get(post)) is not None and h.ask == RESERVED:
            s.held[post] = replace(h, ask="", wants_ask=True)
    _change(free)


def answer(post: str, got: str, now: float | None = None) -> None:
    _change(lambda s: _set(s, post, answer=got), now)


def answer_once(post: str, ask: str, got: str, now: float | None = None) -> Held | None:
    """The answer `got` to the ask `ask` of `post`, set under the entry's lock only while none is set: the entry
    as it is now when this call set it, None when another answer came first (a release happens once). A release
    stays `pending` until the post is handed to the agent. Busy when the lock is not free: tried again."""
    out: list[Held] = []

    def take(s: _State) -> None:
        h = s.held.get(post)
        if h is not None and h.waits_for(ask):
            s.held[post] = replace(h, answer=got, pending=got in RELEASED)
            out.append(s.held[post])
    _change(take, now, local=True, strict=True)
    return out[0] if out else None


def _set(state: _State, post: str, **fields: Any) -> None:
    if post in state.held:
        state.held[post] = replace(state.held[post], **fields)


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
    return sent is not None and at - sent <= HELD_SEC


def _no_key(anchor: str, home: str) -> str:
    return f"{anchor} {home}"


def refuse(anchor: str, home: str, iat: int, now: float | None = None) -> None:
    """A "No" for that person and home, for every agent of the owner on this host. `iat` is the number of the
    record in force as it was given, at least 1: 0 would mean "no No" to the judgement (Sender.refused_iat)."""
    at = int(time.time() if now is None else now)
    _change(lambda s: s.nos.__setitem__(_no_key(anchor, home), (at, max(1, int(iat)))), now, strict=True)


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
