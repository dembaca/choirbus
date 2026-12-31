"""Steering roles at the crown holder's host (RT-6.70, #1643, ADR-026's amendment of 2026-12-30): the owner's
wishes read from `PRESENCE`, the role record the holder keeps, and the crown wish.

What the bus delivers (natsbus routes it here, on its loop):
- `<presence>.wish.<home>.<agent>.<role>.<anchor>`, the owner's unsigned wish (`offer_wish`). It is read strictly
  (`roles.decode_wish`, with the message's server time as the reader's clock) and kept per agent and role, the
  newest by the server's time; a refused one changes nothing. Whether it counts is judged at each use
  (`wishes`): the subject's anchor is the `home_owner` the session's own login record states, the wished agent's
  attestation names that same owner, and `until` has not passed by this host's clock. The rest is dropped
  silently, with a debug line once per wish.
- `<presence>.role.<home>.<agent>`, an agent's role record (`offer_record`), the last per agent; which counts is
  `roles.pick_record`, read only where it is needed.

What the holder does (`tick`, after each crown tick, lease.heartbeat's watch in server.py):
- On its first tick wearing the crown it starts from the record that counts (`pick_record` with its own name and
  the server's time of the claim it holds its place with, carried through the 23 h renewals: Bus.claim_place,
  never the renewal message's time) and adopts its entries as they are, extending no `until` (step 5). It writes
  its own record, `<presence>.role.<home>.<holder>`, whenever it changed and at least every ROLE_REWRITE_SEC,
  measured first (`roles.fit_role_record`); one that does not fit is not written and logged once per state.
- The holder of another person (not an agent of the home's owner) assigns nothing: its host declines each open
  wish itself with FOREIGN, without waking its agent, and turns every entry `ending` (`_foreign`).
- It moves no role on a wish by itself (step 4): `assign` and `decline` are what `coordinator("reviewer")` and
  `coordinator("decline")` call. `assign` gives a role only on a sure `designated`, only to an agent of the home's
  owner, at most AUTO_REVIEWERS by its own choice and up to MAX_REVIEWERS by the owner's wishes, and not while
  the owner's `want: end` for that agent is valid.
- Each valid wish it has not answered wakes it once, the event `role_wish` (rolewake.wish, step 4); a crown wish for
  itself is worn, not told. `decline_open` is `coordinator("decline")`: every open wish for the agent.
- An adopted entry the reviewer's host already turned `ending`, as its presence echo `review` says, takes that
  `ending` and its `until` (`_echoed`, step 5): a new holder neither restarts nor extends it. Adopted means
  remembered at the adoption (agent, `since`), never compared with the tenure; an assignment forgets the agent's.
- `assign`, `decline` and `flush` ask the crown at the moment of the call (`_holder_refusal`, lease.nats_state):
  in doubt or not held, a refusal and nothing written; the tenure ends only at a tick, never in the trust
  carrier's bounded wait. `flush` says whether the record is on the bus; a change not written is held.
- On a sure `none` (`pattern.reviewers_state`) every `active` reviewer turns `ending`, `until` ENDING_MAX_SEC on;
  in doubt (None: right after a start, a lost connection) nothing changes (step 8). A reviewer that holds the
  crown leaves the list (step 9).
- After a time away (a re-read of `PRESENCE`, the trust carrier's wait, or a gap between ticks) the holder looks
  for a record another crown wearer wrote meanwhile, later than every one it already knew before; it writes
  nothing of its own while it looks (`_look`, step 5). An entry counts as gone only once this holder was on the
  bus GONE_SEC on end and saw no valid login record of its agent all that time (`_gone`).
- A crown wish is `used` once the wished agent wore the crown after the wish (step 10); the holder that wears it
  records the outcome, and `used` lives in the record across restarts (fit_role_record never drops a valid one).

The crown wish on every host (`tick` too): while a crown counts, a host whose claim stands ahead of a standing,
awake wished agent steps aside once per wish (keyed by the wish message's server time, never the body's `iat`)
when the holder this host saw at the wish's first tick is gone; a holder still standing decides by itself
(handover or decline). A wish settled (`used`, `declined`) in a record, or worn since, moves nothing.

The one-hour rule after the last holder and the `review` echo are the reviewer's host's (reviewhost.py, step 6).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from . import roles, rolewake
from .roles import HeldOutcome, Outcome, Reviewer, RoleCandidate, Wish

if TYPE_CHECKING:
    from .lease import CrownView
    from .natsbus import Attestation, PresenceCard

log = logging.getLogger(__name__)

ROLE_REWRITE_SEC = 3600  # the hourly check: the record is written again at least this often (step 5)
WISHES_MAX = 512  # wishes kept (two per own agent); the oldest by server time goes first
RECORDS_MAX = 256  # role records kept, one per agent
SEEN_MAX = 256  # crown wishes remembered (first holder, stepped aside, worn)


class Bus(Protocol):
    """What the holder needs of the NATS bus (natsbus.NatsBus)."""

    @property
    def name(self) -> str: ...

    def attestation_of(self, agent: str) -> Attestation | None: ...

    def synced_for(self) -> float | None:
        """Seconds since `PRESENCE` was last read again in full (a connection opened), None while it is not."""
        ...

    def role_ground(self) -> tuple[str, str] | None:
        """(home, home_owner) as the session's own login record states them, None in doubt."""
        ...

    def server_clock(self) -> float:
        """The server's time now, 0.0 when not known (natsbus.NatsBus.server_clock)."""
        ...

    def claim_place(self, agent: str) -> float | None:
        """The server's time of the claim the agent holds its place with, carried through renewals; None without."""
        ...

    async def publish_role(self, body: bytes) -> None: ...

    def card_of(self, agent: str) -> PresenceCard:
        """The agent's newest presence card, `review` decoded at that message's server time (step 6)."""
        ...

    def presence_at(self, agent: str) -> float | None:
        """The server's time of the agent's newest presence, None without one."""
        ...


