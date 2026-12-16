"""The terminal's writes of the host's pin and of the new keys waiting for the owner (ADR-024 point 2,
RT-6.52): only `choirbus-trust` imports this module, run by the person in their own shell on the host's
side, never inside a sandbox; the MCP server reads the pins (`trust.py`) and never writes them.

Two files in the settings directory: `trust.json` with its mark (`trust.py`), and `trust.pending.json`,
the **store**: the envelopes of the owner's new keys (`key-added`) waiting for their yes at the host
(point 5). The store holds the signed objects as they came; what a waiting key shows the owner is read
from them again at each look, never from a note beside them.

The store keeps form 1, `{"form": 1, "invitations": [], "items": [...]}`, so that `choirbus-trust` of
0.122.0 still reads it after a downgrade; its `invitations` are always written empty and never read.
A file of 0.119.0 to 0.122.0 also held invitations to other persons and their acceptances: an
acceptance among its items is of no known kind any more, so the next look drops it and nothing of it
is ever pinned (ADR-024's amendment of 2026-12-15). Form 2 (`{"form": 2, "items": [...]}`), which
builds of the 0.123.0 release branch wrote for a few hours, is read too.
"""
from __future__ import annotations

import fcntl
import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import joinfile, signedobj, trust
from .served import Refused

STORE = "trust.pending.json"
LOCK = "trust.lock"
STORE_FORM = 1
# The keys of each form the reader takes; form 1's `invitations` are never read (they invited other persons).
_STORE_KEYS = {1: {"form", "invitations", "items"}, 2: {"form", "items"}}
STORE_MAX = 1024 * 1024
MAX_ENTRIES = 256
ENVELOPE_MAX = 32 * 1024


@dataclass(frozen=True)
class Store:
    """The envelopes that wait for the owner's yes at the host (`key-added`), as the raw bytes of
    each envelope."""

    items: tuple[bytes, ...] = ()


def _folder() -> Path:
    folder = joinfile.directory()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.stat(folder).st_uid == os.getuid():
        os.chmod(folder, 0o700)
    joinfile._check_dir(folder)
    return folder


def _atomic(folder: Path, name: str, body: bytes) -> None:
    tmp = folder / f".{name}.{os.getpid()}.{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        try:
            os.write(fd, body)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, folder / name)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextmanager
def locked() -> Iterator[None]:
    """An exclusive lock on the settings folder's `trust.lock` for a read-change-write of the pins
    or the store, by one `choirbus-trust` run at a time. Never held across a prompt: the person's yes
    comes first, and under the lock the state is read again (`fresh_state`), so what another run
    applied meanwhile (a removal, above all) is never written over."""
    fd = os.open(_folder() / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing releases the lock


def fresh_state() -> trust.State:
    """The pins as they are on disk now, not as an earlier look cached them."""
    trust._cache = None
    return trust.load_file()


def write_state(state: trust.State) -> None:
    """The pins to disk: the mark first, then the file by one rename, so a write that fails halfway
    leaves a host that trusts nobody, never one back on names."""
    folder = _folder()
    mark = folder / trust.MARK
    if not mark.exists():
        fd = os.open(mark, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, b"this host pins: the pins alone say who is trusted (ADR-024)\n")
        finally:
            os.close(fd)
    _atomic(folder, trust.FILE, trust.encode_file(state))
    trust._cache = None  # the next look reads what was written


def _read_bytes(path: Path) -> bytes | None:
    """The store file's bytes, None when there is none; Refused for one that is a link, not this
    user's alone or unreadable."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(f"{STORE} cannot be opened ({joinfile._errname(exc)})") from None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise Refused(f"{STORE} is not this user's alone")
        return os.read(fd, STORE_MAX + 1)
    finally:
        os.close(fd)


def read_store() -> Store:
    """The store; empty when there is none. A Refused for one that is a link, not this user's, too
    big or not of its form (a host that cannot read it holds nothing waiting)."""
    raw = _read_bytes(joinfile.directory() / STORE)
    if raw is None:
        return Store()
    try:
        data = signedobj.loads(raw, STORE_MAX)
        form = data.get("form") if isinstance(data, dict) else None
        if not isinstance(form, int) or isinstance(form, bool) or form not in _STORE_KEYS \
                or set(data) != _STORE_KEYS[form] or not isinstance(data["items"], list):
            raise signedobj.SignedObjectError("schema", "not a store of form 1 or 2")
        items = [signedobj.unb64u(x) for x in data["items"]]
    except (signedobj.SignedObjectError, TypeError) as exc:
        raise Refused(f"{STORE}: {exc}") from None
    if len(items) > MAX_ENTRIES or any(len(e) > ENVELOPE_MAX for e in items):
        raise Refused(f"{STORE} holds too much")
    return Store(tuple(items))


def write_store(store: Store) -> None:
    body = signedobj.canonical({"form": STORE_FORM, "invitations": [],
                                "items": [signedobj.b64u(e) for e in store.items]})
    _atomic(_folder(), STORE, body)
