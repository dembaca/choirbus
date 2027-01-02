"""A person's free text on an agent's open ask from the console, a remark (RT-6.43 step 14, RT-6.11
step 14, ADR-031 point 7, #770).

The browser posts ``{"ask":"n1:<home>:<n>","text":…}`` to ``POST /v1/asks/remark``; the server
publishes ``{"v":1,"kind":"remark","ask":<n>,"text":…,"name":…}`` on ``<bus>.note.<home>.<anchor>``
with the person's own NATS credential and says ``sent`` as for an answer: NATS refused nothing by the flush. A
remark is no answer: nothing here carries a card hash or a choice, and it approves nothing.

Pure here: the request's decoder, the text's cleaning, the body (checked with the MCP server's own
decoder before it goes out) and the bounds, apart from the answers': six remarks a minute and thirty
an hour per person, one per ten seconds per person and ask, and the same text on the same ask within
a minute answered from the first result without a second publish.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from choirbus import asks, ids, login_notice, natsbus

from . import answers

if TYPE_CHECKING:
    from .fleet import Fleet

PATH = "/v1/asks/remark"
REQUEST_MAX = 10 * 1024       # bytes of the browser's body
PER_HOUR = 30                 # remarks a person publishes within HOUR_SEC
HOUR_SEC = 3600.0
# The first release whose MCP server reads a console remark (#1558): remarks only go to hosts
# that can read them.
REMARK_RELEASE = (0, 134, 0)
# Whether an ask past its 24 h still takes a remark while its agent holds it open: a remark
# approves nothing, so the age that bounds an approval need not bound it. The one place of this
# rule for the card's field and the route alike (Fleet.remark_in_time); False ends both.
EXPIRED_TAKES_REMARK = True
_KEYS = {"ask", "text"}


@dataclass(frozen=True)
class Request:
    ask: str       # n1:<home>:<n>
    home: str
    seq: int
    text: str      # cleaned (``clean``)

    @property
    def choice(self) -> str:
        """What tells one remark from another in the bounds: a digest of its text."""
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def signed(self) -> str:
        return ""   # no proof: one remark per ask in the bounds' window, whatever its text


def clean(text: str) -> str:
    """The text as it is published: every line break as ``\\n``, a tab as a space, and without the
    control, zero-width and direction characters the host refuses (natsbus.decode_console_remark)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    return natsbus._CARD_CONTROL.sub(lambda m: "\n" if m.group() == "\n" else "",
                                     text.replace("\t", " "))


def decode_request(raw: bytes) -> Request:
    """Strict: a JSON object of exactly ``ask`` and ``text``, at most REQUEST_MAX bytes, the ask an
    ask over NATS, the text 1 to natsbus.REMARK_TEXT_MAX bytes of UTF-8 once cleaned and not of white
    space alone. BadRequest names the rule, never the body."""
    doc = _object(raw)
    ask = doc["ask"]
    m = ids.NATS_POST.fullmatch(ask) if isinstance(ask, str) else None
    if m is None:
        raise answers.BadRequest("ask: an ask over NATS, n1:<home>:<n>")
    return Request(ask=ask, home=m["channel"], seq=int(m["seq"]), text=_text(doc["text"]))


def _object(raw: bytes) -> dict[str, Any]:
    if len(raw) > REQUEST_MAX:
        raise answers.TooBig("the remark's body is larger than its bound")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=answers._no_duplicates)
    except (UnicodeDecodeError, ValueError):
        raise answers.BadRequest("the body is no JSON object") from None
    if not isinstance(doc, dict) or set(doc) != _KEYS:
        raise answers.BadRequest("the body takes exactly ask and text")
    return doc


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise answers.BadRequest("text: a string")
    text = clean(value)
    if not text.strip() or len(text.encode("utf-8")) > natsbus.REMARK_TEXT_MAX:
        raise answers.BadRequest("text: empty, or over 3000 bytes")
    return text


def body(req: Request, name: str) -> bytes:
    """The published body, decoded with the MCP server's own strict decoder before it goes out."""
    doc = {"v": 1, "kind": "remark", "ask": req.seq, "text": req.text, "name": name}
    out = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    natsbus.decode_console_remark(out)
    return out


def release_remarks(version: str) -> bool:
    """Whether an agent's stated release reads console remarks; False for none or an unreadable one."""
    m = answers._VERSION.fullmatch(version or "")
    return m is not None and tuple(int(x) for x in m.groups()) >= REMARK_RELEASE


def host_ask(ask: natsbus.OpenAsk) -> bool:
    """An ask the agent's server posted itself, which takes no remark (RT-6.11 step 14): for a held
    foreign request (ADR-045), for `/clear` (RT-6.68), or a login approval."""
    return ask.scope in asks.SERVER_SCOPES or ask.title in (login_notice.ASK_TITLE, asks.RESET_TITLE)


def may_write(operator: bool) -> bool:
    """Whether a person's role may write a remark at all: an operator's, never a member's."""
    return operator


def check(fleet: Fleet, anchor: str | None, ask_id: str, operator: bool) -> tuple[str, str | None]:
    """Whether the person with `anchor` may write on the ask `ask_id` now (RT-6.43 step 14, ADR-031
    point 7), for the route and the card's `console_remark` alike: ("ok", the asking agent), or
    `not_operator`, or an answer's refusals that hold for a text too: `unknown` (also an
    ask the agent's server posted itself), `ambiguous`, `expired` (only with EXPIRED_TAKES_REMARK
    off), `agent_gone`, `agent_release` (also a login whose consumers carry no remarks). No card or choice: a remark approves nothing."""
    if not may_write(operator):
        return "not_operator", None
    target = fleet.answer_target(anchor, ask_id)
    if target is None:
        return "unknown", None
    agent, ask = target
    if fleet.holders(ask_id) != [agent]:
        return "ambiguous", None
    if host_ask(fleet.full_card(agent, ask) or ask):
        return "unknown", None
    if not fleet.remark_in_time(ask):
        return "expired", None
    if fleet.state_of(agent) == "offline":
        return "agent_gone", None
    if not (fleet.gets_remarks(agent) and release_remarks(fleet.release_of(agent))):
        return "agent_release", None
    return "ok", agent


class Bounds(answers.Bounds):
    """The answers' bounds for a person's remarks (their own instance), and PER_HOUR on top."""

    def __init__(self) -> None:
        super().__init__()
        self._hour: dict[str, deque[tuple[float, asyncio.Future[answers.Result]]]] = {}

    def take(self, who: str, req: answers.Bounded, now: float | None = None
             ) -> asyncio.Future[answers.Result] | None:
        at = time.monotonic() if now is None else now
        if who not in self._hour and len(self._hour) >= answers.PEOPLE_MAX:
            self._hour.clear()
        seen = self._hour.setdefault(who, deque())
        while seen and at - seen[0][0] > HOUR_SEC:
            seen.popleft()
        if len(seen) >= PER_HOUR:
            return None
        slot = super().take(who, req, at)
        if slot is not None:
            seen.append((at, slot))
        return slot

    def refused(self, who: str, slot: asyncio.Future[answers.Result]) -> None:
        """NATS refused the remark `slot` was taken for: that one does not count within the hour.
        The minute's bound keeps it."""
        if seen := self._hour.get(who):
            self._hour[who] = deque(one for one in seen if one[1] is not slot)
