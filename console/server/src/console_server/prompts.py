"""The permission prompts the console shows (RT-6.43, ADR-015's amendments "permission prompts in
the console, read only" and "permission prompts in full, answered with the passkey").

The bridge, which relays each tool permission prompt as a DM to the agent's responsible human,
publishes for each agent ONE record on ``prompt.<owner token>.<agent>`` in the stream ``PROMPTS``
(memory, 35 minutes, one message per subject): the prompts it relayed, newest first, each ``id``,
``text`` (the DM's text, cut to 500 characters), ``cut``, ``asked``, ``state`` (open, answered,
expired) and, once closed, ``closed``. The login service gives a console login a consumer for its
own anchor's subjects only, delivered on ``deliver.person.<login>.prompts``. The console reads them
with a strict decoder (a record outside the bridge's bounds is dropped whole) and shows a prompt
only to the person whose anchor the subject names AND only while the asking agent's fresh
attestation names that same anchor as its owner (``NatsView.prompts``). The record is the bridge's
word and the DM's text, never a verdict.

Beside it (0.132.0, #1380) the bridge publishes one or two TEXT messages for each prompt on
``prompt.<owner token>.<agent>~<id>~<part>``, with the call and its description as the host sent
them, and overwrites them with ``closed`` ones once the prompt is over
(tests/vectors/permission-prompt.json). A message outside the rules counts as not there; a text is
passed on unchanged, and only when its messages are whole. The page's answer is
``console_server.verdicts``; nothing here judges a signature.

A third kind, ``prompt.<owner token>.<agent>~<id>~doubt`` (#1696; the bridge writes it when the host
says so), says that an open prompt may already be answered at the terminal. It is matched on the agent, the id and
``asked`` (Claude Code's ids recur), it is a hint for the card alone, and a closed prompt wins over it.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from choirbus import natsbus, signedobj
from choirbus.natsbus import parse_ack

log = logging.getLogger("console.prompts")

Stamp = tuple[float, int]       # a delivery's (stream time, stream sequence): the order of the book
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

# --- the text messages (#1380) ---
MESSAGE_MAX = 4096
PART_BYTES = 2048
TEXTS_MAX = 4096                # text messages one session keeps; the oldest go first, as in the stream
LIFE_SEC = 30 * 60              # a message's exp - iat at most, and how long after it was stored it counts
ALLOWS = ("plain", "signed", "terminal")
OUTCOMES = ("allowed", "denied", "lapsed", "terminal")
_TEXT_SUBJECT = re.compile(PROMPTS_PREFIX + r"\.([^.]+)\.([^.~]+)~([a-km-z]{5})~([12])")
_TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_TEXT_KEYS = frozenset({"v", "kind", "parts", "salt", "allow", "asked", "size", "call_size", "data",
                        "iat", "exp"})
_TEXT_MORE = frozenset({"tool", "last"})
_CLOSED_KEYS = frozenset({"v", "kind", "closed", "iat", "exp"})
_SAME = ("parts", "salt", "tool", "allow", "asked", "size", "call_size")   # what a prompt's parts share

# --- the doubt message (#1696) ---
_DOUBT_SUBJECT = re.compile(PROMPTS_PREFIX + r"\.([^.]+)\.([^.~]+)~([a-km-z]{5})~doubt")
_DOUBT_KEYS = frozenset({"v", "kind", "asked", "iat", "exp"})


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


def _need(ok: object, rule: str) -> None:
    if not ok:
        raise Refused(rule)


def _unb64u(value: Any) -> bytes:
    try:
        return signedobj.unb64u(value)
    except signedobj.SignedObjectError:
        raise Refused("not base64url") from None


def _check_sizes(obj: Mapping[str, Any], part: int) -> None:
    """The sizes, and that this part holds exactly its share of the bytes."""
    _need(all(_int(obj[k]) for k in ("parts", "asked", "size", "call_size")), "a size is no number")
    size = obj["size"]
    _need(size <= signedobj.PROMPT_MAX_BYTES and obj["call_size"] <= size, "the text's size")
    _need(obj["call_size"] or not size, "a text without a call")
    _need(obj["parts"] == (1 if size <= PART_BYTES else 2) and part <= obj["parts"], "the text's parts")
    share = min(size, PART_BYTES) if part == 1 else size - PART_BYTES
    _need(len(_unb64u(obj["data"])) == share, "the part's bytes")


def _check_text(obj: Mapping[str, Any], part: int) -> None:
    _need(_TEXT_KEYS <= set(obj) <= _TEXT_KEYS | _TEXT_MORE, "a text message's keys")
    _need(len(_unb64u(obj["salt"])) == signedobj.PROMPT_SALT_BYTES, "the salt")
    _need("tool" not in obj or (isinstance(obj["tool"], str) and _TOOL.fullmatch(obj["tool"])), "the tool")
    _need(obj["allow"] in ALLOWS, "allow")
    _check_sizes(obj, part)
    _need(obj["allow"] == "terminal" or "tool" in obj, "an offer without a tool")
    _need(obj["allow"] != "signed" or obj["size"], "signed without a text")
    _need(obj.get("last", "refused") == "refused", "last")


def _check_closed(obj: Mapping[str, Any]) -> None:
    _need(_CLOSED_KEYS <= set(obj) <= _CLOSED_KEYS | {"outcome"}, "a closed message's keys")
    _need(obj.get("outcome", "allowed") in OUTCOMES, "the outcome")
    _need(_int(obj["closed"]), "the closing time")


def _subject_match(pattern: re.Pattern[str], subject: str) -> re.Match[str]:
    """The subject of a message about one prompt: owner token, agent, request id."""
    m = pattern.fullmatch(subject)
    _need(m, "not a prompt message's subject")
    assert m is not None
    _need(natsbus.owner_of_token(m[1]), "the subject's owner")
    _need(natsbus.agent_ok(m[2]), "the subject's agent")
    return m


def _text_key(subject: str) -> tuple[str, str, str, int]:
    m = _subject_match(_TEXT_SUBJECT, subject)
    return m[1], m[2], m[3], int(m[4])


def _object(data: bytes, kinds: tuple[str, ...] = ("text", "closed")) -> dict[str, Any]:
    """The message as an object of v 1 and one of the kinds, read strictly."""
    try:
        obj = signedobj.loads(data, MESSAGE_MAX)
    except signedobj.SignedObjectError as exc:
        raise Refused(f"not strict JSON ({exc.rule})") from None
    _need(isinstance(obj, dict), "not an object")
    _need(type(obj.get("v")) is int and obj["v"] == 1, "not v 1")
    _need(obj.get("kind") in kinds, "the kind")
    return dict(obj)


def _check_times(obj: Mapping[str, Any]) -> None:
    _need(_int(obj["iat"]) and _int(obj["exp"]), "a time is no number")
    _need(obj["iat"] < obj["exp"] <= obj["iat"] + LIFE_SEC, "the times")


def decode_text(subject: str, data: bytes) -> tuple[tuple[str, str, str, int], dict[str, Any]]:
    """((owner token, agent, request id, part), the message) of one delivery, or Refused."""
    key, obj = _text_key(subject), _object(data)
    if obj["kind"] == "text":
        _check_text(obj, key[3])
    else:
        _check_closed(obj)
    _check_times(obj)
    return key, obj


def decode_doubt(subject: str, data: bytes) -> tuple[tuple[str, str, str], dict[str, Any]]:
    """((owner token, agent, request id), the doubt message) of one delivery, or Refused."""
    m = _subject_match(_DOUBT_SUBJECT, subject)
    obj = _object(data, ("doubt",))
    _need(set(obj) == _DOUBT_KEYS, "a doubt message's keys")
    _need(_int(obj["asked"]), "the asking's time")
    _check_times(obj)
    return (m[1], m[2], m[3]), obj


@dataclass(frozen=True)
class Joined:
    """What the counting messages of one prompt are together. ``state``: ``whole`` (the call and the
    description as sent), ``withheld`` (the host handed no text over), ``cut`` (the text is not
    whole) or ``closed``."""

    state: str
    tool: str | None = None
    allow: str | None = None
    salt: str | None = None
    call: str | None = None
    description: str | None = None
    last: str | None = None
    outcome: str | None = None
    asked: int = 0
    closed: int = 0
    salts: frozenset[str] = frozenset()   # of the parts held, whole or not: what a no's prompt_ref may name

    @property
    def signable(self) -> bool:
        """The messages allow a button; the agent's release and the login decide with it."""
        return self.state == "whole" and self.allow == "signed" and self.call != "{}"


