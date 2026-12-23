"""A renewal before its time (#1349, RT-6.43 step 4).

A person's credential names the answer subjects of the homes the trust index listed when it
was issued. An agent of theirs, or one that trusts them, in a home that came later shows at
once, but its ask cannot be answered until the next credential. So the reader renews early,
by the same path as the 10-minute renewal: when the fleet shows such a home
(``Trigger.homes_changed``), and, as a safety net, when an answer finds its right missing or
refused (``Trigger.renew_for``).

The login service tells no reader which homes a credential holds, so a home counts as covered
when the console knew it at the moment the credential's own record came. Only the login
service's attestation names a home here, never what an agent states about itself.

A home gets one early renewal until the next scheduled one, whatever came of it (no loop),
and all sessions of the process share one ``Limit``: the login service takes logins at 1 a
second, 30 at once, per source address, and the console's server is one address.
"""
from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

SETTLE_SEC = 2.0          # the attestation is written before the trust index
SESSION_SEC = 30.0        # one session's home-triggered renewals at least this far apart
ANSWER_WAIT_SEC = 5.0     # an answer waits this long at most for the new login's record
IN_FLIGHT_SEC = 3.0       # a replaced connection waits this long at most for a send
GAP_SEC = 4.0             # all sessions together: one early renewal per this,
BURST = 5                 # after this many at once


class _Closing(Protocol):
    def close(self) -> Awaitable[Any]: ...


async def retire(old: _Closing, sending: asyncio.Lock) -> None:
    """Close the connection a renewal replaced, after what is being sent over it, waiting
    IN_FLIGHT_SEC at most: an early renewal often comes while the person answers, and a
    right that was taken away must not last."""
    try:
        await asyncio.wait_for(sending.acquire(), IN_FLIGHT_SEC)
    except asyncio.TimeoutError:
        pass
    else:
        sending.release()
    await old.close()


class Limit:
    """The early renewals of all sessions, spread in time: BURST at once, then one every
    GAP_SEC. A quarter of the login service's refill and a sixth of its burst at most, the
    rest stays for logins and scheduled renewals."""

    def __init__(self, gap: float = GAP_SEC, burst: int = BURST) -> None:
        self.gap, self.burst = gap, burst
        self._tat = 0.0       # when the slots given out so far are used up

    def reserve(self, max_wait: float = math.inf, now: float | None = None) -> float | None:
        """A slot: the seconds to wait for it, or None (nothing taken) when that is over
        `max_wait`."""
        at = time.monotonic() if now is None else now
        tat = max(self._tat, at)
        wait = max(0.0, tat - (self.burst - 1) * self.gap - at)
        if wait > max_wait:
            return None
        self._tat = tat + self.gap
        return wait


class Trigger:
    """One session's early renewals. The reader tells it of each connect (``dialing``), of its
    own record (``issued``), of a connection that stands (``ready``) and of a scheduled
    renewal (``scheduled``); it asks for a renewal by setting ``due``. ``homes`` answers the
    attested homes of the agents that are the person's or trust them."""

    def __init__(self, limit: Limit, homes: Callable[[], set[str]]) -> None:
        self.limit = limit
        self._homes = homes
        self.due = asyncio.Event()
        self.dials = 0                 # connects begun
        self.standing = 0              # the newest connect that reads under its own record
        self._ready = asyncio.Event()
        self._credential: tuple[int, int] | None = None   # (iat, exp) of the record last taken
        self._covered: set[str] | None = None              # None: no record yet
        self._tried: dict[str, int] = {}                   # home: the connect its renewal is
        self._last = -math.inf
        self._task: asyncio.Task[None] | None = None

    def dialing(self) -> int:
        """A connect begins: it serves every renewal asked so far."""
        self.due.clear()
        self.dials += 1
        return self.dials

    def ready(self, dial: int) -> None:
        """The connection of connect `dial` stands and its own record came."""
        self.standing = dial
        event, self._ready = self._ready, asyncio.Event()
        event.set()

    def issued(self, iat: int, exp: int) -> None:
        """The login's own record: a new credential covers the homes known now. The same
        record delivered again (a consumer made anew replays it) changes nothing."""
        if (iat, exp) != self._credential:
            self._credential = (iat, exp)
            self._covered = self._homes()

    def scheduled(self) -> None:
        """A renewal in its time: every home may trigger again."""
        self._tried.clear()

    async def hold(self, closed: "asyncio.Future[None]", rest: float) -> bool:
        """Wait at most `rest` seconds, the time to the scheduled renewal, for the connection's
        end (True) or an early renewal; neither is the scheduled one."""
        due: asyncio.Future[Any] = asyncio.ensure_future(self.due.wait())
        waiting: set[asyncio.Future[Any]] = {due, closed}
        try:
            done, _ = await asyncio.wait(waiting, timeout=rest, return_when=asyncio.FIRST_COMPLETED)
        finally:
            due.cancel()
        if not done:
            self.scheduled()
        return closed in done

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

    def missing(self) -> set[str]:
        """The homes this session's credential does not have and no renewal was asked for."""
        if self._covered is None:
            return set()
        return self._homes() - self._covered - self._tried.keys()

    def delivered(self, subject: str) -> None:
        """A delivery of the presence consumer: only an attestation names a home."""
        if ".attest." in subject:
            self.homes_changed()

    def homes_changed(self) -> None:
        """An attestation came: renew early if it names a home the credential misses."""
        if self._task is not None and not self._task.done():
            return
        if self.missing():
            self._task = asyncio.get_running_loop().create_task(self._renew_early())

    async def _renew_early(self) -> None:
        await asyncio.sleep(SETTLE_SEC)
        if not self.missing():
            return
        await asyncio.sleep(max(0.0, self._last + SESSION_SEC - time.monotonic()))
        if not self.missing():
            return
        await asyncio.sleep(self.limit.reserve() or 0.0)
        homes = self.missing()   # a scheduled renewal may have brought them meanwhile
        if not homes:
            return
        self._last = time.monotonic()
        self._tried.update(dict.fromkeys(homes, self.dials + 1))
        self.due.set()

    async def renew_for(self, home: str, since: int) -> bool:
        """An answer in `home` found no right on the connect `since`: True once a newer
        credential stands, so the answer may go out again; False when `home` is no attested
        home of theirs, had its renewal already, finds no slot or is not there within
        ANSWER_WAIT_SEC."""
        if home not in self._homes():
            return False
        if self.standing > since:
            return True
        deadline = time.monotonic() + ANSWER_WAIT_SEC
        dial = self._tried.get(home)
        if dial is None:
            wait = self.limit.reserve(ANSWER_WAIT_SEC)
            if wait is None:
                return False
            dial = self._tried[home] = self.dials + 1
            # not awaited: a caller that goes away leaves the renewal asked for
            asyncio.get_running_loop().call_later(wait, self._fire, dial)
        elif self.standing >= dial:
            return False         # its renewal came and did not bring the right
        return await self._until_standing(dial, deadline)

    def _fire(self, dial: int) -> None:
        if self.dials < dial:    # else another renewal began meanwhile
            self.due.set()

    async def _until_standing(self, dial: int, deadline: float) -> bool:
        while self.standing < dial:
            try:
                await asyncio.wait_for(self._ready.wait(), max(0.0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                return False
        return True
