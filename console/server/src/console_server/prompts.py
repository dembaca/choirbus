"""The permission prompts the console shows, read only (RT-6.43, ADR-015's amendment "permission
prompts in the console, read only").

The bridge, which relays each tool permission prompt as a DM to the agent's responsible human,
publishes for each agent ONE record on ``prompt.<owner token>.<agent>`` in the stream ``PROMPTS``
(memory, 35 minutes, one message per subject): the prompts it relayed, newest first, each ``id``,
``text`` (the DM's text, cut to 500 characters), ``cut``, ``asked``, ``state`` (open, answered,
expired) and, once closed, ``closed``. The login service gives a console login a consumer for its
own anchor's subjects only, delivered on ``deliver.person.<login>.prompts``. The console reads them
with a strict decoder (a record outside the bridge's bounds is dropped whole) and shows a prompt
only to the person whose anchor the subject names AND only while the asking agent's fresh
attestation names that same anchor as its owner (``NatsView.prompts``). Nothing is answered
here: a verdict goes through the DM or the terminal (signed answers come later, RT-6.52 step 8).
The record is the bridge's word and the DM's text, never a verdict.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any

from choirbus import natsbus
from choirbus.natsbus import parse_ack

log = logging.getLogger("console.prompts")

PROMPTS_STREAM = "PROMPTS"
PROMPTS_PREFIX = "prompt"       # the login service's and the bridge's default; the console reads no other
RECORD_MAX = 4096
LISTED_MAX = 8
TEXT_MAX = 500
RECORDS_MAX = 2000
STATES = ("open", "answered", "expired")
FRESH_SEC = 30 * 60             # a record counts while exp is ahead and it was stored at most this long ago
_ID = re.compile(r"[a-km-z]{5}")
_KEYS = frozenset({"v", "prompts", "iat", "exp"})
_PROMPT_KEYS = frozenset({"id", "text", "asked", "state"})


def warn_prefix(environ: Mapping[str, str]) -> bool:
    """Logs once when the login service's or the bridge's setting names another prompts prefix
    than the default (the console reads only the default); True when it did."""
    bad = [(n, v) for n in ("CB_AUTH_PROMPTS_PREFIX", "CB_BRIDGE_PROMPTS_PREFIX")
           if (v := environ.get(n)) not in (None, "", PROMPTS_PREFIX)]
    for name, value in bad:
        log.warning("console: %s is %r: the console reads only %r, so no permission prompt "
                    "will be shown", name, value, PROMPTS_PREFIX)
    return bool(bad)


class Refused(ValueError):
    """A delivery outside the rules; the text names the rule, never the body."""


def _no_constant(_name: str) -> Any:
    raise Refused("not a JSON number")


def visible(text: str) -> str:
    """Plain text for the page: line breaks kept, every other control or direction character shown
    as a visible mark, never removed silently."""
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in "\n\u200b":          # the zero-width space is how the DM defuses a mention
            out.append(ch)
        elif cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp") or (cat == "Zs" and ch != " "):
            out.append(f"‹U+{ord(ch):04X}›")
        else:
            out.append(ch)
    return "".join(out)


def _int(v: Any) -> bool:
    return type(v) is int and v >= 0


def _subject_parts(subject: str) -> tuple[str, str]:
    t = subject.split(".")
    if (len(t) != 3 or t[0] != PROMPTS_PREFIX or not t[1] or not natsbus.agent_ok(t[2])
            or not all(c.isalnum() or c in "-_~" for c in t[1])):
        raise Refused("not a prompt record's subject")
    return t[1], t[2]


def _record_head(data: bytes) -> dict[str, Any]:
    """The record's envelope: size, JSON, keys, version, times and the list's bound."""
    if len(data) > RECORD_MAX:
        raise Refused("over the record's byte bound")
    try:
        obj = json.loads(data.decode("utf-8"), parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise Refused("not JSON") from None
    if not isinstance(obj, dict) or not _KEYS <= set(obj) <= _KEYS | {"more"}:
        raise Refused("not the record's keys")
    if type(obj["v"]) is not int or obj["v"] != 1:
        raise Refused("not v 1")
    if not _int(obj["iat"]) or not _int(obj["exp"]) or ("more" in obj and not _int(obj["more"])):
        raise Refused("a time or a count is no number")
    if not isinstance(obj["prompts"], list) or len(obj["prompts"]) > LISTED_MAX:
        raise Refused("prompts are no list of at most eight")
    return obj


def _check_prompt(p: Any, seen: set[str]) -> None:
    if not isinstance(p, dict) or not _PROMPT_KEYS <= set(p) <= _PROMPT_KEYS | {"cut", "closed"}:
        raise Refused("a prompt's keys")
    if not isinstance(p["id"], str) or not _ID.fullmatch(p["id"]) or p["id"] in seen:
        raise Refused("a prompt's id")
    seen.add(p["id"])
    if not isinstance(p["text"], str) or len(p["text"]) > TEXT_MAX:
        raise Refused("a prompt's text")
    if not _int(p["asked"]) or p["state"] not in STATES:
        raise Refused("a prompt's time or state")
    if "closed" in p and not _int(p["closed"]):
        raise Refused("a prompt's closing time")
    if "cut" in p and type(p["cut"]) is not bool:
        raise Refused("a prompt's cut")


def decode_record(subject: str, data: bytes) -> tuple[str, str, dict[str, Any]]:
    """(owner token, agent, the record) of one delivery, or Refused."""
    token, agent = _subject_parts(subject)
    obj = _record_head(data)
    seen: set[str] = set()
    for p in obj["prompts"]:
        _check_prompt(p, seen)
    return token, agent, obj


class PromptBook:
    """One session's prompt records by (owner token, agent): the newest delivery of each."""

    def __init__(self, stream: str = PROMPTS_STREAM, count: Callable[[], None] | None = None) -> None:
        self.stream = stream
        self.count = count
        self._records: dict[tuple[str, str], tuple[int, float, dict[str, Any]]] = {}
        self.refused = 0

    def on_delivery(self, subject: str, data: bytes, reply: str | None, consumer: str) -> bool:
        """One delivery of this login's prompts consumer; True when a record was taken. It is
        stamped with the stream's own timestamp (the delivery's reply), never a clock the console
        has not read yet."""
        ack = parse_ack(reply, self.stream, consumer)
        if ack is None:
            return False
        try:
            token, agent, rec = decode_record(subject, data)
        except Refused as exc:
            self.refused += 1
            if self.count is not None:
                self.count()
            log.warning("console: a prompt record dropped: %s", exc)
            return False
        old = self._records.get((token, agent))
        if old is not None and old[0] >= ack.stream_seq:
            return False
        if len(self._records) >= RECORDS_MAX and (token, agent) not in self._records:
            return False
        self._records[(token, agent)] = (ack.stream_seq, ack.time, rec)
        return True

    def of(self, token: str, now: float) -> dict[str, dict[str, Any]]:
        """The agents' fresh records under the owner token: exp ahead, and stored at most
        FRESH_SEC ago (both: a record that outlives its stream's 35 minutes is not shown)."""
        out: dict[str, dict[str, Any]] = {}
        for (tok, agent), (_seq, stored, rec) in self._records.items():
            if tok == token and rec["exp"] > now and now - stored <= FRESH_SEC:
                out[agent] = rec
        return out

    def __len__(self) -> int:
        return len(self._records)


def rows(book: PromptBook, *, token: str, now: float, owner_of: Callable[[str], str],
         home_of: Callable[[str], str], name_of: Callable[[str], str]) -> list[dict[str, Any]]:
    """The page's rows, open ones first, then the closed, newest first. An agent whose fresh
    attestation does not name this login's anchor token as its owner shows nothing."""
    out: list[dict[str, Any]] = []
    for agent, rec in book.of(token, now).items():
        if not token or owner_of(agent) != token:
            continue
        for p in rec["prompts"]:
            out.append({
                "agent": agent, "name": name_of(agent), "home": home_of(agent), "id": p["id"],
                "text": visible(p["text"]), "cut": bool(p.get("cut")), "asked": p["asked"],
                "state": p["state"], "closed": p.get("closed", 0),
                "where": "answer in the DM or the terminal; it may already be answered there",
            })
    out.sort(key=lambda r: (r["state"] != "open", -r["asked"]))
    return out
