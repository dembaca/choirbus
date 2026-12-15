"""The host's pin: the key of its own person, the owner (ADR-024 points 1 and 2, RT-6.52).

A host **pins** when `trust.json`, or the mark `trust.pinned` beside it, is in the host's
settings directory (`~/.config/choirbus/`, the home from the user database, not `$HOME`). On a
pinned host the pins alone say who is trusted: neither `CB_TRUSTED_HUMANS` nor the login
service's attestation adds a person or moves a trusted anchor to another, and an approval that
is not signed approves nothing (ADR-022 point 5; the gate is in `nats_port` and `server`). A host
with neither file is unpinned and runs as before.

**Fail closed.** With the mark or the file there, a file that is missing, unreadable, not this
user's alone, a link, too big, or does not decode leaves nobody trusted (`State.problem` says
why): never back to names. Only `choirbus-trust reset`, at the terminal, takes the mark away.

**The server only reads.** Whatever the server could write may only take trust away; the file
and the mark are written by `choirbus-trust` (`trustcmd.py`), in the person's own shell on the
host's side, never in a sandbox. `State.writable` lists what this process could write (the file,
the mark or their folder): then the pins protect against nobody that process runs as, and
`bus_info` says so.

The file is `{"form": 1, "pins": [...]}`. Since 0.123.0 a host pins its owner only: inviting
other persons is gone (ADR-024's amendment of 2026-12-15). The form stays 1 and is read as
strictly as before, so a host that pinned other persons under 0.119.0 to 0.122.0 does not fail
closed; their pins are read and **not kept**: they are in no `State.pins`, trust nobody, and
the next write of `choirbus-trust` leaves them out. `State.ignored` counts them. What the file
holds per pin beyond the owner's (`owner`, `classes`, `agents`, `homes`, `invitation`) is
written with the owner's fixed values, so an older host reads it too.
"""
from __future__ import annotations

import errno
import os
import stat
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from . import joinfile, signedobj
from .served import Refused
from .keystore import under_corral

FORM = 1
FILE = "trust.json"
MARK = "trust.pinned"
FILE_MAX = 256 * 1024
MAX_KEYS = 8  # point 1: one to eight keys a pin
MAX_PINS = 256
MAX_REMOVED = 1024  # the removal notes the file holds (point 7)

_Check = signedobj.Check


def _digest_or_empty(v: Any) -> None:
    if v != "":
        signedobj._hex64(v)


_PIN: dict[str, _Check] = {
    "anchor": signedobj._str(128),
    "name": signedobj._str(128),  # display only (point 1)
    "owner": lambda v: _is_bool(v),
    "keys": signedobj._list(signedobj.KEY, 1, MAX_KEYS),
    "classes": signedobj._list(signedobj._enum(*signedobj.CLASSES), 1, 3),
    "agents": signedobj._list(signedobj._str(128), 0, 32),
    "homes": signedobj._list(signedobj._str(128), 0, 32),
    "until": signedobj._int(),
    "confirmed": signedobj._int(),
    "invitation": _digest_or_empty,
}


def _is_bool(v: Any) -> None:
    if not isinstance(v, bool):
        raise signedobj.SignedObjectError("schema", "a boolean is needed")


@dataclass(frozen=True)
class Pin:
    """The owner on this host (ADR-024 point 1): every class, all of the host's agents."""

    anchor: str
    name: str
    keys: tuple[Mapping[str, str], ...]  # cred, pub, alg, label of each key
    until: int
    confirmed: int
    # the credential ids that count for approvals (RT-6.55); None: every key does (a pin of
    # `choirbus-trust`, or a fixed pin). Following counts every key of the pin.
    approves: frozenset[str] | None = None

    def live(self, now: float) -> bool:
        return self.until > now