@dataclass(frozen=True)
class HeldWish:
    """A wish as the bus delivered it: the decoded body, the server's time of its message and its stream
    sequence, and the subject's anchor (from its token)."""
    agent: str
    wish: Wish
    written: int
    seq: int
    anchor: str

    @property
    def key(self) -> tuple[str, int]:
        """The crown events' key: the wished agent and the wish message's server time (never `iat`)."""
        return self.agent, self.written


_bus: Bus | None = None
_wishes: dict[tuple[str, str], HeldWish] = {}  # (agent, role) -> the newest wish
_records: dict[str, tuple[bytes, int, int]] = {}  # agent -> (raw, server time, stream sequence)
_noted: set[tuple[Any, ...]] = set()  # debug lines once each

# The holder's state, for the current tenure only.
_tenure: int | None = None  # the server's time of the claim it took the crown with; None: not holding
_reviewers: list[Reviewer] = []
_outcomes: list[HeldOutcome] = []  # in the order they were recorded, the oldest first
_adopted_at = 0  # the server's time of the record adopted at the tenure's start, 0 for none
_adopted: set[tuple[str, int]] = set()  # the entries adopted then (agent, since) that no assignment replaced
_written: bytes | None = None  # the last body written in this tenure
_held_tick = 0.0  # when the holder's part last ran in this tenure (`hold`'s now)
_resync = False  # a bounded wait after a reconnect came in this tenure: the next tick looks for a later record
_reread_at: float | None = None  # the monotonic time of the bus's last full read of PRESENCE, as the last tick saw it
_look_until = 0.0  # while `now` is before it the holder looks for a record written while it was away, writing none
_look_gap = False  # the look came from a gap alone, no re-read yet: it goes on until LOOK_SEC is over
_known_at = 0  # the newest server time of another known writer's record, at the last tick without an absence
_watch_since = 0.0  # since when this holder has been on the bus without a break (`hold`'s now)
_valid_at: dict[str, float] = {}  # a listed reviewer -> the last tick that saw a valid login record of it
_written_at = 0.0
_too_large: tuple[Any, ...] | None = None  # the state last logged as not fitting
_refused = False  # an older login service refused the publish: logged once
_refused_at = 0.0  # when it last refused: tried again at the hourly check only

# The crown wish on every host.
_first_holder: dict[tuple[str, int], str] = {}
_stepped: set[tuple[str, int]] = set()
_worn: set[tuple[str, int]] = set()
_told: set[tuple[str, str, int]] = set()  # the wishes the holder was told of (agent, role, iat): once each
_switch_read: tuple[float, dict[str, int]] | None = None  # (now, `_switched`'s answer): read once per tick


def bind(bus: Bus | None) -> None:
    global _bus
    _bus = bus


def reset() -> None:
    """Forget everything (tests; a server that starts anew reads `PRESENCE` again)."""
    global _bus, _refused, _refused_at, _switch_read
    _bus, _switch_read = None, None
    _wishes.clear()
    _records.clear()
    _noted.clear()
    _refused, _refused_at = False, 0.0
    _end_tenure()
    _first_holder.clear()
    _stepped.clear()
    _worn.clear()
    _told.clear()


def _end_tenure() -> None:
    global _tenure, _written, _written_at, _too_large, _adopted_at, _held_tick, _resync
    global _reread_at, _look_until, _look_gap, _known_at, _watch_since
    _tenure, _written, _written_at, _too_large, _adopted_at = None, None, 0.0, None, 0
    _held_tick, _resync = 0.0, False
    _reread_at, _look_until, _look_gap, _known_at, _watch_since = None, 0.0, False, 0, 0.0
    _valid_at.clear()
    _adopted.clear()
    _reviewers.clear()
    _outcomes.clear()


def _note(key: tuple[Any, ...], msg: str, *args: object) -> None:
    if key not in _noted:
        if len(_noted) >= SEEN_MAX:
            _noted.clear()
        _noted.add(key)
        log.debug(msg, *args)


def _bounded(store: dict[Any, Any], most: int, age: Callable[[Any], int]) -> None:
    while len(store) > most:
        del store[min(store, key=lambda k: age(store[k]))]


# --- what the bus delivers ---------------------------------------------------------------------------------

def offer_wish(agent: str, role: str, anchor: str, data: bytes, written: float, seq: int) -> None:
    """A wish on `<presence>.wish.<home>.<agent>.<role>.<anchor token>` of this session's home (RT-6.70 step 3),
    `anchor` already from its token. Read with the message's server time; an older message than the one kept
    changes nothing, a refused one neither."""
    got = roles.decode_wish(data, role, int(written))
    if isinstance(got, roles.Refused):
        _note(("refused", agent, role, seq), "roles: a wish for %s (%s) dropped: %s", agent, role, got.reason)
        return
    held = _wishes.get((agent, role))
    if held is not None and (held.written, held.seq) >= (int(written), seq):
        return
    _wishes[(agent, role)] = HeldWish(agent, got, int(written), seq, anchor)
    _bounded(_wishes, WISHES_MAX, lambda h: h.written)


