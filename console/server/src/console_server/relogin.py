"""A new login key after deliveries went missing (#1491, RT-6.43 step 4).

The console also notices a connection that was dead before a renewal: the reader sees a gap in a
consumer's delivery numbers (``dedupe.Dedupe.gap``) and signs in once more (``Relogin``: when) with
a new key, whose consumers deliver the last records anew. All that hangs on a key is one object
(``Login``)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from .dedupe import Dedupe
from .early import Limit

GAP_SETTLE_SEC = 2.0      # a gap seen on a running connection is looked at again after this
EVERY_SEC = 900.0         # one session tries at most one new login in this time


class Login:
    """One login key with all that is named after it. A subscription's callbacks keep the object
    they were made for: what they get for a replaced login is dropped. ``held`` is what a login
    not yet in use has been delivered (None: it is in use, or was)."""

    def __init__(self, key: Any, public_key: str, person: str, presence_subject: str) -> None:
        self.key, self.public_key = key, public_key
        self.login = public_key.lower()
        base = f"deliver.{person}.{self.login}"
        self.deliver_presence = f"{base}.presence"
        self.deliver_stats = f"{base}.stats"
        # #326: the login's goals consumer, once the login service makes one; the
        # person's subscribe right deliver.person.<login>.> covers it already
        self.deliver_goals = f"{base}.goals"
        # #667: the login's askcards consumer, once the login service makes one
        self.deliver_askcards = f"{base}.askcards"
        # the login's prompts consumer (RT-6.43, the permission prompts, read only)
        self.deliver_prompts = f"{base}.prompts"
        self.deliver_notices = f"{base}.notices"
        self.record_subject = f"{presence_subject}.{person}.{self.login}.v1"
        self.presence = Dedupe()
        self.stats = Dedupe()
        self.goals = Dedupe()
        self.askcards = Dedupe()
        self.prompts = Dedupe()
        self.notices = Dedupe()
        self.held: list[tuple[Callable[[Any], None], Any]] | None = None

    def _dedupes(self) -> tuple[Dedupe, ...]:
        return self.presence, self.stats, self.goals, self.askcards, self.prompts, self.notices

    def join(self, conn: int) -> None:
        for seen in self._dedupes():
            seen.join(conn)

    @property
    def gap(self) -> bool:
        """A consumer's delivery numbers have a hole."""
        return any(seen.gap for seen in self._dedupes())

    def wipe(self) -> None:
        if self.key is not None:
            self.key.wipe()
            self.key = None


class Relogin:
    """When one session signs in with a new key: asked for by ``want``, at most one attempt
    (not success) in EVERY_SEC, each with a slot of the process's limit, and remembered until
    then. ``wake`` is called once an attempt is due; ``take`` takes it, at a connect."""

    def __init__(self, limit: Limit, wake: Callable[[], None], every: float = EVERY_SEC) -> None:
        self.limit, self.every = limit, every
        self._wake = wake
        self.wanted = False
        self._due = False
        self._not_before = 0.0
        self._timer: asyncio.TimerHandle | None = None

    def want(self) -> None:
        if not self.wanted:
            self.wanted = True
            self._after(self._not_before - time.monotonic(), self._reserve)

    def take(self) -> bool:
        """Whether this connect is the attempt; if so, the next one is EVERY_SEC away."""
        if not self._due:
            return False
        self.clear()
        self._not_before = time.monotonic() + self.every
        return True

    def clear(self) -> None:
        """Nothing is wanted any more: a new login is in use, or the session ends."""
        self.wanted = self._due = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _after(self, wait: float, then: Callable[[], None]) -> None:
        self._timer = asyncio.get_running_loop().call_later(max(0.0, wait), then)

    def _reserve(self) -> None:
        self._after(self.limit.reserve() or 0.0, self._fire)

    def _fire(self) -> None:
        self._due = True
        self._wake()