@dataclass(frozen=True)
class State:
    """What the host's settings directory says about pins.

    - `pinned`: the mark or the file is there; the pins are then the only trust.
    - `pins`: the owner's pin, at most one (empty with a `problem`).
    - `ignored`: how many pins of other persons the file still holds from 0.119.0 to 0.122.0;
      they trust nobody and leave the file at its next write.
    - `problem`: why nobody is trusted although the host pinned, '' when all is well.
    - `hidden`: under corral the directory is not visible, so whether the host pinned cannot be
      told; treated as unpinned. The advice to grant the directory read-only is shown by the
      console's pages (0.120.0) and, since 0.123.0, by `bus_info.trust.hidden`.
    - `writable`: what this process could write of the file, the mark and their folder."""

    pinned: bool = False
    pins: tuple[Pin, ...] = ()
    rp: str = ""  # the console's WebAuthn relying party id and web origin the host pinned
    origin: str = ""  # (ADR-022 point 5), with the owner's first key (ADR-024 point 3)
    # a mappingproxy is unhashable: Python 3.11's dataclasses refuse it as a default
    removed: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))  # anchor -> `iat` of the latest removal (point 7)
    problem: str = ""
    hidden: bool = False
    writable: tuple[str, ...] = ()
    ignored: int = 0

    def trusted(self, now: float | None = None) -> dict[str, str]:
        """{anchor: name} of who is trusted now: the owner while their pin is live, nobody on a
        problem. Never a person another pin of the file names (`ignored`)."""
        at = time.time() if now is None else now
        return {p.anchor: p.name for p in self.pins if p.live(at)} if self.pinned and not self.problem else {}


UNPINNED = State()


def _decode_removed(removed: Any) -> Mapping[str, int]:
    if not isinstance(removed, dict) or len(removed) > MAX_REMOVED:
        raise signedobj.SignedObjectError("schema", "removed is a list of anchors with a time")
    for anchor, iat in removed.items():
        signedobj._str(128)(anchor)
        signedobj._int()(iat)
    return MappingProxyType(dict(removed))


def _check_pin(p: Any) -> None:
    signedobj._fit(p, _PIN)
    creds = [k["cred"] for k in p["keys"]]
    if len(set(creds)) != len(creds):
        raise signedobj.SignedObjectError("schema", "a key twice for one person")


def _decode_pins(pins: Any) -> tuple[tuple[Pin, ...], int]:
    """(the owner's pin, how many pins of other persons were left out). Every pin of the file is
    checked as form 1 always was, the others' too: a file that was never a valid one still
    fails closed. Only the owner's is kept."""
    if not isinstance(pins, list) or len(pins) > MAX_PINS:
        raise signedobj.SignedObjectError("schema", f"at most {MAX_PINS} pins")
    for p in pins:
        _check_pin(p)
    for what, values in (("a person pinned twice", [p["anchor"] for p in pins]),
                         ("a credential pinned for two people", [k["cred"] for p in pins for k in p["keys"]])):
        if len(set(values)) != len(values):
            raise signedobj.SignedObjectError("schema", what)
    owners = [p for p in pins if p["owner"]]
    if len(owners) > 1:
        raise signedobj.SignedObjectError("schema", "more than one owner")
    out = tuple(Pin(p["anchor"], p["name"], tuple(p["keys"]), p["until"], p["confirmed"]) for p in owners)
    return out, len(pins) - len(owners)


def _decode(raw: bytes) -> tuple[str, str, Mapping[str, int], tuple[tuple[Pin, ...], int]]:
    """(rp, origin, removed, (pins, ignored)) of the file's bytes; a SignedObjectError for anything else."""
    data = signedobj.loads(raw)
    if not isinstance(data, dict) or set(data) != {"form", "rp", "origin", "removed", "pins"} \
            or data["form"] != FORM or isinstance(data["form"], bool):
        raise signedobj.SignedObjectError("schema", f"not a trust file of form {FORM}")
    signedobj._str(253, 0)(data["rp"])
    signedobj._str(256, 0)(data["origin"])
    return data["rp"], data["origin"], _decode_removed(data["removed"]), _decode_pins(data["pins"])