def offer_record(agent: str, data: bytes, written: float, seq: int) -> None:
    """An agent's role record on `<presence>.role.<home>.<agent>` of this session's home: the newest per agent."""
    kept = _records.get(agent)
    if kept is not None and (kept[1], kept[2]) >= (int(written), seq):
        return
    _records[agent] = (data, int(written), seq)
    _bounded(_records, RECORDS_MAX, lambda r: r[1])


def _ground() -> tuple[str, str] | None:
    return _bus.role_ground() if _bus is not None else None


def _owner_of(agent: str) -> str:
    att = _bus.attestation_of(agent) if _bus is not None else None
    return att.owner_anchor if att is not None else ""


def _owners(held: HeldWish, home_owner: str) -> bool:
    """The owner wishes only for their own agents (step 3): the subject's anchor and the wished agent's owner are
    the home's owner."""
    if held.anchor != home_owner or _owner_of(held.agent) != home_owner:
        _note(("foreign", held.agent, held.wish.role, held.seq),
              "roles: a wish for %s (%s) dropped: not the home owner's own agent", held.agent, held.wish.role)
        return False
    return True


def _counts(held: HeldWish, home_owner: str, now: float) -> bool:
    """The owner's own (`_owners`), and the wish has not run out."""
    return _owners(held, home_owner) and now < held.wish.until


def _switched(now: float) -> dict[str, int]:
    """Per role, the server's time of the message that last switched it off (pattern.switched_off); read once for
    the calls of one moment (a tick passes the same `now` to all)."""
    global _switch_read
    from . import pattern  # here: pattern imports follow, which imports lease

    if _switch_read is not None and _switch_read[0] == now:
        return _switch_read[1]
    try:
        got = {role: pattern.switched_off(role) for role in ("crown", "reviewer")}
    except Exception as exc:  # noqa: BLE001 — not read: no wish lapses by it
        log.info("roles: the home's switch record not read (%s)", type(exc).__name__)
        got = {}
    _switch_read = (now, got)
    return got


def _lapsed(held: HeldWish, switched: Mapping[str, int]) -> bool:
    """An open `on` wish no longer counts once the switch for its role was off after it (step 8): "Designated
    Coordinator: No" for the crown, "Designated Reviewers: No" for a reviewer, by the server's time of the
    switch record's message against the wish message's (`written`); a record signed anew with the same value
    lapses nothing. Only while it has not become a role (a reviewer entry of the holder's, a crown wish worn); a
    role already running stays."""
    if held.wish.want != "on" or switched.get(held.wish.role, 0) <= held.written:
        return False
    if held.wish.role == "crown":
        return held.key not in _worn and not _has_outcome(held, ("used",))
    return all(r.agent != held.agent for r in _reviewers)


def wishes(now: float | None = None) -> list[HeldWish]:
    """The wishes that count now for this session's home, oldest message first; none in doubt."""
    now = time.time() if now is None else now
    ground = _ground()
    if ground is None or not ground[1]:
        return []
    switched = _switched(now)
    return sorted((h for h in _wishes.values() if _counts(h, ground[1], now) and not _lapsed(h, switched)),
                  key=lambda h: (h.written, h.seq))


def _wish_for(agent: str, role: str, now: float) -> HeldWish | None:
    return next((h for h in wishes(now) if h.agent == agent and h.wish.role == role), None)


def carried_out(held: HeldWish, now: float) -> bool:
    """The role record that counts lists the wish `done` (by `iat` equality): the coordinator carried it out."""
    got = picked(None, None, now)
    return got is not None and any((o.agent, o.role, o.iat, o.outcome) == (held.agent, held.wish.role,
                                                                          held.wish.iat, "done")
                                   for o in got.record.wishes)


def own_wish(agent: str, now: float, role_since: int | None = None) -> HeldWish | None:
    """The owner's valid reviewer wish for `agent` (the reviewer's host without a coordinator, RT-6.70 step 7).
    With `role_since` (a role runs, started then, by the wish's `iat` or the entry's `since`): the owner's last
    `want: end` also after its `until`, while it is newer than that start, so an end that ran out while the host
    was away still ends the role, and an old end never cuts a newer assignment. An `on` counts only before `until`."""
    held = _wish_for(agent, "reviewer", now)
    if held is not None or role_since is None:
        return held
    late, ground = _wishes.get((agent, "reviewer")), _ground()
    if late is None or late.wish.want != "end" or late.wish.iat <= role_since or ground is None or not ground[1]:
        return None
    return late if _owners(late, ground[1]) else None


def _candidates() -> list[RoleCandidate]:
    return [RoleCandidate(agent, raw, written, _owner_of(agent) or None)
            for agent, (raw, written, _seq) in _records.items()]


def written_of(agent: str) -> int:
    """The server's time of `agent`'s last role record, 0 without one (the reviewer's host, RT-6.70 step 5)."""
    kept = _records.get(agent)
    return kept[1] if kept is not None else 0


def picked(holder: str | None, since: int | None, now: float | None = None) -> roles.PickedRecord | None:
    """The role record that counts (roles.pick_record) for `holder` since `since`, None without one."""
    now = time.time() if now is None else now
    ground = _ground()
    owner = ground[1] if ground is not None and ground[1] else None
    return roles.pick_record(_candidates(), holder, since, owner, int(now))


# --- the holder's record -----------------------------------------------------------------------------------

