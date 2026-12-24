"""Foreign requests per person: whose requests a person's agents answer without an ask (ADR-045, #1495).

It holds the format others build on, the record in force at this host (`offer`, `current`, `info`) and the
judgement of a post's sender by it (`judge`). Nothing here holds a post back or posts an ask yet: no caller
acts on a verdict (the next step of #1495).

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

import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from . import approvallevel, follow, foreignmark, keystore, ownerkeys, pinning, signedobj, trust
from .approvallevel import Mark as Entry
from .signedobj import SignedObjectError

log = logging.getLogger(__name__)

KIND = "foreign-requests"
NOBODY, APPROVED, MEMBERS = signedobj.FOREIGN_LEVELS
AS_TODAY = "as-today"  # no record counts: RT-6.16 steps 2 and 5, unchanged
# The presence's field: `{"iat": n}`, the number of the record in force at the host, left out for none. A page
# that knows a higher number than a card's `iat` signs no "Yes, and here" on that card.
PRESENCE_KEY = "foreign_requests"

# --- the mark on the server's ask ---------------------------------------------------------------------

MARK_V = 1
MARK_SCOPE = "foreign_request/1"          # the card's `scope`: the mark and its form
MARK_PREFIX = foreignmark.MARK_PREFIX      # the card's last `context` line, before the mark's JSON
shown_context = foreignmark.shown_context  # the context without it: post, ask record, CARD line, page
# The answers in this order; a reader goes by the position (ANSWER_IDS), never by the text.
ANSWERS = ("Yes, and here", "Once", "No")
ANSWER_IDS = ("yes_here", "once", "no")
FROM = ("agent", "person")
MARK_MAX = signedobj.MAX_OBJECT_BYTES * 2  # characters of the mark's line: the record's envelope, base64url
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")  # natsbus.AGENT_RE
_ANCHOR_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")      # natsbus.OWNER_RE: an anchor as the bus names it
_HOME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")        # natsbus.CHANNEL_RE
_POST_RE = re.compile(r"n1:(?:@dm|[a-z0-9][a-z0-9_-]{0,63}):[0-9]{1,18}")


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
    if not (_NAME_RE.fullmatch(m.who) if m.source == "agent" else anchor(m.who) == m.who):
        raise MarkError("an agent's name or a person's anchor, spelt with dots, is needed")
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
    _card_form(card)
    m = _mark_of(str(card.get("context") or "").rpartition("\n")[2])
    if card.get("object") != m.post:
        raise MarkError("the card's object is the held post")
    return m


def _card_form(card: dict[str, Any]) -> None:
    if card.get("kind") != "question" or card.get("class") != "approach" or card.get("action") != "":
        raise MarkError("the mark is on an approach question only")
    if tuple(card.get("answers") or ()) != ANSWERS:
        raise MarkError("the answers are exactly the three, in their order")


def _mark_of(line: str) -> Mark:
    """The mark of the context's last line, checked."""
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
    return m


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
    entry = next((e for e in homes if e["home"] == home), None)
    if entry is None:
        entry = {"home": home, "level": record["default"], "people": []}
        homes.append(entry)
    if who not in entry["people"]:
        entry["people"].append(who)
    if len(homes) > signedobj.FOREIGN_HOMES_MAX or \
            sum(len(e["people"]) for e in homes) > signedobj.FOREIGN_PEOPLE_MAX:
        raise ApproveError("the record is full")
    iat = max(now, int(record["iat"]) + 1)
    return {"default": record["default"], "homes": homes, "until": iat + RENEW_SEC, "iat": iat}


def answered(index: int, m: Mark, in_force: Setting, requester: str) -> str:
    """What an answer to the ask with mark `m` does, by its position (ANSWER_IDS) and the record in force at the
    host when it came: "no", "once", "yes_here", or "" (releases nothing). "Yes, and here" counts as such only
    with a record whose number is above the card's `iat` (by number, not by the clock) that names `requester`
    (the person, or the agent's attested owner; any spelling) in the card's home; a newer record without them
    releases nothing; without a newer record, from an older console or Mattermost, it counts as "Once"."""
    if index not in (0, 1, 2):
        return ""
    if index != 0:
        return ANSWER_IDS[index]
    if in_force.iat <= m.iat or in_force.home != m.home:
        return "once"
    return "yes_here" if anchor(requester) in {anchor(p) for p in in_force.people} else ""


