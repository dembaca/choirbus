"""The steering roles as a card shows them (RT-6.70, #1643): what the console read of the owners'
wishes, the crown holders' role records and the reviewers' presence key ``review``, and the mark
each role symbol gets. Pure: the fleet feeds it deliveries and asks it for one agent's marks.

A mark is ``None`` for a plain "off", else ``{"state", "until"?, "why"?, "note"?}``: ``state`` off,
wanted, active or ending; ``until`` in ms; ``why`` a word the app puts into the tooltip
(``declined``, ``expired``, ``no_holder``, ``agent_gone``, ``agent_idle``, ``old_host``), ``note`` the
holder's own reason for a decline. The values are read by ``choirbus.roles``."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from choirbus import roles

# The first release whose hosts state ``review`` (RT-6.70 step 6).
ROLES_RELEASE = (0, 134, 0)
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
# How long PRESENCE keeps a message.
KEPT_SEC = 24 * 3600

Mark = dict[str, Any]


def old_host(version: str) -> bool:
    """Whether a release an agent states is before ROLES_RELEASE; none stated is older still."""
    m = _VERSION.match(version)
    return m is None or tuple(int(n) for n in m.groups()) < ROLES_RELEASE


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

    def designated(self, agent: str) -> bool | None:
        return self._designated.get(agent)

    def clear(self) -> None:
        """The consumer was made anew: what it no longer covers must not linger."""
        self._wishes.clear()
        self._records.clear()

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

    def on_presence(self, agent: str, data: bytes, written: float) -> None:
        try:
            obj = json.loads(data)
        except ValueError:
            obj = None
        body = obj if isinstance(obj, dict) else {}
        if isinstance(body.get("reviewers"), bool):
            self._designated[agent] = body["reviewers"]
        else:
            self._designated.pop(agent, None)
        value = body.get("review")
        if value is None:
            self._reviews.pop(agent, None)
        else:
            self._reviews[agent] = (written, value)

    def wish(self, home: str, agent: str, role: str, anchor: str, now: float) -> roles.Wish | None:
        held = self._wishes.get((home, agent, role, anchor))
        return held[1] if held is not None and now - held[0][0] < KEPT_SEC else None

    def review(self, agent: str, now: float) -> roles.Review | None:
        held = self._reviews.get(agent)
        if held is None:
            return None
        got = roles.decode_review(held[1], int(now), int(held[0]))
        return None if isinstance(got, roles.Refused) else got

    def record(self, home: str, holder: str, since: float, owners: set[str],
               now: float) -> roles.RoleRecord | None:
        """The record that counts: the holder's own, written since its claim; else the newest
        one by an agent in ``owners`` (the home owner's own). The server's times decide."""
        rows = {w: r for w, r in self._records.get(home, {}).items() if now - r[0][0] < KEPT_SEC}
        mine = rows.get(holder)
        if mine is not None and mine[0][0] >= since:
            return _decoded(mine, now)
        for row in sorted((r for w, r in rows.items() if w in owners), reverse=True):
            if (got := _decoded(row, now)) is not None:
                return got
        return None


def _decoded(row: tuple[tuple[float, int], bytes], now: float) -> roles.RoleRecord | None:
    """A kept record, its terms judged from the server's time of its message."""
    got = roles.decode_role_record(row[1], int(now), int(row[0][0]))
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


def _outcome(f: Facts, role: str, wish: roles.Wish) -> roles.Outcome | None:
    for out in f.record.wishes if f.record else ():
        if (out.agent, out.role, out.iat) == (f.agent, role, wish.iat):
            return out
    return None


def _mark(state: str, until: int | None = None, why: str = "", note: str = "") -> Mark:
    out: Mark = {"state": state}
    if until is not None:
        out["until"] = until * 1000
    if why:
        out["why"] = why
    if note:
        out["note"] = note
    return out


def _closed(f: Facts, role: str, wish: roles.Wish | None) -> Mark | None:
    """An off symbol's reason: the wish to get the role was declined or lapsed unanswered."""
    if wish is None or wish.want != "on":
        return None
    out = _outcome(f, role, wish)
    if out is not None:
        return _mark("off", why="declined", note=out.why or "") if out.outcome == "declined" else None
    return _mark("off", why="expired") if f.now >= wish.until else None


def _pending(f: Facts, role: str, wish: roles.Wish | None) -> str:
    """"on" or "end" while the wish waits for the holder, else ""."""
    if wish is None or f.now >= wish.until or _outcome(f, role, wish) is not None:
        return ""
    return wish.want


def _declined_end(f: Facts, role: str, wish: roles.Wish | None) -> Mark:
    """An active role, with the holder's reason where it declined the owner's end."""
    out = None if wish is None or wish.want != "end" else _outcome(f, role, wish)
    if out is not None and out.outcome == "declined":
        return _mark("active", why="declined", note=out.why or "")
    return _mark("active")


def crown_mark(f: Facts, wears: bool, wish: roles.Wish | None) -> Mark | None:
    """The crown symbol: without a coordinator it shows only while the crown is still worn."""
    pending = _pending(f, "crown", wish)
    if wears:
        if pending == "end" and wish is not None:
            return _mark("ending", wish.until)
        return _mark("ending") if f.ad_hoc else _declined_end(f, "crown", wish)
    if f.ad_hoc:
        return None
    if pending == "on" and wish is not None:
        why = {"offline": "agent_gone", "idle": "agent_idle"}.get(f.state, "" if f.held else "no_holder")
        return _mark("wanted", wish.until, why=why)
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
    if until is not None:
        return _mark("ending", until)
    said = entry is not None or review is not None
    pending = _pending(f, "reviewer", wish)
    if review is not None and (f.ad_hoc or entry is not None):
        return _declined_end(f, "reviewer", wish)
    if pending == "on" and wish is not None:
        return _mark("wanted", wish.until, why=_waits(f))
    if said:    # only one of the two says so
        return _mark("wanted", why=_waits(f))
    return _closed(f, "reviewer", wish)
