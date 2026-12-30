"""Requests to the bridge (ADR-014 phase 5, plan B): the subjects for what an agent
needs from the bridge but that is no channel message.

An agent publishes on ``<req>.<kind>.<agent>``, ``<kind>`` one of ``history``, ``file``,
``header``, ``permission``, ``goal`` (RT-6.46), ``dm`` (RT-6.47) and ``persondm`` (RT-6.67); the agent's name is the last token, as on every bus subject, and the
credential lets it publish there only under its own name (``callout/perms.go``). The
bridge answers on ``deliver.<agent>.req.<request id>``, which only the agent's own
subscription right covers. No stream carries either subject, so nothing is kept: a
lost message fails the request and the caller gets an error, never a silent success.

The body is JSON, ``{"v": 1, "request": "<id>", "kind": "<kind>", "payload": ...}``, with
``"wait_ms"``, the host's wait for the answer in ms, beside them where the caller states it (a
permission prompt, RT-6.13 step 7): the bridge posts nothing once that wait has passed and answers the
code ``late``; an older bridge ignores the field. The answer is
``{"v": 1, "request": "<id>", "kind": "<kind>", "error": "...", "code": "..."}``
or the same with a result the kind defines; ``code`` is the error's machine-readable
case when the bridge has one, left out otherwise. An answer may come in parts: each
carries ``part`` (from 1) and ``last``, and the call reads until a part says ``last``.
The request id is 16 characters of ``[a-z0-9]``
and is made here, since the agent has no inbox right: the bridge never answers onto a
subject the request names.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any, Mapping

from .natsbus import MAX_BODY, NatsBus, NatsBusError, _nothing

REQUEST_SEC = 5.0  # how long a request waits for the bridge's answer, in all
HISTORY_SEC = 35.0  # a history read may take the bridge up to 30 s: give it headroom
# A permission prompt's own wait (op prompt, RT-6.13 step 7): the bridge opens the person's DM, posts
# and reads the post back, three Mattermost calls of up to 20 s each; what it posts after 5 s is still
# a live prompt, so the host waits as long as for a history read. Its notes keep REQUEST_SEC.
PROMPT_SEC = HISTORY_SEC
# How much shorter than its own wait the host tells the bridge it is (`wait_ms`): the bridge's clock starts
# when it takes the request up, so it posts nothing the host has stopped waiting for (RT-6.13 step 7).
LATE_MARGIN_SEC = 2.0
LATE = "late"  # the bridge's code when the host's wait passed before it posted: it posted nothing
KINDS = ("history", "file", "header", "permission", "goal", "dm", "persondm")  # permission: plan B piece 10,
# RT-6.13; goal: a home's goal record (RT-6.46); dm: a DM through the bridge for a session with no
# Mattermost path of its own (RT-6.47); persondm: the reply to a person's direct message (RT-6.67 step 11)
MAX_PARTS = 64  # an answer's parts: a file's chunks or a history read's pages
MAX_TOTAL = 4 * 1024 * 1024  # the bytes an answer's parts may add up to
FILE_BODY = 1 << 20  # the kind "file" alone: a part carries bytes, and the bridge's own
# bound for it is 1 MiB (requests.go maxFileBody); every other kind stays at the bus
# stream's MAX_BODY, for the bridge keeps those small (an anchor, never the messages).
FILE_TOTAL = 8 * 1024 * 1024  # and its parts may add up to an image's base64 (IMAGE_MAX 5 MB)
_REQUEST_ID = 16
_ID_FORM = re.compile(r"[0-9a-f]{16}")  # what `_new_id` makes: the only form a caller's own id may have
_CODE = re.compile(r"[a-z0-9_]{1,64}")  # an answer's code: a short token, never text


class RequestError(NatsBusError):
    """A request did not get an answer: the bridge is away, answered "not built" for
    that kind, or the answer did not hold together. The text never holds a token.

    ``code`` is the answer's machine-readable case when it carried one (the bridge's
    ``code`` field, e.g. ``not_this_channel``), else empty: a caller that must tell one
    refusal from another matches the code, never the text, which a reword would break
    (RT-6.42 step 11).

    ``refused`` is True only when the bridge itself answered with an error; after any other
    failure it may have done what was asked."""

    code: str
    refused: bool

    def __init__(self, message: str, *, code: str = "", refused: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.refused = refused


class Unanswered(RequestError):
    """No part of the answer came within the wait, after the request was on the connection: the
    bridge may have done what was asked, or may still do it."""


def default_timeout(kind: str) -> float:
    """The wait a kind gets when the caller names none: a history read may take the
    bridge up to 30 s (its own read deadline), the other kinds are quick."""
    return HISTORY_SEC if kind == "history" else REQUEST_SEC


def default_total(kind: str) -> int:
    """The bytes an answer's parts may add up to when the caller names no number."""
    return FILE_TOTAL if kind == "file" else MAX_TOTAL


