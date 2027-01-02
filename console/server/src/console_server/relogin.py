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
from .early import Limit, PersonCap
from .owntrust import OwnTrust

GAP_SETTLE_SEC = 2.0      # a gap seen on a running connection is looked at again after this
EVERY_SEC = 900.0         # one session tries at most one new login in this time
REFUSED_PAUSE_SEC = 60.0  # after a refused new login, no other one in the process for this long


class Login:
    """One login key with all that is named after it. A subscription's callbacks keep the object
    they were made for: what they get for a replaced login is dropped. ``held`` is what a login
    not yet in use has been delivered (None: it is in use, or was)."""

    def __init__(self, key: Any, public_key: str, person: str, presence_subject: str,
                 trust_subject: str) -> None:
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
        # the answers of the console's requests (#796): one wildcard under the login's own
        # deliver right, not one subscription per request — with the login's consumers
        # (and the trust consumer, #1595) and this wildcard an operator holds eight
        # deliver subjects, and the thread reads' own come on top (maxPersonSubs ten)
        self.deliver_req = f"{base}.req.>"
        # from 0.134.0 the login's trust consumer: what the person signed, read back (#1595, RT-6.52 step 10d)
        self.deliver_trust = f"{base}.trust"
        self.own_trust = OwnTrust(trust_subject)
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
        self.own_trust.join(conn)    # its own numbering: a hole there is the Manage page's "Try again"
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
    (not success) in EVERY_SEC, each with a slot of the process's limit and within the person's
    cap, and remembered until then. ``still`` says whether it is still needed, asked before each
    step. ``wake`` is called once an attempt is due; ``take`` takes it, at a connect."""

    def __init__(self, limit: Limit, persons: PersonCap, person: str, wake: Callable[[], None],
                 still: Callable[[], bool], every: float = EVERY_SEC) -> None:
        self.limit, self.persons, self.person, self.every = limit, persons, person, every
        self._wake, self._still = wake, still
        self.wanted = False
        self._due = False
        self._not_before = 0.0
        self._timer: asyncio.TimerHandle | None = None

    def want(self) -> None:
        if not self.wanted:
            self.wanted = True
            self._after(self._not_before - time.monotonic(), self._reserve)

    @property
    def due(self) -> bool:
        """An attempt is due: the next connect is to take it."""
        return self._due

    def refused(self) -> None:
        """The login service refused a new login: it costs the console's address more than a
        connect, so the whole process pauses."""
        self.limit.hold(REFUSED_PAUSE_SEC)

    def take(self) -> bool:
        """Whether this connect is the attempt; if so, the next one is EVERY_SEC away."""
        if not self._due or self._not_now():
            return False
        self.clear()
        self.persons.take(self.person)
        self._not_before = time.monotonic() + self.every
        return True

    def clear(self) -> None:
        """Nothing is wanted any more: a new login is in use, or the session ends."""
        self.wanted = self._due = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _not_now(self) -> bool:
        """Drop what is no longer needed; wait out the person's cap. True: not this time."""
        if not self._still():
            self.clear()
            return True
        wait = self.persons.wait(self.person)
        if wait <= 0:
            return False
        self._due = False
        self._after(wait, self._reserve)
        return True

    def _after(self, wait: float, then: Callable[[], None]) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = asyncio.get_running_loop().call_later(max(0.0, wait), then)

    def _reserve(self) -> None:
        if not self._not_now():
            self._after(self.limit.reserve() or 0.0, self._fire)

    def _fire(self) -> None:
        if time.monotonic() < self.limit.held:   # a refusal since the slot was given out
            self._reserve()
        elif not self._not_now():
            self._due = True
            self._wake()
