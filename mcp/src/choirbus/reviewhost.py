"""Steering roles at the reviewer's host (RT-6.70 steps 5 to 9, #1643, ADR-026's amendment of 2026-12-30): whether
this agent reviews now, as its presence echoes it in the key `review` (`stated`).

At each crown tick (`tick`, after the holder's part, lease.role_tick):
- Nothing while this host is in doubt: no own login record (`role_ground`), the trust carrier's bounded wait, the
  crown not read; the state stays as it is, only an `ending` role still ends at its `until` (step 6).
- No role while this agent's own owner is not the home's owner (step 9), nor while it wears the crown (step 9: a
  reviewer that holds the crown leaves the list).
- With a coordinator (`ad-hoc` does not count): the role record that counts (`roleholder.picked`, the one rule
  `roles.pick_record` shares with the console) lists this agent `active`, or `ending` until its `until`; an
  entry removed or lapsed ends the echo. On a sure "no designated reviewers" (`pattern.reviewers_state`) an
  `active` role turns `ending`, ENDING_SEC on (step 8); in doubt nothing turns. When nobody has held the crown
  for HOUR_SEC while `coordinator` surely counts (`pattern.coordinator_sure`), the role turns `ending` with
  `until` ENDING_SEC after that moment (step 5). In doubt the hour neither starts nor runs out; "No
  coordinator" or this agent's own crown drop it; it never counts from before the server time of the record
  that counts (someone held then: a restart after hours does not end the role at once). An entry this host
  ended itself (by that hour, the switch or its `until`) stays ended for the same `since`, whatever an older
  record still says, also across ticks that find no record; only a new assignment (a new `since`, which
  `roleholder.assign` sets at each `on`) starts a role again.
- Without a coordinator (`ad-hoc` counts, `pattern.no_crown`) and on a sure `designated` (step 7): the owner's
  valid wish for this agent takes effect at once, without any holder, once per wish (by its `iat` and `want`): `on`
  makes the role `active`, `end` turns it `ending` when it is later than the running role's start (also one the
  role record lists `done`: only an `on` the coordinator carried out acts no second time). The wishes are the holder's reader's (`roleholder.wishes`: the
  home owner's own, for the owner's own agents, `now < until`; an `end` also after it, while it is newer than the
  running role). The role outlasts its wish: it ends only by the
  owner's `want: end` or the switch, and the one-hour rule does not apply. When the home gets a coordinator
  again, a role taken from a wish that the role record does not list turns `ending`, ENDING_SEC on: the review
  in hand is finished, and the holder may assign it anew; a listed role the owner wished as well counts as
  taken from the wish. While the pattern is in doubt, a role taken from a wish stays as it is. The owner's last
  word without a coordinator holds across the switch back: a role ended then (by the wish, the switch or its
  `until`) cuts the record entry read last (`listed`), so an old record does not bring it back, and an `on` wish
  clears that cut.

The state is kept in the state folder (`review-<NATS name>.env`), so a restart keeps the hour without a holder,
an `ending` role's `until`, the role taken from a wish and the wish it was taken from. A change of the echo's
state (none, `active`, `ending`) tells the agent, the wake event `role` (rolewake.role: `active`, `ending` with its
`until`, `ended`); a new `since` of a role that stays `active` tells nothing, nor does a restart that keeps it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from . import roleholder, roles, rolewake, session_file

if TYPE_CHECKING:
    from .lease import CrownView
    from .natsbus import Attestation

log = logging.getLogger(__name__)

HOUR_SEC = 3600  # nobody held the crown this long: the role turns `ending` (step 5)
ENDING_SEC = roles.ENDING_MAX_SEC  # the usual hard end of an `ending` role: 8 h

ADHOC, COORDINATOR, DOUBT = "ad-hoc", "coordinator", "doubt"


class Bus(Protocol):
    """What the reviewer's host needs of the NATS bus (natsbus.NatsBus)."""

    @property
    def name(self) -> str: ...

    def attestation_of(self, agent: str) -> Attestation | None: ...

    def role_ground(self) -> tuple[str, str] | None: ...

    def claim_place(self, agent: str) -> float | None: ...

    def server_clock(self) -> float:
        """The server's time now, 0.0 when not known (natsbus.NatsBus.server_clock)."""
        ...

    def presence_soon(self) -> None: ...


