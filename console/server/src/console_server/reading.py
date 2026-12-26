"""Whether a login's records arrive from the bus, as the page is told (RT-6.43 step 15, #1520)."""
from __future__ import annotations

import math
import time
from typing import Any

UNREAD_SEC = 10.0          # connects failing this long: the page says it (four in a row, at 0, 1, 3 and 7 s)


class Failing:
    """Since when no connect or renewal of a login went through."""

    def __init__(self) -> None:
        self._since: float | None = None         # monotonic

    def failed(self) -> None:
        """One more failure: the first in a row counts."""
        self._since = self._since or time.monotonic()

    def passed(self) -> None:
        self._since = None

    @property
    def long(self) -> bool:
        return self._since is not None and time.monotonic() - self._since >= UNREAD_SEC


class Pace:
    """The waits before the connects that replace a connection given up (a send's flush got no PONG in time): none
    for the first, then 1 s, doubling up to `cap`, so a slow server is not hammered; none again once `cap` passed
    without one."""

    def __init__(self, cap: float) -> None:
        self._cap = cap
        self._due = False
        self._wait = 0.0
        self._calm_at = -math.inf                # monotonic

    def given_up(self) -> None:
        self._due = True

    def wait(self) -> float:
        """Seconds to wait before the next connect; 0 after a connection that ended by itself."""
        if not self._due:
            return 0.0
        self._due = False
        now = time.monotonic()
        self._wait = 0.0 if now >= self._calm_at else min(max(1.0, self._wait * 2), self._cap)
        self._calm_at = now + self._wait + self._cap
        return self._wait


def _delivers(reader: Any) -> bool:
    """Its own record came and its connection stands: also while a renewal fails, whatever the
    state says, the one before it delivers until its credential ends."""
    if reader.state == "reading":
        return True
    return bool(reader._record.is_set() and reader._nc is not None and not reader._nc.is_closed)


def reads(reader: Any) -> str:
    """`yes`; `wait` for a login or a reconnect under way; `no` once connects have failed for
    UNREAD_SEC, or without the login's own record in time: it may still come; `ended`: only a new
    login reads again. Never the reason. Without a reader (``None``) nothing is read."""
    if reader is None:
        return "no"
    if reader.state.startswith(("refused", "ended")):
        return "ended"
    if _delivers(reader):
        return "yes"
    late = reader.state.startswith("waiting: no record")
    return "no" if late or reader.failing.long else "wait"


def unread_state(reader: Any, state: str) -> str:
    """The `state` a page may give as its reason for showing nothing: plain `reading` as long as
    records arrive, also where `state` says that a renewal fails."""
    return "reading" if reads(reader) == "yes" else state