def _shared(parts: list[dict[str, Any]], key: str) -> Any:
    """The parts' common value of ``key``, None where they differ."""
    values = {p.get(key) for p in parts}
    return values.pop() if len(values) == 1 else None


def _agree(parts: list[dict[str, Any]]) -> bool:
    """Whether these are all parts of one prompt."""
    return len(parts) == parts[0]["parts"] and len({tuple(p.get(k) for k in _SAME) for p in parts}) == 1


def _split(parts: list[dict[str, Any]]) -> tuple[str, str] | None:
    """(call, description) of the parts' bytes, None where either is no whole UTF-8."""
    try:
        return signedobj.split_prompt(
            b"".join(signedobj.unb64u(p["data"]) for p in parts), parts[0]["call_size"])
    except signedobj.SignedObjectError:
        return None


def _join_texts(parts: list[dict[str, Any]]) -> Joined:
    """The text messages of one prompt, in the order of their parts."""
    first = parts[0]
    known: dict[str, Any] = {"tool": _shared(parts, "tool"), "allow": _shared(parts, "allow"),
                             "asked": first["asked"], "salts": frozenset(p["salt"] for p in parts)}
    if not _agree(parts):
        return Joined("cut", **known)
    if not first["size"]:
        return Joined("withheld", **known)
    texts = _split(parts)
    if texts is None:
        return Joined("cut", **known)
    return Joined("whole", salt=first["salt"], call=texts[0], description=texts[1],
                  last=next((p["last"] for p in parts if "last" in p), None), **known)