def _adopt(record: roles.RoleRecord | None) -> None:
    """Step 5: a new holder takes the entries that count as they are; an outcome's wish until comes from the
    wish it belongs to (by `iat` equality), 0 when that wish is gone, so it is the first to be dropped."""
    _reviewers[:] = list(record.reviewers) if record is not None else []
    _adopted.clear()
    _adopted.update((r.agent, r.since) for r in _reviewers)
    _outcomes[:] = [HeldOutcome(o, _until_of(o)) for o in (record.wishes if record is not None else ())]


ECHO_GAP_SEC = 600  # a presence this much newer than the adopted record that names no `review`: the role ended


def _ended_by_host(entry: Reviewer, written: int, now: float) -> bool:
    """Step 5: an adopted `active` entry whose role its reviewer's host has already ended (by the hour without a
    holder, the switch or its `until`; the record kept no until): the agent is reachable (a fresh presence), its host
    knows roles (it states `reviewers`), that presence names no `review` and the server wrote it ECHO_GAP_SEC or more
    after the adopted record, so a reviewer just appointed, whose echo has not come yet, keeps its role."""
    from .natsbus import PRESENCE_FRESH_SEC

    if entry.state != "active" or _bus is None:
        return False
    card, at = _bus.card_of(entry.agent), _bus.presence_at(entry.agent)
    clock = _bus.server_clock() or now
    return at is not None and clock - at < PRESENCE_FRESH_SEC and card.reviewers is not None \
        and card.review is None and at >= written + ECHO_GAP_SEC


def _drop_ended(written: int, now: float) -> None:
    gone = [r for r in _reviewers if _ended_by_host(r, written, now)]
    for entry in gone:
        log.info("roles: %s's host ended its role before this adoption: left out (RT-6.70 step 5)", entry.agent)
    _reviewers[:] = [r for r in _reviewers if r not in gone]
    _adopted.difference_update((r.agent, r.since) for r in gone)


def _until_of(outcome: Outcome) -> int:
    held = _wishes.get((outcome.agent, outcome.role))
    return held.wish.until if held is not None and held.wish.iat == outcome.iat else 0


def _record_outcome(outcome: Outcome, until: int) -> None:
    """One outcome per agent and role (the record refuses two): a newer wish's outcome replaces the older."""
    _outcomes[:] = [h for h in _outcomes if (h.outcome.agent, h.outcome.role) != (outcome.agent, outcome.role)]
    _outcomes.append(HeldOutcome(outcome, until))


def _has_outcome(held: HeldWish, kinds: Sequence[str]) -> bool:
    return any(h.outcome.agent == held.agent and h.outcome.role == held.wish.role and h.outcome.iat == held.wish.iat
               and h.outcome.outcome in kinds for h in _outcomes)


def _ending(entry: Reviewer, now: float) -> Reviewer:
    """An entry turns `ending`, `until` ENDING_MAX_SEC on by the server's clock where this host's runs ahead
    (`server_based`): every reader holds `until` to 8 h after the record's server time (step 5)."""
    if entry.state == "ending":
        return entry
    return replace(entry, state="ending", until=roles.server_based(now, _bus.server_clock() if _bus else 0.0)
                   + roles.ENDING_MAX_SEC)


FOREIGN = "another person's coordinator: only a coordinator of the home's owner assigns"


def _foreign() -> bool:
    """This holder is not an agent of the home's owner (another person's coordinator, RT-6.53): it assigns
    nothing (step 4)."""
    ground, own = _ground(), _owner_of(_bus.name) if _bus is not None else ""
    return ground is not None and bool(ground[1]) and bool(own) and own != ground[1]  # own unknown: not foreign


def _tidy(me: str, reviewers_state: str | None, now: float, foreign: bool = False) -> None:
    """Each tick: an `ending` entry past its until goes, a reviewer that holds the crown leaves the list (step
    9), and on a sure `none` every reviewer turns `ending` (step 8), as on the host of another person's
    coordinator, whose record lists no `active` one (step 4); in doubt nothing turns."""
    kept = [r for r in _reviewers if r.agent != me and (r.until is None or r.until > now)]
    if reviewers_state == "none" or foreign:
        kept = [_ending(r, now) for r in kept]
    elif reviewers_state is not None:
        kept = [_ending(r, now) if _gone(r) else r for r in kept]
    clock = _bus.server_clock() if _bus else 0.0
    _reviewers[:] = [_held_down(r, clock) for r in kept]


GONE_SEC = 1800.0  # on the bus this long without a break and no valid login record of the agent seen: it is gone


def _gone(entry: Reviewer) -> bool:
    """The entry's agent had no valid login record all the GONE_SEC this holder has been on the bus without a break
    (`_restart_watch`): its session ended. A record not read yet, or one that ran out while this host slept, is no
    end: a login record lives 15 minutes and is renewed every 14. On a sure reading a gone entry turns `ending`,
    so it is gone after at most 8 h; it no longer counts for the three and makes room at eight (step 5)."""
    if _owner_of(entry.agent):
        return False
    return _held_tick - max(_watch_since, _valid_at.get(entry.agent, 0.0)) >= GONE_SEC


def _note_valid(now: float) -> None:
    """Each tick: the listed reviewers with a valid login record now (`_gone`)."""
    listed = {r.agent for r in _reviewers}
    for agent in [a for a in _valid_at if a not in listed]:
        del _valid_at[agent]
    _valid_at.update((a, now) for a in listed if _owner_of(a))