def encode_file(state: State) -> bytes:
    """The bytes of `trust.json` for a state (the terminal's write, `choirbus-trust`): form 1 with
    the owner's fixed values for what a pin of another person once chose, and without any pin
    the file held for another person."""
    return signedobj.canonical({
        "form": FORM, "rp": state.rp, "origin": state.origin, "removed": dict(state.removed),
        "pins": [{"anchor": p.anchor, "name": p.name, "owner": True, "keys": list(p.keys),
                  "classes": list(signedobj.CLASSES), "agents": [], "homes": [],
                  "until": p.until, "confirmed": p.confirmed, "invitation": ""}
                 for p in state.pins]})


def _lstat(path: Path) -> os.stat_result | None:
    """The path's lstat, None when it is not there. Any other error (a folder nobody may search,
    an I/O error) is the caller's: `load` fails closed on it."""
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _read_file(path: Path) -> bytes:
    """The file's bytes, opened without following a link, a plain file of this user's alone in a
    directory of this user's that nobody else may write (as joinfile.read)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Refused(f"{FILE} is a link") from None
        raise Refused(f"{FILE} cannot be opened ({joinfile._errname(exc)})") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refused(f"{FILE} is no plain file")
        if info.st_uid != os.getuid():
            raise Refused(f"{FILE} is not this user's")
        if info.st_mode & 0o022:
            raise Refused(f"{FILE} is writable by group or others")
        joinfile._check_dir(path.parent)
        raw = os.read(fd, FILE_MAX + 1)
    finally:
        os.close(fd)
    if len(raw) > FILE_MAX:
        raise Refused(f"{FILE} is over {FILE_MAX} bytes")
    return raw


def _writable(folder: Path) -> tuple[str, ...]:
    out = [str(p) for p in (folder / FILE, folder / MARK, folder) if os.access(p, os.W_OK)]
    return tuple(out)


_cache: tuple[tuple[Any, ...], State] | None = None


def load() -> State:
    """The host's pin state: the environment's fixed pin, a `trust.json` read as one, or the memory of
    the owner's keys, each against the login service's key list record (`ownerkeys.overlay`, RT-6.55);
    what the settings directory says (`load_file`) when none applies."""
    from . import ownerkeys  # it imports this module

    return ownerkeys.overlay(load_file())


def load_file() -> State:
    """The settings directory's own reading, from disk; re-read only when the file or the mark changed
    (its inode, size or time), so the server sees a removal at the terminal at its next look."""
    global _cache
    try:
        folder = joinfile.directory()
    except OSError:  # no home in the user database: no place to pin in
        return UNPINNED
    try:
        mark, file = _lstat(folder / MARK), _lstat(folder / FILE)
        home = os.stat(folder)
    except FileNotFoundError:  # the settings directory is not there: nothing is pinned in it
        _cache = None
        return State(hidden=True) if under_corral() else UNPINNED
    except OSError as exc:
        # a folder nobody may search, an I/O error: whether the host pinned cannot be told. Under
        # corral a path the sandbox was not granted reads so: unpinned, as before. Elsewhere the
        # host trusts nobody until it is looked at (fail closed), never back to names.
        _cache = None
        if under_corral():
            return State(hidden=True)
        return State(True, (), problem=f"the settings directory cannot be read ({joinfile._errname(exc)})")
    if mark is None and file is None:
        _cache = None
        if under_corral() and not joinfile._visible(folder):
            return State(hidden=True)
        return UNPINNED
    # the folder's own mode and owner too: a folder made group-writable later is read again
    sig = (home.st_ino, home.st_mode, home.st_uid, home.st_mtime_ns,
           *((s.st_ino, s.st_size, s.st_mtime_ns, s.st_mode) if s else None for s in (mark, file)))
    if _cache is not None and _cache[0] == sig:
        return _cache[1]
    state = _read(folder, mark is not None, file is not None)
    _cache = (sig, state)
    return state


def _read(folder: Path, has_mark: bool, has_file: bool) -> State:
    writable = _writable(folder)
    if not has_file:
        return State(True, (), problem=f"the mark {MARK} is there but {FILE} is missing", writable=writable)
    try:
        rp, origin, removed, (pins, ignored) = _decode(_read_file(folder / FILE))
    except (Refused, signedobj.SignedObjectError) as exc:
        return State(True, (), problem=f"{FILE}: {exc}", writable=writable)
    return State(True, pins, rp, origin, removed, "", writable=writable, ignored=ignored)


def pinned() -> bool:
    """Whether this host pins (the mark or the file is there): the gate's one question."""
    return load().pinned


