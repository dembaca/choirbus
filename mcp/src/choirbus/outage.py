"""How long a running session has been without a connection to the bus, and whether the latest tries
were refused (#1419, RT-6.10 step 9). A login service that does not answer and one that refuses look
the same to a host (nats-server's "authorization violation"), so nothing here tells them apart.

The time counted is the time the host was awake: the monotonic clock of some systems stops while a
laptop sleeps and of others runs on, so a step in which either clock jumped adds nothing, and the
refusals before it are forgotten.

A connection that comes back pauses the count (up) but ends the outage only once it lived
reconnect.STEADY_SEC (connected): a brief one, which a limiter in front of NATS grants too, keeps the
time counted so far and the first loss's time (#1819, RT-6.36 step 2)."""

from __future__ import annotations

import asyncio
import time

NEUTRAL_SEC = 60.0  # from here the session says it is not on the bus
CAUSE_SEC = 600.0  # from here, with refusals, it also names the likely causes
REFUSALS = 2  # in a row, with no connection in between
TICK_SEC = 5.0
SLEEP_SEC = 30.0  # a step longer than this between two looks at the clocks was a sleep


class Outage:
    def __init__(self) -> None:
        self._marks: tuple[float, float] | None = None  # (monotonic, wall); None while connected
        self._sec = 0.0
        self._refused = 0
        self._ticker: asyncio.Task[None] | None = None
        self._since: float | None = None  # wall time of this outage's first loss
        self._up = False  # connected again, not for long yet

    def lost(self) -> None:
        """The connection is gone; a no-op while that is counted already. Needs a running loop."""
        self._up = False
        if self._marks is None:
            self._marks = (time.monotonic(), time.time())
            if self._since is None:
                self._since = self._marks[1]
            self._ticker = asyncio.get_running_loop().create_task(self._tick())

    def tried(self, refused: bool) -> None:
        """A try to connect failed, `refused`: the server refused the login."""
        self.lost()
        self._advance()
        self._refused = self._refused + 1 if refused else 0

    def up(self) -> None:
        """Connected again: nothing is counted while it stands, but the outage goes on (a no-op without one)."""
        if self._marks is None and self._since is None:
            return
        self._advance()
        if self._ticker is not None:
            self._ticker.cancel()
        self._marks, self._refused, self._ticker, self._up = None, 0, None, True

    def connected(self) -> None:
        """The connection lived long enough, or the bus stopped: the outage is over."""
        if self._ticker is not None:
            self._ticker.cancel()
        self._marks, self._sec, self._refused, self._ticker = None, 0.0, 0, None
        self._since, self._up = None, False

    def read(self) -> tuple[float, bool]:
        """(seconds without a connection, whether the latest tries were refused); none while up."""
        if self._up:
            return 0.0, False
        self._advance()
        return self._sec, self._refused >= REFUSALS

    def down_since(self) -> float | None:
        """The wall time of this outage's first loss while there is no connection, else None."""
        return None if self._marks is None else self._since

    def _advance(self) -> None:
        if self._marks is None:
            return
        now = (time.monotonic(), time.time())
        awake, wall = now[0] - self._marks[0], now[1] - self._marks[1]
        self._marks = now
        if max(awake, wall) > SLEEP_SEC:
            self._refused = 0
        else:
            self._sec += awake

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(TICK_SEC)
            self._advance()
