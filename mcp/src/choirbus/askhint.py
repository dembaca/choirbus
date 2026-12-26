"""The ask hint record (#1265, RT-6.11 step 11): which asks got an unsigned 👍/👎 that this host
dropped because it pins keys (RT-6.52), as one record on `<presence>.askhint.<home>.<name>`.

A hint is a note for people and never an approval: nothing reads it to decide whether an ask is
answered, and it carries no signature, no name and nothing that looks like a go. It names the
ask, the emoji (`""` for a reply) and when the person answered. The console shows "👍 in
Mattermost, unsigned: sign here" on the ask's card, and the bridge says the same once in the
ask's Mattermost thread. A record of its own and not a key of the ask record, whose decoder is
strict: an older console would drop every ask of a host that sent one more key.

Pure functions and a small book; `natsbus.NatsBus.publish_hints` sends the record."""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

HINT_MAX = 20  # hints in one record; the newest per ask, the oldest give way
HINT_KEEP_SEC = 86400  # a hint older than the ask's 24 h (RT-6.11) is dropped
HINT_VALID_SEC = 1800  # `exp` - `iat`, as the ask record's
HINT_RECORD_MAX = 4096
EMOJI_RE = re.compile(r"^[a-z0-9_+-]{1,64}$")
EMOJI_OR_NONE_RE = re.compile(r"^(?:[a-z0-9_+-]{1,64})?$")  # "" for a reply
ASK_RE = re.compile(r"^(?:[a-z0-9]{26}|n1:[a-z0-9_-]{1,64}:[0-9]{1,18})$")
_KEYS = {"v", "hints", "iat", "exp"}
_HINT_KEYS = {"ask", "emoji", "at"}


class HintError(ValueError):
    """A record that is not a hint record; dropped whole, nothing of it is used."""


@dataclass(frozen=True)
class AskHint:
    ask: str  # the ask's post id (a Mattermost id or n1:<home>:<n>)
    emoji: str  # the reaction's name, "" for a reply
    at: int  # Unix seconds the person answered


def encode(hints: list[AskHint], iat: int) -> bytes:
    body = {"v": 1, "hints": [{"ask": h.ask, "emoji": h.emoji, "at": h.at} for h in hints[-HINT_MAX:]],
            "iat": iat, "exp": iat + HINT_VALID_SEC}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def _check(ok: bool, what: str) -> None:
    if not ok:
        raise HintError(what)


def _text(v: object, rx: re.Pattern[str]) -> bool:
    return isinstance(v, str) and rx.fullmatch(v) is not None


def _int(v: object, what: str) -> int:
    _check(type(v) is int and v >= 0, f"hint {what}")  # type(): a bool is no number here
    return cast(int, v)


def _one(h: Any, seen: set[str]) -> AskHint:
    """One hint of the list: exactly its three keys, an ask id not named before, an emoji or none."""
    _check(isinstance(h, dict) and set(h) == _HINT_KEYS, "hint keys")
    _check(_text(h["ask"], ASK_RE) and h["ask"] not in seen, "hint ask")
    _check(_text(h["emoji"], EMOJI_OR_NONE_RE), "hint emoji")
    return AskHint(h["ask"], h["emoji"], _int(h["at"], "at"))


def _parse(data: bytes) -> dict[str, Any]:
    """The record's outer shape: small, json, exactly its four keys, version 1."""
    _check(len(data) <= HINT_RECORD_MAX, "hint record too big")
    try:
        obj: Any = json.loads(data)
    except ValueError as exc:
        raise HintError("hint record is no json") from exc
    _check(isinstance(obj, dict) and set(obj) == _KEYS, "hint record keys")
    _check(type(obj["v"]) is int and obj["v"] == 1, "hint record version")
    return obj  # type: ignore[no-any-return]


def decode(data: bytes) -> tuple[list[AskHint], int, int]:
    """Strict, as the other records: unknown, missing or repeated keys, a malformed ask id or
    emoji, more than HINT_MAX hints or a validity over HINT_VALID_SEC raise HintError.
    Returns (hints, iat, exp)."""
    obj = _parse(data)
    raw = obj["hints"]
    _check(isinstance(raw, list) and len(raw) <= HINT_MAX, "hint list")
    iat, exp = _int(obj["iat"], "iat"), _int(obj["exp"], "exp")
    _check(iat < exp <= iat + HINT_VALID_SEC, "hint validity")
    out: list[AskHint] = []
    for h in raw:
        out.append(_one(h, {x.ask for x in out}))
    return out, iat, exp


class HintBook:
    """The hints of this host, the newest per ask, for the record. Thread-safe: the events are
    judged in the server's loop, the record is made in the bus's."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._by_ask: dict[str, AskHint] = {}
        self.on_change: Callable[[], None] | None = None

    def add(self, ask: str, emoji: str, at: float | None = None) -> None:
        """Note an unsigned answer to `ask`; an ask id off the form is not noted."""
        if not all((_text(ask, ASK_RE), _text(emoji, EMOJI_OR_NONE_RE))):
            return
        hint = AskHint(ask, emoji, int(self._clock() if at is None else at))
        with self._lock:
            self._by_ask.pop(ask, None)
            self._by_ask[ask] = hint
            while len(self._by_ask) > HINT_MAX:
                self._by_ask.pop(next(iter(self._by_ask)))
        if self.on_change is not None:
            self.on_change()

    def drop(self, ask: str) -> None:
        """The unsigned answer to `ask` was taken back (RT-6.11 step 3): nothing is left to sign."""
        with self._lock:
            gone = self._by_ask.pop(ask, None)
        if gone is not None and self.on_change is not None:
            self.on_change()

    def items(self) -> list[AskHint]:
        """The hints not older than HINT_KEEP_SEC, oldest first."""
        floor = self._clock() - HINT_KEEP_SEC
        with self._lock:
            self._by_ask = {a: h for a, h in self._by_ask.items() if h.at >= floor}
            return list(self._by_ask.values())

    def clear(self) -> None:
        with self._lock:
            self._by_ask.clear()


BOOK = HintBook()
