"""The steering roles as a card shows them (RT-6.70, #1643): what the console read of the owners'
wishes, the crown holders' role records and the reviewers' presence key ``review``, and the mark
each role symbol gets. Pure: the fleet feeds it deliveries and asks it for one agent's marks.

A mark is ``None`` for a plain "off", else ``{"state", "until"?, "why"?, "note"?}``: ``state`` off,
wanted, active or ending; ``until`` in ms; ``why`` a word the app puts into the tooltip
(``declined``, ``expired``, ``lapsed``, ``no_holder``, ``agent_gone``, ``agent_idle``, ``old_host``, ``holder_old``,
``no_coordinator`` on a crown that ends in a home without one),
``note`` the holder's own reason for a decline; with ``holder_old`` also ``holder``, the crown holder's shown name,
and ``needs``, the release it must run first. The values are read by ``choirbus.roles``."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypeVar

from choirbus import roles

log = logging.getLogger(__name__)

# The first release whose hosts state ``review`` (RT-6.70 step 6).
ROLES_RELEASE = (0, 134, 0)
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
# How long PRESENCE keeps a message; a role record older than that counts for no reader (roles.pick_record).
KEPT_SEC = roles.RECORD_KEPT_SEC

Mark = dict[str, Any]
K = TypeVar("K")


# ROLES_RELEASE as a card says it ("must be updated to 0.134.0 first").
NEEDS = ".".join(str(n) for n in ROLES_RELEASE)


def old_host(version: str) -> bool:
    """Whether a release an agent states is before ROLES_RELEASE; none stated is older still."""
    m = _VERSION.match(version)
    return m is None or tuple(int(n) for n in m.groups()) < ROLES_RELEASE


def surely_old(version: str) -> bool:
    """Whether a stated release is before ROLES_RELEASE for sure: none stated, or anything but three numbers, is not
    known and so not old. For what a card says of another agent, the crown holder: never "too old" of a host that
    did not say so (`old_host` judges the agent's own host, which without a word states no `review` either)."""
    m = _VERSION.fullmatch(version)
    return m is not None and tuple(int(n) for n in m.groups()) < ROLES_RELEASE


@dataclass
class RoleBook:
    """What came over PRESENCE about roles, the newest per subject."""

    # (home, agent, role, the subject's anchor token) -> ((server time, stream seq), the wish)
    _wishes: dict[tuple[str, str, str, str], tuple[tuple[float, int], roles.Wish]] = field(default_factory=dict)
    # home -> writer -> ((server time, stream seq), the record as it came)
    _records: dict[str, dict[str, tuple[tuple[float, int], bytes]]] = field(default_factory=dict)
    # agent -> (server time of its presence, the ``review`` key as parsed)
    _reviews: dict[str, tuple[float, object]] = field(default_factory=dict)

    # agent -> what its presence states of "Designated Reviewers" (RT-6.70 step 8); none stated: no entry
    _designated: dict[str, bool] = field(default_factory=dict)

    # agent -> (role, wish iat) a record stated as carried out, kept after the record drops it -> when seen
    _answered: dict[str, dict[tuple[str, int], float]] = field(default_factory=dict)
    # agent -> role -> the last server time the console saw it held
    _held: dict[str, dict[str, float]] = field(default_factory=dict)
    # home -> role -> (first, last) server time the home's switch was seen off for it in its latest off period
    # (no coordinator, no reviewers): the last lapses a wish from before it, the first is the card's "at"
    _switched: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)
    # (home, role) the previous `switched` saw off: a sighting that continues one keeps its first time
    _off_seen: set[tuple[str, str]] = field(default_factory=set)

    def switched(self, ad_hoc: set[str], off: set[str], now: float) -> None:
        """The homes seen without a coordinator and without designated reviewers now: an open `on` wish from
        before lapses (RT-6.70 step 8)."""
        seen = {(home, role) for homes, role in ((ad_hoc, "crown"), (off, "reviewer")) for home in homes}
        for home, role in seen:
            by_role = self._switched.setdefault(home, {})
            first = by_role[role][0] if (home, role) in self._off_seen and role in by_role else now
            by_role[role] = (first, now)
        self._off_seen = seen

    def switched_at(self, home: str) -> dict[str, tuple[float, float]]:
        return dict(self._switched.get(home, {}))

    def held(self, agent: str, role: str, at: float) -> None:
        roles_held = self._held.setdefault(agent, {})
        roles_held[role] = max(at, roles_held.get(role, 0.0))

    def history(self, agent: str) -> tuple[dict[str, float], set[tuple[str, int]]]:
        """When `agent` was last seen with each role, and its wishes carried out (role, iat)."""
        return dict(self._held.get(agent, {})), set(self._answered.get(agent, {}))

    def prune(self, now: float) -> None:
        """Drop what is older than any wish it could still speak of."""
        _drop_old(self._held, now)
        _drop_old(self._answered, now)

    def forget(self, agent: str) -> None:
        self._designated.pop(agent, None)
        self._reviews.pop(agent, None)
        self._held.pop(agent, None)
        self._answered.pop(agent, None)

    def designated(self, agent: str) -> bool | None:
        return self._designated.get(agent)

    def clear(self) -> None:
        """The consumer was made anew: what it no longer covers must not linger."""
        self._wishes.clear()
        self._records.clear()
        self._answered.clear()
        self._held.clear()

    def on_wish(self, home: str, agent: str, role: str, anchor: str, data: bytes,
                at: tuple[float, int]) -> bool:
        """A wish, judged as of its publish (a lapsed one is kept, so its symbol can say so)."""
        key = (home, agent, role, anchor)
        held = self._wishes.get(key)
        if held is not None and at <= held[0]:
            return False
        wish = roles.decode_wish(data, role, int(at[0]))
        if isinstance(wish, roles.Refused):
            return False
        self._wishes[key] = (at, wish)
        return True

    def on_record(self, home: str, writer: str, data: bytes, at: tuple[float, int]) -> bool:
        held = self._records.get(home, {}).get(writer)
        if held is not None and at <= held[0]:
            return False
        self._records.setdefault(home, {})[writer] = (at, data)
        return True

    def _noted(self, record: roles.RoleRecord, at: float) -> None:
        """What the record that counts says was held and carried out, at its server time `at`: only that record,
        never the record of a writer that does not count (`record`)."""
        for entry in (r for r in record.reviewers if r.state == "active"):   # one ending was not newly held
            self.held(entry.agent, "reviewer", at)
        for out in record.wishes:
            if out.outcome != "declined":
                self._answered.setdefault(out.agent, {})[(out.role, out.iat)] = at

    def on_presence(self, agent: str, data: bytes, written: float) -> None:
        try:
            obj = json.loads(data)
        except ValueError:
            obj = None
        body = obj if isinstance(obj, dict) else {}
        stated = body.get("reviewers")               # absent or another value: unknown, never No
        if stated in ("designated", "none"):
            self._designated[agent] = stated == "designated"
        else:
            self._designated.pop(agent, None)
        value = body.get("review")
        if value is None:
            self._reviews.pop(agent, None)
        else:
            self._reviews[agent] = (written, value)
            if isinstance(value, dict) and value.get("state") == "active":
                self.held(agent, "reviewer", written)

    def wish(self, home: str, agent: str, role: str, anchor: str, now: float) -> roles.Wish | None:
        held = self._wishes.get((home, agent, role, anchor))
        return held[1] if held is not None and now - held[0][0] < KEPT_SEC else None

    def wish_written(self, home: str, agent: str, role: str, anchor: str) -> float:
        """The server's time of the wish message `wish` gives, 0.0 for none (RT-6.70 step 8)."""
        held = self._wishes.get((home, agent, role, anchor))
        return held[0][0] if held is not None else 0.0

    def review(self, agent: str, now: float) -> roles.Review | None:
        held = self._reviews.get(agent)
        if held is None:
            return None
        got = roles.decode_review(held[1], int(now), int(held[0]))
        return None if isinstance(got, roles.Refused) else got

    def record(self, home: str, holder: str, since: float, owner: str, writers: Mapping[str, str],
               now: float) -> roles.RoleRecord | None:
        """The record that counts, by the host's own rule (`roles.pick_record`); `writers` states each
        agent's attested owner in token form."""
        rows = [roles.RoleCandidate(w, data, int(at[0]), writers.get(w))
                for w, (at, data) in self._records.get(home, {}).items()]
        picked = roles.pick_record(rows, holder or None, int(since) if holder else None, owner, int(now))
        if picked is None:
            return None
        self._noted(picked.record, self._records[home][picked.agent][0][0])
        return picked.record


