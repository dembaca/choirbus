"""The host's inbox of signed trust objects (ADR-024 points 3 and 5, RT-6.52 step 10b).

The MCP server reads its home's subject of the `TRUST` stream (`deliver.<name>.trust`) and keeps
each envelope that parses strictly as a file in this folder, nothing more: it never judges, never
writes `trust.json`, its mark or `trust.pending.json`, and trusts nobody by what it kept. The person
runs `choirbus-trust receive --inbox` in their own shell, which judges every file by `pinning`'s
rules against the pins and removes it. The folder lies in the server's own state directory, not in
the settings directory the pins protect, so an agent that can write here gains no right a bus post
does not already give it: a file is one more envelope to judge, and a forged or replayed one is
refused there.

**The folder is the agent's to write, so the person's command trusts nothing about it:** it opens the
folder without following a link and only if it is this user's own closed folder, reads and removes
only files named `<sha256 of their bytes>.cbtrust` (a regular file, opened without following a
link, whose bytes hash to the name), and never touches another name. Bounded: at most `MAX_FILES`
files of at most `MAX_BYTES` bytes. When it is full a new envelope is dropped, except one that only
takes something away (a key removal): that one evicts the oldest file of another kind, so a flood
of junk cannot keep a removal out of the inbox; what it cannot stop is a
flood of well-formed but unsigned key removals, which `choirbus-trust receive` refuses one by one (RT-6.52
step 10b). A file is written whole to a temporary name and linked into place.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from . import pinning, session_file
from .served import Refused
from .signedobj import SignedObjectError

log = logging.getLogger(__name__)

MAX_FILES = 256
MAX_BYTES = 8192  # the carrier's message size (the stream's max_msg_size)
SUFFIX = ".cbtrust"
DIR_NAME = "trust-inbox"
_NAME = re.compile(r"^[0-9a-f]{64}" + re.escape(SUFFIX) + r"$")
# What takes something away and acts at once at the host (RT-6.52 step 9): never kept out by a flood.
ACTING = frozenset({"key-removed"})


@dataclass(frozen=True)
class Item:
    """A kept envelope: the file's name (its hash) and its bytes, already checked against the name."""

    name: str
    raw: bytes


def inbox_dir() -> Path:
    """`trust-inbox` in the host's state directory (the same place for every server of this user)."""
    return session_file.host_state_dir() / DIR_NAME


def _open_dir(path: Path, create: bool = False) -> int | None:
    """The folder as a directory descriptor, opened without following a link, only when it is this
    user's own real directory, closed to group and world; None otherwise (never an error)."""
    try:
        if create:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    if session_file.dir_problem(os.fstat(fd), 0o077):
        os.close(fd)
        return None
    return fd


def _names(fd: int) -> list[str]:
    """The names a file of the inbox may have, oldest first (by time: only the order of judging)."""
    out: list[tuple[float, str]] = []
    for name in os.listdir(fd):
        if not _NAME.match(name):
            continue
        try:
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            out.append((st.st_mtime, name))
    return [n for _, n in sorted(out)]


def _read(fd: int, name: str) -> bytes | None:
    """The file's bytes when it is a regular file of the right size whose bytes hash to its name."""
    try:
        f = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(f).st_mode):
            return None
        with os.fdopen(os.dup(f), "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(f)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() + SUFFIX != name:
        return None
    return raw


def items(path: Path | None = None) -> list[Item]:
    """The kept envelopes, oldest first: only files of a safe folder named by their bytes' hash."""
    fd = _open_dir(path or inbox_dir())
    if fd is None:
        return []
    try:
        out = []
        for name in _names(fd):
            raw = _read(fd, name)
            if raw is not None:
                out.append(Item(name, raw))
        return out
    finally:
        os.close(fd)


def remove(item: Item, path: Path | None = None) -> None:
    """Remove a file once judged: by its name, through the folder's descriptor, never a link's
    target, and only a regular file whose bytes still are the item's."""
    fd = _open_dir(path or inbox_dir())
    if fd is None:
        return
    try:
        if _read(fd, item.name) == item.raw:
            os.unlink(item.name, dir_fd=fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _evict_other_than_acting(fd: int) -> bool:
    for name in _names(fd):
        raw = _read(fd, name)
        try:
            kind = pinning.parse_envelope(raw).kind if raw is not None else ""
        except (Refused, SignedObjectError):
            kind = ""
        if kind not in ACTING:
            try:
                os.unlink(name, dir_fd=fd)
            except OSError:
                continue
            return True
    return False


def put(raw: bytes, path: Path | None = None) -> str:
    """Keep `raw`, one envelope, as a file named by its SHA-256: 'kept', 'known' (the same bytes
    are there) or 'dropped' (no strict envelope, too big, the folder not safe or full). Judges
    nothing about the object's signatures: that is `choirbus-trust receive`'s."""
    if len(raw) > MAX_BYTES:
        return "dropped"
    try:
        kind = pinning.parse_envelope(raw).kind
    except (Refused, SignedObjectError) as exc:
        log.warning("trust inbox: an envelope dropped (%s)", exc)
        return "dropped"
    if kind == "follow":  # RT-6.54: the server reads it itself (follow.py); it pins nothing
        return "dropped"
    fd = _open_dir(path or inbox_dir(), create=True)
    if fd is None:
        log.warning("trust inbox: the folder is not this user's own closed folder; an envelope dropped")
        return "dropped"
    try:
        name = hashlib.sha256(raw).hexdigest() + SUFFIX
        if name in _names(fd):
            return "known"
        if len(_names(fd)) >= MAX_FILES and not (kind in ACTING and _evict_other_than_acting(fd)):
            log.warning("trust inbox: %d envelopes wait for `choirbus-trust receive --inbox`; one dropped", MAX_FILES)
            return "dropped"
        return _write(fd, name, raw)
    finally:
        os.close(fd)


def _write(fd: int, name: str, raw: bytes) -> str:
    """Whole to a temporary name (which no reader lists), then linked into place."""
    tmp = f".tmp-{secrets.token_hex(8)}"
    try:
        f = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=fd)
    except OSError:
        return "dropped"
    try:
        with os.fdopen(f, "wb") as fh:
            fh.write(raw)
        os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        return "kept"
    except FileExistsError:
        return "known"
    except OSError:
        return "dropped"
    finally:
        try:
            os.unlink(tmp, dir_fd=fd)
        except OSError:
            pass