def _held_down(entry: Reviewer, clock: float) -> Reviewer:
    """An `ending` until stamped while the server's time was not known, lowered once it is (`roles.held_down`):
    the changed record is written at once (step 5)."""
    if entry.state != "ending" or entry.until is None:
        return entry
    return replace(entry, until=roles.held_down(entry.until, clock))


def _decline_foreign(now: float) -> None:
    """Step 4: the host of another person's coordinator declines every open wish itself, with FOREIGN, without
    waking its agent, so the owner sees why at once."""
    for held in wishes(now):
        if not _has_outcome(held, roles.OUTCOMES):
            _record_outcome(Outcome(held.agent, held.wish.role, held.wish.iat, "declined", FOREIGN), held.wish.until)


def _echoed(entry: Reviewer, now: float) -> Reviewer:
    """Step 5: an entry adopted from an earlier holder (remembered by agent and `since` at the adoption, whenever
    the earlier holder assigned it; no new assignment since) that the reviewer's host already turned `ending`
    itself, as its presence echo says (written after the adopted record), takes that `ending` with the echo's
    `until`, or the earlier of two: a new holder neither restarts nor extends it."""
    if _bus is None or _tenure is None or (entry.agent, entry.since) not in _adopted:
        return entry
    review, at = _bus.card_of(entry.agent).review, _bus.presence_at(entry.agent)
    if review is None or review.state != "ending" or review.until is None or now >= review.until \
            or at is None or at < _adopted_at:
        return entry
    return replace(entry, state="ending", until=review.until if entry.until is None else min(entry.until,
                                                                                            review.until))


def _tell_wishes(me: str, now: float) -> None:
    """Step 4: each valid wish of the owner not answered yet wakes the holder once (rolewake.wish), by its `iat`;
    a crown wish for the holder itself is worn, not told."""
    for held in wishes(now):
        key = (held.agent, held.wish.role, held.wish.iat)
        if key in _told or _has_outcome(held, roles.OUTCOMES) \
                or (held.agent == me and held.wish.role == "crown" and held.wish.want == "on"):
            continue
        if len(_told) >= SEEN_MAX:
            _told.clear()
        _told.add(key)
        rolewake.wish(held.agent, held.wish.role, held.wish.want, held.wish.until)


def _worn_by_me(me: str, now: float) -> None:
    """Step 10: a crown wish for this holder is used once it wears the crown after the wish."""
    for held in wishes(now):
        if held.agent == me and held.wish.role == "crown" and held.wish.want == "on" \
                and not _has_outcome(held, ("used",)):
            _record_outcome(Outcome(me, "crown", held.wish.iat, "used"), held.wish.until)
            _worn.add(held.key)


def _state_key() -> tuple[Any, ...]:
    return tuple(_reviewers), tuple(_outcomes)


def _body(now: float) -> bytes | None:
    """The record as it may be written, or None when it does not fit: logged once per state, not each try."""
    global _too_large
    try:
        raw = roles.fit_role_record(_reviewers, _outcomes, int(now))
    except roles.RecordTooLarge as exc:
        if _too_large != _state_key():
            _too_large = _state_key()
            log.warning("roles: the role record does not fit (%s): not written, the last one keeps counting "
                        "(RT-6.70 step 5)", exc)
        return None
    _too_large = None
    return raw


UNWRITTEN = "not written yet: retried at the next tick by itself"
AWAY_LOOK = "the coordinator looks for a role record written while it was away: try again in up to 2 minutes"
LOOKING = "held: the coordinator looks for a record written while it was away, written at the next tick by itself"
REFUSED = "the login service refuses role records: not written, retried only at the hourly check"
NO_FIT = "the record does not fit: not written, the last one keeps counting"


async def _write(now: float) -> str:
    """Writes the record when it changed or the hourly check is due: '' when the record as it stands is on the
    bus, else why not. A publish that fails is tried at the next tick; one an older login service refuses is
    taken quietly and tried again only at the hourly check (step 5's error table)."""
    global _written, _written_at, _refused, _refused_at
    raw = _body(now)
    if raw is None:
        return NO_FIT
    if _bus is None:
        return UNWRITTEN
    if raw == _written and now - _written_at < ROLE_REWRITE_SEC:
        return ""
    if _refused and now - _refused_at < ROLE_REWRITE_SEC:
        return REFUSED
    from .natsbus import PublishRefused

    try:
        await _bus.publish_role(raw)
    except PublishRefused:
        if not _refused:
            log.info("roles: the login service refused the role record (an older one?): taken quietly")
        _refused, _refused_at = True, now
        return REFUSED
    except Exception as exc:  # noqa: BLE001 — the bus gone or a timeout: the next tick tries again
        log.info("roles: the role record not written (%s): tried again at the next tick", type(exc).__name__)
        return UNWRITTEN
    _written, _written_at, _refused = raw, now, False
    return ""


async def _reviewers_state() -> str | None:
    from . import pattern  # here: pattern imports follow, which imports lease

    try:
        return await asyncio.to_thread(pattern.reviewers_state)
    except Exception as exc:  # noqa: BLE001 — in doubt: nothing turns
        log.info("roles: the home's reviewers not read (%s): in doubt", type(exc).__name__)
        return None


AWAY_SEC = 60.0  # a gap between the holder's ticks this much over the beat: it may have been away (asleep, cut off)


LOOK_SEC = 120.0  # after a gap without a re-read, or with a later record of a writer not known yet, it looks this long
REREAD_SLACK_SEC = 1.0  # two readings of the bus's last re-read further apart than this: a new one


