"""The mark on the host's ask for a held foreign request and its answers (ADR-045, #1495): what the card says, the
one spelling of an anchor, and the record "Yes, and here" signs.

An ask card v3 of kind `question` and class `approach`, its `scope` MARK_SCOPE, its `object` the held post's id,
its answers exactly ANSWERS in that order, and the last line of its `context` MARK_PREFIX and the mark's canonical
JSON. Only existing fields: a console that predates the mark reads such a card as any other approach question
(`askcards.decode_card`). The line holds the record in force (up to about 11,000 characters) and the held post's text,
as much as fits beside it (`with_text`), so the console can show what is asked about: it goes only into the full card
(ASKCARDS) the console reads, never into the post, the ask record or what other agents read (`shown_context`). Apart from `foreignrequests` so that natsbus and the ask's post can drop the line without
importing the record's judgement. `tests/vectors/foreign-requests.json` is the file the host and the console share.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from . import signedobj

MARK_PREFIX = "foreign_request: "  # the card's last `context` line, before the mark's JSON


def shown_context(context: str, scope: str = "") -> str:
    """The context without the mark's line: what a post, the ask record and a page show as text. Only a card whose
    `scope` is MARK_SCOPE has one, and only a last line that reads as a mark is it (RT-6.63 step 6): any other
    context, also one an agent wrote with a line of that prefix, stays whole."""
    if scope != MARK_SCOPE:
        return context
    head, _, last = context.rpartition("\n")
    try:
        _mark_of(last)
    except MarkError:
        return context
    return head.rstrip()


def stored_context(context: str) -> str:
    """The context of an ask of scope MARK_SCOPE as a file of this host may keep it: its mark without the held
    post's text (`text` "", `cut` false). The agent's own shell reads the state directory, and the text reaches the
    agent on no way before a yes (RT-6.63 step 6). A line with the prefix that does not read as a mark goes too."""
    head, _, last = context.rpartition("\n")
    if not last.startswith(MARK_PREFIX):
        return context
    try:
        bare = mark_line(replace(_mark_of(last), text="", cut=False))
    except MarkError:
        return head.rstrip()
    return f"{head}\n{bare}"


# --- the mark on the server's ask ---------------------------------------------------------------------

MARK_V = 1
MARK_SCOPE = "foreign_request/1"          # the card's `scope`: the mark and its form
# The answers in this order; a reader goes by the position (ANSWER_IDS), never by the text.
ANSWERS = ("Yes, and here", "Once", "No")
ANSWER_IDS = ("yes_here", "once", "no")
FROM = ("agent", "person")
# Characters of the mark's line, all ASCII: the card's texts together hold natsbus.ASK_CARD_TEXT_MAX (16,000), the
# ask's template beside the line stays under 1,024.
MARK_MAX = 14_976
TEXT_MAX = 4_000  # characters of the held post's text on the card, counted as Unicode code points
DM_PREFIX = "n1:@dm:"  # a direct message's NATS id
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")  # natsbus.AGENT_RE
_ANCHOR_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")      # natsbus.OWNER_RE: an anchor as the bus names it
_HOME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")        # natsbus.CHANNEL_RE
# A held post's id, in exactly two forms: a NATS id (`n1:<home>:<n>`, `n1:@dm:<n>`) or a Mattermost id (26 lower-case
# letters and digits), the id of a person's post the bridge carries (RT-6.63 step 6).
_POST_RE = re.compile(r"n1:(?:@dm|[a-z0-9][a-z0-9_-]{0,63}):[0-9]{1,18}|[a-z0-9]{26}")


def anchor(given: str) -> str:
    """A person's anchor in the one spelling the record stores and every comparison uses: dots, as an agent's
    attestation (`owner_anchor`), the login service's `member_anchors` and `natsbus.owner_of_token` give it. A
    NATS subject's token writes `~` for each `.`; this turns it back, wherever an anchor comes from. "" for anything that is no anchor
    then (the unbound sender `-` among them). The console's `normalAnchor` is its twin."""
    if not isinstance(given, str):
        return ""
    got = given.replace("~", ".")
    return got if _ANCHOR_RE.fullmatch(got) else ""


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
    builds on exactly that record after checking its signature with the person's own keys. `text`: the held post's
    text, a stranger's, to be shown as plain text; `cut`: it was shortened; `files`: the number of its attachments
    (`with_text` sets the three). A direct message has none of them: others of the home can read the card. The text
    stays out of the repr, so no log line shows it."""

    source: str
    who: str
    home: str
    post: str
    iat: int = 0
    record: bytes = b""
    text: str = field(default="", repr=False)
    cut: bool = False
    files: int = 0


def with_text(m: Mark, text: str, files: int) -> Mark:
    """`m` with the held post's `text` and the number of its `files`: at most TEXT_MAX characters, and only as many
    as fit beside the record in the line's bound, cut between two characters. Half a surrogate pair, which UTF-8
    cannot carry, becomes U+FFFD. A direct message keeps none of them."""
    if _is_dm(m):
        return replace(m, text="", cut=False, files=0)
    whole = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    room = max(0, MARK_MAX - len(_line_of(replace(m, text="", cut=False, files=files))))
    kept = whole[:TEXT_MAX].encode()[:room * 3 // 4].decode("utf-8", "ignore")  # drops a character cut in two
    return replace(m, text=kept, cut=len(kept) < len(whole), files=files)


def _is_dm(m: Mark) -> bool:
    return m.post.startswith(DM_PREFIX)


def _check(m: Mark) -> None:
    _check_who(m)
    _check_where(m)
    _check_record(m)
    _check_text(m)
    _check_files(m)


def _check_who(m: Mark) -> None:
    if m.source not in FROM:
        raise MarkError("the requester is an agent or a person")
    ok = _fits(_NAME_RE, m.who) if m.source == "agent" else anchor(m.who) == m.who
    if not ok:
        raise MarkError("an agent's name or a person's anchor, spelt with dots, is needed")


def _check_where(m: Mark) -> None:
    if not _fits(_HOME_RE, m.home):
        raise MarkError("a home's name is needed")
    if not _fits(_POST_RE, m.post):
        raise MarkError("a post id is needed")


def _check_record(m: Mark) -> None:
    if not _is_number(m.iat):
        raise MarkError("iat is a number")
    if (m.iat == 0) != (m.record == b""):
        raise MarkError("a record and its number go together")


def _check_text(m: Mark) -> None:
    if len(m.text) > TEXT_MAX:
        raise MarkError(f"the text is over {TEXT_MAX} characters")
    if m.cut and not m.text:
        raise MarkError("a cut text is not empty")


def _check_files(m: Mark) -> None:
    if not _is_number(m.files):
        raise MarkError("files is a number")
    if _is_dm(m):
        _check_bare(m)


def _check_bare(m: Mark) -> None:
    if m.text or m.files:
        raise MarkError("a direct message carries no text and no files")


def _fits(pattern: re.Pattern[str], v: object) -> bool:
    return isinstance(v, str) and pattern.fullmatch(v) is not None


def _is_number(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= signedobj.INT_MAX


def mark_line(m: Mark) -> str:
    """The card's last `context` line for `m`: MARK_PREFIX and canonical JSON with sorted keys, `v`, `from`,
    `who`, `home`, `post`, `iat`, `record`, `text` (both base64url without padding, "" for none), `cut`, `files`.
    No space, so the card's normalisation (natsbus.card_block) leaves it as it is."""
    _check(m)
    line = _line_of(m)
    if len(line) > MARK_MAX:
        raise MarkError("the mark is over its bound")
    return line


