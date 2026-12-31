"""The held foreign requests and the kept "No"s (ADR-045 point 3, RT-6.63 step 5): what the host remembers of a
stranger's request it held back from one of its agents.

One entry of the login store per installation (`entry_name`), which every session of the owner on this host shares, so
a restart keeps it and the next session of an agent hands over what an answer released before its own ended; an answer
to an ask counts only in the process that sent it (`foreignopenask.answer_once`). It holds no secret and no text
of a request: per held post its id, its thread, how it reached the agent, the
requester (an agent's name or a person's anchor, and the anchor the setting judges), the home, the agent, the time,
the ask and its answer; per person and home a "No" with the number of the record in force as it was given; per agent
and recipient the time of its own last DM to them (an answer to it passes, ADR-045 point 6). The ask of an entry
lapses after foreignentry.HELD_SEC, the entry itself after foreignform.ENTRY_SEC, a "No" after foreignform.NO_SEC.
The entry is bounded (foreignform.BYTES_MAX, below
what HostFile.load reads; PER_PERSON unanswered entries a person); when full, entries with no ask go first, then
answered ones, an open ask and a "No" last (`foreignform._fit`). What drops out stays hidden: while a record is
in force the read paths judge every stranger's post anew (foreignview), the store only says what was
released. A "No" that falls out for want of room leaves the mark that "No"s are lost (foreignform.LOST). Fields this release
does not know are kept as they are, a broken entry alone is skipped, and a file that cannot be decoded is set aside
and started anew. Where the store cannot be used, the entry is held for this session only (`stored` False) and no
ask goes out (RT-6.63, error handling of step 5).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time
from dataclasses import replace
from typing import Any

from . import foreignentry, foreignform, foreignslot, keystore, ownerkeys
from .foreignentry import Held
from .foreignform import LOST, Undecodable, _State

log = logging.getLogger(__name__)

PER_PERSON = 16          # unanswered entries of one person; beyond, a post is held with no entry and no ask
LOCK_SEC = 2.0
LATER_MAX = 64           # posts not judged yet kept per agent across a restart (RT-6.63 step 5)
_lock = threading.Lock()
_local = _State({}, {})  # what this session holds where the store cannot be used
_memo: tuple[float, _State] | None = None  # the last read of the store, for the read paths (MEMO_SEC)
MEMO_SEC = 1.0
_in_force = 0  # the number of the record in force as this process last checked it (record_checked)


class Busy(OSError):
    """The store's lock was not free within LOCK_SEC."""


def _forget() -> None:
    global _memo
    with _lock:
        _memo = None


def reset() -> None:
    """Forget this session's own entries and the memo, as a new process (tests)."""
    global _memo, _in_force
    with _lock:
        _in_force = 0
        _local.held.clear()
        _local.nos.clear()
        _local.dms.clear()
        foreignentry._asked_here.clear()
        foreignentry._handed.clear()
        foreignentry._settled.clear()
        foreignslot.slots.clear()
        _memo = None
        foreignentry._process = secrets.token_hex(8)


def entry_name(issuer: str, client_id: str) -> str:
    """The login store's entry of one installation, named as keystore.owner_keys_entry's with its own prefix."""
    digest = hashlib.sha256("\0".join((issuer.rstrip("/"), client_id)).encode("utf-8")).hexdigest()[:20]
    return "foreign_held_" + "".join(chr(ord("a") + int(c, 16)) for c in digest)


def _name() -> str:
    got = ownerkeys.installation()
    return entry_name(*got) if got else ""


def _store() -> keystore.HostFile:
    return keystore.HostFile(keystore.store_directory())


def record_checked(iat: int) -> None:
    """The number of the record in force as this process last checked it (foreignrecord), 0 for none: the mark for
    "No"s that cannot be read is ended by a higher one alone."""
    global _in_force
    _in_force = iat


def _merged(stored: _State) -> _State:
    nos = {**stored.nos, **_local.nos}
    if LOST in stored.nos and LOST in _local.nos:
        nos[LOST] = foreignform._later(stored.nos[LOST], _local.nos[LOST])
    return _State({**stored.held, **_local.held}, nos, {**stored.dms, **_local.dms})


def _read_store() -> _State:
    name = _name()
    if not name:
        return _State({}, {})
    try:
        got = foreignform._decode(_store().load(name))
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
        return foreignform._decode(_store().load(name))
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
    got = foreignform._pruned(_merged(_read_store()), at)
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
    kept = foreignform._pruned(_local, at)
    _local.held, _local.nos, _local.dms = kept.held, kept.nos, kept.dms


