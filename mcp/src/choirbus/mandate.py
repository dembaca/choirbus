"""Mandate for a role (RT-6.26 in docs/arc42/06-runtime-view.md; ADR-006 phase 1).

A trusted human pins a post in a home whose first line is
`mandate: 👑 of ~<home> [until <YYYY-MM-DD>]` (any case, in backticks too):
in this home the holder of the crown of ~<home> gives tasks and priorities
for them. The pin only finds the post; its author's account id decides,
against this session's own trusted humans (ADR-001). Never a webhook's,
a bot's or an agent's post, never a reply (step 2).

With the registrar's keys pinned (CB_RECORD_SIGNERS, ADR-006 phase 2, step 8)
only the signed record counts, which the home's owner sets in the console since
0.115.0 (the Homes page, ADR-029; earlier `/agent-mandate`): a pinned post mandates nothing, and the
coordinator's server answers a trusted human's one with how it is set (observe).
Without pinned keys, as follows.

Records only (plan B gate 6 PR 2b, step 10): in a home with plan B pieces 4 and 5 on
(records_only) only the signed record counts, also without pinned keys (then none holds),
the pinned posts are never read, and the holder is the NATS name that holds the home's own
crown (lease.nats_state); for another home's crown the bridge's signed crown record of that
home names it (gate 6 PR 2c: read from CB_RECORDS_URL, cached CROWN_CACHE_SEC, never the chat).
While a session configured over NATS does not know the switches (switches is None) no
mandate holds and nothing is read or kept as read; a plain Mattermost session keeps the old path.

Each server reads its home's pinned posts at its first look and then every
REFRESH_SEC on the heartbeat (stall.watch), one read each, kept in memory;
a failed read keeps the last good one, which still ends at its expiry. The
newest qualifying post wins, by its time: its last edit, else its creation.
It ends DEFAULT_DAYS after that time; `until` (the start of that day, UTC)
never later than MAX_DAYS after it. Deleted, edited away or unpinned, it is
gone at the next read; pinned again before its expiry, it is back (step 3).

The role resolves when an event arrives (judge, step 4): the live 👑 of
~<home> (lease.coordinator_of; where that home cannot be read, the
ambassador's status in this home's roster), and only a peer whose owner and
trusted humans are all this session's (owners.is_peer, the split active).
Its TASK root in the home, or its reply in a TASK's thread there, posted
within the mandate's time, is marked with the mandate post's id. It approves
nothing: its author stays an agent, never trusted (RT-6.8, RT-6.11).

In a home without a coordinator (pattern `ad-hoc` counts, RT-6.62 step 6, #1867) the home's
mandate counts for nothing: `current` gives none with NO_COORDINATOR, so nothing is marked
and bus_info says why. The record is kept, and counts again once the home is `coordinator`.

Since #1383 (ADR-025's amendment of 2026-12-30) the record can be the owner's own, signed by
their passkey: the kind `mandate` of ADR-024, on the trust carrier (offer, as a follow record
is read), one per home and person, the newest by `iat`; `coordinator` '' ends the mandate, as
a follow that names nobody ends the follow, and an end is remembered: an older record never
revives it. Where this host pins the person's key, or a key of theirs was ever pinned
(`ownerkeys.standing`, the same word an unsigned follow record goes by, #1494), only their
own record counts and the bridge's never, not even where none of the person's can be read:
in doubt, no mandate. Without a pin and without a key ever, as before. A host of 0.133.0
refuses the unknown kind and keeps the bridge's record: nothing changes for it. As a follow's,
the record is judged at every use (an end, a key removed since, a newer one — each counts at
once); what cannot be said now (the carrier not read through after a lost connection,
`follow.carrier_unread`, the pins unusable, the key list not read yet) is no verdict: a task is judged
again, never kept as none. The named home's channel id comes from the channel directory, as
`work_channel_id` reads it; where that knows the home not, only the id is taken from the
bridge's own record of this home, and only where the home it names is the signed coordinator.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from . import ownerkeys, pinning, trust
from . import a2a, attest, follow, gate, lease, owners, release, stats, threadread
from .everpinned import MANDATE_CHECKS, NEVER, ONCE
from .ids import _ID, NATS_POST
from .model import CrownNotKnown, Mark, NoMandateEndpoint, Post
from .signedobj import SignedObjectError

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

REFRESH_SEC = 120
# A registrar's record that could not be read again counts for this many
# refresh periods after the last read that went through (step 8); a pinned
# post's last read holds to its expiry (step 1).
STALE_PERIODS = 5
DEFAULT_DAYS, MAX_DAYS = 7, 30
DAY_MS = 86_400_000
TASK = "TASK"
JUDGED_MAX = 5_000  # task roots judged once (step 5); the oldest go first

_LINE = re.compile(rf"`?mandate:\s*{a2a.mandate_crown()}\s+of\s+~([a-z0-9][a-z0-9_-]{{0,63}})"
                   r"(?:\s+until\s+(\S+?))?`?[.!]?", re.I)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


SIGNED = "registrar"
POST = "post"
PERSON = "person"  # #1383: the owner's own signed record, on the trust carrier


@dataclass(frozen=True)
class Mandate:
    post: str      # the mandate post's id; `registrar-<set_at_ms>` for a signed record
    home: str      # the named home: the role is the crown of ~home
    home_id: str   # its channel id at the last read, '' when not found
    by: str        # the trusted human's username
    by_id: str
    at_ms: int     # its last edit, else its creation; a record's set_at_ms
    until_ms: int  # when it ends
    source: str = POST  # POST (a pinned post) or SIGNED (the registrar's record)
    note: str = ""
    origin: str = ""  # "bridge" when the signed record was read from CB_RECORDS_URL (gate 6)

    @property
    def role(self) -> str:
        if self.source in (SIGNED, PERSON):
            return f"coordinator of ~{self.home}"
        return f"{a2a.symbol(Mark.CROWN)} of ~{self.home}"


@dataclass(frozen=True)
class _Read:
    mandate: Mandate | None
    why: str  # why none holds, '' with one
    at: float = 0.0  # when the registrar's record was last read (step 8), 0 for a post


_reads: dict[str, _Read] = {}     # home id -> the last good read
_fetched: dict[str, float] = {}   # home id -> when this process last tried
_judged: dict[str, str] = {}      # TASK root id -> mandate post id, '' none
_noted: dict[tuple[str, ...], None] = {}   # log lines kept once each, as a follow's (_note)
NOTED_MAX = 256      # the oldest goes first, so a flood of records cannot grow it
# The owner's own signed record (#1383), as a follow record is kept: in memory only, replayed
# by the carrier at every login, judged again at every use; the one with the oldest `iat` goes.
# A record the key list cannot judge yet is kept too and judged once the keys are read — per
# home and signer, so that another member's never displaces the owner's own while the list is
# unread; at the use only the owner's is read. An entry swept while nobody knew the owner is
# remembered with the reading it fell in: only a new reading brings the records again.
_person_kept: dict[tuple[str, str], pinning.Checked] = {}  # (home name, signer) -> the newest record
_person_evicted: dict[str, int] = {}  # a home an entry was swept from while nobody knew the
# owner -> the reading of the carrier it fell in (follow.reading)
_PERSON_HOMES = 64
_HOST_SIDE = frozenset({"not-pinned", "signer-key"})  # as follow.HOST_SIDE: this host's own refusals


def _attested_owner() -> str:
    """The anchor the session's own attestation names, '' where it names none: whoever it
    names, her entry is never swept — the key list may not be read, the attestation is the
    login service's word on whose records these are."""
    try:
        return ownerkeys._owner()
    except Exception:  # noqa: BLE001 — no attestation read, no anchor
        return ""


def _note(key: tuple[str, ...], msg: str, *args: object) -> None:
    if key not in _noted:
        _noted[key] = None
        while len(_noted) > NOTED_MAX:
            del _noted[next(iter(_noted))]
        log.info(msg, *args)