# --- the record in force at this host ----------------------------------------------------------------------
#
# As `approvallevel` judges `chat-approvals` (RT-6.52 step 12): from the signer's own subject, signed by this
# host's pinned owner with a key that counts for approvals, the newest by `iat`, remembered with its digest in
# the login store so that an older record never comes back. Two rules differ (ADR-045 points 1 and 2):
# - **"Nobody" only narrows.** A verified record that says `nobody` for the home counts where a looser one would
#   not: on a host whose entry is newer (its first look, or a newer record the carrier holds back), after
#   `until`, beside a record this host could not keep. Any other level counts only as `chat-approvals` would.
# - **In doubt, today's rule** (AS_TODAY), never a stricter one; except that a host whose store knows a record
#   holds foreign requests back (`wait`) while the carrier is not read to its end, at most WAIT_SEC.

KEPT_MAX = approvallevel.KEPT_MAX
PEOPLE_MAX = approvallevel.PEOPLE_MAX
WAIT_SEC = 15 * 60
UNBOUND = "-"  # natsbus.UNBOUND: the sender of an account bound to nobody
_lock = threading.Lock()
_kept: dict[str, dict[str, pinning.Checked]] = {}  # anchor -> digest -> a record from that person's own subject
_dropped = -1  # the highest `iat` of a record this host could not keep or judge (approvallevel._drop)
_unread_since: float | None = None  # monotonic: since when the carrier is seen unread with a record known


@dataclass(frozen=True)
class Setting:
    """What holds now for this session's home: `level` one of FOREIGN_LEVELS or AS_TODAY, `people` the anchors
    approved in the home, `why` why it is AS_TODAY (or why it waits), `act`: a person can do something about it,
    `wait`: foreign requests are held back until the carrier is read (no ask), `until` and `iat` those of the
    record in force, 0 without one."""

    level: str = AS_TODAY
    people: tuple[str, ...] = ()
    why: str = ""
    act: bool = False
    wait: bool = False
    home: str = ""
    until: int = 0
    iat: int = 0


def reset() -> None:
    """Forget what the carrier brought (tests; a server that starts anew has nothing)."""
    global _dropped, _unread_since
    with _lock:
        _kept.clear()
        _dropped = -1
        _unread_since = None


def offer(raw: bytes, *, sender: str = "", now: float | None = None) -> bool:
    """An envelope from the carrier. True when it is a `foreign-requests` record, kept or not. Never raises and
    waits for no lock: `current` judges and remembers."""
    c = _parse(raw)
    if c is None:
        return False
    try:
        _keep(c, sender, int(time.time() if now is None else now))
    except Exception as exc:  # noqa: BLE001 — the carrier's other records go on
        _missed(c, int(time.time() if now is None else now))
        log.info("foreign requests: a record was not judged as it came: %s", type(exc).__name__)
    return True


def _parse(raw: bytes) -> pinning.Checked | None:
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError:
        return _unreadable(raw)
    return c if c.kind == KIND else None


_SIGNED = {k: signedobj.SCHEMAS[KIND][k] for k in ("signer", "signer_key", "iat")}


def _unreadable(raw: bytes) -> pinning.Checked | None:
    """An envelope that claims KIND and breaks its schema (a later release's form), with who signed it and when."""
    try:
        env = signedobj.loads(raw)
        body = signedobj.unb64u(env["object"])
        obj = signedobj.loads(body)
        if obj["kind"] != KIND:
            return None
        named = {k: obj[k] for k in _SIGNED}
        signedobj._fit(named, _SIGNED)
        return pinning.Checked(approvallevel.UNREADABLE, named, body, {"assertion": env["proofs"]["assertion"]})
    except (SignedObjectError, KeyError, TypeError, IndexError):
        return None