def _reread_mark() -> float | None:
    """The monotonic time the bus last read `PRESENCE` again in full, None while it has not."""
    got = _bus.synced_for() if _bus is not None else None
    return None if got is None else time.monotonic() - got


def _reread() -> bool:
    """Whether the bus read `PRESENCE` again since the last tick (a reconnect): remembered for the next tick."""
    global _reread_at
    mark, seen = _reread_mark(), _reread_at
    _reread_at = mark
    return mark is not None and seen is not None and abs(mark - seen) > REREAD_SLACK_SEC


def _restart_watch(now: float) -> None:
    """The holder is on the bus again after a break: `_gone`'s GONE_SEC start anew."""
    global _watch_since
    _watch_since = now
    _valid_at.clear()


def _known_writers() -> int:
    """The newest server time of a record by another agent of the home's owner; a writer not known yet counts not."""
    ground = _ground()
    owner = ground[1] if ground is not None else ""
    me = _bus.name if _bus is not None else ""
    return max((c.written for c in _candidates() if c.agent != me and owner and c.owner == owner), default=0)


def _look(me: str, now: float) -> None:
    """Step 5: after a time away (a re-read of `PRESENCE`, the trust carrier's wait, or a gap between ticks longer
    than the beat by AWAY_SEC: a laptop asleep before the drop was noticed) another agent may have worn the crown
    meanwhile. The holder looks for its record (`_catch_up`): after a re-read once, unless a later record's writer
    is not known yet; after a gap alone up to LOOK_SEC; and never past LOOK_SEC. At a tick without an absence it
    remembers the newest record of a known writer, so a late one it already kept is never adopted later."""
    global _look_until, _look_gap, _known_at
    from . import lease  # here: lease imports roleholder

    reread = _reread() or _resync
    if reread or now - _held_tick > lease.heartbeat_sec() + AWAY_SEC:
        _restart_watch(now)
        _look_until, _look_gap = now + LOOK_SEC, not reread
    if now >= _look_until:
        if _look_until:
            _catch_up(me, now)  # the look's last chance, before its writers count as known: a tick came late
        _look_until, _known_at = 0.0, max(_known_at, _known_writers())
        return
    found = _catch_up(me, now)
    if found == "adopted" or (found == "none" and not _look_gap):
        _look_until = 0.0


def offer_login(agent: str) -> None:
    """A login record of `agent` came: while the holder looks and keeps a role record of that agent, whose writer
    may have been unknown until now, the roles' part runs early (lease.role_soon, RT-6.70 step 5)."""
    if agent in _records and looking(time.time()):
        from . import lease  # here: lease imports roleholder

        lease.role_soon()


def looking(now: float) -> bool:
    """Whether the holder still looks for a record written while it was away: it writes none of its own then."""
    return now < _look_until


def _catch_up(me: str, now: float) -> str:
    """Step 5: the newest record of another agent of the home's owner that the server wrote after the holder's own
    last record, after the one it adopted and after every one it already knew was written by a crown wearer
    meanwhile; the holder adopts it as at a handover instead of keeping its own older list. `adopted`, `unknown`
    (a later record whose writer's login record is not here yet) or `none`."""
    global _adopted_at
    ground = _ground()
    if ground is None or not ground[1]:
        return "none"
    after = max(written_of(me), _adopted_at, _known_at)
    later = [c for c in _candidates() if c.agent != me and c.written > after]
    got = roles.pick_record([c for c in later if c.owner == ground[1]], None, None, ground[1], int(now))
    if got is None:
        return "unknown" if any(c.owner is None for c in later) else "none"
    log.info("roles: %s wrote the role record after this holder's own while it was away: adopted (RT-6.70 "
             "step 5)", got.agent)
    _adopt(got.record)
    _adopted_at = written_of(got.agent)
    _drop_ended(_adopted_at, now)
    return "adopted"


async def hold(view: CrownView, now: float | None = None) -> None:
    """The holder's part of the tick (RT-6.70 steps 5, 8, 9, 10): on its first tick in a tenure it adopts the
    record that counts; then it tidies, records a crown wish it wears as `used`, and writes."""
    global _tenure, _adopted_at, _held_tick, _resync, _known_at, _reread_at
    now = time.time() if now is None else now
    if _tenure is None:
        place = _bus.claim_place(view.me) if _bus is not None else None
        if place is None or _ground() is None:
            return  # its claim not in view yet, or in doubt which records count: the next tick takes the tenure up
        got = picked(view.me, int(place), now)  # an error here takes no tenure up: no empty list is written
        _adopt(got.record if got is not None else None)
        _adopted_at = written_of(got.agent) if got is not None else 0
        _drop_ended(_adopted_at, now)
        _tenure, _known_at, _reread_at = int(place), _known_writers(), _reread_mark()
        _restart_watch(now)
    else:
        _look(view.me, now)
    _held_tick, _resync = now, False
    _note_valid(now)
    _reviewers[:] = [_echoed(r, now) for r in _reviewers]
    foreign = _foreign()
    _tidy(view.me, await _reviewers_state(), now, foreign)
    if foreign:
        _decline_foreign(now)
    else:
        _worn_by_me(view.me, now)
        _tell_wishes(view.me, now)
    if not looking(now):
        await _write(now)  # one not written is tried at the next tick


def holding() -> bool:
    return _tenure is not None


def reviewers() -> tuple[Reviewer, ...]:
    """The holder's reviewers as it keeps them now (empty when it does not hold)."""
    return tuple(_reviewers)