def parse(message: str) -> tuple[str, str] | None:
    """The named home (lower case) and the raw `until` ('' none) of a post
    whose first line is a mandate; None for anything else."""
    first = (message or "").strip().split("\n", 1)[0].strip()
    m = _LINE.fullmatch(first)
    return (m[1].lower(), m[2] or "") if m else None


def until_ms(at_ms: int, until: str) -> int | None:
    """When a mandate of that time ends (step 3): DEFAULT_DAYS later, or at
    the start of `until` (UTC), never past MAX_DAYS; None for no date."""
    if not until:
        return at_ms + DEFAULT_DAYS * DAY_MS
    if not _DATE.fullmatch(until):
        return None
    try:
        day = datetime.strptime(until, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return min(int(day.timestamp() * 1000), at_ms + MAX_DAYS * DAY_MS)


def _iso(ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ms / 1000))


NO_KEYS = ("no valid signing key in CB_RECORD_SIGNERS (unset or broken) and records only in this home: "
           "a pinned post mandates nothing, so none holds")
OTHER_HOME = ("the crown of ~{home} is another home's: its holder is known here only from the "
              "bridge's signed crown record, and CB_RECORDS_URL is not set or CB_RECORD_SIGNERS "
              "holds no valid key")
CROWN_NONE = "the bridge has no crown record for ~{home}: its holder is not known here"
CROWN_NOT_KNOWN = ("the bridge does not know the crown of ~{home} yet (it has not read the crown "
                   "claims): no holder")
CROWN_NOT_READ = "the bridge's crown record for ~{home} was not read ({why}): no holder"
CROWN_REFUSED = "the bridge's crown record for ~{home} was refused ({why}): no holder"
# Another home's crown by its record and the home-wide rule (lease.holder_order, RT-6.53 step 1):
CROWN_CUT = ("the bridge's crown record of ~{home} lists only the first {max} candidates, none of "
             "them with an owner, and the home's rule needs the rest: no holder")
CROWN_OWNER_DIFFERS = ("the owner of {name} as this session reads it is not the one the bridge's "
                       "crown record of ~{home} names: no holder")
CROWN_RECORD_OUTLIVED = ("the record of {name} has expired on this server and their presence is newer, so "
                        "a newer record did not arrive: it heals with their next login, usually in under "
                        "15 minutes; no holder of ~{home} until then")
CROWN_NOT_SYNCED = ("this session's bus is not synced ({why}): the crown of ~{home} is not judged "
                    "here, no holder")
CROWN_CACHE_SEC = 30  # a crown record read is kept at most this long; it lives 120 s
CROWN_RETRY_SEC = 5  # a failed read (not known yet, unreadable) is tried again after this
NOT_KNOWN_YET = "not known yet"
_crowns: dict[str, tuple[float, str | None, str]] = {}  # home id -> (read at, JWS or None, why not read)


# RT-6.62 step 6 (#1867): why no mandate holds in a home whose pattern `ad-hoc` counts; the record is kept.
NO_COORDINATOR = ("this home has no coordinator (pattern ad-hoc, RT-6.62): no mandate counts here; "
                  "it counts again once the home has one")


async def _no_coordinator() -> bool:
    """Whether the home's pattern `ad-hoc` counts here (pattern.no_crown, read as askroute reads it)."""
    from . import pattern  # here: pattern imports follow, which imports lease

    return await asyncio.to_thread(pattern.no_crown)


async def _pattern_waits() -> bool:
    """Whether the home's pattern is not read yet (pattern.waits, RT-6.62 step 5a), or cannot be judged for want of
    the session's own login record while an `ad-hoc` record is kept (pattern.own_missing)."""
    from . import pattern

    return await asyncio.to_thread(lambda: pattern.waits() or pattern.own_missing())


async def unread_pattern(client: ChatPort, posts: Sequence[Post], now: float | None = None) -> set[str]:
    """A mandate counts only once the home's pattern is read (RT-6.62 step 6): the ids of `posts` the mandate
    would cover while it is not, for a caller to judge again later (foreignjudge.tasks_of); nothing kept.
    Never raises: unsure, none."""
    try:
        if not posts or not await _pattern_waits():
            return set()
        return set(await _judge(client, posts, time.time() if now is None else now))
    except Exception as exc:  # noqa: BLE001 — unsure: none
        log.info("mandate: events not judged: %s", exc)
        return set()


NOT_KNOWN = ("the plan B switches of this home are not known (not read yet, or their record "
             "went stale): no mandate until they are")
PIECES = (4, 5)


def switches(client: ChatPort) -> bool | None:
    """Step 10 (plan B gate 6 PR 2b): True when this session's home has plan B pieces 4 and 5
    on (records only: only the signed record mandates, no pinned post is read and the holder is
    a NATS name), False for a home whose name is empty, None while it is not known. Since
    0.118.0 every piece is on in every home (ADR-032 point 1), so every session with a home is
    records only, a client without a NATS port (a plain Mattermost session) too: no pinned post
    mandates anything any more. Not known (None): the home's name cannot be read."""
    try:
        home = client.work_channel_name.strip().lstrip("~").lower()
        return bool(home)
    except Exception as exc:  # noqa: BLE001 — in doubt: not known
        log.info("mandate: the home's name was not read (%s)", type(exc).__name__)
        return None


def records_only(client: ChatPort) -> bool:
    """Step 10: whether records only hold in this session's home (switches is True)."""
    return switches(client) is True


def signed() -> bool:
    """Whether the registrar's keys are pinned (CB_RECORD_SIGNERS): then only
    its signed record mandates (step 8), else a trusted human's pinned post."""
    return attest.configured()


def offer(raw: bytes, now: float | None = None, *, sender: str = "", home: str = "") -> bool:
    """An envelope from the trust carrier (#1383): True when it is a mandate record of the
    person's own key, kept or not; False for anything else, which the carrier drops. It is
    kept when it verifies against the pins now and is newer by `iat` than the one held for its
    home, `coordinator` '' ending the mandate and, of the same second, winning. A record the
    key list cannot judge yet is kept too and judged at every use (#1383): one that comes
    before the key list counts once the keys are read; a suspension would wait for a newer
    record, and none may come. `sender` is the anchor the carrier's subject names, `home` its
    home (`<trust>.<home>.<anchor>`): a record counts only where it is its signer's, and only
    on its own home's subject — another signer's, another home's, or a subject that names no
    home (#1383), is dropped without a word."""
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError:
        return False
    if c.kind != "mandate":
        return False
    if not home:
        _note(("no home", c.digest), "mandate: a record for ~%s not kept: it came on a "
              "subject that names no home", c.obj["home"])
        return True
    if c.obj["home"] != home:
        _note(("wrong home", c.digest), "mandate: a record for ~%s not kept: it did not come on "
              "its home's own carrier subject (but ~%s's)", c.obj["home"], home)
        return True
    if not sender or sender != c.obj["signer"]:
        return True
    state = trust.load()
    owners = frozenset(p.anchor for p in state.pins)
    try:
        pinning.mandate(c, pinning.Host(state, int(time.time() if now is None else now)))
    except SignedObjectError as exc:
        if exc.rule in _HOST_SIDE:
            if not state.unread and owners and c.obj["signer"] not in owners:
                # the list is read and the signer is nobody this host pins: another member's
                # record, dropped without a word
                return True
            # kept and judged at every use: once the keys are there it verifies, or the key it
            # was signed with counts here by then
            _note(("unjudged", c.digest), "mandate: a record for ~%s kept unjudged (%s): %s",
                  c.obj["home"], exc.rule,
                  "the key list is not read yet" if state.unread
                  else "the key it was signed with does not count here yet")
            _keep_person(c, owners)
            return True
        _refused_person(c, exc, sender, state)
        return True
    _keep_person(c, owners)
    return True


