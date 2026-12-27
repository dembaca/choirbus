"""Frames: one JSON-RPC message travels as 1..n parts of at most 256 KiB (#1473).

Headers on every frame:
  Acp-Seq    the frame's number, per direction, from 1 (each part has its own)
  Acp-Epoch  the sender's epoch: the host's start; a client stamps its own attach
  Acp-Msg    the message's number, per direction; all its parts share it
  Acp-Part   "i/n", 1 <= i <= n
  Acp-Enc    "none"; anything else, or none at all, is refused

The receiver first drops duplicates by (epoch, seq) (`Dedupe`), then reassembles
(`Reassembler`). Payloads are opaque bytes here.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

KIB = 1024
MIB = 1024 * KIB
PART_MAX = 256 * KIB
#: host -> client: a whole message
HOST_TO_CLIENT_MAX = 16 * MIB
#: client -> host (not yet signed): a whole message, one incomplete at a time, 30 s
CLIENT_TO_HOST_MAX = 1 * MIB
INCOMPLETE_SEC = 30.0
#: how far out of order a receiver keeps seen sequence numbers
SEEN_WINDOW = 4096

SEQ, EPOCH, MSG, PART, ENC = "Acp-Seq", "Acp-Epoch", "Acp-Msg", "Acp-Part", "Acp-Enc"


class FrameError(ValueError):
    """A frame or message the receiver refuses; `rule` names why (logs carry no payload)."""

    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


@dataclass(frozen=True)
class Frame:
    epoch: int
    seq: int
    msg: int
    part: int
    parts: int
    data: bytes

    def headers(self) -> dict[str, str]:
        return {SEQ: str(self.seq), EPOCH: str(self.epoch), MSG: str(self.msg),
                PART: f"{self.part}/{self.parts}", ENC: "none"}

    @classmethod
    def parse(cls, headers: dict[str, str] | None, data: bytes) -> Frame:
        h = headers or {}
        if h.get(ENC) != "none":
            raise FrameError("enc-not-none")
        try:
            i, _, n = h[PART].partition("/")
            frame = cls(int(h[EPOCH]), int(h[SEQ]), int(h[MSG]), int(i), int(n), data)
        except (KeyError, ValueError):
            raise FrameError("bad-headers") from None
        if frame.epoch < 0 or frame.seq < 1 or frame.msg < 1 or not 1 <= frame.part <= frame.parts:
            raise FrameError("bad-headers")
        if len(data) > PART_MAX:
            raise FrameError("part-too-large")
        return frame


@dataclass
class Outgoing:
    """Numbers one direction's frames and messages."""

    epoch: int
    next_seq: int = 1
    next_msg: int = 1

    def split(self, payload: bytes, limit: int = HOST_TO_CLIENT_MAX) -> list[Frame]:
        if len(payload) > limit:
            raise FrameError("message-too-large")
        chunks = [payload[i:i + PART_MAX] for i in range(0, len(payload), PART_MAX)] or [b""]
        frames = [Frame(self.epoch, self.next_seq + k, self.next_msg, k + 1, len(chunks), c)
                  for k, c in enumerate(chunks)]
        self.next_seq += len(chunks)
        self.next_msg += 1
        return frames


@dataclass
class Dedupe:
    """(epoch, seq) seen before? Only the newest epoch counts: an older one is dropped,
    a newer one starts afresh. Memory: everything up to `floor` plus a bounded window."""

    epoch: int = -1
    floor: int = 0
    above: set[int] = field(default_factory=set)

    def fresh(self, frame: Frame) -> bool:
        if frame.epoch < self.epoch:
            return False
        if frame.epoch > self.epoch:
            self.epoch, self.floor, self.above = frame.epoch, 0, set()
        if frame.seq <= self.floor or frame.seq in self.above:
            return False
        if frame.seq > self.floor + SEEN_WINDOW:
            raise FrameError("seq-out-of-window")
        self.above.add(frame.seq)
        while self.floor + 1 in self.above:
            self.floor += 1
            self.above.discard(self.floor)
        return True


@dataclass
class _Partial:
    parts: int
    started: float
    got: dict[int, bytes] = field(default_factory=dict)
    size: int = 0


class Reassembler:
    """Parts in any order to whole messages. `max_incomplete` bounds how many messages may
    be half there (the oldest goes first); `deadline` drops one that stays half there."""

    def __init__(self, limit: int, max_incomplete: int | None = None,
                 deadline: float | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.max_incomplete = max_incomplete
        self.deadline = deadline
        self.clock = clock
        self.partial: dict[tuple[int, int], _Partial] = {}
        self.dropped = 0

    @property
    def buffered(self) -> int:
        return sum(p.size for p in self.partial.values())

    def expire(self) -> None:
        if self.deadline is None:
            return
        now = self.clock()
        for key in [k for k, p in self.partial.items() if now - p.started > self.deadline]:
            del self.partial[key]
            self.dropped += 1

    def add(self, frame: Frame) -> bytes | None:
        """The whole message once its last part is in, else None."""
        self.expire()
        if frame.parts > max(1, -(-self.limit // PART_MAX)):
            raise FrameError("message-too-large")
        key = (frame.epoch, frame.msg)
        p = self.partial.get(key) or self._begin(key, frame.parts)
        if p.parts != frame.parts:
            del self.partial[key]
            raise FrameError("parts-mismatch")
        if frame.part not in p.got:
            p.got[frame.part] = frame.data
            p.size += len(frame.data)
        if p.size > self.limit:
            del self.partial[key]
            raise FrameError("message-too-large")
        if len(p.got) < p.parts:
            return None
        del self.partial[key]
        return b"".join(p.got[i] for i in range(1, p.parts + 1))

    def _begin(self, key: tuple[int, int], parts: int) -> _Partial:
        while self.max_incomplete is not None and len(self.partial) >= self.max_incomplete:
            del self.partial[next(iter(self.partial))]
            self.dropped += 1
        p = self.partial[key] = _Partial(parts, self.clock())
        return p
