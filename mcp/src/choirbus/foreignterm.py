"""How long a doubt about the setting for foreign requests has lasted (RT-6.63 step 4): the one clock behind each
"at most 15 minutes"."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Iterator
from contextvars import ContextVar

GAP_SEC = 90.0  # three foreignsweep.RETRY_SEC: a held post is judged that often, so a longer silence ended the term
_showing: ContextVar[bool] = ContextVar("foreign_term_showing", default=False)


@contextlib.contextmanager
def showing() -> Iterator[None]:
    """The setting read for display alone (the heartbeat's presence, bus_info): it starts and keeps no term, so an
    outage in which no request was judged takes nothing from the first one after it."""
    token = _showing.set(True)
    try:
        yield
    finally:
        _showing.reset(token)


class Term:
    """One doubt's term: from its first look, for as long as the looks follow one another within GAP_SEC. A look
    after a longer silence starts a new one; more looks never lengthen it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._since: float | None = None  # monotonic
        self._seen = (0.0, 0.0)  # the last look, monotonic and wall

    def waited(self) -> float:
        """The seconds the term has lasted, by the monotonic clock, which nobody sets."""
        now = (time.monotonic(), time.time())
        with self._lock:
            since = self._since if self._since is not None and not self._silent(now) else now[0]
            if not _showing.get():
                self._since, self._seen = since, now
        return now[0] - since

    def _silent(self, now: tuple[float, float]) -> bool:
        """The wall clock beside the monotonic one, which stands still while the machine sleeps."""
        return max(now[0] - self._seen[0], now[1] - self._seen[1]) > GAP_SEC

    def clear(self) -> None:
        """Judged without a doubt: the next one starts anew."""
        with self._lock:
            self._since = None
