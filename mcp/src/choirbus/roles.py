"""Steering roles (RT-6.70, #1643, ADR-026's amendment of 2026-12-30): the readers of the two unsigned
records and of the reviewer's presence key, pure and without I/O.

- The owner's *wish* on `<presence>.wish.<home>.<agent>.<role>.<anchor>`:
  `{"v":1,"role":"crown"|"reviewer","want":"on"|"end","iat":…,"until":…}`. The subject's role token is
  `crown` or `reviewer` and the body's `role` must equal it.
- The crown holder's *role record* on `<presence>.role.<home>.<holder>`:
  `{"v":1,"reviewers":[{"agent","since","state","until"?}],"wishes":[{"agent","role","iat",
  "outcome","why"?}]}`. It carries no write time of its own: which record counts, and which is the
  newest, goes by the stream's message time (RT-6.70 step 5). An outcome's `iat` is the wish's `iat`,
  kept as the wish's identifier: it is compared for equality only (this outcome belongs to that wish),
  never as earlier or later, since it comes from the console's clock. The body is at most
  MAX_ROLE_RECORD_BYTES, below `PRESENCE`'s message limit with room for headers; the holder fits it
  with `fit_role_record` before it writes.
- The reviewer host's presence key `review`: `{"state":"active"|"ending","until"?}`.

Two clocks. `written` is the server's time of the message (the JetStream message time, in seconds),
the same for every reader; `now` is the reader's own clock.
- `written` judges how the writer formed a value: an `ending` until (in the role record and in
  `review`) lies at most ENDING_MAX_SEC + SKEW_SEC after it, so a writer whose clock runs up to a
  minute ahead of the server's still passes, and every reader decides alike whatever its own clock.
- `now` judges what is still in force: an `ending` entry whose until is not after `now` is left out
  of the role record, and an `ending` review is `lapsed`. An outcome carries no until, so the reader
  keeps every outcome; the holder drops them when it writes (RT-6.70 step 5).
- The wish keeps its own `iat`/`until` against `now`: the console writes it with its clock, and its
  end is its own `until`; its `iat` may lie at most SKEW_SEC ahead of `now`. The crown events a wish
  sets off (the claims step aside once per wish; the wish is used once the wished agent wore the crown
  after it) go by the wish message's server time, which the holder takes from the message, not by
  `iat`: a console clock that is off moves no crown event. The decoder needs neither.

Every reader refuses the whole value on any fault, with a short reason; the shared cases are
tests/vectors/roles.json. Each decoder returns the value or a `Refused`. Every integer field
(`v`, `iat`, `until`, `since`) refuses a float and a boolean.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from choirbus.natsbus import AGENT_RE, _wellformed

CROWN_WISH_SEC = 3600  # the longest term of a crown wish (until - iat)
REVIEWER_WISH_SEC = 28800  # the longest term of a reviewer wish
ENDING_MAX_SEC = 28800  # an `ending` role's until lies at most this far (+ SKEW_SEC) after `written`
MAX_REVIEWERS = 8  # reviewers in one role record
AUTO_REVIEWERS = 3  # reviewers the holder assigns by itself; the owner's wishes go up to MAX_REVIEWERS
MAX_OUTCOMES = 16  # wish outcomes in one role record: one per own agent and role at most
SKEW_SEC = 60  # how far a wish's iat may lie ahead of now, and the slack on an ending until's term
MAX_WISH_BYTES = 256
RECORD_KEPT_SEC = 24 * 3600  # PRESENCE keeps a message this long: an older record counts for no reader
MAX_DEPTH = 8  # containers nested in a body; the role record needs three
MAX_ROLE_RECORD_BYTES = 3840  # the body; PRESENCE's max_msg_size is 4096 (presenceMaxMsgSize), the rest for headers
MAX_WHY = 120  # characters of a declined wish's reason
MAX_WHY_BYTES = 240  # its UTF-8 bytes; whichever bound is hit first refuses
MARKS_MAX = 3  # combining marks in a row in a reason (machine.MARKS_MAX)



def server_based(now: float, server_clock: float) -> int:
    """The base of an `ending` role's `until` (RT-6.70 step 5): this host's clock, or the server's time now
    (natsbus.NatsBus.server_clock) where this host's runs ahead of it, since every reader holds `until` to
    ENDING_MAX_SEC (+ SKEW_SEC) after the record's server time; `server_clock` 0.0: not known, this host's clock.
    Never the newest stamp seen (`server_now`): it stands still while nothing comes and after a restart is an
    old message's, so a role ended after a long sleep would be stamped ended at once."""
    return int(min(now, server_clock) if server_clock else now)


