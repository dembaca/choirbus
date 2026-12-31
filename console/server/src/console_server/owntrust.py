"""What a person signed for their agents' hosts, read back from the trust stream (#1595, from 0.134.0; RT-6.52
step 10d): the raw envelopes of one login's own trust consumer, which starts at the stream's first message.

The server judges none of it: the page checks each signature (``trust/ownSettings.ts``). It keeps the records in the
memory of the session's reader alone, across the renewals of its connection, never on disk, and logs none of them.
What it does say is whether everything came: the consumer's idle heartbeat names how many messages it delivered
(``Nats-Last-Consumer``, 0 for none), and only while that many came without a hole is the reading ``complete``. A
login service before 0.134.0 makes no such consumer and stays silent: ``unreadable``, never "nothing is set"."""
from __future__ import annotations

import base64
import re
import time
from collections import deque
from collections.abc import Mapping
from typing import Any

from choirbus.natsbus import parse_ack

from .dedupe import Dedupe

PATH = "/v1/trust/own"
RETRY_PATH = "/v1/trust/own/retry"
WAIT_SEC = 15.0            # three heartbeats: no matching one this long is no reading
PER_HOME_MAX = 32          # the newest of a home, as many as the stream keeps on a subject
RECORDS_MAX = 2048         # one session's in all; past either bound nothing is kept and nothing is shown
BYTES_MAX = 8 << 20
REPLACE_MAX = 2            # readers replaced per session in REPLACE_WINDOW_SEC: each is one more login of the person's 8
REPLACE_WINDOW_SEC = 900.0
_HOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_NUMBER = re.compile(r"[0-9]{1,16}")


def heartbeat_of(headers: Mapping[str, str] | None) -> int | None:
    """The number an idle heartbeat names; None for a message that is none."""
    if not headers or headers.get("Status") != "100":
        return None
    said = headers.get("Nats-Last-Consumer", "")
    return int(said) if _NUMBER.fullmatch(said) else None


def is_status(headers: Mapping[str, str] | None) -> bool:
    return bool(headers) and "Status" in (headers or {})