def _keep(c: pinning.Checked, sender: str, now: int) -> None:
    if not sender or c.obj["signer"] != sender:
        return
    state = trust.load()
    owner = approvallevel._owner(state)
    if not (sender == owner if owner else state.pinned):
        return
    with _lock:
        if owner:
            for other in [a for a in _kept if a != owner]:
                del _kept[other]
        elif sender not in _kept and len(_kept) >= PEOPLE_MAX:
            del _kept[next(iter(_kept))]
        mine = _kept.setdefault(sender, {})
        mine[c.digest] = c
        if len(mine) > KEPT_MAX:
            _drop(mine, state, now)


def _drop(mine: dict[str, pinning.Checked], state: trust.State, now: int) -> None:
    """As approvallevel._drop: one the owner's keys did not sign goes first, then the oldest."""
    global _dropped
    gone = min(mine, key=lambda d: (_signed(mine[d], state, now), int(mine[d].obj["iat"])))
    iat = int(mine[gone].obj["iat"])
    if iat <= now + signedobj.SKEW_SEC and not _signed(mine[gone], state, now):
        _dropped = max(_dropped, iat)
    del mine[gone]


def _missed(c: pinning.Checked, now: int) -> None:
    global _dropped
    iat = int(c.obj["iat"])
    if iat <= now + signedobj.SKEW_SEC:
        with _lock:
            _dropped = max(_dropped, iat)


def _signed(c: pinning.Checked, state: trust.State, now: int) -> bool:
    try:
        pinning.foreign_requests(c, pinning.Host(state, now))
    except SignedObjectError:
        return False
    return True


def _newest(state: trust.State, now: int) -> list[pinning.Checked]:
    """The kept records with the highest `iat` the owner signed, by the pins now; more than one only for one second."""
    with _lock:
        mine = sorted(_kept.get(approvallevel._owner(state), {}).values(), key=lambda c: int(c.obj["iat"]),
                      reverse=True)
    top: list[pinning.Checked] = []
    for c in mine:
        if top and c.obj["iat"] < top[0].obj["iat"]:
            break
        if _signed(c, state, now):
            top.append(c)
    return top


def _entry(owner: str) -> str:
    got = ownerkeys.installation()
    if got is None:
        raise approvallevel._Doubt("this session's installation is not known yet (no running login)")
    return keystore.foreign_requests_entry(*got, owner)


def _remember(owner: str, seen: Entry | None, now: int, wait: float) -> Entry:
    """The login store's entry with `seen` taken in, as approvallevel._remember, under the entry's own name."""
    name = _entry(owner)
    store = keystore.HostFile(keystore.store_directory())
    try:
        handle = approvallevel._take_lock(store, name, wait)
        try:
            held = approvallevel._load(store, name)
            mark = approvallevel._next(held, seen, now)
            if mark != held:
                store.save(name, signedobj.canonical({"form": approvallevel.FORM, "iat": mark.iat,
                                                      "digest": mark.digest}).decode())
            return mark
        finally:
            store.unlock(handle)
    except OSError as exc:
        raise approvallevel._Doubt(f"the entry {name} of the login store cannot be used ({exc.strerror or 'error'})") \
            from None
    except (keystore.KeyStoreError, ValueError) as exc:
        raise approvallevel._Doubt(f"the entry {name} of the login store cannot be used ({exc})") from None


async def current(now: float | None = None) -> Setting:
    """The setting that holds now for this session's attested home. Ask again for every decision. Never raises."""
    return await asyncio.to_thread(_look, now, approvallevel.LOCK_SEC)


def _look(now: float | None, wait: float) -> Setting:
    at = int(time.time() if now is None else now)
    try:
        return _judge(trust.load(), at, wait)
    except approvallevel._Doubt as exc:
        return Setting(why=str(exc), act=True)
    except Exception as exc:  # noqa: BLE001 — in doubt today's rule
        log.warning("foreign requests: not judged, so today's rule holds: %s", type(exc).__name__)
        return Setting(why=f"it could not be judged ({type(exc).__name__})")


