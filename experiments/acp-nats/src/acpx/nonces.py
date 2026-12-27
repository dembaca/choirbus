"""The used nonces of signed starts and prompts (ADR-034 point 5), kept on disk across restarts.

Mirrors `choirbus.approvals.NonceStore` without its bindings. One file, `<state-dir>/acp_nonces`,
written through `choirbus.keystore.HostFile` (atomic, fsync, 0600) under an exclusive `flock`. It
holds nonce -> [exp, state]:

- `open`: written before the prompt is forwarded; the agent's response to that request id has not
  passed back yet. `answered(nonce)` marks it once it has.
- `answered`: done. A start is written `answered` at once: there is no response to wait for.

After a restart every entry still `open` from before is `unfinished()`: whether the agent read that
prompt is unknown. A retry of such a word is refused `nonce-unfinished`; any other used nonce
`nonce-spent`. Entries are kept until `exp + 60`, at most 4096; a full store refuses (`nonce-full`),
one that cannot be written refuses (`nonce-store`). A store that cannot be read or does not decode
refuses every word (`nonce-store`) until the file is removed by hand and the host restarted; a host
that finds no file refuses any word signed before `boot + 60` for its first 660 s (`boot-fence`), so
a lost store lets no replay through.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from choirbus.keystore import HostFile, KeyStoreError
from choirbus.signedobj import SignedObjectError

ENTRY = "acp_nonces"
NONCES_MAX = 4096
KEEP_SEC = 60        # kept after `exp`: the skew
FENCE_SEC = 660      # how long a host without a store refuses old words: a word's life and the skew
FENCE_IAT_SEC = 60   # ... namely those with iat < boot + this
LOCK_SEC = 2.0
OPEN, ANSWERED = "open", "answered"
_MAX_BYTES = 512 * 1024  # NONCES_MAX entries fit; a longer file does not decode


def _decode(text: str) -> dict[str, tuple[int, str]]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("acp_nonces does not decode")
    for value in data.values():
        if not (isinstance(value, list) and len(value) == 2 and isinstance(value[0], int)
                and not isinstance(value[0], bool) and value[1] in (OPEN, ANSWERED)):
            raise ValueError("acp_nonces does not decode")
    return {str(k): (v[0], v[1]) for k, v in data.items()}


def _merge(on_disk: dict[str, tuple[int, str]], mine: dict[str, tuple[int, str]]) -> dict[str, tuple[int, str]]:
    """Both, an `answered` winning over an `open`: a file removed while the host runs loses nothing."""
    out = dict(on_disk)
    for nonce, (exp, state) in mine.items():
        if nonce not in out or state == ANSWERED:
            out[nonce] = (exp, state)
    return out


@contextlib.contextmanager
def _flock(directory: Path) -> Iterator[None]:
    """An exclusive lock over load and save, tried for LOCK_SEC. Copied from
    `choirbus.approvals.NonceStore._file_lock` (private there)."""
    fd = -1
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        fd = os.open(directory / (ENTRY + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        end = time.monotonic() + LOCK_SEC
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise OSError("the lock of the used nonces is held") from None
                time.sleep(0.02)
    except OSError:
        if fd >= 0:
            os.close(fd)
        raise
    try:
        yield
    finally:
        os.close(fd)


class NonceStore:
    def __init__(self, directory: Path | str, *, boot: int | None = None) -> None:
        self.directory = Path(directory)
        self._file = HostFile(self.directory)
        self._lock = threading.Lock()
        self.boot = int(time.time()) if boot is None else boot
        self.broken = False  # unreadable or corrupt: refuses everything until removed by hand
        self.fenced = False  # no file at start: the boot fence holds
        self._mem: dict[str, tuple[int, str]] = {}
        self._mine: set[str] = set()       # spent by this process
        self._unfinished: set[str] = set()  # open when this process started
        self._open_store()

    def _open_store(self) -> None:
        try:
            with _flock(self.directory):
                text = self._file.load(ENTRY, _MAX_BYTES)
                if text is None:
                    self.fenced = True
                    return
                self._mem = _decode(text)
        except (OSError, ValueError, KeyStoreError):
            self.broken = True
            return
        self._unfinished = {n for n, (_, state) in self._mem.items() if state == OPEN}

    def _current(self, now: int) -> dict[str, tuple[int, str]]:
        """The live entries, from the file and this process; a file that cannot be read or decoded makes
        the store broken."""
        try:
            text = self._file.load(ENTRY, _MAX_BYTES)
            on_disk = _decode(text) if text is not None else {}
        except (OSError, ValueError, KeyStoreError):
            self.broken = True
            raise SignedObjectError("nonce-store", "the used nonces are unreadable or corrupt") from None
        merged = _merge(on_disk, self._mem)
        return {n: v for n, v in merged.items() if v[0] + KEEP_SEC > now}

    def _usable(self, iat: int, now: int) -> None:
        if self.broken:
            raise SignedObjectError("nonce-store", "the used nonces are unreadable or corrupt: remove by hand")
        if self.fenced and now < self.boot + FENCE_SEC and iat < self.boot + FENCE_IAT_SEC:
            raise SignedObjectError("boot-fence", "signed before this host started without its used nonces")

    def _judge(self, nonce: str, entries: dict[str, tuple[int, str]]) -> None:
        if nonce in entries:
            if entries[nonce][1] == OPEN and nonce in self._unfinished:
                raise SignedObjectError("nonce-unfinished", "spent before a restart, its answer never seen")
            raise SignedObjectError("nonce-spent", "used before")
        if len(entries) >= NONCES_MAX:
            raise SignedObjectError("nonce-full", "the used nonces are full")

    def spend(self, nonce: str, *, iat: int, exp: int, now: int, wait: bool = True) -> None:
        """Spends `nonce` (`open` when `wait`, else `answered`), or raises SignedObjectError with its rule.
        The file is written before this returns, so before the word is forwarded."""
        with self._lock:
            self._usable(iat, now)
            try:
                with _flock(self.directory):
                    entries = self._current(now)
                    self._judge(nonce, entries)
                    entries[nonce] = (exp, OPEN if wait else ANSWERED)
                    self._file.save(ENTRY, json.dumps(entries, sort_keys=True, separators=(",", ":")))
            except (OSError, KeyStoreError):
                raise SignedObjectError("nonce-store", "the used nonces cannot be kept") from None
            self._mem = entries
            self._mine.add(nonce)

    def answered(self, nonce: str, now: int | None = None) -> bool:
        """Marks `nonce` answered: the agent's response to that prompt passed back. False when the file
        could not be written (the entry then stays `open` on disk and a restart reports it)."""
        now = int(time.time()) if now is None else now
        with self._lock:
            if nonce in self._mem:
                self._mem[nonce] = (self._mem[nonce][0], ANSWERED)
            self._unfinished.discard(nonce)
            if self.broken:
                return False
            try:
                with _flock(self.directory):
                    entries = self._current(now)
                    self._file.save(ENTRY, json.dumps(entries, sort_keys=True, separators=(",", ":")))
            except (OSError, KeyStoreError, SignedObjectError):
                return False
            self._mem = entries
            return True

    def unfinished(self, now: int | None = None) -> list[str]:
        """The first 8 characters of each live nonce that was still `open` when this process started:
        for the reply to the next signed start, under the word `unfinished`."""
        now = int(time.time()) if now is None else now
        live = [n for n in self._unfinished
                if n in self._mem and self._mem[n][1] == OPEN and self._mem[n][0] + KEEP_SEC > now]
        return sorted(n[:8] for n in live)
