"""The used nonces (#1473) — stub until 3syn's module lands.

Same interface as 3syn's `nonces.py`: `NonceStore(directory, boot=None)` with `spend(nonce, *, iat,
exp, now, wait)`, `answered(nonce, now=None)` and `unfinished(now=None)`. One file `acp_nonces`
in `directory` holds nonce -> [exp, state], state `open` (spent, the agent's answer not yet
passed back) or `answered`. An entry `open` when the store was opened is unfinished: its retry
is refused `nonce-unfinished`, any other used nonce `nonce-spent`. A store that finds no file
keeps a boot fence as 3syn's does: for its first 660 s it refuses every word with
`iat < boot + 60` (`boot-fence`); only the file lifts it. The stub has no lock, no limit, no
expiry, no broken-file state and does not go through HostFile.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from choirbus.signedobj import SignedObjectError

ENTRY = "acp_nonces"
OPEN, ANSWERED = "open", "answered"
FENCE_SEC, FENCE_IAT_SEC = 660, 60


class NonceStore:  # stub until 3syn's module lands
    def __init__(self, directory: Path | str, *, boot: int | None = None) -> None:
        self.directory = Path(directory)
        self.boot = int(time.time()) if boot is None else boot
        path = self.directory / ENTRY
        self.fenced = not path.exists()
        self._mem: dict[str, list[object]] = json.loads(path.read_text()) if path.exists() else {}
        self._unfinished = {n for n, (_, state) in self._mem.items() if state == OPEN}

    def spend(self, nonce: str, *, iat: int, exp: int, now: int, wait: bool = True) -> None:
        if self.fenced and now < self.boot + FENCE_SEC and iat < self.boot + FENCE_IAT_SEC:
            raise SignedObjectError("boot-fence", "signed before this host started without its used nonces")
        if nonce in self._mem:
            if self._mem[nonce][1] == OPEN and nonce in self._unfinished:
                raise SignedObjectError("nonce-unfinished", "spent before a restart, its answer never seen")
            raise SignedObjectError("nonce-spent", "used before")
        self._mem[nonce] = [exp, OPEN if wait else ANSWERED]
        self._save()

    def answered(self, nonce: str, now: int | None = None) -> bool:
        if nonce in self._mem:
            self._mem[nonce][1] = ANSWERED
        self._unfinished.discard(nonce)
        self._save()
        return True

    def unfinished(self, now: int | None = None) -> list[str]:
        return sorted(n[:8] for n in self._unfinished if self._mem.get(n, [0, ""])[1] == OPEN)

    def _save(self) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.directory / f".{ENTRY}.tmp"
        tmp.write_text(json.dumps(self._mem, sort_keys=True))
        os.replace(tmp, self.directory / ENTRY)
