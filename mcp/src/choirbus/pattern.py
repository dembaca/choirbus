"""A home's organisation pattern, as its owner signed it (ADR-026 point 3, #807): read, shown, and in `ad-hoc` no crown.

The owner's console login publishes a `pattern` record (signedobj.py) on the follow's trust carrier
(`<trust>.<home>.<owner anchor>`, RT-6.54 step 2): `coordinator`, today's crown, or `ad-hoc`, no crown. A record
is taken only on its signer's own subject (the subject's anchor is the record's `signer`); one re-sent on another
person's subject is dropped without a word. This module judges it as the follow judges its record (follow.py), in that order: the signer is this host's pinned
owner with a live pin, the credential is one of that owner's keys, the assertion verifies, `iat` is not in the
future (pinning.pattern). Per home the newest `iat` is kept (of two of the same second the one first by `_newer`'s
order, whatever came first), in memory and for at most `HOMES_MAX` homes; an older
record replayed changes nothing. A record this host refuses for a reason of its own (`follow.HOST_SIDE`), on its
owner's own subject, suspends the home as the follow's `_suspend` does.

At each use (`current`) the kept record is judged again against the pins as they are then, its term (`until`) is
checked, and its signer must be the home's owner **as the session's own login record states it**: the login
service's attestation of this agent (`bind`) names the session's home as `home` and a `home_owner` equal to the
signer and to the attestation's `owner_anchor`; never the crown holder's record (`CrownView.home_owner`), which is
empty once nobody holds. Anything in doubt is `coordinator`, today's behaviour.

Its one effect so far (RT-6.62 step 6): while `ad-hoc` counts (`no_crown`), the crown's tick claims nothing,
withdraws this agent's claim and a holder hands the crown to nobody (lease._adhoc_tick), and an agent's
question goes to the human at once, not to a 👑 (askroute.coordinator); `bus_info.pattern.effect` says so. The open call and the counted `ACK` read
it too (opencall.py, steps 7 and 8); the watch is not built yet. `ready` (the bounded wait from a connection's trust subscribe, anew only after an
interrupted reading or an opening whose connection never stood) gates the crown's first claim (`waits`, step 5a).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import follow, pinning, trust
from .signedobj import SignedObjectError

if TYPE_CHECKING:
    from .natsbus import Attestation

log = logging.getLogger(__name__)

COORDINATOR = "coordinator"
AD_HOC = "ad-hoc"
DESIGNATED = "designated"  # the one value of the optional key `reviewers` (RT-6.70 step 8)
NO_REVIEWERS = "none"  # reviewers_state when surely none: no key, the record ran out, or none kept
HOMES_MAX = 64      # homes a record is kept for; the one with the oldest record goes first
NOTED_MAX = 256     # log lines kept once each; the oldest goes first
WAIT_SEC = 30.0     # the bounded wait from the opening of the trust consumer (ADR-026 point 3)
EFFECT_NO_CROWN = "no crown"  # bus_info.pattern.effect while ad-hoc counts (RT-6.62 step 6)
EFFECT_NONE = "none"  # coordinator, or no record that counts: today's crown


@dataclass(frozen=True)
class Record:
    """A pattern record that verified against this host's pins."""

    signer: str     # the owner's anchor
    by: str         # the owner's name as the pin has it
    home: str
    pattern: str    # coordinator, ad-hoc
    partners: str   # allowed, none: read by nobody yet
    iat: int
    until: int      # the record's term, no later than the pin's
    digest: str
    reviewers: bool = False  # the key `reviewers` is `designated` (RT-6.70 step 8); absent: none


_kept: dict[str, pinning.Checked] = {}       # home -> the newest envelope that verified when it came
_suspended: dict[str, tuple[int, str]] = {}  # home -> (iat, why) of a newer record this host could not judge
# (home, role) -> (the server's time of the message whose record in force switched `role` off, its signer)
_off: dict[tuple[str, str], tuple[int, str]] = {}
_noted: dict[tuple[str, ...], None] = {}     # insertion order = age
_own: Callable[[], Attestation | None] = lambda: None  # noqa: E731 — until NatsBus binds it
_opened: float | None = None  # monotonic time the wait started: the opening after the last interrupted reading
_reading: int | None = None   # follow.reading() at that opening: a planned renewal leaves it as it was
_stood = False  # the connection of the last opening stood (`stood`): only then may the next opening keep the wait
_ready = False  # the wait is over
_on_change: list[Callable[[], None]] = []  # told when what counts may have changed (on_change)
_openings = 0  # the waits started so far (`openings`)


