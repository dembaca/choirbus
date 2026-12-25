"""The owner's fixed pin (ADR-024, the second amendment of 2026-12-15; RT-6.55).

A person who wants the server side to have no say copies one line from the console's "Your
keys" page: `cbpin1-` and the base64url of the canonical bytes (ADR-022 point 3) of
`{"v":1, "anchor", "rp_id", "origin", "keys":[{"alg", "pk"}]}`. Each key is in its shortest
form: 33 bytes for ES256 (the compressed point), 32 for EdDSA, and for RS256 the modulus of
2048 to 4096 bits with the exponent 65537 alone. No credential id: the host matches a key of the
console's key list record by this form.

It is set by `CB_OWNER_PIN` (the line) or `CB_OWNER_PIN_FILE` (a path to a file holding it);
both set refuse the start, as does a line that does not parse. It is **never served** (the names
are not among the console's served settings) and **never in a join file**. It protects only
out of the agent's reach: an agent that can write the variable can pin its own key, which
counts only while the key list record also lists it (`ownerkeys.py`, always the intersection).

A file is read strictly: this user's own regular file, not a link, not writable by
group or others, at most 16 KiB; under corral the server also refuses a file, or its own
folder, that its process can write or make itself able to write. Folders further up are not
checked (RISK-48). A refused file leaves no key counting.
"""
from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization

from . import signedobj
from .keystore import under_corral
from .signedobj import SignedObjectError

ENV = "CB_OWNER_PIN"
ENV_FILE = "CB_OWNER_PIN_FILE"
PREFIX = "cbpin1-"
MAX_BYTES = 16 * 1024
MAX_KEYS = 8
# the key's shortest form by algorithm: the length in bytes it may have
_LENGTHS = {"ES256": range(33, 34), "EdDSA": range(32, 33), "RS256": range(256, 513)}


class PinError(ValueError):
    """A pin line or file the host refuses. The text never holds the line."""


@dataclass(frozen=True)
class OwnerPin:
    anchor: str
    rp: str
    origin: str
    keys: tuple[tuple[str, bytes], ...]  # (alg, shortest form of the public key)


_SCHEMA: dict[str, signedobj.Check] = {
    "v": signedobj._int(1, 1),
    "anchor": signedobj._str(128),
    "rp_id": signedobj._str(253),
    "origin": signedobj._str(256),
    "keys": signedobj._list(signedobj._obj({"alg": signedobj._enum(*signedobj.ALGS),
                                            "pk": signedobj._bytes(maxlen=1024)}), 1, MAX_KEYS),
}


def encode(pin: OwnerPin) -> str:
    """The line the console shows (and the tests make)."""
    return PREFIX + signedobj.b64u(signedobj.canonical({
        "v": 1, "anchor": pin.anchor, "rp_id": pin.rp, "origin": pin.origin,
        "keys": [{"alg": a, "pk": signedobj.b64u(pk)} for a, pk in pin.keys]}))


def parse(line: str) -> OwnerPin:
    """The pin of a line, or PinError: the prefix, canonical bytes, the schema, each key's length
    for its algorithm and no key twice."""
    text = line.strip()
    if not text.startswith(PREFIX) or len(text) > MAX_BYTES:
        raise PinError("not a pin line: it starts with `cbpin1-` and is at most 16 KiB")
    try:
        raw = signedobj.unb64u(text[len(PREFIX):])
        obj = signedobj.loads(raw, MAX_BYTES)
        if signedobj.canonical(obj) != raw:
            raise SignedObjectError("canonical", "not the canonical bytes")
        signedobj._fit(obj, _SCHEMA)
        keys = tuple((k["alg"], signedobj.unb64u(k["pk"])) for k in obj["keys"])
    except SignedObjectError as exc:
        raise PinError(f"the pin line does not parse ({exc.rule})") from None
    if any(len(pk) not in _LENGTHS[alg] for alg, pk in keys):
        raise PinError("the pin line holds a key of a length its algorithm does not have")
    if len(set(keys)) != len(keys):
        raise PinError("the pin line holds a key twice")
    return OwnerPin(obj["anchor"], obj["rp_id"], obj["origin"], keys)


