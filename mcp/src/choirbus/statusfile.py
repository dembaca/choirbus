"""The status line's file (RT-6.10 step 3): what the session's bus looks like, for Claude Code's
status line, which runs about once a second and must not call anything.

The server writes ``status-sid-<sha1(session id)>.json`` (keyed like its endpoint file,
``session_file.keyed_path``; ``status-<workspace key>.json`` without a session id) into the state
directory, 0600, atomically (``session_file.write_private``): only when a field changed and at most
every MIN_GAP_SEC, and once every BEAT_SEC even when nothing did, so ``written_at`` tells a live
server from a dead one (``cli/choirbus-statusline.sh`` shows ``?`` for a file older than 90 s).
A write that fails is logged at debug and tried again at the next tick; it never breaks the server.

Schema v1: ``v``, ``written_at`` (epoch s), ``name``, ``conn`` (online, connecting, off), ``why``
(one lowercase word or null), ``home`` (``~<name>`` or null), ``crown``, ``agents`` (reachable
agents of the home but this one), ``unread`` (events waiting in the inbox), ``asks`` (own asks
still open), ``last_home_at`` (epoch s of the last post seen in the home, or null) and
``release`` (a newer release's version, or null). Nothing in it is a secret.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import session_file

log = logging.getLogger(__name__)

SCHEMA = 1
MIN_GAP_SEC = 5.0  # a change is written at most this often
BEAT_SEC = 30.0  # the heartbeat: the file is rewritten at least this often
TICK_SEC = 5.0  # how often the server's loop collects the facts

DEFAULTS: dict[str, Any] = {
    "name": "", "conn": "off", "why": None, "home": None, "crown": False, "agents": 0,
    "unread": 0, "asks": 0, "last_home_at": None, "release": None,
}


def path() -> Path:
    """The file of this session: the endpoint file's key with the prefix ``status`` and ``.json``."""
    return session_file.keyed_path("status").with_suffix(".json")


Writer = Callable[[Path, str], None]


class StatusFile:
    """The fields the status line reads, merged by update() and written when due (RT-6.10 step 3)."""

    def __init__(self, where: Callable[[], Path] = path, clock: Callable[[], float] = time.time,
                 writer: Writer = session_file.write_private) -> None:
        self._where, self._clock, self._writer = where, clock, writer
        self._fields: dict[str, Any] = dict(DEFAULTS)
        self._written: dict[str, Any] | None = None  # the fields last written; None: none yet
        self._at = 0.0  # when they were written (clock)

    def fields(self) -> dict[str, Any]:
        return dict(self._fields)

    def update(self, **fields: Any) -> bool:
        """Merge the known fields (others are ignored) and write when due; True when written."""
        self._fields.update({k: v for k, v in fields.items() if k in DEFAULTS})
        return self.flush()

    def _due(self, now: float) -> bool:
        if self._written is None:
            return True
        gap = now - self._at
        if gap < 0:  # the clock went back: write, so written_at is not in the future
            return True
        return gap >= (MIN_GAP_SEC if self._fields != self._written else BEAT_SEC)

    def flush(self) -> bool:
        """Write the file when a field changed (MIN_GAP_SEC since the last write) or for the
        heartbeat (BEAT_SEC); True when written. A failure is logged at debug only."""
        now = self._clock()
        return self._due(now) and self._write(now)

    def stopped(self) -> bool:
        """The server's end: off, why "stopped", written at once (no throttle), so the status
        line does not show a stopped server as on the bus until its file is 90 s old."""
        self._fields.update(conn="off", why="stopped", crown=False, agents=0)
        return self._write(self._clock())

    def moved(self, old: Path) -> bool:
        """The session id changed (RT-6.60): the fields at once under the new name, then the old
        file goes, so the status line finds this server under the new id only."""
        written = self._write(self._clock())
        if old != self._where():
            try:
                old.unlink(missing_ok=True)
            except OSError as exc:
                log.debug("old status file not removed: %s", type(exc).__name__)
        return written

    def _write(self, now: float) -> bool:
        body = {"v": SCHEMA, "written_at": int(now), **self._fields}
        try:
            self._writer(self._where(), json.dumps(body, separators=(",", ":")) + "\n")
        except Exception as exc:  # noqa: BLE001 — the status line's file never breaks the server
            log.debug("status file not written: %s", type(exc).__name__)
            return False
        self._written, self._at = dict(self._fields), now
        return True


async def run(collect: Callable[[], Awaitable[dict[str, Any]]], status: StatusFile,
              every: float = TICK_SEC) -> None:
    """The server's loop: collect the facts every `every` seconds and hand them to `status`,
    which writes when due. A collect that fails still lets the heartbeat write."""
    while True:
        try:
            status.update(**await collect())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a status line, never in the way
            log.debug("status file: facts not read: %s", type(exc).__name__)
            status.flush()
        await asyncio.sleep(every)