def _counts(held: tuple[Stamp, dict[str, Any]], now: float) -> bool:
    """A held message still counts: exp ahead, and stored at most LIFE_SEC ago."""
    return held[1]["exp"] > now and now - held[0][0] <= LIFE_SEC


def _keep(held: dict[Any, tuple[Stamp, dict[str, Any]]], key: Any, obj: dict[str, Any],
          stamp: Stamp) -> bool:
    """Takes a message into one of the book's bounded maps, unless a newer one is there."""
    old = held.get(key)
    if old is not None and old[0] >= stamp:
        return False
    held.pop(key, None)                 # written anew: it goes last, the oldest is first
    if len(held) >= TEXTS_MAX:
        del held[next(iter(held))]
    held[key] = (stamp, obj)
    return True


class PromptBook:
    """One session's prompt records by (owner token, agent), text messages by (owner token,
    agent, request id, part) and doubt messages by (owner token, agent, request id): the newest
    delivery of each."""

    def __init__(self, stream: str = PROMPTS_STREAM, count: Callable[[], None] | None = None) -> None:
        self.stream = stream
        self.count = count
        # each with its stamp, (the stream's time, sequence): the stream is memory, so after a NATS
        # restart the sequence starts at 1 again, as Fleet orders its deliveries
        self._records: dict[tuple[str, str], tuple[Stamp, dict[str, Any]]] = {}
        self._texts: dict[tuple[str, str, str, int], tuple[Stamp, dict[str, Any]]] = {}
        self._doubts: dict[tuple[str, str, str], tuple[Stamp, dict[str, Any]]] = {}
        self.newest: Stamp = (0.0, 0)   # the newest stamp of a text message taken
        self.refused = 0

    def on_delivery(self, subject: str, data: bytes, reply: str | None, consumer: str) -> bool:
        """One delivery of this login's prompts consumer; True when a record or a message was
        taken. It is stamped with the stream's own timestamp (the delivery's reply), never a clock
        the console has not read yet."""
        ack = parse_ack(reply, self.stream, consumer)
        if ack is None:
            return False
        try:
            return self._take(subject, data, (ack.time, ack.stream_seq))
        except Refused as exc:
            self.refused += 1
            if self.count is not None:
                self.count()
            log.warning("console: a prompt record dropped: %s", exc)
            return False

    def _take(self, subject: str, data: bytes, stamp: Stamp) -> bool:
        """Decodes by the subject's last token and keeps what is newer, or Refused."""
        last = subject.rsplit(".", 1)[-1]
        if last.endswith("~doubt"):
            return _keep(self._doubts, *decode_doubt(subject, data), stamp)
        if "~" in last:
            return self._take_text(*decode_text(subject, data), stamp)
        return self._take_record(*decode_record(subject, data), stamp)

    def _take_record(self, token: str, agent: str, rec: dict[str, Any], stamp: Stamp) -> bool:
        old = self._records.get((token, agent))
        if old is not None and old[0] >= stamp:
            return False
        if len(self._records) >= RECORDS_MAX and old is None:
            return False
        self._records[(token, agent)] = (stamp, rec)
        return True

    def _take_text(self, key: tuple[str, str, str, int], obj: dict[str, Any], stamp: Stamp) -> bool:
        if not _keep(self._texts, key, obj, stamp):
            return False
        self.newest = max(self.newest, stamp)
        return True

    def of(self, token: str, now: float) -> dict[str, dict[str, Any]]:
        """The agents' fresh records under the owner token: exp ahead, and stored at most
        FRESH_SEC ago (both: a record that outlives its stream's 35 minutes is not shown)."""
        out: dict[str, dict[str, Any]] = {}
        for (tok, agent), ((stored, _seq), rec) in self._records.items():
            if tok == token and rec["exp"] > now and now - stored <= FRESH_SEC:
                out[agent] = rec
        return out

    def _counting(self, key: tuple[str, str, str], now: float) -> list[tuple[Stamp, dict[str, Any]]]:
        """(stamp, message) of the prompt's parts that count now, in the order of the parts."""
        out = []
        for part in (1, 2):
            held = self._texts.get((*key, part))
            if held is not None and _counts(held, now):
                out.append(held)
        return out

    def joined(self, token: str, agent: str, rid: str, now: float) -> Joined | None:
        """The prompt's text messages put together, None when none counts."""
        held = self._counting((token, agent, rid), now)
        if not held:
            return None
        ends = [(stamp, o) for stamp, o in held if o["kind"] == "closed"]
        if ends:
            end = max(ends, key=lambda e: e[0])[1]
            return Joined("closed", outcome=end.get("outcome"), asked=end["closed"], closed=end["closed"])
        return _join_texts([o for _stamp, o in held])

    def refused_since(self, token: str, agent: str, rid: str, since: Stamp, now: float) -> bool:
        """A text message of the prompt newer than ``since`` says the host refused a signature."""
        return any(stamp > since and o.get("last") == "refused"
                   for stamp, o in self._counting((token, agent, rid), now))

    def doubted(self, token: str, agent: str, rid: str, asked: int, now: float) -> bool:
        """A doubt message that counts names this asking of the id."""
        held = self._doubts.get((token, agent, rid))
        return held is not None and _counts(held, now) and held[1]["asked"] == asked

    def texts_of(self, token: str) -> set[tuple[str, str]]:
        """(agent, request id) of every prompt with a text message under the owner token."""
        return {(agent, rid) for tok, agent, rid, _part in self._texts if tok == token}

    def __len__(self) -> int:
        return len(self._records)