def outcomes() -> tuple[Outcome, ...]:
    return tuple(h.outcome for h in _outcomes)


# --- what the coordinator tool will call (steps 4 and 9) ---------------------------------------------------

def _holder_refusal() -> str:
    """Why this session may not act as the holder at the moment of the call, '' when it may (step 4): a tenure,
    and the crown read now from the same source as the tick (lease.nats_state, lease.role_tick) sure and held,
    so a call in doubt or after the crown went away, before the next tick ends the tenure, records nothing.
    Doubt ends no tenure: after a short disturbance the holder goes on without adopting anew."""
    from . import lease

    if _tenure is None or _bus is None:
        return "not the crown holder"
    state = lease.nats_state()
    if state.kind != "ok" or state.view is None:
        return "the crown cannot be read now: nothing recorded, ask again later"
    return "" if state.view.held else "not the crown holder"


def _refusal_now(now: float) -> str:
    """`_holder_refusal`, or AWAY_LOOK while the holder looks for a record written while it was away (`_look`)."""
    return _holder_refusal() or (AWAY_LOOK if looking(now) else "")


def _assign_refusal(agent: str, state: str, now: float) -> str:
    """Why `assign` may not give `agent` the state, '' when it may."""
    from . import pattern

    if why := _refusal_now(now):
        return why
    ground = _ground()
    if ground is None or _bus is None:
        return "not the crown holder"
    if _foreign():
        return FOREIGN
    if state == "on" and pattern.reviewers_state(now) != pattern.DESIGNATED:
        return "the home has no designated reviewers now, or it is not sure"
    listed = state == "end" and any(r.agent == agent for r in _reviewers)   # an own entry ends, its agent gone too
    if agent == _bus.name or not ground[1] or (_owner_of(agent) != ground[1] and not listed):
        return "only another agent of the home's owner can review"
    return _count_refusal(agent, now) if state == "on" else ""


def _count_refusal(agent: str, now: float) -> str:
    """The bounds of an `on` (step 5): not against the owner's valid `want: end`, at most AUTO_REVIEWERS `active`
    ones by the holder's own choice (an `ending` one, which stays up to 8 h, does not block a new one), MAX_REVIEWERS
    entries in all, `ending` ones included (that bounds the record). Only an entry already `active` passes at once;
    an `ending` one turned `on` again counts against the three like a new one, but keeps its place among the eight."""
    wish = _wish_for(agent, "reviewer", now)
    if wish is not None and wish.wish.want == "end":
        return "the owner wished this agent's review to end"
    entry = next((r for r in _reviewers if r.agent == agent), None)
    if entry is not None and entry.state == "active":
        return ""
    if entry is None and len(_reviewers) >= roles.MAX_REVIEWERS and (wish is None or _oldest_gone() is None):
        return f"already {roles.MAX_REVIEWERS} reviewers"
    if wish is None and _own_choice(now) >= roles.AUTO_REVIEWERS:
        return f"already {roles.AUTO_REVIEWERS} reviewers by the coordinator's own choice"
    return ""


def _oldest_gone() -> Reviewer | None:
    """The oldest entry (by `since`) whose agent has no valid login record: it makes room for an owner's wish."""
    return min((r for r in _reviewers if _gone(r)), key=lambda r: (r.since, r.agent), default=None)


def _own_choice(now: float) -> int:
    """The `active` reviewers without a valid `want: on` of the owner for them; an `ending` one counts no more."""
    wished = {h.agent for h in wishes(now) if h.wish.role == "reviewer" and h.wish.want == "on"}
    return sum(1 for r in _reviewers if r.agent not in wished and r.state == "active" and not _gone(r))


def assign(agent: str, state: str, now: float | None = None) -> str:
    """The holder gives `agent` the reviewer's role (`on`: active) or ends it (`end`: ending, until 8 h on);
    a valid wish it matches gets the outcome `done`, an `end` for an agent without an entry too. '' when done,
    else why not. The record is written at the next `flush` or tick. Either state is the holder's own word: an
    echo of the reviewer's host no longer ends the agent's entry (`_echoed`)."""
    now = time.time() if now is None else now
    why = _assign_refusal(agent, state, now)
    if why:
        return why
    _adopted.difference_update({p for p in _adopted if p[0] == agent})
    _place(agent, state, now)
    wish = _wish_for(agent, "reviewer", now)
    if wish is not None and wish.wish.want == state:
        _record_outcome(Outcome(agent, "reviewer", wish.wish.iat, "done"), wish.wish.until)
    return ""


def _place(agent: str, state: str, now: float) -> None:
    """`assign`'s change of the list: `on` makes the entry `active` with a new `since`, `end` turns it `ending`."""
    rest = [r for r in _reviewers if r.agent != agent]
    old = next((r for r in _reviewers if r.agent == agent), None)
    gone = _oldest_gone() if state == "on" and old is None and len(rest) >= roles.MAX_REVIEWERS else None
    if gone is not None:
        rest.remove(gone)  # `_count_refusal` let an owner's wish through: the oldest gone entry makes room
    if state == "on":
        # always a new since, so a reviewer's host that ended the old entry itself takes it up again (step 5)
        since = int(now) if old is None else max(int(now), old.since + 1)
        _valid_at[agent] = now  # its login record is valid at the assignment (`_assign_refusal`)
        _reviewers[:] = [*rest, Reviewer(agent, since, "active")]
    elif old is not None:
        _reviewers[:] = [*rest, _ending(old, now)]