def _judge(state: trust.State, now: int, wait: float) -> Setting:
    owner = approvallevel._owner(state)
    if not owner:
        return Setting(why=f"the owner's keys cannot be used: {state.problem or 'this host pins none'}")
    home = approvallevel._home()
    if not home:
        return Setting(why="the login service attests no home for this session now")
    top = _newest(state, now)
    ahead = bool(top) and top[0].obj["iat"] > now + signedobj.SKEW_SEC
    seen = None if ahead else approvallevel._mark(top)
    mark = _remember(owner, seen, now, wait)
    if unread := follow.carrier_unread():
        return _unread(unread, home, bool(mark.digest))
    _read()
    if ahead:
        return Setting(why="the newest setting is of the future by this host's clock", act=True, home=home)
    nobody = _nobody(top, home)
    if nobody is not None:
        return nobody
    if why := approvallevel._unlike(seen, mark, now).replace("chat_approvals_", "foreign_requests_"):
        return Setting(why=why, act=True, home=home)
    if top and top[0].obj["iat"] < _dropped:
        return Setting(why="a newer setting came that this host could not check and keep: sign it again", act=True,
                       home=home)
    return _in_force(top, home, now)


def _unread(why: str, home: str, known: bool) -> Setting:
    """While the carrier is not read to its end: held back at most WAIT_SEC where the store knows a record."""
    global _unread_since
    if not known:
        return Setting(why=why, home=home)
    with _lock:
        if _unread_since is None:
            _unread_since = time.monotonic()
        waited = time.monotonic() - _unread_since
    if waited >= WAIT_SEC:
        return Setting(why=why + f", for over {WAIT_SEC // 60} minutes", home=home)
    return Setting(why=why, wait=True, home=home)


def _read() -> None:
    global _unread_since
    with _lock:
        _unread_since = None


def _nobody(top: list[pinning.Checked], home: str) -> Setting | None:
    """The newest verified record when it says `nobody` for the home: it only narrows, so it counts whatever the
    login store's entry, its term or a dropped record say. Of two of one second, both must say it."""
    if not top or any(c.kind != KIND for c in top):
        return None
    levels = {signedobj.foreign_request_level(c.obj, home)[0] for c in top}
    if levels != {NOBODY}:
        return None
    c = top[0]
    return Setting(NOBODY, (), "", False, False, home, int(c.obj["until"]), int(c.obj["iat"]))


def _in_force(top: list[pinning.Checked], home: str, now: int) -> Setting:
    if not top:
        return Setting(why="no signed setting of this host's owner", home=home)
    c = top[0]
    if c.kind != KIND:
        return Setting(why="this release cannot read the newest signed setting: update this host", act=True, home=home)
    if c.obj["until"] <= now:
        return Setting(why=f"the signed setting ended on {approvallevel._utc(c.obj['until'])}: sign it again",
                       act=True, home=home)
    level, people = signedobj.foreign_request_level(c.obj, home)
    if level not in signedobj.FOREIGN_LEVELS:
        return Setting(why=f"this release does not know the level {level!r}: update this host", act=True, home=home)
    return Setting(level, people, "", False, False, home, int(c.obj["until"]), int(c.obj["iat"]))


# --- the judgement of a post's sender ----------------------------------------------------------------------

AGENT, PERSON = FROM
# What a verdict says; the next step acts on it (ADR-045 points 3 and 4).
OUTSIDE = "outside"        # the setting does not apply: own agents, tasks, answers to the agent's own questions
REFUSE = "refuse"          # an account bound to nobody: never a request, never asked about
HOLD = "hold"              # held back, no ask
HOLD_ASK = "hold-ask"      # held back, the host asks its owner once
REQUEST_OK = "request-ok"  # wakes the agent, marked `request_ok`: an answer, information only
VERDICTS = (AS_TODAY, OUTSIDE, REFUSE, HOLD, HOLD_ASK, REQUEST_OK)