def bind(own: Callable[[], Attestation | None]) -> None:
    """The server's way to this session's own attestation, None while the connection is lost or the
    login service states no home for it (NatsBus._pattern_attestation)."""
    global _own
    _own = own


def reset() -> None:
    """Forget everything (tests; a server that starts anew reads the carrier again)."""
    global _own, _opened, _reading, _stood, _ready
    _kept.clear()
    _suspended.clear()
    _off.clear()
    _noted.clear()
    _own = lambda: None  # noqa: E731
    _opened, _reading, _stood, _ready = None, None, False, False


def _note(key: tuple[str, ...], msg: str, *args: object) -> None:
    if key not in _noted:
        _noted[key] = None
        while len(_noted) > NOTED_MAX:
            del _noted[next(iter(_noted))]
        log.info(msg, *args)


def _record(c: pinning.Checked, state: trust.State, now: int) -> Record:
    """The envelope judged against the pins as they are now (pinning.pattern), or a SignedObjectError."""
    obj = pinning.pattern(c, pinning.Host(state, now))
    pin = next(p for p in state.pins if p.anchor == obj["signer"])
    return Record(obj["signer"], pin.name, obj["home"], obj["pattern"], obj["partners"], obj["iat"],
                  min(obj["until"], int(pin.until)), c.digest, reviewers=obj.get("reviewers") == DESIGNATED)


# --- what the carrier brings ------------------------------------------------------------------------------

def openings() -> int:
    """How many bounded waits have started (`opened`): one more means the crown's claim waits anew (RT-6.62 step
    5a), read without judging the wait (`ready` keeps what it judged)."""
    return _openings


def on_change(fn: Callable[[], None]) -> None:
    """Call `fn` whenever what counts here may have changed: a record offered, a wait opened (server.py wires
    lease.pattern_changed, which compares and acts once per real change)."""
    if fn not in _on_change:
        _on_change.append(fn)


def _changed() -> None:
    for fn in list(_on_change):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — the next tick reads the pattern anyway
            log.info("pattern: a change not passed on: %s", type(exc).__name__)


def carrier_moved() -> None:
    """The trust consumer delivered (NatsBus._on_trust_msg, after follow.delivered, on the bus's loop): a record
    offered, and one offered before the carrier was read to its end that may count only now (RT-6.62 steps 5a and
    6), are told to `on_change` here; it compares. Not in `offer`: the carrier judges there in a thread
    (asyncio.to_thread), where `on_change` finds no loop for the next tick or the held posts."""
    _changed()


def offer(raw: bytes, now: float | None = None, *, sender: str = "", written: float = 0.0) -> bool:
    """An envelope from the carrier, told to `on_change` by `carrier_moved`. True when it is a pattern record, kept
    or not; False for anything else.
    `sender` is the anchor the carrier's subject names, '' when it names none: a record is taken only where it is its
    `signer`, and a suspension asks for it too. Compared as they are: the login service's directory admits only
    anchors in the form the subject carries (`anchorRE`, services/auth/internal/directory/directory.go, "Exactly
    callout's ownerRE"), and only such an anchor can be the session's `owner_anchor` (natsbus._person).
    `written`: the server's time of the record's message, for `switched_off` (0: not known, nothing noted)."""
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError:
        return False
    if c.kind != "pattern":
        return False
    if not sender or sender != c.obj["signer"]:
        return True  # not on its signer's own subject: dropped without a word, as another signer's record
    state = trust.load()
    at = int(time.time() if now is None else now)
    try:
        rec = _record(c, state, at)
    except SignedObjectError as exc:
        _refused(c, exc, sender, state)
        return True
    held = _kept.get(rec.home)
    was = _in_force(held, state, at)
    if _keep(c, rec) and written and (held is not None or follow.carrier_state().caught_up):
        _note_off(rec, _roles_off(was), _roles_off(rec if rec.until > at else None), int(written))
    return True