@dataclass(frozen=True)
class Kept:
    """What this host keeps of its role. `state` "" (none), "active" or "ending"; `since`: the role record
    entry's `since`, or the moment a wish took effect (`by_wish`); `until`: an `ending` role's end; `cut` and
    `cut_until`: the record entry (by its `since`) this host ended itself, and when it ends at the latest;
    `wish_iat` and `wish_want`: the last owner's wish acted on without a coordinator (its `want` too, so an `on` and
    an `end` in the same second differ; "" in an older file, which compares the `iat` alone); `no_holder`: since when this host saw no
    crown holder in a home with a coordinator, 0 while one holds; `listed`: the `since` of the record entry this
    host read last, which a role ended without a coordinator cuts (0 in an older file)."""
    home: str = ""
    state: str = ""
    since: int = 0
    until: int = 0
    by_wish: bool = False
    cut: int = 0
    cut_until: int = 0
    wish_iat: int = 0
    wish_want: str = ""
    no_holder: int = 0
    listed: int = 0


_bus: Bus | None = None
_kept: Kept | None = None
_told: str | None = None  # the echo's state the agent knows ("" none), None before the first store


def bind(bus: Bus | None) -> None:
    global _bus
    _bus = bus


def reset() -> None:
    """Forget what is held in memory (tests; the state file stays, as across a restart)."""
    global _bus, _kept, _told
    _bus, _kept, _told = None, None, None


# --- the state file ----------------------------------------------------------------------------------------

def _path() -> Path | None:
    name = _bus.name if _bus is not None else ""
    return session_file.state_dir() / f"review-{name}.env" if session_file.key_ok(name) else None


def _load(home: str) -> Kept:
    global _kept
    if _kept is None or _kept.home != home:
        _kept = _read(_path(), home)
    return _kept


def _read(path: Path | None, home: str) -> Kept:
    values: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines() if path is not None else ():
            key, sep, value = line.partition("=")
            if sep:
                values.setdefault(key, value)
    except (OSError, ValueError):  # unreadable or not UTF-8: as empty, the next store writes a good one
        values = {}
    if values.get("home") != home:
        return Kept(home=home)
    try:
        return Kept(**{f.name: _typed(f.name, values.get(f.name, "")) for f in fields(Kept)})
    except ValueError:
        return Kept(home=home)


def _typed(name: str, value: str) -> Any:
    if name == "home":
        return value
    if name == "state":
        return value if value in roles.STATES else ""
    if name == "by_wish":
        return value == "1"
    if name == "wish_want":
        return value if value in roles.WANTS else ""
    return int(value or 0)


