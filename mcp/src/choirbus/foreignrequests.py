"""Foreign requests per person: whose requests a person's agents answer without an ask (ADR-045, #1495).

This part holds the format others build on; nothing here holds a post back or posts an ask yet.

- **The record** is kind `foreign-requests` of `signedobj.py` (its schema, at most FOREIGN_HOMES_MAX homes and
  FOREIGN_PEOPLE_MAX approved persons in all, the envelope under the carrier's 8 KiB), sent and checked as
  `chat-approvals` is (RT-6.52 steps 1a and 12).
- **The levels:** `nobody`, `approved` ("People I approve"), `members` ("Home members"), and AS_TODAY, which
  no record names: without a record, or one that cannot count, the rule of today holds.
- **The mark on the server's ask** (`Mark`): an ask card v3 of kind `question` and class `approach`, its
  `scope` MARK_SCOPE, its `object` the held post's id, its answers exactly ANSWERS in that order, and the
  last line of its `context` MARK_PREFIX and the mark's canonical JSON. Only existing fields: a console
  that predates the mark reads such a card as any other approach question (`askcards.decode_card`).

`tests/vectors/foreign-requests.json` is the file the host and the console share for the mark;
`tests/vectors/signed-approval.json` holds the record's objects, bad objects and `foreign_levels`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from . import signedobj

KIND = "foreign-requests"
NOBODY, APPROVED, MEMBERS = signedobj.FOREIGN_LEVELS
AS_TODAY = "as-today"  # no record counts: RT-6.16 steps 2 and 5, unchanged
# The presence's field: `{"iat": n}`, the number of the record in force at the host, left out for none. A page
# that knows a higher number than a card's `iat` signs no "Yes, and here" on that card.
PRESENCE_KEY = "foreign_requests"

# --- the mark on the server's ask ---------------------------------------------------------------------

MARK_V = 1
MARK_SCOPE = "foreign_request/1"          # the card's `scope`: the mark and its form
MARK_PREFIX = "foreign_request: "         # the card's last `context` line, before the mark's JSON
# The answers in this order; a reader goes by the position (ANSWER_IDS), never by the text.
ANSWERS = ("Yes, and here", "Once", "No")
ANSWER_IDS = ("yes_here", "once", "no")
FROM = ("agent", "person")
MARK_MAX = signedobj.MAX_OBJECT_BYTES * 2  # characters of the mark's line: the record's envelope, base64url
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")  # natsbus.AGENT_RE
_ANCHOR_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")      # natsbus.OWNER_RE: an anchor as the bus names it
_HOME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")        # natsbus.CHANNEL_RE
_POST_RE = re.compile(r"n1:(?:@dm|[a-z0-9][a-z0-9_-]{0,63}):[0-9]{1,18}")


class MarkError(ValueError):
    """A card that claims the mark and breaks its form: a reader shows it as a plain question, no button."""


@dataclass(frozen=True)
class Mark:
    """What the server's ask says of the held post, data and never proof (ADR-045 point 5).

    `who` is the requester, `source` says what it is: "agent", its NATS name, or "person", its anchor as
    the bridge's subject names it (OWNER_RE's form, dots and all, `natsbus.owner_of_token`). `home`: the
    home "here" means, the one whose entry "Yes, and here" adds the person to; `post`: the held post's id,
    also the card's `object`. `iat`: the number of the record in force at the host as it asked, 0 for none;
    `record`: that record's envelope as the carrier brought it, b"" for none. A page that adds the person
    builds on exactly that record after checking its signature with the person's own keys."""

    source: str
    who: str
    home: str
    post: str
    iat: int = 0
    record: bytes = b""


def _check(m: Mark) -> None:
    if m.source not in FROM:
        raise MarkError("the requester is an agent or a person")
    if not (_NAME_RE if m.source == "agent" else _ANCHOR_RE).fullmatch(m.who):
        raise MarkError("an agent's name or a person's anchor is needed")
    if not _HOME_RE.fullmatch(m.home) or not _POST_RE.fullmatch(m.post):
        raise MarkError("a home's name and a post id are needed")
    if isinstance(m.iat, bool) or not isinstance(m.iat, int) or not 0 <= m.iat <= signedobj.INT_MAX:
        raise MarkError("iat is a number")
    if (m.iat == 0) != (m.record == b""):
        raise MarkError("a record and its number go together")


def mark_line(m: Mark) -> str:
    """The card's last `context` line for `m`: MARK_PREFIX and canonical JSON with sorted keys, `v`, `from`,
    `who`, `home`, `post`, `iat`, `record` (base64url without padding, "" for none). No space, so the card's
    normalisation (natsbus.card_block) leaves it as it is."""
    _check(m)
    body = {"v": MARK_V, "from": m.source, "who": m.who, "home": m.home, "post": m.post, "iat": m.iat,
            "record": signedobj.b64u(m.record) if m.record else ""}
    line = MARK_PREFIX + signedobj.canonical(body).decode()
    if len(line) > MARK_MAX:
        raise MarkError("the mark is over its bound")
    return line


_MARK_KEYS = {"v", "from", "who", "home", "post", "iat", "record"}


def read_mark(card: dict[str, Any]) -> Mark | None:
    """The mark of a decoded card v3 (a dict of its keys), None for a card without it; MarkError for one that
    claims it (its `scope`) and breaks the form: the kind, the class, the answers, the object, the line."""
    if card.get("scope") != MARK_SCOPE:
        return None
    if card.get("kind") != "question" or card.get("class") != "approach" or card.get("action") != "":
        raise MarkError("the mark is on an approach question only")
    if tuple(card.get("answers") or ()) != ANSWERS:
        raise MarkError("the answers are exactly the three, in their order")
    line = str(card.get("context") or "").rpartition("\n")[2]
    if not line.startswith(MARK_PREFIX) or len(line) > MARK_MAX:
        raise MarkError("the context's last line is no mark")
    try:
        raw = line[len(MARK_PREFIX):].encode()
        body = signedobj.loads(raw)
        if not isinstance(body, dict) or set(body) != _MARK_KEYS or body["v"] != MARK_V \
                or signedobj.canonical(body) != raw or not isinstance(body["record"], str):
            raise MarkError("the mark's keys or its form")
        m = Mark(body["from"], body["who"], body["home"], body["post"], body["iat"],
                 signedobj.unb64u(body["record"]) if body["record"] else b"")
    except (signedobj.SignedObjectError, json.JSONDecodeError, TypeError) as exc:
        raise MarkError(f"the mark cannot be read: {exc}") from None
    _check(m)
    if card.get("object") != m.post:
        raise MarkError("the card's object is the held post")
    return m


def shown_context(context: str) -> str:
    """The context without the mark's line: what a page shows as text."""
    head, _, last = context.rpartition("\n")
    return head.rstrip() if last.startswith(MARK_PREFIX) else context