def shortest(spki: bytes, alg: str) -> bytes | None:
    """The pin's form of a public key (SPKI): None for a key that has no such form (an RS256
    key whose exponent is not 65537) or is no key for the algorithm."""
    try:
        key = signedobj._public_key(spki, alg)
    except SignedObjectError:
        return None
    if alg == "ES256":
        return bytes(key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint))
    if alg == "EdDSA":
        return bytes(key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    nums = key.public_numbers()
    return nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big") if nums.e == 65537 else None


# A handle on a folder to look one name up in it: it needs no right to list the folder, so a grant of
# the file alone still opens (`O_PATH` on Linux, `O_SEARCH` on macOS).
_SEARCH = os.O_DIRECTORY | getattr(os, "O_PATH", getattr(os, "O_SEARCH", os.O_RDONLY))


def _set_flags(fd: int, flags: int) -> None:
    """macOS's `fchflags`, which Python has no function for."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.fchflags(ctypes.c_int(fd), ctypes.c_uint(flags)) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _can_write(name: str, folder_fd: int, fd: int, info: os.stat_result) -> bool:
    """Whether this process can write what `fd` holds (`name` in `folder_fd`; `.` for the folder) or
    can make itself able to: an owner may change the mode, and on macOS the flags (a `uchg` file
    refuses chmod until it is cleared), unless the sandbox forbids it. Each is tried with the value
    already there, so a success changes only the ctime. Only EPERM and EROFS say no; any other
    failure is a PinError."""
    mode = stat.S_IMODE(info.st_mode)
    if os.access(name, os.W_OK, dir_fd=folder_fd):
        return True
    try:
        # `fchmod` refuses a search-only handle, so the folder is named as its own `.`
        if _allowed((lambda: os.chmod(".", mode, dir_fd=folder_fd)) if fd == folder_fd
                    else (lambda: os.chmod(fd, mode))):
            return True
        if sys.platform == "darwin":
            return _allowed(lambda: _set_flags(fd, info.st_flags))
    except OSError as exc:
        raise PinError("it cannot be told whether this process can write the pin file or its folder "
                       f"({errno.errorcode.get(exc.errno or 0, 'error')}): the pin counts nothing") from None
    return False


def _allowed(change: Callable[[], None]) -> bool:
    try:
        change()
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EROFS):
            return False
        raise
    return True


@contextmanager
def _opened(name: str | Path, flags: int, folder_fd: int | None = None) -> Iterator[int]:
    try:
        fd = os.open(name, flags, dir_fd=folder_fd)
    except OSError as exc:
        raise PinError("the pin file is a link" if exc.errno == errno.ELOOP
                       else f"the pin file cannot be opened ({errno.errorcode.get(exc.errno or 0, 'error')})") from None
    try:
        yield fd
    finally:
        os.close(fd)


def _read_file(path: Path) -> str:
    """The file's text, opened without following a link: this user's plain file, closed to group
    and others, at most 16 KiB, in a folder nobody else may write; under corral this process may
    neither write the file or its folder nor make itself able to. The folder is opened first and the
    file in it, and every check is made on those two, never by path again: what is judged is what is
    read, whatever a link further up points at meanwhile."""
    with _opened(path.parent, _SEARCH) as folder_fd, \
            _opened(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, folder_fd) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PinError("the pin file is no plain file")
        if info.st_uid != os.getuid():
            raise PinError("the pin file is not this user's")
        if info.st_mode & 0o022:
            raise PinError("the pin file is writable by group or others")
        folder = os.fstat(folder_fd)
        if folder.st_uid not in (0, os.getuid()) or folder.st_mode & 0o022:
            raise PinError("the pin file's folder is writable by others")
        if under_corral() and (_can_write(path.name, folder_fd, fd, info)
                               or _can_write(".", folder_fd, folder_fd, folder)):
            raise PinError("this process can write the pin file or its folder, or make itself able to: "
                           "the pin protects nothing from it")
        raw = os.read(fd, MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise PinError("the pin file is over 16 KiB")
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        raise PinError("the pin file is no ASCII text") from None


@dataclass(frozen=True)
class Given:
    """What the environment says: no pin (`source` ''), a pin, or why none can be used."""

    pin: OwnerPin | None = None
    problem: str = ""
    source: str = ""  # ENV or ENV_FILE


def _value(env: Mapping[str, str], name: str) -> str:
    return env.get(name, "").strip()


_cache: tuple[tuple[Any, ...], Given] | None = None


def given(environ: Mapping[str, str] | None = None) -> Given:
    """The fixed pin the environment names, or the reason it cannot be read: never a value. A file is
    read again only when its inode, size, mode or time changed."""
    global _cache
    env = os.environ if environ is None else environ
    line, path = _value(env, ENV), _value(env, ENV_FILE)
    sig: tuple[Any, ...] = (line, path)
    if path and not line:
        try:
            st = os.lstat(path)
            sig += (st.st_ino, st.st_size, st.st_mode, st.st_mtime_ns, st.st_uid)
        except OSError:
            pass
    if _cache is not None and _cache[0] == sig:
        return _cache[1]
    got = _given(line, path)
    _cache = (sig, got)
    return got


def _given(line: str, path: str) -> Given:
    if line and path:
        return Given(problem=f"{ENV} and {ENV_FILE} are both set", source=ENV)
    try:
        if line:
            return Given(parse(line), source=ENV)
        if path:
            return Given(parse(_read_file(Path(path))), source=ENV_FILE)
    except PinError as exc:
        return Given(problem=str(exc), source=ENV if line else ENV_FILE)
    except OSError as exc:  # a folder nobody may search, and the like
        return Given(problem=f"the pin file cannot be read ({errno.errorcode.get(exc.errno or 0, 'error')})",
                     source=ENV_FILE)
    return Given()


def check_env(environ: Mapping[str, str] | None = None) -> None:
    """The start's refusal (config.check): both names set, or a line, or a readable file, that
    does not parse. A file that cannot be read is no refusal: nothing counts, with the reason
    in `bus_info`."""
    env = os.environ if environ is None else environ
    got = given(env)
    if got.problem and (got.pin is None) and (
            _value(env, ENV) or "does not parse" in got.problem or "both set" in got.problem):
        raise PinError(f"{got.problem} ({ENV} is never served and never in a join file; see docs/env-names.md)")