def _row(listed: Mapping[str, Any], text: Joined | None, offered: bool) -> dict[str, Any]:
    """One prompt from its entry in the record (``{}``: the record does not list it) and its text
    messages (None: none counts)."""
    t = text or Joined("")
    state = listed.get("state", "open")
    if text is not None:
        state = "closed" if text.state == "closed" else "open"   # the messages say it, not the record
    return {
        "text": visible(listed.get("text", "")), "cut": bool(listed.get("cut")),
        "asked": listed.get("asked", t.asked), "state": state,
        "closed": listed.get("closed", 0) if text is None else t.closed,
        "where": "answer in the DM or the terminal; it may already be answered there",
        "tool": t.tool, "allow": t.allow, "salt": t.salt, "call": t.call,
        "description": t.description, "answerable": offered and t.signable,
        "last": t.last, "outcome": t.outcome,
    }


def _doubted(book: PromptBook, key: tuple[str, str, str], listed: Mapping[str, Any],
             row: Mapping[str, Any], text: Joined | None, now: float) -> bool:
    """Whether the row's card asks "answered at the terminal?". Never for a prompt that the record or
    the messages call over, whatever order they arrived in; ``asked`` is that of the text shown,
    the record's where there is none."""
    if row["state"] != "open" or listed.get("state", "open") != "open":
        return False
    return book.doubted(*key, row["asked"] if text is None else text.asked, now)


def rows(book: PromptBook, *, token: str, now: float, owner_of: Callable[[str], str],
         home_of: Callable[[str], str], name_of: Callable[[str], str],
         offers: Callable[[str], bool] = lambda agent: False) -> list[dict[str, Any]]:
    """The page's rows, open ones first, then the closed, newest first: the prompts of the records
    and those of the text messages, each once. An agent whose fresh attestation does not name this
    login's anchor token as its owner shows nothing. ``offers``: the agent takes a signed verdict
    now (reachable, on a release that has it)."""
    if not token:
        return []
    listed = {(agent, p["id"]): p for agent, rec in book.of(token, now).items() for p in rec["prompts"]}
    out: list[dict[str, Any]] = []
    for agent, rid in [*listed, *sorted(book.texts_of(token) - set(listed))]:
        if owner_of(agent) != token:
            continue
        entry, text = listed.get((agent, rid), {}), book.joined(token, agent, rid, now)
        if entry or text is not None:
            row = _row(entry, text, offers(agent))
            out.append({"agent": agent, "name": name_of(agent), "home": home_of(agent), "id": rid, **row,
                        "doubt": _doubted(book, (token, agent, rid), entry, row, text, now)})
    out.sort(key=lambda r: (r["state"] != "open", -r["asked"]))
    return out
