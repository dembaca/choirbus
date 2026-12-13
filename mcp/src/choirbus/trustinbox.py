"""The host's inbox of signed trust objects (ADR-024 points 3 to 7, RT-6.52 step 10b).

The MCP server reads its home's two subjects of the `TRUST` stream (`deliver.<name>.trust`) and keeps
each envelope that parses strictly as a file in this folder, nothing more: it never judges, never
writes `trust.json`, its mark or `trust.pending.json`, and trusts nobody by what it kept. The person
runs `choirbus-trust receive --inbox` in their own shell, which judges every file by `pinning`'s
rules against the pins and removes it. The folder lies in the server's own state directory, not in
the settings directory the pins protect, so an agent that can write here gains no right a bus post
does not already give it: a file is one more envelope to judge, and a forged or replayed one is
refused there. Bounded: at most `MAX_FILES` files of at most `trustwrite.ENVELOPE_MAX` bytes, a
new one dropped when the folder is full, so a flood fills no disk; a file lives until the person's
command judged it.
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

from . import pinning, session_file, trustwrite
from .served import Refused
from .signedobj import SignedObjectError

log = logging.getLogger(__name__)

MAX_FILES = 256
SUFFIX = ".env"
DIR_NAME = "trust-inbox"


def inbox_dir() -> Path:
    """`trust-inbox` in the host's state directory (the same place for every server of this user)."""
    return session_file.host_state_dir() / DIR_NAME


def _own_dir(path: Path) -> bool:
    """Make the folder (mode 0700) when it is missing and say whether it is this user's own real
    directory, closed to group and world; a link or another's folder is never written to."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return not session_file.dir_problem(os.lstat(path), 0o077)
    except OSError:
        return False


def files(path: Path | None = None) -> list[Path]:
    """The kept envelopes, oldest first: regular files of this folder with the suffix, never a link."""
    path = path or inbox_dir()
    out: list[tuple[float, Path]] = []
    try:
        entries = list(os.scandir(path))
    except OSError:
        return []
    for e in entries:
        try:
            if e.name.endswith(SUFFIX) and e.is_file(follow_symlinks=False):
                out.append((e.stat(follow_symlinks=False).st_mtime, Path(e.path)))
        except OSError:
            continue
    return [p for _, p in sorted(out)]


def put(raw: bytes, path: Path | None = None) -> str:
    """Keep `raw`, one envelope, as a file named by its SHA-256: 'kept', 'known' (the same bytes
    are there) or 'dropped' (no strict envelope, too big, the folder not safe or full). Judges
    nothing about the object's signatures: that is `choirbus-trust receive`'s."""
    path = path or inbox_dir()
    if len(raw) > trustwrite.ENVELOPE_MAX:
        return "dropped"
    try:
        pinning.parse_envelope(raw)
    except (Refused, SignedObjectError) as exc:
        log.warning("trust inbox: an envelope dropped (%s)", exc)
        return "dropped"
    if not _own_dir(path):
        log.warning("trust inbox: %s is not this user's own closed folder; an envelope dropped", path)
        return "dropped"
    if len(files(path)) >= MAX_FILES:
        log.warning("trust inbox: %d envelopes wait for `choirbus-trust receive --inbox`; one dropped", MAX_FILES)
        return "dropped"
    target = path / (hashlib.sha256(raw).hexdigest() + SUFFIX)
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        return "known"
    except OSError:
        return "dropped"
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
    except OSError:
        target.unlink(missing_ok=True)
        return "dropped"
    return "kept"