def _refused_person(c: pinning.Checked, exc: SignedObjectError, sender: str, state: trust.State) -> None:
    """Another signer's record is dropped without a word; the owner's own gets one line. A record
    refused for a reason of this host's own is kept instead (offer, #1383), so no suspension
    remains: what cannot be judged is judged again at every use."""
    signer, held = c.obj["signer"], _person_kept.get((c.obj["home"], c.obj["signer"]))
    if not (any(p.anchor == signer for p in state.pins) or held is not None):
        return
    _note(("person refused", c.digest), "mandate: a record of this host's owner for ~%s refused: %s",
          c.obj["home"], exc.rule)


def _sweep_person(owners: frozenset[str], attested: str) -> None:
    """Past _PERSON_HOMES the store evicts: another member's entries first — the list is
    read (`owners`) and says whose counts — and, where it cannot tell, the signer with the
    most entries loses their oldest, so that one member of many homes displaces nobody.
    The anchor the attestation names is never swept, and an entry that falls while nobody
    knew the owner is remembered with the reading of the carrier it fell in: her entry
    missing afterwards is a doubt, never a certain none, until an entry of hers comes or a
    new reading (follow.reading — a lost connection, a denial) has passed without one.
    Moved out of `_keep_person` only."""
    while len(_person_kept) > _PERSON_HOMES:
        keys = list(_person_kept)
        foreign = [k for k in keys if owners and k[1] not in owners and k[1] != attested]
        if foreign:
            drop = min(foreign, key=lambda k: _person_kept[k].obj["iat"])
        else:
            spare = [k for k in keys if k[1] != attested]
            pool = spare or keys  # hers alone cannot fill the store: the limit must hold
            counted: dict[str, list[tuple[str, str]]] = {}
            for k in pool:
                counted.setdefault(k[1], []).append(k)
            of_most = counted[max(counted, key=lambda s: len(counted[s]))]
            drop = min(of_most, key=lambda k: _person_kept[k].obj["iat"])
        if not owners and not attested:  # nobody knew the owner: what fell may have been hers
            _person_evicted[drop[0]] = follow.reading()
        _person_kept.pop(drop)


def _keep_person(c: pinning.Checked, owners: frozenset[str]) -> None:
    """The newest by `iat` stays, per home and signer; of the same second the end wins, as a
    follow's does. An entry of hers that comes ends the doubt of a sweep (_sweep_person)."""
    key = (c.obj["home"], c.obj["signer"])
    attested = _attested_owner()
    if key[1] == attested or key[1] in owners:  # an entry of hers came: the doubt ends
        _person_evicted.pop(key[0], None)
    held = _person_kept.get(key)
    if held is not None and not _newer_person(c, held):
        return
    _person_kept[key] = c
    _sweep_person(owners, attested)
    if c.obj["signer"] == attested or c.obj["signer"] in owners:
        # only an entry that can count is worth a line: a host without pins would log every
        # member's record otherwise
        log.info("mandate: a record of %s for ~%s kept (%s, until %d)", c.obj["signer"], c.obj["home"],
                 "ends the mandate" if not c.obj["coordinator"] else f"~{c.obj['coordinator']}", c.obj["until"])


def _newer_person(c: pinning.Checked, held: pinning.Checked) -> bool:
    """By `iat`; of two of the same second, the one that ends the mandate wins."""
    if c.obj["iat"] != held.obj["iat"]:
        return bool(c.obj["iat"] > held.obj["iat"])
    return not c.obj["coordinator"] and c.digest != held.digest


async def _signed(client: ChatPort, home: str, old: _Read | None, now: float,
                  own: str = "", only: bool = False) -> _Read | None:
    """Step 8: the registrar's record of the home, verified against the pinned
    keys. A record set by a trusted human of this session (by id: authority from
    trust, ADR-001) is the mandate; none set (404, also after `off`) means none;
    one set by someone else, none. None keeps the last good read: a failed fetch,
    a record that does not verify, one older than the kept. The stages are
    `_posted_record`, `_verified`, `_set_by_trusted`, `_home_name` and `_built`,
    called in the old order — same conditions, order and texts."""
    origin = "bridge" if release.records_configured() else ""  # where this read goes (gate 6)
    token, verdict = await _posted_record(client, home, now)
    if token is None:
        return verdict
    record = _verified(token, home)
    if record is None:
        return None
    refused = await _set_by_trusted(record, client, home, now)
    if refused is not None:
        return refused
    if (old is not None and old.mandate is not None and old.mandate.source == SIGNED
            and old.mandate.at_ms > record.set_at_ms):
        return None  # older than the kept record: a replay (it does not renew the kept one)
    end = until_ms(record.set_at_ms, record.until)
    if end is None:  # the record's shape allows a date that is none, `2026-13-01`
        _note(("until", home, record.until), "mandate record: until %r is no date", record.until)
        return _Read(None, f"mandate record: until {record.until!r} is no date", at=now)
    name = await _home_name(client, record, own, only)
    return _built(record, name, end, origin, now)


async def _posted_record(client: ChatPort, home: str, now: float) -> tuple[str | None, _Read | None]:
    """Stage 1 of `_signed`: the fetch. (token, None) on a read, (None, None) where the last good
    read holds (no endpoint, a failed fetch), (None, verdict) where none is set. Moved out of
    `_signed` only — same conditions, order and texts."""
    try:
        token = await client.mandate_record(home)
    except NoMandateEndpoint:
        _note(("endpoint", home), "mandate: %s has no mandate endpoint (a 404 without `no mandate "
              "set`: older than 0.6.0?): the last record holds for a while", release.records_signer())
        return None, None
    except Exception as exc:  # noqa: BLE001 — the last good read holds, for a while
        log.info("mandate: %s's record not read: %s", release.records_signer(), exc)
        return None, None
    if token is None:
        return None, _Read(None, "none set in the console (the registrar's keys are pinned: "
                               "a pinned post mandates nothing)", at=now)
    return token, None


def _verified(token: str, home: str) -> attest.MandateRecord | None:
    """Stage 2 of `_signed`: the record verified against the pinned keys, None where refused (the
    note fired). Moved out of `_signed` only — same conditions, order and texts."""
    record, why = attest.verify_mandate(token, attest.pinned(), channel_id=home)
    if record is None:
        _note(("refused", home, why), "mandate: %s's record for %s refused: %s", release.records_signer(), home,
              why)
        return None
    return record


async def _set_by_trusted(record: attest.MandateRecord, client: ChatPort, home: str,
                         now: float) -> _Read | None:
    """Stage 3 of `_signed`: the trusted-humans gate — a verdict where the setter is no trusted
    human of this session (or there are none), None where the record passes. It runs before the
    replay guard, as in `_signed`. Moved out of `_signed` only — same conditions, order and
    texts."""
    trusted = await client.trusted_humans()
    if not trusted:
        return _Read(None, "no trusted humans: no mandate counts", at=now)
    if record.set_by_id not in trusted:
        _note(("untrusted", home, record.set_by_id, str(record.set_at_ms)),
              "mandate by %s ignored: not a trusted human of this session", record.set_by)
        return _Read(None, f"set by {record.set_by}, not a trusted human of this session",
                     at=now)
    return None


async def _home_name(client: ChatPort, record: attest.MandateRecord, own: str, only: bool) -> str:
    """Stage 4 of `_signed`: the home's name for the mandate — step 10 reads no channel (this
    session's own home by its name, another by its id), else the channel read, the id where it
    fails. Moved out of `_signed` only — same conditions, order and texts."""
    if only:
        # Step 10: no channel read; this session's own home by its name, another by its id.
        return (client.work_channel_name.strip().lstrip("~").lower()
                if own and record.home == own else record.home_name or record.home)
    try:
        return (await client.get_channel(record.home)).name
    except Exception as exc:  # noqa: BLE001 — not readable: the id names it
        _note(("home", record.home), "mandate: the home %s not read: %s",
              record.home, exc)
        return record.home


