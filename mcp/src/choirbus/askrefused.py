"""The ask refused record (#1881, RT-6.56 step 5b): the answers a host refused as signed approvals, and why,
as one record on `<presence>.askrefused.<home>.<name>`.

A note for people and never an answer: nothing reads it to decide whether an ask is answered, and it carries
no signature and nothing that looks like a go. It names the ask, the rule of `approvals.verify` that refused the
answer, and the person whose answer it was, so the console says on that person's ask's card — and to them alone —
what to do next. A record of its own and not a
key of the ask record or of the hint record (`askhint`), whose decoders are strict: an older console would
drop every ask of a host that sent one more key.

Pure functions and a small book; `natsbus.NatsBus.publish_refused` sends the record.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

# The rules of approvals.verify whose refusal is told to the person, the same set NatsPort tells the agent
# (`nats_port.NOTICED`): every other rule is a garbled, forged or another ask's approval, which stays a log
# line (RT-6.56 step 6).
# The rules this release tells (nats_port.NOTICED); a record may name another one, from a newer host: it is read
# and passed on, and the app shows nothing for a rule it does not know, so one more rule hides no note.
RULES = ("card", "iat-future", "not-pinned", "signer", "certificate")
RULE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
REFUSED_MAX = 20  # notes in one record; the newest per ask, the oldest give way
REFUSED_KEEP_SEC = 86400  # a note older than the ask's 24 h (RT-6.11) is dropped
REFUSED_VALID_SEC = 1800  # `exp` - `iat`, as the ask record's
REFUSED_RECORD_MAX = 4096
ASK_RE = re.compile(r"^(?:[a-z0-9]{26}|n1:[a-z0-9_-]{1,64}:[0-9]{1,18})$")
WHO_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")  # a person's anchor, as an answer's subject carries it
_KEYS = {"v", "refused", "iat", "exp"}
_ONE = {"ask", "rule", "at", "who"}


class RefusedError(ValueError):
    """A record that is not a refused record; dropped whole, nothing of it is used."""


@dataclass(frozen=True)
class Refused:
    ask: str  # the ask's post id (a Mattermost id or n1:<home>:<n>)
    rule: str  # the rule that refused the answer: one of RULES, or one a newer host tells
    at: int  # Unix seconds the answer came
    who: str  # the person whose answer it was, their anchor: the note is theirs, shown to them alone


def encode(notes: list[Refused], iat: int) -> bytes:
    body = {"v": 1, "refused": [{"ask": n.ask, "rule": n.rule, "at": n.at, "who": n.who}
                                for n in notes[-REFUSED_MAX:]],
            "iat": iat, "exp": iat + REFUSED_VALID_SEC}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def _check(ok: bool, what: str) -> None:
    if not ok:
        raise RefusedError(what)


def _text(v: object, rx: re.Pattern[str]) -> bool:
    return isinstance(v, str) and rx.fullmatch(v) is not None


def _int(v: object, what: str) -> int:
    _check(type(v) is int and v >= 0, f"refused {what}")  # type(): a bool is no number here
    return cast(int, v)


def _one(n: Any, seen: set[tuple[str, str]]) -> Refused:
    """One note of the list: exactly its four keys, an ask and a person not named before, a rule of the form
    (not necessarily of this release's list)."""
    _check(isinstance(n, dict) and set(n) == _ONE, "refused keys")
    _check(_text(n["ask"], ASK_RE) and _text(n["who"], WHO_RE), "refused ask or who")
    _check((n["ask"], n["who"]) not in seen, "refused ask twice for one person")
    _check(_text(n["rule"], RULE_RE), "refused rule")
    return Refused(n["ask"], n["rule"], _int(n["at"], "at"), n["who"])


def _parse(data: bytes) -> dict[str, Any]:
    """The record's outer shape: small, json, exactly its four keys, version 1."""
    _check(len(data) <= REFUSED_RECORD_MAX, "refused record too big")
    try:
        obj: Any = json.loads(data)
    except ValueError as exc:
        raise RefusedError("refused record is no json") from exc
    _check(isinstance(obj, dict) and set(obj) == _KEYS, "refused record keys")
    _check(type(obj["v"]) is int and obj["v"] == 1, "refused record version")
    return obj  # type: ignore[no-any-return]


def decode(data: bytes) -> tuple[list[Refused], int, int]:
    """Strict, as the other records: unknown, missing or repeated keys, a malformed ask id or anchor, a rule off
    the form, more than REFUSED_MAX notes or a validity over REFUSED_VALID_SEC raise RefusedError.
    A rule this release does not know is passed on: a newer host's note is no reason to drop the record.
    Returns (notes, iat, exp)."""
    obj = _parse(data)
    raw = obj["refused"]
    _check(isinstance(raw, list) and len(raw) <= REFUSED_MAX, "refused list")
    iat, exp = _int(obj["iat"], "iat"), _int(obj["exp"], "exp")
    _check(iat < exp <= iat + REFUSED_VALID_SEC, "refused validity")
    out: list[Refused] = []
    for n in raw:
        out.append(_one(n, {(x.ask, x.who) for x in out}))
    return out, iat, exp


class RefusedBook:
    """The refusals of this host, the newest per ask, for the record. Thread-safe: the events are judged in the
    server's loop, the record is made in the bus's."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._by_ask: dict[tuple[str, str], Refused] = {}
        self.on_change: Callable[[], None] | None = None

    def add(self, ask: str, rule: str, who: str, at: float | None = None) -> None:
        """Note that `who`'s answer to `ask` was refused by `rule`; an ask id, anchor or rule off the form is not
        noted, and a rule this release does not tell is not noted either (it is no notice of nats_port's)."""
        if not (_text(ask, ASK_RE) and _text(who, WHO_RE) and rule in RULES):
            return
        note = Refused(ask, rule, int(self._clock() if at is None else at), who)
        key = (ask, who)
        with self._lock:
            self._by_ask.pop(key, None)
            self._by_ask[key] = note
            while len(self._by_ask) > REFUSED_MAX:
                self._by_ask.pop(next(iter(self._by_ask)))
        if self.on_change is not None:
            self.on_change()

    def drop(self, ask: str) -> None:
        """An answer of theirs counts at last, or the ask was resolved or lapsed: nothing is left to say about it."""
        with self._lock:
            gone = [k for k in self._by_ask if k[0] == ask]
            for k in gone:
                self._by_ask.pop(k)
        if gone and self.on_change is not None:
            self.on_change()

    def items(self) -> list[Refused]:
        """The notes not older than REFUSED_KEEP_SEC, oldest first."""
        floor = self._clock() - REFUSED_KEEP_SEC
        with self._lock:
            self._by_ask = {k: n for k, n in self._by_ask.items() if n.at >= floor}
            return list(self._by_ask.values())

    def clear(self) -> None:
        with self._lock:
            self._by_ask.clear()


BOOK = RefusedBook()