def _change_stored(name: str, update: Any, at: float, local: bool = False) -> bool:
    store = _store()
    end = time.monotonic() + LOCK_SEC
    while (handle := store.try_lock(name)) is None:
        if time.monotonic() >= end:
            raise Busy("locked")
        time.sleep(0.02)
    try:
        state = foreignform._pruned(_loaded(store, name, int(at)), at)
        update(state)
        foreignform._fit(state, at)
        store.save(name, foreignform._encode(state))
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
        state = foreignform._decode(store.load(name))
    except Undecodable as exc:
        log.warning("foreign requests: the held entries could not be decoded (%s): set aside, started anew", exc)
        store.set_aside(name, name + "_broken")
        state = _State({}, {}, damaged=True)
    if state.damaged:
        foreignform._mark_lost(state.nos, at, _in_force)  # a "No" lost now: the mark from now
    return state


def _full(s: _State, person: str) -> bool:
    """That person has PER_PERSON unanswered entries."""
    return sum(1 for o in s.held.values() if not o.answer and not o.later and o.person() == person) >= PER_PERSON


def hold(h: Held, now: float | None = None, *, handed_on: bool = False) -> bool:
    """Keep `h`, unless that post is held already (a post that waited to be judged, `later`, is replaced); True when
    the store keeps it (an ask may go out). One handed on (`out`) is replaced only by its own hand-on, held again
    (`handed_on`). False also for a person with PER_PERSON unanswered entries: the post is held all the same, with
    no entry and no ask."""
    took: list[bool] = []
    done = _change(lambda s: took.append(_take(s, h, handed_on)), now, strict=True)
    return done and any(took) and h.key in load(now).held  # _fit may drop it at once


def _take(s: _State, h: Held, handed_on: bool) -> bool:
    """`hold`'s write in the state: True when that post is held in it, by `h` or by the entry it had."""
    kept = s.held.get(h.key)
    if kept is not None and _held_decided(kept, handed_on):
        return not kept.out
    if not _full(s, h.person()):
        s.held[h.key] = h
        return True
    if kept is not None and kept.later:
        del s.held[h.key]  # judged: held with no entry, never left waiting to be judged
    return False


def _held_decided(kept: Held, handed_on: bool) -> bool:
    """Held as decided already, so no path takes it twice: an entry handed on (`out`) is replaced only by its own
    hand-on (`handed_on`), and held again; one that only waited to be judged (`later`) is replaced all the same."""
    return not kept.later and not (kept.out and handed_on)


def wait(h: Held, now: float | None = None, *, handed_on: bool = False) -> bool:
    """Keep `h` as not judged yet (`later`), at most LATER_MAX per agent; True when it is kept. Busy where it was not
    written: never a copy of this session's own, which would hide the store's entry later."""
    got: list[bool] = []

    def put(s: _State) -> None:
        kept = s.held.get(h.key)
        if kept is not None and kept.out and handed_on:  # its own hand-on judged it in doubt: it waits again
            s.held[h.key] = replace(h, later=True)
            foreignentry._settled.discard(h.key)
            got.append(True)
            return
        if kept is not None:
            got.append(kept.later and not kept.out)
            return
        if h.key in foreignentry._settled:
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


def only_here(entry: str) -> bool:
    """The entry is kept for this session alone, since no store took it: no later process reads it."""
    with _lock:
        return entry in _local.held


def held_for(agent: str, now: float | None = None) -> dict[str, Held]:
    """The posts held for `agent` and those released to it, by post id (the store keys them by `key`)."""
    return {h.post: h for h in load(now).held.values() if h.agent == agent and not h.out}


def _set(state: _State, entry: str, **fields: Any) -> None:
    if entry in state.held:
        state.held[entry] = replace(state.held[entry], **fields)


def dm_sent(agent: str, recipient: str, now: float | None = None) -> None:
    """The agent's own DM to `recipient` went out: a DM back from them within HELD_SEC answers it."""
    at = int(time.time() if now is None else now)
    _change(lambda s: s.dms.__setitem__(f"{agent} {recipient}", at), now)


def dm_answered(agent: str, sender: str, at: float) -> bool:
    """A DM from `sender` is an answer to the agent's own: its own last DM went to them, within HELD_SEC."""
    sent = load().dms.get(f"{agent} {sender}")
    return sent is not None and -DM_SKEW_SEC <= at - sent <= foreignentry.HELD_SEC  # never a DM from before its own


DM_SKEW_SEC = 60  # a DM back this much before the agent's own, by two clocks, still answers it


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