def _drop_old(by_agent: dict[str, dict[K, float]], now: float) -> None:
    for agent, seen in list(by_agent.items()):
        for key in [k for k, at in seen.items() if now - at >= KEPT_SEC]:
            del seen[key]
        if not seen:
            del by_agent[agent]


def _decoded(row: tuple[tuple[float, int], bytes], now: float) -> roles.RoleRecord | None:
    """A kept record, its terms judged from the server's time of its message."""
    try:
        got = roles.decode_role_record(row[1], int(now), int(row[0][0]))
    except Exception as exc:  # noqa: BLE001 — an unreadable role record counts as none
        log.warning("roles: a role record not read (%s): counts as none", type(exc).__name__)
        return None
    return None if isinstance(got, roles.Refused) else got


@dataclass(frozen=True)
class Facts:
    """One agent of a home, for its marks."""
    agent: str
    now: float
    state: str                       # the card's state word
    old: bool                        # its host is before ROLES_RELEASE
    ad_hoc: bool                     # the home has no coordinator
    held: bool                       # somebody wears the home's crown
    record: roles.RoleRecord | None  # the role record that counts
    reviewers_off: bool = False      # the home's hosts state "Designated Reviewers: No"
    held_at: dict[str, float] = field(default_factory=dict)        # RoleBook.history
    answered: set[tuple[str, int]] = field(default_factory=set)
    switched: dict[str, tuple[float, float]] = field(default_factory=dict)   # RoleBook.switched_at
    wished: dict[str, float] = field(default_factory=dict)         # role -> the wish message's server time
    # the shown name of the home's crown holder, another agent than this one, while its host is surely before
    # ROLES_RELEASE (`surely_old`) and so carries out no wish; "" otherwise, and in a home without a coordinator
    holder_old: str = ""


