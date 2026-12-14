"""A person's signed object to a home's host over the trust carrier (RT-6.52 step 6, ADR-024,
#817 slice 5): the browser posts ``{"home":"<home>","side":"owner"|"in","envelope":"<text>"}``
to ``POST /v1/trust/send``; the server publishes the envelope as it came on
``<trust>.<home>.<anchor>`` (side ``owner``) or ``<trust>.in.<home>.<anchor>`` (side ``in``)
with the person's own NATS credential. The anchor comes from the login's own record, never
from the browser; the console reads no envelope and signs nothing: the host checks every
object (ADR-024) and the browser holds the keys.

Pure here: the request's decoder and the per-person bound. The reader publishes, the app wires
the route."""
from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

PATH = "/v1/trust/send"
ENVELOPE_MAX = 8192          # bytes: the person's payload limit and the stream's max_msg_size
REQUEST_MAX = 2 * ENVELOPE_MAX + 512   # the JSON around the envelope: every quote or newline in it is two bytes
PER_MINUTE = 12              # sends per person in RATE_WINDOW_SEC
RATE_WINDOW_SEC = 60.0
PEOPLE_MAX = 1024            # people whose times are kept (a flood clears, never grows)
SIDES = ("owner", "in")
# A home's name as the NATS posts have it (mcp ids.NATS_POST)
_HOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_KEYS = {"home", "side", "envelope"}


class BadRequest(ValueError):
    """The browser's body is not a send request; the text names the rule, never the body."""


class TooLarge(BadRequest):
    """The envelope is more than ENVELOPE_MAX bytes: 413, nothing published."""


@dataclass(frozen=True)
class Request:
    home: str
    side: str          # "owner" or "in"
    envelope: bytes    # the text's UTF-8 bytes, as they go out


def decode_request(raw: bytes) -> Request:
    """Strict: a JSON object of exactly ``home``, ``side`` and ``envelope``, the home a plain
    name, the side owner or in, the envelope a non-empty text of at most ENVELOPE_MAX bytes
    in UTF-8. The envelope is not read further."""
    if len(raw) > REQUEST_MAX:
        raise TooLarge("the body is larger than the envelope's limit")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, ValueError):
        raise BadRequest("the body is no JSON object") from None
    if not isinstance(doc, dict) or set(doc) != _KEYS:
        raise BadRequest("the body takes exactly home, side and envelope")
    home, side, envelope = doc["home"], doc["side"], doc["envelope"]
    if not isinstance(home, str) or not _HOME.fullmatch(home):
        raise BadRequest("home: a plain home name")
    if side not in SIDES:
        raise BadRequest("side: owner or in")
    if not isinstance(envelope, str) or not envelope:
        raise BadRequest("envelope: the signed object's text")
    try:
        data = envelope.encode("utf-8")
    except UnicodeEncodeError:
        raise BadRequest("envelope: not UTF-8 text") from None
    if len(data) > ENVELOPE_MAX:
        raise TooLarge(f"the envelope is larger than {ENVELOPE_MAX} bytes")
    return Request(home=home, side=side, envelope=data)


def subject(trust: str, req: Request, anchor: str) -> str:
    """The carrier subject: the person's own anchor, never the browser's."""
    middle = f"{req.home}" if req.side == "owner" else f"in.{req.home}"
    return f"{trust}.{middle}.{anchor}"


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a duplicate key")
        out[key] = value
    return out


class Bounds:
    """PER_MINUTE sends per person (the token's ``sub``, over all of a person's logins)."""

    def __init__(self) -> None:
        self._times: dict[str, deque[float]] = {}

    def take(self, who: str, now: float | None = None) -> bool:
        at = time.monotonic() if now is None else now
        if who not in self._times and len(self._times) >= PEOPLE_MAX:
            self._times.clear()
        seen = self._times.setdefault(who, deque())
        while seen and at - seen[0] > RATE_WINDOW_SEC:
            seen.popleft()
        if len(seen) >= PER_MINUTE:
            return False
        seen.append(at)
        return True