class OwnTrust:
    """One reader's records and whether they are all. ``now`` is monotonic seconds."""

    def __init__(self, prefix: str, now: float | None = None) -> None:
        self._prefix = prefix + "."
        self._order = Dedupe()                       # which delivery is a repeat, and which consumer is new
        self._conn: int | None = None                # the newest connection,
        self._conn_at = 0.0                          # since when it stands,
        self._alive: float | None = None             # when its consumer was last heard, from its first heartbeat on,
        self._carried = False                        # and whether the reading was complete before it
        self._since = time.monotonic() if now is None else now   # since when the reading is not complete
        self._denied = False
        self._first_beat: float | None = None        # the reader's first heartbeat: over renewals and a new consumer
        self._clear()

    def _clear(self) -> None:
        # home -> its newest records as (stream sequence, the subject's anchor token, envelope)
        self._homes: dict[str, deque[tuple[int, str, bytes]]] = {}
        self._kept = self._bytes = 0
        self._over = False
        self._upto = 0                               # every consumer sequence up to this one came
        self._ahead: set[int] = set()                # those beyond a hole
        self._told: int | None = None                # the last heartbeat's number

    def join(self, conn: int, now: float | None = None) -> None:
        """Connection `conn` is about to subscribe. The first one starts the wait. A renewal keeps what is complete,
        for as long as the new connection's first heartbeat may take; what was not waits that long again."""
        at = _clock(now)
        self._carried = self.state(at) == "complete"
        self._order.join(conn)
        if self._conn is None or (self._whole() and not self._carried):
            self._since = at
        self._conn, self._conn_at, self._alive = conn, at, None

    def deny(self) -> None:
        """NATS refused the subscription: the login service made no such consumer for this login."""
        self._denied = True

    def take(self, subject: str, data: bytes, headers: Mapping[str, str] | None, reply: str | None, conn: int,
             now: float | None = None) -> bool:
        """One message on the deliver subject; True when what the page is told may have changed."""
        before = self._whole()
        beat = heartbeat_of(headers)
        if beat is not None:
            changed = self._beat(beat, conn, _clock(now))
        elif is_status(headers):
            return False
        else:
            changed = self._record(subject, data, reply, conn, _clock(now))
        if before and not self._whole():
            self._since = _clock(now)
        return changed

    def _made_anew(self, now: float) -> None:
        """The login service made the consumer anew under this login: every record comes again from number 1."""
        self._clear()
        self._since, self._denied = now, False

    def _beat(self, count: int, conn: int, now: float) -> bool:
        if not self._order.beat(count, self._upto, conn):
            return False
        if self._order.anew:
            self._made_anew(now)
        self._told = max(count, self._told or 0)
        if self._first_beat is None:
            self._first_beat = now
        if conn == self._conn:
            self._alive, self._denied = now, False
        return True

    def _record(self, subject: str, data: bytes, reply: str | None, conn: int, now: float) -> bool:
        taken = self._order.take(reply, conn)
        if not taken:
            return False
        if self._order.anew:
            self._made_anew(now)
        if conn == self._conn and self._alive is not None:
            self._alive = now                        # a consumer that delivers sends no idle heartbeat
        ack = parse_ack(reply)
        assert ack is not None                       # `take` read it
        if ack.consumer_seq <= self._upto or ack.consumer_seq in self._ahead:
            return False                             # a late repeat, older than what `Dedupe` remembers
        self._count(ack.consumer_seq)                # also one that is dropped below: it came
        home, _, token = subject.removeprefix(self._prefix).partition(".")
        if subject.startswith(self._prefix) and _HOME.fullmatch(home) and token and "." not in token:
            self._keep(home, (ack.stream_seq, token, bytes(data)))
        return True

    def _count(self, seq: int) -> None:
        self._ahead.add(seq)
        while self._upto + 1 in self._ahead:
            self._upto += 1
            self._ahead.discard(self._upto)
        if len(self._ahead) > RECORDS_MAX:
            self._drop_all()

    def _keep(self, home: str, row: tuple[int, str, bytes]) -> None:
        if self._over:
            return
        rows = self._homes.setdefault(home, deque())
        rows.append(row)
        self._kept, self._bytes = self._kept + 1, self._bytes + len(row[2])
        if len(rows) > PER_HOME_MAX:
            oldest = min(rows)                       # an overlap may deliver out of order
            rows.remove(oldest)
            self._kept, self._bytes = self._kept - 1, self._bytes - len(oldest[2])
        if self._kept > RECORDS_MAX or self._bytes > BYTES_MAX:
            self._drop_all()

    def _drop_all(self) -> None:
        self._homes, self._kept, self._bytes, self._over = {}, 0, 0, True
        self._ahead.clear()

    def _whole(self) -> bool:
        return not self._over and self._told is not None and self._told <= self._upto and not self._ahead

    @property
    def gap(self) -> bool:
        """Heartbeats come and name more than came: only a new consumer reads from the start again."""
        return not self._over and self._told is not None and not self._whole()

    @property
    def heard(self) -> bool:
        """Whether the consumer ever sent a heartbeat: the login service makes it, so it is of 0.134.0 or
        newer, the release that also gives a person the trust right in an open home without an agent of
        theirs (#1902, ``app._trust_state``)."""
        return self._first_beat is not None

    def state(self, now: float | None = None) -> str:
        """``complete``, ``reading`` or ``unreadable``."""
        at = _clock(now)
        if self._over or self._denied:
            return "unreadable"
        heard = self._alive if self._alive is not None else self._conn_at if self._carried else None
        if self._whole() and heard is not None and at - heard < WAIT_SEC:
            return "complete"
        return "reading" if at - self._since < WAIT_SEC else "unreadable"

    def state_for(self, anchor: str | None, now: float | None = None) -> str:
        """`state` as the page is told it: without the login's own record nobody knows whose the records are. It has
        WAIT_SEC from the first heartbeat on, however often the connection is renewed."""
        at = _clock(now)
        state = self.state(at)
        if state != "complete" or anchor is not None:
            return state
        return "reading" if self._first_beat is not None and at - self._first_beat < WAIT_SEC else "unreadable"

    def wait_again(self, now: float | None = None) -> None:
        """"Try again" without a gap: another WAIT_SEC for a heartbeat."""
        self._since, self._denied, self._carried = _clock(now), False, False

    def records(self, anchor: str) -> list[dict[str, str]]:
        """The kept records of `anchor`'s own subjects, in the stream's order; any other is not shown."""
        rows = sorted((seq, home, raw) for home, kept in self._homes.items()
                      for seq, token, raw in kept if token == anchor)
        return [{"home": home, "envelope": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}
                for _seq, home, raw in rows]


def _clock(now: float | None) -> float:
    return time.monotonic() if now is None else now


class Replaced:
    """How often a session's reader was replaced: at most REPLACE_MAX times in REPLACE_WINDOW_SEC."""

    def __init__(self) -> None:
        self._at: deque[float] = deque()

    def allowed(self, now: float | None = None) -> bool:
        at = _clock(now)
        while self._at and at - self._at[0] >= REPLACE_WINDOW_SEC:
            self._at.popleft()
        if len(self._at) >= REPLACE_MAX:
            return False
        self._at.append(at)
        return True

    def not_used(self) -> None:
        """The last one allowed started no reader."""
        self._at.pop()


def answer(reader: Any, reads: str, replacing: bool) -> dict[str, Any]:
    """The body of ``GET /v1/trust/own``: the records only of a complete reading, under the anchor of the login's own
    record. `reads`: whether the bus is read at all (``reading.reads``)."""
    if replacing:
        return {"state": "reading", "records": []}
    if reader is None or reads in ("ended", "no"):
        return {"state": "unreadable", "records": []}
    state = reader.own_trust.state_for(reader.anchor)
    return {"state": state, "records": reader.own_trust.records(reader.anchor) if state == "complete" else []}
