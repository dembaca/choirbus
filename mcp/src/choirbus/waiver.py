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
import time
from collections.abc import Mapping
from dataclasses import dataclass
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
    signed setting that says so."""

    approval: str
    level: str
    record: int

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


# --- as the ask goes out ----------------------------------------------------------------------------------

async def at_post(client: Any, to: str, typed: Typed | None, approval: str) -> Waiver | None:
    """Whether the ask about to be posted to `to` in the home needs no signature; None: it does, or this
    host pins no keys. `approval` is approvalclass.classify's word; an unknown one is Host."""
    if typed is None or typed.cls not in ("effect", "host") or not trust.pinned() or not _asks_owner(client, to):
        return None
    approval = approval if approval in approvalclass.CLASSES else approvalclass.HOST
    got = await approvallevel.current()
    if not got.home or got.home != _home(client) or not approvalclass.enough(got.level, approval):
        return None
    return Waiver(approval, got.level, got.iat)


def line(got: Waiver | None, typed: Typed | None) -> str:
    """The host's line under the ask's answers, "" for an ask that needs a signature."""
    return "\n" + approvalclass.line(got.level, got.approval, typed) if got and typed else ""


def told(got: Waiver | None) -> dict[str, str]:
    """What ask_human's result says of it, nothing for any other ask."""
    return {"signature": f"not needed ({got})"} if got else {}


def kept(got: Waiver | None, post_id: str) -> str:
    """The value the asks file keeps with the posted ask, "" for none: also when the ask does not stand in a
    channel of the bus, which `at_answer` could not compare."""
    return f"{got.approval} {got.level} {got.record}" if got and _stands_in(post_id) else ""


def _read(value: str) -> Waiver | None:
    """`kept` back; None for anything that is not exactly its form."""
    parts = value.split(" ")
    if len(parts) != 3 or parts[0] not in approvalclass.CLASSES or parts[1] not in approvalclass.LEVELS \
            or not (parts[2].isascii() and parts[2].isdigit()):
        return None
    return Waiver(parts[0], parts[1], int(parts[2]))


# --- as an answer comes -------------------------------------------------------------------------------------

async def at_answer(uid: str, root: str, author: str, kind: str, item: Mapping[str, Any]) -> Verdict:
    """Whether the unsigned answer `item` to the open ask `root`, which a host with pins refuses, counts all
    the same. The caller has established that it is a trusted human's and that it asks for a signature
    (server._unsigned_approval)."""
    posted = _read(asks.unsigned_enough(uid).get(root, ""))
    if posted is None or author != _owner() or item.get("expired"):
        return NO_WAIVER
    now = await approvallevel.current()
    if not now.home or now.home != _stands_in(root):
        return Verdict(hint=STRICTER_HINT.format(why=now.why or "the ask does not stand in this session's home"))
    level = approvalclass.stricter(posted.level, now.level)
    if not approvalclass.enough(level, posted.approval):
        return Verdict(hint=STRICTER_HINT.format(why=now.why or f"the signed setting now says {now.level!r}"))
    if not (_reacted(kind, item) or (level == approvalclass.OFF and _replied(uid, root, kind, item))):
        return Verdict(hint=REACTION_HINT, sign=False)
    got = Waiver(posted.approval, level, now.iat)
    log.info("ask %s: approved without a signature by the owner's %s: %s; it went out at level %s, setting %d",
             root, item.get("via") or kind, got, posted.level, posted.record)
    return Verdict(got)


def _reacted(kind: str, item: Mapping[str, Any]) -> bool:
    """The yes on the ask itself: the bridge's reaction, or the console's answer, which comes as one."""
    return kind == "reaction" and item.get("answer") == "yes"


def _replied(uid: str, root: str, kind: str, item: Mapping[str, Any]) -> bool:
    """A reply in the thread of this one ask, in the home."""
    return kind not in ("reaction", "dm") and not item.get("guest") and not item.get("lobby") \
        and asks.in_thread(uid, root) == [root]


# --- for the presence --------------------------------------------------------------------------------------

def open_asks(uid: str, now: approvallevel.Level, at: float | None = None) -> list[str]:
    """The post ids of this session's open asks for which an unsigned approval is enough at `now`
    (approvallevel.current's answer), oldest first: not answered yet, younger than 24 h, in the home."""
    when = time.time() if at is None else at
    out = []
    waiting = {pid: asked for pid, asked, _human, _root in asks.waiting(uid)}
    for pid, value in asks.unsigned_enough(uid).items():
        got = _read(value)
        if got and pid in waiting and when - waiting[pid] < asks.APPROVAL_SEC and now.home == _stands_in(pid) \
                and approvalclass.enough(approvalclass.stricter(got.level, now.level), got.approval):
            out.append(pid)
    return sorted(out, key=waiting.__getitem__)