def _built(record: attest.MandateRecord, name: str, end: int, origin: str, now: float) -> _Read:
    """Stage 5 of `_signed`: the dataclass build. Moved out of `_signed` only — same conditions,
    order and texts."""
    return _Read(Mandate(post=f"registrar-{record.set_at_ms}", home=name,
                         home_id=record.home, by=record.set_by, by_id=record.set_by_id,
                         at_ms=record.set_at_ms, until_ms=end, source=SIGNED,
                         note=record.note, origin=origin), "", at=now)


def _own_name(client: ChatPort) -> str:
    """This host's own home's name, as a person's record names it (#1383), '' where it cannot
    be read: then no record counts, in doubt no mandate."""
    try:
        return client.work_channel_name.strip().lstrip("~").lower()
    except Exception as exc:  # noqa: BLE001 — in doubt: no mandate
        log.info("mandate: the home's name was not read: %s", exc)
        return ""


async def _person_side(now: float) -> bool:
    """Whether only the owner's own signed record can count for this home (#1383, a review
    finding): this host pins their key, or a key of theirs was ever pinned (`ownerkeys.standing`,
    the same word an unsigned follow record goes by, #1494) — the bridge's record never stands
    in for theirs then, not even where none of the person's can be read. False when it counts as
    before: no pin, and no key ever."""
    if trust.pinned():
        return True
    # the carrier check stays out (#1383): an empty trust stream delivers nothing, and a host
    # without any passkey would else wait for it forever — the attestation already says whether
    # a key list ever existed.
    return (await asyncio.to_thread(ownerkeys.standing, now, MANDATE_CHECKS)).kind != NEVER


PIN_ONCE = ("a key of this host's owner was pinned here once and is no more: neither their signed "
            "record nor the bridge's counts: none holds")
BRIDGE_NOT_READ = ("the bridge's own record of this home was not read ({why}): the named home's "
                   "id is not known here")
HOME_NOT_NAMED = ("the named home ~{home} is not known here and the bridge's own record does not "
                  "name it ({why}): no mandate")
HOME_ANOTHER = ("the named home ~{home} is not known here and the bridge's own record names another "
                "home (~{other}): no mandate")
HOME_ITSELF = ("the named home ~{home} is this home itself: a mandate never points at the home "
               "that reads it: no mandate")
_bridge: dict[str, tuple[float, attest.MandateRecord | None, str]] = {}
# our home id -> (read at, the record or None, why none counts)


async def _own_bridge_record(client: ChatPort, now: float) -> tuple[attest.MandateRecord | None, str]:
    """The bridge's own mandate record of this home (#1383, from its review): where the channel
    directory knows the coordinator home not, only its id is taken from it, and only where the home
    it names is the signed coordinator. Read and verified as `_signed` reads it, cached as a crown
    record is; raises follow._Unsure while it cannot be read, so the mandate is judged again.
    None with why where none counts (none set, refused, no valid registrar key)."""
    try:
        home = await client.work_channel_id()
    except Exception as exc:  # noqa: BLE001 — in doubt: no mandate
        raise follow._Unsure(f"the home was not read ({type(exc).__name__}): no mandate") from exc
    got = _bridge.get(home)
    if got is None or not 0 <= now - got[0] < (CROWN_RETRY_SEC if got[2] else CROWN_CACHE_SEC):
        try:
            token = await client.mandate_record(home)
        except Exception as exc:  # noqa: BLE001 — tried again soon: no verdict meanwhile
            log.info("mandate: the bridge's own record not read: %s", exc)
            got = (now, None, f"not read ({type(exc).__name__})")
        else:
            if token is None:
                got = (now, None, "none set in the console")
            else:
                record, why = attest.verify_mandate(token, attest.pinned(), channel_id=home, now=now)
                got = (now, record, "" if record is not None else why)
                if record is None:
                    _note(("own refused", home, why), "mandate: the bridge's own record for %s "
                          "refused: %s", home, why)
        _bridge[home] = got
        while len(_bridge) > JUDGED_MAX:
            _bridge.pop(next(iter(_bridge)))
    if got[2].startswith("not read"):
        raise follow._Unsure(BRIDGE_NOT_READ.format(why=got[2]))
    return got[1], got[2]


async def _coordinator_id(client: ChatPort, name: str, now: float) -> tuple[str, str]:
    """The channel id of the coordinator home `name` as this session reads it, or why none counts:
    the channel directory first (get_channel_id, as work_channel_id reads it — over NATS a foreign
    home is no channel of this session), and where that knows the home not, the bridge's own
    record of this home (#1383): only the id is taken, and only where the home it names is exactly
    the signed coordinator — value, end and note stay from the signature. An id that is this home's
    own (#1383) counts none: a mandate never points at the home that reads it."""
    try:
        home_id = await client.get_channel_id(name)
    except Exception as exc:  # noqa: BLE001 — the bridge's record names the home
        _note(("home id", name), "mandate: the named home ~%s was not read: %s",
              name, type(exc).__name__)
        record, why = await _own_bridge_record(client, now)
        if record is None:
            return "", HOME_NOT_NAMED.format(home=name, why=why)
        if record.home_name != name:
            return "", HOME_ANOTHER.format(home=name, other=record.home_name or record.home)
        home_id = record.home
    try:
        own = await client.work_channel_id()
    except Exception as exc:  # noqa: BLE001 — in doubt: no verdict, judged again
        raise follow._Unsure(f"the home's own id was not read ({type(exc).__name__}): no mandate") from exc
    if home_id == own:
        return "", HOME_ITSELF.format(home=name)
    return home_id, ""


async def _person_ground(state: trust.State, now: float) -> "_Read | None":
    """The ground before the owner's own record can count (#1383): with no pins, an unread key
    list is a doubt, and a key ever pinned here leaves none of the owner's counting. Moved out
    of `_person` only — same conditions, order and texts."""
    if not state.pinned:
        if state.unread:
            # the key list is not read yet (#1383): a record that came before it is kept, and
            # none of this says a pin ever fell — no verdict until the keys are read
            raise follow._Unsure("the owner's key list is not read yet: no verdict until it is")
        # the pins fell: the bridge's record does not stand in either, only the owner's own
        # record can, and a key once pinned never comes back to "never" — as a follow's ground.
        # The carrier check stays out as in _person_side (#1383).
        s = await asyncio.to_thread(ownerkeys.standing, now, MANDATE_CHECKS)
        if s.kind == ONCE:
            return _Read(None, PIN_ONCE, at=now)
        raise follow._Unsure(f"whether a key of this host's owner was ever pinned here cannot be "
                             f"said ({s.why}): no mandate counts until it can")
    return None


async def _person(client: ChatPort, now: float) -> _Read:
    """The owner's own signed record for this home (#1383) as it holds now, or why none does,
    judged at every use: an end, a key removed since, a newer record — each counts at once. What
    cannot be said now raises follow._Unsure, as a follow's does (the carrier not read through
    after a lost connection — follow.carrier_unread, stricter than a follow's gap, for a mandate
    spares an ask — the pins unusable, the key list not read yet, the bridge's record not readable): no
    verdict then, a task is judged again. The bridge's record counts nothing beside it: not even
    one that cannot be read stands in for it, in doubt no mandate. An end is a read of its own:
    the mandate is none, and an older record, replayed whenever, revives it not. The named home's
    id comes from the channel directory (get_channel_id, as work_channel_id reads it), and where
    that knows the home not, from the bridge's own record (_coordinator_id): none where neither
    names it."""
    home = _own_name(client)
    if not home:
        raise follow._Unsure("the home's name was not read: no mandate")
    state = trust.load()
    ground = await _person_ground(state, now)
    if ground is not None:
        return ground
    if state.problem:
        raise follow._Unsure(f"the pins cannot be used ({state.problem}): no mandate counts")
    if why := follow.carrier_unread():
        raise follow._Unsure(why)
    # only the owner's own record counts: what another member of the home signed never
    # displaces it, whatever arrived while the key list could not tell whose counts
    c = next((_person_kept[(home, p.anchor)] for p in state.pins if (home, p.anchor) in _person_kept), None)
    if c is None:
        if _person_evicted.get(home) == follow.reading():
            # an entry fell in this reading of the carrier while nobody knew the owner: it may
            # have been hers, and within this reading it cannot come back — none is no verdict
            # until an entry of hers comes or a new reading has passed without one
            raise follow._Unsure(f"an entry of ~{home} was swept while this host's owner was not "
                                 f"known: no verdict until the carrier brings the records again")
        return _Read(None, "none signed by this host's owner: no mandate", at=now)
    return await _person_read(client, c, state, home, now)


