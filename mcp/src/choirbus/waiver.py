"""The asking host's two decisions whether an unsigned yes is enough for an ask (ADR-025's amendment of
2026-12-23 "Signed approvals", points 3, 6 and 7; RT-6.11 step 12, RT-6.56; #1379).

`at_post` decides as the ask goes out and `at_answer` again as an answer comes; the stricter level counts.
What the first one said is kept in the asks file (`UNSIGNED=`, asks.py), so it outlives a restart; an ask
without that line, a lost or older file among them, needs a signature. `approvallevel.current` says what
holds, `approvalclass` which class an ask is. Only the pinned owner's yes, asked in the session's attested
home, ever counts here: for anyone and anything else all stays as on a host that pins keys. On a host
without pins nothing of this is asked. A permission prompt is no ask and never comes here.
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from . import approvalclass, approvallevel, asks, compose, trust
from .askclass import Typed
from .nats_port import parse_post_id, person_id

log = logging.getLogger(__name__)

# What the agent is told of an unsigned yes that does not count although its ask went out needing no signature.
STRICTER_HINT = ("this ask went out needing no signature, and now it needs one ({why}); it stays open: ask the person "
                 "to answer it on the console's Asks page with their passkey (RT-6.56), or to give the go at your "
                 "terminal")
REACTION_HINT = ("this ask needs no signature, but only the person's yes reaction on the ask itself or their answer on "
                 "the console approves it, not a reply (RT-6.11 step 12); it stays open: ask them for that")


@dataclass(frozen=True)
class Waiver:
    """That an unsigned approval is enough: the ask's approval class, the level and the number (`iat`) of the
    signed setting that says so. `until`, its end, is for the line at the ask alone: not kept, 0 once read back."""

    approval: str
    level: str
    record: int
    until: int = field(default=0, compare=False)

    def __str__(self) -> str:
        return f"{self.approval} at level {self.level}, setting {self.record}"


@dataclass(frozen=True)
class Verdict:
    """at_answer's: the waiver when the unsigned yes counts; else the hint for the agent, "" for the usual
    one, and whether a signature is what is missing."""

    waiver: Waiver | None = None
    hint: str = ""
    sign: bool = True


NO_WAIVER = Verdict()

# In its last 7 days the line at an ask names the setting's end, as the console does (#1493; web term.ts).
_SOON_SEC = 7 * 86400
# The console's month names (en-GB), not the host's locale's.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sept", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Answer:
    """An unsigned answer to the open ask `root`: who gave it, the event's kind and the agent's item."""

    root: str
    author: str
    kind: str
    item: Mapping[str, Any]


# `kept`'s form, exactly.
_KEPT = re.compile(rf"({'|'.join(approvalclass.CLASSES)}) ({'|'.join(approvalclass.LEVELS)}) ([0-9]{{1,20}})")


def _owner() -> str:
    """The author id of this host's pinned owner while their pin holds, "" without one."""
    people = list(trust.trusted())
    return person_id(people[0]) if len(people) == 1 else ""


def _asks_owner(client: Any, to: str) -> bool:
    """Whether the person asked is the pinned owner, by the login service's attestation of this session: the
    line at the ask is theirs, and nobody else's unsigned yes counts."""
    port = compose.nats_port_of(client)
    target = port.permission_target(to) if port is not None and to.strip() else None
    return target is not None and person_id(target[0]) == _owner()


def _home(client: Any) -> str:
    return str(client.work_channel_name).strip().lstrip("~").lower()


def _stands_in(post_id: str) -> str:
    """The channel an ask stands in, by its own id; "" for one that names none (a direct message, an ask of
    before the bus)."""
    where = parse_post_id(post_id)
    return where[0] if where else ""


def _in_home(now: approvallevel.Level, channel: str) -> bool:
    """Whether `channel` is the home the level holds for; never without a home that is certain."""
    return bool(now.home) and now.home == channel


# --- as the ask goes out ----------------------------------------------------------------------------------

async def at_post(client: Any, to: str, typed: Typed | None, approval: str) -> Waiver | None:
    """Whether the ask about to be posted to `to` in the home needs no signature; None: it does, or this
    host pins no keys. `approval` is approvalclass.classify's word; an unknown one is Host."""
    if not _wants_signature(typed) or not _asks_owner(client, to):
        return None
    approval = approval if approval in approvalclass.CLASSES else approvalclass.HOST
    got = await approvallevel.current()
    if _in_home(got, _home(client)) and approvalclass.enough(got.level, approval):
        return Waiver(approval, got.level, got.iat, got.until)
    return None


def _wants_signature(typed: Typed | None) -> bool:
    """An ask that needs a signature unless the setting says otherwise: a classed approval on a host with pins."""
    return typed is not None and typed.cls in ("effect", "host") and trust.pinned()


