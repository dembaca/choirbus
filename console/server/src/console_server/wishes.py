"""The home owner's wish that one of the owner's own agents coordinate or review (RT-6.70 step 1,
#1643): ``POST /v1/fleet/wish`` takes ``{"home":…,"agent":…,"role":"crown"|"reviewer","want":"on"|"end"}``
and publishes the unsigned record on ``<presence>.wish.<home>.<agent>.<role>.<anchor>`` with the
person's own NATS credential. A wish grants nothing: the coordinator carries it out or declines.

Pure but for ``send``: the app holds the checks of who may wish."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from choirbus import roles
from choirbus.natsbus import AGENT_RE, NO_OWNER

from . import notices
from .nats_read import View

PATH = "/v1/fleet/wish"
REQUEST_MAX = 512
_HOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_KEYS = {"home", "agent", "role", "want"}


class BadRequest(ValueError):
    """The browser's body is no wish; the text names the rule, never the body."""


@dataclass(frozen=True)
class Request:
    home: str
    agent: str
    role: str
    want: str

    def wish(self, now: int) -> roles.Wish:
        term = roles.CROWN_WISH_SEC if self.role == "crown" else roles.REVIEWER_WISH_SEC
        return roles.Wish(role=self.role, want=self.want, iat=now, until=now + term)


def decode_request(raw: bytes) -> Request:
    """Strict: a JSON object of exactly the four keys, each a known word or a plain name."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise BadRequest("the body is no JSON object") from None
    if not isinstance(doc, dict) or set(doc) != _KEYS or not all(isinstance(v, str) for v in doc.values()):
        raise BadRequest("the body takes exactly home, agent, role and want")
    if not _HOME.fullmatch(doc["home"]) or not AGENT_RE.fullmatch(doc["agent"]):
        raise BadRequest("home and agent: plain names")
    if doc["role"] not in roles.ROLES or doc["want"] not in roles.WANTS:
        raise BadRequest("role: crown or reviewer; want: on or end")
    return Request(**doc)


async def send(view: View, req: Request, wish: roles.Wish) -> str:
    """Publish the wish on the login's reader: ``sent``, ``refused`` or ``unavailable``. A refused one
    (an agent that started after the credential was issued) goes out once more on a fresh
    credential, without a new login."""
    reader = view.reader
    anchor = view.anchor() or ""
    if reader is None or anchor == NO_OWNER or not notices.TOKEN_RE.fullmatch(anchor):
        return "unavailable"
    subject = f"{reader.settings.presence_subject}.wish.{req.home}.{req.agent}.{req.role}.{anchor}"
    body = json.dumps(wish.to_json(), separators=(",", ":")).encode()
    since = reader.early.standing
    out = await reader._send(subject, lambda: body, "the wish")
    if out == "refused" and await reader.early.renew_for(req.home, since, again=True):
        out = await reader._send(subject, lambda: body, "the wish")
    return out