async def _person_read(client: ChatPort, c: pinning.Checked, state: trust.State,
                       home: str, now: float) -> _Read:
    """The judgement of the owner's kept record (#1383): verified against the pins now, an
    end and a key that does not count here each end it, the named home's id from the channel
    directory or the bridge's record. Moved out of `_person` only — same conditions, order
    and texts."""
    try:
        obj = pinning.mandate(c, pinning.Host(state, int(now)))
    except SignedObjectError as exc:
        if exc.rule in _HOST_SIDE:
            if state.unread:
                # the key list is not read yet: the record came before it and is kept — judged
                # again at every use, no verdict meanwhile
                raise follow._Unsure("the owner's key list is not read yet: no verdict until it is") from exc
            # the list is read: the key the record was signed with does not count here
            return _Read(None, f"the key the owner's record was signed with does not count here "
                               f"({exc.rule}): none holds", at=now)
        return _Read(None, f"the signed mandate record no longer verifies ({exc}): none holds", at=now)
    if not obj["coordinator"]:
        return _Read(None, f"the owner ended the mandate (this home's coordinator) "
                           f"at {_iso(obj['iat'] * 1000)}", at=now)
    home_id, why = await _coordinator_id(client, obj["coordinator"], now)
    if not home_id:
        return _Read(None, why, at=now)
    pin = next(p for p in state.pins if p.anchor == obj["signer"])  # the name shown, as a follow's
    return _Read(Mandate(post=f"mandate-{obj['iat'] * 1000}", home=obj["coordinator"], home_id=home_id,
                         by=pin.name or obj["signer"], by_id="", at_ms=obj["iat"] * 1000,
                         until_ms=obj["until"] * 1000, source=PERSON, note=obj["note"]), "", at=now)


async def _chosen(client: ChatPort, home: str, old: "_Read | None", now: float,
                   channel: str, only: bool) -> "tuple[_Read | None, bool]":
    """The one read of this refresh (#1383, ADR-025's amendment), and whether it is one to keep
    (a person's never is: it is judged at every use, and a stale one must not outlive its
    judgement): with the person's key pinned, or one of theirs ever pinned (_person_side), their
    own signed record for this home alone — the bridge's counts nothing, not even where none of
    the person's can be read; without that, the registrar's record with keys pinned, else none.
    None keeps the last good read."""
    if not channel and await _person_side(now):
        return await _person(client, now), False
    if signed():
        return await _signed(client, home, old, now, "" if channel else home, only), True
    return _Read(None, NO_KEYS, at=now), True  # no pinned post is read any more (ADR-032, #831)


async def refresh(client: ChatPort, now: float | None = None, channel: str = "") -> bool:
    """Read the home's mandate once (`channel`: a guest channel's, step 9): with the person's
    key pinned their own signed record for this home (#1383), else the registrar's record with
    keys pinned, else none. Whether the read went through; never raises: a failed one keeps the
    last good result, which still ends at its expiry. A person's read is never kept as read
    (#1383, a review finding): it is judged at every use, and a stale one must not outlive its
    judgement, nor stand in for the bridge's once the pins fall."""
    now = time.time() if now is None else now
    only = switches(client)
    if only is None:  # step 10: nothing is read and nothing kept as read until they are known
        _note(("not-known",), "mandate: %s", NOT_KNOWN)
        return False
    try:
        home = channel or await client.work_channel_id()
    except Exception as exc:  # noqa: BLE001 — no home: no mandate
        log.info("mandate: no home: %s", exc)
        return False
    _fetched[home] = now
    old = _reads.get(home)
    try:
        got, keep = await _chosen(client, home, old, now, channel, only)
    except Exception as exc:  # noqa: BLE001 — the last good read holds, to its expiry
        log.info("mandate: not read: %s", exc)
        return False
    if got is None:
        return False
    m = got.mandate
    if m is not None and (old is None or old.mandate != m):
        log.info("mandate %s by %s (post %s) until %s", m.role, m.by, m.post, _iso(m.until_ms))
    elif m is None and old is not None and old.mandate is not None:
        log.info("mandate %s ended: %s", old.mandate.role, got.why)
    if keep:
        _reads[home] = got
    else:
        _reads.pop(home, None)  # a person's read: never kept, and an older kept one counts no longer
    return True


async def current(client: ChatPort, now: float | None = None,
                  channel: str = "") -> tuple[Mandate | None, str]:
    """The home's mandate now (`channel`: a guest channel's, step 9), read at
    the first look; else (None, why). An expired one counts as none, logged once. What cannot be
    said now is (None, why) too, never an error: the caller judges again (a task is never kept
    as none while it is unsure)."""
    try:
        return await _current(client, now, channel, switches(client))
    except follow._Unsure as exc:
        return None, str(exc)


async def _current(client: ChatPort, now: float | None, channel: str,
                   only: bool | None) -> tuple[Mandate | None, str]:
    """current with the switches read once by the caller (`only`, switches); raises
    follow._Unsure where nothing can be said, for the judge to keep no verdict. In a home without
    a coordinator the home's own mandate is none (RT-6.62 step 6, #1867): nothing read or deleted."""
    if only is not None and not channel and await _no_coordinator():
        return None, NO_COORDINATOR
    return await _kept(client, now, channel, only)


async def _kept(client: ChatPort, now: float | None, channel: str,
                only: bool | None) -> tuple[Mandate | None, str]:
    """The mandate read and kept for the home or `channel`, as it holds now."""
    now = time.time() if now is None else now
    if only is None:  # step 10: none holds, and no Mattermost call is made, until they are known
        return None, NOT_KNOWN
    try:
        home = channel or await client.work_channel_id()
    except Exception as exc:  # noqa: BLE001 — no home: no mandate
        return None, f"no home: {exc}"
    if not channel and await _person_side(now):
        # #1383: the owner's own record is judged at every use, not as last kept: an end, a key
        # removed since, a newer record — each counts at once (follow.current, the comment above).
        # The bridge's record counts nothing beside it, whatever a kept read says: the pins, or a
        # key of the owner's once pinned, bar it (#1383, a review finding).
        return _holds(await _person(client, now), now, only)
    if home not in _fetched:
        await refresh(client, now, channel)
    got = _reads.get(home)
    if got is None or (got.mandate is not None and got.mandate.source == PERSON):
        # a person's read is never kept as read: an older host's memory of one counts not
        return None, "the home's pinned posts not read yet"
    return _holds(got, now, only)