def line(got: Waiver | None, typed: Typed | None) -> str:
    """The host's line under the ask's answers, "" for an ask that needs a signature."""
    return "\n" + approvalclass.line(got.level, got.approval, typed, _ends(got.until)) if got and typed else ""


def _ends(until: int) -> str:
    """The day of `until` by this host's time zone while it is at most 7 days ahead, "" else."""
    if not 0 < until - time.time() <= _SOON_SEC:
        return ""
    day = time.localtime(until)
    return f"{day.tm_mday} {_MONTHS[day.tm_mon - 1]}"


def told(got: Waiver | None) -> dict[str, str]:
    """What ask_human's result says of it, nothing for any other ask."""
    return {"signature": f"not needed ({got})"} if got else {}


def kept(got: Waiver | None, post_id: str) -> str:
    """The value the asks file keeps with the posted ask, "" for none: also when the ask does not stand in a
    channel of the bus, which `at_answer` could not compare."""
    return f"{got.approval} {got.level} {got.record}" if got and _stands_in(post_id) else ""


def show_soon(client: Any, got: Waiver | None) -> None:
    """The presence that names the ask just posted goes out now, not with the next heartbeat (RT-6.52 step 13)."""
    port = compose.nats_port_of(client)
    if got and port is not None:
        port.presence_soon()


def _read(value: str) -> Waiver | None:
    """`kept` back; None for anything that is not exactly its form."""
    got = _KEPT.fullmatch(value)
    return Waiver(got[1], got[2], int(got[3])) if got else None


# --- as an answer comes -------------------------------------------------------------------------------------

async def at_answer(uid: str, answer: Answer) -> Verdict:
    """Whether the unsigned `answer`, which a host with pins refuses, counts all the same. The caller has established that it is a trusted human's and that it asks for a signature
    (server._unsigned_approval)."""
    posted = _read(asks.unsigned_enough(uid).get(answer.root, ""))
    if posted is None or not _owners_in_time(answer):
        return NO_WAIVER
    now = await approvallevel.current()
    why = _refusal(posted, now, answer.root)
    if why:
        return Verdict(hint=STRICTER_HINT.format(why=why))
    got = Waiver(posted.approval, approvalclass.stricter(posted.level, now.level), now.iat)
    if not _counts(uid, answer, got.level):
        return Verdict(hint=REACTION_HINT, sign=False)
    log.info("ask %s: an answer that needs no signature, the owner's %s: %s; it went out at level %s, setting %d",
             answer.root, answer.item.get("via") or answer.kind, got, posted.level, posted.record)
    return Verdict(got)


def _owners_in_time(answer: Answer) -> bool:
    """The pinned owner's own answer within 24 hours. Without a usable pin there is no owner, and an answer
    without an author is nobody's: two empty names are not one person."""
    owner = _owner()
    return bool(owner) and answer.author == owner and not answer.item.get("expired")


def _refusal(posted: Waiver, now: approvallevel.Level, root: str) -> str:
    """Why the ask `root`, which went out needing no signature, needs one `now`; "" when it still needs none:
    in the home the level holds for, and the stricter of the two levels lets its class through."""
    if not _in_home(now, _stands_in(root)):
        return now.why or "the ask does not stand in this session's home"
    if not approvalclass.enough(approvalclass.stricter(posted.level, now.level), posted.approval):
        return now.why or f"the signed setting now says {now.level!r}"
    return ""


def _counts(uid: str, answer: Answer, level: str) -> bool:
    """Whether the answer has a form that counts at `level`: the yes on the ask itself, or at `none` a reply."""
    return _reacted(answer) or (level == approvalclass.OFF and _replied(uid, answer))


def _reacted(answer: Answer) -> bool:
    """The yes on the ask itself: the bridge's reaction, or the console's answer, which comes as one."""
    return answer.kind == "reaction" and answer.item.get("answer") == "yes"


def _replied(uid: str, answer: Answer) -> bool:
    """A reply in the thread of this one ask, in the home."""
    return answer.kind not in ("reaction", "dm") and not answer.item.get("guest") and not answer.item.get("lobby") \
        and asks.in_thread(uid, answer.root) == [answer.root]


# --- for the presence --------------------------------------------------------------------------------------

def open_asks(uid: str, now: approvallevel.Level, at: float | None = None) -> list[str]:
    """The post ids of this session's open asks for which an unsigned approval is enough at `now`
    (approvallevel.current's answer), oldest first: not answered yet, younger than 24 h, in the home."""
    when = time.time() if at is None else at
    waiting = sorted((asked, pid) for pid, asked, _human, _root in asks.waiting(uid))
    kept_ones = asks.unsigned_enough(uid)
    posted = {pid: _read(kept_ones.get(pid, "")) for asked, pid in waiting if when - asked < asks.APPROVAL_SEC}
    return [pid for pid, got in posted.items() if got is not None and not _refusal(got, now, pid)]
