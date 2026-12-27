"""The used nonces of signed starts and prompts (ADR-034 point 5), kept on disk across restarts.

Mirrors `choirbus.approvals.NonceStore` without its bindings. One file, `<state-dir>/acp_nonces`,
written through `choirbus.keystore.HostFile` (atomic, fsync, 0600) under an exclusive `flock`. Its
form is exactly `{"v": 1, "fence_until": <int>, "nonces": {nonce: [exp, state]}}`; a state is:

- `open`: written before the prompt is forwarded; the agent's response to that request id has not
  passed back yet. `answered(nonce)` marks it once it has.
- `answered`: done. A start is written `answered` at once: there is no response to wait for.

After a restart every entry still `open` from before is `unfinished()`: whether the agent read that
prompt is unknown. A retry of such a word is refused `nonce-unfinished`; any other used nonce
`nonce-spent`. Entries are kept until `exp + 60`, at most 4096; a full store refuses (`nonce-full`),
one that cannot be written refuses (`nonce-store`). A store that cannot be read or is not exactly
that form (an empty file and `{}` included) refuses every word (`nonce-store`) until the file is
removed by hand and the host restarted. So does a file that disappears while the host runs: the store
has read or written it at open, so its absence is not a lost store but a corrupt one, and the store
never writes it again (it would hold none of the earlier runs' nonces).

A host that finds no file writes one at once with `fence_until = boot + 660`: until then it refuses
any word signed before `fence_until - 600` (= `boot + 60`) (`boot-fence`), so a lost store lets no
replay through. The end lives in the file, so a host restarted inside the window stays fenced; a
fence is never lowered, only the clock ends it. Nothing in the host skips the fence:
`NonceStore.create_empty` (a store with `fence_until` 0) is for tests.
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
VERSION = 1
_MAX_BYTES = 512 * 1024  # NONCES_MAX entries fit; a longer file does not decode

Entries = dict[str, tuple[int, str]]


def _is_int(value: object) -> bool:
    return type(value) is int  # not a bool, not a float


def _decode(text: str) -> tuple[int, Entries]:
    """(fence_until, entries) of a v1 file; ValueError for anything else."""
    data = json.loads(text)
    if not (isinstance(data, dict) and set(data) == {"v", "fence_until", "nonces"}
            and _is_int(data["v"]) and data["v"] == VERSION and _is_int(data["fence_until"])
            and isinstance(data["nonces"], dict)):
        raise ValueError("acp_nonces is not in its v1 form")
    for value in data["nonces"].values():
        if not (isinstance(value, list) and len(value) == 2 and _is_int(value[0]) and value[1] in (OPEN, ANSWERED)):
            raise ValueError("acp_nonces does not decode")
    return data["fence_until"], {str(k): (v[0], v[1]) for k, v in data["nonces"].items()}


def _encode(fence_until: int, entries: Entries) -> str:
    return json.dumps({"v": VERSION, "fence_until": fence_until, "nonces": entries},
                      sort_keys=True, separators=(",", ":"))


def _merge(on_disk: Entries, mine: Entries) -> Entries:
    """Both, an `answered` winning over an `open`: what another process wrote and what this one spent."""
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


def _read(file: HostFile, directory: Path) -> tuple[int, Entries] | None:
    """The file's (fence_until, entries); None when there is no file. HostFile reads an empty file
    as None: one that exists and gives nothing is corrupt, not lost."""
    text = file.load(ENTRY, _MAX_BYTES)
    if text is None:
        if os.path.lexists(directory / ENTRY):
            raise ValueError("acp_nonces is empty")
        return None
    return _decode(text)


class NonceStore:
    def __init__(self, directory: Path | str, *, boot: int | None = None) -> None:
        self.directory = Path(directory)
        self._file = HostFile(self.directory)
        self._lock = threading.Lock()
        self.boot = int(time.time()) if boot is None else boot
        self.broken = False  # unreadable or corrupt: refuses everything until removed by hand
        self.fence_until = 0  # the boot fence holds while now < this; kept in the file
        self._mem: Entries = {}
        self._mine: set[str] = set()       # spent by this process
        self._unfinished: set[str] = set()  # open when this process started
        self._open_store()

    @classmethod
    def create_empty(cls, directory: Path | str) -> None:
        """For tests: writes a store with no nonces and no fence (`fence_until` 0) where there is none.
        The host never calls it: a host that finds no store fences itself."""
        directory = Path(directory)
        with _flock(directory):
            if os.path.lexists(directory / ENTRY):
                raise FileExistsError(f"{directory / ENTRY} exists")
            HostFile(directory).save(ENTRY, _encode(0, {}))

    def _open_store(self) -> None:
        try:
            with _flock(self.directory):
                found = _read(self._file, self.directory)
                if found is None:  # lost: fence, and keep the fence's end before anything else
                    self.fence_until = self.boot + FENCE_SEC
                    self._file.save(ENTRY, _encode(self.fence_until, {}))
                    return
                self.fence_until, self._mem = found
        except (OSError, ValueError, KeyStoreError):
            self.broken = True
            return
        self._unfinished = {n for n, (_, state) in self._mem.items() if state == OPEN}

    def _current(self, now: int) -> Entries:
        """The live entries, from the file and this process, and the later fence end of both. A file that
        cannot be read or decoded makes the store broken, and so does a missing one: the store read or
        wrote it at open, so it was removed while the host ran, and rewriting it would drop the nonces
        of earlier runs."""
        try:
            found = _read(self._file, self.directory)
            if found is None:
                raise ValueError("acp_nonces disappeared while the host ran")
        except (OSError, ValueError, KeyStoreError):
            self.broken = True
            raise SignedObjectError("nonce-store", "the used nonces are unreadable or corrupt") from None
        fence_until, on_disk = found
        self.fence_until = max(self.fence_until, fence_until)
        merged = _merge(on_disk, self._mem)
        return {n: v for n, v in merged.items() if v[0] + KEEP_SEC > now}

    def fenced(self, now: int) -> bool:
        return now < self.fence_until

    def _usable(self, iat: int, now: int) -> None:
        if self.broken:
            raise SignedObjectError("nonce-store", "the used nonces are unreadable or corrupt: remove by hand")
        if self.fenced(now) and iat < self.fence_until - FENCE_SEC + FENCE_IAT_SEC:
            raise SignedObjectError("boot-fence", "signed before a host started without its used nonces")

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
                    self._usable(iat, now)  # the file's fence may be later than this process's
                    self._judge(nonce, entries)
                    entries[nonce] = (exp, OPEN if wait else ANSWERED)
                    self._file.save(ENTRY, _encode(self.fence_until, entries))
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
                    self._file.save(ENTRY, _encode(self.fence_until, entries))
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