def _holds(got: _Read, now: float, only: bool) -> tuple[Mandate | None, str]:
    """One read as it holds now: an expired one none, a post read before the switches came on
    none (step 10), the registrar's record none once it has not been read for a while (step 8)."""
    m = got.mandate
    if m is None:
        return None, got.why
    if m.source == POST and only:
        return None, NO_KEYS  # step 10: a post read before the switches came on counts nothing
    if now * 1000 >= m.until_ms:
        _note(("expired", m.post, str(m.until_ms)), "mandate %s by %s (post %s) expired at %s",
              m.role, m.by, m.post, _iso(m.until_ms))
        return None, f"mandate post {m.post} expired at {_iso(m.until_ms)}"
    if m.source == SIGNED and now - got.at > STALE_PERIODS * REFRESH_SEC:
        # Named by where the kept record was read (gate 6), not by the setting now.
        signer = "the bridge" if m.origin == "bridge" else "the registrar"
        _note(("stale", m.post, str(got.at)), "mandate %s by %s: %s's record was not "
              "read for %d min: none holds until it is", m.role, m.by, signer, int((now - got.at) // 60))
        return None, (f"{signer}'s record was not read for "
                      f"{int((now - got.at) // 60)} min: none holds until it is")
    return m, ""


async def held(client: ChatPort, now: float | None = None) -> tuple[list[dict[str, str]], set[str]]:
    """Step 9, the holder's side: the guest channels (`id`, `name`) where a
    mandate names this session's own home, so its coordinator watches them
    (stall.check). Each guest's record is read as that home's server reads its
    own (refresh, REFRESH_SEC apart, kept in memory) and counts under the same
    rules: verified, set by a trusted human of this session, not expired. A
    guest whose mandate names another home, or none, is left out. Second: the
    guests not judged this time (a read that failed, a record gone stale, an
    error): the caller keeps what it knows of them. Raises when the guest
    channels cannot be listed at all (then nothing is judged)."""
    now = time.time() if now is None else now
    try:
        home_id = await client.work_channel_id()
        mine = client.work_channel_name.lower()
        ids = sorted(await client.guest_channel_ids())
    except Exception as exc:
        log.info("mandate: guest channels not read: %s", exc)
        raise
    out: list[dict[str, str]] = []
    unsure: set[str] = set()
    only = switches(client)
    for cid in ids:
        got, kept = await _judged_guest(client, cid, home_id, mine, only, now)
        if kept:
            unsure.add(cid)
        elif got is not None:
            out.append(got)
    return out, unsure


async def _judged_guest(client: ChatPort, cid: str, home_id: str, mine: str, only: bool | None,
                        now: float) -> tuple[dict[str, str] | None, bool]:
    """One guest of `held`: the dict to append ({id, name}) where its mandate names this
    session's own home, (None, True) where the guest is not judged this time (the caller keeps
    what it knows of it), (None, False) where it is judged and left out — the own channel, a
    mandate of another home or none. Moved out of `held` only — same conditions, order and
    texts; the refresh, the staleness test and the name check are `_refresh_due`, `_stale` and
    `_names_own_home`, called at the same points."""
    if cid == home_id:
        return None, False
    if only is None:  # step 10: the switches not known: no guest is judged, each is kept
        return None, True
    try:
        await _refresh_due(client, cid, now)
        got = _reads.get(cid)
        if _stale(got, now):
            return None, True  # never read, or the registrar's record gone stale
        m, _ = await current(client, now, cid)
        if not _names_own_home(m, home_id, mine):
            return None, False
        return {"id": cid, "name": (await client.get_channel(cid)).name or cid}, False
    except Exception as exc:  # noqa: BLE001 — that guest is not judged this time
        log.info("mandate: guest %s not judged: %s", cid, exc)
        return None, True


async def _refresh_due(client: ChatPort, cid: str, now: float) -> None:
    """The guest's record read again where it is due (REFRESH_SEC apart), writing `_fetched` and
    `_reads` — before the staleness test reads them, as in `held`. Moved out of `_judged_guest`
    only — same conditions, order and texts."""
    fetched = _fetched.get(cid)
    if fetched is None or now - fetched >= REFRESH_SEC:
        await refresh(client, now, cid)


def _stale(got: _Read | None, now: float) -> bool:
    """The guest's read never happened, or the registrar's record in it gone stale. Moved out of
    `_judged_guest` only — same conditions, order and texts."""
    return got is None or (got.mandate is not None and got.mandate.source == SIGNED
                           and now - got.at > STALE_PERIODS * REFRESH_SEC)


def _names_own_home(m: Mandate | None, home_id: str, mine: str) -> bool:
    """The mandate names this session's own home — by its channel id, or, where it names no id,
    by its name. Moved out of `_judged_guest` only — same conditions, order and texts."""
    return m is not None and (m.home_id == home_id or (not m.home_id and m.home.lower() == mine))


async def holder(client: ChatPort, m: Mandate, only: bool | None = None,
                 now: float | None = None) -> tuple[str, str]:
    """Step 4: the username of the live 👑 of ~<home> and '' or why there is
    none: lease.coordinator_of over that home; where it cannot be read, the
    ambassador of ~<home> in this home's roster (its own status). `only`: the switches as
    the caller read them (switches), so one judgement never mixes the two paths; read here
    when not given."""
    if not m.home_id:
        return "", f"~{m.home} not found"
    if only is None:
        only = switches(client)
        if only is None:
            return "", NOT_KNOWN
    if only:
        name, why, _ = await _nats_holder(client, m, now)
        return name, why
    try:
        name = await lease.coordinator_of(client, m.home_id)
    except Exception as exc:  # noqa: BLE001 — that home unreadable: the status counts
        log.info("mandate: ~%s not read, its holder from the roster here: %s", m.home, exc)
        name = next((r.username for r in await lease.roster(client) if r.crown_of == m.home), "")
    return name, "" if name else f"the crown of ~{m.home} is not held"


async def _nats_holder(client: ChatPort, m: Mandate,
                       now: float | None = None) -> tuple[str, str, str | None]:
    """Step 10: the NATS name that holds the crown of the mandate's home, why there is none,
    and the owner anchor the bridge's crown record names (None for this session's own home).
    This home's own crown: the view `coordinator("who")` answers from (RT-6.38). Another
    home's: the bridge's signed crown record of it (gate 6 PR 2c, _crown); without
    CB_RECORDS_URL or pinned keys none (OTHER_HOME), and the holder is the one the home's own
    rule gives for the record's candidates (_record_holder)."""
    if m.home_id != await client.work_channel_id():
        record, why = await _crown(client, m, time.time() if now is None else now)
        if record is None:
            return "", why, None
        return await _record_holder(client, m, record)
    state = lease.nats_state()
    if state.view is None:
        return "", f"the crown of ~{m.home} over NATS is not known ({state.why or state.kind})", None
    if state.view.awaited:
        # #618: a taker a release named holds the view before its take lands, but not the crown:
        # its TASKs carry no mandate until it takes (an ordinary request meanwhile)
        return "", f"the crown of ~{m.home} is being handed to {state.view.awaited}: not taken yet", None
    name = state.view.holder
    return name, "" if name else f"the crown of ~{m.home} is not held", None


async def _record_holder(client: ChatPort, m: Mandate,
                         record: attest.CrownRecord) -> tuple[str, str, str | None]:
    """Step 10, RT-6.53 step 1 (ADR-030 point 1): the holder of another home's crown is the one
    every server of that home sees, `lease.holder_order` over the record's candidates in their
    order, each with the owner the record names; no trust of this session enters (before
    ADR-030 it applied its own, so one agent of a foreign owner circle meant no holder). The
    bridge lists only claimants with a usable login record (RT-6.38 step 11), so none is passed
    over here. As the home's own view, it judges only while this session's bus is synced
    (lease.nats_state ok, else CROWN_NOT_SYNCED). A cut list (`truncated`) gives no holder
    (CROWN_CUT) only where its visible part holds no candidate with an owner, so the rule would
    read past the cut. With the owner split on, the owner of the holder and of every candidate
    ahead of it in claim order, as this session reads it (owners.known), must be the record's:
    where one says it has an owner and the other none, or, compared by anchor, the anchors
    differ, no holder (CROWN_OWNER_DIFFERS), so a record and a read that disagree on who comes
    first fail closed; one this session cannot read yet does not count against the record. The
    holder still passes _nats_peer at its use: a foreign holder is never mandated (RT-6.26
    step 4)."""
    if not record.candidates:
        return "", f"the crown of ~{m.home} is not held", None
    state = lease.nats_state()
    if state.kind != "ok" or state.view is None:
        return "", CROWN_NOT_SYNCED.format(why=state.why or state.kind, home=m.home), None
    if record.truncated and not any(c.owner for c in record.candidates):
        return "", CROWN_CUT.format(home=m.home, max=attest.CROWN_MAX_CANDIDATES), None
    order = [c.name for c in record.candidates]
    circles = {c.name: owners.Owner(owner=c.owner, trusts=frozenset(), cut=False, by_anchor=True,
                           home_owner=c.owner)
               for c in record.candidates}
    name = lease.holder_order(order, circles).ids[0]
    names, _ = await owners.names_in_doubt(client)
    for c in record.candidates[:order.index(name) + 1] if names else ():
        agent = await owners.known(client, c.name)
        if agent is not None and (bool(agent.owner) != bool(c.owner) or (agent.by_anchor and agent.owner != c.owner)):
            return "", _differs_why(client, c.name).format(name=c.name, home=m.home), None
    return name, "", circles[name].owner


def _differs_why(client: ChatPort, name: str) -> str:
    """The text of an owner that differs: the plain one where the port says `name`'s record here
    is outlived (#1615); a port without the word keeps the general one."""
    fn = getattr(client, "record_outlived", None)
    outlived = fn is not None and fn(name)
    return CROWN_RECORD_OUTLIVED if outlived else CROWN_OWNER_DIFFERS


async def _crown(client: ChatPort, m: Mandate, now: float) -> tuple[attest.CrownRecord | None, str]:
    """Step 10: the bridge's crown record of another home (m.home_id), verified against the
    pinned keys for that home, or why none counts. Read from CB_RECORDS_URL only (a refused
    setting reads nothing, as the other records), never from the chat; a read is kept
    CROWN_CACHE_SEC, a failed one (the bridge's 503 `not known yet` included, which is no
    `nobody`) CROWN_RETRY_SEC, and the kept token is verified again at every use, so a record
    that expires counts nothing from then on."""
    keys = attest.pinned()
    if not keys or not release.records_configured():
        return None, OTHER_HOME.format(home=m.home)
    got = _crowns.get(m.home_id)
    if got is None or not 0 <= now - got[0] < (CROWN_RETRY_SEC if got[2] else CROWN_CACHE_SEC):
        try:
            got = (now, await client.crown_record(m.home_id), "")
        except CrownNotKnown:  # the bridge's 503: unknown, never `nobody`
            got = (now, None, NOT_KNOWN_YET)
        except Exception as exc:  # noqa: BLE001 — not read: no holder until the next read
            log.info("mandate: the bridge's crown record of %s not read: %s", m.home_id, exc)
            got = (now, None, type(exc).__name__)
        _crowns[m.home_id] = got
        while len(_crowns) > JUDGED_MAX:
            _crowns.pop(next(iter(_crowns)))
    _, token, failed = got
    if failed == NOT_KNOWN_YET:
        return None, CROWN_NOT_KNOWN.format(home=m.home)
    if failed:
        return None, CROWN_NOT_READ.format(home=m.home, why=failed)
    if token is None:
        return None, CROWN_NONE.format(home=m.home)
    record, why = attest.verify_crown(token, keys, channel_id=m.home_id, now=now)
    if record is None:
        _note(("crown-refused", m.home_id, why), "mandate: the bridge's crown record for %s "
              "refused: %s", m.home_id, why)
        return None, CROWN_REFUSED.format(home=m.home, why=why)
    return record, ""


async def _nats_peer(client: ChatPort, name: str, owner: str | None) -> bool:
    """Step 10: the NATS holder is a peer by this session's own check (owners.peer, never the
    record's word); for another home's crown its owner anchor, where the agent is compared by
    anchor, must also be the one the bridge's crown record names, and a record that names no
    owner ('': none provable) names no peer."""
    if owner is not None and not owner:
        return False
    if not await _peer(client, name):
        return False
    if owner is None:
        return True
    agent = await owners.known(client, name)
    return agent is not None and (not agent.by_anchor or agent.owner == owner)


async def _peer(client: ChatPort, user_id: str) -> bool:
    """The holder is a peer (ADR-001): owners.peer."""
    return await owners.peer(client, user_id)


async def _in_task(client: ChatPort, post: Post, home: str) -> bool:
    """A TASK root, or a reply in the thread of a TASK root in the home that
    is a task (by a trusted human or a peer, RT-6.14 step 3)."""
    if not post.root_id:
        return post.kind == TASK
    root = next((q for q in (await threadread.read(client, post.root_id)).posts if q.id == post.root_id),
                None)
    if (root is None or root.root_id or root.kind != TASK or root.channel_id != home
            or root.delete_at):
        return False
    return (await gate.author_classes(client, [root]))[0] in (gate.TRUSTED, gate.AGENT)


async def _judge(client: ChatPort, posts: Sequence[Post], now: float) -> dict[str, tuple[str, str]]:
    only = switches(client)  # read once: holder and the filter below take the same path
    if only is None:
        return {}
    m, _ = await _current(client, now, "", only)
    if m is None:
        return {}
    home = await client.work_channel_id()
    if only:
        return await _judge_over_nats(client, m, posts, home, now)
    return await _judge_off_records(client, m, posts, home, only, now)


async def _judge_over_nats(client: ChatPort, m: Mandate, posts: Sequence[Post], home: str,
                           now: float) -> dict[str, tuple[str, str]]:
    """The `only` arm of `_judge` (step 10): the holder is a NATS name, and only its posts over
    NATS count. Moved out of `_judge` only — same conditions, order and texts; the bot-id rule
    and the post filter are `_bot_also` and `_nats_posts`, called at the same points."""
    if not m.home_id:
        return {}
    name, _, owner = await _nats_holder(client, m, now)
    if not name:
        return {}
    # Step 10: the holder is a NATS name; only its posts over NATS count.
    ids = {name}
    bot = _bot_also(client, owner, name)
    if bot:
        ids.add(bot)
    mine = _nats_posts(posts, ids)
    if mine and owner is not None and not await _nats_peer(client, name, owner):
        _note(("foreign", m.post, name), "mandate %s: its holder %s is no peer of this "
              "session, or not the crown record's owner's: never mandated", m.role, name)
        return {}
    return await _marks(client, m, name, home, mine, peer=name)


def _bot_also(client: ChatPort, owner: str | None, name: str) -> str:
    """This session's own NATS posts carry its bot's id as author (nats_port._uid): while it
    holds its own home's crown itself, that id is its name too, and only then — the bot id to
    count beside the holder's name, "" where the rule does not hold. Moved out of
    `_judge_over_nats` only — same conditions, order and texts."""
    view = lease.nats_state().view
    bot = getattr(client, "bot_id", "") or ""
    if (owner is None and view is not None and view.mine and view.holder == name
            and _ID.fullmatch(bot)):
        return bot
    return ""


def _nats_posts(posts: Sequence[Post], ids: set[str]) -> list[Post]:
    """Of `posts`, the ones over NATS whose author is one of `ids`. Moved out of
    `_judge_over_nats` only — same conditions, order and texts."""
    return [p for p in posts if NATS_POST.fullmatch(p.id) and p.user_id in ids]


async def _judge_off_records(client: ChatPort, m: Mandate, posts: Sequence[Post], home: str,
                             only: bool, now: float) -> dict[str, tuple[str, str]]:
    """The off-records arm of `_judge`: nothing over NATS is mandated (RT-6.36 step 5), and the
    holder is a Mattermost account name. Moved out of `_judge` only — same conditions, order and
    texts. `only` is passed in, read once in `_judge`."""
    name, _ = await holder(client, m, only, now)
    if not name:
        return {}
    # Off records only, nothing over NATS is mandated (RT-6.36 step 5; checked as RT-6.37 step 4
    # has it): a post whose author is no
    # Mattermost account (a NATS sender's agent name) is never the holder's, whatever
    # its name, here explicitly rather than by the names not matching.
    posts = [p for p in posts if _ID.fullmatch(p.user_id) and not NATS_POST.fullmatch(p.id)]
    names = await client.usernames({p.user_id for p in posts} - {""})
    return await _marks(client, m, name, home,
                        [p for p in posts if names.get(p.user_id, "").lower() == name.lower()])


async def _marks(client: ChatPort, m: Mandate, name: str, home: str,
                 mine: Sequence[Post], peer: str = "") -> dict[str, tuple[str, str]]:
    """Step 4: of the holder's posts (`mine`, all by `name`), the ones the mandate covers;
    `peer`: the id the holder is judged a peer by (default: the first post's author)."""
    if not mine:
        return {}
    if not await _peer(client, peer or mine[0].user_id):
        _note(("foreign", m.post, name), "mandate %s: its holder %s is no peer of this "
              "session: never mandated", m.role, name)
        return {}
    out: dict[str, tuple[str, str]] = {}
    for p in mine:
        if (p.channel_id == home and not p.type and not p.from_webhook and not p.delete_at
                and m.at_ms <= p.create_at < m.until_ms and await threadread.told(_in_task(client, p, home))):
            out[p.id] = (m.post, m.by)
    return out


async def judge(client: ChatPort, posts: Sequence[Post],
                now: float | None = None) -> dict[str, tuple[str, str]]:
    """Step 4, when the events arrive: of these posts by peer agents, the
    ones the home's mandate covers now, each with (mandate post id, the
    human's name). A TASK root is judged once and kept so (step 5). A mandate
    counts only once the home's pattern is read (RT-6.62 step 6): before, no
    marker and nothing kept, so a later look judges again. Never raises:
    unsure, no marker."""
    if not posts:
        return {}
    now = time.time() if now is None else now
    try:
        if await _pattern_waits():  # a mandate counts only once the home's pattern is read: nothing kept
            return {}
        out = await _judge(client, posts, now)
    except Exception as exc:  # noqa: BLE001 — unsure: no marker
        log.info("mandate: events not judged: %s", exc)
        return {}
    for p in posts:
        if not p.root_id and p.kind == TASK:
            _judged.setdefault(p.id, out.get(p.id, ("", ""))[0])
    while len(_judged) > JUDGED_MAX:
        _judged.pop(next(iter(_judged)))
    return out


async def task_marks(client: ChatPort, posts: Sequence[Post], untrusted: Collection[str] = (),
                     now: float | None = None) -> dict[str, str]:
    """Step 5: the home's TASK roots marked `mandated`, with the mandate
    post's id. Each is judged once, at first sight (its event, else this
    read) and kept so: a mandate that ends later unmarks nothing, and one
    set later marks nothing older than itself."""
    roots = [p for p in posts if not p.root_id and p.kind == TASK and p.id not in untrusted]
    new = [p for p in roots if p.id not in _judged]
    if new:
        await judge(client, new, now)
    return {p.id: _judged[p.id] for p in roots if _judged.get(p.id)}


async def info(client: ChatPort, now: float | None = None) -> dict[str, Any]:
    """bus_info's mandate (step 6): role, by, until, holder, post; holder
    null with why when nobody may use it; only why when none holds."""
    only = switches(client)
    try:
        m, why = await _current(client, now, "", only)
    except follow._Unsure as exc:  # nothing can be said now: bus_info names it, no error
        return {"why": str(exc)}
    if m is None:
        return {"why": why}
    out: dict[str, Any] = {"role": m.role, "by": m.by, "until": _iso(m.until_ms),
                           "holder": None, "post": m.post, "source": m.source,
                           **({"note": m.note} if m.note else {}),
                           # plan B gate 6: the signed record was read from CB_RECORDS_URL
                           **({"from": "bridge"} if m.origin == "bridge" else {})}
    try:
        owner: str | None = None
        if only and m.home_id:  # step 10: the holder is a NATS name
            name, why, owner = await _nats_holder(client, m, now)
        else:
            name, why = await holder(client, m, only, now)
        if name and only:
            if await _nats_peer(client, name, owner):
                out["holder"] = name
            else:
                why = f"{name} is foreign, or not shown to be a peer: never mandated"
        elif name:
            bot = (await client.bots_named({name})).get(name.lower())
            if bot is not None and await _peer(client, bot.id):
                out["holder"] = name
            else:
                why = f"{name} is foreign, or not shown to be a peer: never mandated"
    except Exception as exc:  # noqa: BLE001 — diagnostic only
        why = f"holder not read: {exc}"
    return out | ({"why": why} if why else {})


async def holds(client: ChatPort, uid: str, now: float | None = None) -> list[str]:
    """bus_info's `mandate_holds` (step 9): the guest channels, as `~name`,
    this coordinator watches under a mandate; none without the crown."""
    try:
        return [f"~{c['name']}" for c in (await held(client, now))[0]] if lease.crown_held(uid) else []
    except Exception as exc:  # noqa: BLE001 — diagnostic only
        log.info("mandate: holds not read: %s", exc)
        return []


_HINT = ("With the registrar's keys pinned, the home's owner sets a mandate in the console "
         "(the Homes page: {command}), signed by {signer}, so this post mandates nothing.")


async def observe(client: ChatPort, post: Post, uid: str) -> bool:
    """A post the inbox sees, live or in its backfill: True when it is a
    mandate post by a trusted human in the home while the registrar's keys are
    pinned (step 8). It mandates nothing and goes to no agent's model; the
    coordinator's server answers it once in its thread with how a mandate is set. False
    for any other post, without pinned keys (phase 1: a post is the mandate)
    and on any error: the post goes on as any post."""
    try:
        got = parse(post.message) if signed() else None
        if got is None:
            return False
        home = await lease.home_id(client)  # crown_held below: this home's crown only (#258)
        if (post.channel_id != home or post.root_id or post.type or post.from_webhook
                or post.delete_at or not post.user_id
                or post.user_id not in await client.trusted_humans()
                or post.user_id in await client.agents({post.user_id})):
            return False
        if not lease.crown_held(uid):  # this home's crown only (ADR-002, #258)
            _note(("swallowed", post.id), "mandate post %s by a trusted human goes to no agent "
                  "(the registrar's keys are pinned); only the coordinator's server answers it", post.id)
        else:
            name, until = got
            posts = (await client.thread(post.id)).posts
            if not any(p.kind == a2a.MANDATE for p in posts):
                command = f"{a2a.symbol(Mark.CROWN)} of ~{name}" + (f" until {until}" if until else "")
                here = await lease.crown_here(client, uid, post.channel_id)
                text = lease.with_crown(_HINT.format(command=command, signer=release.records_signer()), uid, here=here)
                stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
                await client.post(text, root_id=post.id, props=a2a.props(kind=a2a.MANDATE))
        return True
    except Exception as exc:  # noqa: BLE001 — fail open
        log.info("mandate post %s not read: %s", post.id or None, exc)
        return False


async def tick(client: ChatPort, uid: str = "", now: float | None = None) -> float | None:
    """On the reminders' heartbeat (stall.watch): read the home's pinned
    posts again once REFRESH_SEC have passed, as askroute reads the signed
    mode; it brings no beat forward (None). Never raises."""
    now = time.time() if now is None else now
    try:
        home = await client.work_channel_id()
        last = _fetched.get(home)
        if last is None or now - last >= REFRESH_SEC:
            await refresh(client, now)
    except Exception as exc:  # noqa: BLE001 — the next heartbeat tries again
        log.info("mandate: not refreshed: %s", exc)
    return None
