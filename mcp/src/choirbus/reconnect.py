"""The wait before each reconnect to a NATS server that is away (RT-6.36 step 2, #1819).

A restarted server must be found again soon (#222), but the hosts of one NAT address that retry
every few seconds lock themselves out at a limiter per source address in front of NATS (an
HAProxy `conn_rate(60s)` that counts the refused tries too): nothing ended that but a change at
the limiter (#1819). So the waits have two phases, and a run of connections that are accepted and
closed at once (such a limiter, or a proxy whose NATS is away) is told apart from a server that is
not there and slows down sooner:

- fast: for FAST_PHASE_SEC after the loss each wait is uniform in FAST_WAIT_SEC;
- slow: after that the step starts at SLOW_FIRST_SEC and doubles with every try up to SLOW_CAP_SEC,
  each wait uniform in (step / 2, step);
- REJECTED_FAST_RUN closes in a row, each within REJECTED_FAST_SEC of the accept, switch to the slow
  waits at once, but the step grows only from FAST_PHASE_SEC after the loss: a proxy whose server
  was away for 30 s is tried every 5 to 10 s, so the host is back at most 10 s after the server.

The schedule, and the outage clock beside it (outage.py), start afresh only after a connection lived
STEADY_SEC: a brief success, which such a limiter grants too, resets neither. Pure: the caller hands
in the monotonic time, the tests a fake one."""

from __future__ import annotations

import asyncio
import random
import ssl
from collections.abc import Callable

from nats.errors import Error as NatsError
from nats.errors import UnexpectedEOF

FAST_PHASE_SEC = 90.0
FAST_WAIT_SEC = (1.0, 5.0)
SLOW_FIRST_SEC = 10.0
SLOW_CAP_SEC = 120.0
REJECTED_FAST_SEC = 2.0
REJECTED_FAST_RUN = 4
STEADY_SEC = 60.0

# What a try sees from a peer that accepted the TCP connection and closed it before NATS spoke:
# nats-py's "empty response" for an EOF before INFO, a reset or EOF in the TLS handshake (handshake
# first), or a WebSocket proxy that hung up.
_CLOSED_AT_ONCE: tuple[type[BaseException], ...] = (
    ConnectionResetError, BrokenPipeError, ssl.SSLEOFError, asyncio.IncompleteReadError, UnexpectedEOF)
_CLOSED_NAMES = frozenset({"ServerDisconnectedError"})  # aiohttp's, by name: no import for a name


def accepted_then_closed(exc: BaseException) -> bool:
    """Whether a failed try reached a peer that closed the connection before NATS answered (#1819),
    not a server that is not there (a refused or timed-out TCP connect) or a refused login. Reads the
    exception's chain and both errors of a ConnectBoth (its `first` and `second`)."""
    seen: set[int] = set()
    todo: list[BaseException | None] = [exc]
    while todo:
        e = todo.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        if isinstance(e, _CLOSED_AT_ONCE) or type(e).__name__ in _CLOSED_NAMES:
            return True
        if type(e) is NatsError and "empty response" in str(e):
            return True
        todo += [getattr(e, "first", None), getattr(e, "second", None), e.__cause__, e.__context__]
    return False


class Schedule:
    """The waits of one outage, kept across brief connections (see the module's text)."""

    def __init__(self, rand: Callable[[float, float], float] = random.uniform) -> None:
        self._rand = rand
        self._lost_at: float | None = None
        self._step = SLOW_FIRST_SEC
        self._fast_closes = 0
        self._slow = False

    def reset(self) -> None:
        """A connection lived STEADY_SEC: the next loss starts with the fast phase again."""
        self._lost_at, self._step, self._fast_closes, self._slow = None, SLOW_FIRST_SEC, 0, False

    @property
    def slow(self) -> bool:
        """Whether the rejected-fast rule switched this outage to the slow waits."""
        return self._slow

    def soon(self, now: float) -> bool:
        """Whether `wait` at `now` is one of the fast phase's, a few seconds at most."""
        return self._lost_at is None or (now - self._lost_at < FAST_PHASE_SEC and not self._slow)

    def closed(self, now: float, fast: bool) -> None:
        """A connection or a try ended at `now`; `fast`: within REJECTED_FAST_SEC of its accept."""
        if self._lost_at is None:
            self._lost_at = now
        self._fast_closes = self._fast_closes + 1 if fast else 0
        if self._fast_closes >= REJECTED_FAST_RUN:
            self._slow = True

    def wait(self, now: float) -> float:
        """The wait before the next try, at `now`."""
        if self._lost_at is None:
            self._lost_at = now
        if self.soon(now):
            return self._rand(*FAST_WAIT_SEC)
        since, step = now - self._lost_at, self._step
        if since >= FAST_PHASE_SEC:
            self._step = min(step * 2, SLOW_CAP_SEC)
        return self._rand(step / 2, step)