def _in_force(c: pinning.Checked | None, state: trust.State, now: int) -> Record | None:
    try:
        rec = _record(c, state, now) if c is not None else None
    except SignedObjectError:
        return None
    return rec if rec is not None and rec.until > now else None


def _roles_off(rec: Record | None) -> frozenset[str]:
    """The roles a record in force switches off (RT-6.70 step 8); without one: today's, a coordinator and no
    designated reviewers."""
    if rec is None:
        return frozenset({"reviewer"})
    return frozenset(({"crown"} if rec.pattern == AD_HOC else set()) | (set() if rec.reviewers else {"reviewer"}))


def _note_off(rec: Record, was: frozenset[str], now: frozenset[str], written: int) -> None:
    """A role the new record switches off that the one before left on: when, by the server's time of its message.
    A record signed anew with the same value (Renew, a passkey removed, only the other switch changed) notes
    nothing. A first record at a start, before the carrier was read to its end, is no switch this host saw."""
    for role in now - was:
        _off[(rec.home, role)] = (written, rec.signer)


def _keep(c: pinning.Checked, rec: Record) -> bool:
    """Keeps `c` where it is newer than the one held; True when it was."""
    held = _kept.get(rec.home)
    if held is not None and not _newer(c, held):
        return False  # the same again, or an older one replayed: the newer one stays
    _kept[rec.home] = c
    if rec.home in _suspended and _suspended[rec.home][0] <= rec.iat:
        del _suspended[rec.home]  # a record at least as new as the one this host could not judge
    while len(_kept) > HOMES_MAX:
        gone = min(_kept, key=lambda h: _kept[h].obj["iat"])
        _kept.pop(gone)
        for key in [k for k in _off if k[0] == gone]:
            del _off[key]
    log.info("pattern: a record for ~%s kept (%s, until %d)", rec.home, rec.pattern, rec.until)
    return True


def _rank(c: pinning.Checked) -> tuple[int, bool, bool, bool]:
    return (int(c.obj["iat"]), c.obj["pattern"] == COORDINATOR, c.obj["partners"] == "none",
            c.obj.get("reviewers") != DESIGNATED)


def _newer(c: pinning.Checked, held: pinning.Checked) -> bool:
    """A total order, the same on every host whatever the arrival: by `iat`; of the same second `coordinator`
    before `ad-hoc` (today's behaviour), then `partners` `none` before `allowed` (the safer one), then reviewers
    none (no `reviewers`) before `designated` (today's behaviour, RT-6.70 step 8), then the lower digest. So two of
    one second cannot replace each other at every delivery."""
    if _rank(c) != _rank(held):
        return _rank(c) > _rank(held)
    return c.digest < held.digest


def _owners(c: pinning.Checked, state: trust.State) -> bool:
    """Whether the record names this host's owner as its signer: a pin's anchor, the record held for its
    home while the pins are unusable, or the session's own attestation. It decides only the log line."""
    signer = c.obj["signer"]
    held = _kept.get(c.obj["home"])
    own = _own()
    return (any(p.anchor == signer for p in state.pins) or (held is not None and held.obj["signer"] == signer)
            or (own is not None and own.owner_anchor == signer))


def _refused(c: pinning.Checked, exc: SignedObjectError, sender: str, state: trust.State) -> None:
    """Another signer's record is dropped without a word (a host of another owner cannot check that key and
    needs no record, ADR-026 point 2); the owner's own gets one line, and may suspend its home."""
    if not _owners(c, state):
        return
    _note(("refused", c.digest), "pattern: a record of this host's owner for ~%s refused: %s", c.obj["home"], exc.rule)
    _suspend(c, exc, sender)


def _suspend(c: pinning.Checked, exc: SignedObjectError, sender: str) -> None:
    """As follow._suspend: a record refused for a reason of this host's, at least as new as the one held, on the
    subject of its signer, who is this host's owner (by the pin for `signer-key`, by the record held for
    `not-pinned`). Fail safe: no record counts for its home until one at least as new verifies."""
    home, iat = c.obj["home"], c.obj["iat"]
    held = _kept.get(home)
    if exc.rule not in follow.HOST_SIDE or (held is not None and held.obj["iat"] > iat):
        return
    owner = c.obj["signer"] if exc.rule == "signer-key" else held.obj["signer"] if held is not None else ""
    if not owner or sender != owner or c.obj["signer"] != owner:
        return
    if home in _suspended or len(_suspended) < HOMES_MAX:
        _suspended[home] = (max(iat, _suspended.get(home, (0, ""))[0]), exc.rule)
        log.warning("pattern: ~%s suspended, a newer record could not be judged here: %s", home, exc.rule)