def _lapsed(f: Facts, role: str, wish: roles.Wish) -> bool:
    """An `on` wish written before the home's switch was last seen off for the role (RT-6.70 step 8), by server
    times only: the console's own of that sight against the wish message's, never the wish's `iat`."""
    written = f.wished.get(role, 0.0)
    return wish.want == "on" and 0.0 < written < f.switched.get(role, (0.0, 0.0))[1]


def _switched_off_at(f: Facts, role: str) -> float:
    """When the switch was first seen off after the wish: its off period's first sighting, or for a wish written
    within that period its last one."""
    first, last = f.switched.get(role, (0.0, 0.0))
    return first if f.wished.get(role, 0.0) < first else last


def _outcome(f: Facts, role: str, wish: roles.Wish) -> roles.Outcome | None:
    for out in f.record.wishes if f.record else ():
        if (out.agent, out.role, out.iat) == (f.agent, role, wish.iat):
            return out
    return None


def _mark(state: str, until: int | None = None, why: str = "", note: str = "", at: float | None = None) -> Mark:
    """A symbol's mark; times in ms: `until` its end, `at` when the switch was first seen off after the wish (`lapsed`)."""
    out: Mark = {"state": state}
    if until is not None:
        out["until"] = until * 1000
    if at:
        out["at"] = int(at * 1000)
    if why:
        out["why"] = why
    if note:
        out["note"] = note
    return out


def _waiting(f: Facts, until: int, why: str) -> Mark:
    """An open `on` wish: it waits for the crown holder, which assigns a reviewer and hands the crown over (RT-6.70
    steps 4 and 10). A holder whose host is too old reads no wish, so that is the reason unless the wished agent
    itself cannot take the role anyway (gone, its own host too old) or nobody holds the crown."""
    if f.holder_old and why in ("", "agent_idle"):
        return _mark("wanted", until, why="holder_old") | {"holder": f.holder_old, "needs": NEEDS}
    return _mark("wanted", until, why=why)


