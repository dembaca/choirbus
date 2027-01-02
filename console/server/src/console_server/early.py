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

A home gets one early renewal per right until the next scheduled one, whatever came of it
(no loop): one for the answer right, and one of its own for the trust right of a home of the
person's own agents (#1812, ``Trigger.renew_right``), which what the answer right tried does
not use up. All sessions of the process share two limits (``Limits``), one for the home-triggered
renewals and one for the safety net's, so an agent that trusts many people cannot use up what
an answer needs: the login service takes logins at 1 a second, 30 at once, per source address,
and the console's server is one address.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

log = logging.getLogger("console.nats")

SETTLE_SEC = 2.0          # the attestation is written before the trust index
SESSION_SEC = 30.0        # one session's home-triggered renewals at least this far apart
ANSWER_WAIT_SEC = 5.0     # an answer waits this long at most for the new login's record
IN_FLIGHT_SEC = 3.0       # a replaced connection waits this long at most for a send
DRAIN_SEC = 2.0           # and then this long for the processing of what has arrived on it
GAP_SEC = 4.0             # all sessions together, each limit: one early renewal per this,
BURST = 5                 # after this many at once


class _Closing(Protocol):
    @property
    def is_closed(self) -> bool: ...

    def drain(self) -> Awaitable[Any]: ...

    def close(self) -> Awaitable[Any]: ...


async def retire(old: "_Closing | None", sending: asyncio.Lock) -> None:
    """Close the connection a renewal replaced, after what is being sent over it, waiting
    IN_FLIGHT_SEC at most: an early renewal often comes while the person answers, and a
    right that was taken away must not last. Then what has arrived on it is processed
    (``_drain``, DRAIN_SEC at most): the login service writes a renewal's record while it
    authorizes the new connect, so it may come over the old connection only (#1453).
    Closed as well when a wait is cancelled (a logout meanwhile)."""
    if old is None or old.is_closed:
        return
    try:
        try:
            await asyncio.wait_for(sending.acquire(), IN_FLIGHT_SEC)
            sending.release()
        except asyncio.TimeoutError:
            pass
        await _drain(old)
    finally:
        await close(old)


async def _drain(old: "_Closing") -> None:
    """Unsubscribe `old` and wait until its callbacks have had all the server sent it before
    (nats-py's drain; a plain close drops what is not yet processed), DRAIN_SEC at most.
    The drain runs as a task of its own: nats-py's swallows a cancel, and a logout's must
    come through."""
    draining = asyncio.ensure_future(old.drain())
    draining.add_done_callback(_drained)
    try:
        await asyncio.wait({draining}, timeout=DRAIN_SEC)
    finally:
        if not draining.done():
            log.warning("console: a replaced connection was closed before all it got was processed")
            draining.cancel()


def _drained(task: "asyncio.Future[Any]") -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.warning("console: a replaced connection was not drained (%s)", type(exc).__name__)


async def close(old: "_Closing | None") -> None:
    """Close a replaced connection; a second cancel does not cut the close short."""
    if old is not None and not old.is_closed:
        await asyncio.shield(old.close())


async def renew_for_answer(reader: Any, home: str) -> bool:
    """The session's credential names no answer right: renew early, once per home. True when
    a newer credential stands; its record says whether it has the right."""
    trigger: Trigger | None = getattr(reader, "early", None)
    if trigger is None:
        return False
    return await trigger.renew_for(home, trigger.standing)


def renewal_pending(reader: Any, home: str) -> bool:
    """A renewal that may bring the right in `home` is still to come (``Trigger.pending``)."""
    trigger: Trigger | None = getattr(reader, "early", None)
    return trigger is not None and trigger.pending(home)


WISH_GAP_SEC = 8.0          # the refused wishes' own limit (RT-6.70), half of each other one
WISH_BURST = 3


async def renew_for_right(reader: Any, home: str) -> bool:
    """The session's credential names no trust right in `home` (#1812), a home of the person's
    own agents: renew early, once per home. True when a newer credential stands — the login
    service read the trust index at its issue, so it carries the right; whether it does the
    caller reads from the login service's word of the person's agents against its issue time."""
    trigger: Trigger | None = getattr(reader, "early", None)
    if trigger is None:
        return False
    return await trigger.renew_right(home)