# --- the bounded wait from a connection's trust subscribe ---------------------------------------------------------------

def opened(now: float | None = None) -> None:
    """A connection subscribed to its trust consumer (NatsBus._open, at every login: the first, each one after a
    loss and each planned renewal). ADR-026 point 3: the wait runs "30 seconds from the moment the connection
    opened the trust consumer". It starts anew where the carrier's reading was interrupted since the last opening
    (`follow.reading`: a lost connection or a denial), or where that opening's connection never stood (`stood`: a
    first login that failed calls no `follow.lost`, so the reading looks unbroken though nothing was read); a
    planned renewal after one that stood interrupts nothing, so a wait that is over stays over and one under way
    runs on from its own opening, an empty carrier's too.
    After a loss with a replay proved before it, `follow.lost` has set the carrier back, so the new wait lasts
    until the replay's end or `WAIT_SEC`. A loss before any replay was proved (the first one, say) leaves the
    carrier read (`caught_up`): the record held counts on and the new wait is over at once."""
    global _opened, _reading, _stood, _ready, _openings
    at, went_on = follow.reading(), _stood
    _stood = False  # this opening's connection has not stood yet
    if _opened is not None and went_on and at == _reading:
        return  # a planned renewal: the carrier's reading went on
    _opened, _reading = (time.monotonic() if now is None else now), at
    _ready = False
    _openings += 1
    _changed()


def stood() -> None:
    """The connection of the last `opened` stood: logged in, subscribed, told whether it may read the carrier
    (NatsBus._open, beside its own `_stood`). From now its carrier verdict (`follow.carrier`) is its own."""
    global _stood
    _stood = True


def ready(now: float | None = None) -> bool:
    """Whether this connection's wait is over: a delivery with pending 0 came, the carrier is refused to this
    connection (a refusal counts only once it `stood`: before, `follow.carrier` may still hold the previous
    connection's verdict), or `WAIT_SEC` passed since `opened`. True stays true until an `opened` that starts the
    wait anew. The crown's claim waits for it (`waits`)."""
    global _ready
    if not _ready:
        seen = follow.carrier_state()
        now = time.monotonic() if now is None else now
        _ready = (seen.caught_up or (seen.denied and _stood)
                  or (_opened is not None and now - _opened >= WAIT_SEC))
    return _ready


def waits(now: float | None = None) -> bool:
    """Whether the crown's claim waits (RT-6.62 step 5a): a connection opened its trust consumer, the wait is
    not over, and a record could count here at all (`_could_count`). Before any opening (no NATS connection yet,
    nothing can be claimed) nothing waits here."""
    return _opened is not None and _could_count() and not ready(now)


def own_missing() -> bool:
    """Whether the pattern is in doubt for want of the session's own login record (RT-6.62 step 5a's rows): an
    `ad-hoc` record of the owner is kept, but the record is missing (the connection lost, or not back yet after a
    reconnect whose carrier needs no new wait, `opened`), so `current` cannot judge it and says `coordinator`
    (`no_crown` False) without `waits`. A mandate counts nothing then (mandate.judge). No such record kept: no
    doubt, a home without one keeps its crown."""
    return _own() is None and any(c.obj.get("pattern") == AD_HOC for c in _kept.values())


def wait_left(now: float | None = None) -> float | None:
    """Seconds until the bounded wait ends by its time (`WAIT_SEC` from the opening), None while none runs
    (RT-6.62 step 5a: the heartbeat ticks then)."""
    if not waits(now) or _opened is None:
        return None
    now = time.monotonic() if now is None else now
    return max(0.0, _opened + WAIT_SEC - now)


def _could_count() -> bool:
    """Whether a pattern record could count for this session (RT-6.62 step 5a): not on a host without a pinned
    key, nor where the session's own login record is there and names no home owner, or one that is not its own
    owner (`_judged`'s rule): an ordinary home then claims at once."""
    state = trust.load()
    if not (state.pinned and state.pins):
        return False
    own = _own()
    return own is None or (bool(own.home_owner) and own.home_owner == own.owner_anchor)


