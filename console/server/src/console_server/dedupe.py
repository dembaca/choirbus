"""Each delivery once across a renewal's overlap (RT-6.43 step 4): for a moment two
connections of one login read the same consumers."""
from __future__ import annotations

from collections import deque

from choirbus.natsbus import parse_ack

SEEN_MAX = 512             # deliveries remembered to drop a renewal's repeats


def _add(ranges: list[tuple[int, int]], first: int, last: int) -> None:
    """Put `first` to `last` into sorted ranges of whole numbers, joining what touches."""
    at = len(ranges)
    while at and ranges[at - 1][0] > last + 1:
        at -= 1
    end = at
    while at and ranges[at - 1][1] >= first - 1:
        at -= 1
        first, last = min(first, ranges[at][0]), max(last, ranges[at][1])
    ranges[at:end] = [(first, last)]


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
    old consumer's tail) is dropped. When a connection finds a consumer made
    anew, every connection that joined after it is in the new run too, whatever
    it has read (#1767: the consumer made anew at a renewal's connect delivers
    to the old connection, which may read it only after the new one joined or
    read the new consumer itself; the newest connection is the one that stays,
    so it is never taken for the older one's tail). A moved connection may still
    hold a late delivery of the old consumer, with a higher sequence: its step
    back onto what another connection already read is no consumer made anew.

    ``anew`` says whether the delivery just taken is the first of a consumer made
    anew: the readers forget on that word alone.

    ``gap`` says whether the current run misses a consumer sequence (#1491): the server counts
    every delivery of a consumer from 1, so a number up to the highest read that came on no
    connection went missing, at the start of the run as in its middle. A late delivery fills its
    hole, and a new run forgets the holes of the one before."""

    def __init__(self) -> None:
        self.consumer = ""
        self.anew = False                           # the delivery just taken started a new consumer
        self._moved: set[int] = set()               # moved to a run it did not find, nothing shared yet
        self._seen: deque[tuple[int, int]] = deque(maxlen=SEEN_MAX)
        self._seen_set: set[tuple[int, int]] = set()
        self._last_cseq = 0
        self._run = 0
        self._on: dict[int, tuple[int, int]] = {}   # per connection: its run and last consumer sequence
        self._got: list[tuple[int, int]] = []       # the run's consumer sequences, as sorted ranges
        # a moved connection's, apart until they prove to be the current consumer's
        self._apart: dict[int, list[tuple[int, int]]] = {}

    def join(self, conn: int) -> None:
        """A connection is about to subscribe: what it gets follows what was read."""
        self._on.pop(conn, None)
        for moved in list(self._apart):
            self._settle(moved)
        self._moved.clear()                         # a renewal later, no late delivery is left
        self._on[conn] = (self._run, self._last_cseq)
        if len(self._on) > 8:                       # the oldest connections are long closed
            del self._on[next(iter(self._on))]

    def _run_of(self, conn: int, key: tuple[int, int]) -> int:
        """The run a delivery on `conn` belongs to (`key`: consumer and stream sequence): a step back
        there starts the next, unless a moved connection's lands on what was read already."""
        cseq = key[0]
        run, last = self._on.get(conn, (self._run, 0))
        repeat = conn in self._moved and key in self._seen_set   # a moved one catching up
        if conn in self._moved and cseq <= last:
            self._apart.pop(conn, None)             # what it read before was the old consumer's
        if cseq <= last and not repeat:
            run += 1
        self._on[conn] = (run, cseq)
        return run

    def take(self, reply: str | None, conn: int = 0) -> str:
        """The consumer's name for a delivery to read, '' to drop it. `conn`
        names the connection it came on (any int that differs per connection)."""
        self.anew = False
        consumer = consumer_of(reply)
        ack = parse_ack(reply)
        if not consumer or ack is None:
            return ""
        self.consumer = self.consumer or consumer
        if consumer != self.consumer:
            return ""
        key = (ack.consumer_seq, ack.stream_seq)
        run = self._run_of(conn, key)
        if run < self._run:
            return ""                               # the tail of an older consumer
        if run > self._run:
            self._start(run, conn)
        into = self._apart.setdefault(conn, []) if conn in self._moved else self._got
        _add(into, key[0], key[0])
        if key in self._seen_set:
            self._moved.discard(conn)               # it reads what another did: the same consumer
            self._settle(conn)
            return ""                               # the other connection's copy
        self._remember(key, conn)
        return consumer

    def beat(self, count: int, have: int, conn: int = 0) -> bool:
        """An idle heartbeat on `conn`: whether its `count`, the consumer sequence delivered last, is the current
        consumer's. One below what this connection already saw is a consumer made anew that has sent nothing since
        (``anew``). `have`: what the reader holds of this run; a moved connection may still carry the old consumer's
        heartbeat, so there only the one that agrees counts."""
        self.anew = False
        if conn in self._moved:
            if count != have:
                return False
            self._moved.discard(conn)
        run, last = self._on.get(conn, (self._run, 0))
        run += count < last
        self._on[conn] = (run, count)
        if run < self._run:
            return False                            # an older consumer's
        if run > self._run:
            self._start(run, conn)
        self._last_cseq = max(count, 0 if self.anew else self._last_cseq)
        return True

    def _start(self, run: int, found_on: int) -> None:
        """A consumer made anew: what was read is forgotten."""
        self._run, self.anew = run, True
        self._moved.clear()
        order = list(self._on)                      # as they joined, the oldest first
        for newer in order[order.index(found_on) + 1:] if found_on in order else []:
            self._on[newer] = (run, 0)
            self._moved.add(newer)
        self._seen.clear()
        self._seen_set.clear()
        self._got.clear()
        self._apart.clear()

    def _settle(self, conn: int) -> None:
        """What a connection read apart counts with the rest."""
        for first, last in self._apart.pop(conn, []):
            _add(self._got, first, last)

    @property
    def gap(self) -> bool:
        ranges = self._got
        if self._apart:
            ranges = list(ranges)
            for more in self._apart.values():
                for first, last in more:
                    _add(ranges, first, last)
        return len(ranges) > 1 or bool(ranges) and ranges[0][0] > 1

    def _remember(self, key: tuple[int, int], conn: int) -> None:
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(key)
        self._seen_set.add(key)
        if conn not in self._moved:                 # a moved one's may be the old consumer's
            self._last_cseq = key[0]
