"""Resuming the host -> client stream (#1473).

The host keeps each session's outgoing frames in an `OutBuffer` (at most 8 MiB) until the
client acknowledges them on `.ack` (`{"ack": n}`: everything up to n arrived). The client
asks for frames again with `{"resend": n}`; what the buffer no longer holds is reported as
an explicit gap (header `Acp-Gap: a-b`, frames a..b-1 are lost), never skipped silently.

When the buffer is full, `put` waits: the host stops reading the agent (backpressure, no
dropping). After `stall_after` seconds without an ack the session is `stalled`: the host
cancels the agent's turn and the buffer keeps the newest frames from then on, so a later
attach gets a gap for what fell out.

`InOrder` is the client side: frames in sequence order, holes reported for a resend.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from .frames import MIB, Frame

BUFFER_MAX = 8 * MIB
STALL_SEC = 120.0
GAP = "Acp-Gap"


class OutBuffer:
    def __init__(self, limit: int = BUFFER_MAX, stall_after: float = STALL_SEC,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.stall_after = stall_after
        self.clock = clock
        self.frames: OrderedDict[int, Frame] = OrderedDict()
        self.size = 0
        self.last_seq = 0
        self.stalled = False
        self.waiting_since: float | None = None
        self._space = asyncio.Event()

    def _fits(self, frame: Frame) -> bool:
        return not self.frames or self.size + len(frame.data) <= self.limit

    async def put(self, frame: Frame) -> None:
        """Keep `frame`; waits while the buffer is full, unless the session is stalled,
        where the oldest frames make room."""
        while not self.stalled and not self._fits(frame):
            self._space.clear()
            await self._space.wait()
        while not self._fits(frame):
            self._drop_oldest()
        if not self.frames:
            self.waiting_since = self.clock()
        self.frames[frame.seq] = frame
        self.size += len(frame.data)
        self.last_seq = frame.seq

    def _drop_oldest(self) -> None:
        _, old = self.frames.popitem(last=False)
        self.size -= len(old.data)

    @property
    def full(self) -> bool:
        return self.size >= self.limit

    def ack(self, n: int) -> None:
        progressed = False
        while self.frames and next(iter(self.frames)) <= n:
            self._drop_oldest()
            progressed = True
        if progressed or not self.frames:
            self.waiting_since = self.clock() if self.frames else None
            self.stalled = False
        self._space.set()

    def since(self, n: int) -> tuple[tuple[int, int] | None, list[Frame]]:
        """Frames from `n` on, and the gap (first lost, first kept) when `n` is gone."""
        n = max(n, 1)
        if n > self.last_seq:
            return None, []
        first = next(iter(self.frames)) if self.frames else self.last_seq + 1
        gap = (n, first) if n < first else None
        return gap, [f for s, f in self.frames.items() if s >= n]

    def overdue(self) -> bool:
        """Unacknowledged frames for longer than `stall_after`, not yet stalled."""
        return (not self.stalled and self.waiting_since is not None
                and self.clock() - self.waiting_since >= self.stall_after)

    def stall(self) -> None:
        self.stalled = True
        self._space.set()


@dataclass
class InOrder:
    """The client's view: delivers frames in sequence, holds what comes early."""

    epoch: int = -1
    next: int = 1
    held: dict[int, Frame] = field(default_factory=dict)
    gaps: list[tuple[int, int]] = field(default_factory=list)
    hold_max: int = 4096

    def push(self, frame: Frame) -> list[Frame]:
        if frame.epoch < self.epoch:
            return []
        if frame.epoch > self.epoch:
            self.epoch, self.next, self.held = frame.epoch, 1, {}
        if frame.seq < self.next or frame.seq in self.held:
            return []
        if len(self.held) < self.hold_max:
            self.held[frame.seq] = frame
        return self._drain()

    @property
    def missing(self) -> int | None:
        """The first sequence number to ask for again, if a later one is held."""
        return self.next if self.held else None

    def gap(self, epoch: int, first_lost: int, first_kept: int) -> list[Frame]:
        if epoch < self.epoch:
            return []
        if epoch > self.epoch:
            self.epoch, self.next, self.held = epoch, 1, {}
        if first_kept <= self.next:
            return []
        self.gaps.append((max(first_lost, self.next), first_kept))
        self.next = first_kept
        self.held = {s: f for s, f in self.held.items() if s >= first_kept}
        return self._drain()

    def _drain(self) -> list[Frame]:
        out = []
        while self.next in self.held:
            out.append(self.held.pop(self.next))
            self.next += 1
        return out


def gap_header(first_lost: int, first_kept: int) -> str:
    return f"{first_lost}-{first_kept}"


def parse_gap(value: str) -> tuple[int, int]:
    a, _, b = value.partition("-")
    return int(a), int(b)