def held_down(until: int, server_clock: float) -> int:
    """An `ending` until stamped by this host's clock while the server's was not known (`server_based`), lowered
    to ENDING_MAX_SEC after the server's time now once that is known, so a host clock ahead does not keep it
    beyond the readers' limit; never raised, and 0 (none) stays 0."""
    return min(until, int(server_clock) + ENDING_MAX_SEC) if until and server_clock else until


ROLES = ("crown", "reviewer")
WANTS = ("on", "end")
STATES = ("active", "ending")
OUTCOMES = ("done", "declined", "used")
_TERM = {"crown": CROWN_WISH_SEC, "reviewer": REVIEWER_WISH_SEC}

# A reason's characters follow machine.py's rule for machine names (origin/dev, #1623): every one
# printable (str.isprintable), none of INVISIBLE_RE's set (characters str.isprintable counts but that
# show as nothing), at most MARKS_MAX combining marks in a row. The set and the limit are machine's,
# character for character; once dev is merged, import machine.INVISIBLE_RE and machine.MARKS_MAX
# instead of these copies. Two points stay stricter here on purpose: a reason is not stripped (machine
# strips a name first, so a newline at its end passes there), and _stacked counts every mark
# category, spacing marks (Mc) too, where machine counts Mn and Me only.
INVISIBLE_RE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
                          "\U000e0100-\U000e01ef]")


@dataclass(frozen=True)
class Refused:
    """A value every reader drops, with its reason code (the vectors' `refused`)."""
    reason: str


class _Bad(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Wish:
    role: str
    want: str
    iat: int
    until: int

    def to_json(self) -> dict[str, Any]:
        return {"v": 1, "role": self.role, "want": self.want, "iat": self.iat, "until": self.until}


@dataclass(frozen=True)
class Reviewer:
    agent: str
    since: int
    state: str
    until: int | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"agent": self.agent, "since": self.since, "state": self.state}
        if self.until is not None:
            out["until"] = self.until
        return out


@dataclass(frozen=True)
class Outcome:
    agent: str
    role: str
    iat: int
    outcome: str
    why: str | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"agent": self.agent, "role": self.role, "iat": self.iat, "outcome": self.outcome}
        if self.why is not None:
            out["why"] = self.why
        return out


@dataclass(frozen=True)
class RoleRecord:
    reviewers: tuple[Reviewer, ...]
    wishes: tuple[Outcome, ...]

    def to_json(self) -> dict[str, Any]:
        return {"v": 1, "reviewers": [r.to_json() for r in self.reviewers],
                "wishes": [w.to_json() for w in self.wishes]}


@dataclass(frozen=True)
class Review:
    state: str
    until: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {"state": self.state} if self.until is None else {"state": self.state, "until": self.until}


# -- helpers -----------------------------------------------------------------------------------------

def _load(raw: bytes, limit: int) -> dict[str, Any]:
    """The body as JSON, or `json` for one that is not readable: not JSON, nested past what the reader parses, or
    with a text (a key or a string value) that has no UTF-8 form. An unreadable record counts as none."""
    if len(raw) > limit:
        raise _Bad("size")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _Bad("json") from None
    if not _texts_wellformed(value):
        raise _Bad("json")
    return _obj(value)


def _texts_wellformed(value: object) -> bool:
    """Every key and string in `value` has a UTF-8 form (natsbus._wellformed), and it nests at most MAX_DEPTH
    containers deep, so every reader judges alike whatever its parser's own bound; walked without recursion."""
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, str):
            if not _wellformed(item):
                return False
        elif isinstance(item, dict | list):
            if depth >= MAX_DEPTH:
                return False
            inner = [*item.keys(), *item.values()] if isinstance(item, dict) else item
            stack.extend((x, depth + 1) for x in inner)
    return True


