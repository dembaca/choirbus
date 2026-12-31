"""Whether a key of the owner was ever pinned at this host (#1494, RT-6.64 step 2, ADR-025's amendment
of 2026-12-24): the one place that decides it, asked at every use through `ownerkeys.standing`.

`NEVER`, `UNSURE` or `ONCE`. **In doubt it is not `NEVER`:** each check below names what speaks against
it, `NEVER` stands only when none does and the session's own valid attestation says so for exactly this
owner, and a check that fails is a doubt. What says "once" (a fixed pin, a memory, a key list record of
any kind, the note) wins over a doubt and over the attestation. It pins nothing and changes no pin.

**The note** (`ever_pinned_entry`, one small file per installation and owner in the login
store) keeps "once" over a restart, for this host's own login alone: at the first sight of any record on
their key list subject, an empty or broken one too (`seen`: such a record leaves no memory and may be
withheld later), when the attestation says `listed`, and when this host pins them without a record (`heed`):
a fixed pin that names them, or a broken one, a missing pin file or an older `trust.json`, which name
nobody. Who sets a pin wants the server side to have no say, also after the variable is gone. Its name
alone speaks: nobody reads its content, and only this module looks for it. The name is none a memory has,
so a host before 0.133.0 on the same store never sees it. The server never deletes it. One that cannot be
written holds for this process and is tried again at the next record, attestation or question; a store
that cannot be written at all is a doubt of its own.
"""
from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import joinfile, keystore, ownerkeys, ownerpin, signedobj, trust

log = logging.getLogger(__name__)

Kind = Literal["never", "unsure", "once"]
NEVER: Kind = "never"
UNSURE: Kind = "unsure"
ONCE: Kind = "once"
LISTED = "listed"       # the attestation's `owner_key_list`; its other word is "never" (RT-6.41 step 3)
SAID_NEVER = "never"
NOTED = "noted earlier that a key of the owner was pinned or listed here"
KNOWN_MAX = 4096        # the people remembered whose key list was seen; the host's own login always is
LOCK_SEC = 0.25         # how long a question waits for a memory's lock: a write holds it for milliseconds
LOCK_POLL_SEC = 0.01
FORM = 1

Said = tuple[Kind, str]


@dataclass(frozen=True)
class Standing:
    """`kind`, `why` in words, and the attested `owner` it was judged for ("" while not known)."""

    kind: Kind
    why: str
    owner: str


def _no_word(now: float) -> tuple[str, str] | None:
    return None


_lock = threading.Lock()
_known: set[str] = set()  # the anchors with a key list as this process saw it: a record, or "listed"
_pinned: set[str] = set()  # this host's own login, where a fixed pin or an older trust.json was there for them
# None while `_known` had room for all; then the anchors that were this host's at every sight beyond it,
# so that any other's record may have been seen
_spared: frozenset[str] | None = None
_word: Callable[[float], tuple[str, str] | None] = _no_word  # the own valid attestation: (owner, its word)
_read: dict[str, tuple[tuple[int, ...], frozenset[str]]] = {}  # memory -> (its stat, the owners it holds)
_failed = ""              # why the note could not be written, logged once


def bind(word: Callable[[float], tuple[str, str] | None]) -> None:
    """The server's way to the session's own attestation while it is valid at a time: the owner's anchor
    and `owner_key_list` ("" when it says nothing known), None without one."""
    global _word
    _word = word


def reset() -> None:
    """Forget what this process saw, as a restart does; the note stays."""
    global _spared, _failed
    with _lock:
        _known.clear()
        _pinned.clear()
        _read.clear()
        _spared, _failed = None, ""


# --- what was seen, and the note ---------------------------------------------------------------

def seen(anchor: str) -> None:
    """A key list was ever kept for `anchor`: a record came on its subject, whatever it holds, or the
    attestation says `listed`. Never raises: the record itself is still to be taken in."""
    global _spared
    mine = frozenset((ownerkeys._owner(), ownerkeys._login()))
    with _lock:
        if anchor in mine or len(_known) < KNOWN_MAX:
            _known.add(anchor)
        elif anchor not in _known:
            _spared = mine if _spared is None else _spared & mine
    _keep_note()


def heed() -> None:
    """Notes a pin of this host's own login that is there without a key list: asked at every question, and
    as the session's own attestation comes, so that a session that never asks leaves the note too. Not
    while the attestation names another owner. Never raises: what cannot be looked at is the question's doubt."""
    try:
        login = ownerkeys._login()
        if _is_owner(login) and _pins(login):
            with _lock:
                _pinned.add(login)
    except Exception as exc:  # noqa: BLE001
        log.debug("whether a pin is there was not looked at (%s)", _text(exc))
    _keep_note()


