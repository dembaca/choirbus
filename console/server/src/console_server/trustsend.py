"""A person's own object to a home's host over the trust carrier (RT-6.52
step 6, ADR-024, #817 slice 5), signed with their passkey, or without a signature for two settings of a
person who never had one (RT-6.64): the browser posts ``{"home":"<home>","envelope":"<text>"}``
to ``POST /v1/trust/send``; the server publishes the envelope as it came on
``<trust>.<home>.<anchor>`` with the person's own NATS credential. A `pattern` record (the Manage page's "Coordinator / No coordinator") it sends only for a
home that the login service lists as the person's own, and only under that person's anchor. The body's ``side`` and the
subject ``<trust>.in.<home>.<anchor>`` of an invited person left with 0.123.0: a body that
still names a side is refused (400). The anchor comes from the login's own record, never
from the browser; the console signs nothing, and a signed envelope it does not judge: the host checks every
object (ADR-024) and the browser holds the keys. An envelope **without a signature** it reads
(``unsigned_record``, the host's own reader of the form) and sends only for the kinds ``follow`` and
``foreign-requests``, for the person's own name, and while the login service's key list says that they never
had a passkey (``never_a_key``).

Pure here: the request's decoder, what an unsigned envelope must be, and the per-person bound. The reader
publishes, the app wires the route."""
from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from choirbus import pinning, signedobj, unsigned
from choirbus.signedobj import SignedObjectError

PATH = "/v1/trust/send"
ENVELOPE_MAX = 8192          # bytes: the person's payload limit and the stream's max_msg_size
REQUEST_MAX = 2 * ENVELOPE_MAX + 512   # the JSON around the envelope: every quote or newline in it is two bytes
PER_MINUTE = 60              # sends per person in RATE_WINDOW_SEC: one per home and signed setting (#1602)
RATE_WINDOW_SEC = 60.0
PEOPLE_MAX = 1024            # people whose times are kept (a flood clears, never grows)
# A home's name as the NATS posts have it (mcp ids.NATS_POST)
_HOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_KEYS = {"home", "envelope"}


class BadRequest(ValueError):
    """The browser's body is not a send request; the text names the rule, never the body."""


class TooLarge(BadRequest):
    """The envelope is more than ENVELOPE_MAX bytes: 413, nothing published."""


@dataclass(frozen=True)
class Request:
    home: str
    envelope: bytes    # the text's UTF-8 bytes, as they go out


def decode_request(raw: bytes) -> Request:
    """Strict: a JSON object of exactly ``home`` and ``envelope``, the home a plain
    name, the envelope a non-empty text of at most ENVELOPE_MAX bytes
    in UTF-8. What it holds is not read here."""
    if len(raw) > REQUEST_MAX:
        raise TooLarge("the body is larger than the envelope's limit")
    doc = _document(raw)
    return Request(home=_home(doc["home"]), envelope=_envelope(doc["envelope"]))


def _document(raw: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, ValueError):
        raise BadRequest("the body is no JSON object") from None
    if not isinstance(doc, dict) or set(doc) != _KEYS:
        raise BadRequest("the body takes exactly home and envelope")
    return doc


def _home(home: Any) -> str:
    if not isinstance(home, str) or not _HOME.fullmatch(home):
        raise BadRequest("home: a plain home name")
    return home


def _envelope(text: Any) -> bytes:
    if not isinstance(text, str) or not text:
        raise BadRequest("envelope: the object's text")
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise BadRequest("envelope: not UTF-8 text") from None
    if len(data) > ENVELOPE_MAX:
        raise TooLarge(f"the envelope is larger than {ENVELOPE_MAX} bytes")
    return data


def unsigned_record(envelope: bytes) -> pinning.Checked | None:
    """The record of an envelope without a signature, read as a host reads it; None for any other, which goes on
    unread. BadRequest for one that lacks only half of its signature, or is of a kind that needs one: a host
    would refuse it, and the page never makes it."""
    try:
        return unsigned.parse(envelope)
    except SignedObjectError as exc:
        if _lacks_signature(envelope):
            raise BadRequest(f"envelope: unsigned, and refused: {exc}") from None
    return None


def _lacks_signature(envelope: bytes) -> bool:
    """An envelope with nothing in its proofs, or whose object names no key."""
    try:
        env = signedobj.loads(envelope)
        obj = signedobj.loads(signedobj.unb64u(env["object"]))
        return not env["proofs"] or not obj["signer_key"]
    except (SignedObjectError, KeyError, TypeError):
        return False


def pattern_record(envelope: bytes) -> dict[str, Any] | None:
    """The object of an envelope that says it is a `pattern` (ADR-026 point 3), None for any other. Read as
    loosely as the question needs: whatever claims that kind must pass the owner rule, and what cannot be read
    here no host reads either."""
    try:
        obj = signedobj.loads(signedobj.unb64u(signedobj.loads(envelope)["object"]))
        return obj if obj["kind"] == "pattern" else None
    except (SignedObjectError, KeyError, TypeError):
        return None


def never_a_key(doc: Any) -> bool:
    """Whether the login service's key list (``GET /v1/me/keys``) says that the person never had a passkey: no
    key now and none removed. Anything it does not say in so many words is a no."""
    return isinstance(doc, dict) and [doc.get("keys"), doc.get("removed")] == [[], []]


def subject(trust: str, req: Request, anchor: str) -> str:
    """The carrier subject: the person's own anchor, never the browser's."""
    return f"{trust}.{req.home}.{anchor}"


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