def trusted(now: float | None = None) -> dict[str, str]:
    """{anchor: name} of the pinned owner while trusted; {} on an unpinned host."""
    return load().trusted(now)


# What `bus_info` says on a host without a pin (ADR-024 point 9, RT-6.52 step 1): trust still
# comes from names there, and only the person at the host's terminal can pin.
UNPINNED_WARNING = ("this host pins nobody: who is trusted still comes from names (CB_TRUSTED_HUMANS, "
                    "the login service), which an administrator who rebinds a chat account can change. "
                    "Your human registers their passkey in the console's \"Your keys\" page: once the login "
                    "service lists a key, this host is pinned to it without a command here, and only that "
                    "key's owner counts then (RT-6.55, ADR-024 point 3); never you")


def info(now: float | None = None) -> dict[str, Any]:
    """What `bus_info` shows of the pins (ADR-024 point 9): never a key's bytes, only the
    credential label and when it was confirmed. On a host without a pin, the warning that names
    `choirbus-trust init`; under corral with the settings directory not visible, why that cannot
    be told."""
    st = load()
    at = time.time() if now is None else now
    out: dict[str, Any] = {"pinned": st.pinned}
    if st.pinned:
        out["pins"] = [{"anchor": p.anchor, "name": p.name, "owner": True, "until": p.until,
                        "ended": not p.live(at), "confirmed": p.confirmed,
                        "keys": [k["label"] for k in p.keys]} for p in st.pins]
        if st.ignored:
            out["ignored"] = (f"{st.ignored} pin(s) of other persons from before 0.123.0 are in the file and "
                              "trust nobody: inviting other persons is gone (ADR-024)")
    if st.problem:
        out["problem"] = f"{st.problem}: nobody is trusted on this host until the owner's keys are read from the console (RT-6.55)"
    if st.hidden:
        out["hidden"] = ("the settings directory is not visible here, so whether this host pins cannot be "
                         "told: grant ~/.config/choirbus read-only (providers.paths.ro)")
    if st.pinned and st.writable:
        out["writable"] = ("this process can write " + ", ".join(st.writable) + ": the pins protect "
                           "against nobody it runs as (ADR-024 point 2)")
    if not st.pinned and not st.hidden:
        out["warning"] = UNPINNED_WARNING
    from . import ownerkeys  # it imports this module

    if keys := ownerkeys.info(at):
        out["keys"] = keys  # where the owner's keys come from and which count (RT-6.55), never a key's bytes
    return out


def note() -> str:
    """The line a session's start says of the pins (RT-6.52), '' on a host that does not pin or
    whose pins are in order: a pin file that cannot be read (nobody is trusted), or one this
    process could write. Never a key."""
    from . import ownerkeys  # it imports this module

    st = load()
    shown = ownerkeys.info()
    if shown.get("source") == "trust.json" and shown.get("notice"):
        return f"trust: {shown['notice']}"
    if st.problem:
        return f"trust: {st.problem}; nobody is trusted on this host until the owner's key list is read, or the fixed pin or the memory is put right (RT-6.55)"
    if st.pinned and st.writable:
        return "trust: this process can write " + ", ".join(st.writable) + ": the pins protect against nobody it runs as"
    return ""


# --- the terminal's writes (trustcmd), never the server's -----------------------------------

def reset() -> list[str]:
    """Take the pins away (`choirbus-trust reset`, at the terminal only): the file first, then
    the mark, so a failure halfway leaves a host that trusts nobody, never one back on names.
    The names of what was removed."""
    global _cache
    folder = joinfile.directory()
    removed: list[str] = []
    for name in (FILE, MARK):
        try:
            os.unlink(folder / name)
            removed.append(name)
        except FileNotFoundError:
            pass
    _cache = None
    return removed
