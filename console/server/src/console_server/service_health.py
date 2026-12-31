"""The console's four service tiles on the Stats page (RT-6.66 step 6, ADR-044 part 2;
operators only).

The login service and the bridge each write a status record on
``<presence>.service.<auth|bridge>.v1``, kept in the presence stream (last per subject); an
operator's own presence consumer delivers it beside the fleet. NATS and the console itself are
judged by this process. A record is another process's input: anything outside the rules is
dropped whole, and a service without a readable record that is young enough shows no report.
While the session still reads its records, a service without one is loading instead.
The age is the NATS server's (the record's stream time against the newest one seen), never the
writing service's clock.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from choirbus.natsbus import parse_ack

from .pin import NO_PIN, VERIFIED

# the two services that write a record, and the two numbers of each
NUMBERS = {"auth": ("logins_1h", "refused_1h"),
           "bridge": ("oldest_undelivered_sec", "homes_stuck")}
RECORD_MAX = 4096          # bytes
EVERY_MAX = 3600           # seconds between two records
STALE_AFTER = 3            # intervals without a record: no report
LOADING_SEC = 60.0         # a session still reading says loading this long at most: the writers' interval
NUMBER_MAX = 10 ** 9
TIME_MAX = 10 ** 11        # Unix seconds
REASON_MAX = 32
REASON_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")


@dataclass(frozen=True)
class Record:
    state: str                              # ok | fault
    since: int | None
    reason: str | None                      # one lowercase word, only with a fault
    every: int
    numbers: Mapping[str, int | None]


def _whole(value: object, low: int, high: int) -> int | None:
    """An integer within [low, high], else None (a bool is no number)."""
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        return None
    return value


def _word(value: object) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= REASON_MAX:
        return None
    return value if set(value) <= REASON_CHARS else None


def _document(data: bytes) -> dict[str, Any] | None:
    if len(data) > RECORD_MAX:
        return None
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


def decode(data: bytes, service: str) -> Record | None:
    """The status record of ``service``, or None for anything else."""
    doc = _document(data)
    if doc is None or doc.get("v") != 1 or doc.get("service") != service:
        return None
    state, every = doc.get("state"), _whole(doc.get("every"), 1, EVERY_MAX)
    if state not in ("ok", "fault") or every is None:
        return None
    return Record(state=state, since=_whole(doc.get("since"), 1, TIME_MAX), every=every,
                  reason=_word(doc.get("reason")) if state == "fault" else None,
                  numbers={n: _whole(doc.get(n), 0, NUMBER_MAX) for n in NUMBERS[service]})


@dataclass
class ServiceBook:
    """The newest readable record of each service, as one session's consumer delivered it."""

    presence_subject: str = "presence"
    # service -> (server time, stream sequence, record)
    _records: dict[str, tuple[float, int, Record]] = field(default_factory=dict)
    opened: float = field(default_factory=time.monotonic)   # the session's view, for LOADING_SEC

    def on_delivery(self, subject: str, data: bytes, reply: str | None,
                    stream: str, consumer: str) -> None:
        """One delivery of the presence consumer; any other subject is not ours."""
        t = subject.split(".")
        if len(t) != 4 or t[:2] != [self.presence_subject, "service"] or t[3] != "v1" or t[2] not in NUMBERS:
            return
        ack = parse_ack(reply, stream, consumer)
        record = decode(data, t[2])
        if ack is None or record is None:
            return
        at, seq, _old = self._records.get(t[2], (0.0, 0, record))
        if (ack.time, ack.stream_seq) > (at, seq):
            self._records[t[2]] = (ack.time, ack.stream_seq, record)

    def tile(self, service: str, now: float, *, reading: bool = False) -> dict[str, Any]:
        """The service's tile at the server time ``now``: no report without a record, or with one
        older than three of its intervals; then its numbers are n/a. ``reading``: the session's
        first replay is not complete, so a missing record says nothing yet (for LOADING_SEC)."""
        unknown: dict[str, int | None] = dict.fromkeys(NUMBERS[service])
        row = self._records.get(service)
        if row is None:
            loading = reading and time.monotonic() - self.opened <= LOADING_SEC
            return _tile(service, "loading" if loading else "none", unknown)
        at, _seq, record = row
        if now - at > STALE_AFTER * record.every:
            return _tile(service, "none", unknown, last=int(at))
        return _tile(service, record.state, dict(record.numbers), since=record.since, reason=record.reason)


def _tile(service: str, state: str, numbers: dict[str, int | None], *, since: int | None = None,
          last: int | None = None, reason: str | None = None) -> dict[str, Any]:
    return {"id": service, "state": state, "since": since, "last": last, "reason": reason,
            "numbers": numbers}


@dataclass
class NatsCheck:
    """What the console's own check of NATS said last, and since when it says so."""

    ok: bool | None = None
    since: int | None = None
    ms: int | None = None

    def saw(self, ok: bool, seconds: float) -> None:
        if ok is not self.ok:
            self.ok, self.since = ok, int(time.time())
        self.ms = round(seconds * 1000) if ok else None


def nats_tile(check: NatsCheck, agents: int | None) -> dict[str, Any]:
    """``agents``: those of the viewing session's fleet that are neither offline nor in "no
    response"; None before its reading is complete."""
    numbers = {"response_ms": check.ms, "agents": agents}
    if check.ok is None:
        return _tile("nats", "none", numbers)
    if check.ok:
        return _tile("nats", "ok", numbers, since=check.since)
    return _tile("nats", "fault", numbers, since=check.since, reason="unreachable")


def console_tile(pin_status: str, started: int, data_age: float | None) -> dict[str, Any]:
    """The console's own: a fault when its release pin does not verify (checked once, at the
    start, so it holds since then)."""
    ok = pin_status in (VERIFIED, NO_PIN)
    return _tile("console", "ok" if ok else "fault",
                 {"data_age_sec": None if data_age is None else max(0, int(data_age))},
                 since=started, reason=None if ok else "pin")