def decline(agent: str, role: str, why: str, now: float | None = None) -> str:
    """The holder declines the owner's valid wish for `agent` and `role` with its reason: '' when recorded."""
    now = time.time() if now is None else now
    if refused := _refusal_now(now):
        return refused
    wish = _wish_for(agent, role, now)
    if wish is None:
        return "no valid wish of the owner for it"
    bad = roles.decode_role_record(roles.encode_role_record([], [Outcome(agent, role, wish.wish.iat, "declined",
                                                                          why)]), int(now), int(now))
    if isinstance(bad, roles.Refused):
        return f"the reason cannot be recorded ({bad.reason})"
    _record_outcome(Outcome(agent, role, wish.wish.iat, "declined", why), wish.wish.until)
    return ""


def decline_open(agent: str, why: str, now: float | None = None) -> str:
    """`coordinator("decline", agent=…, why=…)` (step 4): the owner's valid wishes for `agent` the holder has not
    answered yet, crown and reviewer alike, declined with its reason. '' when recorded, else why not."""
    now = time.time() if now is None else now
    if refused := _holder_refusal():
        return refused
    pending = [h for h in wishes(now) if h.agent == agent and not _has_outcome(h, roles.OUTCOMES)]
    if not pending:
        return "no open wish of the owner for it"
    for held in pending:
        if bad := decline(agent, held.wish.role, why, now):
            return bad
    return ""


async def flush(now: float | None = None) -> str:
    """Writes the holder's record now when it changed (after `assign` or `decline`), only while it holds the crown
    at this moment (`_holder_refusal`): '' when the record as it stands is on the bus, else why not (the change
    is held in memory)."""
    if why := _holder_refusal():
        return why
    now = time.time() if now is None else now
    return LOOKING if looking(now) else await _write(now)


# --- the crown wish on every host (step 10) ----------------------------------------------------------------

def _settled(held: HeldWish, now: float) -> bool:
    """The wish moves nothing more: worn since (this process saw it), or a record lists it used or declined
    (by `iat` equality), the holder's own outcomes included."""
    if held.key in _worn or _has_outcome(held, ("used", "declined")):
        return True
    got = picked(None, None, now)
    return got is not None and any(
        o.agent == held.agent and o.role == "crown" and o.iat == held.wish.iat and o.outcome in ("used", "declined")
        for o in got.record.wishes)


def _remember(store: dict[tuple[str, int], str] | set[tuple[str, int]]) -> None:
    while len(store) > SEEN_MAX:
        oldest = min(store, key=lambda k: k[1])
        if isinstance(store, dict):
            del store[oldest]
        else:
            store.discard(oldest)


def _note_worn(view: CrownView, crown: Sequence[HeldWish]) -> None:
    for held in crown:
        if view.holder == held.agent and view.awaited != held.agent:
            _worn.add(held.key)
            _remember(_worn)


def step_aside_for(view: CrownView, asleep: frozenset[str], now: float | None = None) -> HeldWish | None:
    """The crown wish this host steps aside for now, None for none (step 10): a valid `on` wish not settled, its
    agent standing and awake behind this host's claim, the holder of the wish's first tick gone (a holder still
    standing decides itself), and not stepped aside for it yet. Records what the tick saw."""
    now = time.time() if now is None else now
    crown = [h for h in wishes(now) if h.wish.role == "crown" and h.wish.want == "on"]
    _note_worn(view, crown)
    for held in crown:
        first = _first_holder.setdefault(held.key, view.holder)
        _remember(_first_holder)
        if _due(view, held, first, asleep, now):
            return held
    return None


def _due(view: CrownView, held: HeldWish, first: str, asleep: frozenset[str], now: float) -> bool:
    order, me, wished = view.candidates, view.me, held.agent
    if held.key in _stepped or wished == me or wished in asleep or me not in order or wished not in order:
        return False
    if order.index(me) > order.index(wished) or (first and first in order):
        return False
    return not _settled(held, now)


def stepped(held: HeldWish) -> None:
    """This host's claim moved behind for the wish: once per wish."""
    _stepped.add(held.key)
    _remember(_stepped)


async def tick(view: CrownView | None, crownless: bool, step_aside: Callable[[str], Any],
               asleep: frozenset[str] = frozenset(), now: float | None = None, *, waits: bool = False) -> None:
    """After each crown tick (RT-6.70): during the trust carrier's bounded wait (`waits`) nothing, and the tenure
    stays (doubt ends no tenure, step 4); no crown wish acts and nobody holds a role record while no crown
    counts (`crownless`: `ad-hoc`); otherwise the crown wish's step aside and, wearing the crown, the holder's
    part. `step_aside(agent)` claims again behind the wished agent and returns True once out."""
    global _resync
    now = time.time() if now is None else now
    if waits:
        _resync = _tenure is not None   # after the wait the holder looks for a record written while it was away
        return
    if view is None or crownless:
        _end_tenure()
        return
    held = step_aside_for(view, asleep, now)
    if held is not None and await step_aside(held.agent):
        stepped(held)
        log.info("crown: stepped aside for the owner's crown wish for %s (RT-6.70 step 10)", held.agent)
        return
    if view.held:
        await hold(view, now)
    else:
        _end_tenure()


def info() -> Mapping[str, Any]:
    """What the holder keeps, for debugging and later for bus_info."""
    return {"holding": holding(), "reviewers": [r.to_json() for r in _reviewers],
            "wishes": [h.outcome.to_json() for h in _outcomes]}