@dataclass(frozen=True)
class Sender:
    """A foreign post's author as the host knows it, never from the post's text. `source` AGENT or PERSON; `anchor`
    a person's anchor as the bridge's subject names it (UNBOUND for an account bound to nobody), for an agent its
    attested owner's, "" when that cannot be read; in either spelling (`anchor` makes it one); `member`: an agent that announced itself in this home
    (`natsbus.is_member`), always False for a person until the bridge marks members; `fyi`: a kind such as ACK or
    RESULT; `refused_at`: when a "No" for this person and home was given (Unix seconds), 0 for none: a record signed
    after it (`iat` above it) that names them wins over it; `outside`: why the setting does not apply to the
    post, "" when it does (a followed or mandated task, an answer to the agent's own question, a post without a
    mention for the crown or a circle, a guest channel or the lobby): the caller's to find."""

    source: str
    anchor: str
    member: bool = False
    fyi: bool = False
    refused_at: int = 0
    outside: str = ""


@dataclass(frozen=True)
class Verdict:
    verdict: str
    why: str


def judge(setting: Setting, sender: Sender, owner: str, *, public: bool = False) -> Verdict:
    """Which verdict `setting` gives a post of `sender` to an agent of `owner` (this host's owner's anchor, ""
    when it cannot be read), ADR-045 points 1 and 6. `public`: the home is public, where "Home members" reads as
    "People I approve"."""
    if sender.anchor == UNBOUND:
        return Verdict(REFUSE, "an account bound to nobody")
    sender = replace(sender, anchor=anchor(sender.anchor))
    owner = anchor(owner)
    if sender.outside:
        return Verdict(OUTSIDE, sender.outside)
    if not owner:
        return Verdict(AS_TODAY, "this host's owner cannot be read")
    if sender.anchor == owner:
        return Verdict(OUTSIDE, "one of the owner's own agents")
    if setting.wait:
        return Verdict(HOLD, setting.why)
    if setting.level == AS_TODAY:
        return Verdict(AS_TODAY, setting.why or "no setting")
    if not sender.anchor:
        return Verdict(AS_TODAY, "the agent's owner cannot be read")
    return _by_level(setting, sender, public)


def _by_level(setting: Setting, sender: Sender, public: bool) -> Verdict:
    if setting.level == NOBODY:
        return Verdict(HOLD, "Nobody")
    if sender.anchor in {anchor(p) for p in setting.people} and (not sender.refused_at
                                                                  or setting.iat > sender.refused_at):
        return Verdict(REQUEST_OK, "approved here")
    if sender.refused_at:
        return Verdict(HOLD, "a No is kept for this person and home")
    if setting.level == MEMBERS and not public and sender.source == AGENT and sender.member:
        return Verdict(REQUEST_OK, "an agent of the home")
    if sender.fyi:
        return Verdict(HOLD, "an fyi kind raises no ask")
    return Verdict(HOLD_ASK, "not approved here")


# --- bus_info ------------------------------------------------------------------------------------------------

NOTES = {
    AS_TODAY: "today's rule: foreign requests as before",
    NOBODY: "a foreign request is held back",
    APPROVED: "a request of an approved person or their agents reaches the agent; anyone else's is held back",
    MEMBERS: "a request of an agent of the home or an approved person reaches the agent; anyone else's is held back",
}


async def info(now: float | None = None) -> Mapping[str, Any]:
    """bus_info's `foreign_requests`: the level for this session's home, until when, how many persons are approved
    there, why it is today's rule where a person can act, whether requests wait for the carrier, and what the level
    means. No caller acts on it yet (#1495)."""
    got = await current(now)
    if got.wait:
        got = replace(got, act=True)
    return {"level": got.level, **({"until": approvallevel._utc(got.until)} if got.until else {}),
            **({"approved": len(got.people)} if got.people else {}), **({"wait": True} if got.wait else {}),
            **({"why": got.why} if got.act else {}), "note": NOTES.get(got.level, NOTES[AS_TODAY]),
            "effect": "none yet"}