def _line_of(m: Mark) -> str:
    try:
        text = m.text.encode()
    except UnicodeEncodeError:
        raise MarkError("the text is no UTF-8") from None
    body = {"v": MARK_V, "from": m.source, "who": m.who, "home": m.home, "post": m.post, "iat": m.iat,
            "record": signedobj.b64u(m.record), "text": signedobj.b64u(text), "cut": m.cut, "files": m.files}
    return MARK_PREFIX + signedobj.canonical(body).decode()


_MARK_KEYS = {"v", "from", "who", "home", "post", "iat", "record", "text", "cut", "files"}
_TYPES = {"v": int, "record": str, "text": str, "cut": bool}  # exactly these; `_check` judges the other keys


def read_mark(card: dict[str, Any]) -> Mark | None:
    """The mark of a decoded card v3 (a dict of its keys), None for a card without it; MarkError for one that
    claims it (its `scope`) and breaks the form: the kind, the class, the answers, the object, the line."""
    if card.get("scope") != MARK_SCOPE:
        return None
    _card_form(card)
    m = _mark_of(str(card.get("context") or "").rpartition("\n")[2])
    if card.get("object") != m.post:
        raise MarkError("the card's object is the held post")
    return m


def _card_form(card: dict[str, Any]) -> None:
    if (card.get("kind"), card.get("class"), card.get("action")) != ("question", "approach", ""):
        raise MarkError("the mark is on an approach question only")
    if tuple(card.get("answers") or ()) != ANSWERS:
        raise MarkError("the answers are exactly the three, in their order")