def _obj(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Bad("shape")
    return value


def _keys(obj: dict[str, Any], required: set[str], optional: frozenset[str] = frozenset()) -> None:
    keys = set(obj)
    if not required <= keys or keys - required - optional:
        raise _Bad("key")


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _Bad("type")
    return value


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise _Bad("type")
    return value


def _one_of(value: object, allowed: tuple[str, ...], reason: str) -> str:
    if _str(value) not in allowed:
        raise _Bad(reason)
    return str(value)


def _agent(value: object) -> str:
    name = _str(value)
    if not AGENT_RE.fullmatch(name):
        raise _Bad("agent")
    return name


def _stacked(text: str) -> bool:
    """Whether more than MARKS_MAX combining marks stand in a row, of any mark category (Mn, Mc,
    Me): stricter than machine._stacked, which lets a spacing mark (Mc) through and restart the run."""
    run = 0
    for ch in text:
        run = run + 1 if unicodedata.category(ch).startswith("M") else 0
        if run > MARKS_MAX:
            return True
    return False


def _why(value: object) -> str:
    text = _str(value)
    if not text.strip() or len(text) > MAX_WHY or len(text.encode("utf-8")) > MAX_WHY_BYTES:
        raise _Bad("why")
    if not text.isprintable() or INVISIBLE_RE.search(text) or _stacked(text):
        raise _Bad("why")
    return text


def _version(obj: dict[str, Any]) -> None:
    if type(obj["v"]) is not int or obj["v"] != 1:  # neither 1.0 nor true
        raise _Bad("v")


def _not_future(iat: int, now: int) -> None:
    if iat > now + SKEW_SEC:
        raise _Bad("future")


# -- the wish ----------------------------------------------------------------------------------------

def decode_wish(raw: bytes, subject_role: str, now: int) -> Wish | Refused:
    """The owner's wish as a reader keeps it, or why every reader drops it. `subject_role` is the
    subject's role token; a wish is kept while `now < until`, its `iat` at most SKEW_SEC ahead."""
    try:
        return _wish(raw, subject_role, now)
    except _Bad as bad:
        return Refused(bad.reason)


def _wish(raw: bytes, subject_role: str, now: int) -> Wish:
    obj = _load(raw, MAX_WISH_BYTES)
    _keys(obj, {"v", "role", "want", "iat", "until"})
    _version(obj)
    iat, until = _int(obj["iat"]), _int(obj["until"])
    want = _str(obj["want"])
    if subject_role not in ROLES:
        raise _Bad("subject")
    role = _one_of(obj["role"], ROLES, "role")
    if role != subject_role:
        raise _Bad("subject")
    if want not in WANTS:
        raise _Bad("want")
    if until <= iat or until - iat > _TERM[role]:
        raise _Bad("term")
    _not_future(iat, now)
    if now >= until:
        raise _Bad("lapsed")
    return Wish(role=role, want=want, iat=iat, until=until)


# -- the role record ---------------------------------------------------------------------------------

def decode_role_record(raw: bytes, now: int, written: int) -> RoleRecord | Refused:
    """The crown holder's role record, or why every reader drops it. `written` is the message's server
    time: an `ending` until lies at most ENDING_MAX_SEC + SKEW_SEC after it. An `ending` entry whose
    until is not after `now` is left out of the value (its host has ended the echo); the record stays."""
    try:
        return _role_record(raw, now, written)
    except _Bad as bad:
        return Refused(bad.reason)


def _role_record(raw: bytes, now: int, written: int) -> RoleRecord:
    obj = _load(raw, MAX_ROLE_RECORD_BYTES)
    _keys(obj, {"v", "reviewers", "wishes"})
    _version(obj)
    reviewers = _list(obj["reviewers"], MAX_REVIEWERS)
    wishes = _list(obj["wishes"], MAX_OUTCOMES)
    revs = [_reviewer(entry, written) for entry in reviewers]
    outs = [_outcome(entry) for entry in wishes]
    if len({r.agent for r in revs}) != len(revs) or len({(o.agent, o.role) for o in outs}) != len(outs):
        raise _Bad("duplicate")
    live = tuple(r for r in revs if r.until is None or r.until > now)
    return RoleRecord(reviewers=live, wishes=tuple(outs))


def _list(value: object, most: int) -> list[Any]:
    if not isinstance(value, list):
        raise _Bad("type")
    if len(value) > most:
        raise _Bad("count")
    return value


def _reviewer(entry: object, written: int) -> Reviewer:
    obj = _obj(entry)
    _keys(obj, {"agent", "since", "state"}, frozenset({"until"}))
    agent, since = _agent(obj["agent"]), _int(obj["since"])
    state = _one_of(obj["state"], STATES, "state")
    until = _until(obj, state, written)
    return Reviewer(agent=agent, since=since, state=state, until=until)


def _until(obj: dict[str, Any], state: str, written: int) -> int | None:
    """An `ending` state's until, required there and refused on `active`, at most ENDING_MAX_SEC +
    SKEW_SEC after the message's server time `written`."""
    if ("until" in obj) != (state == "ending"):
        raise _Bad("until")
    if state != "ending":
        return None
    until = _int(obj["until"])
    if until - written > ENDING_MAX_SEC + SKEW_SEC:
        raise _Bad("term")
    return until


def _outcome(entry: object) -> Outcome:
    obj = _obj(entry)
    _keys(obj, {"agent", "role", "iat", "outcome"}, frozenset({"why"}))
    agent, iat = _agent(obj["agent"]), _int(obj["iat"])
    role = _one_of(obj["role"], ROLES, "role")
    outcome = _one_of(obj["outcome"], OUTCOMES, "outcome")
    if outcome == "used" and role != "crown":
        raise _Bad("outcome")
    if ("why" in obj) != (outcome == "declined"):
        raise _Bad("why")
    why = _why(obj["why"]) if outcome == "declined" else None
    return Outcome(agent=agent, role=role, iat=iat, outcome=outcome, why=why)


# -- the reviewer's presence key ---------------------------------------------------------------------

def decode_review(value: object, now: int, written: int) -> Review | Refused:
    """The presence key `review` of a reviewer's host, already parsed from the presence JSON, or
    why a reader takes it for no review at all. `written` is the presence message's server time, which
    an `ending` until's term is measured from; an `ending` review is over at its until by `now`."""
    try:
        return _review(value, now, written)
    except _Bad as bad:
        return Refused(bad.reason)


def _review(value: object, now: int, written: int) -> Review:
    obj = _obj(value)
    _keys(obj, {"state"}, frozenset({"until"}))
    state = _one_of(obj["state"], STATES, "state")
    until = _until(obj, state, written)
    if until is not None and now >= until:
        raise _Bad("lapsed")
    return Review(state=state, until=until)


# -- the holder writes -------------------------------------------------------------------------------

@dataclass(frozen=True)
class HeldOutcome:
    """An outcome as the crown holder keeps it, with its wish's `until` (the record carries none)."""
    outcome: Outcome
    until: int


class RecordTooLarge(ValueError):
    """The reviewers and the outcomes that must stay do not fit MAX_ROLE_RECORD_BYTES."""


def encode_role_record(reviewers: Sequence[Reviewer], outcomes: Sequence[Outcome]) -> bytes:
    """The role record's wire form: compact JSON in UTF-8, as the holder writes it."""
    record = RoleRecord(reviewers=tuple(reviewers), wishes=tuple(outcomes))
    return json.dumps(record.to_json(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fit_role_record(reviewers: Sequence[Reviewer], wishes: Sequence[HeldOutcome], now: int) -> bytes:
    """The role record the holder writes (RT-6.70 step 5): it measures before it writes, so the body
    is at most MAX_ROLE_RECORD_BYTES with at most MAX_OUTCOMES outcomes, and decodes through
    `decode_role_record`.

    `wishes` come in the order the holder recorded their outcomes, the oldest first. Outcomes are
    dropped, one at a time, until both bounds hold: first the expired ones (their wish's `until` not
    after the holder's `now`), then the oldest by that order. "Oldest" never compares `iat` values: an
    outcome's `iat` is its wish's identifier, written by the console's clock, compared for equality only.
    A reviewer is never dropped, and neither is a `used` outcome whose wish is still valid: dropped, a
    holder that restarts would take the crown wish for a new one and hand the crown over a second time.
    The kept outcomes keep their order.

    If the reviewers and those protected outcomes alone break a bound (eight `ending` reviewers
    with 128-character names leave room for eleven `used` outcomes with such names), it raises RecordTooLarge rather
    than drop a protected outcome: the holder then writes nothing, and the last record keeps counting.
    More than MAX_REVIEWERS reviewers raise it too."""
    if len(reviewers) > MAX_REVIEWERS:
        raise RecordTooLarge("reviewers")
    dropped: set[int] = set()
    for index in _drop_order(wishes, now):
        raw = _fits(reviewers, wishes, dropped)
        if raw is not None:
            return raw
        dropped.add(index)
    raw = _fits(reviewers, wishes, dropped)
    if raw is None:
        raise RecordTooLarge("protected outcomes")
    return raw


def _protected(held: HeldOutcome, now: int) -> bool:
    return held.outcome.outcome == "used" and held.until > now


def _drop_order(wishes: Sequence[HeldOutcome], now: int) -> list[int]:
    """The indexes of the droppable outcomes, in the order they go: expired first, then by position."""
    free = [i for i, held in enumerate(wishes) if not _protected(held, now)]
    return sorted(free, key=lambda i: (wishes[i].until > now, i))


def _fits(reviewers: Sequence[Reviewer], wishes: Sequence[HeldOutcome], dropped: set[int]) -> bytes | None:
    kept = [held.outcome for i, held in enumerate(wishes) if i not in dropped]
    if len(kept) > MAX_OUTCOMES:
        return None
    raw = encode_role_record(reviewers, kept)
    return raw if len(raw) <= MAX_ROLE_RECORD_BYTES else None


# -- which record counts ----------------------------------------------------------------------------

@dataclass(frozen=True)
class RoleCandidate:
    """One agent's last message on `<presence>.role.<home>.<agent>`: its raw body, the server's time of
    the message, and that agent's attestation `owner.anchor` in token form, None when unknown. It carries no
    home: the caller passes only the records of one home, as its consumer filter `<presence>.role.<home>.*`
    (and, on the host, natsbus's check of the subject's home) guarantees."""
    agent: str
    raw: bytes
    written: int
    owner: str | None


@dataclass(frozen=True)
class PickedRecord:
    """The role record that counts and the agent that wrote it."""
    agent: str
    record: RoleRecord

    def to_json(self) -> dict[str, Any]:
        return {"agent": self.agent, "record": self.record.to_json()}


def pick_record(records: Sequence[RoleCandidate], holder: str | None, since: int | None, owner: str | None,
                now: int) -> PickedRecord | None:
    """Which role record counts (RT-6.70 step 5), the one rule the host and the console share; the
    shared cases are tests/vectors/roles.json, `pick`. Server times alone decide, never a time inside a
    record.

    1. The current crown holder's record (`holder`, None without a holder or a coordinator) when the
       server wrote it at or after the holder's takeover (`since`, the server's time of the crown claim
       it took the crown with: its place in the claim order, carried through the 23 h renewals, never the
       renewal message's time; None skips this rule) and it decodes.
    2. Otherwise, of the records whose writer's attestation `owner.anchor` equals `owner` (the
       `home_owner`; an unknown one never matches), the newest by server time that decodes. In a tie of
       `written`, the agent name that sorts first (by code point) counts.
    3. Otherwise None.

    A record that does not decode (`decode_role_record` with `now` and its `written`) counts as if it
    were not there, the holder's too: the rule goes on to the next one. So does one the server wrote
    RECORD_KEPT_SEC or more before `now`, as long as `PRESENCE` keeps a message, so a reader that still
    holds it decides as one started later, which never got it."""
    records = [c for c in records if now - c.written < RECORD_KEPT_SEC]
    held = _holder_record(records, holder, since, now)
    return held if held is not None else _owner_record(records, owner, now)


def _decoded(candidate: RoleCandidate, now: int) -> PickedRecord | None:
    record = decode_role_record(candidate.raw, now, candidate.written)
    return None if isinstance(record, Refused) else PickedRecord(agent=candidate.agent, record=record)


def _holder_record(records: Sequence[RoleCandidate], holder: str | None, since: int | None,
                   now: int) -> PickedRecord | None:
    if holder is None or since is None:
        return None
    for candidate in records:
        if candidate.agent == holder and candidate.written >= since:
            return _decoded(candidate, now)
    return None


def _owner_record(records: Sequence[RoleCandidate], owner: str | None, now: int) -> PickedRecord | None:
    if owner is None:
        return None
    ours = [c for c in records if c.owner == owner]
    for candidate in sorted(ours, key=lambda c: (-c.written, c.agent)):
        picked = _decoded(candidate, now)
        if picked is not None:
            return picked
    return None