def _body_max(kind: str) -> int:
    """The bytes a request's own body may have."""
    return FILE_BODY if kind == "file" else MAX_BODY


def _new_id() -> str:
    """16 characters of ``[a-z0-9]``: ``hex`` is 4 bits a character, so 8 bytes."""
    return secrets.token_hex(8)


def new_id() -> str:
    """A request id for a caller that sends one request more than once (`request`'s `request_id`): the bridge
    knows a repeat by it (RT-6.67 step 11)."""
    return _new_id()


def _decode_answer(body: bytes | bytearray, request: str, kind: str) -> dict[str, Any]:
    try:
        answer = json.loads(bytes(body))
    except (ValueError, UnicodeDecodeError):
        raise RequestError("the bridge's answer is not JSON") from None
    if not isinstance(answer, dict) or answer.get("v") != 1:
        raise RequestError("the bridge's answer is not a request answer")
    if answer.get("request") != request:
        raise RequestError("the bridge's answer belongs to another request")
    if answer.get("kind") != kind:
        raise RequestError("the bridge's answer names another kind")
    error = answer.get("error")
    if error is not None:
        # The bridge's code names the error's case, if it has one: a caller matches
        # the code rather than the words (RT-6.42 step 11). Only a short token of
        # ours is taken; anything else counts as no code.
        code = answer.get("code")
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            code = ""
        raise RequestError(str(error)[:200], code=code, refused=True)
    return answer


@dataclass(frozen=True)
class _Asked:
    """A request that went out: what its answer must name, and its limits."""

    request: str
    kind: str
    timeout: float
    most: int


async def _next_body(answers: asyncio.Queue[Any], asked: _Asked, deadline: float, got: int) -> bytes | bytearray:
    """The next part as it came, after `got` parts; an error once the deadline is past."""
    try:
        msg = await asyncio.wait_for(answers.get(), deadline - time.monotonic())
    except asyncio.TimeoutError:
        if got:
            raise RequestError(f"the bridge's {asked.kind} answer stopped after part {got}") from None
        raise Unanswered(f"the bridge did not answer a {asked.kind} request within {asked.timeout:.0f} s") from None
    data = getattr(msg, "data", b"")
    return data if isinstance(data, (bytes, bytearray)) else b""


async def _collect(answers: asyncio.Queue[Any], asked: _Asked) -> list[Any]:
    """The results of the answer's parts, in order, until one says `last`."""
    deadline = time.monotonic() + asked.timeout
    parts: list[Any] = []
    total = 0
    while True:
        body = await _next_body(answers, asked, deadline, len(parts))
        total += len(body)
        if total > asked.most:
            raise RequestError(f"the bridge's {asked.kind} answer is larger than its kind may be")
        answer = _decode_answer(body, asked.request, asked.kind)
        part, expected = answer.get("part", 1), len(parts) + 1
        if part != expected:
            raise RequestError(f"the bridge's {asked.kind} answer has part {part}, expected {expected}")
        parts.append(answer.get("result"))
        if answer.get("last", True):
            return parts
        if len(parts) >= MAX_PARTS:
            raise RequestError(f"the bridge's {asked.kind} answer has more than {MAX_PARTS} parts")


def _utf8(text: str) -> bytes:
    """`text` as UTF-8, which has no form for half of a surrogate pair: two halves side by side become
    their character and a lone one U+FFFD, as the bridge read both while they went out as escapes."""
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").encode("utf-8")


def _encoded(request_id: str, kind: str, payload: Mapping[str, Any] | None, wait_ms: int | None = None) -> bytes:
    """The request's bytes: JSON in UTF-8, characters outside ASCII as they are. As escapes they took up to
    three times the room, and a long permission prompt passed the bridge's bound. `wait_ms`: the host's
    wait, in the envelope, never in the payload, which the bridge reads strictly."""
    envelope: dict[str, Any] = {"v": 1, "request": request_id, "kind": kind, "payload": dict(payload or {})}
    if wait_ms is not None:
        envelope["wait_ms"] = wait_ms
    return _utf8(json.dumps(envelope, separators=(",", ":"), ensure_ascii=False))


def fits(kind: str, payload: Mapping[str, Any] | None) -> bool:
    """Whether a request with this payload is within the bytes its kind may have, with room for the wait
    a prompt states."""
    return len(_encoded("0" * _REQUEST_ID, kind, payload, int(PROMPT_SEC * 1000))) <= _body_max(kind)


def _body(request_id: str, kind: str, payload: Mapping[str, Any] | None, wait_ms: int | None = None) -> bytes:
    """The request as it goes out; ``ValueError`` when it is larger than its kind may be."""
    body = _encoded(request_id, kind, payload, wait_ms)
    if len(body) > _body_max(kind):
        raise ValueError(f"the {kind} request's body is larger than its kind may be")
    return body


def _connection(bus: NatsBus) -> Any:
    """The bus's own connection, which it keeps; a request is a subject of its own on it."""
    if bus._nc is None or not bus._connected:  # noqa: SLF001
        raise RequestError("the bus is not connected")
    return bus._nc  # noqa: SLF001