def _is_owner(login: str) -> bool:
    return bool(login) and ownerkeys._owner() == login


def _pins(login: str) -> bool:
    """Whether this host pins `login`: a fixed pin of theirs, or something that names nobody and so is
    taken for theirs: one that cannot be used, or an older host's `trust.json`."""
    got = ownerpin.given()
    mine = got.pin.anchor == login if got.pin is not None else bool(got.source or got.problem)
    return mine or _old_file(login, 0.0) is not None


def ever_pinned_prefix(owner: str) -> str:
    """The start of the name of each installation's note on `owner`."""
    return "ever_pinned_" + _letters(owner) + "_"


def ever_pinned_entry(issuer: str, client_id: str, owner: str) -> str:
    """The note's name in the login store: a hash of the owner's anchor, byte for byte, then one of the issuer
    and the client. Never one that starts as a memory of the owner's keys does: a host before 0.133.0 takes
    each such file for a memory."""
    return ever_pinned_prefix(owner) + _letters("\0".join((issuer.rstrip("/"), client_id)))


def _letters(raw: str) -> str:
    """A hash in the letters an entry's name may have; two of them and the prefix fit its 40."""
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:13]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def _keep_note() -> None:
    """Writes the note for this host's own login once a key list or a pin of theirs is known and no note is there."""
    global _failed
    try:
        login, installation = ownerkeys._login(), ownerkeys.installation()
        if login not in _known | _pinned or installation is None:
            return
        store = keystore.HostFile(keystore.store_directory())
        name = ever_pinned_entry(*installation, login)
        if not os.path.lexists(store.directory / name):
            store.save(name, signedobj.canonical({"form": FORM, "owner": login, "at": int(time.time())}).decode())
    except Exception as exc:  # noqa: BLE001 — it holds for this process, and is tried again
        if _failed != (_failed := _text(exc)):
            log.warning("the note that a key of the owner was pinned once could not be written (%s): it holds for "
                        "this run and is tried again", _failed)


def _text(exc: Exception) -> str:
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__  # never a path
    return str(exc) if isinstance(exc, (keystore.KeyStoreError, ValueError)) else type(exc).__name__


# --- the checks: each says what speaks against "never", None when nothing does ------------------

def _fixed_pin(owner: str, now: float) -> Said | None:
    got = ownerpin.given()
    return (ONCE, f"a fixed pin is given ({got.source})") if got.source or got.problem else None


def _record_seen(owner: str, now: float) -> Said | None:
    rec, dropped = ownerkeys._held(owner)
    unwritten = {anchor for _name, anchor in list(ownerkeys._mem_only)}  # a memory kept for this run
    if rec is not None or owner in _known | unwritten:
        return ONCE, "the owner has or had a key list"
    if owner in _pinned:
        return ONCE, NOTED
    if dropped or _passed_over(owner):
        return UNSURE, "the owner's key list may have been among those this host dropped"
    return None


def _passed_over(owner: str) -> bool:
    """Whether a record of `owner` may have been seen when `_known` had no room for it."""
    return _spared is not None and owner not in _spared


def _old_file(owner: str, now: float) -> Said | None:
    """An older host's `trust.json`, looked at so that one that cannot be is a doubt."""
    folder = joinfile.directory()
    for name in trust._OLD_FILES:
        try:
            os.lstat(folder / name)
        except FileNotFoundError:
            continue
        return ONCE, f"an older host's {name} is there"
    return None


def _names(folder: Path) -> list[str]:
    """What the login store holds; none without a store, and an OSError for one that cannot be listed."""
    try:
        return sorted(os.listdir(folder))
    except FileNotFoundError:
        return []


def _locks(owner: str, now: float) -> Said | None:
    """A memory being written: another server may just take in the owner's first record. Asked before
    the memories are read, so that one written meanwhile is read."""
    folder = keystore.store_directory()
    end = time.monotonic() + LOCK_SEC
    locks = [n for n in _names(folder) if n.startswith(ownerkeys.ENTRY) and n.endswith(".lock")]
    for name in locks:
        if _held(folder / name, end):
            return UNSURE, f"another process holds the lock of {name.removesuffix('.lock')}"
    return None


def _held(path: Path, end: float) -> bool:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return False
            except BlockingIOError:
                if time.monotonic() >= end:
                    return True
                time.sleep(LOCK_POLL_SEC)
    finally:
        os.close(fd)


def _store(owner: str, now: float) -> Said | None:
    """The login store: a note or a memory with the owner, of any installation on it."""
    store = keystore.HostFile(keystore.store_directory())
    if not store._check_dir(create=False):  # a refused directory raises
        return None
    doubt = None
    for name in _names(store.directory):
        got = _entry(store, name, owner)
        if got is not None and got[0] == ONCE:
            return got
        doubt = doubt or got
    return doubt