# --- what counts --------------------------------------------------------------------------------------------

def _carrier_gap() -> str:
    seen = follow.carrier_state()
    if seen.denied:
        return "the login service gives this session no trust objects now"
    if not seen.delivered:
        return "the trust carrier has delivered nothing since this server's start"
    return "" if seen.caught_up else "the trust carrier has not been read to its end yet"


def _home_gap(own: Attestation | None) -> tuple[str, str]:
    """The session's home by its own attestation, and why no record can count there, "" when one can."""
    if own is None:
        return "", "this session has no login record of its own now (the connection is lost, or it backs no home)"
    if not own.home:
        return "", "this session's own login record names no home now"
    if not own.home_owner:
        return own.home, f"the login service names no owner of ~{own.home}"
    return own.home, ""


def _judged(home: str, own: Attestation, state: trust.State, now: float) -> tuple[Record | None, str]:
    """The kept record for `home` judged again now."""
    c = _kept.get(home)
    if c is None:
        return None, f"no pattern record of this host's owner for ~{home}"
    try:
        rec = _record(c, state, int(now))
    except SignedObjectError as exc:
        return None, f"the pattern record for ~{home} no longer verifies ({exc.rule})"
    if rec.until <= now:
        return None, f"the pattern record for ~{home} ran out"
    if rec.signer != own.home_owner or rec.signer != own.owner_anchor:
        return None, f"its signer is not the owner of ~{home} by this session's login record"
    return rec, ""


def current(now: float | None = None) -> tuple[Record | None, str]:
    """The pattern record that counts for this session's home now, or None and why: then `coordinator`."""
    now = time.time() if now is None else now
    own = _own()
    home, why = _home_gap(own)
    if why or own is None:
        return None, why
    state = trust.load()
    if not state.pinned:
        return None, "this host has no pinned key"
    if state.problem:
        return None, f"the pins cannot be used ({state.problem})"
    if why := _carrier_gap():
        return None, why
    if home in _suspended:
        return None, f"suspended: a newer pattern record for ~{home} could not be judged here ({_suspended[home][1]})"
    return _judged(home, own, state, now)