class Limit:
    """Early renewals of all sessions, spread in time: BURST at once, then one every
    GAP_SEC: a quarter of the login service's refill and a sixth of its burst at most."""

    def __init__(self, gap: float = GAP_SEC, burst: int = BURST) -> None:
        self.gap, self.burst = gap, burst
        self._tat = 0.0       # when the slots given out so far are used up
        self.held = 0.0       # no slot before this (monotonic)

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

    def hold(self, sec: float, now: float | None = None) -> None:
        """No slot for `sec` seconds, and none saved up for after."""
        at = time.monotonic() if now is None else now
        self.held = max(self.held, at + sec)
        self._tat = max(self._tat, self.held + (self.burst - 1) * self.gap)


class PersonCap:
    """At most ``most`` in ``window`` seconds for one person, over all their sessions."""

    def __init__(self, most: int = 2, window: float = 900.0) -> None:
        self.most, self.window = most, window
        self._taken: dict[str, list[float]] = {}

    def wait(self, person: str, now: float | None = None) -> float:
        """The seconds until `person` may take another; 0.0 when now."""
        at = time.monotonic() if now is None else now
        for who, times in list(self._taken.items()):
            times[:] = [t for t in times if t + self.window > at]
            if not times:
                del self._taken[who]
        times = self._taken.get(person, [])
        return 0.0 if len(times) < self.most else times[-self.most] + self.window - at

    def take(self, person: str, now: float | None = None) -> None:
        self._taken.setdefault(person, []).append(time.monotonic() if now is None else now)


class Limits:
    """The process's limits, shared by all sessions: ``home`` for the renewals an
    attestation asks for, ``answer`` for the safety net's, ``relogin`` for the new logins after
    missing deliveries (``relogin.Relogin``; each is replayed in full, so they are spread
    further), with ``persons`` for how many of those one person's sessions get (a login counts
    against the person's limit at the login service while its consumers last). ``home``,
    ``answer`` and ``relogin`` together stay at 0.6 of the login service's refill and 0.4 of its
    burst, the rest for logins and scheduled renewals. ``wish``, for a refused role wish
    (RT-6.70), is apart: WISH_BURST (3) at once, then one every WISH_GAP_SEC (8 s)."""

    def __init__(self, home: Limit | None = None, answer: Limit | None = None,
                 wish: Limit | None = None, relogin: Limit | None = None) -> None:
        self.home = home or Limit()
        self.answer = answer or Limit()
        self.wish = wish or Limit(WISH_GAP_SEC, WISH_BURST)   # apart, so wishes take no answer's slot
        self.relogin = relogin or Limit(gap=10.0, burst=2)
        self.persons = PersonCap()