def _tell(before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
    """The wake event `role` on a change of the echo's state only (step 6)."""
    global _told
    if _told is None:
        _told = before["state"] if before else ""
    state = after["state"] if after else ""
    if state != _told:
        _told = state
        rolewake.role(state or "ended", after.get("until") if after else None)


def _store(new: Kept, now: float | None = None) -> None:
    global _kept
    now = time.time() if now is None else now
    before = _stated(_kept, now) if _kept is not None else None
    _tell(before, _stated(new, now))
    if new == _kept:
        return
    _kept = new
    path = _path()
    if path is not None:
        text = "".join(f"{k}={int(v) if isinstance(v, bool) else v}\n" for k, v in asdict(new).items())
        try:
            session_file.write_private(path, text)
        except OSError as exc:
            log.info("roles: the reviewer's state not kept (%s)", type(exc).__name__)
    if _bus is not None and _stated(new, now) != before:
        _bus.presence_soon()  # the echo changed: the next presence states it now


# --- what the presence states ------------------------------------------------------------------------------

def _stated(kept: Kept | None, now: float) -> dict[str, Any] | None:
    if kept is None or not kept.state or (kept.state == "ending" and now >= kept.until):
        return None
    return roles.Review(kept.state, kept.until if kept.state == "ending" else None).to_json()


def stated(now: float | None = None) -> dict[str, Any] | None:
    """The presence key `review` (RT-6.70 step 6): `{"state": "active"}`, `{"state": "ending", "until": …}`, or
    None for no role. An `ending` role ends at its `until` whatever else is known (no tick needed)."""
    return _stated(_kept, time.time() if now is None else now)


# --- the tick ----------------------------------------------------------------------------------------------

def _own_owner() -> str:
    att = _bus.attestation_of(_bus.name) if _bus is not None else None
    return att.owner_anchor if att is not None else ""


def _ending(k: Kept, now: float) -> Kept:
    """An `active` role turns `ending`, ENDING_SEC on; an `ending` one keeps its `until`."""
    if k.state != "active":
        return k
    return replace(k, state="ending", until=_ends_at(now))


def _ends_at(now: float) -> int:
    """ENDING_SEC on, by the server's time now where this host's clock runs ahead: readers hold it to 8 h (step 5)."""
    return roles.server_based(now, _bus.server_clock() if _bus is not None else 0.0) + ENDING_SEC


def _held_down(k: Kept) -> Kept:
    """An `ending` until and a cut's end stamped while the server's time was not known, lowered once it is
    (`roles.held_down`), never raised; the state file and the echo follow (step 5)."""
    clock = _bus.server_clock() if _bus is not None else 0.0
    until = roles.held_down(k.until, clock) if k.state == "ending" else k.until
    return replace(k, until=until, cut_until=roles.held_down(k.cut_until, clock))


def _lapse(k: Kept, now: float) -> Kept:
    """At an `ending` role's `until` the role ends (step 6); a record entry stays cut, so it does not come back."""
    if k.state != "ending" or now < k.until:
        return k
    cut = (k.cut, k.cut_until) if k.by_wish else (k.since, k.until)
    return replace(k, state="", until=0, by_wish=False, cut=cut[0], cut_until=cut[1])


def _ended_here(k: Kept, now: float) -> Kept:
    """Without a coordinator, by the owner's `want: end` or the switch: the role turns `ending`, and the record
    entry read last is cut with it, so an old record that still lists it does not bring it back (step 7)."""
    new = _ending(k, now)
    if new is k or not k.listed:
        return new
    return replace(new, cut=k.listed, cut_until=new.until)


def _new_wish(k: Kept, designated: bool, started: int | None, now: float) -> roleholder.HeldWish | None:
    """The owner's valid wish for this agent on a sure `designated` (`roleholder.own_wish`), None for none or one
    already acted on (by its `iat` and `want`; an older file's empty `want` compares the `iat` alone)."""
    held = roleholder.own_wish(_bus.name, now, started) if _bus is not None and designated else None
    if held is None or (held.wish.iat == k.wish_iat and k.wish_want in ("", held.wish.want)):
        return None
    return held


def by_wish(k: Kept, reviewers: str | None, now: float) -> Kept:
    """Without a coordinator (step 7): the owner's valid wish for this agent, once per wish, on a sure
    `designated`; a sure `none` turns the role `ending` (step 8); in doubt nothing changes. The owner's last word
    holds both ways: an end cuts the entry read last, an `on` clears that cut. An `end` acts after its `until`
    too, while it is newer than the running role (`roleholder.own_wish`)."""
    from . import pattern

    if reviewers == pattern.NO_REVIEWERS:
        return _ended_here(k, now)
    started = (k.wish_iat if k.by_wish else k.since) if k.state else None  # a late `end` only for a newer one
    held = _new_wish(k, reviewers == pattern.DESIGNATED, started, now)
    if held is None:
        return k
    newer = started is not None and (held.wish.iat > started or (k.by_wish and held.wish.iat == started))
    k = replace(k, wish_iat=held.wish.iat, wish_want=held.wish.want)
    if held.wish.want == "end":
        # newer than the running role (an `end` in the second of the `on` it follows counts): it ends it, also one
        # the coordinator carried out while this host was away; an older end never cuts a newer assignment
        return _ended_here(k, now) if newer else k
    if roleholder.carried_out(held, now):
        return k  # the coordinator carried the `on` out: it acts no second time
    k = replace(k, cut=0, cut_until=0)
    if k.state == "active":
        return replace(k, by_wish=True)  # a listed role wished as well: a coordinator back ends it softly
    return replace(k, state="active", since=int(now), until=0, by_wish=True)


def _seen(before: Kept, new: Kept, now: float) -> Kept:
    """A role that ends here (its `until`, the record dropping its entry) marks the owner's newest valid wish
    for this agent as acted on, so a wish the coordinator carried out and ended is not taken again (step 7);
    only one from before the role's start: a wish made while it ran or was `ending` is the owner's new word. Not
    called when the role ends because this agent wears the crown (step 9): that is no word of the owner's."""
    if not before.state or new.state or _bus is None:
        return new
    held = roleholder.own_wish(_bus.name, now)
    if held is None or held.wish.iat > max(before.since, before.wish_iat):
        return new
    return replace(new, wish_iat=held.wish.iat, wish_want=held.wish.want)


def _entry(view: CrownView, now: float) -> tuple[roles.Reviewer | None, int]:
    """This agent's entry in the role record that counts (step 5), None when it lists none, and the server's time
    of that record, 0 without one."""
    holder = view.holder or None
    place = _bus.claim_place(holder) if _bus is not None and holder else None
    got = roleholder.picked(holder, int(place) if place is not None else None, now)
    if got is None:
        return None, 0
    me = _bus.name if _bus is not None else ""
    return next((r for r in got.record.reviewers if r.agent == me), None), roleholder.written_of(got.agent)


def by_record(k: Kept, view: CrownView, reviewers: str | None, sure: bool, now: float) -> Kept:
    """With a coordinator (steps 5 and 8): the role record that counts, the hour without a holder, the switch."""
    from . import pattern

    if view.holder:
        k = replace(k, no_holder=0)
    elif sure and not k.no_holder:
        k = replace(k, no_holder=int(now))
    entry, written = _entry(view, now)
    if k.no_holder and written > k.no_holder:
        k = replace(k, no_holder=written)  # someone held when that record was written: the hour starts no earlier
    if entry is None:  # the cut stays: only an entry with another `since` clears it (_listed)
        return _ending(k, now) if k.by_wish else replace(k, state="", until=0)
    if k.by_wish and entry.since <= max(k.since, k.listed):
        # a role taken from a wish, listed or not, ends softly when a coordinator is back (step 7); an entry
        # younger than the wish is the holder's new assignment and counts as it is
        k = replace(k, cut=entry.since, cut_until=_ends_at(now))
    return _listed(k, entry, reviewers == pattern.NO_REVIEWERS, sure, now)


def _listed(k: Kept, entry: roles.Reviewer, none: bool, sure: bool, now: float) -> Kept:
    """The record's entry for this agent, cut by this host: by the switch's sure `none` (step 8), by the hour
    without a holder (step 5; it runs out only while `coordinator` surely counts), or by an earlier cut of the
    same entry, which stays."""
    k = replace(k, by_wish=False, since=entry.since, listed=entry.since, state=entry.state, until=entry.until or 0)
    if k.cut != entry.since:
        k = replace(k, cut=0, cut_until=0)
    if not k.cut and none and entry.state == "active":
        k = replace(k, cut=entry.since, cut_until=_ends_at(now))
    if not k.cut and sure and k.no_holder and now - k.no_holder >= HOUR_SEC:
        k = replace(k, cut=entry.since, cut_until=min(k.no_holder + HOUR_SEC + ENDING_SEC, _ends_at(now)))
    if k.cut:
        k = replace(k, state="ending", until=min(k.until or k.cut_until, k.cut_until))
    return k


async def _mode() -> tuple[str, str | None]:
    """(ADHOC, COORDINATOR when it surely counts, DOUBT otherwise; pattern.reviewers_state), in a thread."""
    from . import pattern

    def read() -> tuple[str, str | None]:
        mode = ADHOC if pattern.no_crown() else COORDINATOR if pattern.coordinator_sure() else DOUBT
        return mode, pattern.reviewers_state()

    try:
        return await asyncio.to_thread(read)
    except Exception as exc:  # noqa: BLE001 — in doubt: nothing changes
        log.info("roles: the home's pattern not read (%s): in doubt", type(exc).__name__)
        return DOUBT, None


async def tick(view: CrownView | None, crownless: bool, now: float | None = None) -> None:
    """After each crown tick (RT-6.70): this host's review role and its echo; never raises."""
    now = time.time() if now is None else now
    try:
        ground = _bus.role_ground() if _bus is not None else None
        if ground is None:
            if _kept is not None:
                _store(_lapse(_kept, now), now)
            return
        home, owner = ground
        k = _load(home)
        wears = view is not None and view.held  # step 9; while it wears the crown, someone holds (step 5)
        if not owner or _own_owner() != owner or wears:
            new = replace(k, state="", until=0, by_wish=False, no_holder=0 if wears else k.no_holder)
        else:
            new = await _role(k, view, crownless, now)
        new = _held_down(_lapse(new, now))
        _store(new if wears else _seen(k, new, now), now)  # a role ended by its own crown marks no wish
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the next tick tries again
        log.info("roles: the reviewer's part skipped (%s)", type(exc).__name__)


async def _role(k: Kept, view: CrownView | None, crownless: bool, now: float) -> Kept:
    mode, reviewers = await _mode()
    if mode == ADHOC:
        return by_wish(replace(k, no_holder=0), reviewers, now)  # no crown: no hour without a holder (step 7)
    if view is None or crownless or (mode == DOUBT and k.by_wish):
        return k  # the bounded wait, the crown not read, or a role from a wish while the pattern is in doubt
    return by_record(k, view, reviewers, mode == COORDINATOR, now)


def info() -> dict[str, Any]:
    """What the reviewer's host keeps, for debugging and later for bus_info."""
    return {"review": stated(), **({} if _kept is None else {"since": _kept.since, "by_wish": _kept.by_wish,
                                                             "no_holder": _kept.no_holder})}
