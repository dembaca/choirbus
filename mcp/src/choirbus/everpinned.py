"""Whether a key of the owner was ever pinned at this host (#1494, RT-6.64 step 2, ADR-025's amendment
of 2026-12-24): the one place that decides it, asked at every use through `ownerkeys.standing`.

`NEVER`, `UNSURE` or `ONCE`. **In doubt it is not `NEVER`:** each check below names what speaks against
it, `NEVER` stands only when none does and the session's own valid attestation says so for exactly this
owner, and a check that fails is a doubt. What says "once" (a fixed pin, a memory, a key list record of
any kind, the note) wins over a doubt and over the attestation. It pins nothing and changes no pin.

**The note** (`keystore.ever_pinned_entry`, one small file per installation and owner in the login
store) keeps "once" over a restart: an empty key list closes the host but leaves no memory, and the
record may be withheld after the restart. It is written at the first sight of any key list record of
this host's own login, an empty or broken one too, and when the attestation says `listed`. Its name alone
speaks: nobody reads its content, and only this module looks for it. The name is none a memory has, so
a host before 0.133.0 on the same store never sees it. The server never deletes it. One that cannot be
written holds for this process and is tried again at the next record, attestation or question.
"""
from __future__ import annotations

import fcntl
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


def _keep_note() -> None:
    """Writes the note for this host's own login once its key list is known and no note is there."""
    global _failed
    try:
        login, installation = ownerkeys._login(), ownerkeys.installation()
        if login not in _known or installation is None:
            return
        store = keystore.HostFile(keystore.store_directory())
        name = keystore.ever_pinned_entry(*installation, login)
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
    if rec is not None or owner in _known:
        return ONCE, "the owner has or had a key list"
    if any(anchor == owner for _name, anchor in list(ownerkeys._mem_only)):
        return ONCE, "the owner's keys are remembered for this run"
    if dropped or (_spared is not None and owner not in _spared):
        return UNSURE, "the owner's key list may have been among those this host dropped"
    return None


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
    for name in _names(folder):
        if name.startswith(ownerkeys.ENTRY) and name.endswith(".lock") and _held(folder / name, end):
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


def _entry(store: keystore.HostFile, name: str, owner: str) -> Said | None:
    if name.startswith(keystore.ever_pinned_prefix(owner)):
        return ONCE, "this host noted earlier that the owner has or had a key list"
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
_CHECKS = (_fixed_pin, _record_seen, _old_file, _whose, _attested, _carrier, _locks, _store, _record_seen)


def _ask(check: Callable[[str, float], Said | None], owner: str, now: float) -> Said | None:
    try:
        return check(owner, now)
    except Exception as exc:  # noqa: BLE001 — what cannot be looked at is a doubt
        return UNSURE, f"{check.__name__.strip('_').replace('_', ' ')}: not looked at ({_text(exc)})"


def standing(now: float | None = None) -> Standing:
    """Whether a key of the attested owner was ever pinned at this host, as far as it is known now. Ask
    again at every use: a record that comes, or an attestation that runs out, changes it. Never raises."""
    at = time.time() if now is None else now
    try:
        owner = ownerkeys._owner()
        _keep_note()
    except Exception as exc:  # noqa: BLE001 — as in _ask
        return Standing(UNSURE, f"the owner cannot be looked at ({_text(exc)})", "")
    doubt: Said | None = None
    for check in _CHECKS:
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