class Trigger:
    """One session's early renewals. The reader tells it of each connect (``dialing``), of its
    own record (``issued``), of a connection that stands (``ready``) and of a scheduled
    renewal (``scheduled``); it asks for a renewal by setting ``due``. ``homes`` answers the
    attested homes of the agents that are the person's or trust them."""

    def __init__(self, limits: Limits, homes: Callable[[], set[str]]) -> None:
        self.limits = limits
        self._homes = homes
        self.due = asyncio.Event()
        self.dials = 0                 # connects begun
        self.standing = 0              # the newest connect that reads under its own record
        self._ready = asyncio.Event()
        self._credential: tuple[int, int] | None = None   # (iat, exp) of the record last taken
        self._covered: set[str] | None = None              # None: no record yet
        self._tried: dict[str, int] = {}                   # home: the connect its renewal is
        self._wished: dict[tuple[str, str], int] = {}      # (home, agent) a wish renewed for: the connect
        # the same for the trust right (#1812), a list of its own: a home whose answer right
        # had its renewal, or got none, may still be renewed once for the trust right
        self._tried_right: dict[str, int] = {}
        # the homes seen covered by the trust right (#1812): once covered, a home stays it
        # while the login service lists it, for `last_login` names each renewal of an agent's
        # credential, so comparing it anew would wrongly unset a long-granted home
        self.right_homes: set[str] = set()
        # the open homes without an agent of the person's (#1902), each with the connect that stood
        # when the session first saw it; None: no list was seen yet
        self._open_seen: dict[str, int] | None = None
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

    def owed(self) -> bool:
        """A renewal asked for that no connection has stood for yet."""
        return any(dial > self.standing for asked in (self._tried, self._wished, self._tried_right)
                   for dial in asked.values())

    def scheduled(self) -> None:
        """A renewal in its time: every home may trigger again."""
        self._tried.clear()
        self._wished.clear()
        self._tried_right.clear()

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
        return self._unasked(self._homes())

    def _unasked(self, homes: set[str]) -> set[str]:
        if self._covered is None:
            return set()
        return homes - self._covered - self._tried.keys()

    def pending(self, home: str) -> bool:
        """A renewal that may bring `home` is still to come: `home` is an attested home of
        theirs and none asked for it has stood yet (on its way, waiting for its turn, or
        with no slot so far)."""
        if home not in self._homes():
            return False
        dial = self._tried.get(home)
        return dial is None or self.standing < dial

    def delivered(self, home: str) -> None:
        """An attestation just delivered names `home` for this person ("" for none): renew
        early if the credential misses it. Only this one is checked here, not all of them:
        a delivery costs the same however many agents there are."""
        if not self._unasked({home} - {""}):
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.get_running_loop().create_task(self._renew_early())

    async def _renew_early(self) -> None:
        await asyncio.sleep(SETTLE_SEC)
        if not self.missing():
            return
        await asyncio.sleep(max(0.0, self._last + SESSION_SEC - time.monotonic()))
        if not self.missing():
            return
        await asyncio.sleep(self.limits.home.reserve() or 0.0)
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
            wait = self.limits.answer.reserve(ANSWER_WAIT_SEC)
            if wait is None:
                return False
            dial = self._tried[home] = self.dials + 1
            # not awaited: a caller that goes away leaves the renewal asked for
            asyncio.get_running_loop().call_later(wait, self._fire, dial)
        elif self.standing >= dial:
            return False         # its renewal came and did not bring the right
        return await self._until_standing(dial, deadline)

    async def renew_for_wish(self, home: str, agent: str, since: int) -> bool:
        """A wish for `agent` found no right on the connect `since` (the agent may have started after
        it, RT-6.70): True once a newer credential stands. At most one renewal per (home, agent) until
        the next scheduled one, under the wishes' own limit."""
        if home not in self._homes():
            return False
        if self.standing > since:
            return True
        deadline = time.monotonic() + ANSWER_WAIT_SEC
        asked = self._wished.get((home, agent))
        if asked is not None:   # a second wish waits for the renewal the first asked for, as `renew_for` does
            return False if self.standing >= asked else await self._until_standing(asked, deadline)
        wait = self.limits.wish.reserve(ANSWER_WAIT_SEC)
        if wait is None:
            return False
        dial = self._wished[(home, agent)] = self.dials + 1
        asyncio.get_running_loop().call_later(wait, self._fire, dial)
        return await self._until_standing(dial, deadline)

    @property
    def credential_iat(self) -> int | None:
        """When the login's own record that stands was issued (#1812): the caller compares it
        with the login service's word of the person's agents, both its own clock."""
        return self._credential[0] if self._credential is not None else None

    def open_covered(self, homes: set[str]) -> set[str]:
        """Those of `homes`, the open homes without an agent of the person's that the login service
        gives the trust right for (#1902), which this session's credential names. Nothing tells when
        a person came to a home, so the homes of the first list the session saw count as older than
        its credential (it reads them right after the login), and one seen later is covered once a
        newer credential stands. Wrong only for a home that came between the login and that first
        read: NATS refuses the publish there, which the page shows as it is."""
        first = self._open_seen is None
        seen = self._open_seen = {h: d for h, d in (self._open_seen or {}).items() if h in homes}
        for home in homes - seen.keys():
            seen[home] = -1 if first else self.dials
        return {h for h in homes if self.standing > seen[h]}

    @property
    def open_seen(self) -> set[str]:
        """The homes of the last list `open_covered` was asked with (#1902): the caller keeps
        what it remembers of them while it knows no list."""
        return set(self._open_seen or ())

    def right_untried(self, homes: set[str]) -> str | None:
        """The first of `homes` no renewal for the trust right was asked for yet (#1812), else
        the first whose renewal is still to stand, so its caller waits for that one; None
        where every one had its renewal."""
        fresh = sorted(homes - self._tried_right.keys())
        if fresh:
            return fresh[0]
        coming = sorted(h for h in homes if self.standing < self._tried_right[h])
        return coming[0] if coming else None

    async def renew_right(self, home: str) -> bool:
        """The trust right in `home` (#1812), a home of the person's own agents the caller
        names: as ``renew_for``, but no attested answer home is asked for. True once a newer
        credential stands; False when `home` had its renewal already, finds no slot or is not
        there within ANSWER_WAIT_SEC. One renewal per home until the next scheduled one,
        whatever came of it: no loop, also not when the right stays away. Its list is its
        own: what the answer right tried for a home does not count here."""
        deadline = time.monotonic() + ANSWER_WAIT_SEC
        dial = self._tried_right.get(home)
        if dial is None:
            wait = self.limits.answer.reserve(ANSWER_WAIT_SEC)
            if wait is None:
                return False
            dial = self._tried_right[home] = self.dials + 1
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
