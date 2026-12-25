"""How long a running session has been without a connection to the bus, and whether the latest tries
were refused (#1419, RT-6.10 step 9). A login service that does not answer and one that refuses look
the same to a host (nats-server's "authorization violation"), so nothing here tells them apart.

The time counted is the time the host was awake: the monotonic clock of some systems stops while a
laptop sleeps and of others runs on, so a step in which either clock jumped adds nothing, and the
refusals before it are forgotten."""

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

    def lost(self) -> None:
        """The connection is gone; a no-op while that is counted already. Needs a running loop."""
        if self._marks is None:
            self._marks = (time.monotonic(), time.time())
            self._ticker = asyncio.get_running_loop().create_task(self._tick())

    def tried(self, refused: bool) -> None:
        """A try to connect failed, `refused`: the server refused the login."""
        self.lost()
        self._advance()
        self._refused = self._refused + 1 if refused else 0

    def connected(self) -> None:
        """Connected, or stopped: nothing is counted any more."""
        if self._ticker is not None:
            self._ticker.cancel()
        self._marks, self._sec, self._refused, self._ticker = None, 0.0, 0, None

    def read(self) -> tuple[float, bool]:
        """(seconds without a connection, whether the latest tries were refused)."""
        self._advance()
        return self._sec, self._refused >= REFUSALS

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
