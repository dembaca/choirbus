"""Each delivery once across a renewal's overlap (RT-6.43 step 4): for a moment two
connections of one login read the same consumers."""
from __future__ import annotations

from collections import deque

from choirbus.natsbus import parse_ack

SEEN_MAX = 512             # deliveries remembered to drop a renewal's repeats


def consumer_of(reply: str | None) -> str:
    """The consumer named in a JetStream delivery's reply subject, or ''."""
    t = (reply or "").split(".")
    if t[:2] != ["$JS", "ACK"] or len(t) not in (9, 11, 12):
        return ""
    return t[3 if len(t) == 9 else 5]


class Dedupe:
    """One consumer's deliveries across a renewal's overlap: its name pinned
    at the first delivery (others are dropped), and a delivery already read
    on the other connection dropped the second time. A consumer made anew
    (the login service does that for a new agent, #1329) counts from 1 again,
    often over the same stream sequences: on one connection the consumer
    sequence only rises, so a step back there is the new consumer's start. A
    run counts the consumers seen; the memory of what was read is the
    current run's, and what a connection still gets from an older run (its
    old consumer's tail) is dropped. A connection that joined and has read
    nothing yet has no old consumer to trail: when a new run starts, it is in
    it (#1767: the consumer made anew at a renewal's connect delivers to the old
    connection, which may read it only after the new one joined)."""

    def __init__(self) -> None:
        self.consumer = ""
        self._seen: deque[tuple[int, int]] = deque(maxlen=SEEN_MAX)
        self._seen_set: set[tuple[int, int]] = set()
        self._last_cseq = 0
        self._run = 0
        self._on: dict[int, tuple[int, int]] = {}   # per connection: its run and last consumer sequence
        self._unread: set[int] = set()              # the connections nothing was read on yet

    def join(self, conn: int) -> None:
        """A connection is about to subscribe: what it gets follows what was read."""
        self._on.pop(conn, None)
        self._on[conn] = (self._run, self._last_cseq)
        self._unread.add(conn)
        if len(self._on) > 8:                       # the oldest connections are long closed
            oldest = next(iter(self._on))
            del self._on[oldest]
            self._unread.discard(oldest)

    def _run_of(self, conn: int, cseq: int) -> int:
        """The run a delivery on `conn` belongs to: a step back there starts the next."""
        run, last = self._on.get(conn, (self._run, 0))
        if cseq <= last:
            run += 1
        self._on[conn] = (run, cseq)
        self._unread.discard(conn)
        return run

    def take(self, reply: str | None, conn: int = 0) -> str:
        """The consumer's name for a delivery to read, '' to drop it. `conn`
        names the connection it came on (any int that differs per connection)."""
        consumer = consumer_of(reply)
        ack = parse_ack(reply)
        if not consumer or ack is None:
            return ""
        self.consumer = self.consumer or consumer
        if consumer != self.consumer:
            return ""
        run = self._run_of(conn, ack.consumer_seq)
        if run < self._run:
            return ""                               # the tail of an older consumer
        if run > self._run:
            self._start(run)
        key = (ack.consumer_seq, ack.stream_seq)
        if key in self._seen_set:
            return ""                               # the other connection's copy
        self._remember(key)
        return consumer

    def _start(self, run: int) -> None:
        """A consumer made anew: what was read is forgotten."""
        self._run = run
        for conn in self._unread:
            self._on[conn] = (run, 0)
        self._seen.clear()
        self._seen_set.clear()

    def _remember(self, key: tuple[int, int]) -> None:
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(key)
        self._seen_set.add(key)
        self._last_cseq = key[0]