def _writable(owner: str, now: float) -> Said | None:
    """A store that takes no note: an earlier run may have seen a pin or a record and left nothing."""
    folder = keystore.store_directory()
    there = next((d for d in (folder, *folder.parents) if os.path.lexists(d)), None)  # not made yet: where it would be
    if there is None or not os.access(there, os.W_OK | os.X_OK):
        return UNSURE, "the login store cannot be written"
    return None


def _entry(store: keystore.HostFile, name: str, owner: str) -> Said | None:
    if name.startswith(ever_pinned_prefix(owner)):
        return ONCE, NOTED
    if not ownerkeys.is_memory(name):
        return None
    try:
        held = _owners_in(store, name)
    except (keystore.KeyStoreError, ValueError, OSError) as exc:
        return UNSURE, f"the memory {name} cannot be read ({_text(exc)})"
    if owner in held:
        return ONCE, f"the owner's keys are remembered in {name}"
    return None if held else (UNSURE, f"the memory {name} is empty")


def _owners_in(store: keystore.HostFile, name: str) -> frozenset[str]:
    """The owners a memory holds, read again only when the file changed; none for an empty file."""
    st = os.lstat(store.directory / name)
    sig = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode, st.st_uid)
    kept = _read.get(name)
    if kept is not None and kept[0] == sig:
        return kept[1]
    held = frozenset(ownerkeys.load_memory(store, name))
    _read[name] = (sig, held)
    return held


def _whose(owner: str, now: float) -> Said | None:
    login = ownerkeys._login()
    if not owner:
        return UNSURE, "the session's owner is not known now"
    if not login:
        return UNSURE, "this host's own login is not known now"
    if owner != login:
        return UNSURE, "the attested owner is not this host's own login"
    if ownerkeys.installation() is None:
        return UNSURE, "this session's installation is not known yet"
    return None


def _attested(owner: str, now: float) -> Said | None:
    word = _word(now)
    if word is None:
        return UNSURE, "no valid attestation of this session"
    anchor, said = word
    if not owner or anchor != owner:
        return UNSURE, "the attestation names another owner"
    if said == LISTED:
        seen(owner)
        return ONCE, "the login service keeps a key list for the owner"
    return None if said == SAID_NEVER else (UNSURE, "the attestation does not say whether the owner ever had a key list")


def _carrier(owner: str, now: float) -> Said | None:
    from . import follow  # it imports the crown's view (lease), which imports far

    why = follow.carrier_unread()
    return (UNSURE, why) if why else None


# the record twice: one may come while the others look
_CHECKS = (_fixed_pin, _record_seen, _old_file, _whose, _attested, _carrier, _locks, _store, _writable, _record_seen)

# the mandate's ground (#1383): without the carrier check — a host whose trust stream never
# delivers a key list record would stay unsure forever, and the attestation already says
# whether the owner ever had one. `standing(now, MANDATE_CHECKS)` judges that ground.
MANDATE_CHECKS = tuple(check for check in _CHECKS if check is not _carrier)


def _ask(check: Callable[[str, float], Said | None], owner: str, now: float) -> Said | None:
    try:
        return check(owner, now)
    except Exception as exc:  # noqa: BLE001 — what cannot be looked at is a doubt
        return UNSURE, f"{check.__name__.strip('_').replace('_', ' ')}: not looked at ({_text(exc)})"


def standing(now: float | None = None, checks: tuple[Callable[[str, float], Said | None], ...] | None = None) -> Standing:
    """Whether a key of the attested owner was ever pinned at this host, as far as it is known now. Ask
    again at every use: a record that comes, or an attestation that runs out, changes it. Never raises.
    `checks`: the mandate's ground passes MANDATE_CHECKS (#1383).
    It reads files and waits up to LOCK_SEC for a held lock: a caller on the event loop uses a thread."""
    at = time.time() if now is None else now
    try:
        owner = ownerkeys._owner()
        heed()
    except Exception as exc:  # noqa: BLE001 — as in _ask
        return Standing(UNSURE, f"the owner cannot be looked at ({_text(exc)})", "")
    doubt: Said | None = None
    for check in _CHECKS if checks is None else checks:
        got = _ask(check, owner, at)
        if got is not None and got[0] == ONCE:
            return Standing(ONCE, got[1], owner)
        doubt = doubt or got
    if doubt is not None:
        return Standing(UNSURE, doubt[1], owner)
    return Standing(NEVER, "the login service never kept a key list for the owner, and this host knows of none", owner)


def shown(now: float | None = None) -> str:
    """`bus_info.trust.ever_pinned`: the kind and why."""
    got = standing(now)
    return got.kind if got.kind == NEVER else f"{got.kind}: {got.why}"