def _id_for(request_id: str | None) -> str:
    """The request's id: the caller's own, in the form `_new_id` makes (else ``ValueError``), or a new one."""
    if request_id is None:
        return _new_id()
    if not _ID_FORM.fullmatch(request_id):
        raise ValueError("a request id is 16 characters of [0-9a-f]")
    return request_id


async def _subscribed(nc: Any, subject: str, cb: Callable[[Any], Any]) -> Any:
    """The subscription for the answer. A connection that closes or fails here has sent nothing: a
    ``RequestError`` that says so, never the client library's own error."""
    try:
        return await nc.subscribe(subject, cb=cb)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the connection's own errors (nats), whatever their class
        raise RequestError(f"the connection closed ({type(exc).__name__}); the request was not sent") from None


async def _flushed(bus: NatsBus, nc: Any) -> None:
    """The subscription is at the server before the request goes out; where that fails, the request was not
    sent: a ``RequestError`` that says so."""
    try:
        with bus.gives_up(nc):  # cancelled or without its PONG, the flush would leave the bus deaf (#1726)
            await nc.flush()
    except TimeoutError:
        raise RequestError("the connection stopped answering; the request was not sent") from None
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the connection closed meanwhile (nats' ConnectionClosedError)
        raise RequestError(f"the connection closed ({type(exc).__name__}); the request was not sent") from None


async def _unsubscribe(sub: Any) -> None:
    try:
        await sub.unsubscribe()
    except Exception:  # noqa: BLE001 - the connection may be gone; the answer is what counts
        pass


async def request(bus: NatsBus, kind: str, payload: Mapping[str, Any] | None = None, *,
                  timeout: float | None = None, prefix: str | None = None,
                  most: int | None = None, written: Callable[[], None] = _nothing,
                  request_id: str | None = None, tell_wait: bool = False,
                  headers: dict[str, str] | None = None) -> dict[str, Any]:
    """Ask the bridge for one ``kind`` and collect its answer (``default_timeout``:
    ``HISTORY_SEC`` for a history read, ``REQUEST_SEC`` for the other kinds).

    An answer may come in parts: each carries ``part`` (1, 2, ...) and ``last``, and
    the call reads until a part says ``last`` - one request, one deadline. One part
    returns its ``result`` as before; several return ``{"parts": [result, ...]}``, the
    results in part order, so a file download or a long history read gets the whole
    answer. A gap in the numbering, a part that names another request or kind, and a
    stream that never ends (no ``last`` before the deadline) are errors, as is a
    bridge that answers with an ``error``. ``most`` is the bytes its parts may add up to
    when a request needs more than its kind's (``default_total``): a document's does.
    ``written`` is called once the request is on the connection: whatever fails before it,
    the bridge does not have the request. ``request_id``: the id of a request sent before (``new_id``), for a
    repeat the bridge must know as one (RT-6.67 step 11); in any other form a ``ValueError``. Without it every
    call has an id of its own. ``tell_wait`` puts ``timeout`` less ``LATE_MARGIN_SEC`` into the envelope as
    ``wait_ms``, so the bridge posts nothing after it (RT-6.13 step 7). ``headers``: filled with the NATS headers of the answer's first part, which
    only the bridge may publish (RT-6.13 step 7: the prompt post's time); nothing in the body.

    Raises ``RequestError`` when the bus is not connected, when nothing answers within
    ``timeout`` (``Unanswered`` when no part came), when the bridge answers with an error (the scaffold
    answers "not built" for every kind), or when an answer does not hold together.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown request kind {kind!r}; one of {', '.join(KINDS)}")
    if timeout is None:
        timeout = default_timeout(kind)
    request_id = _id_for(request_id)
    prefix = prefix or bus._s.req  # noqa: SLF001 - the settings the bus was made with
    subject = f"{prefix}.{kind}.{bus.name}"
    answer_subject = f"deliver.{bus.name}.req.{request_id}"
    body = _body(request_id, kind, payload, round((timeout - LATE_MARGIN_SEC) * 1000) if tell_wait else None)
    nc = _connection(bus)
    answers: asyncio.Queue[Any] = asyncio.Queue()
    first = [headers is not None]

    async def on_answer(msg: Any) -> None:
        if first[0] and headers is not None:
            first[0] = False
            got = getattr(msg, "headers", None)
            headers.update(got if isinstance(got, Mapping) else {})
        answers.put_nowait(msg)

    sub = await _subscribed(nc, answer_subject, on_answer)
    try:
        await _flushed(bus, nc)  # subscribed before the request goes out
        await bus._publish(subject, body, written)  # noqa: SLF001 - same path as a post, same rights check
        parts = await _collect(answers, _Asked(request_id, kind, timeout, most or default_total(kind)))
        return parts[0] if len(parts) == 1 else {"parts": parts}
    finally:
        await _unsubscribe(sub)