def _utc(at: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def home_owner() -> str:
    """The anchor of the session's home owner as its own login record states it, '' without one (RT-6.62 step 7:
    the watch is the first of that owner's agents in the open call's order)."""
    own = _own()
    return own.home_owner if own is not None else ""


def coordinator_sure(now: float | None = None) -> bool:
    """Whether `coordinator` surely counts for this session's home now (RT-6.62 step 7: the open call's looks end
    there): the carrier read to its end, the session's own login record naming its home and owner, and its kept
    record saying `coordinator`, run out, or none kept. In doubt (a lost connection until the replay is through,
    no own login record, a record that no longer verifies) False, though `no_crown` is False then too."""
    now = time.time() if now is None else now
    sure = _sure_ground()
    return sure is not None and _kept_ends(*sure, now)


def _sure_ground() -> tuple[str, Attestation, trust.State] | None:
    """The home, the own login record and the pins when a judgment can be sure: the carrier read to its end, the
    session's own login record naming its home and owner, the pins usable, the home not suspended; else None."""
    own = _own()
    home, why = _home_gap(own)
    if why or own is None:
        return None
    state = trust.load()
    if not state.pinned or state.problem or _carrier_gap() or home in _suspended:
        return None
    return home, own, state


def _kept_ends(home: str, own: Attestation, state: trust.State, now: float) -> bool:
    """`coordinator_sure`'s last test: the kept record for `home` lets `ad-hoc` count no longer."""
    c = _kept.get(home)
    if c is None:
        return True
    try:
        rec = _record(c, state, int(now))
    except SignedObjectError:
        return False
    if rec.until <= now:
        return True
    return rec.pattern == COORDINATOR and rec.signer == own.home_owner == own.owner_anchor


NOTICE_SEC = 7 * 86400  # the owner's notice before `until` (RT-6.62 step 11, #807)


def notice_due(now: float | None = None) -> Record | None:
    """The record that counts now when its term ends within NOTICE_SEC and it ends something, `ad-hoc` or
    "Designated Reviewers: Yes": its owner's one notice is due (RT-6.62 step 11, RT-6.70 step 8,
    stall.term_notice). None for a plain `coordinator`, in doubt, or with more than NOTICE_SEC left."""
    now = time.time() if now is None else now
    rec, _why = current(now)
    ends = rec is not None and (rec.pattern == AD_HOC or rec.reviewers)
    return rec if rec is not None and ends and rec.until - now <= NOTICE_SEC else None


def no_crown(now: float | None = None) -> bool:
    """Whether `ad-hoc` counts for this session's home now (RT-6.62 steps 5 and 6): no crown. Anything in
    doubt is `coordinator` (`current`), today's crown."""
    rec, _why = current(now)
    return rec is not None and rec.pattern == AD_HOC


REVIEWERS_UNKNOWN = "unknown"  # bus_info.pattern's `reviewers` in doubt


def reviewers_state(now: float | None = None) -> str | None:
    """What this session's home says of designated reviewers now (RT-6.70 step 8), on `coordinator_sure`'s
    ground: DESIGNATED while the record that counts designates them; NO_REVIEWERS when surely none (the record
    that counts has no key `reviewers`, the kept record ran out, or none is kept); None in doubt (the carrier
    not read to its end, a lost connection until the replay is through, no own login record, a kept record
    that no longer verifies or does not count for another reason), and always None on a host whose owner is not
    the home's owner: it pins only its own owner, so it never holds the home owner's record and a "none" from it
    would not be sure. The holder and the reviewer's host end roles only on NO_REVIEWERS and assign new reviewers
    only on DESIGNATED."""
    now = time.time() if now is None else now
    sure = _sure_ground()
    if sure is None or sure[1].home_owner != sure[1].owner_anchor:
        return None
    rec, _why = _judged(*sure, now)
    if rec is not None:
        return DESIGNATED if rec.reviewers else NO_REVIEWERS
    return NO_REVIEWERS if _kept_gone(sure[0], sure[2], now) else None


def switched_off(role: str) -> int:
    """The server's time of the NATS message that brought in force the record which last switched `role` off for
    this session's home ("crown": "Designated Coordinator: No", `ad-hoc`; "reviewer": "Designated Reviewers: No"),
    as this host saw it change from on (RT-6.70 step 8: an owner's open `on` wish written before it lapses). A
    record signed anew with the same value moves it not. 0 when this host saw no such switch (also after a restart
    or while it was not connected: a known limit), without its own login record naming the home and its owner, or
    on a host whose owner is not the home's owner (it never holds the home owner's record). Not only on sure
    ground: what is noted came from a record that verified when it came, so a host in doubt (the carrier not read
    again yet, a pin problem) still knows the switch, and a lapsed wish does not count again meanwhile."""
    own = _own()
    home, why = _home_gap(own)
    if why or own is None or own.home_owner != own.owner_anchor:
        return 0
    at, signer = _off.get((home, role), (0, ""))
    return at if signer == own.home_owner else 0


def _kept_gone(home: str, state: trust.State, now: float) -> bool:
    """`reviewers_state`'s last test: no record kept for `home`, or the kept one ran out."""
    c = _kept.get(home)
    if c is None:
        return True
    try:
        return _record(c, state, int(now)).until <= now
    except SignedObjectError:
        return False


async def info(now: float | None = None) -> Mapping[str, Any]:
    """bus_info's `pattern`: the pattern, who signed it, until when, whether it counts and otherwise why, and
    what it does (`effect`: "no crown" while `ad-hoc` counts, else "none"), and `reviewers`: "designated",
    "none" or, in doubt, "unknown" (reviewers_state, RT-6.70 step 8)."""
    rec, why = await asyncio.to_thread(current, now)
    reviewers = await asyncio.to_thread(reviewers_state, now) or REVIEWERS_UNKNOWN
    if rec is None:
        return {"pattern": COORDINATOR, "counts": False, "why": why, "effect": EFFECT_NONE, "reviewers": reviewers}
    effect = EFFECT_NO_CROWN if rec.pattern == AD_HOC else EFFECT_NONE
    return {"pattern": rec.pattern, "by": rec.by, "until": _utc(rec.until), "counts": True, "effect": effect,
            "reviewers": reviewers}