def _closed(f: Facts, role: str, wish: roles.Wish | None) -> Mark | None:
    """An off symbol's reason: the wish to get the role was declined or lapsed unanswered."""
    if wish is None or wish.want != "on":
        return None
    out = _outcome(f, role, wish)
    if out is not None:
        return _mark("off", why="declined", note=out.why or "") if out.outcome == "declined" else None
    if (role, wish.iat) in f.answered or f.held_at.get(role, 0.0) >= wish.iat:
        return None                                  # it was held: ending it is no missed wish
    if _lapsed(f, role, wish):
        return _mark("off", why="lapsed", at=_switched_off_at(f, role))
    return _mark("off", why="expired") if f.now >= wish.until else None


def _pending(f: Facts, role: str, wish: roles.Wish | None) -> str:
    """"on" or "end" while the wish waits for the holder, else ""."""
    if wish is None or f.now >= wish.until or _outcome(f, role, wish) is not None:
        return ""
    if _lapsed(f, role, wish):
        return ""                                    # the switch was off since: it takes no wish from before
    return wish.want


def _declined_end(f: Facts, role: str, wish: roles.Wish | None) -> Mark:
    """An active role, with why an owner's end did not end it: the holder declined, or nobody answered."""
    if wish is None or wish.want != "end":
        return _mark("active")
    out = _outcome(f, role, wish)
    if out is not None:
        return _mark("active", why="declined", note=out.why or "") if out.outcome == "declined" else _mark("active")
    lapsed = f.now >= wish.until and (role, wish.iat) not in f.answered
    return _mark("active", why="expired" if lapsed else "")


def crown_mark(f: Facts, wears: bool, wish: roles.Wish | None) -> Mark | None:
    """The crown symbol: without a coordinator it shows only while the crown is still worn."""
    pending = _pending(f, "crown", wish)
    if wears:
        until = wish.until if pending == "end" and wish is not None else None
        if f.ad_hoc:      # nobody takes the crown over: the card says so, in the list as on the button
            return _mark("ending", until, why="no_coordinator")
        return _mark("ending", until) if until is not None else _declined_end(f, "crown", wish)
    if f.ad_hoc:
        return None
    if pending == "on" and wish is not None:
        why = {"offline": "agent_gone", "idle": "agent_idle"}.get(f.state, "" if f.held else "no_holder")
        return _waiting(f, wish.until, why)
    return _closed(f, "crown", wish)


def _ending_until(f: Facts, review: roles.Review | None, entry: roles.Reviewer | None,
                  wish: roles.Wish | None) -> int | None:
    """Until when a reviewer's role ends: the host's or the holder's word, else an owner's end that waits."""
    if review is not None and review.state == "ending":
        return review.until
    if entry is not None and entry.state == "ending":
        return entry.until
    if wish is None or (entry is None and review is None):
        return None
    return wish.until if _pending(f, "reviewer", wish) == "end" else None


def _waits(f: Facts) -> str:
    """Why a wanted reviewer is not one yet."""
    if f.state == "offline":
        return "agent_gone"
    if f.old:
        return "old_host"
    if f.state == "idle":
        return "agent_idle"
    return "" if f.ad_hoc or f.held else "no_holder"


def reviewer_mark(f: Facts, review: roles.Review | None, wish: roles.Wish | None) -> Mark | None:
    """The reviewer symbol: lit only when the holder's record and the agent's host agree (without a
    coordinator there is no record, the host's word stands)."""
    entry = next((r for r in f.record.reviewers if r.agent == f.agent), None) if f.record else None
    if f.state == "offline":
        review = None
    until = _ending_until(f, review, entry, wish)
    pending = _pending(f, "reviewer", wish)
    if until is not None and pending != "on":
        return _mark("ending", until)
    if until is None and review is not None and (f.ad_hoc or entry is not None):
        return _declined_end(f, "reviewer", wish)
    if pending == "on" and wish is not None:     # also over an ending role: the new wish shows
        return _waiting(f, wish.until, _waits(f))
    return _unheld(f, entry is not None or review is not None, wish)


def _unheld(f: Facts, said: bool, wish: roles.Wish | None) -> Mark | None:
    """A reviewer symbol with nothing lit or waiting; without "Designated Reviewers" it is plainly off."""
    if f.reviewers_off:
        return None
    if said:    # only one of the two says so
        return _mark("wanted", why=_waits(f))
    return _closed(f, "reviewer", wish)