def _mark_of(line: str) -> Mark:
    """The mark of the context's last line, checked."""
    body = _mark_body(line)
    m = Mark(body["from"], body["who"], body["home"], body["post"], body["iat"], _bytes_of(body, "record"),
             _text_of(body), body["cut"], body["files"])
    _check(m)
    return m


def _bytes_of(body: Mapping[str, Any], key: str) -> bytes:
    try:
        return signedobj.unb64u(body[key]) if body[key] else b""
    except signedobj.SignedObjectError as exc:
        raise MarkError(f"the mark's {key} cannot be read: {exc}") from None


def _text_of(body: Mapping[str, Any]) -> str:
    try:
        return _bytes_of(body, "text").decode("utf-8")
    except UnicodeDecodeError:
        raise MarkError("the mark's text is no UTF-8") from None


def _mark_body(line: str) -> dict[str, Any]:
    """The mark's JSON: exactly its keys, canonical, `v` MARK_V, each of _TYPES of its type."""
    if not _is_mark_line(line):
        raise MarkError("the context's last line is no mark")
    body = _canonical_json(line[len(MARK_PREFIX):].encode())
    if not _has_mark_keys(body):
        raise MarkError("the mark's keys")
    if not _of_this_form(body):
        raise MarkError("the mark's version or a value's type")
    return dict(body)


def _is_mark_line(line: str) -> bool:
    return line.startswith(MARK_PREFIX) and len(line) <= MARK_MAX


def _has_mark_keys(body: Any) -> bool:
    return isinstance(body, dict) and set(body) == _MARK_KEYS


def _of_this_form(body: Mapping[str, Any]) -> bool:
    return all(type(body[k]) is t for k, t in _TYPES.items()) and body["v"] == MARK_V


def _canonical_json(raw: bytes) -> Any:
    try:
        body = signedobj.loads(raw, MARK_MAX)
        same = signedobj.canonical(body) == raw
    except (signedobj.SignedObjectError, json.JSONDecodeError, TypeError) as exc:
        raise MarkError(f"the mark cannot be read: {exc}") from None
    if not same:
        raise MarkError("the mark is not in its canonical form")
    return body


# --- "Yes, and here", "Once" and "No" -------------------------------------------------------------------------

RENEW_SEC = 30 * 24 * 3600  # a record the page signs holds 30 days from its `iat`, as "Renew" (APPROVALS_TERM)


class ApproveError(ValueError):
    """No record can add the person: the page offers "Once" and "No" only."""


def yes_here_offered(m: Mark, known_iat: int = 0) -> bool:
    """Whether a page may offer "Yes, and here" on a card with mark `m`: only with the record in force on the card
    (`iat` above 0), and only when neither the browser nor any agent knows a higher number than the card's
    (`known_iat`, the highest of both)."""
    return m.iat > 0 and bool(m.record) and known_iat <= m.iat


def approve_here(record: Mapping[str, Any], home: str, person: str, now: int) -> dict[str, Any]:
    """The `default`, `homes`, `until` and `iat` of the record that adds `person` (any spelling) to `home`, built
    on `record` (the card's, verified by the page): every other entry unchanged; a home without an entry of its
    own gets one with the default's level, so a yes changes no level. `iat` is the next number (at least `now`),
    `until` RENEW_SEC after it. ApproveError where the record would pass its bounds or `person` is no anchor."""
    who = anchor(person)
    if not who:
        raise ApproveError("no anchor")
    homes = [{"home": e["home"], "level": e["level"], "people": list(e["people"])} for e in record["homes"]]
    entry = _entry_of(homes, home, record["default"])
    if who not in entry["people"]:
        entry["people"].append(who)
    _within_bounds(homes)
    iat = max(now, int(record["iat"]) + 1)
    return {"default": record["default"], "homes": homes, "until": iat + RENEW_SEC, "iat": iat}


def _entry_of(homes: list[dict[str, Any]], home: str, default: str) -> dict[str, Any]:
    """The home's entry; a new one with the default's level where it has none."""
    entry = next((e for e in homes if e["home"] == home), None)
    if entry is None:
        entry = {"home": home, "level": default, "people": []}
        homes.append(entry)
    return entry


def _within_bounds(homes: list[dict[str, Any]]) -> None:
    if len(homes) > signedobj.FOREIGN_HOMES_MAX:
        raise ApproveError("the record has no room for another home")
    if sum(len(e["people"]) for e in homes) > signedobj.FOREIGN_PEOPLE_MAX:
        raise ApproveError("the record has no room for another person")


